"""Tests for browsers_visit_counter.py.

Run from the repository root:
    python -m unittest discover -s tests -t . -v

The tests use synthetic SQLite databases in tempfile.TemporaryDirectory();
they never read the real browsing history of the machine running them.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import contextlib
import csv
import io
import os
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

import browsers_visit_counter as mod


# Chrome timestamps (microseconds since 1601-01-01 UTC) for mid-January and
# mid-February 2024, chosen so local-timezone conversion stays in the same
# month for every timezone (UTC-12 through UTC+14). This is what makes the
# monthly_breakdown.csv tests deterministic across machines.
CHROME_2024_01_01 = 13_348_540_800_000_000
CHROME_2024_01_02 = 13_348_627_200_000_000
CHROME_2024_01_15 = 13_349_750_400_000_000
CHROME_2024_01_16 = 13_349_836_800_000_000
CHROME_2024_02_15 = 13_352_428_800_000_000

# Firefox timestamps (microseconds since Unix epoch) for the same dates.
FIREFOX_2024_01_01 = 1_704_067_200_000_000


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------

def make_chromium_db(path: Path, rows: list[tuple[str, int]]) -> None:
    """Create a Chrome-schema History database. Duplicate URLs get one urls
    row and multiple visits rows, matching the real browser schema."""
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT)")
    conn.execute(
        "CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER)"
    )
    url_to_id: dict[str, int] = {}
    for url, t in rows:
        if url not in url_to_id:
            cursor = conn.execute("INSERT INTO urls (url) VALUES (?)", (url,))
            url_to_id[url] = cursor.lastrowid
        conn.execute(
            "INSERT INTO visits (url, visit_time) VALUES (?, ?)",
            (url_to_id[url], t),
        )
    conn.commit()
    conn.close()


def make_firefox_db(path: Path, rows: list[tuple[str, int]]) -> None:
    """Create a Firefox places.sqlite. Duplicate URLs share one moz_places row."""
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE moz_places (id INTEGER PRIMARY KEY, url TEXT)")
    conn.execute(
        "CREATE TABLE moz_historyvisits "
        "(id INTEGER PRIMARY KEY, place_id INTEGER, visit_date INTEGER)"
    )
    url_to_id: dict[str, int] = {}
    for url, t in rows:
        if url not in url_to_id:
            cursor = conn.execute("INSERT INTO moz_places (url) VALUES (?)", (url,))
            url_to_id[url] = cursor.lastrowid
        conn.execute(
            "INSERT INTO moz_historyvisits (place_id, visit_date) VALUES (?, ?)",
            (url_to_id[url], t),
        )
    conn.commit()
    conn.close()


def make_firefox_profile(root: Path, profile_subpath: str, name: str,
                        rows: list[tuple[str, int]]) -> Path:
    """Create a full Firefox layout with profiles.ini and places.sqlite.
    Overwrites profiles.ini — use only when setting up a single profile."""
    profile_dir = root / profile_subpath
    profile_dir.mkdir(parents=True, exist_ok=True)
    make_firefox_db(profile_dir / "places.sqlite", rows)
    (root / "profiles.ini").write_text(
        f"[Profile0]\nName={name}\nIsRelative=1\nPath={profile_subpath}\n",
        encoding="utf-8",
    )
    return profile_dir / "places.sqlite"


# ---------------------------------------------------------------------------
# URL parsing
# ---------------------------------------------------------------------------

class TestUrlParsing(unittest.TestCase):
    def test_http_and_https_pass(self):
        self.assertTrue(mod.is_http_url("http://example.com"))
        self.assertTrue(mod.is_http_url("https://example.com/path?q=1#frag"))
        self.assertTrue(mod.is_http_url("HTTPS://EXAMPLE.COM"))

    def test_non_http_schemes_blocked(self):
        for url in (
            "chrome://settings",
            "edge://flags",
            "opera://startpage",
            "about:blank",
            "file:///C:/tmp/x.html",
            "javascript:alert(1)",
            "data:text/plain,hi",
            "ftp://example.com",
        ):
            with self.subTest(url=url):
                self.assertFalse(mod.is_http_url(url))

    def test_hostname_lowercases_and_strips_dot(self):
        self.assertEqual(
            mod.hostname_from_url("https://WWW.Example.COM./x"),
            "www.example.com",
        )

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


# ---------------------------------------------------------------------------
# Timestamp conversion
# ---------------------------------------------------------------------------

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

    def test_chrome_time_overflow_returns_none(self):
        # 10^20 microseconds is roughly 3 million years — must not raise.
        self.assertIsNone(mod.chrome_time(10**20))

    def test_firefox_time_none_and_zero(self):
        self.assertIsNone(mod.firefox_time(None))
        self.assertIsNone(mod.firefox_time(0))
        self.assertIsNone(mod.firefox_time(-1))

    def test_firefox_time_known_value(self):
        self.assertEqual(
            mod.firefox_time(FIREFOX_2024_01_01),
            datetime(2024, 1, 1, tzinfo=timezone.utc),
        )


# ---------------------------------------------------------------------------
# Date helpers
# ---------------------------------------------------------------------------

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

    def test_format_date_converts_utc_to_local(self):
        utc_dt = datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc)
        # The function's contract is that it calls .astimezone() before formatting.
        expected = utc_dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        self.assertEqual(mod.format_date(utc_dt), expected)


# ---------------------------------------------------------------------------
# Database copy (including WAL/SHM sidecars — the whole reason this function exists)
# ---------------------------------------------------------------------------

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

    def test_copies_wal_and_shm_sidecars(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "History"
            src.write_bytes(b"main")
            Path(str(src) + "-wal").write_bytes(b"wal data")
            Path(str(src) + "-shm").write_bytes(b"shm data")

            copied = mod.copy_sqlite_database(src)
            try:
                self.assertIsNotNone(copied)
                wal = Path(str(copied) + "-wal")
                shm = Path(str(copied) + "-shm")
                self.assertTrue(wal.is_file())
                self.assertTrue(shm.is_file())
                self.assertEqual(wal.read_bytes(), b"wal data")
                self.assertEqual(shm.read_bytes(), b"shm data")
            finally:
                import shutil
                shutil.rmtree(copied.parent, ignore_errors=True)


# ---------------------------------------------------------------------------
# Profile discovery
# ---------------------------------------------------------------------------

class TestProfileDiscovery(unittest.TestCase):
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

    def test_firefox_profiles_single(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Firefox"
            db = make_firefox_profile(
                root, "Profiles/abc.default", "default",
                [("https://example.com/x", FIREFOX_2024_01_01)],
            )
            profiles = mod.firefox_profiles(root)
            self.assertEqual(len(profiles), 1)
            browser, name, path = profiles[0]
            self.assertEqual(browser, "Firefox")
            self.assertEqual(name, "default")
            self.assertEqual(path, db)

    def test_firefox_profiles_multiple(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Firefox"
            p1 = root / "Profiles/one"
            p2 = root / "Profiles/two"
            p1.mkdir(parents=True)
            p2.mkdir(parents=True)
            make_firefox_db(p1 / "places.sqlite",
                            [("https://a.com/x", FIREFOX_2024_01_01)])
            make_firefox_db(p2 / "places.sqlite",
                            [("https://b.com/x", FIREFOX_2024_01_01)])
            (root / "profiles.ini").write_text(
                "[Profile0]\nName=first\nIsRelative=1\nPath=Profiles/one\n"
                "[Profile1]\nName=second\nIsRelative=1\nPath=Profiles/two\n",
                encoding="utf-8",
            )
            profiles = mod.firefox_profiles(root)
            self.assertEqual(len(profiles), 2)
            names = {p[1] for p in profiles}
            self.assertEqual(names, {"first", "second"})

    def test_firefox_profiles_absolute_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            external = Path(tmp) / "external-profile"
            external.mkdir()
            make_firefox_db(external / "places.sqlite",
                            [("https://a.com/x", FIREFOX_2024_01_01)])
            ff_root = Path(tmp) / "firefox"
            ff_root.mkdir()
            (ff_root / "profiles.ini").write_text(
                f"[Profile0]\nName=external\nIsRelative=0\nPath={external}\n",
                encoding="utf-8",
            )
            profiles = mod.firefox_profiles(ff_root)
            self.assertEqual(len(profiles), 1)
            self.assertEqual(profiles[0][1], "external")
            self.assertEqual(profiles[0][2], external / "places.sqlite")

    def test_firefox_profiles_missing_ini(self):
        self.assertEqual(mod.firefox_profiles(Path("/nonexistent")), [])

    def test_opera_profiles_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            roaming = Path(tmp)
            stable = roaming / "Opera Software/Opera Stable/History"
            stable.parent.mkdir(parents=True)
            stable.write_bytes(b"fake")

            with patch.object(sys, "platform", "win32"), \
                 patch.dict(os.environ, {"APPDATA": str(roaming)}, clear=True):
                profiles = mod._opera_profiles()

            self.assertEqual(len(profiles), 1)
            browser, name, path = profiles[0]
            self.assertEqual(browser, "Opera")
            self.assertEqual(name, "Stable")
            self.assertEqual(path, stable)

    def test_opera_profiles_linux(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            stable = home / ".config/opera/History"
            stable.parent.mkdir(parents=True)
            stable.write_bytes(b"fake")

            with patch.object(sys, "platform", "linux"), \
                 patch("pathlib.Path.home", return_value=home), \
                 patch.dict(os.environ, {}, clear=True):
                profiles = mod._opera_profiles()

            self.assertEqual(len(profiles), 1)
            self.assertEqual(profiles[0][2], stable)

    def test_opera_profiles_macos(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            stable = home / "Library/Application Support/com.operasoftware.Opera/History"
            stable.parent.mkdir(parents=True)
            stable.write_bytes(b"fake")

            with patch.object(sys, "platform", "darwin"), \
                 patch("pathlib.Path.home", return_value=home), \
                 patch.dict(os.environ, {}, clear=True):
                profiles = mod._opera_profiles()

            self.assertEqual(len(profiles), 1)
            self.assertEqual(profiles[0][2], stable)

    def test_opera_profiles_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(sys, "platform", "win32"), \
                 patch.dict(os.environ, {"APPDATA": tmp}, clear=True):
                self.assertEqual(mod._opera_profiles(), [])


# ---------------------------------------------------------------------------
# Platform path detection — every branch, every browser, every layout
# ---------------------------------------------------------------------------

class TestPathDetection(unittest.TestCase):
    def _roots(self, platform: str, home: Path, env: dict[str, str] | None = None) -> dict[str, Path]:
        with patch.object(sys, "platform", platform), \
             patch("pathlib.Path.home", return_value=home), \
             patch.dict(os.environ, env or {}, clear=True):
            return mod._chromium_roots()

    def _firefox(self, platform: str, home: Path, env: dict[str, str] | None = None) -> Path:
        with patch.object(sys, "platform", platform), \
             patch("pathlib.Path.home", return_value=home), \
             patch.dict(os.environ, env or {}, clear=True):
            return mod._firefox_root()

    # -- Chromium-family on Windows --

    def test_chromium_roots_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "AppData/Local"
            roots = self._roots("win32", Path(tmp), {"LOCALAPPDATA": str(local)})
            self.assertEqual(roots["Chrome"],   local / "Google/Chrome/User Data")
            self.assertEqual(roots["Chromium"], local / "Chromium/User Data")
            self.assertEqual(roots["Edge"],     local / "Microsoft/Edge/User Data")
            self.assertEqual(roots["Brave"],    local / "BraveSoftware/Brave-Browser/User Data")
            self.assertEqual(roots["Vivaldi"],  local / "Vivaldi/User Data")

    def test_chromium_roots_windows_empty_localappdata_falls_back_to_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            roots = self._roots("win32", home, {"LOCALAPPDATA": ""})
            self.assertEqual(
                roots["Chrome"],
                home / "AppData/Local/Google/Chrome/User Data",
            )

    # -- Chromium-family on macOS (previously untested branch) --

    def test_chromium_roots_macos(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            roots = self._roots("darwin", home)
            base = home / "Library/Application Support"
            self.assertEqual(roots["Chrome"],   base / "Google/Chrome")
            self.assertEqual(roots["Chromium"], base / "Chromium")
            self.assertEqual(roots["Edge"],     base / "Microsoft Edge")
            self.assertEqual(roots["Brave"],    base / "BraveSoftware/Brave-Browser")
            self.assertEqual(roots["Vivaldi"],  base / "Vivaldi")

    # -- Chromium-family on Linux: each layout picked when it alone exists --

    def test_chromium_roots_linux_native(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            native = home / ".config/google-chrome"
            native.mkdir(parents=True)
            roots = self._roots("linux", home)
            self.assertEqual(roots["Chrome"], native)

    def test_chromium_roots_linux_flatpak_chrome(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            flatpak = home / ".var/app/com.google.Chrome/config/google-chrome"
            flatpak.mkdir(parents=True)
            roots = self._roots("linux", home)
            self.assertEqual(roots["Chrome"], flatpak)

    def test_chromium_roots_linux_snap_chromium(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            snap = home / "snap/chromium/current/.config/chromium"
            snap.mkdir(parents=True)
            roots = self._roots("linux", home)
            self.assertEqual(roots["Chromium"], snap)

    def test_chromium_roots_linux_flatpak_chromium(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            flatpak = home / ".var/app/org.chromium.Chromium/config/chromium"
            flatpak.mkdir(parents=True)
            roots = self._roots("linux", home)
            self.assertEqual(roots["Chromium"], flatpak)

    def test_chromium_roots_linux_flatpak_brave(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            flatpak = home / ".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser"
            flatpak.mkdir(parents=True)
            roots = self._roots("linux", home)
            self.assertEqual(roots["Brave"], flatpak)

    def test_chromium_roots_linux_nothing_exists_falls_back_to_first_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            roots = self._roots("linux", home)
            self.assertEqual(
                roots["Brave"],
                home / ".config/BraveSoftware/Brave-Browser",
            )

    # -- Firefox on each platform --

    def test_firefox_root_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            roaming = Path(tmp)
            result = self._firefox("win32", home=Path(tmp), env={"APPDATA": str(roaming)})
            self.assertEqual(result, roaming / "Mozilla/Firefox")

    def test_firefox_root_windows_empty_appdata_falls_back_to_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            result = self._firefox("win32", home, {"APPDATA": ""})
            self.assertEqual(result, home / "AppData/Roaming/Mozilla/Firefox")

    def test_firefox_root_macos(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            result = self._firefox("darwin", home)
            self.assertEqual(result, home / "Library/Application Support/Firefox")

    def test_firefox_root_linux_native(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            native = home / ".mozilla/firefox"
            native.mkdir(parents=True)
            (native / "profiles.ini").write_text("", encoding="utf-8")
            self.assertEqual(self._firefox("linux", home), native)

    def test_firefox_root_linux_snap(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            snap = home / "snap/firefox/common/.mozilla/firefox"
            snap.mkdir(parents=True)
            (snap / "profiles.ini").write_text("", encoding="utf-8")
            self.assertEqual(self._firefox("linux", home), snap)

    def test_firefox_root_linux_flatpak(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            flatpak = home / ".var/app/org.mozilla.firefox/.mozilla/firefox"
            flatpak.mkdir(parents=True)
            (flatpak / "profiles.ini").write_text("", encoding="utf-8")
            self.assertEqual(self._firefox("linux", home), flatpak)

    def test_firefox_root_linux_fallback_when_nothing_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.assertEqual(
                self._firefox("linux", home),
                home / ".mozilla/firefox",
            )


# ---------------------------------------------------------------------------
# Database readers
# ---------------------------------------------------------------------------

class TestDatabaseReaders(unittest.TestCase):
    def test_read_chromium(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "History"
            make_chromium_db(db, [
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

    def test_read_chromium_labels_other_browsers(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "History"
            make_chromium_db(db, [("https://example.com/a", CHROME_2024_01_01)])
            for browser in ("Chromium", "Edge", "Brave", "Vivaldi", "Opera"):
                with self.subTest(browser=browser):
                    rows = mod.read_chromium(db, "Default", browser)
                    self.assertEqual(rows[0]["browser"], browser)

    def test_read_firefox(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "places.sqlite"
            make_firefox_db(db, [("https://example.org/x", FIREFOX_2024_01_01)])
            rows = mod.read_firefox(db, "default-release")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["browser"], "Firefox")
            self.assertEqual(rows[0]["profile"], "default-release")
            self.assertEqual(rows[0]["url"], "https://example.org/x")


# ---------------------------------------------------------------------------
# --diagnose
# ---------------------------------------------------------------------------

class TestDiagnose(unittest.TestCase):
    def test_returns_1_when_nothing_found(self):
        with patch.object(mod, "_chromium_roots", return_value={}), \
             patch.object(mod, "_opera_profiles", return_value=[]), \
             patch.object(mod, "_firefox_root", return_value=Path("/nonexistent")):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = mod._diagnose()
            output = buf.getvalue()

        self.assertEqual(rc, 1)
        self.assertIn("Total profiles found: 0", output)
        self.assertIn("No browser history found", output)

    def test_returns_0_when_profile_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Chrome"
            (root / "Default").mkdir(parents=True)
            (root / "Default" / "History").write_bytes(b"fake")

            with patch.object(mod, "_chromium_roots", return_value={"Chrome": root}), \
                 patch.object(mod, "_opera_profiles", return_value=[]), \
                 patch.object(mod, "_firefox_root", return_value=Path("/nonexistent")):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod._diagnose()
                output = buf.getvalue()

        self.assertEqual(rc, 0)
        self.assertIn("[FOUND] Chrome / Default", output)
        self.assertIn("Total profiles found: 1", output)

    def test_reports_miss_for_missing_root(self):
        with patch.object(mod, "_chromium_roots",
                          return_value={"Chrome": Path("/nonexistent/chrome")}), \
             patch.object(mod, "_opera_profiles", return_value=[]), \
             patch.object(mod, "_firefox_root", return_value=Path("/nonexistent")):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                mod._diagnose()
            output = buf.getvalue()

        self.assertIn("[MISS ] Chrome", output)
        self.assertIn("[MISS ] Firefox", output)

    def test_reports_empty_for_root_without_profiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Chrome"
            root.mkdir()
            with patch.object(mod, "_chromium_roots", return_value={"Chrome": root}), \
                 patch.object(mod, "_opera_profiles", return_value=[]), \
                 patch.object(mod, "_firefox_root", return_value=Path("/nonexistent")):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    mod._diagnose()
                output = buf.getvalue()

        self.assertIn("[EMPTY] Chrome", output)


# ---------------------------------------------------------------------------
# End to end
# ---------------------------------------------------------------------------

class TestEndToEnd(unittest.TestCase):
    """Exercise main() against fully synthetic history across multiple browsers."""

    def _run_main(self, argv: list[str]) -> tuple[int, str]:
        with patch.object(sys, "argv", argv):
            buf = io.StringIO()
            err = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
                rc = mod.main()
            return rc, buf.getvalue()

    def _isolate(self, chromium_roots: dict[str, Path],
                 opera: list[tuple[str, str, Path]] | None = None,
                 firefox_root: Path | None = None):
        """Return a tuple of patch objects to stub out real path discovery."""
        return (
            patch.object(mod, "_chromium_roots", return_value=chromium_roots),
            patch.object(mod, "_opera_profiles", return_value=opera or []),
            patch.object(mod, "_firefox_root",
                         return_value=firefox_root or Path("/nonexistent")),
        )

    @staticmethod
    def _apply(patches):
        """Combine three patch objects into one context manager."""
        cm = contextlib.ExitStack()
        for p in patches:
            cm.enter_context(p)
        return cm

    def test_full_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)

            chrome_root = tmp / "chrome"
            (chrome_root / "Default").mkdir(parents=True)
            make_chromium_db(chrome_root / "Default" / "History", [
                ("https://example.com/a", CHROME_2024_01_01),
                ("https://www.example.com/b", CHROME_2024_01_01),
                ("chrome://settings", CHROME_2024_01_01),
            ])

            chromium_root = tmp / "chromium"
            (chromium_root / "Default").mkdir(parents=True)
            make_chromium_db(chromium_root / "Default" / "History", [
                ("https://example.com/c", CHROME_2024_01_01),
            ])

            opera_db = tmp / "opera" / "History"
            opera_db.parent.mkdir(parents=True)
            make_chromium_db(opera_db, [
                ("https://example.com/d", CHROME_2024_01_01),
            ])

            ff_root = tmp / "firefox"
            make_firefox_profile(
                ff_root, "Profiles/abc.default", "default",
                [("https://example.org/x", FIREFOX_2024_01_01)],
            )

            output = tmp / "out"
            patches = self._isolate(
                {"Chrome": chrome_root, "Chromium": chromium_root},
                opera=[("Opera", "Stable", opera_db)],
                firefox_root=ff_root,
            )
            with self._apply(patches):
                rc, stdout = self._run_main(["prog", "--output", str(output)])

            self.assertEqual(rc, 0)
            self.assertIn("Reports saved to:", stdout)

            with (output / "domain_summary.csv").open(encoding="utf-8-sig") as f:
                rows = {r["domain"]: r for r in csv.DictReader(f)}

            self.assertIn("example.com", rows)
            self.assertEqual(int(rows["example.com"]["Chrome visits"]), 2)
            self.assertEqual(int(rows["example.com"]["Chromium visits"]), 1)
            self.assertEqual(int(rows["example.com"]["Opera visits"]), 1)
            self.assertEqual(int(rows["example.com"]["Total visits"]), 4)

            self.assertIn("example.org", rows)
            self.assertEqual(int(rows["example.org"]["Firefox visits"]), 1)

            # Non-http URL must be filtered out before reaching the summary.
            self.assertNotIn("settings", rows)

            self.assertTrue((output / "url_details.csv").is_file())
            self.assertTrue((output / "monthly_breakdown.csv").is_file())

    def test_from_date_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            chrome_root = tmp / "chrome"
            (chrome_root / "Default").mkdir(parents=True)
            make_chromium_db(chrome_root / "Default" / "History", [
                ("https://before-1.com/x", CHROME_2024_01_01),
                ("https://before-2.com/x", CHROME_2024_01_01),
                ("https://after.com/x", CHROME_2024_01_02),
            ])

            output = tmp / "out"
            patches = self._isolate({"Chrome": chrome_root})
            with self._apply(patches):
                rc, _ = self._run_main([
                    "prog", "--output", str(output),
                    "--from-date", "2024-01-02",
                ])

            self.assertEqual(rc, 0)
            with (output / "domain_summary.csv").open(encoding="utf-8-sig") as f:
                rows = {r["domain"]: r for r in csv.DictReader(f)}

            self.assertNotIn("before-1.com", rows)
            self.assertNotIn("before-2.com", rows)
            # The visit on the cutoff date itself is inclusive and must survive.
            self.assertIn("after.com", rows)
            self.assertEqual(int(rows["after.com"]["Chrome visits"]), 1)

    def test_to_date_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            chrome_root = tmp / "chrome"
            (chrome_root / "Default").mkdir(parents=True)
            make_chromium_db(chrome_root / "Default" / "History", [
                ("https://early.com/x", CHROME_2024_01_01),
                ("https://on-boundary.com/x", CHROME_2024_01_02),
                ("https://late.com/x", CHROME_2024_01_15),
            ])

            output = tmp / "out"
            patches = self._isolate({"Chrome": chrome_root})
            with self._apply(patches):
                rc, _ = self._run_main([
                    "prog", "--output", str(output),
                    "--to-date", "2024-01-02",
                ])

            self.assertEqual(rc, 0)
            with (output / "domain_summary.csv").open(encoding="utf-8-sig") as f:
                rows = {r["domain"]: r for r in csv.DictReader(f)}

            self.assertIn("early.com", rows)
            self.assertIn("on-boundary.com", rows)   # --to-date is inclusive
            self.assertNotIn("late.com", rows)       # after cutoff, excluded

    def test_domain_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            chrome_root = tmp / "chrome"
            (chrome_root / "Default").mkdir(parents=True)
            make_chromium_db(chrome_root / "Default" / "History", [
                ("https://example.com/a", CHROME_2024_01_01),
                ("https://sub.example.com/b", CHROME_2024_01_01),
                ("https://other.org/c", CHROME_2024_01_01),
            ])

            output = tmp / "out"
            patches = self._isolate({"Chrome": chrome_root})
            with self._apply(patches):
                rc, _ = self._run_main([
                    "prog", "--output", str(output),
                    "--domain", "example.com",
                ])

            self.assertEqual(rc, 0)
            with (output / "domain_summary.csv").open(encoding="utf-8-sig") as f:
                rows = {r["domain"]: r for r in csv.DictReader(f)}
            self.assertIn("example.com", rows)
            self.assertEqual(int(rows["example.com"]["Chrome visits"]), 2)
            self.assertNotIn("other.org", rows)

    def test_separate_subdomains(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            chrome_root = tmp / "chrome"
            (chrome_root / "Default").mkdir(parents=True)
            make_chromium_db(chrome_root / "Default" / "History", [
                ("https://example.com/a", CHROME_2024_01_01),
                ("https://sub.example.com/b", CHROME_2024_01_01),
            ])

            output = tmp / "out"
            patches = self._isolate({"Chrome": chrome_root})
            with self._apply(patches):
                rc, _ = self._run_main([
                    "prog", "--output", str(output),
                    "--separate-subdomains",
                ])

            self.assertEqual(rc, 0)
            with (output / "domain_summary.csv").open(encoding="utf-8-sig") as f:
                rows = {r["domain"]: r for r in csv.DictReader(f)}
            self.assertIn("example.com", rows)
            self.assertIn("sub.example.com", rows)

    def test_no_sources_returns_1(self):
        patches = self._isolate({})
        with self._apply(patches):
            rc, stdout = self._run_main(["prog", "--output", "/tmp/never-used"])

        self.assertEqual(rc, 1)
        self.assertIn("No Chrome", stdout)
        self.assertIn("--diagnose", stdout)

    def test_no_matching_visits_returns_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            chrome_root = tmp / "chrome"
            (chrome_root / "Default").mkdir(parents=True)
            make_chromium_db(chrome_root / "Default" / "History", [
                ("https://example.com/x", CHROME_2024_01_01),
            ])

            patches = self._isolate({"Chrome": chrome_root})
            with self._apply(patches):
                rc, stdout = self._run_main([
                    "prog", "--output", str(tmp / "out"),
                    "--domain", "does-not-exist.com",
                ])

            self.assertEqual(rc, 0)
            self.assertIn("No matching recorded visits were found", stdout)

    def test_invalid_date_range_rejected(self):
        with patch.object(sys, "argv", [
            "prog", "--from-date", "2026-12-31", "--to-date", "2026-01-01",
        ]):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    mod.main()

    def test_diagnose_flag_short_circuits_main(self):
        with patch.object(sys, "argv", ["prog", "--diagnose"]), \
             patch.object(mod, "_chromium_roots", return_value={}), \
             patch.object(mod, "_opera_profiles", return_value=[]), \
             patch.object(mod, "_firefox_root", return_value=Path("/nonexistent")):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = mod.main()
            output = buf.getvalue()

        self.assertEqual(rc, 1)
        self.assertIn("Platform:", output)
        self.assertIn("Total profiles found: 0", output)

    # -- File content checks: the two CSVs that used to be "exists only" --

    def test_url_details_csv_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            chrome_root = tmp / "chrome"
            (chrome_root / "Default").mkdir(parents=True)
            make_chromium_db(chrome_root / "Default" / "History", [
                # Same URL twice — must aggregate to visits=2.
                ("https://example.com/a", CHROME_2024_01_01),
                ("https://example.com/a", CHROME_2024_01_02),
                # Different URL — visits=1.
                ("https://example.com/b", CHROME_2024_01_01),
            ])

            output = tmp / "out"
            patches = self._isolate({"Chrome": chrome_root})
            with self._apply(patches):
                self._run_main(["prog", "--output", str(output)])

            with (output / "url_details.csv").open(encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                headers = reader.fieldnames
                rows = list(reader)

            self.assertEqual(
                headers, ["domain_group", "browser", "visits", "url"]
            )
            self.assertEqual(len(rows), 2)

            by_url = {r["url"]: int(r["visits"]) for r in rows}
            self.assertEqual(by_url["https://example.com/a"], 2)
            self.assertEqual(by_url["https://example.com/b"], 1)

            # Sorted descending by visits, so the 2-visit row comes first.
            self.assertEqual(rows[0]["url"], "https://example.com/a")
            self.assertEqual(int(rows[0]["visits"]), 2)

    def test_monthly_breakdown_csv_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            chrome_root = tmp / "chrome"
            (chrome_root / "Default").mkdir(parents=True)
            make_chromium_db(chrome_root / "Default" / "History", [
                # Two visits, same domain, both mid-January UTC. These stay in
                # January local time on every supported timezone.
                ("https://example.com/a", CHROME_2024_01_15),
                ("https://example.com/b", CHROME_2024_01_16),
                # One visit mid-February UTC -> always lands in February local.
                ("https://example.com/c", CHROME_2024_02_15),
            ])

            output = tmp / "out"
            patches = self._isolate({"Chrome": chrome_root})
            with self._apply(patches):
                self._run_main(["prog", "--output", str(output)])

            with (output / "monthly_breakdown.csv").open(encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))

            self.assertEqual(len(rows), 2)
            self.assertEqual(
                set(rows[0].keys()),
                {"domain_group", "browser", "month", "visits"},
            )
            by_month = {r["month"]: int(r["visits"]) for r in rows}
            self.assertEqual(by_month["2024-01"], 2)
            self.assertEqual(by_month["2024-02"], 1)
            self.assertTrue(all(r["domain_group"] == "example.com" for r in rows))
            self.assertTrue(all(r["browser"] == "Chrome" for r in rows))

    def test_csv_header_matches_browser_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            chrome_root = tmp / "chrome"
            (chrome_root / "Default").mkdir(parents=True)
            make_chromium_db(chrome_root / "Default" / "History", [
                ("https://example.com/a", CHROME_2024_01_01),
            ])

            output = tmp / "out"
            patches = self._isolate({"Chrome": chrome_root})
            with self._apply(patches):
                self._run_main(["prog", "--output", str(output)])

            with (output / "domain_summary.csv").open(encoding="utf-8-sig") as f:
                headers = next(csv.reader(f))

            # Adding a browser to BROWSER_COLUMNS must propagate to the CSV
            # header automatically — this test pins that contract.
            expected = (
                ["domain"]
                + [f"{b} visits" for b in mod.BROWSER_COLUMNS]
                + ["Total visits",
                   "First recorded visit (local)",
                   "Last recorded visit (local)"]
            )
            self.assertEqual(headers, expected)


if __name__ == "__main__":
    unittest.main()