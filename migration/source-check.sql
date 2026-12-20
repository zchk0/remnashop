-- Aggregate checks for a restored fork snapshot (revision 0075). Run via psql.
\set ON_ERROR_STOP on
\pset pager off
BEGIN READ ONLY;
SET LOCAL statement_timeout = '30s';
SET LOCAL lock_timeout = '2s';
SET LOCAL search_path = pg_catalog, public;

DO $$
BEGIN
    IF (SELECT array_agg(version_num::text) FROM public.alembic_version)
        IS DISTINCT FROM ARRAY['0075'] THEN
        RAISE EXCEPTION 'Expected source revision 0075';
    END IF;
END $$;

-- Exact counts, including empty tables. Read only on a copy.
SELECT format('SELECT %L AS source_table, count(*) AS rows FROM public.%I', relname, relname)
FROM pg_stat_user_tables WHERE schemaname = 'public' ORDER BY relname
\gexec

SELECT role, count(*) FROM users GROUP BY role ORDER BY role;
SELECT count(*) - count(DISTINCT telegram_id) AS missing_or_duplicate_telegram,
       count(*) FILTER (WHERE ad_link_id IS NOT NULL) AS attributed,
       count(*) FILTER (WHERE ad_link_id IS NOT NULL AND ad_link_channel IS NULL) AS unknown_channel,
       count(*) FILTER (WHERE current_subscription_id IS NULL) AS no_current,
       count(*) FILTER (WHERE current_subscription_id IS NOT NULL AND NOT EXISTS (
           SELECT FROM subscriptions s WHERE s.id = current_subscription_id AND s.user_id = u.id
       )) AS bad_current
FROM users u;
SELECT count(*) FILTER (WHERE NOT allow_bot AND NOT allow_webcabinet) AS no_channels,
       count(*) FILTER (WHERE abs(cost) >= 10000000000) AS cost_overflow FROM ad_links;
SELECT status, count(*) FROM subscriptions GROUP BY status ORDER BY status;
SELECT count(*) FILTER (WHERE s.user_id IS NULL OR u.id IS NULL) AS no_owner,
       count(*) FILTER (WHERE user_remna_id IS NULL) AS no_uuid,
       count(user_remna_id) - count(DISTINCT user_remna_id) AS repeated_uuid,
       count(*) FILTER (WHERE s.panel_user_id IS NULL) AS no_panel_id,
       count(*) FILTER (WHERE s.grace_until IS NOT NULL) AS has_grace_until,
       count(*) FILTER (WHERE s.addon_devices > 0 OR s.addon_traffic > 0) AS has_addons
FROM subscriptions s LEFT JOIN users u ON u.id = s.user_id;
SELECT count(*) AS owners_with_history FROM (
    SELECT user_id FROM subscriptions WHERE user_id IS NOT NULL
    GROUP BY user_id HAVING count(*) > 1
) history;
SELECT s.status, count(*) FILTER (WHERE panel_user_id IS NULL) AS missing_panel_id,
       count(*) FILTER (WHERE u.current_subscription_id IS DISTINCT FROM s.id) AS not_current,
       count(*) FILTER (WHERE panel_user_id IS NULL AND user_remna_id IS NULL) AS neither_id,
       count(*) FILTER (WHERE panel_user_id NOT BETWEEN 1 AND 2147483647) AS invalid_id
FROM subscriptions s JOIN users u ON u.id = s.user_id GROUP BY s.status ORDER BY s.status;
SELECT count(*) AS repeated_live_panel_ids, coalesce(sum(n), 0) AS affected_rows,
       count(*) FILTER (WHERE owners > 1) AS multiple_owners
FROM (
    SELECT panel_user_id, count(*) AS n, count(DISTINCT user_id) AS owners
    FROM subscriptions WHERE panel_user_id IS NOT NULL AND status::text <> 'DELETED'
    GROUP BY panel_user_id HAVING count(*) > 1
) conflicts;
SELECT s.status AS current_status, count(*) AS current_rows, count(DISTINCT s.panel_user_id) AS unique_ids,
       count(*) FILTER (WHERE s.panel_user_id IS NULL) AS missing_panel_id
