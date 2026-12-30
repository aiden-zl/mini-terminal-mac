"""Text cleaning, sending outcomes, Gmail connection reuse and calendar filtering.

Every account, server and Keychain here is fake.
"""
import imaplib
import random
import re
import smtplib
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from datetime import time as time_of_day

import calendar_rows
import pytest

from mini_terminal import cal, config, mail, text


# ---- text ----
@pytest.mark.parametrize("kept", ["👩‍💻", "👨‍👩‍👧‍👦", "❤️‍🔥", "🏳️‍🌈", "🧑🏽‍🚀", "می‌خواهم", "PDF‌ها", "क्‍ष"])
def test_joined_emoji_and_persian_survive(kept):
    assert text.clean(kept) == text.one_line(kept) == kept


@pytest.mark.parametrize("raw, shown", [
    ("\u200d", ""), ("\u200c\u200d", ""), (" \u200c ", ""), ("a\u200db", "ab"), ("é\u200cb", "éb"),
    ("👩\u200d", "👩"), ("\u200d👩", "👩"), ("👩\u200d\u200d💻", "👩💻"), ("م\u200c و", "م و"),
])
def test_joiners_that_join_nothing_are_dropped(raw, shown):
    """Otherwise a name could look empty, or look the same as another, and not be."""
    assert text.one_line(raw) == shown


def test_bidirectional_controls_and_hidden_characters_never_survive():
    hidden = "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f\u061c\u200b\u2060\ufeff\u00ad\x1b\x9b"
    for c in hidden:
        assert text.clean(f"م{c}ا👩{c}💻") == "ما👩💻"


def test_cleaning_twice_changes_nothing():
    rng = random.Random(4)
    pieces = "aé م👩💻\u200c\u200d\u202e\u200f\ufe0f\n\r\t\x1b\u2028\u3000"
    for _ in range(5000):
        once = text.clean("".join(rng.choices(pieces, k=8)))
        assert text.clean(once) == once
        assert all(c == "\n" or c.isprintable() or c in "\u200c\u200d" for c in once)


# ---- calendar: broken events ----
TODAY = date(2026, 12, 26)
LA = "America/Los_Angeles"
GOOD = ["DTSTART:20261226T180000", "DTEND:20261226T190000"]


@pytest.fixture
def zone(monkeypatch):
    def use(name):
        monkeypatch.setenv("TZ", name)
        time.tzset()
    yield use
    monkeypatch.undo()
    time.tzset()


def event(*lines, uid="1", title="E"):
    return "\r\n".join(["BEGIN:VEVENT", f"UID:{uid}", f"SUMMARY:{title}", *lines, "END:VEVENT"])


def ics(*events, before=()):
    return "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:x", *before, *events, "END:VCALENDAR", ""]).encode()


@pytest.mark.parametrize("bad", [
    ["DTSTART:nonsense"],
    [],  # no start at all
    ["DTSTART:20261226T100000", "DTEND:broken"],
    ["DTSTART:20261226T100000", "RRULE:FREQ=SOMETIMES"],
    ["DTSTART:20261226T100000", "RRULE:FREQ=DAILY;UNTIL=x"],
    ["DTSTART:20261226T100000", "RRULE:FREQ=DAILY", "EXDATE:broken"],
    ["DTSTART:20261226T100000", "RECURRENCE-ID:broken"],
    ["DTSTART:20261226T100000", "UID:2"],
    ["DTSTART:20261226T100000", "BEGIN:X-PART"],
])
def test_one_broken_event_does_not_hide_the_rest(zone, bad):
    zone(LA)
    for order in (1, -1):
        both = [event(*bad, uid="bad", title="Bad"), event(*GOOD, title="Good")][::order]
        rows, skipped = calendar_rows.read_events(ics(*both), "c", TODAY)
        assert ([r[3] for r in rows], skipped) == (["Good"], 1)


