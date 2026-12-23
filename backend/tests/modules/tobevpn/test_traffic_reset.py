from datetime import datetime, timezone

import pytest
from remnapy.enums import TrafficLimitStrategy as Strategy

from app.modules.tobevpn.traffic_reset import next_device_reset


def at(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


# 2026-12-21 is a Monday
@pytest.mark.parametrize(
    ("strategy", "now", "expected"),
    [
        (Strategy.DAY, "2026-12-23 00:04", "2026-12-23 00:05"),
        (Strategy.DAY, "2026-12-23 00:05", "2026-12-24 00:05"),
        (Strategy.DAY, "2026-12-31 12:00", "2027-01-01 00:05"),
        (Strategy.WEEK, "2026-12-21 00:14", "2026-12-21 00:15"),
        (Strategy.WEEK, "2026-12-21 00:15", "2026-12-28 00:15"),
        (Strategy.WEEK, "2026-12-27 23:59", "2026-12-28 00:15"),
        (Strategy.MONTH, "2026-12-01 00:19", "2026-12-01 00:20"),
        (Strategy.MONTH, "2026-12-01 00:20", "2027-01-01 00:20"),
    ],
)
def test_calendar_resets(strategy, now, expected):
    assert next_device_reset(strategy, None, at(now)) == at(expected)


@pytest.mark.parametrize(
    ("created", "now", "expected"),
    [
        ("2026-01-31 15:00", "2026-02-01 10:00", "2026-02-28 00:10"),
        ("2026-01-31 15:00", "2026-02-28 00:10", "2026-03-31 00:10"),
        ("2026-01-15 15:00", "2026-12-15 00:09", "2026-12-15 00:10"),
        ("2026-01-15 15:00", "2026-12-15 00:10", "2027-01-15 00:10"),
        # not on the very day it was created
        ("2026-12-23 00:03", "2026-12-23 00:05", "2027-01-23 00:10"),
    ],
)
def test_rolling_reset(created, now, expected):
    assert next_device_reset(Strategy.MONTH_ROLLING, at(created), at(now)) == at(expected)


def test_no_reset_without_a_schedule():
    now = at("2026-12-23 10:00")
    assert next_device_reset(Strategy.NO_RESET, now, now) is None
    assert next_device_reset(Strategy.MONTH_ROLLING, None, now) is None


def test_a_reset_just_made_is_not_the_next_one():
    # the panel's clock is a little ahead
    found = next_device_reset(Strategy.DAY, None, at("2026-12-23 00:04"), at("2026-12-23 00:05"))
    assert found == at("2026-12-24 00:05")
