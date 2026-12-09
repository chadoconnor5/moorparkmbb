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
import urllib.error
import re
from pathlib import Path

from scrape import BudgetExhausted, Fetcher, Throttled
from scrape_team import parse_boxscore
from scrape_old_team import SITE, Tables

CONF_SLUGS = {      # today's conferences, by the site's 2016-17 team pages (a batch to scrape, not that season's lineup)
    "wsc-north": ["allanhancock", "cuesta", "lapierce", "moorpark", "oxnard", "santabarbara", "ventura"],
    "wsc-south": ["antelopevalley", "bakersfield", "canyons", "citrus", "glendale", "lavalley", "santamonica", "westla"],
    "wsc-east": ["antelopevalley", "barstow", "citrus", "glendale", "lavalley", "victorvalley"],   # 2016-19's WSC East
    "orange-empire": ["cypress", "fullerton", "irvinevalley", "orangecoast", "riverside", "saddleback", "santaana"],
    "pcac": ["cuyamaca", "grossmont", "imperialvalley", "miracosta", "palomar", "sandiego", "sandiegomesa",
             "sandiegomiramar", "southwestern", "mtsanjacinto"],   # Mt. San Jacinto: 2015-16 PCAC North
    "south-coast-south": ["cerritos", "eccomptoncenter", "elcamino", "laharbor", "lasouthwest", "longbeach"],
    "south-coast-north": ["eastlosangeles", "latradetech", "mtsanantonio", "pasadenacity", "riohondo"],
    "inland-empire": ["sanbernardino", "mtsanjacinto", "chaffey", "barstow", "cerrocoso", "victorvalley", "desert"],
    "coast-north": ["sanfrancisco", "laspositas", "chabot", "canada", "ohlone", "deanza", "skyline"],
    "big-eight": ["santarosa", "cosumnesriver", "sierra", "modesto", "sanjoaquindelta", "diablovalley", "sacramentocity",
                  "americanriver"],
    "coast-south": ["sanjose", "westvalley", "cabrillo", "foothill", "monterey", "gavilan", "hartnell"],
    "bay-valley": ["yuba", "marin", "contracosta", "merritt", "losmedanos", "napa", "alameda", "mendocino", "solano"],
    "central-valley": ["columbia", "sequoias", "merced", "reedley", "fresno", "porterville", "westhillscoalinga"],
    "golden-valley": ["featherriver", "redwoods", "butte", "shasta", "siskiyous", "lassen"],
    "foothill": ["sanbernardino", "chaffey", "riohondo", "victorvalley", "barstow", "desert"],   # 2015-16's Foothill Conference
}

