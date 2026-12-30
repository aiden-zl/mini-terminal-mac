"""Settings live in a JSON file; passwords and private links live in the Keychain."""
import fcntl
import json
import os
import shlex
import shutil
import signal
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .text import shown

SERVICE = "mini-terminal"
KINDS = {"gmail": ("accounts", "email"), "calendar": ("calendars", "label")}  # settings list, name in the Keychain


def path() -> Path:
    base = os.environ.get("MINI_TERMINAL_HOME")
    return (Path(base) if base else Path.home() / ".config" / "mini-terminal") / "config.json"


def command(rest: str = "") -> str:
    """What to type in Terminal. Plain mt works in a new window only after `mt install`."""
    own, found = Path(sys.executable).parent / "mt", shutil.which("mt")
    plain = not own.is_file() or (found and os.path.samefile(found, own)
                                  and not (Path(found).parent.parent / "pyvenv.cfg").exists())
    return f"{'mt' if plain else shlex.quote(str(own))} {rest}".strip()


class Damaged(RuntimeError):
    """The settings file can't be understood."""


def _valid(cfg) -> bool:
    if not isinstance(cfg, dict) or not isinstance(city := cfg.get("city"), dict | None):
        return False
    return ((city is None or isinstance(city.get("name"), str)
             and all(type(city.get(x)) in (int, float) for x in ("lat", "lon")))
            and all(isinstance(cfg.get(section, []), list)
                    and all(isinstance(item, dict) and isinstance(item.get("label"), str)
                            and isinstance(item.get(key), str) for item in cfg.get(section, []))
                    for section, key in KINDS.values()))


def load() -> dict:
    cfg = {"city": None, "accounts": [], "calendars": []}
    try:
        saved = json.loads(path().read_text(encoding="utf-8"))
        json.dumps(saved, ensure_ascii=False).encode()  # half a character can't be shown
    except FileNotFoundError:  # not made yet. Any other problem must not look like empty settings
        return cfg
    except OSError as e:
        raise RuntimeError(f"Your settings file can't be opened ({e.strerror}). It is {path()}. If you ever ran mt "
                           "with sudo, it may belong to the administrator.") from None
    except (ValueError, RecursionError):
        saved = None
    if not _valid(saved):
        raise Damaged(f"Your settings file is damaged. It is {path()}. To keep it under another name and start "
                      f"fresh, open Mini Terminal Setup, or run: {command('setup')}")
    return cfg | saved


def save(cfg: dict) -> None:
    """Replace the file in one step, so a crash can't leave half of it. Only the owner can read it."""
    path().parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = path().resolve()
    fd, temporary = tempfile.mkstemp(dir=target.parent)  # created with mode 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(cfg, indent=2))
        os.replace(temporary, target)
    except BaseException:
        os.unlink(temporary)
        raise


class Busy(RuntimeError):
    """Another window held the settings for too long. Nothing was changed."""


def lock_file() -> Path:
    return path().parent / "config.lock"


