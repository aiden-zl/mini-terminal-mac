"""Several Gmail accounts as one inbox, over IMAP and SMTP with app passwords."""
import binascii
import codecs
import email
import email.policy
import imaplib
import re
import secrets
import smtplib
import ssl
import threading
import time
import unicodedata
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from email.errors import InvalidHeaderDefect
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import make_msgid

from . import config
from .text import clean, one_line

IMPORTANT = "in:inbox ((is:unread is:important) OR is:starred)"
PER_ACCOUNT = 25
TIMEOUT, PROBE_TIMEOUT = 20, 5  # seconds without a word from Gmail
LIMIT, SLOWEST = 60, 100_000  # seconds for one visit in all, plus one for every so many bytes of email
TOO_SLOW = "Gmail is answering too slowly. Check your connection and try again"
PATIENCE = 1  # seconds other accounts get, after the first has arrived, before the list is shown without them
# A bigger email is opened without the parts that are never shown. One more question to Gmail costs as
# much time as this many bytes on a good connection, so smaller ones are quicker to fetch whole.
BIG = 250_000
FIRST, WORTH, GAP = 65_536, 8_192, 512  # bytes: fetched first, worth skipping, between two parts
LONGEST, MOST_LINES = 100_000, 5_000  # shown of one email: drawing many times more would freeze the app
DEEPEST = 400  # quote and list tags in one email
UNDATED = datetime.fromtimestamp(0, timezone.utc)  # for an email whose date is missing or unreadable
QUOTES = re.compile(r"<(?:blockquote|[ou]l|dl|dd)\b[^<>]*>", re.I)
# Tags that keep words apart in a browser, but not always in html2text.
APART = {"address", "article", "aside", "br", "button", "caption", "center", "div", "dl", "dt", "fieldset", "figcaption", "figure",
         "footer", "form", "header", "hr", "img", "legend", "main", "nav", "ol", "option", "p", "section", "table", "td", "textarea",
         "th", "tr", "ul"}
# Prices are often written $19<sup>99</sup>, and powers 10<sup>6</sup>. A style can raise them too.
INLINE = {"a", "b", "big", "em", "font", "i", "small", "span", "strong", "u"}
RAISED = re.compile(r"(?<![\w-])(?:vertical-align:\s*(?:super|text-top|top|\+?[\d.]*[1-9])|top:\s*-)", re.I)
# Mail often claims the narrower character set of each pair while using the wider one. Punycode is for web addresses, and slow.
WIDER = {"ascii": "utf-8", "big5": "cp950", "euc_kr": "cp949", "gb2312": "gb18030", "gbk": "gb18030", "iso8859-1": "cp1252",
         "iso8859-9": "cp1254", "iso8859-11": "cp874", "punycode": "utf-8", "shift_jis": "cp932", "tis-620": "cp874"}
ENCODED = re.compile(r"=\?([^?*\s]+)(?=(?:\*[^?\s]*)?\?[bq]\?)", re.I)  # =?charset?B?words?= in a header
LONG_FROM = 10_000  # Python takes seconds to read a much longer From or Reply-To
ADDRESS = re.compile(r'("[^"\ufffd]+"|[^\s<>()\[\]\\,;:@"\ufffd]+)@[\w.-]+')
# The same, found inside other text. Starting only where a word does keeps a long header quick.
WRITTEN = re.compile(r'(?<![^\s<>()\[\]\\,;:@"\ufffd])' + ADDRESS.pattern)
# Stricter, for an address the user types: no quotes, stray dots or missing ".com".
TYPED_ADDRESS = re.compile(r'[^\s<>()\[\]\\,;:@".\ufffd]+(\.[^\s<>()\[\]\\,;:@".\ufffd]+)*'
                           r"@[^\W_]([\w-]*[^\W_])?(\.[^\W_]([\w-]*[^\W_])?)+")


@dataclass
class Mail:
    account: dict
    uid: str
    sender: str
    subject: str
    when: datetime
    validity: str = ""  # see _validity
    address: str = ""  # the sender's, if there is one to be sure of
    matched: int = 0  # emails the search found in this account, listed or not
    size: int = 0  # in bytes, or 0 if Gmail didn't say


@dataclass
class Contact:
    """Someone to write to, and the account to write from."""
    name: str
    address: str
    account: dict


