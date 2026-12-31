"""Streaks and droughts from the play-by-play (2026-27 on), for the leaderboard's Misc -> Streaks tab.

    team runs        points in a row by one team (free throws count) before the other team scores. Time runs from the
                     run's first points to the other team's next points (or the end of the game). Runs carry across
                     halftime. Stats are both teams' plays in that time.
    droughts         a team's time without a point: from its last points (or the tip) to its next points (or the end).
                     Stats are both teams' plays in that time.
    player runs      points in a row by one player for his team (the team's points all his, the other team scoring none
                     in between counts as his run going on; the other team's points don't end it, a teammate's do).
    make / miss      a player's or a team's 2s, 3s, FGs or FTs made (missed) in a row; assists: assists in a row without a
                     turnover (makes) or turnovers in a row without an assist (misses). Within a game, and across games
                     (games in date order; active = still going after the latest game).

Every game with play-by-play counts (games entered from screenshots have none). Teams are the leaderboard's; players
are matched to the game's box score (compute_pbp_lineups.Roster), else shown as the play-by-play writes them.

    python3 pbp_streaks.py   prints the top of each list
"""
import json
import re
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOP = 50   # make / miss lists: each one's top 50
RUN_MIN, DROUGHT_MIN, PLAYER_MIN = 10, 240, 8   # points, seconds, points
GAP = 150     # seconds with no play logged at all: the play-by-play has a hole there, so no run / drought across it
CATS = ("2", "3", "fg", "ft", "ast")


def _clock(period, mmss):
    m = re.match(r"(\d+):(\d+)", mmss or "")
    left = int(m.group(1)) * 60 + int(m.group(2)) if m else 0
    return (period - 1) * 1200 + (1200 - left) if period <= 2 else 2400 + (period - 3) * 300 + (300 - left)


def _mmss(per, mmss):
    return ("H%d " % per if per <= 2 else "OT%d " % (per - 2)) + (mmss or "")


def _kind(act):
    """('2' | '3' | 'ft', made) for a shot / free throw, ('ast'|'to'|'orb'|'drb'|'stl'|'blk'|'pf', None) else None."""
    a = act.lower()
    if a.startswith(("made ", "missed ")):
        made = a.startswith("made ")
        return ("ft" if "free throw" in a else "3" if "3-pt" in a else "2"), made
    for k, t in (("assist by", "ast"), ("turnover by", "to"), ("offensive rebound", "orb"), ("defensive rebound", "drb"),
                 ("steal by", "stl"), ("block by", "blk"), ("foul by", "pf")):
        if a.startswith(k):
            return t, None
    return None


def _blank():
    return {k: 0 for k in ("2m", "2a", "3m", "3a", "ftm", "fta", "ast", "orb", "drb", "stl", "blk", "to", "pf")}


def _add(st, kind):
    k, made = kind
    if k in ("2", "3", "ft"):
        a = "fta" if k == "ft" else k + "a"
        st[a] += 1
        if made:
            st["ftm" if k == "ft" else k + "m"] += 1
    else:
        st[k] += 1


def _games(season):
    """[(date, [visitor, home] leaderboard names, plays as dicts with t (seconds), side, who (display name), kind)]."""
    import play_by_play as pbpmod
    import update_advanced_analytics as uaa
    import compute_pbp_lineups as cpl
    out = []
    for f in sorted((HERE / f"{season} Play by Play").glob("*.json")):
        try:
            pbp = pbpmod.fix_plays(json.load(open(f, encoding="utf-8")))
        except (OSError, ValueError):
            continue
        if not pbp.get("plays"):
            continue
        d = date(int(f.name[:4]), int(f.name[4:6]), int(f.name[6:8]))
        names = [uaa.resolve_opponent(pbp["visitor"]) or pbp["visitor"], uaa.resolve_opponent(pbp["home"]) or pbp["home"]]
        box = next((b for b in (cpl.box_for(season, n, d) for n in names) if b), None)
        bteams = (box or {}).get("teams") or {}
        rosters = []
        for side, label in ((0, pbp["visitor"]), (1, pbp["home"])):
            lab = label if label in bteams else next((k for k in bteams if (uaa.resolve_opponent(k) or k) == names[side]), label)
            rosters.append(cpl.Roster(bteams.get(lab) or []))
        plays = []
        for p in pbp["plays"]:
            per, clk, side, who, act = p[0], p[1], p[2], p[3] or "", str(p[4] or "")
            try:
                v, h = int(p[5]), int(p[6])
            except (TypeError, ValueError, IndexError):
                continue
            kind = _kind(act)
            if side not in (0, 1):
                continue
            r = rosters[side].find(who) if who and who.upper() != "TEAM" else None
            disp = r["name"] if r else (" ".join(reversed([x.strip().title() for x in who.split(",", 1)])) if "," in who else who.title())
            plays.append({"t": _clock(per, clk), "per": per, "clk": clk, "side": side, "who": disp,
                          "team_play": not who or who.upper() == "TEAM", "kind": kind, "sc": (v, h)})
        if plays:
            out.append((d, names, plays))
    return out


