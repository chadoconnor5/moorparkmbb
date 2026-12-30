#!/usr/bin/env python3
"""Publish the team ratings the possession tracker adjusts Moorpark's games against.

Writes ../poss/ratings.json next to the possession tracker: every in-system team's current
opponent-adjusted ORtg / DRtg and four factors (advanced_analytics.json, from
update_advanced_analytics.py), games played, the name aliases, the home-court edge, and
Moorpark's player season lines (all games / quality games, from the public box scores).
These are the leaderboard's own public numbers; no tracker or lineup data goes in.

The teams we play or might play also get their own file, ../poss/teams/<team>.json, listed in ratings.json
under "teamFiles": Moorpark, every team on Moorpark's schedule.json ("scheduled"), and every team in
tracker_teams.txt (potential opponents: a tournament field, one per line, short names like RCC / CCSF work).
Files for teams that drop off both lists are removed.
  team    - its season stats: record, totals and averages for and against (team_summary.json) and the
            season's advanced numbers (advanced_analytics.json, without the per-game lists)
  players - every player: jersey number, box-score season lines (all games / quality games, the same shape
            as Moorpark's playerSeason) and his advanced numbers (eFG%, TS%, usage, ORtg/DRtg, rates...)
  table   - the leaderboard's Team Stats table: its Basic and Advanced rows (load_full_rosters) and each player's
            State Rank on the ranked stats, by the page's own qualification rules, and PORPAGATU! (porp, ranked
            statewide among players with 30%+ of minutes)
The tracker downloads the files for the opponents on its schedule (and keeps them for offline gyms), so an
opponent's five gets the same THIS FIVE labels as ours. Each file is ~10-20 KB.

The tracker downloads it when it opens online, keeps a copy for offline gyms, and
re-adjusts every tracked game against it, so a game from November is always graded against
what that opponent turned out to be. Run it after update_advanced_analytics.py --all;
generate_leaderboard.py runs it at the end of every build.

    python3 export_ratings.py
    python3 export_ratings.py --season 2026-27 --out ../poss/ratings.json
"""
import argparse
import csv
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path

import update_advanced_analytics as uaa
import adjust_lineups as al
from ccc_config import TRACKER_SEASON
import season_rosters

OUT = Path(__file__).resolve().parent.parent / "poss" / "ratings.json"
SLUG = lambda t: re.sub(r"[^a-z0-9]+", "_", t.lower()).strip("_")


def schedule_opponents(season, team="Moorpark"):
    """The in-system teams on Moorpark's schedule.json for the season (canonical names)."""
    out = []
    for f in Path(f"{season} Teams Schedules").glob(f"*/{team}/schedule.json"):
        try:
            games = json.load(open(f)).get("games") or []
        except (OSError, ValueError):
            continue
        for g in games:
            t = uaa.resolve_opponent(g.get("opponent") or "")
            if t and t != team and t not in out:
                out.append(t)
    return out


TRACKER_TEAMS = Path(__file__).resolve().parent / "tracker_teams.txt"
# Bracket / schedule short names (the tracker's TEAM_ABBR has the same ones).
SHORT = {"rcc": "Riverside", "ccsf": "San Francisco", "sbvc": "San Bernardino Valley", "east la": "East Los Angeles",
         "elac": "East Los Angeles", "west la": "West LA", "wlac": "West LA", "lacc": "Los Angeles City", "smc": "Santa Monica",
         "sbcc": "Santa Barbara", "mt sac": "Mt. San Antonio", "msjc": "Mt. San Jacinto", "avc": "Antelope Valley", "coc": "Canyons",
         "occ": "Orange Coast", "ivc": "Irvine Valley", "lbcc": "Long Beach", "pcc": "Pasadena City", "cos": "Sequoias", "fcc": "Fresno"}


def potential_opponents(ratings, path=TRACKER_TEAMS):
    """tracker_teams.txt: one team per line (# comments ok). Returns (teams found, lines not matched)."""
    found, missing = [], []
    try:
        lines = open(path).read().splitlines()
    except OSError:
        return found, missing
    for ln in lines:
        n = ln.split("#")[0].strip()
        if not n:
            continue
        n2 = SHORT.get(re.sub(r"[.']", "", n).lower().strip(), n)
        t = n2 if n2 in ratings else uaa.resolve_opponent(n2)
        if t and t in ratings:
            if t not in found:
                found.append(t)
        else:
            missing.append(n)
    return found, missing


def _load(p):
    try:
        return json.load(open(p))
    except (OSError, ValueError):
        return {}


# ---- The leaderboard's Team Stats table (Basic / Advanced, %Poss bands, State Rank rows), for the tracker ----
# Rows come from generate_leaderboard.load_full_rosters() and ranks from its player pool (load_players(), the
# page's DATA) with the page's own rules (TS_RANK_STATS / __tsQualifies / advSchoolNeedsRelaxedCat in
# generate_leaderboard.py) - keep these in step with that JS.
TS_RANK_STATS = [("ind_ortg", "min30", False), ("efg_pct", "cat", False), ("ts_pct", "cat", False),
                 ("oreb_pct", "min30", False), ("dreb_pct", "min30", False), ("ast_rate", "min30", False),
                 ("tov_pct", "min30", True), ("blk_pct", "min30", False), ("stl_pct", "min30", False),
                 ("fc_per_40", "min30", True), ("fd_per_40", "min30", False), ("ft_rate", "cat", False),
                 ("ftp", "cat", False), ("twop", "cat", False), ("tpp", "cat", False)]
ADV_CAT_MIN_PCT = {"efg_pct": 50, "ts_pct": 50, "ft_rate": 50}
ADV_CAT_ATTEMPT_MIN = {"twop": "twoa", "tpp": "tpa", "ftp": "fta"}
ADV_RATE_GP_MIN, ADV_RATE_ATTEMPTS_PER_GAME_MIN, MIN_PCT_QUAL = 20, 2.5, 30
ADV_RELAXED_CAT_KEYS = {"efg_pct", "ts_pct", "ft_rate", "twop", "tpp", "ftp"}
# %Poss bands (the page's TS_USAGE_BANDS): ORtg is ranked within the player's band.
USAGE_BANDS = [28, 24, 20, 16, 12, -1]
usage_band = lambda u: next((i for i, f in enumerate(USAGE_BANDS) if (u or 0) > f), len(USAGE_BANDS) - 1)


def state_ranks(pool):
    """{(name, school): {stat: rank}} plus {stat: number ranked}, as the leaderboard's Team Stats page ranks."""
    import generate_leaderboard as gl
    apg = lambda p, k: (p.get(k) or 0) / p["gp"] if p.get("gp") else 0

    def value(p, k):
        if p.get(k) is not None:
            return p[k]
        fga = p.get("fga") or 0
        if k == "efg_pct" and fga > 0:
            return ((p.get("fgm") or 0) + 0.5 * (p.get("tpm") or 0)) / fga * 100
        if k == "ts_pct":
            d = 2 * (fga + 0.44 * (p.get("fta") or 0))
            return (p.get("pts") or 0) / d * 100 if d > 0 else None
        if k == "ft_rate" and fga > 0:
            return (p.get("fta") or 0) / fga * 100
        return None

    def standard(p, k):
        if (p.get("min_pct") or 0) < ADV_CAT_MIN_PCT.get(k, MIN_PCT_QUAL):
            return False
        a = ADV_CAT_ATTEMPT_MIN.get(k)
        return not (a and (apg(p, a) < ADV_RATE_ATTEMPTS_PER_GAME_MIN or (p.get("gp") or 0) < ADV_RATE_GP_MIN))

    def relaxed(p, k):
        gp_ok = (p.get("gp") or 0) >= ADV_RATE_GP_MIN
        if k == "efg_pct":
            return gp_ok and apg(p, "fga") >= gl.EFG_FGA_PER_GAME_MIN
        if k == "ts_pct":
            return gp_ok and apg(p, "fga") + apg(p, "fta") >= gl.TS_ATT_PER_GAME_MIN
        if k == "ft_rate":
            return gp_ok
        a = ADV_CAT_ATTEMPT_MIN.get(k)
        return bool(a) and gp_ok and apg(p, a) >= ADV_RATE_ATTEMPTS_PER_GAME_MIN

    by_school, cache = {}, {}
    for p in pool:
        by_school.setdefault(p["school"], []).append(p)

    def needs_relaxed(school, k):
        if k not in ADV_RELAXED_CAT_KEYS:
            return False
        if (school, k) not in cache:
            sp = by_school.get(school, [])
            if not any(p.get("region") in ("North", "South") for p in sp):
                cache[(school, k)] = False
            elif sp and all(p.get("fm") for p in sp):
                cache[(school, k)] = True
            else:
                cache[(school, k)] = not any(standard(p, k) and value(p, k) is not None for p in sp)
        return cache[(school, k)]

    def qualifies(p, k, mode):
        if p.get(k) is None:
            return False
        if mode == "cat":
            return relaxed(p, k) if needs_relaxed(p["school"], k) else (p.get("min_pct") or 0) >= 50
        return (p.get("min_pct") or 0) >= 30

    ranks, totals = {}, {}
    for k, mode, asc in TS_RANK_STATS:
        q = [p for p in pool if qualifies(p, k, mode)]
        q.sort(key=lambda p: p[k] if asc else -p[k])   # stable, like the page's Array.sort
        totals[k] = len(q)
        seen = {}
        for i, p in enumerate(q):
            if k == "ind_ortg":   # ORtg: ranked within the player's %Poss band, statewide (the page's __tsUsageBand)
                b = usage_band(p.get("usage_pct"))
                seen[b] = seen.get(b, 0) + 1
                ranks.setdefault((p["name"], p["school"]), {})[k] = seen[b]
                ranks[(p["name"], p["school"])]["ortg_band"] = b
            else:
                ranks.setdefault((p["name"], p["school"]), {})[k] = i + 1
        if k == "ind_ortg":
            totals["ortg_band"] = [seen.get(b, 0) for b in range(len(USAGE_BANDS))]
    return ranks, totals


# ---- Composite role labels: each role blends the related factors, as 0-100 percentiles ----
# A factor is a percentile among the state's qualified players (30%+ of minutes): a ranked stat's State Rank turned
# into "how good" (ORtg within its %Poss band), or a raw share (usage, 3PA rate, attempts a game) by how much.
# When a Synergy export exists for the player (internal_data/synergy_players_<team>_<season>.json, or
# synergy_archetypes.json for Moorpark), its shot-type percentiles (at the rim, 3PT, catch-and-shoot, pull-up; already
# national percentiles) join the blend with their own weights. Each composite has a gate (who it can describe at all)
# and a cut calibrated on the state's box-score scores: the label goes to scores at or past that percentile of the
# gated, qualified pool (top = strengths, weak = shortcomings, scored as 100 - the blend). The tracker reads row["comp"]
# (scores, null when the gate fails) and rankOf["compCut"] (the cuts); sit.js autoLabels holds the why lines.
SYN_KEYS = {"syn_rim": "at_rim_pps_rank", "syn_three": "three_pt_pps_rank", "syn_cs": "catch_shoot_pps_rank",
            "syn_pull": "dribble_jumper_pps_rank"}
