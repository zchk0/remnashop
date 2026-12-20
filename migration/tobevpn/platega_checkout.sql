ALTER TABLE tobevpn.platega_mandates ADD COLUMN first_charge_id uuid
    REFERENCES tobevpn.platega_charges(payment_id);

CREATE OR REPLACE FUNCTION tobevpn.prevent_two_autopay_providers() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.enabled OR NEW.pending_transaction_id IS NOT NULL THEN
        PERFORM pg_advisory_xact_lock(17452814, NEW.subscription_id);
        IF EXISTS (
            SELECT
            FROM tobevpn.platega_mandates m
            LEFT JOIN public.transactions t ON t.idempotency_key=m.first_charge_id::text
            LEFT JOIN public.subscription_purchase_idempotency s ON s.key=t.idempotency_key
            WHERE (m.subscription_id=NEW.subscription_id
                   OR t.fulfilled_subscription_id=NEW.subscription_id
                   OR s.subscription_id=NEW.subscription_id)
                AND m.status IN ('CREATING','UNKNOWN','PENDING','ACTIVE','PAST_DUE','CANCELING')
        ) THEN
            RAISE EXCEPTION 'Stop Platega automatic renewal before starting YooKassa'
                USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;
