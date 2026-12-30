"""The two apps the setup page can add. Everything is in temporary folders, and nothing is ever opened.

The app's own script would open Terminal, so tests only run a copy with a stand-in for each program it calls.
"""
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import threading
from html import unescape
from pathlib import Path

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mini_terminal import launcher, setup_page

APPLICATIONS = launcher.applications
NAMES = ["Mini Terminal", "Mini Terminal Setup"]
ODD = ["plain", "two words", "Zoé's \"projects\"", "$(touch canary)", "`touch canary`", "a;touch canary;b",
       "'; touch canary; '", "line\nbreak", "-n", "%s\\n", "日本 é", "$HOME", "a&b|c>d"]


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    home = tmp_path / "Zoé's \"home\" $(x)"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(launcher, "applications", APPLICATIONS)  # conftest.py replaces it; it uses HOME
    return home


@pytest.fixture
def folder(home):
    return home / "Applications"


def tree(top):
    """Every file with its contents, link with its target, and folder, each with its permissions."""
    return {str(p.relative_to(top)): (p.lstat().st_mode, os.readlink(p) if p.is_symlink() else
                                      p.read_bytes() if p.is_file() else None) for p in top.rglob("*")}


def project(top, monkeypatch, body='printf "%s\\n" "$@" > "$OUT"\n'):
    """A stand-in copy of mini terminal, whose Python only notes what it was asked to run."""
    package, python = top / "mini_terminal", top / ".venv" / "bin" / "python"
    package.mkdir(parents=True)
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\n" + body)
    python.chmod(0o755)
    (package / "cli.py").touch()
    shutil.copy(Path(setup_page.__file__).with_name("icon.icns"), package)
    monkeypatch.setattr(launcher, "__file__", str(package / "launcher.py"))
    monkeypatch.setattr(sys, "executable", str(python))
    return package, python


def run(app, cwd, typed="\n"):
    """Run an app's inner script as Terminal would, where Python is a stand-in."""
    return subprocess.run([app / launcher.RUN], cwd=cwd, input=typed, text=True, capture_output=True, timeout=10,
                          env={"PATH": "/usr/bin:/bin", "OUT": str(cwd / "out"), "LANG": "en_US.UTF-8"})


# ---- what is added ----
def test_only_the_two_apps_are_added_and_only_they_are_removed(home, folder):
    folder.mkdir()
    (folder / "Other.app").mkdir()
    before = tree(home)
    assert launcher.state() == "none" and tree(home) == before
    launcher.add()
    assert {p.name for p in folder.iterdir()} == {"Other.app", *(f"{n}.app" for n in NAMES)}
    assert {k: v for k, v in tree(home).items() if "Mini Terminal" not in k} == before
    assert launcher.state() == "added"
    launcher.remove()
    assert tree(home) == before and launcher.state() == "none"
    launcher.remove()  # again, with nothing there
    assert tree(home) == before


def test_adding_twice_changes_nothing(home, folder):
    launcher.add()
    before = tree(home)
    launcher.add()
    assert tree(home) == before


def test_macos_accepts_the_files(folder):
    launcher.add()
    for name in NAMES:
        app = folder / f"{name}.app"
        subprocess.run(["/usr/bin/plutil", "-lint", app / launcher.INFO], check=True, capture_output=True)
        info = plistlib.loads((app / launcher.INFO).read_bytes())
        assert info["CFBundleName"] == name and (app / "Contents/MacOS" / info["CFBundleExecutable"]).is_file()
        assert (app / launcher.ICON).read_bytes()[:4] == b"icns"
        for script in (launcher.START, launcher.RUN):
            assert os.access(app / script, os.X_OK)
            subprocess.run(["/bin/sh", "-n", app / script], check=True)
        marks = subprocess.run(["/usr/bin/xattr", "-r", app], capture_output=True, text=True, check=True).stdout
        assert "com.apple.quarantine" not in marks
    assert len({plistlib.loads((folder / f"{n}.app" / launcher.INFO).read_bytes())["CFBundleIdentifier"]
                for n in NAMES}) == 2


