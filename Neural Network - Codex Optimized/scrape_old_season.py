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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", default="2016-17")
    ap.add_argument("--max", type=int, default=30, help="pages this run (default 30; never raise it past 35)")
    a = ap.parse_args()
    a.max = min(a.max, 35)
    out = Path("internal_data/old_seasons") / a.season
    out.mkdir(parents=True, exist_ok=True)
    f = Fetcher(max_requests=a.max, browser=True)
    done = 0
    try:
        idx = out / "teams.html"
        if not idx.exists():
            print(f"Reading the {a.season} team list (one page)")
            html = f.get(f"{SITE}/{a.season}/teams?jsRendering=true")
            if RATE.search(html[:30000]):
                raise SystemExit("STOPPED: the site shows its rate-limit page. Nothing saved; wait a day.")
            idx.write_text(html, encoding="utf-8")
        slugs = sorted(set(re.findall(rf"/sports/mbkb/{re.escape(a.season)}/teams/([a-z0-9\-]+)", idx.read_text(encoding="utf-8"))))
        if not slugs:
            raise SystemExit(f"No teams found on {idx} (the page may have changed). Send it to Claude; nothing else read.")
        todo = [s for s in slugs if not (out / f"{s}.html").exists()]
        print(f"{len(slugs)} teams in {a.season}: {len(slugs) - len(todo)} saved, {len(todo)} to go (at most {a.max - f.count} this run)")
        for s in todo:
            url = f"{SITE}/{a.season}/teams/{s}?jsRendering=true"
            html = f.get(url)
            if RATE.search(html[:30000]):
                print("STOPPED: the site shows its rate-limit page. Nothing more read tonight; wait a day.")
                break
            if "Basketball Statistics" not in html:
                print(f"STOPPED: {s}'s page isn't a stats page (not saved). Send this message to Claude.")
                break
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
    finally:
        f.close()
    if (out / "teams.html").exists():
        allt = set(re.findall(rf"/sports/mbkb/{re.escape(a.season)}/teams/([a-z0-9\-]+)", (out / "teams.html").read_text(encoding="utf-8")))
        print(f"Saved {done} team page(s) this run. {sum(1 for s in allt if not (out / f'{s}.html').exists())} still to go.")

if __name__ == "__main__":
    main()
