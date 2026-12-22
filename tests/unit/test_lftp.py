"""lftp script construction: quoting, refusing unsafe values (server names
are untrusted), explicit local targets, the pinned ssh command, log
redaction and how lftp is launched."""
from __future__ import annotations

import unittest
from unittest import mock

from ftptus import lftp
from ftptus.config import LFTP_SET_LINES

TRICKY_PASSWORD = 's3cr,et"x\\y'   # a comma, a double quote and a backslash

# Names that must never reach an lftp script: lftp ends a command at any of
# these line breaks even inside quotes, and `!` then runs a shell command.
INJECTIONS = {
    "LF": "Movie.2024.1080p\n!cd;touch PWNED\n.mkv",
    "CR": "Movie\r!cd;touch PWNED\r.mkv",
    "VT/FF": "Movie\x0b!cd;touch PWNED\x0c.mkv",
    "NUL": "Movie\x00.mkv",
    "ESC": "Movie\x1b[2J.mkv",
    "DEL": "Movie\x7f.mkv",
    "NEL": "Movie\u0085!cd;touch PWNED\u0085.mkv",
    "LINE SEPARATOR": "Movie !cd;touch PWNED .mkv",
    "PARAGRAPH SEPARATOR": "Movie .mkv",
}


def script_args(**overrides) -> dict:
    args = dict(
        host="sftp.example.com", user="user", port=22, password=None,
        remote_path="/home/user/files/My Show [2024].S01", local_dir="/srv/test-drive/TV",
        local_name="My Show [2024].S01", is_dir=True, segments=16, parallel=2,
    )
    args.update(overrides)
    return args


def folder_script(**overrides) -> str:
    return lftp.build_script(**script_args(**overrides))


def file_script(**overrides) -> str:
    args = dict(host="h", port=2222, password=TRICKY_PASSWORD, remote_path="/a/b.mkv",
                local_dir="/srv/test-drive/d", local_name="b.mkv", is_dir=False)
    args.update(overrides)
    return lftp.build_script(**script_args(**args))


def open_line(script: str) -> str:
    lines = [ln for ln in script.splitlines() if ln.startswith("open ")]
    if len(lines) != 1:
        raise AssertionError(f"expected exactly one open line, got {lines!r}")
    return lines[0]


def connect_line(script: str) -> str:
    lines = [ln for ln in script.splitlines() if ln.startswith("set sftp:connect-program ")]
    if len(lines) != 1:
        raise AssertionError(f"expected exactly one connect-program line, got {lines!r}")
    return lines[0]


class QuoteTest(unittest.TestCase):
    def test_wraps_value_in_double_quotes(self):
        self.assertEqual(lftp.quote("My Show [2024]"), '"My Show [2024]"')

    def test_escapes_backslashes_and_double_quotes_for_lftps_parser(self):
        self.assertEqual(lftp.quote('a\\b"c'), '"a\\\\b\\"c"')

    def test_shell_and_lftp_punctuation_inside_the_quotes_is_left_as_text(self):
        for name in ("a;!b", "$HOME `id`", "x & y | z", "-starts-with-dash"):
            with self.subTest(name=name):
                self.assertEqual(lftp.quote(name), f'"{name}"')

    def test_refuses_every_kind_of_line_break_and_control_character(self):
        for label, name in INJECTIONS.items():
            with self.subTest(label), self.assertRaises(lftp.ScriptError):
                lftp.quote(name)

    def test_script_errors_are_value_errors_with_a_plain_message(self):
        with self.assertRaises(ValueError) as caught:
            lftp.quote("a\nb")
        self.assertNotIn("\n", str(caught.exception))


