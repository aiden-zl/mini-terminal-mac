"""The weak spots of the fixes for review 4 in the Discord and Instagram code.

Only made-up pages on this computer are used, in a throwaway Chrome profile, as in test_review4.py.
"""
import time
from types import SimpleNamespace

import pytest
from test_review4 import SAM, Handler, chrome, discord, insta, needs_chrome, outcome, server, sure  # noqa: F401

from mini_terminal import browser, discord_dm
from mini_terminal.discord_dm import Discord
from mini_terminal.dm import Chat, NotSent, NotSignedIn, StoppedBeforeSend, Unconfirmed
from mini_terminal.instagram import Instagram

pytestmark = needs_chrome
BOTH = pytest.mark.parametrize("site", ["discord", "instagram"])


@pytest.fixture
def opened(request, server, discord, insta):  # noqa: F811
    """Makes a backend with Sam's chat open, on one version of its page. Gives it and the chat."""
    def go(site, mode=""):
        if site == "discord":
            server.mode, backend = mode, discord
        else:
            backend = insta(mode)
        sam = backend.chats()[0]
        backend.open_chat(sam)
        return backend, sam
    return go


# ---- Enter reaches only the box that was checked ----
# What the page does at the last moment: after the app's last look, or when the key itself is on its way.
SWITCH = {  # another chat, whose box holds a draft
    "discord": "history.pushState({}, '', '/channels/@me/103'); %s",
    "instagram": "history.pushState({}, '', '/direct/t/103/'); %s"}
NEW_BOX = """{ const old = document.querySelector('[role=textbox]'), box = old.cloneNode(true);
    box.textContent = 'my draft'; old.replaceWith(box); box.focus();
    box.addEventListener('keydown', e => { if (e.key === 'Enter') fetch('/attempt', {method: 'POST', body: box.textContent}); }); }"""
SAME_BOX = "document.querySelector('[role=textbox]').textContent = 'my draft';"
CHANGES = {
    "another chat with a new box": (SWITCH, NEW_BOX),
    "another chat in the same box": (SWITCH, SAME_BOX),
    "another chat in the same box, still holding the text": (SWITCH, ""),
    "the same chat, whose box was drawn anew": ({"discord": "%s", "instagram": "%s"}, NEW_BOX),
    "the same chat, with other words in the box": ({"discord": "%s", "instagram": "%s"}, SAME_BOX)}


def when(moment, backend, monkeypatch, js):
    """Run js in the page just before the guard is set, just after it, or while the Enter key is on its way."""
    real_guard, real_enter, ran = backend._guard, backend._enter, []

    def run():
        ran.append(1)
        backend._page.evaluate("() => {" + js + "}")

    def guard(*args):
        if moment == "before the last check":
            run()
        return real_guard(*args)

    def enter(box, watching):
        if moment == "after the last check":
            run()
        elif moment == "as the key arrives":  # focusing the box is the last thing before the key itself
            ran.append(1)
            backend._page.evaluate("""() => { document.activeElement.blur();
                document.querySelector('[role=textbox]').addEventListener('focus', () => {""" + js + "}, {once: true}); }")
        return real_enter(box, watching)
    monkeypatch.setattr(backend, "_guard", guard)
    monkeypatch.setattr(backend, "_enter", enter)
    return ran


@BOTH
@pytest.mark.parametrize("moment", ["before the last check", "after the last check", "as the key arrives"])
@pytest.mark.parametrize("change", CHANGES)
def test_enter_never_reaches_a_box_that_changed(opened, server, monkeypatch, site, change, moment):  # noqa: F811
    backend, sam = opened(site)
    where, box = CHANGES[change]
    ran = when(moment, backend, monkeypatch, where[site] % box)
    backend.timeout = backend.confirm_timeout = 0.5
    error = outcome(backend.send, sam, "for Sam")
    sure(ran)
    backend._page.wait_for_timeout(100)
    assert server.attempts == []
    assert isinstance(error, NotSent if moment == "before the last check" else Unconfirmed)
    # Discord's box is emptied only of the app's own text. Instagram's, before Enter, of whatever is in it.
    tidied = site == "instagram" and moment == "before the last check" and change == "the same chat, with other words in the box"
    if box and not (site == "instagram" and change.startswith("the same chat") and moment == "before the last check"):
        assert backend._page.locator("[role=textbox]").inner_text() == "my draft"
    assert (browser.LEFT in str(error)) != tidied
    assert len(str(error)) <= 200  # the screen cuts longer ones


