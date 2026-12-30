"""Two small Mac apps, "Mini Terminal" and "Mini Terminal Setup", so nobody has to type a command to start.

Each only asks Terminal to open a script inside it, as a double-click on that script would. Telling Terminal
what to do with AppleScript instead would make macOS ask the user for permission.
Nothing here is built or changed unless the user clicks a button on the setup page.
"""
import os
import plistlib
import shlex
import stat
import sys
from pathlib import Path

from .text import one_line

APPS = {"Mini Terminal": "", "Mini Terminal Setup": "setup"}  # name: what follows mt
START, RUN, INFO, ICON, MARK = ("Contents/MacOS/start", "Contents/Resources/run.command", "Contents/Info.plist",
                                "Contents/Resources/icon.icns", "Contents/Resources/made-by-mini-terminal")
FILES = MARK, INFO, ICON, RUN, START  # written in this order and removed in the opposite one
FOLDERS = "Contents", "Contents/MacOS", "Contents/Resources"
PART = "Contents/Resources/.unfinished"  # a file being written
EXTRA = PART, ".DS_Store", "Contents/.DS_Store", "Contents/MacOS/.DS_Store", "Contents/Resources/.DS_Store"
MARKED = b"mini terminal made this app, and may update or remove it.\n"

# The app has no window, so if Terminal can't be opened it says so itself.
START_SCRIPT = """\
#!/bin/sh
/usr/bin/open -b com.apple.Terminal "${0%/*}/../Resources/run.command" && exit
exec /usr/bin/osascript -e 'display alert "Terminal could not be opened" message "Mini Terminal needs the Terminal \
app that comes with your Mac. Try again. If this keeps happening, add Mini Terminal again from its setup page."'
"""
# Follows a few lines that set $python, $package, $folder and what comes after mt. Paths are only ever data: each
# is quoted once, when it is put in its variable.
RUN_SCRIPT = """\
stop() {
  printf '\\nPress Return. Then you can close this window. '
  read -r _
  exit 1
}
if [ ! -d "$package" ]; then
  printf '%s\\n' '' "Mini Terminal can't start, because its folder isn't where it was:" "  $folder" '' \\
    'If you moved or renamed the folder, put it back and try again.' \\
    'To keep it in a new place, follow "Install" in its README there, then add Mini Terminal again' \\
    'from the setup page.' \\
    'If you deleted the folder, drag Mini Terminal and Mini Terminal Setup to the Trash too.'
  stop
fi
if [ ! -x "$python" ] || [ ! -r "$package/cli.py" ]; then
  printf '%s\\n' '' "Mini Terminal can't start, because part of it is missing. Its folder is:" "  $folder" '' \\
    'This can happen after Python is updated or removed. To fix it, follow "Install" in the README' \\
    'in that folder again. Your connected accounts are kept.' \\
    'If your Mac asked whether Terminal may open that folder and you chose not to allow it, change that' \\
    'in System Settings, under Privacy & Security, Files and Folders.'
  stop
fi
"$python" -P -c 'from mini_terminal.cli import main; main()' "$@" || {
  printf '\\nMini Terminal stopped because of a problem.\\n'
  stop
}
printf '\\nYou can close this window.\\n'
"""


class Problem(Exception):
    """Something the user can act on. The text is shown on the setup page."""


def applications() -> Path:
    """The user's own Applications folder. The Mac's shared one can need an administrator."""
    return Path.home() / "Applications"


def bundle(name: str) -> Path:
    return applications() / f"{name}.app"


def home() -> Path:
    """The folder that must stay where it is, usually the one with the README."""
    return Path(__file__).parent.parent


def contents(name: str) -> dict[str, bytes]:
    """Every file of one app, for this copy of mini terminal."""
    package = Path(__file__).parent
    values = {"python": sys.executable, "package": str(package), "folder": one_line(home())}
    run = "".join(["#!/bin/sh\n", *(f"{key}={shlex.quote(value)}\n" for key, value in values.items()),
                   f"set -- {APPS[name]}\n", RUN_SCRIPT])
    info = {
        "CFBundleIdentifier": "local.mini-terminal" + (f".{APPS[name]}" if APPS[name] else ""),
        "CFBundleName": name, "CFBundleDisplayName": name, "CFBundleExecutable": "start", "CFBundleIconFile": "icon",
        "CFBundlePackageType": "APPL", "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleVersion": "1", "CFBundleShortVersionString": "1.0",
        "LSUIElement": True,  # it is gone in a moment, so it doesn't need a place in the Dock
        # A script has no processor type. Without these, macOS can offer to install Rosetta.
        "LSRequiresNativeExecution": True, "LSArchitecturePriority": ["arm64", "x86_64"]}
    return {MARK: MARKED, INFO: plistlib.dumps(info), ICON: (package / "icon.icns").read_bytes(),
            RUN: os.fsencode(run), START: START_SCRIPT.encode()}


