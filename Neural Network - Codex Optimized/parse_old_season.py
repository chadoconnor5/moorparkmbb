"""Turn an old season's saved team pages (scrape_old_season.py) into one season file, no site requests.

    python3 parse_old_season.py --season 2016-17     -> internal_data/old_seasons/<season>/season.json

Per team: its games (both sides' team stats; the opponent's free throw attempts from the opponent's own page for that
date, estimated at the season's FT% for a non-CCCAA opponent), its players' season lines with class (Freshman /
Sophomore), position and number (all games and conference games), and ratings from the game logs: possessions
(FGA - OREB + TO + .475 FTA, the two sides averaged), ORtg / DRtg / net per 100, and an opponent-adjusted net with SOS
(each team's net adjusted by its opponents' adjusted nets, iterated; CCCAA games only), and opponent-adjusted
ORtg / DRtg (each game against the opponent's adjusted defense / offense, iterated; adjusted net = their difference). Conferences: the 2017-18
alignment (OLD_CONF), a team that moved is listed by its 2017-18 conference until checked.
"""
import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

SLUG_NAME = {"eccomptoncenter": "Compton", "monterey": "Monterey Peninsula", "napa": "Napa Valley",
             "sanbernardino": "San Bernardino Valley", "sandiego": "San Diego City", "westhillscoalinga": "Coalinga"}
MONTHS = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
norm = lambda x: re.sub(r"[^a-z]", "", (x or "").lower())


def known_names():
    """Our team names (2017-18 / 2018-19 season files) and the 2017-18 conferences."""
    import sys
    sys.path.insert(0, ".")
    import hall_of_fame as h
    names, conf = set(), {}
    for s in ("1718", "1819"):
        for t in h._first(h._obj(Path(f"../season_data/season_{s}.js").read_text()), r"TEAM_DATA_\d+"):
            names.add(t["team"])
            if s == "1718":
                conf[t["team"]] = (t.get("conference"), t.get("region"))
    return names, conf


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def ma(x):       # "148-349" -> (148, 349)
    m = re.match(r"(\d+)-(\d+)", x or "")
    return (int(m[1]), int(m[2])) if m else (0, 0)


def find(tables, need, nth=0):
    hits = [t for t in tables if all(h in t["header"] for h in need) and t["rows"]]
    return hits[nth] if len(hits) > nth else None


def players(tables, nth):
    a = find(tables, ["gs", "min", "fg", "3pt", "ft", "pts"], nth)
    b = find(tables, ["gs", "off", "def", "reb", "ast", "to", "stl", "blk"], nth)
    c = find(tables, ["gs", "pf", "dq"], nth)
    if not a:
        return []
    out = {}
    for r in a["rows"]:
        last, _, first = r[1].partition(", ")
        nm = f"{first} {last}".strip()
        (fgm, fga), (tpm, tpa), (ftm, fta) = ma(r[7]), ma(r[9]), ma(r[11])
        out[r[1]] = {"name": nm, "num": r[0], "yr": r[2], "pos": r[3], "gp": int(num(r[4])), "gs": int(num(r[5])),
                     "min": int(num(r[6])), "fgm": fgm, "fga": fga, "tpm": tpm, "tpa": tpa, "ftm": ftm, "fta": fta,
                     "pts": int(num(r[13]))}
    for r in (b["rows"] if b else []):
        if r[1] in out:
            out[r[1]].update(oreb=int(num(r[6])), dreb=int(num(r[7])), reb=int(num(r[8])), ast=int(num(r[9])),
                             to=int(num(r[10])), stl=int(num(r[11])), blk=int(num(r[12])))
    for r in (c["rows"] if c else []):
        if r[1] in out:
            out[r[1]]["pf"] = int(num(r[6]))
    return list(out.values())


def date_of(md, season):
    m, d = md.split()
    y = int(season[:4]) + (0 if MONTHS[m] >= 7 else 1)
    return f"{MONTHS[m]}/{int(d)}/{y}"


