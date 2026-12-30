#!/usr/bin/env python3
"""
Generate season statistics from scraped box score data.

Reads box scores from '2025-26 Teams Schedules/<Team>/' and writes
aggregated stats to '2025-26 Team Statistics/<Team>/'.

Usage:
    python generate_team_stats.py --teams Moorpark Ventura
    python generate_team_stats.py --all
"""

import argparse
import json
import re
from pathlib import Path
from collections import defaultdict
from datetime import datetime

from assemble_schedules import neutral_host
from ccc_config import DEFAULT_SEASON, forfeit_of, schedule_dir, stats_dir
import box_minutes

SCHEDULES_DIR = schedule_dir(DEFAULT_SEASON)
STATS_DIR = stats_dir(DEFAULT_SEASON)

# Alias map: abbreviated box score keys -> canonical team names
TEAM_ALIASES = {
    "MSJC-M": "Mt. San Jacinto",
    "West Hills Coalinga": "Coalinga",    # the schools' old names in box scores and schedules
    "West Hills Lemoore": "Lemoore",
    "EC-Compton Center": "Compton",       # El Camino College Compton Center (2016-17 and before) is Compton
    "El Camino-Compton Center": "Compton",
    "HARBOR-M": "LA Harbor",
    "LASW-M": "LA Southwest",
    "COD-M": "Desert",
    "BAR-M": "Barstow",
    "SBVC-M": "San Bernardino Valley",
    "CHFFY-M": "Chaffey",
    "CMC-M": "Copper Mountain",
    "COSO-M": "Cerro Coso",
    "VVC-M": "Victor Valley",
    "MESA-M": "San Diego Mesa",
    "PAL-M": "Palomar",
    "SADD-M": "Saddleback",
    "IRVINE-M": "Irvine Valley",
    "AVC-M": "Antelope Valley",
    "College of the Canyo": "Canyons",
    "Los Angeles Valley": "LA Valley",
    "Mt. SAC": "Mt. San Antonio",
}

_CANONICAL_TEAMS = None


def _records_from(game_log):
    """{"Overall (.500)": "1-1", "Conference (...)": ...} from the games played (W / L results)."""
    def rec(games):
        w = sum(1 for g in games if g.get("result") == "W")
        l = sum(1 for g in games if g.get("result") == "L")
        pct = f"{w / (w + l):.3f}".lstrip("0") if w + l else ".000"
        return pct, f"{w}-{l}"
    out = {}
    if game_log:
        pct, wl = rec(game_log)
        out[f"Overall ({pct})"] = wl
        pct, wl = rec([g for g in game_log if g.get("is_conference")])   # 0-0 before conference play
        out[f"Conference ({pct})"] = wl
    return out


def _canonical_teams():
    """Return all canonical team names for the current season."""
    global _CANONICAL_TEAMS
    if _CANONICAL_TEAMS is None:
        _CANONICAL_TEAMS = sorted((team_name for team_name, _ in all_teams()), key=len, reverse=True)
    return _CANONICAL_TEAMS


def _normalize_team_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def _resolve_team_name(name: str) -> str:
    normalized_name = _normalize_team_name(name)
    for team_name in _canonical_teams():
        normalized_team = _normalize_team_name(team_name)
        if (
            normalized_name == normalized_team
            or normalized_name.startswith(normalized_team + " ")
            or normalized_team.endswith(" " + normalized_name)
        ):
            return team_name
    alias = TEAM_ALIASES.get(name)
    if alias:
        return alias
    return name


def find_team_sched(team_name):
    """Find a team's schedule directory (searching conference subfolders)."""
    for conf_dir in sorted(SCHEDULES_DIR.iterdir()):
        if conf_dir.is_dir():
            candidate = conf_dir / team_name
            if candidate.is_dir():
                return candidate, conf_dir.name
    return None, None


def all_teams():
    """Yield (team_name, conference) for all teams in schedule folders."""
    for conf_dir in sorted(SCHEDULES_DIR.iterdir()):
        if conf_dir.is_dir():
            for team_dir in sorted(conf_dir.iterdir()):
                if team_dir.is_dir():
                    yield team_dir.name, conf_dir.name


def parse_made_att(val: str):
    """Parse '5-10' into (made, attempted)."""
    m = re.match(r"(\d+)-(\d+)", val)
    if m:
        return int(m.group(1)), int(m.group(2))
    return 0, 0


def normalize_player_name(name: str) -> str:
    """Normalize player name: '#03 Smith' / 'g 03 Smith' / 'F 3 Smith' / 'C 5 Smith' -> '#3 Smith'."""
    m = re.match(r'[gfc#]+\s*0*(\d+)\s+(.*)', name, re.IGNORECASE)
    if m:
        return f"#{m.group(1)} {m.group(2)}"
    if name.startswith("TM "):
        return name
    return name


