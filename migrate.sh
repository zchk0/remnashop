#!/usr/bin/env bash
set -euo pipefail
umask 077
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
case "${1:-}" in
  prepare)
    shift
    exec python3 "$root/deploy/migrate_env.py" "$@"
    ;;
  *)
    echo 'Usage: bash migrate.sh prepare [--source /opt/remnashop/.env] [--dry-run]' >&2
    exit 2
    ;;
esac
