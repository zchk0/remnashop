#!/usr/bin/env bash
set -euo pipefail
umask 077
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
case "${1:-}" in
  prepare)
    shift
    exec python3 "$root/deploy/migrate_env.py" "$@"
    ;;
  preflight|upgrade|status|rollback|finish|archive-freeze|archive-cache|archive-owner)
    exec python3 "$root/migration/cutover.py" "$@"
    ;;
  *)
    echo 'Usage: bash migrate.sh prepare [--source /opt/remnashop/.env] [--dry-run]' >&2
    echo '       bash migrate.sh preflight|upgrade [--release TAG] [--variant external|internal] [--pull]' >&2
    echo '       bash migrate.sh status|rollback|finish|archive-freeze|archive-cache|archive-owner' >&2
    exit 2
    ;;
esac
