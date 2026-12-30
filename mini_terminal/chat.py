"""The parts of the DM screen that don't draw: backend threads, name search, transcripts."""
import importlib
import queue
import re
import threading
import unicodedata
from contextlib import suppress

from rich.console import Console
from rich.text import Text
from textual.message import Message as Event

from .dm import Backend, Chat, Message, NotSent, NotSignedIn, StoppedBeforeSend
from .text import clean, one_line

BACKENDS = {"instagram": ("mini_terminal.instagram", "Instagram"),
            "discord": ("mini_terminal.discord_dm", "Discord"),
            "linkedin": ("mini_terminal.linkedin", "LinkedIn")}


INDENT = "    "
# Characters that count as printable but show nothing, or only an empty space.
BLANK = "\u200c\u200d\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180d\u180f\u2800\u3164\uffa0\ufe00-\ufe0f\U000e0100-\U000e01ef"


class NotConnected(RuntimeError):
    """This build has no backend for the site."""


def load(site: str) -> Backend:
    module, name = BACKENDS[site]
    try:
        found = importlib.import_module(module)
    except ModuleNotFoundError as e:
        if e.name == module:  # anything else is a real problem, such as a missing library
            raise NotConnected(f"{BACKENDS[site][1]} DMs aren't connected yet.") from None
        raise
    return getattr(found, name)()


class Done(Event):
    """Carries a finished job's result back to the UI thread."""

    def __init__(self, done, result, error):
        super().__init__()
        self.done, self.result, self.error = done, result, error


class Worker:
    """Runs every call for one site, in order, on one thread. Never retries anything."""

    def __init__(self, site: str, post):
        self.site, self.post = site, post
        self.backend: Backend | None = None
        self.jobs: queue.SimpleQueue = queue.SimpleQueue()
        self.refused: NotSignedIn | None = None
        self.refusals = 0
        self.thread = threading.Thread(target=self.loop, name=f"{site}-dms", daemon=True)
        self.thread.start()

    def run(self, call, done, wanted=lambda: True, start: bool = False) -> None:
        """Queue call(backend), then done(result, error) on the UI thread.

        A job that isn't wanted any more when its turn comes is skipped. Only a job with
        start=True, meaning the user asked to open the site, may launch the backend.
        """
        self.jobs.put((call, done, wanted, start, self.refusals))

    def close(self) -> None:
        """Close the backend once everything already queued is finished."""
        self.jobs.put("close")

    def stop(self, timeout: float) -> None:
        """Drop queued jobs, close the backend and end the thread. Blocks."""
        with suppress(queue.Empty):
            while True:
                self.jobs.get_nowait()
        self.jobs.put("stop")
        self.thread.join(timeout)

    def loop(self) -> None:
        while (job := self.jobs.get()) != "stop":
            if job == "close":
                self.shut()
                continue
            call, done, wanted, start, refusals = job
            if not wanted():
                continue
            result = error = None
            try:
                result = self.call(call, start, refusals)
            except Exception as e:
                error = e
            with suppress(RuntimeError):  # the app has already gone
                self.post(Done(done, result, error))
        self.shut()

    def call(self, call, start: bool, refusals: int):
        if refusals != self.refusals:  # queued before the site asked for a login
            raise StoppedBeforeSend(str(self.refused))
        try:
            if self.backend is None:
                if not start:
                    raise NotSent(f"{BACKENDS[self.site][1]} is closed. Open it again.")
                self.backend = load(self.site)
            return call(self.backend)
        except NotSignedIn as e:
            self.refused = e
            self.refusals += 1
            self.shut()  # leaves the Chrome profile free for `mt login`
            raise

    def shut(self) -> None:
        backend, self.backend = self.backend, None
        if backend:
            with suppress(Exception):
                backend.close()


def visible(name: str) -> str:
    """A name on one line, without blanks in front: they could make it look empty, or like message text."""
    return re.sub(rf"^[\s{BLANK}]+", "", one_line(name))


def chat_name(chat: Chat) -> str:
    return visible(chat.name) or "(no name)"


def fold(name: str) -> str:
    """Capitals don't matter, nor which of the two ways an accent is stored."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", visible(name)).casefold())


def find(chats: list[Chat], name: str) -> list[Chat]:
    """Chats with a word starting with this name. One without a name isn't found by what is shown instead."""
    wanted = fold(name)
    return [c for c in chats if wanted and starts_a_word(fold(c.name), wanted)]


def meant(chats: list[Chat], name: str) -> tuple[list[Chat], bool]:
    """The chats this name can stand for, and whether the first is certainly the one to open.

    That is one with exactly this name, or else the only person among those that match: a group has to be named in
    full, and a sign such as ( names nobody. A chat that may be a group (None) counts as neither.
    """
    if not any(fold(chat_name(c)) == fold(name) for c in chats):
        name = re.sub(r"""^\s*(["'“‘])(.*)["'”’]\s*$""", r"\2", name)
    exact = [c for c in chats if fold(chat_name(c)) == fold(name)]
    if exact:
        return exact, len(exact) == 1
    found = find(chats, name)
    maybe = [c for c in found if c.group is not True]
    if len(maybe) == 1 and maybe[0].group is False and any(char.isalnum() for char in name):
        return maybe, True
    return found, False


def starts_a_word(name: str, wanted: str) -> bool:
    in_word = False
    for i, char in enumerate(name):
        if not in_word and name.startswith(wanted, i):
            return True
        # Accents, vowel signs and joiners belong to the letter before them, if there is one.
        if char not in "\u200c\u200d" and unicodedata.category(char) not in ("Mn", "Mc"):
            in_word = char.isalnum()
    return False


def sender(message: Message) -> str:
    """Who wrote a message. A name that could pass for the user or for the app's own notes is quoted."""
    if message.mine:
        return "You"
    name = visible(message.sender) or "(unknown)"
    seen = re.sub(f"[{BLANK}]", "", unicodedata.normalize("NFKC", name)).casefold()
    return f'"{name}"' if re.match(r"[\W_]*(!|you(?![^\W_]))", seen) else name


def added(before: list[Message], now: list[Message]) -> list[Message]:
    """The messages below the last one known. Nothing if that one is gone, as after scrolling: older ones may show instead."""
    for i in range(len(now) - 1, -1, -1):
        if before and now[i] == before[-1]:
            return now[i + 1:]
    return []


def transcript(messages: list[Message], unconfirmed: list[str], not_sent: list[str] = ()) -> str:
    def indented(text: str) -> str:  # so a message can't fake a line from someone else
        return INDENT + clean(text).replace("\n", f"\n{INDENT}")

    lines = []
    for m in messages:
        when = one_line(m.when)
        lines.append(f"{sender(m)}{f'  {when}' if when else ''}\n{indented(clean(m.text).strip() or '(no text)')}")
    lines += [f"! Not confirmed as sent\n{indented(text)}" for text in unconfirmed]
    lines += [f"! Not sent\n{indented(text)}" for text in not_sent]
    return "\n\n".join(lines) or "No messages yet."


def wrap(page: str, width: int) -> str:
    """Wrap a transcript, indenting every line that carries on from another."""
    room, console, lines = max(2, width - len(INDENT)), Console(width=width), []
    for line in page.split("\n"):
        indented = line.startswith(INDENT)
        parts = Text(line.removeprefix(INDENT)).wrap(console, room, overflow="fold")
        lines += [INDENT * (indented or i > 0) + part.plain for i, part in enumerate(parts)]
    return "\n".join(lines)
