"""Runs the real `mt` command with every service faked. Used by test_terminal.py.

It fails closed: any network connection that isn't faked below raises, the Keychain is a
dict, and the Instagram and Discord backends are replaced before the app can import them.
Everything that would have left this Mac is written to actions.log instead.

    MINI_TERMINAL_HOME=$(mktemp -d) .venv/bin/python tests/fake_mt.py
"""
import imaplib
import json
import os
import runpy
import smtplib
import socket
import subprocess
import sys
import time
import types
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path

if "MINI_TERMINAL_HOME" not in os.environ:
    sys.exit("Set MINI_TERMINAL_HOME to a temporary folder first.")
HOME = Path(os.environ["MINI_TERMINAL_HOME"]).resolve()
if HOME.is_relative_to(Path.home() / ".config"):
    sys.exit("MINI_TERMINAL_HOME must be a temporary folder.")


def log(*action) -> None:
    with open(HOME / "actions.log", "a") as f:
        f.write(json.dumps(action) + "\n")


def blocked(*args, **kwargs):
    raise RuntimeError("tests can't use the network")


class Program:
    """A subprocess that is only written down, and finishes at once."""
    returncode, stdout, stderr = 0, None, None

    def __init__(self, args, *rest, **options):
        self.args = args
        log("ran", *map(str, args if isinstance(args, (list, tuple)) else [args]))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def communicate(self, *args, **kwargs):
        return "", ""

    def wait(self, timeout=None):
        return 0

    poll = wait


# ---- nothing real can be reached ----
socket.socket.connect = socket.socket.connect_ex = blocked
socket.getaddrinfo = blocked
subprocess.Popen = Program
webbrowser.open = lambda url, *args, **kwargs: log("opened page", url) or True

SECRETS = {}
keyring = types.ModuleType("keyring")
keyring.get_password = lambda service, name: SECRETS.get(name, "https://calendar.example.com/x")
keyring.set_password = lambda service, name, value: SECRETS.update({name: value})
errors = types.ModuleType("keyring.errors")
errors.KeyringError = type("KeyringError", (Exception,), {})
sys.modules.update({"keyring": keyring, "keyring.errors": errors})

NOW = datetime.now(timezone.utc)
LONG = "Meeting notes that go on and on, " * 6

# ---- Gmail ----
SUBJECTS = [
    ("Sam Lee <sam@example.com>", "Lunch on Thursday?"),
    ("田中さくら <sakura@example.com>", "来週の会議について、確認をお願いします 🎉"),
    ("A Very Long Sender Name Indeed <long@example.com>", LONG),
    ("👩‍👩‍👧 Family <family@example.com>", "Photos 📷 [bold]not markup[/bold]"),
]
SUBJECTS += [(f"Person {n} <p{n}@example.com>", f"Message number {n}") for n in range(5, 26)]


def raw_mail(n: int) -> bytes:
    sender, subject = SUBJECTS[n - 1]
    when = NOW - timedelta(hours=7 * (n - 1))
    body = ("Free on Thursday? 午後はどうですか 🍜\n\n" + LONG + "\n\n"
            + "\n".join(f"Line {i}" for i in range(1, 61)) + "\n\x1b[31mLast line\x1b]0;hacked\x07")
    return (f"From: {sender}\r\nTo: me@example.com\r\nSubject: {subject}\r\nMessage-ID: <{n}@example.com>\r\n"
            f"Date: {when:%a, %d %b %Y %H:%M:%S +0000}\r\nContent-Type: text/plain; charset=utf-8\r\n"
            f"Content-Transfer-Encoding: 8bit\r\n\r\n{body}").encode()


class IMAP:
    def __init__(self, *args, **kwargs):
        pass

    def login(self, address, password):
        if address == "broken@example.com":
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials (Failure)")

    def uid(self, verb, *args):
        if verb.upper() == "SEARCH":
            return "OK", [" ".join(str(n) for n in range(len(SUBJECTS), 0, -1)).encode()]
        if verb.upper() == "STORE":
            log("read mail", int(args[0]))
            return "OK", [None]
        if (HOME / ("hang list" if "HEADER" in args[1] else "hang email")).exists():
            time.sleep(60)  # it never arrives
        rows = []
        for n in map(int, str(args[0]).split(",")):
            raw = raw_mail(n)
            if "HEADER" in args[1]:
                raw = raw.split(b"\r\n\r\n")[0] + b"\r\n\r\n"
            rows += [(b"%d (UID %d BODY[] {%d}" % (n, n, len(raw)), raw), b")"]
        return "OK", rows

    def __getattr__(self, name):  # select, logout, noop...
        return lambda *args, **kwargs: ("OK", [b""])


class SMTP:
    def __init__(self, *args, **kwargs):
        pass

    def login(self, *args):
        pass

    def quit(self):
        pass

    close = quit

    def __getattr__(self, name):  # noop, rset...
        return lambda *args, **kwargs: (250, b"")

    def send_message(self, msg):
        if (HOME / "slow post").exists():
            time.sleep(2.5)
            if problem := (HOME / "slow post").read_text():
                raise OSError(problem) if problem == "offline" else mail.MaybeSent("It may have been sent")
        log("sent mail", msg["To"], msg.get_content())


