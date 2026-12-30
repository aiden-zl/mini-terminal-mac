"""Defects found reviewing the services. Every account, server and Keychain here is fake."""
import io
import os
import smtplib
import stat
import sys
import time
from datetime import date

import calendar_rows
import httpx
import keyring
import pytest
from keyring.errors import KeyringError

from mini_terminal import cal, cli, config, mail, text, weather

ME = {"label": "home", "email": "me@example.com"}
TODAY = date(2026, 12, 26)
LA = "America/Los_Angeles"


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    """Nothing in this file may reach the network, the real settings or the real Keychain."""
    def blocked(*a, **k):
        raise AssertionError("a test tried to use a real service")
    saved = {}
    monkeypatch.setenv("MINI_TERMINAL_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(keyring, "get_password", lambda s, n: saved.get(n))
    monkeypatch.setattr(keyring, "set_password", lambda s, n, v: saved.__setitem__(n, v))
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", blocked)
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", blocked)
    monkeypatch.setattr(httpx, "get", blocked)
    return saved


@pytest.fixture
def zone(monkeypatch):
    def use(name):
        monkeypatch.setenv("TZ", name)
        time.tzset()
    yield use
    monkeypatch.undo()
    time.tzset()


# ---- mail: IMAP ----
def fake_imap(monkeypatch, replies, password="saved"):
    class Box:
        def __init__(self, *a, **k): pass
        def login(self, user, given):
            if given != password:
                raise mail.imaplib.IMAP4.error("Invalid credentials")
        def select(self, *a): return "OK", [b"1"]
        def logout(self): pass
        def uid(self, cmd, *args): return replies[cmd]
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", Box)
    keyring.set_password("", "gmail:me@example.com", "saved")


def rows(*headers):
    out = []
    for i, h in enumerate(headers, 1):
        out += [(b"%d (UID %d BODY[HEADER] {9}" % (i, i), h + b"\r\n\r\n"), b")"]
    return "OK", out


@pytest.mark.parametrize("replies", [
    {"SEARCH": ("NO", [b"Search unavailable"]), "FETCH": ("OK", [None])},
    {"SEARCH": ("OK", [b"1"]), "FETCH": ("NO", [b"Search unavailable"])},
])
def test_refused_listing_is_an_error_not_an_empty_inbox(monkeypatch, replies):
    fake_imap(monkeypatch, replies)
    assert mail.inbox([ME]) == ([], ["home: Gmail refused: Search unavailable"])


def test_refused_read_gives_gmails_reason(monkeypatch):
    fake_imap(monkeypatch, {"FETCH": ("NO", [b"Try later"])})
    item = mail.Mail(ME, "1", "", "", None)
    with pytest.raises(RuntimeError, match="Try later"):
        mail.read(item)


@pytest.mark.parametrize("bad", [
    b"From: =?utf-8?q?a=0D=0AB?= <bad@example.com>\r\nSubject: bad",
    b"From: bad@example.com\r\nSubject: bad\r\nDate: Fri, 25 Dec 2026 10:00:00 +99999999999999",
    b"From: bad@example.com\r\nSubject: bad\r\nContent-Type: text/plain; a*0*",
])
def test_one_malformed_email_does_not_hide_the_account(monkeypatch, bad):
    good = b"From: Sam <sam@example.com>\r\nSubject: good"
    fake_imap(monkeypatch, {"SEARCH": ("OK", [b"1 2"]), "FETCH": rows(bad, good)})
    mails, errors = mail.inbox([ME])
    assert not errors and {(m.sender, m.subject) for m in mails} == {
        ("bad@example.com", "bad"), ("Sam", "good")}


def test_malformed_headers_stay_readable_everywhere():
    msg = mail._parse(b"From: =?utf-8?q?a=0D=0AB?= <a@example.com>\r\nTo: =?utf-8?q?=0D=0A?= <b@example.com>\r\n\r\nhi")
    assert "a@example.com" in str(msg["From"]) and "b@example.com" in str(msg["To"])


def test_unparseable_sender_is_never_blank(monkeypatch):
    fake_imap(monkeypatch, {"SEARCH": ("OK", [b"1 2 3"]), "FETCH": rows(
        b"From: [Foo] Bar <s@example.com>", b"From: mailer daemon", b"Subject: x")})
    assert [m.sender for m in mail.inbox([ME])[0]] == ["s@example.com", '"mailer daemon"', "(unknown sender)"]


@pytest.mark.parametrize("when", ["Fri, 31 Dec 9999 23:59:00 -1200", "Fri, 31 Dec 9999 23:59:00 +0000"])
@pytest.mark.parametrize("tz", [LA, "Asia/Tokyo"])
def test_absurd_date_can_still_be_shown_in_local_time(zone, tz, when):
    zone(tz)
    mail._date(mail._parse(f"Date: {when}\r\n\r\n".encode())).astimezone()


def test_one_broken_account_keeps_the_others(monkeypatch):
    fake_imap(monkeypatch, {"SEARCH": ("OK", [b"1"]), "FETCH": rows(b"From: s@example.com")})
    mails, errors = mail.inbox([ME, {"label": "jobs", "email": "other@example.com"}])
    assert len(mails) == 1 and errors[0].startswith("jobs: No saved gmail login")


# ---- mail: bodies ----
def body(raw):
    return mail.body_text(mail._parse(raw))


def multipart(kind, *parts):
    return (f"Content-Type: multipart/{kind}; boundary=b\r\n\r\n".encode()
            + b"".join(b"--b\r\n" + p + b"\r\n" for p in parts) + b"--b--")


PLAIN, HTML = b"Content-Type: text/plain\r\n\r\n", b"Content-Type: text/html\r\n\r\n"
IMAGE = b"Content-Type: image/png\r\nContent-Disposition: inline\r\n\r\nx"
PDF = b"Content-Type: application/pdf\r\nContent-Disposition: attachment; filename=a.pdf\r\n\r\nx"


def test_text_after_an_inline_image_is_shown():
    assert body(multipart("mixed", PLAIN + b"before", IMAGE, PLAIN + b"after")) == "before\n\nafter\n\n[Not shown: a picture. Open it in Gmail.]"


def test_blank_plain_part_falls_back_to_html():
    assert body(multipart("alternative", PLAIN + b" ", HTML + b"<p>hello")) == "hello"


def test_body_choices_that_already_worked():
    assert body(multipart("alternative", PLAIN + b"plain", HTML + b"<p>html")) == "plain"
    assert body(multipart("mixed", PDF)) == "(no text in this email)\n\n[Not shown: a.pdf. Open it in Gmail.]"
    assert body(multipart("mixed", PLAIN + b"see file", PLAIN[:-2]
                          + b"Content-Disposition: attachment\r\n\r\nsecret notes")) == "see file\n\n[Not shown: an attachment. Open it in Gmail.]"


@pytest.mark.parametrize("header, data, expected", [
    ('text/plain; charset="a\x00b"', b"cafe", "cafe"),
    ("text/plain; charset=x-unknown", b"cafe", "cafe"),
    ("text/plain", "café".encode(), "café"),
    ("text/plain; charset=us-ascii", "café".encode(), "café"),
    ("text/plain; charset=iso-8859-1", b"don\x92t", "don\u2019t"),
])
def test_wrong_or_missing_charsets(header, data, expected):
    assert body(f"Content-Type: {header}\r\n\r\n".encode() + data) == expected


# ---- mail: replies ----
def reply(headers, account=ME):
    return mail.build_reply(account, mail._parse(headers + b"\r\n\r\nhi"), "yes")


def recipients(msg):
    return [a.addr_spec for a in msg["To"].addresses]


@pytest.mark.parametrize("headers, expected", [
    (b"From: s@example.com\r\nReply-To: a@example.com, b@example.com", ["a@example.com", "b@example.com"]),
    (b"From: s@example.com\r\nReply-To: Team: a@example.com, b@example.com;", ["a@example.com", "b@example.com"]),
    (b"From: s@example.com\r\nReply-To: nobody", ["s@example.com"]),
    # An unquoted address in the name must not become the recipient.
    (b"From: boss@example.com <s@example.com>", ["s@example.com"]),
    (b"From: boss@example.com via List <s@example.com>", ["s@example.com"]),
    (b"From: O'Neil @ Work <s@example.com>", ["s@example.com"]),
    (b"From: Lee, Sam <s@example.com>", ["s@example.com"]),
    (b"From: [Foo] Bar <s@example.com>", ["s@example.com"]),
    (b"From: \"boss@example.com, x\" <s@example.com>", ["s@example.com"]),
    (b"From: =?utf-8?q?=3Cboss=40example=2Ecom=3E=2C?= <s@example.com>", ["s@example.com"]),
    # Mail I sent goes back to the people I sent it to.
    (b"From: Me <ME@example.com>\r\nTo: Bob <b@example.com>, me@example.com, c@example.com",
     ["b@example.com", "c@example.com"]),
    (b"From: me@example.com\r\nTo: me@example.com", ["me@example.com"]),
    # A contact form sends as me, with the visitor in Reply-To.
    (b"From: me@example.com\r\nReply-To: visitor@example.com\r\nTo: me@example.com", ["visitor@example.com"]),
])
def test_reply_recipients(headers, expected):
    assert recipients(reply(headers)) == expected


@pytest.mark.parametrize("sender", [
    b"undisclosed", b"a=?@[]", b"*0*@[](", b"a@x.com\xff?=", b"a\xff@example.com", b"=@x.com?==?utf-8?q?a?=\xff"])
def test_reply_without_a_sendable_address_is_refused(sender):
    with pytest.raises(RuntimeError, match="no address"):
        reply(b"From: " + sender)


def test_headers_cannot_be_injected():
    evil = b"=?utf-8?q?x=0D=0ABcc=3A_evil=40example=2Ecom?="
    msg = reply(b"From: " + evil + b" <s@example.com>\r\nSubject: " + evil
                + b"\r\nMessage-ID: <a\x0b@b>\r\nReferences: " + evil)
    parsed = mail._parse(msg.as_bytes())
    assert recipients(parsed) == ["s@example.com"] and "Bcc" not in parsed


def test_long_message_ids_are_not_encoded():
    mid = b"<" + b"A1B2C3D4" * 6 + b"@AB6PR11MB4426.namprd11.prod.outlook.com>"
    raw = reply(b"From: s@example.com\r\nMessage-ID: " + mid + b"\r\nReferences: " + b" ".join([mid] * 30)).as_bytes()
    assert b"In-Reply-To: " + mid + b"\n" in raw and b"=?" not in raw
    assert max(map(len, raw.split(b"\n"))) <= 998


def fake_smtp(monkeypatch, quit_code=221, refused=None):
    sent = []

    class Server(smtplib.SMTP):
        def __init__(self, *a, **k):
            self.esmtp_features = {"smtputf8": ""}
        def ehlo_or_helo_if_needed(self): pass
        def login(self, *a): pass
        def docmd(self, *a): return quit_code, b"bye"
        def close(self): pass
        def sendmail(self, sender, to, data, *a):
            sent.append((sender, to, data))
            return refused or {}
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", Server)
    keyring.set_password("", "gmail:me@example.com", "saved")
    return sent


def test_envelope_goes_only_to_the_shown_recipients(monkeypatch):
    sent = fake_smtp(monkeypatch)
    mail.send(ME, reply("From: \"x@evil.com, y\" <josé@example.com>".encode()))
    assert sent[0][:2] == ("me@example.com", ["josé@example.com"])


def test_failed_goodbye_after_sending_is_not_reported_as_unsent(monkeypatch):
    sent = fake_smtp(monkeypatch, quit_code=421)
    mail.send(ME, reply(b"From: s@example.com"))
    assert len(sent) == 1


def test_partly_refused_recipients_are_reported(monkeypatch):
    fake_smtp(monkeypatch, refused={"b@example.com": (550, b"no such user")})
    with pytest.raises(RuntimeError, match="^to b@example.com.*others did get it"):
        mail.send(ME, reply(b"From: a@example.com\r\nReply-To: a@example.com, b@example.com"))


# ---- calendar ----
def event(*lines, uid="1"):
    return "\r\n".join(["BEGIN:VEVENT", f"UID:{uid}", "SUMMARY:E", *lines, "END:VEVENT"])


def days(*events, today=TODAY):
    ics = "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:x", *events, "END:VCALENDAR", ""])
    return [(e[0].day, e[2]) for e in calendar_rows.events(ics.encode(), "c", today)]


