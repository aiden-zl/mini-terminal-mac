"""Hints for newcomers, and the finer points of the fixes for review 5. All accounts, sites and people are fake."""
import re

import pytest
from test_review3 import SAM, listed, raw, run  # noqa: F401  (run is a fixture: the app with fake Gmail and a fake DM site)
from textual import events
from textual.widgets import Input, Static, TextArea

from mini_terminal import chat, config, today
from mini_terminal.app import NewEmail
from mini_terminal.dm import Message, NotSent, Unconfirmed

SMALL = (40, 15)


async def fail_to_send(d, error, text="dinner?"):
    d.world.fail["send"] = error
    await d.type(text)
    await d.until(lambda: not d.app.sending)
    await d.pilot.pause()
    d.world.fail.clear()


async def draft_reply(d, text="a long reply"):
    await d.type("reply")
    d.app.screen.query_one(TextArea).text = text
    await d.pilot.press("escape")
    await d.pilot.pause()


# ---- help in a chat ----
@pytest.mark.parametrize("word", ["help", "HELP", " Help "])
def test_help_in_a_chat_is_sent_only_by_a_later_second_enter(run, word):
    async def go(d):
        await d.chat()
        await d.type(word)
        assert d.status.startswith("Not sent. Commands here: /back, /refresh, /close or /quit.")
        assert "press Enter again" in d.status and "Not sent help" not in d.drawn
        await d.pilot.press("enter", "enter")  # too soon to have read it
        assert not d.world.sent
        await d.pilot.pause(0.6)
        await d.pilot.press("enter")
        await d.until(lambda: d.world.sent)
        assert d.world.sent == [("Sam", word.strip())] and d.box.value == ""
    run(go)


def test_help_is_asked_about_again_once_the_question_is_gone(run):
    async def go(d):
        await d.chat()
        await d.type("help")
        await d.type("/nope")
        await d.pilot.pause(0.6)
        await d.type("help")
        await d.pilot.pause(0.1)
        assert not d.world.sent and "press Enter again" in d.status
    run(go)


def test_the_next_words_after_help_replace_it_and_other_words_are_not_asked_about(run):
    async def go(d):
        await d.chat()
        await d.type("help")
        await d.pilot.press(*"help me", "enter")
        await d.until(lambda: d.world.sent)
        assert d.world.sent == [("Sam", "help me")]
    run(go)


def test_help_that_may_have_been_sent_gets_the_warning_about_that(run):
    async def go(d):
        await d.chat()
        await d.type("help")
        await d.pilot.pause(0.6)
        await fail_to_send(d, Unconfirmed("It didn't show up."), "help")
        assert len(d.world.sent) == 1
        await d.pilot.pause(0.6)
        await d.pilot.press("enter")
        await d.pilot.pause(0.1)
        assert len(d.world.sent) == 1 and "may already have been sent" in d.status
    run(go)


def test_help_is_not_kept_as_a_message_after_leaving(run):
    async def go(d):
        await d.chat()
        await d.type("help")
        await d.pilot.press("escape")
        await d.type("quit")
        assert d.app._exit
    run(go)


def test_slash_help_shows_the_commands_and_stays(run):
    async def go(d):
        await d.chat()
        await d.type("/help")
        assert "/back, /refresh, /close or /quit" in d.status and d.app.chat_ready and d.box.value == ""
        assert "/clear" not in d.status and not d.world.sent
    run(go)


@pytest.mark.parametrize("line", ["help", "/help"])
def test_the_help_in_a_chat_fits_a_small_window(run, line):
    async def go(d):
        await d.chat()
        await fail_to_send(d, NotSent("The box was busy."))
        await d.type(line)
        assert ("press Enter again." if line == "help" else "when you press Enter.") in d.drawn
    run(go, SMALL)


@pytest.mark.parametrize("word", ["back", "refresh", "close", "quit", "help", "QUIT"])
def test_a_command_word_on_a_chat_that_failed_is_explained_not_listed_as_a_message(run, word):
    async def go(d):
        await d.list("discord")
        d.world.fail["open_chat"] = RuntimeError("The page was slow.")
        await d.type("2")
        await d.until(lambda: d.app.problem)
        await d.type(word)
        assert d.status.startswith("Not sent") and d.status.endswith(f"type /{word.lower()}")
        assert "! Not sent" not in d.text and d.app.chat and not d.app._exit and d.world.opened == ["Sam"]
        await d.type("see you")
        assert "! Not sent\n    see you" in d.text
    run(go)


