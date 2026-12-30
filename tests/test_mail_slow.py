"""Gmail on a slow connection: big emails without their files, the time limit, and accounts that come late.

Every server here is on this Mac, and every account is made up. What is shown is always compared with
Python's reading of the whole email, which is what the app did before.
"""
import imaplib
import random
import smtplib
import socket
import ssl
import subprocess
import threading
import time
from contextlib import contextmanager

import pytest
import slow_gmail

from mini_terminal import config, mail

ME = {"label": "home", "email": "me@example.com"}


@pytest.fixture
def gmail(monkeypatch):
    """Start a server for these emails. Real imaplib talks to it."""
    servers, real = [], imaplib.IMAP4

    def start(*emails, **options):
        servers.append(slow_gmail.Gmail(dict(enumerate(emails, 1)), **options))
        return servers[-1]
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL",
                        lambda host, ssl_context, timeout: real("127.0.0.1", servers[-1].port, timeout))
    monkeypatch.setattr(config, "secret", lambda *a: "saved")
    monkeypatch.setattr(mail, "PER_ACCOUNT", 1000)  # the search gives every email here
    mail.close()
    yield start
    mail.close()
    for server in servers:
        server.close()


@pytest.fixture
def small(monkeypatch):
    """Small limits, so that small emails go through everything big ones do."""
    for name, value in {"BIG": 0, "FIRST": 300, "WORTH": 8, "GAP": 120}.items():
        monkeypatch.setattr(mail, name, value)


def listed():
    mails, errors = mail.inbox([ME])
    assert not errors
    return sorted(mails, key=lambda m: int(m.uid))


def settled():
    """Wait for the last email to be marked read."""
    with mail._link(ME).lock:
        pass


def outcome(fn, *args):
    try:
        return fn(*args)
    except Exception as e:
        return type(e), str(e)


def everything_used(msg):
    """All that the app takes from an email: the page, and both parts of a reply."""
    def reply():
        made = mail.build_reply(ME, msg, "yes")
        return {k: str(v) for k, v in made.items() if k != "Message-ID"}, made.get_content()
    return mail.body_text(msg), str(msg["From"]), str(msg["To"]), outcome(reply)


def fetched_whole(server):
    return any(line.endswith("(BODY.PEEK[])") for line in server.log)


# ---- the same page and reply, with less fetched ----
def random_part(rng, depth=0):
    """One part of an email, as bytes, often odd and sometimes broken."""
    end = rng.choice([b"\r\n"] * 30 + [b"\n"])
    head, kind = [], rng.random()
    odd_case = rng.random() < .1
    if kind < .45 and depth < 4:
        name = rng.choice([b"a", b"b", b"a1", b"b(x)+?", b"000%d" % rng.randrange(10**6), b"%d" % rng.randrange(10**6)])
        sub = rng.choice([b"mixed", b"alternative", b"related", b"digest", b"report"])
        head.append(b"Content-Type: multipart/%s; boundary=%s" % (sub, name if rng.random() < .1 else b'"%s"' % name))
        body = rng.choice([b"", b"", b"This is a message in parts." + end])
        for _ in range(rng.choice([0, 1, 1, 2, 2, 3, 5])):
            body += (b"--" + name + rng.choice([b""] * 9 + [b"  ", b"x"]) + end + random_part(rng, depth + 1)
                     + (end if rng.random() < .97 else b""))
        body += rng.choice([b"--" + name + b"--" + end] * 12 + [b"", b"--" + name + end]) + rng.choice([b"", b"", b"after" + end])
    elif kind < .55 and depth < 4:
        head.append(b"Content-Type: message/rfc822")
        body = b"From: Old <old@example.com>" + end + b"Subject: Older" + end + random_part(rng, depth + 1)
        if rng.random() < .1:
            head.append(b"Content-Transfer-Encoding: base64")
    else:
        kind = rng.choice([b"text/plain", b"text/plain", b"text/html", b"text/csv", b"image/png", b"application/pdf",
                           b"application/octet-stream", b"text/calendar", b"message/delivery-status", b"nonsense"])
        charset = rng.choice([b"", b"; charset=utf-8", b"; charset=iso-8859-1", b"; charset=x-odd", b'; charset="'])
        name = rng.choice([b"", b"", b'; name="a \\"b\\".pdf"', b"; name*=utf-8''caf%C3%A9.pdf", "; name=é.pdf".encode()])
        head.append(b"Content-Type: " + kind + (charset if kind.startswith(b"text") else b"") + name)
        body = rng.choice([b"Hello", b"<p>Hi <b>you</b></p>", "café 👩‍💻".encode(), b"caf\xe9", b"--a", b"--a--", b""])
        body = (body + end) * rng.randint(1, 4)
        if rng.random() < .6:
            head.append(b"Content-Transfer-Encoding: base64")
            body = b"".join(b"SGVsbG8g" * 9 + end for _ in range(rng.randint(1, 40))) + rng.choice([b"", b"SGk=", b"!"])
    if rng.random() < .4:
        head.append(b"Content-Disposition: " + rng.choice([b"attachment", b"inline", b'attachment; filename="x y.zip"',
                                                           b"ATTACHMENT;" + end + b" filename=z.jpg", b"odd"]))
    if rng.random() < .04:
        head.insert(rng.randrange(len(head) + 1), rng.choice([b"not a header", b" folded", b"X: \xff", b":"]))
    rng.shuffle(head)
    if odd_case:
        head = [line.upper() if b"boundary" not in line else line for line in head]
    return (end.join(head) + end if rng.random() < .97 else b"") + (end if rng.random() < .98 else b"") + body


