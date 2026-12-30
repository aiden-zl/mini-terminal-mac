"""Rules behind the problems in review 6, over many orders of commands and keys. All accounts, sites and people are fake."""
import asyncio
import itertools
import random
import threading
import time
from collections import Counter
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from test_properties import Headless, Widget
from test_review3 import HOME, JOBS, listed, raw, run  # noqa: F401  (run is a fixture: the app with fakes)
from test_review6 import late_account, need
from textual import events
from textual.widgets import Input, TextArea

from mini_terminal import config, weather
from mini_terminal.dm import Unconfirmed



# ---- going back: no second Enter opens or sends anything ----
async def drafted(d, key):
    await d.email()
    await d.type("reply")
    await d.pilot.press("x", key)


async def stopped(d):
    await d.list()
    d.hold("read")
    await d.type("2")


async def failed_chat(d):
    await d.list("discord")
    d.world.fail["open_chat"] = RuntimeError("The page was slow.")
    await d.type("2")
    await d.until(lambda: d.app.problem)


async def opening_chat(d):
    await d.list("discord")
    d.hold("open_chat")
    await d.type("2")
    await d.until(lambda: d.world.opened)


async def found_people(d):
    d.world.mails = [listed("1", "Sam Aaa"), listed("2", "Sue Bbb"), listed("3", "Bo")]
    await d.list()
    await d.type("email s")


async def found_chats(d):
    await d.list("discord")
    await d.type("open dm with sa")


async def writing(d):
    await d.list()
    await d.type("email bo")
    await d.pilot.press("x", "tab", "y")


GOING_BACK = {
    "an email": (lambda d: d.email(), "back"), "an email, Esc": (lambda d: d.email(), "escape"),
    "an email opening": (stopped, "back"), "an email opening, Esc": (stopped, "escape"),
    "a choice of people": (found_people, "back"), "a choice of people, Esc": (found_people, "escape"),
    "a choice of chats": (found_chats, "back"), "a choice of chats, Esc": (found_chats, "escape"),
    "a chat": (lambda d: d.chat(), "/back"), "a chat, Esc": (lambda d: d.chat(), "escape"),
    "a chat opening": (opening_chat, "/back"), "a chat that failed": (failed_chat, "/back"),
    "a new email, Esc": (writing, "escape"), "a new email, sent": (writing, "ctrl+s"),
}


@pytest.mark.parametrize("place", GOING_BACK)
def test_after_going_back_and_reading_one_enter_gets_in(run, place):
    """The only Enter since going back, so nothing before it can have restarted the half second."""
    reach, back = GOING_BACK[place]

    async def go(d):
        await reach(d)
        if back.strip("/") == "back":
            await d.type(back)
        else:
            await d.pilot.press(back)
        await d.until(lambda: len(d.app.screen_stack) == 1)
        for gate in d.world.gates.values():
            gate.set()
        told = lambda: (d.world.read[:], d.world.opened[:], len(d.app.screen_stack))  # noqa: E731
        before, now = told(), d.app.clock
        await d.pilot.pause(0.05)
        d.app.clock = lambda: now() + 0.6
        await d.pilot.press("enter")
        await d.until(lambda: told() != before)
    run(go)


async def late_enter(d, ago):
    """An Enter that has waited this long for the app."""
    key = events.Key("enter", "\r")
    key.time = time.monotonic() - ago
    d.app.post_message(key)
    await asyncio.sleep(0.01)


@pytest.mark.parametrize("held", [False, True], ids=["twice", "held down"])
@pytest.mark.parametrize("place", GOING_BACK)
def test_no_second_enter_after_going_back_opens_anything_but_a_later_one_does(run, place, held):
    """Pressed twice, with the app stuck for longer than half a second in between; or held down for 2 seconds."""
    reach, back = GOING_BACK[place]

    async def go(d):
        await reach(d)
        now = [d.app.clock() + 5]
        d.app.clock = lambda: now[0]
        told = lambda: (d.world.read[:], d.world.opened[:], d.world.sent[:], len(d.app.screen_stack))  # noqa: E731
        if back.strip("/") == "back":
            d.box.value = back
            await d.pilot.press("enter")
        else:
            await d.pilot.press(back)
        await d.until(lambda: len(d.app.screen_stack) == 1)
        before = told()
        need(d.app.list_showing(), "not a list")
        for _ in range(40 if held else 1):
            now[0] += 0.05 if held else 3
            await late_enter(d, 0 if held else 2.9)
        assert told() == before and d.app.list_showing()
        for gate in d.world.gates.values():
            gate.set()
        now[0] += 0.6
        await d.pilot.press("enter")
        await d.until(lambda: told() != before)
    run(go)


