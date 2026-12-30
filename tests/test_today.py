"""The page for today. Every service, account and Keychain entry here is fake."""
import asyncio
import html
import itertools
import re
import sys
import threading
import time
import types
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import pytest
from rich.cells import cell_len
from test_free import at, la  # noqa: F401  la is a fixture
from test_speed import event, ics
from textual.widgets import Input, Static

from mini_terminal import cal, chat, config, mail, today, weather
from mini_terminal.app import HELP, MiniTerminal

HOME, JOBS = {"label": "home", "email": "me@example.com"}, {"label": "jobs", "email": "work@example.com"}
CITY = {"name": "Somerset, Pulaski, Kentucky", "lat": 1, "lon": 2}
FORECAST = ("Somerset, Pulaski, Kentucky\nNow 62°F, feels like 61°F, partly cloudy\n"
            "Next 24 hours: low 51°F, high 68°F\n\nTime         Temp\nSat 09 AM  60°")
NOW = datetime(2026, 12, 26, 12)
EVERYTHING = {"city": CITY, "accounts": [HOME, JOBS], "calendars": [{"label": "school"}, {"label": "family"}]}


def listed(n, sender="Sam Lee", subject=None, account=HOME, matched=0):
    return mail.Mail(account, str(n), sender, subject or f"Subject {n}", datetime.now(timezone.utc), "1", "s@example.com",
                     matched)


