"""Player skill projections (EvanMiya-style), 12/24/2026.

For every player, a projection of each skill going forward, from every game of his career (this season and, for a
returner, last season with the same team):
  - per possession (or per attempt / per chance), not per game;
  - each game adjusted for the opponent: the game's count is divided by (what that opponent allows / league)^beta;
  - recent games weigh more: game weight 0.5^(games since / half-life);
  - a prior at his position group's average (guards / wings / bigs), worth k "chances"; 3P% starts from the group's
    rate moved by his FT% (b per point of FT% above the league);
  - last season's games carry the typical one-year change of returners (freshman -> sophomore growth).
Half-life, k, beta and b are fitted per skill on the three previous seasons: predict each player's last 40% of a season
from his first 60% (plus last season), weighted by the chances in the 40%; the setting with the smallest error wins.

Writes internal_data/player_projections_<season>.json, read by generate_leaderboard.py (skill grades, the lollipop
chart, the Skills table). Reads box scores on disk only.

    python compute_player_projections.py [--season 2026-27] [--all-seasons] [--refit] [--preview]
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
from collections import defaultdict
from pathlib import Path

import numpy as np

import generate_team_stats as G
from ccc_config import DEFAULT_SEASON, schedule_dir

SEASONS = ["2016-17", "2017-18", "2018-19", "2019-20", "2021-22", "2022-23", "2023-24", "2024-25", "2025-26", "2026-27"]
OUT_DIR = Path("internal_data")
PARAMS_FILE = OUT_DIR / "player_projection_params.json"
GROUP = {"PG": "G", "s-PG": "G", "CG": "G", "WG": "W", "WF": "W", "S-PF": "B", "PF/C": "B", "C": "B"}

# skill: (label, needs real minutes, higher is better)
SKILLS = {
    "pts":  ("Scoring Volume", True, True),     # points per 100 of his possessions on the floor
    "p3":   ("3PT Shooting", False, True),
    "p2":   ("2PT Shooting", False, True),
    "ft":   ("Free Throws", False, True),
    "r3":   ("3PT Volume", True, True),         # threes tried per 100 possessions on the floor
    "orb":  ("Off Rebounding", True, True),     # OREB% of the chances while on the floor
    "drb":  ("Def Rebounding", True, True),
    "ast":  ("Assists", True, True),            # share of teammates' baskets he assisted while on the floor
    "tov":  ("Turnovers", False, False),        # TO% of his own plays
    "stl":  ("Steals", True, True),             # per 100 opponent possessions on the floor
    "blk":  ("Blocks", True, True),             # share of opponent twos while on the floor
    "pf":   ("Fouls", True, False),             # per 40 minutes
}
SCALE = {"pts": 100, "p3": 100, "p2": 100, "ft": 100, "r3": 100, "orb": 100, "drb": 100, "ast": 100, "tov": 100,
         "stl": 100, "blk": 100, "pf": 1}


def mk(v):
    return G.parse_made_att(v or "0-0")


def num(s, k):
    try:
        return int(s.get(k, "0") or 0)
    except ValueError:
        return 0


def totals(rows):
    t = defaultdict(int)
    for p in rows:
        if G.normalize_player_name(p.get("name", "")).startswith("TM ") or not p.get("stats"):
            continue
        s = p["stats"]
        for a, k in (("FG", "FGM-A"), ("3P", "3PM-A"), ("FT", "FTM-A")):
            m, at = mk(s.get(k))
            t[a + "M"] += m
            t[a + "A"] += at
        for k in ("OREB", "DREB", "AST", "STL", "BLK", "TO", "PF", "PTS", "MIN"):
            t[k] += num(s, k)
    return t


def poss(t, o):
    return max(1.0, 0.5 * ((t["FGA"] - t["OREB"] + t["TO"] + 0.44 * t["FTA"]) + (o["FGA"] - o["OREB"] + o["TO"] + 0.44 * o["FTA"])))


def pkey(name):
    n = G._player_merge_key(G.normalize_player_name(name))
    n = re.sub(r"\b(jr|sr|ii|iii|iv|v)\.?$", "", n.strip(), flags=re.I).strip()
    return re.sub(r"[^a-z0-9]+", " ", n.lower()).strip()


def load_season(season):
    """[(team, opp, date, real, tm_tot, op_tot, [(key, name, stats)])] for the season's in-system games."""
    G.SCHEDULES_DIR = schedule_dir(season)
    G._CANONICAL_TEAMS = None
    teams = list(G.all_teams())
    canon = {t for t, _ in teams}
    games = []
    for team, conf in teams:
        d = G.SCHEDULES_DIR / conf / team
        sched = json.load(open(d / "schedule.json")) if (d / "schedule.json").exists() else {}
        boxes = []
        for gd in sorted(d.iterdir()):
            if not gd.is_dir() or not gd.name[:8].isdigit():
                continue
            for f in gd.glob("*.json"):
                try:
                    bs = json.load(open(f, encoding="utf-8"))
                except ValueError:
                    continue
                bs["date"] = f"{int(gd.name[4:6])}/{int(gd.name[6:8])}/{gd.name[:4]}"
                bs["_d"] = gd.name[:8]
                boxes.append(bs)
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            boxes = G._own_boxscores(team, boxes, sched)
        for bs in boxes:
            tk, ok = G._find_team_key(team, bs), G._find_opponent_key(team, bs)
            if not tk or not ok:
                continue
            opp = G._resolve_team_name(ok)
            if opp not in canon:
                continue
            rows, orows = bs["teams"][tk], bs["teams"][ok]
            tt, ot = totals(rows), totals(orows)
            if tt["FGA"] < 20 or ot["FGA"] < 20:
                continue
            mq = (bs.get("minutes_quality") or {}).get(tk, {}).get("minutes")
            real = (mq in ("REAL", "PBP")) if mq else (150 <= tt["MIN"] <= 330)
            pl = [(pkey(p["name"]), G._player_merge_key(G.normalize_player_name(p["name"])), p["stats"])
                  for p in rows if p.get("stats") and not G.normalize_player_name(p.get("name", "")).startswith("TM ")]
            games.append((team, opp, bs["_d"], real, tt, ot, pl))
    return games


