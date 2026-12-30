"""A local web page for connecting accounts. Reachable only from this Mac, with a private link.

Text from errors never reaches the page: it can quote a password or a calendar's secret link.
Only Problem and browser.LoginProblem, whose words are written for the user, are shown.
"""
import hashlib
import imaplib
import re
import secrets
import sys
import threading
import time
import webbrowser
from contextlib import contextmanager, suppress
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote

from . import browser, cal, cli, config, launcher, mail, weather
from .launcher import Problem
from .text import one_line, shown

MAX_BODY = 20_000
ADDRESS = re.compile(r"[\w.+'-]+@[\w-]+(\.[\w-]+)+", re.ASCII)
APP_PASSWORD = re.compile(r"[a-zA-Z0-9]{16}")
WAITING = "Waiting for you to finish in Chrome"
CHOICES = 6
CONNECTED, NOT_CONNECTED = ("✓ Connected", "good"), ("Not connected", "")  # a card's state and its color
UNFINISHED, UNKNOWN = ("Not finished", "wait"), ("Couldn't check", "wait")
CARDS = {"fresh": "top", "add_apps": "apps", "remove_apps": "apps",  # which card a form belongs to, if always the same
         "calendar": "calendar", "city": "weather", "pick": "weather"}
READ_FIRST = 1.0  # seconds from giving the browser a question; any sooner is a second click on the button before it
ASKING = "asking"  # the Keychain hasn't answered yet
KEYCHAIN_WAIT = 1.0  # seconds the page waits for the Keychain, which may be asking the user something
ICON = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' "
        "height='64' rx='14' fill='%230369a1'/%3E%3Cpath d='M16 20l14 12-14 12M34 45h14' fill='none' "
        "stroke='white' stroke-width='6' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E")
STYLE = """
:root{color-scheme:light dark;--bg:#f4f6f8;--card:#fff;--text:#17202a;--soft:#55616e;--line:#d5dbe1;
--field:#8a96a3;--blue:#0369a1;--on-blue:#fff;--good:#166534;--good-bg:#dcfce7;--wait:#854d0e;--wait-bg:#fef3c7;
--bad:#991b1b;--bad-bg:#fee2e2;--off-bg:#e8ecf0}
@media(prefers-color-scheme:dark){:root{--bg:#12161b;--card:#1b2128;--text:#e8ecf0;--soft:#a5b0bc;--line:#323b45;
--field:#6f7c89;--blue:#7dd3fc;--on-blue:#082f49;--good:#86efac;--good-bg:#14392a;--wait:#fde68a;--wait-bg:#42330f;
--bad:#fecaca;--bad-bg:#4c1d1d;--off-bg:#2a323b}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.5 system-ui,sans-serif}
main{max-width:680px;margin:0 auto;padding:32px 16px 48px}
header{display:flex;gap:14px;align-items:center;margin-bottom:12px}header img{width:48px;height:48px}
h1{font-size:24px;line-height:1.25;margin:0}h2{font-size:18px;line-height:1.3;margin:0;overflow-wrap:anywhere}
p,ol,ul{margin:10px 0}ol,ul{padding-left:24px}li{margin:4px 0}.soft{color:var(--soft)}a{color:var(--blue)}
section{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin:14px 0;
scroll-margin-top:16px}
.top{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:center;justify-content:space-between}
.state{font-size:14px;font-weight:600;border-radius:99px;padding:3px 11px;background:var(--off-bg);color:var(--soft)}
.good{background:var(--good-bg);color:var(--good)}.wait{background:var(--wait-bg);color:var(--wait)}
.bad{background:var(--bad-bg);color:var(--bad)}
.note{padding:10px 14px;border-radius:8px;overflow-wrap:anywhere}
label{display:block;font-size:14px;font-weight:600;margin:10px 0 4px}
input{display:block;width:100%;font:inherit;font-weight:400;padding:9px 11px;border:1px solid var(--field);border-radius:8px;
background:var(--card);color:var(--text)}
.secret:not(:placeholder-shown){-webkit-text-security:disc}
button{font:inherit;font-weight:600;padding:9px 18px;margin-top:12px;border:1px solid var(--blue);border-radius:8px;
background:var(--blue);color:var(--on-blue);cursor:pointer}button:disabled{opacity:.6;cursor:default}
.quiet{background:none;color:var(--blue)}
.ask{padding:12px 14px;margin:10px 0;border:2px solid var(--bad);border-radius:8px}.ask p{margin:0 0 6px}
.ask form,.name form{display:inline-block;margin-right:10px}.danger{background:var(--bad);border-color:var(--bad);color:var(--card)}
.name{display:flex;flex-wrap:wrap;gap:0 12px;align-items:center;justify-content:space-between;overflow-wrap:anywhere}
.name button{margin-top:4px}
.choice{display:block;width:100%;margin-top:8px;text-align:left;font-weight:400;background:none;color:var(--text);
border-color:var(--field)}
summary{cursor:pointer;margin-top:12px;color:var(--blue)}
:focus-visible{outline:3px solid var(--blue);outline-offset:2px}
footer{text-align:center;margin-top:24px}
"""
# While a sign-in window is open, refresh only the sign-in cards, so nothing typed elsewhere is lost.
# This asks only this Mac's own page; it never contacts Discord, Instagram or LinkedIn.
SCRIPT = """
async function check(){
  if(document.querySelector('[data-waiting]'))try{
    const r=await fetch(location.pathname,{cache:'no-store'});
    if(r.ok){const d=new DOMParser().parseFromString(await r.text(),'text/html');
      for(const s of document.querySelectorAll('[data-login]')){
        const n=d.getElementById(s.id);if(n&&n.outerHTML!==s.outerHTML)s.replaceWith(n)}}
  }catch(e){document.getElementById('gone').hidden=false;return}
  setTimeout(check,2000)}
check();
addEventListener('submit',e=>setTimeout(()=>{const b=e.submitter;if(b){b.disabled=true;
  if(b.dataset.busy)b.textContent=b.dataset.busy}}));
addEventListener('pageshow',e=>{if(e.persisted)location.reload()});
"""


