-- Never replay a historical activation or treat a pending remote operation as a success.
CREATE FUNCTION record_activation() RETURNS trigger LANGUAGE plpgsql SET search_path=tobevpn,public AS $$
BEGIN
    IF NEW.status='APPLIED' AND (TG_OP='INSERT' OR OLD.status<>'APPLIED') THEN
        INSERT INTO public.promocode_activations(promocode_id,user_id,subscription_id,activated_at)
        VALUES(NEW.promocode_id,NEW.user_id,NEW.target_subscription_id,NEW.activated_at);
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER record_activation AFTER INSERT OR UPDATE OF status ON promocode_activations
FOR EACH ROW EXECUTE FUNCTION record_activation();

-- Extensions cannot edit logins, roles or ownership. Reject stale view writes.
CREATE FUNCTION write_profile() RETURNS trigger LANGUAGE plpgsql SET search_path=tobevpn,public AS $$
BEGIN
    PERFORM FROM public.users WHERE id=OLD.id FOR UPDATE;
    IF NOT EXISTS (SELECT FROM users u WHERE u.id=OLD.id AND u IS NOT DISTINCT FROM OLD) THEN
        RAISE EXCEPTION 'Stale profile' USING ERRCODE='40001';
    END IF;
    IF (to_jsonb(NEW) - ARRAY['billing_email','is_language_manual','is_rules_accepted',
        'current_subscription_id','language','points','is_trial_available','personal_discount',
        'purchase_discount','updated_at']) IS DISTINCT FROM
        (to_jsonb(OLD) - ARRAY['billing_email','is_language_manual','is_rules_accepted',
        'current_subscription_id','language','points','is_trial_available','personal_discount',
        'purchase_discount','updated_at']) THEN
        RAISE EXCEPTION 'Unsupported profile field';
    END IF;
    IF NEW.current_subscription_id IS NOT NULL AND NOT EXISTS (
        SELECT FROM public.subscriptions WHERE id=NEW.current_subscription_id AND user_id=OLD.id
        AND status<>'DELETED') THEN RAISE EXCEPTION 'Subscription owner mismatch'; END IF;
    UPDATE public.users SET language=NEW.language::text::public.locale,
        points=points+(NEW.points-OLD.points),is_trial_available=NEW.is_trial_available,
        personal_discount=NEW.personal_discount,purchase_discount=NEW.purchase_discount,
        updated_at=clock_timestamp() WHERE id=OLD.id;
    INSERT INTO profile(user_id,current_subscription_id,billing_email,is_language_manual,is_rules_accepted)
    VALUES(OLD.id,NEW.current_subscription_id,NEW.billing_email,NEW.is_language_manual,NEW.is_rules_accepted)
    ON CONFLICT(user_id) DO UPDATE SET current_subscription_id=excluded.current_subscription_id,
        billing_email=excluded.billing_email,is_language_manual=excluded.is_language_manual,
        is_rules_accepted=excluded.is_rules_accepted;
    SELECT * INTO NEW FROM users WHERE id=OLD.id;
    RETURN NEW;
END $$;
CREATE TRIGGER write_profile INSTEAD OF UPDATE ON users FOR EACH ROW EXECUTE FUNCTION write_profile();

