"""A property for each kind of bug fixed since test_regressions.py was written, so its relatives can't come back. The list
is at the end.

Everything is fake: no account, server, Keychain or browser is used, and nothing waits. PROPERTY_SEARCH works as in
test_properties.py.
"""
import itertools
import re
import time
from collections import Counter
from concurrent.futures import Future
from contextlib import contextmanager, suppress
from datetime import date, datetime, timezone
from html import unescape
from types import SimpleNamespace
from unittest.mock import patch

import calendar_rows
import httpx
import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st
from rich.cells import cell_len
from textual.app import App

from mini_terminal import browser, chat, config, discord_dm, instagram, mail, setup_page, text, weather
from mini_terminal.app import REPEAT, UNTIL_DISMISSED, MiniTerminal, recipients
from mini_terminal.discord_dm import Discord, Row
from mini_terminal.dm import Chat, ChatList, Message, NotSent, NotSignedIn, Unconfirmed
from mini_terminal.instagram import Instagram
from test_invariants2 import FAULTS, SAM, STEPS, TEXT, plans, play, standing_in
from test_properties import SHOWN, Headless, Widget, simulated, swapped, tries, unsafe
from test_regressions import cities, event, ics, new_mac, nothing_real  # noqa: F401  (the last runs by itself)
from test_sitefix import listed

ME = {"label": "home", "email": "me@example.com"}


# ---- emails: the real screen code, with the user, Gmail and the threads stepped in any order ----
PEOPLE = {"1": "ann@example.com", "2": "bob@example.com"}  # who sent email 1 and 2
STRANGER = "new@example.com"
FAILURES = {"offline": OSError("offline"), "maybe": mail.MaybeSent("It may have been sent"),
            "partly": mail.PartlySent("to x@example.com, refused")}


class List(Widget):
    def replace_option_prompt_at_index(self, i, row):
        self.rows[i] = str(row)

    def add_options(self, rows):
        super().add_options(rows if not getattr(self, "kept", False) else [*self.rows, *rows])
        self.kept = True

    def clear_options(self):
        self.rows, self.kept = [], False


class MailApp(Headless):
    size = SimpleNamespace(width=100, height=30)
    box = None  # the box for writing an email, if one is open
    screen_stack = property(lambda self: [None, self.box][:1 + bool(self.box)])

    def __init__(self):
        super().__init__()
        self.widgets["#list"] = List()


class Desk:
    """Knows what the user wrote to whom, and checks what the app sends, keeps, shows and asks."""

    def __init__(self, app):
        self.app, self.jobs, self.results, self.now = app, [], [], 0.0
        self.outcome, self.count, self.asked = "ok", 0, None  # asked: when quitting was last asked about
        self.text = {}  # who -> what the user wrote them that hasn't been reported as sent
        self.unsure, self.sending = set(), {}  # who may already have it, and what is being sent
        self.presses, self.sent, self.picked, self.read_uids, self.gone = Counter(), Counter(), Counter(), Counter(), set()
        self.news, self.box, self.listed_at = [], None, -9
        app.clock = lambda: self.now
        app.post_message = self.results.append
        app.notify = lambda text, timeout=5, **k: self.news.append((text, timeout))
        app.push_screen, app.show_rows = self.opens, self.shows
        for name in ("load", "load_part", "fetch_mail", "send_email"):
            work = getattr(MiniTerminal, name).__wrapped__
            setattr(app, name, lambda *a, work=work, name=name: self.jobs.append((name, lambda: work(app, *a))))

    status = property(lambda self: self.app.query_one("#status").shown)

    def shows(self, *a, **k):
        if k.get("highlight", (*a, *[None] * 4)[3]) is None:  # new, not the one gone back to
            self.listed_at = self.now
        MiniTerminal.show_rows(self.app, *a, **k)

    # ---- Gmail ----
    def inbox(self, accounts, show):
        self.must_work()
        return [mail.Mail(ME, uid, uid, f"Subject {uid}", datetime(2026, 1, int(uid), tzinfo=timezone.utc), "7", who, 2)
                for uid, who in PEOPLE.items() if uid not in self.gone], []

    def must_work(self):
        if self.outcome != "ok":
            raise OSError("offline")

    def read(self, item):
        self.read_uids[item.uid] += 1
        self.must_work()
        if item.uid in self.gone:
            raise RuntimeError("That email is no longer in the inbox.")
        self.gone.add(item.uid)  # not unread any more
        return mail._parse(f"From: {item.address}\r\nSubject: {item.subject}\r\n\r\nhi".encode())

    def send(self, account, msg):
        who, text = str(msg["To"]), msg.get_content().strip()
        self.sent[who, text] += 1
        assert self.sent[who, text] <= self.presses[who, text], "sent more often than asked, or to someone else"
        if self.outcome != "ok":
            raise FAILURES[self.outcome]

    # ---- the box for an email ----
    def opens(self, screen, done):
        self.box, self.done = screen, done
        self.app.box = screen
        self.who = next(who for who in (*PEOPLE.values(), STRANGER) if who in screen.heading)
        assert self.who not in self.sending, "an email being sent can be written again"
        assert screen.draft == self.text.get(self.who, ""), "what was written isn't there"
        assert screen.heading.startswith("This may already have been sent") == (self.who in self.unsure)
        self.typed = screen.draft

    def close_box(self, send, twice=False):
        subject = ("s" if self.typed else "",) if self.who == STRANGER else ()
        self.app.box, done, who = None, self.done, self.who
        self.box, self.asked = None, None
        if self.typed:
            self.text[who] = self.typed
        if send and self.typed:
            self.sending[who] = self.typed
            self.presses[who, self.typed] += 1
        going = [name for name, _ in self.jobs].count("send_email")
        for _ in range(1 + twice):
            done((send, *subject, self.typed))
        assert [name for name, _ in self.jobs].count("send_email") == going + bool(send and self.typed), "sent twice, or not"

    # ---- what can happen ----
    def line(self, line):
        self.app.on_input_submitted(SimpleNamespace(value=line, input=self.app.query_one("#command")))

    def do(self, step):
        self.now += 1
        app, listed = self.app, self.app.list_showing()
        if step == "write":
            self.count += 1
            if self.box:
                self.typed = f"{self.typed} text {self.count}".strip()
        elif step in ("send", "send twice", "escape") and self.box:
            if step == "escape" or self.typed:
                self.close_box(step != "escape", step == "send twice")
        elif step.startswith("Gmail"):
            if self.jobs:
                self.outcome = step.split()[1]
                self.jobs.pop(0)[1]()
        elif step == "hear":
            self.hear()
        elif self.box or step in ("send", "send twice"):
            pass
        elif step == "escape":
            opening = self.status == "Opening..."
            app.action_escape()
            assert not opening or app.list_showing() and app.opened == "gmail", "going back closed the list"
        elif step in PEOPLE and listed:
            row = next((i for i, row in enumerate(app.query_one("#list").rows, 1) if f"Subject {step}" in row), None)
            if row:
                self.picked[step] += 1
                self.line(str(row))
        elif step == "quick enter":
            self.now -= 0.9
            if app.contacts and self.now - self.listed_at >= REPEAT:
                return  # a new email to someone who also gets a reply isn't followed here
            before = app.ticket, len(self.jobs)
            self.line("")
            assert self.now - self.listed_at >= REPEAT or not self.box and (app.ticket, len(self.jobs)) == before, "chosen unread"
            if (app.ticket, len(self.jobs)) != before:
                self.picked.update(list(PEOPLE))  # the highlighted one
        elif step in ("quit", "quick quit"):
            self.quit(0.1 if step == "quick quit" else 1)
        elif step not in PEOPLE and (step != "email example" or len(app.mails) > 1):  # one match opens at once
            self.line(step)
        self.check()

    def quit(self, after):
        self.now += after - 1
        was_asked = self.asked is not None and self.now - self.asked >= REPEAT
        unsent = {who for who, text in self.text.items() if text}
        self.line("quit")
        assert self.app.exited == (was_asked or not unsent and not self.sending) or (
            self.app.exited and self.asked is not None and unsent <= set(self.sending)), "quit without asking, or never"
        if not self.app.exited:
            self.asked = self.now
            assert "again" in self.status and all(who in self.status for who in self.sending)

    def hear(self):
        if not self.results:
            return
        done = self.results.pop(0)
        going, news = set(self.app.replying.values()), len(self.news)
        done.done(done.result, done.error)
        for who in going - set(self.app.replying.values()):
            self.asked = None
            del self.sending[who]
            told = [(text, timeout) for text, timeout in self.news[news:] if who in text]
            if isinstance(done.error, (type(None), mail.PartlySent)):
                del self.text[who]
                self.unsure.discard(who)
            elif isinstance(done.error, mail.MaybeSent):
                self.unsure.add(who)
            if done.error:
                assert any(timeout == UNTIL_DISMISSED for _, timeout in told), "bad news can go unseen"
            else:
                assert told or who in self.status, "nobody was told it was sent"

    def finish(self):
        """Everything still on its way ends well. Then all that was written and not sent must be there to pick up."""
        if self.box:
            self.close_box(False)
        self.do("close")
        self.do("open gmail")
        while self.jobs or self.results:
            self.do("Gmail ok")
            self.do("hear")
        assert not self.sending
        for uid, who in [*PEOPLE.items(), ("", STRANGER)]:
            if self.text.get(who):
                for step in ("close", "open gmail", "Gmail ok", "hear", uid, "Gmail ok", "hear", "reply") if uid else (f"email {who}",):
                    self.do(step)
                assert self.box and self.who == who, "what was written can't be found"
                self.close_box(False)

    def check(self):
        app = self.app
        assert self.read_uids <= self.picked, "opened an email nobody chose"
        if app.opened == "gmail" and app.list_showing() and not app.contacts:
            drafts = {who for uid, who in PEOPLE.items() for row in app.query_one("#list").rows if f"Draft: Subject {uid}" in row}
            assert drafts == {who for who in PEOPLE.values() if self.text.get(who)}, "a draft isn't marked in the list"


