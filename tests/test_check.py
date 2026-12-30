"""`mt check` on made-up local pages, in real Chrome with a throwaway profile. Never the real sites."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from hypothesis import HealthCheck, Phase, example, given, settings
from hypothesis import strategies as st
from playwright import sync_api
from test_instagram import SharedChrome

from mini_terminal import browser, check, discord_dm, instagram
from mini_terminal.discord_dm import Discord
from mini_terminal.dm import NotSignedIn
from mini_terminal.instagram import Instagram

FIXTURES = Path(__file__).parent / "fixtures"
HTML = {site: (FIXTURES / f"{site}.html").read_text() for site in ("discord", "instagram")}
SITES = pytest.mark.parametrize("site", ["discord", "instagram"])
PRIVATE = "Zebulon Quux: my secret"
real_backend = check._backend
needs_chrome = pytest.mark.skipif(not browser.CHROME.exists(), reason="Google Chrome isn't installed")
# Reports any real click, key press, typing or scrolling, and runs CHANGE after every drawing, before
# Chrome does anything else. So the page is never seen without the change.
SPY = """<script>
for (const kind of ['click', 'mousedown', 'keydown', 'input', 'scroll', 'wheel'])
  addEventListener(kind, e => fetch('/touched', {method: 'POST', body: kind}), true);
{ const $$ = q => [...document.querySelectorAll(q)];
  const change = () => { CHANGE };
  new MutationObserver(change).observe(document, {childList: true, subtree: true});
  change(); }