@pytest.fixture(autouse=True)
def nothing_real(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("a real service was asked for")
    keyring = types.ModuleType("keyring")
    keyring.get_password = keyring.set_password = blocked
    monkeypatch.setitem(sys.modules, "keyring", keyring)
    for where, name in ((mail.imaplib, "IMAP4_SSL"), (mail.smtplib, "SMTP_SSL"), (weather, "_get"), (cal, "fetch"),
                        (chat, "load")):
        monkeypatch.setattr(where, name, blocked)


# ---- the calendar part ----
def rest(monkeypatch, *files, now=NOW, labels=("school", "family")):
    def fetch(url):
        if isinstance(files[int(url)], Exception):
            raise files[int(url)]
        return files[int(url)]
    monkeypatch.setattr(config, "secret", lambda kind, label: str(labels.index(label)))
    monkeypatch.setattr(cal, "fetch", fetch)
    return today.rest_of_day({"calendars": [{"label": x} for x in labels[:len(files)]]}, now)


def test_only_what_is_left_of_today(la, monkeypatch):  # noqa: F811
    school = ics(at("20261226T100000", "20261226T120000", uid="a", title="Just over"),
                 at("20261226T113000", "20261226T123000", uid="b", title="Going on"),
                 at("20261226T140000", "20261226T150000", uid="c", title="Later"),
                 event("DTSTART:20261226T120000", uid="d", title="Starts now, no end"),
                 event("DTSTART:20261226T110000", uid="e", title="Gone, no end"),
                 at("20261227T000000", "20261227T010000", uid="f", title="Tomorrow"),
                 at("20261225T220000", "20261226T080000", uid="g", title="Last night"),
                 at("20261225T220000", "20261226T180000", uid="h", title="Since yesterday"))
    family = ics(event("DTSTART;VALUE=DATE:20261226", title="Birthday"),
                 event("DTSTART;VALUE=DATE:20261227", uid="y", title="Not yet"))
    assert rest(monkeypatch, school, family) == """\
All day  Birthday  [family]
Until 06:00 PM  Since yesterday  [school]
11:30 AM - 12:30 PM  Going on  [school]
12:00 PM - 12:00 PM  Starts now, no end  [school]
02:00 PM - 03:00 PM  Later  [school]"""


def test_a_calendar_that_fails_is_never_taken_for_an_empty_day(la, monkeypatch):  # noqa: F811
    down = RuntimeError("couldn't reach the calendar")
    assert rest(monkeypatch, ics()) == "Nothing more today"
    assert rest(monkeypatch, ics(), down) == ("! family: couldn't reach the calendar\n"
                                              "Nothing more in what could be read")
    assert rest(monkeypatch, down) == "! school: couldn't reach the calendar"
    broken = rest(monkeypatch, ics(event("DTSTART:rubbish")))
    assert "1 broken event" in broken and "Nothing more in what could be read" in broken


def test_a_secret_link_saved_as_a_name_stays_hidden(la, monkeypatch):  # noqa: F811
    link = "https://calendar.example.com/private-abc"
    for file in (ics(at("20261226T140000", "20261226T150000")), RuntimeError("down")):
        text = rest(monkeypatch, file, labels=(link,))
        assert "private" not in text and "name hidden" in text


# ---- the email part ----
@pytest.mark.parametrize("mails, errors, first", [
    ([], [], "No important or starred emails"),
    ([listed(1)], [], "1 important or starred email"),
    ([listed(n, matched=140) for n in range(25)] + [listed(1, account=JOBS, matched=3)], [],
     "143 important or starred emails"),
    ([listed(1)], ["jobs: bad login"], "! jobs: bad login\n1 important or starred email in what could be read"),
    ([], ["jobs: bad login"], "! jobs: bad login\nNo important or starred emails in what could be read"),
])
def test_how_many_emails(monkeypatch, mails, errors, first):
    monkeypatch.setattr(mail, "inbox", lambda accounts: (mails, errors))
    lines = [f"Sam Lee: {m.subject}" for m in mails[:today.NEWEST]]
    assert today.emails(EVERYTHING) == "\n".join([first, *lines])


def test_no_count_is_given_if_no_account_could_be_read(monkeypatch):
    monkeypatch.setattr(mail, "inbox", lambda accounts: ([], ["home: offline", "jobs: offline"]))
    assert today.emails(EVERYTHING) == "! home: offline\n! jobs: offline"


def test_no_email_is_marked_as_read(monkeypatch):
    asked = []

    class Box:
        def __init__(self, *args, **kwargs):
            pass

        def uid(self, *args):
            asked.append(args)
            if args[0] == "SEARCH":
                return "OK", [b"5 7"]
            return "OK", [(b"1 (UID 7 BODY[] {9}", b"From: Sam <s@example.com>\r\nSubject: Hi\r\n\r\n"), b")"]

        def __getattr__(self, name):  # connecting and hanging up; anything else would be a change
            assert name in ("login", "select", "response", "sock", "shutdown"), name
            return lambda *args: ("OK", [b"1"])

    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", Box)
    monkeypatch.setattr(config, "secret", lambda *args: "x")
    try:
        assert "Sam: Hi" in today.emails({"accounts": [HOME]})
    finally:
        mail.close()
    assert [a[0] for a in asked] == ["SEARCH", "FETCH"]
    assert re.findall(r"BODY[^\[]*\[", asked[1][2]) == ["BODY.PEEK["]


# ---- the page ----
class Services:
    """What each part gets. `gates` holds one until its Event is set."""

    def __init__(self):
        self.gates, self.fail, self.asked, self.sites = {}, {}, [], []
        self.mails = [listed(n) for n in range(1, 8)]
        self.spans = [cal.Span(datetime.now().astimezone() - timedelta(minutes=1),
                               datetime.now().astimezone() + timedelta(minutes=1), "Lab meeting", "", True)]

    def answer(self, name, value):
        self.asked.append(name)
        if gate := self.gates.get(name):
            assert gate.wait(8)
        if name in self.fail:
            raise self.fail[name]
        return value

    def hold(self, *names):
        self.gates = {name: threading.Event() for name in names}
        return self.gates


class Driver:
    def __init__(self, app, pilot):
        self.app, self.pilot = app, pilot

    page = property(lambda self: str(self.app.query_one("#text", Static).render()))
    status = property(lambda self: str(self.app.query_one("#status", Static).render()))
    title = property(lambda self: str(self.app.query_one("#title", Static).render()))
    drawn = property(lambda self: " ".join(html.unescape(re.sub(
        r"<style.*?</style>|<[^>]+>", " ", self.app.export_screenshot(), flags=re.S)).split()))

    async def type(self, line):
        self.app.query_one("#command", Input).value = line
        await self.pilot.press("enter")
        await self.pilot.pause()

    async def until(self, condition):
        end = time.monotonic() + 5
        while not condition():
            assert time.monotonic() < end, f"{self.title}\n{self.page}\n{self.status}"
            await self.pilot.pause(.01)

    async def ready(self):
        await self.until(lambda: self.title.startswith("today") and "Loading" not in self.page)


@pytest.fixture
def run(monkeypatch):
    services = Services()
    monkeypatch.setattr(weather, "forecast", lambda city: services.answer("Weather", FORECAST))
    monkeypatch.setattr(cal, "_load", lambda *args: services.answer("Calendar", ([("school", services.spans)], [])))
    monkeypatch.setattr(mail, "inbox", lambda accounts: services.answer("Gmail", (services.mails, [])))
    monkeypatch.setattr(mail, "read", lambda item: services.sites.append("read"))
    monkeypatch.setattr(chat, "load", lambda site: services.sites.append(site))

    @asynccontextmanager
    async def session(size):
        app = MiniTerminal()
        async with app.run_test(size=size) as pilot:
            try:
                yield Driver(app, pilot)
            finally:
                for gate in services.gates.values():
                    gate.set()

    def go(test, size=(80, 24), settings=EVERYTHING):
        async def inside():
            async with session(size) as d:
                await test(d)
        config.save(settings)
        asyncio.run(inside())
    go.services = services
    return go


def sections(page):
    """What each part says. Only the names of the parts are at the left edge."""
    found = {}
    for line in page.split("\n"):
        if line[:1].strip():
            found[line] = []
        elif line.strip():
            found[list(found)[-1]].append(line.strip())
    return found


@pytest.mark.parametrize("typed", ["today", "TODAY", "open today"])
def test_the_whole_page(run, typed):
    async def go(d):
        await d.type(typed)
        await d.ready()
        said = sections(d.page)
        assert list(said) == ["Weather", "Calendar", "Gmail"]
        assert said["Weather"] == ["Somerset: now 62°F, feels like 61°F, partly cloudy",
                                   "Next 24 hours: low 51°F, high 68°F"]
        assert len(said["Calendar"]) == 1 and "Lab meeting  [school]" in said["Calendar"][0]
        assert said["Gmail"] == ["7 important or starred emails", *[f"Sam Lee: Subject {n}" for n in range(1, 5)]]
    run(go)


def test_it_is_only_loaded_when_asked_for(run):
    async def go(d):
        await d.type("help")
        await d.type("today please")
        assert "type only today" in d.status
        await d.type("open weather")
        await d.until(lambda: "62" in d.page)
        assert run.services.asked == ["Weather"]
        await d.type("today")
        await d.ready()
        await d.pilot.pause(.3)
        assert sorted(run.services.asked[1:]) == ["Calendar", "Gmail", "Weather"]
    run(go)


def test_no_chat_site_is_opened_and_no_email_read(run):
    async def go(d):
        await d.type("today")
        await d.ready()
        await d.type("refresh")
        await d.ready()
        await d.type("back")
        assert not run.services.sites and not d.app.workers_dm
    run(go)


@pytest.mark.parametrize("order", list(itertools.permutations(today.PARTS)))
def test_each_part_appears_when_ready_in_its_place(run, order):
    gates = run.services.hold(*today.PARTS)

    async def go(d):
        await d.type("today")
        waiting = list(order)
        while waiting:
            said = sections(d.page)
            assert list(said) == list(today.PARTS)
            assert {part for part in said if said[part] == ["Loading..."]} == set(waiting)
            gates[waiting.pop(0)].set()
            await d.until(lambda: d.page.count("Loading...") == len(waiting))
        assert list(sections(d.page)) == list(today.PARTS)
    run(go)


@pytest.mark.parametrize("part", today.PARTS)
def test_a_part_that_fails_does_not_hide_the_others(run, part):
    run.services.fail[part] = RuntimeError("it's\nbroken\x1b[31m")

    async def go(d):
        await d.type("today")
        await d.ready()
        said = sections(d.page)
        assert said.pop(part) == ["! Couldn't load this: it's broken[31m"]
        assert len(said) == 2 and "Couldn't" not in str(said)
    run(go)


@pytest.mark.parametrize("part, setting, hint", [
    ("Weather", "city", "No city yet. Type: city Seattle"),
    ("Calendar", "calendars", "No calendars yet. Type quit, then open Mini Terminal Setup, or run: " + config.command("setup")),
    ("Gmail", "accounts", "No accounts yet. Type quit, then open Mini Terminal Setup, or run: " + config.command("setup"))])
def test_a_part_that_is_not_connected_says_so(run, part, setting, hint):
    async def go(d):
        await d.type("today")
        await d.ready()
        said = sections(d.page)
        # Without spaces: the command holds this folder's path, and a long one is broken across lines.
        assert "".join("".join(said.pop(part)).split()) == "".join(hint.split()) and part not in run.services.asked
        assert len(run.services.asked) == 2 and "yet" not in str(said)
    run(go, settings={**EVERYTHING, setting: None if setting == "city" else []})


# ---- leaving while it loads ----
@pytest.mark.parametrize("typed, title", [
    ("back", "mini terminal"), (None, "mini terminal"), ("close", "mini terminal"), ("close today", "mini terminal"),
    ("open week", "week"), ("open discord", "discord")])
def test_a_late_part_never_changes_another_page(run, monkeypatch, typed, title):
    gates = run.services.hold(*today.PARTS)
    monkeypatch.setattr(cal, "week", lambda calendars: "the week")

    async def go(d):
        closed = []
        monkeypatch.setattr(mail, "close", lambda: closed.append(True))
        await d.type("today")
        closed.clear()
        await (d.type(typed) if typed else d.pilot.press("escape"))
        assert closed  # the Gmail connection doesn't stay open
        await d.until(lambda: "Loading..." not in d.page)
        before = d.title, d.page, d.status
        assert d.title.startswith(title)
        for gate in gates.values():
            gate.set()
        for job in d.app.jobs:
            await asyncio.to_thread(job.join, 5)
        await d.pilot.pause()
        assert (d.title, d.page, d.status) == before
    run(go)


def test_refreshing_ignores_what_was_still_loading(run):
    old = run.services.hold("Gmail")["Gmail"]

    async def go(d):
        await d.type("today")
        await d.until(lambda: d.page.count("Loading...") == 1 and sum(j.is_alive() for j in d.app.jobs) == 1)
        [first] = [job for job in d.app.jobs if job.is_alive()]
        new = run.services.hold("Gmail")["Gmail"]
        await d.type("refresh")
        await d.until(lambda: run.services.asked.count("Gmail") == 2 and d.page.count("Loading...") == 1)
        old.set()
        await asyncio.to_thread(first.join, 5)
        await d.pilot.pause()
        assert sections(d.page)["Gmail"] == ["Loading..."]
        new.set()
        await d.ready()
        assert len(sections(d.page)["Gmail"]) == 5
    run(go)


def test_quitting_does_not_wait_for_it(run):
    run.services.hold(*today.PARTS)

    async def go(d):
        await d.type("today")
        started = time.monotonic()
        await d.type("quit")
        await d.until(lambda: not d.app.is_running)
        assert time.monotonic() - started < 3 and all(job.daemon for job in d.app.jobs)
    run(go)


# ---- reading it ----
HOSTILE = "Hi\x1b]0;x\x07\u202e\r\nWeather [bold]"


@pytest.mark.parametrize("hostile", [HOSTILE, HOSTILE + "x" * 300, HOSTILE + " Gmail" * 50])  # as it is, and cut
def test_private_text_is_cleaned_and_can_not_pose_as_a_part(run, hostile):
    now = datetime.now().astimezone()
    run.services.spans = [cal.Span(now - timedelta(minutes=1), now + timedelta(minutes=1), hostile, hostile, True)]
    run.services.mails = [listed(1, hostile, hostile)]

    async def go(d):
        await d.type("today")
        await d.ready()
        assert list(sections(d.page)) == list(today.PARTS)
        assert not re.search("[\x00-\x09\x0b-\x1f\x7f\u202e\x9b]", d.page)
        assert "[bold]" in d.page and len(d.page.split("\n")) < 30
    run(go, (40, 15))


@pytest.mark.parametrize("size", [(80, 24), (40, 15)])
def test_everything_can_be_read(run, size):
    now = datetime.now().astimezone()
    run.services.spans = [cal.Span(now - timedelta(minutes=1), now + timedelta(minutes=9), f"Event{n} 昼食会議 with a name",
                                   "Room 12", True) for n in range(3)]

    async def go(d):
        await d.type("today")
        await d.ready()
        page = d.app.query_one("#page")
        assert all(cell_len(line) <= page.size.width for line in d.page.split("\n"))
        seen = ""
        for _ in range(12):
            seen += d.drawn
            await d.pilot.press("pagedown")
            await d.pilot.pause()
        for word in ("Weather", "62°F", "Event0", "Event2", "Gmail", "7 important", "Subject 4"):
            assert word in seen, word
        assert page.scroll_y == page.max_scroll_y
    run(go, size)


def test_a_part_that_arrives_leaves_the_place_and_the_status_line(run):
    gate = run.services.hold("Gmail")["Gmail"]
    now = datetime.now().astimezone()
    run.services.spans = [cal.Span(now, now + timedelta(minutes=9), f"Event {n}", "", True) for n in range(9)]

    async def go(d):
        await d.type("today")
        await d.until(lambda: d.page.count("Loading...") == 1)
        await d.pilot.press("down")
        await d.type("nonsense")
        page = d.app.query_one("#page")
        assert page.scroll_y == 2 and "nonsense" in d.status
        gate.set()
        await d.ready()
        assert page.scroll_y == 2 and "nonsense" in d.status
    run(go, (40, 15))


def test_the_reader_at_the_end_is_not_moved(run):
    gate = run.services.hold("Gmail")["Gmail"]

    async def go(d):
        await d.type("today")
        await d.until(lambda: d.page.count("Loading...") == 1)
        page = d.app.query_one("#page")
        while page.scroll_y < page.max_scroll_y:  # no further, because a press at the end already changes things
            await d.pilot.press("pagedown")
            await d.pilot.pause()
        before = page.scroll_y
        assert before == page.max_scroll_y > 0
        gate.set()
        await d.ready()
        await d.pilot.pause(.1)
        assert page.max_scroll_y > before == page.scroll_y
    run(go, (40, 15))


def test_a_long_email_fits_on_one_line_and_joined_emoji_stay_whole(run):
    run.services.mails = [listed(1, "W" * 60, "W" * 90), listed(2, "👩‍👩‍👧 Family", "Photos 📷 [bold]x[/bold]")]

    async def go(d):
        await d.type("today")
        await d.ready()
        assert len(sections(d.page)["Gmail"]) == 3
        assert "👩‍👩‍👧 Family: Photos 📷 [bold]x[/bold]" in d.drawn
    run(go)


def test_the_weather_as_it_really_comes(monkeypatch):
    monkeypatch.setattr(weather, "_get", lambda *args: {
        "current": {"temperature_2m": 62, "apparent_temperature": None, "weather_code": 2},
        "hourly": {"time": ["2026-12-26T09:00"], "temperature_2m": [51], "precipitation_probability": [None],
                   "weather_code": [2], "wind_speed_10m": [3]}})
    assert today.weather_now(EVERYTHING) == ("Somerset: now 62°F, feels like -°F, partly cloudy\n"
                                             "Next 24 hours: low 51°F, high 51°F")


def test_it_is_in_the_help():
    assert "\ntoday  " in HELP
