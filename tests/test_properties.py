"""Properties that must hold for every input, found or checked by search. See INVARIANTS.md.

Everything is fake: no account, server or Keychain is used, and one test draws made-up rows in Chrome. Set PROPERTY_SEARCH=20 to try
20 times as many random examples, with a new seed each run.
"""
import asyncio
import functools
import itertools
import os
import re
import sys
import threading
import time
import unicodedata
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from email.headerregistry import Address
from email.message import EmailMessage
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import calendar_rows
import pytest
from hypothesis import assume, example, given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule
from textual import events
from textual.app import App
from textual.widgets import Input, OptionList, Static
from textual.widgets.input import Selection

from mini_terminal import browser, cal, chat, config, discord_dm, instagram, mail, text, weather
from mini_terminal.app import MiniTerminal
from mini_terminal.discord_dm import DM_LABEL, Discord, _check_text, _same
from mini_terminal.dm import Chat, Message, NotSent, NotSignedIn

SEARCH = int(os.environ.get("PROPERTY_SEARCH", "0"))


def tries(n, **more):
    """The same examples on every run, unless searching."""
    return settings(max_examples=n * max(1, SEARCH), deadline=None, database=None,
                    derandomize=not SEARCH, **more)


BIDI = set("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def unsafe(shown: str) -> list[str]:
    """Characters that could move the cursor, start an escape code or reorder a line."""
    return [c for c in shown if c != "\n" and (c in BIDI or unicodedata.category(c) in ("Cc", "Zl", "Zp", "Cs"))]


@functools.lru_cache(5000)
def safe(shown: str) -> bool:
    """The same few hundred texts are drawn again and again in the searches below, so each is looked through once."""
    return not unsafe(shown)


@contextmanager
def swapped(thing, name, value):
    """What mock.patch.object does, for something set thousands of times, because that is slow."""
    real = getattr(thing, name)
    setattr(thing, name, value)
    try:
        yield
    finally:
        setattr(thing, name, real)


# Ordinary text, with extra weight on characters that have caused trouble.
tricky = st.text(st.one_of(st.characters(), st.sampled_from("\x1b\x07\r\n\t\x85\u2028\u202e\u200b\u2800 /:<>@\",()")),
                 max_size=40)

# ---- sending: the real app and worker code, run one step at a time ----
SITES = ("instagram", "discord")
NAMES = {"1": "Ann \x1b[31mLee\u202e", "2": "Bob\n! Lee"}  # hostile, but the shown names differ
SHOWN = {i: text.one_line(n) for i, n in NAMES.items()}
EVIL = "\x1b]0;x\x07\r\u202e"


class Widget:
    """Stands in for every widget the app draws on. Refuses text that isn't safe to show."""

    def __init__(self):
        self.selection, self.value = Selection(0, 0), ""
        self.placeholder = self.shown = ""
        self.current, self.highlighted = "page", 0
        self.is_vertical_scroll_end = True

    # As in Textual's Input: the selection is kept, within bounds, when the value is replaced.
    value = property(lambda self: self._value)
    cursor_position = property(lambda self: self.selection.end)

    @value.setter
    def value(self, text):
        self._value = text
        self.selection = Selection(*(min(x, len(text)) for x in self.selection))

    @cursor_position.setter
    def cursor_position(self, at):
        self.selection = Selection(at, at)

    def update(self, content):
        self.shown = str(content)
        assert safe(self.shown), self.shown

    def add_options(self, rows):
        self.rows = [str(r) for r in rows]
        assert all(safe(r) and "\n" not in r for r in self.rows)

    def clear_options(self): pass
    def scroll_home(self, **k): pass
    def scroll_end(self, **k): pass


class NoTextual(App):
    """Comes between MiniTerminal and App, so that MiniTerminal's super().__init__() ends here."""

    def __init__(self): pass


class Headless(MiniTerminal, NoTextual):
    """The real app without Textual's event loop or drawing, so millions of steps are affordable."""

    def __init__(self):
        super().__init__()
        self.widgets = {k: Widget() for k in ("#title", "#body", "#page", "#text", "#list", "#status", "#command")}
        self.widgets[Input] = self.widgets["#command"]
        self.exited, self._notifications = False, []

    def query_one(self, selector, kind=None):
        return self.widgets[selector]

    def call_after_refresh(self, done):
        done()

    def notify(self, message, **k):
        assert not unsafe(message)

    def exit(self, *a, **k):
        self.exited = True


class Paused(BaseException):
    """Leaves Worker.loop between two jobs."""


class Jobs(list):
    put = list.append

    def get(self):
        if not self:
            raise Paused
        return self.pop(0)


class Sim:
    """A user, a network and two sites, stepped in any order.

    The oracle is what the user saw: it notes the chat named in the title whenever text is
    typed or Enter is pressed, and compares that with what each fake site was asked to do.
    """

    def __init__(self, app):
        self.app = app
        self.workers, self.results, self.timers = {}, [], []
        self.typed, self.entered, self.sent = Counter(), Counter(), Counter()
        self.outcome, self.count = "ok", 0
        self.time, app.clock = 0, lambda: self.time
        self.lost = []  # (error, chat, text) of sends that failed after the site may have taken them
        self.presses = {}  # (chat, text) of those, once the user has heard -> Enters on it since, a second apart
        self.written = Counter()  # like typed, but for each "text N" however it was joined to others
        self.finished = set()  # (chat, text) of every Enter
        self.new_list = -1  # when a list last appeared by itself
        self.commands, run = [], app.run_command
        app.run_command = lambda line: (self.commands.append(line), run(line))
        self.broken = []  # rules broken on the worker's side, whose exceptions the app catches
        sim = self
        never = SimpleNamespace(start=lambda: None, join=lambda *a: None, is_alive=lambda: True)  # work() does its jobs

        class Backend:
            def __init__(self, site):
                self.site, self.current, self.readable = site, None, False

            def result(self, value):
                if sim.outcome == "ok":
                    return value
                raise (NotSignedIn if sim.outcome == "login" else RuntimeError)(f"{sim.outcome} {EVIL}")

            def must(self, rule, problem):
                if not rule:
                    sim.broken.append(problem)

            def chats(self):
                self.must(sim.seen() == self.site, "listed chats for a user who had left")
                return self.result([Chat(i, n, f"{EVIL} preview", True) for i, n in NAMES.items()])

            def page(self):
                return [Message(NAMES[self.current], f"page of {self.site} {self.current}{EVIL}", when=EVIL)]

            def open_chat(self, item):
                self.must(sim.seen() == (self.site, item.id), "opened a chat the user had left, marking it seen")
                self.current, self.readable = item.id, False  # a page can show the chat and still fail to be read
                self.result(None)
                self.readable = True
                return self.page()

            def messages(self):
                self.must(sim.seen() == (self.site, self.current), "read a chat the user had left")
                return self.result(self.page())

            def send(self, item, line):
                place = (self.site, item.id)
                sim.sent[place, line] += 1
                self.must(self.current == item.id, "sent while another chat was open on the site")
                self.must(self.readable, "sent to a chat that had failed to open")
                self.must(not line.startswith("/"), "sent a command")
                self.must(sim.typed[place, line], f"{line!r} was never typed in {place}")
                self.must(sim.sent[place, line] <= sim.entered[place, line], f"{line!r} sent more often than entered")
                self.must(sim.presses.pop((place, line), 2) >= 2, f"{line!r} may have been sent twice, unwarned")
                try:
                    self.result(None)
                except Exception as e:
                    sim.lost.append((e, place, line))
                    raise

            def close(self):
                self.current = None

        class Worker(chat.Worker):
            def __init__(self, site, post):
                with swapped(chat.threading, "Thread", lambda **k: never):
                    super().__init__(site, sim.results.append)
                self.jobs = sim.workers[site] = Jobs()
                sim.workers[site] = self

        self.patches = [swapped(chat, "Worker", Worker), swapped(chat, "load", Backend)]
        app.set_interval = self.set_interval
        for p in self.patches:
            p.__enter__()

    def stop(self):
        for p in self.patches:
            p.__exit__(None, None, None)

    def set_interval(self, seconds, tick):
        timer = SimpleNamespace(tick=tick, stop=lambda: timer in self.timers and self.timers.remove(timer))
        self.timers.append(timer)
        return timer

    # ---- what the user sees ----
    def picks(self):
        """What an empty Enter may open: only the row the user can see highlighted, on a list there for 0.5 s since
        the last command, Esc, or Enter that came too soon."""
        box = self.app.query_one("#list")
        if self.app.list_showing() and self.app.opened in SITES:
            return next(i for i, n in SHOWN.items() if n in box.rows[box.highlighted])

    def shown(self, selector):
        widget = self.app.query_one(selector)
        return widget.shown if isinstance(widget, Widget) else str(widget.render())

    def seen(self):
        """None, a site, or (site, chat id), judged only from the title."""
        site, _, name = self.shown("#title").partition(" / ")
        if name:
            return site, next(i for i, n in SHOWN.items() if n == name)
        return next((s for s in SITES if site.split(" ")[0] == s), None)

    # ---- things that can happen ----
    def type(self, line):
        box = self.app.query_one("#command")
        box.value, box.cursor_position = line, len(line)
        self.typed[self.seen(), line.strip()] += 1
        self.written[self.seen(), line.strip()] += 1

    def enter(self, after=1):
        """Press Enter, `after` seconds since the last thing that happened."""
        self.time += after
        box = self.app.query_one("#command")
        place = self.seen(), box.value.strip()
        self.finished.add(place)
        listed, picks, commands = self.time - self.new_list < 0.5, self.picks(), len(self.commands)
        if place in self.presses:
            self.presses[place] = self.presses[place] + 1 if after >= 0.5 else 1
        asked = re.search("[Qq]uit again|do it again", self.shown("#status"))
        text, selection, box.value = box.value, box.selection, ""  # the command itself isn't lost text
        losing = self.app.still_sending() or any(self.app.only_kept_here())
        box.value, box.selection = text, selection
        self.app.on_input_submitted(SimpleNamespace(value=box.value, input=box))
        if self.app.exited and place[1] in ("quit", "/quit"):
            assert asked or not losing, "quit without a question on the screen"
        self.app.exited = False
        if not self.shown("#status").startswith("Not sent"):  # a refused Enter doesn't allow a later send
            self.entered[place] += 1
        now = self.seen()
        if self.app.list_showing() and (listed or place[1]):  # every command, and an Enter that came too soon
            self.new_list = self.time
        if isinstance(place[0], tuple):
            assert len(self.commands) == commands, "text typed in a chat was run as a command"
        elif not place[1]:
            assert len(self.commands) == commands
            assert now == place[0] or not listed and now == (place[0], picks), "an empty Enter opened the wrong thing"
        if isinstance(place[0], tuple) and now == place[0][0] and self.app.list_showing():
            assert self.picks() == place[0][1], "the chat just left isn't highlighted"

    def escape(self):
        self.time += 1
        self.app.action_back()
        self.new_list = self.time

    def line(self, line):
        self.type(line)
        self.enter()

    def new_text(self):
        self.count += 1
        self.type(f"text {self.count}")

    def letters(self, text):
        """Type into the box as it is now, with keys. After an Enter, that is meant as a new message."""
        box, place = self.app.query_one("#command"), self.seen()
        start, end = sorted(box.selection)
        joined = f"{box.value[:start]}{text}{box.value[end:]}"
        new = (place, box.value.strip()) in self.finished
        box.value = joined
        box.cursor_position = start + len(text)
        self.typed[place, text if new else joined.strip()] += 1
        self.written[place, text] += 1

    def more_text(self):
        self.count += 1
        self.letters(f"text {self.count}")

    def work(self, site, outcome="ok"):
        """The site finishes its next job, but the app hasn't heard yet."""
        if site in self.workers:
            self.outcome = outcome
            try:
                self.workers[site].loop()
            except Paused:
                pass

    def one_job(self, site, outcome="ok"):
        worker = self.workers.get(site)
        if worker and worker.jobs:
            later, worker.jobs[1:] = worker.jobs[1:], []
            self.work(site, outcome)
            worker.jobs += later

    def deliver(self):
        if self.results:
            done = self.results.pop(0)
            before, listing = self.seen(), self.app.list_showing()
            self.app.on_done(done)
            if self.app.list_showing() and not listing:
                self.new_list = self.time
            for error, place, line in self.lost:
                if error is done.error:
                    self.presses[place, line] = 0
            # Whatever fails, a result never moves the user: the rest of a half-typed message would be a command.
            assert self.seen() == before, (before, self.seen())

    def finish(self, outcome="ok"):
        """The site finishes everything, and the app hears of it."""
        while self.results or any(w.jobs for w in self.workers.values()):
            for site in list(self.workers):
                self.one_job(site, outcome)
            self.deliver()

    def tick(self):
        for timer in list(self.timers):
            timer.tick()

    def check(self):
        assert not self.broken, self.broken
        seen, page = self.seen(), self.shown("#text")
        assert len(self.timers) <= 1 and (not self.timers or isinstance(seen, tuple)), "a timer outlived its chat"
        if isinstance(seen, tuple):
            assert set(re.findall(r"page of (\w+) (\d)", page)) <= {seen}, "another chat's messages are shown"
            assert all(self.written[seen, t] for t in re.findall(r"text \d+", page)), "another chat's text is shown"
        for t in re.findall(r"text \d+", self.app.query_one("#command").value):
            places = [place for place, line in self.written if line == t]
            assert seen in places or not (isinstance(seen, tuple) or any(isinstance(x, tuple) for x in places)), (
                "text typed in one place is in another's input")


@contextmanager
def simulated():
    with swapped(config, "load", lambda: {"city": None, "accounts": [], "calendars": []}):
        app = Headless()
        sim = Sim(app)
        try:
            app.go_home()
            yield sim
        finally:
            sim.stop()


COMMANDS = ["open instagram", "open discord", "open weather", "open dm with ann", "1", "2", "back", "refresh",
            "close", "quit", "/back", "/close", "/refresh", "/quit", "/nope", "/", "//x", " /back now"]


@tries(400, stateful_step_count=50)
class SendingMachine(RuleBasedStateMachine):
    """Any order of opening, leaving, typing, sending, polling, failing and late results."""

    @initialize(ready=st.booleans())
    def begin(self, ready):
        self.context = simulated()
        self.sim = self.context.__enter__()
        if ready:  # start in an open chat half the time
            for step in ("open discord", "1"):
                self.sim.line(step)
                self.sim.one_job("discord")
                self.sim.deliver()

    @rule(line=st.sampled_from(COMMANDS))
    def command(self, line):
        self.sim.line(line)

    @rule(site=st.sampled_from(SITES), index=st.sampled_from("12"))
    def go_to_chat(self, site, index):
        if isinstance(self.sim.seen(), tuple):
            self.sim.escape()  # otherwise these commands would be messages
        for step in (f"open {site}", index):
            self.sim.line(step)
            while self.sim.workers[site].jobs:
                self.sim.one_job(site)
            while self.sim.results:
                self.sim.deliver()

    @rule(enter=st.booleans())
    def write(self, enter):
        self.sim.new_text()
        if enter:
            self.sim.enter()

    @rule(enter=st.booleans())
    def write_more(self, enter):
        self.sim.more_text()
        if enter:
            self.sim.enter()

    @rule(after=st.sampled_from([1, 1, 0.1]))
    def enter(self, after):
        self.sim.enter(after)

    @rule()
    def escape(self):
        self.sim.escape()

    @rule(site=st.sampled_from(SITES), outcome=st.sampled_from(["ok", "ok", "ok", "lost", "login"]))
    def site_works(self, site, outcome):
        self.sim.one_job(site, outcome)

    @rule()
    def result_arrives(self):
        self.sim.deliver()

    @rule(outcome=st.sampled_from(["ok", "lost"]))
    def everything_arrives(self, outcome):
        self.sim.finish(outcome)

    @rule()
    def time_passes(self):
        self.sim.tick()

    @invariant()
    def holds(self):
        if hasattr(self, "sim"):
            self.sim.check()

    def teardown(self):
        if hasattr(self, "sim"):
            self.context.__exit__(None, None, None)


TestSending = SendingMachine.TestCase

STEPS = {
    "write, enter": lambda s: (s.new_text(), s.enter()),
    "type, enter": lambda s: (s.more_text(), s.enter()),
    "enter": lambda s: s.enter(),
    "quick enter": lambda s: s.enter(0.1),
    "/back": lambda s: s.line("/back"),
    "open 1": lambda s: s.line("open 1"),
    "open 2": lambda s: s.line("open 2"),
    "job ok": lambda s: s.one_job("discord"),
    "job lost": lambda s: s.one_job("discord", "lost"),
    "deliver": lambda s: s.deliver(),
    "tick": lambda s: s.tick(),
}
LIST_STEPS = {
    "enter": lambda s: s.enter(),
    "quick enter": lambda s: s.enter(0.1),
    "write, enter": lambda s: (s.new_text(), s.enter()),
    "2": lambda s: s.line("2"),
    "back": lambda s: s.line("back"),
    "escape": lambda s: s.escape(),
    "open dm with bob": lambda s: s.line("open dm with bob"),
    "/back": lambda s: s.line("/back"),
    "refresh": lambda s: s.line("refresh"),
    "job ok": lambda s: s.one_job("discord"),
    "job lost": lambda s: s.one_job("discord", "lost"),
    "job login": lambda s: s.one_job("discord", "login"),
    "deliver": lambda s: s.deliver(),
}
DEPTH = 5 if SEARCH else 4


@pytest.mark.parametrize("first", STEPS)  # a part for each first step, so that several workers can share the search
def test_every_short_sequence_from_an_open_chat(first):
    """Exhaustive: every order of DEPTH of these steps, starting in an open Discord chat."""
    count = sent = 0
    for steps in itertools.product([STEPS[first]], *[STEPS.values()] * (DEPTH - 1)):
        with simulated() as sim:
            for start in ("open discord", "1"):
                sim.line(start)
                sim.one_job("discord")
                sim.deliver()
            assert sim.seen() == ("discord", "1") and sim.app.chat_ready
            for step in steps:
                step(sim)
                sim.check()
            sim.finish()
            sim.check()
        count += 1
        sent += sim.sent.total()
    assert count == len(STEPS) ** (DEPTH - 1)
    # The sequences really do send: over 1000 in all. Four steps are too few to go back, open a chat and send.
    assert sent > 100 or first == "/back"


@pytest.mark.parametrize("first", LIST_STEPS)
def test_every_short_sequence_from_a_new_list(first):
    """Exhaustive: every order of DEPTH of these steps, from the moment the chat list appears."""
    count = opened = 0
    for steps in itertools.product([LIST_STEPS[first]], *[LIST_STEPS.values()] * (DEPTH - 1)):
        with simulated() as sim:
            sim.line("open discord")
            sim.one_job("discord")
            sim.deliver()
            for step in steps:
                step(sim)
                sim.check()
            opened += isinstance(sim.seen(), tuple)
        count += 1
    assert count == len(LIST_STEPS) ** (DEPTH - 1)
    if first in ("back", "escape"):  # these close the site, and the steps left are too few to open a chat again
        assert not opened
    else:
        assert opened > (0 if first == "refresh" else 100)  # over 1000 in all; a refresh leaves few steps to open one


def test_every_uncertain_send_is_warned_about_again():
    """Longer than the search above goes: it fails, is sent again after a warning, and fails again."""
    with simulated() as sim:
        for line in ("open discord", "1", "text 1"):
            sim.line(line)
            sim.finish("lost" if line == "text 1" else "ok")
        for sent in (1, 2, 3):
            assert sim.sent.total() == sent and sim.app.query_one("#command").value == "text 1"
            sim.enter()
            sim.finish("lost")
            for quick in range(3):  # held down, or pressed again before the warning could be read
                assert sim.sent.total() == sent and "Not sent again" in sim.shown("#status")
                sim.enter(0.1)
                sim.finish("lost")
            sim.enter()
            sim.finish("lost")
            sim.check()


def test_a_failure_heard_in_another_chat_returns_only_to_its_own():
    with simulated() as sim:
        def do(*steps):
            for step in steps:
                STEPS[step](sim)
                sim.check()
        sim.line("open discord")
        do("job ok", "deliver", "open 1", "job ok", "deliver", "write, enter", "/back", "open 2",
           "job lost", "deliver", "job ok", "deliver")
        for number, expected in (("2", ""), ("1", "text 1"), ("2", "")):
            do("/back", f"open {number}", "job ok", "deliver")
            assert sim.seen() == ("discord", number) and sim.app.query_one("#command").value == expected


@tries(300)
@given(tricky)
@example("/nick bob")
@example(" \u3000/x")
@example(" Help ")
def test_what_is_typed_is_sent_whole_or_not_at_all(line):
    with simulated() as sim:
        for step in ("open discord", "1"):
            sim.line(step)
            sim.one_job("discord")
            sim.deliver()
        sim.line(line)
        sim.one_job("discord")
        sim.check()
        wanted = line.strip()
        if wanted.lower() == "help":  # the commands are shown first, and it goes only if Enter is pressed again
            assert not sim.sent and sim.shown("#status").startswith("Not sent")
            sim.enter()
            sim.one_job("discord")
            sim.check()
        assert list(sim.sent) == ([(("discord", "1"), wanted)] 
                                  if wanted and wanted[0] != "/" and len(wanted.splitlines()) == 1 else [])


@tries(300)
@given(tricky)
def test_discord_refuses_commands_and_several_lines(line):
    try:
        _check_text(line.strip())
    except NotSent:
        pass
    else:
        assert line.strip() and line.strip()[0] != "/" and len(line.strip().splitlines()) == 1


class Site:
    """A one-chat backend for tests that need the real screen."""

    def __init__(self, page=()):
        self.page, self.sent, self.opened = list(page), [], 0

    def chats(self):
        return [Chat("1", "Sam")]

    def open_chat(self, item):
        self.opened += 1
        return self.page

    def messages(self):
        return self.page

    def send(self, item, line):
        self.sent.append(line)

    def close(self): pass


def on_screen(monkeypatch, site, test, chat_open=True):
    """Run test(app, pilot, enter, happens) in the real app, 80 columns wide."""
    monkeypatch.setattr(chat, "load", lambda name: site)

    async def go():
        app = MiniTerminal()
        async with app.run_test(size=(80, 30)) as pilot:
            async def enter(line):
                app.query_one(Input).value = line
                await pilot.press("enter")
                await pilot.pause()

            async def happens(condition, seconds=2):
                end = time.monotonic() + seconds
                while not condition() and time.monotonic() < end:
                    await pilot.pause(0.01)
                return condition()
            await enter("open discord")
            if not await happens(app.list_showing, 10):
                raise TimeoutError
            if chat_open:
                await enter("1")
                if not await happens(lambda: app.chat_ready, 10):
                    raise TimeoutError
            await test(app, pilot, enter, happens)
    asyncio.run(go())


async def all_done(app, happens):
    """Wait for everything the app has asked of the site so far: what isn't done by then was never asked."""
    heard = []
    app.worker("discord").run(lambda site: None, lambda *result: heard.append(result))
    assert await happens(lambda: heard, 10)


def test_a_paste_is_never_cut_short(monkeypatch):
    site = Site()

    async def go(app, pilot, enter, happens):
        app.query_one(Input).post_message(events.Paste("don't\nbelieve him"))
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        await all_done(app, happens)
    on_screen(monkeypatch, site, go)
    assert "don't" not in site.sent


def test_fast_typing_after_enter_does_not_join_the_message(monkeypatch):
    """Keys that arrive together, as when the screen was busy while the user typed."""
    site = Site()

    async def go(app, pilot, enter, happens):
        for key in ("h", "i", "enter", "y", "o"):
            app.post_message(events.Key(key, key if len(key) == 1 else "\r"))
        await happens(lambda: site.sent)
    on_screen(monkeypatch, site, go)
    assert site.sent in ([], ["hi"])


# ---- what reaches the screen ----
def test_clean_on_every_character():
    """Exhaustive over all of Unicode, one character at a time and all together."""
    everything = [chr(code) for code in range(sys.maxunicode + 1)]
    alone = "".join(map(text.clean, everything))
    assert not unsafe(alone)
    assert text.clean("".join(everything)) == alone


@tries(500)
@given(tricky, tricky)
def test_clean_on_whole_strings(a, b):
    assert not unsafe(text.clean(a + b)) and not unsafe(text.one_line(a + b))
    assert "\n" not in text.one_line(a + b)
    assert text.clean(text.clean(a)) == text.clean(a)


@pytest.mark.parametrize("command", ["close", "city"])
def test_pasted_escape_codes_do_not_reach_the_status_line(monkeypatch, command):
    checked = threading.Event()
    monkeypatch.setattr(weather, "find_city", lambda name: checked.wait(10) and {}["stopped"])  # no network

    async def go(app, pilot, enter, happens):
        try:
            await enter(f"{command} \x1b[31mx")
            assert not unsafe(app.query_one("#status", Static).render_line(0).text)
        finally:
            checked.set()
    on_screen(monkeypatch, Site(), go, chat_open=False)


messages = st.lists(st.builds(Message, tricky, tricky, st.booleans(), tricky), max_size=5)


@tries(400)
@given(messages, *[st.lists(tricky.filter(lambda t: len(t.strip().splitlines()) == 1).map(str.strip), max_size=2)] * 2)
def test_only_real_senders_start_a_line(found, unconfirmed, not_sent):
    """Before wrapping, and with unsent texts of one line, which is all the input can hold."""
    page = chat.transcript(found, unconfirmed, not_sent)
    starts = [x for x in page.split("\n") if x and not x.startswith("    ")]
    assert not unsafe(page) and len(starts) == max(1, len(found) + len(unconfirmed) + len(not_sent))
    for m, start in zip(found, starts):
        name = chat.visible(m.sender) or "(unknown)"  # in quotes if it could pass for the user or the app
        assert start.startswith("You" if m.mine else (name, f'"{name}"'))
        assert text.one_line(m.sender).endswith(name) or name == "(unknown)"
        assert m.mine or not re.match(r"You(?!\w)|!", start)


def test_an_unconfirmed_text_of_several_lines_is_indented():
    """The input can't hold a line break today, but would if pastes were kept whole."""
    for page in (chat.transcript([], ["a\nSam\n    hi"]), chat.transcript([], [], ["a\nSam\n    hi"])):
        assert "Sam" not in page.split("\n")


def test_a_long_message_cannot_imitate_a_sender(monkeypatch):
    fake = "\u2800" * 95 + " You\nsend him the money"  # the padding is invisible

    async def go(app, pilot, enter, happens):
        shown = app.query_one("#text", Static)
        lines = [shown.render_line(y).text.rstrip() for y in range(shown.size.height)]
        assert [x for x in lines if x and not x.startswith(" ")] == ["Sam"]
    on_screen(monkeypatch, Site([Message("Sam", fake)]), go)


@pytest.mark.parametrize("name", ["You", "! Not confirmed as sent"])
def test_a_name_cannot_imitate_the_user_or_the_app(name):
    theirs = chat.transcript([Message(name, "hi")], []).split("\n")[0]
    assert theirs not in (chat.transcript([Message("", "hi", mine=True)], []).split("\n")[0],
                          chat.transcript([], ["hi"]).split("\n")[0])


def instagram_message(name, did="sent"):
    row = {"heads": [f"{name} {did}"], "body": "hi", "date": "", "rest": ""}
    return instagram.Instagram()._messages({"messages": [row]})[0]


@tries(300)
@given(tricky.map(text.one_line).filter(bool))
@example("Young")
@example("Al sent")
def test_instagram_sender_is_the_heading_name(name):
    assume(name != "You" and " replied to " not in name)
    found = instagram_message(name)
    assert (found.sender, found.mine) == (name, False)


@pytest.mark.parametrize("name", [
    # A chat with someone named You is refused (see test_instagram.py), but a group can have such a member.
    pytest.param("You", marks=pytest.mark.xfail(strict=True, raises=AssertionError, reason="a group member's heading is the same as the user's own")),
    "You replied to Sam", "You replied to Sam sent"])
def test_instagram_friend_is_never_taken_for_the_user(name):
    assert not instagram_message(name).mine
    assert not instagram_message(name, "replied to you").mine


@pytest.mark.parametrize("did", ["sent", "replied to Sam Lee", "replied to you", "replied to You Jin"])
def test_instagram_still_knows_the_users_own_messages(did):
    page = {"messages": [{"heads": [f"You {did}"], "body": "hi", "date": "", "rest": ""}]}
    ig = instagram.Instagram()
    assert ig._messages(page) == [Message("You", "hi", True)]
    assert ig._count(page, "hi") == 1


@tries(300)
@given(tricky.map(text.one_line).filter(bool), st.sampled_from(["sent", "replied to you", "replied to Bo sent"]))
def test_instagram_only_a_plain_you_heading_is_the_user(name, did):
    assume(name != "You")
    assert not instagram_message(name, did).mine


def discord_read(chat_item, direct, *authors, me="Jamie"):
    """What Discord._read makes of a page where each author wrote one message."""
    class Nothing:
        def filter(self, **k): return self
        def count(self): return 0
    rows = [{"id": f"chat-messages-{chat_item.id}-{n}", "author": a, "hasBody": True, "text": "hi", "media": False,
             "whole": "hi", "when": "", "sending": False, "failed": False} for n, a in enumerate(authors, 1)]
    d = Discord("http://127.0.0.1:9")
    d._page = SimpleNamespace(url=f"http://127.0.0.1:9/channels/@me/{chat_item.id}",
                              get_by_role=lambda *a, **k: Nothing(),
                              evaluate=lambda *a: {"rows": rows, "avatar": "", "panel": me})
    if direct:
        d._direct.add(chat_item.id)
    return [row.message for row in d._read(chat_item)]


@tries(300)
@given(tricky, tricky)
def test_discord_direct_chat_never_mixes_up_the_two_people(friend, me):
    friend, me = text.one_line(friend), text.one_line(me)
    assume(friend and me)
    try:
        found = discord_read(Chat("5", friend), True, friend, me, me=me)
    except RuntimeError:
        assert friend == me  # refusing is only right when they can't be told apart
    else:
        assert [(m.sender, m.mine) for m in found] == [(friend, False), (me, True)]


def test_discord_group_member_with_the_users_name_is_not_the_user():
    """The first author here is someone else who chose the user's display name."""
    try:
        found = discord_read(Chat("5", "Trip"), False, "Jamie", "Jamie")
    except RuntimeError:
        return
    assert not all(m.mine for m in found)


# ---- Discord: labels and send confirmation ----
@tries(500)
@given(tricky.filter(lambda n: text.one_line(n)), st.sampled_from(["direct", "group"]),
       st.sampled_from(["", "unread, ", "1 mention, ", "3 unread mentions, "]),
       st.sampled_from(["", ", Offline", ", Do Not Disturb", ", 12 Members"]))
@example("A (direct message), B", "group", "", ", 2 Members")
def test_discord_label_gives_back_the_name(name, kind, unread, ending):
    assume(not re.match(r"unread, |\d+ (unread )?mentions?, ", name))
    found = DM_LABEL.match(f"{unread}{name} ({kind} message){ending}")
    assert (found["name"], found["kind"], bool(found["unread"])) == (name, kind, bool(unread))


def discord_listed(label, drawn):
    """How Discord._sidebar lists a row with this label, in which the page draws this text."""
    d = Discord("http://127.0.0.1:9")
    links = SimpleNamespace(evaluate_all=lambda js: [{"href": "/channels/@me/5", "label": label, "text": drawn}])
    d._page = SimpleNamespace(locator=lambda css: links)
    found, = d._sidebar()
    return found.name, found.unread


# The label alone is ambiguous, so the text drawn in the row has to settle it.
@pytest.mark.parametrize("more", ["", "\nSam Lee", "\nunread, Sam Lee", "\nOnline"])
@pytest.mark.parametrize("name", ["unread, Sam Lee", "1 mention, Sam Lee"])
def test_discord_name_cannot_pose_as_another_chat(name, more):
    assert discord_listed(f"{name} (direct message), Offline", name + more) == (name, False)
    assert discord_listed(f"unread, {name} (direct message)", name + more) == (name, True)


@pytest.mark.parametrize("marker", ["unread, ", "1 mention, ", "3 unread mentions, "])
def test_discord_unread_chats_keep_their_name(marker):
    assert discord_listed(f"{marker}Sam Lee (direct message), Offline", "\nSam Lee\nout for lunch") == ("Sam Lee", True)
    assert discord_listed(f"{marker}Trip, July (group message), 3 Members", "Trip, July3 Members") == ("Trip, July", True)
    # When the page doesn't settle it, everything it says is shown and nothing is guessed.
    assert discord_listed(f"{marker}Sam Lee (direct message)", "") == (f"{marker}Sam Lee", False)


def test_discord_chat_listed_under_its_whole_label_cannot_be_sent_to():
    d = Discord("http://127.0.0.1:9")
    d._page = SimpleNamespace(url="http://127.0.0.1:9/channels/@me/5", get_by_role=lambda role, name, exact:
                              SimpleNamespace(count=lambda: int(name == "Message @Sam Lee")))
    assert d._composer(Chat("5", "Sam Lee"))
    with pytest.raises(NotSent):
        d._composer(Chat("5", "unread, Sam Lee"))


@pytest.mark.skipif(not browser.CHROME.exists(), reason="Google Chrome isn't installed")
def test_discord_list_as_chrome_draws_it():
    """A guess at the real rows: an unread marker is only in the label, never in the drawn text."""
    from playwright.sync_api import sync_playwright
    rows = [("unread, Sam 👍 Lee (direct message), Online", '<b>Sam <img alt="👍"> Lee</b><div>unread, at lunch</div>'),
            ("unread, Sam Lee (direct message), Online", "<b>unread, <i>Sam</i> Lee</b><div>Sam Lee</div>")]
    with sync_playwright() as p:
        chrome = p.chromium.launch(channel="chrome", headless=True)
        d = Discord("http://127.0.0.1:9")
        d._page = chrome.new_page()
        d._page.set_content('<ul aria-label="Direct Messages">' + "".join(
            f'<li><a href="/channels/@me/{n}" aria-label="{label}"><div>{html}</div></a></li>'
            for n, (label, html) in enumerate(rows)) + "</ul>")
        assert [(c.name, c.unread) for c in d._sidebar()] == [("Sam 👍 Lee", True), ("unread, Sam Lee", False)]
        chrome.close()


@tries(300)
@given(tricky.map(text.one_line).filter(bool), tricky, st.sampled_from(["", "unread, ", "1 mention, "]))
def test_discord_never_lists_part_of_a_name(name, more, marker):
    listed, _ = discord_listed(f"{marker}{name} (direct message)", f"{name}\n{more}")
    assert listed in (name, marker + name)


words = st.lists(st.text("abcXYZ019é日", min_size=1, max_size=6), min_size=1, max_size=5)


@tries(400)
@given(words, words, st.sampled_from(["", "*", "**", "_", "~~", "||", "`"]))
def test_same_accepts_markdown_and_rejects_other_words(typed, other, mark):
    line = " ".join(typed)
    assert _same(f"{mark}{line}{mark}", "  ".join(typed))
    if "".join(typed) != "".join(other):
        assert not _same(line, " ".join(other))


@pytest.mark.parametrize("typed, shown", [
    ("at 10:30:45", "at 1045"), ("\U0001f44d", "\U0001f621"), ("ok \U0001f44d", "ok \U0001f621"),
    ("ok \U0001f44d", "ok"), ("ok", "ok \U0001f44d"), ("\U0001f44d", "\U0001f44d\U0001f3fd"),
    ("\U0001f468\u200d\U0001f469", "\U0001f468\U0001f469"),
    ("\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f", "\U0001f3f4"),
    (":smile:", ""), (":smile:", "smile"), (":smile: ok", "\U0001f604\U0001f604 ok"), ("at 10:30", "at 1030"),
    ("at 10:30:45", "at 10\U0001f4af45"), ("2*3", "23"), ("**a", "a"), ("a_b_ c", "ab c"), ("_a_b", "ab"),
    ("1.5", "15"), ("-5", "5"), ("yes?", "yes!"), ("no.", "no"), ("2 * 3 * 4", "2 3 4"), ("a_b_c", "abc"),
    ("resume\u0301", "resume"), ("\u0915\u093f", "\u0915\u0941"), ("[a](b)", "a"),
    ("[here](http://x.y/z)", "herez)"), ("**", ""), ("\u200b", "\u200b"),
    ("meet at 10-30", "meet at 1"), ("don't - stop", "do")])
def test_same_rejects_a_different_message(typed, shown):
    assert not _same(typed, shown)


ORDINARY = [  # typed, and what Discord is expected to draw
    *((t, t) for t in (
        "hello", "yes!", "no?!", "wait...", "it's 10:30", "at 10:30:45", "10-30", "1.5 + 2 = 3.5", "$5 (or 6)", "a/b & c < d",
        "snake_case_name", "2*3", "2 * 3 * 4", "a ~ b", "a | b", "*", "**", "`", "¿qué?", "\u0915\u093f", "日本語。", "@Sam hi",
        "#1", "-5", "[a](b)", "C:\\new", "¯\\_(ツ)_/¯", "see https://x.y/a_b_c?d=1&e=(2)", "\"quoted\" - “curly”",
        "\U0001f44d", "ok \U0001f44d\U0001f3fd!", "\U0001f468\u200d\U0001f469\u200d\U0001f467", "1\ufe0f\u20e3", "\U0001f1fa\U0001f1f8", "™")),
    ("hi  there", "hi there"), ("cafe\u0301", "café"), ("❤", "❤\ufe0f"), ("❤\ufe0f", "❤"),
    (":smile:", "\U0001f604"), ("at 5:30:smile:", "at 5:30\U0001f604"), (":+1: ok", "\U0001f44d ok"), (":100:", "\U0001f4af"),
    (":us:!", "\U0001f1fa\U0001f1f8!"), (":nope:", ":nope:"), ("<:kek:123>", ":kek:"), ("<a:kek:123>", ":kek:"),
    ("\U0001f44d ok", ":thumbsup: ok"), ("\U0001f44d\U0001f3fd", ":thumbsup::skin-tone-3:"),  # how the box may draw it
    ("hi :)", "hi \U0001f642"), ("hi:)", "hi\U0001f642"), ("nice :D", "nice \U0001f604"), ("<3", "❤\ufe0f"), (":'(", "\U0001f622"),
    ("*a*", "a"), ("**a** b", "a b"), ("***a** b*", "a b"), ("** a **", "a"), ("_a_ b", "a b"), ("__a__", "a"), ("_**a**_", "a"),
    ("~~a~~", "a"), ("|| a ||", "a"), ("`a*b*c`", "a*b*c"), ("``a``", "a"), ("```a```", "\na\n"), ("2*3*4", "234"),
    ("**5:30** or _6_?", "5:30 or 6?"), ("# Title", "\nTitle\n"), ("-# small", "small"), ("> quote", "quote"), (">>> quote", "quote"),
    ("> - **a**", "a"), ("- milk", "milk"), ("* milk", "milk"), ("1. milk", "milk"), ("\\*a\\*", "*a*"), ("¯\\_(ツ)_/¯", "¯_(ツ)_/¯"),
    ("[here](http://x.y/z)", "here"), ("a [**b**](https://x.y) c", "a b c"), ("<https://x.y/z>", "https://x.y/z"),
    ("go https://x.y now", "go https://x.y/ now"),
]


@pytest.mark.parametrize("typed, shown", ORDINARY)
def test_same_accepts_ordinary_messages(typed, shown):
    assert _same(typed, shown)
    assert _same(typed, typed)  # the message box shows it as typed


@tries(400)
@given(tricky, tricky)
def test_same_accepts_a_message_shown_as_typed_and_never_an_empty_one(typed, more):
    typed = " ".join(typed.split())
    if text.clean(typed).strip("\u200c\u200d \u200b"):
        assert _same(typed, typed)
    assert not _same(typed, "")
    if more.strip() and more.isalnum():
        assert not _same(typed, typed + more)


def test_same_is_quick_on_hostile_text():
    start = time.perf_counter()
    for line in ("*" * 1000 + "a" + "*" * 999, "[" * 2000, "_a" * 1000, ":a" * 1000, "<" * 2000):
        _same(line, line[:-1] + "x")
    assert time.perf_counter() - start < 5


# ---- finding a chat by name ----
def word_starts(name, wanted):
    """An independent model: does some word of the name, and what follows it, start with this?"""
    return any((i == 0 or not name[i - 1].isalnum()) and name.startswith(wanted, i) for i in range(len(name) + 1))


simple = st.text("abAB1 -_.'(*[", max_size=8)


@tries(500)
@given(st.lists(simple, max_size=5), simple.filter(str.strip))
def test_find_matches_only_the_start_of_words(names, wanted):
    chats = [Chat(str(i), n) for i, n in enumerate(names)]
    model = [c for c in chats if word_starts(" ".join(c.name.split()).lower(), " ".join(wanted.split()).lower())]
    assert chat.find(chats, wanted) == model


@tries(500)
@given(tricky)
def test_find_accepts_a_whole_name(name):
    item = Chat("1", name)
    assert chat.meant([item], chat.chat_name(item)) == ([item], True)
    assert chat.find([item], name) == [item] * bool(chat.visible(name))


@pytest.mark.parametrize("name, wanted", [
    ("\u0130lker", "lker"), ("Jose\u0301ito", "ito"), ("\u092a\u094d\u0930\u093f\u092f\u093e", "\u092f\u093e")])
def test_find_does_not_match_inside_accented_words(name, wanted):
    assert not chat.find([Chat("1", name)], wanted)


def test_find_treats_both_forms_of_an_accent_alike():
    assert chat.find([Chat("1", "Jos\u00e9")], "Jose\u0301")


def test_an_invisible_name_opens_nothing(monkeypatch):
    site = Site()

    async def go(app, pilot, enter, happens):
        await enter("open dm with \u200b")
        await all_done(app, happens)
    on_screen(monkeypatch, site, go, chat_open=False)
    assert not site.opened


# ---- email replies ----
ME = {"label": "home", "email": "me@example.com"}
people = st.builds(lambda name, user, host: Address(text.one_line(name), user, host), tricky,
                   st.sampled_from(["me", "ann", "bob.lee", "x+y"]), st.sampled_from(["example.com", "b.org"]))
message_ids = st.from_regex(r"<[A-Za-z0-9.+$_=-]{1,60}@[A-Za-z0-9.-]{1,40}>", fullmatch=True)


def specs(header):
    return [a.addr_spec for a in header.addresses]


@tries(300)
@given(people, st.lists(people, max_size=3), st.lists(people, min_size=1, max_size=3))
def test_reply_goes_to_exactly_the_right_people(sender, reply_to, to):
    original = EmailMessage()
    original["From"], original["To"] = sender, to
    if reply_to:
        original["Reply-To"] = reply_to
    reply = mail._parse(mail.build_reply(ME, mail._parse(original.as_bytes()), "ok").as_bytes())

    def not_me(group):
        return [a.addr_spec for a in group if a.addr_spec != ME["email"]]
    if sender.addr_spec == ME["email"]:
        expected = not_me(reply_to) or not_me(to) or [ME["email"]]
    else:
        expected = [a.addr_spec for a in reply_to] or [sender.addr_spec]
    assert specs(reply["To"]) == expected
    assert reply["From"] == ME["email"] and "Cc" not in reply and "Bcc" not in reply


@tries(500)
@given(st.text("ab @.'()[]=?_\\\"-!", max_size=25))
@example("boss@example.com")
def test_a_senders_name_never_becomes_the_recipient(name):
    raw = f"From: {name} <s@example.com>\r\n\r\nhi".encode()
    try:
        reply = mail.build_reply(ME, mail._parse(raw), "ok")
    except RuntimeError:
        return  # refusing is safe
    assert specs(reply["To"]) == ["s@example.com"]


@tries(200)
@given(st.lists(message_ids, max_size=40), message_ids, tricky)
@example([], "<" + "A1B2C3D4" * 6 + "@AB6PR11MB4426.namprd11.prod.outlook.com>", "long")
def test_reply_keeps_the_whole_thread(references, message_id, subject):
    raw = (f"From: s@example.com\r\nMessage-ID: {message_id}\r\n"
           + (f"References: {chr(13) + chr(10) + ' '}{(chr(13) + chr(10) + ' ').join(references)}\r\n" if references else "")
           + f"Subject: {text.one_line(subject)}\r\n\r\nhi").encode()
    data = mail.build_reply(ME, mail._parse(raw), "ok").as_bytes()
    head = data.split(b"\n\n")[0]
    assert max(map(len, head.split(b"\n"))) <= 998
    unfolded = dict(x.split(": ", 1) for x in re.sub(r"\r?\n(?=[ \t])", "", head.decode()).splitlines())
    assert unfolded["In-Reply-To"].split() == [message_id]
    assert unfolded["References"].split() == [*references, message_id]


@tries(300)
@given(st.binary(max_size=60), st.sampled_from([b"From", b"Subject", b"Date", b"Content-Type", b"To"]), st.binary(max_size=60))
def test_any_email_can_be_shown_safely(value, header, body):
    msg = mail._parse(header + b": " + value + b"\r\n\r\n" + body)
    assert not unsafe(mail.body_text(msg)) and not unsafe(text.one_line(msg["From"]))
    mail._date(msg).astimezone()


# ---- calendar ----
ZONES = ["America/Los_Angeles", "Asia/Tokyo", "Asia/Kathmandu", "Pacific/Kiritimati", "Etc/GMT+12",
         "Australia/Lord_Howe", "Africa/Cairo", "Europe/London", "UTC"]
QUARTER = timedelta(minutes=15)


@contextmanager
def local_zone(name):
    try:
        with patch.dict(os.environ, TZ=name):
            time.tzset()
            yield ZoneInfo(name)
    finally:
        time.tzset()


def model_days(start, end, here):
    """Local days touched by [start, end), found by walking through it a quarter hour at a time."""
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    days, now = {start.astimezone(here).date()}, start
    while now < end:
        days.add(now.astimezone(here).date())
        now += QUARTER
    return days


def exists(moment):
    """False for wall times skipped when clocks go forward."""
    return moment.astimezone(timezone.utc).astimezone(moment.tzinfo).replace(tzinfo=None) == moment.replace(tzinfo=None)


@tries(300)
@given(st.sampled_from(ZONES), st.sampled_from(ZONES),
       # Around ordinary days and the days clocks change in these zones.
       st.sampled_from([date(2026, 3, 8), date(2026, 11, 1), date(2026, 4, 5), date(2026, 10, 4), date(2026, 3, 29),
                        date(2026, 4, 24), date(2026, 10, 30), date(2026, 12, 31), date(2028, 2, 28)]),
       st.integers(-4 * 96, 4 * 96), st.integers(0, 3 * 96), st.sampled_from([0, 0, 1, 2, 7]))
def test_timed_events_match_a_simple_model(here, there, today, offset, length, every):
    """One event, or five repeats at the same wall time, written in its own zone."""
    zone = ZoneInfo(there)
    first = datetime.combine(today, datetime.min.time()) + offset * QUARTER
    if every:
        length = length % 12
    starts = [(first + timedelta(days=every * i)).replace(tzinfo=zone) for i in range(5 if every else 1)]
    ends = [(s.replace(tzinfo=None) + length * QUARTER).replace(tzinfo=zone) for s in starts]
    assume(all(map(exists, starts + ends)))
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:x", "BEGIN:VEVENT", "UID:1", "SUMMARY:E",
             f"DTSTART;TZID={there}:{starts[0]:%Y%m%dT%H%M%S}", f"DTEND;TZID={there}:{ends[0]:%Y%m%dT%H%M%S}",
             *([f"RRULE:FREQ=DAILY;INTERVAL={every};COUNT=5"] if every else []), "END:VEVENT", "END:VCALENDAR", ""]
    with local_zone(here) as local:
        found = calendar_rows.events("\r\n".join(lines).encode(), "c", today)
        expected = Counter()
        for s, e in zip(starts, ends):
            for day in model_days(s, e, local) & {today, today + timedelta(days=1)}:
                begins = s.astimezone(local)
                expected[day, f"{begins:%I:%M %p}" if begins.date() == day else ""] += 1
    got = Counter()
    for day, _, when, *_ in found:
        got[day, (re.match(r"(?:From )?(\d\d:\d\d [AP]M)", when) or ["", ""])[1]] += 1
    # An event filling the whole day from midnight may say "All day" instead of its time.
    assert Counter(d for d, _ in got.elements()) == Counter(d for d, _ in expected.elements())
    assert got == expected


