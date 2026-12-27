#!/usr/bin/env python3
"""CCC BPR (Bayesian Performance Rating, EvanMiya's method fitted to CCC data).

Box BPR: each player's box stats per 100 possessions (strict box games, the same checks as compute_ccc_bpm.py;
shrunk toward the league rate by 150 possessions), weighted by box weights fitted to the league's play-by-play
stints - what each stat says about the points his team scores (offense) and allows (defense) while he is on the
floor, with the other nine and home court in the fit. OBPR / DBPR / BPR: the stints themselves (who was on the floor
and the points each way, internal_data/pbp_stints/<season>.json from compute_pbp_lineups.py, garbage time and
repaired stretches out) as a ridge regression shrunk toward each player's Box BPR - offense and defense separately,
adjusted for teammates and the opponents on the floor. Points per 100 possessions above (DBPR: below, allowed) CCC
average with nine average players; BPR = OBPR + DBPR. A player with box games but no clean stints keeps his Box BPR.

Tested on 2026-27 (5-fold, held-out games, the box stats rebuilt without them): the fitted box weights beat BPM
(any scale) at predicting held-out stints, and the stints on top of the box prior helped again (4 of 5 folds,
the 5th even). Ridge strengths below are the ones that test picked.

    python3 compute_bpr.py --season 2026-27     # -> internal_data/ccc_bpr_<season>.json / .csv
"""
import argparse
import csv
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np

import compute_ccc_bpm as cb
from ccc_config import DEFAULT_SEASON

FEAT = ["PTS", "FGA", "3PA", "FTA", "AST", "TO", "OREB", "DREB", "STL", "BLK", "PF"]
SHRINK_POSS = 150.0   # box rates: possessions of league-average stats added to each player's
BOX_RIDGE = 1e6       # ridge on the box weights
PBP_RIDGE = 2000.0    # ridge pulling each player's on-court ratings toward his Box BPR


def box_lines():
    """team -> [(game key, team totals, opp totals, [(name, line)])] over strict box games."""
    out = defaultdict(list)
    for _conf, team, tdir in cb.iter_team_dirs(cb.SCHEDULES_DIR):
        for gp in sorted(tdir.glob("*/*.json")):
            try:
                g = json.load(gp.open())
            except Exception:
                continue
            T = g.get("teams") or {}
            opp = g.get("home") if g.get("visitor") == team else g.get("visitor")
            if team not in T or opp not in T:
                continue
            sc = g.get("score") or {}
            tt, tp = cb.parse_team_box(T[team])
            ot, _ = cb.parse_team_box(T[opp])
            # same rule as compute_ccc_bpm.py: the team's own minutes must be real; the opponent's only when present
            if tt is None or ot is None or tt["MIN"] < 190 or (ot["MIN"] >= 190 and abs(tt["MIN"] - ot["MIN"]) > 15):
                continue
            if cb.parse_int(sc.get(team)) != tt["PTS"] or cb.parse_int(sc.get(opp)) != ot["PTS"]:
                continue
            try:
                d = datetime.strptime(g["date"], "%m/%d/%Y").date().isoformat()
            except (KeyError, ValueError):
                continue
            out[team].append(((d,) + tuple(sorted([team, opp])), tt, ot, [(cb.clean_name(n), l) for n, l in tp]))
    return out


def box_features(lines):
    """(team, player) -> (stats per 100 above league, shrunk), and the league rates."""
    raw = {}
    for team, gl in lines.items():
        T, O = defaultdict(float), defaultdict(float)
        P = defaultdict(lambda: defaultdict(float))
        for _gk, tt, ot, pl in gl:
            for k in cb.BASE_STATS:
                T[k] += tt[k]
                O[k] += ot[k]
            for n, l in pl:
                for k in cb.BASE_STATS:
                    P[n][k] += l[k]
        if T["MIN"] <= 0:
            continue
        poss = (cb.possessions(T) + cb.possessions(O)) / 2
        for n, t in P.items():
            pp = poss * 5 * t["MIN"] / T["MIN"]
            if pp > 0:
                raw[(team, n)] = (np.array([t[f] for f in FEAT]), pp)
    if not raw:
        return {}, None
    lg = 100 * sum(v[0] for v in raw.values()) / sum(v[1] for v in raw.values())
    return {k: (100 * c + lg * SHRINK_POSS) / (pp + SHRINK_POSS) - lg for k, (c, pp) in raw.items()}, lg


def stint_obs(games):
    """One row per side of each clean stint: offense five, defense five, points per 100, possessions, home court."""
    obs = []
    for g in games:
        neutral = g.get("site") == "neutral"
        for s in g["stints"]:
            if s.get("gt") or s.get("unsure"):
                continue
            for side in (0, 1):
                ot, dt = (g["visitor"], g["home"]) if side == 0 else (g["home"], g["visitor"])
                op, dp = (s["v"], s["h"]) if side == 0 else (s["h"], s["v"])
                poss = s["poss"][side]
                if poss <= 0:
                    continue
                obs.append(([(ot, n) for n in op], [(dt, n) for n in dp], s["pts"][side], poss,
                            0 if neutral else (1 if side else -1)))
    return obs


def ridge(X, y, w, lam, prior=None, free_last=True):
    A = (X.T * w) @ X + lam * np.eye(X.shape[1])
    if free_last:
        A[-1, -1] -= lam - 1e-6
    p = np.zeros(X.shape[1]) if prior is None else prior
    return p + np.linalg.solve(A, X.T @ (w * (y - X @ p)))


