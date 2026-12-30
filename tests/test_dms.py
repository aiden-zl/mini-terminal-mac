import asyncio
import html
import re
import sys
import threading
import time
import types
from contextlib import asynccontextmanager

import pytest
from textual import events
from textual.widgets import Input, OptionList, Static

from mini_terminal import app as app_module
from mini_terminal import chat, front, mail
from mini_terminal.app import MiniTerminal
from mini_terminal.dm import Chat, ChatList, Message, NotSent, NotSignedIn

SARAH, SAM, SARAH_K = Chat("1", "Sarah Lee", "see you", True), Chat("2", "Sam [b]\x1b[31m"), Chat("3", "Sarah Kim")


class Fake:
    """Records every call. `fail` maps a method to an error, `gates` to an Event it waits for."""

    def __init__(self):
        self.calls, self.threads, self.sent = [], set(), []
        self.fail, self.gates = {}, {}
        self.page = [Message("Sarah", "hello")]
        self.list = [SARAH, SAM, SARAH_K]
        self.old, self.endless = [], False

    def note(self, name, *args):
        self.threads.add(threading.get_ident())
        self.calls.append((name, *args))
        if name in self.gates:
            assert self.gates[name].wait(5)
        if name in self.fail:
            raise self.fail[name]

    def count(self, name):
        return sum(c[0] == name for c in self.calls)

    def chats(self):
        self.note("chats")
        return self.list

    def older(self, wanted=None):
        self.note("older", bool(wanted))
        self.list = ChatList([*self.list, *self.old])
        self.list.older = self.endless
        return self.list

    def open_chat(self, item):
        self.note("open_chat", item.id)
        return list(self.page)

    def messages(self):
        self.note("messages")
        return list(self.page)

    def send(self, item, text):
        self.sent.append((item.id, text))
        self.note("send", item.id, text)

    def leave(self):
        self.note("leave")

    def show(self):
        self.note("show")

    def close(self):
        self.note("close")


@pytest.fixture
def fake(monkeypatch):
    """One fake stands in for every site, through the app's real loader."""
    backend = Fake()

    def make():
        backend.note("start")
        return backend
    monkeypatch.setitem(sys.modules, "mini_terminal.instagram", types.SimpleNamespace(Instagram=make))
    monkeypatch.setitem(sys.modules, "mini_terminal.discord_dm", types.SimpleNamespace(Discord=make))
    monkeypatch.setitem(sys.modules, "mini_terminal.linkedin", types.SimpleNamespace(LinkedIn=make))
    monkeypatch.setattr(app_module, "POLL_SECONDS", 0.02)
    return backend


class Driver:
    def __init__(self, app, pilot):
        self.app, self.pilot = app, pilot

    @property
    def box(self):
        return self.app.query_one(Input)

    @property
    def text(self):
        return str(self.app.query_one("#text", Static).render())

    @property
    def status(self):
        return str(self.app.query_one("#status", Static).render())

    async def type(self, line):
        self.box.value = line
        await self.pilot.press("enter")
        await self.pilot.pause()

    async def until(self, condition):
        end = time.monotonic() + 5
        while not condition():
            assert time.monotonic() < end, f"timed out; status={self.status!r} text={self.text!r}"
            await self.pilot.pause(0.01)

    async def list(self, site="instagram"):
        await self.type(f"open {site}")
        await self.until(self.app.list_showing)

    async def open(self, line="1"):
        await self.type(line)
        await self.until(lambda: self.app.chat_ready)


def drive(test):
    @asynccontextmanager
    async def running():
        app = MiniTerminal()
        async with app.run_test(size=(100, 30)) as pilot:
            yield Driver(app, pilot)

    async def go():
        async with running() as d:
            await test(d)
    asyncio.run(go())


def test_missing_backend_says_not_connected():
    async def go(d):
        for site in ("instagram", "discord"):
            await d.type(f"open {site}")
            await d.until(lambda: f"{site.capitalize()} DMs aren't connected yet" in d.text)
    drive(go)


def test_missing_library_is_not_called_not_connected(monkeypatch, tmp_path):
    (tmp_path / "needs_lib.py").write_text("import surely_not_installed\n")
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.setitem(chat.BACKENDS, "instagram", ("needs_lib", "X"))

    async def go(d):
        await d.type("open instagram")
        await d.until(lambda: "surely_not_installed" in d.text)
    drive(go)