# ---- what the apps run ----
@pytest.mark.parametrize("works", [True, False])
def test_the_app_only_asks_terminal_to_open_its_own_script(folder, tmp_path, works):
    """Run from a folder with an odd name, as if the user had moved the app there."""
    launcher.add()
    moved = tmp_path / "it's $(touch canary) \"here\"" / "App.app"
    shutil.copytree(folder / "Mini Terminal.app", moved)
    for name, status in (("open", 0 if works else 1), ("osascript", 0)):
        stub = tmp_path / name
        stub.write_text(f'#!/bin/sh\nprintf "%s\\n" {name} "$@" >> "$OUT"\nexit {status}\n')
        stub.chmod(0o755)
    start = moved / launcher.START
    script = start.read_text()
    assert set(re.findall(r"/usr/bin/\w+|/bin/\w+", script)) == {"/bin/sh", "/usr/bin/open", "/usr/bin/osascript"}
    start.write_text(script.replace("/usr/bin/", shlex.quote(str(tmp_path)) + "/"))
    done = subprocess.run([start], cwd=tmp_path, capture_output=True, text=True, timeout=10,
                          env={"OUT": str(tmp_path / "out")})
    said = (tmp_path / "out").read_text().splitlines()
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert said[:3] == ["open", "-b", "com.apple.Terminal"]
    assert Path(said[3]).samefile(moved / launcher.RUN)
    assert len(said) == 4 if works else said[4:6] == ["osascript", "-e"] and "display alert" in said[6]
    assert not list(tmp_path.rglob("canary"))


def test_no_applescript_controls_another_app(folder):
    """That is what would make macOS ask for permission."""
    launcher.add()
    for file in folder.rglob("*"):
        if file.is_file():
            assert b"tell app" not in file.read_bytes().lower()


@pytest.mark.parametrize("odd", ODD)
def test_a_project_path_is_never_a_command(folder, tmp_path, monkeypatch, odd):
    package, python = project(tmp_path / odd / "mt", monkeypatch)
    launcher.add()
    for name, extra in zip(NAMES, ([], ["setup"])):
        done = run(folder / f"{name}.app", tmp_path)
        assert done.returncode == 0 and done.stderr == ""
        assert (tmp_path / "out").read_text().splitlines() == [
            "-P", "-c", "from mini_terminal.cli import main; main()", *extra]
    shutil.rmtree(tmp_path / odd / "mt")
    done = run(folder / "Mini Terminal.app", tmp_path)
    assert done.returncode == 1 and "isn't where it was" in done.stdout and done.stderr == ""
    assert not list(tmp_path.rglob("canary"))


@settings(max_examples=60, deadline=None)
@given(st.text(st.characters(exclude_characters="\0", exclude_categories=["Cs"]), max_size=30),
       st.sampled_from(["'", '"', "$(touch canary)", "`touch canary`", ";touch canary;", "\n touch canary\n", "\\"]),
       st.sampled_from(NAMES))
def test_no_path_can_become_a_command(tmp_path_factory, text, trick, name):
    """The same for any path at all: the script sees exactly the path, and runs nothing from it."""
    path = f"/nowhere/{text}{trick}{text}/python"
    with pytest.MonkeyPatch.context() as m:
        m.setattr(sys, "executable", path)
        script = launcher.contents(name)[launcher.RUN]
    top = tmp_path_factory.mktemp("path")
    # Only the lines that set the values, then print the path back.
    head = script.split(b"stop() {")[0] + b"printf '%s|' \"$python\" \"$#\"\n"
    done = subprocess.run(["/bin/sh"], input=head, cwd=top, capture_output=True, timeout=10, env={})
    assert done.stdout == f"{path}|{int(name.endswith('Setup'))}|".encode() and done.stderr == b""
    assert not list(top.iterdir())


def test_the_real_mini_terminal_starts_from_the_script(folder, tmp_path):
    """The real one, without a Terminal window, so it says it needs one and stops."""
    launcher.add()
    done = run(folder / "Mini Terminal.app", tmp_path)
    assert "needs a Terminal window" in done.stderr and "Press Return" in done.stdout and done.returncode == 1


# ---- when something is wrong ----
def test_a_moved_project_explains_itself_and_can_be_put_right(folder, tmp_path, monkeypatch):
    project(tmp_path / "old place", monkeypatch)
    launcher.add()
    (tmp_path / "old place").rename(tmp_path / "new place")
    said = run(folder / "Mini Terminal.app", tmp_path).stdout
    assert str(tmp_path / "old place") in said and "Press Return" in said
    project(tmp_path / "another", monkeypatch)
    assert launcher.state() == "old"
    launcher.add()
    assert launcher.state() == "added" and run(folder / "Mini Terminal.app", tmp_path).returncode == 0


