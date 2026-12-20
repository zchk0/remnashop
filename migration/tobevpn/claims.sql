-- All claims are serialized on the same row, including requests via the 0075 view.
-- Device rows include reservations. Mirrored APPLIED rows must be counted only once.
CREATE FUNCTION tobevpn.claim_refusal(pid integer, uid integer) RETURNS text
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
    promo public.promocodes%ROWTYPE;
    yearly boolean;
    taken bigint;
    used boolean;
    unresolved boolean;
BEGIN
    SELECT * INTO STRICT promo FROM public.promocodes WHERE id=pid FOR UPDATE;
    yearly := EXISTS (SELECT FROM tobevpn.promo_flags
                      WHERE promocode_id=pid AND yearly_reward_key IS NOT NULL);
    IF yearly AND NOT EXISTS (SELECT FROM tobevpn.yearly_reward_grants
                              WHERE promocode_id=pid AND user_id=uid)
    THEN RETURN 'PROMOCODE_NOT_AVAILABLE'; END IF;

    SELECT count(*),bool_or(user_id=uid),bool_or(user_id=uid AND status<>'APPLIED')
    INTO taken,used,unresolved FROM tobevpn.promocode_activations WHERE promocode_id=pid;
    IF unresolved THEN RETURN 'PROMOCODE_NOT_AVAILABLE'; END IF;
    IF used AND (yearly OR NOT promo.is_reusable) THEN RETURN 'PROMOCODE_ALREADY_ACTIVATED'; END IF;
    IF taken>=promo.max_activations THEN RETURN 'PROMOCODE_LIMIT_REACHED'; END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION tobevpn.check_claim() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE refusal text;
BEGIN
    refusal := tobevpn.claim_refusal(NEW.promocode_id,NEW.user_id);
    IF refusal IS NOT NULL THEN RAISE EXCEPTION '%',refusal; END IF;
    RETURN NEW;
END $$;

-- The second insert is the mirror of the same claim. A status transition consumes no new slot.
CREATE TRIGGER check_upstream_claim BEFORE INSERT ON public.promocode_activations
FOR EACH ROW WHEN (pg_trigger_depth()=0) EXECUTE FUNCTION tobevpn.check_claim();
CREATE TRIGGER check_device_claim BEFORE INSERT ON tobevpn.promocode_activations
FOR EACH ROW WHEN (pg_trigger_depth()=0) EXECUTE FUNCTION tobevpn.check_claim();

CREATE OR REPLACE FUNCTION tobevpn.receive_activation() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF pg_trigger_depth()>1 THEN RETURN NEW; END IF;
    INSERT INTO tobevpn.promocode_activations(promocode_id,user_id,target_subscription_id,
        activated_at,code_snapshot,reward_type_snapshot,reward_snapshot,status,remote_action)
    SELECT id,NEW.user_id,NEW.subscription_id,NEW.activated_at,code,
        reward_type::text::tobevpn.promocode_reward_type,reward,'APPLIED','NONE'
    FROM public.promocodes WHERE id=NEW.promocode_id;
    RETURN NEW;
END $$;
