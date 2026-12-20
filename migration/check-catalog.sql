-- Independent controls for the audited December 15 snapshot. No personal data in the result.
BEGIN READ ONLY;
SET LOCAL TIME ZONE 'UTC';
DO $$
BEGIN
    IF (SELECT count(*) FROM plans) <> 9 OR (SELECT count(*) FROM plans WHERE is_active) <> 9
       OR (SELECT count(*) FROM plans WHERE allow_renewal) <> 8
       OR EXISTS (SELECT FROM plans WHERE is_trial AND allow_renewal)
       OR (SELECT count(*) FROM fork_import.plan_flags WHERE show_duration_discount) <> 4
       OR (SELECT count(*) FROM plan_durations) <> 24
       OR (SELECT count(*) FROM plan_price_overrides WHERE currency = 'XTR') <> 24
       OR (SELECT count(*) FROM plan_price_overrides WHERE currency = 'USD') <> 24
       OR (SELECT count(*) FROM plan_durations WHERE base_price = 0) <> 2
       OR (SELECT count(*) FROM plan_price_overrides WHERE price = 0) <> 4
       OR (SELECT count(*) FROM ad_links WHERE cost_currency = 'RUB') <> 1 THEN
        RAISE EXCEPTION 'rehearsal: catalog totals';
    END IF;
    IF NOT EXISTS (SELECT FROM pricing_settings WHERE anchor_currency = 'RUB')
       OR NOT EXISTS (SELECT FROM shop_settings WHERE max_active_subscriptions = 1 AND timezone='UTC'
                      AND NOT plan_change_credit_enabled AND NOT plan_change_traffic_cap_enabled)
       OR NOT EXISTS (SELECT FROM access_settings WHERE NOT payments_enabled)
       OR NOT EXISTS (SELECT FROM referral_settings WHERE NOT enabled AND max_level = 2
                      AND reward_amounts = '{"1":"5","2":"1"}' AND invitee_reward_amount = 0)
       OR NOT EXISTS (SELECT FROM fork_import.shop_flags WHERE invitation_reward = 3)
       OR NOT EXISTS (SELECT FROM grace_settings WHERE NOT enabled AND duration_days = 3
                      AND NOT expiry_disable_enabled AND expiry_disable_after_days = 7
                      AND expiry_disable_warn_days = 2)
       OR NOT EXISTS (SELECT FROM blacklist_settings WHERE subscription_action = 'NONE')
       OR NOT EXISTS (SELECT FROM backup_settings WHERE NOT enabled AND NOT s3_enabled
                      AND max_files = 7 AND interval_hours = 24)
       OR (SELECT count(*) FROM payment_gateways) <> 14
       OR (SELECT count(*) FROM fork_import.gateway_flags WHERE is_active) <> 4
       OR EXISTS (SELECT FROM payment_gateways WHERE is_active OR telegram_enabled
                  OR cabinet_enabled OR settings IS NOT NULL OR is_recommended)
       OR EXISTS (SELECT FROM users) OR EXISTS (SELECT FROM subscriptions)
       OR EXISTS (SELECT FROM transactions) OR EXISTS (SELECT FROM event_outbox)
       OR EXISTS (SELECT FROM bot_settings) OR EXISTS (SELECT FROM broadcasts)
       OR EXISTS (SELECT FROM recurring_payments) THEN
        RAISE EXCEPTION 'rehearsal: unsafe or incomplete pilot settings';
    END IF;
    IF (SELECT review_settings->>'autopay_enabled' FROM fork_import.gateway_flags
           WHERE type='PLATEGA') IS DISTINCT FROM 'false'
        OR (SELECT currency FROM fork_import.gateway_flags WHERE type='VALUTIX') IS DISTINCT FROM 'RUB'
        OR (SELECT jsonb_array_length(review_settings->'methods') FROM fork_import.gateway_flags
           WHERE type='RIVARAPAY') IS DISTINCT FROM 5
        OR EXISTS (SELECT FROM fork_import.gateway_flags
           WHERE review_settings ?| ARRAY['api_key','webhook_secret','shop_id','merchant_id','web_api_key'])
    THEN RAISE EXCEPTION 'rehearsal: payment settings review mismatch'; END IF;
    IF (SELECT count(*) FROM fork_import.id_map) <> 128
       OR (SELECT jsonb_object_agg(issue, n) FROM (
            SELECT issue, count(*) AS n FROM fork_import.review GROUP BY issue
          ) counts) IS DISTINCT FROM '{
             "missing_paid_link":639, "missing_paid_at":9, "missing_fulfilled_at":636,
             "old_panel_row":56, "missing_panel_id":12, "unknown_ad_channel":1,
             "excluded_payment":3, "unissued_reward":1
          }'::jsonb THEN
        RAISE EXCEPTION 'rehearsal: mapping or exception counts';
    END IF;
END $$;

-- Compare entire rows across both passes, including defaults and timestamps.
WITH rows AS (
    SELECT 'plans' AS entity, to_jsonb(t) AS data FROM plans t
    UNION ALL SELECT 'periods', to_jsonb(t) FROM plan_durations t
    UNION ALL SELECT 'overrides', to_jsonb(t) FROM plan_price_overrides t
    UNION ALL SELECT 'ad_links', to_jsonb(t) FROM ad_links t
    UNION ALL SELECT 'gateways', to_jsonb(t) FROM payment_gateways t
    UNION ALL SELECT 'shop', to_jsonb(t) FROM shop_settings t
    UNION ALL SELECT 'pricing', to_jsonb(t) FROM pricing_settings t
    UNION ALL SELECT 'access', to_jsonb(t) FROM access_settings t
    UNION ALL SELECT 'requirements', to_jsonb(t) FROM bot_requirements t
    UNION ALL SELECT 'referral', to_jsonb(t) FROM referral_settings t
    UNION ALL SELECT 'grace', to_jsonb(t) FROM grace_settings t
    UNION ALL SELECT 'backup', to_jsonb(t) FROM backup_settings t
    UNION ALL SELECT 'blacklist', to_jsonb(t) FROM blacklist_settings t
    UNION ALL SELECT 'map', to_jsonb(t) FROM fork_import.id_map t
    UNION ALL SELECT 'review', to_jsonb(t) FROM fork_import.review t
    UNION ALL SELECT 'flags', to_jsonb(t) FROM fork_import.plan_flags t
    UNION ALL SELECT 'gateway_flags', to_jsonb(t) FROM fork_import.gateway_flags t
    UNION ALL SELECT 'shop_flags', to_jsonb(t) FROM fork_import.shop_flags t
)
SELECT entity, count(*), encode(sha256(convert_to(jsonb_agg(data ORDER BY data)::text, 'UTF8')), 'hex')
FROM rows GROUP BY entity ORDER BY entity;
COMMIT;