class UnsafeNamesAreRefusedTest(unittest.TestCase):
    def test_injection_in_a_remote_file_name_is_refused(self):
        for label, name in INJECTIONS.items():
            with self.subTest(label), self.assertRaises(lftp.ScriptError) as caught:
                file_script(remote_path=f"/data/{name}", local_name="safe.mkv")
            self.assertEqual(str(caught.exception), lftp.UNSAFE_NAME)

    def test_injection_in_a_remote_folder_name_is_refused(self):
        for label, name in INJECTIONS.items():
            with self.subTest(label), self.assertRaises(lftp.ScriptError):
                folder_script(remote_path=f"/data/{name}/Show", local_name="Show")

    def test_injection_in_the_local_name_is_refused(self):
        for label, name in INJECTIONS.items():
            with self.subTest(label), self.assertRaises(lftp.ScriptError):
                file_script(local_name=name)

    def test_names_that_would_leave_the_destination_are_refused(self):
        for name in ("..", ".", "sub/..", "../x", "a/b", ""):
            with self.subTest(name=name), self.assertRaises(lftp.ScriptError):
                folder_script(local_name=name)

    def test_remote_paths_must_be_absolute_and_free_of_dot_dot(self):
        for path in ("relative/x", "/data/../etc", "/data/sub/.."):
            with self.subTest(path=path), self.assertRaises(lftp.ScriptError):
                folder_script(remote_path=path)

    def test_local_folder_must_be_absolute_and_free_of_control_characters(self):
        for local_dir in ("relative", "-oops", "/srv/a\nb"):
            with self.subTest(local_dir=local_dir), self.assertRaises(lftp.ScriptError):
                folder_script(local_dir=local_dir)

    def test_invalid_connection_settings_are_refused(self):
        for overrides in (dict(host="h;x"), dict(host="-oProxyCommand=x"), dict(host=""),
                          dict(user="a b"), dict(user="-l"), dict(user="u,v"),
                          dict(password="pw\n!touch PWNED"), dict(port=0), dict(port=70000),
                          dict(port="22\n!x"), dict(segments="16\n!sh"), dict(parallel=0)):
            with self.subTest(**{k: repr(v) for k, v in overrides.items()}), \
                    self.assertRaises(lftp.ScriptError):
                folder_script(**overrides)

    def test_password_error_does_not_echo_the_password(self):
        with self.assertRaises(lftp.ScriptError) as caught:
            folder_script(password="hunter2\n")
        self.assertNotIn("hunter2", str(caught.exception))


class FolderJobScriptTest(unittest.TestCase):
    def test_folder_job_mirrors_with_resume_parallel_files_and_segments(self):
        self.assertIn("mirror -c --parallel=2 --use-pget-n=16 ", folder_script())

    def test_links_on_the_server_are_not_recreated_and_permissions_are_ignored(self):
        mirror = next(ln for ln in folder_script().splitlines() if ln.startswith("mirror "))
        self.assertIn(" --no-symlinks ", mirror)
        self.assertIn(" --no-perms ", mirror)

    def test_remote_path_with_spaces_and_brackets_is_quoted(self):
        self.assertIn('"/home/user/files/My Show [2024].S01"', folder_script())

    def test_lftp_gets_the_exact_local_folder_not_a_parent_to_derive_it_in(self):
        self.assertTrue(folder_script().splitlines()[-2].endswith(
            '"/home/user/files/My Show [2024].S01" "/srv/test-drive/TV/My Show [2024].S01"'))

    def test_local_name_can_differ_from_the_remote_name(self):
        script = folder_script(local_name="Renamed")
        self.assertIn('"/srv/test-drive/TV/Renamed"', script)

    def test_target_folder_that_ends_in_a_slash_is_not_doubled(self):
        script = folder_script(local_dir="/srv/test-drive/TV/")
        self.assertIn('"/srv/test-drive/TV/My Show [2024].S01"', script)
        self.assertNotIn("TV//", script)


class FileJobScriptTest(unittest.TestCase):
    def test_file_job_uses_segmented_pget_with_resume_to_the_exact_file(self):
        self.assertIn('pget -c -n 16 "/a/b.mkv" -o "/srv/test-drive/d/b.mkv"', file_script())

    def test_segment_count_is_also_the_default_for_pget_and_mirror(self):
        script = file_script(segments=8)
        self.assertIn("set pget:default-n 8", script)
        self.assertIn("set mirror:use-pget-n 8", script)

    def test_quotes_and_backslashes_in_names_are_escaped(self):
        script = file_script(remote_path='/a/x "y" \\z.mkv', local_name='x "y" \\z.mkv')
        self.assertIn('pget -c -n 16 "/a/x \\"y\\" \\\\z.mkv" -o "/srv/test-drive/d/x \\"y\\" \\\\z.mkv"',
                      script)


