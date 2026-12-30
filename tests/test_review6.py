"""Fourth look at the screen (review 6). Each test is a problem that was found there and fixed, or something found sound.

All accounts, sites and people are fake.
"""
import re
import threading

import pytest
from test_review3 import HOME, JOBS, NotSeen, listed, raw, run  # noqa: F401  (run is a fixture: the app with fakes)
from textual import events
from textual.widgets import Input, TextArea

from mini_terminal import browser, config, mail, weather
from mini_terminal.dm import Message, NotSent, Unconfirmed

SMALL = (40, 15)


def need(condition, what="not the problem looked for"):
    if not condition:
        raise NotSeen(what)


async def post(d, *keys):
    """Keys that reach the app in one go, as when it was busy while the user typed."""
    letters = {"space": " ", "enter": "\r", "tab": "\t"}
    for key in keys:
        d.app.post_message(events.Key(key, key if len(key) == 1 else letters.get(key)))
    await d.pilot.pause(0.3)


async def enter_twice(d, line):
    """One press that counts double, as from a worn key. The clock stands still, however busy the Mac is."""
    now = d.app.clock()
    d.app.clock = lambda: now
    d.box.value = line
    await d.pilot.press("enter", "enter")
    d.app.clock = lambda: now + 5
    await d.pilot.pause(0.1)


async def keep_draft(d, text="a long reply"):
    await d.type("reply")
    d.app.screen.query_one(TextArea).text = text
    await d.pilot.press("escape")
    await d.pilot.pause()


# ---- 1: a second Enter after going back ----
def test_a_double_enter_after_a_search_opens_no_chat(run):
    async def go(d):
        await d.list("discord")
        await d.type("open dm with sa")
        need(len(d.rows) == 1 and not d.world.opened)
        await enter_twice(d, "back")
        need(d.box.value == "")
        assert d.world.opened == []
    run(go)


def test_a_double_enter_after_back_does_not_reopen_the_chat(run):
    async def go(d):
        await d.chat()
        await enter_twice(d, "/back")
        await d.until(lambda: d.app.chat_ready or d.app.list_showing())
        await d.type("close")
        await d.pilot.pause(0.1)
        assert d.world.sent == [] and d.world.opened == ["Sam"]
    run(go)


def test_a_double_enter_does_not_reopen_the_email_just_stopped(run):
    async def go(d):
        await d.list()
        d.hold("read")
        await d.type("2")
        await d.until(lambda: d.world.read == ["2"])
        await enter_twice(d, "back")
        jobs = list(d.app.jobs)
        d.release("read")
        await d.until(lambda: not any(job.is_alive() for job in jobs))
        await d.pilot.pause(0.1)  # or the email would arrive while the app closes
        assert d.world.read == ["2"]
    run(go)


# ---- 2: every address of a reply ----
def test_every_address_of_a_reply_can_be_seen(run):
    people = [f"person{n}@department{n}.example.com" for n in range(12)]
    run.world.letters["2"] = raw("2", extra="Reply-To: " + ", ".join(f"Colleague Number {n} <{a}>" for n, a in enumerate(people)) + "\r\n")

    async def go(d):
        await d.email()
        await d.type("reply")
        await d.pilot.pause(0.2)
        seen = d.drawn
        need("12 addresses" in seen)
        for key in ("tab", "pagedown", "pagedown", "down", "shift+tab", "pagedown", "ctrl+end"):
            await d.pilot.press(key)
            seen += d.drawn
        assert [a for a in people if a not in seen.replace(" ", "")] == []
    run(go, (80, 24))


# ---- 3: keys typed ahead of the app ----
def test_lines_typed_before_the_box_for_a_reply_opens_are_not_joined(run):
    async def go(d):
        await d.email()
        await post(d, *"reply", "enter", *"yes", "enter", *"no", "ctrl+s")
        assert d.app.screen.query_one(TextArea).text == "yes\nno"
        assert not d.world.emails and "Check who it goes to" in d.drawn  # Ctrl+S came before the address could be seen
        await d.pilot.press("ctrl+s")
        await d.until(lambda: d.world.emails)
        assert d.world.emails[0][2] == "yes\nno"
    run(go)


def test_a_body_typed_before_the_box_for_an_email_opens_stays_out_of_the_subject(run):
    async def go(d):
        await d.list()
        await post(d, *"email", "space", *"bo", "enter", *"Hi", "tab", *"body")
        need(len(d.app.screen_stack) == 2)
        assert (d.app.screen.query_one(Input).value, d.app.screen.query_one(TextArea).text) == ("Hi", "body")
    run(go)


