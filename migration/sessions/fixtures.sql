-- Disposable target only, AFTER the private COPY transaction has rolled back.
-- Four deterministic cases remain meaningful even when the archive has aged.
CREATE TEMP TABLE examples AS
WITH chosen AS (
    (SELECT id, 'verified' AS kind FROM fork_import.sessions
     WHERE revoked_at IS NULL AND verified_telegram_id IS NOT NULL ORDER BY id LIMIT 1)
    UNION ALL
    (SELECT id, 'renew' FROM fork_import.sessions
     WHERE revoked_at IS NULL AND verified_telegram_id IS NULL ORDER BY id LIMIT 1)
    UNION ALL
    (SELECT id, 'revoked' FROM fork_import.sessions WHERE revoked_at IS NOT NULL ORDER BY id LIMIT 1)
    UNION ALL
    (SELECT id, 'expired' FROM fork_import.sessions
     WHERE revoked_at IS NULL AND verified_telegram_id IS NULL ORDER BY id DESC LIMIT 1)
)
SELECT *, gen_random_uuid()::text AS access, gen_random_uuid()::text AS refresh,
       gen_random_uuid()::text AS push FROM chosen;

UPDATE tobevpn.device_sessions s SET
    access_expires_at = CASE WHEN e.kind IN ('verified','revoked') THEN now()+interval '10 minutes'
                             ELSE now()-interval '10 minutes' END,
    refresh_expires_at = CASE WHEN e.kind='expired' THEN now()-interval '1 minute'
                              ELSE now()+interval '1 day' END
FROM examples e WHERE s.id=e.id;

UPDATE fork_import.source_rows r SET data=r.data || jsonb_build_object(
    'access_expires_at',s.access_expires_at,'refresh_expires_at',s.refresh_expires_at,
    'had_push',e.kind='verified')
FROM examples e JOIN tobevpn.device_sessions s USING(id)
WHERE r.kind='device_sessions' AND r.key=e.id::text;

-- No original secret is present. Use the same JSON string hashing as the 0075 API.
INSERT INTO pg_temp.transfer_sessions
SELECT s.id,r.data,to_jsonb(d),
    encode(sha256(convert_to(to_json(coalesce(e.access,gen_random_uuid()::text))::text,'UTF8')),'hex'),
    encode(sha256(convert_to(to_json(coalesce(e.refresh,gen_random_uuid()::text))::text,'UTF8')),'hex'),
    CASE WHEN e.kind='verified' THEN repeat('a',64) END,
    CASE WHEN (r.data->>'had_push')::boolean THEN coalesce(e.push,gen_random_uuid()::text) END
FROM tobevpn.device_sessions s JOIN tobevpn.linked_devices d USING(device_id)
JOIN fork_import.source_rows r ON r.kind='device_sessions' AND r.key=s.id::text
LEFT JOIN examples e ON e.id=s.id;
