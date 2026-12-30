"""Instagram DMs, read from the inbox page in Chrome, signed in by `mt login instagram`.

It only does what a person would see and click: it reads the rendered page, clicks a chat,
fills the message box and presses Enter. The one thing it adds to the page, only while sending, can stop
that Enter if the chat has changed (browser.GUARD). When anything looks unfamiliar it stops with an
error instead of guessing. After a sign-in page or security check it won't touch the site
again; make a new Instagram() once the user has dealt with it.
"""
import re
import time
import unicodedata
from collections import namedtuple
from urllib.parse import urlsplit

from . import browser, config
from .dm import Chat, ChatList, Message, NotSent, NotSignedIn, Unconfirmed

# ---- What the page looks like. Labels are Instagram's English ones, so the site's language must be English. ----
# The list was seen on the real page on 2026-12-27. Every chat drawn then was unread, so a read one is a guess.
CHAT_LIST = '[role="navigation"][aria-label="Thread list"]'  # also holds notes, which are not chats
CHAT_ROW = '[role="button"], a[href*="/direct/t/"]'  # one per chat, side by side in one box. The real ones have no link
CHAT_NAME = "span[title]"
CHAT_TEXT = 'span[dir="auto"]'  # the name is in the first, the preview in the next, the time in the last
CHAT_TIME = "abbr"
UNREAD = "Unread"  # hidden text in an unread row. "Active" is hidden in some too
LOADING = '[role="status"]'  # what the last row holds instead of a chat, if the site has more to load
INBOX_LINK = 'a[href="/direct/inbox/"]:has(svg[aria-label="Messages"])'  # others with this address open something else
THREAD_PATH = re.compile(r"/direct/t/([^/?#]+)")  # address of an open chat (and a row's link)
# An open chat, a group, was seen on the real page on 2026-12-30. None of the messages drawn then was the user's own.
TITLE = "h2 span[title]"  # above the messages: the chat's name, exactly as in the list
GROUP = '[role="group"][tabindex="-1"]'  # one for each message. Those far out of view are left out
ARTICLE = '[role="article"]'  # the message itself, in its group. The person's name may be above it
ACTION = re.compile(r"^(?:React|Reply) to message \S+ (.+)$")  # label of a hidden button beside it, with a username
BODY = '[dir="auto"]'  # the message's words, and any other piece of text
WHEN = re.compile(r"\d{1,2}:\d\d\s*(?:[AP]M)?$", re.I)  # how a text between messages ends if it is a date
ABOVE = re.compile(r"\b(?:replied to|sent|forwarded|shared|reacted)\b", re.I)  # in what stands above a message but is no name
ME = "You"  # what READ calls the signed-in user
SENDER_END = re.compile(r"(?<=.) (?:sent$|replied to(?= .))")  # what follows the name in the heading READ makes up
COMPOSER = '[role="textbox"][contenteditable="true"][aria-placeholder^="Message"]'
# Still guesses: how the user's own messages look, apart from being on the right, and what is said of one that failed.
# What the site writes beside a message that hasn't arrived, at the start of a piece of text or after a time or dot.
# Whole phrases, because a link's preview is also beside its message, and may say "Why most diets fail".
NOT_DELIVERED = re.compile(r"(?:^|[·•|]|\d:\d\d(?:\s?[ap]m)?)\W*(?:" + "|".join((
    r"sending\W*$",
    r"(?:message )?failed(?:\W*$|\W+(?:to (?:send|deliver)|tap|click|try|retry)\b)",
    r"(?:(?:your |this )?message )?(?:(?:was|is|has)(?:n['’]t| not)|not)(?: been)? (?:sent|delivered)\b",
    r"(?:(?:we|it|(?:your |this )?message) )?could(?:n['’]t| not) (?:be )?(?:sen[dt]|deliver(?:ed)?)\b",
    r"undelivered\b", r"(?:error|problem) sending\b", r"(?:please )?try again\b",
    r"(?:tap|click) to (?:retry|resend|try again)\b", r"retry\W*$")).replace(" ", r"\s+") + ")", re.I | re.M)
