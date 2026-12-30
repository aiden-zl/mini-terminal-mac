import imaplib
import re
import socket
import threading
import time
import webbrowser
from html import unescape
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import keyring
import pytest

from mini_terminal import browser, cal, config, mail, setup_page, weather

REAL_LOGIN = browser.login
REAL_FIND_CITIES, REAL_FIND_CITY = weather.find_cities, weather.find_city
PASSWORD = "qwer tyui opas dfgh"
SECRET = "https://calendar.google.com/calendar/ical/me/private-abc123/basic.ics"
CITIES = [{"id": "1", "name": "Somerset, Norfolk, Massachusetts, United States", "lat": 42.2, "lon": -71.2},
          {"id": "2", "name": "Somerset, <b>Lassen</b>, California, United States", "lat": 40.3, "lon": -121.0}]


@pytest.fixture(autouse=True)
def nothing_real(tmp_path, monkeypatch):
    """No test can reach a real account, the Keychain or a browser unless it supplies a fake."""
    def refuse(name):
        def blocked(*args, **kwargs):
            pytest.fail(f"{name} was called for real")
        return blocked
    monkeypatch.setenv("MINI_TERMINAL_HOME", str(tmp_path))
    vault = {}
    monkeypatch.setattr(keyring, "get_password", lambda service, name: vault.get(name))
    monkeypatch.setattr(keyring, "delete_password", lambda service, name: vault.pop(name))
    for module, name in ((browser, "login"), (browser.subprocess, "run"), (webbrowser, "open"),
                         (config, "secret"), (config, "set_secret"), (mail, "check_login"), (cal, "fetch"),
                         (weather, "find_city"), (weather, "find_cities")):
        monkeypatch.setattr(module, name, refuse(name), raising=False)
    return vault


@pytest.fixture
def server():
    server, link = setup_page.make_server(["me@example.edu"])
    server.link = link
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    server.thread = thread
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def url(server):
    return server.link


@pytest.fixture
def saved(monkeypatch, nothing_real):
    saved = []

    def save(kind, name, value):
        saved.append((kind, name, value))
        nothing_real[f"{kind}:{name}"] = value
    monkeypatch.setattr(config, "set_secret", save)
    return saved


def post(url, /, **form):
    return httpx.post(url, data=form, follow_redirects=True, timeout=10)


def section(html, name):
    """The text of one app's card."""
    found = re.search(rf'<section[^>]* id="{re.escape(name)}".*?</section>', html, re.S)
    assert found, f"no section {name}"
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", found[0])).split())


def raises(error):
    def fake(*args):
        raise error
    return fake


def until(check):
    end = time.monotonic() + 5
    while not check():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


# ---- Gmail ----
def test_connects_gmail_without_showing_the_password(url, monkeypatch, saved):
    monkeypatch.setattr(mail, "check_login", lambda *a: None)
    r = post(url, kind="gmail", section="gmail-me@example.edu", email="me@example.edu", label="school",
             password=PASSWORD)
    assert "Connected" in section(r.text, "gmail-me@example.edu")
    assert PASSWORD not in r.text and "qwertyui" not in r.text
    assert saved == [("gmail", "me@example.edu", "qwertyuiopasdfgh")]
    assert config.load()["accounts"] == [{"label": "school", "email": "me@example.edu"}]


@pytest.mark.parametrize("error, says", [
    (imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)"), "didn't accept"),
    (imaplib.IMAP4.error(b"[ALERT] Application-specific password required: http://x"), "didn't accept"),
    (imaplib.IMAP4.abort("socket error: EOF"), "internet"),
    (OSError("[Errno 8] nodename nor servname provided"), "internet"),
    (RuntimeError("<b>qwertyuiopasdfgh</b>"), "didn't work"),
])
def test_gmail_problems_are_plain_and_save_nothing(url, monkeypatch, saved, error, says):
    monkeypatch.setattr(mail, "check_login", raises(error))
    r = post(url, kind="gmail", section="gmail-me@example.edu", email="me@example.edu", password=PASSWORD)
    text = section(r.text, "gmail-me@example.edu")
    assert says in text and "Not connected" in text
    for raw in ("AUTHENTICATIONFAILED", "[ALERT]", "Errno", "qwertyui", "b'"):
        assert raw not in r.text
    assert saved == [] and config.load()["accounts"] == []