# ---- the notes under a chat ----
def test_clear_removes_only_what_was_certainly_not_sent(run):
    async def go(d):
        await d.chat()
        await d.type("/clear")
        assert "No text here" in d.status
        await fail_to_send(d, NotSent("The box was busy."), "wrong words")
        await fail_to_send(d, Unconfirmed("It didn't show up."), "dinner?")
        await d.type("/help")
        assert "/clear" in d.status
        await d.type("/clear")
        assert "wrong words" not in d.text and "! Not confirmed as sent\n    dinner?" in d.text
        await d.type("dinner?")
        await d.pilot.pause(0.1)
        assert "Not sent again" in d.status and len(d.world.sent) == 2
    run(go)


def test_a_message_that_arrived_after_all_is_not_sent_twice_by_the_next_enter(run):
    async def go(d):
        await d.chat()
        await fail_to_send(d, Unconfirmed("It didn't show up."))
        assert d.box.value == "dinner?"
        await d.pilot.press("enter")
        assert "press Enter again" in d.status
        d.app.got_poll([Message("Sam", "hello"), Message("me", "dinner?", mine=True)], None)
        assert d.box.value == "" and "in the chat now" in d.status
        await d.pilot.pause(0.6)
        await d.pilot.press("enter")
        await d.pilot.pause(0.1)
        assert len(d.world.sent) == 1
    run(go)


HELLO, MINE = Message("Sam", "hello"), Message("me", "dinner?", mine=True)


@pytest.mark.parametrize("page", [
    [MINE, HELLO],  # an older one, scrolled into view
    [MINE, Message("Sam", "older")],  # the last known message is out of view
    [HELLO, Message("Sam", "dinner?")],  # someone else's words
    [HELLO, Message("me", "dinner? ok", mine=True)],
])
def test_other_messages_do_not_count_as_its_arrival(run, page):
    async def go(d):
        await d.chat()
        await fail_to_send(d, Unconfirmed("It didn't show up."))
        d.app.got_poll(page, None)
        assert "! Not confirmed as sent" in d.text and d.box.value == "dinner?"
    run(go)


def test_words_being_typed_are_not_wiped_when_the_message_arrives(run):
    async def go(d):
        await d.chat()
        await fail_to_send(d, Unconfirmed("It didn't show up."))
        d.box.value = "are you there"
        d.app.got_poll([HELLO, MINE], None)
        assert d.box.value == "are you there" and "Not confirmed" not in d.text
    run(go)


def test_added_messages():
    a, b, c = (Message("Sam", x) for x in "abc")
    for before, now, new in (([a], [a, b, c], [b, c]), ([a, b], [b, c], [c]), ([a], [b, c], []), ([], [a], []), ([a], [], []),
                             ([a, b], [c, a, b], []), ([a], [a], []), ([a], [a, a], [])):
        assert chat.added(before, now) == new


# ---- quitting ----
def test_quitting_names_what_is_lost_and_a_later_second_quit_leaves(run):
    async def go(d):
        await d.email()
        await draft_reply(d)
        await d.chat()
        await fail_to_send(d, NotSent("The box was busy."))
        await d.type("/quit")
        assert d.status == "Quitting would lose 1 email draft and 1 kept chat message. To quit anyway, do it again."
        await d.type("/quit")  # too soon to have read it
        assert not d.app._exit
        await d.pilot.pause(0.6)
        await d.type("/quit")
        assert d.app._exit
    run(go)


def test_new_text_after_the_question_is_asked_about_too(run):
    async def go(d):
        await d.email()
        await draft_reply(d)
        await d.type("quit")
        await draft_reply(d, "something better")
        await d.pilot.pause(0.6)
        await d.type("quit")
        assert not d.app._exit and "1 email draft." in d.status
    run(go)


def test_text_in_the_box_of_a_chat_counts(run):
    async def go(d):
        await d.chat()
        d.box.value = "half typed"
        await d.pilot.press("ctrl+q")
        assert not d.app._exit and "1 kept chat message" in d.status and d.box.value == "half typed"
        await d.pilot.pause(0.6)
        await d.pilot.press("ctrl+q")
        assert d.app._exit
    run(go)


@pytest.mark.parametrize("what", ["nothing", "emptied draft", "sent message", "sent email"])
def test_quitting_with_nothing_to_lose_does_not_ask(run, what):
    async def go(d):
        if what == "emptied draft":
            await d.email()
            await draft_reply(d)
            await draft_reply(d, " ")
        elif what == "sent message":
            await d.chat()
            await d.type("hi")
            await d.until(lambda: d.world.sent and not d.app.sending)
        elif what == "sent email":
            await d.email()
            await draft_reply(d)
            await d.type("reply")
            await d.pilot.press("ctrl+s")
            await d.until(lambda: d.world.emails and not d.app.replying)
        await d.type("/quit" if d.app.chat else "quit")
        assert d.app._exit
    run(go)


