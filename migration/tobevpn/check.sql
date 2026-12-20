-- Disposable target only. Roll back probes including invalid ownership changes.
BEGIN;
SET LOCAL search_path=tobevpn,public;
DO $$
DECLARE uid int; sid int; old_limit int; alias uuid; anchor timestamptz; invalid_id int;
    activations int := (SELECT count(*) FROM fork_import.source_rows WHERE kind='promocode_activations');
BEGIN
    IF (SELECT count(*) FROM device_sessions)<>(SELECT count(*) FROM fork_import.sessions) OR EXISTS (
        SELECT FROM device_sessions WHERE revoked_at IS NULL OR push_token IS NOT NULL
            OR verified_telegram_id IS NOT NULL OR integrity_token_hash IS NOT NULL)
        OR EXISTS (SELECT FROM auth_tokens) OR EXISTS (SELECT FROM tv_pairing_codes)
        OR EXISTS (SELECT FROM event_outbox) OR EXISTS (SELECT FROM tobevpn_push_deliveries)
        OR (SELECT count(*) FROM order_history)<>(SELECT count(*) FROM public.transactions)
        OR EXISTS (SELECT FROM transactions t JOIN fork_import.source_rows r
            ON r.kind='transactions' AND r.key=t.id::text WHERE t.fulfilled_at IS DISTINCT FROM
                (r.data->>'fulfilled_at')::timestamptz OR t.paid_at IS DISTINCT FROM
                (r.data->>'paid_at')::timestamptz
                OR t.pricing IS DISTINCT FROM r.data->'pricing'
                OR t.payment_method IS DISTINCT FROM r.data->>'payment_method'
                OR t.gateway_display_name IS DISTINCT FROM coalesce(r.data->>'gateway_display_name',
                    r.data->>'gateway_type'))
        OR (SELECT count(*) FROM linked_devices)<>(SELECT count(*) FROM fork_import.devices)
        OR (SELECT count(*) FROM subscriptions)<>(SELECT count(*) FROM public.subscriptions) OR (SELECT count(*) FROM users)<>(SELECT count(*) FROM public.users)
        OR (SELECT count(*) FROM promocode_activations)<>activations
        OR (SELECT count(*) FROM tobevpn_notification_recipients)<>3
        OR (SELECT count(*) FROM tobevpn_notification_reads)<>1
        OR (SELECT count(*) FROM channel_claims)<>(SELECT count(*) FROM fork_import.source_rows WHERE kind='channel_claims')
        OR (SELECT count(*) FROM public.promocode_activations)<>activations
        OR (SELECT count(*) FROM users WHERE current_subscription_id IS NOT NULL)<>(SELECT count(*) FROM fork_import.subscription_history WHERE is_current)
        OR EXISTS (SELECT FROM linked_devices d JOIN fork_import.source_rows r
            ON r.kind='linked_devices' AND r.key=d.id::text WHERE to_jsonb(d)<>r.data)
        OR EXISTS (SELECT FROM users u JOIN fork_import.source_rows r ON r.kind='users'
            AND r.key=u.id::text WHERE u.current_subscription_id IS DISTINCT FROM
                (r.data->>'current_subscription_id')::int OR u.is_language_manual IS DISTINCT FROM
                (r.data->>'is_language_manual')::boolean OR u.ad_link_channel IS DISTINCT FROM
                r.data->>'ad_link_channel')
        OR EXISTS (SELECT FROM subscriptions s JOIN fork_import.source_rows r
            ON r.kind='subscriptions' AND r.key=s.id::text WHERE
            s.panel_user_id IS DISTINCT FROM (r.data->>'panel_user_id')::bigint OR
            s.user_remna_id IS DISTINCT FROM (r.data->>'user_remna_id')::uuid OR
            s.panel_created_at IS DISTINCT FROM (r.data->>'panel_created_at')::timestamptz)
    THEN RAISE EXCEPTION 'rehearsal: device import mismatch'; END IF;

    SELECT s.user_id,s.id,s.device_limit,s.user_remna_id,s.panel_created_at
        INTO STRICT uid,sid,old_limit,alias,anchor FROM subscriptions s JOIN users u
        ON u.current_subscription_id=s.id AND u.id=s.user_id WHERE s.user_remna_id IS NOT NULL LIMIT 1;
    UPDATE subscriptions SET device_limit=device_limit+1 WHERE id=sid;
    UPDATE users SET is_language_manual=true,language='EN' WHERE id=uid;
    INSERT INTO subscription_device_names(subscription_id,hwid,name) VALUES(sid,'test','test');
    IF NOT EXISTS (SELECT FROM public.subscriptions WHERE id=sid AND device_limit=old_limit+1)
        OR NOT EXISTS (SELECT FROM subscriptions WHERE id=sid AND user_remna_id=alias
            AND panel_created_at IS NOT DISTINCT FROM anchor)
        OR NOT EXISTS (SELECT FROM public.users WHERE id=uid AND language='EN')
        OR NOT EXISTS (SELECT FROM public.subscription_device_names WHERE subscription_id=sid AND hwid='test')
    THEN RAISE EXCEPTION 'rehearsal: partial write mismatch'; END IF;
    SELECT id INTO STRICT invalid_id FROM subscriptions WHERE user_id<>uid AND status<>'DELETED' LIMIT 1;
    BEGIN
        UPDATE users SET current_subscription_id=invalid_id WHERE id=uid;
        RAISE EXCEPTION 'rehearsal: cross-account subscription accepted';
    EXCEPTION WHEN raise_exception THEN
        IF SQLERRM<>'Subscription owner mismatch' THEN RAISE; END IF;
    END;
    DECLARE
        promo_id int;
        gift_id int;
        request uuid:=gen_random_uuid();
    BEGIN
        INSERT INTO public.promocodes(code,reward_type,reward,availability,is_reusable)
        VALUES(upper(gen_random_uuid()::text),'DURATION',1,'ALL',true) RETURNING id INTO promo_id;
        SELECT id INTO STRICT gift_id FROM promocodes WHERE yearly_reward_key IS NOT NULL LIMIT 1;
        BEGIN
            INSERT INTO public.promocode_activations(promocode_id,user_id) VALUES(gift_id,uid);
            RAISE EXCEPTION 'rehearsal: missing yearly grant accepted';
        EXCEPTION WHEN raise_exception THEN
            IF SQLERRM<>'PROMOCODE_NOT_AVAILABLE' THEN RAISE; END IF;
        END;
        INSERT INTO public.promocode_activations(promocode_id,user_id) VALUES(promo_id,uid);
        INSERT INTO tobevpn.promocode_activations(promocode_id,user_id,request_id,status,code_snapshot,reward_type_snapshot)
        VALUES(promo_id,uid,request,'PENDING','probe','DURATION');
        IF (SELECT count(*) FROM public.promocode_activations)<>activations+1
            OR (SELECT count(*) FROM tobevpn.promocode_activations)<>activations+2
        THEN RAISE EXCEPTION 'rehearsal: activation mirrored incorrectly'; END IF;
        UPDATE tobevpn.promocode_activations SET status='APPLIED' WHERE request_id=request;
        UPDATE tobevpn.promocode_activations SET status='APPLIED' WHERE request_id=request;
        IF (SELECT count(*) FROM public.promocode_activations)<>activations+2
            OR (SELECT count(*) FROM tobevpn.promocode_activations)<>activations+2
        THEN RAISE EXCEPTION 'rehearsal: activation not recorded once'; END IF;
    END;
END $$;
ROLLBACK;
