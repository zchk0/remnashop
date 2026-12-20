-- Only this API uses this search path. Do not alter the search path of the 1.2.1 services.
CREATE TABLE profile (
    user_id integer PRIMARY KEY REFERENCES public.users ON DELETE CASCADE,
    current_subscription_id integer REFERENCES public.subscriptions ON DELETE SET NULL,
    billing_email varchar(255), is_language_manual boolean NOT NULL DEFAULT false,
    is_rules_accepted boolean NOT NULL DEFAULT false, ad_link_id integer,
    ad_link_channel varchar(16)
);
CREATE TABLE subscription_extra (
    subscription_id integer PRIMARY KEY REFERENCES public.subscriptions ON DELETE CASCADE,
    panel_user_id integer NOT NULL, user_remna_id uuid, term_started_at timestamptz,
    free_trial boolean, addon_devices int, addon_traffic int, snapshot jsonb
);
CREATE TABLE plan_flags (
    plan_id integer PRIMARY KEY REFERENCES public.plans ON DELETE CASCADE,
    show_duration_discount boolean NOT NULL
);
CREATE TABLE promo_flags (
    promocode_id integer PRIMARY KEY REFERENCES public.promocodes ON DELETE CASCADE,
    deleted_at timestamptz, reset_traffic boolean NOT NULL, yearly_reward_key varchar(32) UNIQUE,
    plan_snapshot jsonb
);

-- No email credential, login, permission or admin session is exposed to the device app.
CREATE VIEW users AS
SELECT u.id, u.telegram_id, 'telegram'::varchar AS auth_type, u.email,
       (SELECT billing_email FROM profile WHERE user_id=u.id) AS billing_email,
       NULL::varchar AS password_hash, u.email IS NOT NULL AS is_email_verified,
       NULL::varchar AS pending_email, NULL::varchar AS email_verification_code_hash,
       NULL::timestamptz AS email_verification_expires_at, u.username, u.referral_code,
       u.name, u.role::text::tobevpn.user_role AS role, u.language::text::tobevpn.locale AS language,
       coalesce((SELECT is_language_manual FROM profile WHERE user_id=u.id),false) AS is_language_manual,
       u.personal_discount, u.purchase_discount, u.points::int AS points,
       u.is_blocked, NULL::uuid AS source_block_id, u.is_bot_blocked,
       coalesce((SELECT is_rules_accepted FROM profile WHERE user_id=u.id),false) AS is_rules_accepted,
       u.is_trial_available,
       coalesce((SELECT channel::text FROM public.ad_link_attributions WHERE user_id=u.id),
                (SELECT ad_link_channel FROM profile WHERE user_id=u.id)) AS ad_link_channel,
       coalesce((SELECT ad_link_id FROM public.ad_link_attributions WHERE user_id=u.id),
                (SELECT ad_link_id FROM profile WHERE user_id=u.id)) AS ad_link_id,
       u.referral_code_reset_at,
       (SELECT s.id FROM public.subscriptions s WHERE s.user_id=u.id AND s.status<>'DELETED'
        ORDER BY (s.id=(SELECT current_subscription_id FROM profile WHERE user_id=u.id)) DESC NULLS LAST,
                 (s.status='ACTIVE') DESC, s.created_at DESC, s.id DESC LIMIT 1) AS current_subscription_id,
       u.created_at, u.updated_at
FROM public.users u WHERE u.deleted_at IS NULL AND u.telegram_id IS NOT NULL;

CREATE VIEW plans AS
SELECT p.id,p.public_code,p.name,p.description,p.tag,p.type::text::plan_type AS type,
       p.availability::text::plan_availability AS availability,
       p.traffic_limit_strategy::text::plan_traffic_limit_strategy AS traffic_limit_strategy,
       p.traffic_limit::bigint AS traffic_limit,p.device_limit,p.allowed_telegram_ids,
       p.allowed_emails,p.internal_squads,p.external_squad,p.order_index,p.is_active,p.is_trial,
       p.allow_renewal AS renewal_enabled,
       coalesce((SELECT show_duration_discount FROM plan_flags WHERE plan_id=p.id),false)
           AS show_duration_discount,p.created_at,p.updated_at
FROM public.plans p;
CREATE VIEW plan_durations AS SELECT id,plan_id,days,order_index FROM public.plan_durations;
CREATE VIEW plan_prices AS
SELECT -d.id AS id, d.id AS plan_duration_id, coalesce(
    (SELECT anchor_currency::text FROM public.pricing_settings WHERE id=1),'USD'
)::tobevpn.currency AS currency, d.base_price AS price FROM public.plan_durations d
UNION ALL SELECT id,plan_duration_id,currency::text::tobevpn.currency,price
FROM public.plan_price_overrides;

