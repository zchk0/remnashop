from pathlib import Path
from typing import Final, Sequence, Union

from alembic import op

revision: str = "1070"
down_revision: Union[str, None] = "1069"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SCHEMA_SQL: Final[Path] = Path(__file__).parents[1] / "sql" / "1070_tobevpn_schema.sql"
# the last version the separate device service installed
_INSTALLED_VERSION: Final[int] = 9

# dropping `public` takes these along and leaves the tables of `tobevpn` behind
_MISSING_SQL: Final[str] = """
    SELECT name FROM unnest(ARRAY[
        'users', 'subscriptions', 'promocodes', 'referrals', 'referral_rewards', 'transactions',
        'broadcast_task_audience', 'channel_claims', 'device_sessions', 'platega_mandates',
        'promocode_activations', 'yearly_reward_grants']) AS name
     WHERE to_regclass('tobevpn.' || name) IS NULL
    UNION ALL
    SELECT name FROM unnest(ARRAY[
        'tobevpn_receive_activation', 'check_upstream_claim', 'platega_excludes_yookassa']) AS name
     WHERE NOT EXISTS (SELECT FROM pg_trigger WHERE tgname = name)
"""


def upgrade() -> None:
    # outside `tobevpn`, so both are needed whether or not the schema is already there
    op.execute("ALTER TYPE public.payment_gateway_type ADD VALUE IF NOT EXISTS 'RIVARAPAY'")
    op.execute("ALTER TYPE public.broadcastdelivery ADD VALUE IF NOT EXISTS 'APP'")
    op.execute("ALTER TYPE public.broadcastchannel ADD VALUE IF NOT EXISTS 'APP'")

    connection = op.get_bind()
    if connection.exec_driver_sql("SELECT to_regnamespace('tobevpn') IS NOT NULL").scalar():
        _check_installed()
        return
    if connection.exec_driver_sql("SELECT EXISTS (SELECT FROM public.users)").scalar():
        raise RuntimeError(
            "The shop has customers but no 'tobevpn' schema: their devices, tasks and used "
            "promocodes would be lost. Restore a backup that contains it"
        )

    search_path = connection.exec_driver_sql("SHOW search_path").scalar_one()
    op.execute("CREATE SCHEMA tobevpn")
    op.execute("SET LOCAL search_path = tobevpn, public")
    script = _SCHEMA_SQL.read_text(encoding="utf-8")
    # the driver itself runs a script of several statements, a prepared statement can't
    connection.connection.dbapi_connection.run_async(lambda driver: driver.execute(script))  # type: ignore[union-attr]
    connection.exec_driver_sql("SELECT set_config('search_path', $1, true)", (search_path,))


def _check_installed() -> None:
    connection = op.get_bind()
    version = None
    if connection.exec_driver_sql("SELECT to_regclass('tobevpn.revision') IS NOT NULL").scalar():
        version = connection.exec_driver_sql("SELECT version FROM tobevpn.revision").scalar()
    if version != _INSTALLED_VERSION:
        raise RuntimeError(
            f"Schema 'tobevpn' has version {version}, expected {_INSTALLED_VERSION}: "
            "start the previous release once to finish its upgrade"
        )
    missing = connection.exec_driver_sql(_MISSING_SQL).scalars().all()
    if missing:
        raise RuntimeError(f"Schema 'tobevpn' is incomplete, missing: {', '.join(missing)}")


def downgrade() -> None:
    # the previous release works with this schema as is, and it holds customers' data
    pass
