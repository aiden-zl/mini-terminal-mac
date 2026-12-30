"""Problems found in the second independent review, worst first. See review 2.

All are fixed now. The tests at the end record what the review checked and found sound. Nothing here
contacts a real service.
"""
import imaplib
import itertools
import os
import smtplib
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import keyring
import pytest

from mini_terminal import browser, cal, cli, config, mail, setup_page, weather
from mini_terminal.app import MiniTerminal

ME = {"label": "personal", "email": "me@gmail.com"}
PASSWORD = "abcdefghijklmnop"


@pytest.fixture(autouse=True)
def vault(monkeypatch):
    """A fake Keychain. Nothing can reach the real one."""
    saved = {}
    monkeypatch.setattr(keyring, "get_password", lambda s, n: saved.get(n))
    monkeypatch.setattr(keyring, "set_password", lambda s, n, v: saved.__setitem__(n, v))
    monkeypatch.setattr(keyring, "delete_password", lambda s, n: saved.pop(n))
    return saved


def ready(happened) -> None:
    """The test's own setup must work. Not an assert, which an xfail would take for the problem itself."""
    if not happened:
        raise RuntimeError("this test no longer reaches what it checks")


def parse(head: str, body: bytes = b""):
    return mail._parse(head.replace("\n", "\r\n").encode() + b"\r\n\r\n" + body)


# ---- 1. settings lost when two copies save ----
def test_an_account_connected_elsewhere_during_the_keychain_question_is_kept(monkeypatch, vault):
    def another_window_connects(service, name, value):
        vault[name] = value  # the Keychain can wait for minutes on its Allow question
        config.save({**config.load(), "calendars": [{"label": "school"}]})
    monkeypatch.setattr(keyring, "set_password", another_window_connects)
    config.connect("gmail", ME, PASSWORD)
    cfg = config.load()
    ready(cfg["accounts"] == [ME])
    assert cfg["calendars"] == [{"label": "school"}]


# ---- 2. an email that freezes the app ----
def test_a_small_email_cannot_become_an_enormous_page():
    html = b"<blockquote>x<br>" * 2000
    text = mail.body_text(parse("From: sam@example.com\nContent-Type: text/html", html))
    assert len(text) < 20 * len(html)  # it is over 100 times as long


@pytest.mark.parametrize("html", [b"<blockquote>" * 390 + b"x<br>" * 40_000, b"<p>word</p>" * 60_000, b"x<br>" * 6_000])
def test_a_very_long_email_is_cut_and_says_so(html):
    text = mail.body_text(parse("From: sam@example.com\nContent-Type: text/html", html))
    assert len(text) < mail.LONGEST + 200 and text.count("\n") < mail.MOST_LINES + 5
    assert text.endswith("Read the rest in Gmail.]")


def test_an_ordinary_thread_keeps_its_quotes():
    html = b"<p>Yes</p>" + b"<blockquote><p>earlier</p>" * 12
    assert ">>> earlier" in mail.body_text(parse("Content-Type: text/html", html))


# ---- 3. reply recipients changed ----
@pytest.mark.parametrize("headers, right", [
    ("Reply-To: ann@example.com; bob@example.com", {"ann@example.com", "bob@example.com"}),
    ("Reply-To: ann@example.com, bob@old.com via List <bob@example.com>", {"ann@example.com", "bob@example.com"}),
    ('From: "Sam" sam@example.com', {"sam@example.com"}),
], ids=["semicolon", "unquoted-name", "no-brackets"])
def test_a_reply_keeps_every_address_or_is_refused(headers, right):
    try:
        to = {a.addr_spec for a in mail._recipients(ME, parse(headers))}
    except RuntimeError:
        return
    assert to in (right, set())


@pytest.mark.parametrize("headers, to", [
    ('From: "Lee, Sam (sam@old.example)" <sam@example.com>', ["sam@example.com"]),
    ("From: Sam <sam@example.com> (or sam@old.example)", ["sam@example.com"]),
    ("From: List <list@example.com>\nReply-To: Team: Ann <ANN@example.com>, bo@example.com;",
     ["ANN@example.com", "bo@example.com"]),
    ("From: sam@example.com via List <list@example.com>", ["list@example.com"])])
def test_a_clear_header_is_not_refused(headers, to):
    assert [a.addr_spec for a in mail._recipients(ME, parse(headers))] == to


