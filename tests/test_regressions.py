"""A property for each kind of bug fixed so far, so its relatives can't come back. The list is at the end.

Everything is fake: no account, server, Keychain or browser is used. PROPERTY_SEARCH works as in
test_properties.py, which already covers many of these bugs and isn't repeated here.
"""
import base64
import io
import itertools
import json
import os
import re
import shutil
import smtplib
import socket
import stat
import sys
import tempfile
import threading
import webbrowser
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import calendar_rows
import httpx
import keyring
import pytest
from hypothesis import assume, given
from hypothesis import strategies as st
from keyring.errors import KeyringError, PasswordDeleteError

from mini_terminal import browser, cal, chat, cli, config, instagram, mail, setup_page, text, weather
from mini_terminal.app import Command
from mini_terminal.discord_dm import NOTES, Discord, _same
from mini_terminal.dm import Chat, NotSent, NotSignedIn, StoppedBeforeSend
from test_properties import ZONES, exists, local_zone, simulated, tricky, tries, unsafe

ME = {"label": "home", "email": "me@example.com"}
TODAY = date(2026, 12, 26)


@pytest.fixture(autouse=True)
def nothing_real(monkeypatch):
    """No test here can reach a real account, site, browser or the Keychain, unless it supplies a fake."""
    def blocked(*a, **k):
        raise AssertionError("a test tried to use something real")
    for module, name in ((mail.imaplib, "IMAP4_SSL"), (mail.smtplib, "SMTP_SSL"), (httpx, "get"), (browser, "login"),
                         (browser.subprocess, "run"), (webbrowser, "open"), (keyring, "get_password"),
                         (keyring, "set_password"), (keyring, "delete_password")):
        monkeypatch.setattr(module, name, blocked)


@contextmanager
def new_mac():
    """An empty settings folder and Keychain. Gives the Keychain's contents."""
    vault = {}

    def delete(service, name):
        if name not in vault:
            raise PasswordDeleteError("not found")
        del vault[name]
    with (tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, MINI_TERMINAL_HOME=f"{folder}/settings"),
          patch.object(keyring, "get_password", lambda s, n: vault.get(n)),
          patch.object(keyring, "set_password", lambda s, n, v: vault.__setitem__(n, v)),
          patch.object(keyring, "delete_password", delete)):
        yield vault


def mt(*args, typed=(), hidden=""):
    """Run a shell command. Gives what it printed and whether it reported success."""
    answers, out = iter(typed), io.StringIO()
    with (patch("builtins.input", lambda *a: next(answers)), patch("getpass.getpass", lambda *a: hidden),
          patch.object(sys, "argv", ["mt", *args]), redirect_stdout(out), redirect_stderr(out)):
        try:
            cli.main()
        except SystemExit as e:
            return f"{out.getvalue()}{e.code}", False
    return out.getvalue(), True


# ---- Gmail: listing ----
def imap(replies=None, logins=None):
    class Box:
        def __init__(self, *a, **k): pass
        def login(self, user, password): (logins if logins is not None else []).append(password)
        def select(self, *a): return "OK", [b"1"]
        def shutdown(self): pass
        def uid(self, command, *a): return replies[command]
    return patch.object(mail.imaplib, "IMAP4_SSL", Box)


def listing(*headers):
    out = []
    for i, h in enumerate(headers, 1):
        out += [(b"%d (UID %d BODY[HEADER] {9}" % (i, i), h + b"\r\n\r\n"), b")"]
    return {"SEARCH": ("OK", [b" ".join(b"%d" % i for i in range(1, len(headers) + 1))]), "FETCH": ("OK", out)}


@contextmanager
def signed_in():
    mail.close()
    with (patch.object(config, "secret", lambda kind, name: "saved"),
          patch.object(mail, "_trusted", lambda: None)):  # slow; test_mail_security.py checks it
        try:
            yield
        finally:
            mail.close()


@tries(100)
@given(st.sampled_from(["SEARCH", "FETCH"]), st.sampled_from(["NO", "BAD"]), st.one_of(st.none(), st.binary(max_size=30)))
def test_a_refusal_by_gmail_is_never_an_empty_inbox_or_a_missing_email(step, status, reason):
    with signed_in(), imap(listing(b"From: s@example.com") | {step: (status, [reason])}):
        mails, errors = mail.inbox([ME])
    assert not mails and len(errors) == 1 and errors[0].startswith("home: Gmail refused") and not unsafe(errors[0])
    with signed_in(), imap({"FETCH": (status, [reason])}), pytest.raises(RuntimeError, match="Gmail refused"):
        mail.read(mail.Mail(ME, "1", "", "", None))


# Pieces that Python's email parser has stumbled over, put together in any order.
pieces = st.lists(st.sampled_from([
    b"Sam", b" ", b",", b";", b":", b"<", b">", b"@", b'"', b"[", b"]", b"(", b")", b"\\", b"=", b"*0*", b"; a", b"\xff",
    b"\xc3\xa9", b"\x00", b"\x1b", b"=?utf-8?q?", b"?=", b"=0D=0A", b"=?utf-8?q?a=0D=0AB?=", b"=?x?b?!?=", b"=20",
    b"s@example.com", b"<s@example.com>", b"\r\n ", b"text/plain", b"charset", b"+99999999999999",
    b"Fri, 25 Dec 2026 10:00:00 "]), max_size=7).map(b"".join)


@tries(400)
@given(st.lists(st.tuples(pieces, pieces, pieces, pieces), min_size=1, max_size=4))
def test_a_malformed_email_hides_neither_itself_nor_the_others(emails):
    rows = [b"From: %s\r\nSubject: %s\r\nDate: %s\r\nContent-Type: %s" % e for e in emails]
    with signed_in(), imap(listing(*rows, b"From: Good <good@example.com>\r\nSubject: good")):
        mails, errors = mail.inbox([ME])
    assert not errors and {m.uid for m in mails} == {str(i) for i in range(1, len(rows) + 2)}
    assert ("Good", "good") in {(m.sender, m.subject) for m in mails}
    for m in mails:
        assert m.sender.strip() and m.subject.strip() and not unsafe(m.sender + m.subject)


@tries(200)
@given(st.one_of(st.integers(1, 9999), st.sampled_from([1, 9999])), st.sampled_from(["01 Jan", "31 Dec"]),
       st.integers(0, 23), st.integers(-23, 23), st.sampled_from(ZONES))
def test_any_date_can_be_shown_in_local_time(year, day, hour, offset, here):
    stamp = f"{day} {year:04} {hour:02}:30:00 {'-' if offset < 0 else '+'}{abs(offset):02}00"
    with local_zone(here):
        when = mail._date(mail._parse(f"Date: {stamp}\r\n\r\n".encode()))
        f"{when.astimezone():%a %b %d, %I:%M %p}"
        if 1000 < year < 9999:
            assert when.astimezone(timezone(timedelta(hours=offset))).hour == hour


# ---- Gmail: reading ----
leaf = st.sampled_from(["plain", "html", "blank", "image", "pdf", "attached text"])
tree = st.recursive(leaf, lambda inner: st.tuples(st.sampled_from(["mixed", "alternative", "related"]),
                                                  st.lists(inner, min_size=1, max_size=4)), max_leaves=8)


