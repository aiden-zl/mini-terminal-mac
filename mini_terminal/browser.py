"""A separate Chrome profile, used only by this app, for sites with no personal DM API.

Signing in happens in ordinary Chrome with no automation attached. The app never sees
or stores the password; Chrome keeps the session in this profile.
"""
import os
import re
import subprocess
import time
from contextlib import contextmanager, suppress
from pathlib import Path

from . import config, front
from .dm import NotSent, NotSignedIn, StoppedBeforeSend, Unconfirmed
from .text import one_line

CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
SITES = {
    "instagram": "https://www.instagram.com/direct/inbox/",
    "discord": "https://discord.com/channels/@me",
    # The page for writing to someone new: it shows the list. /messaging/ alone opens the newest chat, and marks it seen.
    "linkedin": "https://www.linkedin.com/messaging/thread/new/",
}


LISTED = "discord", "instagram", "linkedin"  # the order they are shown in


def name(site: str) -> str:
    return "LinkedIn" if site == "linkedin" else site.capitalize()


# The answer to the page's own load, as the page knows it.
STATUS = "(performance.getEntriesByType('navigation')[0] || {}).responseStatus || 0"
# Said when the app couldn't make sure of that itself. Another chat's box is never cleared: a draft may be in it.
LEFT = "If your text is still in the message box in Chrome, type /show and clear it there."
LEAVE_WAIT = 2.0  # seconds for a chat to go away

# Watches for the Enter that sends a message. Pressing a key takes a moment, in which the user may click another
# chat, so the page itself checks once more, at the instant the key arrives and before the site hears of it.
# RIGHT is each site's own check. It only ever stops a key; it never presses one. KEY may also be the one that empties the box.
GUARD = """(box, wanted) => {
  const right = RIGHT;
  const good = target => box.isConnected && box.contains(target) && right(box, wanted);
  const kinds = ['keydown', 'keypress', 'keyup'], guard = {state: good(box) ? 'waiting' : 'wrong'};
  const heard = e => {
    if (e.key !== 'KEY') return;
    if (guard.state === 'waiting') guard.state = good(e.composedPath()[0]) ? 'passed' : 'stopped';
    if (guard.state === 'stopped') { e.preventDefault(); e.stopImmediatePropagation(); }
  };
  kinds.forEach(k => window.addEventListener(k, heard, true));
  guard.end = () => { kinds.forEach(k => window.removeEventListener(k, heard, true)); return guard.state; };
  return guard;
}"""


class LoginProblem(RuntimeError):
    """The sign-in window couldn't be opened. The text is written for the user."""


def profile(site: str) -> Path:
    return config.path().parent / "chrome" / site


def _holder(folder: Path) -> str:
    """The process using a profile. Chrome marks an open one with a link named SingletonLock to '<host>-<pid>'."""
    try:
        return os.readlink(folder / "SingletonLock").rpartition("-")[2] or "?"
    except OSError:
        return ""


def in_use(folder: Path) -> bool:
    pid = _holder(folder)
    if not pid.isdigit():
        return bool(pid)
    found = subprocess.run(["ps", "-p", pid, "-o", "comm="], capture_output=True, text=True)
    # Otherwise a crash left it behind, and the number may now be one of the user's own Chrome's many helpers.
    return "Chrome" in found.stdout and "Chrome Helper" not in found.stdout


