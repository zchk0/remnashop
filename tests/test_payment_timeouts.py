from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, text

from src.core.enums import PaymentGatewayType
from src.infrastructure.database.dao.transaction import TransactionDaoImpl
from src.infrastructure.database.models import Transaction


@pytest.mark.parametrize(
    "timeouts,excluded_gateway,canceled_ids",
    [
        (None, None, {2, 3, 4, 6, 7}),
        ({PaymentGatewayType.FLIPPAY: 30}, None, {2, 3, 4, 6, 7}),
        ({PaymentGatewayType.FLIPPAY: 60}, None, {4, 6, 7}),
        ({PaymentGatewayType.FLIPPAY: 5}, None, {1, 2, 3, 4, 6, 7}),
        ({PaymentGatewayType.FLIPPAY: 60}, PaymentGatewayType.PLATEGA, {4, 7}),
    ],
)
async def test_cleanup_executes_gateway_specific_deadlines_without_touching_terminal_statuses(
    monkeypatch, timeouts, excluded_gateway, canceled_ids
):
    now = datetime(2026, 11, 2, 12, tzinfo=UTC)
    monkeypatch.setattr("src.infrastructure.database.dao.transaction.datetime_now", lambda: now)
    rows = [
        (1, "FLIPPAY", "PENDING", 29),
        (2, "FLIPPAY", "PENDING", 31),
        (3, "FLIPPAY", "PENDING", 60),
        (4, "FLIPPAY", "PENDING", 61),
        (5, "PLATEGA", "PENDING", 29),
        (6, "PLATEGA", "PENDING", 31),
        (7, "YOOKASSA", "PENDING", 31),
        (8, "FLIPPAY", "COMPLETED", 61),
        (9, "FLIPPAY", "FAILED", 61),
        (10, "FLIPPAY", "REFUNDED", 61),
    ]
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        # SQLite timestamps are already UTC; supply PostgreSQL's onupdate helper.
        connection.connection.driver_connection.create_function(
            "timezone", 2, lambda zone, timestamp: timestamp
        )
        connection.exec_driver_sql(
            "CREATE TABLE transactions (id INTEGER PRIMARY KEY, gateway_type TEXT, "
            "status TEXT, created_at DATETIME, updated_at DATETIME)"
        )
        for row_id, kind, status, age in rows:
            connection.execute(
                text(
                    "INSERT INTO transactions (id, gateway_type, status, created_at) "
                    "VALUES (:id, :kind, :status, :created_at)"
                ),
                {
                    "id": row_id,
                    "kind": kind,
                    "status": status,
                    "created_at": (now - timedelta(minutes=age))
                    .replace(tzinfo=None)
                    .isoformat(sep=" ", timespec="microseconds"),
                },
            )
        dao = TransactionDaoImpl.__new__(TransactionDaoImpl)
        # Execute the actual DAO UPDATE, using SQLite for the portable SQL predicates.
        dao.session = SimpleNamespace(
            execute=AsyncMock(side_effect=connection.execute),
            scalars=AsyncMock(
                side_effect=lambda stmt: connection.execute(
                    stmt.with_only_columns(Transaction.id)
                ).scalars()
            ),
        )
        dao._convert_to_dto_list = lambda ids: ids
        assert await dao.list_expired_pending(PaymentGatewayType.PLATEGA) == [6]
        assert await dao.cancel_old(
            gateway_timeouts=timeouts, excluded_gateway=excluded_gateway
        ) == len(canceled_ids)
        actual = dict(connection.execute(text("SELECT id, status FROM transactions")).all())
        for row_id, _, status, _ in rows:
            assert actual[row_id] == ("CANCELED" if row_id in canceled_ids else status)
    engine.dispose()