def test_ctrl_q_does_not_overtake_the_letters_before_it(run):
    async def go(d):
        await d.chat()
        await post(d, *"dinner?", "ctrl+q")
        assert not d.app._exit
    run(go)


# ---- 4: the question before quitting ----
def test_an_old_question_about_quitting_is_not_answered_later(run):
    async def go(d):
        await d.email()
        await keep_draft(d)
        await d.type("quit")
        need("do it again" in d.status)
        await d.type("open weather")
        await d.type("help")
        need("do it again" not in d.drawn)
        await d.pilot.pause(0.6)
        await d.type("quit")
        assert not d.app._exit
    run(go)


# ---- 5 and 6: accounts that fail ----
def test_an_inbox_that_could_not_be_read_is_not_called_empty(run, monkeypatch):
    monkeypatch.setattr(mail, "inbox", lambda accounts, show: ([], ["home: offline"]))

    async def go(d):
        await d.type("open gmail")
        await d.until(lambda: "offline" in d.status)
        assert d.text != "No important emails."
    run(go)


def late_account(monkeypatch, errors=()):
    """An inbox with Sam in one account, and a second account that comes when the event is set."""
    arrives, first = threading.Event(), [listed("1", "Sam Lee")]

    def inbox(accounts, show):
        show(first, [], ["jobs"])
        arrives.wait(8)
        return first + ([] if errors else [listed("7", "Samir Jobs", JOBS)]), list(errors)
    monkeypatch.setattr(mail, "inbox", inbox)
    return arrives


def test_an_account_that_fails_late_is_mentioned_after_another_command(run, monkeypatch):
    arrives = late_account(monkeypatch, ["jobs: login refused"])

    async def go(d):
        await d.list()
        need("Still waiting for jobs" in d.status)
        await d.type("help")
        arrives.set()
        await d.until(lambda: "refused" in d.app.inbox_note)
        await d.pilot.pause(0.1)
        assert "login refused" in d.drawn
    run(go)


# ---- 7: a city that is found late ----
def test_a_city_found_late_does_not_close_the_email_being_answered(run, monkeypatch):
    found = threading.Event()
    monkeypatch.setattr(weather, "find_city", lambda name: found.wait(8) and {"name": name, "lat": 1.0, "lon": 1.0})
    monkeypatch.setattr(weather, "forecast", lambda city: "sunny")

    async def go(d):
        await d.email()
        await d.type("city Paris")
        await d.type("reply")
        await d.pilot.press(*"hello")
        found.set()
        await d.until(lambda: d.app.cfg["city"])
        await d.pilot.press("escape")
        await d.pilot.pause(0.1)
        need("Type reply to pick the draft back up" in d.status)
        await d.type("reply")
        assert len(d.app.screen_stack) == 2
    run(go)


def test_a_city_is_kept_though_something_else_was_opened(run, monkeypatch):
    found = threading.Event()
    monkeypatch.setattr(weather, "find_city", lambda name: found.wait(8) and {"name": name, "lat": 1.0, "lon": 1.0})
    monkeypatch.setattr(weather, "forecast", lambda city: "sunny")

    async def go(d):
        await d.type("city Paris")
        await d.type("open weather")
        jobs = list(d.app.jobs)
        found.set()
        await d.until(lambda: not any(job.is_alive() for job in jobs))
        await d.pilot.pause(0.1)
        assert config.load()["city"] or "Paris" in d.drawn
    run(go)


# ---- 8: a new email's draft, with two accounts ----
def test_the_choice_of_account_shows_which_one_has_the_draft(run):
    config.save({"accounts": [HOME, JOBS]})

    async def go(d):
        await d.list()
        await d.type("email kim@example.com")
        need(len(d.rows) == 2)
        await d.type("2")
        d.app.screen.query_one(TextArea).text = "a long email"
        await d.pilot.press("escape")
        await d.pilot.pause()
        need("to pick the draft back up" in d.status)
        await d.type("email kim@example.com")
        assert len(d.app.screen_stack) == 2 or "draft" in d.rows[1].lower()
    run(go)


# ---- 9: people whose account is still to come ----
@pytest.mark.parametrize("name", ["bo", "sam"])
def test_a_search_for_a_person_mentions_an_account_still_to_come(run, monkeypatch, name):
    late_account(monkeypatch)

    async def go(d):
        await d.list()
        await d.type(f"email {name}")
        await d.pilot.pause(0.1)
        need("No one in this list" in d.status or "New email to sam@example.com" in d.drawn or d.app.contacts)
        assert "jobs" in d.drawn
    run(go)


