"""Repeatable speed benchmark. Uses only fake accounts, a fake Keychain and generated data.

    python bench/bench.py                          measure this checkout
    python bench/bench.py --compare OTHER_TREE     alternate runs with another checkout ("before")
    python bench/bench.py --only calendar --runs 20 --json out.json

Every sample is a fresh process, so "first" includes any imports the action triggers and "again"
doesn't. Trees alternate run by run, so background load hits both about equally. The first run of
each tree is thrown away because it may be compiling bytecode. Every child process refuses all
network access and gets an in-memory Keychain and a temporary settings folder.

Startup is timed through a real pseudo-terminal until the command prompt is painted; that the
prompt works is then checked by typing quit. The rest runs headless inside Textual, so the
terminal emulator's own drawing time is not included. The mail delays are assumptions, not
measurements of Gmail: see DELAY.
"""
import argparse
import json
import os
import pty
import random
import select
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ACCOUNTS, PER_ACCOUNT = 3, 25
DELAY = {"connect": .09, "login": .25, "select": .08, "search": .12, "fetch": .15, "logout": .04}
TODAY = date(2026, 12, 26)
PROMPT = b"pen gmail, open weather"  # the first letter sits under the cursor, so it's styled apart
# The "slow" scenario: real imaplib, talking to tests/slow_gmail.py on this Mac.
TRIP, RATE = .2, 1_000_000  # seconds per command, bytes a second
NETWORK = .2  # seconds for each calendar or weather request, also an assumption
GRIDS = {f"calendars-{n}x{size}": (n, size) for size in (100, 5000) for n in (1, 3, 6)}  # files x events in each
SCENARIOS = ("floor", "help", "prompt", "gmail", "gmail0", "open", "html", "calendar", "list", "weather", "today", *GRIDS)
SLOW = "slow"  # takes about two minutes a run, so only when asked for
GUARD = '''
import sys
def _hook(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        where = args[1] if event == "socket.connect" else args[0]
        local = isinstance(where, (str, bytes)) if event == "socket.connect" else where == "127.0.0.1"
        if not (local or event == "socket.connect" and where[0] == "127.0.0.1"):
            raise RuntimeError("benchmark tried to use the network: " + event)
sys.addaudithook(_hook)
'''
KEYRING = '''
from keyring.backend import KeyringBackend
class Fake(KeyringBackend):
    priority = 1
    def get_password(self, service, name): return "https://calendar.example/" + name
    def set_password(self, *a): raise RuntimeError("benchmark tried to save a secret")
    delete_password = set_password
'''
RUN_MAIN = ("import bench_guard, os, mini_terminal; "
            "assert mini_terminal.__file__.startswith(os.environ['BENCH_TREE'] + os.sep), 'wrong checkout'; "
            "from mini_terminal.cli import main; main()")


# ---- generated data ----
def html_email(blocks: int = 1500) -> bytes:
    """A newsletter-like message: nested tables, inline styles, links. About 1 MB."""
    rng = random.Random(1)
    words = "update team project invoice meeting release summer travel offer café notes".split()
    style = 'style="font-family:Arial,sans-serif;font-size:14px;line-height:20px;color:#333333"'
    rows = []
    for i in range(blocks):
        text = " ".join(rng.choices(words, k=35))
        rows.append(f'<tr><td {style}><table width="100%"><tr><td {style}><h3>Item {i}</h3>'
                    f'<p {style}>{text} &amp; <b>{rng.choice(words)}</b> '
                    f'<a href="https://example.com/{i}?utm_source=x">read more</a></p>'
                    f'</td></tr></table></td></tr>')
    html = f"<html><head><style>p{{margin:0}}</style></head><body><table>{''.join(rows)}</table></body></html>"
    head = ("From: News <news@example.com>\r\nTo: me@example.com\r\nSubject: Digest\r\n"
            "Message-ID: <n@example.com>\r\nDate: Fri, 25 Dec 2026 10:00:00 -0800\r\n"
            "MIME-Version: 1.0\r\nContent-Type: text/html; charset=utf-8\r\n"
            "Content-Transfer-Encoding: 8bit\r\n\r\n")
    return (head + html).encode()


