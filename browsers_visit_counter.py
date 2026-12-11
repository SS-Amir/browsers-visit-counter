"""
Browsers Visit Counter
Counts recorded URL visit events in Chrome, Chromium, Edge, Brave, Vivaldi,
Opera, and Firefox on Windows, macOS, and Linux.

No third-party packages required.
Outputs:
  browsers_visit_report/domain_summary.csv
  browsers_visit_report/url_details.csv
  browsers_visit_report/monthly_breakdown.csv

Examples:
  python browsers_visit_counter.py
  python browsers_visit_counter.py --diagnose
  python browsers_visit_counter.py --separate-subdomains
  python browsers_visit_counter.py --domain example.com
  python browsers_visit_counter.py --from-date 2026-10-01 --to-date 2026-12-11
"""

from __future__ import annotations

import argparse
import configparser
import csv
import os
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


# Browsers that get their own column in domain_summary.csv and the console table.
# Adding a name here without teaching the discovery code below about it simply
# produces an always-zero column; detecting a browser here not listed still
# counts its visits in the Total column, just not per-browser.
BROWSER_COLUMNS = ("Chrome", "Chromium", "Edge", "Brave", "Vivaldi", "Opera", "Firefox")

# Heuristic only: Python's standard library does not include the Public Suffix List.
# These common suffixes need one extra label when identifying the registrable domain.
COMMON_MULTI_LABEL_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk",
    "com.au", "net.au", "org.au", "edu.au",
    "co.nz", "org.nz", "govt.nz",
    "co.jp", "ne.jp", "or.jp",
    "com.br", "com.cn", "com.sg", "com.tr",
    "co.in", "firm.in", "net.in", "org.in",
    "com.mx", "com.tw", "com.hk", "com.my",
}


# ---------------------------------------------------------------------------
# Path discovery (platform-specific)
# ---------------------------------------------------------------------------

def _chromium_roots() -> dict[str, Path]:
    """Return {browser_name: root_path} for browsers using Chrome's History schema.

    On Linux, browsers can be installed natively, as a Snap, or as a Flatpak;
    each layout stores History in a different place. The first candidate per
    browser that exists as a directory wins. If none exist, the first
    candidate is returned so chromium_profiles() reports "no profiles"
    against a plausible path rather than crashing.
    """
    if sys.platform == "win32":
        local_env = os.environ.get("LOCALAPPDATA")
        local = Path(local_env) if local_env else Path.home() / "AppData/Local"
        return {
            "Chrome":   local / "Google/Chrome/User Data",
            "Chromium": local / "Chromium/User Data",
            "Edge":     local / "Microsoft/Edge/User Data",
            "Brave":    local / "BraveSoftware/Brave-Browser/User Data",
            "Vivaldi":  local / "Vivaldi/User Data",
        }

    if sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
        return {
            "Chrome":   base / "Google/Chrome",
            "Chromium": base / "Chromium",
            "Edge":     base / "Microsoft Edge",
            "Brave":    base / "BraveSoftware/Brave-Browser",
            "Vivaldi":  base / "Vivaldi",
        }

    # Linux and other POSIX systems: probe native, Snap, and Flatpak layouts.
    home = Path.home()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    config = Path(xdg) if xdg else home / ".config"

    def _first_existing(*candidates: Path) -> Path:
        for candidate in candidates:
            if candidate.is_dir():
                return candidate
        return candidates[0]

    return {
        "Chrome": _first_existing(
            config / "google-chrome",
            home / ".var/app/com.google.Chrome/config/google-chrome",
        ),
        "Chromium": _first_existing(
            config / "chromium",
            home / "snap/chromium/common/chromium",
            home / "snap/chromium/common/.config/chromium",
            home / "snap/chromium/current/.config/chromium",
            home / ".var/app/org.chromium.Chromium/config/chromium",
        ),
        "Edge": _first_existing(
            config / "microsoft-edge",
            home / ".var/app/com.microsoft.Edge/config/microsoft-edge",
        ),
        "Brave": _first_existing(
            config / "BraveSoftware/Brave-Browser",
            home / "snap/brave/current/.config/BraveSoftware/Brave-Browser",
            home / ".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser",
        ),
        "Vivaldi": _first_existing(
            config / "vivaldi",
            home / "snap/vivaldi/current/.config/vivaldi",
            home / ".var/app/com.vivaldi.Vivaldi/config/vivaldi",
        ),
    }