BOX_URL = "https://cccmbca.org/sports/mbkb/{season}/boxscores/{gid}.xml"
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
    left_h = cooldown_left()
    if left_h:
        raise SystemExit(f"COOL-DOWN: the site refused the last run. No requests for {left_h:.0f} more hour(s). Nothing read.")
    f = Fetcher(max_requests=a.max, browser=True)
    done, miss = 0, 0
    shells = 0                                  # empty team pages in a row
    try:
        for s in sorted(only or []):          # the conference's team pages first, when not saved yet
            if (d / f"{s}.html").exists() or (d / f"{s}.nopage").exists():
                continue
            url = f"{SITE}/{a.season}/teams/{s}?jsRendering=true"
            try:
                html = f.get(url)
            except urllib.error.HTTPError as err:
                if err.code != 404:
                    raise
                # no such team page that season (2015-16 Compton: the site lists no page for it; its games are on
                # its opponents' pages). Not a refusal: noted, skipped, never asked for again.
                (d / f"{s}.nopage").write_text(url + "\n", encoding="utf-8")
                print(f"  {s}: no {a.season} team page on the site (404); skipped, its games come from its opponents")
                continue
            if RATE.search(html[:30000]):
                print("STOPPED: the site shows its rate-limit page. Nothing more read; wait a day.")
                start_cooldown("rate-limit page", html)
                return f.close()
            # the empty shell (menus, no stats) fills in a few seconds later: read the same page again after 4 s
            # and 8 s (no new request); still empty: skipped this run (12/1: 2016-17 Orange Coast), not a stop
            for wait in (4000, 8000):
                if "Basketball Statistics" in html:
                    break
                again = f.reread(wait)
                if again:
                    html = again
            if "Basketball Statistics" not in html:
                if "Team Profile" in html and "Lineup" in html:
                    shells += 1
                    (d / "unreadable").mkdir(exist_ok=True)
                    (d / "unreadable" / f"{s}.html").write_text(html, encoding="utf-8")
                    print(f"  {s}: team page came back empty (kept in unreadable/); tried again next run")
                    if shells >= 3:
                        print("STOPPED: 3 empty team pages. Push and send this to Claude.")
                        start_cooldown("3 empty team pages", html)
                        return f.close()
                    continue
                print(f"STOPPED: {s}'s team page isn't a stats page (kept as last_refusal.html). Wait a day; push it.")
                start_cooldown("not a stats page", html)
                return f.close()
            shells = 0
            tb = Tables()
            tb.feed(html)
            (d / f"{s}.html").write_text(html, encoding="utf-8")
            (d / f"{s}.json").write_text(json.dumps({"url": url, "tables": tb.tables}, indent=1), encoding="utf-8")
            print(f"  saved team page {s}")
        ids = box_ids(d, only)
        todo = [g for g in ids if not (out / f"{g}.json").exists()]
        print(f"{len(ids)} box scores linked{' (' + a.conf + ')' if a.conf else ''}: {len(ids) - len(todo)} saved, "
              f"{len(todo)} to go (at most {a.max - f.count} this run)")
        for i, g in enumerate(todo):
            left = f"[{len(todo) - i - 1} left]"
            try:
                html = f.get(BOX_URL.format(season=a.season, gid=g))
            except urllib.error.HTTPError as ex:
                if ex.code != 404:
                    raise
                # 12/2: a box score link on a team page that the site no longer has (404, a page that doesn't
                # exist, not a refusal): recorded as no stats, never fetched again; the run goes on
                (out / f"{g}.json").write_text(json.dumps({"empty": True, "note": "404: the site has no such box score"}),
                                              encoding="utf-8")
                print(f"  {left} {g}: the site has no such page (404) -- recorded, moving on")
                continue
            if RATE.search(html[:30000]):
                print("STOPPED: the site shows its rate-limit page. Nothing more read; wait a day.")
                start_cooldown("rate-limit page", html)
                break
            box = parse_boxscore(html)
            n = sum(len(v) for v in box.get("teams", {}).values())
            # some games come back as the site's empty shell and fill in a few seconds later (the nightly's
            # handling, scrape.py): read the same open page again after 4 s and 8 s more -- no new request
            for wait in (4000, 8000):
                if n >= 10 and len(box.get("score") or {}) == 2:
                    break
                again = f.reread(wait)
                if not again:
                    break
                html = again
                box = parse_boxscore(html)
                n = sum(len(v) for v in box.get("teams", {}).values())
            sides = {k: len(v) for k, v in (box.get("teams") or {}).items()}
            if len(box.get("score") or {}) == 2 and any(c >= 5 for c in sides.values()) and n < 10:
                # one side posted, the other never was (a decade-old game: move on): saved as posted
                box["partial"] = "only " + ", ".join(k for k, c in sides.items() if c) + "'s side was posted"
                (out / f"{g}.json").write_text(json.dumps(box, indent=1), encoding="utf-8")
                done += 1
                miss = 0
                print(f"  {left} saved {g} (one side only: {box['partial']})")
                continue
            if n < 10 and (bad / f"{g}.html").exists():
                # empty a second time (most blank pages fill in on a later try): no stats posted; recorded, not retried
                (out / f"{g}.json").write_text(json.dumps({"empty": True, "note": "no stats posted on the site"}),
                                              encoding="utf-8")
                print(f"  {left} {g}: empty again -- no stats posted; moving on")
                continue
            if n < 10 or len(box.get("score") or {}) != 2:
                bad.mkdir(exist_ok=True)
                (bad / f"{g}.html").write_text(html, encoding="utf-8")
                miss += 1
                print(f"  {left} {g}: didn't read as a box score ({n} players) -- kept in boxes/unreadable/")
                if miss >= 3:
                    print("STOPPED: 3 pages in a row didn't read as box scores. Push and send this to Claude.")
                    start_cooldown("3 unreadable box scores", html)
                    break
                continue
            miss = 0
            (out / f"{g}.json").write_text(json.dumps(box, indent=1), encoding="utf-8")
            done += 1
            sc = box["score"]
            print(f"  {left} saved {g}: {box['visitor']} {sc.get(box['visitor'])}, {box['home']} {sc.get(box['home'])} ({n} players)")
    except BudgetExhausted:
        print(f"Done for tonight ({a.max} pages).")
    except Throttled as e:
        print(f"STOPPED: {e}. Nothing more read; wait a day.")
        start_cooldown(str(e))
    finally:
        f.close()
    ids = box_ids(d, only)
    left = sum(1 for g in ids if not (out / f"{g}.json").exists())
    print(f"Saved {done} box score(s) this run. {left} of the {len(ids)} linked{' (' + a.conf + ')' if a.conf else ''} still to go.")


if __name__ == "__main__":
    main()