def login(site: str) -> None:
    """Open a plain Chrome window and wait until the user quits it.

    Returning means only that Chrome closed, not that the user signed in.
    """
    if not CHROME.exists():
        raise LoginProblem("Google Chrome isn't installed in Applications. Install it, then try again.")
    folder = profile(site)
    if in_use(folder):  # a second Chrome would add a tab to the first one and exit at once
        raise LoginProblem(f"mini terminal's {name(site)} window is already open. Finish there, or "
                           "click that window and press Cmd+Q, then try again.")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    subprocess.run([str(CHROME), f"--user-data-dir={folder}", "--no-first-run",
                    "--no-default-browser-check", SITES[site]],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


class Refused(RuntimeError):
    """The site answered a page load with an error, such as "too many requests". Nothing may be loaded after that."""

    def __init__(self, name: str, status: int = 0):
        super().__init__(f"{name} answered with error {status}." if status else f"{name} refused to show its page.")
        self.status = status


class Site:
    """What both DM sites need from Chrome: one window, opened only when asked and never used again
    after a sign-in page or security check, and a way to leave a chat. How a page is read, and what
    counts as a chat or a sign-in page, is up to each site.
    """
    NAME = HOME_LINK = NOT_SIGNED_IN = STILL_OPEN = ""
    NO_CHROME = NO_PLAYWRIGHT = "Couldn't start Google Chrome. Is it installed?"

    def __init__(self, folder: Path, headless: bool, timeout: float):
        self.folder, self.headless, self.timeout = folder, headless, timeout
        self._playwright = self._context = self._page = self._open = None
        self._stopped = ""  # why the site must not be touched again
        self._refused: Refused | None = None  # it answered with an error, so load nothing more
        self._loaded = False  # whether this call has loaded a page
        self._kept = None  # what keeps the window hidden while Chrome starts and the first page loads

    # ---- each site's own part ----
    def _start(self) -> None:
        """Call _launch and prepare the page, unless the window is already open."""
        raise NotImplementedError

    def _check(self) -> None:
        """Stop at a sign-in page or security check."""
        raise NotImplementedError

    def _in_chat(self) -> bool:
        raise NotImplementedError

    def _load_home(self) -> bool:
        """Load the page that shows no chat. Says whether the site shows one anyway."""
        raise NotImplementedError

    # ---- shared ----
    def _guard(self, box, right: str, wanted, key: str = "Enter"):
        """Check the box once more and start watching for the key. Fails while nothing has been sent."""
        guard = box.evaluate_handle(GUARD.replace("RIGHT", right).replace("KEY", key), wanted)
        if guard.evaluate("g => g.state") == "wrong":
            guard.evaluate("g => g.end()")
            raise NotSent("The chat or message box changed just before sending.")
        return guard

    @contextmanager
    def _typing(self, clear, failure: type[RuntimeError] = NotSent):
        """After a failure in here the text may still be in the message box. clear() empties it. If it gives False or
        fails, as on a page that stopped answering, the user is told."""
        try:
            yield
        except NotSignedIn:
            raise
        except Exception as e:
            cleared = False
            try:
                cleared = clear()
            except NotSignedIn:
                raise
            except Exception:
                pass  # only tidying up; the real error is the first one
            if cleared or self._window_closed(e):
                raise
            raise failure(self._left(e)) from None

    def _left(self, e: Exception) -> str:
        said = f"{self._explain(e)} {LEFT}"
        return said if len(said) <= 200 else f"{LEFT} {self._explain(e)}"  # the screen cuts the end of a longer one

    def _enter(self, box, guard) -> None:
        """Press Enter once, on this very box. If the site has replaced it, this fails without pressing."""
        state, problem = "", None
        try:
            box.press("Enter", timeout=self.timeout * 1000)
        except Exception as e:
            problem = e
        with suppress(Exception):  # the page may be gone
            state = guard.evaluate("g => g.end()")
        if state == "stopped":
            raise Unconfirmed(f"The chat or message box changed at that moment, so I stopped the Enter key. {LEFT}")
        if problem and state == "waiting":
            raise Unconfirmed(f"The Enter key didn't reach the message box. {LEFT}")
        if problem and self._window_closed(problem):
            raise problem
        if problem:
            raise Unconfirmed(self._left(problem))

    @contextmanager
    def _site(self, failure: type[RuntimeError] = RuntimeError, start: bool = False, no_chat: bool = False):
        """Turn every problem into a failure the user can act on. Only start=True may start Chrome.
        With no_chat=True, a failure never leaves a chat showing, where new messages would be marked as seen.
        """
        try:
            if self._stopped:
                raise NotSignedIn(self._stopped)
            if self._refused:
                raise Refused(self.NAME, self._refused.status)
            self._loaded = False
            try:
                if start:
                    self._start()
                elif not self._page:
                    raise RuntimeError(f"{self.NAME}'s Chrome window is closed.")
                yield
            except (NotSignedIn, Refused):  # these close Chrome anyway
                raise
            except Exception as e:
                if no_chat and self._page and not self._window_closed(e) and self._may_show_chat():
                    why = self._explain(e)
                    self.close()
                    raise failure(f"{why} A chat may have been showing, so I closed {self.NAME}'s window.") from None
                raise
        except NotSignedIn as e:
            self._stopped = str(e)
            self.close()
            raise (StoppedBeforeSend if failure is NotSent else NotSignedIn)(str(e)) from None
        except Exception as e:
            why = self._explain(e)
            if isinstance(e, Refused):
                why += f" I won't load it again. Wait a while, then type close and open {self.NAME.lower()}."
                self._refused = e
                self.close()
                raise (RuntimeError if isinstance(e, failure) else failure)(why) from None
            if self._window_closed(e):
                self.close()
            elif isinstance(e, failure):
                raise
            raise failure(why) from None
        finally:
            if self._kept:
                self._kept.over()

    def _may_show_chat(self) -> bool:
        try:
            return self._in_chat()
        except NotSignedIn:
            raise
        except Exception:
            return True

    def _window_closed(self, e: Exception) -> bool:
        return bool(self._page and self._page.is_closed())

    def _explain(self, e: Exception) -> str:
        if self._window_closed(e):
            return f"{self.NAME}'s Chrome window was closed."
        # Playwright's own text can quote the page, which holds private messages.
        return self._page_problem(e) if type(e).__module__.startswith("playwright") else one_line(e)

    def _page_problem(self, e: Exception) -> str:
        return f"{self.NAME}'s page didn't respond as expected."

    def _launch(self, **options) -> None:
        if not self.folder.is_dir():
            raise NotSignedIn(self.NOT_SIGNED_IN)
        if in_use(self.folder):
            raise RuntimeError(self.STILL_OPEN)
        from playwright.sync_api import sync_playwright  # slow to import, so only when needed
        try:
            self._playwright = sync_playwright().start()
            if not self.headless:
                old = _holder(self.folder)  # left by a crash, so by now it may be another app's number
                self._kept = front.kept(lambda: self._process(old))
            self._context = self._playwright.chromium.launch_persistent_context(
                str(self.folder), channel="chrome", headless=self.headless,
                chromium_sandbox=True,  # Playwright turns Chrome's sandbox off unless told otherwise
                no_viewport=True,  # use the window's real size
                **options)
        except Exception as e:
            problem = self.NO_CHROME if self._playwright else self.NO_PLAYWRIGHT
            self.close()
            if re.search("ProcessSingleton|existing browser session|already in use", str(e)):
                problem = self.STILL_OPEN
            raise RuntimeError(problem) from None
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()

    def _process(self, old: str = "") -> int:
        pid = _holder(self.folder)
        return int(pid) if pid.isdigit() and pid != old else 0

    def show(self) -> None:
        """Bring the hidden window up, for what only the user can do there."""
        with self._site():
            if self._kept:
                self._kept.stop()
            pid = self._process()
            if not pid or not front.show(pid):
                raise RuntimeError(f"{self.NAME}'s window didn't come up. Click the other Chrome in the Dock instead.")

    def _load(self, url: str, until: str) -> None:
        """Load a page. An error answer is final: loading it again is what the site just asked us not to do."""
        from playwright.sync_api import Error
        with suppress(Error):
            self._look_refused()
        self._loaded = True
        try:
            reply = self._page.goto(url, wait_until=until, timeout=self.timeout * 1000)
        except Error as e:
            if "ERR_HTTP_RESPONSE_CODE_FAILURE" in str(e):  # an error without a page of its own
                raise Refused(self.NAME) from None
            raise
        if reply and reply.status >= 400:
            with suppress(Error):
                self._check()  # a sign-in page or security check matters more, and can come with an error
            raise Refused(self.NAME, reply.status)

    def _look_refused(self) -> None:
        """Notice an error page that the site, or a click on one of its links, loaded without _load."""
        status = self._page.evaluate(STATUS)
        if isinstance(status, int) and status >= 400:
            raise Refused(self.NAME, status)

    def leave(self) -> None:
        self._open = None
        if not self._page:
            return
        with self._site(no_chat=True):
            if self._in_chat():
                self._leave()

    def _leave(self) -> None:
        """Show no chat, by the site's own link if possible. Close Chrome if a chat still shows."""
        from playwright.sync_api import TimeoutError
        link = self._page.locator(self.HOME_LINK).filter(visible=True)
        if link.count():
            with suppress(TimeoutError):  # something covers the link
                link.first.click(timeout=LEAVE_WAIT * 1000)
            end = time.monotonic() + LEAVE_WAIT
            while time.monotonic() < end:
                if not self._in_chat():
                    return
                self._page.wait_for_timeout(50)
        # One page load for each thing the user asks is enough. If the site showed a chat then, it will again.
        self._check_left(self._loaded or self._load_home())

    def _check_left(self, in_chat: bool) -> None:
        if in_chat:
            self.close()
            raise RuntimeError(f"I couldn't leave the chat {self.NAME} was showing, so I closed its window.")

    def close(self) -> None:
        context, playwright = self._context, self._playwright
        if self._kept:
            self._kept.over()
        self._context = self._playwright = self._page = self._open = None
        for stop in (context and context.close, playwright and playwright.stop):
            with suppress(Exception):  # Chrome is already gone
                if stop:
                    stop()