def chances(stat, s, tt, ot, P, real):
    """(made, chances) for one player-game, or None when the game can't measure it."""
    m3, a3 = mk(s.get("3PM-A"))
    mf, af = mk(s.get("FGM-A"))
    mt, at = mk(s.get("FTM-A"))
    mins = num(s, "MIN")
    if stat == "p3":
        return (m3, a3) if a3 else None
    if stat == "p2":
        return (mf - m3, af - a3) if af - a3 > 0 else None
    if stat == "ft":
        return (mt, at) if at else None
    if stat == "tov":
        n = af + 0.44 * at + num(s, "TO")
        return (num(s, "TO"), n) if n > 0 else None
    if not real or mins <= 0:
        return None
    share = min(1.0, mins / max(1.0, tt["MIN"] / 5))
    if stat == "pts":
        return num(s, "PTS"), P * share
    if stat == "r3":
        return a3, P * share
    if stat == "orb":
        return num(s, "OREB"), share * (tt["OREB"] + ot["DREB"])
    if stat == "drb":
        return num(s, "DREB"), share * (tt["DREB"] + ot["OREB"])
    if stat == "ast":
        n = share * tt["FGM"] - mf
        return (num(s, "AST"), n) if n > 0.5 else None
    if stat == "stl":
        return num(s, "STL"), P * share
    if stat == "blk":
        return num(s, "BLK"), share * (ot["FGA"] - ot["3PA"])
    if stat == "pf":
        return num(s, "PF"), mins / 40.0
    raise KeyError(stat)


def team_allowed(stat, o_vs, t_vs, P):
    """What a team's opponents did against it on this skill (team level), as (made, chances)."""
    o, t = o_vs, t_vs                     # o: the opponents' totals vs this team, t: this team's totals
    return {"pts": (o["PTS"], P), "p3": (o["3PM"], o["3PA"]), "p2": (o["FGM"] - o["3PM"], o["FGA"] - o["3PA"]),
            "ft": (o["FTM"], o["FTA"]), "r3": (o["3PA"], P), "orb": (o["OREB"], o["OREB"] + t["DREB"]),
            "drb": (o["DREB"], o["DREB"] + t["OREB"]), "ast": (o["AST"], o["FGM"]),
            "tov": (o["TO"], o["FGA"] + 0.44 * o["FTA"] + o["TO"]), "stl": (o["STL"], P),
            "blk": (o["BLK"], t["FGA"] - t["3PA"]), "pf": (o["PF"], o["MIN"] / 40.0 / 5 if o["MIN"] else 1.0)}[stat]


