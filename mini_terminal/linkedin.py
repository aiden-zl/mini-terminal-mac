"""LinkedIn messages, read from the page LinkedIn draws in the app's own Chrome profile, signed in by `mt login linkedin`.

Only the messages page is ever loaded: no feed, profiles, jobs, posts or invitations. Everything Instagram's backend
does, and refuses to do, holds here too. This file says only where LinkedIn's page keeps things and how to read a message.
"""
import re

from . import config, instagram
from .dm import Message, NotSent

# ---- Guesses about the real page. Nothing below has been checked against linkedin.com. ----
# Most are class names seen in public descriptions of the page, which LinkedIn may change at any time.
CHAT_LIST = '.msg-conversations-container__conversations-list, ul[aria-label="Conversation List"]'
CHAT_ROW = ".msg-conversation-listitem"
CHAT_NAME = ".msg-conversation-listitem__participant-names, .msg-conversation-card__participant-names"
CHAT_PREVIEW = ".msg-conversation-card__message-snippet"
CHAT_UNREAD = ".msg-conversation-card__unread-count, .notification-badge--show"
CHAT_KIND = ".msg-conversation-card__pill"  # "InMail" or "Sponsored"
CHAT_LINK = 'a[href*="/messaging/thread/"]'
THREAD_PATH = re.compile(r"/messaging/thread/(?!new(?:[/?#]|$))([^/?#]+)")
NEW_LINK = 'a[href*="/messaging/thread/new"], a[href*="/messaging/compose"]'  # shows the list and no chat
PANE = ".msg-s-message-list-content"
TITLE = ".msg-entity-lockup__entity-title"  # above the open chat's messages: its name, as in the list
MESSAGE_ROW = ".msg-s-message-list__event"
EVENT = ".msg-s-event-listitem"  # the message in such a row
OTHERS = ".msg-s-event-listitem--other"  # it is from someone else
SENDER = ".msg-s-message-group__name"  # only on the first of several from one person
BODY = ".msg-s-event-listitem__body"
DAY = ".msg-s-message-list__time-heading"
TIME = ".msg-s-message-group__timestamp"
STATE = '[class*="sending-indicator"]'  # a small picture whose label says "Sending", "Sent at" or "Failed"
COMPOSER = '[role="textbox"].msg-form__contenteditable'
SEND_BUTTON = ".msg-form__send-button"  # shown only if the user chose to send by clicking; Enter then starts a new line
DIALOG = '[role="dialog"]:not([class*="msg-overlay"]), [role="alertdialog"]'
OUTLET = "#interop-outlet"  # the page may keep all of this in a sealed part (a shadow root) in here
DM_PATH = "/messaging/"  # any page outside this counts as a sign-in page or security check
# -------------------------------------------------------------------------------------------

LOGIN = f"Type quit, then run: {config.command('login linkedin')}"
CLICK_TO_SEND = ("LinkedIn is set to send with its Send button, so Enter wouldn't send this. In LinkedIn, open a chat, click the "
                 "three dots beside Send, and choose Press Enter to Send.")
