"""Hall of Fame (leaderboard sidebar -> Hall of Fame; the page is ../hof.html, its data ../season_data/hof.js).

Who gets in: a first-team All-State player (Gold or Hall of Fame All-State badge) whose career is over (not on a
current-season roster at that school) with a resume score of RESUME_CUT or better (the top 2% of players through
2025-26) and a top-25% scoring season (FLOOR_PPG) unless he's a role-player Hall of Famer (a defensive / sixth-man /
Player of the Year award, a Gold+ Glue Guy or Rim Protector season, Defensive Anchor, or a state title / Final Four);
automatically as a Region Player of the Year, a two-time first-team All-State or a top-1% scorer (SCORER_PPG+). Badges don't decide it: the resume does. Once in, always in: hall_of_fame.json keeps every inductee and a
later build never drops one; the cut stays fixed, so new seasons add players without pushing anyone out.

Resume score (the order): winning 35% (team win %, net rank and deepest state run each season, scaled by his place
on his own team), impact 30% (state percentile on PRPG! + BPM; per-game estimate for teams without real minutes),
honors 20% (awards and All-State / All-Conference picks), big games 15% (quad results, Q1A to Q4, and his Game Score
against Q1A-Q2). All against CCCAA opponents only.

Also built here: team titles (conference = best conference record; state rounds from the box scores), State
Tournament MVP (a blend over the champion's last three games), Conference Freshman of the Year (inferred: a name not
seen in any earlier season; FRESHMAN_NOT holds confirmed sophomores), signature games and career averages."""

import bisect
import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

CUR = "2627"                       # the season being played: its players aren't eligible yet
LOCKED = False                     # True: once in, always in (hall_of_fame.json keeps every inductee); False: the rule alone decides
EST_CAP = 0.90                     # an estimated impact (no real minutes) ranks no higher than this percentile, for the order
JERSEYS_MAX = 999
BEST_N = 100                     # Best Seasons: how many listed
BEST_TEAMS = 50                  # Best Teams: how many listed
ALLTIME_STATE = (24, 14)         # All-Time All-State: 1st Team, honorable mention (a season's All-State size)
ALLTIME_EST_CAP = .95            # All-Time teams: an estimated season's impact at most the season's 95th percentile
ALLTIME_CONF = (15, 10)          # All-Time All-Conference: 1st Team (a season's All-Conference 1st Team size), honorable mention
COY_W = (.60, .15, .15, .10)     # Coach of the Year: over-achievement, WAB, conference (strength), run                  # Retired Jerseys: no cap a school (everyone who qualifies; every Hall of Famer too)
SCORER_PPG = 19.8                  # a top-1% scoring season (pooled 10+ game careers, 2017-18 to 2025-26)
FLOOR_PPG = 10.4                   # a top-25% scoring season
RESUME_CUT = 43.2                  # resume score to get in: the top 2% of players (134 of 6,716) through 2025-26; kept fixed
FRESHMAN_NOT = {("2223", "Javohn Garcia"), ("2122", "Jonathan Ogugua"), ("2122", "Conner Jackson"), ("2122", "Scott Ator"), ("2223", "Sebastian Mendoza"), ("2324", "Alex Crawford"), ("2425", "Tyler Isaak"), ("2324", "KJay Bradley"), ("2425", "Zoe Holman"), ("2526", "Yoda Oke"), ("2526", "Leo Ricketts"), ("2526", "Dayvon Gates"), ("2526", "Mason Dorsey"), ("2526", "Snookey Wigington"), ("2425", "Alessandro Perotti"), ("2526", "Olivier Borgol"), ("2526", "Baron Bellamy"), ("2425", "Rickey Mitchell Jr."), ("2425", "John Squire"), ("2425", "King-Njhsanni Wilhite"), ("2425", "Jake Davis")}   # confirmed not freshmen that season
HALL_NOT = {"Seyi Reiley|San Francisco"}     # removed by hand: never inducted, whatever the rule says
CROSS_NOT = {"Terrell Brown", "Thomas Nelson"}   # same name at two schools, two different players: never one career
STORE = Path(__file__).with_name("hall_of_fame.json")
GS = lambda r: (r["pts"] + 0.4 * r["fgm"] - 0.7 * r["fga"] - 0.4 * (r["fta"] - r["ftm"]) + 0.7 * r["or"] + 0.3 * r["dr"]
                + r["stl"] + 0.7 * r["ast"] + 0.7 * r["blk"] - 0.4 * r["pf"] - r["to"])
QTH = {"1A": (15, 40), "1": (30, 75), "2": (75, 135), "3": (160, 240)}   # NCAA (home, away) cutoffs of 353, as the Quads tab
QWIN = {"1A": 1, "1": .8, "2": .6, "3": .35, "4": .15}
QLOSS = {"1A": 0, "1": .1, "2": .25, "3": .5, "4": .75}
REC_CATS = {"PTS": "points", "FGM": "field goals made", "3PM": "threes made", "FTM": "free throws made",
            "OREB": "offensive rebounds", "DREB": "defensive rebounds", "REB": "rebounds", "AST": "assists",
            "STL": "steals", "BLK": "blocks"}


def _obj(js):
    return json.loads(js[js.index("{"):js.rindex("}") + 1])


def _rows(v):
    return [dict(zip(v["__c"], r)) for r in v["__r"]] if isinstance(v, dict) and "__c" in v else (v or [])


def _first(d, pat):
    for k, v in d.items():
        if re.fullmatch(pat, k):
            return _rows(v)
    return []


