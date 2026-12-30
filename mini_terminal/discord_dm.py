"""Discord DMs, read from the page Discord itself draws in the app's own Chrome profile.

This never reads the login token, cookies or network traffic and never calls Discord's API.
It clicks and types on the page the user signed into, and stops at any login or captcha.
The one thing it adds to the page, only while sending, can stop its own Enter or Backspace if the chat has changed (browser.GUARD).

The selectors are guesses until checked against the real page. When something doesn't match,
the code raises a clear error instead of returning messages it isn't sure about.
"""
import re
import time
import unicodedata
from collections import namedtuple
from dataclasses import replace
from datetime import datetime
from itertools import islice
from pathlib import Path

from . import browser, config
from .dm import Chat, ChatList, Message, NotSent, NotSignedIn, Unconfirmed
from .text import clean, one_line

# ---- everything assumed about Discord's page (English) ----
SIGN_IN_PATH = re.compile(r"^/(login|register|verify|reset|authorize|handoff)?(/|$)")
SIGN_IN = ('form input[name="password"], iframe[src*="captcha" i], iframe[title*="captcha" i], '
           'iframe[src*="challenges.cloudflare.com"]')
DIALOG = '[role="dialog"]'
DIALOG_CHECK = re.compile(r"verif|captcha|are you (a )?(human|robot)|something's going on", re.I)
DM_LIST = 'ul[aria-label="Direct Messages"]'
DM_LINK = DM_LIST + ' a[href^="/channels/@me/"]'
HOME = "/channels/@me"  # the friends page, where no chat is open
HOME_LINK = f'a[href="{HOME}"]'
DM_LABEL = re.compile(r"^(?P<unread>unread, |\d+ (?:unread )?mentions?, )?(?P<name>.+) "
                      # Seen on the real page: a status or member count follows, such as ", Offline".
                      # A status may hold anything, so this takes the longest name; see _label.
                      r"\((?P<kind>direct|group) message\)(?:,|, .*)?$", re.S)  # a comma alone: cut short by _label
ROW_ID = re.compile(r"^chat-messages-(\d+)-(\d+)$")
BEGINNING = re.compile(r"beginning of", re.I)
JUMP = re.compile(r"jump to present", re.I)
COMPOSER_LABELS = ("Message @{}", "Message {}")
AUTOCOMPLETE = '[role="listbox"]'
PAGE = {
    "row": 'li[id^="chat-messages-"]',
    "content": "message-content-",         # each of these is followed by the message id
    "username": "message-username-",
    "accessories": "message-accessories-",
    "time": "message-timestamp-",
    "usernameText": '[role="button"]',     # the name itself, without any badge beside it
    "reactions": '[id^="message-reactions-"]',
    "media": "img, video, audio, a[href]",
    # Not whole generated names: only the readable part before the generated ending.
    "sending": '[class*="isSending"]',
    "failed": '[class*="isFailed"]',
    "me": 'section[aria-label="User area"], section[aria-label="User status and settings"]',
    "avatar": '[role="img"][aria-label]',  # "name, Online"
}
SYSTEM_SENDER = "Clyde"  # Discord's own notices inside a DM
# ---- end of assumptions ----

SIGN_IN_AGAIN = ("Discord wants you to sign in or pass a security check. "
                 f"Type quit, then run: {config.command('login discord')}")
CHAT_LIMIT = 1000  # only so that a list that never ends can't hold the app for ever
LIST_END = 0.3  # seconds without a new row before that counts as the end of the list
LIST_LATE = 3.0  # the same while the list has room for more rows, so the page is only slow to draw
MAX_LENGTH = 2000
EMPTY = "\ufeff\u200b\n "  # an empty message box holds these
NOTICE = "Discord"  # shown as the sender of lines such as "Sam started a call."
NOTES = {"sent": "", "sending": "[not sent yet]", "failed": "[failed to send]"}
MEDIA = "[media]"  # stands for a picture, file, sticker or link preview
MORE = "[more: see it in Discord]"  # stands for words outside the message's own, such as a poll