def _opera_profiles() -> list[tuple[str, str, Path]]:
    """Opera (and Opera GX) store History directly in the profile directory,
    with no per-profile subfolder, so they need their own discovery routine."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        roaming = Path(appdata) if appdata else Path.home() / "AppData/Roaming"
        candidates = [
            ("Opera", "Stable", roaming / "Opera Software/Opera Stable/History"),
            ("Opera", "GX",     roaming / "Opera Software/Opera GX Stable/History"),
        ]
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
        candidates = [
            ("Opera", "Stable", base / "com.operasoftware.Opera/History"),
            ("Opera", "GX",     base / "com.operasoftware.OperaGX/History"),
        ]
    else:
        home = Path.home()
        xdg = os.environ.get("XDG_CONFIG_HOME")
        config = Path(xdg) if xdg else home / ".config"
        flatpak = home / ".var/app"
        candidates = [
            ("Opera", "Stable",           config / "opera/History"),
            ("Opera", "GX",               config / "opera-gx/History"),
            ("Opera", "Stable (Flatpak)", flatpak / "com.opera.Opera/config/opera/History"),
        ]
    return [(b, p, path) for b, p, path in candidates if path.is_file()]


def _firefox_root() -> Path:
    """Firefox's data directory for this OS.

    On Linux there are three common layouts: the traditional ~/.mozilla/firefox
    (apt/dnf/pacman), the Snap sandbox (~/snap/firefox/common/...), and the
    Flatpak sandbox (~/.var/app/...). All are probed; the first that actually
    contains profiles.ini wins.
    """
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        roaming = Path(appdata) if appdata else Path.home() / "AppData/Roaming"
        return roaming / "Mozilla/Firefox"

    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Firefox"

    home = Path.home()
    candidates = (
        home / ".mozilla/firefox",                                       # native
        home / "snap/firefox/common/.mozilla/firefox",                   # snap
        home / ".var/app/org.mozilla.firefox/.mozilla/firefox",          # flatpak
    )
    for candidate in candidates:
        if (candidate / "profiles.ini").is_file():
            return candidate
    # None found: return the native default so firefox_profiles() reports
    # "no profiles" against a real-looking path, not an empty string.
    return candidates[0]


# ---------------------------------------------------------------------------
# Database discovery and copying
# ---------------------------------------------------------------------------

def copy_sqlite_database(source: Path) -> Path | None:
    """Copy a SQLite DB and its WAL/SHM sidecars to a temporary directory."""
    if not source.is_file():
        return None

    temp_dir = Path(tempfile.mkdtemp(prefix="browser_history_"))
    destination = temp_dir / source.name

    try:
        shutil.copy2(source, destination)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(source) + suffix)
            if sidecar.exists():
                shutil.copy2(sidecar, Path(str(destination) + suffix))
        return destination
    except OSError as exc:
        print(f"[!] Could not copy {source}: {exc}")
        shutil.rmtree(temp_dir, ignore_errors=True)
        return None


def chromium_profiles(root: Path, browser_name: str) -> list[tuple[str, str, Path]]:
    """Find profiles for Chromium-based browsers such as Chrome, Edge, Brave, Vivaldi."""
    profiles = []
    if not root.is_dir():
        return profiles

    for folder in root.iterdir():
        if folder.is_dir() and (folder / "History").is_file():
            profiles.append((browser_name, folder.name, folder / "History"))
    return profiles


def firefox_profiles(root: Path) -> list[tuple[str, str, Path]]:
    profiles = []
    ini_path = root / "profiles.ini"
    if not ini_path.is_file():
        return profiles

    config = configparser.RawConfigParser()
    try:
        config.read(ini_path, encoding="utf-8")
    except (OSError, configparser.Error) as exc:
        print(f"[!] Could not read Firefox profiles.ini: {exc}")
        return profiles

    for section in config.sections():
        if not section.startswith("Profile"):
            continue
        relative_path = config.get(section, "Path", fallback="")
        if not relative_path:
            continue
        is_relative = config.getboolean(section, "IsRelative", fallback=True)
        profile_dir = (root / relative_path) if is_relative else Path(relative_path)
        db = profile_dir / "places.sqlite"
        if db.is_file():
            name = config.get(section, "Name", fallback=profile_dir.name)
            profiles.append(("Firefox", name, db))
    return profiles


# ---------------------------------------------------------------------------
# Timestamp conversion
# ---------------------------------------------------------------------------

def chrome_time(value: int | None) -> datetime | None:
    if value is None or value <= 0:
        return None
    # Chrome timestamps: microseconds since 1601-01-01 UTC.
    try:
        return datetime.fromtimestamp(value / 1_000_000 - 11_644_473_600, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def firefox_time(value: int | None) -> datetime | None:
    if value is None or value <= 0:
        return None
    # Firefox visit_date: microseconds since Unix epoch.
    try:
        return datetime.fromtimestamp(value / 1_000_000, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Per-browser readers
# ---------------------------------------------------------------------------

def read_chromium(db_path: Path, profile: str, browser_name: str) -> list[dict]:
    """Read History from a Chrome-schema database (Chrome, Chromium, Edge,
    Brave, Vivaldi, Opera — they all share the urls/visits schema)."""
    rows = []
    copied = copy_sqlite_database(db_path)
    if copied is None:
        return rows
    try:
        connection = sqlite3.connect(f"file:{copied.as_posix()}?mode=ro", uri=True)
        query = """
            SELECT urls.url, visits.visit_time
            FROM visits
            JOIN urls ON urls.id = visits.url
            WHERE urls.url IS NOT NULL
        """
        for url, raw_time in connection.execute(query):
            rows.append({
                "browser": browser_name,
                "profile": profile,
                "url": url,
                "visited_at": chrome_time(raw_time),
            })
        connection.close()
    except sqlite3.Error as exc:
        print(f"[!] {browser_name} database error ({profile}): {exc}")
    finally:
        shutil.rmtree(copied.parent, ignore_errors=True)
    return rows


def read_firefox(db_path: Path, profile: str) -> list[dict]:
    rows = []
    copied = copy_sqlite_database(db_path)
    if copied is None:
        return rows
    try:
        connection = sqlite3.connect(f"file:{copied.as_posix()}?mode=ro", uri=True)
        query = """
            SELECT moz_places.url, moz_historyvisits.visit_date
            FROM moz_historyvisits
            JOIN moz_places ON moz_places.id = moz_historyvisits.place_id
            WHERE moz_places.url IS NOT NULL
        """
        for url, raw_time in connection.execute(query):
            rows.append({
                "browser": "Firefox",
                "profile": profile,
                "url": url,
                "visited_at": firefox_time(raw_time),
            })
        connection.close()
    except sqlite3.Error as exc:
        print(f"[!] Firefox database error ({profile}): {exc}")
    finally:
        shutil.rmtree(copied.parent, ignore_errors=True)
    return rows


# ---------------------------------------------------------------------------
# URL parsing and grouping
# ---------------------------------------------------------------------------

def is_http_url(url: str) -> bool:
    try:
        return urlsplit(url).scheme.lower() in ("http", "https")
    except ValueError:
        return False


def hostname_from_url(url: str) -> str:
    try:
        host = urlsplit(url).hostname
        return (host or "").lower().rstrip(".")
    except ValueError:
        return ""


def base_domain(host: str) -> str:
    """Approximate registrable domain; see limitation in script docstring."""
    if not host:
        return "(no domain)"
    if host == "localhost" or host.replace(".", "").isdigit() or ":" in host:
        return host

    labels = host.split(".")
    if len(labels) <= 2:
        return host

    suffix2 = ".".join(labels[-2:])
    if suffix2 in COMMON_MULTI_LABEL_SUFFIXES and len(labels) >= 3:
        return ".".join(labels[-3:])
    return suffix2


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def parse_date(value: str) -> date:
    """Parse a date supplied in YYYY-MM-DD format."""
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid date '{value}'. Use YYYY-MM-DD, for example 2026-01-31."
        ) from exc


def format_date(value: datetime | None) -> str:
    return value.astimezone().strftime("%Y-%m-%d %H:%M:%S") if value else ""


def write_csv(path: Path, headers: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------

def _diagnose() -> int:
    """Print every path checked and what was found, without reading histories."""
    print(f"Platform: {sys.platform}")
    print(f"Python:   {sys.version.split()[0]}")
    print(f"Home:     {Path.home()}")
    print()

    total_profiles = 0

    print("Chromium-family browsers:")
    for browser, root in _chromium_roots().items():
        profiles = chromium_profiles(root, browser)
        if profiles:
            total_profiles += len(profiles)
            for _, name, db in profiles:
                print(f"  [FOUND] {browser} / {name}")
                print(f"          {db}")
        elif root.is_dir():
            print(f"  [EMPTY] {browser}: root exists but has no profile History files")
            print(f"          {root}")
        else:
            print(f"  [MISS ] {browser}: root does not exist")
            print(f"          {root}")

    print()
    print("Opera:")
    operas = _opera_profiles()
    if operas:
        total_profiles += len(operas)
        for browser, name, db in operas:
            print(f"  [FOUND] {browser} / {name}")
            print(f"          {db}")
    else:
        print("  [MISS ] no Opera history databases found")

    print()
    print("Firefox:")
    ff_root = _firefox_root()
    ff_profiles = firefox_profiles(ff_root)
    if ff_profiles:
        total_profiles += len(ff_profiles)
        for _, name, db in ff_profiles:
            print(f"  [FOUND] Firefox / {name}")
            print(f"          {db}")
    elif ff_root.is_dir():
        print("  [EMPTY] Firefox: root exists but no profiles.ini / places.sqlite")
        print(f"          {ff_root}")
    else:
        print("  [MISS ] Firefox: root does not exist")
        print(f"          {ff_root}")

    print()
    print(f"Total profiles found: {total_profiles}")
    if total_profiles == 0:
        print()
        print("No browser history found. If you have a browser installed, one")
        print("of the roots above does not match your installation. Compare the")
        print("paths shown to your browser's actual data location.")
        return 1
    return 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        description="Count recorded URL visit events in Chrome, Chromium, Edge, "
                    "Brave, Vivaldi, Opera, and Firefox.",
    )
    parser.add_argument(
        "--separate-subdomains",
        action="store_true",
        help="Group by exact hostname instead of combining subdomains.",
    )
    parser.add_argument(
        "--domain",
        help="Only include this domain and its subdomains (e.g. example.com).",
    )
    parser.add_argument(
        "--from-date",
        type=parse_date,
        help="Include visits from this local date (YYYY-MM-DD), inclusive.",
    )
    parser.add_argument(
        "--to-date",
        type=parse_date,
        help="Include visits through this local date (YYYY-MM-DD), inclusive.",
    )
    parser.add_argument(
        "--output",
        default="browsers_visit_report",
        help="Output directory (default: browsers_visit_report).",
    )
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="Print every path checked and what was found there, then exit.",
    )
    args = parser.parse_args()

    if args.from_date and args.to_date and args.from_date > args.to_date:
        parser.error("--from-date must be on or before --to-date.")

    if args.diagnose:
        return _diagnose()

    # Discover every profile we can find across all supported browsers.
    sources: list[tuple[str, str, Path]] = []
    for browser, root in _chromium_roots().items():
        sources.extend(chromium_profiles(root, browser))
    sources.extend(_opera_profiles())
    sources.extend(firefox_profiles(_firefox_root()))

    if not sources:
        print("No Chrome, Chromium, Edge, Brave, Vivaldi, Opera, or Firefox")
        print("history databases were found.")
        print("Run with --diagnose to see which paths were checked.")
        return 1

    # Read every recorded visit from every discovered profile.
    all_visits: list[dict] = []
    for browser, profile, db_path in sources:
        print(f"Reading {browser} - {profile}...")
        if browser == "Firefox":
            all_visits.extend(read_firefox(db_path, profile))
        else:
            all_visits.extend(read_chromium(db_path, profile, browser))

    # Filter: HTTP/HTTPS only, hostname present, optional domain scope, date range.
    domain_filter = args.domain.lower().strip().lstrip(".") if args.domain else None
    selected = []
    for item in all_visits:
        if not is_http_url(item["url"]):
            continue
        host = hostname_from_url(item["url"])
        if not host:
            continue
        if domain_filter and not (host == domain_filter or host.endswith("." + domain_filter)):
            continue

        moment = item["visited_at"]
        if moment is None:
            continue
        local_date = moment.astimezone().date()
        if args.from_date and local_date < args.from_date:
            continue
        if args.to_date and local_date > args.to_date:
            continue

        item["hostname"] = host
        item["domain_group"] = host if args.separate_subdomains else base_domain(host)
        selected.append(item)

    if not selected:
        print("No matching recorded visits were found.")
        return 0

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Aggregate. Keys are added dynamically for any browser name seen; the
    # BROWSER_COLUMNS tuple below determines which columns are emitted.
    summary: dict[str, dict] = defaultdict(
        lambda: {"Total": 0, "first": None, "last": None}
    )
    url_counts = Counter()
    monthly = Counter()

    for item in selected:
        group = item["domain_group"]
        browser = item["browser"]
        summary[group][browser] = summary[group].get(browser, 0) + 1
        summary[group]["Total"] += 1
        moment = item["visited_at"]
        if moment:
            if summary[group]["first"] is None or moment < summary[group]["first"]:
                summary[group]["first"] = moment
            if summary[group]["last"] is None or moment > summary[group]["last"]:
                summary[group]["last"] = moment
            monthly[(group, browser, moment.astimezone().strftime("%Y-%m"))] += 1
        url_counts[(group, browser, item["url"])] += 1

    # Build the domain_summary.csv rows.
    summary_rows = []
    for domain, values in sorted(summary.items(), key=lambda pair: pair[1]["Total"], reverse=True):
        row = {"domain": domain}
        for browser in BROWSER_COLUMNS:
            row[f"{browser} visits"] = values.get(browser, 0)
        row["Total visits"] = values["Total"]
        row["First recorded visit (local)"] = format_date(values["first"])
        row["Last recorded visit (local)"] = format_date(values["last"])
        summary_rows.append(row)

    url_rows = [
        {"domain_group": domain, "browser": browser, "visits": count, "url": url}
        for (domain, browser, url), count in sorted(
            url_counts.items(), key=lambda pair: pair[1], reverse=True
        )
    ]
    monthly_rows = [
        {"domain_group": domain, "browser": browser, "month": month, "visits": count}
        for (domain, browser, month), count in sorted(monthly.items())
    ]

    csv_headers = (
        ["domain"]
        + [f"{b} visits" for b in BROWSER_COLUMNS]
        + ["Total visits", "First recorded visit (local)", "Last recorded visit (local)"]
    )
    write_csv(output_dir / "domain_summary.csv", csv_headers, summary_rows)
    write_csv(
        output_dir / "url_details.csv",
        ["domain_group", "browser", "visits", "url"],
        url_rows,
    )
    write_csv(
        output_dir / "monthly_breakdown.csv",
        ["domain_group", "browser", "month", "visits"],
        monthly_rows,
    )

    # Console summary.
    header = (
        f"{'DOMAIN':28} "
        + " ".join(f"{b.upper():>8}" for b in BROWSER_COLUMNS)
        + f" {'TOTAL':>9}"
    )
    print("\nVisit totals (recorded history entries):")
    print(header)
    print("-" * len(header))
    for row in summary_rows[:30]:
        line = f"{row['domain'][:28]:28} "
        line += " ".join(f"{row[f'{b} visits']:8}" for b in BROWSER_COLUMNS)
        line += f" {row['Total visits']:9}"
        print(line)

    print(f"\nTotal recorded visits analyzed: {len(selected):,}")
    if args.from_date or args.to_date:
        start_label = args.from_date.isoformat() if args.from_date else "earliest available"
        end_label = args.to_date.isoformat() if args.to_date else "latest available"
        print(f"Date range (inclusive, local time): {start_label} to {end_label}")
    print(f"Reports saved to: {output_dir.resolve()}")
    print("Note: private sessions and deleted history are not included.")
    if not args.separate_subdomains:
        print("Note: base-domain grouping uses a built-in suffix heuristic, "
              "not the full Public Suffix List.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())