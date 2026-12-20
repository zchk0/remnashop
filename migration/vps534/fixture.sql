-- Only for an empty disposable 0075 schema. Never load a production dump here.
\set ON_ERROR_STOP on
BEGIN;
DO $$
BEGIN
    IF EXISTS (SELECT FROM public.alembic_version)
       OR EXISTS (SELECT FROM public.users)
       OR EXISTS (SELECT FROM public.device_sessions)
       OR EXISTS (SELECT FROM public.transactions)
       OR EXISTS (SELECT FROM public.settings)
    THEN RAISE EXCEPTION 'Expected an empty 0075 schema'; END IF;
END $$;
SET search_path=public;
INSERT INTO alembic_version VALUES ('0075');
INSERT INTO settings (default_currency,referral,access,requirements,notifications,menu,backup,blacklist,extra,earning)
VALUES ('RUB','{"level":2,"enable":false,"accrual_strategy":"ON_EACH_PAYMENT_AND_INVITATION","reward":{"type":"EXTRA_DAYS","strategy":"AMOUNT","config":{"1":5,"2":1}}}',
'{"mode":"PUBLIC","registration_allowed":true,"payments_allowed":false}',
'{"channel_required":false,"channel_id":0,"channel_link":"","rules_required":false}', '{}','{}',
'{"max_files":7,"interval_hours":24,"enabled":false}','{"sources":[],"blocked_ids":[]}',
'{"max_subscriptions":1,"payment_markups_enabled":false}','{}');
INSERT INTO plans(order_index,is_active,type,availability,name,traffic_limit,device_limit,internal_squads,is_trial,public_code,show_duration_discount,traffic_limit_strategy,allowed_telegram_ids,allowed_emails)
SELECT i,true,'BOTH','ALL','Fixture '||i,100,2,'{}',i=1,'plan000'||i,i<5,'NO_RESET','{}','{}' FROM generate_series(1,9) i;
INSERT INTO plan_durations(days,plan_id,order_index) SELECT 30*(1+(i-1)/9),1+(i-1)%9,i FROM generate_series(1,24)i;
INSERT INTO plan_prices(currency,price,plan_duration_id) SELECT c::currency,CASE WHEN i<3 THEN 0 ELSE 100 END,i FROM generate_series(1,24)i CROSS JOIN unnest(ARRAY['RUB','XTR','USD']) c;
INSERT INTO ad_links(name,code,cost_currency) VALUES ('Test','demo534','RUB');
INSERT INTO payment_gateways(order_index,type,currency,is_active,settings)
SELECT n,t::payment_gateway_type,(CASE WHEN n=3 THEN 'XTR' WHEN n BETWEEN 6 AND 8 THEN 'USD' ELSE 'RUB' END)::currency,n BETWEEN 3 AND 6,
(CASE WHEN t='RIVARAPAY' THEN '{"methods":[{"id":"1"},{"id":"2"},{"id":"3"},{"id":"4"},{"id":"5"}]}' ELSE '{"autopay_enabled":false}' END)::jsonb
FROM unnest(ARRAY['YOOKASSA','YOOMONEY','TELEGRAM_STARS','VALUTIX','PLATEGA','CRYPTOMUS','HELEKET','CRYPTOPAY','FREEKASSA','MULENPAY','PAYMASTER','ROBOKASSA','URLPAY','WATA','RIVARAPAY','FLIPPAY']) WITH ORDINALITY AS g(t,n);
INSERT INTO users(telegram_id,name,role,language,personal_discount,purchase_discount,is_blocked,is_bot_blocked,referral_code,is_rules_accepted,is_trial_available,is_email_verified,auth_type,ad_link_id)
SELECT 9000000+i,'Synthetic '||i,(CASE i WHEN 1 THEN 'OWNER' WHEN 2 THEN 'ADMIN' ELSE 'USER' END)::user_role,'RU',0,0,false,false,'fixture'||i,false,false,false,'telegram',CASE WHEN i=3 THEN 1 END FROM generate_series(1,4)i;
INSERT INTO referrals(level,referrer_id,referred_id) VALUES ('FIRST',1,3);
INSERT INTO referral_rewards(referral_id,type,amount,is_issued,user_id) VALUES (1,'EXTRA_DAYS',3,false,1);
CREATE TEMP TABLE snap AS SELECT '{"id":3,"name":"Fixture 3","duration":30,"traffic_limit":100,"device_limit":2,"internal_squads":[],"traffic_limit_strategy":"NO_RESET","is_trial":false}'::jsonb AS plan;
INSERT INTO subscriptions(user_remna_id,status,is_trial,traffic_limit,device_limit,internal_squads,expire_at,url,plan_snapshot,traffic_limit_strategy,user_id,panel_user_id)
SELECT gen_random_uuid(),'ACTIVE',false,100,2,'{}',now()+interval '30 days','https://fixture.invalid/'||i,plan,'NO_RESET',3,CASE WHEN i<=57 THEN 103 END FROM generate_series(1,69)i,snap;
UPDATE users SET current_subscription_id=1 WHERE id=3;
INSERT INTO transactions(payment_id,status,is_test,purchase_type,gateway_type,pricing,currency,plan_snapshot,user_id,paid_at,fulfilled_at)
SELECT gen_random_uuid(),(CASE WHEN i<=639 THEN 'COMPLETED' ELSE 'CANCELED' END)::transaction_status,false,'NEW',(CASE WHEN i<=639 THEN 'PLATEGA' ELSE 'FLIPPAY' END)::payment_gateway_type,
'{"original_amount":100,"final_amount":100,"discount_percent":0}','RUB',plan,3,CASE WHEN i BETWEEN 10 AND 639 THEN now() END,CASE WHEN i BETWEEN 637 AND 639 THEN now() END FROM generate_series(1,642)i,snap;
INSERT INTO linked_devices(device_id,telegram_id,anon_traffic_bytes) SELECT 'fixture-534-'||i,9000003,0 FROM generate_series(1,3)i;
INSERT INTO device_sessions(device_id,access_token_hash,refresh_token_hash,access_expires_at,refresh_expires_at,revoked_at,verified_telegram_id)
SELECT 'fixture-534-'||i,encode(sha256(('a'||i)::bytea),'hex'),encode(sha256(('r'||i)::bytea),'hex'),now()-interval '1 hour',now()+CASE WHEN i=2 THEN interval '-1 day' ELSE interval '1 day' END,CASE WHEN i=3 THEN now() END,9000003 FROM generate_series(1,3)i;
UPDATE device_sessions SET access_token_hash=encode(sha256(convert_to(to_json('access-534-'||id)::text,'UTF8')),'hex'),refresh_token_hash=encode(sha256(convert_to(to_json('refresh-534-'||id)::text,'UTF8')),'hex') WHERE device_id IN ('fixture-534-1','fixture-534-2','fixture-534-3');
COMMIT;