READ_TEXT = """
const BLOCK = /^(DIV|P|LI|PRE|BLOCKQUOTE|H[1-6]|UL|OL)$/;
const textOf = node => {
  if (node.nodeType === 3) return node.data;
  if (node.nodeType !== 1) return '';
  if (node.tagName === 'BR') return '\\n';
  if (node.tagName === 'IMG') return node.alt || '';
  const inner = [...node.childNodes].map(textOf).join('');
  return BLOCK.test(node.tagName) ? '\\n' + inner + '\\n' : inner;
};
"""
READ_CHATS = "links => {" + READ_TEXT + """return links.map(a => (
  {href: a.getAttribute('href'), label: a.getAttribute('aria-label'), text: textOf(a)})); }"""
# What scrolls the chat list, or nothing if it all fits.
SCROLLER = """const scroller = (a => { while (a = a.parentElement)
    if (a.scrollHeight > a.clientHeight && /auto|scroll/.test(getComputedStyle(a).overflowY)) return a; })(a);"""
# Go to the top at once. Says which chat is the first one drawn, or nothing until that is one in the visible part.
SCROLL_TOP = "a => {" + SCROLLER + """
  if (!scroller) { a.scrollIntoView({block: 'end', behavior: 'instant'}); return a.getAttribute('href'); }
  const there = scroller.scrollTop < 1 && a.getBoundingClientRect().top < scroller.getBoundingClientRect().bottom;
  scroller.scrollTop = 0;
  return there ? a.getAttribute('href') : ''; }"""
# Bring the last drawn row to the top of the visible part, so a long list takes few steps. Says whether the list has
# room for more rows below it.
SCROLL_DOWN = "a => {" + SCROLLER + """
  a.scrollIntoView({block: 'start', behavior: 'instant'});
  const row = a.getBoundingClientRect();
  return !!scroller && a.closest('ul').getBoundingClientRect().bottom - row.bottom >= row.height; }"""
READ_BOX = "box => {" + READ_TEXT + "return [textOf(box), box.getAttribute('aria-label')]; }"
# Whether this is still the message box of the chat with this address, with the text and label it had when checked.
RIGHT_BOX = "(box, [path, text, label]) => {" + READ_TEXT + """
  return location.pathname === path && textOf(box) === text && box.getAttribute('aria-label') === label; }"""
# Read in one go, so the page can't change halfway through.
READ_PAGE = "s => {" + READ_TEXT + """
  const hasWords = (el, except) => {
    const walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) if (/\\S/.test(walk.currentNode.data) && !walk.currentNode.parentElement.closest(except)) return true;
    return false;
  };
  const me = document.querySelector(s.me);
  const avatar = me && me.querySelector(s.avatar);
  const nameOf = el => el && ((el.querySelector(s.usernameText) || el).textContent);
  const rows = [...document.querySelectorAll(s.row)].map(li => {
    const id = li.id.split('-').pop();
    const part = prefix => li.querySelector('#' + CSS.escape(prefix + id));
    const content = part(s.content), extra = part(s.accessories), when = part(s.time);
    const labelled = li.querySelector(`[aria-labelledby*="${s.username}"]`);
    const ref = labelled && labelled.getAttribute('aria-labelledby').split(/\\s+/)
      .find(x => x.startsWith(s.username));
    return {
      id: li.id,
      author: nameOf(part(s.username)) || (ref && nameOf(document.getElementById(ref))) || '',
      hasBody: !!content || !!(extra && extra.childNodes.length),
      text: content ? textOf(content) : '',
      media: !!extra && [...extra.querySelectorAll(s.media)].some(m => !m.closest(s.reactions)),
      more: !!extra && hasWords(extra, s.reactions),
      whole: textOf(li),
      when: when ? when.getAttribute('datetime') || '' : '',
      sending: li.matches(s.sending) || !!li.querySelector(s.sending),
      failed: li.matches(s.failed) || !!li.querySelector(s.failed),
    };
  });
  return {rows, avatar: avatar ? avatar.getAttribute('aria-label') : '', panel: me ? me.innerText : ''};
}"""


# Problems that also show while no chat is open, so `mt check` can say more about them.
NO_LIST = "no list of direct messages"
EMPTY_LIST = "the list of direct messages is empty"
NO_NAME = "a chat in the list has no readable name"
NOT_ME = "your own name isn't shown"


class PageChanged(RuntimeError):
    def __init__(self, what: str):
        hint = (f" To see what changed, type quit, then run: {config.command('check discord')}"
                if what in (NO_LIST, EMPTY_LIST, NO_NAME, NOT_ME) else "")
        super().__init__(f"Discord's page doesn't look as expected ({what}), so I stopped instead "
                         f"of guessing. Discord must be set to English.{hint}")


