WITH example AS (
    SELECT data FROM incoming WHERE kind='transactions' AND data->>'status'='COMPLETED'
    ORDER BY key::int LIMIT 1
)
INSERT INTO incoming (kind, key, data)
SELECT 'transactions', fixture.id::text,
    (example.data - ARRAY[
        'issued_by', 'issue_reason', 'issued_at', 'paid_after_issue_at', 'fulfilled_at',
        'paid_at', 'term_started_at', 'issued_subscription_id', 'added_days'
    ]) || jsonb_build_object(
        'status','PENDING', 'payment_id',fixture.payment_id, 'provider_payment_id',NULL,
        'gateway_type',fixture.gateway, 'payment_method',NULL, 'currency','RUB',
        'purchase_type',fixture.purchase_type,
        'pricing','{"original_amount":"500","final_amount":"500","discount_percent":0,"discount_source":"none"}'::jsonb
    )
FROM example CROSS JOIN (VALUES
    (2147483000, 'c308a1f2-840f-4034-821d-8be60b31a64e', 'PLATEGA', 'NEW'),
    (2147483001, 'f2c56ea4-a151-452c-b3cb-f5cf622873ed', 'VALUTIX', 'RENEW')
) AS fixture(id, payment_id, gateway, purchase_type);
-- After import
SELECT pg_temp.require((SELECT count(*) FROM transactions
    WHERE id IN (2147483000,2147483001) AND status='PENDING' AND final_price=500
        AND currency='RUB' AND idempotency_key=external_payment_id AND expires_at=created_at
        AND paid_at IS NULL AND fulfilled_at IS NULL AND fulfilled_subscription_id IS NULL
        AND target_subscription_id IS NULL
        AND ((id=2147483000 AND gateway_type='PLATEGA' AND purchase_type='NEW')
          OR (id=2147483001 AND gateway_type='VALUTIX' AND purchase_type='RENEW')))=2,
    'pending order projection mismatch');