@pytest.mark.parametrize("text", ["a" * 40_000, "a<" * 10_000, "(" * 20_000, "a@" * 10_000])
def test_a_long_reply_header_does_not_freeze_the_app(text):
    start = time.monotonic()
    try:
        mail._recipients(ME, parse(f"From: sam@example.com\nReply-To: {text}"))
    except RuntimeError:
        pass  # refusing is fine
    assert time.monotonic() - start < 2  # it was 12 s


# ---- 4. a password left behind when saving fails ----
def test_a_failed_save_leaves_no_password_behind(monkeypatch, vault):
    def full(*args):
        raise OSError("No space left on device")
    monkeypatch.setattr(config.os, "replace", full)
    with pytest.raises(RuntimeError, match="Nothing was changed"):
        config.connect("gmail", ME, PASSWORD)
    ready(config.load()["accounts"] == [])  # so mt disconnect says it isn't connected
    assert vault == {}


# ---- 5. an email's content shown wrongly ----
def test_small_raised_cents_do_not_change_the_price():
    text = mail.body_text(parse("Content-Type: text/html", b"<p>Only $19<sup>99</sup> today</p>"))
    assert "$1999" not in text


def test_a_forwarded_email_inside_an_email_is_not_reported_as_no_text():
    body = (b"--b\r\nContent-Type: message/rfc822\r\n\r\nFrom: ann@example.com\r\nSubject: Rent\r\n\r\n"
            b"Rent is due Friday.\r\n--b--\r\n")
    text = mail.body_text(parse('MIME-Version: 1.0\nContent-Type: multipart/mixed; boundary="b"', body))
    assert text != "(no text in this email)"


def test_an_attachment_is_mentioned():
    body = (b"--b\r\nContent-Type: text/plain\r\n\r\nPlease sign this.\r\n--b\r\nContent-Type: application/pdf\r\n"
            b'Content-Disposition: attachment; filename="lease.pdf"\r\n\r\nx\r\n--b--\r\n')
    text = mail.body_text(parse('MIME-Version: 1.0\nContent-Type: multipart/mixed; boundary="b"', body))
    ready(text.startswith("Please sign this."))
    assert "lease.pdf" in text


def opened(head: str) -> str:
    """What the app shows for an email."""
    msg, shown = parse(head), []
    item = mail.Mail(ME, "1", "Sam", "Lunch", mail._date(msg))
    MiniTerminal.got_mail(SimpleNamespace(show=lambda title, text, status: shown.append(text)), item, msg, "hello")
    ready("Subject: Lunch" in shown[0])
    return shown[0]


@pytest.mark.parametrize("html, text", [
    ("$19<sup>99</sup>", "$19^99"), ("<b>$19</b><sup><small>99</small></sup>", "**$19** ^99"), ("10<sup>6</sup> m", "10^6 m"),
    ("May 1<sup>st</sup>", "May 1st"), ("word<sup>2</sup>", "word2")])
def test_raised_text(html, text):
    assert text in mail.body_text(parse("Content-Type: text/html", html.encode()))


def test_only_nameless_pictures_in_the_text_are_not_listed_as_left_out():
    for kind, (head, note) in itertools.product(("related", "mixed"), (("Content-ID: <1>", False), ('Content-Disposition: inline; filename="logo.png"', True))):
        body = (b"--b\r\nContent-Type: text/html\r\n\r\n<p>Hi<img src=cid:1></p>\r\n--b\r\nContent-Type: image/png\r\n"
                + head.encode() + b"\r\n\r\nx\r\n--b--\r\n")
        text = mail.body_text(parse(f'MIME-Version: 1.0\nContent-Type: multipart/{kind}; boundary="b"', body))
        assert ("Not shown: logo.png" in text) == note and (note or text == "Hi")


@pytest.mark.parametrize("head", ["Subject: Lunch", "Date: garbage"])
def test_an_unknown_date_is_not_shown_as_a_real_one(head):
    invented = f"{datetime.fromtimestamp(0, timezone.utc).astimezone():%b %d, %I:%M %p}"
    assert invented not in opened(head)


def test_an_old_email_does_not_look_like_this_years():
    assert "2019" in opened("Date: Thu, 26 Dec 2019 12:00:00 +0000")


