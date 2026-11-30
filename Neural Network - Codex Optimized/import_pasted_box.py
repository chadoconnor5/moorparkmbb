"""A box score copied from the stats site's page (select all, copy, paste into a .txt file) -> the old-season box
score file scrape_old_boxes.py writes. For the games whose box score link served a blank page to the scraper (the site
files some games under a conference path, e.g. .../Conference/Western_State-East/boxscores/20161125_a119.xml).

    python import_pasted_box.py 20161125_a119 pasted.txt [--season 2016-17]
        -> internal_data/old_seasons/<season>/boxes/20161125_a119.json (and removes it from boxes/unreadable/)

The paste starts "Cuesta vs. Barstow November 25, 2016" (visitor vs. home), then each team's table: the team name,
the header row (Player MIN FGM-A ...), and per player a jersey line, a name line and a line of 13 numbers.
"""
import argparse
import json
import re
from pathlib import Path

COLS = ["MIN", "FGM-A", "3PM-A", "FTM-A", "OREB", "DREB", "REB", "AST", "STL", "BLK", "TO", "PF", "PTS"]
MONTHS = {m: i for i, m in enumerate(("January", "February", "March", "April", "May", "June", "July", "August",
                                      "September", "October", "November", "December"), 1)}


def parse(text):
    lines = [ln.strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    m = re.match(r"(.+?) (?:vs\.?|at) (.+?) (" + "|".join(MONTHS) + r") (\d+), (\d{4})", lines[0])
    if not m:
        raise SystemExit("first line should read 'Visitor vs. Home Month D, YYYY'")
    vis, home = m[1].strip(), m[2].strip()
    date = f"{MONTHS[m[3]]}/{int(m[4])}/{m[5]}"
    clean = lambda s: re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s).strip()
    teams, cur, role, i = {}, None, "starter", 0
    while i < len(lines):
        ln = clean(lines[i])
        if ln.startswith("Player") and "FGM-A" in ln:
            cur = clean(lines[i - 1])
            teams[cur] = []
            role = "starter"
        elif cur and ln.startswith("STARTERS"):
            role = "starter"
        elif cur and ln.startswith("RESERVES"):
            role = "reserve"
        elif cur and ln.startswith("TOTALS"):
            cur = None
        elif cur and re.fullmatch(r"\d{1,2}", ln) and i + 2 < len(lines):
            name, nums = clean(lines[i + 1]), lines[i + 2].split()
            if len(nums) == len(COLS):
                teams[cur].append({"name": f"#{int(ln):02d} {name}", "stats": dict(zip(COLS, nums)),
                                   "role": role, "is_starter": role == "starter"})
                i += 3
                continue
        i += 1
    score = {}
    for ln in lines:
        p = clean(ln).split("\t") if "\t" in ln else None
        if p and p[0] in (vis, home) and len(p) >= 3 and p[-1].isdigit():
            score[p[0]] = int(p[-1])
    for t in (vis, home):
        if t not in score and t in teams:
            score[t] = sum(int(r["stats"]["PTS"]) for r in teams[t])
    return {"visitor": vis, "home": home, "date": date, "score": score, "teams": teams, "source": "pasted"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("gid")
    ap.add_argument("file")
    ap.add_argument("--season", default="2016-17")
    a = ap.parse_args()
    box = parse(Path(a.file).read_text(encoding="utf-8"))
    n = {t: len(r) for t, r in box["teams"].items()}
    for t, rows in box["teams"].items():
        pts = sum(int(r["stats"]["PTS"]) for r in rows)
        if box["score"].get(t) != pts:
            raise SystemExit(f"{t}: players' points add up to {pts}, the score says {box['score'].get(t)} -- check the paste")
    d = Path("internal_data/old_seasons") / a.season / "boxes"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{a.gid}.json").write_text(json.dumps(box, indent=1), encoding="utf-8")
    bad = d / "unreadable" / f"{a.gid}.html"
    if bad.exists():
        bad.unlink()
    print(f"saved {a.gid}: {box['visitor']} {box['score'].get(box['visitor'])}, {box['home']} {box['score'].get(box['home'])} {n}")


if __name__ == "__main__":
    main()