def random_email(rng):
    top = [b"From: Sam <sam@example.com>", b"To: me@example.com, Ann <ann@example.com>", b"Subject: =?utf-8?q?caf=C3=A9?=",
           b"Message-ID: <1@example.com>"]
    if rng.random() < .3:
        top.append(b"Reply-To: " + rng.choice([b"list@example.com", b"a@b.com via List <real@b.com>", b"\xe9 <x@y.com>"]))
    raw = b"\r\n".join(top) + b"\r\n" + random_part(rng)
    if rng.random() < .05:
        raw = raw[:rng.randrange(len(raw))]
    return raw


def compare(gmail, seeds, change=None):
    """Open many random emails. Gives how many were opened without fetching everything."""
    emails = [random_email(random.Random(seed)) for seed in seeds]
    server = gmail(*emails)
    items, light = listed(), 0
    assert [int(item.uid) for item in items] == list(range(1, len(emails) + 1))
    for seed, raw, item in zip(seeds, emails, items):
        if change:
            change(server, random.Random(seed))
        server.log.clear()
        got = everything_used(mail.read(item))
        assert got == everything_used(mail._parse(raw)), f"seed {seed}\n{raw!r}"
        light += not fetched_whole(server)
    settled()
    assert server.seen == [int(item.uid) for item in items]  # each marked read once
    return light


@pytest.mark.parametrize("first", range(0, 1200, 300))
def test_a_page_and_its_reply_never_depend_on_what_was_skipped(gmail, small, first):
    assert compare(gmail, range(first, first + 300)) > 20  # enough of them did skip something


def misdescribe(server, rng):
    """Gmail's description of the email is changed at random, but the email itself isn't."""
    def describe(raw):
        out = slow_gmail.structure(raw)
        for _ in range(rng.randint(1, 2)):
            how = rng.randrange(6)
            if how == 0:
                out = out.replace(b"7BIT", b"base64")
            elif how == 1:
                numbers = [m for m in slow_gmail.re.finditer(rb" (\d+)(?=[ )])", out)]
                if numbers:
                    m = rng.choice(numbers)
                    size = max(0, int(m[1]) + rng.choice([-80, -2, -1, 1, 2, 74, 80, 10**9]))
                    out = out[:m.start(1)] + b"%d" % size + out[m.end(1):]
            elif how == 2:
                out = out.replace(b'"text" "plain"', b'"image" "png"').replace(b'"text" "html"', b'"image" "png"')
            elif how == 3:
                out = out.replace(b"base64", b"7bit", 1)
            elif how == 4:
                i = rng.randrange(len(out))
                out = out[:i] + rng.choice([b")", b"(", b'"', b" ", b"NIL"]) + out[i + 1:]
                out = slow_gmail.re.sub(rb"\{\d+\}?\r\n|[\r\n]", b" ", out)
            else:
                out = rng.choice([b"NIL", b"()", b"(())", b'"x"', b'("text")', b"((()))", b"(NIL NIL)"])
        return out
    server.describe = describe


@pytest.mark.parametrize("first", range(5000, 5900, 300))
def test_a_wrong_description_never_hides_anything(gmail, small, first):
    assert compare(gmail, range(first, first + 300), misdescribe) > 5


