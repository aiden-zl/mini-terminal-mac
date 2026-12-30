"""The setup page for someone who never types a command: disconnecting, a missing password, a damaged settings file.
Everything is in temporary folders, with a dict for the Keychain."""
import json
import os
import re
import sys
import threading
import time
from html import unescape
from pathlib import Path

import httpx
import keyring
import pytest
from keyring.errors import KeyringError, PasswordDeleteError

from mini_terminal import browser, cal, cli, config, launcher, mail, setup_page

LINK = "https://calendar.example.com/private-TOKEN/basic.ics"
SETTINGS = {"city": {"name": "Testville", "lat": 1, "lon": 2}, "extra": "kept",
            "accounts": [{"label": "home", "email": "Ann@example.com"}, {"label": "work", "email": "bob@example.com"}],
            "calendars": [{"label": "School"}, {"label": "school"}]}
VAULT = {"gmail:Ann@example.com": "a", "gmail:bob@example.com": "b", "calendar:School": LINK, "calendar:school": LINK}
DAMAGED = ["{", "", "[]", '{"accounts": [{"email": 5}]}', "\x00", "[" * 200_000]


@pytest.fixture(autouse=True)
def vault(monkeypatch, tmp_path):
    def blocked(*args, **kwargs):
        raise AssertionError("a test tried to use something real")
    saved = {}

    def delete(service, name):
        if name not in saved:
            raise PasswordDeleteError("not found")
        del saved[name]
    monkeypatch.setenv("MINI_TERMINAL_HOME", str(tmp_path / "settings"))
    (tmp_path / "settings").mkdir()
    monkeypatch.setattr(keyring, "get_password", lambda s, n: saved.get(n))
    monkeypatch.setattr(keyring, "set_password", lambda s, n, v: saved.__setitem__(n, v))
    monkeypatch.setattr(keyring, "delete_password", delete)
    for module, name in ((mail, "check_login"), (cal, "fetch"), (browser, "login"), (setup_page.webbrowser, "open")):
        monkeypatch.setattr(module, name, blocked)
    return saved


@pytest.fixture
def connected(vault):
    config.save(SETTINGS)
    vault.update(VAULT)
    for site in browser.SITES:
        (browser.profile(site) / "Default").mkdir(parents=True)
        (browser.profile(site) / "Local State").touch()


@pytest.fixture
def unhurried(monkeypatch):
    monkeypatch.setattr(setup_page, "READ_FIRST", 0)


@pytest.fixture
def url():
    server, link = setup_page.make_server([])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield link
    server.shutdown()
    server.server_close()


def everything(vault):
    folder = config.path().parent
    return dict(vault), config.path().read_bytes(), sorted(str(p) for p in folder.rglob("*") if p.name != "config.lock")


def post(url, /, **form):
    return httpx.post(url, data=form, follow_redirects=True, timeout=10).text


def words(html):
    html = re.sub(r"<style.*?</style>|<script.*?</script>|<p id=\"gone\".*?</p>", "", html, flags=re.S)
    return " ".join(unescape(re.sub("<[^>]+>", " ", html)).split())


def card(html, name):
    return words(re.search(rf'<section[^>]* id="{re.escape(name)}".*?</section>', html, re.S)[0])


def button(html, what):
    """The hidden value sent by one Disconnect button."""
    for form in re.findall(r"<form.*?</form>", html, re.S):
        if f'aria-label="Disconnect {what}"' in form:
            return re.search(r'name="item" value="(\w+)"', form)[1]
    raise AssertionError(f"no Disconnect button for {what}")


def ask(url, what):
    """Click Disconnect. Returns the page with the question, and the token its yes button sends."""
    html = post(url, kind="ask", item=button(httpx.get(url).text, what))
    return html, re.search(r'name="token" value="([^"]+)"', html)[1]


# ---- disconnecting ----
@pytest.mark.parametrize("what, gone, left", [
    ("Ann@example.com", "gmail:Ann@example.com", "gmail-new"), ("School", "calendar:School", "calendar"),
    ("school", "calendar:school", "calendar")])
