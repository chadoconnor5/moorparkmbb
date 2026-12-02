"""An old season's scraped pages (scrape_old_season.py team pages + scrape_old_boxes.py box scores) written as a regular
season's folders, so every script reads it like 2017-18: no site requests.

    python3 build_old_season_folders.py --season 2016-17
        -> <season> Teams Schedules/<today's conference>/<Team>/schedule.json + YYYYMMDD_<opponent>/<same>.json

Team folders take the team's 2017-18 folder (today's conference; the season's own conference comes from
generate_leaderboard.SEASON_CONF_MOVES like every past season). Each team's schedule is its team page's game log
(date, opponent, at / vs., result); a box score goes in when the team page links one that day (boxes marked empty are
left out). Conference games (the site's game logs don't mark them): against a team of the same 2017-18 conference, home
or away, from Dec 18 through February, at most twice per opponent (checked 12/2/2026 against each team page's conference
split: 76 of 92 exact, the rest one game off, mostly a game the site lists as neutral or a third meeting).
"""
import argparse
import json
import re
import shutil
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, ".")
import parse_old_season as P  # noqa: E402

MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", default="2016-17")
    ap.add_argument("--layout-from", default="2017-18", help="season whose team folders (conference) to copy")
    a = ap.parse_args()
    src = Path("internal_data/old_seasons") / a.season
    season = json.loads((src / "season.json").read_text())
    _, conf17 = P.known_names()
    layout = {p.name: p.parent.name for p in Path(f"{a.layout_from} Teams Schedules").glob("*/*") if p.is_dir()}
    out = Path(f"{a.season} Teams Schedules")
    if out.exists():
        shutil.rmtree(out)
    boxes = src / "boxes"
    n_games = n_box = 0
    for tm, x in sorted(season["teams"].items()):
        conf_dir = layout.get(tm)
        if not conf_dir:
            print(f"  {tm}: no {a.layout_from} folder -- skipped")
            continue
        html = (src / f"{x['slug']}.html").read_text(encoding="utf-8")
        ids = sorted(set(re.findall(r"boxscores/(\d{8}_[0-9a-z]+)\.xml", html)))
        tdir = out / conf_dir / tm
        tdir.mkdir(parents=True, exist_ok=True)
        my_conf = conf17.get(tm, (None,))[0]
        mdy = lambda g: tuple(map(int, g["date"].split("/")))
        games = sorted(x["games"], key=lambda g: date(mdy(g)[2], mdy(g)[0], mdy(g)[1]))
        met = {}
        rows = []
        w = l = cw = cl = 0
        for g in games:
            m, d, y = map(int, g["date"].split("/"))
            ymd = f"{y}{m:02d}{d:02d}"
            in_window = m in (1, 2) or (m == 12 and d >= 18)
            is_conf = bool(my_conf and g.get("ccc") and g["loc"] != "N" and in_window
                           and conf17.get(g["opp"], (None,))[0] == my_conf and met.get(g["opp"], 0) < 2)
            if is_conf:
                met[g["opp"]] = met.get(g["opp"], 0) + 1
            hi, lo = max(g["pts"], g["opp_pts"]), min(g["pts"], g["opp_pts"])
            wl = "W" if g["w"] else "L"
            w += g["w"]
            l += not g["w"]
            if is_conf:
                cw += g["w"]
                cl += not g["w"]
            ha = {"H": "home", "A": "away", "N": "neutral"}[g["loc"]]
            same_day = [i for i in ids if i.startswith(ymd)]
            gid = None
            for i in same_day:
                f = boxes / f"{i}.json"
                if not f.exists():
                    continue
                b = json.loads(f.read_text())
                sc = sorted((b.get("score") or {}).values())
                if b.get("empty") or sc != sorted([g["pts"], g["opp_pts"]]):
                    continue
                gid = i
                slug = re.sub(r"[^a-z0-9]+", "_", g["opp"].lower()).strip("_")
                gd = tdir / f"{ymd}_{slug}"
                gd.mkdir(exist_ok=True)
                b.pop("partial", None)
                (gd / f"{ymd}_{slug}.json").write_text(json.dumps(b, indent=1), encoding="utf-8")
                n_box += 1
                break
            n_games += 1
            rows.append({"date": f"{MON[m - 1]} {d:02d}", "opponent": g["opp"], "home_away": ha,
                         "location_tag": "at" if ha == "away" else "vs", "result": f"{wl}, {hi}-{lo}",
                         "status": "Final", "notes": "", "is_conference": is_conf,
                         "boxscore_url": f"/sports/mbkb/{a.season}/boxscores/{gid}.xml" if gid else "",
                         "video_url": "", "win_loss": wl, "team_score": g["pts"], "opponent_score": g["opp_pts"],
                         "has_boxscore": bool(gid)})
        pct = lambda a_, b_: f"{a_ / (a_ + b_):.3f}".lstrip("0") if a_ + b_ else ".000"
        sched = {"team_name": tm, "team_id": x["slug"], "url": f"https://cccmbca.org/sports/mbkb/{a.season}/teams/{x['slug']}",
                 "last_updated": "2026-12-02", "source": "scrape_old_season team page + scrape_old_boxes box scores",
                 "records": {f"Overall ({pct(w, l)})": f"{w}-{l}", f"Conference ({pct(cw, cl)})": f"{cw}-{cl}"},
                 "games": rows}
        (tdir / "schedule.json").write_text(json.dumps(sched, indent=2), encoding="utf-8")
    print(f"{len(season['teams'])} teams, {n_games} team-games, {n_box} box scores -> {out}/")


if __name__ == "__main__":
    main()