def build_email(node, count):
    """The email as bytes, and the words that must be shown, in order."""
    n = next(count)
    if isinstance(node, tuple):
        kind, inner = node
        parts = [build_email(x, count) for x in inner]
        raw = (b"Content-Type: multipart/%s; boundary=b%d\r\n\r\n" % (kind.encode(), n)
               + b"".join(b"--b%d\r\n%s\r\n" % (n, p[0]) for p in parts) + b"--b%d--" % n)
        words = [p[1] for p in parts]
        if kind == "alternative":  # one version only: plain text if it says anything, else the first that does
            order = sorted(range(len(inner)), key=lambda i: inner[i] not in ("plain", "blank"))
            return raw, next((words[i] for i in order if words[i]), [])
        return raw, sum(words, [])
    word = f"word{n}x"
    head, body, shown = {
        "plain": ("text/plain", word, [word]), "html": ("text/html", f"<p>{word}</p>", [word]),
        "blank": ("text/plain", " \n", []), "image": ("image/png\r\nContent-Disposition: inline", word, []),
        "pdf": ("application/pdf\r\nContent-Disposition: attachment; filename=a.pdf", word, []),
        "attached text": ("text/plain\r\nContent-Disposition: attachment", word, [])}[node]
    return f"Content-Type: {head}\r\n\r\n{body}".encode(), shown


@tries(250)
@given(tree)
def test_every_section_of_an_email_is_shown_once(node):
    raw, expected = build_email(node, itertools.count())
    shown = mail.body_text(mail._parse(raw))
    assert re.findall(r"word\d+x", shown) == expected
    assert expected or shown.partition("\n\n[Not shown: ")[0] == "(no text in this email)"


@tries(200)
@given(st.text("aé ñ€’“–x", min_size=1).filter(lambda t: t.strip() == t),
       st.sampled_from([("iso-8859-1", "cp1252"), ("windows-1252", "cp1252"), ("us-ascii", "utf-8"), (None, "utf-8"),
                        ("utf-8", "utf-8"), ("x-unknown", "utf-8"), ('"a\x00b"', "utf-8")]))
def test_a_wrong_or_missing_charset_does_not_garble_the_text(words, charset):
    claimed, real = charset
    kind = "Content-Type: text/plain" + (f"; charset={claimed}" if claimed else "")
    assert mail.body_text(mail._parse(f"{kind}\r\n\r\n".encode() + words.encode(real))) == words


# ---- Gmail: one connection reused ----
class Inbox:
    """Two emails, numbered 5 and 6. Renumbering swaps them. `trouble` strikes the next step of that kind."""

    def __init__(self):
        self.validity, self.trouble, self.fetches = 7, None, []

    def email(self, uid):
        return f"email {(int(uid) + self.validity) % 2}"

    def box(self, *a, **k):
        world = self

        class Box:
            sock = SimpleNamespace(settimeout=lambda s: None)
            late = validity = None

            def login(self, *a): pass
            def shutdown(self): pass

            def struck(self, step):
                if world.trouble == step:
                    world.trouble = None
                    return True

            def select(self, name):
                if self.validity and self.struck("drop while idle"):
                    raise mail.imaplib.IMAP4.abort("gone")
                self.validity = world.validity
                return "OK", [b"2"]

            def response(self, name):
                return name, [b"%d" % self.validity]

            def uid(self, command, *args):
                if command == "SEARCH":
                    return "OK", [b"5 6"]
                if command == "STORE":
                    return "OK", [None]
                if args[0] == "5,6":
                    return "OK", [(b"1 (UID %d {9}" % u, f"From: a@b.c\r\nSubject: {world.email(u)}\r\n\r\n".encode())
                                  for u in (5, 6)]
                world.fetches.append((self.validity, args[0]))
                answer = "OK", [(b"1 (UID", f"\r\n{world.email(args[0])}".encode())]
                if self.struck("drop while fetching"):
                    self.late = answer
                    raise TimeoutError("too slow")
                answer, self.late = self.late or answer, None  # an answer that came too late is read next
                return answer
        return Box()


def test_a_reused_connection_opens_the_right_email_once_in_every_order():
    """Exhaustive: every order of 4 of these 7 steps after listing the inbox."""
    steps = ["list", "read 0", "read 1", "renumber", "close", "drop while idle", "drop while fetching"]
    opened = 0
    with signed_in():
        for order in itertools.product(steps, repeat=4):
            world = Inbox()
            with patch.object(mail.imaplib, "IMAP4_SSL", world.box):
                mails = mail.inbox([ME])[0]
                for step in order:
                    if step == "list":
                        mails, errors = mail.inbox([ME])
                        assert len(mails) == 2 and not errors, order  # listing always starts afresh
                    elif step == "renumber":
                        world.validity += 1
                    elif step == "close":
                        mail.close()
                    elif step.startswith("read"):
                        item, before = mails[int(step[-1])], len(world.fetches)
                        try:
                            got = mail.body_text(mail.read(item))
                        except (TimeoutError, RuntimeError):
                            pass
                        else:
                            assert got == item.subject, order
                            opened += 1
                        done = world.fetches[before:]
                        assert len(done) <= 1 and all(d == (int(item.validity), item.uid) for d in done), order
                    else:
                        world.trouble = step
                mail.close()
    assert opened > 1000


# ---- Gmail: replying ----
def encoded(value, how):
    if how == "b":
        return f"=?utf-8?b?{base64.b64encode(value.encode()).decode()}?="
    return "=?utf-8?q?" + "".join(c if c.isalnum() and c.isascii() else "".join(f"={b:02X}" for b in c.encode())
                                  for c in value) + "?="


def hostile(*more):
    return st.builds(encoded, st.lists(st.sampled_from([
        "x", "\r\n", "\n", "\r", "\x0b", "\u2028", "Bcc: evil@example.com", "To: evil@example.com", " ",
        "<evil@example.com>", ",", "\x1b", *more]), min_size=1, max_size=6).map("".join), st.sampled_from("qb"))


@tries(300)
@given(hostile("é"), hostile("é"), hostile(), hostile())  # é in the last two is the next test's
def test_no_header_of_an_email_can_add_to_the_reply(name, subject, message_id, references):
    raw = (f"From: {name} <s@example.com>\r\nSubject: {subject}\r\nMessage-ID: {message_id}\r\n"
           f"References: {references}\r\n\r\nhi")
    reply = mail._parse(mail.build_reply(ME, mail._parse(raw.encode()), "yes").as_bytes())
    assert [a.addr_spec for a in reply["To"].addresses] == ["s@example.com"] and not unsafe(str(reply["To"]))
    allowed = {"From", "To", "Subject", "Message-ID", "In-Reply-To", "References", "Content-Type", "MIME-Version",
               "Content-Transfer-Encoding"}
    assert set(reply.keys()) <= allowed and len(reply.keys()) == len(set(reply.keys()))


@pytest.mark.parametrize("header", ["Message-ID: <é@example.com>", "Message-ID: <a@b.c>\r\nReferences: <é@example.com>"])
def test_an_email_whose_id_has_an_accent_can_be_answered(header):
    raw = f"From: s@example.com\r\n{header}\r\n\r\nhi"
    try:
        mail.build_reply(ME, mail._parse(raw.encode()), "yes").as_bytes()  # what sending does first
    except UnicodeEncodeError as e:
        raise AssertionError("the reply can never be sent") from e


@tries(150)
@given(st.lists(st.booleans(), min_size=14, max_size=14), st.lists(st.sampled_from(["ann", "bob", "ME", "me"]), max_size=3),
       st.lists(st.sampled_from(["ann", "bob", "Me"]), min_size=1, max_size=3))
