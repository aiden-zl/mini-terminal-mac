"""Runs the real `mt` in a pseudo-terminal and types as a person would. All data is fake (fake_mt.py)."""
import fcntl
import json
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

import pyte
import pytest

FAKE = Path(__file__).with_name("fake_mt.py")
# mt runs under a shell, as in real life. macOS cuts the terminal off when its first process ends.
SHELL = 'trap : INT; "$@"; echo "[exit $?]"; read wait'
KEYS = {"enter": "\r", "esc": "\x1b", "up": "\x1b[A", "down": "\x1b[B", "pgup": "\x1b[5~", "pgdn": "\x1b[6~",
        "ctrl+c": "\x03", "ctrl+q": "\x11", "ctrl+s": "\x13", "f11": "\x1b[23~", "f12": "\x1b[24~"}
ACCOUNTS = [{"label": "personal", "email": "me@example.com"}]
SETTINGS = {"city": {"name": "Seattle", "lat": 1, "lon": 2}, "accounts": ACCOUNTS,
            "calendars": [{"label": "school"}]}
# Each mode the app may switch on, and what must switch it off again before the shell returns.
MODES = {"alternate screen": "1049", "mouse": "1000", "all mouse moves": "1003", "paste": "2004", "focus": "1004"}


def own_terminal() -> None:
    """Runs in the new process, so that Ctrl+C reaches it even if pytest itself ignores Ctrl+C."""
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    signal.signal(signal.SIGINT, signal.SIG_DFL)


class NotSeen(Exception):
    """Not an AssertionError, so a slow or broken test is never taken for a known problem."""


class Screen(pyte.Screen):
    """pyte's own display crashes while only half of a wide character has been drawn over."""

    @property
    def display(self) -> list[str]:
        def draw(line):
            wide = False
            for x in range(self.columns):
                cell = line[x].data
                if not wide or cell:  # a wide character's second cell is empty
                    yield cell or " "
                wide = bool(cell) and pyte.screens.wcwidth(cell[0]) == 2
        return ["".join(draw(self.buffer[y])) for y in range(self.lines)]


