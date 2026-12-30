import asyncio
import email
import email.policy
import subprocess
import sys
from datetime import date, datetime, timezone

import calendar_rows
import pytest
from textual.widgets import Input, OptionList, Static, TextArea

from mini_terminal import cal, config, mail, weather
from mini_terminal.app import MiniTerminal, Reply, Transcript

RAW = (b"From: Sam Lee <sam@example.com>\r\nTo: me@example.com\r\nSubject: Lunch [bold]?\r\n"
       b"Message-ID: <a@example.com>\r\nDate: Fri, 25 Dec 2026 10:00:00 -0800\r\n"
       b"Content-Type: text/html\r\n\r\n<p>Free <b>Thursday</b>?</p>\x1b[31m")
ACCOUNT = {"label": "school", "email": "me@example.com"}


def message():
    return email.message_from_bytes(RAW, policy=email.policy.default)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MINI_TERMINAL_HOME", str(tmp_path))


def shown(app, selector="#text"):
    return str(app.query_one(selector, Static).render())


async def jobs_done(app):
    for job in app.jobs:
        await asyncio.to_thread(job.join, 10)


async def command(app, pilot, line):
    app.query_one(Input).value = line
    await pilot.press("enter")
    await jobs_done(app)
    await pilot.pause()


def test_gmail_read_reply_and_close(monkeypatch):
    config.save({"accounts": [ACCOUNT]})
    item = mail.Mail(ACCOUNT, "7", "Sam Lee", "Lunch [bold]?", datetime.now(timezone.utc))
    monkeypatch.setattr(mail, "inbox", lambda a, show: ([item, item], ["jobs: bad login"]))
    monkeypatch.setattr(mail, "read", lambda m: message())
    sent = []
    monkeypatch.setattr(mail, "send", lambda a, m: sent.append(m))

    async def go():
        app = MiniTerminal()
        async with app.run_test(size=(100, 30)) as pilot:
            await command(app, pilot, "load gmail")
            assert app.query_one(OptionList).option_count == 2
            assert "jobs: bad login" in shown(app, "#status")
            await pilot.press("down")
            assert app.query_one(OptionList).highlighted == 1
            await command(app, pilot, "2")
            assert "Thursday" in shown(app) and "\x1b" not in shown(app)

            await command(app, pilot, "reply")
            assert isinstance(app.screen, Reply)
            await pilot.press("y", "e", "s", "enter", "o", "k", "up", "escape")
            await pilot.pause()
            assert not sent and "Not sent" in shown(app, "#status")

            await command(app, pilot, "reply")
            assert app.screen.query_one(TextArea).text == "yes\nok"
            await pilot.press("ctrl+s")
            await pilot.pause()
            await jobs_done(app)
            await pilot.pause()
            assert len(sent) == 1 and sent[0]["To"] == "Sam Lee <sam@example.com>"
            assert "Sent." in shown(app, "#status")

            await command(app, pilot, "back")
            assert app.list_showing()
            await command(app, pilot, "close gmail")
            assert app.opened is None
    asyncio.run(go())


def test_late_result_does_not_reopen_closed_app():
    async def go():
        app = MiniTerminal()
        async with app.run_test() as pilot:
            old = app.ticket
            app.go_home()
            await asyncio.to_thread(app.finish, old, app.show, "weather", "stale")
            await pilot.pause()
            assert "stale" not in shown(app)
    asyncio.run(go())


def test_unconfigured_apps_explain_themselves():
    async def go():
        app = MiniTerminal()
        async with app.run_test() as pilot:
            for name, hint in [("weather", "city Seattle"), ("gmail", "mt setup"),
                               ("calendar", "mt setup")]:
                await command(app, pilot, f"open {name}")
                assert hint in shown(app)
            await command(app, pilot, "nonsense")
            assert "don't know" in shown(app, "#status")
    asyncio.run(go())


def test_reply_threads_correctly():
    msg = mail.build_reply(ACCOUNT, message(), "yes")
    assert msg["Subject"] == "Re: Lunch [bold]?"
    assert msg["In-Reply-To"] == msg["References"] == "<a@example.com>"


