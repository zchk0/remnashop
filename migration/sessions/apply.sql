-- Compare the private stream with the sanitized import AND the actual seed.
-- An absent confirmation must stay absent even when the device has a Telegram owner.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_temp.transfer_sessions)
    OR EXISTS (
        SELECT FROM pg_temp.transfer_sessions i
        FULL JOIN (SELECT key::int AS id,data FROM fork_import.source_rows
                   WHERE kind='device_sessions') r USING(id)
        FULL JOIN tobevpn.device_sessions s USING(id)
        LEFT JOIN tobevpn.linked_devices d ON d.device_id=s.device_id
        LEFT JOIN public.users u ON u.telegram_id=d.telegram_id
        WHERE i.id IS NULL OR r.id IS NULL OR s.id IS NULL
           OR i.metadata IS DISTINCT FROM r.data OR i.linked IS DISTINCT FROM to_jsonb(d)
           OR (to_jsonb(s) - ARRAY['access_token_hash','refresh_token_hash','integrity_token_hash',
                                  'push_token','verified_telegram_id','revoked_at'])
               IS DISTINCT FROM (r.data - ARRAY['had_push','verified_telegram_id','revoked_at'])
           OR (r.data->>'revoked_at' IS NOT NULL AND
               s.revoked_at IS DISTINCT FROM (r.data->>'revoked_at')::timestamptz)
           OR (r.data->>'verified_telegram_id' IS NOT NULL AND
                (u.id IS NULL OR d.telegram_id IS DISTINCT FROM (r.data->>'verified_telegram_id')::bigint))
           OR (r.data->>'revoked_at' IS NULL AND s.refresh_expires_at>now() AND (
               i.access_hash IS NULL OR i.access_hash !~ '^[a-f0-9]{64}$'
               OR i.refresh_hash IS NULL OR i.refresh_hash !~ '^[a-f0-9]{64}$'
               OR (i.push IS NOT NULL) IS DISTINCT FROM (r.data->>'had_push')::boolean))
    ) OR EXISTS (SELECT FROM tobevpn.device_sessions GROUP BY session_id HAVING count(*)>1)
    THEN RAISE EXCEPTION 'Inconsistent session snapshot'; END IF;
END $$;

UPDATE tobevpn.device_sessions s
SET access_token_hash=i.access_hash, refresh_token_hash=i.refresh_hash,
    integrity_token_hash=i.integrity_hash, push_token=i.push,
    verified_telegram_id=(i.metadata->>'verified_telegram_id')::bigint, revoked_at=NULL
FROM pg_temp.transfer_sessions i
WHERE s.id=i.id AND i.metadata->>'revoked_at' IS NULL AND s.refresh_expires_at>now();

DO $$
BEGIN
    IF EXISTS (
        SELECT FROM pg_temp.transfer_sessions i JOIN tobevpn.device_sessions s USING(id)
        WHERE CASE WHEN i.metadata->>'revoked_at' IS NULL AND s.refresh_expires_at>now()
            THEN to_jsonb(s) IS DISTINCT FROM ((i.metadata - 'had_push') || jsonb_build_object(
                'access_token_hash', i.access_hash, 'refresh_token_hash', i.refresh_hash,
                'integrity_token_hash', i.integrity_hash, 'push_token', i.push))
            ELSE s.revoked_at IS NULL OR s.verified_telegram_id IS NOT NULL
                OR s.push_token IS NOT NULL OR s.integrity_token_hash IS NOT NULL END
    ) THEN RAISE EXCEPTION 'Session reconciliation failed'; END IF;
END $$;

-- One-shot guard even after all imported sessions have logged out.
CREATE TABLE tobevpn.session_handover AS
SELECT now() AS transferred_at, count(*) AS total,
    count(*) FILTER (WHERE s.revoked_at IS NULL) AS renewable,
    count(*) FILTER (WHERE s.revoked_at IS NULL AND s.access_expires_at>now()) AS access_valid,
    count(*) FILTER (WHERE i.metadata->>'revoked_at' IS NOT NULL) AS revoked,
    count(*) FILTER (WHERE i.metadata->>'revoked_at' IS NULL AND s.refresh_expires_at<=now()) AS expired,
    count(s.verified_telegram_id) AS verified, count(s.push_token) AS registrations
FROM tobevpn.device_sessions s JOIN pg_temp.transfer_sessions i USING(id);
