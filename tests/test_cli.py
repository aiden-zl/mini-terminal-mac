"""mt install, status and disconnect. Everything happens in temporary folders with a fake Keychain."""
import os
import subprocess
import sys
from pathlib import Path

import keyring
import pytest
from keyring.errors import KeyringError, PasswordDeleteError

from mini_terminal import browser, check, cli, config

SECRET = "abcdefghijklmnop"
LINK = "https://calendar.google.com/calendar/ical/me/private-TOKEN/basic.ics"
REAL_LAUNCHER = Path(sys.executable).parent / "mt"


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    saved = {}

    def delete(service, name):
        if name not in saved:
            raise PasswordDeleteError("not found")
        del saved[name]
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setenv("MINI_TERMINAL_HOME", str(tmp_path / "settings"))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    (tmp_path / "user").mkdir()
    monkeypatch.setattr(keyring, "get_password", lambda s, n: saved.get(n))
    monkeypatch.setattr(keyring, "set_password", lambda s, n, v: saved.__setitem__(n, v))
    monkeypatch.setattr(keyring, "delete_password", delete)
    return saved


@pytest.fixture
def mt(monkeypatch, capsys):
    """Run a command as typed. Returns everything the user sees. With no reply, a question fails the test."""
    def run(*args, reply=None):
        def ask(question):
            assert reply is not None, "asked a question"
            print(question)
            answer = reply() if callable(reply) else reply
            if answer is None:
                raise EOFError
            return answer
        monkeypatch.setattr("builtins.input", ask)
        monkeypatch.setattr(sys, "argv", ["mt", *args])
        end = ""
        try:
            cli.main()
        except SystemExit as e:
            end = str(e.code)
        out, err = capsys.readouterr()
        return out + err + end
    return run


@pytest.fixture
def connected(vault):
    config.save({"city": {"name": "Testville", "lat": 1, "lon": 2}, "extra": "kept",
                 "accounts": [{"label": "home", "email": "Me@example.com"},
                              {"label": "work", "email": "work@example.com"}],
                 "calendars": [{"label": "My School"}, {"label": "personal"}]})
    vault.update({"gmail:Me@example.com": SECRET, "gmail:work@example.com": SECRET,
                  "calendar:My School": LINK, "calendar:personal": LINK})


def profile(site):
    folder = browser.profile(site)
    (folder / "Default").mkdir(parents=True)
    (folder / "Default" / "Cookies").write_text("session")
    return folder


# ---- install ----
@pytest.fixture
def places(tmp_path, monkeypatch):
    """Folders on a fake PATH, and a fake copy of the app's own launcher."""
    venv = tmp_path / "my app" / ".venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").touch()
    (venv / "bin" / "mt").write_text("#!/bin/sh\necho started\n")
    (venv / "bin" / "mt").chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(venv / "bin" / "python"))

    def path(*names):
        folders = [tmp_path / n for n in names]
        for folder in folders:
            folder.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin", *map(str, folders)]))
        return folders
    path.launcher = venv / "bin" / "mt"
    return path


def test_install_links_mt_so_the_shell_finds_it(places, mt):
    tools, local = places("tools", "user/.local/bin")
    assert "Done" in mt("install")
    assert not (tools / "mt").exists() and (local / "mt").readlink() == places.launcher
    assert subprocess.run(["/bin/sh", "-c", "mt"], capture_output=True, text=True).stdout == "started\n"
    assert "already installed" in mt("install")


def test_the_real_launcher_works_through_a_link(tmp_path):
    (tmp_path / "mt").symlink_to(REAL_LAUNCHER)
    done = subprocess.run([tmp_path / "mt", "help"], capture_output=True, text=True, cwd=tmp_path)
    assert done.returncode == 0 and "mt install" in done.stdout


