from pathlib import Path
from typing import Final, Sequence, Union

from alembic import op

revision: str = "9002"
down_revision: Union[str, None] = "9001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_RESTORE_SQL: Final[Path] = Path(__file__).parents[1] / "sql" / "9002_restore_device_service.sql"

_DROP: Final[tuple[str, ...]] = (
    "DROP TRIGGER write_profile ON tobevpn.users",
    "DROP TRIGGER attach_referral ON tobevpn.referrals",
    "DROP VIEW tobevpn.subscriptions",
    "DROP FUNCTION tobevpn.write_profile()",
    "DROP FUNCTION tobevpn.write_subscription()",
    "DROP FUNCTION tobevpn.attach_referral()",
    "DROP VIEW tobevpn.plans, tobevpn.plan_durations, tobevpn.plan_prices, "
    "tobevpn.payment_gateways",
    "DROP TABLE tobevpn.event_outbox, tobevpn.event_log, tobevpn.revision",
    "ALTER TABLE tobevpn.settings DROP COLUMN default_currency, DROP COLUMN access, "
    "DROP COLUMN requirements, DROP COLUMN notifications, DROP COLUMN referral, "
    "DROP COLUMN menu, DROP COLUMN backup, DROP COLUMN blacklist, DROP COLUMN extra",
    "DROP TYPE tobevpn.plan_type, tobevpn.plan_availability, "
    "tobevpn.plan_traffic_limit_strategy, tobevpn.subscription_status, "
    "tobevpn.promocodeactivationstatus, tobevpn.promocoderemoteaction, "
    "tobevpn.promocodeactivationeventstatus",
)

# only what the yearly statistics read: a view keeps every column it names from being dropped
_SUBSCRIPTIONS: Final[str] = """
    CREATE VIEW tobevpn.subscriptions AS
    SELECT s.id, s.user_id,
           coalesce((SELECT e.snapshot FROM tobevpn.subscription_extra e
                      WHERE e.subscription_id = s.id
                        AND e.snapshot ->> 'id' = s.plan_snapshot ->> 'plan_id'), '{}'::jsonb)
               || tobevpn.legacy_snapshot(s.plan_snapshot) AS plan_snapshot,
           s.created_at
      FROM public.subscriptions s
"""


def upgrade() -> None:
    for statement in _DROP:
        op.execute(statement)
    op.execute(_SUBSCRIPTIONS)


def downgrade() -> None:
    # the settings, the queue and the log of the device service come back empty
    connection = op.get_bind()
    search_path = connection.exec_driver_sql("SHOW search_path").scalar_one()
    op.execute("SET LOCAL search_path = tobevpn, public")
    script = _RESTORE_SQL.read_text(encoding="utf-8")
    # the driver itself runs a script of several statements, a prepared statement can't
    connection.connection.dbapi_connection.run_async(lambda driver: driver.execute(script))  # type: ignore[union-attr]
    connection.exec_driver_sql("SELECT set_config('search_path', $1, true)", (search_path,))