def test_disconnecting_removes_only_what_was_named(url, connected, vault, unhurried, what, gone, left):
    html, token = ask(url, what)
    assert f"Disconnect {what}?" in words(html) and vault == VAULT  # so far only a question
    html = post(url, kind="disconnect", token=token)
    assert f"Disconnected {what}." in card(html, left)
    assert vault == {k: v for k, v in VAULT.items() if k != gone}
    section, key = config.KINDS[gone.split(":")[0]]
    assert config.load() == {**SETTINGS, section: [x for x in SETTINGS[section] if x[key] != what]}
    assert all((browser.profile(s) / "Default").exists() for s in browser.SITES)


def test_disconnecting_says_what_is_left_to_do_at_google(url, connected, unhurried):
    html = post(url, kind="disconnect", token=ask(url, "Ann@example.com")[1])
    assert 'href="https://myaccount.google.com/apppasswords"' in re.search(r'<p class="note good".*?</p>', html, re.S)[0]


def test_disconnecting_a_site_removes_only_its_own_sign_in(url, connected, vault, unhurried):
    before = config.path().read_bytes()
    html, token = ask(url, "Discord")
    assert "normal Chrome aren't touched" in card(html, "discord") and browser.profile("discord").exists()
    html = post(url, kind="disconnect", token=token)
    assert "Disconnected Discord" in card(html, "discord") and "Not connected" in card(html, "discord")
    assert not browser.profile("discord").exists() and (browser.profile("instagram") / "Default").exists()
    assert vault == VAULT and config.path().read_bytes() == before


def test_one_click_or_a_double_click_on_disconnect_removes_nothing(url, connected, vault, monkeypatch):
    monkeypatch.setattr(setup_page, "READ_FIRST", 10 ** 6)
    before = everything(vault)
    _, token = ask(url, "Ann@example.com")
    html = post(url, kind="disconnect", token=token)  # the second click landed on the yes button
    assert "very quick" in words(html) and "Yes, disconnect" in words(html)
    assert everything(vault) == before
    monkeypatch.setattr(setup_page, "READ_FIRST", 0)
    assert "Disconnected Ann@example.com" in words(post(url, kind="disconnect", token=token))


def test_the_wait_starts_when_the_question_is_shown_not_when_it_is_asked(connected, vault, unhurried):
    setup = setup_page.Setup([])
    setup.submit({"kind": "ask", "item": setup.id("gmail", "Ann@example.com")})
    yes = {"kind": "disconnect", "token": setup.question["token"]}
    setup.submit(yes)
    assert vault == VAULT  # the page with the question may still be loading
    setup.page()
    setup.submit(yes)
    assert "gmail:Ann@example.com" not in vault


def test_a_double_click_on_yes_still_says_it_worked(url, connected, unhurried):
    _, token = ask(url, "Ann@example.com")
    post(url, kind="disconnect", token=token)
    text = words(post(url, kind="disconnect", token=token))
    assert "Disconnected Ann@example.com" in text and "nothing was removed" not in text


def test_a_yes_without_its_own_question_removes_nothing(url, connected, vault, unhurried):
    before = everything(vault)
    for form in ({}, {"token": ""}, {"token": "x"}, {"item": button(httpx.get(url).text, "School")}):
        assert "nothing was removed" in words(post(url, kind="disconnect", **form))
    _, old = ask(url, "Ann@example.com")
    _, new = ask(url, "School")  # in another tab, say
    assert "nothing was removed" in words(post(url, kind="disconnect", token=old)) and everything(vault) == before
    assert "nothing was removed" in words(post(url, kind="disconnect", token="")) and everything(vault) == before
    post(url, kind="disconnect", token=new)
    assert "calendar:School" not in vault and "gmail:Ann@example.com" in vault


@pytest.mark.parametrize("other", [{"kind": "keep"}, {"kind": "city", "city": ""}, {"kind": "gmail"}, {"kind": "nope"}])
def test_doing_anything_else_withdraws_the_question(url, connected, vault, unhurried, other):
    before = everything(vault)
    _, token = ask(url, "Ann@example.com")
    assert "Yes, disconnect" not in words(post(url, **other))
    assert "nothing was removed" in words(post(url, kind="disconnect", token=token))
    assert everything(vault) == before


