"""Hidden rules of the newer code: proved over a small complete space, or shown broken by a counterexample.

Everything is fake: no account, site, browser, Keychain or settings folder is used. A test is called a proof
only if it runs every case of the space its docstring states. Where a rule has a known counterexample, the proof
leaves out exactly that kind of case, and a strict expected failure pins it down.
"""
import copy
import fcntl
import io
import itertools
import os
import re
from collections import Counter
from contextlib import contextmanager, redirect_stdout, suppress
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import keyring
import pytest
from greenlet import getcurrent, greenlet  # comes with playwright
from keyring.errors import KeyringError, PasswordDeleteError
from playwright import sync_api

# Imported here because conftest.py blocks importing the backends inside a test.
from mini_terminal import browser, cal, check, cli, config, discord_dm, instagram, mail
from mini_terminal.discord_dm import Discord
from mini_terminal.dm import Chat, NotSent, NotSignedIn
from mini_terminal.instagram import Instagram
from test_properties import local_zone

REAL_FLOCK = fcntl.flock
DEEP = bool(int(os.environ.get("PROPERTY_SEARCH", "0")))  # also run the larger spaces


@pytest.fixture(autouse=True)
def nothing_real(monkeypatch):
    def blocked(*a, **k):
        raise AssertionError("a test tried to use something real")
    for module, name in ((mail.imaplib, "IMAP4_SSL"), (mail.smtplib, "SMTP_SSL"), (httpx, "get"), (browser, "login"),
                         (browser.subprocess, "run"), (sync_api, "sync_playwright"), (keyring, "get_password"),
                         (keyring, "set_password"), (keyring, "delete_password")):
        monkeypatch.setattr(module, name, blocked)


# ---- the two DM sites, on a stand-in for Chrome ----
SAM, BOB = Chat("101", "Sam Lee"), Chat("102", "Bob Ray")
PEOPLE = {c.id: c.name for c in (SAM, BOB)}
TEXT, PRIVATE = "hi there", "Zebulon Quux: my secret"
BASE = "http://127.0.0.1:9"
ACTS = {"goto", "click", "press", "type", "fill", "scroll"}  # the rest only look
# What can go wrong at any one use of the page. "dead" and "stuck" last: the page never answers again, or never again
# shows anything but a chat. The last two act on the page first and then fail, or do nothing.
FAULTS = ("sign-in address", "sign-in box", "error", "timeout", "closed", "dead", "other chat", "stuck", "error after", "ignored")


class Gone(sync_api.Error):
    pass


Gone.__name__, Gone.__module__ = "TargetClosedError", "playwright._impl._errors"  # as the backends know it


class World:
    """A site, and Chrome showing it. Every use of the page goes through touch(), which counts it and can make it
    fail. What the stand-in doesn't know is noted in unknown, so a new way to use the page can't go unseen.
    """

    def __init__(self, site, text=None):
        self.site, self.say = site, text or {}
        self.private = self.say.get("error", PRIVATE)
        self.now, self.touches, self.log = 1000.0, 0, []
        self.fault_at, self.fault = -1, None
        self.sign_in, self.dead, self.stuck = None, False, False
        self.screen = "blank"  # or home, 101, 102
        self.boxes, self.sent, self.enters, self.landed = {"101": "", "102": ""}, [], [], []
        self.launches, self.is_open, self.saw_sign_in = 0, False, None
        self.page = None
        self.changed = None  # the use of the page, in this step, at which a sign-in page or another chat came up by itself
        self.stale = False  # whether Enter was pressed although that had happened before the last wait or typing
        self.mark = 0  # which row was last before sending, on Instagram
        self.unknown = []  # the backends catch exceptions, so these are kept for the test

    # ---- the clock ----
    def monotonic(self):
        return self.now

    # ---- Chrome ----
    def start(self):
        return self

    @property
    def chromium(self):
        return self

    def launch_persistent_context(self, folder, **options):
        self.launches += 1
        self.is_open, self.screen, self.dead = True, "blank", False
        self.boxes = dict.fromkeys(self.boxes, "")
        self.page = Page(self)
        return SimpleNamespace(pages=[self.page], close=self.shut, set_default_timeout=lambda ms: None)

    def shut(self):
        self.is_open = False

    stop = shut

    # ---- the page ----
    def touch(self, kind, act=lambda: None):
        """One use of the page. Gives act()'s result."""
        i, self.touches = self.touches, self.touches + 1
        self.log.append(kind)
        if i == self.fault_at and self.fault in ("sign-in address", "sign-in box", "other chat"):
            self.changed = i
        if not self.is_open:
            raise Gone(self.private)
        fault = self.fault if i == self.fault_at else None
        if fault in ("sign-in address", "sign-in box"):
            self.sign_in = fault
        elif fault == "closed":
            self.is_open = False
            raise Gone(self.private)
        elif fault == "dead":
            self.dead = True
        elif fault == "other chat":
            self.show("102")
        elif fault == "stuck":
            self.show(self.chat or "102")
            self.stuck = True
        elif fault == "error":
            raise sync_api.Error(self.private)
        if fault == "timeout" or self.dead:
            raise sync_api.TimeoutError(self.private)
        if fault == "ignored" and kind in ACTS:
            return None
        result = act()
        if fault == "error after":
            raise sync_api.Error(self.private)
        return result

    def show(self, screen):
        if not self.stuck or self.screen == "blank":
            self.screen = "102" if self.stuck and screen == "home" else screen

    def saw(self, sign):
        if sign and self.saw_sign_in is None:
            self.saw_sign_in = len(self.log)
        return sign

    @property
    def chat(self):
        """The chat the page shows, if any. A sign-in page shows none; a security check may lie over one."""
        return self.screen if self.screen in PEOPLE and self.sign_in != "sign-in address" else ""

    def address(self):
        if self.screen == "blank":
            return "about:blank"
        if self.sign_in == "sign-in address":
            self.saw(True)
            return BASE + ("/login" if self.site == "discord" else "/accounts/login/")
        if self.site == "discord":
            return BASE + discord_dm.HOME + (f"/{self.chat}" if self.chat else "")
        return BASE + (f"/direct/t/{self.chat}/" if self.chat else "/direct/inbox/")

    def type(self, text):
        if self.chat:
            self.boxes[self.chat] = text

    def key(self, key, chat):
        if key == "Enter":
            self.landed.append(chat)
            if self.boxes[chat]:
                self.sent.append((chat, self.boxes[chat]))
                self.boxes[chat] = ""
        elif key == "Backspace":
            self.boxes[chat] = ""

    def name(self, chat):
        return self.say.get(chat, PEOPLE[chat])

    def messages(self, chat):
        """(id, sender, text) of each message shown."""
        me = self.say.get("me", "Me Myself")
        return [(4_194_305, self.name(chat), self.say.get("text", "hello")),
                *((4_194_310 + i, me, text) for i, (where, text) in enumerate(self.sent) if where == chat)]

    # ---- what the backends' own scripts give ----
    def evaluate(self, script):
        if script == discord_dm.READ_PAGE:
            rows = [{"id": f"chat-messages-{self.chat}-{i}", "author": who, "hasBody": True, "text": text, "media": False,
                     "whole": text, "when": "", "sending": False, "failed": False}
                    for i, who, text in (self.messages(self.chat) if self.chat else [])]
            return {"rows": rows, "avatar": "", "panel": self.say.get("me", "Me Myself")}
        if script == instagram.READ:
            self.saw(self.sign_in)
            chat = self.chat
            heads = [f"{self.name(chat)} sent", *["You sent"] * 99] if chat else []
            return {"url": self.address(), "last": self.mark if chat else -1, "challenge": self.sign_in == "sign-in box", "dialog": self.say.get("dialog"), "lists": 1,
                    "chats": [{"href": f"/direct/t/{c}/", "lines": [self.name(c), self.say.get("text", "hello")],
                               "unread": c == "102", "y": 72 * i} for i, c in enumerate(PEOPLE)],
                    "list": None, "more": False,  # short enough not to scroll
                    "panes": [self.name(chat)] if chat else [],
                    "messages": [{"heads": [head], "body": text, "date": "", "rest": "", "mine": i > 0, "later": i > self.mark}
                                 for i, (head, (_, _, text)) in
                                 enumerate(zip(heads, self.messages(chat) if chat else []))],
                    "composers": [self.boxes[chat]] if chat else []}
        if script == check.LANGUAGE:
            return self.say.get("language", "en-us")
        if script == browser.STATUS:
            return 0 if self.screen == "blank" else self.say.get("status", 200)
        self.unknown.append(script)


