"""`mt check discord`, `mt check instagram` and `mt check linkedin`: one look at the page that shows no chat, to see which
of the app's guesses about the site hold.

It loads that page once and only reads it, with the backends' own functions and selectors. It never
clicks, types, scrolls or loads anything else. If the site shows a chat, a sign-in page or a security
check, it closes the window at once.

What it reads becomes whole numbers before anything else happens to it, and the report is made only
of those numbers and the fixed words below. So the report can't hold a name, message, link or id.
"""
import re
import sys
import time
from collections import namedtuple
from urllib.parse import urlsplit

from . import browser, config, discord_dm, instagram, linkedin
from .dm import NotSignedIn
from .text import one_line

Line = namedtuple("Line", "key mark text")
YES, NO, NOTE, SKIP = "yes", "NO", "note", "--"  # NOTE is for the user to judge; SKIP had nothing to look at
POLL = 250  # milliseconds between looks while the page is still being drawn

LANGUAGE = "document.documentElement.lang.trim().toLowerCase()"
FAILED = "The page couldn't be opened or read, or its window was closed."
CANT_CHECK = """\
Can't be checked without opening a chat:
  - whether messages can be read, in the right order and with the right sender
  - which messages are yours
  - whether the message box is found, and whether a sent message is confirmed
  - whether leaving a chat works
Can't be judged by this check:
  - whether the names it found are the right ones; it only saw that something was there
  - chats further down the list, which the site hasn't drawn yet"""
OWN_NAME = "\n  - whether the name in your own area is really yours"


class Stop(RuntimeError):
    """Look no further. Its text is the key of the report line that says why."""


def _line(key: str, good: bool | None, words: str, *numbers: int, no: str = "") -> Line:
    """good=None means there was nothing to look at. Only whole numbers can be put into the words."""
    if not all(isinstance(n, int) for n in numbers):
        raise TypeError("only numbers may enter the report")
    return Line(key, SKIP if good is None else YES if good else NO,
                words.format(*map(int, numbers)) + (f" {no}" if no and good is False else ""))


def _shared(facts: dict[str, int]) -> list[Line]:
    return [
        _line("unread", True, "Chats marked unread: {}. Compare that with what you see on the site.",
              facts["unread"])._replace(mark=NOTE if facts["read"] else SKIP),
        _line("language", None if facts["english"] < 0 else bool(facts["english"]),
              "The page says it is in English.", no="It isn't. Set the site to English."),
    ]


# ---- Discord ----
def _look_discord(d: discord_dm.Discord) -> dict[str, int]:
    d._check()
    if d._in_chat():
        raise Stop("chat")
    if not d._path():
        raise Stop("elsewhere")
    d._look_refused()
    page = d._page

    def count(selector: str) -> int:
        return page.locator(selector).count()
    links = page.locator(discord_dm.DM_LINK).evaluate_all(discord_dm.READ_CHATS)
    chats = [x for x in links if re.fullmatch(re.escape(discord_dm.HOME) + "/[0-9]+/?", x["href"])]
    labels = [(discord_dm.DM_LABEL.match(x["label"] or ""), x["text"]) for x in chats]
    try:
        listed = d._sidebar()
    except discord_dm.PageChanged:
        listed = []
    seen = page.evaluate(discord_dm.READ_PAGE, discord_dm.PAGE)
    try:
        own = bool(d._my_names(seen))
    except discord_dm.PageChanged:
        own = False
    language = page.evaluate(LANGUAGE)
    return {
        "home": d._path() == discord_dm.HOME, "lists": count(discord_dm.DM_LIST), "links": len(links),
        "anywhere": count(f'a[href^="{discord_dm.HOME}/"]'), "chats": len(chats),
        "unlabelled": sum(not x["label"] for x in chats), "named": sum(bool(m) for m, _ in labels),
        "drawn": sum(bool(m) and one_line(m["name"]) in one_line(text) for m, text in labels),
        "read": len(listed), "unread": sum(c.unread for c in listed),
        "areas": count(discord_dm.PAGE["me"]), "avatar": bool(seen["avatar"]), "own": own,
        "back": page.locator(discord_dm.HOME_LINK).filter(visible=True).count(),
        "boxes": page.locator(discord_dm.DIALOG).filter(visible=True).count(),
        "english": language.startswith("en") if language else -1,
    }