def test_list_open_send_back_close_all_on_one_thread(fake):
    async def go(d):
        assert not fake.calls  # nothing loads until asked
        await d.list()
        assert d.app.query_one(OptionList).option_count == 3
        rows = [str(d.app.query_one(OptionList).get_option_at_index(i).prompt) for i in range(3)]
        assert "*" in rows[0] and "*" not in rows[1] and "Sam [b]" in rows[1] and "\x1b" not in rows[1]
        await d.pilot.press("down", "enter")
        await d.until(lambda: d.app.chat_ready)
        assert ("open_chat", "2") in fake.calls and "hello" in d.text
        await d.type("  quit [b]now[/b] ")  # plain words are a message, even command words
        await d.until(lambda: "Sent to Sam" in d.status)
        assert fake.sent == [("2", "quit [b]now[/b]")] and d.box.value == ""
        await d.type("")
        await d.type("3")
        await d.until(lambda: len(fake.sent) == 2)
        await d.until(lambda: not d.app.sending)
        await d.type("/BACK")
        assert d.app.list_showing()
        await d.open("open 1")
        await d.pilot.press("escape")
        assert d.app.list_showing()
        assert "*" not in str(d.app.query_one(OptionList).get_option_at_index(0).prompt)
        await d.open("3")
        await d.type("/close")
        await d.until(lambda: fake.count("close") == 1)
        assert d.app.opened is None
        await d.type("open weather")  # normal commands are back
        assert "Which city" in d.text
    drive(go)
    assert fake.count("start") == fake.count("chats") == 1
    assert len(fake.threads) == 1 and threading.get_ident() not in fake.threads


@pytest.mark.parametrize("line", ["/", "/bakc", "/back now", "//hi", "/ hi", "/shrug", " /nope"])
def test_unknown_slash_command_is_never_sent(fake, line):
    async def go(d):
        await d.list()
        await d.open()
        await d.type(line)
        assert "Not sent" in d.status and d.box.value == line
        await d.pilot.pause(0.05)
    drive(go)
    assert not fake.sent


def test_open_by_name_never_guesses(fake):
    async def go(d):
        await d.type("open dm with sarah")
        assert "Open discord, instagram or linkedin first" in d.status
        await d.list()
        await d.type("open dm with SARAH")
        assert d.app.query_one(OptionList).option_count == 2 and "2 chats match" in d.status
        assert not fake.count("open_chat")
        await d.type("9")
        assert "1 to 2" in d.status
        await d.open("2")  # numbers follow the list on screen
        assert fake.calls.count(("open_chat", "3")) == 1
        await d.type("/back")
        assert d.app.query_one(OptionList).option_count == 3
        await d.type("open dm with arah")  # not the start of a word
        assert "No chat" in d.status
        await d.type("open dm with sarah k")  # the only match, but it could be a group
        assert "Found" in d.status and d.app.query_one(OptionList).option_count == 1
        assert fake.count("open_chat") == 1
        await d.open("open dm with SARAH KIM")  # the whole name
        assert fake.count("open_chat") == 2
    drive(go)


DL, OTHER_DL = Chat("1", "dl", group=False), Chat("2", "DL Smith", group=False)
CLUB, TRIO = Chat("3", "Book Club", group=True), Chat("4", "ann, dl, sam", group=True)
UNKNOWN = Chat("5", "dl and sam")  # the site doesn't say whether it is a group


@pytest.mark.parametrize("chats, typed, opened", [
    ([TRIO, DL], "dm dl", "1"), ([TRIO, DL], "DM with DL", "1"), ([TRIO, DL], "open dm with dl", "1"),
    ([TRIO, OTHER_DL], "dm dl", "2"),  # the only person among the matches
    ([OTHER_DL, DL, UNKNOWN], "dm dl", "1"),  # exactly that name
    ([OTHER_DL, Chat("6", "dl jones", group=False), TRIO], "dm dl", None),  # two people
    ([TRIO, OTHER_DL, UNKNOWN], "dm dl", None),  # one may be a person too
    ([TRIO], "dm dl", None), ([UNKNOWN], "dm dl", None),  # only part of a group's name, or of what may be one
    ([CLUB, DL], 'dm "Book Club"', "3"), ([CLUB, DL], "dm book club", "3"), ([CLUB, DL], "dm “book club”", "3"),
    ([CLUB, DL], "dm book", None), ([UNKNOWN], "dm 'DL and Sam'", "5"),
    ([Chat("7", "dl", group=True), DL], "dm dl", None),  # the same name twice
    ([Chat("8", '"dl"', group=False), DL], 'dm "dl"', "8")])
def test_dm_opens_the_one_chat_it_can_mean(fake, chats, typed, opened):
    async def go(d):
        fake.list = [*chats, SAM]
        await d.list("discord")
        await d.type(typed)
        if opened:
            await d.until(lambda: d.app.chat_ready)
        else:
            assert "or type back for all" in d.status and d.app.list_showing() and len(d.app.chats) < len(fake.list)
        await d.pilot.pause(.05)
        assert [c[1] for c in fake.calls if c[0] == "open_chat"] == [opened] * bool(opened)
    drive(go)


@pytest.mark.parametrize("typed, says", [("dm", "Who with?"), ("dm  ", "Who with?"), ('dm ""', "No chat"),
                                         ("dm bob", "No chat listed here matches")])
