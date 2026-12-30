"""Review of email and the two chat sites (review 8). Each expected failure is a problem that is still there; the rest are fixed.

All emails, servers, pages and people are made up, and everything runs on this computer.
"""
import time

import pytest
from test_mail_slow import ME, gmail, listed  # noqa: F401  (gmail is a fixture: a pretend Gmail)
from test_review4 import SAM, chrome, discord, insta, needs_chrome, outcome, server  # noqa: F401
from test_sitefix import opened  # noqa: F401  (a fixture: a site with Sam's chat open)

from mini_terminal import browser, mail
from mini_terminal.dm import NotSent, Unconfirmed


class NotSeen(Exception):
    """The test didn't get as far as the problem."""


def problem(number):
    """Only a failed assert counts, so a slow or broken test is never taken for a known problem."""
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=f"review 8, finding {number}")


def need(condition, what="not the problem looked for"):
    if not condition:
        raise NotSeen(what)


BOX = "document.querySelector('[role=textbox]')"


# ---- 1: words typed in Chrome while the app waits for its message to show ----
@needs_chrome
@pytest.mark.parametrize("what", ["the report", "the user's words"])
@pytest.mark.parametrize("site, mode", [("discord", "slow"), ("instagram", "slow-send")])
def test_words_typed_in_chrome_meanwhile_are_kept_and_the_message_is_still_confirmed(
        opened, server, monkeypatch, site, mode, what):  # noqa: F811
    backend, sam = opened(site, mode)  # the message shows after 1.5 s
    backend.timeout = backend.confirm_timeout = 4
    real = backend._enter

    def enter(*args):
        real(*args)
        backend._page.wait_for_function(f"!{BOX}.textContent")  # the site has taken the message
        backend._page.evaluate(f"{BOX}.focus(); document.execCommand('insertText', false, 'and one more')")
    monkeypatch.setattr(backend, "_enter", enter)
    error = outcome(backend.send, sam, "hello")
    need(server.attempts == ["101:hello"] and backend.messages()[-1].text == "hello", "the message didn't arrive")
    if what == "the report":
        assert error is None
    else:
        assert backend._page.evaluate(f"{BOX}.textContent") == "and one more"


# ---- 2: a Discord message that was only late ----
@needs_chrome
def test_discord_the_same_words_can_be_confirmed_again_once_the_late_message_shows(opened, server):  # noqa: F811
    """Instagram does this. Here every "thanks" for the rest of the day is called unconfirmed, though all arrive."""
    discord, sam = opened("discord")  # noqa: F811
    discord._page.evaluate(f"""() => {{ const box = {BOX}; window.usual = box.onkeydown;
        box.onkeydown = e => {{ if (e.key === 'Enter') {{ e.preventDefault(); box.textContent = ''; }} }}; }}""")
    discord.confirm_timeout = 0.5
    need(isinstance(outcome(discord.send, sam, "thanks"), Unconfirmed))
    discord._page.evaluate(f"() => {{ arrive('101', 'Jamie', 'thanks'); {BOX}.onkeydown = window.usual; }}")
    discord.confirm_timeout = 5
    need([m.text for m in discord.messages()].count("thanks") == 1)
    errors = [outcome(discord.send, sam, "thanks") for _ in range(2)]
    need([m.text for m in discord.messages()].count("thanks") == 3, "not all of them arrived")
    assert errors[-1] is None


# ---- web page emails ----
def page(html, charset="utf-8", kind="html"):
    raw = html if isinstance(html, bytes) else html.encode(charset)
    return mail.body_text(mail._parse(f"From: a@example.com\r\nContent-Type: text/{kind}; charset={charset}\r\n\r\n".encode() + raw))