# Beside a message without a link there is no preview, so any such word there leaves a send unconfirmed.
MAYBE_NOT_DELIVERED = re.compile(
    r"sending|fail|error|problem|unable|could|can.t|retry|try again|(?:not|n.t|un)\s*(?:be )?(?:sen[dt]|deliver)", re.I)
LINK = re.compile(r"\w[.:/]+\w")
DIALOG = '[role="dialog"], [role="alertdialog"]'  # e.g. "Turn on notifications"
CHALLENGE = ('input[type="password"], iframe[src*="captcha" i], iframe[title*="captcha" i], '
             'iframe[src*="arkoselabs"]')
# Any page outside this path counts as a sign-in page or security check.
DM_PATH = "/direct/"
# -------------------------------------------------------------------------------------------

SCROLLS = 200  # times the list is scrolled through, at most
LOADS, SEARCH = 3, 10  # times the site is made to load older chats, at most: for `more`, and to find a name
SEE = "To see its hidden window, type show, or /show in a chat."
SETTLE = 2.0  # seconds a sent message must stay on the page without an error
EARLIER = "An earlier message with the same words was never confirmed, so I can't tell which of them arrived."
LOGIN = f"Type quit, then run: {config.command('login instagram')}"
# Problems that also show while no chat is open, so `mt check` can say more about them.
NO_CHATS = "no chats appeared; that is also what an empty inbox looks like to me"
NO_NAME = "a chat without a name or preview"
ODD_LINK = "a chat with an unknown link"