@BOTH
def test_text_that_was_tidied_away_is_not_mentioned(opened, server, site):  # noqa: F811
    backend, sam = opened(site, "swallow")
    backend.timeout = backend.confirm_timeout = 0.5
    error = outcome(backend.send, sam, "for Sam")
    assert isinstance(error, Unconfirmed) and browser.LEFT not in str(error)
    assert backend._page.locator("[role=textbox]").inner_text().strip() == ""


@BOTH
def test_text_that_could_not_be_tidied_away_is_mentioned(opened, server, monkeypatch, site):  # noqa: F811
    """Enter does nothing, and then the site shows another chat, so this one's box is out of reach."""
    backend, sam = opened(site, "swallow")
    backend.timeout = backend.confirm_timeout = 0.5
    real = backend._clear

    def clear(*args):
        backend._page.evaluate("() => {" + SWITCH[site] % "" + "}")
        return real(*args)
    monkeypatch.setattr(backend, "_clear", clear)
    error = outcome(backend.send, sam, "for Sam")
    assert isinstance(error, Unconfirmed) and browser.LEFT in str(error)
    assert backend._page.locator("[role=textbox]").inner_text() == "for Sam"


@BOTH
def test_enter_does_not_reach_a_page_loaded_meanwhile(opened, server, monkeypatch, site):  # noqa: F811
    """A new page knows nothing of the guard, so only the box itself can stop this one."""
    backend, sam = opened(site)
    real, ran = backend._enter, []

    def enter(box, guard):
        ran.append(1)
        backend._page.goto(server.url + ("/channels/@me/101" if site == "discord" else "/direct/inbox/?mode=lands"))
        backend._page.locator("[role=textbox]").wait_for()
        backend._page.evaluate("document.querySelector('[role=textbox]').textContent = 'my draft'")
        return real(box, guard)
    monkeypatch.setattr(backend, "_enter", enter)
    backend.timeout = backend.confirm_timeout = 0.5
    assert isinstance(outcome(backend.send, sam, "for Sam"), Unconfirmed) and ran
    assert server.attempts == []


@BOTH
def test_a_closed_window_holds_no_text_to_clear(opened, monkeypatch, site):  # noqa: F811
    backend, sam = opened(site)
    monkeypatch.setattr(backend, "_guard", lambda *args: backend._page.close() or backend._page.title())
    error = outcome(backend.send, sam, "for Sam")
    assert isinstance(error, NotSent) and "window was closed" in str(error) and browser.LEFT not in str(error)


@BOTH
def test_the_guard_lets_later_keys_through(opened, server, site):  # noqa: F811
    """The user can go on typing in Chrome itself."""
    backend, sam = opened(site)
    backend.send(sam, "one")
    backend._page.locator("[role=textbox]").fill("two")
    backend._page.keyboard.press("Enter")
    backend._page.wait_for_timeout(300)
    assert server.attempts == ["101:one", "101:two"]


def test_discord_a_namesakes_draft_is_not_cleared(opened, discord, server, monkeypatch):  # noqa: F811
    opened("discord")
    real, calls = discord._composer, []

    def composer(chat):
        box = real(chat)
        calls.append(1)
        if len(calls) == 2:
            discord._page.evaluate("""() => { CHATS.push(['104', 'Sam Lee (direct message)', 'Sam Lee']);
                history.pushState({}, '', '/channels/@me/104'); route();
                document.querySelector('[role=textbox]').textContent = 'my draft'; }""")
        return box
    monkeypatch.setattr(discord, "_composer", composer)
    assert isinstance(outcome(discord.send, SAM, "for Sam"), NotSent) and len(calls) == 2
    assert discord._page.locator("[role=textbox]").inner_text() == "my draft" and server.attempts == []