class Page:
    def __init__(self, world):
        self.w, self.keyboard = world, SimpleNamespace(
            insert_text=lambda text: world.touch("type", lambda: world.type(text)))

    @property
    def url(self):
        return self.w.touch("url", self.w.address)

    def is_closed(self):
        return not self.w.is_open

    def wait_for_timeout(self, ms):
        self.w.now += ms / 1000  # even if it fails, so nothing can wait for ever
        self.w.touch("wait")

    def goto(self, url, **k):
        self.w.now += 0.01
        self.w.touch("goto", lambda: self.w.show(
            next((c for c in PEOPLE if url.endswith(f"{discord_dm.HOME}/{c}")), "home")))
        return SimpleNamespace(status=self.w.say.get("status", 200))

    def evaluate(self, script, arg=None):
        return self.w.touch("read", lambda: self.w.evaluate(script))

    def evaluate_handle(self, script, arg):
        if script == instagram.LAST_ROW:
            def mark():
                self.w.mark = len(self.w.messages(self.w.chat)) - 1 if self.w.chat else 0
            return self.w.touch("read", lambda: (mark(), SimpleNamespace(as_element=lambda: "a row"))[1])
        assert script == instagram.FIND_ROW
        row = Row(self.w, arg[1])
        return self.w.touch("read", lambda: SimpleNamespace(as_element=lambda: row))

    def locator(self, selector):
        return Found(self.w, selector)

    def get_by_role(self, role, name=None, exact=False):
        return Found(self.w, (role, name))


class Row:
    """A chat in Instagram's list."""

    def __init__(self, world, chat):
        self.w, self.chat = world, chat

    def click(self, **k):
        self.w.touch("click", lambda: self.w.show(self.chat))


class Found:
    """What a selector finds, worked out anew at each use, as Playwright's locators do."""

    def __init__(self, world, what):
        self.w, self.what = world, what
        self.first = self.last = self

    def filter(self, **k):
        return self

    def matches(self):
        w, what = self.w, self.what
        if what in (discord_dm.SIGN_IN, discord_dm.DIALOG):
            return int(bool(w.saw(w.sign_in == "sign-in box"))) if what == discord_dm.SIGN_IN else 0
        if w.screen == "blank" or w.sign_in == "sign-in address":
            return 0
        if what in (discord_dm.DM_LIST, discord_dm.HOME_LINK, instagram.INBOX_LINK, discord_dm.PAGE["me"],
                    '[role="navigation"]'):
            return 1
        if what in (discord_dm.DM_LINK, f'a[href^="{discord_dm.HOME}/"]', 'a[href*="/direct/t/"]'):
            return len(PEOPLE)
        if what in (discord_dm.AUTOCOMPLETE, ("button", discord_dm.JUMP), ("heading", None)):
            return 0
        if what == instagram.COMPOSER:
            return bool(w.chat)
        if what == discord_dm.PAGE["row"]:
            return len(w.messages(w.chat)) if w.chat else 0
        for chat in PEOPLE:
            if what == f'{discord_dm.DM_LIST} a[href="{discord_dm.HOME}/{chat}"]':
                return 1
            if what == f'li[id^="chat-messages-{chat}-"]':
                return len(w.messages(chat)) if w.chat == chat else 0
            if what == ("textbox", f"Message @{w.name(chat)}"):
                return int(w.chat == chat)
        if isinstance(what, tuple) and what[0] == "textbox":
            return 0
        w.unknown.append(what)
        return 0

    def need(self):
        if not self.matches():
            raise sync_api.TimeoutError(self.w.private)

    def count(self):
        return self.w.touch("count", self.matches)

    def scroll_into_view_if_needed(self):
        self.w.touch("scroll", self.need)

    def click(self, **k):
        def act():
            self.need()
            if self.what in (discord_dm.HOME_LINK, instagram.INBOX_LINK):
                self.w.show("home")
            elif isinstance(self.what, str):
                self.w.show(re.search(r'/(\d+)"\]$', self.what)[1])
        self.w.touch("click", act)

    def press(self, key, **k):
        def act():
            self.need()
            self.w.key(key, self.w.chat)
        if key == "Enter":
            self.w.enters.append(self.w.chat)
            typed = max(i for i, kind in enumerate(self.w.log) if kind in ("type", "fill", "wait"))
            self.w.stale = self.w.stale or self.w.changed is not None and self.w.changed <= typed
        self.w.touch("press", act)

    def fill(self, text, **k):
        self.w.touch("fill", lambda: (self.need(), self.w.type(text)))

    def element_handle(self, **k):
        return self.w.touch("read", lambda: (self.need(), Box(self.w, self.what, self.w.chat))[1])

    def evaluate(self, script):
        if script in (discord_dm.SCROLL_TOP, discord_dm.SCROLL_DOWN):
            top = script == discord_dm.SCROLL_TOP
            return self.w.touch("scroll", lambda: (self.need(), f"{discord_dm.HOME}/101" if top else False)[1])
        assert script == discord_dm.READ_BOX
        return self.w.touch("read", lambda: (self.need(), [self.w.boxes[self.w.chat], self.what[1]])[1])

    def evaluate_all(self, script):
        assert script == discord_dm.READ_CHATS and self.what == discord_dm.DM_LINK
        return self.w.touch("read", lambda: [
            {"href": f"{discord_dm.HOME}/{c}", "text": self.w.name(c),
             "label": ("unread, " if c == "102" else "") + f"{self.w.name(c)} (direct message)"}
            for c in PEOPLE] if self.matches() else [])


class Box(Found):
    """The message box of one chat itself, which is gone once the page shows another."""

    def __init__(self, world, what, chat):
        super().__init__(world, what)
        self.chat, self.guard = chat, None

    def matches(self):
        return self.w.chat == self.chat and self.w.sign_in != "sign-in address"

    def evaluate_handle(self, script, wanted):
        """The guard: as in the page, it lets Enter through only while the box is right."""
        assert script.startswith("(box, wanted) =>")
        guard = SimpleNamespace(state="waiting" if self.w.touch("read", self.matches) else "wrong")
        guard.evaluate = lambda js: self.w.touch("read", lambda: guard.state)
        return guard


@contextmanager
def standing_in(folder):
    """Both backends on the stand-in, with a clock that only moves when they wait. Gives a function that makes one."""
    clock = SimpleNamespace(world=None)
    time = SimpleNamespace(monotonic=lambda: clock.world.monotonic())
    with (patch.dict(os.environ, MINI_TERMINAL_HOME=str(folder)), patch.object(browser, "in_use", lambda f: False),
          patch.object(browser, "LEAVE_WAIT", 0.1), patch.object(instagram, "SETTLE", 0.1),
          patch.object(discord_dm, "LIST_END", 0.03), patch.object(discord_dm, "LIST_LATE", 0.1),
          patch.object(sync_api, "sync_playwright", lambda: clock.world),
          patch.object(browser, "time", time), patch.object(discord_dm, "time", time),
          patch.object(instagram, "time", time), patch.object(check, "time", time)):
        for site in browser.SITES:
            browser.profile(site).mkdir(parents=True, exist_ok=True)

        def make(site, text=None):
            world = clock.world = World(site, text)
            backend = (Discord(BASE, timeout=0.2, confirm_timeout=0.2) if site == "discord" else
                       Instagram(f"{BASE}/direct/inbox/", timeout=1))
            return world, backend
        yield make