# What any page's scripts need, whatever its parts are called.
TOOLS = """
  const clean = t => (t || '').replace(/\\s+/g, ' ').trim();
  // Emoji may be drawn as pictures, whose alt text is the emoji.
  const words = el => {
    const keep = getComputedStyle(el).whiteSpace.match(/^(pre|break)/);
    return [...el.childNodes].map(n => {
      if (n.nodeType === 3) return keep ? n.data : n.data.replace(/\\s+/g, ' ');
      if (n.nodeType !== 1) return '';
      if (n.tagName === 'IMG') return n.alt;
      if (n.tagName === 'BR') return '\\n';
      const display = getComputedStyle(n).display;
      if (display === 'none') return '';
      return display.startsWith('inline') ? words(n) : '\\n' + words(n) + '\\n';
    }).join('');
  };
  const lines = el => words(el).split('\\n').map(clean).filter(Boolean);
  const shown = el => el.checkVisibility({visibilityProperty: true});
  const all = (root, q) => [...root.querySelectorAll(q)];
  const outermost = found => found.filter(e => !found.some(o => o !== e && o.contains(e)));
  const outer = (root, q) => outermost(all(root, q));
"""
HELPERS = TOOLS + """
  const lists = all(document, s.list).filter(shown);
  // Every row beside one with a name, so that a chat whose name can't be found is noticed and not left out.
  const named = r => all(r, s.name).length > 0;
  const beside = new Set(lists.flatMap(l => all(l, s.row)).filter(named).map(r => r.parentElement));
  const drawn = [...beside].flatMap(b => [...b.children]).filter(r => r.matches(s.row) && shown(r));
  const more = drawn.filter(r => !named(r) && r.querySelector(s.loading)), rows = drawn.filter(r => !more.includes(r));
  const texts = r => all(r, s.text).filter(t => !t.querySelector(`${s.name}, ${s.time}`) && !t.closest(s.time));
  const rowLines = r => all(r, s.name).length === 1
    ? [clean(r.querySelector(s.name).title), texts(r).length ? clean(words(texts(r)[0])) : ''] : [];
  const unread = r => all(r, '*').some(e => !e.children.length && clean(e.textContent) === s.unread && !e.closest(s.text));
  // Only the rows in view are drawn, each at its own height in a tall box that scrolls.
  const tall = [...beside][0], y = r => Math.round(r.getBoundingClientRect().top - tall.getBoundingClientRect().top);
  let scroller = tall;
  while (scroller && !(scroller.scrollHeight > scroller.clientHeight + 1 && /auto|scroll/.test(getComputedStyle(scroller).overflowY)))
    scroller = scroller.parentElement;
  const elsewhere = e => shown(e) && !lists.some(l => l.contains(e));
  const panes = all(document, s.title).filter(elsewhere), boxes = all(document, s.composer).filter(elsewhere);
  const href = r => r.getAttribute('href') || '', title = p => clean(p.title);
  const groups = () => outer(document, s.group).filter(g => elsewhere(g) && (g.querySelector(s.article) || clean(words(g))));
  // The messages with the texts between them, and the texts below them all, such as "Seen".
  const inChat = () => {
    const found = groups();
    let area = found[0];
    while (area && !/auto|scroll/.test(getComputedStyle(area).overflowY)) area = area.parentElement;
    if (!area) return {rows: found, below: []};
    const loose = outer(area, s.body).filter(e => shown(e) && clean(words(e)) && !found.some(g => g.contains(e)));
    const after = e => found.at(-1).compareDocumentPosition(e) & 4;
    const below = loose.filter(e => after(e) && !isDate(e));
    const rows = [...found, ...loose.filter(e => !below.includes(e))].sort((a, b) => a.compareDocumentPosition(b) & 4 ? -1 : 1);
    return {rows, below};
  };
  const isDate = e => !e.matches(s.group) && new RegExp(s.when, 'i').test(clean(words(e)));
  const messageRows = () => inChat().rows;
"""
# Reads everything in one go, so the page can't change halfway through.
READ = "s => {" + HELPERS + """
  const {rows: messages, below} = inChat();
  // The user's own messages are on the right. A username is on both sides only if that is no longer so.
  const article = r => r.querySelector(s.article);
  const onRight = r => {
    const a = article(r).getBoundingClientRect(), g = r.getBoundingClientRect();
    return a.left - g.left > g.right - a.right;
  };
  const user = r => all(r, '[aria-label]').map(e => (clean(e.getAttribute('aria-label')).match(new RegExp(s.action)) || [])[1]).find(Boolean) || '';
  const above = r => outer(r, s.body).filter(e => !article(r).contains(e) && e.compareDocumentPosition(article(r)) & 4 && !e.closest('a'));
  const named_ = r => {
    const found = above(r).map(e => clean(words(e))).filter(t => t && !new RegExp(s.above, 'i').test(t));
    return found.length === 1 && found[0] !== s.me ? found[0] : '';
  };
  const said = messages.filter(r => r.matches(s.group) && article(r));
  const theirs = said.filter(r => !onRight(r)), users = new Set(theirs.map(user).filter(Boolean));
  const names = new Map(theirs.filter(r => user(r) && named_(r)).map(r => [user(r), named_(r)]));
  const isMe = u => u.toLowerCase() === s.me.toLowerCase();
  const sender = r => {  // '' if it isn't clear
    if (onRight(r)) return users.has(user(r)) ? '' : s.me;
    return isMe(user(r)) ? '' : named_(r) || names.get(user(r)) || user(r) || 'Someone';
  };
  return {
    url: location.href,
    challenge: all(document, s.challenge).some(shown),
    dialog: all(document, s.dialog).filter(shown).map(d => lines(d)[0] || 'untitled')[0] || null,
    lists: lists.length,
    chats: rows.map(r => ({
      href: href(r), lines: rowLines(r), unread: unread(r), y: y(r)})),
    list: scroller && {at: scroller.scrollTop, view: scroller.clientHeight, row: rows[0]?.offsetHeight || 0,
                       end: more.length ? Math.min(...more.map(y)) : tall.offsetHeight},
    more: more.length > 0,
    panes: panes.map(title),
    last: messages.indexOf(s.last),
    messages: messages.map(r => {
      const later = !!s.last && s.last.isConnected && !!(s.last.compareDocumentPosition(r) & 4);  // than the last before sending
      if (isDate(r)) return {heads: [], body: '', date: clean(words(r)), more: false, rest: '', later};
      if (!said.includes(r))  // what the site itself says, such as who named the group, or a missed call
        return {heads: [s.site + ' sent'], body: lines(r).join('\\n'), date: '', more: true, rest: '', later};
      const bodies = outer(r, s.body).filter(b => article(r).contains(b)), who = sender(r);
      // Whatever else is said of it, such as "Failed to send", in words or in the label of a picture.
      const buttons = all(r, s.group_label), rest = [], walk = document.createTreeWalker(r, NodeFilter.SHOW_TEXT);
      const skip = e => [...bodies, ...buttons].some(o => o.contains(e));
      while (walk.nextNode()) if (!skip(walk.currentNode)) rest.push(walk.currentNode.data);
      rest.push(...all(r, '[aria-label]').filter(e => !skip(e) && !e.closest('a')).map(e => e.getAttribute('aria-label')));
      if (r === said.at(-1)) rest.push(...below.map(e => clean(words(e))).filter(t => !/^Seen\\b/.test(t)));
      return {heads: who ? [who + ' sent'] : [], body: bodies.map(b => lines(b).join('\\n')).filter(Boolean).join('\\n'),
              date: '', more: true, rest: rest.map(clean).filter(Boolean).join('\\n'), later};
    }),
    composers: boxes.map(b => clean(words(b))),
  };
}"""


