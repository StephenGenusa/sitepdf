"""Which pages and versions a render prints, and the dates that choose them."""
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timezone

DATE_ONLY = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class When:
    iso: str    # UTC, in the same text form as the archive's times
    label: str  # for file names; never contains a colon


@dataclass(frozen=True)
class RenderMode:
    include_deleted: bool = False
    as_of: When | None = None
    since: When | None = None


def _from_datetime(moment: datetime) -> When:
    moment = moment.astimezone(timezone.utc).replace(microsecond=0)
    return When(moment.isoformat(timespec="seconds"),
                moment.strftime("%Y-%m-%dT%H%M%SZ"))


def parse_when(text: str, *, end_of_day: bool) -> When:
    """Read YYYY-MM-DD (a whole UTC day) or an ISO 8601 time (UTC if no zone)."""
    text = text.strip()
    if DATE_ONLY.fullmatch(text):
        day = date.fromisoformat(text)
        clock = time(23, 59, 59) if end_of_day else time(0, 0, 0)
        moment = datetime.combine(day, clock, tzinfo=timezone.utc)
        return When(moment.isoformat(timespec="seconds"), text)
    if "T" not in text:
        raise ValueError(f"not a date or time: {text!r}")
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return _from_datetime(moment)


def when_from_iso(iso: str) -> When:
    return _from_datetime(datetime.fromisoformat(iso))


def output_name(host: str, mode: RenderMode) -> str:
    if mode.as_of is not None:
        return f"{host}-asof-{mode.as_of.label}.pdf"
    if mode.since is not None:
        return f"{host}-since-{mode.since.label}.pdf"
    return f"{host}.pdf"