class Terminal:
    def __init__(self, home: Path, *args: str, size=(100, 30)):
        self.home, self.raw = home, b""
        self.screen = Screen(*size)
        self.stream = pyte.ByteStream(self.screen)
        self.master, slave = pty.openpty()
        self.before = termios.tcgetattr(slave)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", size[1], size[0], 0, 0))
        env = {k: v for k, v in os.environ.items() if k not in ("COLUMNS", "LINES", "NO_COLOR", "PYTEST_CURRENT_TEST")}
        env |= {"MINI_TERMINAL_HOME": str(home), "TERM": "xterm-256color", "LANG": "en_US.UTF-8"}
        self.slave = slave  # kept open, so its settings can be read after the app has gone
        self.app = subprocess.Popen(
            ["/bin/sh", "-c", SHELL, "sh", sys.executable, str(FAKE), *args], stdin=slave, stdout=slave, stderr=slave, env=env,
            start_new_session=True, preexec_fn=own_terminal)

    # ---- reading ----
    def pump(self, seconds: float = .02) -> bool:
        if not select.select([self.master], [], [], seconds)[0]:
            return False
        data = os.read(self.master, 65536)
        if not data:
            return False
        self.raw += data
        # Queries and keyboard modes that pyte would print or misread. They draw nothing.
        self.stream.feed(re.sub(rb"\x1b\[[<>=?][\d;]*(?:u|\$p|m)", b"", data))
        return True

    @property
    def text(self) -> str:
        return "\n".join(self.screen.display)

    def see(self, wanted: str, gone: str | None = None, timeout: float = 10) -> str:
        """Wait until the screen shows `wanted` and no longer shows `gone`."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.pump()
            if wanted in self.text and (gone is None or gone not in self.text):
                self.settle()
                if wanted in self.text:
                    return self.text
        raise NotSeen(f"never saw {wanted!r}{f' without {gone!r}' if gone else ''}:\n{self.text}")

    def settle(self, quiet: float = .06) -> None:
        end = time.monotonic() + 2
        while self.pump(quiet) and time.monotonic() < end:
            pass

    def column(self, text: str) -> int:
        """The screen column where text starts, counting wide characters as two."""
        for line in self.screen.buffer.values():
            cells = [line[x].data for x in range(self.screen.columns)]
            for x in range(len(cells)):
                if cells[x] and "".join(cells[x:]).startswith(text):
                    return x
        raise AssertionError(f"{text!r} isn't on screen:\n{self.text}")

    def actions(self, kind: str = "") -> list:
        log = self.home / "actions.log"
        found = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
        return [a for a in found if a[0].startswith(kind)]

    # ---- typing ----
    def key(self, *names: str) -> None:
        for name in names:
            os.write(self.master, KEYS.get(name, name).encode())
            if name == "esc":
                self.settle(.2)  # a lone Esc is only told apart from an escape code by time
        self.settle()

    def line(self, text: str) -> None:
        os.write(self.master, text.encode() + b"\r")

    def paste(self, text: str) -> None:
        os.write(self.master, b"\x1b[200~" + text.encode() + b"\x1b[201~")
        self.settle()

    def resize(self, columns: int, rows: int) -> None:
        self.screen.resize(rows, columns)
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
        os.killpg(self.app.pid, signal.SIGWINCH)
        self.settle(.3)

    # ---- leaving ----
    def wait(self, timeout: float = 10) -> int:
        """Wait for the shell to come back, and return mt's exit code."""
        self.see("[exit ", timeout=timeout)
        return int(re.search(r"\[exit (\d+)\]", self.text)[1])

    def check_restored(self) -> None:
        """The shell must get back an ordinary terminal."""
        assert termios.tcgetattr(self.slave) == self.before, "typing would not show or work normally"
        for name, mode in MODES.items():
            on, off = (self.raw.rfind(f"\x1b[?{mode}{c}".encode()) for c in "hl")
            assert on <= off, f"{name} was left on"
        assert self.raw.rfind(b"\x1b[?25l") <= self.raw.rfind(b"\x1b[?25h"), "the cursor was left hidden"

    def end(self) -> None:
        if self.app.poll() is None:
            os.killpg(self.app.pid, signal.SIGKILL)
        os.close(self.master)  # before waiting: a process can't end while its output is unread
        os.close(self.slave)
        self.app.wait(10)


@pytest.fixture
def mt(tmp_path):
    started = []

    def start(*args, size=(100, 30), settings=SETTINGS):
        if settings:
            (tmp_path / "config.json").write_text(json.dumps(settings))
        started.append(Terminal(tmp_path, *args, size=size))
        if not args:
            started[-1].see("open gmail, open weather")
        return started[-1]

    yield start
    for terminal in started:
        if terminal.app.returncode is None:
            terminal.end()


def open_chat(terminal, number="1"):
    terminal.line("open discord")
    terminal.see("discord (40)")
    terminal.line(number)
    terminal.see("See you at 6")