def test_quitting_while_an_email_is_sent_says_the_window_will_report_it(run):
    async def go(d):
        await d.email()
        d.hold("post")
        await d.type("reply")
        await d.write("hello")
        await d.type("quit")
        assert "Quit again" in d.status and "say how it went" in d.status and "would" not in d.status
        await d.type("quit")
        assert d.app._exit
        d.release("post")
    run(go)


# ---- email ----
def test_a_kept_reply_can_still_be_sent_after_its_email_left_the_inbox(run):
    run.world.letters["2"] = raw("2", extra="Reply-To: team@example.com\r\n")

    async def go(d):
        await d.email()
        await draft_reply(d)
        await d.type("refresh")
        await d.until(d.app.list_showing)
        d.world.fail["read"] = RuntimeError("That email is no longer in the inbox.")
        await d.type(str(next(i for i, row in enumerate(d.rows, 1) if "Draft: " in row)))
        await d.until(lambda: d.app.reading)
        assert "Body 2" in d.text and "no longer in the inbox. This copy was kept" in d.status
        await d.type("back")
        assert d.app.list_showing()
        await d.pilot.pause(0.6)  # an Enter at once would be a second press of the last one
        await d.pilot.press("enter")
        await d.until(lambda: d.app.reading)
        await d.type("reply")
        await d.pilot.press("ctrl+s")
        await d.until(lambda: d.world.emails)
        assert d.world.emails == [("me@example.com", "team@example.com", "a long reply")]
    run(go)


def test_an_email_stopped_while_opening_never_appears_and_back_works_as_before_after_one_opened(run):
    async def go(d):
        await d.list()
        d.hold("read")
        await d.type("2")
        await d.type("back")
        assert "may have marked it as read" in d.status and d.app.query_one("#list").highlighted == 1
        d.release("read")
        await d.pilot.pause(0.2)
        assert d.app.list_showing() and not d.app.reading
        await d.type("1")
        await d.until(lambda: d.app.reading)
        await d.type("back")
        assert d.app.list_showing() and "marked" not in d.status
        await d.type("back")
        assert d.app.opened is None
    run(go)


def test_an_early_paste_and_letters_keep_their_order_in_a_new_email(run):
    async def go(d):
        await d.list()
        for event in (*(events.Key(k, k if len(k) == 1 else None) for k in (*"email bo", "enter", "x")), events.Paste("Party"),
                      events.Key("backspace", None), events.Key("!", "!")):
            d.app.post_message(event)
        await d.pilot.pause(0.3)
        assert isinstance(d.app.screen, NewEmail)
        assert (d.app.screen.query_one(Input).value, d.box.value) == ("xPart!", "")
    run(go)


def test_the_list_keeps_its_place_and_message_when_a_draft_mark_goes(run):
    run.world.mails = [listed(str(n), f"Person {n}") for n in range(1, 60)]

    async def go(d):
        await d.email("3")
        d.hold("post")
        await d.type("reply")
        await d.write("hello")
        await d.type("back")
        await d.type("nonsense")
        box = d.app.query_one("#list")
        box.highlighted = 50
        await d.pilot.pause()
        before = box.scroll_y, d.status
        assert "Draft: " in d.rows[2] and before[0] > 0
        d.release("post")
        await d.until(lambda: not d.app.replying)
        await d.pilot.pause()
        assert "Draft: " not in d.rows[2] and box.highlighted == 50 and (box.scroll_y, d.status) == before
    run(go)


def test_an_empty_reply_says_why_it_was_not_sent(run):
    async def go(d):
        await d.email()
        await d.type("reply")
        await d.pilot.press("ctrl+s")
        await d.pilot.pause(0.1)
        assert "Not sent: the email is empty." in d.drawn and not d.world.emails
    run(go, SMALL)


def test_nothing_shows_around_the_box_for_an_email(run):
    async def go(d):
        await d.email()
        assert "Body 2" in d.drawn
        await d.type("reply")
        await d.pilot.pause(0.1)
        assert "Ctrl+S sends" in d.drawn and "Body 2" not in d.drawn and "Subject" not in d.drawn
    run(go)


def test_a_small_window_shows_senders_and_subjects(run):
    async def go(d):
        await d.list()
        assert "Ann Ray" in d.drawn and "Subject 1" in d.drawn
        await d.pilot.press("down")
        for size, account in (((100, 30), True), (SMALL, False)):
            await d.pilot.resize_terminal(*size)
            await d.pilot.pause(0.1)
            assert ("home" in d.rows[0]) == account and "Subject 1" in d.drawn and d.app.query_one("#list").highlighted == 1
    run(go, SMALL)


