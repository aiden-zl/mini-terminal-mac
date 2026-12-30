"""Writing a new email in the app: choosing who, checking, sending once and hearing the result. All fakes."""
import asyncio
import threading
import time
from datetime import datetime, timezone

import pytest
from test_app import message, shown
from textual.widgets import Input, Static, TextArea

from mini_terminal import config, mail
from mini_terminal.app import MiniTerminal, NewEmail, Reply

HOME, JOBS = {"label": "home", "email": "me@example.com"}, {"label": "jobs", "email": "work@example.com"}


def listed(name, address, account, uid, matched=1):
    return mail.Mail(account, uid, name, "s", datetime.now(timezone.utc), "1", address, matched)


MAILS = [listed("Sam Lee", "sam@example.com", HOME, "1", 100), listed("Sam Lee", "sam@example.com", JOBS, "2"),
         listed("Bo", "bo@example.com", JOBS, "3")]


class Driver:
    def __init__(self, app, pilot):
        self.app, self.pilot = app, pilot
        self.tried, self.gate, self.error = [], threading.Event(), None
        self.gate.set()

    def send(self, account, msg):
        self.tried.append((account["email"], str(msg["To"]), str(msg["Subject"]), msg.get_content().strip()))
        assert self.gate.wait(10)
        if self.error:
            raise self.error

    @property
    def status(self):
        return shown(self.app, "#status")

    @property
    def popups(self):
        return [n.message for n in self.app._notifications]

    @property
    def heading(self):
        return str(self.app.screen.query(Static)[0].render())

    async def until(self, condition):
        end = time.monotonic() + 5
        while not condition():
            assert time.monotonic() < end, f"timed out; popups={self.popups}"
            await self.pilot.pause(0.01)

    async def type(self, line):
        self.app.query_one(Input).value = line
        await self.pilot.press("enter")
        await self.pilot.pause()

    async def gmail(self):
        await self.type("open gmail")
        await self.until(self.app.list_showing)

    async def write(self, who, subject, text):
        await self.type(f"email {who}")
        assert isinstance(self.app.screen, NewEmail)
        self.app.screen.query_one(Input).value = subject
        self.app.screen.query_one(TextArea).text = text
        await self.pilot.press("ctrl+s")
        await self.pilot.pause()


def drive(monkeypatch, test):
    config.save({"accounts": [HOME, JOBS]})
    monkeypatch.setattr(mail, "inbox", lambda a, show: (list(MAILS), ["school: bad login"]))
    monkeypatch.setattr(mail, "read", lambda m: message())

    async def go():
        app = MiniTerminal()
        async with app.run_test(size=(100, 30)) as pilot:
            d = Driver(app, pilot)
            monkeypatch.setattr(mail, "send", d.send)
            try:
                await test(d)
            finally:
                d.gate.set()
    asyncio.run(go())


def test_nothing_is_written_until_one_person_is_clear(monkeypatch):
    async def go(d):
        await d.type("email sam")
        assert "Open gmail first" in d.status
        await d.gmail()
        assert "school: bad login" in d.status and "home: newest 1 of 100" in d.status
        for typed, says in [("email", "Who to?"), ("email zed", "No one"), ("email sam@x", "isn't an email address")]:
            await d.type(typed)
            assert says in d.status and not d.app.contacts
        await d.type("email sam")
        assert len(d.app.contacts) == 2 and not isinstance(d.app.screen, NewEmail)
        await d.type("back")
        assert not d.app.contacts and shown(d.app, "#title") == "gmail (3)"
        await d.type("1")  # a number means an email again, not a person
        await d.until(lambda: d.app.reading)
        assert not d.tried
    drive(monkeypatch, go)


def test_a_name_cannot_hide_the_address_in_the_choices(monkeypatch):
    posing = [listed("Sam bank@example.com " * 9, f"sam{n}@example.com", HOME, n) for n in "12"]
    monkeypatch.setitem(globals(), "MAILS", posing)

    async def go(d):
        await d.gmail()
        await d.type("email sam")
        rows = [str(o.prompt) for o in d.app.query_one("#list").options]
        assert len(rows) == 2
        assert all(row.startswith(f" {n}  sam{n}@example.com  from me@example.com  ") for n, row in zip("12", rows))
    drive(monkeypatch, go)


def test_the_choice_decides_who_it_goes_to_and_from(monkeypatch):
    async def go(d):
        await d.gmail()
        for number, account in (("1", "me@example.com"), ("2", "work@example.com")):
            await d.type("email sam")
            await d.type(number)
            assert d.heading == f"New email to sam@example.com, from {account}"
            await d.pilot.press(*"quit", "enter", *"hello", "ctrl+s")  # the subject isn't run as a command
            await d.until(lambda: "Sent." in d.status)
            assert d.tried[-1] == (account, "sam@example.com", "quit", "hello")
        await d.type("email new@example.com")
        assert [c.account for c in d.app.contacts] == [HOME, JOBS]
        assert len(d.tried) == 2
    drive(monkeypatch, go)