@contextmanager
def desk():
    with (swapped(config, "load", lambda: {"city": None, "accounts": [ME], "calendars": []}), pytest.MonkeyPatch.context() as p):
        app = MailApp()
        app.go_home()
        d = Desk(app)
        for name in ("inbox", "read", "send"):
            p.setattr(mail, name, getattr(d, name))
        yield d


WRITE = ("reply", "write", "send")
MAIL_STEPS = [(s,) for s in (
    "1", "2", "reply", f"email {STRANGER}", "write", "send", "send twice", "escape", "refresh", "back", "close", "open gmail",
    "quit", "quick quit", "quick enter", "Gmail ok", "Gmail offline", "Gmail maybe", "Gmail partly", "hear", "hear", "hear")] + [
    ("open gmail", "Gmail ok", "hear"), ("1", "Gmail ok", "hear"), ("2", "Gmail ok", "hear"), ("1", "Gmail offline", "hear"),
    ("email example", "quick enter"), (*WRITE[:2], "send twice"), WRITE, WRITE, (f"email {STRANGER}", "write", "send"), ("reply", "write", "escape"), ("Gmail offline", "hear"),
    ("Gmail ok", "hear"), ("quit", "quit"), ("reply", "write", "escape", "refresh", "Gmail ok", "hear")]


@tries(500)
@given(st.lists(st.sampled_from(MAIL_STEPS), max_size=16))
@example([("reply", "write", "send twice")])
@example([("reply", "write", "send", "escape", "Gmail ok", "hear")])
@example([("escape", "2", "escape")])
@example([(f"email {STRANGER}", "write", "send", "Gmail maybe", "hear")])
@example([("reply", "write", "send", "Gmail maybe", "hear", "close", "open gmail", "Gmail ok", "hear", "email example", "quick enter")])
@example([("reply", "write", "escape", "refresh", "Gmail ok", "hear"), ("1", "Gmail ok", "hear"), ("reply",)])
def test_an_email_goes_once_to_the_person_shown_and_its_text_is_never_lost(steps):
    """Any order of writing, sending, failing, late results, refreshing and quitting, after opening email 1.

    An email goes at most once for each Ctrl+S, only to whom its box named. Until it is known to have been sent, its words
    are there when the box is opened again, its row says Draft, and quitting asks first. Bad news stays on screen."""
    with desk() as d:
        for step in ("open gmail", "Gmail ok", "hear", "1", "Gmail ok", "hear", *(s for lot in steps for s in lot)):
            d.do(step)
            if d.app.exited:
                return
        d.finish()


# ---- chats ----
CHAT_STEPS = {
    "write, enter": lambda s: (s.new_text(), s.enter()),
    "write": lambda s: s.new_text(),
    "enter": lambda s: s.enter(),
    "quick enter": lambda s: s.enter(0.1),
    "same again, enter": lambda s: s.line(next((t for (place, t) in reversed(s.typed) if place == s.seen() and "text" in t), "text 0")),
    "help, enter": lambda s: isinstance(s.seen(), tuple) and s.line("help"),
    "Help, enter": lambda s: isinstance(s.seen(), tuple) and s.line("Help"),
    "/s, enter": lambda s: isinstance(s.seen(), tuple) and (setattr(s, "count", s.count + 1), s.line(f"/s text {s.count}")),
    "/bakc": lambda s: isinstance(s.seen(), tuple) and s.line("/bakc"),
    "/clear": lambda s: isinstance(s.seen(), tuple) and s.clear(),
    "/help": lambda s: isinstance(s.seen(), tuple) and s.line("/help"),
    "back": lambda s: s.app.action_back(),
    "1": lambda s: isinstance(s.seen(), tuple) or s.line("open 1"),
    "2": lambda s: isinstance(s.seen(), tuple) or s.line("open 2"),
    "site works": lambda s: s.one_job("discord"),
    "site refuses": lambda s: s.one_job("discord", "refused"),
    "site fails": lambda s: s.one_job("discord", "lost"),
    "result arrives": lambda s: s.deliver(),
    "all well": lambda s: s.finish(),
    "it arrives after all": lambda s: (s.arrive(), s.tick(), s.finish()),
    "quit": lambda s: s.quit(1),
    "quick quit": lambda s: s.quit(0.1),
}


@tries(700)
@given(st.lists(st.sampled_from([*CHAT_STEPS, "write, enter", "write, enter", "site fails", "all well", "enter"]), max_size=22))
@example(["write, enter", "site fails", "result arrives", "enter", "/bakc", "write", "enter"])
@example(["write, enter", "site fails", "result arrives", "it arrives after all", "enter"])
@example(["write, enter", "site fails", "result arrives", "help, enter", "same again, enter"])
@example(["write, enter", "site fails", "result arrives", "/clear", "same again, enter"])
@example(["/s, enter", "write"])
@example(["write, enter", "back", "site fails", "result arrives"])
def test_a_question_counts_only_while_it_is_asked_and_nothing_typed_is_lost(steps):
    """Any order of steps from an open chat. The word help, and a message that may already have been sent, go only when
    Enter answers a question still on screen for half a second. A message that arrives after all is not in doubt any more.
    What was typed is sent, shown on its chat's page or in the input, unless the user replaced it or cleared it, and quitting
    asks first. News of a failure stays, if the user is elsewhere."""
    with simulated() as sim:
        app, news, lots, dropped, going, quit_at, asked = sim.app, [], {}, set(), {}, [None] * 4, [0, ""]
        page = {}  # chat -> the user's own messages on the site's page

        class Site(chat.load):
            def page(self):
                return super().page() + [Message("me", t, mine=True) for t in page.get(self.current, [])]

            def send(self, item, line):
                if sim.outcome == "refused":
                    raise NotSent("draft")
                try:
                    super().send(item, line)
                except Exception:
                    lots.setdefault(item.id, []).append(line)
                    raise
                page.setdefault(item.id, []).append(line)
                lots[item.id] = [t for t in lots.get(item.id, []) if t != line]

        def box():
            return app.query_one("#command")

        def say(text, real=app.say):
            asked[:] = sim.time, box().value.strip() if "press Enter again" in text else ""
            real(text)

        def send_dm(site, item, text, real=app.send_dm):
            if text in lots.get(item.id, []) or text.lower() == "help":
                assert asked[1] == text and "press Enter again" in sim.shown("#status") and sim.time - asked[0] >= REPEAT, \
                    "sent without asking"
            going[site] = (site, item.id), text
            real(site, item, text)

        def arrive():
            for item, texts in lots.items():
                page.setdefault(item, []).extend(texts)
            lots.clear()

        def type_over(line, real=sim.type):
            if (sim.seen(), box().value.strip()) not in sim.finished:  # else Enter was pressed on it, so it has to be kept
                dropped.add(box().value.strip())
            real(line)

        def clear():
            dropped.update(app.not_sent.get(sim.seen(), []))
            sim.line("/clear")

        def owed():
            sure = {t for texts in page.values() for t in texts}
            return {(place, t) for place, t in sim.typed if isinstance(place, tuple) and "text" in t and t not in sure | dropped}

        def leave(after):
            before, again = owed(), quit_at[1]
            when = quit_at[0] if quit_at[2] is not None and before <= quit_at[2] and quit_at[3] == going else None  # else it was asked about something else
            sim.time += after
            app.leave()
            late = when is not None and sim.time - when >= REPEAT
            if app.exited:
                assert late or before <= set(going.values()) and (when is not None or not going), (before, "lost by quitting")
            else:
                assert "again" in sim.shown("#status").lower() and not (again and late), "can't quit"
            quit_at[:] = sim.time, True, before, dict(going)

        def deliver(real=sim.deliver):
            error, sending = sim.results[0].error if sim.results else None, dict(app.sending)
            known = {k: list(v) for k, v in app.unconfirmed.items()}
            shown, before = [m.text for m in app.messages], len(news)
            real()
            for site, item in sending.items():
                if site not in app.sending:
                    going.pop(site)
                if site not in app.sending and error and (sim.seen() != (site, item.id)):
                    assert any(t == UNTIL_DISMISSED and SHOWN[item.id] in text for text, t in news[before:]), "news lost"
            if app.chat_ready and shown and error is None:
                for text in {m.text for m in app.messages if m.mine} - set(shown):
                    if text in known.get(sim.seen(), []):
                        assert text not in app.unconfirmed[sim.seen()] and box().value.strip() != text, "still in doubt"
        app.say, app.send_dm = say, send_dm
        app.notify = lambda text, timeout=5, **k: news.append((text, timeout))
        sim.type, sim.arrive, sim.quit, sim.clear, sim.deliver = type_over, arrive, leave, clear, deliver
        with patch.object(chat, "load", Site):
            for step in ("open discord", "1"):
                sim.line(step)
                sim.finish()
            for step in steps:
                if not step.endswith("quit"):
                    quit_at[1] = False  # not the very next thing
                CHAT_STEPS[step](sim)
                assert not sim.broken, sim.broken
                if app.exited:
                    return
            waiting = {(p, t) for w in sim.workers.values() for p, t in owed() if w.jobs or sim.results}
            for place, text in owed() - waiting:
                kept = [app.unsent.get(place, ""), *app.unconfirmed.get(place, []), *app.not_sent.get(place, [])]
                assert any(text in k for k in kept) or sim.seen() == place and text in box().value, (place, text)


