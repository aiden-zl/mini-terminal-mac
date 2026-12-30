"""The user stays in their app while a site's Chrome starts hidden. macOS is a stand-in here, and no window opens."""
import itertools
import threading
import time
from unittest.mock import MagicMock

import pytest
from conftest import KEPT, SHOW

from mini_terminal import browser, front
from mini_terminal.dm import NotSignedIn

TERMINAL, SAFARI, FINDER = (10, "/Terminal.app"), (20, "/Safari.app"), (50, "/Finder.app")
CHROME, OWN_CHROME = (30, "/Google Chrome.app"), (40, "/Google Chrome.app")
PID = CHROME[0]


@pytest.fixture
def mac(monkeypatch):
    class Mac:
        """Hiding the app in front makes macOS pick another, here always the wrong one."""
        front, shown, hidden, obeys, hides, picks = TERMINAL, [], [], True, True, FINDER
        up = False  # whether Chrome's window shows

        def take(self):
            self.front, self.up = CHROME, True

        def hide(self, pid):
            if not self.hides or not self.up:
                return False
            self.hidden, self.up = [*self.hidden, pid], False
            if self.front[0] == pid:
                self.front = self.picks
            return True

        def give(self, pid, path):
            app = next(a for a in (TERMINAL, SAFARI, OWN_CHROME, FINDER) if a == (pid, path))
            self.shown = [*self.shown, app]
            if self.obeys:
                self.front = app
    mac = Mac()
    for name, stand_in in (("kept", KEPT), ("_front", lambda: mac.front), ("_give", mac.give), ("_hide", mac.hide),
                           ("LATE", .15), ("LOOK", .001), ("SLOW", .001)):
        monkeypatch.setattr(front, name, stand_in)
    return mac


def until(condition):
    end = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < end, "took too long"
        time.sleep(.001)


def finished():
    until(lambda: not any(t.name == "front" for t in threading.enumerate()))


@pytest.mark.parametrize("before", [TERMINAL, OWN_CHROME])
@pytest.mark.parametrize("hides", [True, False])
def test_chrome_is_hidden_each_time_it_shows_and_the_front_goes_back(mac, before, hides):
    """It takes the front twice as it starts, which left LinkedIn's window there, and once more just after the page came."""
    mac.front, mac.hides = before, hides
    kept = front.kept(lambda: PID)
    for turn in range(3):
        if turn == 2:
            kept.over()
        given = len(mac.shown)
        mac.take()
        until(lambda: len(mac.shown) > given and mac.front == before and mac.up != hides)
    finished()
    assert mac.front == before and set(mac.shown) == {before} and mac.hidden == [PID] * 3 * hides


def test_a_hidden_chrome_whose_turn_in_front_was_too_short_to_see(mac):
    """macOS already shows its own choice when it is next asked."""
    kept = front.kept(lambda: PID)
    mac.up, mac.front = True, FINDER
    until(lambda: mac.shown)
    kept.over()
    finished()
    assert mac.front == TERMINAL


def test_it_goes_to_the_app_the_user_moved_to_meanwhile(mac, monkeypatch):
    seen = []
    monkeypatch.setattr(front, "_front", lambda: seen.append(mac.front) or mac.front)
    monkeypatch.setattr(front, "SOON", .02)
    kept = front.kept(lambda: PID)
    for app in (SAFARI, TERMINAL, SAFARI):  # also after Chrome was hidden once
        mac.front = app
        until(lambda: seen[-3:] == [app] * 3)
        mac.take()
        until(lambda: not mac.up and mac.front == app)
        time.sleep(.03)
    kept.over()
    finished()
    assert mac.front == SAFARI


def test_hiding_counts_whatever_macos_answers(monkeypatch):
    """macOS 27 says no to "hide" and hides the app a moment later. The app then took macOS's next choice for the user's."""
    state = {"isHidden": False, "isFinishedLaunching": False, "hide": False}
    asked = []
    monkeypatch.setattr(front, "_ask", lambda pid, what: asked.append(what) or state[what])
    assert not front._hide(PID) and "hide" not in asked
    state["isFinishedLaunching"] = True
    assert front._hide(PID) and asked[-1] == "hide"
    state["isHidden"] = True
    assert not front._hide(PID)


def test_a_chrome_that_cannot_be_hidden_does_not_hold_the_user(mac, monkeypatch):
    monkeypatch.setattr(front, "_hide", lambda pid: True)  # still showing, each time it is asked
    monkeypatch.setattr(front, "SOON", .02)
    kept = front.kept(lambda: PID)
    time.sleep(.05)
    mac.front = SAFARI
    time.sleep(.05)
    kept.over()
    finished()
    assert mac.front == SAFARI and not mac.shown