def build(season):
    cb._set_season(season)
    sy = season.replace("-", "_")
    stints_path = Path(f"internal_data/pbp_stints/{season}.json")
    if not stints_path.exists():
        print(f"No play-by-play stints for {season} ({stints_path}); BPR not built")
        return None
    obs = stint_obs(json.load(open(stints_path))["games"])
    F, lg_rates = box_features(box_lines())
    if not obs or not F:
        print("Not enough data for BPR")
        return None
    lg = sum(o[2] for o in obs) * 100 / sum(o[3] for o in obs)
    y = np.array([100 * o[2] / o[3] - lg for o in obs])
    w = np.array([o[3] for o in obs])
    nf = len(FEAT)

    # 1) box weights: stint points per 100 ~ the offense five's box rates + the defense five's + home court
    Xb = np.zeros((len(obs), 2 * nf + 1))
    for r, (ok, dk, _p, _w, hc) in enumerate(obs):
        for k in ok:
            if k in F:
                Xb[r, :nf] += F[k]
        for k in dk:
            if k in F:
                Xb[r, nf:2 * nf] += F[k]
        Xb[r, -1] = hc
    bw = ridge(Xb, y, w, BOX_RIDGE)
    box_o = {k: float(v @ bw[:nf]) for k, v in F.items()}
    box_d = {k: float(-(v @ bw[nf:2 * nf])) for k, v in F.items()}   # + = fewer points allowed

    # 2) on-court ratings shrunk toward the box prior
    players = sorted({k for o in obs for k in o[0] + o[1]})
    idx = {k: i for i, k in enumerate(players)}
    P = len(players)
    X = np.zeros((len(obs), 2 * P + 1))
    for r, (ok, dk, _p, _w, hc) in enumerate(obs):
        for k in ok:
            X[r, idx[k]] = 1
        for k in dk:
            X[r, P + idx[k]] = 1
        X[r, -1] = hc
    prior = np.array([box_o.get(k, 0.0) for k in players] + [-box_d.get(k, 0.0) for k in players] + [bw[-1]])
    b = ridge(X, y, w, PBP_RIDGE, prior)
    obpr = {k: float(b[idx[k]]) for k in players}
    dbpr = {k: float(-b[P + idx[k]]) for k in players}

    # 3) on-court counts: possessions, +/-, team efficiency adjusted for the opponents on the floor
    acc = defaultdict(lambda: defaultdict(float))
    for ok, dk, pts, poss, _hc in obs:
        opp_d = sum(dbpr.get(k, 0.0) for k in dk)    # the defense he faced (+ = good)
        opp_o = sum(obpr.get(k, 0.0) for k in ok)    # the offense his defense faced
        for k in ok:
            a = acc[k]; a["op"] += poss; a["pf"] += pts; a["oadj"] += opp_d * poss
        for k in dk:
            a = acc[k]; a["dp"] += poss; a["pa"] += pts; a["dadj"] += opp_o * poss

    rows = []
    for k in sorted(set(F) | set(players)):
        team, name = k
        bo, bd = box_o.get(k), box_d.get(k)
        o, d = obpr.get(k, bo), dbpr.get(k, bd)
        if o is None or d is None:
            continue
        a = acc.get(k, {})
        op, dp = a.get("op", 0.0), a.get("dp", 0.0)
        aoe = round(100 * a["pf"] / op + a["oadj"] / op, 1) if op else None
        ade = round(100 * a["pa"] / dp - a["dadj"] / dp, 1) if dp else None
        rows.append({
            "team": team, "player": name,
            "obpr": round(o, 2), "dbpr": round(d, 2), "bpr": round(o + d, 2),
            "box_obpr": round(bo, 2) if bo is not None else None,
            "box_dbpr": round(bd, 2) if bd is not None else None,
            "box_bpr": round(bo + bd, 2) if bo is not None else None,
            "off_poss": round(op), "def_poss": round(dp),
            "adj_off_eff": aoe, "adj_def_eff": ade,
            "adj_eff_margin": round(aoe - ade, 1) if aoe is not None and ade is not None else None,
            "plus_minus": int(a.get("pf", 0) - a.get("pa", 0)) if op or dp else None,
        })
    rows.sort(key=lambda r: -r["bpr"])
    result = {
        "season": season, "generated": datetime.now().isoformat(timespec="seconds"),
        "league_pts_per100": round(lg, 2), "stint_rows": len(obs), "games": len(json.load(open(stints_path))["games"]),
        "home_court_per100": round(float(b[-1]), 2),
        "box_weights": {f: {"league_per100": round(float(lg_rates[i]), 2), "offense": round(float(bw[i]), 4),
                            "defense_allowed": round(float(bw[nf + i]), 4)} for i, f in enumerate(FEAT)},
        "players": rows,
    }
    out = Path(f"internal_data/ccc_bpr_{sy}")
    out.with_suffix(".json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    fields = list(rows[0].keys())
    with out.with_suffix(".csv").open("w", newline="", encoding="utf-8") as f:
        wr = csv.DictWriter(f, fieldnames=fields)
        wr.writeheader()
        wr.writerows(rows)
    print(f"Saved {out}.json / .csv: {len(rows)} players ({len(players)} with stints), {len(obs)} stint rows")
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--season", default=DEFAULT_SEASON)
    args = ap.parse_args()
    res = build(args.season)
    if res:
        print("Top 10 BPR:")
        for r in res["players"][:10]:
            print(f"  {r['player']:24s} {r['team']:20s} {r['bpr']:6.2f} (O {r['obpr']:5.2f} / D {r['dbpr']:5.2f})")


if __name__ == "__main__":
    main()