def _player_merge_key(name: str) -> str:
    """Strip jersey number to get a merge key: '#23 Dylan Griffin' -> 'Dylan Griffin'."""
    m = re.match(r'#\d+\s+(.*)', name)
    return m.group(1) if m else name


def _game_minutes(bs: dict) -> int:
    """Determine game length in minutes: 40 for regulation + 5 per OT period.

    Uses the stored 'game_minutes' field if available (from newer scrapes),
    otherwise detects OT by averaging both teams' total player-minutes.
    In any basketball game exactly 5 players are on the court at all times,
    so total player-minutes per team ≈ 5 × game_minutes.
    Regular game → ~200, single OT → ~225, double OT → ~250, etc.
    """
    # Prefer explicit field from scraper
    if "game_minutes" in bs:
        return bs["game_minutes"]
    # Fallback: heuristic from player minutes
    def _safe_min(p):
        # A few scraped DNP rows carry "0-0" spillover in the MIN field
        try:
            return int(p.get("stats", {}).get("MIN", "0"))
        except ValueError:
            return 0

    total_min = 0
    count = 0
    for team_players in bs.get("teams", {}).values():
        team_min = sum(
            _safe_min(p)
            for p in team_players
            if p.get("stats") and not p.get("name", "").startswith("TM")
        )
        total_min += team_min
        count += 1
    if count == 0:
        return 40
    avg_team_min = total_min / count
    ot_periods = max(0, round((avg_team_min - 200) / 25))
    return 40 + 5 * ot_periods


def _sched_by_date(schedule: dict) -> dict:
    """(month, day) -> schedule row: "Nov 2" dates, else the date in the box score link (2018-19 "Sat. 16")."""
    months = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                           "nov", "dec"), 1)}
    out = {}
    for g in schedule.get("games", []):
        parts = (g.get("date") or "").split()
        if len(parts) == 2 and parts[0].lower()[:3] in months and parts[1].isdigit():
            out[(months[parts[0].lower()[:3]], int(parts[1]))] = g
        else:
            mm = re.search(r"/(\d{4})(\d{2})(\d{2})_", g.get("boxscore_url") or "")
            if mm:
                out[(int(mm[2]), int(mm[3]))] = g
    return out


def _own_boxscores(team_name: str, boxscores: list, schedule: dict) -> list:
    """Old seasons' box scores label a team many ways ("MT SAN JACNTO", "Canada", "East L.A. Huskies", "SANTAANA"),
    and a few folders hold another team's games (2019-20 San Diego City: 27 of Fullerton's). A box whose team side
    isn't recognized is matched to the schedule's game that day by its final score (a forfeit's 2-0 line: the side
    that isn't the scheduled opponent); that side is renamed to the team. A box that matches no game of the team's is
    not its game and is left out. An empty box (no teams) is kept as before."""
    sched = _sched_by_date(schedule)
    sq = lambda x: re.sub(r"[^a-z]", "", x.lower())
    out, renamed, dropped = [], 0, 0
    for bs in boxscores:
        if _find_team_key(team_name, bs) is not None or not bs.get("teams"):
            out.append(bs)
            continue
        sc0 = bs.get("score") or {}
        canon_teams = set(_canonical_teams())
        if len(sc0) == 2 and all(_resolve_team_name(k) in canon_teams and _resolve_team_name(k) != team_name
                                 for k in sc0):
            # Both sides are other known teams: another game's box in this folder, never renamed to the team even
            # when its score happens to match (12/4/2026 Columbia's tournament link held Folsom Lake vs Cabrillo,
            # and Columbia's schedule carried that 79-55 score).
            dropped += 1
            continue
        parts = (bs.get("date") or "").split("/")
        g = sched.get((int(parts[0]), int(parts[1]))) if len(parts) >= 2 and parts[0].isdigit() else None
        m = re.match(r"\s*([WLT])\s*,\s*(\d+)\s*-\s*(\d+)", (g or {}).get("result") or "")
        sc = bs.get("score") or {}
        key = None
        if m and len(sc) == 2:
            hi, lo = sorted((int(m[2]), int(m[3])), reverse=True)
            mine, theirs = (hi, lo) if m[1] == "W" else (lo, hi)
            ks = [k for k, v in sc.items() if v == mine and any(v2 == theirs for k2, v2 in sc.items() if k2 != k)]
            key = ks[0] if len(ks) == 1 else None
        if key is None and g and len(sc) == 2:
            opp = _resolve_team_name(g.get("opponent", "")).lower()
            other = [k for k in sc if _resolve_team_name(k).lower() == opp or opp in k.lower()
                     or (len(sq(k)) >= 5 and sq(opp).startswith(sq(k)))]      # "SADDLEBA"
            if len(other) == 1:
                key = next(k for k in sc if k != other[0])
        if key is None or key not in bs.get("teams", {}):
            dropped += 1
            continue
        bs["teams"][team_name] = bs["teams"].pop(key)
        bs["score"] = {(team_name if k == key else k): v for k, v in sc.items()}
        for side in ("visitor", "home"):
            if bs.get(side) == key:
                bs[side] = team_name
        renamed += 1
        out.append(bs)
    if renamed or dropped:
        print(f"  {team_name}: {renamed} box scores matched by score, {dropped} not the team's (left out)")
    return out