def _report_discord(f: dict[str, int]) -> list[Line]:
    chats, named = f["chats"], f["named"]
    return [
        _line("address", bool(f["home"]), f"The page stayed at its usual address, {discord_dm.HOME}."),
        # The app itself only stops at a security check's box, so another one isn't a wrong guess.
        _line("box", True, "Boxes over the page: {}. One can get in the way: run mt login discord, answer it "
              "there, then quit that window." if f["boxes"] else "Boxes over the page: {}.", f["boxes"],
              )._replace(mark=NOTE if f["boxes"] else YES),
        _line("list", f["lists"] > 0, f"The chat list was found: {{}}. Looked for {discord_dm.DM_LIST}", f["lists"]),
        _line("chats", f["links"] > 0 if f["lists"] else None,
              "Chats found in the list: {}. Links to chats anywhere on the page: {}.", f["links"], f["anywhere"],
              no="(An account with no chats looks the same.)"),
        _line("ids", chats == f["links"] if f["links"] else None,
              "Chats with an address the app understands: {} of {}.", chats, f["links"]),
        _line("names", named == chats if chats else None,
              "Chats with a label the app can read: {} of {}. With no label at all: {}. "
              'Looked for "... (direct message)" or "... (group message)"', named, chats, f["unlabelled"]),
        _line("drawn", f["drawn"] == named if named else None,
              "Chats whose row also shows the name in its label: {} of {}.", f["drawn"], named,
              no="Unread chats may get a wrong name."),
        _line("reader", f["read"] >= chats if chats else None,
              "The app's own list reader worked. Chats it read: {} of {}.", f["read"], chats),
        _line("me", f["areas"] > 0, f"Your own area was found: {{}}. Looked for {discord_dm.PAGE['me']}", f["areas"]),
        _line("own name", bool(f["own"]) if f["areas"] else None,
              "Your own area has a name in it. From your picture's label: {} (0 is normal).", f["avatar"]),
        _line("back link", f["back"] > 0, f"The Friends link was found: {{}}. Looked for {discord_dm.HOME_LINK}",
              f["back"], no="The app would reload the page to leave a chat."),
        *_shared(f),
    ]


# ---- Instagram ----
def _look_instagram(ig: instagram.Instagram) -> dict[str, int]:
    seen = ig._look()
    if ig._in_chat(seen):
        raise Stop("chat")
    page, rows = ig._page, seen["chats"]
    try:
        listed = ig._chats(seen)
    except instagram.PageChanged:
        listed = []
    language = page.evaluate(LANGUAGE)
    return {
        "home": urlsplit(seen["url"]).path.rstrip("/") == "/direct/inbox", "boxes": bool(seen["dialog"]),
        "lists": seen["lists"], "any_lists": page.locator('[role="navigation"]').filter(visible=True).count(),
        "chats": len(rows), "anywhere": page.locator('a[href*="/direct/t/"]').count(),
        "named": sum(bool(r["lines"]) for r in rows),
        "linked": sum(bool(instagram.THREAD_PATH.search(r["href"])) for r in rows),
        "read": len(listed), "same": len(listed) - len({c.id for c in listed}),
        "unread": sum(c.unread for c in listed), "more": bool(seen["more"] or seen["list"]),
        "back": page.locator(instagram.INBOX_LINK).filter(visible=True).count(),
        "english": language.startswith("en") if language else -1,
    }


def _report_instagram(f: dict[str, int]) -> list[Line]:
    chats = f["chats"]
    return [
        _line("address", bool(f["home"]), "The page stayed at its usual address, /direct/inbox/."),
        _line("box", not f["boxes"], "The page can be seen without a box over it. Boxes found: {}.", f["boxes"],
              no="Run mt login instagram, answer the box there, then quit that window."),
        _line("list", f["lists"] == 1, "The chat list was found: {} (must be 1). Lists with any label: {}. "
              f"Looked for {instagram.CHAT_LIST}", f["lists"], f["any_lists"]),
        _line("chats", chats > 0 if f["lists"] else None,
              "Chats found in the list: {}. Links to chats anywhere on the page: {}.", chats, f["anywhere"],
              no="(An empty inbox looks the same.)"),
        _line("names", f["named"] == chats if chats else None,
              "Chats with one clear name: {} of {}.", f["named"], chats),
        _line("ids", True, "Chats with a link of their own: {} of {} (0 is normal). The app finds the others by name.",
              f["linked"], chats)._replace(mark=NOTE if chats else SKIP),
        _line("more", True, "The list has more chats than are drawn now: {} (1 means yes).", f["more"])._replace(mark=NOTE),
        _line("same", not f["same"] if f["read"] else None,
              "Every chat can be told apart. Chats that can't: {}.", f["same"]),
        _line("reader", f["read"] == chats if chats else None,
              "The app's own list reader worked. Chats it read: {} of {}.", f["read"], chats),
        _line("back link", f["back"] > 0, f"The inbox link was found: {{}}. Looked for {instagram.INBOX_LINK}",
              f["back"], no="The app would reload the page to leave a chat."),
        *_shared(f),
    ]