@contextmanager
def changing(wait: float = 10):
    """Hold off every other window, and Ctrl+C, from reading the settings until they and the Keychain agree again.

    Never ask the user or the network anything inside. The lock belongs to the open file, so macOS lets go of it when
    a program is killed. The file itself is empty and stays: removing it could give two windows a lock each.
    """
    lock_file().parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(lock_file(), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        end = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise Busy("Another mini terminal window is still saving, so nothing was changed. If your Mac is "
                               "asking about the Keychain, answer that. Then try again.") from None
                time.sleep(0.05)
        main = threading.current_thread() is threading.main_thread()  # only there does Ctrl+C arrive
        before = signal.signal(signal.SIGINT, signal.SIG_IGN) if main else None
        try:
            yield
        finally:
            if main:
                signal.signal(signal.SIGINT, before)
    finally:
        os.close(fd)


def connect(kind: str, item: dict, value: str) -> None:
    """Save an account or calendar with its secret, replacing one of the same name, in any capitals."""
    try:
        with changing():
            _connect(kind, item, value)
    except OSError as e:
        raise RuntimeError(f"Your settings couldn't be saved ({e.strerror or e}). Nothing was changed.") from None


def _connect(kind: str, item: dict, value: str) -> None:
    section, key = KINDS[kind]
    new, cfg = not path().exists(), load()
    old = cfg[section]
    alike = [x[key] for x in old if x[key].lower() == item[key].lower()]
    if alike and item[key] not in alike:  # keep the saved spelling: the Keychain entry is filed under it
        item = {**item, key: alike[0]}
    name = item[key]
    before = _stored(kind, name) if alike else None
    secret_first = False
    try:
        # The setting goes first. If the program is killed before the end, the account is listed and can be removed.
        save({**cfg, section: [x for x in old if x[key] != name] + [item]})
        secret_first = True  # from here on, undoing starts with the secret, for the same reason
        set_secret(kind, name, value)
    except BaseException:
        try:
            if secret_first:
                set_secret(kind, name, before) if before else delete_secret(kind, name)
            cfg = load()
            if cfg[section] != old:
                save({**cfg, section: old})
                if new and not any(cfg[x] for x in ("city", "accounts", "calendars") if x != section):
                    path().unlink(missing_ok=True)
        except Exception:
            raise RuntimeError(f"{shown(name)} is only partly connected. Connect it again, or remove it with: "
                               f"{command('disconnect')} {kind} {shlex.quote(shown(name))}") from None
        raise


def disconnect(kind: str, names: list[str]) -> None:
    """Remove accounts or calendars and their secrets."""
    section, key = KINDS[kind]
    with changing():
        # The secret goes first. If saving then fails, the account is still listed and this can be run again.
        for name in names:
            delete_secret(kind, name)
        cfg = load()
        save({**cfg, section: [x for x in cfg[section] if x[key] not in names]})


def set_city(city: dict) -> dict:
    """Save the weather's city. Returns the settings as they are now. The wait is short: the app stands still for it."""
    with changing(wait=2):
        cfg = {**load(), "city": city}
        save(cfg)
    return cfg


def start_fresh() -> Path | None:
    """Give a damaged settings file another name, never one that is taken. None if it can be read after all."""
    with changing():
        try:
            load()
            return None
        except Damaged:
            pass
        name, number = f"config-damaged-{time.strftime('%Y-%m-%d')}", 1
        while os.path.lexists(aside := path().with_name(f"{name}{f'-{number}' * (number > 1)}.json")):
            number += 1
        os.rename(path(), aside)
        return aside


def has_secret(kind: str, name: str) -> bool | None:
    """Whether a listed account still has its secret, or None if that can't be known now. The secret isn't kept.

    The Keychain may ask the user something first, so this can take long."""
    section, key = KINDS[kind]
    try:
        if _stored(kind, name):
            return True
        with changing(wait=2):  # another window may have been halfway through saving it
            return bool(_stored(kind, name)) if any(x[key] == name for x in load()[section]) else None
    except Exception:
        return None


def _stored(kind: str, name: str) -> str | None:
    import keyring  # slow to load, so only when needed
    return keyring.get_password(SERVICE, f"{kind}:{name}")


def secret(kind: str, name: str) -> str:
    value = _stored(kind, name)
    if not value:
        raise RuntimeError(f"No saved {kind} login for {shown(name)}. Connect it again in Mini Terminal "
                           f"Setup, or run: {command(f'add-{kind}')}")
    return value


def set_secret(kind: str, name: str, value: str) -> None:
    import keyring
    keyring.set_password(SERVICE, f"{kind}:{name}", value)


def delete_secret(kind: str, name: str) -> None:
    """Remove a saved secret. One that is already gone is fine; a refusal by the Keychain is raised."""
    import keyring
    from keyring.errors import PasswordDeleteError
    try:
        keyring.delete_password(SERVICE, f"{kind}:{name}")
    except PasswordDeleteError:  # the same error means both "not there" and "not allowed"
        if keyring.get_password(SERVICE, f"{kind}:{name}") is not None:
            raise