@contextmanager
def _if_it_fails(text: str):
    """Say this instead of the error, which could quote a secret. Busy is written for the user."""
    try:
        yield
    except config.Busy as e:
        raise Problem(str(e)) from None
    except Exception:
        raise Problem(text) from None


class Setup:
    """What the page knows while it is open. A card's result stays until that card is used again."""

    def __init__(self, emails: list[str]):
        self.emails = [e for e in emails if ADDRESS.fullmatch(e)]
        self.path = "/" + secrets.token_urlsafe(24)
        self.lock = threading.RLock()  # guards everything below; config.py guards the settings
        self.notes: dict[str, tuple[bool, str]] = {}  # card: (worked, text)
        self.typed: dict[str, dict] = {}
        self.windows: dict[str, str] = {}  # site: "open" or "closed"
        self.cities: list[dict] = []
        self.removing: list[str] = []  # what is being disconnected now
        self.checking: list[str] = []  # what Google is being asked about now
        self.key = secrets.token_bytes(32)
        self.question: dict | None = None  # what the user is being asked to disconnect
        self.clicked = float("-inf")  # when a Disconnect, keep or yes button last did its work
        self.answered = ""  # the last question that got its yes
        self.has: dict[tuple, bool | str | None] = {}  # (kind, name): whether its secret is in the Keychain, or ASKING

    # ---- acting on forms ----
    def submit(self, form: dict) -> str:
        """Do what a form asks. Returns the card that shows the result."""
        kind, card = form.get("kind"), form.get("section")
        with self.lock:
            if kind == "login" and time.monotonic() - self.clicked < READ_FIRST:
                return form.get("site") if form.get("site") in browser.SITES else ""  # a double click on the button before
            asked = self.question
            if kind == "disconnect" and form.get("token") == self.answered != "":
                return ""  # a double click on yes
            if kind != "disconnect":  # anything else the user does withdraws the question
                self.question = None
        if kind in ("ask", "keep", "disconnect"):
            card = asked["card"] if asked and kind != "ask" else "top"
        elif kind == "gmail":
            if card not in map(self.card, self.addresses()):
                card = "gmail-new"
        elif kind == "login" and form.get("site") in browser.SITES:
            card = form["site"]
        elif kind in CARDS:
            card = CARDS[kind]
        else:  # only the forms named above may choose what runs below
            return ""
        with self.lock:
            self.notes.pop(card, None)
            self.typed.pop(card, None)
        try:
            shown, text = getattr(self, kind)(form, card)
            worked = True
        except Exception as e:
            shown, worked = card, False
            text = str(e) if isinstance(e, Problem) else "That didn't work. Try again in a moment."
        with self.lock:
            if kind in ("ask", "keep", "disconnect"):
                self.clicked = time.monotonic()
            if worked:
                self.typed.pop(card, None)
            if text:
                self.notes[shown] = worked, text
        return shown

    @contextmanager
    def check(self, name: str):
        """If the user clicks Done meanwhile, the last page says this wasn't finished."""
        with self.lock:
            self.checking.append(name)
        try:
            yield
        finally:
            with self.lock:
                self.checking.remove(name)

    # ---- disconnecting ----
    def id(self, kind: str, name: str) -> str:
        """Names a connected thing in a form. A calendar's name could be a secret link, so it isn't put there."""
        return hashlib.blake2b(f"{kind}:{name}".encode("utf-8", "replace"), key=self.key).hexdigest()

    def ask(self, form: dict, card: str) -> tuple[str, str]:
        """Only shows a question. Its yes works for this one thing, once."""
        cfg = config.load()
        for kind, name, place in (*(("gmail", a["email"], self.card(a["email"])) for a in cfg["accounts"]),
                                  *(("calendar", c["label"], "calendar") for c in cfg["calendars"]),
                                  *((site, site, site) for site in browser.SITES)):
            if self.id(kind, name) == form.get("item"):
                with self.lock:
                    self.notes.pop(place, None)
                    self.question = {"kind": kind, "name": name, "card": place, "shown_at": None,
                                     "token": secrets.token_urlsafe(16)}
                return place, ""
        raise Problem("That isn't connected any more, so nothing was removed.")

    def keep(self, form: dict, card: str) -> tuple[str, str]:
        return card, "Nothing was removed."

    def disconnect(self, form: dict, card: str) -> tuple[str, str]:
        with self.lock:
            asked = self.question
            if not asked or form.get("token") != asked["token"]:
                raise Problem("That question isn't open any more, so nothing was removed. To disconnect something, "
                              "click its Disconnect button.")
            if asked["shown_at"] is None or time.monotonic() - asked["shown_at"] < READ_FIRST:
                raise Problem("That was very quick, so nothing was removed. Read the question, then click again.")
            kind, name = asked["kind"], asked["name"]
            busy = name if kind == "gmail" else f"the {name} calendar"
            if busy.lower() in map(str.lower, self.checking):
                raise Problem("Google is still checking this one, so nothing was removed. Wait a moment, then try again.")
            self.question, self.answered = None, asked["token"]
            if kind in config.KINDS:
                self.removing.append(shown(name))
        if kind in browser.SITES:
            return self.disconnect_site(kind)
        try:
            with _if_it_fails("This isn't finished: your Mac didn't let mini terminal remove everything. If it asks about "
                              "the Keychain, choose Allow. Then click Disconnect again."):
                section, key = config.KINDS[kind]
                alike = [x[key] for x in config.load()[section] if x[key].lower() == name.lower()]  # an address has one card
                config.disconnect(kind, alike if kind == "gmail" else [name])
        finally:
            with self.lock:
                self.removing.remove(shown(name))
        left = card if kind == "calendar" or name.lower() in map(str.lower, self.emails) else "gmail-new"
        return left, (f"Disconnected {shown(name)}. If mini terminal is open, quit it and start it again. "
                      + cli.AT_GOOGLE[kind])

    def disconnect_site(self, site: str) -> tuple[str, str]:
        name = browser.name(site)
        with self.lock:  # so a sign-in window can't be opened from this page meanwhile
            if self.windows.get(site) == "open":
                raise Problem(f"The {name} window is open. Click it, press Cmd+Q, then try again. Nothing was removed.")
            try:
                cli.remove_site(site)
            except cli.NotRemoved as e:
                raise Problem(str(e)) from None
            except FileNotFoundError:
                raise Problem(f"{name} isn't connected any more.") from None
            except Exception:
                raise Problem("This isn't finished: not everything could be removed. Click Disconnect again.") from None
            self.windows.pop(site, None)
        return site, (f"Disconnected {name} on this Mac. To end the session at {name} too, log out that device in "
                      f"{name}'s own settings.")

    def fresh(self, form: dict, card: str) -> tuple[str, str]:
        with _if_it_fails("Your Mac didn't let mini terminal rename the damaged file, so nothing was changed."):
            aside = config.start_fresh()
        if not aside:
            return card, "The settings file can be read again, so nothing was changed."
        return card, f"You can start fresh. The damaged file is kept as {one_line(aside)}. Connect your accounts again below."

    def look(self) -> None:
        """Find out which saved logins are really in the Keychain. It may ask the user first, so don't wait for long."""
        cfg = config.load()
        with self.lock:
            new = {(kind, x[key]) for kind, (section, key) in config.KINDS.items() for x in cfg[section]
                   if self.has.get((kind, x[key])) != ASKING}
            self.has.update(dict.fromkeys(new, ASKING))

        def ask_keychain() -> None:
            for one in new:
                has = config.has_secret(*one)
                with self.lock:
                    self.has[one] = has
        if new:
            thread = threading.Thread(target=ask_keychain, daemon=True)
            thread.start()
            thread.join(KEYCHAIN_WAIT)

    def state(self, kind: str, name: str) -> tuple[str, str]:
        return {True: CONNECTED, False: UNFINISHED}.get(self.has.get((kind, name)), UNKNOWN)

    def save(self, change, *args) -> None:
        with _if_it_fails("That's correct, but mini terminal couldn't save it on this Mac. If your Mac "
                          "asks about the Keychain, choose Allow, then try again."):
            change(*args)  # without self.lock, so the page still opens while the Keychain waits for an answer

    def addresses(self) -> list[str]:
        """Every address with its own card: those given to mt setup, and those already saved."""
        try:
            return self.emails + [a["email"] for a in config.load()["accounts"]]
        except Exception:  # the page itself reports a damaged settings file
            return self.emails

    @staticmethod
    def card(address: str) -> str:
        return f"gmail-{address.lower()}"

    def gmail(self, form: dict, card: str) -> tuple[str, str]:
        address, password = form.get("email", "").strip(), "".join(form.get("password", "").split())
        label = one_line(form.get("label"))[:40]
        if not ADDRESS.fullmatch(address):
            raise Problem("Enter your full email address, like name@gmail.com.")
        if not APP_PASSWORD.fullmatch(password):
            raise Problem("An app password is 16 letters, like abcd efgh ijkl mnop. It isn't your normal "
                          "Google password. Nothing was sent to Google.")
        with self.lock:
            self.typed[card] = {"email": address, "label": label}
            known = any(a["email"].lower() == address.lower() for a in config.load()["accounts"])
        with self.check(address):
            self.connect_gmail(address, password, label, known)
        return self.card(address), "Google accepted the app password. This account is ready."

    def connect_gmail(self, address: str, password: str, label: str, known: bool) -> None:
        try:
            mail.check_login(address, password)
        except (OSError, imaplib.IMAP4.abort):  # abort is a dropped connection, not a refusal
            raise Problem("Couldn't reach Google, so nothing was saved. Check your internet connection, "
                          "then try again.") from None
        except imaplib.IMAP4.error:
            blocked = ("" if address.lower().endswith("@gmail.com") else
                       " Your school or work may block app passwords. If it does, this account can't be "
                       "connected here, and nothing is wrong with your Mac.")
            kept = " The app password you saved before hasn't changed." if known else ""
            raise Problem("Google didn't accept that app password, so nothing was saved. Check that it was "
                          f"made for {address}, or make a new one and paste it again.{kept or blocked}") from None
        self.save(config.connect, "gmail", {"label": label or address.split("@")[0], "email": address}, password)

    def calendar(self, form: dict, card: str) -> tuple[str, str]:
        label, url = one_line(form.get("label")), form.get("url", "").strip()
        if not label or len(label) > 40 or "://" in label:  # never show a link pasted in the wrong box
            raise Problem("Enter a short name for the calendar, like personal.")
        with self.lock:
            self.typed[card] = {"label": label}
        if not url.startswith("https://"):
            raise Problem("Paste the Secret address. It starts with https://.")
        if re.match(r"https://(www|calendar)\.google\.com/", url) and "/private-" not in url:
            raise Problem("That isn't the Secret address. In step 4, copy the one named Secret address in iCal "
                          "format, not Public address.")
        with self.check(f"the {label} calendar"):
            with _if_it_fails("That link didn't return a calendar, so nothing was saved. Check your "
                              "internet connection, then copy the Secret address again."):
                cal.fetch(url)
            replaced = any(c["label"].lower() == label.lower() for c in config.load()["calendars"])
            self.save(config.connect, "calendar", {"label": label}, url)
        return card, f"The {label} calendar is ready." + " It replaces the one you had with that name." * replaced

    def city(self, form: dict, card: str) -> tuple[str, str]:
        name = one_line(form.get("city"))[:100]
        if not name:
            raise Problem("Enter the name of your city.")
        with self.lock:
            self.cities = []
        with _if_it_fails("Couldn't look up cities. Check your internet connection, then try again."):
            found = weather.find_cities(name)
        if not found:
            raise Problem(f"Couldn't find a place called {name}. Check the spelling, or try a bigger city nearby.")
        if len(found) > 1:
            with self.lock:
                self.cities = found
            return card, ""
        return self.use_city(found[0], card)

    def pick(self, form: dict, card: str) -> tuple[str, str]:
        with self.lock:
            city = next((c for c in self.cities if c["id"] == form.get("pick")), None)
        if not city:
            raise Problem("That list has changed. Search for your city again.")
        return self.use_city(city, card)

    def use_city(self, city: dict, card: str) -> tuple[str, str]:
        self.save(config.set_city, {k: city[k] for k in ("name", "lat", "lon")})
        with self.lock:
            self.cities = []
        return card, f"Weather is set to {one_line(city['name'])}."

    def add_apps(self, form: dict, card: str) -> tuple[str, str]:
        with self.lock:  # a double click must not make them twice at once
            launcher.add()
        return card, "Mini Terminal and Mini Terminal Setup are in Applications in your home folder."

    def remove_apps(self, form: dict, card: str) -> tuple[str, str]:
        with self.lock:
            left = launcher.remove()
        if left:
            raise Problem(f"{' and '.join(left)} wasn't removed, because it has something in it that mini terminal "
                          "didn't make. If you don't need it, drag it from Applications in your home folder to the "
                          "Trash.")
        return card, "Mini Terminal and Mini Terminal Setup were removed. Your connected accounts are kept."

    def login(self, form: dict, card: str) -> tuple[str, str]:
        with self.lock:
            if self.windows.get(card) != "open":
                self.windows[card] = "open"
                threading.Thread(target=self.watch, args=(card,), daemon=True).start()
        return card, ""

    def watch(self, site: str) -> None:
        """Runs until the sign-in window is quit. That doesn't tell us whether the user signed in."""
        problem = ""
        try:
            browser.login(site)
        except browser.LoginProblem as e:
            problem = str(e)
        except Exception:
            problem = "Chrome couldn't be opened. Try again in a moment."
        with self.lock:
            if problem:
                del self.windows[site]
                self.notes[site] = False, problem
            else:
                self.windows[site] = "closed"

    # ---- the page ----
    def form(self, kind: str, card: str, inner: str) -> str:
        return (f'<form method="post" action="{self.path}"><input type="hidden" name="kind" value="{kind}">'
                f'<input type="hidden" name="section" value="{escape(card)}">{inner}</form>')

    def note(self, card: str) -> str:
        worked, text = self.notes.get(card, (True, ""))
        place = ' id="top"' if card == "top" else ""  # the only one outside a card
        return (f'<p{place} class="note {"good" if worked else "bad"}" role="{"status" if worked else "alert"}">'
                f"{_linked(text)}</p>" if text else "")

    def section(self, card: str, title: str, state: str, tone: str, inner: str, extra: str = "") -> str:
        return (f'<section id="{escape(card)}"{extra}><div class="top"><h2>{escape(title)}</h2>'
                f'<span class="state {tone}">{state}</span></div>{self.note(card)}{inner}</section>')

    def more(self, card: str, summary: str, inner: str, connected: bool) -> str:
        """Once something is connected, its form is folded away unless it has a problem to show."""
        if not connected:
            return inner
        is_open = " open" if not self.notes.get(card, (True,))[0] else ""
        return f"<details{is_open}><summary>{summary}</summary>{inner}</details>"

    def disconnect_button(self, kind: str, name: str, card: str, what: str) -> str:
        """The button, or once it is clicked, the question. A double click can land on yes: see READ_FIRST."""
        asked = self.question
        if not asked or (asked["kind"], asked["name"]) != (kind, name):
            return self.form("ask", card, f'<input type="hidden" name="item" value="{self.id(kind, name)}">'
                             f'<button class="quiet" aria-label="Disconnect {escape(what)}">Disconnect</button>')
        goes = {"gmail": "Its app password is deleted from this Mac's Keychain. Your Google account and your emails "
                         "aren't touched.",
                "calendar": "Its Secret address is deleted from this Mac's Keychain. The calendar itself isn't touched."
                }.get(kind, f"The {what} sign-in that mini terminal uses is deleted from this Mac. Your {what} account, "
                            "your messages and your normal Chrome aren't touched.")
        return (f'<div class="ask" role="alert"><p><b>Disconnect {escape(what)}?</b></p><p>{goes}</p>'
                + self.form("keep", card, "<button>No, keep it</button>")
                + self.form("disconnect", card, f'<input type="hidden" name="token" value="{asked["token"]}">'
                            '<button class="danger">Yes, disconnect</button>') + "</div>")

    def done_button(self) -> str:
        return self.form("done", "", "<button>Done</button>")

    def damaged(self) -> str:
        failed = "" if self.notes.get("top", (True,))[0] else self.note("top")
        return (f'{failed}<section><h2>Your settings file is damaged</h2><p>mini terminal keeps a small file that '
                "lists your accounts, your calendars and your city. It can't be read any more, so mini terminal can't start. "
                "Your emails, events and messages aren't in it, and nothing happened to them.</p>"
                "<p>You can start fresh. This is what happens:</p><ul>"
                "<li>The damaged file is kept, under another name.</li>"
                "<li>You connect your accounts and choose your city again on this page.</li>"
                "<li>App passwords and calendar links you saved before stay in your Mac's Keychain. Connecting the same "
                "account or calendar again replaces its old one, if you type its name with the same capitals.</li>"
                "<li>Discord, Instagram and LinkedIn sign-ins aren't affected.</li></ul>"
                + self.form("fresh", "top", "<button>Keep the damaged file and start fresh</button>")
                + f'<p class="soft">Nothing changes until you click that. The file is {escape(one_line(config.path()))}</p>'
                f"</section><footer>{self.done_button()}</footer>")

    def page(self, look: bool = True) -> str:
        try:
            if look:
                self.look()
            html = self.cards()
            with self.lock:
                if look and self.question and self.question["token"] in html:
                    self.question["shown_at"] = self.question["shown_at"] or time.monotonic()
            return html
        except config.Damaged:
            with self.lock:
                return self.damaged()

    def cards(self) -> str:
        with self.lock:
            cfg = config.load()
            again = _how("Mini Terminal Setup", "setup")
            return "".join([
                '<p>Connect only what you want. Each part is optional.</p><p class="soft">'
                "This page runs on this Mac, not on the internet, "
                "and only this Mac can open it. Your app passwords and calendar links are kept in your Mac's Keychain "
                "and used only to connect to those accounts."
                '</p><p id="gone" class="note bad" role="alert" hidden>Setup has stopped. To open it again, '
                f"{again}.</p>", self.note("top"),
                self.apps_card(), self.gmail_cards(cfg), self.calendar_card(cfg),
                *map(self.login_card, browser.LISTED), self.weather_card(cfg),
                "<footer>", self.done_button(),
                f'<p class="soft">This closes setup. To come back any time, {again}.</p></footer>'])

    def apps_card(self) -> str:
        state = launcher.state()
        what = ("<ul><li><b>Mini Terminal</b> opens a Terminal window and starts mini terminal.</li>"
                "<li><b>Mini Terminal Setup</b> opens this page again.</li></ul>")
        find = ("<p>To open one, press <b>Cmd+Space</b>, type its name and press Return. Or in Finder, choose "
                "<b>Go</b>, then <b>Home</b>, then open <b>Applications</b>.</p>"
                '<p class="soft">If your Mac asks whether Terminal may open files in the folder where mini '
                "terminal is, choose Allow. Otherwise it can't start.</p>")
        remove = self.form("remove_apps", "apps", '<button class="quiet">Remove from Applications</button>') + (
            '<p class="soft">You can also drag them to the Trash. Your accounts stay connected.</p>')
        if state == "added":
            return self.section("apps", "Start without typing commands", "✓ Added", "good", what + find + remove)
        if state == "old":
            return self.section("apps", "Start without typing commands", "Needs an update", "wait", (
                "<p>The apps you added are incomplete, or start another copy of mini terminal. Updating them makes "
                "both start this copy.</p>" + self.form("add_apps", "apps", "<button>Update the apps</button>")
                + remove))
        return self.section("apps", "Start without typing commands", "Optional", "", (
            f"<p>This adds two small apps to Applications in your home folder:</p>{what}"
            '<p class="soft">Nothing is downloaded, and nothing else on your Mac changes. They need this copy of mini '
            f"terminal to stay where it is: {escape(one_line(launcher.home()))}</p>")
            + self.form("add_apps", "apps", "<button>Add Mini Terminal to Applications</button>"))

    def gmail_cards(self, cfg: dict) -> str:
        done = {a["email"].lower(): a for a in cfg["accounts"]}
        out = []
        for address in {e.lower(): e for e in [*self.emails, *(a["email"] for a in done.values())]}.values():
            card, account = self.card(address), done.get(address.lower())
            label = account["label"] if account else ""
            state, about, button = NOT_CONNECTED, "", ""
            if account:
                name = account["email"]
                state, button = self.state("gmail", name), self.disconnect_button("gmail", name, card, name)
                about = f'<p class="soft">Shown as {escape(label)}.</p>' + _missing(state, (
                    "The app password for this account isn't on this Mac, so mini terminal can't open it. Connecting or "
                    "disconnecting it may have been cut short. To finish, make a new app password and paste it below. "
                    "If you don't want this account here, click Disconnect."))
            out.append(self.section(card, address, *state, about + self.more(
                card, "Use a new app password", self.gmail_form(address, label), account and state != UNFINISHED) + button))
        title, state = ("Another Gmail account", "Optional") if out else ("Gmail", "Not connected")
        return "".join(out) + self.section("gmail-new", title, state, "", self.more(
            "gmail-new", "Add another account", self.gmail_form(""), bool(out)))

    def gmail_form(self, address: str, label: str = "") -> str:
        card = self.card(address) if address else "gmail-new"
        typed = self.typed.get(card, {})
        link = "https://myaccount.google.com/apppasswords" + (f"?authuser={quote(address)}" if address else "")
        who = f"sign in as {escape(address)}" if address else "sign in"
        email = (f'<input type="hidden" name="email" value="{escape(address)}">' if address else
                 _field("email", "Email address", typed.get("email", ""), "email"))
        school = "" if address.lower().endswith("@gmail.com") else (
            '<p class="soft">School and work accounts may block app passwords. If Google says the setting '
            "isn't available for your account, skip it.</p>")
        return (f'<ol><li>Open <a href="{link}" target="_blank" rel="noreferrer">Google\'s app passwords page</a> and '
                f"{who}. Google may ask you to turn on 2-Step Verification first.</li>"
                "<li>Type any name, like mini terminal, and click <b>Create</b>.</li>"
                "<li>Copy the 16 letters Google shows and paste them below.</li></ol>" + school
                + self.form("gmail", card, email
                            + _field("password", "App password", secret=True, hint="abcd efgh ijkl mnop")
                            + _field("label", "Short name for this account", typed.get("label") or label or (
                                "school" if address.lower().endswith(".edu") else ""), hint="For example, personal")
                            + '<button data-busy="Checking with Google…">Connect</button>'))

    def calendar_card(self, cfg: dict) -> str:
        names = [c["label"] for c in cfg["calendars"]]
        states = {name: self.state("calendar", name) for name in names}
        state = next((s for s in (UNFINISHED, UNKNOWN) if s in states.values()), CONNECTED if names else NOT_CONNECTED)
        gone = [name for name in names if states[name] == UNFINISHED]
        rows = "".join(
            f'<div class="name"><span>{escape(shown(name))}</span>'
            f'{self.disconnect_button("calendar", name, "calendar", shown(name))}</div>' + _missing(states[name], (
                "The Secret address for this calendar isn't on this Mac, so mini terminal can't open it. Connecting or "
                "disconnecting it may have been cut short. To finish, paste the address again below, with the same "
                "name. If you don't want this calendar here, click Disconnect.")) for name in names)
        steps = (
            '<ol><li>Open <a href="https://calendar.google.com/calendar/r/settings" target="_blank" '
            'rel="noreferrer">Google Calendar settings</a>.</li>'
            "<li>On the left, under <b>Settings for my calendars</b>, click your calendar's name.</li>"
            "<li>Scroll down to <b>Integrate calendar</b>.</li>"
            "<li>Find <b>Secret address in iCal format</b> and copy it. Pick the one that says Secret, not the "
            "Public address.</li></ol>"
            '<p class="soft">Anyone with the Secret address can read your calendar, so don\'t share it. If you '
            "don't see one, your school or work may have turned it off.</p>")
        fields = (_field("url", "Secret address", secret=True, hint="Paste it here")
                  + _field("label", "Short name for this calendar",
                           self.typed.get("calendar", {}).get("label", "") or (
                               gone[0] if gone and "://" not in gone[0] else ""), hint="For example, personal")
                  + '<button data-busy="Checking with Google…">Connect</button>')
        return self.section("calendar", "Google Calendar", *state, rows + self.more(
            "calendar", "Add or replace a calendar", steps + self.form("calendar", "calendar", fields),
            bool(names) and not gone))

    def login_card(self, site: str) -> str:
        name, window = browser.name(site), self.windows.get(site)
        if window == "open":
            return self.section(site, name, WAITING, "wait", (
                f"<ol><li>Sign in to {name} in the new Chrome window.</li><li>Wait until you see your messages.</li>"
                "<li>Click that window and press <b>Cmd+Q</b>. Closing it with the red button isn't enough.</li></ol>"
                '<p class="soft">This page updates by itself when you\'re done. '
                f'<a href="{self.path}">Check now</a></p>'), " data-login data-waiting")
        # Chrome writes this file the first time the window opens. It says nothing about signing in.
        before = any(browser.profile(site).glob("*"))
        if window or before:
            intro = "The Chrome window is closed." if window else "You've opened this sign-in window before."
            state, tone, button = "Check that it worked", "wait", "Open sign-in again"
            text = (f"<p>{intro} This page can't see whether you signed in. To find out, start "
                    f"mini terminal and type <b>open {site}</b>.</p>")
        else:
            state, tone, button = "Not connected", "", f"Sign in to {name}"
            text = "<p>This opens a separate Chrome window. mini terminal never sees your password.</p>"
        text += (f'<p class="soft">{name} doesn\'t officially support this, so there is some risk of a security check '
                 "or a ban. Skip it if that isn't worth it.</p>")
        return self.section(site, name, state, tone, text + self.form(
            "login", site, f'<input type="hidden" name="site" value="{site}">'
                           f'<button data-busy="Opening Chrome…">{button}</button>') + (
                self.disconnect_button(site, site, site, name) if browser.profile(site).exists() else ""), " data-login")

    def weather_card(self, cfg: dict) -> str:
        saved = cfg["city"]
        search = self.form("city", "weather", _field("city", "Your city", hint="For example, Los Angeles")
                           + '<button data-busy="Searching…">Search</button>')
        if self.cities:
            buttons = [f'<button class="choice" name="pick" value="{escape(c["id"])}">{escape(one_line(c["name"]))}'
                       "</button>" for c in self.cities]
            rest = len(buttons) - CHOICES
            more = f"<details><summary>Show {rest} more</summary>{''.join(buttons[CHOICES:])}</details>"
            choices = "".join(buttons[:CHOICES]) + (more if rest > 0 else "")
            body = ("<p><b>Which one is yours?</b></p>" + self.form("pick", "weather", choices)
                    + '<p class="soft">Not here? Search again with the state or county, like Somerset, '
                    "California.</p>" + search)
        else:
            body = self.more("weather", "Change city", search, bool(saved))
        return self.section("weather", "Weather", *(CONNECTED if saved else NOT_CONNECTED),
                            (f'<p class="soft">{escape(saved["name"])}</p>' if saved else "") + body)

    def goodbye(self) -> str:
        with self.lock:
            waiting = [browser.name(s) for s, w in self.windows.items() if w == "open"]
            removing = " and ".join(dict.fromkeys(self.removing))
            unfinished = " and ".join(dict.fromkeys(self.checking))
        start = _how("Mini Terminal")
        note = (f"<p>You can still finish signing in to {' and '.join(waiting)} in Chrome. Press Cmd+Q there when "
                "you see your messages.</p>" if waiting else "")
        if removing:
            note += (f"<p><b>Disconnecting {escape(removing)} wasn't finished.</b> If your Mac is asking about the Keychain, "
                     "answer it. To see what is still connected, open setup again.</p>")
        if unfinished:
            note += (f"<p><b>Google was still checking {escape(unfinished)}</b>, so it may not be saved. To see "
                     "what is, or to try again, open setup again.</p>")
        return ('<section><h2>Setup is closed</h2><p>You can close this tab. To start, '
                f"{start}.</p>{note}</section>")


