"""Calendars that the library would show wrongly without saying so. Made-up calendars only."""
import itertools
import signal
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

import calendar_rows
import pytest
from test_faster_calendar import calendars
from test_properties import local_zone
from test_speed import event, ics

from mini_terminal import cal

TODAY = date(2026, 12, 26)
AROUND = TODAY - timedelta(days=1), 3  # noon today in any zone is on one of these days here
NAME = "Customized Time Zone"


@pytest.fixture(autouse=True)
def la():
    with local_zone("America/Los_Angeles"):
        yield


def vtimezone(hours, name=NAME):
    offset = f"{'-' if hours < 0 else '+'}{abs(hours):02}00"
    return ["BEGIN:VTIMEZONE", f"TZID:{name}", "BEGIN:STANDARD", "DTSTART:16010101T000000",
            f"TZOFFSETFROM:{offset}", f"TZOFFSETTO:{offset}", "END:STANDARD", "END:VTIMEZONE"]


def noon(hours, name=NAME):
    """A calendar with noon in its own zone, which is this many hours from UTC. Both names are the same length."""
    return ics(event(f"DTSTART;TZID={name}:20261226T120000", f"DTEND;TZID={name}:20261226T130000", title=str(hours)),
               before=vtimezone(hours, name))


def right(spans, hours):
    """Checked against plain arithmetic, because every way of reading a file shares the library's zones."""
    start = datetime(2026, 12, 26, 12, tzinfo=timezone(timedelta(hours=hours)))
    return [(s.start, s.end, s.title) for s in spans] == [(start, start + timedelta(hours=1), str(hours))]


# ---- time zones of the same name ----
@pytest.mark.parametrize("name", [NAME, "Odd"])  # the second is one that the shortcuts read
def test_every_calendar_keeps_its_own_zone_of_the_same_name(monkeypatch, name):
    files = {f"c{i}": noon(hours, name) for i, hours in enumerate(range(-11, 13))}
    for _ in range(2):  # nothing is remembered from the first time either
        loaded, errors = cal._load(calendars(monkeypatch, files.get, len(files)), *AROUND)
        assert not errors and len(loaded) == 24
        assert all(right(spans, hours) for (_, spans), hours in zip(loaded, range(-11, 13)))


def test_a_zone_from_another_file_does_not_reach_a_file_without_it():
    cal.read_spans(noon(9, "Only here"), TODAY)
    raw = ics(event("DTSTART;TZID=Only here:20261226T120000"))
    spans, _ = cal.read_spans(raw, TODAY)
    assert not [s for s in spans if s.start == datetime(2026, 12, 26, 3, tzinfo=timezone.utc)]


def test_two_screens_reading_at_once_do_not_mix_their_zones(monkeypatch):
    """One reading stops after learning its zones, while another tries to read a different file."""
    relevant, learned, results = cal._relevant, threading.Event(), {}
    second = threading.Thread(target=lambda: results.update(second=cal.read_spans(noon(9), *AROUND)))

    def paused(*args):
        if not learned.is_set():
            learned.set()
            second.start()
            second.join(.3)
            results["waited"] = second.is_alive()
        return relevant(*args)
    monkeypatch.setattr(cal, "_relevant", paused)
    first, _ = cal.read_spans(noon(-5), *AROUND)
    second.join(10)
    assert right(first, -5) and right(results["second"][0], 9) and results["waited"]


def test_a_failed_reading_does_not_block_the_next():
    with pytest.raises(ValueError):
        cal.read_spans(b"nonsense", TODAY)
    assert right(cal.read_spans(noon(2), TODAY)[0], 2)


# ---- calendars that can't be read at all ----
@pytest.mark.parametrize("raw", [
    ics("NOTES my secret words"), ics("DTSTART;secret:x"), ics("BEGIN:secret"), b"secret",
    ics(event("DTSTART:20261226T100000")).replace(b"END:VCALENDAR", b"secret"),
    ics(before=["BEGIN:VTIMEZONE", "TZID:secret", "END:VTIMEZONE"]),
    ics(before=["BEGIN:VTIMEZONE", "TZID:x", "BEGIN:STANDARD", "TZOFFSETTO:secret", "END:STANDARD", "END:VTIMEZONE"])])
def test_an_unreadable_file_is_never_quoted(monkeypatch, raw):
    page = cal.agenda(calendars(monkeypatch, lambda link: raw, 1), TODAY)
    assert page.startswith("! c0: the calendar's file is damaged or incomplete\n") and "secret" not in page


def test_the_reason_is_kept_when_it_is_our_own(monkeypatch):
    raw = ics(before=["CALSCALE:HEBREW"])
    assert "! c0: only standard (Gregorian)" in cal.agenda(calendars(monkeypatch, lambda link: raw, 1), TODAY)


