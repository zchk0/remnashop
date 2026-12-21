-- Run after import-catalog.sql inside the private target. On error psql disconnects and rolls back.
BEGIN;
SET LOCAL TIME ZONE 'UTC';
SET LOCAL search_path = pg_catalog, public;
SET LOCAL statement_timeout = '120s';
CREATE TEMP TABLE incoming (
    kind text NOT NULL, key text NOT NULL, data jsonb NOT NULL, PRIMARY KEY (kind, key)
) ON COMMIT DROP;
COPY incoming FROM STDIN;
-- copy stream
\.
-- import helpers

DO $$
BEGIN
    PERFORM pg_temp.require((SELECT array_agg(version_num::text) FROM alembic_version)
        = ARRAY['1069'] AND (SELECT count(*) FROM fork_import.review) = 1357
        AND NOT EXISTS (SELECT FROM bot_settings)
        AND NOT EXISTS (SELECT FROM payment_gateways WHERE is_active OR settings IS NOT NULL)
        AND NOT EXISTS (SELECT FROM access_settings WHERE payments_enabled)
        AND NOT EXISTS (SELECT FROM referral_settings WHERE enabled), 'unsafe target');
    PERFORM pg_temp.require(NOT EXISTS (SELECT FROM user_sessions)
        AND NOT EXISTS (SELECT FROM api_tokens)
        AND NOT EXISTS (SELECT FROM users WHERE login IS NOT NULL OR password_hash IS NOT NULL
            OR coalesce(permission_grants, '[]'::jsonb) <> '[]'::jsonb
            OR coalesce(permission_revokes, '[]'::jsonb) <> '[]'::jsonb
            OR coalesce(ip_allowlist, '[]'::jsonb) <> '[]'::jsonb)
        AND NOT EXISTS (SELECT FROM oauth_settings WHERE NOT owner_claim_pending
            AND EXISTS (SELECT FROM users WHERE role='OWNER')),
        'target access already configured');
    PERFORM pg_temp.require(NOT EXISTS (
        SELECT FROM incoming WHERE kind = 'transactions'
            AND coalesce(data->>'status', '') NOT IN ('COMPLETED', 'CANCELED', 'FAILED', 'PENDING')
    ), 'unexpected order state');
    -- Only orders the new adapters can independently verify can go live as pending.
    PERFORM pg_temp.require(NOT EXISTS (
        SELECT FROM incoming WHERE kind = 'transactions' AND data->>'status' = 'PENDING'
        AND NOT coalesce((
            data->>'gateway_type' IN ('PLATEGA', 'VALUTIX')
            AND (data->>'gateway_type' <> 'PLATEGA' OR coalesce(data->>'payment_method', '') <> '6')
            AND data->>'payment_id' ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
            AND (data#>>'{pricing,final_amount}')::numeric > 0
            AND (lower(data#>>'{pricing,discount_source}') IN ('none', 'personal', 'loyalty')
                OR (data#>>'{pricing,discount_source}' IS NULL
                    AND (data#>>'{pricing,discount_percent}')::int = 0))
            AND NOT (jsonb_strip_nulls(data) ?| ARRAY[
                'issued_by', 'issue_reason', 'issued_at', 'paid_after_issue_at', 'fulfilled_at',
                'paid_at', 'term_started_at', 'issued_subscription_id', 'added_days'
            ])
        ), false)
    ), 'pending order requires review');
END $$;

-- Inert history for source-only fields and incompatible records. No queue consumes this schema.
CREATE TABLE IF NOT EXISTS fork_import.source_rows (
    kind text NOT NULL, key text NOT NULL, data jsonb NOT NULL, PRIMARY KEY (kind, key)
);
INSERT INTO fork_import.source_rows
SELECT * FROM incoming WHERE kind <> 'assets' ON CONFLICT DO NOTHING;
DO $$
BEGIN
    PERFORM pg_temp.require(NOT EXISTS (
        SELECT FROM incoming i FULL JOIN fork_import.source_rows s USING (kind, key)
        WHERE coalesce(i.kind, s.kind) <> 'assets' AND i.data IS DISTINCT FROM s.data
    ), 'source archive changed');
END $$;
CREATE TABLE IF NOT EXISTS fork_import.assets (
    path text PRIMARY KEY, content bytea NOT NULL, digest text NOT NULL,
    CHECK (encode(sha256(content), 'hex') = digest)
);
CREATE TEMP TABLE new_assets AS
    SELECT key AS path, decode(data->>'bytes','hex') AS content, data->>'sha256' AS digest
    FROM incoming WHERE kind='assets';

CREATE TEMP TABLE new_users AS
    SELECT u.id, u.telegram_id, u.username, u.name, u.role, u.language, u.is_blocked,
           u.is_bot_blocked, u.personal_discount, u.purchase_discount, u.is_trial_available,
           u.referral_code, u.referral_code_reset_at, u.points, u.created_at, u.updated_at
    FROM incoming i CROSS JOIN LATERAL jsonb_populate_record(NULL::users, data) u
    WHERE kind='users';
CREATE TEMP TABLE new_registrations AS
    SELECT id AS user_id, 'BOT'::registrationsource AS source, created_at FROM new_users;
-- Same owner-claim flow as the upstream legacy import. No active credentials on the test DB.
CREATE TEMP TABLE new_oauth AS SELECT 1 AS id, true AS owner_claim_pending;

-- The only attribution in this snapshot has no known channel. Never default it to BOT.
CREATE OR REPLACE VIEW fork_import.ad_attributions AS
    SELECT key::int AS user_id, (data->>'ad_link_id')::int AS ad_link_id,
           data->>'ad_link_channel' AS channel, (data->>'created_at')::timestamptz AS created_at
    FROM fork_import.source_rows WHERE kind='users' AND data->>'ad_link_id' IS NOT NULL;

CREATE FUNCTION pg_temp.snapshot(old jsonb, code text, paid numeric, cur text)
RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT jsonb_build_object(
        'plan_id', (old->>'id')::int, 'public_code', coalesce(code,''),
        'name', old->>'name', 'price_paid', paid::text, 'currency', cur,
        'duration_days', coalesce((old->>'duration')::int,0),
        'traffic_limit', (old->>'traffic_limit')::int, 'device_limit', (old->>'device_limit')::int,
        'traffic_limit_strategy', old->>'traffic_limit_strategy',
        'is_trial', coalesce((old->>'is_trial')::boolean,false),
        'internal_squads', coalesce(nullif(old->'internal_squads','null'), '[]'),
        'external_squad', old->'external_squad', 'tag', old->'tag'
    )
$$;

CREATE TEMP TABLE old_orders AS
    SELECT key::int AS id, (data->>'user_id')::int AS user_id,
           (data->>'issued_subscription_id')::int AS issued_id,
           data->'plan_snapshot' AS snap, data->'pricing' AS price,
           coalesce(data#>>'{pricing,plan_amount}',data#>>'{pricing,final_amount}')::numeric AS net_price,
           (data->>'created_at')::timestamptz AS created_at,
           (data->>'updated_at')::timestamptz AS updated_at,
           (data->>'paid_at')::timestamptz AS paid_at, (data->>'currency')::currency AS currency,
           data->>'status' = 'COMPLETED' AS paid, data AS raw
    FROM incoming WHERE kind='transactions' AND data->>'gateway_type' <> 'FLIPPAY';
-- The fork had no gateway minimum. Never treat a missing fee breakdown as credit.
DO $$
BEGIN
    PERFORM pg_temp.require(NOT EXISTS (
        SELECT FROM old_orders
        WHERE net_price IS NULL OR net_price < 0 OR net_price > (price->>'final_amount')::numeric
           OR (coalesce((price->>'method_markup_percent')::numeric,0)>0
               AND price->>'plan_amount' IS NULL)
           OR (coalesce((price->>'method_markup_percent')::numeric,0)=0
               AND net_price<>(price->>'final_amount')::numeric)
           OR coalesce((price->>'min_amount_raise')::numeric,0)<>0
           OR (raw->>'gateway_type' IN ('PLATEGA','VALUTIX')
               AND coalesce(raw->>'provider_payment_id',raw->>'payment_id')<>raw->>'payment_id')
    ), 'unknown payment breakdown or provider identity');
END $$;
-- Only a verified issuance can supply a historical subscription price. No owner-only guesses.
CREATE TEMP TABLE last_issued AS
    SELECT DISTINCT ON (issued_id) issued_id, user_id, (snap->>'id')::int AS plan_id,
           net_price AS amount, currency, raw->>'payment_id' AS payment_key
    FROM old_orders WHERE paid AND issued_id IS NOT NULL
    ORDER BY issued_id, coalesce(paid_at,updated_at) DESC, id DESC;

CREATE TEMP TABLE new_subs AS
    SELECT s.id, s.user_id, (i.data->>'panel_user_id')::int AS remnawave_user_id,
           CASE WHEN s.id = (u.data->>'current_subscription_id')::int THEN s.status
                ELSE 'DELETED'::subscriptionstatus END AS status,
           s.is_trial, s.traffic_limit, s.device_limit, s.traffic_limit_strategy, s.tag,
           s.internal_squads, s.external_squad, s.expire_at, s.url,
           pg_temp.snapshot(s.plan_snapshot, p.public_code, coalesce(l.amount,0),
                            coalesce(l.currency::text,'RUB')) AS plan_snapshot,
           s.device_single_reset_at, s.device_all_reset_at, s.link_reset_at,
           (i.data->>'disabled_by_channel_leave')::boolean AS paused_by_channel_leave,
           s.created_at, s.updated_at, s.panel_created_at, s.term_anchor_day,
           s.grace_until, s.grace_ended_at, s.grace_started_at, s.expiry_disabled_at,
           s.expiry_disable_handled_at, s.expiry_disable_warned_at
    FROM incoming i CROSS JOIN LATERAL jsonb_populate_record(NULL::subscriptions, i.data) s
    JOIN incoming u ON u.kind='users' AND u.key=s.user_id::text
    LEFT JOIN plans p ON p.id=(s.plan_snapshot->>'id')::int
    LEFT JOIN last_issued l ON l.issued_id=s.id AND l.user_id=s.user_id
         AND l.plan_id=(s.plan_snapshot->>'id')::int
    WHERE i.kind='subscriptions' AND i.data->>'panel_user_id' IS NOT NULL;
CREATE TEMP TABLE new_segments AS
    SELECT s.id, s.id AS subscription_id, 'LEGACY'::creditsegmentkind AS kind,
           l.payment_key, (s.plan_snapshot->>'price_paid')::numeric AS paid,
           (s.plan_snapshot->>'currency')::currency AS currency,
           greatest(0, (s.plan_snapshot->>'duration_days')::bigint) * 86400 AS seconds,
           CASE WHEN (s.plan_snapshot->>'duration_days')::int > 0 THEN s.expire_at END AS ends_at,
           s.created_at, s.updated_at
    FROM new_subs s LEFT JOIN last_issued l ON l.issued_id=s.id AND l.user_id=s.user_id
        AND l.plan_id=(s.plan_snapshot->>'plan_id')::int;

-- Old completed orders are final. Missing timestamps follow the upstream updated_at fallback.
-- Never use a current exchange rate as evidence of a past payment.
CREATE TEMP TABLE new_orders AS
    SELECT t.id, t.user_id, p.id AS plan_id,
           pg_temp.snapshot(snap,p.public_code,net_price,
                            t.currency::text) AS plan_snapshot,
           coalesce((snap->>'duration')::int,0) AS duration_days,
           t.currency, (raw->>'purchase_type')::purchasetype AS purchase_type,
           'BOT'::purchasechannel AS channel, (raw->>'gateway_type')::payment_gateway_type AS gateway_type,
           -- In 0075 these two gateways returned their UUID as payment_id.
           -- Stars needs a distinct Telegram charge ID. Cryptomus queries by order key.
           CASE WHEN raw->>'gateway_type' IN ('PLATEGA','VALUTIX') THEN raw->>'payment_id'
                ELSE raw->>'provider_payment_id' END AS external_payment_id,
           (CASE WHEN paid THEN 'PAID' ELSE raw->>'status' END)::transactionstatus AS status,
           (price->>'original_amount')::numeric AS base_price,
           (price->>'discount_percent')::int AS discount_percent,
           CASE WHEN upper(price->>'discount_source') IN ('PERSONAL','PURCHASE','LOYALTY','NONE')
                THEN upper(price->>'discount_source')::discountsource
                WHEN (price->>'discount_percent')::int > 0 THEN 'PERSONAL'::discountsource
                ELSE 'NONE'::discountsource END AS discount_source,
           coalesce((price->>'plan_discount_percent')::int,0) AS plan_discount_percent,
           (price->>'final_amount')::numeric AS final_price,
           (price->>'original_amount')::numeric AS anchor_base_price,
           (price->>'final_amount')::numeric AS anchor_final_price,
           t.currency <> 'RUB' AS anchor_unrated, raw->>'payment_id' AS idempotency_key,
           -- The provider verification recognizes this marker for orders opened by 0075.
           t.created_at AS expires_at, t.created_at, t.updated_at,
           CASE WHEN paid THEN coalesce((raw->>'fulfilled_at')::timestamptz, t.updated_at) END AS fulfilled_at,
           CASE WHEN paid THEN coalesce(t.paid_at,t.updated_at) END AS paid_at,
           issued_id AS fulfilled_subscription_id, (raw->>'is_test')::boolean AS is_test,
           (raw->>'added_days')::int AS added_days, raw->>'gateway_account' AS gateway_account,
           coalesce((price->>'change_credit')::numeric,0) AS change_credit,
           coalesce((price->>'customer_markup')::int,0) AS markup_percent,
           coalesce((price->>'method_markup_percent')::numeric,0) AS method_markup_percent
    FROM old_orders t LEFT JOIN plans p ON p.id=(snap->>'id')::int;

-- Promocodes with custom reset logic remain identifiable; the deleted code stays disabled
-- so its 11 historical redemptions keep a valid foreign key.
CREATE TEMP TABLE new_codes AS
    SELECT p.id, p.code, p.is_active AND data->>'deleted_at' IS NULL AS is_active,
           p.reward_type, p.reward, p.availability, p.allowed_user_ids, p.expires_at,
           p.max_activations, p.is_reusable, p.created_at, p.updated_at, p.prior_customers_only
    FROM incoming i CROSS JOIN LATERAL jsonb_populate_record(NULL::promocodes,data) p
    WHERE kind='promocodes';
CREATE TEMP TABLE new_activations AS
    SELECT key::int AS id, (data->>'promocode_id')::int AS promocode_id,
           (data->>'user_id')::int AS user_id,
           (data->>'target_subscription_id')::int AS subscription_id,
           (data->>'activated_at')::timestamptz AS activated_at
    FROM incoming WHERE kind='promocode_activations' AND data->>'status'='APPLIED';
CREATE TEMP TABLE new_refs AS
    SELECT key::int AS id, (data->>'referrer_id')::int AS referrer_id,
           (data->>'referred_id')::int AS referred_id, 1::smallint AS level,
           (data->>'created_at')::timestamptz AS created_at,
           (data->>'updated_at')::timestamptz AS updated_at
    FROM incoming WHERE kind='referrals' AND data->>'level'='FIRST' AND data->>'detached_at' IS NULL;
CREATE TEMP TABLE new_rewards AS
    SELECT key::int AS id, (data->>'referral_id')::int AS referral_id,
           (data->>'user_id')::int AS referrer_id, 'legacy:' || key AS payment_key,
           (data->>'type')::referralrewardtype AS type, (data->>'amount')::numeric AS amount,
           (data->>'created_at')::timestamptz AS created_at,
           (data->>'updated_at')::timestamptz AS updated_at
    FROM incoming WHERE kind='referral_rewards' AND (data->>'is_issued')::boolean;
-- No synthetic payments. The invitation bonus belongs to the referrer, not the invitee.
CREATE TABLE IF NOT EXISTS fork_import.invited_users (user_id bigint PRIMARY KEY);
INSERT INTO fork_import.invited_users
    SELECT DISTINCT (data->>'referred_id')::bigint FROM incoming
    WHERE kind='referrals' AND data->>'referred_id' IS NOT NULL ON CONFLICT DO NOTHING;
CREATE OR REPLACE VIEW fork_import.invitation_policy AS
    SELECT invitation_reward AS days, referral->>'accrual_strategy' AS strategy,
           'referrer_id'::text AS beneficiary, (r.enabled AND r.reward_type='EXTRA_DAYS'
               AND f.referral->>'accrual_strategy'='ON_EACH_PAYMENT_AND_INVITATION') AS auto_issue
    FROM fork_import.shop_flags f JOIN public.referral_settings r ON r.id=1;
CREATE OR REPLACE VIEW fork_import.invitation_history AS
    SELECT r.id AS reward_id, r.referral_id, r.referrer_id, r.amount, r.payment_key,
           r.created_at, p.beneficiary
    FROM referral_rewards r JOIN fork_import.invitation_policy p ON r.amount=p.days
    JOIN referrals f ON f.id=r.referral_id AND f.referrer_id=r.referrer_id AND f.created_at=r.created_at
    WHERE r.type='EXTRA_DAYS' AND r.payment_key='legacy:' || r.id::text;

-- Receipt rows and channel post IDs are inert history. A source schedule is not a new job.
CREATE TEMP TABLE new_recipients AS
    SELECT m.key::int AS id, b.key::int AS broadcast_id, (m.data->>'user_id')::int AS user_id,
           coalesce(b.data->>'channel','TELEGRAM')::broadcastchannel AS channel,
           (m.data->>'status')::broadcastrecipientstatus AS status,
           (m.data->>'message_id')::bigint AS telegram_message_id
    FROM incoming m JOIN incoming b ON b.kind='broadcasts' AND b.key=m.data->>'broadcast_id'
    WHERE m.kind='broadcast_messages' AND m.data->>'status' IN ('SENT','FAILED')
      AND b.data->>'status' IN ('COMPLETED','CANCELED','ERROR');

CREATE TEMP TABLE broadcast_buttons AS
    SELECT b.key, jsonb_agg(
               jsonb_strip_nulls(jsonb_build_object('kind',k.kind,'url',button->>'url',
                   'icon_custom_emoji_id',button->>'icon_custom_emoji_id'))
               ORDER BY row_no,button_no) AS buttons,
           jsonb_agg(button->>'text' ORDER BY row_no,button_no) AS labels
    FROM incoming b
    CROSS JOIN LATERAL jsonb_array_elements(coalesce(nullif(
        b.data#>'{payload,reply_markup,inline_keyboard}','null'),'[]'))
        WITH ORDINALITY AS rows(kb_row,row_no)
    CROSS JOIN LATERAL jsonb_array_elements(kb_row) WITH ORDINALITY AS cols(button,button_no)
    CROSS JOIN LATERAL (VALUES (CASE
        WHEN button->>'url' ~ '^https?://' THEN 'URL'
        WHEN button->>'callback_data'='Notification:CLOSE' THEN 'CLOSE'
        WHEN button->>'callback_data'='bc_section_sub' THEN 'SUBSCRIPTIONS'
        WHEN button->>'callback_data'='bc_section_promocode' THEN 'ENTER_PROMOCODE'
        WHEN button->>'callback_data'='bc_section_referrals' THEN 'REFERRALS'
        WHEN button->>'callback_data'='bc_section_buy' THEN 'BUY'
        WHEN button->>'callback_data'='bc_section_devices' THEN 'DEVICES'
        WHEN button->>'callback_data'='bc_section_renew' THEN 'RENEW'
        WHEN button->>'callback_data'='bc_section_terms' THEN 'LEGAL_DOCUMENTS'
    END)) AS k(kind)
    WHERE b.kind='broadcasts' AND k.kind IS NOT NULL AND nullif(button->>'text','') IS NOT NULL
    GROUP BY b.key;

CREATE TEMP TABLE new_broadcasts AS
    SELECT b.key::int AS id, (CASE data->>'status'
               WHEN 'COMPLETED' THEN 'COMPLETED' WHEN 'CANCELED' THEN 'CANCELED'
               WHEN 'ERROR' THEN 'FAILED' ELSE 'DRAFT' END)::broadcaststatus AS status,
           'MARKETING'::broadcastcategory AS category,
           CASE WHEN r.ids IS NOT NULL THEN jsonb_build_object('user_ids',r.ids)
                WHEN data->>'audience'='AVAILABLE_TASKS' THEN '{"available_tasks":true}'::jsonb
                ELSE '{"has_telegram":false,"has_email":false}'::jsonb END AS audience,
           'RU'::locale AS default_locale,
           jsonb_build_object('ru',jsonb_build_object(
               'text',coalesce(data#>>'{payload,i18n_kwargs,content}',''),
               'button_labels',coalesce(k.labels,'[]'::jsonb))) AS contents,
           coalesce(k.buttons,'[]'::jsonb) AS buttons,
           (data->>'status' IN ('COMPLETED','CANCELED','ERROR')
            AND data->>'channel_message_id' IS NOT NULL) AS post_to_channel,
           CASE WHEN data->>'status' IN ('COMPLETED','CANCELED','ERROR')
                THEN (data->>'channel_id')::bigint END AS channel_chat_id,
           CASE WHEN data->>'status' IN ('COMPLETED','CANCELED','ERROR')
                THEN (data->>'channel_message_id')::bigint END AS channel_message_id,
           coalesce(data->>'channel','TELEGRAM')::broadcastdelivery AS delivery,
           CASE WHEN data->>'channel'='EMAIL' THEN jsonb_build_object('ru',jsonb_build_object(
               'subject',coalesce(data->>'email_subject',''),
               'html',coalesce(data#>>'{payload,i18n_kwargs,content}',''))) ELSE '{}'::jsonb END AS email_contents,
           coalesce(r.n,0) AS total_count, coalesce(r.sent,0) AS sent_count,
           coalesce(r.failed,0) AS failed_count,
           (data->>'created_at')::timestamptz AS created_at,
           (data->>'updated_at')::timestamptz AS updated_at,
           CASE WHEN data->>'status' IN ('COMPLETED','CANCELED','ERROR')
                THEN (data->>'updated_at')::timestamptz END AS completed_at
    FROM incoming b LEFT JOIN (
        SELECT broadcast_id, jsonb_agg(user_id ORDER BY user_id) AS ids, count(*)::int AS n,
               count(*) FILTER(WHERE status='SENT')::int AS sent,
               count(*) FILTER(WHERE status='FAILED')::int AS failed
        FROM new_recipients GROUP BY broadcast_id
    ) r ON r.broadcast_id=b.key::int
    LEFT JOIN broadcast_buttons k ON k.key=b.key
    WHERE b.kind='broadcasts' AND data->>'status'<>'DELETED';

-- Queryable fork data, separate from cabinet sessions and live notification queues.
CREATE OR REPLACE VIEW fork_import.devices AS
    SELECT key::int AS id, data->>'device_id' AS device_id,
           (data->>'telegram_id')::bigint AS telegram_id,
           (data->>'panel_user_id')::bigint AS panel_user_id,
           (data->>'panel_user_uuid')::uuid AS panel_user_uuid, data->>'short_uuid' AS short_uuid,
           (data->>'anon_traffic_bytes')::bigint AS anon_traffic_bytes,
           data->>'device_name' AS device_name, data->>'device_type' AS device_type,
           data->>'platform' AS platform
    FROM fork_import.source_rows WHERE kind='linked_devices';
CREATE OR REPLACE VIEW fork_import.sessions AS
    SELECT key::int AS id, data->>'session_id' AS session_id, data->>'device_id' AS device_id,
           (data->>'verified_telegram_id')::bigint AS verified_telegram_id,
           (data->>'revoked_at')::timestamptz AS revoked_at, (data->>'had_push')::boolean AS had_push,
           (data->>'access_expires_at')::timestamptz AS access_expires_at,
           (data->>'refresh_expires_at')::timestamptz AS refresh_expires_at
    FROM fork_import.source_rows WHERE kind='device_sessions';
CREATE OR REPLACE VIEW fork_import.unresolved_sessions AS
    SELECT r.kind, r.key AS source_id, r.data->>'status' AS status
    FROM fork_import.source_rows r LEFT JOIN fork_import.sessions s
      ON s.session_id=r.data->>'device_session_id' AND s.device_id=r.data->>'device_id'
    WHERE r.kind IN ('auth_tokens','tv_pairing_codes') AND r.data->>'device_session_id' IS NOT NULL
      AND s.session_id IS NULL;
CREATE OR REPLACE VIEW fork_import.channel_rewards AS
    SELECT c.key::int AS claim_id, t.key::int AS task_id, (c.data->>'user_id')::int AS user_id,
           t.data AS task, c.data AS claim
    FROM fork_import.source_rows c JOIN fork_import.source_rows t
      ON t.kind='channel_tasks' AND t.key=c.data->>'task_id' WHERE c.kind='channel_claims';
CREATE OR REPLACE VIEW fork_import.subscription_history AS
    SELECT s.key::int AS id, (s.data->>'user_id')::int AS user_id,
           (s.data->>'panel_user_id')::int AS panel_user_id,
           (s.data->>'user_remna_id')::uuid AS panel_uuid, s.data->>'status' AS original_status,
           s.key IS NOT DISTINCT FROM u.data->>'current_subscription_id' AS is_current,
           (s.data->>'term_started_at')::timestamptz AS term_started_at,
           (s.data->>'free_trial')::boolean AS free_trial
    FROM fork_import.source_rows s JOIN fork_import.source_rows u
      ON u.kind='users' AND u.key=s.data->>'user_id' WHERE s.kind='subscriptions';

-- A candidate is evidence for review only. Never assign payments or grant credit by inference.
CREATE OR REPLACE VIEW fork_import.credit_review AS
WITH candidates AS (
    SELECT s.id AS subscription_id, s.status, t.id AS order_id,
           t.plan_snapshot->>'plan_id'=s.plan_snapshot->>'plan_id'
               AND t.duration_days=(s.plan_snapshot->>'duration_days')::int
               AND t.fulfilled_subscription_id IS NULL AS same_term,
           t.updated_at=s.created_at AS created_match,
           (r.data->>'term_started_at')::timestamptz=h.term_started_at AS term_match
    FROM subscriptions s JOIN fork_import.subscription_history h ON h.id=s.id AND h.is_current
    LEFT JOIN transactions t ON t.user_id=s.user_id AND t.status='PAID' AND NOT t.is_test
    LEFT JOIN fork_import.source_rows r ON r.kind='transactions' AND r.key=t.id::text
    WHERE NOT s.is_trial AND NOT EXISTS (
        SELECT FROM credit_segments cs WHERE cs.subscription_id=s.id AND cs.payment_key IS NOT NULL
    )
)
SELECT subscription_id, status, count(order_id) AS paid_orders,
       count(*) FILTER (WHERE same_term) AS candidate_count,
       array_agg(order_id ORDER BY order_id) FILTER (WHERE same_term) AS candidate_ids,
       bool_or(same_term AND created_match) AS matched_creation,
       bool_or(same_term AND term_match) AS matched_start
FROM candidates GROUP BY subscription_id, status;

CREATE TEMP TABLE all_mappings AS
    SELECT source_table, source_id, target_table, target_id FROM fork_import.id_map
    WHERE source_table IN ('plans','plan_durations','plan_prices','payment_gateways','ad_links','settings')
    UNION ALL SELECT 'users', id, 'users', id FROM new_users
    UNION ALL SELECT 'users', user_id, 'user_registrations', user_id FROM new_registrations
    UNION ALL SELECT 'subscriptions', id, 'subscriptions', id FROM new_subs
    UNION ALL SELECT 'subscriptions', subscription_id, 'credit_segments', id FROM new_segments
    UNION ALL SELECT 'transactions', id, 'transactions', id FROM new_orders
    UNION ALL SELECT 'promocodes', id, 'promocodes', id FROM new_codes
    UNION ALL SELECT 'promocode_activations', id, 'promocode_activations', id FROM new_activations
    UNION ALL SELECT 'referrals', id, 'referrals', id FROM new_refs
    UNION ALL SELECT 'referral_rewards', id, 'referral_rewards', id FROM new_rewards
    UNION ALL SELECT 'broadcasts', id, 'broadcasts', id FROM new_broadcasts
    UNION ALL SELECT 'broadcast_messages', id, 'broadcast_recipients', id FROM new_recipients;

DO $$
BEGIN
    PERFORM pg_temp.apply_rows('new_assets','fork_import.assets');
    PERFORM pg_temp.apply_rows('new_users','public.users');
    PERFORM pg_temp.apply_rows('new_registrations','public.user_registrations');
    PERFORM pg_temp.apply_rows('new_oauth','public.oauth_settings');
    PERFORM pg_temp.apply_rows('new_subs','public.subscriptions');
    PERFORM pg_temp.apply_rows('new_segments','public.credit_segments');
    PERFORM pg_temp.apply_rows('new_orders','public.transactions');
    PERFORM pg_temp.apply_rows('new_codes','public.promocodes');
    PERFORM pg_temp.apply_rows('new_activations','public.promocode_activations');
    PERFORM pg_temp.apply_rows('new_refs','public.referrals');
    PERFORM pg_temp.apply_rows('new_rewards','public.referral_rewards');
    PERFORM pg_temp.apply_rows('new_broadcasts','public.broadcasts');
    PERFORM pg_temp.apply_rows('new_recipients','public.broadcast_recipients');
    PERFORM pg_temp.apply_rows('all_mappings','fork_import.id_map');
END $$;
-- data checks
COMMIT;