def test_an_enter_pressed_before_the_list_was_drawn_opens_nothing(run):
    """However long drawing takes: the user couldn't have seen the list yet."""
    async def go(d):
        await d.chat()
        now, real, draw, waiting = [d.app.clock()], d.app.call_after_refresh, d.app._display, []
        d.app.clock = lambda: now[0]
        d.app.call_after_refresh, d.app._display = waiting.append, lambda *args: None
        await d.type("/back")
        now[0] += 3
        await d.pilot.press("enter")
        assert d.world.opened == ["Sam"] and d.app.list_showing()
        d.app.call_after_refresh, d.app._display = real, draw
        for drawn in waiting:
            drawn()
        now[0] += 0.6
        await d.pilot.press("enter")
        await d.until(lambda: d.world.opened == ["Sam", "Sam"])
    run(go)


# ---- keys typed ahead of a busy app ----
KEYS = [*"abc" * 2, "enter", "enter", "tab", "tab", "shift+tab", "backspace"]


def typed(keys, new):
    """What a box for a new email, or a reply, should hold after these keys: (subject, text)."""
    boxes = ["heading", "subject", "text"] if new else ["heading", "text"]
    held, focus, selected = {"subject": "", "text": ""}, boxes[1], False
    keys = list(keys)
    while keys and keys[0] == "enter":  # second presses of the one that opened it
        keys.pop(0)
    for key in keys:
        if key in ("tab", "shift+tab") or key == "enter" and focus == "subject":
            focus = boxes[(boxes.index(focus) + (-1 if key == "shift+tab" else 1)) % len(boxes)]
            selected = focus == "subject"  # Textual selects a line that gets the focus, so typing replaces it
            continue
        if focus == "heading":
            focus = "text"
        before = "" if selected else held[focus]
        held[focus] = (held[focus][:-1] if not selected else "") if key == "backspace" else before + (
            "\n" if key == "enter" else key)
        selected = False
    return held["subject"], held["text"]


async def hurry(d, chance, *keys):
    """Keys posted without waiting for the app, which gets a moment to work now and then."""
    letters = {"space": " ", "enter": "\r", "tab": "\t"}
    for key in keys:
        d.app.post_message(events.Key(key, key if len(key) == 1 else letters.get(key)))
        while chance.random() < 0.5:
            await asyncio.sleep(chance.choice([0, 0, 0, 0.001]))


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("new", [False, True], ids=["reply", "new email"])
def test_keys_reach_an_email_box_in_the_order_typed(run, new, seed):
    """25 random orders of up to 12 keys for each seed, started before the box opens. Esc then keeps what is there."""
    chance = random.Random(seed)

    async def go(d):
        await d.email()
        if new:
            await d.type("back")
        for _ in range(25):
            keys = chance.choices(KEYS, k=chance.randrange(1, 13))
            d.app.drafts.clear(), d.app.drafted.clear(), d.app.new_drafts.clear()
            await hurry(d, chance, *(*"email", "space", *"bo") if new else "reply")
            await hurry(d, chance, "enter", *keys, "escape")
            await d.until(lambda: len(d.app.screen_stack) == 1 and d.app.drafts | d.app.new_drafts)
            assert not d.app._exit and not d.world.emails
            [draft] = (d.app.new_drafts if new else d.app.drafts).values()
            assert (draft if new else ("", draft)) == typed(keys, new), keys
            assert d.box.value == ""
    run(go)


def test_typing_goes_to_the_email_also_after_tab_and_a_pasted_text_too(run):
    async def go(d):
        await d.email()
        await d.type("reply")
        await d.pilot.press("a", "tab", "b", "shift+tab")
        d.app.post_message(events.Paste("c"))
        await d.pilot.pause(0.05)
        d.app.screen.set_focus(None)  # as after a click beside the boxes
        await d.pilot.press("d")
        assert d.app.screen.query_one(TextArea).text == "abcd"
    run(go)