@pytest.mark.parametrize("kind", ["file", "link", "dangling link", "folder"])
def test_install_never_replaces_something_else(places, mt, tmp_path, kind):
    folder, later = places("user/.local/bin", "later")
    spot, theirs = folder / "mt", tmp_path / "theirs"
    if kind == "file":
        spot.write_text("theirs")
    elif kind == "folder":
        spot.mkdir()
    else:
        spot.symlink_to(theirs)
        if kind == "link":
            theirs.write_text("theirs")
    before = os.lstat(spot)
    out = mt("install")
    assert "Something else called mt" in out and str(places.launcher) in out
    assert os.lstat(spot) == before and not list(later.iterdir())


def test_install_goes_before_another_mt_so_ours_is_the_one_that_runs(places, mt):
    early, local = places("early", "user/.local/bin")
    (local / "mt").write_text("theirs")
    assert "Done" in mt("install")
    assert (early / "mt").is_symlink() and (local / "mt").read_text() == "theirs"


def test_install_skips_unsafe_folders(places, mt, tmp_path, monkeypatch):
    shared, locked, good = places("shared", "locked", "good")
    shared.chmod(0o777)
    locked.chmod(0o555)
    venv = places.launcher.parent
    monkeypatch.setenv("PATH", f"::relative:/missing:{venv}:/usr/bin:{shared}:{locked}:{good}")
    assert "Done" in mt("install")
    assert (good / "mt").is_symlink() and not list(shared.iterdir()) and not list(locked.iterdir())


def test_install_with_no_folder_gives_steps_that_work(places, mt, tmp_path):
    places()
    zshrc = tmp_path / "user" / ".zshrc"
    zshrc.write_text("alias x=y")  # no newline at the end
    out = mt("install")
    assert "Nothing was changed" in out and os.listdir(tmp_path / "user") == [".zshrc"]
    make, again = [line.strip() for line in out.splitlines() if line.startswith("  ")]
    # Do what it says, in a real shell with the temporary home.
    subprocess.run(["/bin/zsh", "-fc", make], check=True)
    assert zshrc.read_text() == 'alias x=y\nexport PATH="$HOME/.local/bin:$PATH"\n'
    found = subprocess.run(["/bin/zsh", "-c", 'source ~/.zshrc; print -r -- "$PATH"'], capture_output=True, text=True)
    assert found.stdout.startswith(str(tmp_path / "user/.local/bin:"))
    assert subprocess.run(["/bin/sh", "-c", again], capture_output=True, text=True).stdout == "started\n"


def test_install_refuses_sudo(places, mt, monkeypatch):
    folder, = places("user/.local/bin")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert "without sudo" in mt("install") and not list(folder.iterdir())


# ---- status ----
def test_status_with_nothing_connected(mt):
    out = mt("status")
    assert out.count("not connected") == 5 and "no city chosen" in out and not config.path().exists()


