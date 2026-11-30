"""Moorpark's possession tracker matched to the state play-by-play, play by play, for film review.

    python match_tracker_pbp.py <tracker season export .json> [--game 2026-11-13]
        -> internal_data/tracker_pbp/<date>_<opponent>.json (each tracker play with the play-by-play's player, clock
           and score; who the tracker had on the floor) and tracker_pbp/CHECK.md (what to look at on film)

The tracker logs every play in order, most of them as TEAM, with Moorpark's five from its subs; the play-by-play names
the player and has the clock. The two are lined up half by half on their shots, free throws, rebounds, turnovers and
steals (team + kind), the way a diff lines up two texts. Listed to check on film:
  - a play only one side has (a missed shot the scorer never logged, a rebound the tracker skipped...)
  - the same moment, different play (2 vs 3 points, make vs miss)
  - a Moorpark player the play-by-play credits who wasn't in the tracker's five then
  - each half's points, if they differ
Your call on film goes in internal_data/tracker_pbp/fixes/<date>_<opponent>.json (it wins over both):
  {"fix": [{"id": "<tracker play id>", "player": "Eric Kubel"}, {"id": "...", "k": "3m"},
           {"at": "1H 18:24", "note": "..."},       ("at": checked on film, the tracker had it right; no change)
           {"at": "1H 07:00", "add": true, "blk": "Ashton Carraway", "who": {"dreb": "..."}}]}   (the tracker missed it: the play-by-play's
                                                     plays at that clock are added, with the tracker's five then)
  A fixed or settled item drops off CHECK.md.
"""
import argparse
import difflib
import json
import re
from pathlib import Path

PBP_DIR = Path("2026-27 Play by Play")
REB, MISS = {"oreb", "dreb"}, {"2x", "3x", "ftx"}   # TEAM rebound = out of bounds off a shot, no player: a real rebound
OUT = Path("internal_data/tracker_pbp")
KINDS = {"2m", "2x", "3m", "3x", "ftm", "ftx", "oreb", "dreb", "to", "stl"}   # tracker stl -> the other side's to


def pbp_kind(action):
    a = action.lower()
    if a.startswith("made free throw"):
        return "ftm"
    if a.startswith("missed free throw"):
        return "ftx"
    if a.startswith("made"):
        return "3m" if "3-pt" in a else "2m"
    if a.startswith("missed"):
        return "3x" if "3-pt" in a else "2x"
    if a == "offensive rebound":
        return "oreb"
    if a == "defensive rebound":
        return "dreb"
    if a.startswith("turnover"):
        return "to"
    if a.startswith("steal"):
        return "stl"
    return None


def name_of(raw):
    """'KHAWAJA,QUIAN' -> 'Quian Khawaja'."""
    if not raw or raw.upper() == "TEAM":
        return "TEAM"
    last, _, first = raw.partition(",")
    return f"{first.strip().title()} {last.strip().title()}".strip()


def same_person(a, b):
    na, nb = re.sub(r"[^a-z ]", "", a.lower()).split(), re.sub(r"[^a-z ]", "", b.lower()).split()
    from difflib import SequenceMatcher       # spellings differ (Sunquist / Sundquist, Maclino / Macalino)
    return bool(na and nb) and na[0][0] == nb[0][0] and SequenceMatcher(None, na[-1], nb[-1]).ratio() >= .8


def pbp_file(date, opp):
    d = date.replace("-", "")
    slug = re.sub(r"[^a-z]+", "_", opp.lower()).strip("_")
    hits = [f for f in PBP_DIR.glob(f"{d}_*.json") if slug in f.stem and "moorpark" in f.stem]
    return hits[0] if hits else None