def test_a_rejected_school_account_hears_that_the_school_may_block_it(url, monkeypatch):
    monkeypatch.setattr(mail, "check_login", raises(imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED]")))
    r = post(url, kind="gmail", section="gmail-me@example.edu", email="me@example.edu", password=PASSWORD)
    assert "school or work may block app passwords" in section(r.text, "gmail-me@example.edu")


@pytest.mark.parametrize("password", ["hunter2", "pässword-pässwor", "", PASSWORD + "q"])
def test_a_normal_password_is_never_sent_to_google(url, password):
    r = post(url, kind="gmail", section="gmail-new", email="a@gmail.com", password=password)
    assert "16 letters, like" in section(r.text, "gmail-new")
    assert not password or password not in r.text


@pytest.mark.parametrize("address", ["nope", "a@gmail.com\r\nA1 DELETE INBOX", "a b@gmail.com", "ä@gmail.com"])
def test_bad_addresses_are_refused_before_contacting_google(url, address):
    r = post(url, kind="gmail", section="gmail-new", email=address, password=PASSWORD)
    assert "full email address" in section(r.text, "gmail-new")


def test_reconnecting_with_other_capitals_keeps_one_account(url, monkeypatch, saved):
    monkeypatch.setattr(mail, "check_login", lambda *a: None)
    for address in ("Me@Example.edu", "me@example.edu"):
        r = post(url, kind="gmail", section="gmail-new", email=address, password=PASSWORD)
    assert [a["email"] for a in config.load()["accounts"]] == ["Me@Example.edu"]  # its Keychain entry has this name
    assert r.text.count('id="gmail-me@example.edu"') == 1


def test_accounts_connected_at_the_same_time_are_all_kept(url, monkeypatch, saved):
    together = threading.Barrier(8)
    monkeypatch.setattr(mail, "check_login", lambda *a: together.wait(5))
    threads = [threading.Thread(target=post, args=(url,), kwargs={
        "kind": "gmail", "section": "gmail-new", "email": f"a{i}@gmail.com", "password": PASSWORD})
        for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert {a["email"] for a in config.load()["accounts"]} == {f"a{i}@gmail.com" for i in range(8)}


def test_failing_to_save_says_so(url, monkeypatch):
    monkeypatch.setattr(mail, "check_login", lambda *a: None)
    monkeypatch.setattr(config, "set_secret", raises(RuntimeError("keychain qwertyuiopasdfgh")))
    r = post(url, kind="gmail", section="gmail-new", email="a@gmail.com", password=PASSWORD)
    assert "couldn't save" in section(r.text, "gmail-new") and "qwertyui" not in r.text


def test_a_connected_account_can_take_a_new_app_password(url, monkeypatch, saved, nothing_real):
    nothing_real["gmail:me@example.edu"] = "old"
    config.save({"city": None, "calendars": [], "accounts": [{"label": "school", "email": "me@example.edu"}]})
    monkeypatch.setattr(mail, "check_login", raises(imaplib.IMAP4.error(b"no")))
    card = "gmail-me@example.edu"
    assert "Use a new app password" in section(httpx.get(url).text, card)
    r = post(url, kind="gmail", section=card, email="me@example.edu", label="school", password=PASSWORD)
    assert "didn't accept" in section(r.text, card) and "app password you saved before" in section(r.text, card)


def test_a_saved_account_not_named_on_the_command_line_shows_its_own_problems(monkeypatch):
    config.save({"city": None, "calendars": [], "accounts": [{"label": "a", "email": "Saved@gmail.com"}]})
    server, link = setup_page.make_server([])
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        r = post(link, kind="gmail", section="gmail-saved@gmail.com", email="Saved@gmail.com", password="wrong")
    finally:
        server.shutdown()
        server.server_close()
    assert "16 letters, like" in section(r.text, "gmail-saved@gmail.com")
    assert "16 letters, like" not in section(r.text, "gmail-new")


def test_secrets_are_not_password_fields_so_the_browser_does_not_offer_to_save_them(url):
    html = httpx.get(url).text
    assert 'type="password"' not in html
    assert re.search(r'name="password"[^>]* class="secret"', html) and re.search(r'name="url"[^>]* class="secret"', html)


# ---- calendar ----
def test_calendar_steps_name_the_secret_address(url):
    text = section(httpx.get(url).text, "calendar")
    assert text.index("Integrate calendar") < text.index("Secret address in iCal format")
    assert "not the Public" in text


def test_connects_a_calendar_without_showing_its_link(url, monkeypatch, saved):
    monkeypatch.setattr(cal, "fetch", lambda link: b"")
    r = post(url, kind="calendar", section="calendar", label="personal", url=SECRET)
    assert "Connected" in section(r.text, "calendar") and "private-abc123" not in r.text
    assert saved == [("calendar", "personal", SECRET)]


@pytest.mark.parametrize("link", ["https://www.google.com/calendar/ical/me/public/basic.ics",
                                  "https://calendar.google.com/calendar/embed?src=me"])
def test_other_google_calendar_links_are_refused(url, link):
    r = post(url, kind="calendar", section="calendar", label="mine", url=link)
    text = section(r.text, "calendar")
    assert "isn't the Secret address" in text and 'value="mine"' in r.text


@pytest.mark.parametrize("error", [ValueError(f"bad port in {SECRET}"), RuntimeError(SECRET)])
def test_a_failed_calendar_never_shows_its_link(url, monkeypatch, saved, error):
    monkeypatch.setattr(cal, "fetch", raises(error))
    r = post(url, kind="calendar", section="calendar", label="personal", url=SECRET)
    assert "private-abc123" not in r.text and "didn't return a calendar" in section(r.text, "calendar")
    assert saved == []


def test_a_link_pasted_as_the_name_is_not_shown(url):
    r = post(url, kind="calendar", section="calendar", label=SECRET, url=SECRET)
    assert "private-abc123" not in r.text and "short name" in section(r.text, "calendar")


def test_the_public_address_is_refused(url):
    link = "https://calendar.google.com/calendar/ical/me/public/basic.ics"
    r = post(url, kind="calendar", section="calendar", label="personal", url=link)
    assert "isn't the Secret address" in section(r.text, "calendar")


# ---- weather ----
def test_several_matching_cities_give_a_choice(url, monkeypatch):
    monkeypatch.setattr(weather, "find_cities", lambda name: CITIES)
    r = post(url, kind="city", section="weather", city="Somerset")
    text = section(r.text, "weather")
    assert "Norfolk, Massachusetts" in text and "California" in text
    assert "<b>Lassen" not in r.text and config.load()["city"] is None
    r = post(url, kind="pick", section="weather", pick="2")
    assert config.load()["city"] == {k: CITIES[1][k] for k in ("name", "lat", "lon")}
    assert "Connected" in section(r.text, "weather") and "Norfolk" not in r.text


def test_one_matching_city_is_saved_at_once(url, monkeypatch):
    monkeypatch.setattr(weather, "find_cities", lambda name: CITIES[:1])
    post(url, kind="city", section="weather", city="Somerset")
    assert config.load()["city"]["lat"] == 42.2


def test_a_choice_that_was_not_offered_is_refused(url):
    r = post(url, kind="pick", section="weather", pick="99")
    assert "Search for your city again" in section(r.text, "weather") and config.load()["city"] is None


@pytest.mark.parametrize("fake, says", [(lambda name: [], "couldn't find"),
                                        (raises(OSError("https://x")), "internet")])
def test_city_problems_are_plain(url, monkeypatch, fake, says):
    monkeypatch.setattr(weather, "find_cities", fake)
    r = post(url, kind="city", section="weather", city="Nowhere")
    assert says in section(r.text, "weather").lower() and "https://x" not in r.text


def test_find_cities_tells_same_named_cities_apart(monkeypatch):
    asked = []

    def fake(link, params, timeout):
        asked.append(params["name"])
        return httpx.Response(200, request=httpx.Request("GET", link), json={"results": [
            {"id": 4313093, "name": "Somerset", "latitude": 38.4, "longitude": -82.6, "country_code": "US",
             "country": "United States", "admin1": "Kentucky", "admin2": "Boyd"},
            {"id": 4313094, "name": "Somerset", "latitude": 38.2, "longitude": -85.5, "country_code": "US",
             "country": "United States", "admin1": "Kentucky", "admin2": "Jefferson"},
            {"id": 3, "name": "Monaco", "latitude": 43.7, "longitude": 7.4, "country": "Monaco"}]})
    monkeypatch.setattr(httpx, "get", fake)
    found = REAL_FIND_CITIES("Somerset, Nowhere")
    assert asked == ["Somerset"]  # the service finds nothing when a state is included
    assert [c["name"] for c in found] == ["Somerset, Boyd, Kentucky, United States",
                                          "Somerset, Jefferson, Kentucky, United States", "Monaco"]
    assert found[0] == {"id": "4313093", "name": found[0]["name"], "lat": 38.4, "lon": -82.6}


def geocoder(monkeypatch, *hits):
    """A fake city service. Each hit is a place's fields."""
    base = {"name": "Somerset", "latitude": 1, "longitude": 2, "country": "United States", "country_code": "US"}
    monkeypatch.setattr(httpx, "get", lambda link, **kwargs: httpx.Response(
        200, request=httpx.Request("GET", link), json={"results": [{"id": i, **base, **h} for i, h in enumerate(hits)]}))


def test_find_cities_removes_escape_codes(monkeypatch):
    geocoder(monkeypatch, {"name": "West\x1b[31mwood\u202e", "admin1": "Ken\ntucky"})
    assert REAL_FIND_CITIES("x")[0]["name"] == "West[31mwood, Ken tucky, United States"


def test_extra_words_narrow_the_cities_as_far_as_they_can(monkeypatch):
    geocoder(monkeypatch, {"admin1": "Kentucky"}, {"admin1": "California"})
    for asked in ("Somerset, california", "Somerset, California, USA", "Somerset, CA, California"):
        assert [c["name"] for c in REAL_FIND_CITIES(asked)] == ["Somerset, California, United States"]
    assert len(REAL_FIND_CITIES("Somerset, Oz")) == 2


def test_the_city_command_never_guesses_between_similar_places(monkeypatch):
    geocoder(monkeypatch, {"admin1": "Kentucky", "population": 5000}, {"admin1": "California", "population": 1500})
    with pytest.raises(RuntimeError, match="2 places.*city Somerset, Kentucky, United States.*mt setup"):
        REAL_FIND_CITY("Somerset")
    assert REAL_FIND_CITY("Somerset, California")["name"] == "Somerset, California, United States"


def test_the_city_command_picks_a_far_bigger_city(monkeypatch):
    geocoder(monkeypatch, {"name": "Seattle", "admin1": "Elsewhere"},
             {"name": "Seattle", "admin1": "Washington", "population": 700_000})
    assert REAL_FIND_CITY("Seattle") == {"name": "Seattle, Washington, United States", "lat": 1, "lon": 2}


def test_the_city_command_accepts_a_well_known_city_and_ignores_similar_names(monkeypatch):
    geocoder(monkeypatch, {"name": "Portland", "admin1": "Oregon", "population": 650_000},
             {"name": "Portland", "admin1": "Maine", "population": 68_000},
             {"name": "Portland Heights", "admin1": "Oregon", "population": 600_000})
    assert REAL_FIND_CITY("portland")["name"] == "Portland, Oregon, United States"


# ---- Discord and Instagram ----
def test_clicking_sign_in_twice_opens_one_window(url, monkeypatch):
    opened, close = [], threading.Event()

    def login(site):
        opened.append(site)
        close.wait(5)
    monkeypatch.setattr(browser, "login", login)
    threads = [threading.Thread(target=post, args=(url,), kwargs={
        "kind": "login", "section": "discord", "site": "discord"}) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    html = httpx.get(url).text
    close.set()
    assert opened == ["discord"]
    assert "Waiting for you to finish in Chrome" in section(html, "discord")
    assert "Waiting" not in section(html, "instagram")


def test_a_closed_window_is_not_reported_as_signed_in(url, monkeypatch):
    monkeypatch.setattr(browser, "login", lambda site: None)
    post(url, kind="login", section="discord", site="discord")
    until(lambda: "Waiting" not in section(httpx.get(url).text, "discord"))
    text = section(httpx.get(url).text, "discord")
    assert "open discord" in text
    assert "✓" not in text and "Connected" not in text and "You're signed in" not in text


def test_a_sign_in_window_that_fails_to_open_says_why(url, monkeypatch):
    monkeypatch.setattr(browser, "login", raises(browser.LoginProblem("Chrome isn't installed.")))
    post(url, kind="login", section="discord", site="discord")
    until(lambda: "Chrome isn't installed." in section(httpx.get(url).text, "discord"))
    assert "Not connected" in section(httpx.get(url).text, "discord")


def test_login_refuses_when_that_profile_is_already_open(monkeypatch, tmp_path):
    monkeypatch.setattr(browser, "CHROME", tmp_path)
    monkeypatch.setattr(browser, "in_use", lambda folder: True, raising=False)
    ran = []
    monkeypatch.setattr(browser.subprocess, "run", lambda *a, **k: ran.append(a))
    with pytest.raises(RuntimeError, match="already open"):
        REAL_LOGIN("discord")
    assert ran == []


@pytest.mark.parametrize("link, running, expected", [
    (None, "", False), ("mac.local-123", "", False), ("mac.local-123", "/bin/zsh", False),
    ("mac.local-123", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", True), ("odd", "", True)])
def test_in_use_ignores_a_lock_left_by_a_crash(tmp_path, monkeypatch, link, running, expected):
    monkeypatch.setattr(browser.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=running))
    if link:
        (tmp_path / "SingletonLock").symlink_to(link)
    assert browser.in_use(tmp_path) is expected


# ---- in real Chrome, headless, with everything faked ----
@pytest.fixture
def chrome():
    from playwright.sync_api import sync_playwright
    if not browser.CHROME.exists():
        pytest.skip("Google Chrome isn't installed")
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome")
        yield b
        b.close()


def test_the_whole_page_works_in_chrome(chrome, server, url, monkeypatch, saved):
    opened, close, problems, elsewhere = [], threading.Event(), [], []

    def login(site):
        opened.append(site)
        close.wait(20)
    monkeypatch.setattr(browser, "login", login)
    monkeypatch.setattr(mail, "check_login", raises(imaplib.IMAP4.error(b"no")))
    monkeypatch.setattr(weather, "find_cities", lambda name: CITIES)
    page = chrome.new_page(viewport={"width": 390, "height": 800})
    page.route(lambda u: not u.startswith(("http://127.0.0.1:", "data:")),
               lambda route: (elsewhere.append(route.request.url), route.abort()))
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(url)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390  # nothing cut off on a phone

    page.dblclick("#discord button")
    page.wait_for_selector("#discord[data-waiting]")
    assert opened == ["discord"]
    page.fill("#weather input[name=city]", "half typed")
    close.set()
    page.wait_for_selector("#discord >> text=Check that it worked")  # with no reload
    assert page.input_value("#weather input[name=city]") == "half typed"

    page.click("#weather button")
    page.click("#weather .choice >> nth=1")
    page.wait_for_selector("#weather >> text=Connected")
    assert config.load()["city"]["lat"] == 40.3

    card = page.locator("[id='gmail-me@example.edu']")
    card.locator("[name=password]").fill(PASSWORD)
    assert card.locator("[name=password]").evaluate("e=>getComputedStyle(e).webkitTextSecurity") == "disc"
    card.locator("button").click()
    card.locator("[role=alert]").wait_for()
    assert card.evaluate("e => { const r = e.getBoundingClientRect(); return r.top < innerHeight && r.bottom > 0 }")

    page.click("footer button")
    page.wait_for_selector("text=Setup is closed")
    server.thread.join(5)
    assert not server.thread.is_alive()
    assert problems == [] and elsewhere == []


# ---- the server ----
def test_other_sites_and_wrong_links_are_refused(url):
    assert httpx.get(url).status_code == 200
    assert httpx.get(url + "x").status_code == 404
    assert httpx.get(url, headers={"Host": "evil.example"}).status_code == 404
    for origin in ("https://evil.example", "null", "http://127.0.0.1:1"):
        assert httpx.post(url, data={"kind": "city"}, headers={"Origin": origin}).status_code == 404


def test_a_burst_of_connections_is_not_refused():
    server, link = setup_page.make_server([])  # not accepting yet, so every connection has to queue
    parts, opened = urlsplit(link), []
    try:
        for _ in range(40):
            opened.append(socket.create_connection((parts.hostname, parts.port), timeout=1))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for s in opened:
            s.settimeout(5)
            s.sendall(f"GET {parts.path} HTTP/1.0\r\nHost: {parts.netloc}\r\n\r\n".encode())
        assert all(s.recv(12) == b"HTTP/1.0 200" for s in opened)
        server.shutdown()
    finally:
        [s.close() for s in opened]
        server.server_close()


def test_only_this_mac_can_connect(server):
    assert server.server_address[0] == "127.0.0.1"


@pytest.mark.parametrize("request_text", [
    "POST {path} HTTP/1.0\r\nHost: {host}\r\nContent-Length: abc\r\n\r\n",
    "POST {path} HTTP/1.0\r\nHost: {host}\r\nContent-Length: " + "9" * 5000 + "\r\n\r\n",
    "POST {path} HTTP/1.0\r\nHost: {host}\r\nContent-Length: -5\r\n\r\n",
    "POST {path} HTTP/1.0\r\nHost: {host}\r\nContent-Length: 30000\r\n\r\n",
    "POST {path} HTTP/1.0\r\nHost: {host}\r\n\r\n",
    "GET http://[ HTTP/1.0\r\nHost: {host}\r\n\r\n",
])
def test_malformed_requests_get_an_error_and_print_nothing(url, capfd, request_text):
    parts = urlsplit(url)
    with socket.create_connection((parts.hostname, parts.port), timeout=5) as s:
        s.sendall(request_text.format(path=parts.path, host=parts.netloc).encode())
        reply = s.makefile("rb").read()
    assert re.match(rb"HTTP/1.0 40[04] ", reply)
    assert capfd.readouterr().err == ""


def test_a_page_that_cannot_be_built_gives_a_plain_error(url, capfd, monkeypatch):
    monkeypatch.setattr(config, "load", raises(RuntimeError("private detail")))
    r = httpx.get(url)
    assert r.status_code == 500 and "settings file" in r.text and "private detail" not in r.text
    assert capfd.readouterr().err == ""


def test_reloading_after_submitting_cannot_resend_the_form(url):
    r = httpx.post(url, data={"kind": "calendar", "section": "calendar"})
    assert r.status_code == 303 and r.headers["location"] == urlsplit(url).path + "#calendar"


def test_results_show_only_next_to_the_form_used(url):
    html = post(url, kind="calendar", section="calendar", label="", url="").text
    html = re.sub(r'<p id="gone".*?</p>', "", html)
    assert html.count('class="note') == 1 and 'class="note' in html[html.index('id="calendar"'):]


@pytest.mark.parametrize("form", [{}, {"kind": "nope"}, {"kind": "login", "site": "evil"},
                                  {"kind": "gmail", "section": '"><script>x</script>', "email": "<i>"}])
def test_unknown_forms_do_nothing(url, form):
    r = post(url, **form)
    assert "<script>x" not in r.text and "<i>" not in r.text


def test_the_page_loads_nothing_from_elsewhere(url):
    r = httpx.get(url)
    assert not re.search(r'(src|srcset|action)="(https?:)?//|@import|url\(', r.text)
    assert "default-src 'none'" in r.headers["content-security-policy"]


def test_done_stops_the_server(server, url):
    r = post(url, kind="done")
    assert "close this tab" in r.text and "<form" not in r.text
    server.thread.join(5)
    assert not server.thread.is_alive()


def test_state_abbreviations_narrow_the_search(monkeypatch):
    geocoder(monkeypatch, {"admin1": "Kentucky"}, {"admin1": "California"})
    for typed in ("Somerset, CA", "somerset, ca, USA"):
        assert [c["name"] for c in REAL_FIND_CITIES(typed)] == ["Somerset, California, United States"]


def test_other_capitals_reuse_the_saved_keychain_entry(monkeypatch):
    config.save({"accounts": [{"label": "old", "email": "Me@Example.com"}]})
    saved = {}
    monkeypatch.setattr(config, "set_secret", lambda kind, name, value: saved.update({(kind, name): value}))
    config.connect("gmail", {"label": "new", "email": "me@example.com"}, "x")
    assert saved == {("gmail", "Me@Example.com"): "x"}
    assert config.load()["accounts"] == [{"label": "new", "email": "Me@Example.com"}]


@pytest.mark.parametrize("before, name, after", [
    (["Work"], "work", ["Work"]), (["Work", "work"], "work", ["Work", "work"]),
    (["Work", "work"], "WORK", ["work", "Work"]), ([], "work", ["work"])])
def test_every_saved_secret_still_belongs_to_a_listed_calendar(monkeypatch, before, name, after):
    config.save({"calendars": [{"label": b} for b in before]})
    secret = dict.fromkeys(before, "old")
    monkeypatch.setattr(config, "set_secret", lambda kind, label, value: secret.update({label: value}))
    config.connect("calendar", {"label": name}, "new")
    assert [c["label"] for c in config.load()["calendars"]] == after
    assert set(secret) == set(after) and list(secret.values()).count("new") == 1
