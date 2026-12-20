-- Independent projections in the two databases. The runner compares the full result in memory.
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL TIME ZONE 'UTC';
SET LOCAL statement_timeout = '60s';
SELECT 'accounts', role::text, count(*), sum(points)::numeric(20,2),
       count(*) FILTER (WHERE is_blocked), count(*) FILTER (WHERE is_bot_blocked)
FROM users GROUP BY 2 ORDER BY 2;

\if :source
SELECT 'subscriptions', CASE WHEN s.id=u.current_subscription_id THEN s.status::text ELSE 'DELETED' END,
       count(*), count(DISTINCT s.panel_user_id), sum(s.traffic_limit), sum(s.device_limit)
FROM subscriptions s JOIN users u ON u.id=s.user_id WHERE s.panel_user_id IS NOT NULL
GROUP BY 2 ORDER BY 2;
SELECT 'payments', gateway_type::text, currency::text, is_test,
       CASE WHEN status::text='COMPLETED' THEN 'PAID' ELSE status::text END, count(*),
       sum((pricing->>'original_amount')::numeric)::numeric(20,2),
       sum((pricing->>'final_amount')::numeric)::numeric(20,2), count(issued_subscription_id)
FROM transactions WHERE gateway_type::text <> 'FLIPPAY'
GROUP BY 2,3,4,5 ORDER BY 2,3,4,5;
SELECT 'prices', currency::text, count(*), sum(price)::numeric(20,2) FROM plan_prices
GROUP BY 2 ORDER BY 2;
SELECT 'rewards', type::text, count(*), sum(amount)::numeric(20,2)
FROM referral_rewards WHERE is_issued GROUP BY 2 ORDER BY 2;
SELECT 'delivery', status::text, count(*) FROM broadcast_messages GROUP BY 2 ORDER BY 2;
SELECT 'promo', count(*), count(target_subscription_id) FROM promocode_activations;
\else
SELECT 'subscriptions', status::text, count(*), count(DISTINCT remnawave_user_id),
       sum(traffic_limit), sum(device_limit) FROM subscriptions GROUP BY 2 ORDER BY 2;
SELECT 'payments', gateway_type::text, currency::text, is_test, status::text, count(*),
       sum(base_price)::numeric(20,2), sum(final_price)::numeric(20,2), count(fulfilled_subscription_id)
FROM transactions GROUP BY 2,3,4,5 ORDER BY 2,3,4,5;
SELECT 'prices', currency, count(*), sum(price)::numeric(20,2) FROM (
    SELECT anchor_currency::text AS currency, base_price AS price
    FROM plan_durations CROSS JOIN pricing_settings
    UNION ALL SELECT currency::text, price FROM plan_price_overrides
) prices GROUP BY 2 ORDER BY 2;
SELECT 'rewards', type::text, count(*), sum(amount)::numeric(20,2)
FROM referral_rewards GROUP BY 2 ORDER BY 2;
SELECT 'delivery', status::text, count(*) FROM broadcast_recipients GROUP BY 2 ORDER BY 2;
SELECT 'promo', count(*), count(subscription_id) FROM promocode_activations;
\endif
COMMIT;
