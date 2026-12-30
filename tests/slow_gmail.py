"""A pretend Gmail on this Mac, for test_mail_slow.py and bench/bench.py. It can be slow, wrong or cut off.

It splits emails into parts with its own few lines, not Python's email package, because the app is
checked against Python's reading of the same email.
"""
import re
import socket
import threading
import time

BLANK = b"\r\n\r\n"


# ---- describing an email, as RFC 3501 says ----
def _fields(part: bytes) -> tuple[dict, bytes]:
    if part.startswith(b"\r\n"):
        return {}, part[2:]
    head, _, body = part.partition(BLANK)
    lines = re.sub(rb"\r\n[ \t]+", b" ", head).split(b"\r\n")
    return {k.strip().lower(): v.strip() for k, _, v in (line.partition(b":") for line in reversed(lines))}, body


def _params(value: bytes) -> dict:
    return {k.lower(): quoted or bare for k, quoted, bare in
            re.findall(rb';\s*([^\s=;"]+)=(?:"([^"]*)"|([^\s;]*))', value)}


def _string(value) -> bytes:
    if value is None:
        return b"NIL"
    if re.search(rb'[^ -~]|["\\]', value) or len(value) % 7 == 3:  # any string may come as a literal
        return b"{%d}\r\n%s" % (len(value), value)
    return b'"%s"' % value


def _list(params: dict) -> bytes:
    return b"(%s)" % b" ".join(_string(x) for pair in params.items() for x in pair) if params else b"NIL"


def structure(part: bytes, default=b"text/plain") -> bytes:
    fields, body = _fields(part)
    kind = fields.get(b"content-type", default)
    params = _params(kind)
    main, _, sub = kind.partition(b";")[0].strip().lower().partition(b"/")
    where = fields.get(b"content-disposition")
    disposition = b"(%s %s)" % (_string(where.partition(b";")[0].strip()), _list(_params(where))) if where else b"NIL"
    if main == b"multipart" and params.get(b"boundary"):
        line = rb"(?:\A|\r\n)--" + re.escape(params[b"boundary"]) + rb"(--)?[ \t]*(?=\r\n|\Z)"
        marks = list(re.finditer(line, body))
        closing = next((i for i, m in enumerate(marks) if m[1]), len(marks))
        ends = [m.start() for m in marks] + [len(body)]
        inside = [body[marks[i].end() + 2:ends[i + 1]] for i in range(closing)]
        if inside:
            kinds = b"message/rfc822" if sub == b"digest" else b"text/plain"
            return b"(%s %s %s %s NIL)" % (b"".join(structure(p, kinds) for p in inside), _string(sub),
                                          _list(params), disposition)
    encoding = fields.get(b"content-transfer-encoding", b"7BIT")
    out = [_string(main), _string(sub), _list(params), _string(fields.get(b"content-id")), b"NIL",
           _string(encoding), b"%d" % len(body)]
    if main == b"message" and sub == b"rfc822":
        out += [b"(NIL NIL NIL NIL NIL NIL NIL NIL NIL NIL)", structure(body), b"%d" % body.count(b"\r\n")]
    elif main == b"text":
        out.append(b"%d" % body.count(b"\r\n"))
    return b"(%s NIL %s)" % (b" ".join(out), disposition)


