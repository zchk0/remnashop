"""Index user search, recent rows, expiration windows and broadcast progress."""

from alembic import op

revision = "0067"
down_revision = "0066"
branch_labels = None
depends_on = None

_INDEXES = (
    ("ix_users_created_at_id", "users", ["created_at", "id"]),
    ("ix_transactions_created_at_id", "transactions", ["created_at", "id"]),
    ("ix_transactions_status_created_at", "transactions", ["status", "created_at"]),
    ("ix_subscriptions_status_expire_at", "subscriptions", ["status", "expire_at"]),
    ("ix_broadcast_messages_broadcast_id_status", "broadcast_messages", ["broadcast_id", "status"]),
)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    for column in ("name", "username"):
        op.create_index(
            f"ix_users_{column}_trgm",
            "users",
            [column],
            postgresql_using="gin",
            postgresql_ops={column: "gin_trgm_ops"},
        )
    for name, table, columns in _INDEXES:
        op.create_index(name, table, columns)


def downgrade() -> None:
    for name, table, _ in reversed(_INDEXES):
        op.drop_index(name, table_name=table)
    for column in ("username", "name"):
        op.drop_index(f"ix_users_{column}_trgm", table_name="users")