HUMAN = """() => { const box = document.querySelector('[role=textbox]');
    box.addEventListener('input', () => { if (document.querySelector('[role=dialog]')) return;
        document.body.append(el('div', {role: 'dialog'}, 'Are you human?'));
        box.addEventListener('keydown', e => e.key === 'Escape' || fetch('/touched', {method: 'POST', body: e.key})); }); }"""


def test_discord_a_security_check_found_while_tidying_up_stops_everything(opened, discord, server):  # noqa: F811
    """The suggestions list is what goes wrong first, so the security check is only met on the way out."""
    opened("discord", "sticky-list")
    discord._page.evaluate(HUMAN)
    error = outcome(discord.send, SAM, "hi @Sam")
    assert isinstance(error, StoppedBeforeSend) and server.touched == server.attempts == [] and not discord._page


def test_discord_a_sign_in_page_found_while_tidying_up_is_said(opened, discord, server, monkeypatch):  # noqa: F811
    """It takes the place of the chat between the two looks at the page there."""
    opened("discord", "sticky-list")
    clear, check = discord._clear, discord._check

    def tidy(*args):
        monkeypatch.setattr(discord, "_check", lambda: (check(), discord._page.evaluate("history.replaceState({}, '', '/login')")))
        return clear(*args)
    monkeypatch.setattr(discord, "_clear", tidy)
    assert isinstance(outcome(discord.send, SAM, "hi @Sam"), StoppedBeforeSend) and server.attempts == [] and not discord._page


def test_discord_a_security_check_that_goes_away_still_stops_everything(opened, discord, server, monkeypatch):  # noqa: F811
    opened("discord")
    discord._page.evaluate(HUMAN)
    real = discord._check

    def check():
        try:
            real()
        except NotSignedIn:
            discord._page.evaluate("document.querySelector('[role=dialog]').remove()")
            raise
    monkeypatch.setattr(discord, "_check", check)
    error = outcome(discord.send, SAM, "hello")
    assert isinstance(error, StoppedBeforeSend) and server.touched == server.attempts == [] and not discord._page


# ---- a namesake ----
def test_instagram_a_refused_namesake_is_left_and_the_first_one_still_opens(insta, server):  # noqa: F811
    ig = insta("nolinks")
    sam = ig.chats()[0]
    ig.open_chat(sam)
    ig.chats()
    swap = """name => { document.querySelector('[role=navigation]').remove(); threads[0] = [name, 'Sam Lee', 'hi', false]; inbox(); }"""
    ig._page.evaluate(swap, "104")
    assert "someone else with that name" in str(outcome(ig.open_chat, sam))
    assert not ig._look()["panes"] and isinstance(outcome(ig.send, sam, "hi"), NotSent)
    ig._page.evaluate(swap, "101")
    ig.open_chat(sam)
    ig.send(sam, "hi")
    assert server.attempts == ["101:hi"]


# ---- never "sent" on a guess ----
def test_discord_the_same_words_confirm_again_once_the_page_shows_what_became_of_them(opened, discord):  # noqa: F811
    """A message that was only slow doesn't make "ok" impossible to confirm for the rest of the day."""
    opened("discord", "slow")
    discord.confirm_timeout = 0.3
    assert isinstance(outcome(discord.send, SAM, "ok"), Unconfirmed)
    discord._page.wait_for_timeout(1500)
    discord._page.evaluate("MODE = ''")
    discord.confirm_timeout = 5
    discord.send(SAM, "ok")


def test_discord_both_of_two_equal_messages_must_arrive(opened, discord):  # noqa: F811
    """The first arrives while the second leaves no trace at all."""
    opened("discord", "slow")
    discord.confirm_timeout = 0.3
    assert isinstance(outcome(discord.send, SAM, "ok"), Unconfirmed)
    discord._page.evaluate("""() => { const box = document.querySelector('[role=textbox]');
        box.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); box.textContent = ''; } }; }""")
    discord.confirm_timeout = 2.5
    assert isinstance(outcome(discord.send, SAM, "ok"), Unconfirmed)
    assert [m.text for m in discord.messages()].count("ok") == 2  # an old one, and the first