_pg = lambda p, k: (p.get(k) or 0) / p["gp"] if p.get("gp") else 0
_rate = lambda p: p["tpa_rate"] if p.get("tpa_rate") is not None else (100 * (p.get("tpa") or 0) / p["fga"] if p.get("fga") else None)
COMPOSITES = {
    # name: (gate, box factors, Synergy factors, cut, weak)
    "interior": (lambda p: (_rate(p) or 100) < 25 and _pg(p, "twoa") >= 3,
                 {"twop": 35, "inside": 20, "ft_rate": 20, "twoa_pg": 15, "oreb_pct": 10}, {"syn_rim": 40}, 0.20, False),
    "shooter": (lambda p: _pg(p, "tpa") >= 2 or (_rate(p) or 0) >= 35,
                {"tpp_vol": 60, "tpa_pg": 20, "tpa_rate": 20}, {"syn_three": 30, "syn_cs": 15, "syn_pull": 10}, 0.35, False),
    "elite_shooter": (lambda p: _pg(p, "tpa") >= 2 or (_rate(p) or 0) >= 35,
                      {"tpp_vol": 80, "tpa_pg": 10, "tpa_rate": 10}, {"syn_three": 30, "syn_cs": 15, "syn_pull": 10}, 0.10, False),   # the elite tier is about accuracy
    "poor3": (lambda p: _pg(p, "tpa") >= 2 or (_rate(p) or 0) >= 35, {"tpp_vol": 100}, {"syn_three": 30, "syn_cs": 10, "syn_pull": 10}, 0.30, True),
    "slasher": (lambda p: (_rate(p) or 100) < 25 and _pg(p, "twoa") >= 2,
                {"ft_rate": 35, "fd_per_40": 30, "twoa_pg": 20, "usage_pct": 15}, {"syn_rim": 25}, 0.25, False),
    "all_around": (lambda p: 25 <= (_rate(p) or 0) <= 55, {"ts_pct": 30, "tsadd100": 10, "ft_rate": 30, "balance": 30}, {"syn_rim": 15, "syn_three": 15}, 0.25, False),
    "draws": (lambda p: True, {"fd_per_40": 50, "ft_rate": 50}, {}, 0.20, False),
    "struggles_in": (lambda p: _pg(p, "twoa") >= 3, {"twop": 100}, {"syn_rim": 40}, 0.20, True),
    # TSAdd/100 (box_rates) backs the efficiency roles: points above a league-average shooter, so volume counts too
    "eff_role": (lambda p: (p.get("usage_pct") or 99) < 20, {"ind_ortg": 45, "ts_pct": 25, "tsadd100": 15, "tov_pct": 15}, {}, 0.10, False),
    "ineff_vol": (lambda p: (p.get("usg_pct") or 0) >= 24, {"ts_pct": 35, "tsadd100": 25, "ind_ortg": 25, "tov_pct": 15}, {}, 0.30, True),   # gate: Usg% (12/29)
    # Floor general (12/30, the user): one a team at most, the best of this score among his team's 20%+ %Poss players
    # (auto_labels / floor_general_of); the score is assists, ball security (box Ast/TO) and how much he carries (%Poss)
    "floor_gen": (lambda p: True, {"ast_rate": 45, "ast_tov": 25, "usage_pct": 30}, {}, 0.10, False),
    "rim_prot": (lambda p: True, {"blk_pct": 60, "blk100": 15, "dreb_pct": 25}, {}, 0.15, False),
    "ball_hawk": (lambda p: True, {"stl_pct": 75, "stl100": 25}, {}, 0.20, False),
    # Scorer: the volume scoring threat, whatever the style (points produced a game leads; points a game and usage back it)
    "scorer": (lambda p: True, {"pprod_pg": 50, "ppg": 15, "usage_pct": 15, "shots100": 10, "tsadd100": 10}, {}, 0.10, False),
    # Scorer for teams without reliable minutes (12/29): box score only (points, true shot attempts a game, TS%), the same
    # top 10% of the qualified players. "scorer" needs minutes, so no low-info player had ever been a Scorer (2016-27).
    "scorer_box": (lambda p: True, {"ppg": 60, "tsa_pg": 25, "ts_pct": 15}, {}, 0.10, False),
}
# rTS% and 3PR need no factor of their own: rTS% ranks players exactly as TS% does, 3PR is tpa_rate, and 3P rTS% is 3P%.
BOX_RATES = ("tsadd100", "shots100", "stl100", "blk100")


def box_rates(pool, teams):
    """Databallr's per-100 box rates on each player (the leaderboard's boxRate): TSAdd/100 = points above a
    league-average shooter on his true shot attempts (FGA + 0.44 FTA); SHOTS/100, STL/100, BLK/100. Per 100 possessions
    on the floor = his team's possessions a game x his minutes / 40 x games; None on false-minutes teams."""
    pts, tsa = sum(p.get("pts") or 0 for p in pool), sum((p.get("fga") or 0) + 0.44 * (p.get("fta") or 0) for p in pool)
    lg = pts / (2 * tsa) if tsa else None
    pace = {t["team"]: t.get("possessions") or t.get("tempo") or 0 for t in teams}
    for p in pool:
        on = pace.get(p["school"], 0) * (p.get("mpg") or 0) / 40 * (p.get("gp") or 0) if not p.get("fm") else 0
        a = (p.get("fga") or 0) + 0.44 * (p.get("fta") or 0)
        p.update(dict.fromkeys(BOX_RATES))
        if on > 0:
            p.update(tsadd100=round(100 * ((p.get("pts") or 0) - lg * 2 * a) / on, 1) if a and lg else None,
                     shots100=round(100 * a / on, 1) if a else None,
                     stl100=round(100 * (p.get("spg") or 0) * p["gp"] / on, 1), blk100=round(100 * (p.get("bpg") or 0) * p["gp"] / on, 1))


def load_synergy(season):
    """{(name, team slug): Synergy shot_types} from every synergy_players_<team>_<season>.json and synergy_archetypes.json."""
    d, out = Path(__file__).resolve().parent / "internal_data", {}
    tag = (season or "").replace("-", "_")
    for f in d.glob(f"synergy_players_*_{tag}.json"):
        slug = f.name[len("synergy_players_"):-len(f"_{tag}.json")]
        for p in _load(f) if isinstance(_load(f), list) else []:
            out[(p["name"], slug)] = p
    a = d / "synergy_archetypes.json"
    if a.exists() and tag == "2025_26":   # the archetypes file is the 2025-26 Moorpark export
        for p in json.load(open(a)):
            out.setdefault((p["name"], SLUG(p.get("team") or "Moorpark")), p)
    return out


def _words(n):
    return frozenset(re.sub(r"[^A-Z ]+", " ", str(n).upper().replace(",", " ")).split())


_BOARDS = {}
SYN_MIN = {"at_rim_player_offensive": 10, "long_3_point_jump_shots_player_offensive": 10,
           "catch_and_shoot_player_offensive": 10, "all_jump_shots_off_the_dribble_player_offensive": 10,
           "all_poss_assists_player_offensive": 20, "overall_player_defensive": 15}


def syn_boards(season):
    """The Synergy leaderboards (import_synergy_leaderboard.py) this season has: {situation: {"asof", "by": {(team,
    name words): row with "pct" (0-100, higher better, among the board's players with SYN_MIN of it)}}}. Synergy is very
    accurate, so the labels lean on it whatever its age (the newest export of a situation wins)."""
    tag = (season or "").replace("-", "_")
    if tag in _BOARDS:
        return _BOARDS[tag]
    import bisect
    out = {}
    for key, need in SYN_MIN.items():
        b = _load(Path(__file__).resolve().parent / "internal_data" / "synergy_leaderboards" / tag / f"{key}.json") or {}
        size = (lambda r: r.get("Poss+Ast") or 0) if key.startswith("all_poss") else \
               (lambda r: r.get("Poss") or 0) if key.startswith("overall_player_def") else (lambda r: r.get("FG Att") or 0)
        rows = [r for r in b.get("rows") or [] if r.get("Team") and r.get("Player") and size(r) >= need]
        stat = "%Ast" if key.startswith("all_poss") else "PPP"
        lo = key.startswith("overall_player_def")   # on defense fewer points allowed is better
        vals = sorted(r.get(stat) or 0 for r in rows)
        by = {}
        for r in rows:
            v = r.get(stat) or 0
            better = (len(vals) - bisect.bisect_right(vals, v)) if lo else bisect.bisect_left(vals, v)
            r = dict(r, pct=round(100 * better / max(1, len(vals) - 1)), n=size(r))
            if key.startswith("all_poss"):   # Ast/TO percentile for Floor general's ball security
                at = sorted(x.get("Ast/TO") or 0 for x in rows)
                r["atp"] = round(100 * bisect.bisect_left(at, r.get("Ast/TO") or 0) / max(1, len(at) - 1))
            by[(r["Team"], _words(r["Player"]))] = r
        out[key] = {"asof": b.get("as_of"), "by": by}
    _BOARDS[tag] = out
    return out


def rim_shots(season):
    """Each player's shots at the rim, for Finisher: {(team, name words): {"src", "m", "a", "share", ...}}.
    Synergy first (they're very accurate; any age, the newest export wins): the At Rim leaderboard
    (internal_data/synergy_leaderboards/<season>/at_rim_player_offensive.json, 10+ attempts), else a player page's
    shot types (synergy_players_*). Otherwise the play-by-play: layups, dunks and tip-ins of his field goal attempts
    (scorekeepers log some layups as jump shots, so Finisher asks less of it). Players in neither are left to the box
    score rule."""
    import import_synergy_leaderboard as isl
    tag = (season or "").replace("-", "_")
    out, d = {}, Path(__file__).resolve().parent / "internal_data"
    lb = _load(d / "synergy_leaderboards" / tag / "at_rim_player_offensive.json") or {}
    rows = lb.get("rows") or []
    att = sum(r.get("FG Att") or 0 for r in rows)
    lg = round(100 * sum(r.get("FG Made") or 0 for r in rows) / att, 1) if att else 58.0   # the state's at-rim FG%
    for r in rows:
        if r.get("Team") and r.get("Player") and r.get("FG Att"):
            out[(r["Team"], _words(r["Player"]))] = {"src": "syn", "m": r["FG Made"], "a": r["FG Att"],
                                                     "share": round(100 * (r.get("%Time") or 0), 1), "lg": lg, "asof": lb.get("as_of")}
    for f in d.glob(f"synergy_players_*_{tag}.json"):
        team = next((t for t in isl.our_teams() if SLUG(t) == f.name[len("synergy_players_"):-len(f"_{tag}.json")]), None)
        for p in (_load(f) if isinstance(_load(f), list) else []):
            st, k = p.get("shot_types") or {}, (team, _words(p.get("name")))
            if team and k not in out and st.get("at_rim_att") and st.get("at_rim_fg_pct") is not None:
                out[k] = {"src": "syn", "m": round(st["at_rim_att"] * st["at_rim_fg_pct"] / 100), "a": st["at_rim_att"],
                          "share": st.get("at_rim_pct_fga"), "lg": lg, "asof": None}
    import play_by_play
    ours, pbp = isl.our_teams(), {}
    for f in sorted((Path(__file__).resolve().parent / f"{season} Play by Play").glob("*.json")):
        g = play_by_play.fix_plays(_load(f) or {})
        sides = [n if n in ours else isl.map_team(str(n), ours) for n in (g.get("visitor"), g.get("home"))]
        for pl in g.get("plays") or []:
            act = pl[4] or ""
            if not act.startswith(("made ", "missed ")) or "free throw" in act or pl[2] not in (0, 1) or not sides[pl[2]]:
                continue
            c = pbp.setdefault((sides[pl[2]], _words(pl[3])), {"m": 0, "a": 0, "fga": 0})
            c["fga"] += 1
            if any(w in act for w in ("layup", "dunk", "tip-in")):
                c["a"] += 1
                c["m"] += act.startswith("made")
    for k, c in pbp.items():
        if k not in out and c["fga"]:
            out[k] = {"src": "pbp", "m": c["m"], "a": c["a"], "share": round(100 * c["a"] / c["fga"], 1)}
    return out


def syn_summary(p):
    """The compact Synergy line a team file carries for the why text: shares and FG% (no ranks)."""
    st = p.get("shot_types") or {}
    pt = [m.groups() for m in re.finditer(r"([A-Za-z&/\- ]+?) (\d+)% \(([^,)]*)(?:, ([\d.]+))?", p.get("scoring_summary") or "")]
    return {k: v for k, v in {
        "rim": [st.get("at_rim_pct_fga"), st.get("at_rim_fg_pct")] if st.get("at_rim_fg_pct") is not None else None,
        "three": [st.get("three_pt_att"), st.get("three_pt_fg_pct")] if st.get("three_pt_fg_pct") is not None else None,
        "cs": [st.get("catch_shoot_pct_of_js"), st.get("catch_shoot_fg_pct")] if st.get("catch_shoot_fg_pct") is not None else None,
        "pull": st.get("dribble_jumper_fg_pct"),
        "plays": [[n.strip(), int(s)] for n, s, _, _ in pt[:3]] or None}.items() if v is not None}


SYN_BOARD_KEYS = {"syn_rim": "at_rim_player_offensive", "syn_three": "long_3_point_jump_shots_player_offensive",
                  "syn_cs": "catch_and_shoot_player_offensive", "syn_pull": "all_jump_shots_off_the_dribble_player_offensive"}


