-- Run only against the pinned 0075 snapshot. No gateway credentials or user records.
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL TIME ZONE 'UTC';
COPY (
    SELECT 'plans' AS kind, to_jsonb(p) AS item FROM plans p
    UNION ALL SELECT 'durations', to_jsonb(d) FROM plan_durations d
    UNION ALL SELECT 'prices', to_jsonb(p) FROM plan_prices p
    UNION ALL SELECT 'links', to_jsonb(a) FROM ad_links a
    UNION ALL SELECT 'gateways', to_jsonb(g) FROM (
        SELECT id, type, currency, order_index, is_active,
            jsonb_strip_nulls(jsonb_build_object('display_name', settings::jsonb->'display_name') ||
            CASE type::text
                WHEN 'PLATEGA' THEN jsonb_build_object(
                    'payment_method',settings::jsonb->'payment_method',
                    'autopay_enabled',settings::jsonb->'autopay_enabled')
                WHEN 'YOOKASSA' THEN jsonb_build_object(
                    'method_order',settings::jsonb->'method_order','vat_code',settings::jsonb->'vat_code',
                    'autopay_enabled',settings::jsonb->'autopay_enabled',
                    'had_separate_shop',coalesce(settings::jsonb->>'web_shop_id','')<>'')
                WHEN 'RIVARAPAY' THEN jsonb_build_object(
                    'methods',(SELECT jsonb_agg(
                        jsonb_build_object('id', method->'id','name', method->'name',
                            'enabled', method->'enabled','display_name', method->'display_name')
                            ORDER BY position)
                        FROM jsonb_array_elements(coalesce(nullif(settings::jsonb->'methods','null'),'[]'))
                            WITH ORDINALITY AS methods(method,position)))
                ELSE '{}'::jsonb
            END) AS review_settings
        FROM payment_gateways
    ) g
    UNION ALL SELECT 'settings', jsonb_build_object(
        'id', id, 'currency', default_currency, 'access', access, 'extra', extra,
        'timezone', coalesce(notifications->>'shop_timezone', 'UTC'),
        'referral', referral, 'requirements', requirements,
        'backup', backup, 'blacklist', blacklist
    ) FROM settings
    UNION ALL SELECT 'review', jsonb_build_object('issue', issue, 'source_id', source_id)
    FROM (
        SELECT 'missing_panel_id' AS issue, id AS source_id
        FROM subscriptions WHERE panel_user_id IS NULL
        UNION ALL SELECT 'old_panel_row', s.id
        FROM subscriptions s JOIN users u ON u.id = s.user_id
        JOIN subscriptions cur ON cur.id = u.current_subscription_id
        WHERE s.status::text <> 'DELETED' AND s.id <> cur.id AND s.panel_user_id = cur.panel_user_id
        UNION ALL SELECT 'missing_paid_link', id FROM transactions
        WHERE status::text = 'COMPLETED' AND issued_subscription_id IS NULL
        UNION ALL SELECT 'missing_paid_at', id FROM transactions
        WHERE status::text = 'COMPLETED' AND paid_at IS NULL
        UNION ALL SELECT 'missing_fulfilled_at', id FROM transactions
        WHERE status::text = 'COMPLETED' AND fulfilled_at IS NULL
        UNION ALL SELECT 'excluded_payment', id FROM transactions WHERE gateway_type::text = 'FLIPPAY'
        UNION ALL SELECT 'unissued_reward', id FROM referral_rewards WHERE NOT is_issued
        UNION ALL SELECT 'unknown_ad_channel', id FROM users
        WHERE ad_link_id IS NOT NULL AND ad_link_channel IS NULL
    ) AS exceptions
    ORDER BY 1, 2
) TO STDOUT;
COMMIT;
