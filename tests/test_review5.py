"""Third look at the screen (review 5). Each test is a problem that was found there and fixed.

All accounts, sites and people are fake.
"""
import os
import time

import pytest
from test_review3 import run  # noqa: F401  (a fixture: the app with a fake Gmail and a fake DM site)
from test_terminal import mt  # noqa: F401  (a fixture: the real mt in a pseudo-terminal)
from textual import events
from textual.widgets import TextArea

from mini_terminal import weather
from mini_terminal.dm import Message, NotSent, Unconfirmed


async def keep_draft(d, text="a long reply"):
    """Start a reply to the open email, then press Esc."""
    await d.type("reply")
    d.app.screen.query_one(TextArea).text = text
    await d.pilot.press("escape")
    await d.pilot.pause()


async def leave_unconfirmed(d):
    await d.chat()
    d.world.fail["send"] = Unconfirmed("It didn't show up as sent.")
    await d.type("dinner?")
    await d.until(lambda: "Not confirmed" in d.status)
    d.world.fail.clear()


def quit_while_an_email_is_sent(t):
    t.line("open gmail")
    t.see("gmail (25)")
    t.line("1")
    t.see("reply, back or close")
    t.line("reply")
    t.see("Ctrl+S sends")
    t.key("hello", "ctrl+s")
    t.see("Sending...")
    t.line("quit")
    t.see("Quit again")
    t.line("quit")
    t.see("Finishing your email")


# ---- the user is told the wrong thing, or nothing, about what was sent ----
@pytest.mark.parametrize("problem, says", [("", "Email to sam@example.com: Sent."), ("offline", "NOT sent: offline")])
def test_ctrl_c_while_an_email_finishes_does_not_hide_how_it_went(mt, tmp_path, problem, says):
    (tmp_path / "slow post").write_text(problem)
    t = mt()
    quit_while_an_email_is_sent(t)
    t.key("ctrl+c")
    t.wait()
    assert len(t.actions("sent mail")) == (0 if problem else 1)
    assert says in t.text and "Cancelled" not in t.text


@pytest.mark.parametrize("replaced_by", ["a mistyped command", "a failed check for messages"])
def test_an_unconfirmed_message_is_not_sent_again_once_the_question_is_gone(run, replaced_by):
    async def go(d):
        await leave_unconfirmed(d)
        await d.pilot.press("enter")
        assert "press Enter again" in d.status, "not the problem looked for"
        if replaced_by == "a mistyped command":
            await d.type("/bakc")
        else:
            d.app.got_poll([], RuntimeError("the page changed"))
        await d.pilot.pause(0.6)
        assert "press Enter again" not in d.status
        await d.type("dinner?")
        await d.pilot.pause(0.1)
        assert d.world.sent == [("Sam", "dinner?")]
    run(go)


@pytest.mark.parametrize("error", [Unconfirmed("It didn't show up."), NotSent("The box was busy.")])
def test_a_chat_message_that_failed_after_leaving_stays_on_screen(run, error):
    async def go(d):
        await d.chat()
        d.hold("send")
        d.world.fail["send"] = error
        await d.type("dinner?")
        await d.type("/back")
        d.release("send")
        await d.until(lambda: d.app._notifications)
        await d.type("3")  # the status line is used for something else
        await d.until(lambda: d.app.chat_ready)
        assert "dinner" not in d.text + d.status
        assert all(n.timeout > 60 for n in d.app._notifications)
    run(go)


# ---- text lost ----
@pytest.mark.parametrize("what", ["kept reply", "failed new email", "failed chat message"])
def test_quitting_mentions_text_that_would_be_lost(run, what):
    async def go(d):
        if what == "kept reply":
            await d.email()
            await keep_draft(d)
            assert "Type reply to pick the draft back up" in d.status
        elif what == "failed new email":
            d.world.fail["post"] = OSError("offline")
            await d.list()
            await d.type("email sam@example.com")
            await d.pilot.pause(0.1)
            await d.write("a long email")
            await d.until(lambda: "Your draft is kept" in d.status)
        else:
            d.world.fail["send"] = NotSent("The box was busy.")
            await d.chat()
            await d.type("a long message")
            await d.until(lambda: "Not sent to" in d.status)
        await d.type("/quit" if d.app.chat else "quit")
        assert not d.app._exit
    run(go)


def test_a_kept_reply_can_be_read_after_its_email_leaves_the_inbox(run):
    async def go(d):
        await d.email()
        await keep_draft(d)
        await d.type("refresh")
        await d.until(d.app.list_showing)
        d.world.fail["read"] = RuntimeError("That email is no longer in the inbox.")
        await d.type(str(next(i for i, row in enumerate(d.rows, 1) if "Draft: " in row)))
        await d.until(lambda: d.app.opening is None)
        await d.type("reply")
        await d.pilot.pause(0.1)
        assert "a long reply" in d.drawn
    run(go)