@pytest.mark.parametrize("tz, lines, expected", [
    (LA, ["DTSTART:20261227T030000Z", "DTEND:20261227T040000Z"], [(26, "07:00 PM - 08:00 PM")]),
    (LA, ["DTSTART:20261228T030000Z", "DTEND:20261228T040000Z"], [(27, "07:00 PM - 08:00 PM")]),
    (LA, ["DTSTART:20261201T030000Z", "DTEND:20261201T040000Z", "RRULE:FREQ=DAILY"],
     [(26, "07:00 PM - 08:00 PM"), (27, "07:00 PM - 08:00 PM")]),
    (LA, ["DTSTART;TZID=America/New_York:20261227T010000", "DTEND;TZID=America/New_York:20261227T020000"],
     [(26, "10:00 PM - 11:00 PM")]),
    ("Asia/Tokyo", ["DTSTART:20261225T230000Z", "DTEND:20261226T000000Z"], [(26, "08:00 AM - 09:00 AM")]),
    # The widest gap between two zones is 26 hours.
    ("Pacific/Kiritimati", ["DTSTART;TZID=Etc/GMT+12:20261224T223000", "DTEND;TZID=Etc/GMT+12:20261224T233000"],
     [(26, "12:30 AM - 01:30 AM")]),
    ("Etc/GMT+12", ["DTSTART;TZID=Pacific/Kiritimati:20261229T010000", "DTEND;TZID=Pacific/Kiritimati:20261229T013000"],
     [(27, "11:00 PM - 11:30 PM")]),
    ("Pacific/Kiritimati", ["DTSTART:20261225T103000Z", "DTEND:20261225T113000Z"], [(26, "12:30 AM - 01:30 AM")]),
])
def test_events_land_on_the_local_day(zone, tz, lines, expected):
    zone(tz)
    assert days(event(*lines)) == expected


