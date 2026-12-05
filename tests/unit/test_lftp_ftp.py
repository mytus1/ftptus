"""lftp scripts for FTP, explicit FTPS and implicit FTPS: the protocol
settings, the certificate pin and its fingerprint, the open line, and that
every SFTP invariant (quoting, refusal, redaction, stdin only) still holds.
The SFTP script itself must not change by a byte."""
from __future__ import annotations

import hashlib
import re
import unittest
from unittest import mock

from ftptus import lftp
from ftptus.config import LFTP_SET_LINES, PROTOCOLS

FTP_KINDS = ("ftps", "ftps-implicit", "ftp")
TLS_KINDS = ("ftps", "ftps-implicit")
TRICKY_PASSWORD = 's3cr,et"x\\y'   # a comma, a double quote and a backslash

# SHA-1("abc"), the FIPS 180 test vector, as lftp writes a fingerprint.
ABC_FINGERPRINT = "A9:99:3E:36:47:06:81:6A:BA:3E:25:71:78:50:C2:6C:9C:D0:D8:9D"

# What build_script produces for SFTP (docs/guide.md, "How a transfer is run"); any
# change to it must be deliberate.  Changed twice since FTP arrived: the ssh
# keep-alive and connect timeout, and SFTP's own timeout and reconnect lines
# (lftp's defaults waited minutes on a dead connection and retried for days);
# then no speed limit, whatever /etc/lftp.conf says (lftp reads it even with
# --norc).
SFTP_GOLDEN = (
    "set sftp:max-packets-in-flight 64\n"
    "set net:connection-limit 0\n"
    "set net:limit-rate 0\n"
    "set net:limit-total-rate 0\n"
    "set file:use-fallocate false\n"
    "set pget:save-status 1s\n"
    "set xfer:clobber on\n"
    "set cmd:interactive false\n"
    "set log:enabled/xfer no\n"
    "set cmd:save-cwd-history no\n"
    "set cmd:save-rl-history no\n"
    'set sftp:connect-program "ssh -a -x -o Compression=no -c aes128-gcm@openssh.com'
    " -o StrictHostKeyChecking=yes -o UpdateHostKeys=no"
    " -o UserKnownHostsFile=~/.ssh/known_hosts -o GlobalKnownHostsFile=/dev/null"
    " -o PermitLocalCommand=no -o ClearAllForwardings=yes"
    ' -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o ConnectTimeout=20 -o BatchMode=yes"\n'
    "set net:timeout 45\n"
    "set net:max-retries 8\n"
    "set net:reconnect-interval-base 3\n"
    "set net:reconnect-interval-multiplier 1.5\n"
    "set net:reconnect-interval-max 30\n"
    "set pget:default-n 16\n"
    "set mirror:use-pget-n 16\n"
    'open -u "user," -p 22 sftp://sftp.example.com\n'
    "mirror -c --parallel=2 --use-pget-n=16 --no-symlinks --no-perms"
    ' "/home/user/Show" "/srv/drive/TV/Show"\n'
    "quit\n"
)


def args(**overrides) -> dict:
    base = dict(host="ftp.example.com", user="user", port=21, password=TRICKY_PASSWORD,
                remote_path="/pub/My Show [2024]", local_dir="/srv/drive/TV",
                local_name="My Show [2024]", is_dir=True, segments=16, parallel=2,
                protocol="ftps")
    base.update(overrides)
    return base


def script(**overrides) -> str:
    return lftp.build_script(**args(**overrides))


def lines(**overrides) -> list[str]:
    return script(**overrides).splitlines()


def open_line(text: str) -> str:
    found = [ln for ln in text.splitlines() if ln.startswith("open ")]
    if len(found) != 1:
        raise AssertionError(f"expected exactly one open line, got {found!r}")
    return found[0]


class SftpUnchangedTest(unittest.TestCase):
    def sftp_args(self, **overrides) -> dict:
        base = dict(host="sftp.example.com", user="user", port=22, password=None,
                    remote_path="/home/user/Show", local_dir="/srv/drive/TV",
                    local_name="Show", is_dir=True, segments=16, parallel=2)
        base.update(overrides)
        return base

    def test_default_script_is_byte_for_byte_what_it_was(self):
        self.assertEqual(lftp.build_script(**self.sftp_args()), SFTP_GOLDEN)

    def test_explicit_sftp_is_the_default(self):
        self.assertEqual(lftp.build_script(**self.sftp_args(protocol="sftp")), SFTP_GOLDEN)

    def test_a_certificate_means_nothing_to_sftp(self):
        self.assertEqual(lftp.build_script(**self.sftp_args(protocol="sftp", cert_der=b"abc")),
                         SFTP_GOLDEN)


