"""
Low-traffic CCCMBCA scraper: master schedule + nightly box scores + missing-stats ledger.

Each night it reads ONE page, the league composite (daily scoreboard), to find
every box score posted for that day, then fetches each box score once (both teams'
folders get a copy). Nightly touches only that night's games. Team schedule pages
are only read to build / refresh the master schedule (`master`, `master --resync`).
Games whose box score is missing, or has only one team's stats, are re-checked only
when asked (`missing`), never automatically.

State lives in scrape_state/<season>/ (outside the schedules folder so the stats
scripts never mistake it for a conference):
    master_schedule.json   every game once, both teams, from the team pages
    ledger.json            per-game scrape status, URL, check history
    missing_boxscores.md   human-readable list of games still missing stats

Usage (see "Terminal Commands README.md" for the full list):
    python3 scrape.py master                     build the master schedule (one-time, ~100 requests)
    python3 scrape.py master --from-typed        build it from the typed-in schedules instead (no requests)
    python3 scrape.py master --resync            refresh it (resumable)
    python3 scrape.py nightly                    the scheduled nightly job: that night's games only
    python3 scrape.py missing                    re-check older games still missing stats (on demand, never automatic)
    python3 scrape.py day 2026-11-14 [--to 2026-11-16]
    python3 scrape.py game 20261114_ab12 | <box score URL> | --team Moorpark --date 2026-11-14
    python3 scrape.py team Moorpark Ventura [--date 2026-11-14]
    python3 scrape.py conference "WSC North" [--date 2026-11-14]
    python3 scrape.py missing [--team ...] [--conference ...] [--include-stale]
    python3 scrape.py status [--team ...] [--conference ...] [--date ...]

Flags for every command: --dry-run --force --max-requests N --no-rebuild --season S
"""

import argparse
import json
import os
import random
import re
import shutil
import ssl
import subprocess
import sys
import time

# Every script this starts reads and writes UTF-8 (on Windows Python's default is cp1252, which can't save the
# leaderboard page's ─ ▲ → characters: a build there once left index.html empty)
os.environ["PYTHONUTF8"] = "1"
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

os.chdir(Path(__file__).resolve().parent)  # all pipeline scripts run from the project root

import box_minutes  # noqa: E402
from ccc_config import CONFERENCES, DEFAULT_SEASON, fix_player_name, get_conference, schedule_dir, season_base_url  # noqa: E402
from generate_team_stats import TEAM_ALIASES  # noqa: E402
from scrape_team import ScheduleParser, parse_boxscore  # noqa: E402

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
SITE = "https://cccmbca.org"
# The daily scoreboard. Box score links are pulled from it by URL pattern, so the
# page layout doesn't matter; if the date parameter is ever not honoured the
# links' dates won't match and the run falls back to team schedule pages.
COMPOSITE_URL = "https://cccmbca.prestosports.com/composite?d={d:%Y-%m-%d}"
BOX_LINK_RE = re.compile(r"(/sports/mbkb/\d{4}-\d{2}/boxscores/(\d{8})_[A-Za-z0-9]+\.xml)")
# Gentle on the site: one page at a time, 25-45s apart, a low cap per run (a night is ~1 scoreboard + ~20 box scores;
# a rerun picks up the rest), and the run stops at the first sign of being refused or rate limited (no retries).
DELAY_RANGE = (25.0, 45.0)    # seconds between requests, randomised
DEFAULT_MAX_REQUESTS = 40

MEMBERS = {t for teams in CONFERENCES.values() for t in teams}

# Ledger statuses
SCHEDULED = "SCHEDULED"      # not played yet / not processed yet
NO_BOX = "NO_BOX"            # played, but no box score link or no stats on it
PARTIAL = "PARTIAL"          # one team's stats missing
COMPLETE = "COMPLETE"        # both teams' stats present
FORFEIT = "FORFEIT"          # forfeit, no stats expected
POSTPONED = "POSTPONED"      # postponed / cancelled
NOT_TRACKED = "NOT_TRACKED"  # TBA opponent or exhibition with no result
STALE = "STALE"              # older ledgers only (games given up on); `missing --include-stale` re-checks them
DONE = {COMPLETE, FORFEIT, NOT_TRACKED}
MISSING = {NO_BOX, PARTIAL}


class Throttled(Exception):
    pass


class BudgetExhausted(Exception):
    pass


# ---------------------------------------------------------------------------
# Polite fetching
# ---------------------------------------------------------------------------
class Fetcher:
    """One request at a time, 5-8s apart, hard request cap, stops on repeated throttling."""

    def __init__(self, max_requests: int, browser: bool = False):
        self.max_requests = max_requests
        self.browser = browser   # read pages through the installed Chrome (the site refuses Python's requests: 403)
        self._page = None
        self.count = 0
        self.throttle_hits = 0
        self._last = 0.0
        self.last = {}           # the last page: how it was read, its HTTP status, size, time (for the night's log)
        # Mirrors scrape_team.fetch: some local Pythons lack a CA bundle.
        self._ctx = ssl.create_default_context()
        self._ctx.check_hostname = False
        self._ctx.verify_mode = ssl.CERT_NONE

    def _wait(self):
        if self._last:
            gap = random.uniform(*DELAY_RANGE) - (time.time() - self._last)
            if gap > 0:
                time.sleep(gap)

    def _throttled(self, why: str):
        self.throttle_hits += 1
        raise Throttled(why)   # stop at the first one: never push through a rate limit

    def get(self, url: str) -> str:
        if not url.startswith("http"):
            url = SITE + url
        while True:
            if self.count >= self.max_requests:
                raise BudgetExhausted(f"{self.max_requests} requests")
            self._wait()
            self.count += 1
            self._last = time.time()
            self.last = {"url": url, "at": datetime.now().strftime("%H:%M:%S"), "via": "browser" if self.browser else "script"}
            if self.browser:
                return self._browser_get(url)
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=30, context=self._ctx) as resp:
                    data = resp.read().decode("utf-8", errors="replace")
                    self.last.update(status=resp.status, bytes=len(data))
                    if resp.status == 202 and not data:
                        self._throttled("202")
                        continue
                    return data
            except urllib.error.HTTPError as e:
                self.last.update(status=e.code)
                if e.code in (429, 459, 503):
                    self._throttled(str(e.code))
                    continue
                if e.code == 403 and self._browser_ok():   # refused: the same page through the browser from now on
                    print("    site refused the script (403) — reading pages through the browser from here on")
                    self.browser = True
                    self.last["via"] = "browser (after a 403)"
                    return self._browser_get(url)
                raise

    def _browser_ok(self) -> bool:
        try:
            import playwright.sync_api  # noqa: F401
            return True
        except ImportError:
            print("    (to read the site through your browser: pip install playwright — no browser download needed,"
                  " it uses the installed Chrome)")
            return False

    def _browser_get(self, url: str) -> str:
        """The page as the browser renders it: a real Chrome (else Edge) window (minimized), one page at a time."""
        if self._page is None:
            import atexit
            from playwright.sync_api import sync_playwright
            self._pw = sync_playwright().start()
            self._br = None
            for channel in ("chrome", "msedge", None):
                try:
                    self._br = self._pw.chromium.launch(channel=channel, headless=False, args=["--start-minimized"]) \
                        if channel else self._pw.chromium.launch(headless=False)
                    break
                except Exception:
                    continue
            if self._br is None:
                self._pw.stop()
                raise urllib.error.URLError("couldn't start Chrome for the site (is Chrome installed?)")
            self._page = self._br.new_page()
            # text only: no images, fonts or video, so each page costs the site as little as possible
            self._page.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font")
                             else r.continue_())
            atexit.register(self.close)
        # the page's own content, not its ads (they keep loading, so "network idle" never comes)
        resp = self._page.goto(url, wait_until="domcontentloaded", timeout=90000)
        try:
            self._page.wait_for_load_state("load", timeout=15000)
        except Exception:
            pass
        self._page.wait_for_timeout(2000)   # the scoreboard's events fill in after load
        self.last.update(status=resp.status if resp is not None else None)
        if resp is not None and resp.status in (403, 429, 459, 503):   # refused or rate limited: stop the run
            raise Throttled(f"browser {resp.status}")
        if resp is not None and resp.status >= 400:
            raise urllib.error.HTTPError(url, resp.status, "browser", None, None)
        html = self._content()
        self.last.update(bytes=len(html))
        if re.search(r"just a moment|checking your browser|access denied|unusual traffic|captcha", html[:20000], re.I):
            raise Throttled("the site showed a bot check")
        return html

    def reread(self, wait_ms: int):
        """The page already open in the browser, read again after waiting (no new request to the site): None
        without a browser page."""
        if not self.browser or self._page is None:
            return None
        self._page.wait_for_timeout(wait_ms)
        return self._content()

    def _content(self) -> str:
        """The open page's HTML. The page can still be changing when it's read (a script reloading it, a late redirect):
        Chrome then refuses ("the page is navigating"). Wait for it to settle and read the same page again, up to 3
        times: no new request to the site. Still changing: stop the run as throttled (a page that keeps reloading
        is often a bot check), so nothing more is fetched tonight."""
        for _ in range(3):
            try:
                return self._page.content()
            except Exception as e:
                if "navigating" not in str(e) and "changing the content" not in str(e):
                    raise
                print("    page still loading when read — waiting, then reading it again (no new request)")
                try:
                    self._page.wait_for_load_state("load", timeout=15000)
                except Exception:
                    pass
                self._page.wait_for_timeout(2500)
        raise Throttled("the page kept changing (navigating) after it loaded")

    def close(self):
        if self._page is not None:
            try:
                self._br.close()
                self._pw.stop()
            except Exception:
                pass
            self._page = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "_", text).lower().strip("_")


def label_to_date(season: str, label: str):
    """'Nov 14' -> date in the right year for the season (Jul-Dec fall, Jan-Jun spring)."""
    fall = int(season.split("-")[0])
    try:
        dt = datetime.strptime(f"{label.strip()} {fall}", "%b %d %Y")
    except ValueError:
        return None
    if dt.month <= 6:
        dt = dt.replace(year=fall + 1)
    return dt.date()


