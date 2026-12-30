import sys

from .text import one_line, shown

USAGE = """\
mt                 start
mt setup           connect everything from a web page
mt add-gmail       connect a Gmail account
mt add-calendar    connect a Google Calendar
mt login instagram sign in to Instagram in a separate Chrome window
mt login discord   sign in to Discord in a separate Chrome window
mt login linkedin  sign in to LinkedIn in a separate Chrome window
mt check discord   look once at Discord's chat list page and say what the app can read
mt check instagram the same for Instagram, and: mt check linkedin
mt status          show what is connected
mt disconnect      remove an account from this Mac
mt install         make mt work from any Terminal window"""
DISCONNECT = """\
Say what to disconnect:
mt disconnect gmail ADDRESS
mt disconnect calendar NAME
mt disconnect discord
mt disconnect instagram
mt disconnect linkedin"""
# What is left for the user to do at Google once an account is disconnected here.
AT_GOOGLE = {
    "gmail": "Also delete the app password at Google, so it can't be used anywhere:\n"
             "https://myaccount.google.com/apppasswords",
    "calendar": "The secret link itself still works. To turn it off, reset the Secret address in\n"
                "Google Calendar's settings."}


def usage(text: str) -> None:
    from .config import command
    print(text)
    if command() != "mt":
        print(f"\nThe word mt alone doesn't work in Terminal yet. To add it, paste this line once:\n{command('install')}")


def add_gmail() -> None:
    import imaplib
    from getpass import getpass

    from . import config, mail
    print("You need an app password from https://myaccount.google.com/apppasswords")
    print("(the account must have 2-Step Verification on)\n")
    address = input("Gmail address: ").strip()
    if "@" not in address:
        sys.exit("I need the full address, like name@gmail.com. Nothing was saved.")
    label = input("Short name (personal, school, jobs): ").strip() or address.split("@")[0]
    password = "".join(getpass("App password (hidden): ").split())
    print("Checking...")
    try:
        mail.check_login(address, password)
    except (OSError, imaplib.IMAP4.abort):  # abort is a dropped connection, not a refusal
        sys.exit("Couldn't reach Google. Check your internet connection, then try again.\nNothing was saved.")
    except Exception:  # its words can quote the password
        sys.exit(f"Google didn't accept that app password. Check that it was made for {one_line(address)}, and that it isn't\n"
                 "your normal Google password. School and work accounts may block app passwords.\nNothing was saved.")
    config.connect("gmail", {"label": label, "email": address}, password)
    print(f"Connected {label}.")


def add_calendar() -> None:
    from getpass import getpass

    from . import cal, config
    print("In Google Calendar on the web: Settings, pick your calendar, Integrate calendar,")
    print("then copy 'Secret address in iCal format'. Anyone with that link can read the")
    print("calendar, so it is stored in your Keychain.\n")
    label = one_line(input("Short name (personal, school): "))
    url = getpass("Secret address (hidden): ").strip()
    if not label or len(label) > 40 or "://" in label or not url.startswith("https://"):
        sys.exit("I need a short name, up to 40 letters, and a link starting with https://. Nothing was saved.")
    print("Checking...")
    try:
        cal.fetch(url)
    except Exception as e:
        sys.exit(f"That didn't work: {one_line(e)}\nNothing was saved.")
    replaced = any(c["label"].lower() == label.lower() for c in config.load()["calendars"])
    config.connect("calendar", {"label": label}, url)
    print(f"Connected {label}." + " It replaces the calendar you had saved under that name." * replaced)


def login(site: str) -> None:
    from . import browser
    if site not in browser.SITES:
        usage(USAGE)
        return
    print(f"Sign in to {browser.name(site)} in the Chrome window. When your DMs show, quit that")
    print("window with Cmd+Q. Your normal Chrome is separate and stays open.")
    browser.login(site)
    print("Window closed. If you saw your DMs, you're signed in.")


