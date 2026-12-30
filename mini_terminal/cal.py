"""Read-only calendars from each Google Calendar's private iCal link."""
import re
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from typing import NamedTuple

from . import config
from .text import one_line, shown

FOLD = re.compile(r"(?:(?<!\n)\r\n|(?<![\r\n])\n)(?:\r?\n)*[ \t]")  # same rule as the calendar library
END = re.compile(r"^END:(VEVENT|VCALENDAR)\r?$", re.M | re.I)
ALARM = re.compile(r"^BEGIN:VALARM\r?$.*?^END:VALARM\r?\n", re.M | re.S | re.I)

DURATION = re.compile(r"^DURATION(?:;[^:\r\n]*)?:\+?P(?:(\d+)W)?(?:(\d+)D)?(?:T.*)?\r?$", re.M | re.I)
LENGTH = "X-MINI-TERMINAL-LENGTH"  # our own note on an event, never the file's
TIMES = "X-MINI-TERMINAL-TIMES"  # the same
MOST_REPEATS = 250_000  # the library works through every repeat so far, which takes about a second for this many
READING = threading.Lock()  # the calendar library keeps one set of time zones for everything it reads


class Span(NamedTuple):
    """One occurrence of an event: local times, or for an all-day event the first day and the day after the last."""
    start: date
    end: date
    title: str
    place: str
    busy: bool  # False if the event is marked as leaving the time free


class Unreadable(ValueError, RuntimeError):
    """A calendar that can't be shown. Says why in our own words, because the library's quote the calendar."""


def fetch(url: str) -> bytes:
    import httpx  # slow to load, so only when needed
    try:
        r = httpx.get(url, timeout=20, follow_redirects=True)
    except Exception as e:  # some of httpx's own messages quote the link
        raise RuntimeError(f"couldn't reach the calendar ({type(e).__name__})") from None
    if r.status_code != 200 or b"BEGIN:VCALENDAR" not in r.content[:2000]:
        # Never echo the URL: anyone holding it can read the calendar.
        raise RuntimeError(f"the private link didn't return a calendar (status {r.status_code})")
    return r.content

# Lines that decide when an event happens or which others it belongs with, and any line with a space
# in its name, which the library ignores. Such a line that isn't exactly EXPECTED counts as unclear.
DECIDING = re.compile(r"^(?:(?:BEGIN|END|RRULE|RDATE|EXDATE|EXRULE|RECURRENCE-ID|DURATION|DTSTART|DTEND|UID|SEQUENCE)"
                      r"\b|[\w-]*[ \t]).*", re.M | re.I)
WHEN = (r"(;VALUE=DATE:|(?:;VALUE=DATE-TIME)?(?:;TZID=[\w/+-]+)?:(?=\d{8}T))"
        r"(\d{8})(?:(?<=DATE:\d{8})|T((?:[01]\d|2[0-3])[0-5]\d[0-5]\d)(Z?))")
WEEKDAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
WEEKDAY = f"(?:{'|'.join(WEEKDAYS)})"
RULE = (r"RRULE:FREQ=(?:(DAILY|WEEKLY)|MONTHLY|YEARLY)((?:;(?:INTERVAL=[1-9]\d?|WKST=" + WEEKDAY +
        rf"|BYDAY={WEEKDAY}(?:,{WEEKDAY})*|BYMONTH=(?:[1-9]|1[0-2])|BYMONTHDAY=(?:[1-9]|[12]\d|3[01])"
        r"|UNTIL=\d{8}(?:T(?:[01]\d|2[0-3])[0-5]\d[0-5]\dZ)?))*)")
EXPECTED = re.compile(
    r"(?:BEGIN:VEVENT|END:VEVENT|SEQUENCE:\d{1,9}|UID:([^\\%\r]+)"
    rf"|(DTSTART|DTEND|EXDATE|RECURRENCE-ID){WHEN}|{RULE})\r?", re.A)
# Lines that say nothing this app shows. The library reads a line letter by letter, so they cost the most.
UNUSED = re.compile(r"^(?:DESCRIPTION|DTSTAMP|CREATED|LAST-MODIFIED|ATTENDEE|ORGANIZER)[;:].*\n", re.M)


NEAR = timedelta(days=3)