def composites(pool, ranks, totals, syn, boards=None):
    """Adds {"comp": {name: score}} to ranks and {"compCut": {name: cut}} to totals (see COMPOSITES)."""
    boards = boards or {}
    qual = [p for p in pool if (p.get("min_pct") or 0) >= MIN_PCT_QUAL and p.get("gp")]

    def pct_of(vals):   # value -> 0-100 percentile (share of the pool at or below it)
        v = sorted(vals)
        n = len(v)
        import bisect
        return lambda x: None if x is None or not n else 100 * bisect.bisect_right(v, x) / n
    raw = {"usage_pct": lambda p: p.get("usage_pct"), "tpa_rate": _rate, "tpa_pg": lambda p: _pg(p, "tpa"),
           "twoa_pg": lambda p: _pg(p, "twoa"), "pprod_pg": lambda p: _pg(p, "pprod") if p.get("pprod") is not None else None,
           "ppg": lambda p: p.get("ppg"), "ast_tov": lambda p: (p["apg"] / max(p.get("topg") or 0, 0.3)) if (p.get("apg") or 0) * (p.get("gp") or 0) >= 10 else None,
           "tsa_pg": lambda p: ((p.get("fga") or 0) + 0.44 * (p.get("fta") or 0)) / p["gp"] if p.get("gp") else None, **{k: (lambda k: lambda p: p.get(k))(k) for k in BOX_RATES}}
    pf = {k: pct_of([f(p) for p in qual if f(p) is not None]) for k, f in raw.items()}
    # Low-info players often miss the State Ranks' games bar for these (20 games): their value's percentile among the
    # qualified players stands in for the rank.
    CAT = ["efg_pct", "ts_pct", "ft_rate", "ftp", "twop", "tpp"]
    pcat = {k: pct_of([p[k] for p in qual if p.get(k) is not None]) for k in CAT}
    team_gp = {}
    for p in pool:
        if p.get("gp"):
            team_gp[p["school"]] = max(team_gp.get(p["school"], 0), p["gp"])
    # Volume by rate, so it works from week one: 2+ threes a game or 35%+ of his shots, in half his team's games, 10+ attempts.
    vol3 = lambda p: (p.get("tpa") or 0) >= 10 and p["gp"] >= 0.5 * team_gp.get(p["school"], 0) and (_pg(p, "tpa") >= 2 or (_rate(p) or 0) >= 35)
    shooters = [p for p in qual if vol3(p) and p.get("tpp") is not None]
    tpp_pct = (lambda P: lambda p: P(p.get("tpp")))(pct_of([p["tpp"] for p in shooters]))

    def factors(p):
        rk, f = ranks.get((p["name"], p["school"]), {}), {}
        for k, _, _ in TS_RANK_STATS:
            n = totals["ortg_band"][rk["ortg_band"]] if k == "ind_ortg" and "ortg_band" in rk else totals.get(k)
            if rk.get(k) is not None and n:
                f[k] = 100 * (1 - (rk[k] - 1) / max(1, n - 1))
        for k, fn in raw.items():
            f[k] = pf[k](fn(p))
        if p.get("fm"):
            for k in CAT:
                if f.get(k) is None and p.get(k) is not None:
                    f[k] = pcat[k](p[k])
        # 3P% for the shooting labels: ranked among every volume shooter with 30%+ of minutes (vol3), not only the State
        # Ranks' 50%+ minutes, so bench shooters and sixth men are judged too.
        f["tpp_vol"] = tpp_pct(p) if vol3(p) else None
        if f.get("tpa_rate") is not None:
            f["inside"] = 100 - f["tpa_rate"]
        if _rate(p) is not None:
            f["balance"] = max(0.0, 100 - 4 * abs(_rate(p) - 40))   # 40% threes is the even split; 15% or 65% is none
        s = (syn.get((p["name"], SLUG(p["school"]))) or {}).get("shot_types") or {}
        for k, sk in SYN_KEYS.items():
            if s.get(sk) is not None:
                f[k] = float(s[sk])
        bk = (p["school"], _words(p["name"]))
        for k, board in SYN_BOARD_KEYS.items():   # Synergy leaderboards: his PPP percentile there
            r = (boards.get(board) or {}).get("by", {}).get(bk)
            if f.get(k) is None and r:
                f[k] = float(r["pct"])
        return f

    def blend(f, w, need=0.6):   # weighted mean over the factors he has; None under 60% of the weight (50% low-info)
        have = {k: v for k, v in w.items() if f.get(k) is not None}
        if sum(have.values()) < need * sum(w.values()):
            return None
        return sum(f[k] * v for k, v in have.items()) / sum(have.values())
    F = {(p["name"], p["school"]): factors(p) for p in qual}
    # Players on low-info teams (no reliable minutes) are scored too, on the factors that need no minutes (TS%, 2P%,
    # FT rate, shot diet, 3P%...), against the same cuts; the cuts themselves come from the qualified players only.
    low = [p for p in pool if p.get("fm") and p.get("gp") and p["gp"] >= 0.5 * team_gp.get(p["school"], 0)]
    F.update({(p["name"], p["school"]): factors(p) for p in low})
    cuts = {}
    for name, (gate, box, sw, cut, weak) in COMPOSITES.items():
        box_scores = []
        for p in qual:
            if not gate(p):
                continue
            f = F[(p["name"], p["school"])]
            b = blend(f, box)
            if b is None:
                continue
            box_scores.append(100 - b if weak else b)
            full = blend(f, dict(box, **sw)) if any(f.get(k) is not None for k in sw) else b
            ranks.setdefault((p["name"], p["school"]), {}).setdefault("comp", {})[name] = round(100 - full if weak else full, 1)
        for p in low:
            if not gate(p):
                continue
            f = F[(p["name"], p["school"])]
            full = blend(f, dict(box, **sw), 0.5)   # no minutes: no fouls drawn per 40 or usage, so half the weight will do
            if full is not None:
                ranks.setdefault((p["name"], p["school"]), {}).setdefault("comp", {})[name] = round(100 - full if weak else full, 1)
        box_scores.sort(reverse=True)
        cuts[name] = round(box_scores[max(0, round(cut * len(box_scores)) - 1)], 1) if box_scores else None
    totals["compCut"] = cuts


def box_pct(pool, ranks):
    """rank["box"] for players on low-info teams (no reliable minutes, so no rebound / steal / block / assist rates):
    per-game numbers and minutes-free ratios as percentiles (0-100) against the state's qualified players (30%+ of
    minutes), so the tracker's Rebounder / Ball hawk / Rim protector / Passer / TO-prone use the same cuts.
    tor = turnovers per own possession used (TO / (FGA + 0.44 FTA + TO)); astr = assists per own possession used."""
    import bisect
    team_gp = {}
    for x in pool:
        if x.get("gp"):
            team_gp[x["school"]] = max(team_gp.get(x["school"], 0), x["gp"])
    use = lambda x: (x.get("fga") or 0) / x["gp"] + 0.44 * (x.get("fta") or 0) / x["gp"] + (x.get("topg") or 0)
    stat = {"spg": lambda x: x.get("spg"), "bpg": lambda x: x.get("bpg"), "orpg": lambda x: x.get("orpg"), "drpg": lambda x: x.get("drpg"),
            "apg": lambda x: x.get("apg"), "tor": lambda x: (x.get("topg") or 0) / use(x) if use(x) > 1 else None,
            "astr": lambda x: (x.get("apg") or 0) / use(x) if use(x) > 1 else None}
    qual = [x for x in pool if (x.get("min_pct") or 0) >= MIN_PCT_QUAL and x.get("gp") and not x.get("fm")]
    sv = {k: sorted(v for v in map(f, qual) if v is not None) for k, f in stat.items()}
    for x in pool:
        if not (x.get("fm") and x.get("gp") and x["gp"] >= 0.5 * team_gp[x["school"]]):
            continue
        b = {}
        for k, f in stat.items():
            v = f(x)
            if v is not None and sv[k]:
                b[k] = round(100 * bisect.bisect_right(sv[k], v) / len(sv[k]), 1)
        ranks.setdefault((x["name"], x["school"]), {})["box"] = b


# ---- Sixth man: each team's best bench player (rank["roles"] = ["Sixth man"]) ----
def recent_starts(team, n=10):
    """{player: (starts, games played)} over the team's last n box scores (from the box's starter flags; else the first
    five listed, as _team_games_started does)."""
    import generate_leaderboard as gl
    d = next((p for p in Path(gl.STATS_DIR).glob("*/*") if p.is_dir() and p.name == team), None)
    s = Path(str(d).replace(" Team Statistics", " Teams Schedules")) if d else None
    if not s or not s.exists():
        return {}
    games = []
    for g in sorted(x for x in s.iterdir() if x.is_dir()):
        f = next(iter(sorted(g.glob("*.json"))), None)
        try:
            box = json.load(open(f)) if f else None
        except Exception:
            box = None
        rows = next((r for tn, r in ((box or {}).get("teams") or {}).items() if gl._box_norm(tn) == gl._box_norm(team)), None)
        if rows:
            games.append(rows)
    out = {}
    for rows in games[-n:]:
        flags = any(r.get("is_starter") is not None or r.get("role") for r in rows)
        for i, r in enumerate(rows):
            nm = re.sub(r"^#\d+\s+", "", r.get("name", ""))
            st = bool(r.get("is_starter") or r.get("role") == "starter") if flags else i < 5
            a, b = out.get(nm, (0, 0))
            out[nm] = (a + st, b + 1)
    return out


def sixth_men(pool, ranks, teams):
    """Each team's Sixth man: the bench player who produces. Bench = started 35% or fewer of his games (GS / GP) and 3 or
    fewer of his last 10; a rotation player = in 60%+ of the team's games at 15+ minutes. The best of them by minutes 40 ·
    usage 30 · points produced a game 30 (state percentiles among players with 30%+ of minutes), at 30 or more (a bench
    whose best plays 15 minutes for 4 points has none)."""
    import bisect
    qual = [x for x in pool if (x.get("min_pct") or 0) >= MIN_PCT_QUAL and x.get("gp")]
    f = {"mpg": lambda x: x.get("mpg"), "usage_pct": lambda x: x.get("usage_pct"),
         "pprod_pg": lambda x: _pg(x, "pprod") if x.get("pprod") is not None else None}
    sv = {k: sorted(v for v in map(fn, qual) if v is not None) for k, fn in f.items()}
    pct = lambda x, k: 0 if f[k](x) is None or not sv[k] else 100 * bisect.bisect_right(sv[k], f[k](x)) / len(sv[k])
    score = lambda x: 0.4 * pct(x, "mpg") + 0.3 * pct(x, "usage_pct") + 0.3 * pct(x, "pprod_pg")
    for team in teams:
        T = [x for x in pool if x["school"] == team and x.get("gp")]
        if not T:
            continue
        G, rs = max(x["gp"] for x in T), recent_starts(team)
        bench = [x for x in T if x["gp"] >= 0.6 * G and (x.get("gs") or 0) <= 0.35 * x["gp"] and (x.get("mpg") or 0) >= 15
                 and rs.get(x["name"], (0, 0))[0] <= 3]
        best = max(bench, key=score, default=None)
        if best and score(best) >= 30:
            ranks.setdefault((best["name"], team), {}).setdefault("roles", []).append("Sixth man")


def game_score_pg(x):
    """Hollinger's Game Score per game, from the box score alone (no minutes): every player in the state has one."""
    g = x.get("gp") or 1
    n = lambda k: x.get(k) or 0
    return ((n("pts") + 0.4 * n("fgm") - 0.7 * n("fga") - 0.4 * (n("fta") - n("ftm"))) / g + 0.7 * n("orpg") + 0.3 * n("drpg")
            + n("spg") + 0.7 * n("apg") + 0.7 * n("bpg") - n("topg"))


STAR_TOP = 20


def tiers(pool, ranks, totals):
    """Star: the state's top 20, North and South together, in one list. Analytics players are ranked by PORPAGATU!
    (rank["porp"]); a player on a low-info team (no reliable minutes, so no PORPAGATU!) gets the rank his PORPAGATU! (est)
    would have among the analytics players (rank["eqr"], rank["pest"]; Game Score per game when he has no estimate). At the
    same rank the analytics player goes first (his number is the better-measured one). rank["tier"] = "Star", rank["srank"] = place on the list."""
    import bisect
    team_gp = {}
    for x in pool:
        if x.get("gp"):
            team_gp[x["school"]] = max(team_gp.get(x["school"], 0), x["gp"])
    played = [x for x in pool if x.get("gp") and x["gp"] >= 0.5 * team_gp[x["school"]]]
    ana = sorted(-game_score_pg(x) for x in played if ranks.get((x["name"], x["school"]), {}).get("porp"))
    anp = sorted(-x["porp"] for x in played if ranks.get((x["name"], x["school"]), {}).get("porp") and x.get("porp") is not None)
    eq, gsc = {}, {}
    for x in played:
        key, rk = (x["name"], x["school"]), ranks.get((x["name"], x["school"]), {})
        gsc[key] = game_score_pg(x)
        if rk.get("porp"):
            eq[key] = rk["porp"]
        elif x.get("fm") and x.get("porp_est") is not None and anp:
            eq[key] = bisect.bisect_left(anp, -x["porp_est"]) + 1
            ranks.setdefault(key, {})["eqr"] = eq[key]
            ranks[key]["pest"] = round(x["porp_est"], 1)
        elif x.get("fm"):
            eq[key] = bisect.bisect_left(ana, -gsc[key]) + 1
            ranks.setdefault(key, {})["eqr"] = eq[key]
            ranks[key]["gsc"] = round(gsc[key], 1)
    order = sorted(eq, key=lambda k: (eq[k], 0 if ranks.get(k, {}).get("porp") else 1, -ranks.get(k, {}).get("pest", gsc.get(k, 0))))
    for i, key in enumerate(order[:STAR_TOP]):
        ranks.setdefault(key, {})["tier"] = "Star"
        ranks[key]["srank"] = i + 1
    totals["starTop"] = STAR_TOP


def ft_volume(pool, ranks):
    """rank["ftv"] = 1 for players who get to the line at volume (that he gets there proves he plays, so no minutes bar and
    low-info teams count too), by rate so it works from week one:
    2+ attempts a game, in half or more of his team's games, 10+ attempts. The tracker labels them by fixed FT% (fouling is a
    points decision): FT shooter 75%+ (don't foul him), Bad FT under 65% (foul him). A bench guy who is
    9-for-11 over the season is no volume."""
    team_gp = {}
    for x in pool:
        if x.get("gp"):
            team_gp[x["school"]] = max(team_gp.get(x["school"], 0), x["gp"])
    for x in pool:
        if (x.get("gp") and x.get("ftp") is not None and (x.get("fta") or 0) >= 10
                and x["fta"] / x["gp"] >= 2 and x["gp"] >= 0.5 * team_gp[x["school"]]):
            ranks.setdefault((x["name"], x["school"]), {})["ftv"] = 1