def games(tables, season):
    hd = lambda *k: [t for t in tables if t["header"][:3] == ["Date", "Opponent", "Score"] and all(x in t["header"] for x in k)]
    shoot = hd("fg", "3pt", "pts")          # [team (with ft), opponent (no ft)]
    reb, misc, pf = hd("off", "def", "reb"), hd("to", "stl", "blk", "ast"), hd("pf")
    att = hd("Attend")
    if len(shoot) < 2 or len(reb) < 2 or len(misc) < 2:
        return []
    loc = {}
    for r in (att[0]["rows"] if att else []):
        o = r[1]
        loc[(r[0], re.sub(r"^(at |vs\. )", "", o))] = "A" if o.startswith("at ") else "N" if o.startswith("vs. ") else "H"
    out = []
    for i, r in enumerate(shoot[0]["rows"]):
        opp = re.sub(r"^(at |vs\. )", "", r[1])
        m = re.match(r"([WLT]),\s*(\d+)-(\d+)", r[2])
        if not m:
            continue
        w = m[1] == "W"
        hi, lo = int(m[2]), int(m[3])
        pf_, pa = (hi, lo) if w else (lo, hi)
        o = shoot[1]["rows"][i]
        (fgm, fga), (tpm, tpa), (ftm, fta) = ma(r[3]), ma(r[5]), ma(r[7])
        (ofgm, ofga), (otpm, otpa) = ma(o[3]), ma(o[5])
        t_, o_ = reb[0]["rows"][i], reb[1]["rows"][i]
        tm_, om_ = misc[0]["rows"][i], misc[1]["rows"][i]
        g = {"date": date_of(r[0], season), "opp": opp, "loc": loc.get((r[0], opp), "N"), "w": w, "pts": pf_, "opp_pts": pa,
             "t": {"fgm": fgm, "fga": fga, "tpm": tpm, "tpa": tpa, "ftm": ftm, "fta": fta, "oreb": int(num(t_[3])),
                   "dreb": int(num(t_[4])), "to": int(num(tm_[3])), "stl": int(num(tm_[4])), "blk": int(num(tm_[5])),
                   "ast": int(num(tm_[6])), "pf": int(num(pf[0]["rows"][i][3])) if len(pf) > 0 else 0},
             "o": {"fgm": ofgm, "fga": ofga, "tpm": otpm, "tpa": otpa, "ftm": max(0, pa - 2 * ofgm - otpm), "fta": None,
                   "oreb": int(num(o_[3])), "dreb": int(num(o_[4])), "to": int(num(om_[3])), "stl": int(num(om_[4])),
                   "blk": int(num(om_[5])), "ast": int(num(om_[6])), "pf": int(num(pf[1]["rows"][i][3])) if len(pf) > 1 else 0}}
        out.append(g)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", default="2016-17")
    a = ap.parse_args()
    d = Path("internal_data/old_seasons") / a.season
    names, conf17 = known_names()
    by_norm = {norm(n): n for n in names}
    slugs = sorted(set(re.findall(rf"/sports/mbkb/{re.escape(a.season)}/teams/([a-z0-9\-]+)", (d / "teams.html").read_text(encoding="utf-8"))))
    # every saved team page too (12/2/2026: 2016-17 West Valley was saved by --conf coast-south but isn't on teams.html)
    slugs = sorted(set(slugs) | {f.stem for f in d.glob("*.json") if f.stem not in ("teams", "season") and "_" not in f.stem and (d / f"{f.stem}.html").exists()})
    name_of = lambda s: SLUG_NAME.get(s) or by_norm.get(s) or s
    disp = {}                                # the site's display names -> ours (opponents in the game logs)
    T = {}
    for s in slugs:
        f = d / f"{s}.json"
        if not f.exists():
            continue
        tables = json.loads(f.read_text())["tables"]
        T[name_of(s)] = {"slug": s, "games": games(tables, a.season), "players": players(tables, 0), "conf_players": players(tables, 1)}
    def opp_name(o):
        n = norm(o)
        for s in slugs:
            if n == s or n == norm(name_of(s)):
                return name_of(s)
        return {"sandiego": "San Diego City", "sanbernardinovalley": "San Bernardino Valley", "compton": "Compton",
                "montereypeninsula": "Monterey Peninsula", "napavalley": "Napa Valley", "coalinga": "Coalinga",
                "westhills": "Coalinga"}.get(n, o)
    for tm, x in T.items():
        for g in x["games"]:
            g["opp"] = opp_name(g["opp"])
            g["ccc"] = g["opp"] in {name_of(s) for s in slugs}
    # the opponent's free throw attempts: from its own page, same date (else at the season's free throw %)
    ftp = sum(g["t"]["ftm"] for x in T.values() for g in x["games"]) / max(1, sum(g["t"]["fta"] for x in T.values() for g in x["games"]))
    for tm, x in T.items():
        for g in x["games"]:
            mate = next((h for h in T.get(g["opp"], {}).get("games", []) if h["date"] == g["date"] and h["opp"] == tm), None)
            g["o"]["fta"] = mate["t"]["fta"] if mate else round(g["o"]["ftm"] / ftp) if ftp else g["o"]["ftm"]
            g["o_fta_est"] = not mate
    # ratings
    poss = lambda s: s["fga"] - s["oreb"] + s["to"] + .475 * s["fta"]
    R = {}
    for tm, x in T.items():
        gs = [g for g in x["games"] if g["t"]["fga"]]
        if not gs:
            continue
        P = sum((poss(g["t"]) + poss(g["o"])) / 2 for g in gs)
        pf_, pa = sum(g["pts"] for g in gs), sum(g["opp_pts"] for g in gs)
        w = sum(g["w"] for g in x["games"])
        cw = cl = 0
        c17 = conf17.get(tm, (None, None))
        for g in x["games"]:
            if g["ccc"] and conf17.get(g["opp"], (None,))[0] == c17[0] and c17[0]:
                cw += g["w"]
                cl += not g["w"]
        R[tm] = {"team": tm, "conference": c17[0], "region": c17[1], "gp": len(x["games"]), "record": f"{w}-{len(x['games']) - w}",
                 "conf": f"{cw}-{cl}", "ortg": round(100 * pf_ / P, 1), "drtg": round(100 * pa / P, 1),
                 "net": round(100 * (pf_ - pa) / P, 1), "tempo": round(P / len(gs), 1)}
    # opponent-adjusted net (CCCAA games): adj = own margin per 100 in each game + opponent's adj, averaged; iterate
    adj = {t: r["net"] for t, r in R.items()}
    for _ in range(30):
        new = {}
        for tm, x in T.items():
            if tm not in R:
                continue
            v = [100 * (g["pts"] - g["opp_pts"]) / max(1, (poss(g["t"]) + poss(g["o"])) / 2) + adj.get(g["opp"], 0)
                 for g in x["games"] if g["ccc"] and g["opp"] in adj and g["t"]["fga"]]
            new[tm] = sum(v) / len(v) if v else R[tm]["net"]
        m = sum(new.values()) / len(new)
        adj = {t: v - m for t, v in new.items()}
    # opponent-adjusted ORtg / DRtg (CCCAA games): each game's points per 100 against the opponent's adjusted
    # defense (offense) relative to the league, iterated; net = their difference
    gl = [(tm, g, (poss(g["t"]) + poss(g["o"])) / 2) for tm, x in T.items() if tm in R for g in x["games"]
          if g["ccc"] and g["opp"] in R and g["t"]["fga"]]
    lg = sum(100 * g["pts"] / max(1, pp) for _, g, pp in gl) / max(1, len(gl))
    ao = {t: r["ortg"] for t, r in R.items()}
    ad = {t: r["drtg"] for t, r in R.items()}
    for _ in range(40):
        no, nd = defaultdict(list), defaultdict(list)
        for tm, g, pp in gl:
            no[tm].append(100 * g["pts"] / max(1, pp) - (ad[g["opp"]] - lg))
            nd[tm].append(100 * g["opp_pts"] / max(1, pp) - (ao[g["opp"]] - lg))
        ao = {t: sum(no[t]) / len(no[t]) if no[t] else R[t]["ortg"] for t in R}
        ad = {t: sum(nd[t]) / len(nd[t]) if nd[t] else R[t]["drtg"] for t in R}
        mo, md = sum(ao.values()) / len(ao), sum(ad.values()) / len(ad)
        ao = {t: v - mo + lg for t, v in ao.items()}
        ad = {t: v - md + lg for t, v in ad.items()}
    adj = {t: ao[t] - ad[t] for t in R}
    for tm, r in R.items():
        r["adj_ortg"], r["adj_drtg"] = round(ao[tm], 1), round(ad[tm], 1)
    for tm, r in R.items():
        opps = [adj[g["opp"]] for g in T[tm]["games"] if g["ccc"] and g["opp"] in adj]
        r["adj_net"] = round(adj[tm], 1)
        r["sos"] = round(sum(opps) / len(opps), 1) if opps else 0
    order = sorted(R.values(), key=lambda r: -r["adj_net"])
    for i, r in enumerate(order, 1):
        r["rank"] = i
    out = {"season": a.season, "teams_listed": len(slugs), "teams_parsed": len(T), "ratings": order, "teams": T}
    (d / "season.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(f"{len(T)} of {len(slugs)} teams parsed -> {d / 'season.json'}")
    for r in order[:15]:
        print(f"  {r['rank']:>2} {r['team']:24} {r['record']:>6} conf {r['conf']:>5}  net {r['net']:+5.1f}  adj {r['adj_net']:+5.1f}  sos {r['sos']:+5.1f}")


if __name__ == "__main__":
    main()
