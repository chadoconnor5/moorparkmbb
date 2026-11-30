"""An old season, one page per team (the team's stats page: every player's season line with his class, the conference
split and the team's game-by-game log). Picks up where the last run stopped; run it once a night.

    python scrape_old_season.py --season 2016-17            (at most 30 pages a run)

The first run reads the season's team list page once (internal_data/old_seasons/<season>/teams.html), then each team's
page (<slug>.html + the tables as <slug>.json). Gentle like scrape.py: one page at a time through the installed Chrome,
25-45 s between pages, --max pages a run (30), and it stops at the first refusal or rate-limit page (never retries).
"""
import argparse
import json
import re
from pathlib import Path

from scrape import BudgetExhausted, Fetcher, Throttled
from scrape_old_team import SITE, Tables

RATE = re.compile(r"rate limited|bot traffic|too many requests|access denied", re.I)


COOL_FILE = Path("internal_data/old_seasons/.cooldown")      # written at any STOPPED; no reading for COOL_HOURS after


def cooldown_left(hours=24):
    """Hours left of the cool-down after the last STOPPED (0 = free to run)."""
    import time
    try:
        t0 = float(COOL_FILE.read_text().split()[0])
    except Exception:
        return 0
    return max(0, hours - (time.time() - t0) / 3600)


def start_cooldown(why, page=None):
    """Every STOPPED: 24 hours with no requests, and the page that came back kept to look at (no new request)."""
    import time
    COOL_FILE.parent.mkdir(parents=True, exist_ok=True)
    COOL_FILE.write_text(f"{time.time()} {why}\n")
    if page is not None:
        (COOL_FILE.parent / "last_refusal.html").write_text(page, encoding="utf-8")


def linked_teams(out):
    """Teams the saved team pages link as opponents ('Nov 4 vs. Palomar' / 'at ...'): the team list misses some."""
    s = set()
    for f in out.glob("*.html"):
        if f.name != "teams.html":
            s |= set(re.findall(r'aria-label="[A-Z][a-z]{2} \d+ (?:vs\.|at) [^"]*" href="([a-z0-9\-]+)"',
                                f.read_text(encoding="utf-8")))
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", default="2016-17")
    ap.add_argument("--max", type=int, default=30, help="pages this run (default 30; at most 110: one season's teams)")
    a = ap.parse_args()
    a.max = min(a.max, 110)
    out = Path("internal_data/old_seasons") / a.season
    out.mkdir(parents=True, exist_ok=True)
    left_h = cooldown_left()
    if left_h:
        raise SystemExit(f"COOL-DOWN: the site refused the last run. No requests for {left_h:.0f} more hour(s). Nothing read.")
    f = Fetcher(max_requests=a.max, browser=True)
    done = 0
    try:
        idx = out / "teams.html"
        if not idx.exists():
            print(f"Reading the {a.season} team list (one page)")
            html = f.get(f"{SITE}/{a.season}/teams?jsRendering=true")
            if RATE.search(html[:30000]):
                start_cooldown("rate-limit page", html)
                raise SystemExit("STOPPED: the site shows its rate-limit page. Nothing saved; wait a day.")
            idx.write_text(html, encoding="utf-8")
        slugs = sorted(set(re.findall(rf"/sports/mbkb/{re.escape(a.season)}/teams/([a-z0-9\-]+)", idx.read_text(encoding="utf-8")))
                       | linked_teams(out))     # the list leaves some out (2016-17 West Valley): opponents' pages link them
        if not slugs:
            raise SystemExit(f"No teams found on {idx} (the page may have changed). Send it to Claude; nothing else read.")
        todo = [s for s in slugs if not (out / f"{s}.html").exists()]
        print(f"{len(slugs)} teams in {a.season}: {len(slugs) - len(todo)} saved, {len(todo)} to go (at most {a.max - f.count} this run)")
        shells = 0              # empty pages in a row
        for s in todo:
            url = f"{SITE}/{a.season}/teams/{s}?jsRendering=true"
            html = f.get(url)
            if RATE.search(html[:30000]):
                print("STOPPED: the site shows its rate-limit page. Nothing more read tonight; wait a day.")
                break
            # the site sometimes serves the team page's empty shell (menus, no stats) that fills in a few seconds
            # later (11/30: 2017-18 Alameda): read the same open page again after 4 s and 8 s (no new request), as
            # the nightly does; still empty: kept in unreadable/, skipped this run, tried next run
            for wait in (4000, 8000):
                if "Basketball Statistics" in html:
                    break
                again = f.reread(wait)
                if again:
                    html = again
            if "Basketball Statistics" not in html:
                if "Team Profile" in html and "Lineup" in html:      # the shell: the site answered, just no stats yet
                    (out / "unreadable").mkdir(exist_ok=True)
                    (out / "unreadable" / f"{s}.html").write_text(html, encoding="utf-8")
                    shells += 1
                    print(f"  {s}: the page came back empty (kept in unreadable/); tried again next run")
                    if shells >= 3:
                        print("STOPPED: 3 empty pages. Push and send this to Claude.")
                        start_cooldown("3 empty team pages", html)
                        break
                    continue
                print(f"STOPPED: {s}'s page isn't a stats page (kept as last_refusal.html). Wait a day; push it.")
                start_cooldown("not a stats page", html)
                break
            shells = 0
            p = Tables()
            p.feed(html)
            (out / f"{s}.html").write_text(html, encoding="utf-8")
            (out / f"{s}.json").write_text(json.dumps({"url": url, "tables": p.tables}, indent=1), encoding="utf-8")
            done += 1
            print(f"  saved {s} ({len(html) // 1024} KB, {len(p.tables)} tables)")
    except BudgetExhausted:
        print(f"Done for tonight ({a.max} pages). Run it again tomorrow night.")
    except Throttled as e:
        print(f"STOPPED: {e}. Nothing more read; wait a day.")
        start_cooldown(str(e))
    finally:
        f.close()
    if (out / "teams.html").exists():
        allt = set(re.findall(rf"/sports/mbkb/{re.escape(a.season)}/teams/([a-z0-9\-]+)", (out / "teams.html").read_text(encoding="utf-8"))) | linked_teams(out)
        print(f"Saved {done} team page(s) this run. {sum(1 for s in allt if not (out / f'{s}.html').exists())} still to go.")

if __name__ == "__main__":
    main()