def help_off(pool, ranks):
    """Help off: a starter who doesn't score, so the defense can sag off him from the opening tip to key on their scorers.
    Started 60%+ of his games, in half or more of the team's games, under 5 points a game, and (where usage is known) under
    16% usage (Usg%, his own shots / free throws / turnovers: individual, not %Poss)."""
    games = {}
    for x in pool:
        if x.get("gp"):
            games[x["school"]] = max(games.get(x["school"], 0), x["gp"])
    for x in pool:
        if not x.get("gp") or x["gp"] < 0.5 * games[x["school"]] or (x.get("gs") or 0) < 0.6 * x["gp"]:
            continue
        if (x.get("ppg") or 0) < 5 and (x.get("usg_pct") is None or x["usg_pct"] < 16):   # Usg% (12/29)
            ranks.setdefault((x["name"], x["school"]), {}).setdefault("roles", []).append("Help off")


def glue_guys(pool, ranks):
    """Glue guy: low usage, low scoring, but does the dirty work. Usage under 17% and top 30% of the state (players with
    30%+ of minutes) in at least three of offensive rebound %, defensive rebound %, steal %, block % and assist rate."""
    import bisect
    qual = [x for x in pool if (x.get("min_pct") or 0) >= MIN_PCT_QUAL and x.get("gp")]
    keys = ["oreb_pct", "dreb_pct", "stl_pct", "blk_pct", "ast_rate"]
    sv = {k: sorted(x[k] for x in qual if x.get(k) is not None) for k in keys}
    pct = lambda x, k: 0 if x.get(k) is None else 100 * bisect.bisect_right(sv[k], x[k]) / len(sv[k])
    for x in qual:
        if (x.get("usage_pct") or 99) < 17 and sum(pct(x, k) >= 70 for k in keys) >= 3:
            ranks.setdefault((x["name"], x["school"]), {}).setdefault("roles", []).append("Glue guy")


_TABLES = None


def leaderboard_tables(teams=()):
    """(full rosters, state ranks, totals) for the leaderboard's current season, built once per export."""
    global _TABLES
    if _TABLES is None:
        import generate_leaderboard as gl
        rosters = gl.load_full_rosters(gl.STATS_DIR)
        pool = gl.load_players()
        # PORPAGATU! (the leaderboard's attach_porpagatu, same team context): each player's value and statewide rank
        # among players with 30%+ of minutes, for the tracker's Star label.
        teams = gl.load_teams()
        gl.attach_porpagatu(pool, teams)
        box_rates(pool, teams)
        ranks, totals = state_ranks(pool)
        q = sorted([p for p in pool if p.get("porp") is not None and (p.get("min_pct") or 0) >= 30], key=lambda p: -p["porp"])
        totals["porp"] = len(q)
        for i, p in enumerate(q):
            ranks.setdefault((p["name"], p["school"]), {})["porp"] = i + 1
        syn = load_synergy(gl._STATS_DIR_TO_SEASON.get(str(gl.STATS_DIR), ""))
        composites(pool, ranks, totals, syn, syn_boards(gl._STATS_DIR_TO_SEASON.get(str(gl.STATS_DIR), "")))
        sixth_men(pool, ranks, {x["school"] for x in pool})
        glue_guys(pool, ranks)
        help_off(pool, ranks)
        ft_volume(pool, ranks)
        tiers(pool, ranks, totals)
        box_pct(pool, ranks)
        porp = {(p["name"], p["school"]): p for p in pool}
        rim = rim_shots(gl._STATS_DIR_TO_SEASON.get(str(gl.STATS_DIR), ""))
        boards = syn_boards(gl._STATS_DIR_TO_SEASON.get(str(gl.STATS_DIR), ""))
        for team, r in rosters.items():
            for row in r["players"]:
                q = porp.get((row["name"], team)) or {}
                row["porp"] = q.get("porp")
                row.update({k: q.get(k) for k in BOX_RATES})   # for the tracker's why lines
                sp = syn.get((row["name"], SLUG(team)))
                if sp:
                    row["syn"] = syn_summary(sp)
                row["rim"] = rim.get((team, _words(row["name"])))   # Finisher's shots at the rim (rim_shots)
                bk = (team, _words(row["name"]))
                g = lambda key: boards.get(key, {}).get("by", {}).get(bk)
                if not sp:   # no player page: the why lines' Synergy shooting from the leaderboards
                    sm = {k: v for k, v in {
                        "rim": [round(100 * (g("at_rim_player_offensive") or {}).get("%Time", 0), 1), round(100 * g("at_rim_player_offensive")["FG%"], 1)] if g("at_rim_player_offensive") else None,
                        "cs": [round(100 * g("catch_and_shoot_player_offensive")["%Time"], 1), round(100 * g("catch_and_shoot_player_offensive")["FG%"], 1)] if g("catch_and_shoot_player_offensive") else None,
                        "pull": round(100 * g("all_jump_shots_off_the_dribble_player_offensive")["FG%"], 1) if g("all_jump_shots_off_the_dribble_player_offensive") else None}.items() if v is not None}
                    if sm:
                        row["syn"] = sm
                d, a = g("overall_player_defensive"), g("all_poss_assists_player_offensive")
                if not d and sp and (sp.get("defense") or {}).get("ppp_rank") is not None and (sp["defense"].get("poss") or 0) >= 15:
                    d = {"n": sp["defense"]["poss"], "PPP": sp["defense"]["ppp"], "pct": sp["defense"]["ppp_rank"]}
                row["sd"] = {"n": d["n"], "ppp": round(d["PPP"], 3), "pct": d["pct"],
                             "asof": boards.get("overall_player_defensive", {}).get("asof") if "Team" in d else None} if d else None
                row["sa"] = {"n": a["n"], "ast": round(100 * (a.get("%Ast") or 0), 1), "pct": a["pct"], "at": round(a.get("Ast/TO") or 0, 2),
                             "atp": a["atp"], "asof": boards["all_poss_assists_player_offensive"]["asof"]} if a else None
                dv = (sp or {}).get("drive_direction") or {}
                row["drv"] = ([dv.get("drives_left_poss") or 0, dv.get("drives_right_poss") or 0] + ([dv["label"]] if dv.get("label") in ("left", "right") else [])) if dv else None
        _TABLES = (rosters, ranks, totals)
    return _TABLES


# ---- Player labels: the possession tracker's autoLabels, decided here once for the tracker and the scouting reports ----
# A port of the tracker's rules (same cuts, same order, same why lines), applied to the leaderboard's Team Stats rows
# with their State Ranks (rank) and the table's totals (rankOf). The tracker reads row["labels"] when a file has them;
# its own copy of the rules remains for older files and for players it knows only from our tracked games.
AUTO_CUT = {"top": 0.20, "topTight": 0.15, "shooter": 0.35, "draws": 0.25, "bottom": 0.20, "aaTs": 0.35, "aaFtr": 0.50,
            "aaRateLo": 25, "aaRateHi": 55}
# 3P estimate (11/20, fitted on 2021-22..2025-26 year-to-year, 751 players): his threes blended with 300 threes at a prior
# that starts at the state's 32.4% and moves 0.3 points per point his FT% (pulled toward the state's 68.8% by 30 FTA) sits
# above / below the state's. Error on next season's 3P%: 5.7 points (25-attempt pull alone: 6.6). HI / LO = the top / bottom
# quarter of the estimate among 10+ attempt players (2023-24..2025-26).
# FLOOR (12/7): under 18% on his 10+ threes is Poor 3PT whatever the estimate says. The 300-three pull is right on average
# (re-tested 12/7 on 3,162 players, pre-conference threes -> conference 3P%: K 150-300 all within 0.5 MSE), but it holds an
# ice-cold start near the state's average: 2021-26 players under 18% on 10+ pre-conference threes shot 30.0% in
# conference (the Poor 3PT group: 30.2%), and the estimate called half of them Avg 3PT or Shooter. (12/6 De Anza's
# Jordon North, 1 of 14, read Avg 3PT at est 30.94%.)
SH3 = {"K": 300, "LG": 32.4, "FT_K": 30, "FT_LG": 68.8, "FT_W": 0.3, "HI": 33.5, "LO": 30.9, "MIN_A": 15, "FULL_G": 28,
       "MIN_CALL": 10, "FLOOR": 18}
ORTG_BANDS = ["Go-to Guys", "Major Contributors", "Significant Contributors", "Role Players", "Limited Roles", "Nearly Invisible"]


def _fx(x, d):   # JavaScript's toFixed (halves up): the why lines read the same as the tracker's
    from decimal import Decimal, ROUND_HALF_UP   # the float's exact value, rounded as JavaScript does
    return str(Decimal(x).quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP))


def _jround(x):   # JavaScript's Math.round (halves up), so the cuts land where the tracker's do
    return math.floor(x + 0.5)


# Floor general (12/30, the user): 20%+ of his team's possessions (%Poss; the estimated usage where minutes aren't real),
# a 20+ assist rate (3.5+ assists a game where minutes aren't real) and 1.2+ assists a turnover
FG_POSS, FG_ARATE, FG_APG, FG_AT = 20, 20, 3.5, 1.2
_FG_CACHE = {}


def floor_general_of(table):
    """The team's floor general (12/30, the user): of its players with 20%+ %Poss over half its games (10 at most), the
    best floor-general score (COMPOSITES: assist rate, box Ast/TO, %Poss as state percentiles); on a team without real
    minutes, the most assists a game of its 20%+ estimated-usage players (then Ast/TO). Each needs a 20+ assist rate
    (3.5+ apg without minutes) and 1.2+ assists a turnover. Nobody passes: no floor general (a fact worth scouting)."""
    hit = _FG_CACHE.get(id(table))
    if hit and hit[0] is table:          # kept beside the table, never in it (the table is written to the team file)
        return hit[1]
    rows = table.get("rows") or []
    games = max([r.get("gp") or 0 for r in rows] or [0])
    minG = min(10, max(3, math.ceil(games / 2)))
    at = lambda r: r["apg"] / r["topg"] if r.get("topg") else (99 if r.get("apg") else 0)
    el = [r for r in rows if (r.get("gp") or 0) >= minG and (r.get("apg") or 0) > 0 and at(r) >= FG_AT]
    pick = None
    adv = [r for r in el if r.get("usage_pct") is not None and r["usage_pct"] >= FG_POSS
           and (r.get("ast_rate") or 0) >= FG_ARATE and ((r.get("rank") or {}).get("comp") or {}).get("floor_gen") is not None]
    if adv:
        pick = max(adv, key=lambda r: r["rank"]["comp"]["floor_gen"])
    elif not any(r.get("usage_pct") is not None for r in el):
        low = [r for r in el if (r.get("usg_est") or 0) >= FG_POSS and r["apg"] >= FG_APG]
        if low:
            pick = max(low, key=lambda r: (r["apg"], r["apg"] / max(r.get("topg") or 0, 0.3)))
    _FG_CACHE[id(table)] = (table, pick)
    return pick


