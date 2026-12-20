-- Run only against the frozen source. Binary COPY is passed directly to the private target.
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL TIME ZONE 'UTC';
DO $$
BEGIN
    IF (SELECT array_agg(version_num::text) FROM public.alembic_version)
       IS DISTINCT FROM ARRAY['0075'] THEN RAISE EXCEPTION 'Unexpected source'; END IF;
END $$;
COPY (
    SELECT s.id,
        (to_jsonb(s) - ARRAY['access_token_hash','refresh_token_hash','integrity_token_hash','push_token'])
          || jsonb_build_object('had_push', s.push_token IS NOT NULL),
        to_jsonb(d),
        CASE WHEN live THEN s.access_token_hash::text END,
        CASE WHEN live THEN s.refresh_token_hash::text END,
        CASE WHEN live THEN s.integrity_token_hash END,
        CASE WHEN live THEN s.push_token::text END
    FROM public.device_sessions s LEFT JOIN public.linked_devices d USING(device_id)
    CROSS JOIN LATERAL (
        SELECT s.revoked_at IS NULL AND s.refresh_expires_at > now() AS live
    ) eligibility
    ORDER BY s.id
) TO STDOUT WITH (FORMAT binary);
ROLLBACK;