def test_status_never_reads_the_keychain_or_contacts_anything(connected, mt, monkeypatch):
    import socket

    def blocked(*a, **k):
        raise AssertionError("not allowed")
    monkeypatch.setattr(keyring, "get_password", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    profile("discord")
    out = mt("status")
    for text in ("Me@example.com (home)", "work@example.com", "My School", "personal", "Testville",
                 "Discord    sign-in window was used", "Instagram  not connected"):
        assert text in out


def test_status_hides_a_link_saved_as_a_name_and_control_characters(mt):
    config.save({"accounts": [{"label": "a\x1b[2J\nb", "email": "me@example.com"}], "calendars": [{"label": LINK}]})
    out = mt("status")
    assert "TOKEN" not in out and "\x1b" not in out and "a[2J b" in out


def test_a_link_typed_as_a_calendar_name_is_not_saved(mt, monkeypatch):
    monkeypatch.setattr("getpass.getpass", lambda *a: LINK)
    monkeypatch.setattr("mini_terminal.cal.fetch", lambda url: b"")
    assert "Nothing was saved" in mt("add-calendar", reply=LINK) and not config.path().exists()


def test_status_with_damaged_settings_is_a_short_message(mt):
    config.path().parent.mkdir(parents=True)
    config.path().write_text("{")
    assert "damaged" in mt("status")


# ---- disconnect an account ----
def test_disconnect_gmail_removes_only_that_account(connected, mt, vault):
    out = mt("disconnect", "gmail", "me@EXAMPLE.com", reply="y")
    assert "This removes Me@example.com" in out and "https://myaccount.google.com/apppasswords" in out
    assert SECRET not in out
    cfg = config.load()
    assert [a["email"] for a in cfg["accounts"]] == ["work@example.com"]
    assert len(cfg["calendars"]) == 2 and cfg["city"] and cfg["extra"] == "kept"
    assert sorted(vault) == ["calendar:My School", "calendar:personal", "gmail:work@example.com"]


def test_disconnect_calendar_with_a_space_in_its_name(connected, mt, vault):
    out = mt("disconnect", "calendar", "my", "school", reply="yes")
    assert "Disconnected My School" in out and "TOKEN" not in out and "apppasswords" not in out
    assert config.load()["calendars"] == [{"label": "personal"}] and "calendar:My School" not in vault


def test_calendars_that_differ_only_in_capitals_are_not_confused(mt, vault):
    config.save({"accounts": [], "calendars": [{"label": "Work"}, {"label": "work"}]})
    vault.update({"calendar:Work": LINK, "calendar:work": LINK})
    assert "Type it exactly" in mt("disconnect", "calendar", "WORK") and len(vault) == 2
    mt("disconnect", "calendar", "work", reply="y")
    assert config.load()["calendars"] == [{"label": "Work"}] and list(vault) == ["calendar:Work"]


@pytest.mark.parametrize("reply", ["", "n", "yep", None])
def test_anything_but_yes_removes_nothing(connected, mt, vault, reply):
    folder, settings, secrets = profile("discord"), config.path().read_bytes(), dict(vault)
    for args in (("gmail", "me@example.com"), ("calendar", "personal"), ("discord",)):
        out = mt("disconnect", *args, reply=(lambda: None) if reply is None else reply)
        assert "Nothing was removed" in out or "Cancelled" in out
    assert config.path().read_bytes() == settings and vault == secrets
    assert (folder / "Default" / "Cookies").exists()


@pytest.mark.parametrize("args", [(), ("gmail",), ("calendar",), ("discord", "x"), ("all",), ("../x",)])
def test_incomplete_commands_explain_themselves(connected, mt, vault, args):
    assert "mt disconnect gmail ADDRESS" in mt("disconnect", *args) and len(vault) == 4


def test_unknown_account(connected, mt, vault):
    assert "nobody@example.com isn't connected" in mt("disconnect", "gmail", "nobody@example.com")
    assert len(vault) == 4


def test_a_missing_keychain_entry_does_not_block_disconnecting(connected, mt, vault):
    del vault["gmail:Me@example.com"]
    assert "Disconnected" in mt("disconnect", "gmail", "me@example.com", reply="y")
    assert len(config.load()["accounts"]) == 1


def test_a_keychain_refusal_is_not_reported_as_done(connected, mt, vault, monkeypatch):
    def denied(*a):
        raise PasswordDeleteError("denied")
    monkeypatch.setattr(keyring, "delete_password", denied)
    out = mt("disconnect", "gmail", "me@example.com", reply="y")
    assert "isn't finished" in out and "Disconnected" not in out
    assert len(config.load()["accounts"]) == 2 and len(vault) == 4


def test_a_locked_keychain_is_not_reported_as_done(connected, mt, monkeypatch):
    def locked(*a):
        raise KeyringError("locked")
    monkeypatch.setattr(keyring, "delete_password", locked)
    assert "isn't finished" in mt("disconnect", "calendar", "personal", reply="y")
    assert len(config.load()["calendars"]) == 2


def test_disconnect_can_be_finished_after_saving_failed(connected, mt, vault, monkeypatch):
    save = config.save

    def full(cfg):
        raise OSError("disk full")
    monkeypatch.setattr(config, "save", full)
    assert "isn't finished" in mt("disconnect", "gmail", "me@example.com", reply="y")
    monkeypatch.setattr(config, "save", save)
    assert "Disconnected" in mt("disconnect", "gmail", "me@example.com", reply="y")
    assert len(config.load()["accounts"]) == 1


def test_settings_changed_while_the_question_waited_are_kept(connected, mt):
    def meanwhile():
        cfg = config.load()
        cfg["accounts"].append({"label": "new", "email": "new@example.com"})
        config.save(cfg)
        return "y"
    mt("disconnect", "gmail", "me@example.com", reply=meanwhile)
    assert [a["email"] for a in config.load()["accounts"]] == ["work@example.com", "new@example.com"]


def test_reconnecting_in_other_capitals_leaves_no_forgotten_password(connected, mt, vault, monkeypatch):
    monkeypatch.setattr("mini_terminal.mail.check_login", lambda *a: None)
    monkeypatch.setattr("getpass.getpass", lambda *a: "newpassword")
    mt("add-gmail", reply="ME@example.com")
    assert vault["gmail:Me@example.com"] == "newpassword"
    mt("disconnect", "gmail", "me@example.com", reply="y")
    assert [name for name in vault if "me@" in name.lower()] == []


# ---- disconnect a site ----
def test_disconnect_site_removes_only_its_profile(connected, mt, vault, tmp_path):
    folder, other = profile("discord"), profile("instagram")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").touch()
    (folder / "link").symlink_to(outside)
    settings = config.path().read_bytes()
    assert "Disconnected Discord" in mt("disconnect", "discord", reply="y")
    assert not folder.exists() and (other / "Default" / "Cookies").exists() and (outside / "keep").exists()
    assert config.path().read_bytes() == settings and len(vault) == 4
    assert "isn't connected" in mt("disconnect", "discord")


@pytest.mark.parametrize("level", ["site", "chrome"])
def test_a_profile_that_is_a_link_is_left_alone(mt, tmp_path, level):
    outside = tmp_path / "outside"
    (outside / "discord").mkdir(parents=True)
    (outside / "discord" / "keep").touch()
    folder = browser.profile("discord")
    if level == "chrome":
        folder.parent.parent.mkdir(parents=True)
        folder.parent.symlink_to(outside)
    else:
        folder.parent.mkdir(parents=True)
        folder.symlink_to(outside / "discord")
    assert "left it alone" in mt("disconnect", "discord")
    assert (outside / "discord" / "keep").exists()


def test_never_while_the_window_is_open_even_if_it_opens_during_the_question(mt, monkeypatch):
    folder, is_open = profile("instagram"), []
    monkeypatch.setattr(browser, "in_use", lambda f: bool(is_open))

    def opens():
        is_open.append(1)
        return "y"
    assert "window is open" in mt("disconnect", "instagram", reply=opens)
    assert "window is open" in mt("disconnect", "instagram")  # and now it doesn't even ask
    assert "open now" in mt("status")
    assert (folder / "Default" / "Cookies").exists()


def test_a_folder_that_cannot_be_removed_is_not_reported_as_done(mt):
    folder = profile("discord")
    (folder / "Default").chmod(0o500)
    try:
        out = mt("disconnect", "discord", reply="y")
    finally:
        (folder / "Default").chmod(0o700)
    assert "isn't finished" in out and "Disconnected" not in out


def test_new_commands_do_not_slow_down_help():
    code = ("import sys, mini_terminal.cli; "
            "print({'shutil', 'keyring', 'subprocess', 'mini_terminal.browser', 'mini_terminal.config'} "
            "& (set(sys.modules) - before))")
    done = subprocess.run([sys.executable, "-c", "import sys; before = set(sys.modules); " + code],
                          capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "set()"


def test_install_skips_a_folder_it_may_not_enter(places, mt, monkeypatch):
    private, good = places("private", "good")
    monkeypatch.setenv("PATH", f"{private}/bin:{good}")
    private.chmod(0)
    try:
        assert "Done" in mt("install") and (good / "mt").is_symlink()
    finally:
        private.chmod(0o700)


def test_check_runs_only_for_the_site_named(monkeypatch):
    asked = []
    monkeypatch.setattr(check, "run", asked.append)
    for args in (["check", "discord"], ["check"], ["check", "discord", "now"]):
        monkeypatch.setattr(sys, "argv", ["mt", *args])
        cli.main()
    assert asked == ["discord"]