# ---- 6. Done during a check ----
QUIT_EARLY = """
import re, sys, threading, time, webbrowser
import httpx, keyring
from mini_terminal import mail, setup_page
keyring.set_password = lambda *a: None
checking = threading.Event()
def slow_check(*a):
    checking.set()
    time.sleep(1)
mail.check_login = slow_check
def user(url):
    form = {"kind": "gmail", "section": "gmail-new", "email": "me@gmail.com", "password": "abcdefghijklmnop"}
    def connect():
        try:
            httpx.post(url, data=form, timeout=20)
        except httpx.HTTPError:
            pass
    threading.Thread(target=connect, daemon=True).start()
    checking.wait(10)
    page = httpx.post(url, data={"kind": "done"}, timeout=20).text
    print("PAGE", " ".join(re.sub("<[^>]+>", " ", page.split("<main>")[1].split("</main>")[0]).split()))
webbrowser.open = lambda url: threading.Thread(target=user, args=(url,)).start() or True
setup_page.run([])
"""


def test_done_does_not_silently_drop_an_account_being_checked(tmp_path):
    done = subprocess.run([sys.executable, "-c", QUIT_EARLY], capture_output=True, text=True, timeout=30,
                          cwd=Path(__file__).parent.parent, env={**os.environ, "HOME": str(tmp_path)})
    ready(done.returncode == 0 and "PAGE" in done.stdout and "Setup is closed. To start, type: " in done.stdout)
    assert config.load()["accounts"] or "me@gmail.com" in done.stdout


# ---- 7. the computer's name goes out with every email ----
class PlainSMTP(smtplib.SMTP):
    """smtplib without encryption, talking to the fake server below."""
    def __init__(self, *args, context=None, **kwargs):
        super().__init__(*args, **kwargs)


@pytest.fixture
def smtp(monkeypatch, vault):
    """A local mail server. Set `answers` to change its reply to a command; None drops the connection."""
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(10)
    heard, answers = [], {}

    def serve():
        try:
            client, _ = listener.accept()
        except OSError:
            return
        with client, client.makefile("rwb") as f:
            def say(line):
                f.write(line + b"\r\n")
                f.flush()
            say(b"220 ready")
            while line := f.readline():
                heard.append(line.decode().strip())
                verb = line.split()[0].upper()
                if verb == b"DATA" and b"DATA" not in answers:
                    say(b"354 go")
                    while (part := f.readline()) not in (b".\r\n", b""):
                        heard.append(part.decode().rstrip())
                    verb = b"BODY"
                answer = answers.get(verb, {b"EHLO": b"250-fake\r\n250 AUTH PLAIN", b"AUTH": b"235 in"}.get(verb, b"250 ok"))
                if answer is None:
                    return
                say(answer)
    threading.Thread(target=serve, daemon=True).start()
    connect = socket.create_connection
    monkeypatch.setattr(socket, "create_connection", lambda address, *a, **k: connect(listener.getsockname(), *a, **k))
    monkeypatch.setattr(smtplib, "SMTP_SSL", PlainSMTP)
    monkeypatch.setattr(socket, "getfqdn", lambda *a: "Jordans-MacBook.local")
    vault["gmail:me@gmail.com"] = PASSWORD
    yield heard, answers
    listener.close()


def test_sending_does_not_give_away_the_computers_name(smtp):
    heard, _ = smtp
    mail.send(ME, mail.build_new(ME, "sam@example.com", "hi", "hello"))
    ready("hello" in heard and any(line.lower().startswith("ehlo") for line in heard))
    assert not any("Jordans-MacBook" in line for line in heard)


# ---- 8. a place the user didn't ask for ----
@pytest.mark.parametrize("typed", ["London, ON", "London, Ontaro"])
def test_a_region_that_is_not_understood_is_not_ignored(monkeypatch, typed):
    places = [{"id": 1, "name": "London", "admin1": "England", "country": "United Kingdom", "latitude": 51.5,
               "longitude": -0.1, "population": 8_961_989},
              {"id": 2, "name": "London", "admin1": "Ontario", "country": "Canada", "latitude": 43.0,
               "longitude": -81.2, "population": 422_324}]
    monkeypatch.setattr(httpx, "get", lambda url, **k: httpx.Response(
        200, json={"results": places}, request=httpx.Request("GET", url)))
    ready(weather.find_city("London, Ontario")["lat"] == 43.0)
    try:
        found = weather.find_city(typed)
    except RuntimeError:
        return  # asking the user to be more exact is fine
    assert found["lat"] == 43.0


# ---- 9. a second calendar replaces the first ----
def test_replacing_a_calendar_is_said(monkeypatch, vault, capsys):
    monkeypatch.setattr(cal, "fetch", lambda url: b"")
    monkeypatch.setattr("builtins.input", lambda q: "personal")
    for link in ("https://example.com/first", "https://example.com/second"):
        monkeypatch.setattr("getpass.getpass", lambda q, link=link: link)
        cli.add_calendar()
    second = capsys.readouterr().out.split("Connected personal.", 1)[1].lower()
    assert "https://example.com/first" in vault.values() or "replace" in second


