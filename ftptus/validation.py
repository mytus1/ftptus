"""Checks on untrusted input: remote names, host names, user names, passwords.

Remote content is named by anyone, so file and folder names can contain
anything a filesystem allows.  Every place that turns a name into a command,
a script line, a local path or rich text checks it here first.
"""
from __future__ import annotations

import ipaddress
import re

# C0 and C1 control characters, DEL, and the Unicode line/paragraph
# separators: anything that can end a line or rewrite what a terminal shows.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]")
_HOST_LABEL = re.compile(r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)")
# Letters, digits and . _ - as on any Unix system, plus @ and + for FTP
# accounts named like "jane@example.com".  Never a leading dash (it would read
# as an option), and nothing that could end a line or split "user,password".
_USER = re.compile(r"[A-Za-z0-9._][A-Za-z0-9._@+-]{0,127}")


def has_control_chars(text: str) -> bool:
    return bool(_CONTROL.search(text or ""))


# Unicode direction overrides, embeddings and isolates: they change the order
# a name is *displayed* in, so "invoice\u202egpj.exe" reads as "invoiceexe.jpg".
# A file named with them is disguising itself, so it is treated like one with
# control characters.  (Arabic and Hebrew names don't need them.)
_BIDI = re.compile("[\u202a-\u202e\u2066-\u2069]")


def has_direction_override(text: str) -> bool:
    return bool(_BIDI.search(text or ""))


def is_safe_remote_name(name: str) -> bool:
    """A single path component that is safe to turn into a local file name,
    to put in an lftp script, and to show as it really is."""
    if not name or name in (".", "..") or "/" in name or has_control_chars(name) \
            or has_direction_override(name):
        return False
    try:
        name.encode("utf-8")            # undecodable bytes arrive as surrogates
    except UnicodeEncodeError:
        return False
    return True


def is_safe_remote_path(path: str) -> bool:
    """An absolute remote path made only of safe components."""
    if not path.startswith("/") or has_control_chars(path):
        return False
    parts = [p for p in path.split("/") if p]
    return all(is_safe_remote_name(p) for p in parts)


# The only characters a host can contain: letters, digits, dots and hyphens
# for names; colons and brackets for IPv6; "%" before an IPv6 zone (the
# network interface, as in "fe80::1%eth0").  The host goes into lftp's
# "open" command and ssh's command line, so nothing else may get through:
# Python's ipaddress accepts almost anything after "%" (";", "!", newlines),
# which lftp would run as commands.
_HOST_CHARS = re.compile(r"[A-Za-z0-9._:%\[\]-]+")
_ZONE = re.compile(r"[A-Za-z0-9_.-]{1,15}")


def _ip(text: str):
    """The address `text` names, or None.  A zone must be an interface name."""
    if "%" in text:
        _, _, zone = text.partition("%")
        if not _ZONE.fullmatch(zone):
            return None
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def is_valid_host(host: str) -> bool:
    """A host name, an IPv4 address, or an IPv6 address (bracketed or not)."""
    if not host or len(host) > 253 or host.startswith("-") or not _HOST_CHARS.fullmatch(host):
        return False
    if host.startswith("[") and host.endswith("]"):
        return isinstance(_ip(host[1:-1]), ipaddress.IPv6Address)
    if _ip(host) is not None:
        return True
    if "%" in host or ":" in host or "[" in host or "]" in host:
        return False
    return all(_HOST_LABEL.fullmatch(label) for label in host.rstrip(".").split("."))


def is_valid_user(user: str) -> bool:
    return bool(_USER.fullmatch(user or ""))


# FTP's guest sign-in (RFC 1635): one of these user names, no password of the
# person's own.  ANONYMOUS_PASSWORD is the customary reply, the same one
# Python's ftplib sends, so browsing and transfers sign in alike.
ANONYMOUS_USER = "anonymous"
ANONYMOUS_PASSWORD = "anonymous@"


def is_anonymous(user: str) -> bool:
    """A guest sign-in: no password is asked for, kept or sent."""
    return (user or "").lower() in ("anonymous", "ftp")


def is_valid_password(password: str) -> bool:
    """Non-empty, and nothing that could end a line in an lftp script."""
    return bool(password) and not has_control_chars(password)