def auto_labels(R, table):
    """[{"l": label, "why": the numbers behind it}] for one Team Stats row (R) of a team's table."""
    tot, rk = table.get("rankOf") or {}, R.get("rank") or {}
    out = []
    add = lambda l, why: out.append({"l": l, "why": why})
    top = lambda k, c: rk.get(k) is not None and bool(tot.get(k)) and rk[k] <= max(1, _jround(c * tot[k]))
    bot = lambda k, c: rk.get(k) is not None and bool(tot.get(k)) and rk[k] > _jround((1 - c) * tot[k])
    f1 = lambda v: "—" if v is None else _fx(float(v), 1)
    br = lambda k, lab, sg=False: f" · {lab} {'+' if sg and (R.get(k) or 0) > 0 else ''}{f1(R[k])}" if R.get(k) is not None else ""
    C, CC = rk.get("comp"), tot.get("compCut")
    hasC = bool(C and CC)
    cut = lambda k: hasC and C.get(k) is not None and CC.get(k) is not None and C[k] >= CC[k]
    S = R.get("syn") or {}

    def synW(*ks):
        p = []
        if "rim" in ks and S.get("rim"):
            p.append(f"rim {f1(S['rim'][1])}% on {_fx(float(S['rim'][0]), 0)}% of shots")
        if "cs" in ks and S.get("cs"):
            p.append(f"C&S {f1(S['cs'][1])}%")
        if "pull" in ks and S.get("pull") is not None:
            p.append(f"pull-up {f1(S['pull'])}%")
        return " · Synergy: " + ", ".join(p) if p else ""
    roles = rk.get("roles") or []
    if "Help off" in roles:
        add("Help off", f"{f1(R.get('ppg'))} pts/g as a starter")
    rows = table.get("rows") or []
    games = max([r.get("gp") or 0 for r in rows] or [0])
    minG = min(10, max(3, math.ceil(games / 2)))
    adv = table.get("adv") == 1
    # Plays: 30%+ of the minutes (reliable minutes), or 4+ points / 3+ rebounds a game over half the team's games (any
    # team: 11/11 Saddleback's Dylan Gomez, 6.4 pts/g at 29.0% of the minutes, shot 50% from three and had no labels)
    produces = (R.get("gp") or 0) >= minG and ((R.get("ppg") or 0) >= 4 or (R.get("rpg") or 0) >= 3)
    # ...or a chucker when he's in (Inefficient volume below; 12/29 Luca Anzaldu-Bertholdo, 3.6 pts/g on 33% usage)
    chuck = ((R.get("gp") or 0) >= minG and (R.get("usg_pct") or 0) >= 24 and R.get("ts_pct") is not None
             and R["ts_pct"] < IV_LOW_TS and (R.get("fga") or 0) + 0.44 * (R.get("fta") or 0) >= IV_LOW_TSA)
    plays = produces or chuck or (adv and (R.get("min_pct") or 0) >= 30)
    if not plays:
        return out
    tpa, fga = R.get("tpa") or 0, R.get("fga") or 0
    rate = 100 * tpa / fga if fga else None
    pg = tpa / R["gp"] if R.get("gp") else None
    m3 = R.get("tpm") or 0
    ftm, fta = R.get("ftm") or 0, R.get("fta") or 0
    ft_est = 100 * (ftm + SH3["FT_K"] * SH3["FT_LG"] / 100) / (fta + SH3["FT_K"])
    prior3 = SH3["LG"] + SH3["FT_W"] * (ft_est - SH3["FT_LG"])
    est3 = 100 * (m3 + SH3["K"] * prior3 / 100) / (tpa + SH3["K"])
    # Non-shooter = he barely takes threes: under 15 by game 28, scaled to his games; never just a short season.
    minA = SH3["MIN_A"] * min(R.get("gp") or 0, SH3["FULL_G"]) / SH3["FULL_G"]
    nonShooter = tpa < minA or (fga >= 10 and rate is not None and rate < 10)
    # Shooter / Avg 3PT / Poor 3PT need 10+ threes: on fewer the estimate is mostly the state's average (11/11 San
    # Bernardino Valley's Jaison Joyce, 1 of 5, read Avg 3PT)
    call = ("Non-shooter" if nonShooter else None if tpa < SH3["MIN_CALL"]
            else "Poor 3PT" if 100 * m3 / tpa < SH3["FLOOR"] else "Shooter" if est3 >= SH3["HI"]
            else "Avg 3PT" if est3 >= SH3["LO"] else "Poor 3PT")
    shooter = call == "Shooter"
    shootWhy3 = ((f"3P {_fx(100 * m3 / tpa, 1)}% ({m3}-{tpa})" if tpa else "no threes")
                 + (f" · est {_fx(est3, 1)}% = {_fx(3 * est3 / 100, 2)} pts a three" if not nonShooter else "")
                 + (f" · {_fx(pg, 1)} 3PA/g" if pg is not None else ""))
    draws = cut("slasher") if hasC else (top("ft_rate", AUTO_CUT["draws"]) or top("fd_per_40", AUTO_CUT["draws"]))
    drawWhy = f"FT rate {f1(R.get('ft_rate'))}, FD/40 {f1(R.get('fd_per_40'))}" if (R.get("ft_rate") is not None or R.get("fd_per_40") is not None) else ""
    band = rk.get("ortg_band")
    bandN = tot["ortg_band"][band] if band is not None and tot.get("ortg_band") else None
    bandTop = lambda c: rk.get("ind_ortg") is not None and bool(bandN) and rk["ind_ortg"] <= max(1, _jround(c * bandN))
    ortgWhy = (f"ORtg {f1(R.get('ind_ortg'))} ({_ordinal(rk['ind_ortg'])} of {bandN} {ORTG_BANDS[band]}), {f1(R.get('usage_pct'))}% of possessions"
               if R.get("ind_ortg") is not None and bandN else "")
    usg = R.get("usage_pct")
    star = rk.get("tier") == "Star" if tot.get("starTop") else top("porp", 0.05)
    if star:
        add("Star", f"#{rk.get('srank') or '—'} in the state · "
                    + (f"PORPAGATU! {f1(R['porp'])}" if R.get("porp") is not None else f"PORPAGATU! (est) {f1(rk['pest'])}"
                       if rk.get("pest") is not None else f"Game Score {f1(rk.get('gsc'))} a game")
                    + (f" · {f1(usg)}% of possessions" if usg is not None else ""))
    scorer = not star and (cut("scorer") or (not adv and cut("scorer_box")))
    if scorer:
        add("Scorer", f"{f1(R.get('ppg'))} pts/g" + (f" · {f1(usg)}% of possessions" if usg is not None else
                      f" · {f1(((R.get('fga') or 0) + 0.44 * (R.get('fta') or 0)) / R['gp'])} shots a game · TS {f1(R.get('ts_pct'))}%"
                      if R.get("gp") else "") + br("shots100", "SHOTS/100"))
    if not star and not scorer and usg is not None and usg > 28 and (not adv or (R.get("min_pct") or 0) >= 30):   # a bench stint's usage isn't go-to
        add("Go-to", f"{f1(usg)}% of possessions" + (" · " + ortgWhy.split(",")[0] if ortgWhy else ""))
    if "Sixth man" in roles:
        add("Sixth man", f"{f1(R.get('ppg'))} pts/g off the bench")
    if "Glue guy" in roles:
        add("Glue guy", f"{f1(usg)}% of possessions · {f1(R.get('ppg'))} pts/g")
    regs = sorted([r for r in rows if (r.get("gp") or 0) >= minG and (not adv or (r.get("min_pct") or 0) >= 30) and r.get("ppg") is not None],
                  key=lambda r: -r["ppg"])
    if (len(regs) >= 3 and regs[1] is R and R["ppg"] >= 10 and R["ppg"] - regs[2]["ppg"] >= 1.5
            and not any(x["l"] in ("Star", "Scorer") for x in out)):
        add("2nd option", f"{f1(R['ppg'])} pts/g (#1 {regs[0]['name']} {f1(regs[0]['ppg'])}, #3 {f1(regs[2]['ppg'])})")
    # 1st option (12/29): their leading scorer when he has no Star / Scorer / Go-to (2016-27: 17-28 real-minutes teams a
    # season, mostly 12-17 pts/g). Mirrors 2nd option: 10+ pts/g and 1.5+ ahead of the #2.
    if (len(regs) >= 2 and regs[0] is R and R["ppg"] >= 10 and R["ppg"] - regs[1]["ppg"] >= FIRST_OPT_GAP
            and not any(x["l"] in ("Star", "Scorer", "Go-to") for x in out)):
        add("1st option", f"{f1(R['ppg'])} pts/g, their leading scorer (#2 {regs[1]['name']} {f1(regs[1]['ppg'])})")
    if not star and (cut("eff_role") if hasC else usg is not None and usg < 20 and bandTop(0.10)):
        add("Efficient role player", ortgWhy + (f" · TS {f1(R['ts_pct'])}%" if R.get("ts_pct") is not None else "") + br("tsadd100", "TSAdd/100", True))
    uv = R.get("usg_pct")   # Inefficient volume judges the player himself: Usg%, not %Poss (12/29)
    if cut("ineff_vol") if hasC else uv is not None and uv >= 24 and bot("ts_pct", 0.30):
        add("Inefficient volume", f"TS {f1(R.get('ts_pct'))}% on {f1(uv)}% usage"
            + (f" · ORtg {f1(R['ind_ortg'])}" if R.get("ind_ortg") is not None else "") + br("tsadd100", "TSAdd/100", True))
    elif (C or {}).get("ineff_vol") is None and uv is not None and uv >= 24 and R.get("ts_pct") is not None \
            and R["ts_pct"] < IV_LOW_TS and (R.get("gp") or 0) >= 5 and (R.get("fga") or 0) + 0.44 * (R.get("fta") or 0) >= IV_LOW_TSA:
        # Too few minutes to be ranked, but a chucker when he's in (12/29: San Diego Miramar's Luca Anzaldu-Bertholdo, 33%
        # usage at 37% TS in 6 minutes a game). Backtest: role players under 45% TS shoot ~49-50% on 5+ shot nights and
        # give back ~0.8 points per 10 shots; half as likely to score 15+.
        add("Inefficient volume", f"TS {f1(R['ts_pct'])}% on {f1(uv)}% usage in {f1(R.get('mpg'))} min a game")
    twoA = (R.get("twoa") or 0) / R["gp"] if R.get("gp") else 0
    interior = cut("interior") if hasC else top("twop", 0.20) and twoA >= 4 and rate is not None and rate < 25
    if interior:
        add("Interior scorer", f"2P {f1(R.get('twop'))}% ({R.get('twom')}-{R.get('twoa')}), {_fx(100 - rate, 0)}% of his shots inside · FT rate {f1(R.get('ft_rate'))}{synW('rim')}")
    allAround = cut("all_around") if hasC else (rate is not None and AUTO_CUT["aaRateLo"] <= rate <= AUTO_CUT["aaRateHi"]
                                                 and top("ts_pct", AUTO_CUT["aaTs"]) and top("ft_rate", AUTO_CUT["aaFtr"]))
    if allAround:
        ftr = R.get("ft_rate") if R.get("ft_rate") is not None else (100 * (R.get("fta") or 0) / fga if fga else None)
        add("All-Around", f"TS {f1(R.get('ts_pct'))}%{br('tsadd100', 'TSAdd/100', True)} · {_fx(rate, 0)}% of shots threes · FT rate {f1(ftr)}{synW('rim', 'pull')}")
    balanced = (not allAround and rate is not None and 30 <= rate <= 55 and top("ft_rate", 0.50) and usg is not None and usg >= 20)
    if balanced:
        add("Balanced", f"{_fx(rate, 0)}% of shots threes · FT rate {f1(R.get('ft_rate'))}")
    elite = shooter and (cut("elite_shooter") if hasC else rk.get("tpp") is not None and top("tpp", 0.10))
    if shooter and (elite or not allAround):
        add("Elite shooter" if elite else "Shooter", shootWhy3 + synW("cs", "pull"))
    slasher = not shooter and not allAround and not interior and draws and (hasC or nonShooter)
    if slasher:
        add("Slasher", drawWhy + (f", {_fx(twoA, 1)} 2PA/g" if twoA else "") + synW("rim"))
    # Finisher: scores at the rim. Synergy decides when it has 10+ of his shots there (half his shots at the rim, made at
    # the state's at-rim rate or better); otherwise the play-by-play (40%+ of his shots layups / dunks / tip-ins: some
    # layups are logged as jumpers) with threes under 20% and TS 58%+; with neither, the box score (threes under 20%,
    # TS 58%+). Shots: 10+, 40 by game 28.
    rim, minF = R.get("rim") or {}, max(10, 40 * min(R.get("gp") or 0, SH3["FULL_G"]) / SH3["FULL_G"])
    if not interior and not slasher:
        if rim.get("src") == "syn" and (rim.get("a") or 0) >= 10:
            if (rim.get("share") or 0) >= 50 and 100 * rim["m"] / rim["a"] >= rim["lg"]:
                add("Finisher", f"Synergy at rim {rim['m']}-{rim['a']} ({_fx(100 * rim['m'] / rim['a'], 1)}%, state {_fx(rim['lg'], 1)}%), "
                                f"{_fx(rim['share'], 0)}% of his shots" + (f" · as of {_mdy(rim['asof'])}" if rim.get("asof") else ""))
        elif fga >= minF and rate is not None and rate < 20 and (R.get("ts_pct") or 0) >= 58:
            if rim.get("src") == "pbp" and rim.get("a") is not None:
                if (rim.get("share") or 0) >= 40:
                    add("Finisher", f"TS {f1(R.get('ts_pct'))}% · at rim {rim['m']}-{rim['a']}, {_fx(rim['share'], 0)}% of his shots (play-by-play)")
            else:
                add("Finisher", f"TS {f1(R.get('ts_pct'))}% · {_fx(100 - rate, 0)}% of his shots twos")
    if call == "Non-shooter":
        add("Non-shooter", shootWhy3 + (f" · {_fx(rate, 0)}% of his shots are threes" if rate is not None else ""))
    if call in ("Avg 3PT", "Poor 3PT"):
        add(call, shootWhy3 + synW("cs", "pull"))
    if rate is not None and rate >= 55 and pg is not None and pg >= 2:
        add("3PT heavy", f"{_fx(rate, 0)}% of his shots are threes, {_fx(pg, 1)} a game")
    if not slasher and not allAround and not balanced and (cut("draws") if hasC else top("fd_per_40", 0.20) or top("ft_rate", 0.15)):
        add("Draws fouls", f"FD/40 {f1(R.get('fd_per_40'))} · FT rate {f1(R.get('ft_rate'))}")
    if cut("struggles_in") if hasC else (R.get("twoa") or 0) >= 3 * (R.get("gp") or 1) and bot("twop", 0.20):
        add("Struggles inside", f"2P {f1(R.get('twop'))}% ({R.get('twom')}-{R.get('twoa')}){synW('rim')}")
    bx = rk.get("box")
    bTop = lambda k, c: bool(bx) and bx.get(k) is not None and bx[k] >= 100 * (1 - c)
    bBot = lambda k, c: bool(bx) and bx.get(k) is not None and bx[k] <= 100 * c
    dr = top("dreb_pct", AUTO_CUT["top"]) if rk.get("dreb_pct") is not None else bTop("drpg", AUTO_CUT["top"])
    orr = top("oreb_pct", AUTO_CUT["top"]) if rk.get("oreb_pct") is not None else bTop("orpg", AUTO_CUT["top"])

    def glW(o, d):
        if R.get("oreb_pct") is not None or R.get("dreb_pct") is not None:
            return " · ".join(filter(None, [f"OR% {f1(R.get('oreb_pct'))}" if o else "", f"DR% {f1(R.get('dreb_pct'))}" if d else ""]))
        return " · ".join(filter(None, [f"{f1(R.get('orpg'))} OR/g" if o else "", f"{f1(R.get('drpg'))} DR/g" if d else ""]))
    if dr and orr:
        add("Glass cleaner", glW(True, True))
    else:
        if dr:
            add("Rebounder", glW(False, True))
        if orr:
            add("Off. rebounder", glW(True, False))
    # Synergy All Poss + Assists (R.sa, 20+ possessions + assists): its Ast/TO is Floor general's ball security (not bottom
    # 30%) and its numbers go in the why line. Its assist share (assists of his own possessions + assists) is a style, not
    # a passing level: a low-usage player with a few assists tops it, so the assist rate (per minute) still decides.
    SA = R.get("sa")
    saW = (f" · Synergy: assists {f1(SA['ast'])}% of his possessions + assists ({_ordinal(SA['pct'])} pctile), Ast/TO {_fx(SA['at'], 2)}"
           + (f" · as of {_mdy(SA['asof'])}" if SA.get("asof") else "")) if SA else ""
    secure = (SA["atp"] > 30) if SA else None
    atW = f" · Ast/TO {_fx(R['apg'] / R['topg'], 2)}" if R.get("topg") and R.get("apg") is not None else ""
    if floor_general_of(table) is R:
        if R.get("ast_rate") is not None:
            add("Floor general", f"ARate {f1(R.get('ast_rate'))}{atW} · {f1(R.get('usage_pct'))}% of possessions · his team's best "
                                 "playmaker of its 20%+ %Poss players" + saW)
        else:
            add("Floor general", f"{f1(R.get('apg'))} apg{atW} · usage {f1(R.get('usg_est'))}% (est.) · his team's best "
                                 "playmaker of its 20%+ usage players" + saW)
    elif top("ast_rate", AUTO_CUT["top"]):
        add("Passer", f"ARate {f1(R.get('ast_rate'))}" + saW)
    elif rk.get("ast_rate") is None and bTop("apg", AUTO_CUT["top"]):
        add("Passer", f"{f1(R.get('apg'))} apg" + saW)
    hawk = (cut("ball_hawk") if hasC and C.get("ball_hawk") is not None else top("stl_pct", AUTO_CUT["top"])
            if rk.get("stl_pct") is not None else bTop("spg", AUTO_CUT["top"]))
    if hawk:
        add("Ball hawk", f"Stl% {f1(R.get('stl_pct'))}{br('stl100', 'STL/100')}" if rk.get("stl_pct") is not None else f"{f1(R.get('spg'))} stl/g")
    rim = (cut("rim_prot") if hasC and C.get("rim_prot") is not None else top("blk_pct", AUTO_CUT["topTight"])
           if rk.get("blk_pct") is not None else bTop("bpg", AUTO_CUT["topTight"]))
    if rim:
        add("Rim protector", f"Blk% {f1(R.get('blk_pct'))}{br('blk100', 'BLK/100')} · DR% {f1(R.get('dreb_pct'))}"
            if rk.get("blk_pct") is not None else f"{f1(R.get('bpg'))} blk/g")
    ftMin = min(40, 2 * max([0] + [r.get("gp") or 0 for r in rows]))
    ftv = rk.get("ftv")
    ftOk = lambda v: bool(v) and (R.get("fta") or 0) >= ftMin
    ftTop = (ftOk(ftv) and (R.get("ftp") or 0) >= 75) if ftv else top("ftp", 0.10)
    ftBad = (ftOk(ftv) and (R.get("ftp") or 0) < 65) if ftv else (rk.get("ftp") is not None and bot("ftp", AUTO_CUT["bottom"]))
    if ftTop:
        add("FT shooter", f"FT {f1(R.get('ftp'))}% ({R.get('ftm')}-{R.get('fta')})")
    if (ftv is not None or rk.get("ftp") is not None) and ftBad:
        add("Bad FT", f"FT {f1(R.get('ftp'))}% ({R.get('ftm')}-{R.get('fta')})")
    if bot("ast_rate", 0.10) if rk.get("ast_rate") is not None else bBot("astr", 0.10):
        add("Non-passer", (f"ARate {f1(R.get('ast_rate'))}" if rk.get("ast_rate") is not None else f"{f1(R.get('apg'))} apg") + saW)
    if bot("tov_pct", AUTO_CUT["bottom"]) if rk.get("tov_pct") is not None else bTop("tor", AUTO_CUT["bottom"]):
        add("TO-prone", f"TORate {f1(R.get('tov_pct'))}" if rk.get("tov_pct") is not None else f"{f1(R.get('topg'))} TO/g")
    if rk.get("fc_per_40") is not None and bot("fc_per_40", AUTO_CUT["bottom"]):
        add("Foul-prone", f"{f1(R.get('fc_per_40'))} fouls / 40")
    # Synergy defense (Overall Player Defensive leaderboard, else his player page's Defense tab): 15+ possessions defended,
    # points allowed per possession in the state's bottom 25% = Attackable, top 25% = Lockdown.
    SD = R.get("sd")
    if SD and SD["n"] >= 15 and (SD["pct"] <= 25 or SD["pct"] >= 75):
        add("Lockdown" if SD["pct"] >= 75 else "Attackable",
            f"Synergy: {_fx(SD['ppp'], 3)} PPP allowed on {_fx(SD['n'], 0)} possessions ({_ordinal(SD['pct'])} pctile)"
            + (f" · as of {_mdy(SD['asof'])}" if SD.get("asof") else ""))
    # Hand: Synergy's drive direction (player pages), 10+ drives left or right (straight ones left out) with 65%+ one way.
    # A player page's drive_direction "label" ("left" / "right", set by hand) gives the label whatever the sample (DV[2]).
    DV = R.get("drv")
    if DV and (len(DV) > 2 or (DV[0] + DV[1] >= 10 and max(DV[:2]) >= 0.65 * (DV[0] + DV[1]))):
        side = DV[2] if len(DV) > 2 else ("left" if DV[0] > DV[1] else "right")
        n = DV[0] if side == "left" else DV[1]
        add(f"Drives {side}", f"Synergy: drives {side} {n} of {DV[0] + DV[1]}" + (f" ({_fx(100 * n / (DV[0] + DV[1]), 0)}%)" if DV[0] + DV[1] else ""))
    return out