# From wide searches: these lost something without a word before the rule against it was added.
@pytest.mark.parametrize("seed", [5824, 205275, 211065, 310617, 408405, 409463, 1005161, 1007393, 1008271])
def test_emails_that_once_lost_something(gmail, small, seed):
    compare(gmail, [seed])
    mail.close()
    compare(gmail, [seed], misdescribe)


def misanswer(server, rng):
    """The pieces themselves come back wrong: missing, in another order, too long, refused or not understood."""
    how = rng.choice(["refuse", "ignore", "reorder", "extra", "long", "not known", "no pieces"])

    def change(command, out):
        if not command.startswith("UID FETCH") or "<" not in command:
            return out
        if how == "refuse":
            return None
        if how == "ignore":
            return b""
        if how == "extra":  # news of another email, and of this one, in between
            uid = command.split()[2].encode()
            return b"* 9 FETCH (UID 999 FLAGS (\\Seen))\r\n" + out + b"* 1 FETCH (UID %s FLAGS (\\Seen))\r\n* 3 EXISTS\r\n" % uid
        if how == "long":
            return out.replace(b"BODY[]<0> {300}\r\n", b"BODY[]<0> {301}\r\n!", 1)
        if how == "no pieces":
            return slow_gmail.re.sub(rb"BODY\[\]<\d+>", b"X-ODD", out)
        return out
    server.change = change
    server.bad = "BODYSTRUCTURE" if how == "not known" else None


@pytest.mark.parametrize("first", range(9000, 9600, 300))
def test_a_wrong_answer_never_hides_anything(gmail, small, first):
    assert compare(gmail, range(first, first + 300), misanswer) > 5


def test_a_question_gmail_does_not_understand_is_asked_the_simple_way(gmail, small):
    raw = slow_gmail.with_attachments(4000)
    server = gmail(raw)
    item, = listed()
    server.bad = "BODYSTRUCTURE"
    assert everything_used(mail.read(item)) == everything_used(mail._parse(raw))
    settled()
    assert server.seen == [1] and server.log.count("LOGIN") == 2


def test_only_the_text_of_a_big_email_is_downloaded(gmail):
    raw = slow_gmail.with_attachments(5_000_000, 3)
    server = gmail(raw)
    item, = listed()
    server.sent = 0
    text = mail.body_text(mail.read(item))
    assert text == mail.body_text(mail._parse(raw))
    assert "Here they are." in text and "[Not shown: photo 0.jpg, photo 1.jpg, photo 2.jpg." in text
    assert server.sent < 100_000


@pytest.mark.xfail(strict=True, reason="what is inside a skipped file can't be known without fetching it")
def test_a_boundary_only_python_sees_in_the_middle_of_a_file(gmail):
    """Python also accepts a boundary after a bare newline. A server that doesn't gives no hint of it."""
    raw = slow_gmail.with_attachments(600_000)
    middle = raw.index(b"\r\n", 300_000) + 2
    raw = raw[:middle] + b"\n--000000000000aa\nContent-Type: text/plain\n\nHidden words\n" + raw[middle:]
    gmail(raw)
    item, = listed()
    assert "Hidden words" in mail.body_text(mail._parse(raw))
    assert mail.body_text(mail.read(item)) == mail.body_text(mail._parse(raw))


def test_files_inside_a_forwarded_email_are_not_downloaded(gmail):
    inner = slow_gmail.with_attachments(3_000_000, 2)
    raw = (b'From: Ann <ann@example.com>\r\nSubject: Fwd\r\nContent-Type: multipart/mixed; boundary="fwd"\r\n\r\n'
           b"--fwd\r\nContent-Type: text/plain\r\n\r\nSee below.\r\n"
           b"--fwd\r\nContent-Type: message/rfc822\r\n\r\n" + inner + b"\r\n--fwd--\r\n")
    server = gmail(raw)
    item, = listed()
    server.sent = 0
    assert everything_used(mail.read(item)) == everything_used(mail._parse(raw))
    assert server.sent < 100_000