def season_tables(season, games):
    """Per player: [(date, opp, {stat: (made, chances)})]; per team per stat: allowed factor (allowed / league)."""
    allow = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))
    league = defaultdict(lambda: [0.0, 0.0])
    players = defaultdict(list)
    names = {}
    ngames = defaultdict(int)
    for team, opp, d, real, tt, ot, pl in games:
        P = poss(tt, ot)
        ngames[opp] += 1
        for st in SKILLS:
            if st == "pf" and not real:
                continue
            m, n = team_allowed(st, tt, ot, P)      # what this team did against opp = what opp allowed
            allow[opp][st][0] += m
            allow[opp][st][1] += n
            league[st][0] += m
            league[st][1] += n
        for key, name, s in pl:
            if not key:
                continue
            row = {}
            for st in SKILLS:
                c = chances(st, s, tt, ot, P, real)
                if c and c[1] > 0:
                    row[st] = c
            if row:
                players[(team, key)].append((d, opp, row))
                names[(team, key)] = name
    lg = {st: league[st][0] / league[st][1] for st in SKILLS if league[st][1]}
    fac = {}
    for t, by in allow.items():
        fac[t] = {}
        for st, (m, n) in by.items():
            if n > 0 and lg.get(st):
                # shrink the team's allowed rate toward the league (a team's allowed 3P% is mostly noise)
                # p3 / p2 / ft in attempts; the rest: five games' worth of the team's own chances
                k = {"p3": 600, "ft": 1500, "p2": 400}.get(st, 5 * n / max(1, ngames[t]))
                fac[t][st] = ((m + lg[st] * k) / (n + k)) / lg[st]
    for k in players:
        players[k].sort(key=lambda r: r[0])
    return players, names, fac, lg


def positions(season):
    out = {}
    p = OUT_DIR / f"player_positions_{season.replace('-', '_')}.csv"
    if p.exists():
        for r in csv.DictReader(open(p, encoding="utf-8")):
            out[(r["team"].strip(), pkey(r["name"]))] = GROUP.get(r["pos_class"].strip(), "W")
    return out


def load_all(seasons):
    data = {}
    for s in seasons:
        if not schedule_dir(s).exists():
            continue
        g = load_season(s)
        pl, names, fac, lg = season_tables(s, g)
        data[s] = dict(players=pl, names=names, fac=fac, lg=lg, pos=positions(s))
        print(f"  {s}: {len(g)} team-games, {len(pl)} players")
    return data


def prev_of(season):
    i = SEASONS.index(season)
    return SEASONS[i - 1] if i > 0 else None


def group_means(D, st):
    agg = defaultdict(lambda: [0.0, 0.0])
    for (team, key), games in D["players"].items():
        g = D["pos"].get((team, key), "W")
        for _, _, row in games:
            if st in row:
                agg[g][0] += row[st][0]
                agg[g][1] += row[st][1]
    lg = D["lg"].get(st, 0)
    return {g: (m / n if n else lg) for g, (m, n) in agg.items()} | {"_": lg}


def ft_rate(games_lists, lgft):
    m = n = 0.0
    for games in games_lists:
        for _, _, row in games:
            if "ft" in row:
                m += row["ft"][0]
                n += row["ft"][1]
    return (m + lgft * 30) / (n + 30)


def growth(data, st):
    """The typical one-season change of a returner (same team, same name), on the per-chance rate."""
    num_, den = 0.0, 0.0
    for s in SEASONS:
        p = prev_of(s)
        if s not in data or p not in data:
            continue
        A, B = data[p]["players"], data[s]["players"]
        for k, g2 in B.items():
            g1 = A.get(k)
            if not g1:
                continue
            m1 = sum(r[st][0] for _, _, r in g1 if st in r); n1 = sum(r[st][1] for _, _, r in g1 if st in r)
            m2 = sum(r[st][0] for _, _, r in g2 if st in r); n2 = sum(r[st][1] for _, _, r in g2 if st in r)
            if n1 > 0 and n2 > 0:
                w = 1 / (1 / n1 + 1 / n2)
                num_ += w * (m2 / n2 - m1 / n1)
                den += w
    return num_ / den if den else 0.0


