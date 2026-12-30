"""An email reply is followed until its result is known, wherever the user goes. All fakes."""
import asyncio
import threading
import time
import types
from datetime import datetime, timezone

import pytest
from test_app import ACCOUNT, message, shown
from textual.widgets import Input, TextArea

from mini_terminal import chat, config, mail
from mini_terminal.app import MiniTerminal, Reply
from mini_terminal.dm import Chat

SAM = "Email to sam@example.com: "


class Driver:
    def __init__(self, app, pilot):
        self.app, self.pilot = app, pilot
        self.sent, self.gate, self.error = [], threading.Event(), None

    @property
    def status(self):
        return shown(self.app, "#status")

    @property
    def popups(self):
        return [n.message for n in self.app._notifications]

    def send(self, account, msg):
        self.sent.append(msg.get_content().strip())
        assert self.gate.wait(10)
        if self.error:
            raise self.error

    async def until(self, condition):
        end = time.monotonic() + 5
        while not condition():
            assert time.monotonic() < end, f"timed out; status={self.status!r} popups={self.popups}"
            await self.pilot.pause(0.01)

    async def type(self, line):
        self.app.query_one(Input).value = line
        await self.pilot.press("enter")
        await self.pilot.pause()

    async def open(self, number="1"):
        await self.type("open gmail")
        await self.until(self.app.list_showing)
        await self.type(number)
        await self.until(lambda: self.app.reading)

    async def reply(self, text):
        await self.type("reply")
        assert isinstance(self.app.screen, Reply)
        self.app.screen.query_one(TextArea).text = text
        await self.pilot.press("ctrl+s")
        await self.until(lambda: text in self.sent)

    async def finish(self):
        self.gate.set()
        await self.until(lambda: not self.app.replying)


def drive(monkeypatch, test):
    config.save({"accounts": [ACCOUNT]})
    items = [mail.Mail(ACCOUNT, uid, "Sam Lee", "Lunch?", datetime.now(timezone.utc), "1") for uid in "78"]
    monkeypatch.setattr(mail, "inbox", lambda a, show: (items, []))
    monkeypatch.setattr(mail, "read", lambda m: message())
    site = types.SimpleNamespace(chats=lambda: [Chat("1", "Ann")], open_chat=lambda c: [], messages=lambda: [],
                                 send=lambda c, t: None, leave=lambda: None, close=lambda: None)
    monkeypatch.setattr(chat, "load", lambda name: site)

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


def test_a_reply_being_sent_cannot_be_sent_again_or_replaced(monkeypatch):
    async def go(d):
        await d.open()
        await d.reply("yes")
        for _ in range(2):  # the second time after leaving and reopening the same email
            await d.type("reply")
            assert not isinstance(d.app.screen, Reply) and "Still sending" in d.status
            await d.open()
        await d.finish()
        assert d.sent == ["yes"] and d.status == f"{SAM}Sent." and not d.popups
        await d.type("reply")  # a second reply is allowed once the first is settled, and starts empty
        assert d.app.screen.query_one(TextArea).text == ""
    drive(monkeypatch, go)


def test_pressing_send_twice_sends_once(monkeypatch):
    async def go(d):
        await d.open()
        await d.type("reply")
        d.app.screen.query_one(TextArea).text = "yes"
        await d.pilot.press("ctrl+s", "ctrl+s")
        await d.until(lambda: d.sent)
        await d.finish()
        assert d.sent == ["yes"]
    drive(monkeypatch, go)


@pytest.mark.parametrize("error, says, keeps", [
    (None, "Sent.", False),
    (OSError("timed out"), "NOT sent: timed out. Your draft is kept.", True),
    (mail.MaybeSent("It may have been sent"), "It may have been sent. Your draft is kept.", True),
    (mail.PartlySent("to b@example.com, which Gmail refused"), "Not sent to b@example.com, which Gmail refused.", False)])
def test_a_result_heard_in_a_chat_names_the_email_and_leaves_the_chat_alone(monkeypatch, error, says, keeps):
    async def go(d):
        d.error = error
        await d.open()
        await d.reply("yes")
        await d.type("open discord")
        await d.until(d.app.list_showing)
        await d.type("1")
        await d.until(lambda: d.app.chat_ready)
        await d.type("dinner?")
        await d.until(lambda: "Sent to Ann" in d.status)
        await d.finish()
        assert d.status == "Sent to Ann." and d.popups == [SAM + says + ("\nPress Esc to dismiss this." if error else "")]
        assert list(d.app.drafts.values()) == (["yes"] if keeps else [])
    drive(monkeypatch, go)


def test_a_result_heard_while_another_reply_is_written_leaves_that_draft_alone(monkeypatch):
    async def go(d):
        await d.open()
        await d.reply("first")
        await d.open("2")
        await d.type("reply")
        d.app.screen.query_one(TextArea).text = "second"
        await d.finish()
        assert d.popups == [f"{SAM}Sent."] and d.app.screen.query_one(TextArea).text == "second"
        await d.pilot.press("escape")
        await d.pilot.pause()
        assert list(d.app.drafts.values()) == ["second"] and d.sent == ["first"]
    drive(monkeypatch, go)


def test_quitting_during_a_send_warns_once_for_each_send(monkeypatch):
    async def go(d):
        await d.open()
        await d.reply("yes")
        await d.type("quit")
        assert "Still sending to sam@example.com" in d.status and d.app.is_running
        await d.open("2")
        await d.reply("another")  # the first warning didn't cover this one
        await d.type("quit")
        assert "Still sending" in d.status and d.app.return_value is None and not d.app._exit
        await d.type("quit")
        assert d.app._exit
        d.gate.set()
    drive(monkeypatch, go)


def test_a_crash_says_that_a_reply_may_have_been_sent(monkeypatch):
    app = MiniTerminal()
    app.replying = {("me", "1", "7"): "sam@example.com"}
    app._exception = ValueError("private words")
    monkeypatch.setattr(app, "_close_messages_no_wait", lambda: None)
    app._fatal_error()
    text = str(app._exit_renderables[0])
    assert "sam@example.com may or may not have been sent" in text and "private" not in text