# ---- LinkedIn ----
# Its page is known only from descriptions. If a guess is wrong, these counts should be enough to mend it without looking again.
CLUES = {
    "links to chats": linkedin.CHAT_LINK, "msg-conversation": '[class*="msg-conversation"]', "msg-s-": '[class*="msg-s-"]',
    "msg-form": '[class*="msg-form"]', "msg-overlay": '[class*="msg-overlay"]', "lists": 'ul, [role="list"]',
    "list items": 'li, [role="listitem"]', "options": '[role="option"], [role="row"]', "headings 3 and 4": "h3, h4",
    "text boxes": '[role="textbox"]', "frames": "iframe"}


def _look_linkedin(li: linkedin.LinkedIn) -> dict[str, int]:
    seen = li._look()
    if li._in_chat(seen):
        raise Stop("chat")
    page, rows = li._page, seen["chats"]

    def count(selector: str) -> int:
        return page.locator(selector).filter(visible=True).count()
    language = page.evaluate(LANGUAGE)
    return {
        "home": urlsplit(seen["url"]).path.rstrip("/") == "/messaging/thread/new", "boxes": bool(seen["dialog"]),
        "lists": seen["lists"], "chats": len(rows), "named": sum(bool(r["lines"][0]) for r in rows),
        "previews": sum(bool(r["lines"][1]) for r in rows), "linked": sum(bool(r["href"]) for r in rows),
        "same": len(rows) - len({r["href"] or r["lines"][0] for r in rows}), "unread": sum(r["unread"] for r in rows),
        "read": len(rows), "back": count(linkedin.NEW_LINK), "sealed": page.locator(linkedin.OUTLET).evaluate_all("a => a.filter(e => e.shadowRoot).length"),
        "english": language.startswith("en") if language else -1,
        **{f"clue {name}": count(selector) for name, selector in CLUES.items()},
    }


def _report_linkedin(f: dict[str, int]) -> list[Line]:
    chats = f["chats"]
    return [
        _line("address", bool(f["home"]), "The page stayed at the address that shows no chat, /messaging/thread/new/."),
        _line("box", not f["boxes"], "The page can be seen without a box over it. Boxes found: {}.", f["boxes"],
              no="Run mt login linkedin, answer the box there, then quit that window."),
        _line("list", f["lists"] == 1, "The chat list was found: {} (must be 1).", f["lists"]),
        _line("chats", chats > 0 if f["lists"] else None, "Chats found in the list: {}.", chats, no="(No messages at all looks the same.)"),
        _line("names", f["named"] == chats if chats else None, "Chats with one clear name: {} of {}.", f["named"], chats),
        _line("previews", f["previews"] == chats if chats else None, "Chats with a line of their last message: {} of {}.", f["previews"], chats),
        _line("ids", True, "Chats with a link of their own: {} of {}. The app finds the others by name.",
              f["linked"], chats)._replace(mark=NOTE),
        _line("same", not f["same"] if chats else None, "Every chat can be told apart. Chats that can't: {}.", f["same"]),
        _line("back link", f["back"] > 0, "The link for a new message was found: {}.", f["back"],
              no="The app would reload the page to leave a chat."),
        _line("sealed", True, "Messages kept in a sealed part of the page: {}.", f["sealed"])._replace(mark=NOTE),
        *_shared(f),
        *(_line(f"clue {name}", True, f"Seen on the page, {name}: {{}}.", f[f"clue {name}"])._replace(mark=NOTE) for name in CLUES),
    ]


# ---- the look itself ----
def _watch(backend: browser.Site, look, report) -> list[Line]:
    """Look until everything is as expected twice in a row, or the time is up."""
    from playwright.sync_api import Error
    end, last = time.monotonic() + backend.timeout, None
    while True:
        late = time.monotonic() > end
        try:
            facts = look(backend)
        except Error:  # the page was replaced while being read
            if backend._page.is_closed() or late:
                raise
            facts = None
        if facts:
            lines = report(facts)
            if late or facts == last and all(line.mark != NO for line in lines):
                return lines
        last = facts
        backend._page.wait_for_timeout(POLL)