def _unfold(text: str) -> str:
    """Join lines that were folded. The same as using FOLD, but faster for a file without oddities."""
    if "\n\n" in text or "\n\r\n" in text or text.count("\r") != text.count("\r\n"):
        return FOLD.sub("", text)
    for fold in ("\r\n ", "\r\n\t", "\n ", "\n\t"):
        text = text.replace(fold, "")
    return text


def _split(ics: bytes) -> tuple[str, list[str]]:
    """The calendar without its events, and the text of each event without its alarms."""
    text = _unfold(ics.decode("utf-8-sig", "replace"))
    rest, *pieces = re.split(r"^(?=BEGIN:VEVENT\r?$)", text, flags=re.M | re.I)
    blocks = []
    for piece in pieces:
        end = END.search(piece)
        # An event with no end of its own stops where the calendar does.
        cut = len(piece) if not end else end.end() if end[1].upper() == "VEVENT" else end.start()
        blocks.append(ALARM.sub("", piece[:cut]) if "VALARM" in piece.upper() else piece[:cut])
        rest += piece[cut:]
    return rest, blocks


class Plain(NamedTuple):
    """When an event happens. Only for an event where every line that decides it is of a known kind."""
    uid: str
    start: date
    last: date | None  # the last day it can touch, or None if it repeats without an end
    days: int  # from the first day of one occurrence to its last
    step: int  # it repeats the same way after this many days, or 0 if that isn't known
    rule: dict | None = None  # the days it can repeat on, if it repeats by the clock of its own zone
    kind: str = ""  # what its times say about their zone, or that it lasts all day
    clock: tuple[str, str] = ("", "")  # when it starts and ends


def _plain(block: str) -> Plain | None:
    """Work out when an event happens from its text, or None if anything about it is unclear."""
    uid, dates, rule, ended = "", {}, None, False
    for line in DECIDING.findall(block):
        known = EXPECTED.fullmatch(line)
        if not known:
            return None
        name, edge, kind, digits, clock, utc, often, parts = known.groups()
        if edge:
            if edge in dates and edge != "EXDATE":
                return None
            if not _known(kind):
                return None  # it counts as unreadable, however long ago it was
            try:
                dates[edge] = kind, utc, _day(digits), clock
            except ValueError:
                return None
        elif name:
            if uid:
                return None
            uid = name.strip()
        elif parts is not None:
            if rule:
                return None
            rule = often, parts
        elif line[0] == "E":
            ended = True
    if not ended or "DTSTART" not in dates or len({kind == ";VALUE=DATE:" for kind, *_ in dates.values()}) > 1:
        return None
    begin = dates["DTSTART"]
    finish = dates.get("DTEND", begin)
    days = (finish[2] - begin[2]).days
    if not rule:
        if "EXDATE" in dates:
            return None
        # The library swaps a start and end in the wrong order.
        return Plain(uid, min(begin[2], finish[2]), max(begin[2], finish[2]), abs(days), 0)
    often, parts = rule
    limits = dict(part.split("=") for part in parts.split(";")[1:])
    if "RECURRENCE-ID" in dates or days < 0 or len(limits) != parts.count(";"):
        return None
    last = None
    if "UNTIL" in limits:
        try:  # given in UTC, up to a day off the event's own time
            last = max(begin[2], _day(limits["UNTIL"][:8])) + timedelta(days=days + 1)
        except ValueError:
            return None
    if finish[:2] != begin[:2] or not _on_the_clock(*begin[:2]):
        return Plain(uid, begin[2], last, days, 0)
    step = 7 * int(limits.get("INTERVAL", 1)) if often else 0
    return Plain(uid, begin[2], last, days, step, limits | {"FREQ": often}, begin[0], (begin[3], finish[3]))


@lru_cache
def _zone(kind: str):
    """The zone of a time, if the library or the file being read describes it. _read forgets these answers."""
    from icalendar.timezone import tzp
    return tzp.timezone(kind.partition("TZID=")[2].removesuffix(":"))


def _known(kind: str) -> bool:
    return "TZID=" not in kind or _zone(kind) is not None


