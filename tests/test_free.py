"""Free time and the week view, on made-up calendars only."""
import random
import re
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

import calendar_rows
import pytest
from hypothesis import Phase, assume, example, given, settings
from hypothesis import strategies as st
from test_properties import ZONES, exists, local_zone, tries
from test_speed import DAYS, ODD_ZONE, event, ics, random_event
from test_speed import ZONES as FILTER_ZONES

from mini_terminal import cal, config

LA = "America/Los_Angeles"
TODAY = date(2026, 12, 26)
MINUTE = timedelta(minutes=1)


@pytest.fixture
def la():
    with local_zone(LA):
        yield


def page(monkeypatch, *files, now=datetime(2026, 12, 26, 8), show=cal.free, **hours):
    """What the user sees for calendars c0, c1..., where a file that is an exception can't be loaded."""
    def fetch(url):
        if isinstance(files[int(url)], Exception):
            raise files[int(url)]
        return files[int(url)]
    monkeypatch.setattr(config, "secret", lambda kind, label: label[1:])
    monkeypatch.setattr(cal, "fetch", fetch)
    return show([{"label": f"c{i}"} for i in range(len(files))], now, **hours)


def at(start, end, *lines, **names):
    return event(f"DTSTART:{start}", f"DTEND:{end}", *lines, **names)


# ---- free time: what the user reads ----
def test_free_time_page(la, monkeypatch):
    school = ics(at("20261226T100000", "20261226T113000", uid="a"), at("20261226T110000", "20261226T120000", uid="b"),
                 at("20261226T120000", "20261226T130000", uid="c"),
                 at("20261226T150000", "20261226T160000", "TRANSP:TRANSPARENT", uid="d"),
                 at("20261226T210000", "20261227T093000", uid="e"),
                 event("DTSTART:20261227T140000", uid="f", title="Call mum"))
    home = ics(event("DTSTART;VALUE=DATE:20261227", "TRANSP:TRANSPARENT", title="Birthday"))
    assert page(monkeypatch, school, home) == """\
Between 9 AM and 10 PM

Today, Saturday December 26
  Free 09:00 AM - 10:00 AM  (1 h)
  Free 01:00 PM - 09:00 PM  (8 h)

Tomorrow, Sunday December 27
  All day: Birthday  [c1]
  Free 09:30 AM - 10:00 PM  (12 h 30 min)
  No end time: Call mum at 02:00 PM  [c0]"""


def test_today_starts_now(la, monkeypatch):
    first = lambda *now: page(monkeypatch, ics(), now=datetime(2026, 12, 26, *now)).split("\n")[3]
    assert first(8, 59) == "  Free 09:00 AM - 10:00 PM  (13 h)"
    assert first(14, 7, 1) == "  Free 02:08 PM - 10:00 PM  (7 h 52 min)"
    assert first(21, 59, 30) == "  No free time"
    assert first(22) == first(23, 59) == "  It's past 10 PM"


def test_a_full_day_has_no_free_time(la, monkeypatch):
    shown = page(monkeypatch, ics(at("20261225T100000", "20261229T100000")))
    assert shown.count("No free time") == 2 and "Free 0" not in shown


@pytest.mark.parametrize("broken", [
    [RuntimeError("couldn't reach the calendar")], [b"not a calendar"],
    [ics(event("DTSTART:nonsense"), at("20261226T100000", "20261226T110000", uid="2"))]])
def test_a_calendar_that_was_not_fully_read_makes_every_free_time_a_maybe(la, monkeypatch, broken):
    for files in ([ics(), *broken], [*broken, ics()]):
        shown = page(monkeypatch, *files)
        assert shown.startswith(f"! c{files.index(broken[0])}: ") and "this may be wrong" in shown
        assert "Maybe free" in shown and not re.search(r"^ *Free \d", shown, re.M)


def test_no_free_time_is_shown_when_nothing_could_be_read(la, monkeypatch):
    shown = page(monkeypatch, RuntimeError("no"), RuntimeError("no"))
    assert "isn't known" in shown and not re.search(r"\d\d:\d\d|[Mm]aybe", shown)