@pytest.mark.parametrize("start, end, expected", [
    ("20261226T230000", "20261227T010000", [(26, "11:00 PM - 01:00 AM"), (27, "Until 01:00 AM")]),
    ("20261225T230000", "20261226T010000", [(26, "Until 01:00 AM")]),
    ("20261225T220000", "20261226T000000", []),
    ("20261226T220000", "20261227T000000", [(26, "10:00 PM - 12:00 AM")]),
    ("20261224T100000", "20261229T100000", [(26, "All day"), (27, "All day")]),
    ("20261226T100000", "20261229T100000", [(26, "From 10:00 AM"), (27, "All day")]),
])
def test_events_past_midnight_show_on_every_day(zone, start, end, expected):
    zone(LA)
    assert days(event(f"DTSTART:{start}", f"DTEND:{end}")) == expected


def test_calendar_cases_that_already_worked(zone):
    zone(LA)
    utc = ["DTSTART:20261201T180000Z", "DTEND:20261201T190000Z"]
    assert days(event("DTSTART:20261226T180000Z", "DURATION:PT90M")) == [(26, "10:00 AM - 11:30 AM")]
    assert days(event("DTSTART;VALUE=DATE:20261224", "DTEND;VALUE=DATE:20261227")) == [(26, "All day")]
    assert days(event("DTSTART;VALUE=DATE:20261226")) == [(26, "All day")]
    assert days(event(*utc, "RRULE:FREQ=DAILY"), event(
        "DTSTART:20261226T180000Z", "RECURRENCE-ID:20261226T180000Z", "STATUS:CANCELLED")) == [
        (27, "10:00 AM - 11:00 AM")]
    assert days(event(*utc, "RRULE:FREQ=DAILY"), event(
        "DTSTART:20270105T200000Z", "RECURRENCE-ID:20261226T180000Z")) == [(27, "10:00 AM - 11:00 AM")]
    assert days(event(*utc, "RRULE:FREQ=WEEKLY"), event(
        "DTSTART:20261227T200000Z", "DTEND:20261227T210000Z", "RECURRENCE-ID:20261229T180000Z")) == [
        (27, "12:00 PM - 01:00 PM")]


