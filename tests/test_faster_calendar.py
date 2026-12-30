"""The shortcuts that read a big calendar faster, and downloading several at once. Made-up calendars only."""
import itertools
import random
import threading
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, available_timezones

import pytest
from test_properties import local_zone
from test_speed import DAYS, ODD_ZONE, TODAY, ZONES, event, ics, random_event

from mini_terminal import cal, config

WEEKDAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]


def random_series(rng, today, n):
    """A repeating event of the kinds Google writes, near and far, with cancelled and changed days."""
    zone = rng.choice(["TZID=America/Los_Angeles", "TZID=America/Los_Angeles", "TZID=Asia/Tokyo", "TZID=Odd",
                       "TZID=Australia/Lord_Howe", "TZID=Atlantic/Reykjavik", "utc", "none", "day"])
    start = datetime(today.year, today.month, today.day, rng.choice([0, 1, 2, 3, 9, 23]), rng.choice([0, 30]))
    start -= timedelta(days=rng.choice([0, 1, 7, 36, 45, rng.randint(0, 1500), rng.randint(0, 1500), -3]))
    length = rng.choice([timedelta(hours=1), timedelta(hours=1), timedelta(hours=5), timedelta(days=1),
                         timedelta(days=rng.randint(2, 40), hours=2), timedelta(0), timedelta(hours=-1)])

    def when(name, t, kind=zone):
        if kind == "day":
            return f"{name};VALUE=DATE:{t:%Y%m%d}"
        return f"{name}{';' + kind if '=' in kind else ''}:{t:%Y%m%dT%H%M%S}{'Z' * (kind == 'utc')}"
    freq, every = rng.choice(["DAILY", "WEEKLY", "WEEKLY", "MONTHLY", "YEARLY"]), rng.choice([1, 1, 1, 2, 3, 13])
    rule = [f"FREQ={freq}"]
    if every > 1:
        rule.append(f"INTERVAL={every}")
    if rng.random() < .4:
        rule.append("BYDAY=" + ",".join(rng.sample(WEEKDAYS, rng.randint(1, 3))))
    if rng.random() < .1:
        rule.append(rng.choice(["BYMONTH=12", "BYMONTHDAY=31", "BYMONTHDAY=8", "BYDAY=1SU", "COUNT=9", "BYSETPOS=1"]))
    if rng.random() < .3:
        rule.append("WKST=" + rng.choice(WEEKDAYS))
    if rng.random() < .4:
        until = rng.choice([start, datetime.combine(today, start.time())]) + timedelta(days=rng.randint(-50, 60))
        rule.append(f"UNTIL={until:%Y%m%d}" + rng.choice(["", "T000000Z", f"T{rng.randint(0, 23):02}3000Z"]))
    end_zone = zone if zone == "day" or rng.random() < .9 else "utc"
    lines = [when("DTSTART", start), "RRULE:" + ";".join(rule), "DTSTAMP:20200101T000000Z",
             rng.choice(["DESCRIPTION:RRULE:FREQ=DAILY\\nDTSTART:20261226", "ATTENDEE;CN=\"A:B\";X=1:mailto:a@example.com",
                         "CREATED:broken", "ORGANIZER;=;:", "DESCRIPTION;:x\rEXDATE:1"]),
             rng.choice(["LOCATION:Here", "TRANSP:TRANSPARENT", "STATUS:CANCELLED", "SEQUENCE:1", "CLASS:PRIVATE"])]
    if rng.random() < .9:
        lines.append(when("DTEND", start + length, end_zone))
    # The days a rule falls on are a multiple of its step from the start, so aim there.
    days = 7 * every if freq == "WEEKLY" else every
    near = (today - start.date()).days // days * days
    for _ in range(rng.choice([0, 0, 1, 3])):
        off = start + timedelta(days=near + rng.choice([-days, 0, days, rng.randint(-5, 5)]))
        lines.append(when("EXDATE", off, rng.choice([zone, zone, zone, "day", "utc"])))
    lines += rng.choices(["RRULE:FREQ=WEEKLY", "EXDATE:20261399", "RDATE:20261226T100000", "BEGIN:X-PART"],
                         k=rng.random() < .05)
    if "BEGIN:X-PART" in lines:
        lines.append("END:X-PART")
    odd = random.Random("".join(lines))  # its own chances, so that the calendars above stay as they were
    if odd.random() < .04:
        lines.append(odd.choice(["EXRULE:FREQ=WEEKLY", "exrule:FREQ=DAILY;COUNT=2", "EXRULE:broken"]))
    if odd.random() < .06:
        lines = [line.replace(odd.choice(ZONES), odd.choice(["Nobody/Knows", "Head Office"])) for line in lines]
    if odd.random() < .04:
        lines[1] = odd.choice(["RRULE:FREQ=SECONDLY;COUNT=5", "RRULE:FREQ=HOURLY;INTERVAL=7",
                               "RRULE:FREQ=MINUTELY;INTERVAL=30", "RRULE:FREQ=WEEKLY;BYHOUR=1,2"])
    rng.shuffle(lines)
    out = [event(*lines, uid=f"s{n}", title=f"S{n}")]
    for _ in range(rng.choice([0, 0, 0, 1, 2])):
        was = start + timedelta(days=near + rng.choice([-days, 0, days, -40 * days]))
        now = was + timedelta(days=rng.choice([0, 0, 1, -1, 300, -300]), hours=rng.choice([0, 3]))
        extra = rng.choices(["RRULE:FREQ=WEEKLY", "SEQUENCE:5", "DURATION:PT2H", "STATUS:CANCELLED"], k=rng.random() < .3)
        name = "RECURRENCE-ID" + ";RANGE=THISANDFUTURE" * (rng.random() < .1)
        out.append(event(when(name, was), when("DTSTART", now), *extra, uid=f"s{n}", title=f"C{n}"))
    return out