def test_dm_without_a_match_opens_nothing(fake, typed, says):
    async def go(d):
        await d.list()
        await d.type(typed)
        assert says in d.status and not fake.count("open_chat")
    drive(go)


def test_in_a_chat_dm_is_a_message_and_slash_dm_changes_chats(fake):
    fake.list = [DL, OTHER_DL, CLUB]

    async def go(d):
        await d.list("discord")
        await d.open("dm book club")
        await d.type("dm dl")
        await d.until(lambda: fake.sent == [("3", "dm dl")] and not d.app.sending)
        await d.type("/dm nobody")
        assert "No chat" in d.status and d.app.chat == CLUB and not d.box.value
        await d.type("/dm")
        assert "Who with?" in d.status and d.app.chat == CLUB
        await d.type("/dm DL")
        await d.type("quick")  # before it has opened, or after: never to the club
        await d.until(lambda: d.app.chat_ready and d.app.chat == DL)
        await d.type("/dm d")  # two people
        assert "2 chats match" in d.status and d.app.chat is None
        await d.pilot.pause(.05)
    drive(go)
    assert set(fake.sent) <= {("3", "dm dl"), ("1", "quick")}


def test_show_brings_up_the_window_and_sends_nothing(fake):
    async def go(d):
        await d.type("show")
        assert "Open one of those first" in d.status and not fake.calls
        await d.list("discord")
        await d.type("show")
        await d.until(lambda: "Cmd+H" in d.status)
        await d.open()
        await d.type("/show")
        await d.until(lambda: "Cmd+H" in d.status)
        assert fake.count("show") == 2 and d.app.chat_ready
        fake.fail["show"] = RuntimeError("Click the other Chrome in the Dock instead.")
        await d.type("/show")
        await d.until(lambda: "in the Dock" in d.status)
    drive(go)
    assert not fake.sent


def test_show_works_when_a_box_on_the_page_stops_the_chat(fake):
    fake.fail["open_chat"] = RuntimeError("Discord is showing a box. To see its hidden window, type show, or /show in a chat.")

    async def go(d):
        await d.list("discord")
        await d.type("1")
        await d.until(lambda: d.app.problem)
        await d.type("show")
        assert "type /show" in d.status and not fake.count("show")
        await d.type("/show")
        await d.until(lambda: "Cmd+H" in d.status)
    drive(go)
    assert not fake.sent


def test_new_messages_show_only_while_the_chat_is_open(fake):
    async def go(d):
        await d.list()
        await d.pilot.pause(0.1)
        assert fake.count("messages") == 0
        await d.open()
        fake.page.append(Message("Sarah\nYou", "new\x1b[2J [red]one\nYou: fake", when="now"))
        await d.until(lambda: "new" in d.text)
        assert "\x1b" not in d.text and "[red]one\n    You: fake" in d.text and "Sarah You  now" in d.text
        for leave in ("/back", "/close", "/refresh"):
            if d.app.opened is None:
                await d.list()
            if not d.app.chat:
                await d.open()
            fake.gates["open_chat"] = threading.Event()
            await d.type(leave)
            await d.pilot.pause(0.05)
            before = fake.count("messages")
            await d.pilot.pause(0.15)
            assert fake.count("messages") == before, leave
            fake.gates.pop("open_chat").set()
        await d.until(lambda: d.app.chat_ready)
        before = fake.count("messages")
        await d.until(lambda: fake.count("messages") > before + 1)  # refresh starts it again
    drive(go)


def test_polls_do_not_pile_up_or_run_late(fake):
    async def go(d):
        await d.list()
        gate = fake.gates["messages"] = threading.Event()
        await d.open()
        await d.until(lambda: fake.count("messages") == 1)
        await d.pilot.pause(0.2)
        await d.type("/back")
        gate.set()
        await d.pilot.pause(0.1)
        assert fake.count("messages") == 1 and d.app.list_showing()
    drive(go)


def test_scroll_position_survives_new_messages(fake):
    fake.page = [Message("Sarah", f"line {i}") for i in range(60)]

    async def go(d):
        await d.list()
        await d.open()
        page = d.app.query_one("#page")
        await d.until(lambda: page.max_scroll_y > 0 and page.is_vertical_scroll_end)
        fake.page.append(Message("Sarah", "at the end"))
        await d.until(lambda: "at the end" in d.text)
        await d.until(lambda: page.is_vertical_scroll_end)
        await d.pilot.press("pageup")
        await d.pilot.pause()
        where = page.scroll_y
        fake.page.append(Message("Sarah", "while reading"))
        await d.until(lambda: "while reading" in d.text)
        await d.pilot.pause(0.05)
        assert page.scroll_y == where and not page.is_vertical_scroll_end
    drive(go)


