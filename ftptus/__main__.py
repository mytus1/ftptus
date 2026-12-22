"""Entry point: `ftptus`, or `python -m ftptus`."""
from __future__ import annotations

import argparse
import errno
import fcntl
import importlib.util
import logging
import os
import shutil
import signal
import socket
import sys
from pathlib import Path

from . import APP_NAME, APP_TITLE, __version__

log = logging.getLogger(__name__)

_MISSING_TEMPLATE = """\
{title} needs something that isn't installed:

  {missing}

Install it from the official repositories with:

  sudo pacman -S {packages}
"""

# macOS (inventory item 1): the app bundle carries everything; from a source
# checkout, lftp comes from Homebrew and the Python packages from pip.
_MISSING_TEMPLATE_MACOS = """\
{title} needs something that isn't installed:

  {missing}

Install it with:

{commands}
"""
# The pacman package _check_dependencies names, as (tool, name) on macOS.
# ssh ships with macOS, so it is missing only on a damaged system; Homebrew's
# openssh puts it back.
_MACOS_PACKAGES = {
    "pyside6": ("pip", "PySide6"),
    "python-asyncssh": ("pip", "asyncssh"),
    "python-cryptography": ("pip", "cryptography"),
    "lftp": ("brew", "lftp"),
    "openssh": ("brew", "openssh"),
}


def _missing_text(missing: list[tuple[str, str]], platform: str = sys.platform) -> str:
    """What to tell someone who is missing `missing` (from _check_dependencies)."""
    what = "\n  ".join(what for what, _pkg in missing)
    if platform != "darwin":
        return _MISSING_TEMPLATE.format(title=APP_TITLE, missing=what,
                                        packages=" ".join(pkg for _what, pkg in missing))
    brew = [_MACOS_PACKAGES[pkg][1] for _what, pkg in missing if _MACOS_PACKAGES[pkg][0] == "brew"]
    pip = [_MACOS_PACKAGES[pkg][1] for _what, pkg in missing if _MACOS_PACKAGES[pkg][0] == "pip"]
    commands = []
    if brew:
        commands.append("  brew install " + " ".join(brew) + "     (Homebrew: https://brew.sh)")
    if pip:
        commands.append("  python3 -m pip install " + " ".join(pip))
    return _MISSING_TEMPLATE_MACOS.format(title=APP_TITLE, missing=what,
                                          commands="\n".join(commands))

def _installed(module: str) -> bool:
    """Is a Python package there?  Found without importing it (asyncssh alone
    takes about a tenth of a second to import, and it is loaded later only if
    the connection is SFTP).  One already imported (or blocked: None in
    sys.modules) counts as it is."""
    if module in sys.modules:
        return sys.modules[module] is not None
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _find_lftp() -> str | None:
    """lftp as the app will run it: on macOS the bundle's own first."""
    if sys.platform == "darwin":
        from .macos import bundled_program
        found = bundled_program("lftp")
        if found:
            return found
    return shutil.which("lftp")


def _check_dependencies() -> list[tuple[str, str]]:
    """[(what is missing, pacman package)], checked without importing the GUI."""
    missing: list[tuple[str, str]] = []
    if not _installed("PySide6"):
        missing.append(("PySide6 (Qt 6 for Python)", "pyside6"))
    if not _installed("asyncssh"):
        missing.append(("asyncssh (browsing the server)", "python-asyncssh"))
    if not _installed("cryptography"):
        missing.append(("cryptography (checking FTPS certificates)", "python-cryptography"))
    if _find_lftp() is None:
        missing.append(("lftp (the transfer engine)", "lftp"))
    if shutil.which("ssh") is None:
        missing.append(("ssh (used by lftp to reach the server)", "openssh"))
    return missing


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=APP_NAME,
        description=("Browse an SFTP, FTPS or FTP server, and download from it and upload "
                     "to it at full speed with lftp."),
    )
    parser.add_argument("--version", action="version", version=f"{APP_TITLE} {__version__}")
    parser.add_argument("--verbose", "-v", action="store_true",
                        help="debug logging on the console")
    # Qt's own options (-platform, -style, --qwindowgeometry …) pass through.
    args, _qt_args = parser.parse_known_args(argv)
    return args


def _setup_logging(verbose: bool) -> None:
    # Under systemd/Plasma, stderr already goes to the journal with timestamps.
    fmt = "%(levelname)s %(name)s: %(message)s" if os.environ.get("JOURNAL_STREAM") \
        else "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, format=fmt)
    # asyncssh is chatty at INFO (every channel open/close); keep it for --verbose.
    logging.getLogger("asyncssh").setLevel(logging.DEBUG if verbose else logging.WARNING)