def _find_team_key(team_name: str, bs: dict) -> str | None:
    """Find the matching team key in a box score's teams dict."""
    for key in bs.get("teams", {}):
        if key.lower() == team_name.lower():
            return key
    for key in bs.get("teams", {}):
        if team_name.lower() in key.lower() or key.lower() in team_name.lower():
            return key
    # Check alias map
    for key in bs.get("teams", {}):
        if _resolve_team_name(key).lower() == team_name.lower():
            return key
    return None


def _find_opponent_key(team_name: str, bs: dict) -> str | None:
    """Find the opponent's team key in a box score's teams dict."""
    team_key = _find_team_key(team_name, bs)
    for key in bs.get("teams", {}):
        if key != team_key:
            return key
    return None


def _sum_team_box(players: list[dict]) -> dict:
    """Sum all player stats from a single box score into team totals for one game."""
    totals = {
        "FGM": 0, "FGA": 0, "3PM": 0, "3PA": 0, "FTM": 0, "FTA": 0,
        "OREB": 0, "DREB": 0, "REB": 0, "AST": 0, "STL": 0, "BLK": 0,
        "TO": 0, "PF": 0, "PTS": 0,
    }
    for player in players:
        name = normalize_player_name(player.get("name", ""))
        if name.startswith("TM "):
            continue
        s = player.get("stats", {})
        if not s:
            continue
        fgm, fga = parse_made_att(s.get("FGM-A", "0-0"))
        tpm, tpa = parse_made_att(s.get("3PM-A", "0-0"))
        ftm, fta = parse_made_att(s.get("FTM-A", "0-0"))
        totals["FGM"] += fgm; totals["FGA"] += fga
        totals["3PM"] += tpm; totals["3PA"] += tpa
        totals["FTM"] += ftm; totals["FTA"] += fta
        for stat in ("OREB", "DREB", "REB", "AST", "STL", "BLK", "TO", "PF", "PTS"):
            try:
                totals[stat] += int(s.get(stat, "0"))
            except ValueError:
                pass
    return totals


def blank_side(rows) -> bool:
    """A side the site posted names only for: every stat but minutes empty or 0 (12/29: 8 sides in 2026-27, e.g. Hartnell
    12/10 and 12/12). Not a game played for its players: counted, Maximus Aceves read 15 games at 9.1 pts (13, 10.5)."""
    return bool(rows) and all(str(v).strip() in ("", "0", "0-0", "-", "--")
                              for r in rows for k, v in (r.get("stats") or {}).items() if k != "MIN")


def _box_poss(rows) -> float:
    t = _sum_team_box(rows)
    return t["FGA"] - t["OREB"] + t["TO"] + 0.475 * t["FTA"]


def short_side(bs: dict, key: str | None) -> bool:
    """A side whose box is missing rows: under 50 possessions while the other side has 15%+ more (12/29: 2026-27 Merced
    10/31 36 to Skyline's 66, Southwestern 11/28, Chabot 12/11). A real slow game has both sides low (2024-25 LA Trade
    Tech 40 / East LA 44). Kept for the players' lines; left out of the team's game stats (ratings, opponent totals)."""
    T = bs.get("teams") or {}
    rows = T.get(key) or [] if key else []
    other = next((r for k, r in T.items() if k != key and r), None)
    if not rows or not other or blank_side(rows) or blank_side(other):
        return False
    p, o = _box_poss(rows), _box_poss(other)
    return p < 50 and o >= 1.15 * p


def aggregate_opponent_stats(team_name: str, boxscores: list[dict]) -> dict:
    """Aggregate opponent totals across all games (what opponents did against this team)."""
    season = {
        "games": 0,
        "FGM": 0, "FGA": 0, "3PM": 0, "3PA": 0, "FTM": 0, "FTA": 0,
        "OREB": 0, "DREB": 0, "REB": 0, "AST": 0, "STL": 0, "BLK": 0,
        "TO": 0, "PF": 0, "PTS": 0,
    }
    for bs in boxscores:
        opp_key = _find_opponent_key(team_name, bs)
        if not opp_key:
            continue
        # Skip games where the team side has no players (empty roster) - except in the current season, where a game
        # whose box score only the opponent posted (10/29 Reedley-Sierra) still shows what that opponent did
        team_key = _find_team_key(team_name, bs)
        if (not team_key or not bs["teams"].get(team_key)) and STATS_DIR != stats_dir(DEFAULT_SEASON):
            continue
        if short_side(bs, opp_key):   # rows missing: not what the opponent did
            continue
        game_totals = _sum_team_box(bs["teams"][opp_key])
        # Skip games where opponent reported no real stats (all zeroes)
        if game_totals.get("FGA", 0) == 0 and game_totals.get("PTS", 0) == 0:
            continue
        season["games"] += 1
        for k in game_totals:
            season[k] += game_totals[k]
    return season