def test_the_number_of_broken_events_is_shown(monkeypatch):
    monkeypatch.setattr(config, "secret", lambda *a: "x")
    bad = [event("DTSTART:broken", uid=str(i)) for i in range(2, 4)]
    monkeypatch.setattr(cal, "fetch", lambda url: ics(*bad, event(*GOOD, title="Good")))
    page = cal.agenda([{"label": "school"}], TODAY)
    assert page.startswith("! school: 2 broken events couldn't be read") and "Good" in page
    monkeypatch.setattr(cal, "fetch", lambda url: ics(event(*GOOD, title="Good")))
    assert "!" not in cal.agenda([{"label": "school"}], TODAY)


def test_a_broken_change_does_not_hide_its_repeating_event(zone):
    zone(LA)
    daily = event("DTSTART:20261201T180000", "DTEND:20261201T190000", "RRULE:FREQ=DAILY")
    rows, skipped = calendar_rows.read_events(ics(daily, event("DTSTART:broken", "RECURRENCE-ID:20261227T180000")), "c", TODAY)
    assert len(rows) == 2 and skipped == 1


def test_a_broken_reminder_costs_nothing(zone):
    zone(LA)
    alarm = ["BEGIN:VALARM", "TRIGGER:broken", "END:VALARM"]
    rows, skipped = calendar_rows.read_events(ics(event(*GOOD, *alarm)), "c", TODAY)
    assert len(rows) == 1 and not skipped


def test_an_event_missing_its_end_does_not_swallow_the_next(zone):
    zone(LA)
    open_ended = event(*GOOD, uid="2").removesuffix("END:VEVENT").rstrip()
    for both in ([open_ended, event(*GOOD, title="Good")], [event(*GOOD, title="Good"), open_ended]):
        rows, skipped = calendar_rows.read_events(ics(*both), "c", TODAY)
        assert [r[3] for r in rows] == ["Good"] and skipped == 1


def test_a_cut_off_file_is_an_error_not_a_short_agenda():
    whole = ics(event(*GOOD), event(*GOOD, uid="2"))
    for cut in (whole.index(b"UID:2"), whole.index(b"END:VCALENDAR")):
        with pytest.raises(ValueError):
            calendar_rows.read_events(whole[:cut], "c", TODAY)


# ---- calendar: skipping distant events ----
ZONES = [LA, "Asia/Tokyo", "Pacific/Kiritimati", "Etc/GMT+12", "Australia/Lord_Howe", "UTC"]
ODD_ZONE = ["BEGIN:VTIMEZONE", "TZID:Odd", "BEGIN:STANDARD", "DTSTART:19700101T000000", "TZOFFSETFROM:-2300",
            "TZOFFSETTO:-2300", "END:STANDARD", "END:VTIMEZONE"]
# Ordinary days, year ends, a leap day, and both clock changes with the days beside them.
DAYS = [date(2026, 12, 26), date(2026, 12, 31), date(2028, 2, 28)] + [
    date(2026, m, d) for m, d in ((3, 7), (3, 8), (3, 9), (10, 31), (11, 1), (11, 2), (4, 4), (10, 3))]


