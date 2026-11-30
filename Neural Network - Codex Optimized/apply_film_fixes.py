"""The film calls (internal_data/tracker_pbp/fixes/) written back into the possession tracker's games, as a season file
the iPad imports (Games -> Import season): each fixed game replaces the iPad's copy (its editedAt is newer; the iPad
backs its own copy up first). Only games with fixes are in the file; rosters and settings are left alone.

    python apply_film_fixes.py internal_data/tracker/<season export>.json
        -> internal_data/tracker/film_fixes_<date>.json

A fix changes a play's player / kind (or marks a missed shot blocked); a film-added play (the tracker missed it) is
inserted after the play before it, with a new id. Opponent players go in as the tracker writes them (o:<number>, from the
game's opponent roster). Settled items ("tracker right") change nothing. The situation log is dropped so the tracker
rebuilds it from the fixed plays.
"""
import argparse
import json
import random
import re
import string
from datetime import datetime, timezone
from pathlib import Path

from match_tracker_pbp import OUT, match_game, same_person


def tracker_player(g, team, name):
    if not name or name == "TEAM" or team == "a":
        return name or "TEAM"
    for o in g.get("oppRoster", []):
        if same_person(o["name"], name):
            return "o:" + o["num"]
    return name


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("season")
    a = ap.parse_args()
    data = json.loads(Path(a.season).read_text())
    games = []
    for g in data["games"]:
        stem = f"{g['date']}_{re.sub(r'[^a-z]+', '_', g['opp'].lower()).strip('_')}"
        ff = OUT / "fixes" / f"{stem}.json"
        if not ff.exists():
            continue
        fixes = json.loads(ff.read_text())
        byid = {e.get("id"): e for e in g["ev"]}
        n = 0
        for x in fixes.get("fix", []):
            e = byid.get(x.get("id"))
            if not e or e["t"] != "play":
                continue
            if x.get("k"):
                if x["k"] == "2x" and e["k"] == "to" or e["k"] in ("stl", "offf") and x["k"] not in ("to", "stl", "offf"):
                    e.pop("held", None)
                e["k"] = x["k"]
                n += 1
            if x.get("player"):
                e["player"] = tracker_player(g, e["team"], x["player"])
                n += 1
            if x.get("blk"):
                e["blk"] = 1
                g["astBlk"] = True
                n += 1
        # film-added plays: after the tracker play just before them in the matched order
        res = match_game(g, fixes)
        prev = None
        for r in res["plays"] if res else []:
            if not r.get("added"):
                prev = r["id"]
                continue
            team = "a" if r["team"] == "M" else "b"
            new = {"t": "play", "team": team, "player": tracker_player(g, team, r["player"]), "k": r["k"],
                   "id": "film" + "".join(random.choices(string.ascii_lowercase + string.digits, k=8)),
                   "per": r["id"].split(":")[1]}
            if r.get("blk_by"):
                new["blk"] = 1
                g["astBlk"] = True
            i = next((j for j, e in enumerate(g["ev"]) if e.get("id") == prev), None)
            if i is None:
                continue
            g["ev"].insert(i + 1, new)
            prev = new["id"]
            n += 1
        if n:
            g["editedAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            g.pop("sitLog", None)
            games.append(g)
            print(f"{g['date']} {g['opp']}: {n} changes")
    out = {k: v for k, v in data.items() if k != "games"}
    out.update(games=games, data={}, exportedAt=datetime.now(timezone.utc).isoformat())
    dst = Path(a.season).parent / f"film_fixes_{datetime.now().strftime('%Y-%m-%d')}.json"
    dst.write_text(json.dumps(out))
    print(f"-> {dst} ({len(games)} game(s)); on the iPad: Games -> Import season")


if __name__ == "__main__":
    main()