# ---- 10. a leftover lock blocks sign-in ----
def test_a_number_reused_by_a_chrome_helper_is_not_our_window(tmp_path, monkeypatch):
    helper = ("/Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Framework.framework/Helpers/"
              "Google Chrome Helper (Renderer).app/Contents/MacOS/Google Chrome Helper (Renderer)\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=helper))
    (tmp_path / "SingletonLock").symlink_to("Jordans-MacBook.local-4242")
    assert not browser.in_use(tmp_path)


# ---- checked and found sound ----
@pytest.mark.parametrize("answers, outcome", [
    ({}, None),
    ({b"AUTH": b"535 no"}, smtplib.SMTPAuthenticationError),
    ({b"MAIL": None}, smtplib.SMTPServerDisconnected),
    ({b"RCPT": b"550 unknown"}, smtplib.SMTPRecipientsRefused),
    ({b"DATA": None}, smtplib.SMTPServerDisconnected),
    ({b"DATA": b"554 no"}, smtplib.SMTPDataError),
    ({b"BODY": b"550 refused"}, smtplib.SMTPDataError),
    ({b"BODY": None}, mail.MaybeSent),
    ({b"BODY": b"nonsense"}, mail.MaybeSent),
    ({b"QUIT": None}, None),
], ids=["sent", "login", "from", "to", "before-data", "data-refused", "body-refused", "dropped", "nonsense", "goodbye"])
def test_send_reports_what_happened_to_the_email(smtp, answers, outcome):
    """Against a server on a real socket: an error other than MaybeSent means the email never went out."""
    heard, server = smtp
    server.update(answers)
    msg = mail.build_new(ME, "sam@example.com", "hi", "hello")
    if outcome:
        with pytest.raises(outcome) as caught:
            mail.send(ME, msg)
        assert type(caught.value) is outcome and PASSWORD not in str(caught.value)
    else:
        mail.send(ME, msg)
    assert heard.count("hello") == (b"BODY" in answers or outcome is None)
    assert [line.lower() for line in heard if line.upper().startswith("RCPT")] == ["rcpt to:<sam@example.com>"] * (
        b"AUTH" not in answers and b"MAIL" not in answers)


@pytest.mark.parametrize("reply", [b"%s NO [AUTHENTICATIONFAILED] Invalid credentials", b"%s BAD what", b"", b"* BYE",
                                   b"garbage"])
def test_a_failed_gmail_login_never_repeats_the_password(monkeypatch, reply):
    ours, theirs = socket.socketpair()
    monkeypatch.setattr(imaplib, "IMAP4_SSL", lambda *a, **k: PlainIMAP(ours))

    def serve():
        with theirs, theirs.makefile("rwb") as f:
            f.write(b"* OK ready\r\n")
            f.flush()
            while line := f.readline():
                tag = line.split()[0]
                if b"LOGIN" in line:
                    if reply:
                        f.write((reply % tag if b"%s" in reply else reply) + b"\r\n")
                        f.flush()
                    return
                f.write(b"* CAPABILITY IMAP4REV1\r\n" + tag + b" OK\r\n")
                f.flush()
    threading.Thread(target=serve, daemon=True).start()
    with pytest.raises((imaplib.IMAP4.error, OSError)) as caught:
        mail.check_login("me@gmail.com", PASSWORD)
    assert PASSWORD not in repr(caught.value)


class PlainIMAP(imaplib.IMAP4):
    def __init__(self, sock):
        self.given = sock
        super().__init__("fake")

    def _create_socket(self, timeout):
        self.given.settimeout(5)
        return self.given


@pytest.mark.parametrize("headers", [
    {"Host": "evil.example"}, {"Host": "localhost:{port}"}, {"Origin": "https://evil.example"}, {"Origin": "null"},
    {"Origin": "http://127.0.0.1:1"}])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_other_web_pages_cannot_use_setup_even_with_its_link(headers, method):
    server, url = setup_page.make_server([])
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    try:
        port = str(server.server_port)
        assert httpx.get(url).status_code == 200
        sent = {k: v.replace("{port}", port) for k, v in headers.items()}
        reply = httpx.request(method, url, headers=sent, data={"kind": "done"} if method == "POST" else None)
        assert reply.status_code == 404 and "mini terminal setup" not in reply.text
        assert httpx.get(url).status_code == 200  # still running
    finally:
        server.shutdown()
        server.server_close()