def test_what_follows_the_last_boundary_gmail_mentions_is_never_dropped(gmail, small):
    """After the last boundary there can be more parts, if the server and Python divide the email differently."""
    raw = (b"From: a@example.com\r\nContent-Type: multipart/mixed; boundary=out\n\n--out\n"
           b"Content-Type: multipart/mixed; boundary=in\r\n\r\n--in\r\nContent-Type: image/png\r\n"
           b"Content-Transfer-Encoding: base64\r\n\r\n" + b"SGVsbG8g" * 200 + b"\r\n--in--\r\n--out\r\n\r\nImportant\r\n--out--\r\n")
    server = gmail(raw)
    server.describe = lambda raw: (b'(("image" "png" NIL NIL NIL "base64" 1600 NIL NIL) "mixed" ("boundary" "in") NIL NIL)')
    item, = listed()
    assert "Important" in mail.body_text(mail._parse(raw))
    assert mail.body_text(mail.read(item)) == mail.body_text(mail._parse(raw))


# ---- marked read once, and only after it has arrived ----
def test_an_email_that_fails_to_arrive_stays_unread(gmail):
    server = gmail(slow_gmail.with_attachments(1000), slow_gmail.with_attachments(600_000))
    for item in listed():
        def cut_off(command, out):
            if command.startswith("UID FETCH"):
                raise OSError
            return out
        server.change = cut_off
        with pytest.raises(imaplib.IMAP4.abort):
            mail.read(item)
        server.change = lambda command, out: None if command.startswith("UID FETCH") else out
        with pytest.raises(RuntimeError, match="Gmail refused"):
            mail.read(item)
        server.change = lambda command, out: b"" if command.startswith("UID FETCH") else out
        with pytest.raises(RuntimeError, match="no longer in the inbox"):
            mail.read(item)
        settled()
        assert server.seen == [] and not any("STORE" in line for line in server.log)


@pytest.mark.parametrize("how", ["refused", "not understood", "cut off"])
def test_an_email_that_cannot_be_marked_read_is_still_shown_and_so_is_the_next(gmail, how):
    server = gmail(slow_gmail.with_attachments(1000), slow_gmail.with_attachments(2000))
    one, two = listed()

    def change(command, out):
        if command.startswith("UID STORE"):
            server.seen.clear()  # it recorded this before asking
            if how == "cut off":
                raise OSError
            return None
        return out
    server.change = change
    server.bad = "UID STORE" if how == "not understood" else None
    assert "Here they are." in mail.body_text(mail.read(one))
    settled()
    server.change, server.bad = lambda command, out: out, None
    server.seen.clear()
    assert "Here they are." in mail.body_text(mail.read(two))
    settled()
    assert server.seen == [2]


def test_an_email_shows_before_it_is_marked_read_and_closing_then_waits_for_nothing(gmail):
    server = gmail(slow_gmail.with_attachments(1000))
    item, = listed()
    arrived, go_on = threading.Event(), threading.Event()

    def change(command, out):
        if command.startswith("UID STORE"):
            arrived.set()
            go_on.wait(30)
        return out
    server.change = change
    link = mail._link(ME)
    assert "Here they are." in mail.body_text(mail.read(item))
    assert arrived.wait(5) and link.lock.locked()
    mail.close()
    assert link.lock.locked()  # so it didn't wait for the mark, which is still being made
    go_on.set()
    until(lambda: link.box is None)  # without taking the lock: only the app's own users of it close the box after
    assert server.seen == [1]


# ---- a limit on the whole visit ----
def until(condition):
    end = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < end, "took too long"
        time.sleep(.005)


def too_slow(fn, *args):
    start = time.monotonic()
    with hurried(), pytest.raises(TimeoutError, match="Gmail is answering too slowly"):
        fn(*args)
    assert .4 < time.monotonic() - start < 10


@contextmanager
def hurried(limit=.5):
    with pytest.MonkeyPatch.context() as m:
        m.setattr(mail, "LIMIT", limit)
        m.setattr(mail, "SLOWEST", 10**9)
        yield


@pytest.mark.parametrize("tls", [False, True])
@pytest.mark.parametrize("step", ["GREETING", "LOGIN", "SELECT"])
def test_a_sign_in_that_drips_is_stopped(gmail, monkeypatch, tmp_path, step, tls):
    server = gmail(slow_gmail.with_attachments(1000), tls=certificate(monkeypatch, tmp_path) if tls else None)
    if tls:
        behind_tls(monkeypatch, server)
    server.drip = step
    server.pause = .2  # these answers are short
    too_slow(mail.check_login, "me@example.com", "x")


