"""Resume date parsing and experience interval arithmetic."""

import re
from dataclasses import dataclass
from datetime import date

MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}
PRESENT = re.compile(r"^(present|current|now|today|ongoing|till date|to date)$", re.I)
_MONTH_NAMES = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE_TOKEN = (
    rf"(?:(?:{_MONTH_NAMES})\.?\s+\d{{4}}|\d{{1,2}}/\d{{4}}|\d{{4}}[-/.]\d{{1,2}}|"
    rf"(?:19|20)\d{{2}}|present|current|now|ongoing)"
)
DATE_RANGE = re.compile(
    rf"(?P<start>{DATE_TOKEN})\s*(?:-|–|—|to|until|till)\s*(?P<end>{DATE_TOKEN})", re.I
)


@dataclass(frozen=True)
class YearMonth:
    year: int
    month: int | None  # None = year precision

    @property
    def precision(self) -> str:
        return "month" if self.month else "year"

    def ordinal(self, end: bool = False) -> int:
        """Months since year 0; year-precision ends count as December, starts as January."""
        return self.year * 12 + ((self.month or (12 if end else 1)) - 1)


def parse_date(raw: str | None, today: date | None = None) -> tuple[YearMonth | None, bool]:
    """Returns (value, is_present). Unparseable -> (None, False)."""
    if not raw:
        return None, False
    s = raw.strip().strip(".").lower()
    if PRESENT.match(s):
        t = today or date.today()
        return YearMonth(t.year, t.month), True
    m = re.match(rf"^({_MONTH_NAMES})\.?,?\s+(\d{{4}})$", s)
    if m:
        return _valid(int(m.group(2)), MONTHS[m.group(1)]), False
    m = re.match(r"^(\d{1,2})[/.-](\d{4})$", s)
    if m:
        return _valid(int(m.group(2)), int(m.group(1))), False
    m = re.match(r"^(\d{4})[/.-](\d{1,2})(?:[/.-]\d{1,2})?$", s)
    if m:
        return _valid(int(m.group(1)), int(m.group(2))), False
    m = re.match(r"^((?:19|20)\d{2})$", s)
    if m:
        return _valid(int(m.group(1)), None), False
    return None, False


def _valid(year: int, month: int | None) -> YearMonth | None:
    if not 1950 <= year <= date.today().year + 1:
        return None
    if month is not None and not 1 <= month <= 12:
        return None
    return YearMonth(year, month)


def merged_months(intervals: list[tuple[int, int]]) -> int:
    """Total months covered by possibly-overlapping [start, end] month-ordinal intervals."""
    total, cur_start, cur_end = 0, None, None
    for start, end in sorted(i for i in intervals if i[1] >= i[0]):
        if cur_end is None or start > cur_end + 1:
            if cur_end is not None and cur_start is not None:
                total += cur_end - cur_start + 1
            cur_start, cur_end = start, end
        else:
            cur_end = max(cur_end, end)
    if cur_end is not None and cur_start is not None:
        total += cur_end - cur_start + 1
    return total
