-- Dynamic controls for a frozen source. apply_rows also compares every projected column.
DO $$
BEGIN
    PERFORM pg_temp.require(
        (SELECT count(*) FROM users)=(SELECT count(*) FROM incoming WHERE kind='users')
        AND (SELECT count(*) FROM users WHERE role='OWNER')=1
        AND NOT EXISTS (SELECT FROM incoming r LEFT JOIN users u ON u.id::text=r.key
            WHERE r.kind='users' AND (u.telegram_id IS DISTINCT FROM (r.data->>'telegram_id')::bigint
                OR u.role::text IS DISTINCT FROM r.data->>'role' OR u.password_hash IS NOT NULL))
        AND (SELECT count(*) FROM subscriptions)=(SELECT count(*) FROM incoming
            WHERE kind='subscriptions' AND data->>'panel_user_id' IS NOT NULL)
        AND NOT EXISTS (SELECT FROM fork_import.subscription_history h LEFT JOIN subscriptions s ON h.id=s.id
            WHERE (h.panel_user_id IS NULL) <> (s.id IS NULL)
            OR (h.is_current AND (s.status::text IS DISTINCT FROM h.original_status
            OR s.remnawave_user_id IS DISTINCT FROM h.panel_user_id OR s.user_id IS DISTINCT FROM h.user_id))
            OR (NOT h.is_current AND s.status<>'DELETED')), 'account or subscription mismatch');
    PERFORM pg_temp.require(
        NOT EXISTS (SELECT FROM transactions t JOIN incoming r ON r.kind='transactions' AND r.key=t.id::text
            LEFT JOIN subscriptions s ON t.fulfilled_subscription_id=s.id
            WHERE t.idempotency_key IS DISTINCT FROM r.data->>'payment_id'
            OR t.final_price IS DISTINCT FROM (r.data#>>'{pricing,final_amount}')::numeric
            OR t.currency::text IS DISTINCT FROM r.data->>'currency'
            OR t.fulfilled_subscription_id IS DISTINCT FROM (r.data->>'issued_subscription_id')::int
            OR (t.fulfilled_subscription_id IS NOT NULL AND t.user_id IS DISTINCT FROM s.user_id)
            OR (t.status='PAID' AND (t.paid_at IS NULL OR t.fulfilled_at IS NULL)))
        AND NOT EXISTS (SELECT FROM incoming WHERE kind='transactions'
            AND data->>'gateway_type'='FLIPPAY' AND data->>'status' NOT IN ('CANCELED','FAILED'))
        AND NOT EXISTS (SELECT FROM payment_gateways WHERE is_active OR settings IS NOT NULL)
        AND NOT EXISTS (SELECT FROM access_settings WHERE payments_enabled)
        AND NOT EXISTS (SELECT FROM recurring_payments), 'payment mismatch');
    PERFORM pg_temp.require(
        (SELECT count(*) FROM fork_import.assets)=4
        AND (SELECT count(*) FROM fork_import.devices)=(SELECT count(*) FROM incoming WHERE kind='linked_devices')
        AND (SELECT count(*) FROM fork_import.sessions)=(SELECT count(*) FROM incoming WHERE kind='device_sessions')
        AND NOT EXISTS (SELECT FROM fork_import.source_rows WHERE kind IN ('auth_tokens','device_sessions','tv_pairing_codes')
            AND data ?| ARRAY['token','code','push_token','access_token_hash','refresh_token_hash','integrity_token_hash'])
        AND NOT EXISTS (SELECT FROM broadcast_recipients WHERE status NOT IN ('SENT','FAILED'))
        AND NOT EXISTS (SELECT FROM event_outbox) AND NOT EXISTS (SELECT FROM bot_settings)
        AND NOT EXISTS (SELECT FROM user_sessions) AND NOT EXISTS (SELECT FROM api_tokens)
        AND NOT EXISTS (SELECT FROM legal_acceptances) AND NOT EXISTS (SELECT FROM payment_waitlist),
        'device or delivery mismatch');
END $$;