imaplib.IMAP4_SSL, smtplib.SMTP_SSL = IMAP, SMTP

# ---- weather and calendar ----
import httpx  # noqa: E402


def calendar() -> str:
    today = datetime.now()
    events = [(today, "090000", "093000", "Standup", "Zoom"),
              (today, "130000", "140000", "昼食会議 🍣 " + LONG, "A very long room name, building 12"),
              (today + timedelta(days=1), "100000", "110000", "Dentist", "")]
    body = "".join(f"BEGIN:VEVENT\r\nUID:{i}\r\nDTSTART:{d:%Y%m%d}T{a}\r\nDTEND:{d:%Y%m%d}T{b}\r\n"
                   f"SUMMARY:{title}\r\nLOCATION:{place}\r\nEND:VEVENT\r\n"
                   for i, (d, a, b, title, place) in enumerate(events))
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:x\r\n{body}END:VCALENDAR\r\n"


def respond(self, request):
    host = request.url.host
    if host == "calendar.example.com":
        reply = httpx.Response(200, text=calendar())
    elif host == "geocoding-api.open-meteo.com":
        name = request.url.params["name"]
        found = [{"name": name, "admin1": "Washington", "country_code": "US", "latitude": 1, "longitude": 2}]
        reply = httpx.Response(200, json={"results": found if name != "Nowhere" else []})
    elif host == "api.open-meteo.com":
        hours = [datetime.now().replace(minute=0) + timedelta(hours=i) for i in range(24)]
        reply = httpx.Response(200, json={
            "current": {"temperature_2m": 51, "apparent_temperature": 48, "weather_code": 63},
            "hourly": {"time": [f"{h:%Y-%m-%dT%H:%M}" for h in hours],
                       "temperature_2m": [45 + i % 12 for i in range(24)],
                       "precipitation_probability": [i * 4 for i in range(24)],
                       "weather_code": [63, 61, 3, 0, 96, 86] * 4,
                       "wind_speed_10m": [4 + i for i in range(24)]}})
    else:
        blocked()
    reply.request = request
    return reply


httpx.HTTPTransport.handle_request = respond

# ---- DMs ----
from mini_terminal import browser, dm, mail  # noqa: E402

browser.CHROME = Path(sys.executable)  # it only has to exist; Program above never runs it

FRIENDS = ["Sam Lee", "Sam Smith", "田中さくら", "👩‍👩‍👧 Family group with a long name", "Riley"]
FRIENDS += [f"Friend {n}" for n in range(6, 41)]
CHATS = [dm.Chat(str(i), name, "見て 👀 " + LONG if i == 3 else f"Preview {i}", unread=i in (1, 3))
         for i, name in enumerate(FRIENDS, 1)]


class Backend:
    site = "?"

    def __init__(self):
        log("start", self.site)
        self.said = {}
        self.open = None

    def chats(self):
        if (HOME / "signed-out").exists():
            raise dm.NotSignedIn("The page is asking for a login.")
        return CHATS

    def open_chat(self, chat):
        self.open = chat.id
        self.said.setdefault(chat.id, [
            dm.Message(chat.name, f"Older message {i}", when=f"9:{i:02}") for i in range(1, 31)
        ] + [dm.Message(chat.name, "今日の夕食はどうする？🍜 " * 8, when="9:40"),
             dm.Message("me", "See you at 6", mine=True, when="9:41")])
        if chat.name == "Friend 6" and len(self.said[chat.id]) == 32:  # wraps in a 100-column window
            self.said[chat.id].insert(31, dm.Message(chat.name, "x" * 90 + " You  9:50", when="9:40"))
        return list(self.said[chat.id])

    def messages(self):
        return list(self.said[self.open])

    def send(self, chat, text):
        log("sent dm", self.site, chat.name, text)
        time.sleep(1.5 if text == "slow" else .05)
        if text == "fail":
            raise RuntimeError("the message didn't show up as sent.")
        self.said[chat.id].append(dm.Message("me", text, mine=True, when="now"))

    def close(self):
        log("close", self.site)

    def __getattr__(self, name):  # anything newer, such as leaving a chat
        return lambda *args, **kwargs: log("called", self.site, name)


for module, name in (("instagram", "Instagram"), ("discord_dm", "Discord")):
    fake = types.ModuleType(f"mini_terminal.{module}")
    setattr(fake, name, type(name, (Backend,), {"site": name.lower()}))
    sys.modules[fake.__name__] = fake


# ---- two extra keys ----
def add_test_keys() -> None:
    """F12 saves the screen as an SVG; F11 is a bug nobody handled."""
    from textual.binding import Binding

    from mini_terminal import app

    class Testable(app.MiniTerminal):
        BINDINGS = [Binding("f12", "save_svg", priority=True, show=False),
                    Binding("f11", "crash", priority=True, show=False)]

        def action_save_svg(self):
            self.save_screenshot("screen.svg", path=str(HOME))

        def action_crash(self):
            raise ZeroDivisionError("a deliberate test crash")

    Testable.__name__ = "MiniTerminal"
    app.MiniTerminal = Testable


if __name__ == "__main__":
    if len(sys.argv) == 1:
        add_test_keys()
    sys.argv[0] = str(Path(sys.executable).with_name("mt"))
    runpy.run_path(sys.argv[0], run_name="__main__")