def _mdy(iso):   # "2026-11-11" -> "11/11"
    try:
        return f"{int(iso[5:7])}/{int(iso[8:10])}"
    except (TypeError, ValueError):
        return str(iso)


def _ordinal(n):
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _box_rows(rows):
    """A box score side as compact rows for the tracker: [#, name, MIN, FGM, FGA, 3PM, 3PA, FTM, FTA, OREB, DREB, AST,
    STL, BLK, TO, PF, PTS, starter 0/1]."""
    out = []
    for p in rows or []:
        st = p.get("stats") or {}
        nm = str(p.get("name") or "")
        if nm.upper().startswith(("TM", "TEAM")):
            continue
        m = re.match(r"^(?:[A-Z]\s+)?#?(\d+)\s+(.*)$", nm)
        num, name = (m.group(1), m.group(2)) if m else ("", nm)
        pair = lambda k: [int(x) if x.strip().isdigit() else 0 for x in (str(st.get(k) or "0-0").split("-") + ["0"])[:2]]
        num_ = lambda k: int(str(st.get(k) or "0").split(":")[0] or 0) if str(st.get(k) or "0").split(":")[0].strip().isdigit() else 0
        out.append([num, name, num_("MIN"), *pair("FGM-A"), *pair("3PM-A"), *pair("FTM-A"), num_("OREB"), num_("DREB"),
                    num_("AST"), num_("STL"), num_("BLK"), num_("TO"), num_("PF"), num_("PTS"), 1 if p.get("is_starter") else 0])
    return out


BOX_CTX = {}   # set by generate_leaderboard before export(): the box score's color scales, school colors, FanMatch lines
BX_COLS = ["n", "j", "st", "min", "ortg_e", "fgm", "fga", "tpm", "tpa", "ftm", "fta", "or", "dr", "ast", "stl", "blk", "to",
           "pf", "pts", "bpm", "obpm", "dbpm", "efg", "ts", "top", "ortg", "drtg", "usg", "orp", "drp", "ap", "stp", "blp"]
_BOXES = {}


def box_ctx(players, teams, storylines=None):
    """The leaderboard box score's context for the tracker's copy: color scales as its __bxScales makes them (qualified
    players, teams with games; mean and population sd of each rate, 10+ values), school colors, FanMatch lines."""
    import generate_leaderboard as gl

    def scale(pool, fields):
        out = {}
        for k, f in fields.items():
            v = [float(x[f]) for x in pool if isinstance(x.get(f), (int, float)) and x.get(f) != 0]
            if len(v) >= 10:
                m = sum(v) / len(v)
                sd = (sum((x - m) ** 2 for x in v) / len(v)) ** 0.5
                if sd > 0:
                    out[k] = {"m": round(m, 3), "sd": round(sd, 3)}
        return out
    return {"scales": {"p": scale([x for x in players if x.get("q") or (x.get("mpg") or 0) >= 10],
                                  {"ortg": "ind_ortg", "efg": "efg_pct", "ts": "ts_pct", "orp": "oreb_pct", "drp": "dreb_pct",
                                   "ap": "ast_rate", "top": "tov_pct", "stp": "stl_pct", "blp": "blk_pct", "bpm": "bpm",
                                   "obpm": "obpm", "dbpm": "dbpm"}),
                       "t": scale([x for x in teams if (x.get("gp") or 0) > 0],
                                  {"ortg": "ortg", "efg": "efg_pct", "ts": "ts_pct", "orp": "oreb_pct", "drp": "dreb_pct",
                                   "ap": "ast_pct", "top": "tov_pct", "stp": "stl_pct", "blp": "blk_pct"})},
            "pc": gl.SCHOOL_COLORS, "sc": gl.SCHOOL_SECONDARY_COLORS,
            "fanmatch": [r for r in ((storylines or {}).get("fanmatch_games") or []) if not r.get("upcoming")],
            # each play-by-play game's KenPom attributes and ranks (generate_leaderboard._sl_pbp_ranks), out of pbp_games
            "pbp_ranks": (storylines or {}).get("pbp_ranks") or {}, "pbp_games": (storylines or {}).get("pbp_games") or 0}


def _season_boxes(season):
    """The leaderboard's box score records for the season (generate_leaderboard.build_game_boxes), once per export."""
    if season not in _BOXES:
        import generate_leaderboard as gl
        # the relative folder, as the leaderboard passes it (it looks the season up by that name; the win-probability
        # chart needs it). Scripts run from the project folder.
        _BOXES[season] = gl.build_game_boxes(Path(f"{season} Team Statistics"))
    return _BOXES[season]


def _pack_box(rec):
    """A box score record for the tracker: the leaderboard's own (its renderBoxScore draws it there too), rows as arrays
    in BX_COLS order."""
    r1 = lambda v: round(v, 1) if isinstance(v, float) else v
    pack = lambda T: {t: [[r1(row.get(c)) for c in BX_COLS] for row in rows] for t, rows in (T or {}).items()}
    out = {k: rec[k] for k in ("d", "h", "v", "sc", "p", "wp", "miss") if k in rec}
    out["t"] = pack(rec.get("t"))
    if rec.get("hv"):
        out["hv"] = {per: pack(T) for per, T in rec["hv"].items()}
    return out


def _box_tsb(box, ours, theirs, kill):
    """True Shot Battle counts for one game from a saved box score: [FGA, FTA, OREB, DREB, TO, PF] for us, the same for
    them, then 10-0 runs for / against (None without play-by-play), as the leaderboard's game_ratings "tsb"."""
    def tot(label):
        t = [0] * 6
        for r in box["teams"].get(label) or []:
            st = r.get("stats") or {}
            try:
                t[0] += int(str(st.get("FGM-A", "0-0")).split("-")[1]); t[1] += int(str(st.get("FTM-A", "0-0")).split("-")[1])
                t[2] += int(st.get("OREB") or 0); t[3] += int(st.get("DREB") or 0)
                t[4] += int(st.get("TO") or 0); t[5] += int(st.get("PF") or 0)
            except (ValueError, IndexError, TypeError):
                return None
        return t
    a, b = tot(ours), tot(theirs)
    if not a or not b or not a[0] or not b[0]:
        return None
    a[5], b[5] = a[5] or None, b[5] or None   # no fouls in the box: unknown, not 0
    return a + b + (list(kill) if kill else [None, None])