def test_mail_list_parses_imap(monkeypatch):
    class Box:
        def __init__(self, *a, **k): pass
        def login(self, *a): pass
        def select(self, *a): return "OK", [b"1"]
        def logout(self): pass
        def uid(self, cmd, *args):
            if cmd == "SEARCH":
                return "OK", [b"5 7"]
            return "OK", [(b"1 (UID 5 BODY[] {9}", RAW), b")", (b"2 (UID 7 BODY[] {9}", RAW), b")"]
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", Box)
    monkeypatch.setattr(config, "secret", lambda *a: "x")
    mails, errors = mail.inbox([ACCOUNT])
    assert not errors and [m.uid for m in mails] == ["5", "7"] and mails[0].sender == "Sam Lee"


def test_calendar_recurring_and_all_day():
    ics = b"\r\n".join([
        b"BEGIN:VCALENDAR", b"VERSION:2.0", b"PRODID:x",
        b"BEGIN:VEVENT", b"UID:1", b"SUMMARY:Standup", b"DTSTART:20261201T093000",
        b"DTEND:20261201T100000", b"RRULE:FREQ=DAILY", b"EXDATE:20261227T093000", b"END:VEVENT",
        b"BEGIN:VEVENT", b"UID:2", b"SUMMARY:Holiday", b"DTSTART;VALUE=DATE:20261227",
        b"DTEND;VALUE=DATE:20261228", b"END:VEVENT", b"END:VCALENDAR", b""])
    today = date(2026, 12, 26)
    text = cal.render(calendar_rows.events(ics, "school", today), [], today)
    first, second = text.split("Tomorrow")
    assert "09:30 AM - 10:00 AM  Standup" in first and "Holiday" not in first
    assert "Holiday" in second and "Standup" not in second


def test_weather_renders_missing_rain_chance():
    data = {"current": {"temperature_2m": 60, "apparent_temperature": 58, "weather_code": 0},
            "hourly": {"time": ["2026-12-26T21:00"], "temperature_2m": [60],
                       "precipitation_probability": [None], "weather_code": [61],
                       "wind_speed_10m": [5]}}
    assert "Light rain" in weather.render({"name": "X"}, data)


def test_startup_does_not_load_slow_libraries():
    slow = "{'httpx', 'icalendar', 'recurring_ical_events', 'keyring', 'html2text'}"
    code = f"import sys, mini_terminal.cli, mini_terminal.app; print(sorted({slow} & set(sys.modules)))"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"


def test_choosing_a_city_keeps_changes_made_elsewhere(monkeypatch):
    """`mt disconnect` may run in another window while the app is open."""
    city = {"name": "Boston", "lat": 1, "lon": 2}
    config.save({"accounts": [ACCOUNT]})
    monkeypatch.setattr(weather, "find_city", lambda name: city)
    monkeypatch.setattr(weather, "forecast", lambda c: f"weather for {c['name']}")

    async def go():
        app = MiniTerminal()
        async with app.run_test() as pilot:
            config.save({"accounts": [], "calendars": [{"label": "new"}]})
            await command(app, pilot, "city Boston")
            await jobs_done(app)
            await pilot.pause()
            assert "weather for Boston" in shown(app)
            await command(app, pilot, "open gmail")
            assert "No accounts yet" in shown(app)
    asyncio.run(go())
    assert config.load() == {"city": city, "accounts": [], "calendars": [{"label": "new"}]}


def test_choosing_a_city_never_replaces_damaged_settings(monkeypatch):
    monkeypatch.setattr(weather, "find_city", lambda name: {"name": "Boston", "lat": 1, "lon": 2})

    async def go():
        app = MiniTerminal()
        async with app.run_test() as pilot:
            config.path().write_text("{")
            await command(app, pilot, "city Boston")
            assert "city wasn't saved" in shown(app, "#status") and "damaged" in shown(app, "#status")
    asyncio.run(go())
    assert config.path().read_text() == "{"


