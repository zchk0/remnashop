-- Upstream and the device app both lock public.promocodes before claiming a code.
-- Mirror ordinary 1069 redemptions without dispatching their events a second time.
CREATE OR REPLACE FUNCTION record_activation() RETURNS trigger LANGUAGE plpgsql SET search_path=tobevpn,public AS $$
BEGIN
    IF pg_trigger_depth()=1 AND NEW.status='APPLIED' AND (TG_OP='INSERT' OR OLD.status<>'APPLIED') THEN
        INSERT INTO public.promocode_activations(promocode_id,user_id,subscription_id,activated_at)
        VALUES(NEW.promocode_id,NEW.user_id,NEW.target_subscription_id,NEW.activated_at);
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION tobevpn.receive_activation() RETURNS trigger LANGUAGE plpgsql SET search_path=tobevpn,public AS $$
DECLARE promo public.promocodes%ROWTYPE;
BEGIN
    IF pg_trigger_depth()>1 THEN RETURN NEW; END IF;
    SELECT * INTO STRICT promo FROM public.promocodes WHERE id=NEW.promocode_id FOR UPDATE;
    IF EXISTS (SELECT FROM promo_flags WHERE promocode_id=promo.id AND yearly_reward_key IS NOT NULL)
        AND NOT EXISTS (SELECT FROM yearly_reward_grants WHERE promocode_id=promo.id AND user_id=NEW.user_id)
    THEN RAISE EXCEPTION 'Missing yearly reward grant'; END IF;
    IF EXISTS (SELECT FROM tobevpn.promocode_activations WHERE promocode_id=promo.id AND status<>'APPLIED'
               AND (user_id=NEW.user_id OR promo.max_activations IS NOT NULL))
    THEN RAISE EXCEPTION 'Unresolved device activation'; END IF;
    IF promo.reward_type::text IN (SELECT unnest(enum_range(NULL::promocode_reward_type))::text) THEN
        INSERT INTO tobevpn.promocode_activations(promocode_id,user_id,target_subscription_id,
            activated_at,code_snapshot,reward_type_snapshot,reward_snapshot,status,remote_action)
        VALUES(promo.id,NEW.user_id,NEW.subscription_id,NEW.activated_at,promo.code,
            promo.reward_type::text::promocode_reward_type,promo.reward,'APPLIED','NONE');
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER tobevpn_receive_activation AFTER INSERT ON public.promocode_activations
FOR EACH ROW EXECUTE FUNCTION tobevpn.receive_activation();