@pytest.mark.parametrize("first, last", [(9, 9), (22, 9), (-1, 5), (9, 25)])
def test_impossible_hours_are_refused(first, last):
    with pytest.raises(ValueError, match="hours"):
        cal.free([], first=first, last=last)


# ---- free time: against a model that checks one minute at a time ----
# Any time from two days before to three after, or the hours around a clock change.
moments = st.tuples(st.integers(-2 * 1440, 3 * 1440) | st.builds(
    lambda day, minute: day * 1440 + minute, st.integers(0, 1), st.integers(0, 180)), st.sampled_from([0, 0, 0, 30]))
made_up = st.fixed_dictionaries({
    "zone": st.sampled_from([""] * 6 + ["Z", *ZONES]), "start": moments,
    "minutes": st.sampled_from([0, 1, 30, 60, 95, 720, 1440, 1500, 3000]),
    "how": st.sampled_from(["end", "end", "duration", "duration", "days", "all day"]), "busy": st.sampled_from([True, True, True, False]),
    "repeats": st.sampled_from([1, 1, 4]), "file": st.integers(0, 1)})


def write(e, n, today):
    """The event as calendar text, and the (start, end) of each time it takes up."""
    zone = {"": None, "Z": timezone.utc}.get(e["zone"]) if e["zone"] in ("", "Z") else ZoneInfo(e["zone"])
    # A file's own zone (Google always gives one) applies to times without a zone, and to UTC ones for
    # everything that follows the clock: repeats, and a DURATION in days.
    here = (e["header"] or zone or e["local"]) if e["zone"] in ("", "Z", "UTC") else zone
    naive = datetime.combine(today, datetime.min.time()) + timedelta(minutes=e["start"][0], seconds=e["start"][1])
    lines = [] if e["busy"] else ["TRANSP:TRANSPARENT"]
    if e["repeats"] > 1:
        lines.append(f"RRULE:FREQ=DAILY;COUNT={e['repeats']}")
    if e["how"] == "all day":
        return event(f"DTSTART;VALUE=DATE:{naive:%Y%m%d}", *lines, uid=n), []

    first = naive.replace(tzinfo=here)
    assume(exists(first))
    if e["zone"] in ("Z", "UTC"):
        assume(e["how"] != "end" or e["repeats"] == 1 or here is zone)

    def stamp(name, t):
        if e["zone"] in ("Z", "UTC"):
            t = t.replace(tzinfo=here).astimezone(timezone.utc)
        tz = f";TZID={e['zone']}" if e["zone"] not in ("", "Z") else ""
        return f"{name}{tz}:{t:%Y%m%dT%H%M%S}{'Z' * (e['zone'] == 'Z')}"
    length, taken = timedelta(minutes=e["minutes"]), []
    for i in range(e["repeats"]):
        start = (naive + timedelta(days=i)).replace(tzinfo=here)
        if e["how"] == "duration":
            end = start.astimezone(timezone.utc) + length
        else:
            clock = timedelta(days=2) if e["how"] == "days" else length
            end = (start.replace(tzinfo=None) + clock).replace(tzinfo=here)
            assume(exists(end))
        assume(exists(start))
        taken.append((start.astimezone(timezone.utc), end.astimezone(timezone.utc)))
    lines.append({"end": stamp("DTEND", naive + length), "days": "DURATION:P2D",
                  "duration": f"DURATION:PT{e['minutes']}M"}[e["how"]])
    return event(stamp("DTSTART", naive), *lines, uid=n), taken if e["busy"] else []


@lru_cache(None)
def local_minutes(today, here):
    """(minute, its local day, its local hour) for every minute of today and tomorrow, and some around them."""
    first = datetime.combine(today, datetime.min.time(), timezone.utc) - timedelta(days=1)
    minutes = [first + n * MINUTE for n in range(5 * 1440)]
    return [(m, local.date(), local.hour) for m in minutes for local in [m.astimezone(here)]]