class _Limit:
    """Ends a visit to Gmail that takes too long in all, even if a few bytes keep coming.

    The usual timeout can't: it starts again at every byte.
    """

    def __init__(self, seconds: float, conn=None):
        self.ends, self.conn = time.monotonic() + seconds, conn
        self.late, self.done = False, threading.Event()

    def __enter__(self):
        threading.Thread(target=self._watch, daemon=True).start()
        return self

    def __exit__(self, kind, error, trace):
        self.done.set()
        if self.late and isinstance(error, Exception):
            raise TimeoutError(TOO_SLOW) from error

    def _watch(self) -> None:
        while (left := self.ends - time.monotonic()) > 0:  # `ends` can move
            if self.done.wait(left):
                return
        self.late = True
        with suppress(AttributeError, OSError):  # not connected any more
            # The next wait for this connection fails at once, and the one going on by TIMEOUT. Shutting it
            # from here would be quicker, but can make OpenSSL fail this thread's next connection too.
            self.conn.sock.settimeout(.001)

    def connect(self, make):
        """Python gives no hold on a connection until the server has greeted it, so a late one is left behind."""
        job = Future()

        def run():
            try:
                job.set_result(make())
            except BaseException as e:
                job.set_exception(e)
        threading.Thread(target=run, daemon=True).start()
        if not wait([job], self.ends - time.monotonic()).done:
            job.add_done_callback(lambda job: job.exception() or _hang_up(job.result()))
            raise TimeoutError(TOO_SLOW)
        self.conn = job.result()
        return self.conn


def _trusted() -> ssl.SSLContext:
    """Checks that a server really is Gmail. Without this, Python's mail libraries accept any that claims to be."""
    context = ssl.create_default_context()
    if not context.get_ca_certs():  # Python from python.org has none until an extra step is run
        import certifi
        context.load_verify_locations(certifi.where())
    return context


def _open(account: dict, password: str | None = None):
    with _Limit(LIMIT) as limit:
        box = limit.connect(lambda: imaplib.IMAP4_SSL("imap.gmail.com", ssl_context=_trusted(), timeout=TIMEOUT))
        try:
            box.login(account["email"], config.secret("gmail", account["email"]) if password is None else password)
            _ok(box.select("INBOX"))
            return box
        except BaseException:
            _hang_up(box)
            raise


def _hang_up(box) -> None:
    """Without a goodbye, which could wait a long time on a dead connection."""
    with suppress(Exception):  # it's being thrown away
        box.close() if isinstance(box, smtplib.SMTP) else box.shutdown()


class _Link:
    """One account's connection, kept open between uses. Nothing is sent on it while it's idle."""

    def __init__(self, account: dict):
        self.account, self.lock, self.box, self.closed = account, threading.Lock(), None, False
        self.last_step = None  # something to do with the box after use, without holding up its user

    @contextmanager
    def use(self, fresh: bool = False):
        """The inbox, just selected. A dropped connection is replaced only here, before any real work."""
        self.lock.acquire()
        try:
            if self.box and (fresh or not self._alive()):
                self._drop()
            if not self.box:
                self.box = _open(self.account)
            with _Limit(LIMIT, self.box) as self.limit:
                yield self.box
            if self.last_step:
                threading.Thread(target=self._finish, daemon=True).start()  # and it gives back the lock
                return
        except BaseException:
            self.last_step = None
            self._drop()  # a late answer could be mistaken for the next request's
            self._release()
            raise
        self._release()

    def _finish(self) -> None:
        step, self.last_step = self.last_step, None
        try:
            with _Limit(TIMEOUT, self.box):
                step(self.box)
        except Exception:
            self._drop()
        finally:
            self._release()

    def _release(self) -> None:
        self.lock.release()
        if self.closed:
            self.close()

    def _alive(self) -> bool:
        try:
            self.box.sock.settimeout(PROBE_TIMEOUT)
            with _Limit(PROBE_TIMEOUT, self.box):
                _ok(self.box.select("INBOX"))
            self.box.sock.settimeout(TIMEOUT)
            return True
        except Exception:
            return False

    def _drop(self) -> None:
        box, self.box = self.box, None
        if box:
            _hang_up(box)

    def close(self) -> None:
        """Never waits: if the connection is in use, its user closes it when done."""
        self.closed = True
        if self.lock.acquire(blocking=False):
            try:
                self._drop()
            finally:
                self.lock.release()


_links: dict[str, _Link] = {}
_links_lock = threading.Lock()


def _link(account: dict) -> _Link:
    with _links_lock:
        return _links.setdefault(account["email"], _Link(account))


def close() -> None:
    """Close every Gmail connection. Quick, and safe at any time; the next use opens a new one."""
    with _links_lock:
        links = list(_links.values())
        _links.clear()
    for link in links:
        link.close()


def _validity(box) -> str:
    """Gmail's version of its email numbers. If it changes, a number can mean a different email.

    Empty if Gmail didn't say; then opening an email uses a new connection.
    """
    try:
        return box.response("UIDVALIDITY")[1][0].decode()
    except Exception:
        return ""


def check_login(address: str, password: str) -> None:
    _hang_up(_open({"email": address}, password))


def _ok(reply: tuple) -> list:
    status, data = reply
    if status != "OK":
        raise RuntimeError(f"Gmail refused: {one_line((data[0] or b'').decode('utf-8', 'replace'))}")
    return data


def _charset(name: str) -> str:
    for known in (name, name.lower().removeprefix("x-")):
        with suppress(LookupError, ValueError):
            found = codecs.lookup(known).name
            return WIDER.get(found, found)
    return "utf-8"


# Where text isn't the UTF-8 it should be, it is nearly always this.
codecs.register_error("or cp1252", lambda e: (e.object[e.start:e.end].decode("cp1252", "replace"), e.end))