def history(data, season, k, cut=None):
    """His games for a projection in `season`: last season's (same team) then this season's first `cut` games.
    [(made, chances, log opponent factor, from_last_season)] oldest first."""
    D = data[season]
    cur = D["players"].get(k, [])[:cut] if cut is not None else D["players"].get(k, [])
    out = []
    p = prev_of(season)
    if p in data:
        for d, opp, row in data[p]["players"].get(k, []):
            out.append((row, data[p]["fac"].get(opp, {}), 1))
    for d, opp, row in cur:
        out.append((row, D["fac"].get(opp, {}), 0))
    return out


def fit(data, train):
    """Grid-search half-life, prior strength, opponent beta (and b for 3P%) per skill."""
    params = {}
    for st in SKILLS:
        gr = growth(data, st)
        rows = []          # per player-season: the history arrays and the test rate
        for s in train:
            if s not in data or prev_of(s) not in data:
                continue
            D = data[s]
            gm = group_means(D, st)
            for k, games in D["players"].items():
                if len(games) < 12:
                    continue
                cut = int(len(games) * 0.6)
                test = [r[st] for _, _, r in games[cut:] if st in r]
                tm, tn = sum(t[0] for t in test), sum(t[1] for t in test)
                if tn <= 0:
                    continue
                h = [(r[st][0], r[st][1], math.log(f.get(st, 1.0)), last) for r, f, last in history(data, s, k, cut) if st in r]
                if not h:
                    continue
                ftp = ft_rate([games[:cut]] + ([data[prev_of(s)]["players"].get(k, [])] if prev_of(s) in data else []), D["lg"]["ft"])
                rows.append((np.array(h), gm.get(D["pos"].get(k, "W"), gm["_"]), ftp - D["lg"]["ft"], tm / tn, tn))
        if not rows:
            continue
        pid = np.concatenate([np.full(len(r[0]), i) for i, r in enumerate(rows)])
        H = np.concatenate([r[0] for r in rows])
        age = np.concatenate([np.arange(len(r[0]) - 1, -1, -1) for r in rows]).astype(float)
        prior = np.array([r[1] for r in rows]); dft = np.array([r[2] for r in rows])
        test = np.array([r[3] for r in rows]); tn = np.array([r[4] for r in rows])
        x, n, lf, last = H[:, 0], H[:, 1], H[:, 2], H[:, 3]
        x = x + last * n * gr
        nmed = float(np.median(n[n > 0]))
        best = None
        for hl in (3, 6, 12, 25, 50, 1e9):
            w = 0.5 ** (age / hl)
            for beta in (0.0, 0.5, 1.0):
                xa = x / np.exp(beta * lf)
                SX = np.bincount(pid, w * xa, len(rows)); SN = np.bincount(pid, w * n, len(rows))
                for b in ((0.0, 0.3, 0.6, 0.9) if st == "p3" else (0.0,)):
                    pr = prior + b * dft
                    for c in (0.5, 1, 2, 4, 8, 16, 32, 64):
                        k = c * nmed
                        r = (k * pr + SX) / (k + SN)
                        loss = float(np.sum(tn * (r - test) ** 2) / np.sum(tn))
                        if best is None or loss < best[0]:
                            best = (loss, hl, k, beta, b)
        # the error of the plain season-so-far rate, to show the gain
        SX0 = np.bincount(pid, x * (last == 0), len(rows)); SN0 = np.bincount(pid, n * (last == 0), len(rows))
        ok = SN0 > 0
        raw = float(np.sum(tn[ok] * (SX0[ok] / SN0[ok] - test[ok]) ** 2) / np.sum(tn[ok]))
        params[st] = dict(half_life=best[1], k=round(best[2], 3), beta=best[3], b=best[4], growth=gr,
                          loss=best[0], loss_raw=raw, n=len(rows))
        print(f"  {st:4s} half-life {best[1]:>6g}  k {best[2]:7.2f}  beta {best[3]}  b {best[4]}  growth {gr * SCALE[st]:+.2f}"
              f"  error {best[0]:.5f} vs season-so-far {raw:.5f} ({len(rows)} player-seasons)")
    return params