# ---- events the library would misread ----
GOOD = event("DTSTART:20261226T180000", "DTEND:20261226T190000", uid="good", title="Good")


def titles(*events, before=(), days=2):
    rows, skipped = calendar_rows.read_events(ics(GOOD, *events, before=before), "c", TODAY, days)
    return [r[3] for r in rows], skipped


@pytest.mark.parametrize("start", ["20261201", "20200101"])
@pytest.mark.parametrize("rule", ["EXRULE:FREQ=WEEKLY;BYDAY=SA", "exrule:FREQ=WEEKLY", "EXRULE;X=1:FREQ=DAILY",
                                  "EXRULE:FREQ=WEEKLY\r\nEXRULE:FREQ=MONTHLY", "EXRULE:broken"])
def test_cancelled_repeats_are_never_shown(start, rule):
    bad = event(f"DTSTART:{start}T100000", "RRULE:FREQ=DAILY", rule, uid="bad", title="Bad")
    change = event("DTSTART:20261226T200000", "RECURRENCE-ID:20261226T100000", uid="bad", title="Moved")
    assert titles(bad, change) == (["Good", "Moved"], 1)  # its changes have times of their own


@contextmanager
def at_most(seconds):
    """Stops whatever takes longer, with something the calendar code can't take for a broken event."""
    class TooSlow(BaseException):
        pass

    def stop(*_):
        raise TooSlow
    old = signal.signal(signal.SIGALRM, stop)
    signal.alarm(seconds)
    try:
        yield
    except TooSlow:
        pytest.fail(f"took over {seconds} s")
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


EVERY = {part: f";{part}=" + ",".join(map(str, range(n)))
         for part, n in (("BYHOUR", 24), ("BYMINUTE", 60), ("BYSECOND", 60))}


@pytest.mark.parametrize("start, rule", [
    ("20260101", "FREQ=SECONDLY"), ("20260101", "FREQ=secondly;COUNT=5"), ("20261226", "FREQ=SECONDLY;BYMONTH=1"),
    ("20260101", "FREQ=DAILY;INTERVAL=0"), ("20260101", "FREQ=HOURLY;INTERVAL=0"),
    ("20260101", "FREQ=YEARLY;INTERVAL=0"),
    ("20100101", "FREQ=MINUTELY"), ("20260101", "FREQ=DAILY" + "".join(EVERY.values())),
    ("20260101", "FREQ=HOURLY" + EVERY["BYMINUTE"] + EVERY["BYSECOND"]), ("20260101", "FREQ=MINUTELY" + EVERY["BYSECOND"])])
def test_an_event_that_repeats_too_often_does_not_hold_the_app(start, rule):
    with at_most(5):
        assert titles(event(f"DTSTART:{start}T100000", f"RRULE:{rule}", title="Bad")) == (["Good"], 1)


@pytest.mark.parametrize("start, rule, shown", [
    ("20261225", "FREQ=MINUTELY;INTERVAL=30", 96), ("20100101", "FREQ=HOURLY", 48), ("19010101", "FREQ=DAILY", 2),
    ("20200101", "FREQ=DAILY;BYHOUR=9,17", 4), ("20200101", "FREQ=MINUTELY;INTERVAL=720", 4)])
def test_events_that_repeat_often_are_still_shown(start, rule, shown):
    rows, skipped = titles(event(f"DTSTART:{start}T100000", f"RRULE:{rule}", uid="often", title="Often"))
    assert (rows.count("Often"), skipped) == (shown, 0)


@pytest.mark.parametrize("line", [
    "RRULE:FREQ=", "RRULE:FREQ=DAILY;INTERVAL=", "RRULE:FREQ=DAILY;INTERVAL=x", "RRULE:FREQ=DAILY;INTERVAL=1.5",
    "RRULE:FREQ=DAILY;BYHOUR=x", "RRULE:FREQ=OFTEN", "RRULE:FREQ", "DTSTART:broken", "DTSTART:PT1H"])
def test_a_rule_or_time_that_makes_no_sense_costs_only_its_own_event(line):
    assert titles(event("DTSTART:20261226T100000"[:99 * line.startswith("RRULE")], line, title="Bad")) == (["Good"], 1)


# ---- time zones that nobody describes ----
DAILY = ["DTSTART:20261201T100000", "RRULE:FREQ=DAILY"]