def random_calendar(seed):
    rng = random.Random(seed)
    today = rng.choice(DAYS)
    events = [e for n in range(rng.randint(1, 6)) for e in random_series(rng, today, n)]
    events += [random_event(rng, today, n) for n in range(rng.randint(0, 3))]
    rng.shuffle(events)
    raw = ics(*events, before=[*rng.choice([[], [], [f"X-WR-TIMEZONE:{rng.choice(ZONES)}"]]), *ODD_ZONE])
    return raw, today, rng.choice([2, 2, 7]), ZONES[seed % len(ZONES)]


def exact(found):
    """Everything about each occurrence, including its time zone, and the number of broken events."""
    spans, skipped = found
    return sorted((s.start.isoformat(), s.end.isoformat(), s.title, s.place, s.busy) for s in spans), skipped


def in_full(raw, today, days):
    """The same calendar, with every event read as it was written and worked out by itself."""
    spans = cal._spans
    whole = []

    def one_series_at_a_time(part, *when):
        if len({str(e.get("UID", id(e))) for e in part.walk("VEVENT")}) > 1:
            raise ValueError
        whole.append(part)
        return spans(part, *when)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(cal, "_relevant", lambda rest, blocks, *when: blocks)
        m.setattr(cal, "_unfold", lambda text: cal.FOLD.sub("", text))
        m.setattr(cal, "_spans", one_series_at_a_time)
        return cal.read_spans(raw, today, days)


def compare(seeds):
    moved = dropped = shown = broken = 0
    for seed in seeds:
        raw, today, days, zone = random_calendar(seed)
        with local_zone(zone):
            fast, full = exact(cal.read_spans(raw, today, days)), exact(in_full(raw, today, days))
            rest, blocks = cal._split(raw)
            kept = cal._relevant(rest, blocks, today, days)
        if fast != full:
            raise AssertionError(f"seed {seed}, {today}, {days} days, {zone}: {fast} != {full}\n{raw.decode()}")
        starts = [set(cal.re.findall("DTSTART.*", "\n".join(b))) for b in (kept, blocks)]
        moved += len(starts[0] - starts[1])
        dropped += len(blocks) - len(kept)
        shown += len(fast[0])
        broken += fast[1]
    return moved, dropped, shown, broken


