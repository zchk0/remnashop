-- Executed before COMMIT. These controls belong to the SHA-256 pinned by rehearse.py.
DO $$
DECLARE
    expected record;
BEGIN
    SELECT * INTO STRICT expected FROM (VALUES
        (74245,20240,3423,3569,416,564,22,2567,3153,14,332,50,171,111,11,
         1173,519,654,144451,160,61,35,19,71,12,124,28203,618071039142,25148,23186,4252,461,
         8,4353,360,5676,263,87),
        (82265,23323,3571,3727,433,543,20,2731,3294,41,320,57,163,100,10,
         1212,530,682,151364,166,67,38,22,80,15,138,29632,666437490861,26428,23774,5463,493,
         11,6607,523,7930,938,312)
    ) AS snapshot(archive_rows,mappings,users,subscriptions,deleted,active,limited,expired,
        current_subs,credited,review,without_payment,one_candidate,several_candidates,creation,
        orders,canceled,paid,rubles,activations,linked,referrals,rewards,days,invitations,claims,
        devices,traffic,anonymous,sessions,push,tokens,campaigns,sent,failed,receipts,events,outbox)
    WHERE archive_rows=(SELECT count(*) FROM incoming WHERE kind<>'assets');
    PERFORM pg_temp.require((SELECT count(*) FROM fork_import.source_rows)=expected.archive_rows
        AND (SELECT count(*) FROM fork_import.id_map)=expected.mappings
        AND (SELECT count(*) FROM users)=expected.users
        AND (SELECT count(*) FROM user_registrations WHERE source='BOT')=expected.users
        AND (SELECT count(*) FROM users WHERE role='OWNER')=1
        AND (SELECT count(*) FROM users WHERE role='ADMIN')=1
        AND (SELECT count(*) FROM users WHERE role='USER')=expected.users-2
        AND NOT EXISTS (SELECT FROM users WHERE password_hash IS NOT NULL OR login IS NOT NULL)
        AND NOT EXISTS (
            SELECT FROM fork_import.source_rows r LEFT JOIN users u ON u.id::text=r.key
            WHERE r.kind='users' AND (u.role::text IS DISTINCT FROM r.data->>'role'
                OR u.telegram_id IS DISTINCT FROM (r.data->>'telegram_id')::bigint)
        )
        AND (SELECT owner_claim_pending FROM oauth_settings WHERE id=1) IS TRUE
        AND (SELECT count(*) FROM fork_import.ad_attributions a JOIN users u ON a.user_id=u.id
              JOIN ad_links l ON l.id=a.ad_link_id WHERE a.channel IS NULL)=1
        AND NOT EXISTS (SELECT FROM ad_link_attributions), 'account or attribution mismatch');

    PERFORM pg_temp.require((SELECT count(*) FROM subscriptions)=expected.subscriptions
        AND (SELECT count(*) FROM subscriptions WHERE status='DELETED')=expected.deleted
        AND (SELECT count(*) FROM subscriptions WHERE status='ACTIVE')=expected.active
        AND (SELECT count(*) FROM subscriptions WHERE status='LIMITED')=expected.limited
        AND (SELECT count(*) FROM subscriptions WHERE status='EXPIRED')=expected.expired
        AND (SELECT count(DISTINCT remnawave_user_id) FROM subscriptions WHERE status<>'DELETED')=expected.current_subs
        AND (SELECT count(*) FROM fork_import.subscription_history WHERE is_current)=expected.current_subs
        AND (SELECT count(*) FROM fork_import.subscription_history WHERE panel_user_id IS NULL)=12
        AND NOT EXISTS (
            SELECT FROM fork_import.subscription_history h LEFT JOIN subscriptions s ON h.id=s.id
            WHERE (h.panel_user_id IS NULL) <> (s.id IS NULL)
               OR (h.is_current AND (s.status::text IS DISTINCT FROM h.original_status
                   OR s.remnawave_user_id IS DISTINCT FROM h.panel_user_id
                   OR s.user_id IS DISTINCT FROM h.user_id))
               OR (NOT h.is_current AND s.status<>'DELETED')
        ) AND (SELECT count(*) FROM credit_segments)=expected.subscriptions
        AND (SELECT count(*) FROM credit_segments WHERE payment_key IS NOT NULL)=expected.credited,
        'subscription ownership, status or credit mismatch');

    PERFORM pg_temp.require(NOT EXISTS (
            SELECT FROM shop_settings WHERE plan_change_credit_enabled OR plan_change_traffic_cap_enabled)
        AND (SELECT count(*)=expected.review AND count(*) FILTER (WHERE paid_orders=0)=expected.without_payment
             AND count(*) FILTER (WHERE candidate_count=1)=expected.one_candidate
             AND count(*) FILTER (WHERE candidate_count>1)=expected.several_candidates
             AND count(*) FILTER (WHERE matched_creation)=expected.creation
             AND count(*) FILTER (WHERE matched_start)=3
             FROM fork_import.credit_review)
        AND NOT EXISTS (
            SELECT FROM credit_segments cs LEFT JOIN transactions t
                ON t.idempotency_key=cs.payment_key
            WHERE cs.payment_key IS NOT NULL AND (
                t.fulfilled_subscription_id IS DISTINCT FROM cs.subscription_id
                OR t.status<>'PAID' OR (t.plan_snapshot->>'price_paid')::numeric<>cs.paid OR t.currency<>cs.currency)
        ), 'credit policy or payment evidence mismatch');

    PERFORM pg_temp.require((SELECT count(*) FROM transactions)=expected.orders
        AND (SELECT count(*) FROM transactions WHERE status='CANCELED')=expected.canceled
        AND (SELECT count(*) FROM transactions WHERE status='PAID' AND NOT is_test)=expected.paid
        AND (SELECT count(*) FROM transactions WHERE status='PAID' AND fulfilled_subscription_id IS NULL)=639
        AND NOT EXISTS (SELECT FROM transactions WHERE status='PAID'
                         AND (paid_at IS NULL OR fulfilled_at IS NULL))
        AND NOT EXISTS (
            SELECT FROM transactions t JOIN subscriptions s ON s.id=t.fulfilled_subscription_id
            WHERE t.user_id<>s.user_id
        ) AND NOT EXISTS (
            SELECT FROM transactions t JOIN fork_import.source_rows r
              ON r.kind='transactions' AND r.key=t.id::text
            WHERE t.idempotency_key IS DISTINCT FROM r.data->>'payment_id'
               OR t.final_price IS DISTINCT FROM (r.data#>>'{pricing,final_amount}')::numeric
               OR (t.plan_snapshot->>'price_paid')::numeric IS DISTINCT FROM
                   coalesce(r.data#>>'{pricing,plan_amount}',r.data#>>'{pricing,final_amount}')::numeric
               OR t.external_payment_id IS DISTINCT FROM (CASE WHEN t.gateway_type IN ('PLATEGA','VALUTIX')
                       THEN r.data->>'payment_id' ELSE r.data->>'provider_payment_id' END)
               OR t.gateway_account IS DISTINCT FROM r.data->>'gateway_account'
               OR t.method_markup_percent IS DISTINCT FROM coalesce((r.data#>>'{pricing,method_markup_percent}')::numeric,0)
               OR t.min_amount_raise <> 0
               OR t.currency::text IS DISTINCT FROM r.data->>'currency'
               OR t.fulfilled_subscription_id IS DISTINCT FROM (r.data->>'issued_subscription_id')::int
               OR t.anchor_unrated <> (t.currency<>'RUB')
        ) AND (SELECT jsonb_object_agg(currency,total) FROM (
            SELECT currency,sum(final_price) AS total FROM transactions
            WHERE status='PAID' GROUP BY currency
        ) paid)=jsonb_build_object('RUB',expected.rubles,'XTR',6439,'USD',0.30),
        'orders, fulfillment or totals mismatch');

    PERFORM pg_temp.require((SELECT count(*) FROM promocodes)=19
        AND (SELECT count(*) FROM promocodes WHERE is_active)=18
        AND (SELECT count(*) FROM promocode_activations)=expected.activations
        AND (SELECT count(*) FROM promocode_activations WHERE subscription_id IS NOT NULL)=expected.linked
        AND NOT EXISTS (
            SELECT FROM promocode_activations a JOIN subscriptions s ON s.id=a.subscription_id
            WHERE a.user_id<>s.user_id
        ) AND (SELECT count(*) FROM referrals)=expected.referrals
        AND (SELECT count(*) FROM referral_rewards)=expected.rewards
        AND (SELECT sum(amount) FROM referral_rewards WHERE type='EXTRA_DAYS')=expected.days
        AND (SELECT count(DISTINCT referral_id) FROM fork_import.invitation_history)=expected.invitations
        AND NOT EXISTS (
            SELECT FROM referral_rewards r JOIN referrals f ON f.id=r.referral_id
            WHERE f.referrer_id IS DISTINCT FROM r.referrer_id
        ) AND NOT EXISTS (SELECT FROM referral_rewards r JOIN fork_import.review x
                          ON x.issue='unissued_reward' AND x.source_id=r.id)
        AND (SELECT count(*) FROM fork_import.channel_rewards c JOIN users u ON c.user_id=u.id
             WHERE c.claim->>'status'='completed')=expected.claims, 'promocodes or referral rewards mismatch');

    PERFORM pg_temp.require((SELECT count(*) FROM fork_import.devices)=expected.devices
        AND (SELECT sum(anon_traffic_bytes) FROM fork_import.devices)=expected.traffic
        AND (SELECT count(*) FROM fork_import.devices WHERE telegram_id IS NULL)=expected.anonymous
        AND NOT EXISTS (SELECT FROM fork_import.devices d LEFT JOIN users u USING (telegram_id)
                        WHERE d.telegram_id IS NOT NULL AND u.id IS NULL)
        AND (SELECT count(DISTINCT session_id) FROM fork_import.sessions)=expected.sessions
        AND (SELECT count(*) FROM fork_import.sessions WHERE had_push)=expected.push
        AND (SELECT count(*) FROM fork_import.unresolved_sessions WHERE kind='auth_tokens')=expected.tokens
        AND (SELECT count(*) FROM fork_import.unresolved_sessions WHERE kind='tv_pairing_codes')=2
        AND NOT EXISTS (
            SELECT FROM fork_import.source_rows WHERE kind IN ('auth_tokens','device_sessions','tv_pairing_codes')
            AND data ?| ARRAY['token','code','push_token','access_token_hash',
                              'refresh_token_hash','integrity_token_hash']
        ) AND NOT EXISTS (
            SELECT FROM fork_import.source_rows r LEFT JOIN fork_import.source_rows n
              ON n.kind='tobevpn_notifications' AND n.key=r.data->>'notification_id'
            WHERE r.kind IN ('tobevpn_notification_recipients','tobevpn_notification_reads') AND n.key IS NULL
        ), 'device history or retired sessions mismatch');

    PERFORM pg_temp.require((SELECT count(*) FROM broadcasts WHERE status='COMPLETED')=expected.campaigns
        AND (SELECT count(*) FROM broadcasts WHERE status='DRAFT'
             AND audience='{"available_tasks":true}'::jsonb AND total_count=0)=1
        AND NOT EXISTS (SELECT FROM broadcasts WHERE status NOT IN ('COMPLETED','DRAFT')
            OR scheduled_at IS NOT NULL OR started_at IS NOT NULL OR recall_requested_at IS NOT NULL
            OR media_file_id IS NOT NULL)
        AND (SELECT count(*) FROM broadcast_recipients WHERE status='SENT')=expected.sent
        AND (SELECT count(*) FROM broadcast_recipients WHERE status='FAILED')=expected.failed
        AND NOT EXISTS (SELECT FROM broadcast_recipients WHERE status NOT IN ('SENT','FAILED'))
        AND NOT EXISTS (
            SELECT FROM broadcasts b LEFT JOIN broadcast_recipients r ON r.broadcast_id=b.id
            GROUP BY b.id HAVING count(r.id)<>b.total_count
                OR count(*) FILTER (WHERE r.status='SENT')<>b.sent_count
                OR count(*) FILTER (WHERE r.status='FAILED')<>b.failed_count
        ) AND (SELECT count(*) FROM fork_import.source_rows WHERE kind='broadcast_deliveries')=expected.receipts
        AND (SELECT count(*) FROM fork_import.source_rows WHERE kind='event_log')=expected.events
        AND (SELECT count(*) FROM fork_import.source_rows WHERE kind='event_outbox'
             AND data->>'status'='done')=expected.outbox
        AND (SELECT count(*) FROM fork_import.assets)=4
        AND (SELECT sum(octet_length(content)) FROM fork_import.assets)=492000
        AND NOT EXISTS (SELECT FROM event_outbox) AND NOT EXISTS (SELECT FROM recurring_payments)
        AND NOT EXISTS (SELECT FROM user_sessions) AND NOT EXISTS (SELECT FROM push_subscriptions)
        AND NOT EXISTS (SELECT FROM legal_acceptances) AND NOT EXISTS (SELECT FROM legal_document_revisions)
        AND NOT EXISTS (SELECT FROM bot_settings) AND NOT EXISTS (SELECT FROM payment_waitlist),
        'delivery, media or queue mismatch');
END $$;
SELECT 'users',count(*) FROM users
UNION ALL SELECT 'subscriptions',count(*) FROM subscriptions
UNION ALL SELECT 'orders',count(*) FROM transactions
UNION ALL SELECT 'missing credit price',count(*) FROM subscriptions
    WHERE NOT is_trial AND status<>'DELETED' AND (plan_snapshot->>'price_paid')::numeric=0
UNION ALL SELECT 'activations',count(*) FROM promocode_activations
UNION ALL SELECT 'referral rewards',count(*) FROM referral_rewards
UNION ALL SELECT 'broadcast recipients',count(*) FROM broadcast_recipients
UNION ALL SELECT 'devices',count(*) FROM fork_import.devices
UNION ALL SELECT 'sessions',count(*) FROM fork_import.sessions
UNION ALL SELECT 'assets',count(*) FROM fork_import.assets
UNION ALL SELECT 'all mappings',count(*) FROM fork_import.id_map;