@pytest.mark.parametrize("zone", ["Head Office", "Nowhere/Unknown", '"Quoted, Office"', "", "/x/Nowhere"])
@pytest.mark.parametrize("lines", [
    ["DTSTART;TZID={}:20261226T120000"], ["DTSTART;TZID={}:20200101T120000"],  # near and far: both count
    ["DTSTART:20261226T120000Z", "DTEND;TZID={}:20261226T130000"],
    ["DTSTART;TZID={}:20200101T120000", "RRULE:FREQ=DAILY"],
    [*DAILY, "EXDATE:20261224T100000", "EXDATE;TZID={}:20261226T100000,20261227T100000"],
    [*DAILY, "RDATE;TZID={}:20261226T150000"], [*DAILY, "RDATE;TZID={};VALUE=PERIOD:20261226T150000/PT1H"]])
def test_a_time_in_a_zone_nobody_describes_is_counted_as_unreadable(zone, lines):
    assert titles(event(*(line.format(zone) for line in lines), title="Bad")) == (["Good"], 1)


def test_a_change_in_a_zone_nobody_describes_is_counted_and_costs_nothing_else():
    daily, near = event(*DAILY, title="Daily"), "DTSTART:20261226T150000"
    for change in ([near, "RECURRENCE-ID;TZID=Nowhere/Unknown:20261226T100000"],
                   ["DTSTART;TZID=Nowhere/Unknown:20261226T150000", "RECURRENCE-ID:20261226T100000"]):
        rows, skipped = titles(daily, event(*change, title="Changed"))
        assert (sorted(rows), skipped) == (["Daily", "Daily", "Good"], 1)


@pytest.mark.parametrize("line, before", [
    ("DTSTART;TZID=Asia/Tokyo:20261227T050000", ()), ("DTSTART;TZID=Tokyo Standard Time:20261227T050000", ()),
    ("DTSTART;TZID=/x/Asia/Tokyo:20261227T050000", ()),
    ("DTSTART;TZID=Head/Office:20261227T050000", vtimezone(9, "Head/Office")),
    ("DTSTART;TZID=Head Office:20261227T050000", vtimezone(9, "Head Office")),
    ("DTSTART;TZID=Nowhere/Unknown:20261226T200000Z", ()), ("DTSTART:20261226T120000", ())])
def test_every_other_time_is_still_shown_at_the_right_hour(line, before):
    rows, skipped = calendar_rows.read_events(ics(event(line), before=before), "c", TODAY)
    assert ([r[1] for r in rows], skipped) == ([12 * 60], 0)


def test_an_all_day_event_needs_no_zone():
    assert titles(event("DTSTART;VALUE=DATE;TZID=Nowhere/Unknown:20261226", title="Day")) == (["Good", "Day"], 0)


def test_a_zone_known_from_the_last_file_is_not_taken_as_known_in_this_one():
    """An event of long ago, so only the shortcut for such events looks at it."""
    old = event("DTSTART;TZID=Head/Office:20200101T120000", title="Old")
    assert cal.read_spans(ics(old, before=vtimezone(9, "Head/Office")), TODAY) == ([], 0)
    assert cal.read_spans(ics(old), TODAY) == ([], 1)
    assert cal.read_spans(ics(old, before=vtimezone(9, "Head/Office")), TODAY) == ([], 0)


# ---- the hour that comes twice ----
TWICE = [("America/Los_Angeles", datetime(2026, 11, 1, 7)), ("Australia/Lord_Howe", datetime(2026, 4, 4, 13)),
         ("America/Los_Angeles", datetime(2026, 3, 8, 8))]  # the last is an hour that never comes


def quarter_hours(first):
    """Every start and end on a quarter hour in these four hours."""
    return itertools.combinations_with_replacement([first + timedelta(minutes=15 * n) for n in range(17)], 2)


@pytest.mark.parametrize("zone, first", TWICE)
@pytest.mark.parametrize("header", [(), ["X-WR-TIMEZONE:America/Los_Angeles"], ["X-WR-TIMEZONE:Australia/Lord_Howe"]])
def test_events_given_in_utc_are_right_around_a_clock_change(zone, first, header):
    """Exhaustive: every start and end on a quarter hour in the four hours around the change."""
    pairs, events = {}, []
    for start, end in quarter_hours(first):
        for how in (f"DTEND:{end:%Y%m%dT%H%M%S}Z", f"DURATION:PT{(end - start).seconds // 60}M"):
            name = f"E{len(events)}"
            pairs[name] = start.replace(tzinfo=timezone.utc), end.replace(tzinfo=timezone.utc)
            events.append(event(f"DTSTART:{start:%Y%m%dT%H%M%S}Z", how, uid=name, title=name))
    with local_zone(zone):
        spans, skipped = cal.read_spans(ics(*events, before=header), first.date())
    assert not skipped and {s.title: (s.start, s.end) for s in spans} == pairs