def test_daylight_saving_keeps_local_times(zone):
    zone(LA)
    daily = event(f"DTSTART;TZID={LA}:20260301T093000", f"DTEND;TZID={LA}:20260301T100000", "RRULE:FREQ=DAILY")
    assert days(daily, today=date(2026, 3, 7)) == [(7, "09:30 AM - 10:00 AM"), (8, "09:30 AM - 10:00 AM")]
    late = event("DTSTART:20261102T073000Z", "DTEND:20261102T075000Z")  # the 25-hour day
    assert days(late, today=date(2026, 11, 1)) == [(1, "11:30 PM - 11:50 PM")]


@pytest.mark.parametrize("start, length, expected", [
    # RFC 5545, 3.3.6: weeks and days follow the clock and are added first; hours, minutes and seconds are real time.
    (f";TZID={LA}:20260308T010000", "PT2H", [(8, "01:00 AM - 04:00 AM")]),  # 2 AM doesn't exist
    (":20260308T010000", "PT2H", [(8, "01:00 AM - 04:00 AM")]),
    (":20260308T090000Z", "PT2H", [(8, "01:00 AM - 04:00 AM")]),
    (f";TZID={LA}:20260307T200000", "PT24H", [(7, "From 08:00 PM"), (8, "Until 09:00 PM")]),
    (f";TZID={LA}:20260307T200000", "P1D", [(7, "08:00 PM - 08:00 PM"), (8, "Until 08:00 PM")]),
    (f";TZID={LA}:20260307T010000", "P1DT2H", [(7, "From 01:00 AM"), (8, "Until 04:00 AM")]),
    (f";TZID={LA}:20260301T200000", "P1W", [(7, "All day"), (8, "Until 08:00 PM")]),
    (f";TZID={LA}:20260307T230000", "+PT0H240M0S", [(7, "11:00 PM - 04:00 AM"), (8, "Until 04:00 AM")]),
    (f";TZID={LA}:20261101T003000", "PT3H", [(1, "12:30 AM - 02:30 AM")]),  # 1 AM comes twice
    (f";TZID={LA}:20261031T120000", "PT24H", [(31, "From 12:00 PM"), (1, "Until 11:00 AM")]),
])
def test_durations_across_a_clock_change(zone, start, length, expected):
    zone(LA)
    today = date(2026, 3, 7) if "202603" in start else date(2026, 11, 1) if "1101" in start else date(2026, 10, 31)
    assert days(event(f"DTSTART{start}", f"DURATION:{length}"), today=today) == expected