def parse_iso(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def game_row(g: dict) -> dict:
    """Schedule-row dict in the same shape scrape_team.py writes to schedule.json."""
    row = {
        "date": g.get("date", ""),
        "opponent": g.get("opponent", ""),
        "home_away": g.get("home_away", ""),
        "location_tag": g.get("location_tag", ""),
        "result": g.get("result", ""),
        "status": g.get("status", ""),
        "notes": g.get("notes", ""),
        "is_conference": g.get("is_conference", False),
        "boxscore_url": g.get("boxscore_url", ""),
        "video_url": g.get("video_url", ""),
    }
    set_score_fields(row)
    return row


def set_score_fields(row: dict):
    for k in ("win_loss", "team_score", "opponent_score"):
        row.pop(k, None)
    m = re.match(r"([WL]),?\s*(\d+)-(\d+)", row.get("result", ""))
    if m:
        row["win_loss"] = m.group(1)
        row["team_score"] = int(m.group(2))
        row["opponent_score"] = int(m.group(3))


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------
class State:
    def __init__(self, season: str):
        self.season = season
        self.dir = Path("scrape_state") / season
        self.master_path = self.dir / "master_schedule.json"
        self.ledger_path = self.dir / "ledger.json"
        self.missing_path = self.dir / "missing_boxscores.md"
        self.master = self._load(self.master_path, {"season": season, "teams": {}, "games": {}})
        self.ledger = self._load(self.ledger_path, {})
        # A box score link posted before its stats has no team names; an earlier run filed it as "Visitor vs Home"
        # and then skipped the link as already seen. Drop those so the link is read again.
        for key in [k for k, g in self.games.items() if placeholder_names(g.get("names"))]:
            self.games.pop(key, None)
            self.ledger.pop(key, None)

    @staticmethod
    def _load(path, default):
        if path.exists():
            with open(path) as f:
                return json.load(f)
        return default

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        self.master["updated"] = now_iso()
        for path, data in ((self.master_path, self.master), (self.ledger_path, self.ledger)):
            tmp = path.with_suffix(".tmp")
            with open(tmp, "w") as f:
                json.dump(data, f, indent=1, sort_keys=True)
            tmp.replace(path)
        write_missing_report(self)

    @property
    def teams(self) -> dict:
        return self.master["teams"]

    @property
    def games(self) -> dict:
        return self.master["games"]

    def entry(self, key: str) -> dict:
        e = self.ledger.get(key)
        if e is None:
            e = self.ledger[key] = {"status": SCHEDULED, "first_seen": now_iso(), "checks": 0}
        return e


def team_url(state: State, team: str) -> str:
    return f"{season_base_url(state.season)}/schedule?teamId={state.teams[team]['id']}"


def game_date(g: dict) -> date:
    return parse_iso(g["date"])


def members_in(g: dict) -> list:
    """Member teams in a game (whether or not their own page has been read yet)."""
    return [n for n in g["names"] if n in MEMBERS]


def name_strength(label: str, name: str) -> int:
    """How well a box-score team label matches a schedule name.
    3 exact or known alias ('MESA-M'), 2 safe variant ('Pasadena' / 'Pasadena City',
    'Palo Verde College', 'College of the Sequoias'), 1 loose substring ('MIRAMAR'),
    0 no match. 'Southwestern Oregon' is NOT a variant of 'Southwestern'."""
    if not label or not name:
        return 0
    if TEAM_ALIASES.get(label) == name:
        return 3
    a, b = slug(label), slug(name)
    if a == b:
        return 3
    if b.startswith(a + "_") or a in (b + "_college", b + "_cc", b + "_community_college") \
            or a == "college_of_the_" + b or a == "college_of_" + b:
        return 2
    if a in b or b in a:
        return 1
    return 0


def assign(labels: list, names: list):
    """Best one-to-one pairing of a box score's two labels with a game's two names.
    Returns (total strength, {label: name})."""
    labels = [x for x in labels if x]
    if len(labels) != 2 or len(names) != 2:
        return 0, {}
    (l0, l1), (n0, n1) = labels, names
    straight = name_strength(l0, n0) + name_strength(l1, n1)
    crossed = name_strength(l0, n1) + name_strength(l1, n0)
    if straight >= crossed:
        return straight, {l0: n0, l1: n1}
    return crossed, {l0: n1, l1: n0}


def canon_name(state: State, label: str) -> str:
    """Box-score label -> site team name, only when the match is safe."""
    best = max(state.teams, key=lambda t: (name_strength(label, t), -len(t)), default=None)
    return best if best and name_strength(label, best) >= 2 else label


# ---------------------------------------------------------------------------
# Master schedule
# ---------------------------------------------------------------------------
def ensure_team_index(state: State, fetcher: Fetcher):
    """Team name -> id, from the dropdown on the league schedule page (1 request)."""
    if state.teams:
        return
    print("Fetching league schedule page for the team list...")
    parser = ScheduleParser()
    parser.feed(fetcher.get(f"{season_base_url(state.season)}/schedule"))
    if not parser.teams:
        sys.exit("Could not read the team list from the league schedule page.")
    for name, tid in parser.teams.items():
        name = name.strip()
        state.teams[name] = {"id": tid, "conference": get_conference(name), "synced": None}
    print(f"  {len(state.teams)} teams")


# A team page's label for a game that names a tournament, not the opponent: (season, team, date label, page label)
# -> opponent. Santa Monica's page lists its 12/5/2026 game with Cerritos as "Citrus College Classic".
PAGE_OPPONENT_FIXES = {
    ("2026-27", "Santa Monica", "Dec 05", "Citrus College Classic"): "Cerritos",
}


def sync_team(state: State, fetcher: Fetcher, team: str) -> list:
    """Fetch one team's schedule page, merge it into the master schedule, and
    rewrite that team's schedule.json. Returns the keys of the games on the page."""
    url = team_url(state, team)
    print(f"Schedule page: {team}")
    parser = ScheduleParser()
    parser.feed(fetcher.get(url))

    seen = {}
    keys = []
    rows = []
    for raw in parser.games:
        row = game_row(raw)
        fix = PAGE_OPPONENT_FIXES.get((state.season, team, row["date"], row["opponent"].strip()))
        if fix:
            row.update(opponent=fix, home_away="neutral", location_tag="vs")
        rows.append(row)
        d = label_to_date(state.season, row["date"])
        if d is None:
            continue
        opp = row["opponent"].strip() or "TBA"
        pair = "|".join(sorted([slug(team), slug(opp)]))
        n = seen[(d, pair)] = seen.get((d, pair), 0) + 1
        key = f"{d:%Y%m%d}|{pair}|{n}"
        keys.append(key)

        g = state.games.setdefault(key, {"key": key, "date": d.isoformat(), "date_label": row["date"],
                                         "names": [team, opp], "sides": {}})
        g["sides"][team] = {k: row[k] for k in ("opponent", "home_away", "location_tag", "result",
                                                 "status", "notes", "is_conference")}
        if row["boxscore_url"]:
            g["boxscore_url"] = row["boxscore_url"]
        state.entry(key)

    # A played game the page leaves out (12/22/2026: the site's San Diego Miramar page dropped its 12/21 game with
    # Moorpark, so the rewrite erased it): keep its row from the last schedule.json when the result is in and its box
    # score is saved for this team, unless the page lists any game that day (then the page wins).
    old_path = team_dir(state, team) / "schedule.json"
    if old_path.exists():
        page_days = {label_to_date(state.season, r["date"]) for r in rows}
        for old in json.load(open(old_path)).get("games", []):
            d = label_to_date(state.season, old.get("date", ""))
            opp = (old.get("opponent") or "").strip()
            if d is None or d in page_days or not old.get("result") or not opp:
                continue
            if not box_folder(state, team, old["date"], opp).exists():
                continue
            rows.append(old)
            pair = "|".join(sorted([slug(team), slug(opp)]))
            n = seen[(d, pair)] = seen.get((d, pair), 0) + 1
            keys.append(f"{d:%Y%m%d}|{pair}|{n}")
            print(f"  kept {old['date']} vs {opp}: not on {team}'s page, but its box score is saved")
        rows.sort(key=lambda r: label_to_date(state.season, r["date"]) or date.max)

    # Games this team no longer lists (moved / cancelled): drop its side.
    for key, g in list(state.games.items()):
        if team in g["sides"] and key not in keys:
            del g["sides"][team]
            if not g["sides"]:
                del state.games[key]
                if state.ledger.get(key, {}).get("status") not in DONE:
                    state.ledger.pop(key, None)

    state.teams[team]["synced"] = now_iso()
    write_schedule_json(state, team, url, parser, rows)
    return keys


def seed_from_typed(state: State):
    """The master schedule from the typed-in schedules ("<season> Schedule Screenshots/<Conf>/<Team>/schedule.json",
    assemble_schedules.py) when the team pages can't be read: no requests. Teams get no site id, so their pages are
    never fetched; nightly finds box scores on the composite page alone. TBA games and scrimmages are left out."""
    from assemble_schedules import canon, is_scrimmage
    from ccc_config import CONFERENCES, fields_team
    for conf, teams in CONFERENCES.items():
        for team in teams:
            if fields_team(team, state.season):
                state.teams.setdefault(team, {"id": None, "conference": conf, "synced": None})
    n = 0
    for team in sorted(state.teams):
        src = Path(f"{state.season} Schedule Screenshots") / state.teams[team]["conference"] / team / "schedule.json"
        path = team_dir(state, team) / "schedule.json"
        if not path.exists() and src.exists():   # the stats scripts read this copy; results get written into it
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, path)
        if not path.exists():
            continue
        seen = {}
        for row in json.load(open(path)).get("games", []):
            d = label_to_date(state.season, row.get("date", ""))
            raw = (row.get("opponent") or "").strip()
            if d is None or not raw or raw.upper() in ("TBA", "TBD") or is_scrimmage(row["date"]):
                continue
            opp = canon(raw) or raw
            pair = "|".join(sorted([slug(team), slug(opp)]))
            k = seen[(d, pair)] = seen.get((d, pair), 0) + 1
            key = f"{d:%Y%m%d}|{pair}|{k}"
            g = state.games.setdefault(key, {"key": key, "date": d.isoformat(), "date_label": row["date"],
                                             "names": [team, opp], "sides": {}})
            g["sides"][team] = {f: row.get(f, "") for f in ("opponent", "home_away", "location_tag", "result",
                                                             "status", "notes", "is_conference")}
            if row.get("boxscore_url"):
                g["boxscore_url"] = row["boxscore_url"]
            state.entry(key)
            n += 1
        state.teams[team]["synced"] = now_iso()
    print(f"Master schedule from the typed-in schedules: {len(state.games)} games ({n} team rows), no requests")


