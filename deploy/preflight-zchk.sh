#!/usr/bin/env bash
# Production preparation only. No stop, restart, upgrade or routing change.
set -euo pipefail
umask 077
tag=v1.2.1-zchk1
commit=722e7918e3fdf12e9ea1cdd9c269aedf8c9fd561
new=/opt/remnashop-121
old=/opt/remnashop
[[ $EUID == 0 && -f "$old/.env" && -f /opt/caddy/Caddyfile ]] || { echo "Expected the production host and root shell" >&2; exit 1; }
cd "$old"
python3 -c 'import sys; sys.exit(sys.version_info < (3,11))' || { echo "Python 3.11+ required"; exit 1; }
docker compose version
df -h /opt "$(docker info --format '{{.DockerRootDir}}')"
services=(remnashop remnashop-taskiq-worker remnashop-taskiq-scheduler remnashop-db remnashop-redis)
running() {
    docker inspect --format '{{.Name}} {{.Id}} {{.State.Running}} {{.State.StartedAt}}' "${services[@]}"
}
before=$(running)
[[ $(grep -c ' true ' <<<"$before") == 5 ]] || { echo "Check legacy containers"; exit 1; }
trap 'if [[ "$(running)" != "$before" ]]; then echo "WARNING: check legacy service state" >&2; exit 1; fi; echo "Legacy container IDs and start times unchanged."' EXIT
[[ ! -L "$new" ]] || exit 1
if [[ ! -e "$new" ]]; then
    git clone --quiet --depth 1 --branch "$tag" https://github.com/zchk0/remnashop.git "$new"
fi
cd "$new"
[[ $(git rev-parse --show-toplevel) == "$new" && $(git rev-parse HEAD) == "$commit" ]] || { echo "Target directory does not match the verified tag"; exit 1; }
git diff --quiet HEAD -- || { echo "Tracked files changed in target"; exit 1; }
[[ -z $(git ls-files --others --exclude-standard) ]] || { echo "Review unexpected target files"; exit 1; }
python3 -I - <<'PY'
from pathlib import Path
import sys
sys.path.insert(0,str(Path.cwd()/'migration'))
import rehearse as lab
lab.require_schema("remnashop-db","0075",37)

EXPECTED = {"banners/default.jpg":102840,"banners/ru/earning.png":386498,
            "translations/ru/custom.ftl":1486,"translations/en/custom.ftl":1176}
assets=Path("/opt/remnashop/assets")
for name,size in EXPECTED.items():
    path=assets/name
    if path.is_symlink() or not path.is_file() or path.stat().st_size!=size:
        raise SystemExit("Check legacy asset: "+name)
print("Asset sizes OK")
# Extract the exact checks from the verified release. Do not copy user data out.
catalog=lab.sql_file("export-catalog.sql").decode()
review=catalog.split("AS exceptions",1)
if len(review)!=2 or "UNION ALL SELECT 'review'" not in review[0]:
    raise SystemExit("Unexpected catalog format")
exceptions=review[0].split("UNION ALL SELECT 'review'",1)[1].split("FROM (",1)[1].rstrip().removesuffix(")")
order=lab.sql_file("import-data.sql").decode().split("-- Only orders",1)[1]
pending=order.split("AND NOT coalesce((",1)[1].split("), false)",1)[0]
checks=f"""
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout='30s';
SET LOCAL lock_timeout='2s';
SELECT 'database_bytes',pg_database_size(current_database())
UNION ALL SELECT 'review',count(*) FROM ({exceptions}) x
UNION ALL SELECT 'plans',count(*) FROM plans
UNION ALL SELECT 'durations',count(*) FROM plan_durations
UNION ALL SELECT 'prices',count(*) FROM plan_prices
UNION ALL SELECT 'gateways',count(*) FROM payment_gateways
UNION ALL SELECT 'active',count(*) FROM payment_gateways WHERE is_active
UNION ALL SELECT 'supported_active',count(*) FROM payment_gateways WHERE is_active AND type::text IN ('PLATEGA','VALUTIX','CRYPTOMUS','TELEGRAM_STARS')
UNION ALL SELECT 'pending',count(*) FROM transactions WHERE status::text='PENDING'
UNION ALL SELECT 'pending_review',count(*) FROM (SELECT to_jsonb(t) AS data FROM transactions t WHERE status::text='PENDING') q WHERE NOT coalesce(({pending}),false)
UNION ALL SELECT 'outbox',count(*) FROM event_outbox WHERE status::text<>'done';
COMMIT;
"""
rows=lab.sql("remnashop-db",checks.encode()).decode().splitlines()
metrics={k:int(v) for k,v in (line.split("|") for line in rows)}
print(metrics)
expected=dict(review=1357, plans=9,durations=24,prices=72,gateways=16,active=4,supported_active=4,pending_review=0,outbox=0)
if any(metrics.get(k)!=v for k,v in expected.items()):
    raise SystemExit("Check counts or retry after pending tasks finish")
guard=lab.sql_file("export-data.sql").split(b"COPY (",1)[0].replace(b"SET LOCAL TIME ZONE",b"SET LOCAL statement_timeout='30s'; SET LOCAL lock_timeout='2s'; SET LOCAL TIME ZONE")
lab.sql("remnashop-db",guard+b"ROLLBACK;")
PY
if [[ -d /opt/remnashop-cutover/returned-owner ]]; then
    PYTHONPATH="$new/migration" python3 -P /root/cutover-zchk.py preflight --variant external --release "$tag" --pull
else
    bash migrate.sh preflight --variant external --release "$tag" --pull
fi
echo "Preflight complete. No upgrade requested."
