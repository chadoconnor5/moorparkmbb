"""Home page data that only the files on disk have (the leaderboard's Home view, leaderboard_home.js).

Everything else on Home comes from data the page already carries (TEAM_DATA, DATA, REL_RATINGS, WAB_DATA,
STORYLINES). Built from disk only, no site requests:
  streaks  each team's current streak from its game log (box-score games, so it matches the record the site shows)
  gs       Hollinger game scores from the box scores: the hottest / coldest player over 30 days and last night's
           games in the season's top 100
  recw     this season's leader in each season stat against the state's all-time list (record_book.build())
  rounds   the Efficiency Landscape's lines: the average net rating of the teams that reached each playoff round, from
           the first round to the champion, every past season with box scores (_playoff_rounds)
"""
import datetime as D
import glob
import json
import os
import re
from collections import defaultdict
from pathlib import Path

BASE = Path(__file__).resolve().parent

# Record Watch: season stats worth watching (per game / percentages), individual then team
RECW_CATS = ["ipg_PTS", "ipg_REB", "ipg_AST", "ipg_STL", "ipg_BLK", "ipg_3PM", "ipct_FG%", "ipct_3P%", "ipct_FT%",
             "tspg_PTS", "tspg_low_PA", "tspg_margin", "tspg_3PM", "tspg_REB", "tspg_AST", "tspg_STL", "tspg_BLK",
             "tspg_low_TO"]
RECW_LAB = {"Fewest points allowed per game": "Opp PPG", "Fewest turnovers per game": "Fewest TO/g",
            "Points per game": "PPG", "Scoring margin": "Margin"}


def _streaks(season):
    out = {}
    for f in glob.glob(str(BASE / f"{season} Team Statistics" / "*" / "*" / "game_log.json")):
        team = os.path.basename(os.path.dirname(f))
        try:
            games = json.load(open(f)).get("games") or []
        except (OSError, ValueError):
            continue
        try:   # games with a posted score and no box score (generate_team_stats.score_only_games) count too
            games = games + (json.load(open(os.path.join(os.path.dirname(f), "team_summary.json"))).get("score_only") or [])
        except (OSError, ValueError):
            pass
        r = []
        for g in games:
            if g.get("result") not in ("W", "L"):
                continue
            m, d, y = (int(x) for x in g["date"].split("/"))
            r.append((D.date(y, m, d), g["result"], g.get("opponent") or ""))
        r.sort(key=lambda x: x[0])
        seq = [x[1] for x in r]
        if not seq:
            continue
        cur = 1
        while cur < len(seq) and seq[-cur - 1] == seq[-1]:
            cur += 1
        prev = 0          # the run the last game ended (the other result), when it ended one
        if cur == 1:
            while prev + 1 < len(seq) and seq[-prev - 2] != seq[-1]:
                prev += 1
        # [result, streak, W, L, last 5, last 10, last game's date, its opponent, the streak it snapped]
        out[team] = [seq[-1], cur, seq.count("W"), seq.count("L"), "".join(seq[-5:]),
                     f"{seq[-10:].count('W')}-{seq[-10:].count('L')}", f"{r[-1][0].month}/{r[-1][0].day}/{r[-1][0].year}", r[-1][2], prev]
    return out


def _ma(v):
    try:
        m, a = str(v).split("-")
        return int(m), int(a)
    except ValueError:
        return 0, 0


def _n(v):
    return int(v) if str(v).strip().isdigit() else 0


