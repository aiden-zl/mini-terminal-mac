"""Keeps a site's Chrome window hidden, as Cmd+H does, and the user in the app they are in.

A new Chrome takes the front twice while it starts, and a page can make it do so later. It can only be hidden once it
has started; that is done at once, before its window shows. macOS then picks an app for the front, not always the one
the user was in, so that one is opened, as a click in the Dock would. None of this needs a permission, unlike telling
an app what to do. Asking for an app by process number to take the front can take a second, so that is only done
where its name isn't enough.

iTerm can show a terminal in a popup over other apps. macOS then calls the app behind it the front one, though the user
types in the popup, and going back to that app would leave the popup without the keyboard. So iTerm itself is brought to
the front while the popup still has the keyboard. Opening iTerm, as with the Dock, would close the popup instead.
"""
import ctypes
import os
import re
import subprocess
import threading
import time
from contextlib import suppress
from functools import lru_cache

LOOK = .005  # seconds between looks
SLOW = .05  # the same, once Chrome has settled
LATE = 1.0  # how long after the start, and after the work is done, Chrome may still take the front
STILL = .15  # how long the user must have been typing in a popup over an app they didn't just move to
SOON = .5  # how long after Chrome was in front another app there may be macOS's choice, not the user's
ITERM = "com.googlecode.iterm2"


def typing() -> bool:
    """Whether this terminal has the keyboard. Only the app knows, so it puts its own answer here."""
    return False


def _run(*words: str) -> str:
    return subprocess.run(words, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=5).stdout


def _front() -> tuple[int, str]:
    """The process whose windows are in front, and where its app is. 0 if macOS doesn't say."""
    said = _run("/usr/bin/lsappinfo", "info", _run("/usr/bin/lsappinfo", "front").strip())
    pid, app = re.search(r"\bpid = (\d+)", said), re.search(r'bundle path="(/.+\.app)"', said)
    return int(pid[1]) if pid else 0, app[1] if app else ""


@lru_cache
def _macos():
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
    for name, takes, gives in (("objc_getClass", [ctypes.c_char_p], ctypes.c_void_p),
                               ("sel_registerName", [ctypes.c_char_p], ctypes.c_void_p),
                               ("objc_autoreleasePoolPush", [], ctypes.c_void_p),
                               ("objc_autoreleasePoolPop", [ctypes.c_void_p], None)):
        getattr(objc, name).argtypes, getattr(objc, name).restype = takes, gives
    return objc


def _ask(pid: int, what: str, *number: int) -> bool:
    """Ask macOS about one process, or to do something with it: a method of NSRunningApplication that answers yes or no."""
    objc = _macos()

    def call(gives, takes, thing, name: str, *args):
        return ctypes.CFUNCTYPE(gives, ctypes.c_void_p, ctypes.c_void_p, *takes)(("objc_msgSend", objc))(
            thing, objc.sel_registerName(name.encode()), *args)
    pool = objc.objc_autoreleasePoolPush()
    try:
        app = call(ctypes.c_void_p, [ctypes.c_int], objc.objc_getClass(b"NSRunningApplication"),
                   "runningApplicationWithProcessIdentifier:", pid)
        return bool(app and call(ctypes.c_bool, [ctypes.c_ulong] * len(number), app, what, *number))
    finally:
        objc.objc_autoreleasePoolPop(pool)


def show(pid: int) -> bool:
    """Bring a process's windows up, in front."""
    _ask(pid, "unhide")
    return _ask(pid, "activateWithOptions:", 3)  # all its windows, over other apps


def _hide(pid: int) -> bool:
    """Whether it was showing, so that it is being hidden now. macOS can't while the process is still starting, and its
    own answer means nothing: macOS 27 says no and hides it a moment later."""
    if _ask(pid, "isHidden") or not _ask(pid, "isFinishedLaunching"):
        return False
    _ask(pid, "hide")
    return True


def _iterm() -> bool:
    """Bring iTerm to the front. Its popup keeps or gets back the keyboard."""
    return "done" in _run("/usr/bin/osascript", "-e", "with timeout of 2 seconds", "-e",
                          f'tell application id "{ITERM}" to activate', "-e", "end timeout", "-e", 'return "done"')


def _behind_popup(app: str) -> bool:
    """Whether this app is only behind an iTerm popup in which the user types."""
    return os.environ.get("__CFBundleIdentifier") == ITERM and not app.endswith("/iTerm.app") and typing()


def _give(pid: int, app: str) -> None:
    if app.endswith("/iTerm.app") and _iterm():
        return
    if app.endswith("/Google Chrome.app"):  # the user's own: by name, macOS could pick either one
        show(pid)
    else:
        _run("/usr/bin/open", "-a", app)


class kept:  # noqa: N801  (used like a function)
    """From now until shortly after over(), hide the app whose process newcomer() names whenever it shows, and give
    the front back to the app that was there before it, also if the user changed to another one meanwhile. No other
    process is ever hidden. If macOS can't be asked, nothing happens.
    """

    def __init__(self, newcomer):
        self.newcomer, self.ready, self.ends = newcomer, threading.Event(), None
        self.hidden = 0.0  # when it was last hidden
        for work in (self.watch, self.hide):  # apart, as asking what is in front is slow enough for a window to show
            threading.Thread(target=work, name="front", daemon=True).start()
        self.ready.wait(3)

    def over(self) -> None:
        """The work is done. Chrome may still take the front for a moment."""
        self.ends = min(float("inf") if self.ends is None else self.ends, time.monotonic() + LATE)

    def stop(self) -> None:
        """At once, because the user wants to see the window."""
        self.ends = 0

    def going(self) -> bool:
        return self.ends is None or time.monotonic() < self.ends

    def rest(self) -> None:
        time.sleep(SLOW if self.hidden and time.monotonic() > self.hidden + LATE else LOOK)

    def hide(self) -> None:
        with suppress(Exception):
            hiding = False
            while self.going():
                pid = self.newcomer()
                was, hiding = hiding, bool(pid and self.going() and _hide(pid))
                if was != hiding:  # asked for, or done. Not while it goes on: it may never work
                    self.hidden = time.monotonic()
                self.rest()

    def watch(self) -> None:
        with suppress(Exception):
            before, seen, popup = (0, ""), 0.0, None  # popup: since when the front app is only behind one
            if _behind_popup(_front()[1]) and _iterm():
                end = time.monotonic() + SOON
                while _behind_popup(_front()[1]) and time.monotonic() < end:
                    time.sleep(LOOK)
            while self.going():
                now, pid = _front(), self.newcomer()
                if now != before:
                    time.sleep(LOOK)  # if macOS chose this one, hide() has noted it by now
                taken = max(seen, self.hidden)
                if pid and now[0] == pid:
                    seen = time.monotonic()
                    if before[0] and self.ends != 0:
                        _give(*before)
                elif taken and before[0] and now[0] != before[0] and time.monotonic() < taken + SOON:
                    _give(*before)  # macOS chose another
                elif now[0]:
                    since = popup if now == before else None
                    before = now
                    popup = (since or time.monotonic()) if _behind_popup(now[1]) else None
                    if popup and time.monotonic() > popup + STILL:  # it was opened, or clicked, meanwhile
                        popup = None
                        _iterm()
                self.ready.set()
                self.rest()
        self.ready.set()