def calendar_file(total: int = 5000, recurring: int = 400, seed: int = 2) -> bytes:
    """Google-style export: five years of single events plus open-ended repeating ones."""
    rng = random.Random(seed)
    out = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//bench//EN",
           "X-WR-TIMEZONE:America/Los_Angeles", "BEGIN:VTIMEZONE",
           "TZID:America/Los_Angeles", "BEGIN:DAYLIGHT", "TZOFFSETFROM:-0800", "TZOFFSETTO:-0700",
           "TZNAME:PDT", "DTSTART:19700308T020000", "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU",
           "END:DAYLIGHT", "BEGIN:STANDARD", "TZOFFSETFROM:-0700", "TZOFFSETTO:-0800",
           "TZNAME:PST", "DTSTART:19701101T020000", "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU",
           "END:STANDARD", "END:VTIMEZONE"]
    for i in range(total):
        day = TODAY - timedelta(days=rng.randint(30, 1460) if i < recurring else rng.randint(-365, 1460))
        start = datetime(day.year, day.month, day.day, rng.randint(8, 19), rng.choice((0, 30)))
        tz = "TZID=America/Los_Angeles"
        out += ["BEGIN:VEVENT", f"UID:{i}@example.com", "DTSTAMP:20261226T000000Z",
                f"SUMMARY:Event {i}", "LOCATION:Room 12", "DESCRIPTION:Agenda and notes " + "x" * 60,
                "STATUS:CONFIRMED"]
        if i % 10 == 9:
            out += [f"DTSTART;VALUE=DATE:{day:%Y%m%d}", f"DTEND;VALUE=DATE:{day + timedelta(days=1):%Y%m%d}"]
        else:
            out += [f"DTSTART;{tz}:{start:%Y%m%dT%H%M%S}", f"DTEND;{tz}:{start + timedelta(hours=1):%Y%m%dT%H%M%S}"]
        if i < recurring:
            out.append("RRULE:FREQ=" + ("DAILY" if i % 40 == 0 else "MONTHLY" if i % 5 == 0 else "WEEKLY"))
            if i % 10 != 9:
                out.append(f"EXDATE;{tz}:{start + timedelta(days=7):%Y%m%dT%H%M%S}")
        out.append("END:VEVENT")
    # Google folds long lines at 75 bytes.
    return "\r\n".join([line[:75] + "".join("\r\n " + line[i:i + 74] for i in range(75, len(line), 74))
                        for line in [*out, "END:VCALENDAR", ""]]).encode()


def fake_imap(delay: dict, full: bytes | None = None):
    header = ("From: Person {0} <p{0}@example.com>\r\nSubject: =?utf-8?q?Hello_caf=C3=A9_{0}?=\r\n"
              "Date: Fri, 25 Dec 2026 10:{0:02}:00 -0800\r\n\r\n")
    full = full or html_email()

    class Box:
        sock = type("Sock", (), {"settimeout": lambda self, seconds: None})()
        def __init__(self, *a, **k): self.wait("connect")
        def wait(self, step): time.sleep(delay.get(step, 0))
        def login(self, *a): self.wait("login")
        def logout(self): self.wait("logout")
        def shutdown(self): pass
        def response(self, code): return code, [b"1"]

        def select(self, *a, **k):
            self.wait("select")
            return "OK", [b"25"]

        def uid(self, command, *args):
            if command == "SEARCH":
                self.wait("search")
                return "OK", [b" ".join(b"%d" % i for i in range(1, PER_ACCOUNT + 1))]
            self.wait("fetch")
            if "HEADER" not in args[1]:
                return "OK", [(b"1 (UID 1 BODY[] {1}", full), b")"]
            return "OK", [x for i in range(1, PER_ACCOUNT + 1)
                          for x in ((b"%d (UID %d BODY[] {1}" % (i, i), header.format(i).encode()), b")")]
    return Box


def fake_web(files: list[bytes]) -> None:
    """Answer every request after a delay, below httpx, so what httpx itself costs still counts."""
    def respond(self, request):
        import httpx
        time.sleep(NETWORK)
        if request.url.host == "calendar.example":
            return httpx.Response(200, content=files[int(request.url.path.rpartition(":c")[2])])
        now = {"temperature_2m": 60, "apparent_temperature": 60, "weather_code": 1}
        hours = {k: [50] * 24 for k in ("temperature_2m", "precipitation_probability", "wind_speed_10m")}
        return httpx.Response(200, json={"current": now, "hourly": hours | {
            "weather_code": [1] * 24, "time": [f"2026-12-26T{h:02}:00" for h in range(24)]}})

    class Patch:  # httpx must not be loaded before the app asks for it, so wait for that import
        def find_spec(self, name, path=None, target=None):
            if name != "httpx":
                return None
            sys.meta_path.remove(self)
            import importlib.util
            spec = importlib.util.find_spec(name)
            run = spec.loader.exec_module

            def exec_module(module):
                run(module)
                module.HTTPTransport.handle_request = respond
            spec.loader.exec_module = exec_module
            return spec
    sys.meta_path.insert(0, Patch())


