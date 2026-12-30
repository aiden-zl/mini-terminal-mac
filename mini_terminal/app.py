import asyncio
import functools
import math
import os
import re
import signal
import sys
import threading
import time
import traceback
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path

from rich.cells import cell_len, set_cell_size
from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import ContentSwitcher, Input, OptionList, Static, TextArea
from textual.widgets.input import Selection

from . import cal, chat, config, front, mail, today, weather
from .dm import Chat, Message, NotSent, NotSignedIn, StoppedBeforeSend
from .text import clean, one_line

DMS = tuple(chat.BACKENDS)
CALENDARS = {"calendar": "agenda", "week": "week", "free": "free"}  # what to open: its function in cal.py
APPS = ("today", "gmail", *CALENDARS, "weather", *DMS)
POLL_SECONDS = 2
REPEAT = 0.5  # seconds within which a second press may be the same one, or made before reading the answer
NARROW = 60  # columns; below this, lists leave some things out
UNTIL_DISMISSED = 10 ** 6  # seconds a pop-up stays, if it must be seen
CHOOSE = "Type a number to choose, or back."
PROMPT = "open gmail, open weather, help"
CHAT_PROMPT = "Type a message, /help or /back"
CHAT_COMMANDS = "/back, /refresh, /close or /quit"
HELP = """\
In a chat, what you type is sent when you press Enter. Commands there
start with a slash: /back  /dm sam  /show  /refresh  /close  /quit  /help

today             weather, calendar and newest email on one page
open gmail        important unread and starred email, all accounts
open calendar     today and tomorrow. Also: open week, open free (time)
open weather      next 24 hours. To set your city: city Seattle
open discord      your DMs. Also: open instagram, open linkedin
dm sam            your chat with sam, once one of those is open
more              older chats, if Instagram has some that aren't listed
3                 open item 3 in a list (or use the arrows and Enter)
reply             reply to the email you're reading
email sam         write a new email, once gmail is open (or an address)
back, refresh     return to the list, or load what's open again
close, quit       close what's open, or leave mini terminal"""


def background(daemon: bool = True):
    """Run a method on its own thread. Quitting doesn't wait for it, but lets one with daemon=False finish."""
    def wrap(method):
        @functools.wraps(method)
        def start(self, *args) -> None:
            self.jobs = [job for job in self.jobs if job.is_alive()]
            self.jobs.append(threading.Thread(target=method, args=(self, *args), daemon=daemon))
            self.jobs[-1].start()
        return start
    return wrap


def number(digits: str) -> int:
    """Python refuses to read very long numbers. No list is that long."""
    return int(digits.lstrip("0")[:9] or 0)


def quoted(name: str) -> str:
    """A name the user typed, short enough to leave room for what is said about it."""
    return repr(today.cut(name, 30))


def matching(found: list[Chat], name: str) -> str:
    return f"{len(found)} chats match {quoted(name)}. Pick one" if len(found) > 1 else f"Found {quoted(name)}. Press Enter to open it"


class Shown:
    """When something was drawn. Until then, no key press can be the user's answer to it."""
    at = math.inf


class InOrder:
    """Textual hands Backspace and the like up to the app before anything happens, so the letters after them, or an
    Enter, would overtake them."""

    async def _on_key(self, event) -> None:
        for binding in self._bindings.key_to_bindings.get(event.key, ()):
            if await self.app.run_action(binding.action, self):
                event.prevent_default()
                event.stop()
                return


class Writing(InOrder, TextArea):
    """The text of an email."""


class OneLine(InOrder, Input):
    """Textual's own keeps only the first line of a paste, without a word."""

    def _on_paste(self, event) -> None:
        event.prevent_default()
        event.stop()
        self.paste(event.text)

    def action_paste(self) -> None:
        self.paste(self.app.clipboard)

    def paste(self, text: str) -> None:
        lines = [line for line in text.splitlines() if line.strip()]
        if len(lines) > 1:
            self.refuse(f"Not pasted: that has {len(lines)} lines, and only one fits here.")
        elif lines:
            self.replace(lines[0], *self.selection)

    def refuse(self, why: str) -> None:
        self.screen.query_one("#hint", Static).update(why)


class Command(OneLine):
    """The input line. Textual's own handles Enter after any letters already waiting behind it, so
    they would be sent too."""

    async def _on_key(self, event) -> None:
        if isinstance(self.app.screen, Reply):  # typed before the box for an email had opened
            event.prevent_default()
            event.stop()
            self.app.screen.ahead.append(event)
        elif event.key == "enter":
            event.prevent_default()
            event.stop()
            with self.app.handling(event.time):
                await self.action_submit()

    def _on_paste(self, event) -> None:
        if isinstance(self.app.screen, Reply):
            event.prevent_default()
            event.stop()
            self.app.screen.ahead.append(event)
        else:
            super()._on_paste(event)

    async def action_submit(self) -> None:
        # Called directly, not posted: the box must be dealt with before the next letter lands in it.
        self.app.on_input_submitted(self.Submitted(self, self.value))

    def refuse(self, why: str) -> None:
        self.app.say(f"{why} Nothing was sent. Paste one line at a time.")


def recipients(to) -> str:
    """Every address. Their names are chosen by others, and long ones would push the addresses off the screen."""
    shown = [f"{set_cell_size(name, 24).strip() if cell_len(name) > 24 else name} <{one_line(a.addr_spec)}>".strip()
             for a in to.addresses for name in [chat.visible(a.display_name)]]
    return f"{len(shown)} addresses: {', '.join(shown)}" if len(shown) > 1 else shown[0]


class Transcript(Text):
    """A chat, or the page for today. Only a sender's name, or a part's, may start at the left edge, however
    the lines wrap."""


class Page(VerticalScroll):
    """Once at its end, it stays there as the text or the window changes, until the user scrolls up.

    Textual's anchor() is meant for this, but it pushes a page shorter than the window down."""
    following = False

    def scroll_end(self, **options) -> None:
        self.following = True
        super().scroll_end(**options)

    def release_anchor(self) -> None:  # Textual calls this for every other kind of scrolling
        super().release_anchor()
        self.following = False

    def watch_scroll_y(self, old: float, new: float) -> None:
        super().watch_scroll_y(old, new)
        if new >= self.max_scroll_y > 0:
            self.following = True

    def on_resize(self) -> None:
        self.call_after_refresh(self.follow)

    def follow(self) -> None:
        if self.following:
            super().scroll_end(animate=False, immediate=True)


class Body(Static):
    """The page's text. It wraps a Transcript itself, because Static can't indent wrapped lines."""
    transcript: Transcript | None = None
    fitted = 0

    def update(self, content="", *, layout: bool = True) -> None:
        self.transcript = content if isinstance(content, Transcript) else None
        self.styles.text_wrap = "nowrap" if self.transcript else "wrap"
        self.styles.text_overflow = "clip" if self.transcript else "fold"
        super().update(self.fit() if self.transcript else content, layout=layout)

    def on_resize(self) -> None:
        self.call_after_refresh(self.refit)  # a new layout asked for during this one would be lost

    def refit(self) -> None:
        if self.transcript and self.content_size.width != self.fitted:
            super().update(self.fit())
        self.parent.on_resize()

    def fit(self) -> Text:
        self.fitted = self.content_size.width
        if not self.fitted:  # not on screen yet; on_resize follows
            return self.transcript
        return Text(chat.wrap(self.transcript.plain, self.fitted))