@pytest.mark.parametrize("part", range(4))  # so that several workers can share the 600 calendars
def test_shortcuts_never_change_what_is_found(part):
    moved, dropped, shown, broken = compare(range(part, 600, 4))
    assert moved > 15 and dropped > 50 and shown > 125 and broken > 5  # the calendars did exercise them


@pytest.mark.parametrize("breakage", ["step", "spare", "until", "utc", "unknown", "weekday", "first", "every", "month", "length", "hours"])
def test_that_comparison_can_fail(monkeypatch, breakage):
    plain, nearer, on = cal._plain, cal._nearer, cal._repeats_on
    if breakage == "utc":
        monkeypatch.setattr(cal, "_on_the_clock", lambda *zone: True)
    elif breakage == "unknown":  # the shortcuts drop events of long ago in a zone nobody describes
        known = lambda kind: True  # noqa: E731
        known.cache_clear = lambda: None
        monkeypatch.setattr(cal, "_known", known)
    elif breakage == "hours":  # which repeats touch the days is worked out in the wrong zone
        between = cal._between_repeats
        monkeypatch.setattr(cal, "_between_repeats", lambda event, first, last: between(
            event._replace(kind=";TZID=UTC:") if event.clock[0] else event, first, last))
    elif breakage in ("weekday", "first", "every", "month"):
        def wrong_day(event, day):
            if breakage == "first":  # the library shows the start even if the rule leaves it out
                return on(event, day) and day != event.start
            if breakage == "weekday":
                return on(event, day) and (day.weekday() < 6 or "BYDAY" not in event.rule)
            if breakage == "month":
                return on(event, day) and (event.rule["FREQ"] is not None or day.day != 8)
            return on(event._replace(step=event.step * 2), day)
        monkeypatch.setattr(cal, "_repeats_on", wrong_day)
    elif breakage == "spare":  # move the start into sight
        monkeypatch.setattr(cal, "_nearer", lambda block, event, first: nearer(block, event, first + timedelta(days=35)))
    else:
        def wrong(block):
            event = plain(block)
            if event and breakage == "step" and event.step:
                return event._replace(step=7)  # forget how many weeks are between repeats
            if event and breakage == "length":  # one that lasts for days is still going on after its first
                return event._replace(days=min(event.days, 1))
            if event and breakage == "until" and event.step and event.last:
                return event._replace(last=event.last - timedelta(days=12))
            return event
        monkeypatch.setattr(cal, "_plain", wrong)
    with pytest.raises(AssertionError, match="seed"):
        compare(range(2000))


def test_an_unclear_change_keeps_its_series_as_written(monkeypatch):
    """Whether such a change shows depends on the repeats from long ago, so they must not be skipped."""
    daily = event("DTSTART:20250101T100000", "DTEND:20250101T110000", "RRULE:FREQ=DAILY", "SEQUENCE:5", title="Daily")
    change = event("RECURRENCE-ID:20250601T100000", "DTSTART:20261226T150000", "DTEND:20261226T160000",
                   "RRULE:FREQ=DAILY", "SEQUENCE:1", title="Changed")
    raw = ics(daily, change)
    full = exact(in_full(raw, TODAY, 2))
    assert exact(cal.read_spans(raw, TODAY, 2)) == full
    shorter = cal._shorter
    monkeypatch.setattr(cal, "_shorter", lambda block, first, unclear: shorter(block, first, set()))
    assert exact(cal.read_spans(raw, TODAY, 2)) != full  # this test can fail