def test_my_address_is_mine_in_any_capitals(capitals, reply_to, to):
    mine = "".join(c.upper() if up else c for c, up in zip(ME["email"], capitals))
    raw = f"From: Me <{mine}>\r\nTo: {', '.join(f'{p}@example.com' for p in to)}\r\n"
    if reply_to:
        raw += f"Reply-To: {', '.join(f'{p}@example.com' for p in reply_to)}\r\n"
    reply = mail.build_reply(ME, mail._parse(f"{raw}\r\nhi".encode()), "yes")
    others = [[f"{p}@example.com" for p in group if p.lower() != "me"] for group in (reply_to, to)]
    assert [a.addr_spec for a in reply["To"].addresses] == (others[0] or others[1] or [mine])


class Smtp(smtplib.SMTP):
    """Records the real recipients of everything handed over."""
    sent = []

    def __init__(self, *a, **k):
        self.esmtp_features = {"smtputf8": ""}

    def ehlo_or_helo_if_needed(self): pass
    def login(self, *a): pass
    def docmd(self, *a): return 221, b"bye"
    def close(self): pass

    def sendmail(self, sender, to, data, *a):
        self.sent.append(to)
        return {}


@tries(400)
@given(pieces, st.booleans())
def test_a_reply_goes_only_to_the_addresses_shown_or_is_refused(sender, and_an_address):
    original = mail._parse(b"From: " + sender + (b" <s@example.com>" if and_an_address else b"") + b"\r\n\r\nhi")
    try:
        reply = mail.build_reply(ME, original, "yes")
    except RuntimeError as e:
        assert "no address" in str(e)
        return
    Smtp.sent.clear()
    with patch.object(mail.smtplib, "SMTP_SSL", Smtp), signed_in():
        mail.send(ME, reply)
    shown = [a.addr_spec for a in reply["To"].addresses]
    assert Smtp.sent == [shown] and shown and not unsafe(str(reply["To"]))
    assert all(re.fullmatch(r"[^@\s]+@[\w.-]+", a) and a.isprintable() for a in shown)


# ---- text ----
def test_every_kind_of_space_keeps_words_apart():
    """Exhaustive over Unicode."""
    spaces = [c for c in map(chr, range(sys.maxunicode + 1)) if c.isspace() or len(f"a{c}b".splitlines()) > 1]
    assert len(spaces) > 25
    for c in spaces:
        assert text.one_line(f"a{c}b") == "a b" and len(text.clean(f"a{c}b")) >= 3, repr(c)
    for c in ("\r", "\r\n", "\v", "\f", "\x85", "\u2028", "\u2029"):
        assert text.clean(f"a{c}b") == "a\nb", repr(c)


wide = st.characters(min_codepoint=0x590, categories=["Lo", "So"], exclude_characters="\u115f\u1160\u3164\uffa0\u2800")


@tries(200)
@given(st.lists(wide, min_size=2, max_size=5), st.sampled_from("\u200c\u200d"))
def test_joined_letters_and_emoji_stay_joined(parts, joiner):
    assert text.one_line(joiner.join(parts)) == joiner.join(parts)


@tries(200)
@given(st.text("ab \u200c\u200d\u200b\u2060é", max_size=10))
def test_hidden_characters_cannot_make_two_names_look_alike(name):
    assert text.one_line(name) == " ".join(re.sub("[\u200b-\u200d\u2060]", "", name).split())


# ---- settings ----
json_like = st.recursive(st.one_of(st.none(), st.integers(), st.text(max_size=3)), lambda x: st.one_of(
    st.lists(x, max_size=2), st.dictionaries(st.sampled_from(["label", "email", "name"]), x, max_size=3)), max_leaves=6)
almost_settings = st.dictionaries(st.sampled_from(["accounts", "calendars", "city", "extra"]), json_like, max_size=4)


@tries(300)
@given(st.one_of(st.binary(max_size=20), json_like.map(lambda x: json.dumps(x).encode()),
                 st.tuples(almost_settings, st.sampled_from([None, None, 5, 20])).map(
                     lambda x: json.dumps(x[0]).encode()[:x[1]])))
def test_any_settings_file_is_used_or_explained_and_never_changed(raw):
    with new_mac():
        config.path().parent.mkdir()
        config.path().write_bytes(raw)
        try:
            cfg = config.load()
        except RuntimeError as e:
            assert "damaged" in str(e) and str(config.path()) in str(e)
        else:
            assert cfg.items() >= json.loads(raw).items() and cfg["city"] in (None, json.loads(raw).get("city"))
            assert all({"label", "email"} <= a.keys() for a in cfg["accounts"])
            assert all("label" in c for c in cfg["calendars"])
        assert config.path().read_bytes() == raw


@pytest.mark.parametrize("cfg", [{"city": {"lat": 1}}, {"accounts": [{"label": "a", "email": 5}]}])
def test_settings_with_the_wrong_kind_of_value_are_explained(cfg):
    with new_mac():
        config.save(cfg)
        for command in (["status"], ["disconnect", "gmail", "me@example.com"]):
            try:
                mt(*command)
            except (AttributeError, KeyError) as e:
                raise AssertionError("the user sees a crash report") from e


def test_a_save_that_stops_anywhere_keeps_the_old_settings():
    """Exhaustive: writing fails after each possible number of characters, and then replacing fails."""
    old, new = {"city": None, "accounts": [ME], "calendars": []}, {"city": None, "accounts": [], "calendars": []}
    real, size = os.fdopen, len(json.dumps(new, indent=2))

    class Full:
        def __init__(self, f, room): self.f, self.room = f, room
        def __enter__(self): return self
        def __exit__(self, *a): self.f.close()

        def write(self, data):
            self.f.write(data[:self.room])
            self.f.flush()
            raise OSError("disk full")

    def refuse(*a):
        raise OSError("not allowed")
    with new_mac():
        config.save(old)
        for room in range(size + 1):
            with patch.object(os, "fdopen", lambda *a, **k: Full(real(*a, **k), room)), pytest.raises(OSError):
                config.save(new)
            assert config.load() == old and os.listdir(config.path().parent) == ["config.json"]
        with patch.object(os, "replace", refuse), pytest.raises(OSError):
            config.save(new)
        assert config.load() == old and os.listdir(config.path().parent) == ["config.json"]


def test_settings_are_private_whatever_the_mac_allows_by_default():
    """Exhaustive over the 64 default permissions that leave the owner's alone, for new and existing files."""
    old = os.umask(0)
    try:
        for umask in range(0o100):
            os.umask(umask)
            with new_mac():
                for before in (None, 0o644):
                    if before:
                        config.path().chmod(before)
                    config.save({"accounts": [ME]})
                    assert stat.S_IMODE(config.path().stat().st_mode) == 0o600
                    assert stat.S_IMODE(config.path().parent.stat().st_mode) == 0o700
    finally:
        os.umask(old)


# ---- connecting and disconnecting accounts ----
spelling = st.sampled_from(["me@example.com", "Me@Example.com", "ME@EXAMPLE.COM", "ann@example.com", "Ann@example.com"])
actions = st.lists(st.tuples(st.sampled_from(["mt add-gmail", "setup page", "mt disconnect"]), spelling), max_size=7)


@tries(150)
@given(actions)
def test_an_address_is_one_account_with_one_password_in_any_capitals(steps):
    with new_mac() as vault, patch.object(mail, "check_login", lambda *a: None):
        latest = {}  # address in small letters: the password it should have
        page = setup_page.Setup([])
        for n, (action, address) in enumerate(steps):
            password = f"{n:a>16}"
            if action == "mt add-gmail":
                assert mt("add-gmail", typed=[address, "x"], hidden=password)[1]
            elif action == "setup page":
                page.submit({"kind": "gmail", "section": "gmail-new", "email": address, "password": password})
            else:
                mt("disconnect", "gmail", address, typed=["y"])
                latest.pop(address.lower(), None)
                password = None
            if password:
                latest[address.lower()] = password
            saved = [a["email"] for a in config.load()["accounts"]]
            assert sorted(a.lower() for a in saved) == sorted(latest)
            assert vault == {f"gmail:{a}": latest[a.lower()] for a in saved}


