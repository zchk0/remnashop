-- Run with psql against the source shop. Estimates come from PostgreSQL statistics.
\set ON_ERROR_STOP on
\pset pager off
BEGIN READ ONLY;
SET LOCAL statement_timeout = '15s';
SET LOCAL lock_timeout = '2s';

SELECT version_num AS schema_revision,
       pg_database_size(current_database()) AS database_bytes,
       pg_size_pretty(pg_database_size(current_database())) AS database_size
FROM public.alembic_version;

SELECT count(*) AS tables,
       pg_size_pretty(sum(pg_table_size(relid))) AS tables_with_toast,
       pg_size_pretty(sum(pg_indexes_size(relid))) AS indexes,
       pg_size_pretty(sum(pg_total_relation_size(relid))) AS total
FROM pg_stat_user_tables WHERE schemaname = 'public';

SELECT relname AS table_name,
       n_live_tup AS approx_rows,
       pg_total_relation_size(relid) AS total_bytes,
       pg_size_pretty(pg_total_relation_size(relid)) AS total,
       greatest(last_analyze, last_autoanalyze)::date AS stats_date
FROM pg_stat_user_tables
WHERE schemaname = 'public'
ORDER BY total_bytes DESC, table_name;
COMMIT;
