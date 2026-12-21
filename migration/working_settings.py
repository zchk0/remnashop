"""Run only on the isolated 1069 staging DB. No application services are started."""

import asyncio
import json
import sys
import traceback

import asyncpg
from app.cli.legacy.gateways import transform_gateways
from app.cli.legacy.report import MigrationReport
from app.core.security.crypt import decrypt_value, encrypt_value


class Invalid(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Invalid(message)


async def apply(db, env, rows):
    key = env["APP_CRYPT_KEY"]
    async with db.transaction():
        await db.execute(
            "LOCK TABLE bot_settings, payment_gateways IN ACCESS EXCLUSIVE MODE"
        )
        require(
            await db.fetchval("""SELECT current_database()='remnashop'
            AND (SELECT version_num FROM alembic_version)='1069'
            AND EXISTS (SELECT FROM tobevpn.session_handover)
            AND NOT EXISTS (SELECT FROM bot_settings)
            AND NOT EXISTS (SELECT FROM payment_gateways WHERE is_active OR settings IS NOT NULL
                            OR telegram_enabled OR cabinet_enabled)
            AND NOT EXISTS (SELECT FROM access_settings WHERE payments_enabled)
            AND NOT EXISTS (SELECT FROM referral_settings WHERE enabled)
            AND NOT EXISTS (SELECT FROM recurring_payments)"""),
            "unexpected staging state",
        )
        require(
            await db.fetchval("SELECT telegram_id FROM users WHERE role='OWNER'")
            == int(env["BOT_OWNER_ID"]),
            "owner mismatch",
        )
        flags = await db.fetch("""SELECT id,type,currency,order_index,is_active FROM fork_import.gateway_flags
                                   WHERE NOT excluded ORDER BY id""")
        require(
            len(flags) == len(rows) == 14
            and all(
                all(r[k] == v for k, v in flag.items()) for r, flag in zip(rows, flags)
            ),
            "gateway catalog mismatch",
        )
        active = {r["type"] for r in rows if r["is_active"]}
        require(
            active == {"TELEGRAM_STARS", "PLATEGA", "VALUTIX", "CRYPTOMUS"},
            "unexpected active gateways",
        )
        require(
            not any(
                (r["settings"] or {}).get("autopay_enabled")
                for r in rows
                if r["is_active"]
            ),
            "autopay needs review",
        )
        report = MigrationReport()
        mapped = transform_gateways(rows, crypt_key=key, report=report)
        require(
            not report.notes and len(mapped) == len(rows),
            "gateway decryption or validation failed",
        )
        for r in mapped:
            raw = r["settings"]
            stored = await db.fetchrow(
                """UPDATE payment_gateways SET settings=$1,
                is_active=$2, telegram_enabled=$2, cabinet_enabled=false
                WHERE id=$3 AND type::text=$4 AND order_index=$5
                RETURNING settings,is_active,telegram_enabled,cabinet_enabled""",
                encrypt_value(raw, key) if raw else None,
                r["is_active"],
                r["id"],
                r["type"].value,
                r["order_index"],
            )
            require(
                stored
                and stored["is_active"]
                == stored["telegram_enabled"]
                == (r["type"].value in active)
                and not stored["cabinet_enabled"]
                and (
                    decrypt_value(stored["settings"], key)
                    if stored["settings"]
                    else None
                )
                == raw,
                "gateway roundtrip failed",
            )
        tokens = [env["BOT_TOKEN"], env["BOT_SECRET_TOKEN"]]
        require(all(tokens), "missing Telegram settings")
        saved = await db.fetchrow(
            """INSERT INTO bot_settings(id,token,secret_token,drop_pending_updates)
                    VALUES (1,$1,$2,false) RETURNING token,secret_token""",
            *(encrypt_value(v, key) for v in tokens),
        )
        require(
            [decrypt_value(v, key) for v in saved] == tokens,
            "Telegram roundtrip failed",
        )
        require(
            await db.execute(
                """UPDATE shop_settings SET support_telegram=$1,support_url=$2 WHERE id=1""",
                env["BOT_SUPPORT_USERNAME"].lstrip("@") or None,
                env["BOT_SUPPORT_URL"] or None,
            )
            == "UPDATE 1",
            "missing shop",
        )
        for table, field, expr in (
            ("access_settings", "payments_enabled", "access->>'payments_allowed'"),
            ("referral_settings", "enabled", "referral->>'enable'"),
        ):
            require(
                await db.execute(f"""UPDATE {table} SET {field}=(SELECT ({expr})::boolean
                         FROM fork_import.shop_flags) WHERE id=1""")
                == "UPDATE 1",
                "missing shop flags",
            )


async def main():
    data = json.load(sys.stdin)
    db = await asyncpg.connect("postgresql://remnashop@127.0.0.1/remnashop")
    try:
        await apply(db, data["env"], data["rows"])
    finally:
        await db.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        lines = [
            str(f.lineno)
            for f in traceback.extract_tb(exc.__traceback__)
            if f.filename == __file__
        ]
        reason = str(exc) if isinstance(exc, Invalid) else type(exc).__name__
        print("ERROR:  rehearsal: settings", reason, ",".join(lines), file=sys.stderr)
        sys.exit(1)