# ---- commands ----
def test_every_command_in_help(mt):
    t = mt()
    for app, wanted in (("today", "Sam Lee: Lunch on Thursday?"), ("gmail", "Lunch on Thursday?"), ("calendar", "Standup @ Zoom"),
                        ("weather", "feels like 48"), ("instagram", "instagram (40)"),
                        ("discord", "discord (40)")):
        t.line(f"open {app}")
        t.see(wanted)
    t.line("open dm with riley")
    t.see("discord / Riley")
    t.line("/refresh")
    t.see("Type a message", gone="Opening")
    t.line("/back")
    t.see("discord (40)")
    t.line("5")
    t.see("See you at 6")
    t.line("/close")
    t.see("mini terminal")
    t.line("open gmail")
    t.see("gmail (25)")
    t.line("3")
    t.see("reply, back or close")
    t.line("back")
    t.see("gmail (25)")
    t.line("refresh")
    t.see("gmail (25)", gone="Loading")
    t.line("close")
    t.see("mini terminal")
    t.line("city Boston")
    t.see("Boston, Washington")
    t.line("help")
    t.see("close shows every command, and closes weather.")
    t.line("open discord")
    t.see("discord (40)")
    t.line("5")
    t.see("See you at 6")
    t.line("/help")
    t.see("Commands here: /back, /refresh, /close or /quit.")
    t.see("See you at 6")
    t.line("/quit")
    assert t.wait() == 0
    t.check_restored()
    assert t.actions("sent") == []
    assert t.actions("start") == [["start", "instagram"], ["start", "discord"], ["start", "discord"]]
    assert t.actions("close") == [["close", "instagram"], ["close", "discord"], ["close", "discord"]]


def test_mistakes_are_explained(mt):
    t = mt()
    for typed, answer in (("opne gmail", "I don't know 'opne gmail'"), ("7", "Nothing is open yet."),
                          ("reply", "Open an email first"), ("close gmail", "gmail isn't open."),
                          ("open dm with sam", "Open discord, instagram or linkedin first"),
                          ("open mail", "There's no app called 'mail'"),
                          ("city Nowhere", "Couldn't find a city called 'Nowhere'")):
        t.line(typed)
        t.see(answer)
    t.line("OPEN GMAIL")
    t.see("gmail (25)")
    for number in ("0", "26"):
        t.line("close")
        t.see("mini terminal")
        t.line("open gmail")
        t.see("Type a number")
        t.line(number)
        t.see("Pick a number from 1 to 25.")
    t.line("close")
    t.see("mini terminal")
    t.line("open discord")
    t.see("discord (40)")
    t.line("open dm with sam")
    t.see("2 chats match 'sam'")
    assert t.actions("read") == t.actions("sent") == []


def test_long_list_with_arrow_keys(mt):
    t = mt(size=(60, 20))
    t.line("open gmail")
    t.see("gmail (25)")
    t.key(*["down"] * 24)
    t.see("Person 25")
    t.key("enter")
    t.see("Person 25 <p25@example.com>")
    for _ in range(8):
        t.key("pgdn")
    t.see("Last line")
    assert t.actions() == [["read mail", 25]]
    assert b"\x1b]0;hacked" not in t.raw, "an email renamed the window"
    t.key("esc")
    t.see("gmail (25)")


@pytest.mark.parametrize("size", [(60, 20), (80, 24), (220, 70)])
def test_every_screen_fits_the_window(mt, size):
    t = mt(size=size)
    for typed, wanted in (("open gmail", "gmail (25)"), ("2", "田中さくら <sakura"), ("open calendar", "Standup"),
                          ("open weather", "Seattle"), ("open discord", "discord (40)"), ("3", "See you at 6")):
        t.line(typed)
        t.see(wanted)
        assert t.screen.display[0].strip(), "the title line is missing"
        assert "▁▁▁▁" in t.screen.display[-1], "the input box isn't at the bottom"
        assert "▎" in t.screen.display[-2]


# ---- chats and replies ----
def test_chat_sends_once_and_only_what_was_typed(mt):
    t = mt()
    open_chat(t, "3")
    t.line("明日ね 🍜")
    t.see("Sent to 田中さくら.")
    t.see("明日ね")
    t.line("/bogus")
    t.see("Not sent: that isn't a command.")
    t.key(*["\x7f"] * 6, "left here")
    t.key("esc")
    t.see("discord (40)")
    t.line("1")
    t.see("discord / Sam Lee")
    assert "left here" not in t.text
    t.line("fail")
    t.see("Not confirmed: your message to Sam Lee may or may not have been sent.")
    assert t.actions("sent") == [["sent dm", "discord", "田中さくら", "明日ね 🍜"],
                                 ["sent dm", "discord", "Sam Lee", "fail"]]


