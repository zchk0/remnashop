-- Match user_has_available_tasks and the earning audience in the old shop.
CREATE VIEW tobevpn.broadcast_task_audience AS
WITH claim_counts AS (
    SELECT task_id, count(*) AS n FROM tobevpn.channel_claims GROUP BY task_id
)
SELECT u.id AS user_id
FROM tobevpn.users u CROSS JOIN tobevpn.settings s
WHERE s.id=1 AND s.earning->>'enabled'='true'
  AND NOT u.is_blocked AND NOT u.is_bot_blocked
  AND CASE s.earning->>'audience'
      WHEN 'all' THEN true
      WHEN 'admins' THEN u.role::text IN ('ADMIN','DEV','OWNER','SYSTEM')
      WHEN 'selected' THEN coalesce(s.earning->'allowed_telegram_ids','[]'::jsonb)
                               @> jsonb_build_array(u.telegram_id)
      ELSE false END
  AND (
      EXISTS (SELECT FROM tobevpn.channel_claims c WHERE c.user_id=u.id AND c.status<>'completed')
      OR EXISTS (
          SELECT FROM tobevpn.channel_tasks t LEFT JOIN claim_counts c ON c.task_id=t.id
          WHERE t.active AND NOT t.deleted AND (t.max_claims IS NULL OR coalesce(c.n,0)<t.max_claims)
            AND (t.days>0 OR t.reset_traffic OR t.discount>0)
            AND (u.current_subscription_id IS NOT NULL OR (t.days=0 AND NOT t.reset_traffic)
                 OR (t.days>0 AND t.plan_id IS NOT NULL))
            AND NOT EXISTS (SELECT FROM tobevpn.channel_claims old
                            WHERE old.task_id=t.id AND old.user_id=u.id)
      )
  );
