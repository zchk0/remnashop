-- One transaction per pass. The caller injects COPY text into the temporary table below.
BEGIN;
SET LOCAL TIME ZONE 'UTC';
SET LOCAL search_path = pg_catalog, public;
SET LOCAL statement_timeout = '30s';
SET LOCAL rehearsal.replay = 'off';
CREATE TEMP TABLE incoming (kind text NOT NULL, item jsonb NOT NULL) ON COMMIT DROP;
COPY incoming FROM STDIN;
-- copy stream
\.

-- import helpers

DO $$
BEGIN
    PERFORM pg_temp.require((SELECT array_agg(version_num::text) FROM alembic_version)
                           = ARRAY['1069'], 'expected schema 1069');
    PERFORM pg_temp.require(NOT EXISTS (SELECT FROM event_outbox)
        AND NOT EXISTS (SELECT FROM bot_settings) AND NOT EXISTS (SELECT FROM recurring_payments)
        AND NOT EXISTS (SELECT FROM user_sessions) AND NOT EXISTS (SELECT FROM api_tokens)
        AND NOT EXISTS (SELECT FROM payment_waitlist),
        'target contains sessions, tokens or pending jobs');
    IF current_setting('rehearsal.replay') = 'on' THEN
        -- Only after the runner has verified the first pass in this same isolated container.
        PERFORM pg_temp.require(((SELECT count(*) FROM fork_import.id_map),
             (SELECT count(*) FROM fork_import.source_rows)) IN ((20240,74245),(23323,82265))
            AND (SELECT count(*) FROM broadcasts WHERE status='DRAFT'
                 AND audience='{"available_tasks":true}'::jsonb)=1
            AND NOT EXISTS (SELECT FROM broadcasts WHERE status NOT IN ('COMPLETED','DRAFT')
                OR scheduled_at IS NOT NULL OR started_at IS NOT NULL OR recall_requested_at IS NOT NULL),
            'incomplete first pass');
    ELSE
        PERFORM pg_temp.require(NOT EXISTS (SELECT FROM users)
            AND NOT EXISTS (SELECT FROM transactions) AND NOT EXISTS (SELECT FROM subscriptions)
            AND NOT EXISTS (SELECT FROM broadcasts), 'unexpected business data on first pass');
    END IF;
    PERFORM pg_temp.require((SELECT count(*) FROM incoming WHERE kind = 'settings') = 1,
                            'expected one settings row');
END $$;