@pytest.mark.parametrize("gone", ["python", "code"])
def test_a_broken_install_explains_itself(folder, tmp_path, monkeypatch, gone):
    package, python = project(tmp_path / "mt", monkeypatch)
    launcher.add()
    if gone == "python":  # what is left when Homebrew removes the Python a venv was made with
        python.unlink()
        python.symlink_to(tmp_path / "removed")
    else:
        (package / "cli.py").unlink()
    done = run(folder / "Mini Terminal.app", tmp_path)
    assert done.returncode == 1 and "part of it is missing" in done.stdout and done.stderr == ""


def test_a_problem_stays_on_the_screen(folder, tmp_path, monkeypatch):
    project(tmp_path / "mt", monkeypatch, "echo why; exit 1\n")
    launcher.add()
    done = run(folder / "Mini Terminal.app", tmp_path)
    assert "why" in done.stdout and "Press Return" in done.stdout


def test_control_characters_in_a_path_do_not_reach_the_terminal(folder, tmp_path, monkeypatch):
    project(tmp_path / "a\x1b[31mb" / "mt", monkeypatch)
    launcher.add()
    shutil.rmtree(tmp_path / "a\x1b[31mb")
    assert "\x1b" not in run(folder / "Mini Terminal.app", tmp_path).stdout


# ---- never replace or remove anything else ----
def make(kind, spot, elsewhere):
    elsewhere.mkdir()
    (elsewhere / "keep").write_text("mine")
    if kind == "file":
        spot.write_text("mine")
    elif kind == "empty folder":
        spot.mkdir()
    elif kind == "another app":
        (spot / "Contents/MacOS").mkdir(parents=True)
        (spot / "Contents/MacOS/start").write_text("mine")
    elif kind == "link":
        spot.symlink_to(elsewhere)
    elif kind == "broken link":
        spot.symlink_to(elsewhere / "nothing")
    elif kind == "unreadable":
        spot.mkdir()
        (spot / "Contents").mkdir(mode=0)
    else:  # one of ours that the user has changed
        launcher.add()
        if kind == "ours with something added":
            (spot / "Contents/notes.txt").write_text("mine")
        elif kind == "ours with a link inside":
            (spot / "Contents/Resources").rename(elsewhere / "Resources")
            (spot / "Contents/Resources").symlink_to(elsewhere / "Resources")
        elif kind == "ours by a link":
            spot.rename(elsewhere / "app")
            spot.symlink_to(elsewhere / "app")


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("kind", ["file", "empty folder", "another app", "link", "broken link", "unreadable",
                                  "ours with something added", "ours with a link inside", "ours by a link"])
def test_anything_else_with_the_name_is_left_alone(home, folder, tmp_path, kind, name):
    folder.mkdir()
    spot, elsewhere = folder / f"{name}.app", tmp_path / "elsewhere"
    make(kind, spot, elsewhere)
    before = tree(home) if kind != "unreadable" else None, tree(elsewhere)
    try:
        with pytest.raises(launcher.Problem, match=f"Something else called {name} is already"):
            launcher.add()
        assert before == (tree(home) if kind != "unreadable" else None, tree(elsewhere))
        launcher.remove()  # may take the other app if it is ours, but never this one
        assert os.path.lexists(spot) and tree(elsewhere) == before[1]
        if before[0]:
            assert {k: v for k, v in tree(home).items() if f"{name}.app" in k} == {
                k: v for k, v in before[0].items() if f"{name}.app" in k}
    finally:
        if kind == "unreadable":
            (spot / "Contents").chmod(0o700)


@pytest.mark.parametrize("kind", ["file", "link", "broken link"])
def test_an_applications_folder_that_is_not_one_is_left_alone(home, folder, tmp_path, kind):
    make(kind, folder, tmp_path / "elsewhere")
    before = tree(home), tree(tmp_path / "elsewhere")
    assert launcher.state() == "none"
    for act in (launcher.add, launcher.remove):
        with pytest.raises(launcher.Problem, match="isn't an ordinary folder"):
            act()
    assert before == (tree(home), tree(tmp_path / "elsewhere"))


def test_a_read_only_folder_is_explained_and_left_as_it_was(home, folder):
    folder.mkdir()
    folder.chmod(0o500)
    try:
        with pytest.raises(launcher.Problem, match="didn't let"):
            launcher.add()
        assert list(folder.iterdir()) == []
        folder.chmod(0o700)
        launcher.add()
        folder.chmod(0o500)
        before = tree(home)
        with pytest.raises(launcher.Problem, match="drag"):
            launcher.remove()
        assert tree(home) == before  # whole, not emptied
    finally:
        folder.chmod(0o700)


