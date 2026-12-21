"""Build verified 0075 and 1069 restore points without starting a shop or contacting providers."""

import argparse
import hashlib
import json
import logging
import secrets
from pathlib import Path

import rehearse as lab
from check_rollback import files, require_unchanged, state
from check_tobevpn import isolated_services

HERE = Path(__file__).resolve().parent
LOG = logging.getLogger("stage")


def dump(db):
    return lab.docker(
        "exec", db, "pg_dump", "-Fc", "--no-acl", "-U", "remnashop", "remnashop"
    )


def restore(db, data, revision):
    lab.docker(
        "exec",
        "-i",
        db,
        "pg_restore",
        "--single-transaction",
        "--exit-on-error",
        "--no-owner",
        "--no-acl",
        "-U",
        "remnashop",
        "-d",
        "remnashop",
        data=data,
    )
    lab.require_schema(db, revision, 37 if revision == "0075" else 72)


def target_sql(container, sql):
    return lab.docker(
        "exec",
        "-i",
        container,
        "psql",
        "-XAtq",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        "shop121",
        "-d",
        "remnashop_121",
        data=sql,
    )


def install_empty(container, data, expected):
    if (
        target_sql(
            container,
            b"""SELECT current_database()='remnashop_121' AND current_user='shop121'
        AND NOT EXISTS (SELECT FROM pg_namespace WHERE nspname NOT LIKE 'pg_%'
            AND nspname NOT IN ('information_schema','public'))
        AND NOT EXISTS (SELECT FROM pg_class WHERE relnamespace='public'::regnamespace)
        AND NOT EXISTS (SELECT FROM pg_stat_activity WHERE datname=current_database()
            AND backend_type='client backend' AND pid<>pg_backend_pid());""",
        ).strip()
        != b"t"
    ):
        raise RuntimeError("Expected an idle, empty 121 database")
    lab.docker(
        "exec",
        "-i",
        container,
        "pg_restore",
        "--single-transaction",
        "--exit-on-error",
        "--no-owner",
        "--no-acl",
        "-U",
        "shop121",
        "-d",
        "remnashop_121",
        data=data,
    )
    rows = target_sql(container, lab.sql_file("fingerprint.sql"))
    result = {}
    for row in rows.splitlines():
        kind, name, metrics = row.split(b"|", 2)
        result[kind + b" " + name] = metrics
    require_unchanged(expected, result)
    LOG.info("Verified 1069 under shop121 with %d fingerprints", len(result))


def handover(source, target, test, device_image):
    nonce = secrets.token_hex(24)
    lab.sql(
        target,
        f"CREATE TABLE staging_guard(nonce text); INSERT INTO staging_guard VALUES ('{nonce}');".encode(),
    )
    with isolated_services(target) as (_, options):
        result = lab.docker(
            "run",
            "--rm",
            "-i",
            *options,
            "-v",
            f"{(HERE / 'sessions').as_posix()}:/opt/remnashop/session_checks:ro",
            device_image,
            "python",
            "-m",
            "session_checks.commit",
            nonce,
            *(["test"] if test else []),
            data=lab.sql(source, lab.sql_file("sessions/export.sql")),
        )
    fields = result.splitlines()[-1].split()
    if (
        len(fields) != 8
        or fields[0] != b"COMMIT"
        or not all(v.isdigit() for v in fields[1:])
    ):
        raise RuntimeError("Missing session commit")
    counts = list(map(int, fields[1:]))
    if counts[0] != int(lab.sql(source, b"SELECT count(*) FROM device_sessions")):
        raise RuntimeError("Session count differs")
    LOG.info("Sessions total/renewable/access/revoked/expired/verified/push %s", counts)
    return counts


def transfer_settings(source, target, env, test):
    rows = json.loads(
        lab.sql(
            source,
            b"""
        SELECT json_agg(g ORDER BY id) FROM (
            SELECT id,type,currency,order_index,is_active,settings::jsonb AS settings
            FROM payment_gateways WHERE type::text NOT IN ('FLIPPAY','RIVARAPAY')
        ) g""",
        )
    )

    def run(values):
        lab.docker(
            "run",
            "--rm",
            "-i",
            "--network",
            f"container:{target}",
            "--log-driver",
            "none",
            "-v",
            f"{HERE / 'working_settings.py'}:/settings.py:ro",
            "--entrypoint",
            "python",
            *lab.test_environment(),
            lab.IMAGE,
            "-c",
            "import runpy; runpy.run_path('/settings.py', run_name='__main__')",
            data=json.dumps({"env": values, "rows": rows}).encode(),
        )

    def rejected(values, expected):
        try:
            run(values)
        except RuntimeError as error:
            if expected not in str(error):
                raise
        else:
            raise RuntimeError("Unsafe settings accepted")

    if test:
        rejected(dict(env, BOT_OWNER_ID="-1"), "owner mismatch")
        rejected(dict(env, APP_CRYPT_KEY="invalid"), "gateway decryption")
        rejected(dict(env, BOT_TOKEN=""), "missing Telegram")
    run(env)
    if test:
        rejected(env, "unexpected staging state")
    LOG.info("Verified Telegram and 14 gateways, including 4 active methods")


