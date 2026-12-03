"""A month in a URL: 2026-12, the first day of that month in the view."""

from datetime import date


class MonthConverter:
    regex = r"\d{4}-\d{2}"

    def to_python(self, value: str) -> date:
        # A month that does not exist (2026-13) raises ValueError, which Django answers with 404.
        year, month = value.split("-")
        return date(int(year), int(month), 1)

    def to_url(self, value: date) -> str:
        return f"{value:%Y-%m}"