def _by_address(backend: browser.Site) -> bool:
    """Whether the address gave the sign-in page away. Asks nothing more of the page."""
    if isinstance(backend, discord_dm.Discord):
        return bool(discord_dm.SIGN_IN_PATH.match(backend._address()))
    here, home = urlsplit(backend._page.url), urlsplit(backend.url)
    return here[:2] != home[:2] or not here.path.startswith(backend.DM_PATH)


def _problem(backend: browser.Site, e: Exception) -> Line:
    """What stopped the look, in fixed words: an error's own text can quote the page or a folder's name."""
    if refused := backend._refused:
        if not refused.status:
            return Line("opened", NO, "The site refused to show its page. Don't try again soon.")
        return _line("opened", False, "The site answered with error {}. Don't try again soon.", refused.status)
    said = str(e)
    ours = (backend.NO_CHROME, backend.NO_PLAYWRIGHT, backend.STILL_OPEN)
    return Line("opened", NO, next((words for words in ours if words == said), FAILED))


def look(backend: browser.Site) -> list[Line]:
    """Load the page once, read it, and always close the window."""
    name, by_address = backend.NAME, False
    no_check = _line("sign-in", True, "No sign-in page or security check showed.")
    try:
        with backend._site(start=True):  # the others load their page by starting
            try:
                if isinstance(backend, discord_dm.Discord):
                    backend._goto(discord_dm.HOME)
                    lines = _watch(backend, _look_discord, _report_discord)
                else:
                    lines = _watch(backend, *(_look_linkedin, _report_linkedin) if isinstance(backend, linkedin.LinkedIn) else (
                        _look_instagram, _report_instagram))
            except NotSignedIn:
                by_address = _by_address(backend)
                raise
        return [_line("opened", True, "The page opened."), no_check,
                _line("chat", True, "The site showed no chat by itself."), *lines]
    except NotSignedIn:
        return [Line("sign-in", NO, "A sign-in page or security check showed, so I closed the window at once. "
                     f"I noticed it from {'the address' if by_address else 'something drawn on the page'}. "
                     f"Don't run this again until you have dealt with it: mt login {name.lower()}")]
    except Stop as e:
        if str(e) == "chat":
            return [no_check, Line("chat", NO, "The site opened a chat by itself, so I closed the window at once. "
                                   "New messages in that chat may now be marked as seen.")]
        return [Line("address", NO, "The page went to another site, so I closed the window at once.")]
    except Exception as e:
        return [_problem(backend, e)]
    finally:
        backend.close()


def text(name: str, lines: list[Line]) -> str:
    bad = sum(line.mark == NO for line in lines)
    finished = len(lines) > 2
    result = (f"{bad} of the app's guesses don't hold" if bad else "every guess I could check holds")
    return "\n".join([
        f"{name} check: {result if finished else 'stopped early'}",
        "yes = as expected, NO = not as expected, note = for you to compare, -- = not checked", "",
        *(f"{line.mark:<5}{line.text}" for line in lines),
        *([] if finished else [f"{SKIP:<5}Nothing else was checked."]), "",
        CANT_CHECK + (OWN_NAME if name == discord_dm.Discord.NAME else ""), "",
        "This report holds only counts and fixed words: no names, messages, links or addresses of yours.",
        "You can paste it to whoever is helping you."])


def _backend(site: str) -> browser.Site:
    return {"discord": discord_dm.Discord, "instagram": instagram.Instagram, "linkedin": linkedin.LinkedIn}[site]()


def run(site: str) -> None:
    if site not in browser.SITES:
        sys.exit("Say what to check: mt check discord, mt check instagram or mt check linkedin")
    backend = _backend(site)
    name = backend.NAME
    if not backend.folder.is_dir():
        sys.exit(f"You haven't signed in to {name}. Run: {config.command(f'login {site}')}")
    if browser.in_use(backend.folder):
        sys.exit(f"mini terminal's {name} window is open. Quit mini terminal, or click that window and "
                 "press Cmd+Q, then try again.")
    print(f"This opens {name} once, in mini terminal's own Chrome window, using your sign-in there.\n"
          "It looks at the page that lists your chats, for up to half a minute, then closes the window.\n"
          "It won't open a chat, click, type or send anything. If a sign-in page, a security check or\n"
          "a chat shows by itself, it closes the window at once.")
    if input(f"Look at {name} now? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing was opened.")
        return
    print("Looking. Please don't click in that window.\n", flush=True)
    print(text(name, look(backend)))