def test_a_message_entered_before_the_chat_could_be_seen_is_not_sent(run):
    """The chat opens, but drawing it takes long."""
    async def go(d):
        await d.list("discord")
        real, draw, waiting = d.app.call_after_refresh, d.app._display, []
        d.app.call_after_refresh, d.app._display = waiting.append, lambda *args: None
        await d.type("2")
        await d.until(lambda: d.app.chat_ready)
        await d.type("hello")
        assert d.world.sent == [] and "Press Enter again" in d.status and d.box.value == "hello"
        d.app.call_after_refresh, d.app._display = real, draw
        for drawn in waiting:
            drawn()
        await d.pilot.press("enter")
        await d.until(lambda: d.world.sent == [("Sam", "hello")])
    run(go)


@pytest.mark.parametrize("size", [(80, 24), (40, 15)])
@pytest.mark.parametrize("new", [False, True], ids=["reply", "new email"])
def test_the_hints_of_an_email_box_fit(run, new, size):
    if not new:
        run.world.letters["2"] = raw("2", extra="Reply-To: " + ", ".join(f"p{n}@department{n}.example.com" for n in range(30)) + "\r\n")

    async def go(d):
        await d.email()
        if new:
            await d.type("back")
        await d.type("email bo" if new else "reply")
        await d.pilot.pause(0.1)
        assert "keeps your draft." in d.drawn and (new or "shows every address." in d.drawn)
        d.app.screen.query_one(TextArea).text = "some words"
        d.app.screen.opened.at = float("inf")
        await d.pilot.press("ctrl+s")
        await d.pilot.pause(0.05)
        assert "press Ctrl+S again." in d.drawn and "omewords" in d.drawn.replace(" ", "") and not d.world.emails
        assert not new or d.app.screen.query_one(Input).region.height
    run(go, size)


def test_keys_the_command_line_hands_over_late_still_come_first(run):
    """It is stuck when the box opens, and more is typed then."""
    async def go(d):
        await d.email()
        for key in (*"reply", "enter"):
            d.box.post_message(events.Key(key, "\r" if key == "enter" else key))
        d.box.call_later(asyncio.sleep, 0.3)
        for key in "ab":
            d.box.post_message(events.Key(key, key))
        await d.until(lambda: len(d.app.screen_stack) == 2)
        await d.pilot.press(*"cd")
        await d.pilot.pause(0.4)
        assert d.app.screen.query_one(TextArea).text == "abcd"
    run(go)


@pytest.mark.parametrize("seed", range(4))
def test_messages_typed_ahead_are_sent_as_typed_corrections_included(run, seed):
    """20 random orders for each seed, of up to 12 keys and an Enter in an open chat. Backspace used to come after later letters."""
    chance = random.Random(seed)

    async def go(d):
        await d.chat()
        for _ in range(20):
            keys, text = chance.choices([*"abc" * 2, "backspace", "left", "delete", "up"], k=chance.randrange(1, 13)), ""
            at = 0
            for key in keys:
                if key == "backspace":
                    text, at = text[:max(at - 1, 0)] + text[at:], max(at - 1, 0)
                elif key == "delete":
                    text = text[:at] + text[at + 1:]
                elif key == "left":
                    at = max(at - 1, 0)
                elif key != "up":
                    text, at = text[:at] + key + text[at:], at + 1
            d.world.sent.clear()
            await hurry(d, chance, *keys, "enter", "z")
            await d.until(lambda: d.box.value == "z" and not d.app.sending)
            assert d.world.sent == [("Sam", text)] * bool(text), keys
            d.box.value = ""
    run(go)


def test_an_arrow_pressed_after_enter_does_not_change_what_enter_opens(run):
    async def go(d):
        await d.list()
        await d.pilot.pause(0.6)
        for key in ("enter", "down"):
            d.app.post_message(events.Key(key, "\r" if key == "enter" else None))
        await d.until(lambda: d.world.read)
        assert d.world.read == ["1"]
    run(go)


def test_a_question_is_not_answered_by_a_key_pressed_before_it_was_asked(run):
    """Ctrl+Q and Ctrl+S twice, with the app stuck for 3 seconds in between."""
    async def go(d):
        now, waited = [d.app.clock()], 0
        d.app.clock = lambda: now[0]

        async def press(name):
            key = events.Key(name, None)
            key.time = time.monotonic() - waited
            d.app.post_message(key)
            await d.pilot.pause(0.05)
        await d.list()
        await d.type("email bo")
        d.app.screen.query_one(TextArea).text = "hi"
        for ago, sent in ((0, 0), (2.9, 0), (0, 1)):
            waited = ago
            await press("ctrl+s")
            assert len(d.world.emails) == sent
            now[0] += 3
        await d.type("email bo")
        d.app.screen.query_one(TextArea).text = "hi again"
        await d.pilot.press("escape")
        for ago, gone in ((0, False), (2.9, False), (0, True)):
            waited = ago
            await press("ctrl+q")
            assert bool(d.app._exit) == gone
            now[0] += 3
    run(go)


