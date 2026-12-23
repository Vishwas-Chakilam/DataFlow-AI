"""When schedules fire, including across clock changes."""

from datetime import UTC, datetime
from itertools import islice

import pytest
from pydantic import ValidationError

from luna_domain.schedule import Schedule, parse_cron


def times(schedule: Schedule, start: datetime, count: int) -> list[str]:
    return [t.strftime("%m-%d %H:%M") for t in islice(schedule.after(start), count)]


def test_each_kind_of_schedule():
    start = datetime(2027, 1, 1, 12, 30, tzinfo=UTC)  # a Friday
    assert times(Schedule(every="hour", minute=15), start, 2) == ["01-01 13:15", "01-01 14:15"]
    assert times(Schedule(every="day", hour=12, minute=30), start, 2) == ["01-02 12:30", "01-03 12:30"]
    assert times(Schedule(every="week", weekday=0, hour=6), start, 2) == ["01-03 06:00", "01-10 06:00"]
    assert times(Schedule(every="cron", cron="0 9 1 */3 *"), start, 2) == ["04-01 09:00", "07-01 09:00"]


def test_a_local_time_follows_the_clocks():
    paris = Schedule(every="day", hour=8, time_zone="Europe/Paris")
    assert times(paris, datetime(2027, 3, 27, tzinfo=UTC), 2) == ["03-27 07:00", "03-28 06:00"]
    assert times(paris, datetime(2027, 10, 30, tzinfo=UTC), 2) == ["10-30 06:00", "10-31 07:00"]


def test_a_time_that_is_skipped_or_repeated():
    night = Schedule(every="day", hour=2, minute=30, time_zone="Europe/Paris")
    assert times(night, datetime(2027, 3, 27, 12, tzinfo=UTC), 1) == ["03-29 00:30"]  # 02:30 did not exist on the 28th
    assert times(night, datetime(2027, 10, 30, 12, tzinfo=UTC), 3) == ["10-31 00:30", "10-31 01:30", "11-01 01:30"]
    half = Schedule(every="hour", minute=0, time_zone="Australia/Lord_Howe")  # its clocks move by half an hour
    assert times(half, datetime(2027, 4, 3, 13, tzinfo=UTC), 3) == ["04-03 14:00", "04-03 15:30", "04-03 16:30"]


@pytest.mark.parametrize("cron", [
    "", "* * * *", "*/5 * * * *", "0,1,2,3,4 * * * *", "60 * * * *", "0 24 * * *", "0 0 0 * *", "0 0 1 * 1", "0 0 31 2 *", "0 0 * * 7", "@daily", "0 0 5-1 * *", "*/0 * * * *", "0 0 L * *",
])
def test_bad_cron_text_is_refused(cron):
    with pytest.raises(ValidationError):
        Schedule(every="cron", cron=cron)


@pytest.mark.parametrize("body", [{"every": "day", "time_zone": "Mars/Base"}, {"every": "day", "time_zone": "../etc/passwd"}, {"every": "day", "cron": "0 0 * * *"}, {"every": "cron"}])
def test_other_bad_schedules(body):
    with pytest.raises(ValidationError):
        Schedule(**body)


def test_cron_parts():
    assert parse_cron("5/20 8-17/3 * 1,12 *")[0] == {5, 25, 45}
    assert parse_cron("0 8-17/3 * 1,12 *")[1:4:2] == [{8, 11, 14, 17}, {1, 12}]