# ---- one sample, in its own process ----
def slow_sample() -> dict:
    """Seconds from choosing an email to having its text, over a slow connection. No screen."""
    import imaplib
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))
    import slow_gmail
    from mini_terminal import mail
    emails = {"100 KB": slow_gmail.with_attachments(100_000), "5 MB": slow_gmail.with_attachments(5_000_000),
              "25 MB": slow_gmail.with_attachments(25_000_000),
              "25 MB, 20 files": slow_gmail.with_attachments(25_000_000, 20),
              "5 MB, all text": slow_gmail.long_text(5_000_000)}
    server = slow_gmail.Gmail(dict(enumerate(emails.values(), 1)), TRIP, RATE)
    mail.imaplib.IMAP4_SSL = lambda *a, **k: imaplib.IMAP4("127.0.0.1", server.port)
    out = {}

    def timed(name, fn):
        start = time.perf_counter()
        result = fn()
        out[name] = (time.perf_counter() - start) * 1000
        return result
    listed, errors = timed("slow: list 5 emails", lambda: mail.inbox([{"label": "a", "email": "a@example.com"}]))
    assert not errors
    mail.body_text(mail.read(listed[0]))  # so imports don't count
    time.sleep(.5)
    for number, (name, raw) in enumerate(emails.items(), 1):
        before = server.sent
        item = next(m for m in listed if m.uid == str(number))
        text = timed(f"slow: open {name}", lambda: mail.body_text(mail.read(item)))
        out[f"slow: KB received, {name}"] = (server.sent - before) / 1000
        assert text == mail.body_text(mail._parse(raw))
        time.sleep(.5)  # let it be marked read, as a person reading would
    return out


async def painted(app) -> None:
    """Wait until pending changes have been laid out and drawn."""
    import asyncio
    done = asyncio.Event()
    app.call_after_refresh(done.set)
    await done.wait()