# ---- 3: words after a stray or missing tag ----
@pytest.mark.parametrize("html", [
    "<p>Hello.</p></style><p>Your visit moved to Friday.</p>",
    "<p>Hello.</p></script><p>Your visit moved to Friday.</p>",
    "<html><head><title>News</title></head><body><p>Hello.</p></body></head><p>Your visit moved to Friday.</p></html>",
    "<html><head><style>p {color: red}</style><p>Your visit moved to Friday.</p></html>"],
    ids=["stray end of style", "stray end of script", "second end of head", "head never closed"])
def test_words_after_a_stray_tag_are_shown_or_mentioned(html):
    """A browser shows them all."""
    text = page(html)
    assert "Friday" in text or "[Not shown" in text


# ---- 4: a page with many blank lines ----
def test_blank_lines_in_a_page_do_not_take_time_squared():
    """20 KB of them takes about 8 s and 100 KB minutes, with the whole app frozen."""
    def cost(lines):
        start = time.process_time()
        need("Friday" in page("<p>Hello.</p>" + "\n" * lines + "<p>Friday</p>"))
        return time.process_time() - start
    cost(10)  # loads html2text
    small, big = (min(cost(lines) for _ in range(2)) for lines in (1500, 6000))
    assert big < small * 8 or big < 0.05  # 4 times the lines; time squared is 16 times


# ---- 5: words that are only in a picture's description ----
@pytest.mark.parametrize("html", [
    "<a href='https://example.com'><img src='https://example.com/1.png' alt='Your visit moved to Friday'></a>",
    "<p>Hello.</p><img src='https://example.com/1.png' alt='Your visit moved to Friday'>"], ids=["only a picture", "text and a picture"])
def test_a_pictures_description_is_shown_or_the_picture_is_mentioned(html):
    text = page(html)
    assert "Friday" in text or "[Not shown" in text


# ---- 6: letters that the named character set doesn't have, but the real one does ----
@pytest.mark.parametrize("named, real, words", [
    ("gb2312", "gb18030", "朱镕基"), ("x-gbk", "gbk", "你好"), ("ks_c_5601-1987", "cp949", "똠방각하"), ("euc-kr", "cp949", "똠방각하"),
    ("shift_jis", "cp932", "①髙橋"), ("x-sjis", "cp932", "東京"), ("latin1", "cp1252", "“yes”"), ("iso-8859-9", "cp1254", "“evet”"),
    ("", "cp1252", "Café")])
def test_letters_outside_the_named_character_set_are_shown(named, real, words):
    kind = "Content-Type: text/plain" + (f"; charset={named}" if named else "")
    assert mail.body_text(mail._parse(f"{kind}\r\n\r\n".encode() + words.encode(real))) == words


# ---- 7: clearing the box just as the user switches chats ----
@needs_chrome
def test_discord_clearing_never_empties_another_chats_box(opened, server, monkeypatch):  # noqa: F811
    """For a site that keeps one box for all chats. The switch comes right after the app's last look at the box."""
    discord, sam = opened("discord")  # noqa: F811
    discord._page.evaluate(f"() => {{ {BOX}.addEventListener('input', e => {{ e.target.textContent += '!'; }}, {{once: true}}); }}")
    real, looks = discord._draft, []

    def draft(box):
        held = real(box)
        looks.append(held)
        if len(looks) == 2:  # the first is before typing, the second before clearing
            need(held == "hello!")
            discord._page.evaluate(f"() => {{ history.pushState({{}}, '', '/channels/@me/103'); {BOX}.textContent = 'my draft'; }}")
        return held
    monkeypatch.setattr(discord, "_draft", draft)
    need(isinstance(outcome(discord.send, sam, "hello"), NotSent) and len(looks) > 1)
    assert discord._page.evaluate(f"{BOX}.textContent") == "my draft"


