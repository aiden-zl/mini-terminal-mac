"""Writing a new email, suggesting who to write to, and saying when the list is cut.

Every account, server and password here is fake.
"""
import smtplib

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mini_terminal import config, mail

HOME = {"label": "home", "email": "me@example.com"}
JOBS = {"label": "jobs", "email": "work@example.com"}


class Gmail:
    """A pretend IMAP server: senders per account, and a log of every command."""

    def __init__(self):
        self.senders: dict[str, list[str]] = {}
        self.log: list[tuple] = []

    def connect(self, *args, **kwargs):
        server = self

        class Box:
            def login(self, user, password):
                self.user = user
                if user not in server.senders:
                    raise mail.imaplib.IMAP4.error("bad login")

            def select(self, *args):
                return "OK", [b"1"]

            def response(self, name):
                return name, [b"7"]

            def shutdown(self):
                pass

            def uid(self, verb, *args):
                senders = server.senders[self.user]
                if verb == "SEARCH":
                    server.log.append((verb,))
                    return "OK", [" ".join(str(n) for n in range(1, len(senders) + 1)).encode()]
                uids = args[0].split(",")
                server.log.append((verb, len(uids)))
                return "OK", [(b"1 (UID %s" % n.encode(), f"From: {senders[int(n) - 1]}\r\nSubject: s\r\n"
                               f"Date: Sat, 26 Dec 2026 10:{int(n) % 60:02}:00 +0000\r\n\r\n".encode())
                              for n in uids]
        return Box()


