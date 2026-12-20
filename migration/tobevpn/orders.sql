-- The 1069 importer sets fulfillment timestamps to prevent a second delivery.
-- Eligibility checks in 0075 distinguish a missing timestamp from a known one.
CREATE TABLE order_history (
    order_id integer PRIMARY KEY REFERENCES public.transactions(id) ON DELETE CASCADE,
    fulfilled_at timestamptz, paid_at timestamptz, term_started_at timestamptz,
    issued_by bigint, issue_reason varchar, issued_at timestamptz, paid_after_issue_at timestamptz,
    snapshot jsonb
);
DO $$
BEGIN
    IF to_regclass('fork_import.source_rows') IS NOT NULL THEN
        INSERT INTO order_history
        SELECT t.id,(r.data->>'fulfilled_at')::timestamptz,(r.data->>'paid_at')::timestamptz,
            (r.data->>'term_started_at')::timestamptz,(r.data->>'issued_by')::bigint,
            r.data->>'issue_reason',(r.data->>'issued_at')::timestamptz,
            (r.data->>'paid_after_issue_at')::timestamptz,r.data->'plan_snapshot'
        FROM public.transactions t JOIN fork_import.source_rows r
        ON r.key=t.id::text AND r.kind='transactions' AND r.data->>'payment_id'=t.idempotency_key;
    END IF;
END $$;
CREATE OR REPLACE VIEW transactions AS
SELECT t.id,t.idempotency_key AS payment_id,t.user_id,
       (CASE WHEN t.status='PAID' THEN 'COMPLETED' ELSE t.status::text END)::transaction_status AS status,
       t.is_test,t.purchase_type::text::purchase_type AS purchase_type,
       t.gateway_type::text::tobevpn.payment_gateway_type AS gateway_type,
       t.gateway_type::text AS gateway_display_name,t.payment_method::text AS payment_method,
       t.external_payment_id AS provider_payment_id,t.gateway_account,h.issued_by,
       h.issue_reason,h.issued_at,h.paid_after_issue_at,
       CASE WHEN h.order_id IS NULL THEN t.fulfilled_at ELSE h.fulfilled_at END AS fulfilled_at,
       CASE WHEN h.order_id IS NULL THEN t.paid_at ELSE h.paid_at END AS paid_at,h.term_started_at,
       t.fulfilled_subscription_id AS issued_subscription_id,t.added_days,
       jsonb_build_object('original_amount',t.base_price,'final_amount',t.final_price,
                          'discount_percent',t.discount_percent) AS pricing,
       t.currency::text::tobevpn.currency AS currency,coalesce(h.snapshot,legacy_snapshot(t.plan_snapshot)) AS plan_snapshot,
       t.created_at,t.updated_at
FROM public.transactions t LEFT JOIN order_history h ON h.order_id=t.id;