CREATE FUNCTION legacy_snapshot(s jsonb) RETURNS jsonb
LANGUAGE sql STABLE STRICT AS $$
    SELECT (s - ARRAY['plan_id','public_code','price_paid','currency','duration_days',
                       'names','icon_emoji_id','icon_emoji_fallback']) || jsonb_build_object(
        'id', (s->>'plan_id')::int, 'duration', (s->>'duration_days')::int,
        'type',coalesce((SELECT type::text FROM public.plans WHERE id=(s->>'plan_id')::int),'BOTH'))
$$;

CREATE VIEW subscriptions AS
SELECT s.id,s.user_id,s.remnawave_user_id::bigint AS panel_user_id,
       (SELECT user_remna_id FROM subscription_extra
        WHERE subscription_id=s.id AND panel_user_id=s.remnawave_user_id) AS user_remna_id,
       s.status::text::subscription_status AS status,s.is_trial,
       s.paused_by_channel_leave AS disabled_by_channel_leave,
       (SELECT free_trial FROM subscription_extra WHERE subscription_id=s.id) AS free_trial,
       s.term_anchor_day,(SELECT term_started_at FROM subscription_extra WHERE subscription_id=s.id)
           AS term_started_at,s.panel_created_at,s.grace_started_at,
       (SELECT addon_devices FROM subscription_extra WHERE subscription_id=s.id) AS addon_devices,
       (SELECT addon_traffic FROM subscription_extra WHERE subscription_id=s.id) AS addon_traffic,
       s.grace_until,s.grace_ended_at,s.expiry_disabled_at,s.expiry_disable_warned_at,
       s.expiry_disable_handled_at,s.traffic_limit::bigint AS traffic_limit,s.device_limit,
       s.traffic_limit_strategy::text::plan_traffic_limit_strategy AS traffic_limit_strategy,
       s.tag,s.internal_squads,s.external_squad,s.expire_at,s.url,
       coalesce((SELECT snapshot FROM subscription_extra WHERE subscription_id=s.id
          AND snapshot->>'id'=s.plan_snapshot->>'plan_id'),'{}'::jsonb)
          || legacy_snapshot(s.plan_snapshot) AS plan_snapshot,
       s.device_single_reset_at,s.device_all_reset_at,s.link_reset_at,s.created_at,s.updated_at
FROM public.subscriptions s;

CREATE VIEW payment_gateways AS
SELECT id,order_index,type::text::tobevpn.payment_gateway_type AS type,
    (CASE WHEN type='TELEGRAM_STARS' THEN 'XTR' ELSE 'RUB' END)::tobevpn.currency AS currency,
    is_active AND telegram_enabled AS is_active, NULL::text AS settings
FROM public.payment_gateways WHERE type::text IN (
    SELECT unnest(enum_range(NULL::tobevpn.payment_gateway_type))::text
);
CREATE VIEW promocodes AS
SELECT p.id,p.code,p.is_active,(SELECT deleted_at FROM promo_flags WHERE promocode_id=p.id) AS deleted_at,
       p.reward_type::text::promocode_reward_type AS reward_type,p.reward,
       (SELECT plan_snapshot FROM promo_flags WHERE promocode_id=p.id) AS plan_snapshot,
       p.availability::text::promocode_availability AS availability,coalesce(p.allowed_user_ids,'[]') AS allowed_user_ids,
       p.prior_customers_only,p.expires_at,p.max_activations,p.is_reusable,
       coalesce((SELECT reset_traffic FROM promo_flags WHERE promocode_id=p.id),false) AS reset_traffic,
       (SELECT yearly_reward_key FROM promo_flags WHERE promocode_id=p.id) AS yearly_reward_key,
       p.created_at,p.updated_at FROM public.promocodes p;
CREATE VIEW referrals AS
SELECT id,referrer_id,referred_id,(ARRAY['FIRST','SECOND','THIRD'])[level]::referral_level AS level,
       created_at,updated_at,NULL::timestamptz AS detached_at FROM public.referrals;
CREATE VIEW referral_rewards AS
SELECT id,referral_id,referrer_id AS user_id,type::text::referral_reward_type AS type,
       amount::int AS amount,reversed_at IS NULL AS is_issued,NULL::uuid AS payment_id,
       false AS banked,NULL::int AS payment_level,created_at,updated_at FROM public.referral_rewards;