def test_discord_a_message_without_a_trace_keeps_its_words_in_doubt(opened, discord):  # noqa: F811
    """It isn't on the page, and turns up only after the same words were sent again and lost too."""
    opened("discord")
    lose = """() => { const box = document.querySelector('[role=textbox]');
        box.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); box.textContent = ''; } }; }"""
    discord._page.evaluate(lose)
    discord.confirm_timeout = 0.3
    assert isinstance(outcome(discord.send, SAM, "**ok** then"), Unconfirmed)
    discord._page.evaluate("setTimeout(() => arrive('101', 'Jamie', 'ok then'), 400)")
    discord.confirm_timeout = 2
    assert "earlier message" in str(outcome(discord.send, SAM, "ok then"))
    assert "earlier message" not in str(outcome(discord.send, SAM, "something else"))


def test_instagram_an_older_message_does_not_count_even_next_to_an_equal_last_one(opened, server):  # noqa: F811
    """The user's last message already says the same, so looking at the last one alone proves nothing."""
    ig, sam = opened("instagram")
    ig.send(sam, "on my way")
    ig._page.evaluate("""() => { mode = 'vanish'; document.querySelector('[role=textbox]').addEventListener('keydown', () =>
        setTimeout(() => { const pane = document.querySelector('.pane');
                           pane.prepend(message(pane, ['You sent', 'on my way'])); }, 200)); }""")
    ig.timeout = 1
    assert isinstance(outcome(ig.send, sam, "on my way"), Unconfirmed)


OK = "on my way"
VANISH = "mode = 'vanish'"  # a message leaves the box and never shows up


@pytest.fixture
def doubt(opened, server):  # noqa: F811
    """Instagram with Sam's chat open, where one message was slow and so left unconfirmed. By default it has arrived."""
    def go(wait=1700):
        ig, sam = opened("instagram", "slow-send")
        ig.timeout = 0.3
        assert isinstance(outcome(ig.send, sam, OK), Unconfirmed)
        ig._page.evaluate("mode = ''")
        ig._page.wait_for_timeout(wait)
        ig.timeout = 1.5
        assert [m.text for m in ig.messages()].count(OK) == (wait > 1500)
        return ig, sam
    return go


@pytest.mark.parametrize("wait", [1700, 300])  # it arrives before the second one is sent, or after
def test_instagram_a_doubt_ends_once_both_messages_show(doubt, server, wait):  # noqa: F811
    ig, sam = doubt(wait)
    ig.timeout = 4
    ig.send(sam, OK)
    ig.send(sam, OK)
    assert server.attempts == [f"101:{OK}"] * 3 and not ig._doubtful


def test_instagram_a_doubt_counts_every_message(doubt, server):  # noqa: F811
    """The second never shows, so the third may be either of them, until all three show."""
    ig, sam = doubt()
    ig._page.evaluate(VANISH)
    assert "can't tell" in str(outcome(ig.send, sam, OK))
    ig._page.evaluate("mode = ''")
    assert "can't tell" in str(outcome(ig.send, sam, OK))
    ig._page.evaluate("arrive('101', 'You', 'on my way')")  # the second one after all
    ig.send(sam, OK)
    assert len(server.attempts) == 4


def test_instagram_a_doubt_stays_if_there_is_one_message_too_many(doubt):
    """One was sent from a phone, so one of the app's own may still be missing."""
    ig, sam = doubt()
    ig._page.evaluate("arrive('101', 'You', 'on my way')")
    assert "can't tell" in str(outcome(ig.send, sam, OK))


def test_instagram_a_doubt_stays_if_the_row_it_counts_from_changes_meanwhile(doubt):
    ig, sam = doubt()
    ig._page.evaluate("""() => document.querySelector('[role=textbox]').addEventListener('keydown', () =>
        [...document.querySelectorAll('.message')].at(-2).querySelector('[role=article]').append(
            add(document.body, 'div', {dir: 'auto'}, 'hi')))""")
    assert "can't tell" in str(outcome(ig.send, sam, OK))