def team_schedule(season, team):
    """The team's season for the tracker (its Rosters screen, Schedule): every game on its typed-in schedule, played ones
    with the result and both box scores from the saved box score files, plus any played game the schedule doesn't list
    (a TBA tournament game). [{d: "M/D", o: opponent, ha: H/A/N, t: time, ev: event, r: W/L, s: [us, them],
    b: [our rows, their rows] (_box_rows), mq: minutes not real}], by date."""
    import generate_leaderboard as gl
    norm = lambda x: re.sub(r"[^a-z0-9]", "", str(x).lower())
    games = {}
    for f in sorted(Path(__file__).resolve().parent.glob(f"{season} Teams Schedules/*/{team}/*/*.json")):
        try:
            box = json.load(open(f))
        except (OSError, ValueError):
            continue
        if not isinstance(box, dict) or len(box.get("teams") or {}) != 2:
            continue
        labels = list(box["teams"])
        opp_slug = norm(f.parent.name.split("_", 1)[-1])
        ours = next((l for l in labels if norm(l) == norm(team)), None) or next(
            (l for l in labels if norm(team) in norm(l) or norm(l) in norm(team)), None) or next(
            (l for l in labels if norm(l) != opp_slug and opp_slug not in norm(l)), labels[0])
        theirs = next(l for l in labels if l != ours)
        sc = box.get("score") or {}
        try:
            us, them = int(sc.get(ours)), int(sc.get(theirs))
        except (TypeError, ValueError):
            us = them = None
        mo, dy, _ = (str(box.get("date") or "").split("/") + ["", "", ""])[:3]
        key = f"{int(mo)}/{int(dy)}" if mo.isdigit() and dy.isdigit() else f.parent.name[4:8]
        mq = box.get("minutes_quality") or {}
        import generate_leaderboard as gl
        bkey = f"{box.get('date')}|" + "|".join(sorted(gl._box_norm(x) for x in labels))
        rec = _season_boxes(season).get(bkey)
        fm = next((r for r in BOX_CTX.get("fanmatch") or [] if r.get("date") == box.get("date")
                   and sorted(gl._box_norm(x) for x in (r.get("winner"), r.get("loser"))) == sorted(gl._box_norm(x) for x in labels)), None)
        bd = str(box.get("date") or "")
        bd = "/".join(str(int(x)) if x.isdigit() else x for x in bd.split("/"))
        games[(key, norm(theirs))] = {
            "bx": _pack_box(rec) if rec else None,
            "tsb": _box_tsb(box, ours, theirs, gl._kill_shots(season).get((bd, team))),
            "fm": {k: fm.get(k) for k in ("date", "winner", "loser", "pregame_margin_w", "pregame_winner_net", "pregame_loser_net",
                                          "home_team")} if fm else None,
            # the box score chart's attributes with their ranks ([min WP, rank, excitement, rank, dominance, rank,
            # tension, rank]) of "an" games: only this game's numbers, not the season's
            "at": (BOX_CTX.get("pbp_ranks") or {}).get(bkey), "an": BOX_CTX.get("pbp_games") or None,
            "d": key, "o": theirs, "ha": "H" if box.get("home") == ours else "A",
            "r": None if us is None or us == them else "W" if us > them else "L", "s": [us, them],
            "mq": [(mq.get(ours) or {}).get("minutes") not in (None, "REAL", "PBP"), (mq.get(theirs) or {}).get("minutes") not in (None, "REAL", "PBP")]}
    out = []
    used = set()
    for d, opp, canon_opp, ha, conf, tm, notes, host, ev in (gl.load_season_schedules(season).get(team) or []):
        key = "/".join(d.split("/")[:2])
        hit = next((k for k in games if k[0] == key and k not in used and (norm(canon_opp or opp) in k[1] or k[1] in norm(canon_opp or opp)
                                                                           or opp.upper() == "TBA")), None)
        if hit:
            used.add(hit)
            g = dict(games[hit], ha={"Home": "H", "Away": "A"}.get(ha, "N"), t=tm, ev=ev, c=conf)
        else:
            g = {"d": key, "o": opp, "ha": {"Home": "H", "Away": "A"}.get(ha, "N"), "t": tm, "ev": ev, "c": conf, "r": None}
        out.append(g)
    out += [g for k, g in games.items() if k not in used]
    # A tournament TBA game the bracket (brackets.json) has decided by now: its opponent and tip time, as FanMatch shows them
    try:
        import brackets
        res = {(r["date"], frozenset((r["winner"], r["loser"]))): r["winner"] for r in BOX_CTX.get("fanmatch") or []
               if r.get("winner") and r.get("loser") and not r.get("upcoming")}
        for t in brackets.load(season).values():
            sides, _, _ = brackets._resolve(t, res)
            for gm in t["games"]:
                a_, b_ = sides[gm["id"]]
                if team not in (a_, b_) or not a_ or not b_:
                    continue
                key = "/".join(gm["date"].split("/")[:2])
                row = next((g for g in out if g["d"] == key and str(g.get("o", "")).upper() in ("TBA", "TBD") and g.get("r") is None), None)
                if row:
                    row.update(o=b_ if a_ == team else a_, t=row.get("t") or gm["time"], bk=gm.get("label", ""))
    except Exception as ex:
        print(f"  note: bracket opponents not filled ({ex})")
    yr = lambda d: (int(d.split("/")[0]) < 7, int(d.split("/")[0]), int(d.split("/")[1]))
    return sorted(out, key=lambda g: yr(g["d"]))


REC_CATS = ["PTS", "FGM", "3PM", "FTM", "OREB", "DREB", "REB", "AST", "STL", "BLK", "margin"]


def _records_file(name):
    f = Path(__file__).resolve().parent.parent / "season_data" / f"records_{name}.js"
    try:
        s = f.read_text(encoding="utf-8")
        return json.loads(s[s.index(",") + 1:s.rindex(")")])
    except (OSError, ValueError):
        return {}


def team_records(team):
    """The tracker's record banner: the team's all-time single-game team records (school) and the state's, from the
    leaderboard's Records files (record_book.py, written before this runs): {"school": {cat: [value, opponent, date,
    score]}, "state": {cat: [value, team, opponent, date, score]}}, cat in REC_CATS (margin = margin of victory)."""
    import record_book
    out = {"school": {}, "state": {}}
    for scope, name in (("school", record_book.slug(record_book.TEAM_RENAME.get(team, team))), ("state", "state")):
        lists = (_records_file(name).get("lists") or {}).get("all") or {}
        for c in REC_CATS:
            rows = lists.get("tg_" + c) or []
            if rows:
                r = rows[0]
                out[scope][c] = [r[0], r[2], r[3], r[4]] if scope == "school" else [r[0], r[1], r[2], r[3], r[4]]
    return out


# Status and X Factor labels (tracker roster cards, scouting reports), from the team's box scores, decided again on
# every build so they clear the night a player comes back:
#   O  = hasn't played in the team's last 5+ games with a box score; Q = the last 2-4. Only players with a real role
#        (12+ minutes or 5+ points a game when he plays). Box scores can't tell injury from a coach's decision, so the
#        label always says to verify it independently.
#   X Factor / Gone Off / Shot Hunter = role players (not the team's top 3 scorers, 5+ games, not O) who could burn
#        us if we take away their main guys: scores 15+ often / has scored 15+ / takes 5+ shots a game. Rules below.
STATUS_Q, STATUS_O = 2, 5
# X Factor (backtested on every clean box 2016-27, PIPELINE_NOTES 12/29): 15+ points in 15%+ of his games (5+ games),
# the share pulled toward the role-player average (6.9%) over 4 games. Opponent strength and TS% added nothing.
# Gone Off: any 15+ game below that. Shot Hunter: no 15+ yet, but 5+ shots a game or 6+ over his last 3.
# A player with any of these (or Efficient role player) is never Help off: see no_help_off.
XF_PTS, XF_SHARE, XF_PRIOR, XF_K, XF_MIN_GP, XF_FGA, XF_FGA3 = 15, 0.15, 0.069, 4, 5, 5, 6


NOT_HELP_OFF = {"X Factor", "Efficient role player"}
FIRST_OPT_GAP = 1.5   # 1st option: points a game ahead of their #2 (auto_labels)
IV_LOW_TS, IV_LOW_TSA = 45, 25   # Inefficient volume for players with too few minutes to be ranked (auto_labels)


def no_help_off(labels):
    """Labels that disagree (12/29): never sag off an X Factor or Efficient role player (Help off goes); a Help off
    starter isn't a Gone Off / Shot Hunter threat (under-5-point starters with those burned 12-13%, near the 8% of no
    label); an Inefficient volume player isn't a Shot Hunter (we want him shooting)."""
    lab = lambda x: x["l"] if isinstance(x, dict) else x
    names = {lab(x) for x in labels}
    drop = set()
    if names & NOT_HELP_OFF:
        drop.add("Help off")
    elif "Help off" in names:
        drop |= {"Gone Off", "Shot Hunter"}
    if "Inefficient volume" in names:
        drop.add("Shot Hunter")
    return [x for x in labels if lab(x) not in drop]