def sync_typed_rows(state: State):
    """Bring games added to the typed-in schedules ("<season> Schedule Screenshots/...") into the live copies
    ("<season> Teams Schedules/...", which the stats, tracker and reports read). The live copy is made once from the
    typed one (seed_from_typed), so games typed in later never reached it: Miramar's 12/21 game with Moorpark and
    LA Southwest's 11/27 game with Ventura were missing until 12/24/2026. No requests. For each typed game:
    - the live copy has it that day (same opponent): nothing;
    - the live copy has nothing that day and the game's box score is saved for this team: the row is added with
      the box's result and link (then sync_team keeps it even if the site's page leaves it out). A typed game with
      no saved box is left to the site's page, so a cancelled or moved game doesn't come back;
    - the live copy has another name that day (a different team, or a placeholder such as a tournament's name):
      left alone and listed to check (renaming it would split it from its saved box folder and ledger entry)."""
    from assemble_schedules import canon, is_scrimmage
    changed, conflicts, added = 0, [], set()
    for team in sorted(state.teams):
        src = Path(f"{state.season} Schedule Screenshots") / state.teams[team]["conference"] / team / "schedule.json"
        path = team_dir(state, team) / "schedule.json"
        if not src.exists() or not path.exists():
            continue
        live = json.load(open(path))
        rows = live.get("games", [])
        dirty = False
        for t in json.load(open(src)).get("games", []):
            d = label_to_date(state.season, t.get("date", ""))
            opp = (t.get("opponent") or "").strip()
            if d is None or not opp or opp.upper() in ("TBA", "TBD") or is_scrimmage(t["date"]):
                continue
            day = [r for r in rows if label_to_date(state.season, r.get("date", "")) == d]
            co = canon(opp)
            if any((r.get("opponent") or "").strip() == opp or (co and canon(r.get("opponent") or "") == co) for r in day):
                continue
            if not day:
                bdir = box_folder(state, team, t["date"], opp)
                bfile = bdir / f"{bdir.name}.json"
                if not bfile.exists():
                    continue          # not played, or its box isn't saved: the site's page decides (cancelled games stay out)
                score = json.load(open(bfile)).get("score") or {}
                mine = score.get(team)
                theirs = next((v for k, v in score.items() if k != team), None)
                mine, theirs = (int(x) if str(x).isdigit() else None for x in (mine, theirs))
                g = next((g for g in state.games.values() if g["date"] == d.isoformat() and team in g["names"]
                          and any(n != team and (n == opp or canon(n) == co) for n in g["names"])), None)
                if mine is None or theirs is None or mine == theirs or not g or not g.get("boxscore_url"):
                    conflicts.append(f"{team} {t['date']}: typed {opp}, box saved but its score or game is missing")
                    continue
                row = {k: t.get(k, "") for k in ("date", "opponent", "home_away", "location_tag", "status",
                                                 "time", "notes", "video_url")}
                row.update(result=f"{'W' if mine > theirs else 'L'}, {max(mine, theirs)}-{min(mine, theirs)}",
                           status="Final ~", is_conference=bool(t.get("is_conference")),
                           boxscore_url=g["boxscore_url"].replace(SITE, ""), has_boxscore=True)
                set_score_fields(row)
                at = next((i for i, r in enumerate(rows) if (label_to_date(state.season, r.get("date", "")) or date.max) > d), len(rows))
                rows.insert(at, row)
                added.add(team)
                print(f"  {team} {t['date']}: added {opp} {row['result']} (typed-in schedule, box saved)")
            else:
                conflicts.append(f"{team} {t['date']}: typed {opp}, live {', '.join(r.get('opponent', '') for r in day)}")
                continue
            dirty = True
            changed += 1
        if dirty:
            with open(path, "w") as f:
                json.dump(live, f, indent=2)
    if changed or conflicts:
        print(f"Typed-in schedules: {changed} game(s) brought into the live schedules"
              + "".join(f"\n  check: {c}" for c in conflicts))
    return added


def has_tba(state: State, d: date) -> bool:
    """Does any team's schedule have a TBA game (a tournament's later rounds) on date d? Those aren't in the master."""
    for team in state.teams:
        path = team_dir(state, team) / "schedule.json"
        if path.exists():
            for row in json.load(open(path)).get("games", []):
                if (row.get("opponent") or "").strip().upper() in ("TBA", "TBD") and label_to_date(state.season, row.get("date", "")) == d:
                    return True
    return False


def team_dir(state: State, team: str) -> Path:
    conf = state.teams.get(team, {}).get("conference") or get_conference(team)
    return schedule_dir(state.season) / conf / team


def write_schedule_json(state: State, team: str, url: str, parser: ScheduleParser, rows: list):
    """Same layout scrape_team.save_team writes, so the stats scripts are unaffected."""
    d = team_dir(state, team)
    d.mkdir(parents=True, exist_ok=True)
    for row in rows:
        row["has_boxscore"] = bool(row["boxscore_url"]) and box_folder(state, team, row["date"], row["opponent"]).exists()
    data = {
        "team_name": team,
        "team_id": state.teams[team]["id"],
        "url": url,
        "last_updated": now_iso(),
        "records": parser.records,
        "all_teams": parser.teams,
        "games": rows,
    }
    with open(d / "schedule.json", "w") as f:
        json.dump(data, f, indent=2)


def box_folder(state: State, team: str, date_label: str, opponent: str) -> Path:
    d = label_to_date(state.season, date_label)
    name = f"{d:%Y%m%d}_{slug(opponent)}" if d else "unknown"
    return team_dir(state, team) / name


def box_path(state: State, team: str, g: dict) -> Path:
    opp = next((n for n in g["names"] if n != team), g["names"][-1])
    if team in g["sides"]:
        opp = g["sides"][team]["opponent"] or opp
    folder = box_folder(state, team, g["date_label"], opp)
    return folder / f"{folder.name}.json"


def patch_schedules(state: State, g: dict, bs: dict, have_box: bool):
    """Write a game's result and box link into each member team's schedule.json
    without fetching its schedule page (the nightly resync refreshes them fully)."""
    _, pairing = assign([bs.get("visitor"), bs.get("home")], g["names"])
    canon = {name: label for label, name in pairing.items()}
    score = bs.get("score", {})
    for team in members_in(g):
        path = team_dir(state, team) / "schedule.json"
        if not path.exists():
            continue
        opp = next((n for n in g["names"] if n != team), "")
        if team in g["sides"]:
            opp = g["sides"][team]["opponent"] or opp
        with open(path) as f:
            data = json.load(f)
        rows = data.get("games", [])
        if not any(r.get("date") == g["date_label"] and r.get("opponent") == opp for r in rows):
            for r in rows:   # a TBA game (tournament): the box score names the opponent
                if r.get("date") == g["date_label"] and (r.get("opponent") or "").strip().upper() in ("TBA", "TBD"):
                    r["opponent"] = opp
                    break
        for row in rows:
            if row.get("date") != g["date_label"] or row.get("opponent") != opp:
                continue
            mine, theirs = score.get(canon.get(team, "")), score.get(canon.get(opp, ""))
            if mine is not None and theirs is not None and not row.get("result"):
                # the site lists the winner's score first: "L, 73-67"
                row["result"] = f"{'W' if mine > theirs else 'L'}, {max(mine, theirs)}-{min(mine, theirs)}"
            status = row.get("status", "")
            if not status.startswith("Final"):
                flags = re.search(r"[*~#%].*", status)
                row["status"] = "Final" + (" " + flags.group(0) if flags else "")
            row["boxscore_url"] = g.get("boxscore_url", "")
            row["has_boxscore"] = have_box
            set_score_fields(row)
            with open(path, "w") as f:
                json.dump(data, f, indent=2)
            break


# ---------------------------------------------------------------------------
# Box scores
# ---------------------------------------------------------------------------
# Minutes on a team's box: REAL = real minutes (team total 190-275: 200 a game, +25 an overtime); PLACEHOLDER =
# every player listed at 1 minute (or 0), i.e. not tracked; WRONG_TOTAL = real-looking minutes that don't add up
# (a typo, a missing player, an 122-minute line); NONE = no minutes column; BENCH_ZERO = adds up, but a player with
# stats is at 0 (starters listed at 40, the bench at 0): box_minutes.repair replaces those with the play-by-play's
# minutes when the game has one (then PBP, counted as real).
REAL_MIN_RANGE = (190, 275)


def minutes_quality(players: list) -> dict:
    mins = []
    for p in players or []:
        m = str((p.get("stats") or {}).get("MIN") or "").strip()
        if m in ("", "-", "--"):
            continue
        try:
            mins.append(float(m.split(":")[0]))
        except ValueError:
            pass
    if not mins:
        return {"minutes": "NONE", "total": 0}
    total = round(sum(mins))
    if max(mins) <= 1 or box_minutes.even_split(mins):
        return {"minutes": "PLACEHOLDER", "total": total}
    lo, hi = REAL_MIN_RANGE
    if lo <= total <= hi and box_minutes.bench_zero(players):
        return {"minutes": "BENCH_ZERO", "total": total}
    return {"minutes": "REAL" if lo <= total <= hi else "WRONG_TOTAL", "total": total}


def page_facts(page: str, bs: dict) -> str:
    """What a box score page held, in one line for the night's log: enough to tell a page served without its stats
    from one we failed to read."""
    page = page or ""
    m = re.search(r"<title>(.*?)</title>", page, re.S | re.I)
    title = re.sub(r"\s+", " ", m.group(1)).strip()[:90] if m else None
    flags = [w for w in ("not available", "no statistics", "coming soon", "in progress", "live stats", "postponed",
                         "cancel", "forfeit") if w in page.lower()]
    tables = len(re.findall(r'class="[^"]*stats-box[^"]*"', page))
    rows = {n: len(p or []) for n, p in (bs.get("teams") or {}).items()}
    parts = [f"{len(page)} bytes",
             f'title "{title}"' if title else "no <title>",
             "og:title " + ("found" if 'og:title" content=' in page else "MISSING"),
             f"teams {bs.get('visitor')} / {bs.get('home')}",
             f"final score {bs.get('score') or 'none'}",
             f"stats-box tables {tables}",
             "player rows " + (", ".join(f"{n} {c}" for n, c in rows.items()) if rows else "none"),
             "STARTERS " + ("yes" if "STARTERS" in page else "no")]
    if flags:
        parts.append("page says: " + ", ".join(flags))
    return "; ".join(parts)


def side_posted(bs: dict, name: str):
    """(posted, player points or None) for one side of a parsed box score: has the site posted that team's stats?"""
    teams, score = bs.get("teams") or {}, bs.get("score") or {}
    players = teams.get(name) or []
    if name in (bs.get("hand_entered") or {}) and players:   # typed in by hand for good (our own charting): posted
        return True, None
    if name in (bs.get("provisional") or {}):                 # filled in from Synergy until the site posts it: missing
        return False, None
    pts = 0
    for p in players:
        try:
            pts += int(p["stats"].get("PTS") or 0)
        except (ValueError, TypeError):
            pass
    # A side with every stat 0 for every player (minutes aside) didn't post its stats, whatever the score line says
    blank = all(str(v).strip() in ("", "0", "0-0", "-", "--") for p in players
                for k, v in (p.get("stats") or {}).items() if k != "MIN")
    # or whose players' points come to under half its score line: a stuck live-stats feed (11/6 Monterey Peninsula:
    # 13 players, one with 6 points on "2-0" shooting, against its 73) didn't post either
    if not players or blank or (pts == 0 and (score.get(name) or 0) > 0) or pts < (score.get(name) or 0) / 2:
        return False, pts
    return True, pts


# Log colors for each side of a box score: green = already saved, orange = picked up this run, red = still missing.
# Plain text when the output isn't a terminal (a log file) or NO_COLOR is set.
_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
if _COLOR and os.name == "nt":
    os.system("")   # turns on ANSI colors in the Windows console
_SIDE_COLOR = {"have": "\033[32m", "new": "\033[38;5;208m", "missing": "\033[31m"}