@tries(100)
@given(st.text("a \t\u00a0", max_size=4), st.booleans())
def test_the_password_checked_is_the_one_typed(typed, accepted):
    """An empty one used to be replaced by the saved one, and then saved over it."""
    given_to_google = []

    def login(self, user, password):
        given_to_google.append(password)
        if not accepted:
            raise mail.imaplib.IMAP4.error("no")
    with new_mac() as vault, imap() as Box, patch.object(mail, "_trusted", lambda: None):
        Box.login = login
        vault["gmail:me@example.com"] = "saved"
        _, worked = mt("add-gmail", typed=["me@example.com", "x"], hidden=typed)
        wanted = "".join(typed.split())
        assert given_to_google == [wanted] and worked == accepted
        assert vault["gmail:me@example.com"] == (wanted if accepted else "saved")


@tries(120)
@given(st.sampled_from(["add-gmail", "add-calendar"]), st.sampled_from(["damaged settings", "keychain", "google"]), tricky)
def test_a_failed_connection_is_explained_and_saves_nothing(command, trouble, words):
    def refuse(*a):
        raise (KeyringError if trouble == "keychain" else RuntimeError)(words)
    works = lambda *a: b""  # noqa: E731
    with new_mac() as vault, patch.object(mail, "check_login", refuse if trouble == "google" else works), \
            patch.object(cal, "fetch", refuse if trouble == "google" else works):
        if trouble == "damaged settings":
            config.path().parent.mkdir()
            config.path().write_text("{")
        if trouble == "keychain":
            keyring.set_password = refuse  # undone by new_mac
        typed = ["me@example.com", "x"] if command == "add-gmail" else ["x"]
        said, worked = mt(command, typed=typed, hidden="https://example.com/TOKEN")
        assert not worked and "Connected" not in said and "TOKEN" not in said and not unsafe(said)
        assert not vault and (trouble == "damaged settings" or not config.path().exists())


@pytest.mark.parametrize("command, typed", [("add-gmail", ["me@example.com", "x"]), ("add-calendar", ["x"])])
def test_settings_that_cannot_be_saved_leave_no_secret_behind(command, typed):
    def refuse(cfg):
        raise PermissionError("no")
    with new_mac() as vault, patch.object(mail, "check_login", lambda *a: None), \
            patch.object(cal, "fetch", lambda url: b""), patch.object(config, "save", refuse):
        try:
            crashed = mt(command, typed=typed, hidden="https://example.com/TOKEN") is None
        except PermissionError:
            crashed = True
        assert not vault and not crashed


def test_a_failed_save_puts_the_old_password_back():
    def refuse(cfg):
        raise PermissionError(13, "Permission denied")
    with new_mac():
        config.connect("gmail", ME, "old")
        with patch.object(config, "save", refuse), pytest.raises(RuntimeError, match="Nothing was changed"):
            config.connect("gmail", {**ME, "email": ME["email"].upper()}, "new")
        assert config.secret("gmail", ME["email"]) == "old" and config.load()["accounts"] == [ME]


links = st.builds("{}{}://{}TOKEN{}".format, st.sampled_from(["", " ", "x "]), st.sampled_from(["https", "HTTPS", "webcal"]),
                  st.text("a/ .\x1b", max_size=5), st.text("a/ .", max_size=5))


@tries(120)
@given(links)
def test_a_secret_link_used_as_a_name_is_never_shown(link):
    with new_mac() as vault, patch.object(cal, "fetch", lambda url: b""):
        said = mt("add-calendar", typed=[link], hidden="https://example.com/x")[0]
        page = setup_page.Setup([])
        page.submit({"kind": "calendar", "label": link, "url": "https://example.com/x"})
        assert not vault and "TOKEN" not in said + page.page()
        said = mt("disconnect", "calendar", link)[0]
        config.save({"calendars": [{"label": " ".join(link.split())}]})  # as an old version could have
        said += mt("status")[0] + mt("disconnect", "calendar", link, typed=["n"])[0]
        assert "TOKEN" not in said and not unsafe(said)


@pytest.mark.parametrize("where", ["calendar", "setup page"])
def test_a_link_already_saved_as_a_name_is_hidden_everywhere(where):
    with new_mac():
        config.save({"calendars": [{"label": "https://example.com/TOKEN"}]})
        shown = setup_page.Setup([]).page() if where == "setup page" else cal.agenda(config.load()["calendars"], TODAY)
    assert "TOKEN" not in shown


# ---- mt install ----
def test_install_makes_mt_work_or_changes_nothing():
    """Exhaustive: every order of up to 3 of these 8 kinds of folder on PATH."""
    kinds = ["good", "good 2", "missing", "no entry", "read only", "shared", "venv", "other mt"]
    done = 0
    for order in itertools.chain.from_iterable(itertools.permutations(kinds, n) for n in range(4)):
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            launcher = home / "app" / "bin" / "mt"
            launcher.parent.mkdir(parents=True)
            launcher.write_text("#!/bin/sh\n")
            launcher.chmod(0o755)
            folders = [home / kind / "bin" for kind in order]
            for kind, folder in zip(order, folders):
                if kind != "missing":
                    folder.mkdir(parents=True)
                if kind == "venv":
                    (folder.parent / "pyvenv.cfg").touch()
                if kind == "other mt":
                    shutil.copy(launcher, folder / "mt")
                if kind in MODES:
                    (folder.parent if kind == "no entry" else folder).chmod(MODES[kind])
            path = os.pathsep.join(map(str, folders))
            before = set(home.rglob("*"))
            try:
                with patch.dict(os.environ, PATH=path, HOME=str(home)), patch.object(
                        sys, "executable", str(launcher.parent / "python")):
                    said, worked = mt("install")
                    runs = shutil.which("mt")
            finally:
                added = set(home.rglob("*")) - before
                for kind, folder in zip(order, folders):
                    if kind in MODES:
                        (folder.parent if kind == "no entry" else folder).chmod(0o755)
            assert worked == ("Done" in said), order
            if worked:
                assert os.path.samefile(runs, launcher) and added == {Path(runs)}, order
                assert Path(runs).parent.parent.name.startswith("good"), order  # not a folder others can write to
                done += 1
            else:
                assert not added, order
                assert "good" not in order or order.index("other mt") < order.index("good"), order
    assert done > 100


MODES = {"no entry": 0, "read only": 0o555, "shared": 0o777}


# ---- calendar ----
def ics(*events, before=()):
    return "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:x", *before, *events, "END:VCALENDAR", ""]).encode()


def event(title, *lines, uid=None):
    return "\r\n".join(["BEGIN:VEVENT", f"UID:{uid or title}", f"SUMMARY:{title}", *lines, "END:VEVENT"])


GOOD = [["DTSTART:20261226T180000", "DTEND:20261226T190000"], ["DTSTART;VALUE=DATE:20261227"],
        ["DTSTART:20261201T093000", "DTEND:20261201T100000", "RRULE:FREQ=DAILY"],
        ["DTSTART:20261201T093000Z", "DURATION:PT1H", "RRULE:FREQ=WEEKLY;BYDAY=SA", "EXDATE:20261219T093000Z"]]
damage = st.sampled_from(["broken", "", "20261399T990000", "FREQ=SOMETIMES", "FREQ=DAILY;UNTIL=x", "99999999", "\x00"])