def project(data, season, params):
    D = data[season]
    out = {}
    top = sorted(D["fac"], key=lambda t: D["fac"][t].get("pts", 1.0))[:25]       # the 25 stingiest per possession
    ftop = {st: float(np.mean([D["fac"][t].get(st, 1.0) for t in top])) for st in SKILLS}
    gms = {st: group_means(D, st) for st in SKILLS}
    for k, games in D["players"].items():
        team, key = k
        grp = D["pos"].get(k, "W")
        hist = history(data, season, k)
        prev_games = data[prev_of(season)]["players"].get(k, []) if prev_of(season) in data else []
        ftp = ft_rate([games, prev_games], D["lg"]["ft"])
        rec = {}
        for st, P in params.items():
            h = [(r[st][0], r[st][1], math.log(f.get(st, 1.0)), last) for r, f, last in hist if st in r]
            if not h:
                continue
            nn = len(h)
            sx = sn = 0.0
            for i, (x, n, lf, last) in enumerate(h):
                w = 0.5 ** ((nn - 1 - i) / P["half_life"])
                sx += w * (x + last * n * P["growth"]) / math.exp(P["beta"] * lf)
                sn += w * n
            pr = gms[st].get(grp, gms[st]["_"]) + (P["b"] * (ftp - D["lg"]["ft"]) if st == "p3" else 0)
            r = (P["k"] * pr + sx) / (P["k"] + sn)
            cm = sum(rr[st][0] for _, _, rr in games if st in rr); cn = sum(rr[st][1] for _, _, rr in games if st in rr)
            sc = SCALE[st]
            rec[st] = [round(r * sc, 2), round(r * ftop[st] ** P["beta"] * sc, 2),
                       round(cm / cn * sc, 2) if cn else None, round(sn, 1)]
        if rec:
            out[f"{team}|{D['names'][k]}"] = dict(g=grp, gp=len(games), s=rec)
    return out


def career_table(data, season, proj):
    """For this season's players: each earlier season's raw rate (same team), for the progression line."""
    for name_key, rec in proj.items():
        team, name = name_key.split("|", 1)
        k = (team, pkey(name))
        prog = {}
        for s in SEASONS[:SEASONS.index(season) + 1]:
            if s not in data or k not in data[s]["players"]:
                continue
            g = data[s]["players"][k]
            prog[s] = {st: round(sum(r[st][0] for _, _, r in g if st in r) / n * SCALE[st], 2)
                       for st in SKILLS if (n := sum(r[st][1] for _, _, r in g if st in r)) > 0}
        if len(prog) > 1:
            rec["c"] = prog


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", default=DEFAULT_SEASON)
    ap.add_argument("--all-seasons", action="store_true", help="Write every season's projections (for past seasons' pages)")
    ap.add_argument("--refit", action="store_true", help="Refit the settings on the three seasons before this one")
    ap.add_argument("--preview", nargs="*", help="Print these players' projections (Team|Name)")
    a = ap.parse_args()
    seasons = SEASONS if a.all_seasons else [s for s in SEASONS if SEASONS.index(s) >= SEASONS.index(a.season) - (4 if a.refit or not PARAMS_FILE.exists() else 1)
                                             and SEASONS.index(s) <= SEASONS.index(a.season)]
    print("Loading box scores...")
    data = load_all(seasons)
    if a.refit or not PARAMS_FILE.exists():
        i = SEASONS.index(a.season)
        print("Fitting each skill's settings:")
        params = fit(data, SEASONS[max(0, i - 3):i])
        json.dump(params, open(PARAMS_FILE, "w"), indent=1)
    params = json.load(open(PARAMS_FILE))
    todo = [s for s in seasons if s in data] if a.all_seasons else [a.season]
    for s in todo:
        proj = project(data, s, params)
        if s == a.season:
            career_table(data, s, proj)
        meta = {st: [SKILLS[st][0], SKILLS[st][2]] for st in params}
        path = OUT_DIR / f"player_projections_{s.replace('-', '_')}.json"
        json.dump({"season": s, "skills": meta, "players": proj}, open(path, "w"), separators=(",", ":"))
        print(f"  {s}: {len(proj)} players -> {path}")
        if a.preview and s == a.season:
            for k in a.preview:
                print(k, json.dumps(proj.get(k)))


if __name__ == "__main__":
    main()