def test_only_the_repeat_that_crosses_a_clock_change_ends_later(zone):
    zone(LA)
    daily = event(f"DTSTART;TZID={LA}:20260301T010000", "DURATION:PT2H", "RRULE:FREQ=DAILY",
                  "BEGIN:VALARM", "TRIGGER:-PT5M", "DURATION:PT24H", "END:VALARM")
    assert days(daily, today=date(2026, 3, 7)) == [(7, "01:00 AM - 03:00 AM"), (8, "01:00 AM - 04:00 AM")]
    changed = event(f"DTSTART;TZID={LA}:20260308T000000", f"RECURRENCE-ID;TZID={LA}:20260308T010000", "DURATION:PT3H")
    assert days(daily, changed, today=date(2026, 3, 7)) == [(7, "01:00 AM - 03:00 AM"), (8, "12:00 AM - 04:00 AM")]


def test_a_repeat_given_its_own_length_keeps_it(zone):
    zone(LA)
    twice = event("DTSTART:20260301T180000Z", "DURATION:PT2H", "RDATE;VALUE=PERIOD:20260308T180000Z/20260308T230000Z")
    assert days(twice, today=date(2026, 3, 7)) == [(8, "11:00 AM - 04:00 PM")]


@pytest.mark.parametrize("error", [httpx.InvalidURL("bad url TOKEN"), ValueError("unknown url type: TOKEN"),
                                   httpx.ConnectTimeout("TOKEN")])
def test_private_link_never_appears_in_errors(monkeypatch, error):
    def get(*a, **k):
        raise error
    monkeypatch.setattr(httpx, "get", get)
    keyring.set_password("", "calendar:c", "https://example.com/TOKEN")
    page = cal.agenda([{"label": "c"}], TODAY)
    assert "couldn't reach the calendar" in page and "TOKEN" not in page


# ---- weather ----
def test_weather_survives_missing_values():
    hour = {"time": ["2026-12-26T21:00", "2026-12-26T22:00"], "temperature_2m": [None, -0.4],
            "precipitation_probability": [None, 5], "weather_code": [None, 0], "wind_speed_10m": [None, 5]}
    now = {"temperature_2m": -0.4, "apparent_temperature": None, "weather_code": None}
    page = weather.render({"name": "X"}, {"current": now, "hourly": hour})
    assert "Now 0°F, feels like -°F, unknown" in page and "low 0°F, high 0°F" in page
    hour = {k: [None if k != "time" else t for t in v] for k, v in hour.items()}
    assert "low -°F, high -°F" in weather.render({"name": "X"}, {"current": now, "hourly": hour})


def test_city_name_cannot_carry_escape_codes(monkeypatch):
    hit = {"name": "Se\x1b[31mattle\u202e", "admin1": "WA", "latitude": 1, "longitude": 2}
    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(
        200, json={"results": [hit]}, request=httpx.Request("GET", "https://example.com")))
    assert weather.find_city("x")["name"] == "Se[31mattle, WA"


# ---- text ----
def test_clean_keeps_words_apart_and_drops_controls():
    assert text.clean("a\u00a0b\u202fc\u3000d") == "a b c d"
    assert text.clean("a\rb\u2028c\x0bd\r\ne") == "a\nb\nc\nd\ne"
    assert text.clean("a\x1b\x9b\x07\u202e\u2066\u200f\x00b") == "ab"