def match_game(g, fixes):
    f = pbp_file(g["date"], g["opp"])
    if not f:
        return None
    pb = json.loads(f.read_text())
    moor_side = 1 if pb["home"] == "Moorpark" else 0
    fx = {x["id"]: x for x in fixes.get("fix", []) if x.get("id")}
    settled = [x["at"] for x in fixes.get("fix", []) if x.get("at") and not x.get("add")]   # "1H 18:24": tracker right
    adds = {x["at"]: x for x in fixes.get("fix", []) if x.get("add")}   # "1H 07:00": the play-by-play's plays there happened
    out, check = [], []
    pts = {}
    for hi, per in enumerate(g["periods"][:2], 1):
        # the tracker: plays in order, Moorpark's five at each
        five, rows = [], []
        for e in g["ev"]:
            if e.get("per") != per:
                continue
            if e["t"] == "sub" and e.get("team") == "a":
                five = list(e["five"])
            if e["t"] == "play" and e.get("k") in KINDS | {"offf"}:
                e = dict(e, **{k: v for k, v in fx.get(e["id"], {}).items() if k != "id"})
                tm = "M" if e["team"] == "a" else "O"
                if e["k"] == "offf":        # an offensive foul is the fouler's turnover (the play-by-play logs both)
                    e["k"] = "to"
                if e["k"] == "stl":         # the tracker logs a steal as the stealing team's play: the other side's turnover
                    tm, e["k"] = ("O" if tm == "M" else "M"), "to"
                    e["stolen"] = True
                rows.append({"id": e["id"], "team": tm, "k": e["k"], "stolen": e.get("stolen"), "blk_by": e.get("blk"),
                             "player": e.get("player") or "TEAM", "ast": e.get("ast"), "five": five})
        # the play-by-play: the same kinds, in order; assists hang on the shot just before
        prow = []
        for p in pb["plays"]:
            if p[0] != hi:
                continue
            k = pbp_kind(p[4])
            if p[4] == "Assist by" and prow:
                prow[-1]["ast_by"] = name_of(p[3])
                continue
            if k == "stl":                  # the steal rides on its turnover (the tracker logs one play for both)
                for q in reversed(prow[-2:]):
                    if q["k"] == "to":
                        q["stl_by"] = name_of(p[3])
                continue
            if k:
                prow.append({"team": "M" if p[2] == moor_side else "O", "k": k, "player": name_of(p[3]),
                             "clock": p[1], "score": f"{p[5]}-{p[6]}"})
        a = [f"{r['team']}{r['k']}" for r in rows]
        b = [f"{r['team']}{r['k']}" for r in prow]
        sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
        last_clock = "20:00"
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op == "equal":
                for i, j in zip(range(i1, i2), range(j1, j2)):
                    r, p = rows[i], prow[j]
                    last_clock = p["clock"]
                    r.update(pbp_player=p["player"], clock=p["clock"], score=p["score"], ast_by=p.get("ast_by"), stl_by=p.get("stl_by"))
                    if fx.get(r["id"], {}).get("clock"):     # the film's clock wins
                        r["clock"] = fx[r["id"]]["clock"]
                    who = fx.get(r["id"], {}).get("player") or p["player"]
                    tp = r["player"]
                    if tp.startswith("o:"):
                        tp = next((o["name"] for o in g.get("oppRoster", []) if o["num"] == tp[2:]), tp)
                    if (tp != "TEAM" and p["player"] != "TEAM" and not same_person(tp, p["player"])
                            and r["id"] not in fx):
                        check.append(f"{per} {p['clock']} ({p['score']}): tracker has {tp}, play-by-play "
                                     f"{p['player']} ({r['k']}) [id {r['id']}]")
                    if r["team"] == "M" and who != "TEAM" and r["five"] and not any(same_person(who, x) for x in r["five"]):
                        check.append(f"{per} {p['clock']} ({p['score']}): play-by-play credits {who} "
                                     f"({r['k']}), not in the tracker's five ({', '.join(r['five'])}) [id {r['id']}]")
                    out.append(r)
                continue
            if op == "replace":             # the same moment, logged differently: one line per pair
                for i, j in zip(range(i1, i2), range(j1, j2)):
                    r, p = rows[i], prow[j]
                    last_clock = p["clock"]
                    tn = lambda x: "Moorpark" if x == "M" else g["opp"]
                    out.append(r)
                    if r["k"] in REB and p["k"] in REB and i > i1 and rows[i - 1]["k"] in MISS:
                        check[-1] += f" (and its rebound: tracker {tn(r['team'])}, play-by-play {tn(p['team'])} {p['player']})"
                        continue
                    check.append(f"{per} {p['clock']} ({p['score']}): tracker {tn(r['team'])} {r['k']} ({r['player']}), "
                                 f"play-by-play {tn(p['team'])} {p['k']} ({p['player']}) [id {r['id']}]")
                n = min(i2 - i1, j2 - j1)
                i1, j1 = i1 + n, j1 + n
            for i in range(i1, i2):
                r = rows[i]
                if r["k"] in REB and i > i1 and rows[i - 1]["k"] in MISS:     # the missed shot's rebound: one line
                    check[-1] += " (and its rebound)"
                    out.append(r)
                    continue
                check.append(f"{per} ~{last_clock}: tracker has {'Moorpark' if r['team'] == 'M' else g['opp']} "
                             f"{r['k']} ({r['player']}) the play-by-play doesn't [id {r['id']}]")
                out.append(r)
            for j in range(j1, j2):
                p = prow[j]
                last_clock = p["clock"]
                ad = adds.get(f"{per} {p['clock']}")
                if ad:                      # film: the tracker missed it; taken from the play-by-play, the tracker's five
                    five_now = next((r_["five"] for r_ in reversed(rows[:i1]) if r_.get("five")), [])
                    out.append({"id": f"film:{per}:{p['clock']}:{j}", "team": p["team"], "k": p["k"], "player": p["player"],
                                "pbp_player": p["player"], "clock": p["clock"], "score": p["score"], "five": five_now,
                                "added": True, **({"blk_by": ad["blk"]} if ad.get("blk") and p["k"] in MISS else {})})
                    if ad.get("who", {}).get(p["k"]):     # film: who it was, when the play-by-play has someone else
                        out[-1]["player"] = out[-1]["pbp_player"] = ad["who"][p["k"]]
                    continue
                if p["k"] in REB and j > j1 and prow[j - 1]["k"] in MISS:
                    check[-1] += f" (and its rebound, {p['player']})"
                    continue
                check.append(f"{per} {p['clock']} ({p['score']}): play-by-play has "
                             f"{'Moorpark' if p['team'] == 'M' else g['opp']} {p['k']} ({p['player']}) the tracker doesn't")
        val = {"2m": 2, "3m": 3, "ftm": 1}
        pts[per] = (sum(val.get(r["k"], 0) for r in rows if r["team"] == "M"),
                    sum(val.get(r["k"], 0) for r in rows if r["team"] == "O"),
                    sum(val.get(r["k"], 0) for r in prow if r["team"] == "M"),
                    sum(val.get(r["k"], 0) for r in prow if r["team"] == "O"))
        tm, to_, pm, po = pts[per]
        if (tm, to_) != (pm, po):
            check.insert(0, f"{per} points: tracker Moorpark {tm} - {g['opp']} {to_}, play-by-play {pm} - {po}")
    matched = sum(1 for r in out if "clock" in r)
    check = [c for c in check if not any(c.startswith(a + " ") or c.startswith(a.replace(" ", " ~") + ":") or c.startswith(a + ":")
                                         for a in settled) and not any(f"[id {i}]" in c for i in fx)]
    return {"date": g["date"], "opp": g["opp"], "pbp": f.name, "plays": out, "matched": matched,
            "tracker_plays": len(out), "check": check}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("season")
    ap.add_argument("--game")
    a = ap.parse_args()
    data = json.loads(Path(a.season).read_text())
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "fixes").mkdir(exist_ok=True)
    md = ["# Tracker vs play-by-play: what to check on film", ""]
    for g in sorted(data["games"], key=lambda g: g["date"]):
        if a.game and g["date"] != a.game:
            continue
        stem = f"{g['date']}_{re.sub(r'[^a-z]+', '_', g['opp'].lower()).strip('_')}"
        ff = OUT / "fixes" / f"{stem}.json"
        fixes = json.loads(ff.read_text()) if ff.exists() else {}
        res = match_game(g, fixes)
        if not res:
            print(f"{g['date']} {g['opp']}: no play-by-play (scrimmage or not posted)")
            continue
        (OUT / f"{stem}.json").write_text(json.dumps(res, indent=1))
        pct = 100 * res["matched"] / max(1, res["tracker_plays"])
        print(f"{g['date']} {g['opp']}: {res['matched']} of {res['tracker_plays']} tracker plays matched ({pct:.0f}%), "
              f"{len(res['check'])} to check")
        md += [f"## {g['date']} vs {g['opp']}: {res['matched']}/{res['tracker_plays']} matched, {len(res['check'])} to check", ""]
        md += [f"- {c}" for c in res["check"]] + [""]
    (OUT / "CHECK.md").write_text("\n".join(md))


if __name__ == "__main__":
    main()