@needs_chrome
@pytest.mark.parametrize("moment", ["before the guard", "after the guard", "once all is selected"])
@pytest.mark.parametrize("words", ["my draft", "hello"])  # also if it happens to say the same
@pytest.mark.parametrize("where", ["/channels/@me/103", ""])
def test_discord_clearing_only_ever_takes_out_its_own_text(opened, server, monkeypatch, where, words, moment):  # noqa: F811
    """Enter did nothing. While the box is emptied, the user turns to another chat with the same box, or writes in it."""
    if not where and words == "hello":
        return  # nothing changes
    discord, sam = opened("discord", "swallow")  # noqa: F811
    discord.confirm_timeout = 0.3
    change = (f"history.pushState({{}}, '', '{where}');" if where else "") + f"{BOX}.textContent = '{words}';"
    real, ran = discord._guard, []

    def guard(box, right, wanted, key="Enter"):
        if key == "Enter":
            return real(box, right, wanted)
        ran.append(key)
        if moment == "before the guard":
            discord._page.evaluate("() => {" + change + "}")
        elif moment == "once all is selected":
            discord._page.evaluate(f"() => {BOX}.addEventListener('keyup', e => {{ if (e.key === 'a') {{ {change} }} }})")
        watching = real(box, right, wanted, key)
        if moment == "after the guard":
            discord._page.evaluate("() => {" + change + "}")
        return watching
    monkeypatch.setattr(discord, "_guard", guard)
    error = outcome(discord.send, sam, "hello")
    need(ran == ["Backspace"] and server.attempts == ["101:hello"])
    assert discord._page.evaluate(f"{BOX}.textContent") == words
    assert isinstance(error, Unconfirmed) and browser.LEFT in str(error)


@needs_chrome
@pytest.mark.parametrize("does, typed", [
    ("nothing", "hello and more"),  # added to the text that Discord never took
    ("takes it", "hello")])  # the same words again, by hand
def test_discord_words_added_in_chrome_are_kept_and_never_make_a_lost_message_sent(opened, server, monkeypatch, does, typed):  # noqa: F811
    discord, sam = opened("discord")  # noqa: F811
    discord._page.evaluate(f"""() => {{ const box = {BOX}; box.onkeydown = e => {{ if (e.key !== 'Enter') return;
        e.preventDefault(); if ('{does}' === 'takes it') box.textContent = ''; }}; }}""")
    discord.confirm_timeout = 1
    real, looks = discord._draft, []

    def draft(box):
        looks.append(held := real(box))
        if len(looks) == 2:  # the first is before typing, the second after Enter
            discord._page.evaluate(f"() => {{ {BOX}.textContent = '{typed}'; if ('{does}' === 'nothing') arrive('101', 'Jamie', 'hello'); }}")
        return held
    monkeypatch.setattr(discord, "_draft", draft)
    assert isinstance(outcome(discord.send, sam, "hello"), Unconfirmed)
    assert discord._page.evaluate(f"{BOX}.textContent") == typed


# ---- 8: leaving Gmail while a big email is asked for again ----
def test_no_connection_is_opened_after_leaving_gmail(gmail):  # noqa: F811
    from slow_gmail import with_attachments
    pretend = gmail(with_attachments(300_000))
    item, = listed()
    pretend.bad = "BODYSTRUCTURE"  # so the app asks the simple way, on a new connection

    def change(command, answer):
        if "BODYSTRUCTURE" in command:
            mail.close()  # what `close` and `back` do
        return answer
    pretend.change = change
    outcome(mail.read, item)
    for link in list(mail._links.values()):
        with link.lock:  # marked as read
            pass
    assert not any(link.box for link in mail._links.values())


# ---- 9: an email whose number comes after its headers ----
def test_an_email_that_cannot_be_listed_is_not_dropped_silently(gmail):  # noqa: F811
    pretend = gmail(b"From: sam@example.com\r\nSubject: Hello\r\n\r\nhi")
    head = b"From: sam@example.com\r\nSubject: Hello\r\n\r\n"
    pretend._row = lambda n, items: (b"* 1 FETCH (BODY[HEADER.FIELDS (FROM SUBJECT DATE)] {%d}\r\n%s RFC822.SIZE 44 UID %d)\r\n"
                                     % (len(head), head, n))
    mails, errors = mail.inbox([ME])
    assert mails or errors