class SignInTest(unittest.TestCase):
    def test_key_auth_gives_lftp_an_empty_password_so_it_never_stops_to_ask(self):
        self.assertEqual(open_line(folder_script()), 'open -u "user," -p 22 sftp://sftp.example.com')

    def test_password_job_passes_user_and_escaped_password_to_open(self):
        self.assertEqual(open_line(file_script()),
                         'open -u "user,s3cr,et\\"x\\\\y" -p 2222 sftp://h')

    def test_a_guest_ftp_sign_in_sends_the_customary_password(self):
        for protocol, scheme in (("ftp", "ftp"), ("ftps", "ftp"), ("ftps-implicit", "ftps")):
            with self.subTest(protocol=protocol):
                line = open_line(folder_script(protocol=protocol, user="anonymous", port=21))
                self.assertEqual(line, f'open -u "anonymous,anonymous@" -p 21 {scheme}://sftp.example.com')

    def test_a_guest_name_on_sftp_is_just_a_user_name(self):
        self.assertEqual(open_line(folder_script(user="anonymous")),
                         'open -u "anonymous," -p 22 sftp://sftp.example.com')

    def test_a_guest_given_a_password_uses_it(self):
        line = open_line(folder_script(protocol="ftp", user="ftp", port=21, password="pw"))
        self.assertEqual(line, 'open -u "ftp,pw" -p 21 ftp://sftp.example.com')

    def test_bare_ipv6_address_is_bracketed_in_the_url(self):
        self.assertTrue(open_line(folder_script(host="2001:db8::1")).endswith("sftp://[2001:db8::1]"))
        self.assertTrue(open_line(folder_script(host="[2001:db8::1]")).endswith("sftp://[2001:db8::1]"))


class ConnectProgramTest(unittest.TestCase):
    """The ssh lftp runs: the spec's transfer options plus a pinned host-key
    policy, so a relaxed ~/.ssh/config can't loosen it."""

    PINNED = ("-o StrictHostKeyChecking=yes", "-o UpdateHostKeys=no",
              "-o UserKnownHostsFile=~/.ssh/known_hosts", "-o GlobalKnownHostsFile=/dev/null",
              "-o PermitLocalCommand=no", "-o ClearAllForwardings=yes")

    def test_keeps_the_transfer_options(self):
        self.assertTrue(connect_line(folder_script()).startswith(
            'set sftp:connect-program "ssh -a -x -o Compression=no -c aes128-gcm@openssh.com '))

    def test_pins_the_host_key_policy_in_both_sign_in_modes(self):
        for script in (folder_script(), file_script()):
            for option in self.PINNED:
                with self.subTest(option=option):
                    self.assertIn(f" {option}", connect_line(script))

    def test_key_sign_in_runs_ssh_in_batch_mode(self):
        self.assertIn(" -o BatchMode=yes", connect_line(folder_script()))

    def test_password_sign_in_keeps_ssh_able_to_prompt(self):
        self.assertNotIn("BatchMode", connect_line(file_script()))

    def test_set_before_the_connection_is_opened(self):
        lines = folder_script().splitlines()
        self.assertLess(lines.index(connect_line(folder_script())),
                        lines.index(open_line(folder_script())))

    def test_nothing_from_the_job_or_settings_goes_into_the_shell_string(self):
        line = connect_line(file_script(host="sftp.example.com", user="someone"))
        for value in ("sftp.example.com", "someone", "s3cr", "b.mkv"):
            self.assertNotIn(value, line)