# ---- 10: small windows ----
def test_the_address_shows_beside_the_warning_about_a_second_copy(run):
    async def go(d):
        await d.email()
        d.world.fail["post"] = mail.MaybeSent("The connection failed")
        await d.type("reply")
        await d.write("hello")
        await d.until(lambda: not d.app.replying)
        d.app.clear_notifications()
        await d.type("reply")
        await d.pilot.pause(0.2)
        need("may already have been sent" in d.drawn)
        assert "sam@example.com" in d.drawn
    run(go, SMALL)


def test_the_advice_after_an_unconfirmed_message_fits(run):
    async def go(d):
        await d.chat()
        d.world.fail["send"] = Unconfirmed(f"The message didn't show up as sent. {browser.LEFT}")  # Discord's own words
        await d.type("dinner?")
        await d.until(lambda: not d.app.sending)
        await d.pilot.pause(0.1)
        need("may or may not" in d.drawn)
        assert "Check Discord itself before sending it again" in d.drawn
    run(go, SMALL)


# ---- 11: hints and help ----
def test_help_on_a_chat_that_failed_does_not_say_that_text_is_sent(run):
    async def go(d):
        await d.list("discord")
        d.world.fail["open_chat"] = RuntimeError("The page was slow.")
        await d.type("2")
        await d.until(lambda: d.app.problem)
        await d.type("/help")
        need("Commands here" in d.status)
        assert "is sent when you press Enter" not in d.status
    run(go)


@pytest.mark.parametrize("line", ["refresh", "3"])
def test_a_command_from_the_help_is_known_on_the_start_page(run, line):
    async def go(d):
        need(re.search(rf"\b{line}\b", d.text))
        await d.type(line)
        assert "I don't know" not in d.status
    run(go)


# ---- 12: a number meant for the list before ----
def test_a_number_typed_for_the_old_list_does_not_open_a_new_email(run):
    run.world.mails = [listed("1", "Sam Aaa"), listed("2", "Sue Bbb"), listed("3", "Bo")]

    async def go(d):
        await d.list()
        d.hold("inbox")
        await d.type("refresh")
        await d.type("email s")
        await d.type("back")
        need(len(d.rows) == 3 and d.app.list_showing())
        d.box.value = "1"
        d.world.mails = [listed("9", "New Person"), *d.world.mails]
        d.release("inbox")
        await d.until(lambda: len(d.rows) == 4)
        await d.pilot.press("enter")
        await d.pilot.pause(0.2)
        assert d.world.read != ["9"]
    run(go)


# ---- sound: checked because the newest code could have broken it ----
def test_a_chat_stays_at_its_end_when_the_window_changes_unless_scrolled_up(run):
    async def go(d):
        await d.chat()
        page, messages = d.app.query_one("#page"), [Message("Sam", f"{n} " + "word " * 30) for n in range(40)]
        d.app.got_poll(messages, None)
        await d.pilot.pause(0.1)
        await d.pilot.resize_terminal(50, 18)
        await d.type("/help")  # a taller status line
        await d.pilot.pause(0.2)
        assert page.scroll_y == page.max_scroll_y > 0
        await d.pilot.press("pageup")
        before = page.scroll_y
        d.app.got_poll([*messages, Message("Sam", "new")], None)
        await d.pilot.pause(0.2)
        assert page.scroll_y == before < page.max_scroll_y
    run(go)


def test_a_new_email_starts_at_its_top_after_one_read_to_the_end(run):
    body = "".join(f"line {n}\r\n\r\n" for n in range(80)).encode()
    for n in "12":
        run.world.letters[n] = mail._parse(b"From: Ann <ann@example.com>\r\nSubject: x\r\n\r\n" + body)

    async def go(d):
        await d.email("1")
        page = d.app.query_one("#page")
        for _ in range(12):
            await d.pilot.press("pagedown")
        need(page.scroll_y == page.max_scroll_y > 0)
        await d.type("back")
        await d.type("2")
        await d.until(lambda: d.app.reading)
        await d.pilot.resize_terminal(90, 28)
        await d.pilot.pause(0.2)
        assert page.scroll_y == 0
    run(go)


def test_a_message_refused_while_quitting_was_asked_about_is_asked_about_again(run):
    async def go(d):
        await d.chat()
        d.hold("send")
        d.world.fail["send"] = NotSent("The box was busy.")
        await d.type("dinner?")
        await d.type("/quit")
        assert "Still sending to Sam" in d.status
        d.release("send")
        await d.until(lambda: not d.app.sending)
        await d.pilot.pause()
        await d.type("/quit")
        assert not d.app._exit and "1 kept chat message" in d.status
    run(go)