def random_event(rng, today, n):
    """One event. Most sit near the filter's cut-off, where a mistake would show."""
    near = datetime.combine(today, time_of_day.min) + timedelta(days=rng.randint(-6, 7))
    start = near + timedelta(minutes=rng.choice([0, 1, -1, 30, 600, 1439]))
    if rng.random() < .4:
        start += timedelta(days=rng.choice([-900, -400, -30, 30, 400]))
    length = rng.choice([timedelta(0), timedelta(minutes=30), timedelta(hours=26), timedelta(days=4),
                         timedelta(days=1000), timedelta(minutes=-30), timedelta(days=-5)])

    def when(name, value, all_day):
        if all_day:
            return f"{name};VALUE=DATE:{value:%Y%m%d}"
        tz = rng.choice(["", "", "", "Z", *ZONES, "Odd", "Nowhere/Unknown"])
        stamp = f"{value:%Y%m%dT%H%M%S}"
        return f"{name}:{stamp}{tz}" if tz in ("", "Z") else f"{name};TZID={tz}:{stamp}"
    all_day = rng.random() < .25
    lines = [when("DTSTART", start, all_day)]
    if rng.random() < .85:
        lines.append(when("DTEND", start + length, all_day ^ (rng.random() < .03)))
    elif rng.random() < .5:
        lines.append(f"DURATION:P{rng.randint(1, 9)}D")
    rare = {
        "RRULE:FREQ=" + rng.choice(["DAILY", "WEEKLY;COUNT=3", "YEARLY", "MONTHLY;INTERVAL=2"]): .15,
        when("RDATE", near, all_day): .05, when("EXDATE", start, all_day): .05,
        when("RECURRENCE-ID", near, all_day): .1,
        f"SEQUENCE:{rng.randint(0, 3)}": .4, "SEQUENCE:x": .01, "STATUS:CANCELLED": .1,
        "DTSTART:broken": .01, "RR ULE:FREQ=DAILY": .01, "rrule:FREQ=DAILY": .02, "GEO:broken": .02,
        "DESCRIPTION:one\r\n  two\r\n\tDTSTART:20200101": .1,
        "BEGIN:VALARM\r\nUID:alarm\r\nTRIGGER:-PT30M\r\nDTSTART:20200101\r\nEND:VALARM": .1,
    }
    lines += [line for line, chance in rare.items() if rng.random() < chance]
    rng.shuffle(lines)
    if rng.random() < .04:  # fold a line in the middle
        i = rng.randrange(len(lines))
        lines[i] = lines[i][:9] + "\r\n " + lines[i][9:]
    if rng.random() < .02:
        lines[0] = lines[0].lower()
    uid = f"UID:{rng.randint(1, 12)}"
    if rng.random() < .06:
        uid = rng.choice(["UID;X-A=1:1", "UID:1 ", "uid:1", "UID:a,b", "UID:a\\,b", "UID:a%2Cb", "SUMMARY:x"])
    if rng.random() < .02:
        lines.append("END:X-PART")
    end = [] if rng.random() < .02 else ["END:VEVENT"]
    return "\r\n".join(["BEGIN:VEVENT", uid, f"SUMMARY:E{n}", *lines, *end])


def outcome(raw, today):
    rows, skipped = calendar_rows.read_events(raw, "c", today)
    return sorted(rows), skipped


def mismatches(seeds, zone, stop=True):
    """Compare with reading every event, and with the calendar library given the whole file."""
    import icalendar
    found = dropped = against_library = 0
    relevant = cal._relevant
    for seed in seeds:
        rng = random.Random(seed)
        zone(ZONES[seed % len(ZONES)])
        today = rng.choice(DAYS)
        raw = ics(*(random_event(rng, today, n) for n in range(rng.randint(1, 10))),
                  before=[*rng.choice([[], [f"X-WR-TIMEZONE:{rng.choice(ZONES)}"]]), *ODD_ZONE])
        raw = rng.choice([raw, raw, raw.replace(b"\r\n", b"\n"), b"\xef\xbb\xbf" + raw,
                          raw.replace(b"SUMMARY:E", b"SUMMARY:\xff")])
        filtered = outcome(raw, today)
        rest, blocks = cal._split(raw)
        dropped += len(blocks) - len(relevant(rest, blocks, today))
        cal._relevant = lambda rest, blocks, *when: blocks
        try:
            everything = outcome(raw, today)
        finally:
            cal._relevant = relevant
        try:  # events() used to be exactly this
            whole = sorted(cal._rows(cal._spans(icalendar.Calendar.from_ical(raw), today), "c", today))
        except Exception:
            whole = None  # the library gives up when anything is broken
        if raw.count(b"BEGIN:VEVENT") != raw.count(b"END:VEVENT") or b"END:X-PART" in raw:
            whole = None  # a missing and an extra END can cancel out for the library; both are skipped here
        if b"Nowhere/Unknown" in raw:
            whole = None  # the library shows a time in a zone nobody describes as local time
        against_library += whole is not None
        if filtered != everything or whole not in (None, filtered[0]):
            found += 1
            if stop:
                raise AssertionError(f"seed {seed}, {today}: {filtered} != {everything} or {whole}\n{raw.decode(errors='replace')}")
    return found, dropped, against_library