def test_a_read_only_home_is_explained(home, folder):
    home.chmod(0o500)
    try:
        with pytest.raises(launcher.Problem, match="didn't let"):
            launcher.add()
        assert not folder.exists()
    finally:
        home.chmod(0o700)


@pytest.mark.parametrize("step", range(10))
def test_a_full_disk_leaves_nothing_behind(folder, monkeypatch, step):
    replace, left = os.replace, [step]

    def fails(*args):
        left[0] -= 1
        if left[0] < 0:
            raise OSError(28, "No space left on device")
        replace(*args)
    monkeypatch.setattr(os, "replace", fails)
    with pytest.raises(launcher.Problem, match="didn't let"):
        launcher.add()
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize("lost", launcher.FILES[1:])
def test_an_app_with_a_part_missing_is_repaired_or_removed(folder, lost):
    launcher.add()
    whole = tree(folder)
    (folder / "Mini Terminal.app" / lost).unlink()
    assert launcher.state() == "old"
    launcher.add()
    assert tree(folder) == whole
    (folder / "Mini Terminal.app" / lost).unlink()
    launcher.remove()
    assert list(folder.iterdir()) == []


def test_finders_own_files_do_not_stop_a_removal(folder):
    launcher.add()
    (folder / "Mini Terminal.app/Contents/.DS_Store").touch()
    launcher.remove()
    assert list(folder.iterdir()) == []


def test_updating_does_not_change_a_script_that_is_running(folder, tmp_path, monkeypatch):
    """The user can click Update in a setup page that the old script itself started."""
    launcher.add()
    with open(folder / "Mini Terminal Setup.app" / launcher.RUN, "rb") as running:
        old = running.read()
        project(tmp_path / "new", monkeypatch)
        launcher.add()
        running.seek(0)
        assert running.read() == old


def test_sudo_is_refused(folder, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    for act in (launcher.add, launcher.remove):
        with pytest.raises(launcher.Problem, match="without sudo"):
            act()
    assert not folder.exists()


# ---- the setup page ----
@pytest.fixture
def url():
    server, url = setup_page.make_server([])
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield url
    server.shutdown()
    server.server_close()


def card(html):
    found = re.search(r'<section id="apps".*?</section>', html, re.S)[0]
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", found)).split())


def post(url, kind):
    return httpx.post(url, data={"kind": kind}, follow_redirects=True, timeout=10).text


def test_the_page_adds_nothing_until_the_button_is_clicked(url, home):
    text = card(httpx.get(url).text)
    assert all(words in text for words in ("Add Mini Terminal to Applications", "Mini Terminal Setup", "home folder"))
    assert "Remove" not in text and list(home.iterdir()) == []


def test_the_buttons_add_and_remove(url, folder):
    html = post(url, "add_apps")
    assert "✓ Added" in card(html) and "Remove from Applications" in card(html)
    assert launcher.state() == "added" and "mt setup</b>" not in html
    shutil.rmtree(folder / "Mini Terminal.app")  # dragged to the Trash
    assert "Needs an update" in card(httpx.get(url).text)
    assert "✓ Added" in card(post(url, "add_apps"))
    assert "were removed" in card(post(url, "remove_apps")) and list(folder.iterdir()) == []
    assert "mt setup</b> and press Return" in httpx.get(url).text


def test_a_refusal_is_shown_on_the_card(url, folder):
    folder.mkdir()
    (folder / "Mini Terminal.app").touch()
    text = card(post(url, "add_apps"))
    assert "Something else called Mini Terminal" in text and "✓" not in text


def test_an_app_that_was_left_alone_is_not_reported_as_removed(url, folder):
    post(url, "add_apps")
    (folder / "Mini Terminal.app/Contents/notes.txt").write_text("mine")
    text = card(post(url, "remove_apps"))
    assert "Mini Terminal wasn't removed" in text and "were removed" not in text
    assert [p.name for p in folder.iterdir()] == ["Mini Terminal.app"]


def test_a_double_click_adds_them_once(url, folder):
    said = []
    threads = [threading.Thread(target=lambda: said.append(card(post(url, "add_apps")))) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(said) == 6 and all("✓ Added" in s for s in said) and len(list(folder.iterdir())) == 2


@pytest.mark.parametrize("added, start", [(True, "open <b>Mini Terminal</b>"), (False, "mt</b> and press Return")])
def test_the_last_page_says_how_to_start(added, start):
    if added:
        launcher.add()
    assert start in setup_page.Setup([]).goodbye()
