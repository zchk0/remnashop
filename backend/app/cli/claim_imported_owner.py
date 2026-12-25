"""Claim an imported owner from the private API container, before connecting Caddy."""

import asyncio
import getpass
import os
import sys
import warnings

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.core.db.crypt_key import assert_crypt_key_matches
from app.core.db.standalone import standalone_session
from app.core.security import hash_password, verify_password
from app.modules.auth import BootstrapRequest, owner_setup_code
from app.modules.settings import SettingsRepository
from app.modules.users import UserRepository


class ClaimDeniedError(Exception):
    pass


async def claim(
    session: AsyncSession, expected: int, credentials: BootstrapRequest, pepper: str
) -> None:
    settings = SettingsRepository(session)
    users = UserRepository(session)
    auth = await settings.lock_oauth_settings(exclusive=True)
    if not auth.owner_claim_pending or not auth.password_login_enabled:
        raise ClaimDeniedError("Owner registration is closed or password login is disabled.")
    owner = await users.find_owner_for_update()
    if (
        owner is None
        or owner.telegram_id != expected
        or owner.login
        or owner.password_hash
        or owner.deleted_at is not None
        or owner.is_blocked
    ):
        raise ClaimDeniedError(
            "Expected one unclaimed, active Telegram owner matching BOT_OWNER_ID."
        )
    saved = await users.claim_owner(
        owner.id,
        login=credentials.login,
        name=owner.name or credentials.login,
        password_hash=await hash_password(credentials.password, pepper),
    )
    if not saved.password_hash or not await verify_password(
        credentials.password, saved.password_hash, pepper
    ):
        raise ClaimDeniedError("Password verification failed.")
    await settings.clear_owner_claim()


async def main() -> None:
    config = AppConfig.get()
    if (
        not sys.stdin.isatty()
        or config.database.name != "remnashop_121"
        or config.database.host != "rs121-db"
    ):
        raise ClaimDeniedError("Use an interactive terminal in the migration API container.")
    await assert_crypt_key_matches(config)
    expected = int(os.environ["BOT_OWNER_ID"])
    warnings.simplefilter("error", getpass.GetPassWarning)
    login = input("Owner login: ").strip()
    password = getpass.getpass("Password: ")
    if password != getpass.getpass("Repeat password: "):
        raise ClaimDeniedError("Passwords differ.")
    credentials = BootstrapRequest(
        login=login,
        password=password,
        setup_code=owner_setup_code(config.jwt_secret.get_secret_value()),
    )
    async with standalone_session(config) as session, session.begin():
        await claim(session, expected, credentials, config.crypt_key.get_secret_value())
    sys.stdout.write("Owner login configured. Public registration is closed.\n")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except ClaimDeniedError as error:
        sys.exit(str(error))
    except Exception:
        # Pydantic and database exceptions can include the supplied credentials.
        sys.exit("Claim failed. Check login, password policy and migration configuration.")