def test_skipping_distant_events_never_changes_the_agenda(zone):
    _, dropped, against_library = mismatches(range(600), zone)
    assert dropped > 200 and against_library > 200  # the test did exercise the filter


def test_the_calendars_own_time_zone_is_used(zone):
    zone("UTC")
    raw = ics(event("DTSTART:20261226T180000", "DTEND:20261226T190000"), before=["X-WR-TIMEZONE:Asia/Tokyo"])
    assert [r[2] for r in calendar_rows.events(raw, "c", TODAY)] == ["09:00 AM - 10:00 AM"]


@pytest.mark.parametrize("breakage", ["margin", "uid", "repeats"])
def test_that_comparison_can_fail(zone, monkeypatch, breakage):
    if breakage == "margin":
        distant = cal._distant
        monkeypatch.setattr(cal, "_distant", lambda b, first, last: distant(
            b, first + timedelta(days=3), last - timedelta(days=3)))
    elif breakage == "uid":
        monkeypatch.setattr(cal, "_relevant", lambda rest, blocks, today, days=2: [
            b for b in blocks if not cal._distant(b, today - timedelta(days=3), today + timedelta(days=4))])
    else:
        monkeypatch.setattr(cal, "DECIDING", re.compile(cal.DECIDING.pattern.replace("RRULE|", ""), re.M | re.I))
    assert mismatches(range(400), zone, stop=False)[0]


def test_a_large_calendar_is_mostly_skipped():
    old = [event("DTSTART:20200101T100000Z", "DTEND:20200101T110000Z", uid=str(i)) for i in range(500)]
    rest, blocks = cal._split(ics(*old, event(*GOOD, uid="now")))
    assert len(blocks) == 501 and len(cal._relevant(rest, blocks, TODAY)) == 1


# ---- Gmail: one connection reused, against a small local server speaking real IMAP ----
ME = {"label": "home", "email": "me@example.com"}


class Server:
    """Listens on this computer only. `drop` names a command that ends the connection instead of a reply."""

    def __init__(self):
        self.log, self.drop, self.validity, self.seen, self.gate = [], None, 7, [], None
        self.logins, self.open, self.fetching = 0, 0, False
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                conn, _ = self.socket.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        self.open += 1
        try:
            with conn, conn.makefile("rwb") as f:
                self.talk(f)
        except OSError:
            pass
        finally:
            self.open -= 1

    def talk(self, f):
        def say(data):
            f.write(data + b"\r\n")
            f.flush()
        say(b"* OK ready")
        for line in f:
            tag, command, *rest = line.decode().split(maxsplit=2)
            command = rest[0].split()[0] if command == "UID" else command
            peek = "HEADER" in line.decode()
            name = "LIST" if command == "FETCH" and peek else command
            if name == "STORE":  # sent just after an email has arrived, while its reader is already going on
                self.seen.append(line.decode().split()[3])
            else:
                self.log.append(name)
            if name == "FETCH":
                uid = line.decode().split()[3]
                self.fetching = True
                if self.gate:
                    self.gate.wait(30)
            if self.drop == name:
                self.drop = None
                return
            if command == "CAPABILITY":
                say(b"* CAPABILITY IMAP4rev1")
            elif command == "LOGIN":
                self.logins += 1
            elif command == "SELECT":
                say(b"* 2 EXISTS")
                say(b"* OK [UIDVALIDITY %d] ok" % self.validity)
            elif command == "SEARCH":
                say(b"* SEARCH 5 6")
            elif command == "FETCH":
                for uid in ("5", "6") if peek else (uid,):
                    raw = f"From: p{uid}@example.com\r\nSubject: S{uid}\r\n\r\n" + ("" if peek else f"body {uid}")
                    say(b"* 1 FETCH (UID %s BODY[] {%d}\r\n%s)" % (uid.encode(), len(raw), raw.encode()))
            say(tag.encode() + b" OK done")