def _date(s):
    for f in ("%m/%d/%Y", "%m-%d-%y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, f)
        except ValueError:
            pass
    return datetime(1900, 1, 1)


def h2h_break(tied, team_rows):
    """Teams level on the best conference record: their conference games against each other decide it (the most wins
    among the group by win %); co-champions only when that's level too (they split the head-to-head)."""
    if len(tied) < 2:
        return tied
    gs = {t["team"]: _rows(t.get("game_ratings")) for t in team_rows if t["team"] in tied}
    rec = {}
    for tm in tied:
        w = l = 0
        for g in gs.get(tm, []):
            if g.get("is_conference") and (g.get("canonical_opponent") or g.get("opponent")) in tied:
                ts, os_ = g.get("team_score") or 0, g.get("opponent_score") or 0
                w, l = w + (ts > os_), l + (ts < os_)
        rec[tm] = w / (w + l) if w + l else .5
    top = max(rec.values())
    return [tm for tm in tied if rec[tm] == top]


def _pct_fn(vals):
    v = sorted(vals)
    return lambda x: bisect.bisect_right(v, x) / len(v) if v else .5


def _z(vals):
    vals = [x for x in vals if x is not None]
    if not vals:
        return lambda x: 0
    m = sum(vals) / len(vals)
    sd = (sum((x - m) ** 2 for x in vals) / len(vals)) ** .5 or 1
    return lambda x: (x - m) / sd


def build(season_files):
    try:
        from record_book import NAME_FIX
    except Exception:
        NAME_FIX = {}
    M = lambda n: NAME_FIX.get(n, n)
    seasons = sorted(re.search(r"season_(\d+)", k).group(1) for k in season_files if re.fullmatch(r"season_\d+\.js", k))
    past = [s for s in seasons if s != CUR]
    SD = {s: _obj(season_files[f"season_{s}.js"]) for s in past}
    BX = {s: _obj(season_files[f"boxes_{s}.js"]) for s in past if f"boxes_{s}.js" in season_files}
    players = {s: _first(SD[s], r"DATA_\d+") for s in past}
    teams = {s: _first(SD[s], r"TEAM_DATA_\d+") for s in past}

    # --- teams: CCCAA set, net ranks, records ---
    CCC, RANK, TEAM = {}, {}, {}
    for s in past:
        CCC[s] = {t["team"] for t in teams[s]}
        ok = sorted([t for t in teams[s] if (t.get("ortg") or 0) > 0], key=lambda t: -(t.get("net_rtg") or -99))
        RANK[s] = ({t["team"]: i + 1 for i, t in enumerate(ok)}, len(ok))
        for i, t in enumerate(ok):
            m = re.match(r"(\d+)-(\d+)", t.get("record") or "")
            w, l = (int(m[1]), int(m[2])) if m else (0, 0)
            TEAM[(s, t["team"])] = {"wp": w / (w + l) if w + l else .5, "netp": 1 - i / len(ok)}

    # --- team titles: conference (best conference record) and the state tournament rounds (box scores) ---
    TITLES = defaultdict(lambda: defaultdict(list))
    TOUR = {}                      # season -> (Elite Eight date, last date, the Elite Eight teams)
    for s in past:
        conf = defaultdict(list)
        for t in teams[s]:
            m = re.match(r"(\d+)-(\d+)", t.get("conf") or "")
            if m and int(m[1]) + int(m[2]):
                conf[t.get("conference")].append((int(m[1]) / (int(m[1]) + int(m[2])), t["team"]))
        for c, l in conf.items():
            best = max(x[0] for x in l)
            ch = h2h_break([x[1] for x in l if x[0] == best], teams[s])
            for tm in ch:
                TITLES[s][tm].append(["conf", c + (" Co-Champions" if len(ch) > 1 else " Champions")])
        end = datetime(2000 + int(s[2:]), 3, 31)
        allg = []
        for g in BX.get(s, {}).values():
            sc = g.get("sc") or {}
            if len(sc) != 2 or _date(g["d"]) > end:
                continue
            a, b = list(sc)
            w = a if sc[a] > sc[b] else b
            for tm in (a, b):
                allg.append((_date(g["d"]), tm, "W" if tm == w else "L"))
        if not allg:
            continue
        last = max(x[0] for x in allg)
        fin = [x for x in allg if x[0] == last]
        winners = [x[1] for x in fin if x[2] == "W"]
        if s == "1920":     # the state tournament was canceled (COVID): the regional final winners made the Elite Eight
            for tm in winners:
                TITLES[s][tm].append(["e8", "Elite Eight (state tournament canceled, COVID)"])
            continue
        prev = lambda tms, before: max([x[0] for x in allg if x[1] in tms and x[0] < before], default=None)
        finalists = {x[1] for x in fin}
        sd = prev(finalists, last)
        ff = {x[1] for x in allg if x[0] == sd}
        qd = prev(ff, sd) if sd else None
        e8 = {x[1] for x in allg if x[0] == qd}
        TOUR[s] = (qd, last, e8)
        for tm in e8:
            TITLES[s][tm].append(["e8", "Elite Eight"])
        for tm in ff:
            TITLES[s][tm].append(["f4", "Final Four"])
        for tm in finalists:
            TITLES[s][tm].append(["fin", "State Championship Game"])
        for tm in winners:
            TITLES[s][tm].append(["state", "State Champions"])

    # --- every player-season: badges, first-team All-State, awards ---
    P = defaultdict(lambda: {"seasons": {}, "as1": [], "hofb": [], "aw": 0, "poy": []})
    AWP = {"poy": 6, "cpoy": 3, "copoy": 2, "cdpoy": 2, "c6moy": 1}
    all_names = set()
    for s in past:
        for p in players[s]:
            k = M(p["name"]) + "|" + p["school"]
            all_names.add(k)
            x = P[k]
            x["seasons"][s] = p
            for b in p.get("bdg") or []:
                if b[0] == "secret":   # the ceremonial 🤫 badge (generate_leaderboard.SECRET_WEAPON) counts for nothing
                    continue
                if b[0] == "allstate" and b[1] >= 3:
                    x["as1"].append(s)
                if b[0] == "poy":
                    x["poy"].append(s)
                if b[1] == 4:
                    x["hofb"].append((s, b[0]))
                if b[0] in AWP:
                    x["aw"] += AWP[b[0]]
                elif b[0] == "allstate":
                    x["aw"] += {4: 4, 3: 4, 2: 2}.get(b[1], 0)
                elif b[0] == "allconf":
                    x["aw"] += {3: 2, 2: 1}.get(b[1], 0)

    # --- per-game rows from the box scores (CCCAA opponents get a rank, a tier and a quad) ---
    GAMES = defaultdict(list)      # name|school -> rows
    TGAMES = defaultdict(list)     # (season, team) -> its games (Best Teams)
    all_gs, all_bpm = [], []
    for s, bx in BX.items():
        rk, N = RANK[s]
        for g in bx.values():
            sc = g.get("sc") or {}
            for team, tb in g["t"].items():
                if not isinstance(tb, dict):
                    continue
                opp = next((x for x in g["t"] if x != team), None)
                r0 = rk.get(opp)
                home = team == g.get("h")
                tier = quad = None
                if r0:
                    adj = r0 * (50 / 90 if not home else 50 / 20)
                    tier = "A" if adj <= 15 else "B" if adj <= 30 else None
                    quad = next((q for q in ("1A", "1", "2", "3") if r0 <= N * QTH[q][0 if home else 1] / 353), "4")
                won = len(sc) == 2 and sc.get(team, 0) > sc.get(opp, 0)
                if len(sc) == 2:
                    TGAMES[(s, team)].append({"d": g["d"], "opp": opp, "quad": quad, "w": won, "rk": r0, "N": N,
                                              "score": f"{sc.get(team)}-{sc.get(opp)}", "home": home})
                for row in tb["__r"]:
                    r = dict(zip(tb["__c"], row))
                    if not (r.get("min") or r["fga"] or r["pts"] or r["or"] + r["dr"]):
                        continue
                    gs = GS(r)
                    all_gs.append(gs)
                    if r.get("bpm") is not None and (r.get("min") or 0) >= 15:
                        all_bpm.append(r["bpm"])
                    GAMES[M(r["n"]) + "|" + team].append({
                        "s": s, "d": g["d"], "opp": opp, "ccc": opp in CCC[s], "net": next((t.get("net_rtg") for t in teams[s] if t["team"] == opp), None) if r0 else None,
                        "rk": r0, "N": N, "tier": tier, "quad": quad, "w": won, "score": f"{sc.get(team)}-{sc.get(opp)}",
                        "j": r.get("j"), "gs": round(gs, 1), "bpm": r.get("bpm"), "min": r.get("min"), "pts": r["pts"], "reb": r["or"] + r["dr"],
                        "or": r["or"], "dr": r["dr"], "ast": r["ast"], "stl": r["stl"], "blk": r["blk"], "tpm": r["tpm"],
                        "fgm": r["fgm"], "fga": r["fga"], "ftm": r["ftm"], "fta": r["fta"], "twom": r["fgm"] - r["tpm"],
                        "twoa": r["fga"] - r["tpa"], "tpa": r["tpa"], "to": r["to"], "pf": r["pf"]})
    all_gs.sort()
    all_bpm.sort()
    P99 = all_gs[int(.99 * len(all_gs))] if all_gs else 99
    B99 = all_bpm[int(.99 * len(all_bpm))] if all_bpm else 99

    # --- active players (this season's roster or box scores, same school) ---
    active = set()
    if f"rosters_{CUR}.js" in season_files:
        for team, v in _obj(season_files[f"rosters_{CUR}.js"]).items():
            if isinstance(v, dict) and "players" in v:
                for r in _rows(v["players"]):
                    active.add(M(r["name"]) + "|" + team)
    if f"boxes_{CUR}.js" in season_files:
        for g in _obj(season_files[f"boxes_{CUR}.js"]).values():
            for team, tb in g["t"].items():
                if isinstance(tb, dict):
                    for row in tb["__r"]:
                        active.add(M(row[0]) + "|" + team)

    # --- one Hall career across schools: a player's back-to-back seasons at different schools (Ventura, then Moorpark)
    # are one career for the Hall, both schools on the plaque ("Name|Ventura / Moorpark"); jerseys stay per school.
    # Only a chain of seasons is joined, at most one season off between schools (a redshirt / sitting out: Jerimiyah
    # Smith, Mt. San Antonio 2023-24, Ventura 2025-26) ---
    sidx = {s: i for i, s in enumerate(past)}
    byname = defaultdict(list)
    for k in list(P):
        byname[k.split("|")[0]].append(k)
    C, C_OF = {}, {}
    try:        # 11/30: Jason Hilliard (Santa Monica / San Bernardino Valley) lost his All-State 1st Team in the 2024-25
                # rebuild, the join needed one, and his locked plaque vanished
        _LOCKED_IN = set(json.loads(STORE.read_text())["inducted"])   # joins only (who is in is the rule's call)
    except Exception:
        _LOCKED_IN = set()
    for nm, ks in byname.items():
        if len(ks) < 2 or nm in CROSS_NOT:
            continue
        ks = sorted(ks, key=lambda k: min(P[k]["seasons"]))
        if not all(1 <= sidx[min(P[b]["seasons"])] - sidx[max(P[a]["seasons"])] <= 2 for a, b in zip(ks, ks[1:])):
            continue
        ck = nm + "|" + " / ".join(k.split("|")[1] for k in ks)
        if not any(P[k]["as1"] for k in ks) and ck not in _LOCKED_IN:   # a locked inductee's career stays joined
            continue
        C[ck] = ks
        for k in ks:
            C_OF[k] = ck
        P[ck] = {"seasons": {s: p_ for k in ks for s, p_ in P[k]["seasons"].items()},
                 "as1": [s for k in ks for s in P[k]["as1"]], "hofb": [x for k in ks for x in P[k]["hofb"]],
                 "aw": 0, "poy": [s for k in ks for s in P[k]["poy"]]}
        GAMES[ck] = sorted((g for k in ks for g in GAMES.get(k, [])), key=lambda g: (g["s"], _date(g["d"])))
        if any(k in active for k in ks):
            active.add(ck)
    sch = lambda k, s: P[k]["seasons"][s]["school"]       # his school that season
    TREC = {(s_, t_["team"]): (t_.get("record") or "", t_.get("conf") or "") for s_ in past for t_ in teams[s_]}

    def wl(r_):
        m_ = re.match(r"(\d+)-(\d+)", r_ or "")
        return (int(m_[1]), int(m_[2])) if m_ else (0, 0)

    def career_rec(k):
        """His teams' records in his seasons: career W-L and each season's [season, record, conference record]."""
        ss = [[s_, *TREC.get((s_, sch(k, s_)), ("", ""))] for s_ in sorted(P[k]["seasons"])]
        w_, l_ = map(sum, zip(*[wl(x[1]) for x in ss])) if ss else (0, 0)
        return (f"{w_}-{l_}" if w_ + l_ else ""), ss

    def runs(s, school):
        return {x[0] for x in TITLES.get(s, {}).get(school, [])}

    try:
        store = json.loads(STORE.read_text())
    except Exception:
        store = {"inducted": {}}
    prev = store["inducted"]
    if not LOCKED:          # unlocked: re-decided from scratch each build (an inductee's first date kept)
        store = {"inducted": {}}
    # the pool scored: every first-team All-State player whose career is over, plus everyone already inducted
    cands = [k for k, v in P.items() if v["as1"] and k not in active and k not in C_OF]
    cands += [k for k in store["inducted"] if k in P and k not in cands and k not in C_OF]
    HOFC = set(cands)
    # Retired Jerseys candidates (scored on the same scale, never part of the Hall's own percentiles): finished careers
    # with All-State (any) or All-Conference 1st Team at that school
    JC = [k for k, v in P.items() if k not in active and k not in HOFC and k not in C and any(
        b[0] == "allstate" or (b[0] == "allconf" and b[1] >= 3) for p_ in v["seasons"].values() for b in (p_.get("bdg") or []))]

    # --- Conference Freshman of the Year (inferred) ---
    # Who has played before: every name in an earlier season's stats or box scores (a player under the qualifying bars
    # is only in the box scores: 2023-24 Jake Davis, West Valley), and a spelling variant (same last name and school the
    # season before, first name 80%+ alike: King-Jhsanni / King-Njhsanni Wilhite) ---
    from difflib import SequenceMatcher
    def played_in(s):
        out = {(M(p["name"]), p["school"]) for p in players[s]}
        for g in BX.get(s, {}).values():
            for team, tb in g["t"].items():
                if isinstance(tb, dict):
                    ni = tb["__c"].index("n")
                    out |= {(M(r[ni]), team) for r in tb["__r"]}
        return out
    PLAYED = {s: played_in(s) for s in past}
    # the site's own class (Freshman / Sophomore) from the saved team pages (scrape_old_season.py:
    # internal_data/old_seasons/<season>/<slug>.json); it decides when the player is listed, the guess below otherwise
    CLS = {}
    try:
        import parse_old_season as pos_
        norm_ = lambda x: re.sub(r"[^a-z]", "", (x or "").lower())
        for s in past:
            d_ = Path(__file__).resolve().parent / "internal_data" / "old_seasons" / f"20{s[:2]}-{s[2:]}"
            if not d_.is_dir():
                continue
            by_norm = {norm_(t_["team"]): t_["team"] for t_ in teams[s]}
            for f_ in d_.glob("*.json"):
                if f_.stem == "teams":
                    continue
                school = pos_.SLUG_NAME.get(f_.stem) or by_norm.get(f_.stem)
                if not school:
                    continue
                for r_ in pos_.players(json.loads(f_.read_text(encoding="utf-8")).get("tables", []), 0):
                    # "Fr", "So.", and redshirts: "*Fr", "Rs Fr", "R Fr.", "Redshirt Freshman", "RS-So.", "Redshirt Soph."
                    # (a bare "Redshirt" says neither: guessed like an unlisted player). A row with no games
                    # (redshirt year, gp "-") is discarded: no season, no class.
                    if not r_.get("gp"):
                        continue
                    yr = re.sub(r"[^a-z]+", " ", (r_.get("yr") or "").lower()).split()
                    cls_ = next((w[:2] for w in reversed(yr) if w[:2] in ("fr", "so")), None)
                    if cls_:
                        CLS[(s, M(r_["name"]), school)] = cls_ == "fr"
    except Exception as ex:
        print("  Freshman check: the saved team pages weren't read:", ex)

    def is_fr(s, name, school):
        if (s, name, school) in CLS:
            return CLS[(s, name, school)]
        prior = [x for x in past if x < s]
        if not prior or any(name in {n for n, _ in PLAYED[x]} for x in prior):
            return False
        last, first = name.split(" ")[-1], name.split(" ")[0]
        return not any(n.split(" ")[-1] == last and sc == school and SequenceMatcher(None, n.split(" ")[0], first).ratio() >= .8
                       for x in prior for n, sc in PLAYED[x] if n != name)
    FOY, seen = {}, set()
    for s in past:
        names = {M(p["name"]) for p in players[s]}
        if s != past[0]:
            fr = {n for n in names if is_fr(s, n, next(p["school"] for p in players[s] if M(p["name"]) == n))}
            cp, ct = _first(SD[s], r"CONF_DATA_\d+"), _first(SD[s], r"CONF_TEAM_DATA_\d+")
            cg = Counter()
            for p in cp:
                cg[p["school"]] = max(cg[p["school"]], p.get("gp") or 0)
            cq = [p for p in cp if p.get("gp") and not p.get("fm") and p.get("porp") is not None
                  and p["gp"] >= .5 * cg[p["school"]] and (p.get("min_pct") or 0) >= 30]
            if cq:
                zp = _z([p["porp"] for p in cq])
                ctn = {t["team"]: t.get("net_rtg") or 0 for t in ct}
                zn = _z(list(ctn.values()))
                byc = defaultdict(list)
                for p in cq:
                    if M(p["name"]) in fr and (s, M(p["name"])) not in FRESHMAN_NOT:
                        byc[p["conference"]].append(p)
                # a freshman Conference Player of the Year is its Freshman of the Year (11/30: Kenyon DeMuynck,
                # 2025-26 Coast-North, the real pick; his team's placeholder minutes kept him out of the rating below)
                for p in players[s]:
                    if (any(b_[0] == "cpoy" for b_ in p.get("bdg") or []) and p.get("conference")
                            and M(p["name"]) in fr and (s, M(p["name"])) not in FRESHMAN_NOT):
                        FOY[(s, M(p["name"]) + "|" + p["school"])] = p["conference"]
                        byc.pop(p["conference"], None)
                for c, ps in byc.items():
                    w = max(ps, key=lambda p: .5 * zp(p["porp"]) + .5 * zn(ctn.get(p["school"], 0)))
                    FOY[(s, M(w["name"]) + "|" + w["school"])] = c
        seen |= names

    # --- resume score ---
    IMP = {}
    IMPZ = {}            # (season, name|school) -> impact z-score (the All-Time teams)
    import numpy as np
    feats = lambda p, s: [p.get("ppg") or 0, p.get("rpg") or 0, p.get("apg") or 0, p.get("spg") or 0, p.get("bpg") or 0,
                          p.get("topg") or 0, (p.get("ts_pct") or 0) / 100, TEAM.get((s, p["school"]), {"netp": .5})["netp"], 1]
    for s in past:
        q = [p for p in players[s] if p.get("q") and p.get("gp")]
        real = [p for p in q if not p.get("fm") and p.get("porp") is not None and p.get("bpm") is not None]
        zp, zb = _z([p["porp"] for p in real]), _z([p["bpm"] for p in real])
        rv = _pct_fn([zp(p["porp"]) + zb(p["bpm"]) for p in real])
        # players without real minutes: their impact percentile predicted from what doesn't need minutes (per-game box
        # numbers, true shooting, the team's strength), fitted on this season's real-minutes players, so an estimate sits
        # on the same scale as a real one (the old per-game Game Score percentile ran low: San Francisco's stars ~0.9)
        if real:
            A = np.array([feats(p, s) for p in real])
            coef = np.linalg.lstsq(A, np.array([rv(zp(p["porp"]) + zb(p["bpm"])) for p in real]), rcond=None)[0]
        est = lambda p: float(min(1, max(0, np.dot(feats(p, s), coef)))) if real else .5
        imp_of = {id(p): (rv(zp(p["porp"]) + zb(p["bpm"])) if p in real else est(p)) for p in q}
        # the same impact as a z-score (how far above the season, not a percentile: every star is at the 99th-100th
        # percentile, so it can't tell a great season from a historic one) for the All-Time teams; an estimate predicted
        # the same way and capped at the season's ALLTIME_EST_CAP percentile of real seasons
        if real:
            zs = [zp(p["porp"]) + zb(p["bpm"]) for p in real]
            coefz = np.linalg.lstsq(A, np.array(zs), rcond=None)[0]
            zcap = sorted(zs)[min(len(zs) - 1, int(ALLTIME_EST_CAP * len(zs)))]
        for p in q:
            IMPZ[(s, M(p["name"]) + "|" + p["school"])] = (
                (zp(p["porp"]) + zb(p["bpm"])) if p in real else (min(zcap, float(np.dot(feats(p, s), coefz))) if real else 0))
        # his place on his own team by impact (points + rebounds + assists favored bigs: rebounds made the center the
        # "best player" and handed him the team's winning)
        place = {}
        for sc_ in {p["school"] for p in q}:
            for i, p in enumerate(sorted([x for x in q if x["school"] == sc_], key=lambda x: -imp_of[id(x)])):
                place[id(p)] = i
        for p in q:
            # (impact, place, impact for the order: an estimate capped at EST_CAP, so a prediction never outranks a
            # measured PRPG! + BPM; who gets in uses the uncapped one, so the cap only orders the Hall)
            IMP[(s, M(p["name"]) + "|" + p["school"])] = (imp_of[id(p)], place[id(p)],
                                                          imp_of[id(p)] if p in real else min(EST_CAP, imp_of[id(p)]))
    # --- Most Improved Player: the biggest jump in impact (the resume's PRPG! + BPM percentile) from the season before
    # at the same school, or at another school in the same conference (a transfer within it); both seasons qualified;
    # statewide and in each conference (a tie: the bigger jump in points a game)
    MIP, MIP_ST = {}, {}          # MIP_ST: no longer awarded (each region has its own Most Improved, REG_AW)
    REG_AW = defaultdict(lambda: {"North": {}, "South": {}})
    for i, s in enumerate(past[1:], 1):
        pv = past[i - 1]
        if int(s[:2]) != int(pv[:2]) + 1 and (pv, s) != ("1920", "2122"):   # 2020-21 canceled: 2021-22 vs 2019-20
            continue
        before = defaultdict(list)          # name -> his qualified lines the season before
        for p in players[pv]:
            if (pv, M(p["name"]) + "|" + p["school"]) in IMP:
                before[M(p["name"])].append(p)
        cand = []
        for p in players[s]:
            k = M(p["name"]) + "|" + p["school"]
            if (s, k) not in IMP:
                continue
            was = [q_ for q_ in before.get(M(p["name"]), []) if q_["school"] == p["school"]] or \
                  [q_ for q_ in before.get(M(p["name"]), []) if q_.get("conference") and q_.get("conference") == p.get("conference")]
            if len(was) != 1:
                continue
            k0 = M(was[0]["name"]) + "|" + was[0]["school"]
            cand.append((IMP[(s, k)][0] - IMP[(pv, k0)][0], (p.get("ppg") or 0) - (was[0].get("ppg") or 0), k, p.get("conference"),
                         p.get("region")))
        if cand:
            for rg in ("North", "South"):
                xs = [x for x in cand if x[4] == rg]
                if xs:
                    REG_AW[s][rg]["rmip"] = max(xs)[2]
            byc = defaultdict(list)
            for x in cand:
                if x[3]:
                    byc[x[3]].append(x)
            for c, xs in byc.items():
                MIP[(s, max(xs)[2])] = c
    # --- Region awards (North / South, besides the Region Player of the Year): Offensive (points a game), Defensive Player of the Year, Sixth
    # Man, Freshman of the Year (inferred: name not seen before, FRESHMAN_NOT) and Most Improved (above). Over the whole
    # season, among the region's qualified players, the Region Player of the Year left out (but he can be Freshman). Defensive: the conference
    # award's rating (z steals + blocks + half defensive rebounds a game, minus individual DRtg (real minutes), minus
    # 1.5 x the team's DRtg z among the region's teams); Sixth Man (35% or fewer of his games started) and Freshman:
    # half his impact z (IMPZ), half his team's net z among the region's teams ---
    seen_r = set()
    for s in past:
        names = {M(p["name"]) for p in players[s]}
        fr = {M(p["name"]) for p in players[s] if is_fr(s, M(p["name"]), p["school"])}
        seen_r |= names
        tn = {t["team"]: t.get("net_rtg") or 0 for t in teams[s]}
        td = {t["team"]: t.get("drtg") or 0 for t in teams[s]}
        for rg in ("North", "South"):
            qa = [p for p in players[s] if p.get("region") == rg and (s, M(p["name"]) + "|" + p["school"]) in IMP]
            q = [p for p in qa if not any(b[0] == "poy" for b in p.get("bdg") or [])]   # the Region POY: Freshman only
            if not q:
                continue
            real = [p for p in q if not p.get("fm")]
            zk = {f: _z([p[f] for p in real if p.get(f) is not None] or [0]) for f in ("spg", "bpg", "drpg", "ind_drtg")}
            zv = lambda p, f: zk[f](p[f]) if p.get(f) is not None else 0
            rt = {p["school"] for p in q}
            znet, zdr = _z([tn.get(x, 0) for x in rt]), _z([td.get(x, 0) for x in rt])
            K = lambda p: M(p["name"]) + "|" + p["school"]
            DEF = lambda p: (zv(p, "spg") + zv(p, "bpg") + .5 * zv(p, "drpg") - (zv(p, "ind_drtg") if not p.get("fm") else 0)
                             - 1.5 * zdr(td.get(p["school"], 0)))
            VAL = lambda p: .5 * IMPZ.get((s, K(p)), 0) + .5 * znet(tn.get(p["school"], 0))
            R = REG_AW[s][rg]
            R["rdpoy"] = K(max(q, key=DEF))
            R["ropoy"] = K(max(q, key=lambda p: p.get("ppg") or 0))      # Offensive: points a game, as the conference award
            bench = [p for p in q if p.get("gp") and (p.get("gs") or 0) <= .35 * p["gp"]
                     and not any(b_[0] == "cpoy" for b_ in p.get("bdg") or [])]      # a conference POY isn't a sixth man
            if bench:
                R["r6moy"] = K(max(bench, key=VAL))
            frs = [p for p in qa if M(p["name"]) in fr and (s, M(p["name"])) not in FRESHMAN_NOT]
            if frs:
                R["rfoy"] = K(max(frs, key=VAL))
    RAW_PTS = {"ropoy": 3, "rdpoy": 3, "r6moy": 2, "rfoy": 2, "rmip": 1}       # a region Most Improved is also his conference's (+1)
    RAW_LAB = {"ropoy": "Offensive Player of the Year", "rdpoy": "Defensive Player of the Year", "r6moy": "Sixth Man of the Year", "rfoy": "Freshman of the Year",
               "rmip": "Most Improved Player"}
    RA = defaultdict(list)          # (season, name|school) -> [[code, region]]
    for s, d_ in REG_AW.items():
        for rg, aw_ in d_.items():
            for code, k in aw_.items():
                RA[(s, k)].append([code, rg])
    # Freshman of the Year and Most Improved count in honors like Sixth Man (1); the region awards RAW_PTS more
    for (s, k) in list(FOY) + list(MIP):
        if k in P:
            P[k]["aw"] += 1
    for (s, k), l in RA.items():
        if k in P:
            P[k]["aw"] += sum(RAW_PTS[c] for c, _ in l)
    for ck, ks in C.items():        # a career across schools takes its parts' seasons, awards and honors
        for k in ks:
            for s in P[k]["seasons"]:
                for D_ in (IMP, IMPZ, FOY, MIP, RA):
                    if (s, k) in D_:
                        D_[(s, ck)] = D_[(s, k)]
        P[ck]["aw"] = sum(P[k]["aw"] for k in ks)
    rows = []
    # a two-school career's parts are scored too (outside the Hall's percentiles), so joining never costs him
    parts = [x for ck in cands if ck in C for x in C[ck]]
    for k in dict.fromkeys(cands + JC + parts):
        school = k.split("|")[1]
        ss = [(s, IMP[(s, k)]) for s in P[k]["seasons"] if (s, k) in IMP]
        if not ss:
            ss = [(s, (.5, 3, .5)) for s in P[k]["seasons"]]
        imps = sorted((x[1][0] for x in ss), reverse=True)
        impact = (2 * imps[0] + (imps[1] if len(imps) > 1 else imps[0])) / 3
        ic = sorted((x[1][2] for x in ss), reverse=True)
        impact_c = (2 * ic[0] + (ic[1] if len(ic) > 1 else ic[0])) / 3
        win = 0
        for s, (_, pl, _c) in ss:
            role = [1, .9, .8, .7][pl] if pl < 4 else .6
            tm = TEAM.get((s, sch(k, s)), {"wp": .5, "netp": .5})
            r_ = runs(s, sch(k, s))
            run = 1 if "state" in r_ else .7 if "fin" in r_ else .5 if "f4" in r_ else .3 if "e8" in r_ else 0
            win += role * (.4 * tm["wp"] + .3 * tm["netp"] + .3 * run)
        win /= max(1, len(ss)) ** .5
        Q = {q: [0, 0, 0.0] for q in ("1A", "1", "2", "3", "4")}
        for r in GAMES.get(k, []):
            if r["quad"]:
                Q[r["quad"]][0 if r["w"] else 1] += 1
                Q[r["quad"]][2] += r["gs"]
        n = sum(x[0] + x[1] for x in Q.values())
        qval = sum(x[0] * QWIN[q] - x[1] * QLOSS[q] for q, x in Q.items()) / n if n else 0
        t12 = [Q[q] for q in ("1A", "1", "2")]
        n12 = sum(x[0] + x[1] for x in t12)
        rows.append({"k": k, "impact": impact, "impact_c": impact_c, "win": win, "qval": qval, "bgs": sum(x[2] for x in t12) / n12 if n12 else 0,
                     "bgn": n12, "hon": P[k]["aw"], "quads": {q: Q[q][:2] for q in Q}})
    for c in ("impact", "impact_c", "win", "qval", "bgs", "hon"):
        f = _pct_fn([r[c] for r in rows if r["k"] in HOFC])
        for r in rows:
            r[c + "_p"] = f(r[c])
    for r in rows:
        rel = min(1, r["bgn"] / 10)
        r["big"] = .6 * r["qval_p"] + .4 * (rel * r["bgs_p"] + (1 - rel) * .5)
        # his own play in the big games only (the team's record against them is a team stat): Game Score vs Q1A-Q2,
        # pulled toward the middle on few such games (All-Time teams)
        r["bigi"] = rel * r["bgs_p"] + (1 - rel) * .5
    fi = _pct_fn([r["bigi"] for r in rows if r["k"] in HOFC])
    for r in rows:
        r["bigi_p"] = fi(r["bigi"])
    f = _pct_fn([r["big"] for r in rows if r["k"] in HOFC])
    for r in rows:
        r["big_p"] = f(r["big"])
        r["score"] = 100 * (.35 * r["win_p"] + .30 * r["impact_p"] + .20 * r["hon_p"] + .15 * r["big_p"])
        r["score_o"] = 100 * (.35 * r["win_p"] + .30 * r["impact_c_p"] + .20 * r["hon_p"] + .15 * r["big_p"])
    byk = {r["k"]: r for r in rows}
    for ck, ks in C.items():        # a career across schools counts at its best: the schools together or one alone
        best = max((byk[x] for x in ks if x in byk), key=lambda r: r["score"], default=None)
        if ck in byk and best and best["score"] > byk[ck]["score"]:
            for f_ in ("win_p", "impact_p", "impact_c_p", "hon_p", "big_p", "quads", "score", "score_o"):
                byk[ck][f_] = best[f_]
    JROWS = [r for r in rows if r["k"] not in HOFC]
    rows = [r for r in rows if r["k"] in HOFC]
    rows.sort(key=lambda r: -r["score"])
    for r in rows:          # in: a resume at the cut or better; once in, always in
        v, school = P[r["k"]], r["k"].split("|")[1]
        ppg = max((p_.get("ppg") or 0) for p_ in v["seasons"].values())
        # automatic (the NBA's MVP / multi-time All-Star / elite-scorer pattern): Region Player of the Year, two
        # first-team All-States, or a top-1% scoring season (SCORER_PPG+) as a first-team All-State
        auto = v["poy"] or len(v["as1"]) >= 2 or ppg >= SCORER_PPG
        # the scoring floor: a top-25% scoring season (FLOOR_PPG+), unless he's a role-player Hall of Famer (the
        # Naismith's Cooper / Rodman / Ginobili / K.C. Jones): a defensive, sixth-man or Player of the Year award, a Gold
        # or Hall of Fame Glue Guy / Rim Protector season, Defensive Anchor, or a state title / Final Four
        bd = [b for p_ in v["seasons"].values() for b in (p_.get("bdg") or [])]
        role = (any(b[0] in ("cdpoy", "c6moy", "cpoy", "anchor") for b in bd)
                or any(b[0] in ("glue", "rimprot") and b[1] >= 3 for b in bd)
                or any(runs(s, sch(r["k"], s)) & {"state", "fin", "f4"} for s in v["seasons"])
                or any(c in ("rdpoy", "r6moy") for s in v["seasons"] for c, _ in RA.get((s, r["k"]), [])))
        if r["k"] not in HALL_NOT and (auto or (r["score"] >= RESUME_CUT and (ppg >= FLOOR_PPG or role))):
            store["inducted"].setdefault(r["k"], prev.get(r["k"]) or {"since": datetime.now().strftime("%Y-%m-%d")})
    STORE.write_text(json.dumps(store, indent=1, sort_keys=True) + "\n")
    # a 1st-team All-State who misses the Hall is still up for his school's jersey
    JROWS += [r for r in rows if r["k"] not in store["inducted"] and r["k"] not in C]
    rows = [r for r in rows if r["k"] in store["inducted"]]
    for r in rows:          # the order (and the score shown): the capped estimate
        r["score_o"] = 100 * (.35 * r["win_p"] + .30 * r["impact_c_p"] + .20 * r["hon_p"] + .15 * r["big_p"])
    rows.sort(key=lambda r: -r["score_o"])
    keys = [r["k"] for r in rows]
    K = set(keys)

    # --- State Tournament MVP: the champion's last three games, a blend (Game Score is one part) ---
    MVP = {}
    for s in past:
        champ = next((t for t, a in TITLES.get(s, {}).items() if any(x[0] == "state" for x in a)), None)
        if not champ:
            continue
        gs3 = sorted([g for g in BX.get(s, {}).values() if isinstance(g["t"].get(champ), dict) and len(g.get("sc") or {}) == 2],
                     key=lambda g: _date(g["d"]))[-3:]
        tot = defaultdict(Counter)
        for g in gs3:
            tb = g["t"][champ]
            for row in tb["__r"]:
                r = dict(zip(tb["__c"], row))
                c = tot[M(r["n"])]
                gs = GS(r)
                c["gs"] += gs
                c["g"] += 1
                for f in ("pts", "or", "dr", "ast", "stl", "blk", "fgm", "fga", "fta"):
                    c[f] += r[f]
                if r.get("bpm") is not None and (r.get("min") or 0) > 0:
                    c["bm"] += r["bpm"] * r["min"]
                    c["m"] += r["min"]
                if g is gs3[-1]:
                    c["fin"] += gs
        pool = {n: c for n, c in tot.items() if c["g"] >= 2}
        if not pool:
            continue
        met = {n: {"gs": c["gs"], "pts": c["pts"], "reb": c["or"] + c["dr"], "ast": c["ast"], "stk": c["stl"] + c["blk"],
                   "ts": (c["pts"] / (2 * (c["fga"] + .44 * c["fta"])) if c["fga"] + c["fta"] else 0) * min(1, (c["fga"] + .44 * c["fta"]) / 20),
                   "bpm": c["bm"] / c["m"] if c["m"] else None, "fin": c["fin"]} for n, c in pool.items()}
        W = {"gs": .25, "pts": .15, "reb": .1, "ast": .1, "stk": .05, "ts": .1, "bpm": .1, "fin": .15}
        Z = {f: _z([m[f] for m in met.values()]) for f in W}

        def blend(n):
            num = den = 0
            for f, w in W.items():
                if met[n][f] is not None:
                    num += w * Z[f](met[n][f])
                    den += w
            return num / den
        n = max(pool, key=blend)
        c = pool[n]
        MVP[s] = {"name": n, "team": champ, "line": f"{c['pts'] / c['g']:.1f} pts, {(c['or'] + c['dr']) / c['g']:.1f} reb, "
                                                    f"{c['ast'] / c['g']:.1f} ast a game, {c['fgm']}-{c['fga']} FG"}

    # --- State All-Tournament Team: the five best players of the state tournament (Elite Eight on, every team), the
    # MVP aside; the same blend as the MVP, totals and per game both counting ---
    ALLT = {}
    for s, (qd, last, e8) in TOUR.items():
        if not qd:
            continue
        tot = defaultdict(Counter)
        for g in BX.get(s, {}).values():
            if len(g.get("sc") or {}) != 2 or not set(g["sc"]) <= e8 or not qd <= _date(g["d"]) <= last:
                continue
            for team, tb in g["t"].items():
                if not isinstance(tb, dict):
                    continue
                for row in tb["__r"]:
                    r = dict(zip(tb["__c"], row))
                    c = tot[M(r["n"]) + "|" + team]
                    c["g"] += 1
                    c["gs"] += GS(r)
                    for f in ("pts", "or", "dr", "ast", "stl", "blk", "fga", "fta"):
                        c[f] += r[f]
                    if r.get("bpm") is not None and (r.get("min") or 0) > 0:
                        c["bm"] += r["bpm"] * r["min"]
                        c["m"] += r["min"]
        mv = MVP.get(s)
        pool = {k: c for k, c in tot.items() if c["gs"] > 0 and not (mv and k == mv["name"] + "|" + mv["team"])}
        if not pool:
            continue
        met = {k: {"gs": c["gs"], "gpg": c["gs"] / c["g"], "pts": c["pts"] / c["g"], "reb": (c["or"] + c["dr"]) / c["g"],
                   "ast": c["ast"] / c["g"], "stk": (c["stl"] + c["blk"]) / c["g"],
                   "ts": (c["pts"] / (2 * (c["fga"] + .44 * c["fta"])) if c["fga"] + c["fta"] else 0) * min(1, (c["fga"] + .44 * c["fta"]) / (7 * c["g"])),
                   "bpm": c["bm"] / c["m"] if c["m"] else None} for k, c in pool.items()}
        W = {"gs": .2, "gpg": .2, "pts": .15, "reb": .1, "ast": .1, "stk": .05, "ts": .1, "bpm": .1}
        Z = {f: _z([m[f] for m in met.values()]) for f in W}
        sc = {k: sum(w * Z[f](met[k][f]) for f, w in W.items() if met[k][f] is not None)
              / sum(w for f, w in W.items() if met[k][f] is not None) for k in met}
        ALLT[s] = sorted(sc, key=lambda k: -sc[k])[:5]

    # --- records (Record Book #1s, ties included) for the signature-game tags ---
    REC = defaultdict(list)
    RECOPP = {}

    def tops(lst):
        return [x for x in lst if lst and x[0] == lst[0][0]]
    if "records_state.js" in season_files:
        st = _obj(season_files["records_state.js"])["lists"]
        for per, lab in [("all", "State record")] + [(p, "State season high") for p in st if p != "all"]:
            for c, nm in REC_CATS.items():
                tl = tops(st.get(per, {}).get("ig_" + c, []))
                for x in tl:     # shared with someone else: "Tied ..."
                    RECOPP[(M(x[1]) + "|" + x[2], x[4])] = x[3]
                    REC[(M(x[1]) + "|" + x[2], x[4])].append(f"{'Tied ' + lab[0].lower() + lab[1:] if len(tl) > 1 else lab}: {x[0]} {nm}")
    for fn, js in season_files.items():
        if fn.startswith("records_") and fn != "records_state.js" and not fn.endswith("_cur.js") and fn.endswith(".js"):
            a = _obj(js)["lists"].get("all", {})
            for c, nm in REC_CATS.items():
                tl = tops(a.get("ig_" + c, []))
                for x in tl:
                    RECOPP[(M(x[1]) + "|" + x[2], x[4])] = x[3]
                    REC[(M(x[1]) + "|" + x[2], x[4])].append(f"{'Tied school record' if len(tl) > 1 else 'School record'}: {x[0]} {nm}")

    # --- per inductee: Hall of Fame badge lines, honors by season, signature games, career averages ---
    STAT = ["gp", "ppg", "rpg", "apg", "spg", "bpg", "tpm", "tpa", "tpp", "twom", "twoa", "twop", "ftm", "fta", "ftp", "bpm",
            "obpm", "dbpm", "ws", "usage_pct", "shot_pct", "stl_pct", "blk_pct", "ast_rate", "oreb_pct", "dreb_pct"]
    # height (typed in, else the 2025-26 roster pages) and box-score position(s) for the plaque
    try:
        HT = json.loads(Path(__file__).with_name("hall_of_fame_heights.json").read_text())
    except Exception:
        HT = {}
    roster_ht = []
    try:
        import csv
        for r in csv.DictReader(open(Path(__file__).with_name("internal_data") / "roster_heights_2025_26.csv", encoding="utf-8")):
            m = re.search(r"([4-7])\s*['’\-]\s*(\d{1,2})", r.get("height") or "")
            if m:
                roster_ht.append((r["player"].lower(), r["team"].lower(), f"{m[1]}'{int(m[2])}\""))
    except Exception:
        pass

    # rough nights: a school / state record for turnovers in a game, shown in red, never counted for him
    BAD = defaultdict(list)          # (name|school, date) -> ["State record: 14 turnovers vs Cerritos, 12/3/2021"]
    for fn, js in season_files.items():
        if fn.startswith("records_") and not fn.endswith("_cur.js") and fn.endswith(".js"):
            lab = "State record" if fn == "records_state.js" else "School record"
            tl = tops(_obj(js)["lists"].get("all", {}).get("ig_TO", []))
            for x in tl:
                BAD[(M(x[1]) + "|" + x[2], x[4])].append(f"{'Tied ' + lab.lower() if len(tl) > 1 else lab}: {x[0]} turnovers vs {x[3]}, {x[4]}")
    def bad_of(k, season=None):
        ks_ = [k] + C.get(k, [])
        dates = None if season is None else {g["d"] for kk in ks_ for g in GAMES.get(kk, []) if g["s"] == season}
        return sorted({x for (kk, d), v in BAD.items() if kk in ks_ and (dates is None or d in dates) for x in v})
    for ck, ks in C.items():        # records too
        for D_ in (REC, RECOPP):
            for (kk, d), v_ in list(D_.items()):
                if kk in ks:
                    D_[(ck, d)] = v_

    def height(k, v):
        for kk in [k] + C.get(k, []):
            if HT.get(kk):
                return HT[kk]
        name, school = k.split("|")
        if "2526" not in v["seasons"]:
            return None
        hits = {h for p_, t_, h in roster_ht if name.lower() in p_ and (school.lower() in t_ or school.split()[0].lower() in t_)}
        if not hits:     # team names on the roster pages vary ("West Valley Basketball"): the name alone, if only one
            hits = {h for p_, t_, h in roster_ht if name.lower() in p_}
        return hits.pop() if len(hits) == 1 else None
    bio = {}
    hof, hon, games, career, car = [], {}, {}, {}, {}
    for k in keys:
        name, school = k.split("|")
        v = P[k]
        car[k] = {"as1": v["as1"], "poy": v["poy"]}
        # one position: the season he played the most games (the later one on a tie)
        ps = [(p_.get("gp") or 0, s, p_.get("pos")) for s, p_ in v["seasons"].items() if p_.get("pos")]
        bio[k] = {"ht": height(k, v), "pos": [max(ps)[2]] if ps else []}
        hon[k] = []
        for s in sorted(v["seasons"]):
            p = v["seasons"][s]
            for b in p.get("bdg") or []:
                if b[1] == 4 and b[0] != "secret":
                    hof.append(dict({f: p.get(f) for f in STAT}, season=s, code=b[0], name=name, school=school))
            bd = [list(b) for b in p.get("bdg") or []]
            if any(b[0] == "cpoy" for b in bd):     # Conference Player of the Year is above the 1st Team: shown alone
                bd = [b for b in bd if b[0] != "allconf"]
            if (s, k) in FOY:
                bd.insert(0, ["cfoy", 3, 0, FOY[(s, k)]])
            if (s, k) in MIP:
                bd.insert(0, ["cmip", 3, 0, MIP[(s, k)]])
            for code, rg in reversed(RA.get((s, k), [])):
                bd.insert(0, [code, 3, 0, rg])
            hon[k].append({"s": s, "sch": sch(k, s), "region": p.get("region"), "conf": p.get("conference"), "b": bd,
                           "team": TITLES.get(s, {}).get(sch(k, s), []), "gp": p.get("gp"),
                           "rec": TREC.get((s, sch(k, s)), ("", ""))[0], "crec": TREC.get((s, sch(k, s)), ("", ""))[1]})
        gl = [g for g in GAMES.get(k, []) if g["ccc"]]
        okb = [g for g in gl if g["bpm"] is not None and (g["min"] or 0) >= 15]
        hiG = max(gl, key=lambda g: g["gs"]) if gl else None
        hiB = max(okb, key=lambda g: g["bpm"]) if okb else None
        sel = []
        for g in gl:
            tags = list(dict.fromkeys(REC.get((k, g["d"]), [])))
            if sum(x >= 10 for x in (g["pts"], g["reb"], g["ast"], g["stl"], g["blk"])) >= 3:
                tags.insert(0, "Triple-double")
            if g is hiB:
                tags.insert(0, "Career-high BPM")
            if g is hiG:
                tags.insert(0, "Career-high Game Score")
            if g["gs"] >= P99 or (g in okb and g["bpm"] >= B99) or tags:
                sel.append(dict(g, tags=tags))
        if len(sel) < 3:
            have = {(g["d"], g["opp"]) for g in sel}
            for g in sorted(gl, key=lambda g: -g["gs"]):
                if len(sel) >= 3:
                    break
                if (g["d"], g["opp"]) not in have:
                    sel.append(dict(g, tags=[]))
        sel.sort(key=lambda g: (g["net"] is None, -(g["net"] or 0)))
        keep = ("s", "d", "opp", "net", "rk", "N", "w", "score", "gs", "bpm", "pts", "reb", "ast", "stl", "blk", "tpm",
                "fgm", "fga", "tags")
        games[k] = [{f: g[f] for f in keep} for g in sel]
        c = Counter()
        for g in gl:
            c["gp"] += 1
            c["pts"] += g["pts"]
            c["reb"] += g["reb"]
            c["ast"] += g["ast"]
            c["stl"] += g["stl"]
            c["blk"] += g["blk"]
            c["tpm"] += g["tpm"]
            tens = sum(x >= 10 for x in (g["pts"], g["reb"], g["ast"], g["stl"], g["blk"]))
            c["dd"] += tens >= 2
            c["td"] += tens >= 3
            if g["bpm"] is not None and (g["min"] or 0) > 0:
                c["bm"] += g["bpm"] * g["min"]
                c["m"] += g["min"]
        if c["gp"]:
            career[k] = {"gp": c["gp"], "ppg": round(c["pts"] / c["gp"], 1), "rpg": round(c["reb"] / c["gp"], 1),
                         "apg": round(c["ast"] / c["gp"], 1), "bpm": (lambda ss: round(sum(p_["bpm"] * p_["gp"] * (p_.get("mpg") or 1) for p_ in ss) / sum(p_["gp"] * (p_.get("mpg") or 1) for p_ in ss), 1) if ss else None)(
                             [p_ for p_ in P[k]["seasons"].values() if p_.get("bpm") is not None and p_.get("gp")]),
                         "dd": c["dd"], "td": c["td"], "rec": career_rec(k)[0],
                         # career totals (CCCAA games)
                         "tot": {f: c[f] for f in ("pts", "reb", "ast", "stl", "blk", "tpm")}}
    res = {r["k"]: {"score": round(r["score_o"], 1), "win": round(100 * r["win_p"]), "impact": round(100 * r["impact_c_p"]),
                    "hon": round(100 * r["hon_p"]), "big": round(100 * r["big_p"]), "quads": r["quads"]} for r in rows}
    # --- Retired Jerseys: each school's best careers, judged against its own players (less strict than the Hall):
    # every Hall of Famer from the school, then its best other resumes, JERSEYS_MAX in all ---
    try:
        from generate_team_pages import SCHOOL_COLORS, SCHOOL_SECONDARY_COLORS
    except Exception:
        SCHOOL_COLORS, SCHOOL_SECONDARY_COLORS = {}, {}
    sc_of = {r["k"]: r["score_o"] for r in rows + JROWS}
    by_school = defaultdict(list)
    def jersey_worthy(k):
        """All-State (any), a Player of the Year award (region / conference / offensive / defensive / sixth man; a region
        Offensive / Defensive POY, Sixth Man or Freshman), two
        All-Conference 1st Teams, or a state title at that school."""
        v, school = P[k], k.split("|")[1]
        bd = [b for p_ in v["seasons"].values() for b in (p_.get("bdg") or [])]
        return (any(b[0] == "allstate" for b in bd) or any(b[0] in ("poy", "cpoy", "copoy", "cdpoy", "c6moy") for b in bd)
                or any(c in ("ropoy", "rdpoy", "r6moy", "rfoy") for s in v["seasons"] for c, _ in RA.get((s, k), []))
                or sum(1 for p_ in v["seasons"].values() if any(b[0] == "cpoy" or (b[0] == "allconf" and b[1] >= 3)
                                                                 for b in (p_.get("bdg") or []))) >= 2
                or any("state" in runs(s, school) for s in v["seasons"]))
    for k in keys:      # every Hall of Famer; a career across schools at each school where he's jersey-worthy (else
        # the school he played the most games for)
        for x in ([y for y in C[k] if jersey_worthy(y)] or [max(C[k], key=lambda y: len(GAMES.get(y, [])))]) if k in C else [k]:
            by_school[x.split("|")[1]].append(x)
    for r in sorted(JROWS, key=lambda r: -r["score_o"]):
        sc_ = r["k"].split("|")[1]
        if len(by_school[sc_]) < JERSEYS_MAX and r["k"] not in by_school[sc_] and jersey_worthy(r["k"]):
            by_school[sc_].append(r["k"])

    def jersey(k):
        name, school = k.split("|")
        v = P[k]
        # the number he wore in the most games (a tie: the later season's)
        nums = Counter(str(g["j"]).lstrip("#") for g in GAMES.get(k, []) if g.get("j") not in (None, ""))
        last = {str(g["j"]).lstrip("#"): g["s"] for g in sorted(GAMES.get(k, []), key=lambda g: g["s"]) if g.get("j") not in (None, "")}
        nums = Counter({n_: (c_, last.get(n_, "")) for n_, c_ in nums.items()})
        bd = [(s, b) for s, p_ in v["seasons"].items() for b in (p_.get("bdg") or [])]
        Y = lambda ss: ", ".join("20" + s[:2] + "-" + s[2:] for s in sorted(set(ss)))
        yrs_of = lambda f: [s for s, b in bd if f(b)]
        parts = []      # each award with the season(s) in front, named for its region / conference:
        # "2019-20 North Region Player of the Year", "2023-24 WSC North Defensive Player of the Year"
        named = defaultdict(list)
        for s, b in bd:
            conf = b[3] if len(b) > 3 and b[3] else (v["seasons"][s].get("conference") or "Conference")
            lab = {"poy": f"{v['seasons'][s].get('region') or ''} Region Player of the Year".strip(),
                   "cpoy": f"{conf} Player of the Year", "cdpoy": f"{conf} Defensive Player of the Year",
                   "copoy": f"{conf} Offensive Player of the Year", "c6moy": f"{conf} Sixth Man of the Year"}.get(b[0])
            if lab:
                named[lab].append(s)
        for s in v["seasons"]:
            if (s, k) in FOY:
                named[f"{FOY[(s, k)]} Freshman of the Year"].append(s)
            if (s, k) in MIP:
                named[f"{MIP[(s, k)]} Most Improved Player"].append(s)
            for code, rg in RA.get((s, k), []):
                named[f"{rg} Region {RAW_LAB[code]}"].append(s)
        for lab, ss in sorted(named.items(), key=lambda x: (min(x[1]), "Region" not in x[0])):
            parts.append(f"{Y(ss)} {lab}")
        for label, ss in (("All-State 1st Team", yrs_of(lambda b: b[0] == "allstate" and b[1] >= 3)),
                          ("All-State Honorable Mention", yrs_of(lambda b: b[0] == "allstate" and b[1] == 2)),
                          ):
            if ss:
                parts.append(f"{Y(ss)} {label}")
        cf = defaultdict(list)      # All-Conference and conference titles named too: "All-WSC North 1st Team"
        poy_s = set(yrs_of(lambda b: b[0] == "cpoy"))
        for s in [x for x in yrs_of(lambda b: b[0] == "allconf" and b[1] >= 3) if x not in poy_s]:
            cf[f"All-{v['seasons'][s].get('conference') or 'Conference'} 1st Team"].append(s)
        for lab, ss in cf.items():
            parts.append(f"{Y(ss)} {lab}")
        for code, label in (("state", "State Champion"), ("f4", "Final Four")):
            ss = [s for s in v["seasons"] if any(x[0] == code for x in TITLES.get(s, {}).get(school, []))]
            if ss:
                parts.append(f"{Y(ss)} {label}")
        ct = defaultdict(list)
        for s in v["seasons"]:
            for x in TITLES.get(s, {}).get(school, []):
                if x[0] == "conf":
                    ct[x[1]].append(s)     # "WSC North Champions" / "Co-Champions"
        for lab, ss in ct.items():
            parts.append(f"{Y(ss)} {lab}")
        # each record with its opponent and date: "School record: 42 points vs Santa Ana, 12/15/2023"
        recs = sorted({f"{tg} vs {RECOPP.get((kk, d), '?')}, {d}" for (kk, d), tags in REC.items() if kk == k for tg in tags
                       if tg.startswith(("School record", "Tied school", "State record", "Tied state"))})
        gl = [g for g in GAMES.get(k, []) if g["ccc"]]
        gp = len(gl)

        def stat_line(g):
            s_ = [f"{g['pts']} pts"] + [f"{g[f]} {lab}" for f, lab, m in (("reb", "reb", 5), ("ast", "ast", 4), ("stl", "stl", 3),
                                                                        ("blk", "blk", 3), ("tpm", "3PM", 4)) if g[f] >= m]
            return f"{', '.join(s_)} vs {g['opp']}, {g['d']} ({'W' if g['w'] else 'L'} {g['score']})"
        best = [stat_line(g) for g in sorted(gl, key=lambda g: -g["gs"])[:3]]   # his three best games (Game Score)
        ps = [(p_.get("gp") or 0, s, p_.get("pos")) for s, p_ in v["seasons"].items() if p_.get("pos")]
        return {"k": k, "name": name, "j": nums.most_common(1)[0][0] if nums else "", "hof": C_OF.get(k, k) in K,
                "ht": height(k, v), "pos": max(ps)[2] if ps else "",
                "yrs": sorted(v["seasons"]), "rec": career_rec(k)[0], "srec": career_rec(k)[1] if len(v["seasons"]) > 1 else [],
                "why": parts, "recs": recs, "bad": bad_of(k), "best": best, "score": round(sc_of.get(k, 0), 1),
                "tot": {f: sum(g[f] for g in gl) for f in ("pts", "reb", "ast", "stl", "blk", "tpm")} | {"gp": gp},
                "line": (f"{sum(g['pts'] for g in gl) / gp:.1f} pts, {sum(g['reb'] for g in gl) / gp:.1f} reb, "
                         f"{sum(g['ast'] for g in gl) / gp:.1f} ast") if gp else ""}
    jerseys = {s: sorted([jersey(k) for k in ks], key=lambda j: (not j["hof"], -j["score"])) for s, ks in by_school.items()}
    colors = {s: [SCHOOL_COLORS.get(s), SCHOOL_SECONDARY_COLORS.get(s)] for s in jerseys}

    # --- All-Time teams (the Hall page's All-Time view): finished careers since 2017-18 by career production (below; the pool:
    # every All-State / All-Conference 1st Team career): All-State ALLTIME_STATE (24 + 14), each conference
    # (where he played the most games) ALLTIME_CONF (10 + 10) ---
    GRP = {"PG": "G", "s-PG": "G", "CG": "G", "WG": "G", "WF": "F", "S-PF": "F", "PF/C": "C", "C": "C"}
    def career_of(k):
        ss = P[k]["seasons"]
        gp = sum(p_.get("gp") or 0 for p_ in ss.values()) or 1
        avg = lambda f_: round(sum((p_.get(f_) or 0) * (p_.get("gp") or 0) for p_ in ss.values()) / gp, 1)
        pos = max(((p_.get("gp") or 0, s_, p_.get("pos")) for s_, p_ in ss.items() if p_.get("pos")), default=(0, "", None))[2]
        cg = defaultdict(int)
        for p_ in ss.values():      # today's conference of the school (2017-19's WSC East / Pacific Coast-North fold in)
            cg[NOWCONF.get(p_.get("school"), p_.get("conference"))] += p_.get("gp") or 0
        wavg = lambda fn: (lambda v: sum(x * w for x, w in v) / sum(w for _, w in v) if v else None)(
            [(fn(p_), p_.get("gp") or 0) for p_ in ss.values() if fn(p_) is not None and (p_.get("gp") or 0)])
        prod = {"porp": wavg(lambda p_: p_.get("porp") if p_.get("porp") is not None else p_.get("porp_est")),
                "bpm": wavg(lambda p_: p_.get("bpm")), "ppg": wavg(lambda p_: p_.get("ppg")), "rpg": wavg(lambda p_: p_.get("rpg")),
                "apg": wavg(lambda p_: p_.get("apg")), "ts": wavg(lambda p_: p_.get("ts_pct"))}
        return {"k": k, "res": round(sc_of[k], 1), "prod": prod, "pos": pos, "g": GRP.get(pos, "F"), "yrs": sorted(ss),
                "ppg": avg("ppg"), "rpg": avg("rpg"), "apg": avg("apg"), "gp": gp, "hof": C_OF.get(k, k) in K,
                "conf": max(cg, key=cg.get) if cg else None}
    NOWCONF = {t_["team"]: t_.get("conference") for t_ in teams[past[-1]] if t_.get("conference")}
    cands = [career_of(k) for k in sc_of if k in P and not (k in C_OF and C_OF[k] in sc_of)]
    # production first, winning and honors less than the Hall's resume. Career impact (45%) from each season's impact
    # z-score (IMPZ: how far above his season, an estimate capped at the ALLTIME_EST_CAP percentile): the higher of
    # 45% best + 55% second-best season (a missing or below-average second season counts as average) and 65% of the
    # best alone, so two strong seasons beat an okay one plus an elite one, which beats one elite season, and one
    # really elite season (about +2.5 above its year) beats two strong ones. Then box-score production 15% (games-
    # weighted points 40% / rebounds 30% / assists 30%), honors 15%, winning 15% (the resume's), big games 10% (his own Game
    # Score vs Q1A-Q2, bigi_p: not the team's record in those games).
    # All as z-scores across the pool. The Hall's resume: winning 35, impact 30 (a percentile), honors 20, big games 15.
    RR = {r["k"]: r for r in rows + JROWS}
    def career_imp(k):
        zs = sorted((IMPZ[(s_, k)] for s_ in P[k]["seasons"] if (s_, k) in IMPZ), reverse=True)
        if not zs:
            return 0.0
        second = max(zs[1], 0.0) if len(zs) > 1 else 0.0
        return max(.45 * zs[0] + .55 * second, .65 * zs[0])
    for c in cands:
        c["prod"]["imp"] = round(career_imp(c["k"]), 2)
    ZB = {f_: _z([c["prod"][f_] for c in cands if c["prod"][f_] is not None]) for f_ in ("ppg", "rpg", "apg")}
    box = {c["k"]: .4 * ZB["ppg"](c["prod"]["ppg"] or 0) + .3 * ZB["rpg"](c["prod"]["rpg"] or 0) + .3 * ZB["apg"](c["prod"]["apg"] or 0)
           for c in cands}
    part = {"imp": lambda c: c["prod"]["imp"], "box": lambda c: box[c["k"]], "hon": lambda c: RR.get(c["k"], {}).get("hon_p", 0),
            "win": lambda c: RR.get(c["k"], {}).get("win_p", 0), "big": lambda c: RR.get(c["k"], {}).get("bigi_p", 0)}
    PZ = {n_: _z([f_(c) for c in cands]) for n_, f_ in part.items()}
    AW_ = {"imp": .45, "box": .15, "hon": .15, "win": .15, "big": .10}
    for c in cands:
        c["raw"] = sum(w * PZ[n_](part[n_](c)) for n_, w in AW_.items())
    pf = _pct_fn([c["raw"] for c in cands])
    for c in cands:
        c["score"] = round(100 * pf(c["raw"]), 1)
        c["prod"] = {f_: (round(v, 1) if v is not None else None) for f_, v in c["prod"].items()}
    cands.sort(key=lambda c: -c["raw"])
    for c in cands:
        del c["raw"]
    def pick(pool, n1, n2):
        return {"first": pool[:n1], "hm": pool[n1:n1 + n2]}
    alltime = {"state": pick(cands, *ALLTIME_STATE), "conf": {}}
    for cf in sorted({c["conf"] for c in cands if c["conf"]}):
        alltime["conf"][cf] = pick([c for c in cands if c["conf"] == cf], *ALLTIME_CONF)

    # --- Awards (the Hall of Fame page's Awards view): every season's champions, state tournament, Players of the
    # Year, All-State and each conference's awards and All-Conference teams (our picks) ---
    awards = {}
    for s in past:
        A = {"state": {}, "poy": {}, "allstate": {"first": [], "hm": []}, "conf": {}}
        ttl = TITLES.get(s, {})
        for code, key in (("state", "champ"), ("fin", "final"), ("f4", "f4"), ("e8", "e8")):
            A["state"][key] = sorted(tm for tm, l in ttl.items() if any(x[0] == code for x in l))
        A["state"]["runner"] = sorted(set(A["state"]["final"]) - set(A["state"]["champ"]))
        A["state"]["canceled"] = s == "1920"
        if s in MVP:
            A["state"]["mvp"] = MVP[s]["name"] + "|" + MVP[s]["team"]
        A["state"]["allt"] = ALLT.get(s, [])
        A["region"] = {rg: dict(REG_AW[s][rg]) for rg in ("North", "South")} if s in REG_AW else {}
        conf = defaultdict(lambda: {"champ": [], "first": [], "second": []})
        for tm, l in ttl.items():
            for x in l:
                if x[0] == "conf":
                    conf[x[1].replace(" Co-Champions", "").replace(" Champions", "")]["champ"].append(tm)
        champ_conf = {tm: c for c, d in conf.items() for tm in d["champ"]}
        for pl in players[s]:
            k = M(pl["name"]) + "|" + pl["school"]
            c = pl.get("conference") or "?"
            for b in pl.get("bdg") or []:
                if b[0] == "poy":
                    A["poy"][pl.get("region") or "?"] = k
                elif b[0] == "allstate":
                    A["allstate"]["first" if b[1] >= 3 else "hm"].append(k)
                elif b[0] in ("cpoy", "copoy", "cdpoy", "c6moy"):
                    conf[c][b[0]] = k
                elif b[0] == "allconf":
                    conf[c]["first" if b[1] >= 3 else "second"].append(k)
            if (s, k) in FOY:
                conf[c]["cfoy"] = k
            if (s, k) in MIP:
                conf[c]["cmip"] = k
        # a first-team All-State fills his All-Conference spot but shows All-State: list him on the first team too
        for k in A["allstate"]["first"]:
            pl = P[k]["seasons"].get(s, {})
            c = pl.get("conference")
            if c and k not in conf[c]["first"] and conf[c]["first"]:
                conf[c]["first"].append(k)
        for c, d in conf.items():       # the Player of the Year stands above the 1st Team, not on it
            if d.get("cpoy"):
                d["first"] = [k for k in d["first"] if k != d["cpoy"]]
        A["conf"] = {c: dict(d) for c, d in sorted(conf.items()) if c != "?"}
        awards[s] = A

    # --- Coach of the Year (North / South and each conference, 2021-22 on): the most with the least, and success.
    # (Region: the whole season. Each conference's award: conference games only, below.)
    # Over-achievement 40%: his net rating above what the roster he came in with predicted (last season's net rating and
    # the share of last season's points that came back, fitted on every team, every season); success 60%: WAB 25%
    # (winning against the schedule played: strength of schedule built in), conference win % lifted by the conference's
    # strength 15%, the run 20% (conference title, Elite Eight, Final Four, title game, state title). A .600 record or
    # better (and .600 in conference or its title) to be considered; z-scores within the season. Names: coaches.json, else
    # the Keys tenures; none = the page shows the school's head coach as TBD. ---
    import numpy as np
    try:
        COACH = json.loads((Path(__file__).resolve().parent / "coaches.json").read_text())
    except Exception:
        COACH = {}
    # past seasons' coaches from the Keys tab's tenures (generate_leaderboard KEYS_TEAMS: "seasons", else the whole
    # 2021-22 on window for a "5yr" coach); coaches.json wins where it names one
    try:
        import ast
        src = (Path(__file__).resolve().parent / "generate_leaderboard.py").read_text()
        i0 = src.index("KEYS_TEAMS = [")
        i1, depth = i0 + len("KEYS_TEAMS = "), 0
        for j in range(i1, len(src)):
            depth += {"[": 1, "]": -1}.get(src[j], 0)
            if depth == 0:
                break
        for e in ast.literal_eval(src[i1:j + 1]):
            if "cur" in e.get("windows", []):      # this season's coach (the program page's head coach)
                COACH.setdefault(e["team"], {})
                COACH[e["team"]]["2026-27"] = COACH[e["team"]].get("2026-27") or e.get("cur_coach") or e["coach"]
            if "5yr" in e.get("windows", []):
                for sy_ in e.get("seasons") or ["2021-22", "2022-23", "2023-24", "2024-25", "2025-26"]:
                    COACH.setdefault(e["team"], {})
                    COACH[e["team"]][sy_] = COACH[e["team"]].get(sy_) or e["coach"]
    except Exception as ex:
        print("  Coach of the Year: Keys tenures not read:", ex)
    rec = lambda x: (lambda m: (int(m[1]), int(m[2])) if m else (0, 0))(re.match(r"(\d+)-(\d+)", x or ""))
    def pts_by(s, school):
        return {M(p_["name"]): (p_.get("ppg") or 0) * (p_.get("gp") or 0) for p_ in players[s] if p_["school"] == school}
    X, Y, KEY = [], [], []
    for i, s in enumerate(past[1:], 1):
        pv = past[i - 1]
        prev = {t_["team"]: t_ for t_ in teams[pv]}
        for t_ in teams[s]:
            tp = prev.get(t_["team"])
            if not tp or not (t_.get("ortg") or 0) or (t_.get("gp") or 0) < 15:
                continue
            a, b = pts_by(pv, t_["team"]), pts_by(s, t_["team"])
            ret = sum(v_ for n_, v_ in a.items() if n_ in b) / (sum(a.values()) or 1)
            X.append([tp.get("net_rtg") or 0, ret, (tp.get("net_rtg") or 0) * ret, 1])
            Y.append(t_.get("net_rtg") or 0)
            KEY.append((s, t_["team"]))
    coef = np.linalg.lstsq(np.array(X), np.array(Y), rcond=None)[0] if X else None
    OVER = {k_: (y_ - float(np.dot(x_, coef)), float(np.dot(x_, coef)), x_[1]) for k_, x_, y_ in zip(KEY, X, Y)}
    # the conference award: conference games only (conference net rating above what the roster projected in
    # conference play, fitted the same way; conference win %; the title)
    CT = {s: {t_["team"]: t_ for t_ in _first(SD[s], r"CONF_TEAM_DATA_\d+")} for s in past}
    XC, YC, KC = [], [], []
    for i, s in enumerate(past[1:], 1):
        pv = past[i - 1]
        prev_all = {t_["team"]: t_ for t_ in teams[pv]}
        for tm, t_ in CT[s].items():
            if (s, tm) not in OVER or (t_.get("gp") or 0) < 6:
                continue
            pn = (CT[pv].get(tm) or {}).get("net_rtg")
            if pn is None:
                pn = (prev_all.get(tm) or {}).get("net_rtg") or 0
            ret = OVER[(s, tm)][2]
            XC.append([pn, ret, pn * ret, 1])
            YC.append(t_.get("net_rtg") or 0)
            KC.append((s, tm))
    coefc = np.linalg.lstsq(np.array(XC), np.array(YC), rcond=None)[0] if XC else None
    OVERC = {k_: (y_ - float(np.dot(x_, coefc)), float(np.dot(x_, coefc)), y_) for k_, x_, y_ in zip(KC, XC, YC)}
    COY = {}
    for s in [x for x in past if x >= "1718"]:      # needs last season (the roster projection): 2016-17 (scraped 12/2/2026) has none
        sy = "20" + s[:2] + "-" + s[2:]
        try:
            wf = Path(__file__).resolve().parent / (f"wab_results_{sy.replace('-', '_')}.json" if s != "2526" else "wab_results.json")
            WAB = {w["team"]: w["wab"] for w in json.loads(wf.read_text())}
        except Exception:
            WAB = {}
        cnet = defaultdict(list)
        for t_ in teams[s]:
            if (t_.get("ortg") or 0) and t_.get("conference"):
                cnet[t_["conference"]].append(t_.get("net_rtg") or 0)
        cstr = {c: sum(v_) / len(v_) for c, v_ in cnet.items()}
        zc = _z(list(cstr.values()))
        rows_ = []
        for t_ in teams[s]:
            tm = t_["team"]
            if (s, tm) not in OVER:
                continue
            w, l = rec(t_.get("record"))
            cw, cl = rec(t_.get("conf"))
            r_ = runs(s, tm) | ({"conf"} if any(x[0] == "conf" for x in TITLES.get(s, {}).get(tm, [])) else set())
            run = ("conf" in r_) + max([4 if "state" in r_ else 3 if "fin" in r_ else 2 if "f4" in r_ else 1 if "e8" in r_ else 0])
            rows_.append({"team": tm, "region": t_.get("region"), "conf": t_.get("conference"), "wp": w / (w + l) if w + l else 0,
                          "record": t_.get("record"), "crec": t_.get("conf"), "over": OVER[(s, tm)][0], "exp": OVER[(s, tm)][1],
                          "ret": OVER[(s, tm)][2], "net": t_.get("net_rtg") or 0, "wab": WAB.get(tm),
                          "cwp": cw / (cw + cl) if cw + cl else 0, "cq": (cw / (cw + cl) if cw + cl else 0) + .25 * zc(cstr.get(t_.get("conference"), 0)), "run": run,
                          "stage": "State Champions" if "state" in r_ else "State Runner-up" if "fin" in r_ else
                                   "Final Four" if "f4" in r_ else "Elite Eight" if "e8" in r_ else "",
                          "ctitle": "conf" in r_})
        if not rows_:
            continue
        zo, zw, zq, zr = (_z([r[f] for r in rows_ if r[f] is not None]) for f in ("over", "wab", "cq", "run"))
        for r in rows_:
            r["score"] = COY_W[0] * zo(r["over"]) + COY_W[1] * (zw(r["wab"]) if r["wab"] is not None else 0) + COY_W[2] * zq(r["cq"]) + COY_W[3] * zr(r["run"])
        # success to be considered: a .600 record and a .600 conference record (or the conference title)
        ok = [r for r in rows_ if r["wp"] >= .6 and (r["ctitle"] or r["cwp"] >= .6)]
        out = {"region": {}, "conf": {}}
        crows = [dict(r, cover=OVERC[(s, r["team"])][0], cexp=OVERC[(s, r["team"])][1], cnet=OVERC[(s, r["team"])][2])
                 for r in rows_ if (s, r["team"]) in OVERC]
        if crows:
            zco, zcw = _z([r["cover"] for r in crows]), _z([r["cwp"] for r in crows])
            zct = _z([int(r["ctitle"]) for r in crows])
            for r in crows:
                r["cscore"] = .60 * zco(r["cover"]) + .30 * zcw(r["cwp"]) + .10 * zct(int(r["ctitle"]))
            byc = defaultdict(list)
            for r in crows:
                if r["conf"] and (r["ctitle"] or r["cwp"] >= .6):
                    byc[r["conf"]].append(r)
            for g, rs in byc.items():
                b = max(rs, key=lambda r: r["cscore"])
                why = [f"{b['crec']} in conference",
                       f"conference net {b['cnet']:+.1f}, {b['cover']:+.1f} over the {b['cexp']:+.1f} his roster projected"]
                if b["ctitle"]:
                    why.append("conference champions")
                out["conf"][g] = {"team": b["team"], "coach": (COACH.get(b["team"]) or {}).get(sy) or "", "why": why}
        for key_, grp in (("region", lambda r: r["region"]),):
            by = defaultdict(list)
            for r in ok:
                if grp(r):
                    by[grp(r)].append(r)
            for g, rs in by.items():
                b = max(rs, key=lambda r: r["score"])
                why = [b["record"] + (f" ({b['crec']} conf)" if b["crec"] else ""),
                       f"net {b['net']:+.1f}, {b['over']:+.1f} over the {b['exp']:+.1f} his roster projected ({round(100 * b['ret'])}% of last season's points back)"]
                if b["wab"] is not None:
                    why.append(f"WAB {b['wab']:+.1f}")
                why += [x for x in (b["stage"], "conference champions" if b["ctitle"] else "") if x]
                out[key_][g] = {"team": b["team"], "coach": (COACH.get(b["team"]) or {}).get(sy) or "", "why": why}
        COY[s] = out
    for s, A in awards.items():
        if s in COY:
            A["coy"] = COY[s]["region"]
            for c, d in A["conf"].items():
                if c in COY[s]["conf"]:
                    d["coy"] = COY[s]["conf"][c]

    # --- Best Seasons (the Hall page's Best Seasons view): one season of a career, graded against every season since
    # 2017-18. Impact 35% (his PRPG! + BPM percentile within his season; an estimate capped at EST_CAP), winning 25%
    # (team win %, net rank, conference title, the state run, scaled by his place on his team), honors 20% (that
    # season's awards: Region / conference awards, All-State, All-Conference, Freshman / Most Improved, State Tournament
    # MVP / All-Tournament), big games 20% (that season's quad results and Game Score vs Q1A-Q2). Pool: seasons with
    # an honor or a top-10% impact; percentiles within it; the top BEST_N listed ---
    AWV = {"poy": 6, "cpoy": 3, "copoy": 2, "cdpoy": 2, "c6moy": 1}
    pool = []
    for s in past:
        sy = "20" + s[:2] + "-" + s[2:]
        for p in players[s]:
            k = M(p["name"]) + "|" + p["school"]
            if (s, k) not in IMP:
                continue
            imp, pl, impc = IMP[(s, k)]
            bd = p.get("bdg") or []
            conf = p.get("conference") or "Conference"
            ab = lambda b: b[3] if len(b) > 3 and b[3] else conf
            aw, hn = [], 0
            for b in bd:
                if b[0] in AWV:
                    hn += AWV[b[0]]
                    aw.append([b[0], {"poy": f"{p.get('region') or ''} Region Player of the Year".strip(), "cpoy": f"{ab(b)} Player of the Year",
                               "copoy": f"{ab(b)} Offensive Player of the Year", "cdpoy": f"{ab(b)} Defensive Player of the Year",
                               "c6moy": f"{ab(b)} Sixth Man of the Year"}[b[0]]])
                elif b[0] == "allstate":
                    hn += 4 if b[1] >= 3 else 2
                    aw.append(["as", "All-State 1st Team" if b[1] >= 3 else "All-State Honorable Mention"])
                elif b[0] == "allconf":
                    hn += 2 if b[1] >= 3 else 1
                    aw.append(["ac", f"All-{conf} {'1st' if b[1] >= 3 else '2nd'} Team"])
            if (s, k) in FOY:
                hn += 1
                aw.append(["cfoy", f"{FOY[(s, k)]} Freshman of the Year"])
            for code, rg in RA.get((s, k), []):
                hn += RAW_PTS[code] + (1 if code == "rmip" else 0)
                aw.append([{"ropoy": "copoy", "rdpoy": "cdpoy", "r6moy": "c6moy", "rfoy": "cfoy", "rmip": "mip"}[code], f"{rg} Region {RAW_LAB[code]}"])
            if (s, k) in MIP and not any(c == "rmip" for c, _ in RA.get((s, k), [])):
                hn += 1
                aw.append(["mip", f"{MIP[(s, k)]} Most Improved Player"])
            if s in MVP and MVP[s]["name"] + "|" + MVP[s]["team"] == k:
                hn += 4
                aw.insert(0, ["mvp", "State Tournament MVP"])
            elif k in ALLT.get(s, []):
                hn += 2
                aw.append(["allt", "State All-Tournament Team"])
            if not hn and imp < .9:
                continue
            tm = TEAM.get((s, p["school"]), {"wp": .5, "netp": .5})
            r_ = runs(s, p["school"])
            run = 1 if "state" in r_ else .7 if "fin" in r_ else .5 if "f4" in r_ else .3 if "e8" in r_ else 0
            ctl = [x[1] for x in TITLES.get(s, {}).get(p["school"], []) if x[0] == "conf"]
            role = [1, .9, .8, .7][pl] if pl < 4 else .6
            win = role * (.35 * tm["wp"] + .25 * tm["netp"] + .30 * run + .10 * bool(ctl))
            Q = {q: [0, 0, 0.0] for q in ("1A", "1", "2", "3", "4")}
            for g in GAMES.get(k, []):
                if g["s"] == s and g["quad"]:
                    Q[g["quad"]][0 if g["w"] else 1] += 1
                    Q[g["quad"]][2] += g["gs"]
            n = sum(x[0] + x[1] for x in Q.values())
            qval = sum(x[0] * QWIN[q] - x[1] * QLOSS[q] for q, x in Q.items()) / n if n else 0
            n12 = sum(Q[q][0] + Q[q][1] for q in ("1A", "1", "2"))
            bgs = sum(Q[q][2] for q in ("1A", "1", "2")) / n12 if n12 else 0
            team_row = next((x for x in teams[s] if x["team"] == p["school"]), {})
            stage = ("State Champions" if "state" in r_ else "State Runner-up" if "fin" in r_ else "Final Four" if "f4" in r_
                     else "Elite Eight" if "e8" in r_ else "")
            pool.append({"k": k, "s": s, "imp": impc, "win": win, "hon": hn, "qval": qval, "bgs": bgs, "n12": n12,
                         "aw": aw, "team": [x for x in (team_row.get("record"), stage, ctl[0] if ctl else "") if x],
                         "line": [p.get("gp"), p.get("ppg"), p.get("rpg"), p.get("apg"), p.get("bpm")],
                         "q": {q: Q[q][:2] for q in Q}, "pos": p.get("pos"), "_p": p, "crec": team_row.get("conf"),
                         "tnet": team_row.get("net_rtg"),
                         "hof": C_OF.get(k, k) in K})
    for c in ("imp", "win", "hon", "qval", "bgs"):
        f = _pct_fn([r[c] for r in pool])
        for r in pool:
            r[c + "_p"] = f(r[c])
    for r in pool:      # big games: his own Game Score vs Q1A-Q2 (not his team's record against them), few games -> the middle
        rel = min(1, r["n12"] / 6)
        r["big"] = rel * r["bgs_p"] + (1 - rel) * .5
    fb = _pct_fn([r["big"] for r in pool])
    for r in pool:
        r["big_p"] = fb(r["big"])
        r["score"] = 100 * (.35 * r["imp_p"] + .25 * r["win_p"] + .20 * r["hon_p"] + .20 * r["big_p"])
    pool.sort(key=lambda r: -r["score"])
    # ranks within his season (qualified players), his three best games, the records he set, his season's badges
    SRK = {}
    for s in past:
        q_ = [p_ for p_ in players[s] if p_.get("q") and (s, M(p_["name"]) + "|" + p_["school"]) in IMP]
        for f_, key_ in (("imp", lambda p_: IMP[(s, M(p_["name"]) + "|" + p_["school"])][0]), ("ppg", lambda p_: p_.get("ppg") or 0),
                         ("porp", lambda p_: p_.get("porp") if p_.get("porp") is not None else (p_.get("porp_est") or 0))):
            for i_, p_ in enumerate(sorted(q_, key=lambda x: -key_(x))):
                SRK[(s, M(p_["name"]) + "|" + p_["school"], f_)] = (i_ + 1, len(q_))
    AWARD_CODES = {"allstate", "allconf", "poy", "cpoy", "copoy", "cdpoy", "c6moy"}
    best = []
    for r in pool[:BEST_N]:
        p_, k, s = r["_p"], r["k"], r["s"]
        gl = [g for g in GAMES.get(k, []) if g["s"] == s and g["ccc"]]
        top = sorted(gl, key=lambda g: -g["gs"])[:3]
        keep = ("s", "d", "opp", "net", "rk", "N", "w", "score", "gs", "bpm", "pts", "reb", "ast", "stl", "blk", "tpm", "fgm", "fga")
        rk_, n_ = RANK[s][0].get(p_["school"]), RANK[s][1]
        best.append({"k": k, "s": s, "score": round(r["score"], 1), "imp": round(100 * r["imp_p"]), "win": round(100 * r["win_p"]),
                     "hon": round(100 * r["hon_p"]), "big": round(100 * r["big_p"]), "aw": r["aw"], "team": r["team"],
                     "crec": r["crec"], "tnet": r["tnet"], "tnrk": [rk_, n_] if rk_ else None,
                     "q": r["q"], "pos": p_.get("pos"), "hof": r["hof"], "ht": height(k, P[k]) if k in P else None,
                     "st": {f_: p_.get(f_) for f_ in ("gp", "mpg", "ppg", "rpg", "apg", "spg", "bpg", "topg", "fgp", "tpp", "ftp", "ts_pct",
                                                       "efg_pct", "usage_pct", "ind_ortg", "porp", "porp_est", "bpm", "obpm", "dbpm", "per", "fm")},
                     "srk": {f_: SRK.get((s, k, f_)) for f_ in ("imp", "ppg", "porp")},
                     "bdg": [list(b[:2]) for b in (p_.get("bdg") or []) if b[0] not in AWARD_CODES],
                     "games": [dict({f_: g[f_] for f_ in keep}, tags=list(dict.fromkeys(REC.get((k, g["d"]), [])))) for g in top],
                     "bad": bad_of(k, s),
                     "recs": sorted({f"{tg} vs {RECOPP.get((k, g['d']), '?')}, {g['d']}" for g in gl for tg in REC.get((k, g["d"]), [])
                                     if tg.startswith(("School record", "Tied school", "State record", "Tied state"))})})

    # --- Best Teams (the Hall page's Best Teams view): every team-season since 2017-18 graded against every other.
    # Dominance 35% (net rating), winning 25% (win %, conference win %), the postseason 20% (state title / title game /
    # Final Four / Elite Eight, conference title), schedule 20% (strength of schedule and quality wins: Q1A-Q2 results);
    # percentiles over all team-seasons; the top BEST_TEAMS listed ---
    tpool = []
    for s in past:
        sy = "20" + s[:2] + "-" + s[2:]
        for tr in teams[s]:
            tm = tr["team"]
            if not (tr.get("ortg") or 0) or (tr.get("gp") or 0) < 15:
                continue
            w, l = rec(tr.get("record"))
            cw, cl = rec(tr.get("conf"))
            r_ = runs(s, tm)
            ctl = [x[1] for x in TITLES.get(s, {}).get(tm, []) if x[0] == "conf"]
            run = (1 if "state" in r_ else .7 if "fin" in r_ else .5 if "f4" in r_ else .3 if "e8" in r_ else 0) + .1 * bool(ctl)
            TG = TGAMES.get((s, tm), [])
            Q = {q: [0, 0] for q in ("1A", "1", "2", "3", "4")}
            for g in TG:
                if g["quad"]:
                    Q[g["quad"]][0 if g["w"] else 1] += 1
            qual = sum(Q[q][0] * QWIN[q] - Q[q][1] * QLOSS[q] for q in Q)
            roster = [p_ for p_ in players[s] if p_["school"] == tm]
            hofs = [p_["name"] for p_ in roster if C_OF.get(M(p_["name"]) + "|" + tm, M(p_["name"]) + "|" + tm) in K]
            as1 = [p_["name"] for p_ in roster if any(b[0] == "allstate" and b[1] >= 3 for b in p_.get("bdg") or [])]
            ashm = [p_["name"] for p_ in roster if any(b[0] == "allstate" and b[1] == 2 for b in p_.get("bdg") or [])]
            aw = [[b[0], p_["name"]] for p_ in roster for b in (p_.get("bdg") or []) if b[0] in ("poy", "cpoy", "copoy", "cdpoy", "c6moy")]
            top = max(roster, key=lambda p_: IMP.get((s, M(p_["name"]) + "|" + tm), (0, 9, 0))[0], default=None)
            wins = sorted([g for g in TG if g["w"] and g["rk"]], key=lambda g: g["rk"])[:4]
            stage = ("State Champions" if "state" in r_ else "State Runner-up" if "fin" in r_ else "Final Four" if "f4" in r_
                     else "Elite Eight" if "e8" in r_ else "")
            rk_ = RANK[s][0].get(tm)
            tpool.append({"k": tm + "|" + s, "team": tm, "s": s, "net": tr.get("net_rtg") or 0, "wpv": .7 * (w / (w + l) if w + l else 0) + .3 * (cw / (cw + cl) if cw + cl else 0),
                          "run": run, "sos": tr.get("sos") or 0, "qual": qual,
                          "out": {"team": tm, "s": s, "record": tr.get("record"), "crec": tr.get("conf"), "conf": tr.get("conference"),
                                  "net": tr.get("net_rtg"), "ortg": tr.get("ortg"), "drtg": tr.get("drtg"), "sos": tr.get("sos"),
                                  "tempo": tr.get("tempo"), "nrk": [rk_, RANK[s][1]] if rk_ else None, "stage": stage,
                                  "ctitle": ctl[0] if ctl else "", "coach": (COACH.get(tm) or {}).get(sy) or "",
                                  "coy": [g_ for g_, x_ in (COY.get(s, {}).get("region", {}) | COY.get(s, {}).get("conf", {})).items() if x_["team"] == tm],
                                  "hofs": hofs, "as1": as1, "ashm": ashm, "aw": aw,
                                  "top": [top["name"], top.get("ppg"), top.get("rpg"), top.get("apg")] if top else None,
                                  "q": Q, "wins": [{f_: g[f_] for f_ in ("d", "opp", "rk", "N", "score", "home")} for g in wins],
                                  "mvp": MVP[s]["name"] if s in MVP and MVP[s]["team"] == tm else ""}})
    for c in ("net", "wpv", "run", "sos", "qual"):
        f = _pct_fn([r[c] for r in tpool])
        for r in tpool:
            r[c + "_p"] = f(r[c])
    for r in tpool:
        r["sch"] = .5 * r["sos_p"] + .5 * r["qual_p"]
    fs = _pct_fn([r["sch"] for r in tpool])
    for r in tpool:
        r["sch_p"] = fs(r["sch"])
        r["score"] = 100 * (.35 * r["net_p"] + .25 * r["wpv_p"] + .20 * r["run_p"] + .20 * r["sch_p"])
    tpool.sort(key=lambda r: -r["score"])
    best_teams = [dict(r["out"], score=round(r["score"], 1), dom=round(100 * r["net_p"]), win=round(100 * r["wpv_p"]),
                       post=round(100 * r["run_p"]), sched=round(100 * r["sch_p"])) for r in tpool[:BEST_TEAMS]]

    # --- Program pages (the Hall page's "Programs" picker): per school, every season since 2017-18 (record, conference
    # record, net and its rank, coach, team honors, its players' awards), its best careers by the All-Time Teams score,
    # Hall of Famers, best seasons / teams. Records and jerseys come from the page's own data ---
    ACODE = {"poy": "Region Player of the Year", "cpoy": "Player of the Year", "copoy": "Offensive Player of the Year",
             "cdpoy": "Defensive Player of the Year", "c6moy": "Sixth Man of the Year"}
    programs = defaultdict(lambda: {"seasons": [], "alltime": []})
    for s in past:
        sy = "20" + s[:2] + "-" + s[2:]
        rk, N = RANK[s]
        coy = COY.get(s, {})
        for tr in teams[s]:
            tm = tr["team"]
            if not (tr.get("ortg") or 0):
                continue
            r_ = runs(s, tm)
            th = [x[1] for x in TITLES.get(s, {}).get(tm, []) if x[0] == "conf"]
            th += ["State Champions" if "state" in r_ else "State Runner-up" if "fin" in r_ else "Final Four" if "f4" in r_
                   else "Elite Eight" if "e8" in r_ else ""]
            th += [f"Coach of the Year ({g_})" for g_, x_ in (coy.get("region", {}) | coy.get("conf", {})).items() if x_["team"] == tm]
            aw = []
            for p_ in players[s]:
                if p_["school"] != tm:
                    continue
                k_ = M(p_["name"]) + "|" + tm
                cf_ = p_.get("conference") or ""
                for b in p_.get("bdg") or []:
                    if b[0] in ACODE:
                        aw.append([M(p_["name"]), (p_.get("region") + " " if b[0] == "poy" and p_.get("region") else
                                                ((b[3] if len(b) > 3 and b[3] else cf_) + " ")) + ACODE[b[0]]])
                    elif b[0] == "allstate":
                        aw.append([M(p_["name"]), "All-State 1st Team" if b[1] >= 3 else "All-State Honorable Mention"])
                if (s, k_) in FOY:
                    aw.append([M(p_["name"]), f"{FOY[(s, k_)]} Freshman of the Year"])
                for code, rg in RA.get((s, k_), []):
                    aw.append([M(p_["name"]), f"{rg} Region {RAW_LAB[code]}"])
                if (s, k_) in MIP and not any(c == "rmip" for c, _ in RA.get((s, k_), [])):
                    aw.append([M(p_["name"]), f"{MIP[(s, k_)]} Most Improved Player"])
                if s in MVP and MVP[s]["name"] == p_["name"] and MVP[s]["team"] == tm:
                    aw.insert(0, [M(p_["name"]), "State Tournament MVP"])
            programs[tm]["seasons"].append({"s": s, "record": tr.get("record"), "conf": tr.get("conf"), "cname": tr.get("conference"),
                                            "net": tr.get("net_rtg"), "rank": [rk.get(tm), N], "honors": [x for x in th if x],
                                            "awards": aw, "coach": (COACH.get(tm) or {}).get(sy) or ""})
    for c in cands:                           # the school's best careers (the All-Time Teams score), a career at two
        for sc_ in c["k"].split("|")[1].split(" / "):          # schools listed at each
            programs[sc_]["alltime"].append({f_: c[f_] for f_ in ("k", "score", "pos", "yrs", "ppg", "rpg", "apg", "hof")})
    for sc_, x in programs.items():
        x["alltime"] = sorted(x["alltime"], key=lambda c: -c["score"])[:10]
        x["seasons"].sort(key=lambda r: r["s"], reverse=True)
        x["now"] = (COACH.get(sc_) or {}).get("2026-27") or ""      # this season's head coach
    programs = dict(programs)

    # --- 2026-27 awards race (Awards view, season 2026-27): each region's top 10 for Player of the Year, Offensive,
    # Defensive, Sixth Man, Freshman and Most Improved, by the same ratings as the awards, with the numbers behind
    # each. From the current season's players / teams (write() passes them; else read from ../index.html) ---
    def awards_race(cp, ct):
        f1 = lambda x: "—" if x is None else f"{x:.1f}"
        yr_ = lambda s: "20" + s[:2] + "-" + s[2:]
        tn = {t_["team"]: t_.get("net_rtg") or 0 for t_ in ct}
        td = {t_["team"]: t_.get("drtg") or 0 for t_ in ct}
        trec = {t_["team"]: t_.get("record") or "" for t_ in ct}
        rk = {tm: i + 1 for i, tm in enumerate(sorted(tn, key=lambda x: -tn[x]))}
        rkd = {tm: i + 1 for i, tm in enumerate(sorted(td, key=lambda x: td[x]))}
        tg = Counter()
        for p in cp:
            tg[p["school"]] = max(tg[p["school"]], p.get("gp") or 0)
        K = lambda p: M(p["name"]) + "|" + p["school"]
        out = {}
        for rg in ("North", "South"):
            q = [p for p in cp if p.get("region") == rg and p.get("gp") and p["gp"] >= max(2, .5 * tg[p["school"]])
                 and ((p.get("min_pct") or 0) >= 30 if not p.get("fm") else ((p.get("ppg") or 0) >= 4 or (p.get("rpg") or 0) >= 3))]
            if not q:
                continue
            real = [p for p in q if not p.get("fm") and p.get("porp") is not None]
            zp = _z([p["porp"] for p in real])
            zb = _z([p["bpm"] for p in real if p.get("bpm") is not None])
            def imp(p):
                pr = p.get("porp") if p.get("porp") is not None else p.get("porp_est")
                if pr is None:
                    return None
                return zp(pr) + (zb(p["bpm"]) if p.get("bpm") is not None and not p.get("fm") else zp(pr))
            rv = _pct_fn([imp(p) for p in real if imp(p) is not None])
            rt = {p["school"] for p in q}
            znet, zdr = _z([tn.get(x, 0) for x in rt]), _z([td.get(x, 0) for x in rt])
            zk = {f_: _z([p[f_] for p in real if p.get(f_) is not None]) for f_ in ("spg", "bpg", "drpg", "ind_drtg")}
            zv = lambda p, f_: zk[f_](p[f_]) if p.get(f_) is not None else 0
            team = lambda p: f"{p['school']} {trec.get(p['school'], '')}, #{rk.get(p['school'], '—')} net"
            line = lambda p: f"{f1(p.get('ppg'))} ppg · {f1(p.get('rpg'))} rpg · {f1(p.get('apg'))} apg"
            prpg = lambda p: (f"PRPG! {f1(p.get('porp'))}" if p.get("porp") is not None and not p.get("fm")
                              else f"PRPG! (est) {f1(p.get('porp_est'))}")
            def top(ps, val, why):
                ps = [p for p in ps if val(p) is not None]
                return [{"k": K(p), "why": why(p), "s": round(val(p), 2)} for p in sorted(ps, key=val, reverse=True)[:10]]
            POY = lambda p: None if imp(p) is None else imp(p) + .8 * znet(tn.get(p["school"], 0))
            VAL = lambda p: None if imp(p) is None else .5 * imp(p) + .5 * znet(tn.get(p["school"], 0))
            DEF = lambda p: (zv(p, "spg") + zv(p, "bpg") + .5 * zv(p, "drpg") - (zv(p, "ind_drtg") if not p.get("fm") else 0)
                             - 1.5 * zdr(td.get(p["school"], 0)))
            R = {}
            R["poy"] = top(q, POY, lambda p: [line(p), prpg(p) + (f" · BPM {f1(p['bpm'])}" if p.get("bpm") is not None else ""),
                                              team(p)])
            R["ropoy"] = top(q, lambda p: p.get("ppg"), lambda p: [f"{f1(p.get('ppg'))} ppg on {f1(p.get('ts_pct'))} TS%",
                             f"{p.get('tpm') or 0} threes · {f1(p.get('ftp'))} FT%", team(p)])
            R["rdpoy"] = top(q, DEF, lambda p: [f"{f1(p.get('spg'))} spg · {f1(p.get('bpg'))} bpg · {f1(p.get('drpg'))} def reb",
                             (f"DRtg {f1(p.get('ind_drtg'))} · " if not p.get("fm") else "") + f"team DRtg #{rkd.get(p['school'], '—')}",
                             team(p)])
            R["r6moy"] = top([p for p in q if (p.get("gs") or 0) <= .35 * p["gp"]], VAL,
                             lambda p: [f"started {p.get('gs') or 0} of {p['gp']}", line(p), team(p)])
            # a freshman: first season in our data (box scores included) and not listed So on the roster
            frs = [p for p in q if p.get("cls") != "So" and is_fr(CUR, M(p["name"]), p["school"])
                   and (CUR, M(p["name"])) not in FRESHMAN_NOT]
            R["rfoy"] = top(frs, VAL, lambda p: [("freshman (roster), first season" if p.get("cls") == "Fr" else "first season seen"),
                                                 line(p), team(p)])
            mip = []
            pv = past[-1]
            for p in q:
                k0 = (pv, K(p))
                if k0 in IMP and imp(p) is not None:
                    was = P[K(p)]["seasons"].get(pv, {}) if K(p) in P else {}
                    mip.append((rv(imp(p)) - IMP[k0][0], p, IMP[k0][0], was.get("ppg")))
            R["rmip"] = [{"k": K(p), "why": [f"impact percentile {round(100 * a)} → {round(100 * rv(imp(p)))} (+{round(100 * d)}) vs {yr_(pv)}",
                                              f"{f1(b)} → {f1(p.get('ppg'))} ppg", team(p)], "s": round(100 * d)}
                         for d, p, a, b in sorted(mip, key=lambda x: -x[0])[:10]]
            out[rg] = R
        return out
    RACE = {}
    if season_files.get("__cur__"):
        try:
            RACE = awards_race(*season_files["__cur__"])
        except Exception as ex:
            print("  Hall of Fame: awards race not built:", ex)
    if RACE:
        awards[CUR] = {"race": RACE, "state": {}, "poy": {}, "allstate": {"first": [], "hm": []}, "conf": {}}

    return {"programs": programs, "alltime": alltime, "best_teams": best_teams, "bad": {k: bad_of(k) for k in keys if bad_of(k)}, "best": best, "best_pool": len(pool), "alias": {k: ck for k, ck in C_OF.items() if ck in K}, "awards": awards, "jerseys": jerseys, "colors": colors, "order": keys, "bio": bio, "hof": hof, "car": car, "hon": hon, "games": games, "career": career, "res": res,
            "mvp": MVP, "allt": ALLT, "players": len(all_names)}


def _cur_from_page():
    """The current season's players / teams as the built page holds them (../index.html)."""
    try:
        t = (Path(__file__).resolve().parent.parent / "index.html").read_text(encoding="utf-8")
        def get(prefix):
            i = t.index(prefix) + len(prefix)
            v, _ = json.JSONDecoder().raw_decode(t[i:])
            return _rows(v) if isinstance(v, dict) else v
        return get("const DATA = __unpack("), get("const TEAM_DATA = __fixGames(__unpack(")
    except Exception:
        return None


def write(season_files, cur=None):
    """{'hof.js': ...} for season_data (the Hall of Fame page reads it). A --fast build carries only the current
    season's files: the past seasons (season_, boxes_, records_) are read from the saved season_data then."""
    files = dict(season_files)
    sd = Path(__file__).resolve().parent.parent / "season_data"
    for f in sd.glob("*.js"):
        if f.name.startswith(("season_", "boxes_", "records_", "rosters_")) and (
                f.name not in files or len(files[f.name]) < f.stat().st_size // 2):   # --fast: past seasons left empty
            files[f.name] = f.read_text(encoding="utf-8")
    files["__cur__"] = cur or _cur_from_page()
    data = build(files)
    if not data["order"]:
        print("  Hall of Fame: no data, season_data/hof.js left as it was")
        return {}
    print(f"  Hall of Fame: {len(data['order'])} inductees of {data['players']} players")
    return {"hof.js": "__installHof(" + json.dumps(data, separators=(",", ":")) + ");\n"}