class _Policy(email.policy.EmailPolicy):
    """Python's parser raises on some malformed headers. Salvage what it can read instead."""

    def header_fetch_parse(self, name, value):
        # In an address, a letter that is only a guess could make it someone else's.
        value = value.encode("utf-8", "surrogateescape").decode("utf-8", "or cp1252" if name.lower() == "subject" else "replace")
        value = ENCODED.sub(lambda m: "=?" + _charset(m[1]), value)
        if len(value) > LONG_FROM and name.lower() in ("from", "reply-to"):
            value = ""  # a reply is then refused, as this isn't what is written
        for attempt in (value, re.sub(r"=\?.*?\?=", "", value)):
            try:
                return super().header_fetch_parse(name, attempt)
            except Exception:
                continue
        return super().header_fetch_parse(name, "")


def _parse(raw: bytes):
    return email.message_from_bytes(raw, policy=_Policy())


def _date(msg) -> datetime:
    try:
        when = msg["Date"].datetime
        when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
        when.astimezone()  # fails for dates too extreme to show in local time
        return when
    except (AttributeError, OverflowError, TypeError, ValueError):
        return UNDATED


def _unquoted(raw: str, instead: str, addresses: bool = False) -> str:
    """Without its quoted names, or with those that start "an address"@example.com.

    A quote that is never closed stays, and is looked through only once.
    """
    return re.sub(r'"(?:\\.|[^"\\])*+("?)', lambda m: m[0] if not m[1] or addresses and raw.startswith("@", m.end())
                  else instead, raw, flags=re.S)


def _addresses(msg, field: str) -> list[Address]:
    """The usable addresses in a header, with names made safe to show and send."""
    header = msg[field]
    if header is None:
        return []
    found = [Address(one_line(a.display_name), a.username, a.domain) for a in header.addresses
             if ADDRESS.fullmatch(a.addr_spec) and a.addr_spec.isprintable()]
    if any(isinstance(d, InvalidHeaderDefect) for d in header.defects):
        # In 'boss@a.com via List <real@b.com>' Python takes the name for the address.
        raw = next(v for k, v in msg.raw_items() if k.lower() == field.lower())
        real = [a for a in re.findall(r"<([^<>]*)>", _unquoted(raw, ""))
                if ADDRESS.fullmatch(a) and a.isprintable()]
        if real and real != [a.addr_spec for a in found]:
            return [Address("", *a.rsplit("@", 1)) for a in real]
    return found


def _list_one(account: dict) -> list[Mail]:
    with _link(account).use(fresh=True) as box:
        validity = _validity(box)
        data = _ok(box.uid("SEARCH", "X-GM-RAW", f'"{IMPORTANT}"'))
        matches = (data[0] or b"").split()
        uids = matches[-PER_ACCOUNT:]
        if not uids:
            return []
        rows = _ok(box.uid("FETCH", b",".join(uids).decode(),
                           "(UID RFC822.SIZE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])"))
    found = []
    for row, after in zip(rows, [*rows[1:], None]):
        if not isinstance(row, tuple):
            continue
        about = row[0] + (after if isinstance(after, bytes) else b"")  # its number and size can come after its headers
        uid, size = re.search(rb"UID (\d+)", about), re.search(rb"RFC822\.SIZE (\d+)", about)
        if not uid:
            continue
        msg = _parse(row[1])
        people = _addresses(msg, "From")
        sender = people[0].display_name or people[0].addr_spec if people else one_line(msg["From"])
        try:
            address = people[0].addr_spec if _all_addresses(msg, "From") else ""
        except RuntimeError:
            address = ""  # it may be made up, so nobody can be written to by this name
        found.append(Mail(account, uid.group(1).decode(), sender or "(unknown sender)",
                          one_line(msg["Subject"]) or "(no subject)", _date(msg), validity,
                          address, len(matches), int(size[1]) if size else 0))
    return found


def arriving(accounts: list[dict], patience: float | None):
    """The inbox as it comes in: (emails, errors, names of the accounts still to come), the last with none.

    The first lot is newest first. An account that comes later goes below, also newest first, so the
    emails already listed keep their places and numbers. One broken account doesn't hide the rest.
    """
    pool = ThreadPoolExecutor(max_workers=max(1, len(accounts)))
    jobs = [pool.submit(_list_one, account) for account in accounts]
    pool.shutdown(wait=False)
    mails, counted, left = [], set(), set(jobs)
    while True:
        left = wait(left, return_when=FIRST_COMPLETED).not_done if left else left
        if left and not mails:
            left = wait(left, patience).not_done
        ready = [job for job in jobs if job not in left and job not in counted and not job.exception()]
        counted.update(ready)
        mails = mails + sorted((m for job in ready for m in job.result()), key=lambda m: m.when, reverse=True)
        if mails or not left:
            errors = [f"{account['label']}: {one_line(job.exception())}" for account, job in zip(accounts, jobs)
                      if job not in left and job.exception()]
            yield mails, errors, [account["label"] for account, job in zip(accounts, jobs) if job in left]
        if not left:
            return