@pytest.mark.parametrize("fails", [False, True])
def test_leaving_during_a_send_never_redirects_it(fake, fails):
    async def go(d):
        await d.list()
        await d.open()
        gate = fake.gates["send"] = threading.Event()
        if fails:
            fake.fail["send"] = RuntimeError("no idea")
        await d.type("for sarah")
        await d.until(lambda: fake.sent)
        await d.type("second")  # waits in the input
        assert "still sending" in d.status and d.box.value == "second"
        await d.pilot.press("escape")
        assert d.box.value == ""
        await d.type("2")
        await d.type("for sam")  # not open yet
        assert "still opening" in d.status and d.box.value == "for sam"
        gate.set()
        await d.until(lambda: d.app.chat_ready)
        assert fake.sent == [("1", "for sarah")] and d.box.value == "for sam"
        assert "for sarah" not in d.text
        names = [c[:2] for c in fake.calls if c[0] in ("send", "open_chat")]
        assert names == [("open_chat", "1"), ("send", "1"), ("open_chat", "2")]
        if fails:
            assert any("Not confirmed" in n.message and "Sarah Lee" in n.message for n in d.app._notifications)
        await d.type("/back")
        await d.open("1")
        assert d.box.value == "second"
        assert ("Not confirmed as sent\n    for sarah" in d.text) == fails
        await d.pilot.pause(0.1)
        assert len(fake.sent) == 1
    drive(go)


def test_failed_send_keeps_the_text_and_does_not_retry(fake):
    async def go(d):
        await d.list()
        await d.open()
        fake.fail["send"] = RuntimeError("timed out")
        await d.type("hi there")
        await d.until(lambda: "Not confirmed" in d.status)
        assert d.box.value == "hi there" and "Not confirmed as sent\n    hi there" in d.text
        polls = fake.count("messages")
        await d.until(lambda: fake.count("messages") > polls + 3)
        await d.type("/refresh")
        await d.until(lambda: d.app.chat_ready)
        await d.type("/back")
        await d.open("1")
        assert len(fake.sent) == 1
        fake.fail.clear()
        await d.type("hi there")  # it may have been sent, so the first Enter only warns
        assert "Not sent again" in d.status and len(fake.sent) == 1
        await d.pilot.pause(0.6)
        await d.type("hi there")  # the user decides to send it again
        await d.until(lambda: "Sent to Sarah" in d.status)
        assert len(fake.sent) == 2 and "Not confirmed" not in d.text
    drive(go)


def test_send_failing_after_the_app_is_closed_is_still_reported(fake):
    async def go(d):
        await d.list()
        await d.open()
        gate = fake.gates["send"] = threading.Event()
        fake.fail["send"] = RuntimeError("lost")
        await d.type("hello?")
        await d.type("/close")
        await d.type("open weather")
        gate.set()
        await d.until(lambda: "Not confirmed" in d.status)
        assert "Sarah Lee" in d.status and d.box.value == "" and "Which city" in d.text
        await d.until(lambda: fake.count("close"))
        await d.list("instagram")
        await d.open("1")
        assert d.box.value == "hello?" and "may already have been sent" in d.status
    drive(go)
    assert len(fake.sent) == 1


@pytest.mark.parametrize("where", ["start", "chats", "open_chat", "messages", "send"])
@pytest.mark.parametrize("site", ["instagram", "discord", "linkedin"])
def test_sign_in_needed_stops_everything(fake, where, site):
    fake.fail[where] = NotSignedIn("Security [check]")

    async def go(d):
        await d.type(f"open {site}")
        if where not in ("start", "chats"):
            await d.until(d.app.list_showing)
            await d.type("1")
        if where == "send":
            await d.until(lambda: d.app.chat_ready)
            await d.type("hi")
        await d.until(lambda: f"mt login {site}" in " ".join(d.text.split()))
        assert "Security [check]" in d.text
        if d.app.chat:  # its page stays, so that what is being typed can't become a command
            await d.type("quit")
            assert "Not sent" in d.status and not d.app._exit
            assert where != "send" or "! Not confirmed as sent\n    hi" in d.text
            d.app.action_back()
        assert "Security [check]" in d.text and not d.app.chat
        before = list(fake.calls)
        assert where == "start" or before[-1] == ("close",)
        await d.pilot.pause(0.1)
        await d.type("hello")
        await d.type("back")
        assert fake.calls == before and fake.count(where) == 1
        if where == "send":
            fake.fail.clear()
            await d.list(site)
            await d.open("1")
            assert d.box.value == "quit" and "! Not confirmed as sent\n    hi" in d.text
    drive(go)
    assert len(fake.sent) == (where == "send")


def test_jobs_queued_before_a_sign_in_request_never_reach_the_site(fake):
    gate = fake.gates["chats"] = threading.Event()
    fake.fail["chats"] = NotSignedIn("login")

    async def go(d):
        await d.type("open instagram")
        await d.until(lambda: fake.count("chats"))
        await d.type("refresh")
        gate.set()
        await d.until(lambda: "mt login" in " ".join(d.text.split()))
        await d.pilot.pause(0.05)
        assert fake.count("start") == fake.count("chats") == 1
    drive(go)


