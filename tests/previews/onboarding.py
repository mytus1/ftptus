"""Preview + checks for first-run setup and sign-in (ui/onboarding.py).

Renders every screen in dark and light at the dialog's natural size, and
checks the behaviour that matters: the sign-in choice lives under Advanced
and apply_to writes auth_mode for both choices, validation, pasted
addresses, Enter/Esc, the password prompt's reason and error, the single
fingerprint with "Show all", and that saved details never trigger an rclone
lookup.  Offscreen, no network, no real rclone.
"""
import datetime
import sys
import types
import warnings

import _harness
from _harness import install_fakes, make_app, pump, set_theme, snap

warnings.simplefilter("error")
app = make_app("dark")
install_fakes()

from PySide6.QtCore import QEvent, QtMsgType, Qt, qInstallMessageHandler  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QDialog, QLabel, QRadioButton  # noqa: E402

from ftptus.config import DEFAULT_REMOTE_ROOT, Settings  # noqa: E402
from ftptus.ui import theme  # noqa: E402
from ftptus.ui.onboarding import (  # noqa: E402
    PLAIN_FTP_WARNING, KeyTipDialog, PasswordPrompt, SetupWizard, TrustCertificateDialog,
    TrustServerDialog, _contrast,
)

QT_PROBLEMS: list[str] = []


OFFSCREEN_NOISE = ("does not support propagateSizeHints",)   # offscreen platform only


def _qt_messages(kind, _context, message) -> None:
    if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
        if not any(noise in message for noise in OFFSCREEN_NOISE):
            QT_PROBLEMS.append(message)


qInstallMessageHandler(_qt_messages)
PY_ERRORS: list[str] = []
def report_error(kind, value, tb):
    PY_ERRORS.append(f"{kind.__name__}: {value}")
    sys.__excepthook__(kind, value, tb)


sys.excepthook = report_error

USER, HOST = _harness.USER, _harness.HOST
CALLS: list[str | None] = []


def found(name=None):
    CALLS.append(name)
    return {"host": HOST, "user": USER, "port": "22"}


def nothing(name=None):
    CALLS.append(name)
    return {}


def broken(name=None):
    raise RuntimeError("rclone exploded")


ED25519 = "SHA256:Q2v8yK3pN7wXr0bLm4TfZsHcJ9eDaU1oGiV6qEyR5nM"
ECDSA = "SHA256:hT4mWq0sLx9cB2vN8kRj3aPzY7uFgE6dCiO1nSwQe5Y"
RSA = "SHA256:vB8nKd2mXs5Lq0rTj7cHwYe4aGpZ1uFiO9kR3xNwE6s"
# ssh-keygen's order; ED25519 is deliberately not first.
FINGERPRINTS = (
    f"256 {ECDSA} {HOST} (ECDSA)\n"
    f"256 {ED25519} {HOST} (ED25519)\n"
    f"3072 {RSA} {HOST} (RSA)"
)
REASON = ("The server didn't accept the key on this computer. "
          "Enter your password instead.")
WRONG = "That password didn't work. Check it and try again."


def wizard(reader=found, settings=None, first_run=True) -> SetupWizard:
    return SetupWizard(settings or Settings(), first_run=first_run, rclone_reader=reader)


# A certificate as certs.fetch() describes one (made up; no network).
CERT = types.SimpleNamespace(
    der=b"\x30\x82", sha256=":".join(f"{(i * 37 + 11) % 256:02X}" for i in range(32)),
    subject="localhost", issuer="localhost",
    not_before=datetime.datetime(2026, 1, 3), not_after=datetime.datetime(2027, 1, 3),
    names=["localhost"], trusted_by_system=False, hostname_ok=False,
    problems=["It's self-signed: no certificate authority vouches for it.",
              f"It was issued for localhost, not {HOST}."])