def inbox(accounts: list[dict], show=None) -> tuple[list[Mail], list[str]]:
    """Every account's important mail and what went wrong, once all have answered or failed.

    Without `show`, all of it is newest first. With it, show(emails, errors, names still to come) is called
    with what there is while accounts are still to come: see `arriving` for the order.
    """
    for mails, errors, left in arriving(accounts, PATIENCE if show else None):
        if left:
            show(mails, errors, left)
    return mails, errors


def cut_notes(mails: list[Mail]) -> list[str]:
    """One line for each account with more emails than the list shows."""
    shown = Counter(m.account["email"] for m in mails)
    accounts = {m.account["email"]: m for m in mails}
    return [f"{m.account['label']}: newest {shown[address]} of {m.matched}"
            for address, m in accounts.items() if m.matched > PER_ACCOUNT]


def _fold(text: str) -> str:
    """For comparing names: no capitals or accents."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def find_people(mails: list[Mail], typed: str, accounts: list[dict]) -> list[Contact]:
    """Everyone the user could mean, for them to choose from; newest first.

    A whole address can be written to from any account. Anything else is looked up in the listed
    emails: each word typed must start a word of the sender's name or address.
    """
    typed = typed.strip()
    if TYPED_ADDRESS.fullmatch(typed) and typed.isprintable():
        return [Contact("", typed, account) for account in accounts]
    words = [re.compile(r"(?<![^\W_])" + re.escape(word)) for word in _fold(typed).split()]
    found = {}
    for m in mails:
        name = m.sender if m.sender != m.address else ""
        # A name can pose as an address, so what looks like an address is only compared with real ones.
        where = _fold(m.address if "@" in typed else f"{name} {m.address}")
        if m.address and words and all(word.search(where) for word in words):
            found.setdefault((m.address.lower(), m.account["email"]), Contact(name, m.address, m.account))
    if not found and "@" in typed:
        _typed_address(typed)  # says what's wrong with it
    return list(found.values())


def _piece(text: str) -> bytes:
    """One piece of base64, or the text itself if it's something added below, such as a mailing list's footer."""
    raw = text.encode("utf-8", "surrogateescape")
    data = b"".join(raw.split())
    try:
        return binascii.a2b_base64(data + b"=" * (-len(data) % 4), strict_mode=True)
    except binascii.Error:
        return raw


def _decode(part) -> str:
    data = part.get_payload(decode=True) or b""
    if part.get("Content-Transfer-Encoding", "").strip().lower() == "base64":
        pieces = re.findall(r"[^=]+=*", part.get_payload())
        if len(pieces) > 1 and pieces[1].strip():  # encoded a piece at a time, which Python garbles after the first
            data = b"".join(map(_piece, pieces))
    charset = _charset(part.get_content_charset("utf-8"))
    with suppress(LookupError, ValueError):
        if charset != "utf-8":
            return data.decode(charset, "replace")
    return data.decode("utf-8", "or cp1252")


def show_date(when: datetime, short: bool = False) -> str:
    """When an email was sent, with the year unless it's this one."""
    if when == UNDATED:
        return "-" if short else "unknown"
    when, now = when.astimezone(), datetime.now()
    if short:
        same_day = when.date() == now.date()
        return f"{when:%I:%M %p}" if same_day else f"{when:%b %d}" if when.year == now.year else f"{when:%b %Y}"
    return f"{when:%a %b %d, %I:%M %p}" if when.year == now.year else f"{when:%a %b %d %Y, %I:%M %p}"


def _inside(part) -> list | None:
    """The parts of a box that is opened for its text, or None for anything else."""
    if part.get_content_maintype() == "multipart" and part.is_multipart() and not part.is_attachment():
        return list(part.iter_parts())


def _readable(part) -> bool:
    return part.get_content_type() in ("text/plain", "text/html") and not part.is_attachment()


def _left_out(part) -> list[str]:
    """A name for everything an email holds that isn't shown, but for nameless pictures placed in its text."""
    if (parts := _inside(part)) is not None:
        if part.get_content_type() == "multipart/alternative":  # newsletters often have a third version, for Gmail's own page
            amp = [p for p in parts if p.get_content_type() == "text/x-amp-html" and not (p.is_attachment() or p.get_filename())]
            parts = [p for p in parts if p not in amp] if amp and _text(part) else parts
        return [name for p in parts for name in _left_out(p)]
    if _readable(part):
        return []
    if name := one_line(part.get_filename())[:80]:
        return [name]
    kind, main = part.get_content_type(), part.get_content_maintype()
    if main == "multipart" and not part.is_attachment():  # Python couldn't divide it, or stopped after 970 boxes in boxes
        return ["a part I can't read"] if str(part.get_payload()).strip() else []
    if main == "image" and part["Content-ID"] and not part.is_attachment():
        return []
    return [{"message/rfc822": "a forwarded email", "text/calendar": "a calendar event"}.get(
        kind, "a picture" if main == "image" else "an attachment")]


