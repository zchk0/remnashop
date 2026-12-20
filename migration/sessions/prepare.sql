-- One transaction, no service traffic during handover. Never stage in a permanent table.
SET LOCAL TIME ZONE 'UTC';
SET LOCAL search_path=pg_catalog,pg_temp;
SET LOCAL lock_timeout='5s';
SELECT pg_advisory_xact_lock(1069,75);
LOCK TABLE tobevpn.device_sessions, tobevpn.auth_tokens, tobevpn.tv_pairing_codes,
    tobevpn.tobevpn_push_deliveries IN ACCESS EXCLUSIVE MODE;
LOCK TABLE tobevpn.linked_devices, public.users, fork_import.source_rows IN SHARE MODE;
DO $$
BEGIN
    IF (SELECT array_agg(version_num::text) FROM public.alembic_version)
           IS DISTINCT FROM ARRAY['1069']
       -- Revision 9 adds a broadcast audience view and keeps the session layout.
       OR coalesce((SELECT version FROM tobevpn.revision), 0) NOT IN (8, 9)
       OR to_regclass('tobevpn.session_handover') IS NOT NULL
       OR EXISTS (SELECT FROM tobevpn.device_sessions WHERE revoked_at IS NULL
           OR verified_telegram_id IS NOT NULL OR push_token IS NOT NULL OR integrity_token_hash IS NOT NULL)
       OR EXISTS (SELECT FROM tobevpn.auth_tokens)
       OR EXISTS (SELECT FROM tobevpn.tv_pairing_codes)
       OR EXISTS (SELECT FROM tobevpn.tobevpn_push_deliveries)
    THEN RAISE EXCEPTION 'Target is not a fresh 4.3 seed'; END IF;
END $$;
CREATE TEMP TABLE transfer_sessions (
    id int PRIMARY KEY,
    metadata jsonb NOT NULL,
    linked jsonb NOT NULL,
    access_hash text,
    refresh_hash text,
    integrity_hash text,
    push text
) ON COMMIT DROP;
