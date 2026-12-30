"""Review of setup, disconnecting and starting (review 7). All ten problems are fixed now.

Everything is in temporary folders, with a dict for the Keychain and stand-ins for Google and for the sign-in window.
"""
import getpass
import shlex
import sys
import threading
import time

import keyring
import pytest
from test_newcomer import (LINK, VAULT, ask, card, connected, post, unhurried, url, vault,  # noqa: F401  (fixtures)
                           words)

from mini_terminal import browser, cal, cli, config, mail, setup_page
from mini_terminal.text import shown

ANN = "Ann@example.com"


class Held:
    """A stand-in that waits until the test lets it go."""

    def __init__(self):
        self.reached, self.go = threading.Event(), threading.Event()

    def __call__(self, *args):
        self.reached.set()
        assert self.go.wait(20)


def asked(setup, kind, name):
    """Click Disconnect. Returns the form its yes button sends."""
    setup.submit({"kind": "ask", "item": setup.id(kind, name)})
    return {"kind": "disconnect", "token": setup.question["token"]}


# ---- 1: a double click opens a site ----
# 1: the second click lands on the sign-in button of the new page
@pytest.mark.parametrize("size, clicked, across, down", [
    ((390, 600), "Disconnect", .5, .5), ((1200, 800), "Yes, disconnect", .12, .5), ((1440, 820), "No, keep it", .5, .2)])
def test_a_double_click_never_opens_a_sign_in(url, connected, monkeypatch, size, clicked, across, down):
    from playwright.sync_api import sync_playwright
    if not browser.CHROME.exists():
        pytest.skip("Google Chrome isn't installed")
    opened = []
    monkeypatch.setattr(browser, "login", opened.append)
    with sync_playwright() as p:
        chrome = p.chromium.launch(channel="chrome")
        page = chrome.new_page(viewport={"width": size[0], "height": size[1]})
        page.route(lambda u: not u.startswith(("http://127.0.0.1:", "data:")), lambda route: route.abort())
        page.goto(url)
        button = page.get_by_role("button", name="Disconnect Instagram", exact=True)
        if clicked != "Disconnect":
            button.click()
            page.wait_for_selector(".ask")
            page.wait_for_timeout(1100)  # reading the question
            button = page.get_by_role("button", name=clicked, exact=True)
        button.scroll_into_view_if_needed()
        box = button.bounding_box()
        spot = box["x"] + box["width"] * across, box["y"] + box["height"] * down
        with page.expect_navigation():
            page.mouse.click(*spot)
        page.mouse.click(*spot)
        page.wait_for_timeout(500)
        chrome.close()
    assert opened == []


# ---- 2: a password check that is still running ----
# 2: the check finishes later and connects the account again
@pytest.mark.parametrize("kind", ["gmail", "calendar"])
def test_an_account_said_to_be_disconnected_stays_so(connected, vault, monkeypatch, unhurried, kind):
    setup, google = setup_page.Setup([]), Held()
    monkeypatch.setattr(mail, "check_login", google)
    monkeypatch.setattr(cal, "fetch", google)
    name = ANN if kind == "gmail" else "School"
    late = "z" * 16 if kind == "gmail" else LINK + "?late"
    form = {"kind": kind, "section": f"gmail-{ANN.lower()}", "email": ANN, "password": late, "label": "School", "url": late}
    connecting = threading.Thread(target=setup.submit, args=(form,))
    connecting.start()
    assert google.reached.wait(10)
    yes = asked(setup, kind, name)
    setup.page()
    setup.submit(yes)
    said = f"Disconnected {name}" in words(setup.page())
    google.go.set()
    connecting.join(10)
    assert not (said and late in vault.values())  # for the calendar, it even replaces the link of "school"


# ---- 3: Done while something is being disconnected ----
# 3: the last page doesn't mention it
def test_done_says_that_disconnecting_was_not_finished(connected, monkeypatch, unhurried):
    setup, keychain = setup_page.Setup([]), Held()
    monkeypatch.setattr(keyring, "delete_password", keychain)  # the Mac is asking the user about the Keychain
    yes = asked(setup, "gmail", ANN)
    setup.page()
    removing = threading.Thread(target=setup.submit, args=(yes,))
    removing.start()
    assert keychain.reached.wait(10)
    text = words(setup.goodbye())
    keychain.go.set()
    removing.join(10)
    assert ANN in text


# ---- 4: the second to read the question ----
# 4: the page's own refresh starts the second before the user sees the question
def test_only_a_page_the_user_sees_starts_the_time_to_read(connected, vault, monkeypatch):
    now = [100.0]
    setup = setup_page.Setup([])
    setup.windows["discord"] = "open"  # so an open page asks for news every two seconds
    yes = asked(setup, "gmail", ANN)
    with monkeypatch.context() as m:
        m.setattr(setup_page.time, "monotonic", lambda: now[0])
        setup.page(look=False)  # the old page's script, while the new page waits for the Keychain
        now[0] += 1.05
        setup.look = lambda: None
        setup.page()
        setup.submit(yes)  # at once
    assert vault == VAULT


# ---- 5: settings that can't be opened ----
# 5: a page of Python instead of a sentence
@pytest.mark.parametrize("command", [["status"], ["disconnect", "gmail", ANN]])
def test_settings_that_cannot_be_opened_are_explained_in_terminal(connected, monkeypatch, command):
    monkeypatch.setattr(sys, "argv", ["mt", *command])
    config.path().chmod(0)  # as after running mt once with sudo
    try:
        cli.main()
        error = None
    except SystemExit as e:
        error = str(e)
    except OSError as e:
        error = e
    finally:
        config.path().chmod(0o600)
    assert isinstance(error, str) and str(config.path()) in error