def _page(html: str) -> str:
    """A web page as text. It stops early once that is far longer than is ever shown, and then says so."""
    import html2text  # slow to load, so only when needed

    class Enough(Exception):
        pass

    class Page(html2text.HTML2Text):
        room = 10 * LONGEST  # much of it can be spaces, which are dropped later
        last, raised = "", False  # the last visible character, and whether what comes next is raised

        def handle_tag(self, tag, attrs, start):
            if tag in ("head", "title", "style", "script"):  # as in a browser: <head> hides nothing itself, and may never be closed
                self.quiet = start and tag != "head"
                return
            # It fails on a start without a value, or one too long to be a number.
            attrs = {k: v for k, v in attrs.items() if k != "start" or 0 < len(v or "") < 10}
            if start and (tag == "sup" or tag in INLINE and RAISED.search(attrs.get("style") or "")):
                self.raised = True
            super().handle_tag(tag, attrs, start)
            if tag == "img" and attrs.get("alt"):
                self.space = True
                self.handle_data(attrs["alt"])
            if tag in APART:
                self.space = True

        def handle_data(self, data, entity_char=False):
            if self.quiet:
                return
            if seen := data.strip() if data.isascii() else clean(data).strip():
                if self.raised and self.last.isdecimal() and seen[0].isdecimal():
                    data = "^" + data.lstrip()
                self.last, self.raised = seen[-1], False
            super().handle_data(data, True)  # or it escapes Markdown, as in 2026\\. and takes time squared on blank lines

        def charref(self, name):
            try:
                return super().charref(name)
            except ValueError:  # thousands of digits
                return "\ufffd"

        def o(self, data, puredata=False, force=False):
            if self.pre and not self.quiet:  # each line gets every quote and list mark again
                lines = self.room // (max(self.blockquote, 0) + len(self.list_code_indent) + 5) + 1
                if data.count("\n") >= lines:
                    super().o("\n".join(data.split("\n", lines)[:lines]), puredata, force)
                    raise Enough
            super().o(data, puredata, force)

        def outtextf(self, s):
            super().outtextf(s)
            self.room -= len(s)
            if self.room < 0:
                raise Enough

    h = Page()
    h.ignore_images = h.ignore_links = True
    h.body_width = 0
    if len(QUOTES.findall(html)) > DEEPEST:  # each level repeats its mark on every line: 68 KB became 16 MB
        html = QUOTES.sub("<br>", html)
    try:
        return _cut(clean(h.handle(html)).strip())
    except Enough:
        return _cut(clean("".join(h.outtextlist).replace("&nbsp_place_holder;", " ")).strip(), True)


def _text(part) -> str:
    """The same as _write, which is slow for a web page, so it's done once."""
    if not hasattr(part, "written"):
        part.written = _write(part)
    return part.written


def _write(part) -> str:
    """The readable text of one part: every section, but only one version of alternatives."""
    if (parts := _inside(part)) is not None:
        if part.get_content_type() == "multipart/alternative":
            parts.sort(key=lambda p: p.get_content_type() != "text/plain")
            return next(filter(None, map(_text, parts)), "")
        return "\n\n".join(filter(None, map(_text, parts)))
    if not _readable(part):
        return ""
    text = _decode(part)
    return _page(text) if part.get_content_type() == "text/html" else clean(text).strip()


def _cut(text: str, more: bool = False) -> str:
    """As much as can be shown, and a note if that isn't all, or if there was `more`."""
    text = re.sub(r"\n{3,}", "\n\n", text)
    cut = "\n".join(text[:LONGEST].split("\n", MOST_LINES)[:MOST_LINES])
    if more or len(text) > len(cut):
        return cut + "\n\n[This email is too long to show in full. Read the rest in Gmail.]"
    return text


def body_text(msg) -> str:
    text = _cut(_text(msg)) or "(no text in this email)"
    if text.startswith("(no") and any("<img" in _decode(p).lower() for p in msg.walk() if _readable(p)):
        text = "(only pictures in this email, with nothing to say what they show. Open it in Gmail.)"
    if left_out := _left_out(msg):
        more = f" and {len(left_out) - 10} more" if len(left_out) > 10 else ""
        text += f"\n\n[Not shown: {', '.join(left_out[:10])}{more}. Open it in Gmail.]"
    return text


class _Unclear(Exception):
    """Gmail's description of an email can't be relied on, so the whole email is needed."""


BASE64 = re.compile(rb"[A-Za-z0-9+/=\r\n]*")
TOKEN = re.compile(rb'\s*(?:([()])|"((?:[^"\\]|\\.)*)"|([^\s()"]+))', re.S)