@tries(200)
@given(st.lists(st.sampled_from(GOOD), max_size=3), st.sampled_from(GOOD), st.data())
def test_a_broken_event_is_counted_and_changes_no_other(good, bad, data):
    events = [event(f"Good {i}", *lines) for i, lines in enumerate(good)]
    alone, none = calendar_rows.read_events(ics(*events), "c", TODAY)
    lines = list(bad)
    how = data.draw(st.sampled_from(["value", "extra", "nested", "no end", "reminder"]))
    if how == "value":
        i = data.draw(st.integers(0, len(lines) - 1))
        lines[i] = f"{lines[i].partition(':')[0]}:{data.draw(damage)}"
        assume(not lines[i].startswith("RRULE") or "FREQ" in lines[i])  # the next test's
    elif how == "extra":
        name = data.draw(st.sampled_from(["RRULE", "EXDATE", "RDATE", "RECURRENCE-ID", "DTSTART", "DTEND", "DURATION"]))
        lines.append(f"{name}:{data.draw(damage)}")
    elif how == "nested":
        lines.append("BEGIN:X-PART")
    elif how == "reminder":
        lines += ["BEGIN:VALARM", f"TRIGGER:{data.draw(damage)}", "END:VALARM"]
    broken = event("Bad", *lines)
    if how == "no end":
        broken = broken.removesuffix("\r\nEND:VEVENT")
    events.insert(data.draw(st.integers(0, len(events))), broken)
    rows, skipped = calendar_rows.read_events(ics(*events), "c", TODAY)
    assert not none and sorted(r for r in rows if r[3] != "Bad") == sorted(alone)
    shown = any(r[3] == "Bad" for r in rows)
    if how == "reminder":
        assert shown and not skipped
    else:
        assert skipped == (not shown)  # it never just vanishes


def test_an_unreadable_repeat_rule_is_counted():
    """The library treats it as not repeating, so it would be missing from later days without a word."""
    rows, skipped = calendar_rows.read_events(ics(event("Bad", *GOOD[2][:2], "RRULE:broken")), "c", TODAY)
    assert rows or skipped


@tries(100)
@given(st.lists(damage, min_size=1, max_size=3))
def test_broken_changes_do_not_hide_the_repeating_event(changes):
    daily = event("Daily", *GOOD[2], uid="1")
    changes = [event("Bad", f"DTSTART:{c}", "RECURRENCE-ID:20261227T093000", uid="1") for c in changes]
    rows, skipped = calendar_rows.read_events(ics(daily, *changes), "c", TODAY)
    assert [r[3] for r in rows] == ["Daily", "Daily"] and skipped == len(changes)


def test_a_calendar_cut_off_anywhere_is_never_a_short_agenda():
    """Exhaustive: every place this file can be cut. Inside its last line, every event is already complete."""
    whole = ics(event("A", *GOOD[0]), event("B", *GOOD[2]))
    last, agenda = whole.rindex(b"END:VCALENDAR"), calendar_rows.read_events(whole, "c", TODAY)
    assert len(agenda[0]) == 3
    for cut in range(whole.index(b"\n") + 1, len(whole)):
        try:
            assert calendar_rows.read_events(whole[:cut], "c", TODAY) == agenda and cut > last, cut
        except ValueError:
            assert cut < len(whole) - 2, cut


@tries(150)
@given(st.sampled_from(ZONES), st.sampled_from(ZONES), st.integers(-96, 191), st.integers(1, 40),
       st.sampled_from([date(2026, 3, 8), date(2026, 11, 1), date(2026, 12, 31)]))
def test_times_without_a_zone_are_in_the_calendars_own(here, its_own, offset, length, today):
    start = datetime.combine(today, datetime.min.time(), ZoneInfo(its_own)) + timedelta(minutes=15 * offset)
    end = start + timedelta(minutes=15 * length)
    assume(exists(start) and exists(end))
    raw = ics(event("E", f"DTSTART:{start:%Y%m%dT%H%M%S}", f"DTEND:{end:%Y%m%dT%H%M%S}"), before=[f"X-WR-TIMEZONE:{its_own}"])
    with local_zone(here) as local:
        begins = start.astimezone(local)
        found = [r for r in calendar_rows.events(raw, "c", today) if r[1] >= 0 and not r[2].startswith("Until")]
    expected = begins.date() in (today, today + timedelta(days=1))
    since_midnight = (begins.timestamp() - datetime.combine(begins.date(), datetime.min.time(), local).timestamp()) // 60
    assert [(r[0], r[1], r[2][:8]) for r in found] == ([(begins.date(), since_midnight, f"{begins:%I:%M %p}")] if expected else [])


@tries(200)
@given(st.sampled_from([httpx.InvalidURL, httpx.ConnectTimeout, httpx.UnsupportedProtocol, ValueError, OSError, UnicodeError,
                        RuntimeError, None]), st.integers(200, 599), st.binary(max_size=10), st.sampled_from(["mt", "page"]))
def test_no_failure_shows_the_secret_link(error, status, body, where):
    link = "https://calendar.google.com/calendar/ical/me/private-TOKEN/basic.ics"

    def get(url, **k):
        if error:
            raise error(f"trouble with {link}")
        return httpx.Response(status, content=body + link.encode(), request=httpx.Request("GET", url))
    with new_mac() as vault, patch.object(httpx, "get", get):
        if where == "page":
            page = setup_page.Setup([])
            page.submit({"kind": "calendar", "label": "c", "url": link})
            shown = page.page()
            assert "return a calendar" in shown and not vault
        else:
            vault["calendar:c"] = link
            shown = cal.agenda([{"label": "c"}], TODAY) + mt("add-calendar", typed=["c"], hidden=link)[0]
            assert "! c: " in shown and "Nothing was saved" in shown
    assert "TOKEN" not in shown


# ---- weather ----
number = st.one_of(st.none(), st.integers(-60, 130), st.floats(-60, 130), st.just(-0.4))


@tries(200)
@given(st.lists(st.tuples(number, st.one_of(st.none(), st.integers(0, 100)), st.one_of(st.none(), st.integers(0, 120)),
                          number), max_size=5), number, number, st.one_of(st.none(), st.integers(0, 120)))
def test_weather_is_shown_whatever_is_missing(hours, now, feels, sky):
    data = {"current": {"temperature_2m": now, "apparent_temperature": feels, "weather_code": sky},
            "hourly": {"time": [f"2026-12-26T{h:02}:00" for h in range(len(hours))]} | {
                name: [h[i] for h in hours] for i, name in enumerate(
                    ["temperature_2m", "precipitation_probability", "weather_code", "wind_speed_10m"])}}
    lines = weather.render({"name": "X"}, data).split("\n")
    assert len(lines) == 5 + len(hours) and not any("None" in x or "nan" in x or "-0°" in x for x in lines)
    known = [round(h[0]) for h in hours if h[0] is not None]
    low, high = (min(known), max(known)) if known else ("-", "-")
    assert f"low {low}°F, high {high}°F" in lines[2]
    for line, hour in zip(lines[5:], hours):
        assert line.split()[3] == ("-°" if hour[0] is None else f"{round(hour[0])}°")


def cities(*hits):
    return patch.object(httpx, "get", lambda link, **k: httpx.Response(200, request=httpx.Request("GET", link), json={
        "results": [{"name": "Springfield", "latitude": i, "longitude": 0, "country": "United States"} | h
                    for i, h in enumerate(hits)]}))