def test_another_page_or_a_plain_link_can_neither_ask_nor_remove(url, connected, vault, unhurried):
    before, item = everything(vault), button(httpx.get(url).text, "Ann@example.com")
    evil = {"Origin": "https://evil.example"}
    assert httpx.post(url, data={"kind": "ask", "item": item}, headers=evil).status_code == 404
    assert "Yes, disconnect" not in httpx.get(url).text
    _, token = ask(url, "Ann@example.com")
    yes = {"kind": "disconnect", "token": token}
    for link, headers in ((url, evil), (url, {"Origin": "null"}), (url, {"Host": "evil.example"}), (url + "x", {})):
        assert httpx.post(link, data=yes, headers=headers).status_code == 404
    assert httpx.get(url, params=yes).status_code == 404 and "Yes, disconnect" in httpx.get(url).text
    assert everything(vault) == before


def test_a_link_saved_as_a_calendars_name_is_never_on_the_page_but_can_be_removed(url, vault, unhurried):
    config.save({"calendars": [{"label": LINK}]})  # and its secret is missing, which fills in the name otherwise
    html, token = ask(url, "(name hidden, it looks like a link)")
    assert "TOKEN" not in html and "Not finished" in card(html, "calendar")
    html = post(url, kind="disconnect", token=token)
    assert "TOKEN" not in html and not config.load()["calendars"]


def test_a_refusing_keychain_leaves_the_account_listed(url, connected, vault, monkeypatch, unhurried):
    def refuse(*args):
        raise KeyringError("secret detail")
    before = everything(vault)
    _, token = ask(url, "Ann@example.com")
    monkeypatch.setattr(keyring, "delete_password", refuse)
    html = post(url, kind="disconnect", token=token)
    assert "isn't finished" in card(html, "gmail-ann@example.com") and "secret detail" not in html
    assert everything(vault) == before and button(html, "Ann@example.com")


@pytest.mark.parametrize("trouble", ["open window", "link", "link above"])
def test_a_sign_in_that_is_open_or_somewhere_else_is_left_alone(url, connected, monkeypatch, tmp_path, unhurried, trouble):
    _, token = ask(url, "Discord")
    folder = browser.profile("discord")
    if trouble == "open window":
        monkeypatch.setattr(browser, "in_use", lambda folder: True)
    else:
        moved = folder if trouble == "link" else folder.parent
        moved.rename(tmp_path / "elsewhere")
        moved.symlink_to(tmp_path / "elsewhere")
    html = post(url, kind="disconnect", token=token)
    assert "othing was removed" in words(html) and (folder / "Default").exists()


def test_a_window_opened_here_blocks_removal_before_chrome_marks_its_folder(connected, unhurried):
    setup = setup_page.Setup([])
    setup.submit({"kind": "ask", "item": setup.id("discord", "discord")})
    setup.page()
    setup.windows["discord"] = "open"
    setup.submit({"kind": "disconnect", "token": setup.question["token"]})
    assert "Nothing was removed" in setup.notes["discord"][1] and (browser.profile("discord") / "Default").exists()


# ---- connected, but without a password ----
def test_a_missing_password_or_link_is_said_and_can_be_put_right(url, connected, vault, monkeypatch):
    del vault["gmail:Ann@example.com"], vault["calendar:School"]
    html = httpx.get(url).text
    ann, bob, calendars = (card(html, c) for c in ("gmail-ann@example.com", "gmail-bob@example.com", "calendar"))
    assert "Not finished" in ann and "✓" not in ann and "app password for this account isn't on this Mac" in ann
    assert "✓ Connected" in bob and "isn't on this Mac" not in bob
    assert "Not finished" in calendars and "✓" not in calendars and calendars.count("isn't on this Mac") == 1
    assert 'value="School"' in html
    monkeypatch.setattr(mail, "check_login", lambda *a: None)
    html = post(url, kind="gmail", section="gmail-ann@example.com", email="Ann@example.com", password="a" * 16)
    assert "✓ Connected" in card(html, "gmail-ann@example.com") and vault["gmail:Ann@example.com"] == "a" * 16


