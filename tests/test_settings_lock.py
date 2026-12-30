"""Settings and Keychain agree after a kill, Ctrl+C or a second window. Everything is in temporary folders, with a
fake Keychain in a file, so that programs that are really killed can share it."""
import json
import os
import signal
import subprocess
import sys
import threading
from types import SimpleNamespace

import keyring
import pytest
from keyring.errors import KeyringError, PasswordDeleteError

from mini_terminal import cal, cli, config, mail, setup_page

ANN = {"label": "home", "email": "ann@example.com"}
PASSWORD = "abcdefghijklmnop"
CITY = {"name": "Testville", "lat": 1, "lon": 2}
# As the released versions wrote it. "extra" stands for something a later version might add.
OLD = {"city": CITY, "accounts": [ANN, {"label": "work", "email": "Bob@example.com"}],
       "calendars": [{"label": "My School"}], "extra": "kept"}
OLD_VAULT = {"gmail:ann@example.com": "a", "gmail:Bob@example.com": "b", "calendar:My School": "https://example.com/x"}
# Runs in a program of its own. STOP names the moment it gets a signal, such as "set after 9".
PROGRAM = """
import json, os, signal, sys, keyring
signal.signal(signal.SIGINT, signal.default_int_handler)  # a shell turns Ctrl+C off for tests in the background
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError
vault = os.path.join(os.environ["MINI_TERMINAL_HOME"], "vault.json")
stop = os.environ.get("STOP", "").split()
def read():
    return json.load(open(vault)) if os.path.exists(vault) else {}
def step(name, act):
    if stop[:2] == [name, "before"]: os.kill(os.getpid(), int(stop[2]))
    act()
    if stop[:2] == [name, "after"]: os.kill(os.getpid(), int(stop[2]))
def write(d):
    with open(vault, "w") as f: json.dump(d, f)
class Fake(KeyringBackend):
    priority = 1
    def get_password(self, s, n): return read().get(n)
    def set_password(self, s, n, v): step("set", lambda: write({**read(), n: v}))
    def delete_password(self, s, n):
        d = read()
        if d.pop(n, None) is None: raise PasswordDeleteError("not found")
        step("delete", lambda: write(d))
keyring.set_keyring(Fake())
from mini_terminal import cli, config
save = config.save
config.save = lambda cfg: step("save", lambda: save(cfg))
cli.confirmed = lambda question: True
def connect(address): config.connect("gmail", {"label": "home", "email": address}, "abcdefghijklmnop")
"""


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    def blocked(*a, **k):
        raise AssertionError("a test tried to use something real")
    for module, name in ((keyring, "get_password"), (keyring, "set_password"), (keyring, "delete_password"),
                         (mail, "check_login"), (cal, "fetch"), (setup_page.webbrowser, "open")):
        monkeypatch.setattr(module, name, blocked)
    monkeypatch.setenv("MINI_TERMINAL_HOME", str(tmp_path / "settings"))
    (tmp_path / "settings").mkdir()
    return tmp_path / "settings"


@pytest.fixture
def vault(monkeypatch):
    saved = {}

    def delete(service, name):
        if name not in saved:
            raise PasswordDeleteError("not found")
        del saved[name]
    monkeypatch.setattr(keyring, "get_password", lambda s, n: saved.get(n))
    monkeypatch.setattr(keyring, "set_password", lambda s, n, v: saved.__setitem__(n, v))
    monkeypatch.setattr(keyring, "delete_password", delete)
    return saved