def screens() -> list[tuple[str, callable]]:
    def welcome():
        return wizard()

    def welcome_new():
        return wizard(nothing)

    def details_found():
        w = wizard()
        w.show_details()
        return w

    def details_advanced():
        w = wizard()
        w.show_details()
        w.set_advanced_open(True)
        return w

    def details_change():
        w = wizard()
        w.show_details()
        w.show_fields()
        w.set_advanced_open(True)
        return w

    def details_empty():
        w = wizard(nothing)
        w.show_details()
        return w

    def details_error():
        w = wizard(nothing)
        w.show_details()
        w.show()
        pump(0.1)
        w.address.setText(HOST)
        w.port.setText("0")
        w.primary.click()          # Connect with no user name and a bad port
        return w

    def connection():
        s = Settings()
        s.host, s.user, s.port = HOST, USER, 22
        return wizard(found, s, first_run=False)

    def connection_password():
        s = Settings()
        s.host, s.user, s.port, s.auth_mode = HOST, USER, 22, "password"
        return wizard(found, s, first_run=False)

    def trust_all():
        t = TrustServerDialog(HOST, 22, FINGERPRINTS)
        t.set_show_all(True)
        return t

    def connection_ftps():
        s = Settings()
        s.host, s.user, s.port, s.protocol = HOST, "jane@example.com", 21, "ftps"
        w = wizard(nothing, s, first_run=False)
        w.show_fields()
        return w

    def connection_ftp():
        w = wizard(nothing, first_run=False)
        w.show_details()
        w.set_protocol("ftp")
        return w

    def connection_ftp_guest():
        w = connection_ftp()
        w.address.setText("192.168.0.20")
        return w

    return [
        ("wizard-welcome", welcome),
        ("wizard-welcome-new", welcome_new),
        ("wizard-found", details_found),
        ("wizard-advanced", details_advanced),
        ("wizard-change", details_change),
        ("wizard-empty", details_empty),
        ("wizard-error", details_error),
        ("connection", connection),
        ("connection-password", connection_password),
        ("trust", lambda: TrustServerDialog(HOST, 22, FINGERPRINTS)),
        ("trust-all", trust_all),
        ("connection-ftps", connection_ftps),
        ("connection-ftp-plain", connection_ftp),
        ("connection-ftp-guest", connection_ftp_guest),
        ("trust-cert", lambda: TrustCertificateDialog(HOST, 21, CERT)),
        ("trust-cert-changed", lambda: TrustCertificateDialog(HOST, 21, CERT, changed=True)),
        ("password", lambda: PasswordPrompt(USER, HOST, True)),
        ("password-reason", lambda: PasswordPrompt(USER, HOST, True, reason=REASON)),
        ("password-wrong", lambda: PasswordPrompt(USER, HOST, True, error=WRONG)),
        ("password-nosave", lambda: PasswordPrompt(USER, HOST, False, reason=REASON,
                                                   error=WRONG)),
        ("keytip", lambda: KeyTipDialog(USER, HOST, 22)),
        ("keytip-always-password", lambda: KeyTipDialog(USER, HOST, 22,
                                                        always_password=True)),
    ]


def render() -> None:
    for theme_name in ("dark", "light"):
        set_theme(theme_name)
        for state, build in screens():
            dialog = build()
            # The offscreen screen is only 800×600 and Qt caps a new window at
            # 2/3 of it; use the size the dialog asks for, as on the desktop.
            dialog.ensurePolished()
            hint = dialog.sizeHint()
            path = snap(dialog, f"onboarding-{state}-{theme_name}",
                        size=(hint.width(), hint.height()))
            size = dialog.size()
            print(f"{path}  ({size.width()}×{size.height()})")
            dialog.close()
            dialog.deleteLater()
            # no event loop runs here, so deleteLater() needs a nudge
            app.sendPostedEvents(None, QEvent.DeferredDelete)
            pump(0.05)
        # the narrowest the wizard can be made, with everything open
        dialog = dict(screens())["wizard-change"]()
        dialog.show()
        pump(0.1)
        width = dialog.minimumWidth()
        dialog.resize(width, 400)       # it may not be squeezed below its content
        pump(0.1)
        path = snap(dialog, f"onboarding-wizard-narrow-{theme_name}")
        print(f"{path}  ({dialog.width()}×{dialog.height()})")
        dialog.close()
        dialog.deleteLater()
        app.sendPostedEvents(None, QEvent.DeferredDelete)


# ---- behaviour checks ---------------------------------------------------
def check(cond: bool, what: str) -> None:
    if not cond:
        raise AssertionError(what)
    print(f"  ok  {what}")