WORDS = ["quit", "exit", "help", "back", "refresh", "reply", "today", "close", "city", "open", "email", "Quit", "dm", "now", "sam",
         "9" * 4301, "gmail", "discord", "at six", "?", "/quit", "²"]
lines = st.lists(st.sampled_from(WORDS), min_size=1, max_size=4).map(" ".join)
ALONE = {"quit", "exit", "help", "back", "refresh", "reply", "today"}


@tries(500)
@given(lines, st.sampled_from(["home", "list", "email"]))
def test_a_sentence_that_starts_with_a_command_does_nothing(line, place):
    with desk() as d:
        for step in {"home": [], "list": ["open gmail", "Gmail ok", "hear"], "email": ["open gmail", "Gmail ok", "hear", "1", "Gmail ok", "hear"]}[place]:
            d.do(step)
        d.app.set_city = lambda *a: None
        before = d.app.opened, d.app.reading, d.app.ticket, d.app.exited, d.box, len(d.jobs)
        d.line(line)  # whatever it is, the app survives it
        verb, _, rest = line.partition(" ")
        after = d.app.opened, d.app.reading, d.app.ticket, d.app.exited, d.box, len(d.jobs)
        if rest and verb.lower() in ALONE or verb.lower() not in {*ALONE, "close", "open", "email"}:
            assert after == before and d.status
        assert d.app.exited == (line.lower() in ("quit", "exit"))


@tries(300)
@given(lines, st.sampled_from(["list", "chat", "failed chat", "found"]))
@example("city at six", "list")
def test_nothing_typed_among_chats_is_looked_up_online(line, place):
    with simulated() as sim:
        asked = []
        sim.app.set_city, sim.app.load_part = lambda *a: asked.append(a), lambda *a: None
        for step in ("open discord", *{"list": (), "found": ("open dm with b",)}.get(place, ("1",))):
            sim.line(step)
            sim.finish("lost" if step == "1" and place == "failed chat" else "ok")
        sim.app.on_input_submitted(SimpleNamespace(value=line, input=sim.app.query_one("#command")))
        assert not asked


# ---- Gmail ----
def read_html(page):
    return mail.body_text(mail._parse(b"Content-Type: text/html; charset=utf-8\r\n\r\n" + page.encode()))


between = st.lists(st.sampled_from(["<b>", "</b>", "<span style='x'>", "</span>", " ", "\n", "</small>", "<small>"]), max_size=3).map("".join)


@tries(300)
@given(st.integers(0, 999), between, st.sampled_from(["<sup>", "<SUP class=a>", "<sup\n>"]),
       st.sampled_from(["", " ", "<b>", "\n<small> <b>"]), st.integers(0, 999))
def test_a_raised_number_never_joins_the_one_before_it(price, before, sup, inside, cents):
    """$19 with a small raised 99 was shown as $1999."""
    shown = read_html(f"<p>${price}{before}{sup}{inside}{cents}</sup> today</p>")
    assert [int(n) for n in re.findall(r"\d+", shown)] == [price, cents]


@pytest.mark.parametrize("page", ["$19<!-- cents --><sup>99</sup>", "$19&#8203;<sup>99</sup>",
                                  "$19<span style='vertical-align:super'>99</span>", "$19<sup></span>99</sup>"],
                         ids=["comment", "invisible", "style", "stray tag"])
def test_a_number_raised_another_way_does_not_join_either(page):
    assert "1999" not in read_html(page)


@tries(300)
@given(st.dates(date(1971, 1, 2), date(9998, 12, 30)), st.integers(0, 23), st.sampled_from(["", "garbage", "Thu, 99 Foo 2019"]),
       st.booleans())
def test_the_year_and_doubt_of_an_emails_date_are_shown(day, hour, bad, good):
    """Without a readable date, New Year 1970 was shown. An old email looked like this year's."""
    written = f"{day:%d %b %Y} {hour:02}:00:00 +0000" if good else bad
    when = mail._date(mail._parse(f"Date: {written}\r\n\r\n".encode()))
    shown = mail.show_date(when), mail.show_date(when, short=True)
    if not good:
        assert shown == ("unknown", "-")
    else:
        year = when.astimezone().year
        assert all((str(year) in text) == (year != datetime.now().year) for text in shown)


UNITS = sorted({a + b for a in "a<>()@,;:\" \\=?" for b in "a<>()@,;:\" \\"})


def seconds(work, *args):
    start = time.process_time()
    with suppress(RuntimeError):  # refusing is fine
        work(*args)
    return time.process_time() - start


def test_no_repeated_piece_makes_a_reply_header_slow():
    """Every pair of 13 characters, repeated in a header of 6,000. One took 15 s. Python's own parser isn't counted."""
    with patch.object(mail, "_addresses", lambda *a: []):
        for unit in UNITS:
            head = mail._parse(f"Reply-To: {(unit * 3000)[:6000]}\r\n\r\n".encode())
            assert min(seconds(mail._all_addresses, head, "Reply-To") for _ in range(2)) < 0.1, unit


def test_a_senders_name_of_quotes_does_not_freeze_the_list():
    """10,000 characters took 0.7 s, 40,000 took 11 s, and nothing else in the app ran meanwhile."""
    head = mail._parse(("From: " + "\r\n ".join(['\\"' * 450] * 11) + "\r\n\r\n").encode())
    head["From"]
    assert seconds(mail._addresses, head, "From") < 0.1


names = st.one_of(st.text(st.sampled_from("ab \u2800\u200b\u3164W\u4f60,<>@\"\n\x1b\u202e"), max_size=60),
                  st.sampled_from(["W" * 99, "\u4f60" * 30, "ann@bank.example, " * 5]))


