"""Settings.load against hand-edited, damaged and foreign settings files.

Each test writes its own settings.json in a temporary folder; nothing
outside it is read or written.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ftptus import config
from ftptus.config import Settings


class LoadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "settings.json"
        patcher = mock.patch.object(config, "SETTINGS_FILE", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def load(self, data) -> Settings:
        self.file.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return Settings.load()

    def test_no_file_gives_the_defaults(self):
        self.assertEqual(Settings.load(), Settings())

    def test_good_values_are_kept_and_unknown_keys_ignored(self):
        s = self.load({"host": "sftp.example.com", "user": "user", "port": 2222,
                       "segments": 8, "recent_destinations": ["/a", "/b"],
                       "notifications": False, "from_the_future": 1})
        self.assertEqual((s.host, s.user, s.port, s.segments), ("sftp.example.com", "user", 2222, 8))
        self.assertEqual(s.recent_destinations, ["/a", "/b"])
        self.assertFalse(s.notifications)

    def test_wrong_types_fall_back_to_the_defaults(self):
        defaults = Settings()
        cases = {
            "recent_destinations": [None, 5, "/x", {"a": 1}],
            "last_destination": [None, 5, ["/x"]],
            "host": [None, 1, ["h"]],
            "port": [None, "abc", True, [22], 22.5, "²"],
            "scheduled_start": [10**400],
            "segments": [None, "many", False],
            "notifications": [None, 1, "yes"],
            "verbose_logging": [0, "true"],
            "window_geometry": [123, None],
        }
        for name, values in cases.items():
            for value in values:
                with self.subTest(name=name, value=value), self.assertLogs(config.log, "WARNING"):
                    s = self.load({name: value})
                    self.assertEqual(getattr(s, name), getattr(defaults, name))

    def test_whole_numbers_written_differently_are_accepted(self):
        s = self.load({"port": "2222", "segments": 8.0})
        self.assertEqual((s.port, s.segments), (2222, 8))

    def test_lists_keep_only_their_strings(self):
        with self.assertLogs(config.log, "WARNING"):
            s = self.load({"recent_destinations": ["/a", 3, None, "", "/b"]})
        self.assertEqual(s.recent_destinations, ["/a", "/b"])
        s = self.load({"recent_destinations": [f"/d{i}" for i in range(40)]})
        self.assertEqual(len(s.recent_destinations), config.MAX_RECENT)

    def test_numbers_are_kept_in_sane_ranges(self):
        with self.assertLogs(config.log, "WARNING"):
            s = self.load({"concurrent_jobs": 0, "parallel_files": 1000, "segments": -4})
        self.assertEqual((s.concurrent_jobs, s.parallel_files, s.segments), (1, 16, 1))
        for port in (0, 70000, -1):
            with self.subTest(port=port), self.assertLogs(config.log, "WARNING"):
                self.assertEqual(self.load({"protocol": "ftps-implicit", "port": port}).port, 990)

    def test_choices(self):
        with self.assertLogs(config.log, "WARNING"):
            s = self.load({"protocol": "gopher", "theme": "neon", "auth_mode": "magic"})
        self.assertEqual((s.protocol, s.theme, s.auth_mode), ("sftp", "system", "key"))

    def test_an_unreadable_file_is_kept_as_bad_and_not_overwritten(self):
        for text in ("{not json", "[1, 2, 3]", "\x00garbage", "[" * 2000 + "]" * 2000):
            with self.subTest(text=text):
                with self.assertLogs(config.log, "WARNING"):
                    s = self.load(text)
                self.assertEqual(s, Settings())
                bad = self.file.with_name("settings.json.bad")
                self.assertEqual(bad.read_text(encoding="utf-8"), text)
                self.assertFalse(self.file.exists())
                s.host = "sftp.example.com"
                s.save()                                  # the next save starts afresh...
                self.assertEqual(bad.read_text(encoding="utf-8"), text)   # ...and keeps it
                self.file.unlink()
                bad.unlink()          # a later bad file never takes its place (test_review_local)

    def test_window_still_gets_usable_types_from_a_hostile_file(self):
        hostile = {f.name: None for f in config.fields(Settings)}
        with self.assertLogs(config.log, "WARNING"):
            s = self.load(hostile)
        self.assertEqual(s, Settings())
        s.remember_destination("/new")                    # used to crash on None
        self.assertEqual(s.recent_destinations[0], "/new")


if __name__ == "__main__":
    unittest.main()


def _fields(host="sftp.example.com", user="user", port=22, protocol="sftp", root=""):
    return {"protocol": protocol, "host": host, "port": port, "user": user,
            "auth_mode": "key", "remote_root": root}


class SavedServersTest(LoadTest):
    def test_the_connection_from_an_older_version_becomes_a_saved_server(self):
        s = self.load({"host": "sftp.example.com", "user": "user", "port": 2222,
                       "remote_root": "/srv"})
        self.assertEqual(len(s.servers), 1)
        entry = s.servers[0]
        self.assertEqual(s.current_server, entry["id"])
        self.assertEqual((entry["host"], entry["port"], entry["remote_root"], entry["name"]),
                         ("sftp.example.com", 2222, "/srv", ""))
        self.assertEqual(config.server_label(entry), "user on sftp.example.com")

    def test_nothing_set_up_means_no_saved_server(self):
        self.assertEqual(self.load({"theme": "dark"}).servers, [])

    def test_saved_servers_round_trip_and_switching_copies_the_fields(self):
        s = Settings()
        a = s.add_server(_fields(), name="Media box")
        b = s.add_server(_fields("ftp.example.com", "anna", 21, "ftps", "/pub"))
        self.assertTrue(s.use_server(b))
        s.save()
        loaded = Settings.load()
        self.assertEqual([e["id"] for e in loaded.servers], [a, b])
        self.assertEqual((loaded.current_server, loaded.protocol, loaded.host, loaded.user,
                          loaded.port, loaded.remote_root),
                         (b, "ftps", "ftp.example.com", "anna", 21, "/pub"))
        self.assertTrue(loaded.use_server(a))
        self.assertEqual((loaded.host, loaded.protocol, loaded.port), ("sftp.example.com", "sftp", 22))
        self.assertEqual(config.server_label(loaded.server(a)), "Media box")

    def test_the_same_server_is_not_saved_twice(self):
        s = Settings()
        a = s.add_server(_fields())
        self.assertEqual(s.add_server(_fields()), a)
        self.assertNotEqual(s.add_server(_fields(root="/other")), a)   # another start folder
        self.assertEqual(len(s.servers), 2)

    def test_changing_the_connection_updates_its_entry(self):
        s = Settings()
        a = s.add_server(_fields())
        s.use_server(a)
        s.remote_root = "/srv/files"
        s.sync_current_server()
        self.assertEqual((len(s.servers), s.server(a)["remote_root"]), (1, "/srv/files"))

    def test_changing_into_an_already_saved_server_merges_them(self):
        s = Settings()
        a = s.add_server(_fields())
        b = s.add_server(_fields("ftp.example.com"))
        s.use_server(a)
        s.host = "ftp.example.com"
        s.sync_current_server()
        self.assertEqual(([e["id"] for e in s.servers], s.current_server), ([b], b))

    def test_removing_the_server_in_use_leaves_none_in_use(self):
        s = Settings()
        a = s.add_server(_fields())
        b = s.add_server(_fields("ftp.example.com"))
        s.use_server(a)
        removed = s.remove_server(a)
        self.assertEqual(removed["id"], a)
        self.assertEqual((s.current_server, s.host, s.is_configured), ("", "", False))
        self.assertEqual([e["id"] for e in s.servers], [b])
        self.assertIsNone(s.remove_server("ffffffffffff"))

    def test_a_password_stays_while_another_saved_server_signs_in_as_that_account(self):
        s = Settings()
        a = s.add_server(_fields())
        s.add_server(_fields(root="/elsewhere"))
        s.remove_server(a)
        self.assertTrue(s.account_in_use("sftp.example.com", "user", 22))
        self.assertFalse(s.account_in_use("sftp.example.com", "someone", 22))

    def test_a_guest_sign_in_is_ftp_only(self):
        for protocol, user, guest in (("ftp", "anonymous", True), ("ftps", "FTP", True),
                                      ("ftps-implicit", "anonymous", True),
                                      ("sftp", "anonymous", False), ("ftp", "alice", False)):
            with self.subTest(protocol=protocol, user=user):
                s = Settings(protocol=protocol, host="ftp.example.com", user=user)
                self.assertIs(s.signs_in_anonymously, guest)
                self.assertTrue(s.is_configured)

    def test_names_are_cleaned(self):
        s = Settings()
        a = s.add_server(_fields(), name="  My\tbox‮  " + "x" * 100)
        self.assertEqual(s.server(a)["name"], ("My box " + "x" * 100)[:config.MAX_SERVER_NAME])
        s.rename_server(a, "")
        self.assertEqual(config.server_label(s.server(a)), "user on sftp.example.com")

    def test_unusable_saved_servers_are_left_out(self):
        good = dict(_fields(), id="0123456789ab", name="Good")
        bad = [dict(good, id="nope"), dict(good, id="0123456789ac", host="a;b"),
               dict(good, id="0123456789ad", port=0), dict(good, id="0123456789ae", protocol="gopher"),
               dict(good, id="0123456789af", remote_root="/a\nb"), "not a dict",
               dict(good)]                                  # duplicate id
        with self.assertLogs(config.log, "WARNING"):
            s = self.load({"servers": [good, *bad], "current_server": "0123456789ab",
                           "host": "sftp.example.com", "user": "user"})
        self.assertEqual([e["id"] for e in s.servers], ["0123456789ab"])
        self.assertEqual(s.current_server, "0123456789ab")