@pytest.fixture
def gmail(monkeypatch):
    server = Server()
    real = imaplib.IMAP4
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", lambda host, ssl_context, timeout: real("127.0.0.1", server.port, timeout))
    monkeypatch.setattr(config, "secret", lambda *a: "saved")
    mail.close()
    yield server
    mail.close()
    server.socket.close()


def listed(server):
    mails, errors = mail.inbox([ME])
    assert not errors and len(mails) == 2
    server.log.clear()
    return sorted(mails, key=lambda m: m.uid)


def wait_for(condition):
    end = time.time() + 5
    while not condition():
        assert time.time() < end, "took too long"
        time.sleep(.005)


def test_opening_emails_reuses_the_connection(gmail):
    five, six = listed(gmail)
    assert mail.body_text(mail.read(five)) == "body 5" and mail.body_text(mail.read(six)) == "body 6"
    assert gmail.logins == 1 and gmail.log == ["SELECT", "FETCH"] * 2


def test_a_connection_dropped_while_idle_is_replaced_once(gmail):
    five, _ = listed(gmail)
    gmail.drop = "SELECT"
    assert mail.body_text(mail.read(five)) == "body 5"
    wait_for(lambda: gmail.seen)
    assert gmail.logins == 2 and gmail.seen == ["5"]


def test_a_drop_while_fetching_is_never_retried(gmail):
    five, _ = listed(gmail)
    gmail.drop = "FETCH"
    with pytest.raises(imaplib.IMAP4.abort):
        mail.read(five)
    assert gmail.seen == [] and gmail.log == ["SELECT", "FETCH"] and gmail.logins == 1
    assert mail.body_text(mail.read(five)) == "body 5"  # the user's own second try works


def test_a_silent_connection_is_replaced_quickly(gmail, monkeypatch):
    five, _ = listed(gmail)
    monkeypatch.setattr(mail, "PROBE_TIMEOUT", .1)
    box = mail._links[ME["email"]].box
    monkeypatch.setattr(box, "send", lambda data: None)  # requests vanish, as after a computer sleeps
    assert mail.body_text(mail.read(five)) == "body 5" and gmail.logins == 2


@pytest.mark.parametrize("dropped", [False, True])
def test_renumbered_inbox_never_opens_the_wrong_email(gmail, dropped):
    five, _ = listed(gmail)
    gmail.validity = 8
    gmail.drop = "SELECT" if dropped else None
    with pytest.raises(RuntimeError, match="renumbered"):
        mail.read(five)
    assert gmail.seen == []
    assert mail.body_text(mail.read(listed(gmail)[0])) == "body 5"


def test_close_ends_idle_connections_and_later_use_still_works(gmail):
    five, _ = listed(gmail)
    mail.close()
    wait_for(lambda: gmail.open == 0)
    assert mail.body_text(mail.read(five)) == "body 5"


def test_close_does_not_wait_for_a_busy_connection_which_then_closes_itself(gmail):
    five, _ = listed(gmail)
    gmail.gate = threading.Event()
    with ThreadPoolExecutor() as pool:
        job = pool.submit(mail.read, five)
        wait_for(lambda: gmail.fetching)
        link = mail._link(ME)
        mail.close()
        assert link.lock.locked()  # so it didn't wait for the email, which hasn't come yet
        gmail.gate.set()
        assert mail.body_text(job.result(5)) == "body 5"
    wait_for(lambda: gmail.open == 0)