class TuningTest(unittest.TestCase):
    def test_every_job_carries_the_per_job_tuning_so_lftprc_is_not_needed(self):
        for script in (folder_script(), file_script()):
            for line in ("set sftp:max-packets-in-flight 64",
                         "set net:connection-limit 0",
                         "set file:use-fallocate false"):
                with self.subTest(line=line):
                    self.assertIn(line, script.splitlines())

    def test_no_speed_limit_from_any_rc_file(self):
        for script in (folder_script(), file_script()):
            for line in ("set net:limit-rate 0", "set net:limit-total-rate 0"):
                with self.subTest(line=line):
                    self.assertIn(line, script.splitlines())

    def test_lftp_keeps_no_history_or_transfer_log_of_its_own(self):
        for line in ("set log:enabled/xfer no", "set cmd:save-cwd-history no",
                     "set cmd:save-rl-history no"):
            with self.subTest(line=line):
                self.assertIn(line, folder_script().splitlines())

    def test_tuning_is_set_before_the_connection_is_opened(self):
        lines = folder_script().splitlines()
        opened_at = lines.index(open_line(folder_script()))
        for line in LFTP_SET_LINES:
            with self.subTest(line=line):
                self.assertLess(lines.index(line), opened_at)

    def test_progress_is_saved_every_second_so_a_resume_loses_little(self):
        self.assertIn("set pget:save-status 1s", folder_script().splitlines())

    def test_verbose_adds_debug_3(self):
        self.assertIn(f"debug {lftp.DEBUG_LEVEL}", folder_script(verbose=True).splitlines())

    def test_quiet_by_default(self):
        self.assertNotIn(f"debug {lftp.DEBUG_LEVEL}", folder_script())

    def test_script_ends_with_quit(self):
        self.assertEqual(file_script().splitlines()[-1], "quit")

    def test_every_line_is_a_single_command(self):
        for script in (folder_script(), file_script()):
            self.assertEqual(len(script.splitlines()), script.count("\n"))
            self.assertFalse(any(ln.startswith("!") for ln in script.splitlines()))


class RedactTest(unittest.TestCase):
    def test_redacted_log_text_has_no_password(self):
        redacted = lftp.redact(file_script())
        self.assertNotIn("s3cr", redacted)
        self.assertIn('open -u "user,<password redacted>" -p 2222 sftp://h', redacted)

    def test_redacted_log_text_keeps_user_host_and_port(self):
        line = open_line(lftp.redact(file_script()))
        self.assertTrue(line.startswith('open -u "user,'), line)
        self.assertTrue(line.endswith(" -p 2222 sftp://h"), line)

    def test_redaction_leaves_every_other_line_untouched(self):
        script = file_script()
        original = [ln for ln in script.splitlines() if not ln.startswith("open ")]
        redacted = [ln for ln in lftp.redact(script).splitlines()
                    if not ln.startswith("open ")]
        self.assertEqual(redacted, original)

    def test_key_auth_log_line_does_not_claim_a_password_was_redacted(self):
        script = folder_script()
        self.assertNotIn("redacted", lftp.redact(script))
        self.assertEqual(open_line(lftp.redact(script)), open_line(script))


class ScriptForLogTest(unittest.TestCase):
    """The job log's copy of the script is built without the password, rather
    than scrubbed afterwards."""

    def file_args(self, **overrides) -> dict:
        args = script_args(host="h", port=2222, password=TRICKY_PASSWORD, remote_path="/a/b.mkv",
                           local_dir="/srv/test-drive/d", local_name="b.mkv", is_dir=False)
        args.update(overrides)
        return args

    def test_never_contains_the_password(self):
        shown = lftp.script_for_log(**self.file_args())
        self.assertNotIn("s3cr", shown)
        self.assertIn('open -u "user,<password redacted>" -p 2222 sftp://h', shown)

    def test_shows_exactly_what_ran_apart_from_the_password(self):
        real = lftp.build_script(**self.file_args()).splitlines()
        shown = lftp.script_for_log(**self.file_args()).splitlines()
        self.assertEqual([ln for ln in shown if not ln.startswith("open ")],
                         [ln for ln in real if not ln.startswith("open ")])

    def test_key_auth_log_is_the_script_itself(self):
        args = self.file_args(password=None)
        self.assertEqual(lftp.script_for_log(**args), lftp.build_script(**args).rstrip("\n"))

    def test_refuses_the_same_unsafe_values(self):
        with self.assertRaises(lftp.ScriptError):
            lftp.script_for_log(**self.file_args(local_name=".."))