def _answers(rows: list) -> list:
    """Gmail's answer as lists of byte strings, with None for NIL."""
    stack = [[]]
    for row in rows:
        line, literal = row if isinstance(row, tuple) else (row or b"", None)
        line = line.rstrip() if literal is None else re.sub(rb"\{\d+\}$", b"", line).rstrip()
        at = 0
        while at < len(line):
            if not (m := TOKEN.match(line, at)):
                raise _Unclear
            at = m.end()
            if m[1] == b"(":
                stack[-1].append([])
                stack.append(stack[-1][-1])
            elif m[1]:
                stack.pop()
                if not stack:
                    raise _Unclear
            elif m[2] is not None:
                stack[-1].append(re.sub(rb"\\(.)", rb"\1", m[2], flags=re.S))
            else:
                stack[-1].append(None if m[3].upper() == b"NIL" else m[3])
        if literal is not None:
            stack[-1].append(literal)
    if len(stack) != 1:
        raise _Unclear
    return stack[0]


def _params(items: list) -> dict:
    return {k.lower(): v for k, v in zip(items[::2], items[1::2])}


def _boundaries(shape: list) -> list:
    """Every boundary in Gmail's description, including those inside forwarded emails."""
    return [found for item in shape if isinstance(item, list) for found in _boundaries(item)] + [
        value for name, value in zip(shape, shape[1:]) if isinstance(name, bytes) and name.lower() == b"boundary"]


def _parts(shape: list, opens: tuple = ()):
    """Each single part in order: the boundaries passed to reach it, its size, and whether to skip it.

    Among the boundaries, None is the start of a forwarded email, which has headers of its own.
    """
    if isinstance(shape[0], list):
        count = next(i for i, item in enumerate(shape) if not isinstance(item, list))
        boundary = _params(shape[count + 1])[b"boundary"]
        for i, part in enumerate(shape[:count]):
            yield from _parts(part, (*(opens if i == 0 else ()), boundary))
        return
    kind, sub, encoding, size = shape[0].lower(), shape[1].lower(), (shape[5] or b"").lower(), int(shape[6])
    if kind == b"multipart":
        raise _Unclear  # Gmail couldn't divide it, but Python may
    if (kind, sub) == (b"message", b"rfc822"):
        yield from _parts(shape[8], (*opens, None))
        return
    # Files are nearly always base64. Any other kind is fetched, to be safe.
    hidden = encoding == b"base64" and (
        kind in (b"application", b"image", b"audio", b"video", b"font", b"model") or
        kind == b"text" and bool(len(shape) > 9 and shape[9] and shape[9][0].lower() == b"attachment"))
    yield opens, size, hidden and size > WORTH


class _More(Exception):
    """Bytes are needed from `missing`, which is before part `n`. That part's own section starts by `gap`."""

    def __init__(self, n: int, missing: int, gap: int = 0):
        self.n, self.missing, self.gap = n, missing, max(missing, gap)


class _Pieces:
    """An email of which only some stretches of bytes have been fetched."""

    def __init__(self):
        self.found: dict[int, bytes] = {}
        self.end = None  # where the email ends, once that has been seen

    def add(self, start: int, count: int, data) -> None:
        if not isinstance(data, bytes) or len(data) > count:
            raise _Unclear
        if len(data) < count:
            if self.end not in (None, start + len(data)):
                raise _Unclear
            self.end = start + len(data)
        self.found[start] = data

    def at(self, start: int) -> bytes:
        """Everything known from there without a break."""
        out, more, at = [], True, start
        while more:
            more = next((d[at - s:] for s, d in self.found.items() if s <= at < s + len(d)), b"")
            out.append(more)
            at += len(more)
        return b"".join(out)

    def find(self, pattern: bytes, start: int, n: int, gap: int = 0, only_here: bool = False) -> re.Match:
        """The next match, which must be followed by more or by the end of the email."""
        known = self.at(start)
        ended = start + len(known) == self.end
        m = re.compile(pattern, re.S)
        m = m.match(known) if only_here else m.search(known)
        if m and (m.end() < len(known) or ended):
            return m
        if ended or only_here and len(known) > GAP:
            raise _Unclear
        raise _More(n, start + len(known), gap)


def _line(boundary: bytes) -> bytes:
    return rb"\r\n--" + re.escape(boundary) + rb"(--)?[ \t]*(?:\r\n|\Z)"


def _skips(parts: list, pieces: _Pieces) -> list:
    """Where to skip. Every skip ends at a boundary that was really seen there, and all the rest is known."""
    skips, gap = [], 0
    at = pieces.find(rb"\r\n\r\n", 0, 0).end()
    for n, (opens, size, skip) in enumerate(parts):
        for boundary in opens:
            if boundary is None:
                at += pieces.find(rb"\r\n\r\n", at, n, gap).end()
                continue
            m = pieces.find(_line(boundary), at - 2, n, gap)
            if m[1]:
                raise _Unclear  # Gmail says there's another part
            at += m.end() - 4
            at += pieces.find(rb"\r\n\r\n", at, n, gap).end()
        gap = at + size
        if skip:
            # What can be seen of a file must be base64: anything else could hold a boundary Gmail missed.
            start = max(at, gap - GAP)
            tail = pieces.at(start)
            if start + len(tail) < gap:
                raise _More(n + 1, start + len(tail), gap)
            if not BASE64.fullmatch(pieces.at(at)[:gap - 2 - at] + tail[:gap - 2 - start]):
                raise _Unclear
            # Some servers count the line break before the boundary as part of the size.
            end = gap - 2 + pieces.find(rb"(?:..)?(" + _line([b for b in opens if b][-1]) + rb")", gap - 2, n + 1, gap, True).start(1)
            skips.append((at, end))
            at = end + 2
    if at + len(rest := pieces.at(at)) != pieces.end:  # what follows the last boundary may be shown too
        raise _More(len(parts), at + len(rest), gap)
    return skips