def test_a_long_message_starting_with_a_slash_can_be_found_later(run):
    async def go(d):
        await d.chat()
        await d.type("/s I would love to come on Friday")
        assert "Not sent" in d.status
        await d.pilot.press(*"ok")
        assert "love to come" in d.box.value + d.text
    run(go)


@pytest.mark.parametrize("early, wanted", [
    ([events.Paste("5 Main St")], "5 Main St"),
    ([events.Key(k, k if len(k) == 1 else None) for k in (*"no", "backspace", "backspace", *"yes")], "yes")])
def test_everything_done_right_after_reply_lands_in_the_email(run, early, wanted):
    async def go(d):
        await d.email()
        for key in (*"reply", "enter"):
            d.app.post_message(events.Key(key, key if len(key) == 1 else None))
        for event in early:
            d.app.post_message(event)
        await d.pilot.pause(0.3)
        assert len(d.app.screen_stack) == 2, "not the problem looked for"
        assert (d.app.screen.query_one(TextArea).text, d.box.value) == (wanted, "")
    run(go)


# ---- private words sent somewhere else ----
def test_a_message_typed_in_the_list_of_chats_does_not_leave_this_mac(run, monkeypatch):
    asked = []
    monkeypatch.setattr(weather, "find_city", lambda name: asked.append(name) or {"name": name})
    monkeypatch.setattr(weather, "forecast", lambda city: "sunny")

    async def go(d):
        await d.list("discord")
        await d.type("open dm with sa")  # lists Sam, but doesn't open the chat
        await d.type("city hall at six, and don't tell Ann")
        await d.pilot.pause(0.2)
        assert not asked and d.app.opened == "discord"
    run(go)


# ---- keys that do something other than what the screen says ----
@pytest.mark.parametrize("how", ["escape", "back"])
def test_going_back_while_an_email_opens_keeps_the_list(run, how):
    async def go(d):
        await d.list()
        d.hold("read")
        await d.type("2")
        assert d.status == "Opening..." and d.app.list_showing()
        await (d.pilot.press("escape") if how == "escape" else d.type("back"))
        await d.pilot.pause()
        assert d.app.list_showing() and d.app.opened == "gmail"
    run(go)


def test_the_subject_question_fits_a_small_window(run):
    async def go(d):
        await d.list()
        await d.type("email bo@example.com")
        await d.pilot.pause(0.2)
        d.app.screen.query_one(TextArea).text = "hi"
        await d.pilot.press("ctrl+s")
        await d.pilot.pause(0.1)
        assert "No subject" in d.drawn
        assert "send without it" in d.drawn
    run(go, (40, 15))


def test_a_message_that_arrives_late_is_not_called_unconfirmed(run):
    async def go(d):
        await leave_unconfirmed(d)
        d.app.got_poll([Message("Sam", "hello"), Message("me", "dinner?", mine=True)], None)
        await d.pilot.pause(0.1)
        assert "You\n    dinner?" in d.text.replace("\r", "")
        assert "Not confirmed" not in d.text
    run(go)


def test_a_row_stops_saying_draft_once_the_reply_is_sent(run):
    async def go(d):
        await d.email()
        await keep_draft(d)
        d.hold("post")
        await d.type("reply")
        await d.write("the whole reply")
        await d.type("back")
        assert any("Draft: " in row for row in d.rows), "not the problem looked for"
        d.release("post")
        await d.until(lambda: not d.app.replying)
        await d.pilot.pause()
        assert not any("Draft: " in row for row in d.rows)
    run(go)


# ---- advice that can't be followed ----
@pytest.mark.parametrize("app", ["gmail", "calendar"])
def test_what_to_do_without_an_account_names_the_setup_app(run, app):
    async def go(d):
        d.app.cfg["accounts"] = []
        await d.type(f"open {app}")
        assert "Mini Terminal Setup" in d.text
    run(go)


def test_a_failed_new_email_says_how_to_open_its_draft(run):
    async def go(d):
        d.world.fail["post"] = OSError("offline")
        await d.list()
        await d.type("email sam@example.com")
        await d.pilot.pause(0.1)
        await d.write("hi")
        await d.until(lambda: "Your draft is kept" in d.status)
        assert "Type email sam@example.com" in d.status or any("Draft" in row for row in d.rows)
    run(go)


# ---- sound: checked because the newest code could have broken it ----
def test_closing_the_window_while_an_email_is_sent_lets_it_finish(mt, tmp_path):
    (tmp_path / "slow post").write_text("")
    t = mt()
    t.line("open gmail")
    t.see("gmail (25)")
    t.line("1")
    t.see("reply, back or close")
    t.line("reply")
    t.see("Ctrl+S sends")
    t.key("hello", "ctrl+s")
    t.see("Sending...")
    os.close(t.master)
    t.master = os.open(os.devnull, os.O_RDWR)
    end = time.monotonic() + 8
    while not t.actions("sent mail") and time.monotonic() < end:
        time.sleep(.1)
    assert [a[2] for a in t.actions("sent mail")] == ["hello\n"]