def make_application(argv: list[str] | None = None, theme_mode: str | None = None):
    """Create the QApplication exactly as the app runs it: names, desktop file,
    icon and theme.  Tests use this too, so they see what the user sees.

    theme_mode: Settings.theme ("system", "light" or "dark"), applied before
    any window is shown; None follows the desktop."""
    from PySide6.QtGui import QGuiApplication, QIcon
    from PySide6.QtWidgets import QApplication

    from .ui import theme

    app = QApplication.instance() or QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_TITLE)
    app.setApplicationVersion(__version__)
    app.setOrganizationName(APP_NAME)
    # The Wayland app id: matches the installed .desktop file, so the task
    # switcher shows the right name and icon without any env workarounds.
    QGuiApplication.setDesktopFileName(APP_NAME)
    # Running from a source checkout: find the app icon in data/ too.
    checkout_icons = Path(__file__).resolve().parent.parent / "data" / "icons"
    if checkout_icons.is_dir():
        QIcon.setFallbackSearchPaths([*QIcon.fallbackSearchPaths(), str(checkout_icons)])
    if sys.platform == "darwin":
        # Fusion under the app's stylesheet (ftptus/macos/style.py).
        from .macos.style import make_style
        app.setStyle(make_style())
        # No icon themes on macOS: the app's own copy of the Breeze icons.
        from PySide6.QtCore import Qt

        from .macos import icons
        icons.install(dark=QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark)
    app.setWindowIcon(QIcon.fromTheme(APP_NAME, QIcon.fromTheme("folder-download")))
    theme.apply(app)        # remembers what the desktop provides, for "Follow the desktop"
    if theme_mode and theme_mode != "system":
        theme.set_mode(app, theme_mode)
    return app


# ---- one instance at a time ---------------------------------------------------
def _lock_paths() -> list[Path]:
    """The files a running copy holds locked: one beside the queue, which two
    copies must never write at once, and one beside the settings, the only one
    1.1.1 and earlier took (one may still be running after an upgrade)."""
    from .paths import CONFIG_DIR, STATE_DIR
    return [CONFIG_DIR / "instance.lock", STATE_DIR / "instance.lock"]


def _instance_paths() -> tuple[Path, str]:
    """Lock file and local-socket path, kept next to the app's own state so a
    test run with FTPTUS_HOME never collides with the real app."""
    from .paths import CONFIG_DIR
    override = os.environ.get("FTPTUS_HOME")
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if override:
        sock_dir = Path(override).expanduser()
    elif runtime and Path(runtime).is_dir():
        sock_dir = Path(runtime)
    else:
        sock_dir = CONFIG_DIR
    return CONFIG_DIR / "instance.lock", str(sock_dir / f"{APP_NAME}.sock")


def _acquire_instance_lock(lock_path: Path):
    """Hold an exclusive lock for the app's lifetime; None if another instance
    already runs.  The lock goes away by itself if the process dies.  Raises
    NoLocks where files can't be locked at all (some network home folders),
    and OSError if the file can't be made."""
    lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            return None
        raise NoLocks(exc.errno, exc.strerror, str(lock_path)) from None
    return fd


class NoLocks(OSError):
    """Files can't be locked in this folder."""


def _acquire_instance_locks(lock_paths: list[Path]) -> tuple[list[int] | None, bool]:
    """(the locks held, or None if another instance has one of them; whether
    all of them could be locked, so that this is certain)."""
    held: list[int] = []
    certain = True
    for path in lock_paths:
        try:
            fd = _acquire_instance_lock(path)
        except NoLocks as exc:
            log.warning("can't tell by a lock whether FTPtus already runs: %s", exc)
            certain = False
            continue
        if fd is None:
            for other in held:
                os.close(other)
            return None, True
        held.append(fd)
    return held, certain


def _no_folder_text(exc: OSError) -> str:
    """Why the app can't start without its own folders."""
    from .localfs import shown_name
    where = shown_name(str(exc.filename or "its settings folder"))
    return (f"{APP_TITLE} can't start, because it can't write to a folder it keeps its "
            f"settings and transfers in:\n\n  {where}\n  {exc.strerror or exc}\n\n"
            "Check that your account may write there and that the drive isn't full or "
            "read-only, then start it again.")


def _ask_running_instance_to_show(sock_path: str) -> bool:
    from PySide6.QtNetwork import QLocalSocket
    sock = QLocalSocket()
    sock.connectToServer(sock_path)
    if not sock.waitForConnected(1500):
        return False
    sock.write(b"show\n")
    sock.flush()
    sock.waitForBytesWritten(1000)
    sock.disconnectFromServer()
    return True


