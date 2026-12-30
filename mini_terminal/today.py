"""One page to start the day: the weather, what is left of today's calendar, and the newest important emails."""
import threading
from collections import Counter
from datetime import datetime

from rich.cells import cell_len, set_cell_size

from . import cal, config, mail, weather
from .text import one_line

NEWEST = 4  # emails named
CONNECT = f"Type quit, then open Mini Terminal Setup, or run: {config.command('setup')}"
IMPORTING = threading.Lock()  # the parts load together, and threads that load modules together can trip over each other


def _import_slow_ones() -> None:
    with IMPORTING:
        import httpx  # noqa: F401
        import keyring  # noqa: F401


def cut(value: object, width: int) -> str:
    """On one line, and no longer than this, so one title can't push everything else off the page."""
    text = one_line(value)
    return text if cell_len(text) <= width else one_line(set_cell_size(text, width - 1)) + "…"


def weather_now(cfg: dict) -> str:
    if not cfg["city"]:
        return "No city yet. Type: city Seattle"
    _import_slow_ones()
    city, now, later = weather.forecast(cfg["city"]).split("\n")[:3]
    return f"{cut(city.partition(',')[0], 40)}: {one_line(now).replace('Now', 'now', 1)}\n{one_line(later)}"


def rest_of_day(cfg: dict, now: datetime | None = None) -> str:
    """Today's events that aren't over yet."""
    if not cfg["calendars"]:
        return f"No calendars yet. {CONNECT}"
    _import_slow_ones()
    now = (now or datetime.now()).astimezone()
    loaded, errors = cal._load(cfg["calendars"], now.date(), 1)
    rows = set()
    for label, spans in loaded:
        # An event without an end counts until it starts.
        left = [s for s in spans if not isinstance(s.start, datetime) or s.end > now or s.start >= now]
        rows.update(cal._rows(left, label, now.date(), 1))
    lines = [one_line(e) for e in errors]
    for _, _, when, title, place, label in sorted(rows):
        lines.append(f"{when}  {cut(title, 48)}{f' @ {cut(place, 24)}' if place else ''}  [{label}]")
    if loaded and not rows:  # if nothing could be read, the day may be full
        lines.append("Nothing more in what could be read" if errors else "Nothing more today")
    return "\n".join(lines)


def emails(cfg: dict) -> str:
    """How many there are and who the newest are from. Listing them doesn't mark any as read."""
    accounts = cfg["accounts"]
    if not accounts:
        return f"No accounts yet. {CONNECT}"
    _import_slow_ones()
    mails, errors = mail.inbox(accounts)
    lines = [f"! {one_line(e)}" for e in errors]
    if len(errors) < len(accounts):  # otherwise nothing is known about any of them
        listed = Counter(m.account["email"] for m in mails)
        matched = {m.account["email"]: m.matched for m in mails}  # can be more than are listed
        count = sum(max(n, matched[address]) for address, n in listed.items())
        where = " in what could be read" if errors else ""
        lines.append(f"{count or 'No'} important or starred email{'s' * (count != 1)}{where}")
        lines += [f"{cut(m.sender, 24)}: {cut(m.subject, 42)}" for m in mails[:NEWEST]]
    return "\n".join(lines)


PARTS = {"Weather": weather_now, "Calendar": rest_of_day, "Gmail": emails}  # in the order shown


def load(part: str, cfg: dict) -> str:
    try:
        return PARTS[part](cfg)
    except Exception as e:
        return f"! Couldn't load this: {one_line(e)}"


def page(ready: dict[str, str]) -> str:
    """Every part in its place. Only the names of the parts start at the left edge, so no text can pass for one."""
    return "\n\n".join(f"{part}\n  " + ready.get(part, "Loading...").replace("\n", "\n  ") for part in PARTS)
