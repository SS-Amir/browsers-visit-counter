# Browsers Visit Counter

A single-file Python script that counts recorded URL visit events across six browsers on Windows, macOS, and Linux. No third-party dependencies.

Reads Chrome, Edge, Brave, Vivaldi, Opera (including Opera GX), and Firefox history databases directly and produces three CSV reports.

## Why

Browsers show you "top sites" but don't give raw visit counts, don't separate subdomains, and can't export. This script reads the SQLite history databases directly — safely, via a temp copy — and produces clean CSVs you can analyze in Excel, Python, or anything else.

## Features

- **No `pip install`.** Standard library only.
- **Seven browsers:** Chrome, Chromium, Edge, Brave, Vivaldi, Opera / Opera GX, Firefox.
- **Three platforms:** Windows, macOS, and Linux (native installs).
- **Safe:** copies `History` + `-wal` + `-shm` to a temp dir before reading. Never touches live databases.
- **Domain grouping** with a built-in suffix heuristic (`co.uk`, `com.au`, ...).
- **Filters:** `--domain`, `--from-date`, `--to-date`.
- **CSV output** ready for Excel (UTF-8 BOM).

## Privacy

**This script reads your entire browsing history.** Every URL in every profile of every detected browser is parsed. Treat it accordingly.

- **Nothing leaves your machine.** The script makes no network requests, has no telemetry, and writes only to the output directory you specify (`browser_visit_report/` by default).
- **The output is plaintext.** `domain_summary.csv`, `url_details.csv`, and `monthly_breakdown.csv` contain every URL you visited and when — readable by anyone with filesystem access to that folder. Delete the report when
  you're done with it.
- **`.gitignore` already excludes the report.** You cannot accidentally commit your history if you leave the default output path, but if you run with `--output .` or `--output some-tracked-folder`, double-check before `git add`.
- **Do not run this on a shared machine** if you are not the sole user of the browser profiles it will read. A shared Windows account, a work laptop with a managed profile, or a machine you're borrowing all mean the output
  may expose someone else's browsing, not just yours.
- **Private/incognito sessions and deleted history are not included.** Browsers do not persist private-session visits, and once a history entry is deleted from the database it is gone — this script cannot recover either.
- **The script will print a reminder on every run:**

  ```
  Note: private sessions and deleted history are not included.
  ```

  That line is intentional. It is there so the output is never mistaken for a complete record of someone's browsing.

## Requirements

- Python 3.10+ (`X | Y` union syntax, `list[tuple[...]]` generics)
- Windows, macOS, or Linux
- At least one supported browser with at least one recorded visit

## Usage

```bash
python browsers_visit_counter.py
```

| Flag | What it does |
|------|--------------|
| `--separate-subdomains` | Group by exact hostname instead of registrable domain |
| `--domain example.com` | Only include this domain and its subdomains |
| `--from-date 2026-10-01` | Include visits from this local date (inclusive) |
| `--to-date 2026-12-11` | Include visits through this local date (inclusive) |
| `--diagnose` | Print every path checked and what was found there, then exit |
| `--output my_report` | Output directory (default: `browser_visit_report`) |

Examples:

```bash
# All visits, grouped by base domain
python browsers_visit_counter.py

# Only youtube.com traffic, subdomains kept separate
python browsers_visit_counter.py --domain youtube.com --separate-subdomains

# A specific month range
python browsers_visit_counter.py --from-date 2026-10-01 --to-date 2026-10-31
```

## Output

Three CSVs land in `browser_visit_report/` (or `--output`):

- `domain_summary.csv` — one row per domain: per-browser visit counts, first/last visit
- `url_details.csv` — one row per (domain, browser, URL), sorted by visit count
- `monthly_breakdown.csv` — one row per (domain, browser, month)

Plus a console summary:

```
Reading Chrome - Default...
Reading Brave - Default...
Reading Vivaldi - Default...
Reading Opera - Stable...
Reading Firefox - default-release...

Visit totals (recorded history entries):
DOMAIN                             CHROME     EDGE    BRAVE  VIVALDI    OPERA  FIREFOX      TOTAL
----------------------------------------------------------------------------------------------
github.com                            412       17      109       12       34       89        673
stackoverflow.com                     387       31       42        0       18       44        522
youtube.com                           201       88       44       21       96        0        450
reddit.com                            156       44       31        9       27       22        289
google.com                            188       19       12        4        3        6        232
wikipedia.org                          94       12        7        0        1       71        185
amazon.com                             61       38       14        2        9        4        128
news.ycombinator.com                   88        0        6        0        0        9        103
python.org                             74        3        4        0        0       12         93
developer.mozilla.org                  52        0        4        0        0       28         84

Total recorded visits analyzed: 4,153
Reports saved to: C:\Users\you\browser_visit_report
Note: private sessions and deleted history are not included.
Note: base-domain grouping uses a built-in suffix heuristic, not the full Public Suffix List.
```

Sample `domain_summary.csv`:

```csv
domain,Chrome visits,Edge visits,Brave visits,Vivaldi visits,Opera visits,Firefox visits,Total visits,First recorded visit (local),Last recorded visit (local)
github.com,412,17,109,12,34,89,673,2025-03-14 09:22:11,2026-12-10 18:44:02
stackoverflow.com,387,31,42,0,18,44,522,2025-01-02 11:05:47,2026-12-11 08:13:55
youtube.com,201,88,44,21,96,0,450,2025-02-20 20:31:09,2026-12-09 23:58:41
```

## Where the data lives