STEPS = {"chats": lambda b: b.chats(), "open Sam": lambda b: b.open_chat(SAM), "open Bob": lambda b: b.open_chat(BOB),
         "read": lambda b: b.messages(), "send": lambda b: b.send(SAM, TEXT), "leave": lambda b: b.leave(),
         "close": lambda b: b.close()}
WAYS_OUT = ("leave", "chats", "close")


def play(world, backend, steps):
    """Run the steps. Gives each broken rule as (rule, step)."""
    broken, stopped, missed = [], False, False
    for step in steps:
        touches, launches, enters = world.touches, world.launches, len(world.enters)
        sent, landed = len(world.sent), len(world.landed)
        world.changed, world.stale = None, False
        error = None
        try:
            STEPS[step](backend)
        except Exception as e:
            error = e
        pressed = len(world.enters) - enters

        def rule(name, holds):
            if not holds:
                broken.append((name, step))
        rule("the stand-in knows everything asked of it", not world.unknown)
        rule("only listing or opening starts Chrome", world.launches == launches or step in ("chats", "open Sam", "open Bob"))
        if stopped:
            rule("nothing touches the page after a stop", (world.touches, world.launches) == (touches, launches))
        if not missed:  # what follows from missing it isn't counted again
            rule("no act after a sign-in page was seen",
                 world.saw_sign_in is None or ACTS.isdisjoint(world.log[max(touches, world.saw_sign_in):]))
            missed = world.saw_sign_in is not None and not stopped and not isinstance(error, NotSignedIn)
            rule("a sign-in page that was seen stops the step", not missed)
        rule("at most one Enter, and only to send", pressed <= (step == "send"))
        rule("Enter only in the right chat", set(world.landed[landed:]) <= {"101"})
        rule("Enter only after a look at the page since typing", not world.stale)
        rule("messages only to the right chat", all(m == ("101", TEXT) for m in world.sent))
        if step == "send":
            rule("a send without an error was sent", error or len(world.sent) == sent + 1)
            rule("no Enter means not sent", pressed or isinstance(error, NotSent))
            rule("an Enter never means not sent", not pressed or not isinstance(error, NotSent))
        if step in WAYS_OUT:
            rule("a way out ends with no chat showing", not (world.is_open and world.chat))
        rule("errors are for the user, without the page's text",
             error is None or isinstance(error, RuntimeError) and PRIVATE not in str(error))
        stopped = stopped or isinstance(error, NotSignedIn)
    return broken


def every_case(make, site, plans, faults=FAULTS):
    """Every plan with every fault at every use of the page, and with none. Gives the number of cases and what broke."""
    cases, broken = 0, {}
    for plan in plans:
        world, backend = make(site)
        for found in play(world, backend, plan):
            broken.setdefault((*found, None), (plan, None, ""))
        cases += 1
        for fault, at in itertools.product(faults, range(world.touches)):
            world, backend = make(site)
            world.fault, world.fault_at = fault, at
            for found in play(world, backend, plan):
                broken.setdefault((*found, fault), (plan, at, world.log[at]))
            cases += 1
    return cases, broken


CASES = {"discord": 41_942, "instagram": 29_412}  # so the space can't shrink unnoticed


def plans(steps=2):
    """Every order of up to this many steps, from a closed window and from Sam's open chat."""
    short = [p for n in range(1, steps + 1) for p in itertools.product(STEPS, repeat=n)]
    return short + [("open Sam", *p) for p in short]


@pytest.mark.parametrize("site", ["discord", "instagram"])
def test_site_rules_in_every_short_order_with_every_fault(site, tmp_path):
    """Proof. Every order of one or two of the 7 calls (3 with PROPERTY_SEARCH), from a closed window and with Sam's
    chat open; for each, one of 10 faults at every single use of the page, and none. The rules are in play().
    The page is a stand-in with two chats, so this says nothing about how the real sites behave.
    """
    with standing_in(tmp_path) as make:
        cases, broken = every_case(make, site, plans(3 if DEEP else 2))
    assert not broken, broken
    assert DEEP or cases == CASES[site]


def broken_rules(tmp_path, site, plan, fault, kind, nth=-1):
    """Rules broken when the fault hits the last (or nth) use of this kind in the plan's last step."""
    with standing_in(tmp_path) as make:
        world, backend = make(site)
        play(world, backend, plan[:-1])
        before = world.touches
        play(world, backend, plan[-1:])
        at = [i for i, k in enumerate(world.log) if i >= before and k == kind][nth]
        world, backend = make(site)
        world.fault, world.fault_at = fault, at
        return play(world, backend, plan), world


@contextmanager
def fails():
    """Something inside must break a rule. A changed number of cases alone doesn't count."""
    with pytest.raises(AssertionError) as caught:
        yield
    assert not any("cases" in str(entry.statement) for entry in caught.traceback[1:]), "only the count changed"


def counterexample(why):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=why)


def test_discord_does_not_type_after_seeing_a_security_check(tmp_path):
    """A check appears once the text is in the box. Seen right before Enter; then Cmd+A and Backspace are pressed."""
    broken, world = broken_rules(tmp_path, "discord", ("open Sam", "send"), "sign-in box", "read", 2)
    assert not world.enters and not broken, (broken, world.log[-4:])


@pytest.mark.parametrize("plan, kind, nth", [(("open Sam", "leave"), "count", 0), (("chats", "open Sam"), "url", 1)],
                         ids=["leaving", "opening"])
def test_discord_does_not_load_another_page_over_the_sign_in_page(tmp_path, plan, kind, nth):
    broken, world = broken_rules(tmp_path, "discord", plan, "sign-in address", kind, nth)
    assert "no act after a sign-in page was seen" not in [rule for rule, _ in broken], world.log[-5:]


@pytest.mark.parametrize("site, step, kind, nth", [
    ("discord", "read", "url", -1), ("discord", "send", "url", 0), ("discord", "leave", "url", 0),
    ("instagram", "send", "fill", 0)])
def test_a_sign_in_page_that_was_seen_is_said(tmp_path, site, step, kind, nth):
    broken, _ = broken_rules(tmp_path, site, ("open Sam", step), "sign-in address", kind, nth)
    assert not broken


@pytest.mark.parametrize("site, kind", [("discord", "url"), ("instagram", "wait")])
def test_listing_that_fails_does_not_stay_on_a_chat(tmp_path, site, kind):
    """The app reaches this only when the site opens a chat by itself; opening a chat that fails is followed by leave()."""
    broken, _ = broken_rules(tmp_path, site, ("open Sam", "chats"), "error", kind, 0)
    assert not broken


def test_instagram_enter_never_lands_in_another_chat(tmp_path):
    """If the site switches chats between the last look and Enter. Bob's box is empty here; a draft there would be sent."""
    broken, world = broken_rules(tmp_path, "instagram", ("open Sam", "send"), "other chat", "press")
    assert world.enters and not broken, world.landed


def suppressed(call, *args):
    with suppress(NotSignedIn):
        call(*args)


