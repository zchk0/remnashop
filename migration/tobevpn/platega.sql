-- Merchant-managed mandates are deliberately outside the YooKassa worker's schedule.
CREATE TABLE tobevpn.platega_mandates (
    id uuid PRIMARY KEY,
    user_id integer REFERENCES public.users(id) ON DELETE SET NULL,
    subscription_id integer REFERENCES public.subscriptions(id) ON DELETE SET NULL,
    merchant_id text NOT NULL,
    provider_id uuid UNIQUE,
    status varchar(16) NOT NULL,
    terms jsonb NOT NULL,
    checkout_url text,
    created_at timestamptz NOT NULL DEFAULT now(),
    accepted_at timestamptz,
    cancelled_at timestamptz,
    next_charge_at timestamptz,
    CHECK (status IN ('OFFERED','CREATING','UNKNOWN','PENDING','ACTIVE','PAST_DUE','CANCELING','CANCELED','FAILED'))
);
CREATE UNIQUE INDEX platega_one_open_per_subscription
    ON tobevpn.platega_mandates(subscription_id)
    WHERE status IN ('CREATING','UNKNOWN','PENDING','ACTIVE','PAST_DUE','CANCELING');
CREATE INDEX platega_mandates_owner ON tobevpn.platega_mandates(user_id);

CREATE TABLE tobevpn.platega_charges (
    payment_id uuid PRIMARY KEY,
    mandate_id uuid NOT NULL REFERENCES tobevpn.platega_mandates(id)
);

-- All ways of attaching or enabling a YooKassa mandate pass this check, including
-- asynchronous fulfillment. Platega enrollment takes the same advisory lock.
CREATE FUNCTION tobevpn.prevent_two_autopay_providers() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.enabled OR NEW.pending_transaction_id IS NOT NULL THEN
        PERFORM pg_advisory_xact_lock(17452814, NEW.subscription_id);
        IF EXISTS (
            SELECT FROM tobevpn.platega_mandates WHERE subscription_id=NEW.subscription_id
                AND status IN ('CREATING','UNKNOWN','PENDING','ACTIVE','PAST_DUE','CANCELING')
        ) THEN
            RAISE EXCEPTION 'Stop Platega automatic renewal before starting YooKassa'
                USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER platega_excludes_yookassa
    BEFORE INSERT OR UPDATE OF enabled,pending_transaction_id ON public.recurring_payments
    FOR EACH ROW EXECUTE FUNCTION tobevpn.prevent_two_autopay_providers();