def ours(app: Path) -> bool:
    """Whether mini terminal made this app and nobody has put anything else in it. Follows no link."""
    try:
        if not stat.S_ISDIR(app.lstat().st_mode):
            return False
        for folder, folders, files in os.walk(app, onerror=_raise):
            for name in folders + files:
                path = Path(folder, name)
                inside, mode = str(path.relative_to(app)), path.lstat().st_mode
                if not (stat.S_ISDIR(mode) and inside in FOLDERS or stat.S_ISREG(mode) and inside in FILES + EXTRA):
                    return False
        return (app / MARK).read_bytes() == MARKED
    except OSError:  # nothing is there, or it can't be read, so it can't be known to be ours
        return False


def _raise(error: OSError) -> None:
    raise error


def current(app: Path) -> bool:
    """Whether this app is whole and starts this copy of mini terminal."""
    return all((app / file).is_file() and (app / file).read_bytes() == data and
               (file not in (START, RUN) or os.access(app / file, os.X_OK))
               for file, data in contents(app.stem).items())


def state() -> str:
    """"added", "old" (missing a part, or for another copy of mini terminal) or "none"."""
    try:
        _check_folder()
        found = list(filter(ours, map(bundle, APPS)))
        if len(found) == len(APPS) and all(map(current, found)):
            return "added"
        return "old" if found else "none"
    except OSError:
        return "none"


def _check_folder() -> None:
    """The Applications folder may be missing, but a link or a file in its place is left alone."""
    folder = applications()
    if folder.is_symlink() or folder.exists() and not folder.is_dir():
        raise NotADirectoryError(folder)


def _check() -> None:
    if os.geteuid() == 0:
        raise Problem("Setup was started with sudo, so nothing was changed. Start it again without sudo.")
    try:
        _check_folder()
    except OSError:
        raise Problem("Applications in your home folder isn't an ordinary folder, so nothing was changed.") from None


def add() -> None:
    """Make both apps, or bring ours up to date. If anything else has either name, change nothing."""
    try:
        if not Path(sys.executable or "/").is_file():
            raise FileNotFoundError(sys.executable)
        new = {bundle(name): contents(name) for name in APPS}
    except OSError:
        raise Problem("Part of mini terminal is missing, so nothing was added. Follow Install in its README "
                      "again.") from None
    _check()
    for app in new:
        if os.path.lexists(app) and not ours(app):
            raise Problem(f"Something else called {app.stem} is already in Applications in your home folder, so "
                          "nothing was changed. If you don't need it, move it to the Trash and try again.")
    made: list[Path] = []
    try:
        applications().mkdir(mode=0o700, exist_ok=True)
        for app, files in new.items():
            if not app.exists():
                app.mkdir()  # fails if something has just appeared there
                made.append(app)
            _write(app, files)
    except BaseException as e:
        for app in made:
            _delete(app)
        if not isinstance(e, OSError):
            raise
        raise Problem("Your Mac didn't let mini terminal add the apps. In Finder, check that you can add things to "
                      "Applications in your home folder, then try again.") from None


def _write(app: Path, files: dict[str, bytes]) -> None:
    for folder in FOLDERS:
        (app / folder).mkdir(exist_ok=True)
    for file, data in files.items():
        # Replaced, not rewritten: a shell may still be reading the old script.
        part = app / PART
        part.unlink(missing_ok=True)
        with open(part, "xb") as f:
            f.write(data)
        part.chmod(0o755 if file in (START, RUN) else 0o644)
        os.replace(part, app / file)


def _delete(app: Path) -> bool:
    """Remove an app that is ours. Only the files it was made of are deleted, by name."""
    try:
        for file in reversed([MARK, *EXTRA, *FILES[1:]]):  # the mark goes last, so this can be finished later
            (app / file).unlink(missing_ok=True)
        for folder in reversed(FOLDERS):
            if (app / folder).exists():
                (app / folder).rmdir()
        app.rmdir()
        return True
    except OSError:
        return False


def remove() -> list[str]:
    """Remove the apps that are ours, and nothing else. Returns the names of any that were left alone."""
    _check()
    found = list(filter(ours, map(bundle, APPS)))
    # Without this, an app in a read-only folder would be emptied but not removed.
    if found and not os.access(applications(), os.W_OK | os.X_OK) or not all([_delete(app) for app in found]):
        raise Problem("Your Mac didn't let mini terminal remove the apps. In Finder, open Applications in your home "
                      "folder and drag Mini Terminal and Mini Terminal Setup to the Trash.")
    return [app.stem for app in map(bundle, APPS) if os.path.lexists(app)]
