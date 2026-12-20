-- Compare every user table, including empty ones, without returning personal data.
-- Sort fixed-size row hashes so heap order, VACUUM and dump/restore order cannot affect the result.
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL TIME ZONE 'UTC';
SET LOCAL search_path = pg_catalog, public;
SET LOCAL statement_timeout = '90s';
SELECT format($fmt$
    SELECT 'table', %L, count(*),
           encode(sha256(coalesce(string_agg(h, ''::bytea ORDER BY h), ''::bytea)), 'hex')
    FROM (SELECT sha256(convert_to(to_jsonb(r)::text, 'UTF8')) AS h FROM %I.%I r) rows
$fmt$, schemaname || '.' || tablename, schemaname, tablename)
FROM pg_tables WHERE schemaname IN ('public','fork_import','tobevpn') ORDER BY schemaname, tablename
\gexec

-- The first unused ID must not collide after a restart or silently move on a second pass.
SELECT format('SELECT ''sequence'', %L, last_value, is_called FROM %I.%I',
              schemaname || '.' || sequencename, schemaname, sequencename)
FROM pg_sequences WHERE schemaname IN ('public','fork_import','tobevpn') ORDER BY schemaname, sequencename
\gexec
COMMIT;