def side_tag(name: str, kind: str) -> str:
    """A team name in its side's color (kind: have / new / missing); without colors, a word after it."""
    if _COLOR:
        return f"{_SIDE_COLOR[kind]}{name}\033[0m"
    return name + {"have": " [had]", "new": " [new]", "missing": " [missing]"}[kind]


def saved_sides(state, g: dict) -> set:
    """The sides already posted in the box score saved on disk for this game (any member team's copy)."""
    for t in members_in(g):
        if t not in state.teams:
            continue
        try:
            old = json.load(open(box_path(state, t, g)))
        except (OSError, ValueError):
            continue
        return {n for n in (old.get("visitor"), old.get("home")) if n and side_posted(old, n)[0]}
    return set()


def classify_box(bs: dict, g: dict):
    """(status, reason, note) for a parsed box score. Also marks each side's minutes (bs["minutes_quality"],
    saved with the box score and copied to the ledger entry)."""
    bs["minutes_quality"] = {name: minutes_quality((bs.get("teams") or {}).get(name))
                             for name in (bs.get("visitor"), bs.get("home")) if (bs.get("teams") or {}).get(name)}
    score = bs.get("score", {})
    present, missing, notes = [], [], []
    for name in (bs.get("visitor"), bs.get("home")):
        posted, pts = side_posted(bs, name)
        if not posted:
            missing.append(name)
        else:
            present.append(name)
            if pts is not None and score.get(name) is not None and pts != score[name]:
                notes.append(f"{name} player points {pts} vs score {score[name]}")
    note = "; ".join(notes)
    if not present:
        return NO_BOX, "box score page has no stats yet", note
    if not missing:
        return COMPLETE, "", note
    # A non-member opponent's missing stats are unlikely ever to be posted.
    if all(not is_member_label(m, bs, g) for m in missing):
        return COMPLETE, "", "; ".join(filter(None, [note, f"non-member side missing: {', '.join(missing)}"]))
    return PARTIAL, f"only {', '.join(present)} posted stats; missing {', '.join(missing)}", note


def box_result_line(bs: dict, status: str, reason: str, before: set = None) -> str:
    """The log line under "Box score:": the teams and score, full or partial (and who is missing), and each side's
    minutes, each team in its color (side_tag) when `before` (the sides already saved) is given. Printing only:
    nothing here reads the site."""
    v, h, sc = bs.get("visitor") or "?", bs.get("home") or "?", bs.get("score") or {}
    pts = lambda t: f" {sc[t]}" if sc.get(t) is not None else ""
    if before is not None:
        kind = lambda t: "have" if t in before else "new" if side_posted(bs, t)[0] else "missing"
        return (f"    {side_tag(v + pts(v), kind(v))} at {side_tag(h + pts(h), kind(h))}: "
                + box_result_line(bs, status, reason).split(": ", 1)[1])
    if status == COMPLETE:
        res = "FULL"
    elif status == PARTIAL:
        res = "PARTIAL — " + (reason.split("; ")[-1] if reason else "a side is missing")
    else:
        res = f"NO STATS — {reason}" if reason else "NO STATS"
    mq = bs.get("minutes_quality") or {}
    mins = ", ".join(f"{t} {str((mq.get(t) or {}).get('minutes', '?')).lower().replace('_', ' ')}" for t in (v, h) if t in mq)
    return f"    {v}{pts(v)} at {h}{pts(h)}: {res}" + (f" (minutes: {mins})" if mins and status != NO_BOX else "")


def is_member_label(box_name: str, bs: dict, g: dict) -> bool:
    """Is this box-score team one of the game's member teams?"""
    _, pairing = assign([bs.get("visitor"), bs.get("home")], g["names"])
    return pairing.get(box_name, box_name) in MEMBERS or box_name not in pairing


def box_from_disk(state: State, g: dict):
    """A box score already saved by an earlier run or scrape_team.py, if any."""
    for team in members_in(g):
        p = box_path(state, team, g)
        if p.exists():
            try:
                with open(p) as f:
                    return json.load(f)
            except (OSError, json.JSONDecodeError):
                pass
    return None


def parse_box(page: str) -> dict:
    """The box score, plus its play-by-play (on the same page: no extra request) under "_plays" for save_box."""
    bs = parse_boxscore(page)
    try:
        import play_by_play
        plays = play_by_play.parse(page, bs.get("visitor"), bs.get("home"))
        periods = play_by_play.parse_periods(page)   # the half (and overtime) box scores, same page
        if plays or periods:
            bs["_plays"] = plays or {"visitor": bs.get("visitor"), "home": bs.get("home")}
            if periods:
                bs["_plays"]["periods"] = periods
    except Exception as err:
        print(f"    play-by-play not read ({err})")
    return bs


_NICK = re.compile(r"\s*\([^)]*\)")


def drop_nicknames(box: dict, plays: dict = None):
    """Player names without a nickname in parentheses ("#2 Roderick (Quick) Johnson" -> "#2 Roderick Johnson",
    "JOHNSON,RODERICK (QUICK)" -> "JOHNSON,RODERICK"): in the box score, its period box scores and its plays.
    Names the site spells wrong are fixed here too (ccc_config.PLAYER_NAME_FIXES)."""
    nick = lambda n: fix_player_name(_NICK.sub("", n).strip()) if isinstance(n, str) else n
    for ps in list((box.get("teams") or {}).values()) + [p for per in ((plays or {}).get("periods") or {}).values()
                                                          for p in per.values()]:
        for p in ps or []:
            p["name"] = nick(p.get("name"))
    for p in (plays or {}).get("plays") or []:
        p[3] = nick(p[3])


def keep_provisional(p, box):
    """A side saved from Synergy's box (box["provisional"][team]) stays until the site posts that side: a new box whose
    side is still empty keeps the Synergy rows; one with real stats replaces them."""
    try:
        old = json.load(open(p))
    except (OSError, ValueError):
        return
    for team, src in (old.get("hand_entered") or {}).items():   # typed in for good: kept unless the site posts that side
        rows = (box.get("teams") or {}).get(team) or []
        if not rows or all(str(v).strip() in ("", "0", "0-0", "-", "--") for r in rows for k, v in (r.get("stats") or {}).items() if k != "MIN"):
            box.setdefault("teams", {})[team] = old["teams"][team]
            box.setdefault("hand_entered", {})[team] = src
    for team, src in (old.get("provisional") or {}).items():
        rows = (box.get("teams") or {}).get(team) or []
        blank = all(str(v).strip() in ("", "0", "0-0", "-", "--") for r in rows for k, v in (r.get("stats") or {}).items() if k != "MIN")
        if not rows or blank:
            box.setdefault("teams", {})[team] = old["teams"][team]
            box.setdefault("provisional", {})[team] = src
        else:
            print(f"    {team}: the site's box score replaces the Synergy box")
    # Minutes put in by hand (box["min_source"][team], e.g. Synergy's) stay while the site's minutes for that side
    # still don't add up (under 150: placeholders like 1 for everyone); real site minutes replace them.
    for team, src in (old.get("min_source") or {}).items():
        rows = (box.get("teams") or {}).get(team) or []
        def _m(r):
            try:
                return float(str((r.get("stats") or {}).get("MIN") or 0).split(":")[0])
            except ValueError:
                return 0.0
        if rows and sum(_m(r) for r in rows) >= 150:
            print(f"    {team}: the site's minutes replace the hand-entered ones")
            continue
        mins = {r["name"]: (r.get("stats") or {}).get("MIN") for r in (old.get("teams") or {}).get(team) or []}
        for r in rows:
            if r.get("name") in mins:
                r.setdefault("stats", {})["MIN"] = mins[r["name"]]
        if (old.get("minutes_quality") or {}).get(team):
            box.setdefault("minutes_quality", {})[team] = old["minutes_quality"][team]
        box.setdefault("min_source", {})[team] = src


def save_box(state: State, g: dict, bs: dict) -> list:
    """The box score in each member team's folder; its play-by-play (once per game) in "<season> Play by Play/"
    (its own folder: the box score readers take every .json in the team folders)."""
    saved = []
    plays = bs.pop("_plays", None)
    box = bs
    drop_nicknames(box, plays)
    try:   # starters at 40 / bench at 0: real minutes from this game's play-by-play
        for t in box_minutes.repair(box, plays):
            print(f"    {t}: box score minutes had the bench at 0 — minutes taken from the play-by-play")
    except Exception as err:
        print(f"    minutes not repaired ({err})")
    if plays:
        d = date.fromisoformat(g["date"])
        pdir = Path(f"{state.season} Play by Play")
        pdir.mkdir(exist_ok=True)
        with open(pdir / f"{d:%Y%m%d}_{slug(box.get('visitor') or g['names'][0])}_at_{slug(box.get('home') or g['names'][-1])}.json", "w") as f:
            json.dump(plays, f, separators=(",", ":"))
    for team in members_in(g):
        if team not in state.teams:
            continue
        p = box_path(state, team, g)
        p.parent.mkdir(parents=True, exist_ok=True)
        keep_provisional(p, box)
        with open(p, "w") as f:
            json.dump(box, f, indent=2)
        saved.append(team)
    return saved


def offline_status(g: dict):
    """Status for a past game with no box score link, from its schedule rows."""
    sides = list(g["sides"].values())
    text = " ".join(f"{s['status']} {s['result']} {s['notes']}" for s in sides).lower()
    result = any(s["result"] for s in sides)
    final = any(s["status"].lower().startswith("final") for s in sides)
    if "forfeit" in text:
        return FORFEIT, "forfeit"
    if re.search(r"postpon|cancel|\bppd\b", text):
        return POSTPONED, "postponed or cancelled"
    if not result and (any(n.upper() in ("TBA", "TBD") for n in g["names"])
                       or "do not count" in text):
        return NOT_TRACKED, "TBA opponent / exhibition with no result"
    if result or final:
        return NO_BOX, "result posted but no box score link"
    return NO_BOX, "no result or box score posted"