FROM users u JOIN subscriptions s ON s.id = u.current_subscription_id
GROUP BY s.status ORDER BY s.status;
SELECT count(*) AS current_count, count(DISTINCT s.panel_user_id) AS unique_current_ids
FROM users u JOIN subscriptions s ON s.id = u.current_subscription_id;
SELECT old.status AS other_status, cur.status AS current_status, count(*) AS other_rows
FROM subscriptions old JOIN users u ON u.id = old.user_id
LEFT JOIN subscriptions cur ON cur.id = u.current_subscription_id
WHERE old.id IS DISTINCT FROM u.current_subscription_id AND old.status::text <> 'DELETED'
      AND old.panel_user_id IS NOT NULL AND old.panel_user_id = cur.panel_user_id
GROUP BY old.status, cur.status;
SELECT count(*) AS missing_id_with_unique_uuid_match
FROM subscriptions s WHERE panel_user_id IS NULL AND (
    SELECT count(DISTINCT other.panel_user_id) FROM subscriptions other
    WHERE other.user_remna_id = s.user_remna_id AND other.user_id = s.user_id
) = 1;

SELECT default_currency FROM settings;
SELECT currency, count(*), count(DISTINCT plan_duration_id) FROM plan_prices GROUP BY currency;
SELECT type, is_active FROM payment_gateways ORDER BY type;
SELECT gateway_type, status, is_test, currency, count(*) AS payments,
       sum((pricing->>'final_amount')::numeric) AS final_total
FROM transactions GROUP BY gateway_type, status, is_test, currency ORDER BY 1, 2, 3, 4;
SELECT count(*) - count(DISTINCT payment_id) AS missing_or_duplicate_payment_id,
       count(*) FILTER (WHERE pricing->>'final_amount' IS NULL) AS missing_amount,
       count(*) FILTER (WHERE status::text = 'COMPLETED' AND paid_at IS NULL) AS completed_no_paid_at,
       count(*) FILTER (WHERE status::text = 'COMPLETED' AND fulfilled_at IS NULL) AS completed_no_fulfilled_at,
       count(*) FILTER (WHERE status::text = 'COMPLETED' AND issued_subscription_id IS NULL) AS completed_no_link,
       count(*) FILTER (WHERE issued_subscription_id IS NOT NULL AND NOT EXISTS (
           SELECT FROM subscriptions s WHERE s.id = t.issued_subscription_id AND s.user_id = t.user_id
       )) AS wrong_link
FROM transactions t;
SELECT count(*) AS duplicate_external_keys FROM (
    SELECT gateway_type, provider_payment_id FROM transactions
    WHERE nullif(btrim(provider_payment_id), '') IS NOT NULL
    GROUP BY gateway_type, provider_payment_id HAVING count(*) > 1
) repeated;
SELECT count(*) FILTER (WHERE NOT EXISTS (
    SELECT FROM users u WHERE u.id = t.user_id
)) AS orphan_transactions, count(*) FILTER (WHERE plan_snapshot->>'id' IS NULL) AS no_plan,
   count(*) FILTER (WHERE status::text = 'COMPLETED' AND provider_payment_id IS NULL) AS paid_no_provider_id
FROM transactions t;
SELECT count(*) FILTER (WHERE status::text = 'COMPLETED' AND issued_subscription_id IS NULL
    AND (SELECT count(*) FROM subscriptions s WHERE s.user_id = t.user_id) = 1) AS single_candidate,
       count(*) FILTER (WHERE status::text = 'COMPLETED' AND issued_subscription_id IS NULL
    AND NOT EXISTS (SELECT FROM subscriptions s WHERE s.user_id = t.user_id)) AS no_candidate
FROM transactions t;
SELECT status, count(*) FROM event_outbox GROUP BY status;
SELECT status, count(*) FROM broadcasts GROUP BY status;
SELECT status, count(*) FROM promocode_activations GROUP BY status;
SELECT is_issued, count(*), count(payment_id) AS with_payment FROM referral_rewards GROUP BY is_issued;
SELECT count(*) FILTER (WHERE revoked_at IS NULL) AS not_revoked,
       count(*) FILTER (WHERE push_token IS NOT NULL) AS with_push FROM device_sessions;
SELECT count(*) FILTER (WHERE telegram_id IS NULL) AS without_telegram,
       count(*) FILTER (WHERE panel_user_id IS NULL) AS without_panel_id FROM linked_devices;
COMMIT;
