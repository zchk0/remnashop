-- Keep provider-specific method codes outside the upstream PaymentMethodKind enum.
ALTER TABLE order_history ADD COLUMN method text, ADD COLUMN display_name text,
    ADD COLUMN pricing jsonb, ADD COLUMN import_status text;
DO $$
BEGIN
    IF to_regclass('fork_import.source_rows') IS NOT NULL THEN
        UPDATE order_history h SET method=r.data->>'payment_method',
            display_name=r.data->>'gateway_display_name', pricing=r.data->'pricing',
            import_status=CASE WHEN r.data->>'status'='COMPLETED' THEN 'PAID' ELSE r.data->>'status' END
        FROM fork_import.source_rows r JOIN public.transactions t
            ON r.kind='transactions' AND r.key=t.id::text AND r.data->>'payment_id'=t.idempotency_key
        WHERE h.order_id=t.id;
    END IF;
END $$;
CREATE OR REPLACE VIEW transactions AS
SELECT t.id,t.idempotency_key AS payment_id,t.user_id,
       (CASE WHEN t.status='PAID' THEN 'COMPLETED' ELSE t.status::text END)::transaction_status AS status,
       t.is_test,t.purchase_type::text::purchase_type AS purchase_type,
       t.gateway_type::text::tobevpn.payment_gateway_type AS gateway_type,
       coalesce(h.display_name,t.gateway_type::text) AS gateway_display_name,
       coalesce(h.method,t.payment_method::text) AS payment_method,
       t.external_payment_id AS provider_payment_id,t.gateway_account,h.issued_by,
       h.issue_reason,h.issued_at,h.paid_after_issue_at,
       CASE WHEN h.order_id IS NULL OR h.import_status<>t.status::text THEN t.fulfilled_at ELSE h.fulfilled_at END AS fulfilled_at,
       CASE WHEN h.order_id IS NULL OR h.import_status<>t.status::text THEN t.paid_at ELSE h.paid_at END AS paid_at,h.term_started_at,
       t.fulfilled_subscription_id AS issued_subscription_id,t.added_days,
       coalesce(h.pricing, jsonb_build_object('plan_amount',t.plan_snapshot->'price_paid',
                          'method_markup_percent',t.method_markup_percent,'min_amount_raise',t.min_amount_raise,
                          'plan_discount_percent',t.plan_discount_percent,'change_credit',t.change_credit,
                          'customer_markup',t.markup_percent,'discount_source',lower(t.discount_source::text),
                          'original_amount',t.base_price,'final_amount',t.final_price,
                          'discount_percent',t.discount_percent)) AS pricing,
       t.currency::text::tobevpn.currency AS currency,coalesce(h.snapshot,legacy_snapshot(t.plan_snapshot)) AS plan_snapshot,
       t.created_at,t.updated_at
FROM public.transactions t LEFT JOIN order_history h ON h.order_id=t.id;
