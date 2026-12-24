from typing import Final

from sqlalchemy import Connection, text

FIRST_FORK_REVISION: Final[int] = 9001
_RELEASED_AS: Final[str] = "1070"
_RESTAMP_SQL: Final[str] = """
    UPDATE public.alembic_version SET version_num = :revision
    WHERE version_num = :released_as
      AND to_regclass('tobevpn.revision') IS NOT NULL
      AND NOT EXISTS (
          SELECT FROM information_schema.columns
          WHERE table_schema = 'public' AND table_name = 'announcements'
            AND column_name = 'pushed_at'
      )
"""


def restamp_fork_revision(connection: Connection) -> None:
    """v1.2.1-zchk13 numbered the ToBeVPN schema 1070, a number upstream gave to its own
    migration, which adds `announcements.pushed_at`."""
    if connection.scalar(text("SELECT to_regclass('public.alembic_version') IS NULL")):
        return
    connection.execute(
        text(_RESTAMP_SQL),
        {"revision": str(FIRST_FORK_REVISION), "released_as": _RELEASED_AS},
    )