def test_reply_paste_cancel_resize_and_send(mt):
    t = mt()
    t.line("open gmail")
    t.see("gmail (25)")
    t.line("1")
    t.see("reply, back or close")
    t.line("reply")
    t.see("Ctrl+S sends")
    t.paste("one\ntwo\nthree")
    t.key("esc")
    t.see("Not sent. Type reply to pick the draft back up.")
    t.line("reply")
    t.see("three")
    t.key("ctrl+c")
    t.resize(60, 20)
    t.see("three")
    assert t.actions("sent") == []
    t.key("ctrl+s")
    t.see("Sent.")
    assert t.actions("sent") == [["sent mail", "Sam Lee <sam@example.com>", "one\ntwo\nthree\n"]]


def test_resizing_keeps_unsent_text(mt):
    t = mt()
    open_chat(t)
    t.key("half typed")
    t.resize(20, 6)  # too small to use, but it must recover
    for size in ((60, 20), (220, 70), (100, 30)):
        t.resize(*size)
        t.see("half typed")
    t.see("discord / Sam Lee")
    assert t.actions("sent") == []


def test_signed_out_and_broken_account(mt):
    t = mt(settings=SETTINGS | {"accounts": [*ACCOUNTS, {"label": "jobs", "email": "broken@example.com"}]})
    t.line("open gmail")
    t.see("! jobs: [AUTHENTICATIONFAILED]")
    t.see("Lunch on Thursday?")
    (t.home / "signed-out").touch()
    t.line("open discord")
    t.see("Type quit, then run:")
    assert t.actions("close") == [["close", "discord"]]


# ---- leaving ----
def test_ctrl_c_explains_and_ctrl_q_warns_during_a_send(mt):
    t = mt()
    t.key("ctrl+c")
    t.see("Press ctrl+q to quit")
    open_chat(t)
    t.line("slow")
    t.see("Sending to Sam Lee...")
    t.key("ctrl+q")
    t.see("Still sending to Sam Lee.")
    t.key("ctrl+q")
    assert t.wait() == 0
    t.check_restored()
    assert t.actions("sent") == [["sent dm", "discord", "Sam Lee", "slow"]]
    assert t.actions("close") == [["close", "discord"]]


@pytest.mark.parametrize("what", ["list", "email"])
def test_quitting_while_gmail_loads_is_quick(mt, what):
    t = mt()
    (t.home / f"hang {what}").touch()
    t.line("open gmail")
    if what == "email":
        t.see("gmail (")
        t.line("2")
    t.see("Opening..." if what == "email" else "Loading...")
    t.line("quit")
    assert t.wait(timeout=4) == 0
    t.check_restored()


@pytest.mark.parametrize("problem, says", [("", ": Sent."), ("offline", ": NOT sent: offline. Its text wasn't saved."),
                                           ("maybe", "may have been sent")])
def test_quitting_lets_an_email_being_sent_finish_and_says_how_it_went(mt, problem, says):
    t = mt()
    (t.home / "slow post").write_text(problem)
    t.line("open gmail")
    t.see("gmail (")
    t.line("2")
    t.see("reply, back or close")
    t.line("reply")
    t.see("Ctrl+S sends")
    t.key("o", "k", "ctrl+s")
    t.see("Sending...")
    (t.home / "hang list").touch()  # a page that never loads mustn't cut it short
    t.line("open gmail")
    t.see("Loading...")
    t.line("quit")
    t.see("Still sending to")
    t.line("quit")
    t.see("Finishing your email to")
    assert not t.actions("sent mail") and t.wait() == 0
    assert says in " ".join(t.text.split())
    assert len(t.actions("sent mail")) == (not problem)
    t.check_restored()