class Reply(ModalScreen):
    CSS = """
    Reply { align: center middle; background: $background; }  /* bits of the page would stick out */
    Reply TextArea { width: 80%; height: 1fr; max-height: 60%; border: round $accent; }
    Reply Static { width: 80%; height: auto; }
    Reply VerticalScroll { width: 80%; height: auto; max-height: 40%; }
    Reply VerticalScroll:focus { background: $boost; }
    Reply VerticalScroll Static { width: 100%; }
    """
    AUTO_FOCUS = ""  # start() does it, once every earlier key is known
    BINDINGS = [Binding("ctrl+s", "send", priority=True), Binding("escape", "cancel", priority=True),
                Binding("tab", "app.focus_next", priority=True), Binding("shift+tab", "app.focus_previous", priority=True)]
    HINT = "Ctrl+S sends. Esc cancels and keeps your draft."

    def __init__(self, title: str, draft: str = ""):
        super().__init__()
        self.heading, self.draft = title, draft
        self.ahead: list = []  # keys and pastes that reached the command line, made before this box opened
        self.held: list | None = []  # later ones, while they must wait for those before them. None: nothing waits
        self.opened: Shown | None = None
        self.begun = False  # whether anything was typed

    def compose(self) -> ComposeResult:
        yield VerticalScroll(Static(Text(self.heading)))
        yield Writing(self.draft)
        yield Static(self.HINT, id="hint")

    def first_box(self) -> Input | TextArea:
        return self.query_one(TextArea)

    def on_mount(self) -> None:
        self.opened = self.app.shown()
        self.call_after_refresh(self.about_heading)
        self.app.query_one("#command").call_later(self.start)  # it may still have earlier keys to hand over

    def about_heading(self) -> None:
        if self.query_one(VerticalScroll).max_scroll_y:
            self.query_one("#hint", Static).update(f"{self.HINT} Shift+Tab, then the arrows, shows every address.")

    async def start(self) -> None:
        self.set_focus(self.first_box())
        self.held = self.ahead + self.held
        await self.release()

    async def release(self) -> None:
        """Pass on the keys held back, up to one that must itself wait for those before it."""
        waiting, self.held = self.held, None
        while waiting and self.held is None:
            await self.app.press(waiting.pop(0))
        if self.held is not None:
            self.held += waiting

    def takes(self, event) -> bool:
        """Whether a key or paste goes on to the box. It is given to whatever has the focus at this moment, so
        nothing here may move the focus later on."""
        key = "paste" if isinstance(event, events.Paste) else event.key
        if key == "enter" and not self.begun and self.app.since(self.opened) < REPEAT:
            return False  # a second press of the one that opened this
        self.begun = True
        if not isinstance(self.focused, Input | TextArea) and (key in ("paste", "enter", "backspace") or event.is_printable):
            self.set_focus(self.query_one(TextArea))  # typing always goes to the email
        return True

    def after_typing(self, action) -> None:
        """Ctrl+S and Esc overtake letters still waiting for the boxes, which would be left out of the email."""
        self.held, pressed = [], self.app.pressed

        async def act() -> None:
            with self.app.handling(pressed):
                action()
            await self.release()
        for box in self.query("Input, TextArea"):
            act = functools.partial(box.call_later, act)
        act()

    def action_send(self) -> None:
        self.after_typing(self.send)

    def action_cancel(self) -> None:
        self.after_typing(self.cancel)

    def result(self) -> tuple:
        return (self.query_one(TextArea).text,)

    def why_not(self) -> str:
        """Why this can't be sent now, if it can't."""
        if self.app.since(self.opened) < 0:
            return "Not sent: this had only just opened. Check who it goes to, then press Ctrl+S again."
        return "" if self.query_one(TextArea).text.strip() else "Not sent: the email is empty. Esc closes it."

    def send(self) -> None:
        if why := self.why_not():
            self.query_one("#hint", Static).update(why)
        else:
            self.dismiss((True, *self.result()))

    def cancel(self) -> None:
        if not self.app.dismiss_warnings():
            self.dismiss((False, *self.result()))


class NewEmail(Reply):
    CSS = Reply.CSS.replace("Reply", "NewEmail") + "NewEmail Input { width: 80%; }"
    BINDINGS = [Binding("enter", "next_box", priority=True)]
    HINT = "Tab moves between the boxes. Ctrl+S sends. Esc cancels and keeps your draft."

    def __init__(self, title: str, subject: str = "", draft: str = ""):
        super().__init__(title, draft)
        self.subject = subject
        self.warned: Shown | None = None  # when the missing subject was asked about

    def compose(self) -> ComposeResult:
        yield VerticalScroll(Static(Text(self.heading)))
        yield OneLine(self.subject, placeholder="Subject")
        yield Writing(self.draft)
        yield Static(self.HINT, id="hint")

    def first_box(self) -> Input | TextArea:
        return self.query_one(Input)

    def check_action(self, action, parameters):
        return action != "next_box" or isinstance(self.focused, Input)  # elsewhere Enter starts a new line

    def action_next_box(self) -> None:
        self.set_focus(self.query_one(TextArea))

    def result(self) -> tuple:
        return self.query_one(Input).value, *super().result()

    def why_not(self) -> str:
        if why := super().why_not():
            return why
        if self.query_one(Input).value.strip() or self.warned and self.app.since(self.warned) >= REPEAT:
            return ""
        # Any sooner is the same press, or one made before the question could be read.
        self.warned = self.warned or self.app.shown()
        return "No subject. Add one, or press Ctrl+S again to send without it."