# ---------------------------------------------------------------------------
# Processing
# ---------------------------------------------------------------------------
class Run:
    def __init__(self, state: State, fetcher: Fetcher, args):
        self.state = state
        self.fetcher = fetcher
        self.force = args.force
        self.dry = args.dry_run
        self.touched = set()     # teams whose box scores changed -> rebuild stats
        self.synced = set()      # team pages fetched this run
        self.box_cache = {}      # box url -> parsed box (fetched while matching composite links)
        self.composites = {}     # date -> list of box urls, or None if unusable
        self.skip_fresh = False  # plain `missing`: days ordered by day_order (read today -> last)
        self.processed = set()   # game keys already handled this run
        self.log = []
        self.events = []         # the night's log (scrape_state/<season>/logs/): pages read and why a game failed
        self.facts = {}          # box url -> what the page held, the reads, the retries
        self.retried = set()

    def read_box(self, url: str) -> dict:
        """A box score page, parsed. One that comes back without its teams or players is kept as served (on this PC
        only: scrape_state/<season>/unreadable/, not pushed), to see later whether the stats weren't up yet or the site
        sent something else."""
        page = self.fetcher.get(url)
        bs = parse_box(page)
        how = dict(self.fetcher.last)
        reads = [f"{how.get('at', '?')} via {how.get('via', '?')}, HTTP {how.get('status', '?')}"]
        # No stats on it: the same page, read again in the browser a few seconds later (no new request): its
        # tables may not have filled in yet when it was first read
        for wait in (4000, 8000):
            if any((bs.get("teams") or {}).values()):
                break
            again = self.fetcher.reread(wait)
            if again is None:
                break
            page, bs = again, parse_box(again)
            reads.append(f"read again after {wait // 1000}s more on the same page: "
                         + ("stats there now" if any((bs.get("teams") or {}).values()) else "still no stats"))
        self.facts[url] = {"reads": reads, "page": page_facts(page, bs)}
        if not any((bs.get("teams") or {}).values()) or placeholder_names([bs.get("visitor"), bs.get("home")]):
            keep = self.state.dir / "unreadable"
            keep.mkdir(parents=True, exist_ok=True)
            name = f"{url.rstrip('/').split('/')[-1].replace('.xml', '')}_{datetime.now():%Y%m%d_%H%M%S}.html"
            (keep / name).write_text(page, encoding="utf-8")
            self.facts[url]["kept"] = str(keep / name)
            print(f"    page had no box score on it (kept as {keep / name})")
        return bs

    def composite(self, d: date):
        """Box score links posted for one day, from the composite page (1 request).
        None when the page can't be trusted for that date (fall back to team pages)."""
        if d in self.composites:
            return self.composites[d]
        url = COMPOSITE_URL.format(d=d)
        if self.dry:
            print(f"  would fetch composite: {url}")
            self.composites[d] = []
            return []
        print(f"Composite: {d}")
        try:
            html = self.fetcher.get(url)
            # when each day's page was last read (day_order's running tab), kept with the master schedule
            self.state.master.setdefault("composites_read", {})[d.isoformat()] = now_iso()
        except (urllib.error.HTTPError, urllib.error.URLError) as err:   # blocked / down: those games stay missing
            self.events.append(f"Composite {d}: REFUSED ({err}) — that night's games without a box score stay missing")
            print(f"    composite page refused ({err}) — no box scores from it this run; "
                  f"send screenshots or rerun later (`scrape.py missing`)")
            self.composites[d] = []
            return []
        links = sorted({m.group(1) for m in BOX_LINK_RE.finditer(html)
                        if f"/{self.state.season}/" in m.group(1)})
        # Box IDs start with the game date (a few are a day early), so a page
        # mostly made of other dates means the date parameter wasn't honoured.
        dated = [u for u in links if BOX_LINK_RE.search(u).group(2) == f"{d:%Y%m%d}"]
        if links and len(dated) * 2 < len(links):
            print(f"    composite didn't show {d} (links are for other dates) — using team pages")
            self.composites[d] = None
        else:
            self.composites[d] = links
        self.events.append(f"Composite {d}: {len(links)} box score links ({len(dated)} dated {d}) — "
                           f"{self.fetcher.last.get('at', '?')} via {self.fetcher.last.get('via', '?')}"
                           + (" — not that date's page: team pages used" if self.composites[d] is None else ""))
        return self.composites[d]

    def composite_read(self, d: date) -> str:
        """When this day's composite page was last read ("" if never), from the running tab in the master schedule."""
        return (self.state.master.get("composites_read") or {}).get(d.isoformat()) or ""

    def day_order(self, d: date):
        """A plain `missing` run's order for the days to read: days not read yet today first (the last RECENT_DAYS
        newest first, then older days least recently read, so they come round in turn), then the days already read
        today, least recently first: back-to-back runs move on to the days not read yet. A new calendar day resets it."""
        read = self.composite_read(d)
        today_read = read[:10] == date.today().isoformat()
        recent = (date.today() - d).days <= RECENT_DAYS
        return (today_read, read if today_read else "", not recent, -d.toordinal() if recent else 0, read, -d.toordinal())

    def attach_links(self, d: date, links: list):
        """Match each new box score link to its game in the master schedule."""
        known = {g.get("boxscore_url") for g in self.state.games.values()}
        added = []
        for url in links:
            if url in known:
                continue
            print(f"  Box score: {url}")
            try:
                bs = self.read_box(url)
            except urllib.error.HTTPError as e:
                print(f"    {e.code} — skipped")
                continue
            if placeholder_names([bs.get("visitor"), bs.get("home")]):
                print("    no teams on the page yet (stats not posted) — read again next run")
                fx = self.facts.get(url) or {}
                self.events.append(f"New link {url}: no teams on the page yet — read again next run"
                                   + "".join(f"\n    {r}" for r in fx.get("reads", []))
                                   + (f"\n    page: {fx['page']}" if fx.get("page") else ""))
                continue
            self.box_cache[url] = bs
            g = match_game(self.state, d, bs)
            if g is None:
                if BOX_LINK_RE.search(url).group(2) != f"{d:%Y%m%d}":
                    print(f"    no {d} game matches {bs.get('visitor')} vs {bs.get('home')} — skipped")
                    continue
                g = new_game(self.state, d, bs)
                print(f"    not in master schedule — added {' vs '.join(g['names'])}")
            g["boxscore_url"] = url
            added.append(g["key"])
            self.process_game(g["key"])   # save now, so a stop mid-run loses nothing
        return added

    def sync(self, team: str):
        if team in self.synced:
            return
        if not self.state.teams.get(team, {}).get("id"):   # master built from the typed-in schedules: no page to read
            print(f"  no schedule page for {team} (typed-in schedule) — box scores come from the composite page")
            self.synced.add(team)
            return
        if self.dry:
            print(f"  would fetch schedule page: {team}")
            self.synced.add(team)
            return
        sync_team(self.state, self.fetcher, team)
        self.synced.add(team)

    def pages_for(self, keys: list) -> list:
        """Fewest team pages that cover the games still needing a box score link."""
        need = {}
        for k in keys:
            g = self.state.games.get(k)
            if not g or (g.get("boxscore_url") and not self.force):
                continue
            cands = [t for t in members_in(g) if t in self.state.teams]
            if cands and not any(t in self.synced for t in cands):
                need[k] = set(cands)
        pages = []
        while need:
            counts = {}
            for cands in need.values():
                for t in cands:
                    counts[t] = counts.get(t, 0) + 1
            best = max(sorted(counts), key=lambda t: counts[t])
            pages.append(best)
            need = {k: c for k, c in need.items() if best not in c}
        return pages

    def process(self, keys: list, discover: bool = True, days=()):
        """Bring each game up to date: find its box link (fewest team pages), then
        fetch the box once and save it for both teams. days: dates whose composite page is read even with no
        master game missing a link (the nightly's night: its TBA games aren't in the master until a box posts)."""
        today = date.today()
        keys = [k for k in keys if k in self.state.games and game_date(self.state.games[k]) <= today]
        if not self.force:
            for k in keys:   # box scores already on disk (typed in from screenshots) first: those games need no request
                bs = box_from_disk(self.state, self.state.games[k])
                if bs is not None and classify_box(bs, self.state.games[k])[0] == COMPLETE:
                    self.process_game(k)
            keys = [k for k in keys if self.state.entry(k)["status"] not in DONE]
        # a forced night (the nightly's) is skipped too once every game on it is in and it has no TBA games
        days = {d for d in days if d <= today and (any(self.state.games[k]["date"] == d.isoformat() for k in keys)
                                                   or has_tba(self.state, d))}
        if discover:
            fallback = []
            # newest day first (a plain `missing` run: day_order), so the request cap ends a run before the oldest days
            # rather than before this week's (12/20/2026: back-to-back runs each started at 11/17)
            def unlinked(d):   # a day with a game still without its box score link (or a forced night)
                return d in days or any(not self.state.games[k].get("boxscore_url") for k in keys
                                        if self.state.games[k]["date"] == d.isoformat())
            todo = [d for d in {game_date(self.state.games[k]) for k in keys} | days if unlinked(d)]
            order = sorted(todo, key=self.day_order) if self.skip_fresh else sorted(todo, reverse=True)
            # a page read in the last REST_HOURS isn't read again (12/20/2026: a third run in two hours spent all 40
            # requests re-reading pages read an hour before, 97 -> 96 missing)
            rest = [d for d in order if self.skip_fresh and rested(self.composite_read(d))]
            if rest:
                order = [d for d in order if d not in rest]
                print(f"  {len(rest)} day(s) read in the last {REST_HOURS} hours wait for a later run: "
                      + ", ".join(f"{d:%m/%d}" for d in sorted(rest)))
            low = [d for d in order if self.skip_fresh and self.composite_read(d)[:10] == date.today().isoformat()]
            if low:
                print(f"  {len(low)} day(s) already read today go last: " + ", ".join(f"{d:%m/%d}" for d in sorted(low)))
            for d in order:
                day = [k for k in keys if self.state.games[k]["date"] == d.isoformat()]
                links = self.composite(d)
                if links is None:
                    fallback += day
                elif not self.dry:
                    keys += [k for k in self.attach_links(d, links) if k not in keys]
            for team in self.pages_for(fallback):
                self.sync(team)
        held = []
        for k in keys:
            if k in self.state.games:
                if (self.skip_fresh and k not in self.processed and self.state.games[k].get("boxscore_url")
                        and rested(self.state.entry(k).get("last_checked"))):
                    held.append(k)   # its box score page was read in the last REST_HOURS: unchanged, most likely
                    continue
                self.process_game(k)
        if held:
            print(f"  {len(held)} box score(s) read in the last {REST_HOURS} hours wait for a later run")
        # A box score page that came back without stats is fetched once more at the end of the run (a minute or more
        # later): the site can serve a copy from before the stats were posted
        again = [k for k in keys if k in self.state.games and k not in self.retried and k not in held and self.state.games[k].get("boxscore_url")
                 and self.state.entry(k)["status"] == NO_BOX and "no stats" in self.state.entry(k).get("reason", "")]
        if again and not self.dry:
            self.retried.update(again)
            time.sleep(60)
            print(f"  {len(again)} box score page(s) had no stats: reading them once more")
            for k in again:
                self.processed.discard(k)
                self.process_game(k, retry=True)

    def process_game(self, key: str, retry: bool = False):
        if key in self.processed:
            return
        self.processed.add(key)
        g = self.state.games[key]
        e = self.state.entry(key)
        url = g.get("boxscore_url", "")
        label = f"{g['date']} {' vs '.join(g['names'])}"
        # A box score already on disk (typed in from screenshots, or an earlier run) counts, link or no link: the
        # game is done and never fetched; the first time it's seen its teams' stats rebuild.
        bs = None if self.force else box_from_disk(self.state, g)
        if bs is not None and classify_box(bs, g)[0] == COMPLETE:
            if not self.dry:
                if e.get("status") not in DONE:
                    self.touched.update(t for t in members_in(g) if t in self.state.teams)
                    patch_schedules(self.state, g, bs, True)
                status, reason, note = classify_box(bs, g)
                saved = [t for t in members_in(g) if t in self.state.teams and not box_path(self.state, t, g).exists()]
                if saved:   # copy to a team folder that doesn't have it yet
                    save_box(self.state, g, bs)
                    self.touched.update(saved)
                self.record(e, g, status, reason, note, checked=False)
                e["minutes"] = bs.get("minutes_quality", {})
            return
        if not url:
            status, reason = offline_status(g)
            if self.dry:
                print(f"  {label}: no box score link known ({reason})")
                return
            self.events.append(f"{label}: {status} — {reason} (no box score link on the night's page)")
            self.record(e, g, status, reason, "")
            return

        if self.dry:
            print(f"  would fetch box score: {label}  {url}")
            return
        bs = self.box_cache.pop(url, None)
        if bs is None:
            print(f"  Box score: {label}")
            try:
                bs = self.read_box(url)
            except urllib.error.HTTPError as err:
                self.events.append(f"{label}: NO_BOX — box score link returned {err.code}\n    {url}")
                self.record(e, g, NO_BOX, f"box score link returned {err.code}", "")
                return
        before = saved_sides(self.state, g)   # before this run's copy replaces it
        status, reason, note = classify_box(bs, g)
        print(box_result_line(bs, status, reason, before))
        fx = self.facts.get(url) or {}
        self.events.append(f"{label}: {status}{' — ' + reason if reason else ''}{' (second try at the end of the run)' if retry else ''}"
                           + (f"\n    {SITE + url if not url.startswith('http') else url}"
                              + "".join(f"\n    {r}" for r in fx.get("reads", []))
                              + (f"\n    page: {fx['page']}" if fx.get("page") else "")
                              + (f"\n    page kept on the PC: {fx['kept']}" if fx.get("kept") else "")
                              if status != COMPLETE or retry or len(fx.get("reads", [])) > 1 else ""))
        if status != NO_BOX:
            self.touched.update(save_box(self.state, g, bs))
        self.record(e, g, status, reason, note)
        e["minutes"] = bs.get("minutes_quality", {})
        patch_schedules(self.state, g, bs, status != NO_BOX)

    def record(self, e, g, status, reason, note, checked=True):
        old = e["status"]
        e["status"] = status
        e["reason"] = reason
        e["note"] = note
        e["boxscore_url"] = SITE + g["boxscore_url"] if g.get("boxscore_url") else ""
        e["source_url"] = [team_url(self.state, t) for t in members_in(g) if t in self.state.teams]
        if checked:
            e["checks"] = e.get("checks", 0) + 1
            e["last_checked"] = now_iso()
        if status == COMPLETE and old in MISSING | {STALE}:
            e["resolved"] = now_iso()
        if old != status:
            self.log.append(f"{g['date']} {' vs '.join(g['names'])}: {old} -> {status}")