class LaunchTest(unittest.TestCase):
    """lftp reads its script from stdin; under setpriv it dies with the app."""

    def test_setpriv_gives_lftp_a_parent_death_signal(self):
        with mock.patch.object(lftp, "LFTP", "/usr/bin/lftp"), \
                mock.patch.object(lftp, "SETPRIV", "/usr/bin/setpriv"):
            self.assertEqual(lftp.launch_argv(),
                             ["/usr/bin/setpriv", "--pdeathsig", "TERM", "/usr/bin/lftp", "--norc"])

    def test_plain_lftp_without_setpriv(self):
        with mock.patch.object(lftp, "LFTP", "/usr/bin/lftp"), \
                mock.patch.object(lftp, "SETPRIV", None):
            self.assertEqual(lftp.launch_argv(), ["/usr/bin/lftp", "--norc"])

    def test_no_script_file_argument_so_nothing_is_read_from_disk(self):
        with mock.patch.object(lftp, "LFTP", "/usr/bin/lftp"):
            self.assertNotIn("-f", lftp.launch_argv())

    def test_norc_comes_straight_after_lftp(self):
        for setpriv in ("/usr/bin/setpriv", None):
            with self.subTest(setpriv=setpriv), \
                    mock.patch.object(lftp, "LFTP", "/usr/bin/lftp"), \
                    mock.patch.object(lftp, "SETPRIV", setpriv):
                argv = lftp.launch_argv()
                self.assertEqual(argv[argv.index("/usr/bin/lftp") + 1], "--norc")

    def test_missing_lftp_is_an_error(self):
        with mock.patch.object(lftp, "LFTP", None), self.assertRaises(FileNotFoundError):
            lftp.launch_argv()

    def test_there_is_no_way_to_write_a_script_file_any_more(self):
        self.assertFalse(hasattr(lftp, "write_script"))


class Utf8LocaleTest(unittest.TestCase):
    """lftp always gets a UTF-8 character set: in a locale that isn't UTF-8
    (LANG=C, LC_ALL=C, none at all on Linux) lftp rewrites FTP names such as
    "Café.txt" and asks for files that aren't there."""

    BASE = {"PATH": "/usr/bin", "HOME": "/home/user"}

    def test_a_utf8_locale_is_left_alone(self):
        for env in ({"LANG": "en_US.UTF-8"}, {"LANG": "C", "LC_CTYPE": "en_AU.utf8"},
                    {"LANG": "C", "LC_ALL": "C.UTF-8"}, {"LANG": "de_DE.UTF-8"}):
            with self.subTest(env=env):
                self.assertEqual(lftp.utf8_locale_fix({**self.BASE, **env}), {})
                self.assertIsNone(lftp.launch_env("ftp", environ={**self.BASE, **env}))

    def test_no_locale_gets_a_utf8_character_set(self):
        env = lftp.launch_env("ftp", environ=self.BASE)
        self.assertEqual(env, {**self.BASE, "LC_CTYPE": lftp.UTF8_LOCALE})

    def test_only_the_character_set_changes(self):
        env = lftp.launch_env("sftp", environ={**self.BASE, "LANG": "fr_FR.ISO8859-1",
                                               "LC_MESSAGES": "fr_FR"})
        self.assertEqual(env["LC_CTYPE"], lftp.UTF8_LOCALE)
        self.assertEqual((env["LANG"], env["LC_MESSAGES"]), ("fr_FR.ISO8859-1", "fr_FR"))
        self.assertNotIn("LC_ALL", env)

    def test_lc_all_wins_so_it_is_the_one_changed(self):
        env = lftp.launch_env("ftp", environ={**self.BASE, "LC_ALL": "C", "LANG": "en_US.UTF-8"})
        self.assertEqual(env["LC_ALL"], lftp.UTF8_LOCALE)

    def test_a_utf8_ctype_under_a_c_lc_all_still_counts_as_c(self):
        fix = lftp.utf8_locale_fix({"LC_ALL": "POSIX", "LC_CTYPE": "en_US.UTF-8"})
        self.assertEqual(fix, {"LC_ALL": lftp.UTF8_LOCALE})

    def test_the_apps_own_environment_is_not_changed(self):
        environ = dict(self.BASE)
        lftp.launch_env("ftp", environ=environ)
        self.assertEqual(environ, self.BASE)