@pytest.mark.parametrize("change", ["the chat was opened again", "Chrome was closed", "the row says something else"])
def test_instagram_a_doubt_stays_once_the_place_it_counts_from_is_lost(doubt, change):
    ig, sam = doubt()
    if change == "the row says something else":  # so it was used again for another message
        ig._page.evaluate("[...document.querySelectorAll('.message')].at(-2).querySelector('[role=article] img').replaceWith('hi')")
        ig._page.evaluate("""() => { const row = [...document.querySelectorAll('.message')].at(-2); row.classList.add('mine'); row.querySelector('a').remove();
            row.querySelector('[aria-label^=React]').setAttribute('aria-label', 'React to message from me.myself'); }""")
    else:
        if change == "Chrome was closed":
            ig.close()
        else:
            ig.leave()
        ig.timeout = 5
        ig.open_chat(ig.chats()[0])
    assert "can't tell" in str(outcome(ig.send, sam, OK))
    if change == "the row says something else":
        ig._page.evaluate("[...document.querySelectorAll('.message')].find(r => r.innerText.includes('hi'))"
                          ".querySelector('[role=article]').replaceChildren(add(document.body, 'img', {alt: ''}))")
    assert "can't tell" in str(outcome(ig.send, sam, OK))  # it stays lost, even if the row looks the same again
    ig.send(sam, "something else")


def test_instagram_a_quick_answer_does_not_hide_the_confirmation(opened, server):  # noqa: F811
    ig, sam = opened("instagram")
    ig._page.evaluate("""() => document.querySelector('[role=textbox]').addEventListener('keydown', () =>
        setTimeout(() => arrive('101', 'Sam Lee', 'great'), 100))""")
    ig.send(sam, "on my way")
    assert [m.text for m in ig.messages()][-2:] in (["on my way", "great"], ["great", "on my way"])


@pytest.mark.parametrize("rest, arrived", [
    ("Failed to send", False), ("Sending", False), ("Sending…", False), ("Message failed to send. Tap to retry", False),
    ("Couldn't send", False), ("Couldn’t send. Try again", False), ("This message couldn't be delivered", False), ("Not sent", False),
    ("Your message was not sent", False), ("Message wasn't delivered", False), ("Failed", False), ("! Failed", False),
    ("5:02 PM\nFailed to send", False), ("5:02 PM · Not delivered", False), ("Failed to\nsend", False), ("Tap to retry", False),
    ("example.com\nWhy most diets fail\nFailed to send", False),
    ("", True), ("Seen", True), ("Sent 5m ago", True), ("Delivered", True), ("example.com\nWhy most diets fail", True),
    ("Sending flowers? Read this", True), ("How we failed and tried again", True), ("The email that was not sent", True),
    ("Failed states of the world", True)])
def test_instagram_only_the_sites_own_words_mean_not_delivered(rest, arrived):
    page = {"messages": [{"heads": ["You sent"], "mine": True, "body": "x.com/a", "date": "", "rest": rest}]}
    ig = Instagram("http://127.0.0.1:9/direct/inbox/")
    assert ig._count(page, "x.com/a") == arrived and ("[not delivered]" in ig._messages(page)[0].text) != arrived


@pytest.mark.parametrize("rest, arrived", [
    ("Failed to send", False), ("Oops, that failed", False), ("Problem with this message", False), ("Unable to send", False),
    ("Undelivered", False), ("It wasn't delivered", False), ("", True), ("Seen", True), ("Delivered", True), ("Sent 5m ago", True)])
def test_instagram_doubtful_words_beside_a_message_without_a_link_leave_it_unconfirmed(rest, arrived):
    page = {"messages": [{"heads": ["You sent"], "mine": True, "body": "hi", "date": "", "rest": rest}]}
    assert Instagram("http://127.0.0.1:9/direct/inbox/")._count(page, "hi") == arrived


# ---- a refusal ends it ----
def begin(site, server, discord, insta, mode=""):  # noqa: F811
    server.mode = mode
    return discord if site == "discord" else insta(mode)


@BOTH
@pytest.mark.parametrize("status", [429, 403, 500, 503])
def test_nothing_is_loaded_after_a_refusal(server, discord, insta, site, status):  # noqa: F811
    backend = begin(site, server, discord, insta)
    server.status = status
    for ask in (backend.chats, backend.chats, lambda: backend.open_chat(SAM), backend.messages, backend.chats):
        said = str(outcome(ask))
        assert "mt check" not in said and "mt login" not in said
        assert str(status) in said or "No Discord chat is open" in said
    assert isinstance(outcome(backend.send, SAM, "hi"), NotSent)
    backend.leave()
    assert len(server.visits) == 1 and not backend._page