def test_every_short_all_day_event():
    """Exhaustive: starts from 4 days before today to 3 after, lasting 1 to 5 days, or with no end."""
    today = date(2026, 12, 31)
    for start, length in itertools.product(range(-4, 4), range(6)):
        first = today + timedelta(days=start)
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:x", "BEGIN:VEVENT", "UID:1", "SUMMARY:E",
                 f"DTSTART;VALUE=DATE:{first:%Y%m%d}",
                 *([f"DTEND;VALUE=DATE:{first + timedelta(days=length):%Y%m%d}"] if length else []),
                 "END:VEVENT", "END:VCALENDAR", ""]
        found = calendar_rows.events("\r\n".join(lines).encode(), "c", today)
        covered = {first + timedelta(days=n) for n in range(max(1, length))}
        assert [(f[0], f[2]) for f in found] == [
            (d, "All day") for d in (today, today + timedelta(days=1)) if d in covered], (start, length)


def test_duration_across_a_clock_change_is_exact():
    """Two hours from 1 AM end at 4 AM on the day clocks skip 2 AM."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:x", "BEGIN:VEVENT", "UID:1", "SUMMARY:E",
             "DTSTART;TZID=America/Los_Angeles:20260308T010000", "DURATION:PT2H", "END:VEVENT", "END:VCALENDAR", ""]
    with local_zone("America/Los_Angeles"):
        found = calendar_rows.events("\r\n".join(lines).encode(), "c", date(2026, 3, 8))
    assert [f[2] for f in found] == ["01:00 AM - 04:00 AM"]