def test_every_state_abbreviation_finds_its_state():
    """Exhaustive."""
    states = {short: full.title() for short, full in weather.STATES.items() if short not in ("us", "usa")}
    assert len(states) == len(set(states.values())) == 51
    assert all(re.match(f"{short[0]}.*{short[1]}", full, re.I) for short, full in states.items())
    with cities(*({"admin1": full} for full in states.values())):
        for short, full in states.items():
            for typed in (f"Springfield, {short}", f"springfield,{short.upper()} , USA", f"Springfield, {full}"):
                assert [c["name"] for c in weather.find_cities(typed)] == [f"Springfield, {full}, United States"]


@tries(200)
@given(st.lists(st.tuples(st.sampled_from(["Springfield", "Springfield", "Springfield Lakes"]),
                          st.sampled_from([None, 0, 100, 499, 500, 501, 3000])), min_size=1, max_size=5))
def test_the_city_command_never_guesses(places):
    exact = [(i, people or 0) for i, (name, people) in enumerate(places) if name == "Springfield"]
    fits = sorted(exact or [(i, people or 0) for i, (_, people) in enumerate(places)], key=lambda x: -x[1])
    clear = len(fits) == 1 or fits[0][1] > 5 * fits[1][1]
    with cities(*({"name": n, "population": p, "admin1": f"State {i}"} for i, (n, p) in enumerate(places))):
        try:
            found = weather.find_city(" springfield ")
        except RuntimeError as e:
            assert not clear and f"{len(fits)} places" in str(e)
        else:
            assert clear and found["lat"] == fits[0][0]


@tries(150)
@given(tricky, tricky, tricky)
def test_a_place_name_is_always_safe_to_show(name, state, country):
    with cities({"name": name, "admin1": state, "country": country}):
        for found in (weather.find_cities("x")[0], weather.find_city("x")):
            assert not unsafe(found["name"]) and "\n" not in found["name"]