def aggregate_player_stats(team_name: str, boxscores: list[dict]) -> dict:
    """Aggregate per-player season stats from a list of box score dicts."""
    players = defaultdict(lambda: {
        "games": 0, "MIN": 0,
        "FGM": 0, "FGA": 0, "3PM": 0, "3PA": 0, "FTM": 0, "FTA": 0,
        "OREB": 0, "DREB": 0, "REB": 0, "AST": 0, "STL": 0, "BLK": 0,
        "TO": 0, "PF": 0, "PTS": 0,
    })

    for bs in boxscores:
        # Find the team's player list in this box score
        team_key = _find_team_key(team_name, bs)
        if not team_key:
            continue

        rows = bs["teams"][team_key]
        if blank_side(rows):   # names only: no game played (the score and W/L stay in the game log)
            continue
        flagged = any("is_starter" in r for r in rows)   # the box's starter flags; else the first five listed started
        for idx, player in enumerate(rows):
            name = normalize_player_name(player["name"])
            if name.startswith("TM "):
                continue
            s = player.get("stats", {})
            if not s:
                continue

            key = _player_merge_key(name)
            p = players[key]
            p["games"] += 1
            if (player.get("is_starter") if flagged else idx < 5):
                p["GS"] = p.get("GS", 0) + 1   # games started (update_advanced_analytics' minutes estimate)

            # Parse minutes
            try:
                p["MIN"] += int(s.get("MIN", "0"))
            except ValueError:
                pass

            # Parse shooting splits
            fgm, fga = parse_made_att(s.get("FGM-A", "0-0"))
            tpm, tpa = parse_made_att(s.get("3PM-A", "0-0"))
            ftm, fta = parse_made_att(s.get("FTM-A", "0-0"))
            p["FGM"] += fgm; p["FGA"] += fga
            p["3PM"] += tpm; p["3PA"] += tpa
            p["FTM"] += ftm; p["FTA"] += fta

            # Parse counting stats
            for stat in ("OREB", "DREB", "REB", "AST", "STL", "BLK", "TO", "PF", "PTS"):
                try:
                    p[stat] += int(s.get(stat, "0"))
                except ValueError:
                    pass

    return dict(players)


def compute_team_totals(player_stats: dict, boxscores: list[dict] | None = None, team_name: str = "") -> dict:
    """Sum all player stats into team totals.

    MIN is computed as actual game-clock minutes (40 + 5 per OT) rather
    than the sum of individual player minutes.
    """
    totals = {
        "games": 0, "MIN": 0,
        "FGM": 0, "FGA": 0, "3PM": 0, "3PA": 0, "FTM": 0, "FTA": 0,
        "OREB": 0, "DREB": 0, "REB": 0, "AST": 0, "STL": 0, "BLK": 0,
        "TO": 0, "PF": 0, "PTS": 0,
    }
    max_games = 0
    for p in player_stats.values():
        max_games = max(max_games, p["games"])
        for k in totals:
            if k not in ("games", "MIN"):
                totals[k] += p[k]
    totals["games"] = max_games
    # MIN = actual game-clock minutes (40 regular + 5 per OT)
    if boxscores:   # the games his players' totals cover (a side with names only isn't one)
        totals["MIN"] = sum(_game_minutes(bs) for bs in boxscores
                            if not (team_name and blank_side((bs.get("teams") or {}).get(_find_team_key(team_name, bs) or "") or [])))
    return totals


def compute_averages(stats: dict) -> dict:
    """Compute per-game averages."""
    g = stats["games"]
    if g == 0:
        return {}
    avgs = {}
    for k, v in stats.items():
        if k == "games":
            avgs[k] = g
        else:
            avgs[k] = round(v / g, 1)
    # Shooting percentages
    avgs["FG%"] = round(stats["FGM"] / stats["FGA"] * 100, 1) if stats["FGA"] else 0.0
    avgs["3P%"] = round(stats["3PM"] / stats["3PA"] * 100, 1) if stats["3PA"] else 0.0
    avgs["FT%"] = round(stats["FTM"] / stats["FTA"] * 100, 1) if stats["FTA"] else 0.0
    return avgs


