"""A fresh install, run as a person would: the real `mt` file, in a temporary home folder.

Every `mt` here loads GUARD first. It allows no network except this Mac itself, never opens a
browser or Chrome, and writes down each page asked for and each file written.
"""
import ast
import fcntl
import http.client
import json
import os
import pty
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import termios
import tomllib
from importlib import metadata
from pathlib import Path
from urllib.parse import urlsplit

import pyte
import pytest
from test_terminal import Screen, Terminal, own_terminal

from mini_terminal import browser, cli, mail

ROOT = Path(__file__).parents[1]
MT = Path(sysconfig.get_path("scripts")) / "mt"
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
GUARD = r'''
import json, os, socket, sys, webbrowser

LOG = os.environ["GUARD_LOG"]

def note(kind, what):
    fd = os.open(LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.write(fd, (json.dumps([kind, str(what)]) + "\n").encode())
    os.close(fd)

def hook(event, args):
    if event == "socket.connect" and args[1][0] != "127.0.0.1":
        raise OSError("tests can't use the network")
    if event == "socket.bind":
        note("listened on", args[1][0])
    if event == "socket.getaddrinfo" and args[0] not in ("127.0.0.1", None):
        note("looked up", args[0])
        raise socket.gaierror(8, "nodename nor servname provided, or not known")  # what a Mac says offline
    if event in ("subprocess.Popen", "os.posix_spawn", "os.exec", "os.system"):
        note("ran", args[0])
        raise OSError("tests can't start programs")
    if event == "open" and args[0] != LOG and isinstance(args[0], (str, bytes)):
        if args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            note("wrote", os.path.abspath(os.fsdecode(args[0])))
    if event in ("os.mkdir", "os.symlink", "os.rename"):
        note("wrote", os.path.abspath(args[0 if event == "os.mkdir" else 1]))

webbrowser.open = lambda url, *args, **kwargs: note("page", url) or False
note("guard", "on")
sys.addaudithook(hook)
'''


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A temporary home, with a space and an accent in its name, and an environment that uses nothing real."""
    home = tmp_path / "Zoé Smith"
    (home / "guard").mkdir(parents=True)
    (home / "guard" / "sitecustomize.py").write_text(GUARD)
    for name in ("NO_COLOR", "COLUMNS", "LINES", "SSL_CERT_FILE", "SSL_CERT_DIR"):
        monkeypatch.delenv(name, raising=False)
    for name, value in {
            "HOME": home, "MINI_TERMINAL_HOME": home / "settings", "GUARD_LOG": home / "guard.log",
            "PYTHONPATH": home / "guard", "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
            "PATH": "/usr/bin:/bin", "TERM": "xterm-256color", "LANG": "en_US.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1"}.items():
        monkeypatch.setenv(name, str(value))
    subprocess.run([sys.executable, "-c", ""], check=True, timeout=20)
    assert noted(home, "guard") == ["on"]  # before any test can start mt
    yield home
    assert not noted(home, "ran")


def noted(home, kind):
    """What the guard wrote down."""
    log = [json.loads(line) for line in (home / "guard.log").read_text().splitlines()]
    return [what for k, what in log if k == kind]


def run(*args, mt=MT, **options):
    return subprocess.run([str(mt), *args], capture_output=True, text=True, timeout=20,
                          stdin=subprocess.DEVNULL, **options)


class Real(Terminal):
    """The installed `mt` in a pseudo-terminal, instead of fake_mt.py."""

    def __init__(self, command='"$MT"', size=(100, 30), **env):
        self.raw, self.screen = b"", Screen(*size)
        self.stream = pyte.ByteStream(self.screen)
        self.master, self.slave = pty.openpty()
        self.before = termios.tcgetattr(self.slave)
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", size[1], size[0], 0, 0))
        self.app = subprocess.Popen(
            ["/bin/sh", "-c", f'trap : INT; {command}; echo "[exit $?]"; read wait'],
            stdin=self.slave, stdout=self.slave, stderr=self.slave, env={**os.environ, "MT": str(MT), **env},
            start_new_session=True, preexec_fn=own_terminal)


@pytest.fixture
def terminal(home):
    started = []

    def start(*args, **options):
        started.append(Real(*args, **options))
        return started[-1]
    yield start
    for t in started:
        t.end()


# ---- what is declared ----
def names(requirements):
    return {re.match(r"[\w.-]+", r)[0].lower().replace("_", "-") for r in requirements}


def test_every_package_the_app_uses_is_declared_and_no_others():
    used = set()
    for file in (ROOT / "mini_terminal").glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.Import):
                used |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and not node.level:
                used.add(node.module.split(".")[0])
    owners = metadata.packages_distributions()
    packages = {owners[name][0].lower().replace("_", "-") for name in used - sys.stdlib_module_names}
    assert packages == names(PROJECT["dependencies"])


def test_every_package_has_an_oldest_version():
    everything = PROJECT["dependencies"] + PROJECT["optional-dependencies"]["dev"]
    assert [r for r in everything if ">=" not in r] == []


# ---- commands, before anything is connected ----
@pytest.mark.parametrize("env", [{}, {"TERM": "dumb"}, {"NO_COLOR": "1"}, {"LC_ALL": "C"}], ids=str)
def test_help_and_status_are_plain_text_in_a_file(home, env):
    for command, wanted in (("help", "mt setup"), ("status", "Gmail      not connected")):
        with open(home / "out.txt", "w") as out:
            done = subprocess.run([str(MT), command], stdout=out, stderr=subprocess.PIPE, timeout=20,
                                  env={**os.environ, **env})
        text = (home / "out.txt").read_text()
        assert done.returncode == 0 and not done.stderr and wanted in text and "\x1b" not in text
    assert noted(home, "wrote") == []


def test_install_twice_then_remove(home):
    """PATH, home and the folder all have spaces and accents. Only the link is added."""
    folder = home / "mes outils é"
    folder.mkdir()
    path = {**os.environ, "PATH": f"{folder}:/usr/bin:/bin"}
    before = set(home.rglob("*"))
    first, second = run("install", env=path), run("install", env=path)
    assert first.returncode == 0 and f"Added {folder}/mt" in first.stdout
    assert second.returncode == 0 and "already installed" in second.stdout
    assert set(home.rglob("*")) - before == {folder / "mt"}

    def shell(line, where):
        return subprocess.run(["/bin/zsh", "-fc", line], env=path, cwd=where, capture_output=True, text=True,
                              timeout=20)
    assert "not connected" in shell("mt status", "/").stdout
    app = home / "app"
    app.mkdir()
    (app / ".venv").symlink_to(MT.parents[1])  # the folder the README means, whatever this one is called
    remove = next(x.strip() for x in (ROOT / "README.md").read_text().splitlines() if "&& rm" in x)
    shell(remove, app)
    assert not (folder / "mt").is_symlink() and MT.is_file()
    (folder / "mt").write_text("#!/bin/sh\n")  # someone else's mt
    (folder / "mt").chmod(0o755)
    shell(remove, app)
    assert (folder / "mt").is_file()


def test_saving_settings_writes_only_in_the_settings_folder(home):
    code = "from mini_terminal import config; config.save({'city': None, 'accounts': [], 'calendars': []})"
    subprocess.run([sys.executable, "-c", code], check=True, timeout=20)
    wrote = {Path(w) for w in noted(home, "wrote")}
    assert (home / "settings" / "config.json") in wrote
    assert all(w.is_relative_to(home / "settings") for w in wrote)


def test_install_from_a_folder_with_spaces_and_accents(home):
    """The advice given when there's nowhere to put the link must be a command that can be pasted."""
    launcher = home / "Mes projets é" / ".venv" / "bin" / "mt"
    launcher.parent.mkdir(parents=True)
    shutil.copy(MT, launcher)
    (launcher.parent / "python").symlink_to(sys.executable)
    code = "import sys; sys.executable = sys.argv.pop(1); from mini_terminal import cli; cli.main()"
    done = subprocess.run([sys.executable, "-c", code, str(launcher.parent / "python"), "install"],
                          capture_output=True, text=True, timeout=20)
    advice = done.stderr.strip().splitlines()[-1].removesuffix(" install")
    assert subprocess.run(["/bin/sh", "-c", f"{advice} help"], capture_output=True, text=True,
                          timeout=20).stdout.startswith("mt  ")