HELPERS = instagram.TOOLS + """
  const roots = [document, ...all(document, s.outlet).map(o => o.shadowRoot).filter(Boolean)];
  const find = q => outermost(roots.flatMap(r => all(r, q)).filter(shown));
  const one = (root, q) => {
    const found = outer(root, q).filter(shown).map(e => clean(words(e)));
    return found.length === 1 ? found[0] : '';
  };
  const lists = find(s.list), rows = lists.flatMap(l => outer(l, s.row));
  const rowLines = r => [one(r, s.name), [one(r, s.kind), one(r, s.preview)].filter(Boolean).join(': ')];
  const href = r => (r.matches(s.link) ? r : r.querySelector(s.link))?.getAttribute('href') || '';
  const panes = find(s.pane), boxes = find(s.composer), titles = find(s.title);
  const title = () => titles.length === 1 ? clean(words(titles[0])) : '';
  const messageRows = () => panes.flatMap(p => outer(p, s.message)).filter(r => r.querySelector(s.event) || clean(words(r)));
"""
READ = "s => {" + HELPERS + """
  const messages = messageRows();
  return {
    url: location.href,
    challenge: all(document, s.challenge).some(shown),
    dialog: find(s.dialog).map(d => lines(d)[0] || 'untitled')[0] || null,
    lists: lists.length,
    chats: rows.map(r => ({href: href(r), lines: rowLines(r), unread: all(r, s.unread).some(shown)})),
    panes: panes.map(title),
    button: find(s.button).length > 0,
    last: messages.indexOf(s.last),
    messages: messages.map(r => {
      const events = all(r, s.event), heads = all(r, s.sender), bodies = outermost(all(r, s.body));
      const dates = [...all(r, s.day), ...all(r, s.time)], rest = all(r, s.state).flatMap(e =>
        [e, ...all(e, '*')].flatMap(x => [x.getAttribute('title'), x.getAttribute('aria-label')]));
      const walk = document.createTreeWalker(r, NodeFilter.SHOW_TEXT);
      while (walk.nextNode())
        if (![...heads, ...bodies, ...dates].some(e => e.contains(walk.currentNode))) rest.push(walk.currentNode.data);
      return {heads: [...new Set(heads.map(h => clean(words(h))))].filter(Boolean),
              body: bodies.map(b => lines(b).join('\\n')).filter(Boolean).join('\\n'),
              events: events.length, others: events.filter(e => e.matches(s.others)).length,
              date: dates.map(d => clean(words(d))).filter(Boolean).join(' '),
              day: all(r, s.day).length > 0,
              said: lines(r).join(' '),
              rest: rest.map(clean).filter(Boolean).join('\\n'),
              later: !!s.last && s.last.isConnected && !!(s.last.compareDocumentPosition(r) & 4)};
    }),
    composers: boxes.map(b => clean(words(b))),
  };
}"""
SELECTORS = {"thread": THREAD_PATH.pattern, "list": CHAT_LIST, "row": CHAT_ROW, "name": CHAT_NAME, "preview": CHAT_PREVIEW,
             "unread": CHAT_UNREAD, "kind": CHAT_KIND, "link": CHAT_LINK, "pane": PANE, "title": TITLE, "message": MESSAGE_ROW,
             "event": EVENT, "others": OTHERS, "sender": SENDER, "body": BODY, "day": DAY, "time": TIME, "state": STATE,
             "composer": COMPOSER, "button": SEND_BUTTON, "dialog": DIALOG, "challenge": instagram.CHALLENGE, "outlet": OUTLET}


class LinkedIn(instagram.Instagram):
    NAME, HOME_LINK = "LinkedIn", NEW_LINK
    NOT_SIGNED_IN = f"You haven't signed in to LinkedIn yet. {LOGIN}"
    STILL_OPEN = ("LinkedIn's Chrome window is still open from signing in or from another mini terminal. "
                  "It may be hidden: click the other Chrome in the Dock, press Cmd+Q, then open LinkedIn again.")
    LOGIN, SELECTORS, THREAD_PATH, DM_PATH = LOGIN, SELECTORS, THREAD_PATH, DM_PATH
    READ = READ
    LAST_ROW, FIND_ROW, RIGHT_BOX = instagram.scripts(HELPERS)

    def _sendable(self, page: dict) -> None:
        if page["button"]:
            raise NotSent(CLICK_TO_SEND)

    @staticmethod
    def _is_date(row: dict) -> bool:
        return False  # a day is written above a message, in the same row

    def _messages(self, page: dict) -> list[Message]:
        """Only the first message in a row from one person names them. Whose it is must be certain for every message."""
        found, who, was_mine, when = [], "", None, ""
        mine_named, others_named = set(), set()
        for row in page["messages"]:
            when = row["date"] or when
            if not row["events"]:  # such as "Ann joined the conversation"
                found.append(Message("LinkedIn", row["said"], False, when))
                continue
            mine = row["others"] == 0
            if row["events"] > 1 or len(row["heads"]) > 1 or not row["heads"] and mine != was_mine:
                raise self._odd("a message without a clear sender")
            if row["heads"]:
                who = row["heads"][0]
                (mine_named if mine else others_named).add(who)
            was_mine = mine
            text = row["body"] or "[not text: see it on LinkedIn]"
            if mine and instagram.NOT_DELIVERED.search(row["rest"]):
                text += " [not delivered]"
            found.append(Message("You" if mine else who, text, mine, when))
        # If the mark for other people's messages is ever renamed, theirs would all look like the user's.
        if len(mine_named) > 1 or mine_named & others_named or any(name in pane for name in mine_named for pane in page["panes"]):
            raise self._odd("messages that may not be yours")
        return found