def _how(app: str, rest: str = "") -> str:
    """How to start something later: an app if it was added, or else what to type."""
    return (f"open <b>{app}</b>" if launcher.state() == "added" else
            f"open Terminal, paste <b>{escape(one_line(config.command(rest)))}</b> and press Return")


def _linked(text: str) -> str:
    """Safe text, with the one web address our own notes contain made clickable."""
    page = "https://myaccount.google.com/apppasswords"
    return escape(text).replace(page, f'<a href="{page}" target="_blank" rel="noreferrer">{page}</a>')


def _missing(state: tuple[str, str], text: str) -> str:
    if state == UNKNOWN:
        text = ("Your Mac's Keychain hasn't said whether this login is saved. If your Mac is asking about the Keychain, "
                "answer it. Then reload this page.")
    return f'<p class="note wait">{text}</p>' if state in (UNFINISHED, UNKNOWN) else ""


def _field(name: str, label: str, value: str = "", kind: str = "text", hint: str = "", secret: bool = False) -> str:
    # Hidden by style, not type="password", so the browser never offers to save or sync it.
    hidden = ' class="secret"' if secret else ""
    return (f'<label>{label}<input name="{name}" type="{kind}" value="{escape(value)}" placeholder="{hint}"{hidden} '
            'autocomplete="off" autocapitalize="off" spellcheck="false"></label>')