def compute_game_log(team_name: str, boxscores: list[dict], schedule: dict) -> list[dict]:
    """Build a per-game log with team totals and opponent totals."""
    # Build schedule lookup by normalized (month, day) key
    schedule_map = {}
    month_names = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
                   "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
    for g in schedule.get("games", []):
        raw = g.get("date", "")
        parts = raw.split()
        if len(parts) == 2 and parts[0].lower()[:3] in month_names:
            m = month_names[parts[0].lower()[:3]]
            d = int(parts[1])
            schedule_map[(m, d)] = g
        else:       # 2018-19 schedules: "Sat. 16" (no month); the box score link carries the date (20190216_xxxx.xml)
            mm = re.search(r"/(\d{4})(\d{2})(\d{2})_", g.get("boxscore_url") or "")
            if mm:
                schedule_map[(int(mm[2]), int(mm[3]))] = g

    def _bs_date_key(date_str):
        """Convert box score date 'M/D/YYYY' to (month, day) tuple."""
        parts = date_str.split("/")
        if len(parts) >= 2:
            return (int(parts[0]), int(parts[1]))
        return None

    def _resolve_alias(name):
        """Resolve a scraped team label to a canonical schedule name."""
        return _resolve_team_name(name)

    def _is_team(name):
        """Check if a name (or its alias) matches team_name."""
        resolved = _resolve_alias(name)
        if resolved.lower() == team_name.lower():
            return True
        return team_name.lower() in resolved.lower() or resolved.lower() in team_name.lower()

    game_log = []
    for bs in boxscores:
        entry = {
            "date": bs.get("date", ""),
            "visitor": bs.get("visitor", ""),
            "home": bs.get("home", ""),
        }

        # Determine opponent (resolve aliases before comparing)
        if _is_team(bs.get("home", "")):
            opponent = _resolve_alias(bs.get("visitor", ""))
            entry["location"] = "Home"
        elif _is_team(bs.get("visitor", "")):
            opponent = _resolve_alias(bs.get("home", ""))
            entry["location"] = "Away"
        else:
            opponent = _resolve_alias(bs.get("home", ""))
            entry["location"] = "Away"
        # a box score's own label the aliases don't know ("ELCAMINO", "San Bernardino Wolve", "Pasadena Lancers"):
        # the schedule's opponent that day when it is a team of this season (12/2/2026: 2016-17 Compton's page)
        if opponent not in _canonical_teams():
            _dk = _bs_date_key(entry["date"])
            _so = _resolve_alias((schedule_map.get(_dk, {}) if _dk else {}).get("opponent") or "")
            if _so in _canonical_teams() and _so.lower() != team_name.lower():
                opponent = _so
        entry["opponent"] = opponent

        # Score (resolve aliases before matching)
        scores = bs.get("score", {})
        team_score = 0
        opp_score = 0
        for k, v in scores.items():
            if _is_team(k):
                team_score = v
            else:
                opp_score = v
        entry["team_score"] = team_score
        entry["opponent_score"] = opp_score
        entry["result"] = "W" if team_score > opp_score else "L" if team_score < opp_score else "T"

        # Game duration (40 regulation + 5 per OT)
        entry["MIN"] = _game_minutes(bs)

        # Conference flag and location from schedule
        date_key = _bs_date_key(entry["date"])
        sched_entry = schedule_map.get(date_key, {}) if date_key else {}
        entry["is_conference"] = sched_entry.get("is_conference", False)
        ha = sched_entry.get("home_away", "")
        if ha == "neutral":
            # a tournament game against the host (a TBA slot filled in, or a host listed as neutral) is the host's
            # home game and the visitor's road game; otherwise neutral
            host = neutral_host(sched_entry.get("notes"))
            entry["location"] = ("Home" if host and _is_team(host) else
                                 "Away" if host and _resolve_alias(host).lower() == opponent.lower() else "Neutral")
        # Home/Away already set above; only override if schedule says neutral

        # Per-game box score totals for team and opponent
        team_key = _find_team_key(team_name, bs)
        opp_key = _find_opponent_key(team_name, bs)
        # a side with rows missing (short_side) is left out like a side never posted: the game is rated from the other
        # side's possessions and the final score
        if team_key and not short_side(bs, team_key):
            entry["team_stats"] = _sum_team_box(bs["teams"][team_key])
        if opp_key and not short_side(bs, opp_key):
            entry["opponent_stats"] = _sum_team_box(bs["teams"][opp_key])

        sched_team_score = sched_entry.get("team_score")
        sched_opp_score = sched_entry.get("opponent_score")
        if (entry.get("team_score") in (0, None)) and isinstance(sched_team_score, int) and sched_team_score > 0:
            entry["team_score"] = sched_team_score
        if (entry.get("opponent_score") in (0, None)) and isinstance(sched_opp_score, int) and sched_opp_score > 0:
            entry["opponent_score"] = sched_opp_score

        team_pts = entry.get("team_stats", {}).get("PTS", 0)
        opp_pts = entry.get("opponent_stats", {}).get("PTS", 0)
        if (entry.get("team_score") in (0, None)) and team_pts > 0:
            entry["team_score"] = team_pts
        if (entry.get("opponent_score") in (0, None)) and opp_pts > 0:
            entry["opponent_score"] = opp_pts
        if entry["team_score"] > entry["opponent_score"]:
            entry["result"] = "W"
        elif entry["team_score"] < entry["opponent_score"]:
            entry["result"] = "L"
        else:
            entry["result"] = "T"
        # A forfeit (ccc_config.FORFEITS): the result is 2-0; the score on the court is kept for the ratings
        ff = forfeit_of(entry["date"], team_name, opponent)
        if ff:
            entry["court_score"] = [entry["team_score"], entry["opponent_score"]]
            entry["team_score"], entry["opponent_score"] = (2, 0) if ff == "W" else (0, 2)
            entry["result"], entry["forfeit"] = ff, True

        game_log.append(entry)

    return game_log