# state is sent, sending or failed. text is exactly what the page holds, for comparing; message.text is for showing.
Row = namedtuple("Row", "id message state text own")
# A message that was sent, but whose arrival isn't settled yet: its text, and the last message that had arrived before it.
Doubt = namedtuple("Doubt", "text after")
EARLIER = "An earlier message with the same words was never confirmed, so I can't tell which of the two arrived."


# ---- how Discord draws what was typed ----
_ONE = (r"[\u00a9\u00ae\u203c\u2049\u2122\u2139\u2194-\u21aa\u2300-\u27bf\u2934\u2935\u2b00-\u2bff"
        "\u3030\u303d\u3297\u3299\U0001f000-\U0001faff][\U0001f3fb-\U0001f3ff]?")
EMOJI = re.compile(f"[0-9#*]\u20e3|[\U0001f1e6-\U0001f1ff]{{2}}|{_ONE}(?:\u200d{_ONE})*[\U000e0020-\U000e007f]*")
EMOJI_NAME = re.compile(r":(?=[+-]1:|100:|1234:|[\w+-]*[^\W\d])[\w+-]+:(?::skin-tone-\d:)?")
EMOTICON = re.compile(r"(?:[>O0]?[:;=]|(?<!\w)[xX8B])['’]?-?(?:[()|/\\*$@#]|[DPpOo3](?!\w))|</?3(?!\w)")
LINE_START = re.compile(r"(?:#{1,3}|-#|>>>|>|[-*]|\d+[.)])\s+")
BARE_SITE = re.compile(r"https?://[^\s/?#]+(?=\s|$)")
# The groups are what Discord hides: around a link's words, <https://...> and a server's own emoji.
WRAPPED = [re.compile(x) for x in (r"(\[)[^\[\]]+(\]\(<?https?://[^\s()]+>?\))", r"(<)https?://[^\s<>]+(>)",
                                   r"(<a?):\w+:(\d+>)", r"(\\)(?:[^\w\s]|_)")]


def _visible(text: str) -> str:
    """Text in one standard form, without invisible characters that don't change an emoji."""
    return "".join(c for c in unicodedata.normalize("NFC", text)
                   if c.isspace() or c == "\u200d" or "\U000e0020" <= c <= "\U000e007f"
                   or c not in "\ufe0e\ufe0f" and unicodedata.category(c) not in ("Cc", "Cf"))


def _hidden(typed: str) -> dict[int, set[int]]:
    """The Markdown Discord may leave out when drawing this: where each piece starts and may end."""
    spans, at = [], 0
    while found := LINE_START.match(typed, at):
        spans.append(found.span())
        at = found.end()
    for wrapped in WRAPPED:
        spans += [m.span(g) for m in wrapped.finditer(typed) for g in range(1, wrapped.groups + 1)]
    for mark in "*_~|`":  # these come in pairs, so a lone one is always drawn
        first, last, runs = None, None, list(re.finditer(re.escape(mark) + "+", typed))
        for run in runs:
            before, after = typed[:run.start()][-1:], typed[run.end():][:1]
            opens = closes = True
            if len(run[0]) == 1 and mark != "`":  # one * or _ must touch its words; one ~ or | means nothing
                opens = mark in "*_" and bool(after.strip()) and not (mark == "_" and before.isalnum())
                closes = mark in "*_" and bool(before.strip()) and not (mark == "_" and after.isalnum())
            if opens and first is None:
                first = run.start()
            if closes:
                last = run.end()
        if first is not None and last is not None:
            spans += [(i, i + 1) for run in runs if len(runs) > 1 for i in range(*run.span()) if first <= i < last]
    hidden: dict[int, set[int]] = {}
    for start, end in spans:
        hidden.setdefault(start, set()).add(end)
    return hidden