SITE_BREAKS = {
    "a stop is forgotten": lambda p: p.setattr(browser.Site, "_stopped", property(lambda s: "", lambda s, v: None), raising=False),
    "a stop leaves Chrome open": lambda p: p.setattr(browser.Site, "close", lambda s: None),
    "Enter twice": lambda p: p.setattr(Found, "press", lambda s, key, press=Found.press, **k: (press(s, key), press(s, key))),
    "leaving only forgets the chat": lambda p: [p.setattr(browser.Site, "_leave", lambda s: None),
                                                p.setattr(browser.Site, "_check_left", lambda s, in_chat: None)],
    "a failed leave keeps Chrome open": lambda p: p.setattr(browser.Site, "_check_left", lambda s, in_chat: None),
    "reading may start Chrome": lambda p: p.setattr(
        browser.Site, "_site", lambda s, failure=RuntimeError, start=False, real=browser.Site._site: real(s, failure, True)),
    "failures before Enter are unconfirmed": lambda p: [p.setattr(m, "NotSent", type("Other", (RuntimeError,), {}))
                                                        for m in (discord_dm, instagram)],
    "failures after Enter are not sent": lambda p: [p.setattr(m, "Unconfirmed", NotSent) for m in (discord_dm, instagram)],
    "a sign-in page met on the way is passed over": lambda p: [
        p.setattr(Discord, "_path", Discord._address),
        p.setattr(Instagram, "_clear", lambda s, *a, real=Instagram._clear: suppressed(real, s, *a))],
    "a failed list may stay on a chat": lambda p: p.setattr(browser.Site, "_may_show_chat", lambda s: False),
    "errors quote the page": lambda p: p.setattr(browser.Site, "_explain", lambda s, e: str(e)),
}


@pytest.mark.parametrize("site", ["discord", "instagram"])
@pytest.mark.parametrize("name", SITE_BREAKS)
def test_the_site_rules_can_fail(monkeypatch, tmp_path, site, name):
    SITE_BREAKS[name](monkeypatch)
    with standing_in(tmp_path) as make:
        _, broken = every_case(make, site, [("open Sam", s) for s in STEPS] + [("open Sam", "leave", "read")])
    assert broken


# ---- email: who a reply goes to ----
ME = {"label": "me", "email": "me@x.com"}
WORDS = ["ann@x.com", "me@x.com", "<bob@x.com>", "bob@x.com", '"cy@x.com"', "Dan", "(eve@x.com)", ",", ";", ":"]


def parse(head, body=b""):
    return mail._parse(head.replace("\n", "\r\n").encode() + b"\r\n\r\n" + body)


def replied(head):
    """The addresses a reply goes to, or None if it is refused or there are none."""
    try:
        return {a.addr_spec for a in mail._recipients(ME, parse(head))} or None
    except RuntimeError:
        return None


def named(words):
    """Addresses the header names outside quotes and comments, and those of them that aren't part of a name."""
    outside, meant = set(), set()
    for i, word in enumerate(words):
        if "@" in word and word[0] not in '"(':
            address = word.strip("<>")
            outside.add(address)
            piece = itertools.takewhile(lambda w: w not in (",", ";", ":"), words[i + 1:])
            if word[0] == "<" or not any(w[0] == "<" for w in piece):  # else it is a name, as in 'boss@a.com via <b@c.com>'
                meant.add(address)
    return outside, meant


def test_a_reply_goes_only_to_addresses_the_header_names_or_is_refused():
    """Proof. All 11,110 From headers of 1 to 4 of these 10 words, with spaces between. Never someone who isn't written
    there outside quotes and comments, and nobody left out."""
    cases = answered = 0
    for n in range(1, 5):
        for words in itertools.product(WORDS, repeat=n):
            cases += 1
            to = replied("From: " + " ".join(words))
            if not to:
                continue
            outside, meant = named(words)
            answered += 1
            assert meant <= to <= outside, (words, to)
    assert (cases, answered) == (11_110, 4759)  # the other 6,351 name nobody, or are refused


FIELDS = {None: None, "ann@x.com": {"ann@x.com"}, "Me <ME@x.com>": {"me@x.com"}, "Bo <bob@x.com>, me@x.com": {"bob@x.com", "me@x.com"},
          "Team: ann@x.com, <cat@x.com>;": {"ann@x.com", "cat@x.com"}, "ann@x.com; bob@x.com": "unclear",
          "Dan": set(), "": set()}


def test_a_reply_uses_the_right_header():
    """Proof. All 512 combinations of 8 values each for From, Reply-To and To, against the rule written out plainly."""
    cases = 0
    for sender, reply_to, to in itertools.product(FIELDS, repeat=3):
        cases += 1
        head = "\n".join(["Subject: x"] + [f"{k}: {v}" for k, v in (("From", sender), ("Reply-To", reply_to), ("To", to))
                                          if v is not None])
        got = replied(head)
        got = got and {a.lower() for a in got}
        mine = FIELDS[sender] == {"me@x.com"}
        for field, value in enumerate((reply_to, to if mine else sender, sender)):
            wanted = FIELDS[value] or set()
            if wanted == "unclear":
                assert got is None, (head, got)
                break
            if mine and field < 2:
                wanted = wanted - {"me@x.com"}
            if wanted:
                assert got == wanted, (head, got)
                break
        else:
            assert got is None, (head, got)
    assert cases == 512


@pytest.mark.parametrize("head", [
    "Reply-To: ann@x.com, Ann Lee ann@x.com", "From: Ann Lee ann@x.com <", "From: =?utf-8?q?fay=40x.com?= Lee",
    "From: Dr. ann@x.com"], ids=["written-twice", "stray-bracket", "hidden-in-an-encoded-name", "joined-by-a-dot"])
def test_a_reply_never_goes_to_a_made_up_address(head):
    assert (replied(head) or set()) <= {"ann@x.com"}


def test_a_reply_does_not_go_to_me_when_someone_else_is_named_too():
    assert replied("From: me@x.com ann@x.com") is None
    assert replied("From: me@x.com ann@x.com\nReply-To: bob@x.com") == {"bob@x.com"}


@pytest.mark.parametrize("head", ["From: ann @x.com", "From: ann@ x.com", "From: ann(home)@x.com", "From: ANN@x.com",
                                  "From: mailto:ann@x.com", "From: Ann <ann@x.com"])
def test_an_odd_but_clear_address_is_still_answered(head):
    assert {a.lower() for a in replied(head)} == {"ann@x.com"}


# ---- email: nothing is hidden without saying so ----
LEAVES = {  # headers and body of each kind of part. # becomes a word of its own
    "plain": ("Content-Type: text/plain", "#"), "html": ("Content-Type: text/html", "<p>#</p>"),
    "text file": ("Content-Type: text/plain\nContent-Disposition: attachment; filename=#.txt", "x"),
    "pdf": ("Content-Type: application/pdf; name=#.pdf", "x"),
    "picture": ("Content-Type: image/png\nContent-Disposition: inline; filename=#.png", "x"),
    "forwarded": ("Content-Type: message/rfc822\nContent-Disposition: attachment; filename=#.eml", "Subject: x\n\nx"),
    "inline text": ("Content-Type: text/plain; name=#.txt\nContent-Disposition: inline", "#"),
    "untyped": ("X-Nothing: x", "#"), "garbled": ("Content-Type: garbage", "#")}
TEXTS = {"plain", "html", "inline text", "untyped", "garbled"}
BOXES = ("mixed", "alternative", "related")


def build(tree, words):
    """An email's headers and body from "plain" or ("mixed", tree, ...), with a new word for each part."""
    if isinstance(tree, str):
        words.append(f"WORD{len(words)}X")
        return tuple(x.replace("#", words[-1]) for x in LEAVES[tree])
    kind, *parts = tree
    mark = f"b{len(words)}-{kind}-{len(str(tree))}"  # an inner part's is always shorter
    built = [build(p, words) for p in parts]
    return (f'Content-Type: multipart/{kind}; boundary="{mark}"',
            "".join(f"--{mark}\n{head}\n\n{body}\n" for head, body in built) + f"--{mark}--\n")