def test_an_empty_email_is_refused_and_a_missing_subject_asked_about(monkeypatch):
    async def go(d):
        await d.gmail()
        await d.write("bo", "Hi", "  ")
        assert isinstance(d.app.screen, NewEmail)
        d.app.screen.query_one(Input).value = ""
        d.app.screen.query_one(TextArea).text = "yo"
        await d.pilot.press("ctrl+s")
        await d.pilot.pause()
        assert isinstance(d.app.screen, NewEmail) and not d.tried
        await d.pilot.pause(0.6)  # a second press at once would be the same one
        await d.pilot.press("ctrl+s")
        await d.until(lambda: d.tried)
        assert d.tried == [("work@example.com", "bo@example.com", "", "yo")]
    drive(monkeypatch, go)


def test_a_draft_survives_escape(monkeypatch):
    async def go(d):
        await d.gmail()
        await d.type("email bo")
        await d.pilot.press(*"Hi", "tab", *"text", "escape")
        await d.pilot.pause()
        assert "email bo@example.com" in d.status and not d.tried
        await d.type("email bo")
        assert (d.app.screen.query_one(Input).value, d.app.screen.query_one(TextArea).text) == ("Hi", "text")
    drive(monkeypatch, go)


def test_an_email_being_sent_cannot_be_sent_again_and_quitting_warns(monkeypatch):
    async def go(d):
        await d.gmail()
        d.gate.clear()
        await d.type("email bo")
        d.app.screen.query_one(Input).value, d.app.screen.query_one(TextArea).text = "Hi", "text"
        await d.pilot.press("ctrl+s", "ctrl+s")
        await d.until(lambda: d.tried)
        await d.type("email bo")
        assert "Still sending" in d.status and not isinstance(d.app.screen, NewEmail)
        await d.type("quit")
        assert "Still sending to bo@example.com" in d.status and not d.app._exit
        d.gate.set()
        await d.until(lambda: not d.app.replying)
        assert len(d.tried) == 1 and d.status == "Email to bo@example.com: Sent." and not d.app.new_drafts
    drive(monkeypatch, go)


@pytest.mark.parametrize("error, says, keeps, unsure", [
    (None, "Sent.", False, False),
    (OSError("offline"), "NOT sent: offline. Your draft is kept. Type email bo@example.com to open it, once gmail is open.", True, False),
    (mail.MaybeSent("It may have been sent"),
     "It may have been sent. Your draft is kept. Type email bo@example.com to open it, once gmail is open.", True, True)])
def test_a_result_is_heard_while_writing_to_someone_else(monkeypatch, error, says, keeps, unsure):
    async def go(d):
        await d.gmail()
        d.gate.clear()
        d.error = error
        await d.write("bo", "Hi", "text")
        await d.until(lambda: d.tried)
        await d.type("email sam")
        await d.type("1")
        d.app.screen.query_one(TextArea).text = "other"
        d.gate.set()
        await d.until(lambda: not d.app.replying)
        dismiss = "\nPress Esc to dismiss this." if error else ""
        assert d.popups == [f"Email to bo@example.com: {says}{dismiss}"]
        assert d.app.screen.query_one(TextArea).text == "other"
        d.app.clear_notifications()
        await d.pilot.press("escape")
        await d.pilot.pause()
        await d.type("back")
        await d.type("email bo")
        assert d.app.screen.query_one(TextArea).text == ("text" if keeps else "")
        assert ("may already have been sent" in d.heading) == unsure
        assert len(d.tried) == 1
    drive(monkeypatch, go)


def test_a_result_is_not_hidden_behind_an_email_opened_from_the_same_page(monkeypatch):
    async def go(d):
        await d.gmail()
        await d.type("1")
        await d.until(lambda: d.app.reading)
        d.gate.clear()
        await d.type("reply")
        assert isinstance(d.app.screen, Reply)
        d.app.screen.query_one(TextArea).text = "yes"
        await d.pilot.press("ctrl+s")
        await d.until(lambda: d.tried)
        await d.type("email bo")
        d.gate.set()
        await d.until(lambda: not d.app.replying)
        assert len(d.popups) == 1 and d.popups[0].endswith("Sent.")
    drive(monkeypatch, go)


def test_a_reply_that_may_have_been_sent_says_so_when_reopened(monkeypatch):
    async def go(d):
        await d.gmail()
        await d.type("1")
        await d.until(lambda: d.app.reading)
        d.error = mail.MaybeSent("It may have been sent")
        await d.type("reply")
        assert "may already" not in d.heading
        d.app.screen.query_one(TextArea).text = "yes"
        await d.pilot.press("ctrl+s")
        await d.until(lambda: "may have been sent" in d.status)
        await d.type("reply")
        assert "may already have been sent" in d.heading
    drive(monkeypatch, go)