# ---- 6: calendar names from Terminal ----
def add_calendar(monkeypatch, name):
    monkeypatch.setattr("builtins.input", lambda *a: name)
    monkeypatch.setattr(getpass, "getpass", lambda *a: LINK)
    monkeypatch.setattr(cal, "fetch", lambda link: b"")
    cli.add_calendar()


# 6: the name on the screen isn't the name that was saved
@pytest.mark.parametrize("name", ["my\u00a0calendar", "my  calendar"])  # Option+Space, and two spaces
def test_a_calendar_can_be_disconnected_by_the_name_it_is_shown_with(vault, monkeypatch, name):
    add_calendar(monkeypatch, name)
    monkeypatch.setattr("builtins.input", lambda *a: "y")
    try:
        cli.disconnect(["calendar", *shown(name).split()])
    except SystemExit:
        pass
    assert vault == {} and config.load()["calendars"] == []


# 6: Terminal saves longer names than the setup page takes back
def test_a_long_name_saved_in_terminal_can_be_finished_on_the_page(vault, monkeypatch):
    name = "Everything the family has planned this year"
    try:
        add_calendar(monkeypatch, name)
    except SystemExit:
        return  # refusing it there is fine too
    vault.clear()
    setup = setup_page.Setup([])
    assert "with the same name" in words(setup.page())
    setup.submit({"kind": "calendar", "label": name, "url": LINK})
    assert vault == {f"calendar:{name}": LINK}


# 7: the name isn't quoted
@pytest.mark.parametrize("name", ["Mom's", "Work & home"])
def test_the_command_that_removes_a_half_saved_calendar_can_be_pasted(vault, monkeypatch, name):
    def refuse(*args):
        raise RuntimeError
    monkeypatch.setattr(keyring, "set_password", refuse)
    monkeypatch.setattr(keyring, "delete_password", refuse)
    with pytest.raises(RuntimeError) as e:
        config.connect("calendar", {"label": name}, LINK)
    pasted = str(e.value).split("remove it with: ")[1]
    assert pasted.endswith(f" disconnect calendar {shlex.quote(name)}")


# ---- 8: a sign-in that is only partly removed ----
# 8: it is called not connected as soon as one file is gone
def test_a_partly_removed_sign_in_is_not_called_not_connected(connected):
    folder = browser.profile("discord")
    (folder / "Default" / "Cookies").touch()
    (folder / "Local State").unlink()  # Terminal was closed partway through removing
    assert "Not connected" not in card(setup_page.Setup([]).page(), "discord")


# ---- 9: a settings file that can be read but not shown ----
# 9: it isn't seen as damaged, so the page can't be sent
def test_half_a_character_in_the_settings_counts_as_damage(vault):
    config.path().write_text(r'{"accounts": [{"label": "\ud83d", "email": "ann@example.com"}]}')
    try:
        config.load()
        damaged = False
    except config.Damaged:
        damaged = True
    assert damaged


# ---- 10: what the page promises about starting fresh ----
# 10: an old password under other capitals stays, though the page says it is replaced
def test_connecting_again_after_starting_fresh_replaces_the_old_password(vault):
    vault["gmail:Ann@Example.com"] = "old"
    config.path().write_text("{")
    page = words(setup_page.Setup([]).page())
    config.start_fresh()
    config.connect("gmail", {"label": "ann", "email": "ann@example.com"}, "new")
    assert "old" not in vault.values() or "capitals" in page


# ---- found sound ----
def test_two_setup_pages_never_answer_each_others_question(connected, vault, unhurried):
    one, two = setup_page.Setup([]), setup_page.Setup([])
    yes = asked(one, "gmail", ANN)
    asked(two, "gmail", ANN)
    one.page(), two.page()
    two.submit(yes)
    assert vault == VAULT
    one.submit(yes)
    assert "gmail:Ann@example.com" not in vault


def test_a_stale_yes_never_removes_an_account_connected_again(connected, vault, monkeypatch, unhurried):
    monkeypatch.setattr(mail, "check_login", lambda *a: None)
    setup = setup_page.Setup([])
    yes = asked(setup, "gmail", ANN)
    setup.page()
    setup.submit(yes)
    setup.submit({"kind": "gmail", "section": "gmail-new", "email": ANN, "password": "b" * 16})
    setup.submit(yes)  # the same question from the Back button or another tab
    assert vault[f"gmail:{ANN}"] == "b" * 16


@pytest.mark.parametrize("kind", ["gmail", "calendar"])
def test_no_secret_reaches_the_page_or_terminal_whatever_fails(connected, vault, monkeypatch, capfd, kind):
    secret = "abcdefghijklmnop" if kind == "gmail" else "https://calendar.example.com/private-HIDDEN/basic.ics"

    def leak(*args):
        raise RuntimeError(f"failed with {secret}")
    form = {"kind": kind, "section": "gmail-new", "email": "new@example.com", "password": secret, "label": "new", "url": secret}
    check = (mail, "check_login") if kind == "gmail" else (cal, "fetch")
    for module, name in (check, (keyring, "set_password"), (config, "save"), (config, "changing")):
        with monkeypatch.context() as m:
            m.setattr(mail, "check_login", lambda *a: None)
            m.setattr(cal, "fetch", lambda *a: b"")
            m.setattr(module, name, leak)
            setup = setup_page.Setup([])
            place = setup.submit(form)
            assert setup.notes[place][0] is False
            assert secret not in setup.page(look=False) + setup.goodbye() + place
    assert secret not in "".join(capfd.readouterr())