def accounted(tree, words, shown):
    """Whether each part is shown or named. Of alternatives, one version with all its text is enough, with all files."""
    if isinstance(tree, str):
        return next(words) in shown
    kind, *parts = tree
    if kind != "alternative":
        return all([accounted(p, words, shown) for p in parts])
    results = []
    for part in parts:
        mine = [next(words) for _ in leaves(part)]
        files = all(w in shown for w, leaf in zip(mine, leaves(part)) if leaf not in TEXTS)
        results.append((files, bool(TEXTS & set(leaves(part))), accounted(part, iter(mine), shown)))
    return all(files for files, _, _ in results) and (
        any(whole for _, text, whole in results if text) or not any(text for _, text, _ in results))


def leaves(tree):
    return [tree] if isinstance(tree, str) else [leaf for part in tree[1:] for leaf in leaves(part)]


def opened(tree):
    words = []
    head, body = build(tree, words)
    return mail.body_text(parse(f"MIME-Version: 1.0\n{head}", body.replace("\n", "\r\n").encode())), words


def trees():
    """One part; one box of 1 or 2 parts of any kind, or 3 of four kinds; and two parts that
    may be boxes of two themselves, whose own order is left to the boxes of two above."""
    yield from LEAVES
    for n, kinds in ((1, LEAVES), (2, LEAVES), (3, ("plain", "html", "text file", "pdf"))):
        yield from ((box, *parts) for box in BOXES for parts in itertools.product(kinds, repeat=n))
    few = ["plain", "html", "text file"]
    inner = [*few, *((box, *parts) for box in BOXES for parts in itertools.combinations_with_replacement(few, 2))]
    yield from ((box, *parts) for box in BOXES for parts in itertools.product(inner, repeat=2)
                if any(isinstance(p, tuple) for p in parts))


def test_every_part_of_an_email_is_shown_or_named():
    """Proof. Every email in trees(): 9 kinds of part, in 3 kinds of box."""
    cases = 0
    for tree in trees():
        cases += 1
        shown, words = opened(tree)
        assert accounted(tree, iter(words), shown), (tree, shown)
    assert cases == 1767


HIDDEN = {
    "an invitation": "Content-Type: text/calendar\n\nBEGIN:VCALENDAR", "a named table": "Content-Type: text/csv; name=a.csv\n\n1,2",
    "a file with no name": "Content-Type: application/pdf\n\nx", "a loose picture": "Content-Type: image/png\n\nx",
    "a box with no boundary": "Content-Type: multipart/mixed\n\nRent is due"}


def boxed(part, box="mixed"):
    return mail.body_text(parse(f'MIME-Version: 1.0\nContent-Type: multipart/{box}; boundary="b"',
                                f"--b\n\nHello\n--b\n{part}\n--b--\n".replace("\n", "\r\n").encode()))


@pytest.mark.parametrize("box", BOXES)
@pytest.mark.parametrize("part", HIDDEN.values(), ids=HIDDEN)
def test_a_part_of_another_kind_is_not_dropped_silently(part, box):
    assert "Not shown" in boxed(part, box)


# A picture's Content-Type, name, place in the email and Content-ID, and what is said about it.
@pytest.mark.parametrize("name, where, cid", [*itertools.product(("", "a.png"), ("", "inline", "attachment"), (False, True))])
def test_only_a_nameless_picture_placed_in_the_text_goes_unmentioned(name, where, cid):
    """Proof. All 12 combinations, in each of the 3 kinds of box."""
    part = ("Content-Type: image/png" + (f"; name={name}" if name else "") + (f"\nContent-Disposition: {where}" if where else "")
            + ("\nContent-ID: <x@y>" if cid else "") + "\n\nx")
    for box in BOXES:
        shown = boxed(part, box)
        assert ("Not shown" in shown) == bool(name or where == "attachment" or not cid)
        assert name in shown


def test_a_third_version_of_the_text_is_only_named_if_no_other_is_shown():
    amp = "Content-Type: text/x-amp-html\n\n<p>Hi"
    assert boxed(amp, "alternative") == "Hello"
    assert "Not shown" in boxed(amp) and "Not shown" in boxed(f"{amp}\n--b\n{amp}")
    assert "Not shown" in boxed(amp.replace("html\n", "html\nContent-Disposition: attachment\n", 1), "alternative")
    alone = parse('Content-Type: multipart/alternative; boundary="b"', f"--b\n{amp}\n--b--\n".replace("\n", "\r\n").encode())
    assert "Not shown" in mail.body_text(alone)


def test_a_document_beside_the_text_is_named():
    text, words = opened(("related", "html", "pdf"))
    assert words[1] in text


def test_text_in_very_deep_boxes_is_not_dropped_silently():
    """Python stops splitting an email about 970 boxes deep."""
    deep = b"".join(b"--b%d\r\nContent-Type: multipart/mixed; boundary=b%d\r\n\r\n" % (i, i + 1) for i in range(1100))
    text = mail.body_text(parse("MIME-Version: 1.0\nContent-Type: multipart/mixed; boundary=b0", deep + b"--b1100\r\n\r\nHello\r\n"))
    assert "Hello" in text or "Not shown" in text


# ---- email: the length limits ----
def lengths(html):
    """The length of the page before it is cut, and the page."""
    before = []
    with patch.object(mail, "clean", lambda value, real=mail.clean: before.append(len(value or "")) or real(value)):
        page = mail.body_text(parse("Content-Type: text/html", html))
    return max(before), page


TAGS = ("blockquote", "ul", "ol", "dl", "dd", "table", "pre", "div")


@pytest.mark.parametrize("tag", TAGS)
def test_a_page_is_never_longer_than_the_limits(tag):
    """Tested, not proved: 8 tags, 6 depths around the limit of 400 and 3 fillings. The cut itself comes last, so
    the final length can't depend on nesting: LONGEST, or MOST_LINES, and one note naming at most 10 parts."""
    limits_hold(tag)


def limits_hold(tag, longest=mail.LONGEST):
    for depth, filling in itertools.product((0, 1, 399, 400, 401, 1500), (b"<p>x" * 1500, b"x<br>" * 6000, b"word " * 25_000)):
        before, page = lengths(f"<{tag}>".encode() * depth + filling)
        assert len(page) <= longest + 100 and page.count("\n") <= mail.MOST_LINES + 2
        assert len(page) < before + 100 and ("too long" in page or before <= longest + 2)
        assert depth <= 400 or before < 3 * len(filling)  # past 400, quotes and lists no longer repeat on every line


GROWING = {"uncounted-tags": b'<blockquote title="<">x<br>' * 2000, "just-under-the-limit": b"<blockquote>" * 390 + b"<p>x" * 5000,
           "one-block-of-code": b'<blockquote title="<">' * 900 + b"<pre>" + b"x\n" * 50_000,
           "code-in-lists": b'<ul title="<"><li>' * 900 + b"<pre>" + b"x\n" * 50_000,
           "too-many-closed": b"</blockquote>" * 900 + b"<pre>" + b"x\n" * 200_000}


@pytest.mark.parametrize("html", GROWING.values(), ids=GROWING)
def test_a_small_email_never_grows_a_lot_before_it_is_cut(html):
    before, page = lengths(html)
    assert before < min(50 * len(html), 20 * mail.LONGEST + len(html))  # the last piece may be as long as all before it
    assert "too long" in page


def test_many_growing_parts_are_cut_one_by_one():
    """The parts of one email are put together only after each has been cut."""
    part = "--b\nContent-Type: text/html\n\n" + "<blockquote>" * 390 + "<p>x" * 1000 + "\n"
    with patch.object(mail, "_text", lambda part, real=mail._text: sizes.append(len(text := real(part))) or text):
        sizes = []
        page = mail.body_text(parse('Content-Type: multipart/mixed; boundary="b"', (part * 30 + "--b--").encode()))
    assert len(sizes) == 31 and max(sizes) < 31 * (mail.LONGEST + 100) and "too long" in page