# ---- the setup page ----
class Tags(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.found = []
        self.feed(page)

    def handle_starttag(self, tag, attributes):
        self.found.append((tag, [k for k, v in attributes]))


markup = st.lists(st.sampled_from(["<b>", "'", '"', ">", "</section>", "<script>", "&lt;", " x=", "a", "\x1b", "\n", "&"]),
                  min_size=1, max_size=5).map("".join)


@tries(100)
@given(markup, markup, markup)
def test_nothing_typed_or_received_becomes_part_of_the_page(name, city, address):
    def page(name, city, address):
        with new_mac(), cities({"name": city, "admin1": "A"}, {"name": city, "admin1": "B"}):
            config.save({"accounts": [{"label": name, "email": address}], "calendars": [{"label": name}],
                         "city": {"name": city, "lat": 1, "lon": 2}})
            setup = setup_page.Setup([])
            for form in ({"kind": "gmail", "section": name, "email": address, "label": name, "password": name},
                         {"kind": "gmail", "section": "gmail-new", "email": "a@b.co", "label": f"x{name}", "password": "b" * 16},
                         {"kind": "calendar", "label": f"x{name}", "url": name}, {"kind": "city", "city": f"x{city}"}):
                with patch.object(mail, "check_login", side_effect=mail.imaplib.IMAP4.error(name)):
                    setup.submit(form)
            first = Tags(setup.page()).found
            with cities(), patch.object(cal, "fetch", lambda url: b""):  # results that repeat what was typed
                setup.submit({"kind": "city", "city": f"x{city}"})
                setup.submit({"kind": "calendar", "label": f"x{name}", "url": "https://example.com"})
            return first, Tags(setup.page()).found
    assert page(name, city, address) == page("a", "a", "a")


@tries(200)
@given(st.one_of(st.sampled_from(["a@gmail.com", "a.b+c@example.edu"]),
                 st.lists(st.sampled_from(["a", "@", "gmail", ".com", "\r\n", "A1 DELETE INBOX", " ", "ä", '"', "\x00", "."]),
                          max_size=6).map("".join)),
       st.one_of(st.just("abcd efgh ijkl mnop"), st.text("aZ9 ä-\n", max_size=20)))
def test_google_is_only_ever_sent_an_address_and_an_app_password(address, password):
    asked = []
    with new_mac(), patch.object(mail, "check_login", lambda *a: asked.append(a)):
        page = setup_page.Setup([])
        page.submit({"kind": "gmail", "section": "gmail-new", "email": address, "password": password})
        saved = [a["email"] for a in config.load()["accounts"]]
    assert saved == [a for a, _ in asked]
    if address in ("a@gmail.com", "a.b+c@example.edu") and password == "abcd efgh ijkl mnop":
        assert asked == [(address, "abcdefghijklmnop")]
    for given_address, given_password in asked:
        assert given_address.isascii() and given_address.isprintable() and " " not in given_address
        assert len(given_password) == 16 and given_password.isascii() and given_password.isalnum()


@tries(100)
@given(st.sampled_from([OSError, mail.imaplib.IMAP4.abort, mail.imaplib.IMAP4.error, RuntimeError, ValueError, KeyringError]),
       st.booleans())
def test_no_failure_shows_the_app_password_or_saves_it(error, while_saving):
    password = "qwertyuiopasdfgh"

    def fail(*a):
        raise error(f"trouble with {password}")
    with new_mac() as vault, patch.object(mail, "check_login", (lambda *a: None) if while_saving else fail):
        if while_saving:
            keyring.set_password = fail  # undone by new_mac
        page = setup_page.Setup(["me@example.com"])
        page.submit({"kind": "gmail", "section": "gmail-me@example.com", "email": "me@example.com", "password": password})
        shown = page.page()
        assert not vault and not config.load()["accounts"]
    assert password not in shown and 'role="alert"' in shown and "✓" not in shown
    offline = not while_saving and issubclass(error, (OSError, mail.imaplib.IMAP4.abort))
    refused = not while_saving and error is mail.imaplib.IMAP4.error
    assert ("reach Google" in shown, "accept that app password" in shown) == (offline, refused)


def test_no_malformed_request_gets_more_than_an_error(capfd):
    server, link = setup_page.make_server([])
    parts = urlsplit(link)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    @tries(120)
    @given(st.sampled_from(["GET", "POST"]),
           st.one_of(st.just(["REAL"]), st.lists(st.sampled_from(["REAL", "/", "http://[", "]", "%", "é", "?", "#"]),
                                                 min_size=1, max_size=3)),
           st.one_of(st.none(), st.sampled_from(["", "abc", "-5", "²", "0", "30000", "9" * 5000, "+3", "1_0"])))
    def check(method, path, length):
        path = "".join(path).replace("REAL", parts.path)
        assume(f"/{path.lstrip('/')}" != parts.path or method == "POST")
        head = f"{method} {path} HTTP/1.0\r\nHost: {parts.netloc}\r\n"
        if length is not None:
            head += f"Content-Length: {length}\r\n"
        with socket.create_connection((parts.hostname, parts.port), timeout=5) as s:
            s.sendall(f"{head}\r\n".encode())
            s.shutdown(socket.SHUT_WR)
            reply = s.makefile("rb").read()
        assert re.match(rb"HTTP/1.0 4\d\d ", reply), reply[:80]
    try:
        check()
    finally:
        server.shutdown()
        server.server_close()
    assert capfd.readouterr().err == ""


# ---- chats ----
@tries(300)
@given(st.lists(st.sampled_from(["one", "two", " ", "\n", "\r\n", "\r", "\u2028", "\x0b", "\x85", "\x1c"]), max_size=7).map("".join))
def test_a_paste_goes_in_whole_or_not_at_all(pasted):
    said, box = [], []
    stub = SimpleNamespace(refuse=said.append, selection=(0, 0), replace=lambda x, *a: box.append(x))
    Command.paste(stub, pasted)
    if box:
        assert not said and len(box[0].splitlines()) == 1 and box[0].split() == pasted.split()
    else:
        assert not pasted.strip() or (len(said) == 1 and "Not pasted" in said[0])
    assert bool(box) == (len([x for x in pasted.splitlines() if x.strip()]) == 1)


STEPS = {
    "write, enter": lambda s: (s.new_text(), s.enter()),
    "write": lambda s: s.new_text(),
    "type, enter": lambda s: (s.more_text(), s.enter()),
    "enter": lambda s: s.enter(),
    "back": lambda s: s.app.action_back(),
    "open 1": lambda s: isinstance(s.seen(), tuple) or s.line("open 1"),
    "open 2": lambda s: isinstance(s.seen(), tuple) or s.line("open 2"),
    "close": lambda s: s.app.go_home(),
    "open discord": lambda s: isinstance(s.seen(), tuple) or s.line("open discord"),
    "site works": lambda s: s.one_job("discord"),
    "site refuses": lambda s: s.one_job("discord", "refused"),
    "site fails": lambda s: s.one_job("discord", "lost"),
    "site wants a login": lambda s: s.one_job("discord", "login"),
    "result arrives": lambda s: s.deliver(),
    "login, then close": lambda s: (s.one_job("discord", "login"), s.app.go_home()),  # before the app has heard
}


@tries(500)
@given(st.lists(st.sampled_from([*STEPS, "write, enter", "write, enter", "back", "site refuses", "result arrives"]), max_size=20))
def test_unsent_text_is_never_lost_and_the_site_never_stays_on_a_chat(steps):
    """Text is safe if it was sent, is on its way, waits in a chat's input, or was shown to the user."""
    with simulated() as sim:
        sites, delivered, notices, told, logins = [], set(), [], [], []

        class Site(chat.load):
            def __init__(self, name):
                super().__init__(name)
                sites.append(self)

            def send(self, item, line):
                if sim.outcome == "refused":
                    raise NotSent("draft")
                super().send(item, line)
                delivered.add(line)

            def leave(self):
                self.must(self not in logins, "used the site after it asked for a login")
                self.current = None

            def result(self, value):
                self.must(self not in logins, "used the site after it asked for a login")
                if sim.outcome == "login":
                    logins.append(self)
                return super().result(value)

        def finish():
            while sim.workers["discord"].jobs or sim.results:
                sim.one_job("discord")
                sim.deliver()
        show, say, deliver = sim.app.show, sim.app.say, sim.deliver

        def heard():
            error, before = sim.results[0].error if sim.results else None, len(told) + len(notices)
            deliver()
            if isinstance(error, NotSignedIn) and not isinstance(error, StoppedBeforeSend):
                assert len(told) + len(notices) > before, "nobody was told to sign in"
        sim.deliver = heard
        with (patch.object(chat, "load", Site), patch.object(sim.app, "notify", lambda text, **k: notices.append(text)),
              patch.object(sim.app, "show", lambda *a: (told.append(a[1]), show(*a))),
              patch.object(sim.app, "say", lambda x: (told.append(x), say(x)))):
            sim.line("open discord")
            finish()
            sim.line("1")
            finish()
            replaced = set()
            for step in steps:
                if step.startswith("write"):  # "type" uses keys instead, so the app must keep what they replace
                    replaced.add(sim.app.query_one("#command").value)  # the user typed over it
                STEPS[step](sim)
            finish()
            written = {line for place, line in sim.typed if isinstance(place, tuple) and line.startswith("text")}
            app = sim.app
            kept = {app.query_one("#command").value, *app.unsent.values(), *sum(app.unconfirmed.values(), []),
                    *sum(app.not_sent.values(), [])}
            for line in written - replaced:
                assert any(re.search(rf"{line}(?!\d)", x) for x in {*delivered, *kept, *notices}), line
            assert not sim.broken, sim.broken
            for site in sites[-1:]:
                seen = sim.seen()
                shown = seen[1] if isinstance(seen, tuple) and not app.problem else None  # it may have failed to open
                assert site.current == shown, "still on a chat the user left, or that failed to open"


# ---- Discord ----
class Nothing:
    def filter(self, **k): return self
    def count(self): return 0


def discord_page(rows, me, direct):
    d = Discord("http://127.0.0.1:9")
    d._page = SimpleNamespace(url="http://127.0.0.1:9/channels/@me/5", get_by_role=lambda *a, **k: Nothing(),
                              evaluate=lambda *a: {"rows": rows, "avatar": "", "panel": me})
    if direct:
        d._direct.add("5")
    return d._read(Chat("5", "Sam"))


discord_rows = st.lists(st.tuples(st.sampled_from(["Sam", "Jamie", "Kim", "notice"]),
                                  st.sampled_from(["sent", "sending", "failed"]), st.booleans(), st.booleans()), max_size=7)


@tries(300)
@given(discord_rows, st.sampled_from(["Jamie", "Old name"]), st.booleans(), st.booleans())
def test_each_discord_row_is_shown_with_its_own_sender_and_state(made, panel, direct, nameless):
    """Only the first message of a run names its author. The panel may give the user's name wrongly."""
    if direct:
        made = [r for r in made if r[0] != "Kim"]
    rows, before, unknown = [], None, False
    for n, (who, state, words, media) in enumerate(made, 1):
        notice = who == "notice"
        rows.append({"id": f"chat-messages-5-{n}", "author": "" if notice or who == before else who, "hasBody": not notice,
                     "text": f"hi {n}" if words else "", "media": media, "whole": f"Sam called {n}", "when": "",
                     "sending": state == "sending", "failed": state == "failed"})
        if nameless and n > 1 and made[n - 2][0] == "notice" and not notice:
            rows[-1]["author"], unknown = "", True  # it may not be by whoever wrote before the notice
        before = None if notice else who
    if unknown:
        with pytest.raises(RuntimeError, match="no author"):
            discord_page(rows, panel, direct)
        return
    found = discord_page(rows, panel, direct)
    assert len(found) == len(made)
    people = {who for who, *_ in made}
    for n, ((who, state, words, media), row) in enumerate(zip(made, found), 1):
        m = row.message
        if who == "notice":
            assert (m.sender, m.text, m.mine) == ("Discord", f"Sam called {n}", False)
            continue
        assert m.sender == who and m.mine == (direct and who == panel and "Sam" in people)
        assert row.state == state and (NOTES[state] in m.text) and (f"hi {n}" in m.text) == words
        assert ("[media]" in m.text) == media and m.text
        assert all(note not in m.text for s, note in NOTES.items() if s != state and note)


plain_words = st.text("abcdefghijklmn", min_size=1, max_size=4)


@tries(400)
@given(st.lists(st.tuples(plain_words, st.sampled_from([" - ", "'", " (", ") ", " > ", " ~ ", "*", "_", " = ", "|", " # "])),
                min_size=2, max_size=4), st.data())
def test_a_symbol_does_not_excuse_missing_letters(parts, data):
    typed = "".join(w + s for w, s in parts)
    letters = [i for i, c in enumerate(typed) if c.isalnum()]
    gone = data.draw(st.sets(st.sampled_from(letters), min_size=1))
    assert _same(typed, typed) and not _same(typed, "".join(c for i, c in enumerate(typed) if i not in gone))


# ---- Instagram ----
@tries(300)
@given(st.lists(st.tuples(st.sampled_from([[], [], ["Sam sent"], ["You sent"], ["Sam replied to you"], ["odd"],
                                           ["Sam sent", "You sent"]]),
                          st.sampled_from(["", "hi"]), st.sampled_from(["", "Monday"]),
                          st.sampled_from(["", "Seen", "Failed to send", "Sending"])), max_size=5))
def test_an_instagram_message_is_shown_or_the_chat_refused(rows):
    page = {"messages": [dict(zip(("heads", "body", "date", "rest"), r), mine=r[0] == ["You sent"]) for r in rows]}
    messages = [r for r in rows if not (r[2] and not r[0] and not r[1])]  # the others only separate days
    clear = all(len(r[0]) == 1 and r[0] != ["odd"] for r in messages)
    try:
        found = instagram.Instagram()._messages(page)
    except RuntimeError as e:
        assert not clear and "without a clear sender" in str(e)
        return
    assert clear and len(found) == len(messages)
    for (heads, body, _, rest), m in zip(messages, found):
        assert m.sender == heads[0].split()[0] and m.mine == (m.sender == "You") and body in m.text and m.text
        assert ("[not delivered]" in m.text) == (m.mine and rest in ("Failed to send", "Sending"))


# ---- every bug fixed so far ----
# Found in the git log, the work log, the first review, INVARIANTS.md and the tests. P: a property in test_properties.py.
# R: a property above. E: examples only, because a property would add nothing, for the reason given.
#
# Gmail
#   Any server was accepted as Gmail            E test_mail_security.py: one setting, on or off
#   Refused listing looked like an empty inbox, a refused email like a missing one
#                                                R test_a_refusal_by_gmail_is_never_an_empty_inbox_or_a_missing_email
#   One malformed email hid the account; blank senders
#                                                R test_a_malformed_email_hides_neither_itself_nor_the_others
#   Extreme dates couldn't be shown              R test_any_date_can_be_shown_in_local_time
#   Text after a picture, or beside a blank part, was missing
#                                                R test_every_section_of_an_email_is_shown_once
#   Wrong or missing charsets garbled text       R test_a_wrong_or_missing_charset_does_not_garble_the_text
#   Replies to the wrong person                  P test_reply_goes_to_exactly_the_right_people and
#                                                  test_a_senders_name_never_becomes_the_recipient
#                                                R test_my_address_is_mine_in_any_capitals and
#                                                  test_a_reply_goes_only_to_the_addresses_shown_or_is_refused
#   Hostile headers broke or added to a reply    R test_no_header_of_an_email_can_add_to_the_reply
#   Long Message-IDs broke threading             P test_reply_keeps_the_whole_thread. Python 3.14.6 no longer has
#                                                  the bug, so neither it nor the example can fail there
#   Failed goodbye, partial refusal, or a drop midway misreported; the old code only knew "sent" and "not sent"
#                                                E test_speed.py: every point of failure is already listed
#   The draft was kept or dropped wrongly after those
#                                                E test_app.py: one case for each of the four results
#   No inbox version from Gmail stopped listing  E test_services.py: its fake Gmail never gives one
#   Wrong, repeated or mixed-up email when a kept connection drops or Gmail renumbers (found while adding it)
#                                                R test_a_reused_connection_opens_the_right_email_once_in_every_order
# Text
#   Escape codes and reordering characters       P test_clean_on_every_character
#   Words joined when an odd space was dropped   R test_every_kind_of_space_keeps_words_apart
#   Joined emoji and Persian were split          R test_joined_letters_and_emoji_stay_joined
#   Hidden joiners made names look alike         R test_hidden_characters_cannot_make_two_names_look_alike
# Settings and accounts
#   Damaged settings crashed or were lost        R test_any_settings_file_is_used_or_explained_and_never_changed
#   An interrupted save destroyed them           R test_a_save_that_stops_anywhere_keeps_the_old_settings
#   Others on this Mac could read them           R test_settings_are_private_whatever_the_mac_allows_by_default
#   Same account twice, or a password left behind
#                                                R test_an_address_is_one_account_with_one_password_in_any_capitals
#   Empty password replaced the saved one        R test_the_password_checked_is_the_one_typed
#   Secrets saved before a failure; tracebacks   R test_a_failed_connection_is_explained_and_saves_nothing
#   Links used as names were saved or shown      R test_a_secret_link_used_as_a_name_is_never_shown
#   Address without "@" accepted                 E test_services.py: one condition
#   Install stopped at a folder it can't enter   R test_install_makes_mt_work_or_changes_nothing. Python 3.14 ignores
#                                                  such folders itself, so only older versions can fail for this one
# Calendar
#   Events on the wrong day or missing; past midnight; all day; clock changes
#                                                P test_timed_events_match_a_simple_model, test_every_short_all_day_event
#   One broken event hid the rest, or vanished uncounted
#                                                R test_a_broken_event_is_counted_and_changes_no_other and
#                                                  test_broken_changes_do_not_hide_the_repeating_event
#   Unfinished file or event                     R test_a_calendar_cut_off_anywhere_is_never_a_short_agenda
#   The calendar's own time zone was ignored     R test_times_without_a_zone_are_in_the_calendars_own
#   The private link appeared in errors          R test_no_failure_shows_the_secret_link
#   Skipping distant events changed the agenda   E test_speed.py: already a search over 400 random calendars
# Weather
#   Missing values crashed it                    R test_weather_is_shown_whatever_is_missing
#   City names with escape codes                 R test_a_place_name_is_always_safe_to_show
#   The wrong one of several cities was chosen   R test_the_city_command_never_guesses
#   State abbreviations found nothing            R test_every_state_abbreviation_finds_its_state
# Setup page
#   Text from others became part of the page     R test_nothing_typed_or_received_becomes_part_of_the_page
#   Bad addresses and normal passwords went to Google
#                                                R test_google_is_only_ever_sent_an_address_and_an_app_password
#   Errors quoted the password; a dropped connection was called a refusal
#                                                R test_no_failure_shows_the_app_password_or_saves_it
#   Malformed requests crashed a thread          R test_no_malformed_request_gets_more_than_an_error
#   Bursts of connections were reset, accounts saved at once were lost, two sign-in windows opened
#                                                E test_setup_page.py: depends on threads, which a search can't steer
#   A problem showed on the wrong card; the browser offered to save secrets; hints looked like text; wording
#                                                E test_setup_page.py: fixed layout and words
# Chats
#   Sent twice, to the wrong chat or as a command; polling or late results after leaving
#                                                P TestSending, test_every_short_sequence_from_an_open_chat
#   Part of a paste was sent                     R test_a_paste_goes_in_whole_or_not_at_all
#   Unsent text was lost; a chat left open on the site marked messages seen
#                                                R test_unsent_text_is_never_lost_and_the_site_never_stays_on_a_chat
#   A sign-in request was missed after leaving, or the site was used after it
#                                                R the same test
#   "Not sent" and "may have been sent" were confused; a closed window; quitting while sending; far-down chats
#                                                E test_dms.py, test_dm_app.py, test_discord.py: need a real page or
#                                                  thread, and each way of failing is listed
#   Real Discord labels were refused             P test_discord_label_gives_back_the_name
#   Someone else shown as You on Discord         P test_discord_direct_chat_never_mixes_up_the_two_people
#   Failed messages looked sent; notices looked like messages; wrong names in groups
#                                                R test_each_discord_row_is_shown_with_its_own_sender_and_state
#   A different message counted as confirmation  P test_same_accepts_markdown_and_rejects_other_words
#                                                R test_a_symbol_does_not_excuse_missing_letters
#   Instagram dropped messages without a sender, or hid that they failed
#                                                R test_an_instagram_message_is_shown_or_the_chat_refused
#   A chat named You was opened on Instagram     E test_instagram.py: a single name
#
# Can these fail? On 2026-12-27, 84 bugs were put back one at a time in throwaway copies, at least one for every
# property. 83 made their property fail; without a break, all passed. The one missed is the install folder above.