def test_ordinary_failures_do_not_loop(fake):
    async def go(d):
        fake.fail["chats"] = RuntimeError("page\nbroke")
        await d.type("open instagram")
        await d.until(lambda: "page broke" in d.text)
        fake.fail = {"open_chat": RuntimeError("no such chat")}
        await d.type("refresh")
        await d.until(d.app.list_showing)
        await d.type("1")
        await d.until(lambda: "no such chat" in d.text)
        await d.type("/back")
        assert d.app.list_showing() and d.app.chat is None
        fake.fail = {"messages": RuntimeError("gone")}
        await d.open()
        await d.until(lambda: "/refresh" in d.status and "gone" in d.status)
        await d.pilot.pause(0.1)
        assert fake.count("messages") == 1
    drive(go)


def test_switching_apps_closes_the_site(fake, monkeypatch):
    monkeypatch.setattr(mail, "inbox", lambda a, show: ([], []))

    async def go(d):
        await d.list()
        await d.type("open gmail")
        await d.until(lambda: fake.count("close") == 1)
        await d.list("discord")
        assert fake.count("start") == 2
        await d.type("refresh")
        await d.until(d.app.list_showing)
        assert fake.count("start") == 2 and fake.count("chats") == 3
    drive(go)


def test_quit_warns_about_a_pending_send_then_closes(fake):
    async def go(d):
        await d.list()
        await d.open()
        gate = fake.gates["send"] = threading.Event()
        await d.type("bye")
        await d.until(lambda: fake.sent)
        await d.type("/quit")
        assert "Still sending to Sarah Lee" in d.status and d.app.is_running
        await d.pilot.press("ctrl+q")
        gate.set()
    drive(go)
    assert fake.calls[-1] == ("close",) and fake.count("close") == 1 and len(fake.sent) == 1


def test_work_still_queued_when_the_user_moves_on(fake):
    """The send keeps its chat; an abandoned open never reaches the site; polls don't queue up."""
    async def go(d):
        await d.list()
        gate = fake.gates["messages"] = threading.Event()
        await d.open("1")
        await d.until(lambda: fake.count("messages") == 1)
        await d.pilot.pause(0.1)
        assert d.app.workers_dm["instagram"].jobs.qsize() == 0
        await d.type("for sarah")  # queued behind the blocked poll
        await d.type("/back")
        await d.type("3")
        await d.type("/back")
        await d.type("2")
        assert not fake.sent
        gate.set()
        await d.until(lambda: d.app.chat_ready)
        assert d.app.chat is SAM and fake.sent == [("1", "for sarah")]
        assert [c[1] for c in fake.calls if c[0] == "open_chat"] == ["1", "2"]
    drive(go)


def test_leaving_a_chat_stops_its_timer(fake):
    async def go(d):
        ticks = []
        d.app.poll = lambda: ticks.append(1)
        await d.list()
        await d.open()
        await d.until(lambda: ticks)
        await d.type("/back")
        before = len(ticks)
        await d.pilot.pause(0.15)
        assert len(ticks) == before
    drive(go)


def test_sign_in_request_is_reported_after_leaving_the_site(fake):
    fake.fail["chats"] = NotSignedIn("login")
    gate = fake.gates["chats"] = threading.Event()

    async def go(d):
        await d.type("open instagram")
        await d.until(lambda: fake.count("chats"))
        await d.type("open weather")
        gate.set()
        await d.until(lambda: any("mt login instagram" in n.message for n in d.app._notifications))
        assert "Which city" in d.text and fake.count("chats") == 1
    drive(go)


def test_a_refresh_queued_behind_a_refused_send_does_not_hide_the_warning(fake):
    async def go(d):
        await d.list()
        await d.open()
        gate = fake.gates["send"] = threading.Event()
        fake.fail["send"] = NotSignedIn("login")
        await d.type("hi")
        await d.until(lambda: fake.sent and d.app.poll_ticket == d.app.ticket)  # a poll is queued
        gate.set()
        await d.until(lambda: "mt login" in " ".join(d.text.split()))
        await d.pilot.pause(0.2)
        assert "Not confirmed" in d.status
    drive(go)


def test_text_that_was_not_sent_is_never_lost(fake):
    async def go(d):
        await d.list()
        await d.open()
        for leave in (False, True):
            gate = fake.gates["send"] = threading.Event()
            fake.fail["send"] = NotSent("The box was busy.")
            await d.type("first")
            await d.type("second")  # waits in the input
            if leave:
                await d.pilot.press("escape")
            gate.set()
            await d.until(lambda: "Not sent to Sarah Lee: The box was busy. Your message was: first" in d.status)
            assert "Not confirmed" not in d.text and d.box.value == ("" if leave else "second")
        await d.open("1")
        assert d.box.value == "second"
    drive(go)


