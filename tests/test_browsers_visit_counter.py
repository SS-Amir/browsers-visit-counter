"""Tests for browsers_visit_counter.py.

Run from the repository root:
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import os
import contextlib
import csv
import io
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

import browsers_visit_counter as mod


# Chrome and Firefox epochs for 2024-01-01 00:00:00 UTC, used by several tests.
CHROME_2024_01_01 = 13_348_540_800_000_000
FIREFOX_2024_01_01 = 1_704_067_200_000_000


class TestUrlParsing(unittest.TestCase):
    def test_http_and_https_pass(self):
        self.assertTrue(mod.is_http_url("http://example.com"))
        self.assertTrue(mod.is_http_url("https://example.com/path?q=1#frag"))
        self.assertTrue(mod.is_http_url("HTTPS://EXAMPLE.COM"))

    def test_non_http_schemes_blocked(self):
        for url in (
            "chrome://settings",
            "edge://flags",
            "about:blank",
            "file:///C:/tmp/x.html",
            "javascript:alert(1)",
            "data:text/plain,hi",
            "ftp://example.com",
        ):
            with self.subTest(url=url):
                self.assertFalse(mod.is_http_url(url))

    def test_hostname_lowercases_and_strips_dot(self):
        self.assertEqual(mod.hostname_from_url("https://WWW.Example.COM./x"), "www.example.com")

    def test_hostname_empty_for_unparseable(self):
        self.assertEqual(mod.hostname_from_url("not a url"), "")

    def test_base_domain_simple(self):
        self.assertEqual(mod.base_domain("example.com"), "example.com")
        self.assertEqual(mod.base_domain("www.example.com"), "example.com")
        self.assertEqual(mod.base_domain("api.github.com"), "github.com")

    def test_base_domain_multi_label_suffix(self):
        self.assertEqual(mod.base_domain("example.co.uk"), "example.co.uk")
        self.assertEqual(mod.base_domain("shop.example.co.uk"), "example.co.uk")

    def test_base_domain_specials(self):
        self.assertEqual(mod.base_domain("localhost"), "localhost")
        self.assertEqual(mod.base_domain("192.168.1.1"), "192.168.1.1")
        self.assertEqual(mod.base_domain("::1"), "::1")
        self.assertEqual(mod.base_domain(""), "(no domain)")


class TestTimestamps(unittest.TestCase):
    def test_chrome_time_none_and_zero(self):
        self.assertIsNone(mod.chrome_time(None))
        self.assertIsNone(mod.chrome_time(0))
        self.assertIsNone(mod.chrome_time(-1))

    def test_chrome_time_known_value(self):
        self.assertEqual(
            mod.chrome_time(CHROME_2024_01_01),
            datetime(2024, 1, 1, tzinfo=timezone.utc),
        )

    def test_firefox_time_none_and_zero(self):
        self.assertIsNone(mod.firefox_time(None))
        self.assertIsNone(mod.firefox_time(0))
        self.assertIsNone(mod.firefox_time(-1))

    def test_firefox_time_known_value(self):
        self.assertEqual(
            mod.firefox_time(FIREFOX_2024_01_01),
            datetime(2024, 1, 1, tzinfo=timezone.utc),
        )


class TestDateHelpers(unittest.TestCase):
    def test_parse_date_valid(self):
        self.assertEqual(mod.parse_date("2026-01-15"), date(2026, 1, 15))

    def test_parse_date_invalid_raises(self):
        import argparse
        with self.assertRaises(argparse.ArgumentTypeError):
            mod.parse_date("15/01/2026")

    def test_format_date_none_is_empty(self):
        self.assertEqual(mod.format_date(None), "")

    def test_format_date_matches_expected_shape(self):
        formatted = mod.format_date(datetime.now(timezone.utc))
        self.assertRegex(formatted, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")


class TestDatabaseCopy(unittest.TestCase):
    def test_missing_file_returns_none(self):
        self.assertIsNone(mod.copy_sqlite_database(Path("/does/not/exist")))

    def test_copy_preserves_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "History"
            conn = sqlite3.connect(src)
            conn.execute("CREATE TABLE t (x INTEGER)")
            conn.execute("INSERT INTO t VALUES (42)")
            conn.commit()
            conn.close()

            copied = mod.copy_sqlite_database(src)
            self.assertIsNotNone(copied)
            try:
                result = sqlite3.connect(copied).execute("SELECT x FROM t").fetchone()
                self.assertEqual(result, (42,))
            finally:
                import shutil
                shutil.rmtree(copied.parent, ignore_errors=True)


class TestProfileDiscovery(unittest.TestCase):
    def test_chromium_roots_prefers_existing_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            # Simulate: Snap Chromium exists, native doesn't.
            (home / "snap/chromium/common/chromium").mkdir(parents=True)
            # Simulate: neither Brave candidate exists.
            with patch.object(sys, "platform", "linux"), \
                 patch("pathlib.Path.home", return_value=home), \
                 patch.dict(os.environ, {}, clear=True):
                roots = mod._chromium_roots()
            self.assertEqual(
                roots["Chromium"],
                home / "snap/chromium/common/chromium",
            )
            # Nonexistent browser falls back to first candidate.
            self.assertEqual(roots["Brave"], home / ".config/BraveSoftware/Brave-Browser")
    def test_chromium_profiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Chrome"
            (root / "Default").mkdir(parents=True)
            (root / "Default" / "History").write_bytes(b"fake")
            (root / "Profile 1").mkdir()
            (root / "Profile 1" / "History").write_bytes(b"fake")
            (root / "no-history-here").mkdir()

            profiles = mod.chromium_profiles(root, "Chrome")
            self.assertEqual(len(profiles), 2)
            names = {p[1] for p in profiles}
            self.assertEqual(names, {"Default", "Profile 1"})
            self.assertTrue(all(p[0] == "Chrome" for p in profiles))

    def test_chromium_profiles_missing_root(self):
        self.assertEqual(mod.chromium_profiles(Path("/nonexistent"), "Chrome"), [])

    def test_firefox_profiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Firefox"
            profile_dir = root / "Profiles" / "abc.default"
            profile_dir.mkdir(parents=True)
            (profile_dir / "places.sqlite").write_bytes(b"fake")
            (root / "profiles.ini").write_text(
                "[Profile0]\n"
                "Name=default\n"
                "IsRelative=1\n"
                "Path=Profiles/abc.default\n",
                encoding="utf-8",
            )

            profiles = mod.firefox_profiles(root)
            self.assertEqual(len(profiles), 1)
            browser, name, path = profiles[0]
            self.assertEqual(browser, "Firefox")
            self.assertEqual(name, "default")
            self.assertEqual(path, profile_dir / "places.sqlite")

    def test_firefox_profiles_missing_ini(self):
        self.assertEqual(mod.firefox_profiles(Path("/nonexistent")), [])


class TestDatabaseReaders(unittest.TestCase):
    def _make_chromium_db(self, path: Path, rows: list[tuple[str, int]]) -> None:
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT)")
        conn.execute("CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER)")
        for i, (url, t) in enumerate(rows, 1):
            conn.execute("INSERT INTO urls VALUES (?, ?)", (i, url))
            conn.execute("INSERT INTO visits VALUES (?, ?, ?)", (i, i, t))
        conn.commit()
        conn.close()

    def _make_firefox_db(self, path: Path, rows: list[tuple[str, int]]) -> None:
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE moz_places (id INTEGER PRIMARY KEY, url TEXT)")
        conn.execute(
            "CREATE TABLE moz_historyvisits "
            "(id INTEGER PRIMARY KEY, place_id INTEGER, visit_date INTEGER)"
        )
        for i, (url, t) in enumerate(rows, 1):
            conn.execute("INSERT INTO moz_places VALUES (?, ?)", (i, url))
            conn.execute("INSERT INTO moz_historyvisits VALUES (?, ?, ?)", (i, i, t))
        conn.commit()
        conn.close()

    def test_read_chromium(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "History"
            self._make_chromium_db(db, [
                ("https://example.com/a", CHROME_2024_01_01),
                ("https://example.com/b", CHROME_2024_01_01),
            ])
            rows = mod.read_chromium(db, "Default", "Chrome")
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(r["browser"] == "Chrome" for r in rows))
            self.assertTrue(all(r["profile"] == "Default" for r in rows))
            self.assertEqual(
                {r["url"] for r in rows},
                {"https://example.com/a", "https://example.com/b"},
            )

    def test_read_firefox(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "places.sqlite"
            self._make_firefox_db(db, [("https://example.org/x", FIREFOX_2024_01_01)])
            rows = mod.read_firefox(db, "default-release")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["browser"], "Firefox")
            self.assertEqual(rows[0]["profile"], "default-release")
            self.assertEqual(rows[0]["url"], "https://example.org/x")


class TestEndToEnd(unittest.TestCase):
    """Exercise main() against a fully synthetic history across 3 browsers."""

    def _make_chromium_db(self, path: Path, rows: list[tuple[str, int]]) -> None:
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT)")
        conn.execute("CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER)")
        for i, (url, t) in enumerate(rows, 1):
            conn.execute("INSERT INTO urls VALUES (?, ?)", (i, url))
            conn.execute("INSERT INTO visits VALUES (?, ?, ?)", (i, i, t))
        conn.commit()
        conn.close()

    def _make_firefox_db(self, path: Path, rows: list[tuple[str, int]]) -> None:
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE moz_places (id INTEGER PRIMARY KEY, url TEXT)")
        conn.execute(
            "CREATE TABLE moz_historyvisits "
            "(id INTEGER PRIMARY KEY, place_id INTEGER, visit_date INTEGER)"
        )
        for i, (url, t) in enumerate(rows, 1):
            conn.execute("INSERT INTO moz_places VALUES (?, ?)", (i, url))
            conn.execute("INSERT INTO moz_historyvisits VALUES (?, ?, ?)", (i, i, t))
        conn.commit()
        conn.close()

    def _run_main(self, argv: list[str]) -> tuple[int, str]:
        with patch.object(sys, "argv", argv):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = mod.main()
            return rc, buf.getvalue()

    def test_full_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)

            chrome_root = tmp / "chrome"
            (chrome_root / "Default").mkdir(parents=True)
            self._make_chromium_db(chrome_root / "Default" / "History", [
                ("https://example.com/a", CHROME_2024_01_01),
                ("https://www.example.com/b", CHROME_2024_01_01),
                ("chrome://settings", CHROME_2024_01_01),
            ])

            opera_db = tmp / "opera" / "History"
            opera_db.parent.mkdir(parents=True)
            self._make_chromium_db(opera_db, [
                ("https://example.com/c", CHROME_2024_01_01),
            ])

            ff_root = tmp / "firefox"
            ff_profile = ff_root / "Profiles" / "abc.default"
            ff_profile.mkdir(parents=True)
            self._make_firefox_db(ff_profile / "places.sqlite", [
                ("https://example.org/x", FIREFOX_2024_01_01),
            ])
            (ff_root / "profiles.ini").write_text(
                "[Profile0]\nName=default\nIsRelative=1\nPath=Profiles/abc.default\n",
                encoding="utf-8",
            )

            output = tmp / "out"

            with patch.object(mod, "_chromium_roots", return_value={"Chrome": chrome_root}), \
                 patch.object(mod, "_opera_profiles",
                              return_value=[("Opera", "Stable", opera_db)]), \
                 patch.object(mod, "_firefox_root", return_value=ff_root):
                rc, stdout = self._run_main(["prog", "--output", str(output)])

            self.assertEqual(rc, 0)
            self.assertIn("Reports saved to:", stdout)

            with (output / "domain_summary.csv").open(encoding="utf-8-sig") as f:
                rows = {r["domain"]: r for r in csv.DictReader(f)}

            self.assertIn("example.com", rows)
            self.assertEqual(int(rows["example.com"]["Chrome visits"]), 2)
            self.assertEqual(int(rows["example.com"]["Opera visits"]), 1)
            self.assertEqual(int(rows["example.com"]["Total visits"]), 3)

            self.assertIn("example.org", rows)
            self.assertEqual(int(rows["example.org"]["Firefox visits"]), 1)
            self.assertEqual(int(rows["example.org"]["Total visits"]), 1)

            # Non-http URL must be filtered out before reaching the summary.
            self.assertNotIn("settings", rows)

            # All three CSVs were written.
            self.assertTrue((output / "url_details.csv").is_file())
            self.assertTrue((output / "monthly_breakdown.csv").is_file())

    def test_date_range_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)

            chrome_root = tmp / "chrome"
            (chrome_root / "Default").mkdir(parents=True)
            self._make_chromium_db(chrome_root / "Default" / "History", [
                ("https://before-1.com/x", 13_348_540_800_000_000),   # 2024-01-01
                ("https://before-2.com/x", 13_348_540_800_000_000),   # 2024-01-01
                ("https://after.com/x",   13_348_627_200_000_000),    # 2024-01-02
            ])

            output = tmp / "out"
            with patch.object(mod, "_chromium_roots", return_value={"Chrome": chrome_root}), \
                 patch.object(mod, "_opera_profiles", return_value=[]), \
                 patch.object(mod, "_firefox_root", return_value=Path("/nonexistent")):
                rc, _ = self._run_main([
                    "prog", "--output", str(output),
                    "--from-date", "2024-01-02",
                ])

            self.assertEqual(rc, 0)

            with (output / "domain_summary.csv").open(encoding="utf-8-sig") as f:
                rows = {r["domain"]: r for r in csv.DictReader(f)}

            # Visits on 2024-01-01 must be dropped by the --from-date filter.
            self.assertNotIn("before-1.com", rows)
            self.assertNotIn("before-2.com", rows)

            # The visit on 2024-01-02 is on the cutoff date and must be kept
            # (the filter is inclusive).
            self.assertIn("after.com", rows)
            self.assertEqual(int(rows["after.com"]["Chrome visits"]), 1)

    def test_no_sources_returns_1(self):
        with patch.object(mod, "_chromium_roots", return_value={}), \
             patch.object(mod, "_opera_profiles", return_value=[]), \
             patch.object(mod, "_firefox_root", return_value=Path("/nonexistent")):
            rc, stdout = self._run_main(["prog", "--output", "/tmp/never-used"])

        self.assertEqual(rc, 1)
        self.assertIn("No Chrome", stdout)

    def test_no_matching_visits_returns_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            chrome_root = tmp / "chrome"
            (chrome_root / "Default").mkdir(parents=True)
            self._make_chromium_db(chrome_root / "Default" / "History", [
                ("https://example.com/x", CHROME_2024_01_01),
            ])

            with patch.object(mod, "_chromium_roots", return_value={"Chrome": chrome_root}), \
                 patch.object(mod, "_opera_profiles", return_value=[]), \
                 patch.object(mod, "_firefox_root", return_value=Path("/nonexistent")):
                rc, stdout = self._run_main([
                    "prog", "--output", str(tmp / "out"),
                    "--domain", "does-not-exist.com",
                ])

            self.assertEqual(rc, 0)
            self.assertIn("No matching recorded visits were found", stdout)


if __name__ == "__main__":
    unittest.main()