The script resolves these paths automatically — you should never need to edit them. Documented here so you can verify what it reads.
| Browser | Windows | macOS | Linux |
|---|---|---|---|
| Chrome | `%LOCALAPPDATA%\Google\Chrome\User Data` | `~/Library/Application Support/Google/Chrome` | `~/.config/google-chrome`, `~/.var/app/com.google.Chrome/config/google-chrome` |
| Chromium | `%LOCALAPPDATA%\Chromium\User Data` | `~/Library/Application Support/Chromium` | `~/.config/chromium`, `~/snap/chromium/*/…`, `~/.var/app/org.chromium.Chromium/config/chromium` |
| Edge | `%LOCALAPPDATA%\Microsoft\Edge\User Data` | `~/Library/Application Support/Microsoft Edge` | `~/.config/microsoft-edge`, `~/.var/app/com.microsoft.Edge/config/microsoft-edge` |
| Brave | `%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data` | `~/Library/Application Support/BraveSoftware/Brave-Browser` | `~/.config/BraveSoftware/Brave-Browser`, `~/snap/brave/current/.config/BraveSoftware/Brave-Browser`, `~/.var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser` |
| Vivaldi | `%LOCALAPPDATA%\Vivaldi\User Data` | `~/Library/Application Support/Vivaldi` | `~/.config/vivaldi`, `~/snap/vivaldi/current/.config/vivaldi`, `~/.var/app/com.vivaldi.Vivaldi/config/vivaldi` |
| Opera | `%APPDATA%\Opera Software\Opera Stable` | `~/Library/Application Support/com.operasoftware.Opera` | `~/.config/opera`, `~/.var/app/com.opera.Opera/config/opera` |
| Firefox | `%APPDATA%\Mozilla\Firefox` | `~/Library/Application Support/Firefox` | `~/.mozilla/firefox`, `~/snap/firefox/common/.mozilla/firefox`, `~/.var/app/org.mozilla.firefox/.mozilla/firefox` |

On Linux, all listed candidates for each browser are probed and the first that exists is used. Run with `--diagnose` to see exactly which path was selected on your machine.

Chromium browsers store each profile in a subfolder under the root (`Default/`, `Profile 1/`, ...), each with its own `History`. Opera stores a single `History` directly in the root. Firefox discovers profiles via `profiles.ini`.

## What is *not* counted

- Private/incognito sessions (browsers don't persist these)
- Deleted history (it's gone)
- Downloads, bookmarks (separate tables)
- Visits lost when a browser crashed before flushing its DB (rare)
- Non-HTTP pages (`chrome://settings`, `about:blank`, `file:///...`) — filtered out

## Limitations

- **Domain grouping uses a heuristic.** Python has no built-in Public Suffix List. `example.co.uk` is grouped correctly, but unusual suffixes may be misgrouped. For high-accuracy grouping, swap in `tldextract` (adds a
  dependency).
- **Snap and Flatpak installs are not covered on Linux.** Firefox and Chromium browsers installed via Snap or Flatpak store their data in sandboxed locations (`~/snap/...`, `~/.var/app/...`) that this script does not search. Native installs (apt, dnf, pacman, the official `.deb`/`.rpm`) work.
- **Brave, Vivaldi, and Opera share Chrome's schema.** They are detected automatically and appear as their own columns. If you have another Chromium-based browser, see "Adding a browser" below.
- **Snap and Flatpak installs on Linux are detected.** Firefox, Chromium, Brave, and Vivaldi each probe their native, Snap (`~/snap/...`), and Flatpak (`~/.var/app/...`) layouts, and use the first that exists. If you have the *same* browser installed both natively and via Snap/Flatpak, only the first-found layout is read — edit `_chromium_roots()` or `_firefox_root()` to swap the preference order if needed. Chrome and Edge are always read from their native locations (neither is commonly distributed as a snap).

## Adding a browser

Two places to touch, both small.

**1. If it uses Chrome's `urls`/`visits` schema and stores per-profile `History` files** (most Chromium forks — Arc, Sidekick, etc.):

Add an entry to `_chromium_roots()` in the script:

```python
"Arc": local / "Arc/User Data",
```

**2. If it uses Chrome's schema but stores `History` directly in one folder** (like Opera), add an entry to `_opera_profiles()`'s `candidates` list.

**3. If it uses its own schema** (like Firefox), write a reader modelled on `read_firefox()` and add it to the dispatch in `main()`.

Then add the browser's display name to `BROWSER_COLUMNS` at the top of the script — that's what controls the CSV columns and the console table. A name that appears in `BROWSER_COLUMNS` but has no discovery code becomes an
all-zero column; a browser detected without a `BROWSER_COLUMNS` entry still counts toward `Total visits`, just not in its own column.

## Troubleshooting

If the script reports **"No … history databases were found"** but you do
have a browser installed:

```bash
python browsers_visit_counter.py --diagnose
```
This prints every root path the script checks on your platform, whether each exists, and how many profiles were found inside. Three cases:

    [MISS ] — the root path does not exist. Either the browser is not
    installed the way the script expects, or it lives somewhere the script
    doesn't know about. Compare the printed path to your browser's actual data
    directory (see "Where the data lives" above).

    [EMPTY] — the root exists but contains no History / places.sqlite
    files. Usually means the browser has been launched but never used, or the
    profile is stored in a non-standard subfolder.

    [FOUND] — the script sees the profile and its database, and will read
    it on a normal run.

If a browser is installed via a layout not listed above (e.g. a niche Snap or Flatpak ID), add the candidate path to _chromium_roots() / _opera_profiles() in the script.

## Running tests

```bash
python -m unittest discover -s tests -v
```

Expected: 28 tests, all passing, in under a second. Tests use synthetic SQLite databases in `tempfile.TemporaryDirectory()` — they do not read your real history.