def _ranges(parts: list, need: _More) -> list[list[int]]:
    """What to ask for next, as [start, end]: what's missing, and where each later gap between parts should be."""
    ranges, at = [[need.missing, need.gap + 2 * GAP]], need.gap
    for n, (_, size, skip) in enumerate(parts[need.n:], 1):
        at += size
        if skip and at - GAP > ranges[-1][1]:
            ranges.append([at - GAP, 0])
        ranges[-1][1] = at + 2 * GAP + n * GAP  # the gaps passed so far have some length too
    return ranges


def _unseen(part) -> list[str]:
    """What's inside the parts that body_text never shows."""
    if (parts := _inside(part)) is not None:
        return [text for p in parts for text in _unseen(p)]
    return [] if _readable(part) else [str(p.get_payload()) for p in part.walk() if not p.is_multipart()]


def _whole(box, mail: Mail, limit: _Limit):
    limit.ends += (mail.size or 25_000_000) / SLOWEST
    rows = _ok(box.uid("FETCH", mail.uid, "(BODY.PEEK[])"))
    raw = next((r[1] for r in rows if isinstance(r, tuple)), None)
    if raw is None:
        raise RuntimeError("That email is no longer in the inbox.")
    return _parse(raw)


def _without_files(box, mail: Mail, limit: _Limit):
    """The email with its big unshown parts left empty, or all of it if it's unclear which those are."""
    pieces = _Pieces()

    def ask(ranges, also="") -> dict:
        limit.ends += sum(end - start for start, end in ranges) / SLOWEST
        wanted = " ".join(f"BODY.PEEK[]<{start}.{end - start}>" for start, end in ranges)
        status, rows = box.uid("FETCH", mail.uid, f"(UID {also}{wanted})")
        if status != "OK":
            raise _Unclear
        found = {}
        for row in _answers(rows):
            row = dict(zip(row[::2], row[1::2])) if isinstance(row, list) else {}
            if row.get(b"UID") == mail.uid.encode():
                found |= row
        for start, end in ranges:
            pieces.add(start, end - start, found.get(b"BODY[]<%d>" % start))
        return found

    try:
        shape = ask([[0, FIRST]], "BODYSTRUCTURE ")[b"BODYSTRUCTURE"]
        parts, boundaries = list(_parts(shape)), _boundaries(shape)
        if not any(skip for *_, skip in parts) or len(parts) > 100 or len(set(boundaries)) < len(boundaries):
            raise _Unclear
        mark = secrets.token_hex(16)  # stands in for each skipped part
        if not parts[0][0]:  # the whole email is one file
            raw = pieces.at(0)[:pieces.find(rb"\r\n\r\n", 0, 0).end()] + mark.encode()
            skips = [None]
        else:
            for _ in range(5):
                try:
                    skips = _skips(parts, pieces)
                    break
                except _More as need:
                    ask(_ranges(parts, need))
            else:
                raise _Unclear
            raw, at = b"", 0
            for start, stop in skips:
                raw += pieces.at(at)[:start - at] + mark.encode()
                at = stop
            raw += pieces.at(at)
        msg = _parse(raw)
        # Python must agree with Gmail: each skipped part is inside one that's never shown, and there's
        # no way of dividing the email that Gmail didn't mention, as it could divide a skipped part.
        if "".join(_unseen(msg)).count(mark) != len(skips):
            raise _Unclear
        if any(b and b.encode() not in boundaries for b in (part.get_boundary() for part in msg.walk())):
            raise _Unclear
        return msg
    except (_Unclear, _More, LookupError, TypeError, ValueError, AttributeError, RuntimeError):
        return _whole(box, mail, limit)


def _fetch(link: _Link, mail: Mail, how):
    with link.use(fresh=not mail.validity) as box:
        if mail.validity and _validity(box) != mail.validity:
            raise RuntimeError("Gmail has renumbered this inbox. Type open gmail to load it again.")
        msg = how(box, mail, link.limit)
        link.last_step = lambda box: box.uid("STORE", mail.uid, "+FLAGS.SILENT", r"(\Seen)")
    return msg


def read(mail: Mail):
    """The email, for body_text and build_reply. Big files in it may be left empty; neither uses them.

    Like Gmail, opening it marks it read, but only once it has arrived. That's done after this returns,
    and if it fails the email just stays unread.
    """
    link = _link(mail.account)
    if mail.size > BIG:
        try:
            return _fetch(link, mail, _without_files)
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error:
            if link.closed:
                raise  # the user has left Gmail
            # Gmail didn't understand the question, so ask the simple one on a new connection
    return _fetch(link, mail, _whole)