@BOTH
def test_a_page_the_site_loads_by_itself_can_be_a_refusal_too(opened, server, site):  # noqa: F811
    """A click on a chat, or the site's own script, loads a new page, and that one is refused."""
    backend, sam = opened(site)
    server.visits.clear()
    server.status, backend.timeout = 429, 0.5
    backend._page.reload()
    said = str(outcome(backend.chats))
    assert "429" in said and "mt check" not in said and not backend._page
    outcome(backend.chats)
    assert len(server.visits) == 1


@BOTH
def test_a_sign_in_page_that_comes_with_an_error_is_still_a_sign_in_page(server, discord, insta, monkeypatch, site):  # noqa: F811
    backend = begin(site, server, discord, insta)
    server.status = 403
    monkeypatch.setattr("test_review4.Handler.answer", lambda self, status, body, real=Handler.answer: real(
        self, status, "<iframe title='captcha' width=99 height=99></iframe><form><input name=password type=password></form>"
        if status == 403 else body))
    assert isinstance(outcome(backend.chats), NotSignedIn)


def test_discord_loads_nothing_over_a_security_check_that_came_up_while_leaving(opened, discord, server, monkeypatch):  # noqa: F811
    opened("discord")
    monkeypatch.setattr(browser, "LEAVE_WAIT", 0.3)
    discord._page.evaluate("""() => { friends.onclick = e => { e.preventDefault();
        document.body.append(el('div', {role: 'dialog'}, 'Are you human?')); }; }""")
    server.visits.clear()
    assert isinstance(outcome(discord.leave), NotSignedIn) and server.visits == [] and not discord._page


def test_discord_loads_nothing_over_a_security_check_that_came_up_while_scrolling(opened, discord, server, monkeypatch):  # noqa: F811
    opened("discord")
    server.visits.clear()

    def scroll(*args):
        discord._page.evaluate("() => document.body.append(el('div', {role: 'dialog'}, 'Are you human?'))")
        return []
    monkeypatch.setattr(discord, "_walk_list", scroll)
    assert isinstance(outcome(discord.open_chat, Chat("998", "Old Friend")), NotSignedIn) and server.visits == []


LAND = {"discord": "history.pushState({}, '', '/channels/@me/101'); route(); dms.remove();",
        "instagram": "history.pushState({}, '', '/direct/t/101/'); open_('101', 'Sam Lee'); document.querySelector('[role=navigation]').remove();"}
GONE = "document.querySelectorAll('ul, [role=navigation]').forEach(e => e.remove());"


@BOTH
@pytest.mark.parametrize("showing", [True, False])
def test_a_list_that_fails_keeps_chrome_open_only_if_no_chat_shows(server, discord, insta, monkeypatch, site, showing):  # noqa: F811
    """The site opens a chat by itself once the list has been asked for, and the list can't be read."""
    backend = begin(site, server, discord, insta)
    backend.chats()
    backend.timeout, real = 0.5, backend._wait

    def wait(*args):  # the app has just seen that no chat shows, and now waits for the list
        monkeypatch.setattr(backend, "_wait", real)
        backend._page.evaluate("() => {" + (LAND[site] if showing else GONE) + "}")
        return real(*args)
    monkeypatch.setattr(backend, "_wait", wait)
    said = str(outcome(backend.chats))
    assert "doesn't look as expected" in said
    assert ("closed" in said) == showing == (not backend._page)


@BOTH
def test_a_list_takes_at_most_one_page_load(server, discord, insta, monkeypatch, site):  # noqa: F811
    monkeypatch.setattr(browser, "LEAVE_WAIT", 0.3)
    backend = begin(site, server, discord, insta, "lands-always")
    assert "couldn't leave" in str(outcome(backend.chats))
    assert len(server.visits) == 1 and not backend._page


def test_a_chat_can_still_be_left_by_loading_the_page_later(insta, server):  # noqa: F811
    """One load for each thing asked for, not one for ever."""
    ig = insta("no-inbox-link")
    ig.open_chat(ig.chats()[0])
    ig.leave()
    assert len(server.visits) == 2 and not ig._look()["panes"]