# ---- what comes late ----
class Rows(Widget):
    """A list that keeps its rows, as Textual's does."""
    rows = ()

    def clear_options(self):
        self.rows = []

    def add_options(self, rows):
        self.rows = [*self.rows, *map(str, rows)]

    def replace_option_prompt_at_index(self, i, row):
        self.rows[i] = str(row)

    def render(self):
        return self.shown


class Window(Headless):
    """While a box for an email is open, only Esc reaches the app."""
    size, screen_stack = SimpleNamespace(width=100), ()

    def __init__(self):
        super().__init__()
        self.screen_stack = [None]

    def push_screen(self, box, closed):
        self.screen_stack.append(closed)


class Inbox:
    """The real screen on a made-up Gmail. Every load brings a new first email, so a number is worth another email each time.
    What the user could see is noted at each Enter, and compared with what is opened."""

    def __init__(self):
        self.app = app = Window()
        app.widgets.update({k: Rows() for k in ("#list", "#status")})
        app.cfg = {"accounts": [HOME, JOBS], "calendars": [], "city": None}
        self.time, app.clock = 0, lambda: self.time
        self.loads, self.jobs, self.opened, self.saved = 0, [], [], []
        self.popped, self.quiet = [], 0  # until when an empty Enter must do nothing
        app.notify = lambda message, **k: self.popped.append(message)
        app.load = lambda name, ticket: self.jobs.append(lambda: self.load(name, ticket))
        app.fetch_mail = lambda item, ticket: (self.opened.append(item.uid), self.jobs.append(
            lambda: ticket == app.ticket and app.got_mail(item, raw(item.uid), f"Body {item.uid}")))
        app.set_city = lambda name, number, looking: self.jobs.append(
            lambda: number == app.city_ticket and app.got_city(looking, {"name": name}, None))
        app.go_home()
        self.command("open gmail")
        self.result()

    def load(self, name, ticket):
        if name == "gmail":
            self.loads += 1
            first = [listed(f"{self.loads}{n}", f"Sam {n}") for n in "ab"]
            self.app.got_mails(ticket, first, [], ["jobs"])
            self.jobs.append(lambda: self.refused(ticket, first))
        elif ticket == self.app.ticket:
            self.app.show(name, "sunny")

    def refused(self, ticket, mails):
        """The second account fails. Unless its list was left or loaded again, that must be on the screen at once."""
        current, popped = self.app.opened == "gmail" and self.app.inbox == ticket, len(self.popped)
        self.app.got_mails(ticket, mails, ["jobs: login refused"], [])
        assert not current or "refused" in self.seen()[2] + "".join(self.popped[popped:]), "nobody was told"

    def seen(self):
        app = self.app
        page = app.widgets["#list"].rows if app.list_showing() else app.widgets["#text"].shown
        return app.widgets["#title"].shown, list(page), app.widgets["#status"].shown

    def enter(self, after):
        if len(self.app.screen_stack) > 1:
            return
        self.time += after
        box, listing, opened = self.app.widgets["#command"], self.app.list_showing(), len(self.opened)
        line, rows, at = box.value.strip(), self.app.widgets["#list"].rows, self.app.widgets["#list"].highlighted
        mails = listing and self.seen()[0].startswith("gmail (")
        self.app.on_input_submitted(SimpleNamespace(value=box.value, input=box))
        if not line and self.time < self.quiet:
            assert len(self.opened) == opened, "an Enter that came too soon opened something"
        for uid in self.opened[opened:]:
            row = int(line.split()[-1]) - 1 if line else at
            assert mails and rows[row].endswith(f"Subject {uid}"), "opened something else than the row on the screen"
        if line and len(self.opened) == opened or not line and self.time < self.quiet:
            self.quiet = self.time + 0.5

    def command(self, line):
        if len(self.app.screen_stack) > 1:
            return
        self.app.widgets["#command"].value = line
        self.enter(1)

    def escape(self):
        self.time += 1
        if len(self.app.screen_stack) > 1:
            self.app.screen_stack[-1]((False, "", "a draft"))
            self.app.screen_stack.pop()
        else:
            self.app.action_back()
        self.quiet = self.time + 0.5

    def result(self):
        """The oldest job ends. It may only change a page that says it is waiting for this, or add rows to a list."""
        if not self.jobs:
            return
        typed, (title, page, status) = self.app.widgets["#command"].value, self.seen()
        waits = "".join(page) == "Loading..." or status.startswith("Looking") or self.app.opening == self.app.ticket
        self.jobs.pop(0)()
        now = self.seen()
        assert len(self.app.screen_stack) == 1 or self.app.opened == "gmail", "gmail was closed behind an open box"
        if not waits and title != "weather":
            assert now[1][:len(page)] == page and now[0].split(" (")[0] == title.split(" (")[0], "the page changed by itself"
        if now[1][:len(page)] != page and self.app.list_showing():
            self.quiet = self.time + 0.5
            assert not typed.isdecimal() or not self.app.widgets["#command"].value, "a number for the old list is still there"

    def type(self, text):
        if len(self.app.screen_stack) == 1:
            self.app.widgets["#command"].value = text