def _game_scores(season):
    """Every player game this season (one copy per game), with the Hollinger game score."""
    seen, out = set(), []
    for f in sorted(glob.glob(str(BASE / f"{season} Teams Schedules" / "*" / "*" / "2*" / "*.json"))):
        try:
            b = json.load(open(f))
        except (OSError, ValueError):
            continue
        teams = b.get("teams") or {}
        day = os.path.basename(os.path.dirname(f))[:8]
        key = (day,) + tuple(sorted(teams))
        if key in seen or not day.isdigit():
            continue
        seen.add(key)
        date = f"{int(day[4:6])}/{int(day[6:])}/{day[:4]}"
        sc = b.get("score") or {}
        for tm, rows in teams.items():
            opp = next((k for k in teams if k != tm), "")
            for r in rows or []:
                s = r.get("stats") or {}
                nm = re.sub(r"^[A-Za-z]{1,2}\s+\d+\s+", "", re.sub(r"^#\S*\s+", "", r.get("name") or "").strip()).strip()
                if not nm or nm.upper().startswith("TM") or nm.lower() == "team":
                    continue
                fgm, fga = _ma(s.get("FGM-A"))
                ftm, fta = _ma(s.get("FTM-A"))
                pts = _n(s.get("PTS"))
                if fga + fta + pts + _n(s.get("REB")) == 0 and str(s.get("MIN") or "0") in ("0", ""):
                    continue
                gs = (pts + 0.4 * fgm - 0.7 * fga - 0.4 * (fta - ftm) + 0.7 * _n(s.get("OREB")) + 0.3 * _n(s.get("DREB"))
                      + _n(s.get("STL")) + 0.7 * _n(s.get("AST")) + 0.7 * _n(s.get("BLK")) - 0.4 * _n(s.get("PF"))
                      - _n(s.get("TO")))
                out.append({"d": D.date(int(day[:4]), int(day[4:6]), int(day[6:])), "date": date, "p": nm, "t": tm,
                            "o": opp, "gs": round(gs, 1), "pts": pts, "reb": _n(s.get("REB")), "ast": _n(s.get("AST")),
                            "sc": f"{sc.get(tm)}-{sc.get(opp)}"})
    return out


def _gs_summary(games):
    if not games:
        return {"last": None, "hot": None, "cold": None, "top": []}
    last = max(g["d"] for g in games)
    c30 = last - D.timedelta(days=30)
    by = defaultdict(list)
    for g in games:
        by[(g["p"], g["t"])].append(g)
    trend = []
    for (p, t), gl in by.items():
        a = [g["gs"] for g in gl if g["d"] > c30]
        b = [g["gs"] for g in gl if g["d"] <= c30]
        # 4+ games each side, and a rotation player before (5+ game score), so a walk-on's one good night isn't "hot"
        if len(a) >= 4 and len(b) >= 4 and sum(b) / len(b) >= 5:
            ma_, mb = sum(a) / len(a), sum(b) / len(b)
            trend.append([round(ma_ - mb, 1), p, t, round(ma_, 1), round(mb, 1)])
    trend.sort()
    rank = sorted(games, key=lambda g: -g["gs"])[:100]
    top = [[i + 1, g["p"], g["t"], g["o"], g["gs"], g["pts"], g["reb"], g["ast"], g["date"]]
           for i, g in enumerate(rank) if g["d"] == last]
    return {"last": f"{last.month}/{last.day}/{last.year}", "hot": trend[-1] if trend else None,
            "cold": trend[0] if trend else None, "top": top}


def _record_watch(rb):
    if not rb:
        return []
    cur = rb["periods"][-1]
    lab = {k: l for k, _, l in rb["cats"]}
    alltime, now = rb["state"].get("all") or {}, rb["state"].get(cur) or {}
    out = []
    for k in RECW_CATS:
        ind = k.startswith("i")
        si = 3 if ind else 2                    # the season's column in a row
        # the leader must qualify for the all-time list (the season's own list pro-rates its minimums early on)
        rows = [r for r in alltime.get(k) or [] if r[si] == cur] if k in alltime else now.get(k) or []
        if not rows:
            continue
        past = [r for r in alltime.get(k) or [] if r[si] != cur]
        if not past:
            continue
        low = "_low_" in k
        v = rows[0][0]
        rank = 1 + sum(1 for r in past if (r[0] < v if low else r[0] > v))
        if rank > 10:
            continue
        lb = lab.get(k, k)
        lb = RECW_LAB.get(lb, lb.replace(" per game", "/g"))
        c, r0 = rows[0], past[0]
        # [label, individual?, leader, his team / the team's record, value, all-time rank, record, holder, season]
        out.append([lb, ind, c[1], c[2] if ind else c[3], v, rank, r0[0], r0[1], r0[3] if ind else r0[2]])
    return out