def test_what_is_cut_early_always_says_so():
    """Even when what was written is nearly all spaces, so that little of it is left. Text just within the limit is whole."""
    assert "too long" in lengths(b"a" + b"&nbsp; " * 200_000 + b"<p>b")[1]
    assert "too long" in lengths(b"<pre>" + b"\n" * 300_000 + b"</pre>b")[1]
    page = lengths(b"<head><style>" + b"\n" * 300_000 + b"</style></head><p>" + b"word " * 19_000 + b"end")[1]
    assert page.endswith("end")


def allows_made_up(p):
    p.setattr(mail, "_all_addresses", mail._addresses)


MAIL_BREAKS = {
    "badly written headers are used": (allows_made_up, test_a_reply_goes_only_to_addresses_the_header_names_or_is_refused),
    "names count as addresses": (lambda p: p.setattr(mail, "_recipients", lambda account, original: [
        mail._typed_address(a) for a in re.findall(r"\w+@x\.com", next(iter(original.raw_items()))[1])]),
                                 test_a_reply_goes_only_to_addresses_the_header_names_or_is_refused),
    "unclear Reply-To is used": (allows_made_up, test_a_reply_uses_the_right_header),
    "attachments aren't named": (lambda p: p.setattr(mail, "_left_out", lambda part: []), test_every_part_of_an_email_is_shown_or_named),
    "only the first part is read": (lambda p: p.setattr(mail, "_text", lambda part, real=mail._text: real(part).split("\n\n")[0]),
                                    test_every_part_of_an_email_is_shown_or_named),
    "no limit": (lambda p: p.setattr(mail, "LONGEST", 10 ** 9), lambda: limits_hold("blockquote")),
    "pages are written out in full": (lambda p: p.setattr(mail, "LONGEST", 10 ** 7), lambda: test_a_small_email_never_grows_a_lot_before_it_is_cut(
        GROWING["just-under-the-limit"])),
}


@pytest.mark.parametrize("name", MAIL_BREAKS)
def test_the_mail_rules_can_fail(monkeypatch, name):
    change, check_rule = MAIL_BREAKS[name]
    change(monkeypatch)
    with fails():
        check_rule()