def test_leaving_a_chat_leaves_it_on_the_site_after_a_queued_send(fake):
    async def go(d):
        await d.list()
        await d.open()
        gate = fake.gates["send"] = threading.Event()
        await d.type("for sarah")
        await d.type("/back")
        await d.type("2")
        gate.set()
        await d.until(lambda: d.app.chat_ready)
        await d.type("/refresh")
        await d.until(lambda: d.app.chat_ready)
        await d.type("/close")
        await d.until(lambda: fake.count("close"))
    drive(go)
    calls = [c[:2] for c in fake.calls if c[0] in ("open_chat", "send", "leave", "close")]
    # Neither /refresh nor /close needs to go back to the list first.
    assert calls == [("open_chat", "1"), ("send", "1"), ("leave",), ("open_chat", "2"), ("open_chat", "2"), ("close",)]


def test_a_failure_to_leave_is_shown_and_the_next_chat_still_opens(fake):
    fake.fail["leave"] = RuntimeError("I closed the window.")

    async def go(d):
        await d.list()
        await d.open()
        await d.type("/back")
        await d.until(lambda: d.status == "I closed the window.")
        await d.open("2")
    drive(go)


@pytest.mark.parametrize("listed", [None, "open dm with sarah"])
def test_enter_after_a_chat_fails_to_open_opens_and_sends_nothing(fake, listed):
    """The user is typing to Sam when opening fails, just before their Enter."""
    async def go(d):
        await d.list()
        if listed:  # only the two Sarahs are on screen, and Sam is opened by name
            await d.type(listed)
        gate = fake.gates["open_chat"] = threading.Event()
        fake.fail["open_chat"] = RuntimeError("no luck")
        await d.type("open dm with sam")
        await d.type("1")
        d.box.value = "see you at my place"
        gate.set()
        await d.until(lambda: "Couldn't open this chat: no luck" in d.text)
        assert "hasn't been sent" in d.status and "/refresh" in d.text and "/back" in d.text
        fake.fail.clear()
        await d.pilot.press("enter")
        assert d.status.startswith("Not sent: this chat isn't open") and "! Not sent" in d.text
        await d.pilot.press("escape")
        assert d.app.list_showing()
        assert d.app.all_chats[d.app.query_one("#list").highlighted].id == "2"
        await d.pilot.pause(0.6)  # an Enter at once would be ignored
        await d.type("")
        await d.until(lambda: d.app.chat_ready)
        assert d.box.value == "see you at my place" and "Sam" in str(d.app.query_one("#title", Static).render())
        await d.pilot.press("enter")
        await d.until(lambda: fake.sent)
    drive(go)
    assert [c for c in fake.calls if c[0] == "open_chat"] == [("open_chat", "2")] * 2
    assert fake.sent == [("2", "see you at my place")]


def test_after_a_refusal_the_screen_does_not_advise_refreshing(fake):
    fake.fail["chats"] = RuntimeError("Discord answered with error 429. I won't load it again. Wait a while, then type "
                                      "close and open discord.")

    async def steps(d):
        await d.type("open discord")
        await d.until(lambda: "error 429" in d.text)
        assert "refresh" not in d.text + d.status
    drive(steps)


@pytest.mark.parametrize("group, opens", [(False, True), (True, False), (None, False)])
def test_part_of_a_name_opens_only_a_chat_known_to_be_with_one_person(fake, group, opens):
    fake.list = [SARAH, Chat("9", "Bob Ray", group=group)]

    async def go(d):
        await d.list()
        await d.type("open dm with bob")
        await d.pilot.pause(0.1)
        assert fake.count("open_chat") == opens and ("Found" in d.status) != opens
    drive(go)


@pytest.mark.parametrize("cut", [True, False])
def test_a_list_that_was_cut_short_says_so(fake, cut):
    fake.list = ChatList([SARAH, SAM])
    fake.list.cut = cut

    async def go(d):
        await d.list()
        assert ("Some chats may be missing" in d.status) == cut
    drive(go)


def newest(fake, old, endless=False):
    fake.list, fake.old, fake.endless = ChatList([SARAH, SAM]), old, endless
    fake.list.older = True


def test_more_lists_older_chats_below_the_others(fake):
    newest(fake, [Chat("8", "Zed")])

    async def go(d):
        await d.list()
        assert "type more. To find someone: dm sam." in d.status
        await d.type("more")
        await d.until(lambda: "1 more" in d.status)
        assert d.app.query_one(OptionList).option_count == 3 and "no older ones" in d.status
        await d.type("more")
        assert "no older chats" in d.status and fake.count("older") == 1
        await d.open("3")
        assert ("open_chat", "8") in fake.calls
        await d.type("more")  # a message like any other
        await d.until(lambda: fake.sent == [("8", "more")])
    drive(go)