@tries(200)
@given(st.lists(names, min_size=1, max_size=5))
def test_every_address_an_email_goes_to_is_shown_whatever_the_names(people):
    """A long or invisible name pushed the next address out of sight."""
    to = SimpleNamespace(addresses=[SimpleNamespace(display_name=n, addr_spec=f"p{i}@example.com") for i, n in enumerate(people)])
    shown = recipients(to)
    assert [shown.count(f"<p{i}@example.com>") for i in range(len(people))] == [1] * len(people) and not unsafe(shown)
    assert "\n" not in shown and cell_len(shown) <= len(people) * (24 + len(" <p0@example.com>, ")) + 14
    assert (f"{len(people)} addresses" in shown) == (len(people) > 1)


@tries(300)
@given(st.lists(st.tuples(st.sampled_from(["Sam Lee", "Sam Roe", "Bo", "boss@bank.example", "sam@example.com", ""]),
                          st.sampled_from(["sam@example.com", "sal@example.com", "x@evil.example", "Sam@Example.com", ""]),
                          st.booleans()), max_size=5),
       st.sampled_from(["sam", "sa", "Sam Lee", "lee", "am", "boss", "boss@bank", "boss@bank.example", "sam@", "sam@example.com", "x@evil", "o"]))
def test_everyone_a_name_could_mean_is_offered_and_an_address_is_never_a_name(listed, typed):
    """The only match is written to at once, so nobody else who fits may be left out."""
    accounts = [ME, {"label": "jobs", "email": "work@example.com"}]
    mails = [mail.Mail(accounts[a], str(i), name or address, "", mail.UNDATED, address=address)
             for i, (name, address, a) in enumerate(listed)]
    try:
        found = {(c.address.lower(), c.account["email"]) for c in mail.find_people(mails, typed, accounts)}
    except ValueError:
        assert "@" in typed
        found = set()
    if typed in ("boss@bank.example", "sam@example.com"):
        assert found == {(typed, a["email"]) for a in accounts}
        return
    fits = set()
    for name, address, a in listed:
        words = re.findall(r"\w+", address.lower() if "@" in typed else f"{name if name != address else ''} {address}".lower())
        starts = address.lower().startswith(typed) if "@" in typed else all(any(w.startswith(t) for w in words) for t in typed.lower().split())
        if address and starts:
            fits.add((address.lower(), accounts[a]["email"]))
    assert found == fits


def whatever_fails(lots):
    try:
        yield from lots
    except RuntimeError as e:
        raise AssertionError("one broken account hid the rest") from e


@tries(300)
@given(st.lists(st.one_of(st.none(), st.lists(st.integers(1, 28), max_size=4)), min_size=1, max_size=4), st.randoms(use_true_random=False))
def test_a_late_account_moves_and_hides_nothing(accounts, order):
    """Each account gives the days of its emails, or fails. They answer in any order, and a slow one held up all the rest."""
    who = [{"label": f"a{i}", "email": f"a{i}@example.com"} for i in range(len(accounts))]
    jobs, left = [], list(range(len(accounts)))
    order.shuffle(left)

    class Pool:
        def __init__(self, **k): pass
        def shutdown(self, **k): pass

        def submit(self, fn, account):
            jobs.append(Future())
            return jobs[-1]

    def wait(waiting, timeout=None, return_when=None):
        if timeout is None and not any(jobs[i] in waiting and jobs[i].done() for i in range(len(jobs))):
            i = left.pop()
            days = accounts[i]
            if days is None:
                jobs[i].set_exception(RuntimeError(f"bad {i}"))
            else:
                jobs[i].set_result([mail.Mail(who[i], f"{i}.{n}", "", "", datetime(2026, 1, d, tzinfo=timezone.utc))
                                    for n, d in enumerate(days)])
        return SimpleNamespace(done={j for j in waiting if j.done()}, not_done={j for j in waiting if not j.done()})
    before, lots, known = [], 0, set()
    with patch.object(mail, "ThreadPoolExecutor", Pool), patch.object(mail, "wait", wait):
        for mails, errors, names in whatever_fails(mail.arriving(who, 0)):
            lots += 1
            assert mails[:len(before)] == before, "an email already listed moved"
            new = [m.when for m in mails[len(before):]]
            assert new == sorted(new, reverse=True)
            came, known = known, {i for i in range(len(who)) if who[i]["label"] not in names}
            assert sum(bool(accounts[i]) for i in known - came) <= 1, "one was held up for another"
            assert len(mails) == sum(len(accounts[i] or []) for i in known) and len(errors) == sum(accounts[i] is None for i in known)
            assert mails or not names, "said to be empty while an account is still to come"
            before = mails
    assert not names and lots


# ---- settings ----
@tries(150)
@given(st.lists(st.one_of(st.binary(max_size=12), st.sampled_from([b"{", b"[]", b'{"accounts": 5}', b"{}", b'{"city": null}'])),
                min_size=1, max_size=5))
def test_starting_fresh_keeps_every_damaged_file_and_never_moves_a_good_one(contents):
    with new_mac():
        config.path().parent.mkdir()
        kept = []
        for raw in contents:
            config.path().write_bytes(raw)
            try:
                config.load()
                good = True
            except config.Damaged:
                good = False
            aside = config.start_fresh()
            assert (aside is None) == good == config.path().exists()
            kept += [(aside, raw)] if aside else []
            assert all(path.read_bytes() == old for path, old in kept)


@tries(100)
@given(st.lists(st.sampled_from(["a@b.co", "c@d.co"]), unique=True), st.lists(st.sampled_from(["x", "y"]), unique=True))
def test_choosing_a_city_keeps_what_was_connected_since_the_app_started(emails, calendars):
    with new_mac():
        saved = {"accounts": [{"label": e, "email": e} for e in emails], "calendars": [{"label": c} for c in calendars]}
        config.save({"city": None, **saved})
        here = SimpleNamespace(screen_stack=[None], status_is=lambda text: True, open_app=lambda name: None)
        MiniTerminal.got_city(here, "", {"name": "Here", "lat": 1, "lon": 2}, None)
        assert config.load() == here.cfg == {"city": {"name": "Here", "lat": 1, "lon": 2}, **saved}


@contextmanager
def desk_free_app():
    config.save({})
    app = Headless()
    app.go_home()
    yield app


# ---- weather ----
WRONG = ["Orgeon", "ON", "x", "Texas", "Mane", "Or egon"]
REGIONS = {"Oregon": {0}, "OR": {0}, "Maine": {1}, "me": {1}, "USA": {0, 1}, "United States": {0, 1}, "": {0, 1}, **dict.fromkeys(WRONG, set())}
PLACES = [{"name": "Portland", "admin1": "Oregon", "population": 650_000}, {"name": "Portland", "admin1": "Maine", "population": 68_000}]


@tries(200)
@given(st.lists(st.sampled_from(list(REGIONS)), max_size=3), st.permutations(PLACES))
@example(["Mane", "USA"], PLACES)
def test_a_region_that_fits_no_place_is_never_ignored(region, places):
    """London, ON gave London, England, and Portland, Mane, USA gave Oregon, because the country fits."""
    fits = set.intersection({0, 1}, *(REGIONS[r] for r in region))
    with cities(*places):
        try:
            found = weather.find_city(", ".join(["Portland", *region]))
        except RuntimeError as e:
            assert not fits and "after the comma" in str(e) and "Portland" in str(e)
        else:
            assert fits and places[int(found["lat"])] == PLACES[min(fits)]


def transport_errors(kind=httpx.RequestError):
    return [kind, *(k for sub in kind.__subclasses__() for k in transport_errors(sub))]


@pytest.mark.parametrize("answer", [*transport_errors(), 301, 404, 429, 500, 503, "not JSON"])
def test_a_weather_service_that_fails_is_explained_in_plain_words(answer):
    def get(url, **k):
        if isinstance(answer, type):
            raise answer("[Errno 8] nodename nor servname provided")
        return httpx.Response(200 if answer == "not JSON" else answer, text="<html>", request=httpx.Request("GET", url))
    with patch.object(httpx, "get", get):
        for ask in (lambda: weather.find_city("Here"), lambda: weather.forecast({"name": "Here", "lat": 1, "lon": 2})):
            with pytest.raises(Exception) as said:
                ask()
            assert "weather service" in str(said.value) and "Errno" not in str(said.value)


# ---- how a chat is drawn, and crashes ----
@tries(200)
@given(st.lists(st.tuples(st.sampled_from(["Sam", "You", "B" * 50, "\u4f60" * 20]), st.text("ab \n\u4f60:You", max_size=60)), min_size=1, max_size=4),
       st.integers(8, 60))
