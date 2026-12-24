"""Weekly data health check. Reads only files in the repo, never the state site. Prints a short list of what needs a hand:
  - Moorpark's next opponents (14 days) without a current scouting report on the tracker
  - games in the scrape ledger still missing a box score (NO_BOX / PARTIAL), newest first
  - schedules whose two copies (Teams Schedules / Schedule Screenshots) disagree on dates or opponents
  - rosters of South teams and Moorpark's opponents missing jersey numbers or heights
  - leftover .bak files
Usage, from the repo root: python3 tools/weekly/data_health.py [--season 2026-27]
"""
import argparse, glob, json, os
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NN = ROOT / "Neural Network - Codex Optimized"
ap = argparse.ArgumentParser()
ap.add_argument("--season", default="2026-27")
args = ap.parse_args()
S = args.season
yr = int(S[:4])
today = date.today()


def gdate(s):
    """'Feb 12' -> a date in the season (Aug-Dec in the first year, Jan-Jul in the second)."""
    try:
        d = datetime.strptime(f"{s.strip()} 2000", "%b %d %Y")     # 2000: a leap year, so Feb 29 parses
    except ValueError:
        return None
    return date(yr if d.month >= 8 else yr + 1, d.month, d.day)


def load(p):
    try:
        return json.load(open(p, encoding="utf-8"))
    except (OSError, ValueError):
        return None


out = []
# 1. reports for Moorpark's next opponents
mp = load(NN / f"{S} Teams Schedules/WSC North/Moorpark/schedule.json") or {"games": []}
idx = load(ROOT / "poss/reports/index.json") or {}
idx = idx.get("teams", idx) if isinstance(idx, dict) else {}
soon = [(gdate(g["date"]), g["opponent"]) for g in mp["games"] if not g.get("result")]
soon = [(d, o) for d, o in soon if d and today <= d <= today + timedelta(days=14)]
nore = [f"{d:%m/%d} {o}" for d, o in soon if o not in idx]
out.append(("Next 14 days without a tracker report", nore or ["none"]))

# 2. ledger
led = load(NN / f"scrape_state/{S}/ledger.json") or {}
miss = sorted(((k, v) for k, v in led.items() if v.get("status") in ("NO_BOX", "PARTIAL")), reverse=True)  # newest first
lines = [f"{k.split('|')[0][4:6]}/{k.split('|')[0][6:]} {k.split('|')[1]} vs {k.split('|')[2]}: {v['status']}"
         + (f" ({v['reason']})" if v.get("reason") else "") for k, v in miss]
out.append((f"Games missing a box score ({len(miss)})", lines[:15] + ([f"... {len(lines) - 15} older"] if len(lines) > 15 else []) or ["none"]))

# 3. the two schedule copies
diff = []
for p in glob.glob(str(NN / f"{S} Teams Schedules/*/*/schedule.json")):
    q = p.replace(f"{S} Teams Schedules", f"{S} Schedule Screenshots")
    a, b = load(p), load(q)
    if not a or not b:
        continue
    # a date in only one copy, or two named opponents on the same date that differ (a TBA / tournament placeholder in
    # the typed-in copy is normal: the opponent was filled in later)
    vague = lambda o: not o or o.upper() in ("TBA", "TBD") or any(w in o.lower() for w in ("tourn", "classic", "tourney"))
    da, db = {}, {}
    for g in a.get("games", []):
        da.setdefault(g["date"], set()).add(g["opponent"])
    for g in b.get("games", []):
        db.setdefault(g["date"], set()).add(g["opponent"])
    team, bad = Path(p).parent.name, []
    for d in sorted(set(da) | set(db), key=lambda d: gdate(d) or date.min):
        oa = {o for o in da.get(d, ()) if not vague(o)}
        ob = {o for o in db.get(d, ()) if not vague(o)}
        if d not in da or d not in db:
            bad.append(f"{d} only in {'Teams Schedules' if d in da else 'Screenshots'} ({', '.join(sorted(da.get(d) or db.get(d)))})")
        elif oa and ob and oa != ob:
            bad.append(f"{d}: {', '.join(sorted(oa))} vs {', '.join(sorted(ob))}")
    if bad:
        diff.append(f"{team}: " + "; ".join(bad[:4]))
out.append(("Schedules whose two copies disagree", diff or ["none"]))

# 4. rosters (the leaderboard's own conference -> region map)
import sys
sys.path.insert(0, str(NN))
os.chdir(NN)
try:
    from generate_leaderboard import CONF_REGION as SOUTH
except Exception:
    SOUTH = {}
opps = {g["opponent"] for g in mp["games"]}
gaps = []
for p in sorted(glob.glob(str(NN / f"{S} Rosters/*/*/roster.json"))):
    conf, team = Path(p).parts[-3], Path(p).parent.name
    if not (SOUTH.get(conf) == "South" or team in opps or team == "Moorpark"):
        continue
    r = load(p) or {}
    pl = r.get("players", [])
    no_num = sum(1 for x in pl if not str(x.get("number") or "").strip())
    no_ht = sum(1 for x in pl if not x.get("height_in"))
    if pl and (no_num or no_ht):
        gaps.append(f"{team}: {no_num} without a number, {no_ht} without a height (of {len(pl)})")
out.append(("Rosters with gaps (South and Moorpark's opponents)", gaps or ["none"]))

# 5. .bak files
baks = [os.path.relpath(p, ROOT) for p in glob.glob(str(ROOT / "**/*.bak*"), recursive=True)]
out.append((f"Leftover .bak files ({len(baks)})", baks[:10] or ["none"]))

print(f"# Data health {today:%m/%d/%Y} ({S})\n")
for title, lines in out:
    print(f"## {title}")
    for l in lines:
        print(f"- {l}")
    print()