@pytest.fixture(autouse=True)
def gmail(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("a test tried to send")
    server = Gmail()
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", server.connect)
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", blocked)
    monkeypatch.setattr(config, "secret", lambda *args: "saved")
    mail.close()
    yield server
    mail.close()


def listed(gmail, home=(), jobs=()):
    gmail.senders = {HOME["email"]: list(home), JOBS["email"]: list(jobs)}
    mails, errors = mail.inbox([HOME, JOBS])
    assert not errors
    return mails


def people(mails, typed, accounts=(HOME, JOBS)):
    return [(c.name, c.address, c.account["label"]) for c in mail.find_people(mails, typed, accounts)]


# ---- how many matched ----
@pytest.mark.parametrize("matched, notes", [
    (0, []), (1, []), (25, []), (26, ["home: newest 25 of 26"]), (100, ["home: newest 25 of 100"])])
def test_a_cut_list_says_so(gmail, matched, notes):
    mails = listed(gmail, ["s@example.com"] * matched, ["s@example.com"] * 3)
    assert len(mails) == min(matched, 25) + 3
    assert mail.cut_notes(mails) == notes


def test_each_cut_account_is_counted_separately(gmail):
    mails = listed(gmail, ["s@example.com"] * 40, ["s@example.com"] * 30)
    assert sorted(mail.cut_notes(mails)) == ["home: newest 25 of 40", "jobs: newest 25 of 30"]


def test_a_broken_account_does_not_hide_the_others_count(gmail):
    gmail.senders = {HOME["email"]: ["s@example.com"] * 40}
    mails, errors = mail.inbox([HOME, JOBS])
    assert mail.cut_notes(mails) == ["home: newest 25 of 40"] and errors == ["jobs: bad login"]


def test_counting_asks_gmail_for_nothing_more(gmail):
    gmail.senders = {HOME["email"]: ["s@example.com"] * 100}
    mail.inbox([HOME])
    assert gmail.log == [("SEARCH",), ("FETCH", 25)]


# ---- who to write to ----
SAM = "Sam Lee <sam.lee@example.com>"


@pytest.mark.parametrize("typed, found", [
    ("sam", True), ("SAM", True), ("  le ", True), ("sam lee", True), ("lee sam", True), ("sam.l", True),
    ("sam.lee@ex", True), ("example", True), ("am", False), ("ee", False), ("sam x", False), ("", False),
    (" ", False), ("\u0301", False), (".*", False),
])
def test_people_are_found_by_the_start_of_any_word(gmail, typed, found):
    mails = listed(gmail, [SAM])
    assert people(mails, typed) == ([("Sam Lee", "sam.lee@example.com", "home")] if found else [])


def test_accents_are_optional(gmail):
    mails = listed(gmail, ["José Ruiz <j@example.com>", "Jose Paz <p@example.com>"])
    assert len(people(mails, "jose")) == len(people(mails, "josé")) == len(people(mails, "jose\u0301")) == 2


def test_every_match_is_returned_newest_first_and_once(gmail):
    mails = listed(gmail, [SAM, "Sam Roe <sam@example.org>", SAM, "SAM LEE <Sam.Lee@Example.com>", "Bo <b@example.com>"])
    assert people(mails, "sam") == [("SAM LEE", "Sam.Lee@Example.com", "home"), ("Sam Roe", "sam@example.org", "home")]


def test_someone_known_to_two_accounts_is_a_choice(gmail):
    found = people(listed(gmail, [SAM], [SAM]), "sam")
    assert sorted(account for *_, account in found) == ["home", "jobs"]


def test_a_name_that_looks_like_an_address_does_not_hide_the_real_one(gmail):
    mails = listed(gmail, ['"boss@bank.com" <x@evil.example>', "bare@example.com", "nobody"])
    assert people(mails, "boss") == [("boss@bank.com", "x@evil.example", "home")]
    with pytest.raises(ValueError, match="Type one whole address"):  # an address typed is never matched to a name
        people(mails, "boss@bank")
    assert people(mails, "bare") == [("", "bare@example.com", "home")]
    assert people(mails, "nobody") == []  # it has no address to write to


def test_a_whole_address_offers_every_account_and_nobody_else(gmail):
    mails = listed(gmail, ["Sam <sam@example.com>"])
    assert people(mails, " sam@example.co ") == [("", "sam@example.co", "home"), ("", "sam@example.co", "jobs")]
    assert people([], "new@example.com", [HOME]) == [("", "new@example.com", "home")]


# ---- building it ----
BAD = ["", " ", "sam", "sam@", "@example.com", "sam@example", "sam@example..com", "sam@.example.com", "sam@example.com.",
       ".sam@example.com", "sam.@example.com", "s..m@example.com", "sam@-example.com", "sam@example-.com",
       "sam lee@example.com", "sam@example.com, bo@example.com", "sam@example.com;bo@example.com",
       "sam@example.com bo@example.com", "Sam <sam@example.com>", "sam@example.com\nBcc: x@evil.example",
       "sam@example.com\r\n\r\nhi", "sam@bo@example.com", "s\u200bam@example.com", "sam\u202e@example.com",
       "sam\x1b@example.com", "sam@example.com\x00", '"sam"@example.com', "Team: sam@example.com;", "s\ufffdm@example.com"]


@pytest.mark.parametrize("typed", BAD)
def test_a_bad_address_is_a_plain_error(typed):
    with pytest.raises(ValueError, match="Type one whole address, such as sam@example.com") as e:
        mail.build_new(HOME, typed, "Hi", "text")
    assert str(e.value).isprintable()


def test_a_bad_address_is_reported_while_looking_for_people(gmail):
    with pytest.raises(ValueError, match="Type one whole address"):
        mail.find_people(listed(gmail, [SAM]), "sam@nowhere", [HOME])


@pytest.mark.parametrize("address", ["sam@example.com", "sam+a_b-c@mail.example.co.uk", "o'brien@example.com",
                                     "josé@example.com", "sam@münchen.example", "1@2.example"])
def test_a_new_email(address):
    msg = mail.build_new(JOBS, f" {address} ", " Lunch?\n", "Thursday?\n\nMe")
    assert [a.addr_spec for a in msg["To"].addresses] == [address] and msg["From"] == JOBS["email"]
    assert msg["Subject"] == "Lunch?" and msg.get_content() == "Thursday?\n\nMe\n"
    assert msg["Message-ID"].endswith("@example.com>")
    assert {k.lower() for k in msg.keys()} == {"from", "to", "subject", "message-id", "mime-version", "content-type",
                                               "content-transfer-encoding"}


def fuzz(n):
    return settings(max_examples=n, deadline=None, database=None, derandomize=True)


@fuzz(300)
@given(st.text() | st.lists(st.sampled_from([*"sam@.,;:<>\"()\\ \r\n\0", "\u202e", "é", "example.com", "Bcc: x@y.zz"]))
       .map("".join))
def test_any_text_as_the_recipient_reaches_just_that_address_or_nobody(typed):
    try:
        msg = mail.build_new(HOME, typed, "s", "t")
    except ValueError as e:
        assert "Type one whole address" in str(e)
        return
    sent = mail._parse(msg.as_bytes(policy=msg.policy.clone(utf8=True)))
    assert [a.addr_spec for a in sent["To"].addresses] == [typed.strip()]
    assert sent["Bcc"] is None and sent["Cc"] is None


@fuzz(300)
@given(st.text(st.characters(codec="utf-8")), st.text(st.characters(codec="utf-8")))
def test_a_subject_and_text_can_never_add_a_header(subject, text):
    subject, text = subject + "\r\nBcc: x@evil.example", "Bcc: x@evil.example\r\n\r\n" + text
    sent = mail._parse(mail.build_new(HOME, "sam@example.com", subject, text).as_bytes())
    assert sent["Bcc"] is None and [a.addr_spec for a in sent["To"].addresses] == ["sam@example.com"]
    assert sorted(k.lower() for k in sent.keys()) == ["content-transfer-encoding", "content-type", "from",
                                                       "message-id", "mime-version", "subject", "to"]


# ---- sending it, with send() as it was ----
@pytest.mark.parametrize("fails", [False, True])
def test_a_new_email_is_tried_once_to_one_person(monkeypatch, fails):
    tries = []

    class SMTP:
        def __init__(self, *args, **kwargs): pass
        def getreply(self): return 250, b""
        def login(self, *args): pass
        def quit(self): pass
        def close(self): pass

        def send_message(self, msg):
            tries.append((msg["From"], msg["To"]))
            if fails:
                raise smtplib.SMTPServerDisconnected("gone")
            return {}
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", SMTP)
    msg = mail.build_new(JOBS, "sam@example.com", "Hi", "text")
    if fails:
        with pytest.raises(smtplib.SMTPServerDisconnected):
            mail.send(JOBS, msg)
    else:
        mail.send(JOBS, msg)
    assert tries == [("work@example.com", "sam@example.com")]


@pytest.mark.parametrize("sender", ["Dr. ann@example.com", "Ann Lee ann@example.com", "=?utf-8?q?ann=40example.com?= Lee"])
def test_a_made_up_address_is_never_offered(gmail, sender):
    """Python joins the words around a badly written address, or finds one inside a name."""
    gmail.senders["me@example.com"] = [sender, "Ann <ann@example.org>"]
    mails, errors = mail.inbox([HOME])
    assert not errors and len(mails) == 2
    assert {c.address for word in ("ann", "dr", "example") for c in mail.find_people(mails, word, [HOME])} == {"ann@example.org"}