# ---- uploads -------------------------------------------------------------------------
def upload_args(**overrides) -> dict:
    args = dict(host="sftp.example.com", user="user", port=22, password=None,
                local_path="/home/user/Videos/My Show [2024]", remote_path="/srv/up/My Show [2024]",
                is_dir=True, parallel=2, mode="new")
    args.update(overrides)
    return args


def upload(**overrides) -> str:
    return lftp.build_upload_script(**upload_args(**overrides))


def after_open(script: str) -> list[str]:
    """The lines after `open`, without the final quit."""
    lines = script.splitlines()
    assert lines[-1] == "quit"
    return lines[lines.index(open_line(script)) + 1:-1]


class UploadScriptTest(unittest.TestCase):
    MARK = 'echo "ftptus-upload:" "started" "ab12"'
    UNSETTLED = 'echo "ftptus-upload:" "started" "0"'
    LISTED = ["set cache:enable yes", "set cache:expire 1h",
              'cd "/srv/up" && cls -a > /dev/null || exit 1']

    def test_connects_exactly_as_a_download_does(self):
        segment_lines = ("set pget:default-n 16", "set mirror:use-pget-n 16")
        for password in (None, TRICKY_PASSWORD):
            down, up = folder_script(password=password), upload(password=password)
            down_lines = down.splitlines()[:down.splitlines().index(open_line(down)) + 1]
            up_lines = up.splitlines()[:up.splitlines().index(open_line(up)) + 1]
            self.assertEqual(up_lines, [ln for ln in down_lines if ln not in segment_lines])

    def test_a_new_file_checks_the_name_is_still_free_then_marks_and_sends(self):
        self.assertEqual(after_open(upload(is_dir=False, local_path="/home/user/a.mkv",
                                           remote_path="/srv/up/a (2).mkv",
                                           source_mark="ab12")), [
            *self.LISTED,
            f'find -d 0 "/srv/up/a (2).mkv" && exit {lftp.UPLOAD_TAKEN_EXIT}',
            f'glob -a --exist "a (2).mk[v]" && exit {lftp.UPLOAD_TAKEN_EXIT}',
            'glob -a --not-exist "a (2).mk[v]" || exit 1',
            self.MARK,
            'put "/home/user/a.mkv" -o "/srv/up/a (2).mkv" && echo \"ftptus-upload:\" \"sent\" && du -b "/srv/up/a (2).mkv"',
        ])

    def test_replacing_a_file_deletes_the_old_one_first(self):
        self.assertEqual(after_open(upload(is_dir=False, mode="replace", overwrite=True,
                                           local_path="/home/user/a.mkv",
                                           remote_path="/srv/up/a.mkv", source_mark="ab12")), [
            *self.LISTED,
            self.UNSETTLED,
            'rm -f "/srv/up/a.mkv"',
            'find -d 0 "/srv/up/a.mkv" || (recls -a > /dev/null && '
            f'glob -a --not-exist "a.mk[v]" && {self.MARK})',
            'put "/home/user/a.mkv" -o "/srv/up/a.mkv" && echo \"ftptus-upload:\" \"sent\" && du -b "/srv/up/a.mkv"',
        ])

    def test_continuing_a_file_carries_on_from_the_servers_size(self):
        lines = after_open(upload(is_dir=False, mode="continue", local_path="/home/user/a.mkv",
                                  remote_path="/srv/up/a.mkv"))
        self.assertEqual(lines, ['put -c "/home/user/a.mkv" -o "/srv/up/a.mkv" && echo \"ftptus-upload:\" \"sent\" && du -b "/srv/up/a.mkv"'])

    def test_restarting_a_file_deletes_it_first_like_replacing(self):
        args = dict(is_dir=False, local_path="/home/user/a.mkv", remote_path="/srv/up/a.mkv")
        self.assertEqual(upload(mode="restart", **args), upload(mode="replace", **args))

    def test_restarting_a_folder_never_continues_inside_a_file(self):
        lines = after_open(upload(mode="restart", source_mark="ab12"))
        self.assertEqual(lines[0], self.UNSETTLED)
        first, mark, second = lines[1].split(" && ")
        self.assertNotIn(" -c ", first)
        self.assertEqual(mark, self.MARK)                     # only once all of it is there
        self.assertIn(" -c ", second)

    def test_a_new_folder_is_created_with_mkdir_which_fails_if_it_exists(self):
        local, remote = '"/home/user/Videos/My Show [2024]"', '"/srv/up/My Show [2024]"'
        mirror = "mirror -R --parallel=2 --no-symlinks --no-perms"
        self.assertEqual(after_open(upload(source_mark="ab12")), [
            f"find -d 0 {remote} && exit {lftp.UPLOAD_TAKEN_EXIT}",
            f"mkdir {remote} && {self.MARK} && {mirror} -c {local} {remote}"
            f" && {mirror} -c {local} {remote}",
        ])

    def test_replacing_a_folder_sends_everything_even_older_and_same_looking_files(self):
        lines = after_open(upload(mode="replace", overwrite=True, source_mark="ab12"))
        self.assertEqual(lines[:2], ['cd "/srv/up" || exit 1', self.MARK])
        first, second = lines[2].split(" && ")
        self.assertIn(" --transfer-all --upload-older ", first)
        self.assertNotIn(" -c ", first)                       # never continues onto an old file
        self.assertIn(" -c ", second)
        for line in lines:
            self.assertNotIn("--delete", line)                # what's only on the server stays
            self.assertNotIn("rm ", line)

    def test_continuing_folders(self):
        mine = after_open(upload(mode="continue"))
        self.assertEqual(len(mine), 1)
        self.assertTrue(mine[0].startswith("mirror -R --parallel=2 --no-symlinks --no-perms -c "))
        replaced = after_open(upload(mode="continue", overwrite=True))
        self.assertIn(" --upload-older ", replaced[0].split(" && ")[0])
        self.assertNotIn(" -c ", replaced[0].split(" && ")[0])
        for line in mine + replaced:
            self.assertNotIn("find -d 0", line)
            self.assertNotIn("mkdir", line)

    def test_links_are_never_followed_and_permissions_stay_the_servers(self):
        for mode, overwrite in (("new", False), ("replace", True), ("continue", False)):
            for line in after_open(upload(mode=mode, overwrite=overwrite)):
                if "mirror " in line:
                    self.assertIn(" --no-symlinks ", line)
                    self.assertIn(" --no-perms ", line)
                    self.assertNotIn(" -L", line)
                    self.assertNotIn("--dereference", line)

    def test_parallel_files_come_from_the_job(self):
        self.assertIn(" --parallel=5 ", upload(parallel=5))
        with self.assertRaises(lftp.ScriptError):
            upload(parallel=0)

    def test_awkward_names_are_quoted(self):
        name = "it's \"q\" $HOME `id` \\ -rf ünï [x]*?"
        script = upload(is_dir=False, local_path=f"/home/user/{name}", remote_path=f"/up/-{name}")
        quoted = name.replace("\\", "\\\\").replace('"', '\\"')
        self.assertIn(f'put "/home/user/{quoted}" -o "/up/-{quoted}"', script)
        self.assertEqual(len(script.splitlines()), script.count("\n"))
        self.assertFalse(any(ln.startswith("!") for ln in script.splitlines()))

    def test_unsafe_names_never_reach_the_script(self):
        for label, bad in INJECTIONS.items():
            for where in ("local", "remote", "remote folder"):
                args = dict(local_path="/home/user/x", remote_path="/up/x")
                if where == "local":
                    args["local_path"] = f"/home/user/{bad}"
                elif where == "remote":
                    args["remote_path"] = f"/up/{bad}"
                else:
                    args["remote_path"] = f"/up/{bad}/x"
                with self.subTest(label=label, where=where), self.assertRaises(lftp.ScriptError) as caught:
                    upload(**args)
                self.assertEqual(str(caught.exception), lftp.UNSAFE_UPLOAD_NAME)
        for args in (dict(local_path="relative/x"), dict(local_path="/home/user/../x"),
                     dict(local_path="/"), dict(local_path="/home/user/x‮gpj.exe"),
                     dict(local_path="/home/te‮st/x"), dict(local_path="/home/user/\udcff"),
                     dict(remote_path="up/x"), dict(remote_path="/"), dict(remote_path="/up/.."),
                     dict(remote_path="/up/x‮"), dict(remote_path="/up/./x")):
            with self.subTest(**{k: repr(v) for k, v in args.items()}), \
                    self.assertRaises(lftp.ScriptError):
                upload(**args)

    def test_a_trailing_slash_on_the_server_path_is_dropped(self):
        self.assertIn('"/srv/up/My Show [2024]" && mirror', upload(remote_path="/srv/up/My Show [2024]/"))
        self.assertNotIn("[2024]/", upload(remote_path="/srv/up/My Show [2024]/"))

    def test_folders_parents_on_this_computer_may_be_named_anything_printable(self):
        script = upload(local_path="/home/user/Ünï \"x\" $y/Show")
        self.assertIn('"/home/user/Ünï \\"x\\" $y/Show"', script)

    def test_unknown_modes_are_refused(self):
        for mode in ("", "append"):
            with self.subTest(mode=mode), self.assertRaises(lftp.ScriptError):
                upload(mode=mode)
        for mark in ('0"; !x', "AB", "a\n", "a" * 65):
            with self.subTest(mark=mark), self.assertRaises(lftp.ScriptError):
                upload(source_mark=mark)

    def test_invalid_connection_settings_are_refused_as_for_downloads(self):
        for overrides in (dict(host="h;x"), dict(user="-l"), dict(password="pw\n!touch PWNED"),
                          dict(port=0), dict(protocol="smb")):
            with self.subTest(**{k: repr(v) for k, v in overrides.items()}), \
                    self.assertRaises(lftp.ScriptError):
                upload(**overrides)

    def test_the_log_copy_never_has_the_password_and_never_has_the_mark(self):
        args = upload_args(password=TRICKY_PASSWORD, is_dir=False, local_path="/home/user/a",
                           remote_path="/up/a")
        shown = lftp.upload_script_for_log(**args)
        self.assertNotIn("s3cr", shown)
        self.assertIn('open -u "user,<password redacted>"', shown)
        self.assertEqual([ln for ln in shown.splitlines() if not ln.startswith("open ")],
                         [ln for ln in lftp.build_upload_script(**args).splitlines()
                          if not ln.startswith("open ")])
        # The mark is only ever printed by lftp, never part of the script text.
        self.assertNotIn(lftp.UPLOAD_STARTED_MARK, lftp.build_upload_script(**args))

    def test_verbose_adds_debug_3(self):
        self.assertIn(f"debug {lftp.DEBUG_LEVEL}", upload(verbose=True).splitlines())


class UploadedSizeTest(unittest.TestCase):
    def test_reads_du_for_exactly_that_path(self):
        out = ("find: Access failed: 550 No such file or directory. (/up/a b.mkv)\n"
               "ftptus-upload: sending\n"
               "150000\t/up/a b.mkv\n")
        self.assertEqual(lftp.uploaded_size(out, "/up/a b.mkv"), 150000)
        self.assertEqual(lftp.uploaded_size(out, "/up/a b.mkv/"), 150000)

    def test_other_paths_and_other_lines_dont_count(self):
        out = "12\t/up/other.mkv\n13\t/up/a.mkv.part\nput: 99\t/up/a.mkv\n"
        self.assertIsNone(lftp.uploaded_size(out, "/up/a.mkv"))
        self.assertIsNone(lftp.uploaded_size("", "/up/a.mkv"))

    def test_the_last_report_wins(self):
        self.assertEqual(lftp.uploaded_size("1\t/up/a\n2\t/up/a\n", "/up/a"), 2)


if __name__ == "__main__":
    unittest.main()