@BOTH
@pytest.mark.parametrize("step", ["listing", "leaving"])
def test_a_refusal_is_said_at_once(server, discord, insta, site, step):  # noqa: F811
    """Not only after waiting for a list that will never come."""
    backend = begin(site, server, discord, insta, "no-friends" if site == "discord" else "no-inbox-link")
    if step == "leaving":
        backend.open_chat(backend.chats()[0])
    server.status, backend.timeout, start = 429, 60, time.monotonic()
    assert "429" in str(outcome(backend.chats if step == "listing" else backend.leave))
    assert time.monotonic() - start < 20


# ---- what is listed and shown ----
def listed(label, drawn):
    d = Discord("http://127.0.0.1:9")
    links = SimpleNamespace(evaluate_all=lambda js: [{"href": "/channels/@me/5", "label": label, "text": drawn}])
    d._page = SimpleNamespace(locator=lambda css: links)
    found, = d._sidebar()
    return found


@pytest.mark.parametrize("label, drawn, name, group", [
    ("Sam Lee (direct message), Offline", "", "Sam Lee", False), ("Trip (group message), 3 Members", "", "Trip", True),
    ("Sam (direct message) (group message), 3 Members", "\nSam (direct message)\n3 Members", "Sam (direct message)", True),
    ("Sam (direct message) (group message), 3 Members", "\nSam (dir...", "Sam (direct message)", None),
    ("Sam Lee (direct message), Playing Chess (beta)", "\nSam Lee\nPlaying Chess (beta)", "Sam Lee", False),
    ("unread, Sam Lee (direct message), Playing (a) (b), Online", "\nSam Lee\n", "Sam Lee", False),
    ("Trip (old) (group message), 3 Members (2 online)", "\nTrip (old)\n3 Members", "Trip (old)", True),
    # A status that looks like the end of a label.
    ("Sam Lee (direct message), I got a (direct message)", "\nSam Lee\nI got a (direct message)", "Sam Lee", False),
    ("Sam Lee (direct message), a (group message), b", "\nSam Lee\na (group message), b", "Sam Lee", False),
    # A group named to pose as Sam Lee, and rows that don't settle it: never the shorter name.
    ("Sam Lee (direct message), x (group message)", "\nSam Lee (direct message), x\n2 Members", "Sam Lee (direct message), x", True),
    ("Sam Lee (direct message), x (group message)", "", "Sam Lee (direct message), x", None),
    ("Sam Lee (direct message), x (group message)", "Sam Lee (direct...", "Sam Lee (direct message), x", None)])
def test_discord_a_status_with_brackets_is_not_part_of_the_name(label, drawn, name, group):
    """Nor does it decide whether this is a group: that is only said when it is certain."""
    found = listed(label, drawn)
    assert (found.name, found.group) == (name, group)


def test_discord_one_odd_status_does_not_hide_the_list(discord, server):  # noqa: F811
    discord._start()
    discord._page.add_init_script("""document.addEventListener('DOMContentLoaded', () => {
        CHATS[0][1] = 'Sam Lee (direct message), Playing Chess (beta)'; });""")
    chats = discord.chats()
    assert len(chats) == 6 and chats[0].name == "Sam Lee"
    discord.open_chat(chats[0])
    discord.send(chats[0], "hi")
    assert server.attempts == ["101:hi"]


@pytest.mark.parametrize("text, shown", [
    ("Dec 9, 2026, 11:05 PM", False), ("Fri 10:30 AM", False), ("14:05", False), (" ", False),
    ("Sam Lee named the group Trip", True), ("Are you coming at 5:02 PM?", True)])
def test_instagram_only_a_bare_date_separates_days(opened, text, shown):  # noqa: F811
    """Any other text between messages is shown as Instagram's own."""
    ig, _ = opened("instagram")
    before = ig.messages()
    ig._page.evaluate("t => document.querySelector('.message:last-child').before(message(add(document.body, 'div'), ['date', t]))", text)
    after = ig.messages()
    assert [m.text for m in after] == [m.text for m in before[:-1]] + [text] * shown + [before[-1].text]
    assert not shown or (after[-2].sender, after[-2].mine) == ("Instagram", False)