-- Keep source-only fields and exceptions outside the application's schema.
CREATE SCHEMA IF NOT EXISTS fork_import;
CREATE TABLE IF NOT EXISTS fork_import.id_map (
    source_table text NOT NULL, source_id bigint NOT NULL, target_table text NOT NULL,
    target_id bigint NOT NULL, PRIMARY KEY (source_table, source_id, target_table),
    UNIQUE (source_table, target_table, target_id)
);
CREATE TABLE IF NOT EXISTS fork_import.review (
    issue text NOT NULL, source_id bigint NOT NULL, PRIMARY KEY (issue, source_id)
);
CREATE TABLE IF NOT EXISTS fork_import.plan_flags (
    id int PRIMARY KEY, renewal_enabled boolean, show_duration_discount boolean NOT NULL
);
CREATE TABLE IF NOT EXISTS fork_import.gateway_flags (
    id int PRIMARY KEY, type text UNIQUE NOT NULL, currency text NOT NULL, order_index int NOT NULL,
    is_active boolean NOT NULL, excluded boolean NOT NULL, review_settings jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS fork_import.shop_flags (
    id int PRIMARY KEY, access jsonb NOT NULL, requirements jsonb NOT NULL, extra jsonb NOT NULL,
    referral jsonb NOT NULL, invitation_reward int NOT NULL, backup jsonb NOT NULL
);

CREATE TEMP TABLE cfg AS SELECT item AS c FROM incoming WHERE kind = 'settings';
CREATE TEMP TABLE source_plans AS
    SELECT p.*, (item->>'renewal_enabled')::boolean AS renewal_enabled,
           (item->>'show_duration_discount')::boolean AS show_duration_discount
    FROM incoming i CROSS JOIN LATERAL jsonb_populate_record(NULL::plans, i.item) p
    WHERE kind = 'plans';
CREATE TEMP TABLE prices AS
    SELECT p.* FROM incoming i CROSS JOIN LATERAL jsonb_to_record(item)
    AS p(id int, plan_duration_id int, currency currency, price numeric)
    WHERE kind = 'prices';
CREATE TEMP TABLE periods AS
    SELECT d.* FROM incoming i CROSS JOIN LATERAL jsonb_to_record(item)
    AS d(id int, plan_id int, days int, order_index int) WHERE kind = 'durations';
CREATE TEMP TABLE gateway_flags AS
    SELECT g.*, g.type IN ('FLIPPAY','RIVARAPAY') AS excluded
    FROM incoming i CROSS JOIN LATERAL jsonb_to_record(item)
    AS g(id int, type text, currency text, order_index int, is_active boolean, review_settings jsonb)
    WHERE kind = 'gateways';

DO $$
BEGIN
    PERFORM pg_temp.require((SELECT c->>'currency' = 'RUB'
        AND c#>>'{referral,accrual_strategy}' = 'ON_EACH_PAYMENT_AND_INVITATION'
        AND c#>>'{extra,payment_markups_enabled}' = 'false'
        AND c#>>'{extra,recommended_payment}' IS NULL
        AND c#>'{blacklist,sources}' = '[]' AND c#>'{blacklist,blocked_ids}' = '[]' FROM cfg),
        'different currency, referral policy, markups or recommendation');
    PERFORM pg_temp.require((SELECT count(*) FROM source_plans) = 9
        AND (SELECT count(*) FROM periods) = 24 AND (SELECT count(*) FROM prices) = 72
        AND NOT EXISTS (
            SELECT FROM periods d LEFT JOIN prices p ON d.id = p.plan_duration_id
            GROUP BY d.id HAVING count(DISTINCT p.currency) <> 3 OR count(p.price) <> 3
        ) AND NOT EXISTS (SELECT FROM prices WHERE price < 0 OR price <> round(price, 2)),
        'incomplete or invalid prices');
    PERFORM pg_temp.require((SELECT count(*) FROM gateway_flags) = 16
        AND (SELECT count(*) FROM gateway_flags WHERE excluded) = 2
        AND NOT EXISTS (SELECT FROM gateway_flags WHERE excluded AND is_active),
        'unexpected gateway set');
    PERFORM pg_temp.require((SELECT count(*) FROM incoming WHERE kind='links') = 1
        AND NOT EXISTS (SELECT FROM incoming WHERE kind='links' AND item->>'promocode_id' IS NOT NULL),
        'ad link needs promo mapping');
END $$;

-- A trial never renews. In 0075 a null renewal flag follows availability for sale.
CREATE TEMP TABLE new_plans AS
    SELECT id, public_code, name, description, tag, type, availability, traffic_limit_strategy,
           traffic_limit, device_limit, allowed_telegram_ids, allowed_emails, internal_squads,
           external_squad, order_index, is_active, is_trial, created_at, updated_at,
           NOT is_trial AND coalesce(renewal_enabled, is_active) AS allow_renewal
    FROM source_plans;
CREATE TEMP TABLE new_flags AS SELECT id, renewal_enabled, show_duration_discount FROM source_plans;
CREATE TEMP TABLE new_periods AS
    SELECT d.*, p.price AS base_price FROM periods d JOIN prices p ON p.plan_duration_id = d.id
    WHERE p.currency = 'RUB';
CREATE TEMP TABLE new_overrides AS SELECT * FROM prices WHERE currency <> 'RUB';
CREATE TEMP TABLE new_links AS
    SELECT a.id, a.name, a.code, a.is_active, a.allow_bot, a.allow_webcabinet, a.cost,
           a.cost_currency, a.revenue_share_percent, a.created_at, a.updated_at
    FROM incoming i CROSS JOIN LATERAL jsonb_populate_record(NULL::ad_links, item) a
    WHERE kind = 'links';
CREATE TEMP TABLE new_gateways AS
    SELECT id, type::payment_gateway_type AS type, order_index, false AS is_active,
           false AS telegram_enabled, false AS cabinet_enabled, false AS is_recommended,
           NULL::varchar AS settings FROM gateway_flags WHERE NOT excluded;
CREATE TEMP TABLE new_shop_flags AS
    SELECT (c->>'id')::int AS id, c->'access' AS access, c->'requirements' AS requirements,
           c->'extra' AS extra, c->'referral' AS referral,
           coalesce((c#>>'{referral,invitation_reward}')::int, 3) AS invitation_reward,
           c->'backup' AS backup FROM cfg;
CREATE TEMP TABLE new_pricing AS SELECT 1 AS id, (c->>'currency')::currency AS anchor_currency FROM cfg;
CREATE TEMP TABLE new_shop AS
    SELECT 1 AS id, (c#>>'{extra,max_subscriptions}')::int AS max_active_subscriptions,
           coalesce((SELECT name FROM pg_timezone_names WHERE name=c->>'timezone'), 'UTC')
               AS timezone,
           coalesce((c#>>'{extra,price_book,credit}')::boolean, false) AS plan_change_credit_enabled,
           coalesce((c#>>'{extra,price_book,traffic_cap}')::boolean, false)
               AS plan_change_traffic_cap_enabled FROM cfg;
-- Missing fields in 0075 use ExtraSettingsDto's defaults. Never start a backup job.
CREATE TEMP TABLE new_grace AS
    SELECT 1 AS id, coalesce((extra->>'grace_enabled')::boolean, false) AS enabled,
           coalesce((extra->>'grace_days')::int, 3) AS duration_days,
           coalesce((extra->>'expiry_disable_enabled')::boolean, false) AS expiry_disable_enabled,
           coalesce((extra->>'expiry_disable_after_days')::int, 7) AS expiry_disable_after_days,
           coalesce((extra->>'expiry_disable_warn_days')::int, 2) AS expiry_disable_warn_days
    FROM new_shop_flags;
CREATE TEMP TABLE new_backup AS
    SELECT 1 AS id, false AS enabled, (backup->>'max_files')::int AS max_files,
           (backup->>'interval_hours')::int AS interval_hours FROM new_shop_flags;
CREATE TEMP TABLE new_blacklist AS
    SELECT 1 AS id, coalesce(c#>>'{blacklist,subscription_action}', 'NONE')
           ::blacklistsubscriptionaction AS subscription_action FROM cfg;
CREATE TEMP TABLE new_access AS
    SELECT 1 AS id, (c#>>'{access,mode}')::accessmode AS mode,
           (c#>>'{access,registration_allowed}')::boolean AS registration_enabled,
           false AS payments_enabled FROM cfg;
CREATE TEMP TABLE new_requirements AS
    SELECT 1 AS id, (requirements->>'channel_required')::boolean AS channel_required,
           nullif((requirements->>'channel_id')::bigint, 0) AS channel_id,
           CASE WHEN link LIKE '@%' THEN 'https://t.me/' || substr(link,2)
                WHEN link LIKE 't.me/%' THEN 'https://' || link
                ELSE nullif(link, '') END AS channel_url
    FROM new_shop_flags CROSS JOIN LATERAL
        (SELECT btrim(requirements->>'channel_link') AS link) normalized;
-- This snapshot also rewards the referrer for invitations. Do not credit the invitee instead.
CREATE TEMP TABLE new_referral AS
    SELECT 1 AS id, false AS enabled, (referral->>'level')::smallint AS max_level,
           'EVERY_PAYMENT'::referralaccrualstrategy AS accrual_strategy,
           (referral#>>'{reward,type}')::referralrewardtype AS reward_type,
           (referral#>>'{reward,strategy}')::referralrewardstrategy AS reward_strategy,
           (SELECT jsonb_object_agg(key, value)
            FROM jsonb_each_text(referral#>'{reward,config}')) AS reward_amounts,
           'EXTRA_DAYS'::referralrewardtype AS invitee_reward_type, 0 AS invitee_reward_amount
    FROM new_shop_flags;
CREATE TEMP TABLE new_review AS
    SELECT item->>'issue' AS issue, (item->>'source_id')::bigint AS source_id
    FROM incoming WHERE kind = 'review';
CREATE TEMP TABLE new_map AS
    SELECT 'plans' AS source_table, id AS source_id, 'plans' AS target_table, id AS target_id
        FROM new_plans
    UNION ALL SELECT 'plan_durations', id, 'plan_durations', id FROM periods
    UNION ALL SELECT 'plan_prices', id, 'plan_durations', plan_duration_id
        FROM prices WHERE currency = 'RUB'
    UNION ALL SELECT 'plan_prices', id, 'plan_price_overrides', id FROM new_overrides
    UNION ALL SELECT 'payment_gateways', id, 'payment_gateways', id FROM new_gateways
    UNION ALL SELECT 'ad_links', id, 'ad_links', id FROM new_links
    UNION ALL SELECT 'settings', id, tbl, 1 FROM new_shop_flags CROSS JOIN unnest(ARRAY[
        'pricing_settings','shop_settings','access_settings','bot_requirements','referral_settings',
        'grace_settings','backup_settings','blacklist_settings'
    ]) tbl;

-- Catalog and business keys share id_map. The business pass independently re-derives its keys.
INSERT INTO new_map
SELECT * FROM fork_import.id_map WHERE current_setting('rehearsal.replay')='on'
    AND source_table NOT IN ('plans','plan_durations','plan_prices','payment_gateways','ad_links','settings');

DO $$
BEGIN
    PERFORM pg_temp.apply_rows('new_plans', 'public.plans');
    PERFORM pg_temp.apply_rows('new_periods', 'public.plan_durations');
    PERFORM pg_temp.apply_rows('new_overrides', 'public.plan_price_overrides');
    PERFORM pg_temp.apply_rows('new_links', 'public.ad_links');
    PERFORM pg_temp.apply_rows('new_gateways', 'public.payment_gateways');
    PERFORM pg_temp.apply_rows('new_pricing', 'public.pricing_settings');
    PERFORM pg_temp.apply_rows('new_shop', 'public.shop_settings');
    PERFORM pg_temp.apply_rows('new_access', 'public.access_settings');
    PERFORM pg_temp.apply_rows('new_requirements', 'public.bot_requirements');
    PERFORM pg_temp.apply_rows('new_referral', 'public.referral_settings');
    PERFORM pg_temp.apply_rows('new_grace', 'public.grace_settings');
    PERFORM pg_temp.apply_rows('new_backup', 'public.backup_settings');
    PERFORM pg_temp.apply_rows('new_blacklist', 'public.blacklist_settings');
    PERFORM pg_temp.apply_rows('new_flags', 'fork_import.plan_flags');
    PERFORM pg_temp.apply_rows('gateway_flags', 'fork_import.gateway_flags');
    PERFORM pg_temp.apply_rows('new_shop_flags', 'fork_import.shop_flags');
    PERFORM pg_temp.apply_rows('new_map', 'fork_import.id_map');
    PERFORM pg_temp.apply_rows('new_review', 'fork_import.review');
    PERFORM pg_temp.require(NOT EXISTS (
        SELECT plan_duration_id, currency, price FROM prices
        EXCEPT ALL (
            SELECT id, anchor_currency, base_price FROM plan_durations
                CROSS JOIN (SELECT anchor_currency FROM pricing_settings) anchor
            UNION ALL SELECT plan_duration_id, currency, price FROM plan_price_overrides
        )
    ), 'cannot reconstruct all 72 source prices');
END $$;
COMMIT;