def match_game(state: State, d: date, bs: dict):
    """The master-schedule game on date d between the box score's two teams:
    best match on BOTH names, preferring a game still without a link (the second
    game of a doubleheader)."""
    labels = [bs.get("visitor"), bs.get("home")]
    best, best_score = None, (2, 0)   # need more than one loose match
    for k in sorted(state.games):
        g = state.games[k]
        if g["date"] != d.isoformat():
            continue
        total, _ = assign(labels, g["names"])
        score = (total, 0 if g.get("boxscore_url") else 1)
        if score > best_score:
            best, best_score = g, score
    return best


def placeholder_names(names) -> bool:
    """A box score page without its teams yet: the labels are missing or just "Visitor" / "Home"."""
    names = [(n or "").strip().lower() for n in (names or [])]
    return len(names) < 2 or any(n in ("", "visitor", "home", "visitors") for n in names)


def new_game(state: State, d: date, bs: dict) -> dict:
    names = [canon_name(state, n) for n in (bs.get("visitor"), bs.get("home"))]
    pair = "|".join(sorted(slug(n) for n in names))
    n = 1
    while f"{d:%Y%m%d}|{pair}|{n}" in state.games:
        n += 1
    key = f"{d:%Y%m%d}|{pair}|{n}"
    g = state.games[key] = {"key": key, "date": d.isoformat(), "date_label": f"{d:%b} {d.day:02d}",
                            "names": names, "sides": {}}
    state.entry(key)
    return g


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------
def resolve_teams(state: State, names: list) -> list:
    pool = sorted(state.teams) or sorted(MEMBERS)
    out = []
    for q in names:
        exact = [t for t in pool if t.lower() == q.lower()]
        hits = exact or [t for t in pool if q.lower() in t.lower()]
        if not hits:
            sys.exit(f"No team matches '{q}'. Try: python3 scrape.py status")
        if len(hits) > 1:
            sys.exit(f"'{q}' matches several teams: {', '.join(hits)} — be more specific.")
        out.append(hits[0])
    return out


def resolve_conferences(names: list) -> list:
    teams = []
    for q in names:
        hits = [c for c in CONFERENCES if c.lower() == q.lower()] or \
               [c for c in CONFERENCES if q.lower() in c.lower()]
        if len(hits) != 1:
            sys.exit(f"Conference '{q}' not found. Options: {', '.join(CONFERENCES)}")
        teams += CONFERENCES[hits[0]]
    return teams


def date_range(args):
    if not getattr(args, "date", None):
        return None, None
    start = parse_iso(args.date)
    end = parse_iso(args.to) if getattr(args, "to", None) else start
    return start, end


def select_games(state: State, teams=None, start=None, end=None) -> list:
    out = []
    for k, g in state.games.items():
        if teams is not None and not set(g["names"]) & set(teams):
            continue
        d = game_date(g)
        if start and d < start or end and d > end:
            continue
        out.append(k)
    return sorted(out)


def require_master(state: State):
    if not state.games:
        sys.exit("No master schedule yet. Run:  python3 scrape.py master")


def default_night() -> date:
    """The 'end of day' being scraped: today after 6 PM, otherwise yesterday."""
    now = datetime.now()
    return now.date() if now.hour >= 18 else now.date() - timedelta(days=1)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def cmd_master(run: Run, args):
    state = run.state
    if args.from_typed:
        return seed_from_typed(state)
    ensure_team_index(state, run.fetcher)
    teams = sorted(state.teams)
    if args.team or args.conference:
        teams = sorted(set(resolve_teams(state, args.team or [])) | set(resolve_conferences(args.conference or [])))
    if args.resync:
        cutoff = datetime.now() - timedelta(hours=24)   # rerun after a stop resumes where it left off
        teams = [t for t in teams if not state.teams[t]["synced"]
                 or datetime.fromisoformat(state.teams[t]["synced"]) < cutoff]
    else:
        teams = [t for t in teams if not state.teams[t]["synced"]]
    print(f"{len(teams)} team schedule pages to fetch (~{len(teams) * 6.5 / 60:.0f} min)")
    for t in teams:
        run.sync(t)
    # Games already on disk from scrape_team.py count as complete without a request.
    if not run.dry:
        for k, g in state.games.items():
            e = state.entry(k)
            if e["status"] == SCHEDULED and g.get("boxscore_url"):
                bs = box_from_disk(state, g)
                if bs is not None:
                    status, reason, note = classify_box(bs, g)
                    run.record(e, g, status, reason, note, checked=False)
                    e["minutes"] = bs.get("minutes_quality", {})


def cmd_nightly(run: Run, args):
    state = run.state
    require_master(state)
    night = parse_iso(args.date) if args.date else default_night()
    print(f"Nightly scrape for {night}")
    # Only that night's games: no automatic re-checks of older missing box scores and no team-page refreshes.
    # Older games missing stats are re-checked on demand with `scrape.py missing` (see `scrape.py status`).
    tonight = [k for k in select_games(state, start=night, end=night)]
    print(f"  {len(tonight)} games on {night} (older missing box scores: `scrape.py missing`)")
    # Box scores often go up after the run (late games): the night before's still-missing games are looked for again
    # on its composite page (one more page, only when that night left some)
    prev = night - timedelta(days=1)
    late = [k for k in select_games(state, start=prev, end=prev) if state.entry(k)["status"] in MISSING]
    if late:
        print(f"  {len(late)} games from {prev} still missing a box score: checking {prev}'s page again")
    run.process(sorted(tonight + late), days=(night, prev) if late else (night,))   # the night's composite always: TBA games turn up there


def cmd_day(run: Run, args):
    require_master(run.state)
    start, end = date_range(args)
    keys = select_games(run.state, start=start, end=end)
    print(f"{len(keys)} games {start}" + (f" to {end}" if end != start else ""))
    run.process(keys)


def cmd_game(run: Run, args):
    state = run.state
    if args.id:
        gid = args.id.rstrip("/").split("/")[-1].replace(".xml", "")
        keys = [k for k, g in state.games.items() if gid in g.get("boxscore_url", "")]
        if not keys:
            return game_from_url(run, args.id, gid)
    else:
        if not (args.team and args.date):
            sys.exit("Give a game ID / box score URL, or --team and --date.")
        team = resolve_teams(state, args.team)[0]
        d = parse_iso(args.date)
        keys = select_games(state, teams=[team], start=d, end=d)
        if not keys:
            ensure_team_index(state, run.fetcher)
            run.sync(team)
            keys = select_games(state, teams=[team], start=d, end=d)
        if not keys:
            sys.exit(f"No {team} game on {d} in the schedule.")
    run.force = True if args.force else run.force
    run.process(keys)


def game_from_url(run: Run, raw: str, gid: str):
    """A box score not yet linked in the master schedule: fetch it, match it to
    its game (or add one), and save it."""
    state = run.state
    m = re.match(r"(\d{8})_", gid)
    if not m:
        sys.exit(f"Not a box score ID or URL: {raw}")
    url = f"/sports/mbkb/{state.season}/boxscores/{gid}.xml"
    try:
        d = datetime.strptime(m.group(1), "%Y%m%d").date()
    except ValueError:
        sys.exit(f"Not a box score ID or URL: {raw}")
    if run.dry:
        print(f"  would fetch box score {url}")
        return
    ensure_team_index(state, run.fetcher)
    try:
        bs = run.box_cache[url] = parse_box(run.fetcher.get(url))
    except urllib.error.HTTPError as err:
        sys.exit(f"Box score {url} returned {err.code}.")
    g = match_game(state, d, bs) or new_game(state, d, bs)
    g["boxscore_url"] = url
    run.force = True
    run.process([g["key"]], discover=False)


def cmd_teams(run: Run, teams: list, args):
    state = run.state
    ensure_team_index(state, run.fetcher)
    teams = [t for t in teams if t in state.teams] or sys.exit("None of those teams are on the site's team list.")
    for t in teams:
        run.sync(t)
    start, end = date_range(args)
    run.process(select_games(state, teams=teams, start=start, end=end), discover=False)


