"""An old season's box scores, one page at a time, from the links on the saved team pages (scrape_old_season.py).
Picks up where the last run stopped; run it once a night (never the same night as another scrape).

    python scrape_old_boxes.py --season 2016-17 --max 3      (first time: three, to check they read right)
    python scrape_old_boxes.py --season 2016-17              (then 30 a run)
    python scrape_old_boxes.py --season 2016-17 --conf wsc-north --max 220   (one conference in one go: its team pages
                                                             first if not saved, then every box score they link)

Saves internal_data/old_seasons/<season>/boxes/<id>.json (scrape_team.parse_boxscore's format, a few KB; the page itself
(~800 KB) is kept only when it doesn't read,
the same as every later season's box scores). Gentle like scrape.py: through the installed Chrome, 25-45 s apart, --max
pages a run (30, never past 35), stops at the first refusal or rate-limit page (never retries), and stops after 3 pages
in a row that don't read as a box score (kept in boxes/unreadable/ to look at).
"""
import argparse
import json
import re
from pathlib import Path

from scrape import BudgetExhausted, Fetcher, Throttled
from scrape_team import parse_boxscore
from scrape_old_team import SITE, Tables

CONF_SLUGS = {"wsc-north": ["allanhancock", "cuesta", "lapierce", "moorpark", "oxnard", "santabarbara", "ventura"]}

BOX_URL = "https://cccmbca.org/sports/mbkb/{season}/boxscores/{gid}.xml"
RATE = re.compile(r"rate limited|bot traffic|too many requests|access denied", re.I)


def box_ids(d: Path, only=None):
    ids = set()
    for f in d.glob("*.html"):
        if f.name != "teams.html" and (only is None or f.stem in only):
            ids |= set(re.findall(r"boxscores/(\d{8}_[0-9a-z]+)\.xml", f.read_text(encoding="utf-8")))
    return sorted(ids)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", default="2016-17")
    ap.add_argument("--max", type=int, default=30, help="pages this run (default 30; never past 35, 220 with --conf)")
    ap.add_argument("--conf", choices=sorted(CONF_SLUGS), help="only this conference's teams (their pages first if missing)")
    a = ap.parse_args()
    a.max = min(a.max, 220 if a.conf else 35)
    d = Path("internal_data/old_seasons") / a.season
    out, bad = d / "boxes", d / "boxes" / "unreadable"
    out.mkdir(parents=True, exist_ok=True)
    only = set(CONF_SLUGS[a.conf]) if a.conf else None
    f = Fetcher(max_requests=a.max, browser=True)
    done, miss = 0, 0
    try:
        for s in sorted(only or []):          # the conference's team pages first, when not saved yet
            if (d / f"{s}.html").exists():
                continue
            url = f"{SITE}/{a.season}/teams/{s}?jsRendering=true"
            html = f.get(url)
            if RATE.search(html[:30000]):
                print("STOPPED: the site shows its rate-limit page. Nothing more read; wait a day.")
                return f.close()
            if "Basketball Statistics" not in html:
                print(f"STOPPED: {s}'s team page isn't a stats page (not saved). Send this to Claude.")
                return f.close()
            tb = Tables()
            tb.feed(html)
            (d / f"{s}.html").write_text(html, encoding="utf-8")
            (d / f"{s}.json").write_text(json.dumps({"url": url, "tables": tb.tables}, indent=1), encoding="utf-8")
            print(f"  saved team page {s}")
        ids = box_ids(d, only)
        todo = [g for g in ids if not (out / f"{g}.json").exists()]
        print(f"{len(ids)} box scores linked{' (' + a.conf + ')' if a.conf else ''}: {len(ids) - len(todo)} saved, "
              f"{len(todo)} to go (at most {a.max - f.count} this run)")
        for g in todo:
            html = f.get(BOX_URL.format(season=a.season, gid=g))
            if RATE.search(html[:30000]):
                print("STOPPED: the site shows its rate-limit page. Nothing more read; wait a day.")
                break
            box = parse_boxscore(html)
            n = sum(len(v) for v in box.get("teams", {}).values())
            if n < 10 or len(box.get("score") or {}) != 2:
                bad.mkdir(exist_ok=True)
                (bad / f"{g}.html").write_text(html, encoding="utf-8")
                miss += 1
                print(f"  {g}: didn't read as a box score ({n} players) -- kept in boxes/unreadable/")
                if miss >= 3:
                    print("STOPPED: 3 pages in a row didn't read as box scores. Push and send this to Claude.")
                    break
                continue
            miss = 0
            (out / f"{g}.json").write_text(json.dumps(box, indent=1), encoding="utf-8")
            done += 1
            sc = box["score"]
            print(f"  saved {g}: {box['visitor']} {sc.get(box['visitor'])}, {box['home']} {sc.get(box['home'])} ({n} players)")
    except BudgetExhausted:
        print(f"Done for tonight ({a.max} pages).")
    except Throttled as e:
        print(f"STOPPED: {e}. Nothing more read; wait a day.")
    finally:
        f.close()
    ids = box_ids(d, only)
    left = sum(1 for g in ids if not (out / f"{g}.json").exists())
    print(f"Saved {done} box score(s) this run. {left} of the {len(ids)} linked{' (' + a.conf + ')' if a.conf else ''} still to go.")


if __name__ == "__main__":
    main()