def checks() -> None:
    print("checks:")
    # apply_to, SSH key (found in rclone, untouched)
    w = wizard(found)
    w.show_details()
    s = Settings()
    w.apply_to(s)
    check((s.host, s.user, s.port, s.auth_mode) == (HOST, USER, 22, "key"),
          "apply_to: found details + SSH key")
    check(s.remote_root == DEFAULT_REMOTE_ROOT, "apply_to: keeps the start folder")
    check(w.summary.isVisibleTo(w) and not w.fields.isVisibleTo(w),
          "found details show the summary card")
    check(w.summary_title.fullText() == f"{USER} on {HOST}", "summary card wording")
    check(w.summary_caption.text() == "Found on this computer",
          "found details say 'Found on this computer'")

    # FTP with no user name: a guest sign-in, never for SFTP
    w = wizard(nothing, first_run=False)
    w.show_details()
    w.set_protocol("ftp")
    w.address.setText("192.168.0.20")
    check("signs in as a guest" in w.sign_in_note.text.text(),
          "FTP with no user name says it signs in as a guest")
    check(w.validate(), "FTP: an empty user name is accepted")
    s = Settings()
    w.apply_to(s)
    check((s.protocol, s.user, s.signs_in_anonymously) == ("ftp", "anonymous", True),
          "FTP: an empty user name is saved as anonymous")
    w.user.setText("alice")
    check("guest" not in w.sign_in_note.text.text(), "a user name: no guest note")
    w.user.setText("")
    w.set_protocol("sftp")
    check(not w.validate() and w.user_field.error.text() == "Enter the user name for the server.",
          "SFTP still needs a user name")

    # 1. no sign-in choice on the first-run page; it lives under Advanced
    w = wizard(found)
    w.show()
    w.show_details()
    pump(0.05)
    radios = w.details_page.findChildren(QRadioButton)
    check(len(radios) == 2 and all(w.advanced_box.isAncestorOf(r) for r in radios),
          "the only sign-in choice is inside Advanced")
    check(not any(r.isVisible() for r in radios), "no sign-in choice on the page itself")
    words = " ".join(lab.text() for lab in w.details_page.findChildren(QLabel)
                     if lab.isVisible())
    check("How do you want to sign in" not in words and "rclone" not in words.lower(),
          "no 'How do you want to sign in?', no 'rclone' on the page")
    check("only be asked for your password" in w.sign_in_note.text.text(),
          "a note says the app signs in by itself and asks only if needed")
    check(not w.advanced.isChecked(), "Advanced starts closed on first run")
    w.set_advanced_open(True)
    pump(0.05)
    check(w.auto_choice.isVisible() and w.password_choice.isVisible(),
          "Advanced shows the Sign in choice")
    check(w.auto_choice.text()
          == "Automatic — use my SSH key, or ask for my password (recommended)"
          and w.password_choice.text() == "Always use my password",
          "Sign in choice wording")
    check(w.auto_choice.isChecked(), "Automatic is the default")
    s = Settings()
    s.auth_mode = "password"
    w.apply_to(s)
    check(s.auth_mode == "key", "apply_to: Automatic writes auth_mode='key'")
    w.password_choice.setChecked(True)
    w.apply_to(s)
    check(s.auth_mode == "password", "apply_to: Always use my password writes 'password'")
    check("asks for it when it's needed" in w.sign_in_note.text.text(),
          "the note follows the choice")
    w.auto_choice.setChecked(True)
    w.apply_to(s)
    check(s.auth_mode == "key", "apply_to: back to Automatic writes 'key'")
    w.close()

    # apply_to, password + edited fields + advanced folder
    w = wizard(found)
    w.show_details()
    w.show_fields()
    w.set_advanced_open(True)
    w.password_choice.setChecked(True)
    w.address.setText("  box.example.com ")
    w.user.setText("alice")
    w.port.setText("2222")
    w.folder.setText("  /home/alice/files  ")
    s = Settings()
    w.apply_to(s)
    check((s.host, s.user, s.port, s.auth_mode, s.remote_root)
          == ("box.example.com", "alice", 2222, "password", "/home/alice/files"),
          "apply_to: edited details + Always use my password")
    w.folder.setText("")
    w.apply_to(s)
    check(s.remote_root == "", "apply_to: empty start folder means the server home ('')")
    check("home folder" in w.folder.placeholderText(), "the empty folder box says 'home folder'")

    # saved settings: no rclone lookup, card says 'Saved', auth preselected
    CALLS.clear()
    saved = Settings()
    saved.host, saved.user, saved.port, saved.auth_mode = HOST, USER, 2200, "password"
    w = wizard(found, saved, first_run=False)
    check(not CALLS, "saved details: rclone is not consulted")
    check(w.password_choice.isChecked(), "saved auth mode is preselected")
    check(w.advanced.isChecked(),
          "Connection page: 'Always use my password' opens Advanced so it's seen")
    radios = w.details_page.findChildren(QRadioButton)
    check(len(radios) == 2 and all(w.advanced_box.isAncestorOf(r) for r in radios),
          "Connection page: the choice is under Advanced too")
    s = Settings()
    w.apply_to(s)
    check(s.auth_mode == "password", "Connection page: apply_to keeps 'password'")
    w.auto_choice.setChecked(True)
    w.apply_to(s)
    check(s.auth_mode == "key", "Connection page: apply_to writes 'key' for Automatic")
    plain = Settings()
    plain.host, plain.user = HOST, USER
    w2 = wizard(found, plain, first_run=False)
    check(not w2.advanced.isChecked() and w2.auto_choice.isChecked(),
          "Connection page: Automatic (default) keeps Advanced closed")
    check("Saved on this computer" in w.summary_caption.text() and "2200" in w.summary_caption.text(),
          "saved details caption mentions where and the unusual port")
    check(w.primary.text() == "Save" and w.heading.text() == "Connection",
          "not first run: 'Connection' page with Save")
    check(w.welcome_page is None and not w.back_button.isVisibleTo(w),
          "not first run: single page, no Back")

    # rclone: an injected reader is asked for the first SFTP remote (no name);
    # with a lister, the first SFTP remote is read by name and named on the card
    CALLS.clear()
    wizard(found)
    check(CALLS == [None], "rclone_reader is called with no name (the first SFTP remote)")
    CALLS.clear()
    w = SetupWizard(Settings(), first_run=True, rclone_reader=found,
                    rclone_lister=lambda: ["myserver", "other"])
    check(CALLS == ["myserver"] and w.remote_name == "myserver",
          "with a lister, the first SFTP remote is read by name")
    check(w.summary_caption.text() == "Found on this computer (\u201cmyserver\u201d)",
          f"the card says which remote: {w.summary_caption.text()!r}")
    CALLS.clear()
    w = SetupWizard(Settings(), first_run=True, rclone_reader=found, rclone_lister=lambda: [])
    check(CALLS == [] and w.source == "none", "no SFTP remote: nothing is read, fields shown")
    w = SetupWizard(Settings(), first_run=True)          # the defaults (faked by the harness)
    check(w.source == "rclone" and w.remote_name == "myserver"
          and w.summary_title.fullText() == f"{USER} on {HOST}",
          "default reader + lister: first SFTP remote found")
    w = wizard(broken)
    w.show_details()
    check(w.fields.isVisibleTo(w) and not w.summary.isVisibleTo(w),
          "a failing rclone_reader just shows the fields")
    check(w.address.placeholderText().startswith("e.g."), "helpful placeholders")

    # keyboard: Tab from Advanced into the choice, arrows pick, Tab on to the folder
    w = wizard(found)
    w.show()
    w.show_details()
    pump(0.05)
    w.set_advanced_open(True)
    pump(0.05)
    w.advanced.setFocus()
    QTest.keyClick(w.advanced, Qt.Key_Tab)
    check(w.focusWidget() is w.auto_choice, "Tab goes from Advanced into the Sign in choice")
    QTest.keyClick(w.auto_choice, Qt.Key_Down)
    check(w.password_choice.isChecked(), "Down arrow picks 'Always use my password'")
    QTest.keyClick(w.password_choice, Qt.Key_Up)
    check(w.auto_choice.isChecked(), "Up arrow picks Automatic")
    QTest.keyClick(w.focusWidget(), Qt.Key_Tab)
    check(w.focusWidget() is w.folder, "then Tab goes on to the folder box")
    check(w.advanced.toolTip() == "Hide advanced", "Advanced says what it will do")
    w.close()

    # validation
    w = wizard(nothing)
    w.show()
    pump(0.05)
    check(w.primary.text() == "Get started", "first run starts on Welcome")
    QTest.keyClick(w, Qt.Key_Return)
    pump(0.05)
    check(w.stack.currentWidget() is w.details_page and w.primary.text() == "Connect",
          "Enter on Welcome = Get started")
    QTest.keyClick(w.address, Qt.Key_Return)
    pump(0.05)
    check(w.isVisible() and w.result() == 0, "Enter with empty fields does not accept")
    check(w.address_field.error.isVisibleTo(w) and w.user_field.error.isVisibleTo(w),
          "inline messages for missing address and user")
    w.address.setText(HOST)
    w.user.setText(USER)
    w.port.setText("70000")
    check(not w.validate() and w.port_field.error.isVisibleTo(w)
          and not w.address_field.error.isVisibleTo(w), "port out of range is caught")
    w.port.setText("22")
    QTest.keyClick(w.user, Qt.Key_Return)
    pump(0.05)
    check(w.result() == QDialog.Accepted, "Enter with good details accepts (Connect)")

    # validation in summary mode reveals the fields
    partial = Settings()
    w = wizard(lambda _n=None: {"host": HOST, "port": "22"}, partial)
    w.show_details()
    check(w.fields.isVisibleTo(w), "partial rclone details show the fields")
    w = wizard(found)
    w.show_details()
    w.user.setText("")
    check(not w.validate() and w.fields.isVisibleTo(w) and not w.summary.isVisibleTo(w),
          "a problem behind the summary card opens the fields")

    # host and user are checked, with friendly words, right under the field
    w = wizard(nothing)
    w.show_details()
    for bad_host in ("bad_host!", "-oProxyCommand=x", "a..b", "x" * 254):
        w.address.setText(bad_host)
        w.user.setText(USER)
        check(not w.validate() and w.address_field.error.isVisibleTo(w)
              and "sftp.example.com" in w.address_field.error.text(),
              f"invalid address {bad_host[:20]!r} is caught inline")
    for good_host in ("box.example.com", "203.0.113.7", "[2001:db8::1]"):
        w.address.setText(good_host)
        check(w.validate(), f"valid address {good_host!r} passes")
    w.address.setText(HOST)
    for bad_user in ("-oProxyCommand=x", "a b", "user;rm", "\u00e9mile"):
        w.user.setText(bad_user)
        check(not w.validate() and w.user_field.error.isVisibleTo(w)
              and "letters, numbers" in w.user_field.error.text(),
              f"invalid user name {bad_user!r} is caught inline")
    w.user.setText("first.last-1_x")
    check(w.validate(), "a user name with dots, dashes and underscores passes")

    # pasted address
    w = wizard(nothing)
    w.show_details()
    w.address.setText("sftp://alice@box.example.com:2222/home/alice")
    w.user.setText("")
    check(w.validate(), "pasted 'sftp://user@host:port/path' validates")
    s = Settings()
    w.apply_to(s)
    check((s.host, s.user, s.port) == ("box.example.com", "alice", 2222),
          "pasted address is split into address, user and port")
    check(s.remote_root == "/home/alice" and w.advanced.isChecked(),
          "a pasted start folder is visible and saved")
    w = wizard(nothing)
    w.show_details()
    w.address.setText("sftp://user:ignored@[2001:db8::1]:2222/Team%20Files")
    check(w.validate() and w.address.text() == "[2001:db8::1]" and w.port.text() == "2222"
          and w.user.text() == "user" and w.folder.text() == "/Team Files",
          "bracketed IPv6, no inline password and an encoded folder")
    w.folder.setText("/../a")
    check(not w.validate() and w.folder_field.error.isVisibleTo(w),
          "an unusable start folder is explained before connecting")

    # Back and Esc
    w = wizard(found)
    w.show()
    w.show_details()
    w.go_back()
    check(w.stack.currentWidget() is w.welcome_page, "Back returns to Welcome")
    QTest.keyClick(w, Qt.Key_Escape)
    pump(0.05)
    check(not w.isVisible() and w.result() == QDialog.Rejected, "Esc cancels")

    # Trust: never by accident.  Enter and focus mean Cancel.
    t = TrustServerDialog(HOST, 22, FINGERPRINTS)
    t.show()
    pump(0.05)
    check(t.cancel_button.isDefault() and not t.trust_button.isDefault(),
          "Cancel (not Trust and continue) is the Enter button")
    check(t.focusWidget() is t.cancel_button, "Cancel has the focus")
    QTest.keyClick(t, Qt.Key_Return)
    check(t.result() == QDialog.Rejected, "Enter declines")
    t = TrustServerDialog(HOST, 22, FINGERPRINTS)
    t.show()
    pump(0.05)
    t.trust_button.click()
    check(t.result() == QDialog.Accepted, "clicking Trust and continue trusts")
    t = TrustServerDialog("<b>x</b>", 22, '256 SHA256:x <img src="file:///dev/zero"> (ED25519)\n'
                                          '<img src="file:///dev/zero">')
    labels = [lab for lab in t.findChildren(QLabel) if lab.text()]
    check(all(lab.textFormat() == Qt.PlainText for lab in labels if "<" in lab.text()),
          "server text and host are shown as plain text, never markup")
    t.close()
    t = TrustServerDialog(HOST, 22, FINGERPRINTS)
    t.show()
    pump(0.05)
    shown = [lab.text() for lab in t.well.findChildren(QLabel) if lab.isVisible()]
    check(shown == ["ED25519", ED25519], f"one fingerprint shown, the ED25519 one: {shown}")
    check(t.show_all.isVisible() and t.show_all.text() == "Show all", "'Show all' link offered")
    t.copy_button.click()
    check(app.clipboard().text() == f"ED25519 {ED25519}" and t.copy_button.text() == "Copied",
          "Copy copies the fingerprint shown")
    height = t.height()
    t.show_all.click()
    pump(0.1)
    shown = [lab.text() for lab in t.well.findChildren(QLabel) if lab.isVisible()]
    check(shown == ["ED25519", ED25519, "ECDSA", ECDSA, "RSA", RSA],
          "Show all reveals the others, ED25519 still first")
    check(t.height() > height, "the dialog grows to fit them")
    check(t.show_all.text() == "Show less", "the link then offers 'Show less'")
    t.copy_button.click()
    check(app.clipboard().text()
          == f"ED25519 {ED25519}\nECDSA {ECDSA}\nRSA {RSA}", "expanded: Copy copies all")
    t.show_all.click()
    pump(0.1)
    shown = [lab.text() for lab in t.well.findChildren(QLabel) if lab.isVisible()]
    check(shown == ["ED25519", ED25519] and t.height() == height, "Show less folds them away")
    t.close()
    t = TrustServerDialog(HOST, 22, f"3072 {RSA} {HOST} (RSA)\n256 {ECDSA} {HOST} (ECDSA)")
    shown = [lab.text() for lab in t.well.findChildren(QLabel) if not lab.isHidden()]
    check(shown == ["RSA", RSA], "no ED25519: the first one is shown")
    t = TrustServerDialog(HOST, 22, f"256 {ED25519} {HOST} (ED25519)")
    check(t.show_all.isHidden(), "a single fingerprint: no 'Show all'")
    t = TrustServerDialog(HOST, 2222, "(fingerprint unavailable)")
    t.show()
    check(t.show_all.isHidden(), "unreadable fingerprint text is shown as it is")
    QTest.keyClick(t, Qt.Key_Escape)
    check(t.result() == QDialog.Rejected, "Esc declines trust")

    # Password
    p = PasswordPrompt(USER, HOST, True)
    p.show()
    pump(0.05)
    QTest.keyClick(p.password, Qt.Key_Return)
    check(p.isVisible() and p.error.isVisibleTo(p), "empty password: inline message, stays open")
    check(p.save.isEnabled() and not p.should_save, "Remember needs an explicit choice")
    p.save.click()
    QTest.keyClicks(p.password, "s3cret")
    check(not p.error.isVisibleTo(p), "typing clears the message")
    p.password.toggle.click()
    check(p.password.echoMode() == p.password.EchoMode.Normal, "eye shows the password")
    p.password.toggle.click()
    check(p.password.echoMode() == p.password.EchoMode.Password, "eye hides it again")
    QTest.keyClick(p.password, Qt.Key_Return)
    check(p.result() == QDialog.Accepted and p.value == "s3cret" and p.should_save,
          "Enter signs in; value and should_save")
    check(p.subtitle.text() == "Enter your password to connect." and p.error.isHidden(),
          "no reason/error: today's subtitle and no message")
    p = PasswordPrompt(USER, HOST, False)
    check(not p.save.isEnabled() and not p.should_save, "can_save=False disables Remember")
    for bad in ("pass\nword", "pass\rword", "tab\there", "nul\x00", "pass\u2028word"):
        p = PasswordPrompt(USER, HOST, True)
        p.show()
        pump(0.02)
        p.password.setText(bad)
        QTest.keyClick(p.password, Qt.Key_Return)
        check(p.isVisible() and p.result() == 0 and p.error.isVisibleTo(p)
              and "hidden characters" in p.error.text(),
              f"password with a control character {bad!r} is refused inline")
        p.close()

    # 3. reason and error
    p = PasswordPrompt(USER, HOST, True, reason=REASON)
    check(p.subtitle.text() == REASON and p.subtitle.isVisibleTo(p),
          "reason is shown as the subtitle")
    check(p.error.isHidden(), "reason alone: no error message")
    p = PasswordPrompt(USER, HOST, True, None, REASON, WRONG)   # positional too
    p.show()
    pump(0.05)
    check(p.error.isVisible() and p.error.text() == WRONG,
          "error is shown under the field")
    check(p.password.accessibleDescription() == WRONG, "screen readers hear the error")
    check(p.focusWidget() is p.password, "the password field has focus")
    height = p.height()
    QTest.keyClicks(p.password, "x")
    pump(0.1)
    check(not p.error.isVisible() and p.password.accessibleDescription() == "",
          "the error clears when they type")
    check(p.height() < height, "and the dialog closes the gap")
    p.close()
    for theme_name in ("light", "dark"):
        set_theme(theme_name)
        pump(0.05)
        p = PasswordPrompt(USER, HOST, True, error=WRONG)
        p.ensurePolished()
        p.error.ensurePolished()
        c = theme.colors()
        shade = p.error.palette().color(p.error.foregroundRole())
        ratio = _contrast(shade, c.window)
        check(ratio >= 4.5 and shade.red() > shade.green(),
              f"{theme_name}: error text is a readable red ({ratio:.1f}:1)")
    set_theme("dark")

    # Key tip
    k = KeyTipDialog(USER, "box.example.com", 2222)
    check(k.copy_id_command == f"ssh-copy-id -p 2222 {USER}@box.example.com"
          and k.keygen_command == "ssh-keygen -t ed25519", "key tip commands")
    odd = KeyTipDialog("a b;c", "box.example.com", 22)
    check(odd.copy_id_command == "ssh-copy-id -p 22 'a b;c'@box.example.com",
          f"names in the command are shell-quoted: {odd.copy_id_command}")
    check(odd.copy_id_box.text.textFormat() == Qt.PlainText, "the command is plain text")
    check(k.dont_show.isChecked(), "Don't show this again starts ticked")
    k.copy_id_box.copy.click()
    check(app.clipboard().text() == k.copy_id_command, "command Copy works")
    k_words = " ".join(lab.text() for lab in k.findChildren(QLabel))
    check("signs in by itself" in k_words and "Automatic" not in k_words,
          "key tip: Automatic sign-in needs no extra step")
    k = KeyTipDialog(USER, HOST, 22, always_password=True)
    k_words = " ".join(lab.text() for lab in k.findChildren(QLabel))
    check("<b>Automatic</b>" in k_words, "key tip: 'Always use my password' adds the switch back")
    # Uploads share the queue and the password: the tip is about transfers.
    check(k.windowTitle() == "A tip for smoother transfers"
          and "Make transfers more reliable" in k_words
          and "several transfers run at once" in k_words
          and "download" not in (k.windowTitle() + k_words).lower(),
          "key tip: says transfers (downloads and uploads), never downloads only")

    welcome_checks()
    protocol_checks()

    # the desktop theme changes while dialogs are open
    open_now = [wizard(found), PasswordPrompt(USER, HOST, True, reason=REASON, error=WRONG),
                KeyTipDialog(USER, HOST, 22), TrustServerDialog(HOST, 22, FINGERPRINTS)]
    open_now[0].show_details()
    for d in open_now:
        d.show()
    for name in ("light", "dark", "light"):
        set_theme(name)
        pump(0.1)
    for d in open_now:
        d.close()
    check(not PY_ERRORS, "theme switch while open: no Python errors"
          + (f": {PY_ERRORS}" if PY_ERRORS else ""))

    check(not QT_PROBLEMS, "no Qt warnings" + (f": {QT_PROBLEMS}" if QT_PROBLEMS else ""))