def _listen_for_other_launches(sock_path: str, window):
    """A second launch connects here; bring the existing window forward."""
    from PySide6.QtNetwork import QLocalServer

    server = QLocalServer(window)
    server.setSocketOptions(QLocalServer.UserAccessOption)   # owner only
    QLocalServer.removeServer(sock_path)                     # stale socket from a crash
    if not server.listen(sock_path):
        log.warning("couldn't listen for other launches: %s", server.errorString())
        return server

    def on_connection() -> None:
        while server.hasPendingConnections():
            conn = server.nextPendingConnection()
            conn.readyRead.connect(conn.readAll)
            conn.disconnected.connect(conn.deleteLater)
        if window.isMinimized():
            window.showNormal()
        window.show()
        window.raise_()
        window.activateWindow()
    server.newConnection.connect(on_connection)
    return server


# ---- signals: pause downloads and quit cleanly --------------------------------
def _install_signal_handlers(app, window, platform: str = sys.platform) -> list[int]:
    """SIGTERM/SIGINT/SIGHUP (logout, `kill`, a closed terminal) close the
    window normally, so running downloads are paused and saved instead of
    being cut off mid-write.  Returns a one-item list holding the signal that
    arrived (0 if none), for the exit status.  (On macOS, logging out quits
    the app with a quit request instead: see MainWindow.closeEvent and
    ftptus/macos/session.py.)"""
    from PySide6.QtCore import QSocketNotifier

    received = [0]
    rsock, wsock = socket.socketpair()
    for s in (rsock, wsock):
        s.setblocking(False)
    signal.set_wakeup_fd(wsock.fileno())
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: None)      # handled via the wakeup fd

    notifier = QSocketNotifier(rsock.fileno(), QSocketNotifier.Read, window)

    def on_signal() -> None:
        try:
            data = rsock.recv(64)
        except OSError:
            return
        if not data or received[0]:
            return
        received[0] = data[-1]
        log.info("received signal %d: pausing downloads and quitting", received[0])
        if window.quit_without_asking() and platform == "darwin":
            # "Quit anyway?" was up, and the close it belongs to may be running
            # inside AppKit's terminate (Cmd+Q, Dock › Quit).  A second
            # terminate there (app.quit) makes AppKit exit the process at once,
            # before the transfers are paused; the close under way quits the
            # app itself when it is done.
            return
        app.quit()
    notifier.activated.connect(on_signal)
    # Keep the sockets alive as long as the notifier.
    notifier.setProperty("_keep", (rsock, wsock))
    window._signal_sockets = (rsock, wsock, notifier)
    return received


def _show_missing_dialog(text: str, critical: bool = True) -> None:
    """Also say it in a window when started from the menu, where stderr is
    invisible.  Not when headless (tests, scripts) or when some other Qt
    application object already exists in this process."""
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen" or sys.stderr.isatty():
        return
    try:
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtWidgets import QApplication, QMessageBox
    except ImportError:
        return                                  # no Qt at all: stderr is all we have
    if QCoreApplication.instance() is not None:
        return
    app = QApplication(sys.argv[:1])
    (QMessageBox.critical if critical else QMessageBox.information)(None, APP_TITLE, text)
    del app


def _say_load_problem(window, text: str) -> None:
    """Over the window, until it is dismissed; the app carries on meanwhile."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMessageBox
    box = QMessageBox(QMessageBox.Warning, APP_TITLE, text, QMessageBox.Ok, window)
    box.setTextFormat(Qt.PlainText)
    box.setAttribute(Qt.WA_DeleteOnClose)
    box.open()


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    _setup_logging(args.verbose)

    missing = _check_dependencies()
    if missing:
        text = _missing_text(missing)
        print(text, file=sys.stderr)
        _show_missing_dialog(text)
        return 1

    from .config import Settings
    from .paths import ensure_dirs
    from .ui.main_window import MainWindow

    lock_path, sock_path = _instance_paths()
    try:
        ensure_dirs()
        locks, certain = _acquire_instance_locks(_lock_paths())
    except OSError as exc:
        text = _no_folder_text(exc)
        print(text, file=sys.stderr)
        _show_missing_dialog(text)
        return 1
    # Where nothing can be locked, a copy that answers is running all the same.
    if locks is None or not certain:
        if _ask_running_instance_to_show(sock_path):
            log.info("already running; brought the existing window forward")
            return 0
        if locks is None:
            log.warning("another instance holds %s but didn't answer", lock_path)
            return 0

    settings = Settings.load()      # once no other copy can be writing them
    app = make_application(sys.argv, theme_mode=settings.theme)
    window = MainWindow(settings)
    server = _listen_for_other_launches(sock_path, window)  # noqa: F841 - parented
    received = _install_signal_handlers(app, window)
    window.show()
    if settings.load_problem:
        _say_load_problem(window, settings.load_problem)
    code = app.exec()

    # Drop the window while the QApplication is still alive.  PySide6 tears the
    # application object down at interpreter exit and walks every live wrapper
    # as it goes, which segfaults if a widget is still referenced by then.
    window.deleteLater()
    del window
    for fd in locks:
        os.close(fd)
    return 128 + received[0] if received[0] else code


if __name__ == "__main__":
    sys.exit(main())