STEPS = {
    "2": lambda s: s.command("2"), "back": lambda s: s.command("back"), "escape": Inbox.escape,
    "refresh": lambda s: s.command("refresh"), "email sam": lambda s: s.command("email sam"),
    "help": lambda s: s.command("help"), "city": lambda s: s.command("city Paris"), "type 1": lambda s: s.type("1"),
    "enter": lambda s: s.enter(1), "quick enter": lambda s: s.enter(0.1), "result": Inbox.result,
}


@pytest.mark.parametrize("first", STEPS)
def test_every_short_order_of_commands_and_late_results_in_gmail(first):
    """Exhaustive: from a list with one account still to come, every order of 4 of these 11 steps, with 0 to 3 more results after it."""
    saved, opened = [], Counter()
    with patch.object(config, "load", lambda: {"accounts": [], "calendars": [], "city": None}), patch.object(
            config, "set_city", lambda city: saved.append(city["name"]) or {"accounts": [HOME, JOBS], "calendars": [], "city": city}):
        for steps in itertools.product([first], *[STEPS] * 3):
            saved.clear()
            s = Inbox()
            for step in steps:
                STEPS[step](s)
            while s.jobs:
                s.result()
            assert bool(saved) == bool(s.app.city_ticket), "a city that was found wasn't saved"
            opened[bool(s.opened)] += 1
    assert opened.total() == 11 ** 3
    assert opened[True] > 50 or first in ("back", "escape", "refresh")  # these leave the list, and few steps are left


def test_an_account_that_fails_while_choosing_a_person_is_mentioned_and_the_choice_stays(run, monkeypatch):
    arrives = late_account(monkeypatch, ["jobs: login refused"])

    async def go(d):
        await d.list()
        await d.type("email sam")
        assert len(d.rows) == 1 and "Still waiting for jobs, so someone may be missing." in d.drawn
        arrives.set()
        await d.until(lambda: "refused" in d.app.inbox_note)
        await d.pilot.pause(0.1)
        assert "login refused" in d.drawn and d.app.contacts and "All accounts have answered." in d.status
        assert "Still waiting" not in d.drawn
    run(go, (80, 24))


def test_an_error_the_status_line_shows_is_not_popped_up_too(run, monkeypatch):
    arrives = late_account(monkeypatch, ["jobs: login refused"])

    async def go(d):
        await d.list()
        arrives.set()
        await d.until(lambda: "refused" in d.status)
        assert not d.app._notifications
    run(go)


def test_a_draft_shows_in_the_choice_as_soon_as_its_box_closes(run):
    config.save({"accounts": [HOME, JOBS]})

    async def go(d):
        await d.list()
        await d.type("email kim@example.com")
        await d.type("2")
        await d.pilot.press("a", "escape")
        await d.pilot.pause()
        assert ["Draft: " in row for row in d.rows] == [False, True]
        await d.type("2")
        await d.pilot.press("backspace", "escape")
        await d.pilot.pause()
        assert not any("Draft: " in row for row in d.rows)
    run(go)


@pytest.mark.parametrize("line", ["1", "open 1", " 2 "])
def test_a_number_for_a_list_that_was_replaced_is_cleared_and_other_words_stay(run, line):
    async def go(d):
        await d.list()
        for typed, left in ((line, ""), ("email bo", "email bo")):
            d.box.value = typed
            d.app.open_app("gmail")
            await d.until(d.app.list_showing)
            assert d.box.value == left
    run(go)


