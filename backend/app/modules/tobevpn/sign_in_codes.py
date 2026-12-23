from datetime import timedelta
from secrets import token_hex, token_urlsafe
from typing import Final

SIGN_IN_LIFETIME: Final[timedelta] = timedelta(days=1)
PAIRING_LIFETIME: Final[timedelta] = timedelta(minutes=5)
# a TV still asks about its code for a while after the answer
PAIRING_KEPT_FOR: Final[timedelta] = PAIRING_LIFETIME + timedelta(minutes=10)


def new_sign_in_token() -> str:
    # goes into a bot link, which carries 64 characters at most
    return token_urlsafe(24)


def new_pairing_code() -> str:
    return token_hex(8).upper()