CREATE FUNCTION write_subscription() RETURNS trigger LANGUAGE plpgsql SET search_path=tobevpn,public AS $$
DECLARE snap jsonb;
BEGIN
    IF TG_OP='UPDATE' THEN
        PERFORM FROM public.subscriptions WHERE id=OLD.id FOR UPDATE;
        IF NOT EXISTS (SELECT FROM subscriptions s WHERE s.id=OLD.id AND s IS NOT DISTINCT FROM OLD) THEN
            RAISE EXCEPTION 'Stale subscription' USING ERRCODE='40001';
        END IF;
        IF NEW.id<>OLD.id OR NEW.user_id<>OLD.user_id THEN RAISE EXCEPTION 'Immutable subscription owner'; END IF;
        IF NEW.panel_user_id IS DISTINCT FROM OLD.panel_user_id AND NEW.user_remna_id IS NOT DISTINCT FROM OLD.user_remna_id THEN
            NEW.user_remna_id:=NULL;
        END IF;
        SELECT plan_snapshot INTO snap FROM public.subscriptions WHERE id=OLD.id;
    END IF;
    IF TG_OP='INSERT' OR OLD.plan_snapshot IS DISTINCT FROM NEW.plan_snapshot THEN
        snap:=(NEW.plan_snapshot - ARRAY['id','type','duration','additional','renewal_id','panel_key']) ||
            jsonb_build_object('plan_id',(NEW.plan_snapshot->>'id')::int,
                'public_code',coalesce((SELECT public_code FROM public.plans WHERE id=(NEW.plan_snapshot->>'id')::int),''),
                'duration_days',(NEW.plan_snapshot->>'duration')::int,
                'price_paid',coalesce(snap->>'price_paid','0'),'currency',coalesce(snap->>'currency','RUB'));
    END IF;
    IF TG_OP='INSERT' THEN
        INSERT INTO public.subscriptions(user_id,remnawave_user_id,status,is_trial,traffic_limit,device_limit,
            traffic_limit_strategy,tag,internal_squads,external_squad,expire_at,url,plan_snapshot,
            paused_by_channel_leave,panel_created_at,term_anchor_day)
        VALUES(NEW.user_id,NEW.panel_user_id,NEW.status::text::subscriptionstatus,NEW.is_trial,
            NEW.traffic_limit,NEW.device_limit,NEW.traffic_limit_strategy::text::trafficlimitstrategy,
            NEW.tag,NEW.internal_squads,NEW.external_squad,NEW.expire_at,NEW.url,snap,
            coalesce(NEW.disabled_by_channel_leave,false),NEW.panel_created_at,NEW.term_anchor_day)
        RETURNING id INTO NEW.id;
    ELSE
        UPDATE public.subscriptions SET remnawave_user_id=NEW.panel_user_id,
            status=NEW.status::text::subscriptionstatus,is_trial=NEW.is_trial,
            traffic_limit=NEW.traffic_limit,device_limit=NEW.device_limit,
            traffic_limit_strategy=NEW.traffic_limit_strategy::text::trafficlimitstrategy,
            tag=NEW.tag,internal_squads=NEW.internal_squads,external_squad=NEW.external_squad,
            expire_at=NEW.expire_at,url=NEW.url,plan_snapshot=snap,
            paused_by_channel_leave=NEW.disabled_by_channel_leave,panel_created_at=NEW.panel_created_at,
            term_anchor_day=NEW.term_anchor_day,updated_at=clock_timestamp() WHERE id=OLD.id;
    END IF;
    UPDATE public.subscriptions SET device_single_reset_at=NEW.device_single_reset_at,
        device_all_reset_at=NEW.device_all_reset_at,link_reset_at=NEW.link_reset_at,
        grace_until=NEW.grace_until,grace_ended_at=NEW.grace_ended_at,grace_started_at=NEW.grace_started_at,
        expiry_disabled_at=NEW.expiry_disabled_at,expiry_disable_warned_at=NEW.expiry_disable_warned_at,
        expiry_disable_handled_at=NEW.expiry_disable_handled_at WHERE id=NEW.id;
    INSERT INTO subscription_extra VALUES(NEW.id,NEW.panel_user_id,NEW.user_remna_id,
        NEW.term_started_at,NEW.free_trial,NEW.addon_devices,NEW.addon_traffic,NEW.plan_snapshot)
    ON CONFLICT(subscription_id) DO UPDATE SET panel_user_id=excluded.panel_user_id,
        user_remna_id=excluded.user_remna_id,term_started_at=excluded.term_started_at,
        free_trial=excluded.free_trial,addon_devices=excluded.addon_devices,
        addon_traffic=excluded.addon_traffic,snapshot=excluded.snapshot;
    SELECT * INTO NEW FROM subscriptions WHERE id=NEW.id;
    RETURN NEW;
END $$;
CREATE TRIGGER write_subscription INSTEAD OF INSERT OR UPDATE ON subscriptions
FOR EACH ROW EXECUTE FUNCTION write_subscription();

CREATE FUNCTION attach_referral() RETURNS trigger LANGUAGE plpgsql SET search_path=tobevpn,public AS $$
DECLARE depth int:=array_position(ARRAY['FIRST','SECOND','THIRD'],NEW.level::text);
BEGIN
    IF TG_OP='INSERT' THEN
        INSERT INTO public.referrals(referrer_id,referred_id,level)
        VALUES(NEW.referrer_id,NEW.referred_id,depth) RETURNING id INTO NEW.id;
    ELSE
        UPDATE public.referrals SET level=depth,updated_at=now() WHERE id=OLD.id;
    END IF;
    SELECT * INTO NEW FROM referrals WHERE id=NEW.id;
    RETURN NEW;
END $$;
CREATE TRIGGER attach_referral INSTEAD OF INSERT OR UPDATE ON referrals
FOR EACH ROW EXECUTE FUNCTION attach_referral();