RECENT_DAYS = 10       # `missing`: games this recent go first (teams post recent games late)
REST_HOURS = 6         # plain `missing`: a composite / box score page read this recently isn't read again


def rested(iso) -> bool:
    """Read within the last REST_HOURS (an ISO time from now_iso; "" / None = never)."""
    if not iso:
        return False
    try:
        return (datetime.now() - datetime.fromisoformat(iso[:19])).total_seconds() < REST_HOURS * 3600
    except ValueError:
        return False
STALE_CHECKS = 10      # an older game checked this many times...
STALE_GAP_DAYS = 3     # ...waits this long between checks in a plain `missing` run


def cmd_missing(run: Run, args):
    state = run.state
    require_master(state)
    teams = None
    if args.team or args.conference:
        teams = resolve_teams(state, args.team or []) + resolve_conferences(args.conference or [])
    want = MISSING | ({STALE, POSTPONED} if args.include_stale else set())
    start, end = date_range(args)
    keys = [k for k in select_games(state, teams=teams, start=start, end=end) if state.entry(k)["status"] in want]
    # Teams post recent games late, so games from the last RECENT_DAYS go first; then the rest, least recently checked
    # first, so the 40-request cap rotates through the whole list (12/8/2026: two runs in a row stopped in early
    # December). An older game already checked STALE_CHECKS+ times waits STALE_GAP_DAYS between checks (the other side
    # rarely posts by then); --date / --team runs still check it.
    today = date.today()
    recent = lambda k: (today - game_date(state.games[k])).days <= RECENT_DAYS
    if not (args.date or args.team or args.conference):
        def due(k):
            e = state.entry(k)
            if recent(k) or e.get("checks", 0) < STALE_CHECKS or not e.get("last_checked"):
                return True
            return (datetime.now() - datetime.fromisoformat(e["last_checked"][:19])).days >= STALE_GAP_DAYS
        held = [k for k in keys if not due(k)]
        keys = [k for k in keys if due(k)]
        if held:
            print(f"  {len(held)} older games checked {STALE_CHECKS}+ times wait (checked in the last {STALE_GAP_DAYS} days)")
    keys.sort(key=lambda k: (not recent(k), state.entry(k).get("last_checked") or "", state.games[k]["date"]))
    print(f"Re-checking {len(keys)} games missing stats (last {RECENT_DAYS} days first, then least recently checked)")
    run.skip_fresh = not (args.date or args.team or args.conference)
    run.process(keys)


def cmd_status(state: State, args):
    require_master(state)
    teams = None
    if args.team or args.conference:
        teams = resolve_teams(state, args.team or []) + resolve_conferences(args.conference or [])
    start, end = date_range(args)
    keys = select_games(state, teams=teams, start=start, end=end)
    counts = {}
    for k in keys:
        s = state.entry(k)["status"]
        counts[s] = counts.get(s, 0) + 1
    synced = [i["synced"] for i in state.teams.values() if i["synced"]]
    print(f"Season {state.season}: {len(keys)} games, {len(synced)}/{len(state.teams)} team pages synced"
          + (f" (oldest {min(synced)[:10]})" if synced else ""))
    for s in (COMPLETE, PARTIAL, NO_BOX, STALE, POSTPONED, FORFEIT, NOT_TRACKED, SCHEDULED):
        if counts.get(s):
            print(f"  {s:<12}{counts[s]:>5}")
    mrows = minutes_rows(state, keys)
    if mrows:
        print(f"\nBox scores without real minutes ({len(mrows)}; placeholder 1s / wrong totals): see minutes_report.md")
        if teams:
            for r in mrows:
                print(f"  {r['date']}  {r['game']:<40} {r['sides']}")
    rows = missing_rows(state, keys)
    if rows:
        print(f"\nMissing stats ({len(rows)}):")
        for r in rows:
            print(f"  {r['date']}  {r['game']:<40} {r['status']:<9} {r['reason']}")
            print(f"      {r['url']}  (checked {r['checks']}x, last {r['last']})")
    if teams:
        print("\nGames:")
        for k in keys:
            g, e = state.games[k], state.entry(k)
            print(f"  {g['date']}  {' vs '.join(g['names']):<40} {e['status']:<9} {e.get('note', '')}")


def missing_rows(state: State, keys: list) -> list:
    rows = []
    for k in keys:
        e = state.ledger.get(k, {})
        if e.get("status") not in MISSING | {STALE, POSTPONED}:
            continue
        g = state.games[k]
        rows.append({
            "date": g["date"], "game": " vs ".join(g["names"]), "status": e["status"],
            "reason": e.get("reason", ""),
            "url": e.get("boxscore_url") or ", ".join(e.get("source_url", [])),
            "checks": e.get("checks", 0), "last": (e.get("last_checked") or "never")[:16],
        })
    return rows


def write_missing_report(state: State):
    rows = missing_rows(state, sorted(state.games))
    lines = [f"# Missing box scores — {state.season}", "", f"Updated {now_iso()}", ""]
    if not rows:
        lines.append("Nothing missing.")
    else:
        lines += ["| Date | Game | Status | Why | URL | Checks | Last checked |",
                  "|---|---|---|---|---|---|---|"]
        for r in rows:
            lines.append(f"| {r['date']} | {r['game']} | {r['status']} | {r['reason']} | {r['url']} "
                         f"| {r['checks']} | {r['last']} |")
    state.missing_path.write_text("\n".join(lines) + "\n")
    write_minutes_report(state)


def minutes_rows(state: State, keys: list) -> list:
    """Played games whose box score doesn't have real minutes for every side (placeholder 1s, wrong totals, none)."""
    rows = []
    for k in keys:
        e = state.ledger.get(k, {})
        mq = e.get("minutes") or {}
        bad = {t: q for t, q in mq.items() if q.get("minutes") not in ("REAL", "PBP")}
        if bad:
            g = state.games[k]
            rows.append({"date": g["date"], "game": " vs ".join(g["names"]),
                         "sides": ", ".join(f"{t}: {q['minutes']} ({q['total']} min)" for t, q in bad.items()),
                         "url": e.get("boxscore_url", "")})
    return rows


def write_minutes_report(state: State):
    """minutes_report.md: per team, how many of its box scores have real minutes, then every game that doesn't."""
    per = {}
    for k, e in state.ledger.items():
        for t, q in (e.get("minutes") or {}).items():
            c = per.setdefault(t, {"REAL": 0, "PLACEHOLDER": 0, "WRONG_TOTAL": 0, "NONE": 0})
            q = dict(q, minutes="REAL" if q.get("minutes") == "PBP" else "WRONG_TOTAL" if q.get("minutes") == "BENCH_ZERO" else q.get("minutes"))
            c[q.get("minutes", "NONE")] = c.get(q.get("minutes", "NONE"), 0) + 1
    lines = [f"# Box score minutes — {state.season}", "", f"Updated {now_iso()}", "",
             "REAL = real minutes (team total 190-275) · PLACEHOLDER = every player at 1 minute · "
             "WRONG_TOTAL = minutes that don't add up (bench-at-0 boxes the play-by-play couldn't fix count here) · "
             "NONE = no minutes · minutes rebuilt from the play-by-play count as real", "",
             "| Team | Real | Placeholder | Wrong total | None |", "|---|---|---|---|---|"]
    for t, c in sorted(per.items()):
        lines.append(f"| {t} | {c['REAL']} | {c['PLACEHOLDER']} | {c['WRONG_TOTAL']} | {c['NONE']} |")
    rows = minutes_rows(state, sorted(state.games))
    lines += ["", f"## Games without real minutes ({len(rows)})", "", "| Date | Game | Sides | URL |", "|---|---|---|---|"]
    lines += [f"| {r['date']} | {r['game']} | {r['sides']} | {r['url']} |" for r in rows]
    (state.missing_path.parent / "minutes_report.md").write_text("\n".join(lines) + "\n")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def rebuild(season: str, teams: set):
    """After new box scores: those teams' stats and analytics, the season's WAB and BPM, then the leaderboard (which also publishes the
    tracker's ratings.json and team files), then the tracker's scouting reports for the teams that played and are
    on Moorpark's schedule or in tracker_teams.txt (../poss/reports/, one current copy each). --no-rebuild skips it."""
    teams = sorted(t for t in teams)
    if not teams:
        return []
    if os.environ.get("GITHUB_ACTIONS") != "true":
        # build on top of what GitHub already has (a merged fix, or the rebuild GitHub ran after it), so this run's
        # push doesn't collide with that build. Git refuses without harm if it would touch tonight's unsaved files.
        root = Path(__file__).resolve().parent.parent
        git = lambda *a: subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True)
        before = git("rev-parse", "HEAD").stdout.strip()
        if git("pull", "--no-rebase", "--no-edit").returncode:
            git("merge", "--abort")
            print("  (couldn't pull GitHub's changes first; building from what's here)")
        else:
            # box scores or schedules that came with the pull: rebuild those teams too
            sched = f"{Path(__file__).resolve().parent.name}/{season} Teams Schedules/"
            for f in git("diff", "--name-only", before, "HEAD").stdout.splitlines():
                parts = f[len(sched):].split("/") if f.startswith(sched) else []
                if len(parts) >= 3:
                    teams = sorted(set(teams) | {parts[1]})
    added = sync_typed_rows(State(season))   # after the pull, so its edits never block it
    teams = sorted(set(teams) | set(added))
    failed = []
    step = lambda *cmd: failed.append(cmd[0]) if subprocess.run([sys.executable, *cmd], check=False).returncode else None
    print(f"\nRebuilding stats for {len(teams)} teams: {', '.join(teams)}")
    step("generate_team_stats.py", "--season", season, "--teams", *teams)
    # every team, not just tonight's: each past game is re-graded against its opponent's current rating (ORtg/DRtg/
    # net, four factors, SOS, Opp/Pace Adjust), so a team's opponents move when it rises or slips
    step("update_advanced_analytics.py", "--season", season, "--all")
    print("\nRebuilding every team's lineups from the play-by-play")
    step("compute_pbp_lineups.py", "--season", season)
    print("\nRebuilding WAB and BPM for the season")
    # league-wide: WAB, WAB split sim, BPM, then BPR (box weights + play-by-play stints, needs this season's BPM pool)
    for script in ("calculate_wab.py", "compute_wab_sim.py", "compute_ccc_bpm.py", "compute_bpr.py"):
        step(script, "--season", season)
    # Positions from the box scores (a player gets his once he has 5 games and 5 shots), before the leaderboard reads them
    print("\nUpdating positions from the box scores")
    pos = subprocess.run([sys.executable, "compute_positions_from_boxscore.py", "--season", season], check=False)
    if pos.returncode:
        print("  positions not updated (the step needs scikit-learn: pip install scikit-learn); the rest carries on")
    print("\nProjecting player skills (career, opponent-adjusted)")
    step("compute_player_projections.py", "--season", season)
    print("\nRebuilding the leaderboard (and the tracker's ratings / team files)")
    step("generate_leaderboard.py", "--cache")
    print("\nUpdating scouting reports for the tracker")
    step("generate_opponent_report.py", "--season", season, "--latest", "--only", *teams)
    if failed:
        print(f"\nThese steps failed (look above for the error): {', '.join(failed)}")
    return failed


