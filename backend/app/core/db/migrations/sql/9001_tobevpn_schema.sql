-- Fork-only tables and enum types from 0075. Install in the tobevpn schema.
CREATE TYPE currency AS ENUM ('USD', 'XTR', 'RUB');

CREATE TYPE payment_gateway_type AS ENUM ('TELEGRAM_STARS', 'YOOKASSA', 'YOOMONEY', 'VALUTIX', 'CRYPTOMUS', 'HELEKET', 'CRYPTOPAY', 'FREEKASSA', 'MULENPAY', 'PAYMASTER', 'PLATEGA', 'ROBOKASSA', 'URLPAY', 'WATA', 'FLIPPAY', 'RIVARAPAY');

CREATE TYPE plan_type AS ENUM ('TRAFFIC', 'DEVICES', 'BOTH', 'UNLIMITED');

CREATE TYPE plan_availability AS ENUM ('ALL', 'NEW', 'EXISTING', 'INVITED', 'ALLOWED', 'LINK');

CREATE TYPE plan_traffic_limit_strategy AS ENUM ('NO_RESET', 'DAY', 'WEEK', 'MONTH', 'MONTH_ROLLING');

CREATE TYPE promocode_reward_type AS ENUM ('DURATION', 'TRAFFIC', 'DEVICES', 'SUBSCRIPTION', 'PERSONAL_DISCOUNT', 'PURCHASE_DISCOUNT');

CREATE TYPE promocode_availability AS ENUM ('ALL', 'NEW', 'EXISTING', 'INVITED', 'ALLOWED', 'ONE_PURCHASE');

CREATE TYPE promocodeactivationstatus AS ENUM ('PENDING', 'APPLIED', 'FAILED', 'REQUIRES_REVIEW');

CREATE TYPE promocoderemoteaction AS ENUM ('NONE', 'UPDATE_SUBSCRIPTION', 'CREATE_SUBSCRIPTION');

CREATE TYPE promocodeactivationeventstatus AS ENUM ('PENDING', 'SENT', 'FAILED');

CREATE TYPE user_role AS ENUM ('USER', 'PREVIEW', 'ADMIN', 'DEV', 'OWNER', 'SYSTEM');

CREATE TYPE locale AS ENUM ('AR', 'AZ', 'BE', 'BG', 'CS', 'DA', 'DE', 'EL', 'EN', 'ES', 'FA', 'FI', 'FR', 'HE', 'HI', 'HU', 'ID', 'IT', 'JA', 'KK', 'KO', 'MS', 'NL', 'NO', 'PL', 'PT', 'RO', 'RU', 'SR', 'SV', 'TG', 'TH', 'TR', 'UK', 'UZ', 'VI', 'ZH');

CREATE TYPE referral_level AS ENUM ('FIRST', 'SECOND', 'THIRD');

CREATE TYPE referral_reward_type AS ENUM ('POINTS', 'EXTRA_DAYS');

CREATE TYPE subscription_status AS ENUM ('ACTIVE', 'DISABLED', 'LIMITED', 'EXPIRED', 'DELETED');

CREATE TYPE transaction_status AS ENUM ('PENDING', 'COMPLETED', 'CANCELED', 'REFUNDED', 'FAILED');

CREATE TYPE purchase_type AS ENUM ('NEW', 'RENEW', 'CHANGE');

CREATE TABLE linked_devices (
    id SERIAL NOT NULL,
    device_id VARCHAR(128) NOT NULL,
    telegram_id BIGINT,
    panel_user_uuid TEXT,
    panel_user_id BIGINT,
    short_uuid TEXT,
    anon_traffic_bytes BIGINT NOT NULL,
    device_name VARCHAR(256),
    device_type VARCHAR(32),
    platform VARCHAR(64),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    PRIMARY KEY (id)
);

CREATE UNIQUE INDEX ix_linked_devices_device_id ON linked_devices (device_id);

CREATE INDEX ix_linked_devices_panel_user_id ON linked_devices (panel_user_id);

CREATE INDEX ix_linked_devices_telegram_id ON linked_devices (telegram_id);

