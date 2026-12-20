-- Snapshot 0075. Send application data, never auth credentials or pending delivery jobs.
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL TIME ZONE 'UTC';
DO $$
BEGIN
    IF (SELECT array_agg(version_num::text) FROM alembic_version) IS DISTINCT FROM ARRAY['0075']
        OR EXISTS (SELECT FROM users WHERE auth_type::text <> 'telegram'
                   OR email IS NOT NULL OR password_hash IS NOT NULL)
        OR EXISTS (SELECT FROM event_outbox WHERE status::text <> 'done')
        OR EXISTS (SELECT FROM recurring_payments) OR EXISTS (SELECT FROM recurring_payment_events)
        OR EXISTS (SELECT FROM yookassa_mandates) OR EXISTS (SELECT FROM bonus_withdrawals)
        OR EXISTS (SELECT FROM tobevpn_push_deliveries) OR EXISTS (SELECT FROM yearly_reward_grants)
        OR EXISTS (SELECT FROM user_oauth_providers) OR EXISTS (SELECT FROM subscription_device_names)
    THEN RAISE EXCEPTION 'rehearsal: different source or jobs require review'; END IF;
END $$;

COPY (
    SELECT 'users' AS kind, id::text AS key, to_jsonb(u) - ARRAY[
        'password_hash','email_verification_code_hash','pending_email','email_verification_expires_at'
    ] AS data FROM users u
    UNION ALL SELECT 'subscriptions', id::text, to_jsonb(s) FROM subscriptions s
    UNION ALL SELECT 'transactions', id::text, to_jsonb(t) FROM transactions t
    UNION ALL SELECT 'promocodes', id::text, to_jsonb(p) FROM promocodes p
    UNION ALL SELECT 'promocode_activations', id::text, to_jsonb(a) FROM promocode_activations a
    UNION ALL SELECT 'referrals', id::text, to_jsonb(r) FROM referrals r
    UNION ALL SELECT 'referral_rewards', id::text, to_jsonb(r) FROM referral_rewards r
    UNION ALL SELECT 'channel_tasks', id::text, to_jsonb(t) FROM channel_tasks t
    UNION ALL SELECT 'channel_claims', id::text, to_jsonb(c) FROM channel_claims c
    UNION ALL SELECT 'linked_devices', id::text, to_jsonb(d) FROM linked_devices d
    UNION ALL SELECT 'device_sessions', id::text,
        (to_jsonb(s) - ARRAY['access_token_hash','refresh_token_hash','integrity_token_hash','push_token'])
        || jsonb_build_object('had_push', push_token IS NOT NULL) FROM device_sessions s
    UNION ALL SELECT 'auth_tokens', id::text, to_jsonb(t) - 'token' FROM auth_tokens t
    UNION ALL SELECT 'tv_pairing_codes', id::text, to_jsonb(t) - 'code' FROM tv_pairing_codes t
    UNION ALL SELECT 'tobevpn_notifications', id::text, to_jsonb(n) FROM tobevpn_notifications n
    UNION ALL SELECT 'tobevpn_notification_recipients', jsonb_build_array(notification_id,user_id)::text,
        to_jsonb(n) FROM tobevpn_notification_recipients n
    UNION ALL SELECT 'tobevpn_notification_reads', jsonb_build_array(notification_id,reader)::text,
        to_jsonb(n) FROM tobevpn_notification_reads n
    UNION ALL SELECT 'event_log', id::text, to_jsonb(e) FROM event_log e
    UNION ALL SELECT 'event_outbox', id::text, to_jsonb(e) FROM event_outbox e
    UNION ALL SELECT 'broadcasts', id::text, to_jsonb(b) FROM broadcasts b
    UNION ALL SELECT 'broadcast_messages', id::text, to_jsonb(m) FROM broadcast_messages m
    UNION ALL SELECT 'broadcast_deliveries', jsonb_build_array(campaign_id,telegram_id)::text,
        to_jsonb(d) FROM broadcast_deliveries d
    UNION ALL SELECT 'broadcast_recipient_deliveries',
        jsonb_build_array(campaign_id,channel,recipient_id)::text, to_jsonb(d)
        FROM broadcast_recipient_deliveries d
    UNION ALL SELECT 'shop_extensions', id::text, jsonb_build_object(
        'menu', menu, 'earning', earning, 'notifications', notifications) FROM settings
    ORDER BY 1, 2
) TO STDOUT;
COMMIT;