def test_a_window_the_user_asked_for_stays(mac):
    kept = front.kept(lambda: PID)
    kept.stop()
    kept.over()  # the call that shows it ends at once
    time.sleep(.02)
    mac.take()
    finished()
    assert mac.up and mac.front == CHROME and mac.shown == []


def test_other_apps_are_never_hidden_or_moved(mac, monkeypatch):
    """Also the user's own Chrome, which has another process number."""
    asked = []
    monkeypatch.setattr(front, "_hide", lambda pid: asked.append(pid))
    kept = front.kept(lambda: PID)
    for app in itertools.islice(itertools.cycle([SAFARI, OWN_CHROME, TERMINAL, (0, "")]), 40):
        mac.front = app
        time.sleep(.002)
    kept.over()
    finished()
    assert mac.shown == [] and set(asked) == {PID}


@pytest.fixture
def popup(mac, monkeypatch):
    """The user types in iTerm's popup, over Safari. Its keyboard goes to whichever app is brought up, Chrome included."""
    iterm = (60, "/Applications/iTerm.app")
    monkeypatch.setenv("__CFBundleIdentifier", front.ITERM)
    monkeypatch.setattr(front, "typing", lambda: mac.keyboard)
    monkeypatch.setattr(front, "STILL", .02)
    mac.front, mac.keyboard, mac.asked, mac.iterm, take = SAFARI, True, 0, iterm, mac.take

    def activate():
        mac.asked += 1
        mac.front, mac.keyboard = iterm, mac.keyboard or mac.was
        return True

    def grab():
        mac.was, mac.keyboard = mac.keyboard and mac.front == iterm, False  # only an active iTerm gives it back
        take()
    mac.was, mac.take = False, grab
    monkeypatch.setattr(front, "_iterm", activate)
    monkeypatch.setattr(front, "_give", lambda pid, app: activate() if app == iterm[1] else setattr(mac, "front", (pid, app)))
    return mac


def test_a_popup_gets_the_keyboard_back_each_time(popup):
    """Seen on a real Mac: the app behind it got the front, and typing went there."""
    kept = front.kept(lambda: PID)
    assert popup.front == popup.iterm  # before Chrome starts
    for _ in range(3):
        popup.take()
        until(lambda: popup.keyboard and popup.front == popup.iterm)
    kept.over()
    finished()
    assert popup.keyboard and popup.front == popup.iterm


def test_a_popup_opened_again_meanwhile_keeps_the_keyboard(popup):
    popup.keyboard = False  # the user went to Safari at once
    kept = front.kept(lambda: PID)
    time.sleep(.05)
    assert popup.front == SAFARI and not popup.asked
    popup.take()
    until(lambda: popup.front == SAFARI)
    assert not popup.asked
    time.sleep(.05)
    popup.keyboard = True  # the popup is over Safari again
    until(lambda: popup.front == popup.iterm)
    kept.over()
    finished()


def test_a_user_who_leaves_the_popup_is_not_pulled_back(popup):
    kept = front.kept(lambda: PID)
    asked = popup.asked
    popup.front = SAFARI  # macOS says so a moment before the terminal hears that it lost the keyboard
    time.sleep(.005)
    popup.keyboard = False
    time.sleep(.05)
    kept.over()
    finished()
    assert popup.front == SAFARI and popup.asked == asked


@pytest.mark.parametrize("terminal", ["com.apple.Terminal", None])
def test_other_terminals_are_left_alone(popup, monkeypatch, terminal):
    monkeypatch.setenv("__CFBundleIdentifier", terminal) if terminal else monkeypatch.delenv("__CFBundleIdentifier")
    kept = front.kept(lambda: PID)
    time.sleep(.05)
    kept.over()
    finished()
    assert not popup.asked


def test_iterm_is_opened_only_if_it_does_not_answer(monkeypatch):
    ran = []
    monkeypatch.setattr(front, "_run", lambda *words: ran.append(words[0]) or answer)
    for answer, opens in (("done\n", []), ("", ["/usr/bin/open"])):  # noqa: B007
        ran.clear()
        front._give(60, "/Applications/iTerm.app")
        assert ran == ["/usr/bin/osascript", *opens]


def test_a_mac_that_does_not_give_it_back_is_not_asked_forever(mac):
    mac.obeys = mac.hides = False
    kept = front.kept(lambda: PID)
    mac.take()
    until(lambda: mac.shown)
    kept.over()
    finished()