def test_wrapping_never_puts_someones_words_at_the_left_edge(messages, width):
    """However narrow the window, a long message can't imitate another sender's line. Nothing is lost by wrapping."""
    page = chat.transcript([Message(who, what) for who, what in messages], [], [])
    drawn, letters = chat.wrap(page, width), lambda x: "".join(x.split())
    starts = [line for line in drawn.split("\n") if line and line[0] != " "]
    assert len(starts) == len(messages) and letters(drawn) == letters(page)
    assert all(cell_len(line) <= max(width, 6) for line in drawn.split("\n"))


@tries(100)
@given(st.text(min_size=1, max_size=20).map(lambda t: f"private{t}"), st.sampled_from([ValueError, KeyError, OSError, NotSent]), st.booleans())
def test_a_crash_never_prints_what_was_on_screen(private, kind, sending):
    with new_mac(), desk_free_app() as app:
        app._exit_renderables, app._close_messages_no_wait, app.messages = [], lambda: None, [Message(private, private)]
        app.sending = {"discord": Chat("1", "Sam")} if sending else {}
        type(app).features = frozenset()
        with patch.object(App, "_fatal_error") as textuals_own:
            try:
                raise kind(private)
            except Exception as e:
                app._exception = e
                app._fatal_error()
        assert not textuals_own.called, "it shows the values in the code"
        shown, = map(str, app._exit_renderables)
        assert "private" not in shown and kind.__name__ in shown and ("may or may not have been sent" in shown) == sending


@tries(300)
@given(st.lists(st.sampled_from("abc"), max_size=5), st.lists(st.sampled_from("abc"), max_size=5), st.integers(0, 5))
def test_only_messages_below_the_last_known_one_count_as_new(before, new, scrolled):
    """Else an old message with the same words would settle the doubt about one that never arrived."""
    before, new = ([Message("me", t, mine=True, when=when) for t in texts] for texts, when in ((before, "old"), (new, "new")))
    older = [Message("me", "a", mine=True, when="older")] * scrolled
    assert chat.added(before, older + before + new) == (new if before else [])
    assert chat.added(before, older) == []


# ---- the chat sites: what a send may report, with the real send() on a page in memory ----
class Clock:
    """Time passes only while the page is waited for. Things happen on the page when their time comes."""

    def __init__(self):
        self.now, self.due, self.order = 100.0, [], itertools.count()

    def monotonic(self):
        return self.now

    def after(self, seconds, act):
        self.due.append((self.now + seconds, next(self.order), act))

    def wait(self, ms):
        self.now += ms / 1000
        for item in sorted(d for d in self.due if d[0] <= self.now):
            self.due.remove(item)
            item[2]()


# What becomes of one message: whether Enter works, when it shows, when that is settled, and how.
FATES = st.sampled_from([(True, 0, 0.3, "sent"), (True, 0, 3, "sent"), (True, 0, 0.3, "failed"), (True, 0, 3, "failed"),
                         (True, 0, 99, "sent"), (True, 3, 3.2, "sent"), (True, 3, 3.2, "failed"), (True, 99, 99, "sent"), (True, 5, 5.2, "sent"), (True, 0, 1, "quietly failed"),
                         (False, 0, 0, "")])
SENDS = st.lists(st.tuples(st.sampled_from(["ok", "**ok**", "see https://a.example/b"]), FATES, st.sampled_from([0, 0, 1, 4]),
                           st.sampled_from(["", "", "namesake", "older", "friend", "gone"])), min_size=1, max_size=4)


class DiscordPage(Discord):
    """Only what the page itself would do is replaced."""

    def __init__(self, clock):
        super().__init__("http://127.0.0.1:9", timeout=1, confirm_timeout=2)
        self.t, self.rows, self.typed, self.ids = clock, [], "", 1
        self._page = SimpleNamespace(wait_for_timeout=clock.wait, is_closed=lambda: False,
                                     keyboard=SimpleNamespace(insert_text=lambda text: setattr(self, "typed", text)),
                                     locator=lambda css: SimpleNamespace(filter=lambda **k: SimpleNamespace(count=lambda: 0)))
        self._open = Chat("5", "Trip")
        self.box = SimpleNamespace(element_handle=lambda: self.box, count=lambda: 1, click=lambda: None,
                                   evaluate=lambda js: [self.typed, "label"], press=lambda key: key == "Backspace" and setattr(self, "typed", ""))
        for name in ("_check", "_check_open"):
            setattr(self, name, lambda *a: None)
        self._guard = lambda *a: SimpleNamespace(evaluate=lambda js: None)
        self._composer, self._draft = lambda chat: self.box, lambda box: self.typed

    def add(self, text, state, own=True):
        self.ids += 1  # this computer's clock, which numbers a message on its way, is far ahead of Discord's
        row = SimpleNamespace(id=self.ids + 1000 * (state == "sending") << 22 | (state != "sending"), text=text.replace("*", ""), state=state, own=own)
        self.rows.append(row)
        return row

    def _read(self, chat):
        return [Row(r.id, Message("me", r.text), r.state, r.text, r.own) for r in self.rows]

    def _enter(self, box, guard):
        self.pressed(self.typed)

    def other(self, who, text):
        if who != "gone":
            self.add(text, "sent", own=who == "namesake")

    def settle(self, row, how):
        row.state = how.split()[-1]
        if how == "sent":  # a delivered message gets a new id, below the others
            self.rows.remove(row)
            self.rows.append(row)
            self.ids += 1
            row.id = self.ids << 22 | 1


class InstagramPage(Instagram):
    def __init__(self, clock):
        super().__init__(timeout=2)
        self.t, self.rows, self.typed = clock, [SimpleNamespace(who="Sam sent", text=t, rest="") for t in ("hello", "hi")], ""
        self._page = SimpleNamespace(wait_for_timeout=clock.wait, is_closed=lambda: False,
                                     evaluate_handle=lambda js, s: SimpleNamespace(as_element=lambda: self.rows[-1]),
                                     locator=lambda css: SimpleNamespace(filter=lambda **k: self.box))
        self._open = Chat("5", "Trip"), "5"
        self.box = SimpleNamespace(count=lambda: 1, element_handle=lambda timeout: self.box,
                                   fill=lambda text, timeout: setattr(self, "typed", text))
        self._guard, self._look_refused = lambda *a: None, lambda: None

    def add(self, text, state, own=True):
        row = SimpleNamespace(who="You sent" if own else "Sam sent", text=text, rest="")
        self.rows.append(row)
        if state:
            self.settle(row, state)
        return row

    def _look(self):
        last = next((i for i, r in enumerate(self.rows) if r is self._last), -1)
        return {"url": self.url.replace("inbox", "t/5"), "dialog": None, "lists": 1, "chats": [], "last": last,
                "panes": ["Trip"], "composers": [self.typed],
                "messages": [{"heads": [r.who], "mine": r.who == "You sent", "body": r.text, "date": "", "rest": r.rest, "later": -1 < last < i}
                             for i, r in enumerate(self.rows)]}

    def _enter(self, box, guard):
        self.pressed(self.typed)

    def other(self, who, text):
        if who == "older":
            self.rows.insert(0, SimpleNamespace(who="You sent", text=text, rest=""))
        elif who == "gone":  # the row it counts from is taken back
            self.rows = [r for r in self.rows if r is not self._last] or self.rows
        else:
            self.add(text, "sent", own=False)

    def settle(self, row, how):
        preview = "Why most diets fail" if "https" in row.text else "3:04 PM"
        row.rest = {"sent": preview, "sending": "Sending\u2026", "failed": "Failed to send. Tap to retry"}[how.split()[-1]]


@pytest.mark.parametrize("kind", [DiscordPage, InstagramPage])
@tries(400)
@example([("ok", (True, 0, 0.3, "sent"), 0, "")])
@example([("ok", (True, 0, 3, "sent"), 0, ""), ("ok", (True, 0, 99, "sent"), 0, "")])
@example([("ok", (True, 3, 3.2, "sent"), 0, ""), ("ok", (False, 0, 0, ""), 0, "")])
@example([("ok", (True, 5, 5.2, "sent"), 0, "gone"), ("ok", (True, 99, 99, "sent"), 0, "")])
@example([("ok", (True, 0, 1, "quietly failed"), 0, "")])
@example([("ok", (True, 0, 3, "sent"), 0, ""), ("ok", (True, 0, 3, "sent"), 0, "namesake"), ("ok", (True, 3, 3.2, "sent"), 0, "")])
@example([("ok", (True, 3, 3.2, "failed"), 4, ""), ("ok", (True, 0, 0.3, "sent"), 0, "")])
@given(SENDS)
def test_sent_is_only_said_once_this_very_message_arrived(kind, sends):
    """Equal messages may still be on their way, or come from a namesake or from far up the chat. On Discord, nobody else
    with that name is taken to write the same once a message has left no trace: the page couldn't tell which is which.
    Without an equal message still in doubt, one that arrives in time is confirmed.
    """
    send_all(kind, sends)