def test_crash_leaves_the_terminal_usable(mt):
    t = mt()
    open_chat(t)
    t.key("f11")
    t.see("mini terminal had a problem and closed")
    t.wait()
    t.check_restored()
    assert t.actions("close") == [["close", "discord"]]


# ---- mt followed by a word ----
@pytest.mark.parametrize("args, typed, wanted, code", [
    (["help"], [], "mt setup", 0),
    (["bogus"], [], "mt setup", 0),
    (["login", "discord"], [], "Window closed.", 0),
    (["setup"], [("Setup is open in your browser", "ctrl+c")], "Cancelled.", 0),
    (["add-gmail"], [("address", "a@example.com\r"), ("Short", "x\r"), ("hidden", "s3cret\r")], "Connected x.", 0),
    (["add-gmail"], [("address", "broken@example.com\r"), ("Short", "x\r"), ("hidden", "s3cret\r")],
     "Nothing was saved.", 1),
    (["add-gmail"], [("address", "a@example.com\r"), ("Short", "x\r"), ("hidden", "ctrl+c")], "Cancelled.", 0),
    (["add-calendar"], [("Short", "x\r"), ("hidden", "https://calendar.example.com/s3cret\r")], "Connected x.", 0),
])
def test_shell_commands(mt, args, typed, wanted, code):
    t = mt(*args)
    for prompt, keys in typed:
        t.see(prompt)
        t.key(keys)
    assert t.wait() == code
    t.see(wanted)
    t.check_restored()
    assert b"s3cret" not in t.raw, "a hidden answer was shown"
    assert "s3cret" not in (t.home / "config.json").read_text()


def test_damaged_settings_are_explained(mt):
    (mt("help").home / "config.json").write_text("{")
    t = mt("add-gmail", settings=None)
    for prompt, keys in (("address", "a@example.com\r"), ("Short", "x\r"), ("hidden", "x\r")):
        t.see(prompt)
        t.key(keys)
    assert t.wait() == 1
    t.see("Your settings file is damaged.")


# ---- problems once found by using the app in a real terminal ----
def test_multi_line_paste_is_never_cut(mt):
    t = mt()
    open_chat(t)
    t.paste("one\ntwo\nthree")
    t.key("enter")
    end = time.monotonic() + 3
    while time.monotonic() < end and not t.actions("sent"):
        t.pump()
    assert [a[3] for a in t.actions("sent")] in ([], ["one\ntwo\nthree"])


def test_text_typed_after_enter_is_not_sent(mt):
    t = mt()
    open_chat(t)
    os.killpg(t.app.pid, signal.SIGSTOP)  # stands in for a busy moment
    for letter in "one\rtwo":
        t.key(letter)
    os.killpg(t.app.pid, signal.SIGCONT)
    t.see("Sent to Sam Lee.")
    assert [a[3] for a in t.actions("sent")] == ["one"]
    assert "two" in t.screen.display[-2], "what was typed after Enter was lost"


def test_chat_still_shows_new_messages_after_a_resize(mt):
    t = mt()
    open_chat(t)
    t.resize(100, 25)
    t.line("my newest message")
    t.see("Sent to Sam Lee.")
    assert "my newest message" in t.text


def test_chat_stays_at_the_end_through_resizes_but_not_while_reading_back(mt):
    t = mt()
    open_chat(t, "6")
    for size in ((60, 20), (100, 24), (45, 30), (100, 30)):
        t.resize(*size)
        t.see("See you at 6")
    t.key("pgup")
    t.see("Older message", gone="See you at 6")
    t.resize(90, 28)
    assert "See you at 6" not in t.text

def test_wrapped_text_cannot_pass_for_a_sender(mt):
    t = mt()
    open_chat(t, "6")
    t.see("You  9:50")
    for size in ((100, 30), (97, 30), (80, 24), (60, 20)):  # each wraps in a different place
        t.resize(*size)
        t.see("You  9:41")
        for y, line in enumerate(t.screen.display):
            if "You  9:50" in line or "xxx" in line:
                assert line.startswith(" " * 6), t.text
        assert t.column("You  9:41") == 2