# ---- finding the way ----
def test_help_closes_nothing_and_fits_the_place(run):
    async def go(d):
        await d.type("help")
        assert "today  " in d.text and d.title == "mini terminal"
        await d.list()
        await d.type("help")
        assert "Type a number" in d.status and "email sam" in d.status and d.app.list_showing()
        await d.type("email sam@example.com")
        await d.pilot.press("escape")
        await d.type("2")
        await d.until(lambda: d.app.reading)
        await d.type("help")
        assert "reply answers this email" in d.status and "closes gmail" in d.status and "Body 2" in d.text
        assert "closes gmail." in d.drawn  # all of it fits
        await d.list("discord")
        await d.type("help")
        assert "dm sam" in d.status and d.app.list_showing()
        assert "closes discord." in d.drawn
    run(go, SMALL)


@pytest.mark.parametrize("line, hint", [("gmail", "type: open gmail"), ("Discord", "type: open discord"), ("free", "type: open free")])
def test_the_name_of_an_app_alone_opens_nothing_but_says_how(run, line, hint):
    async def go(d):
        await d.type(line)
        assert d.status.endswith(hint) and d.app.opened is None
    run(go)


def test_open_and_a_name_says_how_to_reach_the_person(run):
    async def go(d):
        await d.type("open sam")
        assert "Try: today" in d.status
        await d.list()
        await d.type("open sam")
        assert "email sam" in d.status
        await d.list("discord")
        await d.type("open sam")
        assert "dm sam" in d.status and not d.world.opened
    run(go)


def test_the_input_line_says_what_fits_the_place(run):
    async def go(d):
        def says(*words):
            assert all(w in d.box.placeholder for w in words) and d.box.placeholder[1:] in d.drawn, d.box.placeholder  # the cursor covers the first letter
        says("open gmail", "help")
        await d.list()
        says("a number", "email", "refresh")
        await d.type("2")
        await d.until(lambda: d.app.reading)
        await d.type("nonsense")
        says("reply", "back")
        await d.list("discord")
        says("a number", "refresh")
        await d.type("open dm with sa")
        says("a number", "back")
        await d.type("1")
        await d.until(lambda: d.app.chat_ready)
        says("message", "/help", "/back")
        await d.type("/back")
        says("a number", "refresh")
        await d.type("close")
        says("open gmail", "help")
    run(go, SMALL)


def test_choosing_a_person_has_its_own_hint(run):
    run.world.mails = [listed("1", "Sam Aaa"), listed("2", "Samuel Bbb")]

    async def go(d):
        await d.list()
        await d.type("email sam")
        assert "back" in d.box.placeholder and "a number" in d.box.placeholder
        await d.type("help")
        assert "person to write to" in d.status and d.app.contacts
    run(go)


def test_the_star_beside_unread_chats_is_explained_while_there_is_one(run):
    async def go(d):
        await d.list("discord")
        assert "* means unread" in d.status
        d.world.list = [SAM]
        await d.type("refresh")
        await d.until(lambda: len(d.rows) == 1)
        assert "unread" not in d.status
    run(go)


def test_a_sign_in_can_be_done_from_the_setup_app(run):
    from mini_terminal.dm import NotSignedIn

    async def go(d):
        d.world.fail["chats"] = NotSignedIn("Security check.")
        await d.type("open discord")
        await d.until(lambda: "mt login discord" in " ".join(d.text.split()))
        assert "Mini Terminal Setup" in d.text
    run(go)


# ---- the page for today ----
@pytest.mark.parametrize("line", ["1", "2", "open 1", "9" * 4301])
def test_a_number_on_the_page_for_today_opens_nothing_and_says_what_to_do(run, monkeypatch, line):
    config.save({"accounts": [{"label": "home", "email": "me@example.com"}]})
    monkeypatch.setattr(today, "load", lambda part, cfg: "3 important or starred emails\nSam Lee: Subject 2")

    async def go(d):
        await d.list()  # so there are emails left over that a number could mean
        await d.type("today")
        await d.until(lambda: "Loading" not in d.text)
        await d.type(line)
        await d.pilot.press("enter")
        await d.pilot.pause(0.1)
        assert not d.world.read and d.app.opened == "today" and not d.app.reading
        assert "open gmail" in d.status and "open calendar" in d.drawn
        await d.type("help")
        assert "open gmail" in d.status and d.app.opened == "today"
    run(go, SMALL)


def test_every_command_in_the_help_is_known(run):
    from mini_terminal.app import HELP

    async def go(d):
        assert re.search(r"^today  ", HELP, re.M)
        for words in re.findall(r"open (\w+)", HELP):
            if words in ("again", "item", "or"):
                continue
            await d.type(f"open {words}")
            assert "There's no app" not in d.status, words
    run(go)
