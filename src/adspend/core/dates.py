from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

# The agency's calendar: what today means for the demo, the daily run, the reports and billing.
AGENCY_TIMEZONE = "Europe/Kyiv"


@dataclass(frozen=True, slots=True)
class DateWindow:
    """Consecutive days, both ends included."""

    start: date
    end: date

    def __post_init__(self) -> None:
        if self.start > self.end:
            raise ValueError(f"window starts after it ends: {self.start} > {self.end}")

    def __str__(self) -> str:
        return f"{self.start}..{self.end}"

    def __contains__(self, day: object) -> bool:
        return isinstance(day, date) and self.start <= day <= self.end

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def each_day(self) -> Iterator[date]:
        for offset in range(self.days):
            yield self.start + timedelta(days=offset)

    def split(self, max_days: int) -> list["DateWindow"]:
        """Consecutive windows of at most max_days that cover this one exactly."""
        if max_days < 1:
            raise ValueError(f"max_days must be positive, got {max_days}")
        parts = []
        start = self.start
        while start <= self.end:
            end = min(self.end, start + timedelta(days=max_days - 1))
            parts.append(DateWindow(start, end))
            start = end + timedelta(days=1)
        return parts

    def halves(self) -> tuple["DateWindow", "DateWindow"]:
        if self.days < 2:
            raise ValueError(f"a one-day window cannot be halved: {self}")
        middle = self.start + timedelta(days=self.days // 2 - 1)
        return DateWindow(self.start, middle), DateWindow(middle + timedelta(days=1), self.end)


def trailing_window(through: date, days: int) -> DateWindow:
    """The given number of days ending on `through`."""
    if days < 1:
        raise ValueError(f"days must be positive, got {days}")
    return DateWindow(through - timedelta(days=days - 1), through)


def local_today(now: datetime, timezone: str) -> date:
    """The calendar day at `now` in the given time zone; platforms report in account-local days."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return now.astimezone(ZoneInfo(timezone)).date()


def expected_through(now: datetime, due: time, timezone: str) -> date:
    """The newest day whose data should be in by `now`.

    A daily run lands the days up to yesterday, and its data is due at `due` in the time zone:
    from then on yesterday is expected, before then the day before it.
    """
    if due.tzinfo is not None:
        raise ValueError("due is a time of day in the given time zone, without a zone of its own")
    yesterday = local_today(now, timezone) - timedelta(days=1)
    if now.astimezone(ZoneInfo(timezone)).time() >= due:
        return yesterday
    return yesterday - timedelta(days=1)