# ---- config ----
@pytest.mark.parametrize("content", [
    '{"accounts": [{"la', "", "null", "[]", '{"accounts": null}', '{"accounts": [{"label": "x"}]}',
    '{"calendars": ["x"]}', '{"city": "Seattle"}', "\udcff"])
def test_damaged_settings_are_explained_and_kept(content):
    config.path().parent.mkdir(parents=True)
    raw = content.encode("utf-8", "surrogateescape")
    config.path().write_bytes(raw)
    with pytest.raises(RuntimeError, match="config.json"):
        config.load()
    assert config.path().read_bytes() == raw


def test_settings_are_private():
    old = os.umask(0o022)
    try:
        config.save({"accounts": [ME]})
    finally:
        os.umask(old)
    assert stat.S_IMODE(config.path().stat().st_mode) == 0o600
    assert stat.S_IMODE(config.path().parent.stat().st_mode) == 0o700


def test_interrupted_save_keeps_the_old_settings(monkeypatch):
    config.save({"accounts": [ME]})

    class HalfWritten:
        """Fails after a few characters, like a full disk."""
        def __init__(self, f): self.f = f
        def __enter__(self): return self
        def __exit__(self, *a): self.close()
        def close(self): self.f.close()
        def write(self, data):
            self.f.write(data[:5])
            self.f.flush()
            raise OSError("disk full")
    # The old code writes through Path.write_text (io.open), the new through os.fdopen.
    real_fdopen, real_io_open = os.fdopen, io.open
    with monkeypatch.context() as m:
        m.setattr(os, "fdopen", lambda *a, **k: HalfWritten(real_fdopen(*a, **k)))
        m.setattr(io, "open", lambda *a, **k: HalfWritten(real_io_open(*a, **k)))
        with pytest.raises(OSError, match="disk full"):
            config.save({"accounts": []})
    assert config.load()["accounts"] == [ME]
    assert os.listdir(config.path().parent) == ["config.json"]


# ---- cli ----
def answer(monkeypatch, *typed, hidden=""):
    replies = iter(typed)
    monkeypatch.setattr("builtins.input", lambda *a: next(replies))
    monkeypatch.setattr("getpass.getpass", lambda *a: hidden)


def test_empty_password_does_not_erase_the_saved_one(monkeypatch, vault):
    fake_imap(monkeypatch, {})
    answer(monkeypatch, "me@example.com", "home", hidden="")
    with pytest.raises(SystemExit):
        cli.add_gmail()
    assert vault["gmail:me@example.com"] == "saved"


def test_address_without_a_domain_is_refused(monkeypatch, vault):
    monkeypatch.setattr(mail, "check_login", lambda *a: None)
    answer(monkeypatch, "me", "home", hidden="x")
    with pytest.raises(SystemExit):
        cli.add_gmail()
    assert not vault and not config.path().exists()


def test_same_account_in_other_capitals_is_not_added_twice(monkeypatch):
    monkeypatch.setattr(mail, "check_login", lambda *a: None)
    config.save({"accounts": [ME]})
    answer(monkeypatch, "Me@Example.com", "home", hidden="x")
    cli.add_gmail()
    assert len(config.load()["accounts"]) == 1


def test_damaged_settings_stop_before_the_password_is_saved(monkeypatch, vault):
    config.path().parent.mkdir(parents=True)
    config.path().write_text("{")
    monkeypatch.setattr(mail, "check_login", lambda *a: None)
    answer(monkeypatch, "me@example.com", "home", hidden="x")
    monkeypatch.setattr(sys, "argv", ["mt", "add-gmail"])
    with pytest.raises(SystemExit, match="config.json"):
        cli.main()
    assert not vault


def test_keychain_refusal_is_a_message_not_a_traceback(monkeypatch):
    def denied(*a):
        raise KeyringError("denied")
    monkeypatch.setattr(mail, "check_login", lambda *a: None)
    monkeypatch.setattr(keyring, "set_password", denied)
    monkeypatch.setattr(keyring, "delete_password", lambda *a: None)  # undoing removes what may have been saved
    answer(monkeypatch, "me@example.com", "home", hidden="hunter2")
    monkeypatch.setattr(sys, "argv", ["mt", "add-gmail"])
    with pytest.raises(SystemExit, match="denied"):
        cli.main()