class ProtocolChoiceTest(unittest.TestCase):
    def test_every_protocol_in_settings_builds_a_script(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                self.assertTrue(script(protocol=protocol).endswith("quit\n"))

    def test_an_unknown_protocol_is_refused(self):
        for protocol in ("", "FTP", "ftpes", "sftp\n!sh", "http", None):
            with self.subTest(protocol=protocol), self.assertRaises(lftp.ScriptError) as caught:
                script(protocol=protocol)
            self.assertIn("connection type", str(caught.exception))

    def test_url_scheme_per_protocol(self):
        # Explicit FTPS is an ftp:// URL upgraded with AUTH TLS; ftps:// is
        # lftp's implicit TLS.
        expected = {"ftps": "ftp://ftp.example.com", "ftps-implicit": "ftps://ftp.example.com",
                    "ftp": "ftp://ftp.example.com"}
        for protocol, url in expected.items():
            with self.subTest(protocol=protocol):
                self.assertTrue(open_line(script(protocol=protocol)).endswith(f" -p 21 {url}"))

    def test_open_line_carries_user_password_and_port(self):
        self.assertEqual(open_line(script(protocol="ftps-implicit", port=990)),
                         'open -u "user,s3cr,et\\"x\\\\y" -p 990 ftps://ftp.example.com')

    def test_no_password_signs_in_with_an_empty_one_rather_than_a_prompt(self):
        self.assertEqual(open_line(script(protocol="ftp", password=None)),
                         'open -u "user," -p 21 ftp://ftp.example.com')

    def test_bare_ipv6_address_is_bracketed(self):
        for protocol in FTP_KINDS:
            with self.subTest(protocol=protocol):
                self.assertRegex(open_line(script(protocol=protocol, host="2001:db8::1")),
                                 r" ftps?://\[2001:db8::1\]$")


class FtpSettingsTest(unittest.TestCase):
    def test_no_sftp_settings_in_an_ftp_script(self):
        for protocol in FTP_KINDS:
            with self.subTest(protocol=protocol):
                self.assertFalse([ln for ln in lines(protocol=protocol) if "sftp:" in ln])
                self.assertNotIn("ssh ", script(protocol=protocol))

    def test_the_shared_tuning_is_kept(self):
        shared = [ln for ln in LFTP_SET_LINES if not ln.startswith("set sftp:")]
        for protocol in FTP_KINDS:
            got = lines(protocol=protocol)
            for line in shared:
                with self.subTest(protocol=protocol, line=line):
                    self.assertIn(line, got)

    def test_every_setting_is_set_once(self):
        for protocol in FTP_KINDS:
            names = [ln.split()[1] for ln in lines(protocol=protocol, cert_der=b"abc")
                     if ln.startswith("set ")]
            with self.subTest(protocol=protocol):
                self.assertEqual(len(names), len(set(names)))

    def test_refused_connections_retry_soon_and_give_up(self):
        # Measured against a server allowing 2 connections per address: see
        # FTP_CONNECTION_LINES.
        for protocol in FTP_KINDS:
            got = lines(protocol=protocol)
            for line in ("set net:max-retries 6", "set net:reconnect-interval-base 3",
                         "set net:reconnect-interval-multiplier 1.5",
                         "set net:reconnect-interval-max 30"):
                with self.subTest(protocol=protocol, line=line):
                    self.assertIn(line, got)

    def test_lftps_dynamic_connection_limit_stays_off(self):
        # A positive net:connection-limit makes every 421 lower it for good.
        for protocol in FTP_KINDS:
            with self.subTest(protocol=protocol):
                self.assertEqual([ln for ln in lines(protocol=protocol)
                                  if ln.startswith("set net:connection-limit")],
                                 ["set net:connection-limit 0"])

    def test_passive_mode_always_and_no_proxy(self):
        for protocol in FTP_KINDS:
            got = lines(protocol=protocol)
            with self.subTest(protocol=protocol):
                self.assertIn("set ftp:passive-mode on", got)
                self.assertIn("set ftp:auto-passive-mode no", got)
                self.assertIn('set ftp:proxy ""', got)

    def test_ftps_is_forced_on_control_listings_and_data(self):
        for protocol in TLS_KINDS:
            got = lines(protocol=protocol)
            for line in ("set ftp:ssl-allow yes", "set ftp:ssl-force yes",
                         "set ftp:ssl-auth TLS", "set ftp:ssl-protect-data yes",
                         "set ftp:ssl-protect-list yes", "set ftp:ssl-use-ccc no"):
                with self.subTest(protocol=protocol, line=line):
                    self.assertIn(line, got)

    def test_ftps_checks_the_certificate_and_the_host_name(self):
        for protocol in TLS_KINDS:
            got = lines(protocol=protocol)
            with self.subTest(protocol=protocol):
                self.assertIn("set ssl:verify-certificate yes", got)
                self.assertIn("set ssl:check-hostname yes", got)
                self.assertFalse([ln for ln in got if "verify-certificate/" in ln])
                self.assertFalse([ln for ln in got if ln.endswith((" no", " off", " false"))
                                  and "ssl:" in ln and "ssl-use-ccc" not in ln])

    def test_plain_ftp_never_tries_tls_to_then_fall_back(self):
        got = lines(protocol="ftp")
        self.assertIn("set ftp:ssl-allow no", got)
        self.assertNotIn("set ftp:ssl-force yes", got)
        self.assertNotIn("set ftp:ssl-allow yes", got)

    def test_plain_ftp_ignores_a_certificate(self):
        self.assertEqual(script(protocol="ftp", cert_der=b"abc"), script(protocol="ftp"))

    def test_everything_is_set_before_the_connection_is_opened(self):
        for protocol in FTP_KINDS:
            got = lines(protocol=protocol, cert_der=b"abc")
            opened_at = got.index(open_line(script(protocol=protocol, cert_der=b"abc")))
            with self.subTest(protocol=protocol):
                self.assertTrue(all(ln.startswith("set ") for ln in got[:opened_at]))
                self.assertEqual(got[opened_at + 2:], ["quit"])

    def test_folder_and_file_jobs(self):
        self.assertIn('mirror -c --parallel=2 --use-pget-n=16 --no-symlinks --no-perms '
                      '"/pub/My Show [2024]" "/srv/drive/TV/My Show [2024]"', lines())
        self.assertIn('pget -c -n 4 "/pub/a.mkv" -o "/srv/drive/TV/a.mkv"',
                      lines(is_dir=False, remote_path="/pub/a.mkv", local_name="a.mkv",
                            segments=4))

    def test_verbose_adds_debug_3(self):
        self.assertIn(f"debug {lftp.DEBUG_LEVEL}", lines(verbose=True))
        self.assertNotIn(f"debug {lftp.DEBUG_LEVEL}", lines())

    def test_every_line_is_a_single_command(self):
        for protocol in FTP_KINDS:
            text = script(protocol=protocol, cert_der=b"abc")
            with self.subTest(protocol=protocol):
                self.assertEqual(len(text.splitlines()), text.count("\n"))
                self.assertFalse(any(ln.startswith("!") for ln in text.splitlines()))


class CertificatePinTest(unittest.TestCase):
    def test_fingerprint_is_sha1_upper_case_hex_pairs_with_colons(self):
        self.assertEqual(lftp.cert_fingerprint(b"abc"), ABC_FINGERPRINT)

    def test_fingerprint_shape_for_any_certificate(self):
        der = bytes(range(256)) * 7
        fp = lftp.cert_fingerprint(der)
        self.assertRegex(fp, r"^[0-9A-F]{2}(:[0-9A-F]{2}){19}$")
        self.assertEqual(fp.replace(":", "").lower(), hashlib.sha1(der).hexdigest())

    def test_bytearray_and_memoryview_are_the_same_certificate(self):
        self.assertEqual(lftp.cert_fingerprint(bytearray(b"abc")), ABC_FINGERPRINT)
        self.assertEqual(lftp.cert_fingerprint(memoryview(b"abc")), ABC_FINGERPRINT)

    def test_nothing_or_text_is_not_a_certificate(self):
        for der in (b"", "abc", None, 42):
            with self.subTest(der=der), self.assertRaises(lftp.ScriptError):
                lftp.cert_fingerprint(der)

    def test_pinned_certificate_gets_lftps_per_certificate_closure(self):
        for protocol in TLS_KINDS:
            with self.subTest(protocol=protocol):
                self.assertIn(f'set "ssl:verify-certificate/{ABC_FINGERPRINT}" no',
                              lines(protocol=protocol, cert_der=b"abc"))

    def test_the_pin_does_not_relax_anything_else(self):
        pinned = lines(cert_der=b"abc")
        unpinned = lines()
        self.assertEqual([ln for ln in pinned if "verify-certificate/" not in ln], unpinned)
        self.assertIn("set ssl:verify-certificate yes", pinned)
        self.assertIn("set ssl:check-hostname yes", pinned)

    def test_an_empty_certificate_pins_nothing(self):
        self.assertEqual(script(cert_der=b""), script())

    def test_a_certificate_that_isnt_bytes_is_refused(self):
        with self.assertRaises(lftp.ScriptError):
            script(cert_der="MIIB...")

    def test_a_fingerprint_with_a_control_character_never_reaches_the_script(self):
        for bad in ("AA:BB\n!touch PWNED", ABC_FINGERPRINT + "\r", ABC_FINGERPRINT + " "):
            with self.subTest(bad=bad), \
                    mock.patch.object(lftp, "cert_fingerprint", return_value=bad), \
                    self.assertRaises(lftp.ScriptError):
                script(cert_der=b"abc")

    def test_a_fingerprint_of_the_wrong_shape_is_refused(self):
        for bad in ("a9:99", ABC_FINGERPRINT.lower(), ABC_FINGERPRINT.replace(":", ""),
                    ABC_FINGERPRINT + '" no\nset x', "*"):
            with self.subTest(bad=bad), \
                    mock.patch.object(lftp, "cert_fingerprint", return_value=bad), \
                    self.assertRaises(lftp.ScriptError):
                script(cert_der=b"abc")


class FtpRefusalTest(unittest.TestCase):
    """The same unsafe values are refused whatever the protocol."""

    def test_unsafe_names_and_settings_are_refused(self):
        for protocol in FTP_KINDS:
            for overrides in (dict(remote_path="/pub/a\n!touch PWNED"), dict(local_name=".."),
                              dict(local_name="a\rb"), dict(local_dir="/srv/a\nb"),
                              dict(host="h;x"), dict(user="a b"), dict(user="u,v"),
                              dict(password="pw\n!touch PWNED"), dict(port=0),
                              dict(port=70000), dict(segments="16\n!sh")):
                with self.subTest(protocol=protocol, **{k: repr(v) for k, v in overrides.items()}), \
                        self.assertRaises(lftp.ScriptError):
                    script(protocol=protocol, **overrides)


class FtpRedactionTest(unittest.TestCase):
    def test_password_appears_only_on_the_open_line(self):
        for protocol in FTP_KINDS:
            text = script(protocol=protocol)
            with self.subTest(protocol=protocol):
                self.assertEqual([ln for ln in text.splitlines() if "s3cr" in ln],
                                 [open_line(text)])

    def test_redact_hides_the_password_on_ftp_open_lines(self):
        expected = {"ftps": 'open -u "user,<password redacted>" -p 21 ftp://ftp.example.com',
                    "ftps-implicit": 'open -u "user,<password redacted>" -p 21 ftps://ftp.example.com',
                    "ftp": 'open -u "user,<password redacted>" -p 21 ftp://ftp.example.com'}
        for protocol, want in expected.items():
            with self.subTest(protocol=protocol):
                redacted = lftp.redact(script(protocol=protocol, cert_der=b"abc"))
                self.assertNotIn("s3cr", redacted)
                self.assertEqual(open_line(redacted), want)

    def test_script_for_log_is_built_without_the_password(self):
        for protocol in FTP_KINDS:
            shown = lftp.script_for_log(**args(protocol=protocol, cert_der=b"abc"))
            real = script(protocol=protocol, cert_der=b"abc")
            with self.subTest(protocol=protocol):
                self.assertNotIn("s3cr", shown)
                self.assertIn("<password redacted>", open_line(shown))
                self.assertEqual([ln for ln in shown.splitlines() if not ln.startswith("open ")],
                                 [ln for ln in real.splitlines() if not ln.startswith("open ")])

    def test_the_fingerprint_is_not_a_secret_and_stays_in_the_log(self):
        shown = lftp.script_for_log(**args(cert_der=b"abc"))
        self.assertIn(ABC_FINGERPRINT, shown)

    def test_redaction_of_a_password_with_quotes_and_commas(self):
        line = open_line(lftp.redact(script(password='a,"b",c\\')))
        self.assertTrue(re.fullmatch(r'open -u "user,<password redacted>" -p 21 ftp://\S+', line),
                        line)


# ---- uploads, all four protocols ------------------------------------------------------
def upload_args(**overrides) -> dict:
    base = dict(host="ftp.example.com", user="user", port=21, password=TRICKY_PASSWORD,
                local_path="/home/user/My Show [2024]", remote_path="/pub/My Show [2024]",
                is_dir=True, parallel=2, mode="new", protocol="ftps")
    base.update(overrides)
    return base


def upload(**overrides) -> str:
    return lftp.build_upload_script(**upload_args(**overrides))


class UploadEveryProtocolTest(unittest.TestCase):
    def test_every_protocol_and_mode_builds_a_script(self):
        for protocol in PROTOCOLS:
            for is_dir in (False, True):
                for mode in lftp.UPLOAD_MODES:
                    if is_dir and mode == "restart":
                        continue
                    with self.subTest(protocol=protocol, is_dir=is_dir, mode=mode):
                        text = upload(protocol=protocol, is_dir=is_dir, mode=mode,
                                      overwrite=mode == "replace")
                        self.assertTrue(text.endswith("quit\n"))
                        self.assertEqual(len(text.splitlines()), text.count("\n"))

    def test_the_connection_part_is_the_downloads_for_every_protocol(self):
        down_only = ("set pget:default-n 16", "set mirror:use-pget-n 16", *lftp.FTPS_UPLOAD_LINES)
        for protocol in PROTOCOLS:
            for cert in (None, b"abc"):
                with self.subTest(protocol=protocol, cert=cert):
                    down = lines(protocol=protocol, cert_der=cert)
                    up = [ln for ln in upload(protocol=protocol, cert_der=cert).splitlines()
                          if ln not in lftp.FTPS_UPLOAD_LINES]
                    down = down[:down.index(open_line("\n".join(down))) + 1]
                    up = up[:up.index(open_line("\n".join(up))) + 1]
                    self.assertEqual(up, [ln for ln in down if ln not in down_only])

    def test_ftps_uploads_are_encrypted_and_pinned(self):
        for protocol in TLS_KINDS:
            text = upload(protocol=protocol, cert_der=b"abc").splitlines()
            with self.subTest(protocol=protocol):
                self.assertIn("set ftp:ssl-force yes", text)
                self.assertIn("set ftp:ssl-protect-data yes", text)
                self.assertIn(f'set "ssl:verify-certificate/{ABC_FINGERPRINT}" no', text)

    def test_plain_ftp_uploads_never_try_tls_and_sftp_uploads_use_the_pinned_ssh(self):
        self.assertIn("set ftp:ssl-allow no", upload(protocol="ftp").splitlines())
        sftp = upload(protocol="sftp", password=None)
        self.assertIn(f'set sftp:connect-program "{lftp.SSH_COMMAND} -o BatchMode=yes"',
                      sftp.splitlines())
        self.assertNotIn("set ftp:", sftp)

    def test_the_password_appears_only_on_the_open_line(self):
        for protocol in FTP_KINDS:
            text = upload(protocol=protocol, is_dir=False, mode="replace", overwrite=True)
            with self.subTest(protocol=protocol):
                self.assertEqual([ln for ln in text.splitlines() if "s3cr" in ln], [open_line(text)])
                self.assertNotIn("s3cr", lftp.upload_script_for_log(**upload_args(protocol=protocol)))

    def test_unsafe_names_are_refused_whatever_the_protocol(self):
        for protocol in PROTOCOLS:
            for overrides in (dict(remote_path="/pub/a\n!touch PWNED"),
                              dict(local_path="/home/user/a\rb"), dict(remote_path="/pub/.."),
                              dict(local_path="/home/user/x‮gpj")):
                with self.subTest(protocol=protocol, **{k: repr(v) for k, v in overrides.items()}), \
                        self.assertRaises(lftp.ScriptError):
                    upload(protocol=protocol, **overrides)


# ---- hardening (audit, phase 2) -------------------------------------------------------
class HostInTheUrlTest(unittest.TestCase):
    """The URL in `open` isn't quoted: whatever validation lets through, only
    host characters may reach it."""

    def test_a_hostile_host_never_reaches_the_script_even_past_validation(self):
        hostile = r"fe80::1%x;!a=touch$'\x20'PWNED;${=a};#"
        with mock.patch.object(lftp, "is_valid_host", return_value=True):
            for builder in (script, upload):
                for host in (hostile, "h st", "h\tst", "a;b", "h!x", "h`x`", "h$x", "h#x"):
                    with self.subTest(builder=builder.__name__, host=host), \
                            self.assertRaises(lftp.ScriptError) as caught:
                        builder(host=host)
                    self.assertEqual(str(caught.exception),
                                     "The server address in Settings isn't valid.")

    def test_real_hosts_still_work(self):
        for host, url in (("ftp.example.com", "ftp://ftp.example.com"),
                          ("2001:db8::1", "ftp://[2001:db8::1]"),
                          ("fe80::1%eth0", "ftp://[fe80::1%eth0]"),
                          ("192.0.2.7", "ftp://192.0.2.7")):
            with self.subTest(host=host):
                self.assertTrue(open_line(script(host=host)).endswith(url))


class PassiveAddressTest(unittest.TestCase):
    def test_ftp_data_connections_ignore_the_address_in_the_pasv_reply(self):
        for protocol in FTP_KINDS:
            for text in (script(protocol=protocol), upload(protocol=protocol)):
                with self.subTest(protocol=protocol):
                    lines = text.splitlines()
                    self.assertIn("set ftp:ignore-pasv-address yes", lines)
                    self.assertLess(lines.index("set ftp:ignore-pasv-address yes"),
                                    lines.index(open_line(text)))
        self.assertNotIn("pasv", lftp.build_script(**SftpUnchangedTest().sftp_args()))


class SftpPatienceTest(unittest.TestCase):
    def sftp(self, **overrides) -> str:
        return lftp.build_script(**SftpUnchangedTest().sftp_args(**overrides))

    def test_sftp_reconnects_soon_and_gives_up_eventually(self):
        lines = self.sftp().splitlines()
        for line in lftp.SFTP_CONNECTION_LINES:
            self.assertIn(line, lines)
            self.assertLess(lines.index(line), lines.index(open_line(self.sftp())))
        self.assertIn("set net:timeout 45", lines)
        self.assertIn("set net:max-retries 8", lines)

    def test_ssh_notices_a_dead_connection_and_a_server_that_never_answers(self):
        for option in ("-o ServerAliveInterval=15", "-o ServerAliveCountMax=3",
                       "-o ConnectTimeout=20"):
            for password in (None, "pw"):
                with self.subTest(option=option, password=password):
                    self.assertIn(f" {option}", self.sftp(password=password))

    def test_ftp_keeps_its_own_lines(self):
        text = script()
        self.assertNotIn("set net:max-retries 8", text)
        self.assertIn("set net:max-retries 6", text)


class FtpsUploadsUseTls12Test(unittest.TestCase):
    LINE = 'set ssl:priority "NORMAL:-VERS-TLS1.3"'

    def test_ftps_uploads_offer_tls_1_2_at_most(self):
        for protocol in TLS_KINDS:
            for is_dir in (False, True):
                text = upload(protocol=protocol, is_dir=is_dir).splitlines()
                with self.subTest(protocol=protocol, is_dir=is_dir):
                    self.assertIn(self.LINE, text)
                    self.assertLess(text.index(self.LINE), text.index(open_line("\n".join(text))))

    def test_downloads_plain_ftp_and_sftp_are_unchanged(self):
        for protocol in TLS_KINDS:
            self.assertNotIn("ssl:priority", script(protocol=protocol))
        self.assertNotIn("ssl:priority", upload(protocol="ftp"))
        self.assertNotIn("ssl:priority", upload(protocol="sftp", password=None))


if __name__ == "__main__":
    unittest.main()