@pytest.mark.parametrize("part", ["_front", "_give", "_hide"])
def test_chrome_still_opens_if_macos_cannot_be_asked(mac, monkeypatch, part):
    def fail(*args):
        raise OSError
    monkeypatch.setattr(front, part, fail)
    kept = front.kept(lambda: PID)
    mac.take()
    kept.over()
    finished()


def test_the_users_own_chrome_is_asked_for_by_number_and_others_by_name(monkeypatch):
    ran, shown = [], []
    monkeypatch.setattr(front, "_run", lambda *words: ran.append(words))
    monkeypatch.setattr(front, "show", shown.append)
    front._give(*OWN_CHROME)
    front._give(*TERMINAL)
    assert shown == [40] and ran == [("/usr/bin/open", "-a", "/Terminal.app")]


def test_macos_answers_about_a_process_without_windows():
    """The real macOS, asked about this test's own process and one that doesn't exist. Neither has a window to hide."""
    import os
    assert not any(front._hide(pid) or SHOW(pid) for pid in (os.getpid(), 2 ** 30))


def test_what_macos_says_is_read_and_only_that_app_is_opened(monkeypatch):
    ran = []
    info = """"Some App (Beta)" ASN:0x0-0x77077: (in front)
    bundle path="/Applications/Some App (Beta).app"
    pid = 1435 token=[sess=1 pid=9 uid:501] type="Foreground" """

    def run(words, **options):
        ran.append(words)
        return MagicMock(stdout="ASN:0x0-0x77077:\n" if words[1] == "front" else info)
    monkeypatch.setattr(front.subprocess, "run", run)
    assert front._front() == (1435, "/Applications/Some App (Beta).app")
    front._give(1, "/A b.app")
    assert ran[1][1:] == ("info", "ASN:0x0-0x77077:") and ran[2] == ("/usr/bin/open", "-a", "/A b.app")
    info = ""
    assert front._front() == (0, "")


@pytest.fixture
def site(monkeypatch, tmp_path):
    """A site whose Chrome is a stand-in: starting it marks the profile as open, by process 4321."""
    from playwright import sync_api
    fake = MagicMock()
    lock = tmp_path / "SingletonLock"

    def launch(*args, **options):
        lock.unlink(missing_ok=True)
        lock.symlink_to("a-mac.local-4321")
        return MagicMock()
    fake().start().chromium.launch_persistent_context.side_effect = launch
    monkeypatch.setattr(sync_api, "sync_playwright", fake)

    def make(headless=False):
        site = browser.Site(tmp_path, headless, 1)
        site._start = lambda: site._page or site._launch()
        site._window_closed = lambda e: False
        return site
    make.lock = lock
    return make


@pytest.mark.parametrize("headless", [False, True])
def test_chrome_starts_inside_the_watch_which_lasts_until_the_page_is_read(site, headless):
    s = site(headless)
    with s._site(start=True):
        assert front.kept.called != headless
        assert headless or front.kept.call_args[0][0]() == 4321 and not s._kept.over.called
    assert headless or s._kept.over.called


def test_a_number_left_by_a_crash_is_never_taken_for_chrome(site, monkeypatch):
    """Another app may have that number by now, and must not be hidden."""
    monkeypatch.setattr(browser, "in_use", lambda folder: False)
    site.lock.symlink_to("a-mac.local-77")
    seen = []
    front.kept.side_effect = lambda newcomer: seen.append(newcomer()) or MagicMock(newcomer=newcomer)
    s = site()
    with s._site(start=True):
        assert seen == [0] and s._kept.newcomer() == 4321


def test_show_brings_up_that_chrome_and_ends_the_watch(site):
    s = site()
    with s._site(start=True):
        pass
    s.show()
    assert s._kept.stop.called and front.show.call_args[0] == (4321,)
    front.show.return_value = False
    with pytest.raises(RuntimeError, match="Click the other Chrome in the Dock"):
        s.show()


def test_show_never_starts_chrome_or_reopens_a_site_that_wants_a_sign_in(site):
    s = site()
    with pytest.raises(RuntimeError, match="window is closed"):
        s.show()
    s._stopped = "Sign in first"
    with pytest.raises(NotSignedIn):
        s.show()
    assert not front.show.called and not front.kept.called


def test_a_failed_start_ends_the_watch(site, monkeypatch):
    from playwright import sync_api
    sync_api.sync_playwright().start().chromium.launch_persistent_context.side_effect = ValueError
    s = site()
    with pytest.raises(RuntimeError), s._site(start=True):
        pass
    assert s._kept.over.called