async def sample(scenario: str) -> dict:
    import asyncio
    from mini_terminal import app as app_module, cal, config, mail
    files, size = GRIDS.get(scenario, (0, 0))
    config.save({"accounts": [{"label": f"acct{i}", "email": f"me{i}@example.com"} for i in range(ACCOUNTS)],
                 "calendars": [{"label": f"c{i}"} for i in range(files)] or [{"label": "school"}],
                 "city": {"name": "X", "lat": 1, "lon": 2}})
    short = b"From: p@example.com\r\nSubject: Hi\r\n\r\nShort" if scenario == "open" else None
    mail.imaplib.IMAP4_SSL = fake_imap(DELAY if scenario in ("gmail", "open") else {}, short)
    out = {}
    if scenario == SLOW:
        return slow_sample()
    if scenario == "calendar":
        ics = calendar_file()

        def fetch(url):
            import httpx  # noqa: F401  the real fetch needs it, so its import counts too
            return ics
        cal.fetch = fetch
        agenda = cal.agenda
        cal.agenda = lambda calendars: agenda(calendars, TODAY)

    if scenario == "today":
        from mini_terminal import today
        mail.imaplib.IMAP4_SSL = fake_imap(DELAY)
        fake_web([calendar_file(5000, 400, 0)])
        config.save(config.load() | {"calendars": [{"label": "c0"}]})
        rest = today.rest_of_day
        today.PARTS["Calendar"] = lambda cfg: rest(cfg, datetime(2026, 12, 26, 8))
    if files or scenario == "weather":
        fake_web([calendar_file(size, size * 8 // 100, seed) for seed in range(files)])
        agenda, free = cal.agenda, cal.free
        cal.agenda = lambda calendars, today=None, days=2: agenda(calendars, TODAY, days)
        cal.free = lambda calendars: free(calendars, datetime(2026, 12, 26, 8))

    app = app_module.MiniTerminal()
    async with app.run_test(size=(120, 40)) as pilot:
        async def timed(name, action, ready):
            start = time.perf_counter()
            action()
            while not ready():
                await asyncio.sleep(.001)
            await painted(app)
            out[name] = (time.perf_counter() - start) * 1000

        async def steps(name, count):
            wall, cpu = [], time.process_time()
            for _ in range(count):
                start = time.perf_counter()
                app.move(1)
                await painted(app)
                wall.append((time.perf_counter() - start) * 1000)
            out[f"{name}, wall"] = statistics.median(wall)
            out[f"{name}, CPU"] = (time.process_time() - cpu) * 1000 / count

        await pilot.pause()
        if files or scenario == "weather":
            where = f"{files} x {size} events" if files else "weather"
            for name, sign, when in (("weather", "Next 24", "first"), ("weather", "Next 24", "again")) if not files else (
                    ("calendar", "Tomorrow,", "first"), ("week", "Friday January 1", "next"),
                    ("free", "Between", "next"), ("calendar", "Tomorrow,", "again")):
                cpu = time.process_time()
                await timed(f"{where}: open {name}, {when}", lambda: app.run_command(f"open {name}"),
                            lambda: sign in str(app.query_one("#text").render()))
                out[f"{where}: open {name}, {when}, CPU"] = (time.process_time() - cpu) * 1000
                assert "!" not in str(app.query_one("#text").render())
                app.go_home()
                await painted(app)
        elif scenario == "today":
            for when in ("first", "again"):
                cpu, begun, got_part = time.process_time(), time.perf_counter(), app.got_part

                def note(part, text):
                    out[f"open today, {when}: {part} is there after"] = (time.perf_counter() - begun) * 1000
                    got_part(part, text)
                app.got_part = note
                await timed(f"open today, {when}", lambda: app.run_command("open today"),
                            lambda: len(app.parts) == len(today.PARTS))
                app.got_part = got_part
                out[f"open today, {when}, CPU"] = (time.process_time() - cpu) * 1000
                assert "!" not in str(app.query_one("#text").render())
                app.go_home()
                await painted(app)
        elif scenario == "calendar":
            loaded = lambda: "Today," in str(app.query_one("#text").render())
            for name in ("open calendar, first", "open calendar, again"):
                await timed(name, lambda: app.run_command("open calendar"), loaded)
                assert "Event" in str(app.query_one("#text").render())
                app.go_home()
                await painted(app)
        else:
            label = {"gmail": "open gmail, simulated delay", "gmail0": "open gmail, no delay"}.get(scenario)
            await timed(f"{label}, first", lambda: app.run_command("open gmail"), app.list_showing)
            assert len(app.mails) == ACCOUNTS * PER_ACCOUNT
            if label:
                app.go_home()
                await painted(app)
                await timed(f"{label}, again", lambda: app.run_command("open gmail"), app.list_showing)
            else:
                out.clear()
                if scenario == "open":
                    for name in ("first", "again"):
                        await timed(f"open short email, simulated delay, {name}",
                                    lambda: app.run_command("1"), lambda: app.reading)
                        assert "Short" in str(app.query_one("#text").render())
                        app.action_back()
                        await painted(app)
                elif scenario == "list":
                    await steps("list: one step down", len(app.mails) - 1)
                    assert app.query_one("#list").highlighted == len(app.mails) - 1
                else:
                    await timed("open 1 MB HTML email, first", lambda: app.run_command("1"), lambda: app.reading)
                    page = str(app.query_one("#text").render())
                    assert "Item 0" in page and "too long to show in full" in page
                    app.action_back()
                    await painted(app)
                    await timed("open 1 MB HTML email, again", lambda: app.run_command("1"), lambda: app.reading)
                    await steps("scroll that email one step", 40)
                    assert app.query_one("#page").scroll_y == 80

    # Where the time goes, called directly without the UI.
    def stage(name, fn):
        start = time.perf_counter()
        result = fn()
        out[name] = (time.perf_counter() - start) * 1000
        return result
    if scenario == "calendar":
        stage("  calendar: read the file, no screen", lambda: cal.read_spans(ics, TODAY))
    elif scenario == "html":
        raw = html_email()
        msg = stage("  email: parse message", lambda: mail._parse(raw))
        text = stage("  email: HTML to text (body_text)", lambda: mail.body_text(msg))
        stage("  email: of which clean()", lambda: mail.clean(text))
    return out


# ---- timing from outside ----
def start_to_prompt(env: dict, cwd: str) -> dict:
    main, side = pty.openpty()
    import fcntl
    import struct
    import termios
    fcntl.ioctl(side, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    start = time.perf_counter()
    child = subprocess.Popen([sys.executable, "-c", RUN_MAIN], env=env, cwd=cwd,
                             stdin=side, stdout=side, stderr=side, start_new_session=True)
    os.close(side)
    seen, took = b"", None
    try:
        while child.poll() is None and time.perf_counter() - start < 60:
            if not select.select([main], [], [], .05)[0]:
                continue
            try:
                seen += os.read(main, 65536)
            except OSError:
                break
            if took is None and PROMPT in seen:
                took = (time.perf_counter() - start) * 1000
                os.write(main, b"quit\r")
        code = child.wait(5)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        os.close(main)
    if took is None or code:
        raise RuntimeError(f"the app didn't start and quit cleanly (exit {code}): {seen[-800:]!r}")
    return {"start to prompt": took}


def run_once(scenario: str, tree: Path) -> dict:
    with tempfile.TemporaryDirectory() as home:
        Path(home, "bench_guard.py").write_text(GUARD)
        Path(home, "bench_keyring.py").write_text(KEYRING)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "TEXTUAL"))}
        env |= {"MINI_TERMINAL_HOME": home, "HOME": home, "PYTHONPATH": f"{tree}{os.pathsep}{home}",
                "PYTHON_KEYRING_BACKEND": "bench_keyring.Fake", "TERM": "xterm-256color",
                "TZ": "America/Los_Angeles", "BENCH_TREE": str(tree)}
        if scenario == "prompt":
            return start_to_prompt(env, home)
        command = {"floor": [sys.executable, "-c", "pass"],
                   "help": [sys.executable, "-c", RUN_MAIN, "help"],
                   }.get(scenario, [sys.executable, __file__, "--sample", scenario])
        start = time.perf_counter()
        done = subprocess.run(command, env=env, cwd=home, capture_output=True, text=True, timeout=180)
        took = (time.perf_counter() - start) * 1000
        if done.returncode:
            raise RuntimeError(f"{scenario} failed:\n{done.stdout[-1000:]}{done.stderr[-3000:]}")
        if scenario == "help":
            assert "mt add-gmail" in done.stdout
        if scenario in ("floor", "help"):
            return {{"floor": "python -c pass (floor)", "help": "mt help"}[scenario]: took}
        result = json.loads(done.stdout.splitlines()[-1])
        assert Path(result.pop("tree")) == tree, "measured the wrong checkout"
        return result


def spread(values: list[float]) -> str:
    low, _, high = statistics.quantiles(values, n=4, method="inclusive")
    return f"{statistics.median(values):8.1f}  [{low:.1f}-{high:.1f}; {min(values):.1f}-{max(values):.1f}]"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--runs", type=int, default=10)
    p.add_argument("--compare", type=Path, help="another checkout, shown as 'before'")
    p.add_argument("--only", nargs="+", choices=(*SCENARIOS, SLOW), default=SCENARIOS)
    p.add_argument("--json", type=Path, help="also save every sample here")
    p.add_argument("--sample", choices=(*SCENARIOS, SLOW), help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.sample:
        import bench_guard  # noqa: F401  blocks the network before anything else loads
        import asyncio
        import mini_terminal
        out = asyncio.run(sample(args.sample))
        out["tree"] = str(Path(mini_terminal.__file__).resolve().parent.parent)
        print(json.dumps(out))
        return
    if args.runs < 2:
        p.error("--runs must be at least 2")
    trees = {"after" if args.compare else "now": Path(__file__).resolve().parent.parent}
    if args.compare:
        trees = {"before": args.compare.resolve()} | trees
        if not (trees["before"] / "mini_terminal" / "cli.py").exists():
            p.error(f"{args.compare} isn't a checkout of this project")
    data: dict[str, dict[str, list[float]]] = {}
    print(f"load average {os.getloadavg()[0]:.1f}, {os.cpu_count()} CPUs, Python {sys.version.split()[0]}")
    print(f"{args.runs} runs, ms: median  [middle half; min-max]")
    for scenario in args.only:
        for run in range(args.runs + 1):
            order = list(trees.items())
            for name, tree in order[::-1] if run % 2 else order:
                for metric, value in run_once(scenario, tree).items():
                    if run:
                        data.setdefault(metric, {}).setdefault(name, []).append(value)
        for metric in [m for m in data if not data[m].get("shown")]:
            print(metric)
            for name in trees:
                print(f"    {name:<7}{spread(data[metric][name])}")
            data[metric]["shown"] = [1]
        sys.stdout.flush()
    print(f"load average {os.getloadavg()[0]:.1f}")
    if args.json:
        args.json.write_text(json.dumps({m: {t: v[t] for t in trees} for m, v in data.items()}, indent=1))


if __name__ == "__main__":
    main()