def model(taken, now, here, first, last):
    """Every free minute of today and tomorrow, found by asking about each in turn."""
    today = now.astimezone(here).date()
    days, taken = (today, today + timedelta(days=1)), [(s - MINUTE, e) for s, e in taken if s < e]
    return {m for m, day, hour in local_minutes(today, here)
            if first <= hour < last and day in days and m >= now and not any(s < m < e for s, e in taken)}


def shown_minutes(monkeypatch, files, now, first, last):
    found, gaps = [], cal.gaps
    with monkeypatch.context() as m:
        m.setattr(cal, "gaps", lambda *a: found.append(gaps(*a)) or found[-1])
        text = page(m, *files, now=now, first=first, last=last)
    # The times on the page are the ones found.
    stretches = [g for day in found for g in day]
    assert re.findall(r"  Free (.*?)  \(", text) == [f"{s:%I:%M %p} - {e:%I:%M %p}" for s, e in stretches]
    minutes = [s.astimezone(timezone.utc) + n * MINUTE for s, e in stretches for n in range(int((e - s) / MINUTE))]
    assert len(minutes) == len(set(minutes))
    return set(minutes)


CLOCK_CHANGES = [(LA, date(2026, 3, 8)), (LA, date(2026, 11, 1)), ("Australia/Lord_Howe", date(2026, 4, 5)),
                 ("Australia/Lord_Howe", date(2026, 10, 4)), ("Africa/Cairo", date(2026, 4, 24)),
                 ("Africa/Cairo", date(2026, 10, 29)), ("Europe/London", date(2026, 3, 29))]
places = st.sampled_from(CLOCK_CHANGES) | st.tuples(st.sampled_from(ZONES), st.sampled_from([d for _, d in CLOCK_CHANGES]))
situations = given(st.lists(made_up, max_size=6), places, st.integers(0, 1), st.integers(0, 1439),
                   st.sampled_from([0, 1, 59]), st.sampled_from([(9, 22), (0, 24), (1, 3), (0, 1), (23, 24)]),
                   st.sampled_from(["", "here", "here", LA, "Asia/Tokyo", "Australia/Lord_Howe"]))


def check(events, place, before, minute, second, hours, header):
    here, today = place[0], place[1] - timedelta(days=before)
    header = here if header == "here" else header
    with local_zone(here) as local, pytest.MonkeyPatch.context() as monkeypatch:
        now = datetime.combine(today, datetime.min.time(), local) + timedelta(minutes=minute, seconds=second)
        assume(exists(now))
        files, taken = ([], []), []
        for n, e in enumerate(events):
            text, times = write(e | {"local": local, "header": ZoneInfo(header) if header else None}, str(n), today)
            files[e["file"]].append(text)
            taken += times
        got = shown_minutes(monkeypatch, [ics(*f, before=[f"X-WR-TIMEZONE:{header}"] * bool(header)) for f in files], now, *hours)
        assert got == model(taken, now.astimezone(timezone.utc), local, *hours)


def crossing(header):
    """Chance rarely picks a DURATION across a clock change, so these always run: two hours from 1 AM."""
    e = {"zone": "", "start": (60, 0), "minutes": 120, "how": "duration", "busy": True, "repeats": 1, "file": 0}
    return example([e], CLOCK_CHANGES[0], 0, 0, 0, (0, 24), header)


def compared():
    return crossing("")(crossing("here")(situations(check)))


test_free_time_matches_a_minute_by_minute_model = tries(500)(compared())


def test_events_in_the_hour_that_comes_twice(la):
    """1:30 AM, then 1:15 AM after clocks go back, in a file with its own zone. The calendar library alone makes it 1:15 to 1:30."""
    raw = ics(at("20261101T083000Z", "20261101T091500Z"), before=[f"X-WR-TIMEZONE:{LA}"])
    span, = cal.read_spans(raw, date(2026, 11, 1))[0]
    assert span.end - span.start == timedelta(minutes=45)


