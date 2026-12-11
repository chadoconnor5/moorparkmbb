from __future__ import annotations

from pathlib import Path
import argparse
import csv
import json
from ccc_config import NO_TEAM as _NO_TEAM
import season_rosters as _season_rosters
import rank_history as _rank_history
import math
import re
import shutil
import unicodedata
from dataclasses import dataclass
from datetime import datetime

from generate_team_pages import SCHOOL_COLORS, SCHOOL_SECONDARY_COLORS
from update_advanced_analytics import STAT_DEFINITIONS, prior_weight as _prior_weight
from compute_ccc_bpm import (
    BPM_COEFFS, BPM_ROLE_COEFFS, OBPM_COEFFS, OBPM_ROLE_COEFFS, raw_metric,
)
from compute_moorpark_lineups import build_moorpark_lineups
# Game-tracker lineup upload (opponent-adjusted; read in the browser, never published).
_TRACKER_LU_JS = (Path(__file__).resolve().parent / "leaderboard_tracker_lineups.js").read_text()
from compute_team_keys import build_keys, load_all_games as load_all_games_keys, LAST_5 as LAST_5_KEYS
import box_minutes


# ---------------------------------------------------------------------------
# Storylines helpers (inlined from generate_game_storylines.py)
# ---------------------------------------------------------------------------

@dataclass
class _RunningRating:
    # Optionally seeded with a prior NET rating (e.g. decayed prior season) that
    # linearly fades to zero once `fade_games` real games have been played.
    def __init__(self, prior_net: float = 0.0, fade_games: int = 5):
        self.ortg_sum: float = 0.0
        self.drtg_sum: float = 0.0
        self.games: int = 0
        self.prior_net: float = prior_net
        self._fade_games: int = fade_games

    @property
    def net(self) -> float:
        if self.games == 0:
            return self.prior_net
        observed = (self.ortg_sum - self.drtg_sum) / self.games
        if self.games >= self._fade_games:
            return observed
        fade = 1.0 - self.games / self._fade_games
        return (1.0 - fade) * observed + fade * self.prior_net

    def update(self, ortg: float, drtg: float) -> None:
        self.ortg_sum += ortg
        self.drtg_sum += drtg
        self.games += 1


def _sl_parse_date(s: str) -> datetime:
    s = s.strip("'\"")
    if "-" in s and "/" not in s:
        # YYYY-MM-DD format
        y, m, d = s.split("-")
    else:
        m, d, y = s.split("/")
    return datetime(int(y), int(m), int(d))


def _sl_date_sort_key(date_str: str) -> tuple:
    try:
        s = date_str.strip("'\"")
        if "-" in s and "/" not in s:
            y, m, d = s.split("-")
        else:
            m, d, y = s.split("/")
        return (int(y), int(m), int(d))
    except Exception:
        return (0, 0, 0)


def _sl_logistic(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    z = math.exp(x)
    return z / (1.0 + z)


def _sl_safe_possessions(ts: dict, os_: dict):
    t_broken = ts.get("FGA", 0) == 0 and ts.get("PTS", 0) == 0
    o_broken = os_.get("FGA", 0) == 0 and os_.get("PTS", 0) == 0
    if t_broken and o_broken:
        return None
    def _poss(s): return (s.get("FGA", 0) - s.get("OREB", 0)) + s.get("TO", 0) + 0.475 * s.get("FTA", 0)
    tp, op = _poss(ts), _poss(os_)
    if t_broken or tp <= 0: return op if op > 0 else None
    if o_broken or op <= 0: return tp if tp > 0 else None
    return (tp + op) / 2


def _compute_game_ff(ts: dict, os_: dict, poss: float, game_min: int = 40) -> dict:
    """Compute per-game four-factor stats from box scores."""
    fga = ts.get('FGA', 0)
    if fga == 0 or poss <= 0:
        return {}
    fgm = ts.get('FGM', 0); tpm = ts.get('3PM', 0); tpa = ts.get('3PA', 0)
    fta = ts.get('FTA', 0); oreb = ts.get('OREB', 0); dreb = ts.get('DREB', 0)
    to_ = ts.get('TO', 0)
    o_fga = os_.get('FGA', 0); o_fgm = os_.get('FGM', 0); o_tpm = os_.get('3PM', 0)
    o_tpa = os_.get('3PA', 0); o_fta = os_.get('FTA', 0)
    o_oreb = os_.get('OREB', 0); o_to = os_.get('TO', 0)
    min_ = max(game_min, 40)
    pace = round(poss * (40.0 / min_), 1)
    return {
        'pace': pace,
        'o_efg': round((fgm + 0.5 * tpm) / max(fga, 1) * 100, 1),
        'o_tov': round(to_ / max(fga + 0.475 * fta + to_, 1) * 100, 1),
        'o_or':  round(oreb / max(oreb + o_oreb, 1) * 100, 1),  # opponent's OREB as def rebound
        'o_ftr': round(fta / max(fga, 1) * 100, 1),
        'o_2p':  round((fgm - tpm) / max(fga - tpa, 1) * 100, 1) if (fga - tpa) > 0 else 0.0,
        'o_3p':  round(tpm / max(tpa, 1) * 100, 1) if tpa > 0 else 0.0,
        'd_efg': round((o_fgm + 0.5 * o_tpm) / max(o_fga, 1) * 100, 1),
        'd_tov': round(o_to / max(o_fga + 0.475 * o_fta + o_to, 1) * 100, 1),
        'd_or':  round(o_oreb / max(o_oreb + dreb, 1) * 100, 1),
        'd_ftr': round(o_fta / max(o_fga, 1) * 100, 1),
        'd_2p':  round((o_fgm - o_tpm) / max(o_fga - o_tpa, 1) * 100, 1) if (o_fga - o_tpa) > 0 else 0.0,
        'd_3p':  round(o_tpm / max(o_tpa, 1) * 100, 1) if o_tpa > 0 else 0.0,
    }

    return (tp + op) / 2


OT_MAX_MARGIN = 15   # an overtime game was tied after regulation: a win by more is a scorekeeper's minutes, not OT


def _sl_infer_ot(minutes, margin=None) -> int:
    if minutes is None or minutes <= 40: return 0
    if minutes > 65: return 0  # corrupted MIN value, treat as regulation
    # 11/3/2016 Riverside 102, Moorpark 58 read as 4OT (both sides' minutes added up to 300)
    if margin is not None and margin > OT_MAX_MARGIN: return 0
    return max(0, int(round((minutes - 40) / 5)))


def _sl_load_games(stats_dir: Path) -> tuple[dict, set]:
    by_team: dict[str, list] = {}
    team_names: set[str] = set()
    for conf_dir in sorted(stats_dir.iterdir()):
        if not conf_dir.is_dir(): continue
        for team_dir in sorted(conf_dir.iterdir()):
            if not team_dir.is_dir(): continue
            gl = team_dir / "game_log.json"
            if not gl.exists(): continue
            data = json.load(open(gl))
            team = data.get("team", team_dir.name)
            by_team[team] = data.get("games", [])
            team_names.add(team)
    return by_team, team_names


def _sl_load_priors(prior_stats_dir: Path, decay: float = 0.60) -> dict:
    """Load decayed NET ratings from a prior season to seed _RunningRating."""
    priors: dict[str, float] = {}
    if not prior_stats_dir.exists():
        return priors
    for conf_dir in sorted(prior_stats_dir.iterdir()):
        if not conf_dir.is_dir(): continue
        for team_dir in sorted(conf_dir.iterdir()):
            if not team_dir.is_dir(): continue
            adv_path = team_dir / "advanced_analytics.json"
            if not adv_path.exists(): continue
            try:
                adv = json.load(open(adv_path))
                net = adv.get("team", {}).get("net_rtg")
                if net is not None:
                    priors[team_dir.name] = net * decay
            except Exception:
                pass
    return priors


def _court_pts(g: dict):
    """(team, opponent) points on the court: a forfeit keeps them in court_score (its team / opponent score is 2-0)."""
    c = g.get("court_score")
    return (c[0], c[1]) if c else (g.get("team_score", 0) or 0, g.get("opponent_score", 0) or 0)


def _sl_dedupe(by_team: dict, system_teams: set, exclude_zero: bool) -> list:
    unique: dict = {}
    for team in sorted(by_team):
        for g in by_team[team]:
            opp = g.get("opponent", "")
            if opp not in system_teams: continue
            date_str = g.get("date", "")
            pair = tuple(sorted([team, opp]))
            key = (date_str, pair[0], pair[1])
            if key in unique: continue
            ts = g.get("team_stats") or {}
            os_ = g.get("opponent_stats") or {}
            poss = _sl_safe_possessions(ts, os_)
            if not poss or poss <= 0: continue
            # a forfeit (ccc_config.FORFEITS): the 2-0 result names the winner and the score; the ratings use the court's
            ts_, os = g.get("team_score", 0), g.get("opponent_score", 0)
            cts, cos = _court_pts(g)
            if exclude_zero and (cts == 0 or cos == 0): continue
            mins = g.get("MIN", 40)
            t_ortg, t_drtg = (cts / poss) * 100, (cos / poss) * 100
            o_ortg, o_drtg = (cos / poss) * 100, (cts / poss) * 100
            if ts_ >= os:
                winner, loser, ws, ls = team, opp, ts_, os
                w_ortg, w_drtg = t_ortg, t_drtg
            else:
                winner, loser, ws, ls = opp, team, os, ts_
                w_ortg, w_drtg = o_ortg, o_drtg
            loc = (g.get("location") or "").strip().lower()
            home = team if loc == "home" else (opp if loc == "away" else None)
            unique[key] = {
                "date": date_str, "date_obj": _sl_parse_date(date_str),
                "team": team, "opponent": opp,
                "winner": winner, "loser": loser,
                "winner_score": ws, "loser_score": ls,
                "margin": abs(ws - ls), "minutes": mins,
                "overtimes": _sl_infer_ot(mins, abs(ws - ls)), "possessions": poss,
                "team_ortg": t_ortg, "team_drtg": t_drtg,
                "opp_ortg": o_ortg, "opp_drtg": o_drtg,
                "winner_ortg": w_ortg, "winner_drtg": w_drtg,
                "winner_game_net": w_ortg - w_drtg, "home_team": home,
                **({"forfeit": True} if g.get("forfeit") else {}),
            }
    games = list(unique.values())
    games.sort(key=lambda g: (g["date_obj"], min(g["team"], g["opponent"]), max(g["team"], g["opponent"])))
    return games


# Opponent-adjusted pregame ratings for FanMatch's played games (2026-27 on): every game is predicted from the games
# before its date only, KenPom-style (each team's offense / defense / tempo adjusted for its opponents, every game
# weighted the same, home court 1.4% of efficiency each way), seeded with last season's final ratings regressed 30%
# toward average and counted as 3 games. A backtest of 2024-25 and 2025-26 (every game, ratings as of its date):
# 78-79% of winners and 9.7-9.8 points off the margin, against 76-78% and 10.8-11.3 for the running ratings
# (_RunningRating) the older seasons keep. Recency weighting and discounting blowouts (Torvik's) didn't help.
ADJ_HCA, ADJ_SIGMA, ADJ_PRIOR_GAMES, ADJ_REGRESS = 0.014, 11.0, 3.0, 0.30
# 11/17/2026: one fade for last season, the leaderboard's (update_advanced_analytics.prior_weight; KenPom's ratings and
# FanMatch share one formula): 2026-27 KenPom's calendar schedule (5 games, fading daily from the Monday after opening
# week to zero on January 23), earlier seasons' backtests the games-played decay. It replaced a fixed 3 games.


def _adj_prior_weight(n_games: int, day=None, season=None) -> float:
    """Last season's weight in games: the leaderboard's prior_weight (KenPom's calendar schedule for 2026-27 when a
    season is given, else after n of this season's games)."""
    try:
        from update_advanced_analytics import prior_weight
        return prior_weight(n_games, day, season or "")
    except Exception:
        return 8.0 * math.exp(-n_games / 10.0)


def _adj_solve(rows: dict, teams, prior: dict, lg_o: float, lg_t: float, iters: int = 25, day=None, season=None):
    """rows: team -> [(opponent, ortg, drtg, possessions)] home-neutralized. -> ({team: (O, D, T)}).
    day / season: the morning the ratings are for, so last season weighs what update_advanced_analytics.prior_weight
    gives (KenPom's calendar schedule for 2026-27; without a season, the games-played decay)."""
    O = {t: prior.get(t, (lg_o, lg_o, lg_t))[0] for t in teams}
    D = {t: prior.get(t, (lg_o, lg_o, lg_t))[1] for t in teams}
    T = {t: prior.get(t, (lg_o, lg_o, lg_t))[2] for t in teams}
    for _ in range(iters):
        nO, nD, nT = {}, {}, {}
        for t in teams:
            po, pd, pt = prior.get(t, (lg_o, lg_o, lg_t))
            w = _adj_prior_weight(len(rows.get(t, ())), day, season)   # last season fades out as the leaderboard's does
            so, sd, st, n = w * po, w * pd, w * pt, w
            for o, ortg, drtg, poss in rows.get(t, ()):
                so += ortg * lg_o / D[o]
                sd += drtg * lg_o / O[o]
                st += poss * lg_t / T[o]
                n += 1
            nO[t], nD[t], nT[t] = so / n, sd / n, st / n
        O, D, T = nO, nD, nT
    return {t: (O[t], D[t], T[t]) for t in teams}


def _adj_rows(games: list):
    """Each game's home-neutralized lines for both teams, in date order: [(date, a, b, a's line, b's line)]."""
    out = []
    for g in games:
        a, b, home = g["team"], g["opponent"], g.get("home_team")
        ha = 1 + ADJ_HCA if home == a else 1 - ADJ_HCA if home == b else 1
        out.append((g["date_obj"], a, b, (b, g["team_ortg"] / ha, g["team_drtg"] * ha, g["possessions"]),
                    (a, g["opp_ortg"] * ha, g["opp_drtg"] / ha, g["possessions"])))
    return out


def _adj_league(games: list):
    lg_o = sum(g["team_ortg"] + g["opp_ortg"] for g in games) / (2 * len(games))
    return lg_o, sum(g["possessions"] for g in games) / len(games)


def _adj_prior(prior_stats_dir) -> dict:
    """Last season's final opponent-adjusted ratings, regressed toward average: {team: (O, D, T)}."""
    if prior_stats_dir is None or not Path(prior_stats_dir).exists():
        return {}
    by_team, names = _sl_load_games(Path(prior_stats_dir))
    games = _sl_dedupe(by_team, names, True)
    if not games:
        return {}
    lg_o, lg_t = _adj_league(games)
    rows = {}
    for _, a, b, la, lb in _adj_rows(games):
        rows.setdefault(a, []).append(la)
        rows.setdefault(b, []).append(lb)
    end = _adj_solve(rows, names, {}, lg_o, lg_t)
    return {t: (o * (1 - ADJ_REGRESS) + lg_o * ADJ_REGRESS, d * (1 - ADJ_REGRESS) + lg_o * ADJ_REGRESS, tp)
            for t, (o, d, tp) in end.items()}


def _sl_adjusted_pregame(games: list, teams: set, prior: dict) -> list:
    """Per game (games in date order): (a's pregame net, b's pregame net, a's expected margin in points incl. home)."""
    if not games:
        return []
    lg_o, lg_t = _adj_league(games)
    lines = _adj_rows(games)
    rows, out, i, cur, rat = {}, [], 0, None, None
    for g in games:
        d = g["date_obj"]
        if d != cur:
            while i < len(lines) and lines[i][0] < d:
                _, a, b, la, lb = lines[i]
                rows.setdefault(a, []).append(la)
                rows.setdefault(b, []).append(lb)
                i += 1
            rat, cur = _adj_solve(rows, teams, prior, lg_o, lg_t, day=d, season="2026-27"), d
        a, b, home = g["team"], g["opponent"], g.get("home_team")
        ha = 1 + ADJ_HCA if home == a else 1 - ADJ_HCA if home == b else 1
        (oa, da, ta), (ob, db, tb) = rat[a], rat[b]
        margin = (oa * db / lg_o * ha - ob * da / lg_o / ha) * (ta * tb / lg_t) / 100.0
        out.append((oa - da, ob - db, margin))
    return out


def ratings_archive(teams: list, dates: list, stats_dir=None, prior_dir=None) -> dict:
    """FanMatch's Ratings archive (KenPom's): each date's morning ratings next to the current ones.
    The morning of D is what the leaderboard showed then: the latest daily_ranks save before D (rank_history; net and,
    from 11/17/2026 on, ORtg / DRtg / AdjT as saved). A team whose game came in after that save (rank_history's
    "recomputed") takes the as-of-date rating below instead, so a day changes only when a game before it comes in late.
    For a day saved without ORtg / DRtg they're estimated: FanMatch's as-of-date adjustment (_adj_solve, games before D)
    measured back from today's leaderboard, then shifted half each way so ORtg - DRtg = that day's saved net. AdjT
    (opponent-adjusted tempo) is the adjustment's as of D when not saved. The current column is the leaderboard.
    -> {"teams": [...], "cur": [[ORtg, DRtg, AdjT]], "days": {date: [[ORtg, DRtg, AdjT]]}, "_tempo_now": {team: AdjT}}."""
    try:
        import rank_history as _rh
        stats_dir = stats_dir or STATS_DIR
        prior = _adj_prior(prior_dir or STATS_DIR_2025)
        by_team, names = _sl_load_games(stats_dir)
        games = _sl_dedupe(by_team, names, True)
        lb = {t["team"]: t for t in teams if t.get("team") and (t.get("ortg") or 0) > 0}
        order = sorted(lb)
        if not games or not order:
            return {}
        lg_o, lg_t = _adj_league(games)
        lines = _adj_rows(games)
        everyone = set(names) | set(order)
        def solve(day):   # as of the morning of day: the games before it
            rows = {}
            for d, a, b, la, lb_ in lines:
                if day is None or d < day:
                    rows.setdefault(a, []).append(la)
                    rows.setdefault(b, []).append(lb_)
            return _adj_solve(rows, everyone, prior, lg_o, lg_t, day=day, season="2026-27")
        now = solve(None)
        path = _rh.DIR / "2026-27.json"
        hist = json.loads(path.read_text()) if path.exists() else {}
        saved = sorted((k for k in hist if k != "preseason"), key=_rh._key)
        cur = [[round(lb[t]["ortg"], 1), round(lb[t]["drtg"], 1), round(now[t][2], 1) if t in now else 0] for t in order]
        days = {}
        for ds in sorted(set(dates), key=_sl_date_sort_key):
            day = _sl_parse_date(ds)
            if not day:
                continue
            before = [k for k in saved if _rh._key(k) < _rh._key(ds)]
            snap = hist[before[-1]] if before else {}
            net, so, sd, st = (snap.get(k, {}) for k in ("net", "o", "d", "t"))
            # teams with a game that came in after this save (rank_history "recomputed"): their saved numbers are stale,
            # so they take the as-of-date rating (the adjustment's) for that morning
            late = {t for rc in snap.get("recomputed", []) for t in rc.get("late_games_for", [])}
            r = solve(day)
            row = []
            for t in order:
                if t not in r or t not in now:
                    row.append(None)
                    continue
                o = lb[t]["ortg"] - (now[t][0] - r[t][0])
                d = lb[t]["drtg"] - (now[t][1] - r[t][1])
                if t in late:
                    pass
                elif t in so and t in sd:
                    o, d = so[t], sd[t]
                elif t in net:   # match the leaderboard's net that night
                    gap = net[t] - (o - d)
                    o, d = o + gap / 2, d - gap / 2
                row.append([round(o, 1), round(d, 1), round(st.get(t, r[t][2]), 1)])
            days[ds] = row
        return {"teams": order, "cur": cur, "days": days,
                "_tempo_now": {t: round(now[t][2], 1) for t in order if t in now}}
    except Exception as e:
        print(f"  ratings archive skipped: {e}")
        return {}


def _sl_enrich(games: list, teams: set, hca: float, wps: float, priors: dict = None, adjusted: list = None) -> list:
    """adjusted (_sl_adjusted_pregame, 2026-27 on): the pregame nets, expected margin and win probability come from
    it instead of the running ratings."""
    priors = priors or {}
    ratings = {t: _RunningRating(prior_net=priors.get(t, 0.0)) for t in teams}
    enriched = []
    for g in games:
        a, b = g["team"], g["opponent"]
        pre_a, pre_b = ratings[a].net, ratings[b].net
        hca_a = hca if g.get("home_team") == a else (-hca if g.get("home_team") == b else 0.0)
        pred_a = (pre_a - pre_b) + hca_a
        wp_a = _sl_logistic(pred_a / max(wps, 1e-6))
        if adjusted:
            pre_a, pre_b, pred_a = adjusted[len(enriched)]
            wp_a = 0.5 * (1.0 + math.erf(pred_a / ADJ_SIGMA / math.sqrt(2.0)))
        games_a, games_b = ratings[a].games, ratings[b].games
        winner, loser = g["winner"], g["loser"]
        w_pre = pre_a if winner == a else pre_b
        l_pre = pre_b if winner == a else pre_a
        w_games = games_a if winner == a else games_b
        l_games = games_b if winner == a else games_a
        w_wp = wp_a if winner == a else (1.0 - wp_a)
        margin, w_net, ots = g["margin"], g["winner_game_net"], g["overtimes"]
        pre_gap = w_pre - l_pre
        closeness = 1.0 - abs(wp_a - 0.5) * 2.0
        enriched.append({
            "date": g["date"], "winner": winner, "loser": loser,
            "score": f"{g['winner_score']}-{g['loser_score']}",
            "margin": margin, "minutes": g["minutes"], "overtimes": ots,
            "possessions": round(g["possessions"], 1),
            "winner_ortg": round(g["winner_ortg"], 1), "winner_drtg": round(g["winner_drtg"], 1),
            "winner_game_net": round(w_net, 1),
            "pregame_winner_net": round(w_pre, 1), "pregame_loser_net": round(l_pre, 1),
            "pregame_winner_games": w_games, "pregame_loser_games": l_games,
            "pregame_gap": round(pre_gap, 1), "underdog_gap": round(max(0.0, l_pre - w_pre), 1),
            "pregame_model_margin_a": round(pred_a, 2), "pregame_model_wp_winner": round(w_wp, 3),
            **({"pregame_margin_w": round(pred_a if winner == a else -pred_a, 2)} if adjusted else {}),
            "home_team": g.get("home_team"),
            **({"forfeit": True} if g.get("forfeit") else {}),
            "dominance_score": round(margin * (1.0 + math.tanh(l_pre / 20.0)) * 0.50 + w_net * 0.25, 2),
            "upset_score": round(100.0 * (1.0 - w_wp) + 0.20 * margin, 2),
            "tension_score": round(100.0 / (1.0 + abs(w_net)) + 40.0 / (1.0 + margin) + 12.0 * ots, 2),
            "bust_score": round(1.8 * margin * (1.0 + closeness) / (1.0 + abs(pred_a)), 2),
            "fanmatch_score": round(100.0 * closeness, 2),
        })
        ratings[a].update(g["team_ortg"], g["team_drtg"])
        ratings[b].update(g["opp_ortg"], g["opp_drtg"])
    return enriched


GAME_SIGMA = 11.5   # the final margin's spread between equal teams over a full 40:00 (the in-game win probability)


def _sl_wp(lead: float, left: float) -> float:
    """Win probability of the team up `lead` with `left` seconds to play, the teams assumed equal (KenPom's game
    attributes): the rest of the game is a coin flip with spread GAME_SIGMA * sqrt(left / 2400)."""
    if left <= 0:
        return 1.0 if lead > 0 else 0.0 if lead < 0 else 0.5
    return 0.5 * (1.0 + math.erf(lead / (GAME_SIGMA * math.sqrt(left / 2400.0)) / math.sqrt(2.0)))


def _sl_game_flow(stats_dir: Path) -> dict:
    """KenPom's game attributes for each game with play-by-play, from the winner's side, the teams assumed equal:
    {(M/D/YYYY, frozenset(box-norm teams)): {excitement (the win probability's total movement), tension (100 x how
    close it stayed to 50%, time-weighted), dominance_pbp (the winner's time-weighted average lead = its expected
    margin), min_wp (the winner's lowest, %), max_deficit, max_lead, window (largest lead + largest deficit),
    lead_changes, ties}}. Sampled every 10 seconds and at every score."""
    out = {}
    pdir = Path(str(stats_dir).replace(" Team Statistics", " Play by Play"))
    for f in sorted(pdir.glob("*.json")) if pdir.exists() else []:
        try:
            pj = _pbp_fix(json.load(open(f)))
        except Exception:
            continue
        plays = pj.get("plays") or []
        if not plays or plays[-1][5] == plays[-1][6]:
            continue
        sign = 1 if plays[-1][5] > plays[-1][6] else -1   # the winner's side: visitor +1, home -1
        events, ends = [], {}   # (elapsed seconds, winner's lead) at each score; each period's end
        for per, clock, _team, _pl, _act, v, h in plays:
            try:
                mm, ss = (int(x) for x in clock.split(":"))
            except ValueError:
                continue
            start, length = ((per - 1) * 1200, 1200) if per <= 2 else (2400 + (per - 3) * 300, 300)
            ends[per] = start + length
            t = start + length - (mm * 60 + ss)
            m = sign * (v - h)
            if not events or m != events[-1][1]:
                events.append((t, m))
        if not ends:
            continue
        total = max(ends.values())
        regs = sorted(ends.values())
        times = sorted(set(range(0, total + 1, 10)) | {t for t, _ in events})
        wps, leads, i, m = [], [], 0, 0
        for t in times:
            while i < len(events) and events[i][0] <= t:
                m = events[i][1]; i += 1
            end = 2400 if t < 2400 else next(e for e in regs if e >= t)   # regulation, or this overtime's end
            wps.append(_sl_wp(m, end - t)); leads.append(m)
        wps[-1] = 1.0
        dt = [times[k + 1] - times[k] for k in range(len(times) - 1)]
        span = sum(dt) or 1
        margins = [m for _, m in events]
        lc = ties = 0
        prev = 0
        for m in margins:
            s_ = (m > 0) - (m < 0)
            if s_ == 0:
                ties += 1
            elif prev and s_ != prev:
                lc += 1
            if s_:
                prev = s_
        mx_lead, mx_def = max([0] + margins), max([0] + [-m for m in margins])
        key = (f"{int(f.name[4:6])}/{int(f.name[6:8])}/{f.name[:4]}", frozenset(_pbp_norm(x) for x in (pj.get("visitor"), pj.get("home"))))
        out[key] = {
            "excitement": round(sum(abs(wps[k + 1] - wps[k]) for k in range(len(wps) - 1)), 2),
            "tension": round(100.0 * sum((1.0 - 2.0 * abs(wps[k] - 0.5)) * dt[k] for k in range(len(dt))) / span, 1),
            "dominance_pbp": round(sum(leads[k] * dt[k] for k in range(len(dt))) / span, 1),
            "min_wp": round(100.0 * min(wps), 1),
            "max_deficit": mx_def, "max_lead": mx_lead, "window": mx_lead + mx_def,
            "lead_changes": lc, "ties": ties,
        }
    return out


def _sl_top_n(rows: list, key: str, n: int, predicate=None) -> list:
    sel = rows if predicate is None else [r for r in rows if predicate(r)]
    return sorted(sel, key=lambda r: r[key], reverse=True)[:n]


LOTN_CUT = 26    # Lines o' the night: Hollinger game score for lines #3 and #4 (the night's top two always show)
LOTN_CUT_5 = 28  # ... and for #5 on


def _sl_load_line_of_night(sched_dir: Path, game_dates: set, mvps: dict = None, lotn2: dict = None) -> dict:
    """Find the best individual performance (Hollinger game score) per date. mvps, if given, is filled with each
    game's best per team: {(date, frozenset of the two _box_norm names)): {_box_norm(team): rec}} (FanMatch's MVP)."""
    import re
    lotn: dict = {}
    if not sched_dir.exists():
        return lotn

    def parse_split(s):
        parts = str(s).split('-')
        if len(parts) == 2:
            try:
                return int(parts[0]), int(parts[1])
            except Exception:
                pass
        return 0, 0

    seen_files: set = set()
    for conf_dir in sorted(sched_dir.iterdir()):
        if not conf_dir.is_dir():
            continue
        for team_dir in sorted(conf_dir.iterdir()):
            if not team_dir.is_dir():
                continue
            for game_dir in sorted(team_dir.iterdir()):
                if not game_dir.is_dir():
                    continue
                for json_file in game_dir.glob('*.json'):
                    canon = str(json_file.resolve())
                    if canon in seen_files:
                        continue
                    seen_files.add(canon)
                    try:
                        data = json.load(open(json_file))
                        date_str = data.get('date', '')
                        if not date_str or date_str not in game_dates:
                            continue
                        gk = (date_str, frozenset(_box_norm(t) for t in data.get('teams', {})))
                        # Lines o' the night are CCCAA players only: each box copy sits in a member team's folder, and
                        # only that team's side counts from it (the opponent's comes from its own folder, if it is a
                        # member). 12/1: New Mexico Military Institute's J Pinto showed up on FanMatch.
                        import difflib
                        sides = list(data.get('teams', {}))
                        own = max(sides, key=lambda t: difflib.SequenceMatcher(
                            None, _box_norm(t), _box_norm(team_dir.name)).ratio()) if sides else None
                        for team_name, players in data.get('teams', {}).items():
                            for p in players:
                                name_raw = p.get('name', '')
                                if name_raw.upper().startswith('TM '):
                                    continue
                                stats = p.get('stats', {})
                                try:
                                    pts  = int(stats.get('PTS', 0) or 0)
                                    oreb = int(stats.get('OREB', 0) or 0)
                                    dreb = int(stats.get('DREB', 0) or 0)
                                    reb  = int(stats.get('REB', 0) or 0)
                                    ast  = int(stats.get('AST', 0) or 0)
                                    stl  = int(stats.get('STL', 0) or 0)
                                    blk  = int(stats.get('BLK', 0) or 0)
                                    to_  = int(stats.get('TO', 0) or 0)
                                    pf   = int(stats.get('PF', 0) or 0)
                                except (ValueError, TypeError):
                                    continue
                                fgm, fga = parse_split(stats.get('FGM-A', '0-0'))
                                tpm, tpa = parse_split(stats.get('3PM-A', '0-0'))
                                ftm, fta = parse_split(stats.get('FTM-A', '0-0'))
                                twom = fgm - tpm
                                twoa = fga - tpa
                                # Hollinger game score
                                gs = (pts + 0.4 * fgm - 0.7 * fga - 0.4 * (fta - ftm)
                                      + 0.7 * oreb + 0.3 * dreb + stl
                                      + 0.7 * ast + 0.7 * blk - 0.4 * pf - to_)
                                if gs < 0:
                                    continue
                                name_clean = re.sub(r'^#\S+\s+', '', name_raw).strip()
                                rec = {
                                    'name': name_clean, 'team': team_name,
                                    'pts': pts, 'reb': reb, 'ast': ast,
                                    'stl': stl, 'blk': blk, 'to': to_,
                                    'fgm': fgm, 'fga': fga,
                                    'tpm': tpm, 'tpa': tpa,
                                    'ftm': ftm, 'fta': fta,
                                    'twom': twom, 'twoa': twoa,
                                    'game_score': round(gs, 1),
                                }
                                if team_name == own and (date_str not in lotn or gs > lotn[date_str]['game_score']):
                                    lotn[date_str] = rec
                                if lotn2 is not None and team_name == own:   # the night's top lines, one per player (box copies repeat him)
                                    day = lotn2.setdefault(date_str, {})
                                    pk = (name_clean, team_name)
                                    if pk not in day or gs > day[pk]['game_score']:
                                        day[pk] = rec
                                if mvps is not None:
                                    best = mvps.setdefault(gk, {})
                                    tk = _box_norm(team_name)
                                    if tk not in best or gs > best[tk]['game_score']:
                                        best[tk] = rec
                    except Exception:
                        pass
    return lotn


# FanMatch projects an upcoming game only once both teams have this many games of the season (before that the
# ratings are mostly last season's); fewer, and the game is listed without a projection.
MIN_PROJ_GAMES = 5


_MONTHS = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


from assemble_schedules import neutral_host   # the neutral-site host from a schedule note (shared with the stats)


def _event_name(notes):
    """The tournament's name from a schedule note ("Gene Victor Memorial Classic (Sat: ...) @ Mt. San Antonio College")."""
    n = str(notes or "")
    before, _, after = n.partition("@")
    name = re.sub(r"\(.*?\)", "", before if before.strip() else after).strip(" .-:")
    return re.sub(r"\s+", " ", name)


def load_season_schedules(season="2026-27"):
    """Every team's whole season schedule from the typed-in schedule.json files ("<season> Schedule Screenshots"):
    {team: [[M/D/YYYY, opponent as listed, canonical opponent or None, Home/Away/Neutral, conference 0/1, time,
    notes, neutral-site host or None, tournament name], ...]}, scrimmages left out. The team page lists it, played games taking their results from game_ratings."""
    from assemble_schedules import canon, is_scrimmage
    y0 = int(season[:4])
    out = {}
    for f in sorted(Path(f"{season} Schedule Screenshots").glob("*/*/schedule.json")):
        rows = []
        for g in json.load(open(f)).get("games", []):
            mon, _, day = str(g.get("date", "")).partition(" ")
            if mon not in _MONTHS or not day.isdigit() or is_scrimmage(g["date"]):
                continue
            m = _MONTHS[mon]
            ha = g.get("home_away")
            rows.append([f"{m}/{int(day)}/{y0 if m >= 7 else y0 + 1}", g.get("opponent") or "", canon(g.get("opponent")),
                         "Home" if ha == "home" else "Away" if ha == "away" else "Neutral",
                         1 if g.get("is_conference") else 0, g.get("time") or "", g.get("notes") or "",
                         neutral_host(g.get("notes")) if ha == "neutral" else None, _event_name(g.get("notes"))])
        if rows:
            out[f.parent.name] = rows
    _fill_bracket_tbas(season, out)
    return out


def _fill_bracket_tbas(season, sched):
    """A tournament TBA row the bracket (brackets.json) has decided by now takes its opponent and tip time, as FanMatch
    and the tracker show them (12/5/2026: LA Trade Tech's and Moorpark's Grossmont semifinal showed TBA on the team
    pages). Results come from the season's game logs."""
    try:
        import brackets as _brk
        from assemble_schedules import canon
    except Exception:
        return
    results = {}
    for gl in Path(f"{season} Team Statistics").glob("*/*/game_log.json"):
        try:
            d = json.load(open(gl))
        except (OSError, ValueError):
            continue
        tm = gl.parent.name
        for g in (d if isinstance(d, list) else d.get("games", [])):
            opp = canon(g.get("opponent")) or g.get("opponent")
            ts, os_ = g.get("team_score"), g.get("opponent_score")
            if g.get("date") and opp and isinstance(ts, (int, float)) and isinstance(os_, (int, float)) and ts != os_:
                results[(g["date"], frozenset((tm, opp)))] = tm if ts > os_ else opp
    for t in _brk.load(season).values():
        sides, _, _ = _brk._resolve(t, results)
        for gm in t["games"]:
            a_, b_ = sides[gm["id"]]
            if not a_ or not b_:
                continue
            for team, opp in ((a_, b_), (b_, a_)):
                row = next((r for r in sched.get(team, []) if r[0] == gm["date"] and not r[2]
                            and str(r[1]).strip().upper() in ("TBA", "TBD")), None)
                if row:
                    row[1], row[2] = opp, opp
                    row[5] = row[5] or gm["time"]


def _sl_upcoming(stats_dir: Path, rows: list, hca_points: float, wp_scale: float) -> list:
    """FanMatch for games not played yet: every scheduled in-system game (the typed-in schedules,
    build_master_schedule.py) without a result, with a projected score and win probability from the
    teams' current ratings (preseason = last season's, fading as games come in). Same win-probability
    scale and home edge as the played games' pregame model (_sl_enrich)."""
    m = re.search(r"(\d{4}-\d{2})", str(stats_dir))
    if not m or not Path(f"{m.group(1)} Schedule Screenshots").exists():
        return []
    season = m.group(1)
    try:
        import build_master_schedule as _bms
        _, sched, _ = _bms.build(season, "Moorpark")
    except Exception as err:
        print(f"  FanMatch upcoming skipped: {err}")
        return []
    ratings = {}
    for f in Path(stats_dir).glob("*/*/advanced_analytics.json"):
        t = json.load(open(f)).get("team", {})
        if t.get("ortg") and t.get("drtg"):
            ratings[f.parent.name] = t
    if not ratings:
        return []
    lg_o = sum(t["ortg"] for t in ratings.values()) / len(ratings)
    tempos = [t.get("tempo") or t.get("possessions") for t in ratings.values()]
    tempos = [x for x in tempos if x]
    lg_t = sum(tempos) / len(tempos) if tempos else 72.0
    played = {(r["date"], frozenset((r["winner"], r["loser"]))) for r in rows}
    out = []
    for g in sched:
        a, h = g["away"], g["home"]
        if a not in ratings or h not in ratings:
            continue
        y, mo, d = g["date"].split("-")
        ds = f"{int(mo)}/{int(d)}/{y}"
        if (ds, frozenset((a, h))) in played:
            continue
        ra, rh = ratings[a], ratings[h]
        home = h if g["site"] == "home" else None
        if min(len(ra.get("game_ratings") or []), len(rh.get("game_ratings") or [])) < MIN_PROJ_GAMES:
            out.append({
                "date": ds, "upcoming": True, "projected": False, "winner": a, "loser": h, "score": "",
                "margin": None, "overtimes": 0, "home_team": home, "time": g.get("time", ""),
                "conference": bool(g.get("conference")),
                "pregame_winner_net": None, "pregame_loser_net": None, "pregame_model_wp_winner": None,
                "fanmatch_score": None, "upset_score": None, "dominance_score": None, "tension_score": None,
            })
            continue
        edge = hca_points if home else 0.0
        net_a, net_h = ra["ortg"] - ra["drtg"], rh["ortg"] - rh["drtg"]
        wp_h = _sl_logistic((net_h - net_a + edge) / max(wp_scale, 1e-6))
        tempo = (ra.get("tempo") or lg_t) * (rh.get("tempo") or lg_t) / lg_t
        pts_h = (rh["ortg"] + ra["drtg"] - lg_o + edge / 2) * tempo / 100
        pts_a = (ra["ortg"] + rh["drtg"] - lg_o - edge / 2) * tempo / 100
        if wp_h >= 0.5:
            fav, dog, wp, pf, pd, nf, nd = h, a, wp_h, pts_h, pts_a, net_h, net_a
        else:
            fav, dog, wp, pf, pd, nf, nd = a, h, 1 - wp_h, pts_a, pts_h, net_a, net_h
        pf, pd = round(pf), round(pd)
        if pf <= pd:
            pf = pd + 1
        out.append({
            "date": ds, "upcoming": True, "projected": True, "winner": fav, "loser": dog, "score": f"{pf}-{pd}",
            "margin": None, "overtimes": 0, "home_team": home, "time": g.get("time", ""),
            "conference": bool(g.get("conference")),
            "pregame_winner_net": round(nf, 1), "pregame_loser_net": round(nd, 1),
            "pregame_model_wp_winner": round(wp, 3),
            "fanmatch_score": round(100.0 * (1.0 - abs(wp - 0.5) * 2.0), 2),
            "upset_score": None, "dominance_score": None, "tension_score": None,
        })
    # Later bracket rounds (brackets.json): one row per game, linked to the games feeding it; then the other TBA
    # games (tournaments without a bracket entered): one row per game, the TBA teams at a site paired up.
    import brackets as _brk
    results = {(r["date"], frozenset((r["winner"], r["loser"]))): r["winner"] for r in rows}
    existing = {(g["date"], frozenset((g["winner"], g["loser"]))) for g in out} | set(results)
    brows, covered = _brk.fanmatch(season, results, existing)
    blank = {"upcoming": True, "projected": False, "score": "", "margin": None, "overtimes": 0, "conference": False,
             "pregame_winner_net": None, "pregame_loser_net": None, "pregame_model_wp_winner": None,
             "fanmatch_score": None, "upset_score": None, "dominance_score": None, "tension_score": None}
    out += [dict(blank, **b, tba=True) for b in brows if not b["result"]]
    sites = {}
    played_on = {(t, r["date"]) for r in rows for t in (r["winner"], r["loser"])}   # a TBA game once it's played
    for team, rs in load_season_schedules(season).items():
        for date, opp, copp, loc, conf, time, notes, host, _ev in rs:
            if copp or str(opp).strip().upper() not in ("TBA", "TBD") or (team, date) in covered or (team, date) in played_on:
                continue
            site = team if loc == "Home" else host if loc == "Neutral" and host else None
            sites.setdefault((date, site or team), []).append((team, loc == "Home"))
    for (date, site), ts in sites.items():
        if len(ts) == 1:
            team, home = ts[0]
            out.append(dict(blank, date=date, time="", tba=True, winner="TBA" if home else team, loser=team if home else "TBA",
                            home_team=team if home else None, host=None if home or site == team else site))
        else:
            for _ in range((len(ts) + 1) // 2):
                out.append(dict(blank, date=date, time="", tba=True, winner="TBA", loser="TBA", home_team=None,
                                host=site, slot=True))
    return out


def _sl_time_key(t):
    """Minutes after midnight for "5:00 PM"; no time sorts last."""
    m = re.match(r"\s*(\d{1,2}):(\d{2})\s*([AP]M)", str(t or ""), re.I)
    if not m:
        return 24 * 60
    h = int(m.group(1)) % 12 + (12 if m.group(3).upper() == "PM" else 0)
    return h * 60 + int(m.group(2))


def _with_hosts(stats_dir: Path, games: list) -> list:
    """Neutral-site games get "host": the host school from the season's typed-in schedules (none before 2026-27)."""
    m = re.search(r"(\d{4}-\d{2})", str(stats_dir))
    if not m or not Path(f"{m.group(1)} Schedule Screenshots").exists():
        return games
    hosts = {}
    for team, rs in load_season_schedules(m.group(1)).items():
        for r in rs:
            if r[3] == "Neutral" and r[7] and r[2]:
                hosts.setdefault((r[0], frozenset((team, r[2]))), r[7])
    for g in games:
        if not g.get("home_team"):
            h = hosts.get((g["date"], frozenset((g["winner"], g["loser"]))))
            if h:
                g["host"] = h
    return games


def build_storylines(stats_dir: Path, top: int = 100, exclude_zero_scores: bool = True,
                     hca_points: float = 3.0, wp_scale: float = 10.0,
                     prior_stats_dir: Path = None, pbp: bool = False) -> dict:
    """pbp: the current season (2026-27 on): the play-by-play attributes, and upsets from game one (both teams rated
    from last season)."""
    by_team, team_names = _sl_load_games(stats_dir)
    games = _sl_dedupe(by_team, team_names, exclude_zero_scores)
    priors = _sl_load_priors(prior_stats_dir) if prior_stats_dir is not None else {}
    adjusted = _sl_adjusted_pregame(games, team_names, _adj_prior(prior_stats_dir)) if pbp else None
    rows = _sl_enrich(games, team_names, hca_points, wp_scale, priors, adjusted)
    # 2026-27 on (play_by_play): KenPom's play-by-play game attributes. Past seasons have no play-by-play and keep
    # their lists as they were.
    flow = _sl_game_flow(stats_dir) if pbp else {}
    for r in rows:
        fl = flow.get((r["date"], frozenset(_box_norm(x) for x in (r["winner"], r["loser"]))))
        if fl:
            r.update(fl)
    # A forfeit (ccc_config.FORFEITS) is on FanMatch with its 2-0 result, but not in the ranked lists: the result
    # wasn't decided on the court (a forfeit "upset", or the court game's flow credited to the forfeit winner)
    ranked = [r for r in rows if not r.get("forfeit")]
    for r in rows:
        if r.get("forfeit"):
            r.update(upset_score=None, bust_score=None)
    pbp_rows = [r for r in ranked if "excitement" in r]
    game_dates = {r["date"] for r in rows}
    sched_dir = Path(str(stats_dir).replace(" Team Statistics", " Teams Schedules"))
    mvps: dict = {}
    by_day: dict = {}
    lines_of_night = _sl_load_line_of_night(sched_dir, game_dates, mvps, by_day)
    # KenPom's Lines o' the night after #1: always the night's #2, then #3-4 at LOTN_CUT game score or more and #5 on at
    # LOTN_CUT_5. 2023-24 to 2026-27 (313 nights): 2 lines 68%, 3-4 28%, 5+ 4%
    lines_of_night_2 = {}
    for d, day in by_day.items():
        best = sorted(day.values(), key=lambda x: -x["game_score"])
        more = [x for i, x in enumerate(best[1:], 1) if i == 1 or x["game_score"] >= (LOTN_CUT if i < 4 else LOTN_CUT_5)]
        if more:
            lines_of_night_2[d] = more
    # FanMatch's game MVP (KenPom's): the best Hollinger game score on the winning team (any player if the winner's
    # box isn't found); none for a forfeit
    for r in rows:
        best = mvps.get((r["date"], frozenset(_box_norm(x) for x in (r["winner"], r["loser"]))))
        if best and not r.get("forfeit"):
            m = best.get(_box_norm(r["winner"])) or max(best.values(), key=lambda x: x["game_score"])
            r["mvp"] = {k: m[k] for k in ("name", "team", "pts", "reb", "ast", "stl", "blk", "game_score")}
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "stats_dir": str(stats_dir),
        "games_in_system": len(rows),
        "dominant_wins":  _sl_top_n(ranked, "dominance_score", top),
        "upsets":         _sl_top_n(ranked, "upset_score", top, predicate=lambda r: r["underdog_gap"] > 0 and (
                              r["pregame_winner_games"] >= 5 and r["pregame_loser_games"] >= 5
                              or pbp and r["winner"] in priors and r["loser"] in priors)),
        "tension_games":  _sl_top_n(ranked, "tension_score", top),
        "pbp_games":      len(pbp_rows),
        "pbp_excitement": _sl_top_n(pbp_rows, "excitement", top),
        "pbp_tension":    _sl_top_n(pbp_rows, "tension", top),
        "pbp_dominance":  _sl_top_n(pbp_rows, "dominance_pbp", top),
        "pbp_min_wp":     sorted(pbp_rows, key=lambda r: r["min_wp"])[:top],
        "pbp_max_deficit": _sl_top_n(pbp_rows, "max_deficit", top),
        "pbp_window":     sorted(pbp_rows, key=lambda r: (r["window"], -r["lead_changes"]))[:top],
        "bust_games":     _sl_top_n(ranked, "bust_score", top),
        "fanmatch_games": sorted(_with_hosts(stats_dir, rows + _sl_upcoming(stats_dir, rows, hca_points, wp_scale)),
                                 key=lambda r: (_sl_date_sort_key(r["date"]), -(r["fanmatch_score"] if r["fanmatch_score"] is not None else -1),
                                                _sl_time_key(r.get("time")), bool(r.get("tba")))),
        "lines_of_night": lines_of_night,
        "lines_of_night_2": lines_of_night_2,
        "pbp_ranks":      _sl_pbp_ranks(pbp_rows),
    }


def _sl_pbp_ranks(pbp_rows: list) -> dict:
    """Every play-by-play game's KenPom attributes with its rank among the season's games, for the box score's
    win-probability chart: {_box_game_key: [min_wp, rank, excitement, rank, dominance, rank, tension, rank]} (Min WP
    lowest = #1, the others highest = #1). The count is len(pbp_rows) (pbp_games)."""
    out: dict = {}
    for key, asc in (("min_wp", True), ("excitement", False), ("dominance_pbp", False), ("tension", False)):
        order = sorted((r for r in pbp_rows if r.get(key) is not None), key=lambda r: r[key], reverse=not asc)
        for i, r in enumerate(order, 1):
            k = _box_game_key(r["date"], r["winner"], r["loser"])
            out.setdefault(k, {})[key] = (r[key], i)
    return {k: [x for key in ("min_wp", "excitement", "dominance_pbp", "tension") for x in v.get(key, (None, None))]
            for k, v in out.items()}

# ---------------------------------------------------------------------------

# The published leaderboard: the site root (GitHub Pages serves ../index.html, with season_data/ and team_logos/ beside it)
OUTPUT = Path("../index.html")
_CACHE_DIR = Path("internal_data/cache/leaderboard")
# Past seasons' datasets are cached (scrape.py builds with --cache). Bump this whenever a loader adds or changes a field
# the build reads, so every PC rebuilds its cache once instead of reusing files without it. v2: past-season player
# files cached before the qualified flag ("q") and positions ("pos") existed kept every past season out of Similar
# Players (only 2026-27 players matched, even on the 2024-25 pages).
_CACHE_V = 4   # v4 (12/11/2026): BPR fields on player rows; v3 v3 (12/2/2026): 2016-17 added, 2017-18 re-rated with it as its prior
STATS_DIR = Path("2026-27 Team Statistics")
STATS_DIR_2025 = Path("2025-26 Team Statistics")
STATS_DIR_2024 = Path("2024-25 Team Statistics")
STATS_DIR_2023 = Path("2023-24 Team Statistics")
STATS_DIR_2022 = Path("2022-23 Team Statistics")
STATS_DIR_2021 = Path("2021-22 Team Statistics")
STATS_DIR_2019 = Path("2019-20 Team Statistics")
STATS_DIR_1819 = Path("2018-19 Team Statistics")
STATS_DIR_1718 = Path("2017-18 Team Statistics")
STATS_DIR_1617 = Path("2016-17 Team Statistics")   # 12/2/2026: built from the scraped pages (build_old_season_folders.py)

# ---------------------------------------------------------------------------
# Coaches lookup: coaches.json maps {team_name: {season: coach_name_or_null}}
# ---------------------------------------------------------------------------
_COACHES_PATH = Path("coaches.json")
_POSITIONS_CSV = Path("internal_data/player_positions_2025_26.csv")
_HEIGHTS_CSV = Path("internal_data/roster_heights_2025_26.csv")
_BPM_CSV = Path("internal_data/ccc_bpm_2025_26.csv")


_POS_MAP_CACHE = {}


def _load_player_positions(season="2025-26"):
    """Load a season's position classifications. Returns {(team, name): pos_class}.

    Each season has its own internal_data/player_positions_<season>.csv (the
    current season is height-adjusted; prior seasons are box-score-only from the
    same trained model). Results are cached per season.
    """
    import csv
    if season in _POS_MAP_CACHE:
        return _POS_MAP_CACHE[season]
    pos_map = {}
    csv_path = Path(f"internal_data/player_positions_{season.replace('-', '_')}.csv")
    if csv_path.exists():
        with open(csv_path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                pos_map[(row["team"].strip(), row["name"].strip())] = row["pos_class"].strip()
    _POS_MAP_CACHE[season] = pos_map
    return pos_map


def _bpm_player_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def _load_bpm_rows(season="2025-26"):
    """Load in-house strict BPM 2.0 rows for a given season.

    Each season has its own internal_data/ccc_bpm_<season>.csv (generated by
    compute_ccc_bpm.py --season <season>). Returns {} if that season's CSV is
    missing so older seasons simply show no BPM rather than erroring."""
    bpm_map = {}
    bpm_csv = Path(f"internal_data/ccc_bpm_{season.replace('-', '_')}.csv")
    if not bpm_csv.exists():
        return bpm_map
    with bpm_csv.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if str(row.get("qualifies_minutes", "")).lower() != "true":
                continue
            key = ((row.get("team") or "").strip(), _bpm_player_key(row.get("player") or ""))
            try:
                bpm_map[key] = {
                    "bpm_gp": int(float(row.get("games") or 0)),
                    "obpm": float(row.get("obpm") or 0),
                    "dbpm": float(row.get("dbpm") or 0),
                    "bpm": float(row.get("bpm") or 0),
                    "vorp": float(row.get("vorp_style") or 0),
                    "bpm_role": round(float(row["creation_role"]), 1) if row.get("creation_role") not in (None, "") else None,
                    "bpm_pos": round(float(row["position_scale"]), 1) if row.get("position_scale") not in (None, "") else None,
                }
            except ValueError:
                continue
    return bpm_map


def _load_bpr_rows(season="2025-26"):
    """CCC BPR rows (compute_bpr.py -> internal_data/ccc_bpr_<season>.csv) by (team, player key); {} without the
    file (seasons with no play-by-play stints)."""
    out = {}
    path = Path(f"internal_data/ccc_bpr_{season.replace('-', '_')}.csv")
    if not path.exists():
        return out
    num = lambda v, f=float: f(float(v)) if v not in (None, "") else None
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                out[((row.get("team") or "").strip(), _bpm_player_key(row.get("player") or ""))] = {
                    "obpr": num(row.get("obpr")), "dbpr": num(row.get("dbpr")), "bpr": num(row.get("bpr")),
                    "box_bpr": num(row.get("box_bpr")), "bpr_poss": num(row.get("off_poss"), int),
                    "bpr_aem": num(row.get("adj_eff_margin")), "bpr_pm": num(row.get("plus_minus"), int),
                }
            except ValueError:
                continue
    return out


def _parse_height_to_inches(raw: str) -> int | None:
    """Parse common roster height formats into inches."""
    s = (raw or "").lower()
    s = s.replace("ht.:", "").replace("ht:", "").replace("height", "")
    s = s.replace("″", '"').strip()
    m = re.search(r'(\d)\s*[\'’"]\s*(\d{1,2})', s)
    if not m:
        m = re.search(r"\b(\d)\s*-\s*(\d{1,2})\b", s)
    if m:
        return int(m.group(1)) * 12 + int(m.group(2))
    m = re.search(r"\b(\d{2})\b", s)
    if m:
        inches = int(m.group(1))
        if 55 <= inches <= 90:
            return inches
    return None


def _fmt_height_inches(inches: float | int | None) -> str:
    if inches is None:
        return ""
    rounded = int(round(inches))
    return f"{rounded // 12}'{rounded % 12}\""


def _height_team_key(name: str) -> str:
    s = name.lower().replace("los angeles", "la").replace("mt san", "mt. san")
    s = s.replace("men’s", "mens")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    drop = {
        "basketball", "bobcats", "cc", "chargers", "city", "college",
        "community", "dons", "falcons", "giants", "hawks", "home",
        "junior", "knights", "official", "of", "panthers", "pirate",
        "pirates", "spartan", "spartans", "the", "viking", "vikings",
    }
    return " ".join(tok for tok in s.split() if tok not in drop)


def _height_player_key(name: str) -> str:
    s = (name or "").strip().lower()
    s = re.sub(r"^#\d+\s+", "", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    parts = s.split()
    if len(parts) % 2 == 0 and parts[: len(parts) // 2] == parts[len(parts) // 2 :]:
        parts = parts[: len(parts) // 2]
    roster_pos_suffixes = {
        "g", "f", "c", "gf", "fg", "fc", "cf",
        "pg", "sg", "sf", "pf",
    }
    if len(parts) > 1 and parts[-1] in roster_pos_suffixes:
        parts = parts[:-1]
    return " ".join(parts)


def _load_position_groups(season: str = "") -> dict[tuple[str, str], str]:
    """Return {(team, player): guard|forward} from the season's box-score position CSV (2025-26 when none given)."""
    groups = {}
    path = Path(f"internal_data/player_positions_{season.replace('-', '_')}.csv") if season else _POSITIONS_CSV
    if not path.exists():
        return groups
    guard_labels = {"PG", "s-PG", "CG", "WG"}
    forward_labels = {"WF", "S-PF", "PF/C", "C"}
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            pos = (row.get("pos_class") or "").strip()
            if pos in guard_labels:
                group = "guard"
            elif pos in forward_labels:
                group = "forward"
            else:
                continue
            groups[(row.get("team", "").strip(), _height_player_key(row.get("name", "")))] = group
    return groups


def _load_position_scoring(teams: list[dict], position_groups: dict[tuple[str, str], str]) -> dict[str, dict]:
    """Return team scoring totals split into guard/forward position groups."""
    scoring: dict[str, dict] = {}
    for team in teams:
        team_name = team.get("team", "")
        conf_name = team.get("conference", "")
        if not team_name or not conf_name:
            continue
        player_path = _find_team_stats_dir(STATS_DIR, conf_name, team_name) / "player_stats.json"
        if not player_path.exists():
            continue
        try:
            pdata = json.load(open(player_path))
        except Exception:
            continue
        totals = {"guard": 0, "forward": 0, "total": 0}
        for player in pdata.get("players", []):
            pts = int(player.get("totals", {}).get("PTS", 0) or 0)
            totals["total"] += pts
            player_key = _height_player_key(player.get("name", ""))
            group = position_groups.get((team_name, player_key))
            if group in ("guard", "forward"):
                totals[group] += pts
        scoring[team_name] = totals
    return scoring


def _roster_group(pos: str, inches: int):
    """Guard / forward from a roster-page position: G, PG, SG, Guard -> guard; F, C, P, Forward, Center, Post ->
    forward; a wing (W, Wing) by height (6'4" and under guard). Combined labels use the first one."""
    p = re.split(r"[/\s,-]+", str(pos or "").strip().lower())[0] if pos else ""
    if p in ("g", "pg", "sg", "cg", "guard", "point", "combo"):
        return "guard"
    if p in ("f", "c", "p", "pf", "sf", "forward", "center", "post"):
        return "forward"
    if p in ("w", "wing"):
        return "guard" if inches <= 76 else "forward"
    return None


def load_height_data(teams: list[dict]) -> dict:
    """Load 2025-26 roster heights and rank teams by average inches."""
    canonical = {t["team"]: t for t in teams}
    canonical_by_key = {_height_team_key(name): name for name in canonical}
    # Scoring by position: the season's box-score positions, then (players without one yet) the typed-in roster's
    # listed position; 11/12 the 2025-26 positions alone left new players out (Chabot 0% / 0%).
    season = _STATS_DIR_TO_SEASON.get(str(STATS_DIR), "")
    position_groups = _load_position_groups(season) if season and season != "2025-26" else _load_position_groups()
    if season and season != "2025-26":   # returning players: last season's box-score position before the roster's label
        prev = f"{int(season[:4]) - 1}-{season[2:4]}"
        for k, g in _load_position_groups(prev).items():
            position_groups.setdefault(k, g)
    for team_name, rows in (_season_rosters.load() or {}).items():
        for r in rows:
            inches = _parse_height_to_inches(r.get("ht", "")) or 0
            # no position listed (Allan Hancock's, Riverside's roster pages): by height, as a wing is (6'4" and under guard)
            g = _roster_group(r.get("pos", ""), inches) or (("guard" if inches <= 76 else "forward") if inches else None)
            from ccc_config import fix_player_name   # the roster's spelling -> the stats' (Matthew -> Mathew Wilson)
            k = (team_name, _height_player_key(fix_player_name(r.get("name", ""))))
            if g and k not in position_groups:
                position_groups[k] = g
    position_scoring = _load_position_scoring(teams, position_groups)
    manual_team_map = {
        "2025": "Irvine Valley",
        "Men’s Basketball": "Los Medanos",
        "Team": "Monterey Peninsula",
    }

    def resolve_team(raw_team: str) -> str | None:
        if raw_team in manual_team_map:
            return manual_team_map[raw_team]
        raw_key = _height_team_key(raw_team)
        if raw_key in canonical_by_key:
            return canonical_by_key[raw_key]
        candidates = []
        for key, team_name in canonical_by_key.items():
            if key and (key in raw_key or raw_key in key):
                candidates.append((len(key), team_name))
        if candidates:
            return sorted(candidates, reverse=True)[0][1]
        return None

    heights_by_team: dict[str, list[int]] = {}
    grouped_heights: dict[str, dict[str, list[int]]] = {}
    rosters = _season_rosters.load()
    if rosters:   # 2026-27: the typed-in rosters (heights already adjusted; position from the roster page)
        for team_name, rows in rosters.items():
            if team_name not in canonical:
                continue
            for r in rows:
                inches = _parse_height_to_inches(r.get("ht", ""))
                if not inches:
                    continue
                heights_by_team.setdefault(team_name, []).append(inches)
                group = _roster_group(r.get("pos", ""), inches)
                if group:
                    grouped_heights.setdefault(team_name, {"guard": [], "forward": []})[group].append(inches)
    elif _HEIGHTS_CSV.exists():
        with open(_HEIGHTS_CSV, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                team_name = resolve_team(row.get("team", ""))
                inches = _parse_height_to_inches(row.get("height", ""))
                if team_name and inches:
                    heights_by_team.setdefault(team_name, []).append(inches)
                    player_key = _height_player_key(row.get("player", ""))
                    group = position_groups.get((team_name, player_key))
                    if group:
                        grouped_heights.setdefault(team_name, {"guard": [], "forward": []})[group].append(inches)

    ranked = []
    for team_name, values in heights_by_team.items():
        team = canonical.get(team_name, {})
        avg = sum(values) / len(values)
        guard_values = grouped_heights.get(team_name, {}).get("guard", [])
        forward_values = grouped_heights.get(team_name, {}).get("forward", [])
        guard_avg = sum(guard_values) / len(guard_values) if guard_values else None
        forward_avg = sum(forward_values) / len(forward_values) if forward_values else None
        scoring = position_scoring.get(team_name, {})
        total_pts = scoring.get("total", 0) or 0
        guard_pts = scoring.get("guard", 0) or 0
        forward_pts = scoring.get("forward", 0) or 0
        # Shares of the points scored by players with a position, so guard + forward = 100 (a player with none is left out)
        known = guard_pts + forward_pts
        guard_scoring_pct = guard_pts / known * 100 if known else None
        forward_scoring_pct = forward_pts / known * 100 if known else None
        ranked.append({
            "team": team_name,
            "conference": team.get("conference", ""),
            "region": team.get("region", ""),
            "avg_inches": round(avg, 2),
            "avg_height": _fmt_height_inches(avg),
            "avg_guard_inches": round(guard_avg, 2) if guard_avg is not None else None,
            "avg_guard_height": _fmt_height_inches(guard_avg) if guard_avg is not None else "",
            "guard_players": len(guard_values),
            "avg_forward_inches": round(forward_avg, 2) if forward_avg is not None else None,
            "avg_forward_height": _fmt_height_inches(forward_avg) if forward_avg is not None else "",
            "forward_players": len(forward_values),
            "guard_points": guard_pts,
            "forward_points": forward_pts,
            "total_points": total_pts,
            "guard_scoring_pct": round(guard_scoring_pct, 1) if guard_scoring_pct is not None else None,
            "forward_scoring_pct": round(forward_scoring_pct, 1) if forward_scoring_pct is not None else None,
            "players": len(values),
            "min_inches": min(values),
            "max_inches": max(values),
            "min_height": _fmt_height_inches(min(values)),
            "max_height": _fmt_height_inches(max(values)),
        })
    ranked.sort(key=lambda r: (-r["avg_inches"], r["team"]))
    for i, row in enumerate(ranked, 1):
        row["rank"] = i

    missing = []
    for team_name, team in canonical.items():
        if team_name not in heights_by_team:
            missing.append({
                "team": team_name,
                "conference": team.get("conference", ""),
                "region": team.get("region", ""),
            })
    missing.sort(key=lambda r: (r["conference"], r["team"]))
    return {"ranked": ranked, "missing": missing}


def _cached_json(name: str, builder, refresh: bool = False):
    """Load a generated dataset from cache or rebuild it."""
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = _CACHE_DIR / f"{name}.v{_CACHE_V}.json"
    if path.exists() and not refresh:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    data = builder()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return data
_COACHES_DATA: dict = {}
if _COACHES_PATH.exists():
    with open(_COACHES_PATH) as _cf:
        _COACHES_DATA = json.load(_cf)

_STATS_DIR_TO_SEASON = {
    str(STATS_DIR):      "2026-27",
    str(STATS_DIR_2025): "2025-26",
    str(STATS_DIR_2024): "2024-25",
    str(STATS_DIR_2023): "2023-24",
    str(STATS_DIR_2022): "2022-23",
    str(STATS_DIR_2021): "2021-22",
    str(STATS_DIR_2019): "2019-20",
    str(STATS_DIR_1819): "2018-19",
    str(STATS_DIR_1718): "2017-18",
    str(STATS_DIR_1617): "2016-17",
}

def _get_coach(team_name: str, stats_dir) -> str:
    """Return head coach name for a team in a given season, or empty string."""
    season = _STATS_DIR_TO_SEASON.get(str(stats_dir), "")
    if not season:
        return ""
    return _COACHES_DATA.get(team_name, {}).get(season) or ""

CONFERENCES = {
    "WSC North": {
        "region": "South",
        "teams": ["Allan Hancock", "Cuesta", "LA Pierce", "Moorpark", "Oxnard", "Santa Barbara", "Ventura"],
    },
    "WSC South": {
        "region": "South",
        "teams": ["Antelope Valley", "Bakersfield", "Canyons", "Citrus", "Glendale", "LA Valley", "Santa Monica", "West LA"],
    },
    "Orange Empire Athletic": {
        "region": "South",
        "teams": ["Cypress", "Fullerton", "Golden West", "Irvine Valley", "Orange Coast", "Riverside", "Saddleback", "Santa Ana", "Santiago Canyon"],
    },
    "Pacific Coast Athletic": {
        "region": "South",
        "teams": ["Cuyamaca", "Grossmont", "Imperial Valley", "MiraCosta", "Palomar", "San Diego City", "San Diego Mesa", "San Diego Miramar", "Southwestern"],
    },
    "South Coast-South": {
        "region": "South",
        "teams": ["Cerritos", "Compton", "El Camino", "LA Harbor", "LA Southwest", "Long Beach"],
    },
    "South Coast-North": {
        "region": "South",
        "teams": ["East Los Angeles", "LA Trade Tech", "Los Angeles City", "Mt. San Antonio", "Pasadena City", "Rio Hondo"],
    },
    "Inland Empire Athletic": {
        "region": "South",
        "teams": ["San Bernardino Valley", "Mt. San Jacinto", "Chaffey", "Copper Mountain", "Barstow", "Cerro Coso", "Victor Valley", "Desert", "Palo Verde"],
    },
    "Coast-North": {
        "region": "North",
        "teams": ["San Francisco", "Las Positas", "Chabot", "Canada", "San Mateo", "Ohlone", "De Anza", "Skyline"],
    },
    "Big Eight": {
        "region": "North",
        "teams": ["Santa Rosa", "Cosumnes River", "Sierra", "Modesto", "San Joaquin Delta", "Diablo Valley", "Sacramento City", "Folsom Lake", "American River"],
    },
    "Coast-South": {
        "region": "North",
        "teams": ["San Jose", "West Valley", "Cabrillo", "Foothill", "Monterey Peninsula", "Gavilan", "Hartnell"],
    },
    "Bay Valley": {
        "region": "North",
        "teams": ["Yuba", "Marin", "Contra Costa", "Merritt", "Los Medanos", "Napa Valley", "Alameda", "Mendocino", "Solano"],
    },
    "Central Valley": {
        "region": "North",
        "teams": ["Columbia", "Sequoias", "Merced", "Lemoore", "Reedley", "Fresno", "Porterville", "Coalinga"],
    },
    "Golden Valley": {
        "region": "North",
        "teams": ["Feather River", "Redwoods", "Butte", "Shasta", "Siskiyous", "Lassen"],
    },
}

# Conferences as they were each season (CONFERENCES is today's): the teams a team played as conference games that
# season, checked against each conference's members. 2017-18 / 2018-19 had a WSC East (the CCCMBCA standings) and LA
# Pierce in WSC South; De Anza and Foothill traded Coast divisions until 2023-24. Change a season here, not CONFERENCES.
OLD_DESERT_CONF = "Pacific Coast-North"     # Desert, MSJC, SBVC, MiraCosta, Palomar, Miramar (2017-18, 2018-19)
_FOOTHILL_DEANZA = {"De Anza": "Coast-South", "Foothill": "Coast-North"}
_PRE_IEAC = {"LA Pierce": "WSC South",
             "Antelope Valley": "WSC East", "Barstow": "WSC East", "Citrus": "WSC East", "Glendale": "WSC East",
             "LA Valley": "WSC East", "Victor Valley": "WSC East",
             "Desert": OLD_DESERT_CONF, "Mt. San Jacinto": OLD_DESERT_CONF, "San Bernardino Valley": OLD_DESERT_CONF,
             "MiraCosta": OLD_DESERT_CONF, "Palomar": OLD_DESERT_CONF, "San Diego Miramar": OLD_DESERT_CONF,
             **{t: "Pacific Coast-South" for t in ("Cuyamaca", "Grossmont", "Imperial Valley", "San Diego City",
                                                   "San Diego Mesa", "Southwestern")},
             "Cerro Coso": "Central Valley", "Chaffey": "South Coast-North", "Copper Mountain": "Orange Empire Athletic"}
SEASON_CONF_MOVES = {"2016-17": {**_FOOTHILL_DEANZA, **_PRE_IEAC},   # 2016-17 = 2017-18 (checked 12/2/2026 against the team pages' conference splits)
                     "2017-18": {**_FOOTHILL_DEANZA, **_PRE_IEAC}, "2018-19": {**_FOOTHILL_DEANZA, **_PRE_IEAC},
                     "2019-20": _FOOTHILL_DEANZA, "2021-22": _FOOTHILL_DEANZA, "2022-23": _FOOTHILL_DEANZA}
OLD_CONF_REGION = {"WSC East": "South", OLD_DESERT_CONF: "South", "Pacific Coast-South": "South"}
CONF_REGION = {**{c: v["region"] for c, v in CONFERENCES.items()}, **OLD_CONF_REGION}


def _h2h_break(tied, team_rows):
    """Teams level on the best conference record: their conference games against each other decide it; co-champions
    only when they split the head-to-head (hall_of_fame.h2h_break, the same rule)."""
    if len(tied) < 2:
        return tied
    def rows(v):
        return [dict(zip(v["__c"], r)) for r in v["__r"]] if isinstance(v, dict) and "__c" in v else (v or [])
    rec = {}
    for t in team_rows:
        if t.get("team") in tied:
            w = l = 0
            for g in rows(t.get("game_ratings")):
                if g.get("is_conference") and (g.get("canonical_opponent") or g.get("opponent")) in tied:
                    ts, os_ = g.get("team_score") or 0, g.get("opponent_score") or 0
                    w, l = w + (ts > os_), l + (ts < os_)
            rec[t["team"]] = w / (w + l) if w + l else .5
    top = max(rec.values(), default=None)
    return [tm for tm in tied if rec.get(tm, .5) == top] or tied


def _season_confs(stats_dir=None):
    """CONFERENCES as they were in the season of stats_dir ("2018-19 Team Statistics"): SEASON_CONF_MOVES applied."""
    m = re.match(r"(\d{4}-\d{2})", Path(str(stats_dir or "")).name)
    moves = SEASON_CONF_MOVES.get(m.group(1) if m else "", {})
    if not moves:
        return CONFERENCES
    out = {c: {"region": v["region"], "teams": [t for t in v["teams"] if t not in moves]} for c, v in CONFERENCES.items()}
    for t, c in moves.items():
        out.setdefault(c, {"region": CONF_REGION[c], "teams": []})["teams"].append(t)
    return {c: v for c, v in out.items() if v["teams"]}

#!/usr/bin/env python3
"""
Generate a WSC North individual statistics leaderboard as a standalone HTML file.

Loads player stats from all 7 WSC North teams, filters by 30% minutes
played threshold, and outputs a sortable HTML table.
"""


# Players exempted from the 30% minutes threshold
PLAYER_EXEMPTIONS = {"Isaiah Sherrard"}

# Team name aliases for stats directories (current name -> directory name)
_TEAM_DIR_ALIASES_2023 = {}     # Lemoore / Coalinga: their folders were "West Hills ..." until 11/30/2026 (renamed)
_TEAM_DIR_ALIASES_1819 = {      # the real 2018-19 folders (under Other); the old ones were copies of 2019-20
    "Fresno": "Fresno City",
    "Canada": "Cañada",
}
_TEAM_DIR_ALIASES_1718 = {}
_TEAM_DIR_ALIASES_1617 = {}
_SEASON_DIR_ALIASES = {
    str(STATS_DIR_2023): _TEAM_DIR_ALIASES_2023,
    str(STATS_DIR_1819): _TEAM_DIR_ALIASES_1819,
    str(STATS_DIR_1718): _TEAM_DIR_ALIASES_1718,
    str(STATS_DIR_1617): _TEAM_DIR_ALIASES_1617,
}

def _find_team_stats_dir(stats_dir, conf_name, team_name):
    """Locate the stats directory for a team, with fallback for renamed/moved teams."""
    # 1. Exact expected path
    p = stats_dir / conf_name / team_name
    if p.exists():
        return p
    # 2. Season-specific name alias (e.g. Coalinga -> West Hills Coalinga for 2017-18)
    aliases = _SEASON_DIR_ALIASES.get(str(stats_dir), {})
    if aliases and team_name in aliases:
        aliased = aliases[team_name]
        # Try all conference subdirs for the aliased name
        for conf_dir in stats_dir.iterdir():
            if conf_dir.is_dir():
                candidate = conf_dir / aliased
                if candidate.exists():
                    return candidate
    # 3. Scan all conference subdirs for exact team name (handles conference changes)
    for conf_dir in stats_dir.iterdir():
        if conf_dir.is_dir():
            candidate = conf_dir / team_name
            if candidate.exists():
                return candidate
    return p  # Return original (non-existent) path so callers can check .exists()

def compute_rpi(stats_dir=None):
    """Compute RPI and NC-RPI for all teams in a given stats directory.

    RPI = 0.25 * WP + 0.50 * OWP + 0.25 * OOWP
    NC-RPI = same formula restricted to non-conference games only.
    Returns a list of dicts sorted by rpi desc, each with:
      team, conference, region, record, nc_record, rpi, nc_rpi
    """
    if stats_dir is None:
        stats_dir = STATS_DIR

    # Case-insensitive name lookup so opponent strings match canonical names
    name_lower = {n.lower(): n for conf_info in CONFERENCES.values() for n in conf_info["teams"]}

    def normalize_opp(name):
        return name_lower.get(name.strip().lower(), name.strip())

    # Load every team's game log into a graph
    game_graph = {}   # canonical_name -> [(opp_canonical, win:bool, is_conf:bool), ...]
    team_records = {}  # canonical_name -> (wins, losses)
    nc_records = {}    # canonical_name -> (nc_wins, nc_losses)
    team_meta = {}     # canonical_name -> {conference, region}

    for conf_name, conf_info in _season_confs(stats_dir).items():
        region = conf_info["region"]
        for team in conf_info["teams"]:
            team_dir = _find_team_stats_dir(stats_dir, conf_name, team)
            gl_path = team_dir / "game_log.json"
            if not gl_path.exists():
                continue
            try:
                gl = json.load(open(gl_path))
            except Exception:
                continue
            games = []
            wins = losses = nc_wins = nc_losses = 0
            for g in gl.get("games", []):
                opp = normalize_opp(g.get("opponent", ""))
                result = g.get("result", "")
                is_conf = bool(g.get("is_conference", False))
                if not opp or result not in ("W", "L"):
                    continue
                win = result == "W"
                games.append((opp, win, is_conf))
                if win:
                    wins += 1
                else:
                    losses += 1
                if not is_conf:
                    if win:
                        nc_wins += 1
                    else:
                        nc_losses += 1
            game_graph[team] = games
            team_records[team] = (wins, losses)
            nc_records[team] = (nc_wins, nc_losses)
            team_meta[team] = {"conference": conf_name, "region": region}

    if not game_graph:
        return []

    def get_wp(team, exclude_opp=None, nc_only=False):
        games = game_graph.get(team, [])
        if nc_only:
            games = [g for g in games if not g[2]]
        if exclude_opp:
            games = [g for g in games if g[0] != exclude_opp]
        if not games:
            return 0.5
        return sum(1 for g in games if g[1]) / len(games)

    rpi_list = []
    for team, games in game_graph.items():
        if not games:
            continue

        # Overall RPI
        wp = get_wp(team)
        owp_vals = [get_wp(opp, exclude_opp=team) for opp, _w, _c in games]
        owp = sum(owp_vals) / len(owp_vals) if owp_vals else 0.5
        oowp_vals = []
        for opp in set(g[0] for g in games):
            for opp2, _, _ in game_graph.get(opp, []):
                oowp_vals.append(get_wp(opp2, exclude_opp=opp))
        oowp = sum(oowp_vals) / len(oowp_vals) if oowp_vals else 0.5
        rpi = round(0.25 * wp + 0.50 * owp + 0.25 * oowp, 4)

        # NC RPI
        nc_games = [g for g in games if not g[2]]
        if nc_games:
            nc_wp = get_wp(team, nc_only=True)
            nc_owp_vals = [get_wp(opp, exclude_opp=team, nc_only=True) for opp, _w, _c in nc_games]
            nc_owp = sum(nc_owp_vals) / len(nc_owp_vals) if nc_owp_vals else 0.5
            nc_oowp_vals = []
            for opp in set(g[0] for g in nc_games):
                for opp2, _, is_c2 in game_graph.get(opp, []):
                    if not is_c2:
                        nc_oowp_vals.append(get_wp(opp2, exclude_opp=opp, nc_only=True))
            nc_oowp = sum(nc_oowp_vals) / len(nc_oowp_vals) if nc_oowp_vals else 0.5
            nc_rpi = round(0.25 * nc_wp + 0.50 * nc_owp + 0.25 * nc_oowp, 4)
        else:
            nc_rpi = rpi

        w, l = team_records.get(team, (0, 0))
        nc_w, nc_l = nc_records.get(team, (0, 0))
        meta = team_meta.get(team, {})
        rpi_list.append({
            "team": team,
            "conference": meta.get("conference", ""),
            "region": meta.get("region", ""),
            "record": f"{w}-{l}",
            "nc_record": f"{nc_w}-{nc_l}",
            "rpi": rpi,
            "nc_rpi": nc_rpi,
        })

    rpi_list.sort(key=lambda x: -x["rpi"])
    return rpi_list


_GS_CACHE = {}


def _team_games_started(stats_team_dir):
    """Count games started per player (clean name) for a team, from box scores.

    Uses the scraped is_starter / role flag when present; otherwise falls back
    to the CCCMBCA convention that the first five listed players are starters.
    Cached per team directory.
    """
    key = str(stats_team_dir)
    if key in _GS_CACHE:
        return _GS_CACHE[key]
    sched_dir = Path(key.replace(" Team Statistics", " Teams Schedules"))
    counts = {}
    if sched_dir.exists():
        tnorm = _box_norm(stats_team_dir.name)
        for game_dir in sorted(sched_dir.iterdir()):
            if not game_dir.is_dir():
                continue
            box = None
            for f in sorted(game_dir.glob("*.json")):
                try:
                    box = json.load(open(f))
                except Exception:
                    box = None
                break
            if not box:
                continue
            plist = None
            for tn, rows in (box.get("teams") or {}).items():
                if _box_norm(tn) == tnorm:
                    plist = rows
                    break
            if not plist:
                continue
            has_flags = any(r.get("is_starter") is not None or r.get("role") for r in plist)
            for idx, r in enumerate(plist):
                started = (bool(r.get("is_starter") or r.get("role") == "starter")
                           if has_flags else idx < 5)
                if started:
                    nm = re.sub(r"^#\d+\s+", "", r.get("name", ""))
                    counts[nm] = counts.get(nm, 0) + 1
    _GS_CACHE[key] = counts
    return counts


def _display_name(name):
    """Normalize ALL-CAPS scraped names (e.g. 'RAYSHAUD BRADLEY') to Title Case
    for display. Names with any lowercase letters are left untouched, so only the
    fully-uppercase outliers get fixed."""
    s = (name or "").strip()
    letters = [c for c in s if c.isalpha()]
    if letters and all(c.isupper() for c in letters):
        return s.title()
    return s


def _adv_clean_needed(stats_dir, games: int) -> int:
    """Clean games (real minutes, shots) a team needs before its players' minutes-based stats show: 18 for a past
    season; 2026-27, the same share of its games so far (18 of a 28-game season), at most 18."""
    if Path(stats_dir) != Path(STATS_DIR):
        return 18
    return min(18, max(1, math.ceil(games * 18 / 28)))


def load_players(stats_dir=None):
    """Load all qualified players from all teams."""
    if stats_dir is None:
        stats_dir = STATS_DIR
    pos_map = _load_player_positions(_STATS_DIR_TO_SEASON.get(str(stats_dir), "2025-26"))
    bpm_map = _load_bpm_rows(_STATS_DIR_TO_SEASON.get(str(stats_dir), "2025-26"))
    bpr_map = _load_bpr_rows(_STATS_DIR_TO_SEASON.get(str(stats_dir), "2025-26"))
    # Roster class (Fr/So) is current-season only (scraped 2025-26 rosters).
    class_map = _load_player_class() if Path(stats_dir) == Path(STATS_DIR) else {}
    players = []
    for conf_name, conf_info in _season_confs(stats_dir).items():
        region = conf_info["region"]
        for team in conf_info["teams"]:
            team_dir = _find_team_stats_dir(stats_dir, conf_name, team)
            summary_path = team_dir / "team_summary.json"
            player_path = team_dir / "player_stats.json"
            if not summary_path.exists() or not player_path.exists():
                print(f"  Skipping {team}: missing files")
                continue

            summary = json.load(open(summary_path))
            pdata = json.load(open(player_path))
            adv_path = team_dir / "advanced_analytics.json"
            adv_data = json.load(open(adv_path)) if adv_path.exists() else {"players": []}
            adv_map = {re.sub(r'^#\d+\s+', '', p["name"]): p for p in adv_data.get("players", [])}
            gs_map = _team_games_started(team_dir)

            team_total_min = summary["totals"]["MIN"]
            min_threshold = team_total_min * 0.30    # leaderboard qualification (>=30% of minutes)
            cover_threshold = team_total_min * 0.10  # comp-coverage floor (>=10%, no deep bench)
            games_played = summary["games_played"]

            # Detect fake-minutes teams by total player minutes per game
            total_player_min = sum(p["totals"]["MIN"] for p in pdata["players"])
            avg_player_min_pg = total_player_min / games_played if games_played > 0 else 0
            is_fake = avg_player_min_pg < 100

            # Count clean games: real box score (MIN>=30, FGA>0)
            gl_path = team_dir / "game_log.json"
            clean_games = log_games = 0
            if gl_path.exists():
                try:
                    gl_data = json.load(open(gl_path))
                    for gm in gl_data.get("games", []):
                        log_games += 1
                        ts = gm.get("team_stats") or {}
                        if gm.get("MIN", 0) >= 30 and ts.get("FGA", 0) > 0:
                            clean_games += 1
                except Exception:
                    pass
            # Advanced stats require 18+ clean games and real minutes
            adv_eligible = not is_fake and clean_games >= _adv_clean_needed(stats_dir, log_games)

            # For fake teams, check if there's meaningful minute variance
            if is_fake:
                mpgs = [p["totals"]["MIN"] / max(p["totals"]["games"], 1)
                        for p in pdata["players"] if p["totals"]["games"] > 0]
                mpg_spread = max(mpgs) - min(mpgs) if mpgs else 0
                # Proportional MPG cutoff: same 30% ratio scaled to fake minutes
                fake_mpg_cutoff = avg_player_min_pg / 5 * 0.30

            for p in pdata["players"]:
                t = p["totals"]
                g = t["games"]
                if g == 0:
                    continue
                # Strip jersey number for display name (needed before exemption check)
                name = p["name"]
                clean_name = re.sub(r'^#\d+\s+', '', name)
                if is_fake:
                    if mpg_spread < 0.5:
                        pass  # zero-variance: include all players
                    elif t["MIN"] / g < fake_mpg_cutoff:
                        continue
                elif clean_name not in PLAYER_EXEMPTIONS and t["MIN"] < cover_threshold:
                    continue

                # q = leaderboard-qualified (>=30% of minutes). Players at
                # 10-30% are loaded for similar-player comps but flagged q=0 so
                # the leaderboard tables/charts filter them out.
                qualified = 1 if (is_fake or clean_name in PLAYER_EXEMPTIONS
                                  or t["MIN"] >= min_threshold) else 0
                _adv = adv_map.get(clean_name, {}) if adv_eligible else {}
                # eFG%, TS%, and FT rate depend only on box-score totals (not
                # minutes), so compute them directly when the team fails the
                # clean-minutes checks and ships no advanced player data.
                # Formulas match STAT_DEFINITIONS in update_advanced_analytics.py.
                _fga, _fta = t["FGA"], t["FTA"]
                _efg = _adv.get("efg_pct")
                if _efg is None:
                    _efg = round((t["FGM"] + 0.5 * t["3PM"]) / _fga * 100, 1) if _fga > 0 else 0.0
                _ts = _adv.get("ts_pct")
                if _ts is None:
                    _ts_denom = 2 * (_fga + 0.475 * _fta)
                    _ts = round(t["PTS"] / _ts_denom * 100, 1) if _ts_denom > 0 else 0.0
                _ftr = _adv.get("ft_rate")
                if _ftr is None:
                    _ftr = round(_fta / _fga * 100, 1) if _fga > 0 else 0.0
                bpm_row = bpm_map.get((team, _bpm_player_key(clean_name)), {})
                # BPR for the players BPM qualifies (the same pool)
                bpr_row = bpr_map.get((team, _bpm_player_key(clean_name)), {}) if bpm_row else {}
                players.append({
                    "name": _display_name(clean_name),
                    "school": team,
                    "region": region,
                    "q": qualified,
                    "conference": conf_name,
                    "gp": g,
                    "mpg": round(t["MIN"] / g, 1),
                    "min_pct": round(t["MIN"] / (40 * games_played) * 100, 1) if games_played > 0 else None,
                    "ppg": round(t["PTS"] / g, 1),
                    "orpg": round(t["OREB"] / g, 1),
                    "drpg": round(t["DREB"] / g, 1),
                    "rpg": round(t["REB"] / g, 1),
                    "apg": round(t["AST"] / g, 1),
                    "spg": round(t["STL"] / g, 1),
                    "bpg": round(t["BLK"] / g, 1),
                    "topg": round(t["TO"] / g, 1),
                    "fgm": t["FGM"], "fga": t["FGA"],
                    "fgp": round(t["FGM"] / t["FGA"] * 100, 1) if t["FGA"] else 0.0,
                    "twom": t["FGM"] - t["3PM"], "twoa": t["FGA"] - t["3PA"],
                    "twop": round((t["FGM"] - t["3PM"]) / (t["FGA"] - t["3PA"]) * 100, 1) if (t["FGA"] - t["3PA"]) > 0 else 0.0,
                    "tpm": t["3PM"], "tpa": t["3PA"],
                    "tpp": round(t["3PM"] / t["3PA"] * 100, 1) if t["3PA"] else 0.0,
                    "tpa_rate": round(t["3PA"] / t["FGA"] * 100, 1) if t["FGA"] else None,
                    "ftm": t["FTM"], "fta": t["FTA"],
                    "ftp": round(t["FTM"] / t["FTA"] * 100, 1) if t["FTA"] else 0.0,
                    "pts": t["PTS"],
                    "reb": t["REB"],
                    "ast": t["AST"],
                    "pos": pos_map.get((team, clean_name), ""),
                    "cls": class_map.get((team, _height_player_key(clean_name)), ""),
                    "fm": 0 if adv_eligible else 1,  # 1 = unreliable ("false") minutes team
                    "ind_ortg": _adv.get("ind_ortg"),
                    # teams without reliable minutes: ORtg from estimated minutes (update_advanced_analytics: minutes
                    # only enter it through qAST), shown marked est.; None where the real one is shown
                    "ortg_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("ind_ortg_est"),
                    # and TO% (needs no minutes), a three-tier role and PRPG! (est.) from the box-score minutes estimate
                    "tov_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("tov_pct"),
                    "role_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("role_est"),
                    "usg_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("usage_est"),
                    "_u_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("usage_est"),
                    "_m_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("min_pct_est"),
                    "ind_drtg": _adv.get("ind_drtg"),
                    "efg_pct": _efg,
                    "ts_pct": _ts,
                    "usage_pct": _adv.get("usage_pct"),
                    "shot_pct": _adv.get("shot_pct"),
                    "oreb_pct": _adv.get("oreb_pct"),
                    "dreb_pct": _adv.get("dreb_pct"),
                    "tov_pct": _adv.get("tov_pct"),
                    "ast_rate": _adv.get("ast_rate"),
                    "blk_pct": _adv.get("blk_pct"),
                    "stl_pct": _adv.get("stl_pct"),
                    "ft_rate": _ftr,
                    "fc_per_40": _adv.get("fc_per_40"),
                    "fd_per_40": _adv.get("fd_per_40"),
                    "bpm_gp": bpm_row.get("bpm_gp"),
                    "obpm": bpm_row.get("obpm"),
                    "dbpm": bpm_row.get("dbpm"),
                    "bpm": bpm_row.get("bpm"),
                    "vorp": bpm_row.get("vorp"),
                    **{k: bpr_row.get(k) for k in ("obpr", "dbpr", "bpr", "box_bpr", "bpr_poss", "bpr_aem", "bpr_pm")},
                    "bpm_pos": bpm_row.get("bpm_pos"),
                    "bpm_role": bpm_row.get("bpm_role"),
                    "pprod": _adv.get("pprod"), "scposs": _adv.get("scposs"),
                    "_wsb": t,  # raw totals for Win Shares / PER; removed after attach_win_shares_per
                    "gs": gs_map.get(clean_name, 0),
                })

    # Default sort by PPG descending
    players.sort(key=lambda x: -x["ppg"])
    return players


def _match_box_names(team: str, rows: list, out: dict):
    import difflib
    d = next((p for p in Path(STATS_DIR).glob(f"*/{team}") if p.is_dir()), None)
    try:
        names = [p["name"] for p in json.load(open(d / "player_stats.json"))["players"]] if d else []
    except (OSError, ValueError, KeyError):
        return
    keyed = [(_height_player_key(r["name"]), r) for r in rows if _parse_height_to_inches(r.get("ht", ""))]
    for n in names:
        k = _height_player_key(n)
        if (team, k) in out or not keyed:
            continue
        sc = sorted(((difflib.SequenceMatcher(None, k, rk).ratio(), rk) for rk, _ in keyed), reverse=True)
        if sc[0][0] >= 0.9 and (len(sc) == 1 or sc[0][0] - sc[1][0] >= 0.1):
            out[(team, k)] = out[(team, sc[0][1])]


def _load_player_heights() -> dict:
    """(team, height-player-key) -> formatted height: the 2026-27 rosters, else the 2025-26 CSV."""
    out = {}
    rosters = _season_rosters.load()
    if rosters:
        for team, rows in rosters.items():
            for r in rows:
                inches = _parse_height_to_inches(r.get("ht", ""))
                if inches:
                    out[(team, _height_player_key(r["name"]))] = _fmt_height_inches(inches)
            # Roster pages and box scores spell some names differently ("Ryder Sunquist" / "Ryder Sundquist", "Welbi" /
            # "Wellbi"): a box-score name with no exact match takes the team's closest roster name, when it is close
            # (90%+ alike) and clearly closer than the next one
            _match_box_names(team, rows, out)
        return out
    if not _HEIGHTS_CSV.exists():
        return out
    all_teams = [t for info in CONFERENCES.values() for t in info["teams"]]
    canonical_by_key = {_height_team_key(name): name for name in all_teams}
    manual_team_map = {
        "2025": "Irvine Valley",
        "Men’s Basketball": "Los Medanos",
        "Team": "Monterey Peninsula",
    }

    def resolve_team(raw_team):
        if raw_team in manual_team_map:
            return manual_team_map[raw_team]
        raw_key = _height_team_key(raw_team)
        if raw_key in canonical_by_key:
            return canonical_by_key[raw_key]
        candidates = [(len(k), t) for k, t in canonical_by_key.items()
                      if k and (k in raw_key or raw_key in k)]
        return sorted(candidates, reverse=True)[0][1] if candidates else None

    with open(_HEIGHTS_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            team_name = resolve_team(row.get("team", ""))
            inches = _parse_height_to_inches(row.get("height", ""))
            if team_name and inches:
                out[(team_name, _height_player_key(row.get("player", "")))] = _fmt_height_inches(inches)
    return out


_CLASS_CSV = Path("internal_data/player_class_2025_26.csv")


def _load_player_class() -> dict:
    """(team, height-player-key) -> roster class ('Fr'/'So') from the 2025-26 CSV.

    Reads the dedicated internal_data/player_class_2025_26.csv (team, player,
    class), reusing the same team/name reconciliation as heights since both come
    from the same scraped roster source. Class is current-season only and covers
    only the teams whose roster pages were scrapeable (AWS WAF blocks some), so
    players without a class entry simply have cls=''."""
    rosters = _season_rosters.load()
    if rosters:   # 2026-27: the typed-in rosters
        return {(team, _height_player_key(r["name"])): r["yr"] for team, rows in rosters.items() for r in rows
                if r.get("yr") in ("Fr", "So")}
    out = {}
    if not _CLASS_CSV.exists():
        return out
    all_teams = [t for info in CONFERENCES.values() for t in info["teams"]]
    canonical_by_key = {_height_team_key(name): name for name in all_teams}
    manual_team_map = {
        "2025": "Irvine Valley",
        "Men’s Basketball": "Los Medanos",
        "Team": "Monterey Peninsula",
    }

    def resolve_team(raw_team):
        if raw_team in manual_team_map:
            return manual_team_map[raw_team]
        raw_key = _height_team_key(raw_team)
        if raw_key in canonical_by_key:
            return canonical_by_key[raw_key]
        candidates = [(len(k), t) for k, t in canonical_by_key.items()
                      if k and (k in raw_key or raw_key in k)]
        return sorted(candidates, reverse=True)[0][1] if candidates else None

    with open(_CLASS_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            klass = (row.get("class") or "").strip()
            if not klass:
                continue
            team_name = resolve_team(row.get("team", ""))
            if team_name:
                out[(team_name, _height_player_key(row.get("player", "")))] = klass
    return out


def load_full_rosters(stats_dir=None):
    """Every player on every team, no minutes qualification (Team Stats panel).

    Advanced fields ship only for teams passing the same 18-clean-game /
    real-minutes checks the leaderboards use; other teams get adv: 0 and the
    panel renders '—' for every advanced column.
    """
    if stats_dir is None:
        stats_dir = STATS_DIR
    heights = _load_player_heights() if Path(stats_dir) == Path(STATS_DIR) else {}
    rosters = {}
    for conf_name, conf_info in _season_confs(stats_dir).items():
        for team in conf_info["teams"]:
            team_dir = _find_team_stats_dir(stats_dir, conf_name, team)
            summary_path = team_dir / "team_summary.json"
            player_path = team_dir / "player_stats.json"
            if not summary_path.exists() or not player_path.exists():
                continue
            summary = json.load(open(summary_path))
            pdata = json.load(open(player_path))
            adv_path = team_dir / "advanced_analytics.json"
            adv_data = json.load(open(adv_path)) if adv_path.exists() else {"players": []}
            adv_map = {re.sub(r'^#\d+\s+', '', p["name"]): p for p in adv_data.get("players", [])}

            games_played = summary["games_played"]
            total_player_min = sum(p["totals"]["MIN"] for p in pdata["players"])
            avg_player_min_pg = total_player_min / games_played if games_played > 0 else 0
            is_fake = avg_player_min_pg < 100
            gl_path = team_dir / "game_log.json"
            clean_games = log_games = 0
            if gl_path.exists():
                try:
                    gl_data = json.load(open(gl_path))
                    for gm in gl_data.get("games", []):
                        log_games += 1
                        ts = gm.get("team_stats") or {}
                        if gm.get("MIN", 0) >= 30 and ts.get("FGA", 0) > 0:
                            clean_games += 1
                except Exception:
                    pass
            adv_eligible = not is_fake and clean_games >= _adv_clean_needed(stats_dir, log_games)

            rows = []
            for p in pdata["players"]:
                t = p["totals"]
                g = t["games"]
                if g == 0:
                    continue
                clean_name = re.sub(r'^#\d+\s+', '', p["name"])
                _adv = adv_map.get(clean_name, {}) if adv_eligible else {}
                # eFG%/TS% are minutes-independent: always computable for the
                # Basic table even when the team fails the clean-minutes
                # checks (the Advanced table still dashes them via adv: 0).
                _efg = _adv.get("efg_pct")
                if _efg is None:
                    _efg = round((t["FGM"] + 0.5 * t["3PM"]) / t["FGA"] * 100, 1) if t["FGA"] > 0 else 0.0
                _ts = _adv.get("ts_pct")
                if _ts is None:
                    _ts_denom = 2 * (t["FGA"] + 0.475 * t["FTA"])
                    _ts = round(t["PTS"] / _ts_denom * 100, 1) if _ts_denom > 0 else 0.0
                rows.append({
                    "name": _display_name(clean_name),
                    "ht": heights.get((team, _height_player_key(clean_name)), ""),
                    "gp": g,
                    "mpg": round(t["MIN"] / g, 1),
                    "min_pct": round(t["MIN"] / (40 * games_played) * 100, 1) if games_played > 0 else None,
                    "ppg": round(t["PTS"] / g, 1),
                    "orpg": round(t["OREB"] / g, 1), "drpg": round(t["DREB"] / g, 1),
                    "rpg": round(t["REB"] / g, 1), "apg": round(t["AST"] / g, 1),
                    "spg": round(t["STL"] / g, 1), "bpg": round(t["BLK"] / g, 1),
                    "topg": round(t["TO"] / g, 1),
                    "fgm": t["FGM"], "fga": t["FGA"],
                    "fgp": round(t["FGM"] / t["FGA"] * 100, 1) if t["FGA"] else 0.0,
                    "twom": t["FGM"] - t["3PM"], "twoa": t["FGA"] - t["3PA"],
                    "twop": round((t["FGM"] - t["3PM"]) / (t["FGA"] - t["3PA"]) * 100, 1) if (t["FGA"] - t["3PA"]) > 0 else 0.0,
                    "tpm": t["3PM"], "tpa": t["3PA"],
                    "tpp": round(t["3PM"] / t["3PA"] * 100, 1) if t["3PA"] else 0.0,
                    "ftm": t["FTM"], "fta": t["FTA"],
                    "ftp": round(t["FTM"] / t["FTA"] * 100, 1) if t["FTA"] else 0.0,
                    "ind_ortg": _adv.get("ind_ortg"), "usage_pct": _adv.get("usage_pct"),
                    "ortg_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("ind_ortg_est"),
                    # and TO% (needs no minutes), a three-tier role and PRPG! (est.) from the box-score minutes estimate
                    "tov_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("tov_pct"),
                    "role_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("role_est"),
                    "usg_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("usage_est"),
                    "shot_pct": _adv.get("shot_pct"), "efg_pct": _efg,
                    "ts_pct": _ts, "oreb_pct": _adv.get("oreb_pct"),
                    "dreb_pct": _adv.get("dreb_pct"), "ast_rate": _adv.get("ast_rate"),
                    "tov_pct": _adv.get("tov_pct"), "blk_pct": _adv.get("blk_pct"),
                    "stl_pct": _adv.get("stl_pct"), "fc_per_40": _adv.get("fc_per_40"),
                    "fd_per_40": _adv.get("fd_per_40"), "ft_rate": _adv.get("ft_rate"),
                })
            rows.sort(key=lambda r: -r["ppg"])
            rosters[team] = {"adv": 1 if adv_eligible else 0, "players": rows}
    return rosters


_BENCH_POINTS_CACHE = {}


def load_all_bench_points(season="2025-26", base_dir="."):
    """League-wide SEASON bench scoring in one pass over the box scores.
    Returns {team: {bench_pts, total_pts, games, clean_bench_pts, clean_bench_min,
    clean_games}} from non-starter PTS, using only games that carry is_starter flags.
    Per-40 projection uses ONLY "clean-minutes" games (team MIN sum >= 150 and no
    player who scored with 0 minutes) since box-score minutes are often missing.
    Dedups by (team, date) since each box file appears under both teams' folders."""
    if season in _BENCH_POINTS_CACHE:
        return _BENCH_POINTS_CACHE[season]
    import glob as _glob
    import os as _os
    out, seen = {}, {}
    pattern = _os.path.join(base_dir, f"{season} Teams Schedules", "**", "*", "[0-9]*.json")
    for f in _glob.glob(pattern, recursive=True):
        try:
            d = json.load(open(f))
        except Exception:
            continue
        teams = d.get("teams")
        if not isinstance(teams, dict):
            continue
        base = _os.path.basename(f)
        key = base[:8] if base[:8].isdigit() else ""
        if not key:
            continue
        for tname, roster in teams.items():
            if not isinstance(roster, list) or not any("is_starter" in p for p in roster):
                continue
            if key in seen.get(tname, set()):
                continue
            seen.setdefault(tname, set()).add(key)
            tot = bench = bmin = tmin = 0
            zero_scorer = False
            for p in roster:
                st = p.get("stats", {}) or {}
                try:
                    pts = int(st.get("PTS", 0) or 0)
                except (ValueError, TypeError):
                    pts = 0
                try:
                    mn = float(st.get("MIN", 0) or 0)
                except (ValueError, TypeError):
                    mn = 0
                tot += pts
                tmin += mn
                if pts > 0 and mn == 0:
                    zero_scorer = True   # scored but no minutes recorded -> dirty minutes
                if not p.get("is_starter"):
                    bench += pts
                    bmin += mn
            if tot <= 0:
                continue
            a = out.setdefault(tname, {"bench_pts": 0, "total_pts": 0, "games": 0,
                                       "clean_bench_pts": 0, "clean_bench_min": 0, "clean_games": 0})
            a["bench_pts"] += bench
            a["total_pts"] += tot
            a["games"] += 1
            if tmin >= 150 and not zero_scorer:   # clean-minutes game
                a["clean_bench_pts"] += bench
                a["clean_bench_min"] += bmin
                a["clean_games"] += 1
    _BENCH_POINTS_CACHE[season] = out
    return out


def load_teams(stats_dir=None):
    """Load team-level stats and advanced analytics for all teams."""
    if stats_dir is None:
        stats_dir = STATS_DIR
    teams = []
    _sm = re.search(r'(\d{4}-\d{2})', str(stats_dir))
    bench_points = load_all_bench_points(_sm.group(1) if _sm else "2025-26")
    for conf_name, conf_info in _season_confs(stats_dir).items():
        region = conf_info["region"]
        for team in conf_info["teams"]:
            team_dir = _find_team_stats_dir(stats_dir, conf_name, team)
            summary_path = team_dir / "team_summary.json"
            adv_path = team_dir / "advanced_analytics.json"
            if not summary_path.exists():
                continue

            summary = json.load(open(summary_path))
            adv = json.load(open(adv_path)) if adv_path.exists() else {"team": {}}

            avgs = summary.get("averages", {})
            opp_avgs = summary.get("opponent_averages", {})
            totals = summary.get("totals", {})
            opp_totals = summary.get("opponent_totals", {})
            rec = summary.get("record", {})
            overall = ""
            conf = ""
            for k, v in rec.items():
                if "Overall" in k:
                    overall = v
                elif "Conference" in k:
                    conf = v

            ta = adv.get("team", {})
            monthly_stats = adv.get("monthly_stats", {})
            # 2026-27: points a game from the final scores (a game whose box score only the opponent posted still
            # has its score), and a team with no box score of its own shows its box-only stats blank, not 0
            scored, no_box = None, False
            if Path(stats_dir) == Path(STATS_DIR):
                try:
                    _gl = json.load(open(team_dir / "game_log.json")).get("games", [])
                except (OSError, ValueError):
                    _gl = []
                _sc = [_court_pts(g) for g in _gl]   # points scored: a forfeit's court score
                _sc = [x for x in _sc if x[0] > 0 and x[1] > 0]
                if _sc:
                    scored = (round(sum(a for a, _ in _sc) / len(_sc), 1), round(sum(b for _, b in _sc) / len(_sc), 1))
                    avgs = dict(avgs, PTS=scored[0])
                    opp_avgs = dict(opp_avgs, PTS=scored[1])
                no_box = bool(_gl) and not summary.get("games_played")

            # Load per-game box scores to compute four-factor stats for game plan
            gl_path = team_dir / "game_log.json"
            gl_by_date = {}
            if gl_path.exists():
                gl_data = json.load(open(gl_path))
                for g in gl_data.get("games", []):
                    d = g.get("date", "")
                    if d:
                        gl_by_date[d] = g

            raw_game_ratings = ta.get("game_ratings", [])
            enriched_game_ratings = []
            for gr in raw_game_ratings:
                entry = dict(gr)
                raw = gl_by_date.get(gr.get("date", ""))
                if raw:
                    ts = raw.get("team_stats") or {}
                    os_ = raw.get("opponent_stats") or {}
                    poss = gr.get("possessions", 0)
                    min_ = raw.get("MIN", 40) or 40
                    ff = _compute_game_ff(ts, os_, poss, min_)
                    if ff:
                        entry.update(ff)
                    # Raw per-game counting stats for month-level trend aggregation
                    if ts.get("FGA", 0) > 0:
                        _op = max(
                            (os_.get("FGA", 0) - os_.get("OREB", 0)) +
                            os_.get("TO", 0) + 0.475 * os_.get("FTA", 0), 0.1)
                        entry["g_ast"]      = ts.get("AST", 0)
                        entry["g_fgm"]      = ts.get("FGM", 0)
                        entry["g_fga"]      = ts.get("FGA", 0)
                        entry["g_3pa"]      = ts.get("3PA", 0)
                        entry["g_ftm"]      = ts.get("FTM", 0)
                        entry["g_fta"]      = ts.get("FTA", 0)
                        entry["g_blk"]      = ts.get("BLK", 0)
                        entry["g_stl"]      = ts.get("STL", 0)
                        entry["g_opp_fga"]  = os_.get("FGA", 0)
                        entry["g_opp_poss"] = round(_op, 1)
                enriched_game_ratings.append(entry)

            _bp = bench_points.get(team, {})
            _bpts, _btot = _bp.get("bench_pts", 0), _bp.get("total_pts", 0)
            _bg = _bp.get("games", 0) or 1
            _cbpts, _cbmin = _bp.get("clean_bench_pts", 0), _bp.get("clean_bench_min", 0)
            _poss_pg = ta.get("possessions", 0)
            bench_fields = {
                "bench_pts": _bpts,                                            # season total
                "bench_ppg": round(_bpts / _bg, 1),                            # per game
                "bench_pct": round(100 * _bpts / _btot, 1) if _btot else 0.0,  # % of team points
                "bench_per100": round(_bpts / (_poss_pg * _bg) * 100, 1) if (_poss_pg * _bg) > 0 else 0.0,
                # projected over 40 min of bench court time, CLEAN-minutes games only (null if none)
                "bench_per40": round(_cbpts / _cbmin * 40, 1) if _cbmin > 0 else None,
                "bench_clean_games": _bp.get("clean_games", 0),
            }
            teams.append({
                "team": team,
                **bench_fields,
                "coach": _get_coach(team, stats_dir),
                "region": region,
                "conference": conf_name,
                "record": overall,
                "conf": conf,
                "gp": (int(overall.split('-')[0]) + int(overall.split('-')[1])) if overall and '-' in overall and len(overall.split('-')) == 2 and all(x.isdigit() for x in overall.split('-')) else summary.get("games_played", 0),
                "ppg": avgs.get("PTS", 0),
                "opp_ppg": opp_avgs.get("PTS", 0),
                "rpg": avgs.get("REB", 0),
                "orebpg": avgs.get("OREB", 0),
                "drebpg": avgs.get("DREB", 0),
                "apg": avgs.get("AST", 0),
                "spg": avgs.get("STL", 0),
                "bpg": avgs.get("BLK", 0),
                "topg": avgs.get("TO", 0),
                "pfpg": avgs.get("PF", 0),
                "pf_unreliable": avgs.get("PF", 0) < 5.0,
                "opp_pfpg": opp_avgs.get("PF", 0),
                "fgp": round(avgs.get("FGM", 0) / avgs.get("FGA", 1) * 100, 1) if avgs.get("FGA", 0) > 0 else 0.0,
                "twop": round((avgs.get("FGM", 0) - avgs.get("3PM", 0)) / max(avgs.get("FGA", 0) - avgs.get("3PA", 0), 1) * 100, 1) if (avgs.get("FGA", 0) - avgs.get("3PA", 0)) > 0 else 0.0,
                "tpp": round(avgs.get("3PM", 0) / avgs.get("3PA", 1) * 100, 1) if avgs.get("3PA", 0) > 0 else 0.0,
                "ftp": round(avgs.get("FTM", 0) / avgs.get("FTA", 1) * 100, 1) if avgs.get("FTA", 0) > 0 else 0.0,
                "tpa_pct": round(avgs.get("3PA", 0) / avgs.get("FGA", 1) * 100, 1) if avgs.get("FGA", 0) > 0 else 0.0,
                "ast_pct": round(avgs.get("AST", 0) / max(ta.get("possessions", 1), 1) * 100, 1) if ta.get("possessions", 0) > 0 else 0.0,
                "ast_ratio": round(100 * avgs.get("AST", 0) / max(avgs.get("FGA", 0) + 0.475 * avgs.get("FTA", 0) + avgs.get("AST", 0) + avgs.get("TO", 0), 1), 1) if (avgs.get("FGA", 0) + avgs.get("FTA", 0)) > 0 else 0.0,
                "ast_tov": round(avgs.get("AST", 0) / max(avgs.get("TO", 0.01), 0.01), 2),
                "nst_pct": (round((avgs.get("TO", 0) - opp_avgs.get("STL", 0)) / max(ta.get("possessions", 0.01), 0.01) * 100, 1) if avgs.get("TO", 0) > opp_avgs.get("STL", 0) and ta.get("possessions", 0) > 0 else None),
                "stl_to": round(avgs.get("STL", 0) / max(opp_avgs.get("TO", 0.01), 0.01), 2),
                "ts_pct": ta.get("ts_pct", 0),
                "efg_pct": ta.get("efg_pct", 0),
                "tov_pct": ta.get("tov_pct", 0),
                "ft_rate": ta.get("ft_rate", 0),
                "oreb_pct": ta.get("oreb_pct", 0),
                "luck": (lambda p=avgs.get("PTS",0), o=opp_avgs.get("PTS",0), r=overall: (
                    round((lambda w,l,gp: w/gp - p**10.25/(p**10.25+o**10.25))(
                        int(r.split('-')[0]), int(r.split('-')[1]),
                        int(r.split('-')[0])+int(r.split('-')[1])
                    ), 4) if p > 0 and o > 0 and '-' in r and int(r.split('-')[0])+int(r.split('-')[1]) > 0 else 0.0
                ))(),
                "possessions": ta.get("possessions", 0),
                "ortg": ta.get("ortg", 0),
                "tempo": ta.get("tempo", 0),
                "drtg": ta.get("drtg", 0),
                "net_rtg": ta.get("net_rtg", 0),
                "opp_adjust": ta.get("opp_adjust", 0),
                "pace_adjust": ta.get("pace_adjust", 0),
                "opp_ortg": ta.get("opp_ortg", 0),
                "opp_drtg_sos": ta.get("opp_drtg", 0),
                "sos": ta.get("sos", 0),
                "ncsos": ta.get("ncsos", 0),
                # Defensive stats
                "opp_efg_pct": ta.get("opp_efg_pct", 0),
                "dreb_pct": ta.get("dreb_pct", 0),
                "opp_tov_pct": ta.get("opp_tov_pct", 0),
                "opp_ft_rate": ta.get("opp_ft_rate", 0),
                # Opponent-adjusted four factors (update_advanced_analytics.py pass 4)
                **{"adj_" + k: v for k, v in (ta.get("adj_ff") or {}).items()},
                "opp_orebpg": opp_avgs.get("OREB", 0),
                "opp_drebpg": opp_avgs.get("DREB", 0),
                "opp_rpg": opp_avgs.get("REB", 0),
                "opp_apg": opp_avgs.get("AST", 0),
                "opp_topg": opp_avgs.get("TO", 0),
                "opp_spg": opp_avgs.get("STL", 0),
                "opp_bpg": opp_avgs.get("BLK", 0),
                "opp_fgp": round(opp_avgs.get("FGM", 0) / opp_avgs.get("FGA", 1) * 100, 1) if opp_avgs.get("FGA", 0) > 0 else 0.0,
                "opp_twop": round((opp_avgs.get("FGM", 0) - opp_avgs.get("3PM", 0)) / max(opp_avgs.get("FGA", 0) - opp_avgs.get("3PA", 0), 1) * 100, 1) if (opp_avgs.get("FGA", 0) - opp_avgs.get("3PA", 0)) > 0 else 0.0,
                "opp_tpp": round(opp_avgs.get("3PM", 0) / opp_avgs.get("3PA", 1) * 100, 1) if opp_avgs.get("3PA", 0) > 0 else 0.0,
                "opp_ftp": round(opp_avgs.get("FTM", 0) / opp_avgs.get("FTA", 1) * 100, 1) if opp_avgs.get("FTA", 0) > 0 else 0.0,
                "opp_tpa_pct": round(opp_avgs.get("3PA", 0) / opp_avgs.get("FGA", 1) * 100, 1) if opp_avgs.get("FGA", 0) > 0 else 0.0,
                "opp_ts_pct": ta.get("opp_ts_pct", 0),
                # the opponents' assists per made shot (the same measure as this builder's ast_pct)
                "opp_ast_pct": round(opp_avgs.get("AST", 0) / opp_avgs.get("FGM", 0) * 100, 1) if opp_avgs.get("FGM", 0) > 0 else 0.0,
                # Season-level rate stats for Trends tab
                "ast_pct": round(totals.get("AST", 0) / max(totals.get("FGM", 1), 1) * 100, 1),
                "blk_pct": round(totals.get("BLK", 0) / max(opp_totals.get("FGA", 1), 1) * 100, 1),
                "stl_pct": round(totals.get("STL", 0) / max(
                    (opp_totals.get("FGA", 0) - opp_totals.get("OREB", 0)) +
                    opp_totals.get("TO", 0) + 0.475 * opp_totals.get("FTA", 0), 0.1) * 100, 1),
                "hkm_pct": round(
                    round(totals.get("BLK", 0) / max(opp_totals.get("FGA", 1), 1) * 100, 1) +
                    round(totals.get("STL", 0) / max((opp_totals.get("FGA", 0) - opp_totals.get("OREB", 0)) + opp_totals.get("TO", 0) + 0.475 * opp_totals.get("FTA", 0), 0.1) * 100, 1), 1),
                "pf_total": totals.get("PF", 0),
                "pf_eff": round((totals.get("STL", 0) + totals.get("BLK", 0)) / max(totals.get("PF", 0.1), 0.1), 2),
                "stl_pf": round(totals.get("STL", 0) / max(totals.get("PF", 0.1), 0.1), 2),
                "blk_pf": round(totals.get("BLK", 0) / max(totals.get("PF", 0.1), 0.1), 2),
                # Totals for shooting breakdown
                "totals": {
                    "FGM": totals.get("FGM", 0), "FGA": totals.get("FGA", 0),
                    "3PM": totals.get("3PM", 0), "3PA": totals.get("3PA", 0),
                    "FTM": totals.get("FTM", 0), "FTA": totals.get("FTA", 0),
                    "STL": totals.get("STL", 0), "BLK": totals.get("BLK", 0),
                    "AST": totals.get("AST", 0),
                },
                "opp_totals": {
                    "FGM": opp_totals.get("FGM", 0), "FGA": opp_totals.get("FGA", 0),
                    "3PM": opp_totals.get("3PM", 0), "3PA": opp_totals.get("3PA", 0),
                    "FTM": opp_totals.get("FTM", 0), "FTA": opp_totals.get("FTA", 0),
                    "STL": opp_totals.get("STL", 0), "BLK": opp_totals.get("BLK", 0),
                },
                # Game ratings for schedule and game plan
                "game_ratings": enriched_game_ratings,
                "monthly_stats": monthly_stats,
            })
            if no_box:   # box-only numbers unknown (not zero) for a team with no box score of its own yet
                for _k in ("rpg", "orebpg", "drebpg", "apg", "spg", "bpg", "topg", "pfpg", "fgp", "twop",
                           "tpp", "ftp", "tpa_pct", "ast_pct", "ast_ratio", "ast_tov", "nst_pct", "stl_to"):
                    teams[-1][_k] = None
            if Path(stats_dir) == Path(STATS_DIR) and not (summary.get("opponent_totals") or {}).get("games"):
                # the opponents' box-only numbers, when no opponent has posted a box score against this team yet
                for _k in ("opp_fgp", "opp_twop", "opp_tpp", "opp_ftp", "opp_orebpg", "opp_drebpg", "opp_rpg", "opp_apg",
                           "opp_spg", "opp_bpg", "opp_topg", "opp_pfpg", "stl_to", "opp_ast_pct"):
                    if _k in teams[-1]:
                        teams[-1][_k] = None

    teams.sort(key=lambda x: -x["net_rtg"])

    # Center OPP ADJ on the league. The raw slope (from advanced_analytics.json)
    # is systematically negative for ~all teams because the expected-margin model
    # under-predicts how much margins move with opponent quality, so ~96/100 land
    # negative. OPP ADJ is a comparative metric — re-center on the league mean so
    # positive = plays UP to competition MORE than a typical team (≈half each).
    _oa = [t["opp_adjust"] for t in teams if t.get("opp_adjust")]
    if _oa:
        _oa_mean = sum(_oa) / len(_oa)
        for t in teams:
            if t.get("opp_adjust"):
                t["opp_adjust"] = round(t["opp_adjust"] - _oa_mean, 3)

    # Compute tier records (KenPom-scaled: A=top-15 adj, B=top-30 adj)
    _TIER_A = 15
    _TIER_B = 30
    _AWAY_F = 50 / 90
    _HOME_F = 50 / 20
    net_rtg_ranks = {t["team"]: i + 1 for i, t in enumerate(teams) if t.get("ortg", 0) > 0}
    for t in teams:
        aw, al, bw, bl = 0, 0, 0, 0
        for gr in t.get("game_ratings", []):
            opp = gr.get("canonical_opponent") or gr.get("opponent", "")
            opp_rank = net_rtg_ranks.get(opp)
            if not isinstance(opp_rank, int):
                continue
            loc = gr.get("location", "")
            adj = opp_rank * (_AWAY_F if loc == "Away" else _HOME_F if loc == "Home" else 1.0)
            tier = "A" if adj <= _TIER_A else ("B" if adj <= _TIER_B else "")
            result = gr.get("result", "")
            if tier == "A":
                if result == "W": aw += 1
                elif result == "L": al += 1
            elif tier == "B":
                if result == "W": bw += 1
                elif result == "L": bl += 1
        t["tier_a_rec"] = f"{aw}-{al}" if (aw + al) > 0 else ""
        t["tier_b_rec"] = f"{bw}-{bl}" if (bw + bl) > 0 else ""

    return teams


def load_conf_players(stats_dir=None):
    """Load conference-only qualified players from all teams (30% minutes threshold)."""
    if stats_dir is None:
        stats_dir = STATS_DIR
    pos_map = _load_player_positions(_STATS_DIR_TO_SEASON.get(str(stats_dir), "2025-26"))
    class_map = _load_player_class() if Path(stats_dir) == Path(STATS_DIR) else {}
    players = []
    for conf_name, conf_info in _season_confs(stats_dir).items():
        region = conf_info["region"]
        for team in conf_info["teams"]:
            team_dir = _find_team_stats_dir(stats_dir, conf_name, team)
            conf_path = team_dir / "conference_stats.json"
            if not conf_path.exists():
                continue
            cdata = json.load(open(conf_path))
            gp = cdata.get("games_played", 0)
            if gp == 0:
                continue
            adv_path = team_dir / "advanced_analytics.json"
            adv_data = json.load(open(adv_path)) if adv_path.exists() else {"players": []}
            adv_map = {re.sub(r'^#\d+\s+', '', p["name"]): p for p in adv_data.get("players", [])}

            team_total_min = cdata.get("totals", {}).get("MIN", 0)
            min_threshold = team_total_min * 0.30

            # Detect fake-minutes teams
            all_players = cdata.get("players", [])
            total_player_min = sum(p["totals"]["MIN"] for p in all_players)
            avg_player_min_pg = total_player_min / gp if gp > 0 else 0
            is_fake = avg_player_min_pg < 100

            # Count clean games from full-season game_log (MIN>=30, FGA>0)
            gl_path = team_dir / "game_log.json"
            clean_games = log_games = 0
            if gl_path.exists():
                try:
                    gl_data = json.load(open(gl_path))
                    for gm in gl_data.get("games", []):
                        log_games += 1
                        ts = gm.get("team_stats") or {}
                        if gm.get("MIN", 0) >= 30 and ts.get("FGA", 0) > 0:
                            clean_games += 1
                except Exception:
                    pass
            # Advanced stats require 18+ clean games and real minutes
            adv_eligible = not is_fake and clean_games >= _adv_clean_needed(stats_dir, log_games)

            if is_fake:
                mpgs = [p["totals"]["MIN"] / max(p["totals"]["games"], 1)
                        for p in all_players if p["totals"]["games"] > 0]
                mpg_spread = max(mpgs) - min(mpgs) if mpgs else 0
                fake_mpg_cutoff = avg_player_min_pg / 5 * 0.30

            for p in all_players:
                t = p["totals"]
                g = t["games"]
                if g == 0:
                    continue
                if is_fake:
                    if mpg_spread < 0.5:
                        pass  # zero-variance: include all
                    elif t["MIN"] / g < fake_mpg_cutoff:
                        continue
                elif t["MIN"] < min_threshold:
                    continue

                name = p["name"]
                clean_name = re.sub(r'^#\d+\s+', '', name)
                _adv = adv_map.get(clean_name, {}) if adv_eligible else {}
                # Same minutes-independent fallbacks as load_players: eFG%,
                # TS%, and FT rate are computed from conference totals when the
                # team fails the clean-minutes checks.
                _fga, _fta = t["FGA"], t["FTA"]
                _efg = _adv.get("efg_pct")
                if _efg is None:
                    _efg = round((t["FGM"] + 0.5 * t["3PM"]) / _fga * 100, 1) if _fga > 0 else 0.0
                _ts = _adv.get("ts_pct")
                if _ts is None:
                    _ts_denom = 2 * (_fga + 0.475 * _fta)
                    _ts = round(t["PTS"] / _ts_denom * 100, 1) if _ts_denom > 0 else 0.0
                _ftr = _adv.get("ft_rate")
                if _ftr is None:
                    _ftr = round(_fta / _fga * 100, 1) if _fga > 0 else 0.0
                players.append({
                    "name": _display_name(clean_name),
                    "school": team,
                    "region": region,
                    "conference": conf_name,
                    "gp": g,
                    "mpg": round(t["MIN"] / g, 1) if t.get("MIN") else 0,
                    "min_pct": round(t["MIN"] / (40 * gp) * 100, 1) if gp > 0 and t.get("MIN") else None,
                    "ppg": round(t["PTS"] / g, 1),
                    "orpg": round(t["OREB"] / g, 1),
                    "drpg": round(t["DREB"] / g, 1),
                    "rpg": round(t["REB"] / g, 1),
                    "apg": round(t["AST"] / g, 1),
                    "spg": round(t["STL"] / g, 1),
                    "bpg": round(t["BLK"] / g, 1),
                    "topg": round(t["TO"] / g, 1),
                    "fgm": t["FGM"], "fga": t["FGA"],
                    "fgp": round(t["FGM"] / t["FGA"] * 100, 1) if t["FGA"] else 0.0,
                    "twom": t["FGM"] - t["3PM"], "twoa": t["FGA"] - t["3PA"],
                    "twop": round((t["FGM"] - t["3PM"]) / (t["FGA"] - t["3PA"]) * 100, 1) if (t["FGA"] - t["3PA"]) > 0 else 0.0,
                    "tpm": t["3PM"], "tpa": t["3PA"],
                    "tpp": round(t["3PM"] / t["3PA"] * 100, 1) if t["3PA"] else 0.0,
                    "tpa_rate": round(t["3PA"] / t["FGA"] * 100, 1) if t["FGA"] else None,
                    "ftm": t["FTM"], "fta": t["FTA"],
                    "ftp": round(t["FTM"] / t["FTA"] * 100, 1) if t["FTA"] else 0.0,
                    "pts": t["PTS"],
                    "reb": t["REB"],
                    "ast": t["AST"],
                    "pos": pos_map.get((team, clean_name), ""),
                    "cls": class_map.get((team, _height_player_key(clean_name)), ""),
                    "fm": 0 if adv_eligible else 1,  # 1 = unreliable ("false") minutes team
                    "ind_ortg": _adv.get("ind_ortg"),
                    # teams without reliable minutes: ORtg from estimated minutes (update_advanced_analytics: minutes
                    # only enter it through qAST), shown marked est.; None where the real one is shown
                    "ortg_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("ind_ortg_est"),
                    # and TO% (needs no minutes), a three-tier role and PRPG! (est.) from the box-score minutes estimate
                    "tov_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("tov_pct"),
                    "role_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("role_est"),
                    "usg_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("usage_est"),
                    "_u_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("usage_est"),
                    "_m_est": None if adv_eligible else (adv_map.get(clean_name) or {}).get("min_pct_est"),
                    "ind_drtg": _adv.get("ind_drtg"),
                    "efg_pct": _efg,
                    "ts_pct": _ts,
                    "usage_pct": _adv.get("usage_pct"),
                    "shot_pct": _adv.get("shot_pct"),
                    "oreb_pct": _adv.get("oreb_pct"),
                    "dreb_pct": _adv.get("dreb_pct"),
                    "tov_pct": _adv.get("tov_pct"),
                    "ast_rate": _adv.get("ast_rate"),
                    "blk_pct": _adv.get("blk_pct"),
                    "stl_pct": _adv.get("stl_pct"),
                    "ft_rate": _ftr,
                    "fc_per_40": _adv.get("fc_per_40"),
                    "fd_per_40": _adv.get("fd_per_40"),
                })
    players.sort(key=lambda x: -x["ppg"])
    return players


def load_conf_teams(stats_dir=None):
    """Load conference-only team stats with iterative opponent-adjusted ratings."""
    if stats_dir is None:
        stats_dir = STATS_DIR

    # ── Phase 1 & 2: iterative conference-only opponent adjustment ───────────
    _HCA   = 3.0   # home court advantage (pts per 100 poss)
    _REGR  = 10    # prior games at league avg to regress toward
    _DAMP  = 0.5   # blend factor with previous iteration
    _MAXITER = 100

    # Collect conference in-system game ratings for every team
    _cgr = {}  # team -> list of conference in-system game rating dicts
    for _cn, _ci in _season_confs(stats_dir).items():
        for _t in _ci["teams"]:
            _td = _find_team_stats_dir(stats_dir, _cn, _t)
            _ap = _td / "advanced_analytics.json"
            _cp = _td / "conference_stats.json"
            if not _cp.exists() or not _ap.exists():
                continue
            _adv = json.load(open(_ap))
            _gr = [g for g in _adv.get("team", {}).get("game_ratings", [])
                   if g.get("is_conference") and g.get("in_system", True)]
            if _gr:
                _cgr[_t] = _gr

    # Seed raw ratings
    _raw = {}
    for _t, _gr in _cgr.items():
        _raw[_t] = {
            "ortg": sum(g["ortg"] for g in _gr) / len(_gr),
            "drtg": sum(g["drtg"] for g in _gr) / len(_gr),
        }
    if _raw:
        _tgt_o = sum(r["ortg"] for r in _raw.values()) / len(_raw)
        _tgt_d = sum(r["drtg"] for r in _raw.values()) / len(_raw)
    else:
        _tgt_o = _tgt_d = 100.0

    _cur = {t: dict(r) for t, r in _raw.items()}
    for _ in range(_MAXITER):
        _new = {}
        for _t, _gr in _cgr.items():
            _ao, _ad = [], []
            for g in _gr:
                _opp = g.get("canonical_opponent")
                if not _opp or _opp not in _cur:
                    _ao.append(g["ortg"])
                    _ad.append(g["drtg"])
                    continue
                _ho, _hd = 0.0, 0.0
                _loc = g.get("location", "")
                if _loc == "Home":   _ho, _hd = -_HCA/2, +_HCA/2
                elif _loc == "Away": _ho, _hd = +_HCA/2, -_HCA/2
                _ao.append(g["ortg"] + _ho - _cur[_opp]["drtg"] + _tgt_d)
                _ad.append(g["drtg"] + _hd - _cur[_opp]["ortg"] + _tgt_o)
            if _ao:
                _n = len(_ao)
                _w = _n / (_n + _REGR)
                _ro = _w * sum(_ao)/_n + (1-_w) * _tgt_o
                _rd = _w * sum(_ad)/_n + (1-_w) * _tgt_d
                _new[_t] = {
                    "ortg": _DAMP*_ro + (1-_DAMP)*_cur[_t]["ortg"],
                    "drtg": _DAMP*_rd + (1-_DAMP)*_cur[_t]["drtg"],
                }
            else:
                _new[_t] = {"ortg": _tgt_o, "drtg": _tgt_d}
        # Normalize to preserve league average
        if _new:
            _avg_o = sum(r["ortg"] for r in _new.values()) / len(_new)
            _avg_d = sum(r["drtg"] for r in _new.values()) / len(_new)
            _so, _sd = _tgt_o - _avg_o, _tgt_d - _avg_d
            for _t in _new:
                _new[_t]["ortg"] += _so
                _new[_t]["drtg"] += _sd
        _max_chg = max(
            (max(abs(_new[t]["ortg"]-_cur[t]["ortg"]), abs(_new[t]["drtg"]-_cur[t]["drtg"]))
             for t in _new if t in _cur),
            default=0
        )
        _cur = _new
        if _max_chg < 0.01:
            break
    adj_ratings = _cur  # final iterative-adjusted ortg/drtg per team

    # ── Phase 3: opp_adjust and pace_adjust from conference games ─────────────
    # Uses the same regression approach as compute_sos() in update_advanced_analytics.py
    # but restricted to conference games with conference-only opponent ratings.
    def _reg_slope(pairs):
        n = len(pairs)
        if n < 5:
            return 0.0
        xs = [p[0] for p in pairs]
        ys = [p[1] for p in pairs]
        mx, my = sum(xs) / n, sum(ys) / n
        ssxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        ssxx = sum((x - mx) ** 2 for x in xs)
        return round(ssxy / ssxx, 3) if ssxx > 0 else 0.0

    conf_adjustments = {}
    for _t, _gr in _cgr.items():
        _my_net = adj_ratings[_t]["ortg"] - adj_ratings[_t]["drtg"] if _t in adj_ratings else 0
        _opp_pairs, _pace_pairs = [], []
        for g in _gr:
            if g.get("result") not in ("W", "L"):
                continue
            _opp = g.get("canonical_opponent")
            if not _opp or _opp not in adj_ratings:
                continue
            _opp_net = adj_ratings[_opp]["ortg"] - adj_ratings[_opp]["drtg"]
            _exp_margin = (_my_net - _opp_net) * 0.67
            _act_margin = _court_pts(g)[0] - _court_pts(g)[1]
            _resid = _act_margin - _exp_margin
            _opp_pairs.append((_opp_net, _resid))
            _poss = g.get("possessions", 0)
            if _poss > 0:
                _pace_pairs.append((_poss, _resid))
        conf_adjustments[_t] = {
            "opp_adjust": _reg_slope(_opp_pairs),
            "opp_adjust_n": len(_opp_pairs),
            "pace_adjust": _reg_slope(_pace_pairs),
        }

    # Center opp_adjust on the league. The raw slope = slope(actual margin vs opp
    # strength) + 0.67; because actual margins are ~1.05x as opponent-sensitive as
    # the 0.67 model assumes, the raw slope is systematically negative for almost
    # every team (96/100 in 2025-26). OPP ADJ is a *comparative* metric (red/blue
    # bars), so subtract the league-mean slope: positive = plays UP to competition
    # MORE than a typical team, negative = plays down more. Teams with <5 conf
    # games (no reliable slope) are left at 0 / neutral.
    _oa_valid = [v["opp_adjust"] for v in conf_adjustments.values() if v["opp_adjust_n"] >= 5]
    if _oa_valid:
        _oa_mean = sum(_oa_valid) / len(_oa_valid)
        for v in conf_adjustments.values():
            v["opp_adjust"] = round(v["opp_adjust"] - _oa_mean, 3) if v["opp_adjust_n"] >= 5 else 0.0

    teams = []
    for conf_name, conf_info in _season_confs(stats_dir).items():
        region = conf_info["region"]
        for team in conf_info["teams"]:
            team_dir = _find_team_stats_dir(stats_dir, conf_name, team)
            conf_path = team_dir / "conference_stats.json"
            adv_path = team_dir / "advanced_analytics.json"
            if not conf_path.exists():
                continue
            cdata = json.load(open(conf_path))
            adv = json.load(open(adv_path)) if adv_path.exists() else {"team": {}}

            gp = cdata.get("games_played", 0)
            if gp == 0:
                continue

            totals = cdata.get("totals", {})
            opp_totals = cdata.get("opponent_totals", {})
            avgs = cdata.get("averages", {})
            opp_avgs = cdata.get("opponent_averages", {})

            # Conference record
            rec = cdata.get("record", {})
            conf_rec = ""
            for k, v in rec.items():
                if "Conference" in k:
                    conf_rec = v

            # Compute advanced analytics from conference games in game_ratings
            ta = adv.get("team", {})
            conf_game_ratings = [g for g in ta.get("game_ratings", []) if g.get("is_conference")]

            # Conference ortg/drtg: iterative opponent-adjusted ratings
            if conf_game_ratings:
                in_sys = [g for g in conf_game_ratings if g.get("in_system", True)]
                ratings = in_sys if in_sys else conf_game_ratings
                # poss/tempo from raw game averages
                poss = round(sum(g.get("possessions", 0) for g in ratings) / len(ratings), 1)
                tempo_games = [g.get("tempo", 0) for g in ratings if g.get("tempo", 0) > 0]
                tempo = round(sum(tempo_games) / len(tempo_games), 1) if tempo_games else 0
                # ortg/drtg from iterative adjustment (fall back to raw avg if missing)
                _raw_o = sum(g["ortg"] for g in ratings) / len(ratings)
                _raw_d = sum(g["drtg"] for g in ratings) / len(ratings)
                _adj = adj_ratings.get(team, {})
                ortg = round(_adj.get("ortg", _raw_o), 1)
                drtg = round(_adj.get("drtg", _raw_d), 1)
            else:
                # Fallback: compute from totals
                t_poss = (totals.get("FGA", 0) - totals.get("OREB", 0)) + totals.get("TO", 0) + 0.475 * totals.get("FTA", 0)
                o_poss = (opp_totals.get("FGA", 0) - opp_totals.get("OREB", 0)) + opp_totals.get("TO", 0) + 0.475 * opp_totals.get("FTA", 0)
                avg_poss = (t_poss + o_poss) / 2 if (t_poss + o_poss) > 0 else 1
                ortg = round(totals.get("PTS", 0) / avg_poss * 100, 1) if avg_poss > 0 else 0
                drtg = round(opp_totals.get("PTS", 0) / avg_poss * 100, 1) if avg_poss > 0 else 0
                poss = (t_poss + o_poss) / 2 / gp if gp > 0 else 0
                team_min = totals.get("MIN", 0)
                tempo = round((t_poss + o_poss) / 2 / team_min * 40, 1) if team_min > 0 else 0
            net_rtg = round(ortg - drtg, 1)

            # Four Factors
            fga = totals.get("FGA", 0)
            efg_pct = round((totals.get("FGM", 0) + 0.5 * totals.get("3PM", 0)) / fga * 100, 1) if fga > 0 else 0
            tov_denom = (fga - totals.get("OREB", 0)) + totals.get("TO", 0) + 0.475 * totals.get("FTA", 0)
            tov_pct = round(totals.get("TO", 0) / tov_denom * 100, 1) if tov_denom > 0 else 0
            oreb_total = totals.get("OREB", 0) + opp_totals.get("DREB", 0)
            oreb_pct = round(totals.get("OREB", 0) / oreb_total * 100, 1) if oreb_total > 0 else 0
            ft_rate = round(avgs.get("FTA", 0) / avgs.get("FGA", 1) * 100, 1) if avgs.get("FGA", 0) > 0 else 0
            ts_denom = 2 * (avgs.get("FGA", 0) + 0.475 * avgs.get("FTA", 0))
            ts_pct = round(avgs.get("PTS", 0) / ts_denom * 100, 1) if ts_denom > 0 else 0

            # Defensive Four Factors
            ofga = opp_totals.get("FGA", 0)
            opp_efg_pct = round((opp_totals.get("FGM", 0) + 0.5 * opp_totals.get("3PM", 0)) / ofga * 100, 1) if ofga > 0 else 0
            dreb_total = totals.get("DREB", 0) + opp_totals.get("OREB", 0)
            dreb_pct = round(totals.get("DREB", 0) / dreb_total * 100, 1) if dreb_total > 0 else 0
            opp_tov_denom = (ofga - opp_totals.get("OREB", 0)) + opp_totals.get("TO", 0) + 0.475 * opp_totals.get("FTA", 0)
            opp_tov_pct = round(opp_totals.get("TO", 0) / opp_tov_denom * 100, 1) if opp_tov_denom > 0 else 0
            opp_ft_rate = round(opp_avgs.get("FTA", 0) / opp_avgs.get("FGA", 1) * 100, 1) if opp_avgs.get("FGA", 0) > 0 else 0
            opp_ts_denom = 2 * (opp_avgs.get("FGA", 0) + 0.475 * opp_avgs.get("FTA", 0))
            opp_ts_pct = round(opp_avgs.get("PTS", 0) / opp_ts_denom * 100, 1) if opp_ts_denom > 0 else 0

            teams.append({
                "team": team,
                "region": region,
                "conference": conf_name,
                "record": conf_rec,
                "conf": conf_rec,
                "gp": gp,
                "ppg": avgs.get("PTS", 0),
                "opp_ppg": opp_avgs.get("PTS", 0),
                "rpg": avgs.get("REB", 0),
                "orebpg": avgs.get("OREB", 0),
                "drebpg": avgs.get("DREB", 0),
                "apg": avgs.get("AST", 0),
                "spg": avgs.get("STL", 0),
                "bpg": avgs.get("BLK", 0),
                "topg": avgs.get("TO", 0),
                "pfpg": avgs.get("PF", 0),
                "pf_unreliable": avgs.get("PF", 0) < 5.0,
                "opp_pfpg": opp_avgs.get("PF", 0),
                "fgp": round(avgs.get("FGM", 0) / avgs.get("FGA", 1) * 100, 1) if avgs.get("FGA", 0) > 0 else 0.0,
                "twop": round((avgs.get("FGM", 0) - avgs.get("3PM", 0)) / max(avgs.get("FGA", 0) - avgs.get("3PA", 0), 1) * 100, 1) if (avgs.get("FGA", 0) - avgs.get("3PA", 0)) > 0 else 0.0,
                "tpp": round(avgs.get("3PM", 0) / avgs.get("3PA", 1) * 100, 1) if avgs.get("3PA", 0) > 0 else 0.0,
                "ftp": round(avgs.get("FTM", 0) / avgs.get("FTA", 1) * 100, 1) if avgs.get("FTA", 0) > 0 else 0.0,
                "tpa_pct": round(avgs.get("3PA", 0) / avgs.get("FGA", 1) * 100, 1) if avgs.get("FGA", 0) > 0 else 0.0,
                "ast_pct": round(avgs.get("AST", 0) / max(poss, 1) * 100, 1) if poss > 0 else 0.0,
                "ast_ratio": round(100 * avgs.get("AST", 0) / max(avgs.get("FGA", 0) + 0.475 * avgs.get("FTA", 0) + avgs.get("AST", 0) + avgs.get("TO", 0), 1), 1) if (avgs.get("FGA", 0) + avgs.get("FTA", 0)) > 0 else 0.0,
                "ast_tov": round(avgs.get("AST", 0) / max(avgs.get("TO", 0.01), 0.01), 2),
                "nst_pct": (round((avgs.get("TO", 0) - opp_avgs.get("STL", 0)) / max(poss, 0.01) * 100, 1) if avgs.get("TO", 0) > opp_avgs.get("STL", 0) and poss > 0 else None),
                "stl_to": round(avgs.get("STL", 0) / max(opp_avgs.get("TO", 0.01), 0.01), 2),
                "ts_pct": ts_pct,
                "efg_pct": efg_pct,
                "tov_pct": tov_pct,
                "ft_rate": ft_rate,
                "oreb_pct": oreb_pct,
                "luck": (lambda p=avgs.get("PTS",0), o=opp_avgs.get("PTS",0), r=conf_rec: (
                    round((lambda w,l,gp: w/gp - p**10.25/(p**10.25+o**10.25))(
                        int(r.split('-')[0]), int(r.split('-')[1]),
                        int(r.split('-')[0])+int(r.split('-')[1])
                    ), 4) if p > 0 and o > 0 and '-' in r and int(r.split('-')[0])+int(r.split('-')[1]) > 0 else 0.0
                ))(),
                "possessions": round(poss, 1),
                "ortg": ortg,
                "tempo": tempo,
                "drtg": drtg,
                "net_rtg": net_rtg,
                "opp_adjust": conf_adjustments.get(team, {}).get("opp_adjust", 0),
                "pace_adjust": conf_adjustments.get(team, {}).get("pace_adjust", 0),
                "opp_ortg": 0,  # SOS not applicable for conf-only
                "opp_drtg_sos": 0,
                "sos": 0,
                "ncsos": 0,
                # Defensive stats
                "opp_efg_pct": opp_efg_pct,
                "dreb_pct": dreb_pct,
                "opp_tov_pct": opp_tov_pct,
                "opp_ft_rate": opp_ft_rate,
                "opp_orebpg": opp_avgs.get("OREB", 0),
                "opp_drebpg": opp_avgs.get("DREB", 0),
                "opp_rpg": opp_avgs.get("REB", 0),
                "opp_apg": opp_avgs.get("AST", 0),
                "opp_topg": opp_avgs.get("TO", 0),
                "opp_spg": opp_avgs.get("STL", 0),
                "opp_bpg": opp_avgs.get("BLK", 0),
                "opp_fgp": round(opp_avgs.get("FGM", 0) / opp_avgs.get("FGA", 1) * 100, 1) if opp_avgs.get("FGA", 0) > 0 else 0.0,
                "opp_twop": round((opp_avgs.get("FGM", 0) - opp_avgs.get("3PM", 0)) / max(opp_avgs.get("FGA", 0) - opp_avgs.get("3PA", 0), 1) * 100, 1) if (opp_avgs.get("FGA", 0) - opp_avgs.get("3PA", 0)) > 0 else 0.0,
                "opp_tpp": round(opp_avgs.get("3PM", 0) / opp_avgs.get("3PA", 1) * 100, 1) if opp_avgs.get("3PA", 0) > 0 else 0.0,
                "opp_ftp": round(opp_avgs.get("FTM", 0) / opp_avgs.get("FTA", 1) * 100, 1) if opp_avgs.get("FTA", 0) > 0 else 0.0,
                "opp_tpa_pct": round(opp_avgs.get("3PA", 0) / opp_avgs.get("FGA", 1) * 100, 1) if opp_avgs.get("FGA", 0) > 0 else 0.0,
                "opp_ts_pct": opp_ts_pct,
                "opp_ast_pct": round(opp_avgs.get("AST", 0) / max(poss, 1) * 100, 1) if poss > 0 else 0.0,
                "stl_pct": round(totals.get("STL", 0) / max((opp_totals.get("FGA", 0) - opp_totals.get("OREB", 0)) + opp_totals.get("TO", 0) + 0.475 * opp_totals.get("FTA", 0), 0.1) * 100, 1),
                "blk_pct": round(totals.get("BLK", 0) / max(opp_totals.get("FGA", 1), 1) * 100, 1),
                "hkm_pct": round(
                    round(totals.get("BLK", 0) / max(opp_totals.get("FGA", 1), 1) * 100, 1) +
                    round(totals.get("STL", 0) / max((opp_totals.get("FGA", 0) - opp_totals.get("OREB", 0)) + opp_totals.get("TO", 0) + 0.475 * opp_totals.get("FTA", 0), 0.1) * 100, 1), 1),
                "pf_total": totals.get("PF", 0),
                "pf_eff": round((totals.get("STL", 0) + totals.get("BLK", 0)) / max(totals.get("PF", 0.1), 0.1), 2),
                "stl_pf": round(totals.get("STL", 0) / max(totals.get("PF", 0.1), 0.1), 2),
                "blk_pf": round(totals.get("BLK", 0) / max(totals.get("PF", 0.1), 0.1), 2),
                "totals": {
                    "FGM": totals.get("FGM", 0), "FGA": totals.get("FGA", 0),
                    "3PM": totals.get("3PM", 0), "3PA": totals.get("3PA", 0),
                    "FTM": totals.get("FTM", 0), "FTA": totals.get("FTA", 0),
                    "STL": totals.get("STL", 0), "BLK": totals.get("BLK", 0),
                },
                "opp_totals": {
                    "FGM": opp_totals.get("FGM", 0), "FGA": opp_totals.get("FGA", 0),
                    "3PM": opp_totals.get("3PM", 0), "3PA": opp_totals.get("3PA", 0),
                    "FTM": opp_totals.get("FTM", 0), "FTA": opp_totals.get("FTA", 0),
                    "STL": opp_totals.get("STL", 0), "BLK": opp_totals.get("BLK", 0),
                },
                "game_ratings": [g for g in ta.get("game_ratings", []) if g.get("is_conference")],
            })

    teams.sort(key=lambda x: -x["net_rtg"])
    return teams


_BOX_KEYS = ["FGM", "FGA", "3PM", "3PA", "FTM", "FTA", "OREB", "DREB", "REB",
             "AST", "STL", "BLK", "TO", "PF", "PTS"]


# Game splits for the chart Stats Scope (each season's splits_<key>.js, lazy): the team page's GAME_SPLITS minus the
# ones the charts already have (Full Season, Conference Only, Last 5 / 10). Quads by the Misc -> Quads rule on the
# opponent's net rank in that season's ratings (set_split_ctx).
SPLIT_KEYS = ["wins", "losses", "home", "away", "neutral", "away_neutral", "conf_wins", "conf_losses", "conf_home",
              "conf_away", "nonconf", "nonconf_wins", "nonconf_losses", "q1a", "q1", "q2", "q12", "q3", "q4"]
_SPLIT_CTX = {"ranks": {}, "n": 0}


def set_split_ctx(teams):
    pool = sorted((t for t in teams or [] if (t.get("ortg") or 0) > 0), key=lambda t: -(t.get("net_rtg") or 0))
    _SPLIT_CTX["ranks"] = {_box_norm(t["team"]): i + 1 for i, t in enumerate(pool)}
    _SPLIT_CTX["n"] = len(pool)


def _game_quad(g):
    r = _SPLIT_CTX["ranks"].get(_box_norm(g.get("canonical_opponent") or g.get("opponent") or ""))
    if not r:
        return None
    loc = g.get("location")
    loc = loc if loc in ("Home", "Away") else "Neutral"
    t = lambda h, n, a: (h if loc == "Home" else a if loc == "Away" else n) * _SPLIT_CTX["n"] / 353
    return ("1A" if r <= t(15, 25, 40) else "1" if r <= t(30, 50, 75) else "2" if r <= t(75, 100, 135)
            else "3" if r <= t(160, 200, 240) else "4")


def _in_split(k, g):
    W, L, C = g.get("result") == "W", g.get("result") == "L", bool(g.get("is_conference"))
    H, A = g.get("location") == "Home", g.get("location") == "Away"
    N = not H and not A
    if k.startswith("q"):
        q = _game_quad(g)
        return {"q1a": q == "1A", "q1": q in ("1A", "1"), "q2": q == "2", "q12": q in ("1A", "1", "2"),
                "q3": q == "3", "q4": q == "4"}[k]
    return {"wins": W, "losses": L, "home": H, "away": A, "neutral": N, "away_neutral": A or N,
            "conf_wins": C and W, "conf_losses": C and L, "conf_home": C and H, "conf_away": C and A,
            "nonconf": not C, "nonconf_wins": not C and W, "nonconf_losses": not C and L}[k]


def build_splits(stats_dir, teams):
    """{split: {"t": team rows, "p": player rows}} for the chart Stats Scope (the Last 5 / 10 builders' rows)."""
    set_split_ctx(teams)
    out = {}
    for k in SPLIT_KEYS:
        # the charts plot only qualified players (q) and no raw season totals: kept out of the file
        t = [{f: v for f, v in r.items() if f not in ("totals", "opp_totals")} for r in load_subset_teams(stats_dir, k)]
        # players' region / conference come back from their team on the page (__installSplits); whole numbers as ints
        p = [{f: (int(v) if isinstance(v, float) and v.is_integer() else v) for f, v in r.items()
              if f not in ("q", "fm", "pts", "reb", "ast", "region", "conference")}
             for r in load_subset_players(stats_dir, k) if r.get("q")]
        out[k] = {"t": t, "p": p}
    return out


def _subset_games(games, subset):
    """Pick a subset of ordered game_log entries. Playoffs = games after the last
    conference game; last5/last10 = the most recent N games; SPLIT_KEYS by result / site / conference / quad."""
    if not games:
        return []
    if subset in SPLIT_KEYS:
        return [g for g in games if g.get("result") in ("W", "L") and _in_split(subset, g)]
    # Last 5 / Last 10 stay empty until a team has played that many games this season (never padded with fewer
    # games, never last season's)
    if subset == "last5":
        return games[-5:] if len(games) >= 5 else []
    if subset == "last10":
        return games[-10:] if len(games) >= 10 else []
    if subset == "playoffs":
        last_conf = -1
        for i, g in enumerate(games):
            if g.get("is_conference"):
                last_conf = i
        return games[last_conf + 1:] if 0 <= last_conf < len(games) - 1 else []
    return []


def load_subset_teams(stats_dir=None, subset="last10"):
    """Box-derived team dataset over a game subset, recomputed from game_log
    per-game team + opponent box totals. Reliable (no minutes/model dependency):
    ratings, four factors, and per-game/per-100 box stats — the full team chart pool."""
    if stats_dir is None:
        stats_dir = STATS_DIR
    teams = []
    for conf_name, conf_info in _season_confs(stats_dir).items():
        region = conf_info["region"]
        for team in conf_info["teams"]:
            team_dir = _find_team_stats_dir(stats_dir, conf_name, team)
            gl_path = team_dir / "game_log.json"
            if not gl_path.exists():
                continue
            try:
                games = json.load(open(gl_path)).get("games", [])
            except Exception:
                continue
            sub = _subset_games(games, subset)
            if not sub:
                continue
            gp = len(sub)
            tt = {k: 0 for k in _BOX_KEYS}
            ot = {k: 0 for k in _BOX_KEYS}
            for g in sub:
                ts, os_ = g.get("team_stats") or {}, g.get("opponent_stats") or {}
                for k in _BOX_KEYS:
                    tt[k] += ts.get(k, 0) or 0
                    ot[k] += os_.get(k, 0) or 0
            poss = max(tt["FGA"] - tt["OREB"] + tt["TO"] + 0.475 * tt["FTA"], 1.0)
            opp_poss = max(ot["FGA"] - ot["OREB"] + ot["TO"] + 0.475 * ot["FTA"], 1.0)
            ortg = round(tt["PTS"] / poss * 100, 1)
            drtg = round(ot["PTS"] / opp_poss * 100, 1)
            pg = lambda v: round(v / gp, 1)

            def _shoot(t):
                return {
                    "efg": round((t["FGM"] + 0.5 * t["3PM"]) / t["FGA"] * 100, 1) if t["FGA"] else 0.0,
                    "ts": round(t["PTS"] / (2 * (t["FGA"] + 0.44 * t["FTA"])) * 100, 1) if (t["FGA"] + t["FTA"]) else 0.0,
                    "twop": round((t["FGM"] - t["3PM"]) / (t["FGA"] - t["3PA"]) * 100, 1) if (t["FGA"] - t["3PA"]) > 0 else 0.0,
                    "tpp": round(t["3PM"] / t["3PA"] * 100, 1) if t["3PA"] else 0.0,
                    "ftp": round(t["FTM"] / t["FTA"] * 100, 1) if t["FTA"] else 0.0,
                    "ftr": round(t["FTA"] / t["FGA"] * 100, 1) if t["FGA"] else 0.0,
                    "tpar": round(t["3PA"] / t["FGA"] * 100, 1) if t["FGA"] else 0.0,
                }
            sh, osh = _shoot(tt), _shoot(ot)
            teams.append({
                "team": team, "region": region, "conference": conf_name, "gp": gp,
                "ppg": pg(tt["PTS"]), "opp_ppg": pg(ot["PTS"]),
                "rpg": pg(tt["REB"]), "opp_rpg": pg(ot["REB"]),
                "orebpg": pg(tt["OREB"]), "opp_orebpg": pg(ot["OREB"]),
                "drebpg": pg(tt["DREB"]), "opp_drebpg": pg(ot["DREB"]),
                "apg": pg(tt["AST"]), "opp_apg": pg(ot["AST"]),
                "spg": pg(tt["STL"]), "opp_spg": pg(ot["STL"]),
                "bpg": pg(tt["BLK"]), "opp_bpg": pg(ot["BLK"]),
                "topg": pg(tt["TO"]), "opp_topg": pg(ot["TO"]),
                "pfpg": pg(tt["PF"]), "opp_pfpg": pg(ot["PF"]),
                "totals": tt, "opp_totals": ot,
                "possessions": round((poss + opp_poss) / 2 / gp, 1),
                "ortg": ortg, "drtg": drtg, "net_rtg": round(ortg - drtg, 1),
                "tempo": round((poss + opp_poss) / 2 / gp, 1),
                "ts_pct": sh["ts"], "efg_pct": sh["efg"], "twop": sh["twop"], "tpp": sh["tpp"], "ftp": sh["ftp"],
                "ft_rate": sh["ftr"], "tpa_pct": sh["tpar"],
                "ast_pct": round(tt["AST"] / poss * 100, 1),
                "tov_pct": round(tt["TO"] / poss * 100, 1),
                "oreb_pct": round(tt["OREB"] / (tt["OREB"] + ot["DREB"]) * 100, 1) if (tt["OREB"] + ot["DREB"]) else 0.0,
                "dreb_pct": round(tt["DREB"] / (tt["DREB"] + ot["OREB"]) * 100, 1) if (tt["DREB"] + ot["OREB"]) else 0.0,
                "stl_pct": round(tt["STL"] / opp_poss * 100, 1),
                "blk_pct": round(tt["BLK"] / ot["FGA"] * 100, 1) if ot["FGA"] else 0.0,
                "opp_ts_pct": osh["ts"], "opp_efg_pct": osh["efg"], "opp_twop": osh["twop"], "opp_tpp": osh["tpp"], "opp_ftp": osh["ftp"],
                "opp_ft_rate": osh["ftr"], "opp_tpa_pct": osh["tpar"],
                "opp_tov_pct": round(ot["TO"] / opp_poss * 100, 1),
                "opp_ast_pct": round(ot["AST"] / opp_poss * 100, 1),
            })
    teams.sort(key=lambda x: -x["net_rtg"])
    return teams


def _parse_ma(s):
    """Parse a 'made-att' box field like '3-6' -> (3.0, 6.0)."""
    try:
        a, b = str(s or "0-0").split("-")
        return float(a or 0), float(b or 0)
    except Exception:
        return 0.0, 0.0


_TEAM_BOX_CACHE = {}


def _team_boxes(season, team):
    """[(YYYYMMDD, box)] of a team's saved box scores (read once a build: the splits read them ~20 times)."""
    k = (season, team)
    if k not in _TEAM_BOX_CACHE:
        import glob as _glob, os as _os
        out = []
        for f in _glob.glob(f"{season} Teams Schedules/**/{team}/*/[0-9]*.json", recursive=True):
            try:
                out.append((_os.path.basename(_os.path.dirname(f))[:8], json.load(open(f))))
            except Exception:
                continue
        _TEAM_BOX_CACHE[k] = out
    return _TEAM_BOX_CACHE[k]


def load_subset_players(stats_dir=None, subset="last10"):
    """Box-derived player dataset over a game subset. Recomputes the
    minutes-independent box stats (per-game counting, shooting %s, eFG/TS/FT-rate,
    ratios) from the subset's box scores. Model/minutes metrics (usage, BPM, PER,
    WS) are intentionally absent here — they don't subset reliably over 5-10 games."""
    if stats_dir is None:
        stats_dir = STATS_DIR
    import glob as _glob
    season = _STATS_DIR_TO_SEASON.get(str(stats_dir), "2025-26")
    pos_map = _load_player_positions(season)
    def _dkey(yyyymmdd):
        return yyyymmdd if (yyyymmdd or "").isdigit() else ""
    players = []
    for conf_name, conf_info in _season_confs(stats_dir).items():
        region = conf_info["region"]
        for team in conf_info["teams"]:
            team_dir = _find_team_stats_dir(stats_dir, conf_name, team)
            gl_path = team_dir / "game_log.json"
            if not gl_path.exists():
                continue
            try:
                games = json.load(open(gl_path)).get("games", [])
            except Exception:
                continue
            sub = _subset_games(games, subset)
            if not sub:
                continue
            # dates of the subset games, normalized to YYYYMMDD
            want = set()
            for g in sub:
                p = (g.get("date") or "").split("/")
                if len(p) == 3:
                    want.add(f"{int(p[2]):04d}{int(p[0]):02d}{int(p[1]):02d}")
            if not want:
                continue
            # aggregate player box stats over the subset's box scores
            agg = {}
            for d8, box in _team_boxes(season, team):
                if d8 not in want:
                    continue
                roster = (box.get("teams") or {}).get(team)
                if not isinstance(roster, list):
                    continue
                for pl in roster:
                    nm = re.sub(r'^#\d+\s+', '', pl.get("name", "")).strip()
                    if not nm:
                        continue
                    st = pl.get("stats", {}) or {}
                    a = agg.setdefault(nm, {k: 0.0 for k in ["g", "MIN", "PTS", "REB", "OREB", "DREB", "AST", "STL", "BLK", "TO", "PF", "FGM", "FGA", "3PM", "3PA", "FTM", "FTA"]})
                    a["g"] += 1
                    try:
                        a["MIN"] += float(st.get("MIN", 0) or 0)
                    except Exception:
                        pass
                    for k in ["PTS", "REB", "OREB", "DREB", "AST", "STL", "BLK", "TO", "PF"]:
                        try:
                            a[k] += float(st.get(k, 0) or 0)
                        except Exception:
                            pass
                    fgm, fga = _parse_ma(st.get("FGM-A")); a["FGM"] += fgm; a["FGA"] += fga
                    tpm, tpa = _parse_ma(st.get("3PM-A")); a["3PM"] += tpm; a["3PA"] += tpa
                    ftm, fta = _parse_ma(st.get("FTM-A")); a["FTM"] += ftm; a["FTA"] += fta
            gp_sub = len(sub)
            for nm, t in agg.items():
                g = t["g"]
                if g == 0:
                    continue
                fga, fta = t["FGA"], t["FTA"]
                pg = lambda v: round(v / g, 1)
                players.append({
                    "name": _display_name(nm), "school": team, "region": region, "conference": conf_name,
                    "q": 1 if g >= max(1, gp_sub // 2) else 0,   # rotation player in the window
                    "gp": int(g), "mpg": round(t["MIN"] / g, 1) if t["MIN"] else 0,
                    "ppg": pg(t["PTS"]), "rpg": pg(t["REB"]), "orpg": pg(t["OREB"]), "drpg": pg(t["DREB"]),
                    "apg": pg(t["AST"]), "spg": pg(t["STL"]), "bpg": pg(t["BLK"]), "topg": pg(t["TO"]),
                    "fgm": t["FGM"], "fga": fga,
                    "fgp": round(t["FGM"] / fga * 100, 1) if fga else 0.0,
                    "twom": t["FGM"] - t["3PM"], "twoa": fga - t["3PA"],
                    "twop": round((t["FGM"] - t["3PM"]) / (fga - t["3PA"]) * 100, 1) if (fga - t["3PA"]) > 0 else 0.0,
                    "tpm": t["3PM"], "tpa": t["3PA"],
                    "tpp": round(t["3PM"] / t["3PA"] * 100, 1) if t["3PA"] else 0.0,
                    "tpa_rate": round(t["3PA"] / fga * 100, 1) if fga else None,
                    "ftm": t["FTM"], "fta": fta,
                    "ftp": round(t["FTM"] / fta * 100, 1) if fta else 0.0,
                    "ft_rate": round(fta / fga * 100, 1) if fga else 0.0,
                    "efg_pct": round((t["FGM"] + 0.5 * t["3PM"]) / fga * 100, 1) if fga else 0.0,
                    "ts_pct": round(t["PTS"] / (2 * (fga + 0.475 * fta)) * 100, 1) if (fga + fta) else 0.0,
                    "ast_tov": round(t["AST"] / t["TO"], 2) if t["TO"] else 0.0,
                    "stl_tov": round(t["STL"] / t["TO"], 2) if t["TO"] else 0.0,
                    "pts": t["PTS"], "reb": t["REB"], "ast": t["AST"],
                    "pos": pos_map.get((team, nm), ""), "fm": 0,
                })
    players.sort(key=lambda x: -x["ppg"])
    return players


def build_conference_four_factors(stats_dir) -> dict:
    """Aggregate team box totals by conference for the Conferences sub-tab.

    For each conference, sum raw box totals across all member teams' games,
    split into three scopes (nonconf / conf / full), then compute team and
    opponent Four Factors + ORtg/DRtg/NetRtg + W/L from the summed totals.
    Possessions use the project-standard 0.475-FTA formula. Returns
    {scope: [conf_row, ...]} sorted by net rating descending."""
    scopes = ("nonconf", "conf", "full")
    keys = ("FGM", "FGA", "3PM", "FTA", "OREB", "DREB", "TO", "PTS",
            "oFGM", "oFGA", "o3PM", "oFTA", "oOREB", "oDREB", "oTO", "oPTS", "w", "l")
    acc = {s: {} for s in scopes}
    for conf_name, conf_info in _season_confs(stats_dir).items():
        for team in conf_info["teams"]:
            team_dir = _find_team_stats_dir(stats_dir, conf_name, team)
            gl = team_dir / "game_log.json"
            if not gl.exists():
                continue
            try:
                games = json.load(open(gl)).get("games", [])
            except Exception:
                continue
            for g in games:
                ts = g.get("team_stats") or {}
                os_ = g.get("opponent_stats") or {}
                is_conf = bool(g.get("is_conference", False))
                r = g.get("result")
                # W/L is a fact regardless of box availability — count it for every
                # game so the conference record stays complete and balanced (within
                # a conference every win is a member's loss). Four-factor box totals
                # only accumulate from games that actually have usable box scores.
                usable = bool(ts) and bool(os_) and ts.get("FGA", 0) > 0
                for s in ("full", "conf" if is_conf else "nonconf"):
                    a = acc[s].setdefault(conf_name, {k: 0.0 for k in keys})
                    if r == "W":
                        a["w"] += 1
                    elif r == "L":
                        a["l"] += 1
                    if not usable:
                        continue
                    for k in ("FGM", "FGA", "3PM", "FTA", "OREB", "DREB", "TO", "PTS"):
                        a[k] += ts.get(k, 0)
                    for k, sk in (("oFGM", "FGM"), ("oFGA", "FGA"), ("o3PM", "3PM"),
                                  ("oFTA", "FTA"), ("oOREB", "OREB"), ("oDREB", "DREB"),
                                  ("oTO", "TO"), ("oPTS", "PTS")):
                        a[k] += os_.get(sk, 0)

    def pct(n, d):
        return round(n / d * 100, 1) if d else 0.0

    out = {}
    for s in scopes:
        rows = []
        for conf_name, a in acc[s].items():
            poss = a["FGA"] - a["OREB"] + a["TO"] + 0.475 * a["FTA"]
            opp_poss = a["oFGA"] - a["oOREB"] + a["oTO"] + 0.475 * a["oFTA"]
            if poss <= 0 or opp_poss <= 0:
                continue
            w, l = int(a["w"]), int(a["l"])
            g = w + l
            rows.append({
                "conf": conf_name,
                "region": CONF_REGION.get(conf_name, ""),
                "w": w, "l": l,
                "win_pct": round(w / g, 3) if g else 0.0,
                "ortg": round(a["PTS"] / poss * 100, 1),
                "drtg": round(a["oPTS"] / opp_poss * 100, 1),
                "net": round((a["PTS"] / poss - a["oPTS"] / opp_poss) * 100, 1),
                "efg": pct(a["FGM"] + 0.5 * a["3PM"], a["FGA"]),
                "orb": pct(a["OREB"], a["OREB"] + a["oDREB"]),
                "tov": pct(a["TO"], a["FGA"] + 0.475 * a["FTA"] + a["TO"]),
                "ftr": pct(a["FTA"], a["FGA"]),
                "d_efg": pct(a["oFGM"] + 0.5 * a["o3PM"], a["oFGA"]),
                "d_orb": pct(a["oOREB"], a["oOREB"] + a["DREB"]),
                "d_tov": pct(a["oTO"], a["oFGA"] + 0.475 * a["oFTA"] + a["oTO"]),
                "d_ftr": pct(a["oFTA"], a["oFGA"]),
            })
        rows.sort(key=lambda r: r["net"], reverse=True)
        out[s] = rows
    return out


def load_storylines(stats_dir=None) -> dict:
    if stats_dir is None:
        stats_dir = STATS_DIR
    # Seed each season's storylines with decayed prior-season NET ratings so
    # early-season games have a meaningful baseline instead of 0.0.
    # 2025-26 → 2024-25; 2024-25 → 2023-24; 2023-24 → 2022-23; 2022-23 → 2021-22; others → no prior.
    if stats_dir == STATS_DIR:
        prior_dir = STATS_DIR_2025
    elif stats_dir == STATS_DIR_2025:
        prior_dir = STATS_DIR_2024
    elif stats_dir == STATS_DIR_2024:
        prior_dir = STATS_DIR_2023
    elif stats_dir == STATS_DIR_2023:
        prior_dir = STATS_DIR_2022
    elif stats_dir == STATS_DIR_2022:
        prior_dir = STATS_DIR_2021
    elif stats_dir == STATS_DIR_2021:
        prior_dir = STATS_DIR_2019
    elif stats_dir == STATS_DIR_2019:
        prior_dir = STATS_DIR_1819
    elif stats_dir == STATS_DIR_1819:
        prior_dir = STATS_DIR_1718
    elif stats_dir == STATS_DIR_1718:
        prior_dir = STATS_DIR_1617
    else:
        prior_dir = None
    try:
        return build_storylines(stats_dir=stats_dir, top=100, exclude_zero_scores=True,
                                hca_points=3.0, wp_scale=10.0, prior_stats_dir=prior_dir, pbp=stats_dir == STATS_DIR)
    except Exception as e:
        print(f"  Warning: could not load storylines: {e}")
        return {}


def infer_champion(stats_dir: Path) -> str | None:
    """Infer the champion from the winner of the final dated game in the season data."""
    if stats_dir == STATS_DIR_2019:
        return None
    try:
        m = re.match(r"(\d{4})-(\d{2})", stats_dir.name)
        expected_final_year = int(m.group(1)[:2] + m.group(2)) if m else None
        by_team, team_names = _sl_load_games(stats_dir)
        games = _sl_dedupe(by_team, team_names, exclude_zero=True)
        if expected_final_year:
            games = [g for g in games if g["date_obj"].year == expected_final_year]
        if not games:
            return None
        final_date = max(g["date_obj"] for g in games)
        final_games = [g for g in games if g["date_obj"] == final_date]
        if len(final_games) != 1:
            return None
        return final_games[0].get("winner")
    except Exception:
        return None


def _player_key(name: str) -> str:
    cleaned = re.sub(r"^#\s*\d+\s+", "", str(name or "")).strip()
    cleaned = re.sub(r"\b(jr|sr|ii|iii|iv|v)\.?$", "", cleaned, flags=re.I).strip()
    return re.sub(r"[^a-z0-9]+", " ", cleaned.lower()).strip()


def _jersey(n) -> str:
    """A jersey number as worn: some box scores pad single digits ("03", "04"); 0 and 00 are their own numbers."""
    n = str(n).strip()
    return n if n in ("0", "00") else (n.lstrip("0") or "0")


def _single_zero(pairs) -> bool:
    """pairs: (player, number) for one team. True when its 00 should show as 0: box scores write some 0s as 00 (Derek
    Peterson, West LA, is #0 in some and #00 in others), so 00 stays only when a different player wears 0."""
    pairs = set(pairs)
    zero = {n for n, j in pairs if j == "0"}
    dbl = {n for n, j in pairs if j == "00"}
    return bool(dbl) and not (zero - dbl)


def _fix_double_zero_boxes(games):
    """Box score rows ("j"): 00 -> 0 for every team whose season has no separate 0."""
    seen, by_team = set(), {}
    recs = [r for r in games.values() if id(r) not in seen and not seen.add(id(r))]
    for rec in recs:
        for tn, rows in (rec.get("t") or {}).items():
            by_team.setdefault(tn, set()).update((r.get("n"), r.get("j")) for r in rows)
    fix = {tn for tn, js in by_team.items() if _single_zero(js)}
    for rec in recs:
        tables = [rec.get("t") or {}] + list((rec.get("hv") or {}).values())
        for t in tables:
            for tn, rows in t.items():
                if tn in fix:
                    for r in rows:
                        if r.get("j") == "00":
                            r["j"] = "0"


def attach_player_jerseys(players, season_dir="2025-26 Teams Schedules"):
    """Add jersey numbers to aggregate player rows from the saved box scores."""
    if not players:
        return
    schedule_root = Path(season_dir)
    if not schedule_root.exists():
        return
    jersey_by_team_player = {}
    for path in schedule_root.rglob("*.json"):
        try:
            data = json.loads(path.read_text())
        except Exception:
            continue
        teams = data.get("teams") if isinstance(data, dict) else None
        if not isinstance(teams, dict):
            continue
        for team_name, team_players in teams.items():
            if not isinstance(team_players, list):
                continue
            for row in team_players:
                raw_name = str(row.get("name", "") if isinstance(row, dict) else "")
                match = re.match(r"^(?:[A-Za-z]{1,2}\s+)?#?\s*(\d+)\s+(.+)$", raw_name.strip())
                if not match:
                    continue
                key = (team_name, _player_key(match.group(2)))
                jersey_by_team_player.setdefault(key, _jersey(match.group(1)))
    team_nums = {}
    for (team, pk), j in jersey_by_team_player.items():
        team_nums.setdefault(team, set()).add((pk, j))
    for key, j in jersey_by_team_player.items():
        if j == "00" and _single_zero(team_nums[key[0]]):
            jersey_by_team_player[key] = "0"
    for player in players:
        if not isinstance(player, dict) or player.get("jersey"):
            continue
        jersey = jersey_by_team_player.get((player.get("school"), _player_key(player.get("name"))))
        if jersey is not None:
            player["jersey"] = jersey


SEASON_DATA_DIR = "season_data"


def stamp_season_versions(page):
    """Writes each season_data file's version (the first 10 hex of its MD5) into the page's SD_VER, which the loaders
    add to the file's address (?v=...), so a browser holding an old copy fetches the new one. Run after the files are
    final (the build does; run it again after editing a season_data file by hand)."""
    import hashlib
    page = Path(page)
    ver = {f.name: hashlib.md5(f.read_bytes()).hexdigest()[:10]
           for f in sorted((page.parent / SEASON_DATA_DIR).glob("*.js"))}
    html = page.read_text(encoding="utf-8")
    new = re.sub(r"const SD_VER = \{.*?\}; // SD_VER", lambda m: "const SD_VER = " + json.dumps(ver, separators=(",", ":")) + "; // SD_VER", html, count=1)
    if new != html:
        tmp = page.with_suffix(".tmp")
        tmp.write_text(new, encoding="utf-8")
        tmp.replace(page)

# Shooting-qualification thresholds for the eFG% / TS% leaderboards and charts.
# Intent: a floor that simulates the shot volume of a typical player at the
# 50% min% standard those categories use. Derived June 2026 as the MEDIAN
# attempts per game of players in the 45-55% min% band, clean-minutes teams
# only, across all eight scraped seasons with the corrected (rescraped)
# 2018-19 data (n=750 player-seasons):
#   median FGA per game         = 6.98  -> 7.0
#   median (FGA + FTA) per game = 9.18  -> 9.2
# Recompute when a season is added: median of fga/gp and (fga+fta)/gp over
# players with 45 <= min_pct <= 55 and fm == 0 in the season player datasets.
EFG_FGA_PER_GAME_MIN = 7.0
TS_ATT_PER_GAME_MIN = 9.2


def _jc(obj):
    """Compact JSON (no whitespace) for embedding in generated HTML/JS."""
    return json.dumps(obj, separators=(",", ":"))


def _pack_rows(node):
    """Recursively pack uniform lists of dicts into a columnar form.

    A list of >=4 dicts that all share the same key order becomes
    {"__c": [keys], "__r": [[values], ...]} so the key names are stored once
    instead of once per row. The JS __unpack() helper reverses this exactly,
    so the encoding is lossless (values, nulls, and key order preserved).
    Non-uniform lists are left as plain objects.
    """
    if isinstance(node, list):
        items = [_pack_rows(x) for x in node]
        if len(items) >= 4 and all(isinstance(x, dict) and "__c" not in x for x in items):
            keys = tuple(items[0].keys())
            if all(tuple(x.keys()) == keys for x in items[1:]):
                return {"__c": list(keys), "__r": [[x[k] for k in keys] for x in items]}
        return items
    if isinstance(node, dict):
        return {k: _pack_rows(v) for k, v in node.items()}
    return node


def _jtag(name, payload):
    """Inert JSON <script> tag for a lazily-parsed dataset (__lazyData in the page)."""
    safe = payload.replace("</", "<\\/")  # a "</script>" inside the JSON must not close the tag
    return '<script type="application/json" id="data-' + name + '">' + safe + '</script>'


LINEUPS_HIDDEN = {"Moorpark"}   # teams whose lineups stay off the leaderboard (every season, every source)


def _pbp_lineup_files(season="2026-27", key="2627"):
    """compute_pbp_lineups.py's per-team files -> ({team: {s, used, total}} for the page, {filename: js}): each team's
    lineups ride in its own lazy file (season_data/lineups_<key>_<slug>.js), loaded when its Lineups opens."""
    index, files = {}, {}
    for f in sorted(Path(f"internal_data/pbp_lineups/{season}").glob("*.json")):
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        team = d.get("team")
        if not team or not d.get("units") or team in LINEUPS_HIDDEN:
            continue
        index[team] = {"s": f.stem, "used": d.get("pbpGames", 0), "total": d.get("teamGames", 0)}
        files[f"lineups_{key}_{f.stem}.js"] = f"__installLineups({json.dumps(team)}, {json.dumps(d, separators=(',', ':'))});\n"
    return index, files


def _embed(obj):
    """Serialize a dataset for embedding: columnar-packed + compact JSON."""
    return _jc(_pack_rows(obj))


def _slim_games(teams):
    """Null out per-game fields the JS side can re-derive (__fixGames).

    pace/tempo are nulled when equal to possessions, canonical_opponent when
    equal to opponent, and result when it matches the score comparison. Only
    redundant values are dropped; the rare games where these fields genuinely
    differ keep their original values.
    """
    out = []
    for t in teams or []:
        grs = t.get("game_ratings")
        if not isinstance(grs, list):
            out.append(t)
            continue
        t = dict(t)
        slim = []
        for g in grs:
            g = dict(g)
            poss = g.get("possessions")
            if poss is not None and g.get("pace") == poss:
                g["pace"] = None
            if poss is not None and g.get("tempo") == poss:
                g["tempo"] = None
            if g.get("canonical_opponent") == g.get("opponent"):
                g["canonical_opponent"] = None
            ts, os_ = g.get("team_score"), g.get("opponent_score")
            if isinstance(ts, (int, float)) and isinstance(os_, (int, float)):
                if g.get("result") == ("W" if ts > os_ else "L"):
                    g["result"] = None
            slim.append(g)
        t["game_ratings"] = slim
        out.append(t)
    return out


def _strip_conf_games(conf_teams):
    """Drop game_ratings from conference-only team records.

    Verified across all seasons: every conference game_ratings entry is an
    exact projection of the full team's game_ratings filtered to
    is_conference, so the JS side rebuilds them (__deriveConfGames) from the
    full team data instead of shipping them twice.
    """
    out = []
    for t in conf_teams or []:
        if "game_ratings" in t:
            t = {k: v for k, v in t.items() if k != "game_ratings"}
        out.append(t)
    return out


def attach_porpagatu(players, teams):
    """Attach Torvik's PORPAGATU! to player rows (field: porp).

    Implements the final 2019 formula from barttorvik.com/porpagatu.html
    verbatim, with CCC league context:
        o_adj    = avg_eff / opponents' avg defensive efficiency
        uFactor  = Usage * -0.144 + 13.023
        xORtg    = avg_eff + (ORtg - avg_eff) / uFactor * 10.143
        adjoe    = (xORtg + (Usage - 20) * slope) * o_adj
                   slope = 1.25 above 20 usage, 1.5 below
        porp     = (adjoe + (104.9 - avg_eff) - 88) * Min% * 69.4 / 500
    The 104.9 normalization / 88 replacement / 69.4 tempo constants are kept
    verbatim so CCC values land on the same scale as T-Rank's. avg_eff is the
    CCC season's mean team efficiency; SOS uses opponents' season defensive
    efficiency (in-system games). Null for players without reliable minutes.
    """
    valid = [t for t in (teams or []) if (t.get("ortg") or 0) > 0 and (t.get("drtg") or 0) > 0]
    if not valid or not players:
        for p in players or []:
            p.pop("_u_est", None); p.pop("_m_est", None)
            p["porp_est"] = None
        return
    avg_eff = sum(t["ortg"] for t in valid) / len(valid)
    drtg_by_team = {t["team"]: t["drtg"] for t in valid}
    sos = {}
    for t in valid:
        opp_des = []
        for g in t.get("game_ratings", []):
            d = drtg_by_team.get(g.get("canonical_opponent") or g.get("opponent"))
            if d:
                opp_des.append(d)
        sos[t["team"]] = (avg_eff / (sum(opp_des) / len(opp_des))) if opp_des else 1.0
    for p in players:
        ortg, usg, minp = p.get("ind_ortg"), p.get("usage_pct"), p.get("min_pct")
        if not ortg or not usg or minp is None or p.get("fm"):
            p["porp"] = None
            continue
        ufactor = usg * -0.144 + 13.023
        if ufactor <= 0:
            p["porp"] = None
            continue
        x_ortg = avg_eff + (ortg - avg_eff) / ufactor * 10.143
        slope = 1.25 if usg > 20 else 1.5
        adjoe = (x_ortg + (usg - 20) * slope) * sos.get(p["school"], 1.0)
        p["porp"] = round((adjoe + (104.9 - avg_eff) - 88.0) * (minp / 100.0) * 69.4 / 500.0, 2)
    # PRPG! (est.) for players on teams without reliable minutes: the same formula on ORtg (est.) and the box-score usage /
    # %Min estimate (update_advanced_analytics). PRPG! leans on usage x %Min, their product being the share of the team's
    # possessions he used, which needs no minutes: on 2022-23 to 2025-26's real-minutes players 0.07 off on average and
    # 23-24 of the top 24 the same each season. Kept apart from porp (porp_est) so the real-minutes leaderboards stay as they are.
    for p in players:
        ortg, usg, minp = p.get("ortg_est"), p.pop("_u_est", None), p.pop("_m_est", None)
        p["porp_est"] = None
        if p.get("porp") is not None or not ortg or not usg or not minp:
            continue
        ufactor = usg * -0.144 + 13.023
        if ufactor <= 0:
            continue
        x_ortg = avg_eff + (ortg - avg_eff) / ufactor * 10.143
        adjoe = (x_ortg + (usg - 20) * (1.25 if usg > 20 else 1.5)) * sos.get(p["school"], 1.0)
        p["porp_est"] = round((adjoe + (104.9 - avg_eff) - 88.0) * (min(minp, 100.0) / 100.0) * 69.4 / 500.0, 2)


def attach_win_shares_per(players, teams):
    """Box-score Win Shares (Off/Def/Total + per-40) and Hollinger PER.

    OWS uses Dean Oliver Points Produced / Scoring Possessions (precomputed in
    update_advanced_analytics as pprod/scposs); DWS uses individual DRtg; both
    use league/team pace + points context. PER follows Hollinger with league
    factors, pace adjustment, and normalization to a league average of 15.
    Team/league totals are summed from each player's raw box (_wsb). Null for
    fake-minutes players (unreliable minutes). The temp _wsb is removed here.
    """
    if not players:
        for p in players or []:
            p.pop("_wsb", None)
        return
    team_games = {t["team"]: (t.get("gp") or 0) for t in (teams or [])}
    team_wins = {}
    for t in (teams or []):
        m = re.match(r"(\d+)-(\d+)", str(t.get("record") or ""))
        if m:
            team_wins[t["team"]] = int(m.group(1))
    KEYS = ("MIN", "FGM", "FGA", "3PM", "FTM", "FTA", "OREB", "DREB",
            "REB", "AST", "STL", "BLK", "TO", "PF", "PTS")

    # Aggregate team + league box totals from players' raw box scores.
    team_tot, lg = {}, {k: 0.0 for k in KEYS}
    for p in players:
        b = p.get("_wsb")
        if not b or p.get("fm"):
            continue
        tt = team_tot.setdefault(p["school"], {k: 0.0 for k in KEYS})
        for k in KEYS:
            v = b.get(k) or 0
            tt[k] += v
            lg[k] += v

    def _poss(tt):
        return (tt["FGA"] - tt["OREB"]) + tt["TO"] + 0.475 * tt["FTA"]

    # Use only teams that contributed totals (non-fake-minutes) so games/poss
    # stay consistent.
    lg_games = sum(team_games.get(t, 0) for t in team_tot) or 1
    lg_poss = sum(_poss(tt) for tt in team_tot.values()) or 1.0
    lg_pts = lg["PTS"] or 1.0
    lg_pp_poss = lg_pts / lg_poss          # league points per possession
    lg_pace = lg_poss / lg_games           # league possessions per game

    # Hollinger PER league factors.
    lg_fg, lg_ft, lg_ast = lg["FGM"], lg["FTM"], lg["AST"]
    lg_fga, lg_orb, lg_tov, lg_fta = lg["FGA"], lg["OREB"], lg["TO"], lg["FTA"]
    lg_trb, lg_pf = lg["REB"], lg["PF"]
    factor = ((2.0 / 3.0) - (0.5 * (lg_ast / lg_fg)) / (2.0 * (lg_fg / lg_ft))
              if lg_fg and lg_ft else 0.0)
    _vop_den = lg_fga - lg_orb + lg_tov + 0.44 * lg_fta
    vop = lg_pts / _vop_den if _vop_den > 0 else 0.0
    drbp = (lg_trb - lg_orb) / lg_trb if lg_trb else 0.0

    aper_num = aper_den = 0.0
    for p in players:
        p["ws"] = p["ows"] = p["dws"] = p["ws40"] = p["per"] = None
        p["_aper"] = None
        b = p.get("_wsb")
        tt = team_tot.get(p["school"])
        if not b or p.get("fm") or not tt or tt["FGM"] <= 0:
            continue
        mp = b["MIN"]
        g_team = team_games.get(p["school"], 0)
        team_poss = _poss(tt)
        if mp <= 0 or g_team <= 0 or team_poss <= 0:
            continue
        tm_pace = team_poss / g_team
        # Marginal points per win = 0.32 * lgPtsPerGame * (TmPace/lgPace);
        # lgPtsPerGame = lgPP_poss * lgPace, so the lgPace terms cancel.
        mppw = 0.32 * lg_pp_poss * tm_pace

        # Win Shares. OWS baseline uses TOTAL possessions (TotPoss = 100*PProd/ORtg).
        pprod, drtg, ortg = p.get("pprod"), p.get("ind_drtg"), p.get("ind_ortg")
        if mppw > 0 and pprod is not None and drtg and ortg and ortg > 0:
            tot_poss = 100.0 * pprod / ortg
            ows = (pprod - 0.92 * lg_pp_poss * tot_poss) / mppw
            dws = ((mp / tt["MIN"]) * team_poss * (1.08 * lg_pp_poss - drtg / 100.0)) / mppw
            ws = ows + dws
            p["ows"], p["dws"], p["ws"] = round(ows, 2), round(dws, 2), round(ws, 2)
            p["ws40"] = round(ws / mp * 40.0, 3)

        # Hollinger PER (unadjusted, then pace-adjusted; normalized in pass 2)
        asum = tt["AST"] / tt["FGM"]
        pf_term = (b["PF"] * ((lg_ft / lg_pf) - 0.44 * (lg_fta / lg_pf) * vop)
                   if lg_pf else 0.0)
        uper = (1.0 / mp) * (
            b["3PM"]
            + (2.0 / 3.0) * b["AST"]
            + (2 - factor * asum) * b["FGM"]
            + b["FTM"] * 0.5 * (1 + (1 - asum) + (2.0 / 3.0) * asum)
            - vop * b["TO"]
            - vop * drbp * (b["FGA"] - b["FGM"])
            - vop * 0.44 * (0.44 + 0.56 * drbp) * (b["FTA"] - b["FTM"])
            + vop * (1 - drbp) * (b["REB"] - b["OREB"])
            + vop * drbp * b["OREB"]
            + vop * b["STL"]
            + vop * drbp * b["BLK"]
            - pf_term)
        aper = (lg_pace / tm_pace) * uper if tm_pace > 0 else uper
        p["_aper"] = aper
        aper_num += aper * mp
        aper_den += mp

    # League normalization: scale Win Shares so the league total equals total
    # team wins (the defining property of WS). Keeps the metric textbook-shaped
    # and removes the ~20% raw overshoot. PER is normalized separately (avg 15).
    total_ws = sum(p["ws"] for p in players if p.get("ws") is not None)
    total_wins = sum(team_wins.get(t, 0) for t in team_tot)
    ws_factor = (total_wins / total_ws) if total_ws > 0 and total_wins > 0 else 1.0

    lg_aper = (aper_num / aper_den) if aper_den > 0 else 0.0
    for p in players:
        ap = p.pop("_aper", None)
        if ap is not None and lg_aper > 0:
            p["per"] = round(ap * (15.0 / lg_aper), 1)
        if p.get("ws") is not None:
            mp = (p.get("_wsb") or {}).get("MIN") or 0
            p["ows"] = round(p["ows"] * ws_factor, 2)
            p["dws"] = round(p["dws"] * ws_factor, 2)
            p["ws"] = round(p["ws"] * ws_factor, 2)
            p["ws40"] = round(p["ws"] / mp * 40.0, 3) if mp > 0 else None
        p.pop("_wsb", None)
        p.pop("pprod", None)
        p.pop("scposs", None)


# ── Position-aware player similarity ────────────────────────────────────────
# The full feature space. Each player is standardized across the pool on these,
# then a POSITION-SPECIFIC weight vector defines the distance — so a PF/C is
# matched on 2P%/rebounding/rim-protection (3PA% weighted to zero), while a
# stretch PF keeps the 3-point emphasis. Pool eligibility only needs the role
# stats (_SIM_CORE_KEYS); any feature that is missing — or a shooting % below
# its attempt-volume floor — is treated as neutral (imputed to the league mean).
_SIM_FEATURES = [
    "usage_pct", "shot_pct", "ts_pct", "ind_ortg",      # volume / efficiency
    "tpa_rate", "tpp", "twop", "ft_rate", "fd_per_40",  # shot profile
    "ast_rate", "tov_pct",                              # playmaking / security
    "oreb_pct", "dreb_pct", "stl_pct", "blk_pct",       # rebounding / defense
    "min_pct",
]
_SIM_CORE_KEYS = ["usage_pct", "min_pct", "ind_ortg", "ast_rate",
                  "oreb_pct", "dreb_pct", "stl_pct", "blk_pct", "tov_pct"]
# A shooting % only counts when the player clears this many attempts per game;
# below it the % is too noisy and is treated as neutral.
_SIM_2PA_PG_MIN = 2.5
_SIM_3PA_PG_MIN = 2.5

# Per-position weights over _SIM_FEATURES. Missing keys fall back to the value
# in _SIM_DEFAULT_WEIGHTS. min_pct stays a light 0.5 tiebreaker everywhere.
_SIM_DEFAULT_WEIGHTS = {
    "usage_pct": 1.6, "shot_pct": 0.8, "ts_pct": 1.5, "ind_ortg": 1.2,
    "tpa_rate": 1.2, "tpp": 0.8, "twop": 0.8, "ft_rate": 1.0, "fd_per_40": 0.6,
    "ast_rate": 1.0, "tov_pct": 0.9, "oreb_pct": 0.8, "dreb_pct": 0.8,
    "stl_pct": 0.7, "blk_pct": 0.7, "min_pct": 0.5,
}
_SIM_POS_WEIGHTS = {
    "PG": {"ast_rate": 2.0, "tov_pct": 1.5, "usage_pct": 1.0, "stl_pct": 1.0,
           "ts_pct": 1.0, "ind_ortg": 0.8, "fd_per_40": 0.6, "tpp": 0.5,
           "twop": 0.5, "ft_rate": 0.5, "shot_pct": 0.4, "tpa_rate": 0.3,
           "dreb_pct": 0.4, "oreb_pct": 0.2, "blk_pct": 0.0, "min_pct": 0.5},
    "s-PG": {"usage_pct": 1.8, "shot_pct": 1.6, "ts_pct": 1.5, "ind_ortg": 1.2,
             "tpa_rate": 1.0, "tpp": 1.0, "ast_rate": 0.9, "ft_rate": 0.9,
             "fd_per_40": 0.8, "twop": 0.7, "tov_pct": 0.7, "stl_pct": 0.6,
             "dreb_pct": 0.3, "oreb_pct": 0.1, "blk_pct": 0.0, "min_pct": 0.5},
    "CG": {"usage_pct": 1.3, "ts_pct": 1.3, "ast_rate": 1.2, "tpp": 1.2,
           "shot_pct": 1.2, "tpa_rate": 1.0, "ind_ortg": 1.0, "tov_pct": 0.9,
           "stl_pct": 0.8, "ft_rate": 0.7, "twop": 0.7, "fd_per_40": 0.6,
           "dreb_pct": 0.4, "oreb_pct": 0.2, "blk_pct": 0.0, "min_pct": 0.5},
    "WG": {"twop": 1.4, "ts_pct": 1.4, "ft_rate": 1.3, "fd_per_40": 1.2,
           "tpa_rate": 1.0, "tpp": 1.0, "shot_pct": 1.0, "usage_pct": 1.0,
           "stl_pct": 0.9, "ind_ortg": 0.9, "dreb_pct": 0.7, "tov_pct": 0.6,
           "ast_rate": 0.5, "oreb_pct": 0.3, "blk_pct": 0.2, "min_pct": 0.5},
    "WF": {"twop": 1.3, "ts_pct": 1.3, "ft_rate": 1.2, "fd_per_40": 1.2,
           "dreb_pct": 1.1, "usage_pct": 1.0, "oreb_pct": 0.9, "ind_ortg": 0.9,
           "tpa_rate": 0.8, "tpp": 0.8, "shot_pct": 0.8, "stl_pct": 0.7,
           "tov_pct": 0.6, "ast_rate": 0.6, "blk_pct": 0.5, "min_pct": 0.5},
    "S-PF": {"tpa_rate": 1.8, "tpp": 1.4, "ts_pct": 1.4, "dreb_pct": 1.2,
             "usage_pct": 1.0, "ind_ortg": 1.0, "oreb_pct": 0.8, "twop": 0.8,
             "ft_rate": 0.8, "shot_pct": 0.7, "fd_per_40": 0.7, "blk_pct": 0.6,
             "tov_pct": 0.5, "stl_pct": 0.4, "ast_rate": 0.3, "min_pct": 0.5},
    "PF/C": {"twop": 1.8, "oreb_pct": 1.5, "dreb_pct": 1.5, "blk_pct": 1.4,
             "ts_pct": 1.2, "ft_rate": 1.1, "fd_per_40": 1.1, "usage_pct": 1.0,
             "ind_ortg": 0.9, "shot_pct": 0.7, "stl_pct": 0.4, "ast_rate": 0.3,
             "tov_pct": 0.5, "tpa_rate": 0.0, "tpp": 0.0, "min_pct": 0.5},
    "C": {"twop": 1.8, "blk_pct": 1.7, "oreb_pct": 1.7, "dreb_pct": 1.5,
          "ts_pct": 1.2, "ft_rate": 1.1, "fd_per_40": 1.1, "ind_ortg": 0.9,
          "usage_pct": 0.9, "shot_pct": 0.6, "stl_pct": 0.3, "ast_rate": 0.2,
          "tov_pct": 0.4, "tpa_rate": 0.0, "tpp": 0.0, "min_pct": 0.5},
}

# The handful of stats that DEFINE each archetype. A candidate must land within
# _SIM_BAND_STD standard deviations of the target on EVERY one of these (a hard
# band, not a soft average) before it's eligible — so the important ranges stay
# tight. Among in-band candidates, the weighted distance above ranks them; if
# too few clear the band, the least-out-of-band fill the rest. A key stat that
# is gated/missing for either player (e.g. 3P% under the attempt floor) is
# skipped for that pair rather than counted as a miss.
_SIM_BAND_STD = 0.75
_SIM_POS_KEYS = {
    "PG":   ["ast_rate", "tov_pct", "usage_pct"],
    "s-PG": ["usage_pct", "shot_pct", "ts_pct"],
    "CG":   ["usage_pct", "ast_rate", "tpp", "ts_pct"],
    "WG":   ["twop", "ft_rate", "ts_pct", "usage_pct"],
    "WF":   ["twop", "dreb_pct", "ft_rate", "usage_pct"],
    "S-PF": ["tpa_rate", "tpp", "ts_pct", "dreb_pct"],
    "PF/C": ["twop", "oreb_pct", "dreb_pct", "blk_pct", "usage_pct"],
    "C":    ["twop", "oreb_pct", "dreb_pct", "blk_pct", "usage_pct"],
}
_SIM_DEFAULT_KEYS = ["usage_pct", "ts_pct", "tpa_rate"]

# Basic-profile fallback feature space, for players whose minutes aren't
# reliably tracked (no usage%/possession-rate stats). Every stat here comes
# straight from box-score totals / per-game counts — shot profile, shooting
# efficiency, AND basic rebounding / playmaking — so these players still get a
# meaningful comp on what we DO know about them (not shooting alone). Compared
# against the full qualified pool on these same minutes-independent stats.
_SIM_SHOOT_KEYS = ["ts_pct", "efg_pct", "tpa_rate", "ft_rate",
                   "orpg", "drpg", "apg", "topg", "spg", "bpg"]
_SIM_SHOOT_WEIGHTS = {"ts_pct": 1.4, "efg_pct": 1.0, "tpa_rate": 1.5, "ft_rate": 1.0,
                      "orpg": 1.2, "drpg": 1.2, "apg": 1.3, "topg": 1.0,
                      "spg": 0.8, "bpg": 0.9}
_SIM_SHOOT_MIN_FGA = 50  # volume floor so percentages are stable
# Candidate pool (who can be a neighbor) stays at min_pct >= 30. Targets (who
# get a comp list) are eligible down to this floor — but, like KenPom, deep
# bench players (under 10% of minutes) get no comps at all.
_SIM_TARGET_MIN_PCT = 10


# ---- Player badges (2026-27): what a player does best this season, statewide ----
# Skill badges: gold for the top 1% of qualified players (the leaderboard's q), silver for the top 3%, on a stat
# pulled toward the state's average by a few attempts' worth of it (so a hot first week doesn't earn Sniper).
# Rating badges (one metal each) from PRPG! (PORPAGATU!, among qualified players): All-State (top 10 in the state),
# All-Conference (top 5 in his conference and the state's top 25%, not All-State); Offensive Engine / Defensive Anchor from OBPM / DBPM (top
# 10, not All-State: PRPG! has no offense / defense split). Roles: Indispensable (top 10 in the state in his share of
# his team's win shares) and Glue Guy (the tracker's Glue guy label, export_ratings.glue_guys: usage under 17% and
# top 30% of the state in 3+ of OR%, DR%, Stl%, Blk%, assist rate). Fake-minutes teams (no real minutes): players
# qualify with half the team's games and 4+ points or 3+ rebounds a game, and every minutes-based badge comes from
# box-score stand-ins placed on the real stat's scale by percentile (qmap): Game Score a game for PRPG!, its offensive
# / defensive parts for OBPM / DBPM, share of the team's Game Score for share of win shares, per-game rebounds /
# steals / blocks and assists per possession used for the rates. Those badges carry a third element 1 ("est."). p["bdg"] = [[code, 2 gold / 1 silver], ...].
BADGE_SKILLS = ("scorer", "sniper", "finisher", "icewater", "floorgen", "glass", "pickpocket", "rimprot", "greenlight")


HOF_MIN_GP = 20   # a Hall of Fame season needs this many games: a solid sample that won't swing
HOF_SHARE = 0.03  # Hall of Fame: the top 3% of player-seasons ever for each badge, every season since 2017-18 pooled
TIERS = ((0.03, 3), (0.07, 2), (0.15, 1))   # skill badges this season: Gold top 3%, Silver top 7%, Bronze top 15%
RANK_TIERS = ((10, 3), (25, 2), (50, 1))    # rank badges: Gold top 10, Silver 11-25, Bronze 26-50


def _badge_values(players):
    """{badge: value(p)} for one season's real-minutes qualified players, the stats the badges rank (each season's own
    league averages and spreads), for the Hall of Fame pool."""
    real = [p for p in players if p.get("q") and p.get("gp") and not p.get("fm")]
    if not real:
        return real, {}
    tot = lambda k: sum(p.get(k) or 0 for p in real)
    lg3 = tot("tpm") / tot("tpa") if tot("tpa") else 0.32
    lg2 = tot("twom") / tot("twoa") if tot("twoa") else 0.48
    lgf = tot("ftm") / tot("fta") if tot("fta") else 0.68
    est = lambda m, a, lg, k: (m + k * lg) / (a + k)

    def z(k):
        v = [p[k] for p in real if p.get(k) is not None]
        if len(v) < 5:
            return lambda p: None
        m = sum(v) / len(v)
        sd = (sum((x - m) ** 2 for x in v) / len(v)) ** 0.5 or 1
        return lambda p: None if p.get(k) is None else (p[k] - m) / sd
    za, zt, zo, zd = z("ast_rate"), z("tov_pct"), z("oreb_pct"), z("dreb_pct")
    # The All-State rating: PRPG! and BPM blended (each as a z-score among the season's real-minutes qualified
    # players, half each); PRPG! alone for a player without a BPM yet
    zpo, zbp = z("porp"), z("bpm")
    rating = lambda p: None if zpo(p) is None else (zpo(p) + zbp(p)) / 2 if zbp(p) is not None else zpo(p)
    team_ws, n_pos = {}, {}
    for p in players:
        team_ws[p["school"]] = team_ws.get(p["school"], 0) + max(p.get("ws") or 0, 0)
        n_pos[p["school"]] = n_pos.get(p["school"], 0) + ((p.get("ws") or 0) > 0)
    vol3 = lambda p: (p.get("tpa") or 0) >= 10 and (p.get("tpa") or 0) / p["gp"] >= 2
    vol2 = lambda p: (p.get("twoa") or 0) >= 10 and (p.get("twoa") or 0) / p["gp"] >= 3
    volf = lambda p: (p.get("fta") or 0) >= 10 and (p.get("fta") or 0) / p["gp"] >= 2
    return real, {
        "scorer": lambda p: p.get("ppg"),
        "sniper": lambda p: est(p["tpm"], p["tpa"], lg3, 25) if vol3(p) else None,
        "finisher": lambda p: est(p["twom"], p["twoa"], lg2, 25) if vol2(p) else None,
        "icewater": lambda p: est(p["ftm"], p["fta"], lgf, 20) if volf(p) else None,
        "floorgen": lambda p: None if za(p) is None or zt(p) is None else za(p) - 0.5 * zt(p),
        "glass": lambda p: None if zo(p) is None or zd(p) is None else (zo(p) + zd(p)) / 2,
        "pickpocket": lambda p: p.get("stl_pct"),
        "rimprot": lambda p: p.get("blk_pct"),
        "greenlight": lambda p: p.get("shot_pct"),   # %Shots: his share of the team's shots while he's on the floor
        "allstate": rating,
        "engine": lambda p: p.get("obpm"),
        "anchor": lambda p: p.get("dbpm"),
        # (a team needs 4+ players with positive win shares: a box with one player's minutes can hand him 100%)
        "indisp": lambda p: p["ws"] / team_ws[p["school"]] if (p.get("ws") or 0) > 0 and team_ws.get(p["school"]) and n_pos[p["school"]] >= 4 else None,
    }


GLUE_KEYS = ("oreb_pct", "dreb_pct", "stl_pct", "blk_pct", "ast_rate")


def _hof_bars(history):
    """The Hall of Fame bars: for each badge, the top HOF_SHARE of player-seasons ever, every season since 2017-18
    pooled (real-minutes, qualified, HOF_MIN_GP+ games), as if all those players were in one pool. Glue Guy: the top
    HOF_SHARE of glue scores (his five rates' average percentile in the pooled seasons) among low-usage (under 17%)
    player-seasons."""
    import bisect
    pooled, rows = {}, []
    for season in history:
        real, vals = _badge_values(season)
        for p in real:
            if p["gp"] < HOF_MIN_GP:
                continue
            for code, fn in vals.items():
                v = fn(p)
                if v is not None:
                    pooled.setdefault(code, []).append(v)
            if (p.get("min_pct") or 0) >= 30:
                rows.append(p)
    bars = {}
    for code, v in pooled.items():
        v.sort(reverse=True)
        bars[code] = v[max(1, round(HOF_SHARE * len(v))) - 1]
    dist = {k: sorted(p[k] for p in rows if p.get(k) is not None) for k in GLUE_KEYS}
    bars["_glue_dist"] = dist
    gs = sorted((glue_score(p, dist) for p in rows if (p.get("usage_pct") or 99) < 17), reverse=True)
    gs = [g for g in gs if g is not None]
    bars["glue"] = gs[max(1, round(HOF_SHARE * len(gs))) - 1] if gs else None
    return bars


def glue_score(p, dist):
    """A Glue Guy's dirty work in one number: the average percentile of his OR%, DR%, Stl%, Blk% and assist rate
    among every season pooled."""
    import bisect
    if any(p.get(k) is None or not dist.get(k) for k in GLUE_KEYS):
        return None
    return sum(bisect.bisect_right(dist[k], p[k]) / len(dist[k]) for k in GLUE_KEYS) / len(GLUE_KEYS)


ALL_STATE_GOLD, ALL_STATE_SILVER = 24, 14     # the CCCMBCA's 2025-26 All-State: 24 first team, 14 honorable mention
ALL_STATE_TEAM_W = 0.4                        # the team's strength in the All-State / All-Conference rating
# All-Conference by conference place (the last number repeats down the standings), fitted on the real 2025-26
# WSC North, PCAC, Orange Empire and Inland Empire teams (111 picks for their 109, 78 of them real honorees; 36 of 50
# first-teamers right): first team (Gold) 4 / 3 / 3 / 2 / 2 / 1, second team (Silver) 2 / 2 / 1 / 1 / 1 / 1 / 0,
# honorable mention (Bronze) 2 / 1 / 1 / 1 / 1 / 0
ALL_CONF_FIRST = (4, 3, 3, 2, 2, 1)
ALL_CONF_SECOND = (3, 2, 2, 1, 1, 1, 0)     # second team, honorable mentions rolled in: with conference-only stats, on the real
                                            # 2025-26 WSC North, PCAC, OEC, IEAC and Coast-North teams 136 picks for their 132,
                                            # 99 real honorees, 49 of 67 first-teamers right
CONF_ABBR = {"WSC North": "WSC North", "WSC South": "WSC South", "Pacific Coast Athletic": "PCAC",
             "Orange Empire Athletic": "OEC", "Inland Empire Athletic": "IEAC", "South Coast-North": "SCC North",
             "South Coast-South": "SCC South", "Coast-North": "Coast North", "Coast-South": "Coast South",
             "Bay Valley": "BVC", "Big Eight": "Big 8", "Central Valley": "CVC", "Golden Valley": "GVC"}


def _conf_places(teams):
    """{team: its place in its conference (0 = 1st)}: by conference win % (then overall win %, then net) once every team
    in the conference has 3+ conference games, by overall win % (then net) until then."""
    def pct(rec):
        try:
            w, l = (int(x) for x in str(rec or "0-0").split("-")[:2])
        except ValueError:
            return 0.0, 0
        return (w / (w + l) if w + l else 0.0), w + l
    by = {}
    for t in teams:
        if t.get("conference"):
            by.setdefault(t["conference"], []).append(t)
    out = {}
    for ts in by.values():
        conf_on = all(pct(t.get("conf"))[1] >= 3 for t in ts)
        key = (lambda t: (pct(t.get("conf"))[0], pct(t.get("record"))[0], t.get("net_rtg") or 0)) if conf_on else \
              (lambda t: (pct(t.get("record"))[0], t.get("net_rtg") or 0))
        for i, t in enumerate(sorted(ts, key=key, reverse=True)):
            out[t["team"]] = i
    return out


def attach_badges(players, history=(), teams=None, conf_players=None, conf_teams=None):
    """history: the earlier seasons' player lists (the Hall of Fame pool, with this one); teams: the season's team rows
    (records and nets, for the All-Conference standings); conf_players / conf_teams: the conference-only lines, for
    the All-Conference teams and the conference awards."""
    import bisect
    for p in players:
        p.pop("bdg", None)
    games = {}
    for p in players:
        games[p["school"]] = max(games.get(p["school"], 0), p.get("gp") or 0)
    real = [p for p in players if p.get("q") and p.get("gp") and not p.get("fm")]
    # Fake-minutes teams: their minutes bar means nothing, so a player there qualifies the way the labels' low-info
    # rule has it: half his team's games, and 4+ points or 3+ rebounds a game
    fmq = [p for p in players if p.get("fm") and p.get("gp") and p["gp"] >= 0.5 * games[p["school"]]
           and ((p.get("ppg") or 0) >= 4 or (p.get("rpg") or 0) >= 3)]
    q = real + fmq
    if not real:
        return
    tot = lambda k: sum(p.get(k) or 0 for p in q)
    lg3 = tot("tpm") / tot("tpa") if tot("tpa") else 0.32
    lg2 = tot("twom") / tot("twoa") if tot("twoa") else 0.48
    lgf = tot("ftm") / tot("fta") if tot("fta") else 0.68
    est = lambda m, a, lg, k: (m + k * lg) / (a + k)

    def z(pool, val):
        v = [val(p) for p in pool if val(p) is not None]
        if len(v) < 5:
            return lambda p: None
        m = sum(v) / len(v)
        sd = (sum((x - m) ** 2 for x in v) / len(v)) ** 0.5 or 1
        return lambda p: None if val(p) is None else (val(p) - m) / sd
    key = lambda k: lambda p: p.get(k)
    mins = [p for p in real]
    za, zt, zo, zd = z(mins, key("ast_rate")), z(mins, key("tov_pct")), z(mins, key("oreb_pct")), z(mins, key("dreb_pct"))
    # Box-score stand-ins for the minutes-based numbers (fake-minutes teams): per game, or per possession he uses
    pg = lambda p, k: (p.get(k) or 0) / p["gp"]
    used = lambda p: pg(p, "fga") + 0.44 * pg(p, "fta") + (p.get("topg") or 0)
    astr = lambda p: (p.get("apg") or 0) / used(p) if used(p) > 1 else None
    tor = lambda p: (p.get("topg") or 0) / used(p) if used(p) > 1 else None
    gs_off = lambda p: ((p.get("ppg") or 0) + 0.4 * pg(p, "fgm") - 0.7 * pg(p, "fga") - 0.4 * (pg(p, "fta") - pg(p, "ftm"))
                        + 0.7 * (p.get("orpg") or 0) + 0.7 * (p.get("apg") or 0) - (p.get("topg") or 0))
    gs_def = lambda p: 0.3 * (p.get("drpg") or 0) + (p.get("spg") or 0) + 0.7 * (p.get("bpg") or 0)
    gs = lambda p: gs_off(p) + gs_def(p)   # Game Score a game (fouls aside: not kept per player)

    def qmap(pool, src, dst):
        """Places a box-score stand-in on a minutes-based stat's scale: his share of the real-minutes players at or below
        his stand-in, read off the same share of their real stat."""
        pairs = [p for p in pool if src(p) is not None and dst(p) is not None]
        sv, dv = sorted(src(p) for p in pairs), sorted(dst(p) for p in pairs)

        def f(x):
            if x is None or not sv:
                return None
            k = bisect.bisect_right(sv, x)
            return dv[min(len(dv) - 1, max(0, k - 1))] if k else dv[0] - 1e-6
        return f
    zor, zdr = z(mins, key("orpg")), z(mins, key("drpg"))
    zas, ztr = z(mins, astr), z(mins, tor)
    fg_real = lambda p: None if za(p) is None or zt(p) is None else za(p) - 0.5 * zt(p)
    gl_real = lambda p: None if zo(p) is None or zd(p) is None else (zo(p) + zd(p)) / 2
    fg_box = lambda p: None if zas(p) is None or ztr(p) is None else zas(p) - 0.5 * ztr(p)
    gl_box = lambda p: None if zor(p) is None or zdr(p) is None else (zor(p) + zdr(p)) / 2
    fga_pg = lambda p: (p.get("fga") or 0) / p["gp"] if p.get("gp") else None   # Green Light's stand-in: shots a game
    stand = {"floorgen": qmap(mins, fg_box, fg_real), "glass": qmap(mins, gl_box, gl_real),
             "pickpocket": qmap(mins, key("spg"), key("stl_pct")), "rimprot": qmap(mins, key("bpg"), key("blk_pct")),
             "greenlight": qmap(mins, fga_pg, key("shot_pct"))}
    box_in = {"floorgen": fg_box, "glass": gl_box, "pickpocket": key("spg"), "rimprot": key("bpg"), "greenlight": fga_pg}
    estd = set()   # (player, badge) given on a stand-in

    def rate(code, real_val):
        return lambda p: stand[code](box_in[code](p)) if p.get("fm") else real_val(p)
    skill = {
        "scorer": (q, key("ppg")),
        "sniper": ([p for p in q if (p.get("tpa") or 0) >= 10 and (p.get("tpa") or 0) / p["gp"] >= 2],
                   lambda p: est(p["tpm"], p["tpa"], lg3, 25)),
        "finisher": ([p for p in q if (p.get("twoa") or 0) >= 10 and (p.get("twoa") or 0) / p["gp"] >= 3],
                     lambda p: est(p["twom"], p["twoa"], lg2, 25)),
        "icewater": ([p for p in q if (p.get("fta") or 0) >= 10 and (p.get("fta") or 0) / p["gp"] >= 2],
                     lambda p: est(p["ftm"], p["fta"], lgf, 20)),
        "floorgen": (q, rate("floorgen", fg_real)),
        "glass": (q, rate("glass", gl_real)),
        "pickpocket": (q, rate("pickpocket", key("stl_pct"))),
        "rimprot": (q, rate("rimprot", key("blk_pct"))),
        "greenlight": (q, rate("greenlight", key("shot_pct"))),
    }
    out = {id(p): [] for p in players}
    bars = _hof_bars(list(history) + [players])
    _, own = _badge_values(players)

    def hof(p, code):   # Hall of Fame: his season against every season pooled, real minutes and HOF_MIN_GP+ games only
        if p.get("fm") or not p.get("q") or (p.get("gp") or 0) < HOF_MIN_GP or code not in bars or code not in own:
            return False
        v = own[code](p)
        return v is not None and v >= bars[code]

    TEAMS_PICKED = ("allstate", "allconf")     # fixed-size teams: Hall of Fame level only raises a first-teamer
    def give(p, code, tier, stand_in=False):
        if hof(p, code) and (code not in TEAMS_PICKED or tier >= 3):
            tier = 4
        out[id(p)].append([code, tier, 1] if stand_in else [code, tier])

    def place(pool, val, est):
        """[(player, place)], n: players on real numbers ranked among themselves (place 0 = best); a player on an
        estimate (est) gets the place his value would take among them, without pushing anyone down."""
        base = sorted([p for p in pool if not est(p) and val(p) is not None], key=lambda p: -val(p))
        neg = [-val(p) for p in base]
        items = [(p, i) for i, p in enumerate(base)]
        items += [(p, bisect.bisect_left(neg, -val(p))) for p in pool if est(p) and val(p) is not None]
        return items, len(base)

    def award(pool, val, code):   # skill badges: Gold / Silver / Bronze by share of the season's real-number players
        items, n = place(pool, val, lambda p: p.get("fm") and code in stand)
        for p, i in items:
            tier = next((t for share, t in TIERS if i < max(1, round(share * n))), 0)
            if tier:
                give(p, code, tier, p.get("fm") and code in stand)

    def award_rank(pool, val, code, skip=()):   # rank badges: top 10 / 25 / 50 among the real-minutes players
        items, _ = place([p for p in pool if id(p) not in skip], val, lambda p: p.get("fm"))
        for p, i in items:
            tier = next((t for top, t in RANK_TIERS if i < top), 0)
            if tier:
                give(p, code, tier, p.get("fm"))
    for code in BADGE_SKILLS:
        award(*skill[code], code)
    # All-State, the CCCMBCA's shape (2025-26: 24 first team, 14 honorable mention, a Player of the Year North and
    # South), on the PRPG! + BPM blend (a fake-minutes player's Game Score placed on PRPG!): Gold = 24, each
    # conference's best first, then the best of the rest statewide; Silver = the next 14; Player of the Year = the
    # best in each region. No Bronze.
    # A fake-minutes player is ranked among the fake-minutes players by Game Score a game, then given the PRPG! at the same
    # percentile of the real-minutes players (reading his Game Score straight onto PRPG! inflated them: heavy-minute
    # stars; 24 of our 38 2025-26 picks against 12 of the real 38)
    real_porp = sorted(p["porp"] for p in real if p.get("porp") is not None)
    fm_gs = sorted(gs(p) for p in fmq)
    def est_porp(p):
        if p.get("porp_est") is not None:   # the real PRPG! formula on ORtg (est.) and the box-score minutes estimate
            return p["porp_est"]
        if not real_porp or not fm_gs:   # seasons without it (past seasons keep the Game Score stand-in)
            return None
        frac = bisect.bisect_right(fm_gs, gs(p)) / len(fm_gs)
        return real_porp[min(len(real_porp) - 1, max(0, int(frac * len(real_porp)) - 1))]
    rating = own.get("allstate") or (lambda p: None)
    # ...and his team's strength (its net rating as a z-score among the teams) counts ALL_STATE_TEAM_W: voters pick
    # players from good teams (2025-26: fake-minutes teams, mostly weaker programs, had 12 of the 38)
    tnet = {t["team"]: t.get("net_rtg") for t in (teams or []) if t.get("net_rtg") is not None}
    tv = list(tnet.values())
    tm, tsd = (sum(tv) / len(tv), (sum((x - sum(tv) / len(tv)) ** 2 for x in tv) / len(tv)) ** 0.5 or 1) if tv else (0, 1)
    tz = lambda p: (tnet[p["school"]] - tm) / tsd if p["school"] in tnet else 0
    R0 = lambda p: rating({"porp": est_porp(p)}) if p.get("fm") else rating(p)
    R = lambda p: None if R0(p) is None else (1 - ALL_STATE_TEAM_W) * R0(p) + ALL_STATE_TEAM_W * tz(p)
    cand = sorted([p for p in q if R(p) is not None], key=lambda p: -R(p))
    # All-State first team: each conference's Player of the Year (its guaranteed spot; a conference without one yet:
    # its best by this rating), then the best of the rest to ALL_STATE_GOLD; honorable mention the next ALL_STATE_SILVER.
    # Picked once the conference awards are (pick_allstate below).
    allstate = set()
    def pick_allstate(cpoys):
        gold = [full[k] for k in sorted(cpoys) if k in full]
        confs = {p.get("conference") for p in gold}
        for p in cand:
            if p.get("conference") not in confs:
                confs.add(p.get("conference"))
                gold.append(p)
        gold += [p for p in cand if p not in gold][:max(0, ALL_STATE_GOLD - len(gold))]
        ids = {id(p) for p in gold}
        for p in gold:
            give(p, "allstate", 3, p.get("fm"))
        for p in [p for p in cand if id(p) not in ids][:ALL_STATE_SILVER]:
            give(p, "allstate", 2, p.get("fm"))
        allstate.update(ids)
    for region in ("North", "South"):
        best = next((p for p in cand if p.get("region") == region), None)
        if best:
            give(best, "poy", 3, best.get("fm"))
    # Conference honors from CONFERENCE-ONLY stats (conf_players): none for a conference until it has played
    # conference games. Rating: conference PRPG! as a z-score among the real-minutes players (a fake-minutes player: the
    # PRPG! at his Game Score percentile among the fake-minutes players) and his team's conference net, half each.
    # Fitted on the real 2025-26 awards (WSC North, PCAC, Orange Empire, Inland Empire): Player of the Year our #1 in
    # three of four, #2 in the fourth; Offensive POY (conference points a game) #1 and #3; Defensive POY #4 to #8.
    full = {(p["name"], p["school"]): p for p in players}
    cq = []
    if conf_players:
        cg = {}
        for p in conf_players:
            cg[p["school"]] = max(cg.get(p["school"], 0), p.get("gp") or 0)
        cq = [p for p in conf_players if p.get("gp") and (p["name"], p["school"]) in full and p["gp"] >= 0.5 * cg[p["school"]]
              and ((p.get("min_pct") or 0) >= 30 if not p.get("fm") else ((p.get("ppg") or 0) >= 4 or (p.get("rpg") or 0) >= 3))]
    if cq:
        creal = [p for p in cq if not p.get("fm") and p.get("porp") is not None]
        zc = lambda vals: (lambda v, m, sd: (lambda x: None if x is None else (x - m) / sd))(
            vals, sum(vals) / len(vals), (sum((x - sum(vals) / len(vals)) ** 2 for x in vals) / len(vals)) ** 0.5 or 1) if vals else (lambda x: None)
        c_porp = sorted(p["porp"] for p in creal)
        c_fm = sorted(gs(p) for p in cq if p.get("fm"))
        def cporp(p):
            if not p.get("fm"):
                return p.get("porp")
            if p.get("porp_est") is not None:
                return p["porp_est"]
            if not c_porp or not c_fm:
                return None
            fr = bisect.bisect_right(c_fm, gs(p)) / len(c_fm)
            return c_porp[min(len(c_porp) - 1, max(0, int(fr * len(c_porp)) - 1))]
        zpc = zc(c_porp)
        ctn = {t["team"]: t.get("net_rtg") or 0 for t in (conf_teams or [])}
        ctd = {t["team"]: t.get("drtg") or 0 for t in (conf_teams or [])}
        zcn, zcd = zc(list(ctn.values())), zc(list(ctd.values()))
        CR = lambda p: None if zpc(cporp(p)) is None else 0.5 * zpc(cporp(p)) + 0.5 * (zcn(ctn.get(p["school"], 0)) or 0)
        zk = {k: zc([p[k] for p in creal if p.get(k) is not None]) for k in ("ppg", "spg", "bpg", "drpg", "ind_drtg")}
        zv = lambda p, k: zk[k](p.get(k)) or 0
        DEF = lambda p: (zv(p, "spg") + zv(p, "bpg") + 0.5 * zv(p, "drpg") - (zv(p, "ind_drtg") if not p.get("fm") else 0)
                         - 1.5 * (zcd(ctd.get(p["school"], 0)) or 0))
        bench = lambda p: (lambda f: f.get("gp") and (f.get("gs") or 0) <= 0.35 * f["gp"])(full[(p["name"], p["school"])])
        def award(code, ps, val, conf, est=True):   # est: the pick leans on a fake-minutes estimate (not points a game)
            ps = [p for p in ps if val(p) is not None]
            if ps:
                w = max(ps, key=val)
                out[id(full[(w["name"], w["school"])])].append([code, 3, 1 if est and w.get("fm") else 0, CONF_ABBR.get(conf, conf)])
                return w
        by_conf = {}
        for p in cq:
            by_conf.setdefault(p.get("conference"), []).append(p)
        # Player of the Year: the best player (conference PRPG!) on the conference champion: the best conference win %
        # (co-champions share it: the best player among them); before conference play, the conference's 1st place
        _pl = _conf_places(teams or [])
        def _cwp(team):
            row = next((x for x in (teams or []) if x["team"] == team), {})
            try:
                w, l = (int(x) for x in str(row.get("conf") or "0-0").split("-")[:2])
            except ValueError:
                return None
            return w / (w + l) if w + l else None
        IND = lambda p: zpc(cporp(p))
        cpoys = set()
        for conf, ps in by_conf.items():
            wps = {p["school"]: _cwp(p["school"]) for p in ps}
            top = max([w for w in wps.values() if w is not None], default=None)
            champs = set(_h2h_break([s for s, w in wps.items() if top is not None and w == top], teams or [])) or \
                     {p["school"] for p in ps if _pl.get(p["school"]) == 0}
            poy = award("cpoy", [p for p in ps if p["school"] in champs] or ps, IND, conf)
            if poy:
                cpoys.add((poy["name"], poy["school"]))
            rest = [p for p in ps if p is not poy]
            award("copoy", rest, lambda p: p.get("ppg"), conf, est=False)
            award("cdpoy", rest, DEF, conf)
            award("c6moy", [p for p in rest if bench(p)], CR, conf)
        pick_allstate(cpoys)
        # All-Conference: first team (Gold) and second team (Silver, the honorable mentions rolled in), so many from each
        # team by its conference place (ALL_CONF_*), each team's best by the same rating. A Gold All-State fills his
        # team's spot but shows All-State, not both. The conference Player of the Year stands above the teams: he takes
        # no spot, which goes to the next player on his team.
        places = _conf_places(teams or [])
        by_team = {}
        for p in cq:
            if CR(p) is not None and (p["name"], p["school"]) not in cpoys:
                by_team.setdefault(p["school"], []).append(p)
        for team, ps in by_team.items():
            pl = places.get(team)
            if pl is None:
                continue
            at = lambda L: L[min(pl, len(L) - 1)]
            n1, n2 = at(ALL_CONF_FIRST), at(ALL_CONF_SECOND)
            for i, p in enumerate(sorted(ps, key=lambda p: -CR(p))[:n1 + n2]):
                fp = full[(p["name"], p["school"])]
                if id(fp) not in allstate:
                    give(fp, "allconf", 3 if i < n1 else 2, p.get("fm"))
    if not allstate:
        pick_allstate(set())
    # Offensive Engine / Defensive Anchor: OBPM / DBPM; a fake-minutes player's offensive / defensive Game Score on it
    for k, code, part in (("obpm", "engine", gs_off), ("dbpm", "anchor", gs_def)):
        has = [p for p in players if p.get(k) is not None and p.get("gp") and not p.get("fm")]
        on = qmap(has, part, key(k))
        val = lambda p: on(part(p)) if p.get("fm") else p.get(k)
        award_rank(has + fmq, val, code, allstate)
    # Indispensable: his share of his team's win shares; a fake-minutes player's share of his team's Game Score on it
    team_ws, team_gs = {}, {}
    for p in players:
        if p.get("gp"):
            team_ws[p["school"]] = team_ws.get(p["school"], 0) + max(p.get("ws") or 0, 0)
            team_gs[p["school"]] = team_gs.get(p["school"], 0) + max(gs(p) * p["gp"], 0)
    ws_sh = own.get("indisp") or (lambda p: None)
    gs_sh = lambda p: max(gs(p) * p["gp"], 0) / team_gs[p["school"]] if team_gs.get(p["school"]) else None
    ws_of = qmap(real, gs_sh, ws_sh)
    sv = lambda p: ws_of(gs_sh(p)) if p.get("fm") else ws_sh(p)
    award_rank(q, sv, "indisp")
    try:   # Glue Guy = the Glue guy label, decided by the label's own rule
        import export_ratings as _er
        rk = {}
        _er.glue_guys(players, rk)
        gq = [x for x in players if (x.get("min_pct") or 0) >= 30 and x.get("gp")]
        gsv = {k: sorted(x[k] for x in gq if x.get(k) is not None) for k in GLUE_KEYS}
        gpct = lambda x, k: bisect.bisect_right(gsv[k], x[k]) / len(gsv[k]) if x.get(k) is not None and gsv[k] else 0
        for p in players:
            if "Glue guy" in rk.get((p["name"], p["school"]), {}).get("roles", []):
                n = sum(gpct(p, k) >= 0.70 for k in GLUE_KEYS)   # how many of the five: 3 Bronze, 4 Silver, 5 Gold
                tier = 3 if n >= 5 else 2 if n == 4 else 1
                gsc = glue_score(p, bars.get("_glue_dist") or {})
                if (not p.get("fm") and (p.get("gp") or 0) >= HOF_MIN_GP and bars.get("glue") is not None
                        and gsc is not None and gsc >= bars["glue"]):
                    tier = 4   # the all-time top 3% of glue seasons
                out[id(p)].append(["glue", tier])
    except Exception as err:
        print(f"  badges: no Glue Guy ({err})")
    # ...and on a fake-minutes team the same rule on box-score stand-ins: a low share of his team's possessions used
    # (below where the real-minutes players under 17% usage sit) and top 30% of the real-minutes players in 3+ of
    # offensive / defensive rebounds, steals and blocks a game and assists per possession he uses
    team_use = {}
    for p in players:
        if p.get("gp"):
            team_use[p["school"]] = team_use.get(p["school"], 0) + used(p) * p["gp"]
    use_sh = lambda p: used(p) * p["gp"] / team_use[p["school"]] if team_use.get(p["school"]) else None
    rq = [p for p in real if p.get("usage_pct") is not None and use_sh(p) is not None]
    if rq:
        low = sum(1 for p in rq if p["usage_pct"] < 17) / len(rq)
        shares = sorted(use_sh(p) for p in rq)
        pct = lambda vals, x: bisect.bisect_right(vals, x) / len(vals) if vals and x is not None else 0
        dist = {nm: sorted(v for v in (fn(p) for p in real) if v is not None)
                for nm, fn in (("or", key("orpg")), ("dr", key("drpg")), ("st", key("spg")), ("bl", key("bpg")), ("as", astr))}
        fns = {"or": key("orpg"), "dr": key("drpg"), "st": key("spg"), "bl": key("bpg"), "as": astr}
        for p in fmq:
            if use_sh(p) is None or pct(shares, use_sh(p)) >= low:
                continue
            n = sum(pct(dist[nm], fns[nm](p)) >= 0.70 for nm in dist)
            if n >= 3:
                give(p, "glue", 3 if n >= 5 else 2 if n == 4 else 1, True)
    # Hall of Fame by the pooled bar alone: a season in the all-time top 3% earns it whatever his rank that season
    # (not the picked teams: All-State is 24 + 14 and All-Conference so many a place, every season)
    for code in own:
        if code in TEAMS_PICKED:
            continue
        for p in players:
            if hof(p, code) and not any(b[0] == code for b in out[id(p)]):
                out[id(p)].append([code, 4])
    for p in players:
        bs = out[id(p)]
        # A Gold or Hall of Fame All-State already says it: no All-Conference, Offensive Engine or Defensive Anchor
        # beside it (they're for the players just below; checked after the Hall of Fame step, which can raise a
        # Silver All-State to HoF)
        if any(b[0] == "allstate" and b[1] >= 3 for b in bs):
            bs = [b for b in bs if b[0] not in ("allconf", "engine", "anchor")]
        if bs:
            p["bdg"] = bs


def attach_similar_players(season_players: dict, team_rosters: dict):
    """Cross-season statistical nearest neighbors for player profiles.

    Pool = every qualified player (min_pct >= 30, all _SIM_CORE_KEYS present)
    across every season. The distance is POSITION-AWARE: each player is
    standardized on _SIM_FEATURES, then the target's position picks the weight
    vector (_SIM_POS_WEIGHTS), so a big is judged on interior stats and a guard
    on playmaking/shooting. Each roster player gets a "sim" list of their 6
    nearest neighbors and a "sim_mode" of "full". Players who lack reliable
    minutes/role stats can't enter the pool; they get a "shoot" fallback —
    nearest neighbors by shot profile alone (still drawn from the full pool).

    Neighbor tuple (positional), shipped in the lazy roster files:
      0 name  1 school  2 season  3 ortg  4 usg  5 min%  6 porp  7 3pa%  8 ts%
      9 pos  10 2p%  11 3p%  12 ftr  13 fd/40  14 oreb%  15 dreb%  16 blk%
      17 arate  18 to%  19 stl%  20 %shots
      21 orpg  22 drpg  23 apg  24 topg  25 ppg  26 efg%   (basic, for fallback)
    Full (role) matches render a POSITION-SPECIFIC subset of the advanced
    columns; "shoot" fallback matches render the basic per-game columns (21-26)
    since the target lacks reliable minutes. 2P%/3P% are nulled for neighbors
    below their per-game attempt floor (shown as "—").
    """
    import numpy as np
    entries = []  # candidate pool: leaderboard-qualified players only (q==1)
    for skey, players in season_players.items():
        for p in players or []:
            if p.get("q") and all(p.get(k) is not None for k in _SIM_CORE_KEYS):
                entries.append((skey, p))
    if len(entries) < 10:
        return

    # Build the feature matrix, nulling (NaN) shooting %s below their per-game
    # attempt floor so they don't distort the match on a noisy percentage.
    def _gated(p, key):
        v = p.get(key)
        gp = p.get("gp") or 0
        if key == "twop" and (gp == 0 or (p.get("twoa") or 0) / gp < _SIM_2PA_PG_MIN):
            return np.nan
        if key == "tpp" and (gp == 0 or (p.get("tpa") or 0) / gp < _SIM_3PA_PG_MIN):
            return np.nan
        return np.nan if v is None else v

    mat = np.array([[_gated(p, k) for k in _SIM_FEATURES] for _, p in entries], dtype=np.float64)
    mean = np.nanmean(mat, axis=0)
    sd = np.nanstd(mat, axis=0)
    sd[sd == 0] = 1.0
    # Standardize; remember which cells were missing/gated, then make those
    # neutral (z=0 = league average) so they don't distort distances.
    z = (mat - mean) / sd
    nanmask = np.isnan(z)
    z = np.where(nanmask, 0.0, z)
    index = {(skey, p["school"], p["name"]): i for i, (skey, p) in enumerate(entries)}

    _feat_idx = {f: i for i, f in enumerate(_SIM_FEATURES)}
    _wvec_cache, _keyidx_cache = {}, {}
    def _wvec(pos):
        if pos not in _wvec_cache:
            wd = _SIM_POS_WEIGHTS.get(pos, _SIM_DEFAULT_WEIGHTS)
            _wvec_cache[pos] = np.array(
                [wd.get(f, _SIM_DEFAULT_WEIGHTS.get(f, 1.0)) for f in _SIM_FEATURES],
                dtype=np.float64)
        return _wvec_cache[pos]
    def _keyidx(pos):
        if pos not in _keyidx_cache:
            keys = _SIM_POS_KEYS.get(pos, _SIM_DEFAULT_KEYS)
            _keyidx_cache[pos] = np.array([_feat_idx[k] for k in keys], dtype=int)
        return _keyidx_cache[pos]

    # Every player (any minutes) is an eligible TARGET; the candidate pool above
    # stays the quality references. Look up each target's full stat dict here.
    all_src = {}
    for skey, players in season_players.items():
        for p in players or []:
            all_src[(skey, p["school"], p["name"])] = p

    def _zvec(p):
        """Standardize an arbitrary player into the pool's feature space."""
        raw = np.array([_gated(p, k) for k in _SIM_FEATURES], dtype=np.float64)
        nan = np.isnan(raw)
        return np.where(nan, 0.0, (raw - mean) / sd), nan

    # Shooting-only fallback space (for players with no role stats at all).
    sm = np.array([[p[k] for k in _SIM_SHOOT_KEYS] for _, p in entries], dtype=np.float64)
    smean, ssd = sm.mean(axis=0), sm.std(axis=0)
    ssd[ssd == 0] = 1.0
    sw = np.array([_SIM_SHOOT_WEIGHTS.get(k, 1.0) for k in _SIM_SHOOT_KEYS], dtype=np.float64)
    sz = ((sm - smean) / ssd) * np.sqrt(sw)        # candidates, weighted shooting space
    pos_arr = np.array([(p.get("pos") or "") for _, p in entries])

    def _emit(order):
        out = []
        for j in order:
            sk, q = entries[int(j)]
            gp = q.get("gp") or 0
            twop = q.get("twop") if gp and (q.get("twoa") or 0) / gp >= _SIM_2PA_PG_MIN else None
            tpp = q.get("tpp") if gp and (q.get("tpa") or 0) / gp >= _SIM_3PA_PG_MIN else None
            out.append([q["name"], q["school"], sk,
                        q.get("ind_ortg"), q.get("usage_pct"), q.get("min_pct"),
                        q.get("porp"), q.get("tpa_rate"), q.get("ts_pct"),
                        q.get("pos") or "", twop, tpp, q.get("ft_rate"),
                        q.get("fd_per_40"), q.get("oreb_pct"), q.get("dreb_pct"),
                        q.get("blk_pct"), q.get("ast_rate"), q.get("tov_pct"),
                        q.get("stl_pct"), q.get("shot_pct"),
                        # 21-26: basic per-game / minutes-independent (fallback display)
                        q.get("orpg"), q.get("drpg"), q.get("apg"), q.get("topg"),
                        q.get("ppg"), q.get("efg_pct"),
                        # 27-28: ungated 2P%/3P% for DISPLAY only. The gated values
                        # (10/11) keep noisy low-volume %s out of the *match*, but the
                        # scouting card should show the player's real season percentage
                        # (e.g. s-PGs are mostly sub-2.5 3PA/g, so gated 3P% is blank
                        # for everyone). Display columns point here instead.
                        q.get("twop"), q.get("tpp")])
        return out

    def _nearest(d, mask, self_i):
        """6 nearest among the same-position candidates, excluding self."""
        idx = np.where(mask)[0]
        if self_i is not None:
            idx = idx[idx != self_i]
        return idx[np.argsort(d[idx])][:6] if len(idx) else idx

    for skey, roster in (team_rosters or {}).items():
        for team, rec in (roster or {}).items():
            for row in rec.get("players", []):
                row["sim"] = None       # uniform key set keeps columnar packing intact
                row["sim_mode"] = None  # "full" (role-based) or "shoot" (fallback)
                key = (skey, team, row["name"])
                p = all_src.get(key)
                if p is None:
                    continue
                self_i = index.get(key)
                pos = p.get("pos") or ""
                # KenPom-style: candidates are the SAME position; rank holistically
                # by weighted distance (no per-stat bands). Unclassified targets
                # fall back to the whole pool.
                same_pos = (pos_arr == pos) if pos else np.ones(len(entries), bool)
                # Role-based match for rotation players (>= target min%; no deep
                # bench, like KenPom) — matched against the quality pool.
                if (p.get("min_pct") or 0) >= _SIM_TARGET_MIN_PCT and \
                        all(p.get(k) is not None for k in _SIM_CORE_KEYS):
                    tz, _ = _zvec(p)
                    d = np.sqrt(((z - tz) ** 2) @ _wvec(pos))
                    order = _nearest(d, same_pos, self_i)
                    if len(order):
                        row["sim"] = _emit(order)
                        row["sim_mode"] = "full"
                    continue
                # No reliable role stats — shooting-only fallback, same position.
                if (p.get("fga") or 0) >= _SIM_SHOOT_MIN_FGA and all(p.get(k) is not None for k in _SIM_SHOOT_KEYS):
                    tv = (np.array([p[k] for k in _SIM_SHOOT_KEYS], dtype=np.float64) - smean) / ssd
                    d = np.sqrt(((sz - tv * np.sqrt(sw)) ** 2).sum(axis=1))
                    order = _nearest(d, same_pos, self_i)
                    if len(order):
                        row["sim"] = _emit(order)
                        row["sim_mode"] = "shoot"


def _pbp_fix(pj):
    """A saved play-by-play file with its out-of-order names repaired (play_by_play.fix_plays)."""
    import play_by_play
    return play_by_play.fix_plays(pj)


def _pbp_norm(name: str) -> str:
    """_box_norm of a play-by-play file's team label, "College of Marin" read as "Marin" (the labels are the box score
    page's; the leaderboard's names drop the "College of")."""
    return _box_norm(re.sub(r"^college of (the )?", "", (name or "").strip(), flags=re.I))


def _box_norm(name: str) -> str:
    """Normalize a team name for game-box lookup keys.

    Must stay in sync with the JS __boxNorm() in the page template: lowercase,
    strip a trailing ' College', drop all non-alphanumerics.
    """
    n = (name or "").strip().lower()
    if n.endswith(" college"):
        n = n[:-8]
    return re.sub(r"[^a-z0-9]", "", n)


def _box_game_key(date: str, team_a: str, team_b: str) -> str:
    return date + "|" + "|".join(sorted([_box_norm(team_a), _box_norm(team_b)]))


# Per-game advanced stats shipped in the box score files, with per-stat
# reliability requirements: stats are nulled (shown as "—") when an input
# they depend on clearly wasn't tracked for that game — implausible minutes
# totals, team turnovers of 0, or team fouls of 0. Basic stats always ship.
_BOX_STATS = {"efg": "efg_pct", "ts": "ts_pct", "top": "tov_pct",
              "ortg": "ind_ortg", "drtg": "ind_drtg", "usg": "usage_pct",
              "orp": "oreb_pct", "drp": "dreb_pct", "ap": "ast_rate",
              "stp": "stl_pct", "blp": "blk_pct"}


def _box_ortg_est(rows, ctx, game_min):
    """ORtg (est) for one game's side whose minutes are placeholders (all 1s, or none): minutes enter Dean Oliver's ORtg
    only through qAST, so each player's are estimated as his share of the side's activity (FGA, .44 FTA, TO, AST, OREB,
    DREB, PF, STL, BLK) of the game's player-minutes, as update_advanced_analytics does for the season. Never shown."""
    act = lambda r: (r["FGA"] + 0.44 * r["FTA"] + r["TO"] + r["AST"] + r["OREB"] + r["DREB"] + r["PF"] + r["STL"] + r["BLK"])
    total = sum(act(r) for r in rows)
    if not ctx.get("opp_dreb"):
        # the other side's box is blank (11/28 Cypress at Cerro Coso: Cypress posted 5 players, all zeros): with no
        # opponent defensive rebounds every miss read as an offensive rebound, so misses cost no possession (0-3 with 0
        # points read 389). Assume a normal offensive rebound rate instead, as the season numbers do (ASSUMED_ORB 30%)
        orb = ctx.get("team_oreb") or 0
        ctx = dict(ctx, opp_dreb=orb * (1 - 0.30) / 0.30 if orb else 0.70 * max(0, ctx["team_fga"] - ctx["team_fgm"]))
    out = []
    for r in rows:
        v = None
        if total > 0 and act(r) > 0 and (r["FGA"] or r["FTA"] or r["TO"]):
            try:
                v = STAT_DEFINITIONS["ind_ortg"]["compute"](dict(r, MIN=5 * game_min * act(r) / total), dict(ctx, team_min=game_min))
            except Exception:
                v = None
        out.append(v if v else None)
    return out


def _load_bpm_priors(stats_dir) -> dict:
    """Season BPM context per (team, normalized player name).

    Single-game BPM 2.0 (Daniel Myers' calculator) uses each player's season
    position, offensive role, and season OBPM/DBPM as priors. Those come from
    the compute_ccc_bpm output (internal_data/ccc_bpm_<season>.json, generated
    per season); players/seasons without it fall back to neutral values
    (pos 3, role 3, priors 0) inside the game calculation.
    """
    season = _STATS_DIR_TO_SEASON.get(str(stats_dir), "")
    if not season:
        return {}
    path = Path(f"internal_data/ccc_bpm_{season.replace('-', '_')}.json")
    if not path.exists():
        return {}
    try:
        data = json.load(open(path))
    except Exception:
        return {}
    priors = {}
    for row in data.get("players", []):
        key = (row.get("team", ""), _bpm_player_key(row.get("player", "")))
        priors[key] = (
            row.get("position_scale", 3.0) or 3.0,
            row.get("creation_role", 3.0) or 3.0,
            row.get("obpm", 0.0) or 0.0,
            row.get("dbpm", 0.0) or 0.0,
        )
    return priors


def _game_bpm(side_tot, opp_tot, rows, opp_rows, team, opp, lg_ortg, priors):
    """Single-game BPM/OBPM/DBPM per Daniel Myers' BPM 2.0 calculator sheet.

    Mirrors the 'BPM 2.0 Single Game' sheet exactly: per-100 stats on
    adjusted points, position/role-interpolated coefficients (shared with
    compute_ccc_bpm), then a team adjustment that blends the lead-adjusted
    game ratings with the lineups' season OBPM/DBPM priors.
    Returns {player_name: (bpm, obpm, dbpm)}.
    """
    team_clock = side_tot["MIN"] / 5.0
    opp_clock = opp_tot["MIN"] / 5.0
    if team_clock <= 0 or side_tot["POSS"] <= 0 or opp_tot["POSS"] <= 0:
        return {}
    # Team scoring context: points per true-shot attempt (sheet T9, base 1.0)
    tsa_team = side_tot["FGA"] + 0.44 * side_tot["FTA"]
    pts_per_tsa = side_tot["PTS"] / tsa_team if tsa_team > 0 else 1.0

    def side_inputs(rs, tot, prior_team):
        out = []
        clock = tot["MIN"] / 5.0
        for r in rs:
            if r["MIN"] <= 0:
                out.append((r, None, 0.0, None))
                continue
            poss = r["MIN"] * tot["POSS"] / clock
            pct_min = r["MIN"] / clock
            tsa = r["FGA"] + 0.44 * r["FTA"]
            t_tsa = tot["FGA"] + 0.44 * tot["FTA"]
            t_ppt = tot["PTS"] / t_tsa if t_tsa > 0 else 1.0
            adj_pts = r["PTS"] + (1.0 - t_ppt) * tsa
            per100 = {
                "PTS": 100.0 * adj_pts / poss,
                "FGA": 100.0 * r["FGA"] / poss, "FTA": 100.0 * r["FTA"] / poss,
                "3PM": 100.0 * r["3PM"] / poss, "AST": 100.0 * r["AST"] / poss,
                "TO": 100.0 * r["TO"] / poss, "OREB": 100.0 * r["OREB"] / poss,
                "DREB": 100.0 * r["DREB"] / poss, "STL": 100.0 * r["STL"] / poss,
                "BLK": 100.0 * r["BLK"] / poss, "PF": 100.0 * r["PF"] / poss,
            }
            pos, role, s_obpm, s_dbpm = priors.get(
                (prior_team, _bpm_player_key(r["name"])), (3.0, 3.0, 0.0, 0.0))
            raw_bpm = raw_metric(per100, pos, role, BPM_COEFFS, BPM_ROLE_COEFFS, -0.818, 2.774)
            raw_obpm = raw_metric(per100, pos, role, OBPM_COEFFS, OBPM_ROLE_COEFFS, -1.698, 0.860)
            out.append((r, (raw_bpm, raw_obpm), pct_min, (s_obpm, s_dbpm)))
        return out

    own = side_inputs(rows, side_tot, team)
    other = side_inputs(opp_rows, opp_tot, opp)

    def lineup_sums(items):
        sb = so = po = pd = 0.0
        for _r, raws, pct, sp in items:
            if raws is None:
                continue
            sb += pct * raws[0]
            so += pct * raws[1]
            po += pct * sp[0]
            pd += pct * sp[1]
        return sb, so, po, pd

    own_raw_bpm, own_raw_obpm, own_prior_o, own_prior_d = lineup_sums(own)
    _ob, _oo, opp_prior_o, opp_prior_d = lineup_sums(other)

    # Lead-adjusted game ratings (sheet L8/M8/N8): lead = margin/2,
    # bonus = 0.35/2 * lead
    margin = side_tot["PTS"] - opp_tot["PTS"]
    own_n = 100.0 * side_tot["PTS"] / side_tot["POSS"] + 0.175 * (margin / 2.0)
    opp_n = 100.0 * opp_tot["PTS"] / opp_tot["POSS"] + 0.175 * (-margin / 2.0)
    own_o = (own_n - lg_ortg) / 2.0 + (own_prior_o + opp_prior_d) / 2.0
    own_p = (lg_ortg - opp_n) / 2.0 + (opp_prior_o + own_prior_d) / 2.0

    bpm_adj = (own_o + own_p - own_raw_bpm) / 5.0
    obpm_adj = (own_o - own_raw_obpm) / 5.0

    result = {}
    for r, raws, _pct, _sp in own:
        if raws is None:
            continue
        bpm = raws[0] + bpm_adj
        obpm = raws[1] + obpm_adj
        result[r["name"]] = (round(bpm, 1), round(obpm, 1), round(bpm - obpm, 1))
    return result


# The win-probability chart's plays: made / missed shots by type and turnovers (13 kinds: A-M visitor, N-Z home)
WP_KINDS = ["made layup", "made jumper", "made 3", "made free throw", "made dunk", "made tip-in",
            "missed layup", "missed jumper", "missed 3", "missed free throw", "missed dunk", "missed tip-in", "turnover"]
WP_POINTS = [2, 2, 3, 1, 2, 2, 0, 0, 0, 0, 0, 0, 0]


def _wp_kind(act: str):
    a = (act or "").lower()
    if a.startswith("turnover"):
        return 12
    made = a.startswith("made")
    if not (made or a.startswith("missed")):
        return None
    k = 3 if "free throw" in a else 2 if "3-pt" in a else 4 if "dunk" in a else 5 if "tip" in a else 0 if "layup" in a else 1
    return k if made else k + 6


def _wp_events(plays):
    """A game's plays for the box score's win-probability chart: (string, visitor players, home players). Per play
    (every shot, free throw and turnover), the seconds since the last one in base 36, the team and kind as a capital
    (WP_KINDS: A-M visitor, N-Z home), then the player as one base-36 character (his place in that team's list; z the
    team or a 36th player). The score follows from the made shots; where the play-by-play's score says otherwise, a
    reset: <seconds>!<v>.<h>. (base 36). Elapsed time: 20:00 halves, 5:00 overtimes."""
    out, last_t, ev, eh = [], 0, 0, 0
    players = ([], [])
    for per, clock, team, pl, act, v, h in plays:
        k = _wp_kind(act)
        if k is None and (v, h) == (ev, eh):
            continue
        try:
            mm, ss = (int(x) for x in clock.split(":"))
        except ValueError:
            continue
        t = (per * 1200 if per <= 2 else 2400 + (per - 2) * 300) - (mm * 60 + ss)
        dt = max(0, t - last_t)
        last_t = max(t, last_t)
        if k is not None:
            names = players[team]
            if pl and pl != "TEAM" and pl not in names and len(names) < 35:
                names.append(pl)
            idx = _b36(names.index(pl)) if pl in names else "z"
            out.append(_b36(dt) + chr((65 if team == 0 else 78) + k) + idx)
            dt = 0
            if team == 0:
                ev += WP_POINTS[k]
            else:
                eh += WP_POINTS[k]
        if (v, h) != (ev, eh):
            out.append(f"{_b36(dt)}!{_b36(v)}.{_b36(h)}.")
            ev, eh = v, h
    return "".join(out), players


def _b36(n: int) -> str:
    d = "0123456789abcdefghijklmnopqrstuvwxyz"
    s = ""
    while True:
        n, r = divmod(n, 36)
        s = d[r] + s
        if not n:
            return s


def attach_doubles(players, boxes):
    """p["dd"] / p["td"]: the player's double-doubles and triple-doubles this season (10+ in two / three of points,
    rebounds, assists, steals, blocks), counted from the season's box scores (name + team)."""
    count = {}
    for g in (boxes or {}).values():
        for team, side in (g.get("t") or {}).items():
            if isinstance(side, dict) and "__c" in side:
                side = [dict(zip(side["__c"], r)) for r in side["__r"]]
            if not isinstance(side, list):
                continue
            for r in side:
                tens = sum((x or 0) >= 10 for x in (r.get("pts"), (r.get("or") or 0) + (r.get("dr") or 0),
                                                     r.get("ast"), r.get("stl"), r.get("blk")))
                if tens >= 2:
                    c = count.setdefault((r.get("n"), team), [0, 0])
                    c[0] += 1
                    c[1] += tens >= 3
    for p in players or []:
        dd, td = count.get((p.get("name"), p.get("school")), (0, 0))
        p["dd"], p["td"] = dd, td


def build_game_boxes(stats_dir) -> dict:
    """Build per-game player box scores (Torvik-style) for one season.

    Walks every box score JSON under the season's schedules folder and returns
    {game_key: game_record}. Advanced stats reuse STAT_DEFINITIONS from
    update_advanced_analytics so per-game numbers use the exact formulas the
    season leaderboards use.

    Some scraped boxes label the teams with site abbreviation codes or
    nickname/long-form variants ("LASW-M", "Barstow Vikings", "College of the
    Canyons") instead of the names the page looks games up by. Those labels
    are remapped using the owning team's schedule entry: the folder gives the
    owning team and opponent slug, and the schedule's win/loss plus the box's
    score pair identify which label is which side.
    """
    sched_dir = Path(str(stats_dir).replace(" Team Statistics", " Teams Schedules"))
    games = {}
    if not sched_dir.exists():
        return games

    bpm_priors = _load_bpm_priors(stats_dir)
    pending = []
    lg_pts = lg_poss = 0.0

    canon_by_norm = {}
    for info in CONFERENCES.values():
        for t in info["teams"]:
            canon_by_norm[_box_norm(t)] = t

    def parse_ma(s):
        try:
            m, a = str(s).split("-")
            return int(m), int(a)
        except Exception:
            return 0, 0

    def parse_int(s):
        try:
            return int(str(s).strip())
        except Exception:
            return 0

    def slugify(name):
        return re.sub(r"[^a-zA-Z0-9]", "_", str(name)).lower().strip("_")

    _sched_cache = {}

    def team_schedule(team_dir: Path):
        if team_dir not in _sched_cache:
            try:
                _sched_cache[team_dir] = json.load(open(team_dir / "schedule.json")).get("games", [])
            except Exception:
                _sched_cache[team_dir] = []
        return _sched_cache[team_dir]

    def resolve_labels(box, box_path, names):
        """Map box team labels -> display names the page can look up."""
        if all(_box_norm(n) in canon_by_norm for n in names):
            return {n: canon_by_norm[_box_norm(n)] for n in names}
        owning = box_path.parts[-3]
        game_dir = box_path.parts[-2]
        date_stamp = game_dir.split("_")[0]
        opp_slug = game_dir[len(date_stamp) + 1:]
        entry = None
        for g in team_schedule(box_path.parent.parent):
            if slugify(g.get("opponent", "")) == opp_slug and date_stamp in (g.get("boxscore_url") or ""):
                entry = g
                break
        if entry is None or entry.get("win_loss") not in ("W", "L"):
            return None
        opp_name = entry.get("opponent", "")
        opp_name = canon_by_norm.get(_box_norm(opp_name), opp_name)
        sc = box.get("score", {})
        if len(sc) != 2 or len(set(sc.values())) != 2:
            return None
        by_score = sorted(names, key=lambda n: sc.get(n, 0))
        owning_label = by_score[1] if entry["win_loss"] == "W" else by_score[0]
        opp_label = [n for n in names if n != owning_label][0]
        return {owning_label: owning, opp_label: opp_name}

    def period_rows(teams, mins):
        """{team: rows} for one period's box score (a half: mins=20, an overtime: 5), the full game's per-player
        formulas with the minutes gate scaled to the period. BPM stays out (too short a stretch)."""
        sides_p = {}
        for tn, plist in teams.items():
            rows = []
            for p in plist:
                st = p.get("stats", {})
                fgm, fga = parse_ma(st.get("FGM-A", "0-0")); tpm, tpa = parse_ma(st.get("3PM-A", "0-0")); ftm, fta = parse_ma(st.get("FTM-A", "0-0"))
                jm = re.match(r"^(?:[A-Za-z]{1,2}\s+)?#?(\d+)\s+(.*)$", p.get("name", ""))
                rows.append({"name": jm.group(2) if jm else p.get("name", ""), "JER": _jersey(jm.group(1)) if jm else "",
                             "ST": 1 if (p.get("is_starter") or p.get("role") == "starter") else 0, "MIN": parse_int(st.get("MIN", 0)),
                             "FGM": fgm, "FGA": fga, "3PM": tpm, "3PA": tpa, "FTM": ftm, "FTA": fta,
                             "OREB": parse_int(st.get("OREB", 0)), "DREB": parse_int(st.get("DREB", 0)), "AST": parse_int(st.get("AST", 0)),
                             "STL": parse_int(st.get("STL", 0)), "BLK": parse_int(st.get("BLK", 0)), "TO": parse_int(st.get("TO", 0)),
                             "PF": parse_int(st.get("PF", 0)), "PTS": parse_int(st.get("PTS", 0))})
            tot = {k: sum(r[k] for r in rows) for k in ("MIN", "FGM", "FGA", "3PM", "3PA", "FTM", "FTA", "OREB", "DREB",
                                                        "AST", "STL", "BLK", "TO", "PF", "PTS")}
            tot["POSS"] = tot["FGA"] + 0.475 * tot["FTA"] - tot["OREB"] + tot["TO"]
            sides_p[tn] = (rows, tot)
        out = {}
        for tn, (rows, tot) in sides_p.items():
            opp_tot = next(t for n, (_, t) in sides_p.items() if n != tn)
            min_ok = 0.75 * 5 * mins <= tot["MIN"] <= 1.45 * 5 * mins and not box_minutes.even_split([r["MIN"] for r in rows])
            to_ok, pf_ok, opp_to_ok = tot["TO"] > 0, tot["PF"] > 0, opp_tot["TO"] > 0
            gates = {"efg": True, "ts": True, "top": to_ok, "usg": min_ok and to_ok, "ortg": min_ok and to_ok,
                     "drtg": min_ok and to_ok and pf_ok and opp_to_ok, "stp": min_ok and to_ok,
                     "orp": min_ok, "drp": min_ok, "ap": min_ok, "blp": min_ok}
            ctx = {"team_min": tot["MIN"] / 5.0, "team_fgm": tot["FGM"], "team_fga": tot["FGA"], "team_fta": tot["FTA"],
                   "team_ftm": tot["FTM"], "team_to": tot["TO"], "team_oreb": tot["OREB"], "team_dreb": tot["DREB"],
                   "team_ast": tot["AST"], "team_pts": tot["PTS"], "team_3pm": tot["3PM"], "team_blk": tot["BLK"],
                   "team_stl": tot["STL"], "team_pf": tot["PF"], "team_poss": tot["POSS"], "opp_dreb": opp_tot["DREB"],
                   "opp_fga": opp_tot["FGA"], "opp_fgm": opp_tot["FGM"], "opp_fta": opp_tot["FTA"], "opp_ftm": opp_tot["FTM"],
                   "opp_oreb": opp_tot["OREB"], "opp_to": opp_tot["TO"], "opp_pts": opp_tot["PTS"], "opp_3pa": opp_tot["3PA"]}
            out_rows = []
            est = _box_ortg_est(rows, ctx, mins) if not min_ok and to_ok else [None] * len(rows)
            for r, oe in zip(rows, est):
                row = {"n": r["name"], "j": r["JER"], "st": r["ST"], "min": r["MIN"], "ortg_e": oe, "fgm": r["FGM"], "fga": r["FGA"],
                       "tpm": r["3PM"], "tpa": r["3PA"], "ftm": r["FTM"], "fta": r["FTA"], "or": r["OREB"], "dr": r["DREB"],
                       "ast": r["AST"], "stl": r["STL"], "blk": r["BLK"], "to": r["TO"], "pf": r["PF"], "pts": r["PTS"],
                       "bpm": None, "obpm": None, "dbpm": None}
                for short, stat in _BOX_STATS.items():
                    if not gates[short] or (short in {"usg", "ortg", "drtg", "stp", "orp", "drp", "ap", "blp"} and r["MIN"] <= 0):
                        row[short] = None
                        continue
                    try:
                        row[short] = STAT_DEFINITIONS[stat]["compute"](r, ctx)
                    except Exception:
                        row[short] = None
                out_rows.append(row)
            out_rows.sort(key=lambda x: (-x["st"], -x["min"]))
            out[tn] = out_rows
        return out

    def pkey(name):
        """('ricketts', 'leo') from 'Leo Ricketts' / 'RICKETTS,LEO' / 'Darryl Holt Jr': box and play-by-play names meet."""
        n = re.sub(r"\b(jr|sr|ii|iii|iv)\.?$", "", re.sub(r"^#\S+\s+", "", (name or "").lower()).strip()).strip(" ,.")
        if "," in n:
            last, first = (x.strip() for x in n.split(",", 1))
        else:
            parts = n.split()
            first, last = (parts[0], " ".join(parts[1:])) if len(parts) > 1 else ("", n)
        return re.sub(r"[^a-z]", "", last), re.sub(r"[^a-z]", "", first)[:1]

    def dnp(r):
        """0 minutes and nothing in the box: didn't play."""
        return (r.get("min") or 0) <= 0 and not any(r.get(k) for k in ("fga", "fta", "or", "dr", "ast", "stl", "blk", "to", "pf", "pts"))

    # Each game's half (and overtime) box scores, saved with its play-by-play: {(YYYYMMDD, frozenset(norm names)): periods}
    pbp_periods = {}
    # Who shows up in each game's play-by-play (any play, a check-in included), by period and in all: a box score's
    # 0-minute, no-stat player stays only if he's in it.
    pbp_seen = {}
    # Each game's scoring, for the box score's win-probability chart (2026-27 on): {gk: (visitor, periods, events)}
    pbp_flow = {}
    pbp_dir = Path(str(stats_dir).replace(" Team Statistics", " Play by Play"))
    for f in sorted(pbp_dir.glob("*.json")) if pbp_dir.exists() else []:
        try:
            pj = _pbp_fix(json.load(open(f)))
        except Exception:
            continue
        gk = (f.name[:8], frozenset(_pbp_norm(x) for x in (pj.get("visitor"), pj.get("home"))))
        if pj.get("periods"):
            pbp_periods[gk] = pj["periods"]
        if pj.get("plays"):
            seen = {"all": set()}
            for pl in pj["plays"]:
                if pl[3] and pl[3] != "TEAM":
                    k = pkey(pl[3])
                    seen["all"].add(k)
                    seen.setdefault(str(pl[0]), set()).add(k)
            pbp_seen[gk] = seen
            if stats_dir == STATS_DIR:
                pbp_flow[gk] = (pj.get("visitor"), max(pl[0] for pl in pj["plays"]), _wp_events(pj["plays"]))

    for box_path in sched_dir.glob("*/*/*/*.json"):
        try:
            box = json.load(open(box_path))
        except Exception:
            continue
        if not isinstance(box, dict) or "teams" not in box or len(box.get("teams", {})) != 2:
            continue
        date = box.get("date", "")
        raw_names = list(box["teams"].keys())
        rename = resolve_labels(box, box_path, raw_names)
        if rename:
            box["teams"] = {rename[n]: box["teams"][n] for n in raw_names}
            box["score"] = {rename.get(k, k): v for k, v in box.get("score", {}).items()}
            box["home"] = rename.get(box.get("home"), box.get("home"))
            box["visitor"] = rename.get(box.get("visitor"), box.get("visitor"))
        names = list(box["teams"].keys())
        key = _box_game_key(date, names[0], names[1])
        if key in games:
            continue  # already built from the other team's copy

        # Parse raw player lines and team totals for both sides
        sides = {}
        ok = True
        for tn in names:
            plist = box["teams"][tn]
            # Starter flags: use scraped roles when present; otherwise the
            # first five listed in the box score are the starters.
            has_flags = any(p.get("is_starter") is not None or p.get("role") for p in plist)
            rows = []
            for idx, p in enumerate(plist):
                s = p.get("stats", {})
                fgm, fga = parse_ma(s.get("FGM-A", "0-0"))
                tpm, tpa = parse_ma(s.get("3PM-A", "0-0"))
                ftm, fta = parse_ma(s.get("FTM-A", "0-0"))
                if has_flags:
                    starter = 1 if (p.get("is_starter") or p.get("role") == "starter") else 0
                else:
                    starter = 1 if idx < 5 else 0
                raw_name = p.get("name", "")
                jm = re.match(r"^(?:[A-Za-z]{1,2}\s+)?#?(\d+)\s+(.*)$", raw_name)
                rows.append({
                    "name": jm.group(2) if jm else raw_name,
                    "JER": _jersey(jm.group(1)) if jm else "",
                    "ST": starter,
                    "MIN": parse_int(s.get("MIN", 0)),
                    "FGM": fgm, "FGA": fga, "3PM": tpm, "3PA": tpa,
                    "FTM": ftm, "FTA": fta,
                    "OREB": parse_int(s.get("OREB", 0)), "DREB": parse_int(s.get("DREB", 0)),
                    "AST": parse_int(s.get("AST", 0)), "STL": parse_int(s.get("STL", 0)),
                    "BLK": parse_int(s.get("BLK", 0)), "TO": parse_int(s.get("TO", 0)),
                    "PF": parse_int(s.get("PF", 0)), "PTS": parse_int(s.get("PTS", 0)),
                })
            tot = {k: sum(r[k] for r in rows) for k in
                   ("MIN", "FGM", "FGA", "3PM", "3PA", "FTM", "FTA", "OREB", "DREB",
                    "AST", "STL", "BLK", "TO", "PF", "PTS")}
            tot["POSS"] = tot["FGA"] + 0.475 * tot["FTA"] - tot["OREB"] + tot["TO"]
            sides[tn] = {"rows": rows, "tot": tot}
        # One team's box score only (the other side posted nothing): the game still shows, the posted side's numbers
        # that need the other side's box (DRtg, OR%, DR%, Stl%, Blk%) blank; no side at all: no box score
        if not ok or not any(sides[tn]["rows"] for tn in names):
            continue

        record = {"d": date, "h": box.get("home", ""), "v": box.get("visitor", ""),
                  "sc": box.get("score", {}), "t": {}}
        miss = [tn for tn in names if not sides[tn]["rows"]]
        if miss:
            record["miss"] = miss   # the page shows "no box score posted" for that side
        poss_vals = []
        flags = {}
        for tn in names:
            opp = [x for x in names if x != tn][0]
            tot, opp_tot = sides[tn]["tot"], sides[opp]["tot"]
            if sides[tn]["rows"]:
                poss_vals.append(tot["POSS"])
            # 5 players x game clock => team_min is total player minutes / 5
            min_ok = 150 <= tot["MIN"] <= 290 and not box_minutes.even_split([r["MIN"] for r in sides[tn]["rows"]])
            to_ok = tot["TO"] > 0
            pf_ok = tot["PF"] > 0
            opp_to_ok = opp_tot["TO"] > 0
            opp_ok = bool(sides[opp]["rows"])
            flags[tn] = (min_ok, to_ok, pf_ok)
            if min_ok and to_ok:
                lg_pts += tot["PTS"]
                lg_poss += tot["POSS"]
            # Per-stat reliability: a stat is only computed when every game
            # input it depends on was actually tracked.
            gates = {
                "efg": True, "ts": True,
                "top": to_ok,
                "usg": min_ok and to_ok,
                "ortg": min_ok and to_ok,
                "drtg": min_ok and to_ok and pf_ok and opp_to_ok and opp_ok,
                "stp": min_ok and to_ok and opp_ok,
                "orp": min_ok and opp_ok, "drp": min_ok and opp_ok, "ap": min_ok, "blp": min_ok and opp_ok,
            }
            ctx = {
                "team_min": tot["MIN"] / 5.0, "team_fgm": tot["FGM"], "team_fga": tot["FGA"],
                "team_fta": tot["FTA"], "team_ftm": tot["FTM"], "team_to": tot["TO"],
                "team_oreb": tot["OREB"], "team_dreb": tot["DREB"], "team_ast": tot["AST"],
                "team_pts": tot["PTS"], "team_3pm": tot["3PM"], "team_blk": tot["BLK"],
                "team_stl": tot["STL"], "team_pf": tot["PF"], "team_poss": tot["POSS"],
                "opp_dreb": opp_tot["DREB"], "opp_fga": opp_tot["FGA"], "opp_fgm": opp_tot["FGM"],
                "opp_fta": opp_tot["FTA"], "opp_ftm": opp_tot["FTM"], "opp_oreb": opp_tot["OREB"],
                "opp_to": opp_tot["TO"], "opp_pts": opp_tot["PTS"], "opp_3pa": opp_tot["3PA"],
            }
            out_rows = []
            min_dep = {"usg", "ortg", "drtg", "stp", "orp", "drp", "ap", "blp"}
            # game length for the estimate: the other side's real minutes (an overtime shows there), else 40
            game_min = opp_tot["MIN"] / 5.0 if 150 <= opp_tot["MIN"] <= 290 else 40.0
            est = (_box_ortg_est(sides[tn]["rows"], ctx, game_min) if not min_ok and to_ok
                   else [None] * len(sides[tn]["rows"]))
            for r, oe in zip(sides[tn]["rows"], est):
                row = {
                    "n": r["name"], "j": r["JER"], "st": r["ST"], "min": r["MIN"], "ortg_e": oe,
                    "fgm": r["FGM"], "fga": r["FGA"], "tpm": r["3PM"], "tpa": r["3PA"],
                    "ftm": r["FTM"], "fta": r["FTA"], "or": r["OREB"], "dr": r["DREB"],
                    "ast": r["AST"], "stl": r["STL"], "blk": r["BLK"], "to": r["TO"],
                    "pf": r["PF"], "pts": r["PTS"],
                    "bpm": None, "obpm": None, "dbpm": None,
                }
                for short, stat in _BOX_STATS.items():
                    if not gates[short] or (short in min_dep and r["MIN"] <= 0):
                        row[short] = None
                        continue
                    try:
                        row[short] = STAT_DEFINITIONS[stat]["compute"](r, ctx)
                    except Exception:
                        row[short] = None
                out_rows.append(row)
            # Starters first, then bench, each sorted by minutes
            out_rows.sort(key=lambda x: (-x["st"], -x["min"]))
            record["t"][tn] = out_rows
        record["p"] = round(sum(poss_vals) / len(poss_vals), 1) if poss_vals else None
        # Half / overtime box scores (when the page had them): "hv" {"1": {team: rows}, "2": ...}
        stamp8 = box_path.parts[-2].split("_")[0]
        gk = (stamp8, frozenset(_pbp_norm(x) for x in raw_names))
        seen = pbp_seen.get(gk) or {}
        # Players who didn't play (0 minutes, nothing in the box) come off the box score, unless the play-by-play
        # shows them on the floor.
        for tn in names:
            record["t"][tn] = [r for r in record["t"][tn] if not dnp(r) or pkey(r["n"]) in seen.get("all", ())]
        per = pbp_periods.get(gk)
        if per:
            hv = {}
            for pk, teams_p in per.items():
                if len(teams_p) != 2:
                    continue
                tp = {(rename or {}).get(lab, lab): pl for lab, pl in teams_p.items()}
                if set(tp) != set(names):
                    continue
                hv[pk] = {tn: [r for r in rows if not dnp(r) or pkey(r["n"]) in seen.get(pk, ())]
                          for tn, rows in period_rows(tp, 20 if int(pk) <= 2 else 5).items()}
            if hv:
                record["hv"] = hv
        # Win-probability chart: "wp" [visitor's box name, periods, plays string, visitor players, home players] (_wp_events)
        fl = pbp_flow.get(gk)
        if fl and fl[2][0]:
            vis = next((tn for tn in names if _pbp_norm(tn) == _pbp_norm(fl[0])), None)
            if vis:
                home = next(tn for tn in names if tn != vis)

                def shown(pbp_name, tn):   # the box score's name for a play-by-play "LAST,FIRST"
                    k = pkey(pbp_name)
                    r = next((r for r in record["t"][tn] if pkey(r["n"]) == k), None)
                    if r:
                        return re.sub(r"^#\S+\s+", "", r["n"])
                    last, _, first = pbp_name.partition(",")
                    return f"{first.strip().title()} {last.strip().title()}".strip()
                record["wp"] = [vis, fl[1], fl[2][0], [shown(n, vis) for n in fl[2][1][0]],
                                [shown(n, home) for n in fl[2][1][1]]]
        games[key] = record
        pending.append((record, names, sides, flags))
        # Safety net: when the game folder's date stamp disagrees with the
        # box's internal date (e.g. a manually re-dated game), register the
        # folder-date key too so schedule-driven lookups still find the game.
        stamp = box_path.parts[-2].split("_")[0]
        if len(stamp) == 8 and stamp.isdigit():
            fdate = f"{int(stamp[4:6])}/{int(stamp[6:8])}/{stamp[:4]}"
            if fdate != date:
                games.setdefault(_box_game_key(fdate, names[0], names[1]), record)
                if Path(stats_dir) == Path(STATS_DIR):
                    record["d"] = fdate   # 2026-27: show the schedule's date (a page dated a day off, 10/29 Marin)

    # Second pass: single-game BPM 2.0 once the league-average ORtg is known.
    lg_ortg = 100.0 * lg_pts / lg_poss if lg_poss > 0 else 100.0
    for record, names, sides, flags in pending:
        for tn in names:
            opp = [x for x in names if x != tn][0]
            own_min, own_to, own_pf = flags[tn]
            opp_min, opp_to, _ = flags[opp]
            # Own side needs full tracking; the opponent side supplies its
            # game rating, so its minutes/turnovers must be tracked too.
            if not (own_min and own_to and own_pf and opp_min and opp_to):
                continue
            res = _game_bpm(sides[tn]["tot"], sides[opp]["tot"],
                            sides[tn]["rows"], sides[opp]["rows"],
                            tn, opp, lg_ortg, bpm_priors)
            for row in record["t"][tn]:
                if row["n"] in res:
                    row["bpm"], row["obpm"], row["dbpm"] = res[row["n"]]
    _fix_double_zero_boxes(games)
    return games


# ── Rate tab: EvanMiya's CBB Team Ratings, fitted to CCC games ─────────────────────────────────────────────────────
RATE_PEERS = 5          # teams above and below that make a team's peer group
RATE_TILT_K = 8.0       # tilt slopes shrunk toward the league as if this many games sat on the average
RATE_HCA = 0.75         # home court per side per 100 (3.0 in all, the ratings' own)
_WAB_FILES = {"2627": "wab_results_2026_27.json", "2526": "wab_results.json", "2425": "wab_results_2024_25.json",
              "2324": "wab_results_2023_24.json", "2223": "wab_results_2022_23.json", "2122": "wab_results_2021_22.json",
              "1718": "wab_results_2017_18.json", "1617": "wab_results_2016_17.json"}


def _rate_slope(pairs, s2):
    """Shrunk least-squares slope of y on x (pairs), as if RATE_TILT_K more games sat at the league's x spread s2."""
    if len(pairs) < 3:
        return 0.0
    n = len(pairs)
    mx = sum(x for x, _ in pairs) / n
    my = sum(y for _, y in pairs) / n
    sxy = sum((x - mx) * (y - my) for x, y in pairs)
    sxx = sum((x - mx) ** 2 for x, _ in pairs)
    return sxy / (sxx + RATE_TILT_K * s2) if (sxx + RATE_TILT_K * s2) > 0 else 0.0


def build_rate_rows(team_list, skey=None, runs=None):
    """Misc -> Rate rows (EvanMiya's CBB Team Ratings glossary, on our opponent-adjusted ratings):
    - each game's offense and defense against what the two teams' ratings expect (home court in) -> offensive /
      defensive Opponent Tilt (slope on the opponent's net rating) and Pace Tilt (slope on the game's pace minus the
      team's usual), shrunk toward the league and centered on it;
    - O-Rate / D-Rate = the team's offense / defense above average plus its tilts against its peers (RATE_PEERS ranked
      above and below: their average net rating and tempo); Net = O-Rate + D-Rate; re-ranked until the order holds,
      then neighbours swapped until each team is predicted (head to head, both teams' tilts) to beat the one below;
    - Change (net rating over the last 30 days, current season), kill shots (current season's play-by-play), True
      Tempo, Off / Def / Tempo ranks, Resume rank (WAB), Home rank (how much better at
      home than away against expectation)."""
    valid = [t for t in team_list or [] if (t.get("ortg") or 0) > 0]
    if not valid:
        return []
    N = len(valid)
    by = {t["team"]: t for t in valid}
    norm = {_box_norm(t["team"]): t["team"] for t in valid}
    avg_o = sum(t["ortg"] for t in valid) / N
    avg_d = sum(t["drtg"] for t in valid) / N
    avg_t = sum(t.get("tempo") or 68.0 for t in valid) / N
    net = {t["team"]: (t["ortg"] - avg_o) - (t["drtg"] - avg_d) for t in valid}
    tempo = {t["team"]: t.get("tempo") or avg_t for t in valid}
    # per-game residuals
    games, xs2, ps2 = {}, [], []
    for t in valid:
        rows = []
        for g in t.get("game_ratings") or []:
            if g.get("result") not in ("W", "L") or not g.get("ortg") or not g.get("drtg"):
                continue
            o = norm.get(_box_norm(g.get("canonical_opponent") or g.get("opponent") or ""))
            if not o:
                continue
            h = RATE_HCA if g.get("location") == "Home" else -RATE_HCA if g.get("location") == "Away" else 0.0
            ob = by[o]
            ro = g["ortg"] - (t["ortg"] + (ob["drtg"] - avg_d) + h)
            rd = (t["drtg"] + (ob["ortg"] - avg_o) - h) - g["drtg"]
            pace = (g.get("possessions") or 0) - tempo[t["team"]] if g.get("possessions") else None
            rows.append((net[o], pace, ro, rd, g.get("location"), g.get("date") or "", g.get("result")))
            xs2.append(net[o] ** 2)
            if pace is not None:
                ps2.append(pace ** 2)
        games[t["team"]] = rows
    s2x = sum(xs2) / len(xs2) if xs2 else 1.0
    s2p = sum(ps2) / len(ps2) if ps2 else 1.0
    tilt = {}
    for tm, rows in games.items():
        tilt[tm] = [_rate_slope([(r[0], r[2]) for r in rows], s2x), _rate_slope([(r[0], r[3]) for r in rows], s2x),
                    _rate_slope([(r[1], r[2]) for r in rows if r[1] is not None], s2p),
                    _rate_slope([(r[1], r[3]) for r in rows if r[1] is not None], s2p)]
    for i in range(4):   # centered on the league: a comparison, not a bonus
        m = sum(v[i] for v in tilt.values()) / len(tilt)
        for v in tilt.values():
            v[i] -= m
    base_o = {tm: by[tm]["ortg"] - avg_o for tm in by}
    base_d = {tm: avg_d - by[tm]["drtg"] for tm in by}

    def vs(a, b):   # a's offense and defense above average against b
        ot, dt, op, dp = tilt[a]
        x, pace = net[b], tempo[b] - avg_t
        return base_o[a] + ot * x + op * pace, base_d[a] + dt * x + dp * pace

    order = sorted(by, key=lambda tm: -net[tm])
    rate = {}
    for _ in range(50):
        for i, tm in enumerate(order):
            peers = order[max(0, i - RATE_PEERS):i] + order[i + 1:i + 1 + RATE_PEERS]
            vals = [vs(tm, b) for b in peers] or [(base_o[tm], base_d[tm])]
            rate[tm] = (sum(v[0] for v in vals) / len(vals), sum(v[1] for v in vals) / len(vals))
        new = sorted(by, key=lambda tm: -(rate[tm][0] + rate[tm][1]))
        if new == order:
            break
        order = new

    def h2h(a, b):   # a's predicted margin per 100 over b, both teams' tilts
        ao, ad = vs(a, b)
        bo, bd = vs(b, a)
        return (ao - bd) + (ad - bo)

    for _ in range(N):
        swapped = False
        for i in range(N - 1):
            if h2h(order[i + 1], order[i]) > 0:
                order[i], order[i + 1] = order[i + 1], order[i]
                swapped = True
        if not swapped:
            break

    # extras
    change = {}
    if skey == "2627":
        try:
            import datetime as _dt
            dr = json.load(open("daily_ranks/2026-27.json"))
            days = sorted((_dt.datetime.strptime(k, "%m/%d/%Y").date(), v) for k, v in dr.items() if k != "preseason")
            if days:
                cut = days[-1][0] - _dt.timedelta(days=30)
                old = [v for d, v in days if d <= cut]
                if old and old[-1].get("net"):
                    for tm in by:
                        if tm in old[-1]["net"]:
                            change[tm] = round(by[tm]["net_rtg"] - old[-1]["net"][tm], 1)
        except Exception:
            pass
    resume = {}
    try:
        wab = json.load(open(_WAB_FILES[skey])) if skey in _WAB_FILES else []
        wab = wab if isinstance(wab, list) else wab.get("teams", [])
        for i, r in enumerate(sorted(wab, key=lambda r: -(r.get("wab") or 0))):
            resume[r.get("team")] = i + 1
    except Exception:
        pass
    home = {}
    for tm, rows in games.items():
        hm = [r[2] + r[3] for r in rows if r[4] == "Home"]
        aw = [r[2] + r[3] for r in rows if r[4] == "Away"]
        if len(hm) >= 2 and len(aw) >= 2:
            home[tm] = sum(hm) / len(hm) - sum(aw) / len(aw)
    # Team badges (EvanMiya's team emojis): each game's result against expectation (offense + defense, per 100)
    def _dkey(d):
        try:
            m, dd, y = d.split("/")
            return (int(y), int(m), int(dd))
        except Exception:
            return (0, 0, 0)

    form = {}
    for tm, rows in games.items():
        seq = [(r[5], r[2] + r[3], r[6]) for r in rows]
        seq.sort(key=lambda x: _dkey(x[0]))
        if len(seq) < 6:
            continue
        res = [x[1] for x in seq]
        mu = sum(res) / len(res)
        sd = (sum((v - mu) ** 2 for v in res) / len(res)) ** 0.5
        last = res[-5:]
        kk = max(3, len(res) // 3)   # momentum: the last third of the games against the rest
        form[tm] = {"sd": sd, "n": len(res), "last": sum(last) / 5, "w5": sum(1 for x in seq[-5:] if x[2] == "W"),
                    "trend": (sum(last) / 5 - sum(res[:-5]) / len(res[:-5])) if len(res) >= 10 else None,
                    "mom": sum(res[-kk:]) / kk - sum(res[:-kk]) / len(res[:-kk])}

    def _pct(vals, q):
        v = sorted(vals)
        return v[min(len(v) - 1, int(q * len(v)))] if v else None

    sds = [f["sd"] for f in form.values() if f["n"] >= 8]
    hi_sd, lo_sd = _pct(sds, 0.85), _pct(sds, 0.15)
    lasts = [f["last"] for f in form.values()]
    hi_l, lo_l = _pct(lasts, 0.85), _pct(lasts, 0.15)
    trs = [f["trend"] for f in form.values() if f["trend"] is not None]
    hi_t, lo_t = _pct(trs, 0.85), _pct(trs, 0.15)
    tilts = sorted(tilt[tm][0] + tilt[tm][1] for tm in tilt)
    hi_tilt = tilts[min(len(tilts) - 1, int(0.85 * len(tilts)))] if tilts else None
    badges = {}
    for i, tm in enumerate(order):
        f, b = form.get(tm), []
        if f:
            if f["n"] >= 8 and hi_sd is not None and f["sd"] >= hi_sd:
                b.append("volatile")
            elif f["n"] >= 8 and lo_sd is not None and f["sd"] <= lo_sd:
                b.append("consistent")
            if f["last"] >= hi_l and f["last"] > 0 and f["w5"] >= 4:
                b.append("hot")
            elif f["last"] <= lo_l and f["last"] < 0 and f["w5"] <= 1:
                b.append("cold")
            if f["trend"] is not None and f["trend"] >= hi_t and f["trend"] >= 5:
                b.append("up")
            elif f["trend"] is not None and f["trend"] <= lo_t and f["trend"] <= -5:
                b.append("down")
        if hi_tilt is not None and tilt[tm][0] + tilt[tm][1] >= hi_tilt and i >= N // 4 and len(games.get(tm, [])) >= 6:
            b.append("cinderella")
        badges[tm] = b
    rk = lambda d, rev=True: {tm: i + 1 for i, tm in enumerate(sorted(d, key=lambda k: -d[k] if rev else d[k]))}
    off_rk = rk({tm: rate[tm][0] for tm in by})
    def_rk = rk({tm: rate[tm][1] for tm in by})
    tmp_rk = rk(tempo)
    home_rk = rk(home)
    net_rk = rk(net)
    out = []
    for i, tm in enumerate(order):
        t, ru = by[tm], (runs or {}).get(tm) or {}
        g = ru.get("g") or 0
        ot, dt, op, dp = tilt[tm]
        out.append({
            "team": tm, "conference": t.get("conference", ""), "rank_rel": i + 1,
            "o_rate": round(rate[tm][0], 2), "d_rate": round(rate[tm][1], 2),
            "rel_rating": round(rate[tm][0] + rate[tm][1], 2),
            "net_rtg": t.get("net_rtg"), "rank_net": net_rk[tm],
            "opp_adjust": round(ot + dt, 3), "pace_adjust": round(op + dp, 3),
            "o_tilt": round(ot, 3), "d_tilt": round(dt, 3), "o_ptilt": round(op, 3), "d_ptilt": round(dp, 3),
            "change": change.get(tm),
            "ks_pg": round(ru["ks"] / g, 2) if g else None, "ksa_pg": round(ru["ks_a"] / g, 2) if g else None,
            "ksm_pg": round((ru["ks"] - ru["ks_a"]) / g, 2) if g else None,
            "ks": ru.get("ks") if g else None, "ksa": ru.get("ks_a") if g else None,
            "tempo": round(tempo[tm], 1), "rank_off": off_rk[tm], "rank_def": def_rk[tm], "rank_tempo": tmp_rk[tm],
            "rank_resume": resume.get(tm), "rank_home": home_rk.get(tm),
            "home_adv": round(home[tm], 1) if tm in home else None,
            "badges": badges.get(tm, []),
            "momentum": round(form[tm]["mom"], 1) if tm in form else None,
            "volatility": round(form[tm]["sd"], 1) if tm in form else None,
        })
    return out


def generate_html(players, teams, conf_players, conf_teams, teams_2024=None, conf_teams_2024=None,
                  players_2024=None, conf_players_2024=None, storylines_2024=None,
                  teams_2023=None, conf_teams_2023=None,
                  players_2023=None, conf_players_2023=None, storylines_2023=None,
                  teams_2022=None, conf_teams_2022=None,
                  players_2022=None, conf_players_2022=None, storylines_2022=None,
                  teams_2021=None, conf_teams_2021=None,
                  players_2021=None, conf_players_2021=None, storylines_2021=None,
                  teams_2019=None, conf_teams_2019=None,
                  players_2019=None, conf_players_2019=None, storylines_2019=None,
                  rpi_data_2526=None, rpi_data_2425=None,
                  rpi_data_2324=None, rpi_data_2223=None, rpi_data_2122=None, rpi_data_1920=None,
                  teams_1819=None, conf_teams_1819=None,
                  players_1819=None, conf_players_1819=None, storylines_1819=None,
                  teams_1718=None, conf_teams_1718=None,
                  players_1718=None, conf_players_1718=None, storylines_1718=None,
                  teams_1617=None, conf_teams_1617=None,
                  players_1617=None, conf_players_1617=None, storylines_1617=None,
                  rpi_data_1819=None, rpi_data_1718=None, rpi_data_1617=None, height_data=None,
                  storylines_current=None, champion_data=None, game_boxes=None,
                  team_rosters=None, conf_ff=None, moorpark_lineups=None,
                  team_keys=None,
                  teams_2025=None, conf_teams_2025=None, players_2025=None,
                  conf_players_2025=None, storylines_2025=None, rpi_data_2627=None,
                  subset_by_season=None):
    """Generate a self-contained sortable HTML leaderboard with team/individual toggle."""
    subset_by_season = subset_by_season or {}
    teams_2025 = teams_2025 or []
    conf_teams_2025 = conf_teams_2025 or []
    players_2025 = players_2025 or []
    conf_players_2025 = conf_players_2025 or []
    storylines_2025 = storylines_2025 or {}
    rpi_data_2627 = rpi_data_2627 or []
    _cur_sub = subset_by_season.get("2627", {})
    last5_teams = _cur_sub.get("last5_teams", [])
    last10_teams = _cur_sub.get("last10_teams", [])
    playoff_teams = _cur_sub.get("playoff_teams", [])
    last5_players = _cur_sub.get("last5_players", [])
    last10_players = _cur_sub.get("last10_players", [])
    playoff_players = _cur_sub.get("playoff_players", [])
    if teams_2024 is None:
        teams_2024 = []
    if conf_teams_2024 is None:
        conf_teams_2024 = []
    if players_2024 is None:
        players_2024 = []
    if conf_players_2024 is None:
        conf_players_2024 = []
    if storylines_2024 is None:
        storylines_2024 = {}
    if teams_2023 is None:
        teams_2023 = []
    if conf_teams_2023 is None:
        conf_teams_2023 = []
    if players_2023 is None:
        players_2023 = []
    if conf_players_2023 is None:
        conf_players_2023 = []
    if storylines_2023 is None:
        storylines_2023 = {}
    if teams_2022 is None:
        teams_2022 = []
    if conf_teams_2022 is None:
        conf_teams_2022 = []
    if players_2022 is None:
        players_2022 = []
    if conf_players_2022 is None:
        conf_players_2022 = []
    if storylines_2022 is None:
        storylines_2022 = {}
    if teams_2021 is None:
        teams_2021 = []
    if conf_teams_2021 is None:
        conf_teams_2021 = []
    if players_2021 is None:
        players_2021 = []
    if conf_players_2021 is None:
        conf_players_2021 = []
    if storylines_2021 is None:
        storylines_2021 = {}
    if rpi_data_2526 is None:
        rpi_data_2526 = []
    if rpi_data_2425 is None:
        rpi_data_2425 = []
    if rpi_data_2324 is None:
        rpi_data_2324 = []
    if rpi_data_2223 is None:
        rpi_data_2223 = []
    if rpi_data_2122 is None:
        rpi_data_2122 = []
    if rpi_data_1920 is None:
        rpi_data_1920 = []
    if teams_2019 is None:
        teams_2019 = []
    if conf_teams_2019 is None:
        conf_teams_2019 = []
    if players_2019 is None:
        players_2019 = []
    if conf_players_2019 is None:
        conf_players_2019 = []
    if storylines_2019 is None:
        storylines_2019 = {}
    if teams_1819 is None:
        teams_1819 = []
    if conf_teams_1819 is None:
        conf_teams_1819 = []
    if players_1819 is None:
        players_1819 = []
    if conf_players_1819 is None:
        conf_players_1819 = []
    if storylines_1819 is None:
        storylines_1819 = {}
    if teams_1718 is None:
        teams_1718 = []
    if conf_teams_1718 is None:
        conf_teams_1718 = []
    if players_1718 is None:
        players_1718 = []
    if conf_players_1718 is None:
        conf_players_1718 = []
    if storylines_1718 is None:
        storylines_1718 = {}
    if teams_1617 is None:
        teams_1617 = []
    if conf_teams_1617 is None:
        conf_teams_1617 = []
    if players_1617 is None:
        players_1617 = []
    if conf_players_1617 is None:
        conf_players_1617 = []
    if storylines_1617 is None:
        storylines_1617 = {}
    if rpi_data_1819 is None:
        rpi_data_1819 = []
    if rpi_data_1718 is None:
        rpi_data_1718 = []
    if rpi_data_1617 is None:
        rpi_data_1617 = []
    if height_data is None:
        height_data = {"ranked": [], "missing": []}
    if champion_data is None:
        champion_data = {}
    def _team_logo_slug(name: str) -> str:
        return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    team_logo_names = sorted({
        *(t.get("team", "") for t in teams),
        *(t.get("team", "") for t in teams_2025),
        *(t.get("team", "") for t in teams_2024),
        *(t.get("team", "") for t in teams_2023),
        *(t.get("team", "") for t in teams_2022),
        *(t.get("team", "") for t in teams_2021),
        *(t.get("team", "") for t in teams_2019),
        *(t.get("team", "") for t in teams_1819),
        *(t.get("team", "") for t in teams_1718),
        *(t.get("team", "") for t in teams_1617),
    } - {""})
    team_logos_json = _embed({name: f"team_logos/{_team_logo_slug(name)}.png" for name in team_logo_names})
    attach_player_jerseys(players, "2026-27 Teams Schedules")
    attach_player_jerseys(conf_players, "2026-27 Teams Schedules")
    # Jerseys for every season (box scores live in each season's schedules dir)
    for _pl, _cpl, _dir in [
        (players_2025, conf_players_2025, "2025-26 Teams Schedules"),
        (players_2024, conf_players_2024, "2024-25 Teams Schedules"),
        (players_2023, conf_players_2023, "2023-24 Teams Schedules"),
        (players_2022, conf_players_2022, "2022-23 Teams Schedules"),
        (players_2021, conf_players_2021, "2021-22 Teams Schedules"),
        (players_2019, conf_players_2019, "2019-20 Teams Schedules"),
        (players_1819, conf_players_1819, "2018-19 Teams Schedules"),
        (players_1718, conf_players_1718, "2017-18 Teams Schedules"),
        (players_1617, conf_players_1617, "2016-17 Teams Schedules"),
    ]:
        attach_player_jerseys(_pl, _dir)
        attach_player_jerseys(_cpl, _dir)
    # PORPAGATU! for every season (full + conference-only contexts)
    for _pl, _tm in [
        (players, teams), (conf_players, conf_teams),
        (players_2025, teams_2025), (conf_players_2025, conf_teams_2025),
        (players_2024, teams_2024), (conf_players_2024, conf_teams_2024),
        (players_2023, teams_2023), (conf_players_2023, conf_teams_2023),
        (players_2022, teams_2022), (conf_players_2022, conf_teams_2022),
        (players_2021, teams_2021), (conf_players_2021, conf_teams_2021),
        (players_2019, teams_2019), (conf_players_2019, conf_teams_2019),
        (players_1819, teams_1819), (conf_players_1819, conf_teams_1819),
        (players_1718, teams_1718), (conf_players_1718, conf_teams_1718),
        (players_1617, teams_1617), (conf_players_1617, conf_teams_1617),
    ]:
        attach_porpagatu(_pl, _tm)
        attach_win_shares_per(_pl, _tm)
    # Every season gets its badges, ranked within that season; every season since 2017-18 together is the Hall of
    # Fame pool
    _seasons = [(players, teams, conf_players, conf_teams), (players_2025, teams_2025, conf_players_2025, conf_teams_2025),
                (players_2024, teams_2024, conf_players_2024, conf_teams_2024), (players_2023, teams_2023, conf_players_2023, conf_teams_2023),
                (players_2022, teams_2022, conf_players_2022, conf_teams_2022), (players_2021, teams_2021, conf_players_2021, conf_teams_2021),
                (players_2019, teams_2019, conf_players_2019, conf_teams_2019), (players_1819, teams_1819, conf_players_1819, conf_teams_1819),
                (players_1718, teams_1718, conf_players_1718, conf_teams_1718),
                (players_1617, teams_1617, conf_players_1617, conf_teams_1617)]
    for _pl, _tm, _cp, _ct in _seasons:
        if _pl:
            attach_badges(_pl, [x[0] for x in _seasons if x[0] is not _pl and x[0]], _tm, _cp, _ct)
    attach_similar_players(
        {"2627": players, "2526": players_2025, "2425": players_2024, "2324": players_2023,
         "2223": players_2022, "2122": players_2021, "1920": players_2019,
         "1819": players_1819, "1718": players_1718, "1617": players_1617},
        team_rosters)
    rpi_data_2627_json = _embed(rpi_data_2627)
    rpi_data_2526_json = _embed(rpi_data_2526)
    rpi_data_2425_json = _embed(rpi_data_2425)
    rpi_data_2324_json = _embed(rpi_data_2324)
    rpi_data_2223_json = _embed(rpi_data_2223)
    rpi_data_2122_json = _embed(rpi_data_2122)
    rpi_data_1920_json = _embed(rpi_data_1920)
    teams_2019_json = _embed(_slim_games(teams_2019))
    conf_teams_2019_json = _embed(_strip_conf_games(conf_teams_2019))
    players_2019_json = _embed(players_2019)
    conf_players_2019_json = _embed(conf_players_2019)
    storylines_2019_json = _embed(storylines_2019)
    rpi_data_1819_json = _embed(rpi_data_1819)
    rpi_data_1718_json = _embed(rpi_data_1718)
    rpi_data_1617_json = _embed(rpi_data_1617)
    height_data_json = _embed(height_data)
    try:   # Misc -> Kills: kill shots (10-0 runs) and kills (3 stops in a row), current season's play-by-play
        import pbp_runs
        runs_cur = pbp_runs.season_runs()
        runs_data_json = _embed(runs_cur)
    except Exception as e:
        print(f"  kills table skipped: {e}")
        runs_cur = {}
        runs_data_json = _embed({})
    champion_data_json = _embed(champion_data)
    conf_ff_json = _embed(conf_ff or {})
    moorpark_lineups_json = _embed({} if (moorpark_lineups or {}).get("team", "Moorpark") in LINEUPS_HIDDEN else moorpark_lineups)
    team_keys_json = _embed(team_keys or {})
    school_colors_json = _embed(SCHOOL_COLORS)
    school_secondary_colors_json = _embed(SCHOOL_SECONDARY_COLORS)
    teams_1819_json = _embed(_slim_games(teams_1819))
    conf_teams_1819_json = _embed(_strip_conf_games(conf_teams_1819))
    players_1819_json = _embed(players_1819)
    conf_players_1819_json = _embed(conf_players_1819)
    storylines_1819_json = _embed(storylines_1819)
    teams_1718_json = _embed(_slim_games(teams_1718))
    conf_teams_1718_json = _embed(_strip_conf_games(conf_teams_1718))
    players_1718_json = _embed(players_1718)
    conf_players_1718_json = _embed(conf_players_1718)
    storylines_1718_json = _embed(storylines_1718)
    teams_1617_json = _embed(_slim_games(teams_1617))
    conf_teams_1617_json = _embed(_strip_conf_games(conf_teams_1617))
    players_1617_json = _embed(players_1617)
    conf_players_1617_json = _embed(conf_players_1617)
    storylines_1617_json = _embed(storylines_1617)
    players_json = _embed(players)
    teams_json = _embed(_slim_games(teams))
    # the seasons each team has no data for (no team that year): its team page hides those season links
    _st = {"2627": teams, "2526": teams_2025, "2425": teams_2024, "2324": teams_2023, "2223": teams_2022,
           "2122": teams_2021, "1920": teams_2019, "1819": teams_1819, "1718": teams_1718, "1617": teams_1617}
    # only seasons with data loaded: a --fast build has no past seasons, and hid every team's season links but "27"
    # (12/2/2026)
    _st = {k: v for k, v in _st.items() if v}
    _have = {k: {t_["team"] for t_ in (v or [])} for k, v in _st.items()}
    _all = set().union(*_have.values())
    season_missing_json = json.dumps({tm: [k for k in _st if tm not in _have[k]] for tm in sorted(_all)
                                      if any(tm not in _have[k] for k in _st)}, separators=(",", ":"))
    conf_players_json = _embed(conf_players)
    conf_teams_json = _embed(_strip_conf_games(conf_teams))
    last5_teams_json = _embed(last5_teams)
    last10_teams_json = _embed(last10_teams)
    playoff_teams_json = _embed(playoff_teams)
    last5_players_json = _embed(last5_players)
    last10_players_json = _embed(last10_players)
    playoff_players_json = _embed(playoff_players)
    conf_teams_2025_json = _embed(_strip_conf_games(conf_teams_2025))
    players_2025_json = _embed(players_2025)
    conf_players_2025_json = _embed(conf_players_2025)
    storylines_2025_json = _embed(storylines_2025)
    conf_teams_2024_json = _embed(_strip_conf_games(conf_teams_2024))
    players_2024_json = _embed(players_2024)
    conf_players_2024_json = _embed(conf_players_2024)
    storylines_2024_json = _embed(storylines_2024)
    storylines_2023_json = _embed(storylines_2023)
    players_2023_json = _embed(players_2023)
    conf_players_2023_json = _embed(conf_players_2023)
    players_2022_json = _embed(players_2022)
    conf_players_2022_json = _embed(conf_players_2022)
    storylines_2022_json = _embed(storylines_2022)
    players_2021_json = _embed(players_2021)
    conf_players_2021_json = _embed(conf_players_2021)
    storylines_2021_json = _embed(storylines_2021)
    storylines = storylines_current if storylines_current is not None else load_storylines()
    storylines_json = _embed(storylines)
    timestamp = datetime.now().strftime("%B %d, %Y %I:%M %p")

    # Load WAB results
    wab_path = Path("wab_results.json")
    wab_data = []
    if wab_path.exists():
        try:
            with open(wab_path) as f:
                raw = json.load(f)
            # Attach region from CONFERENCES lookup
            conf_to_region = dict(CONF_REGION)
            for entry in raw:
                entry["region"] = conf_to_region.get(entry.get("conference", ""), "")
            wab_data = raw
        except Exception as e:
            print(f"  Warning: could not load wab_results.json: {e}")
    wab_2025_json = _embed(wab_data)  # wab_results.json holds 2025-26
    wab_data_cur = []
    if Path("wab_results_2026_27.json").exists():
        try:
            wab_data_cur = json.load(open("wab_results_2026_27.json"))
            _c2r = dict(CONF_REGION)
            for entry in wab_data_cur:
                entry["region"] = _c2r.get(entry.get("conference", ""), "")
        except Exception as e:
            print(f"  Warning: could not load wab_results_2026_27.json: {e}")
    wab_json = _embed(wab_data_cur)

    # Load 2024-25 WAB results
    wab_path_2024 = Path("wab_results_2024_25.json")
    wab_data_2024 = []
    if wab_path_2024.exists():
        try:
            with open(wab_path_2024) as f:
                raw2 = json.load(f)
            conf_to_region = dict(CONF_REGION)
            for entry in raw2:
                entry["region"] = conf_to_region.get(entry.get("conference", ""), "")
            wab_data_2024 = raw2
        except Exception as e:
            print(f"  Warning: could not load wab_results_2024_25.json: {e}")
    wab_2024_json = _embed(wab_data_2024)

    # Load 2023-24 WAB results
    wab_path_2023 = Path("wab_results_2023_24.json")
    wab_data_2023 = []
    if wab_path_2023.exists():
        try:
            with open(wab_path_2023) as f:
                raw3 = json.load(f)
            conf_to_region = dict(CONF_REGION)
            for entry in raw3:
                entry["region"] = conf_to_region.get(entry.get("conference", ""), "")
            wab_data_2023 = raw3
        except Exception as e:
            print(f"  Warning: could not load wab_results_2023_24.json: {e}")
    wab_2023_json = _embed(wab_data_2023)

    # Load 2022-23 WAB results
    wab_path_2022 = Path("wab_results_2022_23.json")
    wab_data_2022 = []
    if wab_path_2022.exists():
        try:
            with open(wab_path_2022) as f:
                raw4 = json.load(f)
            conf_to_region = dict(CONF_REGION)
            for entry in raw4:
                entry["region"] = conf_to_region.get(entry.get("conference", ""), "")
            wab_data_2022 = raw4
        except Exception as e:
            print(f"  Warning: could not load wab_results_2022_23.json: {e}")
    wab_2022_json = _embed(wab_data_2022)

    # Load 2021-22 WAB results
    wab_path_2021 = Path("wab_results_2021_22.json")
    wab_data_2021 = []
    if wab_path_2021.exists():
        try:
            with open(wab_path_2021) as f:
                raw5 = json.load(f)
            conf_to_region = dict(CONF_REGION)
            for entry in raw5:
                entry["region"] = conf_to_region.get(entry.get("conference", ""), "")
            wab_data_2021 = raw5
        except Exception as e:
            print(f"  Warning: could not load wab_results_2021_22.json: {e}")
    wab_2021_json = _embed(wab_data_2021)

    # Load split WAB simulation data (North/South, bubble @24)
    wab_sim_2526 = {'north': [], 'south': []}
    sim_path_2526 = Path('wab_sim_split24.json')
    if sim_path_2526.exists():
        try:
            wab_sim_2526 = json.load(open(sim_path_2526))
        except Exception as e:
            print(f'  Warning: could not load wab_sim_split24.json: {e}')
    wab_sim_2526_json = _embed(wab_sim_2526)
    wab_sim_2627 = {'north': [], 'south': []}
    if Path('wab_sim_split24_2026_27.json').exists():   # compute_wab_sim.py --season 2026-27 (nightly rebuild)
        try:
            wab_sim_2627 = json.load(open('wab_sim_split24_2026_27.json'))
        except Exception as e:
            print(f'  Warning: could not load wab_sim_split24_2026_27.json: {e}')
    wab_sim_2627_json = _embed(wab_sim_2627)

    wab_sim_2425 = {'north': [], 'south': []}
    sim_path_2425 = Path('wab_sim_split24_2024_25.json')
    if sim_path_2425.exists():
        try:
            wab_sim_2425 = json.load(open(sim_path_2425))
        except Exception as e:
            print(f'  Warning: could not load wab_sim_split24_2024_25.json: {e}')
    wab_sim_2425_json = _embed(wab_sim_2425)

    wab_sim_2324 = {'north': [], 'south': []}
    sim_path_2324 = Path('wab_sim_split24_2023_24.json')
    if sim_path_2324.exists():
        try:
            wab_sim_2324 = json.load(open(sim_path_2324))
        except Exception as e:
            print(f'  Warning: could not load wab_sim_split24_2023_24.json: {e}')
    wab_sim_2324_json = _embed(wab_sim_2324)

    wab_sim_2223 = {'north': [], 'south': []}
    sim_path_2223 = Path('wab_sim_split24_2022_23.json')
    if sim_path_2223.exists():
        try:
            wab_sim_2223 = json.load(open(sim_path_2223))
        except Exception as e:
            print(f'  Warning: could not load wab_sim_split24_2022_23.json: {e}')
    wab_sim_2223_json = _embed(wab_sim_2223)

    wab_sim_2122 = {'north': [], 'south': []}
    wab_sim_2122_json = _embed(wab_sim_2122)

    wab_sim_1920 = {'north': [], 'south': []}
    wab_sim_1920_json = _embed(wab_sim_1920)

    # Helper: compute historical daily NET RTG rankings from a teams list
    from collections import defaultdict
    from datetime import datetime as dt_parse
    _CDR_DECAY = 0.60
    _CDR_FADE  = 5
    _DR_HCA = 3.0
    _DR_REG_GAMES = 10
    _DR_DAMPEN = 0.5
    _DR_MAX_ITER = 25
    _DR_REC_MIN = 0.90
    _DR_REC_MAX = 1.10
    _DR_IMP_BASE = 0.95
    _DR_IMP_MARGIN = 0.05
    _DR_IMP_OPP = 0.03
    _DR_IMP_SCALE = 25.0
    def compute_daily_ranks(team_list, prior_teams=None, fade_prior=False):
        def parse_date(d):
            for fmt in ("%m/%d/%Y", "%m/%d/%y"):
                try:
                    return dt_parse.strptime(d, fmt)
                except ValueError:
                    continue
            return dt_parse(2099, 1, 1)
        team_names = [t.get("team") for t in team_list if t.get("team")]
        team_events = {name: [] for name in team_names}
        for t in team_list:
            tname = t.get("team")
            if not tname:
                continue
            for gr in t.get("game_ratings", []):
                if not (gr.get("ortg") and gr.get("drtg") and gr.get("date")):
                    continue
                canonical = gr.get("canonical_opponent")
                if not canonical or canonical not in team_events:
                    continue
                team_events[tname].append({
                    "date": gr["date"],
                    "date_obj": parse_date(gr["date"]),
                    "ortg": float(gr["ortg"]),
                    "drtg": float(gr["drtg"]),
                    "opp": canonical,
                    "loc": gr.get("location", ""),
                    "team_score": float(_court_pts(gr)[0]),
                    "opp_score": float(_court_pts(gr)[1]),
                })

        all_dates = sorted({e["date"] for vals in team_events.values() for e in vals}, key=parse_date)

        prior_seed, prior_rating = {}, {}
        if prior_teams:
            _cur_v = [t for t in team_list if t.get("ortg", 0) > 0 and t.get("drtg", 0) > 0]
            _pri_v = [t for t in prior_teams if t.get("ortg", 0) > 0 and t.get("drtg", 0) > 0]
            if _cur_v and _pri_v:
                _lg_oc = sum(t["ortg"] for t in _cur_v) / len(_cur_v)
                _lg_dc = sum(t["drtg"] for t in _cur_v) / len(_cur_v)
                _lg_op = sum(t["ortg"] for t in _pri_v) / len(_pri_v)
                _lg_dp = sum(t["drtg"] for t in _pri_v) / len(_pri_v)
                _prior_map = {t["team"]: t for t in _pri_v}
                for t in _cur_v:
                    p = _prior_map.get(t["team"])
                    if p and fade_prior:   # last season's rating: the rank starts here and fades out as games come in
                        prior_rating[t["team"]] = {"ortg": _lg_oc + p["ortg"] - _lg_op, "drtg": _lg_dc + p["drtg"] - _lg_dp}
                for t in _cur_v:
                    p = _prior_map.get(t["team"])
                    if not p:
                        continue
                    prior_seed[t["team"]] = {
                        "ortg": _lg_oc + (p["ortg"] - _lg_op) * _CDR_DECAY,
                        "drtg": _lg_dc + (p["drtg"] - _lg_dp) * _CDR_DECAY,
                    }

        ranks = {}
        if prior_rating:   # before any game: last season's order
            pre = sorted(((t, r["ortg"] - r["drtg"]) for t, r in prior_rating.items() if t in team_events), key=lambda x: -x[1])
            ranks["preseason"] = {t: i + 1 for i, (t, _) in enumerate(pre)}
        for d_str in all_dates:
            cutoff = parse_date(d_str)
            games_up_to = {
                t: [e for e in evs if e["date_obj"] <= cutoff]
                for t, evs in team_events.items()
            }

            date_buckets = {}
            for evs in games_up_to.values():
                for e in evs:
                    b = date_buckets.setdefault(e["date"], {"o": [], "d": []})
                    b["o"].append(e["ortg"])
                    b["d"].append(e["drtg"])
            date_base = {
                ds: {
                    "ortg": (sum(v["o"]) / len(v["o"])) if v["o"] else 100.0,
                    "drtg": (sum(v["d"]) / len(v["d"])) if v["d"] else 100.0,
                }
                for ds, v in date_buckets.items()
            }

            seeds = {}
            for t in team_names:
                if t in prior_seed:
                    seeds[t] = dict(prior_seed[t])
                    continue
                evs = games_up_to.get(t, [])
                if evs:
                    seeds[t] = {
                        "ortg": sum(e["ortg"] for e in evs) / len(evs),
                        "drtg": sum(e["drtg"] for e in evs) / len(evs),
                    }
                else:
                    seeds[t] = {"ortg": 100.0, "drtg": 100.0}

            target_o = sum(v["ortg"] for v in seeds.values()) / max(len(seeds), 1)
            target_d = sum(v["drtg"] for v in seeds.values()) / max(len(seeds), 1)
            current = {t: dict(v) for t, v in seeds.items()}

            season_start = min((e["date_obj"] for evs in games_up_to.values() for e in evs), default=cutoff)
            season_end = cutoff

            def _game_weight(e, opp_net):
                rec = 1.0
                if season_end > season_start:
                    frac = (e["date_obj"] - season_start).days / (season_end - season_start).days
                    frac = max(0.0, min(1.0, frac))
                    rec = _DR_REC_MIN + (_DR_REC_MAX - _DR_REC_MIN) * frac
                margin = abs(e["team_score"] - e["opp_score"])
                margin_term = min(margin, _DR_IMP_SCALE) / _DR_IMP_SCALE
                opp_term = min(abs(opp_net), _DR_IMP_SCALE) / _DR_IMP_SCALE
                imp = _DR_IMP_BASE + _DR_IMP_MARGIN * margin_term + _DR_IMP_OPP * opp_term
                return rec * imp

            for _ in range(_DR_MAX_ITER):
                new_r = {}
                for t in team_names:
                    evs = games_up_to.get(t, [])
                    if not evs:
                        new_r[t] = dict(prior_rating.get(t) or {"ortg": target_o, "drtg": target_d})
                        continue
                    ao, ad = [], []
                    for e in evs:
                        opp = e["opp"]
                        if opp not in current:
                            ao.append((e["ortg"], 1.0))
                            ad.append((e["drtg"], 1.0))
                            continue
                        hco = hcd = 0.0
                        if e["loc"] == "Home":
                            hco = -_DR_HCA / 2
                            hcd = +_DR_HCA / 2
                        elif e["loc"] == "Away":
                            hco = +_DR_HCA / 2
                            hcd = -_DR_HCA / 2
                        opp_d = current[opp]["drtg"]
                        opp_o = current[opp]["ortg"]
                        opp_net = opp_o - opp_d
                        b = date_base.get(e["date"], {"ortg": target_o, "drtg": target_d})
                        w = _game_weight(e, opp_net)
                        ao.append((e["ortg"] + hco - opp_d + b["drtg"], w))
                        ad.append((e["drtg"] + hcd - opp_o + b["ortg"], w))

                    if ao and ad:
                        swo = sum(w for _, w in ao)
                        swd = sum(w for _, w in ad)
                        go = sum(v * w for v, w in ao) / swo if swo else target_o
                        gd = sum(v * w for v, w in ad) / swd if swd else target_d
                        n_eff = min(swo, swd)
                        pr = prior_rating.get(t)
                        if pr:   # last season's rating as virtual games, fading as in update_advanced_analytics
                            pw = _prior_weight(len(evs), d_str, "2026-27" if fade_prior else "")
                            reg_o = (n_eff * go + pw * pr["ortg"]) / (n_eff + pw)
                            reg_d = (n_eff * gd + pw * pr["drtg"]) / (n_eff + pw)
                        else:
                            blend = n_eff / (n_eff + _DR_REG_GAMES)
                            reg_o = blend * go + (1 - blend) * target_o
                            reg_d = blend * gd + (1 - blend) * target_d
                        new_r[t] = {
                            "ortg": _DR_DAMPEN * reg_o + (1 - _DR_DAMPEN) * current[t]["ortg"],
                            "drtg": _DR_DAMPEN * reg_d + (1 - _DR_DAMPEN) * current[t]["drtg"],
                        }
                    else:
                        new_r[t] = {"ortg": target_o, "drtg": target_d}

                avg_o = sum(v["ortg"] for v in new_r.values()) / max(len(new_r), 1)
                avg_d = sum(v["drtg"] for v in new_r.values()) / max(len(new_r), 1)
                so = target_o - avg_o
                sd = target_d - avg_d
                for t in new_r:
                    new_r[t]["ortg"] += so
                    new_r[t]["drtg"] += sd

                max_change = max(
                    max(abs(new_r[t]["ortg"] - current[t]["ortg"]), abs(new_r[t]["drtg"] - current[t]["drtg"]))
                    for t in team_names
                ) if team_names else 0.0
                current = new_r
                if max_change < 0.05:
                    break

            team_nets = [(t, current[t]["ortg"] - current[t]["drtg"]) for t in team_names]
            team_nets.sort(key=lambda x: -x[1])
            ranks[d_str] = {tname: i + 1 for i, (tname, _) in enumerate(team_nets)}

        return ranks

    # Compute current-season daily rankings with iterative as-of-date logic
    # the current season shows saved ranks (rank_history.py): each game's rank is the one it carried into tip-off
    # FanMatch -> Ratings archive: every FanMatch date's morning = the leaderboard's save the night before (daily_ranks)
    _archive = ratings_archive(teams or [], [r["date"] for r in (storylines or {}).get("fanmatch_games") or []])
    daily_ranks = _rank_history.update("2026-27", teams or [],
                                       compute_daily_ranks(teams or [], prior_teams=teams_2025 or [], fade_prior=True),
                                       tempo=_archive.pop("_tempo_now", None))
    daily_ranks_json = _embed(daily_ranks)
    ratings_archive_json = _embed(_archive)

    daily_ranks_2025 = compute_daily_ranks(teams_2025 or [], prior_teams=teams_2024 or [])
    daily_ranks_2025_json = _embed(daily_ranks_2025)
    # Compute 2024-25 daily rankings using the same helper
    daily_ranks_2024 = compute_daily_ranks(teams_2024 or [], prior_teams=teams_2023 or [])
    daily_ranks_2024_json = _embed(daily_ranks_2024)

    all_teams = []
    for conf_info in CONFERENCES.values():
        all_teams.extend(conf_info["teams"])
    all_teams.sort()

    # Compute league averages for team detail view
    valid_teams = [t for t in teams if t["ortg"] > 0]
    n = len(valid_teams) if valid_teams else 1
    league_avg = {}
    for key in ["ortg", "drtg", "tempo", "net_rtg", "efg_pct", "tov_pct", "oreb_pct",
                "ft_rate", "ts_pct", "opp_efg_pct", "dreb_pct", "opp_tov_pct",
                "opp_ft_rate", "opp_ts_pct", "sos", "ncsos"]:
        league_avg[key] = round(sum(t.get(key, 0) for t in valid_teams) / n, 1)
    # Shooting averages from totals
    tot_fgm = sum(t["totals"].get("FGM", 0) for t in valid_teams)
    tot_fga = sum(t["totals"].get("FGA", 0) for t in valid_teams)
    tot_3pm = sum(t["totals"].get("3PM", 0) for t in valid_teams)
    tot_3pa = sum(t["totals"].get("3PA", 0) for t in valid_teams)
    tot_ftm = sum(t["totals"].get("FTM", 0) for t in valid_teams)
    tot_fta = sum(t["totals"].get("FTA", 0) for t in valid_teams)
    league_avg["fg_pct"] = round(tot_fgm / max(tot_fga, 1) * 100, 1)
    league_avg["3p_pct"] = round(tot_3pm / max(tot_3pa, 1) * 100, 1)
    league_avg["ft_pct"] = round(tot_ftm / max(tot_fta, 1) * 100, 1)
    league_avg["2p_pct"] = round((tot_fgm - tot_3pm) / max(tot_fga - tot_3pa, 1) * 100, 1)
    league_avg["3pa_rate"] = round(tot_3pa / max(tot_fga, 1) * 100, 1)
    _sd_base = max(tot_fga + 0.475 * tot_fta, 1)
    league_avg["shot_dist_2pa"] = round((tot_fga - tot_3pa) / _sd_base * 100, 1)
    league_avg["shot_dist_3pa"] = round(tot_3pa / _sd_base * 100, 1)
    league_avg["shot_dist_fta"] = round(0.475 * tot_fta / _sd_base * 100, 1)
    league_avg_json = _embed(league_avg)

    # Compute 2025-26 league averages for the season toggle
    teams_2025_json = _embed(_slim_games(teams_2025))
    valid_2025 = [t for t in teams_2025 if t.get("ortg", 0) > 0]
    n25 = len(valid_2025) if valid_2025 else 1
    league_avg_2025 = {}
    for key in ["ortg", "drtg", "tempo", "net_rtg", "efg_pct", "tov_pct", "oreb_pct",
                "ft_rate", "ts_pct", "opp_efg_pct", "dreb_pct", "opp_tov_pct",
                "opp_ft_rate", "opp_ts_pct", "sos", "ncsos"]:
        league_avg_2025[key] = round(sum(t.get(key, 0) for t in valid_2025) / n25, 1)
    t25_fgm = sum(t["totals"].get("FGM", 0) for t in valid_2025)
    t25_fga = sum(t["totals"].get("FGA", 0) for t in valid_2025)
    t25_3pm = sum(t["totals"].get("3PM", 0) for t in valid_2025)
    t25_3pa = sum(t["totals"].get("3PA", 0) for t in valid_2025)
    t25_ftm = sum(t["totals"].get("FTM", 0) for t in valid_2025)
    t25_fta = sum(t["totals"].get("FTA", 0) for t in valid_2025)
    league_avg_2025["fg_pct"] = round(t25_fgm / max(t25_fga, 1) * 100, 1)
    league_avg_2025["3p_pct"] = round(t25_3pm / max(t25_3pa, 1) * 100, 1)
    league_avg_2025["ft_pct"] = round(t25_ftm / max(t25_fta, 1) * 100, 1)
    league_avg_2025["2p_pct"] = round((t25_fgm - t25_3pm) / max(t25_fga - t25_3pa, 1) * 100, 1)
    league_avg_2025["3pa_rate"] = round(t25_3pa / max(t25_fga, 1) * 100, 1)
    _sd25_base = max(t25_fga + 0.475 * t25_fta, 1)
    league_avg_2025["shot_dist_2pa"] = round((t25_fga - t25_3pa) / _sd25_base * 100, 1)
    league_avg_2025["shot_dist_3pa"] = round(t25_3pa / _sd25_base * 100, 1)
    league_avg_2025["shot_dist_fta"] = round(0.475 * t25_fta / _sd25_base * 100, 1)
    league_avg_2025_json = _embed(league_avg_2025)
    # Compute 2024-25 league averages for the season toggle
    teams_2024_json = _embed(_slim_games(teams_2024))
    valid_2024 = [t for t in teams_2024 if t.get("ortg", 0) > 0]
    n24 = len(valid_2024) if valid_2024 else 1
    league_avg_2024 = {}
    for key in ["ortg", "drtg", "tempo", "net_rtg", "efg_pct", "tov_pct", "oreb_pct",
                "ft_rate", "ts_pct", "opp_efg_pct", "dreb_pct", "opp_tov_pct",
                "opp_ft_rate", "opp_ts_pct", "sos", "ncsos"]:
        league_avg_2024[key] = round(sum(t.get(key, 0) for t in valid_2024) / n24, 1)
    t24_fgm = sum(t["totals"].get("FGM", 0) for t in valid_2024)
    t24_fga = sum(t["totals"].get("FGA", 0) for t in valid_2024)
    t24_3pm = sum(t["totals"].get("3PM", 0) for t in valid_2024)
    t24_3pa = sum(t["totals"].get("3PA", 0) for t in valid_2024)
    t24_ftm = sum(t["totals"].get("FTM", 0) for t in valid_2024)
    t24_fta = sum(t["totals"].get("FTA", 0) for t in valid_2024)
    league_avg_2024["fg_pct"] = round(t24_fgm / max(t24_fga, 1) * 100, 1)
    league_avg_2024["3p_pct"] = round(t24_3pm / max(t24_3pa, 1) * 100, 1)
    league_avg_2024["ft_pct"] = round(t24_ftm / max(t24_fta, 1) * 100, 1)
    league_avg_2024["2p_pct"] = round((t24_fgm - t24_3pm) / max(t24_fga - t24_3pa, 1) * 100, 1)
    league_avg_2024["3pa_rate"] = round(t24_3pa / max(t24_fga, 1) * 100, 1)
    _sd24_base = max(t24_fga + 0.475 * t24_fta, 1)
    league_avg_2024["shot_dist_2pa"] = round((t24_fga - t24_3pa) / _sd24_base * 100, 1)
    league_avg_2024["shot_dist_3pa"] = round(t24_3pa / _sd24_base * 100, 1)
    league_avg_2024["shot_dist_fta"] = round(0.475 * t24_fta / _sd24_base * 100, 1)
    league_avg_2024_json = _embed(league_avg_2024)

    # Compute 2023-24 league averages
    teams_2023_json = _embed(_slim_games(teams_2023))
    conf_teams_2023_json = _embed(_strip_conf_games(conf_teams_2023))
    valid_2023 = [t for t in teams_2023 if t.get("ortg", 0) > 0]
    n23 = len(valid_2023) if valid_2023 else 1
    league_avg_2023 = {}
    for key in ["ortg", "drtg", "tempo", "net_rtg", "efg_pct", "tov_pct", "oreb_pct",
                "ft_rate", "ts_pct", "opp_efg_pct", "dreb_pct", "opp_tov_pct",
                "opp_ft_rate", "opp_ts_pct", "sos", "ncsos"]:
        league_avg_2023[key] = round(sum(t.get(key, 0) for t in valid_2023) / n23, 1)
    t23_fgm = sum(t["totals"].get("FGM", 0) for t in valid_2023)
    t23_fga = sum(t["totals"].get("FGA", 0) for t in valid_2023)
    t23_3pm = sum(t["totals"].get("3PM", 0) for t in valid_2023)
    t23_3pa = sum(t["totals"].get("3PA", 0) for t in valid_2023)
    t23_ftm = sum(t["totals"].get("FTM", 0) for t in valid_2023)
    t23_fta = sum(t["totals"].get("FTA", 0) for t in valid_2023)
    league_avg_2023["fg_pct"] = round(t23_fgm / max(t23_fga, 1) * 100, 1)
    league_avg_2023["3p_pct"] = round(t23_3pm / max(t23_3pa, 1) * 100, 1)
    league_avg_2023["ft_pct"] = round(t23_ftm / max(t23_fta, 1) * 100, 1)
    league_avg_2023["2p_pct"] = round((t23_fgm - t23_3pm) / max(t23_fga - t23_3pa, 1) * 100, 1)
    league_avg_2023["3pa_rate"] = round(t23_3pa / max(t23_fga, 1) * 100, 1)
    _sd23_base = max(t23_fga + 0.475 * t23_fta, 1)
    league_avg_2023["shot_dist_2pa"] = round((t23_fga - t23_3pa) / _sd23_base * 100, 1)
    league_avg_2023["shot_dist_3pa"] = round(t23_3pa / _sd23_base * 100, 1)
    league_avg_2023["shot_dist_fta"] = round(0.475 * t23_fta / _sd23_base * 100, 1)
    daily_ranks_2023 = compute_daily_ranks(teams_2023 or [], prior_teams=teams_2022 or [])
    daily_ranks_2023_json = _embed(daily_ranks_2023)
    league_avg_2023_json = _embed(league_avg_2023)

    # Compute 2022-23 league averages
    teams_2022_json = _embed(_slim_games(teams_2022))
    conf_teams_2022_json = _embed(_strip_conf_games(conf_teams_2022))
    valid_2022 = [t for t in teams_2022 if t.get("ortg", 0) > 0]
    n22 = len(valid_2022) if valid_2022 else 1
    league_avg_2022 = {}
    for key in ["ortg", "drtg", "tempo", "net_rtg", "efg_pct", "tov_pct", "oreb_pct",
                "ft_rate", "ts_pct", "opp_efg_pct", "dreb_pct", "opp_tov_pct",
                "opp_ft_rate", "opp_ts_pct", "sos", "ncsos"]:
        league_avg_2022[key] = round(sum(t.get(key, 0) for t in valid_2022) / n22, 1)
    t22_fgm = sum(t["totals"].get("FGM", 0) for t in valid_2022)
    t22_fga = sum(t["totals"].get("FGA", 0) for t in valid_2022)
    t22_3pm = sum(t["totals"].get("3PM", 0) for t in valid_2022)
    t22_3pa = sum(t["totals"].get("3PA", 0) for t in valid_2022)
    t22_ftm = sum(t["totals"].get("FTM", 0) for t in valid_2022)
    t22_fta = sum(t["totals"].get("FTA", 0) for t in valid_2022)
    league_avg_2022["fg_pct"] = round(t22_fgm / max(t22_fga, 1) * 100, 1)
    league_avg_2022["3p_pct"] = round(t22_3pm / max(t22_3pa, 1) * 100, 1)
    league_avg_2022["ft_pct"] = round(t22_ftm / max(t22_fta, 1) * 100, 1)
    league_avg_2022["2p_pct"] = round((t22_fgm - t22_3pm) / max(t22_fga - t22_3pa, 1) * 100, 1)
    league_avg_2022["3pa_rate"] = round(t22_3pa / max(t22_fga, 1) * 100, 1)
    _sd22_base = max(t22_fga + 0.475 * t22_fta, 1)
    league_avg_2022["shot_dist_2pa"] = round((t22_fga - t22_3pa) / _sd22_base * 100, 1)
    league_avg_2022["shot_dist_3pa"] = round(t22_3pa / _sd22_base * 100, 1)
    league_avg_2022["shot_dist_fta"] = round(0.475 * t22_fta / _sd22_base * 100, 1)
    daily_ranks_2022 = compute_daily_ranks(teams_2022 or [], prior_teams=teams_2021 or [])
    daily_ranks_2022_json = _embed(daily_ranks_2022)
    league_avg_2022_json = _embed(league_avg_2022)

    # Compute 2021-22 league averages
    teams_2021_json = _embed(_slim_games(teams_2021))
    conf_teams_2021_json = _embed(_strip_conf_games(conf_teams_2021))
    valid_2021 = [t for t in teams_2021 if t.get("ortg", 0) > 0]
    n21 = len(valid_2021) if valid_2021 else 1
    league_avg_2021 = {}
    for key in ["ortg", "drtg", "tempo", "net_rtg", "efg_pct", "tov_pct", "oreb_pct",
                "ft_rate", "ts_pct", "opp_efg_pct", "dreb_pct", "opp_tov_pct",
                "opp_ft_rate", "opp_ts_pct", "sos", "ncsos"]:
        league_avg_2021[key] = round(sum(t.get(key, 0) for t in valid_2021) / n21, 1)
    t21_fgm = sum(t["totals"].get("FGM", 0) for t in valid_2021)
    t21_fga = sum(t["totals"].get("FGA", 0) for t in valid_2021)
    t21_3pm = sum(t["totals"].get("3PM", 0) for t in valid_2021)
    t21_3pa = sum(t["totals"].get("3PA", 0) for t in valid_2021)
    t21_ftm = sum(t["totals"].get("FTM", 0) for t in valid_2021)
    t21_fta = sum(t["totals"].get("FTA", 0) for t in valid_2021)
    league_avg_2021["fg_pct"] = round(t21_fgm / max(t21_fga, 1) * 100, 1)
    league_avg_2021["3p_pct"] = round(t21_3pm / max(t21_3pa, 1) * 100, 1)
    league_avg_2021["ft_pct"] = round(t21_ftm / max(t21_fta, 1) * 100, 1)
    league_avg_2021["2p_pct"] = round((t21_fgm - t21_3pm) / max(t21_fga - t21_3pa, 1) * 100, 1)
    league_avg_2021["3pa_rate"] = round(t21_3pa / max(t21_fga, 1) * 100, 1)
    _sd21_base = max(t21_fga + 0.475 * t21_fta, 1)
    league_avg_2021["shot_dist_2pa"] = round((t21_fga - t21_3pa) / _sd21_base * 100, 1)
    league_avg_2021["shot_dist_3pa"] = round(t21_3pa / _sd21_base * 100, 1)
    league_avg_2021["shot_dist_fta"] = round(0.475 * t21_fta / _sd21_base * 100, 1)
    daily_ranks_2021 = compute_daily_ranks(teams_2021 or [], prior_teams=teams_2019 or [])
    daily_ranks_2021_json = _embed(daily_ranks_2021)
    league_avg_2021_json = _embed(league_avg_2021)

    # Compute 2019-20 league averages
    valid_2019 = [t for t in teams_2019 if t.get("ortg", 0) > 0]
    n19 = len(valid_2019) if valid_2019 else 1
    league_avg_2019 = {}
    for key in ["ortg", "drtg", "tempo", "net_rtg", "efg_pct", "tov_pct", "oreb_pct",
                "ft_rate", "ts_pct", "opp_efg_pct", "dreb_pct", "opp_tov_pct",
                "opp_ft_rate", "opp_ts_pct", "sos", "ncsos"]:
        league_avg_2019[key] = round(sum(t.get(key, 0) for t in valid_2019) / n19, 1)
    t19_fgm = sum(t["totals"].get("FGM", 0) for t in valid_2019)
    t19_fga = sum(t["totals"].get("FGA", 0) for t in valid_2019)
    t19_3pm = sum(t["totals"].get("3PM", 0) for t in valid_2019)
    t19_3pa = sum(t["totals"].get("3PA", 0) for t in valid_2019)
    t19_ftm = sum(t["totals"].get("FTM", 0) for t in valid_2019)
    t19_fta = sum(t["totals"].get("FTA", 0) for t in valid_2019)
    league_avg_2019["fg_pct"] = round(t19_fgm / max(t19_fga, 1) * 100, 1)
    league_avg_2019["3p_pct"] = round(t19_3pm / max(t19_3pa, 1) * 100, 1)
    league_avg_2019["ft_pct"] = round(t19_ftm / max(t19_fta, 1) * 100, 1)
    league_avg_2019["2p_pct"] = round((t19_fgm - t19_3pm) / max(t19_fga - t19_3pa, 1) * 100, 1)
    league_avg_2019["3pa_rate"] = round(t19_3pa / max(t19_fga, 1) * 100, 1)
    _sd19_base = max(t19_fga + 0.475 * t19_fta, 1)
    league_avg_2019["shot_dist_2pa"] = round((t19_fga - t19_3pa) / _sd19_base * 100, 1)
    league_avg_2019["shot_dist_3pa"] = round(t19_3pa / _sd19_base * 100, 1)
    league_avg_2019["shot_dist_fta"] = round(0.475 * t19_fta / _sd19_base * 100, 1)
    league_avg_2019_json = _embed(league_avg_2019)

    # Compute 2018-19 league averages
    valid_1819 = [t for t in teams_1819 if t.get("ortg", 0) > 0]
    n1819 = len(valid_1819) if valid_1819 else 1
    league_avg_1819 = {}
    for key in ["ortg", "drtg", "tempo", "net_rtg", "efg_pct", "tov_pct", "oreb_pct",
                "ft_rate", "ts_pct", "opp_efg_pct", "dreb_pct", "opp_tov_pct",
                "opp_ft_rate", "opp_ts_pct", "sos", "ncsos"]:
        league_avg_1819[key] = round(sum(t.get(key, 0) for t in valid_1819) / n1819, 1)
    t1819_fgm = sum(t["totals"].get("FGM", 0) for t in valid_1819)
    t1819_fga = sum(t["totals"].get("FGA", 0) for t in valid_1819)
    t1819_3pm = sum(t["totals"].get("3PM", 0) for t in valid_1819)
    t1819_3pa = sum(t["totals"].get("3PA", 0) for t in valid_1819)
    t1819_ftm = sum(t["totals"].get("FTM", 0) for t in valid_1819)
    t1819_fta = sum(t["totals"].get("FTA", 0) for t in valid_1819)
    league_avg_1819["fg_pct"] = round(t1819_fgm / max(t1819_fga, 1) * 100, 1)
    league_avg_1819["3p_pct"] = round(t1819_3pm / max(t1819_3pa, 1) * 100, 1)
    league_avg_1819["ft_pct"] = round(t1819_ftm / max(t1819_fta, 1) * 100, 1)
    league_avg_1819["2p_pct"] = round((t1819_fgm - t1819_3pm) / max(t1819_fga - t1819_3pa, 1) * 100, 1)
    league_avg_1819["3pa_rate"] = round(t1819_3pa / max(t1819_fga, 1) * 100, 1)
    _sd1819_base = max(t1819_fga + 0.475 * t1819_fta, 1)
    league_avg_1819["shot_dist_2pa"] = round((t1819_fga - t1819_3pa) / _sd1819_base * 100, 1)
    league_avg_1819["shot_dist_3pa"] = round(t1819_3pa / _sd1819_base * 100, 1)
    league_avg_1819["shot_dist_fta"] = round(0.475 * t1819_fta / _sd1819_base * 100, 1)
    league_avg_1819_json = _embed(league_avg_1819)

    # Compute 2017-18 league averages
    valid_1718 = [t for t in teams_1718 if t.get("ortg", 0) > 0]
    n1718 = len(valid_1718) if valid_1718 else 1
    league_avg_1718 = {}
    for key in ["ortg", "drtg", "tempo", "net_rtg", "efg_pct", "tov_pct", "oreb_pct",
                "ft_rate", "ts_pct", "opp_efg_pct", "dreb_pct", "opp_tov_pct",
                "opp_ft_rate", "opp_ts_pct", "sos", "ncsos"]:
        league_avg_1718[key] = round(sum(t.get(key, 0) for t in valid_1718) / n1718, 1)
    t1718_fgm = sum(t["totals"].get("FGM", 0) for t in valid_1718)
    t1718_fga = sum(t["totals"].get("FGA", 0) for t in valid_1718)
    t1718_3pm = sum(t["totals"].get("3PM", 0) for t in valid_1718)
    t1718_3pa = sum(t["totals"].get("3PA", 0) for t in valid_1718)
    t1718_ftm = sum(t["totals"].get("FTM", 0) for t in valid_1718)
    t1718_fta = sum(t["totals"].get("FTA", 0) for t in valid_1718)
    league_avg_1718["fg_pct"] = round(t1718_fgm / max(t1718_fga, 1) * 100, 1)
    league_avg_1718["3p_pct"] = round(t1718_3pm / max(t1718_3pa, 1) * 100, 1)
    league_avg_1718["ft_pct"] = round(t1718_ftm / max(t1718_fta, 1) * 100, 1)
    league_avg_1718["2p_pct"] = round((t1718_fgm - t1718_3pm) / max(t1718_fga - t1718_3pa, 1) * 100, 1)
    league_avg_1718["3pa_rate"] = round(t1718_3pa / max(t1718_fga, 1) * 100, 1)
    _sd1718_base = max(t1718_fga + 0.475 * t1718_fta, 1)
    league_avg_1718["shot_dist_2pa"] = round((t1718_fga - t1718_3pa) / _sd1718_base * 100, 1)
    league_avg_1718["shot_dist_3pa"] = round(t1718_3pa / _sd1718_base * 100, 1)
    league_avg_1718["shot_dist_fta"] = round(0.475 * t1718_fta / _sd1718_base * 100, 1)
    league_avg_1718_json = _embed(league_avg_1718)

    # Compute 2016-17 league averages
    valid_1617 = [t for t in teams_1617 if t.get("ortg", 0) > 0]
    n1617 = len(valid_1617) if valid_1617 else 1
    league_avg_1617 = {}
    for key in ["ortg", "drtg", "tempo", "net_rtg", "efg_pct", "tov_pct", "oreb_pct",
                "ft_rate", "ts_pct", "opp_efg_pct", "dreb_pct", "opp_tov_pct",
                "opp_ft_rate", "opp_ts_pct", "sos", "ncsos"]:
        league_avg_1617[key] = round(sum(t.get(key, 0) for t in valid_1617) / n1617, 1)
    t1617_fgm = sum(t["totals"].get("FGM", 0) for t in valid_1617)
    t1617_fga = sum(t["totals"].get("FGA", 0) for t in valid_1617)
    t1617_3pm = sum(t["totals"].get("3PM", 0) for t in valid_1617)
    t1617_3pa = sum(t["totals"].get("3PA", 0) for t in valid_1617)
    t1617_ftm = sum(t["totals"].get("FTM", 0) for t in valid_1617)
    t1617_fta = sum(t["totals"].get("FTA", 0) for t in valid_1617)
    league_avg_1617["fg_pct"] = round(t1617_fgm / max(t1617_fga, 1) * 100, 1)
    league_avg_1617["3p_pct"] = round(t1617_3pm / max(t1617_3pa, 1) * 100, 1)
    league_avg_1617["ft_pct"] = round(t1617_ftm / max(t1617_fta, 1) * 100, 1)
    league_avg_1617["2p_pct"] = round((t1617_fgm - t1617_3pm) / max(t1617_fga - t1617_3pa, 1) * 100, 1)
    league_avg_1617["3pa_rate"] = round(t1617_3pa / max(t1617_fga, 1) * 100, 1)
    _sd1617_base = max(t1617_fga + 0.475 * t1617_fta, 1)
    league_avg_1617["shot_dist_2pa"] = round((t1617_fga - t1617_3pa) / _sd1617_base * 100, 1)
    league_avg_1617["shot_dist_3pa"] = round(t1617_3pa / _sd1617_base * 100, 1)
    league_avg_1617["shot_dist_fta"] = round(0.475 * t1617_fta / _sd1617_base * 100, 1)
    league_avg_1617_json = _embed(league_avg_1617)

    # Rate tab (EvanMiya's CBB Team Ratings, build_rate_rows), every season
    def _compute_relative_ratings(team_list, skey=None):
        return build_rate_rows(team_list, skey, runs=runs_cur if skey == "2627" else None)

    rel_ratings_2627 = _compute_relative_ratings(teams, "2627")
    try:   # the scouting reports' Team Profile reads the current season's rows (generate_opponent_report.page_profile)
        with open(Path(__file__).resolve().parent / "internal_data" / "rate_rows_2026_27.json", "w") as _f:
            json.dump(rel_ratings_2627, _f)
    except Exception as _e:
        print(f"  rate rows not written: {_e}")
    rel_ratings_2526 = _compute_relative_ratings(teams_2025 or [], "2526")
    rel_ratings_2425 = _compute_relative_ratings(teams_2024 or [], "2425")
    rel_ratings_2324 = _compute_relative_ratings(teams_2023 or [], "2324")
    rel_ratings_2223 = _compute_relative_ratings(teams_2022 or [], "2223")
    rel_ratings_2122 = _compute_relative_ratings(teams_2021 or [], "2122")
    rel_ratings_1920 = _compute_relative_ratings(teams_2019 or [], "1920")
    rel_ratings_1819 = _compute_relative_ratings(teams_1819 or [], "1819")
    rel_ratings_1718 = _compute_relative_ratings(teams_1718 or [], "1718")
    rel_ratings_1617 = _compute_relative_ratings(teams_1617 or [], "1617")
    rel_ratings_2627_json = _embed(rel_ratings_2627)
    rel_ratings_2526_json = _embed(rel_ratings_2526)
    rel_ratings_2425_json = _embed(rel_ratings_2425)
    rel_ratings_2324_json = _embed(rel_ratings_2324)
    rel_ratings_2223_json = _embed(rel_ratings_2223)
    rel_ratings_2122_json = _embed(rel_ratings_2122)
    rel_ratings_1920_json = _embed(rel_ratings_1920)
    rel_ratings_1819_json = _embed(rel_ratings_1819)
    rel_ratings_1718_json = _embed(rel_ratings_1718)
    rel_ratings_1617_json = _embed(rel_ratings_1617)
    daily_ranks_2019 = compute_daily_ranks(teams_2019 or [], prior_teams=teams_1819)
    daily_ranks_2019_json = _embed(daily_ranks_2019)
    daily_ranks_1819 = compute_daily_ranks(teams_1819 or [], prior_teams=teams_1718)
    daily_ranks_1819_json = _embed(daily_ranks_1819)
    daily_ranks_1718 = compute_daily_ranks(teams_1718 or [], prior_teams=teams_1617)
    daily_ranks_1718_json = _embed(daily_ranks_1718)
    daily_ranks_1617 = compute_daily_ranks(teams_1617 or [])
    daily_ranks_1617_json = _embed(daily_ranks_1617)

    # Past-season bulk datasets are written to sibling .js files and loaded
    # on demand by ensureSeason() in the page, keeping the HTML itself small.
    season_payloads = {
        "2526": {
            "DATA_2025": players_2025_json, "TEAM_DATA_2025": teams_2025_json,
            "CONF_DATA_2025": conf_players_2025_json, "CONF_TEAM_DATA_2025": conf_teams_2025_json,
            "STORYLINES_2025": storylines_2025_json, "DAILY_RANKS_2025": daily_ranks_2025_json,
        },
        "2425": {
            "DATA_2024": players_2024_json, "TEAM_DATA_2024": teams_2024_json,
            "CONF_DATA_2024": conf_players_2024_json, "CONF_TEAM_DATA_2024": conf_teams_2024_json,
            "STORYLINES_2024": storylines_2024_json, "DAILY_RANKS_2024": daily_ranks_2024_json,
        },
        "2324": {
            "DATA_2023": players_2023_json, "TEAM_DATA_2023": teams_2023_json,
            "CONF_DATA_2023": conf_players_2023_json, "CONF_TEAM_DATA_2023": conf_teams_2023_json,
            "STORYLINES_2023": storylines_2023_json, "DAILY_RANKS_2023": daily_ranks_2023_json,
        },
        "2223": {
            "DATA_2022": players_2022_json, "TEAM_DATA_2022": teams_2022_json,
            "CONF_DATA_2022": conf_players_2022_json, "CONF_TEAM_DATA_2022": conf_teams_2022_json,
            "STORYLINES_2022": storylines_2022_json, "DAILY_RANKS_2022": daily_ranks_2022_json,
        },
        "2122": {
            "DATA_2021": players_2021_json, "TEAM_DATA_2021": teams_2021_json,
            "CONF_DATA_2021": conf_players_2021_json, "CONF_TEAM_DATA_2021": conf_teams_2021_json,
            "STORYLINES_2021": storylines_2021_json, "DAILY_RANKS_2021": daily_ranks_2021_json,
        },
        "1920": {
            "DATA_1920": players_2019_json, "TEAM_DATA_1920": teams_2019_json,
            "CONF_DATA_1920": conf_players_2019_json, "CONF_TEAM_DATA_1920": conf_teams_2019_json,
            "STORYLINES_1920": storylines_2019_json, "DAILY_RANKS_1920": daily_ranks_2019_json,
        },
        "1819": {
            "DATA_1819": players_1819_json, "TEAM_DATA_1819": teams_1819_json,
            "CONF_DATA_1819": conf_players_1819_json, "CONF_TEAM_DATA_1819": conf_teams_1819_json,
            "STORYLINES_1819": storylines_1819_json, "DAILY_RANKS_1819": daily_ranks_1819_json,
        },
        "1718": {
            "DATA_1718": players_1718_json, "TEAM_DATA_1718": teams_1718_json,
            "CONF_DATA_1718": conf_players_1718_json, "CONF_TEAM_DATA_1718": conf_teams_1718_json,
            "STORYLINES_1718": storylines_1718_json, "DAILY_RANKS_1718": daily_ranks_1718_json,
        },
        "1617": {
            "DATA_1617": players_1617_json, "TEAM_DATA_1617": teams_1617_json,
            "CONF_DATA_1617": conf_players_1617_json, "CONF_TEAM_DATA_1617": conf_teams_1617_json,
            "STORYLINES_1617": storylines_1617_json, "DAILY_RANKS_1617": daily_ranks_1617_json,
        },
    }
    # Historical subset-scope datasets (Last 5/10/Playoffs) ride in each season's
    # lazy-loaded file as window globals LAST5_TEAM_DATA_<key> etc.
    for _skey, _sub in (subset_by_season or {}).items():
        if _skey == "2627" or _skey not in season_payloads:
            continue
        season_payloads[_skey][f"LAST5_TEAM_DATA_{_skey}"] = _embed(_sub.get("last5_teams", []))
        season_payloads[_skey][f"LAST10_TEAM_DATA_{_skey}"] = _embed(_sub.get("last10_teams", []))
        season_payloads[_skey][f"PLAYOFF_TEAM_DATA_{_skey}"] = _embed(_sub.get("playoff_teams", []))
        season_payloads[_skey][f"LAST5_DATA_{_skey}"] = _embed(_sub.get("last5_players", []))
        season_payloads[_skey][f"LAST10_DATA_{_skey}"] = _embed(_sub.get("last10_players", []))
        season_payloads[_skey][f"PLAYOFF_DATA_{_skey}"] = _embed(_sub.get("playoff_players", []))
    season_files = {
        f"season_{key}.js": "__installSeason('%s', {%s});\n" % (
            key, ",".join(f'"{name}":{payload}' for name, payload in datasets.items())
        )
        for key, datasets in season_payloads.items()
    }
    # Per-game player box scores, one lazy-loaded file per season (including
    # the current one — box data never rides in the initial HTML payload).
    for key, boxes in (game_boxes or {}).items():
        season_files[f"boxes_{key}.js"] = f"__installBoxes('{key}', {_embed(boxes)});\n"
    # Chart Stats Scope game splits, one lazy file per season (season_data/splits_<key>.js, ensureSplits).
    for key, _sub in (subset_by_season or {}).items():
        if _sub.get("splits"):
            packed = "{" + ",".join(f'"{k}":{{"t":{_embed(v["t"])},"p":{_embed(v["p"])}}}'
                                    for k, v in _sub["splits"].items()) + "}"
            season_files[f"splits_{key}.js"] = f"__installSplits('{key}', {packed});\n"
    # Full team rosters (no minutes qualification) for the Team Stats panel.
    for key, rosters in (team_rosters or {}).items():
        season_files[f"rosters_{key}.js"] = f"__installRosters('{key}', {_embed(rosters)});\n"
    # Misc -> Record Book: statewide and per-team records from every box score (record_book.py), one lazy file
    rec_recent_json = '{"cats":{},"rows":[]}'
    try:
        import record_book
        season_files.update(record_book.write())
        rec_recent_json = json.dumps({"cats": {k: l for k, _, l in record_book._cats()}, "rows": record_book.RECENT},
                                     separators=(",", ":"))
    except Exception as e:
        print(f"  Warning: record book not built: {e}")
    # Misc -> Hall of Fame (hall_of_fame.py): the inductees and their plaques -> season_data/hof.js, shown by ../hof.html
    try:
        import hall_of_fame
        season_files.update(hall_of_fame.write(season_files, cur=(players, teams)))
    except Exception as e:
        print(f"  Warning: Hall of Fame not built: {e}")
    # Every team's lineups from the play-by-play (compute_pbp_lineups.py), one lazy file per team.
    pbp_lu_index, pbp_lu_files = _pbp_lineup_files()
    season_files.update(pbp_lu_files)
    pbp_lu_json = json.dumps(pbp_lu_index, separators=(",", ":"))

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>CCC Basketball Leaderboard - 2026-27</title>
<script>try{{if(sessionStorage.getItem('lbNav'))document.documentElement.classList.add('lb-restoring');}}catch(e){{}}</script>
<style>
  /* When restoring a saved spot on refresh, hide all content until the restore runs
     so the default (Individual) page never flashes. Removed at DOMContentLoaded. */
  html.lb-restoring [id$="-view"], html.lb-restoring .filter-bar,
  html.lb-restoring #page-title, html.lb-restoring #page-subtitle,
  html.lb-restoring #page-info {{ display: none !important; }}
  :root {{
    --bg: #f4f5f7;          /* page background */
    --surface: #ffffff;     /* cards, tables, controls */
    --ink: #1c2733;         /* primary text */
    --ink-2: #4f5a67;       /* secondary text */
    --ink-3: #8b95a3;       /* tertiary text, captions, rank chips */
    --line: #d9dee6;        /* standard borders */
    --line-soft: #edf0f4;   /* row separators */
    --head-bg: #f3f5f8;     /* table header background */
    --navy: #1f3a5f;        /* primary brand */
    --link: #1a5dab;        /* hyperlinks */
    --accent: #b4531f;      /* active sort, sparingly */
    --tint: rgba(31, 58, 95, 0.07);  /* active column wash */
    --hover-row: #eef2f7;
    --zebra: #f7f9fb;
    --sidebar: #242f3c;        /* EvanMiya sidebar navy */
    --sidebar-head: #1d2733;
    --sidebar-ink: #aeb9c6;
    --sidebar-accent: #5b9bd5;
  }}
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{
    font-family: "Noto Sans", Lato, "Segoe UI Variable Text", "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, "Helvetica Neue", Arial, sans-serif;
    background: var(--bg);
    color: var(--ink);
    padding: 0 26px 48px;
    margin-left: 210px;   /* room for the fixed sidebar */
  }}
  h1 {{
    text-align: left;
    font-size: 1.3rem;
    font-weight: 700;
    letter-spacing: -0.01em;
    margin: 16px 0 2px;
    color: var(--ink);
  }}
  .subtitle {{
    text-align: left;
    font-size: 0.85rem;
    color: var(--ink-2);
    margin-bottom: 10px;
  }}
  .season-toggle {{
    display: none;
    justify-content: center;
    align-items: center;
    gap: 10px;
    margin: -2px 0 10px;
  }}
  .season-btn {{
    background: none;
    border: none;
    color: var(--ink-3);
    font-size: 0.92rem;
    font-weight: 600;
    cursor: pointer;
    padding: 2px 6px;
    transition: color 0.15s;
  }}
  .season-btn:hover {{ color: var(--navy); }}
  .season-btn.active {{
    color: var(--navy);
    font-weight: 700;
    text-decoration: underline;
    text-underline-offset: 3px;
  }}
  .adv-cat-btn {{
    background: var(--surface);
    border: 1px solid var(--line);
    color: var(--ink-2);
    font-size: 0.77rem;
    font-weight: 600;
    cursor: pointer;
    padding: 3px 10px;
    border-radius: 3px;
    transition: all 0.15s;
    white-space: nowrap;
  }}
  .adv-cat-btn:hover {{
    border-color: var(--navy);
    color: var(--navy);
  }}
  .adv-cat-btn.active {{
    background: var(--navy);
    border-color: var(--navy);
    color: #fff;
  }}
  .adv-section-hdr {{
    background: #eef2f7 !important;
    text-align: center;
    font-weight: 600;
    font-size: 0.8rem;
    padding: 5px 8px;
    color: var(--navy) !important;
    letter-spacing: 0.03em;
    border-top: 1px solid var(--line);
  }}
  .info {{
    text-align: left;
    font-size: 0.78rem;
    color: var(--ink-3);
    margin-bottom: 18px;
  }}
  .table-wrap {{
    overflow-x: auto;
    border-radius: 6px;
    border: 1px solid var(--line);
    background: var(--surface);
    box-shadow: 0 1px 2px rgba(28, 39, 51, 0.05);
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 0.84rem;
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }}
  thead {{
    position: sticky;
    top: 0;
    z-index: 2;
  }}
  th {{
    background: var(--head-bg);
    color: var(--ink-2);
    padding: 8px 12px;
    text-align: right;
    cursor: pointer;
    user-select: none;
    font-size: 0.74rem;
    font-weight: 650;
    letter-spacing: 0.02em;
    border-bottom: 1px solid var(--line);
    transition: background 0.15s, color 0.15s;
  }}
  th:hover {{ background: #e9edf3; color: var(--ink); }}
  th.active {{ color: var(--accent); }}
  th.active.asc::after {{ content: ' ▲'; font-size: 0.6rem; }}
  th.active.desc::after {{ content: ' ▼'; font-size: 0.6rem; }}
  td.active-col {{ box-shadow: inset 0 0 0 100px var(--tint); }}
  th:nth-child(1), th:nth-child(2), th:nth-child(3) {{
    text-align: left;
  }}
  td {{
    padding: 7px 12px;
    border-bottom: 1px solid var(--line-soft);
    text-align: right;
    color: var(--ink);
  }}
  td:nth-child(1) {{ text-align: center; color: var(--ink-3); font-size: 0.78rem; }}
  td:nth-child(2) {{ text-align: left; font-weight: 600; color: var(--ink); }}
  td:nth-child(3) {{ text-align: left; font-weight: 600; }}
  tr:hover td {{ background: var(--hover-row); }}
  tr:nth-child(odd) td {{ background: var(--surface); }}
  tr:nth-child(even) td {{ background: var(--zebra); }}
  tr:nth-child(even):hover td {{ background: var(--hover-row); }}

  /* Individual Basic Stats: cap the Name column so a long name can't stretch it (room for the badge emoji too) */
  #leaderboard th:nth-child(2), #leaderboard td:nth-child(2) {{
    max-width: 230px;
    overflow: hidden;
    text-overflow: ellipsis;
  }}

  #team-adv-offense-leaderboard tbody td:nth-child(5),
  #team-adv-offense-leaderboard tbody td:nth-child(9),
  #team-adv-offense-leaderboard tbody td:nth-child(14) {{
    border-left: 1px solid #c9d1db;
  }}

  #team-adv-defense-leaderboard tbody td:nth-child(5),
  #team-adv-defense-leaderboard tbody td:nth-child(13) {{
    border-left: 1px solid #c9d1db;
  }}

  @media (max-width: 768px) {{
    body {{ padding: 8px; }}
    th, td {{ padding: 6px 8px; font-size: 0.78rem; }}
  }}

  /* ── Team page Form card (last 5/10 games) ── */
  .td-form {{
    background: var(--surface);
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 14px 16px;
    margin-bottom: 20px;
    box-shadow: 0 1px 2px rgba(28, 39, 51, 0.05);
  }}
  .td-form-head {{ display: flex; align-items: center; justify-content: center; gap: 14px; border-bottom: 2px solid var(--sidebar); padding-bottom: 6px; margin-bottom: 14px; }}
  .td-form-title {{ font-size: 0.95rem; font-weight: 700; color: var(--ink); }}
  .td-form-seg {{ display: inline-flex; }}
  .td-form-btn {{ background: var(--surface); border: 1px solid #ced4da; color: var(--ink-2); font-weight: 600; padding: 2px 12px; font-size: 0.76rem; cursor: pointer; transition: all 0.15s; }}
  .td-form-btn:first-child {{ border-radius: 3px 0 0 3px; }}
  .td-form-btn:last-child {{ border-radius: 0 3px 3px 0; margin-left: -1px; }}
  .td-form-btn:hover {{ color: var(--navy); }}
  .td-form-btn.active {{ background: var(--navy); border-color: var(--navy); color: #fff; position: relative; z-index: 1; }}
  .td-form-flex {{ display: flex; gap: 34px; align-items: flex-end; flex-wrap: wrap; justify-content: center; }}
  .td-spark {{ display: flex; align-items: flex-end; gap: 6px; height: 96px; }}
  .td-bar-wrap {{ display: flex; flex-direction: column; align-items: center; gap: 3px; cursor: pointer; }}
  .td-bar-wrap:hover .td-bar {{ filter: brightness(1.15); }}
  .td-bar {{ width: 22px; border-radius: 2px 2px 0 0; }}
  .td-bar.w {{ background: #1e8e4b; }}
  .td-bar.l {{ background: #cf5548; }}
  .td-bar-m {{ font-size: 0.62rem; color: var(--ink-3); font-variant-numeric: tabular-nums; }}
  .td-spark-note {{ font-size: 0.68rem; color: var(--ink-3); text-align: center; margin-top: 5px; }}
  .td-form-side {{ min-width: 210px; }}
  .td-form-line {{ display: flex; justify-content: space-between; align-items: center; gap: 18px; font-size: 0.84rem; padding: 5px 2px; border-bottom: 1px solid var(--line-soft); font-variant-numeric: tabular-nums; }}
  .td-adjbar {{ position: relative; width: 90px; height: 12px; background: var(--line-soft); border-radius: 2px; display: inline-block; }}
  .td-adjmid {{ position: absolute; left: 50%; top: 0; width: 1px; height: 100%; background: #aab3bf; }}
  .td-adjfill {{ position: absolute; top: 0; height: 100%; border-radius: 2px; }}
  @media (max-width: 900px) {{
    body {{ margin-left: 0; }}
    .toggle-center {{
      position: static;
      width: auto;
      order: -1;
      flex: 1 1 100%;
      margin: -10px -22px 0;
      padding: 0 0 6px;
    }}
    .toggle-center::before {{ margin-bottom: 4px; padding: 12px 16px; }}
    .toggle-wrap {{ display: flex; flex-wrap: wrap; margin-bottom: 0; }}
    .toggle-wrap button {{ width: auto; border-left: none; border-bottom: 3px solid transparent; padding: 9px 12px; }}
    .toggle-wrap button.active {{ border-bottom-color: var(--sidebar-accent); }}
    .top-bar .team-search-wrap {{ position: static; margin-top: 10px; }}
  }}

  .toggle-wrap {{
    margin-bottom: 8px;
    white-space: normal;
  }}
  .toggle-wrap button {{
    display: flex;
    align-items: center;
    gap: 11px;
    width: 100%;
    padding: 10px 16px;
    font-size: 0.86rem;
    font-weight: 500;
    border: none;
    border-left: 3px solid transparent;
    background: transparent;
    color: var(--sidebar-ink);
    cursor: pointer;
    text-align: left;
    transition: background 0.15s, color 0.15s;
  }}
  .toggle-wrap button:hover {{
    color: #fff;
    background: rgba(255, 255, 255, 0.05);
  }}
  .toggle-wrap button.active {{
    color: #fff;
    font-weight: 600;
    background: rgba(255, 255, 255, 0.10);
    border-left-color: var(--sidebar-accent);
  }}
  .toggle-wrap button::before {{
    content: "";
    width: 15px;
    height: 15px;
    flex: 0 0 15px;
    background-color: currentColor;
    -webkit-mask: var(--icon) center / contain no-repeat;
    mask: var(--icon) center / contain no-repeat;
  }}
  #btn-team        {{ --icon: url('data:image/svg+xml;utf8,<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="2"><rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/></svg>'); }}
  #btn-individual  {{ --icon: url('data:image/svg+xml;utf8,<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="2"><circle cx="12" cy="7" r="4"/><path d="M4 21v-1a8 8 0 0 1 16 0v1"/></svg>'); }}
  #btn-charts      {{ --icon: url('data:image/svg+xml;utf8,<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="2"><path d="M3 3v18h18"/><circle cx="9" cy="13" r="1.6"/><circle cx="14" cy="8" r="1.6"/><circle cx="18" cy="15" r="1.6"/></svg>'); }}
  #btn-keys        {{ --icon: url('data:image/svg+xml;utf8,<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="2"><circle cx="7.5" cy="15.5" r="4.5"/><path d="M11 12l9-9m-4 4l3 3"/></svg>'); }}
  #btn-fanmatch    {{ --icon: url('data:image/svg+xml;utf8,<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="2"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/></svg>'); }}
  #btn-universe    {{ --icon: url('data:image/svg+xml;utf8,<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/></svg>'); }}
  #btn-storylines  {{ --icon: url('data:image/svg+xml;utf8,<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="2"><path d="M8 6h13M8 12h13M8 18h13"/><circle cx="4" cy="6" r="1.2"/><circle cx="4" cy="12" r="1.2"/><circle cx="4" cy="18" r="1.2"/></svg>'); }}
  #btn-hof         {{ --icon: url('data:image/svg+xml;utf8,<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="2"><path d="M3 21h18M5 18h14M12 3 3 8h18z"/><path d="M6 10v6M10 10v6M14 10v6M18 10v6"/></svg>'); }}
  .sub-toggle-wrap {{
    display: none;
    align-items: center;
    justify-content: flex-start;
    flex-wrap: wrap;
    gap: 0;
    padding: 4px 0;
    margin-bottom: 10px;
  }}
  #btn-offense, #btn-defense {{
    background: var(--surface);
    border: 1px solid var(--line);
    color: var(--ink-2);
    padding: 5px 18px;
    font-size: 0.8rem;
    font-weight: 600;
    cursor: pointer;
    transition: all 0.15s;
  }}
  /* Four Factors mode (team-defense-leaderboard): Offense / Defense column groups */
  #team-defense-leaderboard th.ff-off {{ background: #1e3a5f !important; color: #fff; }}
  #team-defense-leaderboard th.ff-def {{ background: #7a2626 !important; color: #fff; }}
  #team-defense-leaderboard th.ff-grp {{ text-align: center !important; }}
  #team-defense-leaderboard th.ff-grp, #team-defense-leaderboard .ff-first {{ border-left: 2px solid #9aa5b1; }}
  #btn-offense {{ border-radius: 3px 0 0 3px; }}
  #btn-defense {{ border-radius: 0 3px 3px 0; margin-left: -1px; }}
  #btn-offense:hover, #btn-defense:hover {{
    color: var(--navy);
    border-color: #b9c4d2;
  }}
  #btn-offense.active, #btn-defense.active {{
    background: var(--navy);
    border-color: var(--navy);
    color: #fff;
    position: relative;
    z-index: 1;
  }}
  .team-mode-wrap {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    margin-left: 16px;
  }}
  .team-mode-wrap label {{
    font-size: 0.78rem;
    font-weight: 600;
    color: var(--ink-2);
  }}
  .team-mode-wrap select {{
    padding: 4px 8px;
    font-size: 0.8rem;
    font-weight: 600;
    border: 1px solid var(--line);
    border-radius: 3px;
    background: var(--surface);
    color: var(--ink);
    outline: none;
    cursor: pointer;
  }}
  .team-mode-wrap select:hover {{ border-color: #b9c4d2; }}
  .top-bar {{
    display: flex;
    align-items: flex-end;
    flex-wrap: wrap;
    gap: 18px;
    margin: 0 -26px 18px;
    position: relative;
    min-height: 54px;
    padding: 10px 22px;
    background: var(--surface);
    border-bottom: 1px solid var(--line);
  }}
  .team-search-wrap {{
    position: absolute;
    right: 22px;
    bottom: 12px;
  }}
  .team-search-wrap input {{
    background: var(--surface);
    border: 1px solid var(--line);
    border-radius: 4px;
    padding: 6px 12px;
    font-size: 0.82rem;
    width: 180px;
    color: var(--ink);
    outline: none;
    transition: border-color 0.15s;
  }}
  .team-search-wrap input:focus {{
    border-color: var(--navy);
  }}
  .team-search-wrap input::placeholder {{
    color: var(--ink-3);
  }}
  .team-search-wrap .search-dropdown {{
    position: absolute;
    top: 100%;
    left: 0;
    right: 0;
    background: var(--surface);
    border: 1px solid var(--line);
    border-top: none;
    border-radius: 0 0 4px 4px;
    max-height: 200px;
    overflow-y: auto;
    display: none;
    z-index: 1000;
    box-shadow: 0 6px 16px rgba(28, 39, 51, 0.12);
  }}
  .team-search-wrap .search-dropdown div {{
    padding: 6px 12px;
    font-size: 0.82rem;
    cursor: pointer;
    color: var(--ink-2);
  }}
  .team-search-wrap .search-dropdown div:hover {{
    background: #f1f4f8;
    color: var(--ink);
  }}
  /* ── EvanMiya-style fixed left sidebar (repositioned nav container; DOM untouched) ── */
  .toggle-center {{
    position: fixed;
    left: 0;
    top: 0;
    bottom: 0;
    width: 210px;
    background: var(--sidebar);
    z-index: 50;
    overflow-y: auto;
    padding: 0 0 16px;
    text-align: left;
    transform: none;
  }}
  .toggle-center::before {{
    content: "WSC NORTH";
    display: block;
    padding: 17px 18px 15px;
    color: #fff;
    font-size: 1rem;
    font-weight: 700;
    letter-spacing: 0.05em;
    background: var(--sidebar-head);
    border-bottom: 1px solid rgba(255, 255, 255, 0.06);
    margin-bottom: 10px;
  }}
  .conf-toggle-label {{
    display: flex;
    align-items: center;
    gap: 7px;
    width: fit-content;
    margin: 0 auto 12px;
    justify-content: center;
    cursor: pointer;
  }}
  .conf-toggle-label input[type="checkbox"] {{
    width: 15px;
    height: 15px;
    accent-color: var(--navy);
    cursor: pointer;
  }}
  .conf-toggle-text {{
    color: var(--ink-2);
    font-size: 0.82rem;
    font-weight: 600;
    user-select: none;
  }}
  .conf-toggle-label:hover .conf-toggle-text {{
    color: var(--ink);
  }}
  .filter-bar {{
    display: flex;
    gap: 16px;
    align-items: flex-end;
    flex-wrap: wrap;
  }}
  .filter-group {{
    display: flex;
    flex-direction: column;
    gap: 3px;
  }}
  .filter-bar label {{
    color: var(--ink);
    font-size: 0.8rem;
    font-weight: 700;
  }}
  .filter-bar select {{
    background: var(--surface);
    color: var(--ink);
    border: 1px solid #ced4da;
    padding: 7px 12px;
    border-radius: 4px;
    font-size: 0.86rem;
    cursor: pointer;
    min-width: 150px;
  }}
  .filter-bar select:hover {{
    border-color: #b9c4d2;
  }}
  .multi-select {{
    position: relative;
    display: inline-block;
  }}
  .multi-select .ms-btn {{
    background: var(--surface);
    color: var(--ink);
    border: 1px solid #ced4da;
    padding: 7px 12px;
    border-radius: 4px;
    font-size: 0.86rem;
    cursor: pointer;
    min-width: 150px;
    text-align: left;
    white-space: nowrap;
    transition: border-color 0.15s;
  }}
  .multi-select .ms-btn:hover {{
    border-color: #b9c4d2;
  }}
  .multi-select .ms-btn::after {{
    content: ' ▼';
    float: right;
    margin-left: 8px;
    font-size: 0.62rem;
    color: var(--ink-3);
    line-height: 1.8;
  }}
  .ms-panel {{
    display: none;
    position: absolute;
    top: 100%;
    left: 0;
    background: var(--surface);
    border: 1px solid var(--line);
    border-radius: 4px;
    z-index: 100;
    min-width: 160px;
    max-height: 220px;
    overflow-y: auto;
    padding: 4px 0;
    box-shadow: 0 6px 16px rgba(28, 39, 51, 0.12);
  }}
  .ms-panel.open {{
    display: block;
  }}
  .ms-panel label {{
    display: flex;
    align-items: center;
    padding: 4px 10px;
    cursor: pointer;
    font-size: 0.82rem;
    color: var(--ink-2);
    gap: 6px;
  }}
  .ms-panel label:hover {{
    background: #f1f4f8;
    color: var(--ink);
  }}
  .ms-panel input[type="checkbox"] {{
    accent-color: var(--navy);
  }}
  .ms-panel input[type="radio"] {{
    accent-color: var(--navy);
  }}

  /* Universe chart */
  .universe-container {{
    display: flex;
    gap: 0;
    max-width: 1100px;
    margin: 0 auto;
    background: #fff;
    border-radius: 8px;
    padding: 16px 12px 12px 12px;
  }}
  .universe-chart-area {{
    flex: 1;
    position: relative;
    min-width: 0;
  }}
  .universe-axis-labels {{
    display: flex;
    justify-content: center;
    gap: 140px;
    margin-bottom: 4px;
  }}
  .universe-axis-labels span {{
    color: #c0392b;
    font-size: 0.85rem;
  }}
  .universe-sidebar {{
    width: 250px;
    padding-left: 12px;
    display: flex;
    gap: 20px;
    font-size: 0.8rem;
    color: #000;
    flex-shrink: 0;
  }}
  .uni-stat-col {{
    display: flex;
    flex-direction: column;
    gap: 0;
  }}
  .uni-stat-header {{
    display: flex;
    gap: 10px;
    margin-bottom: 3px;
  }}
  .uni-stat-header span {{
    cursor: pointer;
    min-width: 44px;
    font-weight: 700;
    text-decoration: underline;
  }}
  .uni-stat-header span:not(.active) {{
    font-weight: 400;
    text-decoration: none;
  }}
  .uni-stat-row {{
    display: flex;
    gap: 10px;
    cursor: pointer;
    line-height: 1.6;
  }}
  .uni-stat-row span {{
    min-width: 44px;
  }}
  .uni-stat-row.active span {{
    font-weight: 700;
  }}
  .uni-section-label {{
    font-weight: 700;
    margin-top: 6px;
    margin-bottom: 1px;
    font-size: 0.82rem;
  }}
  .uni-conf-col {{
    display: flex;
    flex-direction: column;
    gap: 0;
  }}
  .uni-conf-item {{
    cursor: pointer;
    line-height: 1.6;
    font-size: 0.8rem;
  }}
  .uni-conf-item.active {{
    font-weight: 700;
  }}
  .uni-conf-item:hover {{
    text-decoration: underline;
  }}
  .uni-reset {{
    color: #c0392b;
    cursor: pointer;
    margin-top: 8px;
    font-size: 0.82rem;
  }}
  .uni-reset:hover {{
    text-decoration: underline;
  }}
  #universe-svg .uni-diag {{ stroke: #e3e7ee; stroke-width: 1; }}
  #universe-svg .uni-diag-lbl {{ fill: #b4bccb; font-size: 9px; }}
  #universe-svg .uni-diag-tick {{ fill: #a3abb9; font-size: 9.5px; }}
  #universe-svg {{
    background: #fff;
    border: 1px solid #ccc;
    border-radius: 4px;
    width: 100%;
    height: auto;
  }}
  /* Team detail view */
  #team-detail-view {{
    max-width: 1200px;
    margin: 0 auto;
    padding: 0 12px;
  }}
  .td-back {{
    color: #4fc3f7;
    font-size: 0.85rem;
    cursor: pointer;
    display: inline-block;
    margin-bottom: 12px;
  }}
  .td-back:hover {{ text-decoration: underline; }}
  .td-header {{
    text-align: center;
    background: var(--sidebar);
    border: 1px solid var(--sidebar-head);
    border-radius: 6px;
    padding: 20px;
    margin-bottom: 20px;
    box-shadow: 0 1px 3px rgba(28, 39, 51, 0.15);
  }}
  .td-logo-wrap {{
    display: flex;
    justify-content: center;
    align-items: center;
    min-height: 104px;
    margin: 0 auto 12px;
  }}
  .td-logo {{
    display: block;
    max-width: 150px;
    max-height: 112px;
    object-fit: contain;
  }}
  .td-header h1 {{ font-size: 2rem; margin-bottom: 4px; color: #fff; text-align: center; }}
  .td-header .td-rank {{ color: var(--sidebar-accent); font-size: 1.1rem; font-weight: 700; margin-bottom: 4px; }}
  .td-header .td-meta {{ color: var(--sidebar-ink); font-size: 0.9rem; }}
  .td-header .td-record {{ color: #fff; font-size: 1.2rem; font-weight: 700; margin-top: 6px; }}
  .td-header .td-coach {{ color: #93a0ad; font-size: 0.88rem; margin-top: 4px; }}
  .td-content {{
    display: flex;
    gap: 24px;
    flex-wrap: wrap;
  }}
  .td-scouting {{
    flex: 0 0 480px;
    background: #fff;
    border-radius: 8px;
    padding: 16px;
    border: 1px solid #ccc;
  }}
  .td-schedule {{
    flex: 1;
    min-width: 400px;
    background: #fff;
    border-radius: 8px;
    padding: 16px;
    border: 1px solid #ccc;
    overflow-x: auto; /* keep the table inside the card instead of spilling out */
  }}
  .td-section-title {{
    font-size: 1rem;
    font-weight: 700;
    text-align: center;
    margin-bottom: 10px;
    color: #000;
    border-bottom: 2px solid #333;
    padding-bottom: 6px;
  }}
  .td-sub-title {{
    font-size: 0.82rem;
    font-weight: 700;
    text-align: center;
    margin: 10px 0 4px;
    color: #444;
    border-bottom: 1px solid #ddd;
    padding-bottom: 3px;
  }}
  .td-scouting table {{ width: 100%; border-collapse: collapse; font-size: 0.82rem; }}
  .td-scouting th {{ background: var(--sidebar); color: #e7ecf2; padding: 6px 8px; text-align: center; font-size: 0.74rem; font-weight: 650; border-bottom: 1px solid var(--sidebar-head); }}
  .td-scouting td {{ padding: 5px 8px; border-bottom: 1px solid #eee; font-size: 0.82rem; white-space: nowrap; }}
  .td-schedule table {{ width: 100%; border-collapse: collapse; font-size: 0.82rem; }}
  .td-schedule th {{ background: var(--sidebar); color: #e7ecf2; padding: 6px 8px; text-align: center; font-size: 0.74rem; font-weight: 650; border-bottom: 1px solid var(--sidebar-head); }}
  .td-schedule td {{ padding: 5px 6px; border-bottom: 1px solid #eee; font-size: 0.8rem; white-space: nowrap; }}
  .td-schedule tr:hover td {{ background: #f0f0f0; }}
  .td-schedule tr.sched-win td {{ background: #cfe8d0 !important; color: #000 !important; }}
  .td-schedule tr.sched-loss td {{ background: #f4cfcf !important; color: #000 !important; }}
  .td-schedule tr.sched-win:hover td {{ background: #bddfbf !important; }}
  .td-schedule tr.sched-loss:hover td {{ background: #ecbcbc !important; }}
  .td-schedule tr.sched-win a, .td-schedule tr.sched-loss a {{ color: #000 !important; }}
  .td-schedule tr a.box-link {{ color: #0d47a1 !important; font-weight: 700; text-decoration: none; }}
  @media (max-width: 900px) {{
    .td-content {{ flex-direction: column; }}
    .td-scouting {{ flex: 1; }}
  }}
  /* OPP ADJ bar tooltip */
  .opp-bar-wrap {{
    display: flex;
    align-items: center;
    justify-content: center;
    height: 100%;
    cursor: pointer;
  }}
  /* PACE ADJ bar tooltip */
  .pace-bar-wrap {{
    display: flex;
    align-items: center;
    justify-content: center;
    height: 100%;
    cursor: pointer;
  }}
  #opp-float-tip, #pace-float-tip, #td-form-tip {{
    display: none;
    position: fixed;
    background: rgba(30,30,50,0.96);
    color: #fff;
    font-size: 0.78rem;
    line-height: 1.4;
    padding: 8px 12px;
    border-radius: 6px;
    width: 240px;
    text-align: center;
    white-space: normal;
    z-index: 9999;
    pointer-events: none;
    box-shadow: 0 4px 12px rgba(0,0,0,0.35);
  }}
  #opp-float-tip::after, #pace-float-tip::after, #td-form-tip::after {{
    content: '';
    position: absolute;
    left: 50%;
    transform: translateX(-50%);
    border: 6px solid transparent;
  }}
  #opp-float-tip.above::after, #pace-float-tip.above::after, #td-form-tip.above::after {{
    top: 100%;
    border-top-color: rgba(30,30,50,0.96);
  }}
  #opp-float-tip.below::after, #pace-float-tip.below::after, #td-form-tip.below::after {{
    bottom: 100%;
    border-bottom-color: rgba(30,30,50,0.96);
  }}

  /* --- Miscellaneous (Game Attribute Rankings) --- */
  .sl-nav {{
    font-size: 0.85rem;
    margin-bottom: 6px;
    letter-spacing: 0.01em;
    text-align: center;
  }}
  .sl-nav a {{
    color: #4fc3f7;
    text-decoration: none;
    cursor: pointer;
  }}
  .sl-nav a:hover {{ text-decoration: underline; }}
  .sl-nav a.sl-active {{
    color: #fff;
    font-weight: 700;
    text-decoration: underline;
    pointer-events: none;
  }}
  .sl-nav-sep {{ color: #444; margin: 0 6px; user-select: none; }}
  .sl-page-title {{
    font-size: 1.15rem;
    font-weight: 700;
    color: #fff;
    margin: 10px 0 4px;
    text-align: center;
  }}
  .sl-game-count {{
    font-size: 0.8rem;
    color: #ccc;
    text-align: center;
    margin: 0 0 14px;
  }}
  .sl-table-outer {{ text-align: center; }}
  .sl-table-wrap {{ display: inline-block; overflow-x: auto; border-radius: 6px; border: 1px solid var(--line); background: var(--surface); box-shadow: 0 1px 2px rgba(28, 39, 51, 0.05); text-align: left; }}
  .rb-controls {{ display:flex; flex-wrap:wrap; gap:10px; align-items:center; justify-content:center; padding:4px 10px 8px; }}
  .rb-controls select {{ padding:6px 10px; border:1px solid #cdd2da; border-radius:6px; font-size:0.9rem; }}
  .rb-groups {{ display:flex; flex-wrap:wrap; gap:6px; justify-content:center; }}
  .rb-groups button {{ border:1px solid #cdd2da; background:#fff; border-radius:16px; padding:5px 12px; font-size:0.8rem; cursor:pointer; }}
  .rb-groups button.on {{ background:#1a3a6b; color:#fff; border-color:#1a3a6b; }}
  .rb-body {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(520px,1fr)); gap:12px; padding:0 8px 16px; }}
  @media (max-width: 1024px) {{ .rb-body {{ grid-template-columns:1fr; }} .rb-card {{ overflow-x:auto; }} }}
  .rb-card {{ background:#fff; border:1px solid #e3e6ea; border-radius:8px; overflow:hidden; }}
  .rb-card h4 {{ margin:0; padding:7px 10px; font-size:0.85rem; background:#f4f6f9; border-bottom:1px solid #e3e6ea; }}
  .rb-card.rb-dub {{ border-color:#e5a3a3; }} .rb-card.rb-dub h4 {{ background:#fdf0f0; color:#9b2c2c; }} .rb-dubl {{ margin-left:6px; padding:1px 6px; border-radius:4px; background:#c53030; color:#fff; font-size:0.65rem; letter-spacing:.06em; vertical-align:1px; }}
  .rb-card table {{ width:100%; border-collapse:collapse; font-size:0.78rem; }}
  .rb-card td, .rb-card th {{ padding:3px 8px; border-bottom:1px solid #f1f2f4; vertical-align:top; text-align:left; white-space:nowrap; }}
  .rb-card th {{ font-size:0.7rem; color:#888; font-weight:600; }}
  .rb-card td.rb-v {{ text-align:right; font-weight:700; white-space:nowrap; }}
  .rb-card td.rb-n {{ color:#888; width:18px; text-align:right; }}
  .rb-card td.rb-d {{ color:#888; font-size:0.72rem; }}
  .rb-card tr.rb-cur td {{ background:#fff8e1; }}
  .sl-table {{
    width: auto;
    min-width: 560px;
    border-collapse: collapse;
    font-size: 0.82rem;
  }}
  .sl-table th {{
    padding: 7px 10px;
    text-align: left;
    font-weight: 650;
    font-size: 0.74rem;
    color: #e7ecf2;
    white-space: nowrap;
    background: var(--sidebar);
    cursor: default;
    border-bottom: 1px solid var(--sidebar-head);
  }}
  .sl-table th.sl-th-r {{ text-align: right; }}
  .sl-table td {{
    padding: 7px 10px;
    border-bottom: 1px solid var(--line-soft);
    color: var(--ink) !important;
    vertical-align: top;
    font-weight: 400 !important;
  }}
  .sl-table tbody tr:hover td {{ background: var(--hover-row); }}
  .mp-gold-row td {{ background: #fcf2d8 !important; }}
  .sl-rank {{
    text-align: right;
    padding-right: 14px !important;
    color: #888 !important;
    font-size: 0.78rem;
    width: 32px;
  }}
  .sl-date-cell {{ white-space: nowrap; color: #555 !important; font-size: 0.78rem; min-width: 70px; }}
  .sl-loc-cell {{ white-space: nowrap; font-size: 0.78rem; color: #555 !important; max-width: 150px; overflow: hidden; text-overflow: ellipsis; text-align: left; }}
  .sl-game-cell {{ min-width: 200px; max-width: 380px; white-space: nowrap; }}
  /* FanMatch: KenPom-tight rows, the MVP line right under the game */
  #sl-body-fanmatch td {{ padding: 3px 8px; line-height: 1.25; vertical-align: middle; }}
  #sl-body-fanmatch .sl-mvp {{ font-size: 0.68rem; line-height: 1.1; margin: 0; color: var(--ink-3); }}
  .sl-game-winner {{ font-weight: 700; color: #000 !important; }}
  .sl-game-loser {{ color: #555 !important; }}
  .sl-score {{ font-weight: 700; color: #000 !important; }}
  .sl-score-loser {{ color: #555 !important; }}
  .sl-net {{ font-size: 0.75rem; color: #777 !important; padding-left: 3px; }}
  .sl-ot {{ font-size: 0.75rem; color: #888 !important; padding-left: 4px; }}
  .sl-detail-cell {{
    text-align: right;
    color: #333 !important;
    white-space: nowrap;
    font-size: 0.8rem;
  }}
  .sl-val-cell {{
    text-align: right;
    font-weight: 700 !important;
    color: #1565c0 !important;
    white-space: nowrap;
  }}
  .sl-wp-low {{ color: #c62828 !important; }}
  .sl-cal-nav {{
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 0;
    margin-bottom: 14px;
    font-size: 0.85rem;
  }}
  .sl-cal-btn {{
    background: #1a1a1a;
    border: 1px solid #333;
    color: #aaa;
    padding: 5px 12px;
    cursor: pointer;
    font-size: 1rem;
    line-height: 1;
    border-radius: 3px;
  }}
  .sl-cal-btn:hover {{ background: #262626; color: #fff; }}
  .sl-cal-btn:disabled {{ opacity: 0.25; cursor: default; }}
  .sl-cal-center {{
    display: flex;
    flex-direction: column;
    align-items: center;
    min-width: 180px;
    margin: 0 10px;
  }}
  .sl-cal-date {{
    font-weight: 700;
    color: #fff;
    font-size: 0.95rem;
  }}
  .sl-cal-count {{ font-size: 0.75rem; color: #666; margin-top: 1px; }}
  #sl-date-input {{
    padding: 4px 8px;
    border: 1px solid #333;
    border-radius: 3px;
    background: #1a1a1a;
    color: #888;
    font-size: 0.78rem;
    cursor: pointer;
  }}
  .sl-wab-btn {{
    padding: 4px 12px;
    border: 1px solid #555;
    border-radius: 4px;
    background: #222;
    color: #aaa;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
    transition: background 0.15s;
  }}
  .sl-wab-btn:hover {{ background: #333; color: #fff; }}
  .sl-wab-btn.active {{ background: #1a1a2e; color: #fff; border-color: #4a6fa5; }}
  .lotn-wrap {{
    background: var(--sidebar);
    border: 1px solid var(--sidebar-head);
    border-radius: 6px;
    padding: 10px 16px;
    margin: 14px auto 0;
    max-width: 860px;
    font-size: 0.82rem;
    color: #cfd6de;
    text-align: center;
    box-shadow: 0 1px 3px rgba(28, 39, 51, 0.15);
  }}
  .lotn-label {{
    display: block;
    color: var(--sidebar-accent);
    font-weight: 700;
    margin-bottom: 6px;
    white-space: nowrap;
    font-size: 0.75rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }}
  .lotn-player {{ color: #fff; font-weight: 600; }}
  .lotn-pts {{ color: #f4c95d; font-weight: 700; }}
  .sl-wab-pos {{ color: #1565c0 !important; font-weight: 700; }}
  .sl-wab-neg {{ color: #c62828 !important; font-weight: 700; }}
  .sl-wab-bubble-line {{ pointer-events: none; }}
  .sl-wab-bubble-line td {{ background: transparent; border-top: 2px dashed #aaa; border-bottom: none; padding: 2px 8px; text-align: center; font-size: 0.72rem; color: #888; font-style: italic; }}
  .sl-wab-bar-wrap {{
    display: inline-block;
    width: 60px;
    height: 8px;
    background: #e0e0e0;
    border-radius: 4px;
    vertical-align: middle;
    margin-left: 6px;
    overflow: hidden;
    position: relative;
  }}
  .sl-wab-bar {{
    display: inline-block;
    height: 100%;
    border-radius: 4px;
    position: absolute;
    left: 0;
    top: 0;
  }}
  /* --- Quad game tooltip --- */
  #quad-tip {{
    position: fixed;
    display: none;
    background: #1a1a2e;
    border: 1px solid #444;
    border-radius: 6px;
    padding: 8px 12px;
    font-size: 0.78rem;
    color: #e0e0e0;
    pointer-events: none;
    z-index: 9999;
    min-width: 260px;
    box-shadow: 0 4px 16px rgba(0,0,0,0.6);
    white-space: nowrap;
  }}
  #quad-tip table {{ border-collapse: collapse; width: 100%; }}
  #quad-tip td {{ padding: 2px 8px 2px 0; }}
  #quad-tip td:first-child {{ color: #888; font-size: 0.72rem; }}
  #quad-tip .qt-w {{ color: #6ee7a0; font-weight: 700; }}
  #quad-tip .qt-l {{ color: #f87171; font-weight: 700; }}
  /* --- Trends tab --- */
  .trends-controls {{
    display: flex;
    flex-wrap: wrap;
    gap: 10px 20px;
    align-items: center;
    justify-content: center;
    padding: 10px 0 16px;
  }}
  .trends-ctl-group {{
    display: flex;
    align-items: center;
    gap: 6px;
  }}
  .trends-ctl-group label {{
    font-size: 12px;
    color: #aaa;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.05em;
  }}
  .trends-month-btn {{
    padding: 4px 10px;
    border-radius: 14px;
    border: 1px solid #555;
    background: #222;
    color: #ccc;
    cursor: pointer;
    font-size: 12px;
    transition: all 0.15s;
  }}
  .trends-month-btn:hover {{ background: #333; color: #fff; }}
  .trends-month-btn.active {{
    background: #1a1a2e;
    color: #fff;
    border-color: #4a6fa5;
    font-weight: 600;
  }}
  .trends-team-sel {{
    padding: 4px 8px;
    border-radius: 6px;
    border: 1px solid #555;
    background: #222;
    color: #ccc;
    font-size: 12px;
    max-width: 200px;
  }}
  .trends-team-card {{
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 10px 16px;
    margin-bottom: 14px;
    background: var(--surface);
    display: flex;
    flex-wrap: wrap;
    gap: 10px 20px;
    align-items: center;
    box-shadow: 0 1px 2px rgba(28, 39, 51, 0.05);
  }}
  .trends-card-name {{
    font-size: 15px;
    font-weight: 700;
    color: var(--ink);
  }}
  .trends-card-season {{
    font-size: 12px;
    padding-left: 14px;
    border-left: 1px solid var(--line);
  }}
  .trends-table-outer {{
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
  }}
  .trends-tbl {{
    width: 100%;
    border-collapse: collapse;
    font-size: 12px;
    white-space: nowrap;
  }}
  .trends-tbl thead th {{
    padding: 7px 10px;
    text-align: center;
    color: #888;
    font-weight: 600;
    font-size: 11px;
    border-bottom: 2px solid #333;
    cursor: default;
    white-space: nowrap;
  }}
  .trends-tbl thead th:first-child {{ text-align: left; }}
  .trends-tbl tbody td {{
    padding: 7px 10px;
    text-align: center;
    border-bottom: 1px solid #1e1e1e;
  }}
  .trends-tbl tbody td:first-child {{
    text-align: left;
    font-weight: 700;
    font-size: 13px;
  }}
  .trends-tbl tbody tr:hover td {{ background: var(--hover-row) !important; color: var(--ink) !important; }}
  .trends-tbl tbody tr:hover td.trends-td-good1 {{ color: #43a06d !important; }}
  .trends-tbl tbody tr:hover td.trends-td-good2 {{ color: #1e8e4b !important; }}
  .trends-tbl tbody tr:hover td.trends-td-good3 {{ color: #0c7a3c !important; }}
  .trends-tbl tbody tr:hover td.trends-td-bad1  {{ color: #d9857b !important; }}
  .trends-tbl tbody tr:hover td.trends-td-bad2  {{ color: #cf5548 !important; }}
  .trends-tbl tbody tr:hover td.trends-td-bad3  {{ color: #b3261e !important; }}
  .trends-tbl tbody tr:hover td.trends-td-na    {{ color: #b0b8c2 !important; }}
  .trends-td-na {{ color: #b0b8c2; }}
  .trends-td-good1 {{ color: #43a06d; }}
  .trends-td-good2 {{ color: #1e8e4b; font-weight: 600; }}
  .trends-td-good3 {{ color: #0c7a3c; font-weight: 700; }}
  .trends-td-bad1  {{ color: #d9857b; }}
  .trends-td-bad2  {{ color: #cf5548; font-weight: 600; }}
  .trends-td-bad3  {{ color: #b3261e; font-weight: 700; }}
  #trends-tooltip {{
    position: fixed;
    background: rgba(20,20,30,0.95);
    color: #fff;
    font-size: 12px;
    padding: 5px 10px;
    border-radius: 6px;
    pointer-events: none;
    display: none;
    z-index: 9999;
    border: 1px solid #555;
    white-space: nowrap;
  }}
  /* --- Charts --- */
  .charts-shell {{
    max-width: 1180px;
    margin: 0;
    color: var(--ink);
  }}
  .charts-toolbar {{
    display: flex;
    justify-content: flex-start;
    align-items: flex-end;
    flex-wrap: wrap;
    gap: 14px;
    margin: 8px 0 14px;
  }}
  .charts-segment {{
    display: inline-flex;
    border: 1px solid #ced4da;
    border-radius: 4px;
    overflow: hidden;
    background: var(--surface);
  }}
  .charts-segment button {{
    border: 0;
    border-right: 1px solid #ced4da;
    background: transparent;
    color: var(--ink-2);
    padding: 7px 18px;
    font-weight: 600;
    font-size: 0.84rem;
    cursor: pointer;
    transition: background 0.15s, color 0.15s;
  }}
  .charts-segment button:last-child {{ border-right: 0; }}
  .charts-segment button:hover {{ color: var(--navy); }}
  .charts-segment button.active {{
    background: var(--navy);
    color: #fff;
  }}
  .charts-segment button:disabled {{
    opacity: 0.45;
    cursor: default;
  }}
  .charts-control-grid {{
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    align-items: flex-end;
    justify-content: flex-start;
  }}
  .charts-control-group {{
    display: flex;
    flex-direction: column;
    gap: 3px;
  }}
  .charts-control-group label {{
    color: var(--ink);
    font-size: 0.78rem;
    font-weight: 700;
  }}
  .charts-control-group select {{
    min-width: 160px;
    background: var(--surface);
    color: var(--ink);
    border: 1px solid #ced4da;
    border-radius: 4px;
    padding: 7px 10px;
    font-size: 0.82rem;
    cursor: pointer;
  }}
  .charts-control-group select:hover {{ border-color: #b9c4d2; }}
  .metric-combo {{ position: relative; display: inline-block; }}
  .metric-combo-input {{
    min-width: 210px;
    background: var(--surface);
    color: var(--ink);
    border: 1px solid #ced4da;
    border-radius: 4px;
    padding: 7px 10px;
    font-size: 0.82rem;
    outline: none;
  }}
  .metric-combo-input:focus {{ border-color: var(--navy); }}
  .metric-combo-input::placeholder {{ color: var(--ink-3); }}
  .metric-combo-list {{
    position: absolute;
    z-index: 60;
    left: 0; right: 0; top: 100%;
    margin-top: 2px;
    max-height: 260px;
    overflow-y: auto;
    background: var(--surface);
    border: 1px solid var(--line);
    border-radius: 4px;
    box-shadow: 0 6px 16px rgba(28, 39, 51, 0.12);
  }}
  .metric-combo-opt {{ padding: 6px 9px; font-size: 0.78rem; color: var(--ink-2); cursor: pointer; white-space: nowrap; }}
  .metric-combo-opt:hover {{ background: #f1f4f8; color: var(--ink); }}
  .metric-combo-opt.sel {{ background: #e3ecf6; color: var(--navy); font-weight: 700; }}
  .metric-combo-empty {{ padding: 6px 9px; font-size: 0.78rem; color: var(--ink-3); }}
  .charts-action-row {{
    display: flex;
    gap: 5px;
  }}
  .charts-action-row button {{
    border: 1px solid #ced4da;
    border-radius: 4px;
    background: var(--surface);
    color: var(--ink-2);
    padding: 7px 10px;
    font-size: 0.8rem;
    font-weight: 600;
    cursor: pointer;
    transition: background 0.15s, color 0.15s;
  }}
  .charts-action-row button:hover {{
    background: #eef2f7;
    color: var(--ink);
  }}
  .charts-panel {{
    background: var(--surface);
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 18px;
    position: relative;
    box-shadow: 0 1px 2px rgba(28, 39, 51, 0.05);
  }}
  .chart-heading {{
    text-align: center;
    color: #222;
    font-size: 1.35rem;
    font-weight: 800;
    margin-bottom: 2px;
  }}
  .chart-subheading {{
    text-align: center;
    color: #555;
    font-size: 0.9rem;
    font-style: italic;
    margin-bottom: 12px;
  }}
  .chart-note {{
    color: #666;
    font-size: 0.78rem;
    text-align: center;
    margin-bottom: 8px;
  }}
  .chart-svg-wrap {{
    position: relative;
    width: 100%;
    overflow: visible;
  }}
  #charts-scatter {{
    width: 100%;
    height: auto;
    display: block;
    background: #fff;
    border-radius: 6px;
  }}
  .chart-axis-label {{
    fill: #222;
    font-size: 15px;
    font-weight: 800;
  }}
  .chart-tick {{
    fill: #444;
    font-size: 12px;
  }}
  .chart-avg {{ stroke: #b8bcc4; stroke-width: 2; }}
  .chart-avg-head {{ fill: #b8bcc4; }}
  .chart-grid {{
    stroke: #e3e3e3;
    stroke-width: 1;
  }}
  .chart-axis {{
    stroke: #bdbdbd;
    stroke-width: 1.5;
  }}
  .chart-bubble circle {{
    stroke-width: 2;
    cursor: pointer;
  }}
  .chart-bubble text {{
    pointer-events: none;
    text-anchor: middle;
    dominant-baseline: middle;
    font-size: 10px;
    font-weight: 800;
    letter-spacing: 0;
  }}
  .chart-bubble image {{
    cursor: pointer;
    pointer-events: auto;
  }}
  .chart-tooltip {{
    position: fixed;
    display: none;
    z-index: 9999;
    min-width: 230px;
    max-width: 280px;
    background: #2d2b78;
    color: #fff;
    border-radius: 4px;
    padding: 9px 11px;
    box-shadow: 0 4px 14px rgba(0,0,0,0.35);
    pointer-events: none;
    font-size: 0.78rem;
    line-height: 1.45;
  }}
  .chart-tooltip strong {{
    display: block;
    margin-bottom: 5px;
    font-size: 0.82rem;
  }}

  /* ================================================================
     Light-theme legibility overrides for tabs not yet redesigned
     (Miscellaneous, FanMatch, Keys, Team Detail). These only prevent
     white-on-white text; full redesign of those tabs comes later.
     ================================================================ */
  .td-back {{ color: var(--link); }}
  .sl-nav a {{ color: var(--link); }}
  .sl-nav a.sl-active {{ color: var(--ink); }}
  .sl-nav-sep {{ color: #b6bdc7; }}
  .sl-page-title {{ color: var(--ink); }}
  .sl-game-count {{ color: var(--ink-2); }}
  .sl-cal-date {{ color: var(--ink); }}
  .sl-cal-btn {{ background: var(--surface); border: 1px solid var(--line); color: var(--ink-2); }}
  .sl-cal-btn:hover {{ background: #eef2f7; color: var(--ink); }}
  #sl-date-input {{ background: var(--surface); border: 1px solid var(--line); color: var(--ink-2); }}
  .sl-wab-btn {{ background: var(--surface); border: 1px solid var(--line); color: var(--ink-2); }}
  .sl-wab-btn:hover {{ background: #eef2f7; color: var(--ink); }}
  .sl-wab-btn.active {{ background: var(--navy); color: #fff; border-color: var(--navy); }}
  .trends-ctl-group label {{ color: var(--ink-2); }}
  .trends-month-btn {{ background: var(--surface); border-color: var(--line); color: var(--ink-2); }}
  .trends-month-btn:hover {{ background: #eef2f7; color: var(--ink); }}
  .trends-month-btn.active {{ background: var(--navy); color: #fff; border-color: var(--navy); }}
  .trends-team-sel {{ background: var(--surface); border-color: var(--line); color: var(--ink); }}
  .trends-tbl thead th {{ color: var(--ink-2); border-bottom-color: var(--line); }}
  .trends-tbl tbody td {{ border-bottom-color: var(--line-soft); }}
  .trends-tbl tbody tr:hover td {{ background: #eef2f7 !important; color: var(--ink) !important; }}
  /* Table header rows: one dark color (#252e3b) on every screen, white text; overrides the per-view header styles */
  th, thead th, .sl-table th, .trends-tbl thead th, .td-scouting th, .td-schedule th, .bx-table th,
  #teamstats-content .ts-table th, #player-content .pp-table th, #minmatrix-content th {{
    background: #252e3b !important;
    color: #fff !important;
    border-color: #1d2733 !important;
  }}
  th:hover {{ background: #323d4d !important; }}
  th.active {{ color: #ffcf70 !important; }}

  /* ── iPhone / iPad (portrait): the sidebar becomes a slide-out drawer behind a top bar; tables keep the name
     column pinned while the stats scroll sideways. Wider screens (iPad landscape, PC) keep the fixed sidebar. ── */
  #mob-bar, #mob-backdrop {{ display: none; }}
  .sl-table-wrap {{ max-width: 100%; }}   /* a wide table scrolls inside the page instead of widening it */
  #sl-tab-rate .sl-table-wrap {{ display: block; overflow-x: auto; }}   /* 21 columns: scroll sideways */
  #rate-table th, #rate-table td {{ padding: 6px 7px; font-size: 12px; white-space: nowrap; }}
  @media (max-width: 1024px) {{
    body {{ margin-left: 0; padding: 54px 10px 32px; }}
    #mob-bar {{
      display: flex; align-items: center; gap: 10px; position: fixed; top: 0; left: 0; right: 0; height: 46px;
      padding: 0 10px; background: var(--sidebar-head); color: #fff; z-index: 1001;
      box-shadow: 0 1px 4px rgba(0, 0, 0, 0.25);
    }}
    #mob-bar button {{
      background: none; border: 0; color: #fff; font-size: 1.5rem; line-height: 1; width: 44px; height: 44px;
      cursor: pointer; -webkit-tap-highlight-color: transparent;
    }}
    #mob-bar .mob-title {{ font-weight: 700; letter-spacing: 0.05em; font-size: 0.95rem; }}
    #mob-bar .mob-view {{ margin-left: auto; font-size: 0.8rem; color: var(--sidebar-ink); }}
    .toggle-center {{
      position: fixed !important; top: 0; bottom: 0; left: 0; width: 250px !important; margin: 0 !important;
      transform: translateX(-105%); transition: transform 0.22s ease; z-index: 1002; overflow-y: auto;
      padding: 0 0 16px !important; box-shadow: 2px 0 12px rgba(0, 0, 0, 0.3);
    }}
    body.nav-open .toggle-center {{ transform: none; }}
    body.nav-open #mob-backdrop {{ display: block; position: fixed; inset: 0; background: rgba(0, 0, 0, 0.35); z-index: 1000; }}
    .toggle-center button {{ min-height: 46px; font-size: 1rem; }}
    .table-wrap {{ -webkit-overflow-scrolling: touch; }}
    .top-bar {{ margin: 0 -10px 14px; padding: 10px; }}
    .season-toggle {{ max-width: 100%; overflow-x: auto; flex-wrap: nowrap; -webkit-overflow-scrolling: touch; }}
    #mob-bar .mob-view {{ min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; padding-right: 4px; }}
    .sl-table-outer {{ max-width: 100%; }}
    .sl-table-wrap {{ display: block; max-width: 100%; -webkit-overflow-scrolling: touch; }}
    .sl-nav {{ display: flex; flex-wrap: wrap; justify-content: center; align-items: center; line-height: 2; }}
    .sl-nav a {{ white-space: nowrap; }}
    select {{ max-width: 100%; }}
    .td-content > * {{ min-width: 0; max-width: 100%; }}
    .td-scouting {{ max-width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }}
    .sl-cal-nav {{ flex-wrap: wrap; row-gap: 8px; }}
    #sl-date-input {{ margin-left: 0 !important; }}
    #leaderboard th:nth-child(2), #leaderboard td:nth-child(2),
    #team-leaderboard th:nth-child(2), #team-leaderboard td:nth-child(2),
    #team-defense-leaderboard th:nth-child(2), #team-defense-leaderboard td:nth-child(2),
    #team-basic-leaderboard th:nth-child(2), #team-basic-leaderboard td:nth-child(2),
    #team-basic-defense-leaderboard th:nth-child(2), #team-basic-defense-leaderboard td:nth-child(2),
    #team-adv-offense-leaderboard th:nth-child(2), #team-adv-offense-leaderboard td:nth-child(2),
    #team-adv-defense-leaderboard th:nth-child(2), #team-adv-defense-leaderboard td:nth-child(2) {{
      position: sticky; left: 0; z-index: 2; box-shadow: 1px 0 0 var(--line), 3px 0 4px -2px rgba(0, 0, 0, 0.15);
    }}
    #leaderboard td:nth-child(2), #team-leaderboard td:nth-child(2), #team-defense-leaderboard td:nth-child(2),
    #team-basic-leaderboard td:nth-child(2), #team-basic-defense-leaderboard td:nth-child(2),
    #team-adv-offense-leaderboard td:nth-child(2), #team-adv-defense-leaderboard td:nth-child(2) {{
      background: var(--surface); max-width: 46vw; overflow: hidden; text-overflow: ellipsis;
    }}
    #leaderboard thead th:nth-child(2), #team-leaderboard thead th:nth-child(2), #team-defense-leaderboard thead th:nth-child(2),
    #team-basic-leaderboard thead th:nth-child(2), #team-basic-defense-leaderboard thead th:nth-child(2),
    #team-adv-offense-leaderboard thead th:nth-child(2), #team-adv-defense-leaderboard thead th:nth-child(2) {{ z-index: 4; }}
  }}

  /* Misc -> Hall of Fame takes the page but the sidebar (hofInit sets body.hof-on) */
  body.hof-on {{ padding: 0 !important; background: #0d0f14; }}
  body.hof-on #season-toggle, body.hof-on #sl-nav, body.hof-on #sl-page-title {{ display: none !important; }}
  body.hof-on #storylines-view > div {{ padding: 0 !important; }}
  body.hof-on #hof-frame {{ border-radius: 0 !important; }}
  body.hof-on .top-bar > .filter-bar, body.hof-on .top-bar > .team-search-wrap {{ display: none !important; }}
  body.hof-on .top-bar {{ background: transparent !important; border: 0 !important; box-shadow: none !important; padding-top: 0 !important; padding-bottom: 0 !important; margin-bottom: 0 !important; }}
  @media (min-width: 1025px) {{ body.hof-on .top-bar {{ height: 0 !important; min-height: 0 !important; }} }}
</style>
</head>
<body>
<div id="opp-float-tip"></div>
<div id="pace-float-tip"></div>
<div id="td-form-tip"></div>

<div class="top-bar">
  <div class="filter-bar">
    <div class="filter-group">
      <label>Region:</label>
      <div class="multi-select" id="ms-region">
        <button class="ms-btn" onclick="togglePanel('ms-region')">All</button>
        <div class="ms-panel" id="ms-region-panel">
          <label><input type="radio" name="region" value="All" checked onchange="onRegionChange()"> All</label>
          <label><input type="radio" name="region" value="South" onchange="onRegionChange()"> South</label>
          <label><input type="radio" name="region" value="North" onchange="onRegionChange()"> North</label>
        </div>
      </div>
    </div>
    <div class="filter-group">
      <label>Conference:</label>
      <div class="multi-select" id="ms-conf">
        <button class="ms-btn" onclick="togglePanel('ms-conf')">All</button>
        <div class="ms-panel" id="ms-conf-panel"></div>
      </div>
    </div>
    <div class="filter-group">
      <label>Team:</label>
      <div class="multi-select" id="ms-team">
        <button class="ms-btn" onclick="togglePanel('ms-team')">All</button>
        <div class="ms-panel" id="ms-team-panel"></div>
      </div>
    </div>
  </div>
  <div id="mob-bar"><button aria-label="Menu" onclick="toggleNav()">&#9776;</button><span class="mob-title">WSC NORTH</span><span class="mob-view" id="mob-view">Team Stats</span></div>
  <div id="mob-backdrop" onclick="toggleNav(false)"></div>
  <div class="toggle-center">
    <div class="toggle-wrap" style="margin-bottom:0">
      <button id="btn-team" class="active" onclick="showView('team')">Team Stats</button>
      <button id="btn-individual" onclick="showView('individual')">Individual Stats</button>
      <button id="btn-charts" onclick="showView('charts')">Charts</button>
      <button id="btn-keys" onclick="showView('keys')">Keys</button>
      <button id="btn-fanmatch" onclick="showView('fanmatch')">FanMatch</button>
      <button id="btn-universe" onclick="showView('universe')">Universe</button>
      <button id="btn-storylines" onclick="showView('storylines')">Miscellaneous</button>
      <button id="btn-hof" onclick="openHof()">Hall of Fame</button>
    </div>
  </div>
  <script>
  // Phone / iPad portrait: the menu is a drawer (the ☰ button); picking a section closes it and names it in the top bar
  function toggleNav(open) {{
    document.body.classList.toggle('nav-open', open === undefined ? !document.body.classList.contains('nav-open') : open);
  }}
  document.querySelectorAll('.toggle-center button').forEach(b => b.addEventListener('click', () => toggleNav(false)));
  // the top bar names the section showing, however it was opened (the menu, a link from another section)
  window.addEventListener('load', () => {{
    const show = window.showView; if (typeof show !== 'function') return;
    window.showView = function (v) {{
      const r = show.apply(this, arguments);
      const b = document.getElementById('btn-' + v), lab = document.getElementById('mob-view');
      if (lab && b) lab.textContent = b.textContent.trim();
      return r;
    }};
  }});
  </script>
  <div class="team-search-wrap">
    <input type="text" id="team-search-input" placeholder="Search Teams" oninput="onTeamSearch()" onfocus="onTeamSearch()">
    <div class="search-dropdown" id="team-search-dropdown"></div>
  </div>
</div>
<div class="sub-toggle-wrap" id="sub-toggle">
  <div class="team-mode-wrap" id="team-mode-wrap">
    <label for="team-mode-select">Mode:</label>
    <select id="team-mode-select" onchange="onTeamModeChange(this.value)">
      <option value="advanced" selected>Advanced</option>
      <option value="basic">Basic</option>
      <option value="four_factors">Four Factors</option>
      <option value="adv_offense">Adv. Offense</option>
      <option value="adv_defense">Adv. Defense</option>
    </select>
  </div>
  <div class="team-mode-wrap" id="ind-mode-wrap" style="display:none">
    <label for="ind-mode-select">Mode:</label>
    <select id="ind-mode-select" onchange="onIndModeChange(this.value)">
      <option value="basic" selected>Basic</option>
      <option value="advanced">Advanced</option>
    </select>
  </div>
</div>

<label class="conf-toggle-label" id="conf-toggle-wrap">
  <input type="checkbox" id="conf-toggle" onchange="toggleConfMode(this.checked)">
  <span class="conf-toggle-text">Conference Only</span>
</label>

<h1 id="page-title">Individual Statistics Leaderboard</h1>
<div class="subtitle" id="page-subtitle">2026-27 Season — Per-Game Averages</div>
<div class="season-toggle" id="season-toggle">
  <button class="season-btn" id="btn-season-17" onclick="switchSeason('1617')">17</button>
  <span style="color:#aaa;font-size:0.9rem">|</span>
  <button class="season-btn" id="btn-season-18" onclick="switchSeason('1718')">18</button>
  <span style="color:#aaa;font-size:0.9rem">|</span>
  <button class="season-btn" id="btn-season-19" onclick="switchSeason('1819')">19</button>
  <span style="color:#aaa;font-size:0.9rem">|</span>
  <button class="season-btn" id="btn-season-20" onclick="switchSeason('1920')">20</button>
  <span style="color:#aaa;font-size:0.9rem">|</span>
  <button class="season-btn" id="btn-season-22" onclick="switchSeason('2122')">22</button>
  <span style="color:#aaa;font-size:0.9rem">|</span>
  <button class="season-btn" id="btn-season-23" onclick="switchSeason('2223')">23</button>
  <span style="color:#aaa;font-size:0.9rem">|</span>
  <button class="season-btn" id="btn-season-24" onclick="switchSeason('2324')">24</button>
  <span style="color:#aaa;font-size:0.9rem">|</span>
  <button class="season-btn" id="btn-season-25" onclick="switchSeason('2425')">25</button>
  <span style="color:#aaa;font-size:0.9rem">|</span>
  <button class="season-btn" id="btn-season-26" onclick="switchSeason('2526')">26</button>
  <span style="color:#aaa;font-size:0.9rem">|</span>
  <button class="season-btn active" id="btn-season-27" onclick="switchSeason('2627')">27</button>
</div>
<div class="info" id="page-info">{len(players)} qualified players · 30% minutes played minimum · Click any column header to sort · Generated {timestamp}</div>

<div id="individual-view">
<div id="ind-adv-tabs" style="display:none;margin-bottom:14px">
  <div style="display:flex;flex-wrap:wrap;justify-content:center;gap:5px">
  <button class="adv-cat-btn active" data-cat="ind_ortg" onclick="switchIndCat('ind_ortg')">ORtg</button>
  <button class="adv-cat-btn" data-cat="ind_drtg" onclick="switchIndCat('ind_drtg')">DRtg</button>
  <button class="adv-cat-btn" data-cat="efg_pct" onclick="switchIndCat('efg_pct')">eFG%</button>
  <button class="adv-cat-btn" data-cat="ts_pct" onclick="switchIndCat('ts_pct')">TS%</button>
  <button class="adv-cat-btn" data-cat="rts" onclick="switchIndCat('rts')">rTS%</button>
  <button class="adv-cat-btn" data-cat="tsadd" onclick="switchIndCat('tsadd')">TSAdd/100</button>
  <button class="adv-cat-btn" data-cat="min_pct" onclick="switchIndCat('min_pct')">%Min</button>
  <button class="adv-cat-btn" data-cat="usage_pct" onclick="switchIndCat('usage_pct')">%Poss</button>
  <button class="adv-cat-btn" data-cat="shot_pct" onclick="switchIndCat('shot_pct')">%Shots</button>
  <button class="adv-cat-btn" data-cat="shots100" onclick="switchIndCat('shots100')">SHOTS/100</button>
  <button class="adv-cat-btn" data-cat="oreb_pct" onclick="switchIndCat('oreb_pct')">OREB%</button>
  <button class="adv-cat-btn" data-cat="dreb_pct" onclick="switchIndCat('dreb_pct')">DREB%</button>
  <button class="adv-cat-btn" data-cat="tov_pct" onclick="switchIndCat('tov_pct')">TO%</button>
  <button class="adv-cat-btn" data-cat="ast_rate" onclick="switchIndCat('ast_rate')">ARate</button>
  <button class="adv-cat-btn" data-cat="blk_pct" onclick="switchIndCat('blk_pct')">Blk%</button>
  <button class="adv-cat-btn" data-cat="stl_pct" onclick="switchIndCat('stl_pct')">Stl%</button>
  <button class="adv-cat-btn" data-cat="stl100" onclick="switchIndCat('stl100')">STL/100</button>
  <button class="adv-cat-btn" data-cat="blk100" onclick="switchIndCat('blk100')">BLK/100</button>
  <button class="adv-cat-btn" data-cat="ft_rate" onclick="switchIndCat('ft_rate')">FTRate</button>
  <button class="adv-cat-btn" data-cat="fc_per_40" onclick="switchIndCat('fc_per_40')">FC/40</button>
  <button class="adv-cat-btn" data-cat="fd_per_40" onclick="switchIndCat('fd_per_40')">FD/40</button>
  <button class="adv-cat-btn" data-cat="twop" onclick="switchIndCat('twop')">2P%</button>
  <button class="adv-cat-btn" data-cat="tpp" onclick="switchIndCat('tpp')">3P%</button>
  <button class="adv-cat-btn" data-cat="tp_rts" onclick="switchIndCat('tp_rts')">3P rTS%</button>
  <button class="adv-cat-btn" data-cat="tpr" onclick="switchIndCat('tpr')">3PR</button>
  <button class="adv-cat-btn" data-cat="ftp" onclick="switchIndCat('ftp')">FT%</button>
  <button class="adv-cat-btn" data-cat="bpm2" onclick="switchIndCat('bpm2')">BPM 2.0</button>
  <button class="adv-cat-btn" data-cat="bpr" onclick="switchIndCat('bpr')">BPR</button>
  <button class="adv-cat-btn" data-cat="porp" onclick="switchIndCat('porp')">PRPG!</button>
  <button class="adv-cat-btn" data-cat="pir" onclick="switchIndCat('pir')">PIR</button>
  <button class="adv-cat-btn" data-cat="per" onclick="switchIndCat('per')">PER</button>
  <button class="adv-cat-btn" data-cat="ws" onclick="switchIndCat('ws')">Win Shares</button>
  </div>
</div>
<div id="basic-view">
<div class="table-wrap">
<table id="leaderboard">
<thead>
<tr>
  <th data-col="rank" data-type="num">#</th>
  <th data-col="name" data-type="str">Name</th>
  <th data-col="school" data-type="str">School</th>
  <th data-col="gp" data-type="num">GP</th>
  <th data-col="mpg" data-type="num">MPG</th>
  <th data-col="ppg" data-type="num" class="active desc">PPG</th>
  <th data-col="orpg" data-type="num">OREB</th>
  <th data-col="drpg" data-type="num">DREB</th>
  <th data-col="rpg" data-type="num">RPG</th>
  <th data-col="apg" data-type="num">APG</th>
  <th data-col="spg" data-type="num">SPG</th>
  <th data-col="bpg" data-type="num">BPG</th>
  <th data-col="topg" data-type="num">TO</th>
  <th data-col="fgm" data-type="num">FGM-A</th>
  <th data-col="fgp" data-type="num">FG%</th>
  <th data-col="twom" data-type="num">2PM-A</th>
  <th data-col="twop" data-type="num">2P%</th>
  <th data-col="tpm" data-type="num">3PM-A</th>
  <th data-col="tpp" data-type="num">3P%</th>
  <th data-col="ftm" data-type="num">FTM-A</th>
  <th data-col="ftp" data-type="num">FT%</th>
  <th data-col="dd" data-type="num" title="Double-doubles: 10+ in two of points, rebounds, assists, steals, blocks">DD</th>
  <th data-col="td" data-type="num" title="Triple-doubles: 10+ in three of points, rebounds, assists, steals, blocks">TD</th>
</tr>
</thead>
<tbody id="tbody"></tbody>
</table>
</div>
</div>
<div id="adv-view" style="display:none">
<div style="display:flex;justify-content:center">
<div class="table-wrap" style="width:auto;min-width:0;border:1px solid #bbb">
<table id="adv-leaderboard" style="width:auto">
<thead><tr>
  <th style="width:36px">#</th>
  <th>Name</th>
  <th>School</th>
  <th style="width:34px">GP</th>
  <th id="adv-volume-th" style="display:none;min-width:76px">M-A</th>
  <th id="adv-stat-th" style="min-width:90px">Stat</th>
  <th class="bpm2-th" style="display:none;min-width:74px;cursor:pointer" onclick="sortBpm2('dbpm')">DBPM</th>
  <th class="bpm2-th" style="display:none;min-width:74px;cursor:pointer" onclick="sortBpm2('bpm')">BPM</th>
  <th class="bpm2-th" style="display:none;min-width:74px;cursor:pointer" onclick="sortBpm2('vorp')">VORP</th>
  <th class="bpr-th" style="display:none;min-width:64px;cursor:pointer" onclick="sortBpr('dbpr')" title="Defensive BPR: points per 100 possessions fewer allowed than CCC average, with nine average players">DBPR</th>
  <th class="bpr-th" style="display:none;min-width:64px;cursor:pointer" onclick="sortBpr('bpr')" title="BPR = OBPR + DBPR: points per 100 possessions better than the opponent with nine average players">BPR</th>
  <th class="bpr-th" style="display:none;min-width:70px;cursor:pointer" onclick="sortBpr('box_bpr')" title="Box BPR: his box stats alone, weighted by what each stat says about on-court results (the starting point for BPR)">Box BPR</th>
  <th class="bpr-th" style="display:none;min-width:48px;cursor:pointer" onclick="sortBpr('bpm_pos')" title="Position (BPM 2.0): 1 = point guard, 5 = center">Pos</th>
  <th class="bpr-th" style="display:none;min-width:48px;cursor:pointer" onclick="sortBpr('bpm_role')" title="Offensive role (BPM 2.0): 1 = creator, 5 = receiver">Role</th>
  <th class="bpr-th" style="display:none;min-width:58px;cursor:pointer" onclick="sortBpr('bpr_poss')" title="Offensive possessions in clean play-by-play stretches (garbage time out)">Poss</th>
  <th class="bpr-th" style="display:none;min-width:64px;cursor:pointer" onclick="sortBpr('bpr_aem')" title="Adj. team efficiency margin with him on the floor (opponents on the floor adjusted for)">Adj EM</th>
  <th class="bpr-th" style="display:none;min-width:48px;cursor:pointer" onclick="sortBpr('bpr_pm')" title="Points for minus points against with him on the floor (clean play-by-play stretches)">+/-</th>
  <th class="ws-th" style="display:none;min-width:60px;cursor:pointer" onclick="sortWs('dws')">DWS</th>
  <th class="ws-th" style="display:none;min-width:60px;cursor:pointer" onclick="sortWs('ws')">WS</th>
  <th class="ws-th" style="display:none;min-width:64px;cursor:pointer" onclick="sortWs('ws40')">WS/40</th>
</tr></thead>
<tbody id="adv-tbody"></tbody>
</table>
</div>
</div>
</div>
</div>

<div id="charts-view" style="display:none;">
  <div class="charts-shell">
    <div class="charts-toolbar">
      <div class="charts-segment">
        <button id="chart-mode-individual" class="active" onclick="setChartMode('individual')">Individual</button>
        <button id="chart-mode-team" onclick="setChartMode('team')">Team</button>
      </div>
      <div class="charts-control-grid">
        <div class="charts-control-group">
          <label for="chart-preset">Suggestions:</label>
          <select id="chart-preset" onchange="onChartPresetChange()">
            <option value="" selected></option>
            <option value="shooting_3p">3P% vs 3PA Rate</option>
            <option value="ast_tov">AST Rate vs TOV%</option>
            <option value="stl_blk">Stl% vs Blk%</option>
            <option value="usage_ts">Usage vs TS%</option>
          </select>
        </div>
        <div class="charts-control-group">
          <label for="chart-stats-scope">Stats Scope:</label>
          <select id="chart-stats-scope" onchange="onChartControlsChange()">
            <option value="full">Full Season</option>
            <option value="conference">Conference Only</option>
            <option value="last5">Last 5 Games</option>
            <option value="last10">Last 10 Games</option>
            <option value="playoffs">Playoffs</option>
            <option value="wins">Wins</option>
            <option value="losses">Losses</option>
            <option value="home">Home</option>
            <option value="away">Away</option>
            <option value="neutral">Neutral</option>
            <option value="away_neutral">Away + Neutral</option>
            <option value="conf_wins">Conference Wins</option>
            <option value="conf_losses">Conference Losses</option>
            <option value="conf_home">Conference Home</option>
            <option value="conf_away">Conference Away</option>
            <option value="nonconf">Non-Conference</option>
            <option value="nonconf_wins">Non-Conference Wins</option>
            <option value="nonconf_losses">Non-Conference Losses</option>
            <option value="q1a">Quad 1A</option>
            <option value="q1">Quad 1</option>
            <option value="q2">Quad 2</option>
            <option value="q12">Quad 1 + 2</option>
            <option value="q3">Quad 3</option>
            <option value="q4">Quad 4</option>
          </select>
        </div>
        <div class="charts-control-group">
          <label for="chart-region">Region:</label>
          <select id="chart-region" onchange="onChartControlsChange()">
            <option value="Both" selected>Both</option>
            <option value="South">South</option>
            <option value="North">North</option>
          </select>
        </div>
        <div class="charts-control-group">
          <label for="chart-filter-conf">Select Conferences:</label>
          <select id="chart-filter-conf" onchange="onChartControlsChange()"><option value="All">All</option></select>
        </div>
        <div class="charts-control-group">
          <label for="chart-filter-team">Filter By Teams:</label>
          <select id="chart-filter-team" onchange="onChartControlsChange()"><option value="All">All</option></select>
        </div>
        <div class="charts-control-group">
          <label for="chart-focus-conf">Focus Conferences:</label>
          <select id="chart-focus-conf" onchange="onChartControlsChange()"><option value="All">All</option></select>
        </div>
        <div class="charts-control-group">
          <label for="chart-focus-team">Focus Teams:</label>
          <select id="chart-focus-team" onchange="onChartControlsChange()"><option value="All">All</option></select>
        </div>
        <div class="charts-control-group">
          <label>X-Axis Metric:</label>
          <div class="metric-combo">
            <input id="chart-x-input" class="metric-combo-input" type="text" placeholder="Select or type to filter…" autocomplete="off"
                   oninput="comboFilter('x')" onfocus="comboOpen('x')" onblur="comboBlur('x')" onkeydown="comboKey(event,'x')">
            <div id="chart-x-list" class="metric-combo-list" style="display:none"></div>
          </div>
        </div>
        <div class="charts-control-group">
          <label>Y-Axis Metric:</label>
          <div class="metric-combo">
            <input id="chart-y-input" class="metric-combo-input" type="text" placeholder="Select or type to filter…" autocomplete="off"
                   oninput="comboFilter('y')" onfocus="comboOpen('y')" onblur="comboBlur('y')" onkeydown="comboKey(event,'y')">
            <div id="chart-y-list" class="metric-combo-list" style="display:none"></div>
          </div>
        </div>
        <div class="charts-action-row">
          <button onclick="flipChartAxes()">Flip Axes</button>
          <button onclick="randomizeChartMetrics()">Randomize</button>
        </div>
      </div>
    </div>
    <div class="charts-panel">
      <div class="chart-heading">3-Point Percentage vs Three Point Attempt Rate</div>
      <div class="chart-subheading" id="chart-subtitle">2026-27 Individual Players</div>
      <div class="chart-note" id="chart-note"></div>
      <div class="chart-svg-wrap">
        <svg id="charts-scatter" viewBox="0 0 980 620" role="img" aria-label="3-point percentage vs three point attempt rate scatter plot"></svg>
        <div class="chart-tooltip" id="chart-tooltip"></div>
      </div>
    </div>
  </div>
</div>

<div id="team-view" style="display:none;">
<div class="table-wrap">
<table id="team-leaderboard">
<thead>
<tr>
  <th data-col="rank" data-type="num" data-table="team">#</th>
  <th data-col="team" data-type="str" data-table="team">Team</th>
  <th data-col="gp" data-type="num" data-table="team">GP</th>
  <th data-col="record" data-type="rec" data-table="team">Record</th>
  <th data-col="conf" data-type="rec" data-table="team">Conf</th>
  <th data-col="tempo" data-type="num" data-table="team">TEMPO</th>
  <th data-col="ortg" data-type="num" data-table="team">ORTG</th>
  <th data-col="drtg" data-type="num" data-table="team">DRTG</th>
  <th data-col="net_rtg" data-type="num" data-table="team" class="active desc">NET RTG</th>
  <th data-col="opp_adjust" data-type="num" data-table="team" title="Opponent Adjust: Red bar = plays UP to competition (better vs strong teams, worse vs weak). Blue bar = crushes weak opponents but disappoints vs strong. Near zero = consistent regardless of opponent.">OPP ADJ</th>
  <th data-col="pace_adjust" data-type="num" data-table="team" title="Pace Adjust: Measures how well each team performs above or below expectation in games played at a higher or lower pace than usual. Orange bar = better in up-tempo games. Blue bar = better in slow-paced games. Near zero = consistent regardless of pace.">PACE ADJ</th>
  <th data-col="opp_ortg" data-type="num" data-table="team">Opp ORTG</th>
  <th data-col="opp_drtg_sos" data-type="num" data-table="team">Opp DRTG</th>
  <th data-col="sos" data-type="num" data-table="team">SOS</th>
  <th data-col="ncsos" data-type="num" data-table="team">NCSOS</th>
  <th data-col="luck" data-type="num" data-table="team" title="Luck: Actual W% minus Pythagorean expected W% — positive means won more games than expected, negative means fewer">Luck</th>
</tr>
</thead>
<tbody id="team-tbody"></tbody>
</table>
</div>
</div>

<div id="team-defense-view" style="display:none;">
<div class="table-wrap">
<table id="team-defense-leaderboard">
<thead>
<tr>
  <th rowspan="2" data-col="rank" data-type="num" data-table="def" style="vertical-align:bottom">#</th>
  <th rowspan="2" data-col="team" data-type="str" data-table="def" style="vertical-align:bottom">Team</th>
  <th rowspan="2" data-col="gp" data-type="num" data-table="def" style="vertical-align:bottom">GP</th>
  <th rowspan="2" data-col="record" data-type="rec" data-table="def" style="vertical-align:bottom">Record</th>
  <th rowspan="2" data-col="conf" data-type="rec" data-table="def" style="vertical-align:bottom">Conf</th>
  <th rowspan="2" data-col="tempo" data-type="num" data-table="def" style="vertical-align:bottom">TEMPO</th>
  <th rowspan="2" data-col="ortg" data-type="num" data-table="def" style="vertical-align:bottom">ORTG</th>
  <th rowspan="2" data-col="drtg" data-type="num" data-table="def" style="vertical-align:bottom">DRTG</th>
  <th rowspan="2" data-col="net_rtg" data-type="num" data-table="def" class="active desc" style="vertical-align:bottom">NET RTG</th>
  <th colspan="4" class="ff-grp ff-off">Offense</th>
  <th colspan="4" class="ff-grp ff-def">Defense</th>
</tr>
<tr>
  <th data-col="efg_pct" data-type="num" data-table="def" class="ff-off ff-first">eFG%</th>
  <th data-col="tov_pct" data-type="num" data-table="def" class="ff-off">TOV%</th>
  <th data-col="oreb_pct" data-type="num" data-table="def" class="ff-off">OREB%</th>
  <th data-col="ft_rate" data-type="num" data-table="def" class="ff-off">FTR</th>
  <th data-col="opp_efg_pct" data-type="num" data-table="def" class="ff-def ff-first">Opp eFG%</th>
  <th data-col="dreb_pct" data-type="num" data-table="def" class="ff-def">DREB%</th>
  <th data-col="opp_tov_pct" data-type="num" data-table="def" class="ff-def">Opp TOV%</th>
  <th data-col="opp_ft_rate" data-type="num" data-table="def" class="ff-def">Opp FTR</th>
</tr>
</thead>
<tbody id="team-defense-tbody"></tbody>
</table>
</div>
</div>

<div id="team-basic-view" style="display:none;">
<div class="table-wrap">
<table id="team-basic-leaderboard">
<thead>
<tr>
  <th data-col="rank" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('rank','num')">#</th>
  <th data-col="team" data-type="str" data-table="basic" style="cursor:pointer" onclick="doBasicSort('team','str')">Team</th>
  <th data-col="gp" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('gp','num')">GP</th>
  <th data-col="record" data-type="rec" data-table="basic" style="cursor:pointer" onclick="doBasicSort('record','rec')">Record</th>
  <th data-col="conf" data-type="rec" data-table="basic" style="cursor:pointer" onclick="doBasicSort('conf','rec')">Conf</th>
  <th data-col="ppg" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('ppg','num')">PPG</th>
  <th data-col="opp_ppg" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('opp_ppg','num')">Opp PPG</th>
  <th data-col="fgp" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('fgp','num')">FG%</th>
  <th data-col="twop" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('twop','num')">2P%</th>
  <th data-col="tpp" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('tpp','num')">3P%</th>
  <th data-col="ftp" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('ftp','num')">FT%</th>
  <th data-col="orebpg" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('orebpg','num')">OREB</th>
  <th data-col="drebpg" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('drebpg','num')">DREB</th>
  <th data-col="rpg" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('rpg','num')">RPG</th>
  <th data-col="apg" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('apg','num')">APG</th>
  <th data-col="spg" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('spg','num')">SPG</th>
  <th data-col="bpg" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('bpg','num')">BPG</th>
  <th data-col="topg" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('topg','num')">TO</th>
  <th data-col="pfpg" data-type="num" data-table="basic" style="cursor:pointer" onclick="doBasicSort('pfpg','num')">PF</th>
</tr>
</thead>
<tbody id="team-basic-tbody"></tbody>
</table>
</div>
</div>

<div id="team-basic-defense-view" style="display:none;">
<div class="table-wrap">
<table id="team-basic-defense-leaderboard">
<thead>
<tr>
  <th data-col="rank" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('rank','num')">#</th>
  <th data-col="team" data-type="str" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('team','str')">Team</th>
  <th data-col="gp" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('gp','num')">GP</th>
  <th data-col="record" data-type="rec" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('record','rec')">Record</th>
  <th data-col="conf" data-type="rec" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('conf','rec')">Conf</th>
  <th data-col="opp_ppg" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('opp_ppg','num')">Opp PPG</th>
  <th data-col="opp_fgp" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('opp_fgp','num')">Opp FG%</th>
  <th data-col="opp_twop" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('opp_twop','num')">Opp 2P%</th>
  <th data-col="opp_tpp" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('opp_tpp','num')">Opp 3P%</th>
  <th data-col="opp_ftp" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('opp_ftp','num')">Opp FT%</th>
  <th data-col="opp_orebpg" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('opp_orebpg','num')">Opp OREB</th>
  <th data-col="opp_drebpg" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('opp_drebpg','num')">Opp DREB</th>
  <th data-col="opp_rpg" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('opp_rpg','num')">Opp RPG</th>
  <th data-col="opp_apg" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('opp_apg','num')">Opp APG</th>
  <th data-col="opp_spg" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('opp_spg','num')">Opp SPG</th>
  <th data-col="opp_bpg" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('opp_bpg','num')">Opp BPG</th>
  <th data-col="opp_topg" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('opp_topg','num')">Opp TO</th>
  <th data-col="opp_pfpg" data-type="num" data-table="bdef" style="cursor:pointer" onclick="doBasicDefSort('opp_pfpg','num')">Opp PF</th>
</tr>
</thead>
<tbody id="team-basic-defense-tbody"></tbody>
</table>
</div>
</div>

<div id="team-adv-offense-view" style="display:none;">
<div class="table-wrap">
<table id="team-adv-offense-leaderboard">
<thead>
<tr>
  <th rowspan="2" data-col="rank" data-type="num" data-table="advo" style="cursor:pointer;vertical-align:bottom" onclick="doAdvOffSort('rank','num')">#</th>
  <th rowspan="2" data-col="team" data-type="str" data-table="advo" style="cursor:pointer;vertical-align:bottom;text-align:left" onclick="doAdvOffSort('team','str')">Team</th>
  <th rowspan="2" data-col="gp" data-type="num" data-table="advo" style="cursor:pointer;vertical-align:bottom" onclick="doAdvOffSort('gp','num')">GP</th>
  <th rowspan="2" data-col="ortg" data-type="num" data-table="advo" style="cursor:pointer;vertical-align:bottom" onclick="doAdvOffSort('ortg','num')">ORTg</th>
  <th colspan="4" style="text-align:center;border-bottom:1px solid #c9d1db;border-left:1px solid #c9d1db;font-size:0.68rem;color:#6b7684;font-weight:600;letter-spacing:0.05em;text-transform:uppercase">Shooting</th>
  <th colspan="5" style="text-align:center;border-bottom:1px solid #c9d1db;border-left:1px solid #c9d1db;font-size:0.68rem;color:#6b7684;font-weight:600;letter-spacing:0.05em;text-transform:uppercase">Ball Handling</th>
  <th colspan="4" style="text-align:center;border-bottom:1px solid #c9d1db;border-left:1px solid #c9d1db;font-size:0.68rem;color:#6b7684;font-weight:600;letter-spacing:0.05em;text-transform:uppercase">Play Style</th>
</tr>
<tr>
  <th data-col="ts_pct" data-type="num" data-table="advo" style="cursor:pointer;border-left:1px solid #c9d1db" onclick="doAdvOffSort('ts_pct','num')">TS%</th>
  <th data-col="twop" data-type="num" data-table="advo" style="cursor:pointer" onclick="doAdvOffSort('twop','num')">2P%</th>
  <th data-col="tpp" data-type="num" data-table="advo" style="cursor:pointer" onclick="doAdvOffSort('tpp','num')">3P%</th>
  <th data-col="ftp" data-type="num" data-table="advo" style="cursor:pointer" onclick="doAdvOffSort('ftp','num')">FT%</th>
  <th data-col="ast_pct" data-type="num" data-table="advo" style="cursor:pointer;border-left:1px solid #c9d1db" onclick="doAdvOffSort('ast_pct','num')">AST%</th>
  <th data-col="ast_ratio" data-type="num" data-table="advo" style="cursor:pointer" onclick="doAdvOffSort('ast_ratio','num')">AST Ratio</th>
  <th data-col="tov_pct" data-type="num" data-table="advo" style="cursor:pointer" onclick="doAdvOffSort('tov_pct','num')">TOV%</th>
  <th data-col="ast_tov" data-type="num" data-table="advo" style="cursor:pointer" onclick="doAdvOffSort('ast_tov','num')">AST/TOV</th>
  <th data-col="nst_pct" data-type="num" data-table="advo" style="cursor:pointer" onclick="doAdvOffSort('nst_pct','num')" title="Non-Steal Turnover %: (TO − Opp STL) / Possessions">NST%</th>
  <th data-col="oreb_pct" data-type="num" data-table="advo" style="cursor:pointer;border-left:1px solid #c9d1db" onclick="doAdvOffSort('oreb_pct','num')">ORB%</th>
  <th data-col="ft_rate" data-type="num" data-table="advo" style="cursor:pointer" onclick="doAdvOffSort('ft_rate','num')">FTA Rate</th>
  <th data-col="tpa_pct" data-type="num" data-table="advo" style="cursor:pointer" onclick="doAdvOffSort('tpa_pct','num')">3PAr</th>
  <th data-col="tempo" data-type="num" data-table="advo" style="cursor:pointer" onclick="doAdvOffSort('tempo','num')">Pace</th>
</tr>
</thead>
<tbody id="team-adv-offense-tbody"></tbody>
</table>
</div>
</div>

<div id="team-adv-defense-view" style="display:none;">
<div class="table-wrap">
<table id="team-adv-defense-leaderboard">
<thead>
<tr>
  <th rowspan="2" data-col="rank" data-type="num" data-table="advd" style="cursor:pointer;vertical-align:bottom" onclick="doAdvDefSort('rank','num')">#</th>
  <th rowspan="2" data-col="team" data-type="str" data-table="advd" style="cursor:pointer;vertical-align:bottom;text-align:left" onclick="doAdvDefSort('team','str')">Team</th>
  <th rowspan="2" data-col="gp" data-type="num" data-table="advd" style="cursor:pointer;vertical-align:bottom" onclick="doAdvDefSort('gp','num')">GP</th>
  <th rowspan="2" data-col="drtg" data-type="num" data-table="advd" style="cursor:pointer;vertical-align:bottom" onclick="doAdvDefSort('drtg','num')">DRTg</th>
  <th colspan="4" style="text-align:center;border-bottom:1px solid #c9d1db;border-left:1px solid #c9d1db;font-size:0.68rem;color:#6b7684;font-weight:600;letter-spacing:0.05em;text-transform:uppercase">Shooting Allowed</th>
  <th colspan="5" style="text-align:center;border-bottom:1px solid #c9d1db;border-left:1px solid #c9d1db;font-size:0.68rem;color:#6b7684;font-weight:600;letter-spacing:0.05em;text-transform:uppercase">Disruption</th>
  <th colspan="4" style="text-align:center;border-bottom:1px solid #c9d1db;border-left:1px solid #c9d1db;font-size:0.68rem;color:#6b7684;font-weight:600;letter-spacing:0.05em;text-transform:uppercase">Play Style</th>
</tr>
<tr>
  <th data-col="opp_ts_pct" data-type="num" data-table="advd" style="cursor:pointer;border-left:1px solid #c9d1db" onclick="doAdvDefSort('opp_ts_pct','num')">Opp TS%</th>
  <th data-col="opp_twop" data-type="num" data-table="advd" style="cursor:pointer" onclick="doAdvDefSort('opp_twop','num')">Opp 2P%</th>
  <th data-col="opp_tpp" data-type="num" data-table="advd" style="cursor:pointer" onclick="doAdvDefSort('opp_tpp','num')">Opp 3P%</th>
  <th data-col="opp_ftp" data-type="num" data-table="advd" style="cursor:pointer" onclick="doAdvDefSort('opp_ftp','num')">Opp FT%</th>
  <th data-col="opp_ast_pct" data-type="num" data-table="advd" style="cursor:pointer;border-left:1px solid #c9d1db" onclick="doAdvDefSort('opp_ast_pct','num')">Opp AST%</th>
  <th data-col="opp_tov_pct" data-type="num" data-table="advd" style="cursor:pointer" onclick="doAdvDefSort('opp_tov_pct','num')">Opp TOV%</th>
  <th data-col="stl_pct" data-type="num" data-table="advd" style="cursor:pointer" onclick="doAdvDefSort('stl_pct','num')">STL%</th>
  <th data-col="blk_pct" data-type="num" data-table="advd" style="cursor:pointer" onclick="doAdvDefSort('blk_pct','num')">BLK%</th>
  <th data-col="hkm_pct" data-type="num" data-table="advd" style="cursor:pointer" onclick="doAdvDefSort('hkm_pct','num')">HKM%</th>
  <th data-col="dreb_pct" data-type="num" data-table="advd" style="cursor:pointer;border-left:1px solid #c9d1db" onclick="doAdvDefSort('dreb_pct','num')">DRB%</th>
  <th data-col="opp_ft_rate" data-type="num" data-table="advd" style="cursor:pointer" onclick="doAdvDefSort('opp_ft_rate','num')">Opp FTA Rate</th>
  <th data-col="opp_tpa_pct" data-type="num" data-table="advd" style="cursor:pointer" onclick="doAdvDefSort('opp_tpa_pct','num')">Opp 3PAr</th>
  <th data-col="pf_eff" data-type="num" data-table="advd" style="cursor:pointer" onclick="doAdvDefSort('pf_eff','num')">PF Eff</th>
</tr>
</thead>
<tbody id="team-adv-defense-tbody"></tbody>
</table>
</div>
</div>

<div id="universe-view" style="display:none;">
  <div class="universe-container">
    <div class="universe-chart-area">
      <div class="universe-axis-labels">
        <span>Defense-dependent</span>
        <span>Offense-dependent</span>
      </div>
      <svg id="universe-svg" viewBox="0 0 750 700" preserveAspectRatio="xMidYMid meet"></svg>
    </div>
    <div class="universe-sidebar">
      <div class="uni-stat-col" id="uni-stat-col"></div>
      <div class="uni-conf-col" id="uni-conf-col"></div>
    </div>
  </div>
</div>

<div id="team-detail-view" style="display:none;">
  <div id="team-detail-content"></div>
</div>

<div id="gameplan-view" style="display:none;">
  <span class="td-back" onclick="closeGamePlan()">← Back to Team</span>
  <div id="gameplan-content" style="margin-top:12px"></div>
</div>

<div id="minmatrix-view" style="display:none;">
  <span class="td-back" onclick="closeMinutesMatrix()">← Back to Team</span>
  <div id="minmatrix-content" style="margin-top:12px"></div>
</div>

<div id="teamstats-view" style="display:none;">
  <span class="td-back" onclick="closeTeamStats()">← Back to Team</span>
  <div id="teamstats-content" style="margin-top:12px"></div>
</div>

<div id="lineups-view" style="display:none;">
  <span class="td-back" onclick="closeLineups()">← Back to Team</span>
  <div id="lineups-content" style="margin-top:12px"></div>
</div>

<div id="keys-view" style="display:none;">
  <div id="keys-subtoggle" style="margin-top:12px"></div>
  <div id="keys-content"></div>
</div>

<div id="player-view" style="display:none;">
  <span class="td-back" onclick="closePlayerProfile()">← Back</span>
  <div id="player-content" style="margin-top:12px"></div>
</div>

<div id="storylines-view" style="display:none;">
  <div style="padding:16px 0 24px">
    <div class="sl-nav" id="sl-nav"></div>
    <div class="sl-page-title" id="sl-page-title">2026-27 game attribute rankings</div>
    <div class="sl-game-count" id="sl-game-count" style="display:none"></div>
    <div id="sl-tab-dominance" class="sl-tab-content">
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table"><thead><tr>
        <th class="sl-th-r">#</th><th>Date</th><th>Game</th><th>Location</th><th class="sl-th-r" id="sl-th-dominance">Margin</th><th class="sl-th-r">Value</th>
      </tr></thead><tbody id="sl-body-dominance"></tbody></table></div></div>
    </div>
    <div id="sl-tab-upsets" class="sl-tab-content" style="display:none">
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table"><thead><tr>
        <th class="sl-th-r">#</th><th>Date</th><th>Game</th><th>Location</th><th class="sl-th-r">Win Prob</th><th class="sl-th-r">Value</th>
      </tr></thead><tbody id="sl-body-upsets"></tbody></table></div></div>
    </div>
    <div id="sl-tab-tension" class="sl-tab-content" style="display:none">
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table"><thead><tr>
        <th class="sl-th-r">#</th><th>Date</th><th>Game</th><th>Location</th><th class="sl-th-r" id="sl-th-tension">Margin / OT</th><th class="sl-th-r">Value</th>
      </tr></thead><tbody id="sl-body-tension"></tbody></table></div></div>
    </div>
    <div id="sl-tab-busts" class="sl-tab-content" style="display:none">
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table"><thead><tr>
        <th class="sl-th-r">#</th><th>Date</th><th>Game</th><th>Location</th><th class="sl-th-r">Exp. Margin</th><th class="sl-th-r">Value</th>
      </tr></thead><tbody id="sl-body-busts"></tbody></table></div></div>
    </div>
    <div id="sl-tab-excitement" class="sl-tab-content" style="display:none">
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table"><thead><tr>
        <th class="sl-th-r">#</th><th>Date</th><th>Game</th><th>Location</th><th class="sl-th-r">Lead Changes / Ties</th><th class="sl-th-r">Value</th>
      </tr></thead><tbody id="sl-body-excitement"></tbody></table></div></div>
    </div>
    <div id="sl-tab-minwp" class="sl-tab-content" style="display:none">
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table"><thead><tr>
        <th class="sl-th-r">#</th><th>Date</th><th>Game</th><th>Location</th><th class="sl-th-r">Max Deficit</th><th class="sl-th-r">Value</th>
      </tr></thead><tbody id="sl-body-minwp"></tbody></table></div></div>
    </div>
    <div id="sl-tab-maxdef" class="sl-tab-content" style="display:none">
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table"><thead><tr>
        <th class="sl-th-r">#</th><th>Date</th><th>Game</th><th>Location</th><th class="sl-th-r">Min Win Prob</th><th class="sl-th-r">Value</th>
      </tr></thead><tbody id="sl-body-maxdef"></tbody></table></div></div>
    </div>
    <div id="sl-tab-window" class="sl-tab-content" style="display:none">
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table"><thead><tr>
        <th class="sl-th-r">#</th><th>Date</th><th>Game</th><th>Location</th><th class="sl-th-r">Lead / Deficit</th><th class="sl-th-r">Value</th>
      </tr></thead><tbody id="sl-body-window"></tbody></table></div></div>
    </div>
    <div id="sl-tab-records" class="sl-tab-content" style="display:none">
      <div class="rb-controls">
        <select id="rb-team" onchange="rbRender()"></select>
        <select id="rb-period" onchange="rbRender()"></select>
        <div id="rb-groups" class="rb-groups"></div>
      </div>
      <div style="padding:2px 10px 10px;color:#888;font-size:0.75rem;text-align:center">Every box score since 2016-17 (2020-21 not played), games against CCCAA teams only. Season numbers add up the box-score games; per game needs half the team's games (10+ all-time); career = the same name on the same team (20+ games per game). Percentages need attempts (season FG% 150, 3P% / FT% 60, pro-rated; career 250 / 100 / 100). Ties are all listed. This season's entries are highlighted. Box lines that can't be right (a 61-assist game) are left out as typos. Minutes come only from box scores that kept real minutes (many list everyone at 1 minute), so a player's minute totals and minutes per game are over those games (G).</div>
      <div id="rb-new"></div>
      <div id="rb-body" class="rb-body"></div>
    </div>
    <div id="sl-tab-hof" class="sl-tab-content" style="display:none">
      <iframe id="hof-frame" title="Hall of Fame" style="width:100%;height:1400px;border:0;display:block;background:#0d0f14"></iframe>
    </div>
    <div id="sl-tab-runs" class="sl-tab-content" style="display:none">
      <div style="padding:6px 10px 10px;color:#888;font-size:0.75rem;text-align:center">Kill shot = a 10-0 run (one per run). Kill = three straight defensive stops (opponent possessions without a point; counting restarts after each kill and each half). Games with play-by-play only (G). Stop% = share of opponent possessions held scoreless.</div>
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table"><thead><tr>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRuns('rank')">#</th>
        <th style="cursor:pointer" onclick="slSortRuns('team')">Team</th>
        <th style="cursor:pointer" onclick="slSortRuns('conference')">Conference</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRuns('g')">G</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRuns('ks')">Kill Shots</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRuns('ks_pg')">KS/G</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRuns('ks_a')">KS Allowed</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRuns('ks_a_pg')">KSA/G</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRuns('kills')">Kills</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRuns('kills_pg')">Kills/G</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRuns('kills_a')">Kills Allowed</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRuns('kills_a_pg')">KA/G</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRuns('stop_pct')">Stop%</th>
      </tr></thead><tbody id="sl-body-runs"></tbody></table></div></div>
    </div>
    <div id="sl-tab-height" class="sl-tab-content" style="display:none">
      <div style="padding:6px 10px 10px;color:#aaa;font-size:0.75rem;text-align:center">Average roster height from stored 2025-26 roster-height data. Ranked by average inches.</div>
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table" id="height-table"><thead><tr>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortHeight('rank')">#</th>
        <th style="cursor:pointer" onclick="slSortHeight('team')">School</th>
        <th style="cursor:pointer" onclick="slSortHeight('conference')">Conference</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortHeight('avg_inches')">Avg Inches</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortHeight('avg_height')">Avg Height</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortHeight('avg_guard_inches')">Guard Inches</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortHeight('avg_guard_height')">Guard Height</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortHeight('avg_forward_inches')">Forward Inches</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortHeight('avg_forward_height')">Forward Height</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortHeight('guard_scoring_pct')">Guard Scoring %</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortHeight('forward_scoring_pct')">Forward Scoring %</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortHeight('players')">Players</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortHeight('range')">Range</th>
      </tr></thead><tbody id="sl-body-height"></tbody></table></div></div>
    </div>

    <div id="sl-tab-wab" class="sl-tab-content" style="display:none">
      <div class="sl-wab-filter" style="display:flex;align-items:center;justify-content:center;gap:8px;padding:10px 0 14px">
        <span style="font-size:13px;color:#555;font-weight:600">Region:</span>
        <button class="sl-wab-btn active" onclick="slWabFilter('North')">North</button>
        <button class="sl-wab-btn" onclick="slWabFilter('South')">South</button>
      </div>
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table"><thead><tr>
        <th class="sl-th-r">#</th><th>Team</th><th>Conference</th><th class="sl-th-r">NET</th><th class="sl-th-r">Games</th><th>WAB</th>
      </tr></thead><tbody id="sl-body-wab"></tbody></table></div></div>
    </div>
    <div id="sl-tab-rate" class="sl-tab-content" style="display:none">
      <div class="sl-wab-filter" style="display:flex;align-items:center;justify-content:center;gap:8px;padding:10px 0 14px">
        <span style="font-size:13px;color:#555;font-weight:600">Season:</span>
        <button class="sl-wab-btn" id="sl-rate-btn-17" onclick="slRateSeasonFilter('1617')">2016-17</button>
        <button class="sl-wab-btn" id="sl-rate-btn-18" onclick="slRateSeasonFilter('1718')">2017-18</button>
        <button class="sl-wab-btn" id="sl-rate-btn-19" onclick="slRateSeasonFilter('1819')">2018-19</button>
        <button class="sl-wab-btn" id="sl-rate-btn-20" onclick="slRateSeasonFilter('1920')">2019-20</button>
        <button class="sl-wab-btn" id="sl-rate-btn-22" onclick="slRateSeasonFilter('2122')">2021-22</button>
        <button class="sl-wab-btn" id="sl-rate-btn-23" onclick="slRateSeasonFilter('2223')">2022-23</button>
        <button class="sl-wab-btn" id="sl-rate-btn-24" onclick="slRateSeasonFilter('2324')">2023-24</button>
        <button class="sl-wab-btn" id="sl-rate-btn-25" onclick="slRateSeasonFilter('2425')">2024-25</button>
        <button class="sl-wab-btn" id="sl-rate-btn-26" onclick="slRateSeasonFilter('2526')">2025-26</button>
        <button class="sl-wab-btn active" id="sl-rate-btn-27" onclick="slRateSeasonFilter('2627')">2026-27</button>
      </div>
      <div id="rate-badge-legend" style="text-align:center;font-size:12px;color:#555;padding:0 0 10px"></div>
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table" id="rate-table"><thead><tr>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('rank_rel')" title="Relative Ranking: predicted head to head (both teams\u2019 tilts) to beat every team below and lose to every team above, among similarly ranked teams.">Rk</th>
        <th style="cursor:pointer" onclick="slSortRate('team')">Team</th>
        <th style="cursor:pointer" onclick="slSortRate('conference')">Conference</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('o_rate')" title="Points per 100 possessions better than average on offense, as the offense would play against similarly ranked teams (its opponent and pace tilts in). Higher is better.">O-Rate</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('d_rate')" title="Points per 100 possessions better than average on defense, as the defense would play against similarly ranked teams. Higher is better.">D-Rate</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('rel_rating')" title="O-Rate + D-Rate: points per 100 possessions better than an average team, as the team would play against similarly ranked teams.">Net</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('change')" title="Net rating change over the last 30 days (current season).">Change</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('opp_adjust')" title="Red (right): plays better than expected against strong opponents and worse against weak ones (plays up / down to competition). Blue (left): handles weaker teams, less so the best. Neither is better.">Opp Tilt</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('pace_adjust')" title="Orange (right): better than expected in faster games than usual. Blue (left): better in slower games.">Pace Tilt</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('ks_pg')" title="Kill shots per game: 10-0 runs (play-by-play, current season).">KS/G</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('ksa_pg')" title="Kill shots allowed per game.">KSA/G</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('ksm_pg')" title="Kill shots minus kill shots allowed, per game.">KS Mrg/G</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('ks')" title="Total kill shots.">KS</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('ksa')" title="Total kill shots allowed.">KSA</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('tempo')" title="Possessions a game against an average-paced opponent.">True Tempo</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('rank_off')" title="Rank in O-Rate.">Off Rk</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('rank_def')" title="Rank in D-Rate.">Def Rk</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('rank_tempo')" title="Rank in True Tempo (fastest first).">Tempo Rk</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('rank_resume')" title="Rank in Wins Above Bubble: the season resume, every team equal at the start.">Resume Rk</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRate('rank_home')" title="Rank in how much better the team plays at home than on the road, against expectation (2+ home and 2+ away games).">Home Rk</th>
      </tr></thead><tbody id="sl-body-rate"></tbody></table></div></div>
    </div>
    <div id="sl-tab-tiers" class="sl-tab-content" style="display:none">
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table" id="tiers-table"><thead><tr>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortTiers('rank')">Rk</th>
        <th style="cursor:pointer" onclick="slSortTiers('team')">School</th>
        <th style="cursor:pointer" onclick="slSortTiers('conference')">Conference</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortTiers('record')" title="Overall record">Record</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortTiers('tier_a_rec')" title="Record vs location-adjusted top-15 opponents (Tier A)">vs Tier A</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortTiers('tier_b_rec')" title="Record vs location-adjusted top-16 to top-30 opponents (Tier B)">vs Tier B</th>
        <th class="sl-th-r" style="cursor:pointer;background:#555" onclick="slSortTiers('combined_pct')" title="Combined win% vs all Tier A and Tier B opponents (default sort)">A+B W%</th>
      </tr></thead><tbody id="sl-body-tiers"></tbody></table></div></div>
    </div>
    <div id="sl-tab-quads" class="sl-tab-content" style="display:none">
      <div id="quad-tip"></div>
      <div style="padding:6px 10px 4px;color:#aaa;font-size:0.75rem">Quadrant thresholds scaled from NCAA (353 teams) to ~100 CCC teams. Q1A = elite (top ~4% H / 7% N / 11% A). Q1 = top-tier (top ~9% H / 14% N / 21% A). Q2 = strong. Q3 = adequate. Q4 = lower-tier. Sorted by Q1A wins by default.</div>
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table" id="quads-table"><thead><tr>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortQuads('rank')">Rk</th>
        <th style="cursor:pointer" onclick="slSortQuads('team')">School</th>
        <th style="cursor:pointer" onclick="slSortQuads('conference')">Conference</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortQuads('record')" title="Overall record">Record</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortQuads('sos')" title="Strength of Schedule (RPI-based, higher = tougher schedule)">SOS</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortQuads('q1a')" title="Q1A — Elite opponents: Home top 4%, Neutral top 7%, Away top 11% (scaled from NCAA Q1A 15/25/40 of 353)">Q1A</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortQuads('q1')" title="Q1 — All Q1-or-better opponents (includes Q1A): Home top 9%, Neutral top 14%, Away top 21%">Q1</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortQuads('q2')" title="Q2 — Strong opponents: Home top 21%, Neutral top 28%, Away top 38% (scaled from NCAA Q2 75/100/135 of 353)">Q2</th>
        <th class="sl-th-r" style="cursor:pointer;background:#2a3a5c" onclick="slSortQuads('q12')" title="Q1+Q2 combined record — all Q1A+Q1+Q2 opponents combined">Q1+Q2</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortQuads('q3')" title="Q3 — Adequate opponents: Home top 45%, Neutral top 57%, Away top 68% (scaled from NCAA Q3 160/200/240 of 353)">Q3</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortQuads('q4')" title="Q4 — Lower-tier opponents: remaining teams">Q4</th>
      </tr></thead><tbody id="sl-body-quads"></tbody></table></div></div>
    </div>
    <div id="sl-tab-trank" class="sl-tab-content" style="display:none">
      <div style="display:flex;gap:6px;align-items:center;justify-content:center;margin:0 0 8px;font-size:0.85rem;color:var(--ink-2)">Four factors:
        <button id="trank-ff-adj" onclick="slTrankSetFF('adj')" title="Opponent-adjusted, like AdjO/AdjD: each game moved by how the opponent does on that factor">Opp-adjusted</button>
        <button id="trank-ff-raw" onclick="slTrankSetFF('raw')" title="Season totals as played">Raw</button></div>
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table" id="trank-table"><thead>
        <tr id="trank-avg-row" style="background:#eef2f7;color:#6b7684;font-size:0.72rem;font-style:italic">
          <td colspan="4" style="text-align:right;padding:2px 6px;color:#666">Lg Avg &rarr;</td>
          <td class="sl-th-r" id="trank-avg-adjoe" style="padding:2px 6px"></td>
          <td class="sl-th-r" id="trank-avg-adjde" style="padding:2px 6px"></td>
          <td class="sl-th-r" id="trank-avg-barthag" style="padding:2px 6px"></td>
          <td class="sl-th-r" id="trank-avg-efg" style="padding:2px 6px"></td>
          <td class="sl-th-r" id="trank-avg-tov" style="padding:2px 6px"></td>
          <td class="sl-th-r" id="trank-avg-or" style="padding:2px 6px"></td>
          <td class="sl-th-r" id="trank-avg-ftr" style="padding:2px 6px"></td>
          <td class="sl-th-r" id="trank-avg-defg" style="padding:2px 6px"></td>
          <td class="sl-th-r" id="trank-avg-dtov" style="padding:2px 6px"></td>
          <td class="sl-th-r" id="trank-avg-dor" style="padding:2px 6px"></td>
          <td class="sl-th-r" id="trank-avg-dftr" style="padding:2px 6px"></td>
        </tr>
        <tr>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortTrank('rank')">T-Rk</th>
          <th style="cursor:pointer" onclick="slSortTrank('team')">School</th>
          <th style="cursor:pointer" onclick="slSortTrank('conference')">Conference</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortTrank('record')" title="Overall record">Record</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortTrank('ortg')" title="Adjusted Offensive Efficiency (points per 100 possessions, opponent-adjusted)">AdjO</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortTrank('drtg')" title="Adjusted Defensive Efficiency (points per 100 possessions, opponent-adjusted; lower is better)">AdjD</th>
          <th class="sl-th-r" style="cursor:pointer;background:#555" onclick="slSortTrank('barthag')" title="Pythagorean win probability vs average team — AdjOE^11.5 / (AdjOE^11.5 + AdjDE^11.5) — higher is better">Barthag</th>
          <th class="sl-th-r" style="cursor:pointer;border-left:2px solid #444" onclick="slSortTrank('efg_pct')" title="Effective Field Goal % — (FGM + 0.5×3PM) / FGA">eFG%</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortTrank('tov_pct')" title="Turnover rate — turnovers per 100 possessions (lower is better)">TO%</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortTrank('oreb_pct')" title="Offensive rebound rate">OR%</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortTrank('ft_rate')" title="Free throw rate — FTA / FGA">FTR</th>
          <th class="sl-th-r" style="cursor:pointer;border-left:2px solid #444" onclick="slSortTrank('opp_efg_pct')" title="Opponent Effective Field Goal % (lower is better)">D-eFG%</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortTrank('opp_tov_pct')" title="Opponent Turnover rate — forced turnovers per 100 possessions (higher is better)">D-TO%</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortTrank('dreb_pct')" title="Defensive rebound rate (higher = fewer opp offensive boards)">DR%</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortTrank('opp_ft_rate')" title="Opponent Free throw rate — opp FTA / FGA (lower is better)">D-FTR</th>
        </tr>
      </thead><tbody id="sl-body-trank"></tbody></table></div></div>
    </div>
    <div id="sl-tab-trends" class="sl-tab-content" style="display:none">
      <div class="trends-controls">
        <div class="trends-ctl-group">
          <label>Team</label>
          <select class="trends-team-sel" id="trends-team-sel" onchange="slTrendsSetTeam(this.value)">
            <option value="__league__">League Average</option>
          </select>
        </div>
        <div class="trends-ctl-group">
          <label>Season</label>
          <select class="trends-team-sel" id="trends-year-sel" onchange="slTrendsSetYear(this.value)">
            <option value="all">All Seasons</option>
            <option value="2627">2026-27</option>
            <option value="2526">2025-26</option>
            <option value="2425">2024-25</option>
            <option value="2324">2023-24</option>
            <option value="2223">2022-23</option>
            <option value="2122">2021-22</option>
            <option value="1920">2019-20</option>
          </select>
        </div>
        <div class="trends-ctl-group">
          <label>Month</label>
          <button class="trends-month-btn active" onclick="slTrendsSetMonth('all')">All</button>
          <button class="trends-month-btn" onclick="slTrendsSetMonth('Nov')">Nov</button>
          <button class="trends-month-btn" onclick="slTrendsSetMonth('Dec')">Dec</button>
          <button class="trends-month-btn" onclick="slTrendsSetMonth('Jan')">Jan</button>
          <button class="trends-month-btn" onclick="slTrendsSetMonth('Feb')">Feb</button>
          <button class="trends-month-btn" onclick="slTrendsSetMonth('Mar')">Mar</button>
        </div>
      </div>
      <div id="trends-team-card" class="trends-team-card" style="display:none"></div>
      <div class="trends-table-outer" id="trends-table-wrap"></div>
      <div id="trends-tooltip"></div>
    </div>
  </div>

    <div id="sl-tab-rpi" class="sl-tab-content" style="display:none">
      <div class="sl-wab-filter" style="display:flex;align-items:center;justify-content:center;gap:8px;padding:10px 0 14px">
        <span style="font-size:13px;color:#555;font-weight:600">Season:</span>
        <button class="sl-wab-btn" id="sl-rpi-btn-17" onclick="slRpiSeasonFilter('1617')">2016-17</button>
        <button class="sl-wab-btn" id="sl-rpi-btn-18" onclick="slRpiSeasonFilter('1718')">2017-18</button>
        <button class="sl-wab-btn" id="sl-rpi-btn-19" onclick="slRpiSeasonFilter('1819')">2018-19</button>
        <button class="sl-wab-btn" id="sl-rpi-btn-20" onclick="slRpiSeasonFilter('1920')">2019-20</button>
        <button class="sl-wab-btn" id="sl-rpi-btn-22" onclick="slRpiSeasonFilter('2122')">2021-22</button>
        <button class="sl-wab-btn" id="sl-rpi-btn-23" onclick="slRpiSeasonFilter('2223')">2022-23</button>
        <button class="sl-wab-btn" id="sl-rpi-btn-24" onclick="slRpiSeasonFilter('2324')">2023-24</button>
        <button class="sl-wab-btn" id="sl-rpi-btn-25" onclick="slRpiSeasonFilter('2425')">2024-25</button>
        <button class="sl-wab-btn" id="sl-rpi-btn-26" onclick="slRpiSeasonFilter('2526')">2025-26</button>
        <button class="sl-wab-btn active" id="sl-rpi-btn-27" onclick="slRpiSeasonFilter('2627')">2026-27</button>
      </div>
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table" id="rpi-table"><thead><tr>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRpi('rank')">#</th>
        <th style="cursor:pointer" onclick="slSortRpi('team')">School</th>
        <th style="cursor:pointer" onclick="slSortRpi('conference')">Conference</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRpi('record')" title="Overall record">Record</th>
        <th class="sl-th-r" style="cursor:pointer" onclick="slSortRpi('nc_record')" title="Non-conference record">NC Record</th>
        <th class="sl-th-r" id="rpi-th-rpi" style="cursor:pointer;background:#3a5db5;color:#fff" onclick="slSortRpi('rpi')" title="Rating Percentage Index: 0.25×WP + 0.50×OWP + 0.25×OOWP (all games)">Overall RPI ▼</th>
        <th class="sl-th-r" id="rpi-th-nc_rpi" style="cursor:pointer" onclick="slSortRpi('nc_rpi')" title="Non-Conference RPI: same formula restricted to non-conference games only">NC RPI</th>
      </tr></thead><tbody id="sl-body-rpi"></tbody></table></div></div>
    </div>
    <div id="sl-tab-conf" class="sl-tab-content" style="display:none">
      <div class="sl-wab-filter" style="display:flex;align-items:center;justify-content:center;gap:8px;padding:10px 0 14px">
        <span style="font-size:13px;color:#555;font-weight:600">Data scope:</span>
        <select id="conf-scope" onchange="slRenderConf()" style="font-size:13px;padding:5px 10px;border-radius:4px;border:1px solid #ced4da;background:#fff;color:#1c2733;cursor:pointer">
          <option value="nonconf" selected>Non-Conference</option>
          <option value="conf">Conference</option>
          <option value="full">Full Season</option>
        </select>
        <span style="font-size:12px;color:#888">(season set by the year selector above)</span>
      </div>
      <div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table" id="conf-table"><thead>
        <tr>
          <th rowspan="2" style="vertical-align:bottom;cursor:pointer" onclick="slSortConf('conf')">Conference</th>
          <th class="sl-th-r" rowspan="2" style="vertical-align:bottom;cursor:pointer" onclick="slSortConf('w')">W-L</th>
          <th class="sl-th-r" rowspan="2" style="vertical-align:bottom;cursor:pointer" onclick="slSortConf('win_pct')">Win%</th>
          <th class="sl-th-r" rowspan="2" style="vertical-align:bottom;background:#2a3a5c;cursor:pointer" onclick="slSortConf('net')" title="Net Rating: ORtg − DRtg (points per 100 possessions)">Net</th>
          <th class="sl-th-r" rowspan="2" style="vertical-align:bottom;background:#2a3a5c;border-left:2px solid #555;cursor:pointer" onclick="slSortConf('top3')" title="Top-team strength: the average net rating of the conference's three best teams right now (the teams' current ratings, whichever three they are)">Top 3</th>
          <th class="sl-th-r" rowspan="2" style="vertical-align:bottom;background:#2a3a5c;cursor:pointer" onclick="slSortConf('avg_net')" title="Average net rating of every team in the conference (the teams' current ratings)">Avg Net</th>
          <th class="sl-th-r" colspan="5" style="background:#1e3a5f;border-left:2px solid #555" title="Offensive Four Factors (this conference's teams)">Team Four Factors</th>
          <th class="sl-th-r" colspan="5" style="background:#5f1e1e;border-left:2px solid #555" title="Defensive Four Factors (what this conference's teams allowed)">Opponent Four Factors</th>
        </tr>
        <tr>
          <th class="sl-th-r" style="border-left:2px solid #555;cursor:pointer" onclick="slSortConf('ortg')" title="Offensive Rating: points scored per 100 possessions">ORtg</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortConf('efg')" title="Effective FG%">eFG%</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortConf('orb')" title="Offensive Rebound %">ORB%</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortConf('tov')" title="Turnover %">TOV%</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortConf('ftr')" title="Free Throw Attempt Rate: FTA / FGA">FTr</th>
          <th class="sl-th-r" style="border-left:2px solid #555;cursor:pointer" onclick="slSortConf('drtg')" title="Defensive Rating: points allowed per 100 possessions">DRtg</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortConf('d_efg')" title="Opponent Effective FG%">eFG%</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortConf('d_orb')" title="Opponent Offensive Rebound %">ORB%</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortConf('d_tov')" title="Opponent Turnover % (forced)">TOV%</th>
          <th class="sl-th-r" style="cursor:pointer" onclick="slSortConf('d_ftr')" title="Opponent Free Throw Attempt Rate">FTr</th>
        </tr>
      </thead><tbody id="sl-body-conf"></tbody></table></div></div>
    </div>
</div>

<div id="fanmatch-view" style="display:none;padding:16px 0 24px">
  <div class="sl-cal-nav">
    <button class="sl-cal-btn" id="sl-cal-prev" onclick="slCalStep(-1)">&#8592;</button>
    <div class="sl-cal-center">
      <span class="sl-cal-date" id="sl-cal-date-label"></span>
      <a href="#" id="sl-arch-link" onclick="slArchToggle();return false" style="font-size:0.78rem;color:#0d47a1;text-decoration:none;font-weight:600;margin-left:6px">(Ratings archive)</a>
      <span class="sl-cal-count" id="sl-cal-count"></span>
    </div>
    <button class="sl-cal-btn" id="sl-cal-next" onclick="slCalStep(1)">&#8594;</button>
    <input type="date" id="sl-date-input" onchange="slCalJump()" title="Jump to date" style="margin-left:12px">
  </div>
  <div id="sl-archive" style="display:none"></div>
  <div class="sl-table-outer" id="sl-fm-table"><div class="sl-table-wrap"><table class="sl-table"><thead><tr>
    <th class="sl-th-r">#</th><th>Date</th><th>Game</th><th>Box</th><th>Location</th><th class="sl-th-r">Win Prob</th><th class="sl-th-r" style="cursor:pointer" onclick="slFmSortBy('fanmatch')">FanMatch</th><th class="sl-th-r" style="cursor:pointer" onclick="slFmSortBy('upset')" title="Upset score: reward for win probability gap (#: rank on the Upsets tab)">Upset</th><th class="sl-th-r" style="cursor:pointer" onclick="slFmSortBy('dom')" title="Dominance, as on the Dominance tab (#: its rank there)">Dom.</th><th class="sl-th-r" style="cursor:pointer" onclick="slFmSortBy('tension')" title="Tension, as on the Tension tab (#: its rank there)">Tension</th>
  </tr></thead><tbody id="sl-body-fanmatch"></tbody></table></div></div>
  <div id="sl-lotn"></div>
</div>

<div id="boxscore-modal" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,0.7);z-index:2000;overflow-y:auto" onclick="if(event.target===this)closeBoxScore()">
  <style>
    .bx-card {{ max-width:1180px;margin:28px auto;background:#fff;border-radius:8px;padding:16px 20px 20px;box-shadow:0 8px 40px rgba(0,0,0,0.5); }}
    .bx-title {{ text-align:center;font-size:1.35rem;font-weight:800;color:#1a3e8f;margin:2px 0 0; }}
    .bx-date {{ text-align:center;font-size:0.95rem;font-weight:700;color:#1a3e8f;margin-bottom:8px; }}
    .bx-label {{ text-align:center;font-size:0.8rem;font-weight:700;color:#000;margin-bottom:10px; }}
    .bx-table-wrap {{ overflow-x:auto;margin-bottom:14px; }}
    .bx-table {{ width:100%;border-collapse:collapse;font-size:0.74rem;white-space:nowrap;color:#000; }}
    .bx-table th {{ background:#7da7d9;color:#000;padding:4px 6px;text-align:right;border-bottom:1px solid #5588bb;font-size:0.7rem; }}
    .bx-table th.bx-l, .bx-table td.bx-l {{ text-align:left; }}
    .bx-table td {{ padding:3px 6px;text-align:right;border-bottom:1px solid #d8e2f0; }}
    /* Neutralize the page-wide odd/even row striping inside the box score */
    .bx-table tbody tr:nth-child(odd) td, .bx-table tbody tr:nth-child(even) td {{ background:#fff; }}
    .bx-table tbody tr:nth-child(odd):hover td, .bx-table tbody tr:nth-child(even):hover td {{ background:#eaf1fb; }}
  .bdg-row {{ white-space: nowrap; margin-left: 2px; }}
  .bdg-e {{ font-size: 0.85em; cursor: help; margin-left: 1px; }}
  .bdg-hex {{ display: inline-flex; width: 30px; height: 34px; clip-path: polygon(50% 0, 100% 25%, 100% 75%, 50% 100%, 0 75%, 0 25%); align-items: center; justify-content: center; cursor: help; vertical-align: middle; }}
  .bdg-hex.big {{ width: 40px; height: 46px; }}
  .bdg-hex.gold {{ background: linear-gradient(160deg, #f5d77a, #b8860b); }}
  .bdg-hex.silver {{ background: linear-gradient(160deg, #eef1f5, #8a95a3); }}
  .bdg-hex.bronze {{ background: linear-gradient(160deg, #f0b47c, #8c5a2b); }}
  .bdg-hex.hof {{ background: linear-gradient(160deg, #ffe08a, #b04cff 55%, #3b0f6b); }}
  .bdg-hex.hof > span {{ background: #2a0f45; }}
  .bdg-hex > span {{ display: flex; width: 80%; height: 80%; clip-path: polygon(50% 0, 100% 25%, 100% 75%, 50% 100%, 0 75%, 0 25%); background: #1f2a3a; align-items: center; justify-content: center; font-size: 15px; }}
  .bdg-hex.big > span {{ font-size: 19px; }}
  .bdg-pp {{ display: flex; flex-wrap: wrap; gap: 10px 16px; justify-content: center; align-items: center; margin-top: 10px; }}
  .bdg-item {{ display: inline-flex; align-items: center; gap: 6px; color: #e7ecf2; font-size: 0.85rem; font-weight: 600; }}
  .bdg-help {{ color: #8fb8ff; font-size: 0.78rem; }}
  #bdg-guide {{ position: fixed; inset: 0; background: rgba(0,0,0,0.55); z-index: 3000; display: flex; justify-content: center; align-items: flex-start; overflow-y: auto; padding: 30px 12px; }}
  .bdg-guide-box {{ background: #fff; color: #1a1f2e; max-width: 640px; width: 100%; border-radius: 10px; padding: 20px 22px; position: relative; }}
  .bdg-guide-box h2 {{ margin: 0 0 8px; }} .bdg-guide-box h3 {{ margin: 18px 0 6px; border-bottom: 1px solid #e5e7eb; padding-bottom: 4px; }}
  .bdg-note {{ color: #555; font-size: 0.85rem; }}
  .bdg-g-row {{ display: flex; gap: 14px; align-items: center; padding: 8px 0; border-bottom: 1px solid #f0f0f0; font-size: 0.88rem; }}
  .bdg-g-icons {{ display: flex; gap: 5px; align-items: center; min-width: 225px; flex-shrink: 0; }} .bdg-g-e {{ font-size: 18px; margin-left: 6px; }}
  .bdg-tiers {{ font-size: 0.8rem; color: #555; }} .bdg-tiers .g {{ color: #9a7410; font-weight: 700; }} .bdg-tiers .s {{ color: #5b6573; font-weight: 700; }} .bdg-tiers .b {{ color: #8c5a2b; font-weight: 700; }} .bdg-tiers .h {{ color: #7a2fc0; font-weight: 700; }}
  .bdg-x {{ position: absolute; right: 12px; top: 8px; border: none; background: none; font-size: 26px; cursor: pointer; }}
    .bx-table tbody tr.bx-low td {{ background:#d6d6d6; color:#666; }}
    .bx-table tr.bx-bench-sep td {{ border-top:3px solid #1a3e8f; }}
    .bx-table .bx-team-hdr {{ background:#1a3e8f;color:#fff;text-align:center;font-weight:800;padding:5px;font-size:0.8rem; }}
    .bx-table tfoot td {{ font-weight:700;border-top:2px solid #5588bb;background:#e6eef8; }}
    .bx-poss {{ text-align:center;font-size:0.8rem;color:#000;font-weight:600;margin-top:2px; }}
    .bx-close {{ background:none;border:1px solid #999;border-radius:4px;cursor:pointer;font-size:0.85rem;padding:4px 10px;color:#333; }}
    .bx-close:hover {{ border-color:#1a3e8f;color:#1a3e8f; }}
  </style>
  <div class="bx-card">
    <div style="display:flex;justify-content:flex-end"><button class="bx-close" onclick="closeBoxScore()">&#x2715; Close</button></div>
    <div class="bx-title" id="bx-title"></div>
    <div class="bx-date" id="bx-date"></div>
    <div class="bx-label">Advanced Stats Box Score</div>
    <div id="bx-content"></div>
    <div class="bx-poss" id="bx-poss"></div>
  </div>
</div>

{_jtag('DAILY_RANKS', daily_ranks_json)}
{_jtag('RATINGS_ARCHIVE', ratings_archive_json)}
{_jtag('MOORPARK_LINEUPS', moorpark_lineups_json)}
{_jtag('TEAM_KEYS', team_keys_json)}
{_jtag('STORYLINES', storylines_json)}
{_jtag('CONF_DATA', conf_players_json)}
{_jtag('LAST5_TEAM_DATA', last5_teams_json)}
{_jtag('LAST10_TEAM_DATA', last10_teams_json)}
{_jtag('PLAYOFF_TEAM_DATA', playoff_teams_json)}
{_jtag('LAST5_DATA', last5_players_json)}
{_jtag('LAST10_DATA', last10_players_json)}
{_jtag('PLAYOFF_DATA', playoff_players_json)}
<script>
// Lazy data: heavy, view-specific datasets live in inert JSON <script> tags
// below and are parsed on first access (JSON.parse with JS-eval fallback), so
// page load skips them. Assigning to the name later replaces the getter.
function __lazyData(name) {{
  let cached, done = false;
  Object.defineProperty(window, name, {{
    configurable: true,
    get() {{
      if (!done) {{
        done = true;
        const el = document.getElementById('data-' + name);
        const txt = el ? el.textContent : 'null';
        let v; try {{ v = JSON.parse(txt); }} catch (e) {{ v = (0, eval)('(' + txt + ')'); }}
        cached = __unpack(v);
        if (el) el.textContent = '';
      }}
      return cached;
    }},
    set(v) {{ Object.defineProperty(window, name, {{ value: v, writable: true, configurable: true }}); }}
  }});
}}
// --- Data decoding & lazy season loading ---
// Datasets are embedded columnar: uniform lists of objects arrive as
// {{"__c": [keys], "__r": [[values], ...]}} and are expanded here.
function __unpack(node) {{
  if (Array.isArray(node)) return node.map(__unpack);
  if (node && typeof node === 'object') {{
    if (node.__c) {{
      const cols = node.__c, out = new Array(node.__r.length);
      for (let r = 0; r < node.__r.length; r++) {{
        const row = node.__r[r], o = {{}};
        for (let i = 0; i < cols.length; i++) o[cols[i]] = __unpack(row[i]);
        out[r] = o;
      }}
      return out;
    }}
    const o = {{}};
    for (const k in node) o[k] = __unpack(node[k]);
    return o;
  }}
  return node;
}}
// Restore per-game fields the generator nulls out when redundant.
function __fixGames(teams) {{
  for (const t of (teams || [])) {{
    for (const g of (t.game_ratings || [])) {{
      if (g.pace == null) g.pace = g.possessions;
      if (g.tempo == null) g.tempo = g.possessions;
      if (g.canonical_opponent == null) g.canonical_opponent = g.opponent;
      if (g.result == null) g.result = (g.team_score || 0) > (g.opponent_score || 0) ? 'W' : 'L';
    }}
  }}
  return teams;
}}
// Conference team game_ratings are an exact subset of the full team's, so
// they ship without them and are rebuilt here.
function __deriveConfGames(confTeams, fullTeams) {{
  const byTeam = {{}};
  for (const t of (fullTeams || [])) byTeam[t.team] = t;
  for (const ct of (confTeams || [])) {{
    const full = byTeam[ct.team];
    ct.game_ratings = full ? (full.game_ratings || []).filter(g => g.is_conference) : [];
  }}
  return confTeams;
}}
const SEASON_SOURCES = {{
  '2526': 'season_data/season_2526.js',
  '2425': 'season_data/season_2425.js',
  '2324': 'season_data/season_2324.js',
  '2223': 'season_data/season_2223.js',
  '2122': 'season_data/season_2122.js',
  '1920': 'season_data/season_1920.js',
  '1819': 'season_data/season_1819.js',
  '1718': 'season_data/season_1718.js',
  '1617': 'season_data/season_1617.js',
}};
const __loadedSeasons = new Set(['2627']);
const __seasonWaiters = {{}};
// Each data file's version (a hash of its contents, stamp_season_versions): its address changes when the file does,
// so a browser that saved the old copy (Safari on the iPad) fetches the new one
const SD_VER = {{}}; // SD_VER
// Seasons a team has no data for (no team that year): hidden from the season links on its team page.
const SEASON_MISSING = {season_missing_json};
function syncSeasonToggle(team) {{
  const bar = document.getElementById('season-toggle');
  if (!bar) return;
  const miss = new Set(team ? (SEASON_MISSING[team] || []) : []);
  const kids = [...bar.children];
  kids.forEach(el => {{
    if (el.tagName === 'BUTTON') {{
      const m = (el.getAttribute('onclick') || '').match(/switchSeason\('(\d+)'\)/);
      el.style.display = m && miss.has(m[1]) ? 'none' : '';
    }}
  }});
  // a separator shows only between two visible links
  kids.forEach((el, i) => {{
    if (el.tagName !== 'SPAN') return;
    const vis = x => x && x.tagName === 'BUTTON' && x.style.display !== 'none';
    const before = kids.slice(0, i).reverse().find(x => x.tagName === 'BUTTON' && x.style.display !== 'none');
    const after = kids.slice(i + 1).find(x => x.tagName === 'BUTTON' && x.style.display !== 'none');
    const nextBtn = kids.slice(i + 1).find(x => x.tagName === 'BUTTON');
    el.style.display = before && after && vis(nextBtn) ? '' : 'none';
  }});
}}
function __sdv(f) {{ const k = f.replace(/^season_data\//, ''); return SD_VER[k] ? '?v=' + SD_VER[k] : ''; }}
function __installSeason(key, payload) {{
  const vals = {{}};
  for (const name in payload) vals[name] = __unpack(payload[name]);
  for (const name in vals) if (name.startsWith('TEAM_DATA')) __fixGames(vals[name]);
  for (const name in vals) if (name.startsWith('CONF_TEAM_DATA')) __deriveConfGames(vals[name], vals[name.replace('CONF_', '')]);
  for (const name in vals) window[name] = vals[name];
  __loadedSeasons.add(key);
}}
function ensureSeason(key, cb) {{
  if (__loadedSeasons.has(key) || !SEASON_SOURCES[key]) {{ cb(); return; }}
  if (__seasonWaiters[key]) {{ __seasonWaiters[key].push(cb); return; }}
  __seasonWaiters[key] = [cb];
  const s = document.createElement('script');
  s.src = SEASON_SOURCES[key] + __sdv(SEASON_SOURCES[key]);
  s.onload = () => {{ const w = __seasonWaiters[key] || []; delete __seasonWaiters[key]; w.forEach(f => f()); }};
  s.onerror = () => {{ delete __seasonWaiters[key]; console.error('Season data file missing: ' + SEASON_SOURCES[key]); }};
  document.head.appendChild(s);
}}
function ensureSeasons(keys, cb) {{
  let left = keys.length;
  if (!left) {{ cb(); return; }}
  keys.forEach(k => ensureSeason(k, () => {{ if (--left === 0) cb(); }}));
}}

// --- Per-game box scores: lazy-loaded per season from season_data/boxes_<key>.js ---
var GAME_BOXES = {{}};
const __loadedBoxes = new Set();
const __boxWaiters = {{}};
function __installBoxes(key, payload) {{
  GAME_BOXES[key] = __unpack(payload);
  __loadedBoxes.add(key);
}}
function ensureBoxes(key, cb) {{
  if (__loadedBoxes.has(key)) {{ cb(); return; }}
  if (__boxWaiters[key]) {{ __boxWaiters[key].push(cb); return; }}
  __boxWaiters[key] = [cb];
  const s = document.createElement('script');
  s.src = 'season_data/boxes_' + key + '.js' + __sdv('season_data/boxes_' + key + '.js');
  s.onload = () => {{ const w = __boxWaiters[key] || []; delete __boxWaiters[key]; w.forEach(f => f()); }};
  s.onerror = () => {{ const w = __boxWaiters[key] || []; delete __boxWaiters[key]; console.error('Box score data file missing: boxes_' + key + '.js'); w.forEach(f => f()); }};
  document.head.appendChild(s);
}}
// --- Record Book (Misc), lazy: season_data/records_<scope>.js + records_<scope>_cur.js (record_book.py) ---
var RECORDS = {{}};                 // scope ('' = statewide, else the team) -> {{lists: {{period: {{cat: rows}}}}}}; RB_META from the state file
var RB_META = null;
const __recWait = {{}};
function __installRecords(scope, d) {{
  const r = RECORDS[scope] || (RECORDS[scope] = {{lists: {{}}, n: 0}});
  Object.assign(r.lists, d.lists || {{}});
  r.n++;
  if (d.cats) RB_META = d;
}}
function ensureRecords(scope, cb) {{
  if (RECORDS[scope] && RECORDS[scope].n >= 2) {{ cb(); return; }}
  if (__recWait[scope]) {{ __recWait[scope].push(cb); return; }}
  __recWait[scope] = [cb];
  const name = scope ? RB_META.teams[scope] : 'state';
  let left = 2;
  const done = () => {{ if (--left) return; const w = __recWait[scope] || []; delete __recWait[scope]; w.forEach(f => f()); }};
  ['', '_cur'].forEach(sfx => {{
    const s = document.createElement('script'), f = 'season_data/records_' + name + sfx + '.js';
    s.src = f + __sdv(f);
    s.onload = done;
    s.onerror = () => {{ console.error('Record book file missing: ' + f); done(); }};
    document.head.appendChild(s);
  }});
}}
// --- Full team rosters (no minutes qualification), lazy per season ---
var TEAM_ROSTERS = {{}};
const __loadedRosters = new Set();
const __rosterWaiters = {{}};
function __installRosters(key, payload) {{
  TEAM_ROSTERS[key] = __unpack(payload);
  __loadedRosters.add(key);
}}
function ensureRosters(key, cb) {{
  if (__loadedRosters.has(key)) {{ cb(); return; }}
  if (__rosterWaiters[key]) {{ __rosterWaiters[key].push(cb); return; }}
  __rosterWaiters[key] = [cb];
  const s = document.createElement('script');
  s.src = 'season_data/rosters_' + key + '.js' + __sdv('season_data/rosters_' + key + '.js');
  s.onload = () => {{ const w = __rosterWaiters[key] || []; delete __rosterWaiters[key]; w.forEach(f => f()); }};
  s.onerror = () => {{ const w = __rosterWaiters[key] || []; delete __rosterWaiters[key]; console.error('Roster data file missing: rosters_' + key + '.js'); w.forEach(f => f()); }};
  document.head.appendChild(s);
}}

// Must stay in sync with _box_norm() in generate_leaderboard.py
function __boxNorm(name) {{
  let n = String(name || '').trim().toLowerCase();
  if (n.endsWith(' college')) n = n.slice(0, -8);
  return n.replace(/[^a-z0-9]/g, '');
}}
function __boxKey(date, a, b) {{
  return date + '|' + [__boxNorm(a), __boxNorm(b)].sort().join('|');
}}

// ── Game splits (team page Basic, charts): which of a team's played games fall in a split, from its game_ratings
// and the season's box scores (GAME_BOXES, ensureBoxes first). Quads use the Quads table's rule (Misc -> Quads:
// opponent's net rank, thresholds by site scaled from the NCAA's); Quad 1 includes 1A, Quad 1+2 includes 1A-2.
const GAME_SPLITS = [
  ['full', 'Full Season'], ['wins', 'Wins'], ['losses', 'Losses'],
  ['home', 'Home'], ['away', 'Away'], ['neutral', 'Neutral'], ['away_neutral', 'Away + Neutral'],
  ['conf', 'Conference'], ['conf_wins', 'Conference Wins'], ['conf_losses', 'Conference Losses'],
  ['conf_home', 'Conference Home'], ['conf_away', 'Conference Away'],
  ['nonconf', 'Non-Conference'], ['nonconf_wins', 'Non-Conference Wins'], ['nonconf_losses', 'Non-Conference Losses'],
  ['last5', 'Last 5 Games'], ['last10', 'Last 10 Games'],
  ['q1a', 'Quad 1A'], ['q1', 'Quad 1'], ['q2', 'Quad 2'], ['q12', 'Quad 1+2'], ['q3', 'Quad 3'], ['q4', 'Quad 4'],
];
function __splitLabel(k) {{ const s = GAME_SPLITS.find(x => x[0] === k); return s ? s[1] : 'Full Season'; }}
function __netRanks(pool) {{
  const r = {{}};
  pool.filter(d => d.ortg > 0).sort((a, b) => b.net_rtg - a.net_rtg).forEach((d, i) => {{ r[d.team] = i + 1; }});
  return r;
}}
function __gameQuad(oppRank, loc, N) {{
  if (!oppRank) return null;
  const l = loc === 'Home' || loc === 'Away' ? loc : 'Neutral';
  const t = (h, n, a) => (l === 'Home' ? h : l === 'Away' ? a : n) * N / 353;
  return oppRank <= t(15, 25, 40) ? '1A' : oppRank <= t(30, 50, 75) ? '1' : oppRank <= t(75, 100, 135) ? '2'
    : oppRank <= t(160, 200, 240) ? '3' : '4';
}}
function __inSplit(k, gr, quad) {{
  const W = gr.result === 'W', L = gr.result === 'L', C = !!gr.is_conference;
  const H = gr.location === 'Home', A = gr.location === 'Away', N = !H && !A;
  switch (k) {{
    case 'full': case 'last5': case 'last10': return true;
    case 'wins': return W; case 'losses': return L;
    case 'home': return H; case 'away': return A; case 'neutral': return N; case 'away_neutral': return !H;
    case 'conf': return C; case 'conf_wins': return C && W; case 'conf_losses': return C && L;
    case 'conf_home': return C && H; case 'conf_away': return C && A;
    case 'nonconf': return !C; case 'nonconf_wins': return !C && W; case 'nonconf_losses': return !C && L;
    case 'q1a': return quad === '1A'; case 'q1': return quad === '1A' || quad === '1';
    case 'q2': return quad === '2'; case 'q12': return quad === '1A' || quad === '1' || quad === '2';
    case 'q3': return quad === '3'; case 'q4': return quad === '4';
  }}
  return true;
}}
// A team's played games in split k: [{{gr, rows (its box), oppRows}}], oldest first. Last 5 / 10: none until played.
function __splitTeamGames(team, k, teamPool) {{
  const pool = teamPool || activeFullTeamData();
  const t = pool.find(d => d.team === team);
  if (!t) return [];
  const boxes = GAME_BOXES[activeSeason] || {{}};
  const ranks = __netRanks(pool), N = Object.keys(ranks).length;
  let out = [];
  (t.game_ratings || []).forEach(gr => {{
    if (gr.result !== 'W' && gr.result !== 'L') return;
    const opp = gr.canonical_opponent || gr.opponent || '';
    if (!__inSplit(k, gr, __gameQuad(ranks[opp], gr.location, N))) return;
    const g = boxes[__boxKey(gr.date, team, opp)];
    if (!g) return;
    const tKey = Object.keys(g.t).find(x => __boxNorm(x) === __boxNorm(team));
    const oKey = Object.keys(g.t).find(x => __boxNorm(x) !== __boxNorm(team));
    if (!tKey || !oKey) return;
    out.push({{ gr, rows: g.t[tKey], oppRows: g.t[oKey] }});
  }});
  if (k === 'last5') out = out.length >= 5 ? out.slice(-5) : [];
  if (k === 'last10') out = out.length >= 10 ? out.slice(-10) : [];
  return out;
}}
// One player's Basic row over a set of his team's games (the team page's Basic columns; counting stats summed).
function __splitBasicRow(name, games) {{
  const mine = games.map(g => g.rows.find(r => r.n === name)).filter(Boolean);
  const P = __ppSum(mine);
  const gp = mine.filter(r => (r.min || 0) > 0 || (r.fga || 0) > 0 || (r.pts || 0) > 0).length;
  if (!gp) return null;
  const pg = v => v / gp, pct = (m, a) => a > 0 ? m / a * 100 : 0;
  const ts = (P.FGA + 0.475 * P.FTA) > 0 ? P.PTS / (2 * (P.FGA + 0.475 * P.FTA)) * 100 : 0;
  return {{ name, gp, mpg: pg(P.MIN), ppg: pg(P.PTS), orpg: pg(P.OREB), drpg: pg(P.DREB), rpg: pg(P.OREB + P.DREB),
           apg: pg(P.AST), spg: pg(P.STL), bpg: pg(P.BLK), topg: pg(P.TO),
           fgm: P.FGM, fga: P.FGA, fgp: pct(P.FGM, P.FGA), twom: P.FGM - P.TPM, twoa: P.FGA - P.TPA,
           twop: pct(P.FGM - P.TPM, P.FGA - P.TPA), tpm: P.TPM, tpa: P.TPA, tpp: pct(P.TPM, P.TPA),
           efg_pct: P.FGA > 0 ? (P.FGM + 0.5 * P.TPM) / P.FGA * 100 : 0, ftm: P.FTM, fta: P.FTA, ftp: pct(P.FTM, P.FTA),
           ts_pct: ts }};
}}

function openBoxScore(date, teamA, teamB) {{
  ensureBoxes(activeSeason, () => {{
    const g = (GAME_BOXES[activeSeason] || {{}})[__boxKey(date, teamA, teamB)];
    if (!g) {{ alert('No box score available for this game.'); return; }}
    renderBoxScore(g);
  }});
}}

function closeBoxScore() {{
  document.getElementById('boxscore-modal').style.display = 'none';
  document.body.style.overflow = '';
}}

function __bxF(v, d) {{
  return v == null || Number.isNaN(v) ? '—' : Number(v).toFixed(d == null ? 1 : d);
}}

// Box score colors (the rates and analytics, not the counting stats; the text only, not the cell): each value
// against the season's qualified players (their average in the normal text color; two standard deviations better
// in full green, worse full red), TO% the other way round. The totals row against the teams. Usage is a role, not
// good or bad: no color.
// Short stints (9 minutes or fewer, minutes tracked) stay plain: too few possessions to mean anything.
const BX_COLOR_P = {{ ortg: 'ind_ortg', efg: 'efg_pct', ts: 'ts_pct', orp: 'oreb_pct', drp: 'dreb_pct', ap: 'ast_rate',
  top: 'tov_pct', stp: 'stl_pct', blp: 'blk_pct', bpm: 'bpm', obpm: 'obpm', dbpm: 'dbpm' }};
const BX_COLOR_T = {{ ortg: 'ortg', efg: 'efg_pct', ts: 'ts_pct', orp: 'oreb_pct', drp: 'dreb_pct', ap: 'ast_pct',
  top: 'tov_pct', stp: 'stl_pct', blp: 'blk_pct' }};
const __bxScaleCache = new Map();
function __bxScales(pool, map, keep) {{
  if (__bxScaleCache.has(pool)) return __bxScaleCache.get(pool);
  const use = (pool || []).filter(keep), out = {{}};
  Object.entries(map).forEach(([k, sk]) => {{
    const v = use.map(p => Number(p[sk])).filter(x => p_ok(x));
    if (v.length < 10) return;
    const m = v.reduce((a, b) => a + b, 0) / v.length, sd = Math.sqrt(v.reduce((a, b) => a + (b - m) * (b - m), 0) / v.length);
    if (sd > 0) out[k] = {{ m, sd }};
  }});
  __bxScaleCache.set(pool, out);
  return out;
}}
function p_ok(x) {{ return x != null && Number.isFinite(x) && x !== 0; }}
function __bxTd(v, k, sc, plain) {{
  const txt = __bxF(v), s = sc[k];
  if (plain || v == null || Number.isNaN(v) || !s) return '<td>' + txt + '</td>';
  const z = Math.max(-1, Math.min(1, (k === 'top' ? -1 : 1) * (v - s.m) / (2 * s.sd)));
  const a = Math.abs(z), base = [26, 31, 46], to = z > 0 ? [0, 150, 60] : [210, 30, 30];
  const rgb = base.map((x, i) => Math.round(x + (to[i] - x) * a));
  return '<td style="color:rgb(' + rgb.join(',') + ')' + (a >= 0.5 ? ';font-weight:700' : '') + '">' + txt + '</td>';
}}

function __bxTeamTable(name, rows, oppRows, mvp) {{
  if (!rows.length) return '<div class="bx-table-wrap"><table class="bx-table"><thead><tr><th class="bx-team-hdr">' + name.toUpperCase()
    + '</th></tr></thead><tbody><tr><td style="padding:14px;color:#6b7280">' + name + ' hasn\u2019t posted its box score for this game.</td></tr></tbody></table></div>';
  const oppOk = oppRows.length > 0;   // the other side's box: the rates that need it stay blank without it
  const sum = (rs, k) => rs.reduce((s, r) => s + (r[k] || 0), 0);
  const tFgm = sum(rows, 'fgm'), tFga = sum(rows, 'fga'), tTpm = sum(rows, 'tpm'), tTpa = sum(rows, 'tpa');
  const tFtm = sum(rows, 'ftm'), tFta = sum(rows, 'fta'), tOr = sum(rows, 'or'), tDr = sum(rows, 'dr');
  const tAst = sum(rows, 'ast'), tTo = sum(rows, 'to'), tStl = sum(rows, 'stl'), tBlk = sum(rows, 'blk');
  const tPf = sum(rows, 'pf'), tPts = sum(rows, 'pts'), tMin = sum(rows, 'min');
  const oFga = sum(oppRows, 'fga'), oTpa = sum(oppRows, 'tpa'), oDr = sum(oppRows, 'dr'), oOr = sum(oppRows, 'or');
  const oFta = sum(oppRows, 'fta'), oTo = sum(oppRows, 'to');
  const tPoss = tFga + 0.475 * tFta - tOr + tTo;
  const oPoss = oFga + 0.475 * oFta - oOr + oTo;

  const minutesReal = tMin >= 150;
  const pSc = __bxScales(activeFullPlayerData(), BX_COLOR_P, p => p.q || (p.mpg || 0) >= 10);
  const tSc = __bxScales(activeTeamData, BX_COLOR_T, t => (t.gp || 0) > 0);
  const cells = r => {{
    const plain = minutesReal && r.min <= 9, c = (v, k) => __bxTd(v, k, pSc, plain);
    return '<td>' + (r.j || '') + '</td><td class="bx-l">' + playerLink(r.n, name, null, null, true)
      + (mvp && r.n === mvp ? '<span style="color:#c8960c;font-style:italic;font-size:9px;font-weight:700;margin-left:4px">MVP</span>' : '') + '</td><td>' + r.min + '</td>'
      + (r.ortg == null && r.ortg_e != null ? c(r.ortg_e, 'ortg').replace('</td>', '<span style="font-size:9px;color:#888;font-weight:600;margin-left:2px">est</span></td>') : c(r.ortg, 'ortg'))
      + '<td>' + __bxF(r.usg) + '</td>'
      + c(r.efg, 'efg') + c(r.ts, 'ts')
      + c(r.orp, 'orp') + c(r.drp, 'drp')
      + c(r.ap, 'ap') + c(r.top, 'top')
      + c(r.stp, 'stp') + c(r.blp, 'blp')
      + '<td>' + (r.fgm - r.tpm) + '-' + (r.fga - r.tpa) + '</td>'
      + '<td>' + r.tpm + '-' + r.tpa + '</td>'
      + '<td>' + r.ftm + '-' + r.fta + '</td>'
      + '<td>' + r.ast + '</td><td>' + r.to + '</td><td>' + r.stl + '</td><td>' + r.blk + '</td>'
      + '<td>' + r.or + '</td><td>' + r.dr + '</td><td>' + r.pf + '</td>'
      + c(r.bpm, 'bpm') + c(r.obpm, 'obpm') + c(r.dbpm, 'dbpm')
      + '<td><b>' + r.pts + '</b></td>';
  }};

  // Totals respect the same reliability rules: team TO or opp TO of 0 means
  // those inputs weren't tracked, so dependent totals show as dashes too.
  const toOk = tTo > 0, oToOk = oTo > 0;
  const totOrtg = toOk && tPoss > 0 ? 100 * tPts / tPoss : null;
  const totEfg = tFga > 0 ? (tFgm + 0.5 * tTpm) / tFga * 100 : null;
  const totTsDen = 2 * (tFga + 0.475 * tFta);
  const totTs = totTsDen > 0 ? tPts / totTsDen * 100 : null;
  const totOrp = oppOk && (tOr + oDr) > 0 ? tOr / (tOr + oDr) * 100 : null;
  const totDrp = oppOk && (tDr + oOr) > 0 ? tDr / (tDr + oOr) * 100 : null;
  const totAp = tFgm > 0 ? tAst / tFgm * 100 : null;
  const totTop = toOk && (tFga + 0.475 * tFta + tTo) > 0 ? tTo / (tFga + 0.475 * tFta + tTo) * 100 : null;
  const totStp = oppOk && oToOk && oPoss > 0 ? tStl / oPoss * 100 : null;
  const totBlp = oppOk && (oFga - oTpa) > 0 ? tBlk / (oFga - oTpa) * 100 : null;

  // Grey out short-stint players (9 minutes or fewer) — but only when the
  // team's minutes are actually tracked; all-1-minute teams stay white (minutesReal, above).
  const bodyHtml = rows.map((r, i) => {{
    const classes = [];
    if (r.st === 0 && i > 0 && rows[i - 1].st === 1) classes.push('bx-bench-sep');
    if (minutesReal && r.min <= 9) classes.push('bx-low');
    const cls = classes.length ? ' class="' + classes.join(' ') + '"' : '';
    return '<tr' + cls + '>' + cells(r) + '</tr>';
  }}).join('');

  return '<div class="bx-table-wrap"><table class="bx-table">'
    + '<thead><tr><th colspan="27" class="bx-team-hdr">' + name.toUpperCase() + '</th></tr>'
    + '<tr><th>#</th><th class="bx-l">Player</th><th>Min</th><th>ORtg</th><th>Usg</th><th>eFG</th><th>TS%</th>'
    + '<th>OR%</th><th>DR%</th><th>A%</th><th>TO%</th><th>Stl%</th><th>Blk%</th>'
    + '<th>2Pt</th><th>3Pt</th><th>FT</th><th>Ast</th><th>TO</th><th>Stl</th><th>Blk</th>'
    + '<th>OR</th><th>DR</th><th>PF</th><th>BPM</th><th>OBPM</th><th>DBPM</th><th>Pts</th></tr></thead>'
    + '<tbody>' + bodyHtml + '</tbody>'
    + '<tfoot><tr><td class="bx-l" colspan="2">Totals</td><td>' + tMin + '</td>'
    + __bxTd(totOrtg, 'ortg', tSc) + '<td></td>'
    + __bxTd(totEfg, 'efg', tSc) + __bxTd(totTs, 'ts', tSc)
    + __bxTd(totOrp, 'orp', tSc) + __bxTd(totDrp, 'drp', tSc)
    + __bxTd(totAp, 'ap', tSc) + __bxTd(totTop, 'top', tSc)
    + __bxTd(totStp, 'stp', tSc) + __bxTd(totBlp, 'blp', tSc)
    + '<td>' + (tFgm - tTpm) + '-' + (tFga - tTpa) + '</td>'
    + '<td>' + tTpm + '-' + tTpa + '</td><td>' + tFtm + '-' + tFta + '</td>'
    + '<td>' + tAst + '</td><td>' + tTo + '</td><td>' + tStl + '</td><td>' + tBlk + '</td>'
    + '<td>' + tOr + '</td><td>' + tDr + '</td><td>' + tPf + '</td>'
    + '<td></td><td></td><td></td><td><b>' + tPts + '</b></td></tr></tfoot>'
    + '</table></div>';
}}

// Win probability through the game (g.wp, 2026-27 games with play-by-play), Torvik-style: the winner's chance from
// the lead, the time left and the pregame expected margin (the FanMatch ratings: pregame nets + 3 home court), which
// counts for less as the clock runs (spread 11.5 over a full 40:00). Dotted: the score margin (right axis, 0 at 50%).
// Dots: every play (shots, free throws, turnovers) in the team's color, its time, player and play on hover; the
// ring: where the winner's chance reached 99% for good.
const WP_KINDS = ['made layup', 'made jumper', 'made 3', 'made free throw', 'made dunk', 'made tip-in', 'missed layup',
  'missed jumper', 'missed 3', 'missed free throw', 'missed dunk', 'missed tip-in', 'turnover'];   // _wp_events
const WP_POINTS = [2, 2, 3, 1, 2, 2, 0, 0, 0, 0, 0, 0, 0];
function __wpHex(c) {{ const m = /^#?([0-9a-f]{{6}})$/i.exec(c || ''); return m ? [0, 2, 4].map(i => parseInt(m[1].substr(i, 2), 16)) : null; }}
// The two teams' dot colors: school colors, the loser's second color (or gray) when the two are too alike
function __wpColors(w, l) {{
  const pc = typeof TEAM_PRIMARY_COLORS !== 'undefined' ? TEAM_PRIMARY_COLORS : {{}}, sc = typeof TEAM_SECONDARY_COLORS !== 'undefined' ? TEAM_SECONDARY_COLORS : {{}};
  const near = (a, b) => {{ const x = __wpHex(a), y = __wpHex(b); return !x || !y || Math.hypot(x[0] - y[0], x[1] - y[1], x[2] - y[2]) < 90; }};
  const light = c => {{ const x = __wpHex(c); return !x || 0.299 * x[0] + 0.587 * x[1] + 0.114 * x[2] > 215; }};
  const cw = light(pc[w]) ? '#1a1f2e' : pc[w];
  let cl = pc[l];
  if (light(cl) || near(cl, cw)) cl = !light(sc[l]) && !near(sc[l], cw) ? sc[l] : '#9ca3af';
  return [cw, cl];
}}
function __wpErf(x) {{
  const s = x < 0 ? -1 : 1, a = Math.abs(x), t = 1 / (1 + 0.3275911 * a);
  return s * (1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-a * a));
}}
function __wpProb(lead, left, exp) {{
  if (left <= 0) return lead > 0 ? 1 : lead < 0 ? 0 : 0.5;
  return 0.5 * (1 + __wpErf((lead + exp * left / 2400) / (11.5 * Math.sqrt(left / 2400)) / Math.SQRT2));
}}
function __wpEnd(t) {{ return t <= 2400 ? 2400 : 2400 + 300 * Math.ceil((t - 2400) / 300); }}
function __wpClock(t) {{
  const end = t <= 1200 ? 1200 : __wpEnd(t), left = end - t;
  const per = t <= 1200 ? '1st' : t <= 2400 ? '2nd' : (end - 2400) / 300 > 1 ? (end - 2400) / 300 + 'OT' : 'OT';
  return per + ' ' + Math.floor(left / 60) + ':' + String(left % 60).padStart(2, '0');
}}
// The winner's pregame expected margin, from the game's FanMatch row (0 when there isn't one); 2026-27 rows carry
// it (opponent-adjusted ratings as of the game, _sl_adjusted_pregame), older ones from the nets + 3 home court
function __wpPregame(g, w, l) {{
  let rows = [];
  try {{ rows = (activeStorylines() || {{}}).fanmatch_games || []; }} catch (e) {{ return 0; }}
  const nw = __boxNorm(w), nl = __boxNorm(l);
  const r = rows.find(r => r.date === g.d && !r.upcoming && [__boxNorm(r.winner), __boxNorm(r.loser)].sort().join('|') === [nw, nl].sort().join('|'));
  if (r && r.pregame_margin_w != null) return (__boxNorm(r.winner) === nw ? 1 : -1) * r.pregame_margin_w;   // 2026-27: the expected margin
  if (!r || r.pregame_winner_net == null || r.pregame_loser_net == null) return 0;
  const gap = (__boxNorm(r.winner) === nw ? 1 : -1) * (r.pregame_winner_net - r.pregame_loser_net);
  const home = r.home_team ? __boxNorm(r.home_team) : '';
  return gap + (home === nw ? 3 : home === nl ? -3 : 0);
}}
// A team color dark enough to read as text on white (light ones, e.g. Moorpark's light blue, darkened)
function __wpDark(c) {{
  const m = /^#?([0-9a-f]{{2}})([0-9a-f]{{2}})([0-9a-f]{{2}})$/i.exec(String(c || '').trim());
  if (!m) return '#1a1f2e';
  let [r, g, b] = m.slice(1).map(h => parseInt(h, 16));
  for (let k = 0; k < 12 && (0.299 * r + 0.587 * g + 0.114 * b) > 110; k++) {{ r *= 0.85; g *= 0.85; b *= 0.85; }}
  return 'rgb(' + [r, g, b].map(v => Math.round(v)).join(',') + ')';
}}
function __bxWpChart(g, w, l) {{
  if (!g.wp) return '';
  const [vis, nper, str, vNames, hNames] = g.wp, wIsV = vis === w, l0 = wIsV ? l : w;
  // plays: [seconds, side 0 visitor / 1 home, player, kind, visitor score, home score]; ev: the score after each
  const plays = [], ev = [];
  let t = 0, v = 0, h = 0;
  const re = /([0-9a-z]+)(?:([A-Z])([0-9a-z])|!([0-9a-z]+)\.([0-9a-z]+)\.)/g;
  let m;
  while ((m = re.exec(str))) {{
    t += parseInt(m[1], 36);
    if (m[2]) {{
      const c = m[2].charCodeAt(0) - 65, side = c >= 13 ? 1 : 0, kind = c % 13, pi = m[3] === 'z' ? -1 : parseInt(m[3], 36);
      if (side) h += WP_POINTS[kind]; else v += WP_POINTS[kind];
      const nm = pi < 0 ? 'Team' : ((side ? hNames : vNames) || [])[pi] || '';
      plays.push([t, side, nm, kind, v, h]);
    }} else {{ v = parseInt(m[4], 36); h = parseInt(m[5], 36); }}
    ev.push([t, v, h]);
  }}
  const exp = __wpPregame(g, w, l);
  const total = 2400 + 300 * Math.max(0, nper - 2);
  const times = new Set();
  for (let s = 0; s <= total; s += 10) times.add(s);
  ev.forEach(e => times.add(e[0]));
  // [seconds, winner's chance, visitor, home, winner's lead]
  const pts = [];
  let i = 0, cv = 0, ch = 0;
  [...times].sort((a, b) => a - b).forEach(s => {{
    while (i < ev.length && ev[i][0] <= s) {{ cv = ev[i][1]; ch = ev[i][2]; i++; }}
    const lead = wIsV ? cv - ch : ch - cv;
    pts.push([s, __wpProb(lead, __wpEnd(s) - s, exp), cv, ch, lead]);
  }});
  pts[pts.length - 1][1] = 1;
  // Plays logged at the same second are one moment (a miss, the rebound and the putback at 0:00): every dot of a moment
  // sits on the curve after all of them, with that moment's final score. [seconds, chance, side, player, kind, v, h]
  const after = {{}};
  plays.forEach(p => {{ after[p[0]] = [p[4], p[5]]; }});
  const dotsP = plays.map(p => {{
    const [v1, h1] = after[p[0]], lead = wIsV ? v1 - h1 : h1 - v1;
    const chance = p[0] >= total ? (lead > 0 ? 1 : lead < 0 ? 0 : 0.5) : __wpProb(lead, __wpEnd(p[0]) - p[0], exp);
    return [p[0], chance, p[1], p[2], p[3], v1, h1];
  }});
  let lock = pts.length - 1;
  while (lock > 0 && pts[lock - 1][1] >= 0.99) lock--;
  const [cw, cl] = __wpColors(w, l);
  const sideColor = sd => (sd === 0) === wIsV ? cw : cl, sideTeam = sd => sd === 0 ? vis : l0;
  __bxWpPts = dotsP.length ? dotsP : pts; __bxWpNames = [w, l, wIsV, sideTeam, dotsP.length > 0];
  // Runs (KenPom's "17-3 run"): a team scores 10+ while the other scores at most a quarter as many (10-0, 12-3,
  // 17-4); it starts and ends on the team's own baskets and breaks once the other team has scored more than 4. The
  // biggest ones that don't overlap are drawn close to the 50% line (the winner's just above, the loser's just below), in dark blue.
  const sc = [];
  {{ let pv = 0, ph = 0; ev.forEach(e => {{ if (e[1] > pv) sc.push([e[0], 0, e[1] - pv]); if (e[2] > ph) sc.push([e[0], 1, e[2] - ph]); pv = e[1]; ph = e[2]; }}); }}
  const cand = [];
  sc.forEach((a0, i) => {{
    let a = 0, o = 0, best = null;
    for (let j = i; j < sc.length; j++) {{
      if (sc[j][1] === a0[1]) a += sc[j][2]; else o += sc[j][2];
      if (o > 4) break;
      if (sc[j][1] === a0[1] && a >= 10 && o <= a / 4) best = [i, j, a, o, a0[1]];
    }}
    if (best) cand.push(best);
  }});
  const runs = [];
  cand.sort((p, q) => (q[2] - q[3]) - (p[2] - p[3]) || q[2] - p[2]).forEach(c => {{ if (!runs.some(r => c[0] <= r[1] && r[0] <= c[1])) runs.push(c); }});
  // Drawn at the screen's width (the modal's content area) so the text stays its real size on a phone and a desktop
  const W = Math.max(300, Math.min(1100, (window.innerWidth || 800) - (window.innerWidth < 700 ? 60 : 160)));
  const small = W < 500;
  const H = small ? 230 : 300, L = 36, R = 30, T = 10, B = 38;
  const D = Math.max(15, Math.ceil(Math.max(...pts.map(p => Math.abs(p[4]))) / 5) * 5);   // score axis: +-D
  __bxWpGeom = {{ W, H, L, R, T, B, total }};
  const x = s => L + (W - L - R) * s / total, y = p => T + (H - T - B) * (1 - p), yd = d => y(0.5 + d / (2 * D));
  const ink = '#6b7280', fs = small ? 10 : 11;
  const grid = [0, 0.25, 0.5, 0.75, 1].map(p => `<line x1="${{L}}" x2="${{W - R}}" y1="${{y(p)}}" y2="${{y(p)}}" stroke="${{p === 0.5 ? '#1a1f2e' : '#e6e8ec'}}" stroke-width="1"/>`
    + `<text x="${{L - 5}}" y="${{y(p) + 4}}" text-anchor="end" font-size="${{fs}}" fill="${{ink}}">${{p === 0 || p === 1 ? p.toFixed(1) : p}}</text>`).join('');
  const step = D > 25 ? 10 : 5, dTicks = [];
  for (let d = -D + (D % step); d <= D; d += step) if (d !== 0 && Math.abs(d) < D) dTicks.push(d);
  const right = dTicks.concat([0]).map(d => `<text x="${{W - R + 5}}" y="${{yd(d) + 4}}" font-size="${{fs}}" fill="${{ink}}">${{d}}</text>`).join('');
  const xt = [];
  for (let s = 0; s <= total; s += (s < 2400 ? 300 : 300)) if (s <= 2400 ? s % 300 === 0 && (!small || s % 600 === 0 || s === 2400) : true) xt.push(s);
  const xticks = xt.map(s => `<line x1="${{x(s)}}" x2="${{x(s)}}" y1="${{T}}" y2="${{H - B}}" stroke="#eef0f3" stroke-width="1"/>`
    + `<text x="${{x(s)}}" y="${{H - B + 15}}" text-anchor="middle" font-size="${{fs}}" fill="${{ink}}">${{s / 60}}</text>`).join('');
  const frame = `<line x1="${{L}}" x2="${{L}}" y1="${{T}}" y2="${{H - B}}" stroke="#1a1f2e"/><line x1="${{L}}" x2="${{W - R}}" y1="${{H - B}}" y2="${{H - B}}" stroke="#1a1f2e"/>`;
  const line = pts.map((p, k) => (k ? 'L' : 'M') + x(p[0]).toFixed(1) + ' ' + y(p[1]).toFixed(1)).join('');
  let diff = '';   // the score margin as steps
  pts.forEach((p, k) => {{ diff += k ? 'H' + x(p[0]).toFixed(1) + 'V' + yd(p[4]).toFixed(1) : 'M' + x(p[0]).toFixed(1) + ' ' + yd(p[4]).toFixed(1); }});
  const runSvg = runs.map(([i, j, a, o, sd]) => {{
    const up = (sd === 0) === wIsV, yy = y(up ? 0.535 : 0.465), x1 = x(sc[i][0]), x2 = Math.max(x(sc[j][0]), x1 + 4), c = '#1f3a93';   // runs all dark blue (KenPom's)
    return `<line x1="${{x1.toFixed(1)}}" x2="${{x2.toFixed(1)}}" y1="${{yy}}" y2="${{yy}}" stroke="${{c}}" stroke-width="2"/>`
      + `<text x="${{((x1 + x2) / 2).toFixed(1)}}" y="${{yy - 4}}" text-anchor="middle" font-size="${{fs - 1}}" font-weight="700" fill="${{c}}" stroke="#fff" stroke-width="3" paint-order="stroke">${{a}}-${{o}} run</text>`;
  }}).join('');
  const r0 = small ? 2.2 : 2.8;
  const dots = dotsP.map(p => `<circle cx="${{x(p[0]).toFixed(1)}}" cy="${{y(p[1]).toFixed(1)}}" r="${{r0}}" fill="${{WP_POINTS[p[4]] ? sideColor(p[2]) : '#fff'}}" stroke="${{sideColor(p[2])}}" stroke-width="1.2"/>`).join('');
  const ring = lock < pts.length - 1 ? `<circle cx="${{x(pts[lock][0])}}" cy="${{y(pts[lock][1])}}" r="${{small ? 5 : 6.5}}" fill="none" stroke="#1a1f2e" stroke-width="2.5"/>` : '';
  const minWp = Math.min(...pts.map(p => p[1]));
  // KenPom's game attributes under the chart, each with its rank among the season's play-by-play games
  let attrs = '';
  try {{
    // g.at / g.an: the tracker's copy (its team files carry this game's numbers); the page reads its storylines
    const SL = g.at ? null : typeof activeStorylines === 'function' ? activeStorylines() : null, A = g.at || (SL && SL.pbp_ranks && SL.pbp_ranks[__boxKey(g.d, w, l)]);
    if (A) {{
      const n = g.at ? g.an || 0 : SL.pbp_games || 0, it = (lab, v, r, f) => v == null ? '' : `<span><b style="color:#1a1f2e">${{lab}}:</b> ${{f(v)}} <span style="color:#93a0ad">(#${{r}} of ${{n}})</span></span>`;
      attrs = `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:4px 18px;max-width:640px;margin:8px auto 0;font-size:0.8rem;color:#374151">`
        + it('Minimum win probability (teams even)', A[0], A[1], v => v + '%') + it('Excitement', A[2], A[3], v => v)
        + it('Dominance', A[4], A[5], v => v) + it('Tension', A[6], A[7], v => v) + '</div>';
    }}
  }} catch (e) {{}}
  const [mo, da, yr] = (g.d || '').split('/');
  const dShort = mo ? mo + '/' + da + '/' + String(yr).slice(-2) : '';
  const key = (sw, dash) => `<svg width="22" height="8" style="vertical-align:middle"><line x1="0" x2="22" y1="4" y2="4" stroke="${{sw}}" stroke-width="${{dash ? 1.5 : 4}}"${{dash ? ' stroke-dasharray="2 2"' : ''}}/></svg>`;
  const dot = c => `<span style="display:inline-block;width:7px;height:7px;border-radius:50%;background:${{c}};vertical-align:middle"></span>`;
  return '<div style="margin:0 0 14px">'
    + `<div style="text-align:center;font-weight:700;font-size:${{small ? '0.8rem' : '0.95rem'}};color:#1a1f2e;margin:0 0 6px">Win probability for ${{w}} over ${{l}} ${{dShort}} (Minimum chance: ${{(100 * minWp).toFixed(1)}}%)</div>`
    + '<div style="position:relative">'
    + `<svg viewBox="0 0 ${{W}} ${{H}}" style="width:100%;max-width:${{W}}px;height:auto;display:block;margin:0 auto;touch-action:pan-y" onpointermove="__bxWpHover(event, this)" onpointerleave="__bxWpHover(null, this)">`
    + xticks + grid + frame + right
    + `<path d="${{diff}}" fill="none" stroke="#1a1f2e" stroke-width="1.2" stroke-dasharray="2 2"/>`
    + `<path d="${{line}}" fill="none" stroke="#5b9bd5" stroke-width="${{small ? 3.5 : 5}}" stroke-linejoin="round" stroke-linecap="round"/>`
    + runSvg + dots + ring
    + `<text x="${{(L + W - R) / 2}}" y="${{H - 4}}" text-anchor="middle" font-size="${{fs}}" font-style="italic" fill="${{ink}}">Minutes elapsed</text>`
    + `<line class="wp-x" x1="0" x2="0" y1="${{T}}" y2="${{H - B}}" stroke="#1a1f2e" stroke-width="1" visibility="hidden"/>`
    + `<circle class="wp-dot" r="5" fill="#5b9bd5" stroke="#fff" stroke-width="2" visibility="hidden"/>`
    + `<rect x="${{L}}" y="${{T}}" width="${{W - L - R}}" height="${{H - T - B}}" fill="transparent"/>`
    + '</svg>'
    + '<div class="wp-tip" style="position:absolute;top:0;display:none;pointer-events:none;background:#1a1f2e;color:#fff;font-size:0.75rem;padding:4px 8px;border-radius:4px;white-space:nowrap"></div>'
    + '</div>'
    + `<div style="display:flex;justify-content:center;flex-wrap:wrap;gap:4px 14px;font-size:0.72rem;color:${{ink}};margin-top:4px">`
    + `<span>${{key('#5b9bd5')}} ${{w}} win probability (left)</span><span>${{key('#1a1f2e', 1)}} score margin (right)</span>`
    + `<span>${{dot(cw)}} ${{w}} play</span><span>${{dot(cl)}} ${{l}} play</span><span>filled: made · open: miss / turnover</span>`
    + (ring ? '<span><span style="display:inline-block;width:9px;height:9px;border-radius:50%;border:2px solid #1a1f2e;vertical-align:middle"></span> 99% for good</span>' : '')
    + (runs.length ? '<span>runs: 10+ points with the other team held to a quarter as many</span>' : '')
    + '</div>' + attrs + '</div>';
}}
let __bxWpPts = [], __bxWpNames = [], __bxWpGeom = {{}};
function __bxWpHover(e, svg) {{
  const wrap = svg.parentNode, tip = wrap.querySelector('.wp-tip'), xl = svg.querySelector('.wp-x'), dot = svg.querySelector('.wp-dot');
  if (!e || !__bxWpPts.length) {{ tip.style.display = 'none'; xl.setAttribute('visibility', 'hidden'); dot.setAttribute('visibility', 'hidden'); return; }}
  const {{ W, H, L, R, T, B, total }} = __bxWpGeom;
  const r = svg.getBoundingClientRect(), sx = (e.clientX - r.left) * W / r.width;
  const s = Math.max(0, Math.min(total, (sx - L) / (W - L - R) * total));
  let best = __bxWpPts[0];
  for (const p of __bxWpPts) {{ if (Math.abs(p[0] - s) < Math.abs(best[0] - s)) best = p; }}
  const px = L + (W - L - R) * best[0] / total, py = T + (H - T - B) * (1 - best[1]);
  xl.setAttribute('x1', px); xl.setAttribute('x2', px); xl.setAttribute('visibility', 'visible');
  dot.setAttribute('cx', px); dot.setAttribute('cy', py); dot.setAttribute('visibility', 'visible');
  const [w, l, wIsV, sideTeam, byPlay] = __bxWpNames;
  if (byPlay) {{
    // every play of that moment, in order, then the score and chance after them
    const ws = wIsV ? best[5] : best[6], ls = wIsV ? best[6] : best[5];
    const who = q => (q[3] && q[3] !== 'Team' ? q[3] + ' (' + sideTeam(q[2]) + ')' : sideTeam(q[2])) + ' ' + WP_KINDS[q[4]];
    tip.innerHTML = '<b>' + __wpClock(best[0]) + '</b> · ' + __bxWpPts.filter(q => q[0] === best[0]).map(who).join('<br>')
      + '<br>' + w + ' ' + ws + '–' + ls + ' ' + l + ' · ' + w + ' ' + (100 * best[1]).toFixed(1) + '%';
  }} else {{
    const ws = wIsV ? best[2] : best[3], ls = wIsV ? best[3] : best[2];
    tip.textContent = __wpClock(best[0]) + ' · ' + w + ' ' + ws + '–' + ls + ' ' + l + ' · ' + (100 * best[1]).toFixed(1) + '%';
  }}
  tip.style.display = 'block';
  const left = px / W * r.width, tw = tip.offsetWidth;
  tip.style.left = Math.max(0, Math.min(r.width - tw, left - tw / 2)) + 'px';
  tip.style.top = Math.max(0, py / H * r.height - 50) + 'px';
}}

// Final (the default) or one period's box score: g.hv, period -> team -> rows, when the page had them.
let __bxGame = null, __bxPer = 'F';
function bxPeriod(p) {{ __bxPer = p; renderBoxScore(__bxGame, true); }}
// The game's MVP (FanMatch's, KenPom's): the best Hollinger game score on the winning team, whole game
function __bxMvp(rows) {{
  let best = null, bs = -1e9;
  (rows || []).forEach(r => {{
    const gs = (r.pts || 0) + 0.4 * (r.fgm || 0) - 0.7 * (r.fga || 0) - 0.4 * ((r.fta || 0) - (r.ftm || 0)) + 0.7 * (r.or || 0)
      + 0.3 * (r.dr || 0) + (r.stl || 0) + 0.7 * (r.ast || 0) + 0.7 * (r.blk || 0) - 0.4 * (r.pf || 0) - (r.to || 0);
    if (gs > bs) {{ bs = gs; best = r.n; }}
  }});
  return best;
}}
function renderBoxScore(g, keepPeriod) {{
  const names = Object.keys(g.t || {{}});
  if (names.length !== 2) return;
  if (!keepPeriod || __bxGame !== g) __bxPer = 'F';
  __bxGame = g;
  const sc = g.sc || {{}};
  // Winner listed first, Torvik-style
  names.sort((a, b) => (sc[b] || 0) - (sc[a] || 0));
  const [w, l] = names;
  document.getElementById('bx-title').textContent = w + ' ' + (sc[w] != null ? sc[w] : '') + ', ' + l + ' ' + (sc[l] != null ? sc[l] : '');
  document.getElementById('bx-date').textContent = g.d || '';
  const hv = g.hv || null, per = hv && __bxPer !== 'F' && hv[__bxPer] ? hv[__bxPer] : null;
  const T = per || g.t;
  const pName = k => k === '1' ? '1st Half' : k === '2' ? '2nd Half' : (+k === 3 ? 'OT' : (+k - 2) + 'OT');
  const pts = (rows) => (rows || []).reduce((s, r) => s + (r.pts || 0), 0);
  const tabs = hv ? '<div style="display:flex;gap:6px;justify-content:center;flex-wrap:wrap;margin:0 0 10px">' +
    [['F', 'Final']].concat(Object.keys(hv).sort((a, b) => +a - +b).map(k => [k, pName(k)])).map(([k, lab]) =>
      `<button onclick="bxPeriod('${{k}}')" style="padding:5px 16px;border-radius:5px;cursor:pointer;font-size:0.85rem;font-weight:${{__bxPer === k ? 700 : 600}};border:1px solid #1a1f2e;background:${{__bxPer === k ? '#1a1f2e' : '#fff'}};color:${{__bxPer === k ? '#fff' : '#1a1f2e'}}">${{lab}}${{k !== 'F' ? ` <span style="font-weight:400;opacity:.75">${{pts(hv[k][w])}}–${{pts(hv[k][l])}}</span>` : ''}}</button>`).join('') + '</div>' : '';
  document.getElementById('bx-content').innerHTML = tabs + (per ? '' : __bxWpChart(g, w, l)) +
    __bxTeamTable(w, T[w] || [], T[l] || [], __bxMvp(g.t[w])) + __bxTeamTable(l, T[l] || [], T[w] || [])
    + (() => {{ if (per) return ''; const R = __recEntries(r => __recSameDay(r[0], g.d) && [w, l].some(n => __boxNorm(n) === __boxNorm(r[6])));
        return R.length ? '<div style="margin:8px 12px 0;padding:8px 12px;border:1px solid #e6c76a;background:#fffaf0;border-radius:6px;font-size:0.8rem">' + R.map(e => __recLine(e)).join('') + '</div>' : ''; }})()
    + ([w, l].some(n => (T[n] || []).some(r => r.ortg_e != null)) ? '<div style="text-align:center;font-size:0.75rem;color:#666;margin:4px 12px 0">ORtg est: this side\u2019s box score has no real minutes, so each player\u2019s are estimated from his share of its activity (shots, free throws, turnovers, assists, rebounds, fouls, steals, blocks); minutes enter ORtg only through the share of his makes that were assisted.</div>' : '');
  const possOf = rs => rs.reduce((s, r) => s + (r.fga || 0) + 0.475 * (r.fta || 0) - (r.or || 0) + (r.to || 0), 0);
  const pP = per ? Math.round((possOf(T[w] || []) + possOf(T[l] || [])) / 2 * 10) / 10 : g.p;
  document.getElementById('bx-poss').textContent = pP != null ? pP + ' possessions' + (per ? ' (' + pName(__bxPer) + ')' : '') : '';
  document.getElementById('boxscore-modal').style.display = 'block';
  document.body.style.overflow = 'hidden';
}}

// Current-season + shared data (inline)
const DATA = __unpack({players_json});
const TEAM_DATA = __fixGames(__unpack({teams_json}));
const LEAGUE_AVG = __unpack({league_avg_json});
__lazyData('DAILY_RANKS');  // deferred: parsed on first access
__lazyData('RATINGS_ARCHIVE');  // deferred: parsed on first access
const REL_RATINGS = __unpack({rel_ratings_2627_json});
const REL_RATINGS_2025 = __unpack({rel_ratings_2526_json});
const REL_RATINGS_2024 = __unpack({rel_ratings_2425_json});
const REL_RATINGS_2023 = __unpack({rel_ratings_2324_json});
const REL_RATINGS_2022 = __unpack({rel_ratings_2223_json});
const PLAYER_COUNT = {len(players)};
const TIMESTAMP = '{timestamp}';
// Multi-season average-player attempt rates used as eFG%/TS% qualification
// minimums (see EFG_FGA_PER_GAME_MIN in generate_leaderboard.py). Declared
// early because chart constants reference them at script load.
const EFG_FGA_PG_MIN = {EFG_FGA_PER_GAME_MIN};
const TS_ATT_PG_MIN = {TS_ATT_PER_GAME_MIN};
const HEIGHT_DATA = __unpack({height_data_json});
const RUNS_DATA = __unpack({runs_data_json});
// Records set this season (record_book.recent): a school record (set or tied) or a state all-time top 10, single games,
// individual and team: [date, scope ('' = state), cat, rank, value, player, team, opponent]
const RECENT_RECORDS = {rec_recent_json};
function __recEntries(keep) {{     // grouped per performance: one line with its school and state marks
  const by = new Map();
  (RECENT_RECORDS.rows || []).filter(keep).forEach(([d, sc, cat, rk, v, pl, tm, op]) => {{
    const k = [d, tm, pl, cat].join('|');
    const e = by.get(k) || {{ d, tm, pl, cat, v, op, school: false, state: null }};
    if (sc) e.school = true; else e.state = rk;
    by.set(k, e);
  }});
  return [...by.values()];
}}
function __recLine(e, withDate) {{
  const lab = (RECENT_RECORDS.cats[e.cat] || e.cat).toLowerCase();
  const marks = [e.school ? e.tm + ' record' : '', e.state ? (e.state === 1 ? 'STATE RECORD' : 'state #' + e.state + ' all-time') : ''].filter(Boolean).join(' · ');
  return '<div style="padding:2px 0">🏆 ' + (withDate ? e.d + ' · ' : '') + (e.pl ? '<b>' + e.pl + '</b>, ' + e.tm : '<b>' + e.tm + '</b>')
    + ' · ' + (e.cat === 'tg_low_PA' ? 'held ' + e.op + ' to ' + e.v : (e.cat === 'tg_margin' ? '+' : '') + e.v + ' ' + lab + ' vs ' + e.op) + ' · <span style="color:#b8860b;font-weight:700">' + marks + '</span></div>';
}}
function __recSameDay(a, b) {{ const p = s => String(s || '').split('/').map(Number).join('/'); return p(a) === p(b); }}
const TEAM_PRIMARY_COLORS = __unpack({school_colors_json});
const TEAM_SECONDARY_COLORS = __unpack({school_secondary_colors_json});
const TEAM_LOGOS = __unpack({team_logos_json});
const CHAMPIONS_BY_SEASON = __unpack({champion_data_json});
const CONF_FF = __unpack({conf_ff_json});
__lazyData('MOORPARK_LINEUPS');  // deferred: parsed on first access
__lazyData('TEAM_KEYS');  // deferred: parsed on first access
__lazyData('STORYLINES');  // deferred: parsed on first access
const WAB_DATA = __unpack({wab_json});
const WAB_DATA_2025 = __unpack({wab_2025_json});
const WAB_DATA_2024 = __unpack({wab_2024_json});
const WAB_DATA_2023 = __unpack({wab_2023_json});
const WAB_DATA_2022 = __unpack({wab_2022_json});
const WAB_DATA_2021 = __unpack({wab_2021_json});
const WAB_SIM_2627 = __unpack({wab_sim_2627_json});
const WAB_SIM_2526 = __unpack({wab_sim_2526_json});
const WAB_SIM_2425 = __unpack({wab_sim_2425_json});
const WAB_SIM_2324 = __unpack({wab_sim_2324_json});
const WAB_SIM_2223 = __unpack({wab_sim_2223_json});
const WAB_SIM_2122 = __unpack({wab_sim_2122_json});
const WAB_SIM_1920 = __unpack({wab_sim_1920_json});

// Conference-only data (current season inline; past seasons lazy-loaded)
__lazyData('CONF_DATA');  // deferred: parsed on first access
const CONF_TEAM_DATA = __deriveConfGames(__unpack({conf_teams_json}), TEAM_DATA);
// Box-derived subset scopes (current season only): Last 5 / Last 10 / Playoffs
__lazyData('LAST5_TEAM_DATA');  // deferred: parsed on first access
__lazyData('LAST10_TEAM_DATA');  // deferred: parsed on first access
__lazyData('PLAYOFF_TEAM_DATA');  // deferred: parsed on first access
__lazyData('LAST5_DATA');  // deferred: parsed on first access
__lazyData('LAST10_DATA');  // deferred: parsed on first access
__lazyData('PLAYOFF_DATA');  // deferred: parsed on first access

// Small per-season data kept inline (used by sub-tab season filters)
const LEAGUE_AVG_2025 = __unpack({league_avg_2025_json});
const LEAGUE_AVG_2024 = __unpack({league_avg_2024_json});
const LEAGUE_AVG_2023 = __unpack({league_avg_2023_json});
const LEAGUE_AVG_2022 = __unpack({league_avg_2022_json});
const LEAGUE_AVG_2021 = __unpack({league_avg_2021_json});
const LEAGUE_AVG_1920 = __unpack({league_avg_2019_json});
const LEAGUE_AVG_1819 = __unpack({league_avg_1819_json});
const LEAGUE_AVG_1718 = __unpack({league_avg_1718_json});
const LEAGUE_AVG_1617 = __unpack({league_avg_1617_json});
const REL_RATINGS_2021 = __unpack({rel_ratings_2122_json});
const REL_RATINGS_1920 = __unpack({rel_ratings_1920_json});
const REL_RATINGS_1819 = __unpack({rel_ratings_1819_json});
const REL_RATINGS_1718 = __unpack({rel_ratings_1718_json});
const REL_RATINGS_1617 = __unpack({rel_ratings_1617_json});

// Past-season datasets: declared here, populated on demand by
// ensureSeason() from the SEASON_SOURCES files next to this page.
var DATA_2025, TEAM_DATA_2025, CONF_DATA_2025, CONF_TEAM_DATA_2025, STORYLINES_2025, DAILY_RANKS_2025;
var DATA_2024, TEAM_DATA_2024, CONF_DATA_2024, CONF_TEAM_DATA_2024, STORYLINES_2024, DAILY_RANKS_2024;
var DATA_2023, TEAM_DATA_2023, CONF_DATA_2023, CONF_TEAM_DATA_2023, STORYLINES_2023, DAILY_RANKS_2023;
var DATA_2022, TEAM_DATA_2022, CONF_DATA_2022, CONF_TEAM_DATA_2022, STORYLINES_2022, DAILY_RANKS_2022;
var DATA_2021, TEAM_DATA_2021, CONF_DATA_2021, CONF_TEAM_DATA_2021, STORYLINES_2021, DAILY_RANKS_2021;
var DATA_1920, TEAM_DATA_1920, CONF_DATA_1920, CONF_TEAM_DATA_1920, STORYLINES_1920, DAILY_RANKS_1920;
var DATA_1819, TEAM_DATA_1819, CONF_DATA_1819, CONF_TEAM_DATA_1819, STORYLINES_1819, DAILY_RANKS_1819;
var DATA_1718, TEAM_DATA_1718, CONF_DATA_1718, CONF_TEAM_DATA_1718, STORYLINES_1718, DAILY_RANKS_1718;
var DATA_1617, TEAM_DATA_1617, CONF_DATA_1617, CONF_TEAM_DATA_1617, STORYLINES_1617, DAILY_RANKS_1617;

// RPI data (Overall + Non-Conference) per season
const RPI_DATA_2627 = __unpack({rpi_data_2627_json});
const RPI_DATA_2526 = __unpack({rpi_data_2526_json});
const RPI_DATA_2425 = __unpack({rpi_data_2425_json});
const RPI_DATA_2324 = __unpack({rpi_data_2324_json});
const RPI_DATA_2223 = __unpack({rpi_data_2223_json});
const RPI_DATA_2122 = __unpack({rpi_data_2122_json});
const RPI_DATA_1920 = __unpack({rpi_data_1920_json});
const RPI_DATA_1819 = __unpack({rpi_data_1819_json});
const RPI_DATA_1718 = __unpack({rpi_data_1718_json});
const RPI_DATA_1617 = __unpack({rpi_data_1617_json});

// Active data references (swapped by toggle)
let activeData = DATA;
// ── Player badges (2026-27; attach_badges): emoji after a player's name in the tables (hover for what it means), the
// gold / silver hexagons on his page, and the guide (ppBadgeGuide)
// An event's target may not be an element (a text node, the document): no .closest there
function __closest(t, sel) {{ return t && t.closest ? t.closest(sel) : null; }}
// var, not const: tables earlier in the script call playerLink before this line runs (no badges until it has)
var BADGES = {{
  cpoy: ['🏅', 'Player of the Year', 'His conference\u2019s best player (conference games only): conference PRPG! and his team\u2019s conference net, half each', 'conf'],
  copoy: ['💥', 'Offensive Player of the Year', 'His conference\u2019s top scorer in conference games (the Player of the Year aside)', 'conf'],
  cdpoy: ['🛡️', 'Defensive Player of the Year', 'His conference\u2019s best defender in conference games: steals, blocks and defensive rebounds a game, his defensive rating and his team\u2019s defense (the Player of the Year aside)', 'conf'],
  c6moy: ['6️⃣', 'Sixth Man of the Year', 'His conference\u2019s best player off the bench (35% or fewer of his games started), by the Player of the Year rating in conference games', 'conf'],
  poy: ['🏆', 'Player of the Year', 'The best player in his region (North / South) by PRPG! and BPM blended', 'rating', 'PRPG! and BPM'],
  allstate: ['👑', 'All-State', 'The CCCMBCA\u2019s shape: 24 first team (each conference\u2019s Player of the Year, then the best of the rest) and 14 honorable mention, by PRPG! and BPM blended', 'rating', 'PRPG! and BPM blended'],
  allconf: ['⭐', 'All-Conference', 'By the conference standings, like the real conference teams, from conference games only: first team 4 / 3 / 3 / 2 / 2 / 1 from 1st place down, second team (honorable mentions rolled in) 3 / 2 / 2 / 1 / 1 / 1 (each team\u2019s best by conference PRPG!; overall record until every team has 3 conference games)', 'rating', 'conference PRPG!'],
  engine: ['🚀', 'Offensive Engine', 'The state\u2019s best by offensive BPM (not a Gold All-State)', 'rating', 'offensive BPM'],
  anchor: ['⚓', 'Defensive Anchor', 'The state\u2019s best by defensive BPM (not a Gold All-State)', 'rating', 'defensive BPM'],
  scorer: ['🔥', 'Volume Scorer', 'scoring volume: points a game', 'skill', 'points a game'],
  sniper: ['🎯', 'Sniper', '3P% (2+ threes a game), pulled toward the state’s 3P% by 25 attempts so a hot week doesn’t earn it', 'skill', '3P%'],
  finisher: ['🔨', 'Finisher', '2P% (3+ twos a game), pulled toward the state’s 2P% by 25 attempts', 'skill', '2P%'],
  icewater: ['🧊', 'Ice Water', 'FT% (2+ free throws a game), pulled toward the state’s FT% by 20 attempts', 'skill', 'FT%'],
  floorgen: ['🪄', 'Floor General', 'playmaking: assist rate, less half the turnover rate', 'skill', 'playmaking'],
  glass: ['🧽', 'Glass Cleaner', 'rebounding: OR% and DR% together', 'skill', 'rebounding'],
  pickpocket: ['🥷', 'Pickpocket', 'steal rate (Stl%)', 'skill', 'steal rate'],
  rimprot: ['✋', 'Rim Protector', 'block rate (Blk%)', 'skill', 'block rate'],
  greenlight: ['🚦', 'Green Light', 'shot volume: his share of the team\u2019s shots while he\u2019s on the floor (%Shots)', 'skill', 'share of his team\u2019s shots'],
  indisp: ['🔑', 'Indispensable', 'The biggest shares of their team\u2019s win shares in the state', 'role', 'share of his team\u2019s win shares'],
  glue: ['🧩', 'Glue Guy', 'Does the dirty work: under 17% usage and top 30% in the state in 3+ of OR%, DR%, Stl%, Blk% and assist rate (the Glue guy label)', 'role', 'dirty work (OR%, DR%, Stl%, Blk% and assist rate together)'],
}};
const BDG_TIER = {{ 4: 'Hall of Fame', 3: 'Gold', 2: 'Silver', 1: 'Bronze' }};
const BDG_SHARE = {{ 3: '3%', 2: '7%', 1: '15%' }};
const BDG_RANK = {{ 3: 'top 10', 2: 'top 25', 1: 'top 50' }};
const BDG_HOF_GP = 20;   // HOF_MIN_GP
function __bdgText(code, tier, est, abbr) {{
  const b = BADGES[code];
  if (!b) return '';
  const e = est ? ' (estimated: his team\u2019s box scores have no real minutes, so this is from his per-game numbers)' : '';
  if (b[3] === 'conf') return (abbr ? abbr + ' ' : '') + b[1] + ': ' + b[2] + e;
  const lv = BDG_TIER[tier] + ' ' + b[1] + ': ';
  if (tier === 4) return lv + 'all-time top 3% in ' + b[4] + ' (every season since 2016-17 pooled, ' + BDG_HOF_GP + '+ games)' + e;
  if (b[3] === 'skill') return lv + 'top ' + BDG_SHARE[tier] + ' in the state in ' + b[2] + e;
  if (code === 'poy') return b[1] + ': the best player in his region by PRPG! and BPM blended' + e;
  if (code === 'allstate') return (tier === 3 ? 'All-State first team' : 'All-State honorable mention') + ' (24 first team, 14 honorable mention; PRPG! and BPM blended)' + e;
  if (code === 'allconf') return (tier === 3 ? 'All-Conference first team' : 'All-Conference second team') + ' (conference games; picks by his team\u2019s place in the conference standings)' + e;
  if (code === 'glue') return lv + b[2] + ' \u2014 ' + (tier === 3 ? 'all five' : tier === 2 ? 'four of the five' : 'three of the five') + e;
  return lv + BDG_RANK[tier] + ' in the state in ' + b[4] + e;
}}
var __bdgCache = null;
function __bdgOf(name, school) {{
  if (!BADGES) return null;
  const pool = activeFullPlayerData();
  if (!pool) return null;
  __bdgCache = __bdgCache || new WeakMap();
  let m = __bdgCache.get(pool);
  if (!m) {{ m = new Map(); pool.forEach(p => {{ if (p.bdg) m.set(p.name + '|' + p.school, p.bdg); }}); __bdgCache.set(pool, m); }}
  return m.get(name + '|' + school) || null;
}}
function __bdgIcons(name, school) {{
  const bs = (__bdgOf(name, school) || []).filter(b => b[1] >= 3);   // tables: Gold and Hall of Fame only
  return bs.length ? ' <span class="bdg-row">' + bs.map(([c, t, e, a]) => '<span class="bdg-e" title="' + __ppEsc(__bdgText(c, t, e, a)) + '">' + BADGES[c][0] + '</span>').join('') + '</span>' : '';
}}
function __bdgHex(code, tier, big, est, abbr) {{
  return '<span class="bdg-hex ' + ({{ 4: 'hof', 3: 'gold', 2: 'silver', 1: 'bronze' }})[tier] + (big ? ' big' : '') + '" title="' + __ppEsc(__bdgText(code, tier, est, abbr)) + '"><span>' + BADGES[code][0] + '</span></span>';
}}
function __ppBadges(dRow) {{
  const bs = dRow ? dRow.bdg : null;
  if (!bs || !bs.length) return '';
  return '<div class="bdg-pp">' + bs.slice().sort((a, b) => (BADGES[b[0]][3] === 'conf') - (BADGES[a[0]][3] === 'conf') || b[1] - a[1]).map(([c, t, e, a]) => '<span class="bdg-item">' + __bdgHex(c, t, false, e, a) + '<span>' + (BADGES[c][3] === 'conf' ? (a ? a + ' ' : '') : c === 'poy' ? '' : c === 'allconf' ? (t === 3 ? '1st Team ' : '2nd Team ') : t === 4 ? 'HoF ' : BDG_TIER[t] + ' ') + BADGES[c][1] + (e ? '<sup title="estimated from per-game numbers (no real minutes)">est.</sup>' : '') + '</span></span>').join('')
    + '<a href="#" onclick="ppBadgeGuide();return false" class="bdg-help">What badges mean</a></div>';
}}
function ppBadgeGuideClose() {{ const el = document.getElementById('bdg-guide'); if (el) el.remove(); }}
function ppBadgeGuide() {{
  let el = document.getElementById('bdg-guide');
  if (!el) {{ el = document.createElement('div'); el.id = 'bdg-guide'; document.body.appendChild(el); }}
  const hexes = c => [4, 3, 2, 1].map(t => __bdgHex(c, t, true)).join('');
  const lv = (k, txt) => '<span class="' + k + '">' + txt + '</span>';
  const sect = (title, kind, note) => '<h3>' + title + '</h3>' + (note ? '<p class="bdg-note">' + note + '</p>' : '')
    + Object.entries(BADGES).filter(([c, b]) => b[3] === kind).map(([c, b]) => '<div class="bdg-g-row"><span class="bdg-g-icons">'
      + (c === 'allconf' ? [3, 2].map(t => __bdgHex(c, t, true)).join('') : kind === 'conf' ? __bdgHex(c, 3, true) : c === 'allstate' ? [4, 3, 2].map(t => __bdgHex(c, t, true)).join('') : c === 'poy' ? __bdgHex(c, 3, true) : hexes(c)) + '<span class="bdg-g-e">' + b[0] + '</span></span><div><b>' + b[1] + '</b><div>'
      + (kind === 'skill' ? 'The state\u2019s best in ' + b[2] : b[2]) + '</div><div class="bdg-tiers">'
      + (kind === 'conf' ? lv('g', 'Gold') + ' one in each conference, named for it (WSC North Player of the Year)'
        : c === 'allconf' ? lv('g', 'Gold') + ' first team · ' + lv('s', 'Silver') + ' second team'
        : c === 'allstate' ? lv('h', 'HoF') + ' all-time top 3% · ' + lv('g', 'Gold') + ' first team (24) · ' + lv('s', 'Silver') + ' honorable mention (14)'
        : c === 'poy' ? lv('g', 'Gold') + ' one in the North, one in the South'
        : c === 'glue' ? lv('h', 'HoF') + ' all-time top 3% of glue seasons · ' + lv('g', 'Gold') + ' all five · ' + lv('s', 'Silver') + ' four · ' + lv('b', 'Bronze') + ' three'
        : lv('h', 'HoF') + ' all-time top 3% · ' + lv('g', 'Gold') + (kind === 'skill' ? ' top 3% · ' : ' top 10 · ')
          + lv('s', 'Silver') + (kind === 'skill' ? ' top 7% · ' : ' top 25 · ') + lv('b', 'Bronze') + (kind === 'skill' ? ' top 15%' : ' top 50'))
      + '</div></div></div>').join('');
  el.innerHTML = '<div class="bdg-guide-box"><button class="bdg-x" onclick="ppBadgeGuideClose()">\u00d7</button><h2>Player Badges</h2>'
    + '<p class="bdg-note">Badges mark what a player did best in that season, against every qualified player in the state (the leaderboard\u2019s minutes / games bar). Four levels: '
    + '<b>Bronze</b>, <b>Silver</b> and <b>Gold</b> rank him in this season; <b>Hall of Fame</b> is the best of the best: the all-time top 3% for that badge, '
    + 'every season since 2016-17 pooled together as if all those players were in one pool (not each season\u2019s top 3%), and only at ' + BDG_HOF_GP + '+ games, so a short hot stretch can\u2019t. Player pages show every level as hexagons; '
    + 'the tables show Gold and Hall of Fame as the emoji. Hover one for what it means.</p>'
    + '<p class="bdg-note">Teams whose box scores have no real minutes: their players qualify with half the team\u2019s games and 4+ points or 3+ rebounds a game, and the badges that need minutes come from per-game numbers placed on the same scale (Game Score for the ratings; rebounds, steals, blocks and assists a game for the rates). Those are marked <i>est.</i> and can\u2019t reach the Hall of Fame.</p>'
    + sect('Conference awards', 'conf', 'From conference games only; none for a conference until it has played conference games.') + sect('Ratings', 'rating') + sect('Skills', 'skill', 'Shooting badges use the percentage pulled toward the state\u2019s average by a few games\u2019 attempts, so a 9-for-15 start from three won\u2019t earn Sniper.') + sect('Roles', 'role')
    + '</div>';
  el.onclick = e => {{ if (e.target === el) el.remove(); }};
}}

let activeTeamData = TEAM_DATA;
let activeLeagueAvg = LEAGUE_AVG;
let activeSeason = '2627';
let confMode = false;
let currentTeamMode = 'advanced';

// Filter configuration
const CONF_SECTIONS = {_jc(CONF_REGION)};
const ALL_CONFS = {_jc(sorted(CONF_REGION))};
const TEAMS_BY_CONF = {_jc({c: sorted(info["teams"]) for c, info in CONFERENCES.items()})};
// Members with no team that season (ccc_config.NO_TEAM), by season key: left out of that season's team filter.
// 2026-27 rosters typed in from the teams' sites (season_rosters.py): [num, name, pos, ht, yr], shown on Team Stats
// for a team with no player stats yet.
const PRESEASON_ROSTERS = {_jc({t: [[r["num"], r["name"], r["pos"], r["ht"], r["yr"]] for r in rs] for t, rs in _season_rosters.load().items()})};
// 2026-27 season schedules (load_season_schedules): [date, opp, canonical opp, loc, conf, time, notes, host, tournament].
const SEASON_SCHEDULES = {{ '2627': {_jc(load_season_schedules("2026-27"))} }};
const NO_TEAM = {_jc({k[2:4] + k[5:7]: sorted(v) for k, v in _NO_TEAM.items()})};

let curRegion = 'All';
let selConfs = new Set();   // empty = All
let selTeams = new Set();   // empty = All
let chartFilterConference = 'All';
let chartFilterTeam = 'All';
let chartRegion = 'Both';   // charts-only region filter: Both / South / North
let chartFocusConference = 'All';
let chartFocusTeam = 'All';
let chartMode = 'individual';
let chartStatsScope = 'full';
let chartPreset = '';
let chartXMetric = 'tpp';
let chartYMetric = 'tpa_rate';
let chartAnimateNext = false;

function togglePanel(id) {{
  const panel = document.getElementById(id + '-panel');
  document.querySelectorAll('.ms-panel.open').forEach(p => {{ if (p.id !== id + '-panel') p.classList.remove('open'); }});
  panel.classList.toggle('open');
}}
document.addEventListener('click', e => {{
  if (!__closest(e.target, '.multi-select')) document.querySelectorAll('.ms-panel.open').forEach(p => p.classList.remove('open'));
}});

function buildConfPanel() {{
  const panel = document.getElementById('ms-conf-panel');
  panel.innerHTML = '';
  const available = ALL_CONFS.filter(c => curRegion === 'All' || CONF_SECTIONS[c] === curRegion);
  available.forEach(c => {{
    const lbl = document.createElement('label');
    const cb = document.createElement('input'); cb.type = 'checkbox'; cb.value = c;
    cb.checked = selConfs.has(c);
    cb.addEventListener('change', () => {{ if (cb.checked) selConfs.add(c); else selConfs.delete(c); onConfsChanged(); }});
    lbl.appendChild(cb); lbl.appendChild(document.createTextNode(c)); panel.appendChild(lbl);
  }});
  // prune stale
  selConfs.forEach(c => {{ if (!available.includes(c)) selConfs.delete(c); }});
  updateMsBtn('ms-conf', selConfs);
}}

function buildTeamPanel() {{
  const panel = document.getElementById('ms-team-panel');
  panel.innerHTML = '';
  const validConfs = selConfs.size > 0 ? [...selConfs] : ALL_CONFS.filter(c => curRegion === 'All' || CONF_SECTIONS[c] === curRegion);
  const available = [];
  const noTeam = NO_TEAM[activeSeason] || [];
  validConfs.forEach(c => {{ (TEAMS_BY_CONF[c] || []).forEach(t => {{ if (!noTeam.includes(t)) available.push(t); }}); }});
  available.forEach(t => {{
    const lbl = document.createElement('label');
    const cb = document.createElement('input'); cb.type = 'checkbox'; cb.value = t;
    cb.checked = selTeams.has(t);
    cb.addEventListener('change', () => {{ if (cb.checked) selTeams.add(t); else selTeams.delete(t); onTeamsChanged(); }});
    lbl.appendChild(cb); lbl.appendChild(document.createTextNode(t)); panel.appendChild(lbl);
  }});
  // prune stale
  selTeams.forEach(t => {{ if (!available.includes(t)) selTeams.delete(t); }});
  updateMsBtn('ms-team', selTeams);
}}

function updateMsBtn(id, set) {{
  const btn = document.querySelector('#' + id + ' .ms-btn');
  if (set.size === 0) btn.textContent = 'All';
  else if (set.size === 1) btn.textContent = [...set][0];
  else btn.textContent = set.size + ' selected';
}}

function onRegionChange() {{
  const checked = document.querySelector('input[name="region"]:checked');
  curRegion = checked ? checked.value : 'All';
  const btn = document.querySelector('#ms-region .ms-btn');
  btn.textContent = curRegion;
  document.getElementById('ms-region-panel').classList.remove('open');
  buildConfPanel();
  buildTeamPanel();
  applyFilters();
}}

function onConfsChanged() {{
  updateMsBtn('ms-conf', selConfs);
  buildTeamPanel();
  applyFilters();
}}

function onTeamsChanged() {{
  updateMsBtn('ms-team', selTeams);
  applyFilters();
}}

function getFilteredPlayers() {{
  return activeData.filter(p => {{
    if (p.q === 0) return false;  // sub-30% players: loaded for comps, hidden from leaderboard
    if (curRegion !== 'All' && p.region !== curRegion) return false;
    if (selConfs.size > 0 && !selConfs.has(p.conference)) return false;
    if (selTeams.size > 0 && !selTeams.has(p.school)) return false;
    if (sortCol === 'tpp' && p.tpa <= 10) return false;
    return true;
  }});
}}

function getFilteredTeams() {{
  return activeTeamData.filter(t => {{
    if (curRegion !== 'All' && t.region !== curRegion) return false;
    if (selConfs.size > 0 && !selConfs.has(t.conference)) return false;
    if (selTeams.size > 0 && !selTeams.has(t.team)) return false;
    return true;
  }});
}}

function chartSeasonLabel() {{
  return activeSeason === '1617' ? '2016-17' : activeSeason === '1718' ? '2017-18' : activeSeason === '1819' ? '2018-19' : activeSeason === '1920' ? '2019-20' : activeSeason === '2122' ? '2021-22' : activeSeason === '2223' ? '2022-23' : activeSeason === '2324' ? '2023-24' : activeSeason === '2425' ? '2024-25' : activeSeason === '2526' ? '2025-26' : '2026-27';
}}

function activeFullTeamData() {{
  return activeSeason === '1617' ? TEAM_DATA_1617 : activeSeason === '1718' ? TEAM_DATA_1718
    : activeSeason === '1819' ? TEAM_DATA_1819
    : activeSeason === '1920' ? TEAM_DATA_1920
    : activeSeason === '2122' ? TEAM_DATA_2021
    : activeSeason === '2223' ? TEAM_DATA_2022
    : activeSeason === '2324' ? TEAM_DATA_2023
    : activeSeason === '2425' ? TEAM_DATA_2024
    : activeSeason === '2526' ? TEAM_DATA_2025
    : TEAM_DATA;
}}

function activeFullPlayerData() {{
  return activeSeason === '1617' ? DATA_1617 : activeSeason === '1718' ? DATA_1718
    : activeSeason === '1819' ? DATA_1819
    : activeSeason === '1920' ? DATA_1920
    : activeSeason === '2122' ? DATA_2021
    : activeSeason === '2223' ? DATA_2022
    : activeSeason === '2324' ? DATA_2023
    : activeSeason === '2425' ? DATA_2024
    : activeSeason === '2526' ? DATA_2025
    : DATA;
}}

function activeConferencePlayerData() {{
  return activeSeason === '1617' ? CONF_DATA_1617 : activeSeason === '1718' ? CONF_DATA_1718
    : activeSeason === '1819' ? CONF_DATA_1819
    : activeSeason === '1920' ? CONF_DATA_1920
    : activeSeason === '2122' ? CONF_DATA_2021
    : activeSeason === '2223' ? CONF_DATA_2022
    : activeSeason === '2324' ? CONF_DATA_2023
    : activeSeason === '2425' ? CONF_DATA_2024
    : activeSeason === '2526' ? CONF_DATA_2025
    : CONF_DATA;
}}

function activeConferenceTeamData() {{
  return activeSeason === '1617' ? CONF_TEAM_DATA_1617 : activeSeason === '1718' ? CONF_TEAM_DATA_1718
    : activeSeason === '1819' ? CONF_TEAM_DATA_1819
    : activeSeason === '1920' ? CONF_TEAM_DATA_1920
    : activeSeason === '2122' ? CONF_TEAM_DATA_2021
    : activeSeason === '2223' ? CONF_TEAM_DATA_2022
    : activeSeason === '2324' ? CONF_TEAM_DATA_2023
    : activeSeason === '2425' ? CONF_TEAM_DATA_2024
    : activeSeason === '2526' ? CONF_TEAM_DATA_2025
    : CONF_TEAM_DATA;
}}

// Box-derived subset scopes are computed for the current season only.
const CHART_SPLIT_SCOPES = {{ wins: 1,losses: 1,home: 1,away: 1,neutral: 1,away_neutral: 1,conf_wins: 1,conf_losses: 1,conf_home: 1,conf_away: 1,nonconf: 1,nonconf_wins: 1,nonconf_losses: 1,q1a: 1,q1: 1,q2: 1,q12: 1,q3: 1,q4: 1 }};
const CHART_SUBSET_SCOPES = Object.assign({{ last5: 1, last10: 1, playoffs: 1 }}, CHART_SPLIT_SCOPES);
// Chart game splits, lazy per season: season_data/splits_<key>.js (__installSplits) = {{split: {{t: teams, p: players}}}}
var SPLIT_DATA = {{}};
const __splitWaiters = {{}};
function __installSplits(key, d) {{
  const out = {{}};
  Object.keys(d).forEach(k => {{
    const t = __unpack(d[k].t), p = __unpack(d[k].p), by = {{}};
    t.forEach(r => {{ by[r.team] = r; }});
    p.forEach(r => {{ const tr = by[r.school]; if (tr) {{ r.region = tr.region; r.conference = tr.conference; }} }});
    out[k] = {{ t, p }};
  }});
  SPLIT_DATA[key] = out;
}}
function ensureSplits(key, cb) {{
  if (SPLIT_DATA[key]) {{ cb(); return; }}
  if (__splitWaiters[key]) {{ __splitWaiters[key].push(cb); return; }}
  __splitWaiters[key] = [cb];
  const f = 'season_data/splits_' + key + '.js', sc = document.createElement('script');
  sc.src = f + __sdv(f);
  const done = () => {{ if (!SPLIT_DATA[key]) SPLIT_DATA[key] = {{}}; const w = __splitWaiters[key] || []; delete __splitWaiters[key]; w.forEach(g => g()); }};
  sc.onload = done;
  sc.onerror = () => {{ console.error('Split data file missing: ' + f); done(); }};
  document.head.appendChild(sc);
}}
function chartSplitRows(which) {{
  const d = (SPLIT_DATA[activeSeason] || {{}})[chartStatsScope];
  return d ? d[which] : [];
}}
function chartScopeLabel() {{
  return chartStatsScope === 'conference' ? 'Conference Only'
    : chartStatsScope === 'last5' ? 'Last 5 Games'
    : chartStatsScope === 'last10' ? 'Last 10 Games'
    : chartStatsScope === 'playoffs' ? 'Playoffs'
    : CHART_SPLIT_SCOPES[chartStatsScope] ? __splitLabel(chartStatsScope) : 'Full Season';
}}
// Subset data: current season is in-scope consts (inline); historical seasons are
// window globals suffixed _<key> (lazy-loaded with the season file).
function _subsetVar(prefix) {{
  if (activeSeason === '2627') {{
    const m = {{ LAST5_TEAM_DATA, LAST10_TEAM_DATA, PLAYOFF_TEAM_DATA, LAST5_DATA, LAST10_DATA, PLAYOFF_DATA }};
    return m[prefix] || null;
  }}
  return window[prefix + '_' + activeSeason] || null;
}}
function chartSubsetTeamData() {{
  if (CHART_SPLIT_SCOPES[chartStatsScope]) return chartSplitRows('t');
  const p = chartStatsScope === 'last5' ? 'LAST5_TEAM_DATA'
    : chartStatsScope === 'last10' ? 'LAST10_TEAM_DATA'
    : chartStatsScope === 'playoffs' ? 'PLAYOFF_TEAM_DATA' : null;
  return p ? _subsetVar(p) : null;
}}
function chartSubsetPlayerData() {{
  if (CHART_SPLIT_SCOPES[chartStatsScope]) return chartSplitRows('p');
  const p = chartStatsScope === 'last5' ? 'LAST5_DATA'
    : chartStatsScope === 'last10' ? 'LAST10_DATA'
    : chartStatsScope === 'playoffs' ? 'PLAYOFF_DATA' : null;
  return p ? _subsetVar(p) : null;
}}

function chartPlayerDataSource() {{
  let src = null;
  if (CHART_SUBSET_SCOPES[chartStatsScope]) src = chartSubsetPlayerData();
  if (!src) src = chartStatsScope === 'conference' ? activeConferencePlayerData() : activeFullPlayerData();
  return src.filter(p => p.q !== 0);  // exclude sub-threshold players from charts
}}

function chartTeamDataSource() {{
  if (CHART_SUBSET_SCOPES[chartStatsScope]) {{ const d = chartSubsetTeamData(); if (d) return d; }}
  return chartStatsScope === 'conference' ? activeConferenceTeamData() : activeFullTeamData();
}}

// One letter per name and per hyphen piece, suffixes dropped: John Paul Ozumba -> JPO, Jaxon Rous-Smith -> JRS,
// Ti-Zyooh Florencia -> TZF, Dwayne Boston Jr. -> DB. More than 3 pieces: the first and the last two.
function chartInitials(name) {{
  const parts = String(name || '').replace(/,/g, ' ').replace(/\\s+(Jr|Sr|II|III|IV|V)\\.?\\s*$/i, '').trim()
    .split(/[\\s\u2010-\u2015-]+/).filter(Boolean);
  if (parts.length === 0) return '';
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  const ini = parts.map(w => w[0]);
  return (ini.length > 3 ? [ini[0], ...ini.slice(-2)] : ini).join('').toUpperCase();
}}

function chartTextColor(hex) {{
  const fallback = '#ffffff';
  if (!hex || !/^#?[0-9a-f]{{6}}$/i.test(hex)) return fallback;
  const clean = hex.replace('#', '');
  const r = parseInt(clean.slice(0, 2), 16);
  const g = parseInt(clean.slice(2, 4), 16);
  const b = parseInt(clean.slice(4, 6), 16);
  return (r * 0.299 + g * 0.587 + b * 0.114) > 160 ? '#111111' : '#ffffff';
}}

// null/undefined -> NaN so unplottable players drop out of charts entirely
// (Number(null) is 0, which would plot at the axis floor). Ratings also treat
// exact 0 as missing: the analytics emit 0.0 for degenerate/no-data cases.
function __cnum(v) {{
  return v == null ? NaN : Number(v);
}}
function __crating(v) {{
  const n = __cnum(v);
  return n === 0 ? NaN : n;
}}

const CHART_METRICS = {{
  tpp: {{ label: '3-Point Percentage', short: '3P%', unit: '%', value: p => __cnum(p.tpp), tickStep: 5 }},
  tpa_rate: {{ label: 'Three Point Attempt Rate', short: '3PA Rate', unit: '%', value: p => {{ const fga = Number(p.fga || 0); return fga > 0 ? Number(p.tpa || 0) / fga * 100 : NaN; }}, tickStep: 10 }},
  ts_pct: {{ label: 'True Shooting Percentage', short: 'TS%', unit: '%', value: p => __cnum(p.ts_pct), tickStep: 5 }},
  rts: {{ label: 'Relative True Shooting (vs league)', short: 'rTS%', unit: '', value: p => __cnum(boxRate(p, 'rts')), tickStep: 5 }},
  tsadd: {{ label: 'True Shooting Added / 100 Poss', short: 'TSAdd/100', unit: '', value: p => __cnum(boxRate(p, 'tsadd')), tickStep: 2 }},
  tp_rts: {{ label: '3-Point Relative True Shooting', short: '3P rTS%', unit: '', value: p => __cnum(boxRate(p, 'tp_rts')), tickStep: 5 }},
  shots100: {{ label: 'True Shot Attempts / 100 Poss', short: 'SHOTS/100', unit: '', value: p => __cnum(boxRate(p, 'shots100')), tickStep: 5 }},
  stl100: {{ label: 'Steals / 100 Poss', short: 'STL/100', unit: '', value: p => __cnum(boxRate(p, 'stl100')), tickStep: 1 }},
  blk100: {{ label: 'Blocks / 100 Poss', short: 'BLK/100', unit: '', value: p => __cnum(boxRate(p, 'blk100')), tickStep: 1 }},
  usage_pct: {{ label: 'Usage Percentage', short: '%Poss', unit: '%', value: p => __cnum(p.usage_pct), tickStep: 5 }},
  efg_pct: {{ label: 'Effective FG Percentage', short: 'eFG%', unit: '%', value: p => __cnum(p.efg_pct), tickStep: 5 }},
  twop: {{ label: 'Two Point Percentage', short: '2P%', unit: '%', value: p => __cnum(p.twop), tickStep: 5 }},
  ftp: {{ label: 'Free Throw Percentage', short: 'FT%', unit: '%', value: p => __cnum(p.ftp), tickStep: 10 }},
  ft_rate: {{ label: 'Free Throw Rate', short: 'FT Rate', unit: '', value: p => __cnum(p.ft_rate), tickStep: 10 }},
  ind_ortg: {{ label: 'Offensive Rating', short: 'ORtg', unit: '', value: p => __crating(p.ind_ortg), tickStep: 10 }},
  porp: {{ label: 'PORPAGATU!', short: 'PRPG!', unit: '', value: p => __cnum(p.porp), tickStep: 1 }},
  ind_drtg: {{ label: 'Defensive Rating', short: 'DRtg', unit: '', value: p => __crating(p.ind_drtg), tickStep: 10, lowerBetter: true }},
  min_pct: {{ label: 'Minutes Percentage', short: '%Min', unit: '%', value: p => __cnum(p.min_pct), tickStep: 10 }},
  ast_rate: {{ label: 'Assist Rate', short: 'ARate', unit: '%', value: p => __cnum(p.ast_rate), tickStep: 5 }},
  tov_pct: {{ label: 'Turnover Percentage', short: 'TO%', unit: '%', value: p => __cnum(p.tov_pct), tickStep: 5, lowerBetter: true }},
  oreb_pct: {{ label: 'Offensive Rebound Percentage', short: 'OREB%', unit: '%', value: p => __cnum(p.oreb_pct), tickStep: 5 }},
  dreb_pct: {{ label: 'Defensive Rebound Percentage', short: 'DREB%', unit: '%', value: p => __cnum(p.dreb_pct), tickStep: 5 }},
  stl_pct: {{ label: 'Steal Percentage', short: 'Stl%', unit: '%', value: p => __cnum(p.stl_pct), tickStep: 2 }},
  blk_pct: {{ label: 'Block Percentage', short: 'Blk%', unit: '%', value: p => __cnum(p.blk_pct), tickStep: 2 }},
  bpm: {{ label: 'BPM 2.0', short: 'BPM', unit: '', value: p => __cnum(p.bpm), tickStep: 2 }},
  per: {{ label: 'Player Efficiency Rating', short: 'PER', unit: '', value: p => __cnum(p.per), tickStep: 5 }},
  ws: {{ label: 'Win Shares', short: 'WS', unit: '', value: p => __cnum(p.ws), tickStep: 2 }},
  ows: {{ label: 'Offensive Win Shares', short: 'OWS', unit: '', value: p => __cnum(p.ows), tickStep: 2 }},
  dws: {{ label: 'Defensive Win Shares', short: 'DWS', unit: '', value: p => __cnum(p.dws), tickStep: 1 }},
  ws40: {{ label: 'Win Shares / 40', short: 'WS/40', unit: '', value: p => __cnum(p.ws40), tickStep: 0.1 }},
  // ── Per-game counting stats ──
  ppg: {{ label: 'Points / Game', short: 'PPG', unit: '', value: p => __cnum(p.ppg), tickStep: 5 }},
  rpg: {{ label: 'Rebounds / Game', short: 'RPG', unit: '', value: p => __cnum(p.rpg), tickStep: 2 }},
  orpg: {{ label: 'Off Rebounds / Game', short: 'OREB', unit: '', value: p => __cnum(p.orpg), tickStep: 1 }},
  drpg: {{ label: 'Def Rebounds / Game', short: 'DREB', unit: '', value: p => __cnum(p.drpg), tickStep: 1 }},
  apg: {{ label: 'Assists / Game', short: 'APG', unit: '', value: p => __cnum(p.apg), tickStep: 1 }},
  spg: {{ label: 'Steals / Game', short: 'SPG', unit: '', value: p => __cnum(p.spg), tickStep: 0.5 }},
  bpg: {{ label: 'Blocks / Game', short: 'BPG', unit: '', value: p => __cnum(p.bpg), tickStep: 0.5 }},
  topg: {{ label: 'Turnovers / Game', short: 'TO', unit: '', value: p => __cnum(p.topg), tickStep: 1, lowerBetter: true }},
  mpg: {{ label: 'Minutes / Game', short: 'MPG', unit: '', value: p => __cnum(p.mpg), tickStep: 5 }},
  gs: {{ label: 'Games Started', short: 'GS', unit: '', value: p => __cnum(p.gs), tickStep: 5 }},
  shot_pct: {{ label: 'Shot Percentage', short: '%Shots', unit: '%', value: p => __cnum(p.shot_pct), tickStep: 5 }},
  // ── Per-40 counting stats (per-game scaled to 40 minutes) ──
  pts40: {{ label: 'Points / 40', short: 'Pts/40', unit: '', value: p => __per40(p, 'ppg'), tickStep: 5 }},
  reb40: {{ label: 'Rebounds / 40', short: 'Reb/40', unit: '', value: p => __per40(p, 'rpg'), tickStep: 2 }},
  ast40: {{ label: 'Assists / 40', short: 'Ast/40', unit: '', value: p => __per40(p, 'apg'), tickStep: 1 }},
  stl40: {{ label: 'Steals / 40', short: 'Stl/40', unit: '', value: p => __per40(p, 'spg'), tickStep: 0.5 }},
  blk40: {{ label: 'Blocks / 40', short: 'Blk/40', unit: '', value: p => __per40(p, 'bpg'), tickStep: 0.5 }},
  to40: {{ label: 'Turnovers / 40', short: 'TO/40', unit: '', value: p => __per40(p, 'topg'), tickStep: 1, lowerBetter: true }},
  // ── Ratios & fouls ──
  ast_tov: {{ label: 'Assist / Turnover Ratio', short: 'AST/TO', unit: '', value: p => {{ const t = Number(p.topg || 0); return t > 0 ? Number(p.apg || 0) / t : NaN; }}, tickStep: 0.5 }},
  stl_tov: {{ label: 'Steal / Turnover Ratio', short: 'STL/TO', unit: '', value: p => {{ const t = Number(p.topg || 0); return t > 0 ? Number(p.spg || 0) / t : NaN; }}, tickStep: 0.25 }},
  fc_per_40: {{ label: 'Fouls Committed / 40', short: 'FC/40', unit: '', value: p => __cnum(p.fc_per_40), tickStep: 1, lowerBetter: true }},
  fd_per_40: {{ label: 'Fouls Drawn / 40', short: 'FD/40', unit: '', value: p => __cnum(p.fd_per_40), tickStep: 1 }},
  opf40: {{ label: 'Offensive Fouls / 40', short: 'OPF/40', unit: '', value: p => p.fc_per_40 != null ? Number(p.fc_per_40) * 0.163 : NaN, tickStep: 0.2, lowerBetter: true }},
  dpf40: {{ label: 'Defensive Fouls / 40', short: 'DPF/40', unit: '', value: p => p.fc_per_40 != null ? Number(p.fc_per_40) * 0.837 : NaN, tickStep: 1 }},
  hakeem: {{ label: 'Hakeem % (Stl% + Blk%)', short: 'Hakeem%', unit: '%', value: p => (p.stl_pct != null && p.blk_pct != null) ? Number(p.stl_pct) + Number(p.blk_pct) : NaN, tickStep: 2 }}
}};
function __per40(p, pgKey) {{
  const mpg = Number(p.mpg || 0);
  // Per-40 requires trustworthy minutes data. p.fm === 1 flags a "false minutes"
  // team (fewer than 18 clean box scores / fake minutes), where mpg is unreliable
  // and per-40 explodes (e.g. 20 pts in 1 min -> 800/40). Restrict those out.
  if (Number(p.fm) !== 0) return NaN;
  return mpg > 0 ? Number(p[pgKey] || 0) * 40 / mpg : NaN;
}}
const CHART_METRIC_ORDER = ['tpp','tpa_rate','tp_rts','ts_pct','rts','tsadd','shots100','usage_pct','shot_pct','efg_pct','twop','ftp','ft_rate','ind_ortg','ind_drtg','porp','bpm','per','ws','ows','dws','ws40','min_pct','mpg','gs','ast_rate','tov_pct','oreb_pct','dreb_pct','stl_pct','blk_pct','stl100','blk100','ppg','rpg','orpg','drpg','apg','spg','bpg','topg','pts40','reb40','ast40','stl40','blk40','to40','ast_tov','stl_tov','fc_per_40','fd_per_40','opf40','dpf40','hakeem'];
const TEAM_CHART_METRICS = {{
  ortg: {{ label: 'Offensive Rating', short: 'ORtg', unit: '', value: t => Number(t.ortg), tickStep: 5 }},
  drtg: {{ label: 'Defensive Rating', short: 'DRtg', unit: '', value: t => Number(t.drtg), tickStep: 5, lowerBetter: true }},
  net_rtg: {{ label: 'Net Rating', short: 'Net', unit: '', value: t => Number(t.net_rtg), tickStep: 5 }},
  tempo: {{ label: 'Tempo', short: 'Tempo', unit: '', value: t => Number(t.tempo), tickStep: 5 }},
  ts_pct: {{ label: 'True Shooting Percentage', short: 'TS%', unit: '%', value: t => Number(t.ts_pct), tickStep: 5 }},
  efg_pct: {{ label: 'Effective FG Percentage', short: 'eFG%', unit: '%', value: t => Number(t.efg_pct), tickStep: 5 }},
  twop: {{ label: 'Two Point Percentage', short: '2P%', unit: '%', value: t => Number(t.twop), tickStep: 5 }},
  tpp: {{ label: 'Three Point Percentage', short: '3P%', unit: '%', value: t => Number(t.tpp), tickStep: 5 }},
  ftp: {{ label: 'Free Throw Percentage', short: 'FT%', unit: '%', value: t => Number(t.ftp), tickStep: 5 }},
  ast_pct: {{ label: 'Assist Percentage', short: 'AST%', unit: '%', value: t => Number(t.ast_pct), tickStep: 5 }},
  tov_pct: {{ label: 'Turnover Percentage', short: 'TOV%', unit: '%', value: t => Number(t.tov_pct), tickStep: 5, lowerBetter: true }},
  nst_pct: {{ label: 'Non-Steal Turnover Percentage', short: 'NST%', unit: '%', value: t => Number(t.possessions) > 0 ? Math.max(Number(t.topg) - Number(t.opp_spg), 0) / Number(t.possessions) * 100 : NaN, tickStep: 2, lowerBetter: true }},
  oreb_pct: {{ label: 'Offensive Rebound Percentage', short: 'OREB%', unit: '%', value: t => Number(t.oreb_pct), tickStep: 5 }},
  dreb_pct: {{ label: 'Defensive Rebound Percentage', short: 'DREB%', unit: '%', value: t => Number(t.dreb_pct), tickStep: 5 }},
  ft_rate: {{ label: 'Free Throw Rate', short: 'FT Rate', unit: '', value: t => Number(t.ft_rate), tickStep: 5 }},
  tpa_pct: {{ label: 'Three Point Attempt Rate', short: '3PAr', unit: '%', value: t => Number(t.tpa_pct), tickStep: 5 }},
  stl_pct: {{ label: 'Steal Percentage', short: 'STL%', unit: '%', value: t => Number(t.stl_pct), tickStep: 2 }},
  blk_pct: {{ label: 'Block Percentage', short: 'BLK%', unit: '%', value: t => Number(t.blk_pct), tickStep: 2 }},
  opp_ts_pct: {{ label: 'Opponent True Shooting Percentage', short: 'Opp TS%', unit: '%', value: t => Number(t.opp_ts_pct), tickStep: 5, lowerBetter: true }},
  opp_efg_pct: {{ label: 'Opponent Effective FG Percentage', short: 'Opp eFG%', unit: '%', value: t => Number(t.opp_efg_pct), tickStep: 5, lowerBetter: true }},
  opp_twop: {{ label: 'Opponent Two Point Percentage', short: 'Opp 2P%', unit: '%', value: t => Number(t.opp_twop), tickStep: 5, lowerBetter: true }},
  opp_tpp: {{ label: 'Opponent Three Point Percentage', short: 'Opp 3P%', unit: '%', value: t => Number(t.opp_tpp), tickStep: 5, lowerBetter: true }},
  opp_ftp: {{ label: 'Opponent Free Throw Percentage', short: 'Opp FT%', unit: '%', value: t => Number(t.opp_ftp), tickStep: 5, lowerBetter: true }},
  opp_ast_pct: {{ label: 'Opponent Assist Percentage', short: 'Opp AST%', unit: '%', value: t => Number(t.possessions) > 0 ? Number(t.opp_apg || 0) / Number(t.possessions) * 100 : NaN, tickStep: 5, lowerBetter: true }},
  opp_tov_pct: {{ label: 'Opponent Turnover Percentage', short: 'Opp TOV%', unit: '%', value: t => Number(t.opp_tov_pct), tickStep: 5 }},
  opp_nst_pct: {{ label: 'Opponent Non-Steal Turnover Percentage', short: 'Opp NST%', unit: '%', value: t => Number(t.possessions) > 0 ? Math.max(Number(t.opp_topg) - Number(t.spg), 0) / Number(t.possessions) * 100 : NaN, tickStep: 2 }},
  opp_oreb_pct: {{ label: 'Opponent Offensive Rebound Percentage', short: 'Opp OREB%', unit: '%', value: t => 100 - Number(t.dreb_pct), tickStep: 5, lowerBetter: true }},
  opp_dreb_pct: {{ label: 'Opponent Defensive Rebound Percentage', short: 'Opp DREB%', unit: '%', value: t => 100 - Number(t.oreb_pct), tickStep: 5, lowerBetter: true }},
  opp_ft_rate: {{ label: 'Opponent Free Throw Rate', short: 'Opp FT Rate', unit: '', value: t => Number(t.opp_ft_rate), tickStep: 5, lowerBetter: true }},
  opp_tpa_pct: {{ label: 'Opponent Three Point Attempt Rate', short: 'Opp 3PAr', unit: '%', value: t => Number(t.opp_tpa_pct), tickStep: 5, lowerBetter: true }},
  opp_stl_pct: {{ label: 'Opponent Steal Percentage', short: 'Opp STL%', unit: '%', value: t => Number(t.possessions) > 0 ? Number(t.opp_spg || 0) / Number(t.possessions) * 100 : NaN, tickStep: 2, lowerBetter: true }},
  opp_blk_pct: {{ label: 'Opponent Block Percentage', short: 'Opp BLK%', unit: '%', value: t => Number((t.totals || {{}}).FGA || 0) > 0 ? Number(t.opp_bpg || 0) / Number((t.totals || {{}}).FGA) * 100 : NaN, tickStep: 2, lowerBetter: true }},
  bench_pts: {{ label: 'Bench Points (total)', short: 'Bench Pts', unit: '', value: t => Number(t.bench_pts), tickStep: 50 }},
  bench_ppg: {{ label: 'Bench Points / Game', short: 'Bench/G', unit: '', value: t => Number(t.bench_ppg), tickStep: 2 }},
  bench_pct: {{ label: 'Bench Points %', short: 'Bench%', unit: '%', value: t => Number(t.bench_pct), tickStep: 5 }},
  bench_per100: {{ label: 'Bench Points / 100 Poss', short: 'Bench/100', unit: '', value: t => Number(t.bench_per100), tickStep: 2 }},
  bench_per40: {{ label: 'Bench Points / 40 Min (projected, clean games)', short: 'Bench/40', unit: '', value: t => t.bench_per40 == null ? NaN : Number(t.bench_per40), tickStep: 2 }}
}};
const TEAM_CHART_METRIC_ORDER = ['ortg','drtg','net_rtg','tempo','ts_pct','efg_pct','twop','tpp','ftp','ast_pct','tov_pct','nst_pct','oreb_pct','dreb_pct','ft_rate','tpa_pct','stl_pct','blk_pct','opp_ts_pct','opp_efg_pct','opp_twop','opp_tpp','opp_ftp','opp_ast_pct','opp_tov_pct','opp_nst_pct','opp_oreb_pct','opp_dreb_pct','opp_ft_rate','opp_tpa_pct','opp_stl_pct','opp_blk_pct','bench_pts','bench_ppg','bench_pct','bench_per100','bench_per40'];
// Generate the full box-score-derived team metric universe (CBB-Analytics style):
// every counting stat as Team /Game, Opponent /Game, Differential, and /100 Poss,
// plus FG%/ratios/SOS extras. Keeps the curated rate stats above at the top.
(function() {{
  const T = TEAM_CHART_METRICS, ORD = TEAM_CHART_METRIC_ORDER;
  const gp = t => Math.max(Number(t.gp) || 1, 1);
  const sh = (o, k) => Number((o || {{}})[k]) || 0;
  // [key, label, team per-game getter, opp per-game getter, lowerBetter, tickStep]
  const C = [
    ['pts','Points', t=>Number(t.ppg), t=>Number(t.opp_ppg), false, 5],
    ['reb','Rebounds', t=>Number(t.rpg), t=>Number(t.opp_rpg), false, 3],
    ['oreb','Offensive Rebounds', t=>Number(t.orebpg), t=>Number(t.opp_orebpg), false, 2],
    ['dreb','Defensive Rebounds', t=>Number(t.drebpg), t=>Number(t.opp_drebpg), false, 3],
    ['ast','Assists', t=>Number(t.apg), t=>Number(t.opp_apg), false, 2],
    ['stl','Steals', t=>Number(t.spg), t=>Number(t.opp_spg), false, 1],
    ['blk','Blocks', t=>Number(t.bpg), t=>Number(t.opp_bpg), false, 1],
    ['tov','Turnovers', t=>Number(t.topg), t=>Number(t.opp_topg), true, 2],
    ['pf','Personal Fouls', t=>Number(t.pfpg), t=>Number(t.opp_pfpg), true, 2],
    ['fgm','FGs Made', t=>sh(t.totals,'FGM')/gp(t), t=>sh(t.opp_totals,'FGM')/gp(t), false, 3],
    ['fga','FG Attempts', t=>sh(t.totals,'FGA')/gp(t), t=>sh(t.opp_totals,'FGA')/gp(t), false, 3],
    ['tpm','Threes Made', t=>sh(t.totals,'3PM')/gp(t), t=>sh(t.opp_totals,'3PM')/gp(t), false, 1],
    ['tpa','Three Attempts', t=>sh(t.totals,'3PA')/gp(t), t=>sh(t.opp_totals,'3PA')/gp(t), false, 2],
    ['ftm','FTs Made', t=>sh(t.totals,'FTM')/gp(t), t=>sh(t.opp_totals,'FTM')/gp(t), false, 2],
    ['fta','FT Attempts', t=>sh(t.totals,'FTA')/gp(t), t=>sh(t.opp_totals,'FTA')/gp(t), false, 2],
  ];
  const reg = (key, label, short, value, unit, tickStep, lowerBetter) => {{
    if (T[key]) return;
    T[key] = {{ label, short, unit: unit || '', value, tickStep: tickStep || 5, lowerBetter: !!lowerBetter }};
    ORD.push(key);
  }};
  for (const row of C) {{
    const k = row[0], lab = row[1], tpg = row[2], opg = row[3], lb = row[4], ts = row[5];
    reg(k + '_pg', lab + ' / Game', lab + '/G', tpg, '', ts, lb);
    reg('opp_' + k + '_pg', 'Opponent ' + lab + ' / Game', 'Opp ' + lab + '/G', opg, '', ts, !lb);
    reg(k + '_diff', lab + ' Differential', lab + ' Diff', t => tpg(t) - opg(t), '', ts, lb);
    reg(k + '_p100', lab + ' / 100 Poss', lab + '/100', t => {{ const p = Number(t.possessions); return p > 0 ? tpg(t) / p * 100 : NaN; }}, '', ts, lb);
  }}
  // shooting %s, ratios, schedule strength not already in the curated set
  reg('fgp', 'Field Goal Percentage', 'FG%', t => Number(t.fgp), '%', 5, false);
  reg('opp_fgp', 'Opponent Field Goal Percentage', 'Opp FG%', t => Number(t.opp_fgp), '%', 5, true);
  reg('ast_tov', 'Assist-to-Turnover Ratio', 'AST/TO', t => Number(t.ast_tov), '', 1, false);
  reg('stl_to', 'Steals-to-Opp-TO Ratio', 'STL/TO', t => Number(t.stl_to), '', 1, false);
  reg('ast_ratio', 'Assist Ratio', 'AST Ratio', t => Number(t.ast_ratio), '', 5, false);
  reg('sos', 'Strength of Schedule', 'SOS', t => Number(t.sos), '', 2, false);
  reg('ncsos', 'Non-Conference SOS', 'NCSOS', t => Number(t.ncsos), '', 2, false);
  reg('pace_adjust', 'Pace Adjustment', 'Pace Adj', t => Number(t.pace_adjust), '', 2, false);
  reg('opp_adjust', 'Opponent Adjustment', 'Opp Adj', t => Number(t.opp_adjust), '', 2, false);
}})();
const CHART_PRESETS = {{
  shooting_3p: {{ label: '3P% vs 3PA Rate', x: 'tpp', y: 'tpa_rate', qualifier: 'Minimum: 20 GP and 2.5 3PA/G' }},
  ast_tov: {{ label: 'AST Rate vs TOV%', x: 'ast_rate', y: 'tov_pct', qualifier: 'Minimum: Min% above 30%; missing Min% excluded' }},
  stl_blk: {{ label: 'Stl% vs Blk%', x: 'stl_pct', y: 'blk_pct' }},
  usage_ts: {{ label: 'Usage vs TS%', x: 'usage_pct', y: 'ts_pct' }},
  team_ortg_drtg: {{ label: 'Team ORtg vs DRtg', x: 'ortg', y: 'drtg', mode: 'team', qualifier: 'All teams with ORtg and DRtg' }},
  team_2p_3p: {{ label: '2P% vs 3P%', x: 'twop', y: 'tpp', mode: 'team' }},
  team_3par_3p: {{ label: '3PA Rate vs 3P%', x: 'tpa_pct', y: 'tpp', mode: 'team' }},
  team_ast_tov: {{ label: 'AST% vs TOV%', x: 'ast_pct', y: 'tov_pct', mode: 'team' }},
  team_stl_blk: {{ label: 'Stl% vs Blk%', x: 'stl_pct', y: 'blk_pct', mode: 'team' }},
  team_dreb_oreb: {{ label: 'DREB% vs OREB%', x: 'dreb_pct', y: 'oreb_pct', mode: 'team' }},
  team_ff_efg: {{ label: 'eFG% vs Opp eFG%', x: 'efg_pct', y: 'opp_efg_pct', mode: 'team' }},
  team_ff_oreb: {{ label: 'OREB% vs Opp OREB%', x: 'oreb_pct', y: 'opp_oreb_pct', mode: 'team' }},
  team_ff_tov: {{ label: 'TO% vs Opp TO%', x: 'tov_pct', y: 'opp_tov_pct', mode: 'team' }},
  team_ff_ftr: {{ label: 'FTR vs Opp FTR', x: 'ft_rate', y: 'opp_ft_rate', mode: 'team' }},
  team_bench_usage_eff: {{ label: 'Bench% vs Bench Pts/40', x: 'bench_pct', y: 'bench_per40', mode: 'team' }},
  team_bench_net: {{ label: 'Bench% vs Net Rating', x: 'bench_pct', y: 'net_rtg', mode: 'team' }}
}};

// Per-game attempt minimums per shooting metric (with 20 GP in full season).
// eFG%/TS% use the multi-season average-player rates; the rest use 2.5/G.
const CHART_METRIC_ATTEMPT_MIN = {{
  tpp:      p => attemptsPerGame(p, 'tpa') >= 2.5,
  tpa_rate: p => attemptsPerGame(p, 'tpa') >= 2.5,
  twop:     p => attemptsPerGame(p, 'twoa') >= 2.5,
  ftp:      p => attemptsPerGame(p, 'fta') >= 2.5,
  efg_pct:  p => attemptsPerGame(p, 'fga') >= EFG_FGA_PG_MIN,
  ts_pct:   p => attemptsPerGame(p, 'fga') + attemptsPerGame(p, 'fta') >= TS_ATT_PG_MIN,
  rts:      p => attemptsPerGame(p, 'fga') + attemptsPerGame(p, 'fta') >= TS_ATT_PG_MIN,
  tsadd:    p => attemptsPerGame(p, 'fga') + attemptsPerGame(p, 'fta') >= TS_ATT_PG_MIN,
  tp_rts:   p => attemptsPerGame(p, 'tpa') >= 2.5,
}};
const CHART_METRIC_MIN_LABEL = {{
  tpp: '2.5 3PA/G', tpa_rate: '2.5 3PA/G', twop: '2.5 2PA/G', ftp: '2.5 FTA/G',
  efg_pct: EFG_FGA_PG_MIN + ' FGA/G', ts_pct: TS_ATT_PG_MIN + ' FGA+FTA/G', rts: TS_ATT_PG_MIN + ' FGA+FTA/G',
  tsadd: TS_ATT_PG_MIN + ' FGA+FTA/G', tp_rts: '2.5 3PA/G',
}};

function chartShootingMinsPass(p) {{
  return [chartXMetric, chartYMetric].every(k => !CHART_METRIC_ATTEMPT_MIN[k] || CHART_METRIC_ATTEMPT_MIN[k](p));
}}

// Games-played minimum for charts and the individual leaderboard: 20; in 2026-27 pro-rated to the player's team's
// games so far (20 of a 28-game season), so early-season charts and leaders have players. Past seasons keep 20.
function seasonGpMin(p, teams) {{
  if (activeSeason !== '2627') return 20;
  const t = (teams || activeFullTeamData()).find(x => x.team === p.school);
  const tg = t ? Number(t.gp || 0) : 0;
  return tg > 0 ? Math.min(20, Math.ceil(tg * 20 / 28)) : 20;
}}
function chartMinGp(p) {{ return seasonGpMin(p, chartTeamDataSource()); }}

function chartQualifierLabel() {{
  const preset = CHART_PRESETS[chartPreset];
  if (chartPreset === 'ast_tov' || chartPreset === 'team_ortg_drtg') return preset.qualifier;
  if (chartMode === 'team') return 'All teams with plotted values';
  const parts = [...new Set([chartXMetric, chartYMetric].map(k => CHART_METRIC_MIN_LABEL[k]).filter(Boolean))];
  if (chartStatsScope === 'conference') {{
    return 'Minimum: 75% of team conference games' + (parts.length ? ' and ' + parts.join(', ') : '');
  }}
  if (CHART_SUBSET_SCOPES[chartStatsScope]) {{
    return 'Minimum: 75% of the team\u2019s games in this scope' + (parts.length ? ' and ' + parts.join(', ') : '');
  }}
  return (activeSeason === '2627' ? 'Minimum: 20 of 28 team games, pro-rated' : 'Minimum: 20 GP') + (parts.length ? ' and ' + parts.join(', ') : '');
}}

function activeChartMetrics() {{
  return chartMode === 'team' ? TEAM_CHART_METRICS : CHART_METRICS;
}}

function activeChartMetricOrder() {{
  return chartMode === 'team' ? TEAM_CHART_METRIC_ORDER : CHART_METRIC_ORDER;
}}

function chartFmt(metricKey, value, digits=1) {{
  const metrics = activeChartMetrics();
  const metric = metrics[metricKey] || metrics[Object.keys(metrics)[0]];
  return Number.isFinite(value) ? value.toFixed(digits) + (metric.unit || '') : '--';
}}

function chartQualifies(p) {{
  if (chartPreset === 'ast_tov') {{
    // Minutes-dependent rate stats: require reliable minutes (Min% >= 30).
    if (p.min_pct === null || p.min_pct === undefined || p.min_pct === '') return false;
    if (!Number.isFinite(Number(p.min_pct)) || Number(p.min_pct) < 30) return false;
    if (chartStatsScope !== 'conference') return true;
    const team = activeConferenceTeamData().find(t => t.team === p.school);
    const teamConfGames = team ? Number(team.gp || 0) : 0;
    return teamConfGames > 0 ? Number(p.gp || 0) >= Math.ceil(teamConfGames * 0.75) : Number(p.gp || 0) > 0;
  }}
  if (chartStatsScope === 'conference' || CHART_SUBSET_SCOPES[chartStatsScope]) {{
    // Conference Only and the game subsets (Last 5 / 10, Playoffs, splits): 75% of the team's games in that scope
    const team = (chartStatsScope === 'conference' ? activeConferenceTeamData() : chartTeamDataSource()).find(t => t.team === p.school);
    const teamConfGames = team ? Number(team.gp || 0) : 0;
    const playerGames = Number(p.gp || 0);
    if (teamConfGames > 0 && playerGames < Math.ceil(teamConfGames * 0.75)) return false;
    if (playerGames <= 0) return false;
    return chartShootingMinsPass(p);
  }}
  return Number(p.gp || 0) >= chartMinGp(p) && chartShootingMinsPass(p);
}}

function chartsTopFilteredPlayers() {{
  return chartPlayerDataSource().filter(p => {{
    if (chartRegion !== 'Both' && p.region !== chartRegion) return false;
    if (selConfs.size > 0 && !selConfs.has(p.conference)) return false;
    if (selTeams.size > 0 && !selTeams.has(p.school)) return false;
    if (!chartQualifies(p)) return false;
    return true;
  }});
}}

function chartsBasePlayers() {{
  return chartsTopFilteredPlayers().filter(p => {{
    if (chartFilterConference !== 'All' && p.conference !== chartFilterConference) return false;
    if (chartFilterTeam !== 'All' && p.school !== chartFilterTeam) return false;
    return true;
  }});
}}

function chartsTopFilteredTeams() {{
  return chartTeamDataSource().filter(t => {{
    if (chartRegion !== 'Both' && t.region !== chartRegion) return false;
    if (selConfs.size > 0 && !selConfs.has(t.conference)) return false;
    if (selTeams.size > 0 && !selTeams.has(t.team)) return false;
    return Number.isFinite(Number(t.ortg)) && Number.isFinite(Number(t.drtg));
  }});
}}

function chartsBaseTeams() {{
  return chartsTopFilteredTeams().filter(t => {{
    if (chartFilterConference !== 'All' && t.conference !== chartFilterConference) return false;
    if (chartFilterTeam !== 'All' && t.team !== chartFilterTeam) return false;
    return true;
  }});
}}

function chartsPointData() {{
  const metrics = activeChartMetrics();
  const metricOrder = activeChartMetricOrder();
  const xMetric = metrics[chartXMetric] || metrics[metricOrder[0]];
  const yMetric = metrics[chartYMetric] || metrics[metricOrder[1] || metricOrder[0]];
  if (chartMode === 'team') {{
    return chartsBaseTeams().map(t => {{
      return {{ team: t, x: xMetric.value(t), y: yMetric.value(t) }};
    }}).filter(d => Number.isFinite(d.x) && Number.isFinite(d.y));
  }}
  return chartsBasePlayers().map(p => {{
    return {{ player: p, x: xMetric.value(p), y: yMetric.value(p) }};
  }}).filter(d => Number.isFinite(d.x) && Number.isFinite(d.y));
}}

function setChartMode(mode) {{
  chartMode = mode === 'team' ? 'team' : 'individual';
  if (chartMode === 'team') {{
    chartPreset = '';
    chartXMetric = 'ortg';
    chartYMetric = 'drtg';
  }} else {{
    chartPreset = (CHART_PRESETS[chartPreset] && CHART_PRESETS[chartPreset].mode === 'team') ? '' : chartPreset;
    if (!CHART_METRICS[chartXMetric]) chartXMetric = 'tpp';
    if (!CHART_METRICS[chartYMetric]) chartYMetric = 'tpa_rate';
  }}
  document.getElementById('chart-mode-individual').classList.toggle('active', mode === 'individual');
  document.getElementById('chart-mode-team').classList.toggle('active', mode === 'team');
  populateChartMetricSelects();
  renderCharts();
}}

function populateChartMetricSelects() {{
  const presetSel = document.getElementById('chart-preset');
  if (presetSel) {{
    const presetHtml = chartMode === 'team'
      ? '<option value=""></option><option value="team_ortg_drtg">Team ORtg vs DRtg</option><option value="team_ff_efg">eFG% vs Opp eFG%</option><option value="team_ff_oreb">OREB% vs Opp OREB%</option><option value="team_ff_tov">TO% vs Opp TO%</option><option value="team_ff_ftr">FTR vs Opp FTR</option><option value="team_2p_3p">2P% vs 3P%</option><option value="team_3par_3p">3PA Rate vs 3P%</option><option value="team_ast_tov">AST% vs TOV%</option><option value="team_stl_blk">Stl% vs Blk%</option><option value="team_dreb_oreb">DREB% vs OREB%</option><option value="team_bench_usage_eff">Bench% vs Bench Pts/40</option><option value="team_bench_net">Bench% vs Net Rating</option>'
      : '<option value=""></option><option value="shooting_3p">3P% vs 3PA Rate</option><option value="ast_tov">AST Rate vs TOV%</option><option value="stl_blk">Stl% vs Blk%</option><option value="usage_ts">Usage vs TS%</option>';
    if (presetSel.dataset.lastModeHtml !== presetHtml) {{
      presetSel.innerHTML = presetHtml;
      presetSel.dataset.lastModeHtml = presetHtml;
    }}
    presetSel.value = chartPreset;
  }}
  comboRender('x');
  comboRender('y');
}}

// ── Metric combobox: one field that shows the full dropdown AND filters as you type ──
function comboMetricKey(which) {{ return which === 'x' ? chartXMetric : chartYMetric; }}
function comboEls(which) {{
  return {{ inp: document.getElementById(which === 'x' ? 'chart-x-input' : 'chart-y-input'),
            list: document.getElementById(which === 'x' ? 'chart-x-list' : 'chart-y-list') }};
}}
function comboMetricLabel(key) {{ const m = activeChartMetrics(); return (m[key] && m[key].label) || key; }}
// Show the current metric's label in the input and (re)build the dropdown list filtered by `q`.
function buildComboList(which, q) {{
  const {{ list }} = comboEls(which);
  if (!list) return;
  const norm = s => (s || '').toLowerCase().replace(/[^a-z0-9]/g, '');  // ignore spaces/punctuation: "3p" matches "3-Point"
  const nq = norm(q);
  const metrics = activeChartMetrics();
  const cur = comboMetricKey(which);
  const keys = activeChartMetricOrder().filter(k =>
    !nq || norm(metrics[k].label).includes(nq) || norm(k).includes(nq));
  list.innerHTML = keys.length
    ? keys.map(k => '<div class="metric-combo-opt' + (k === cur ? ' sel' : '') + '" data-key="' + k +
        '" onmousedown="comboPick(event,\\'' + which + '\\',\\'' + k + '\\')">' + metrics[k].label + '</div>').join('')
    : '<div class="metric-combo-empty">no match</div>';
}}
function comboRender(which) {{   // sync input text to the selected metric (list stays hidden)
  const {{ inp }} = comboEls(which);
  if (inp) inp.value = comboMetricLabel(comboMetricKey(which));
}}
function comboOpen(which) {{     // focus: show full list, select text so typing replaces
  const {{ inp, list }} = comboEls(which);
  buildComboList(which, '');
  if (list) list.style.display = 'block';
  if (inp) inp.select();
}}
function comboFilter(which) {{   // typing: narrow the list
  const {{ inp, list }} = comboEls(which);
  buildComboList(which, inp ? inp.value : '');
  if (list) list.style.display = 'block';
}}
function comboPick(ev, which, key) {{   // mousedown fires before blur, so preventDefault keeps the click
  if (ev) ev.preventDefault();
  if (which === 'x') chartXMetric = key; else chartYMetric = key;
  chartPreset = '';
  const presetSel = document.getElementById('chart-preset'); if (presetSel) presetSel.value = '';
  const {{ list }} = comboEls(which); if (list) list.style.display = 'none';
  comboRender(which);
  renderCharts();
}}
function comboBlur(which) {{      // clicked away without picking: hide list, restore the label
  setTimeout(() => {{ const {{ list }} = comboEls(which); if (list) list.style.display = 'none'; comboRender(which); }}, 150);
}}
function comboKey(ev, which) {{
  const {{ list }} = comboEls(which);
  if (ev.key === 'Enter') {{ const first = list && list.querySelector('.metric-combo-opt'); if (first) {{ ev.preventDefault(); comboPick(null, which, first.dataset.key); }} }}
  else if (ev.key === 'Escape') {{ if (list) list.style.display = 'none'; comboRender(which); ev.target.blur(); }}
}}

function onChartPresetChange() {{
  const presetSel = document.getElementById('chart-preset');
  chartPreset = presetSel ? presetSel.value : chartPreset;
  const preset = CHART_PRESETS[chartPreset];
  if (preset) {{
    chartMode = preset.mode === 'team' ? 'team' : 'individual';
    chartXMetric = preset.x;
    chartYMetric = preset.y;
  }}
  document.getElementById('chart-mode-individual').classList.toggle('active', chartMode === 'individual');
  document.getElementById('chart-mode-team').classList.toggle('active', chartMode === 'team');
  populateChartMetricSelects();
  renderCharts();
}}

function onChartControlsChange() {{
  const scopeSel = document.getElementById('chart-stats-scope');
  const filterConfSel = document.getElementById('chart-filter-conf');
  const filterTeamSel = document.getElementById('chart-filter-team');
  const confSel = document.getElementById('chart-focus-conf');
  const teamSel = document.getElementById('chart-focus-team');
  const xSel = document.getElementById('chart-x-metric');
  const ySel = document.getElementById('chart-y-metric');
  chartStatsScope = scopeSel ? scopeSel.value : chartStatsScope;
  const regionSel = document.getElementById('chart-region');
  chartRegion = regionSel ? regionSel.value : chartRegion;
  chartFilterConference = filterConfSel ? filterConfSel.value : 'All';
  chartFilterTeam = filterTeamSel ? filterTeamSel.value : 'All';
  chartFocusConference = confSel ? confSel.value : 'All';
  chartFocusTeam = teamSel ? teamSel.value : 'All';
  const newX = xSel ? xSel.value : chartXMetric;
  const newY = ySel ? ySel.value : chartYMetric;
  // Manually changing a metric clears the suggestion so its qualification
  // minimums (e.g. 3PA per game) no longer apply to the new metrics.
  if (newX !== chartXMetric || newY !== chartYMetric) chartPreset = '';
  chartXMetric = newX;
  chartYMetric = newY;
  populateChartMetricSelects();
  renderCharts();
}}

function flipChartAxes() {{
  const oldX = chartXMetric;
  chartXMetric = chartYMetric;
  chartYMetric = oldX;
  chartAnimateNext = true;
  populateChartMetricSelects();
  renderCharts();
}}

function randomizeChartMetrics() {{
  const order = activeChartMetricOrder();
  chartXMetric = order[Math.floor(Math.random() * order.length)];
  do {{
    chartYMetric = order[Math.floor(Math.random() * order.length)];
  }} while (chartYMetric === chartXMetric && order.length > 1);
  populateChartMetricSelects();
  renderCharts();
}}

function syncChartControls() {{
  populateChartMetricSelects();
  const scopeSel = document.getElementById('chart-stats-scope');
  const filterConfSel = document.getElementById('chart-filter-conf');
  const filterTeamSel = document.getElementById('chart-filter-team');
  const confSel = document.getElementById('chart-focus-conf');
  const teamSel = document.getElementById('chart-focus-team');
  if (scopeSel) scopeSel.value = chartStatsScope;
  if (!filterConfSel || !filterTeamSel || !confSel || !teamSel) return;
  const topRows = chartMode === 'team' ? chartsTopFilteredTeams() : chartsTopFilteredPlayers();
  const topConfs = [...new Set(topRows.map(p => p.conference).filter(Boolean))].sort();
  if (chartFilterConference !== 'All' && !topConfs.includes(chartFilterConference)) chartFilterConference = 'All';
  const filterTeams = [...new Set(topRows.filter(p => chartFilterConference === 'All' || p.conference === chartFilterConference).map(p => chartMode === 'team' ? p.team : p.school).filter(Boolean))].sort();
  if (chartFilterTeam !== 'All' && !filterTeams.includes(chartFilterTeam)) chartFilterTeam = 'All';
  const baseRows = chartMode === 'team' ? chartsBaseTeams() : chartsBasePlayers();
  const confs = [...new Set(baseRows.map(p => p.conference).filter(Boolean))].sort();
  if (chartFocusConference !== 'All' && !confs.includes(chartFocusConference)) chartFocusConference = 'All';
  const teams = [...new Set(baseRows.filter(p => chartFocusConference === 'All' || p.conference === chartFocusConference).map(p => chartMode === 'team' ? p.team : p.school).filter(Boolean))].sort();
  if (chartFocusTeam !== 'All' && !teams.includes(chartFocusTeam)) chartFocusTeam = 'All';
  const renderOptions = (select, values, selected) => {{
    const current = select.value;
    const html = '<option value="All">All</option>' + values.map(v => '<option value="' + v.replace(/"/g, '&quot;') + '">' + v + '</option>').join('');
    if (select.dataset.lastHtml !== html) {{
      select.innerHTML = html;
      select.dataset.lastHtml = html;
    }}
    select.value = selected;
    if (current !== selected) select.value = selected;
  }};
  renderOptions(filterConfSel, topConfs, chartFilterConference);
  renderOptions(filterTeamSel, filterTeams, chartFilterTeam);
  renderOptions(confSel, confs, chartFocusConference);
  renderOptions(teamSel, teams, chartFocusTeam);
}}

function chartFocusLabel() {{
  const parts = [];
  if (chartFocusConference !== 'All') parts.push('Focus: ' + chartFocusConference);
  if (chartFocusTeam !== 'All') parts.push('Focus: ' + chartFocusTeam);
  return parts.join(' · ');
}}

function chartFilterLabel() {{
  const parts = [];
  if (chartFilterConference !== 'All') parts.push(chartFilterConference);
  if (chartFilterTeam !== 'All') parts.push(chartFilterTeam);
  return parts.join(' · ');
}}

function chartIsFocused(row) {{
  if (chartFocusConference !== 'All' && row.conference !== chartFocusConference) return false;
  const teamName = chartMode === 'team' ? row.team : row.school;
  if (chartFocusTeam !== 'All' && teamName !== chartFocusTeam) return false;
  return true;
}}

function setChartBubblePosition(g, x, y, animate) {{
  const fromX = Number(g.dataset.x);
  const fromY = Number(g.dataset.y);
  if (g._chartAnim) cancelAnimationFrame(g._chartAnim);
  const target = 'translate(' + x.toFixed(2) + ',' + y.toFixed(2) + ')';
  if (!animate || !Number.isFinite(fromX) || !Number.isFinite(fromY)) {{
    g.setAttribute('transform', target);
    g.dataset.x = x;
    g.dataset.y = y;
    return;
  }}
  const start = performance.now();
  const duration = 900;
  const ease = t => t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
  const step = now => {{
    const t = Math.min(1, (now - start) / duration);
    const e = ease(t);
    const cx = fromX + (x - fromX) * e;
    const cy = fromY + (y - fromY) * e;
    g.setAttribute('transform', 'translate(' + cx.toFixed(2) + ',' + cy.toFixed(2) + ')');
    if (t < 1) {{
      g._chartAnim = requestAnimationFrame(step);
    }} else {{
      g.setAttribute('transform', target);
      g.dataset.x = x;
      g.dataset.y = y;
      g._chartAnim = null;
    }}
  }};
  g._chartAnim = requestAnimationFrame(step);
}}

function renderCharts() {{
  const svg = document.getElementById('charts-scatter');
  if (!svg) return;
  if (CHART_SPLIT_SCOPES[chartStatsScope] && !SPLIT_DATA[activeSeason]) {{ ensureSplits(activeSeason, renderCharts); return; }}
  const tooltip = document.getElementById('chart-tooltip');
  syncChartControls();
  const points = chartsPointData();
  const hasFocus = chartFocusConference !== 'All' || chartFocusTeam !== 'All';
  const plotPoints = points;
  const highlighted = hasFocus ? plotPoints.filter(d => chartIsFocused(chartMode === 'team' ? d.team : d.player)).length : plotPoints.length;
  const note = document.getElementById('chart-note');
  const subtitleEl = document.getElementById('chart-subtitle');
  const metrics = activeChartMetrics();
  const metricOrder = activeChartMetricOrder();
  const xMetric = metrics[chartXMetric] || metrics[metricOrder[0]];
  const yMetric = metrics[chartYMetric] || metrics[metricOrder[1] || metricOrder[0]];
  const heading = document.querySelector('#charts-view .chart-heading');
  if (heading) heading.textContent = xMetric.label + ' vs ' + yMetric.label;
  if (subtitleEl) subtitleEl.textContent = chartSeasonLabel() + ' · ' + (chartScopeLabel()) + (chartMode === 'team' ? ' Teams' : ' Individual Players');
  if (note) {{
    const filterLabel = [getFilterLabel(), chartFilterLabel()].filter(Boolean).join(' · ');
    const focusLabel = chartFocusLabel();
    const qualifier = chartQualifierLabel();
    const unitLabel = chartMode === 'team' ? 'teams' : 'players';
    const scopeLabel = chartScopeLabel();
    note.textContent = scopeLabel + ' · ' + (filterLabel ? 'Filter: ' + filterLabel + ' · ' : '') + (focusLabel ? focusLabel + ' · ' : '') + highlighted + ' highlighted ' + unitLabel + ' · ' + plotPoints.length + ' plotted ' + unitLabel + ' · ' + qualifier;
  }}
  let staticLayer = document.getElementById('charts-static-layer');
  let bubbleLayer = document.getElementById('charts-bubble-layer');
  if (!staticLayer || !bubbleLayer) {{
    svg.innerHTML = '';
    staticLayer = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    staticLayer.setAttribute('id', 'charts-static-layer');
    bubbleLayer = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    bubbleLayer.setAttribute('id', 'charts-bubble-layer');
    svg.appendChild(staticLayer);
    svg.appendChild(bubbleLayer);
  }}
  staticLayer.innerHTML = '';
  const W = 980, H = 620;
  const m = {{ left: 86, right: 34, top: 42, bottom: 76 }};
  const pw = W - m.left - m.right;
  const ph = H - m.top - m.bottom;
  if (plotPoints.length === 0) {{
    bubbleLayer.innerHTML = '';
    const empty = document.createElementNS('http://www.w3.org/2000/svg', 'text');
    empty.setAttribute('x', W / 2);
    empty.setAttribute('y', H / 2);
    empty.setAttribute('text-anchor', 'middle');
    empty.setAttribute('fill', '#666');
    empty.setAttribute('font-size', '18');
    empty.textContent = 'No ' + (chartMode === 'team' ? 'teams' : 'players') + ' match the current filters';
    staticLayer.appendChild(empty);
    return;
  }}
  const xs = plotPoints.map(d => d.x);
  const ys = plotPoints.map(d => d.y);
  const roundDown = (v, step) => Math.floor(v / step) * step;
  const roundUp = (v, step) => Math.ceil(v / step) * step;
  const xStep = xMetric.tickStep || 5;
  const yStep = yMetric.tickStep || 5;
  let xMin = roundDown(Math.min(...xs) - xStep * 0.5, xStep);
  let xMax = roundUp(Math.max(...xs) + xStep * 0.5, xStep);
  let yMin = roundDown(Math.min(...ys) - yStep * 0.5, yStep);
  let yMax = roundUp(Math.max(...ys) + yStep * 0.5, yStep);
  if (Math.min(...xs) >= 0) xMin = Math.max(0, xMin);
  if (Math.min(...ys) >= 0) yMin = Math.max(0, yMin);
  if (xMax - xMin < 10) xMax = xMin + 10;
  if (yMax - yMin < 10) yMax = yMin + 10;
  const xLowerBetter = !!xMetric.lowerBetter;
  const yLowerBetter = !!yMetric.lowerBetter;
  const sx = v => xLowerBetter
    ? m.left + ((xMax - v) / (xMax - xMin)) * pw
    : m.left + ((v - xMin) / (xMax - xMin)) * pw;
  const sy = v => yLowerBetter
    ? m.top + ((v - yMin) / (yMax - yMin)) * ph
    : m.top + ph - ((v - yMin) / (yMax - yMin)) * ph;
  const addLine = (x1, y1, x2, y2, cls) => {{
    const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
    line.setAttribute('x1', x1); line.setAttribute('y1', y1);
    line.setAttribute('x2', x2); line.setAttribute('y2', y2);
    line.setAttribute('class', cls);
    staticLayer.appendChild(line);
  }};
  const addText = (x, y, text, cls, attrs={{}}) => {{
    const el = document.createElementNS('http://www.w3.org/2000/svg', 'text');
    el.setAttribute('x', x); el.setAttribute('y', y);
    el.setAttribute('class', cls);
    Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
    el.textContent = text;
    staticLayer.appendChild(el);
    return el;
  }};
  for (let x = xMin; x <= xMax + 0.001; x += xStep) {{
    const px = sx(x);
    addLine(px, m.top, px, m.top + ph, 'chart-grid');
    addText(px, m.top + ph + 24, chartFmt(chartXMetric, x, Math.abs(xStep) < 5 ? 1 : 0), 'chart-tick', {{ 'text-anchor': 'middle' }});
  }}
  for (let y = yMin; y <= yMax + 0.001; y += yStep) {{
    const py = sy(y);
    addLine(m.left, py, m.left + pw, py, 'chart-grid');
    addText(m.left - 12, py + 4, chartFmt(chartYMetric, y, Math.abs(yStep) < 5 ? 1 : 0), 'chart-tick', {{ 'text-anchor': 'end' }});
  }}
  addLine(m.left, m.top + ph, m.left + pw, m.top + ph, 'chart-axis');
  addLine(m.left, m.top, m.left, m.top + ph, 'chart-axis');
  // Average crosshair (the plotted points' mean on each axis): grey double arrows behind the bubbles
  const __avg = arr => arr.reduce((t, v) => t + v, 0) / arr.length;
  const ax = sx(__avg(xs)), ay = sy(__avg(ys));
  const __arrow = (pts) => {{
    const pg = document.createElementNS('http://www.w3.org/2000/svg', 'polygon');
    pg.setAttribute('points', pts); pg.setAttribute('class', 'chart-avg-head');
    staticLayer.appendChild(pg);
  }};
  addLine(ax, m.top + 6, ax, m.top + ph - 6, 'chart-avg');
  addLine(m.left + 6, ay, m.left + pw - 6, ay, 'chart-avg');
  __arrow(`${{ax-6}},${{m.top+10}} ${{ax+6}},${{m.top+10}} ${{ax}},${{m.top}}`);
  __arrow(`${{ax-6}},${{m.top+ph-10}} ${{ax+6}},${{m.top+ph-10}} ${{ax}},${{m.top+ph}}`);
  __arrow(`${{m.left+10}},${{ay-6}} ${{m.left+10}},${{ay+6}} ${{m.left}},${{ay}}`);
  __arrow(`${{m.left+pw-10}},${{ay-6}} ${{m.left+pw-10}},${{ay+6}} ${{m.left+pw}},${{ay}}`);
  addText(m.left + pw / 2, H - 22, xMetric.label, 'chart-axis-label', {{ 'text-anchor': 'middle' }});
  addText(24, m.top + ph / 2, yMetric.label, 'chart-axis-label', {{ 'text-anchor': 'middle', transform: 'rotate(-90 24 ' + (m.top + ph / 2) + ')' }});
  const sorted = [...plotPoints].sort((a, b) => {{
    const ar = chartMode === 'team' ? a.team : a.player;
    const br = chartMode === 'team' ? b.team : b.player;
    return chartIsFocused(ar) === chartIsFocused(br) ? 0 : chartIsFocused(ar) ? 1 : -1;
  }});
  const existing = new Map([...bubbleLayer.querySelectorAll('.chart-bubble')].map(g => [g.dataset.key, g]));
  const seen = new Set();
  const animateBubbles = chartAnimateNext;
  sorted.forEach(d => {{
    const row = chartMode === 'team' ? d.team : d.player;
    const teamName = chartMode === 'team' ? row.team : row.school;
    const bubbleKey = chartMode + '|' + String(chartMode === 'team' ? row.team : row.name || '') + '|' + String(teamName || '');
    seen.add(bubbleKey);
    const selected = !hasFocus || chartIsFocused(row);
    const color = selected ? (TEAM_PRIMARY_COLORS[teamName] || '#2d5aa7') : '#d1d1d1';
    // Secondary color outlines the bubble and colors the initials/number.
    // A white secondary keeps white text but gets a black outline so the
    // bubble edge stays visible on the light chart background.
    const secondary = TEAM_SECONDARY_COLORS[teamName] || '';
    const secondaryIsWhite = /^#?FFFFFF$/i.test(secondary);
    const stroke = selected ? (secondary ? (secondaryIsWhite ? '#000000' : secondary) : '#333333') : '#777777';
    const textColor = selected ? (secondary || chartTextColor(color)) : 'transparent';
    let g = existing.get(bubbleKey);
    const isNew = !g;
    if (!g) g = document.createElementNS('http://www.w3.org/2000/svg', 'g');
    g.setAttribute('class', 'chart-bubble');
    g.dataset.key = bubbleKey;
    g.innerHTML = '';
    setChartBubblePosition(g, sx(d.x), sy(d.y), animateBubbles && !isNew);
    if (chartMode === 'team') {{
      const r = selected ? 21 : 15;
      const logo = TEAM_LOGOS[teamName];
      if (logo) {{
        const img = document.createElementNS('http://www.w3.org/2000/svg', 'image');
        img.setAttribute('href', logo);
        img.setAttribute('x', -r);
        img.setAttribute('y', -r);
        img.setAttribute('width', r * 2);
        img.setAttribute('height', r * 2);
        img.setAttribute('preserveAspectRatio', 'xMidYMid meet');
        img.setAttribute('opacity', selected ? '1' : '0.25');
        g.appendChild(img);
      }} else {{
        const fallback = document.createElementNS('http://www.w3.org/2000/svg', 'text');
        fallback.setAttribute('y', '0');
        fallback.setAttribute('fill', selected ? '#111' : '#777');
        fallback.textContent = chartInitials(teamName);
        g.appendChild(fallback);
      }}
    }} else {{
      const c = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
      c.setAttribute('r', selected ? 16 : 12);
      c.setAttribute('fill', color);
      c.setAttribute('stroke', stroke);
      c.setAttribute('opacity', selected ? '0.95' : '0.78');
      g.appendChild(c);
      if (selected) {{
        const p = row;
        const initials = chartInitials(p.name);
        const jersey = p.jersey || p.number || '';
        const t1 = document.createElementNS('http://www.w3.org/2000/svg', 'text');
        t1.setAttribute('y', jersey ? '-4' : '0');
        t1.setAttribute('fill', textColor);
        t1.textContent = initials;
        g.appendChild(t1);
        if (jersey) {{
          const t2 = document.createElementNS('http://www.w3.org/2000/svg', 'text');
          t2.setAttribute('y', '8');
          t2.setAttribute('fill', textColor);
          t2.setAttribute('font-size', '9');
          t2.textContent = jersey;
          g.appendChild(t2);
        }}
      }}
    }}
    const showTip = evt => {{
      if (!tooltip) return;
      if (chartMode === 'team') {{
        tooltip.innerHTML =
          '<strong>' + row.team + '</strong>' +
          '<div>' + (row.gp || 0) + ' Games Played · ' + (row.record || '') + '</div>' +
          '<div>' + xMetric.label + ': ' + chartFmt(chartXMetric, d.x, 1) + '</div>' +
          '<div>' + yMetric.label + ': ' + chartFmt(chartYMetric, d.y, 1) + '</div>' +
          '<div>Net Rating: ' + chartFmt('net_rtg', Number(row.net_rtg), 1) + '</div>';
      }} else {{
        const p = row;
        const mins = Math.round(Number(p.mpg || 0) * Number(p.gp || 0));
        // Show a made-attempts line only for the shooting metric(s) actually
        // plotted — not a hardcoded 3PA on charts that don't use it.
        const ATT_CTX = {{
          tpp: ['3PM-3PA','tpm','tpa'], tpa_rate: ['3PM-3PA','tpm','tpa'],
          twop: ['2PM-2PA','twom','twoa'],
          ftp: ['FTM-FTA','ftm','fta'], ft_rate: ['FTM-FTA','ftm','fta'],
          efg_pct: ['FGM-FGA','fgm','fga'], ts_pct: ['FGM-FGA','fgm','fga'],
        }};
        let attHtml = '', seenAtt = new Set();
        [chartXMetric, chartYMetric].forEach(k => {{
          const c = ATT_CTX[k];
          if (c && !seenAtt.has(c[0])) {{ seenAtt.add(c[0]); attHtml += '<div>' + c[0] + ': ' + (p[c[1]] || 0) + '-' + (p[c[2]] || 0) + '</div>'; }}
        }});
        tooltip.innerHTML =
          '<strong>' + p.name + ' || ' + p.school + '</strong>' +
          '<div>' + (p.gp || 0) + ' Games Played, ' + mins + ' Minutes Played</div>' +
          '<div>' + xMetric.label + ': ' + chartFmt(chartXMetric, d.x, 1) + '</div>' +
          '<div>' + yMetric.label + ': ' + chartFmt(chartYMetric, d.y, 1) + '</div>' +
          attHtml;
      }}
      tooltip.style.display = 'block';
      tooltip.style.left = Math.min(window.innerWidth - 300, evt.clientX + 14) + 'px';
      tooltip.style.top = Math.max(8, evt.clientY - 10) + 'px';
    }};
    g.onmouseenter = showTip;
    g.onmousemove = showTip;
    g.onmouseleave = () => {{ if (tooltip) tooltip.style.display = 'none'; }};
    bubbleLayer.appendChild(g);
  }});
  existing.forEach((g, key) => {{
    if (!seen.has(key)) g.remove();
  }});
  chartAnimateNext = false;
}}

function applyFilters() {{
  refreshIndividual();
  renderTeams(getFilteredTeams());
  renderDefense(getFilteredTeams());
  renderCharts();
  updateInfo();
}}

function toggleConfMode(checked) {{
  confMode = checked;
  if (activeSeason === '1617') {{
    activeData = checked ? CONF_DATA_1617 : DATA_1617;
  }} else if (activeSeason === '1718') {{
    activeData = checked ? CONF_DATA_1718 : DATA_1718;
  }} else if (activeSeason === '1819') {{
    activeData = checked ? CONF_DATA_1819 : DATA_1819;
  }} else if (activeSeason === '1920') {{
    activeData = checked ? CONF_DATA_1920 : DATA_1920;
  }} else if (activeSeason === '2122') {{
    activeData = checked ? CONF_DATA_2021 : DATA_2021;
  }} else if (activeSeason === '2223') {{
    activeData = checked ? CONF_DATA_2022 : DATA_2022;
  }} else if (activeSeason === '2324') {{
    activeData = checked ? CONF_DATA_2023 : DATA_2023;
  }} else if (activeSeason === '2425') {{
    activeData = checked ? CONF_DATA_2024 : DATA_2024;
  }} else if (activeSeason === '2526') {{
    activeData = checked ? CONF_DATA_2025 : DATA_2025;
  }} else {{
    activeData = checked ? CONF_DATA : DATA;
  }}
  if (activeSeason === '1617') {{
    activeTeamData = checked ? CONF_TEAM_DATA_1617 : TEAM_DATA_1617;
  }} else if (activeSeason === '1718') {{
    activeTeamData = checked ? CONF_TEAM_DATA_1718 : TEAM_DATA_1718;
  }} else if (activeSeason === '1819') {{
    activeTeamData = checked ? CONF_TEAM_DATA_1819 : TEAM_DATA_1819;
  }} else if (activeSeason === '1920') {{
    activeTeamData = checked ? CONF_TEAM_DATA_1920 : TEAM_DATA_1920;
  }} else if (activeSeason === '2122') {{
    activeTeamData = checked ? CONF_TEAM_DATA_2021 : TEAM_DATA_2021;
  }} else if (activeSeason === '2223') {{
    activeTeamData = checked ? CONF_TEAM_DATA_2022 : TEAM_DATA_2022;
  }} else if (activeSeason === '2324') {{
    activeTeamData = checked ? CONF_TEAM_DATA_2023 : TEAM_DATA_2023;
  }} else if (activeSeason === '2425') {{
    activeTeamData = checked ? CONF_TEAM_DATA_2024 : TEAM_DATA_2024;
  }} else if (activeSeason === '2526') {{
    activeTeamData = checked ? CONF_TEAM_DATA_2025 : TEAM_DATA_2025;
  }} else {{
    activeTeamData = checked ? CONF_TEAM_DATA : TEAM_DATA;
  }}
  applyFilters();
  // If in team detail view, re-render it
  const tdDiv = document.getElementById('team-detail-view');
  if (tdDiv.style.display !== 'none' && tdDiv.dataset.team) {{
    showTeamDetail(tdDiv.dataset.team);
  }}
  // Re-render universe if visible
  const uniDiv = document.getElementById('universe-view');
  if (uniDiv.style.display !== 'none') {{
    renderUniverse();
  }}
}}

function switchSeason(season) {{
  ensureSeason(season, () => __switchSeasonNow(season));
}}

function __switchSeasonNow(season) {{
  activeSeason = season;
  buildTeamPanel();
  const modeSel = document.getElementById('team-mode-select');
  const mode = modeSel ? modeSel.value : 'advanced';
  const subLabel = teamModeSubtitle(mode);
  document.getElementById('btn-season-17').classList.remove('active');
  document.getElementById('btn-season-18').classList.remove('active');
  document.getElementById('btn-season-19').classList.remove('active');
  document.getElementById('btn-season-20').classList.remove('active');
  document.getElementById('btn-season-22').classList.remove('active');
  document.getElementById('btn-season-23').classList.remove('active');
  document.getElementById('btn-season-24').classList.remove('active');
  document.getElementById('btn-season-25').classList.remove('active');
  document.getElementById('btn-season-26').classList.remove('active');
  document.getElementById('btn-season-27').classList.remove('active');
  if (season === '1617') {{
    activeTeamData = confMode ? CONF_TEAM_DATA_1617 : TEAM_DATA_1617;
    activeData = confMode ? CONF_DATA_1617 : DATA_1617;
    activeLeagueAvg = LEAGUE_AVG_1617;
    document.getElementById('btn-season-17').classList.add('active');
    document.getElementById('page-subtitle').textContent = '2016-17 Season \u2014 ' + subLabel;
  }} else if (season === '1718') {{
    activeTeamData = confMode ? CONF_TEAM_DATA_1718 : TEAM_DATA_1718;
    activeData = confMode ? CONF_DATA_1718 : DATA_1718;
    activeLeagueAvg = LEAGUE_AVG_1718;
    document.getElementById('btn-season-18').classList.add('active');
    document.getElementById('page-subtitle').textContent = '2017-18 Season \u2014 ' + subLabel;
  }} else if (season === '1819') {{
    activeTeamData = confMode ? CONF_TEAM_DATA_1819 : TEAM_DATA_1819;
    activeData = confMode ? CONF_DATA_1819 : DATA_1819;
    activeLeagueAvg = LEAGUE_AVG_1819;
    document.getElementById('btn-season-19').classList.add('active');
    document.getElementById('page-subtitle').textContent = '2018-19 Season \u2014 ' + subLabel;
  }} else if (season === '1920') {{
    activeTeamData = confMode ? CONF_TEAM_DATA_1920 : TEAM_DATA_1920;
    activeData = confMode ? CONF_DATA_1920 : DATA_1920;
    activeLeagueAvg = LEAGUE_AVG_1920;
    document.getElementById('btn-season-20').classList.add('active');
    document.getElementById('page-subtitle').textContent = '2019-20 Season \u2014 ' + subLabel;
  }} else if (season === '2122') {{
    activeTeamData = confMode ? CONF_TEAM_DATA_2021 : TEAM_DATA_2021;
    activeData = confMode ? CONF_DATA_2021 : DATA_2021;
    activeLeagueAvg = LEAGUE_AVG_2021;
    document.getElementById('btn-season-22').classList.add('active');
    document.getElementById('page-subtitle').textContent = '2021-22 Season \u2014 ' + subLabel;
  }} else if (season === '2223') {{
    activeTeamData = confMode ? CONF_TEAM_DATA_2022 : TEAM_DATA_2022;
    activeData = confMode ? CONF_DATA_2022 : DATA_2022;
    activeLeagueAvg = LEAGUE_AVG_2022;
    document.getElementById('btn-season-23').classList.add('active');
    document.getElementById('page-subtitle').textContent = '2022-23 Season \u2014 ' + subLabel;
  }} else if (season === '2324') {{
    activeTeamData = confMode ? CONF_TEAM_DATA_2023 : TEAM_DATA_2023;
    activeData = confMode ? CONF_DATA_2023 : DATA_2023;
    activeLeagueAvg = LEAGUE_AVG_2023;
    document.getElementById('btn-season-24').classList.add('active');
    document.getElementById('page-subtitle').textContent = '2023-24 Season \u2014 ' + subLabel;
  }} else if (season === '2425') {{
    activeTeamData = confMode ? CONF_TEAM_DATA_2024 : TEAM_DATA_2024;
    activeData = confMode ? CONF_DATA_2024 : DATA_2024;
    activeLeagueAvg = LEAGUE_AVG_2024;
    document.getElementById('btn-season-25').classList.add('active');
    document.getElementById('page-subtitle').textContent = '2024-25 Season \u2014 ' + subLabel;
  }} else if (season === '2526') {{
    activeTeamData = confMode ? CONF_TEAM_DATA_2025 : TEAM_DATA_2025;
    activeData = confMode ? CONF_DATA_2025 : DATA_2025;
    activeLeagueAvg = LEAGUE_AVG_2025;
    document.getElementById('btn-season-26').classList.add('active');
    document.getElementById('page-subtitle').textContent = '2025-26 Season \u2014 ' + subLabel;
  }} else {{
    activeTeamData = confMode ? CONF_TEAM_DATA : TEAM_DATA;
    activeData = confMode ? CONF_DATA : DATA;
    activeLeagueAvg = LEAGUE_AVG;
    document.getElementById('btn-season-27').classList.add('active');
    document.getElementById('page-subtitle').textContent = '2026-27 Season \u2014 ' + subLabel;
  }}
  renderTeams(getFilteredTeams());
  renderDefense(getFilteredTeams());
  refreshIndividual();
  buildUniSidebar();
  renderUniverse();
  // If team detail is open, re-render it with new season data
  const tdDiv = document.getElementById('team-detail-view');
  if (tdDiv && tdDiv.style.display !== 'none' && currentTeam) {{
    const teamName = currentTeam.team;
    // Look up team in the new season data
    // only that season's own data: another season's numbers under this season's name misled (12/1: Palo Verde,
    // no team in 2017-18, showed its 2026-27 page as "2017-18")
    const newT = activeTeamData.find(d => d.team === teamName)
              || activeFullTeamData().find(d => d.team === teamName);
    if (newT) {{
      currentTeam = newT;
      document.getElementById('team-detail-content').innerHTML = buildTeamDetail(newT);
    }} else {{
      const yr = '20' + activeSeason.slice(0, 2) + '-' + activeSeason.slice(2);
      document.getElementById('team-detail-content').innerHTML =
        `<div style="padding:40px 16px;text-align:center;color:#555"><div style="font-size:1.2rem;font-weight:600;margin-bottom:8px">${{teamName}}</div>No ${{yr}} season on file for ${{teamName}} (no team that year). Pick another season above.</div>`;
    }}
  }}
  // Team Stats / Minutes Matrix views stay open across a season switch:
  // re-render them with the new season's data (or bounce back to the team
  // page when the team/season combo has no data).
  const tsDiv = document.getElementById('teamstats-view');
  if (tsDiv && tsDiv.style.display !== 'none' && teamStatsReturnTeam) {{
    const tName = teamStatsReturnTeam;
    ensureRosters(activeSeason, () => {{
      if ((TEAM_ROSTERS[activeSeason] || {{}})[tName] || (activeSeason === '2627' && PRESEASON_ROSTERS[tName])) renderTeamStats(tName);
      else closeTeamStats();
    }});
  }}
  const ppDiv = document.getElementById('player-view');
  if (ppDiv && ppDiv.style.display !== 'none') {{
    closePlayerProfile();
  }}
  const gpDiv = document.getElementById('gameplan-view');
  if (gpDiv && gpDiv.style.display !== 'none' && gamePlanReturnTeam) {{
    if (activeFullTeamData().some(d => d.team === gamePlanReturnTeam)) showGamePlan(gamePlanReturnTeam);
    else closeGamePlan();
  }}
  const mmDiv = document.getElementById('minmatrix-view');
  if (mmDiv && mmDiv.style.display !== 'none' && minMatrixReturnTeam) {{
    const mName = minMatrixReturnTeam;
    if (MM_SEASONS.has(activeSeason)) {{
      ensureBoxes(activeSeason, () => renderMinutesMatrix(mName));
    }} else {{
      closeMinutesMatrix();
    }}
  }}
  // Sync Rate tab season filter buttons and re-render if active
  slRateSeason = season;
  const rb17 = document.getElementById('sl-rate-btn-17');
  const rb18 = document.getElementById('sl-rate-btn-18');
  const rb19 = document.getElementById('sl-rate-btn-19');
  const rb20 = document.getElementById('sl-rate-btn-20');
  const rb22 = document.getElementById('sl-rate-btn-22');
  const rb23 = document.getElementById('sl-rate-btn-23');
  const rb24 = document.getElementById('sl-rate-btn-24');
  const rb25 = document.getElementById('sl-rate-btn-25');
  const rb26 = document.getElementById('sl-rate-btn-26');
  const rb27 = document.getElementById('sl-rate-btn-27');
  if (rb17) rb17.classList.toggle('active', season === '1617');
  if (rb18) rb18.classList.toggle('active', season === '1718');
  if (rb19) rb19.classList.toggle('active', season === '1819');
  if (rb20) rb20.classList.toggle('active', season === '1920');
  if (rb22) rb22.classList.toggle('active', season === '2122');
  if (rb23) rb23.classList.toggle('active', season === '2223');
  if (rb24) rb24.classList.toggle('active', season === '2324');
  if (rb25) rb25.classList.toggle('active', season === '2425');
  if (rb26) rb26.classList.toggle('active', season === '2526');
  if (rb27) rb27.classList.toggle('active', season === '2627');
  if (slActiveTab === 'rate') slRenderRate(season);
  if (slActiveTab === 'conf') slSwitchTab('conf', 'Conferences');  // re-render + refresh season title
  // Refresh fanmatch if it's the active view (and storylines hasn't been init'd to cover it)
  const fmDiv2 = document.getElementById('fanmatch-view');
  if (fmDiv2 && fmDiv2.style.display !== 'none') slInitFanmatch();
  // Update individual view subtitle if active
  const indDiv2 = document.getElementById('individual-view');
  if (indDiv2 && indDiv2.style.display !== 'none') {{
    const yr2 = season === '1617' ? '2016-17' : season === '1718' ? '2017-18' : season === '1819' ? '2018-19' : season === '1920' ? '2019-20' : season === '2122' ? '2021-22' : season === '2223' ? '2022-23' : season === '2324' ? '2023-24' : season === '2425' ? '2024-25' : season === '2526' ? '2025-26' : '2026-27';
    document.getElementById('page-title').textContent = 'Individual Statistics Leaderboard';
    document.getElementById('page-subtitle').textContent = yr2 + ' Season \u2014 Per-Game Averages';
  }}
  const chartsDiv2 = document.getElementById('charts-view');
  if (chartsDiv2 && chartsDiv2.style.display !== 'none') {{
    document.getElementById('page-title').textContent = 'Charts';
    document.getElementById('page-subtitle').textContent = chartSeasonLabel() + ' Season \u2014 ' + (chartScopeLabel()) + ' Scatter';
    document.getElementById('page-info').textContent = 'Use Stats Scope for Full Season or Conference Only · Top filters remove bubbles; chart focus greys context · Generated ' + TIMESTAMP;
    renderCharts();
  }}
  if (slInitialized) slReinit();
}}

function getFilterLabel() {{
  if (selTeams.size === 1) return [...selTeams][0];
  if (selConfs.size === 1) return [...selConfs][0];
  if (selTeams.size > 1) return selTeams.size + ' Teams';
  if (selConfs.size > 1) return selConfs.size + ' Conferences';
  if (curRegion !== 'All') return curRegion;
  return '';
}}

function updateTitle() {{
  const title = document.getElementById('page-title');
  const indDiv = document.getElementById('individual-view');
  const label = getFilterLabel();
  const prefix = label ? label + ' ' : '';
  if (indDiv.style.display !== 'none') {{
    title.textContent = prefix + 'Individual Statistics Leaderboard';
  }} else {{
    title.textContent = prefix + 'Team Statistics';
  }}
}}

function updateInfo() {{
  const info = document.getElementById('page-info');
  const indDiv = document.getElementById('individual-view');
  if (indDiv.style.display !== 'none') {{
    const cnt = getFilteredPlayers().length;
    info.textContent = cnt + ' qualified players \u00b7 30% minutes played minimum \u00b7 Click any column header to sort \u00b7 Generated ' + TIMESTAMP;
  }} else {{
    const cnt = getFilteredTeams().length;
    info.textContent = cnt + ' teams \u00b7 Click any column header to sort \u00b7 Generated ' + TIMESTAMP;
  }}
  updateTitle();
}}

buildConfPanel();
buildTeamPanel();

// Which columns are "lower is better" — everything else defaults to "higher is better"
const LOW = new Set([
  'drtg', 'tov_pct', 'topg', 'opp_drtg_sos',
  'opp_efg_pct', 'opp_ft_rate',
  'opp_fgp', 'opp_twop', 'opp_tpp', 'opp_ftp', 'opp_ts_pct',
]);
function bestDir(col) {{ return LOW.has(col) ? 'asc' : 'desc'; }}

function parseWins(rec) {{
  const m = (rec || '').match(/^(\\d+)/);
  return m ? parseInt(m[1], 10) : 0;
}}
const MP_GOLD = '#ffe599';
function mpGold(team) {{ return team === 'Moorpark' ? `background:${{MP_GOLD}}` : ''; }}
function mpGoldGame(g) {{ return (g.winner === 'Moorpark' || g.loser === 'Moorpark') ? `background:${{MP_GOLD}}` : ''; }}

function highlightCol(tbody, col) {{
  const table = tbody.closest('table');
  const ths = Array.from(table.querySelectorAll('thead th')).filter(th => th.dataset.col);
  const idx = ths.findIndex(th => th.dataset.col === col);
  if (idx < 0) return;
  tbody.querySelectorAll('tr').forEach(tr => {{
    const tds = tr.children;
    for (let j = 0; j < tds.length; j++) {{
      tds[j].classList.toggle('active-col', j === idx);
    }}
  }});
}}

function render(data) {{
  const tb = document.getElementById('tbody');
  tb.innerHTML = '';
  const invert = sortType !== 'str' && sortDir !== sortBest;
  data.forEach((p, i) => {{
    const rank = invert ? data.length - i : i + 1;
    const tr = document.createElement('tr');
    // Always display 'LA Pierce' in uppercase
    const schoolDisplay = p.school === 'La Pierce' ? 'LA Pierce' : p.school;
    tr.innerHTML = `
      <td>${{rank}}</td>
      <td>${{playerLink(p.name, p.school, null, p.pos)}}</td>
      <td>${{teamPageLink(p.school, 'color:inherit;text-decoration:none', schoolDisplay)}}</td>
      <td>${{p.gp}}</td>
      <td>${{p.mpg.toFixed(1)}}</td>
      <td>${{p.ppg.toFixed(1)}}</td>
      <td>${{p.orpg.toFixed(1)}}</td>
      <td>${{p.drpg.toFixed(1)}}</td>
      <td>${{p.rpg.toFixed(1)}}</td>
      <td>${{p.apg.toFixed(1)}}</td>
      <td>${{p.spg.toFixed(1)}}</td>
      <td>${{p.bpg.toFixed(1)}}</td>
      <td>${{p.topg.toFixed(1)}}</td>
      <td>${{p.fgm}}-${{p.fga}}</td>
      <td>${{p.fgp.toFixed(1)}}</td>
      <td>${{p.twom}}-${{p.twoa}}</td>
      <td>${{p.twop.toFixed(1)}}</td>
      <td>${{p.tpm}}-${{p.tpa}}</td>
      <td>${{p.tpp.toFixed(1)}}</td>
      <td>${{p.ftm}}-${{p.fta}}</td>
      <td>${{p.ftp.toFixed(1)}}</td>
      <td>${{p.dd != null ? p.dd : '—'}}</td>
      <td>${{p.td != null ? p.td : '—'}}</td>
    `;
    if (p.school === 'Moorpark') tr.querySelectorAll('td').forEach(td => td.style.background = '#ffe599');
    tb.appendChild(tr);
  }});
  highlightCol(tb, sortCol);
}}

// ── Advanced individual stats ────────────────────────────────────────────────
let indCat = null;
let indMode = 'basic';

function onIndModeChange(mode) {{
  indMode = mode;
  const advTabs = document.getElementById('ind-adv-tabs');
  const basicView = document.getElementById('basic-view');
  const advView = document.getElementById('adv-view');
  if (mode === 'advanced') {{
    if (advTabs) advTabs.style.display = '';
    basicView.style.display = 'none';
    advView.style.display = '';
    if (!indCat) {{
      const firstBtn = advTabs && advTabs.querySelector('.adv-cat-btn');
      if (firstBtn) switchIndCat(firstBtn.dataset.cat);
    }} else {{
      renderAdv(getFilteredPlayers(), indCat);
    }}
  }} else {{
    if (advTabs) advTabs.style.display = 'none';
    basicView.style.display = '';
    advView.style.display = 'none';
    indCat = null;
    render(getFilteredPlayers());
  }}
}}
const ADV_CATS = [
  {{key:'ind_ortg',  label:'ORtg',   desc:'Individual Offensive Rating (pts per 100 poss used)',    asc:false, poss_buckets:true}},
  {{key:'ind_drtg',  label:'DRtg',   desc:'Individual Defensive Rating (pts allowed per 100 poss)', asc:true}},
  {{key:'porp',      label:'PRPG!',  desc:'PORPAGATU! — points over replacement per game at that usage (Torvik 2019 formula, SOS-adjusted)', asc:false}},
  {{key:'pir',       label:'PIR',    desc:'Performance Index Rating — EuroLeague box formula, per game: (PTS + REB + AST + STL + BLK + fouls drawn) − (missed FG + missed FT + TO + fouls committed). Shots-rejected is not tracked; players with unreliable minutes excluded.', asc:false}},
  {{key:'efg_pct',   label:'eFG%',   desc:'Effective Field Goal % (3-pointers worth 1.5x)',         asc:false}},
  {{key:'ts_pct',    label:'TS%',    desc:'True Shooting % (2s, 3s, and FTs)',                      asc:false}},
  {{key:'rts',       label:'rTS%',   desc:'Relative True Shooting — his TS% minus the league average (percentage points)', asc:false}},
  {{key:'tsadd',     label:'TSAdd/100', desc:'True Shooting Added — points above a league-average shooter on the same shots, per 100 possessions on the floor', asc:false}},
  {{key:'shots100',  label:'SHOTS/100', desc:'True shot attempts (FGA + 0.44 FTA) per 100 possessions on the floor', asc:false}},
  {{key:'min_pct',   label:'%Min',   desc:'Minutes played % \u2014 player MIN / (40 \u00d7 GP)',    asc:false}},
  {{key:'usage_pct', label:'%Poss',  desc:'% of team possessions used while on floor',              asc:false}},
  {{key:'shot_pct',  label:'%Shots', desc:'% of team field goal attempts taken',                    asc:false}},
  {{key:'oreb_pct',  label:'OREB%',  desc:'Offensive Rebound % (of available offensive boards)',    asc:false}},
  {{key:'dreb_pct',  label:'DREB%',  desc:'Defensive Rebound % (of available defensive boards)',    asc:false}},
  {{key:'tov_pct',   label:'TO%',    desc:'Turnover % per possession used',                        asc:true}},
  {{key:'ast_rate',  label:'ARate',  desc:'Assist Rate \u2014 % of teammate FGs assisted',          asc:false}},
  {{key:'blk_pct',   label:'Blk%',   desc:'Block % \u2014 % of opponent 2-pt attempts blocked',    asc:false}},
  {{key:'stl_pct',   label:'Stl%',   desc:'Steal % \u2014 % of opp possessions ended with steal',  asc:false}},
  {{key:'stl100',    label:'STL/100', desc:'Steals per 100 possessions on the floor',               asc:false}},
  {{key:'blk100',    label:'BLK/100', desc:'Blocks per 100 possessions on the floor',               asc:false}},
  {{key:'ft_rate',   label:'FTRate', desc:'Free Throw Rate \u2014 FTA per FGA',                     asc:false}},
  {{key:'fc_per_40', label:'FC/40',  desc:'Personal fouls committed per 40 minutes',               asc:true}},
  {{key:'fd_per_40', label:'FD/40',  desc:'Personal fouls drawn per 40 minutes',                   asc:false}},
  {{key:'twop',      label:'2P%',    desc:'2-point field goal percentage',                         asc:false}},
  {{key:'tpp',       label:'3P%',    desc:'3-point field goal percentage',                         asc:false}},
  {{key:'tp_rts',    label:'3P rTS%', desc:'3-point True Shooting (1.5 × 3P%) minus the league average; FTs from 3-point fouls are not in box scores', asc:false}},
  {{key:'tpr',       label:'3PR',    desc:'Three-point rate — 3PA / FGA, the share of his shots that are threes', asc:false}},
  {{key:'ftp',       label:'FT%',    desc:'Free throw percentage',                                 asc:false}},
  {{key:'bpm2',      label:'OBPM',   desc:'In-house strict box-score BPM 2.0',                      asc:false}},
  {{key:'bpr',       label:'OBPR',   desc:'Bayesian Performance Rating (EvanMiya method, fitted to CCC play-by-play)', asc:false}},
  {{key:'per',       label:'PER',    desc:'Player Efficiency Rating (Hollinger; league average = 15)', asc:false}},
  {{key:'ws',        label:'OWS',    desc:'Win Shares — OWS, DWS, WS and WS/40 (Dean Oliver box-score method, normalized so league total = total wins)', asc:false}},
];
let bpm2SortCol = 'bpm';
let bpm2SortDir = 'desc';
let wsSortCol = 'ws';
let bprSortCol = 'bpr';
let bprSortDir = 'desc';
let wsSortDir = 'desc';
let ortgView = 'kenpom';   // the ORtg leaderboard: 'kenpom' (six %Poss bands) or 'tiers' (three, every team, est marked)
let porpView = 'real';     // the PRPG! leaderboard: 'real' (real minutes only) or 'all' (PRPG! (est) for the other teams too)
// A player on a team without reliable minutes, in the all-teams views: half his team's games and 4+ points or 3+
// rebounds a game (the badges' rule)
function __estQual(p, data, field) {{
  if (p[field] == null) return false;
  const g = Math.max(0, ...data.filter(q => q.school === p.school).map(q => q.gp || 0));
  return (p.gp || 0) >= 0.5 * g && ((p.ppg || 0) >= 4 || (p.rpg || 0) >= 3);
}}
const __EST = '<span style="font-size:9px;color:#888;font-weight:600">est</span>';
const __viewBtns = (cur, setter, opts) => opts.map(([k, lab]) => `<button onclick="${{setter}}='${{k}}';refreshIndividual()" style="padding:4px 12px;margin:0 3px;border-radius:5px;cursor:pointer;font-size:0.8rem;font-weight:${{cur === k ? 700 : 500}};border:1px solid #1a1f2e;background:${{cur === k ? '#1a1f2e' : '#fff'}};color:${{cur === k ? '#fff' : '#1a1f2e'}}">${{lab}}</button>`).join('');
//   // the ORtg leaderboard: 'kenpom' (six %Poss bands) or 'tiers' (three, every team, est marked)
const POSS_BUCKETS = [
  {{min: 28, max: null, label: '28%+ %Poss'}},
  {{min: 24, max: 28,   label: '24\u201328% %Poss'}},
  {{min: 20, max: 24,   label: '20\u201324% %Poss'}},
  {{min: 16, max: 20,   label: '16\u201320% %Poss'}},
  {{min: 12, max: 16,   label: '12\u201316% %Poss'}},
  {{min:  0, max: 12,   label: 'Sub-12% %Poss'}},
];
const MIN_PCT_QUAL = 30;
const ADV_CAT_MIN_PCT = {{
  efg_pct: 50,
  ts_pct: 50,
  ft_rate: 50,
}};
const ADV_CAT_ATTEMPT_MIN = {{
  twop: 'twoa',
  tpp: 'tpa',
  ftp: 'fta',
}};
const ADV_RATE_GP_MIN = 20;   // pro-rated in 2026-27: seasonGpMin
const ADV_RATE_ATTEMPTS_PER_GAME_MIN = 2.5;
const FTR_FGA_PG_MIN = 4;   // FT rate: 4+ shots a game
const ADV_RELAXED_CAT_KEYS = new Set(['efg_pct', 'ts_pct', 'ft_rate', 'twop', 'tpp', 'ftp']);
const ADV_MAKE_ATTEMPT_CAT_KEYS = new Set(['efg_pct', 'ts_pct', 'twop', 'tpp', 'ftp']);
const ADV_RELAXED_SCHOOL_CAT_CACHE = {{}};

function attemptsPerGame(p, key) {{
  return p.gp ? ((p[key] || 0) / p.gp) : 0;
}}

// EuroLeague PIR per game from season aggregates. The foul terms come from the
// per-40 rates × minutes, so players flagged with unreliable minutes (fm) are
// excluded (return null). Shots-rejected is not tracked and is omitted.
function pirValue(p) {{
  if (!p.gp || Number(p.fm) !== 0) return null;
  const fdG = (p.fd_per_40 || 0) * (p.mpg || 0) / 40;
  const fcG = (p.fc_per_40 || 0) * (p.mpg || 0) / 40;
  const missFg = ((p.fga || 0) - (p.fgm || 0)) / p.gp;
  const missFt = ((p.fta || 0) - (p.ftm || 0)) / p.gp;
  return (p.ppg || 0) + (p.rpg || 0) + (p.apg || 0) + (p.spg || 0) + (p.bpg || 0)
       + fdG - missFg - missFt - (p.topg || 0) - fcG;
}}

// ── Box-score rate stats (Databallr's glossary, from each player's season totals) ──
//   rTS%      TS% minus the league's (percentage points)          TS = PTS / (2 × (FGA + 0.44 FTA))
//   TSAdd/100 points above a league-average shooter on the same true shot attempts, per 100 possessions on the floor
//   3P rTS%   3-point TS (1.5 × 3P%) minus the league's; FTs from 3-point fouls aren't in box scores
//   3PR       3PA / FGA
//   SHOTS/100 true shot attempts (FGA + 0.44 FTA) per 100 possessions on the floor
//   STL/100, BLK/100 per 100 possessions on the floor
// Possessions on the floor = his team's possessions a game × his minutes / 40 × games, so the per-100 ones need real
// minutes (not a false-minutes team). The league is every player in the season's data.
const BOX_RATE_BASE = {{ rts: 'ts_pct', tsadd: 'ts_pct', tp_rts: 'tpp', tpr: 'tpp', shots100: 'ts_pct', stl100: 'stl_pct', blk100: 'blk_pct' }};
const __boxLgCache = new WeakMap();
function __boxLeague(pool) {{
  if (__boxLgCache.has(pool)) return __boxLgCache.get(pool);
  let pts = 0, tsa = 0, tpm = 0, tpa = 0;
  (pool || []).forEach(p => {{ pts += +p.pts || 0; tsa += (+p.fga || 0) + 0.44 * (+p.fta || 0); tpm += +p.tpm || 0; tpa += +p.tpa || 0; }});
  const lg = {{ ts: tsa ? pts / (2 * tsa) : null, tp: tpa ? 1.5 * tpm / tpa : null }};
  __boxLgCache.set(pool, lg);
  return lg;
}}
function __boxOnPoss(p) {{
  if (Number(p.fm) !== 0 || !p.mpg || !p.gp) return null;
  const t = activeFullTeamData().find(x => x.team === p.school), pace = t ? Number(t.possessions || t.tempo) : 0;
  return pace > 0 ? pace * p.mpg / 40 * p.gp : null;
}}
function boxRate(p, key) {{
  const fga = +p.fga || 0, fta = +p.fta || 0, tpa = +p.tpa || 0, tsa = fga + 0.44 * fta, lg = __boxLeague(activeFullPlayerData());
  const per100 = x => {{ const on = __boxOnPoss(p); return on ? 100 * x / on : null; }};
  switch (key) {{
    case 'rts': return tsa > 0 && lg.ts != null ? 100 * ((+p.pts || 0) / (2 * tsa) - lg.ts) : null;
    case 'tsadd': return tsa > 0 && lg.ts != null ? per100((+p.pts || 0) - lg.ts * 2 * tsa) : null;
    case 'tp_rts': return tpa > 0 && lg.tp != null ? 100 * (1.5 * (+p.tpm || 0) / tpa - lg.tp) : null;
    case 'tpr': return fga > 0 ? 100 * tpa / fga : null;
    case 'shots100': return tsa > 0 ? per100(tsa) : null;
    case 'stl100': return per100((+p.spg || 0) * p.gp);
    case 'blk100': return per100((+p.bpg || 0) * p.gp);
  }}
  return null;
}}

function advCatValue(p, catKey) {{
  if (BOX_RATE_BASE[catKey]) return boxRate(p, catKey);
  if (p[catKey] != null) return p[catKey];
  if (catKey === 'pir') return pirValue(p);
  const fga = p.fga || 0;
  if (catKey === 'efg_pct' && fga > 0) {{
    return ((p.fgm || 0) + 0.5 * (p.tpm || 0)) / fga * 100;
  }}
  if (catKey === 'ts_pct') {{
    const denom = 2 * (fga + 0.44 * (p.fta || 0));
    return denom > 0 ? (p.pts || 0) / denom * 100 : null;
  }}
  if (catKey === 'ft_rate' && fga > 0) {{
    return (p.fta || 0) / fga * 100;
  }}
  return null;
}}

function advMakeAttemptText(p, catKey) {{
  if (catKey === 'efg_pct') return `${{p.fgm || 0}}-${{p.fga || 0}}`;
  if (catKey === 'ts_pct') return `${{(p.fgm || 0) + (p.ftm || 0)}}-${{(p.fga || 0) + (p.fta || 0)}}`;
  if (catKey === 'twop') return `${{p.twom || 0}}-${{p.twoa || 0}}`;
  if (catKey === 'tpp') return `${{p.tpm || 0}}-${{p.tpa || 0}}`;
  if (catKey === 'ftp') return `${{p.ftm || 0}}-${{p.fta || 0}}`;
  return '';
}}

function advCatStandardQualifies(p, catKey) {{
  catKey = BOX_RATE_BASE[catKey] || catKey;   // a box rate stat qualifies like its base stat
  const minPct = ADV_CAT_MIN_PCT[catKey] || MIN_PCT_QUAL;
  if ((p.min_pct || 0) < minPct) return false;
  const attemptKey = ADV_CAT_ATTEMPT_MIN[catKey];
  if (attemptKey && (attemptsPerGame(p, attemptKey) < ADV_RATE_ATTEMPTS_PER_GAME_MIN || (p.gp || 0) < seasonGpMin(p))) return false;
  // FT rate is free throws per shot: a player who barely shoots isn't a free-throw-rate leader (1 FGA, 7 FTA = 700)
  if (catKey === 'ft_rate' && (attemptsPerGame(p, 'fga') < FTR_FGA_PG_MIN || (p.gp || 0) < seasonGpMin(p))) return false;
  return true;
}}

function advCatRelaxedQualifies(p, catKey) {{
  catKey = BOX_RATE_BASE[catKey] || catKey;   // a box rate stat qualifies like its base stat
  if (catKey === 'efg_pct') {{
    return (p.gp || 0) >= seasonGpMin(p) && attemptsPerGame(p, 'fga') >= EFG_FGA_PG_MIN;
  }}
  if (catKey === 'ts_pct') {{
    return (p.gp || 0) >= seasonGpMin(p) && attemptsPerGame(p, 'fga') + attemptsPerGame(p, 'fta') >= TS_ATT_PG_MIN;
  }}
  if (catKey === 'ft_rate') {{
    return (p.gp || 0) >= seasonGpMin(p) && attemptsPerGame(p, 'fga') >= FTR_FGA_PG_MIN;
  }}
  const attemptKey = ADV_CAT_ATTEMPT_MIN[catKey];
  if (attemptKey) {{
    return (p.gp || 0) >= seasonGpMin(p) && attemptsPerGame(p, attemptKey) >= ADV_RATE_ATTEMPTS_PER_GAME_MIN;
  }}
  return false;
}}

function advSchoolNeedsRelaxedCat(school, catKey) {{
  if (!ADV_RELAXED_CAT_KEYS.has(catKey)) return false;
  const cacheKey = school + '|' + catKey;
  if (cacheKey in ADV_RELAXED_SCHOOL_CAT_CACHE) return ADV_RELAXED_SCHOOL_CAT_CACHE[cacheKey];
  const schoolPlayers = DATA.filter(p => p.school === school);
  const northOrSouth = schoolPlayers.some(p => p.region === 'North' || p.region === 'South');
  if (!northOrSouth) {{
    ADV_RELAXED_SCHOOL_CAT_CACHE[cacheKey] = false;
    return false;
  }}
  // False-minutes teams always use the relaxed (attempts-based) path: their
  // min_pct values come from unreliable minutes, even though eFG%/TS%/FT rate
  // themselves are now computed from box totals.
  if (schoolPlayers.length && schoolPlayers.every(p => p.fm)) {{
    ADV_RELAXED_SCHOOL_CAT_CACHE[cacheKey] = true;
    return true;
  }}
  const hasStandardEligiblePlayer = schoolPlayers.some(p => advCatStandardQualifies(p, catKey) && advCatValue(p, catKey) != null);
  ADV_RELAXED_SCHOOL_CAT_CACHE[cacheKey] = !hasStandardEligiblePlayer;
  return !hasStandardEligiblePlayer;
}}

function advCatQualifies(p, catKey) {{
  if (advSchoolNeedsRelaxedCat(p.school, catKey)) {{
    return advCatRelaxedQualifies(p, catKey);
  }}
  return advCatStandardQualifies(p, catKey);
}}

function switchIndCat(key) {{
  indCat = key;
  document.querySelectorAll('.adv-cat-btn').forEach(btn => {{
    btn.classList.toggle('active', btn.dataset.cat === key);
  }});
  const cat = ADV_CATS.find(c => c.key === key);
  if (cat) {{
    const th = document.getElementById('adv-stat-th');
    if (th) {{ th.textContent = cat.label; th.title = cat.desc; }}
  }}
  renderAdv(getFilteredPlayers(), key);
}}

function sortBpm2(col) {{
  if (bpm2SortCol === col) {{
    bpm2SortDir = bpm2SortDir === 'desc' ? 'asc' : 'desc';
  }} else {{
    bpm2SortCol = col;
    bpm2SortDir = col === 'school' || col === 'name' ? 'asc' : 'desc';
  }}
  if (indCat === 'bpm2') renderAdv(getFilteredPlayers(), 'bpm2');
}}

function sortWs(col) {{
  if (wsSortCol === col) {{
    wsSortDir = wsSortDir === 'desc' ? 'asc' : 'desc';
  }} else {{
    wsSortCol = col;
    wsSortDir = 'desc';
  }}
  if (indCat === 'ws') renderAdv(getFilteredPlayers(), 'ws');
}}

function renderWs(data) {{
  const tb = document.getElementById('adv-tbody');
  if (!tb) return;
  tb.innerHTML = '';
  document.querySelectorAll('.ws-th').forEach(th => th.style.display = '');
  const volumeTh = document.getElementById('adv-volume-th');
  if (volumeTh) volumeTh.style.display = 'none';
  const statTh = document.getElementById('adv-stat-th');
  if (statTh) {{
    statTh.textContent = 'OWS';
    statTh.title = 'Offensive Win Shares';
    statTh.style.cursor = 'pointer';
    statTh.onclick = () => sortWs('ows');
  }}
  const pool = data
    .filter(p => p.ws != null && p.ows != null && p.dws != null)
    .sort((a, b) => {{
      const va = Number(a[wsSortCol] ?? -Infinity);
      const vb = Number(b[wsSortCol] ?? -Infinity);
      return wsSortDir === 'asc' ? va - vb : vb - va;
    }});
  pool.forEach((p, i) => {{
    const tr = tb.insertRow();
    const schoolDisplay = p.school === 'La Pierce' ? 'LA Pierce' : p.school;
    tr.innerHTML = `<td>${{i+1}}</td><td>${{playerLink(p.name, p.school, null, p.pos)}}</td><td>${{teamPageLink(p.school,'color:inherit;text-decoration:none',schoolDisplay)}}</td><td>${{p.gp}}</td><td>${{Number(p.ows).toFixed(2)}}</td><td>${{Number(p.dws).toFixed(2)}}</td><td>${{Number(p.ws).toFixed(2)}}</td><td>${{p.ws40 != null ? Number(p.ws40).toFixed(3) : '—'}}</td>`;
    if (p.school === 'Moorpark') tr.querySelectorAll('td').forEach(td => td.style.background = '#ffe599');
  }});
}}

function sortBpr(col) {{
  if (bprSortCol === col) {{
    bprSortDir = bprSortDir === 'desc' ? 'asc' : 'desc';
  }} else {{
    bprSortCol = col;
    bprSortDir = 'desc';
  }}
  if (indCat === 'bpr') renderAdv(getFilteredPlayers(), 'bpr');
}}

// BPR (compute_bpr.py): box stats weighted by what they say about on-court results, then the play-by-play stints
// (teammates and opponents on the floor adjusted for), shrunk toward that box prior. CCC average = 0.
function renderBpr(data) {{
  const tb = document.getElementById('adv-tbody');
  if (!tb) return;
  tb.innerHTML = '';
  document.querySelectorAll('.bpr-th').forEach(th => th.style.display = '');
  const volumeTh = document.getElementById('adv-volume-th');
  if (volumeTh) volumeTh.style.display = 'none';
  const statTh = document.getElementById('adv-stat-th');
  if (statTh) {{
    statTh.textContent = 'OBPR';
    statTh.title = 'Offensive BPR: points per 100 possessions above CCC average, with nine average players';
    statTh.style.cursor = 'pointer';
    statTh.onclick = () => sortBpr('obpr');
  }}
  const f = (v, d) => v == null ? '—' : Number(v).toFixed(d);
  const sg = v => v == null ? '—' : (v > 0 ? '+' : '') + Number(v).toFixed(1);
  const pool = data
    .filter(p => p.bpr != null)
    .sort((a, b) => {{
      const va = Number(a[bprSortCol] ?? -Infinity), vb = Number(b[bprSortCol] ?? -Infinity);
      return bprSortDir === 'asc' ? va - vb : vb - va;
    }});
  pool.forEach((p, i) => {{
    const tr = tb.insertRow();
    const schoolDisplay = p.school === 'La Pierce' ? 'LA Pierce' : p.school;
    tr.innerHTML = `<td>${{i+1}}</td><td>${{playerLink(p.name, p.school, null, p.pos)}}</td><td>${{teamPageLink(p.school,'color:inherit;text-decoration:none',schoolDisplay)}}</td><td>${{p.gp}}</td><td>${{f(p.obpr, 2)}}</td><td>${{f(p.dbpr, 2)}}</td><td><b>${{f(p.bpr, 2)}}</b></td><td>${{f(p.box_bpr, 2)}}</td><td>${{f(p.bpm_pos, 1)}}</td><td>${{f(p.bpm_role, 1)}}</td><td>${{p.bpr_poss || '—'}}</td><td>${{p.bpr_poss ? sg(p.bpr_aem) : '—'}}</td><td>${{p.bpr_poss ? (p.bpr_pm > 0 ? '+' : '') + p.bpr_pm : '—'}}</td>`;
    if (p.school === 'Moorpark') tr.querySelectorAll('td').forEach(td => td.style.background = '#ffe599');
  }});
}}

function renderBpm2(data) {{
  const tb = document.getElementById('adv-tbody');
  if (!tb) return;
  tb.innerHTML = '';
  document.querySelectorAll('.ws-th').forEach(th => th.style.display = 'none');
  document.querySelectorAll('.bpm2-th').forEach(th => th.style.display = '');
  const volumeTh = document.getElementById('adv-volume-th');
  if (volumeTh) volumeTh.style.display = 'none';
  const statTh = document.getElementById('adv-stat-th');
  if (statTh) {{
    statTh.textContent = 'OBPM';
    statTh.title = 'In-house strict offensive box plus-minus';
    statTh.style.cursor = 'pointer';
    statTh.onclick = () => sortBpm2('obpm');
  }}
  const pool = data
    .filter(p => p.bpm != null && p.obpm != null && p.dbpm != null && p.vorp != null)
    .sort((a, b) => {{
      let va = a[bpm2SortCol], vb = b[bpm2SortCol];
      if (bpm2SortCol === 'name' || bpm2SortCol === 'school') {{
        va = (va || '').toLowerCase();
        vb = (vb || '').toLowerCase();
        if (va < vb) return bpm2SortDir === 'asc' ? -1 : 1;
        if (va > vb) return bpm2SortDir === 'asc' ? 1 : -1;
        return 0;
      }}
      va = Number(va ?? -Infinity);
      vb = Number(vb ?? -Infinity);
      return bpm2SortDir === 'asc' ? va - vb : vb - va;
    }});
  pool.forEach((p, i) => {{
    const tr = tb.insertRow();
    const schoolDisplay = p.school === 'La Pierce' ? 'LA Pierce' : p.school;
    tr.innerHTML = `<td>${{i+1}}</td><td>${{playerLink(p.name, p.school, null, p.pos)}}</td><td>${{teamPageLink(p.school,'color:inherit;text-decoration:none',schoolDisplay)}}</td><td>${{p.bpm_gp || p.gp}}</td><td>${{Number(p.obpm).toFixed(2)}}</td><td>${{Number(p.dbpm).toFixed(2)}}</td><td>${{Number(p.bpm).toFixed(2)}}</td><td>${{Number(p.vorp).toFixed(3)}}</td>`;
    if (p.school === 'Moorpark') tr.querySelectorAll('td').forEach(td => td.style.background = '#ffe599');
  }});
}}

function renderAdv(data, catKey) {{
  const cat = ADV_CATS.find(c => c.key === catKey);
  if (!cat) return;
  const tb = document.getElementById('adv-tbody');
  if (!tb) return;
  tb.innerHTML = '';
  document.querySelectorAll('.bpm2-th').forEach(th => th.style.display = 'none');
  document.querySelectorAll('.ws-th').forEach(th => th.style.display = 'none');
  document.querySelectorAll('.bpr-th').forEach(th => th.style.display = 'none');
  const statTh = document.getElementById('adv-stat-th');
  const volumeTh = document.getElementById('adv-volume-th');
  const showMakeAttempt = ADV_MAKE_ATTEMPT_CAT_KEYS.has(catKey);
  if (volumeTh) volumeTh.style.display = showMakeAttempt ? '' : 'none';
  if (statTh) {{
    statTh.style.cursor = '';
    statTh.onclick = null;
  }}
  if (catKey === 'bpm2') {{
    renderBpm2(data);
    return;
  }}
  if (catKey === 'ws') {{
    renderWs(data);
    return;
  }}
  if (catKey === 'bpr') {{
    renderBpr(data);
    return;
  }}
  const qualified = data.filter(p => advCatQualifies(p, catKey));
  if (cat.poss_buckets) {{
    // Two views: KenPom's six %Poss bands (real minutes only), or three tiers with every team in them: Primary (over 24%
    // usage), Rotation (16-24%), Limited (under 16%); players on teams without reliable minutes by ORtg (est) and role
    // (est) (update_advanced_analytics: the right tier about 4 times in 5 where real minutes exist), marked est.
    const vt = tb.insertRow(), vc = vt.insertCell();
    vc.colSpan = showMakeAttempt ? 6 : 5;
    vc.style.cssText = 'text-align:center;padding:8px 4px;background:#fff';
    const vb = (k, lab) => `<button onclick="ortgView='${{k}}';refreshIndividual()" style="padding:4px 12px;margin:0 3px;border-radius:5px;cursor:pointer;font-size:0.8rem;font-weight:${{ortgView === k ? 700 : 500}};border:1px solid #1a1f2e;background:${{ortgView === k ? '#1a1f2e' : '#fff'}};color:${{ortgView === k ? '#fff' : '#1a1f2e'}}">${{lab}}</button>`;
    vc.innerHTML = vb('kenpom', 'KenPom bands') + vb('tiers', '3 tiers (all teams)');
  }}
  if (cat.poss_buckets && ortgView === 'tiers') {{
    const teamGp = {{}};
    data.forEach(p => {{ teamGp[p.school] = Math.max(teamGp[p.school] || 0, p.gp || 0); }});
    // placeholder-minute players: half the team's games and 4+ points or 3+ rebounds a game (the badges' rule)
    const estQual = p => p.ind_ortg == null && p.role_est && __estQual(p, data, 'ortg_est');
    const tierOf = p => p.ind_ortg != null && p.usage_pct != null ? (p.usage_pct > 24 ? 'Primary' : p.usage_pct >= 16 ? 'Rotation' : 'Limited') : p.role_est;
    const rows = qualified.filter(p => p.ind_ortg != null && p.usage_pct != null && p.usage_pct <= 40)
      .concat(data.filter(estQual));
    const val = p => p.ind_ortg != null ? p.ind_ortg : p.ortg_est;
    [['Primary', 'Primary (over 24% of possessions used)'], ['Rotation', 'Rotation (16\u201324%)'], ['Limited', 'Limited (under 16%)']].forEach(([t, label]) => {{
      const pool = rows.filter(p => tierOf(p) === t).sort((a, b) => val(b) - val(a)).slice(0, 100);
      if (!pool.length) return;
      const htr = tb.insertRow(), htd = htr.insertCell();
      htd.colSpan = showMakeAttempt ? 6 : 5;
      htd.className = 'adv-section-hdr';
      htd.textContent = label;
      pool.forEach((p, i) => {{
        const tr = tb.insertRow();
        const schoolDisplay = p.school === 'La Pierce' ? 'LA Pierce' : p.school;
        const est = p.ind_ortg == null;
        const tail = est ? (p.usg_est != null ? ` (${{p.usg_est.toFixed(1)}} ` + __EST + ')' : ' ' + __EST) : ` (${{p.usage_pct.toFixed(1)}})`;
        tr.innerHTML = `<td>${{i+1}}</td><td>${{playerLink(p.name, p.school, null, p.pos)}}</td><td>${{teamPageLink(p.school,'color:inherit;text-decoration:none',schoolDisplay)}}</td><td>${{p.gp}}</td><td>${{val(p).toFixed(1)}}${{tail}}</td>`;
        if (p.school === 'Moorpark') tr.querySelectorAll('td').forEach(td => td.style.background = '#ffe599');
      }});
    }});
    const nr = tb.insertRow(), nc = nr.insertCell();
    nc.colSpan = showMakeAttempt ? 6 : 5;
    nc.style.cssText = 'font-size:0.75rem;color:#666;padding:8px;background:#fff;white-space:normal';
    nc.innerHTML = '<div style="width:0;min-width:100%"></div>';   // the note wraps to the table's width, never widens it
    nc.firstChild.textContent = 'Real minutes: ORtg (usage). est: the team\u2019s box scores have no reliable minutes, so ORtg, usage (about 1.7 points off where real minutes exist) and the tier are estimated from the box score (the tier is right about 4 times in 5 where real minutes exist); those players qualify with half their team\u2019s games and 4+ points or 3+ rebounds a game.';
    return;
  }}
  if (cat.poss_buckets) {{
    POSS_BUCKETS.forEach(bucket => {{
      const pool = qualified
        .filter(p => advCatValue(p, catKey) != null && p.usage_pct != null && p.usage_pct <= 40 && p.usage_pct >= bucket.min && (bucket.max == null || p.usage_pct < bucket.max))
        .sort((a, b) => cat.asc ? advCatValue(a, catKey) - advCatValue(b, catKey) : advCatValue(b, catKey) - advCatValue(a, catKey))
        .slice(0, 100);
      if (pool.length === 0) return;
      const htr = tb.insertRow();
      const htd = htr.insertCell();
      htd.colSpan = showMakeAttempt ? 6 : 5;
      htd.className = 'adv-section-hdr';
      htd.textContent = bucket.label;
      pool.forEach((p, i) => {{
        const tr = tb.insertRow();
        const schoolDisplay = p.school === 'La Pierce' ? 'LA Pierce' : p.school;
        const val = advCatValue(p, catKey);
        const statVal = typeof val === 'number' ? val.toFixed(1) : '\u2014';
        const poss = p.usage_pct != null ? ` (${{p.usage_pct.toFixed(1)}})` : '';
        const maCell = showMakeAttempt ? `<td>${{advMakeAttemptText(p, catKey)}}</td>` : '';
        tr.innerHTML = `<td>${{i+1}}</td><td>${{playerLink(p.name, p.school, null, p.pos)}}</td><td>${{teamPageLink(p.school,'color:inherit;text-decoration:none',schoolDisplay)}}</td><td>${{p.gp}}</td>${{maCell}}<td>${{statVal}}${{poss}}</td>`;
        if (p.school === 'Moorpark') tr.querySelectorAll('td').forEach(td => td.style.background = '#ffe599');
      }});
    }});
  }} else if (catKey === 'porp') {{
    // Two views: real minutes only, or every team: PRPG! (est) (the PRPG! formula on ORtg (est) and the box-score usage /
    // %Min estimate; 0.07 off on 2022-23 to 2025-26 real-minutes players) for teams without reliable minutes, marked est.
    const vt = tb.insertRow(), vc = vt.insertCell();
    vc.colSpan = 5;
    vc.style.cssText = 'text-align:center;padding:8px 4px;background:#fff';
    vc.innerHTML = __viewBtns(porpView, 'porpView', [['real', 'Real minutes'], ['all', 'All teams (est)']]);
    const val = p => p.porp != null ? p.porp : p.porp_est;
    const pool = qualified.filter(p => p.porp != null)
      .concat(porpView === 'all' ? data.filter(p => p.porp == null && __estQual(p, data, 'porp_est')) : [])
      .sort((a, b) => val(b) - val(a)).slice(0, 100);
    pool.forEach((p, i) => {{
      const tr = tb.insertRow();
      const schoolDisplay = p.school === 'La Pierce' ? 'LA Pierce' : p.school;
      tr.innerHTML = `<td>${{i+1}}</td><td>${{playerLink(p.name, p.school, null, p.pos)}}</td><td>${{teamPageLink(p.school,'color:inherit;text-decoration:none',schoolDisplay)}}</td><td>${{p.gp}}</td><td>${{val(p).toFixed(1)}}${{p.porp == null ? ' ' + __EST : ''}}</td>`;
      if (p.school === 'Moorpark') tr.querySelectorAll('td').forEach(td => td.style.background = '#ffe599');
    }});
  }} else {{
    const pool = qualified
      .filter(p => advCatValue(p, catKey) != null && (catKey !== 'usage_pct' || advCatValue(p, catKey) <= 40))
      .sort((a, b) => cat.asc ? advCatValue(a, catKey) - advCatValue(b, catKey) : advCatValue(b, catKey) - advCatValue(a, catKey))
      .slice(0, 100);
    pool.forEach((p, i) => {{
      const tr = tb.insertRow();
      const schoolDisplay = p.school === 'La Pierce' ? 'LA Pierce' : p.school;
      const val = advCatValue(p, catKey);
      const fmt = typeof val === 'number' ? val.toFixed(1) : '\u2014';
      const maCell = showMakeAttempt ? `<td>${{advMakeAttemptText(p, catKey)}}</td>` : '';
      tr.innerHTML = `<td>${{i+1}}</td><td>${{playerLink(p.name, p.school, null, p.pos)}}</td><td>${{teamPageLink(p.school,'color:inherit;text-decoration:none',schoolDisplay)}}</td><td>${{p.gp}}</td>${{maCell}}<td>${{fmt}}</td>`;
      if (p.school === 'Moorpark') tr.querySelectorAll('td').forEach(td => td.style.background = '#ffe599');
    }});
  }}
}}

function refreshIndividual() {{
  if (indMode === 'advanced' && indCat !== null) {{
    renderAdv(getFilteredPlayers(), indCat);
  }} else if (indMode !== 'advanced') {{
    render(getFilteredPlayers());
  }}
}}

let sortCol = 'ppg';
let sortDir = 'desc';
let sortType = 'num';
let sortBest = 'desc';

function doSort(col, type) {{
  if (col === sortCol) {{
    sortDir = sortDir === 'desc' ? 'asc' : 'desc';
  }} else {{
    sortCol = col;
    sortType = type;
    const bd = bestDir(col);
    sortDir = type === 'str' ? 'asc' : bd;
    sortBest = type === 'str' ? 'asc' : bd;
  }}

  activeData.sort((a, b) => {{
    let va = a[col], vb = b[col];
    if (type === 'str') {{
      va = (va || '').toLowerCase();
      vb = (vb || '').toLowerCase();
      return sortDir === 'asc' ? va.localeCompare(vb) : vb.localeCompare(va);
    }}
    if (va == null) va = -1e9;   // a column a scope doesn't have (DD / TD outside full-season stats) sorts last
    if (vb == null) vb = -1e9;
    return sortDir === 'asc' ? va - vb : vb - va;
  }});

  // Update header styles
  document.querySelectorAll('th').forEach(th => {{
    th.classList.remove('active', 'asc', 'desc');
    if (th.dataset.col === col) {{
      th.classList.add('active', sortDir);
    }}
  }});

  refreshIndividual();
}}

// Click handlers
document.querySelectorAll('th[data-col]').forEach(th => {{
  if (th.dataset.col === 'rank') return;
  th.addEventListener('click', () => doSort(th.dataset.col, th.dataset.type));
}});

// ── Keep your spot across a page refresh (view + scroll position) ──
// All guarded: any failure falls back to the normal default view below.
let __curView = 'team';
function __lbSnapshot() {{
  try {{
    const vis = (id) => {{ const e = document.getElementById(id); return e && e.style.display !== 'none'; }};
    let st;
    if (vis('lineups-view') && typeof lineupsReturnTeam !== 'undefined' && lineupsReturnTeam) st = {{ k: 'lineups', t: lineupsReturnTeam }};
    else if (vis('team-detail-view') && typeof currentTeam !== 'undefined' && currentTeam) st = {{ k: 'team', t: currentTeam.team }};
    else st = {{ k: 'view', v: __curView || 'team' }};
    st.y = window.scrollY || window.pageYOffset || 0;
    sessionStorage.setItem('lbNav', JSON.stringify(st));
  }} catch (e) {{}}
}}
let __lbThr = null;
function __lbThrottle() {{ if (__lbThr) return; __lbThr = setTimeout(() => {{ __lbThr = null; __lbSnapshot(); }}, 250); }}
function __lbRestore() {{
  try {{
    const raw = sessionStorage.getItem('lbNav'); if (!raw) return false;
    const st = JSON.parse(raw);
    if (st.k === 'lineups' && st.t && typeof showLineups === 'function') {{
      if (typeof showTeamDetail === 'function') showTeamDetail(st.t);  // hides main views first
      showLineups(st.t);
    }}
    else if (st.k === 'team' && st.t && typeof showTeamDetail === 'function') showTeamDetail(st.t);
    else if (st.k === 'view' && st.v && typeof showView === 'function') showView(st.v);
    else return false;
    const y = st.y || 0;  // re-apply scroll a few times to win over views' own scrollTo(0,0)
    if (y > 0) {{ let n = 0; const iv = setInterval(() => {{ window.scrollTo(0, y); if (++n >= 12) clearInterval(iv); }}, 50); }}
    return true;
  }} catch (e) {{ return false; }}
}}
window.addEventListener('scroll', __lbThrottle, {{ passive: true }});
window.addEventListener('beforeunload', __lbSnapshot);

// Initial render. If a saved spot exists, DON'T show the default view yet — wait
// for DOMContentLoaded and restore then (the deep-view render fns reference consts
// declared later in this script, so restoring at parse time hits the temporal dead
// zone). No saved spot → show the default immediately. Either way the main view
// never flashes before the restored deep view.
render(getFilteredPlayers());
if (sessionStorage.getItem('lbNav')) {{
  const __doRestore = () => {{
    document.documentElement.classList.remove('lb-restoring');  // re-enable normal display, then restore
    if (!__lbRestore()) showView('team');
  }};
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', __doRestore);
  else __doRestore();
}} else {{
  document.documentElement.classList.remove('lb-restoring');
  showView('team');
}}

function getOppAdjMsg(team, val) {{
  const abs = Math.abs(val);
  if (abs < 0.05) {{
    return team + ' performs at a similar level against both good and bad teams.';
  }} else if (val > 0 && abs < 0.15) {{
    return team + ' plays a little better against good teams than bad teams. They are slightly better than expected against tough opposition but are slightly worse against weaker opponents.';
  }} else if (val > 0) {{
    return team + ' plays much better against good teams than bad teams. They tend to have their best performances against stronger opponents and really thrive when facing tougher competition.';
  }} else if (abs < 0.15) {{
    return team + ' plays a little worse against good teams than bad teams. They tend to play slightly better than expected against weaker opposition but are slightly worse against tougher opponents.';
  }} else {{
    return team + ' plays much worse against good teams than bad teams. They tend to have their best performances against weaker opponents but really struggle against stronger teams on their schedule.';
  }}
}}

function getPaceAdjMsg(team, val) {{
  const abs = Math.abs(val);
  if (abs < 0.05) {{
    return team + ' performs at a similar level regardless of the pace of the game.';
  }} else if (val > 0 && abs < 0.15) {{
    return team + ' plays a little better in faster paced games. They have slightly stronger performances in games with more possessions but are a little worse in games with less possessions.';
  }} else if (val > 0) {{
    return team + ' plays much better in faster paced games. They have stronger performances in games with more possessions but are worse in games with less possessions.';
  }} else if (abs < 0.15) {{
    return team + ' plays a little better in slower paced games. They have slightly stronger performances in games with less possessions but are a little worse in games with more possessions.';
  }} else {{
    return team + ' plays much better in slower paced games. They have stronger performances in games with less possessions but are worse in games with more possessions.';
  }}
}}

// --- Team table ---
function buildColRanks() {{
  const _fsBR = activeSeason === '1617' ? TEAM_DATA_1617 : activeSeason === '1718' ? TEAM_DATA_1718 : activeSeason === '1819' ? TEAM_DATA_1819 : activeSeason === '1920' ? TEAM_DATA_1920 : activeSeason === '2122' ? TEAM_DATA_2021 : activeSeason === '2223' ? TEAM_DATA_2022 : activeSeason === '2324' ? TEAM_DATA_2023 : activeSeason === '2425' ? TEAM_DATA_2024 : activeSeason === '2526' ? TEAM_DATA_2025 : TEAM_DATA;
  const valid = activeTeamData.filter(d => d.ortg > 0);
  const fsValid = _fsBR.filter(d => d.ortg > 0);
  function rankCol(pool, key, lowBetter) {{
    const sorted = [...pool].filter(d => d[key] != null).sort((a,b) => lowBetter ? a[key]-b[key] : b[key]-a[key]);
    const map = {{}};
    sorted.forEach((d,i) => {{ map[d.team] = i+1; }});
    return map;
  }}
  return {{
    tempo: rankCol(valid, 'tempo', false),
    ortg: rankCol(valid, 'ortg', false),
    drtg: rankCol(valid, 'drtg', true),
    net_rtg: rankCol(valid, 'net_rtg', false),
    efg_pct: rankCol(valid, 'efg_pct', false),
    oreb_pct: rankCol(valid, 'oreb_pct', false),
    tov_pct: rankCol(valid, 'tov_pct', true),
    ft_rate: rankCol(valid, 'ft_rate', false),
    luck: rankCol(valid, 'luck', false),
    opp_ortg: rankCol(fsValid, 'opp_ortg', false),
    opp_drtg_sos: rankCol(fsValid, 'opp_drtg_sos', true),
    sos: rankCol(fsValid, 'sos', false),
    ncsos: rankCol(fsValid, 'ncsos', false),
    opp_efg_pct: rankCol(valid, 'opp_efg_pct', true),
    dreb_pct: rankCol(valid, 'dreb_pct', false),
    opp_tov_pct: rankCol(valid, 'opp_tov_pct', false),
    opp_ft_rate: rankCol(valid, 'opp_ft_rate', true),
    ts_pct:  rankCol(valid, 'ts_pct',  false),
    twop:    rankCol(valid, 'twop',    false),
    tpp:     rankCol(valid, 'tpp',     false),
    ftp:     rankCol(valid, 'ftp',     false),
    ast_pct:   rankCol(valid, 'ast_pct',   false),
    ast_ratio: rankCol(valid, 'ast_ratio', false),
    ast_tov:   rankCol(valid, 'ast_tov',   false),
    nst_pct:   rankCol(valid, 'nst_pct',   true),
    tpa_pct:   rankCol(valid, 'tpa_pct',   false),
    stl_to:    rankCol(valid, 'stl_to',    false),
    stl_pct:   rankCol(valid, 'stl_pct',   false),
    blk_pct:   rankCol(valid, 'blk_pct',   false),
    hkm_pct:   rankCol(valid, 'hkm_pct',   false),
    drebpg:    rankCol(valid, 'drebpg',    false),
    spg:       rankCol(valid, 'spg',       false),
    bpg:       rankCol(valid, 'bpg',       false),
    opp_tpa_pct: rankCol(valid, 'opp_tpa_pct', true),
    opp_ts_pct:  rankCol(valid, 'opp_ts_pct',  true),
    opp_twop:    rankCol(valid, 'opp_twop',    true),
    opp_tpp:     rankCol(valid, 'opp_tpp',     true),
    opp_ftp:     rankCol(valid, 'opp_ftp',     true),
    opp_ast_pct: rankCol(valid, 'opp_ast_pct', true),
    pfpg:      rankCol(valid.filter(d => !d.pf_unreliable), 'pfpg',   true),
    pf_eff:    rankCol(valid.filter(d => !d.pf_unreliable), 'pf_eff', false),
    stl_pf:    rankCol(valid.filter(d => !d.pf_unreliable), 'stl_pf', false),
    blk_pf:    rankCol(valid.filter(d => !d.pf_unreliable), 'blk_pf', false),
  }};
}}

function renderTeams(data) {{
  const tb = document.getElementById('team-tbody');
  tb.innerHTML = '';
  const colRanks = buildColRanks();
  const rk = (col, team) => {{ const r = colRanks[col]?.[team]; return r ? `<span style="font-size:0.65rem;color:#8b95a3;margin-left:4px;vertical-align:middle">${{r}}</span>` : ''; }};
  const invert = teamSortType !== 'str' && teamSortDir !== teamSortBest;
  data.forEach((t, i) => {{
    const rank = invert ? data.length - i : i + 1;
    const tr = document.createElement('tr');
    // Always use full-season data for Record, Conf, Opp ORTG, Opp DRTG, SOS, NCSOS
    const _fsPool = activeSeason === '1617' ? TEAM_DATA_1617 : activeSeason === '1718' ? TEAM_DATA_1718 : activeSeason === '1819' ? TEAM_DATA_1819 : activeSeason === '1920' ? TEAM_DATA_1920 : activeSeason === '2122' ? TEAM_DATA_2021 : activeSeason === '2223' ? TEAM_DATA_2022 : activeSeason === '2324' ? TEAM_DATA_2023 : activeSeason === '2425' ? TEAM_DATA_2024 : activeSeason === '2526' ? TEAM_DATA_2025 : TEAM_DATA;
    const fs = _fsPool.find(d => d.team === t.team) || t;
    tr.innerHTML = `
      <td>${{rank}}</td>
      <td style="text-align:left;font-weight:700">${{teamPageLink(t.team)}}</td>
      <td>${{t.gp}}</td>
      <td>${{fs.record}}</td>
      <td>${{fs.conf}}</td>
      <td>${{Number(t.tempo).toFixed(1)}}${{rk('tempo',t.team)}}</td>
      <td>${{Number(t.ortg).toFixed(1)}}${{rk('ortg',t.team)}}</td>
      <td>${{Number(t.drtg).toFixed(1)}}${{rk('drtg',t.team)}}</td>
      <td>${{Number(t.net_rtg).toFixed(1)}}${{rk('net_rtg',t.team)}}</td>
      <td style="padding:0 4px"><div class="opp-bar-wrap" data-opptip="${{getOppAdjMsg(t.team, t.opp_adjust)}}"><div style="position:relative;width:50px;height:14px;background:transparent;border-radius:2px"><div style="position:absolute;top:0;height:100%;border-radius:2px;${{t.opp_adjust >= 0 ? `left:50%;width:${{Math.min(Math.abs(t.opp_adjust)/0.35*50,50)}}%;background:#c0564a` : `right:50%;width:${{Math.min(Math.abs(t.opp_adjust)/0.35*50,50)}}%;background:#4a7fb5`}}"></div><div style="position:absolute;left:50%;top:0;width:1px;height:100%;background:#aab3bf"></div></div></div></td>
      <td style="padding:0 4px"><div class="pace-bar-wrap" data-pacetip="${{getPaceAdjMsg(t.team, t.pace_adjust)}}"><div style="position:relative;width:50px;height:14px;background:transparent;border-radius:2px"><div style="position:absolute;top:0;height:100%;border-radius:2px;${{t.pace_adjust >= 0 ? `left:50%;width:${{Math.min(Math.abs(t.pace_adjust)/0.35*50,50)}}%;background:#d08437` : `right:50%;width:${{Math.min(Math.abs(t.pace_adjust)/0.35*50,50)}}%;background:#4a7fb5`}}"></div><div style="position:absolute;left:50%;top:0;width:1px;height:100%;background:#aab3bf"></div></div></div></td>
      <td>${{Number(fs.opp_ortg).toFixed(1)}}${{rk('opp_ortg',t.team)}}</td>
      <td>${{Number(fs.opp_drtg_sos).toFixed(1)}}${{rk('opp_drtg_sos',t.team)}}</td>
      <td>${{Number(fs.sos).toFixed(1)}}${{rk('sos',t.team)}}</td>
      <td>${{Number(fs.ncsos).toFixed(1)}}${{rk('ncsos',t.team)}}</td>
      <td>${{t.luck != null ? (t.luck >= 0 ? '+' : '') + t.luck.toFixed(2) : '—'}}${{rk('luck',t.team)}}</td>
    `;
    applyTeamStatsRowColor(tr, t.team);
    tb.appendChild(tr);
  }});
  highlightCol(tb, teamSortCol);
  applyTeamModeOffenseColumns();
  renderTeamsBasic(data);
  renderTeamsBasicDefense(data);
  renderTeamsAdvOffense(data);
  renderTeamsAdvDefense(data);
}}

// One decimal, or "—" for a number that isn't known (a team with no box score of its own yet)
function __n1(v, unit) {{ return v == null ? '\u2014' : Number(v).toFixed(1) + (unit || ''); }}

function renderTeamsBasic(data) {{
  const tb = document.getElementById('team-basic-tbody');
  if (!tb) return;
  tb.innerHTML = '';
  const _fsPool = activeSeason === '1617' ? TEAM_DATA_1617 : activeSeason === '1718' ? TEAM_DATA_1718 : activeSeason === '1819' ? TEAM_DATA_1819 : activeSeason === '1920' ? TEAM_DATA_1920 : activeSeason === '2122' ? TEAM_DATA_2021 : activeSeason === '2223' ? TEAM_DATA_2022 : activeSeason === '2324' ? TEAM_DATA_2023 : activeSeason === '2425' ? TEAM_DATA_2024 : activeSeason === '2526' ? TEAM_DATA_2025 : TEAM_DATA;
  data.forEach((t, i) => {{
    const fs = _fsPool.find(d => d.team === t.team) || t;
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td>${{i + 1}}</td>
      <td style="text-align:left;font-weight:700">${{teamPageLink(t.team)}}</td>
      <td>${{t.gp}}</td>
      <td>${{fs.record}}</td>
      <td>${{fs.conf}}</td>
      <td>${{__n1(t.ppg)}}</td>
      <td>${{__n1(t.opp_ppg)}}</td>
      <td>${{__n1(t.fgp, '%')}}</td>
      <td>${{__n1(t.twop, '%')}}</td>
      <td>${{__n1(t.tpp, '%')}}</td>
      <td>${{__n1(t.ftp, '%')}}</td>
      <td>${{__n1(t.orebpg)}}</td>
      <td>${{__n1(t.drebpg)}}</td>
      <td>${{__n1(t.rpg)}}</td>
      <td>${{__n1(t.apg)}}</td>
      <td>${{__n1(t.spg)}}</td>
      <td>${{__n1(t.bpg)}}</td>
      <td>${{__n1(t.topg)}}</td>
      <td>${{__n1(t.pfpg)}}</td>
    `;
    applyTeamStatsRowColor(tr, t.team);
    tb.appendChild(tr);
  }});
}}

function renderTeamsBasicDefense(data) {{
  const tb = document.getElementById('team-basic-defense-tbody');
  if (!tb) return;
  tb.innerHTML = '';
  const _fsPool = activeSeason === '1617' ? TEAM_DATA_1617 : activeSeason === '1718' ? TEAM_DATA_1718 : activeSeason === '1819' ? TEAM_DATA_1819 : activeSeason === '1920' ? TEAM_DATA_1920 : activeSeason === '2122' ? TEAM_DATA_2021 : activeSeason === '2223' ? TEAM_DATA_2022 : activeSeason === '2324' ? TEAM_DATA_2023 : activeSeason === '2425' ? TEAM_DATA_2024 : activeSeason === '2526' ? TEAM_DATA_2025 : TEAM_DATA;
  data.forEach((t, i) => {{
    const fs = _fsPool.find(d => d.team === t.team) || t;
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td>${{i + 1}}</td>
      <td style="text-align:left;font-weight:700">${{teamPageLink(t.team)}}</td>
      <td>${{t.gp}}</td>
      <td>${{fs.record}}</td>
      <td>${{fs.conf}}</td>
      <td>${{__n1(t.opp_ppg)}}</td>
      <td>${{__n1(t.opp_fgp, '%')}}</td>
      <td>${{__n1(t.opp_twop, '%')}}</td>
      <td>${{__n1(t.opp_tpp, '%')}}</td>
      <td>${{__n1(t.opp_ftp, '%')}}</td>
      <td>${{__n1(t.opp_orebpg)}}</td>
      <td>${{__n1(t.opp_drebpg)}}</td>
      <td>${{__n1(t.opp_rpg)}}</td>
      <td>${{__n1(t.opp_apg)}}</td>
      <td>${{__n1(t.opp_spg)}}</td>
      <td>${{__n1(t.opp_bpg)}}</td>
      <td>${{__n1(t.opp_topg)}}</td>
      <td>${{__n1(t.opp_pfpg)}}</td>
    `;
    applyTeamStatsRowColor(tr, t.team);
    tb.appendChild(tr);
  }});
}}

function applyTeamModeOffenseColumns() {{
  const table = document.getElementById('team-leaderboard');
  if (!table) return;
  const hideCols = currentTeamMode === 'basic' ? new Set([10, 11, 12, 13, 14, 15, 16]) : new Set();
  table.querySelectorAll('thead th').forEach((th, idx) => {{
    th.style.display = hideCols.has(idx + 1) ? 'none' : '';
  }});
  table.querySelectorAll('tbody tr').forEach(tr => {{
    Array.from(tr.children).forEach((td, idx) => {{
      td.style.display = hideCols.has(idx + 1) ? 'none' : '';
    }});
  }});
}}

let teamSortCol = 'net_rtg';
let teamSortDir = 'desc';
let teamSortType = 'num';
let teamSortBest = 'desc';
let basicSortCol = 'net_rtg';
let basicSortDir = 'desc';
let basicDefSortCol = 'net_rtg';
let basicDefSortDir = 'desc';
let advOffSortCol = 'net_rtg';
let advOffSortDir = 'desc';
let advDefSortCol = 'drtg';
let advDefSortDir = 'asc';

function doTeamSort(col, type) {{
  if (col === teamSortCol) {{
    teamSortDir = teamSortDir === 'desc' ? 'asc' : 'desc';
  }} else {{
    teamSortCol = col;
    teamSortType = type;
    const bd = bestDir(col);
    teamSortDir = type === 'str' ? 'asc' : bd;
    teamSortBest = type === 'str' ? 'asc' : bd;
  }}
  const FS_COLS = new Set(['gp','record','conf','opp_ortg','opp_drtg_sos','sos','ncsos','team']);
  const _fsSortPool = activeSeason === '1617' ? TEAM_DATA_1617 : activeSeason === '1718' ? TEAM_DATA_1718 : activeSeason === '1819' ? TEAM_DATA_1819 : activeSeason === '1920' ? TEAM_DATA_1920 : activeSeason === '2122' ? TEAM_DATA_2021 : activeSeason === '2223' ? TEAM_DATA_2022 : activeSeason === '2425' ? TEAM_DATA_2024 : activeSeason === '2526' ? TEAM_DATA_2025 : TEAM_DATA;
  activeTeamData.sort((a, b) => {{
    let sa = a, sb = b;
    if (FS_COLS.has(col)) {{
      sa = _fsSortPool.find(d => d.team === a.team) || a;
      sb = _fsSortPool.find(d => d.team === b.team) || b;
    }}
    let va = sa[col], vb = sb[col];
    if (type === 'rec') {{
      va = parseWins(va); vb = parseWins(vb);
      return teamSortDir === 'asc' ? va - vb : vb - va;
    }}
    if (type === 'str') {{
      va = (va || '').toLowerCase();
      vb = (vb || '').toLowerCase();
      return teamSortDir === 'asc' ? va.localeCompare(vb) : vb.localeCompare(va);
    }}
    return teamSortDir === 'asc' ? va - vb : vb - va;
  }});
  document.querySelectorAll('th[data-table="team"]').forEach(th => {{
    th.classList.remove('active', 'asc', 'desc');
    if (th.dataset.col === col) th.classList.add('active', teamSortDir);
  }});
  renderTeams(getFilteredTeams());
}}

document.querySelectorAll('th[data-table="team"]').forEach(th => {{
  if (th.dataset.col === 'rank') return;
  th.addEventListener('click', () => doTeamSort(th.dataset.col, th.dataset.type));
}});

renderTeams(getFilteredTeams());

// --- Defense table ---
function renderDefense(data) {{
  const tb = document.getElementById('team-defense-tbody');
  tb.innerHTML = '';
  const colRanks = buildColRanks();
  const rk = (col, team) => {{ const r = colRanks[col]?.[team]; return r ? `<span style="font-size:0.65rem;color:#8b95a3;margin-left:4px;vertical-align:middle">${{r}}</span>` : ''; }};
  const invert = defSortType !== 'str' && defSortDir !== defSortBest;
  data.forEach((t, i) => {{
    const rank = invert ? data.length - i : i + 1;
    const tr = document.createElement('tr');
    // Always use full-season data for Record, Conf, Opp ORTG, Opp DRTG, SOS, NCSOS
    const _fsPool2 = activeSeason === '1617' ? TEAM_DATA_1617 : activeSeason === '1718' ? TEAM_DATA_1718 : activeSeason === '1819' ? TEAM_DATA_1819 : activeSeason === '1920' ? TEAM_DATA_1920 : activeSeason === '2122' ? TEAM_DATA_2021 : activeSeason === '2223' ? TEAM_DATA_2022 : activeSeason === '2324' ? TEAM_DATA_2023 : activeSeason === '2425' ? TEAM_DATA_2024 : activeSeason === '2526' ? TEAM_DATA_2025 : TEAM_DATA;
    const fs = _fsPool2.find(d => d.team === t.team) || t;
    tr.innerHTML = `
      <td>${{rank}}</td>
      <td style="text-align:left;font-weight:700">${{teamPageLink(t.team)}}</td>
      <td>${{t.gp}}</td>
      <td>${{fs.record}}</td>
      <td>${{fs.conf}}</td>
      <td>${{Number(t.tempo).toFixed(1)}}${{rk('tempo',t.team)}}</td>
      <td>${{Number(t.ortg).toFixed(1)}}${{rk('ortg',t.team)}}</td>
      <td>${{Number(t.drtg).toFixed(1)}}${{rk('drtg',t.team)}}</td>
      <td>${{Number(t.net_rtg).toFixed(1)}}${{rk('net_rtg',t.team)}}</td>
      <td style="border-left:2px solid #9aa5b1">${{__n1(t.efg_pct)}}${{rk('efg_pct',t.team)}}</td>
      <td>${{__n1(t.tov_pct)}}${{rk('tov_pct',t.team)}}</td>
      <td>${{__n1(t.oreb_pct)}}${{rk('oreb_pct',t.team)}}</td>
      <td>${{__n1(t.ft_rate)}}${{rk('ft_rate',t.team)}}</td>
      <td style="border-left:2px solid #9aa5b1">${{__n1(t.opp_efg_pct)}}${{rk('opp_efg_pct',t.team)}}</td>
      <td>${{__n1(t.dreb_pct)}}${{rk('dreb_pct',t.team)}}</td>
      <td>${{__n1(t.opp_tov_pct)}}${{rk('opp_tov_pct',t.team)}}</td>
      <td>${{__n1(t.opp_ft_rate)}}${{rk('opp_ft_rate',t.team)}}</td>
    `;
    applyTeamStatsRowColor(tr, t.team);
    tb.appendChild(tr);
  }});
  highlightCol(tb, defSortCol);
}}

let defSortCol = 'net_rtg';
let defSortDir = 'desc';
let defSortType = 'num';
let defSortBest = 'desc';

function doDefSort(col, type) {{
  if (col === defSortCol) {{
    defSortDir = defSortDir === 'desc' ? 'asc' : 'desc';
  }} else {{
    defSortCol = col;
    defSortType = type;
    const bd = bestDir(col);
    defSortDir = type === 'str' ? 'asc' : bd;
    defSortBest = type === 'str' ? 'asc' : bd;
  }}
  const FS_COLS2 = new Set(['gp','record','conf','opp_ortg','opp_drtg_sos','sos','ncsos','team']);
  const _fsSortPool2 = activeSeason === '2425' ? TEAM_DATA_2024 : activeSeason === '2526' ? TEAM_DATA_2025 : TEAM_DATA;
  activeTeamData.sort((a, b) => {{
    let sa = a, sb = b;
    if (FS_COLS2.has(col)) {{
      sa = _fsSortPool2.find(d => d.team === a.team) || a;
      sb = _fsSortPool2.find(d => d.team === b.team) || b;
    }}
    let va = sa[col], vb = sb[col];
    if (type === 'rec') {{
      va = parseWins(va); vb = parseWins(vb);
      return defSortDir === 'asc' ? va - vb : vb - va;
    }}
    if (type === 'str') {{
      va = (va || '').toLowerCase();
      vb = (vb || '').toLowerCase();
      return defSortDir === 'asc' ? va.localeCompare(vb) : vb.localeCompare(va);
    }}
    return defSortDir === 'asc' ? va - vb : vb - va;
  }});
  document.querySelectorAll('th[data-table="def"]').forEach(th => {{
    th.classList.remove('active', 'asc', 'desc');
    if (th.dataset.col === col) th.classList.add('active', defSortDir);
  }});
  renderDefense(getFilteredTeams());
}}

document.querySelectorAll('th[data-table="def"]').forEach(th => {{
  if (th.dataset.col === 'rank') return;
  th.addEventListener('click', () => doDefSort(th.dataset.col, th.dataset.type));
}});

renderDefense(getFilteredTeams());

// --- Universe Chart ---
const CONF_ABBREV = {{
  'WSC North': 'WSN', 'WSC South': 'WSS',
  'Orange Empire Athletic': 'OEA', 'Pacific Coast Athletic': 'PCA',
  'South Coast-South': 'SCS', 'South Coast-North': 'SCN',
  'Inland Empire Athletic': 'IEA', 'Coast-North': 'CN',
  'Big Eight': 'Big8', 'Coast-South': 'CS',
  'Bay Valley': 'BV', 'Central Valley': 'CV', 'Golden Valley': 'GV',
}};

const UNI_STATS = [
  {{ key: 'net_rtg', label: 'NetRtg', low: false, section: 'main' }},
  {{ key: 'ortg', label: 'ORtg', low: false, section: 'main' }},
  {{ key: 'drtg', label: 'DRtg', low: true, section: 'main' }},
  {{ key: 'tempo', label: 'Tempo', low: false, section: 'main' }},
  {{ key: 'efg_pct', label: 'eFG%', low: false, section: 'offense' }},
  {{ key: 'tov_pct', label: 'TO%', low: true, section: 'offense' }},
  {{ key: 'oreb_pct', label: 'OR%', low: false, section: 'offense' }},
  {{ key: 'ft_rate', label: 'FTR', low: false, section: 'offense' }},
  {{ key: 'ftp', label: 'FT%', low: false, section: 'offense2' }},
  {{ key: 'twop', label: '2P%', low: false, section: 'offense2' }},
  {{ key: 'tpp', label: '3P%', low: false, section: 'offense2' }},
  {{ key: 'tpa_pct', label: '3PA%', low: false, section: 'offense2' }},
  {{ key: 'ts_pct', label: 'TS%', low: false, section: 'offense2' }},
  {{ key: 'opp_efg_pct', label: 'eFG%', low: true, section: 'defense' }},
  {{ key: 'opp_tov_pct', label: 'TO%', low: false, section: 'defense' }},
  {{ key: 'dreb_pct', label: 'DR%', low: false, section: 'defense' }},
  {{ key: 'opp_ft_rate', label: 'FTR', low: true, section: 'defense' }},
  {{ key: 'opp_ftp', label: 'FT%', low: true, section: 'defense2' }},
  {{ key: 'opp_twop', label: '2P%', low: true, section: 'defense2' }},
  {{ key: 'opp_tpp', label: '3P%', low: true, section: 'defense2' }},
  {{ key: 'opp_tpa_pct', label: '3PA%', low: true, section: 'defense2' }},
  {{ key: 'opp_ts_pct', label: 'TS%', low: true, section: 'defense2' }},
];

let uniMode = 'ranks';
let uniStat = 'net_rtg';
let uniHighlightConfs = new Set();
let uniLabelTeams = new Set();
let uniHighlightRegion = null;

// Color gradient: neon green (#1) -> white (middle) -> neon red (last)
function rankToColor(rank, total) {{
  const t = (rank - 1) / Math.max(total - 1, 1);
  let r, g, b;
  if (t <= 0.5) {{
    const p = t / 0.5;
    r = Math.round(255 * p);
    g = 255;
    b = Math.round(255 * p);
  }} else {{
    const p = (t - 0.5) / 0.5;
    r = 255;
    g = Math.round(255 * (1 - p));
    b = Math.round(255 * (1 - p));
  }}
  return 'rgb(' + r + ',' + g + ',' + b + ')';
}}
function rankToStroke(rank, total) {{
  const t = (rank - 1) / Math.max(total - 1, 1);
  let r, g, b;
  if (t <= 0.5) {{
    const p = t / 0.5;
    r = Math.round(180 * p);
    g = 180;
    b = Math.round(180 * p);
  }} else {{
    const p = (t - 0.5) / 0.5;
    r = 180;
    g = Math.round(180 * (1 - p));
    b = Math.round(180 * (1 - p));
  }}
  return 'rgb(' + r + ',' + g + ',' + b + ')';
}}

function buildUniSidebar() {{
  const col = document.getElementById('uni-stat-col');
  col.innerHTML = '';
  // Header (static labels, not clickable)
  const hdr = document.createElement('div');
  hdr.className = 'uni-stat-header';
  const rH = document.createElement('span');
  rH.textContent = 'Ranks';
  rH.style.fontWeight = '700';
  const vH = document.createElement('span');
  vH.textContent = 'Values';
  vH.style.fontWeight = '700';
  hdr.appendChild(rH); hdr.appendChild(vH);
  col.appendChild(hdr);

  let lastSection = '';
  UNI_STATS.forEach(s => {{
    if (s.section !== lastSection) {{
      lastSection = s.section;
      if (s.section === 'offense') {{
        const lbl = document.createElement('div');
        lbl.className = 'uni-section-label';
        lbl.textContent = 'Offense';
        col.appendChild(lbl);
      }} else if (s.section === 'defense') {{
        const lbl = document.createElement('div');
        lbl.className = 'uni-section-label';
        lbl.textContent = 'Defense';
        col.appendChild(lbl);
      }}
    }}
    const row = document.createElement('div');
    row.className = 'uni-stat-row';
    const rSpan = document.createElement('span');
    rSpan.textContent = s.label;
    rSpan.style.cursor = 'pointer';
    rSpan.style.fontWeight = (uniStat === s.key && uniMode === 'ranks') ? '700' : '400';
    rSpan.onclick = (e) => {{
      e.stopPropagation();
      uniStat = s.key; uniMode = 'ranks';
      buildUniSidebar(); renderUniverse();
    }};
    const vSpan = document.createElement('span');
    vSpan.textContent = s.label;
    vSpan.style.cursor = 'pointer';
    vSpan.style.fontWeight = (uniStat === s.key && uniMode === 'values') ? '700' : '400';
    vSpan.onclick = (e) => {{
      e.stopPropagation();
      uniStat = s.key; uniMode = 'values';
      buildUniSidebar(); renderUniverse();
    }};
    row.appendChild(rSpan); row.appendChild(vSpan);
    col.appendChild(row);
  }});

  // Conference & Region list
  const confCol = document.getElementById('uni-conf-col');
  confCol.innerHTML = '';

  // "Conference:" header
  const confHeader = document.createElement('div');
  confHeader.className = 'uni-section-label';
  confHeader.style.marginTop = '0';
  confHeader.style.marginBottom = '3px';
  confHeader.textContent = 'Conference:';
  confCol.appendChild(confHeader);

  // Compute avg net_rtg per conference from active data, sort desc
  const confNetMap = {{}};
  ALL_CONFS.forEach(c => {{
    const members = activeTeamData.filter(t => t.conference === c && t.net_rtg != null);
    confNetMap[c] = members.length ? members.reduce((s, t) => s + t.net_rtg, 0) / members.length : null;
  }});
  // only the conferences that season had (12/1: 2026-27 listed Pacific Coast-North / -South and WSC East, 2017-19 ones)
  const sortedConfs = [...ALL_CONFS].filter(c => confNetMap[c] != null).sort((a, b) => {{
    const av = confNetMap[a], bv = confNetMap[b];
    if (av == null && bv == null) return 0;
    if (av == null) return 1;
    if (bv == null) return -1;
    return bv - av;
  }});

  sortedConfs.forEach(c => {{
    const div = document.createElement('div');
    div.className = 'uni-conf-item' + (uniHighlightConfs.has(c) ? ' active' : '');
    div.style.display = 'flex';
    div.style.justifyContent = 'space-between';
    div.style.gap = '6px';
    const abbr = document.createElement('span');
    abbr.textContent = CONF_ABBREV[c] || c;
    const netLbl = document.createElement('span');
    const nv = confNetMap[c];
    netLbl.textContent = nv != null ? (nv >= 0 ? '+' : '') + nv.toFixed(1) : '';
    netLbl.style.color = '#999';
    netLbl.style.fontSize = '10px';
    netLbl.style.alignSelf = 'center';
    div.appendChild(abbr);
    div.appendChild(netLbl);
    div.onclick = () => {{
      uniHighlightRegion = null;
      if (uniHighlightConfs.has(c)) {{
        uniHighlightConfs.delete(c);
      }} else {{
        uniHighlightConfs.add(c);
      }}
      uniLabelTeams.clear();
      buildUniSidebar();
      renderUniverse();
    }};
    confCol.appendChild(div);
  }});

  // "Region:" header
  const regHeader = document.createElement('div');
  regHeader.className = 'uni-section-label';
  regHeader.style.marginTop = '12px';
  regHeader.textContent = 'Region:';
  confCol.appendChild(regHeader);

  ['North', 'South'].forEach(region => {{
    const div = document.createElement('div');
    div.className = 'uni-conf-item' + (uniHighlightRegion === region ? ' active' : '');
    div.textContent = region;
    div.onclick = () => {{
      if (uniHighlightRegion === region) {{
        uniHighlightRegion = null;
        uniHighlightConfs.clear();
      }} else {{
        uniHighlightRegion = region;
        uniHighlightConfs.clear();
        ALL_CONFS.forEach(c => {{
          if (CONF_SECTIONS[c] === region) uniHighlightConfs.add(c);
        }});
      }}
      uniLabelTeams.clear();
      buildUniSidebar();
      renderUniverse();
    }};
    confCol.appendChild(div);
  }});

  const resetDiv = document.createElement('div');
  resetDiv.className = 'uni-reset';
  resetDiv.textContent = 'Reset';
  resetDiv.style.display = (uniHighlightConfs.size > 0 || uniHighlightRegion) ? 'block' : 'none';
  resetDiv.onclick = () => {{
    uniHighlightConfs.clear();
    uniHighlightRegion = null;
    uniLabelTeams.clear();
    buildUniSidebar();
    renderUniverse();
  }};
  confCol.appendChild(resetDiv);
}}

function computeUniRanks(data, key, lowIsBetter) {{
  const valid = data.filter(t => t[key] != null);
  valid.sort((a, b) => lowIsBetter ? a[key] - b[key] : b[key] - a[key]);
  const ranks = {{}};
  valid.forEach((t, i) => {{ ranks[t.team] = i + 1; }});
  data.forEach(t => {{ if (!(t.team in ranks)) ranks[t.team] = data.length; }});
  return ranks;
}}

function renderUniverse() {{
  const svg = document.getElementById('universe-svg');
  if (!svg) return;
  svg.innerHTML = '';

  const data = activeTeamData.filter(t => t.ortg > 0 && t.drtg > 0);
  if (data.length === 0) return;

  let W = 750; const H = 700;
  svg.setAttribute('viewBox', '0 0 750 700'); svg.style.width = ''; svg.style.height = ''; svg.style.maxWidth = ''; svg.style.display = ''; svg.style.margin = '';
  const margin = {{ top: 25, right: 20, bottom: 25, left: 90 }};
  let plotW = W - margin.left - margin.right;
  const plotH = H - margin.top - margin.bottom;

  // Averages
  const avgOrtg = data.reduce((s, t) => s + t.ortg, 0) / data.length;
  const avgDrtg = data.reduce((s, t) => s + t.drtg, 0) / data.length;

  // Compute plot coordinates
  const points = data.map(t => ({{
    ...t,
    ux: (t.ortg - avgOrtg) - (avgDrtg - t.drtg),
    uy: t.net_rtg
  }}));

  const xs = points.map(p => p.ux);
  const ys = points.map(p => p.uy);
  let xRange = Math.max(Math.abs(Math.min(...xs)), Math.abs(Math.max(...xs))) * 1.2;
  const yPad = (Math.max(...ys) - Math.min(...ys)) * 0.06;
  const yGridMin = Math.floor((Math.min(...ys) - yPad) / 10) * 10;
  const yGridMax = Math.ceil((Math.max(...ys) + yPad) / 10) * 10;

  // the same scale across and up (KenPom's): one rating point is as wide as it is tall, so the ORtg / DRtg lines
  // cross at right angles; the plot narrows to fit (centered), never wider than before
  {{
    const k = plotH / (yGridMax - yGridMin);
    if (2 * xRange * k <= plotW) {{ plotW = 2 * xRange * k; W = margin.left + plotW + margin.right; }}
    // (a plot that would need to be wider than before keeps its old shape)
    svg.setAttribute('viewBox', `0 0 ${{W.toFixed(1)}} ${{H}}`);
    // as tall as the window allows (the chart is tall and narrow): height from the screen, width from the shape,
    // never wider than the space beside the panel
    if (((svg.parentNode && svg.parentNode.clientWidth) || 750) >= 520) {{ svg.style.height = 'max(560px, calc(100vh - 200px))'; svg.style.width = 'auto'; svg.style.maxWidth = '100%'; }}
    else svg.style.width = '100%';     // a phone: the whole width, height from the shape
    svg.style.display = 'block'; svg.style.margin = '0 auto';
  }}
  const scaleX = v => margin.left + (v + xRange) / (2 * xRange) * plotW;
  const scaleY = v => margin.top + (yGridMax - v) / (yGridMax - yGridMin) * plotH;

  const ns = 'http://www.w3.org/2000/svg';

  // Diagonal ORtg / DRtg lines (KenPom's): y = NetRtg = ORtg - DRtg and x = ORtg + DRtg - (avgOrtg + avgDrtg), so
  // ORtg = c is the line x = 2c - S - y and DRtg = c is x = 2c - S + y (S = avgOrtg + avgDrtg). Drawn first (behind
  // the NetRtg lines and the bubbles), clipped to the plot; every 5 points, every 10 on a narrow screen (no labels).
  {{
    const S = avgOrtg + avgDrtg;
    const narrow = ((svg.parentNode && svg.parentNode.clientWidth) || 750) < 520;   // the chart area, not the (now narrower) svg
    const step = narrow ? 10 : 5;
    const kx = plotW / (2 * xRange), ky = plotH / (yGridMax - yGridMin);
    const clip = document.createElementNS(ns, 'clipPath');
    clip.setAttribute('id', 'uni-plot-clip');
    const cr = document.createElementNS(ns, 'rect');
    cr.setAttribute('x', margin.left); cr.setAttribute('y', margin.top);
    cr.setAttribute('width', plotW); cr.setAttribute('height', plotH);
    clip.appendChild(cr);
    const defs = document.createElementNS(ns, 'defs');
    defs.appendChild(clip);
    svg.appendChild(defs);
    const grp = document.createElementNS(ns, 'g');
    grp.setAttribute('clip-path', 'url(#uni-plot-clip)');
    svg.appendChild(grp);
    // the rating range the plot covers: x + y = 2*ORtg - S, x - y = 2*DRtg - S at the corners
    const cs = [[-xRange, yGridMin], [-xRange, yGridMax], [xRange, yGridMin], [xRange, yGridMax]];
    const span = f => {{ const v = cs.map(f); return [Math.min(...v), Math.max(...v)]; }};
    const oR = span(([x, y]) => (x + y + S) / 2), dR = span(([x, y]) => (x - y + S) / 2);
    const inPlot = (x, y) => x >= -xRange - 1e-9 && x <= xRange + 1e-9 && y >= yGridMin - 1e-9 && y <= yGridMax + 1e-9;
    const draw = (kind, c, sgn) => {{       // x = 2c - S + sgn*y  (sgn -1: ORtg, +1: DRtg)
      const xAt = y => 2 * c - S + sgn * y, yAt = x => sgn * (x - 2 * c + S);
      const pts = [[xAt(yGridMin), yGridMin], [xAt(yGridMax), yGridMax], [-xRange, yAt(-xRange)], [xRange, yAt(xRange)]]
        .filter(([x, y]) => inPlot(x, y)).sort((a, b) => b[1] - a[1]);
      if (pts.length < 2) return;
      const [a, b] = [pts[0], pts[pts.length - 1]];
      const ln = document.createElementNS(ns, 'line');
      ln.setAttribute('x1', scaleX(a[0])); ln.setAttribute('y1', scaleY(a[1]));
      ln.setAttribute('x2', scaleX(b[0])); ln.setAttribute('y2', scaleY(b[1]));
      ln.setAttribute('class', 'uni-diag');
      grp.appendChild(ln);
      if (narrow) return;
      // label where the line meets a side of the plot (the two sets of lines meet in pairs on the top and bottom
      // edges, never on the sides): ORtg on the left side when it gets there, else the right; DRtg the reverse
      const side = (xe) => {{ const y = yAt(xe); return y >= yGridMin && y <= yGridMax ? [xe, y] : null; }};
      const order = sgn < 0 ? [-xRange, xRange] : [xRange, -xRange];
      const hit = side(order[0]) || side(order[1]);
      if (!hit) return;
      const inward = hit[0] < 0 ? 1 : -1;            // step along the line into the plot
      const inset = sgn < 0 ? 22 : 62;                // the two sets meet in pairs on an edge: their labels sit apart
      const dxp = inward * inset, dyp = -sgn * inward * inset;  // 45 degrees on screen: x and y move the same
      const lx = scaleX(hit[0]) + dxp, ly = scaleY(hit[1]) + dyp;
      let ang = Math.atan2(dyp, dxp) * 180 / Math.PI;
      if (ang > 90) ang -= 180; else if (ang < -90) ang += 180;
      const tx = document.createElementNS(ns, 'text');
      tx.setAttribute('x', lx); tx.setAttribute('y', ly - 3);
      tx.setAttribute('text-anchor', 'middle');
      tx.setAttribute('class', 'uni-diag-lbl');
      tx.setAttribute('transform', `rotate(${{ang.toFixed(1)}} ${{lx.toFixed(1)}} ${{ly.toFixed(1)}})`);
      tx.textContent = kind + '=' + c;
      grp.appendChild(tx);
    }};
    for (let c = Math.ceil(oR[0] / step) * step; c <= oR[1]; c += step) draw('ORtg', c, -1);
    for (let c = Math.ceil(dR[0] / step) * step; c <= dR[1]; c += step) draw('DRtg', c, 1);
    // the x-axis's own units along the bottom: distance from the center line
    const xStep = xRange > 25 ? 10 : 5;
    for (let v = -Math.floor(xRange / xStep) * xStep; v <= xRange; v += xStep) {{
      if (narrow && v % 20) continue;
      const tk = document.createElementNS(ns, 'text');
      tk.setAttribute('x', scaleX(v)); tk.setAttribute('y', H - margin.bottom + 15);
      tk.setAttribute('text-anchor', 'middle');
      tk.setAttribute('class', 'uni-diag-tick');
      tk.textContent = v > 0 ? '+' + v : String(v);
      svg.appendChild(tk);
    }}
  }}

  // Horizontal grid lines
  for (let gy = yGridMin; gy <= yGridMax; gy += 10) {{
    const y = scaleY(gy);
    const line = document.createElementNS(ns, 'line');
    line.setAttribute('x1', margin.left);
    line.setAttribute('x2', W - margin.right);
    line.setAttribute('y1', y); line.setAttribute('y2', y);
    line.setAttribute('stroke', gy === 0 ? '#999' : '#ddd');
    line.setAttribute('stroke-width', gy === 0 ? '1.5' : '0.5');
    svg.appendChild(line);

    const txt = document.createElementNS(ns, 'text');
    txt.setAttribute('x', margin.left - 6);
    txt.setAttribute('y', y + 4);
    txt.setAttribute('text-anchor', 'end');
    txt.setAttribute('font-size', '11');
    txt.setAttribute('fill', '#666');
    txt.textContent = 'NetRtg=' + gy;
    svg.appendChild(txt);
  }}

  // Vertical center line
  const cx = scaleX(0);
  const cLine = document.createElementNS(ns, 'line');
  cLine.setAttribute('x1', cx); cLine.setAttribute('x2', cx);
  cLine.setAttribute('y1', margin.top);
  cLine.setAttribute('y2', H - margin.bottom);
  cLine.setAttribute('stroke', '#c0392b');
  cLine.setAttribute('stroke-width', '1');
  cLine.setAttribute('stroke-dasharray', '5,3');
  svg.appendChild(cLine);

  // Ranks
  const statInfo = UNI_STATS.find(s => s.key === uniStat);
  const ranks = computeUniRanks(data, uniStat, statInfo ? statInfo.low : false);

  const R = 11;     // bubble radius (was 15)
  const GAP_PAD = 0; // line gaps cut exactly to bubble edge

  // Conference avg NetRtg lines — rendered BEFORE bubbles so dots sit on top
  if (uniHighlightConfs.size > 0) {{
    uniHighlightConfs.forEach(conf => {{
      const confTeams = points.filter(p => p.conference === conf);
      if (confTeams.length === 0) return;
      const avgNet = confTeams.reduce((s, p) => s + p.net_rtg, 0) / confTeams.length;
      const ly = scaleY(avgNet);
      const x1 = margin.left, x2 = W - margin.right;

      // Compute gap intervals from ALL highlighted bubbles near this line
      const gaps = [];
      points.forEach(p => {{
        if (!(uniHighlightConfs.has(p.conference))) return;
        const px = scaleX(p.ux);
        const py = scaleY(p.uy);
        const dy = Math.abs(py - ly);
        const r = R + GAP_PAD;
        if (dy < r) {{
          const hw = Math.sqrt(r * r - dy * dy);
          gaps.push([px - hw, px + hw]);
        }}
      }});

      // Merge overlapping gaps
      gaps.sort((a, b) => a[0] - b[0]);
      const merged = [];
      for (const g of gaps) {{
        if (merged.length && g[0] <= merged[merged.length-1][1]) {{
          merged[merged.length-1][1] = Math.max(merged[merged.length-1][1], g[1]);
        }} else {{
          merged.push([...g]);
        }}
      }}

      // Draw line segments between gaps
      const drawSeg = (sx, ex) => {{
        if (ex <= sx) return;
        const seg = document.createElementNS(ns, 'line');
        seg.setAttribute('x1', sx); seg.setAttribute('x2', ex);
        seg.setAttribute('y1', ly); seg.setAttribute('y2', ly);
        seg.setAttribute('stroke', '#27ae60');
        seg.setAttribute('stroke-width', '1.5');
        svg.appendChild(seg);
      }};

      let cur = x1;
      for (const [gx1, gx2] of merged) {{
        drawSeg(cur, Math.max(cur, gx1));
        cur = Math.max(cur, gx2);
      }}
      drawSeg(cur, x2);
    }});
  }}

  // Sort so highlighted bubbles render on top
  const sorted = [...points].sort((a, b) => {{
    const aH = uniHighlightConfs.size === 0 || uniHighlightConfs.has(a.conference);
    const bH = uniHighlightConfs.size === 0 || uniHighlightConfs.has(b.conference);
    return (aH ? 1 : 0) - (bH ? 1 : 0);
  }});

  sorted.forEach(p => {{
    const px = scaleX(p.ux);
    const py = scaleY(p.uy);
    const highlighted = uniHighlightConfs.size === 0 || uniHighlightConfs.has(p.conference);
    const dimmed = !highlighted;

    const g = document.createElementNS(ns, 'g');
    g.style.cursor = dimmed ? 'default' : 'pointer';

    const circle = document.createElementNS(ns, 'circle');
    circle.setAttribute('cx', px); circle.setAttribute('cy', py);
    circle.setAttribute('r', R);
    circle.setAttribute('opacity', '0.75');
    if (dimmed) {{
      circle.setAttribute('fill', '#e0e0e0');
      circle.setAttribute('stroke', '#ccc');
      circle.setAttribute('opacity', '0.5');
    }} else {{
      const rk = ranks[p.team] || data.length;
      circle.setAttribute('fill', rankToColor(rk, data.length));
      if (p.team === 'Moorpark') {{
        circle.setAttribute('stroke', '#d4a017');
        circle.setAttribute('stroke-width', '3');
      }} else {{
        circle.setAttribute('stroke', rankToStroke(rk, data.length));
      }}
    }}
    circle.setAttribute('stroke-width', '1.5');
    g.appendChild(circle);

    // Bubble text
    const txt = document.createElementNS(ns, 'text');
    txt.setAttribute('x', px); txt.setAttribute('y', py + 4);
    txt.setAttribute('text-anchor', 'middle');
    txt.setAttribute('font-size', uniMode === 'values' ? '7.5' : '8.5');
    txt.setAttribute('font-weight', '700');
    txt.setAttribute('fill', dimmed ? '#aaa' : '#000');
    txt.setAttribute('pointer-events', 'none');

    let displayVal;
    if (uniMode === 'ranks') {{
      displayVal = ranks[p.team] || '';
    }} else {{
      const v = p[uniStat];
      if (v == null) displayVal = '';
      else {{
        const s = v.toFixed(1);
        displayVal = s.length > 5 ? Math.round(v).toString() : s;
      }}
    }}
    txt.textContent = displayVal;
    g.appendChild(txt);

    // Click to show/hide team name
    if (!dimmed) {{
      g.addEventListener('click', () => {{
        if (uniLabelTeams.has(p.team)) {{
          uniLabelTeams.delete(p.team);
        }} else {{
          uniLabelTeams.add(p.team);
        }}
        renderUniverse();
      }});
    }}
    svg.appendChild(g);

    // Show label if team is clicked, conference filter is active, or region selected
    const showLabel = highlighted && (uniLabelTeams.has(p.team) || uniHighlightConfs.size > 0 || uniHighlightRegion);
    if (showLabel) {{
      const label = document.createElementNS(ns, 'text');
      label.setAttribute('x', px); label.setAttribute('y', py - R - 4);
      label.setAttribute('text-anchor', 'middle');
      label.setAttribute('font-size', '11');
      label.setAttribute('font-weight', '700');
      label.setAttribute('fill', '#000');
      label.setAttribute('style', 'cursor:pointer');
      label.textContent = p.team;
      label.addEventListener('click', (e) => {{
        e.stopPropagation();
        showTeamDetail(p.team);
      }});
      svg.appendChild(label);
    }}
  }});
}}

buildUniSidebar();

// --- Team Search ---
const allTeamNames = TEAM_DATA.map(d => d.team).sort();
function onTeamSearch() {{
  const input = document.getElementById('team-search-input');
  const dropdown = document.getElementById('team-search-dropdown');
  const query = input.value.trim().toLowerCase();
  if (!query) {{ dropdown.style.display = 'none'; return; }}
  const matches = allTeamNames.filter(name => name.toLowerCase().includes(query));
  if (matches.length === 0) {{ dropdown.style.display = 'none'; return; }}
  dropdown.innerHTML = matches.map(name =>
    `<div onclick="selectSearchTeam('${{name}}')">${{name}}</div>`
  ).join('');
  dropdown.style.display = 'block';
}}
function selectSearchTeam(name) {{
  document.getElementById('team-search-input').value = '';
  document.getElementById('team-search-dropdown').style.display = 'none';
  showTeamDetail(name);
}}
document.addEventListener('click', function(e) {{
  if (!__closest(e.target, '.team-search-wrap')) {{
    document.getElementById('team-search-dropdown').style.display = 'none';
  }}
}});

// --- Team Detail View ---
let prevView = 'individual';
let currentTeam = null;

function showTeamDetail(teamName) {{
  // Find team data
  const t = activeTeamData.find(d => d.team === teamName);
  if (!t) {{
    // Fallback to this season's full-team data if conference-only mode filtered it out.
    const tf = activeFullTeamData().find(d => d.team === teamName);
    if (!tf) return;
    showTeamDetail_inner(tf, teamName);
    return;
  }}
  showTeamDetail_inner(t, teamName);
}}

function showTeamDetail_inner(t, teamName) {{
  // Remember current view to return to
  if (document.getElementById('individual-view').style.display !== 'none') prevView = 'individual';
  else if (
    document.getElementById('team-view').style.display !== 'none' ||
    document.getElementById('team-defense-view').style.display !== 'none' ||
    document.getElementById('team-adv-offense-view').style.display !== 'none' ||
    document.getElementById('team-adv-defense-view').style.display !== 'none'
  ) prevView = 'team';
  else if (document.getElementById('universe-view').style.display !== 'none') prevView = 'universe';
  else if (document.getElementById('storylines-view').style.display !== 'none') prevView = 'storylines';
  else if (document.getElementById('fanmatch-view').style.display !== 'none') prevView = 'fanmatch';

  // Hide everything
  document.getElementById('individual-view').style.display = 'none';
  document.getElementById('team-view').style.display = 'none';
  document.getElementById('team-defense-view').style.display = 'none';
  document.getElementById('team-adv-offense-view').style.display = 'none';
  document.getElementById('team-adv-defense-view').style.display = 'none';
  document.getElementById('universe-view').style.display = 'none';
  document.getElementById('storylines-view').style.display = 'none';
  document.getElementById('fanmatch-view').style.display = 'none';
  document.getElementById('sub-toggle').style.display = 'none';
  document.querySelector('.filter-bar').style.display = 'none';
  document.getElementById('page-title').style.display = 'none';
  document.getElementById('page-subtitle').style.display = 'none';
  document.getElementById('page-info').style.display = 'none';
  document.getElementById('season-toggle').style.display = 'none';
  document.querySelectorAll('.top-bar .tab').forEach(b => b.classList.remove('active'));

  // Show team detail
  currentTeam = t;
  syncSeasonToggle(teamName);
  const tdDiv = document.getElementById('team-detail-view');
  tdDiv.style.display = 'block';
  tdDiv.dataset.team = teamName;
  document.getElementById('team-detail-content').innerHTML = buildTeamDetail(t);
  document.getElementById('season-toggle').style.display = 'flex';
  window.scrollTo(0, 0);
}}

function toSlug(name) {{
  return name.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '');
}}

function teamPageHref(teamName) {{
  return `team_pages/${{toSlug(teamName)}}.html`;
}}

// Ranks as of a date: that day's, else the latest earlier game day's, else the preseason ranks (last season's order).
// Saved ranks (_strict, the current season): the latest save from before the game's date, the rank it took into tip-off.
function __ranksAsOf(src, dateStr) {{
  if (!src) return {{}};
  if (src[dateStr] && !src._strict) return src[dateStr];
  const k = s => {{ const [m, d, y] = String(s).split('/').map(Number); return (y || 0) * 10000 + (m || 0) * 100 + (d || 0); }};
  const want = k(dateStr);
  let best = null;
  for (const d of Object.keys(src)) if (d !== 'preseason' && d !== '_strict' && (src._strict ? k(d) < want : k(d) <= want) && (!best || k(d) > k(best))) best = d;
  return best ? src[best] : (src.preseason || {{}});
}}

function teamPageLink(teamName, style = 'color:inherit;text-decoration:none', label = null) {{
  const text = label || teamName;
  return `<a href="#" onclick="showTeamDetail('${{teamName}}');return false" style="${{style}}">${{text}}</a>`;
}}

function teamLogoHtml(teamName, className = 'td-logo') {{
  const src = TEAM_LOGOS[teamName];
  if (!src) return '';
  return `<div class="td-logo-wrap"><img class="${{className}}" src="${{src}}" alt="${{teamName}} logo"></div>`;
}}

function teamStatsRowColor(teamName) {{
  if (CHAMPIONS_BY_SEASON[activeSeason] === teamName) return '#fbe7e6';
  if (teamName === 'Moorpark') return '#fcf2d8';
  return '';
}}

function applyTeamStatsRowColor(tr, teamName) {{
  const color = teamStatsRowColor(teamName);
  if (color) tr.querySelectorAll('td').forEach(td => td.style.background = color);
}}

function pearsonCorrJS(xs, ys) {{
  const n = xs.length;
  if (n < 4) return null;
  const mx = xs.reduce((a,b)=>a+b,0)/n, my = ys.reduce((a,b)=>a+b,0)/n;
  let num=0, dx2=0, dy2=0;
  for (let i=0;i<n;i++){{const a=xs[i]-mx,b=ys[i]-my;num+=a*b;dx2+=a*a;dy2+=b*b;}}
  return (dx2>0&&dy2>0) ? num/Math.sqrt(dx2*dy2) : null;
}}

function corrTipText(r100, label, isOrtg) {{
  const a = Math.abs(r100);
  if (a < 10) return label + ': essentially no relationship with ' + (isOrtg?'offensive':'defensive') + ' efficiency this season';
  const strength = a>=80?'very strong':a>=60?'strong':a>=45?'moderate':a>=25?'mild':'weak';
  const dir = isOrtg ? (r100>=0?'positive':'negative') : (r100<=0?'positive':'negative');
  if (isOrtg) {{
    const outcome = r100>=0 ? 'offensive efficiency tends to be high too' : 'offensive efficiency tends to suffer';
    return label + ': ' + strength + ' ' + dir + ' link — when this is high, ' + outcome;
  }} else {{
    const outcome = r100<=0 ? 'defensive efficiency tends to improve (DRTG drops)' : 'defensive efficiency tends to worsen (DRTG rises)';
    return label + ': ' + strength + ' ' + dir + ' link — when this is high, ' + outcome;
  }}
}}

let gamePlanReturnTeam = null;

// A team's season in date order: its whole typed-in schedule where there is one (a played game takes its result
// and stats from game_ratings, the rest have no result yet), plus any played game missing from the schedule.
function __seasonGames(t) {{
  const __dk = d => {{ const [m, dd, y] = String(d).split('/').map(Number); return (y || 0) * 10000 + (m || 0) * 100 + (dd || 0); }};
  const __sch = (SEASON_SCHEDULES[activeSeason] || {{}})[t.team];
  let games = t.game_ratings || [];
  if (__sch) {{
    const used = new Set();
    const listed = new Set(__sch.map(r => r[0] + '|' + (r[2] || r[1])));
    const merged = __sch.map(([date, opp, copp, loc, conf, time, notes, host, ev]) => {{
      const tba = !copp && /^(TBA|TBD)$/i.test(String(opp).trim());
      // a TBA game once played: the played game that day that isn't on the schedule under its opponent
      const i = games.findIndex((gr, k) => !used.has(k) && gr.date === date && (tba
        ? !listed.has(date + '|' + (gr.canonical_opponent || gr.opponent))
        : (gr.canonical_opponent || gr.opponent) === (copp || opp)));
      if (i >= 0) {{ used.add(i); return host ? Object.assign({{}}, games[i], {{ host }}) : games[i]; }}
      if (tba)
        return {{ date, opponent: 'TBA', canonical_opponent: 'TBA', is_conference: !!conf, location: loc, time, notes, host, result: '' }};
      return {{ date, opponent: copp || opp, canonical_opponent: copp || opp, is_conference: !!conf, location: loc, time, notes, host, result: '' }};
    }});
    games = merged.concat(games.filter((g, k) => !used.has(k))).sort((a, b) => __dk(a.date) - __dk(b.date));
  }}
  return games;
}}

function showGamePlan(teamName) {{
  gamePlanReturnTeam = teamName;
  const t = activeFullTeamData().find(d => d.team === teamName);
  if (!t) return;
  const content = document.getElementById('gameplan-content');
  document.getElementById('team-detail-view').style.display = 'none';
  document.getElementById('gameplan-view').style.display = 'block';
  window.scrollTo(0, 0);
  const netRtgRanks = {{}};
  const validT = activeTeamData.filter(d => d.ortg > 0).sort((a,b) => b.net_rtg - a.net_rtg);
  validT.forEach((d,i) => {{ netRtgRanks[d.team] = i+1; }});
  const FOUR_FACTORS = ['o_efg','o_tov','o_or','o_ftr','d_efg','d_tov','d_or','d_ftr'];
  const STAT_LABELS = {{pace:'Pace',ortg:'Off Eff',o_efg:'Off eFG%',o_tov:'Off TO%',o_or:'Off OR%',o_ftr:'Off FTR',o_2p:'Off 2P%',o_3p:'Off 3P%',drtg:'Def Eff',d_efg:'Def eFG%',d_tov:'Def TO%',d_or:'Def OR%',d_ftr:'Def FTR',d_2p:'Def 2P%',d_3p:'Def 3P%'}};
  const COL_KEYS = ['pace','ortg','o_efg','o_tov','o_or','o_ftr','o_2p','o_3p','drtg','d_efg','d_tov','d_or','d_ftr','d_2p','d_3p'];
  const colData = {{}}; COL_KEYS.forEach(k => colData[k]=[]);
  const ortgVals=[], drtgVals=[];
  const ff = (v) => (typeof v === 'number') ? v.toFixed(1) : '—';
  let rowsHtml = '';
  const games = __seasonGames(t);
  games.forEach(gr => {{
    const opp = gr.canonical_opponent || gr.opponent || '';
    if (gr.result !== 'W' && gr.result !== 'L') {{   // not played yet
      const oppTxt = opp === 'TBA' ? 'TBA' : `<a href="#" onclick="showTeamDetail('${{opp}}');return false" style="color:#000;text-decoration:none;font-weight:600">${{opp}}</a>${{gr.is_conference?' <span style="color:#888">*</span>':''}}`;
      rowsHtml += `<tr><td style="text-align:left;white-space:nowrap;font-size:0.77rem;width:1%">${{gr.date||''}}</td><td style="text-align:center">${{netRtgRanks[opp] || ''}}</td><td style="text-align:left">${{oppTxt}}</td><td style="text-align:center">-</td>${{'<td style="text-align:center;color:#999">-</td>'.repeat(15)}}</tr>`;
      return;
    }}
    const slug = toSlug(opp);
    const rk = netRtgRanks[opp] || '';
    const isConf = gr.is_conference;
    const oppLink = `<a href="#" onclick="showTeamDetail('${{opp}}');return false" style="color:#000;text-decoration:none;font-weight:600">${{opp}}</a>${{isConf?' <span style="color:#888">*</span>':''}}`;
    const rowCls = gr.result==='W' ? 'gp-win' : (gr.result==='L' ? 'gp-loss' : '');
    const resTxt = (gr.result==='W'||gr.result==='L') ? `${{gr.result}}, ${{gr.team_score}}-${{gr.opponent_score}}` : `${{gr.team_score}}-${{gr.opponent_score}}`;
    const winLabel = gr.result==='W' ? '<span style="font-weight:700;color:#2e7d32">W</span>' : (gr.result==='L' ? '<span style="font-weight:700;color:#c62828">L</span>' : '');
    const resDisplay = (gr.result==='W'||gr.result==='L') ? `${{winLabel}}, ${{gr.team_score}}-${{gr.opponent_score}}` : resTxt;
    const hasFf = gr.o_efg !== undefined;
    let cells = '';
    if (hasFf) {{
      cells = `<td style="text-align:center">${{ff(gr.pace)}}</td><td style="text-align:center;font-weight:700">${{ff(gr.ortg)}}</td><td style="text-align:center">${{ff(gr.o_efg)}}</td><td style="text-align:center">${{ff(gr.o_tov)}}</td><td style="text-align:center">${{ff(gr.o_or)}}</td><td style="text-align:center">${{ff(gr.o_ftr)}}</td><td style="text-align:center">${{ff(gr.o_2p)}}</td><td style="text-align:center">${{ff(gr.o_3p)}}</td><td style="text-align:center;font-weight:700">${{ff(gr.drtg)}}</td><td style="text-align:center">${{ff(gr.d_efg)}}</td><td style="text-align:center">${{ff(gr.d_tov)}}</td><td style="text-align:center">${{ff(gr.d_or)}}</td><td style="text-align:center">${{ff(gr.d_ftr)}}</td><td style="text-align:center">${{ff(gr.d_2p)}}</td><td style="text-align:center">${{ff(gr.d_3p)}}</td>`;
      COL_KEYS.forEach(k => {{ if (gr[k] !== undefined) colData[k].push(gr[k]); }});
      ortgVals.push(gr.ortg); drtgVals.push(gr.drtg);
    }} else {{ cells = '<td></td>'.repeat(15); }}
    rowsHtml += `<tr class="${{rowCls}}"><td style="text-align:left;white-space:nowrap;font-size:0.77rem;width:1%">${{gr.date||''}}</td><td style="text-align:center">${{rk}}</td><td style="text-align:left">${{oppLink}}</td><td style="text-align:center">${{resDisplay}}</td>${{cells}}</tr>`;
  }});
  function corrCell(r, key, isOrtg) {{
    if (!FOUR_FACTORS.includes(key)) return '<td></td>';
    if (r === null) return '<td style="text-align:center;color:#aaa">—</td>';
    const v = Math.round(r * 100);
    const sign = v >= 0 ? '+' : '';
    const tip = corrTipText(v, STAT_LABELS[key], isOrtg).replace(/"/g,'&quot;');
    return `<td style="text-align:center;font-weight:700;cursor:help" class="gp-corr-cell" data-tip="${{tip}}">${{sign}}${{v}}</td>`;
  }}
  let ortgRow = '<td colspan="4" style="text-align:right;font-style:italic;color:#555;padding-right:10px;white-space:nowrap;font-weight:600">Correlations (R×100) to offensive efficiency:</td>';
  let drtgRow = '<td colspan="4" style="text-align:right;font-style:italic;color:#555;padding-right:10px;white-space:nowrap;font-weight:600">Correlations (R×100) to defensive efficiency:</td>';
  COL_KEYS.forEach(k => {{
    const vals = colData[k];
    const r_o = k==='ortg' ? (ortgVals.length>=4?1.0:null) : pearsonCorrJS(vals, ortgVals);
    const r_d = k==='drtg' ? (drtgVals.length>=4?1.0:null) : pearsonCorrJS(vals, drtgVals);
    ortgRow += corrCell(r_o, k, true);
    drtgRow += corrCell(r_d, k, false);
  }});
  content.innerHTML = `<style>#gameplan-content table{{width:100%;border-collapse:collapse;font-size:0.78rem;white-space:nowrap}}#gameplan-content th{{background:#1a1a2e;color:#fff;padding:5px 7px;text-align:center;font-size:0.73rem;border-bottom:2px solid #333}}#gameplan-content th.gp-off{{background:#1a3a5c}}#gameplan-content th.gp-def{{background:#3a1a1a}}#gameplan-content td{{padding:4px 7px;border-bottom:1px solid #eee}}#gameplan-content tr.gp-win td{{background:#cfe8d0;color:#000}}#gameplan-content tr.gp-loss td{{background:#f4cfcf;color:#000}}#gameplan-content tr.gp-win a,#gameplan-content tr.gp-loss a{{color:#000}}#gameplan-content tr.gp-win:hover td{{background:#bddfbf}}#gameplan-content tr.gp-loss:hover td{{background:#ecbcbc}}#gameplan-content tr:not(.gp-win):not(.gp-loss):hover td{{background:#f0f0f0}}#gameplan-content tfoot tr td{{background:#f0f0f0;border-top:2px solid #bbb;font-size:0.75rem}}.gp-corr-cell{{position:relative}}.gp-corr-cell:hover::after{{content:attr(data-tip);position:absolute;bottom:calc(100% + 6px);left:50%;transform:translateX(-50%);background:#1a1a2e;color:#fff;padding:7px 10px;border-radius:4px;font-size:0.72rem;white-space:normal;width:230px;z-index:999;pointer-events:none;box-shadow:0 2px 8px rgba(0,0,0,0.35);line-height:1.45}}</style><div style="background:#1a1a2e;border-radius:8px;padding:16px 20px;margin-bottom:16px;text-align:center"><div style="color:#4fc3f7;font-size:1.1rem;font-weight:700">#${{netRtgRanks[teamName]||'—'}} NET RTG</div><h2 style="color:#B9D9EB;font-size:1.6rem;margin:4px 0">${{teamName}} — Game Plan</h2><div style="color:#ccc;font-size:0.9rem">${{t.conference}} · ${{t.region}} Region</div><div style="color:#fff;font-size:1.1rem;font-weight:700;margin-top:4px">${{t.record}} Overall &nbsp;|&nbsp; ${{t.conf}} Conference</div></div><div style="background:#fff;border-radius:8px;padding:16px;border:1px solid #ccc;overflow-x:auto"><div style="font-size:1rem;font-weight:700;text-align:center;margin-bottom:10px;color:#000;border-bottom:2px solid #333;padding-bottom:6px">Game Plan</div><table><thead><tr><th rowspan="2" style="text-align:left">Date</th><th rowspan="2">Rk</th><th rowspan="2" style="text-align:left">Opponent</th><th rowspan="2">Result</th><th rowspan="2">Pace</th><th colspan="7" class="gp-off">Offense</th><th colspan="7" class="gp-def">Defense</th></tr><tr><th class="gp-off">Eff</th><th class="gp-off">eFG%</th><th class="gp-off">TO%</th><th class="gp-off">OR%</th><th class="gp-off">FTR</th><th class="gp-off">2P%</th><th class="gp-off">3P%</th><th class="gp-def">Eff</th><th class="gp-def">eFG%</th><th class="gp-def">TO%</th><th class="gp-def">OR%</th><th class="gp-def">FTR</th><th class="gp-def">2P%</th><th class="gp-def">3P%</th></tr></thead><tbody>${{rowsHtml}}</tbody><tfoot><tr>${{ortgRow}}</tr><tr>${{drtgRow}}</tr></tfoot></table><div style="font-size:0.72rem;color:#888;margin-top:8px">Rk = opponent's current NET RTG rank &nbsp;|&nbsp; * = conference game &nbsp;|&nbsp; Pace = est. possessions per 40 min &nbsp;|&nbsp; Hover correlation values for interpretation</div></div>`;
}}

function closeGamePlan() {{
  document.getElementById('gameplan-view').style.display = 'none';
  if (gamePlanReturnTeam) {{ showTeamDetail(gamePlanReturnTeam); }}
}}

/* ── Minutes Matrix (KenPom-style): per-game minutes per player, starters
   boxed, distinct starting lineups numbered. Seasons with box data only. ── */
let minMatrixReturnTeam = null;
const MM_SEASONS = new Set(['2324', '2425', '2526', '2627']);
const MM_LINEUP_COLORS = ['#c8960c', '#7b1fa2', '#2e7d32', '#c62828', '#1565c0', '#00838f', '#6d4c41', '#37474f', '#ad1457', '#558b2f'];

function showMinutesMatrix(teamName) {{
  minMatrixReturnTeam = teamName;
  ensureBoxes(activeSeason, () => renderMinutesMatrix(teamName));
}}

function closeMinutesMatrix() {{
  document.getElementById('minmatrix-view').style.display = 'none';
  if (minMatrixReturnTeam) {{ showTeamDetail(minMatrixReturnTeam); }}
}}

/* ── Team Stats panel: full roster, no minutes qualification.
   Basic mirrors the individual Basic table; Advanced follows KenPom's
   team player-stats layout with usage-band groupings. ── */
let teamStatsReturnTeam = null;
let teamStatsMode = 'basic';
let teamStatsSplit = 'full';   // Basic table's game split (GAME_SPLITS)
function setTeamStatsSplit(k) {{
  teamStatsSplit = k || 'full';
  if (teamStatsReturnTeam) ensureBoxes(activeSeason, () => renderTeamStats(teamStatsReturnTeam));
}}

function showTeamStats(teamName) {{
  teamStatsReturnTeam = teamName;
  ensureRosters(activeSeason, () => renderTeamStats(teamName));
}}

function closeTeamStats() {{
  document.getElementById('teamstats-view').style.display = 'none';
  if (teamStatsReturnTeam) {{ showTeamDetail(teamStatsReturnTeam); }}
}}

function setTeamStatsMode(mode) {{
  teamStatsMode = mode;
  if (teamStatsReturnTeam) {{
    ensureRosters(activeSeason, () => renderTeamStats(teamStatsReturnTeam));
  }}
}}

function __tsF(v, d) {{
  return v == null ? '—' : Number(v).toFixed(d == null ? 1 : d);
}}

let tsSortCol = 'ppg';
let tsSortDir = 'desc';

function tsSort(col) {{
  if (tsSortCol === col) {{
    tsSortDir = tsSortDir === 'desc' ? 'asc' : 'desc';
  }} else {{
    tsSortCol = col;
    tsSortDir = col === 'name' ? 'asc' : 'desc';
  }}
  if (teamStatsReturnTeam) renderTeamStats(teamStatsReturnTeam);
}}

const TS_BASIC_COLS = [
  ['name', 'Player'], ['gp', 'GP'], ['mpg', 'MPG'], ['ppg', 'PPG'],
  ['orpg', 'OREB'], ['drpg', 'DREB'], ['rpg', 'RPG'], ['apg', 'APG'],
  ['spg', 'SPG'], ['bpg', 'BPG'], ['topg', 'TO'],
  ['fgm', 'FGM-A'], ['fgp', 'FG%'], ['twom', '2PM-A'], ['twop', '2P%'],
  ['tpm', '3PM-A'], ['tpp', '3P%'], ['efg_pct', 'eFG%'],
  ['ftm', 'FTM-A'], ['ftp', 'FT%'], ['ts_pct', 'TS%'],
];

function __tsBasicTable(rows) {{
  const sorted = rows.slice().sort((a, b) => {{
    const av = a[tsSortCol], bv = b[tsSortCol];
    if (tsSortCol === 'name') {{
      return tsSortDir === 'asc' ? String(av).localeCompare(String(bv)) : String(bv).localeCompare(String(av));
    }}
    const an = Number(av) || 0, bn = Number(bv) || 0;
    return tsSortDir === 'desc' ? bn - an : an - bn;
  }});
  const header = TS_BASIC_COLS.map(([key, label]) => {{
    const cls = (key === 'name' ? 'ts-l ' : '') + (tsSortCol === key ? 'active ' + tsSortDir : '');
    return '<th class="' + cls.trim() + '" onclick="tsSort(\\'' + key + '\\')">' + label + '</th>';
  }}).join('');
  const cells = r =>
    '<td class="ts-l">' + playerLink(r.name, teamStatsReturnTeam) + '</td><td>' + r.gp + '</td><td>' + __tsF(r.mpg) + '</td>'
    + '<td><b>' + __tsF(r.ppg) + '</b></td><td>' + __tsF(r.orpg) + '</td><td>' + __tsF(r.drpg) + '</td>'
    + '<td>' + __tsF(r.rpg) + '</td><td>' + __tsF(r.apg) + '</td><td>' + __tsF(r.spg) + '</td>'
    + '<td>' + __tsF(r.bpg) + '</td><td>' + __tsF(r.topg) + '</td>'
    + '<td>' + r.fgm + '-' + r.fga + '</td><td>' + __tsF(r.fgp) + '</td>'
    + '<td>' + r.twom + '-' + r.twoa + '</td><td>' + __tsF(r.twop) + '</td>'
    + '<td>' + r.tpm + '-' + r.tpa + '</td><td>' + __tsF(r.tpp) + '</td>'
    + '<td>' + __tsF(r.efg_pct) + '</td>'
    + '<td>' + r.ftm + '-' + r.fta + '</td><td>' + __tsF(r.ftp) + '</td>'
    + '<td>' + __tsF(r.ts_pct) + '</td>';
  return '<table class="ts-table ts-basic"><thead><tr>' + header + '</tr></thead><tbody>'
    + sorted.map(r => '<tr>' + cells(r) + '</tr>').join('')
    + '</tbody></table>';
}}

/* State-rank labels (KenPom-style): red rank under a stat when the player
   qualifies. eFG/TS/3P/2P/FT use their leaderboard qualifications
   (advCatQualifies); every other ranked stat qualifies at 30% minutes.
   ORtg is ranked within the player's %Poss band (TS_USAGE_BANDS), statewide. */
const TS_RANK_STATS = [
  ['ind_ortg', 'min30', false], ['efg_pct', 'cat', false], ['ts_pct', 'cat', false],
  ['oreb_pct', 'min30', false], ['dreb_pct', 'min30', false], ['ast_rate', 'min30', false],
  ['tov_pct', 'min30', true], ['blk_pct', 'min30', false], ['stl_pct', 'min30', false],
  ['fc_per_40', 'min30', true], ['fd_per_40', 'min30', false], ['ft_rate', 'cat', false],
  ['ftp', 'cat', false], ['twop', 'cat', false], ['tpp', 'cat', false],
];

function __tsQualifies(p, key, mode) {{
  if (p[key] == null) return false;
  if (mode === 'cat') {{
    // eFG/TS/3P/2P/FT rank qualifier: schools without advanced stats use the
    // attempts + GP rule; schools with advanced stats use 50% min%.
    if (advSchoolNeedsRelaxedCat(p.school, key)) {{
      return advCatRelaxedQualifies(p, key);
    }}
    return (p.min_pct || 0) >= 50;
  }}
  return (p.min_pct || 0) >= 30;
}}

function __tsRankMaps() {{
  const pool = activeFullPlayerData() || [];
  const maps = {{}};
  for (const [key, mode, asc] of TS_RANK_STATS) {{
    const qualified = pool.filter(p => __tsQualifies(p, key, mode));
    qualified.sort((a, b) => asc ? a[key] - b[key] : b[key] - a[key]);
    const m = new Map();
    qualified.forEach((p, i) => m.set(p.name + '|' + p.school, i + 1));
    maps[key] = {{ map: m, total: qualified.length }};
  }}
  return maps;
}}

const TS_USAGE_BANDS = [
  [28, 'Go-to Guys (>28% of possessions used)'],
  [24, 'Major Contributors (24-28% of possessions used)'],
  [20, 'Significant Contributors (20-24% of possessions used)'],
  [16, 'Role Players (16-20% of possessions used)'],
  [12, 'Limited Roles (12-16% of possessions used)'],
  [-1, 'Nearly Invisible (<12% of possessions used)'],
];

function __tsRankRow(r, teamName, ranks) {{
  const cell = key => {{
    const info = ranks[key];
    const rk = info ? info.map.get(r.name + '|' + teamName) : null;
    return '<td>' + (rk || '') + '</td>';
  }};
  const cells = '<td class="ts-l ts-ranklabel">State Rank</td><td></td><td></td><td></td>'
    + cell('ind_ortg') + '<td></td><td></td>'
    + cell('efg_pct') + cell('ts_pct') + cell('oreb_pct') + cell('dreb_pct')
    + cell('ast_rate') + cell('tov_pct') + cell('blk_pct') + cell('stl_pct')
    + cell('fc_per_40') + cell('fd_per_40') + cell('ft_rate')
    + '<td></td>' + cell('ftp') + '<td></td>' + cell('twop') + '<td></td>' + cell('tpp');
  const hasAny = TS_RANK_STATS.some(([key]) => ranks[key] && ranks[key].map.has(r.name + '|' + teamName));
  return hasAny ? '<tr class="ts-rankrow">' + cells + '</tr>' : '';
}}

function __tsAdvTable(rows, advOk, teamName, ranks) {{
  const header = '<tr>'
    + '<th class="ts-l">Player</th><th>Ht</th><th>G</th><th>%Min</th><th>ORtg</th><th>%Poss</th><th>%Shots</th>'
    + '<th>eFG%</th><th>TS%</th><th>OR%</th><th>DR%</th><th>ARate</th><th>TORate</th>'
    + '<th>Blk%</th><th>Stl%</th><th>FC/40</th><th>FD/40</th><th>FTRate</th>'
    + '<th>FTM-A</th><th>Pct</th><th>2PM-A</th><th>Pct</th><th>3PM-A</th><th>Pct</th></tr>';
  const NCOLS = 24;
  const EST = '<span style="font-size:9px;color:#888;font-weight:600;margin-left:2px">est</span>';
  const cells = r => {{
    const adv = k => advOk ? __tsF(r[k]) : '—';
    // eFG%, TS%, FT rate and TO% need no minutes: shown for every team, exact (no "est")
    const exact = k => r[k] != null ? __tsF(r[k]) : '—';
    const ftr = r.ft_rate != null ? r.ft_rate : (r.twoa + r.tpa) > 0 ? 100 * r.fta / (r.twoa + r.tpa) : null;
    return '<td class="ts-l">' + playerLink(r.name, teamStatsReturnTeam) + '</td><td>' + (r.ht || '—') + '</td><td>' + r.gp + '</td>'
      + '<td>' + (advOk ? __tsF(r.min_pct) : '—') + '</td>'
      + '<td><b>' + (advOk ? __tsF(r.ind_ortg) : r.ortg_est != null ? __tsF(r.ortg_est) + EST : '—') + '</b></td><td>' + (advOk ? __tsF(r.usage_pct) : r.usg_est != null ? '<span title="' + (r.role_est || '') + ' (est)">' + __tsF(r.usg_est) + EST + '</span>' : r.role_est ? r.role_est + EST : '—') + '</td><td>' + adv('shot_pct') + '</td>'
      + '<td>' + exact('efg_pct') + '</td><td>' + exact('ts_pct') + '</td>'
      + '<td>' + adv('oreb_pct') + '</td><td>' + adv('dreb_pct') + '</td>'
      + '<td>' + adv('ast_rate') + '</td><td>' + (advOk ? __tsF(r.tov_pct) : r.tov_est != null ? __tsF(r.tov_est) : '—') + '</td>'
      + '<td>' + adv('blk_pct') + '</td><td>' + adv('stl_pct') + '</td>'
      + '<td>' + adv('fc_per_40') + '</td><td>' + adv('fd_per_40') + '</td><td>' + (ftr != null ? __tsF(ftr) : '—') + '</td>'
      + '<td>' + r.ftm + '-' + r.fta + '</td><td>' + __tsF(r.ftp) + '</td>'
      + '<td>' + r.twom + '-' + r.twoa + '</td><td>' + __tsF(r.twop) + '</td>'
      + '<td>' + r.tpm + '-' + r.tpa + '</td><td>' + __tsF(r.tpp) + '</td>';
  }};
  const playerRows = r => {{
    if (!advOk) return '<tr>' + cells(r) + '</tr>';
    const rankRow = __tsRankRow(r, teamName, ranks);
    return '<tr' + (rankRow ? ' class="ts-hasrank"' : '') + '>' + cells(r) + '</tr>' + rankRow;
  }};
  let body = '';
  if (!advOk) {{
    body = rows.map(playerRows).join('');
  }} else {{
    // KenPom usage bands; benchwarmers split out by minutes share
    const bench = rows.filter(r => (r.min_pct || 0) < 10);
    const main = rows.filter(r => (r.min_pct || 0) >= 10)
      .sort((a, b) => (b.usage_pct || 0) - (a.usage_pct || 0));
    for (const [floor, label] of TS_USAGE_BANDS) {{
      const band = main.filter(r => {{
        const u = r.usage_pct || 0;
        const idx = TS_USAGE_BANDS.findIndex(bb => u > bb[0]);
        return TS_USAGE_BANDS[idx] && TS_USAGE_BANDS[idx][1] === label;
      }});
      if (!band.length) continue;
      body += '<tr class="ts-band"><td colspan="' + NCOLS + '">' + label + '</td></tr>';
      band.sort((a, b) => (b.min_pct || 0) - (a.min_pct || 0));
      body += band.map(playerRows).join('');
    }}
    if (bench.length) {{
      body += '<tr class="ts-band"><td colspan="' + NCOLS + '">Benchwarmers (played in fewer than 10% of team\\'s minutes)</td></tr>';
      bench.sort((a, b) => (b.min_pct || 0) - (a.min_pct || 0));
      body += bench.map(playerRows).join('');
    }}
  }}
  return '<table class="ts-table"><thead>' + header + '</thead><tbody>' + body + '</tbody></table>';
}}

function renderTeamStats(teamName) {{
  const t = activeFullTeamData().find(d => d.team === teamName);
  const roster = (TEAM_ROSTERS[activeSeason] || {{}})[teamName];
  if (t && !roster && activeSeason === '2627' && PRESEASON_ROSTERS[teamName]) {{ renderPreseasonRoster(t); return; }}
  if (!t || !roster) {{ alert('No roster data for this team.'); return; }}
  let rows = roster.players || [];
  const advOk = roster.adv === 1;
  let splitNote = '';
  if (teamStatsMode === 'basic' && teamStatsSplit !== 'full') {{
    if (!__loadedBoxes.has(activeSeason)) {{ ensureBoxes(activeSeason, () => renderTeamStats(teamName)); return; }}
    const games = __splitTeamGames(teamName, teamStatsSplit);
    const names = [...new Set([].concat(...games.map(g => g.rows.map(r => r.n))))];
    rows = names.map(n => __splitBasicRow(n, games)).filter(Boolean);
    const w = games.filter(g => g.gr.result === 'W').length;
    splitNote = games.length ? `${{__splitLabel(teamStatsSplit)}}: ${{games.length}} game${{games.length === 1 ? '' : 's'}} (${{w}}-${{games.length - w}}) with box scores`
                             : `${{__splitLabel(teamStatsSplit)}}: no games with box scores`;
  }}

  const netRtgRanks = {{}};
  activeTeamData.filter(d => d.ortg > 0).sort((a, b) => b.net_rtg - a.net_rtg)
    .forEach((d, i) => {{ netRtgRanks[d.team] = i + 1; }});

  const advNote = (teamStatsMode === 'advanced' && !advOk)
    ? '<div style="text-align:center;font-size:0.8rem;color:#b71c1c;font-weight:600;margin-bottom:8px">Advanced stats unavailable — this team does not have enough games with reliable minutes.'
      + (rows.some(r => r.ortg_est != null) ? '<div style="color:#666;font-weight:400;margin-top:2px">ORtg (est) is estimated: minutes enter it only through the share of a player’s makes that were assisted, so each player’s minutes are estimated from his share of the team’s activity (about 0.1 points off where real minutes exist). eFG%, TS%, TORate and FTRate need no minutes, so they are exact. %Poss (est) is his share of the team’s possessions over an estimate of his share of its minutes, from the box score (about 1.7 points off where real minutes exist; its tier, Primary over 24% / Rotation 16-24% / Limited under 16%, right about 4 times in 5).</div>' : '')
      + '</div>'
    : '';

  document.getElementById('teamstats-content').innerHTML = `<style>
    #teamstats-content .ts-table {{ width: auto; border-collapse: collapse; font-size: 0.78rem; white-space: nowrap; margin: 0 auto; }}
    #teamstats-content .ts-table th {{ background: #242f3c; color: #e7ecf2; padding: 5px 7px; text-align: right; font-size: 0.72rem; border-bottom: 1px solid #1d2733; }}
    #teamstats-content .ts-table th.ts-l, #teamstats-content .ts-table td.ts-l {{ text-align: left; }}
    #teamstats-content .ts-table td {{ padding: 4px 7px; border-bottom: 1px solid #ddd; text-align: right; color: #000; background: #fff; }}
    #teamstats-content .ts-table td.ts-l {{ font-weight: 600; }}
    #teamstats-content .ts-table tbody tr:nth-child(odd) td, #teamstats-content .ts-table tbody tr:nth-child(even) td {{ background: #fff; }}
    #teamstats-content .ts-table tbody tr:hover td {{ background: #eef4ff; }}
    #teamstats-content .ts-table tbody tr.ts-band td {{
      background: #c7d3e8; color: #122a52; font-weight: 800; font-size: 0.76rem;
      text-align: left; padding: 6px 8px;
      border-top: 12px solid #fff; border-bottom: 2px solid #1a3a6e;
    }}
    #teamstats-content .ts-table tbody tr.ts-band:hover td {{ background: #c7d3e8; }}
    #teamstats-content .ts-table tbody tr.ts-band:first-child td {{ border-top: none; }}
    #teamstats-content .ts-table.ts-basic {{ font-size: 0.92rem; }}
    #teamstats-content .ts-table.ts-basic th {{ font-size: 0.82rem; padding: 7px 10px; cursor: pointer; }}
    #teamstats-content .ts-table.ts-basic td {{ padding: 6px 10px; }}
    #teamstats-content .ts-table tbody tr.ts-hasrank td {{ border-bottom: none; padding-bottom: 1px; }}
    #teamstats-content .ts-table tbody tr.ts-rankrow td {{
      color: #c62828; font-size: 0.64rem; font-weight: 700;
      padding: 0 7px 4px; border-bottom: 1px solid #ddd; background: #fff;
    }}
    #teamstats-content .ts-table tbody tr.ts-rankrow:hover td {{ background: #fff; }}
    #teamstats-content .ts-table td.ts-ranklabel {{ font-weight: 700; font-style: italic; }}
    #teamstats-content .ts-mode {{ background: #fff; border: 1px solid #ced4da; color: #4f5a67; font-weight: 600; padding: 3px 14px; border-radius: 4px; cursor: pointer; font-size: 0.8rem; }}
    #teamstats-content .ts-mode:hover {{ color: #1f3a5f; border-color: #b9c4d2; }}
    #teamstats-content .ts-mode.active {{ background: #1f3a5f; border-color: #1f3a5f; color: #fff; }}
    #teamstats-content .ts-split {{ border: 1px solid #ced4da; border-radius: 4px; padding: 3px 8px; font-size: 0.8rem; color: #1f3a5f; font-weight: 600; background: #fff; }}
  </style>
  <div style="background:#242f3c;border:1px solid #1d2733;border-radius:6px;padding:16px 20px;margin-bottom:16px;text-align:center">
    <div style="color:#5b9bd5;font-size:1.1rem;font-weight:700">#${{netRtgRanks[teamName] || '—'}} NET RTG</div>
    <h2 style="color:#fff;font-size:1.6rem;margin:4px 0">${{teamName}} — Team Stats</h2>
    <div style="color:#aeb9c6;font-size:0.9rem">${{t.conference}} · ${{t.region}} Region</div>
    <div style="color:#fff;font-size:1.1rem;font-weight:700;margin-top:4px">${{t.record}} Overall &nbsp;|&nbsp; ${{t.conf}} Conference</div>
  </div>
  <div style="display:flex;justify-content:center;gap:10px;margin-bottom:12px">
    <button class="ts-mode${{teamStatsMode === 'basic' ? ' active' : ''}}" onclick="setTeamStatsMode('basic')">Basic</button>
    <button class="ts-mode${{teamStatsMode === 'advanced' ? ' active' : ''}}" onclick="setTeamStatsMode('advanced')">Advanced</button>
    ${{teamStatsMode === 'basic' ? `<select class="ts-split" onchange="setTeamStatsSplit(this.value)" title="Games">${{GAME_SPLITS.map(([k, l]) => `<option value="${{k}}"${{k === teamStatsSplit ? ' selected' : ''}}>${{l}}</option>`).join('')}}</select>` : ''}}
  </div>
  ${{splitNote ? `<div style="text-align:center;font-size:0.8rem;color:#4f5a67;margin:-4px 0 10px">${{splitNote}}</div>` : ''}}
  ${{advNote}}
  <div style="background:#fff;border-radius:8px;padding:16px;border:1px solid #ccc;overflow-x:auto;max-width:fit-content;margin:0 auto">
    ${{teamStatsMode === 'basic' ? __tsBasicTable(rows) : __tsAdvTable(rows, advOk, teamName, advOk ? __tsRankMaps() : {{}})}}
    <div style="font-size:0.72rem;color:#888;margin-top:8px">
      All players, no minutes qualification · ${{teamStatsMode === 'advanced' ? 'Layout follows KenPom team player stats; bands by %Poss used · ' : ''}}Season: ${{activeSeason === '2627' ? '2026-27' : activeSeason === '2526' ? '2025-26' : activeSeason}}
    </div>
  </div>`;
  document.getElementById('team-detail-view').style.display = 'none';
  document.getElementById('teamstats-view').style.display = 'block';
  window.scrollTo(0, 0);
}}

/* Before a team's first game: its roster as listed on its site (number, name, position, height, year). */
function renderPreseasonRoster(t) {{
  const rows = PRESEASON_ROSTERS[t.team].map(r => '<tr><td style="padding:5px 10px;text-align:right">' + r[0] + '</td>'
    + '<td style="padding:5px 10px;font-weight:600">' + r[1] + '</td><td style="padding:5px 10px">' + (r[2] || '\u2014') + '</td>'
    + '<td style="padding:5px 10px;text-align:right">' + (r[3] || '\u2014') + '</td><td style="padding:5px 10px">' + (r[4] || '\u2014') + '</td></tr>').join('');
  const th = l => '<th style="background:#252e3b;color:#fff;padding:6px 10px;text-align:left;font-size:0.8rem">' + l + '</th>';
  document.getElementById('teamstats-content').innerHTML =
    '<div style="background:#242f3c;border:1px solid #1d2733;border-radius:6px;padding:16px 20px;margin-bottom:16px;text-align:center">'
    + '<h2 style="color:#fff;font-size:1.6rem;margin:4px 0">' + t.team + ' \u2014 2026-27 Roster</h2>'
    + '<div style="color:#aeb9c6;font-size:0.9rem">' + t.conference + ' \u00b7 ' + t.region + ' Region</div></div>'
    + '<div style="background:#fff;border-radius:8px;padding:16px;border:1px solid #ccc;overflow-x:auto;max-width:fit-content;margin:0 auto">'
    + '<table style="border-collapse:collapse;font-size:0.9rem;white-space:nowrap"><thead><tr>' + th('#') + th('Name') + th('Pos') + th('Ht') + th('Yr') + '</tr></thead>'
    + '<tbody>' + rows + '</tbody></table>'
    + '<div style="font-size:0.72rem;color:#888;margin-top:8px">From the team\u2019s roster page \u00b7 player stats replace this after its first game</div></div>';
  document.getElementById('team-detail-view').style.display = 'none';
  document.getElementById('teamstats-view').style.display = 'block';
  window.scrollTo(0, 0);
}}

/* ── Lineups panel (Synergy 5-man lineup data; Moorpark-only) ─────────── */
let lineupsReturnTeam = null;
function showLineups(teamName) {{ if (teamName === 'Moorpark') return; lineupsReturnTeam = teamName; renderLineups(teamName); }}
function closeLineups() {{
  document.getElementById('lineups-view').style.display = 'none';
  if (lineupsReturnTeam) showTeamDetail(lineupsReturnTeam);
}}
const PBP_LU = {pbp_lu_json};
{_TRACKER_LU_JS}
/* ═══ Keys to Victory ══════════════════════════════════════════════════
   EvanMiya-style "Keys to Victory Automated Team Report" (light theme).
   Three <select>s: Team, Seasons window (5yr / current), Number of Targets.
   Auto-generated narrative + Metric|Target table + Targets-Hit table (with
   Global columns), then a Style Metrics Report. Team targets-hit table is
   recomputed client-side from per-game hit flags; globals precomputed. */
let keysN = 3;
let currentKeysTeam = null;
let currentKeysWindow = '5yr';
function showKeys() {{ showView('keys'); }}
function keysSetN(n) {{ keysN = Number(n); renderKeys(); }}
function keysSetTeam(t) {{ currentKeysTeam = t; keysN = 3; renderKeys(); }}
function keysSetWindow(w) {{ currentKeysWindow = w; keysN = 3; renderKeys(); }}
function __kF(v, d) {{ return (v == null || isNaN(v)) ? '—' : Number(v).toFixed(d == null ? 1 : d); }}
function __kPn(v) {{ if (v == null || isNaN(v)) return '—'; const n = Number(v); return Number.isInteger(n) ? n.toString() : n.toFixed(1); }}
function __kPct(v) {{ return v == null || isNaN(v) ? '—' : __kPn(v) + '%'; }}
function __kNum(v) {{ return (v == null || isNaN(v)) ? '—' : Number(v).toFixed(1); }}

function __kIsPct(k) {{ return /Rate|Shooting|eFG|TS%|3P%|2P%|FG%|Ast%|%/.test(k.metric); }}
function __kPhrase(k) {{
  const t = k.target, u = __kIsPct(k) ? '%' : '', ge = k.dir === '>=';
  const longl = (k.long || k.label).toLowerCase();
  if (k.metric.indexOf('Opp') === 0) {{
    const noun = (k.long || k.label).replace(/^Opponent /i, '').replace(/^Opp /i, '').toLowerCase();
    return ge ? `force their opponent into at least ${{t}}${{u}} ${{noun}}`
              : `hold their opponent to a ${{noun}} of ${{t}}${{u}} or lower`;
  }}
  if (k.metric.indexOf('Margin') >= 0) return `have a ${{longl}} of ${{ge ? 'at least' : 'no more than'}} ${{t}}${{u}}`;
  if (!__kIsPct(k)) return `have at least ${{t}} ${{longl}}`;
  return `have a ${{longl}} of ${{ge ? 'at least' : 'no more than'}} ${{t}}${{u}}`;
}}
function __movPhrase(mov) {{
  if (mov == null || isNaN(mov)) return 'have an even scoring margin';
  const n = Number(mov);
  return n >= 0 ? `score ${{__kF(n,1)}} more points than their opponent on average`
                : `score ${{__kF(Math.abs(n),1)}} fewer points than their opponent on average`;
}}
const __STYLE_LONG = {{
  'Pace (Poss)': 'Pace', '3PA Rate (3PA/FGA)': 'Three Point Attempt Rate',
  'FT Rate (FTA/FGA)': 'Free Throw Rate', 'Assist %': 'Assist Percentage',
  'Bench Points %': 'Bench Points Percentage'
}};
function __stylePhrase(s) {{
  const t = s.target, ge = s.dir === '>=';
  const u = /%|Rate/.test(s.label) ? '%' : '';
  const lab = (__STYLE_LONG[s.label] || s.label).toLowerCase();
  if (s.metric === 'Bench Pts%') return {{ better: 'rely more heavily on bench scoring',
    hit: `their bench scores at least ${{t}}% of their points`,
    miss: `less than ${{t}}% of their scoring comes from their bench` }};
  if (s.metric === 'Poss') return {{ better: ge ? 'play at a faster pace' : 'play at a slower pace',
    hit: `they have ${{ge ? 'at least' : 'no more than'}} ${{t}} possessions`,
    miss: `they have ${{ge ? 'fewer than' : 'more than'}} ${{t}} possessions` }};
  return {{ better: ge ? `have a higher ${{lab}}` : `have a lower ${{lab}}`,
    hit: `they have a ${{lab}} of ${{ge ? 'at least' : 'no more than'}} ${{t}}${{u}}`,
    miss: `they have a ${{lab}} ${{ge ? 'less than' : 'greater than'}} ${{t}}${{u}}` }};
}}
function __englishList(arr) {{
  if (arr.length <= 1) return arr[0] || '';
  if (arr.length === 2) return arr[0] + ' and ' + arr[1];
  return arr.slice(0, -1).join(', ') + ', and ' + arr[arr.length - 1];
}}

/* ═══ KEY METRICS EXPLORER (2nd sub-tab of Keys) ═══════════════════════════
   Pick any 3 per-game metrics; auto-targets + targets-hit table + a games
   scatter, all computed in-browser from the last-5-season box scores. */
let keysSubTab = 'report';
let kxFilterHits = 'all';
let kxSearch = '';
let kxWindow = 'tenure';
let kxView = 'all';
let kxSel = [null, null, null];
let __kxPoolCache = {{}};
const KX_SEASON_KEY = {{'2026-27':'2627','2025-26':'2526','2024-25':'2425','2023-24':'2324','2022-23':'2223','2021-22':'2122'}};
const KX_LAST5 = ['2026-27','2025-26','2024-25','2023-24','2022-23'];   // the Keys window: last 4 seasons + 2026-27
const KX_LABELS = {{'eFG% Margin':'eFG% Margin','TS% Margin':'TS% Margin','3P% Margin':'3P% Margin','Opp AST':'Opp Assists','Reb Margin':'Reb Margin','TO Margin':'TO Margin','AST':'Assists','Ast%':'Assist %','Ast-TO':'Assist:TO','REB':'Rebounds','DREB':'Def Rebounds','OREB':'Off Rebounds','ORB%':'Off Reb %','DRB%':'Def Reb %','3PM':'Threes Made','FTM':'FTs Made','Stl':'Steals','Blk':'Blocks','TO':'Turnovers','3PA Rate':'3PA Rate','FT Rate':'FT Rate','TO%':'TO %','Poss':'Possessions'}};
function kxLabel(k){{ return KX_LABELS[k] || k; }}
function __kxTotals(players){{
  const s={{FGM:0,FGA:0,TPM:0,TPA:0,FTM:0,FTA:0,OREB:0,DREB:0,AST:0,STL:0,BLK:0,TO:0,PTS:0}};
  for(const p of (players||[])){{ s.FGM+=p.fgm||0;s.FGA+=p.fga||0;s.TPM+=p.tpm||0;s.TPA+=p.tpa||0;s.FTM+=p.ftm||0;s.FTA+=p.fta||0;s.OREB+=p.or||0;s.DREB+=p.dr||0;s.AST+=p.ast||0;s.STL+=p.stl||0;s.BLK+=p.blk||0;s.TO+=p.to||0;s.PTS+=p.pts||0; }}
  s.REB=s.OREB+s.DREB; return s;
}}
function __kxMetrics(t,o){{
  const safe=(n,d,sc)=>{{ sc=(sc==null?1:sc); return d?(n/d)*sc:0; }}; const r2=x=>Math.round(x*100)/100;
  const side=s=>{{ const tm=s.FGM-s.TPM, ta=s.FGA-s.TPA; return {{'FG%':safe(s.FGM,s.FGA,100),'3P%':safe(s.TPM,s.TPA,100),'2P%':safe(tm,ta,100),'FT%':safe(s.FTM,s.FTA,100),'eFG%':safe(s.FGM+0.5*s.TPM,s.FGA,100),'TS%':safe(s.PTS,2*(s.FGA+0.475*s.FTA),100),'3PA Rate':safe(s.TPA,s.FGA,100),'FT Rate':safe(s.FTA,s.FGA,100),'Ast%':safe(s.AST,s.FGM,100),'Ast-TO':safe(s.AST,s.TO),'TO%':safe(s.TO,s.FGA+0.475*s.FTA+s.TO,100),'Stl':s.STL,'Blk':s.BLK,'AST':s.AST,'TO':s.TO,'OREB':s.OREB,'DREB':s.DREB,'REB':s.REB,'3PM':s.TPM,'FTM':s.FTM}}; }};
  const T=side(t),O=side(o),m={{}};
  for(const k in T) m[k]=r2(T[k]); for(const k in O) m['Opp '+k]=r2(O[k]);
  m['ORB%']=r2(safe(t.OREB,t.OREB+o.DREB,100)); m['DRB%']=r2(safe(t.DREB,t.DREB+o.OREB,100));
  m['Reb Margin']=t.REB-o.REB; m['TO Margin']=o.TO-t.TO;
  m['eFG% Margin']=r2(T['eFG%']-O['eFG%']); m['TS% Margin']=r2(T['TS%']-O['TS%']); m['3P% Margin']=r2(T['3P%']-O['3P%']);
  m['Poss']=Math.round(((t.FGA-t.OREB)+t.TO+0.475*t.FTA)*10)/10; return m;
}}
function __kxBuildPool(sks){{
  const ck=sks.join(','); if(__kxPoolCache[ck]) return __kxPoolCache[ck];
  const pool=[];
  for(const sk of sks){{ const boxes=GAME_BOXES[sk]||{{}};
    for(const key in boxes){{ const g=boxes[key]; if(!g||!g.t) continue; const teams=Object.keys(g.t); if(teams.length!==2) continue; const sc=g.sc||{{}};
      for(let a=0;a<2;a++){{ const me=teams[a],op=teams[1-a],ms=sc[me],os=sc[op]; if(ms==null||os==null) continue;
        pool.push({{team:me,opp:op,sk,date:g.d,res:ms>os?1:0,margin:ms-os,pf:ms,pa:os,m:__kxMetrics(__kxTotals(g.t[me]),__kxTotals(g.t[op]))}}); }} }} }}
  __kxPoolCache[ck]=pool; return pool;
}}
function __kxEnsurePool(seasons,cb){{ const keys=seasons.map(s=>KX_SEASON_KEY[s]).filter(Boolean); let pending=keys.length; if(!pending){{ cb(__kxBuildPool(keys)); return; }} const done=()=>{{ if(--pending===0) cb(__kxBuildPool(keys)); }}; for(const k of keys) ensureBoxes(k,done); }}
function __kxPB(vals,outs){{ const n=vals.length; if(n<3) return 0; const w=[],l=[]; for(let i=0;i<n;i++)(outs[i]?w:l).push(vals[i]); if(!w.length||!l.length) return 0; const mean=vals.reduce((a,b)=>a+b,0)/n; const sd=Math.sqrt(vals.reduce((a,v)=>a+(v-mean)*(v-mean),0)/n); if(sd===0) return 0; const mw=w.reduce((a,b)=>a+b,0)/w.length,ml=l.reduce((a,b)=>a+b,0)/l.length,p=w.length/n,q=l.length/n; return (mw-ml)/sd*Math.sqrt(p*q); }}
function __kxThresh(vals,outs,dir){{ const c=[...new Set(vals)].sort((a,b)=>a-b); if(c.length<2) return [c[0]||0,0]; const mids=[]; for(let i=1;i<c.length;i++) mids.push((c[i-1]+c[i])/2); const npos=outs.reduce((a,b)=>a+b,0),nneg=outs.length-npos; if(!npos||!nneg) return [mids[Math.floor(mids.length/2)],0]; let best=mids[0],bestJ=-1; for(const t of mids){{ let tp=0,fp=0; for(let i=0;i<vals.length;i++){{ const me=(dir==='>=')?(vals[i]>=t):(vals[i]<=t); if(me){{ if(outs[i])tp++; else fp++; }} }} const J=tp/npos-fp/nneg; if(J>bestJ){{ bestJ=J; best=t; }} }} return [best,bestJ]; }}
function __kxAutoTarget(games,k){{ const vals=[],outs=[]; for(const g of games){{ const v=g.m[k]; if(v!=null){{ vals.push(v); outs.push(g.res); }} }} if(vals.length<5) return null; const r=__kxPB(vals,outs),dir=r>=0?'>=':'<='; const [t]=__kxThresh(vals,outs,dir); return {{metric:k,dir,target:Math.round(t*10)/10,r:Math.round(r*100)/100}}; }}
function __kxHits(g,targets){{ let h=0; for(const tg of targets){{ if(!tg) continue; const v=g.m[tg.metric]; if(v==null) continue; if((tg.dir==='>='&&v>=tg.target)||(tg.dir==='<='&&v<=tg.target)) h++; }} return h; }}
function __kxHitTable(games,targets,n){{ const rows=[]; for(let i=0;i<=n;i++) rows.push({{g:0,w:0,mov:0}}); for(const g of games){{ const r=rows[__kxHits(g,targets)]; r.g++; r.w+=g.res; r.mov+=g.margin; }} return rows; }}
function kxSetTab(t){{ keysSubTab=t; renderKeysView(); }}
function kxSetWindow(w){{ kxWindow=w; kxView='all'; kxSel=[null,null,null]; renderKeysExplorer(); }}
function kxSetTeam(t){{ currentKeysTeam=t; kxView='all'; kxSel=[null,null,null]; renderKeysExplorer(); }}
function kxSetView(v){{ kxView=v; renderKeysExplorer(); }}
function kxSetMetric(i,k){{ kxSel[i]=k||null; renderKeysExplorer(); }}
function __kxApplyTableFilters(){{
  const fEl=document.getElementById('kxHitsFilter'), sEl=document.getElementById('kxSearch');
  const f=fEl?fEl.value:'all'; kxFilterHits=f; kxSearch=sEl?sEl.value:'';
  const s=kxSearch.trim().toLowerCase();
  document.querySelectorAll('#kxGameRows tr').forEach(r=>{{
    const okH=(f==='all'||r.getAttribute('data-h')===f);
    const okS=(!s||(r.getAttribute('data-s')||'').indexOf(s)>=0);
    r.style.display=(okH&&okS)?'':'none';
  }});
}}
function renderKeysView(){{
  const tb=document.getElementById('keys-subtoggle');
  if(tb){{ const btn=(id,lab)=>`<button onclick="kxSetTab('${{id}}')" style="background:${{keysSubTab===id?'#1a1f2e':'#fff'}};color:${{keysSubTab===id?'#fff':'#1a1f2e'}};border:1px solid #1a1f2e;font-weight:700;padding:8px 20px;border-radius:6px;cursor:pointer;font-size:0.9rem">${{lab}}</button>`;
    tb.innerHTML=`<div style="display:flex;gap:10px;justify-content:center;margin:4px 0 14px">${{btn('report','Key Metrics Report')}}${{btn('table','Key Metrics Table')}}${{btn('explorer','Key Metrics Explorer')}}</div>`; }}
  if(keysSubTab==='explorer'||keysSubTab==='table') renderKeysExplorer(); else renderKeys();
}}
function renderKeysExplorer(){{
  const host=document.getElementById('keys-content');
  const MAP=(typeof TEAM_KEYS!=='undefined'&&TEAM_KEYS)?TEAM_KEYS:null;
  const teamNames=MAP?Object.keys(MAP).sort((a,b)=>a.localeCompare(b)):[];
  if(!MAP||!teamNames.length){{ host.innerHTML='<div style="text-align:center;color:#999;padding:50px">No keys data available.</div>'; return; }}
  if(!currentKeysTeam||!MAP[currentKeysTeam]) currentKeysTeam=MAP['Moorpark']?'Moorpark':teamNames[0];
  const entry=MAP[currentKeysTeam], w5=entry.windows['5yr'], wc=entry.windows['cur'];
  const tenureSeasons=(w5&&w5.seasons)?w5.seasons.filter(s=>KX_SEASON_KEY[s]):['2025-26'];
  const curSeasons=(wc&&wc.seasons)?wc.seasons.filter(s=>KX_SEASON_KEY[s]):['2025-26'];
  const seasons=(kxWindow==='cur')?curSeasons:tenureSeasons;
  const wEmbed=(kxWindow==='cur')?(wc||w5):(w5||wc);
  if(kxSel.every(x=>x==null)&&wEmbed&&wEmbed.keys){{ for(let i=0;i<3;i++) kxSel[i]=wEmbed.keys[i]?wEmbed.keys[i].metric:null; }}
  host.innerHTML='<div style="text-align:center;color:#999;padding:42px">Loading game data…</div>';
  __kxEnsurePool(KX_LAST5,(pool)=>__kxRenderExplorer(pool,entry,seasons,teamNames));
}}
function __kxRenderExplorer(pool,entry,seasons,teamNames){{
  const host=document.getElementById('keys-content');
  const isTbl=(keysSubTab==='table');
  const nrm=__boxNorm;
  const analyzeKeys=seasons.map(s=>KX_SEASON_KEY[s]);
  if(kxView!=='all' && seasons.indexOf(kxView)<0) kxView='all';
  const viewSeasons=(kxView==='all')?seasons:[kxView];
  const viewKeys=viewSeasons.map(s=>KX_SEASON_KEY[s]);
  const teamAnalyze=pool.filter(g=>nrm(g.team)===nrm(currentKeysTeam)&&analyzeKeys.indexOf(g.sk)>=0);
  const teamView=teamAnalyze.filter(g=>viewKeys.indexOf(g.sk)>=0);
  const globalView=pool.filter(g=>viewKeys.indexOf(g.sk)>=0);
  const targets=kxSel.map(k=>k?__kxAutoTarget(teamAnalyze,k):null);
  const nSel=Math.max(targets.filter(Boolean).length,1);
  const tt=__kxHitTable(teamView,targets,nSel), gt=__kxHitTable(globalView,targets,nSel);
  const allMetrics=pool.length?Object.keys(pool[0].m):[];
  // ── selects ──
  const seln=(html,oc)=>`<select onchange="${{oc}}" style="width:100%;padding:9px 13px;border:1px solid #cdd2da;border-radius:6px;background:#fff;color:#1a1f2e;font-size:0.9rem;cursor:pointer">${{html}}</select>`;
  const teamOpts=teamNames.map(t=>`<option value="${{t}}" ${{t===currentKeysTeam?'selected':''}}>${{t}}</option>`).join('');
  const tenSeasons=(entry.windows['5yr']&&entry.windows['5yr'].seasons)?entry.windows['5yr'].seasons.filter(s=>KX_SEASON_KEY[s]):['2025-26'];
  const span=tenSeasons.length>1?(tenSeasons[0]+' to '+tenSeasons[tenSeasons.length-1]):tenSeasons[0];
  const coach=(entry.windows['5yr']&&!entry.tenure_unknown)?(entry.coach||''):'';
  const analyzeOpts=`<option value="tenure" ${{kxWindow==='tenure'?'selected':''}}>${{span}}${{coach?(' (all under '+coach+')'):''}}</option><option value="cur" ${{kxWindow==='cur'?'selected':''}}>${{(entry.windows['cur']&&entry.windows['cur'].label)||'2025-26 only'}}</option>`;
  const viewOpts=['all'].concat(seasons).map(v=>`<option value="${{v}}" ${{kxView===v?'selected':''}}>${{v==='all'?'All Seasons':v}}</option>`).join('');
  const mSel=i=>seln('<option value="">— none —</option>'+allMetrics.map(k=>`<option value="${{k}}" ${{kxSel[i]===k?'selected':''}}>${{kxLabel(k)}}</option>`).join(''),`kxSetMetric(${{i}},this.value)`);
  const lbl=t=>`<div style="font-weight:700;color:#1a1f2e;font-size:0.82rem;margin:0 0 6px">${{t}}</div>`;
  // ── tables ──
  const th=(t,a)=>`<th style="padding:9px 16px;text-align:${{a||'left'}};background:#fff;border-bottom:2px solid #1a1f2e;color:#1a1f2e;font-size:0.84rem;font-weight:700;white-space:nowrap">${{t}}</th>`;
  const td=(t,a)=>`<td style="padding:8px 16px;text-align:${{a||'left'}};border-bottom:1px solid #edeff2;color:#2b3240;font-size:0.88rem;white-space:nowrap">${{t}}</td>`;
  const tgtRows=targets.map(tg=>tg?`<tr>${{td(kxLabel(tg.metric))}}${{td((tg.dir==='>='?'>= ':'<= ')+tg.target)}}</tr>`:'').join('');
  const tgtTbl=`<table style="border-collapse:collapse"><thead><tr>${{th('Metric')}}${{th('Target')}}</tr></thead><tbody>${{tgtRows}}</tbody></table>`;
  const pct=r=>{{ if(!r.g) return '—'; const p=100*r.w/r.g; return (Math.abs(p-Math.round(p))<0.05?Math.round(p):(Math.round(p*10)/10))+'%'; }};
  const mov=r=>r.g?(Math.round(10*r.mov/r.g)/10):'—';
  let hitRows='';
  for(let i=0;i<=nSel;i++){{ const r=tt[i],G=gt[i]; hitRows+=`<tr>${{td(i,'center')}}${{td(r.g,'center')}}${{td(pct(r),'center')}}${{td(r.w,'center')}}${{td(r.g-r.w,'center')}}${{td(mov(r),'center')}}${{td(pct(G),'center')}}${{td(mov(G),'center')}}</tr>`; }}
  const hitTbl=`<table style="border-collapse:collapse;min-width:680px"><thead><tr>${{th('Targets Hit','center')}}${{th('Num Games','center')}}${{th('Team Win Pct','center')}}${{th('W','center')}}${{th('L','center')}}${{th('Avg Margin of Victory','center')}}${{th('Global Win Pct','center')}}${{th('Global Avg MOV','center')}}</tr></thead><tbody>${{hitRows}}</tbody></table>`;
  // ── scatter ──
  const W=960,H=380,pL=40,pR=24,pT=22,pB=46;
  const mg=teamView.map(g=>g.margin); const mgs=mg.length?mg:[0];
  const minX=Math.min(-25,...mgs)-4,maxX=Math.max(25,...mgs)+4;
  const xS=v=>pL+((v-minX)/(maxX-minX))*(W-pL-pR);
  const yS=h=>pT+(1-h/nSel)*(H-pT-pB);
  let grid='';
  for(let h=0;h<=nSel;h++){{ const y=yS(h); grid+=`<line x1="${{pL}}" y1="${{y.toFixed(1)}}" x2="${{W-pR}}" y2="${{y.toFixed(1)}}" stroke="#edf0f3"/><text x="${{pL-10}}" y="${{(y+4).toFixed(1)}}" text-anchor="end" font-size="12" fill="#888">${{h}}</text>`; }}
  for(let v=Math.ceil(minX/10)*10;v<=maxX;v+=10){{ const x=xS(v); grid+=`<line x1="${{x.toFixed(1)}}" y1="${{pT}}" x2="${{x.toFixed(1)}}" y2="${{H-pB}}" stroke="${{v===0?'#cfd4da':'#f3f5f7'}}"/><text x="${{x.toFixed(1)}}" y="${{H-pB+18}}" text-anchor="middle" font-size="11" fill="#999">${{v}}</text>`; }}
  // Beeswarm: offset colliding dots up/down off their hit line so none overlap.
  const R=6, gap=2*R+0.5;
  const bandHalf=Math.min((H-pT-pB)/nSel/2*0.94, 70);
  const byH={{}};
  for(const g of teamView){{ const h=__kxHits(g,targets); (byH[h]=byH[h]||[]).push(g); }}
  let dots='';
  for(const hk in byH){{
    const baseY=yS(+hk), arr=byH[hk].slice().sort((a,b)=>a.margin-b.margin), placed=[];
    for(const g of arr){{
      const x=xS(g.margin);
      const collide=yy=>placed.some(p=>Math.abs(p.x-x)<gap && Math.abs(p.y-yy)<gap);
      let y=baseY;
      for(let i=0;i<80;i++){{ const o=(i%2?1:-1)*Math.ceil(i/2)*gap; if(Math.abs(o)>bandHalf) break; if(!collide(baseY+o)){{ y=baseY+o; break; }} y=baseY+o; }}
      placed.push({{x,y}});
      const tip=(g.res?'W ':'L ')+(g.margin>=0?'+':'')+g.margin+' vs '+g.opp+'  ('+g.date+')  |  '+targets.filter(Boolean).map(tg=>kxLabel(tg.metric)+': '+g.m[tg.metric]).join('   ');
      dots+=`<circle cx="${{x.toFixed(1)}}" cy="${{y.toFixed(1)}}" r="${{R}}" fill="${{g.res?'#21a05a':'#e23b3b'}}" fill-opacity="0.9" stroke="#fff" stroke-width="1"><title>${{tip.replace(/"/g,'&quot;')}}</title></circle>`;
    }}
  }}
  const scatter=`<svg viewBox="0 0 ${{W}} ${{H}}" style="width:100%;max-width:${{W}}px;height:auto;display:block;margin:0 auto">${{grid}}${{dots}}<text x="${{W/2}}" y="${{H-4}}" text-anchor="middle" font-size="12.5" fill="#555">Margin of Victory</text></svg>`;
  // ── game-by-game table (Key Metrics Table sub-tab) ──
  const selTargets=targets.filter(Boolean);
  const pd=s=>{{ const p=String(s).split('/'); return new Date(+p[2],+p[0]-1,+p[1]); }};
  const fmtv=(k,v)=>{{ if(v==null||isNaN(v)) return '—'; const n=Math.round(v*10)/10; return /%/.test(k)?(n+'%'):(''+n); }};
  const isHit=(g,tg)=>{{ const v=g.m[tg.metric]; if(v==null) return null; return (tg.dir==='>=')?(v>=tg.target):(v<=tg.target); }};
  const tdg=(t,a,bg)=>`<td style="padding:7px 14px;text-align:${{a||'left'}};border-bottom:1px solid #edeff2;color:#2b3240;font-size:0.86rem;white-space:nowrap;${{bg?('background:'+bg):''}}">${{t}}</td>`;
  let trows='';
  for(const g of teamView.slice().sort((a,b)=>pd(b.date)-pd(a.date))){{
    const h=__kxHits(g,targets); let mc='';
    for(const tg of selTargets){{ const hit=isHit(g,tg); const bg=(hit==null)?'':(hit?'#cdeccd':'#f3cccc'); mc+=tdg(fmtv(tg.metric,g.m[tg.metric]),'center',bg); }}
    trows+=`<tr data-h="${{h}}" data-s="${{(g.opp+' '+g.date).toLowerCase().replace(/"/g,'')}}">`+
      tdg(g.date)+tdg(currentKeysTeam)+tdg(g.opp)+tdg(g.pf,'center')+tdg(g.pa,'center')+
      tdg(g.res?'W':'L','center',g.res?'#cdeccd':'#f3cccc')+tdg(h,'center')+mc+`</tr>`;
  }}
  const mHeads=selTargets.map(tg=>th(kxLabel(tg.metric),'center')).join('');
  const gameTbl=`<div style="overflow-x:auto;margin-top:4px"><table style="border-collapse:collapse;width:100%;min-width:760px"><thead><tr>${{th('Date')}}${{th('Team')}}${{th('Opponent')}}${{th('Score','center')}}${{th('Opp Score','center')}}${{th('Result','center')}}${{th('Targets Hit','center')}}${{mHeads}}</tr></thead><tbody id="kxGameRows">${{trows}}</tbody></table></div>`;
  if(kxFilterHits!=='all'&&(+kxFilterHits>nSel||isNaN(+kxFilterHits))) kxFilterHits='all';
  const hitOpts=['all'].concat(Array.from({{length:nSel+1}},(_,i)=>''+i)).map(v=>`<option value="${{v}}" ${{v===kxFilterHits?'selected':''}}>${{v==='all'?'All':v}}</option>`).join('');
  // ── compose (EvanMiya layout) ──
  const card=(inner)=>`<div style="background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:24px 30px;margin:0 auto 22px;max-width:1240px;box-shadow:0 1px 3px rgba(0,0,0,0.05)">${{inner}}</div>`;
  const title=isTbl?'Keys to Victory Metrics Tables':'Key to Victory Metrics Explorer';
  if(!teamAnalyze.length){{ host.innerHTML=card(`<div style="font-weight:700;color:#1a1f2e;font-size:1.35rem;margin-bottom:12px">${{title}}</div><div style="display:flex;gap:26px;flex-wrap:wrap;align-items:flex-end"><div style="min-width:240px;flex:1">${{lbl('Team:')}}${{seln(teamOpts,'kxSetTeam(this.value)')}}</div></div>`)+card(`<div style="text-align:center;color:#999;padding:30px">No box-score games found for ${{currentKeysTeam}}.</div>`); return; }}
  const instr=isTbl
    ? `<b>Instructions:</b> This page lets you choose different game metrics (and their target values) and see how they have varied game-to-game. The metrics in the Key Metrics Report are here, along with others that are also important for the team. Select the team and seasons to analyze, then pick a target (one or more metrics). At the top you'll see the target value for each metric, along with stats on team performance based on those targets being met in each game. In the table, you'll see each game listed, with the values for each metric and how many targets were hit. If a value is colored <span style="color:#21a05a;font-weight:700">green</span>, the team hit that metric's target; if <span style="color:#e23b3b;font-weight:700">red</span>, it did not. You can also filter to only games where a specified number of targets were met.`
    : `<b>Instructions:</b> This graph lets you visualize the team's key-metric targets on a game-by-game basis. You can choose any of the targets listed in the Key Metrics Report, along with many others. Select the team and seasons to analyze, then pick a target (one or more metrics). At the top you'll see the target value for each metric along with the team's performance based on those targets being met in each game. On the graph, games are split by how many targets were met — games hitting more targets sit higher, fewer sit lower. Hover a point to see the game's result and how the team fared on the target metrics. <span style="color:#21a05a;font-weight:700">Green dots</span> indicate wins, and <span style="color:#e23b3b;font-weight:700">red dots</span> indicate losses. If a metric matters to the team's success, you'll see more green dots up top and more red dots down low.`;
  const header=card(
    `<div style="font-weight:700;color:#1a1f2e;font-size:1.35rem;padding-bottom:16px;border-bottom:1px solid #e3e6ea;margin-bottom:18px">${{title}}</div>`+
    `<p style="color:#3a4250;font-size:0.9rem;line-height:1.62;margin:0 0 20px">${{instr}}</p>`+
    `<div style="display:flex;gap:26px;flex-wrap:wrap;align-items:flex-end"><div style="min-width:240px;flex:1">${{lbl('Team:')}}${{seln(teamOpts,'kxSetTeam(this.value)')}}</div><div style="min-width:320px;flex:1.5">${{lbl('Choose Seasons to Analyze:')}}${{seln(analyzeOpts,'kxSetWindow(this.value)')}}</div></div>`);
  const tableBottom=
    `<div style="display:flex;gap:26px;flex-wrap:wrap;align-items:flex-end;margin:26px 0 6px"><div style="min-width:300px;flex:1">${{lbl('Choose Season To View')}}${{seln(viewOpts,'kxSetView(this.value)')}}</div><div style="min-width:300px;flex:1">${{lbl('Filter by Number of Targets Hit')}}<select id="kxHitsFilter" onchange="__kxApplyTableFilters()" style="width:100%;padding:9px 13px;border:1px solid #cdd2da;border-radius:6px;background:#fff;color:#1a1f2e;font-size:0.9rem;cursor:pointer">${{hitOpts}}</select></div></div>`+
    `<div style="display:flex;justify-content:flex-end;margin:14px 0 8px"><input id="kxSearch" placeholder="Search…" value="${{(kxSearch||'').replace(/"/g,'&quot;')}}" oninput="__kxApplyTableFilters()" style="min-width:220px;padding:8px 12px;border:1px solid #cdd2da;border-radius:6px;font-size:0.9rem"></div>`+
    gameTbl+
    `<div style="text-align:center;font-size:0.72rem;color:#aaa;margin-top:10px">A value is <span style="color:#1f8a4c;font-weight:700">green</span> when the team hit that metric's target, <span style="color:#c0392b;font-weight:700">red</span> when it missed. Targets auto-set over the analyze window (point-biserial direction + Youden's J).</div>`;
  const explorerBottom=
    `<div style="max-width:360px;margin:26px 0 6px">${{lbl('Choose Season To View')}}${{seln(viewOpts,'kxSetView(this.value)')}}</div>`+
    `<div style="text-align:center;font-weight:700;color:#1a1f2e;font-size:1.3rem;margin:20px 0 2px">Key Metrics Explorer</div>${{scatter}}`+
    `<div style="text-align:center;font-size:0.8rem;color:#777;margin-top:6px">Wins are in <span style="color:#21a05a;font-weight:700">green</span>, losses in <span style="color:#e23b3b;font-weight:700">red</span></div>`+
    `<div style="text-align:center;font-size:0.72rem;color:#aaa;margin-top:8px">Targets auto-set to the cut that best splits this team's wins from losses (point-biserial direction + Youden's J), over the analyze window. Global = all CCC teams over the ${{KX_LAST5[KX_LAST5.length-1]}}→${{KX_LAST5[0]}} window (~${{globalView.length.toLocaleString()}} team-games, counted from both sides of each game), computed from box scores.</div>`;
  const body=card(
    `<div style="display:flex;gap:26px;flex-wrap:wrap;align-items:flex-end;margin-bottom:20px"><div style="min-width:210px;flex:1">${{lbl('Choose Metric #1')}}${{mSel(0)}}</div><div style="min-width:210px;flex:1">${{lbl('Choose Metric #2')}}${{mSel(1)}}</div><div style="min-width:210px;flex:1">${{lbl('Choose Metric #3')}}${{mSel(2)}}</div></div>`+
    `<div style="display:flex;gap:44px;flex-wrap:wrap;align-items:flex-start"><div>${{tgtTbl}}</div><div style="flex:1;min-width:620px;overflow-x:auto">${{hitTbl}}</div></div>`+
    (isTbl?tableBottom:explorerBottom));
  host.innerHTML=header+body;
  if(isTbl) __kxApplyTableFilters();
}}

function renderKeys() {{
  const host = document.getElementById('keys-content');
  const MAP = (typeof TEAM_KEYS !== 'undefined' && TEAM_KEYS) ? TEAM_KEYS : null;
  const teamNames = MAP ? Object.keys(MAP).sort((a, b) => a.localeCompare(b)) : [];
  if (!MAP || !teamNames.length) {{ host.innerHTML = '<div style="text-align:center;color:#999;padding:50px">No keys data available.</div>'; return; }}
  if (!currentKeysTeam || !MAP[currentKeysTeam]) currentKeysTeam = MAP['Moorpark'] ? 'Moorpark' : teamNames[0];
  const entry = MAP[currentKeysTeam];
  const coach = entry.coach || '';
  const windows = entry.windows || {{}};
  if (!windows[currentKeysWindow]) currentKeysWindow = Object.keys(windows)[0];
  const D = windows[currentKeysWindow];
  const maxN = D.max_targets || D.keys.length;
  if (keysN > maxN) keysN = maxN;
  const N = keysN;
  const keys = D.keys.slice(0, N);

  // team targets-hit table from per-game hit flags (first N keys)
  const team = [];
  for (let i = 0; i <= N; i++) team.push({{ g: 0, w: 0, l: 0, mov: 0 }});
  for (const gm of D.games) {{
    let h = 0; for (let i = 0; i < N; i++) if (gm.hits[i]) h++;
    const r = team[h]; r.g++; r.w += gm.res; r.l += (1 - gm.res); r.mov += gm.margin;
  }}
  const tPct = (r) => r.g ? (100 * r.w / r.g) : null;
  const tMov = (r) => r.g ? (r.mov / r.g) : null;
  const gl = (D.global && D.global[String(N)]) ? D.global[String(N)] : null;

  // ── light-theme building blocks ──
  const card = (inner) => `<div style="background:#fff;border:1px solid #e3e6ea;border-radius:7px;padding:20px 26px;margin:0 auto 18px;max-width:1180px;box-shadow:0 1px 2px rgba(0,0,0,0.04)">${{inner}}</div>`;
  const para = (t) => `<p style="color:#384150;font-size:0.93rem;line-height:1.6;margin:11px 0">${{t}}</p>`;
  const lbl = (t) => `<div style="font-weight:700;color:#1a1f2e;font-size:0.82rem;margin:0 0 5px">${{t}}</div>`;
  const sel = (opts, onchange) => `<select onchange="${{onchange}}" style="width:100%;padding:9px 12px;border:1px solid #cdd2da;border-radius:6px;background:#fff;color:#1a1f2e;font-size:0.9rem;cursor:pointer">${{opts}}</select>`;
  const th = (t, a) => `<th style="padding:8px 13px;text-align:${{a || 'center'}};border-bottom:2px solid #1a1f2e;background:#fff;color:#1a1f2e;font-size:0.82rem;font-weight:700;white-space:nowrap">${{t}}</th>`;
  const td = (t, a) => `<td style="padding:7px 13px;text-align:${{a || 'center'}};border-bottom:1px solid #edeff2;color:#2b3240;font-size:0.87rem;white-space:nowrap">${{t}}</td>`;
  const mtTable = (rows) => `<table style="border-collapse:collapse"><thead><tr>${{th('Metric','left')}}${{th('Target','left')}}</tr></thead><tbody>${{rows}}</tbody></table>`;
  const hitHead = `<thead><tr>${{th('Targets Hit')}}${{th('Num Games')}}${{th('Team Win Pct')}}${{th('W')}}${{th('L')}}${{th('Avg Margin of Victory')}}${{th('Global Win Pct')}}${{th('Global Avg MOV')}}</tr></thead>`;
  const twoCol = (a, b) => `<div style="display:flex;gap:34px;flex-wrap:wrap;align-items:flex-start;margin-top:8px"><div>${{a}}</div><div style="flex:1;min-width:min(520px,100%);max-width:100%;overflow-x:auto">${{b}}</div></div>`;

  // ── selects ──
  const teamOpts = teamNames.map(t => `<option value="${{t}}" ${{t === currentKeysTeam ? 'selected' : ''}}>${{t}}</option>`).join('');
  const winOpts = Object.keys(windows).map(w => `<option value="${{w}}" ${{w === currentKeysWindow ? 'selected' : ''}}>${{windows[w].label}}</option>`).join('');
  let nOptsHtml = ''; for (let k = 1; k <= maxN; k++) nOptsHtml += `<option value="${{k}}" ${{k === N ? 'selected' : ''}}>${{k}}</option>`;

  // ── narrative phrasing ──
  const __numWord = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight'];
  const __nSeasons = (D.seasons || []).length;
  const __seasonsWord = __numWord[__nSeasons] || __nSeasons;
  const winPhrase = currentKeysWindow !== '5yr'
    ? `in the ${{D.window}} season`
    : (__nSeasons === 1
        ? `in the ${{D.window}} season${{coach && !entry.tenure_unknown ? ' under ' + coach : ''}}`
        : `in the last ${{__seasonsWord}} seasons${{coach && !entry.tenure_unknown ? ' under ' + coach : ''}}`);
  const since = currentKeysWindow === '5yr' ? `since the start of the ${{D.seasons[0]}} season` : 'this season';
  const longs = keys.map(k => k.long || k.label);
  const listEng = __englishList(longs);
  const phrEng = __englishList(keys.map(__kPhrase));
  let hitSent = [];
  for (let h = N; h >= 1; h--) {{
    const r = team[h]; const rec = `${{r.w}}-${{r.l}} (${{__kPn(tPct(r))}}%)`;
    if (h === N) hitSent.push(`when they hit ${{N === 1 ? 'this target' : 'all of these marks'}} they have a record of ${{rec}} and ${{__movPhrase(tMov(r))}}`);
    else hitSent.push(`When they hit ${{h}} out of the ${{N}} goals, they have a record of ${{rec}}`);
  }}
  const r0 = team[0];
  const zero = `However, when they don't meet ${{N === 1 ? 'this target' : 'any of these target values'}}, they have a record of ${{r0.w}}-${{r0.l}} (${{__kPn(tPct(r0))}}%) and ${{__movPhrase(tMov(r0))}}`;
  const narrative = `The key metrics for ${{D.team}} ${{winPhrase}} are ${{listEng}}. They perform at their best when they ${{phrEng}}. In the ${{D.n_games}} games they have played ${{since}}, ${{hitSent[0]}}.${{hitSent.length > 1 ? ' ' + hitSent.slice(1).join('. ') + '.' : ''}} ${{zero}}.`;

  // ── key metrics tables ──
  const mtRows = keys.map(k => `<tr>${{td(k.label, 'left')}}${{td(k.dir + ' ' + k.target, 'left')}}</tr>`).join('');
  let hitRows = '';
  for (let h = 0; h <= N; h++) {{
    const r = team[h]; const gr = gl ? gl[h] : null;
    hitRows += `<tr>${{td(h)}}${{td(r.g)}}${{td(__kPct(tPct(r)))}}${{td(r.w)}}${{td(r.l)}}${{td(__kNum(tMov(r)))}}${{td(gr ? __kPct(gr.win_pct) : '—')}}${{td(gr ? __kNum(gr.avg_mov) : '—')}}</tr>`;
  }}
  const hitTable = `<table style="border-collapse:collapse;width:100%">${{hitHead}}<tbody>${{hitRows}}</tbody></table>`;

  // ── style metrics report ──
  const styleIntro = `In the Style Metrics section, we look at stats that identify a team's style of play or in-game strategy, and look at ones that are particularly interesting for ${{D.team}}, such as pace of play, emphasis on shooting threes, getting to the free throw line, assist percentage, and bench scoring.`;
  let styleHtml = `<div style="font-size:1.2rem;font-weight:600;color:#1a1f2e;margin:6px 0 2px">Style Metrics Report:</div>` + para(styleIntro);
  (D.style || []).forEach((s, i) => {{
    const p = __stylePhrase(s), hr = s.hit, mr = s.miss, gh = s.global_hit || {{}}, gm2 = s.global_miss || {{}};
    const sn = `${{D.team}} has performed better when they ${{p.better}}. In the ${{D.n_games}} games they have played ${{since}}, when ${{p.hit}} they have a record of ${{hr.w}}-${{hr.l}} (${{__kPn(hr.win_pct)}}%) and ${{__movPhrase(hr.avg_mov)}}. When ${{p.miss}} they have a record of ${{mr.w}}-${{mr.l}} (${{__kPn(mr.win_pct)}}%) and ${{__movPhrase(mr.avg_mov)}}.`;
    const smt = mtTable(`<tr>${{td(s.label, 'left')}}${{td(s.dir + ' ' + s.target, 'left')}}</tr>`);
    const sRows = [['0', mr, gm2], ['1', hr, gh]].map(row => {{
      const n = row[0], r = row[1], gr = row[2];
      return `<tr>${{td(n)}}${{td(r.games)}}${{td(__kPct(r.win_pct))}}${{td(r.w)}}${{td(r.l)}}${{td(__kNum(r.avg_mov))}}${{td(gr.win_pct != null ? __kPct(gr.win_pct) : '—')}}${{td(gr.avg_mov != null ? __kNum(gr.avg_mov) : '—')}}</tr>`;
    }}).join('');
    const sht = `<table style="border-collapse:collapse;width:100%">${{hitHead}}<tbody>${{sRows}}</tbody></table>`;
    styleHtml += `<div style="font-size:1.05rem;font-weight:600;color:#1a1f2e;margin:22px 0 2px">Style Metric ${{i + 1}}: ${{__STYLE_LONG[s.label] || s.label}}</div>` + para(sn) + twoCol(smt, sht);
  }});

  host.innerHTML = `
  <div style="background:#f3f4f6;padding:24px 18px 40px;border-radius:8px">
    ${{card(
      `<div style="font-size:1.3rem;font-weight:600;color:#1a1f2e;margin:0 0 2px">Keys to Victory Automated Team Report</div>` +
      para('<b>Instructions:</b> This report identifies certain metrics that have been important predictors of game success for each team. Select a team, then choose what seasons to analyze. You can either choose recent seasons under the current head coach (up to 5 years) or just the current season. Finally, choose a <b style="color:#2f6fed">Number of Targets</b> which determines the number of important metrics that will be identified together for the team. The report will also cover the key stylistic metrics for the team at the bottom.') +
      `<div style="display:flex;gap:24px;flex-wrap:wrap;margin-top:10px"><div style="flex:1;min-width:240px">${{lbl('Team:')}}${{sel(teamOpts, 'keysSetTeam(this.value)')}}</div><div style="flex:2;min-width:min(320px,100%)">${{lbl('Choose Seasons to Analyze:')}}${{sel(winOpts, 'keysSetWindow(this.value)')}}</div></div>`
    )}}
    ${{card(
      `<div style="max-width:240px">${{lbl('Number of Targets:')}}${{sel(nOptsHtml, 'keysSetN(this.value)')}}</div>` +
      `<div style="font-size:1.15rem;font-weight:600;color:#1a1f2e;margin:20px 0 2px">Key Metrics: ${{listEng}}</div>` +
      para(narrative) +
      para("The tables below show the target values for each metric and how successful the team has been based on the number of targets that they hit in each game. Performances by similar teams historically are also included in the 'Global' columns in order to show how important these metrics are to " + D.team + "'s success, compared to other similar teams.") +
      twoCol(mtTable(mtRows), hitTable) +
      `<div style="height:24px"></div>` + styleHtml
    )}}
  </div>`;
  window.scrollTo(0, 0);
}}

function __luF(v, d) {{ return (v == null || isNaN(v)) ? '—' : Number(v).toFixed(d == null ? 1 : d); }}
function __luSign(v) {{ const n = Number(v) || 0; return (n > 0 ? '+' : '') + __luF(n, 1); }}
function __luCol(v, t) {{ const n = Number(v) || 0; return n >= t ? '#1a5c30' : (n <= -t ? '#7b1b1b' : '#555'); }}

// Combo metric columns: [key, label, decimals]. Every metric the lineup data
// supports (the team chart-metric set minus opponent-shooting splits Hudl lacks).
// Lineup metrics grouped into themed tables (no more one giant scroll table).
// [theme name, [[key,label,decimals], ...]]. CTX (Min/Poss/Net/ORtg/DRtg) leads
// every table for context; theme-specific columns follow.
const LU_CTX = [
  ['min','Min',0], ['poss','Poss',0], ['net100','Net/100',1], ['adj_net100','Adj Net/100',1],
  ['ortg','ORtg',1], ['drtg','DRtg',1]
];
const LU_THEMES = [
  ['Overview &amp; Margins', LU_CTX.concat([
    ['adj_ortg','Adj ORtg',1], ['adj_drtg','Adj DRtg',1], ['opp_net','Opp Net',1],
    ['net40','Net/40',1], ['pm','+/-',0], ['ppp','PPP',2], ['pace','Pace',1]
  ])],
  ['Shooting', LU_CTX.concat([
    ['efg','eFG%',1], ['ts','TS%',1], ['fgp','FG%',1],
    ['twop','2P%',1], ['tpp','3P%',1], ['ftp','FT%',1], ['tpar','3PAr',1], ['ftr','FTr',1]
  ])],
  ['Offense &amp; Scoring (per 40)', LU_CTX.concat([
    ['pts40','Pts/40',1], ['fgm40','FGM/40',1], ['fga40','FGA/40',1],
    ['tpm40','3PM/40',1], ['tpa40','3PA/40',1], ['ftm40','FTM/40',1], ['fta40','FTA/40',1],
    ['pip40','PiP/40',1], ['scp40','SCP/40',1], ['pot40','PoT/40',1]
  ])],
  ['Playmaking &amp; Ball Control', LU_CTX.concat([
    ['ast_pct','AST%',1], ['ast40','AST/40',1], ['atov','A:TO',2],
    ['tov','TOV%',1], ['to40','TO/40',1]
  ])],
  ['Rebounding', LU_CTX.concat([
    ['oreb_pct','OREB%',1], ['dreb_pct','DREB%',1], ['oreb40','OREB/40',1],
    ['dreb40','DREB/40',1], ['reb40','REB/40',1], ['reb_margin40','Reb Mgn/40',1]
  ])],
  ['Defense &amp; Activity', LU_CTX.concat([
    ['pa40','PA/40',1], ['stl40','STL/40',1],
    ['blk40','BLK/40',1], ['defl40','DEFL/40',1], ['chg40','CHG/40',2],
    ['opp_oreb40','OReb Allowed/40',1], ['foul40','Foul/40',1]
  ])]
];
// Player on-court table columns: [key, label, decimals, isString]
const LU_PCOLS = [
  ['min','Min',0], ['on_net40','On-Court Net/40',1], ['onoff','On/Off',1],
  ['on_net100','On Net/100',1], ['adj_net100','Adj Net/100',1], ['opp_net','Opp Net',1],
  ['on_ortg','On ORtg',1], ['on_drtg','On DRtg',1], ['apm','Adj +/-',1]
];
let luSize = '5', luPosMode = null, luSortKey = 'min', luSortDir = 'desc';
let luPKey = 'apm', luPDir = 'desc';
let luSubset = 'full';
let luNoGarbage = false;
// game-subset splits (sourced from per-game offensive logs)
const LU_SUBSETS = [['full','Full Season'],['conf','Conference'],['conf_wins','Conference Wins'],
  ['conf_losses','Conference Losses'],['nonconf','Non-Conference'],['nonconf_wins','Non-Conference Wins'],
  ['nonconf_losses','Non-Conference Losses'],['last5','Last 5 Games'],['last10','Last 10 Games'],
  ['home','Home'],['away','Away'],['neutral','Neutral'],['away_neutral','Away + Neutral'],
  ['wins','Wins'],['losses','Losses'],
  ['q1a','Quad 1A'],['q1','Quad 1'],['q2','Quad 2'],['q12','Quad 1+2'],['q3','Quad 3'],['q4','Quad 4']];
// Active dataset for the selected split. If "Remove Garbage Time" is on and a
// garbage-removed version exists for this split, use it; else fall back.
function __luData() {{
  if (typeof MOORPARK_LINEUPS === 'undefined' || !MOORPARK_LINEUPS) return null;
  if (luNoGarbage && MOORPARK_LINEUPS.subsets_ng && MOORPARK_LINEUPS.subsets_ng[luSubset]) {{
    return MOORPARK_LINEUPS.subsets_ng[luSubset];
  }}
  const subs = MOORPARK_LINEUPS.subsets;
  if (subs) return subs[luSubset] || null;
  return luSubset === 'full' ? MOORPARK_LINEUPS : null;
}}
// Does the current split have garbage-removed data available?
function __luHasNG() {{
  return !!(typeof MOORPARK_LINEUPS !== 'undefined' && MOORPARK_LINEUPS &&
            MOORPARK_LINEUPS.subsets_ng && MOORPARK_LINEUPS.subsets_ng[luSubset]);
}}
function luSetSubset(k) {{ luSubset = k; renderLineups(lineupsReturnTeam); }}
function luSetNoGarbage(on) {{ luNoGarbage = !!on; renderLineups(lineupsReturnTeam, true); }}
// positional toggles: [key, button label, table label]
const LU_POS = [['P','PG','Each guard (1 on floor)'],['backcourt','Backcourt','Backcourt (guard trios)'],
  ['guard_fwd','PG+C','Guard + Forward pairs'],['frontcourt','Frontcourt','Frontcourt (forward pairs)'],
  ['C','C','Each forward (1 on floor)']];
function luModeLabel(){{ if(!luPosMode) return luSize; const p=LU_POS.find(x=>x[0]===luPosMode); return p?p[2]:luPosMode; }}
function luModeBtns(){{
  ['2','3','4','5'].forEach(s => {{ const b=document.getElementById('lu-size-'+s);
    if(b){{ const act=(!luPosMode&&s===luSize); b.style.background=act?'#ffd700':'#2a2a40';
      b.style.color=act?'#1a1a2e':'#ffd700'; b.style.fontWeight=act?'700':'600'; }} }});
  LU_POS.forEach(([k]) => {{ const b=document.getElementById('lu-pos-'+k);
    if(b){{ const act=(luPosMode===k); b.style.background=act?'#4fc3f7':'#2a2a40';
      b.style.color=act?'#06243a':'#4fc3f7'; b.style.fontWeight=act?'700':'600'; }} }});
}}
function luSetSize(k) {{ luSize = k; luPosMode = null; luSortKey = 'min'; luSortDir = 'desc'; luTrimFilters(); luRenderPlayerFilters(); renderComboTable(); }}
function luSetPos(m) {{ luPosMode = m; luSortKey = 'min'; luSortDir = 'desc'; luTrimFilters(); luRenderPlayerFilters(); renderComboTable(); }}

// ── On-Court / Off-Court player filters for the combo tables ──
// Select up to (combo size) players who must be ON the floor, and up to that
// many who must be OFF it; the N-man combo tables filter to matching lineups.
let luOnCourt = [], luOffCourt = [], luRoster = [], luOpenPanel = null;
function luComboSize() {{
  if (luPosMode) return ({{ P: 1, backcourt: 3, guard_fwd: 2, frontcourt: 2, C: 1 }})[luPosMode] || 5;
  return parseInt(luSize, 10) || 5;
}}
function luTrimFilters() {{
  const m = luComboSize();
  if (luOnCourt.length > m) luOnCourt = luOnCourt.slice(0, m);
  if (luOffCourt.length > m) luOffCourt = luOffCourt.slice(0, m);
}}
function luTogglePanel(which) {{
  // Track which panel is open so it survives the re-render after a pick.
  luOpenPanel = (luOpenPanel === which) ? null : which;
  luRenderPlayerFilters();
}}
function luTogglePlayer(which, idx) {{
  const name = luRoster[idx]; if (name == null) return;
  const arr = which === 'on' ? luOnCourt : luOffCourt;
  const other = which === 'on' ? luOffCourt : luOnCourt;
  const i = arr.indexOf(name);
  if (i >= 0) arr.splice(i, 1);
  else {{
    if (arr.length >= luComboSize()) return;          // cap at combo size
    const j = other.indexOf(name); if (j >= 0) other.splice(j, 1);  // not in both lists
    arr.push(name);
  }}
  luRenderPlayerFilters(); renderComboTable();
}}
function luClearFilter(which) {{
  if (which === 'on') luOnCourt = []; else luOffCourt = [];
  luRenderPlayerFilters(); renderComboTable();
}}
function luRenderPlayerFilters() {{
  const host = document.getElementById('lu-player-filters'); if (!host) return;
  const full = (typeof MOORPARK_LINEUPS !== 'undefined' && MOORPARK_LINEUPS) ? MOORPARK_LINEUPS : null;
  luRoster = full ? (full.players || []).map(p => p.name).sort((a, b) => a.localeCompare(b)) : [];
  const max = luComboSize();
  const widget = (which, arr, label, color) => {{
    const sel = arr.length ? arr.join(', ') : 'Any';
    const items = luRoster.map((n, i) => {{
      const on = arr.includes(n);
      const dis = !on && arr.length >= max;
      return `<label style="display:flex;align-items:center;gap:7px;padding:4px 11px;cursor:${{dis ? 'not-allowed' : 'pointer'}};opacity:${{dis ? '0.4' : '1'}};color:#eee;font-size:0.82rem;white-space:nowrap"><input type="checkbox" ${{on ? 'checked' : ''}} ${{dis ? 'disabled' : ''}} onchange="luTogglePlayer('${{which}}',${{i}})">${{n}}</label>`;
    }}).join('');
    return `<div style="position:relative;display:inline-block;text-align:left">
      <button onclick="luTogglePanel('${{which}}')" style="background:#2a2a40;border:1px solid ${{color}};color:${{color}};font-weight:600;padding:5px 12px;border-radius:5px;cursor:pointer;font-size:0.82rem;max-width:320px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${{label}}: <span style="color:#fff">${{sel}}</span> &#9662;</button>
      <div id="lu-${{which}}-panel" style="display:${{luOpenPanel === which ? 'block' : 'none'}};position:absolute;z-index:60;top:34px;left:0;background:#161b2e;border:1px solid ${{color}};border-radius:6px;padding:2px 0;max-height:320px;overflow-y:auto;min-width:210px;box-shadow:0 6px 18px rgba(0,0,0,0.55)">
        <div style="padding:5px 11px 6px;border-bottom:1px solid #333;color:#999;font-size:0.72rem">Up to ${{max}} &middot; <span onclick="luClearFilter('${{which}}')" style="color:${{color}};cursor:pointer">clear</span></div>
        ${{items}}
      </div></div>`;
  }};
  const ngAvail = __luHasNG();
  const gbBox = `<label title="${{ngAvail ? 'Subtract logged garbage-time possessions from both ends' : 'No garbage-time possessions logged for this split yet'}}" style="display:inline-flex;align-items:center;gap:7px;cursor:${{ngAvail ? 'pointer' : 'not-allowed'}};color:${{ngAvail ? '#ffd700' : '#666'}};font-weight:600;font-size:0.85rem">`
    + `<input type="checkbox" ${{luNoGarbage ? 'checked' : ''}} ${{ngAvail ? '' : 'disabled'}} onchange="luSetNoGarbage(this.checked)" style="cursor:${{ngAvail ? 'pointer' : 'not-allowed'}}">`
    + `Remove Garbage Time${{ngAvail ? '' : ' <span style=\"color:#666;font-weight:400;font-size:0.78rem\">(none logged for this split)</span>'}}</label>`;
  host.innerHTML = `<div style="display:flex;gap:12px;justify-content:center;align-items:flex-start;flex-wrap:wrap">`
    + widget('on', luOnCourt, 'On Court', '#6ee7a0')
    + widget('off', luOffCourt, 'Off Court', '#fb923c')
    + `</div><div style="margin-top:9px;text-align:center">${{gbBox}}</div>`;
}}
function luSortCombo(key) {{
  if (luSortKey === key) luSortDir = luSortDir === 'desc' ? 'asc' : 'desc';
  else {{ luSortKey = key; luSortDir = key === 'players' ? 'asc' : 'desc'; }}
  renderComboTable();
}}
function renderComboTable() {{
  const D = __luData();
  luModeBtns();
  let rows = (luPosMode ? (((D || {{}}).pos_sets || {{}})[luPosMode] || [])
                        : (((D || {{}}).combos || {{}})[luSize] || [])).slice();
  const hasFilter = luOnCourt.length || luOffCourt.length;
  if (hasFilter) {{
    rows = rows.filter(r => {{
      const set = new Set(r.players);
      for (let p of luOnCourt) if (!set.has(p)) return false;
      for (let p of luOffCourt) if (set.has(p)) return false;
      return true;
    }});
  }}
  if (!rows.length) {{
    document.getElementById('lu-combo-table').innerHTML =
      `<div style="color:#777;padding:20px;text-align:center">No ${{luModeLabel()}} lineups ${{hasFilter ? 'match the selected players' : 'meet the minutes floor'}}.</div>`;
    return;
  }}
  rows.sort((a, b) => {{
    if (luSortKey === 'players') {{
      const an = a.players.join(' '), bn = b.players.join(' ');
      return luSortDir === 'asc' ? an.localeCompare(bn) : bn.localeCompare(an);
    }}
    const av = Number(a[luSortKey]) || 0, bv = Number(b[luSortKey]) || 0;
    return luSortDir === 'desc' ? (bv - av) : (av - bv);
  }});
  const lh = 'background:#1a1a2e;color:#fff;padding:6px 7px;text-align:right;font-size:0.7rem;white-space:nowrap;cursor:pointer';
  const td = 'padding:5px 7px;text-align:right;border-bottom:1px solid #e8e8e8;font-size:0.78rem;color:#000';
  const stickH = 'position:sticky;left:0;z-index:3;background:#1a1a2e;text-align:left;min-width:210px';
  const stickD = 'position:sticky;left:0;z-index:1;background:#fff;text-align:left;font-size:0.72rem;min-width:210px';
  const arrow = (k) => luSortKey === k ? (luSortDir === 'desc' ? ' ▼' : ' ▲') : '';
  // signed/colored metrics: key -> threshold for green/red shading
  const COLORED = {{ net100: 10, adj_net100: 10, net40: 5, pm: 5, reb_margin40: 3, opp_net: 5 }};
  const renderTbl = (cols) => {{
    const head = `<th style="${{lh}};${{stickH}}" onclick="luSortCombo('players')">Lineup (${{luModeLabel()}})</th>` +
      cols.map(c => `<th style="${{lh}}${{COLORED[c[0]] ? ';background:#2a3a5c' : ''}}" onclick="luSortCombo('${{c[0]}}')">${{c[1]}}${{arrow(c[0])}}</th>`).join('');
    const body = rows.map((r, i) => `<tr><td style="${{td}};${{stickD}};background:${{i % 2 === 0 ? '#d9d9d9' : '#fff'}}">${{r.players.join(' · ')}}</td>` +
      cols.map(c => {{
        const v = r[c[0]];
        const txt = (v == null || isNaN(v)) ? '—' : Number(v).toFixed(c[2]);
        const thr = COLORED[c[0]];
        const col = thr ? __luCol(v, thr) : '#000';
        return `<td style="${{td}};color:${{col}}${{thr ? ';font-weight:700' : ''}}">${{(thr && v > 0 ? '+' : '') + txt}}</td>`;
      }}).join('') + `</tr>`).join('');
    return `<div style="overflow-x:auto"><table style="border-collapse:collapse;width:100%"><thead><tr>${{head}}</tr></thead><tbody>${{body}}</tbody></table></div>`;
  }};
  // ── Top Lineups: fixed ranking by Net/100 (best units at a glance) ──
  const TOP_COLS = [['net100','Net/100',1],['adj_net100','Adj Net/100',1],['opp_net','Opp Net',1],
    ['min','Min',0],['poss','Poss',0],['ortg','ORtg',1],['drtg','DRtg',1],
    ['efg','eFG%',1],['ts','TS%',1],['oreb_pct','OREB%',1],['dreb_pct','DREB%',1],['tov','TOV%',1]];
  const top = rows.slice().sort((a, b) => (Number(b.net100) || 0) - (Number(a.net100) || 0)).slice(0, 10);
  const topHead = `<th style="${{lh}};text-align:center;min-width:28px">#</th><th style="${{lh}};${{stickH}}">Lineup (${{luModeLabel()}})</th>` +
    TOP_COLS.map(c => `<th style="${{lh}}${{COLORED[c[0]] ? ';background:#2a3a5c' : ''}}">${{c[1]}}</th>`).join('');
  const topBody = top.map((r, i) => `<tr><td style="${{td}};text-align:center;font-weight:700;color:#1a1a2e;background:${{i % 2 === 0 ? '#d9d9d9' : '#fff'}}">${{i + 1}}</td><td style="${{td}};${{stickD}};background:${{i % 2 === 0 ? '#d9d9d9' : '#fff'}}">${{r.players.join(' · ')}}</td>` +
    TOP_COLS.map(c => {{
      const v = r[c[0]];
      const txt = (v == null || isNaN(v)) ? '—' : Number(v).toFixed(c[2]);
      const thr = COLORED[c[0]];
      const col = thr ? __luCol(v, thr) : '#000';
      return `<td style="${{td}};color:${{col}}${{thr ? ';font-weight:700' : ''}}">${{(thr && v > 0 ? '+' : '') + txt}}</td>`;
    }}).join('') + `</tr>`).join('');
  const topTable = `<h4 style="color:#1a1a2e;font-size:1.05rem;margin:6px 0 4px;border-bottom:2px solid #ffd700;padding-bottom:3px">Top ${{luPosMode ? luModeLabel() : luSize + '-Man'}} Lineups <span style="color:#777;font-size:0.72rem;font-weight:400">ranked by Net/100 · weigh by Min/Poss</span></h4>` +
    `<div style="overflow-x:auto"><table style="border-collapse:collapse;width:100%"><thead><tr>${{topHead}}</tr></thead><tbody>${{topBody}}</tbody></table></div>`;

  document.getElementById('lu-combo-table').innerHTML = topTable + LU_THEMES.map(t =>
    `<h4 style="color:#1a1a2e;font-size:0.98rem;margin:20px 0 6px;border-bottom:1px solid #ffd700;padding-bottom:3px">${{t[0]}}</h4>` + renderTbl(t[1])
  ).join('');
}}
// ── Player On/Off cards (CBB-Analytics style: Core / Box / Offense / Defense,
//    each On · Off · Diff). Populated from p.onoff_adj; metrics we don't log yet
//    (box per-40, steals/blocks, pace) show "--" as placeholders. ──
let luPlayerCount = '6';
function luSetPlayerCount(v) {{ luPlayerCount = v; renderPlayerTable(); }}
// [label, path-in-onoff_adj, decimals, goodWhenHigher, suffix]; null path => "--"
const OO_CORE = [['Net Rating','eff.net',1,true,''],['Offensive Rating','eff.ortg',1,true,''],
  ['Defensive Rating','eff.drtg',1,false,''],['Pace','rate.pace',1,null,''],
  ['Effective FG%','off_ff.efg',1,true,'%'],['Off Rebound %','off_ff.oreb',1,true,'%'],
  ['Turnover %','off_ff.tov',1,false,'%'],['FT Attempt Rate','off_ff.ftr',1,true,'%']];
const OO_BOX = [['Points / 40','box.pts',1,true,''],['Assists / 40','box.ast',1,true,''],
  ['ORebs / 40','box.oreb',1,true,''],['DRebs / 40','box.dreb',1,true,''],
  ['Steals / 40','box.stl',1,true,''],['Blocks / 40','box.blk',1,true,''],
  ['Turnovers / 40','box.to',1,false,''],['PFs / 40','box.foul',1,false,'']];
const OO_OFF = [['Offensive Rating','eff.ortg',1,true,''],['True Shooting %','ts',1,true,'%'],
  ['3-Point Att Rate','rate.tpar',1,null,'%'],['FT Attempt Rate','off_ff.ftr',1,true,'%'],
  ['Assist %','rate.asp',1,true,'%'],['Turnover %','off_ff.tov',1,false,'%'],
  ['Ast/Tov Ratio','rate.ato',2,true,''],['Deflections / 40','defl40',1,true,'']];
const OO_DEF = [['Defensive Rating','eff.drtg',1,false,''],['Def Rebound %','def_reb',1,true,'%'],
  ['Steal %','rate.stl',1,true,'%'],['Block %','rate.blk',1,true,'%'],
  ['Hakeem %','hakeem',1,true,'%'],['PF Efficiency','pf_eff',2,true,''],
  ['Steals / PF','stl_pf',2,true,''],['Blocks / PF','blk_pf',2,true,'']];
function __ooGet(oo, path) {{ if (!path || !oo) return null; const a = path.split('.'); if (a.length === 1) return oo[a[0]] || null; const o = oo[a[0]]; return o ? o[a[1]] : null; }}
function __ooTbl(title, defs, oo) {{
  const hh = 'background:#1a3a6e;color:#fff;padding:5px 8px;font-size:0.7rem;white-space:nowrap';
  const td = 'padding:4px 8px;border-bottom:1px solid #eee;font-size:0.77rem;text-align:right;color:#000';
  const fmt = (v, d, s) => (v == null || isNaN(v)) ? '--' : (Number(v).toFixed(d) + (s || ''));
  const rows = defs.map(d => {{
    const cell = __ooGet(oo, d[1]); const dec = d[2] == null ? 1 : d[2]; const suf = d[4] || '';
    let on = '--', off = '--', diff = '--', dc = '#999';
    if (cell) {{
      on = fmt(cell.on, dec, suf); off = fmt(cell.off, dec, suf);
      const dv = cell.diff; diff = (dv > 0 ? '+' : '') + Number(dv).toFixed(dec) + suf;
      const good = (d[3] == null) ? null : (d[3] ? dv > 0 : dv < 0);
      dc = (dv === 0 || good == null) ? '#777' : (good ? '#1a7a3a' : '#b3261e');
    }}
    return `<tr><td style="${{td}};text-align:left;color:#333">${{d[0]}}</td>` +
      `<td style="${{td}}">${{on}}</td><td style="${{td}};color:#888">${{off}}</td>` +
      `<td style="${{td}};color:${{dc}};font-weight:700">${{diff}}</td></tr>`;
  }}).join('');
  return `<div style="flex:1;min-width:200px"><table style="border-collapse:collapse;width:100%">` +
    `<thead><tr><th style="${{hh}};text-align:left">${{title}}</th><th style="${{hh}};text-align:right">On</th>` +
    `<th style="${{hh}};text-align:right">Off</th><th style="${{hh}};text-align:right">Diff</th></tr></thead><tbody>${{rows}}</tbody></table></div>`;
}}
function renderPlayerTable() {{
  const D = __luData();
  const tg = ((D || {{}}).team_totals || {{}}).n_games || 0;
  const avail = tg * 40;  // available minutes per roster spot
  const mpct = (p) => avail ? (Number(p.min) || 0) / avail * 100 : 0;  // %Min
  const rows = ((D || {{}}).players || []).slice().filter(p => p.onoff_adj)
    .sort((a, b) => mpct(b) - mpct(a));
  const host = document.getElementById('lu-player-table');
  if (!rows.length) {{
    host.innerHTML = `<div style="color:#777;text-align:center;padding:26px;font-size:0.85rem">On/off splits are computed from the logged games (Full Season only) — switch the split back to <b>Full Season</b> to see player on-court impact.</div>`;
    return;
  }}
  const n = luPlayerCount === 'all' ? rows.length : Math.min(parseInt(luPlayerCount, 10), rows.length);
  const opts = ['6','7','8','9','10','11','12','all'].map(v =>
    `<option value="${{v}}" ${{luPlayerCount === v ? 'selected' : ''}}>${{v === 'all' ? 'All Players' : 'Top ' + v}}</option>`).join('');
  const sel = `<select onchange="luSetPlayerCount(this.value)" style="background:#2a2a40;border:1px solid #ffd700;color:#ffd700;font-weight:700;padding:5px 12px;border-radius:6px;cursor:pointer;font-size:0.85rem">${{opts}}</select>`;
  let html = `<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin:0 0 8px">` +
    `<div>${{sel}} <span style="color:#888;font-size:0.72rem">ranked by % of minutes</span></div>` +
    `<div style="color:#777;font-size:0.7rem;max-width:580px;text-align:right">Modeled on CBB Analytics. Most stats use <b>all logged Hudl games</b>; Steal%, Block% &amp; Hakeem% show <b>--</b> until every game's defense is logged. Diff = on minus off; green = team better with player on.</div></div>`;
  for (const p of rows.slice(0, n)) {{
    const oo = p.onoff_adj;
    const sub = `${{mpct(p).toFixed(0)}}% min · ${{oo.games || 0}} games · ${{oo.off_poss_on || 0}} off poss${{oo.def_complete ? (' / ' + (oo.def_poss_on || 0) + ' def poss') : ''}}`;
    html += `<div style="background:#fff;border:1px solid #ccc;border-radius:8px;padding:11px 14px;margin-bottom:13px">` +
      `<div style="font-size:1.08rem;font-weight:700;color:#1a1a2e;border-bottom:2px solid #ffd700;padding-bottom:3px;margin-bottom:8px">${{p.name}} <span style="color:#888;font-size:0.72rem;font-weight:400">${{sub}}</span></div>` +
      `<div style="display:flex;gap:14px;flex-wrap:wrap">${{__ooTbl('Core Stats', OO_CORE, oo)}}${{__ooTbl('Box Stats', OO_BOX, oo)}}${{__ooTbl('Offense', OO_OFF, oo)}}${{__ooTbl('Defense', OO_DEF, oo)}}</div></div>`;
  }}
  host.innerHTML = html;
}}

function renderLineups(teamName, keepView) {{
  if (activeSeason === '2627' && PBP_LU[teamName]) {{
    // Play-by-play lineups (every team); Moorpark's own tracker lineups below them.
    const sec2 = (txt) => `<h3 style="color:#ffd700;font-size:1.05rem;margin:22px 0 8px;border-bottom:2px solid #ffd700;padding-bottom:3px">${{txt}}</h3>`;
    document.getElementById('lineups-content').innerHTML = `
      <div style="background:#1a1a2e;border-radius:8px;padding:16px 20px;margin-bottom:8px;text-align:center">
        <h2 style="color:#ffd700;font-size:1.6rem;margin:4px 0">${{teamName}} — Lineups</h2></div>` +
      sec2('Play-by-Play — Opponent-Adjusted') + '<div id="lu-pbp"></div>' +
      (teamName === 'Moorpark' ? sec2('Game Tracker — Opponent-Adjusted') + '<div id="lu-tracker"></div>' : '');
    document.getElementById('team-detail-view').style.display = 'none';
    document.getElementById('lineups-view').style.display = 'block';
    renderPbpLineups(teamName);
    if (teamName === 'Moorpark') renderTrackerLineups();
    if (!keepView) window.scrollTo(0, 0);
    return;
  }}
  const FULL = (typeof MOORPARK_LINEUPS !== 'undefined' && activeSeason === '2526') ? MOORPARK_LINEUPS : null;
  const sec = (txt) => `<h3 style="color:#ffd700;font-size:1.05rem;margin:22px 0 8px;border-bottom:2px solid #ffd700;padding-bottom:3px">${{txt}}</h3>`;
  const trackerSec = sec('Game Tracker — Opponent-Adjusted') + '<div id="lu-tracker"></div>';
  if (!FULL || FULL.team !== teamName) {{
    if (teamName !== 'Moorpark') {{ closeLineups(); return; }}
    // No Synergy export for this season: the panel is the tracker's lineups alone.
    document.getElementById('lineups-content').innerHTML = `
      <div style="background:#1a1a2e;border-radius:8px;padding:16px 20px;margin-bottom:8px;text-align:center">
        <h2 style="color:#ffd700;font-size:1.6rem;margin:4px 0">${{teamName}} — Lineups</h2></div>` + trackerSec;
    document.getElementById('team-detail-view').style.display = 'none';
    document.getElementById('lineups-view').style.display = 'block';
    renderTrackerLineups();
    if (!keepView) window.scrollTo(0, 0);
    return;
  }}
  const sizeBtn = (k) => `<button id="lu-size-${{k}}" onclick="luSetSize('${{k}}')" style="background:${{k === '5' ? '#ffd700' : '#2a2a40'}};border:1px solid #ffd700;color:${{k === '5' ? '#1a1a2e' : '#ffd700'}};font-weight:${{k === '5' ? '700' : '600'}};padding:5px 16px;border-radius:5px;cursor:pointer;font-size:0.85rem">${{k}}-Man</button>`;
  const posBtn = (k, lab) => `<button id="lu-pos-${{k}}" onclick="luSetPos('${{k}}')" style="background:#2a2a40;border:1px solid #4fc3f7;color:#1a5dab;font-weight:600;padding:5px 14px;border-radius:5px;cursor:pointer;font-size:0.85rem">${{lab}}</button>`;
  const subs = FULL.subsets || null;
  const subSel = subs ? (`<select onchange="luSetSubset(this.value)" style="background:#2a2a40;border:1px solid #ffd700;color:#ffd700;font-weight:700;padding:6px 12px;border-radius:6px;cursor:pointer;font-size:0.9rem">` +
    LU_SUBSETS.map(s => {{ const sd = subs[s[0]]; const ng = sd ? (sd.team_totals.n_games || 0) : 0;
      return `<option value="${{s[0]}}" ${{luSubset === s[0] ? 'selected' : ''}} ${{sd ? '' : 'disabled'}}>${{s[1]}}${{sd ? ` (${{ng}}g)` : ' (0g)'}}</option>`; }}).join('') + `</select>`) : '';
  const D = subs ? __luData() : FULL;
  if (!D) {{
    document.getElementById('lineups-content').innerHTML = `
      <div style="background:#1a1a2e;border-radius:8px;padding:16px 20px;margin-bottom:8px;text-align:center">
        <h2 style="color:#ffd700;font-size:1.6rem;margin:4px 0">${{teamName}} — Lineups &amp; On/Off</h2>
        <div style="color:#ccc;font-size:0.9rem;margin-top:10px">Split: ${{subSel}}</div>
      </div>
      <div style="color:#999;text-align:center;padding:44px 0;font-size:0.95rem">No games logged for this split yet.</div>`;
    document.getElementById('team-detail-view').style.display = 'none';
    document.getElementById('lineups-view').style.display = 'block';
    if (!keepView) window.scrollTo(0, 0);
    return;
  }}
  const tt = D.team_totals;

  document.getElementById('lineups-content').innerHTML = `
    <div style="background:#1a1a2e;border-radius:8px;padding:16px 20px;margin-bottom:8px;text-align:center">
      <h2 style="color:#ffd700;font-size:1.6rem;margin:4px 0">${{teamName}} — Lineups &amp; On/Off</h2>
      <div style="color:#aeb9c6;font-size:0.9rem">On-court net ${{__luSign(tt.net100)}}/100 &nbsp;·&nbsp; ${{tt.lineups_tracked}} units &nbsp;·&nbsp; ${{tt.n_games || 0}} game${{tt.n_games === 1 ? '' : 's'}}${{(luNoGarbage && __luHasNG()) ? ' &nbsp;·&nbsp; <span style="color:#ffd700">garbage removed</span>' : ''}}</div>
      ${{subSel ? `<div style="margin-top:10px">Split: ${{subSel}}</div>` : ''}}
    </div>
    <div style="color:#999;font-size:0.76rem;margin:0 0 10px;text-align:center;max-width:900px;margin-left:auto;margin-right:auto">
      Minutes ${{tt.min_reconciled ? 'are <b>reconciled to official CCCAA</b> box-score totals (Hudl over-counts).' : 'are raw Hudl.'}}
      ${{D.opp_adjusted ? '<b>Adj</b> columns are <b>opponent-adjusted</b> (KenPom-style: each stint weighted by the opponent\\'s season strength; Adj Net = raw Net + opponent Net). <b>Opp Net</b> = avg strength of opponents that unit faced.' : 'Ratings are <b>raw (not opponent-adjusted)</b>.'}}
      Small-minute rows are noisy, so weigh by Min. N-man combos are aggregated from the 5-man units. <b>Click any column header to sort.</b>
    </div>
    ${{sec('Player On-Court Impact')}}
    <div id="lu-player-table" style="background:#fff;border-radius:8px;border:1px solid #ccc;overflow-x:auto;padding:4px"></div>
    ${{sec('Lineup Combinations — Every Metric')}}
    <div style="display:flex;gap:8px;justify-content:center;margin:-2px 0 6px;flex-wrap:wrap">${{['2','3','4','5'].map(sizeBtn).join('')}}</div>
    <div style="display:flex;gap:8px;justify-content:center;margin:0 0 10px;flex-wrap:wrap">${{LU_POS.map(p => posBtn(p[0], p[1])).join('')}}</div>
    <div style="color:#999;font-size:0.72rem;text-align:center;margin-bottom:8px">N-man: lineup combos · Positional: P=guards on floor · Backcourt=guard trios · PG+C=guard+forward · Frontcourt=forward pairs · C=forwards on floor · click any header to sort</div>
    <div id="lu-player-filters" style="display:flex;gap:8px;justify-content:center;align-items:flex-start;margin:0 0 12px;flex-wrap:wrap"></div>
    <div id="lu-combo-table" style="background:#fff;border-radius:8px;border:1px solid #ccc;overflow-x:auto;padding:4px"></div>
    ${{trackerSec}}`;
  document.getElementById('team-detail-view').style.display = 'none';
  document.getElementById('lineups-view').style.display = 'block';
  if (!keepView) {{
    luSize = '5'; luPosMode = null; luSortKey = 'min'; luSortDir = 'desc'; luPKey = 'apm'; luPDir = 'desc';
    luOpenPanel = null;
  }}
  luTrimFilters();
  luRenderPlayerFilters();
  renderPlayerTable();
  renderComboTable();
  renderTrackerLineups();
  if (!keepView) window.scrollTo(0, 0);
}}

/* ═══ Player Profile ═══════════════════════════════════════════════════
   Opened by clicking any player name. Header + trending bar (last 5/10)
   + KenPom-style tier table (Season / Conference / Tier A / Tier B /
   A+B / Untiered) + game log. Tier and Conference lines are aggregated
   from per-game box data and run through the same formulas the season
   pipeline uses (Oliver ORtg/DRtg, usage, rates), so a tier line is
   methodologically identical to a season line. */
let playerReturnViewId = null;
let playerProfileCtx = null;
let playerTrendN = 5;
const __PP_VIEWS = ['individual-view', 'team-view', 'charts-view', 'universe-view',
  'team-detail-view', 'storylines-view', 'fanmatch-view', 'gameplan-view',
  'minmatrix-view', 'teamstats-view', 'lineups-view', 'keys-view', 'team-defense-view', 'team-basic-view',
  'team-basic-defense-view', 'team-adv-offense-view', 'team-adv-defense-view'];

function __ppEsc(s) {{
  return String(s || '').replace(/\\\\/g, '\\\\\\\\').replace(/'/g, "\\\\'").replace(/"/g, '&quot;');
}}

function playerLink(name, school, style, pos, noBadges) {{   // pos: the position marker, between the name and the badges; noBadges: box scores
  return '<a href="#" onclick="showPlayerProfile(\\'' + __ppEsc(name) + '\\',\\'' + __ppEsc(school) + '\\');return false" style="' + (style || 'color:inherit;text-decoration:none') + '">' + name + '</a>'
    + (pos ? '<span style="font-size:0.65rem;color:#888;margin-left:5px;vertical-align:middle">' + pos + '</span>' : '') + (noBadges ? '' : __bdgIcons(name, school));
}}

function showPlayerProfile(name, school) {{
  playerProfileCtx = {{ name: name, school: school }};
  const visible = __PP_VIEWS.find(id => {{
    const el = document.getElementById(id);
    return el && el.style.display !== 'none';
  }});
  if (visible) playerReturnViewId = visible;
  closeBoxScore();
  ensureRosters(activeSeason, () => ensureBoxes(activeSeason, () => renderPlayerProfile()));
}}

function closePlayerProfile() {{
  document.getElementById('player-view').style.display = 'none';
  const back = playerReturnViewId || 'individual-view';
  const el = document.getElementById(back);
  if (el) el.style.display = 'block';
  // One player, one season: the season toggle returns with the main views
  document.getElementById('season-toggle').style.display =
    (back === 'individual-view' || back === 'team-view') ? 'flex' : 'none';
}}

function ppSetTrend(n) {{
  playerTrendN = n;
  renderPlayerProfile();
}}

/* ── aggregate engine: sum box totals over a game subset ── */
function __ppSum(rows) {{
  const out = {{ MIN: 0, FGM: 0, FGA: 0, TPM: 0, TPA: 0, FTM: 0, FTA: 0,
                 OREB: 0, DREB: 0, AST: 0, STL: 0, BLK: 0, TO: 0, PF: 0, PTS: 0 }};
  for (const r of rows) {{
    out.MIN += r.min || 0; out.FGM += r.fgm || 0; out.FGA += r.fga || 0;
    out.TPM += r.tpm || 0; out.TPA += r.tpa || 0; out.FTM += r.ftm || 0;
    out.FTA += r.fta || 0; out.OREB += r.or || 0; out.DREB += r.dr || 0;
    out.AST += r.ast || 0; out.STL += r.stl || 0; out.BLK += r.blk || 0;
    out.TO += r.to || 0; out.PF += r.pf || 0; out.PTS += r.pts || 0;
  }}
  return out;
}}

/* Oliver total possessions / ORtg / DRtg — faithful ports of
   update_advanced_analytics.py so subset lines match pipeline methodology. */
function __ppTotPoss(P, T, O) {{
  if (T.FGM === 0) return 0;
  const ftPct = P.FTA > 0 ? P.FTM / P.FTA : 0;
  const teamFtPct = T.FTA > 0 ? T.FTM / T.FTA : 0;
  const minFrac = P.MIN / (T.MIN / 5);
  const qastD2 = T.FGM * minFrac - P.FGM;
  const qast = Math.max(0, Math.min(1,
    minFrac * 1.14 * (T.AST - P.AST) / T.FGM +
    (qastD2 > 0 ? ((T.AST * minFrac - P.AST) / qastD2) * (1 - minFrac) : 0)));
  const fgEff = P.FGA > 0 ? (P.PTS - P.FTM) / (2 * P.FGA) : 0;
  const fgPart = P.FGM * (1 - 0.5 * fgEff * qast);
  const astDen = 2 * (T.FGA - P.FGA);
  const astPart = astDen > 0 ? 0.5 * (((T.PTS - T.FTM) - (P.PTS - P.FTM)) / astDen) * P.AST : 0;
  const ftPart = P.FTA > 0 ? (1 - Math.pow(1 - ftPct, 2)) * 0.475 * P.FTA : 0;
  const orbDen = T.OREB + O.DREB;
  const teamOrbPct = orbDen > 0 ? T.OREB / orbDen : 0;
  const teamScPoss = T.FGM + (1 - Math.pow(1 - teamFtPct, 2)) * T.FTA * 0.475;
  if (teamScPoss <= 0) return 0;
  const playDen = T.FGA + T.FTA * 0.475 + T.TO;
  const teamPlayPct = playDen > 0 ? teamScPoss / playDen : 0;
  const wNum = (1 - teamOrbPct) * teamPlayPct;
  const wDen = wNum + teamOrbPct * (1 - teamPlayPct);
  const orbWt = wDen > 0 ? wNum / wDen : 0;
  const orbPart = P.OREB * orbWt * teamPlayPct;
  const scFactor = 1 - (T.OREB / teamScPoss) * orbWt * teamPlayPct;
  const scPoss = (fgPart + astPart + ftPart) * scFactor + orbPart;
  const fgx = (P.FGA - P.FGM) * (1 - 1.07 * teamOrbPct);
  const ftx = P.FTA > 0 ? Math.pow(1 - ftPct, 2) * 0.475 * P.FTA : 0;
  return scPoss + fgx + ftx + P.TO;
}}

function __ppOrtg(P, T, O) {{
  if (T.MIN <= 0 || P.MIN <= 0 || (P.FGA === 0 && P.FTA === 0) || T.FGM === 0) return null;
  const ftPct = P.FTA > 0 ? P.FTM / P.FTA : 0;
  const teamFtPct = T.FTA > 0 ? T.FTM / T.FTA : 0;
  const minFrac = P.MIN / (T.MIN / 5);
  const qastD2 = T.FGM * minFrac - P.FGM;
  const qast = Math.max(0, Math.min(1,
    minFrac * 1.14 * (T.AST - P.AST) / T.FGM +
    (qastD2 > 0 ? ((T.AST * minFrac - P.AST) / qastD2) * (1 - minFrac) : 0)));
  const fgEff = P.FGA > 0 ? (P.PTS - P.FTM) / (2 * P.FGA) : 0;
  const fgPart = P.FGM * (1 - 0.5 * fgEff * qast);
  const astDen = 2 * (T.FGA - P.FGA);
  const astShare = astDen > 0 ? ((T.PTS - T.FTM) - (P.PTS - P.FTM)) / astDen : 0;
  const astPart = 0.5 * astShare * P.AST;
  const ftPart = P.FTA > 0 ? (1 - Math.pow(1 - ftPct, 2)) * 0.475 * P.FTA : 0;
  const orbDen = T.OREB + O.DREB;
  const teamOrbPct = orbDen > 0 ? T.OREB / orbDen : 0;
  const teamScPoss = T.FGM + (1 - Math.pow(1 - teamFtPct, 2)) * T.FTA * 0.475;
  if (teamScPoss <= 0) return null;
  const playDen = T.FGA + T.FTA * 0.475 + T.TO;
  const teamPlayPct = playDen > 0 ? teamScPoss / playDen : 0;
  const wNum = (1 - teamOrbPct) * teamPlayPct;
  const wDen = wNum + teamOrbPct * (1 - teamPlayPct);
  const orbWt = wDen > 0 ? wNum / wDen : 0;
  const orbPart = P.OREB * orbWt * teamPlayPct;
  const scFactor = 1 - (T.OREB / teamScPoss) * orbWt * teamPlayPct;
  const scPoss = (fgPart + astPart + ftPart) * scFactor + orbPart;
  const fgx = (P.FGA - P.FGM) * (1 - 1.07 * teamOrbPct);
  const ftx = P.FTA > 0 ? Math.pow(1 - ftPct, 2) * 0.475 * P.FTA : 0;
  const totPoss = scPoss + fgx + ftx + P.TO;
  if (totPoss <= 0) return null;
  const pprodFg = P.FGA > 0 ? 2 * (P.FGM + 0.5 * P.TPM) * (1 - 0.5 * fgEff * qast) : 0;
  const teamNonFg = T.FGM - P.FGM;
  const pprodAstFactor = teamNonFg > 0 ? (teamNonFg + 0.5 * (T.TPM - P.TPM)) / teamNonFg : 1;
  const pprodAst = 2 * pprodAstFactor * 0.5 * astShare * P.AST;
  const pprodOrbDen = T.FGM + (1 - Math.pow(1 - teamFtPct, 2)) * 0.475 * T.FTA;
  const pprodOrb = pprodOrbDen > 0 ? P.OREB * orbWt * teamPlayPct * (T.PTS / pprodOrbDen) : 0;
  const pprod = (pprodFg + pprodAst + P.FTM) * scFactor + pprodOrb;
  return Math.round(1000 * pprod / totPoss) / 10;
}}

function __ppDrtg(P, T, O) {{
  if (T.MIN <= 0 || P.MIN <= 0 || O.FGA === 0) return null;
  const teamPoss = T.FGA + 0.475 * T.FTA - T.OREB + T.TO;
  if (teamPoss <= 0) return null;
  const teamMin5 = T.MIN / 5;
  const oppFtPct = O.FTA > 0 ? O.FTM / O.FTA : 0;
  const dfgPct = O.FGM / O.FGA;
  const dorDen = O.OREB + T.DREB;
  const dorPct = dorDen > 0 ? O.OREB / dorDen : 0;
  const fmwtDen = dfgPct * (1 - dorPct) + (1 - dfgPct) * dorPct;
  const fmwt = fmwtDen > 0 ? dfgPct * (1 - dorPct) / fmwtDen : 0;
  const stops1 = P.STL + P.BLK * fmwt * (1 - 1.07 * dorPct) + P.DREB * (1 - fmwt);
  const rateMiss = ((O.FGA - O.FGM - T.BLK) / (5 * teamMin5)) * fmwt * (1 - 1.07 * dorPct);
  const rateTo = (O.TO - T.STL) / (5 * teamMin5);
  const stops2 = (rateMiss + rateTo) * P.MIN +
    (T.PF > 0 && O.FTA > 0 ? (P.PF / T.PF) * 0.475 * O.FTA * Math.pow(1 - oppFtPct, 2) : 0);
  const stopPct = (stops1 + stops2) * 5 * teamMin5 / (teamPoss * P.MIN);
  const teamDrtg = 100 * O.PTS / teamPoss;
  const oppScPoss = O.FGM + (1 - Math.pow(1 - oppFtPct, 2)) * O.FTA * 0.475;
  const dPtsPerSc = oppScPoss > 0 ? O.PTS / oppScPoss : 0;
  return Math.round(10 * (teamDrtg + 0.2 * (100 * dPtsPerSc * (1 - stopPct) - teamDrtg))) / 10;
}}

function __ppAdvLine(P, T, O, teamGames) {{
  const r = {{}};
  const minFrac100 = T.MIN > 0 && P.MIN > 0 ? P.MIN / (T.MIN / 5) / 100 : 0;
  const teamPoss = T.FGA + 0.475 * T.FTA - T.OREB + T.TO;
  r.gp = null; // filled by caller
  r.min_pct = teamGames > 0 ? Math.round(1000 * P.MIN / (40 * teamGames)) / 10 : null;
  r.ind_ortg = __ppOrtg(P, T, O);
  r.usage_pct = (minFrac100 > 0 && teamPoss > 0) ? Math.round(10 * __ppTotPoss(P, T, O) / (minFrac100 * teamPoss)) / 10 : null;
  r.shot_pct = (minFrac100 > 0 && T.FGA > 0) ? Math.round(10 * P.FGA / (minFrac100 * T.FGA)) / 10 : null;
  r.efg_pct = P.FGA > 0 ? Math.round(1000 * (P.FGM + 0.5 * P.TPM) / P.FGA) / 10 : null;
  const tsDen = 2 * (P.FGA + 0.475 * P.FTA);
  r.ts_pct = tsDen > 0 ? Math.round(1000 * P.PTS / tsDen) / 10 : null;
  r.oreb_pct = (minFrac100 > 0 && (T.OREB + O.DREB) > 0) ? Math.round(10 * P.OREB / (minFrac100 * (T.OREB + O.DREB))) / 10 : null;
  r.dreb_pct = (minFrac100 > 0 && (T.DREB + O.OREB) > 0) ? Math.round(10 * P.DREB / (minFrac100 * (T.DREB + O.OREB))) / 10 : null;
  const arDen = (P.MIN / ((T.MIN || 1) / 5)) * T.FGM - P.FGM;
  r.ast_rate = (T.MIN > 0 && P.MIN > 0 && arDen > 0) ? Math.round(1000 * P.AST / arDen) / 10 : null;
  const tovDen = (P.FGA - P.OREB) + P.TO + 0.475 * P.FTA;
  r.tov_pct = tovDen > 0 ? Math.round(1000 * P.TO / tovDen) / 10 : null;
  r.blk_pct = (minFrac100 > 0 && (O.FGA - O.TPA) > 0) ? Math.round(10 * P.BLK / (minFrac100 * (O.FGA - O.TPA))) / 10 : null;
  r.stl_pct = (minFrac100 > 0 && teamPoss > 0) ? Math.round(10 * P.STL / (minFrac100 * teamPoss)) / 10 : null;
  r.fc_per_40 = P.MIN > 0 ? Math.round(10 * P.PF * 40 / P.MIN) / 10 : null;
  r.fd_per_40 = (T.MIN > 0 && P.MIN > 0) ? Math.round(10 * (P.FTA / 1.8 + Math.max(0, O.PF * 0.837 - T.FTA / 1.8) * (P.MIN / (T.MIN / 5))) * 40 / P.MIN) / 10 : null;
  r.ft_rate = P.FGA > 0 ? Math.round(1000 * P.FTA / P.FGA) / 10 : null;
  r.ftm = P.FTM; r.fta = P.FTA; r.ftp = P.FTA > 0 ? Math.round(1000 * P.FTM / P.FTA) / 10 : null;
  r.twom = P.FGM - P.TPM; r.twoa = P.FGA - P.TPA;
  r.twop = r.twoa > 0 ? Math.round(1000 * r.twom / r.twoa) / 10 : null;
  r.tpm = P.TPM; r.tpa = P.TPA;
  r.tpp = P.TPA > 0 ? Math.round(1000 * P.TPM / P.TPA) / 10 : null;
  return r;
}}

/* ── collect the player's games with tier + full game context ── */
function __ppGames(name, school) {{
  const t = activeFullTeamData().find(d => d.team === school);
  if (!t) return [];
  const boxes = GAME_BOXES[activeSeason] || {{}};
  const netRtgRanks = {{}};
  activeTeamData.filter(d => d.ortg > 0).sort((a, b) => b.net_rtg - a.net_rtg)
    .forEach((d, i) => {{ netRtgRanks[d.team] = i + 1; }});
  const games = [];
  (t.game_ratings || []).forEach(gr => {{
    if (gr.result !== 'W' && gr.result !== 'L') return;
    const opp = gr.canonical_opponent || gr.opponent || '';
    const g = boxes[__boxKey(gr.date, school, opp)];
    if (!g) return;
    const tKey = Object.keys(g.t).find(k => __boxNorm(k) === __boxNorm(school));
    const oKey = Object.keys(g.t).find(k => __boxNorm(k) !== __boxNorm(school));
    if (!tKey || !oKey) return;
    const me = g.t[tKey].find(r => r.n === name);
    if (!me) return;
    // Tier: same rule as the schedule table
    let tier = '';
    const oppRank = netRtgRanks[opp];
    if (typeof oppRank === 'number') {{
      const adj = gr.location === 'Away' ? oppRank * 50 / 90
                : gr.location === 'Home' ? oppRank * 50 / 20 : oppRank;
      tier = adj <= 15 ? 'A' : adj <= 30 ? 'B' : '';
    }}
    games.push({{ gr, opp, oppRank: oppRank || '', tier, me,
                  team: g.t[tKey], oppRows: g.t[oKey] }});
  }});
  return games;
}}

function __ppLine(label, subset) {{
  if (!subset.length) return null;
  const P = __ppSum(subset.map(g => g.me));
  const T = __ppSum([].concat(...subset.map(g => g.team)));
  const O = __ppSum([].concat(...subset.map(g => g.oppRows)));
  const line = __ppAdvLine(P, T, O, subset.length);
  line.label = label;
  line.gp = subset.filter(g => (g.me.min || 0) > 0 || g.me.fga > 0 || g.me.pts > 0).length;
  line.P = P;
  return line;
}}

const PP_TIER_BADGE = {{
  A: '<span style="background:#c8960c;color:#fff;padding:1px 6px;border-radius:3px;font-size:0.7rem;font-weight:700">A</span>',
  B: '<span style="background:#546e7a;color:#fff;padding:1px 6px;border-radius:3px;font-size:0.7rem;font-weight:700">B</span>',
}};

function __ppF(v, d) {{
  return v == null || Number.isNaN(v) ? '—' : Number(v).toFixed(d == null ? 1 : d);
}}

function __ppAdvRow(line, extraCls) {{
  return '<tr class="' + (extraCls || '') + '"><td class="pp-l">' + line.label + '</td>'
    + '<td>' + line.gp + '</td><td>' + __ppF(line.min_pct) + '</td>'
    + '<td><b>' + __ppF(line.ind_ortg) + '</b></td><td>' + __ppF(line.usage_pct) + '</td><td>' + __ppF(line.shot_pct) + '</td>'
    + '<td>' + __ppF(line.efg_pct) + '</td><td>' + __ppF(line.ts_pct) + '</td>'
    + '<td>' + __ppF(line.oreb_pct) + '</td><td>' + __ppF(line.dreb_pct) + '</td>'
    + '<td>' + __ppF(line.ast_rate) + '</td><td>' + __ppF(line.tov_pct) + '</td>'
    + '<td>' + __ppF(line.blk_pct) + '</td><td>' + __ppF(line.stl_pct) + '</td>'
    + '<td>' + __ppF(line.fc_per_40) + '</td><td>' + __ppF(line.fd_per_40) + '</td><td>' + __ppF(line.ft_rate) + '</td>'
    + '<td>' + line.ftm + '-' + line.fta + '</td><td>' + __ppF(line.ftp) + '</td>'
    + '<td>' + line.twom + '-' + line.twoa + '</td><td>' + __ppF(line.twop) + '</td>'
    + '<td>' + line.tpm + '-' + line.tpa + '</td><td>' + __ppF(line.tpp) + '</td></tr>';
}}

function __ppBasicRow(line, ppgDen) {{
  const g = Math.max(line.gp, 1);
  const P = line.P;
  return '<tr><td class="pp-l">' + line.label + '</td>'
    + '<td>' + line.gp + '</td>'
    + '<td><b>' + __ppF(P.PTS / g) + '</b></td><td>' + __ppF((P.OREB + P.DREB) / g) + '</td>'
    + '<td>' + __ppF(P.AST / g) + '</td><td>' + __ppF(P.STL / g) + '</td>'
    + '<td>' + __ppF(P.BLK / g) + '</td><td>' + __ppF(P.TO / g) + '</td>'
    + '<td>' + P.FGM + '-' + P.FGA + '</td><td>' + (P.FGA > 0 ? __ppF(100 * P.FGM / P.FGA) : '—') + '</td>'
    + '<td>' + line.twom + '-' + line.twoa + '</td><td>' + __ppF(line.twop) + '</td>'
    + '<td>' + line.tpm + '-' + line.tpa + '</td><td>' + __ppF(line.tpp) + '</td>'
    + '<td>' + __ppF(line.efg_pct) + '</td>'
    + '<td>' + line.ftm + '-' + line.fta + '</td><td>' + __ppF(line.ftp) + '</td>'
    + '<td>' + __ppF(line.ts_pct) + '</td></tr>';
}}

const PP_CHART_STATS = [
  ['ortg', 'Offensive Rating'], ['usg', 'Usage'], ['efg', 'Effective FG %'],
  ['top', 'Turnover Rate'], ['orp', 'Offensive Rebounding %'], ['drp', 'Defensive Rebounding %'],
  ['p3', '3-Pt %'], ['pts', 'Points'], ['ast', 'Assists'], ['or', 'Off. Rebounds'],
  ['dr', 'Def. Rebounds'], ['stl', 'Steals'], ['blk', 'Blocks'], ['to', 'Turnovers'],
  ['min', 'Minutes'], ['bpm', 'Game BPM'],
];
let ppChartSeries = [];

function ppDrawChart() {{
  const sel = document.getElementById('pp-cstat');
  const box = document.getElementById('pp-chartbox');
  if (!sel || !box || !ppChartSeries.length) return;
  const key = sel.value;
  const pts = ppChartSeries.map((g, i) => ({{ i: i, v: g[key], res: g.res, d: g.d, opp: g.opp }}));
  const valid = pts.filter(p => p.v != null);
  if (!valid.length) {{ box.innerHTML = '<i style="color:#888">no data for this stat</i>'; return; }}
  const chartCard = box.closest('.pp-card');
  const statsCard = Array.from(document.querySelectorAll('#player-content .pp-card')).find(c => c.querySelector('.pp-sub') && c.querySelector('.pp-sub').textContent.includes('Season'));
  if (chartCard && statsCard) {{
    const w = statsCard.offsetWidth;
    chartCard.style.maxWidth = w + 'px';
    chartCard.style.width = w + 'px';
  }}
  const W = 940, H = 440, L = 44, R = 14, T = 14, B = 26;
  const mov = [], five = [], run = [];
  pts.forEach(p => {{
    if (p.v != null) run.push(p.v);
    mov.push(run.length ? run.reduce((a, b) => a + b, 0) / run.length : null);
    const tail = run.slice(-5);
    five.push(tail.length ? tail.reduce((a, b) => a + b, 0) / tail.length : null);
  }});
  const all = valid.map(p => p.v).concat(mov.filter(v => v != null), five.filter(v => v != null));
  let lo = Math.min.apply(null, all), hi = Math.max.apply(null, all);
  if (hi - lo < 2) {{ hi += 1; lo -= 1; }}
  const pad = (hi - lo) * 0.08; lo -= pad; hi += pad;
  const X = i => L + i * (W - L - R) / Math.max(ppChartSeries.length - 1, 1);
  const Y = v => T + (hi - v) * (H - T - B) / (hi - lo);
  let svg = '<svg viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="xMidYMid meet" style="width:100%;display:block">';
  for (let k = 0; k <= 4; k++) {{
    const v = lo + k * (hi - lo) / 4;
    svg += '<line x1="' + L + '" y1="' + Y(v).toFixed(1) + '" x2="' + (W - R) + '" y2="' + Y(v).toFixed(1) + '" stroke="#eee"/>'
        + '<text x="' + (L - 4) + '" y="' + (Y(v) + 3).toFixed(1) + '" font-size="9" fill="#888" text-anchor="end">' + v.toFixed(1) + '</text>';
  }}
  const line = (arr, color, dash) => {{
    const seg = arr.map((v, i) => v == null ? null : X(i).toFixed(1) + ',' + Y(v).toFixed(1)).filter(Boolean).join(' ');
    return '<polyline points="' + seg + '" fill="none" stroke="' + color + '" stroke-width="2"' + (dash ? ' stroke-dasharray="6 4"' : '') + '/>';
  }};
  svg += line(mov, '#1a3e8f', false) + line(five, '#c8960c', true);
  // invisible hover dots on both average lines: every game has a tooltip
  const hover = (arr, label) => {{
    let out = '';
    arr.forEach((v, i) => {{
      if (v == null) return;
      out += '<circle cx="' + X(i).toFixed(1) + '" cy="' + Y(v).toFixed(1) + '" r="11" fill="transparent" style="cursor:help"><title>'
           + ppChartSeries[i].d + ' vs ' + ppChartSeries[i].opp + ' — ' + label + ': ' + v.toFixed(1) + '</title></circle>';
    }});
    return out;
  }};
  pts.forEach(p => {{
    if (p.v == null) return;
    svg += '<circle cx="' + X(p.i).toFixed(1) + '" cy="' + Y(p.v).toFixed(1) + '" r="6" fill="' + (p.res === 'W' ? '#2e7d32' : '#c62828') + '" opacity="0.85"><title>' + p.d + ' vs ' + p.opp + ': ' + p.v + '</title></circle>';
  }});
  svg += hover(mov, 'season avg') + hover(five, '5-game avg');
  box.innerHTML = svg + '</svg>';
}}

function ppFilterLog(value) {{
  const want = value.split(' ').filter(Boolean);
  document.querySelectorAll('#pp-log tr').forEach(r => {{
    const fl = (r.dataset.f || '').split(' ');
    r.style.display = !want.length || want.some(w => fl.includes(w)) ? '' : 'none';
  }});
}}

// The player page's box-score rate stats (boxRate): each with his statewide rank among the players who qualify for
// it on Individual Stats -> Advanced (the same minimums).
function __ppBoxRates(p) {{
  if (!p) return '';
  const pool = activeFullPlayerData();
  const items = [['rts', 'rTS%', 1, true], ['tsadd', 'TSAdd/100', 1, true], ['tp_rts', '3P rTS%', 1, true], ['tpr', '3PR', 1, false, '%'],
                 ['shots100', 'SHOTS/100', 1], ['stl100', 'STL/100', 1], ['blk100', 'BLK/100', 1]];
  const cells = items.map(([k, lab, d, signed, unit]) => {{
    const v = boxRate(p, k);
    if (v == null) return '';
    const q = pool.filter(x => advCatQualifies(x, k) && boxRate(x, k) != null).map(x => boxRate(x, k)).sort((a, b) => b - a);
    const rk = advCatQualifies(p, k) ? q.findIndex(x => x <= v) + 1 : 0;
    const txt = (signed && v > 0 ? '+' : '') + v.toFixed(d) + (unit || '');
    const col = signed ? (v > 0 ? '#15803d' : v < 0 ? '#b91c1c' : '#1a1f2e') : '#1a1f2e';
    const desc = (ADV_CATS.find(c => c.key === k) || {{}}).desc || '';
    return '<div style="min-width:96px;text-align:center;padding:6px 8px" title="' + __ppEsc(desc) + '"><div style="font-size:0.7rem;color:#6b7280;font-weight:700;letter-spacing:.03em">' + lab
      + '</div><div style="font-size:1.25rem;font-weight:800;color:' + col + '">' + txt + '</div><div style="font-size:0.7rem;color:#6b7280">'
      + (rk ? '#' + rk + ' of ' + q.length : 'not qualified') + '</div></div>';
  }}).filter(Boolean).join('');
  return cells ? '<div class="pp-card"><div class="pp-sub">Shooting &amp; Defense Rates <small>(vs the league · ranks among qualified players)</small></div><div style="display:flex;flex-wrap:wrap;justify-content:center;gap:4px">' + cells + '</div></div>' : '';
}}

function renderPlayerProfile() {{
  const {{ name, school }} = playerProfileCtx || {{}};
  if (!name) return;
  const roster = (TEAM_ROSTERS[activeSeason] || {{}})[school];
  const rRow = roster ? (roster.players || []).find(p => p.name === name) : null;
  const dRow = activeFullPlayerData().find(p => p.name === name && p.school === school);
  const t = activeFullTeamData().find(d => d.team === school);
  if (!rRow || !t) {{ alert('No data for ' + name + ' (' + school + ').'); return; }}
  const advOk = roster.adv === 1;
  const games = __ppGames(name, school);

  // ── splits
  const lines = [];
  const seasonLine = __ppLine('Season', games);
  const MONTH_NAMES = {{ '11': 'November', '12': 'December', '1': 'January', '2': 'February', '3': 'March' }};
  const monthLines = ['11', '12', '1', '2', '3']
    .map(m => __ppLine(MONTH_NAMES[m], games.filter(g => (g.gr.date || '').split('/')[0] === m)));
  const lineDefs = [
    {{ band: 'Season & Competition' }},
    seasonLine,
    __ppLine('Conference', games.filter(g => g.gr.is_conference)),
    __ppLine('vs Tier A', games.filter(g => g.tier === 'A')),
    __ppLine('vs Tier B', games.filter(g => g.tier === 'B')),
    __ppLine('vs Tier A+B', games.filter(g => g.tier === 'A' || g.tier === 'B')),
    __ppLine('Untiered', games.filter(g => !g.tier)),
    {{ band: 'Situation' }},
    __ppLine('Home', games.filter(g => g.gr.location === 'Home')),
    __ppLine('Away', games.filter(g => g.gr.location === 'Away')),
    __ppLine('Neutral', games.filter(g => g.gr.location !== 'Home' && g.gr.location !== 'Away')),
    __ppLine('In Wins', games.filter(g => g.gr.result === 'W')),
    __ppLine('In Losses', games.filter(g => g.gr.result === 'L')),
    {{ band: 'By Month' }},
  ].concat(monthLines).concat([
    {{ band: 'Recent Form' }},
    __ppLine('Last 5', games.length >= 5 ? games.slice(-5) : []),     // none until 5 games
    __ppLine('Last 10', games.length >= 10 ? games.slice(-10) : []),  // none until 10 games
  ]);
  lineDefs.forEach(l => {{ if (l) lines.push(l); }});

  // ── trending (played games only, chronological)
  const played = games.filter(g => (g.me.min || 0) > 0 || g.me.pts > 0 || g.me.fga > 0);
  const lastN = played.slice(-playerTrendN);
  const trendLine = __ppLine('L' + playerTrendN, lastN);
  let trendHtml = '';
  if (seasonLine && trendLine && lastN.length >= 2) {{
    const chips = lastN.map(g =>
      '<div class="pp-chip ' + (g.gr.result === 'W' ? 'pp-w' : 'pp-lo') + '" title="' + g.gr.date + ' vs ' + __ppEsc(g.opp) + '">'
      + '<div class="pp-chip-pts">' + g.me.pts + '</div><div class="pp-chip-opp">' + g.opp.slice(0, 9) + '</div></div>').join('');
    const delta = (cur, base, label, dec) => {{
      if (cur == null || base == null) return '';
      const d = cur - base;
      const cls = d >= 0 ? 'pp-up' : 'pp-dn';
      return '<span class="pp-delta ' + cls + '">' + (d >= 0 ? '▲' : '▼') + ' ' + label + ' '
        + Number(cur).toFixed(dec == null ? 1 : dec) + ' <small>(' + (d >= 0 ? '+' : '') + d.toFixed(1) + ')</small></span>';
    }};
    const sg = Math.max(seasonLine.gp, 1), lg = Math.max(trendLine.gp, 1);
    let deltas = delta(trendLine.P.PTS / lg, seasonLine.P.PTS / sg, 'PPG');
    deltas += delta(trendLine.efg_pct, seasonLine.efg_pct, 'eFG%');
    if (advOk) {{
      deltas += delta(trendLine.ind_ortg, seasonLine.ind_ortg, 'ORtg');
      const bvals = lastN.map(g => g.me.bpm).filter(v => v != null);
      const sbvals = played.map(g => g.me.bpm).filter(v => v != null);
      if (bvals.length && sbvals.length) {{
        deltas += delta(bvals.reduce((a, b) => a + b, 0) / bvals.length,
                        sbvals.reduce((a, b) => a + b, 0) / sbvals.length, 'BPM');
      }}
    }}
    trendHtml = '<div class="pp-trend"><div class="pp-trend-head">FORM — LAST '
      + '<span class="pp-tn' + (playerTrendN === 5 ? ' on' : '') + '" onclick="ppSetTrend(5)">5</span> / '
      + '<span class="pp-tn' + (playerTrendN === 10 ? ' on' : '') + '" onclick="ppSetTrend(10)">10</span>'
      + ' GAMES <small>(vs season avg)</small></div>'
      + '<div class="pp-chips">' + chips + '</div><div class="pp-deltas">' + deltas + '</div></div>';
  }}

  // ── tier table
  let tierTable;
  if (advOk) {{
    tierTable = '<table class="pp-table"><thead><tr>'
      + '<th class="pp-l">Split</th><th>G</th><th>%Min</th><th>ORtg</th><th>%Poss</th><th>%Shots</th>'
      + '<th>eFG%</th><th>TS%</th><th>OR%</th><th>DR%</th><th>ARate</th><th>TORate</th>'
      + '<th>Blk%</th><th>Stl%</th><th>FC/40</th><th>FD/40</th><th>FTRate</th>'
      + '<th>FTM-A</th><th>Pct</th><th>2PM-A</th><th>Pct</th><th>3PM-A</th><th>Pct</th></tr></thead><tbody>'
      + lines.map(l => l.band ? '<tr class="pp-band"><td colspan="23">' + l.band + '</td></tr>' : __ppAdvRow(l, l.label === 'Season' ? 'pp-season' : '')).join('')
      + '</tbody></table>';
  }} else {{
    tierTable = '<table class="pp-table"><thead><tr>'
      + '<th class="pp-l">Split</th><th>G</th><th>PPG</th><th>RPG</th><th>APG</th><th>SPG</th><th>BPG</th><th>TO</th>'
      + '<th>FGM-A</th><th>FG%</th><th>2PM-A</th><th>2P%</th><th>3PM-A</th><th>3P%</th><th>eFG%</th>'
      + '<th>FTM-A</th><th>FT%</th><th>TS%</th></tr></thead><tbody>'
      + lines.map(l => l.band ? '<tr class="pp-band"><td colspan="18">' + l.band + '</td></tr>' : __ppBasicRow(l)).join('')
      + '</tbody></table>';
  }}

  // ── Torvik chart series
  const g3p = r => r.tpa ? Math.round(1000 * r.tpm / r.tpa) / 10 : null;
  ppChartSeries = played.map(g => ({{
    d: g.gr.date, opp: g.opp, res: g.gr.result,
    ortg: g.me.ortg, usg: g.me.usg, efg: g.me.efg, top: g.me.top,
    orp: g.me.orp, drp: g.me.drp, p3: g3p(g.me), pts: g.me.pts,
    ast: g.me.ast, or: g.me.or, dr: g.me.dr, stl: g.me.stl,
    blk: g.me.blk, to: g.me.to, min: g.me.min, bpm: g.me.bpm,
  }}));
  const chartOpts = PP_CHART_STATS.map(s => '<option value="' + s[0] + '">' + s[1] + '</option>').join('');

  // ── similar players (cross-season, precomputed at build)
  const SIM_SEASON_LABELS = {{ '2627': '2026-27', '2526': '2025-26', '2425': '2024-25', '2324': '2023-24', '2223': '2022-23', '2122': '2021-22', '1920': '2019-20', '1819': '2018-19', '1718': '2017-18', '1617': '2016-17' }};
  let simHtml = '';
  if (rRow.sim && rRow.sim.length) {{
    // Position-specific columns into the neighbor tuple (see attach_similar_players).
    const SIM_COLS = {{
      // 3P% -> index 28, 2P% -> index 27: ungated season % for display (see _emit).
      'PG':   [['ARate',17],['TO%',18],['%Poss',4],['Stl%',19],['TS%',8]],
      's-PG': [['%Poss',4],['%Shots',20],['TS%',8],['3P%',28],['ARate',17]],
      'CG':   [['%Poss',4],['ARate',17],['3P%',28],['TS%',8]],
      'WG':   [['2P%',27],['FTR',12],['FD/40',13],['TS%',8],['3P%',28]],
      'WF':   [['2P%',27],['FTR',12],['FD/40',13],['DREB%',15],['TS%',8]],
      'S-PF': [['3PA%',7],['3P%',28],['TS%',8],['DREB%',15],['OREB%',14]],
      'PF/C': [['2P%',27],['OREB%',14],['DREB%',15],['Blk%',16],['FD/40',13]],
      'C':    [['2P%',27],['OREB%',14],['DREB%',15],['Blk%',16],['FD/40',13]],
    }};
    const tgtPos = (dRow && dRow.pos) || (rRow.sim[0] && rRow.sim[0][9]) || '';
    const isShoot = rRow.sim_mode === 'shoot';
    // Fallback (minutes not tracked): show only basic, minutes-independent
    // box-score stats — no advanced rates, no PRPG!. Full match: position cols + PRPG!.
    const cols = isShoot
      ? [['OREB',21],['DREB',22],['APG',23],['TO',24],['eFG%',26],['TS%',8]]
      : (SIM_COLS[tgtPos] || [['%Poss',4],['3PA%',7],['TS%',8]]);
    const simRows = rRow.sim.map(s =>
      '<tr><td class="pp-l">' + s[0] + '</td><td class="pp-l">' + s[1] + '</td>'
      + '<td>' + (SIM_SEASON_LABELS[s[2]] || s[2]) + '</td>'
      + cols.map(c => '<td>' + __ppF(s[c[1]]) + '</td>').join('')
      + (isShoot ? '' : '<td>' + __ppF(s[6], 2) + '</td>') + '</tr>').join('');
    const simHead = isShoot
      ? 'Similar Players <small>(basic box-score profile — minutes not reliably tracked for this player)</small>'
      : 'Similar Players <small>(nearest neighbors by ' + (tgtPos || 'overall') + ' profile, all seasons)</small>';
    simHtml = '<div class="pp-card"><div class="pp-sub">' + simHead + '</div>'
      + '<table class="pp-table"><thead><tr><th class="pp-l">Player</th><th class="pp-l">School</th><th>Season</th>'
      + cols.map(c => '<th>' + c[0] + '</th>').join('')
      + (isShoot ? '' : '<th>PRPG!</th>') + '</tr></thead><tbody>' + simRows + '</tbody></table></div>';
  }}

  // ── game log flags (playoffs = after the last conference game)
  let lastConfIdx = -1;
  games.forEach((g, i) => {{ if (g.gr.is_conference) lastConfIdx = i; }});
  games.forEach((g, i) => {{
    const fl = [];
    if (g.gr.is_conference) fl.push('conf');
    if (g.tier === 'A') fl.push('ta');
    if (g.tier === 'B') fl.push('tb');
    if (lastConfIdx >= 0 && i > lastConfIdx) fl.push('po');
    g.flags = fl.join(' ');
  }});

  const logRows = games.map(g => {{
    const r = g.me;
    const st = r.st ? '<span class="pp-st">' + r.min + '</span>' : r.min;
    const res = '<a href="#" class="box-link" onclick="openBoxScore(\\'' + g.gr.date + '\\',\\'' + __ppEsc(school) + '\\',\\'' + __ppEsc(g.opp) + '\\');return false">'
      + g.gr.result + ', ' + g.gr.team_score + '-' + g.gr.opponent_score + '</a>';
    return '<tr class="' + (g.gr.result === 'W' ? 'pp-gw' : 'pp-gl') + '" data-f="' + g.flags + '"><td class="pp-l">' + g.gr.date + '</td><td>' + g.oppRank + '</td>'
      + '<td class="pp-l">' + g.opp + (g.gr.is_conference ? ' *' : '') + '</td>'
      + '<td>' + (PP_TIER_BADGE[g.tier] || '') + '</td>'
      + '<td class="pp-l">' + res + '</td>'
      + '<td>' + st + '</td><td><b>' + r.pts + '</b></td>'
      + '<td>' + (r.fgm - r.tpm) + '-' + (r.fga - r.tpa) + '</td>'
      + '<td>' + r.tpm + '-' + r.tpa + '</td><td>' + r.ftm + '-' + r.fta + '</td>'
      + '<td>' + r.or + '-' + r.dr + '</td><td>' + r.ast + '</td><td>' + r.to + '</td>'
      + '<td>' + r.stl + '</td><td>' + r.blk + '</td><td>' + r.pf + '</td>'
      + '<td>' + __ppF(r.ortg) + '</td><td>' + __ppF(r.usg) + '</td><td>' + __ppF(r.bpm) + '</td></tr>';
  }}).join('');

  // ── header bits
  const seasonLabel = activeSeason === '2627' ? '2026-27' : activeSeason === '2526' ? '2025-26' : activeSeason === '2425' ? '2024-25' : activeSeason === '2324' ? '2023-24' : activeSeason === '2223' ? '2022-23' : activeSeason === '2122' ? '2021-22' : activeSeason === '1920' ? '2019-20' : activeSeason === '1819' ? '2018-19' : activeSeason === '1718' ? '2017-18' : '2016-17';
  const starts = games.filter(g => g.me.st).length;
  const head = [];
  if (dRow && dRow.jersey) head.push('#' + dRow.jersey);
  if (dRow && dRow.pos) head.push(dRow.pos);
  if (rRow.ht) head.push(rRow.ht);
  const hl = [];
  hl.push('<b>' + __ppF(rRow.ppg) + '</b> PPG');
  if (advOk && rRow.ind_ortg != null) hl.push('<b>' + __ppF(rRow.ind_ortg) + '</b> ORtg');
  else if (!advOk && rRow && rRow.ortg_est != null) hl.push('<b>' + __ppF(rRow.ortg_est) + '</b> ORtg <span style="font-size:0.75em;color:#888">(est)</span>');
  if (dRow && dRow.porp != null) hl.push('<b>' + __ppF(dRow.porp, 2) + '</b> PRPG!');
  else if (dRow && dRow.porp_est != null) hl.push('<b>' + __ppF(dRow.porp_est, 2) + '</b> PRPG! <span style="font-size:0.75em;color:#888">(est)</span>');
  if (!advOk && rRow && rRow.usg_est != null) hl.push('<b>' + __ppF(rRow.usg_est) + '%</b> poss · ' + (rRow.role_est || '') + ' <span style="font-size:0.75em;color:#888">(est)</span>');
  else if (!advOk && rRow && rRow.role_est) hl.push('<b>' + rRow.role_est + '</b> role <span style="font-size:0.75em;color:#888">(est)</span>');
  if (dRow && dRow.bpm != null) hl.push('<b>' + __ppF(dRow.bpm, 2) + '</b> BPM');

  document.getElementById('player-content').innerHTML = `<style>
    #player-content .pp-table {{ width: auto; border-collapse: collapse; font-size: 0.8rem; white-space: nowrap; margin: 0 auto; }}
    #player-content .pp-table th {{ background: #242f3c; color: #e7ecf2; padding: 5px 8px; text-align: right; font-size: 0.72rem; border-bottom: 1px solid #1d2733; }}
    #player-content .pp-table th.pp-l, #player-content .pp-table td.pp-l {{ text-align: left; }}
    #player-content .pp-table td {{ padding: 4px 8px; border-bottom: 1px solid #ddd; text-align: right; color: #000; background: #fff; }}
    #player-content .pp-table td.pp-l {{ font-weight: 600; }}
    #player-content .pp-table tbody tr:nth-child(odd) td, #player-content .pp-table tbody tr:nth-child(even) td {{ background: #fff; }}
    #player-content .pp-table tbody tr:hover td {{ background: #eef4ff; }}
    #player-content .pp-table tr.pp-season td {{ background: #eef3fb; border-bottom: 2px solid #1a3a6e; }}
    #player-content .pp-table tbody tr.pp-band td {{
      background: #c7d3e8; color: #122a52; font-weight: 800; font-size: 0.76rem;
      text-align: left; padding: 6px 8px;
      border-top: 12px solid #fff; border-bottom: 2px solid #1a3a6e;
    }}
    #player-content .pp-table tbody tr.pp-band:hover td {{ background: #c7d3e8; }}
    #player-content .pp-table tbody tr.pp-band:first-child td {{ border-top: none; }}
    #player-content .pp-table tbody tr.pp-gw td {{ background: #cfe8d0; color: #000; }}
    #player-content .pp-table tbody tr.pp-gl td {{ background: #f4cfcf; color: #000; }}
    #player-content .pp-table tbody tr.pp-gw:hover td {{ background: #bddfbf; }}
    #player-content .pp-table tbody tr.pp-gl:hover td {{ background: #ecbcbc; }}
    #player-content .pp-st {{ display: inline-block; min-width: 18px; border: 1.6px solid #1a3e8f; border-radius: 2px; padding: 0 2px; font-weight: 700; }}
    #player-content .pp-trend {{ background: #fff; border: 1px solid #ccc; border-radius: 8px; padding: 12px 16px; max-width: fit-content; margin: 0 auto 16px; }}
    #player-content .pp-trend-head {{ font-size: 0.78rem; font-weight: 800; color: #1a3a6e; margin-bottom: 8px; text-align: center; letter-spacing: 0.04em; }}
    #player-content .pp-tn {{ cursor: pointer; color: #999; padding: 0 3px; }}
    #player-content .pp-tn.on {{ color: #1a3a6e; text-decoration: underline; }}
    #player-content .pp-chips {{ display: flex; gap: 6px; justify-content: center; margin-bottom: 8px; }}
    #player-content .pp-chip {{ border-radius: 6px; padding: 4px 8px; text-align: center; min-width: 52px; color: #fff; }}
    #player-content .pp-chip.pp-w {{ background: #2e7d32; }}
    #player-content .pp-chip.pp-lo {{ background: #c62828; }}
    #player-content .pp-chip-pts {{ font-size: 1.05rem; font-weight: 800; }}
    #player-content .pp-chip-opp {{ font-size: 0.62rem; opacity: 0.85; }}
    #player-content .pp-deltas {{ display: flex; gap: 16px; justify-content: center; font-size: 0.85rem; font-weight: 700; flex-wrap: wrap; }}
    #player-content .pp-up {{ color: #2e7d32; }}
    #player-content .pp-dn {{ color: #c62828; }}
    #player-content .pp-card {{ background: #fff; border: 1px solid #ccc; border-radius: 8px; padding: 16px; overflow-x: auto; max-width: fit-content; margin: 0 auto 16px; }}
    #player-content .pp-sub {{ font-size: 0.95rem; font-weight: 700; text-align: center; color: #000; border-bottom: 2px solid #333; padding-bottom: 5px; margin-bottom: 10px; }}
  </style>
  <div style="background:#242f3c;border:1px solid #1d2733;border-radius:6px;padding:16px 20px;margin-bottom:16px;text-align:center">
    <div style="color:#8fb8ff;font-size:0.95rem;font-weight:700">${{head.join(' · ')}}</div>
    <h2 style="color:#B9D9EB;font-size:1.7rem;margin:4px 0">${{name}}</h2>
    <div style="color:#aeb9c6;font-size:0.9rem"><a href="#" onclick="closePlayerProfile();showTeamDetail('${{__ppEsc(school)}}');return false" style="color:#8fb8ff;text-decoration:none;font-weight:600">${{school}}</a> · <span style="color:#d5dde7">${{t.conference}} · ${{seasonLabel}}</span></div>
    <div style="color:#fff;font-size:1rem;font-weight:600;margin-top:4px">${{rRow.gp}} GP · ${{starts}} starts &nbsp;|&nbsp; ${{hl.join(' &nbsp;·&nbsp; ')}}</div>
    ${{__ppBadges(dRow)}}
  </div>
  ${{trendHtml}}
  ${{__ppBoxRates(dRow)}}
  <div class="pp-card" style="width:900px">
    <div class="pp-sub">Game-by-Game <small>(dots = games · solid = season moving avg · dashed = 5-game avg)</small></div>
    <div style="text-align:center;margin-bottom:8px"><select id="pp-cstat" onchange="ppDrawChart()">${{chartOpts}}</select></div>
    <div id="pp-chartbox"></div>
  </div>
  <div class="pp-card">
    <div class="pp-sub">Season &amp; Split Stats${{advOk ? '' : ' <span style="color:#b71c1c;font-size:0.75rem">(basic only — minutes not reliably tracked)</span>'}}</div>
    ${{tierTable}}
    <div style="font-size:0.7rem;color:#888;margin-top:6px">Tier A/B per the schedule rule (opponent NET rank, location-adjusted) · splits aggregated from box scores with the same formulas as season stats</div>
  </div>
  ${{simHtml}}
  <div class="pp-card">
    <div class="pp-sub">Game Log</div>
    <div style="text-align:center;margin-bottom:8px"><select onchange="ppFilterLog(this.value)">
      <option value="">Full Season</option><option value="conf">Conference</option>
      <option value="ta">vs Tier A</option><option value="tb">vs Tier B</option>
      <option value="ta tb">vs Tier A+B</option><option value="po">Playoffs</option>
    </select></div>
    <table class="pp-table"><thead><tr>
      <th class="pp-l">Date</th><th>Rk</th><th class="pp-l">Opponent</th><th>Tier</th><th class="pp-l">Result</th>
      <th>Min</th><th>Pts</th><th>2P</th><th>3P</th><th>FT</th><th>OR-DR</th><th>A</th><th>TO</th><th>S</th><th>B</th><th>PF</th>
      <th>ORtg</th><th>%Poss</th><th>BPM</th>
    </tr></thead><tbody id="pp-log">${{logRows}}</tbody></table>
    <div style="font-size:0.7rem;color:#888;margin-top:6px">Boxed minutes = started &nbsp;|&nbsp; * = conference game &nbsp;|&nbsp; click a result for the full box score</div>
  </div>`;

  __PP_VIEWS.forEach(id => {{
    const el = document.getElementById(id);
    if (el) el.style.display = 'none';
  }});
  document.getElementById('season-toggle').style.display = 'none';
  document.getElementById('player-view').style.display = 'block';
  ppDrawChart();
  window.scrollTo(0, 0);
}}

function renderMinutesMatrix(teamName) {{
  const t = activeFullTeamData().find(d => d.team === teamName);
  if (!t) return;
  const boxes = GAME_BOXES[activeSeason] || {{}};
  const _dayRanksSource = activeSeason === '2324' ? DAILY_RANKS_2023 : activeSeason === '2425' ? DAILY_RANKS_2024 : activeSeason === '2526' ? DAILY_RANKS_2025 : DAILY_RANKS;

  // Collect this team's games (schedule order) with their box rows
  const games = [];
  (t.game_ratings || []).forEach(gr => {{
    if (gr.result !== 'W' && gr.result !== 'L') return;
    const opp = gr.canonical_opponent || gr.opponent || '';
    const g = boxes[__boxKey(gr.date, teamName, opp)];
    let rows = null;
    if (g) {{
      const key = Object.keys(g.t).find(k => __boxNorm(k) === __boxNorm(teamName));
      rows = key ? g.t[key] : null;
    }}
    games.push({{ gr, opp, rows }});
  }});

  // Player columns: everyone who appears, starts first then minutes
  const agg = new Map();
  games.forEach(g => (g.rows || []).forEach(r => {{
    const a = agg.get(r.n) || {{ min: 0, starts: 0 }};
    a.min += r.min || 0;
    a.starts += r.st ? 1 : 0;
    agg.set(r.n, a);
  }}));
  const players = [...agg.keys()].sort((a, b) => {{
    const A = agg.get(a), B = agg.get(b);
    return (B.starts - A.starts) || (B.min - A.min);
  }});

  // Distinct starting lineups, numbered by first appearance
  const lineupNums = new Map();
  games.forEach(g => {{
    if (!g.rows) {{ g.lineup = null; return; }}
    const sig = g.rows.filter(r => r.st).map(r => r.n).sort().join('|');
    if (!sig) {{ g.lineup = null; return; }}
    if (!lineupNums.has(sig)) lineupNums.set(sig, lineupNums.size + 1);
    g.lineup = lineupNums.get(sig);
  }});

  const headCells = players.map(p =>
    '<th class="mm-p"><div>' + p + '</div></th>').join('');

  let rowsHtml = '';
  games.forEach(g => {{
    const dayRanks = __ranksAsOf(_dayRanksSource, g.gr.date);
    const oppRank = dayRanks[g.opp] || '';
    const resCls = g.gr.result === 'W' ? 'mm-w' : 'mm-l';
    const resStr = g.gr.result + ', ' + (g.gr.team_score || 0) + '-' + (g.gr.opponent_score || 0);
    const conf = g.gr.is_conference ? ' *' : '';
    let cells = '';
    if (!g.rows) {{
      cells = '<td class="mm-na" colspan="' + players.length + '">no box score</td>';
    }} else {{
      const teamMin = g.rows.reduce((s, r) => s + (r.min || 0), 0);
      const real = teamMin >= 150;
      const byName = new Map(g.rows.map(r => [r.n, r]));
      cells = players.map(p => {{
        const r = byName.get(p);
        if (!r || (!r.min && !r.st)) return '<td></td>';
        const val = real ? r.min : '–';
        return '<td>' + (r.st ? '<span class="mm-st">' + val + '</span>' : val) + '</td>';
      }}).join('');
    }}
    const lu = g.lineup
      ? '<td class="mm-lu" style="color:' + MM_LINEUP_COLORS[(g.lineup - 1) % MM_LINEUP_COLORS.length] + '">' + g.lineup + '</td>'
      : '<td></td>';
    rowsHtml += '<tr><td class="mm-date">' + g.gr.date + '</td>'
      + '<td class="mm-rk">' + oppRank + '</td>'
      + '<td class="mm-opp">' + g.opp + conf + '</td>'
      + '<td class="' + resCls + '">' + resStr + '</td>'
      + cells + lu + '</tr>';
  }});

  const netRtgRanks = {{}};
  activeTeamData.filter(d => d.ortg > 0).sort((a, b) => b.net_rtg - a.net_rtg)
    .forEach((d, i) => {{ netRtgRanks[d.team] = i + 1; }});

  document.getElementById('minmatrix-content').innerHTML = `<style>
    #minmatrix-content table {{ width: auto; border-collapse: collapse; font-size: 0.78rem; white-space: nowrap; margin: 0 auto; }}
    #minmatrix-content th {{ background: #242f3c; color: #e7ecf2; padding: 4px 6px; font-size: 0.72rem; border-bottom: 1px solid #1d2733; }}
    #minmatrix-content th.mm-p {{ height: 120px; vertical-align: bottom; width: 26px; max-width: 26px; padding: 2px 0; position: relative; }}
    #minmatrix-content th.mm-p > div {{ writing-mode: vertical-rl; transform: rotate(180deg); margin: 0 auto; font-weight: 600; }}
    #minmatrix-content td {{ padding: 3px 6px; border-bottom: 1px solid #ddd; text-align: center; color: #000; background: #fff; }}
    #minmatrix-content td.mm-date {{ text-align: left; }}
    #minmatrix-content td.mm-opp {{ text-align: left; font-weight: 600; }}
    #minmatrix-content td.mm-w {{ color: #1b7e1b; font-weight: 700; text-align: left; }}
    #minmatrix-content td.mm-l {{ color: #c62828; font-weight: 700; text-align: left; }}
    #minmatrix-content td.mm-na {{ color: #999; font-style: italic; }}
    #minmatrix-content td.mm-lu {{ font-weight: 800; }}
    #minmatrix-content .mm-st {{ display: inline-block; min-width: 18px; border: 1.6px solid #1a3e8f; border-radius: 2px; padding: 0 2px; font-weight: 700; }}
    #minmatrix-content tr:hover td {{ background: #eef4ff; }}
  </style>
  <div style="background:#242f3c;border:1px solid #1d2733;border-radius:6px;padding:16px 20px;margin-bottom:16px;text-align:center">
    <div style="color:#5b9bd5;font-size:1.1rem;font-weight:700">#${{netRtgRanks[teamName] || '—'}} NET RTG</div>
    <h2 style="color:#fff;font-size:1.6rem;margin:4px 0">${{teamName}} — Minutes Matrix</h2>
    <div style="color:#aeb9c6;font-size:0.9rem">${{t.conference}} · ${{t.region}} Region</div>
    <div style="color:#fff;font-size:1.1rem;font-weight:700;margin-top:4px">${{t.record}} Overall &nbsp;|&nbsp; ${{t.conf}} Conference</div>
  </div>
  <div style="background:#fff;border-radius:8px;padding:16px;border:1px solid #ccc;overflow-x:auto;max-width:fit-content;margin:0 auto">
    <table><thead><tr>
      <th style="text-align:left">Date</th><th>Rk</th><th style="text-align:left">Opponent</th><th style="text-align:left">Result</th>
      ${{headCells}}<th class="mm-p"><div>Lineup #</div></th>
    </tr></thead><tbody>${{rowsHtml}}</tbody></table>
    <div style="font-size:0.72rem;color:#888;margin-top:8px">
      Boxed number = started the game &nbsp;|&nbsp; Lineup # = distinct starting five, numbered by first appearance &nbsp;|&nbsp;
      – = minutes not tracked for that game &nbsp;|&nbsp; Rk = opponent NET RTG rank as of game date &nbsp;|&nbsp; * = conference game
    </div>
  </div>`;
  document.getElementById('team-detail-view').style.display = 'none';
  document.getElementById('minmatrix-view').style.display = 'block';
  window.scrollTo(0, 0);
}}

function tdColorCell(value, rank, total, fmt, lowIsBetter) {{
  const tv = (rank - 1) / Math.max(total - 1, 1);
  let r, g, b;
  if (tv <= 0.5) {{
    const p = tv / 0.5;
    r = Math.round(255 * p); g = 255; b = Math.round(255 * p);
  }} else {{
    const p = (tv - 0.5) / 0.5;
    r = 255; g = Math.round(255 * (1 - p)); b = Math.round(255 * (1 - p));
  }}
  const bg = `rgb(${{r}},${{g}},${{b}})`;
  const formatted = typeof value === 'number' ? value.toFixed(fmt) : value;
  return `<td style="background:${{bg}};text-align:center;font-weight:700">${{formatted}} <sub>${{rank}}</sub></td>`;
}}

function tdRank(key, lowIsBetter) {{
  // Sort activeTeamData to find rank
  const valid = activeTeamData.filter(d => d.ortg > 0 && d[key] != null);
  valid.sort((a, b) => lowIsBetter ? a[key] - b[key] : b[key] - a[key]);
  const idx = valid.findIndex(d => d.team === arguments[2]);
  return idx >= 0 ? idx + 1 : valid.length;
}}

function computeRanks(teamName) {{
  const valid = activeTeamData.filter(d => d.ortg > 0);
  const total = valid.length;
  const rankFor = (key, low) => {{
    const sorted = [...valid].sort((a, b) => low ? a[key] - b[key] : b[key] - a[key]);
    const idx = sorted.findIndex(d => d.team === teamName);
    return idx >= 0 ? idx + 1 : total;
  }};
  // Always rank SOS fields against full-season data for active season
  const _fsData = activeSeason === '1617' ? TEAM_DATA_1617 : activeSeason === '1718' ? TEAM_DATA_1718 : activeSeason === '1819' ? TEAM_DATA_1819 : activeSeason === '1920' ? TEAM_DATA_1920 : activeSeason === '2122' ? TEAM_DATA_2021 : activeSeason === '2223' ? TEAM_DATA_2022 : activeSeason === '2324' ? TEAM_DATA_2023 : activeSeason === '2425' ? TEAM_DATA_2024 : activeSeason === '2526' ? TEAM_DATA_2025 : TEAM_DATA;
  const fsValid = _fsData.filter(d => d.ortg > 0);
  const fsTotal = fsValid.length;
  const rankForFS = (key, low) => {{
    const sorted = [...fsValid].sort((a, b) => low ? a[key] - b[key] : b[key] - a[key]);
    const idx = sorted.findIndex(d => d.team === teamName);
    return idx >= 0 ? idx + 1 : fsTotal;
  }};
  // Rank by computed shooting pct from totals
  const rankShoot = (numKey, denKey, src, low) => {{
    const vals = valid.map(d => {{
      const s = src === 'opp' ? d.opp_totals : d.totals;
      const den = s[denKey] || 1;
      return {{ team: d.team, v: s[numKey] / den * 100 }};
    }});
    vals.sort((a, b) => low ? a.v - b.v : b.v - a.v);
    const idx = vals.findIndex(d => d.team === teamName);
    return idx >= 0 ? idx + 1 : total;
  }};
  return {{
    total,
    ortg: rankFor('ortg', false),
    drtg: rankFor('drtg', true),
    tempo: rankFor('tempo', false),
    net_rtg: rankFor('net_rtg', false),
    efg_pct: rankFor('efg_pct', false),
    tov_pct: rankFor('tov_pct', true),
    oreb_pct: rankFor('oreb_pct', false),
    ft_rate: rankFor('ft_rate', false),
    ts_pct: rankFor('ts_pct', false),
    opp_efg_pct: rankFor('opp_efg_pct', true),
    dreb_pct: rankFor('dreb_pct', false),
    opp_tov_pct: rankFor('opp_tov_pct', false),
    opp_ft_rate: rankFor('opp_ft_rate', true),
    opp_ts_pct: rankFor('opp_ts_pct', true),
    sos: rankForFS('sos', false),
    ncsos: rankForFS('ncsos', false),
    fg_pct: rankShoot('FGM', 'FGA', 'team', false),
    opp_fg_pct: rankShoot('FGM', 'FGA', 'opp', true),
    two_pct: rankFor('twop', false),
    opp_two_pct: rankFor('opp_twop', true),
    three_pct: rankFor('tpp', false),
    opp_three_pct: rankFor('opp_tpp', true),
    ft_pct: rankShoot('FTM', 'FTA', 'team', false),
    opp_ft_pct: rankShoot('FTM', 'FTA', 'opp', true),
    tpa_rate: rankFor('tpa_pct', false),
    opp_tpa_rate: rankFor('opp_tpa_pct', false),
    blk_pct: (() => {{
      const vals = valid.map(d => {{
        const ofa = (d.opp_totals.FGA - d.opp_totals['3PA']) || 1;
        return {{ team: d.team, v: d.totals.BLK / ofa * 100 }};
      }});
      vals.sort((a, b) => b.v - a.v);
      const idx = vals.findIndex(d => d.team === teamName);
      return idx >= 0 ? idx + 1 : total;
    }})(),
    opp_blk_pct: (() => {{
      const vals = valid.map(d => {{
        const fa = (d.totals.FGA - d.totals['3PA']) || 1;
        return {{ team: d.team, v: d.opp_totals.BLK / fa * 100 }};
      }});
      vals.sort((a, b) => a.v - b.v);
      const idx = vals.findIndex(d => d.team === teamName);
      return idx >= 0 ? idx + 1 : total;
    }})(),
    stl_pct: (() => {{
      const vals = valid.map(d => {{
        const tp = (d.possessions || 1) * d.gp;
        return {{ team: d.team, v: d.totals.STL / tp * 100 }};
      }});
      vals.sort((a, b) => b.v - a.v);
      const idx = vals.findIndex(d => d.team === teamName);
      return idx >= 0 ? idx + 1 : total;
    }})(),
    opp_stl_pct: (() => {{
      const vals = valid.map(d => {{
        const tp = (d.possessions || 1) * d.gp;
        return {{ team: d.team, v: d.opp_totals.STL / tp * 100 }};
      }});
      vals.sort((a, b) => a.v - b.v);
      const idx = vals.findIndex(d => d.team === teamName);
      return idx >= 0 ? idx + 1 : total;
    }})(),
    opp_ortg: rankForFS('opp_ortg', false),
    opp_drtg_sos: rankForFS('opp_drtg_sos', true),
    shot_dist_2pa: (() => {{
      const vals = valid.map(d => {{
        const base = (d.totals.FGA + 0.475 * d.totals.FTA) || 1;
        return {{ team: d.team, v: (d.totals.FGA - d.totals['3PA']) / base * 100 }};
      }});
      vals.sort((a, b) => b.v - a.v);
      const idx = vals.findIndex(d => d.team === teamName);
      return idx >= 0 ? idx + 1 : total;
    }})(),
    opp_shot_dist_2pa: (() => {{
      const vals = valid.map(d => {{
        const base = (d.opp_totals.FGA + 0.475 * d.opp_totals.FTA) || 1;
        return {{ team: d.team, v: (d.opp_totals.FGA - d.opp_totals['3PA']) / base * 100 }};
      }});
      vals.sort((a, b) => b.v - a.v);
      const idx = vals.findIndex(d => d.team === teamName);
      return idx >= 0 ? idx + 1 : total;
    }})(),
    shot_dist_3pa: (() => {{
      const vals = valid.map(d => {{
        const base = (d.totals.FGA + 0.475 * d.totals.FTA) || 1;
        return {{ team: d.team, v: d.totals['3PA'] / base * 100 }};
      }});
      vals.sort((a, b) => b.v - a.v);
      const idx = vals.findIndex(d => d.team === teamName);
      return idx >= 0 ? idx + 1 : total;
    }})(),
    opp_shot_dist_3pa: (() => {{
      const vals = valid.map(d => {{
        const base = (d.opp_totals.FGA + 0.475 * d.opp_totals.FTA) || 1;
        return {{ team: d.team, v: d.opp_totals['3PA'] / base * 100 }};
      }});
      vals.sort((a, b) => b.v - a.v);
      const idx = vals.findIndex(d => d.team === teamName);
      return idx >= 0 ? idx + 1 : total;
    }})(),
    shot_dist_fta: (() => {{
      const vals = valid.map(d => {{
        const base = (d.totals.FGA + 0.475 * d.totals.FTA) || 1;
        return {{ team: d.team, v: 0.475 * d.totals.FTA / base * 100 }};
      }});
      vals.sort((a, b) => b.v - a.v);
      const idx = vals.findIndex(d => d.team === teamName);
      return idx >= 0 ? idx + 1 : total;
    }})(),
    opp_shot_dist_fta: (() => {{
      const vals = valid.map(d => {{
        const base = (d.opp_totals.FGA + 0.475 * d.opp_totals.FTA) || 1;
        return {{ team: d.team, v: 0.475 * d.opp_totals.FTA / base * 100 }};
      }});
      vals.sort((a, b) => a.v - b.v);
      const idx = vals.findIndex(d => d.team === teamName);
      return idx >= 0 ? idx + 1 : total;
    }})(),
  }};
}}

// ── Team page Form card: last 5/10 played games as margin bars ──
let tdFormN = 10;
function tdSetFormN(n) {{
  tdFormN = n;
  const el = document.getElementById('td-form-card');
  if (el && currentTeam) el.innerHTML = __tdFormInner(currentTeam);
}}
function __tdFormInner(t) {{
  const played = (t.game_ratings || []).filter(g => g.result === 'W' || g.result === 'L');
  const games = played.slice(-tdFormN);
  const btn = n => `<button class="td-form-btn${{tdFormN === n ? ' active' : ''}}" onclick="tdSetFormN(${{n}})">Last ${{n}}</button>`;
  const head = `<div class="td-form-head"><span class="td-form-title">Form</span><span class="td-form-seg">${{btn(5)}}${{btn(10)}}</span></div>`;
  if (!games.length) return head + '<div style="text-align:center;color:#8b95a3;font-size:0.82rem;padding:12px 0">No completed games yet.</div>';
  const margins = games.map(g => (g.team_score || 0) - (g.opponent_score || 0));
  const maxAbs = Math.max(...margins.map(Math.abs), 1);
  // Current NET RTG ranks for the tooltip's opponent line
  const rankMap = {{}};
  [...activeTeamData].filter(d => d.ortg > 0).sort((a, b) => b.net_rtg - a.net_rtg).forEach((d, i) => {{ rankMap[d.team] = i + 1; }});
  const bars = games.map((g, i) => {{
    const m = margins[i];
    const h = Math.max(8, Math.round(Math.abs(m) / maxAbs * 84));
    const opp = g.canonical_opponent || g.opponent || '';
    const oppData = activeTeamData.find(d => d.team === opp);
    const oppLine = oppData ? `<br>Opponent: #${{rankMap[opp] || '—'}} NET RTG (${{oppData.net_rtg >= 0 ? '+' : ''}}${{oppData.net_rtg.toFixed(1)}})` : '';
    const ratings = (g.ortg != null && g.drtg != null)
      ? `<br>Game ORtg ${{Number(g.ortg).toFixed(1)}} · DRtg ${{Number(g.drtg).toFixed(1)}}${{g.possessions ? ' · ' + Math.round(g.possessions) + ' poss' : ''}}`
      : (g.possessions ? `<br>${{Math.round(g.possessions)}} possessions` : '');
    const tipHtml =
      `<b>${{g.result}}, ${{g.team_score || 0}}-${{g.opponent_score || 0}} vs ${{opp}}</b><br>` +
      `${{g.date || ''}}${{g.location ? ' · ' + g.location : ''}}${{g.is_conference ? ' · Conference game' : ''}}<br>` +
      `Margin ${{m >= 0 ? '+' : ''}}${{m}}` + oppLine + ratings +
      `<br><i>Click for box score</i>`;
    return `<div class="td-bar-wrap" data-gametip="${{tipHtml.replace(/"/g, '&quot;')}}" onclick="openBoxScore('${{g.date || ''}}','${{t.team}}','${{opp}}')"><div class="td-bar ${{g.result === 'W' ? 'w' : 'l'}}" style="height:${{h}}px"></div><div class="td-bar-m">${{m > 0 ? '+' + m : m}}</div></div>`;
  }}).join('');
  const wins = games.filter(g => g.result === 'W').length;
  const avg = margins.reduce((a, b) => a + b, 0) / games.length;
  const avgStr = (avg > 0 ? '+' : '') + avg.toFixed(1);
  const adjBar = (val, posColor) => {{
    const wPct = Math.min(Math.abs(val) / 0.35 * 50, 50).toFixed(1);
    const side = val >= 0 ? `left:50%;width:${{wPct}}%;background:${{posColor}}` : `right:50%;width:${{wPct}}%;background:#4a7fb5`;
    return `<span class="td-adjbar"><span class="td-adjmid"></span><span class="td-adjfill" style="${{side}}"></span></span>`;
  }};
  const side =
    `<div class="td-form-line"><span>Last ${{games.length}} record</span><b>${{wins}}-${{games.length - wins}}</b></div>` +
    `<div class="td-form-line"><span>Avg margin</span><b>${{avgStr}}</b></div>` +
    (t.opp_adjust != null ? `<div class="td-form-line"><span>OPP ADJ</span>${{adjBar(t.opp_adjust, '#c0564a')}}</div>` : '') +
    (t.pace_adjust != null ? `<div class="td-form-line"><span>PACE ADJ</span>${{adjBar(t.pace_adjust, '#d08437')}}</div>` : '');
  return head + `<div class="td-form-flex"><div><div class="td-spark">${{bars}}</div><div class="td-spark-note">margin of victory per game · hover a bar for game details · click for the box score</div></div><div class="td-form-side">${{side}}</div></div>`;
}}

function buildTeamDetail(t) {{
  const ranks = computeRanks(t.team);
  const total = ranks.total;

  // Full-season data for record and SOS (use active season's full data)
  const _fsSource = activeSeason === '1617' ? TEAM_DATA_1617 : activeSeason === '1718' ? TEAM_DATA_1718 : activeSeason === '1819' ? TEAM_DATA_1819 : activeSeason === '1920' ? TEAM_DATA_1920 : activeSeason === '2122' ? TEAM_DATA_2021 : activeSeason === '2223' ? TEAM_DATA_2022 : activeSeason === '2324' ? TEAM_DATA_2023 : activeSeason === '2425' ? TEAM_DATA_2024 : activeSeason === '2526' ? TEAM_DATA_2025 : TEAM_DATA;
  const fs = _fsSource.find(d => d.team === t.team) || t;

  // Compute shooting stats from totals
  const tot = t.totals;
  const oTot = t.opp_totals;
  const fgPct = (tot.FGA > 0) ? (tot.FGM / tot.FGA * 100).toFixed(1) : '0.0';
  const twoPct = ((tot.FGA - tot['3PA']) > 0) ? ((tot.FGM - tot['3PM']) / (tot.FGA - tot['3PA']) * 100).toFixed(1) : '0.0';
  const tpPct = (tot['3PA'] > 0) ? (tot['3PM'] / tot['3PA'] * 100).toFixed(1) : '0.0';
  const ftPct = (tot.FTA > 0) ? (tot.FTM / tot.FTA * 100).toFixed(1) : '0.0';
  const tpaRate = (tot.FGA > 0) ? (tot['3PA'] / tot.FGA * 100).toFixed(1) : '0.0';
  const poss = t.possessions || 1;
  const totalPoss = poss * t.gp;
  const stlPct = (totalPoss > 0) ? (tot.STL / totalPoss * 100).toFixed(1) : '0.0';
  const blkPct = ((oTot.FGA - oTot['3PA']) > 0) ? (tot.BLK / (oTot.FGA - oTot['3PA']) * 100).toFixed(1) : '0.0';

  const oFgPct = (oTot.FGA > 0) ? (oTot.FGM / oTot.FGA * 100).toFixed(1) : '0.0';
  const oTwoPct = ((oTot.FGA - oTot['3PA']) > 0) ? ((oTot.FGM - oTot['3PM']) / (oTot.FGA - oTot['3PA']) * 100).toFixed(1) : '0.0';
  const oTpPct = (oTot['3PA'] > 0) ? (oTot['3PM'] / oTot['3PA'] * 100).toFixed(1) : '0.0';
  const oFtPct = (oTot.FTA > 0) ? (oTot.FTM / oTot.FTA * 100).toFixed(1) : '0.0';
  const oTpaRate = (oTot.FGA > 0) ? (oTot['3PA'] / oTot.FGA * 100).toFixed(1) : '0.0';
  const oStlPct = (totalPoss > 0) ? (oTot.STL / totalPoss * 100).toFixed(1) : '0.0';
  const oBlkPct = ((tot.FGA - tot['3PA']) > 0) ? (oTot.BLK / (tot.FGA - tot['3PA']) * 100).toFixed(1) : '0.0';
  const shotBase = (tot.FGA + 0.475 * tot.FTA) || 1;
  const dist2pa = ((tot.FGA - tot['3PA']) / shotBase * 100).toFixed(1);
  const dist3pa = (tot['3PA'] / shotBase * 100).toFixed(1);
  const distFta = (0.475 * tot.FTA / shotBase * 100).toFixed(1);
  const oShotBase = (oTot.FGA + 0.475 * oTot.FTA) || 1;
  const oDist2pa = ((oTot.FGA - oTot['3PA']) / oShotBase * 100).toFixed(1);
  const oDist3pa = (oTot['3PA'] / oShotBase * 100).toFixed(1);
  const oDistFta = (0.475 * oTot.FTA / oShotBase * 100).toFixed(1);

  function srRow(label, offVal, defVal, avgVal, offRank, defRank, offTotals, defTotals, offLow, defLow) {{
    // No games yet (preseason): only the ratings rows carry a number (last season's); the rest are blank.
    if (!(t.gp > 0) && !/^Adj\./.test(label)) {{
      return `<tr><td style="text-align:right;font-weight:600;padding-right:12px">${{label}}</td>`
        + `<td style="text-align:center;color:#aab3bf">\u2014</td><td></td>`
        + `<td style="text-align:center;color:#aab3bf">${{defVal !== '' ? '\u2014' : ''}}</td><td></td></tr>`;
    }}
    const offCell = offRank != null
      ? tdColorCell(offVal, offRank, total, 1, offLow)
      : `<td style="text-align:center">${{typeof offVal === 'number' ? offVal.toFixed(1) : offVal}}</td>`;
    const defCell = (defRank != null && defVal !== '')
      ? tdColorCell(defVal, defRank, total, 1, defLow)
      : (defVal !== '' ? `<td style="text-align:center">${{typeof defVal === 'number' ? defVal.toFixed(1) : defVal}}</td>` : '<td></td>');
    return `<tr>
      <td style="text-align:right;font-weight:600;padding-right:12px">${{label}}</td>
      ${{offCell}}
      <td style="text-align:center;font-size:0.8rem;color:#888">${{offTotals||''}}</td>
      ${{defCell}}
      <td style="text-align:center;font-size:0.8rem;color:#888">${{defTotals||''}}</td>
    </tr>`;
  }}

  // Schedule rows
  let scheduleHtml = '';
  let wins = 0, losses = 0, confWins = 0, confLosses = 0;
  let unplayedIdx = 0;
  const netRtgRanks = {{}};
  const validT = activeTeamData.filter(d => d.ortg > 0).sort((a,b) => b.net_rtg - a.net_rtg);
  validT.forEach((d, i) => {{ netRtgRanks[d.team] = i + 1; }});

  // Find index of last conference game to insert Playoffs banner
  // The whole season schedule (typed-in schedules) where there is one: a played game shows its result from
  // game_ratings, the rest show the tip time; played games missing from the schedule are kept too.
  const games = __seasonGames(t);
  let lastConfIdx = -1;
  games.forEach((gr, idx) => {{ if (gr.is_conference) lastConfIdx = idx; }});
  let playoffBannerInserted = false;

  games.forEach((gr, idx) => {{
    const opp = gr.canonical_opponent || gr.opponent || '';
    const oppData = activeTeamData.find(d => d.team === opp);
    const oppNet = oppData ? oppData.net_rtg.toFixed(1) : '';
    const result = gr.result || '';
    const teamScore = gr.team_score || 0;
    const oppScore = gr.opponent_score || 0;
    const loc = gr.location || '';
    const isConf = gr.is_conference || false;
    const dateStr = gr.date || '';

    // Team's own historical rank as of this game date
    const _dayRanksSource = activeSeason === '1617' ? DAILY_RANKS_1617 : activeSeason === '1718' ? DAILY_RANKS_1718 : activeSeason === '1819' ? DAILY_RANKS_1819 : activeSeason === '1920' ? DAILY_RANKS_1920 : activeSeason === '2122' ? DAILY_RANKS_2021 : activeSeason === '2223' ? DAILY_RANKS_2022 : activeSeason === '2324' ? DAILY_RANKS_2023 : activeSeason === '2425' ? DAILY_RANKS_2024 : activeSeason === '2526' ? DAILY_RANKS_2025 : DAILY_RANKS;
    // played games: the rank locked in before the game; of the games still to come only the next one shows (today's)
    // (a past date with no result yet, stats not in, isn't the next game)
    const _dk = s => {{ const [m, d, y] = String(s).split('/').map(Number); return (y || 0) * 10000 + (m || 0) * 100 + (d || 0); }};
    const _now = new Date(), _todayK = _now.getFullYear() * 10000 + (_now.getMonth() + 1) * 100 + _now.getDate();
    const _upcoming = x => !(x.result === 'W' || x.result === 'L') && _dk(x.date) >= _todayK;
    const _isNext = _upcoming(gr) && !games.slice(0, idx).some(_upcoming);
    const dayRanks = (result === 'W' || result === 'L' || _isNext) ? __ranksAsOf(_dayRanksSource, dateStr) : {{}};
    const teamRank = dayRanks[t.team] || '';

    // Opponent's historical rank as of this game date
    const oppRank = dayRanks[opp] || '';

    if (result === 'W') {{ wins++; if (isConf) confWins++; }}
    else if (result === 'L') {{ losses++; if (isConf) confLosses++; }}

    const played = result === 'W' || result === 'L';
    const runRec = played ? `${{wins}}-${{losses}}` : '';
    const runConf = played && (isConf || confWins + confLosses > 0) ? `${{confWins}}-${{confLosses}}` : '';

    let resultStr = (result === 'W' || result === 'L') ? `${{teamScore}}-${{oppScore}}` : (gr.time || '');
    if (result === 'W') {{ resultStr = `W, ${{teamScore}}-${{oppScore}}`; }}
    else if (result === 'L') {{ resultStr = `L, ${{teamScore}}-${{oppScore}}`; }}

    const confMarker = isConf ? ' *' : '';
    const oppNetHtml = oppNet ? ` <span style="font-size:0.75rem;color:#444">${{oppNet > 0 ? '+' : ''}}${{oppNet}}</span>` : '';
    const oppRankHtml = oppRank ? ` <span style="font-size:0.75rem;color:#333">(#${{oppRank}})</span>` : '';
    const oppLink = oppData
      ? `<a href="#" onclick="showTeamDetail('${{opp}}');return false" style="color:#000;text-decoration:none;font-weight:600">${{opp}}</a>`
      : `<span style="font-weight:600">${{opp}}</span>`;

    // Compute tier using current net_rtg ranks
    const _tierAway = 50/90, _tierHome = 50/20;
    const _oppRankCur = netRtgRanks[opp];
    let tierHtml = '';
    if (typeof _oppRankCur === 'number') {{
      const _adj = loc === 'Away' ? _oppRankCur * _tierAway : loc === 'Home' ? _oppRankCur * _tierHome : _oppRankCur;
      if (_adj <= 15) tierHtml = '<span style="background:#c8960c;color:#fff;padding:1px 6px;border-radius:3px;font-size:0.75rem;font-weight:700">A</span>';
      else if (_adj <= 30) tierHtml = '<span style="background:#546e7a;color:#fff;padding:1px 6px;border-radius:3px;font-size:0.75rem;font-weight:700">B</span>';
    }}

    let rowClass = '';
    let rowBg = '';
    if (result === 'W') {{ rowClass = 'sched-win'; }}
    else if (result === 'L') {{ rowClass = 'sched-loss'; }}
    else {{ rowBg = unplayedIdx % 2 === 0 ? 'background:#f5f5f5;' : 'background:#e8e8e8;'; unplayedIdx++; }}

    const cellBg = rowClass ? '' : rowBg;
    const boxCell = (result === 'W' || result === 'L')
      ? `<a href="#" class="box-link" onclick="openBoxScore('${{dateStr}}','${{t.team}}','${{opp}}');return false">Box</a>`
      : '';
    scheduleHtml += `<tr class="${{rowClass}}">
      <td style="text-align:left;white-space:nowrap;${{cellBg}}">${{dateStr}}</td>
      <td style="text-align:center;${{cellBg}}">${{teamRank}}</td>
      <td style="text-align:left;${{cellBg}}">${{oppLink}}${{oppRankHtml}}${{oppNetHtml}}${{confMarker}}</td>
      <td style="text-align:center;${{cellBg}}">${{boxCell}}</td>
      <td style="text-align:left;font-weight:600;${{cellBg}}">${{resultStr}}</td>
      <td style="text-align:center;${{cellBg}}">${{loc}}</td>
      <td style="text-align:center;${{cellBg}}">${{runRec}}</td>
      <td style="text-align:center;${{cellBg}}">${{runConf}}</td>
      <td style="text-align:center;${{cellBg}}">${{tierHtml}}</td>
    </tr>`;

    // Insert Playoffs banner after the last conference game
    if (idx === lastConfIdx && !playoffBannerInserted && lastConfIdx < games.length - 1) {{
      playoffBannerInserted = true;
      scheduleHtml += `<tr><td colspan="9" style="text-align:center;background:#888;color:#fff;font-weight:700;font-size:0.78rem;padding:4px;letter-spacing:1px">PLAYOFFS</td></tr>`;
    }}
  }});

  // Find last game with data
  let lastGameDate = '';
  for (let i = games.length - 1; i >= 0; i--) {{
    if (games[i].result === 'W' || games[i].result === 'L') {{
      const d = games[i].date || '';
      // Parse and format as "Day, Month Date"
      const parts = d.split('/');
      if (parts.length === 3) {{
        const dt = new Date(parseInt(parts[2]), parseInt(parts[0]) - 1, parseInt(parts[1]));
        const days = ['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'];
        const months = ['January','February','March','April','May','June','July','August','September','October','November','December'];
        lastGameDate = days[dt.getDay()] + ', ' + months[dt.getMonth()] + ' ' + dt.getDate();
      }} else {{
        lastGameDate = d;
      }}
      break;
    }}
  }}
  const dataThruHtml = lastGameDate ? `<div style="text-align:center;color:#aaa;font-size:0.82rem;margin-top:8px">Data through games of ${{lastGameDate}}</div>` : '';

  return `
    <span class="td-back" onclick="showView('${{prevView}}')">← Back to Leaderboard</span>
    <div class="td-header">
      ${{teamLogoHtml(t.team)}}
      <div class="td-rank">#${{ranks.net_rtg}} NET RTG</div>
      <h1>${{t.team}}</h1>
      <div class="td-meta">${{t.conference}} · ${{t.region}} Region</div>
      <div class="td-record">${{fs.record}} Overall &nbsp;|&nbsp; ${{fs.conf}} Conference</div>
      ${{fs.coach ? `<div class="td-coach">HC: ${{fs.coach}}</div>` : ''}}
      ${{dataThruHtml}}
    </div>
    <div class="td-form" id="td-form-card">${{__tdFormInner(t)}}</div>
    <div class="td-content">
      <div class="td-scouting">
        <div class="td-section-title">Scouting Report</div>
        <div style="display:flex;justify-content:center;gap:18px;font-size:0.8rem;margin:-4px 0 8px"><span onclick="showTeamStats('${{t.team}}')" style="color:#1a5dab;cursor:pointer;font-weight:600">Team Stats →</span>${{MM_SEASONS.has(activeSeason) ? `<span onclick="showMinutesMatrix('${{t.team}}')" style="color:#1a5dab;cursor:pointer;font-weight:600">Minutes Matrix →</span>` : ''}}<span onclick="showGamePlan('${{t.team}}')" style="color:#1a5dab;cursor:pointer;font-weight:600">Game Plan →</span>${{((typeof MOORPARK_LINEUPS !== 'undefined' && MOORPARK_LINEUPS.team === t.team && activeSeason === '2526') || (activeSeason === '2627' && PBP_LU[t.team])) ? `<span onclick="showLineups('${{t.team}}')" style="color:#ffd700;cursor:pointer;font-weight:600">Lineups →</span>` : ''}}</div>
        <table><thead><tr>
          <th style="text-align:right">Category</th><th>Offense</th><th></th><th>Defense</th><th></th>
        </tr></thead><tbody>
          ${{srRow('Adj. Efficiency', t.ortg, t.drtg, activeLeagueAvg.ortg, ranks.ortg, ranks.drtg, '', '', false, true)}}
          ${{srRow('Adj. Tempo', t.tempo, '', activeLeagueAvg.tempo, ranks.tempo, null, '', '', false, false)}}
        </tbody></table>
        <div class="td-sub-title">Four Factors</div>
        <table><thead><tr>
          <th style="text-align:right"></th><th>Offense</th><th></th><th>Defense</th><th></th>
        </tr></thead><tbody>
          ${{srRow('Effective FG%', t.efg_pct, t.opp_efg_pct, activeLeagueAvg.efg_pct, ranks.efg_pct, ranks.opp_efg_pct, '', '', false, true)}}
          ${{srRow('Turnover %', t.tov_pct, t.opp_tov_pct, activeLeagueAvg.tov_pct, ranks.tov_pct, ranks.opp_tov_pct, '', '', true, false)}}
          ${{srRow('Off. Reb. %', t.oreb_pct, t.dreb_pct, activeLeagueAvg.oreb_pct, ranks.oreb_pct, ranks.dreb_pct, '', '', false, false)}}
          ${{srRow('FT Rate', t.ft_rate, t.opp_ft_rate, activeLeagueAvg.ft_rate, ranks.ft_rate, ranks.opp_ft_rate, '', '', false, true)}}
        </tbody></table>
        <div class="td-sub-title">Shooting</div>
        <table><thead><tr>
          <th style="text-align:right"></th><th>Offense</th><th></th><th>Defense</th><th></th>
        </tr></thead><tbody>
          ${{srRow('FG%', parseFloat(fgPct), parseFloat(oFgPct), activeLeagueAvg.fg_pct, ranks.fg_pct, ranks.opp_fg_pct, `${{tot.FGM}} ${{tot.FGA}}`, `${{oTot.FGM}} ${{oTot.FGA}}`, false, true)}}
          ${{srRow('2P%', parseFloat(twoPct), parseFloat(oTwoPct), activeLeagueAvg['2p_pct'], ranks.two_pct, ranks.opp_two_pct, `${{tot.FGM-tot['3PM']}} ${{tot.FGA-tot['3PA']}}`, `${{oTot.FGM-oTot['3PM']}} ${{oTot.FGA-oTot['3PA']}}`, false, true)}}
          ${{srRow('3P%', parseFloat(tpPct), parseFloat(oTpPct), activeLeagueAvg['3p_pct'], ranks.three_pct, ranks.opp_three_pct, `${{tot['3PM']}} ${{tot['3PA']}}`, `${{oTot['3PM']}} ${{oTot['3PA']}}`, false, true)}}
          ${{srRow('FT%', parseFloat(ftPct), parseFloat(oFtPct), activeLeagueAvg.ft_pct, ranks.ft_pct, ranks.opp_ft_pct, `${{tot.FTM}} ${{tot.FTA}}`, `${{oTot.FTM}} ${{oTot.FTA}}`, false, true)}}
          ${{srRow('TS%', t.ts_pct, t.opp_ts_pct, activeLeagueAvg.ts_pct, ranks.ts_pct, ranks.opp_ts_pct, '', '', false, true)}}
        </tbody></table>
        <div class="td-sub-title">Style</div>
        <table><thead><tr>
          <th style="text-align:right"></th><th>Offense</th><th></th><th>Defense</th><th></th>
        </tr></thead><tbody>
          ${{srRow('3PA Rate', parseFloat(tpaRate), parseFloat(oTpaRate), activeLeagueAvg['3pa_rate'], ranks.tpa_rate, ranks.opp_tpa_rate, '', '', false, false)}}
          ${{srRow('Block%', parseFloat(blkPct), parseFloat(oBlkPct), 0, ranks.blk_pct, ranks.opp_blk_pct, '', '', false, true)}}
          ${{srRow('Steal%', parseFloat(stlPct), parseFloat(oStlPct), 0, ranks.stl_pct, ranks.opp_stl_pct, '', '', false, true)}}
        </tbody></table>
        <div class="td-sub-title">Shot Distribution</div>
        <table><thead><tr>
          <th style="text-align:right"></th><th>Offense</th><th></th><th>Defense</th><th></th>
        </tr></thead><tbody>
          ${{srRow('2PA %', parseFloat(dist2pa), parseFloat(oDist2pa), activeLeagueAvg.shot_dist_2pa, ranks.shot_dist_2pa, ranks.opp_shot_dist_2pa, `${{tot.FGA - tot['3PA']}} att`, `${{oTot.FGA - oTot['3PA']}} att`, false, false)}}
          ${{srRow('3PA %', parseFloat(dist3pa), parseFloat(oDist3pa), activeLeagueAvg.shot_dist_3pa, ranks.shot_dist_3pa, ranks.opp_shot_dist_3pa, `${{tot['3PA']}} att`, `${{oTot['3PA']}} att`, false, false)}}
          ${{srRow('FTA %', parseFloat(distFta), parseFloat(oDistFta), activeLeagueAvg.shot_dist_fta, ranks.shot_dist_fta, ranks.opp_shot_dist_fta, `${{tot.FTA}} att`, `${{oTot.FTA}} att`, false, true)}}
        </tbody></table>
        <div class="td-sub-title">Strength of Schedule</div>
        <table><tbody>
          ${{srRow('Opp. ORTG', fs.opp_ortg, '', activeLeagueAvg.ortg, ranks.opp_ortg, null, '', '', false, false)}}
          ${{srRow('Opp. DRTG', fs.opp_drtg_sos, '', activeLeagueAvg.drtg, ranks.opp_drtg_sos, null, '', '', false, false)}}
          ${{srRow('Overall', fs.sos, '', activeLeagueAvg.sos, ranks.sos, null, '', '', false, false)}}
          ${{srRow('Non-Conference', fs.ncsos, '', activeLeagueAvg.ncsos, ranks.ncsos, null, '', '', false, false)}}
        </tbody></table>
      </div>
      <div class="td-schedule">
        <div class="td-section-title">${{activeSeason === '1617' ? '2016-17' : activeSeason === '1718' ? '2017-18' : activeSeason === '1819' ? '2018-19' : activeSeason === '1920' ? '2019-20' : activeSeason === '2122' ? '2021-22' : activeSeason === '2223' ? '2022-23' : activeSeason === '2324' ? '2023-24' : activeSeason === '2425' ? '2024-25' : activeSeason === '2526' ? '2025-26' : '2026-27'}} Schedule</div>
        <table><thead><tr>
          <th style="text-align:left">Date</th><th>Rk</th><th style="text-align:left">Opponent</th>
          <th>Box</th><th style="text-align:left">Result</th><th>Loc</th><th>Record</th><th>Conf</th><th>Tier</th>
        </tr></thead><tbody>${{scheduleHtml}}</tbody></table>
        <div style="font-size:0.75rem;color:#888;margin-top:8px">
          Rk = Team's NET RTG rank as of game date &nbsp;|&nbsp; (#) = Opponent rank as of game date &nbsp;|&nbsp; * = Conference game
        </div>
      </div>
    </div>
  `;
}}

// --- Toggle ---
function showView(view) {{
  try {{ __curView = view; }} catch (e) {{}}
  syncSeasonToggle(null);
  const indDiv = document.getElementById('individual-view');
  const teamDiv = document.getElementById('team-view');
  const chartsDiv = document.getElementById('charts-view');
  const uniDiv = document.getElementById('universe-view');
  const tdDiv = document.getElementById('team-detail-view');
  const slDiv = document.getElementById('storylines-view');
  const fmDiv = document.getElementById('fanmatch-view');
  const btnInd = document.getElementById('btn-individual');
  const btnTeam = document.getElementById('btn-team');
  const btnCharts = document.getElementById('btn-charts');
  const btnUni = document.getElementById('btn-universe');
  const btnSl = document.getElementById('btn-storylines');
  const btnFm = document.getElementById('btn-fanmatch');
  const btnKeys = document.getElementById('btn-keys');
  const title = document.getElementById('page-title');
  const subtitle = document.getElementById('page-subtitle');
  const info = document.getElementById('page-info');
  const filterBar = document.querySelector('.filter-bar');

  // Hide all
  indDiv.style.display = 'none';
  teamDiv.style.display = 'none';
  chartsDiv.style.display = 'none';
  uniDiv.style.display = 'none';
  tdDiv.style.display = 'none';
  slDiv.style.display = 'none';
  fmDiv.style.display = 'none';
  document.getElementById('keys-view').style.display = 'none';
  document.getElementById('lineups-view').style.display = 'none';
  document.getElementById('gameplan-view').style.display = 'none';
  document.getElementById('minmatrix-view').style.display = 'none';
  document.getElementById('teamstats-view').style.display = 'none';
  document.getElementById('player-view').style.display = 'none';
  document.getElementById('sub-toggle').style.display = 'none';
  document.getElementById('team-defense-view').style.display = 'none';
  document.getElementById('team-basic-view').style.display = 'none';
  document.getElementById('team-basic-defense-view').style.display = 'none';
  document.getElementById('team-adv-offense-view').style.display = 'none';
  document.getElementById('team-adv-defense-view').style.display = 'none';
  document.getElementById('season-toggle').style.display = 'none';
  btnInd.classList.remove('active');
  btnTeam.classList.remove('active');
  btnCharts.classList.remove('active');
  btnUni.classList.remove('active');
  btnSl.classList.remove('active');
  btnFm.classList.remove('active');
  if (btnKeys) btnKeys.classList.remove('active');

  document.getElementById('conf-toggle-wrap').style.display = '';
  document.querySelector('.team-search-wrap').style.display = '';

  if (view === 'team') {{
    document.getElementById('sub-toggle').style.display = 'flex';
    const indMW2 = document.getElementById('ind-mode-wrap');
    if (indMW2) indMW2.style.display = 'none';
    const teamMW2 = document.getElementById('team-mode-wrap');
    if (teamMW2) teamMW2.style.display = '';
    btnTeam.classList.add('active');
    const defBtn = document.getElementById('btn-defense');
    onTeamModeChange(currentTeamMode);
    filterBar.style.display = 'flex';
    document.getElementById('page-title').style.display = '';
    document.getElementById('page-subtitle').style.display = '';
    document.getElementById('page-info').style.display = '';
    document.getElementById('season-toggle').style.display = 'flex';
    updateInfo();
  }} else if (view === 'charts') {{
    chartsDiv.style.display = 'block';
    btnCharts.classList.add('active');
    filterBar.style.display = 'flex';
    document.getElementById('conf-toggle-wrap').style.display = 'none';
    document.getElementById('sub-toggle').style.display = 'none';
    document.getElementById('page-title').style.display = '';
    document.getElementById('page-subtitle').style.display = '';
    document.getElementById('page-info').style.display = '';
    document.getElementById('season-toggle').style.display = 'flex';
    title.textContent = 'Charts';
    subtitle.textContent = chartSeasonLabel() + ' Season \u2014 ' + (chartScopeLabel()) + ' Scatter';
    info.textContent = 'Use Stats Scope for Full Season or Conference Only · Top filters remove bubbles; chart focus greys context · Generated ' + TIMESTAMP;
    renderCharts();
  }} else if (view === 'universe') {{
    uniDiv.style.display = 'block';
    btnUni.classList.add('active');
    filterBar.style.display = 'none';
    document.getElementById('page-title').style.display = 'none';
    document.getElementById('page-subtitle').style.display = 'none';
    document.getElementById('page-info').style.display = 'none';
    document.getElementById('season-toggle').style.display = 'flex';
    renderUniverse();
  }} else if (view === 'fanmatch') {{
    fmDiv.style.display = 'block';
    btnFm.classList.add('active');
    filterBar.style.display = 'none';
    document.getElementById('page-title').style.display = 'none';
    document.getElementById('page-subtitle').style.display = 'none';
    document.getElementById('page-info').style.display = 'none';
    document.getElementById('conf-toggle-wrap').style.display = 'none';
    document.querySelector('.team-search-wrap').style.display = 'none';
    document.getElementById('season-toggle').style.display = 'flex';
    slInitFanmatch();
  }} else if (view === 'storylines') {{
    slDiv.style.display = 'block';
    btnSl.classList.add('active');
    filterBar.style.display = 'none';
    document.getElementById('page-title').style.display = 'none';
    document.getElementById('page-subtitle').style.display = 'none';
    document.getElementById('page-info').style.display = 'none';
    document.getElementById('conf-toggle-wrap').style.display = 'none';
    document.querySelector('.team-search-wrap').style.display = 'none';
    document.getElementById('season-toggle').style.display = 'flex';
    slInitOnce();
  }} else if (view === 'keys') {{
    document.getElementById('keys-view').style.display = 'block';
    if (btnKeys) btnKeys.classList.add('active');
    filterBar.style.display = 'none';
    document.getElementById('page-title').style.display = 'none';
    document.getElementById('page-subtitle').style.display = 'none';
    document.getElementById('page-info').style.display = 'none';
    document.getElementById('conf-toggle-wrap').style.display = 'none';
    document.querySelector('.team-search-wrap').style.display = 'none';
    renderKeysView();
  }} else {{
    indDiv.style.display = 'block';
    btnInd.classList.add('active');
    document.getElementById('sub-toggle').style.display = 'flex';
    ['btn-offense','btn-defense','team-mode-wrap'].forEach(function(id) {{
      const el = document.getElementById(id); if (el) el.style.display = 'none';
    }});
    const indMW = document.getElementById('ind-mode-wrap');
    if (indMW) indMW.style.display = '';
    filterBar.style.display = 'flex';
    document.getElementById('page-title').style.display = '';
    document.getElementById('page-subtitle').style.display = '';
    document.getElementById('page-info').style.display = '';
    document.getElementById('season-toggle').style.display = 'flex';
    const indYr = activeSeason === '1617' ? '2016-17' : activeSeason === '1718' ? '2017-18' : activeSeason === '1819' ? '2018-19' : activeSeason === '1920' ? '2019-20' : activeSeason === '2122' ? '2021-22' : activeSeason === '2223' ? '2022-23' : activeSeason === '2324' ? '2023-24' : activeSeason === '2425' ? '2024-25' : activeSeason === '2526' ? '2025-26' : '2026-27';
    title.textContent = 'Individual Statistics Leaderboard';
    subtitle.textContent = indYr + ' Season \u2014 Per-Game Averages';
    updateInfo();
  }}
}}

// Team Stats: the Mode dropdown picks the table (the Offense / Defense toggle is gone, 12/11/2026). showTeamSub keeps
// its name for old callers; its argument is ignored.
function teamModeSubtitle(mode) {{   // a function (hoisted): the page calls showTeamSub while loading
  return {{ advanced: 'Per-Game Averages & Advanced Analytics', basic: 'Per-Game Averages',
            four_factors: 'Four Factors \u2014 Offense & Defense', adv_offense: 'Advanced Offensive Analytics',
            adv_defense: 'Advanced Defensive Analytics' }}[mode] || 'Per-Game Averages & Advanced Analytics';
}}
function showTeamSub(sub) {{
  const yr = activeSeason === '1617' ? '2016-17' : activeSeason === '1718' ? '2017-18' : activeSeason === '1819' ? '2018-19' : activeSeason === '1920' ? '2019-20' : activeSeason === '2122' ? '2021-22' : activeSeason === '2223' ? '2022-23' : activeSeason === '2324' ? '2023-24' : activeSeason === '2425' ? '2024-25' : activeSeason === '2526' ? '2025-26' : '2026-27';
  const views = {{ advanced: 'team-view', basic: 'team-basic-view', four_factors: 'team-defense-view',
                   adv_offense: 'team-adv-offense-view', adv_defense: 'team-adv-defense-view' }};
  ['team-view','team-defense-view','team-basic-view','team-basic-defense-view','team-adv-offense-view','team-adv-defense-view'].forEach(id => {{
    const el = document.getElementById(id); if (el) el.style.display = 'none';
  }});
  const mode = views[currentTeamMode] ? currentTeamMode : 'advanced';
  const el = document.getElementById(views[mode]);
  if (el) el.style.display = 'block';
  const data = getFilteredTeams();
  if (mode === 'basic') renderTeamsBasic(data);
  else if (mode === 'four_factors') renderDefense(data);
  else if (mode === 'adv_offense') renderTeamsAdvOffense(data);
  else if (mode === 'adv_defense') renderTeamsAdvDefense(data);
  else applyTeamModeOffenseColumns();
  document.getElementById('page-subtitle').textContent = yr + ' Season \u2014 ' + teamModeSubtitle(mode);
}}

function onTeamModeChange(mode) {{
  currentTeamMode = mode || 'advanced';
  const modeSel = document.getElementById('team-mode-select');
  if (modeSel && modeSel.value !== currentTeamMode) modeSel.value = currentTeamMode;
  showTeamSub();
}}

function _basicSortHelper(col, type, curSortCol, curSortDir) {{
  const lowBetter = new Set(['topg','opp_ppg','opp_fgp','opp_twop','opp_tpp','opp_ftp','opp_orebpg','opp_rpg','opp_apg','opp_spg','opp_bpg','pfpg','opp_pfpg']);
  let newDir;
  if (col === curSortCol) {{
    newDir = curSortDir === 'desc' ? 'asc' : 'desc';
  }} else {{
    newDir = type === 'str' ? 'asc' : (lowBetter.has(col) ? 'asc' : 'desc');
  }}
  const _fsPool = activeSeason === '1617' ? TEAM_DATA_1617 : activeSeason === '1718' ? TEAM_DATA_1718 : activeSeason === '1819' ? TEAM_DATA_1819 : activeSeason === '1920' ? TEAM_DATA_1920 : activeSeason === '2122' ? TEAM_DATA_2021 : activeSeason === '2223' ? TEAM_DATA_2022 : activeSeason === '2324' ? TEAM_DATA_2023 : activeSeason === '2425' ? TEAM_DATA_2024 : activeSeason === '2526' ? TEAM_DATA_2025 : TEAM_DATA;
  const FS_COLS = new Set(['gp','record','conf']);
  activeTeamData.sort((a, b) => {{
    const fa = _fsPool.find(d => d.team === a.team) || a;
    const fb = _fsPool.find(d => d.team === b.team) || b;
    let va = FS_COLS.has(col) ? fa[col] : a[col];
    let vb = FS_COLS.has(col) ? fb[col] : b[col];
    if (type === 'rec') {{ va = parseWins(va); vb = parseWins(vb); return newDir === 'asc' ? va - vb : vb - va; }}
    if (type === 'str') {{ va = (va||'').toLowerCase(); vb = (vb||'').toLowerCase(); return newDir === 'asc' ? va.localeCompare(vb) : vb.localeCompare(va); }}
    return newDir === 'asc' ? va - vb : vb - va;
  }});
  return newDir;
}}

function doBasicSort(col, type) {{
  basicSortDir = _basicSortHelper(col, type, basicSortCol, basicSortDir);
  basicSortCol = col;
  document.querySelectorAll('#team-basic-leaderboard thead th').forEach(th => {{
    th.classList.remove('active','asc','desc');
    if (th.dataset.col === col) th.classList.add('active', basicSortDir);
  }});
  renderTeamsBasic(getFilteredTeams());
}}

function doBasicDefSort(col, type) {{
  basicDefSortDir = _basicSortHelper(col, type, basicDefSortCol, basicDefSortDir);
  basicDefSortCol = col;
  document.querySelectorAll('#team-basic-defense-leaderboard thead th').forEach(th => {{
    th.classList.remove('active','asc','desc');
    if (th.dataset.col === col) th.classList.add('active', basicDefSortDir);
  }});
  renderTeamsBasicDefense(getFilteredTeams());
}}

function renderTeamsAdvOffense(data) {{
  const tb = document.getElementById('team-adv-offense-tbody');
  if (!tb) return;
  tb.innerHTML = '';
  const colRanks = buildColRanks();
  const rk = (col, team) => {{ const r = colRanks[col]?.[team]; return r ? `<span style="font-size:0.65rem;color:#8b95a3;margin-left:3px;vertical-align:middle">${{r}}</span>` : ''; }};
  const _fsPool = activeSeason === '1617' ? TEAM_DATA_1617 : activeSeason === '1718' ? TEAM_DATA_1718 : activeSeason === '1819' ? TEAM_DATA_1819 : activeSeason === '1920' ? TEAM_DATA_1920 : activeSeason === '2122' ? TEAM_DATA_2021 : activeSeason === '2223' ? TEAM_DATA_2022 : activeSeason === '2324' ? TEAM_DATA_2023 : activeSeason === '2425' ? TEAM_DATA_2024 : activeSeason === '2526' ? TEAM_DATA_2025 : TEAM_DATA;
  data.forEach((t, i) => {{
    const fs = _fsPool.find(d => d.team === t.team) || t;
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td>${{i + 1}}</td>
      <td style="text-align:left;font-weight:700">${{teamPageLink(t.team)}}</td>
      <td>${{fs.gp}}</td>
      <td>${{Number(t.ortg).toFixed(1)}}${{rk('ortg',t.team)}}</td>
      <td>${{Number(t.ts_pct).toFixed(1)}}${{rk('ts_pct',t.team)}}</td>
      <td>${{Number(t.twop).toFixed(1)}}${{rk('twop',t.team)}}</td>
      <td>${{Number(t.tpp).toFixed(1)}}${{rk('tpp',t.team)}}</td>
      <td>${{Number(t.ftp).toFixed(1)}}${{rk('ftp',t.team)}}</td>
      <td>${{Number(t.ast_pct || 0).toFixed(1)}}${{rk('ast_pct',t.team)}}</td>
      <td>${{Number(t.ast_ratio || 0).toFixed(1)}}${{rk('ast_ratio',t.team)}}</td>
      <td>${{Number(t.tov_pct).toFixed(1)}}${{rk('tov_pct',t.team)}}</td>
      <td>${{Number(t.ast_tov || 0).toFixed(2)}}${{rk('ast_tov',t.team)}}</td>
      <td>${{t.nst_pct != null ? Number(t.nst_pct).toFixed(1) + rk('nst_pct',t.team) : '<span style="color:#bbb">—</span>'}}</td>
      <td>${{Number(t.oreb_pct).toFixed(1)}}${{rk('oreb_pct',t.team)}}</td>
      <td>${{Number(t.ft_rate).toFixed(1)}}${{rk('ft_rate',t.team)}}</td>
      <td>${{Number(t.tpa_pct).toFixed(1)}}${{rk('tpa_pct',t.team)}}</td>
      <td>${{Number(t.tempo).toFixed(1)}}${{rk('tempo',t.team)}}</td>
    `;
    applyTeamStatsRowColor(tr, t.team);
    tb.appendChild(tr);
  }});
}}

function doAdvOffSort(col, type) {{
  const lowBetter = new Set(['tov_pct', 'nst_pct']);
  let newDir;
  if (col === advOffSortCol) {{
    newDir = advOffSortDir === 'desc' ? 'asc' : 'desc';
  }} else {{
    newDir = type === 'str' ? 'asc' : (lowBetter.has(col) ? 'asc' : 'desc');
  }}
  advOffSortDir = newDir;
  advOffSortCol = col;
  const _fsPool = activeSeason === '1617' ? TEAM_DATA_1617 : activeSeason === '1718' ? TEAM_DATA_1718 : activeSeason === '1819' ? TEAM_DATA_1819 : activeSeason === '1920' ? TEAM_DATA_1920 : activeSeason === '2122' ? TEAM_DATA_2021 : activeSeason === '2223' ? TEAM_DATA_2022 : activeSeason === '2324' ? TEAM_DATA_2023 : activeSeason === '2425' ? TEAM_DATA_2024 : activeSeason === '2526' ? TEAM_DATA_2025 : TEAM_DATA;
  activeTeamData.sort((a, b) => {{
    const fa = _fsPool.find(d => d.team === a.team) || a;
    const fb = _fsPool.find(d => d.team === b.team) || b;
    let va = col === 'gp' ? fa[col] : a[col];
    let vb = col === 'gp' ? fb[col] : b[col];
    if (type === 'str') {{ va = (va||'').toLowerCase(); vb = (vb||'').toLowerCase(); return newDir === 'asc' ? va.localeCompare(vb) : vb.localeCompare(va); }}
    return newDir === 'asc' ? va - vb : vb - va;
  }});
  document.querySelectorAll('#team-adv-offense-leaderboard thead th').forEach(th => {{
    th.classList.remove('active','asc','desc');
    if (th.dataset.col === col) th.classList.add('active', newDir);
  }});
  renderTeamsAdvOffense(getFilteredTeams());
}}

function renderTeamsAdvDefense(data) {{
  const tb = document.getElementById('team-adv-defense-tbody');
  if (!tb) return;
  tb.innerHTML = '';
  const colRanks = buildColRanks();
  const rk = (col, team) => {{ const r = colRanks[col]?.[team]; return r ? `<span style="font-size:0.65rem;color:#8b95a3;margin-left:3px;vertical-align:middle">${{r}}</span>` : ''; }};
  const _fsPool = activeSeason === '1617' ? TEAM_DATA_1617 : activeSeason === '1718' ? TEAM_DATA_1718 : activeSeason === '1819' ? TEAM_DATA_1819 : activeSeason === '1920' ? TEAM_DATA_1920 : activeSeason === '2122' ? TEAM_DATA_2021 : activeSeason === '2223' ? TEAM_DATA_2022 : activeSeason === '2324' ? TEAM_DATA_2023 : activeSeason === '2425' ? TEAM_DATA_2024 : activeSeason === '2526' ? TEAM_DATA_2025 : TEAM_DATA;
  data.forEach((t, i) => {{
    const fs = _fsPool.find(d => d.team === t.team) || t;
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td>${{i + 1}}</td>
      <td style="text-align:left;font-weight:700">${{teamPageLink(t.team)}}</td>
      <td>${{fs.gp}}</td>
      <td>${{Number(t.drtg).toFixed(1)}}${{rk('drtg',t.team)}}</td>
      <td>${{__n1(t.opp_ts_pct)}}${{rk('opp_ts_pct',t.team)}}</td>
      <td>${{__n1(t.opp_twop)}}${{rk('opp_twop',t.team)}}</td>
      <td>${{__n1(t.opp_tpp)}}${{rk('opp_tpp',t.team)}}</td>
      <td>${{__n1(t.opp_ftp)}}${{rk('opp_ftp',t.team)}}</td>
      <td>${{__n1(t.opp_ast_pct)}}${{rk('opp_ast_pct',t.team)}}</td>
      <td>${{__n1(t.opp_tov_pct)}}${{rk('opp_tov_pct',t.team)}}</td>
      <td>${{__n1(t.stl_pct)}}${{rk('stl_pct',t.team)}}</td>
      <td>${{__n1(t.blk_pct)}}${{rk('blk_pct',t.team)}}</td>
      <td>${{__n1(t.hkm_pct)}}${{rk('hkm_pct',t.team)}}</td>
      <td>${{__n1(t.dreb_pct)}}${{rk('dreb_pct',t.team)}}</td>
      <td>${{__n1(t.opp_ft_rate)}}${{rk('opp_ft_rate',t.team)}}</td>
      <td>${{__n1(t.opp_tpa_pct)}}${{rk('opp_tpa_pct',t.team)}}</td>
      <td>${{t.pf_unreliable ? '<span style="color:#666">--</span>' : (Number(t.pf_eff || 0).toFixed(2) + rk('pf_eff',t.team))}}</td>
    `;
    applyTeamStatsRowColor(tr, t.team);
    tb.appendChild(tr);
  }});
}}

function doAdvDefSort(col, type) {{
  const lowBetter = new Set(['drtg','pf_total','pfpg','opp_ts_pct','opp_twop','opp_tpp','opp_ftp','opp_ast_pct','opp_ft_rate','opp_tpa_pct']);
  let newDir;
  if (col === advDefSortCol) {{
    newDir = advDefSortDir === 'desc' ? 'asc' : 'desc';
  }} else {{
    newDir = type === 'str' ? 'asc' : (lowBetter.has(col) ? 'asc' : 'desc');
  }}
  advDefSortDir = newDir;
  advDefSortCol = col;
  const _fsPool = activeSeason === '1617' ? TEAM_DATA_1617 : activeSeason === '1718' ? TEAM_DATA_1718 : activeSeason === '1819' ? TEAM_DATA_1819 : activeSeason === '1920' ? TEAM_DATA_1920 : activeSeason === '2122' ? TEAM_DATA_2021 : activeSeason === '2223' ? TEAM_DATA_2022 : activeSeason === '2324' ? TEAM_DATA_2023 : activeSeason === '2425' ? TEAM_DATA_2024 : activeSeason === '2526' ? TEAM_DATA_2025 : TEAM_DATA;
  const PF_COLS = new Set(['pf_total','pfpg','pf_eff','stl_pf','blk_pf']);
  activeTeamData.sort((a, b) => {{
    if (PF_COLS.has(col)) {{
      if (a.pf_unreliable && !b.pf_unreliable) return 1;
      if (!a.pf_unreliable && b.pf_unreliable) return -1;
    }}
    const fa = _fsPool.find(d => d.team === a.team) || a;
    const fb = _fsPool.find(d => d.team === b.team) || b;
    let va = col === 'gp' ? fa[col] : a[col];
    let vb = col === 'gp' ? fb[col] : b[col];
    if (type === 'str') {{ va = (va||'').toLowerCase(); vb = (vb||'').toLowerCase(); return newDir === 'asc' ? va.localeCompare(vb) : vb.localeCompare(va); }}
    return newDir === 'asc' ? va - vb : vb - va;
  }});
  document.querySelectorAll('#team-adv-defense-leaderboard thead th').forEach(th => {{
    th.classList.remove('active','asc','desc');
    if (th.dataset.col === col) th.classList.add('active', newDir);
  }});
  renderTeamsAdvDefense(getFilteredTeams());
}}

// ─── Miscellaneous (Game Attribute Rankings) ──────────────────────
const SL_TABS = [
  {{ id: 'dominance', label: 'Dominance' }},
  {{ id: 'upsets',    label: 'Upsets' }},
  {{ id: 'tension',   label: 'Tension' }},
  {{ id: 'busts',     label: 'Busts' }},
  {{ id: 'excitement', label: 'Excitement', pbp: true }},
  {{ id: 'minwp',     label: 'Min WP', pbp: true }},
  {{ id: 'maxdef',    label: 'Max Deficit', pbp: true }},
  {{ id: 'window',    label: 'Window', pbp: true }},
  {{ id: 'runs',      label: 'Kills', pbp: true }},
  {{ id: 'records',   label: 'Records' }},
  {{ id: 'height',    label: 'Height' }},
  {{ id: 'wab',       label: 'WAB' }},
  {{ id: 'rate',      label: 'Rate' }},
  {{ id: 'tiers',     label: 'Tiers' }},
  {{ id: 'quads',     label: 'Quads' }},
  {{ id: 'trank',     label: 'T-Rank' }},
  {{ id: 'rpi',       label: 'RPI' }},
  {{ id: 'trends',    label: 'Trends' }},
  {{ id: 'conf',      label: 'Conferences' }},
];
// The play-by-play attributes (KenPom's, the teams assumed equal) start with 2026-27: its Tension and Dominance
// come from the play-by-play and the pbp tabs show; past seasons are kept as they were.
const SL_PBP_SEASON = '2627';
function slPbpSeason() {{ return activeSeason === SL_PBP_SEASON; }}
const SL_GAME_TABS = ['dominance', 'upsets', 'tension', 'busts', 'excitement', 'minwp', 'maxdef', 'window'];
let slInitialized = false;
let slActiveTab = 'dominance';
let slFanmatchDates = [];
let slFanmatchIdx = 0;

function activeStorylines() {{
  if (activeSeason === '1617') return STORYLINES_1617;
  if (activeSeason === '1718') return STORYLINES_1718;
  if (activeSeason === '1819') return STORYLINES_1819;
  if (activeSeason === '1920') return STORYLINES_1920;
  if (activeSeason === '2122') return STORYLINES_2021;
  if (activeSeason === '2223') return STORYLINES_2022;
  if (activeSeason === '2324') return STORYLINES_2023;
  if (activeSeason === '2425') return STORYLINES_2024;
  if (activeSeason === '2526') return STORYLINES_2025;
  return STORYLINES;
}}

function slReinit() {{
  if (!slInitialized) return;
  SL_GAME_TABS.forEach(slRenderTab);
  slRenderHeight();
  slInitFanmatch();
  if (!slPbpSeason() && (SL_TABS.find(t => t.id === slActiveTab) || {{}}).pbp) slActiveTab = 'dominance';
  slRenderWab(slWabRegion || 'North');
  slRenderRate(activeSeason);
  slRenderTiers('All');
  slRenderQuads();
  slRenderTrank();
  slRenderRpi();
  slBuildTrendsTeamList();
  slRenderTrends();
  slRenderConf();
  const tabInfo = SL_TABS.find(t => t.id === slActiveTab);
  slSwitchTab(slActiveTab, tabInfo ? tabInfo.label : slActiveTab);
}}

function slBuildNav() {{
  const nav = document.getElementById('sl-nav');
  if (!nav) return;
  const tabs = SL_TABS.filter(t => !t.pbp || slPbpSeason());
  nav.innerHTML = tabs.map((t, i) => {{
    const sep = i < tabs.length - 1 ? '<span class="sl-nav-sep">&middot;</span>' : '';
    const cls = t.id === slActiveTab ? 'sl-active' : '';
    return `<a class="${{cls}}" onclick="slSwitchTab('${{t.id}}','${{t.label}}')">${{t.label}}</a>${{sep}}`;
  }}).join('');
}}

function slInitOnce() {{
  if (slInitialized) return;
  slInitialized = true;
  slBuildNav();
  const sl = activeStorylines();
  if (sl && sl.dominant_wins) {{
    SL_GAME_TABS.forEach(slRenderTab);
    slInitFanmatch();
  }}
  slRenderHeight();
  slRenderRuns();
  slRenderWab(slWabRegion || 'North');
  slRenderRate(activeSeason);
  slRenderTiers('All');
  slRenderQuads();
  slRenderTrank();
  slRenderRpi();
  slBuildTrendsTeamList();
  slRenderConf();
}}

function slSwitchTab(tab, label) {{
  slActiveTab = tab;
  if (tab !== 'hof') document.body.classList.remove('hof-on');
  slBuildNav();
  document.querySelectorAll('.sl-tab-content').forEach(d => d.style.display = 'none');
  document.getElementById('sl-tab-' + tab).style.display = 'block';
  const title = document.getElementById('sl-page-title');
  const countEl = document.getElementById('sl-game-count');
  if (title) {{
    if (tab === 'wab') {{
      const wabYr = activeSeason === '1617' ? '2016-17' : activeSeason === '1718' ? '2017-18' : activeSeason === '1819' ? '2018-19' : activeSeason === '1920' ? '2019-20' : activeSeason === '2122' ? '2021-22' : activeSeason === '2223' ? '2022-23' : activeSeason === '2324' ? '2023-24' : activeSeason === '2425' ? '2024-25' : activeSeason === '2526' ? '2025-26' : '2026-27';
      title.textContent = wabYr + ' Wins Above Bubble';
      if (countEl) countEl.style.display = 'none';
    }} else if (tab === 'rate') {{
      const yr = activeSeason === '1617' ? '2016-17' : activeSeason === '1718' ? '2017-18' : activeSeason === '1819' ? '2018-19' : activeSeason === '1920' ? '2019-20' : activeSeason === '2122' ? '2021-22' : activeSeason === '2223' ? '2022-23' : activeSeason === '2324' ? '2023-24' : activeSeason === '2425' ? '2024-25' : activeSeason === '2526' ? '2025-26' : '2026-27';
      title.textContent = yr + ' Relative Ratings (O-Rate / D-Rate / Net)';
      if (countEl) countEl.style.display = 'none';
    }} else if (tab === 'records') {{
      title.textContent = 'Records';
      if (countEl) countEl.style.display = 'none';
      rbInit();
    }} else if (tab === 'hof') {{
      title.textContent = 'Hall of Fame';
      if (countEl) countEl.style.display = 'none';
      hofInit();
    }} else if (tab === 'runs') {{
      title.textContent = '2026-27 Kill Shots and Kills';
      if (countEl) countEl.style.display = 'none';
      slRenderRuns();
    }} else if (tab === 'height') {{
      title.textContent = '2025-26 Average Roster Height';
      if (countEl) countEl.style.display = 'none';
      slRenderHeight();
    }} else if (tab === 'tiers') {{
      const tiersYr = activeSeason === '1617' ? '2016-17' : activeSeason === '1718' ? '2017-18' : activeSeason === '1819' ? '2018-19' : activeSeason === '1920' ? '2019-20' : activeSeason === '2122' ? '2021-22' : activeSeason === '2223' ? '2022-23' : activeSeason === '2324' ? '2023-24' : activeSeason === '2425' ? '2024-25' : activeSeason === '2526' ? '2025-26' : '2026-27';
      title.textContent = tiersYr + ' Tier Records (KenPom Location-Adjusted)';
      if (countEl) countEl.style.display = 'none';
      slRenderTiers('All');
    }} else if (tab === 'quads') {{
      const quadsYr = activeSeason === '1617' ? '2016-17' : activeSeason === '1718' ? '2017-18' : activeSeason === '1819' ? '2018-19' : activeSeason === '1920' ? '2019-20' : activeSeason === '2122' ? '2021-22' : activeSeason === '2223' ? '2022-23' : activeSeason === '2324' ? '2023-24' : activeSeason === '2425' ? '2024-25' : activeSeason === '2526' ? '2025-26' : '2026-27';
      title.textContent = quadsYr + ' Quadrant Records (NCAA-style, scaled for 100 teams)';
      if (countEl) countEl.style.display = 'none';
      slRenderQuads();
    }} else if (tab === 'trank') {{
      const trankYr = activeSeason === '1617' ? '2016-17' : activeSeason === '1718' ? '2017-18' : activeSeason === '1819' ? '2018-19' : activeSeason === '1920' ? '2019-20' : activeSeason === '2122' ? '2021-22' : activeSeason === '2223' ? '2022-23' : activeSeason === '2324' ? '2023-24' : activeSeason === '2425' ? '2024-25' : activeSeason === '2526' ? '2025-26' : '2026-27';
      title.textContent = trankYr + ' T-Rank — Barthag (Bart Torvik Style)';
      if (countEl) countEl.style.display = 'none';
      slRenderTrank();
    }} else if (tab === 'trends') {{
      title.textContent = 'Year-over-Year Stat Trends';
      if (countEl) countEl.style.display = 'none';
      slRenderTrends();
    }} else if (tab === 'conf') {{
      const confYr = activeSeason === '1617' ? '2016-17' : activeSeason === '1718' ? '2017-18' : activeSeason === '1819' ? '2018-19' : activeSeason === '1920' ? '2019-20' : activeSeason === '2122' ? '2021-22' : activeSeason === '2223' ? '2022-23' : activeSeason === '2324' ? '2023-24' : activeSeason === '2425' ? '2024-25' : activeSeason === '2526' ? '2025-26' : '2026-27';
      title.textContent = confYr + ' Conference Four Factors';
      if (countEl) countEl.style.display = 'none';
      slRenderConf();
    }} else {{
      const slYr = activeSeason === '1617' ? '2016-17' : activeSeason === '1718' ? '2017-18' : activeSeason === '1819' ? '2018-19' : activeSeason === '1920' ? '2019-20' : activeSeason === '2122' ? '2021-22' : activeSeason === '2223' ? '2022-23' : activeSeason === '2324' ? '2023-24' : activeSeason === '2425' ? '2024-25' : activeSeason === '2526' ? '2025-26' : '2026-27';
      title.textContent = slYr + ' game attribute rankings (' + (label || tab) + ')';
      if (countEl) {{
        const _sl = activeStorylines();
        const pbpTab = slPbpSeason() && ['dominance', 'tension', 'excitement', 'minwp', 'maxdef', 'window'].includes(tab);
        const n = (pbpTab ? _sl.pbp_games : _sl.games_in_system) || 0;
        countEl.textContent = n + ' game' + (n === 1 ? '' : 's') + (pbpTab ? ' with play-by-play' : ' played');
        countEl.style.display = 'block';
      }}
    }}
  }}
}}

let slTiersRegion = 'All';
let slTiersSortKey = 'combined_pct';
let slTiersSortAsc = false;

function slSortTiers(key) {{
  if (slTiersSortKey === key) {{ slTiersSortAsc = !slTiersSortAsc; }}
  else {{ slTiersSortKey = key; slTiersSortAsc = (key === 'team' || key === 'conference'); }}
  slRenderTiers('All');
}}

function _parseRec(s) {{
  if (!s) return {{ w: 0, l: 0, gp: 0 }};
  const m = s.match(/^(\\d+)-(\\d+)$/);
  if (!m) return {{ w: 0, l: 0, gp: 0 }};
  return {{ w: parseInt(m[1]), l: parseInt(m[2]), gp: parseInt(m[1]) + parseInt(m[2]) }};
}}

// Misc -> Kills (pbp_runs.py): per team, games with play-by-play only.
let slRunsSortKey = 'ks_pg', slRunsSortAsc = false;
function slSortRuns(key) {{
  if (slRunsSortKey === key) slRunsSortAsc = !slRunsSortAsc;
  else {{ slRunsSortKey = key; slRunsSortAsc = (key === 'team' || key === 'conference' || key === 'ks_a' || key === 'ks_a_pg' || key === 'kills_a' || key === 'kills_a_pg'); }}
  slRenderRuns();
}}
// ─── Hall of Fame (hall_of_fame.py -> season_data/hof.js; the page is hof.html, shown in a frame sized to it) ───
// The Hall of Fame takes the whole page but the sidebar (body.hof-on): the season row, the Misc tab list and the title
// hide; the sidebar's Miscellaneous (or any view) brings them back.
(function () {{
  const sv = showView;
  showView = function (v) {{
    document.body.classList.remove('hof-on');
    document.getElementById('btn-hof').classList.remove('active');
    // leaving the Hall: the Misc tab it sat in goes back to Dominance, so a season switch elsewhere doesn't reopen it
    if (v !== 'storylines' && slActiveTab === 'hof') slActiveTab = 'dominance';
    sv.apply(this, arguments);
    if (v === 'storylines' && slActiveTab === 'hof') slSwitchTab('dominance', 'Dominance');
  }};
}})();
// Sidebar -> Hall of Fame (its own entry under Miscellaneous; shown in the Misc view's hidden 'hof' tab)
function openHof() {{
  showView('storylines');
  slSwitchTab('hof', 'Hall of Fame');
  document.getElementById('btn-storylines').classList.remove('active');
  document.getElementById('btn-hof').classList.add('active');
  const lab = document.getElementById('mob-view');
  if (lab) lab.textContent = 'Hall of Fame';
  if (typeof toggleNav === 'function') toggleNav(false);
  window.scrollTo(0, 0);
}}
function hofInit() {{
  const slv = document.getElementById('storylines-view');
  if (slv && getComputedStyle(slv).display === 'none') return;     // only while the Hall is the page showing
  document.body.classList.add('hof-on');
  const f = document.getElementById('hof-frame');
  if (!f.src) f.src = 'hof.html' + __sdv('season_data/hof.js');
}}
window.addEventListener('message', e => {{
  if (e.data && e.data.hofHeight) document.getElementById('hof-frame').style.height = (e.data.hofHeight + 20) + 'px';
}});
// ─── Record Book (record_book.py; season_data/records_*.js) ───
let rbGroup = 'Individual · Single game';
function rbInit() {{
  const body = document.getElementById('rb-body');
  if (!RB_META) body.innerHTML = '<div style="padding:20px;color:#888">Loading records…</div>';
  ensureRecords('', () => {{
    const sel = document.getElementById('rb-team');
    if (!sel.options.length) {{
      sel.innerHTML = '<option value="">Statewide</option>' + Object.keys(RB_META.teams).sort().map(t => `<option>${{t}}</option>`).join('');
      document.getElementById('rb-period').innerHTML = RB_META.periods.slice().reverse().map(p => p === 'all' ? '' : `<option value="${{p}}">${{p}}</option>`).join('');
      document.getElementById('rb-period').insertAdjacentHTML('afterbegin', '<option value="all" selected>All-time (2016-17 on)</option>');
    }}
    rbRender();
  }});
}}
function rbSeasonOf(x) {{                 // '2/18/2026' -> '2025-26'
  const m = typeof x === 'string' ? x.split('/') : [];
  if (m.length !== 3) return null;
  const y = +m[2] - (+m[0] < 7 ? 1 : 0);
  return y + '-' + String(y + 1).slice(-2);
}}
function rbFmt(cat, v) {{
  if (cat.includes('pct_') || cat === 'tspg_winpct') return v.toFixed(1) + '%';
  if (cat.startsWith('ipg_') || cat.startsWith('icpg_') || cat.startsWith('tspg_')) return (cat === 'tspg_margin' && v > 0 ? '+' : '') + v.toFixed(1);
  if (cat === 'tg_margin') return '+' + v;
  return String(v);
}}
// columns per group: [header, value of row r]
function rbCols(cat, state) {{
  const p = cat.slice(0, cat.indexOf('_')), T = state ? [['Team', r => r[2]]] : [];
  if (p === 'ig') return [['Player', r => '<b>' + r[1] + '</b>'], ...T, ['Opponent', r => r[3]], ['Date', r => r[4]]];
  if (p === 'is' || p === 'ipg' || p === 'ipct') return [['Player', r => '<b>' + r[1] + '</b>'], ...T, ['Season', r => r[3]], ['G', r => r[4]], ...(p === 'ipct' ? [['M-A', r => r[5]]] : [])];
  if (p === 'ic' || p === 'icpg' || p === 'icpct') return [['Player', r => '<b>' + r[1] + '</b>'], ...T, ['Seasons', r => r[3]], ['G', r => r[4]], ...(p === 'icpct' ? [['M-A', r => r[5]]] : [])];
  if (p === 'tg') return [...(state ? [['Team', r => '<b>' + r[1] + '</b>']] : []), ['Opponent', r => r[2]], ['Date', r => r[3]], ['Score', r => r[4]]];
  return [...(state ? [['Team', r => '<b>' + r[1] + '</b>']] : []), ['Season', r => r[2]], ['Record', r => r[3]]];
}}
function rbRender() {{
  if (!RB_META) return;
  const tm = document.getElementById('rb-team').value, state = !tm, per = document.getElementById('rb-period').value;
  {{ // records set in the last 14 days (this team's, or all of them statewide)
    const now = Date.now(), recent = __recEntries(r => {{ const [m, d, y] = r[0].split('/').map(Number);
      return now - new Date(y, m - 1, d).getTime() <= 14 * 864e5 && (state || r[6] === tm)
        && r[2].startsWith(rbGroup.startsWith('Team') ? 'tg_' : 'ig_'); }});   // the group's kind only
    document.getElementById('rb-new').innerHTML = recent.length ? '<div style="margin:0 8px 12px;padding:10px 14px;border:1px solid #e6c76a;background:#fffaf0;border-radius:8px;font-size:0.82rem"><div style="font-weight:700;margin-bottom:4px">New records · last 14 days · ' + (rbGroup.startsWith('Team') ? 'team' : 'individual') + '</div>'
      + recent.map(e => __recLine(e, true)).join('') + '</div>' : '';
  }}
  const groups = [...new Set(RB_META.cats.map(c => c[1]))].filter(g => per === 'all' || (!g.includes('Career') && (state || !g.startsWith('Team · Season'))));
  if (!groups.includes(rbGroup)) rbGroup = groups[0];
  document.getElementById('rb-groups').innerHTML = groups.map(g => `<button data-g="${{g}}" class="${{g === rbGroup ? 'on' : ''}}" onclick="rbGroup=this.dataset.g;rbRender()">${{g}}</button>`).join('');
  ensureRecords(tm, () => {{
    const cur = RB_META.periods[RB_META.periods.length - 1];
    const src = ((RECORDS[tm] || {{}}).lists || {{}})[per] || {{}};
    const cards = RB_META.cats.filter(c => c[1] === rbGroup).map(([cat, , label]) => {{
      const rows = src[cat] || [];
      if (!rows.length) return '';
      const cols = rbCols(cat, state).filter(c => per === 'all' || c[0] !== 'Season');
      let rank = 0, prev = null;
      const trs = rows.map((r, i) => {{
        if (r[0] !== prev) {{ rank = i + 1; prev = r[0]; }}
        const isCur = per === 'all' && r.some(x => x === cur || rbSeasonOf(x) === cur);
        return `<tr class="${{isCur ? 'rb-cur' : ''}}"><td class="rb-n">${{rank}}</td><td class="rb-v">${{rbFmt(cat, r[0])}}</td>${{cols.map(c => `<td>${{c[1](r)}}</td>`).join('')}}</tr>`;
      }}).join('');
      const dub = /_(TO|PF)$/.test(cat) && !cat.includes('_low_'); return `<div class="rb-card${{dub ? ' rb-dub' : ''}}"><h4>${{label}}${{dub ? ' <span class="rb-dubl">DUBIOUS</span>' : ''}}</h4><table><thead><tr><th class="rb-n">#</th><th class="rb-v">Stat</th>${{cols.map(c => `<th>${{c[0]}}</th>`).join('')}}</tr></thead><tbody>${{trs}}</tbody></table></div>`;
    }}).join('');
    document.getElementById('rb-body').innerHTML = cards || '<div style="padding:20px;color:#888">No records for this choice.</div>';
  }});
}}

function slRenderRuns() {{
  const body = document.getElementById('sl-body-runs');
  if (!body) return;
  const conf = {{}}; (TEAM_DATA || []).forEach(t => {{ conf[t.team] = t.conference || ''; }});
  const rows = Object.entries(RUNS_DATA || {{}}).filter(([, o]) => o.g > 0).map(([team, o]) => ({{
    team, conference: conf[team] || '', g: o.g, ks: o.ks, ks_a: o.ks_a, kills: o.kills, kills_a: o.kills_a,
    ks_pg: o.ks / o.g, ks_a_pg: o.ks_a / o.g, kills_pg: o.kills / o.g, kills_a_pg: o.kills_a / o.g,
    stop_pct: o.poss_d ? 100 * o.stops / o.poss_d : null }}));
  if (!rows.length) {{ body.innerHTML = '<tr><td colspan="13" style="text-align:center;color:#555;padding:24px">No play-by-play yet</td></tr>'; return; }}
  const k = slRunsSortKey === 'rank' ? 'ks_pg' : slRunsSortKey;
  rows.sort((a, b) => {{
    const av = a[k], bv = b[k];
    const c = typeof av === 'string' ? av.localeCompare(bv) : (av == null ? -1e9 : av) - (bv == null ? -1e9 : bv);
    return (slRunsSortAsc ? c : -c) || a.team.localeCompare(b.team);
  }});
  const f1 = v => v.toFixed(1), td = (v, x) => `<td class="sl-th-r" style="${{x || ''}}">${{v}}</td>`;
  body.innerHTML = rows.map((r, i) => {{
    const bg = r.team === 'Moorpark' ? 'background:#ffe599;' : '';
    return `<tr>${{td(i + 1, bg + 'color:#888;font-size:0.8rem')}}<td style="${{bg}}">${{teamPageLink(r.team, 'color:#000;text-decoration:none;font-weight:600')}}</td><td style="${{bg}}color:#555;font-size:0.82rem">${{r.conference}}</td>`
      + td(r.g, bg) + td(r.ks, bg) + td(f1(r.ks_pg), bg + 'font-weight:700') + td(r.ks_a, bg) + td(f1(r.ks_a_pg), bg)
      + td(r.kills, bg) + td(f1(r.kills_pg), bg + 'font-weight:700') + td(r.kills_a, bg) + td(f1(r.kills_a_pg), bg)
      + td(r.stop_pct == null ? '—' : r.stop_pct.toFixed(1) + '%', bg) + '</tr>';
  }}).join('');
}}

let slHeightSortKey = 'avg_height';
let slHeightSortAsc = false;

function slSortHeight(key) {{
  if (slHeightSortKey === key) {{ slHeightSortAsc = !slHeightSortAsc; }}
  else {{
    slHeightSortKey = key;
    slHeightSortAsc = (key === 'team' || key === 'conference');
  }}
  slRenderHeight();
}}

function slHeightSortVal(r, key) {{
  if (key === 'rank') return r.rank || 9999;
  if (key === 'team') return (r.team || '').toLowerCase();
  if (key === 'conference') return (r.conference || '').toLowerCase();
  if (key === 'avg_height') return r.avg_inches == null ? -9999 : Number(r.avg_inches);
  if (key === 'avg_guard_height') return r.avg_guard_inches == null ? -9999 : Number(r.avg_guard_inches);
  if (key === 'avg_forward_height') return r.avg_forward_inches == null ? -9999 : Number(r.avg_forward_inches);
  if (key === 'range') {{
    const minVal = r.min_inches == null ? -9999 : Number(r.min_inches);
    const maxVal = r.max_inches == null ? -9999 : Number(r.max_inches);
    return maxVal * 100 + minVal;
  }}
  const v = r[key];
  return v == null ? -9999 : Number(v);
}}

function slRenderHeight() {{
  const body = document.getElementById('sl-body-height');
  if (!body) return;
  const ranked = (HEIGHT_DATA && HEIGHT_DATA.ranked) ? HEIGHT_DATA.ranked : [];
  const missing = (HEIGHT_DATA && HEIGHT_DATA.missing) ? HEIGHT_DATA.missing : [];
  if (!ranked.length && !missing.length) {{
    body.innerHTML = '<tr><td colspan="13" style="text-align:center;color:#555;padding:24px">No height data available</td></tr>';
    return;
  }}
  const sorted = ranked.slice().sort((a, b) => {{
    const av = slHeightSortVal(a, slHeightSortKey);
    const bv = slHeightSortVal(b, slHeightSortKey);
    let cmp;
    if (typeof av === 'string' || typeof bv === 'string') {{
      cmp = String(av).localeCompare(String(bv));
    }} else {{
      cmp = av - bv;
    }}
    if (cmp === 0) cmp = (a.rank || 9999) - (b.rank || 9999);
    return slHeightSortAsc ? cmp : -cmp;
  }});
  // The # is the team's place on the sorted column (biggest = 1): smallest-first counts down 80...1. Sorted by a
  // name (team, conference), the # stays the team's overall height rank.
  const byName = slHeightSortKey === 'rank' || (sorted.length && typeof slHeightSortVal(sorted[0], slHeightSortKey) === 'string');
  const place = i => byName ? null : (slHeightSortAsc ? sorted.length - i : i + 1);
  const rows = sorted.map((r, i) => {{
    const bg = r.team === 'Moorpark' ? 'background:#ffe599;' : '';
    const avg = Number(r.avg_inches || 0);
    const gAvg = r.avg_guard_inches == null ? null : Number(r.avg_guard_inches);
    const fAvg = r.avg_forward_inches == null ? null : Number(r.avg_forward_inches);
    const gScoring = r.guard_scoring_pct == null ? null : Number(r.guard_scoring_pct);
    const fScoring = r.forward_scoring_pct == null ? null : Number(r.forward_scoring_pct);
    const range = (r.min_height && r.max_height) ? r.min_height + '–' + r.max_height : '—';
    return `<tr>
      <td class="sl-th-r" style="${{bg}}color:#888;font-size:0.8rem">${{place(i) != null ? place(i) : (r.rank || i + 1)}}</td>
      <td style="${{bg}}">${{teamPageLink(r.team, 'color:#000;text-decoration:none;font-weight:600')}}</td>
      <td style="${{bg}}color:#555;font-size:0.82rem">${{r.conference || ''}}</td>
      <td class="sl-th-r" style="${{bg}}font-weight:700">${{avg.toFixed(2)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{r.avg_height || ''}}</td>
      <td class="sl-th-r" style="${{bg}}">${{gAvg == null ? '—' : gAvg.toFixed(2)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{r.avg_guard_height || '—'}}${{r.guard_players ? ` <span style="color:#777;font-size:0.72rem">(${{r.guard_players}})</span>` : ''}}</td>
      <td class="sl-th-r" style="${{bg}}">${{fAvg == null ? '—' : fAvg.toFixed(2)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{r.avg_forward_height || '—'}}${{r.forward_players ? ` <span style="color:#777;font-size:0.72rem">(${{r.forward_players}})</span>` : ''}}</td>
      <td class="sl-th-r" style="${{bg}}">${{gScoring == null ? '—' : gScoring.toFixed(1) + '%'}}</td>
      <td class="sl-th-r" style="${{bg}}">${{fScoring == null ? '—' : fScoring.toFixed(1) + '%'}}</td>
      <td class="sl-th-r" style="${{bg}}">${{r.players || 0}}</td>
      <td class="sl-th-r" style="${{bg}}color:#555;font-size:0.82rem">${{range}}</td>
    </tr>`;
  }});
  if (missing.length) {{
    rows.push(`<tr><td colspan="13" style="text-align:center;background:#eef2f7;color:#6b7684;font-size:0.78rem;font-weight:700">Missing height scrape</td></tr>`);
    missing.forEach(r => {{
      rows.push(`<tr>
        <td class="sl-th-r" style="color:#888;font-size:0.8rem">—</td>
        <td>${{teamPageLink(r.team, 'color:#000;text-decoration:none;font-weight:600')}}</td>
        <td style="color:#555;font-size:0.82rem">${{r.conference || ''}}</td>
        <td class="sl-th-r">—</td>
        <td class="sl-th-r">—</td>
        <td class="sl-th-r">—</td>
        <td class="sl-th-r">—</td>
        <td class="sl-th-r">—</td>
        <td class="sl-th-r">—</td>
        <td class="sl-th-r">—</td>
        <td class="sl-th-r">—</td>
        <td class="sl-th-r">0</td>
        <td class="sl-th-r">—</td>
      </tr>`);
    }});
  }}
  body.innerHTML = rows.join('');
}}

function slRenderTiers(region) {{
  const body = document.getElementById('sl-body-tiers');
  if (!body) return;
  const src = activeTeamData.filter(d => d.ortg > 0);
  const ranked = src.slice().sort((a,b) => b.net_rtg - a.net_rtg);
  const netRtgRanks = {{}};
  ranked.forEach((d, i) => {{ netRtgRanks[d.team] = i + 1; }});

  const _away = 50/90, _home = 50/20;
  let rows = src.map(t => {{
    const rank = netRtgRanks[t.team] || 999;
    let aw = 0, al = 0, bw = 0, bl = 0;
    (t.game_ratings || []).forEach(gr => {{
      const opp = gr.canonical_opponent || gr.opponent || '';
      const oppRank = netRtgRanks[opp];
      if (!oppRank) return;
      const loc = gr.location || '';
      const adj = loc === 'Away' ? oppRank * _away : loc === 'Home' ? oppRank * _home : oppRank;
      const res = gr.result || '';
      if (adj <= 15) {{ if (res === 'W') aw++; else if (res === 'L') al++; }}
      else if (adj <= 30) {{ if (res === 'W') bw++; else if (res === 'L') bl++; }}
    }});
    return {{ team: t.team, conference: t.conference || '', record: t.record || '', rank,
              aw, al, bw, bl,
              tier_a_rec: (aw + al > 0) ? aw + '-' + al : '',
              tier_b_rec: (bw + bl > 0) ? bw + '-' + bl : '',
              combined_pct: (aw + bw + al + bl > 0) ? (aw + bw) / (aw + bw + al + bl) : -1 }};
  }}).filter(Boolean);

  const k = slTiersSortKey;
  rows.sort((a, b) => {{
    let va, vb;
    if (k === 'rank') {{ va = a.rank; vb = b.rank; }}
    else if (k === 'team') {{ va = a.team.toLowerCase(); vb = b.team.toLowerCase(); }}
    else if (k === 'conference') {{ va = a.conference.toLowerCase(); vb = b.conference.toLowerCase(); }}
    else if (k === 'record') {{ va = _parseRec(a.record); vb = _parseRec(b.record); va = va.gp > 0 ? va.w / va.gp : -1; vb = vb.gp > 0 ? vb.w / vb.gp : -1; }}
    else if (k === 'tier_a_rec') {{ va = (a.aw + a.al > 0) ? a.aw / (a.aw + a.al) : -1; vb = (b.aw + b.al > 0) ? b.aw / (b.aw + b.al) : -1; }}
    else if (k === 'tier_b_rec') {{ va = (a.bw + a.bl > 0) ? a.bw / (a.bw + a.bl) : -1; vb = (b.bw + b.bl > 0) ? b.bw / (b.bw + b.bl) : -1; }}
    else if (k === 'combined_pct') {{ va = a.combined_pct; vb = b.combined_pct; }}
    else {{ va = 0; vb = 0; }}
    if (va < vb) return slTiersSortAsc ? -1 : 1;
    if (va > vb) return slTiersSortAsc ? 1 : -1;
    return 0;
  }});

  body.innerHTML = rows.map((r, i) => {{
    const bg = r.team === 'Moorpark' ? 'background:#ffe599;' : '';
    const aHtml = r.tier_a_rec ? `<span style="background:#c8960c;color:#fff;padding:1px 7px;border-radius:3px;font-size:0.78rem;font-weight:700">${{r.tier_a_rec}}</span>` : '<span style="color:#bbb">—</span>';
    const bHtml = r.tier_b_rec ? `<span style="background:#546e7a;color:#fff;padding:1px 7px;border-radius:3px;font-size:0.78rem;font-weight:700">${{r.tier_b_rec}}</span>` : '<span style="color:#bbb">—</span>';
    return `<tr>
      <td class="sl-th-r" style="${{bg}}color:#888;font-size:0.8rem">${{r.rank}}</td>
      <td style="${{bg}}">${{teamPageLink(r.team, 'color:#000;text-decoration:none;font-weight:600')}}</td>
      <td style="${{bg}}color:#555;font-size:0.82rem">${{r.conference}}</td>
      <td class="sl-th-r" style="${{bg}}">${{r.record}}</td>
      <td class="sl-th-r" style="${{bg}}">${{aHtml}}</td>
      <td class="sl-th-r" style="${{bg}}">${{bHtml}}</td>
      <td class="sl-th-r" style="${{bg}}font-weight:700">${{r.combined_pct >= 0 ? (r.combined_pct * 100).toFixed(1) + '%' : '<span style="color:#bbb">—</span>'}}</td>
    </tr>`;
  }}).join('');
}}

// ── Quadrant Records (NCAA-style, scaled) ────────────────────────────────────
let slQuadsSortKey = 'q1a';
let slQuadsSortAsc = false;

function slSortQuads(key) {{
  if (slQuadsSortKey === key) {{ slQuadsSortAsc = !slQuadsSortAsc; }}
  else {{ slQuadsSortKey = key; slQuadsSortAsc = (key === 'team' || key === 'conference' || key === 'rank'); }}
  slRenderQuads();
}}

function slRenderQuads() {{
  const body = document.getElementById('sl-body-quads');
  if (!body) return;
  const src = activeTeamData.filter(d => d.ortg > 0);
  const ranked = src.slice().sort((a, b) => b.net_rtg - a.net_rtg);
  const N = ranked.length;
  const netRanks = {{}};
  ranked.forEach((d, i) => {{ netRanks[d.team] = i + 1; }});

  // NCAA thresholds scaled proportionally: (NCAA cutoff / 353) * N
  // Q1A: H≤15, N≤25, A≤40   Q1: H≤30, N≤50, A≤75
  // Q2:  H≤75, N≤100, A≤135  Q3: H≤160, N≤200, A≤240
  function getQuad(oppRank, loc) {{
    const l = loc || 'Neutral';
    const tQ1A = {{ 'Home': N*15/353, 'Neutral': N*25/353, 'Away': N*40/353 }};
    const tQ1  = {{ 'Home': N*30/353, 'Neutral': N*50/353, 'Away': N*75/353 }};
    const tQ2  = {{ 'Home': N*75/353, 'Neutral': N*100/353, 'Away': N*135/353 }};
    const tQ3  = {{ 'Home': N*160/353, 'Neutral': N*200/353, 'Away': N*240/353 }};
    const th = (map) => map[l] != null ? map[l] : map['Neutral'];
    if (oppRank <= th(tQ1A)) return '1A';
    if (oppRank <= th(tQ1))  return '1';
    if (oppRank <= th(tQ2))  return '2';
    if (oppRank <= th(tQ3))  return '3';
    return '4';
  }}

  const rows = src.map(t => {{
    const netRank = netRanks[t.team] || 999;
    const rec   = {{ '1A': [0,0], '1': [0,0], '2': [0,0], '3': [0,0], '4': [0,0] }};
    const glist = {{ '1A': [],    '1': [],    '2': [],    '3': [],    '4': []    }};
    (t.game_ratings || []).forEach(gr => {{
      const opp = gr.canonical_opponent || gr.opponent || '';
      const oppRank = netRanks[opp];
      if (!oppRank) return;
      const q = getQuad(oppRank, gr.location);
      if (gr.result === 'W') rec[q][0]++;
      else if (gr.result === 'L') rec[q][1]++;
      glist[q].push({{ date: gr.date || '', opp: gr.opponent || opp, loc: gr.location || 'N', result: gr.result || '', ts: gr.team_score, os: gr.opponent_score }});
    }});
    // Q1 includes Q1A (cumulative); Q1+Q2 includes Q1A+Q1+Q2
    const q1_all_w  = rec['1A'][0] + rec['1'][0],  q1_all_l  = rec['1A'][1] + rec['1'][1];
    const q12_w     = rec['1A'][0] + rec['1'][0] + rec['2'][0];
    const q12_l     = rec['1A'][1] + rec['1'][1] + rec['2'][1];
    // Sort game lists chronologically
    const dateVal = d => {{
      if (!d) return 0;
      const iso = d.match(/^(\\d{{4}})-(\\d{{2}})-(\\d{{2}})$/);
      if (iso) return parseInt(iso[1])*10000 + parseInt(iso[2])*100 + parseInt(iso[3]);
      const mdy = d.match(/^(\\d{{1,2}})\\/(\\d{{1,2}})\\/(\\d{{4}})$/);
      if (mdy) return parseInt(mdy[3])*10000 + parseInt(mdy[1])*100 + parseInt(mdy[2]);
      return 0;
    }};
    const gsort = arr => arr.slice().sort((a,b) => dateVal(a.date) - dateVal(b.date));
    return {{ team: t.team, conference: t.conference || '', record: t.record || '',
              sos: t.sos || 0, netRank, rec,
              q1a_w: rec['1A'][0], q1a_l: rec['1A'][1], q1a_games: gsort(glist['1A']),
              q1_w:  q1_all_w,     q1_l:  q1_all_l,     q1_games:  gsort([...glist['1A'],...glist['1']]),
              q2_w:  rec['2'][0],  q2_l:  rec['2'][1],   q2_games:  gsort(glist['2']),
              q12_w, q12_l,                               q12_games: gsort([...glist['1A'],...glist['1'],...glist['2']]),
              q3_w:  rec['3'][0],  q3_l:  rec['3'][1],   q3_games:  gsort(glist['3']),
              q4_w:  rec['4'][0],  q4_l:  rec['4'][1],   q4_games:  gsort(glist['4']) }};
  }});

  function winPct(w, l) {{ return (w+l) > 0 ? w/(w+l) : -1; }}

  const k = slQuadsSortKey;
  rows.sort((a, b) => {{
    const dir = slQuadsSortAsc ? 1 : -1;
    // Quad sort: wins DESC → win% DESC → games played DESC → net rank ASC
    const qcmp = (aw, al, bw, bl) => {{
      if (aw !== bw) return dir * (aw - bw);
      const awp = (aw+al)>0 ? aw/(aw+al) : -1, bwp = (bw+bl)>0 ? bw/(bw+bl) : -1;
      if (awp !== bwp) return dir * (awp - bwp);
      return dir * ((aw+al) - (bw+bl));
    }};
    let va, vb;
    if (k === 'rank')       {{ va = a.netRank * (slQuadsSortAsc ? 1 : -1); vb = b.netRank * (slQuadsSortAsc ? 1 : -1);
                              return va - vb; }}
    else if (k === 'team')  {{ va = a.team.toLowerCase();            vb = b.team.toLowerCase(); }}
    else if (k === 'conference') {{ va = a.conference.toLowerCase(); vb = b.conference.toLowerCase(); }}
    else if (k === 'record') {{ const pa = _parseRec(a.record), pb = _parseRec(b.record);
                                va = pa.gp>0 ? pa.w/pa.gp : -1; vb = pb.gp>0 ? pb.w/pb.gp : -1; }}
    else if (k === 'sos')   {{ va = a.sos; vb = b.sos; }}
    else if (k === 'q1a')  {{ const c = qcmp(a.q1a_w,a.q1a_l,b.q1a_w,b.q1a_l); return c || a.netRank - b.netRank; }}
    else if (k === 'q1')   {{ const c = qcmp(a.q1_w, a.q1_l, b.q1_w, b.q1_l);  return c || a.netRank - b.netRank; }}
    else if (k === 'q2')   {{ const c = qcmp(a.q2_w, a.q2_l, b.q2_w, b.q2_l);  return c || a.netRank - b.netRank; }}
    else if (k === 'q12')  {{ const c = qcmp(a.q12_w,a.q12_l,b.q12_w,b.q12_l); return c || a.netRank - b.netRank; }}
    else if (k === 'q3')   {{ const c = qcmp(a.q3_w, a.q3_l, b.q3_w, b.q3_l);  return c || a.netRank - b.netRank; }}
    else if (k === 'q4')   {{ const c = qcmp(a.q4_w, a.q4_l, b.q4_w, b.q4_l);  return c || a.netRank - b.netRank; }}
    else {{ va = 0; vb = 0; }}
    if (va < vb) return slQuadsSortAsc ? -1 : 1;
    if (va > vb) return slQuadsSortAsc ? 1 : -1;
    return a.netRank - b.netRank;
  }});

  // Badge colors: Q1A=deep purple, Q1=dark green, Q2=steel blue, Q1+Q2=navy, Q3=burnt orange, Q4=dark red
  const QCOLORS = {{ '1A': '#6a0dad', '1': '#1a6b2a', '2': '#1a5c7c', '12': '#1a2a5c', '3': '#b85c00', '4': '#8c1a1a' }};
  function fmtDate(d) {{
    if (!d) return '';
    // Handle YYYY-MM-DD or M/D/YYYY
    const iso = d.match(/^(\\d{{4}})-(\\d{{2}})-(\\d{{2}})$/);
    if (iso) return `${{parseInt(iso[2])}}/${{parseInt(iso[3])}}/${{iso[1]}}`;
    return d;
  }}
  function badge(w, l, q, games) {{
    if (w + l === 0) return '<span style="color:#555">—</span>';
    const bg = QCOLORS[q];
    const pct = w / (w + l);
    const opacity = 0.45 + 0.55 * pct;
    const hasGames = games && games.length;
    const dataAttr = hasGames ? ` data-games='${{JSON.stringify(games).replace(/'/g, '&#39;')}}'` : '';
    return `<span${{dataAttr}} class="quad-badge" style="cursor:${{hasGames ? 'help' : 'default'}};background:${{bg}};opacity:${{opacity.toFixed(2)}};color:#fff;padding:1px 8px;border-radius:3px;font-size:0.78rem;font-weight:700;display:inline-block;min-width:40px;text-align:center">${{w}}-${{l}}</span>`;
  }}

  body.innerHTML = rows.map((r, i) => {{
    const bg = r.team === 'Moorpark' ? 'background:#ffe599;' : '';
    return `<tr>
      <td class="sl-th-r" style="${{bg}}color:#888;font-size:0.8rem">${{i + 1}}</td>
      <td style="${{bg}}">${{teamPageLink(r.team, 'color:#000;text-decoration:none;font-weight:600')}}</td>
      <td style="${{bg}}color:#555;font-size:0.82rem">${{r.conference}}</td>
      <td class="sl-th-r" style="${{bg}}">${{r.record}}</td>
      <td class="sl-th-r" style="${{bg}}color:#aaa;font-size:0.8rem">${{r.sos ? r.sos.toFixed(1) : '—'}}</td>
      <td class="sl-th-r" style="${{bg}}">${{badge(r.q1a_w, r.q1a_l, '1A', r.q1a_games)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{badge(r.q1_w,  r.q1_l,  '1',  r.q1_games)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{badge(r.q2_w,  r.q2_l,  '2',  r.q2_games)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{badge(r.q12_w, r.q12_l, '12', r.q12_games)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{badge(r.q3_w,  r.q3_l,  '3',  r.q3_games)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{badge(r.q4_w,  r.q4_l,  '4',  r.q4_games)}}</td>
    </tr>`;
  }}).join('');

  // Wire custom tooltip for quad badges
  const tip = document.getElementById('quad-tip');
  body.querySelectorAll('.quad-badge[data-games]').forEach(el => {{
    el.addEventListener('mouseenter', e => {{
      const games = JSON.parse(el.dataset.games);
      const rows = games.map(g => {{
        const score = (g.ts != null && g.os != null) ? `${{g.ts}}-${{g.os}}` : '';
        return `<tr><td>${{fmtDate(g.date)}}</td><td>${{g.opp}}</td><td>${{g.loc}}</td><td>${{g.result}} ${{score}}</td></tr>`;
      }}).join('');
      tip.innerHTML = `<table>${{rows}}</table>`;
      tip.style.display = 'block';
    }});
    el.addEventListener('mousemove', e => {{
      const tw = tip.offsetWidth, th = tip.offsetHeight;
      let x = e.clientX + 14, y = e.clientY + 14;
      if (x + tw > window.innerWidth - 8)  x = e.clientX - tw - 14;
      if (y + th > window.innerHeight - 8) y = e.clientY - th - 14;
      tip.style.left = x + 'px';
      tip.style.top  = y + 'px';
    }});
    el.addEventListener('mouseleave', () => {{ tip.style.display = 'none'; }});
  }});
}}

let slWabRegion = 'North';

let slTrankFF = 'adj';   // four factors: 'adj' (opponent-adjusted) or 'raw'
function slTrankSetFF(m) {{ slTrankFF = m; slRenderTrank(); }}
let slTrankSortKey = 'ortg';
let slTrankSortAsc = false;

function slSortTrank(key) {{
  if (slTrankSortKey === key) {{ slTrankSortAsc = !slTrankSortAsc; }}
  else {{
    slTrankSortKey = key;
    // lower-is-better columns default to ascending on first click
    slTrankSortAsc = (key === 'team' || key === 'conference' || key === 'drtg' || key === 'tov_pct' || key === 'opp_efg_pct' || key === 'opp_ft_rate');
  }}
  slRenderTrank();
}}

function slRenderTrank() {{
  const body = document.getElementById('sl-body-trank');
  if (!body) return;
  const src = activeTeamData.filter(d => d.ortg > 0 && d.drtg > 0);
  const la = activeLeagueAvg || {{}};

  // Update avg row
  const _avgCell = (id, val, dec) => {{
    const el = document.getElementById(id);
    if (el) el.textContent = val != null ? (typeof val === 'number' ? val.toFixed(dec) : val) : '—';
  }};
  const lgBarthag = la.ortg && la.drtg ? Math.pow(la.ortg, 11.5) / (Math.pow(la.ortg, 11.5) + Math.pow(la.drtg, 11.5)) : null;
  _avgCell('trank-avg-adjoe', la.ortg, 1);
  _avgCell('trank-avg-adjde', la.drtg, 1);
  _avgCell('trank-avg-barthag', lgBarthag, 3);
  _avgCell('trank-avg-efg', la.efg_pct, 1);
  _avgCell('trank-avg-tov', la.tov_pct, 1);
  _avgCell('trank-avg-or', la.oreb_pct, 1);
  _avgCell('trank-avg-ftr', la.ft_rate, 1);
  _avgCell('trank-avg-defg', la.opp_efg_pct, 1);
  _avgCell('trank-avg-dtov', la.opp_tov_pct, 1);
  const lgDor = la.dreb_pct != null ? (100 - la.dreb_pct) : null;
  _avgCell('trank-avg-dor', la.dreb_pct, 1);
  _avgCell('trank-avg-dftr', la.opp_ft_rate, 1);

  ['adj', 'raw'].forEach(m => {{ const b = document.getElementById('trank-ff-' + m); if (!b) return;
    const on = slTrankFF === m;
    b.style.cssText = `background:${{on ? 'var(--navy)' : 'var(--surface)'}};border:1px solid ${{on ? 'var(--navy)' : '#ced4da'}};color:${{on ? '#fff' : 'var(--ink-2)'}};font-weight:600;padding:3px 12px;border-radius:4px;cursor:pointer;font-size:0.8rem`; }});
  // Opponent-adjusted factor when there is one (seasons built before it fall back to raw).
  const ff = (t, k) => (slTrankFF === 'adj' && t['adj_' + k] != null ? t['adj_' + k] : t[k]) || 0;
  let rows = src.map(t => {{
    const adjoe = t.ortg;
    const adjde = t.drtg;
    const powOE = Math.pow(adjoe, 11.5);
    const powDE = Math.pow(adjde, 11.5);
    const barthag = powOE / (powOE + powDE);
    return {{ team: t.team, conference: t.conference || '', record: t.record || '',
              ortg: adjoe, drtg: adjde, barthag,
              efg_pct: ff(t, 'efg_pct'), tov_pct: ff(t, 'tov_pct'),
              oreb_pct: ff(t, 'oreb_pct'), ft_rate: ff(t, 'ft_rate'),
              opp_efg_pct: ff(t, 'opp_efg_pct'), opp_tov_pct: ff(t, 'opp_tov_pct'),
              dreb_pct: ff(t, 'dreb_pct'), opp_ft_rate: ff(t, 'opp_ft_rate'),
    }};
  }});

  // Apply user-selected sort
  const k = slTrankSortKey;
  rows.sort((a, b) => {{
    let va, vb;
    if (k === 'rank') {{ va = a.barthag; vb = b.barthag; }}
    else if (k === 'team') {{ va = a.team.toLowerCase(); vb = b.team.toLowerCase(); }}
    else if (k === 'conference') {{ va = a.conference.toLowerCase(); vb = b.conference.toLowerCase(); }}
    else if (k === 'record') {{
      const pr = s => {{ const m = s.match(/^(\\d+)-(\\d+)$/); return m ? parseInt(m[1]) / (parseInt(m[1]) + parseInt(m[2])) : -1; }};
      va = pr(a.record); vb = pr(b.record);
    }} else if (k === 'ortg') {{ va = a.ortg; vb = b.ortg; }}
    else if (k === 'drtg') {{ va = a.drtg; vb = b.drtg; }}
    else if (k === 'efg_pct') {{ va = a.efg_pct; vb = b.efg_pct; }}
    else if (k === 'tov_pct') {{ va = a.tov_pct; vb = b.tov_pct; }}
    else if (k === 'oreb_pct') {{ va = a.oreb_pct; vb = b.oreb_pct; }}
    else if (k === 'ft_rate') {{ va = a.ft_rate; vb = b.ft_rate; }}
    else if (k === 'opp_efg_pct') {{ va = a.opp_efg_pct; vb = b.opp_efg_pct; }}
    else if (k === 'opp_tov_pct') {{ va = a.opp_tov_pct; vb = b.opp_tov_pct; }}
    else if (k === 'dreb_pct') {{ va = a.dreb_pct; vb = b.dreb_pct; }}
    else if (k === 'opp_ft_rate') {{ va = a.opp_ft_rate; vb = b.opp_ft_rate; }}
    else {{ va = a.barthag; vb = b.barthag; }}
    if (va < vb) return slTrankSortAsc ? -1 : 1;
    if (va > vb) return slTrankSortAsc ? 1 : -1;
    return 0;
  }});

  // Helper: color a value above/below average (good = green, bad = red)
  // lowerBetter: red when above avg, green when below
  const _ff = (val, avg, lowerBetter, dec) => {{
    if (!val || !avg) return `<span style="color:#999">${{(val||0).toFixed(dec)}}</span>`;
    const diff = val - avg;
    const sig = Math.abs(diff) > (avg * 0.03); // >3% of avg = color
    let color = '';
    if (sig) color = (diff > 0) === !lowerBetter ? '#1a8c3a' : '#cc2222';
    return `<span style="${{color ? 'color:' + color + ';font-weight:600' : ''}}">${{val.toFixed(dec)}}</span>`;
  }};

  body.innerHTML = rows.map((r, i) => {{
    const bg = r.team === 'Moorpark' ? 'background:#ffe599;' : '';
    const adjoCls = r.ortg >= 110 ? 'color:#1a7a3a;font-weight:700' : r.ortg >= 105 ? 'color:#2a6f3a' : r.ortg < 95 ? 'color:#cc2222' : '';
    const adjdCls = r.drtg <= 95 ? 'color:#1a7a3a;font-weight:700' : r.drtg <= 100 ? 'color:#2a6f3a' : r.drtg > 110 ? 'color:#cc2222' : '';
    const bColor = r.barthag >= 0.75 ? '#1a6b2e' : r.barthag >= 0.60 ? '#2a7a3a' : r.barthag >= 0.40 ? '#546e7a' : r.barthag >= 0.25 ? '#b84a2a' : '#cc2222';
    const bBadge = `<span style="background:${{bColor}};color:#fff;padding:1px 8px;border-radius:3px;font-size:0.78rem;font-weight:700">${{r.barthag.toFixed(3)}}</span>`;
    const borderL = 'border-left:2px solid #e0e0e0;';
    return `<tr>
      <td class="sl-th-r" style="${{bg}}color:#888;font-size:0.8rem">${{i + 1}}</td>
      <td style="${{bg}}">${{teamPageLink(r.team, 'color:#000;text-decoration:none;font-weight:600')}}</td>
      <td style="${{bg}}color:#555;font-size:0.82rem">${{r.conference}}</td>
      <td class="sl-th-r" style="${{bg}}">${{r.record}}</td>
      <td class="sl-th-r" style="${{bg}};${{adjoCls}}">${{r.ortg.toFixed(1)}}</td>
      <td class="sl-th-r" style="${{bg}};${{adjdCls}}">${{r.drtg.toFixed(1)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{bBadge}}</td>
      <td class="sl-th-r" style="${{bg}};${{borderL}}">${{_ff(r.efg_pct, la.efg_pct, false, 1)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{_ff(r.tov_pct, la.tov_pct, true, 1)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{_ff(r.oreb_pct, la.oreb_pct, false, 1)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{_ff(r.ft_rate, la.ft_rate, false, 1)}}</td>
      <td class="sl-th-r" style="${{bg}};${{borderL}}">${{_ff(r.opp_efg_pct, la.opp_efg_pct, true, 1)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{_ff(r.opp_tov_pct, la.opp_tov_pct, false, 1)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{_ff(r.dreb_pct, la.dreb_pct, false, 1)}}</td>
      <td class="sl-th-r" style="${{bg}}">${{_ff(r.opp_ft_rate, la.opp_ft_rate, true, 1)}}</td>
    </tr>`;
  }}).join('');
}}

// ─── RPI Tab ──────────────────────────────────────────────────────
let slRpiSeason = '2627';
let slRpiSortKey = 'rpi';
let slRpiSortAsc = false;  // false = descending (best first for numeric cols)

function slRpiSeasonFilter(season) {{
  slRpiSeason = season;
  document.getElementById('sl-rpi-btn-17').classList.toggle('active', season === '1617');
  document.getElementById('sl-rpi-btn-18').classList.toggle('active', season === '1718');
  document.getElementById('sl-rpi-btn-19').classList.toggle('active', season === '1819');
  document.getElementById('sl-rpi-btn-20').classList.toggle('active', season === '1920');
  document.getElementById('sl-rpi-btn-22').classList.toggle('active', season === '2122');
  document.getElementById('sl-rpi-btn-23').classList.toggle('active', season === '2223');
  document.getElementById('sl-rpi-btn-24').classList.toggle('active', season === '2324');
  document.getElementById('sl-rpi-btn-25').classList.toggle('active', season === '2425');
  document.getElementById('sl-rpi-btn-26').classList.toggle('active', season === '2526');
  document.getElementById('sl-rpi-btn-27').classList.toggle('active', season === '2627');
  slRenderRpi();
}}

function slSortRpi(col) {{
  const textCols = new Set(['team', 'conference']);
  if (slRpiSortKey === col) {{
    slRpiSortAsc = !slRpiSortAsc;
  }} else {{
    slRpiSortKey = col;
    slRpiSortAsc = textCols.has(col); // text: A-Z; numeric: highest first
  }}
  // Update header highlights
  ['rpi', 'nc_rpi'].forEach(k => {{
    const th = document.getElementById('rpi-th-' + k);
    if (!th) return;
    if (slRpiSortKey === k) {{
      th.style.background = '#3a5db5';
      th.style.color = '#fff';
      th.textContent = (k === 'rpi' ? 'Overall RPI' : 'NC RPI') + (slRpiSortAsc ? ' ▲' : ' ▼');
    }} else {{
      th.style.background = '';
      th.style.color = '';
      th.textContent = k === 'rpi' ? 'Overall RPI' : 'NC RPI';
    }}
  }});
  slRenderRpi();
}}

let slConfSortKey = 'net';
let slConfSortAsc = false;

function slSortConf(key) {{
  if (slConfSortKey === key) {{
    slConfSortAsc = !slConfSortAsc;
  }} else {{
    slConfSortKey = key;
    // Text column defaults A→Z; numeric columns default high→low.
    slConfSortAsc = (key === 'conf');
  }}
  slRenderConf();
}}

function slRenderConf() {{
  const body = document.getElementById('sl-body-conf');
  if (!body) return;
  const sel = document.getElementById('conf-scope');
  const scope = sel ? sel.value : 'nonconf';
  const bySeason = (typeof CONF_FF !== 'undefined' && CONF_FF[activeSeason]) || {{}};
  const rows = (bySeason[scope] || []).map(r => Object.assign({{}}, r));
  if (!rows.length) {{
    body.innerHTML = '<tr><td colspan="16" style="text-align:center;color:#888;padding:18px">No conference data for this season / scope.</td></tr>';
    return;
  }}
  // Top 3 / Avg Net: from each team's current net rating (the Team Stats ratings), so the top three are whoever they
  // are today; the small number is the conference's rank among the conferences
  const nets = {{}};
  (activeFullTeamData() || []).forEach(t => {{ const n = Number(t.net_rtg); if (t.conference && isFinite(n) && (t.ortg || 0) > 0) (nets[t.conference] = nets[t.conference] || []).push(n); }});
  rows.forEach(r => {{ const v = (nets[r.conf] || []).slice().sort((a, b) => b - a);
    r.top3 = v.length ? v.slice(0, 3).reduce((a, b) => a + b, 0) / Math.min(3, v.length) : null;
    r.avg_net = v.length ? v.reduce((a, b) => a + b, 0) / v.length : null; }});
  const rankOf = key => {{ const o = rows.filter(r => r[key] != null).sort((a, b) => b[key] - a[key]); return r => r[key] == null ? '' : `<sub style="color:#888;margin-left:3px">${{o.indexOf(r) + 1}}</sub>`; }};
  const rkTop3 = rankOf('top3'), rkAvg = rankOf('avg_net');
  const k = slConfSortKey;
  rows.sort((a, b) => {{
    let av = a[k], bv = b[k];
    if (k === 'conf') {{ av = (av || '').toLowerCase(); bv = (bv || '').toLowerCase(); return slConfSortAsc ? (av < bv ? -1 : av > bv ? 1 : 0) : (av < bv ? 1 : av > bv ? -1 : 0); }}
    av = (av == null || isNaN(av)) ? -Infinity : av;
    bv = (bv == null || isNaN(bv)) ? -Infinity : bv;
    return slConfSortAsc ? av - bv : bv - av;
  }});
  const fmt = (v, d) => (v == null || isNaN(v)) ? '—' : Number(v).toFixed(d);
  body.innerHTML = rows.map(r => {{
    const td = (c, txt, extra) => `<td class="sl-th-r"${{extra ? ` style="${{extra}}"` : ''}}>${{txt}}</td>`;
    return '<tr>'
      + `<td style="text-align:left;font-weight:600">${{r.conf}}</td>`
      + `<td class="sl-th-r">${{r.w}}-${{r.l}}</td>`
      + td('win_pct', (r.win_pct != null ? (r.win_pct * 100).toFixed(1) : '—'))
      + td('net', fmt(r.net, 1), 'border-left:2px solid #555')
      + td('top3', fmt(r.top3, 1) + rkTop3(r), 'border-left:2px solid #555')
      + td('avg_net', fmt(r.avg_net, 1) + rkAvg(r))
      + td('ortg', fmt(r.ortg, 1), 'border-left:2px solid #555')
      + td('efg', fmt(r.efg, 1))
      + td('orb', fmt(r.orb, 1))
      + td('tov', fmt(r.tov, 1))
      + td('ftr', fmt(r.ftr, 1))
      + td('drtg', fmt(r.drtg, 1), 'border-left:2px solid #555')
      + td('d_efg', fmt(r.d_efg, 1))
      + td('d_orb', fmt(r.d_orb, 1))
      + td('d_tov', fmt(r.d_tov, 1))
      + td('d_ftr', fmt(r.d_ftr, 1))
      + '</tr>';
  }}).join('');
}}

function slRenderRpi() {{
  const body = document.getElementById('sl-body-rpi');
  if (!body) return;
  const src = slRpiSeason === '1617' ? RPI_DATA_1617 : slRpiSeason === '1718' ? RPI_DATA_1718
    : slRpiSeason === '1819' ? RPI_DATA_1819
    : slRpiSeason === '1920' ? RPI_DATA_1920
    : slRpiSeason === '2122' ? RPI_DATA_2122
    : slRpiSeason === '2223' ? RPI_DATA_2223
    : slRpiSeason === '2324' ? RPI_DATA_2324
    : slRpiSeason === '2425' ? RPI_DATA_2425
    : slRpiSeason === '2526' ? RPI_DATA_2526
    : RPI_DATA_2627;
  if (!src || !src.length) {{
    body.innerHTML = '<tr><td colspan="7" style="text-align:center;color:#555;padding:24px">No RPI data available</td></tr>';
    return;
  }}
  let rows = src.slice();
  const key = slRpiSortKey;
  // Pre-assign rank based on the active sort key (1 = best)
  const rankSortFn = (a, b) => {{
    const textCols = new Set(['team', 'conference']);
    if (key === 'record' || key === 'nc_record') {{
      const pw = s => {{ const p = (s||'0-0').split('-'); return parseInt(p[0]||0) + parseInt(p[1]||0) > 0 ? parseInt(p[0]||0) / (parseInt(p[0]||0) + parseInt(p[1]||0)) : 0; }};
      return pw(b[key]) - pw(a[key]);
    }}
    if (textCols.has(key)) return a[key] ? a[key].localeCompare(b[key]) : 0;
    return (b[key] || 0) - (a[key] || 0);
  }};
  const rpiRanked = rows.slice().sort(rankSortFn);
  const rpiRankMap = {{}};
  rpiRanked.forEach((r, i) => {{ rpiRankMap[r.team] = i + 1; }});
  rows.sort((a, b) => {{
    let av = a[key], bv = b[key];
    if (key === 'record' || key === 'nc_record') {{
      const pw = s => {{ const p = (s||'0-0').split('-'); return parseInt(p[0]||0) + parseInt(p[1]||0) > 0 ? parseInt(p[0]||0) / (parseInt(p[0]||0) + parseInt(p[1]||0)) : 0; }};
      av = pw(av); bv = pw(bv);
    }}
    if (typeof av === 'string') return slRpiSortAsc ? av.localeCompare(bv) : bv.localeCompare(av);
    return slRpiSortAsc ? av - bv : bv - av;
  }});
  const maxRpi = Math.max(...rows.map(r => r.rpi || 0));
  const minRpi = Math.min(...rows.map(r => r.rpi || 0));
  const range = maxRpi - minRpi || 0.001;
  body.innerHTML = rows.map((r, i) => {{
    const rpiRank = rpiRankMap[r.team] || (i + 1);
    const gold = r.team === 'Moorpark' ? ' class="mp-gold-row"' : '';
    const rpiPct = Math.round((r.rpi - minRpi) / range * 100);
    const ncRpiPct = Math.round((r.nc_rpi - minRpi) / range * 100);
    const rpiColor = '#333';
    const ncRpiColor = '#333';
    const teamLink = teamPageLink(r.team);
    return `<tr${{gold}}><td class="sl-rank">${{rpiRank}}</td><td style="font-weight:600">${{teamLink}}</td><td style="color:#555;font-size:12px">${{r.conference}}</td><td class="sl-val-cell">${{r.record}}</td><td class="sl-val-cell">${{r.nc_record}}</td><td class="sl-val-cell" style="color:${{rpiColor}} !important;font-weight:700 !important">${{r.rpi.toFixed(4)}}</td><td class="sl-val-cell" style="color:${{ncRpiColor}} !important;font-weight:700 !important">${{r.nc_rpi.toFixed(4)}}</td></tr>`;
  }}).join('');
}}

function slWabFilter(region) {{
  slWabRegion = region;
  document.querySelectorAll('.sl-wab-btn').forEach(b => {{
    b.classList.toggle('active', b.textContent.trim() === region);
  }});
  slRenderWab(region);
}}

function slRenderWab(region) {{
  const body = document.getElementById('sl-body-wab');
  if (!body) return;
  let rows;
  const useSplit = region === 'North' || region === 'South';
  if (useSplit) {{
    const simSrc = activeSeason === '1920' ? (WAB_SIM_1920 || {{}}) : activeSeason === '2122' ? (WAB_SIM_2122 || {{}}) : activeSeason === '2223' ? (WAB_SIM_2223 || {{}}) : activeSeason === '2324' ? (WAB_SIM_2324 || {{}}) : activeSeason === '2425' ? (WAB_SIM_2425 || {{}}) : activeSeason === '2526' ? (WAB_SIM_2526 || {{}}) : (WAB_SIM_2627 || {{}});
    rows = (simSrc[region.toLowerCase()] || []).slice();
  }} else {{
    const src = activeSeason === '2122' ? (WAB_DATA_2021 || []) : activeSeason === '2223' ? (WAB_DATA_2022 || []) : activeSeason === '2324' ? (WAB_DATA_2023 || []) : activeSeason === '2425' ? (WAB_DATA_2024 || []) : activeSeason === '2526' ? (WAB_DATA_2025 || []) : (WAB_DATA || []);
    rows = src.filter(r => true);
    rows.sort((a, b) => b.wab - a.wab);
  }}
  if (!rows.length) {{
    body.innerHTML = '<tr><td colspan="6" style="text-align:center;color:#555;padding:24px">No data available</td></tr>';
    return;
  }}
  const maxAbsWab = Math.max(...rows.map(r => Math.abs(r.wab)));
  const BUBBLE_RANK = 24;
  const teamSrc = activeSeason === '2122' ? (TEAM_DATA_2021 || []) : activeSeason === '2223' ? (TEAM_DATA_2022 || []) : activeSeason === '2324' ? (TEAM_DATA_2023 || []) : activeSeason === '2425' ? (TEAM_DATA_2024 || []) : activeSeason === '2526' ? (TEAM_DATA_2025 || []) : (TEAM_DATA || []);
  const netMap = {{}};
  teamSrc.forEach(t => {{ netMap[t.team] = t.net_rtg; }});
  const relSrc = activeSeason === '2122' ? (REL_RATINGS_2021 || []) : activeSeason === '2223' ? (REL_RATINGS_2022 || []) : activeSeason === '2324' ? (REL_RATINGS_2023 || []) : activeSeason === '2425' ? (REL_RATINGS_2024 || []) : activeSeason === '2526' ? (REL_RATINGS_2025 || []) : (REL_RATINGS || []);
  const relMap = {{}};
  relSrc.forEach(rr => {{ relMap[rr.team] = rr.rel_rating; }});
  let html = '';
  rows.forEach((r, i) => {{
    const wabVal = r.wab.toFixed(2);
    const wabCls = r.wab >= 0 ? 'sl-wab-pos' : 'sl-wab-neg';
    const barPct = Math.round(Math.abs(r.wab) / maxAbsWab * 100);
    const barColor = r.wab >= 0 ? '#2563eb' : '#dc2626';
    const bar = `<span class="sl-wab-bar" style="width:${{barPct}}%;background:${{barColor}}"></span>`;
    const netVal = netMap[r.team] != null ? netMap[r.team] : r.net;
    const netStr = (netVal >= 0 ? '+' : '') + netVal.toFixed(1);
    const teamLink = teamPageLink(r.team);
    const goldCls = r.team === 'Moorpark' ? ' class="mp-gold-row"' : '';
    html += `<tr${{goldCls}}><td class="sl-rank">${{i + 1}}</td><td style="font-weight:600">${{teamLink}}</td><td style="color:#555;font-size:12px">${{r.conference}}</td><td class="sl-val-cell">${{netStr}}</td><td class="sl-val-cell">${{r.games}}</td><td class="sl-val-cell" style="text-align:left"><span class="${{wabCls}}">${{wabVal}}</span> <span class="sl-wab-bar-wrap">${{bar}}</span></td></tr>`;
    if (useSplit && i + 1 === BUBBLE_RANK) {{
      html += '<tr class="sl-wab-bubble-line"><td colspan="6">— Bubble Line (#24) —</td></tr>';
    }}
  }});
  body.innerHTML = html;
}}

let slRateSeason = '2627';
let slRateSortCol = 'rank_rel';
let slRateSortDir = 1; // 1 = asc for rank_rel, -1 = desc for values

function slRateSeasonFilter(season) {{
  slRateSeason = season;
  const b17 = document.getElementById('sl-rate-btn-17');
  const b18 = document.getElementById('sl-rate-btn-18');
  const b19 = document.getElementById('sl-rate-btn-19');
  const b20 = document.getElementById('sl-rate-btn-20');
  const b22 = document.getElementById('sl-rate-btn-22');
  const b23 = document.getElementById('sl-rate-btn-23');
  const b25 = document.getElementById('sl-rate-btn-25');
  const b26 = document.getElementById('sl-rate-btn-26');
  const b27 = document.getElementById('sl-rate-btn-27');
  if (b17) b17.classList.toggle('active', season === '1617');
  if (b18) b18.classList.toggle('active', season === '1718');
  if (b19) b19.classList.toggle('active', season === '1819');
  if (b20) b20.classList.toggle('active', season === '1920');
  if (b22) b22.classList.toggle('active', season === '2122');
  if (b23) b23.classList.toggle('active', season === '2223');
  if (b25) b25.classList.toggle('active', season === '2425');
  if (b26) b26.classList.toggle('active', season === '2526');
  if (b27) b27.classList.toggle('active', season === '2627');
  slRenderRate(season);
  const title = document.getElementById('sl-page-title');
  if (title && slActiveTab === 'rate') {{
    const yr = season === '1617' ? '2016-17' : season === '1718' ? '2017-18' : season === '1819' ? '2018-19' : season === '1920' ? '2019-20' : season === '2122' ? '2021-22' : season === '2223' ? '2022-23' : season === '2324' ? '2023-24' : season === '2425' ? '2024-25' : season === '2526' ? '2025-26' : '2026-27';;
  }}
}}

function slSortRate(col) {{
  if (slRateSortCol === col) {{
    slRateSortDir *= -1;
  }} else {{
    slRateSortCol = col;
    // rank cols default asc (lower = better); value cols default desc (higher = better)
    slRateSortDir = col.startsWith('rank_') || col === 'team' || col === 'conference' || col === 'ksa_pg' || col === 'ksa' ? 1 : -1;
  }}
  slRenderRate(slRateSeason);
}}

const RATE_BADGES = {{
  volatile: ['🎢', 'Volatile: results swing the most against expectation from game to game (top 15%)'],
  consistent: ['🎯', 'Consistent: plays closest to expectation game to game (bottom 15% in swings)'],
  hot: ['🔥', 'Hot Streak: last 5 games well above expectation (top 15%), 4+ wins'],
  cold: ['🥶', 'Bad Recently: last 5 games well below expectation (bottom 15%), 1 win or none'],
  up: ['📈', 'Better in recent games than earlier in the season (last 5 vs the rest, top 15%)'],
  down: ['📉', 'Worse in recent games than earlier in the season (last 5 vs the rest, bottom 15%)'],
  cinderella: ['👠', 'Cinderella Candidate: plays up to strong opponents (Opp Tilt top 15%) from outside the top quarter'],
}};
function rateBadgeLegend() {{
  return Object.values(RATE_BADGES).map(([e, t]) => `<span style="margin:0 8px;white-space:nowrap" title="${{t}}">${{e}} ${{t.split(':')[0].split(' (')[0]}}</span>`).join('');
}}
function slRenderRate(season) {{
  const _s = season || slRateSeason;
  const src = _s === '1617' ? REL_RATINGS_1617 : _s === '1718' ? REL_RATINGS_1718 : _s === '1819' ? REL_RATINGS_1819 : _s === '1920' ? REL_RATINGS_1920 : _s === '2122' ? REL_RATINGS_2021 : _s === '2223' ? REL_RATINGS_2022 : _s === '2324' ? REL_RATINGS_2023 : _s === '2425' ? REL_RATINGS_2024 : _s === '2526' ? REL_RATINGS_2025 : REL_RATINGS;
  const body = document.getElementById('sl-body-rate');
  if (!body) return;
  const leg = document.getElementById('rate-badge-legend');
  if (leg) leg.innerHTML = rateBadgeLegend();
  if (!src || !src.length) {{
    body.innerHTML = '<tr><td colspan="20" style="text-align:center;color:#555;padding:24px">No rating data available</td></tr>';
    return;
  }}
  const col = slRateSortCol;
  const dir = slRateSortDir;
  const rows = src.slice().sort((a, b) => {{
    const av = a[col], bv = b[col];
    if (typeof av === 'string') return dir * av.localeCompare(bv);
    if (av == null && bv == null) return 0;
    if (av == null) return 1;   // blanks last either way
    if (bv == null) return -1;
    return dir * (av - bv);
  }});
  // Update header sort indicators
  const table = document.getElementById('rate-table');
  if (table) {{
    table.querySelectorAll('thead th').forEach(th => {{
      th.textContent = th.textContent.replace(/[ ▲▼]$/, '');
      const thCol = th.getAttribute('onclick') ? th.getAttribute('onclick').match(/slSortRate\\('(.*?)'\\)/)?.[1] : null;
      if (thCol === col) th.textContent += dir === 1 ? ' ▲' : ' ▼';
    }});
  }}
  body.innerHTML = rows.map((r, i) => {{
    const oppVal = r.opp_adjust != null ? parseFloat(r.opp_adjust) : 0;
    const pceVal = r.pace_adjust != null ? parseFloat(r.pace_adjust) : 0;
    const oppBar = `<div class="opp-bar-wrap" data-opptip="${{getOppAdjMsg(r.team, oppVal)}}"><div style="position:relative;width:50px;height:14px;background:transparent;border-radius:2px"><div style="position:absolute;top:0;height:100%;border-radius:2px;${{oppVal >= 0 ? `left:50%;width:${{Math.min(Math.abs(oppVal)/0.35*50,50)}}%;background:#c0564a` : `right:50%;width:${{Math.min(Math.abs(oppVal)/0.35*50,50)}}%;background:#4a7fb5`}}"></div><div style="position:absolute;left:50%;top:0;width:1px;height:100%;background:#aab3bf"></div></div></div>`;
    const pceBar = `<div class="pace-bar-wrap" data-pacetip="${{getPaceAdjMsg(r.team, pceVal)}}"><div style="position:relative;width:50px;height:14px;background:transparent;border-radius:2px"><div style="position:absolute;top:0;height:100%;border-radius:2px;${{pceVal >= 0 ? `left:50%;width:${{Math.min(Math.abs(pceVal)/0.8*50,50)}}%;background:#d08437` : `right:50%;width:${{Math.min(Math.abs(pceVal)/0.8*50,50)}}%;background:#4a7fb5`}}"></div><div style="position:absolute;left:50%;top:0;width:1px;height:100%;background:#aab3bf"></div></div></div>`;
    const hlStyle = mpGold(r.team);
    const oRate = typeof r.o_rate === 'number' ? r.o_rate.toFixed(1) : r.o_rate;
    const dRate = typeof r.d_rate === 'number' ? r.d_rate.toFixed(1) : r.d_rate;
    const relRtg = typeof r.rel_rating === 'number' ? r.rel_rating.toFixed(1) : r.rel_rating;
    const teamLink = teamPageLink(r.team, 'color:inherit;text-decoration:none;font-weight:600')
      + (r.badges || []).map(k => RATE_BADGES[k] ? ` <span title="${{RATE_BADGES[k][1]}}" style="cursor:help">${{RATE_BADGES[k][0]}}</span>` : '').join('');
    const goldCls2 = r.team === 'Moorpark' ? ' class="mp-gold-row"' : '';
    const f = (v, d) => v == null ? '\u2014' : Number(v).toFixed(d);
    const chg = r.change == null ? '\u2014' : `<span style="color:${{r.change > 0 ? '#1a7f37' : r.change < 0 ? '#b42318' : 'inherit'}}">${{r.change > 0 ? '+' : ''}}${{r.change.toFixed(1)}}</span>`;
    return `<tr${{goldCls2}}>
      <td class="sl-rank">${{r.rank_rel ?? i + 1}}</td>
      <td>${{teamLink}}</td>
      <td style="color:#555;font-size:12px">${{r.conference}}</td>
      <td class="sl-val-cell">${{oRate}}</td>
      <td class="sl-val-cell">${{dRate}}</td>
      <td class="sl-val-cell" style="font-weight:700">${{relRtg}}</td>
      <td class="sl-val-cell">${{chg}}</td>
      <td style="padding:0 4px;vertical-align:middle">${{oppBar}}</td>
      <td style="padding:0 4px;vertical-align:middle">${{pceBar}}</td>
      <td class="sl-val-cell">${{f(r.ks_pg, 2)}}</td>
      <td class="sl-val-cell">${{f(r.ksa_pg, 2)}}</td>
      <td class="sl-val-cell">${{r.ksm_pg == null ? '\u2014' : (r.ksm_pg > 0 ? '+' : '') + r.ksm_pg.toFixed(2)}}</td>
      <td class="sl-val-cell">${{f(r.ks, 0)}}</td>
      <td class="sl-val-cell">${{f(r.ksa, 0)}}</td>
      <td class="sl-val-cell">${{f(r.tempo, 1)}}</td>
      <td class="sl-val-cell">${{f(r.rank_off, 0)}}</td>
      <td class="sl-val-cell">${{f(r.rank_def, 0)}}</td>
      <td class="sl-val-cell">${{f(r.rank_tempo, 0)}}</td>
      <td class="sl-val-cell">${{f(r.rank_resume, 0)}}</td>
      <td class="sl-val-cell" title="${{r.home_adv == null ? '' : 'Home minus away vs expectation: ' + (r.home_adv > 0 ? '+' : '') + r.home_adv.toFixed(1) + ' per 100'}}">${{f(r.rank_home, 0)}}</td>
    </tr>`;
  }}).join('');
}}

function slNetStr(n) {{
  if (n == null) return '';
  const v = parseFloat(n);
  return (v >= 0 ? '+' : '') + v.toFixed(1);
}}

// ─── Trends Tab ───────────────────────────────────────────────────
const TREND_MONTHS = ['Nov', 'Dec', 'Jan', 'Feb', 'Mar'];
const TREND_SEASON_CFG = [
  {{ key: '2526', label: '2025-26', color: '#d97706' }},
  {{ key: '2425', label: '2024-25', color: '#0891b2' }},
  {{ key: '2324', label: '2023-24', color: '#8b5cf6' }},
  {{ key: '2223', label: '2022-23', color: '#16a34a' }},
  {{ key: '2122', label: '2021-22', color: '#7c3aed' }},
  {{ key: '1920', label: '2019-20', color: '#dc2626' }},
];
const TREND_COLS = [
  {{ key: 'ortg',     label: 'AdjOE',    hb: true,  sign: false }},
  {{ key: 'drtg',     label: 'AdjDE',    hb: false, sign: false }},
  {{ key: 'tempo',    label: 'Tempo',    hb: null,  sign: false }},
  {{ key: 'efg_pct',  label: 'eFG%',     hb: true,  sign: false }},
  {{ key: 'tov_pct',  label: 'TO%',      hb: false, sign: false }},
  {{ key: 'oreb_pct', label: 'OR%',      hb: true,  sign: false }},
  {{ key: 'ft_rate',  label: 'FTRate',   hb: null,  sign: false }},
  {{ key: 'twop',     label: '2P%',      hb: true,  sign: false }},
  {{ key: 'tpp',      label: '3P%',      hb: true,  sign: false }},
  {{ key: 'tpa_pct',  label: '3PA%',     hb: null,  sign: false }},
  {{ key: 'ftp',      label: 'FT%',      hb: true,  sign: false }},
  {{ key: 'ast_pct',  label: 'A%',       hb: true,  sign: false }},
  {{ key: 'blk_pct',  label: 'Blk%',     hb: true,  sign: false }},
  {{ key: 'stl_pct',  label: 'Stl%',     hb: true,  sign: false }},
  {{ key: 'ppg',      label: 'PPG',      hb: true,  sign: false }},
];

let slTrendsStat  = 'net_rtg';
let slTrendsTeam  = '__league__';
let slTrendsMonth = 'all';
let slTrendsYear  = 'all';
const _trendLgCache = {{}};

function trendMonthBucket(dateStr) {{
  if (!dateStr) return null;
  const m = parseInt(dateStr.split('/')[0]);
  if (isNaN(m)) return null;
  if (m === 1)  return 'Jan';
  if (m === 2)  return 'Feb';
  if (m === 3)  return 'Mar';
  if (m === 12) return 'Dec';
  return 'Nov';  // Oct (10) and Nov (11)
}}

function trendGetSrc(key) {{
  if (key === '2627') return TEAM_DATA;
  if (key === '2526') return TEAM_DATA_2025;
  if (key === '2425') return TEAM_DATA_2024;
  if (key === '2324') return TEAM_DATA_2023;
  if (key === '2223') return TEAM_DATA_2022;
  if (key === '2122') return TEAM_DATA_2021;
  if (key === '1920') return TEAM_DATA_1920;
  return [];
}}

function trendSeasonStats(t) {{
  return {{
    net_rtg: t.net_rtg, ortg: t.ortg, drtg: t.drtg,
    tempo:   t.tempo != null ? t.tempo : t.possessions,
    efg_pct: t.efg_pct, tov_pct: t.tov_pct, oreb_pct: t.oreb_pct, ft_rate: t.ft_rate,
    twop: t.twop, tpp: t.tpp, tpa_pct: t.tpa_pct, ftp: t.ftp,
    ast_pct: t.ast_pct, blk_pct: t.blk_pct, stl_pct: t.stl_pct, ppg: t.ppg,
  }};
}}

function trendMonthStats(t, month) {{
  // Use precomputed monthly_stats from advanced_analytics.json if available
  const ms = t.monthly_stats && t.monthly_stats[month];
  if (ms) {{
    return {{
      ortg:     ms.ortg,
      drtg:     ms.drtg,
      tempo:    ms.tempo,
      efg_pct:  ms.efg_pct,
      tov_pct:  ms.tov_pct,
      oreb_pct: ms.oreb_pct,
      ft_rate:  ms.ft_rate,
      twop:     ms.twop,
      tpp:      ms.tpp,
      tpa_pct:  ms.tpa_pct,
      ftp:      ms.ftp,
      ast_pct:  ms.ast_pct,
      blk_pct:  ms.blk_pct,
      stl_pct:  ms.stl_pct,
      ppg:      ms.ppg,
    }};
  }}
  // Fallback: compute on the fly from game_ratings
  return trendAggFromGames(t.game_ratings || [], month);
}}

function trendAggFromGames(games, month) {{
  const filtered = (games || []).filter(g => {{
    return month === 'all' ? true : trendMonthBucket(g.date) === month;
  }});
  if (!filtered.length) return null;
  const avg = k => {{
    const vals = filtered.map(g => g[k]).filter(v => v != null && !isNaN(v) && isFinite(v));
    return vals.length ? vals.reduce((s, v) => s + v, 0) / vals.length : null;
  }};
  const sumR = k => filtered.reduce((s, g) => s + (g[k] || 0), 0);
  const ortg = avg('ortg'), drtg = avg('drtg');
  const gFga = sumR('g_fga'), g3pa = sumR('g_3pa'), gFtm = sumR('g_ftm'), gFta = sumR('g_fta');
  const gAst = sumR('g_ast'), gFgm = sumR('g_fgm');
  const gBlk = sumR('g_blk'), gOppFga = sumR('g_opp_fga');
  const gStl = sumR('g_stl'), gOppPoss = sumR('g_opp_poss');
  return {{
    ortg, drtg,
    tempo:    avg('pace') != null ? avg('pace') : avg('possessions'),
    efg_pct:  avg('o_efg'),
    tov_pct:  avg('o_tov'),
    oreb_pct: avg('o_or'),
    ft_rate:  avg('o_ftr'),
    twop:     avg('o_2p'),
    tpp:      avg('o_3p'),
    tpa_pct:  gFga     > 0 ? g3pa  / gFga     * 100 : null,
    ftp:      gFta     > 0 ? gFtm  / gFta     * 100 : null,
    ast_pct:  gFgm     > 0 ? gAst  / gFgm     * 100 : null,
    blk_pct:  gOppFga  > 0 ? gBlk  / gOppFga  * 100 : null,
    stl_pct:  gOppPoss > 0 ? gStl  / gOppPoss * 100 : null,
    ppg:      (v => v.length ? v.reduce((a, b) => a + b, 0) / v.length : null)(filtered.map(g => g.court_score ? g.court_score[0] : g.team_score).filter(v => v != null)),   // a forfeit: court points
  }};
}}

function trendLeagueStats(seasonKey, month) {{
  const src = trendGetSrc(seasonKey) || [];
  const allStats = [];
  for (const t of src) {{
    const stats = month === 'all'
      ? trendSeasonStats(t)
      : trendMonthStats(t, month);
    if (stats) allStats.push(stats);
  }}
  if (!allStats.length) return null;
  const avg = {{}}, std = {{}};
  for (const col of TREND_COLS) {{
    const vals = allStats.map(s => s[col.key]).filter(v => v != null && !isNaN(v) && isFinite(v));
    if (!vals.length) {{ avg[col.key] = null; std[col.key] = 0; continue; }}
    const mean = vals.reduce((a, b) => a + b, 0) / vals.length;
    avg[col.key] = mean;
    const variance = vals.reduce((s, v) => s + (v - mean) ** 2, 0) / vals.length;
    std[col.key] = Math.sqrt(variance);
  }}
  return {{ avg, std }};
}}

function trendGetLeagueStats(seasonKey, month) {{
  const ckey = seasonKey + '|' + month;
  if (!_trendLgCache[ckey]) _trendLgCache[ckey] = trendLeagueStats(seasonKey, month);
  return _trendLgCache[ckey];
}}

function slBuildTrendsTeamList() {{
  const sel = document.getElementById('trends-team-sel');
  if (!sel || sel.dataset.built) return;
  sel.dataset.built = '1';
  const seen = new Set();
  for (const cfg of TREND_SEASON_CFG) {{
    for (const t of (trendGetSrc(cfg.key) || [])) {{
      if (t.team) seen.add(t.team);
    }}
  }}
  Array.from(seen).sort().forEach(name => {{
    const opt = document.createElement('option');
    opt.value = name; opt.textContent = name;
    sel.appendChild(opt);
  }});
}}

function slTrendsSetTeam(name)  {{ slTrendsTeam  = name;  slRenderTrends(); }}
function slTrendsSetYear(yr)    {{ slTrendsYear  = yr;    slRenderTrends(); }}
function slTrendsSetMonth(month) {{
  slTrendsMonth = month;
  document.querySelectorAll('.trends-month-btn').forEach(b => {{
    b.classList.toggle('active', b.getAttribute('onclick').includes("'" + month + "'"));
  }});
  slRenderTrends();
}}

function slRenderTrends() {{
  // Trends compares all seasons, so make sure they are all loaded first.
  ensureSeasons(Object.keys(SEASON_SOURCES), __slRenderTrendsNow);
}}

function __slRenderTrendsNow() {{
  slBuildTrendsTeamList();
  const tableWrap = document.getElementById('trends-table-wrap');
  const teamCard  = document.getElementById('trends-team-card');
  if (!tableWrap) return;

  const isLeague    = slTrendsTeam === '__league__';
  const showSeasons = slTrendsYear === 'all'
    ? TREND_SEASON_CFG
    : TREND_SEASON_CFG.filter(c => c.key === slTrendsYear);

  // ── Team info card ────────────────────────────────────────────────
  if (teamCard) {{
    if (!isLeague) {{
      let cardHtml = `<span class="trends-card-name">${{slTrendsTeam}}</span>`;
      for (const cfg of TREND_SEASON_CFG) {{
        const t = (trendGetSrc(cfg.key) || []).find(t => t.team === slTrendsTeam);
        if (t) {{
          cardHtml += `<span class="trends-card-season" style="color:${{cfg.color}}">` +
            `${{cfg.label}}: <strong>${{t.record || '—'}}</strong>` +
            `<span style="color:#777;font-size:11px"> · ${{t.conference}}</span></span>`;
        }}
      }}
      teamCard.innerHTML = cardHtml;
      teamCard.style.display = 'flex';
    }} else {{
      teamCard.style.display = 'none';
    }}
  }}

  // ── Stat table builder ───────────────────────────────────────────
  function buildTrendsTable(showSeasons, useTeam) {{
    let h = '<table class="trends-tbl"><thead><tr><th>' + (useTeam ? 'Season' : 'League Avg') + '</th>';
    for (const col of TREND_COLS) {{
      const dir = col.hb === true ? ' ▲' : col.hb === false ? ' ▼' : '';
      h += `<th title="${{col.label}}${{dir}}">${{col.label}}</th>`;
    }}
    h += '</tr></thead><tbody>';

    for (const cfg of showSeasons) {{
      const lg = trendGetLeagueStats(cfg.key, slTrendsMonth);
      let stats;
      if (useTeam) {{
        const t = (trendGetSrc(cfg.key) || []).find(t => t.team === slTrendsTeam);
        if (!t) {{
          h += `<tr><td style="color:${{cfg.color}}">${{cfg.label}}</td>`;
          for (const col of TREND_COLS) h += '<td class="trends-td-na">—</td>';
          h += '</tr>';
          continue;
        }}
        stats = slTrendsMonth === 'all'
          ? trendSeasonStats(t)
          : trendMonthStats(t, slTrendsMonth);
      }} else {{
        stats = lg ? lg.avg : null;
      }}

      h += `<tr><td style="color:${{cfg.color}}">${{cfg.label}}</td>`;
      for (const col of TREND_COLS) {{
        const val = stats ? stats[col.key] : null;
        if (val == null || isNaN(val) || !isFinite(val)) {{
          h += '<td class="trends-td-na">—</td>'; continue;
        }}
        const fmtV = col.sign
          ? (val >= 0 ? '+' : '') + val.toFixed(1)
          : val.toFixed(1);
        if (!useTeam || col.hb === null) {{
          h += `<td>${{fmtV}}</td>`; continue;
        }}
        const avg   = lg ? lg.avg[col.key] : null;
        const sigma = lg ? lg.std[col.key] : null;
        if (avg == null || sigma == null || sigma < 0.01) {{
          h += `<td>${{fmtV}}</td>`; continue;
        }}
        const z   = ((val - avg) / sigma) * (col.hb ? 1 : -1);
        const cls = z >=  1.5 ? 'trends-td-good3'
                  : z >=  0.7 ? 'trends-td-good2'
                  : z >= 0.25 ? 'trends-td-good1'
                  : z <= -1.5 ? 'trends-td-bad3'
                  : z <= -0.7 ? 'trends-td-bad2'
                  : z <= -0.25 ? 'trends-td-bad1' : '';
        const diff = `${{val >= avg ? '+' : ''}}${{(val - avg).toFixed(1)}} vs avg`;
        h += `<td class="${{cls}}" title="${{col.label}}: ${{fmtV}} (${{diff}})">${{fmtV}}</td>`;
      }}
      h += '</tr>';
    }}
    h += '</tbody></table>';
    return h;
  }}

  let html = '';
  if (!isLeague) {{
    html += '<div class="trends-section-label" style="color:#aaa;font-size:11px;text-transform:uppercase;letter-spacing:.08em;margin-bottom:4px">'
          + slTrendsTeam + ' — ' + (slTrendsMonth === 'all' ? 'Full Season' : slTrendsMonth) + '</div>';
    html += buildTrendsTable(showSeasons, true);
    html += '<div class="trends-section-label" style="color:#aaa;font-size:11px;text-transform:uppercase;letter-spacing:.08em;margin:16px 0 4px">League Average</div>';
  }}
  html += buildTrendsTable(showSeasons, false);
  tableWrap.innerHTML = html;

  // Tooltip on hover
  const tip = document.getElementById('trends-tooltip');
  if (tip) {{
    tableWrap.querySelectorAll('td[title]').forEach(td => {{
      td.addEventListener('mouseenter', () => {{
        tip.textContent = td.title; tip.style.display = 'block';
      }});
      td.addEventListener('mousemove', e => {{
        tip.style.left = (e.clientX + 14) + 'px';
        tip.style.top  = (e.clientY - 10) + 'px';
      }});
      td.addEventListener('mouseleave', () => {{ tip.style.display = 'none'; }});
    }});
  }}
}}

// ─── End Trends Tab ───────────────────────────────────────────────

function slGameCell(g, mvp) {{
  if (g.upcoming && !g.projected) {{
    const lk = n => (n === 'TBA' || /^(Winner|Loser) /.test(n)) ? '<span style="color:var(--ink-3);white-space:nowrap">' + n + '</span>' : teamPageLink(n);
    // bracket slots ("Loser A/B vs Loser C/D") wrap inside the column, the round name on its own line above
    const slot = /^(Winner|Loser) /.test(g.winner) || /^(Winner|Loser) /.test(g.loser);
    return '<td class="sl-game-cell"' + (slot ? ' style="white-space:normal;line-height:1.3"' : '') + '>' +
      (g.label ? '<span style="font-size:0.72rem;color:var(--ink-3)' + (slot ? ';display:block' : '') + '">' + g.label + (slot ? '' : ': ') + '</span>' : '') +
      '<span class="sl-game-winner">' + lk(g.winner) + '</span>' +
      (g.home_team ? ' at ' : ' vs ') +
      '<span class="sl-game-loser">' + lk(g.loser) + '</span>' +
      '</td>';
  }}
  if (g.upcoming) {{
    const p = (g.score || '').split('-');
    return '<td class="sl-game-cell">' +
      '<span class="sl-game-winner">' + teamPageLink(g.winner) + '</span>' +
      '<span class="sl-score"> ' + (p[0] || '') + '</span>' +
      '<span class="sl-net">\u2009' + slNetStr(g.pregame_winner_net) + '</span>, ' +
      '<span class="sl-game-loser">' + teamPageLink(g.loser) + '</span>' +
      '<span class="sl-score-loser"> ' + (p[1] || '') + '</span>' +
      '<span class="sl-net">\u2009' + slNetStr(g.pregame_loser_net) + '</span>' +
      ' <span style="font-size:0.7rem;color:var(--ink-3)">proj</span>' +
      '</td>';
  }}
  const parts = (g.score || '').split('-');
  const wScore = parts[0] || '', lScore = parts[1] || '';
  const otStr = g.overtimes > 0 ? '<span class="sl-ot"> (' + (g.overtimes > 1 ? g.overtimes : '') + 'OT)</span>' : '';
  const wNet = slNetStr(g.pregame_winner_net);
  const lNet = slNetStr(g.pregame_loser_net);
  const wLink = teamPageLink(g.winner);
  const lLink = teamPageLink(g.loser);
  return '<td class="sl-game-cell">' +
    '<span class="sl-game-winner">' + wLink + '</span>' +
    '<span class="sl-score"> ' + wScore + '</span>' +
    (wNet ? '<span class="sl-net">\u2009' + wNet + '</span>' : '') +
    ', ' +
    '<span class="sl-game-loser">' + lLink + '</span>' +
    '<span class="sl-score-loser"> ' + lScore + '</span>' +
    (lNet ? '<span class="sl-net">\u2009' + lNet + '</span>' : '') +
    otStr + (mvp ? slMvpLine(g) : '') +
    '</td>';
}}
// KenPom's MVP line under a played game: best game score on the winning team, "13p/1r/3b/1s" (points always, the
// rest when not 0; rebounds, assists, blocks, steals)
function slMvpLine(g) {{
  const m = g.mvp; if (!m) return '';
  const st = [m.pts + 'p'].concat([[m.reb, 'r'], [m.ast, 'a'], [m.blk, 'b'], [m.stl, 's']].filter(x => x[0] > 0).map(x => x[0] + x[1])).join('/');
  return '<div class="sl-mvp" style="font-weight:400">MVP: <span style="color:var(--ink-2,#333)">' + m.name + '</span> (' + st + ')</div>';
}}

function slGameRow(g, idx, cols) {{
  const wpW = Math.round((g.pregame_model_wp_winner || 0) * 100);
  const wpL = 100 - wpW;
  let detail = '', value = '';
  if (cols === 'dominance') {{
    detail = '<td class="sl-detail-cell">' + g.margin + ' pts</td>';
    value  = '<td class="sl-val-cell">' + g.dominance_score + '</td>';
  }} else if (cols === 'upsets') {{
    const cls = wpW <= 35 ? ' sl-wp-low' : '';
    detail = '<td class="sl-detail-cell' + cls + '">' + wpW + '%</td>';
    value  = '<td class="sl-val-cell">' + g.upset_score + '</td>';
  }} else if (cols === 'tension') {{
    const ot = g.overtimes > 0 ? (g.overtimes > 1 ? g.overtimes + 'OT' : 'OT') : '\u2014';
    // play-by-play games also show lead changes / ties (title: late closeness, comeback)
    const flow = g.lead_changes != null ? ` <span style="color:#777;font-size:0.75rem" title="Last 10:00 within 5: ${{Math.round(100 * g.close_late)}}% · winner came back from ${{g.comeback}}">· ${{g.lead_changes}} LC / ${{g.ties}} T</span>` : '';
    detail = '<td class="sl-detail-cell">' + g.margin + ' / ' + ot + flow + '</td>';
    value  = '<td class="sl-val-cell">' + g.tension_score + '</td>';
  }} else if (cols === 'dominance_pbp') {{
    detail = '<td class="sl-detail-cell">' + g.margin + ' pts</td>';
    value  = '<td class="sl-val-cell">' + g.dominance_pbp + '</td>';
  }} else if (cols === 'tension_pbp') {{
    const ot = g.overtimes > 0 ? (g.overtimes > 1 ? g.overtimes + 'OT' : 'OT') : '\u2014';
    detail = '<td class="sl-detail-cell">' + g.margin + ' / ' + ot + '</td>';
    value  = '<td class="sl-val-cell">' + g.tension + '</td>';
  }} else if (cols === 'excitement') {{
    detail = '<td class="sl-detail-cell">' + g.lead_changes + ' / ' + g.ties + '</td>';
    value  = '<td class="sl-val-cell">' + g.excitement + '</td>';
  }} else if (cols === 'minwp') {{
    detail = '<td class="sl-detail-cell">' + g.max_deficit + '</td>';
    value  = '<td class="sl-val-cell">' + g.min_wp + '%</td>';
  }} else if (cols === 'maxdef') {{
    detail = '<td class="sl-detail-cell">' + g.min_wp + '%</td>';
    value  = '<td class="sl-val-cell">' + g.max_deficit + '</td>';
  }} else if (cols === 'window') {{
    detail = '<td class="sl-detail-cell">+' + g.max_lead + ' / \u2212' + g.max_deficit + '</td>';
    value  = '<td class="sl-val-cell">' + g.window + '</td>';
  }} else if (cols === 'busts') {{
    const exp = g.pregame_model_margin_a != null ? Math.abs(g.pregame_model_margin_a).toFixed(1) : '\u2014';
    detail = '<td class="sl-detail-cell">\u00b1' + exp + '</td>';
    value  = '<td class="sl-val-cell">' + g.bust_score + '</td>';
  }} else if (cols === 'fanmatch') {{
    const cls = wpW <= 35 ? ' sl-wp-low' : '';
    const ot = g.overtimes > 0 ? (g.overtimes > 1 ? g.overtimes + 'OT' : 'OT') : '';
    const otTxt = ot ? ' <span style="font-size:0.7rem;color:#888">' + ot + '</span>' : '';
    detail = g.upcoming && !g.projected ? '<td class="sl-detail-cell">\u2014</td>'
      : '<td class="sl-detail-cell' + cls + '">' + wpW + '% / ' + wpL + '%</td>';
    // Upset / Dom. / Tension: the same value as that Misc tab (the play-by-play Dominance / Tension from 2026-27), with
    // the game's rank there ("#12") when it made the tab's list
    const R = slFmTabRanks(), gk = g.date + '|' + g.winner + '|' + g.loser;
    const rk = r => r ? '<div style="color:#0d47a1;font-weight:700;font-size:0.72rem;line-height:1.1">#' + r + '</div>' : '';
    const upsetVal = (g.upset_score != null && g.upset_score > 0) ? g.upset_score + rk(R.upsets[gk]) : '\u2014';
    const dv = slFmVal(g, 'dom'), tv = slFmVal(g, 'tension');
    const domVal   = dv != null ? dv + rk(R.dominance[gk]) : '\u2014';
    const tenVal   = tv != null ? tv + rk(R.tension[gk]) : '\u2014';
    value = '<td class="sl-val-cell">' + (g.fanmatch_score != null ? g.fanmatch_score : '\u2014') + otTxt + '</td>'
          + '<td class="sl-val-cell" style="color:#aaa">' + upsetVal + '</td>'
          + '<td class="sl-val-cell" style="color:#aaa">' + domVal + '</td>'
          + '<td class="sl-val-cell" style="color:#aaa">' + tenVal + '</td>';
  }}
  const site = g.home_team || (g.host ? g.host + ' (N)' : 'Neutral');
  const gameGoldCls = (g.winner === 'Moorpark' || g.loser === 'Moorpark') ? ' class="mp-gold-row"' : '';
  const boxTd = cols === 'fanmatch' && g.upcoming
    ? '<td style="text-align:center;color:var(--ink-3)">\u2014</td>'
    : cols === 'fanmatch'
    ? `<td style="text-align:center"><a href="#" onclick="openBoxScore('${{g.date}}','${{g.winner}}','${{g.loser}}');return false" style="color:#0d47a1;font-weight:700;text-decoration:none">Box</a></td>`
    : '';
  return `<tr${{gameGoldCls}}><td class="sl-rank">${{idx + 1}}</td>` +
         `<td class="sl-date-cell">${{g.upcoming && g.time ? g.time : g.date}}</td>` +
         slGameCell(g, cols === 'fanmatch') +
         boxTd +
         `<td class="sl-loc-cell">${{site}}</td>` +
         detail + value + '</tr>';
}}

function slRenderTab(tab) {{
  const sl = activeStorylines();
  const pbp = slPbpSeason();
  const map = {{
    dominance: pbp ? sl.pbp_dominance : sl.dominant_wins,
    upsets:    sl.upsets,
    tension:   pbp ? sl.pbp_tension : sl.tension_games,
    busts:     sl.bust_games,
    excitement: sl.pbp_excitement,
    minwp:     sl.pbp_min_wp,
    maxdef:    sl.pbp_max_deficit,
    window:    sl.pbp_window,
  }};
  const games = map[tab] || [];
  const body = document.getElementById('sl-body-' + tab);
  if (!body) return;
  const cols = pbp && (tab === 'dominance' || tab === 'tension') ? tab + '_pbp' : tab;
  if (tab === 'dominance' || tab === 'tension') {{
    const th = document.getElementById('sl-th-' + tab);
    if (th) th.textContent = tab === 'dominance' ? 'Margin' : 'Margin / OT';
  }}
  body.innerHTML = games.map((g, i) => slGameRow(g, i, cols)).join('');
}}

function slInitFanmatch() {{
  const fm = activeStorylines().fanmatch_games || [];
  // Build sorted unique date list (chronological)
  const seen = {{}};
  fm.forEach(g => seen[g.date] = true);
  slFanmatchDates = Object.keys(seen).sort((a, b) => {{
    const [am, ad, ay] = a.split('/').map(Number);
    const [bm, bd, by] = b.split('/').map(Number);
    return (ay * 10000 + am * 100 + ad) - (by * 10000 + bm * 100 + bd);
  }});
  // Default to today, else the next day with games, else the most recent one
  const _now = new Date(), _tNum = _now.getFullYear() * 10000 + (_now.getMonth() + 1) * 100 + _now.getDate();
  const _next = slFanmatchDates.findIndex(s => {{ const [m, d, y] = s.split('/').map(Number); return y * 10000 + m * 100 + d >= _tNum; }});
  slFanmatchIdx = _next >= 0 ? _next : slFanmatchDates.length - 1;
  slSetFanmatchDate(slFanmatchDates[slFanmatchIdx]);
}}

function slSetFanmatchDate(dateStr) {{
  const input = document.getElementById('sl-date-input');
  if (input && dateStr) {{
    const [m, d, y] = dateStr.split('/');
    input.value = y + '-' + m.padStart(2, '0') + '-' + d.padStart(2, '0');
  }}
  slRenderFanmatch(dateStr);
}}

function slCalStep(dir) {{
  slFanmatchIdx = Math.max(0, Math.min(slFanmatchDates.length - 1, slFanmatchIdx + dir));
  slSetFanmatchDate(slFanmatchDates[slFanmatchIdx]);
}}

function slCalJump() {{
  const val = document.getElementById('sl-date-input').value;
  if (!val) return;
  const [y, m, d] = val.split('-');
  const target = parseInt(m) + '/' + parseInt(d) + '/' + y;
  // Find nearest date in list
  let best = 0, bestDiff = Infinity;
  const [ty, tm, td] = [parseInt(y), parseInt(m), parseInt(d)];
  const tNum = ty * 10000 + tm * 100 + td;
  slFanmatchDates.forEach((s, i) => {{
    const [sm, sd, sy] = s.split('/').map(Number);
    const diff = Math.abs((sy * 10000 + sm * 100 + sd) - tNum);
    if (diff < bestDiff) {{ bestDiff = diff; best = i; }}
  }});
  slFanmatchIdx = best;
  slRenderFanmatch(slFanmatchDates[slFanmatchIdx]);
}}

// FanMatch -> Ratings archive (KenPom's): the ratings the morning of the date (ratings_archive: rebuilt from the games
// before it, so it changes only when an earlier game's stats come in late) next to the current ones, with the changes.
let slArchOpen = false, slArchSort = ['mr', true];
// lower is better for the ranks and DRtg: those start ascending; the rest start highest first
function slArchSortBy(k) {{ slArchSort = slArchSort[0] === k ? [k, !slArchSort[1]] : [k, ['mr', 'cr', 'md', 'cd', 'team', 'conf'].includes(k)]; slRenderArchive(); }}
function slArchToggle() {{ slArchOpen = !slArchOpen; slRenderArchive(); }}
function slRenderArchive() {{
  const box = document.getElementById('sl-archive'), tbl = document.getElementById('sl-fm-table'), lnk = document.getElementById('sl-arch-link');
  const lotn = document.getElementById('sl-lotn');
  if (!box) return;
  if (lnk) lnk.textContent = slArchOpen ? '(FanMatch)' : '(Ratings archive)';
  box.style.display = slArchOpen ? 'block' : 'none'; if (tbl) tbl.style.display = slArchOpen ? 'none' : ''; if (lotn) lotn.style.display = slArchOpen ? 'none' : '';
  if (!slArchOpen) return;
  const A = RATINGS_ARCHIVE || {{}}, days = A.days || {{}}, teams = A.teams || [];
  const dateStr = slFanmatchDates[slFanmatchIdx] || '';
  const raw = days[dateStr], curRaw = A.cur;
  if (!raw || !curRaw) {{ box.innerHTML = '<div style="text-align:center;color:#555;padding:24px">No ratings for this date</div>'; return; }}
  // [rank, net, ORtg, DRtg, AdjT] per team, ranked by net
  const withRank = R => {{ const rows = R.map(r => r ? [0, r[0] - r[1], r[0], r[1], r[2]] : null); rows.map((r, k) => r ? [k, r[1]] : null).filter(Boolean).sort((a, b) => b[1] - a[1]).forEach(([k], j) => {{ rows[k][0] = j + 1; }}); return rows; }};
  const M = withRank(raw), C = withRank(curRaw);
  const rk = (rows, i, desc) => {{ const v = rows.map((r, k) => r && r[i] ? [k, r[i]] : null).filter(Boolean).sort((a, b) => desc ? b[1] - a[1] : a[1] - b[1]); const o = {{}}; v.forEach(([k], j) => o[k] = j + 1); return o; }};
  const mo = rk(M, 2, 1), md = rk(M, 3, 0), mt = rk(M, 4, 1), co = rk(C, 2, 1), cd = rk(C, 3, 0), ct = rk(C, 4, 1);
  const conf = {{}}; (TEAM_DATA || []).forEach(t => {{ conf[t.team] = t.conference || ''; }});
  const [mm, dd, yy] = dateStr.split('/').map(Number), when = new Date(yy, mm - 1, dd).toLocaleDateString('en-US', {{ weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' }});
  const f1 = v => v ? v.toFixed(1) : '—', sg = v => (v > 0 ? '+' : '') + v.toFixed(1), small = r => r ? `<span style="color:#888;font-size:0.72rem">${{r}}</span>` : '';
  const chg = (v, dp) => !v ? '' : `<span style="color:${{v > 0 ? '#2e7d32' : '#c62828'}};font-weight:600">${{v > 0 ? '+' : ''}}${{dp ? v.toFixed(dp) : v}}</span>`;
  // sortable: every column (slArchSort: [key, ascending]); default the morning rank
  const val = (t, k) => {{ const m = M[k], c = C[k] || m; return {{ team: t, conf: conf[t] || '', mr: m[0], mn: m[1], mo: m[2], md: m[3], mt: m[4], cr: c[0], cn: c[1], co: c[2], cd: c[3], ct: c[4],
    xr: m[0] - c[0], xn: c[1] - m[1], xt: m[4] && c[4] ? c[4] - m[4] : -999 }}; }};
  const [sk, sa] = slArchSort;
  const rows = teams.map((t, k) => [t, k]).filter(([, k]) => M[k]).sort((a, b) => {{
    const va = val(a[0], a[1])[sk], vb = val(b[0], b[1])[sk];
    const c = typeof va === 'string' ? va.localeCompare(vb) : va - vb;
    return (sa ? c : -c) || M[a[1]][0] - M[b[1]][0];
  }}).map(([t, k]) => {{
    const m = M[k], c = C[k] || m, bg = t === 'Moorpark' ? 'background:#ffe599;' : '', td = (v, x) => `<td class="sl-th-r" style="${{bg}}${{x || ''}}">${{v}}</td>`;
    return '<tr>' + td(m[0], 'color:#888') + `<td style="${{bg}}">${{teamPageLink(t, 'color:#000;text-decoration:none;font-weight:600')}}</td><td style="${{bg}}color:#555;font-size:0.8rem">${{conf[t] || ''}}</td>`
      + td(sg(m[1]), 'font-weight:700') + td(f1(m[2]) + ' ' + small(mo[k])) + td(f1(m[3]) + ' ' + small(md[k])) + td(f1(m[4]) + ' ' + small(mt[k]))
      + td(c[0], 'color:#888;border-left:2px solid #ccc') + td(sg(c[1]), 'font-weight:700') + td(f1(c[2]) + ' ' + small(co[k])) + td(f1(c[3]) + ' ' + small(cd[k])) + td(f1(c[4]) + ' ' + small(ct[k]))
      + td(chg(m[0] - c[0]), 'border-left:2px solid #ccc') + td(chg(+(c[1] - m[1]).toFixed(1), 1)) + td(m[4] && c[4] ? chg(+(c[4] - m[4]).toFixed(1), 1) : '') + '</tr>';
  }}).join('');
  box.innerHTML = `<div style="text-align:center;font-weight:700;margin:0 0 4px">Ratings the morning of ${{when}}</div>`
    + `<div style="text-align:center;color:#888;font-size:0.75rem;margin:0 0 10px">From the games before ${{dateStr}}; a day changes only when an earlier game's stats come in late</div>`
    + '<div class="sl-table-outer"><div class="sl-table-wrap"><table class="sl-table"><thead><tr>'
    + '<th colspan="7" style="text-align:center">Ratings on ' + dateStr + '</th><th colspan="5" style="text-align:center;border-left:2px solid #ccc">Current ratings</th><th colspan="3" style="text-align:center;border-left:2px solid #ccc">Change</th></tr><tr>'
    + [['mr', 'Rk', 1], ['team', 'Team', 0], ['conf', 'Conf', 0], ['mn', 'NetRtg', 1], ['mo', 'ORtg', 1], ['md', 'DRtg', 1], ['mt', 'AdjT', 1],
       ['cr', 'Rk', 1, 1], ['cn', 'NetRtg', 1], ['co', 'ORtg', 1], ['cd', 'DRtg', 1], ['ct', 'AdjT', 1],
       ['xr', 'Rk', 1, 1], ['xn', 'Net', 1], ['xt', 'AdjT', 1]].map(([k, l, r, bl]) => `<th class="${{r ? 'sl-th-r' : ''}}" style="cursor:pointer${{bl ? ';border-left:2px solid #ccc' : ''}}" onclick="slArchSortBy('${{k}}')">${{l}}${{sk === k ? (sa ? ' ▴' : ' ▾') : ''}}</th>`).join('')
    + '</tr></thead><tbody>' + rows + '</tbody></table></div></div>';
}}
// FanMatch's sortable columns and the Misc tabs' ranks (each tab's list: its top games, in order)
let slFmSort = null;   // [key, ascending]; null = FanMatch's own order
function slFmVal(g, k) {{
  if (k === 'fanmatch') return g.fanmatch_score != null ? g.fanmatch_score : null;
  if (k === 'upset') return g.upset_score != null && g.upset_score > 0 ? g.upset_score : null;
  const pbp = slPbpSeason();
  if (k === 'dom') return pbp && g.dominance_pbp != null ? g.dominance_pbp : g.dominance_score != null ? g.dominance_score : null;
  if (k === 'tension') return pbp && g.tension != null ? g.tension : g.tension_score != null ? g.tension_score : null;
  return null;
}}
let __slFmRanks = null, __slFmRanksFor = null;
function slFmTabRanks() {{
  const sl = activeStorylines();
  if (__slFmRanks && __slFmRanksFor === sl) return __slFmRanks;
  const pbp = slPbpSeason(), m = L => {{ const o = {{}}; (L || []).forEach((g, i) => {{ o[g.date + '|' + g.winner + '|' + g.loser] = i + 1; }}); return o; }};
  __slFmRanks = {{ upsets: m(sl.upsets), dominance: m(pbp ? sl.pbp_dominance : sl.dominant_wins), tension: m(pbp ? sl.pbp_tension : sl.tension_games) }};
  __slFmRanksFor = sl;
  return __slFmRanks;
}}
function slFmSortBy(k) {{
  slFmSort = slFmSort && slFmSort[0] === k ? [k, !slFmSort[1]] : [k, false];
  slRenderFanmatch(slFanmatchDates[slFanmatchIdx]);
}}
function slRenderFanmatch(dateStr) {{
  const fm = (activeStorylines().fanmatch_games || []).filter(g => g.date === dateStr);
  const body = document.getElementById('sl-body-fanmatch');
  const lbl  = document.getElementById('sl-cal-date-label');
  const cnt  = document.getElementById('sl-cal-count');
  const prev = document.getElementById('sl-cal-prev');
  const next = document.getElementById('sl-cal-next');
  if (lbl) lbl.textContent = dateStr || '';
  const _proj = fm.filter(g => g.upcoming && g.projected).length;
  const _sched = fm.filter(g => g.upcoming && !g.projected).length;
  if (cnt) cnt.textContent = fm.length + ' game' + (fm.length !== 1 ? 's' : '')
    + (_proj ? ' \u00b7 ' + (_proj === fm.length ? 'projected' : _proj + ' projected') : '')
    + (_sched ? ' \u00b7 ' + (_sched === fm.length ? 'scheduled' : _sched + ' not projected yet') : '');
  if (prev) prev.disabled = slFanmatchIdx <= 0;
  if (next) next.disabled = slFanmatchIdx >= slFanmatchDates.length - 1;
  if (slArchOpen) setTimeout(slRenderArchive, 0);
  // Line o' the Night
  const lotnEl = document.getElementById('sl-lotn');
  if (lotnEl) {{
    const lotn = (activeStorylines().lines_of_night || {{}}), lotn2 = (activeStorylines().lines_of_night_2 || {{}});
    const l = lotn[dateStr];
    // KenPom's #1 and #2 lines of the night
    const lineHtml = (l, n) => {{
      const shotLine = l.twom + '-' + l.twoa + ' 2\\'s, ' + l.tpm + '-' + l.tpa + ' 3\\'s, ' + l.ftm + '-' + l.fta + ' FT\\'s';
      const extras = [];
      if (l.reb  > 0) extras.push(l.reb  + ' Reb'    + (l.reb  !== 1 ? 's' : ''));
      if (l.ast  > 0) extras.push(l.ast  + ' Assist'  + (l.ast  !== 1 ? 's' : ''));
      if (l.stl  > 0) extras.push(l.stl  + ' Stl'    + (l.stl  !== 1 ? 's' : ''));
      if (l.blk  > 0) extras.push(l.blk  + ' Blk'    + (l.blk  !== 1 ? 's' : ''));
      const extStr = extras.length ? ' \u2022 ' + extras.join(' \u2022 ') : '';
      return n + '. <span class="lotn-player">' + l.name + ', ' + l.team + '</span>'
        + ' \u2022 <span class="lotn-pts">' + l.pts + ' pts</span> (' + shotLine + ')'
        + extStr + ' \u2022 GS: ' + l.game_score;
    }};
    if (l) {{
      const l2 = lotn2[dateStr], more = Array.isArray(l2) ? l2 : l2 ? [l2] : [];
      lotnEl.innerHTML = '<div class="lotn-wrap"><span class="lotn-label">Line' + (more.length ? 's' : '') + ' o\\' the Night:</span>'
        + lineHtml(l, 1) + more.map((x, i) => '<div style="margin-top:2px">' + lineHtml(x, i + 2) + '</div>').join('')
        + '</div>';
    }} else {{
      lotnEl.innerHTML = '';
    }}
    // Records set that night: only when there is one
    const recs = __recEntries(r => __recSameDay(r[0], dateStr));
    if (recs.length) lotnEl.innerHTML += '<div class="lotn-wrap"><span class="lotn-label">Records:</span>' + recs.map(e => __recLine(e)).join('') + '</div>';
  }}
  if (!body) return;
  body.innerHTML = fm.length
    ? (slFmSort ? fm.slice().sort((a, b) => {{ const va = slFmVal(a, slFmSort[0]), vb = slFmVal(b, slFmSort[0]);
        if (va == null || vb == null) return (va == null) - (vb == null);   // games without one last
        return slFmSort[1] ? va - vb : vb - va; }}) : fm).map((g, i) => slGameRow(g, i, 'fanmatch')).join('')
    : '<tr><td colspan="10" style="text-align:center;color:#555;padding:24px">No games on this date</td></tr>';

  // Daily summary stats
  const summaryEl = document.getElementById('sl-lotn');
  // Projected (not yet played) games stay out of the results summary
  const fmAll = fm;
  {{ const fm = fmAll.filter(g => !g.upcoming);
  if (summaryEl && fm.length) {{
    // Favorites record
    const favWins = fm.filter(g => g.pregame_model_wp_winner >= 0.5).length;
    const favTotal = fm.length;
    // Expected wins = sum of win probabilities
    const expWins = fm.reduce((s, g) => s + (g.pregame_model_wp_winner || 0.5), 0);
    // MAE of predicted margin
    const gamesWithPred = fm.filter(g => g.pregame_model_margin_a != null);
    const mae = gamesWithPred.length
      ? (gamesWithPred.reduce((s, g) => s + Math.abs(Math.abs(g.pregame_model_margin_a) - g.margin), 0) / gamesWithPred.length).toFixed(1)
      : null;
    // Today's averages
    const avgPts = (fm.reduce((s, g) => {{
      const [ws, ls] = g.score.split('-').map(Number);
      return s + ws + ls;
    }}, 0) / fm.length).toFixed(1);
    const gamesWithPoss = fm.filter(g => g.possessions > 0);
    const avgPoss = gamesWithPoss.length
      ? (gamesWithPoss.reduce((s, g) => s + g.possessions, 0) / gamesWithPoss.length).toFixed(1)
      : null;
    const avgEff = gamesWithPoss.length
      ? (gamesWithPoss.reduce((s, g) => s + g.winner_ortg + g.winner_drtg, 0) / (2 * gamesWithPoss.length)).toFixed(1)
      : null;
    const bull = ' \u2022 ';
    let summaryHtml = summaryEl.innerHTML;
    // Append summary line after existing LOTN content
    const parts = [];
    if (mae != null) parts.push('Mean abs. error of predicted margin: <b>' + mae + '</b>');
    parts.push('Record of favorites: <b>' + favWins + '-' + (favTotal - favWins) + '</b> (expected: <b>' + expWins.toFixed(1) + '-' + (favTotal - expWins).toFixed(1) + '</b>)');
    const statParts = [];
    statParts.push('Pts/game: <b>' + avgPts + '</b>');
    if (avgEff) statParts.push('Avg efficiency: <b>' + avgEff + '</b>');
    if (avgPoss) statParts.push('Poss/40 min: <b>' + avgPoss + '</b>');
    const summaryLine = '<div class="lotn-wrap" style="margin-top:6px;font-size:0.78rem">'
      + '<span class="lotn-label" style="font-size:0.68rem">Today\\'s Summary:</span>'
      + parts.join(bull) + bull + statParts.join(bull)
      + '</div>';
    summaryEl.innerHTML = summaryHtml + summaryLine;
  }} }}
  const fmProj = fmAll.filter(g => g.upcoming && g.projected);
  if (summaryEl && fmProj.length) {{
    const expFav = fmProj.reduce((s, g) => s + (g.pregame_model_wp_winner || 0.5), 0);
    const projPts = (fmProj.reduce((s, g) => {{ const [a, b] = g.score.split('-').map(Number); return s + a + b; }}, 0) / fmProj.length).toFixed(1);
    summaryEl.innerHTML += '<div class="lotn-wrap" style="margin-top:6px;font-size:0.78rem">'
      + '<span class="lotn-label" style="font-size:0.68rem">Projected:</span>'
      + fmProj.length + ' game' + (fmProj.length !== 1 ? 's' : '') + ' \u2022 Favorites expected: <b>' + expFav.toFixed(1) + '-' + (fmProj.length - expFav).toFixed(1) + '</b>'
      + ' \u2022 Projected pts/game: <b>' + projPts + '</b>'
      + '<br><span style="color:#93a0ad">Only games where both teams have played 5+ games this season; ratings still blend in last season’s as they fade.</span></div>';
  }}
}}
// ─────────────────────────────────────────────────────────────────────

// --- Floating OPP ADJ tooltip ---
(function() {{
  const tip = document.getElementById('opp-float-tip');
  document.addEventListener('mouseenter', function(e) {{
    const wrap = __closest(e.target, '.opp-bar-wrap');
    if (!wrap) return;
    const msg = wrap.dataset.opptip;
    if (!msg) return;
    tip.textContent = msg;
    tip.style.display = 'block';
    const rect = wrap.getBoundingClientRect();
    const tipW = 240;
    let left = rect.left + rect.width / 2 - tipW / 2;
    if (left < 4) left = 4;
    if (left + tipW > window.innerWidth - 4) left = window.innerWidth - tipW - 4;
    tip.style.left = left + 'px';
    tip.style.width = tipW + 'px';
    tip.className = '';
    tip.style.top = '';
    const tipH = tip.offsetHeight;
    if (rect.top - tipH - 10 > 0) {{
      tip.classList.add('above');
      tip.style.top = (rect.top - tipH - 10) + 'px';
    }} else {{
      tip.classList.add('below');
      tip.style.top = (rect.bottom + 10) + 'px';
    }}
  }}, true);
  document.addEventListener('mouseleave', function(e) {{
    const wrap = __closest(e.target, '.opp-bar-wrap');
    if (!wrap) return;
    tip.style.display = 'none';
  }}, true);
}})();

// --- Floating PACE ADJ tooltip ---
(function() {{
  const tip = document.getElementById('pace-float-tip');
  document.addEventListener('mouseenter', function(e) {{
    const wrap = __closest(e.target, '.pace-bar-wrap');
    if (!wrap) return;
    const msg = wrap.dataset.pacetip;
    if (!msg) return;
    tip.textContent = msg;
    tip.style.display = 'block';
    const rect = wrap.getBoundingClientRect();
    const tipW = 240;
    let left = rect.left + rect.width / 2 - tipW / 2;
    if (left < 4) left = 4;
    if (left + tipW > window.innerWidth - 4) left = window.innerWidth - tipW - 4;
    tip.style.left = left + 'px';
    tip.style.width = tipW + 'px';
    tip.className = '';
    tip.style.top = '';
    const tipH = tip.offsetHeight;
    if (rect.top - tipH - 10 > 0) {{
      tip.classList.add('above');
      tip.style.top = (rect.top - tipH - 10) + 'px';
    }} else {{
      tip.classList.add('below');
      tip.style.top = (rect.bottom + 10) + 'px';
    }}
  }}, true);
  document.addEventListener('mouseleave', function(e) {{
    const wrap = __closest(e.target, '.pace-bar-wrap');
    if (!wrap) return;
    tip.style.display = 'none';
  }}, true);
}})();

// --- Floating game tooltip for the team-page Form card bars ---
(function() {{
  const tip = document.getElementById('td-form-tip');
  document.addEventListener('mouseenter', function(e) {{
    const wrap = __closest(e.target, '.td-bar-wrap');
    if (!wrap || !tip) return;
    const msg = wrap.dataset.gametip;
    if (!msg) return;
    tip.innerHTML = msg;
    tip.style.display = 'block';
    const rect = wrap.getBoundingClientRect();
    const tipW = 260;
    let left = rect.left + rect.width / 2 - tipW / 2;
    if (left < 4) left = 4;
    if (left + tipW > window.innerWidth - 4) left = window.innerWidth - tipW - 4;
    tip.style.left = left + 'px';
    tip.style.width = tipW + 'px';
    tip.className = '';
    tip.style.top = '';
    const tipH = tip.offsetHeight;
    if (rect.top - tipH - 10 > 0) {{
      tip.classList.add('above');
      tip.style.top = (rect.top - tipH - 10) + 'px';
    }} else {{
      tip.classList.add('below');
      tip.style.top = (rect.bottom + 10) + 'px';
    }}
  }}, true);
  document.addEventListener('mouseleave', function(e) {{
    const wrap = __closest(e.target, '.td-bar-wrap');
    if (!wrap || !tip) return;
    tip.style.display = 'none';
  }}, true);
  // Hide the tip when a bar is clicked — the box score modal opens on top
  document.addEventListener('click', function(e) {{
    if (tip && __closest(e.target, '.td-bar-wrap')) tip.style.display = 'none';
  }}, true);
}})();
</script>
</body>
</html>"""
    return html, season_files


def main():
    parser = argparse.ArgumentParser(description="Generate the standalone CCC leaderboard HTML")
    parser.add_argument("--fast", action="store_true", help="Build current-season data only")
    parser.add_argument("--cache", action="store_true", help="Reuse cached datasets when available")
    parser.add_argument("--refresh-cache", action="store_true", help="Rebuild cached datasets")
    parser.add_argument("--output", default=str(OUTPUT), help="Output HTML path")
    args = parser.parse_args()

    use_cache = args.cache or args.refresh_cache

    _fp = {}

    def season_fp(code):
        """A past season's fingerprint: its stats / schedule files (path, size, modified time) and this script and
        ccc_config.py, so a cached dataset rebuilds when a box score, a name fix or the code changes (it never did: a
        cache built before the 11/28 name fixes brought Dominik Contrearas and Armon "AC" Cole back, and older 2021-22
        stats moved an All-State pick)."""
        if code not in _fp:
            import hashlib
            h = hashlib.md5()
            y = f"20{code[:2]}-{code[2:]}"
            for d in (Path(f"{y} Team Statistics"), Path(f"{y} Teams Schedules")):
                if d.exists():
                    for f in sorted(d.rglob("*.json")):
                        st = f.stat()
                        h.update(f"{f}|{st.st_size}|{int(st.st_mtime)}".encode())
            for f in ("generate_leaderboard.py", "ccc_config.py"):
                if Path(f).exists():
                    h.update(Path(f).read_bytes())
            _fp[code] = h.hexdigest()[:10]
        return _fp[code]

    def dataset(name, builder):
        # The current season always rebuilds (new games every night); --cache only reuses past seasons, and only while
        # the season's files and the code are unchanged (season_fp in the cache name; older copies removed).
        if use_cache and not name.startswith("2627_"):
            code = name.split("_", 1)[0]
            key = f"{name}.{season_fp(code)}" if code.isdigit() else name
            for old in list(_CACHE_DIR.glob(f"{name}.*.v{_CACHE_V}.json")) + [_CACHE_DIR / f"{name}.v{_CACHE_V}.json"]:
                if old.exists() and not old.name.startswith(key + "."):
                    old.unlink()      # an older fingerprint, or the old copy without one
            return _cached_json(key, builder, refresh=args.refresh_cache)
        return builder()

    def log_count(label, data, suffix="loaded"):
        print(f"  {len(data)} {label} {suffix}")

    print("Loading current-season datasets...")
    players = dataset("2627_players", lambda: load_players())
    print(f"  {len(players)} players qualify (30% minutes threshold)")
    teams = dataset("2627_teams", lambda: load_teams())
    log_count("teams", teams)
    height_data = dataset("2627_height", lambda: load_height_data(teams))
    print(f"  {len(height_data.get('ranked', []))} teams with roster-height data loaded")
    conf_players = dataset("2627_conf_players", lambda: load_conf_players())
    log_count("conference-only players", conf_players)
    conf_teams = dataset("2627_conf_teams", lambda: load_conf_teams())
    log_count("conference-only teams", conf_teams)
    # Box-derived subset scopes (current season): Last 5 / Last 10 / Playoffs
    last5_teams = dataset("2627_last5_teams", lambda: load_subset_teams(None, "last5"))
    last10_teams = dataset("2627_last10_teams", lambda: load_subset_teams(None, "last10"))
    playoff_teams = dataset("2627_playoff_teams", lambda: load_subset_teams(None, "playoffs"))
    last5_players = dataset("2627_last5_players", lambda: load_subset_players(None, "last5"))
    last10_players = dataset("2627_last10_players", lambda: load_subset_players(None, "last10"))
    playoff_players = dataset("2627_playoff_players", lambda: load_subset_players(None, "playoffs"))
    log_count("last-10 teams", last10_teams)
    rpi_2627 = dataset("2627_rpi", lambda: compute_rpi(STATS_DIR))
    print(f"  {len(rpi_2627)} teams with 2026-27 RPI computed")
    storylines_current = dataset("2627_storylines", lambda: load_storylines())
    print(f"  {storylines_current.get('games_in_system', 0)} 2026-27 storyline games loaded")
    game_boxes = {"2627": dataset("2627_boxes", lambda: build_game_boxes(STATS_DIR))}
    print(f"  {len(game_boxes['2627'])} 2026-27 game box scores loaded")
    team_rosters = {"2627": dataset("2627_rosters", lambda: load_full_rosters(STATS_DIR))}
    print(f"  {len(team_rosters['2627'])} 2026-27 full team rosters loaded")
    conf_ff = {"2627": dataset("2627_conf_ff", lambda: build_conference_four_factors(STATS_DIR))}
    print(f"  {len(conf_ff['2627'].get('full', []))} 2026-27 conference four-factor rows")
    # opponent ratings (season ORtg/DRtg) for per-game lineup opponent adjustment
    _opp_ratings = {t["team"]: {"ortg": t.get("ortg", 0), "drtg": t.get("drtg", 0)}
                    for t in teams if t.get("ortg")}
    # NET ranks for quad classification (same basis as the leaderboard quad table:
    # rank teams with ORtg>0 by net_rtg desc).
    _ranked_net = sorted([t for t in teams if t.get("ortg", 0) > 0],
                         key=lambda t: -t.get("net_rtg", 0))
    _net_ranks = {t["team"]: i + 1 for i, t in enumerate(_ranked_net)}
    moorpark_lineups = build_moorpark_lineups(opp_ratings=_opp_ratings,
                                              net_ranks=_net_ranks, n_teams=len(_ranked_net))
    if moorpark_lineups:
        print(f"  Moorpark lineups: {moorpark_lineups['team_totals']['lineups_tracked']} units, "
              f"{len(moorpark_lineups['players'])} players")
    # Keys to Victory — one entry per team. "windows" picks which season ranges
    # to build: "5yr" = coach tenure within KEYS_WINDOW (2022-23 to 2026-27), "cur" = one season.
    # Teams whose coach arrived recently / have no stable HC use "cur" only.
    KEYS_TEAMS = [
        {"team": "Moorpark", "coach": "Keith Higgins", "windows": ["5yr", "cur"]},
        {"team": "Allan Hancock", "coach": "Tyson Aye", "windows": ["5yr", "cur"]},
        {"team": "Fullerton", "coach": "Perry Webster", "windows": ["5yr", "cur"]},
        {"team": "San Francisco", "coach": "Justin Labagh", "windows": ["5yr", "cur"]},
        {"team": "Santa Barbara", "coach": "Devin Engebreston", "windows": ["5yr", "cur"]},
        {"team": "Oxnard", "coach": "Ron McClurkin", "windows": ["5yr", "cur"]},
        {"team": "LA Pierce", "coach": "Charles White", "windows": ["5yr", "cur"],
         "seasons": ["2022-23", "2023-24", "2024-25", "2025-26", "2026-27"], "tenure_until": "20261111",
         "cur_coach": "Tarek Abdelsameia (interim)", "cur_since": "20261113"},
        # White coached through 11/11/2026 (Copper Mountain); Abdelsameia (interim) from the Bakersfield game, 11/13
        {"team": "Citrus", "coach": "Brett Lauer", "windows": ["5yr", "cur"]},
        {"team": "San Bernardino Valley", "coach": "Quincy Brewer", "windows": ["5yr", "cur"]},
        {"team": "West LA", "coach": "Anthony Jones", "windows": ["5yr", "cur"]},
        {"team": "East Los Angeles", "coach": "John Mosley", "windows": ["5yr", "cur"]},
        {"team": "Mt. San Antonio", "coach": "Mike Fenison", "windows": ["5yr", "cur"]},
        {"team": "Cerritos", "coach": "Russ May", "windows": ["5yr", "cur"]},
        {"team": "Santiago Canyon", "coach": "Todd Dixon", "windows": ["5yr", "cur"]},
        {"team": "San Diego City", "coach": "Mitch Charlens", "windows": ["5yr", "cur"]},
        {"team": "Mt. San Jacinto", "coach": "Trent Skinner", "windows": ["5yr", "cur"],
         "seasons": ["2022-23", "2023-24", "2024-25", "2025-26"]},
        {"team": "Cypress", "coach": "Andrew Alhadeff", "windows": ["5yr", "cur"]},
        {"team": "Santa Ana", "coach": "David Breig", "windows": ["5yr", "cur"]},
        {"team": "San Diego Miramar", "coach": "Nick Gehler", "windows": ["5yr", "cur"]},
        {"team": "Palomar", "coach": "Ivan Patterson", "windows": ["5yr", "cur"],
         "seasons": ["2022-23", "2023-24", "2024-25", "2025-26"]},
        {"team": "MiraCosta", "coach": "Rob Robinson", "windows": ["5yr", "cur"],
         "seasons": ["2022-23", "2023-24", "2024-25", "2025-26"]},
        {"team": "Bakersfield", "coach": "Greg McCall", "windows": ["5yr", "cur"],
         "seasons": ["2024-25", "2025-26"]},
        {"team": "Southwestern", "coach": "Tyrone Shelley", "windows": ["5yr", "cur"],
         "seasons": ["2022-23", "2023-24", "2024-25", "2025-26"]},
        {"team": "Sequoias", "coach": "Dallas Jensen", "windows": ["5yr", "cur"]},
        {"team": "Las Positas", "coach": "James Giacomazzi", "windows": ["5yr", "cur"]},
        {"team": "Santa Rosa", "coach": "Craig McMillan", "windows": ["5yr", "cur"]},
        {"team": "Yuba", "coach": "Doug Cornelius", "windows": ["5yr", "cur"]},
        {"team": "Modesto", "coach": "Brice Fantazia", "windows": ["5yr", "cur"],
         "seasons": ["2024-25", "2025-26"]},
        {"team": "San Jose", "coach": "Devin Aye", "windows": ["5yr", "cur"]},
        {"team": "Cosumnes River", "coach": "Jonathan James", "windows": ["5yr", "cur"]},
        {"team": "Foothill", "coach": "Mike Reynoso", "windows": ["5yr", "cur"]},
        {"team": "Sierra", "coach": "Aaron Lawrence", "windows": ["5yr", "cur"],
         "seasons": ["2024-25", "2025-26"]},
        {"team": "Chabot", "coach": "Marquis Glenn", "windows": ["5yr", "cur"],
         "seasons": ["2025-26"]},
        {"team": "Antelope Valley", "coach": "John Taylor", "windows": ["5yr", "cur"]},
        {"team": "Cerro Coso", "coach": "Chris Dugan", "windows": ["5yr", "cur"]},
        {"team": "Canyons", "coach": "Howard Fisher", "windows": ["5yr", "cur"]},
        {"team": "Glendale", "coach": "Vigen Jilizian", "windows": ["5yr", "cur"]},
        {"team": "LA Valley", "coach": "Virgil Watson", "windows": ["5yr", "cur"]},
        {"team": "Santa Monica", "coach": "Malik Bray", "windows": ["5yr", "cur"],
         "seasons": ["2024-25", "2025-26"]},
        {"team": "Irvine Valley", "coach": "Jason Garey", "windows": ["5yr", "cur"],
         "seasons": ["2024-25", "2025-26"]},
        {"team": "Orange Coast", "coach": "Steve Spencer", "windows": ["5yr", "cur"]},
        {"team": "Riverside", "coach": "Andre Wilson", "windows": ["5yr", "cur"],
         "seasons": ["2025-26"]},
        {"team": "Copper Mountain", "coach": "JJ Santa Cruz", "windows": ["5yr", "cur"],
         "seasons": ["2023-24", "2024-25", "2025-26"]},
        {"team": "Desert", "coach": "Robert Romero", "windows": ["5yr", "cur"],
         "seasons": ["2022-23", "2023-24", "2024-25", "2025-26"]},
        {"team": "Victor Valley", "coach": "William Funn", "windows": ["5yr", "cur"],
         "seasons": ["2023-24", "2024-25", "2025-26"]},
        {"team": "Barstow", "coach": "Nick Hilton", "windows": ["5yr", "cur"],
         "seasons": ["2025-26"]},
        # Coaches who started in 2025-26: tenure = 2025-26 and 2026-27.
        {"team": "Cuesta", "coach": "Jamoni Barber", "windows": ["5yr", "cur"],
         "seasons": ["2025-26"]},
        {"team": "Chaffey", "coach": "Mateu Vilakazi", "windows": ["5yr", "cur"],
         "seasons": ["2025-26"]},
        {"team": "Feather River", "coach": "Derek Jensen", "windows": ["5yr", "cur"],
         "seasons": ["2025-26"]},
        {"team": "LA Southwest", "coach": "Mac Cleveland", "windows": ["5yr", "cur"]},
        {"team": "Cabrillo", "coach": "James Page", "windows": ["5yr", "cur"]},
        {"team": "Marin", "coach": "LyRyan Russell", "windows": ["5yr", "cur"]},
        {"team": "San Mateo", "coach": "Mike Marcial", "windows": ["5yr", "cur"]},
        {"team": "Reedley", "coach": "TJ Jennings", "windows": ["5yr", "cur"]},
        {"team": "Ohlone", "coach": "Jordan Lee", "windows": ["5yr", "cur"],
         "seasons": ["2022-23", "2023-24", "2024-25", "2025-26"]},
        {"team": "Diablo Valley", "coach": "Ervin Anderson", "windows": ["5yr", "cur"],
         "seasons": ["2023-24", "2024-25", "2025-26"]},
        {"team": "Redwoods", "coach": "Justin Claus", "windows": ["5yr", "cur"],
         "seasons": ["2025-26"]},
        # Coaches added 2026-06-23 from user (tenure ranges as given).
        {"team": "LA Trade Tech", "coach": "Sherwyn Morgan", "windows": ["5yr", "cur"]},
        {"team": "Contra Costa", "coach": "Miguel Johnson", "windows": ["5yr", "cur"]},
        {"team": "Canada", "coach": "Eddy Harris", "windows": ["5yr", "cur"]},
        {"team": "Los Medanos", "coach": "Derek Domenichelli", "windows": ["5yr", "cur"]},
        {"team": "LA Harbor", "coach": "Tony Carter-Loza", "windows": ["5yr", "cur"]},
        {"team": "Compton", "coach": "Keith Hollimon", "windows": ["5yr", "cur"],
         "seasons": ["2022-23", "2023-24", "2024-25", "2025-26"]},
        # First-year head coaches in 2026-27: this season only, from their first game.
        {"team": "West Valley", "coach": "Danny Yoshikawa", "windows": ["5yr", "cur"],
         "seasons": ["2022-23", "2023-24", "2024-25", "2025-26"], "tenure_ended": True,
         "cur_coach": "Mykel Morse (interim)"},   # Yoshikawa 2019-20 to 2025-26 (to Oregon State, April 2026)
        {"team": "Columbia", "coach": "Rob Hoyt", "windows": ["5yr", "cur"]},
        {"team": "Saddleback", "coach": "Jordan Hamamoto", "windows": ["cur"]},
        {"team": "Palo Verde", "coach": "Kenny Mullins", "windows": ["cur"]},
        {"team": "Lemoore", "coach": "Mark Avila", "windows": ["cur"]},
        {"team": "Pasadena City", "coach": "Marshall Johnson", "windows": ["cur"]},
        {"team": "Ventura", "coach": "Jordan Fleck", "windows": ["cur"]},
        # Added 2026-10-29 from the user's 2026-27 coach list; tenure not confirmed, so the last 5 seasons
        # (labels don't claim "all under" the coach).
        {"team": "American River", "coach": "Mike Lorente", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Butte", "coach": "Jack Martin", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Coalinga", "coach": "Adedokun Olanrewaju", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Cuyamaca", "coach": "Rob Wojtkowski", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "De Anza", "coach": "Joseph Berticevich", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "El Camino", "coach": "Robert Uphoff", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Folsom Lake", "coach": "Bill Benford", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Fresno", "coach": "Rob Haynes", "windows": ["5yr", "cur"]},
        {"team": "Gavilan", "coach": "Henry Anyiam", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Grossmont", "coach": "Doug Weber", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Hartnell", "coach": "Andrew Vasher", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Imperial Valley", "coach": "Hector Vildosola", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Lassen", "coach": "Will Freedman", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Long Beach", "coach": "Barry Barnes", "windows": ["5yr", "cur"]},
        {"team": "Los Angeles City", "coach": "Jason Flowers", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Mendocino", "coach": "Billy Offill", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Merced", "coach": "Amaurys Fermin", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Merritt", "coach": "Derrick Jones", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Monterey Peninsula", "coach": "Blake Spiering", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Napa Valley", "coach": "Steve Ball", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Porterville", "coach": "Matthew Fogarty", "windows": ["cur"]},   # took over for Kyle Wallace (2026-27)
        {"team": "Rio Hondo", "coach": "Steve Johnson", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Sacramento City", "coach": "Brian Chavez", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "San Diego Mesa", "coach": "Travis Nichols", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "San Joaquin Delta", "coach": "Rich Ressa", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Shasta", "coach": "Taylor Angley", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Siskiyous", "coach": "Kyle Heath", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Skyline", "coach": "Justin Piergrossi", "windows": ["5yr", "cur"], "tenure_unknown": True},
        {"team": "Solano", "coach": "Diego Reyes", "windows": ["5yr", "cur"], "tenure_unknown": True},
    ]
    # Teams with a head coach: the last 5 seasons (the last 4 plus 2026-27, 2021-22 dropped) or the coach's tenure
    # if shorter; teams without one (windows ["cur"]): 2026-27 only. Rebuilt nightly as games come in.
    # "cur" switches to 2026-27 at KEYS_MIN_CUR games (before that, last season: a handful of games can't split
    # wins from losses).
    KEYS_CUR, KEYS_PREV, KEYS_MIN_CUR = "2026-27", "2025-26", 5
    KEYS_WINDOW = [x for x in LAST_5_KEYS if x != "2021-22"] + [KEYS_CUR]
    _keys_gp = {t["team"]: t.get("gp", 0) or 0 for t in (teams or [])}

    def _build_team_keys():
        # with_bench=True so the global pool has Bench Pts% → Style Metrics
        # "Bench Points %" gets its Global Win Pct / Global MOV columns too.
        pool5 = load_all_games_keys(KEYS_WINDOW, with_bench=True)
        pools = {s: load_all_games_keys([s], with_bench=True) for s in (KEYS_PREV, KEYS_CUR)}
        out = {}
        for cfg in KEYS_TEAMS:
            tname, coach = cfg["team"], cfg["coach"]
            gp_cur = _keys_gp.get(tname, 0)
            windows = {}
            if "5yr" in cfg["windows"]:
                seasons5 = [x for x in cfg.get("seasons", KEYS_WINDOW) if x in KEYS_WINDOW]
                if not cfg.get("tenure_ended") and not cfg.get("tenure_until"):   # a coach who left: his games only
                    seasons5 += [] if KEYS_CUR in seasons5 else [KEYS_CUR]
                o5 = build_keys(tname, seasons5, global_games=pool5, until=cfg.get("tenure_until"))
                if o5:
                    span = (seasons5[0] if len(seasons5) == 1
                            else f"{seasons5[0]} to {seasons5[-1]}")
                    if cfg.get("tenure_until"):
                        u = cfg["tenure_until"]
                        span = f"{seasons5[0]} to {int(u[4:6])}/{int(u[6:])}/{u[:4]}"
                    o5["label"] = f"{span} (all under {coach})" if coach and not cfg.get("tenure_unknown") else span
                    windows["5yr"] = o5
            if "cur" in cfg["windows"]:
                # no head coach on record (cur-only): this season alone, from its first game; otherwise last
                # season until KEYS_MIN_CUR games
                since = cfg.get("cur_since")
                if since:       # the new coach's games only: count those toward KEYS_MIN_CUR
                    gp_cur = sum(1 for f in Path(".").glob(f"2026-27 Teams Schedules/*/{tname}/2*") if f.name[:8] >= since)
                cur = KEYS_CUR if gp_cur >= KEYS_MIN_CUR or "5yr" not in cfg["windows"] else KEYS_PREV
                oc = build_keys(tname, [cur], global_games=pools[cur], since=since if cur == KEYS_CUR else None)
                if oc:
                    oc["label"] = f"{cur} only" if cur == KEYS_CUR else f"{cur} only (2026-27 from game {KEYS_MIN_CUR})"
                    if cfg.get("cur_coach") and cur == KEYS_CUR:
                        oc["label"] += (f" from {int(since[4:6])}/{int(since[6:])}" if since else "") + f" (under {cfg['cur_coach']})"
                    windows["cur"] = oc
            if windows:
                out[tname] = {"coach": cfg.get("cur_coach") or coach, "windows": windows}
                if cfg.get("tenure_unknown"):
                    out[tname]["tenure_unknown"] = True   # the page doesn't say the seasons were all under the coach
        return out
    team_keys = dataset("2627_team_keys", _build_team_keys)   # rebuilt every run (2026-27 games)
    if team_keys:
        for tname, entry in team_keys.items():
            o = entry["windows"].get("5yr") or entry["windows"].get("cur")
            print(f"  Keys [{tname} / {entry['coach'] or 'no coach'}]: "
                  f"{[k['label'] for k in o['keys']]} ({o['window']}, {o['n_games']} games)")

    empty = []
    empty_storylines = {}
    teams_2025 = conf_teams_2025 = players_2025 = conf_players_2025 = rpi_2526 = empty
    teams_2024 = conf_teams_2024 = players_2024 = conf_players_2024 = rpi_2425 = empty
    teams_2023 = conf_teams_2023 = players_2023 = conf_players_2023 = rpi_2324 = empty
    teams_2022 = conf_teams_2022 = players_2022 = conf_players_2022 = rpi_2223 = empty
    teams_2021 = conf_teams_2021 = players_2021 = conf_players_2021 = rpi_2122 = empty
    teams_2019 = conf_teams_2019 = players_2019 = conf_players_2019 = rpi_1920 = empty
    teams_1819 = conf_teams_1819 = players_1819 = conf_players_1819 = rpi_1819 = empty
    teams_1718 = conf_teams_1718 = players_1718 = conf_players_1718 = rpi_1718 = empty
    teams_1617 = conf_teams_1617 = players_1617 = conf_players_1617 = rpi_1617 = empty
    storylines_2025 = storylines_2024 = storylines_2023 = storylines_2022 = storylines_2021 = empty_storylines
    storylines_2019 = storylines_1819 = storylines_1718 = storylines_1617 = empty_storylines
    champion_data = {
        "2627": infer_champion(STATS_DIR),
        "2526": infer_champion(STATS_DIR_2025),
        "2425": infer_champion(STATS_DIR_2024),
        "2324": infer_champion(STATS_DIR_2023),
        "2223": infer_champion(STATS_DIR_2022),
        "2122": infer_champion(STATS_DIR_2021),
        "1920": None,
        "1819": infer_champion(STATS_DIR_1819),
        "1718": infer_champion(STATS_DIR_1718),
        "1617": infer_champion(STATS_DIR_1617),
    }

    if args.fast:
        print("Fast mode: skipping historical seasons.")
    else:
        season_specs = [
            ("2526", "2025-26", STATS_DIR_2025),
            ("2425", "2024-25", STATS_DIR_2024),
            ("2324", "2023-24", STATS_DIR_2023),
            ("2223", "2022-23", STATS_DIR_2022),
            ("2122", "2021-22", STATS_DIR_2021),
            ("1920", "2019-20", STATS_DIR_2019),
            ("1819", "2018-19", STATS_DIR_1819),
            ("1718", "2017-18", STATS_DIR_1718),
            ("1617", "2016-17", STATS_DIR_1617),
        ]
        loaded = {}
        for key, label, stats_dir in season_specs:
            print(f"Loading {label} datasets...")
            loaded[key] = {
                "stats_dir": stats_dir,
                "teams": dataset(f"{key}_teams", lambda d=stats_dir: load_teams(d)),
                "conf_teams": dataset(f"{key}_conf_teams", lambda d=stats_dir: load_conf_teams(d)),
                "players": dataset(f"{key}_players", lambda d=stats_dir: load_players(d)),
                "conf_players": dataset(f"{key}_conf_players", lambda d=stats_dir: load_conf_players(d)),
                "storylines": dataset(f"{key}_storylines", lambda d=stats_dir: load_storylines(d)),
                "rpi": dataset(f"{key}_rpi", lambda d=stats_dir: compute_rpi(d)),
                "subsets": {
                    "last5_teams": dataset(f"{key}_last5_teams", lambda d=stats_dir: load_subset_teams(d, "last5")),
                    "last10_teams": dataset(f"{key}_last10_teams", lambda d=stats_dir: load_subset_teams(d, "last10")),
                    "playoff_teams": dataset(f"{key}_playoff_teams", lambda d=stats_dir: load_subset_teams(d, "playoffs")),
                    "last5_players": dataset(f"{key}_last5_players", lambda d=stats_dir: load_subset_players(d, "last5")),
                    "last10_players": dataset(f"{key}_last10_players", lambda d=stats_dir: load_subset_players(d, "last10")),
                    "playoff_players": dataset(f"{key}_playoff_players", lambda d=stats_dir: load_subset_players(d, "playoffs")),
                },
            }
            game_boxes[key] = dataset(f"{key}_boxes", lambda d=stats_dir: build_game_boxes(d))
            team_rosters[key] = dataset(f"{key}_rosters", lambda d=stats_dir: load_full_rosters(d))
            conf_ff[key] = dataset(f"{key}_conf_ff", lambda d=stats_dir: build_conference_four_factors(d))
            print(
                f"  {len(loaded[key]['teams'])} teams, "
                f"{len(loaded[key]['players'])} players, "
                f"{loaded[key]['storylines'].get('games_in_system', 0)} storyline games"
            )

        teams_2025 = loaded["2526"]["teams"]
        conf_teams_2025 = loaded["2526"]["conf_teams"]
        players_2025 = loaded["2526"]["players"]
        conf_players_2025 = loaded["2526"]["conf_players"]
        storylines_2025 = loaded["2526"]["storylines"]
        rpi_2526 = loaded["2526"]["rpi"]

        teams_2024 = loaded["2425"]["teams"]
        conf_teams_2024 = loaded["2425"]["conf_teams"]
        players_2024 = loaded["2425"]["players"]
        conf_players_2024 = loaded["2425"]["conf_players"]
        storylines_2024 = loaded["2425"]["storylines"]
        rpi_2425 = loaded["2425"]["rpi"]

        teams_2023 = loaded["2324"]["teams"]
        conf_teams_2023 = loaded["2324"]["conf_teams"]
        players_2023 = loaded["2324"]["players"]
        conf_players_2023 = loaded["2324"]["conf_players"]
        storylines_2023 = loaded["2324"]["storylines"]
        rpi_2324 = loaded["2324"]["rpi"]

        teams_2022 = loaded["2223"]["teams"]
        conf_teams_2022 = loaded["2223"]["conf_teams"]
        players_2022 = loaded["2223"]["players"]
        conf_players_2022 = loaded["2223"]["conf_players"]
        storylines_2022 = loaded["2223"]["storylines"]
        rpi_2223 = loaded["2223"]["rpi"]

        teams_2021 = loaded["2122"]["teams"]
        conf_teams_2021 = loaded["2122"]["conf_teams"]
        players_2021 = loaded["2122"]["players"]
        conf_players_2021 = loaded["2122"]["conf_players"]
        storylines_2021 = loaded["2122"]["storylines"]
        rpi_2122 = loaded["2122"]["rpi"]

        teams_2019 = loaded["1920"]["teams"]
        conf_teams_2019 = loaded["1920"]["conf_teams"]
        players_2019 = loaded["1920"]["players"]
        conf_players_2019 = loaded["1920"]["conf_players"]
        storylines_2019 = loaded["1920"]["storylines"]
        rpi_1920 = loaded["1920"]["rpi"]

        teams_1819 = loaded["1819"]["teams"]
        conf_teams_1819 = loaded["1819"]["conf_teams"]
        players_1819 = loaded["1819"]["players"]
        conf_players_1819 = loaded["1819"]["conf_players"]
        storylines_1819 = loaded["1819"]["storylines"]
        rpi_1819 = loaded["1819"]["rpi"]

        teams_1718 = loaded["1718"]["teams"]
        conf_teams_1718 = loaded["1718"]["conf_teams"]
        players_1718 = loaded["1718"]["players"]
        conf_players_1718 = loaded["1718"]["conf_players"]
        storylines_1718 = loaded["1718"]["storylines"]
        rpi_1718 = loaded["1718"]["rpi"]
        teams_1617 = loaded["1617"]["teams"]
        conf_teams_1617 = loaded["1617"]["conf_teams"]
        players_1617 = loaded["1617"]["players"]
        conf_players_1617 = loaded["1617"]["conf_players"]
        storylines_1617 = loaded["1617"]["storylines"]
        rpi_1617 = loaded["1617"]["rpi"]

    # Subset (Last 5 / Last 10 / Playoffs) datasets by season — current inline, historical lazy.
    subset_by_season = {"2627": {
        "last5_teams": last5_teams, "last10_teams": last10_teams, "playoff_teams": playoff_teams,
        "last5_players": last5_players, "last10_players": last10_players, "playoff_players": playoff_players,
        "splits": dataset("2627_splits", lambda: build_splits(None, teams)),
    }}
    if not args.fast:
        for skey in loaded:
            subset_by_season[skey] = loaded[skey]["subsets"]
            subset_by_season[skey]["splits"] = dataset(
                f"{skey}_splits", lambda k=skey: build_splits(loaded[k]["stats_dir"], loaded[k]["teams"]))

    # Double-doubles / triple-doubles per player-season (Individual Stats DD / TD columns)
    attach_doubles(players, game_boxes.get("2627"))
    for _k, _d in loaded.items() if not args.fast else []:
        if _k in game_boxes:
            attach_doubles(_d["players"], game_boxes[_k])
    html, season_files = generate_html(
        players, teams, conf_players, conf_teams,
        teams_2024=teams_2024, conf_teams_2024=conf_teams_2024,
        players_2024=players_2024, conf_players_2024=conf_players_2024,
        storylines_2024=storylines_2024,
        teams_2023=teams_2023, conf_teams_2023=conf_teams_2023,
        players_2023=players_2023, conf_players_2023=conf_players_2023,
        storylines_2023=storylines_2023,
        teams_2022=teams_2022, conf_teams_2022=conf_teams_2022,
        players_2022=players_2022, conf_players_2022=conf_players_2022,
        storylines_2022=storylines_2022,
        teams_2021=teams_2021, conf_teams_2021=conf_teams_2021,
        players_2021=players_2021, conf_players_2021=conf_players_2021,
        storylines_2021=storylines_2021,
        teams_2019=teams_2019, conf_teams_2019=conf_teams_2019,
        players_2019=players_2019, conf_players_2019=conf_players_2019,
        storylines_2019=storylines_2019,
        teams_1819=teams_1819, conf_teams_1819=conf_teams_1819,
        players_1819=players_1819, conf_players_1819=conf_players_1819,
        storylines_1819=storylines_1819,
        teams_1718=teams_1718, conf_teams_1718=conf_teams_1718,
        players_1718=players_1718, conf_players_1718=conf_players_1718,
        storylines_1718=storylines_1718,
        teams_1617=teams_1617, conf_teams_1617=conf_teams_1617,
        players_1617=players_1617, conf_players_1617=conf_players_1617,
        storylines_1617=storylines_1617,
        rpi_data_2627=rpi_2627, rpi_data_2526=rpi_2526, rpi_data_2425=rpi_2425,
        teams_2025=teams_2025, conf_teams_2025=conf_teams_2025,
        players_2025=players_2025, conf_players_2025=conf_players_2025,
        storylines_2025=storylines_2025,
        rpi_data_2324=rpi_2324, rpi_data_2223=rpi_2223,
        rpi_data_2122=rpi_2122, rpi_data_1920=rpi_1920,
        rpi_data_1819=rpi_1819, rpi_data_1718=rpi_1718, rpi_data_1617=rpi_1617,
        height_data=height_data, storylines_current=storylines_current,
        champion_data=champion_data, game_boxes=game_boxes,
        team_rosters=team_rosters, conf_ff=conf_ff,
        moorpark_lineups=moorpark_lineups,
        team_keys=team_keys,
        subset_by_season=subset_by_season,
    )
    output = Path(args.output)
    # UTF-8 always (Windows' default can't hold the page's characters), and written beside then swapped in, so a
    # failed write never leaves the site an empty page
    tmp = output.with_suffix(".tmp")
    tmp.write_text(html, encoding="utf-8")
    tmp.replace(output)
    season_dir = output.parent / SEASON_DATA_DIR
    season_dir.mkdir(parents=True, exist_ok=True)
    if args.fast:
        # Fast mode only refreshes current-season files; existing past-season
        # files keep serving the other seasons.
        writable = {k: v for k, v in season_files.items()
                    if k in ("boxes_2627.js", "rosters_2627.js", "hof.js") or k.startswith(("lineups_2627_", "records_"))}
        print("Fast mode: past-season data files not rewritten.")
    else:
        writable = season_files
    total = 0
    for filename, content in writable.items():
        (season_dir / filename).write_text(content, encoding="utf-8")
        total += len(content)
    print(f"  Saved: {season_dir}/ ({len(writable)} files, {total // 1024} KB)")
    stamp_season_versions(output)
    logo_src = Path("internal_data/team_logos/png")
    if logo_src.exists():
        logo_dest = output.parent / "team_logos"
        logo_dest.mkdir(parents=True, exist_ok=True)
        for logo in logo_src.glob("*.png"):
            shutil.copy2(logo, logo_dest / logo.name)
    print(f"  Saved: {output} ({len(html) // 1024} KB)")
    # The possession tracker re-adjusts every tracked game against these ratings (poss/ratings.json).
    try:
        import export_ratings
        # Its opponent box scores are this page's (export_ratings.team_schedule): the color scales (the page's __bxScales:
        # qualified players, teams with games), school colors and FanMatch pregame lines go with them.
        export_ratings.BOX_CTX = export_ratings.box_ctx(players, teams, storylines_current)
        export_ratings.export()
    except Exception as err:  # never fail the leaderboard build over it
        print(f"  export_ratings skipped: {err}")


if __name__ == "__main__":
    main()