def _span_stats(plays, i0, i1):
    st = [_blank(), _blank()]
    for p in plays[i0:i1]:
        if p["kind"]:
            _add(st[p["side"]], p["kind"])
    return st


def _holed(plays, i0, i1, t0, t1):
    ts = [t0] + [p["t"] for p in plays[i0:i1]] + [t1]
    return any(b - a > GAP for a, b in zip(ts, ts[1:]))


def _row(d, names, side, sc, plays, i0, i1, t0, t1, final):
    st = _span_stats(plays, i0, i1)
    won = final[side] > final[1 - side]
    p0 = plays[i0]
    pe = plays[i1] if i1 < len(plays) else None
    return {"date": f"{d.month}/{d.day}/{d.year}", "team": names[side], "opp": names[1 - side],
            "secs": max(0, t1 - t0), "from": _mmss(p0["per"], p0["clk"]), "to": _mmss(pe["per"], pe["clk"]) if pe else "End",
            "st": st[side], "ost": st[1 - side], "wl": "W" if won else "L", "fin": [final[side], final[1 - side]], **sc}


def season_streaks(season="2026-27"):
    import update_advanced_analytics as uaa
    games = _games(season)
    ours = set(uaa.all_stat_teams())
    runs, droughts, pruns = [], [], []
    seq = {}     # (scope 'p'|'t', team, player) -> [(date, kind 'make'/'miss' per cat)]
    for d, names, plays in games:
        final = plays[-1]["sc"]
        end_t = max(2400, plays[-1]["t"])
        # ── team runs ──
        last = (0, 0)
        run_side, run_pts, run_i, run_t, run_start = None, 0, 0, 0, (0, 0)
        def close_run(i_end, t_end):
            if run_side is not None and run_pts >= RUN_MIN and names[run_side] in ours and not _holed(plays, run_i, i_end, run_t, t_end):
                s = run_side
                start = (run_start[s], run_start[1 - s])
                runs.append(_row(d, names, s, {"size": run_pts, "start": start, "end": (start[0] + run_pts, start[1]),
                                              "spot": "Start" if run_start == (0, 0) else ("End" if i_end >= len(plays) else "")},
                                 plays, run_i, i_end, run_t, t_end, final))
        for i, p in enumerate(plays):
            sc = p["sc"]
            for s in (0, 1):
                pts = sc[s] - last[s]
                if pts > 0:
                    if run_side == s:
                        run_pts += pts
                    else:
                        close_run(i, p["t"])
                        run_side, run_pts, run_i, run_t, run_start = s, pts, i, p["t"], last
            last = sc
        close_run(len(plays), end_t)
        # ── droughts: time between a team's points ──
        for s in (0, 1):
            prev_t, prev_i, prev_sc = 0, 0, (0, 0)
            def close_dr(i_end, t_end, sc_end):
                if t_end - prev_t >= DROUGHT_MIN and names[s] in ours and not _holed(plays, prev_i, i_end, prev_t, t_end):
                    start = (prev_sc[s], prev_sc[1 - s])
                    droughts.append(_row(d, names, s, {"size": sc_end[1 - s] - prev_sc[1 - s], "start": start,
                                                     "end": (prev_sc[s], sc_end[1 - s]),
                                                     "spot": "Start" if prev_t == 0 else ("End" if i_end >= len(plays) else "")},
                                         plays, prev_i, i_end, prev_t, t_end, final))
            lastv = 0
            for i, p in enumerate(plays):
                if p["sc"][s] > lastv:
                    close_dr(i, p["t"], (plays[i - 1]["sc"] if i else (0, 0)))
                    prev_t, prev_i, prev_sc = p["t"], i + 1, p["sc"]
                    lastv = p["sc"][s]
            close_dr(len(plays), end_t, final)
        # ── player runs: a team's points in a row all by one player ──
        for s in (0, 1):
            cur, pts, st, i0, start, lastv = None, 0, None, 0, (0, 0), 0
            def close_pr(i_end):
                if cur and pts >= PLAYER_MIN and names[s] in ours:
                    pruns.append({"date": f"{d.month}/{d.day}/{d.year}", "team": names[s], "opp": names[1 - s], "player": cur,
                                  "size": pts, "st": st, "start": start,
                                  "spot": "Start" if start == (0, 0) else ("End" if i_end >= len(plays) else "")})
            for i, p in enumerate(plays):
                gain = p["sc"][s] - lastv
                if p["side"] == s and p["kind"] and p["kind"][0] in ("2", "3", "ft") and not p["team_play"]:
                    if gain > 0:
                        if p["who"] != cur:
                            close_pr(i)
                            cur, pts, st, i0 = p["who"], 0, _blank(), i
                            prev = plays[i - 1]["sc"] if i else (0, 0)
                            start = (prev[s], prev[1 - s])
                        pts += gain
                    if cur == p["who"]:
                        _add(st, p["kind"])
                elif gain > 0:          # points credited to nobody we can name: the run ends
                    close_pr(i)
                    cur, pts = None, 0
                lastv = p["sc"][s]
            close_pr(len(plays))
        # ── make / miss sequences ──
        for p in plays:
            k = p["kind"]
            if not k:
                continue
            ev = []
            if k[0] in ("2", "3", "ft"):
                ev.append((k[0], k[1]))
                if k[0] != "ft":
                    ev.append(("fg", k[1]))
            elif k[0] == "ast":
                ev.append(("ast", True))
            elif k[0] == "to":
                ev.append(("ast", False))
            team = names[p["side"]]
            if team not in ours:
                continue
            for cat, made in ev:
                seq.setdefault(("t", team, ""), []).append((d, names[1 - p["side"]], cat, made))
                if not p["team_play"]:
                    seq.setdefault(("p", team, p["who"]), []).append((d, names[1 - p["side"]], cat, made))
    # make / miss streaks: within a game and across games
    mm = {}
    for (scope, team, who), evs in seq.items():
        for cat in CATS:
            e = [x for x in evs if x[2] == cat]
            for made in (True, False):
                cur = None
                def close_mm(c, active):
                    if not c or c["n"] < 2:
                        return
                    dates = sorted(set(c["dates"]))
                    base = {"team": team, "player": who, "n": c["n"], "d0": dates[0].strftime("%-m/%-d/%Y"),
                            "d1": dates[-1].strftime("%-m/%-d/%Y"), "g": len(dates), "opps": c["opps"]}
                    mm.setdefault(f"{scope}_{cat}_{'make' if made else 'miss'}_multi", []).append({**base, "active": active})
                for x in e:
                    if x[3] == made:
                        if cur is None:
                            cur = {"n": 0, "dates": [], "opps": [], "by": {}}
                        cur["n"] += 1
                        cur["dates"].append(x[0])
                        if x[1] not in cur["opps"]:
                            cur["opps"].append(x[1])
                        cur["by"][x[0]] = cur["by"].get(x[0], 0) + 1
                    else:
                        close_mm(cur, False)
                        cur = None
                close_mm(cur, True)
                # within one game: the longest run of each game
                best = {}
                run, rd = 0, None
                for x in e:
                    if x[0] != rd:
                        run, rd = 0, x[0]
                    run = run + 1 if x[3] == made else 0
                    if run >= 2 and run > best.get(x[0], (0, ""))[0]:
                        best[x[0]] = (run, x[1])
                for dd, (n, opp) in best.items():
                    mm.setdefault(f"{scope}_{cat}_{'make' if made else 'miss'}_game", []).append(
                        {"team": team, "player": who, "n": n, "date": f"{dd.month}/{dd.day}/{dd.year}", "opp": opp})
    top = lambda rows, key: sorted(rows, key=key)[:TOP]
    out = {"games": len(games),
           # 12/31: runs, droughts and player runs in full (the Streaks tab's team / opponent filters search them all)
           "runs": sorted(runs, key=lambda r: (-r["size"], r["secs"])),
           "droughts": sorted(droughts, key=lambda r: (-r["secs"], -r["size"])),
           "pruns": sorted(pruns, key=lambda r: -r["size"])}
    for k, rows in mm.items():
        out[k] = top(rows, lambda r: (-r["n"], r.get("date") or r.get("d1")))
    return out


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(HERE))
    S = season_streaks()
    print(S["games"], "games")
    for r in S["runs"][:5]:
        print("run", r["size"], r["team"], "vs", r["opp"], r["date"], r["from"], "-", r["to"], r["secs"], "s", r["st"])
    for r in S["droughts"][:5]:
        print("drought", r["secs"], "s", r["team"], "vs", r["opp"], r["date"], "opp", r["size"], r["st"])
    for r in S["pruns"][:5]:
        print("player", r["size"], r["player"], r["team"], r["date"], r["st"])
    for k in ("p_3_make_multi", "p_3_make_game", "t_3_make_game", "p_ft_make_multi", "p_fg_miss_multi", "p_ast_make_multi"):
        for r in S.get(k, [])[:3]:
            print(k, r)
