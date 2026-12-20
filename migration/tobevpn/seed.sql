-- Only for the offline 0075 snapshot. No token, code or pending job is reactivated.
INSERT INTO profile
SELECT u.id,s.id,r.data->>'billing_email',(r.data->>'is_language_manual')::boolean,
    (r.data->>'is_rules_accepted')::boolean,(r.data->>'ad_link_id')::int,r.data->>'ad_link_channel'
FROM fork_import.source_rows r JOIN public.users u ON r.key=u.id::text
LEFT JOIN public.subscriptions s ON s.id::text=r.data->>'current_subscription_id' AND s.user_id=u.id
WHERE r.kind='users';
INSERT INTO subscription_extra
SELECT s.id,s.remnawave_user_id,(r.data->>'user_remna_id')::uuid,
    (r.data->>'term_started_at')::timestamptz,(r.data->>'free_trial')::boolean,
    (r.data->>'addon_devices')::int,(r.data->>'addon_traffic')::int,r.data->'plan_snapshot'
FROM fork_import.source_rows r JOIN public.subscriptions s ON r.key=s.id::text
WHERE r.kind='subscriptions';
INSERT INTO plan_flags SELECT id,show_duration_discount FROM fork_import.plan_flags;
INSERT INTO promo_flags
SELECT key::int,(data->>'deleted_at')::timestamptz,(data->>'reset_traffic')::boolean,
    data->>'yearly_reward_key',nullif(data->'plan_snapshot','null')
FROM fork_import.source_rows WHERE kind='promocodes';
INSERT INTO settings (id,default_currency,earning,access,requirements,notifications,referral,menu,backup,blacklist,extra)
SELECT 1,(SELECT anchor_currency::text::tobevpn.currency FROM public.pricing_settings WHERE id=1),r.data->'earning',s.access,s.requirements,r.data->'notifications',s.referral,
       r.data->'menu',s.backup,'{"sources":[],"blocked_ids":[]}',s.extra
FROM fork_import.shop_flags s, fork_import.source_rows r WHERE kind='shop_extensions';

DO $$
DECLARE tbl text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['linked_devices','channel_tasks','channel_claims','tobevpn_notifications',
              'tobevpn_notification_recipients','tobevpn_notification_reads','promocode_activations']
    LOOP
        EXECUTE format('INSERT INTO tobevpn.%I SELECT (jsonb_populate_record(NULL::tobevpn.%I,data)).*
            FROM fork_import.source_rows WHERE kind=$1
              AND ($1<>''tobevpn_notifications'' OR nullif(data->''scheduled_delivery'',''null'') IS NULL)
              AND ($1 NOT IN (''tobevpn_notification_recipients'',''tobevpn_notification_reads'')
                   OR EXISTS (SELECT FROM tobevpn.tobevpn_notifications n
                              WHERE n.id=(data->>''notification_id'')::uuid))',tbl,tbl) USING tbl;
        IF to_regclass('tobevpn.' || tbl || '_id_seq') IS NOT NULL THEN
            EXECUTE format('SELECT setval(pg_get_serial_sequence(%L,''id''),coalesce(max(id),1),max(id) IS NOT NULL)
                            FROM tobevpn.%I', 'tobevpn.' || tbl,tbl);
        END IF;
    END LOOP;
END $$;
SELECT setval(pg_get_serial_sequence('tobevpn.settings','id'),1,true);

-- Rehearse the session layout without accepting a single production credential.
INSERT INTO device_sessions
SELECT (jsonb_populate_record(NULL::device_sessions,data || jsonb_build_object(
    'access_token_hash',encode(sha256(gen_random_uuid()::text::bytea),'hex'),
    'refresh_token_hash',encode(sha256(gen_random_uuid()::text::bytea),'hex'),
    'revoked_at',coalesce((data->>'revoked_at')::timestamptz,now()),
    'verified_telegram_id',NULL,'push_token',NULL,'integrity_token_hash',NULL))).*
FROM fork_import.source_rows WHERE kind='device_sessions';
SELECT setval(pg_get_serial_sequence('tobevpn.device_sessions','id'),max(id)) FROM device_sessions;