def welcome_checks() -> None:
    """The welcome page: short sentences, and a picture with both directions."""
    from PySide6.QtGui import QImage
    from ftptus.ui.onboarding import _JourneyArt

    w = SetupWizard(Settings(), first_run=True, rclone_reader=nothing)
    words = [lab.text() for lab in w.welcome_page.findChildren(QLabel)]
    intro = next((t for t in words if t.startswith("Your computer ")), "")
    sentences = [s for s in intro.replace("?", ".").split(". ") if s]
    check(len(sentences) >= 2 and all(len(s.split()) <= 20 for s in sentences)
          and "computer is on the left" in sentences[0] and "server is on the right" in sentences[0]
          and "Tick files or folders" in sentences[1] and "transfer" in sentences[1],
          f"welcome: short directions match both panes and explain ticking ({intro!r})")

    for theme_name in ("light", "dark"):
        set_theme(theme_name)
        pump(0.05)
        art = _JourneyArt()
        art.resize(560, art.height())
        image = QImage(art.size(), QImage.Format_ARGB32)
        image.fill(0)
        art.render(image)
        accent = theme.colors().accent

        def inked(x: float, y: float) -> bool:
            """Accent paint within 2 px of (x, y)?"""
            for dx in range(-2, 3):
                for dy in range(-2, 3):
                    px = image.pixelColor(round(x) + dx, round(y) + dy)
                    if (abs(px.red() - accent.red()) + abs(px.green() - accent.green())
                            + abs(px.blue() - accent.blue())) < 60:
                        return True
            return False

        # The geometry _JourneyArt.paintEvent uses.
        r_top, radius = 0.5, 38
        cy = r_top + 20 + radius
        gap = min(132.0, (art.width() - 1) / 4)
        mid_x = (art.width() - 1) / 2 + 0.5
        x0, x1 = mid_x - gap + radius + 14, mid_x + gap - radius - 14
        heads = {"to the server (top, pointing right)": inked(x1 - 1, cy - 7)
                 and inked(x1 - 6, cy - 12.5),
                 "to this computer (bottom, pointing left)": inked(x0 + 1, cy + 7)
                 and inked(x0 + 6, cy + 12.5)}
        check(all(heads.values()),
              f"[{theme_name}] welcome picture: arrows both ways {heads}")
    set_theme("dark")