@pytest.mark.parametrize("sends", [
    pytest.param([("ok", (True, 0, 3, "sent"), 0, ""), ("ok", (True, 3, 3.2, "sent"), 0, ""), ("ok", (True, 3, 3.2, "sent"), 0, "")],
                 id="the third of three equal messages is called sent when the second arrives"),
    pytest.param([("ok", (True, 3, 3.2, "failed"), 0, ""), ("ok", (False, 0, 0, ""), 0, "")],
                 id="text stays in the box unmentioned when an earlier equal message fails")])
def test_discord_never_takes_an_earlier_equal_message_for_this_one(sends):
    send_all(DiscordPage, sends)


def send_all(kind, sends):
    clock = Clock()
    with patch.object(discord_dm, "time", clock), patch.object(instagram, "time", clock):
        page, fates, others = kind(clock), [], 0
        for i, (text, fate, pause, noise) in enumerate(sends):
            works, shows, _, how = fate
            page.typed, mine, presses = "", {"state": "none"}, []
            equal = [state for words, state in fates if words == text.strip("*")]
            fates.append((text.strip("*"), mine))
            unseen = shows or not works or any(state["state"] == "none" for state in equal)
            if noise and not (noise == "namesake" and unseen):
                others += noise == "namesake"
                clock.after(0.5, lambda noise=noise, text=text: page.other(noise, text.replace("*", "") if kind is DiscordPage else text))

            def pressed(typed, mine=mine, fate=fate):
                presses.append(typed)
                works, shows, settles, how = fate
                if works:
                    page.typed = ""

                    def show():
                        row = page.add(typed, "" if kind is InstagramPage and how.startswith("quietly") else "sending")
                        clock.after(settles - shows, lambda: (page.settle(row, how), mine.update(state=how)))
                        mine.update(state="shown")
                    clock.after(shows, show) if shows else show()
            page.pressed, was = pressed, [dict(state) for state in equal]
            try:
                page.send(Chat("5", "Trip"), text)
                assert mine["state"] == "sent", "said to be sent"
            except Unconfirmed as e:
                sure = not equal if kind is InstagramPage else all(state["state"] in ("sent", "failed") for state in was)
                assert not sure or (others if kind is DiscordPage else any(s[3] for s in sends)) or (fate[:3], how) != ((True, 0, 0.3), "sent"), f"it had arrived: {e}"
            assert presses == [text] and page.typed == ""
            for _ in range(pause * 10):  # in steps, as what happens may lead to more
                clock.wait(100)


@pytest.mark.parametrize("site", ["discord", "instagram"])
def test_text_left_in_the_chats_box_is_mentioned_and_a_refusal_is_the_last_load(site, tmp_path):
    """Exhaustive: a send with one of 9 faults at every use of the page. Then every order of two calls with each error status."""
    with standing_in(tmp_path) as make:
        world, backend = make(site)
        play(world, backend, ("open Sam",))
        start = world.touches
        play(world, backend, ("send",))
        cases = [(fault, at) for fault in FAULTS if fault != "dead" for at in range(start, world.touches)]
        for fault, at in cases:
            world, backend = make(site)
            backend.open_chat(SAM)
            world.fault, world.fault_at = fault, at
            try:
                backend.send(SAM, TEXT)
            except (NotSignedIn, NotSent, Unconfirmed) as e:
                left = world.is_open and world.boxes["101"]
                assert not left or browser.LEFT in str(e), (fault, at, world.log[-6:])
        assert len(cases) > 100
        world, backend = make(site)  # Enter does nothing, and then the text can't be taken out either
        backend.open_chat(SAM)
        world.key, world.type = lambda *a: None, lambda text, real=world.type: text and real(text)
        with pytest.raises(Unconfirmed, match=re.escape(browser.LEFT)):
            backend.send(SAM, TEXT)
        assert world.boxes["101"] == TEXT
        for status, *steps in itertools.product((400, 403, 404, 429, 500, 503), STEPS, STEPS):
            world, backend = make(site, {"status": status})
            refused = 0
            for step in ("chats", *steps):
                loads, launches = world.log.count("goto"), world.launches
                with suppress(Exception) if refused else pytest.raises(RuntimeError, match=str(status)):
                    STEPS[step](backend)
                assert not refused or (loads, launches) == (world.log.count("goto"), world.launches)
                refused += 1


@pytest.mark.parametrize("site, late", [("discord", False), ("discord", True), ("instagram", False), ("instagram", True)])
def test_text_left_in_the_box_is_mentioned_if_the_page_stops_answering(site, late, tmp_path):
    """At every use of the page after typing, up to Enter or (late) after it, also if Enter does nothing."""
    with standing_in(tmp_path) as make:
        for enter_works in (True, False):
            def opened():
                world, backend = make(site)
                backend.open_chat(SAM)
                if not enter_works:
                    world.key = lambda key, chat, real=world.key: key == "Enter" or real(key, chat)
                return world, backend
            world, backend = opened()
            with suppress(Unconfirmed):
                backend.send(SAM, TEXT)
            typed, enter = world.log.index("type" if site == "discord" else "fill"), world.log.index("press")
            ats = range(enter + 1, world.touches) if late else range(typed + 1, enter + 1)
            left = 0
            for at in ats:
                world, backend = opened()
                world.fault, world.fault_at = "dead", at
                with pytest.raises((NotSent, Unconfirmed)) as said:
                    backend.send(SAM, TEXT)
                assert world.is_open
                if world.boxes["101"]:
                    left += 1
                    assert browser.LEFT in str(said.value)[:200], (enter_works, at, world.log[-5:])
            assert left or late and enter_works


@pytest.mark.parametrize("why", ["short", ("a long reason " * 12).strip()])
def test_the_reason_never_pushes_text_left_behind_off_the_screen(why):
    """The status line cuts an error after 200 characters."""
    with pytest.raises(Unconfirmed) as said, Discord("http://127.0.0.1:9")._typing(lambda: False, Unconfirmed):
        raise RuntimeError(why)
    assert browser.LEFT in str(said.value)[:200] and why in str(said.value)


def test_a_list_that_never_ends_does_not_hold_the_app(tmp_path):
    """Listing stops after 1000 chats. So must looking for one that isn't near the visible part."""
    with standing_in(tmp_path) as make:
        world, d = make("discord")
        d.chats()
        ids = itertools.count(1000)

        def rows():
            assert (n := next(ids)) < 1000 + 3 * discord_dm.CHAT_LIMIT, "it never stops"
            return [Chat(str(n), f"Friend {n}")]
        d._sidebar = rows
        assert len(d.chats()) == discord_dm.CHAT_LIMIT
        world.show("home")
        with pytest.raises(RuntimeError, match="didn't appear"):
            d.open_chat(Chat("9", "Someone far down"))


def test_one_request_loads_at_most_one_page(tmp_path):
    """Exhaustive: every order of two calls, with a chat that comes up by itself, or won't go, at every use of the page."""
    broken = {}
    with standing_in(tmp_path) as make:
        for site, plan in itertools.product(("discord", "instagram"), plans(1)):
            world, backend = make(site)
            play(world, backend, plan)
            for fault, at in itertools.product(("other chat", "stuck", "ignored"), range(world.touches)):
                world, backend = make(site)
                world.fault, world.fault_at = fault, at
                for step in plan:
                    before = world.log.count("goto")
                    play(world, backend, (step,))
                    if world.log.count("goto") > before + 1:
                        broken.setdefault((site, step, fault), (plan, at))
    assert not broken, broken


# ---- Discord's list ----
@tries(300)
@given(st.lists(st.sampled_from(["Sam", " (direct message)", " (group message)", ", x", ", Offline", " (beta)"]), min_size=1, max_size=4),
       st.sampled_from(["direct", "group"]),
       st.lists(st.sampled_from(["Playing", " (direct message)", " (group message)", ", x", " (a) (b)", "Sam"]), max_size=4),
       st.sampled_from(["whole", "cut", "nothing"]))