def score_only_games(team_name: str, schedule: dict, game_log: list, season_start: int) -> list:
    """Played games whose score the site posted with no box score saved (schedule.json has the W/L and both scores,
    and the game log has no game that day): they count in the record and show on the team page's
    schedule (green / red, no box link), but there are no stats, so nothing else uses them."""
    from assemble_schedules import is_scrimmage
    months = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                         "nov", "dec"], 1)}
    have_dates = {g.get("date") for g in game_log}
    out = []
    for g in schedule.get("games", []):
        mon, _, day = str(g.get("date", "")).partition(" ")
        m = months.get(mon.lower()[:3])
        wl = g.get("win_loss")
        sc = re.match(r"[WL],?\s*(\d+)-(\d+)", str(g.get("result") or ""))
        if not m or not day.isdigit() or is_scrimmage(g["date"]) or wl not in ("W", "L") or not sc:
            continue
        hi, lo = sorted((int(sc.group(1)), int(sc.group(2))), reverse=True)   # the site lists the winner's score first
        if hi == lo or hi <= 2:
            continue   # a 0-0 placeholder or a forfeit's 2-0
        date = f"{m}/{int(day)}/{season_start if m >= 7 else season_start + 1}"
        date_key = f"{season_start if m >= 7 else season_start + 1}{m:02d}{int(day):02d}"
        raw = (g.get("opponent") or "").strip()
        # "Cabrillo Tourney": a game in that tournament, opponent not listed (not a game against the host)
        opp = raw if re.search(r"tourn|classic", raw, re.I) else _resolve_team_name(raw)
        # one game a day: a day that already has a box game is that game (the box can carry another opponent's name,
        # e.g. Santa Rosa 12/12/2026: the "Canyons" box is the Shasta game, 71-62)
        if date in have_dates:
            continue
        # the listed opponent has a box that day and this team doesn't: the opponent played someone else (the site's
        # schedule page is wrong, e.g. Shasta 12/12/2026 "Santa Rosa L 71-62" was Santa Rosa-Canyons)
        if opp in _canonical_teams() and any(Path(SCHEDULES_DIR).glob(f"*/{opp}/{date_key}_*/*.json")):
            continue
        ha = g.get("home_away", "")
        ts, os_ = (hi, lo) if wl == "W" else (lo, hi)
        out.append({"date": date, "opponent": opp, "team_score": ts, "opponent_score": os_, "result": wl,
                    "is_conference": bool(g.get("is_conference")),
                    "location": "Home" if ha == "home" else "Away" if ha == "away" else "Neutral", "no_box": True})
    return out