def protocol_checks() -> None:
    """The connection type: ports follow it, FTP hides the SSH sign-in
    choices and warns when unencrypted, pasted schemes pick it, apply_to
    saves it, and the certificate dialog shows the server's words as text."""
    w = wizard(nothing)
    w.show_details()
    check(w.protocol() == "sftp" and w.port_field.text() == "22", "starts as SFTP on port 22")
    w.set_protocol("ftps")
    check(w.port_field.text() == "21", "FTPS moves an untouched port to 21")
    adv = w.advanced_box          # the choices live in Advanced, open or not
    check(not w.auto_choice.isVisibleTo(adv) and not w.password_choice.isVisibleTo(adv),
          "FTP kinds hide the SSH key / password choice")
    w.user.setText(USER)                     # empty would be a guest sign-in
    check("encrypted" in w.sign_in_note.text.text(), "FTPS says it signs in encrypted")
    check(not w.plain_ftp_note.isVisibleTo(w), "no plain-FTP warning for FTPS")
    w.set_protocol("ftps-implicit")
    check(w.port_field.text() == "990", "implicit FTPS uses 990")
    w.set_protocol("ftp")
    check(w.port_field.text() == "21" and w.plain_ftp_note.isVisibleTo(w)
          and w.plain_ftp_note.text.text() == PLAIN_FTP_WARNING, "plain FTP: port 21 and a warning")
    w.port.setText("2121")
    w.set_protocol("ftps")
    check(w.port_field.text() == "2121", "a port the user typed is kept")
    w.set_protocol("sftp")
    check(w.auto_choice.isVisibleTo(adv) and w.port_field.text() == "2121",
          "back to SFTP: the sign-in choice returns, the typed port stays")

    for pasted, current, want, port in (
            ("ftps://box.example.com", "sftp", "ftps-implicit", "990"),
            ("ftpes://me@box.example.com", "sftp", "ftps", "21"),
            ("ftp://box.example.com:2121", "sftp", "ftps", "2121"),
            ("ftp://box.example.com", "ftp", "ftp", "21"),
            ("sftp://box.example.com", "ftps", "sftp", "22")):
        w = wizard(nothing)
        w.show_details()
        w.set_protocol(current)
        w.address.setText(pasted)
        w._tidy_address()
        check(w.protocol() == want and w.address_field.text() == "box.example.com"
              and w.port_field.text() == port,
              f"pasting {pasted} with {current} chosen -> {w.protocol()} port {w.port_field.text()}")

    w = wizard(nothing)
    w.show_details()
    w.set_protocol("ftps")
    w.address.setText(HOST)
    w.user.setText("jane@example.com")
    check(w.validate(), "an FTP-style user name (jane@example.com) is accepted")
    s = Settings()
    w.apply_to(s)
    check((s.protocol, s.port, s.user) == ("ftps", 21, "jane@example.com"),
          f"apply_to saves the connection type: {(s.protocol, s.port, s.user)}")
    w.user.setText("-oProxyCommand=x")
    check(not w.validate(), "a user name starting with a dash is still refused")

    saved = Settings()
    saved.host, saved.user, saved.port, saved.protocol = HOST, USER, 990, "ftps-implicit"
    w = wizard(found, saved, first_run=False)
    check(w.protocol() == "ftps-implicit" and "FTPS (implicit TLS)" in w.summary_caption.text()
          and "port" not in w.summary_caption.text(),
          f"saved details show their type: {w.summary_caption.text()!r}")
    rclone_ftp = lambda name=None: {"host": HOST, "user": USER, "port": "21", "protocol": "ftps"}
    w = SetupWizard(Settings(), first_run=True, rclone_reader=rclone_ftp)
    check(w.protocol() == "ftps", "an rclone FTP remote pre-selects its type")

    hostile = types.SimpleNamespace(**vars(CERT))
    hostile.subject = "<b>evil</b> & <img src=x>"
    hostile.problems = ["<i>not</i> trusted"]
    t = TrustCertificateDialog("<b>host</b>", 21, hostile)
    check(t.fact_values["Issued to"].textFormat() == Qt.PlainText
          and t.fact_values["Issued to"].text() == hostile.subject
          and all(lab.textFormat() == Qt.PlainText for lab in t.problem_labels),
          "certificate details are shown as plain text")
    check(t.cancel_button.isDefault() and not t.trust_button.isDefault(),
          "Enter cancels; trusting is a click")
    check(t.fingerprint == CERT.sha256 and "\n" in t.fingerprint_label.text(),
          "the SHA-256 fingerprint is shown in two lines and copied whole")
    t = TrustCertificateDialog(HOST, 21, CERT, changed=True)
    check(not t.problem_labels and t.trust_button.text() == "Trust the new certificate",
          "a changed certificate says so plainly")


if __name__ == "__main__":
    if "--checks-only" not in sys.argv:
        render()
    checks()