def _document(inner: str, nonce: str) -> bytes:
    return ('<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><title>mini terminal setup</title>'
            f'<link rel="icon" href="{ICON}"><style nonce="{nonce}">{STYLE}</style><main><header>'
            f'<img src="{ICON}" alt=""><h1>mini terminal setup</h1></header>{inner}</main>'
            f'<script nonce="{nonce}">{SCRIPT}</script></html>').encode()


class Server(ThreadingHTTPServer):
    request_queue_size = 64  # with the default of 5, a burst of connections is reset

    def handle_error(self, request, client_address):
        error = sys.exception()
        if not isinstance(error, OSError):  # an OSError means the tab was closed mid-reply
            print(f"The setup page had a problem ({type(error).__name__}).", file=sys.stderr)


def make_server(emails: list[str]) -> tuple[ThreadingHTTPServer, str]:
    setup = Setup(emails)

    class Handler(BaseHTTPRequestHandler):
        timeout = 30  # a stalled connection can't hold a thread forever
        server_version, sys_version = "mini-terminal", ""

        def allowed(self) -> bool:
            host = f"127.0.0.1:{self.server.server_port}"
            ok = (self.headers.get("Host") == host and self.headers.get("Origin") in (None, f"http://{host}")
                  and secrets.compare_digest(self.path.encode(), setup.path.encode()))
            if not ok:
                self.send_error(404)
            return ok

        def reply(self, build) -> None:
            status, nonce = 200, secrets.token_urlsafe(16)
            try:
                inner = build()
            except Exception:
                status, inner = 500, (
                    '<p class="note bad" role="alert">mini terminal couldn\'t show this page. Check that you can open its '
                    f"settings file: {escape(one_line(config.path()))}</p><footer>{setup.done_button()}</footer>")
            body = _document(inner, nonce)
            self.send_response(status)
            for k, v in {
                "Content-Type": "text/html; charset=utf-8", "Content-Length": str(len(body)),
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                # With no-referrer Chrome sends "Origin: null" for this page's own forms.
                "Referrer-Policy": "same-origin", "Cross-Origin-Opener-Policy": "same-origin",
                "Cross-Origin-Resource-Policy": "same-origin",
                "Content-Security-Policy": f"default-src 'none'; style-src 'nonce-{nonce}'; "
                                           f"script-src 'nonce-{nonce}'; img-src data:; connect-src 'self'; "
                                           "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
            }.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.allowed():
                # The page's own script asks again and again while a sign-in window is open; the Keychain isn't asked then.
                self.reply(lambda: setup.page(look=self.headers.get("Sec-Fetch-Mode", "navigate") == "navigate"))

        def do_POST(self):
            if not self.allowed():
                return
            length = self.headers.get("Content-Length", "")
            size = int(length) if re.fullmatch(r"[0-9]{1,6}", length) else 0
            body = self.rfile.read(size) if 0 < size <= MAX_BODY else b""
            if not body or len(body) != size:
                self.send_error(400)
                return
            form = {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace")).items()}
            if form.get("kind") == "done":
                try:
                    self.reply(setup.goodbye)
                finally:
                    self.server.shutdown()
                return
            card = setup.submit(form)
            # Redirecting means a reload can't send a password or open a sign-in window again.
            self.send_response(303)
            self.send_header("Location", setup.path + (f"#{quote(card)}" if card else ""))
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = Server(("127.0.0.1", 0), Handler)
    return server, f"http://127.0.0.1:{server.server_port}{setup.path}"


def run(emails: list[str]) -> None:
    server, url = make_server(emails)
    print("Setup is open in your browser. Click Done there when you're finished, or press Ctrl+C here.", flush=True)
    if not webbrowser.open(url):
        print(f"If it didn't open, copy this into your browser: {url}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        if config.lock_file().exists():  # leaving would cut off a save that is under way in another thread
            with suppress(OSError, config.Busy), config.changing():
                pass
    print("Setup is closed. " + ("Open Mini Terminal to start." if launcher.state() == "added" else
                                 f"To start, type: {config.command()}"))