def install() -> None:
    """Link mt into a folder on PATH. Only ever adds a link: nothing is replaced and no shell file is edited."""
    import os
    import shlex
    from pathlib import Path
    if os.geteuid() == 0:
        sys.exit("Run this without sudo. Nothing was changed.")
    launcher = Path(sys.executable).parent / "mt"  # not resolved: a venv's python is a link out of the venv
    if not launcher.is_file():
        sys.exit("I couldn't find mini terminal's own mt file. Nothing was changed.")
    keep = f"It runs from {launcher.parent}, so don't move or delete that."
    local = Path.home() / ".local" / "bin"
    folders, usable, other = [Path(p) for p in os.environ.get("PATH", "").split(os.pathsep)], [], None
    for folder in folders:
        try:
            spot = folder / "mt"
            if not folder.is_absolute() or (folder.parent / "pyvenv.cfg").exists():
                continue  # a venv is on PATH only in this window
            if spot.is_symlink() and spot.readlink() == launcher:
                print(f"mt is already installed, at {spot}. {keep}")
                return
            if os.path.lexists(spot):
                other = spot  # it would run instead of a link in any later folder
                break
            if folder.is_dir():
                info = folder.stat()
                if info.st_uid == os.getuid() and not info.st_mode & 0o002 and os.access(folder, os.W_OK | os.X_OK):
                    usable.append(folder)
        except OSError:  # a folder we may not enter can't hold the mt that runs
            continue
    if usable:
        usual = [local, Path.home() / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
        spot = min(usable, key=lambda f: usual.index(f) if f in usual else len(usual)) / "mt"
        try:
            spot.symlink_to(launcher)  # fails if anything is there
        except OSError:
            sys.exit(f"I couldn't add {spot}. Nothing was changed.")
        print(f"Done. Open a new Terminal window and type mt.\nAdded {spot}. {keep}")
    elif other:
        points = f", which points to {other.readlink()}" if other.is_symlink() else ""
        sys.exit(one_line(f"Something else called mt is already at {other}{points}. Nothing was changed. "
                          "If you don't need it, remove it and run this again.")
                 + f"\nYou can always start with: {shlex.quote(str(launcher))}")
    else:
        fix = "mkdir -p ~/.local/bin"
        if local not in folders:
            fix += """ && printf '\\nexport PATH="$HOME/.local/bin:$PATH"\\n' >> ~/.zshrc"""
        sys.exit("There's no folder where I can add mt. Nothing was changed. To make one, paste this line\n"
                 f"into Terminal and press Return:\n\n  {fix}\n\nThen open a new Terminal window and paste:\n\n"
                 f"  {shlex.quote(str(launcher))} install")


def status() -> None:
    """Uses only the settings file and folder names: no service is contacted and no secret is read."""
    from . import browser, config
    cfg = config.load()

    def show(name: str, lines: list[str]) -> None:
        for i, line in enumerate(lines or ["not connected"]):
            print(f"{'' if i else name:<11}{one_line(line)}")
    show("Gmail", [f"{a['email']} ({a['label']})" for a in cfg["accounts"]])
    show("Calendar", [shown(c["label"]) for c in cfg["calendars"]])
    show("Weather", [cfg["city"]["name"] if cfg["city"] else "no city chosen"])
    for site in browser.LISTED:
        folder = browser.profile(site)
        show(browser.name(site), ["sign-in window is open now" if browser.in_use(folder) else
                                 f"sign-in window was used; to see if it worked, type open {site} in mt"]
             if folder.is_dir() else [])
    print("\nThis is what's saved on this Mac. I didn't check that the sign-ins still work.")


def confirmed(question: str) -> bool:
    if input(f"{question} [y/N] ").strip().lower() in ("y", "yes"):
        return True
    print("Nothing was removed.")
    return False


def disconnect(args: list[str]) -> None:
    kind, name = (args[0].lower(), " ".join(args[1:]).strip()) if args else ("", "")
    if kind in ("gmail", "calendar") and name:
        disconnect_account(kind, name)
    elif kind in ("discord", "instagram", "linkedin") and not name:
        disconnect_site(kind)
    else:
        usage(DISCONNECT)


def disconnect_account(kind: str, name: str) -> None:
    from keyring.errors import KeyringError

    from . import config
    section, key = config.KINDS[kind]
    secret = "app password" if kind == "gmail" else "secret link"
    saved = [item[key] for item in config.load()[section]]
    found = sorted({s for s in saved if name.lower() in (s.lower(), one_line(s).lower())})
    if kind == "calendar" and name in found:  # calendar names can differ only in capitals; addresses can't
        found = [name]
    if not found:
        sys.exit(f"{shown(name)} isn't connected. To see what is, run: {config.command('status')}")
    if kind == "calendar" and len(found) > 1:
        sys.exit(f"Which one? Type it exactly: {', '.join(map(shown, found))}")
    print(f"This removes {shown(found[0])} from mini terminal, and its {secret} from your Keychain.")
    print("Nothing in your Google account is deleted.")
    if not confirmed("Disconnect it?"):
        return
    try:
        config.disconnect(kind, found)
    except config.Busy as e:
        sys.exit(str(e))
    except (KeyringError, OSError, RuntimeError, KeyboardInterrupt) as e:
        why = "Your Keychain refused" if isinstance(e, KeyringError) else "I was stopped partway"
        sys.exit(f"{why}, so this isn't finished. Run the same command again.")
    print(f"Disconnected {shown(found[0])}. If mini terminal is open, quit it and start it again.")
    print(AT_GOOGLE[kind])


class NotRemoved(RuntimeError):
    """A sign-in was left alone. The text is written for the user."""


def check_removable(site: str) -> None:
    from . import browser
    folder = browser.profile(site)
    if folder.parent.is_symlink() or folder.is_symlink():
        raise NotRemoved(f"{folder} is a link to another place, so I left it alone. Nothing was removed.")
    if browser.in_use(folder):
        raise NotRemoved(f"mini terminal's {browser.name(site)} window is open. Click it, press Cmd+Q, then try again. "
                         "Nothing was removed.")


def remove_site(site: str) -> None:
    """Delete the separate Chrome profile of one site, and nothing else. Raises OSError if that isn't finished."""
    import os
    import shutil

    from . import browser
    check_removable(site)
    # Opened without following a link, so the folder can't be swapped for one after the check.
    parent = os.open(browser.profile(site).parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        shutil.rmtree(site, dir_fd=parent)
    finally:
        os.close(parent)


def disconnect_site(site: str) -> None:
    from . import browser
    name = browser.name(site)
    check_removable(site)
    if not browser.profile(site).exists():
        sys.exit(f"{name} isn't connected.")
    print(f"This removes the {name} sign-in that mini terminal uses on this Mac.")
    print(f"Your {name} account, your messages and your normal Chrome aren't affected.")
    if not confirmed("Disconnect it?"):
        return
    try:
        remove_site(site)  # checks again: the window may have been opened while the question waited
    except (OSError, KeyboardInterrupt):
        sys.exit("I couldn't remove everything, so this isn't finished. Run the same command again.")
    print(f"Disconnected {name} on this Mac. To end the session at {name} too, log out that device in\n"
          f"{name}'s own settings.")


def main() -> None:
    # Commands load what they use themselves, so mt and mt help start quickly.
    args = sys.argv[1:]
    simple = {"add-gmail": add_gmail, "add-calendar": add_calendar, "status": status, "install": install}
    try:
        if not args:
            if not (sys.stdin and sys.stdin.isatty()):  # it would wait for ever
                from .config import command
                sys.exit(f"mini terminal needs a Terminal window to type in. Open one and type: {command()}")
            import gc
            gc.disable()  # loading makes little garbage, and searching for it slows the start by about a tenth
            try:
                from .app import MiniTerminal
                gc.freeze()  # what was loaded stays loaded, so later searches can skip it
            finally:
                gc.enable()
            MiniTerminal().run()
        elif args[0] == "setup":
            from . import setup_page
            setup_page.run(args[1:])
        elif len(args) == 1 and args[0] in simple:
            simple[args[0]]()
        elif len(args) == 2 and args[0] == "login":
            login(args[1])
        elif len(args) == 2 and args[0] == "check":
            from . import check
            check.run(args[1])
        elif args[0] == "disconnect":
            disconnect(args[1:])
        else:
            usage(USAGE)
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.")
    except Exception as e:
        from keyring.errors import KeyringError
        if not isinstance(e, (RuntimeError, KeyringError)):
            raise
        sys.exit(one_line(e))