def test_every_zone_the_library_counts_as_utc_is_left_alone():
    from icalendar import is_utc
    treated = [z for z in available_timezones() if any(is_utc(datetime(2026, m, 1, tzinfo=ZoneInfo(z))) for m in (1, 7))]
    assert len(treated) > 5 and not any(cal._on_the_clock(f";TZID={z}:", "") for z in treated)
    assert cal._on_the_clock(";TZID=Europe/London:", "") and cal._on_the_clock(":", "")
    assert not cal._on_the_clock(":", "Z") and not cal._on_the_clock(";TZID=Odd:", "")


def test_joining_folded_lines_the_fast_way_is_the_same():
    """A proof only for texts of up to 8 of these characters; the rule looks at no others."""
    for length in range(9):
        for text in map("".join, itertools.product("\r\n \tA"[:5 if length < 8 else 4], repeat=length)):
            assert cal._unfold(text) == cal.FOLD.sub("", text), repr(text)


# ---- several calendars at once ----
def calendars(monkeypatch, fetch, count, secret=lambda kind, label: label):
    monkeypatch.setattr(config, "secret", secret)
    monkeypatch.setattr(cal, "fetch", fetch)
    return [{"label": f"c{i}"} for i in range(count)]


def named(url):
    return ics(event("DTSTART:20261226T180000", "DTEND:20261226T190000", title=f"From {url}"))


def test_calendars_download_together_and_keep_their_order(monkeypatch):
    everyone, others_done = threading.Barrier(6), threading.Semaphore(0)

    def fetch(url):
        everyone.wait(10)  # breaks unless all six are being downloaded at the same time
        if url == "c0":  # the first listed arrives last
            for _ in range(5):
                assert others_done.acquire(timeout=10)
        else:
            others_done.release()
        return named(url)
    loaded, errors = cal._load(calendars(monkeypatch, fetch, 6), TODAY, 2)
    assert not errors and [(name, spans[0].title) for name, spans in loaded] == [
        (f"c{i}", f"From c{i}") for i in range(6)]


def test_each_failure_is_reported_in_order_and_hides_nothing(monkeypatch):
    def secret(kind, label):
        assert threading.current_thread() is threading.main_thread()  # the Keychain is never shared out
        if label == "c1":
            raise RuntimeError("no saved login")
        return label

    def fetch(url):
        if url == "c0":
            raise RuntimeError("couldn't reach it")
        if url == "c3":
            return b"not a calendar"
        if url == "c4":
            return ics(event("DTSTART:broken", uid="b"), event("DTSTART:20261226T180000", title="From c4"))
        return named(url)
    listed = calendars(monkeypatch, fetch, 6, secret)
    page = cal.agenda(listed, TODAY)
    errors = [line for line in page.split("\n") if line.startswith("!")]
    assert [e[:5] for e in errors] == ["! c0:", "! c1:", "! c3:", "! c4:"]
    assert "couldn't reach it" in errors[0] and "no saved login" in errors[1] and "1 broken event " in errors[3]
    assert all(f"From c{i}" in page for i in (2, 4, 5))
    free = cal.free(listed, datetime(2026, 12, 26, 8))
    assert "Maybe free" in free and "  Free " not in free and [e in free for e in errors] == [True] * 4


def test_no_calendars_and_none_that_work(monkeypatch):
    def fetch(url):
        raise RuntimeError("offline")
    assert cal._load([], TODAY, 2) == ([], [])
    page = cal.free(calendars(monkeypatch, fetch, 3), datetime(2026, 12, 26, 8))
    assert page.count("offline") == 3 and "isn't known" in page and "ree 0" not in page


def test_reading_stays_on_the_thread_that_asked(monkeypatch):
    """The calendar library is only ever used by the thread that asked."""
    read, threads = cal.read_spans, []

    def read_spans(*args):
        threads.append(threading.current_thread())
        return read(*args)
    monkeypatch.setattr(cal, "read_spans", read_spans)
    cal._load(calendars(monkeypatch, named, 4), date(2026, 12, 26), 2)
    assert threads == [threading.current_thread()] * 4