def scripts(helpers: str) -> tuple[str, str, str]:
    """The other questions asked of the page, for a site whose helpers find its parts."""
    last_row = "s => {" + helpers + "return messageRows().pop(); }"
    # The one row with this link, or with this name if rows have no links.
    find_row = "([s, thread, name]) => {" + helpers + """
  const found = rows.filter(r => thread
    ? (href(r).match(new RegExp(s.thread)) || [])[1] === thread
    : rowLines(r)[0] === name);
  return found.length === 1 ? found[0] : null;
}"""
    # Whether this is still the message box of the chat with this address and label, holding exactly this text.
    right_box = "(box, [s, thread, label, text]) => {" + helpers + """
  return (location.pathname.match(new RegExp(s.thread)) || [])[1] === thread
    && panes.length === 1 && clean(title(panes[0])) === label
    && boxes.length === 1 && boxes[0] === box && clean(words(box)) === text;
}"""
    return last_row, find_row, right_box


LAST_ROW, FIND_ROW, RIGHT_BOX = scripts(HELPERS)
SCROLL = "([s, to]) => {" + HELPERS + "if (scroller) scroller.scrollTop = to; }"
SELECTORS = {"name": CHAT_NAME, "text": CHAT_TEXT, "time": CHAT_TIME, "loading": LOADING,
             "thread": THREAD_PATH.pattern, "list": CHAT_LIST, "row": CHAT_ROW, "unread": UNREAD, "title": TITLE,
             "group": GROUP, "group_label": '[role="group"][aria-label]', "article": ARTICLE, "action": ACTION.pattern,
             "body": BODY, "when": WHEN.pattern, "above": ABOVE.pattern, "me": ME, "site": "Instagram",
             "composer": COMPOSER, "challenge": CHALLENGE, "dialog": DIALOG}


# Messages with the same words that were never confirmed: the last row before the first of them, what that row says,
# and how often Enter was pressed. Once the row is lost, says is None, and they can't be counted any more.
Doubt = namedtuple("Doubt", "row says enters")


class PageChanged(RuntimeError):
    def __init__(self, what: str, name: str = "Instagram"):
        hint = (f" To see what changed, type quit, then run: {config.command(f'check {name.lower()}')}"
                if what in (NO_CHATS, NO_NAME, ODD_LINK) else "")
        super().__init__(f"{name}'s page doesn't look as expected ({what}), so I stopped instead "
                         f"of guessing.{hint}")


def _clean(text: str) -> str:
    return " ".join(text.split())