@pytest.mark.parametrize("in_chat", [False, True])
def test_dm_looks_through_older_chats_and_waits_before_opening(fake, in_chat):
    newest(fake, [Chat("8", "Zed")])

    async def go(d):
        await d.list()
        if in_chat:
            await d.open()
        opened = fake.count("open_chat")
        await d.type("/dm zed" if in_chat else "dm zed")
        await d.until(lambda: "Found 'zed'" in d.status)
        await d.pilot.pause(0.6)
        assert fake.count("open_chat") == opened and d.app.query_one(OptionList).option_count == 1
        await d.pilot.press("enter")
        await d.until(lambda: d.app.chat_ready)
        assert ("open_chat", "8") in fake.calls and not fake.sent
    drive(go)


@pytest.mark.parametrize("endless, says", [(True, "Type more"), (False, "no older ones")])
def test_a_name_that_no_older_chat_has(fake, endless, says):
    newest(fake, [Chat("8", "Zed")], endless)

    async def go(d):
        await d.list()
        await d.type("dm nobody")
        await d.until(lambda: "Nobody in your newest 3 chats" in d.status)
        assert says in d.status and fake.count("open_chat") == 0
    drive(go)


def test_a_chat_opened_while_older_ones_load_stays_open(fake):
    newest(fake, [Chat("8", "Zed")])
    fake.gates["older"] = threading.Event()

    async def go(d):
        await d.list()
        await d.type("more")
        await d.type("1")
        fake.gates["older"].set()
        await d.until(lambda: d.app.chat_ready)
        await d.pilot.pause(0.1)
        assert d.app.chat == SARAH and not d.app.list_showing()
    drive(go)


def test_a_failure_to_load_older_chats_keeps_the_list(fake):
    newest(fake, [])
    fake.fail["older"] = RuntimeError("no luck")

    async def go(d):
        await d.list()
        await d.type("more")
        await d.until(lambda: "no luck" in d.status)
        assert d.app.query_one(OptionList).option_count == 2
        await d.type("close")
        await d.type("more")
        assert "Open instagram first" in d.status
    drive(go)


def test_the_app_says_whether_it_has_the_keyboard():
    async def go(d):
        assert front.typing()
        d.app.post_message(events.AppBlur())
        await d.until(lambda: not front.typing())
        d.app.post_message(events.AppFocus())
        await d.until(front.typing)

@pytest.mark.parametrize("slow", ["open_chat", "messages"])
@pytest.mark.parametrize("fails", [False, True])
def test_an_answer_for_a_chat_left_for_a_list_of_matches_is_ignored(fake, slow, fails):
    """`/dm sar` leaves the chat for a list, while the site is still opening or reading that chat."""
    fake.gates[slow] = threading.Event()
    if fails:
        fake.fail[slow] = RuntimeError("no luck")

    async def go(d):
        await d.list()
        await d.type("2")
        await d.until(lambda: fake.count(slow))
        await d.type("/dm sar")
        assert "2 chats match" in d.status
        fake.gates[slow].set()
        await d.until(lambda: fake.count("leave"))
        await d.pilot.pause(0.1)
        assert d.app.list_showing() and d.app.chats == [SARAH, SARAH_K] and "2 chats match" in d.status
    drive(go)


def test_older_chats_that_come_late_do_not_replace_a_list_of_matches(fake):
    newest(fake, [Chat("8", "Zed")])
    fake.list.append(SARAH_K)
    fake.gates["older"] = threading.Event()

    async def go(d):
        await d.list()
        await d.type("more")
        await d.type("dm sar")
        fake.gates["older"].set()
        await d.until(lambda: len(fake.list) == 4)
        await d.pilot.pause(0.1)
        assert d.app.chats == [SARAH, SARAH_K] and "2 chats match" in d.status
    drive(go)


@pytest.mark.parametrize("old, moved, now", [([Chat("8", "Zed")], True, 1), ([Chat("8", "Zed")], False, 3), ([], False, 1)])
def test_loading_older_chats_keeps_the_place_in_the_list(fake, old, moved, now):
    """Without older chats, or if the user moved meanwhile, Enter still opens the chat they were at."""
    newest(fake, old)
    fake.list.append(SARAH_K)
    fake.gates["older"] = threading.Event()

    async def go(d):
        await d.list()
        if not moved:
            await d.pilot.press("down")
        await d.type("more")
        assert d.app.query_one(OptionList).highlighted == (0 if moved else 1)
        if moved:
            await d.pilot.press("down")
        fake.gates["older"].set()
        await d.until(lambda: "older chats..." not in d.status)
        assert d.app.query_one(OptionList).highlighted == now
    drive(go)