def stage(
    original,
    media,
    baseline,
    test=False,
    device_image="remnashop-migration-fork:0075",
    settings=None,
):
    with lab.database("source") as source, lab.database("target") as target:
        restore(source, original, "0075")
        lab.sql(
            source,
            b"ALTER DATABASE remnashop SET default_transaction_read_only = on;",
            "postgres",
        )
        require_unchanged(baseline, state(source))
        LOG.info("Verified 0075 restore against %d fingerprints", len(baseline))
        lab.migrate(target)
        lab.require_schema(target, "1069", 72)
        lab.import_catalog(source, target, False)
        rows = lab.sql(source, lab.sql_file("export-data.sql"))
        script = lab.import_sql("import-data.sql", rows + media)
        checks = lab.sql_file("check-stage.sql")
        if test:
            checks += b"\n" + lab.sql_file("check-data.sql")
        if script.count(b"-- data checks\n") != 1:
            raise RuntimeError("Missing data check location")
        lab.sql(target, script.replace(b"-- data checks\n", checks))
        digest = hashlib.sha256(rows).digest()
        lab.reconcile(source, target, digest)
        counts = handover(source, target, test, device_image)
        lab.reconcile(source, target, digest)
        require_unchanged(baseline, state(source))
        if settings is not None:
            before = state(target)
            transfer_settings(source, target, settings, test)
        final = state(target)
        if settings is not None:
            allowed = {
                b"table public." + table
                for table in (
                    b"shop_settings",
                    b"bot_settings",
                    b"payment_gateways",
                    b"access_settings",
                    b"referral_settings",
                )
            }
            require_unchanged(
                {k: v for k, v in before.items() if k not in allowed},
                {k: v for k, v in final.items() if k not in allowed},
            )
        if b"table tobevpn.session_handover" not in final:
            raise RuntimeError("Missing session guard")
        prepared = dump(target)
    with lab.database("rollback") as fresh:
        restore(fresh, prepared, "1069")
        require_unchanged(final, state(fresh))
        LOG.info("Verified 1069 restore against %d fingerprints", len(final))
        if test:
            lab.sql(
                fresh,
                b"UPDATE tobevpn.device_sessions SET revoked_at=now() WHERE id=(SELECT min(id) FROM tobevpn.device_sessions WHERE revoked_at IS NULL)",
            )
            try:
                require_unchanged(final, state(fresh))
            except RuntimeError:
                LOG.info("Changed session blocked rollback")
            else:
                raise RuntimeError("Session change undetected")
    if test:
        with lab.database("install") as clean:
            lab.sql(
                clean,
                b"CREATE ROLE shop121 LOGIN; CREATE DATABASE remnashop_121 OWNER shop121;",
                "postgres",
            )
            install_empty(clean, prepared, final)
            try:
                install_empty(clean, prepared, final)
            except RuntimeError as error:
                if "idle, empty" not in str(error):
                    raise
            else:
                raise RuntimeError("Accepted non-empty destination")
    return prepared, final, counts


def rehearsal_settings(env):
    # Only for pinned snapshots. Keep the actual bot and support details out of tests.
    def literal(name):
        values = [
            line.split(b"=", 1)[1]
            for line in env.splitlines()
            if line.startswith(name + b"=")
        ]
        if len(values) != 1:
            raise ValueError("Missing or duplicate rehearsal field")
        return values[0].decode().strip().strip("\"'")

    return dict(
        APP_CRYPT_KEY=literal(b"APP_CRYPT_KEY"),
        BOT_OWNER_ID=literal(b"BOT_OWNER_ID"),
        BOT_TOKEN="100000:dummy",
        BOT_SECRET_TOKEN="dummy",
        BOT_SUPPORT_URL="https://example.invalid",
        BOT_SUPPORT_USERNAME="example",
    )


def rehearse(archive, with_settings=False):
    body = lab.shop_section(archive)
    env = files(archive)
    settings = rehearsal_settings(env) if with_settings else None
    with lab.database("snapshot") as db:
        lab.sql(db, body)
        lab.require_schema(db, "0075", 37)
        original = dump(db)
        baseline = state(db)
    stage(original, lab.media_rows(archive), baseline, test=True, settings=settings)
    LOG.info("Passed. No persistent database or session export.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument(
        "--check-settings",
        action="store_true",
        help="Use local fork API image and synthetic Telegram credentials",
    )
    args = parser.parse_args()
    if args.check_settings:
        lab.IMAGE = "rs532-api:check"
    rehearse(args.archive, args.check_settings)