def test_whether_a_chat_is_a_group_is_only_said_when_certain(name, kind, status, drawn):
    """A status may look like the end of a label, and a group's name like another chat's label."""
    name, status = "Sam" + "".join(name), "".join(status).strip(" ,")
    label = f"{name} ({kind} message)" + (f", {status}" if status else "")
    shown = {"whole": f"\n{name}\n{status}", "cut": f"\n{name[:5]}\u2026\n", "nothing": ""}[drawn]
    found = listed(label, shown)
    if found.group is not None:
        assert found.group == (kind == "group"), label
    if drawn == "whole":
        assert found.name == name and found.group is not None


@pytest.mark.parametrize("status", ["(group message)", "(direct message)"])
def test_a_status_that_is_only_the_end_of_a_label_is_not_part_of_the_name(status):
    found = listed(f"Sam Lee (direct message), {status}", f"\nSam Lee\n{status}")
    assert (found.name, found.group) == ("Sam Lee", False)


@tries(200)
@given(st.integers(1, 60), st.integers(3, 12), st.lists(st.sampled_from([0.0, 0.05, 0.25, 0.5, 2.0, 9.0]), min_size=1, max_size=6))
def test_every_chat_is_listed_or_the_list_says_it_is_cut(count, room, delays):
    """Discord draws only the rows near the visible part, and may take its time."""
    clock, asked = Clock(), []
    drawn = SimpleNamespace(top=min(3, count - 1))  # it may not start at the top

    def move(top):
        if top == drawn.top or asked and asked[-1] == top:
            return
        asked.append(top)
        clock.after(delays[len(asked) % len(delays)], lambda: setattr(drawn, "top", top))

    def rows():
        return range(drawn.top, min(count, drawn.top + room))

    def evaluate(js):
        if js == discord_dm.SCROLL_TOP:
            there = drawn.top == 0
            move(0)
            return "/channels/@me/0" if there else ""
        more = rows()[-1] < count - 1
        if more:
            move(rows()[-1])
        return more
    page = Discord("http://127.0.0.1:9")
    links = SimpleNamespace(evaluate=evaluate)
    links.first = links.last = links
    page._page = SimpleNamespace(locator=lambda css: links, wait_for_timeout=clock.wait)
    page._sidebar = lambda: [Chat(str(i), str(i)) for i in rows()]
    found = ChatList()
    with patch.object(discord_dm, "time", clock):
        ids = [int(c.id) for c in page._walk_list(found)]
    assert len(ids) == len(set(ids))
    assert set(ids) == set(range(count)) or found.cut
    assert not found.cut or max(delays) > 2


# ---- setup page ----
ASKABLE = [("gmail", "a@example.com"), ("gmail", "b@example.com"), ("calendar", "School"), ("calendar", "school")]
SETUP_STEPS = st.one_of(st.tuples(st.just("ask"), st.sampled_from(ASKABLE)),
                        st.tuples(st.just("yes"), st.sampled_from(["now", "now", "old", "", "x"])),
                        st.tuples(st.just("other"), st.sampled_from(["keep", "city", "gmail", "nope"])),
                        st.tuples(st.just("look"), st.none()), st.tuples(st.just("wait"), st.sampled_from([0.3, 1.5])))


@tries(150)
@given(st.lists(SETUP_STEPS, min_size=2, max_size=9))
@example([("ask", ASKABLE[0]), ("look", None), ("wait", 1.5), ("yes", "now"), ("ask", ASKABLE[3]), ("look", None), ("wait", 1.5), ("yes", "now")])
@example([("ask", ASKABLE[0]), ("look", None), ("wait", 1.5), ("other", "keep"), ("yes", "now")])
@example([("ask", ASKABLE[0]), ("look", None), ("wait", 1.5), ("yes", "x")])
def test_only_a_read_question_that_is_still_open_disconnects_and_only_what_it_names(steps):
    clock = Clock()
    with new_mac() as vault, patch.object(setup_page, "time", clock), patch.object(setup_page.Setup, "look", lambda s: None):
        config.save({"accounts": [{"label": n, "email": n} for k, n in ASKABLE if k == "gmail"],
                     "calendars": [{"label": n} for k, n in ASKABLE if k == "calendar"]})
        vault.update({f"{k}:{n}": "secret" for k, n in ASKABLE})
        page, left, tokens, asked, shown = setup_page.Setup([]), set(ASKABLE), [""], None, None
        for step, what in steps:
            if step == "ask":
                page.submit({"kind": "ask", "item": page.id(*what)})
                asked, shown = what if what in left else None, None
                tokens += [page.question["token"]] if asked else []
            elif step == "look":
                page.page()
                shown = clock.now if asked and shown is None else shown
            elif step == "wait":
                clock.wait(what * 1000)
            elif step == "other":
                page.submit({"kind": what})
                asked = None
            else:
                token = {"now": tokens[-1], "old": tokens[-2] if len(tokens) > 1 else ""}.get(what, what)
                page.submit({"kind": "disconnect", "token": token})
                if asked and token == tokens[-1] and shown is not None and clock.now - shown >= setup_page.READ_FIRST:
                    left.remove(asked)
                    asked = None
            now = config.load()
            assert {("gmail", a["email"]) for a in now["accounts"]} | {("calendar", c["label"]) for c in now["calendars"]} == left
            assert set(vault) == {f"{k}:{n}" for k, n in left}


@tries(200)
@given(st.text(st.sampled_from("a \u200b\u200e\u202e\x1b\n\t<\u0301"), max_size=8))
def test_a_connected_calendar_always_shows_a_name(name):
    """One with nothing visible in its name looked as if nothing was connected."""
    with new_mac(), patch.object(setup_page.Setup, "look", lambda s: None):
        config.save({"calendars": [{"label": name}]})
        card = setup_page.Setup([]).calendar_card(config.load())
        seen = unescape(re.search(r'aria-label="Disconnect (.*?)"', card, re.S)[1])
        assert seen.strip() and not unsafe(seen) and seen == text.shown(name)


# ---- calendars ----
ODD = ["EXRULE:FREQ=WEEKLY", "RRULE:FREQ=SECONDLY", "RRULE:FREQ=DAILY;INTERVAL=0", "RRULE:FREQ=OFTEN", "RRULE:FREQ=DAILY;BYHOUR=x",
       "EXDATE;TZID=Nowhere/Unknown:20261226T100000", "RDATE;TZID=Head Office:20261226T150000", "DTEND;TZID=Nowhere/Unknown:20261226T130000"]


@tries(150)
@given(st.lists(st.lists(st.sampled_from(ODD), max_size=4, unique_by=lambda line: re.split("[;:]", line)[0]), min_size=1, max_size=5),
       st.sampled_from(["20261226", "20261201"]))
def test_events_that_would_be_misread_are_each_counted_and_the_rest_shown(oddities, start):
    """Any mix of old-style exceptions, unknown zones and rules that never end. A known day has the right events or a warning."""
    events = [event(f"n{i}", f"DTSTART:{start}T1{i}0000", *([] if any(x.startswith("RRULE") for x in odd) else ["RRULE:FREQ=DAILY"]), *odd)
              for i, odd in enumerate(oddities)]
    rows, skipped = calendar_rows.read_events(ics(*events), "c", date(2026, 12, 26), 1)
    assert sorted(r[3] for r in rows) == [f"n{i}" for i, odd in enumerate(oddities) if not odd]
    assert skipped == sum(map(bool, oddities))


