from typing import Final, Sequence, Union

from alembic import op

revision: str = "9005"
down_revision: Union[str, None] = "9004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES: Final = ("promocode_activations", "yearly_reward_grants")


def upgrade() -> None:
    # Keep the restrictive foreign keys for live references. A settled reward can
    # retain the original id as history after its catalog entry has been removed.
    for table in _TABLES:
        settled = "AND status = 'APPLIED'" if table == "promocode_activations" else ""
        op.execute(f"""
            ALTER TABLE tobevpn.{table}
                ALTER COLUMN promocode_id DROP NOT NULL,
                ADD COLUMN deleted_promocode_id integer,
                ADD CONSTRAINT ck_{table}_promocode_reference CHECK (
                    (promocode_id IS NOT NULL AND deleted_promocode_id IS NULL) OR
                    (promocode_id IS NULL AND deleted_promocode_id IS NOT NULL {settled})
                )
        """)


def downgrade() -> None:
    # Restoring NOT NULL after a deletion would require losing history or
    # recreating deleted promocodes. Refuse that downgrade transactionally.
    for table in _TABLES:
        op.execute(f"""
            ALTER TABLE tobevpn.{table}
                ALTER COLUMN promocode_id SET NOT NULL,
                DROP CONSTRAINT ck_{table}_promocode_reference,
                DROP COLUMN deleted_promocode_id
        """)