def test_a_keychain_that_refuses_is_not_called_a_missing_password(url, connected, monkeypatch):
    def refuse(*args):
        raise KeyringError("secret detail")
    monkeypatch.setattr(keyring, "get_password", refuse)
    html = httpx.get(url).text
    text = card(html, "gmail-ann@example.com")
    assert "Couldn't check" in text and "isn't on this Mac" not in text and "✓" not in text and "secret detail" not in html


def test_the_page_opens_while_the_keychain_waits_for_an_answer(url, connected, monkeypatch):
    answered, asked = threading.Event(), []
    monkeypatch.setattr(keyring, "get_password", lambda s, n: (asked.append(n), answered.wait(20), "x")[2])
    try:
        for _ in range(2):  # a reload doesn't ask a second time
            assert "Couldn't check" in card(httpx.get(url, timeout=4).text, "gmail-ann@example.com")
        assert len(asked) == 1
    finally:
        answered.set()
    end = time.monotonic() + 5
    while "✓ Connected" not in card(httpx.get(url).text, "gmail-ann@example.com"):
        assert time.monotonic() < end


def test_the_page_asking_itself_for_news_never_asks_the_keychain(url, connected, monkeypatch):
    asked = []
    monkeypatch.setattr(keyring, "get_password", lambda s, n: asked.append(n))
    httpx.get(url, headers={"Sec-Fetch-Mode": "same-origin"})
    assert not asked
    httpx.get(url, headers={"Sec-Fetch-Mode": "navigate"})
    assert asked


def test_an_account_being_saved_right_now_is_not_called_unfinished(connected, vault):
    """The setting is saved before its password, so another window can look in between."""
    del vault["gmail:Ann@example.com"]
    with config.changing():
        seen = []
        looking = threading.Thread(target=lambda: seen.append(config.has_secret("gmail", "Ann@example.com")))
        looking.start()
        time.sleep(0.2)
        assert not seen
        vault["gmail:Ann@example.com"] = "a"
    looking.join(5)
    assert seen == [True]


# ---- a damaged settings file ----
@pytest.mark.parametrize("content", DAMAGED)
def test_a_damaged_file_is_kept_and_nothing_happens_without_a_click(url, vault, content):
    vault.update(VAULT)
    config.path().write_text(content)
    before = everything(vault)
    text = words(httpx.get(url).text)
    assert "settings file is damaged" in text and str(config.path()) in text and "Done" in text
    for kind in ("city", "ask", "disconnect", "keep", "nope", "gmail", "calendar"):
        post(url, kind=kind, city="x")
    assert everything(vault) == before
    text = words(post(url, kind="fresh"))
    aside, = config.path().parent.glob("config-damaged-*.json")
    assert aside.read_text() == content and str(aside) in text and "Connect only what you want" in text
    assert not config.path().exists() and vault == VAULT


def test_damaged_files_never_replace_each_other(url):
    for content in DAMAGED[:4]:
        config.path().write_text(content)
        post(url, kind="fresh")
    assert sorted(p.read_text() for p in config.path().parent.glob("config-damaged-*.json")) == sorted(DAMAGED[:4])


def test_starting_fresh_leaves_a_good_file_alone(url, connected, vault):
    before = everything(vault)
    assert "can be read again, so nothing was changed" in words(post(url, kind="fresh"))  # from an old tab
    assert everything(vault) == before


def test_starting_fresh_waits_for_another_window(monkeypatch):
    config.path().write_text("{")
    with config.changing():
        done = threading.Thread(target=config.start_fresh)
        done.start()
        time.sleep(0.2)
        assert config.path().exists()
        config.save(SETTINGS)  # the other window puts it right
    done.join(5)
    assert config.load() == SETTINGS and not list(config.path().parent.glob("config-damaged-*"))