def test_missing_chrome_is_explained_and_nothing_starts(home, monkeypatch, capsys):
    monkeypatch.setattr(browser, "CHROME", home / "Google Chrome")
    monkeypatch.setattr(browser.subprocess, "run", lambda *a, **k: pytest.fail("started a program"))
    for site in browser.SITES:
        monkeypatch.setattr(sys, "argv", ["mt", "login", site])
        with pytest.raises(SystemExit, match="Chrome isn't installed in Applications. Install it"):
            cli.main()
    assert not (home / "settings").exists()


def test_setup_page_opens_on_this_mac_only_and_closes(home):
    """Only looks at the page and clicks Done. Nothing is typed in."""
    with subprocess.Popen([str(MT), "setup"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as app:
        try:
            assert "Setup is open" in app.stdout.readline()
            url = app.stdout.readline().split()[-1]
            assert noted(home, "page") == [url]
            where = urlsplit(url)
            assert where.hostname == "127.0.0.1" and noted(home, "listened on") == ["127.0.0.1"]
            page = http.client.HTTPConnection(where.hostname, where.port, timeout=10)
            page.request("GET", where.path)
            body = page.getresponse().read().decode()
            assert all(word in body for word in ("Gmail", "Calendar", "Weather", "Discord", "Instagram"))
            page.request("POST", where.path, "kind=done")
            assert page.getresponse().status == 200
            page.close()
            assert app.wait(10) == 0 and "To start, type: " in app.stdout.read()
        finally:
            app.kill()
    assert noted(home, "looked up") == noted(home, "wrote") == []


# ---- the app itself ----
@pytest.mark.parametrize("size,env", [((100, 30), {}), ((40, 10), {}), ((20, 5), {}), ((100, 30), {"TERM": "dumb"}),
                                      ((100, 30), {"NO_COLOR": "1"}), ((100, 30), {"LC_ALL": "C"})], ids=str)
def test_app_starts_and_quits_in_any_terminal(home, terminal, size, env):
    t = terminal(size=size, **env)
    t.see("open gmail")
    t.line("quit")
    assert t.wait() == 0
    t.check_restored()
    assert [w for w in noted(home, "wrote") if not w.startswith("/dev/")] == []


def test_app_still_shows_when_its_output_goes_to_a_file(home, terminal):
    t = terminal('"$MT" > "$HOME/out.txt"')
    t.see("open gmail")
    t.line("quit")
    assert t.wait() == 0


def test_no_network_leaves_the_app_working_and_writes_nothing(home, terminal):
    t = terminal()
    t.see("open gmail")
    for command in ("open gmail", "open calendar", "open weather", "city Seattle"):
        t.line(command)
        t.settle(.3)
    t.line("quit")
    assert t.wait() == 0
    assert {re.sub("^.*open-meteo.com$", "weather", w) for w in noted(home, "looked up")} == {"weather"}
    assert not (home / "settings").exists()


# ---- when something is missing ----
def test_app_without_a_terminal_stops(home):
    app = subprocess.Popen([str(MT)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        assert "needs a Terminal window" in app.communicate(timeout=10)[0].decode() and app.returncode == 1
    except subprocess.TimeoutExpired:
        pytest.fail("still running")
    finally:
        app.kill()
        app.communicate()


def test_no_network_is_said_in_plain_words(home, terminal):
    t = terminal()
    t.see("open gmail")
    t.line("city Seattle")
    t.settle(1.5)
    assert noted(home, "looked up")
    assert re.search("internet|connection|offline", t.text, re.I), t.text


def test_gmail_has_certificates_when_python_has_none(monkeypatch):
    """httpx brings its own certificates (certifi), so weather and calendar work while Gmail can't."""
    monkeypatch.setenv("SSL_CERT_FILE", "/missing")
    monkeypatch.setenv("SSL_CERT_DIR", "/missing")

    class Stop(Exception):
        pass

    def connect(*args, ssl_context, **kwargs):
        raise Stop(len(ssl_context.get_ca_certs()))
    monkeypatch.setattr(mail.imaplib, "IMAP4_SSL", connect)
    with pytest.raises(Stop) as seen:
        mail.check_login("me@example.com", "x")
    assert seen.value.args[0] > 0
