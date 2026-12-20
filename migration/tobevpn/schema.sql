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