class Gmail:
    """`emails` is number -> whole email. `trip` is seconds per command, `rate` bytes a second."""

    def __init__(self, emails: dict[int, bytes], trip: float = 0, rate: float = 0, tls=None):
        self.emails, self.trip, self.rate, self.tls = emails, trip, rate, tls
        self.log, self.seen, self.sent = [], [], 0
        self.describe = structure
        self.change = lambda command, answer: answer  # to lie, refuse (None) or hang up (raise)
        self.bad = None  # text of a command that isn't understood
        self.drip = None  # a command answered with one byte at a time
        self.pause = .02  # seconds between those bytes
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self.listener.close()

    def _accept(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            if self.tls:
                conn = self.tls.wrap_socket(conn, server_side=True)
            with conn, conn.makefile("rb") as lines:
                self._answer(conn, "GREETING", b"* OK ready\r\n")
                for line in lines:
                    self._talk(conn, line.decode().rstrip("\r\n"))
        except OSError:
            pass

    def _answer(self, conn, command, data):
        time.sleep(self.trip)
        if self.drip and self.drip in command:
            for i in range(len(data)):
                conn.sendall(data[i:i + 1])
                time.sleep(self.pause)
            return
        start = time.perf_counter()
        for i in range(0, len(data), 16384):
            conn.sendall(data[i:i + 16384])
            self.sent += len(data[i:i + 16384])
            if self.rate:
                time.sleep(max(0, start + (i + 16384) / self.rate - time.perf_counter()))

    def _talk(self, conn, line):
        tag, command = line.split(" ", 1)
        out = b""
        if command.startswith("CAPABILITY"):
            out = b"* CAPABILITY IMAP4REV1\r\n"
        elif command.startswith("SELECT"):
            out = b"* %d EXISTS\r\n* OK [UIDVALIDITY 7] ok\r\n" % len(self.emails)
        elif command.startswith("UID SEARCH"):
            out = b"* SEARCH %s\r\n" % b" ".join(b"%d" % n for n in self.emails)
        elif command.startswith("UID FETCH"):
            _, _, numbers, items = command.split(" ", 3)
            out = b"".join(self._row(int(n), items) for n in numbers.split(",") if int(n) in self.emails)
        elif command.startswith("UID STORE"):
            self.seen.append(int(command.split()[2]))
        self.log.append(command.split("LOGIN")[0] or "LOGIN")
        out = self.change(command, out)
        end = b" NO refused\r\n" if out is None else b" OK done\r\n"
        if self.bad and self.bad in command:
            out, end = b"", b" BAD what?\r\n"
        self._answer(conn, command, (out or b"") + tag.encode() + end)

    def _row(self, number, items):
        raw = self.emails[number]
        out = [b"UID %d" % number]
        if "RFC822.SIZE" in items:
            out.append(b"RFC822.SIZE %d" % len(raw))
        if "BODYSTRUCTURE" in items:
            out.append(b"BODYSTRUCTURE " + self.describe(raw))
        if "HEADER.FIELDS" in items:
            head = raw.partition(BLANK)[0] + BLANK
            out.append(b"BODY[HEADER.FIELDS (FROM SUBJECT DATE)] {%d}\r\n%s" % (len(head), head))
        for peek, start, count in re.findall(r"BODY(\.PEEK)?\[\](?:<(\d+)\.(\d+)>)?", items):
            data = raw[int(start):int(start) + int(count)] if count else raw
            out.append(b"BODY[]%s {%d}\r\n%s" % (b"<%s>" % start.encode() if count else b"", len(data), data))
            if not peek:
                self.seen.append(number)
        return b"* %d FETCH (%s)\r\n" % (number, b" ".join(out))


# ---- emails to open ----
def with_attachments(size: int, files: int = 1) -> bytes:
    """An ordinary email of about `size` bytes: text and HTML, then base64 files."""
    head = (b"From: Sam <sam@example.com>\r\nTo: me@example.com\r\nSubject: Photos\r\nMessage-ID: <p@example.com>\r\n"
            b"MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=\"000000000000aa\"\r\n\r\n"
            b"--000000000000aa\r\nContent-Type: multipart/alternative; boundary=\"000000000000bb\"\r\n\r\n"
            b"--000000000000bb\r\nContent-Type: text/plain; charset=\"UTF-8\"\r\n\r\nHere they are.\r\n\r\n"
            b"--000000000000bb\r\nContent-Type: text/html; charset=\"UTF-8\"\r\n\r\n<p>Here they are.</p>\r\n\r\n"
            b"--000000000000bb--\r\n")
    lines = (size - len(head)) // files // 78
    for i in range(files):
        head += (b"--000000000000aa\r\nContent-Type: image/jpeg; name=\"photo %d.jpg\"\r\n"
                 b"Content-Disposition: attachment; filename=\"photo %d.jpg\"\r\n"
                 b"Content-Transfer-Encoding: base64\r\nContent-ID: <f_%d>\r\nX-Attachment-Id: f_%d\r\n\r\n"
                 % (i, i, i, i)) + b"/9j4" * 19 + (b"\r\n" + b"/9j4" * 19) * (lines - 1) + b"\r\n"
    return head + b"--000000000000aa--\r\n"


def long_text(size: int) -> bytes:
    """One part, all of it text, so nothing can be skipped."""
    head = b"From: Sam <sam@example.com>\r\nSubject: Long\r\nContent-Type: text/plain\r\n\r\n"
    return head + b"All of this is text, so it is all needed.\r\n" * ((size - len(head)) // 43)