@pytest.mark.parametrize("breakage", ["transparent", "clock", "duration", "rounding", "overlap"])
def test_that_model_can_fail(monkeypatch, breakage):
    gaps, spans = cal.gaps, cal._spans
    if breakage == "transparent":
        monkeypatch.setattr(cal, "_spans", lambda *a: [s._replace(busy=True) for s in spans(*a)])
    elif breakage == "clock":  # hours counted from midnight, not read from the clock
        monkeypatch.setattr(cal, "_at", lambda day, hour=0: datetime.combine(day, datetime.min.time()).astimezone()
                            + timedelta(hours=hour))
    elif breakage == "duration":
        monkeypatch.setattr(cal, "_note_length", lambda *a: None)
    elif breakage == "rounding":
        monkeypatch.setattr(cal, "gaps", lambda found, a, b: gaps(found, a.replace(second=0), b))
    else:  # only the last event to start counts
        monkeypatch.setattr(cal, "gaps", lambda found, a, b: gaps(sorted(found, key=lambda s: str(s.start))[-1:], a, b))
    with pytest.raises(AssertionError):
        settings(tries(500), phases=[Phase.explicit, Phase.generate])(compared())()


# ---- the week ----
def test_week_page(la, monkeypatch):
    daily = ics(at("20261220T100000", "20261220T103000", "RRULE:FREQ=WEEKLY;BYDAY=SU,TH", title="Run"))
    shown = page(monkeypatch, daily, now=TODAY, show=cal.week)
    assert re.findall(r"^\S.*", shown, re.M) == [
        "Today, Saturday December 26", "Tomorrow, Sunday December 27", "Monday December 28", "Tuesday December 29",
        "Wednesday December 30", "Thursday December 31", "Friday January 1"]
    assert shown.count("Run  [c0]") == 2 and shown.count("Nothing scheduled") == 5


def compare_weeks(seeds):
    """Compare the week with reading every event, and each of its days with the two-day view."""
    dropped = 0
    relevant = cal._relevant
    for seed in seeds:
        rng = random.Random(seed)
        today, days = rng.choice(DAYS), rng.choice([7, 7, 7, 1, 3, 14])
        # Events gather around either end of the range, where a mistake would show.
        raw = ics(*(random_event(rng, today + timedelta(days=rng.choice([0, days - 1])), n)
                    for n in range(rng.randint(1, 10))), before=ODD_ZONE)
        with local_zone(FILTER_ZONES[seed % len(FILTER_ZONES)]):
            rows, skipped = calendar_rows.read_events(raw, "c", today, days)
            rest, blocks = cal._split(raw)
            dropped += len(blocks) - len(relevant(rest, blocks, today, days))
            with pytest.MonkeyPatch.context() as m:
                m.setattr(cal, "_relevant", lambda rest, blocks, *when: blocks)
                everything, all_skipped = calendar_rows.read_events(raw, "c", today, days)
                last = today + timedelta(days=days - 1)
                pair = [r for r in calendar_rows.read_events(raw, "c", last)[0] if r[0] == last]
        same = (sorted(rows), skipped) == (sorted(everything), all_skipped)
        if not same or sorted(pair) != sorted(r for r in rows if r[0] == last):
            raise AssertionError(f"seed {seed}, {today}, {days} days\n{raw.decode(errors='replace')}")
    return dropped


def test_skipping_distant_events_never_changes_the_week():
    assert compare_weeks(range(400)) > 100  # it did skip some


@pytest.mark.parametrize("breakage", ["two days", "end", "start", "search"])
def test_that_week_comparison_can_fail(monkeypatch, breakage):
    relevant, distant, spans = cal._relevant, cal._distant, cal._spans
    if breakage == "two days":  # the filter forgets how long the range is
        monkeypatch.setattr(cal, "_relevant", lambda rest, blocks, today, days=2: relevant(rest, blocks, today))
    elif breakage == "search":
        monkeypatch.setattr(cal, "_spans", lambda part, today, days=2: spans(part, today, min(days, 2)))
    else:
        start, end = (3, 0) if breakage == "start" else (0, 3)
        monkeypatch.setattr(cal, "_distant", lambda b, first, last: distant(
            b, first + timedelta(days=start), last - timedelta(days=end)))
    with pytest.raises(AssertionError, match="seed"):
        compare_weeks(range(400))