# ---- hints fit ----
async def hint_city(d):
    found = threading.Event()
    with patch.object(weather, "find_city", lambda name: found.wait(8) and {"name": "Llanfairpwllgwyngyllgogerychwyrndrobwll"}):
        await d.type("city Llanfair")
        await d.list()
        found.set()
        await d.until(lambda: d.app._notifications)


async def hint_unconfirmed(d):
    d.world.list[1:2] = [type(d.world.list[1])("2", "Sam " + "Lee" * 30)]
    await d.chat()
    d.world.fail["send"] = Unconfirmed("The message didn't show up as sent. " + "And more. " * 9)
    await d.type("dinner?")
    await d.until(lambda: not d.app.sending)


async def hint_opening(d):
    await d.list("discord")
    d.hold("open_chat")
    await d.type("2")
    await d.type("hello")


async def hint_help(d):
    await failed_chat(d)
    d.world.fail.clear()
    d.app.not_sent["discord", "2"] = ["x"]
    await d.type("/help")


HINTS = {
    "a city found late": (hint_city, "To see its weather: open weather"),
    "an unconfirmed message": (hint_unconfirmed, "Check Discord itself before sending it again."),
    "a chat still opening": (hint_opening, "Press Enter again when it's ready."),
    "/help in a chat that failed": (hint_help, "Nothing can be sent: this chat isn't open."),
    "refresh with nothing open": (lambda d: d.type("refresh"), "Type, for example: open gmail"),
    "3 with nothing open": (lambda d: d.type("3"), "Type, for example: open gmail"),
    "open 3 with nothing open": (lambda d: d.type("open 3"), "Type, for example: open gmail"),
}


@pytest.mark.parametrize("size", [(80, 24), (40, 15)])
@pytest.mark.parametrize("hint", HINTS)
def test_a_new_hint_fits(run, hint, size):
    reach, words = HINTS[hint]

    async def go(d):
        await reach(d)
        await d.pilot.pause(0.1)
        shown = d.drawn.split()
        assert all(word in shown for word in words.split())
        assert all(toast.region in d.app.screen.region for toast in d.app.screen.query("Toast"))
    run(go, size)


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("name", ["email sam", "email zoe"])
def test_the_hints_about_an_account_still_to_come_fit(run, monkeypatch, name, fails):
    arrives = late_account(monkeypatch, ["jobs: login refused"] if fails else ())

    async def go(d):
        await d.list()
        await d.type(name)
        await d.pilot.pause(0.1)
        assert "Still waiting for jobs, so someone may be missing." in d.drawn
        arrives.set()
        await d.until(lambda: not d.app.waiting)
        await d.pilot.pause(0.1)
        assert name != "email sam" or "type back and search again." in d.drawn
    run(go, (40, 15))


def test_more_frames_after_the_first_do_not_make_an_email_box_look_newer(run):
    """On a busy Mac many frames can follow before Textual calls back. Someone who saw the first may send."""
    async def go(d):
        await d.email()
        waiting, d.app.call_after_refresh = [], lambda done: waiting.append(done)
        await d.type("reply")
        await d.pilot.press("a", "ctrl+s")
        await d.until(lambda: d.world.emails)
    run(go)


def test_time_that_drawing_takes_does_not_count_as_time_to_read(run):
    """The list takes 3 seconds to draw. An Enter pressed just after it appears is still too soon."""
    async def go(d):
        await d.chat()
        now, draw = [d.app.clock()], d.app._display
        d.app.clock = lambda: now[0]

        def slowly(*args):
            if d.app.list_showing() and not slow:
                slow.append(1)
                now[0] += 3
            draw(*args)
        slow, d.app._display = [], slowly
        await d.type("/back")
        await d.until(lambda: slow)
        await d.pilot.press("enter")
        assert d.world.opened == ["Sam"] and d.app.list_showing()
    run(go)


def test_a_half_drawn_frame_does_not_count(run):
    """One that was due anyway, just before the widgets have taken in what they were told to show."""
    async def go(d):
        await d.list()
        d.app.query_one("#text").update("half_drawn")
        new = d.app.shown()
        d.app._display(d.app.screen, "")
        assert new.at == float("inf")
        await d.until(lambda: new.at < float("inf"))
    run(go)