def test_help_fits_the_default_mac_window(mt):
    t = mt(size=(80, 24))
    assert "In a chat, what you type is sent" in t.text
    assert "\n  start with a slash: /back  /dm sam  /show  /refresh  /close  /quit  /help" in t.text, "a line wrapped"
    assert "\n  close, quit       close what's open, or leave mini terminal" in t.text, "the end is cut off"


def test_each_list_item_takes_one_line(mt):
    t = mt()
    t.line("open gmail")
    t.see("gmail (25)")
    rows = [r for r in t.screen.display[2:] if r.strip()]
    assert all(re.match(rf" +{n} ", rows[n - 1]) for n in range(1, 6)), t.text


def test_columns_line_up_with_wide_names(mt):
    t = mt()
    t.line("open gmail")
    t.see("gmail (25)")
    assert t.column("来週の") == t.column("Lunch on")


def test_next_command_works_after_a_mistyped_one(mt):
    t = mt()
    open_chat(t)
    t.line("/bakc")
    t.see("Not sent: that isn't a command.")
    t.line("/back")
    end = time.monotonic() + 3
    while time.monotonic() < end and "/bakc/back" not in t.text and "discord (40)" not in t.text:
        t.pump()
    assert "discord (40)" in t.text


def test_quitting_does_not_silently_drop_a_draft(mt):
    t = mt()
    t.line("open gmail")
    t.see("gmail (25)")
    t.line("1")
    t.see("reply, back or close")
    t.line("reply")
    t.see("Ctrl+S sends")
    t.key("a long reply", "ctrl+q")
    end = time.monotonic() + 3
    while time.monotonic() < end and "[exit " not in t.text:
        t.pump()
    assert "[exit " not in t.text
    t.see("Press Esc first")
    t.key("esc")
    t.see("Type reply to pick the draft back up.")


def test_crash_reports_failure(mt):
    t = mt()
    t.key("f11")
    assert t.wait() == 1


def test_crash_message_is_short_and_private(mt):
    t = mt()
    open_chat(t)
    t.line("slow")
    t.see("Sending to Sam Lee...")
    t.key("half typed secret", "f11")
    t.wait()
    after = t.raw[t.raw.rfind(b"\x1b[?1049l"):].decode()
    assert "mini terminal had a problem and closed" in after and "Traceback" not in after
    assert "(ZeroDivisionError, fake_mt.py line " in after
    assert "deliberate" not in after and "secret" not in after and "textual" not in after
    assert len([x for x in after.splitlines() if x.strip()]) <= 5, after
    assert "may or may not have been sent" in after


def test_ctrl_c_does_not_cover_the_sending_warning(mt):
    t = mt(size=(80, 24))
    open_chat(t)
    t.line("slow")
    t.see("Sending to Sam Lee...")
    t.key("ctrl+q")
    warning = "Still sending to Sam Lee. Quit again to leave"
    t.see(warning)
    t.key("ctrl+c")
    t.see("Press ctrl+q to quit")
    assert warning in t.text


def test_closing_the_window_closes_the_dm_site(mt):
    t = mt()
    app = subprocess.run(["pgrep", "-P", str(t.app.pid)], capture_output=True, text=True).stdout.strip()
    open_chat(t)
    os.close(t.master)
    t.master = os.open(os.devnull, os.O_RDWR)
    end = time.monotonic() + 8
    while subprocess.run(["ps", "-p", app], capture_output=True).returncode == 0:
        if time.monotonic() > end:
            raise NotSeen("mt was still running")
        time.sleep(.05)
    assert t.actions("close") == [["close", "discord"]]


def test_being_ended_leaves_the_terminal_usable(mt):
    t = mt()
    subprocess.run(["pkill", "-TERM", "-P", str(t.app.pid)], check=True)
    t.wait()
    t.check_restored()