@pytest.mark.parametrize("why", ["damaged", "other"])
def test_an_error_page_can_be_closed(why, monkeypatch):
    if why == "damaged":
        config.path().write_text("{")
    else:
        config.path().mkdir()
    server, link = setup_page.make_server([])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert "<button>Done</button>" in httpx.get(link).text
        assert "Setup is closed" in post(link, kind="done")
        thread.join(5)
        assert not thread.is_alive()
    finally:
        server.shutdown()
        server.server_close()


def test_no_test_can_reach_the_real_keychain():
    assert type(keyring.get_keyring()).__module__ == "keyring.backends.fail"
    assert os.environ["PYTHON_KEYRING_BACKEND"] == "keyring.backends.fail.Keyring"  # for programs that tests start


# ---- what to type ----
@pytest.mark.parametrize("found", ["nothing", "ours", "another", "only in this window"])
def test_mt_is_only_advised_where_it_works(tmp_path, monkeypatch, capsys, found):
    own, folder = tmp_path / "my app" / ".venv" / "bin", tmp_path / "bin"
    own.mkdir(parents=True)
    folder.mkdir()
    (own.parent / "pyvenv.cfg").touch()
    for program in (own / "mt", folder / "other"):
        program.write_text("#!/bin/sh\n")
        program.chmod(0o755)
    if found in ("ours", "another"):
        (folder / "mt").symlink_to(own / "mt" if found == "ours" else folder / "other")
    monkeypatch.setattr(sys, "executable", str(own / "python"))
    monkeypatch.setenv("PATH", os.pathsep.join([str(own)] * (found == "only in this window") + [str(folder)]))
    expected = "mt setup" if found == "ours" else f"'{own / 'mt'}' setup"
    assert config.command("setup") == expected
    assert unescape(setup_page._how("Mini Terminal Setup", "setup")) == f"open Terminal, paste <b>{expected}</b> and press Return"
    cli.usage("x")
    assert ("doesn't work in Terminal yet" in capsys.readouterr().out) is (found != "ours")


# ---- in real Chrome, headless ----
def test_disconnecting_and_starting_fresh_with_a_mouse(url, connected, vault, monkeypatch):
    monkeypatch.setattr(setup_page, "READ_FIRST", 10 ** 6)
    from playwright.sync_api import sync_playwright
    if not browser.CHROME.exists():
        pytest.skip("Google Chrome isn't installed")
    problems = []
    with sync_playwright() as p:
        chrome = p.chromium.launch(channel="chrome")
        page = chrome.new_page(viewport={"width": 390, "height": 800})
        page.route(lambda u: not u.startswith(("http://127.0.0.1:", "data:")), lambda route: route.abort())
        page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: problems.append(str(e)))
        page.goto(url)
        for name in ("Disconnect Ann@example.com", "Disconnect School", "Disconnect Discord"):
            button = page.get_by_role("button", name=name, exact=True)
            button.scroll_into_view_if_needed()
            box = button.bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            page.mouse.click(x, y, click_count=2, delay=5)
            page.wait_for_selector(".ask", timeout=5000)
            page.mouse.click(x, y)
            page.mouse.click(x, y)
        assert vault == VAULT and browser.profile("discord").exists()
        page.goto(url)
        page.get_by_role("button", name="Disconnect Ann@example.com", exact=True).click()
        page.wait_for_selector(".ask")
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
        monkeypatch.setattr(setup_page, "READ_FIRST", 0)
        page.click("text=Yes, disconnect")
        page.wait_for_selector("text=Disconnected Ann@example.com")
        assert "gmail:Ann@example.com" not in vault
        config.path().write_text("{")
        page.goto("about:blank")
        page.goto(url)
        page.click("text=start fresh >> nth=-1")
        page.wait_for_selector("text=You can start fresh. The damaged")
        chrome.close()
    assert problems == [] and json.loads(json.dumps(vault)) == {k: v for k, v in VAULT.items() if "Ann" not in k}
    assert launcher.state() == "none" and Path(config.path()).exists() is False