ROUNDS = ["Round 1", "Round 2", "Regional final", "Elite Eight", "Final Four", "Title game", "Champion"]


def _playoff_rounds(season_files):
    """Each playoff round's average net rating (the season's final net_rtg) over the past seasons, each season weighted
    the same. The rounds come from the box scores, counted back from the last game of the season like hall_of_fame's
    state rounds: the title game, then each team's game before it (Final Four, Elite Eight); the regional rounds are
    every game on the day before that (one statewide date a round). Round 1 = the playoff field: first-round games and
    the teams with a bye (their first game is Round 2). 2019-20 is left out (the state tournament was canceled)."""
    import hall_of_fame as H
    out = defaultdict(list)
    seasons = sorted(re.search(r"season_(\d+)", k).group(1) for k in season_files if re.fullmatch(r"season_\d+\.js", k))
    used = []
    for s in seasons:
        if s in (H.CUR, "1920") or f"boxes_{s}.js" not in season_files:
            continue
        teams = H._first(H._obj(season_files[f"season_{s}.js"]), r"TEAM_DATA_\d+")
        net = {t["team"]: t.get("net_rtg") for t in teams if (t.get("ortg") or 0) > 0 and t.get("net_rtg") is not None}
        end, games = D.datetime(2000 + int(s[2:]), 3, 31), []
        for g in H._obj(season_files[f"boxes_{s}.js"]).values():
            sc = g.get("sc") or {}
            if len(sc) != 2 or H._date(g["d"]) > end:
                continue
            a, b = list(sc)
            games.append((H._date(g["d"]), a, b, a if sc[a] > sc[b] else b))
        if not games:
            continue
        by = defaultdict(list)
        for x in games:
            by[x[0]].append(x)
        on = lambda d: {t for x in by[d] for t in x[1:3]}
        last = max(by)
        R, cur, d = {"Champion": {x[3] for x in by[last]}, "Title game": on(last)}, on(last), last
        for nm in ["Final Four", "Elite Eight", "Regional final", "Round 2", "Round 1"]:
            pd = max([x[0] for x in games if (x[1] in cur or x[2] in cur) and x[0] < d], default=None)
            if pd is None:
                break
            cur = ({t for x in by[pd] if x[1] in cur or x[2] in cur for t in x[1:3]} if nm in ("Final Four", "Elite Eight")
                   else on(pd))
            R[nm], d = cur, pd
        R["Round 1"] = R.get("Round 1", set()) | R.get("Round 2", set())
        if len(R.get("Elite Eight", ())) != 8:
            continue   # not a full state tournament in the box scores
        used.append(s)
        for nm in ROUNDS:
            v = [net[t] for t in R.get(nm, ()) if t in net]
            if v:
                out[nm].append(sum(v) / len(v))
    return {"seasons": used, "rows": [[nm, round(sum(out[nm]) / len(out[nm]), 1), len(out[nm])] for nm in ROUNDS if out[nm]]}


def build(season="2026-27", season_files=None):
    try:
        import record_book
        rb = getattr(record_book, "LAST_RB", None)
    except ImportError:
        rb = None
    try:
        rounds = _playoff_rounds(season_files or {})
    except Exception as e:   # the Landscape card then draws no round lines
        print(f"  Warning: playoff rounds not built: {e}")
        rounds = {"seasons": [], "rows": []}
    return {"streaks": _streaks(season), "gs": _gs_summary(_game_scores(season)), "recw": _record_watch(rb),
            "rounds": rounds}


if __name__ == "__main__":
    d = build()
    print(json.dumps({"streaks": len(d["streaks"]), "gs": d["gs"], "recw": d["recw"]}, indent=1)[:3000])