@pytest.mark.parametrize("extra, shown", [
    ("", "vote"), ("<div> </div>", "vote"), ("<div>7 or 8?</div>", "vote [more: see it in Discord]"),
    ("<div id='message-reactions-9'><span>12</span></div>", "vote"),  # how many reacted
    ("<div><img alt='x'>A page's title</div>", "vote [media]")])
def test_discord_notes_only_what_is_left_out(opened, discord, extra, shown):  # noqa: F811
    opened("discord")
    discord._page.evaluate("""extra => { const li = row('101', real(clock++), {author: 'Sam Lee', text: 'vote'});
        li.querySelector('[id^=message-accessories]').insertAdjacentHTML('afterbegin', extra);
        document.getElementById('log').append(li); }""", extra)
    assert discord.messages()[-1].text == shown


def test_discord_a_note_does_not_stop_a_confirmation(opened, discord):  # noqa: F811
    opened("discord")
    discord._page.evaluate("""() => new MutationObserver(() => document.querySelectorAll('[id^=message-accessories]').forEach(e => {
        if (!e.textContent) e.prepend(el('div', {}, 'more')); })).observe(document.getElementById('log'), {childList: true})""")
    discord.send(SAM, "hello")
    assert discord.messages()[-1].text == "hello [more: see it in Discord]"


# How a slower page may draw its rows after scrolling: late, or by first taking the old ones away, or a few at a time.
SLOWER = {
    "120 ms late": "scroller.onscroll = () => setTimeout(drawList, 120)",
    "700 ms late": "scroller.onscroll = () => setTimeout(drawList, 700)",
    "gone first": "scroller.onscroll = () => { dms.replaceChildren(); drawn = -1; setTimeout(drawList, 60); }",
    "a few at a time": """scroller.onscroll = () => { drawList(); const rows = [...dms.children].slice(9); rows.forEach(r => r.remove());
        const of = drawn; rows.forEach((r, i) => setTimeout(() => { if (drawn === of) dms.append(r); }, 15 * i)); }"""}


@pytest.mark.parametrize("way", SLOWER)
def test_discord_a_slower_page_lists_the_same_chats(discord, server, way):  # noqa: F811
    server.friends = 40
    chats = discord.chats()
    assert len(chats) == 43 and not chats.cut
    discord._page.evaluate("() => {" + SLOWER[way] + "}")
    again = discord.chats()
    assert again == chats and not again.cut
    discord.open_chat(chats[-1])
    assert discord.chats() == chats and len(server.visits) == 1  # it starts from the bottom this time


def test_discord_says_when_the_page_never_draws_the_first_chats(discord, server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(discord_dm, "LIST_LATE", 0.3)
    server.friends = 40
    discord.chats()
    discord._page.evaluate("() => { scroller.scrollTop = 600; drawList(); scroller.onscroll = () => { if (scroller.scrollTop > 500) drawList(); }; }")
    chats = discord.chats()
    assert 10 < len(chats) < 43 and chats.cut


def test_discord_says_when_the_page_never_draws_the_last_chats(discord, server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(discord_dm, "LIST_LATE", 0.3)
    server.friends = 40
    discord.chats()
    discord._page.evaluate("() => { scroller.onscroll = () => { if (scroller.scrollTop < 500) drawList(); }; }")
    chats = discord.chats()
    assert 10 < len(chats) < 43 and chats.cut


@pytest.mark.parametrize("limit, cut", [(42, True), (43, False)])
def test_discord_says_when_the_list_is_cut_at_the_limit(discord, server, monkeypatch, limit, cut):  # noqa: F811
    monkeypatch.setattr(discord_dm, "CHAT_LIMIT", limit)
    server.friends = 40
    chats = discord.chats()
    assert (len(chats), chats.cut, chats[-1].name) == (limit, cut, "Friend 38" if cut else "Friend 39")


def test_discord_a_chat_far_down_a_long_list_opens_without_a_load(discord, server):  # noqa: F811
    server.friends = 200
    chats = discord.chats()
    discord.open_chat(chats[150])
    assert len(server.visits) == 1