def test_several_older_chats_with_the_name_are_a_choice(fake):
    newest(fake, [Chat("8", "Zed One"), Chat("9", "Zed Two")])

    async def go(d):
        await d.list()
        await d.type("dm zed")
        await d.until(lambda: len(d.app.chats) == 2 and d.app.chats[0].id == "8")
        assert "2 chats match 'zed'. Pick one" in d.status and "to open it" not in d.status
    drive(go)


@pytest.mark.parametrize("site", ["discord", "linkedin"])
def test_more_where_it_cannot_work_does_not_say_that_nothing_is_missing(fake, site):
    fake.list = ChatList([SARAH])
    fake.list.cut = True

    async def go(d):
        await d.list(site)
        await d.type("more")
        assert "works only on Instagram" in d.status and "no older" not in d.status and not fake.count("older")
    drive(go)


def test_more_before_the_list_is_there(fake):
    fake.gates["chats"] = threading.Event()

    async def go(d):
        await d.type("open instagram")
        await d.type("more")
        assert "no list yet" in d.status and "Open instagram" not in d.status
        fake.gates["chats"].set()
    drive(go)


def test_commands_named_in_a_chat_start_with_a_slash(fake):
    """Without it they would be sent to the friend."""
    async def go(d):
        await d.list()
        await d.open()
        await d.type("/dm")
        assert "/dm sam" in d.status
        await d.type("/help")
        assert "/dm sam" in d.status and "/show" in d.status
    drive(go)


def test_dm_without_its_slash_in_a_chat_that_did_not_open(fake):
    fake.fail["open_chat"] = RuntimeError("no luck")

    async def go(d):
        await d.list()
        await d.type("1")
        await d.until(lambda: "no luck" in d.text)
        await d.type("dm sam")
        assert "type /dm sam" in d.status and "! Not sent" not in d.text
    drive(go)


def test_dm_does_not_start_a_site_again_that_wants_a_login(fake):
    async def go(d):
        await d.list()
        await d.open()
        fake.fail["messages"] = NotSignedIn("Please sign in.")
        await d.until(lambda: "Please sign in" in d.text)
        calls = len(fake.calls)
        for line in ("/dm sam", "/dm sar"):
            await d.type(line)
            await d.pilot.pause(0.05)
            assert "sign in" in d.status and "Please sign in" in d.text
        assert not [c for c in fake.calls[calls:] if c[0] in ("start", "open_chat")]
    drive(go)


def test_help_in_a_list_tells_of_more_only_if_there_are_older_chats(fake):
    newest(fake, [])

    async def go(d):
        await d.list()
        await d.type("help")
        assert "more" in d.status
        await d.type("more")
        await d.until(lambda: "didn't load" in d.status)
        await d.type("help")
        assert "more" not in d.status
    drive(go)


@pytest.mark.parametrize("size", [(80, 24), (40, 15)])
def test_what_is_said_about_older_chats_fits(fake, size):
    name = "a name that is much longer than that of any friend " * 3 + "of mine"
    newest(fake, [], endless=True)
    fake.list.append(Chat("7", f"{name} group", group=True))

    async def go():
        app = MiniTerminal()
        async with app.run_test(size=size) as pilot:
            d = Driver(app, pilot)

            async def fits(ending):
                await pilot.pause(0.1)
                shown = html.unescape(re.sub(r"<style.*?</style>|<[^>]+>", " ", app.export_screenshot(), flags=re.S)).split()
                assert d.status.endswith(ending) and all(word in shown for word in ending.split()), d.status
            await d.list()
            await d.type("help")
            await fits("close shows every command, and closes instagram.")
            await d.type(f"dm {name}")
            await fits("Not there? Type more.")
            fake.gates["older"] = threading.Event()
            await d.type(f"dm {name} x")
            await fits("This can take a minute...")
            fake.gates["older"].set()
            await d.until(lambda: "Nobody" in d.status)
            await fits("Type more to load older ones.")
            await d.open("1")
            await d.type("/nothing at all")
            await d.type("/help")
            await fits("Anything else is sent when you press Enter.")
    asyncio.run(go())


def test_a_search_through_older_chats_stops_once_the_user_moves_on(fake):
    """The site would load more for nothing, and what the user asked for next would wait."""
    newest(fake, [])
    stopped = []

    def older(wanted):
        fake.note("older")
        end = time.monotonic() + 3
        while not (found := wanted(SAM)) and time.monotonic() < end:
            time.sleep(0.01)
        stopped.append(found)
        return fake.list
    fake.older = older

    async def go(d):
        await d.list()
        await d.type("dm zed")
        await d.until(lambda: fake.count("older"))
        await d.open("1")
        assert stopped == [True]
    drive(go)


def test_dm_and_a_number_does_not_make_the_site_load_older_chats(fake):
    newest(fake, [])

    async def go(d):
        await d.list()
        await d.type("dm 2")
        assert "No chat listed here matches '2'" in d.status and not fake.count("older")
    drive(go)