NN_DIR = Path(__file__).resolve().parent.name


def publish(season: str, label: str):
    """Commit and push what the run changed (box scores, stats, the leaderboard, the saved daily ranks, the tracker's
    files), so the site and the iPad pick it up without a manual commit. Pulls first; on a merge conflict it stops
    and leaves everything committed locally. --no-push skips it. Returns False when nothing could be pushed; None on
    GitHub when main moved during the build (the workflow then rebuilds on the new main)."""
    root = Path(__file__).resolve().parent.parent
    paths = [p for p in (NN_DIR, "index.html", "hof.html", "season_data", "team_logos", "poss") if (root / p).exists()]
    git = lambda *a: subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True)
    page = root / "index.html"
    if page.exists() and page.stat().st_size < 1_000_000:   # the real page is ~8 MB: the build failed partway
        git("checkout", "--", "index.html")
        paths = [p for p in paths if p != "index.html"]
        print("\nThe leaderboard page didn't build (index.html came out nearly empty) — kept the last good one, not "
              "pushing it. Look above for the error.")
    git("add", "-A", "--", *paths)
    if git("diff", "--cached", "--quiet").returncode == 0:
        print("\nNothing new to push.")
        return True
    msg = f"{label} ({season}, {datetime.now():%Y-%m-%d %H:%M})"
    if git("commit", "-q", "-m", msg).returncode:
        print("\nPUSH SKIPPED: the commit failed; commit and push by hand.")
        return False
    branch = git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # GitHub's rebuild after a merge (.github/workflows/rebuild.yml): if main moved while it built (a scrape or
        # another merge, each pushing or queuing its own build), pushing this older build would undo theirs
        fetch = git("fetch", "-q", "origin", branch)
        if fetch.returncode:
            print("\nPUSH FAILED: couldn't fetch main:\n" + fetch.stderr)
            return False
        anc = git("merge-base", "--is-ancestor", "FETCH_HEAD", "HEAD").returncode
        if anc == 1:
            print("\nNot pushing: main got newer commits while this rebuilt; the workflow rebuilds on the new main.")
            return None
        if anc:
            print("\nPUSH FAILED: couldn't compare with main.")
            return False
    else:
        pull = git("pull", "--no-rebase", "--no-edit")
        if pull.returncode:
            git("merge", "--abort")
            print("\nPUSH SKIPPED: pulling GitHub's changes conflicted. Your run is committed locally; "
                  "run `git pull`, fix the conflict, then `git push`.\n" + pull.stdout + pull.stderr)
            return False
    push = git("push", "origin", f"HEAD:{branch}")
    print(f"\nPushed: {msg}" if push.returncode == 0 else
          "\nPUSH FAILED (committed locally; run `git push`):\n" + push.stderr)
    return push.returncode == 0


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--season", default=DEFAULT_SEASON, help="Season, e.g. 2026-27")
    common.add_argument("--dry-run", action="store_true", help="Show what would be fetched; fetch nothing")
    common.add_argument("--force", action="store_true", help="Re-fetch even games already complete")
    common.add_argument("--max-requests", type=int, default=DEFAULT_MAX_REQUESTS, help="Request cap for this run")
    common.add_argument("--no-rebuild", action="store_true", help="Skip rebuilding team stats")
    common.add_argument("--no-push", action="store_true", help="Don't commit and push the run's changes")
    common.add_argument("--browser", action="store_true",
                        help="Read the site through the installed Chrome from the start (automatic after a 403)")

    p = argparse.ArgumentParser(description="Low-traffic CCCMBCA scraper", formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Usage" + __doc__.split("Usage", 1)[1])
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("master", parents=[common], help="Build or refresh the master schedule")
    s.add_argument("--resync", action="store_true", help="Refresh team pages not fetched in the last 24h")
    s.add_argument("--from-typed", action="store_true", help="Build it from the typed-in schedules (no requests)")
    s.add_argument("--team", nargs="+")
    s.add_argument("--conference", nargs="+")

    s = sub.add_parser("nightly", parents=[common], help="The scheduled nightly job")
    s.add_argument("--date", help="Night to scrape (default: today after 6 PM, else yesterday)")

    s = sub.add_parser("day", parents=[common], help="Every game on a date or range")
    s.add_argument("date", help="YYYY-MM-DD")
    s.add_argument("--to", help="End date YYYY-MM-DD")

    s = sub.add_parser("game", parents=[common], help="One game")
    s.add_argument("id", nargs="?", help="Box score ID (20261114_ab12) or URL")
    s.add_argument("--team", nargs=1)
    s.add_argument("--date")

    for name in ("team", "conference"):
        s = sub.add_parser(name, parents=[common], help=f"Games for one or more {name}s")
        s.add_argument("names", nargs="+")
        s.add_argument("--date", help="YYYY-MM-DD")
        s.add_argument("--to", help="End date YYYY-MM-DD")

    s = sub.add_parser("missing", parents=[common], help="Re-check games missing stats now")
    s.add_argument("--team", nargs="+")
    s.add_argument("--conference", nargs="+")
    s.add_argument("--include-stale", action="store_true", help="Also re-check STALE and POSTPONED games")
    s.add_argument("--date", help="Only games on this date (YYYY-MM-DD), or from it with --to")
    s.add_argument("--to", help="End of the date range")

    sub.add_parser("rebuild", parents=[common],
                   help="Rebuild stats, lineups, the leaderboard and reports from what's on disk, then push (no network)")
    s = sub.add_parser("status", parents=[common], help="Show the ledger (no network)")
    s.add_argument("--team", nargs="+")
    s.add_argument("--conference", nargs="+")
    s.add_argument("--date")
    s.add_argument("--to")
    return p


def write_night_log(state, run, args, fetcher, started, stopped):
    """scrape_state/<season>/logs/<date>_<time>_<command>.md (pushed with the run): every page read and every game
    this run looked at, and for each one that failed, why: what the page held (bytes, title, teams, score, stat
    tables, player rows, any "not available" text), when and how it was read (browser / script, HTTP status), the
    same-page re-reads and the end-of-run retry, and where the page was kept on the PC."""
    d = state.dir / "logs"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{datetime.now():%Y-%m-%d_%H%M}_{args.cmd}.md"
    last = {}   # each game's final outcome this run (a retried game's second try)
    for x in run.events:
        if not x.startswith("Composite"):
            last[x.split(": ", 1)[0]] = x
    fails = [x for x in last.values() if not x.split(": ", 1)[-1].startswith("COMPLETE")]
    lines = [f"# scrape.py {args.cmd} — {datetime.now():%Y-%m-%d %H:%M}", "",
             f"{fetcher.count} requests in {time.time() - started:.0f}s"
             + (f", pages read through the browser" if fetcher.browser else "") + ".",
             stopped or "Finished normally.", "",
             f"## Not complete ({len(fails)})", ""] + [f"- {x}" for x in fails] + \
            ["", "## Everything this run did", ""] + [f"- {x}" for x in run.events] + [""]
    path.write_text("\n".join(lines), encoding="utf-8")
    print(f"Night log: {path}")


def main(argv=None):
    args = build_parser().parse_args(argv)
    state = State(args.season)
    if args.cmd == "status":
        return cmd_status(state, args)
    if args.cmd in ("nightly", "day", "missing", "game") and not getattr(args, "dry_run", False):
        sync_typed_rows(state)          # games typed in after the live schedules were made (no requests)
    if args.cmd == "rebuild":
        # every team with a box score saved this season, from what's on disk: no request to the site
        teams = {t for k, g in state.games.items() if state.entry(k)["status"] in (COMPLETE, PARTIAL) for t in members_in(g)}
        print(f"Rebuilding from disk (no requests): {len(teams)} teams with box scores")
        failed = rebuild(args.season, teams)
        if failed and os.environ.get("GITHUB_ACTIONS") == "true":
            print("Not pushing a partial build from GitHub.")
            return 1
        if args.no_push:
            return 0
        pushed = publish(args.season, "scrape.py rebuild")
        return 3 if pushed is None else 0 if pushed else 1

    fetcher = Fetcher(args.max_requests, browser=args.browser)
    run = Run(state, fetcher, args)
    started = time.time()
    code, stopped = 0, ""
    if args.cmd in ("nightly", "day", "missing", "game") and not args.dry_run:
        # box scores from screenshots first ("<season> Box Score Screenshots/<Month>/<MMDD>/"): those games need no request
        try:
            import read_screenshots
            got = read_screenshots.run(state)
            if got:   # any date (a late screenshot for an older night too): COMPLETE, and those teams rebuild
                run.process(got, discover=False)
                print()
        except Exception as err:
            print(f"Screenshots: skipped ({err})")
    try:
        if args.cmd == "master":
            cmd_master(run, args)
        elif args.cmd == "nightly":
            cmd_nightly(run, args)
        elif args.cmd == "day":
            cmd_day(run, args)
        elif args.cmd == "game":
            cmd_game(run, args)
        elif args.cmd == "team":
            cmd_teams(run, resolve_teams(state, args.names), args)
        elif args.cmd == "conference":
            cmd_teams(run, resolve_conferences(args.names), args)
        elif args.cmd == "missing":
            cmd_missing(run, args)
    except Throttled as e:
        print(f"\nSTOPPED: the site refused or rate limited us ({e}). Everything fetched so far is saved and still gets "
              f"rebuilt and pushed. Don't rerun tonight: wait until tomorrow, and send screenshots for anything urgent.")
        code, stopped = 2, f"STOPPED: the site refused or rate limited us ({e}) at {fetcher.last.get('url', '?')}"
    except BudgetExhausted as e:
        print(f"\nSTOPPED: hit the request cap ({e}). Progress is saved; run again to continue.")
        code, stopped = 2, f"STOPPED: hit the request cap ({e})"

    if args.dry_run:
        print("\nDry run: nothing fetched or saved.")
        return code
    state.save()
    write_night_log(state, run, args, fetcher, started, stopped)
    for line in run.log:
        print(f"  {line}")
    rows = missing_rows(state, sorted(state.games))
    print(f"\n{fetcher.count} requests in {time.time() - started:.0f}s. "
          f"{len(rows)} games missing stats -> {state.missing_path}")
    one = sum(r["status"] == PARTIAL for r in rows)
    both = sum(r["status"] == NO_BOX for r in rows)
    other = len(rows) - one - both
    print(f"  {one} missing one team's stats (the other team's are in), {both} missing both teams'"
          + (f", {other} stale / postponed" if other else ""))
    if not args.no_rebuild:
        rebuild(args.season, run.touched)
    if not args.no_push and args.cmd != "status":
        publish(args.season, f"scrape.py {args.cmd}")
    return code


if __name__ == "__main__":
    sys.exit(main() or 0)