DAILY_UTC = event("DTSTART:20261201T180000Z", "DTEND:20261201T190000Z", "RRULE:FREQ=DAILY", uid="d", title="Daily")
LATER = event("RECURRENCE-ID;RANGE=THISANDFUTURE:20261220T180000Z", "DTSTART:20261220T220000Z",
              "DTEND:20261221T000000Z", uid="d", title="Later")


def today_rows(*events, before=()):
    rows, skipped = calendar_rows.read_events(ics(*events, before=before), "c", TODAY)
    return sorted(r[2:4] for r in rows if r[0] == TODAY), skipped


def test_a_repeating_event_and_its_changes_keep_their_own_times():
    extra = event("DTSTART:20261201T200000Z", "DTEND:20261201T210000Z", "RDATE:20261226T200000Z", uid="x", title="Extra")
    assert today_rows(DAILY_UTC, extra, LATER) == (
        [("02:00 PM - 04:00 PM", "Later"), ("12:00 PM - 01:00 PM", "Extra")], 0)


@pytest.mark.parametrize("z", ["Z", ""])  # without it, times are in the calendar's own zone
@pytest.mark.parametrize("zone", ["America/Los_Angeles", "Asia/Tokyo", "UTC", "Atlantic/Reykjavik", "Nowhere/Unknown", None])
def test_a_change_to_all_later_repeats_is_shown(zone, z):
    """The calendar library alone loses that it is for all of them, when it moves it to the calendar's own zone."""
    header = [f"X-WR-TIMEZONE:{zone}"] if zone else []
    events = [e.replace("Z\r", f"{z}\r") for e in (DAILY_UTC, LATER)]
    with local_zone("America/Los_Angeles" if z or zone in (None, "Nowhere/Unknown") else zone):
        assert today_rows(*events, before=header) == (
            [("02:00 PM - 04:00 PM" if z else "10:00 PM - 12:00 AM", "Later")], 0)


@pytest.mark.parametrize("header", [(), ["X-WR-TIMEZONE:America/Los_Angeles"]])
def test_an_all_day_series_with_a_later_change_given_in_utc_is_shown(header):
    daily = event("DTSTART;VALUE=DATE:20261201", "RRULE:FREQ=DAILY", uid="d", title="Daily")
    later = event("RECURRENCE-ID;VALUE=DATE;RANGE=THISANDFUTURE:20261220", "DTSTART:20261220T200000Z",
                  "DTEND:20261220T210000Z", uid="d", title="Later")
    rows, skipped = today_rows(daily, later, before=header)
    assert not skipped and {title for _, title in rows} == {"Later"}


@pytest.mark.parametrize("zone, first", TWICE)
@pytest.mark.parametrize("ranged", ["", ";RANGE=THISANDFUTURE"])
def test_a_changed_repeat_is_right_around_a_clock_change(zone, first, ranged):
    """Exhaustive: one repeat moved to every start and end on a quarter hour in the four hours around the change.
    Each has a series of its own, which happens once more the day after."""
    pairs, events = {}, []
    for i, (start, end) in enumerate(quarter_hours(first)):
        was = first - timedelta(days=1)
        daily = event(f"DTSTART:{was:%Y%m%dT%H%M%S}Z", "RRULE:FREQ=DAILY;COUNT=2", uid=f"E{i}", title="Daily")
        pairs[f"E{i}"] = start.replace(tzinfo=timezone.utc), end.replace(tzinfo=timezone.utc)
        events += [daily, event(f"RECURRENCE-ID{ranged}:{was:%Y%m%dT%H%M%S}Z", f"DTSTART:{start:%Y%m%dT%H%M%S}Z",
                                f"DTEND:{end:%Y%m%dT%H%M%S}Z", uid=f"E{i}", title=f"E{i}")]
    with local_zone(zone):
        spans, skipped = cal.read_spans(ics(*events, before=[f"X-WR-TIMEZONE:{zone}"]), first.date(), 3)
    found = {}
    for s in spans:
        found.setdefault(s.title, []).append((s.start, s.end))
    assert not skipped and all(pair in found[title] for title, pair in pairs.items())
    assert {len(times) for title, times in found.items() if title != "Daily"} == {2 if ranged else 1}
    # The next day's repeat has moved along. It must not be shown at the changed one's own time.
    assert all(len(set(times)) == len(times) for title, times in found.items() if title != "Daily")


@pytest.mark.parametrize("length, shown", [("-PT1H", "11:00 AM - 12:00 PM"), ("-P1D", "Until 12:00 PM"),
                                           ("PT0S", "12:00 PM - 12:00 PM"), ("P1DT1H", "From 12:00 PM")])
def test_every_kind_of_length_is_shown(length, shown):
    assert today_rows(event("DTSTART:20261226T200000Z", f"DURATION:{length}", title="E")) == ([(shown, "E")], 0)