class Instagram(browser.Site):
    """A dm.Backend. Chrome starts at the first call; use it from one thread only.

    LinkedIn's inbox works the same way, so linkedin.py replaces only what is set here and how a message is read.
    """
    NAME, HOME_LINK = "Instagram", INBOX_LINK
    NOT_SIGNED_IN = f"You haven't signed in to Instagram yet. {LOGIN}"
    STILL_OPEN = ("Instagram's Chrome window is still open from signing in or from another mini terminal. "
                  "It may be hidden: click the other Chrome in the Dock, press Cmd+Q, then open Instagram again.")
    # Playwright allows one browser session per thread.
    NO_PLAYWRIGHT = "Couldn't start Chrome. Close the other DM app first."
    LOGIN, SELECTORS, THREAD_PATH, DM_PATH = LOGIN, SELECTORS, THREAD_PATH, DM_PATH
    READ, LAST_ROW, FIND_ROW, RIGHT_BOX = READ, LAST_ROW, FIND_ROW, RIGHT_BOX

    def __init__(self, base_url: str = "", *, headless: bool = False, timeout: float = 20):
        site = self.NAME.lower()
        super().__init__(browser.profile(site), headless, timeout)
        self.url = base_url or browser.SITES[site]
        self._open: tuple[Chat, str] | None = None  # the open chat and its address's id
        self._addresses: dict[str, str] = {}  # the id last opened under each name
        self._doubtful: dict[tuple[str, str], Doubt] = {}  # messages that may still arrive, by (id, text)
        self._last = None  # the last row on the page before sending
        self._loads = 0  # how often the user's wish for older chats made the site load some

    # ---- the interface ----
    def chats(self) -> list[Chat]:
        with self._site(start=True, no_chat=True):
            page = self._wait_for_list()
            if self._in_chat(page):  # left open, or Instagram opened one by itself
                self._leave()
                page = self._wait_for_list()
                self._check_left(self._in_chat(page))
            return self._chat_list(page)

    def older(self, wanted=None) -> list[Chat]:
        with self._site(no_chat=True):
            page = self._wait_for_list()
            if self._in_chat(page):
                self._leave()
                page = self._wait_for_list()
                self._check_left(self._in_chat(page))
            return self._chat_list(self._load_older(page, SEARCH if wanted else LOADS, wanted))

    def open_chat(self, chat: Chat) -> list[Message]:
        if chat.name == ME:
            raise RuntimeError(f"This chat is named {ME}, so I can't tell your messages apart.")
        with self._site(start=True):
            self._open = self._last = None
            listed, _ = self._listed(self._wait_for_list())
            if self._loads and chat not in listed.values() and chat.id not in [c.id for c in listed.values()]:
                # The page was loaded again since, and so forgot the older chats the user asked for.
                listed, _ = self._listed(self._load_older(self._read(), self._loads, lambda c: c.id == chat.id))
            ids = [c.id for c in listed.values()]
            if ids.count(chat.id) != 1:
                raise RuntimeError(
                    f"{chat.name} is no longer in the chat list. Refresh and try again." if chat.id not in ids
                    else f"Several chats are named {chat.name}, and I can't tell them apart. Open it on {self.NAME}.")
            self._bring(next(at for at, c in listed.items() if c.id == chat.id))
            by_name = chat.id.startswith("name:")
            row = self._page.evaluate_handle(
                self.FIND_ROW, [self.SELECTORS, "" if by_name else chat.id, chat.name]).as_element()
            if not row:
                raise RuntimeError(f"The chat list moved before I could open {chat.name}. Try again.")
            row.click(timeout=self.timeout * 1000)

            def arrived(page):
                return self._is_open(page, chat) and page["messages"]
            try:
                page = self._wait(arrived, "")
            except PageChanged:
                page = self._look()  # which part is missing, without anything that is private
                parts = {"its address": self._thread(page), "its name": page["panes"], "messages": page["messages"]}
                missing = " or ".join(part for part, found in parts.items() if not found)
                raise self._odd(f"{chat.name}'s messages didn't appear; " + (f"found no {missing}" if missing else "another chat did")) from None
            thread = self._thread(page)
            if by_name and self._addresses.get(chat.name, thread) != thread:
                self._leave()
                raise RuntimeError(f"This isn't the {chat.name} you opened before, but someone else with that name. "
                                   f"I can't tell them apart, so open the chat on {self.NAME}.")
            self._addresses[chat.name] = thread
            self._open = (chat, thread)
            return self._messages(page)

    def messages(self) -> list[Message]:
        with self._site():
            if not self._open:
                raise RuntimeError("No chat is open.")
            page = self._read()
            if not self._still_open(page):
                raise RuntimeError("Chrome is showing a different chat. Go back and open this one again.")
            if not page["messages"]:
                raise self._odd("the messages disappeared")
            return self._messages(page)

    def send(self, chat: Chat, text: str) -> None:
        text = text.strip()
        if not text or any(unicodedata.category(c) in ("Cc", "Zl", "Zp") for c in text):
            raise NotSent("A message must be one line of text.")
        with self._site(NotSent):
            def ready(page) -> bool:
                return bool(self._open and self._open[0].id == chat.id
                            and self._open[0].name == chat.name and self._still_open(page))
            # This very box, found before the checks: a selector would find another chat's box after a switch.
            box = self._page.locator(self.SELECTORS["composer"]).filter(visible=True)
            box = box.element_handle(timeout=self.timeout * 1000) if box.count() == 1 else None
            page = self._read()
            if not ready(page):
                raise RuntimeError(f"{chat.name} isn't the chat open in Chrome. Open it again first.")
            if not box or len(page["composers"]) != 1:
                raise self._odd("no single message box")
            if page["composers"][0]:
                raise RuntimeError(f"There's an unfinished message in {self.NAME}'s message box. "
                                   f"{SEE} Clear it there first.")
            self._sendable(page)
            self._messages(page)  # if these can't be understood, neither could a confirmation
            key = (self._open[1], _clean(text))
            # After a doubt, count from the same row as then, so that the earlier messages must show as well.
            doubt = self._doubtful.get(key)
            self._last = doubt and doubt.row
            counted = bool(doubt and doubt.says and self._last_row(self._look()) == doubt.says)
            if not counted:
                self._last = self._page.evaluate_handle(self.LAST_ROW, self.SELECTORS).as_element()
            enters = doubt.enters + 1 if counted else 1
            with self._typing(lambda: self._clear(box, ready)):
                box.fill(text, timeout=self.timeout * 1000)
                page = self._read()
                if not ready(page) or page["composers"] != [_clean(text)]:
                    raise RuntimeError("The chat or message box changed while I was filling it in.")
                self._sendable(page)
                says = doubt.says if counted else None if doubt else self._last_row(page)
                guard = self._guard(box, self.RIGHT_BOX,
                                    [self.SELECTORS, self._open[1], chat.name, _clean(text)])
        # From here on it may have been sent, so every failure must say so.
        self._doubtful[key] = Doubt(self._last, says, enters)
        with self._site(Unconfirmed):
            self._enter(box, guard)

            def appeared(page):
                # Older messages may load at any time, so only what comes after the last one there was counts.
                return (ready(page) and self._count(page, text) == enters and page["composers"] == [""]
                        and not (counted and self._last_row(page) != says))
            # The site may show a message before it is delivered, then mark it as failed.
            try:
                self._wait(appeared, "", hold=SETTLE)
            except NotSignedIn:
                raise
            except RuntimeError as e:
                cleared = self._clear(box, ready)  # if Enter did nothing, don't leave a draft behind
                raise RuntimeError((EARLIER if doubt else "The message didn't appear, or was marked as not delivered.")
                                   + ("" if cleared else f" {browser.LEFT}")) from e
            if doubt and not counted:
                raise RuntimeError(EARLIER)
            del self._doubtful[key]

    def _odd(self, what: str) -> PageChanged:
        return PageChanged(what, self.NAME)

    def _sendable(self, page: dict) -> None:
        """Fail if Enter wouldn't send."""

    # ---- Chrome ----
    def _clear(self, box, ready) -> bool:
        """Empty the message box, which held nothing before, if it's still this chat's. Says whether it is empty now."""
        from playwright.sync_api import Error
        try:
            if ready(page := self._look()) and any(page["composers"]):
                box.fill("", timeout=browser.LEAVE_WAIT * 1000)
                page = self._look()
            return ready(page) and page["composers"] == [""]
        except Error:
            return False  # only tidying up; the real error is already being raised

    def _in_chat(self, page: dict | None = None) -> bool:
        page = page or self._look()
        return bool(self._thread(page) or page["panes"])

    def _load_home(self) -> bool:
        self._load(self.url, "commit")
        # The site may still open a chat by itself while it draws the page.
        return self._in_chat(self._wait_for_list())

    def _start(self) -> None:
        if self._page:
            return
        self._launch(
            args=["--window-size=1280,900"],
            # The sign-in was saved by ordinary Chrome, with its key in the Mac's Keychain.
            # With these test-only flags Chrome couldn't read it and would look signed out.
            ignore_default_args=["--use-mock-keychain", "--password-store=basic"])
        from playwright.sync_api import Error
        try:
            self._load(self.url, "commit")
        except Error:
            self.close()
            raise RuntimeError(f"The connection failed, or {self.NAME} refused it.") from None

    # ---- reading the page ----
    def _check(self) -> None:
        self._look()

    def _look(self) -> dict:
        """Everything on the page. Stops at a sign-in page or security check."""
        from playwright.sync_api import Error
        try:
            page = self._page.evaluate(self.READ, {**self.SELECTORS, "last": self._last})
        except Error:
            if not self._last:
                raise
            self._last = None  # it belonged to a page that is gone
            page = self._page.evaluate(self.READ, self.SELECTORS)
        here, home = urlsplit(page["url"]), urlsplit(self.url)
        if page["challenge"] or here[:2] != home[:2] or not here.path.startswith(self.DM_PATH):
            raise NotSignedIn(f"{self.NAME} is asking you to sign in or pass a security check. {self.LOGIN}")
        return page

    def _read(self) -> dict:
        page = self._look()
        if page["dialog"]:
            raise RuntimeError(f"{self.NAME} is showing a box titled {page['dialog'][:60]!r}. "
                               f"{SEE} Answer it there, then try again.")
        return page

    def _wait(self, ready, problem: str, hold: float = 0.3, timeout: float | None = None) -> dict:
        """Read until ready(page) has stayed true, with the same messages, for hold seconds."""
        from playwright.sync_api import Error
        end, last, since = time.monotonic() + (self.timeout if timeout is None else timeout) + hold, None, 0.0
        while time.monotonic() < end:
            try:
                page = self._read()
            except Error:  # the page was replaced while being read
                if self._page.is_closed():
                    raise
                page = None
            now = time.monotonic()
            if not page or not ready(page):
                last = None
            elif last is None or self._settling(page) != self._settling(last):
                last, since = page, now
            elif now - since >= hold:
                return page
            self._page.wait_for_timeout(100)
        self._look_refused()
        raise self._odd(problem)

    @staticmethod
    def _settling(page: dict) -> tuple:
        return len(page["chats"]), page["messages"]

    def _wait_for_list(self) -> dict:
        return self._wait(lambda p: p["lists"] == 1 and p["chats"], NO_CHATS)

    def _bring(self, at: int) -> dict | None:
        """Scroll until the chat at this height is drawn, or anything further down. None if that doesn't happen."""
        page = self._read()
        here = page.get("list")
        # A row that is drawn but out of view may be on its way out.
        if not here or (here["at"] <= at <= here["at"] + here["view"] - here["row"]
                        and any(row["y"] == at for row in page["chats"])):
            return page
        # Never so far that the row after the last chat shows, or even touches the view: that makes the site fetch more.
        self._page.evaluate(SCROLL, [self.SELECTORS, max(0, min(at, here["end"] - here["view"] - 2))])
        try:
            return self._wait(lambda p: any(row["y"] >= at for row in p["chats"])
                              and (at or p["chats"][0]["y"] == 0), "", hold=0.1, timeout=min(self.timeout, 3))
        except PageChanged:
            return None

    def _chat_list(self, page: dict) -> ChatList:
        listed, cut = self._listed(page)
        chats = ChatList(listed.values())
        chats.cut, chats.older = cut, page.get("more", False)
        self._check_left(self._in_chat())  # the site may have opened one meanwhile
        return chats

    def _load_older(self, page: dict, times: int, wanted=None) -> dict:
        """Scroll to the end of the list, as a person would, so that the site adds older chats. Stops at one that is
        wanted, and the first time the site adds nothing."""
        for _ in range(times):
            if not page["more"] or not page["list"]:
                break
            end = page["list"]["end"]
            self._page.evaluate(SCROLL, [self.SELECTORS, end])
            try:
                page = self._wait(lambda p, end=end: p["list"] and (p["list"]["end"] > end or not p["more"]), "")
            except PageChanged:
                break
            self._loads += 1
            if wanted and any(map(wanted, self._listed(page, end)[0].values())):
                break
        return self._read()

    def _listed(self, page: dict, start: int = 0) -> tuple[dict[int, Chat], bool]:
        """Every chat the site has loaded, by its height in the list, and whether there may be others."""
        found: dict[int, Chat] = {}
        page = self._bring(start) or page  # even at the top: just after a jump there, other rows may still be drawn
        for _ in range(SCROLLS):
            found.update(zip((row.get("y", i) for i, row in enumerate(page["chats"])), self._chats(page), strict=True))
            here = page.get("list")
            if not here or max(found) + here["row"] >= here["end"] - 1:
                break
            if not (after := self._bring(max(found) + here["row"])):
                break
            page = after
        here = page.get("list")
        gone = bool(here) and len(found) * here["row"] < here["end"] - 1
        if here and here["at"]:
            self._page.evaluate(SCROLL, [self.SELECTORS, 0])
        return dict(sorted(found.items())), gone or page.get("more", False)

    def _chats(self, page: dict) -> list[Chat]:
        chats = []
        for row in page["chats"]:
            if len(row["lines"]) < 2 or not row["lines"][0]:
                raise self._odd(NO_NAME)
            name, preview = row["lines"][:2]
            link = self.THREAD_PATH.search(row["href"])
            if row["href"] and not link:
                raise self._odd(ODD_LINK)
            # Without a link the name is all there is; open_chat refuses if it isn't unique.
            chats.append(Chat(link[1] if link else f"name:{name}", name, preview, row["unread"]))
        return chats

    def _thread(self, page: dict) -> str:
        found = self.THREAD_PATH.search(urlsplit(page["url"]).path)
        return found[1] if found else ""

    def _is_open(self, page: dict, chat: Chat) -> bool:
        """Both the address and the messages' label must point to this chat."""
        thread = self._thread(page)
        return (bool(thread) and (chat.id.startswith("name:") or chat.id == thread)
                and [_clean(p) for p in page["panes"]] == [chat.name])

    def _still_open(self, page: dict) -> bool:
        return bool(self._open) and self._is_open(page, self._open[0]) and self._thread(page) == self._open[1]

    @staticmethod
    def _is_date(row: dict) -> bool:
        return bool(row["date"]) and not row["heads"] and not row["body"] and not row.get("more")

    def _messages(self, page: dict) -> list[Message]:
        found, when = [], ""
        for row in page["messages"]:
            if self._is_date(row):
                when = row["date"]
                continue
            heading = row["heads"][0] if len(row["heads"]) == 1 else ""
            ends = [m.start() for m in SENDER_END.finditer(heading)]
            if not ends:
                raise PageChanged("a message without a clear sender")
            # "You replied to Sam sent" may be from me or from "You replied to Sam", so show all of it.
            who = heading[:ends[0]] if len(ends) == 1 else heading
            mine = who == ME
            text = row["body"] or "[not text: see it on Instagram]"
            if mine and NOT_DELIVERED.search(row["rest"]):
                text += " [not delivered]"
            found.append(Message(who, text, mine, when))
        return found

    @staticmethod
    def _last_row(page: dict) -> tuple | None:
        """What the row that was last before sending says now. None if it is gone."""
        at = page["last"]
        return (page["messages"][at]["heads"], page["messages"][at]["body"]) if at >= 0 else None

    def _count(self, page: dict, text: str) -> int:
        """How many delivered messages of mine, sent since the last row before sending, say exactly this."""
        rows = [r for r in page["messages"] if not self._is_date(r)]
        undelivered = NOT_DELIVERED if LINK.search(text) else MAYBE_NOT_DELIVERED
        return sum(m.mine and r.get("later", True) and _clean(m.text) == _clean(text)
                   and not undelivered.search(r["rest"])
                   for m, r in zip(self._messages(page), rows, strict=True))