def _same(typed: str, shown: str) -> bool:
    """Could Discord have drawn exactly this text this way?

    Everything typed must be there, in order, and nothing else. Only spacing, Markdown and the way an
    emoji is written may differ. An emoji typed as a name or a smiley may be any one emoji, because
    the page doesn't say which name it had.
    """
    typed, shown = _visible(typed), "".join(_visible(shown).split())
    hidden = _hidden(typed)
    # reach[i]: how much of shown the first i typed characters can account for.
    reach: list[set[int]] = [set() for _ in range(len(typed) + 1)]
    reach[0] = {0}
    for i, c in enumerate(typed):
        here = reach[i]
        if not here:
            continue
        for end in hidden.get(i, ()):
            reach[end] |= here
        if c.isspace():
            reach[i + 1] |= here
            continue
        reach[i + 1] |= {at + 1 for at in here if shown.startswith(c, at)}
        for written, drawn in ((EMOJI_NAME, EMOJI), (EMOTICON, EMOJI), (EMOJI, EMOJI_NAME)):
            if found := written.match(typed, i):
                reach[found.end()] |= {m.end() for at in here if (m := drawn.match(shown, at))}
        if found := BARE_SITE.match(typed, i):  # may be drawn with a / at the end
            reach[found.end()] |= {at + len(found[0]) + 1 for at in here if shown.startswith(found[0] + "/", at)}
    return bool(shown) and len(shown) in reach[-1]


def _check_text(text: str) -> None:
    """Refuse text that Discord's message box treats as something other than one message."""
    if not text:
        raise NotSent("The message is empty.")
    if len(text.splitlines()) > 1:
        raise NotSent("A message must be one line.")
    if len(text) > MAX_LENGTH:
        raise NotSent(f"Discord allows {MAX_LENGTH} characters; this has {len(text)}.")
    if text.startswith("/"):
        raise NotSent("Discord would run text starting with / as a command.")
    if re.match(r"s/.+/", text) or re.match(r"\+:.+:$", text):
        raise NotSent("Discord would edit or react to an earlier message instead of sending that.")


def _time(stamp: str) -> str:
    try:
        return f"{datetime.fromisoformat(stamp).astimezone():%b %d, %I:%M %p}"
    except ValueError:
        return ""