def test_a_city_that_cannot_be_saved_does_not_close_the_app(monkeypatch):
    config.save({"accounts": [ACCOUNT]})
    monkeypatch.setattr(weather, "find_city", lambda name: {"name": "Boston", "lat": 1, "lon": 2})

    def fail(cfg):
        raise PermissionError("not allowed")

    async def go():
        app = MiniTerminal()
        async with app.run_test() as pilot:
            monkeypatch.setattr(config, "save", fail)
            await command(app, pilot, "city Boston")
            assert shown(app, "#status") == "Your city wasn't saved: not allowed" and app.is_running
            assert app.cfg["accounts"] == [ACCOUNT] and not app.cfg["city"]
    asyncio.run(go())


def test_a_page_starts_at_its_top_and_a_short_chat_is_not_pushed_down(monkeypatch):
    async def go():
        app = MiniTerminal()
        async with app.run_test(size=(60, 20)) as pilot:
            page = app.query_one("#page")
            for lines in (3, 60, 3):
                body = Transcript("\n".join(f"line {i}" for i in range(lines)))
                app.query_one("#text").update(body)
                page.scroll_end(animate=False)
                await pilot.pause()
                await pilot.pause()
                assert page.scroll_y == page.max_scroll_y and (lines == 60) == (page.scroll_y > 0)
                app.show("gmail", "\n".join(f"line {i}" for i in range(60)))
                await pilot.pause()
                await pilot.resize_terminal(50, 18)
                await pilot.pause()
                assert page.scroll_y == 0 < page.max_scroll_y
    asyncio.run(go())


def test_a_long_link_is_never_cut():
    async def go():
        app = MiniTerminal()
        async with app.run_test(size=(80, 24)) as pilot:
            text = app.query_one("#text")
            for wrapped in (Transcript, str):
                text.update(wrapped("Sam\n    https://example.com/" + "x" * 200 + "END"))
                await pilot.pause()
                await pilot.pause()
                assert "END" in "".join(text.render_line(y).text for y in range(text.size.height))


@pytest.mark.parametrize("error, says, keeps_draft", [
    (mail.MaybeSent("It may have been sent"), "It may have been sent. Your draft is kept.", True),
    (mail.PartlySent("to b@example.com. The others did get it"), "Not sent to b@example.com.", False),
    (OSError("offline"), "NOT sent: offline.", True)])
def test_each_way_an_email_can_fail_is_told_apart(monkeypatch, error, says, keeps_draft):
    config.save({"accounts": [ACCOUNT]})
    item = mail.Mail(ACCOUNT, "7", "Sam Lee", "Lunch?", datetime.now(timezone.utc), "1")
    monkeypatch.setattr(mail, "inbox", lambda a, show: ([item], []))
    monkeypatch.setattr(mail, "read", lambda m: message())
    closed = []
    monkeypatch.setattr(mail, "close", lambda: closed.append(app.opened))

    def fail(*args):
        raise error
    monkeypatch.setattr(mail, "send", fail)
    app = MiniTerminal()

    async def go():
        async with app.run_test(size=(100, 30)) as pilot:
            for line in ("open gmail", "1", "reply"):
                await command(app, pilot, line)
            await pilot.press("o", "k", "ctrl+s")
            await pilot.pause()
            await jobs_done(app)
            await pilot.pause()
            status = shown(app, "#status")
            assert says in status and ("NOT sent" in status) == isinstance(error, OSError)
            assert bool(app.drafts) == keeps_draft
            closed.clear()
            await command(app, pilot, "close")
            assert closed == ["gmail"]
    asyncio.run(go())


def test_every_calendar_view_opens(monkeypatch):
    config.save({"calendars": [{"label": "home"}]})
    for view in ("agenda", "week", "free"):
        monkeypatch.setattr(cal, view, lambda calendars, view=view: f"{view} of {calendars[0]['label']}")

    async def go():
        app = MiniTerminal()
        async with app.run_test() as pilot:
            for typed, view in (("calendar", "agenda"), ("week", "week"), ("free", "free")):
                await command(app, pilot, f"open {typed}")
                assert shown(app) == f"{view} of home"
                assert shown(app, "#title") == typed
            await command(app, pilot, "close")
            app.cfg["calendars"] = []
            for typed in ("calendar", "week", "free"):
                await command(app, pilot, f"open {typed}")
                assert "No calendars yet" in shown(app)
    asyncio.run(go())