@lru_cache
def _on_the_clock(kind: str, utc: str) -> bool:
    """Whether a repeating event surely keeps its clock time.

    The library first moves an event in UTC, or in a zone it counts as UTC such as Atlantic/Reykjavik,
    into the calendar's own zone. The clock time it then keeps depends on the date it starts.
    """
    if utc or "TZID=" not in kind:
        return not utc
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        zone = ZoneInfo(kind.partition("TZID=")[2].removesuffix(":"))
    except (ValueError, OSError, ZoneInfoNotFoundError):  # one the file describes itself
        return False
    return any(datetime(2026, month, 1, tzinfo=zone).utcoffset() for month in (1, 7))


def _day(digits: str) -> date:
    day = date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
    if not 1900 < day.year < 2200:
        raise ValueError("the library may not handle such a year")
    return day


def _distant(block: str, first: date, last: date) -> bool:
    """Whether an event certainly can't show. All of it is before first or after last, or it repeats only on other
    days than the ones asked for, which are NEAR days further in."""
    event = _plain(block)
    return event is not None and (event.start > last or event.last is not None and event.last < first
                                  or event.rule is not None and _between_repeats(event, first + NEAR, last - NEAR))


def _repeats_on(event: Plain, day: date) -> bool:
    """Whether a repeat can start on this day. Says yes to some days the rule doesn't allow, never no to one it does."""
    if day <= event.start:
        return day == event.start  # the library shows it even if the rule doesn't allow it
    rule = event.rule
    if "BYDAY" in rule or "BYMONTHDAY" in rule:
        return WEEKDAYS[day.weekday()] in rule.get("BYDAY", WEEKDAYS) and int(rule.get("BYMONTHDAY", day.day)) == day.day
    if not event.step:  # monthly or yearly
        return day.day == event.start.day
    return (day - event.start).days % (event.step // (7 if rule["FREQ"] == "DAILY" else 1)) == 0


def _between_repeats(event: Plain, first: date, last: date) -> bool:
    """Whether a repeating event certainly doesn't touch these days."""
    if event.days > 7:
        return False
    days = [day for n in range(-event.days - 2, (last - first).days + 3)
            if _repeats_on(event, day := first + timedelta(days=n))]
    if not event.clock[0]:
        return not any(day <= last and day + timedelta(days=max(event.days, 1)) > first for day in days)
    # Hours to spare for a clock change. A time without a zone may be in the calendar's own, up to 26 hours away.
    zone, spare = (_zone(event.kind), 3 * 3600) if "TZID=" in event.kind else (None, 29 * 3600)
    begin, finish = _at(first).timestamp() - spare, _at(last, 24).timestamp() + spare
    for day in days:
        times = [datetime.combine(d, time.fromisoformat(clock), zone).timestamp()
                 for d, clock in zip((day, day + timedelta(days=event.days)), event.clock)]
        if min(times) < finish and max(times) > begin:  # the library swaps an end before the start
            return False
    return True


def _shorter(block: str, first: date, unclear_uids: set[str]) -> str:
    """The same event with less for the library to work through, unless anything about it is unclear."""
    event = _plain(block)
    if event is None:
        return block
    return UNUSED.sub("", block if event.uid in unclear_uids else _nearer(block, event, first))


def _nearer(block: str, event: Plain, first: date) -> str:
    """Start a repeating event later, at one of its repeats before the first day that matters.

    The library works through every repeat since the start. Moving the start by whole steps, on the
    clock, leaves the later repeats as they are. The month to spare keeps the moved start itself out
    of sight, because the library shows it even if the rule wouldn't.
    """
    spare = (first - event.start).days - event.days - 31
    if not event.step or spare < event.step:
        return block
    move = timedelta(days=spare - spare % event.step)

    def later(line: re.Match) -> str:
        return f"{line[1]}{_day(line[2]) + move:%Y%m%d}"
    return re.sub(r"^(DT(?:START|END)[;:][^\r\n]*?)(\d{8})(?=T|\r?$)", later, block, flags=re.M)


def _relevant(rest: str, blocks: list[str], today: date, days: int = 2) -> list[str]:
    """Drop events that can't show in this many days from today, because reading each one properly is slow,
    and shorten the rest.

    Two time zones' clocks are always less than two days apart, so three days' margin means the
    zones needn't be worked out for most. Several versions of one event can share a UID, where the newest
    counts, so an event is only dropped if every other with its UID is too.
    """
    if "VEVENT" in rest.upper():
        return blocks
    first, last = today - NEAR, today + timedelta(days=days - 1) + NEAR
    distant = [_distant(b, first, last) for b in blocks]
    kept_uids, unclear_uids = set(), set()
    for block, far in zip(blocks, distant):
        if not far:
            unclear = _plain(block) is None
            for line in DECIDING.findall(block):
                if line[:3].upper() == "UID":
                    known = EXPECTED.fullmatch(line)
                    if not known:
                        return blocks
                    kept_uids.add(known[1].strip())
                    if unclear:
                        unclear_uids.add(known[1].strip())
    kept = [b for b, far in zip(blocks, distant) if not (
        far and kept_uids.isdisjoint(u.strip() for u in re.findall(r"^UID:(.*)", b, re.M)))]
    return [_shorter(b, first, unclear_uids) for b in kept]


def _listed(event, name: str) -> list:
    """Every line of this name in an event."""
    found = event.get(name, [])
    return found if isinstance(found, list) else [found]


def _repeats(rule, days: int) -> float:
    """At most how often an event with this rule has happened after this many days."""
    often, every = str(rule["FREQ"][0]).upper(), min(int(n) for n in rule.get("INTERVAL", [1]))
    if often == "SECONDLY" or every < 1:  # with an interval of 0 the library never gets any further
        return float("inf")
    count = max(days, 1) * {"HOURLY": 24, "MINUTELY": 24 * 60}.get(often, 1) / every
    for part in ("BYHOUR", "BYMINUTE", "BYSECOND"):
        count *= len(rule.get(part, [1]))
    return count


def _misread(event, today: date) -> bool:
    """Whether the library would show an event at the wrong times without saying so, or hardly ever finish."""
    if "EXRULE" in event:  # ignored, so cancelled repeats would show
        return True
    for name in ("DTSTART", "DTEND", "RECURRENCE-ID", "RDATE", "EXDATE"):
        for line in _listed(event, name):
            times = [t.dt[0] if isinstance(t.dt, tuple) else t.dt for t in getattr(line, "dts", [])]
            if any("TZID" in line.params and isinstance(t, datetime) and t.tzinfo is None for t in times):
                return True  # nobody describes that zone, so it would show as local time
    # One without FREQ would show on its first day only.
    rules = _listed(event, "RRULE")
    if not all("FREQ" in rule for rule in rules):
        return True
    start = getattr(event.get("DTSTART"), "dt", today)
    days = (today - date(start.year, start.month, start.day)).days if isinstance(start, date) else 0
    return any(_repeats(rule, days) > MOST_REPEATS for rule in rules)


def _note_length(event, block: str = "") -> None:
    """Keep an event's DURATION as (days, time), because the calendar library adds it all to the clock.

    RFC 5545 (3.3.6) adds weeks and days to the clock first, then hours, minutes and seconds as real
    time. The library also reads PT24H as one day, so the days come from the event's own text.
    """
    event.pop(LENGTH, None)
    try:
        total = event["DURATION"].dt
    except Exception:  # none, or a broken one, which is counted as skipped when the event is worked out
        return
    if "DTEND" not in event and isinstance(total, timedelta) and total > timedelta():
        written = DURATION.findall(block)
        days = timedelta(int(written[0][0] or 0) * 7 + int(written[0][1] or 0) if len(written) == 1 else total.days)
        event[LENGTH] = days, total - days


def _note_times(event) -> None:
    """Keep the start and end of an event given in UTC, because the calendar library moves them to the
    calendar's own zone and forgets which of the two it was in the hour that comes twice."""
    event.pop(TIMES, None)
    if "RRULE" in event or "RDATE" in event:
        return
    try:
        if "DTEND" not in event and "DURATION" in event and event["DURATION"].dt < timedelta():
            return  # such a length has no note
        start = event["DTSTART"].dt
        days, rest = event.get(LENGTH, (timedelta(), timedelta()))
        end = event["DTEND"].dt if "DTEND" in event else start + rest
    except Exception:  # a broken one, which is counted as skipped when the event is worked out
        return
    if not days and all(isinstance(t, datetime) and str(t.tzinfo) == "UTC" for t in (start, end)):
        event[TIMES] = min(start, end), max(start, end)  # the library swaps a wrong-way-round end too


def _end(event):
    """When one occurrence ends, or its start if it has no end."""
    start = event["DTSTART"].dt
    end = event["DTEND"].dt if "DTEND" in event else start
    days, rest = event.get(LENGTH, (None, None))
    # A repeat can be given a length of its own; then the note isn't about it.
    if rest and isinstance(start, datetime) and end - start == days + rest:
        end = (start + days if days else start).astimezone(timezone.utc) + rest
    return end


def read_spans(ics: bytes, today: date, days: int = 2) -> tuple[list[Span], int]:
    """Every occurrence on this many days from today, and how many broken events had to be left out."""
    import icalendar  # slow to load, so only when needed
    with READING:  # a screen the user has left may still be reading its calendars
        icalendar.use_zoneinfo()  # forget the zones other files described, which may share a name with this file's
        try:
            return _read(ics, today, days)
        except Unreadable:
            raise
        except Exception:
            raise Unreadable("the calendar's file is damaged or incomplete") from None


def _read(ics: bytes, today: date, days: int) -> tuple[list[Span], int]:
    import icalendar
    rest, blocks = _split(ics)
    calendar = icalendar.Calendar.from_ical(rest)  # also learns the file's own time zones
    _zone.cache_clear()
    if calendar.get("CALSCALE", "GREGORIAN") != "GREGORIAN":
        raise Unreadable("only standard (Gregorian) calendars are supported")
    found, found_events, skipped, series = [], [], 0, defaultdict(list)
    for block in _relevant(rest, blocks, today, days):
        try:
            parsed = icalendar.Calendar.from_ical(f"BEGIN:VCALENDAR\r\n{block}\r\nEND:VCALENDAR").walk("VEVENT")
        except Exception:
            skipped += 1
            continue
        found_events += [(e, block) for e in parsed]
    found_events += [(e, "") for e in calendar.walk("VEVENT")]  # any that weren't laid out as expected
    for e, block in found_events:
        try:
            misread = _misread(e, today)
        except Exception:  # the library fails when it's asked for a value it couldn't read
            misread = True
        if misread:
            skipped += 1
            continue
        _note_length(e, block)
        _note_times(e)
        series[str(e.get("UID", id(e)))].append(e)  # a repeating event and its changes share a UID

    def attempt(parts: list) -> list[Span] | None:
        part = calendar.copy()  # its header only: the calendar's own time zone affects its events
        for e in parts:
            part.add_component(e)
        try:
            return _spans(part, today, days)
        except Exception:
            return None

    # Working them out together is faster. If that fails, halve them until the broken ones are found.
    waiting = [list(series.values())]
    while waiting:
        group = waiting.pop()
        parts = [e for one in group for e in one]
        spans = attempt(parts)
        if spans is None and len(group) > 1:
            half = len(group) // 2
            waiting += [group[:half], group[half:]]
            continue
        if spans is None:
            working = [e for e in parts if attempt([e]) is not None] if len(parts) > 1 else []
            spans = attempt(working)
            skipped += len(parts) - (len(working) if spans is not None else 0)
        found += spans or []
    return found, skipped


def _same_clock(noted, times) -> bool:
    """Whether these times, in either order, are what a clock in their zone showed at the noted ones."""
    if not all(isinstance(t, datetime) for t in times):  # a later repeat of an all-day event
        return False
    clocks = [t.astimezone(times[0].tzinfo).replace(tzinfo=None, fold=0) for t in noted]
    return sorted(clocks) == sorted(t.replace(tzinfo=None, fold=0) for t in times)


def _in_its_own_zone(calendar):
    """The calendar with its times moved to its own zone, as the calendar library does by itself. But that loses
    the note that a change is for all later repeats too, so put it back."""
    from x_wr_timezone import to_standard  # the calendar library's own
    moved = to_standard(calendar)
    for was, now in zip(calendar.walk("VEVENT"), moved.walk("VEVENT")):
        if was is not now and "RANGE" in getattr(was.get("RECURRENCE-ID"), "params", ()):
            now["RECURRENCE-ID"].params["RANGE"] = was["RECURRENCE-ID"].params["RANGE"]
    if moved is not calendar:
        moved.pop("X-WR-TIMEZONE")  # done, so the library must not do it again
    return moved


def _spans(calendar, today: date, days: int = 2) -> list[Span]:
    """Work out repeats and changes."""
    import recurring_ical_events
    # The library picks days in each event's own time zone, so ask for two days extra on
    # each side (zones are up to 26 hours apart) and pick the local days below.
    nearby = recurring_ical_events.of(_in_its_own_zone(calendar)).between(today - timedelta(days=2), today + timedelta(days=days + 2))
    found, begin, finish = [], _at(today), _at(today, 24 * days)
    for e in nearby:
        if str(e.get("STATUS", "")).upper() == "CANCELLED":
            continue
        start, end = e["DTSTART"].dt, _end(e)
        if TIMES in e and _same_clock(e[TIMES], (start, e["DTEND"].dt)):
            start, end = e[TIMES]  # but not for the later repeats that a change moves along with its own
        if isinstance(start, datetime):
            start, end = start.astimezone(), end.astimezone()
            if start >= finish or start < begin and end <= begin:
                continue
        elif not start < finish.date() or start < today and end <= today:
            continue
        found.append(Span(start, end, one_line(e.get("SUMMARY")) or "(no title)", one_line(e.get("LOCATION")),
                          str(e.get("TRANSP", "")).strip().upper() != "TRANSPARENT"))
    return found


def _at(day: date, hour: int = 0) -> datetime:
    """An hour of a local day, where 24 is the next midnight."""
    return datetime.combine(day + timedelta(days=hour // 24), time(hour % 24)).astimezone()


def _all_day_on(span: Span, day: date) -> bool:
    return not isinstance(span.start, datetime) and (span.start == day or span.start < day < span.end)


def _rows(spans: list[Span], label: str, today: date, days: int = 2) -> list[tuple]:
    """A row for each day an event falls on."""
    found = []
    for day in (today + timedelta(days=n) for n in range(days)):
        midnight, next_midnight = _at(day), _at(day, 24)
        for span in spans:
            start, end = span.start, span.end
            if not isinstance(start, datetime):
                if not _all_day_on(span, day):
                    continue
                order, when = -1, "All day"
            else:
                if start >= next_midnight or (start < midnight and end <= midnight):
                    continue
                order, when = (start - midnight) // timedelta(minutes=1), f"{start:%I:%M %p} - {end:%I:%M %p}"
                if start < midnight:
                    order, when = (-1, "All day") if end >= next_midnight else (0, f"Until {end:%I:%M %p}")
                elif end - start >= timedelta(days=1):
                    when = f"From {start:%I:%M %p}"
            found.append((day, order, when, span.title, span.place, label))
    return found


def _load(calendars: list[dict], today: date, days: int) -> tuple[list[tuple[str, list[Span]]], list[str]]:
    """The (name, occurrences) of each calendar that could be read, and what went wrong."""
    import httpx  # noqa: F401  here, because threads that load modules together can trip over each other
    links, results = [], {}  # a result is what read_spans returned, or the error, by the calendar's position
    for i, c in enumerate(calendars):
        try:
            links.append((i, config.secret("calendar", c["label"])))
        except Exception as e:
            results[i] = e
    # Only the downloads run at the same time. The Keychain and the calendar library stay on this thread.
    with ThreadPoolExecutor(8) as pool:
        jobs = {pool.submit(fetch, link): i for i, link in links}
        if jobs:
            import icalendar  # noqa: F401  slow to load, so do it while waiting
            import recurring_ical_events  # noqa: F401
        for job in as_completed(jobs):
            try:
                results[jobs[job]] = read_spans(job.result(), today, days)
            except Exception as e:
                results[jobs[job]] = e
    loaded, errors = [], []
    for i, c in enumerate(calendars):
        name, result = shown(c["label"]), results[i]
        if isinstance(result, Exception):
            errors.append(f"! {name}: {one_line(result)}")
            continue
        spans, skipped = result
        loaded.append((name, spans))
        if skipped:
            errors.append(f"! {name}: {skipped} broken event{'s' * (skipped > 1)} couldn't be read, "
                          "so check Google Calendar too")
    return loaded, errors


def agenda(calendars: list[dict], today: date | None = None, days: int = 2) -> str:
    today = today or date.today()
    loaded, errors = _load(calendars, today, days)
    if errors and not loaded:
        return "\n".join([*errors, "", "No calendar could be read, so your events aren't known."])
    return render([row for label, spans in loaded for row in _rows(spans, label, today, days)], errors, today, days)


def week(calendars: list[dict], today: date | None = None) -> str:
    return agenda(calendars, today, 7)


def _heading(day: date, today: date) -> str:
    name = {0: "Today, ", 1: "Tomorrow, "}.get((day - today).days, "")
    return f"{name}{day:%A %B} {day.day}"


def render(found: list[tuple], errors: list[str], today: date, days: int = 2) -> str:
    lines = errors + ([""] if errors else [])
    for day in (today + timedelta(days=n) for n in range(days)):
        lines.append(_heading(day, today))
        rows = sorted(set(e for e in found if e[0] == day))
        for _, _, when, title, place, label in rows:
            lines.append(f"  {when:<21}{title}{f' @ {place}' if place else ''}  [{label}]")
        if not rows:
            lines.append("  Nothing in what could be read" if errors else "  Nothing scheduled")
        lines.append("")
    return "\n".join(lines).rstrip()


def gaps(spans: list[Span], begin: datetime, finish: datetime) -> list[tuple[datetime, datetime]]:
    """The whole minutes from begin to finish that no busy timed event touches, joined into stretches."""
    def down(t: datetime) -> datetime:
        return t.replace(second=0, microsecond=0)

    def up(t: datetime) -> datetime:
        return t if t == down(t) else down(t) + timedelta(minutes=1)
    found, at = [], up(begin)
    for start, end in sorted((down(s.start), up(s.end)) for s in spans
                             if s.busy and isinstance(s.start, datetime) and s.start < s.end):
        if at < min(start, finish):
            found.append((at, min(start, finish)))
        at = max(at, end)
    return found + [(at, finish)] * (at < finish)


def free(calendars: list[dict], now: datetime | None = None, first: int = 9, last: int = 22) -> str:
    """Free time left between two hours of today, and between the same hours tomorrow."""
    if not 0 <= first < last <= 24:
        raise ValueError("the hours must run from 0 to 24, earliest first")
    now = (now or datetime.now()).astimezone()
    today = now.date()
    loaded, errors = _load(calendars, today, 2)
    if not loaded:  # never show free time that nothing was checked against
        return "\n".join([*errors, *[""] * bool(errors), "No calendar could be read, so your free time isn't known."])
    lines, word = [], "Free"
    if errors:
        warning = "! So this may be wrong: you could be busy at times shown as maybe free."
        lines, word = [*errors, warning, ""], "Maybe free"
    hours = [f"{h % 12 or 12} {'AM' if h % 24 < 12 else 'PM'}" for h in (first, last)]
    lines += [f"Between {hours[0]} and {hours[1]}", ""]
    everything = [span for _, spans in loaded for span in spans]
    for day in (today, today + timedelta(days=1)):
        lines.append(_heading(day, today))
        begin, finish = max(now, _at(day, first)), _at(day, last)
        for label, spans in loaded:
            for span in sorted(set(s for s in spans if _all_day_on(s, day)), key=lambda s: s.title):
                lines.append(f"  All day: {span.title}  [{label}]")
        found = gaps(everything, begin, finish)
        for start, end in found:
            length = int((end - start).total_seconds()) // 60
            length = " ".join(f"{n} {unit}" for n, unit in ((length // 60, "h"), (length % 60, "min")) if n)
            lines.append(f"  {word} {start:%I:%M %p} - {end:%I:%M %p}  ({length})")
        if not found:
            lines.append(f"  It's past {hours[1]}" if begin >= finish else "  No free time")
        # An event with no length can't fill any time, but the user should still hear of it.
        for start, title, label in sorted((s.start, s.title, label) for label, spans in loaded for s in spans
                                          if s.busy and isinstance(s.start, datetime) and begin <= s.start == s.end
                                          and s.start < finish):
            lines.append(f"  No end time: {title} at {start:%I:%M %p}  [{label}]")
        lines.append("")
    return "\n".join(lines).rstrip()