# ---- every bug fixed after the last commit of test_regressions.py, and what covers its whole class ----
# From the git log, the work log, reviews 1 and 3 to 6, review 2, review 4, review 5 and the newcomer review. There is no
# review 3: its 22 findings are taken from the sections of test_review3.py. Bugs already in the list there are left out.
# N = a property above. P = test_properties.py. R = test_regressions.py. I = test_invariants2.py. Any other file is named.
# E = an example only, and why a property would add nothing.
#
# Emails being written
#   A reply sent twice; a double Ctrl+S; Ctrl+S skipping the subject question
#                                                N test_an_email_goes_once... The question: E test_review3.py, one condition
#   No warning on a draft that may have gone; failure news covered, gone after 15 s or unseen; a kept reply gone after
#   a refresh or once its email left; quitting drops drafts; a row still says Draft; back closes the list; a second
#   Enter opens another email or picks a person nobody read about
#                                                N the same test
#   A sent draft's result heard in another chat or email box
#                                                N the same test, for boxes. In a chat: E test_reply_sending.py, one case
#   Typing ahead, a paste, Esc or Ctrl+S before the box is open
#                                                E test_review3.py, test_review5.py, test_screen2.py: needs Textual's own
#                                                  key queue; a run of the real app takes about half a second
#   Ctrl+C or a closed window while an email finishes
#                                                E test_review5.py: real processes and signals, each way listed
#   Long or blank names push an address out of sight
#                                                N test_every_address_an_email_goes_to_is_shown...
#   A typed address matched a posing name; someone who fits was left out
#                                                N test_everyone_a_name_could_mean...
#   A new email's address repaired or guessed    test_newmail.py test_any_text_as_the_recipient..., already a search
#   A subject cut silently; "Your draft is kept" without saying where; an empty reply says nothing
#                                                E test_review3.py, test_review5.py, test_screen2.py: fixed words, one case
# Gmail
#   Gmail's certificate wasn't checked           E test_mail_security.py: one setting, tried against an impostor
#   Python without certificates                  E test_install.py: one setting
#   A reply misses someone or goes to a made-up address
#                                                I test_a_reply_goes_only_to_addresses_the_header_names_or_is_refused
#   A hostile reply header takes 15 s            N test_no_repeated_piece_makes_a_reply_header_slow. New counterexample below it
#   A small email becomes enormous               I test_a_page_is_never_longer_than_the_limits
#   $19 and 99 joined                            N test_a_raised_number_never_joins... New counterexamples below it
#   Parts and forwarded emails not mentioned     I test_every_part_of_an_email_is_shown_or_named
#   No date shown as 1970; old ones without a year
#                                                N test_the_year_and_doubt_of_an_emails_date_are_shown
#   Skipped files hid text or forwarded parts; marked read too early
#                                                test_mail_slow.py, two comparisons on random emails, and its examples
#   A slow account holds up the rest; late ones move the list; one failure hides the rest
#                                                N test_a_late_account_moves_and_hides_nothing. On screen: E
#                                                  test_late_accounts.py, one case for each place the user can be
#   Gmail dripping for ever; a limit that broke the next visit
#                                                E test_mail_slow.py: real sockets and waits, one for each kind of visit
#   The cut list didn't say so; this Mac's name given to Gmail
#                                                E test_newmail.py, test_review2.py: one line each
#   A long link cut on screen                    E test_app.py: one style setting
# Chats
#   A message that may have gone was sent again without asking, or once the question was replaced; `help` sent to a
#   friend; a late arrival still in doubt or in the input; a sentence starting with / lost; quitting loses text; news
#   of a failure gone after 15 s; /clear        N test_a_question_counts_only_while_it_is_asked...
#   Text typed after a failed or refused one joins it; the rest of a message is a command; an Enter meant for the wait
#   opens a chat; a second Enter opens another one; the doubt is forgotten on reopening
#                                                P TestSending and the sequences from a chat and from a list
#   Only later messages may settle a doubt       N test_only_messages_below_the_last_known_one_count_as_new
#   Wrapped or unconfirmed text imitates a sender
#                                                N test_wrapping_never_puts... P test_an_unconfirmed_text_of_several_lines...
#   Names posing as the user, the app or another chat; accents; escape codes in the status line
#                                                P the tests of names, find and clean. Blank names: E test_chat_names.py
#   A name opened a group                        N test_whether_a_chat_is_a_group_is_only_said_when_certain; what the app does
#                                                  with it: E test_review3.py, one condition
#   A chat stops following new messages; resizing
#                                                E test_terminal.py: Textual's own scrolling
# Commands and screens
#   A sentence starting with quit quits; a huge number ends the app
#                                                N test_a_sentence_that_starts_with_a_command_does_nothing
#   "city hall at six" is looked up online       N test_nothing_typed_among_chats_is_looked_up_online
#   A crash prints private text                  N test_a_crash_never_prints_what_was_on_screen
#   Only the last city asked for counts; a city found late
#                                                E test_review3.py: one ticket number, both orders are listed
#   Quitting waits for a page; closing the window leaves Chrome open; no Terminal window
#                                                E test_terminal.py, test_install.py: real processes
#   Today's page: a late or failed part, an escape code, a long line, the reader's place
#                                                E test_today.py: every order and each part is listed
#   A message that may have gone was called unsent when quitting
#                                                E test_screen2.py: one fixed word
#   Hints, help, small windows, columns, advice that doesn't work
#                                                E test_terminal.py, test_screen2.py, test_newcomer.py: fixed words and sizes
# Discord and Instagram
#   Enter reaches another chat's box; typing or loading after a sign-in page; a failed list stays on a chat; a sign-in
#   page not called that                         I test_site_rules_in_every_short_order_with_every_fault. In Chrome: E test_sitefix.py
#   A message confirmed by an equal one: earlier, older, or a namesake's; a link's preview called a failure
#                                                N test_sent_is_only_said_once_this_very_message_arrived. New counterexamples below it
#   Loading again after a refusal; text left in Chrome's box unmentioned
#                                                N test_text_left_in_the_chats_box... New counterexample below it
#   Two loads for one request                    N test_one_request_loads_at_most_one_page
#   A status with brackets hides the list or changes a name
#                                                N test_whether_a_chat_is_a_group... New counterexample below it
#   A list cut or slow without a word            N test_every_chat_is_listed_or_the_list_says_it_is_cut
#   An Instagram namesake opened                 E test_review4.py, test_sitefix.py: one comparison of two addresses
#   A row with a time dropped; words outside the message not noted; the check's report quotes a page
#                                                E test_sitefix.py: decided by the page's own script, so only Chrome can tell.
#                                                  The report: I test_the_report_is_the_same_whatever_the_page_says
#   A crashed Chrome's lock blocks sign-in       E test_review2.py, test_setup_page.py: each kind of lock is listed
# Settings and setup page
#   Accounts or secrets lost when two windows save, or after a kill or Ctrl+C
#                                                I the tests of windows and failures. Kills: test_settings_lock.py, at every step
#   A calendar whose name differs only in capitals left its secret behind
#                                                N test_only_a_read_question... for removing. Adding: E test_setup_page.py
#                                                  test_every_saved_secret_still_belongs_to_a_listed_calendar, every mix is listed
#   A calendar with nothing visible in its name looked not connected
#                                                N test_a_connected_calendar_always_shows_a_name
#   A city saved over newer settings             N test_choosing_a_city_keeps...
#   Starting fresh replaces a file               N test_starting_fresh_keeps_every_damaged_file...
#   Disconnecting on the page: unread, old or withdrawn questions; the wrong thing removed
#                                                N test_only_a_read_question_that_is_still_open_disconnects...
#   A missing password shown as connected; Done during a check; a calendar replaced without a word; an app that was
#   left alone called removed                    E test_newcomer.py, test_review2.py, test_launcher.py: each state is listed
#   A project's path run as a command            test_launcher.py test_no_path_can_become_a_command, already a search
#   Tests reached the real Keychain              E test_newcomer.py: conftest.py blocks it for all of them
#   Old package versions; undeclared ones        E test_install.py: compares the list with the imports
# Calendar
#   DURATION across a clock change               P test_duration_across_a_clock_change_is_exact
#   The hour that comes twice                    test_free.py test_events_in_the_hour_that_comes_twice, a comparison with a model
#   Zones of one name leak between files         E test_unclear_calendar.py test_every_calendar_keeps_its_own_zone...: 24
#                                                  offsets, and the library keeps one table that is emptied for each file
#   Negative lengths shown differently            E test_unclear_calendar.py: each kind is listed, and the library decides
#   Unknown zones, EXRULE and endless repeats shown as certain
#                                                N test_events_that_would_be_misread_are_each_counted...
#   An unreadable file quoted                    E test_unclear_calendar.py: one place catches every error
#   Free time beside a calendar not fully read   E test_free.py: one condition. Overlaps: I the tests of free time
#   Faster reading changes the result            test_faster_calendar.py, already a search
# Weather
#   An unknown region ignored                    N test_a_region_that_fits_no_place_is_never_ignored. New counterexample below it
#   Technical words when it can't be reached     N test_a_weather_service_that_fails... New counterexample in it
#
# Can these fail? On 2026-12-27, 77 bugs were put back one at a time in a scratch copy, at least one for every property.
# In the end each made its property fail on an assertion. At first 19 were missed, and the tests were made stricter; some
# are only sure to be caught because of an @example.