def test_emails_opened_at_once_share_one_connection_without_mixing(gmail):
    mails = listed(gmail)
    with ThreadPoolExecutor(8) as pool:
        bodies = list(pool.map(lambda m: mail.body_text(mail.read(m)), mails * 20))
    assert bodies == ["body 5", "body 6"] * 20
    assert gmail.logins == 1 and gmail.log == ["SELECT", "FETCH"] * 40


def test_nothing_is_sent_while_idle(gmail):
    listed(gmail)
    time.sleep(.3)
    assert gmail.log == []


# ---- Gmail: what is known after a failed send, with real smtplib against a local server ----
def smtp_server(monkeypatch, fail):
    """`fail` names the point where the server refuses, drops the connection or goes silent."""
    delivered, attempts = [], []
    listener = socket.create_server(("127.0.0.1", 0))
    done = threading.Event()

    def serve():
        conn, _ = listener.accept()
        with conn, conn.makefile("rwb") as f:
            def say(data):
                f.write(data + b"\r\n")
                f.flush()
            say(b"220 ready")
            for line in f:
                verb = line.split(b":")[0].strip().upper()
                if verb == b"DATA":
                    attempts.append(1)
                    if fail in ("drop at DATA", "refuse DATA"):
                        if fail == "refuse DATA":
                            say(b"554 no")
                            continue
                        return
                    say(b"354 go ahead")
                    if fail == "drop before the message":
                        return
                    while (part := f.readline()) != b".\r\n":
                        assert part
                    if fail in ("550", "421"):
                        say(fail.encode() + b" no")
                        continue
                    delivered.append(1)
                    if fail == "drop after the message":
                        return
                    if fail == "silence":
                        done.wait(5)
                        return
                    say(b"garbage" if fail == "garbage" else b"250 ok")
                elif verb == b"MAIL FROM" and fail == "drop at MAIL":
                    return
                elif verb == b"RCPT TO" and (fail == "all" or fail == "one" and b"b@" in line):
                    say(b"550 no such user")
                elif verb == b"QUIT" and fail == "drop at QUIT":
                    return
                else:
                    say(b"250 ok")
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    class Client(smtplib.SMTP):
        def __init__(self, host, context, timeout, local_hostname):
            super().__init__("127.0.0.1", listener.getsockname()[1], timeout=.5 if fail == "silence" else 5)
        def login(self, *a): self.ehlo_or_helo_if_needed()
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", Client)
    monkeypatch.setattr(config, "secret", lambda *a: "saved")

    def finish():
        done.set()
        thread.join(5)
        listener.close()
        return len(delivered), len(attempts)
    return finish


@pytest.mark.parametrize("fail, error, delivered", [
    ("", None, 1), ("drop at QUIT", None, 1), ("one", mail.PartlySent, 1),
    ("all", smtplib.SMTPRecipientsRefused, 0), ("drop at MAIL", smtplib.SMTPServerDisconnected, 0),
    ("drop at DATA", smtplib.SMTPServerDisconnected, 0), ("refuse DATA", smtplib.SMTPDataError, 0),
    ("550", smtplib.SMTPDataError, 0), ("421", smtplib.SMTPDataError, 0),
    ("drop before the message", mail.MaybeSent, 0), ("drop after the message", mail.MaybeSent, 1),
    ("silence", mail.MaybeSent, 1), ("garbage", mail.MaybeSent, 1),
])
def test_send_reports_what_is_known_and_never_retries(monkeypatch, fail, error, delivered):
    finish = smtp_server(monkeypatch, fail)
    original = mail._parse(b"From: a@example.com\r\nReply-To: a@example.com, b@example.com\r\n\r\nhi")
    raised = None
    try:
        mail.send(ME, mail.build_reply(ME, original, "yes"))
    except Exception as e:
        raised = e
    got, attempts = finish()
    assert type(raised) is (error or type(None)), raised
    assert got == delivered and attempts <= 1
    if error is mail.MaybeSent:
        assert "may have been sent" in str(raised)