def _all_addresses(msg, field: str) -> list[Address]:
    """Like _addresses, for sending: an error unless they are exactly the ones written in the header.

    In a badly written one, Python can miss some, or make up others from the words around them.
    """
    found = _addresses(msg, field)
    raw = " ".join(str(v) for k, v in msg.raw_items() if k.lower() == field.lower())
    raw = raw.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    raw = re.sub(r"\([^()]*\)", " ", _unquoted(raw, " ", True))  # quoted names and comments
    raw = re.sub(r"(?:^|(?<=[,;:<>]))[^,;:<>]+(?=<)", " ", raw)  # other names
    raw = re.sub(" ?@ ?", "@", " ".join(raw.split()))
    if {m[0].lower() for m in WRITTEN.finditer(raw)} != {a.addr_spec.lower() for a in found}:
        raise RuntimeError("There's no address I can be sure of in this email, so I won't guess. "
                           "Reply to it in Gmail.")
    return found


def _recipients(account: dict, original) -> list[Address]:
    def others(people):
        return [p for p in people if p.addr_spec.lower() != account["email"].lower()]
    sender = _addresses(original, "From")
    mine = sender and not others(sender)  # I sent it, so reply to the people I sent it to
    reply_to = _all_addresses(original, "Reply-To")
    if to := others(reply_to) if mine else reply_to:
        return to
    sender = _all_addresses(original, "From")
    return mine and others(_all_addresses(original, "To")) or sender


def _typed_address(typed: str) -> Address:
    """The one address typed, exactly as typed, or a plain error. Nothing is repaired or guessed."""
    typed = typed.strip()
    if not (TYPED_ADDRESS.fullmatch(typed) and typed.isprintable()):
        raise ValueError(f"{one_line(typed)[:60]!r} isn't an email address. "
                         "Type one whole address, such as sam@example.com")
    return Address("", *typed.rsplit("@", 1))


def _compose(account: dict, to: list[Address], subject: str, text: str) -> EmailMessage:
    # Python encodes long Message-IDs to fit 78 columns, which breaks threading.
    msg = EmailMessage(policy=email.policy.default.clone(max_line_length=998))
    msg["From"] = account["email"]
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=account["email"].split("@")[1])
    msg.set_content(text)
    return msg


def build_new(account: dict, to: str, subject: str, text: str) -> EmailMessage:
    """A new email to one address. ValueError, in plain words, if the address is no good."""
    return _compose(account, [_typed_address(to)], one_line(subject), text)


def build_reply(account: dict, original, text: str) -> EmailMessage:
    to = _recipients(account, original)
    if not to:
        raise RuntimeError("This email has no address to reply to.")
    subject = one_line(original["Subject"])
    msg = _compose(account, to, subject if subject.lower().startswith("re:") else f"Re: {subject}", text)
    mid = one_line(original["Message-ID"])
    if mid and mid.isascii():  # Gmail can't send any other kind
        msg["In-Reply-To"] = mid
        msg["References"] = " ".join([x for x in one_line(original["References"]).split() if x.isascii()] + [mid])
    return msg


class PartlySent(RuntimeError):
    """Gmail took the message for some recipients only. Sending it again would give them a second copy."""


class MaybeSent(RuntimeError):
    """The connection failed after the message was handed over, so nobody knows if it was sent."""


def send(account: dict, msg: EmailMessage) -> None:
    """Send once, never retrying. Any error but PartlySent and MaybeSent means nothing was sent."""
    password = config.secret("gmail", account["email"])
    with _Limit(LIMIT) as limit:
        s = limit.connect(lambda: smtplib.SMTP_SSL(
            "smtp.gmail.com", context=_trusted(), timeout=20,
            local_hostname="[127.0.0.1]"))  # otherwise it gives this Mac's name
    handed_over = False
    get_reply = s.getreply

    def watched_reply():
        nonlocal handed_over
        reply = get_reply()
        handed_over = handed_over or reply[0] == 354  # "go ahead": the message itself comes next
        return reply
    s.getreply = watched_reply
    try:
        with _Limit(LIMIT, s):
            s.login(account["email"], password)
        try:
            with _Limit(LIMIT + len(msg.get_payload() or "") / SLOWEST, s):
                refused = s.send_message(msg)
        except Exception as e:
            said_no = isinstance(e, smtplib.SMTPDataError) and 400 <= e.smtp_code < 600
            if handed_over and not said_no:
                raise MaybeSent("The connection failed while sending, so this email may have been sent. "
                                "Check Sent in Gmail before trying again") from e
            raise
        with suppress(OSError), _Limit(PROBE_TIMEOUT, s):  # already sent, so a failed goodbye must not look like a failed send
            s.quit()
    finally:
        s.close()
    if refused:
        raise PartlySent(f"to {', '.join(refused)}, which Gmail refused. The others did get it")