</script>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        s = self.server
        if self.path == "/favicon.ico":
            return self.answer(404)
        s.visits.append(self.path)
        if s.status != 200:
            return self.answer(s.status, f"<p>{PRIVATE}")
        if s.name == "instagram" and s.mode == "signedout" and self.path.startswith("/direct/"):
            return self.answer(302, Location="/accounts/login/?next=" + "secret")
        page = HTML[s.name].replace("__MODE__", s.mode).replace("__FRIENDS__", "3")
        self.answer(200, page + SPY.replace("CHANGE", s.change))

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.server.posts.append((self.path, body))
        self.answer(200)

    def answer(self, status, body="", **headers):
        self.send_response(status)
        for name, value in {"Content-Type": "text/html; charset=utf-8", **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


class Chrome(SharedChrome):
    def launch(self, folder, **options):
        options.pop("ignore_default_args", None)  # keeps Chrome's stand-in for the Keychain
        context = super().launch(folder, **options)
        context.set_default_timeout = lambda ms: None
        return context


@pytest.fixture(scope="module")
def chrome(tmp_path_factory):
    shared = Chrome(tmp_path_factory.mktemp("check-chrome"))
    yield shared
    shared.stop()


@pytest.fixture(scope="module")
def server():
    s = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=s.serve_forever, args=(0.01,), daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Nothing here can reach a real site or profile: the command can't even make its usual backend."""
    monkeypatch.setenv("MINI_TERMINAL_HOME", str(tmp_path))
    monkeypatch.setitem(browser.SITES, "discord", "http://127.0.0.1:9/channels/@me")
    monkeypatch.setitem(browser.SITES, "instagram", "http://127.0.0.1:9/direct/inbox/")
    monkeypatch.setattr(sync_api, "sync_playwright", MagicMock(side_effect=AssertionError("Chrome was started")))
    monkeypatch.setattr(check, "_backend", MagicMock(side_effect=AssertionError("the real backend was made")))
    monkeypatch.setattr(check, "POLL", 50)


@pytest.fixture
def backend(server, chrome, tmp_path, monkeypatch):
    """Makes a backend for one version of a fixture page."""
    monkeypatch.setattr(sync_api, "sync_playwright", chrome.sync_playwright)

    def make(site, mode="", change="", status=200, timeout=1.5):
        server.name, server.mode, server.change, server.status = site, mode, change, status
        server.visits, server.posts = [], []
        browser.profile(site).mkdir(parents=True, exist_ok=True)
        assert browser.profile(site).is_relative_to(tmp_path)
        base = f"http://127.0.0.1:{server.server_port}"
        if site == "discord":
            return Discord(base, headless=True, real_keychain=False, timeout=timeout)
        return Instagram(f"{base}/direct/inbox/?mode={mode}", headless=True, timeout=timeout)
    return make


def marks(lines, mark=check.NO):
    return {line.key for line in lines if line.mark == mark}


def looked_only(server, visits=1):
    """One page load, and nothing clicked, typed, sent or marked as seen."""
    assert len(server.visits) == visits and server.posts == []


@needs_chrome
@SITES
def test_unchanged_page_passes(backend, server, site):
    b = backend(site, timeout=10)
    lines = check.look(b)
    assert marks(lines) == set() == marks(lines, check.SKIP), lines
    assert b._page is None
    looked_only(server)


LINKS = "$$('#dms a')"
ROWS = "$$('.tall > .row')"
DISCORD = {
    "box": ("""if (!window.done) { window.done = 1; const d = document.createElement('div');
             d.setAttribute('role', 'dialog'); d.textContent = "What's new"; document.body.append(d); }""", set()),
    "address": ("if (location.pathname !== '/app') history.replaceState({}, '', '/app')", {"address"}),
    "list": ("$$('#dms').forEach(e => e.setAttribute('aria-label', 'Messages'))", {"list"}),
    "chats": (LINKS + ".forEach(a => a.setAttribute('href', '/dm/5'))", {"chats"}),
    "ids": (LINKS + "[0]?.setAttribute('href', '/channels/@me/sam')", {"ids"}),
    "names": (LINKS + "[0]?.setAttribute('aria-label', 'Sam Lee, Direktnachricht')", {"names", "reader"}),
    "no label": (LINKS + ".forEach(a => a.removeAttribute('aria-label'))", {"names", "reader"}),
    "drawn": (LINKS + ".filter(a => a.textContent).forEach(a => a.textContent = '')", {"drawn"}),
    "me": ("$$('#me').forEach(e => e.setAttribute('aria-label', 'Account'))", {"me"}),
    "own name": ("$$('#me > *').forEach(e => e.remove())", {"own name"}),
    "back link": ("$$('#friends').forEach(e => e.setAttribute('href', '/friends'))", {"back link"}),
    "language": ("document.documentElement.lang = 'de'", {"language"}),
}
INSTAGRAM = {
    "box": (DISCORD["box"][0], {"box"}),
    "address": ("if (!/requests/.test(location)) history.replaceState({}, '', '/direct/requests/')", {"address"}),
    "list": ("$$('[role=navigation]').forEach(e => e.setAttribute('aria-label', 'Conversations'))", {"list"}),
    "chats": (ROWS + ".forEach(e => e.remove())", {"chats"}),
    "names": (ROWS + "[0]?.querySelector('[title]')?.removeAttribute('title')", {"names", "reader"}),
    "no links": (ROWS + ".forEach(e => { e.setAttribute('role', 'button'); e.removeAttribute('href'); })", set()),
    "odd link": (ROWS + ".forEach(e => { e.setAttribute('role', 'button'); e.setAttribute('href', '/chat/1'); })",
                 {"reader"}),
    "back link": ("$$('[href=\"/direct/inbox/\"]').forEach(e => e.remove())", {"back link"}),
    "language": ("document.documentElement.lang = 'de'", {"language"}),
}
CHANGES = [("discord", k) for k in DISCORD] + [("instagram", k) for k in INSTAGRAM]


@needs_chrome
@pytest.mark.parametrize("site, name", CHANGES)
def test_each_change_is_named_by_its_own_line(backend, server, site, name):
    change, expected = (DISCORD if site == "discord" else INSTAGRAM)[name]
    lines = check.look(backend(site, change=change))
    assert marks(lines) == expected, lines
    if (site, name) == ("discord", "box"):  # not a guess of the app's, so it is only pointed out
        assert "box" in marks(lines, check.NOTE)
    looked_only(server)


@needs_chrome
def test_chats_with_the_same_name_and_no_link_are_named(backend, server):
    lines = check.look(backend("instagram", "duplicate"))
    assert marks(lines) == {"same"}
    looked_only(server)


@needs_chrome
def test_counts_say_what_is_there_instead(backend):
    text = check.text("Discord", check.look(backend("discord", change=DISCORD["list"][0])))
    assert "NO   The chat list was found: 0." in text
    lines = {x.key: x.text for x in check.look(backend("discord", change=DISCORD["names"][0]))}
    assert "5 of 6" in lines["names"] and "no label at all: 0" in lines["names"]


@needs_chrome
@pytest.mark.parametrize("site, mode, where", [
    ("discord", "login", "the address"), ("discord", "captcha-page", "something drawn"),
    ("instagram", "signedout", "the address"), ("instagram", "captcha", "something drawn"),
    ("instagram", "late-login", "the address")])
def test_a_sign_in_page_or_security_check_stops_it_for_good(backend, server, site, mode, where):
    b = backend(site, mode, timeout=30)
    lines = check.look(b)
    assert [(x.key, x.mark) for x in lines] == [("sign-in", check.NO)] and where in lines[0].text
    assert "stopped early" in check.text(b.NAME, lines) and b._page is None
    looked_only(server, visits=1 if site == "discord" or mode == "captcha" else 2)  # the site's own redirect
    with pytest.raises(NotSignedIn):
        b.chats()


@needs_chrome
@SITES
def test_a_chat_the_site_opens_by_itself_stops_it(backend, server, site):
    b = backend(site, "lands-always", timeout=30)
    lines = check.look(b)
    assert marks(lines) == {"chat"} and len(lines) == 2 and b._page is None
    # The site itself marks the chat seen, unless the window closed before it was drawn.
    assert len(server.visits) == 1 and {path for path, _ in server.posts} <= {"/seen"}


@needs_chrome
@SITES
def test_an_error_page_stops_it(backend, server, site):
    lines = check.look(backend(site, status=429, timeout=30))
    assert [x.key for x in lines] == ["opened"] and "error 429" in lines[0].text
    looked_only(server)


# ---- nothing private in the report ----
INJECT = """if (window.done || !$$('#dms a, .tall > *').length) return;
window.done = 1;
fetch('/placed', {method: 'POST', body: ''});
const every = $$('*').filter(e => !['SCRIPT', 'STYLE'].includes(e.tagName));
// What the app reads names from. The containers keep their labels, or the app would find no list to read.
const read = $$('#dms *, #me *, [role=navigation] *');
const spots = at => at === 'all' ? every.filter(e => !e.matches('#dms, #me, [role=navigation]'))
  : at < 0 ? [read[-at % read.length]] : [every[at % every.length]];
for (const [at, how, text] of PLACES) for (const e of spots(at)) {
  if (how === 'text') e.append(text);
  else if (how === 'only text') { for (const n of [...e.childNodes]) if (n.nodeType === 3) n.data = text; }
  else if (how === 'dialog' || how === 'alertdialog') {
    const d = document.createElement('div'); d.setAttribute('role', how); d.append(text); document.body.append(d);
  } else if (how === 'title') document.title = text;
  else if (how === 'cookie') document.cookie = 'x=' + encodeURIComponent(text);
  else if (how === 'query') history.replaceState({}, '', '?q=' + encodeURIComponent(text));
  else if (how === 'path') history.replaceState({}, '', location.pathname + '/' + encodeURIComponent(text));
  else if (how.startsWith('+')) e.setAttribute(how.slice(1), text + (e.getAttribute(how.slice(1)) || ''));
  else if (how.endsWith('+')) e.setAttribute(how.slice(0, -1), (e.getAttribute(how.slice(0, -1)) || '') + text);
  else e.setAttribute(how, text);
}"""
ATTRIBUTES = ["aria-label", "href", "id", "class", "title", "alt", "role", "lang", "src", "datetime", "data-x"]
HOW = ["text", "only text", "dialog", "alertdialog", "title", "cookie", "query", "path",
       *ATTRIBUTES, *("+" + a for a in ATTRIBUTES), *(a + "+" for a in ATTRIBUTES)]
# Each starts or ends with a mark no report holds, so finding it can't be a coincidence. Some are whole ids.
SECRETS = st.one_of(st.text(st.characters(exclude_categories=["Cs", "Cc"]), max_size=12).map("Ωq{}".format),
                    st.integers(10**16, 10**18).map(str),
                    st.sampled_from(["Ωq (direct message)", "unread, Ωq", "Ωq@example.com", "https://Ωq.example/{0}",
                                     "{} {0} %s Ωq", "Ωq\x1b[31m"]))
PLACES = st.lists(st.tuples(st.one_of(st.integers(-60, -1), st.integers(0, 200)), st.sampled_from(HOW), SECRETS), min_size=5, max_size=25)
EVERYWHERE = [[("all", "text", "Ωq")], [("all", "only text", "Ωq")], [("all", "+aria-label", "Ωq ")],
              [("all", "aria-label", "Ωq (direct message)"), ("all", "text", "Ωq")], [("all", "href+", "Ωq")],
              [("all", how, "Ωq") for how in ("id", "class", "title", "alt", "data-x", "lang")]]


def assert_private(out: str, secrets=()):
    assert "Ωq" not in out and PRIVATE not in out and "\x1b" not in out
    assert not any(s in out for s in secrets if len(s) > 4)
    assert all(int(n) < 1000 for n in re.findall("[0-9]+", out))
    assert "127.0.0.1" not in out


@needs_chrome
@SITES
def test_private_text_anywhere_on_the_page_never_shows(backend, server, capfd, monkeypatch, site):
    monkeypatch.setattr("builtins.input", lambda question: "y")
    ends, placed = [], []

    @settings(max_examples=25, deadline=None, phases=[Phase.explicit, Phase.generate],  # shrinking in Chrome takes minutes
              suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(PLACES)
    @example(EVERYWHERE[0])
    @example(EVERYWHERE[1])
    @example(EVERYWHERE[2])
    @example(EVERYWHERE[3])
    @example(EVERYWHERE[4])
    @example(EVERYWHERE[5])
    def prop(places):
        change = INJECT.replace("PLACES", json.dumps(places).replace("<", "\\u003c"))
        b = backend(site, change=change, timeout=0.3)
        monkeypatch.setattr(check, "_backend", lambda name: b)
        check.run(site)
        out = "".join(capfd.readouterr())
        assert_private(out, [s for _, _, s in places])
        assert " check: " in out and {p for p, _ in server.posts} <= {"/seen", "/placed"} and b._page is None
        ends.append("stopped early" in out)
        placed.append(("/placed", "") in server.posts)
    prop()
    # The private text was really there, and many pages were read to the end.
    assert sum(placed) > 0.8 * len(placed) and ends.count(False) >= 5, (placed, ends)


@pytest.mark.parametrize("error", [RuntimeError, OSError, sync_api.Error, NotSignedIn, KeyError])
@pytest.mark.parametrize("site, step", [
    *(("discord", step) for step in ("_start", "_goto", "_check", "_in_chat", "_path")),
    *(("instagram", step) for step in ("_start", "_look", "_in_chat"))])
def test_an_error_never_quotes_the_page(site, error, step, tmp_path, monkeypatch, capfd):
    b = Discord(folder=tmp_path) if site == "discord" else Instagram("http://127.0.0.1:9/direct/inbox/")
    b._page, b.timeout = MagicMock(), 0
    b._page.is_closed.return_value = False
    b._page.url = f"http://127.0.0.1:9/{PRIVATE}"
    b._playwright, b._context = MagicMock(), MagicMock()
    monkeypatch.setattr(b, step, MagicMock(side_effect=error(PRIVATE)))
    if step != "_start":
        monkeypatch.setattr(b, "_start", lambda: None)
    out = check.text(b.NAME, check.look(b))
    assert "stopped early" in out and b._page is None
    assert_private(out + "".join(capfd.readouterr()))


def test_only_numbers_can_enter_the_report():
    for leak in (PRIVATE, "7", None, 1.5):
        with pytest.raises(TypeError):
            check._line("x", True, "{}", leak)


FACTS = {check._report_discord: """home boxes lists links anywhere chats unlabelled named drawn read unread areas avatar
                                   own back english""".split(),
         check._report_instagram: """home boxes lists any_lists anywhere chats named linked read same unread more back
                                     english""".split()}


@pytest.mark.parametrize("report", FACTS)
@given(st.data())
def test_a_text_among_the_facts_never_reaches_the_report(report, data):
    """Even if the reading code is changed by mistake to pass a name on."""
    facts = {k: data.draw(st.integers(0, 3)) for k in FACTS[report]}
    assert {x.key for x in report(facts)} > {"list", "chats", "names", "unread"}
    facts[data.draw(st.sampled_from(FACTS[report]))] = PRIVATE
    try:
        lines = report(facts)
    except TypeError:
        return
    assert PRIVATE not in check.text("Discord", lines)


# ---- asking first ----
@SITES
@pytest.mark.parametrize("answer", ["", "n", "no", "maybe", EOFError])
def test_nothing_starts_before_a_yes(site, answer, monkeypatch, capsys):
    b = MagicMock(NAME=site.capitalize())
    browser.profile(site).mkdir(parents=True)
    b.folder = browser.profile(site)
    monkeypatch.setattr(check, "_backend", lambda name: b)

    def reply(question):
        said = capsys.readouterr().out
        assert "won't open a chat, click, type or send" in said and "once" in said
        assert not b._site.called and not b._start.called
        if answer is EOFError:
            raise EOFError
        return answer
    monkeypatch.setattr("builtins.input", reply)
    if answer is EOFError:
        with pytest.raises(EOFError):  # cli.main says "Cancelled."
            check.run(site)
    else:
        check.run(site)
        assert "Nothing was opened." in capsys.readouterr().out
    assert not b._site.called and not b._start.called


@SITES
def test_not_signed_in_or_still_open_is_said_before_asking(site, monkeypatch):
    monkeypatch.setattr("builtins.input", MagicMock(side_effect=AssertionError("it asked")))
    monkeypatch.setattr(check, "_backend", real_backend)  # both sites point at a closed local port here
    with pytest.raises(SystemExit, match=f"mt login {site}"):
        check.run(site)
    browser.profile(site).mkdir(parents=True)
    monkeypatch.setattr(browser, "in_use", lambda folder: folder == browser.profile(site))
    with pytest.raises(SystemExit, match="window is open"):
        check.run(site)
    with pytest.raises(SystemExit, match="mt check discord"):
        check.run("gmail")


def test_errors_point_to_the_check_only_when_it_can_help():
    for module, home, chat in ((discord_dm, discord_dm.NO_LIST, "messages are out of order"),
                               (instagram, instagram.NO_CHATS, "a message without a clear sender")):
        site = module.__name__.split(".")[-1].removesuffix("_dm")
        assert f"mt check {site}" in str(module.PageChanged(home))
        assert "mt check" not in str(module.PageChanged(chat))


def test_it_never_uses_anything_that_clicks_types_or_scrolls():
    source = Path(check.__file__).read_text()
    for call in ("click(", "press(", "fill(", "insert_text", "scroll_into", ".send(", ".open_chat(", ".chats(",
                 ".leave(", "_leave(", "_load_home", "_walk_list", "goto(discord_dm.HOME + ", "str(e)}"):
        assert call not in source, call
    assert source.count("goto(") == 1  # Instagram's page is loaded by its own _start