@pytest.mark.parametrize("tls", [False, True])
@pytest.mark.parametrize("size", [1000, 600_000])
def test_an_email_that_drips_is_stopped_and_stays_unread(gmail, monkeypatch, tmp_path, size, tls):
    server = gmail(slow_gmail.with_attachments(size), tls=certificate(monkeypatch, tmp_path) if tls else None)
    if tls:
        behind_tls(monkeypatch, server)
    item, = listed()
    server.drip = "UID FETCH"
    too_slow(mail.read, item)
    server.drip = None
    assert server.seen == []
    assert "Here they are." in mail.body_text(mail.read(item))  # the user's own second try
    settled()
    assert server.seen == [1]


def test_a_list_that_drips_is_reported_for_that_account(gmail):
    server = gmail(slow_gmail.with_attachments(1000))
    server.drip, server.pause = "UID SEARCH", .2
    with hurried():
        assert mail.inbox([ME]) == ([], [f"home: {mail.TOO_SLOW}"])


def test_a_big_email_gets_longer_than_a_small_one(gmail, monkeypatch):
    """At a slow but steady speed, a whole big email can arrive."""
    raw = slow_gmail.long_text(600_000)
    server = gmail(raw, rate=400_000)
    item, = listed()
    monkeypatch.setattr(mail, "LIMIT", 1)
    start = time.monotonic()
    assert mail.body_text(mail.read(item)) == mail.body_text(mail._parse(raw))
    assert time.monotonic() - start > 1
    monkeypatch.setattr(mail, "SLOWEST", 10**9)
    server.rate = 100_000
    with pytest.raises(TimeoutError):
        mail.read(item)


def certificate(monkeypatch, tmp_path):
    """A server certificate that the app trusts for this test only."""
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-keyout", key,
                    "-out", cert, "-subj", "/CN=imap.gmail.com", "-addext",
                    "subjectAltName=DNS:imap.gmail.com,DNS:smtp.gmail.com"], check=True, capture_output=True)
    context, real = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER), ssl.create_default_context
    context.load_cert_chain(cert, key)
    monkeypatch.setattr(mail.ssl, "create_default_context", lambda *a, **k: real(cafile=cert))
    return context


def behind_tls(monkeypatch, server):
    """The real IMAP4_SSL, as the app uses it, but always connected to this server."""
    connect = socket.create_connection
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", REAL_SSL)
    monkeypatch.setattr(socket, "create_connection",
                        lambda address, *a, **k: connect(("127.0.0.1", server.port), *a, **k))


REAL_SSL = imaplib.IMAP4_SSL


@pytest.mark.parametrize("where, error", [("greeting", TimeoutError), ("MAIL", TimeoutError),
                                          ("the message", mail.MaybeSent),
                                          ("after the message", mail.MaybeSent), ("goodbye", None)])
@pytest.mark.parametrize("tls", [False, True])
def test_sending_to_a_server_that_drips_ends_and_says_what_is_known(monkeypatch, tmp_path, where, error, tls):
    context = certificate(monkeypatch, tmp_path) if tls else None
    monkeypatch.setattr(mail, "PROBE_TIMEOUT", .5)
    listener, delivered = socket.create_server(("127.0.0.1", 0)), []

    def serve():
        conn, _ = listener.accept()
        conn = context.wrap_socket(conn, server_side=True) if tls else conn
        with conn, conn.makefile("rb") as lines:
            def say(step, data=b"250 ok\r\n"):
                if step == where:
                    for _ in range(200):
                        conn.sendall(b"2")
                        time.sleep(.02)
                conn.sendall(data)
            say("greeting", b"220 ready\r\n")
            for line in lines:
                if line.upper().startswith(b"DATA"):
                    say("DATA", b"354 go\r\n")
                    if where == "the message":  # it's never taken
                        time.sleep(6)
                        return
                    while lines.readline() != b".\r\n":
                        pass
                    delivered.append(1)
                    say("after the message")
                else:
                    say({b"MAIL": "MAIL", b"QUIT": "goodbye"}.get(line[:4].upper()))

    def quietly():
        try:
            serve()
        except OSError:
            pass
    thread = threading.Thread(target=quietly, daemon=True)
    thread.start()

    connect = socket.create_connection
    monkeypatch.setattr(socket, "create_connection",
                        lambda address, *a, **k: connect(listener.getsockname(), *a, **k))

    class Client(smtplib.SMTP_SSL if tls else smtplib.SMTP):
        def __init__(self, host, context, timeout, local_hostname):
            super().__init__(host, timeout=1.5, **({"context": context} if tls else {}))

        def login(self, *a):
            self.ehlo_or_helo_if_needed()
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", Client)
    monkeypatch.setattr(config, "secret", lambda *a: "saved")
    msg = mail.build_new(ME, "sam@example.com", "Hi", "yes\n" * (500_000 if where == "the message" else 1))
    start = time.monotonic()
    with hurried(1.5):  # long enough to reach each step on a busy Mac
        got = outcome(mail.send, ME, msg)
    assert (got and got[0]) == error and time.monotonic() - start < 5
    thread.join(5)
    listener.close()
    assert len(delivered) == (where in ("after the message", "goodbye"))