class MiniTerminal(App):
    CSS = """
    #title { height: 1; background: $accent; color: $text; padding: 0 1; }
    #status { height: auto; max-height: 4; color: $text-muted; padding: 0 1; }
    #body { height: 1fr; }
    #page, #list { height: 1fr; padding: 1 2; border: none; }
    #page { scrollbar-gutter: stable; }
    #list { text-wrap: nowrap; text-overflow: ellipsis; }
    ToastRack { dock: top; align: right top; }  /* the status line at the bottom has the warnings */
    """
    BINDINGS = [
        Binding("up", "move(-1)", priority=True, show=False),
        Binding("down", "move(1)", priority=True, show=False),
        Binding("pageup", "page(-1)", priority=True, show=False),
        Binding("pagedown", "page(1)", priority=True, show=False),
        Binding("escape", "escape", show=False),
    ]
    ENABLE_COMMAND_PALETTE = False

    def __init__(self):
        super().__init__()
        self.cfg = config.load()
        self.opened: str | None = None
        self.mails: list[mail.Mail] = []
        self.inbox: int | None = None  # the ticket of the last visit to gmail
        self.inbox_begun = False  # whether that visit has listed anything yet
        self.inbox_note = ""  # accounts that failed, are still to come, or have more than is listed
        self.inbox_errors: list[str] = []
        self.waiting: list[str] = []  # names of the accounts still to come
        self.parts: dict[str, str] = {}  # of the page for today, once loaded
        self.reading = None  # (Mail, full message)
        self.contacts: list[mail.Contact] = []  # listed on screen, to choose who to write to
        self.new_drafts: dict[tuple, tuple[str, str]] = {}  # (account, address) -> subject, text
        self.drafts: dict[tuple, str] = {}
        self.replying: dict[tuple, str] = {}  # draft key -> recipient of an email, until its result is known
        self.drafted: dict[tuple, tuple] = {}  # (Mail, full message) of those with a reply not sent yet, kept in the list
        self.outcomes: dict[tuple, Exception | None] = {}  # how each email went, if the app closed before hearing it
        self.unsure: set[tuple] = set()  # drafts that may already have been sent
        self.listed: Shown | None = None  # a list the user hasn't moved in or chosen from since the last command
        self.opening: int | None = None  # the ticket of an email being opened
        self.loading = False
        self.city_ticket = 0
        self.ticket = 0  # raised on every navigation, so late results are ignored
        self.workers_dm: dict[str, chat.Worker] = {}
        self.all_chats: list[Chat] = []
        self.chats: list[Chat] = self.all_chats  # the ones listed on screen
        self.older = False  # whether the site can load older chats than those
        self.read_chats: set[str] = set()
        self.chat: Chat | None = None  # the open chat
        self.chat_ready = False  # nothing can be sent until the chat has opened
        self.chat_shown = Shown()
        self.problem = ""  # why the open chat can't be used; its page stays, or typing there would become commands
        self.login_page = ""  # shown after that chat is left, if the site wants a login
        self.messages: list[Message] = []
        self.poll_timer = None
        self.poll_ticket: int | None = None  # set while a poll is queued or running
        self.sending: dict[str, Chat] = {}  # site -> chat; one send at a time per site
        self.unsent: dict[tuple, str] = {}  # (site, chat id) -> text left in the input
        self.unconfirmed: dict[tuple, list[str]] = {}
        self.not_sent: dict[tuple, list[str]] = {}  # shown in the chat, in case the text left the input
        self.warned: tuple | None = None  # (site, chat id, text, Shown) of the last question whether to send it
        self.clock = time.monotonic
        self.undrawn: list[Shown] = []  # what no frame has shown yet
        self.pressed: float | None = None  # when the key now being handled was pressed
        self.quit_asked: tuple | None = None  # (what quitting would cut off or lose, Shown) of the last question about it
        self.jobs: list[threading.Thread] = []

    def compose(self) -> ComposeResult:
        yield Static(id="title")
        with ContentSwitcher(id="body", initial="page"):
            with Page(id="page", can_focus=False):
                yield Body(id="text")
            yield OptionList(id="list")
        yield Static(id="status")
        yield Command(placeholder=PROMPT, id="command")

    def on_mount(self) -> None:
        self.query_one("#list").can_focus = False
        self.query_one("#command").focus()
        front.typing = lambda: self.app_focus
        self.go_home()
        # Closing the Terminal window, or being ended by another program, must still close the DM site
        # and put the terminal back. Not possible, or needed, outside the main thread.
        with suppress(NotImplementedError, RuntimeError, ValueError):
            for sign in (signal.SIGHUP, signal.SIGTERM):
                asyncio.get_running_loop().add_signal_handler(sign, self.exit, None, 128 + sign)

    # ---- when a key was pressed, however busy the app was ----
    async def on_event(self, event: events.Event) -> None:
        if not isinstance(event, (events.Key, events.Paste)) or event.is_forwarded:
            await super().on_event(event)
        elif isinstance(self.screen, Reply) and self.screen.held is not None:
            self.screen.held.append(event)
        else:
            await self.press(event)

    async def press(self, event: events.Key | events.Paste) -> None:
        """Give a key or a paste to what has the focus now. A copy, as Textual handles each only once."""
        copy = events.Paste(event.text) if isinstance(event, events.Paste) else events.Key(event.key, event.character)
        copy.time = event.time
        with self.handling(event.time):
            if not isinstance(self.screen, Reply) or self.screen.takes(copy):
                await super().on_event(copy)

    def in_turn(self, action, *args) -> None:
        """These keys overtake letters and Enters still waiting for the command line, so they queue behind them."""
        pressed = self.pressed

        def act() -> None:
            with self.handling(pressed):
                action(*args)
        self.query_one("#command").call_later(act)

    @contextmanager
    def handling(self, pressed: float | None):
        self.pressed = pressed
        try:
            yield
        finally:
            self.pressed = None

    def shown(self) -> Shown:
        """For what has just been put on the screen. It counts only once it is really drawn."""
        new, now = Shown(), self.clock()
        self.undrawn.append(new)

        def drawn() -> None:
            if new in self.undrawn:  # it looked the same as before, so no frame was needed
                self.undrawn.remove(new)
                new.at = now
        self.call_after_refresh(drawn)
        return new

    def _display(self, screen, renderable) -> None:
        # The first frame with everything in it. More can follow at once, long before Textual says that it has finished.
        if self.undrawn and renderable is not None and not any(
                w._layout_required or w._repaint_required for w in screen.walk_children()):
            for new in self.undrawn:
                new.at = self.clock()
            self.undrawn.clear()
        super()._display(screen, renderable)

    def since(self, what: Shown) -> float:
        """Seconds from when the user could first see it to the key press being handled. Below 0: pressed before."""
        waited = 0 if self.pressed is None else time.monotonic() - self.pressed
        return self.clock() - waited - what.at

    # ---- drawing ----
    def prompt(self) -> str:
        """What can be typed here, short enough for a small window."""
        if self.chat:
            return CHAT_PROMPT
        if self.contacts or self.chats is not self.all_chats:
            return "a number, back, close, help"
        if self.reading:
            return "reply, back, refresh, close, help"
        if self.opened and self.list_showing():
            return "a number, " + ("refresh, close, help" if self.opened in DMS else "email sam, refresh, help")
        return "refresh, close, help" if self.opened else PROMPT

    def show(self, title: str, text: str, status: str = "") -> None:
        self.contacts, self.loading = [], False
        self.query_one("#title", Static).update(Text(title))
        self.query_one("#text", Static).update(Text(text))
        self.query_one("#page").scroll_home(animate=False, immediate=True)
        self.query_one("#body", ContentSwitcher).current = "page"
        self.query_one("#command", Input).placeholder = self.prompt()
        self.say(status)

    def say(self, text: str) -> None:
        self.warned = self.quit_asked = None  # whatever was asked there is gone, so nothing can be the answer to it
        self.query_one("#status", Static).update(Text(clean(text)))

    def pop_up(self, text: str) -> None:
        """For what must not be missed, when the status line belongs to something else or may be replaced."""
        self.notify(f"{text}\nPress Esc to dismiss this.", severity="warning", timeout=UNTIL_DISMISSED, markup=False)

    def status_is(self, text: str) -> bool:
        """Whether nothing has been said since."""
        return str(self.query_one("#status", Static).render()) == clean(text)

    def go_home(self) -> None:
        self.ticket += 1
        self.close_dms()
        mail.close()
        self.opened = self.reading = None
        self.show("mini terminal", f"{datetime.now():%A, %B} {datetime.now().day}\n\n{HELP}",
                  "The up and down arrow keys scroll.")

    def show_mails(self, highlight: int | None = None) -> None:
        self.reading = None
        if self.mails:
            self.show_rows(f"gmail ({len(self.mails)})", self.mail_rows(), self.inbox_note, highlight)
        else:
            where = " in what could be read" if self.inbox_note else ""  # with nothing listed, only errors are noted
            self.show("gmail", f"No important emails{where}.", self.inbox_note)

    def mail_rows(self, start: int = 0) -> list[Text]:
        return [self.mail_row(i, m) for i, m in enumerate(self.mails[start:], start + 1)]

    def mail_row(self, number: int, m: mail.Mail) -> Text:
        row = Text(f"{number:>2}  ")
        if self.size.width < NARROW:  # or nothing would be left of the subject
            row.append(set_cell_size(m.sender, 12) + "  ", style="bold")
        else:
            row.append(f"{mail.show_date(m.when, short=True):<9}")
            row.append(set_cell_size(m.account["label"], 9) + " ", style="cyan")
            row.append(set_cell_size(m.sender, 22) + "  ", style="bold")
        if self.draft_key(m) in self.drafted:
            row.append("Draft: ", style="bold")
        row.append(m.subject)
        return row

    def contact_row(self, number: int, c: mail.Contact) -> Text:
        """The name goes last: its owner chose it, and a long one would push the address off the screen."""
        draft = "Draft: " if "".join(self.new_drafts.get(self.new_key(c), ())).strip() else ""
        return Text.assemble(f"{number:>2}  ", (draft, "bold"), f"{c.address}  from {c.account['email']}  {c.name}")

    def redraw_mails(self) -> None:
        """Update the rows on screen without moving the highlight, the scrolling or the status line."""
        if self.opened == "gmail" and self.list_showing():
            box, row = self.query_one("#list", OptionList), self.contact_row if self.contacts else self.mail_row
            for i, item in enumerate(self.contacts or self.mails):
                box.replace_option_prompt_at_index(i, row(i + 1, item))

    def on_resize(self) -> None:
        self.call_after_refresh(self.redraw_mails)  # Textual only takes in the new size after this

    def show_rows(self, title: str, rows: list[Text], status: str = "", highlight: int | None = None,
                  contacts: list[mail.Contact] | None = None) -> None:
        """A list. An Enter pressed before it could be read is ignored."""
        self.contacts, self.loading = contacts or [], False
        self.listed = self.shown()
        command = self.query_one("#command", Input)
        if re.fullmatch(r"\s*(open\s+|load\s+)?\d+\s*", command.value, re.I):  # typed for what was here before
            command.value = ""
        box = self.query_one("#list", OptionList)
        box.clear_options()
        box.add_options(rows)
        box.highlighted = highlight or 0
        self.query_one("#title", Static).update(Text(title))
        self.query_one("#body", ContentSwitcher).current = "list"
        command.placeholder = self.prompt()
        self.say(status or "Type a number or press Enter to open.")

    # ---- keys ----
    def list_showing(self) -> bool:
        return self.query_one("#body", ContentSwitcher).current == "list"

    def check_action(self, action, parameters):
        # The reply box needs its own arrow keys.
        return action not in ("move", "page", "escape") or len(self.screen_stack) <= 1

    def action_move(self, step: int) -> None:
        self.in_turn(self.move, step)

    def action_page(self, step: int) -> None:
        self.in_turn(self.move_page, step)

    def move(self, step: int) -> None:
        if len(self.screen_stack) > 1:  # an email box opened meanwhile
            return
        if self.list_showing():
            self.listed = None
            box = self.query_one("#list", OptionList)
            box.action_cursor_down() if step > 0 else box.action_cursor_up()
        else:
            self.query_one("#page").scroll_relative(y=step * 2, animate=False)

    def move_page(self, step: int) -> None:
        if len(self.screen_stack) > 1:
            return
        if self.list_showing():
            self.listed = None
            box = self.query_one("#list", OptionList)
            box.action_page_down() if step > 0 else box.action_page_up()
        else:
            page = self.query_one("#page")
            page.scroll_relative(y=step * max(1, page.size.height - 2), animate=False)

    def action_escape(self) -> None:
        if not self.dismiss_warnings():
            self.action_back()

    def dismiss_warnings(self) -> bool:
        """Close the pop-ups that wait for the user. One that has only just appeared stays, as it wasn't read yet."""
        waiting = [n for n in self._notifications if n.timeout == UNTIL_DISMISSED]
        if not waiting or time.time() - waiting[-1].raised_at < REPEAT:
            return False
        self.clear_notifications()
        return True

    def action_back(self) -> None:
        if self.opening == self.ticket and self.list_showing():
            self.ticket += 1
            self.opening = None
            self.listed = self.shown()
            self.say("Stopped opening that email, but Gmail may have marked it as read.")
        elif self.contacts:
            self.ticket += 1
            self.show_mails() if self.mails else self.open_app("gmail")
        elif self.opened == "gmail" and self.reading:
            self.ticket += 1
            left = self.reading[0]
            self.show_mails(highlight=self.mails.index(left) if left in self.mails else 0)
        elif self.chat or self.chats is not self.all_chats:
            self.ticket += 1
            if page := self.login_page:
                self.leave_chat()
                self.all_chats = self.chats = []
                self.show(self.opened, page)
            else:
                left = self.all_chats.index(self.chat) if self.chat in self.all_chats else 0
                self.show_chats(self.all_chats, highlight=left)
        elif self.opened:
            self.go_home()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.pick(event.option_index)

    # ---- commands ----
    def on_input_submitted(self, event: Input.Submitted) -> None:
        line = event.value.strip()
        if self.chat:
            self.chat_line(line)
            return
        event.input.value = ""
        if line:
            self.listed = self.shown()  # unless it picks from the list
            self.run_command(line)
        elif not self.list_showing() or self.opening == self.ticket:
            pass
        elif self.listed and self.since(self.listed) < REPEAT:  # a second press of the last Enter, or a key held down
            self.listed = self.shown()
        else:
            self.pick(self.query_one("#list", OptionList).highlighted or 0)

    def pick(self, index: int) -> None:
        """Open an item of the list on screen."""
        if not self.list_showing():
            return
        items = self.contacts or (self.chats if self.opened in DMS else self.mails)
        if not 0 <= index < len(items):
            self.say(f"Pick a number from 1 to {len(items)}.")
            return
        self.listed = None
        self.query_one("#list", OptionList).highlighted = index  # so another Enter can't open something else
        if self.contacts:
            self.write_to(items[index])
        elif self.opened in DMS:
            self.open_chat(items[index])
        else:
            self.open_mail(items[index])

    def run_command(self, line: str) -> None:
        verb, _, rest = line.partition(" ")
        verb, rest = verb.lower(), rest.strip()
        if rest and verb in ("quit", "exit", "help", "back", "refresh", "reply", "today", "show", "more"):
            self.say(f"I don't know {line!r}. For the command, type only {verb}.")
        elif verb in ("quit", "exit"):
            self.leave()
        elif verb == "help":
            self.help()
        elif verb == "today":
            self.open_app(verb)
        elif verb in ("dm", "dms"):
            self.open_app(f"dm {rest}".strip().lower())
        elif verb == "show" and not rest:
            self.show_window()
        elif verb == "more":
            self.more_chats()
        elif verb in ("open", "load"):
            self.open_app(rest.lower())
        elif verb == "close":
            if rest and rest.lower() != self.opened:
                self.say(f"{rest} isn't open.")
            else:
                self.go_home()
        elif verb == "back":
            self.action_back()
        elif verb == "refresh":
            self.open_app(self.opened) if self.opened else self.nothing_open()
        elif verb == "city" and rest and self.opened in DMS:  # it may be a message, and the city is looked up online
            self.say("Nothing was looked up or sent. To change your city, type close first. To write, open a chat.")
        elif verb == "city" and rest:
            self.city_ticket += 1
            self.say(looking := f"Looking up {rest}...")
            self.set_city(rest, self.city_ticket, looking)
        elif verb == "reply":
            self.start_reply()
        elif verb == "email":
            self.find_person(rest)
        elif verb.isdecimal() and not rest:
            self.pick_number(verb)
        elif not rest and verb in APPS:
            self.say(f"To open it, type: open {verb}")
        else:
            self.say(f"I don't know {line!r}. Type help to see the commands.")

    def help(self) -> None:
        """Every command, or the ones for what is open. Showing them all would close it."""
        if not self.opened:
            self.go_home()
            return
        if self.contacts:
            here = "Type the number of the person to write to, or back."
        elif self.reading:
            here = "reply answers this email. back returns to the list."
        elif self.list_showing():
            older = "Older chats: more. " if self.older else ""
            here = "Type a number to open one. " + (
                f"To find a chat: dm sam. {older}Hidden window: show." if self.opened in DMS else "To write to someone: email sam.")
        elif self.opened == "today":
            here = "To see more: open gmail, or open calendar."
        else:
            here = "refresh loads this again."
        self.say(f"{here} close shows every command, and closes {self.opened}.")

    def show_window(self) -> None:
        """The site's own window, which is hidden."""
        if self.opened not in DMS:
            self.say("show brings up the hidden Chrome window of Discord, Instagram or LinkedIn. Open one of those first.")
            return
        self.say("Showing the window...")
        self.ask(lambda backend: backend.show(), lambda _, error: self.say(
            one_line(error) if error else "The window is in front now. To hide it again, press Cmd+H there."))

    def nothing_open(self) -> None:
        self.say("Nothing is open yet. Type, for example: open gmail")

    def pick_number(self, digits: str) -> None:
        if self.list_showing():
            self.pick(number(digits) - 1)
            return
        if not self.opened:
            self.nothing_open()
            return
        self.say("There's nothing to pick by number here. " + (
            "For an email, type open gmail and pick it there. For your events: open calendar."
            if self.opened == "today" else "Type help to see what you can do."))

    def open_app(self, name: str) -> None:
        if name.isdecimal():
            self.pick_number(name)
            return
        if dm := re.fullmatch(r"(?:dm|chat)s?(?:\s+with)?(?:\s+(.+))?", name):
            self.find_chat(dm[1] or "")
            return
        if name not in APPS:
            hint = f"Try: {', '.join(APPS)}"
            if name and self.all_chats:
                hint = f"For a chat, type: dm {name}"
            elif name and self.opened == "gmail":
                hint = f"To write to someone, type: email {name}"
            self.say(f"There's no app called {name!r}. {hint}")
            return
        self.ticket += 1
        if name != self.opened:
            self.close_dms()
            mail.close()
        self.opened, self.reading = name, None
        if name in DMS:
            self.load_chats(name)
        elif name == "today":
            self.show(f"today, {datetime.now():%A %B} {datetime.now().day}", "")
            self.parts = {}
            self.show_parts()
            for part in today.PARTS:
                self.load_part(part, self.ticket)
        elif name == "weather" and not self.cfg["city"]:
            self.show(name, "Which city? Type: city Seattle")
        elif name == "gmail" and not self.cfg["accounts"]:
            self.show(name, f"No accounts yet. {today.CONNECT}")
        elif name in CALENDARS and not self.cfg["calendars"]:
            self.show(name, f"No calendars yet. {today.CONNECT}")
        else:
            self.show(name, "Loading...")
            self.loading = True
            if name == "gmail":
                self.inbox, self.inbox_begun, self.waiting = self.ticket, False, []
            self.load(name, self.ticket)

    # ---- background work ----
    def finish(self, ticket: int, fn, *args) -> None:
        """Run fn on the UI thread unless the user has moved on."""
        with suppress(RuntimeError):  # the app has already gone
            self.post_message(chat.Done(lambda *_: fn(*args) if ticket == self.ticket else None, None, None))

    @background()
    def load(self, name: str, ticket: int) -> None:
        try:
            if name == "gmail":
                def show(*lot) -> None:
                    with suppress(RuntimeError):  # the app has already gone
                        self.post_message(chat.Done(lambda *_: self.got_mails(ticket, *lot), None, None))
                show(*mail.inbox(self.cfg["accounts"], show), [])
            elif name == "weather":
                self.finish(ticket, self.show, name, weather.forecast(self.cfg["city"]))
            else:
                self.finish(ticket, self.show, name, getattr(cal, CALENDARS[name])(self.cfg["calendars"]))
        except Exception as e:
            self.finish(ticket, self.show, name, f"Couldn't load {name}: {one_line(e)}")

    def show_parts(self) -> None:
        """Doesn't scroll or touch the status line, because the user may be reading already."""
        self.query_one("#page", Page).following = False  # only a chat moves on to what is new
        self.query_one("#text", Static).update(Transcript(today.page(self.parts)))

    @background()
    def load_part(self, part: str, ticket: int) -> None:
        self.finish(ticket, self.got_part, part, today.load(part, self.cfg))

    def got_part(self, part: str, text: str) -> None:
        self.parts[part] = text
        self.show_parts()

    def got_mails(self, ticket: int, mails: list, errors: list[str], waiting: list[str]) -> None:
        """Called again for each account that comes late. Its emails go below, so nothing listed moves."""
        if self.opened != "gmail" or self.inbox != ticket:
            return
        first, before, old_note, self.inbox_begun = not self.inbox_begun, len(self.mails), self.inbox_note, True
        choosing, known = f"{CHOOSE} {self.may_be_missing()}", self.inbox_errors
        self.inbox_errors, self.waiting = errors, waiting
        if first:
            listed = {self.draft_key(m) for m in mails}  # an opened email isn't unread any more, so it may be gone
            drafted = [m for key, (m, _) in self.drafted.items() if key not in listed]
            self.mails = sorted(mails + drafted, key=lambda m: m.when, reverse=True) if drafted else mails
        else:
            listed = {self.draft_key(m) for m in self.mails}
            self.mails = self.mails + [m for m in mails if self.draft_key(m) not in listed]
        cut = ", ".join(mail.cut_notes(mails))
        notes = [f"Showing {cut}. Older ones are in Gmail."] if cut else []
        if waiting:
            notes.append(f"Still waiting for {', '.join(waiting)}...")
        self.inbox_note = "\n".join([f"! {e}" for e in errors] + notes)
        listing = not self.contacts and not self.reading  # otherwise `back` shows them
        if first and listing:
            self.show_mails()
            return
        if listing:
            self.query_one("#list", OptionList).add_options(self.mail_rows(before))
            self.query_one("#title", Static).update(Text(f"gmail ({len(self.mails)})"))
        if self.status_is(old_note):  # not over "Opening..."
            self.say(self.inbox_note or "Type a number or press Enter to open.")
        elif self.contacts and self.status_is(choosing):
            self.say(f"{CHOOSE} " + (self.may_be_missing() or "All accounts have answered. If someone is missing, type back and search again."))
        if not self.status_is(self.inbox_note) and (failed := [e for e in errors if e not in known]):
            self.pop_up("\n".join(f"! {e}" for e in failed))

    @background()
    def set_city(self, name: str, city_ticket: int, looking: str) -> None:
        city = error = None
        try:
            city = weather.find_city(name)
        except Exception as e:
            error = e
        with suppress(RuntimeError):  # the app has already gone
            self.post_message(chat.Done(lambda *found: city_ticket == self.city_ticket and self.got_city(looking, *found), city, error))

    def got_city(self, looking: str, city: dict | None, error: Exception | None) -> None:
        """Always saved, but it only opens if nothing else was done meanwhile."""
        if not error:
            try:
                self.cfg = config.set_city(city)  # as saved now: `mt disconnect` or `mt setup` may have changed it
            except (OSError, RuntimeError) as e:
                error = RuntimeError(f"Your city wasn't saved: {one_line(e)}")
        here = len(self.screen_stack) == 1 and self.status_is(looking)
        if error:
            self.say(one_line(error)) if here else self.pop_up(one_line(error))
        elif here or len(self.screen_stack) == 1 and self.opened == "weather":
            self.open_app("weather")
        else:
            self.notify(f"Your city is now {one_line(city['name'])[:40]}. To see its weather: open weather", timeout=15, markup=False)

    def open_mail(self, item: mail.Mail) -> None:
        self.ticket += 1
        self.opening = self.ticket
        self.say("Opening...")
        self.fetch_mail(item, self.ticket)

    @background()
    def fetch_mail(self, item: mail.Mail, ticket: int) -> None:
        try:
            msg = mail.read(item)
            self.finish(ticket, self.got_mail, item, msg, mail.body_text(msg))
        except Exception as e:
            why = f"Couldn't open that email: {one_line(e)}"
            if kept := self.drafted.get(self.draft_key(item)):  # it may have left the inbox, but its reply must not be lost
                self.finish(ticket, self.got_mail, item, kept[1], mail.body_text(kept[1]),
                            f"{why.rstrip('.')}. This copy was kept with your draft. Type reply to open the draft.")
            else:
                self.finish(ticket, self.no_mail, why)

    def no_mail(self, why: str) -> None:
        self.opening = None
        self.say(why)

    def got_mail(self, item: mail.Mail, msg, text: str, status: str = "reply, back or close") -> None:
        self.opening = None
        self.reading = (item, msg)
        head = (f"From:    {one_line(msg['From'])}\nTo:      {one_line(msg['To'])}\n"
                f"Subject: {item.subject}\nDate:    {mail.show_date(item.when)}")
        self.show(f"gmail / {item.account['label']}", f"{head}\n\n{text}", status)

    def start_reply(self) -> None:
        if not self.reading:
            self.say("Open an email first, then type reply.")
            return
        item, original = self.reading
        key = self.draft_key(item)
        if key in self.replying:
            self.say(f"Still sending your reply to {self.replying[key]}. Wait for the result.")
            return
        try:
            preview = mail.build_reply(item.account, original, "")
        except Exception as e:
            self.say(one_line(e))
            return

        def done(send: bool, text: str) -> None:
            self.drafts[key] = text
            if text.strip():
                self.drafted[key] = item, original
            else:
                self.drafted.pop(key, None)
            if send:
                # Addresses, not names: the sender chooses their name, and could make it misleading.
                first, *others = [one_line(a.addr_spec) for a in preview["To"].addresses]
                self.replying[key] = f"{first} and {len(others)} more" if others else first
                self.say("Sending...")
                self.send_email(item.account, lambda: mail.build_reply(item.account, original, text), key, self.ticket)
            else:
                self.say("Not sent. Type reply to pick the draft back up." if text.strip() else "Not sent.")

        heading = self.heading(key, f"To {recipients(preview['To'])}, from {item.account['email']}")
        self.open_box(Reply(heading, self.drafts.get(key, "")), key, done)

    def open_box(self, box: Reply, key: tuple, done) -> None:
        def closed(result: tuple) -> None:
            self.listed = self.shown()  # if a list is behind the box, it can be read only now
            if key not in self.replying:  # or Ctrl+S was pressed twice
                done(*result)
                self.redraw_mails()  # it may be a draft now
        self.push_screen(box, closed)

    @staticmethod
    def draft_key(item: mail.Mail) -> tuple:
        return item.account["email"], item.validity, item.uid

    @background(daemon=False)  # cut short, half an email could be on its way
    def send_email(self, account: dict, build, key: tuple, ticket: int) -> None:
        error = None
        try:
            mail.send(account, build())
        except Exception as e:
            error = e
        self.outcomes[key] = error
        with suppress(RuntimeError):  # the app has already gone
            self.post_message(chat.Done(lambda _, error: self.sent_email(key, ticket, error), None, error))

    def heading(self, key: tuple, text: str) -> str:
        return f"This may already have been sent. Check Sent in Gmail first.\n{text}" if key in self.unsure else text

    def sent_email(self, key: tuple, ticket: int, error: Exception | None) -> None:
        """Report a reply or a new email wherever the user is now."""
        whom = self.replying.pop(key)
        self.outcomes.pop(key, None)
        if not error or isinstance(error, mail.PartlySent):
            for kept in (self.drafts, self.drafted, self.new_drafts):
                kept.pop(key, None)  # sending it again would give someone a second copy
            self.unsure.discard(key)
        if not error:
            result = "Sent."
        elif isinstance(error, mail.PartlySent):
            result = f"Not sent {one_line(error)}."
        elif isinstance(error, mail.MaybeSent):
            result = f"{one_line(error)}. Your draft is kept."
            self.unsure.add(key)
        else:
            result = f"NOT sent: {one_line(error)}. Your draft is kept."
        if key in self.new_drafts:  # a reply's draft is marked in the list, but nothing there shows this one
            result += f" Type email {whom} to open it, once gmail is open."
        self.redraw_mails()
        report = f"Email to {whom}: {result}"
        same_place = ticket == self.ticket or self.reading and self.draft_key(self.reading[0]) == key
        if same_place and len(self.screen_stack) == 1:  # not while another email is being written over it
            self.say(report)
        elif not error:  # the status line belongs to something else now
            self.notify(report, timeout=15, markup=False)
        if error:  # wherever it is said, a page that finishes loading could wipe it
            self.pop_up(report)

    def may_be_missing(self) -> str:
        return f"Still waiting for {', '.join(self.waiting)}, so someone may be missing." if self.waiting else ""

    def find_person(self, typed: str) -> None:
        if self.opened != "gmail":
            self.say("Open gmail first, then type: email sam")
            return
        if not typed:
            self.say("Who to? Type: email sam")
            return
        try:
            found = mail.find_people(self.mails, typed, self.cfg["accounts"])
        except ValueError as e:
            self.say(one_line(e))
            return
        late = "" if "@" in typed else self.may_be_missing()  # an address is the same whoever is still to come
        if len(found) == 1 and not late:
            self.write_to(found[0])
        elif found:
            self.ticket += 1
            self.reading = None
            rows = [self.contact_row(i, c) for i, c in enumerate(found, 1)]
            self.show_rows("gmail / who to?", rows, f"{CHOOSE} {late}".strip(), contacts=found)
        elif self.loading:
            self.say("Your email is still loading. Try again when the list shows.")
        else:
            self.say(f"No one in this list matches {typed!r}. {late or 'Type their whole address, such as: email sam@example.com'}")

    @staticmethod
    def new_key(person: mail.Contact) -> tuple:
        return person.account["email"], person.address.lower()

    def write_to(self, person: mail.Contact) -> None:
        account, key = person.account, self.new_key(person)
        if key in self.replying:
            self.say(f"Still sending your last email to {person.address}.")
            return
        try:
            to = mail.build_new(account, person.address, "", "")["To"]
        except ValueError as e:
            self.say(one_line(e))
            return

        def done(send: bool, subject: str, text: str) -> None:
            self.new_drafts[key] = subject, text
            if send:
                self.replying[key] = person.address
                self.say(f"Sending to {person.address}...")
                self.send_email(account, lambda: mail.build_new(account, person.address, subject, text),
                                key, self.ticket)
            else:
                kept = subject.strip() or text.strip()
                self.say(f"Not sent. Type email {to} to pick the draft back up." if kept else "Not sent.")

        heading = self.heading(key, f"New email to {to}, from {account['email']}")
        self.open_box(NewEmail(heading, *self.new_drafts.get(key, ())), key, done)

    # ---- DMs ----
    def worker(self, site: str) -> chat.Worker:
        if site not in self.workers_dm:
            self.workers_dm[site] = chat.Worker(site, self.post_message)
        return self.workers_dm[site]

    def on_done(self, event: chat.Done) -> None:
        event.done(event.result, event.error)

    def close_dms(self) -> None:
        """Leave the open DM service. A send already queued still finishes first."""
        self.leave_chat()
        self.all_chats = self.chats = []
        if self.opened in DMS:
            self.worker(self.opened).close()

    def leave_chat(self) -> None:
        """Stop polling, and move typed text out of the input so it can't reach another chat."""
        self.stop_polling()
        if self.chat:
            box = self.query_one("#command", Input)
            if box.value.strip() and box.value.strip().lower() != "help":  # a question, not a message to keep
                self.unsent[self.opened, self.chat.id] = box.value
            box.value = ""
        self.chat, self.chat_ready, self.messages, self.warned = None, False, [], None
        self.problem = self.login_page = ""

    def ask(self, call, done, start: bool = False) -> None:
        """Read from the open service, ignoring the answer if the user has moved on."""
        site, ticket = self.opened, self.ticket

        def answer(result, error) -> None:
            if isinstance(error, StoppedBeforeSend) and ticket != self.ticket:
                pass  # already reported, by the call the site refused
            elif isinstance(error, NotSignedIn):
                self.signed_out(site, error)
            elif ticket == self.ticket:
                done(result, error)

        self.worker(site).run(call, answer, lambda: ticket == self.ticket, start)

    def signed_out(self, site: str, error: Exception) -> None:
        advice = f"Type quit, then run: {config.command(f'login {site}')}"
        if self.opened != site:  # the user has left, but must still hear of it
            self.notify(f"{chat.BACKENDS[site][1]} wants you to sign in or pass a check. {advice}",
                        severity="warning", timeout=15, markup=False)
            return
        self.ticket += 1
        reason = one_line(error)
        page = reason if advice in reason else f"{reason}\n\n{advice}"
        page += "\nOr open Mini Terminal Setup, if you added it, and sign in there."
        if self.chat:
            self.cannot_use_chat(page.replace("Type quit", "Type /quit"))
            self.login_page = page
        else:
            self.all_chats = self.chats = []
            self.show(site, page)

    def load_chats(self, site: str) -> None:
        self.leave_chat()
        self.all_chats = self.chats = []
        self.show(site, "Loading...")
        self.ask(lambda backend: backend.chats(), self.got_chats, start=True)

    def got_chats(self, chats: list[Chat], error: Exception | None) -> None:
        if isinstance(error, chat.NotConnected):
            self.show(self.opened, one_line(error))
        elif error:
            self.show(self.opened, f"Couldn't load {self.opened}: {one_line(error)}",
                      "" if "won't load it again" in str(error) else "Type refresh to try again.")
        else:
            self.all_chats, self.read_chats = list(chats), set()
            cut = getattr(chats, "cut", False)  # as Discord's and Instagram's can be
            self.older = getattr(chats, "older", False)
            self.show_chats(self.all_chats, "These are your newest chats. For older ones type more. To find someone: dm sam." if self.older
                            else "Some chats may be missing: I couldn't list them all, or older ones aren't loaded." if cut else "")

    def more_chats(self, name: str = "") -> None:
        """Have the site load older chats, until one matches the name, if there is one."""
        if self.opened not in DMS:
            self.say("more lists older chats. Open instagram first, and wait for the list.")
            return
        if not self.all_chats:
            self.say("There's no list yet to add older chats to.")
            return
        if not self.older:
            self.say("There are no older chats to load." if self.opened == "instagram"
                     else f"more works only on Instagram. For older chats, use {chat.BACKENDS[self.opened][1]} itself.")
            return
        self.ticket += 1
        self.show_chats(self.all_chats, f"Looking through older chats for {quoted(name)}. This can take a minute..." if name
                        else "Loading older chats...", self.place(self.all_chats))
        ticket = self.ticket
        # It also stops once the user has moved on: nobody waits for more, and their next chat would have to.
        wanted = (lambda c: ticket != self.ticket or bool(chat.meant([c], name)[0])) if name else None
        self.ask(lambda backend: backend.older(wanted), lambda *answer: self.got_older(name, len(self.all_chats), *answer))

    def got_older(self, name: str, before: int, chats: list[Chat], error: Exception | None) -> None:
        if error:
            self.say(f"Couldn't load older chats: {one_line(error)}")
            return
        place, moved = self.place(chats), self.listed is None
        self.all_chats, self.older, self.read_chats = list(chats), getattr(chats, "older", False), set()
        again = " Type more to load older ones." if self.older else " There are no older ones."
        if found := name and chat.meant(self.all_chats, name)[0]:
            # Not opened by itself: the user may be typing something else by now, and it would go to the chat.
            self.show_chats(found, f"{matching(found, name)}, or type back for all.")
        elif name:
            self.show_chats(self.all_chats, f"Nobody in your newest {len(chats)} chats matches {quoted(name)}.{again}", place)
        elif len(chats) > before:
            self.show_chats(self.all_chats, f"{len(chats) - before} more, at the end of the list.{again}", place if moved else before)
        else:
            self.show_chats(self.all_chats, f"{chat.BACKENDS[self.opened][1]} didn't load any more chats." + (
                " Type show to see its window, or more to try again." if self.older else ""), place)

    def place(self, chats: list[Chat]) -> int:
        """Where the highlighted chat is in a new list, so that Enter still opens it."""
        at = self.query_one("#list", OptionList).highlighted or 0
        here = self.chats[at].id if self.list_showing() and at < len(self.chats) else None
        return next((i for i, c in enumerate(chats) if c.id == here), 0)

    def show_chats(self, chats: list[Chat], status: str = "", highlight: int | None = None) -> None:
        if self.chat:
            self.leave_on_site()
        self.leave_chat()
        self.chats = chats
        if not chats:
            self.show(self.opened, "No chats.", status)
            return
        rows = []
        for i, c in enumerate(chats, 1):
            row = Text()
            row.append(f"{i:>2}  {'*' if c.unread and c.id not in self.read_chats else ' '} ")
            row.append(set_cell_size(chat.chat_name(c), 22) + "  ", style="bold")
            row.append(one_line(c.preview))
            rows.append(row)
        if not status and any(c.unread and c.id not in self.read_chats for c in chats):
            status = "Type a number or press Enter to open. * means unread."
        self.show_rows(f"{self.opened} ({len(rows)})", rows, status, highlight)

    def leave_on_site(self) -> None:
        """Take the site's own page off the chat, after any send still queued."""
        site = self.opened
        self.worker(site).run(lambda backend: backend.leave(), lambda _, error: self.left_chat(site, error))

    def left_chat(self, site: str, error: Exception | None) -> None:
        if isinstance(error, NotSent):
            pass  # the browser had already closed, and that was reported
        elif isinstance(error, NotSignedIn):
            self.signed_out(site, error)
        elif error and self.opened == site and not self.chat:
            self.say(one_line(error))  # the browser is closed now; the next open starts it again

    def find_chat(self, name: str) -> None:
        if self.login_page:  # it would start the site again, or hide that page
            self.say(f"First sign in to {chat.BACKENDS[self.opened][1]}. See above.")
            return
        if not self.all_chats:
            self.say("Open discord, instagram or linkedin first, and wait for the list.")
            return
        if not chat.visible(name):
            self.say(f"Who with? Type: {'/' if self.chat else ''}dm sam")
            return
        found, sure = chat.meant(self.all_chats, name)
        if sure:
            self.open_chat(found[0])
        elif found:  # even one: opening a group, or a chat that may be one (None), would mark it seen
            self.ticket += 1  # an answer still to come is for the page this replaces
            self.show_chats(found, f"{matching(found, name)}, or type back for all." + (" Not there? Type more." if self.older else ""))
        elif self.older and not name.isdecimal():  # that is more likely a number in the list
            self.more_chats(name)
        else:
            self.say(f"No chat listed here matches {quoted(name)}.")

    def open_chat(self, item: Chat) -> None:
        self.leave_chat()
        self.ticket += 1
        self.chat = item
        self.put_back(self.unsent.pop((self.opened, item.id), ""))
        self.show(self.chat_title(), "Opening...")
        self.ask(lambda backend: backend.open_chat(item), self.got_chat, start=True)

    def put_back(self, text: str) -> None:
        """Fill the input. A finished message goes back selected, so the next one typed replaces it."""
        box, key = self.query_one("#command", Input), (self.opened, self.chat.id)
        box.value = text
        if text in self.unconfirmed.get(key, []) or text in self.not_sent.get(key, []):
            box.selection = Selection(0, len(text))
        else:
            box.cursor_position = len(text)

    def chat_title(self) -> str:
        return f"{self.opened} / {chat.chat_name(self.chat)}"

    def got_chat(self, messages: list[Message], error: Exception | None) -> None:
        if error:
            self.leave_on_site()
            self.cannot_use_chat(f"Couldn't open this chat: {one_line(error)}\n\n"
                                 "Type /refresh to try again, or /back for the list.")
            return
        self.chat_ready, self.chat_shown, self.messages = True, self.shown(), list(messages)
        self.read_chats.add(self.chat.id)
        self.show(self.chat_title(), "", self.about_typed() or f"Type a message, or {CHAT_COMMANDS}")
        self.draw_chat(to_end=True)
        self.poll_timer = self.set_interval(POLL_SECONDS, self.poll)

    def cannot_use_chat(self, why: str) -> None:
        """Say why on the chat's own page, keeping what was typed. Sends nothing."""
        self.stop_polling()
        self.chat_ready, self.messages, self.problem = False, [], why
        self.show(self.chat_title(), "", self.about_typed())
        self.draw_chat()

    def about_typed(self) -> str:
        typed = self.query_one("#command", Input).value.strip()
        if typed in self.unconfirmed.get((self.opened, self.chat.id), []):
            return "The text below may already have been sent. Check before pressing Enter."
        return "The text below hasn't been sent." if typed else ""

    def draw_chat(self, to_end: bool = False) -> None:
        if not (self.chat_ready or self.problem):
            return
        key = self.opened, self.chat.id
        unsent = self.unconfirmed.get(key, []), self.not_sent.get(key, [])
        page = chat.transcript(self.messages, *unsent) if self.chat_ready or any(unsent) else ""
        if self.problem:
            page = f"{self.problem}\n\n{page}".rstrip()
        self.query_one("#text", Static).update(Transcript(page))
        if to_end:  # otherwise the page follows by itself, unless the user has scrolled up
            self.query_one("#page").scroll_end(animate=False)

    def poll(self) -> None:
        if self.chat_ready and self.poll_ticket != self.ticket:
            self.poll_ticket = self.ticket
            self.ask(lambda backend: backend.messages(), self.got_poll)

    def stop_polling(self) -> None:
        if self.poll_timer:
            self.poll_timer.stop()
            self.poll_timer = None

    def got_poll(self, messages: list[Message], error: Exception | None) -> None:
        self.poll_ticket = None
        if error:
            self.stop_polling()
            self.say(f"Stopped checking for new messages: {one_line(error).rstrip('.')}. "
                     "Type /refresh to reopen the chat.")
        elif messages != self.messages:
            new = chat.added(self.messages, messages)
            self.messages = list(messages)
            self.arrived([clean(m.text).strip() for m in new if m.mine])
            self.draw_chat()

    def arrived(self, texts: list[str]) -> None:
        """Messages the user is shown to have sent just now. One that wasn't confirmed needs no warning any more, so it
        must not stay in the input either: the next Enter would send it twice."""
        unconfirmed, box = self.unconfirmed.get((self.opened, self.chat.id), []), self.query_one("#command", Input)
        for text in texts:
            if text in unconfirmed:
                unconfirmed.remove(text)
                if box.value.strip() == text:
                    box.value = ""
                self.say("The message that wasn't confirmed is in the chat now.")

    def chat_line(self, line: str) -> None:
        """Handle Enter in a chat. The input is only cleared once its text is dealt with."""
        box = self.query_one("#command", Input)
        if line.startswith("/"):
            command = {"/back": self.action_back, "/close": self.go_home, "/quit": self.leave,
                       "/refresh": lambda: self.open_chat(self.chat), "/help": self.chat_help, "/show": self.show_window,
                       "/clear": self.clear_not_sent}.get(line.lower())
            if command:
                box.value = ""
                command()
            elif re.match(r"/dm(\s|$)", line, re.I) and len(line.splitlines()) == 1:
                box.value = ""
                self.open_app(line[1:].lower())
            elif " " in line and len(line.splitlines()) == 1:  # meant as a message, so keep it where it can be found
                self.refuse(line, "Not sent: a message can't start with /. For a command, use /back, /refresh, /close or /quit.")
            else:
                self.say("Not sent: that isn't a command. Use /back, /refresh, /close or /quit.")
                box.selection = Selection(0, len(box.value))  # so the next thing typed replaces it
        elif not line:
            return
        elif len(line.splitlines()) > 1:
            self.say("Not sent: a message must be one line.")
        elif self.problem and re.fullmatch(r"back|refresh|close|quit|help|show|dm( .+)?", line, re.I):  # hardly a message to a friend
            self.say(f"Not sent: this chat isn't open. For the command, type /{line.lower()}")
            box.selection = Selection(0, len(box.value))
        elif line.lower() == "help" and not self.confirmed(line) and line not in self.unconfirmed.get(
                (self.opened, self.chat.id), []):
            self.say(f"Not sent. Commands here: {CHAT_COMMANDS}. To send the word {line} to your friend, press Enter again.")
            box.selection = Selection(0, len(box.value))
            self.warned = self.opened, self.chat.id, line, self.shown()
        elif self.problem:
            self.refuse(line, "Not sent: this chat isn't open. " + (
                "See above." if self.login_page else "Type /refresh to try again, or /back for the list."))
        elif not self.chat_ready or self.since(self.chat_shown) < 0:
            self.refuse(line, "Not sent: the chat was still opening. Press Enter again when it's ready.")
        elif self.opened in self.sending:
            name = chat.chat_name(self.sending[self.opened])
            self.refuse(line, f"Not sent yet: still sending your last message to {name}.")
        elif self.may_be_sent_already(line):
            self.put_back(line)  # selected, so that a new message typed now replaces it
            self.say(f"Not sent again: this may already have been sent. Check {chat.BACKENDS[self.opened][1]} first. "
                     "To send it anyway, press Enter again.")
            self.warned = self.opened, self.chat.id, line, self.shown()
        else:
            box.value = ""
            self.send_dm(self.opened, self.chat, line)

    def chat_help(self) -> None:
        extra = ", /clear (texts marked Not sent)" if self.not_sent.get((self.opened, self.chat.id)) else ""
        rule = "Anything else is sent when you press Enter." if self.chat_ready else "Nothing can be sent: this chat isn't open."
        self.say(f"Commands here: {CHAT_COMMANDS}. Also /dm sam, /show{extra}. {rule}")

    def clear_not_sent(self) -> None:
        """Only those that certainly weren't sent. The others are still needed, to warn before a second copy goes."""
        removed = self.not_sent.pop((self.opened, self.chat.id), [])
        self.draw_chat()
        self.say("Removed the texts marked Not sent." if removed else "No text here is marked Not sent.")

    def refuse(self, text: str, why: str) -> None:
        """Leave a finished message in the input, without letting the next one join it or make it vanish."""
        key = self.opened, self.chat.id
        if text not in self.unconfirmed.get(key, []) + (kept := self.not_sent.setdefault(key, [])):
            kept.append(text)
        self.put_back(text)
        self.draw_chat()
        self.say(why)

    def confirmed(self, text: str) -> bool:
        """Whether Enter was pressed again under a question about this text, after time to read it."""
        asked = self.warned
        return bool(asked and asked[:3] == (self.opened, self.chat.id, text) and self.since(asked[3]) >= REPEAT)

    def may_be_sent_already(self, text: str) -> bool:
        return text in self.unconfirmed.get((self.opened, self.chat.id), []) and not self.confirmed(text)

    def send_dm(self, site: str, item: Chat, text: str) -> None:
        self.sending[site] = item
        if text in (refused := self.not_sent.get((site, item.id), [])):
            refused.remove(text)
        self.say(f"Sending to {chat.chat_name(item)}...")
        self.worker(site).run(lambda backend: backend.send(item, text),
                              lambda _, error: self.sent_dm(site, item, text, error))

    def sent_dm(self, site: str, item: Chat, text: str, error: Exception | None) -> None:
        """Report a send wherever the user is now."""
        del self.sending[site]
        key, name = (site, item.id), chat.chat_name(item)
        here = self.opened == site and self.chat is not None and self.chat.id == item.id
        kept = self.unconfirmed.setdefault(key, [])
        if not error:
            if text in kept:
                kept.remove(text)
            self.say(f"Sent to {name}.")
            if here and self.chat_ready:
                self.draw_chat(to_end=True)
                self.poll()
            return
        certain = isinstance(error, NotSent)
        failed = self.not_sent.setdefault(key, []) if certain else kept
        if text not in failed:
            failed.append(text)
        box = self.query_one("#command", Input)
        displaced = bool(box.value) if here else key in self.unsent  # other text is already there
        if here and not displaced:
            self.put_back(text)
        elif not displaced:
            self.unsent[key] = text
        if here:
            self.draw_chat(to_end=True)
        if isinstance(error, NotSignedIn) and self.opened == site:
            self.signed_out(site, error)
        reason = one_line(error)[:200]
        if certain:
            warning = f"Not sent to {name}: {reason}"
            if displaced:
                warning += f" Your message was: {clean(text)}"
        else:
            warning = (f"Not confirmed: your message to {today.cut(name, 30)} may or may not have been sent. "
                       f"Check {chat.BACKENDS[site][1]} itself before sending it again. {reason}")  # the end may not fit
        self.say(warning)
        if not here or displaced:  # the status line may be replaced at any moment
            self.pop_up(warning)

    # ---- leaving ----
    def still_sending(self) -> str:
        return ", ".join([*map(chat.chat_name, self.sending.values()), *self.replying.values()])

    def leave(self) -> None:
        """Quit, but ask first if that would cut off a send or lose text. The answer counts only while that is the same."""
        names, emails, messages = self.still_sending(), *self.only_kept_here()
        losing = names, emails, messages
        asked = self.quit_asked
        if not any(losing) or asked and asked[0] == losing and (
                not (emails or messages) or self.since(asked[1]) >= REPEAT):
            self.exit()
            return
        lost = " and ".join(f"{len(texts)} {what}{'s' * (len(texts) != 1)}"
                            for texts, what in ((emails, "email draft"), (messages, "kept chat message")) if texts)
        if self.sending:
            question = f"Still sending to {names}. Quit again to leave without knowing if it was sent."
        elif names:
            question = f"Still sending to {names}. Quit again to close. This window will then say how it went."
        else:
            question = f"Quitting would lose {lost}. To quit anyway, do it again."
        self.say(question + (f" You would also lose {lost}." if names and lost else ""))
        self.quit_asked = losing, self.shown()

    def only_kept_here(self) -> tuple[set, set]:
        """Emails and chat messages that are gone once the app closes."""
        emails = {(key, text) for key, text in self.drafts.items() if text.strip()}
        emails |= {(key, text) for key, text in self.new_drafts.items() if "".join(text).strip()}
        messages = {(key, text) for kept in (self.not_sent, self.unconfirmed) for key, texts in kept.items() for text in texts}
        messages |= {(key, text.strip()) for key, text in self.unsent.items()}
        if self.chat and (typed := self.query_one("#command", Input).value.strip()):
            messages.add(((self.opened, self.chat.id), typed))
        return {(key, text) for key, text in emails if key not in self.replying}, messages

    async def action_quit(self) -> None:
        self.in_turn(self.quit_key)

    def quit_key(self) -> None:
        if isinstance(self.screen, Reply):  # even if it looks empty: letters may still be on their way to it
            self.notify("Quitting would lose this reply.\nPress Esc first, then quit.", severity="warning")
        else:
            self.leave()

    async def on_unmount(self) -> None:
        mail.close()
        # A page that is only loading isn't worth waiting for. Its Chrome closes with the app.
        await asyncio.gather(*(asyncio.to_thread(w.stop, 5 if site in self.sending else 1)
                               for site, w in self.workers_dm.items()))

    def _fatal_error(self) -> None:
        """Textual's own prints pages of code with the values in it, such as messages and addresses.
        The error's own words can hold them too, so only say what kind it was and where."""
        if "debug" in self.features:  # `textual run --dev`
            super()._fatal_error()
            return
        if not self._exit_renderables:
            error = getattr(self._exception, "error", self._exception)  # a background job's is wrapped
            where = traceback.extract_tb(error.__traceback__)
            place = f", {Path(where[-1].filename).name} line {where[-1].lineno}" if where else ""
            text = f"mini terminal had a problem and closed ({type(error).__name__}{place})."
            if names := self.still_sending():
                text += f"\nYour message to {names} may or may not have been sent."
            self._exit_renderables.append(Text(f"{text}\nTo start it again, open Mini Terminal or type: {config.command()}"))
        self._close_messages_no_wait()

    def run(self, *args, **kwargs):
        result = super().run(*args, **kwargs)
        if sending := [job for job in self.jobs if job.is_alive() and not job.daemon]:
            for sign in (signal.SIGINT, signal.SIGHUP):  # stopping now could cut the email short, or hide how it went
                signal.signal(sign, signal.SIG_IGN)
            print(f"Finishing your email to {', '.join(self.replying.values())}...", flush=True)
            for job in sending:
                job.join()
        for key, whom in self.replying.items():  # nobody has heard how these went
            if key in self.outcomes:
                error = self.outcomes[key]
                how = "Sent" if not error else one_line(error)
                if error and not isinstance(error, (mail.MaybeSent, mail.PartlySent)):
                    how = f"NOT sent: {how.rstrip('.')}. Its text wasn't saved"
                elif isinstance(error, mail.PartlySent):
                    how = f"Not sent {how}"
                print(f"Email to {whom}: {how.rstrip('.')}.", flush=True)
        if any(job.is_alive() for job in self.jobs):
            # Python would wait for the connections of a page still loading, for up to a minute.
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(self.return_code or 0)
        if self.return_code:  # a crash, or ended from outside: tell the shell
            raise SystemExit(self.return_code)
        return result