def start(code, stop=""):
    return subprocess.Popen([sys.executable, "-c", PROGRAM + code], env={**os.environ, "STOP": stop}, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def run(code, stop=""):
    with start(code, stop) as p:
        return p.communicate(timeout=30)[0], p.returncode


def secrets(home):
    return json.loads((home / "vault.json").read_text()) if (home / "vault.json").exists() else {}


def is_locked():
    try:
        with config.changing(wait=0):
            return False
    except config.Busy:
        return True


# ---- killed, or Ctrl+C ----
CONNECT, DISCONNECT = "connect('ann@example.com')", "cli.disconnect_account('gmail', 'ann@example.com')"


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("code, step", [(CONNECT, "save"), (CONNECT, "set"), (DISCONNECT, "delete"), (DISCONNECT, "save")])
def test_whatever_a_killed_program_leaves_is_listed_and_can_be_removed(home, code, step, when, saved):
    if saved or code == DISCONNECT:
        assert run(CONNECT)[1] == 0
    assert run(code, f"{step} {when} {signal.SIGKILL:d}")[1] == -signal.SIGKILL  # it held the lock
    listed = "ann@example.com" in run("cli.status()")[0]
    assert listed or not secrets(home)
    if listed:
        out, code = run(DISCONNECT)
        assert code == 0 and "Disconnected" in out, out
    assert not secrets(home) and not config.load()["accounts"]
    assert run(CONNECT)[1] == 0
    assert secrets(home) == {"gmail:ann@example.com": PASSWORD} and config.load()["accounts"] == [ANN]


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("code, step", [(CONNECT, "save"), (CONNECT, "set"), (DISCONNECT, "delete"), (DISCONNECT, "save")])
def test_ctrl_c_while_saving_lets_it_finish(home, code, step, when):
    if code == DISCONNECT:
        assert run(CONNECT)[1] == 0
    out, status = run(code + "\nprint('finished')", f"{step} {when} {signal.SIGINT:d}")
    assert status == 0 and "finished" in out, out
    done = code == CONNECT
    assert config.load()["accounts"] == [ANN] * done and secrets(home) == ({"gmail:ann@example.com": PASSWORD} if done else {})


@pytest.fixture
def ctrl_c():
    before = signal.signal(signal.SIGINT, signal.default_int_handler)  # it may be off: see PROGRAM
    yield
    signal.signal(signal.SIGINT, before)


def test_ctrl_c_works_again_afterwards(ctrl_c):
    with config.changing():
        assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN
    assert signal.getsignal(signal.SIGINT) == signal.default_int_handler


def test_ctrl_c_ends_the_wait_for_another_window(ctrl_c, vault, monkeypatch):
    monkeypatch.setattr(config.time, "sleep", lambda seconds: signal.raise_signal(signal.SIGINT))
    with config.changing(), pytest.raises(KeyboardInterrupt):
        signal.signal(signal.SIGINT, signal.default_int_handler)  # the other window is a program of its own
        config.connect("gmail", ANN, PASSWORD)
    assert not vault and not config.path().exists()


# ---- several windows ----
def test_programs_saving_at_once_lose_nothing(home):
    programs = [start(f"for i in range(12): connect(f'{who}{{i}}@example.com')") for who in "abc"]
    programs.append(start("""
for i in range(12):
    while True:
        try: config.set_city({'name': 'Testville', 'lat': i, 'lon': 0}); break
        except config.Busy: pass  # it only waits 2 seconds, and the others never pause
"""))
    for p in programs:
        out = p.communicate(timeout=60)[0]
        assert p.returncode == 0, out
    saved = {a["email"] for a in config.load()["accounts"]}
    assert saved == {f"{who}{i}@example.com" for who in "abc" for i in range(12)}
    assert {f"gmail:{name}" for name in saved} == set(secrets(home)) and config.load()["city"]["lat"] == 11


@pytest.fixture
def busy(monkeypatch):
    """Another window holds the lock for ever. Gives the seconds this one has waited, on a made-up clock."""
    waited = [0.0]

    def sleep(seconds):
        waited[0] += seconds
        assert waited[0] < 60, "it waits for ever"
    with config.changing():
        monkeypatch.setattr(config, "time", SimpleNamespace(monotonic=lambda: waited[0], sleep=sleep))
        yield waited


def test_a_window_that_never_lets_go_is_reported(home, vault, busy, monkeypatch):
    config.save(OLD)
    vault.update(OLD_VAULT)
    raw = config.path().read_bytes()
    monkeypatch.setattr(cli, "confirmed", lambda question: True)
    setup = setup_page.Setup([])
    for act, wait in ((lambda: config.connect("gmail", ANN, PASSWORD), 10), (lambda: config.set_city(CITY), 2),
                      (lambda: cli.disconnect_account("gmail", ANN["email"]), 10),
                      (lambda: setup.save(config.set_city, CITY), 2)):
        busy[0] = 0
        with pytest.raises((config.Busy, SystemExit, setup_page.Problem), match="Another mini terminal window is still saving"):
            act()
        assert busy[0] == pytest.approx(wait, abs=0.1)
    assert config.path().read_bytes() == raw and vault == OLD_VAULT


def test_the_lock_is_never_held_during_a_question_or_a_check(vault, monkeypatch):
    seen = []

    def free(answer):
        def ask(*args):
            seen.append(is_locked())
            return answer
        return ask
    answers = iter(["ann@example.com", "home", "personal", "y"])
    monkeypatch.setattr("builtins.input", lambda *a: free(next(answers))())
    monkeypatch.setattr("getpass.getpass", free("https://example.com/x"))
    monkeypatch.setattr(mail, "check_login", free(None))
    monkeypatch.setattr(cal, "fetch", free(b""))
    cli.add_gmail()
    cli.add_calendar()
    cli.disconnect_account("gmail", "ann@example.com")
    setup = setup_page.Setup([])
    setup.gmail({"email": "ann@example.com", "password": PASSWORD}, "gmail-new")
    setup.calendar({"label": "work", "url": "https://example.com/y"}, "calendar")
    assert seen == [False] * 10
    assert set(vault) == {"gmail:ann@example.com", "calendar:personal", "calendar:work"}


def test_the_lock_is_held_while_the_keychain_and_settings_differ(vault, monkeypatch):
    seen = []
    for name in ("set_password", "delete_password"):
        act = getattr(keyring, name)
        monkeypatch.setattr(keyring, name, lambda *a, act=act: (seen.append(is_locked()), act(*a)))
    save = config.save
    monkeypatch.setattr(config, "save", lambda cfg: (seen.append(is_locked()), save(cfg)))
    config.connect("gmail", ANN, PASSWORD)
    config.disconnect("gmail", [ANN["email"]])
    config.set_city(CITY)
    assert seen == [True] * 5


def test_the_setup_page_opens_while_the_keychain_waits(vault, monkeypatch):
    asked, answered = threading.Event(), threading.Event()
    monkeypatch.setattr(keyring, "set_password", lambda *a: (asked.set(), answered.wait(20)))
    setup, opened = setup_page.Setup([]), threading.Event()
    saving = threading.Thread(target=setup.save, args=(config.connect, "gmail", ANN, PASSWORD))
    saving.start()
    try:
        assert asked.wait(10)
        threading.Thread(target=lambda: (setup.page(), opened.set()), daemon=True).start()
        assert opened.wait(5)
    finally:
        answered.set()
        saving.join()


def test_closing_setup_lets_a_save_finish(vault, monkeypatch, capsys):
    asked, finished = threading.Event(), []

    def slow(*args):
        asked.set()
        threading.Event().wait(0.3)
        finished.append(True)
    monkeypatch.setattr(keyring, "set_password", slow)
    monkeypatch.setattr(setup_page.webbrowser, "open", lambda url: True)
    monkeypatch.setattr(setup_page.Server, "serve_forever", lambda self: None)  # as if Done was clicked
    saving = threading.Thread(target=config.connect, args=("gmail", ANN, PASSWORD))
    saving.start()
    assert asked.wait(10)
    setup_page.run([])
    assert finished
    saving.join()


# ---- what is there already ----
def test_existing_settings_and_secrets_keep_working(home, vault, capsys):
    raw = json.dumps(OLD, indent=2).encode()
    config.path().write_bytes(raw)
    vault.update(OLD_VAULT)
    cli.status()
    setup_page.Setup([]).page()
    assert [config.secret(*name.split(":", 1)) for name in OLD_VAULT] == list(OLD_VAULT.values())
    assert config.path().read_bytes() == raw and os.listdir(home) == ["config.json"]  # looking changes nothing
    config.connect("calendar", {"label": "new"}, "https://example.com/new")
    assert config.load() == {**OLD, "calendars": [*OLD["calendars"], {"label": "new"}]}
    config.disconnect("calendar", ["new"])
    assert config.path().read_bytes() == raw and vault == OLD_VAULT
    assert (home / "config.lock").read_bytes() == b"" and (home / "config.lock").stat().st_mode & 0o777 == 0o600


def test_a_failed_first_connection_leaves_no_trace(vault, monkeypatch):
    vault["gmail:ann@example.com"] = "left by an older version, and listed nowhere"

    def refuse(*args):
        raise KeyringError("no")
    monkeypatch.setattr(keyring, "set_password", refuse)
    with pytest.raises(KeyringError):
        config.connect("gmail", ANN, PASSWORD)
    assert not vault and not config.path().exists()


def test_a_connection_that_cannot_be_undone_says_what_to_do(vault, monkeypatch):
    def refuse(*args):
        raise KeyringError("no")
    monkeypatch.setattr(keyring, "set_password", lambda s, n, v: (vault.update({n: v}), refuse()))
    monkeypatch.setattr(keyring, "delete_password", refuse)
    with pytest.raises(RuntimeError, match="only partly connected.*mt'? disconnect gmail ann@example.com"):
        config.connect("gmail", ANN, PASSWORD)
    assert config.load()["accounts"] == [ANN]