CREATE TABLE device_sessions (
    id SERIAL NOT NULL,
    device_id VARCHAR(128) NOT NULL,
    access_token_hash VARCHAR(64) NOT NULL,
    refresh_token_hash VARCHAR(64) NOT NULL,
    access_expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    refresh_expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    platform VARCHAR(64),
    integrity_token_hash TEXT,
    last_used_at TIMESTAMP WITH TIME ZONE,
    revoked_at TIMESTAMP WITH TIME ZONE,
    session_id UUID DEFAULT gen_random_uuid() NOT NULL,
    verified_telegram_id BIGINT,
    push_token VARCHAR(512),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (push_token)
);

CREATE UNIQUE INDEX ix_device_sessions_access_token_hash ON device_sessions (access_token_hash);

CREATE UNIQUE INDEX ix_device_sessions_device_id ON device_sessions (device_id);

CREATE UNIQUE INDEX ix_device_sessions_refresh_token_hash ON device_sessions (refresh_token_hash);

CREATE TABLE auth_tokens (
    id SERIAL NOT NULL,
    token VARCHAR(256) NOT NULL,
    device_id VARCHAR(128) NOT NULL,
    status VARCHAR(16) NOT NULL,
    telegram_id BIGINT,
    short_uuid TEXT,
    panel_user_uuid TEXT,
    panel_user_id BIGINT,
    device_session_id UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_auth_tokens_device_id ON auth_tokens (device_id);

CREATE INDEX ix_auth_tokens_panel_user_id ON auth_tokens (panel_user_id);

CREATE INDEX ix_auth_tokens_status ON auth_tokens (status);

CREATE UNIQUE INDEX ix_auth_tokens_token ON auth_tokens (token);

CREATE TABLE tv_pairing_codes (
    id SERIAL NOT NULL,
    code VARCHAR(32) NOT NULL,
    device_id VARCHAR(128) NOT NULL,
    status VARCHAR(16) NOT NULL,
    telegram_id BIGINT,
    device_session_id UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    PRIMARY KEY (id)
);

CREATE UNIQUE INDEX ix_tv_pairing_codes_code ON tv_pairing_codes (code);

CREATE INDEX ix_tv_pairing_codes_device_id ON tv_pairing_codes (device_id);

CREATE INDEX ix_tv_pairing_codes_status ON tv_pairing_codes (status);

CREATE TABLE tobevpn_notifications (
    id UUID NOT NULL,
    title VARCHAR(100) NOT NULL,
    body TEXT NOT NULL,
    action VARCHAR(16),
    is_public BOOLEAN NOT NULL,
    guests_only BOOLEAN DEFAULT false NOT NULL,
    scheduled_delivery JSONB,
    published_at TIMESTAMP WITH TIME ZONE NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_tobevpn_notifications_installation_audience CHECK (NOT (is_public AND guests_only))
);

CREATE INDEX ix_tobevpn_notifications_expires_at ON tobevpn_notifications (expires_at);

CREATE INDEX ix_tobevpn_notifications_published_at ON tobevpn_notifications (published_at);

CREATE TABLE tobevpn_notification_recipients (
    notification_id UUID NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (notification_id, user_id),
    FOREIGN KEY(notification_id) REFERENCES tobevpn_notifications (id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES public.users (id) ON DELETE CASCADE
);

CREATE INDEX ix_tobevpn_recipient_user_notification ON tobevpn_notification_recipients (user_id, notification_id);

CREATE TABLE tobevpn_notification_reads (
    notification_id UUID NOT NULL,
    reader VARCHAR(40) NOT NULL,
    read_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (notification_id, reader),
    FOREIGN KEY(notification_id) REFERENCES tobevpn_notifications (id) ON DELETE CASCADE
);

CREATE TABLE tobevpn_push_deliveries (
    id SERIAL NOT NULL,
    notification_id UUID NOT NULL,
    device_id VARCHAR(128) NOT NULL,
    device_session_id UUID NOT NULL,
    available_at TIMESTAMP WITH TIME ZONE NOT NULL,
    attempts SMALLINT DEFAULT '0' NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (notification_id, device_id),
    FOREIGN KEY(notification_id) REFERENCES tobevpn_notifications (id) ON DELETE CASCADE
);

CREATE INDEX ix_tobevpn_push_deliveries_due ON tobevpn_push_deliveries (available_at, id);

CREATE TABLE settings (
    id SERIAL NOT NULL,
    default_currency currency NOT NULL,
    earning JSONB NOT NULL,
    access JSONB NOT NULL,
    requirements JSONB NOT NULL,
    notifications JSONB NOT NULL,
    referral JSONB NOT NULL,
    menu JSONB NOT NULL,
    backup JSONB NOT NULL,
    blacklist JSONB NOT NULL,
    extra JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    PRIMARY KEY (id)
);

CREATE TABLE channel_tasks (
    id SERIAL NOT NULL,
    title VARCHAR NOT NULL,
    channel_id BIGINT NOT NULL,
    channel_url VARCHAR NOT NULL,
    days INTEGER NOT NULL,
    reset_traffic BOOLEAN NOT NULL,
    discount INTEGER NOT NULL,
    max_claims INTEGER,
    active BOOLEAN NOT NULL,
    deleted BOOLEAN NOT NULL,
    plan_id INTEGER,
    trial_plan_id INTEGER,
    trial_days INTEGER,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT valid_task_reward CHECK (days >= 0 AND discount BETWEEN 0 AND 100),
    CONSTRAINT valid_task_capacity CHECK (max_claims IS NULL OR max_claims > 0),
    CONSTRAINT valid_task_trial_days CHECK (trial_days IS NULL OR trial_days > 0),
    FOREIGN KEY(plan_id) REFERENCES public.plans (id) ON DELETE RESTRICT,
    FOREIGN KEY(trial_plan_id) REFERENCES public.plans (id) ON DELETE RESTRICT
);

CREATE TABLE channel_claims (
    id SERIAL NOT NULL,
    task_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    payload JSONB NOT NULL,
    status VARCHAR NOT NULL,
    subscription_applied BOOLEAN NOT NULL,
    reset_started BOOLEAN NOT NULL,
    reset_applied BOOLEAN NOT NULL,
    completed_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_channel_claim_user UNIQUE (task_id, user_id),
    FOREIGN KEY(task_id) REFERENCES channel_tasks (id) ON DELETE RESTRICT,
    FOREIGN KEY(user_id) REFERENCES public.users (id) ON DELETE CASCADE
);

CREATE INDEX ix_channel_claims_completed_at ON channel_claims (completed_at) WHERE status = 'completed';

CREATE INDEX ix_channel_claims_user_id ON channel_claims (user_id);

CREATE TABLE event_outbox (
    id BIGSERIAL NOT NULL,
    kind VARCHAR NOT NULL,
    source_id UUID NOT NULL,
    user_id INTEGER NOT NULL,
    payload JSONB NOT NULL,
    status VARCHAR NOT NULL,
    attempts INTEGER NOT NULL,
    due_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_event_outbox_source UNIQUE (kind, source_id)
);

CREATE INDEX ix_event_outbox_due ON event_outbox (status, due_at);

CREATE TABLE event_log (
    id BIGSERIAL NOT NULL,
    kind VARCHAR NOT NULL,
    source_id UUID NOT NULL,
    user_id INTEGER NOT NULL,
    status VARCHAR NOT NULL,
    attempt INTEGER NOT NULL,
    reason VARCHAR,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_event_log_created ON event_log (created_at);

CREATE INDEX ix_event_log_source ON event_log (source_id, id);

CREATE TABLE yearly_reward_grants (
    user_id INTEGER NOT NULL,
    campaign_year INTEGER NOT NULL,
    promocode_id INTEGER NOT NULL,
    issued_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (user_id, campaign_year),
    FOREIGN KEY(user_id) REFERENCES public.users (id) ON DELETE CASCADE,
    FOREIGN KEY(promocode_id) REFERENCES public.promocodes (id) ON DELETE RESTRICT
);

CREATE INDEX ix_yearly_reward_grants_promocode_id ON yearly_reward_grants (promocode_id);

CREATE TABLE promocode_activations (
    id SERIAL NOT NULL,
    promocode_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    activated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('UTC', now()) NOT NULL,
    code_snapshot VARCHAR NOT NULL,
    reward_type_snapshot promocode_reward_type NOT NULL,
    reward_snapshot INTEGER,
    plan_snapshot JSONB,
    request_id UUID,
    status VARCHAR(16) DEFAULT 'APPLIED' NOT NULL,
    remote_action VARCHAR(32) DEFAULT 'NONE' NOT NULL,
    target_remna_id UUID,
    target_panel_user_id BIGINT,
    target_subscription_id INTEGER,
    target_short_uuid VARCHAR(32),
    reset_traffic BOOLEAN DEFAULT false NOT NULL,
    last_error TEXT,
    attempt_count INTEGER DEFAULT 0 NOT NULL,
    next_retry_at TIMESTAMP WITH TIME ZONE,
    event_status VARCHAR(16),
    event_attempt_count INTEGER DEFAULT 0 NOT NULL,
    event_next_retry_at TIMESTAMP WITH TIME ZONE,
    event_last_error TEXT,
    event_sent_at TIMESTAMP WITH TIME ZONE,
    PRIMARY KEY (id),
    FOREIGN KEY(promocode_id) REFERENCES public.promocodes (id) ON DELETE RESTRICT,
    FOREIGN KEY(user_id) REFERENCES public.users (id) ON DELETE CASCADE,
    FOREIGN KEY(target_subscription_id) REFERENCES public.subscriptions (id) ON DELETE SET NULL
);

CREATE INDEX ix_promocode_activations_event_due ON promocode_activations (event_status, event_next_retry_at);

CREATE INDEX ix_promocode_activations_promocode_id ON promocode_activations (promocode_id);

CREATE UNIQUE INDEX ix_promocode_activations_request_id ON promocode_activations (request_id) WHERE request_id IS NOT NULL;

CREATE INDEX ix_promocode_activations_retry_due ON promocode_activations (status, next_retry_at);

CREATE INDEX ix_promocode_activations_status ON promocode_activations (status);

CREATE INDEX ix_promocode_activations_target_panel_user_id ON promocode_activations (target_panel_user_id);

CREATE INDEX ix_promocode_activations_target_remna_id ON promocode_activations (target_remna_id);

CREATE INDEX ix_promocode_activations_target_subscription_id ON promocode_activations (target_subscription_id);

CREATE INDEX ix_promocode_activations_user_id ON promocode_activations (user_id);

CREATE UNIQUE INDEX uq_promocode_activations_pending_user ON promocode_activations (user_id) WHERE status IN ('PENDING', 'FAILED', 'REQUIRES_REVIEW');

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

-- Orders of the imported shop: what it knew and public.transactions has no column for.
CREATE TABLE order_history (
    order_id integer PRIMARY KEY REFERENCES public.transactions(id) ON DELETE CASCADE,
    fulfilled_at timestamptz, paid_at timestamptz, term_started_at timestamptz,
    issued_by bigint, issue_reason varchar, issued_at timestamptz, paid_after_issue_at timestamptz,
    snapshot jsonb, method text, display_name text, pricing jsonb, import_status text
);

CREATE VIEW transactions AS
SELECT t.id,t.idempotency_key AS payment_id,t.user_id,
       (CASE WHEN t.status='PAID' THEN 'COMPLETED' ELSE t.status::text END)::transaction_status AS status,
       t.is_test,t.purchase_type::text::purchase_type AS purchase_type,
       t.gateway_type::text::tobevpn.payment_gateway_type AS gateway_type,
       coalesce(h.display_name,t.gateway_type::text) AS gateway_display_name,
       coalesce(h.method,t.payment_method::text) AS payment_method,
       t.external_payment_id AS provider_payment_id,t.gateway_account,h.issued_by,
       h.issue_reason,h.issued_at,h.paid_after_issue_at,
       CASE WHEN h.order_id IS NULL OR h.import_status<>t.status::text THEN t.fulfilled_at ELSE h.fulfilled_at END AS fulfilled_at,
       CASE WHEN h.order_id IS NULL OR h.import_status<>t.status::text THEN t.paid_at ELSE h.paid_at END AS paid_at,h.term_started_at,
       t.fulfilled_subscription_id AS issued_subscription_id,t.added_days,
       coalesce(h.pricing, jsonb_build_object('plan_amount',t.plan_snapshot->'price_paid',
                          'method_markup_percent',t.method_markup_percent,'min_amount_raise',t.min_amount_raise,
                          'plan_discount_percent',t.plan_discount_percent,'change_credit',t.change_credit,
                          'customer_markup',t.markup_percent,'discount_source',lower(t.discount_source::text),
                          'original_amount',t.base_price,'final_amount',t.final_price,
                          'discount_percent',t.discount_percent)) AS pricing,
       t.currency::text::tobevpn.currency AS currency,coalesce(h.snapshot,legacy_snapshot(t.plan_snapshot)) AS plan_snapshot,
       t.created_at,t.updated_at
FROM public.transactions t LEFT JOIN order_history h ON h.order_id=t.id;

-- An activation in either table is mirrored into the other one once.
CREATE FUNCTION record_activation() RETURNS trigger LANGUAGE plpgsql SET search_path=tobevpn,public AS $$
BEGIN
    IF pg_trigger_depth()=1 AND NEW.status='APPLIED' AND (TG_OP='INSERT' OR OLD.status<>'APPLIED') THEN
        INSERT INTO public.promocode_activations(promocode_id,user_id,subscription_id,activated_at)
        VALUES(NEW.promocode_id,NEW.user_id,NEW.target_subscription_id,NEW.activated_at);
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER record_activation AFTER INSERT OR UPDATE OF status ON promocode_activations
FOR EACH ROW EXECUTE FUNCTION record_activation();

CREATE FUNCTION tobevpn.receive_activation() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF pg_trigger_depth()>1 THEN RETURN NEW; END IF;
    INSERT INTO tobevpn.promocode_activations(promocode_id,user_id,target_subscription_id,
        activated_at,code_snapshot,reward_type_snapshot,reward_snapshot,status,remote_action)
    SELECT id,NEW.user_id,NEW.subscription_id,NEW.activated_at,code,
        reward_type::text::tobevpn.promocode_reward_type,reward,'APPLIED','NONE'
    FROM public.promocodes WHERE id=NEW.promocode_id;
    RETURN NEW;
END $$;

CREATE TRIGGER tobevpn_receive_activation AFTER INSERT ON public.promocode_activations
FOR EACH ROW EXECUTE FUNCTION tobevpn.receive_activation();

-- All claims are serialized on the promocode row. Rows of the apps include reservations;
-- mirrored APPLIED rows are counted once.
CREATE FUNCTION tobevpn.claim_refusal(pid integer, uid integer) RETURNS text
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    promo public.promocodes%ROWTYPE;
    yearly boolean;
    taken bigint;
    used boolean;
    unresolved boolean;
BEGIN
    SELECT * INTO STRICT promo FROM public.promocodes WHERE id=pid FOR UPDATE;
    yearly := EXISTS (SELECT FROM tobevpn.promo_flags
                      WHERE promocode_id=pid AND yearly_reward_key IS NOT NULL);
    IF yearly AND NOT EXISTS (SELECT FROM tobevpn.yearly_reward_grants
                              WHERE promocode_id=pid AND user_id=uid)
    THEN RETURN 'PROMOCODE_NOT_AVAILABLE'; END IF;

    SELECT count(*),bool_or(user_id=uid),bool_or(user_id=uid AND status<>'APPLIED')
    INTO taken,used,unresolved FROM tobevpn.promocode_activations WHERE promocode_id=pid;
    IF unresolved THEN RETURN 'PROMOCODE_NOT_AVAILABLE'; END IF;
    IF used AND (yearly OR NOT promo.is_reusable) THEN RETURN 'PROMOCODE_ALREADY_ACTIVATED'; END IF;
    IF taken>=promo.max_activations THEN RETURN 'PROMOCODE_LIMIT_REACHED'; END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION tobevpn.check_claim() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE refusal text;
BEGIN
    refusal := tobevpn.claim_refusal(NEW.promocode_id,NEW.user_id);
    IF refusal IS NOT NULL THEN RAISE EXCEPTION '%',refusal; END IF;
    RETURN NEW;
END $$;

-- The second insert is the mirror of the same claim. A status transition consumes no new slot.
CREATE TRIGGER check_upstream_claim BEFORE INSERT ON public.promocode_activations
FOR EACH ROW WHEN (pg_trigger_depth()=0) EXECUTE FUNCTION tobevpn.check_claim();
CREATE TRIGGER check_device_claim BEFORE INSERT ON tobevpn.promocode_activations
FOR EACH ROW WHEN (pg_trigger_depth()=0) EXECUTE FUNCTION tobevpn.check_claim();

CREATE FUNCTION write_profile() RETURNS trigger LANGUAGE plpgsql SET search_path=tobevpn,public AS $$
BEGIN
    PERFORM FROM public.users WHERE id=OLD.id FOR UPDATE;
    IF NOT EXISTS (SELECT FROM users u WHERE u.id=OLD.id AND u IS NOT DISTINCT FROM OLD) THEN
        RAISE EXCEPTION 'Stale profile' USING ERRCODE='40001';
    END IF;
    IF (to_jsonb(NEW) - ARRAY['billing_email','is_language_manual','is_rules_accepted',
        'current_subscription_id','language','points','is_trial_available','personal_discount',
        'purchase_discount','updated_at']) IS DISTINCT FROM
        (to_jsonb(OLD) - ARRAY['billing_email','is_language_manual','is_rules_accepted',
        'current_subscription_id','language','points','is_trial_available','personal_discount',
        'purchase_discount','updated_at']) THEN
        RAISE EXCEPTION 'Unsupported profile field';
    END IF;
    IF NEW.current_subscription_id IS NOT NULL AND NOT EXISTS (
        SELECT FROM public.subscriptions WHERE id=NEW.current_subscription_id AND user_id=OLD.id
        AND status<>'DELETED') THEN RAISE EXCEPTION 'Subscription owner mismatch'; END IF;
    UPDATE public.users SET language=NEW.language::text::public.locale,
        points=points+(NEW.points-OLD.points),is_trial_available=NEW.is_trial_available,
        personal_discount=NEW.personal_discount,purchase_discount=NEW.purchase_discount,
        updated_at=clock_timestamp() WHERE id=OLD.id;
    INSERT INTO profile(user_id,current_subscription_id,billing_email,is_language_manual,is_rules_accepted)
    VALUES(OLD.id,NEW.current_subscription_id,NEW.billing_email,NEW.is_language_manual,NEW.is_rules_accepted)
    ON CONFLICT(user_id) DO UPDATE SET current_subscription_id=excluded.current_subscription_id,
        billing_email=excluded.billing_email,is_language_manual=excluded.is_language_manual,
        is_rules_accepted=excluded.is_rules_accepted;
    SELECT * INTO NEW FROM users WHERE id=OLD.id;
    RETURN NEW;
END $$;
CREATE TRIGGER write_profile INSTEAD OF UPDATE ON users FOR EACH ROW EXECUTE FUNCTION write_profile();

CREATE FUNCTION write_subscription() RETURNS trigger LANGUAGE plpgsql SET search_path=tobevpn,public AS $$
DECLARE snap jsonb;
BEGIN
    IF TG_OP='UPDATE' THEN
        PERFORM FROM public.subscriptions WHERE id=OLD.id FOR UPDATE;
        IF NOT EXISTS (SELECT FROM subscriptions s WHERE s.id=OLD.id AND s IS NOT DISTINCT FROM OLD) THEN
            RAISE EXCEPTION 'Stale subscription' USING ERRCODE='40001';
        END IF;
        IF NEW.id<>OLD.id OR NEW.user_id<>OLD.user_id THEN RAISE EXCEPTION 'Immutable subscription owner'; END IF;
        IF NEW.panel_user_id IS DISTINCT FROM OLD.panel_user_id AND NEW.user_remna_id IS NOT DISTINCT FROM OLD.user_remna_id THEN
            NEW.user_remna_id:=NULL;
        END IF;
        SELECT plan_snapshot INTO snap FROM public.subscriptions WHERE id=OLD.id;
    END IF;
    IF TG_OP='INSERT' OR OLD.plan_snapshot IS DISTINCT FROM NEW.plan_snapshot THEN
        snap:=(NEW.plan_snapshot - ARRAY['id','type','duration','additional','renewal_id','panel_key']) ||
            jsonb_build_object('plan_id',(NEW.plan_snapshot->>'id')::int,
                'public_code',coalesce((SELECT public_code FROM public.plans WHERE id=(NEW.plan_snapshot->>'id')::int),''),
                'duration_days',(NEW.plan_snapshot->>'duration')::int,
                'price_paid',coalesce(snap->>'price_paid','0'),'currency',coalesce(snap->>'currency','RUB'));
    END IF;
    IF TG_OP='INSERT' THEN
        INSERT INTO public.subscriptions(user_id,remnawave_user_id,status,is_trial,traffic_limit,device_limit,
            traffic_limit_strategy,tag,internal_squads,external_squad,expire_at,url,plan_snapshot,
            paused_by_channel_leave,panel_created_at,term_anchor_day)
        VALUES(NEW.user_id,NEW.panel_user_id,NEW.status::text::subscriptionstatus,NEW.is_trial,
            NEW.traffic_limit,NEW.device_limit,NEW.traffic_limit_strategy::text::trafficlimitstrategy,
            NEW.tag,NEW.internal_squads,NEW.external_squad,NEW.expire_at,NEW.url,snap,
            coalesce(NEW.disabled_by_channel_leave,false),NEW.panel_created_at,NEW.term_anchor_day)
        RETURNING id INTO NEW.id;
    ELSE
        UPDATE public.subscriptions SET remnawave_user_id=NEW.panel_user_id,
            status=NEW.status::text::subscriptionstatus,is_trial=NEW.is_trial,
            traffic_limit=NEW.traffic_limit,device_limit=NEW.device_limit,
            traffic_limit_strategy=NEW.traffic_limit_strategy::text::trafficlimitstrategy,
            tag=NEW.tag,internal_squads=NEW.internal_squads,external_squad=NEW.external_squad,
            expire_at=NEW.expire_at,url=NEW.url,plan_snapshot=snap,
            paused_by_channel_leave=NEW.disabled_by_channel_leave,panel_created_at=NEW.panel_created_at,
            term_anchor_day=NEW.term_anchor_day,updated_at=clock_timestamp() WHERE id=OLD.id;
    END IF;
    UPDATE public.subscriptions SET device_single_reset_at=NEW.device_single_reset_at,
        device_all_reset_at=NEW.device_all_reset_at,link_reset_at=NEW.link_reset_at,
        grace_until=NEW.grace_until,grace_ended_at=NEW.grace_ended_at,grace_started_at=NEW.grace_started_at,
        expiry_disabled_at=NEW.expiry_disabled_at,expiry_disable_warned_at=NEW.expiry_disable_warned_at,
        expiry_disable_handled_at=NEW.expiry_disable_handled_at WHERE id=NEW.id;
    INSERT INTO subscription_extra VALUES(NEW.id,NEW.panel_user_id,NEW.user_remna_id,
        NEW.term_started_at,NEW.free_trial,NEW.addon_devices,NEW.addon_traffic,NEW.plan_snapshot)
    ON CONFLICT(subscription_id) DO UPDATE SET panel_user_id=excluded.panel_user_id,
        user_remna_id=excluded.user_remna_id,term_started_at=excluded.term_started_at,
        free_trial=excluded.free_trial,addon_devices=excluded.addon_devices,
        addon_traffic=excluded.addon_traffic,snapshot=excluded.snapshot;
    SELECT * INTO NEW FROM subscriptions WHERE id=NEW.id;
    RETURN NEW;
END $$;
CREATE TRIGGER write_subscription INSTEAD OF INSERT OR UPDATE ON subscriptions
FOR EACH ROW EXECUTE FUNCTION write_subscription();

CREATE FUNCTION attach_referral() RETURNS trigger LANGUAGE plpgsql SET search_path=tobevpn,public AS $$
DECLARE depth int:=array_position(ARRAY['FIRST','SECOND','THIRD'],NEW.level::text);
BEGIN
    IF TG_OP='INSERT' THEN
        INSERT INTO public.referrals(referrer_id,referred_id,level)
        VALUES(NEW.referrer_id,NEW.referred_id,depth) RETURNING id INTO NEW.id;
    ELSE
        UPDATE public.referrals SET level=depth,updated_at=now() WHERE id=OLD.id;
    END IF;
    SELECT * INTO NEW FROM referrals WHERE id=NEW.id;
    RETURN NEW;
END $$;
CREATE TRIGGER attach_referral INSTEAD OF INSERT OR UPDATE ON referrals
FOR EACH ROW EXECUTE FUNCTION attach_referral();

-- Merchant-managed mandates are deliberately outside the YooKassa worker's schedule.
CREATE TABLE tobevpn.platega_mandates (
    id uuid PRIMARY KEY,
    user_id integer REFERENCES public.users(id) ON DELETE SET NULL,
    subscription_id integer REFERENCES public.subscriptions(id) ON DELETE SET NULL,
    merchant_id text NOT NULL,
    provider_id uuid UNIQUE,
    status varchar(16) NOT NULL,
    terms jsonb NOT NULL,
    checkout_url text,
    created_at timestamptz NOT NULL DEFAULT now(),
    accepted_at timestamptz,
    cancelled_at timestamptz,
    next_charge_at timestamptz,
    CHECK (status IN ('OFFERED','CREATING','UNKNOWN','PENDING','ACTIVE','PAST_DUE','CANCELING','CANCELED','FAILED'))
);
CREATE UNIQUE INDEX platega_one_open_per_subscription
    ON tobevpn.platega_mandates(subscription_id)
    WHERE status IN ('CREATING','UNKNOWN','PENDING','ACTIVE','PAST_DUE','CANCELING');
CREATE INDEX platega_mandates_owner ON tobevpn.platega_mandates(user_id);

CREATE TABLE tobevpn.platega_charges (
    payment_id uuid PRIMARY KEY,
    mandate_id uuid NOT NULL REFERENCES tobevpn.platega_mandates(id)
);

ALTER TABLE tobevpn.platega_mandates ADD COLUMN first_charge_id uuid
    REFERENCES tobevpn.platega_charges(payment_id);

-- All ways of attaching or enabling a YooKassa mandate pass this check, including
-- asynchronous fulfillment. Platega enrollment takes the same advisory lock.
CREATE FUNCTION tobevpn.prevent_two_autopay_providers() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.enabled OR NEW.pending_transaction_id IS NOT NULL THEN
        PERFORM pg_advisory_xact_lock(17452814, NEW.subscription_id);
        IF EXISTS (
            SELECT
            FROM tobevpn.platega_mandates m
            LEFT JOIN public.transactions t ON t.idempotency_key=m.first_charge_id::text
            LEFT JOIN public.subscription_purchase_idempotency s ON s.key=t.idempotency_key
            WHERE (m.subscription_id=NEW.subscription_id
                   OR t.fulfilled_subscription_id=NEW.subscription_id
                   OR s.subscription_id=NEW.subscription_id)
                AND m.status IN ('CREATING','UNKNOWN','PENDING','ACTIVE','PAST_DUE','CANCELING')
        ) THEN
            RAISE EXCEPTION 'Stop Platega automatic renewal before starting YooKassa'
                USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER platega_excludes_yookassa
    BEFORE INSERT OR UPDATE OF enabled,pending_transaction_id ON public.recurring_payments
    FOR EACH ROW EXECUTE FUNCTION tobevpn.prevent_two_autopay_providers();

-- modules/tasker/reward.py answers the same question for one customer: change them together.
CREATE VIEW tobevpn.broadcast_task_audience AS
WITH claim_counts AS (
    SELECT task_id, count(*) AS n FROM tobevpn.channel_claims GROUP BY task_id
)
SELECT u.id AS user_id
FROM tobevpn.users u CROSS JOIN tobevpn.settings s
WHERE s.id=1 AND s.earning->>'enabled'='true'
  AND NOT u.is_blocked AND NOT u.is_bot_blocked
  AND CASE s.earning->>'audience'
      WHEN 'all' THEN true
      WHEN 'admins' THEN u.role::text IN ('ADMIN','DEV','OWNER','SYSTEM')
      WHEN 'selected' THEN coalesce(s.earning->'allowed_telegram_ids','[]'::jsonb)
                               @> jsonb_build_array(u.telegram_id)
      ELSE false END
  AND (
      EXISTS (SELECT FROM tobevpn.channel_claims c WHERE c.user_id=u.id AND c.status<>'completed')
      OR EXISTS (
          SELECT FROM tobevpn.channel_tasks t LEFT JOIN claim_counts c ON c.task_id=t.id
          WHERE t.active AND NOT t.deleted AND (t.max_claims IS NULL OR coalesce(c.n,0)<t.max_claims)
            AND (t.days>0 OR t.reset_traffic OR t.discount>0)
            AND (u.current_subscription_id IS NOT NULL OR (t.days=0 AND NOT t.reset_traffic)
                 OR (t.days>0 AND t.plan_id IS NOT NULL))
            AND NOT EXISTS (SELECT FROM tobevpn.channel_claims old
                            WHERE old.task_id=t.id AND old.user_id=u.id)
      )
  );

-- the images before 1070 start only on this version
CREATE TABLE revision(version int PRIMARY KEY);
INSERT INTO revision VALUES (9);

INSERT INTO settings (default_currency,earning,access,requirements,notifications,referral,menu,backup,
                      blacklist,extra)
VALUES ('RUB','{}','{}','{}','{}','{}','{}','{}','{}','{}');