# ---- accounts that come late ----
A, B, C = ({"label": x, "email": f"{x}@example.com"} for x in "abc")


def item(account, day):
    return mail.Mail(account, str(day), "Sam", f"{account['label']}{day}", mail.datetime(2026, 1, day, tzinfo=mail.timezone.utc))


@pytest.fixture
def accounts(monkeypatch):
    """What each account gives, and a gate it waits behind."""
    gates = {x: threading.Event() for x in "abc"}
    gives = {"a": [item(A, 2), item(A, 9)], "b": [item(B, 5)], "c": [item(C, 7), item(C, 8)]}

    def one(account):
        gates[account["label"]].wait(5)
        if isinstance(gives[account["label"]], Exception):
            raise gives[account["label"]]
        return gives[account["label"]]
    monkeypatch.setattr(mail, "_list_one", one)
    yield gates, gives
    for gate in gates.values():
        gate.set()


def subjects(mails):
    return [m.subject for m in mails]


def test_late_accounts_go_below_and_nothing_listed_moves(accounts):
    gates, _ = accounts
    gates["b"].set()
    lots = mail.arriving([A, B, C], patience=0)
    mails, errors, left = next(lots)
    assert (subjects(mails), errors, left) == (["b5"], [], ["a", "c"])
    gates["c"].set()
    mails, errors, left = next(lots)
    assert (subjects(mails), errors, left) == (["b5", "c8", "c7"], [], ["a"])
    gates["a"].set()
    assert [(subjects(m), e, l) for m, e, l in lots] == [(["b5", "c8", "c7", "a9", "a2"], [], [])]


def test_accounts_that_come_almost_together_are_in_one_order(accounts):
    gates, _ = accounts
    gates["b"].set()
    threading.Timer(.1, lambda: [gate.set() for gate in gates.values()]).start()
    lots = list(mail.arriving([A, B, C], patience=5))
    assert [(subjects(m), e, l) for m, e, l in lots] == [(["a9", "c8", "c7", "b5", "a2"], [], [])]


def test_broken_and_empty_accounts_do_not_hide_or_delay_the_rest(accounts):
    gates, gives = accounts
    gives["a"], gives["b"] = RuntimeError("bad\nlogin"), []
    gates["a"].set()
    gates["b"].set()
    lots = mail.arriving([A, B, C], patience=5)  # c may even be ready before a and b on a busy Mac
    threading.Timer(.1, gates["c"].set).start()
    # Nothing to list yet, so nothing is said until something is: "No important emails" could be untrue.
    assert [(subjects(m), e, l) for m, e, l in lots] == [(["c8", "c7"], ["a: bad login"], [])]
    gives["c"] = OSError("gone")
    assert list(mail.arriving([A, B, C], patience=0)) == [([], ["a: bad login", "c: gone"], [])]
    assert list(mail.arriving([], 1)) == [([], [], [])]


def test_the_whole_inbox_is_one_order_however_late(accounts):
    gates, _ = accounts
    gates["b"].set()
    threading.Timer(.2, lambda: [gate.set() for gate in gates.values()]).start()
    assert subjects(mail.inbox([A, B, C])[0]) == ["a9", "c8", "c7", "b5", "a2"]


def test_the_app_is_shown_what_has_come_while_it_waits(accounts, monkeypatch):
    monkeypatch.setattr(mail, "PATIENCE", 0)
    gates, _ = accounts
    gates["b"].set()
    shown = []

    def show(mails, errors, left):
        shown.append((subjects(mails), errors, left))
        gates["c" if "c" in left else "a"].set()
    mails, errors = mail.inbox([A, B, C], show)
    assert shown == [(["b5"], [], ["a", "c"]), (["b5", "c8", "c7"], [], ["a"])]
    assert (subjects(mails), errors) == (["b5", "c8", "c7", "a9", "a2"], [])