class Discord(browser.Site):
    """Implements dm.Backend. Chrome starts on the first call, not before.

    The window is visible by default. `real_keychain` must stay on for the profile made by
    `mt login discord`: plain Chrome encrypts its cookies with the Keychain, and Playwright's
    default stand-in can't read them. Tests turn it off.
    """
    NAME, HOME_LINK = "Discord", HOME_LINK
    NOT_SIGNED_IN = f"You haven't signed in to Discord. Type quit, then run: {config.command('login discord')}"
    STILL_OPEN = ("The Discord Chrome window is still open, maybe hidden. Click the other Chrome in the Dock and press "
                  "Cmd+Q (your normal Chrome is separate), then open discord again.")

    def __init__(self, base_url: str | None = None, folder: Path | None = None,
                 headless: bool = False, real_keychain: bool = True,
                 timeout: float = 30, confirm_timeout: float = 15):
        super().__init__(Path(folder) if folder else browser.profile("discord"), headless, timeout)
        self.base = (base_url or browser.SITES["discord"].partition("/channels/")[0]).rstrip("/")
        self.real_keychain, self.confirm_timeout = real_keychain, confirm_timeout
        self._direct: set[str] = set()  # chats known to be with one person
        self._doubtful: dict[str, list[Doubt]] = {}  # by chat id
        self._known: set[int] = set()  # messages on the page that can't be what became of a doubtful one

    # ---- dm.Backend ----
    def chats(self) -> list[Chat]:
        with self._site(start=True, no_chat=True):
            if self._in_chat() or self._path() != HOME:
                self._leave()
            self._wait(lambda: self._page.locator(DM_LIST).count(), NO_LIST)
            links = self._page.locator(DM_LINK)
            self._wait(links.count, EMPTY_LIST)
            found = ChatList()
            for chat in self._walk_list(found):
                found.append(chat)
                if len(found) > CHAT_LIMIT:
                    del found[CHAT_LIMIT:]
                    found.cut = True
                    break
            links.first.evaluate(SCROLL_TOP)
            self._page.wait_for_timeout(50)
            self._wait(links.count, EMPTY_LIST)  # drawn again, so the next chat can be opened from the list
            self._check_left(self._in_chat())
            return found

    def open_chat(self, chat: Chat) -> list[Message]:
        if not re.fullmatch(r"[0-9]+", chat.id):
            raise RuntimeError(f"{chat.id!r} isn't a Discord chat.")
        self._open = None
        with self._site(start=True):
            path = f"{HOME}/{chat.id}"
            if self._path() != path:
                link = self._page.locator(f'{DM_LIST} a[href="{path}"]')
                listed = link.count()
                if not listed and self._page.locator(DM_LINK).count():  # not near the visible part of the list
                    listed = any(c.id == chat.id for c in islice(self._walk_list(), CHAT_LIMIT))  # stops there
                if listed:
                    link.first.click()  # waits, if the page is just drawing its rows anew
                else:
                    self._check()  # one may have come up while scrolling
                    self._goto(path)
            rows = self._page.locator(f'li[id^="chat-messages-{chat.id}-"]')
            start = self._page.get_by_role("heading").filter(has_text=BEGINNING).filter(has_text=chat.name)
            self._wait(lambda: self._path() == path and (rows.count() or start.count()),
                       "the chat's messages didn't appear")
            self._sidebar()
            self._open = chat
            return [row.message for row in self._read(chat)]

    def messages(self) -> list[Message]:
        if not self._open:
            raise RuntimeError("No Discord chat is open.")
        with self._site():
            self._check()
            return [row.message for row in self._read(self._open)]

    def send(self, chat: Chat, text: str) -> None:
        text = text.strip()
        _check_text(text)
        if not self._open or self._open.id != chat.id:
            raise NotSent(f"{chat.name} isn't the open chat.")
        with self._site(NotSent):
            # This very box: looking it up again by name could find another chat's after a switch.
            box = self._composer(chat).element_handle()
            self._check_open(chat)
            if self._draft(box):
                raise NotSent("Discord already has an unsent draft in this chat. "
                              "Send or clear it in Discord first.")
            rows = self._read(chat)
            if chat.id in self._direct and not any(row.own for row in rows) \
                    and self._strangers(chat, rows) - {chat.name}:
                raise NotSent("I can't tell which name in this chat is yours, so I couldn't "
                              "check that a message was sent.")
            doubt = Doubt(text, self._settle(chat, rows))
            box.click()
            with self._typing(lambda: self._clear(chat, text)):
                self._page.keyboard.insert_text(text)
                self._page.wait_for_timeout(200)  # let suggestions appear, if any
                if self._page.locator(AUTOCOMPLETE).filter(visible=True).count():
                    box.press("Escape")  # otherwise Enter would pick a suggestion
                    self._page.wait_for_timeout(100)
                    if self._page.locator(AUTOCOMPLETE).filter(visible=True).count():
                        raise NotSent("Discord's suggestions list is in the way.")
                self._check()
                found = self._composer(chat)  # still the right chat, right before Enter
                box = found.element_handle()  # Discord may have drawn it anew for the text
                written, label = box.evaluate(READ_BOX)
                if not _same(text, written.strip(EMPTY)):
                    raise NotSent("The text didn't go into Discord's message box correctly.")
                guard = self._guard(box, RIGHT_BOX, [f"{HOME}/{chat.id}", written, label])
        with self._site(Unconfirmed):
            self._doubtful[chat.id].append(doubt)
            self._enter(box, guard)
            self._confirm(chat, found, written.strip(EMPTY), doubt)

    # ---- sending ----
    def _composer(self, chat: Chat):
        """The message box of exactly this chat, checked by address and by name."""
        self._check_open(chat)
        for label in COMPOSER_LABELS:
            box = self._page.get_by_role("textbox", name=label.format(chat.name), exact=True)
            if box.count() == 1:
                return box
        raise NotSent(f"I can't find a message box for {chat.name}. "
                      "You may not be able to message them, or the chat was renamed.")

    def _confirm(self, chat: Chat, found, written: str, doubt: Doubt) -> None:
        """Wait for the message to arrive. Enter was pressed, so any doubt is reported as unconfirmed.

        An equal message may be on its way: an earlier one of the user's, or in a group one by a member with the user's
        name. So nothing is confirmed until none is, and as many have arrived as may have been sent.
        """
        taken = False  # whether Discord took the text out of the box. What is in there after that is the user's.
        shown = False  # whether all that may be on its way was seen on the page, which then says what becomes of it
        with self._typing(lambda: taken or self._clear(chat, doubt.text), Unconfirmed):
            end = time.monotonic() + self.confirm_timeout
            while True:
                self._check()
                held = self._draft(found) if found.count() == 1 else written
                rows, doubts = self._traces(chat, doubt.text, self._read(chat))  # also checks whose box that was
                taken = taken or written not in held
                states = {row.state for row in rows}
                shown = shown or bool(doubts) and self._waiting(rows) >= len(doubts)
                if states == {"sent"} and taken and doubt in doubts and len(doubts) in (1, len(rows)):
                    self._forget(chat, rows, doubts)
                    return
                failed = "failed" in states and "sending" not in states
                if failed or time.monotonic() >= end:
                    if shown:
                        self._forget(chat, [], doubts)
                    raise Unconfirmed(EARLIER if len(doubts) > 1 else "Discord marked the message as failed." if failed
                                      else "The message didn't show up as sent.")
                self._page.wait_for_timeout(100)

    def _traces(self, chat: Chat, text: str, rows: list[Row]) -> tuple[list[Row], list[Doubt]]:
        """The messages that may be what became of this text, and every doubtful one that any of them may be instead."""
        def fits(row: Row, doubt: Doubt) -> bool:
            return (row.state != "sent" or row.id > doubt.after) and _same(doubt.text, row.text)
        doubts = self._doubtful[chat.id]
        first = min((doubt.after for doubt in doubts), default=0)
        rows = [row for row in rows if row.own and row.id not in self._known
                and (row.state != "sent" or row.id > first) and _same(text, row.text)]
        doubts = [doubt for doubt in doubts if any(fits(row, doubt) for row in rows)]
        first = min((doubt.after for doubt in doubts), default=0)
        return [row for row in rows if row.state != "sent" or row.id > first], doubts

    @staticmethod
    def _waiting(rows: list[Row]) -> int:
        return sum(row.state == "sending" for row in rows)

    def _forget(self, chat: Chat, rows: list[Row], doubts: list[Doubt]) -> None:
        self._known.update(row.id for row in rows)
        self._doubtful[chat.id] = [doubt for doubt in self._doubtful[chat.id] if doubt not in doubts]

    def _settle(self, chat: Chat, rows: list[Row]) -> int:
        """Forget each doubt whose messages all show by now, neither more nor fewer, and note every other message that is
        on its way or has failed. Gives the last message that has arrived."""
        doubts = self._doubtful.setdefault(chat.id, [])
        for doubt in doubts:
            found, same = self._traces(chat, doubt.text, rows)
            if self._waiting(found) >= len(same):  # these are the ones, so they are noted anew below: none has arrived yet
                self._forget(chat, [], same)
            elif not self._waiting(found) and len(found) == len(same):
                self._forget(chat, found, same)
        doubts = self._doubtful[chat.id]
        self._known.update(row.id for row in rows if row.state == "failed" and not any(_same(d.text, row.text) for d in doubts))
        # Only what has arrived has an id made by Discord. Others go by this computer's clock, which may be ahead.
        last = max((row.id for row in rows if row.state == "sent"), default=0)
        sending = [row.text for row in rows if row.own and row.state == "sending"]
        for text in sending:
            if sum(_same(d.text, text) for d in doubts) < sum(_same(text, other) for other in sending):
                doubts.append(Doubt(text, last))
        return last

    def _draft(self, box) -> str:
        return box.evaluate(READ_BOX)[0].strip(EMPTY)

    def _clear(self, chat: Chat, text: str) -> bool:
        """Take this text out of this chat's message box again. Never touches a security check, another chat, or any
        other words, which are the user's. Says whether the box is empty now."""
        self._check()
        box = self._composer(chat).element_handle()
        if self._draft(box):
            written, label = box.evaluate(READ_BOX)
            if not _same(text, written.strip(EMPTY)):
                return False
            guard = self._guard(box, RIGHT_BOX, [f"{HOME}/{chat.id}", written, label], "Backspace")
            try:
                box.press("ControlOrMeta+a")
                box.press("Backspace")
            finally:
                guard.evaluate("g => g.end()")
        empty = not self._draft(box)
        self._check_open(chat)  # otherwise that was another chat's box
        return empty

    # ---- reading ----
    def _walk_list(self, found: ChatList | None = None):
        """Give each chat in the list once, scrolling down from the top. Discord only draws the rows near the visible part.
        If the page never draws the first or last ones, found is marked as cut."""
        links = self._page.locator(DM_LINK)
        end, first, top = time.monotonic() + LIST_LATE, None, False
        while not top and time.monotonic() < end:
            first, before = links.first.evaluate(SCROLL_TOP), first
            top = bool(first) and first == before
            if not top:
                self._page.wait_for_timeout(50)
        seen, more = set(), False
        while True:
            new = [c for c in self._sidebar() if c.id not in seen]
            if new:
                yield from new
                seen.update(c.id for c in new)
                more = links.last.evaluate(SCROLL_DOWN)
                end = time.monotonic() + (LIST_LATE if more else LIST_END)
            elif time.monotonic() > end:
                if found is not None:
                    found.cut = more or not top
                return
            self._page.wait_for_timeout(20)

    def _sidebar(self) -> list[Chat]:
        chats = []
        for link in self._page.locator(DM_LINK).evaluate_all(READ_CHATS):
            chat_id = link["href"].removeprefix("/channels/@me/").rstrip("/")
            if not re.fullmatch(r"[0-9]+", chat_id):
                continue
            label = self._label(link["label"] or "", link["text"])
            if not label:
                raise PageChanged(NO_NAME)
            if label["kind"] == "direct":
                self._direct.add(chat_id)
            name, marker = one_line(label["name"]), label["unread"] or ""
            # Someone can be named "unread, Sam Lee". Only the text drawn in the row tells them from Sam Lee.
            drawn = one_line(link["text"])
            if marker and (name not in drawn or one_line(marker + label["name"]) in drawn):
                name, marker = one_line(marker + label["name"]), ""  # leaves nothing out if that is unclear
            chats.append(Chat(chat_id, name, unread=bool(marker), group=self._is_group(label, link["text"])))
        return chats

    @staticmethod
    def _label(label: str, drawn: str) -> re.Match | None:
        """Read a row's label. Both a name and a status may hold the words "(direct message)", so where the name
        ends is settled by the row, if it draws a shorter one on a line of its own and not the longest. Otherwise
        the longest is taken: sending there is refused, while a shorter one could be someone else's name.
        """
        longest = found = DM_LABEL.match(label)
        lines = {one_line(line) for line in drawn.splitlines()}
        if longest and one_line(longest["name"]) not in lines:
            while found := DM_LABEL.match(label[:found.end("name")]):
                if one_line(found["name"]) in lines:
                    return found
        return longest

    @staticmethod
    def _is_group(found: re.Match, drawn: str) -> bool | None:
        """None if the label can also be read another way and the row doesn't show this name on a line of its own."""
        name = one_line(found["name"])
        if DM_LABEL.match(found.string[:found.end("name")]) and name not in map(one_line, drawn.splitlines()):
            return None
        return found["kind"] == "group"

    @staticmethod
    def _strangers(chat: Chat, rows: list[Row]) -> set[str]:
        """Names on the page that aren't mine, or Discord's own unless a friend is called that."""
        return {row.message.sender for row in rows if not row.own} - ({SYSTEM_SENDER, NOTICE} - {chat.name})

    def _read(self, chat: Chat) -> list[Row]:
        """Each message on the page, oldest first.

        Whose name is mine is a guess (see _my_names), and names aren't unique. So a message is
        only marked as mine in a chat between two people where the friend's own messages show,
        under exactly the name in the chat list. Everywhere else the names Discord shows are kept.
        """
        self._check_open(chat)
        jump = self._page.get_by_role("button", name=JUMP).filter(visible=True)
        if jump.count():  # Discord opened the chat partway up its history
            jump.first.click()
            self._wait(lambda: not jump.count(), "couldn't get to the newest messages")
        page = self._page.evaluate(READ_PAGE, PAGE)
        me = self._my_names(page)
        direct = chat.id in self._direct
        if direct and chat.name in me:
            raise RuntimeError(f"You and {chat.name} have the same name on Discord, "
                               "so I can't tell your messages apart.")
        out, author, last = [], "", 0
        for row in page["rows"]:
            ids = ROW_ID.match(row["id"])
            if not ids or ids[1] != chat.id:
                raise PageChanged("a message doesn't belong to the open chat")
            mid = int(ids[2])
            # A message still on its way has an id made from this computer's clock (low 22 bits zero).
            sending = row["sending"] or mid & 0x3FFFFF == 0
            if not sending:
                if mid <= last:
                    raise PageChanged("messages are out of order")
                last = mid
            when = _time(row["when"])
            if not row["hasBody"] and not row["author"]:  # "Sam started a call." and similar
                author = ""
                notice = one_line(row["whole"])
                out.append(Row(mid, Message(NOTICE, notice, when=when), "sent", notice, False))
                continue
            # Only the first message in a group shows its author.
            author = one_line(row["author"]) or author
            if not author:
                raise PageChanged("a message has no author")
            text = re.sub(r"\n{3,}", "\n\n", clean(row["text"])).strip()
            state = "failed" if row["failed"] else "sending" if sending else "sent"
            extra = MEDIA if row["media"] else MORE if row.get("more") else ""
            shown = " ".join(filter(None, (text, extra, NOTES[state])))
            out.append(Row(mid, Message(author, shown or "[only visible in Discord]", when=when),
                           state, row["text"], author in me))
        if direct and self._strangers(chat, out) == {chat.name}:
            out = [row._replace(message=replace(row.message, mine=row.own)) for row in out]
        return out

    def _my_names(self, page: dict) -> set[str]:
        """My username (from my avatar's label) and display name (the panel's first line)."""
        names = {one_line(page["avatar"].rpartition(", ")[0]),
                 one_line(next((x for x in page["panel"].splitlines() if x.strip()), ""))} - {""}
        if not names:
            raise PageChanged(NOT_ME)
        return names

    # ---- the browser ----
    def _start(self) -> None:
        if self._page:
            self._check()
            return
        self._launch(ignore_default_args=["--use-mock-keychain"] if self.real_keychain else None)
        self._context.set_default_timeout(self.timeout * 1000)

    def _in_chat(self) -> bool:
        path = self._path()
        return (path.startswith("/channels/") and path != HOME
                or bool(self._page.locator(PAGE["row"]).count()))

    def _leave(self) -> None:
        self._check()
        if not self._path().startswith("/channels/"):
            self._load_home()
        if self._in_chat():
            super()._leave()
        self._check()
        self._check_left(self._in_chat())

    def _load_home(self) -> bool:
        self._check()  # one may have come up while waiting for the chat to go
        self._goto(HOME)
        # Discord may still open a chat by itself while it draws the page.
        self._wait(lambda: self._page.locator(DM_LIST).count(), NO_LIST)
        return self._in_chat()

    def _goto(self, path: str) -> None:
        self._load(self.base + path, "domcontentloaded")
        self._check()

    def _address(self) -> str:
        """The page's path, whatever page it is, or "" when it isn't on Discord at all."""
        url = self._page.url
        return re.split(r"[?#]", url[len(self.base):])[0] if url.startswith(self.base + "/") else ""

    def _path(self) -> str:
        """The same, but stops at a sign-in page: once seen, it must never be taken for anything else."""
        path = self._address()
        if path and SIGN_IN_PATH.match(path):
            raise NotSignedIn(SIGN_IN_AGAIN)
        return path

    def _check(self) -> None:
        """Stop at any login or security check."""
        self._path()
        dialog = self._page.locator(DIALOG).filter(has_text=DIALOG_CHECK)
        if self._page.locator(SIGN_IN).filter(visible=True).count() or dialog.filter(visible=True).count():
            raise NotSignedIn(SIGN_IN_AGAIN)

    def _check_open(self, chat: Chat) -> None:
        if self._path() != f"/channels/@me/{chat.id}":
            raise RuntimeError(f"Discord is no longer showing {chat.name}. Open it again.")

    def _wait(self, ready, problem: str) -> None:
        end = time.monotonic() + self.timeout
        while True:
            self._check()
            if ready():
                return
            if time.monotonic() > end:
                self._look_refused()
                raise PageChanged(problem)
            self._page.wait_for_timeout(100)

    def _window_closed(self, e: Exception) -> bool:
        return type(e).__name__ == "TargetClosedError" or super()._window_closed(e)

    def _page_problem(self, e: Exception) -> str:
        if type(e).__name__ == "TimeoutError":
            return "Discord took too long, or something is covering its page."
        if "net::" in str(e):
            return "Discord's page didn't load. Check your internet connection."
        return super()._page_problem(e)