def generate_stats(team_name: str, conference: str = None):
    """Generate all stats for a team and save to the stats directory."""
    if conference:
        team_sched_dir = SCHEDULES_DIR / conference / team_name
    else:
        team_sched_dir, conference = find_team_sched(team_name)
    if not team_sched_dir or not team_sched_dir.exists():
        print(f"No schedule data found for {team_name}")
        return

    # Load schedule
    schedule = {}
    sched_path = team_sched_dir / "schedule.json"
    if sched_path.exists():
        with open(sched_path) as f:
            schedule = json.load(f)

    # Load all box scores
    boxscores = []
    for game_dir in sorted(team_sched_dir.iterdir()):
        if not game_dir.is_dir():
            continue
        for bs_file in game_dir.glob("*.json"):
            with open(bs_file) as f:
                bs = json.load(f)
            # Override date from folder name (YYYYMMDD_opponent) — more reliable than scraped date field
            folder_date_str = game_dir.name[:8]
            if len(folder_date_str) == 8 and folder_date_str.isdigit():
                y, m, d = folder_date_str[:4], folder_date_str[4:6], folder_date_str[6:8]
                bs["date"] = f"{int(m)}/{int(d)}/{y}"
            boxscores.append(bs)

    boxscores = _own_boxscores(team_name, boxscores, schedule)
    if not boxscores:
        print(f"No box scores found for {team_name}")
        return

    print(f"Processing {team_name}: {len(boxscores)} games...")

    # Build schedule lookup for conference flag
    month_names = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
                   "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
    schedule_map = {}
    for g in schedule.get("games", []):
        raw = g.get("date", "")
        parts = raw.split()
        if len(parts) == 2 and parts[0].lower()[:3] in month_names:
            m = month_names[parts[0].lower()[:3]]
            d = int(parts[1])
            schedule_map[(m, d)] = g
        else:       # 2018-19 schedules: "Sat. 16" (no month); the box score link carries the date (20190216_xxxx.xml)
            mm = re.search(r"/(\d{4})(\d{2})(\d{2})_", g.get("boxscore_url") or "")
            if mm:
                schedule_map[(int(mm[2]), int(mm[3]))] = g

    def _bs_date_key(date_str):
        parts = date_str.split("/")
        if len(parts) >= 2:
            return (int(parts[0]), int(parts[1]))
        return None

    def _is_conference_game(bs):
        date_key = _bs_date_key(bs.get("date", ""))
        sched_entry = schedule_map.get(date_key, {}) if date_key else {}
        return sched_entry.get("is_conference", False)

    # Aggregate player stats
    player_stats = aggregate_player_stats(team_name, boxscores)

    # Player season totals with averages
    player_list = []
    for name, totals in sorted(player_stats.items(), key=lambda x: -x[1]["PTS"]):
        entry = {"name": name, "totals": totals, "averages": compute_averages(totals)}
        player_list.append(entry)

    # Team totals and averages
    team_totals = compute_team_totals(player_stats, boxscores, team_name)
    team_averages = compute_averages(team_totals)

    # Minute-based rates (assist rate, usage, rebound %...) only over games where this team's minutes were kept: a
    # side with no minutes (a Synergy box, a scorer who left minutes blank) added his assists and makes but no minutes
    # (11/13: Compton's Markus Sykes, 1.3 assists a game, read a 40% assist rate). Written only when such a game exists
    # and real-minutes games remain: min_totals per player, and the team's / opponents' over the same games.
    def _side_has_min(bs):
        tkey = _find_team_key(team_name, bs)
        rows = (bs.get("teams") or {}).get(tkey) or [] if tkey else []
        mins = []
        for r in rows:
            try:
                mins.append(int((r.get("stats") or {}).get("MIN") or 0))
            except ValueError:
                pass
        return sum(mins) >= 150 and not box_minutes.even_split(mins)   # an even split is no minutes
    min_boxes = [bs for bs in boxscores if _side_has_min(bs)]
    if min_boxes and len(min_boxes) < len(boxscores):
        mps = aggregate_player_stats(team_name, min_boxes)
        for entry in player_list:
            mt = mps.get(_player_merge_key(entry["name"]))
            if mt is not None or entry["totals"].get("MIN"):
                entry["min_totals"] = mt or {k: 0 for k in entry["totals"]}
        min_team_totals = compute_team_totals(mps, min_boxes, team_name)
        min_opp_totals = aggregate_opponent_stats(team_name, min_boxes)
        min_opp_totals["MIN"] = min_team_totals["MIN"]
    else:
        min_team_totals = min_opp_totals = None

    # Opponent totals and averages
    opp_totals = aggregate_opponent_stats(team_name, boxscores)
    # Opponent MIN = same game-clock minutes (both teams play the same game)
    if opp_totals["games"] > 0:
        opp_totals["MIN"] = team_totals["MIN"]
    opp_averages = compute_averages(opp_totals) if opp_totals["games"] > 0 else {}

    # Game log
    game_log = compute_game_log(team_name, boxscores, schedule)
    _m = re.match(r"(\d{4})", Path(SCHEDULES_DIR).name)
    # the current season only: past seasons' records are the site's, from the scraped schedule pages
    score_only = (score_only_games(team_name, schedule, game_log, int(_m.group(1)))
                  if _m and Path(SCHEDULES_DIR) == Path(schedule_dir(DEFAULT_SEASON)) else [])

    # --- Conference-only stats ---
    conf_boxscores = [bs for bs in boxscores if _is_conference_game(bs)]
    # Filter out games with bad box score data:
    #   - team TO = 0 (scraping artifact; real teams always turn the ball over)
    #   - opp STL > team TO (statistically impossible; steals are a subset of turnovers)
    def _game_team_to(bs):
        tkey = _find_team_key(team_name, bs)
        return _sum_team_box(bs["teams"].get(tkey, [])).get("TO", 0) if tkey else 0
    def _game_opp_stl(bs):
        okey = _find_opponent_key(team_name, bs)
        return _sum_team_box(bs["teams"].get(okey, [])).get("STL", 0) if okey else 0
    # a team whose box scores mostly don't record turnovers (2018-19 Los Medanos) keeps its conference games
    if sum(_game_team_to(bs) > 0 for bs in boxscores) >= .5 * len(boxscores):
        conf_boxscores = [bs for bs in conf_boxscores
                          if _game_team_to(bs) > 0 and _game_opp_stl(bs) <= _game_team_to(bs)]
    conf_player_stats = aggregate_player_stats(team_name, conf_boxscores)
    conf_player_list = []
    for name, totals in sorted(conf_player_stats.items(), key=lambda x: -x[1]["PTS"]):
        entry = {"name": name, "totals": totals, "averages": compute_averages(totals)}
        conf_player_list.append(entry)
    conf_team_totals = compute_team_totals(conf_player_stats, conf_boxscores, team_name)
    conf_team_averages = compute_averages(conf_team_totals)
    conf_opp_totals = aggregate_opponent_stats(team_name, conf_boxscores)
    if conf_opp_totals["games"] > 0:
        conf_opp_totals["MIN"] = conf_team_totals["MIN"]
    conf_opp_averages = compute_averages(conf_opp_totals) if conf_opp_totals["games"] > 0 else {}

    # Records: the site's, from a scraped schedule page, while they cover every game played; a typed-in schedule
    # (2026-27) has none, or a preseason 0-0 that never updates, so then they come from the games played, in the
    # site's form ("Overall (.938)": "30-2", "Conference (1.000)": "14-0")
    records = schedule.get("records") or {}
    shown = next((v for k, v in records.items() if "overall" in k.lower()), "")
    m = re.match(r"(\d+)-(\d+)", shown or "")
    if score_only or not m or int(m.group(1)) + int(m.group(2)) < sum(1 for g in game_log if g.get("result") in ("W", "L")):
        records = _records_from(game_log + score_only)   # score-only games (no box) count in the record

    # Conference record from schedule
    conf_record = {}
    for k, v in records.items():
        if "conference" in k.lower():
            conf_record[k] = v

    # Build output
    output = {
        "team_name": team_name,
        "generated": datetime.now().isoformat(),
        "games_played": team_totals["games"],
        "record": records,
        "team_totals": team_totals,
        "team_averages": team_averages,
        "opponent_totals": opp_totals,
        "opponent_averages": opp_averages,
        "players": player_list,
        "game_log": game_log,
        "score_only": score_only,
    }

    # Save
    team_stats_dir = STATS_DIR / conference / team_name
    team_stats_dir.mkdir(parents=True, exist_ok=True)

    # Full stats file
    with open(team_stats_dir / "season_stats.json", "w") as f:
        json.dump(output, f, indent=2)

    # Player stats only
    with open(team_stats_dir / "player_stats.json", "w") as f:
        json.dump({"team": team_name, "players": player_list}, f, indent=2)

    # Team summary only
    summary = {
        "team": team_name,
        "games_played": team_totals["games"],
        "record": records,
        "totals": team_totals,
        "averages": team_averages,
        "opponent_totals": opp_totals,
        "opponent_averages": opp_averages,
        "score_only": score_only,
    }
    if min_team_totals:
        summary["min_totals"], summary["min_opponent_totals"] = min_team_totals, min_opp_totals
    with open(team_stats_dir / "team_summary.json", "w") as f:
        json.dump(summary, f, indent=2)

    # Game log
    with open(team_stats_dir / "game_log.json", "w") as f:
        json.dump({"team": team_name, "games": game_log}, f, indent=2)

    # Conference-only stats
    conf_output = {
        "team": team_name,
        "conference": conference,
        "games_played": conf_team_totals["games"],
        "record": conf_record,
        "totals": conf_team_totals,
        "averages": conf_team_averages,
        "opponent_totals": conf_opp_totals,
        "opponent_averages": conf_opp_averages,
        "players": conf_player_list,
    }
    with open(team_stats_dir / "conference_stats.json", "w") as f:
        json.dump(conf_output, f, indent=2)

    total_kb = sum(f.stat().st_size for f in team_stats_dir.glob("*.json")) / 1024
    conf_games = conf_team_totals["games"]
    print(f"  Saved: {team_stats_dir}/ — {len(player_list)} players, "
          f"{len(game_log)} games, {conf_games} conf games ({total_kb:.1f} KB)")


def main():
    global SCHEDULES_DIR, STATS_DIR, _CANONICAL_TEAMS
    parser = argparse.ArgumentParser(description="Generate team statistics from box scores")
    parser.add_argument("--season", default=DEFAULT_SEASON, help="Season prefix, e.g. 2025-26")
    parser.add_argument("--teams", nargs="+", help="Team names to process")
    parser.add_argument("--all", action="store_true", help="Process all teams in schedules folder")
    args = parser.parse_args()

    SCHEDULES_DIR = schedule_dir(args.season)
    STATS_DIR = stats_dir(args.season)
    _CANONICAL_TEAMS = None

    if args.all:
        teams = list(all_teams())
    elif args.teams:
        teams = [(t, None) for t in args.teams]
    else:
        parser.print_help()
        return

    for team_name, conf in teams:
        generate_stats(team_name, conf)


if __name__ == "__main__":
    main()