# ---- settings and the Keychain ----
class Mac:
    """The settings file and the Keychain, where every use is one step. Windows are run in any order of their steps.
    The lock between them is the real one, on a file in a temporary folder. A window waiting for it takes no steps.

    A failure (step number, "before" or "after", error) hits one window's step, before or after it takes effect.
    """

    def __init__(self, saved, windows, order, failures=()):
        self.settings = {"city": None, "accounts": [{"label": "x", "email": n} for n in saved], "calendars": []}
        self.vault = {f"gmail:{n}": f"old {n}" for n in saved}
        self.start = self.state()
        self.log, self.trail, self.taken, self.results = [], [], [], [None] * len(windows)
        self.fired = []
        self.left = [list(f) for f in failures] or [[] for _ in windows]
        self.windows = [greenlet(self.window) for _ in windows]
        for i, (g, act) in enumerate(zip(self.windows, windows)):
            g.number, g.steps, g.waiting = i, 0, False
            g.switch(act)
        order = list(order)
        while any(not g.dead for g in self.windows):
            live = [i for i, g in enumerate(self.windows) if not g.dead and not (g.waiting and self.locked())]
            assert live, "every window waits for another"
            i = order.pop(0) if order else live[0]
            self.taken.append((i, len(live) > 1))
            self.windows[i].switch()

    @staticmethod
    def locked():
        with open(config.lock_file()) as f:
            try:
                REAL_FLOCK(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
        return False

    def wait(self, seconds):
        g = getcurrent()
        g.waiting = True
        g.parent.switch()
        g.waiting = False

    def window(self, act):
        g = getcurrent()
        g.parent.switch()  # so that either window can be the first to take the lock
        try:
            act()
            self.results[g.number] = "done"
        except (Exception, KeyboardInterrupt, SystemExit) as e:
            self.results[g.number] = type(e).__name__

    def step(self, name, act):
        g = getcurrent()
        g.parent.switch()  # until this window's turn
        number, g.steps = g.steps, g.steps + 1
        failure = next((f for f in self.left[g.number] if f[0] == number), None)
        if failure:
            self.fired.append(name)
        if failure and failure[1] == "before":
            raise failure[2]
        self.log.append((g.number, name))
        result = act()
        self.trail.append(self.gaps())
        if failure:
            raise failure[2]
        return result

    def forget(self, name):
        if name not in self.vault:
            raise PasswordDeleteError("not found")
        del self.vault[name]

    def state(self):
        return {a["email"]: a["label"] for a in self.settings["accounts"]}, dict(self.vault)

    def gaps(self):
        """Secrets without a setting, and settings without a secret."""
        saved, vault = {a["email"] for a in self.settings["accounts"]}, {k.removeprefix("gmail:") for k in self.vault}
        return vault - saved, saved - vault


def play_windows(saved, windows, order=(), failures=()):
    """Run windows such as ("connect", "ann", "new password") on a new Mac, with the real connect and disconnect."""
    mac = Mac.__new__(Mac)
    acts = [(lambda a=a: config.connect("gmail", {"label": a[2], "email": a[1]}, a[2])) if a[0] == "connect" else
            (lambda a=a: cli.disconnect_account("gmail", a[1])) for a in windows]
    with (patch.object(keyring, "get_password", lambda s, n: mac.step("get", lambda: mac.vault.get(n))),
          patch.object(keyring, "set_password", lambda s, n, v: mac.step("set", lambda: mac.vault.update({n: v}))),
          patch.object(keyring, "delete_password", lambda s, n: mac.step("delete", lambda: mac.forget(n))),
          patch.object(config, "load", lambda: mac.step("load", lambda: copy.deepcopy(mac.settings))),
          patch.object(config, "save", lambda cfg: mac.step("save", lambda: setattr(mac, "settings", copy.deepcopy(cfg)))),
          patch.object(config.time, "sleep", mac.wait), patch.object(cli, "confirmed", lambda question: True), redirect_stdout(io.StringIO())):
        mac.__init__(saved, acts, order, failures)
    return mac


def every_order(saved, windows, failures=()):
    """The result of every order in which two windows' steps can fall."""
    waiting = [()]
    while waiting:
        order = waiting.pop()
        mac = play_windows(saved, windows, order, failures)
        for k in range(len(order), len(mac.taken)):
            if mac.taken[k] == (0, True):
                waiting.append((*(i for i, _ in mac.taken[:k]), 1))
        yield mac


def order_of(mac, window):
    return [name for number, name in mac.log if number == window]


@pytest.mark.parametrize("saved, window", [((), ("connect", "ann", "new")), (("ann",), ("connect", "ann", "new")),
                                           (("ann",), ("connect", "ANN", "new")), (("ann",), ("disconnect", "ann"))])
def test_one_window_with_one_failure_leaves_everything_or_nothing(saved, window):
    """Proof. One window; a refusal, a full disk or Ctrl+C, before or after each of its steps takes effect.

    Connecting is undone completely, whichever step fails. Disconnecting never leaves a secret
    without a setting; it can leave the setting, says it isn't finished, and doing it again finishes it.
    """
    whole = play_windows(saved, [window])
    assert whole.results == ["done"] and not any(whole.gaps())
    for n, name in enumerate(order_of(whole, 0)):
        for when, error in itertools.product(("before", "after"), (KeyringError("no"), OSError("full"), KeyboardInterrupt())):
            mac = play_windows(saved, [window], failures=[[(n, when, error)]])
            assert mac.fired == [name] and mac.results != ["done"], (n, when, error)
            if mac.gaps() == (set(), {"ann"}) and window[0] == "disconnect":
                assert mac.results == ["SystemExit"]
                again = play_windows(saved, [window, window], [0] * 9, [[(n, when, error)], []])
                assert again.state() == ({}, {})
            else:
                assert mac.state() == mac.start or mac.state() == whole.state() and window[0] == "disconnect", (n, when)


PAIRS = [(("connect", "ann", "1"), ("connect", "bob", "2"), ()), (("connect", "ann", "1"), ("connect", "ANN", "2"), ()),
         (("connect", "bob", "1"), ("disconnect", "ann"), ("ann",)), (("disconnect", "ann"), ("disconnect", "bob"), ("ann", "bob"))]
SAME = [(("connect", "ann", "1"), ("connect", "ann", "2"), ()), (("connect", "ann", "1"), ("connect", "ann", "2"), ("ann",)),
        (("connect", "ann", "1"), ("connect", "ANN", "2"), ("ann",)), (("disconnect", "ann"), ("disconnect", "ann"), ("ann",))]


# The steps of one window that connects an account, in order. The tests below count the failed ones from these.
CONNECT_NEW = ["load", "save", "set"]
UNDO_NEW = ["delete", "load", "save"]


def test_the_steps_are_the_ones_counted():
    assert order_of(play_windows((), [("connect", "ann", "1")]), 0) == CONNECT_NEW
    assert order_of(play_windows((), [("connect", "ann", "1")], failures=[[(2, "after", OSError("full"))]]), 0) == (
        CONNECT_NEW + UNDO_NEW)


def check_two_windows():
    cases = 0
    for one, two, saved in PAIRS + SAME:
        in_turn = [play_windows(saved, [one, two], order).state() for order in ([0] * 9, [1] * 9)]
        for mac in every_order(saved, [one, two]):
            cases += 1
            assert "done" in mac.results and (mac.results == ["done", "done"] or one == two)  # the second finds nothing to do
            assert not any(mac.gaps()) and mac.state() in in_turn, mac.log
    return cases


def test_two_windows_never_leave_a_gap():
    """Proof. Every order of the steps of two windows, without failures. Setting and secret always agree at the end, and
    nothing is lost: the result is that of one window after the other."""
    assert check_two_windows() == 134


def test_two_windows_with_one_failure_never_leave_a_secret_behind():
    """Proof. As above, with one failure, before or after any one step of one window takes effect. A setting without a
    secret needs an unfinished disconnect, which says so."""
    cases = 0
    for one, two, saved in PAIRS + SAME:
        for window, n, when in itertools.product((0, 1), range(6), ("before", "after")):
            failures = [[], []]
            failures[window] = [(n, when, OSError("full"))]
            for mac in every_order(saved, [one, two], failures):
                cases += 1
                secrets, settings_only = mac.gaps()
                assert not secrets and (not settings_only or "SystemExit" in mac.results), (mac.log, mac.results)
    assert cases == 2999


CONNECT_ANN = ("connect", "ann", "1")
GAPS = {  # each was a counterexample once
    "two accounts saved at once": lambda: every_order((), PAIRS[0][:2]),
    "connected and disconnected at once": lambda: every_order(("ann",), [CONNECT_ANN, ("disconnect", "ann")]),
    "a failed connection undoes another window's": lambda: every_order((), SAME[0][:2], [[(2, "before", OSError("full"))], []]),
    "Ctrl+C right after the last step": lambda: [play_windows((), [CONNECT_ANN], failures=[[(2, "after", KeyboardInterrupt())]])],
    "the Keychain refuses to undo": lambda: [play_windows((), [CONNECT_ANN], failures=[
        [(2, "after", KeyringError("no")), (3, "before", KeyringError("no"))]])],
}


@pytest.mark.parametrize("name", GAPS)
def test_no_secret_without_a_setting_and_no_setting_without_a_secret(name):
    for mac in GAPS[name]():
        assert not any(mac.gaps()), mac.log


@pytest.mark.parametrize("saved", [(), ("ann",)])
def test_two_failures_never_leave_an_unlisted_secret(saved):
    """Proof. One window connects; any two of its steps fail, the undoing included. Every secret left is listed, and what
    is only partly connected says so and can be disconnected."""
    fired, errors = Counter(), (KeyringError("no"), OSError("full"), KeyboardInterrupt())
    for one, two in itertools.combinations(range(8), 2):
        for a, b, first, second in itertools.product(("before", "after"), ("before", "after"), errors, errors):
            failures = [(one, a, first), (two, b, second)]
            mac = play_windows(saved, [CONNECT_ANN], failures=[failures])
            fired[len(mac.fired)] += 1
            assert not mac.gaps()[0], mac.log
            again = play_windows(saved, [CONNECT_ANN, ("disconnect", "ann")], [0] * 20, [failures, []])
            assert again.state() == ({}, {}), again.log
    assert fired[2]


def test_a_crash_while_connecting_leaves_no_unlisted_secret():
    """Killed, or its Terminal window closed, so nothing is undone. In disconnecting, the setting stays, and is listed."""
    assert not any(secrets for secrets, _ in play_windows(("ann",), [("disconnect", "ann")]).trail)
    assert not any(secrets for secrets, _ in play_windows((), [("connect", "ann", "1")]).trail)


def secret_first(kind, item, value):
    config.set_secret(kind, item["email"], value)
    cfg = config.load()
    config.save({**cfg, "accounts": [x for x in cfg["accounts"] if x["email"] != item["email"]] + [item]})


@contextmanager
def no_lock(wait=10):
    yield


def no_undo(p):
    p.setattr(config, "delete_secret", lambda *a: None)


SETTINGS_BREAKS = {
    "a failed connection isn't undone": (no_undo, lambda: test_one_window_with_one_failure_leaves_everything_or_nothing(
        (), ("connect", "ann", "new"))),
    "the old password isn't put back": (lambda p: p.setattr(config, "_stored", lambda kind, name: None),
                                        lambda: test_one_window_with_one_failure_leaves_everything_or_nothing(
                                            ("ann",), ("connect", "ann", "new"))),
    "disconnecting forgets the Keychain": (no_undo, check_two_windows),
    "nothing holds other windows off": (lambda p: p.setattr(config, "changing", no_lock), check_two_windows),
    "the secret is written before the setting": (lambda p: p.setattr(config, "_connect", secret_first),
                                                test_a_crash_while_connecting_leaves_no_unlisted_secret),
    "other accounts are dropped": (
        lambda p: p.setattr(config, "connect", lambda kind, item, value: (
            config.set_secret(kind, item["email"], value), cfg := config.load(), cfg["accounts"].clear(), cfg["accounts"].append(item),
            config.save(cfg))), check_two_windows)}


@pytest.mark.parametrize("name", SETTINGS_BREAKS)
def test_the_settings_rules_can_fail(monkeypatch, name):
    change, check_rule = SETTINGS_BREAKS[name]
    change(monkeypatch)
    with fails():
        check_rule()


# ---- calendar: free time and the week ----
UTC = timezone.utc
NOON = datetime(2026, 12, 26, 12, tzinfo=UTC)
HALF = timedelta(seconds=30)


def span(start, end, busy=True, title="x"):
    return cal.Span(start, end, title, "", busy)


def free_minutes(found, begin, finish):
    """The minutes in gaps() results, checking that they are whole, in order, apart and inside the hours."""
    last, minutes = None, set()
    for start, end in found:
        assert begin <= start < end <= finish and (last is None or last < start) and not start.second
        last = end
        while start < end:
            minutes.add(start)
            start += timedelta(minutes=1)
    return minutes


def check_gaps(spans, begin, finish):
    """Each whole minute left is free exactly if no busy event covers any of it, asked half a minute at a time."""
    minutes = free_minutes(cal.gaps(spans, begin, finish), begin, finish)
    for n in range(6):
        minute = NOON + timedelta(minutes=n)
        halves = (minute, minute + HALF)
        inside = begin <= minute < finish
        busy = any(s.busy and s.start < s.end and any(s.start < h + HALF and s.end > h for h in halves) for s in spans)
        assert (minute in minutes) == (inside and not busy), (spans, begin, minute)


def test_free_and_busy_minutes_never_overlap_and_cover_the_hours():
    """Proof. Hours of 4 minutes, starting on the minute or half a minute past, with up to two events that start and
    end on any of the 11 half minutes from 30 s before to 30 s after, or up to three on whole minutes. Events may be
    marked free, have no length or end before they start."""
    cases = 0
    begin, finish = NOON + 2 * HALF, NOON + 10 * HALF
    fine = [span(NOON + a * HALF, NOON + b * HALF) for a, b in itertools.product(range(1, 12), repeat=2)]
    fine += [span(NOON + a * HALF, NOON + b * HALF, False) for a, b in ((1, 11), (4, 6))]
    whole = [span(NOON + a * HALF, NOON + b * HALF) for a, b in itertools.combinations(range(0, 13, 2), 2)]
    for spans in itertools.chain([()], itertools.product(fine), itertools.combinations_with_replacement(fine, 2),
                                 itertools.combinations(whole, 3)):
        for start in (begin, begin + HALF):
            cases += 1
            check_gaps(spans, start, finish)
    assert cases == 18_160


LA = "America/Los_Angeles"
LENGTH = re.compile(r"^  Free .*\((?:(\d+) h)? ?(?:(\d+) min)?\)$", re.M)


@pytest.mark.parametrize("today, hours", [(date(2026, 3, 8), (23, 24)), (date(2026, 11, 1), (25, 24)),
                                          (date(2026, 10, 31), (24, 25)), (date(2026, 12, 26), (24, 24))])
def test_the_lengths_shown_as_free_and_the_busy_time_add_up_to_the_day(today, hours):
    """Proof. One event from any half hour to any later one of two days in Los Angeles, on 4 pairs of days, 3 of them
    with a clock change; hours 0 to 24, and 9 to 22. Read from the page itself, at midnight."""
    with local_zone(LA):
        first = datetime.combine(today, datetime.min.time()).astimezone()
        total, cases = sum(hours) * 60, 0
        for a, b in itertools.combinations(range(0, sum(hours) * 2 + 1), 2):
            event = span(*((first.astimezone(UTC) + timedelta(minutes=30 * n)).astimezone() for n in (a, b)))
            with patch.object(cal, "_load", lambda *args: ([("c", [event])], [])):
                pages = cal.free([], first, 0, 24), cal.free([], first)
            busy = [(b - a) * 30, sum(9 <= (event.start + timedelta(minutes=30 * n)).astimezone().hour < 22
                                      for n in range(b - a)) * 30]
            for page, hold, taken in zip(pages, (total, 2 * 13 * 60), busy):
                shown = sum(int(h or 0) * 60 + int(m or 0) for h, m in LENGTH.findall(page))
                assert shown + taken == hold, (event, page)
            cases += 1
        assert cases == sum(hours) * 2 * (sum(hours) * 2 + 1) // 2


@pytest.mark.parametrize("zone, today", [(LA, date(2026, 3, 7)), (LA, date(2026, 10, 31)), ("Asia/Kathmandu", date(2026, 12, 26))])
def test_the_week_lists_an_event_on_exactly_the_days_it_touches(zone, today):
    """Proof. One event from any quarter of a day to the same or any later one, from a day before the week to a day after."""
    with local_zone(zone):
        def moment(n):
            return datetime.combine(today + timedelta(days=n // 4 - 1), datetime.min.time().replace(hour=n % 4 * 6)).astimezone()
        cases = 0
        for a, b in itertools.combinations_with_replacement(range(9 * 4 + 1), 2):
            start, end, days = moment(a), moment(b), set()
            for n in range(7):
                midnight, following = moment(4 * n + 4), moment(4 * n + 8)
                if midnight <= start < following or start < midnight < end:
                    days.add(today + timedelta(days=n))
            rows = cal._rows([span(start, end)], "c", today, 7)
            assert [row[0] for row in rows] == sorted(days), (start, end)
            cases += 1
        assert cases == 37 * 38 // 2


CALENDAR_BREAKS = {
    "seconds are cut off": lambda p: p.setattr(cal, "gaps", lambda spans, begin, finish, real=cal.gaps: real(
        [s._replace(end=s.end.replace(second=0)) for s in spans], begin, finish)),
    "an event inside another ends it": lambda p: p.setattr(cal, "gaps", lambda spans, begin, finish, real=cal.gaps: real(
        [s._replace(end=min(s.end, later.start)) if s.start < later.start else s for s in spans for later in spans[-1:]], begin, finish)),
    "free events count as busy": lambda p: p.setattr(cal, "gaps", lambda spans, begin, finish, real=cal.gaps: real(
        [s._replace(busy=True) for s in spans], begin, finish))}


@pytest.mark.parametrize("name", CALENDAR_BREAKS)
def test_the_free_time_rule_can_fail(monkeypatch, name):
    CALENDAR_BREAKS[name](monkeypatch)
    with fails():
        test_free_and_busy_minutes_never_overlap_and_cover_the_hours()


# ---- mt check: the report never holds text from the page ----
FILLINGS = [{"101": name, "102": f"{name} Two", "me": f"Me {name}", "text": text, "error": f"{name}: {text}"} for name, text in (
    ("Sam Lee", "hello"), ("Zebulon Quux", "my secret"), ("7", "42 {0} {} %s"), ("\u4f60\u597d \u2728", "\x1b[31m\u202e"),
    ("https://x.com/TOKEN", "a" * 500))]


def reports(make, site, fault, at, status=200, dialog=False):
    found = set()
    for filling in FILLINGS:
        world, backend = make(site, filling | {"status": status, "dialog": filling["text"] if dialog else None})
        world.fault, world.fault_at = fault, at
        lines = check.look(backend)
        assert not world.unknown and not world.is_open and world.launches == 1
        assert ACTS & set(world.log) == {"goto"} and world.log.count("goto") == 1
        found.add(check.text(backend.NAME, lines))
    return found, world


@pytest.mark.parametrize("site", ["discord", "instagram"])
def test_the_report_is_the_same_whatever_the_page_says(site, tmp_path):
    """Proof. Five very different fillings of the same page, names, messages and error texts alike, with none or one
    of the 10 faults at every use of the page, with an error page, and (Instagram) with a box
    over it: the report is always the same, letter for letter."""
    with standing_in(tmp_path) as make:
        same, world = reports(make, site, None, -1)
        assert len(same) == 1 and "every guess I could check holds" in next(iter(same)), same
        assert len(reports(make, site, None, -1, 503)[0]) == 1
        assert len(reports(make, site, None, -1, dialog=True)[0]) == 1
        cases = 3
        for fault, at in itertools.product(FAULTS, range(world.touches)):
            found, _ = reports(make, site, fault, at)
            assert len(found) == 1, (fault, at, found)
            cases += 1
    assert cases == {"discord": 403, "instagram": 133}[site]


@pytest.mark.parametrize("site", ["discord", "instagram"])
def test_the_report_rule_can_fail(monkeypatch, tmp_path, site):
    monkeypatch.setattr(check, "_problem", lambda backend, e: check.Line("opened", check.NO, str(e.__context__ or e)))
    with standing_in(tmp_path) as make:
        assert len(reports(make, site, "dead", 1)[0]) > 1


def test_a_sign_in_page_is_not_reported_as_a_chat(tmp_path):
    with standing_in(tmp_path) as make:
        for at in range(40):
            world, backend = make("discord")
            world.fault, world.fault_at = "sign-in address", at
            assert "chat" not in [line.key for line in check.look(backend) if line.mark == check.NO], at