def status_labels(season, ratings, team, rows):
    """{player name: [labels]} for O / Q / X Factor / Gone Off / Shot Hunter (rules above)."""
    import generate_team_stats as gts
    d = uaa.find_team_stats(team)
    sched = Path(str(d).replace(" Team Statistics", " Teams Schedules")) if d else None
    if not sched or not sched.exists():
        return {}
    net = sorted(((r[0] - r[1], t) for t, r in (ratings or {}).items() if r and r[0] is not None and r[1] is not None),
                 reverse=True)
    rank = {t: i + 1 for i, (_, t) in enumerate(net)}
    games = []   # (date, opponent, {player: stats}) for each game whose box has this team's players
    for gd in sorted(x for x in sched.iterdir() if x.is_dir() and x.name[:8].isdigit()):
        f = next(iter(sorted(gd.glob("*.json"))), None)
        if not f:
            continue
        try:
            bs = json.loads(f.read_text())
        except ValueError:
            continue
        k = gts._find_team_key(team, bs)
        pl = {}
        for r in (bs.get("teams") or {}).get(k) or []:
            st = r.get("stats") or {}
            # "#3 Name" and "G 22 Name" (position + number, some boxes) are the same player as "Name"
            nm = re.sub(r"^[A-Za-z]{1,2}\s+\d+\s+", "", re.sub(r"^#\S*\s+", "", r.get("name") or "").strip()).strip()
            if not nm or nm.upper().startswith("TM") or nm.lower() in ("team", "m team", team.lower()):
                continue
            mn = st.get("MIN")
            played = (mn not in (None, "", "0", "-", "--")) or any(st.get(x) not in (None, "", "0", "0-0") for x in ("FGM-A", "FTM-A", "PTS", "DREB", "OREB", "AST", "PF"))
            if played:
                pl[nm] = st
        if gts.blank_side((bs.get("teams") or {}).get(k) or []):
            pl = {}               # names only (generate_team_stats.blank_side): no game played
        if len(pl) < 5:          # no usable box for us: doesn't count either way (like a game with no box)
            continue
        opp = next((gts._resolve_team_name(t) for t in (bs.get("teams") or {}) if t != k), "")
        games.append((gd.name[:8], opp, pl))
    if not games:
        return {}
    low = lambda x: x.lower().strip()
    rowby = {low(r["name"]): r for r in rows if r.get("name")}
    md = lambda d8: f"{int(d8[4:6])}/{int(d8[6:8])}"
    out = {}
    top3 = {low(r["name"]) for r in sorted([r for r in rows if (r.get("gp") or 0) >= max(1, len(games) // 2)],
                                          key=lambda r: -(r.get("ppg") or 0))[:3]}
    for key, R in rowby.items():
        idx = [i for i, g in enumerate(games) if any(low(n) == key for n in g[2])]
        if not idx:
            continue
        miss = len(games) - 1 - idx[-1]
        mpg, ppg = R.get("mpg") or 0, R.get("ppg") or 0
        role = (mpg >= 12) or (not mpg and ppg >= 5) or ppg >= 5
        L = []
        if role and miss >= STATUS_Q:
            last = md(games[idx[-1]][0])
            if miss >= STATUS_O:
                L.append({"l": f"O · since {last}", "st": "O",
                          "why": f"Hasn't played in the team's last {miss} games (last game {last}). From box scores only: verify independently (injury, suspension, left the team) before counting him out."})
            else:
                L.append({"l": f"Q · missed {miss}", "st": "Q",
                          "why": f"Missed the team's last {miss} games (last game {last}). From box scores only: verify independently before the game."})
        if key not in top3 and not (L and L[0]["st"] == "O") and len(idx) >= XF_MIN_GP:
            mine = [(games[i], next(v for n, v in games[i][2].items() if low(n) == key)) for i in idx]
            n_ = lambda st, k: int(st.get(k) or 0) if str(st.get(k) or "0").lstrip("-").isdigit() else 0
            big = sorted(((n_(st, "PTS"), d8, opp, st) for (d8, opp, _), st in mine if n_(st, "PTS") >= XF_PTS),
                         key=lambda b: (-b[0], b[1]))
            # share of his games with 15+, pulled toward the role-player average over 4 games (2 of 3 isn't 10 of 15)
            share = (len(big) + XF_K * XF_PRIOR) / (len(idx) + XF_K)
            fga = [int(st.get("FGM-A").split("-")[1]) if re.fullmatch(r"\d+-\d+", st.get("FGM-A") or "") else 0 for _, st in mine]
            last3 = sum(fga[-3:]) / 3 if len(fga) >= 3 else 0
            # Three labels, most likely first (12/29 backtest, role players on nights a star sat or they got extra
            # shots: burned for 15+ efficiently 34% / 22% / 17% of the time, 8% with none of them)
            if share >= XF_SHARE:
                pts, d8, opp, st = big[0]
                lab, why = "X Factor", f"Scored {XF_PTS}+ in {len(big)} of his {len(idx)} games (best: {pts} vs {opp} {md(d8)}). Most likely to go off if we take away their main guys."
            elif big:
                lab = "Gone Off"
                why = (f"Scored {XF_PTS}+ " + ("once" if len(big) == 1 else "twice" if len(big) == 2 else f"{len(big)} times") + f" in {len(idx)} games: "
                       + ", ".join(f"{p_} vs {o_} {md(d_)}" for p_, d_, o_, _ in sorted(big, key=lambda b: b[1], reverse=True)[:3]) + ". Could go off if we take away their main guys.")
            elif sum(fga) / len(fga) >= XF_FGA or last3 >= XF_FGA3:
                lab, why = "Shot Hunter", f"Takes {_fx(sum(fga) / len(fga), 1)} shots a game ({_fx(last3, 1)} over his last 3) but hasn't scored {XF_PTS}+ yet. The shots are there if we take away their main guys."
            else:
                lab = None
            if lab:
                L.append({"l": lab, "why": why + f" Averages {_fx(float(ppg), 1)} pts; not one of their top 3 scorers."})
        if L:
            out[R["name"]] = L
    return out


def team_file(season, ratings, team):
    """One team's season stats and every player's lines, for the tracker."""
    d = uaa.find_team_stats(team)
    adv, summ = _load(d / "advanced_analytics.json"), _load(d / "team_summary.json")
    t_adv = {k: v for k, v in (adv.get("team") or {}).items() if k not in ("game_ratings", "game_ff")}
    players = al.load_players(season, ratings, team=team)
    for p in adv.get("players") or []:
        n = p.get("name")
        if n in players:
            players[n]["adv"] = {k: v for k, v in p.items() if k != "name"}
    body = {"team": dict({k: summ.get(k) for k in ("games_played", "record", "totals", "averages", "opponent_totals", "opponent_averages") if summ.get(k) is not None},
                         adv=t_adv), "players": players}
    try:
        body["records"] = team_records(team)
    except Exception as e:
        print(f"  note: no records for {team}: {e}")
    # The leaderboard's Team Stats table for this team: Basic and Advanced rows, each with its State Ranks.
    try:
        rosters, ranks, totals = leaderboard_tables()
        r = rosters.get(team)
        if r:
            body["table"] = {"adv": r["adv"], "rankOf": totals,
                             "rows": [dict(p, rank=ranks.get((p["name"], team), {})) for p in r["players"]]}
            for row in body["table"]["rows"]:   # the labels, decided once here (auto_labels): the tracker and the reports
                row["labels"] = auto_labels(row, body["table"])
            try:   # X Factor / Gone Off / Shot Hunter first (status_labels); O / Q are the leaderboard's icons, not tracker labels
                stl = status_labels(season, ratings, team, body["table"]["rows"])
                for row in body["table"]["rows"]:
                    row["labels"] = no_help_off([{"l": x["l"], "why": x["why"]} for x in stl.get(row.get("name"), []) if not x.get("st")] + row["labels"])
            except Exception as ex:
                print(f"export_ratings: no status labels for {team}: {ex}")
    except Exception as ex:   # the table is extra: never lose the rest of the file over it
        print(f"export_ratings: no Team Stats table for {team}: {ex}")
    try:
        body["schedule"] = team_schedule(season, team)
    except Exception as ex:   # extra too
        print(f"export_ratings: no schedule for {team}: {ex}")
    try:
        sh = stat_shift(season, team)
        if sh:
            body["shift"] = sh
    except Exception as ex:   # extra too
        print(f"export_ratings: no stat shift data for {team}: {ex}")
    return body


SHIFT_K = ("fga", "fgm", "fg3a", "fg3m", "fta", "ftm", "oreb", "dreb", "ast", "stl", "blk", "tov", "pf")
_STINTS = {}


def stat_shift(season, team):
    """The tracker's Stat shift (a player's stats with chosen teammates on / off the floor): every clean stretch of
    the team's play-by-play games with the same ten on the floor (compute_pbp_lineups' stints; repaired stretches
    left out). {"k": count keys, "p": player names, "g": [[date, opponent, H/A, [stint, ...]]]}; a stint is
    [five (indexes into p), secs, own poss, opp poss, pts for, pts against, garbage time 0/1, team counts,
    opponent counts, [[player index, counts...], ...]] with counts in SHIFT_K order."""
    if season not in _STINTS:
        try:
            _STINTS[season] = json.load(open(Path(__file__).resolve().parent / "internal_data" / "pbp_stints" / f"{season}.json"))
        except (OSError, ValueError):
            _STINTS[season] = {}
    games = [g for g in _STINTS[season].get("games") or [] if team in (g.get("visitor"), g.get("home"))]
    names, ix, out = [], {}, []

    def pi(n):
        if n not in ix:
            ix[n] = len(names)
            names.append(n)
        return ix[n]

    cnt = lambda c: [int(c.get(k, 0)) for k in SHIFT_K]
    for g in sorted(games, key=lambda g: g["date"]):
        s = 0 if g["visitor"] == team else 1
        rows = []
        for x in g.get("stints") or []:
            if x.get("unsure") or "pc" not in x:
                continue
            five = x["v"] if s == 0 else x["h"]
            rows.append([[pi(n) for n in five], x["secs"], x["poss"][s], x["poss"][1 - s], x["pts"][s], x["pts"][1 - s],
                         int(bool(x.get("gt"))), cnt(x["c"][s]), cnt(x["c"][1 - s]),
                         [[pi(n)] + cnt(c) for n, c in x["pc"][s].items()]])
        if rows:
            out.append([g["date"], g["home"] if s == 0 else g["visitor"], "N" if g.get("site") == "neutral" else "A" if s == 0 else "H", rows])
    return {"k": list(SHIFT_K), "p": names, "g": out} if out else None


def export_teams(season, ratings, out_dir, generated, teams):
    """../poss/teams/<team>.json for each of `teams`; other files in the folder are removed. Returns {team: path}."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    index = {}
    for t in teams:
        if t not in ratings:
            continue
        body = team_file(season, ratings, t)
        if not body["players"]:
            continue
        f = out_dir / f"{SLUG(t)}.json"
        json.dump(dict({"app": "moorpark-possession-tracker", "kind": "team-file", "version": 1, "name": t, "season": season,
                        "generatedAt": generated, "qualityMargin": al.QUALITY_MARGIN}, **body), open(f, "w"), separators=(",", ":"))
        index[t] = f"{out_dir.name}/{f.name}"
    keep = {Path(p).name for p in index.values()}
    for f in out_dir.glob("*.json"):
        if f.name not in keep:
            f.unlink()
    return index


def export_rosters(season, out):
    """../poss/rosters.json: the typed-in rosters (season_rosters.py), so the tracker has every opponent's numbers and
    names before any box score. Rewritten only when a roster changed (its "version" is the content's hash)."""
    teams = season_rosters.load(season)
    # Position: our box-score position (compute_positions_from_boxscore: PG, s-PG, CG, WG, WF, S-PF, PF/C, C) once a
    # player has one (5+ games); blank until then. The roster pages' own positions aren't used.
    pos = {}
    try:
        from ccc_config import fix_player_name
        for r in csv.DictReader(open(Path(__file__).resolve().parent / "internal_data" / f"player_positions_{season.replace('-', '_')}.csv")):
            pos[(r["team"].strip(), _words(r["name"]))] = (r.get("pos_class") or "").strip()
    except (OSError, ValueError):
        pass
    from ccc_config import fix_player_name
    teams = {t: [dict(p, pos=pos.get((t, _words(fix_player_name(p.get("name", "")))), "")) for p in rows] for t, rows in teams.items()}
    version = hashlib.sha1(json.dumps(teams, sort_keys=True).encode()).hexdigest()[:12]
    try:
        if json.load(open(out)).get("version") == version:
            return
    except (OSError, ValueError):
        pass
    json.dump({"app": "moorpark-possession-tracker", "kind": "rosters", "season": season, "version": version,
               "aliases": dict(uaa.OPPONENT_ALIASES), "teams": teams}, open(out, "w"), separators=(",", ":"))
    print(f"export_ratings: {len(teams)} {season} rosters -> {Path(out).name}")


def export(season=None, out=OUT):
    # Only the tracker's season (ccc_config.TRACKER_SEASON) is ever published. Before it has ratings the files are
    # written empty (and older team files removed), so the iPad never shows another season's numbers.
    season = season or TRACKER_SEASON
    export_rosters(season, Path(out).parent / "rosters.json")
    ratings = al.load_ratings(season) if (Path(f"{season} Team Statistics").exists()) else {}
    # Preseason ratings (build_preseason.py: last season's numbers, for the leaderboard) are not this season's:
    # the tracker keeps showing nothing for a team until it has played.
    pre = {f.parent.name for f in Path(f"{season} Team Statistics").glob("*/*/advanced_analytics.json")
           if json.load(open(f)).get("team", {}).get("preseason")}
    ratings = {t: r for t, r in ratings.items() if t not in pre}
    if not ratings:
        out = Path(out)
        res = {"app": "moorpark-possession-tracker", "kind": "team-ratings", "version": 1,
               "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"), "season": season,
               "homeAdvantage": uaa.HOME_ADVANTAGE, "qualityMargin": al.QUALITY_MARGIN, "aliases": dict(uaa.OPPONENT_ALIASES),
               "teams": {}, "phase": al.season_phase(), "playerSeason": {}, "scheduled": [], "teamFiles": {}}
        export_teams(season, {}, out.parent / "teams", res["generatedAt"], [])
        out.parent.mkdir(parents=True, exist_ok=True)
        json.dump(res, open(out, "w"), separators=(",", ":"))
        print(f"export_ratings: no {season} ratings yet: wrote an empty {out.name} and cleared the team files (the tracker shows {season} only)")
        return res
    factors = al.load_factors(season)
    if not BOX_CTX:   # run on its own (not from the leaderboard build): the box score context from the saved data
        try:
            import generate_leaderboard as gl
            BOX_CTX.update(box_ctx(gl.load_players(), gl.load_teams(), gl.load_storylines()))
        except Exception as ex:
            print(f"export_ratings: box score colors / FanMatch lines skipped: {ex}")
    teams = {}
    for team in uaa.all_stat_teams():
        p = uaa.find_team_stats(team) / "advanced_analytics.json"
        if team not in ratings or not p.exists():
            continue
        t = json.load(open(p)).get("team", {})
        o, d = ratings[team]
        f = factors.get(team) or {}
        teams[team] = {"ortg": round(o, 2), "drtg": round(d, 2), "games": len(t.get("game_ratings") or []) or None,
                       "ff": {k: f.get(k) for k in ("efg_pct", "tov_pct", "oreb_pct", "dreb_pct", "ft_rate",
                                                     "opp_efg_pct", "opp_tov_pct", "opp_ft_rate") if f.get(k) is not None}}
    generated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    sched = schedule_opponents(season)
    extra, missing = potential_opponents(ratings)
    if missing:
        print(f"export_ratings: tracker_teams.txt names not matched to a team: {', '.join(missing)}")
    out = Path(out)
    res = {
        "app": "moorpark-possession-tracker", "kind": "team-ratings", "version": 1,
        "generatedAt": generated,
        "season": season, "homeAdvantage": uaa.HOME_ADVANTAGE, "qualityMargin": al.QUALITY_MARGIN,
        "aliases": dict(uaa.OPPONENT_ALIASES), "teams": teams, "phase": al.season_phase(),
        "playerSeason": al.load_players(season, ratings),
        "scheduled": sched,
        "teamFiles": export_teams(season, ratings, out.parent / "teams", generated, ["Moorpark"] + sched + [t for t in extra if t not in sched]),
        # the opponent box scores' color scales and school colors (the leaderboard's box score, Rosters -> Schedule)
        "box": {"cols": BX_COLS, "scales": BOX_CTX.get("scales") or {}, "pc": BOX_CTX.get("pc") or {}, "sc": BOX_CTX.get("sc") or {}},
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    json.dump(res, open(out, "w"), separators=(",", ":"))
    print(f"export_ratings: {season}, {len(teams)} teams, {len(res['playerSeason'])} Moorpark players, "
          f"{len(res['teamFiles'])} team files ({len(sched)} on our schedule, {len(extra)} in tracker_teams.txt) -> {out}")
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--season", help="e.g. 2026-27 (default: ccc_config.TRACKER_SEASON)")
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args()
    export(a.season, a.out)
