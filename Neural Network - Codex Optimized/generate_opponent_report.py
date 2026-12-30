"""
Opponent Scouting Report — the standard report for any CCCAA team.

The Ventura report (generate_ventura_scouting_report.py) is the template: the same pages, tables, player cards and
order, at the same level of detail, for every team. Every sentence is written from the team's own numbers by fixed
rules (nothing typed per team), so two reports always say the same kind of thing about the same kind of number.

    python3 generate_opponent_report.py "Irvine Valley"
    python3 generate_opponent_report.py --team "Ventura" --season 2025-26
    python3 generate_opponent_report.py --list

Two editions, picked by the data in the repo: PRE-SYNERGY (box scores and the leaderboard) until the team's Synergy export
is in internal_data (synergy_team_<team>_<season>.json, synergy_players_<team>_<season>.json), then SYNERGY, which adds
the Moorpark report's Synergy layer: the play-type page (offense / defense tables, key takeaways), and on each player card
the Synergy and bball-index archetypes, play-type mix, the left-hand driver flag, the shot-profile strip, the export's
written scouting notes and Synergy sentences in his profile.

Output: scouting_reports/<team>_scouting_report_<season>_<pre_synergy|synergy>.pdf. An existing report is never
overwritten: the next free name gets _v2, _v3... (the hand-built reports elsewhere in the repo are never touched).

The build refuses to write a report that falls short of the standard (check_report): every section present, a card
with a written profile for every rotation player, and no coaching-scheme or film language (lint_scouting_prose.py's
patterns; the Keys to Victory may tell Moorpark what to do, nothing else may).

Pages: 1 cover, identity and the advanced offense / defense tables · 2 statewide context and the four factors vs
Moorpark · 3+ player profiles (rotation, by minutes) · situational splits, quadrant records and losses · head-to-head,
strengths and vulnerabilities, keys to victory.
"""

import argparse, csv, glob, json, os, re, sys
from datetime import date, datetime
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import inch
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
    HRFlowable, PageBreak, KeepTogether
)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
OUT_DIR = os.path.join(HERE, 'scouting_reports')

# ─── Palette (the Ventura report's; the opponent's color replaces Ventura orange) ──────
BLUE      = colors.HexColor('#003087')
GOLD      = colors.HexColor('#C4922A')
DARK      = colors.HexColor('#1a1a2e')
MID       = colors.HexColor('#555577')
LGRAY     = colors.HexColor('#f2f3f7')
MGRAY     = colors.HexColor('#dde0ea')
GREEN_BG  = colors.HexColor('#d4edda')
RED_BG    = colors.HexColor('#f8d7da')
YELLOW_BG = colors.HexColor('#fff3cd')
GREEN_TXT = colors.HexColor('#1a5c30')
RED_TXT   = colors.HexColor('#7b1b1b')
TH_BG     = colors.HexColor('#1a3a6e')
ALT       = colors.HexColor('#e8ecf5')
WHITE     = colors.white
BLACK     = colors.black

def jload(p): return json.load(open(p))
def slug(t): return re.sub(r'[^a-z0-9]+', '_', t.lower()).strip('_')

# ─── Team colors: the game tracker's TEAM_COLORS (game/index.html), one place for every team's color ─────
def team_color(team):
    try:
        html = open(os.path.join(REPO, 'game', 'index.html'), encoding='utf-8').read()
        m = re.search(r'const TEAM_COLORS = (\{[^;]*\});', html)
        hexv = json.loads(m.group(1)).get(slug(team))
    except Exception:
        hexv = None
    return hexv or '#444466'

def mix(hexv, other, t):
    a = [int(hexv[i:i + 2], 16) for i in (1, 3, 5)]; b = [int(other[i:i + 2], 16) for i in (1, 3, 5)]
    return '#%02X%02X%02X' % tuple(round(x + (y - x) * t) for x, y in zip(a, b))

def luminance(hexv):
    r, g, b = [int(hexv[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b

# ─── Data ─────────────────────────────────────────────────────────────────────────────
def stats_root(season): return os.path.join(HERE, f'{season} Team Statistics')

def _jersey(n):
    """A jersey number as worn: some box scores pad single digits ("03"); 0 and 00 are their own numbers."""
    n = str(n).strip()
    return n if n in ('0', '00') else (n.lstrip('0') or '0')

def find_team_dir(team, season):
    root = stats_root(season)
    for conf in sorted(os.listdir(root)):
        d = os.path.join(root, conf, team)
        if os.path.isdir(d) and os.path.exists(os.path.join(d, 'advanced_analytics.json')):
            return conf, d
    return None, None

def list_teams(season):
    root = stats_root(season)
    for conf in sorted(os.listdir(root)):
        cp = os.path.join(root, conf)
        if not os.path.isdir(cp): continue
        teams = sorted(t for t in os.listdir(cp) if os.path.exists(os.path.join(cp, t, 'advanced_analytics.json')))
        if teams: print(f'\n{conf}:\n  ' + '\n  '.join(teams))

def _parse_height_in(h):
    h = (h or '').strip().replace('"', '').replace('Ht.: ', '')
    if h.isdigit(): return int(h)   # the position model's CSV keeps inches
    if "'" in h:
        ft, _, inc = h.partition("'")
        try: return int(ft.strip()) * 12 + (int(inc.strip()) if inc.strip().isdigit() else 0)
        except ValueError: return 0
    return 0

def _fmt_height(inches):
    return f"{inches // 12}'{inches % 12}\"" if inches > 0 else ''

POS_FULL = {'PG': 'Point Guard', 's-PG': 'Scoring PG', 'CG': 'Combo Guard', 'WG': 'Wing Guard', 'WF': 'Wing Forward',
            'S-PF': 'Stretch PF', 'PF/C': 'PF / Center', 'C': 'Center'}

def kenpom_player_role(usage_pct, mpg):
    if mpg / 40.0 * 100 < 10.0: return 'Benchwarmer', '#777777'
    if usage_pct >= 28.0: return 'Go-to Guy', '#ffd700'
    if usage_pct >= 24.0: return 'Major Contributor', '#34a853'
    if usage_pct >= 20.0: return 'Significant Contributor', '#ff9900'
    if usage_pct >= 16.0: return 'Role Player', '#4a86e8'
    if usage_pct >= 12.0: return 'Limited Role Player', '#ff00ff'
    return 'Nearly Invisible', '#d9d9d9'

# Rotation: the players who matter in a game, the Ventura report's "all meaningful rotation players": 10+ minutes a game
# in at least 40% of the team's games. A player who hasn't played in any of the team's last GONE_GAMES games is listed under
# the rotation, not profiled (the Ventura report dropped Christian Aukuso, who had left, by hand; this finds him).
# internal_data/scouting_exclusions.json ({team: [names]}) drops anyone else by hand.
ROT_MPG, ROT_GP_SHARE, GONE_GAMES = 10.0, 0.40, 6

# Tier words for a state rank (out of N teams / players): the Ventura report's tiers, one wording everywhere.
def tier_of(rank, n):
    pct = rank / max(n, 1) * 100
    return ('Elite' if pct <= 15 else 'Above Avg' if pct <= 35 else 'Average' if pct <= 65 else
            'Below Avg' if pct <= 85 else 'Poor')
TIER_WORD = {'Elite': 'elite', 'Above Avg': 'above average', 'Average': 'near average', 'Below Avg': 'below average',
             'Poor': 'well below average'}
def tw(rank, n): return TIER_WORD[tier_of(rank, n)]

class Ctx:
    """Everything one report reads, computed once."""

def load(team, season):
    c = Ctx(); c.team, c.season = team, season
    # the season still being played (the current season, before April): the report says "so far", not "finished"
    from ccc_config import DEFAULT_SEASON
    c.ongoing = season == DEFAULT_SEASON and date.today() < date(int(season[:4]) + 1, 4, 1)
    c.conf, d = find_team_dir(team, season)
    if not d: sys.exit(f'No {season} stats folder for "{team}" (try --list).')
    _, md = find_team_dir('Moorpark', season)
    c.team_sum, c.adv_json, c.plyr_stats = jload(f'{d}/team_summary.json'), jload(f'{d}/advanced_analytics.json'), jload(f'{d}/player_stats.json')
    c.mp_adv, c.mp_sum = jload(f'{md}/advanced_analytics.json'), jload(f'{md}/team_summary.json')
    # this season's WAB (calculate_wab.py writes wab_results.json for 2025-26, wab_results_<season>.json otherwise)
    wab_path = os.path.join(HERE, 'wab_results.json' if season == '2025-26' else f'wab_results_{season.replace("-", "_")}.json')
    c.wab_data = jload(wab_path) if os.path.exists(wab_path) else []
    c.avgs, c.opp_avgs, c.ta = c.team_sum['averages'], c.team_sum['opponent_averages'], c.adv_json['team']
    # Points from the final scores (a game whose box score only one team posted still has its score; that team's
    # averages can be empty): the same as the leaderboard
    try:
        _sc = [tuple(g['court_score']) if g.get('court_score') else (g.get('team_score') or 0, g.get('opponent_score') or 0)   # a forfeit: court points
               for g in json.load(open(os.path.join(d, 'game_log.json'))).get('games', [])]
    except (OSError, ValueError):
        _sc = []
    _sc = [x for x in _sc if x[0] > 0 and x[1] > 0]
    if _sc:
        c.avgs = dict(c.avgs or {}, PTS=round(sum(a for a, _ in _sc) / len(_sc), 1))
        c.opp_avgs = dict(c.opp_avgs or {}, PTS=round(sum(b for _, b in _sc) / len(_sc), 1))
    c.game_log = c.ta.get('game_ratings', [])
    c.wab_map = {t['team']: t for t in c.wab_data}
    rec = c.team_sum.get('record', {})
    pick = lambda k: next((v for kk, v in rec.items() if kk.startswith(k)), None)
    c.rec_all = pick('Overall') or f"{sum(g['result'] == 'W' for g in c.game_log)}-{sum(g['result'] == 'L' for g in c.game_log)}"
    c.rec_conf = pick('Conference') or '—'
    c.n_games = len(c.game_log)

    ex_path = os.path.join(HERE, 'internal_data', 'scouting_exclusions.json')
    excluded = set(jload(ex_path).get(team, [])) if os.path.exists(ex_path) else set()
    c.players_raw = [p for p in c.plyr_stats['players'] if p['name'] not in excluded]
    c.plyr_adv = {p['name']: p for p in c.adv_json.get('players', []) if p['name'] not in excluded}
    team_g = max([c.n_games] + [p['averages'].get('games', 0) for p in c.players_raw])
    # Last game played, from the per-game logs ("#23 Christian Aukuso": also his jersey number).
    md = lambda d: tuple(int(x) for x in (d.split('/')[2], d.split('/')[0], d.split('/')[1]))
    c.num, last_g, logs_ok = {}, {}, False
    pgr = os.path.join(d, 'player_game_ratings.json')
    if os.path.exists(pgr):
        pj = jload(pgr)
        logs_ok = (pj.get('games_rated') or 0) >= 0.8 * max(c.n_games, 1)   # the logs skip games without minutes
        for k, v in pj.get('game_logs', {}).items():
            m = re.match(r'#(\S+)\s+(.*)', k); nm = m.group(2) if m else k
            if m: c.num[nm] = _jersey(m.group(1))
            if v: last_g[nm] = max(md(x['date']) for x in v)
    c.num_logs = set(c.num)
    # Jersey numbers also from the team's box scores ("#12 Dev Hamilton", some pages "F 31 Brandon Woodards"), for any
    # player the per-game logs don't number (2026-27 has no logs yet); the latest game's number wins
    names = {p['name'] for p in c.players_raw}
    for f in sorted(glob.glob(os.path.join(d.replace(' Team Statistics', ' Teams Schedules'), '*', '*.json'))):
        try:
            sides = (jload(f).get('teams') or {}).values()
        except Exception:
            continue
        for rows in sides:
            for r in rows or []:
                m = re.match(r'^(?:[A-Za-z]{1,2}\s+)?#?(\d+)\s+(.*)$', (r.get('name') or '').strip())
                if m and m.group(2).strip() in names and m.group(2).strip() not in c.num_logs:
                    c.num[m.group(2).strip()] = _jersey(m.group(1))
    try:   # the typed-in roster's number wins (box scores pad some: "#00" for a player who wears 0)
        import season_rosters
        for r in season_rosters.load(c.season).get(c.team, []):
            if r['name'] in names: c.num[r['name']] = r['num']
    except Exception:
        pass
    if '00' in c.num.values() and '0' not in c.num.values():   # 00 only when another player wears 0
        c.num = {k: ('0' if v == '00' else v) for k, v in c.num.items()}
    dates = sorted(md(g['date']) for g in c.game_log)
    cut = dates[-GONE_GAMES] if logs_ok and len(dates) >= GONE_GAMES else None
    # Minutes are reliable when the box scores add up to most of a game's 200 player-minutes; on teams whose stat crews don't
    # keep minutes, the rotation is the players who score or rebound (4+ PPG or 3+ RPG, the tracker's low-info rule) and
    # nothing is shown per minute.
    c.min_ok = sum(p['totals'].get('MIN', 0) for p in c.players_raw) >= 0.75 * 200 * max(c.n_games, 1)
    plays = (lambda p: p['averages'].get('MIN', 0) >= ROT_MPG) if c.min_ok else (lambda p: p['averages'].get('PTS', 0) >= 4 or p['averages'].get('REB', 0) >= 3)
    regular = [p for p in c.players_raw if plays(p) and p['averages'].get('games', 0) >= ROT_GP_SHARE * team_g]
    c.gone = [p for p in regular if cut and p['name'] in last_g and last_g[p['name']] < cut]
    c.last_date = {p['name']: '%d/%d/%d' % (last_g[p['name']][1], last_g[p['name']][2], last_g[p['name']][0]) for p in c.gone}
    # Profiles run by share of the TEAM's possessions: %Poss (usage while on the floor) x share of the minutes, so a
    # high-usage bench player doesn't rank over the starters the offense runs through (by points where minutes, and so
    # usage, aren't kept).
    use = lambda p: (c.plyr_adv.get(p['name'], {}).get('usage_pct') or 0) * p['averages'].get('MIN', 0) / 40 if c.min_ok else p['averages'].get('PTS', 0)
    c.rotation = sorted([p for p in regular if p not in c.gone], key=lambda p: -use(p))

    # Positions and heights (the leaderboard's position model and the roster scrape).
    c.pos, c.height = {}, {}
    pos_csv = os.path.join(HERE, 'internal_data', f'player_positions_{season.replace("-", "_")}.csv')
    if os.path.exists(pos_csv):
        for r in csv.DictReader(open(pos_csv)):
            if r['team'].strip() == team:
                c.pos[r['name'].strip()] = r['pos_class']
                if _parse_height_in(r.get('height', '')) > 60: c.height[r['name'].strip()] = _parse_height_in(r['height'])
    # Heights: the leaderboard's own loader (generate_leaderboard._load_player_heights: the roster scrape, its team-name
    # matching and height formats), the position model's CSV filling in a player it misses.
    hk = lambda n: re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9\s]', ' ', (n or '').lower())).strip()
    try:
        sys.path.insert(0, HERE); import generate_leaderboard as gl
        H = {k: _parse_height_in(v) for k, v in gl._load_player_heights().items()}; hk = gl._height_player_key
    except Exception:
        H = {}
    for p in c.players_raw:
        h = H.get((team, hk(p['name'])))
        if h: c.height[p['name']] = h
    c.all_team_h = {}
    for (tn, _), h in H.items():
        if h > 60: c.all_team_h.setdefault(tn, []).append(h)
    all_h = [h for hs in c.all_team_h.values() for h in hs]
    team_h = c.all_team_h.get(team, [])
    c.state_avg_h = sum(all_h) / len(all_h) if all_h else 0
    c.avg_h = sum(team_h) / len(team_h) if len(team_h) >= 5 else 0
    team_avgs_h = sorted([sum(hs) / len(hs) for hs in c.all_team_h.values() if len(hs) >= 5], reverse=True)
    c.h_rank = next((i + 1 for i, a in enumerate(team_avgs_h) if a <= c.avg_h), len(team_avgs_h)) if c.avg_h else 0
    c.h_n = len(team_avgs_h)

    dep_path = os.path.join(HERE, 'internal_data', f'position_dependence_{season.replace("-", "_")}.json')
    dep_all = jload(dep_path) if os.path.exists(dep_path) else []
    c.dep = next((r for r in dep_all if r['team'] == team), {})
    gdis = sorted([r['gdi'] for r in dep_all if 'gdi' in r], reverse=True)
    c.gdi = c.dep.get('gdi', 0)
    c.gdi_rank = next((i + 1 for i, v in enumerate(gdis) if v <= c.gdi), len(gdis)) if c.dep else 0
    c.gdi_n = len(gdis); c.gdi_avg = round(sum(gdis) / len(gdis), 1) if gdis else 0

    # Games, splits, quadrants (the Ventura report's rules).
    c.games = []
    for g in c.game_log:
        od = c.wab_map.get(g.get('canonical_opponent', g['opponent']))
        c.games.append({**g, 'net': g['ortg'] - g['drtg'], 'margin': g['team_score'] - g['opponent_score'],
                        'opp_net': od['net'] if od else None})
    c.half = (len(c.games) + 1) // 2
    wab_ranked = sorted(c.wab_data, key=lambda x: -x.get('net', 0)); N = len(wab_ranked) or 100
    c.net_ranks = {t['team']: i + 1 for i, t in enumerate(wab_ranked)}
    def quad(rank, loc):
        th = lambda m: m.get(loc, m['Neutral'])
        for q, m in (('Q1A', {'Home': 15, 'Neutral': 25, 'Away': 40}), ('Q1', {'Home': 30, 'Neutral': 50, 'Away': 75}),
                     ('Q2', {'Home': 75, 'Neutral': 100, 'Away': 135}), ('Q3', {'Home': 160, 'Neutral': 200, 'Away': 240})):
            if rank <= N * th(m) / 353: return q
        return 'Q4'
    c.quad_rec = {q: [0, 0] for q in ('Q1A', 'Q1', 'Q2', 'Q3', 'Q4')}; c.quad_games = {q: [] for q in c.quad_rec}
    for g in c.games:
        r = c.net_ranks.get(g.get('canonical_opponent', g['opponent']))
        if not r: continue
        q = quad(r, g.get('location', 'Neutral'))
        c.quad_rec[q][0 if g['result'] == 'W' else 1] += 1; c.quad_games[q].append(dict(g, opp_rank=r))

    # Statewide team pool (same derived metrics as the Ventura report).
    c.all_teams = []
    root = stats_root(season)
    for conf in os.listdir(root):
        cp = os.path.join(root, conf)
        if not os.path.isdir(cp): continue
        for tn in os.listdir(cp):
            ap, sp = os.path.join(cp, tn, 'advanced_analytics.json'), os.path.join(cp, tn, 'team_summary.json')
            if not (os.path.exists(ap) and os.path.exists(sp)): continue
            try: c.all_teams.append(team_metrics(tn, jload(ap)['team'], jload(sp)))
            except Exception: pass
    c.n = len(c.all_teams)
    c.me = team_metrics(team, c.ta, c.team_sum)
    c.mp = team_metrics('Moorpark', c.mp_adv['team'], c.mp_sum)

    # Head-to-head, from Moorpark's game log.
    c.h2h = [g for g in c.mp_adv['team'].get('game_ratings', []) if team in (g.get('canonical_opponent', ''), g.get('opponent', ''))]

    # Statewide player pools (Min% > 10%, and Min% >= 30% for the advanced ranks).
    c.all_players, c.adv_players = [], []
    lg_raw, rated = [0, 0, 0, 0], []   # league PTS, true shot attempts, 3PM, 3PA (every player); pool entries to rate after
    for conf in os.listdir(root):
        cp = os.path.join(root, conf)
        if not os.path.isdir(cp): continue
        for tn in os.listdir(cp):
            pp, ap = os.path.join(cp, tn, 'player_stats.json'), os.path.join(cp, tn, 'advanced_analytics.json')
            if not (os.path.exists(pp) and os.path.exists(ap)): continue
            try:
                aj = jload(ap); ps, am = jload(pp), {p['name']: p for p in aj.get('players', [])}
                # 10+ games, or early in the season 60%+ of the team's games so far (the pool fills from the first game)
                tg = max([q['averages'].get('games', 0) for q in ps['players']] or [0])
                need = min(10, max(1, round(0.6 * tg)))
                # Per-100 box rates need the team's pace and real minutes (the same test as c.min_ok)
                pace = (aj.get('team') or {}).get('possessions', 0) or 0
                if sum(q['totals'].get('MIN', 0) for q in ps['players']) < 0.75 * 200 * max(tg, 1): pace = 0
                for p in ps['players']:
                    avg, tot = p['averages'], p['totals']; mpg, gp = avg.get('MIN', 0), avg.get('games', 0)
                    for i, v in enumerate((tot.get('PTS', 0), tot.get('FGA', 0) + 0.44 * tot.get('FTA', 0), tot.get('3PM', 0), tot.get('3PA', 0))): lg_raw[i] += v
                    if gp < need: continue
                    a2 = am.get(p['name'], {}); twoa = tot.get('FGA', 0) - tot.get('3PA', 0); twom = tot.get('FGM', 0) - tot.get('3PM', 0)
                    twop = round(twom / twoa * 100, 1) if twoa > 0 else 0
                    if mpg >= 4:
                        c.all_players.append({'name': p['name'], 'team': tn, 'ppg': avg.get('PTS', 0), 'rpg': avg.get('REB', 0),
                            'apg': avg.get('AST', 0), 'spg': avg.get('STL', 0), 'bpg': avg.get('BLK', 0), 'ts_pct': a2.get('ts_pct', 0),
                            'tpp': avg.get('3P%', 0), 'tpa': avg.get('3PA', 0), 'ftp': avg.get('FT%', 0), 'fga': avg.get('FGA', 0),
                            'twop': twop, 'tov_pct': a2.get('tov_pct', 0), 'oreb_pct': a2.get('oreb_pct', 0)})
                        rated.append((c.all_players[-1], tot, pace))
                    if mpg >= 12:
                        c.adv_players.append({'name': p['name'], 'team': tn, **{k: a2.get(k, 0) for k in
                            ('ind_ortg', 'ind_drtg', 'ast_rate', 'tov_pct', 'oreb_pct', 'dreb_pct', 'stl_pct', 'blk_pct', 'usage_pct',
                             'ft_rate', 'efg_pct', 'ts_pct')}, 'twop': twop, 'tpp': avg.get('3P%', 0), 'ftp': avg.get('FT%', 0)})
                        rated.append((c.adv_players[-1], tot, pace))
            except Exception: pass
    c.box_lg = (lg_raw[0] / (2 * lg_raw[1]) if lg_raw[1] else None, 1.5 * lg_raw[2] / lg_raw[3] if lg_raw[3] else None)
    for q, tot, pace in rated: q.update(box_rates(tot, pace, c.box_lg))

    # The opponent's color (header bars, title, table heads, the head-to-head box).
    hexv = team_color(team)
    c.OPP = colors.HexColor(hexv); c.OPP_TXT = WHITE if luminance(hexv) < 0.6 else DARK
    c.OPP_TINT = colors.HexColor(mix(hexv, '#FFFFFF', 0.9)); c.OPP_DEEP = colors.HexColor(mix(hexv, '#000000', 0.45))
    ini = ''.join(w[0] for w in team.replace('.', '').split())
    load_synergy(c)
    load_labels(c, team, season)
    c.abbr = (ini + 'C' if len(ini) == 2 else ini if len(ini) > 2 else team[:3]).upper()[:4]   # IVC, SBC, VEN
    return c

def team_metrics(name, a, s):
    # .get throughout: a team with no games yet (Moorpark before its opener) has empty averages
    av, ov, tot, otot = s.get('averages') or {}, s.get('opponent_averages') or {}, s.get('totals', {}), s.get('opponent_totals', {})
    fga, poss, pf = max(av.get('FGA', 1), 1), max(a.get('possessions', 0.01), 0.01), max(tot.get('PF', 0.1), 0.1)
    stlt, blkt = tot.get('STL', 0), tot.get('BLK', 0)
    opp_poss = max((otot.get('FGA', 0) - otot.get('OREB', 0)) + otot.get('TO', 0) + 0.475 * otot.get('FTA', 0), 0.1)
    stl_pct, blk_pct = round(stlt / opp_poss * 100, 1), round(blkt / max(otot.get('FGA', 1), 1) * 100, 1)
    return {'team': name, 'net_rtg': a.get('net_rtg', 0), 'ortg': a.get('ortg', 0), 'drtg': a.get('drtg', 0),
            'efg_pct': a.get('efg_pct', 0), 'opp_efg_pct': a.get('opp_efg_pct', 0), 'tov_pct': a.get('tov_pct', 0),
            'opp_tov_pct': a.get('opp_tov_pct', 0), 'oreb_pct': a.get('oreb_pct', 0), 'dreb_pct': a.get('dreb_pct', 0),
            'ft_rate': a.get('ft_rate', 0), 'opp_ft_rate': a.get('opp_ft_rate', 0), 'ts_pct': a.get('ts_pct', 0),
            'opp_ts_pct': a.get('opp_ts_pct', 0), 'pace': a.get('possessions', 0), 'stl_pct': stl_pct, 'blk_pct': blk_pct,
            'hkm_pct': round(stl_pct + blk_pct, 1), 'stl_to': round(av.get('STL', 0) / max(ov.get('TO', 0.01), 0.01), 2),
            'pf_eff': round((stlt + blkt) / pf, 2), 'stl_pf': round(stlt / pf, 2), 'blk_pf': round(blkt / pf, 2),
            'ast_rate': a.get('ast_rate', 0), 'sos': a.get('sos', 0),
            'ast_ratio': round(100 * av.get('AST', 0) / max(av.get('FGA', 0) + 0.475 * av.get('FTA', 0) + av.get('AST', 0) + av.get('TO', 0), 1), 1),
            'ast_to': round(av.get('AST', 0) / max(av.get('TO', 0.01), 0.01), 2),
            'nst_pct': round(max(av.get('TO', 0) - ov.get('STL', 0), 0) / poss * 100, 1),
            # Team fouls a game from the box totals (the advanced file's fc_per_40 and the minutes totals are unusable on
            # false-minutes teams).
            'fc_per_40': av.get('PF', 0),
            # shooting percentages from the season totals (12/23/2026: the Advanced Offense table had none)
            'fg2_pct': round(100 * (tot.get('FGM', 0) - tot.get('3PM', 0)) / max(tot.get('FGA', 0) - tot.get('3PA', 0), 1), 1),
            'fg3_pct': round(100 * tot.get('3PM', 0) / max(tot.get('3PA', 0), 1), 1),
            'ft_pct': round(100 * tot.get('FTM', 0) / max(tot.get('FTA', 0), 1), 1),
            'opp_fg2_pct': round(100 * (otot.get('FGM', 0) - otot.get('3PM', 0)) / max(otot.get('FGA', 0) - otot.get('3PA', 0), 1), 1),
            'opp_fg3_pct': round(100 * otot.get('3PM', 0) / max(otot.get('3PA', 0), 1), 1),
            'opp_ft_pct': round(100 * otot.get('FTM', 0) / max(otot.get('FTA', 0), 1), 1),
            '3par': round(av.get('3PA', 0) / fga * 100, 1), 'ppg': av.get('PTS', 0), 'oppg': ov.get('PTS', 0),
            'stl': av.get('STL', 0), 'blk': av.get('BLK', 0), 'ast': av.get('AST', 0), 'tov': av.get('TO', 0)}

# ─── Ranks ────────────────────────────────────────────────────────────────────────────
HB = {'sos': True, 'net_rtg': True, 'ortg': True, 'drtg': False, 'efg_pct': True, 'opp_efg_pct': False, 'tov_pct': False,
      'opp_tov_pct': True, 'oreb_pct': True, 'dreb_pct': True, 'ft_rate': True, 'opp_ft_rate': False, 'ts_pct': True,
      'opp_ts_pct': False, 'pace': True, 'stl_pct': True, 'blk_pct': True, 'hkm_pct': True, 'stl_to': True, 'pf_eff': True,
      'stl_pf': True, 'blk_pf': True, 'ast_rate': True, 'ast_ratio': True, 'ast_to': True, 'nst_pct': False,
      'fc_per_40': False, '3par': True, 'fg2_pct': True, 'fg3_pct': True, 'ft_pct': True,
      'opp_fg2_pct': False, 'opp_fg3_pct': False, 'opp_ft_pct': False, 'ppg': True, 'oppg': False, 'stl': True, 'blk': True, 'ast': True}

ZERO_REAL = {"net_rtg"}     # 11/30: Santa Monica's net 0.0 was left out ("#3/98")

def state_rank(c, key, val=None, hb=None):
    val = c.me[key] if val is None else val; hb = HB[key] if hb is None else hb
    real = (lambda v: v is not None) if key in ZERO_REAL else (lambda v: v != 0)   # 0 = no data, except a net rating
    vals = sorted([t[key] for t in c.all_teams if real(t[key])], reverse=hb)
    rank = next((i + 1 for i, v in enumerate(vals) if (hb and v <= val) or (not hb and v >= val)), len(vals))
    nz = [t[key] for t in c.all_teams if real(t[key])]
    avg = sum(nz) / len(nz)
    return rank, len(vals), round(avg, 1), round(val - avg, 1)

def R(c, key): return state_rank(c, key)[0]
def AVG(c, key): return state_rank(c, key)[2]

# Box-score rate stats (Databallr's glossary; the same math as the leaderboard's boxRate):
#   rts       TS% minus the league's (points)            tsadd     points above a league-average shooter on the same
#   tp_rts    3-point TS (1.5 x 3P%) minus the league's            true shot attempts, per 100 possessions on the floor
#   tpr       3PA / FGA                                  shots100  true shot attempts (FGA + 0.44 FTA) per 100 possessions
#   stl100, blk100 per 100 possessions on the floor
# Possessions on the floor = the team's possessions a game x his minutes / 40; the per-100 ones need real minutes (pace 0
# otherwise). The league is every player in the season's data. The relative ones can be negative (SIGNED).
SIGNED = {'rts', 'tsadd', 'tp_rts'}
def box_rates(tot, pace, lg):
    fga, tpa, pts = tot.get('FGA', 0), tot.get('3PA', 0), tot.get('PTS', 0)
    tsa, on = fga + 0.44 * tot.get('FTA', 0), pace * tot.get('MIN', 0) / 40
    lts, ltp = lg
    r = {'rts': 100 * (pts / (2 * tsa) - lts) if tsa > 0 and lts else None,
         'tp_rts': 100 * (1.5 * tot.get('3PM', 0) / tpa - ltp) if tpa > 0 and ltp else None,
         'tpr': 100 * tpa / fga if fga > 0 else None}
    ok = on > 0
    r.update(tsadd=100 * (pts - lts * 2 * tsa) / on if ok and tsa > 0 and lts else None, shots100=100 * tsa / on if ok and tsa > 0 else None,
             stl100=100 * tot.get('STL', 0) / on if ok else None, blk100=100 * tot.get('BLK', 0) / on if ok else None)
    return r

def pool_rank(pool, key, val, hb=True, filt=None):
    p = [x for x in pool if x.get(key) is not None and (key in SIGNED or x[key] > 0) and (not filt or filt(x))]
    vals = sorted([x[key] for x in p], reverse=hb)
    return next((i + 1 for i, v in enumerate(vals) if (hb and v <= val) or (not hb and v >= val)), len(vals)), len(vals)

def get_top100(c, avg, adv_data, tot, mpg):
    findings, box = [], box_rates(tot, c.me['pace'] if c.min_ok else 0, c.box_lg)
    twoa = tot.get('FGA', 0) - tot.get('3PA', 0); twom = tot.get('FGM', 0) - tot.get('3PM', 0)
    twop = round(twom / twoa * 100, 1) if twoa > 0 else 0
    for key, val, label, unit, hb, pf in [
        ('ppg', avg.get('PTS', 0), 'PPG', '', True, None), ('rpg', avg.get('REB', 0), 'RPG', '', True, None),
        ('apg', avg.get('AST', 0), 'APG', '', True, None), ('spg', avg.get('STL', 0), 'SPG', '', True, None),
        ('bpg', avg.get('BLK', 0), 'BPG', '', True, None),
        ('tpp', avg.get('3P%', 0), '3P%', '%', True, lambda p: p.get('tpa', 0) >= 2),
        ('twop', twop, '2P%', '%', True, lambda p: p.get('fga', 0) >= 5),
        ('ftp', avg.get('FT%', 0), 'FT%', '%', True, lambda p: p.get('fga', 0) >= 2),
        ('tp_rts', (box.get('tp_rts') or 0) if avg.get('3PA', 0) >= 2 else 0, '3P rTS%', '', True, lambda p: p.get('tpa', 0) >= 2),
        ('tpr', (box.get('tpr') or 0) if avg.get('FGA', 0) >= 2 else 0, '3PR', '%', True, lambda p: p.get('fga', 0) >= 2)]:
        if val <= 0: continue
        r, n = pool_rank(c.all_players, key, val, hb, pf)
        if n and r <= 100: findings.append((label, val, unit, r, n))
    if mpg >= 12:
        for key, label, unit, hb in [('ind_ortg', 'Ind ORtg', '', True), ('ts_pct', 'TS%', '%', True), ('efg_pct', 'eFG%', '%', True),
                                     ('oreb_pct', 'OREB%', '%', True), ('dreb_pct', 'DREB%', '%', True), ('stl_pct', 'STL%', '%', True),
                                     ('blk_pct', 'BLK%', '%', True), ('ast_rate', 'AST Rate', '%', True), ('tov_pct', 'TOV%', '%', False)]:
            val = adv_data.get(key, 0)
            if val <= 0: continue
            r, n = pool_rank(c.adv_players, key, val, hb)
            if n and r <= 100: findings.append((label, val, unit, r, n))
        for key, label in (('rts', 'rTS%'), ('tsadd', 'TSAdd/100'), ('shots100', 'SHOTS/100'), ('stl100', 'STL/100'), ('blk100', 'BLK/100')):
            val = box.get(key) or 0
            if val <= 0: continue
            r, n = pool_rank(c.adv_players, key, val)
            if n and r <= 100: findings.append((label, val, '', r, n))
    return findings

# ─── Styles ───────────────────────────────────────────────────────────────────────────
SS = getSampleStyleSheet()
def S(size=10, bold=False, color=BLACK, align=TA_LEFT, italic=False, leading=None, space_after=2):
    fname = ('Helvetica-BoldOblique' if bold and italic else 'Helvetica-Bold' if bold else 'Helvetica-Oblique' if italic else 'Helvetica')
    return ParagraphStyle('_', parent=SS['Normal'], fontSize=size, fontName=fname, textColor=color, alignment=align,
                          leading=leading or size * 1.45, spaceAfter=space_after)
def HR(cl=GOLD, thick=1.5, before=4, after=8): return HRFlowable(width='100%', thickness=thick, color=cl, spaceBefore=before, spaceAfter=after)

# Every paragraph of prose goes through P() so check_report can read the whole report's text.
TEXT = []
def P(text, style, kind='prose'):
    TEXT.append((kind, re.sub(r'<[^>]+>', '', text)))
    return Paragraph(text, style)

SECTIONS = []
def section(title, subtitle=None):
    SECTIONS.append(title)
    items = [Spacer(1, 10), Paragraph(title.upper(), S(13, True, BLUE)), HR(GOLD, 2, 2, 6)]
    if subtitle: items.append(Paragraph(subtitle, S(9, False, MID, space_after=6)))
    return items

ARC_MIN_GAMES = 4   # the first-half / second-half split needs 2+ games a side

def splits_box(label, record_str, avg_net_val, extra=''):
    none = record_str == '0-0'   # no games in this split yet: "—", not a 0-0 record and a +0.0 net rating
    net_c = LGRAY if none else GREEN_BG if avg_net_val > 5 else (RED_BG if avg_net_val < -5 else YELLOW_BG)
    data = [[Paragraph(f'<b>{label}</b>', S(8, True, DARK)), Paragraph('\u2014' if none else record_str, S(11, True, BLUE, TA_CENTER)),
             Paragraph('\u2014' if none else f'{avg_net_val:+.1f} net rtg', S(9, False, MID, TA_CENTER)), Paragraph(extra, S(8, False, MID))]]
    t = Table(data, colWidths=[1.5 * inch, 1.2 * inch, 1.5 * inch, 2.8 * inch])
    t.setStyle(TableStyle([('BACKGROUND', (0, 0), (0, 0), LGRAY), ('BACKGROUND', (2, 0), (2, 0), net_c),
        ('BOX', (0, 0), (-1, -1), 0.5, BLUE), ('INNERGRID', (0, 0), (-1, -1), 0.3, MGRAY), ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ('LEFTPADDING', (0, 0), (-1, -1), 6), ('RIGHTPADDING', (0, 0), (-1, -1), 6)]))
    return t

def tier_p(r, n=100):
    t = tier_of(r, n); txt = {'Poor': 'Concern'}.get(t, t)
    col = {'Elite': GREEN_TXT, 'Above Avg': colors.HexColor('#1a5c20'), 'Average': MID, 'Below Avg': colors.HexColor('#7b3b00'), 'Poor': RED_TXT}[t]
    return Paragraph(f'<b>{txt}</b>', S(8, True, col))

def avg_net(lst): return sum(g['net'] for g in lst) / len(lst) if lst else 0
def rec(lst): w = sum(1 for g in lst if g['result'] == 'W'); return f'{w}-{len(lst) - w}'
def rec_or_dash(lst): return rec(lst) if lst else '\u2014'
def sg(v, d=1): return f'{v:+.{d}f}'
def last(n): return n.split()[-1]

# ─── Rotation helpers for the prose ───────────────────────────────────────────────────
def rot_by(c, f, rev=True): return sorted(c.rotation, key=f, reverse=rev)
def A(p): return p['averages']
def mins(c, p, pre=' in '): return f'{pre}{A(p).get("MIN", 0):.1f} MPG' if c.min_ok else ''
BOX_ONLY = ('efg_pct', 'ts_pct', 'ft_rate', 'ind_ortg_est')   # the advanced numbers that don't need minutes (ORtg from
# estimated minutes: update_advanced_analytics; within ~0.1 of the real one where minutes exist)
def ADV(c, p):
    a = c.plyr_adv.get(p['name'], {})
    return a if c.min_ok else {k: a[k] for k in BOX_ONLY if k in a}

# ═══════════════════════════════════════════════════════════════════════════════════════
# PAGE 1 — COVER + WHO ARE THEY + ADVANCED OFFENSE / DEFENSE
# ═══════════════════════════════════════════════════════════════════════════════════════
def page_cover(c):
    e, T, me = [], c.team, c.me
    season_d = c.season.replace('-', '–')
    for row, sz, bg, tc in [([T.upper()], 24, c.OPP, c.OPP_TXT),
                            ([f'{season_d}  ·  OPPONENT SCOUTING REPORT  ·  ' + ('SYNERGY EDITION' if c.syn_team else 'PRE-SYNERGY EDITION')
                              + '  ·  MOORPARK RAIDERS ANALYTICS'], 10, DARK, GOLD)]:
        t = Table([row], colWidths=[7.5 * inch])
        t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), bg), ('TEXTCOLOR', (0, 0), (-1, -1), tc), ('FONTNAME', (0, 0), (-1, -1), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), sz), ('ALIGN', (0, 0), (-1, -1), 'CENTER'), ('TOPPADDING', (0, 0), (-1, -1), 14), ('BOTTOMPADDING', (0, 0), (-1, -1), 14)]))
        e.append(t)
    e.append(Spacer(1, 12))
    net_r, ortg_r, drtg_r = R(c, 'net_rtg'), R(c, 'ortg'), R(c, 'drtg')
    def hcell(top, mid, bot, tc=BLUE):
        return [Paragraph(top, S(14, True, tc, TA_CENTER)), Paragraph(mid, S(7.5, False, MID, TA_CENTER)), Paragraph(bot, S(7, False, MID, TA_CENTER))]
    # Record, conference record, ORTg, DRTg, net rating, net rank (each rating with its state rank).
    strip = [hcell(c.rec_all, 'OVERALL', 'RECORD'), hcell(c.rec_conf, 'CONF. RECORD', c.conf),
             hcell(f'{c.ta["ortg"]:.1f}', 'OFF. RATING', f'#{ortg_r} of {c.n} CCCAA'),
             hcell(f'{c.ta["drtg"]:.1f}', 'DEF. RATING', f'#{drtg_r} of {c.n} CCCAA'),
             hcell(sg(c.ta['net_rtg']), 'NET RATING', 'Pts per 100 Poss', GREEN_TXT if c.ta['net_rtg'] >= 0 else RED_TXT),
             hcell(f'#{net_r}/{c.n}', 'NET RANK', 'Statewide')]
    t2 = Table([strip], colWidths=[1.25 * inch] * 6)
    t2.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), LGRAY), ('BACKGROUND', (4, 0), (4, 0), GREEN_BG if c.ta['net_rtg'] >= 0 else RED_BG),
        ('INNERGRID', (0, 0), (-1, -1), 0.5, MGRAY), ('BOX', (0, 0), (-1, -1), 1.5, c.OPP), ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('TOPPADDING', (0, 0), (-1, -1), 8), ('BOTTOMPADDING', (0, 0), (-1, -1), 8)]))
    e += [t2, Spacer(1, 14)]

    # Head-to-head alert box (always present: "no meetings" says so).
    w = sum(g['result'] == 'L' for g in c.h2h); l = len(c.h2h) - w
    if c.h2h:
        lines = '<br/>'.join(f"<b>{g['date']} — Moorpark {g['result']} {g['team_score']}–{g['opponent_score']} "
                             f"({'at ' + T if g['location'] == 'Away' else 'vs ' + T + (' (home)' if g['location'] == 'Home' else ' (neutral)')})</b>"
                             f"  |  Moorpark net: {sg(g['ortg'] - g['drtg'])}" for g in c.h2h)
        head = f'<b>HEAD-TO-HEAD THIS SEASON: {T} {w} – Moorpark {l}</b><br/>{lines}'
    else:
        head = f'<b>HEAD-TO-HEAD THIS SEASON:</b> Moorpark and {T} have not met in {c.season}.'
    hb = Table([[P(head, S(9, color=c.OPP_DEEP), 'data')]], colWidths=[7.5 * inch])
    hb.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), c.OPP_TINT), ('BOX', (0, 0), (-1, -1), 1.5, c.OPP),
        ('TOPPADDING', (0, 0), (-1, -1), 8), ('BOTTOMPADDING', (0, 0), (-1, -1), 8), ('LEFTPADDING', (0, 0), (-1, -1), 10)]))
    e += [hb, Spacer(1, 10)]

    e += section(f'Who Is {T}?', 'Team identity, style of play, and four-factors analysis.')
    o_t, d_t = tw(ortg_r, c.n), tw(drtg_r, c.n)
    if ortg_r <= 35 and drtg_r <= 35: ident = f'a two-way team — top 35 statewide at both ends'
    elif ortg_r <= 35 and ortg_r + 20 < drtg_r: ident = f'an offense-first team — they win by outscoring opponents, with a defense that is {d_t}'
    elif drtg_r <= 35 and drtg_r + 20 < ortg_r: ident = f'a defense-first team — they win by holding opponents down, with an offense that is {o_t}'
    elif ortg_r > 65 and drtg_r > 65: ident = 'a team in the bottom third of the state at both ends'
    else: ident = f'a balanced team — {o_t} on offense and {d_t} on defense'
    # SOS so far (the average net rating of the opponents played; higher = tougher): where the record came from
    sos_txt = ''
    if c.ta.get('sos'):
        sos_r, sos_n = state_rank(c, 'sos')[:2]
        pct = sos_r / max(sos_n, 1) * 100
        sos_w = 'one of the toughest' if pct <= 15 else 'a tougher-than-average' if pct <= 35 else 'an average' if pct <= 65 \
            else 'a softer-than-average' if pct <= 85 else 'one of the softest'
        sos_txt = (f' against {sos_w} schedule{"s" if sos_w.startswith("one") else ""}: <b>SOS #{sos_r}/{sos_n}</b> '
                   f'({sg(c.ta["sos"])}, the average net rating of the opponents they have played)')
    e.append(P(f'<b>Core Identity: {T} is {ident}.</b> {"They are " + c.rec_all + " so far" if c.ongoing else "They finished " + c.rec_all}, ranked <b>#{net_r}/{c.n} in Net Rating</b> '
               f'({sg(c.ta["net_rtg"])} pts per 100 possessions){sos_txt}. Offensive Rating: {c.ta["ortg"]:.1f} (#{ortg_r}/{c.n} statewide, state avg '
               f'{AVG(c, "ortg")}) — {o_t}. Defensive Rating: {c.ta["drtg"]:.1f} (#{drtg_r}/{c.n} statewide, state avg {AVG(c, "drtg")}) '
               f'— {d_t}. Point differential: {sg(c.avgs["PTS"] - c.opp_avgs["PTS"])} PPG ({c.avgs["PTS"]:.1f} scored, {c.opp_avgs["PTS"]:.1f} allowed).',
               S(9.5, space_after=8)))

    e.append(Paragraph('<b>Roster Profile — Size and Scoring Structure</b>', S(9.5, True, BLUE, space_after=3)))
    tall = sorted([(c.height[p['name']], p['name']) for p in c.rotation if c.height.get(p['name'])], reverse=True)[:2]
    if c.avg_h:
        e.append(P(f'<b>Roster height:</b> {T}’s average roster height is {_fmt_height(round(c.avg_h))} — ranked <b>#{c.h_rank} of '
                   f'{c.h_n} teams statewide</b> (state average {_fmt_height(round(c.state_avg_h))}).'
                   + (f' Tallest in the rotation: ' + ' and '.join(f'{_fmt_height(h)} {n}' for h, n in tall) + '.' if tall else ''), S(9.5, space_after=6)))
    else:
        e.append(P(f'<b>Roster height:</b> no roster heights were published for {T}' + (f'; tallest in the rotation by the position model: '
                   + ' and '.join(f'{_fmt_height(h)} {n}' for h, n in tall) if tall else '') + '.', S(9.5, space_after=6)))
    if c.dep:
        more = 'more guard-reliant' if c.gdi > c.gdi_avg else 'more big-dependent'
        e.append(P(f'<b>Guard Dependence Index (GDI): {c.gdi:.1f} — #{c.gdi_rank}/{c.gdi_n} statewide (state avg {c.gdi_avg:.1f}).</b> '
                   f'GDI measures how reliant a team is on guards for scoring and playmaking. {T}’s {c.gdi:.1f} is '
                   f'<b>{"above" if c.gdi > c.gdi_avg else "below"} the state average</b> of {c.gdi_avg:.1f}, meaning they are {more} than a '
                   f'typical CCCAA team. Scoring breaks down as: <b>guards {c.dep.get("guard_pts_pct", 0):.1f}%</b> · <b>wings '
                   f'{c.dep.get("wing_pts_pct", 0):.1f}%</b> · <b>bigs {c.dep.get("big_pts_pct", 0):.1f}%</b>. Guards generate '
                   f'{c.dep.get("guard_ast_pct", 0):.1f}% of assists.', S(9.5, space_after=8)))

    efg_r, ts_r, ftr_r, tov_r, oreb_r = R(c, 'efg_pct'), R(c, 'ts_pct'), R(c, 'ft_rate'), R(c, 'tov_pct'), R(c, 'oreb_pct')
    e.append(Paragraph(f'<b>Offensive Profile — {tier_of(ortg_r, c.n).replace("Avg", "Average")} Efficiency (ORTg #{ortg_r}/{c.n})</b>', S(9.5, True, BLUE, space_after=3)))
    top = rot_by(c, lambda p: A(p).get('PTS', 0))[:1]
    eng = ''
    if top:
        p = top[0]; pr, pn = pool_rank(c.all_players, 'ppg', A(p)['PTS'])
        eng = f' Their leading scorer is {p["name"]} ({A(p)["PTS"]:.1f} PPG, #{pr}/{pn} statewide, {A(p).get("FG%", 0):.1f} FG%).'
    e.append(P(f'<b>Shooting efficiency (eFG% {me["efg_pct"]:.1f}%, #{efg_r}/{c.n}; TS% {me["ts_pct"]:.1f}%, #{ts_r}/{c.n}):</b> '
               f'The state average is {AVG(c, "efg_pct")}% eFG% and {AVG(c, "ts_pct")}% TS%; {T}’s shooting is {tw(efg_r, c.n)} by eFG% and '
               f'{tw(ts_r, c.n)} by TS% ({sg(me["ts_pct"] - AVG(c, "ts_pct"))} vs avg).{eng}', S(9.5, space_after=6)))
    vol = [p for p in rot_by(c, lambda p: A(p).get('3PA', 0)) if A(p).get('3PA', 0) >= 3.0]
    tpar_r = R(c, '3par')
    e.append(P(f'<b>Three-point profile (3PAR {me["3par"]:.1f}%, #{tpar_r}/{c.n}; team 3P% {c.avgs.get("3P%", 0):.1f}%):</b> '
               f'{"High" if tpar_r <= 35 else "Low" if tpar_r > 65 else "Average"} three-point volume: {c.avgs.get("3PA", 0):.1f} attempts a game. '
               + (f'{len(vol)} rotation player{"s" if len(vol) != 1 else ""} average 3.0+ attempts a game: '
                  + ', '.join(f'{last(p["name"])} {A(p).get("3P%", 0):.1f}% ({A(p)["3PA"]:.1f} 3PA)' for p in vol) + '.'
                  if vol else 'No rotation player averages 3.0+ attempts a game.'), S(9.5, space_after=6)))
    fta_top = rot_by(c, lambda p: A(p).get('FTA', 0))[:2]
    e.append(P(f'<b>FT Rate ({me["ft_rate"]:.1f}, #{ftr_r}/{c.n}, avg {AVG(c, "ft_rate")}):</b> {tw(ftr_r, c.n).capitalize()} access to the foul line. '
               + ('Most free-throw attempts: ' + ', '.join(f'{last(p["name"])} {A(p)["FTA"]:.1f} FTA/g at {A(p).get("FT%", 0):.1f}%' for p in fta_top) + '.' if fta_top else ''),
               S(9.5, space_after=6)))
    to_top = rot_by(c, lambda p: A(p).get('TO', 0))[:1]
    e.append(P(f'<b>Ball security (TOV% {me["tov_pct"]:.1f}%, #{tov_r}/{c.n}, avg {AVG(c, "tov_pct")}%):</b> {tw(tov_r, c.n).capitalize()} possession care '
               f'statewide. NST% {me["nst_pct"]:.1f}% (#{R(c, "nst_pct")}/{c.n}) counts the turnovers opponents did not create with a steal. '
               f'AST/TO {me["ast_to"]:.2f} (#{R(c, "ast_to")}/{c.n}) and AST Ratio {me["ast_ratio"]:.1f} (#{R(c, "ast_ratio")}/{c.n}) place them '
               f'{tw(R(c, "ast_to"), c.n)} in ball-sharing statewide.'
               + (f' Most turnovers: {to_top[0]["name"]}, {A(to_top[0])["TO"]:.1f} a game.' if to_top else ''), S(9.5, space_after=6)))
    or_top = [p for p in rot_by(c, lambda p: A(p).get('OREB', 0))[:2] if A(p).get('OREB', 0) >= 1.0]
    e.append(P(f'<b>Offensive rebounding (OREB% {me["oreb_pct"]:.1f}%, #{oreb_r}/{c.n}, avg {AVG(c, "oreb_pct")}%):</b> {tw(oreb_r, c.n).capitalize()} '
               f'on the offensive glass.' + (' Most offensive rebounds: ' + ', '.join(f'{last(p["name"])} {A(p)["OREB"]:.1f} a game' for p in or_top) + '.' if or_top else ''),
               S(9.5, space_after=8)))

    oefg_r, ots_r, otov_r, dreb_r, fc_r = R(c, 'opp_efg_pct'), R(c, 'opp_ts_pct'), R(c, 'opp_tov_pct'), R(c, 'dreb_pct'), R(c, 'fc_per_40')
    e.append(Paragraph(f'<b>Defensive Profile — {tier_of(drtg_r, c.n).replace("Avg", "Average")} (DRTg #{drtg_r}/{c.n})</b>', S(9.5, True, BLUE, space_after=3)))
    e.append(P(f'<b>Shooting suppression (Opp eFG% {me["opp_efg_pct"]:.1f}%, #{oefg_r}/{c.n}; Opp TS% {me["opp_ts_pct"]:.1f}%, #{ots_r}/{c.n}):</b> '
               f'State average is {AVG(c, "opp_efg_pct")}% Opp eFG% and {AVG(c, "opp_ts_pct")}% Opp TS%; opponents shoot {tw(oefg_r, c.n)} against them '
               f'by this measure (rank 1 = lowest opponent eFG%).', S(9.5, space_after=6)))
    stl_top = rot_by(c, lambda p: A(p).get('STL', 0))[:1]
    e.append(P(f'<b>Turnover pressure (Opp TOV% {me["opp_tov_pct"]:.1f}%, #{otov_r}/{c.n}, avg {AVG(c, "opp_tov_pct")}%):</b> {tw(otov_r, c.n).capitalize()} '
               f'at generating opponent turnovers. STL% {me["stl_pct"]:.1f}% (#{R(c, "stl_pct")}/{c.n}), BLK% {me["blk_pct"]:.1f}% (#{R(c, "blk_pct")}/{c.n}), '
               f'HKM% {me["hkm_pct"]:.1f}% (#{R(c, "hkm_pct")}/{c.n}), STL/TOV {me["stl_to"]:.2f} (#{R(c, "stl_to")}/{c.n}).'
               + (f' Most steals: {stl_top[0]["name"]}, {A(stl_top[0])["STL"]:.1f} a game.' if stl_top else ''), S(9.5, space_after=6)))
    e.append(P(f'<b>Defensive rebounding ({me["dreb_pct"]:.1f}%, #{dreb_r}/{c.n}, avg {AVG(c, "dreb_pct")}%) and foul discipline (PF/G '
               f'{me["fc_per_40"]:.1f}, #{fc_r}/{c.n}):</b> {tw(dreb_r, c.n).capitalize()} on the defensive glass. Foul rate is {tw(fc_r, c.n)} '
               f'(rank 1 = fewest fouls). PF Eff {me["pf_eff"]:.2f} (#{R(c, "pf_eff")}/{c.n}) — steals plus blocks per foul.', S(9.5, space_after=8)))

    pace_r = R(c, 'pace')
    e.append(Paragraph('<b>Pace and Style</b>', S(9.5, True, BLUE, space_after=3)))
    e.append(P(f'{T} plays at {"above-average" if pace_r <= 35 else "below-average" if pace_r > 65 else "near-average"} pace: '
               f'{c.ta["possessions"]:.1f} possessions per game (#{pace_r}/{c.n}, state avg {AVG(c, "pace")}). PPG: {c.avgs["PTS"]:.1f} '
               f'(#{R(c, "ppg")}/{c.n} statewide). Opp PPG allowed: {c.opp_avgs["PTS"]:.1f} (#{R(c, "oppg")}/{c.n}). Three-point attempts make up '
               f'{me["3par"]:.1f}% of their shots (#{tpar_r}/{c.n}).', S(9.5, space_after=8)))

    early, late = c.games[:c.half], c.games[c.half:]
    ea, la = avg_net(early), avg_net(late)
    arc = 'improved' if la - ea > 3 else 'declined' if ea - la > 3 else 'held steady'
    e.append(Paragraph('<b>Season Arc</b>', S(9.5, True, BLUE, space_after=3)))
    halves = (f'{T} {arc} as the season progressed. First half (games 1–{len(early)}): {rec(early)}, avg net rating {sg(ea)}. Second half '
              f'(games {len(early) + 1}–{len(c.games)}): {rec(late)}, avg net rating {sg(la)}. ') if len(c.games) >= ARC_MIN_GAMES else \
             f'First half / second half: \u2014 ({len(c.games)} game{"s" if len(c.games) != 1 else ""} so far). '
    e.append(P(halves + f'Conference: {rec_or_dash([g for g in c.games if g.get("is_conference")])}; '
               f'non-conference: {rec_or_dash([g for g in c.games if not g.get("is_conference")])}.', S(9.5, space_after=8)))

    e.append(Paragraph('<b>Moorpark-Specific Context</b>', S(9.5, True, BLUE, space_after=3)))
    if c.h2h:
        parts = [f'{g["date"]} ({g["location"]}, {g["result"]} {g["team_score"]}–{g["opponent_score"]}): Moorpark ORTg {g["ortg"]:.1f}, DRTg {g["drtg"]:.1f}' for g in c.h2h]
        above = sum(g['ortg'] > c.ta['drtg'] for g in c.h2h)
        e.append(P(f'Moorpark is {l}–{w} against {T} this season. ' + '; '.join(parts) + f'. Moorpark scored above {T}’s season DRTg '
                   f'({c.ta["drtg"]:.1f}) in {above} of {len(c.h2h)} meeting{"s" if len(c.h2h) != 1 else ""}.', S(9.5, space_after=8)))
    else:
        e.append(P(f'Moorpark and {T} have not met this season. Moorpark: ORTg {c.mp["ortg"]:.1f} (#{state_rank(c, "ortg", c.mp["ortg"])[0]}/{c.n}), '
                   f'DRTg {c.mp["drtg"]:.1f} (#{state_rank(c, "drtg", c.mp["drtg"])[0]}/{c.n}); {T}: ORTg {c.ta["ortg"]:.1f} (#{ortg_r}/{c.n}), '
                   f'DRTg {c.ta["drtg"]:.1f} (#{drtg_r}/{c.n}).', S(9.5, space_after=8)))

    def _tier_badge(rank, n):
        t = tier_of(rank, n)
        col = {'Elite': GREEN_TXT, 'Above Avg': colors.HexColor('#1a5c20'), 'Average': MID, 'Below Avg': colors.HexColor('#7b3b00'), 'Poor': RED_TXT}[t]
        return Paragraph(f'<b>{t}</b>', S(7.5, t != 'Average', col, TA_CENTER))
    def _adv_row(label, key, unit):
        r = R(c, key)
        return [Paragraph(label, S(7.5, False, DARK)), Paragraph(f'{me[key]:.1f}{unit}', S(8.5, True, BLUE, TA_CENTER)),
                Paragraph(f'#{r}/{c.n}', S(7.5, False, MID, TA_CENTER)), _tier_badge(r, c.n)]
    hdr = lambda t: [Paragraph(f'<b>{t}</b>', S(8, True, c.OPP_TXT, TA_CENTER))] + [Paragraph(f'<b>{x}</b>', S(7, True, c.OPP_TXT, TA_CENTER)) for x in ('VALUE', 'RANK', 'TIER')]
    off = [hdr('ADV OFFENSE')] + [_adv_row(*x) for x in [('ORtg', 'ortg', ''), ('eFG%', 'efg_pct', '%'), ('TS%', 'ts_pct', '%'),
        ('2P%', 'fg2_pct', '%'), ('3P%', 'fg3_pct', '%'), ('FT%', 'ft_pct', '%'), ('OREB%', 'oreb_pct', '%'),
        ('FT Rate', 'ft_rate', ''), ('3PAR', '3par', '%'), ('AST Rate', 'ast_rate', '%'), ('AST Ratio', 'ast_ratio', ''), ('AST/TO', 'ast_to', ''),
        ('TOV%', 'tov_pct', '%'), ('NST%', 'nst_pct', '%'), ('Tempo', 'pace', '')]]
    dfn = [hdr('ADV DEFENSE')] + [_adv_row(*x) for x in [('DRtg', 'drtg', ''), ('Opp eFG%', 'opp_efg_pct', '%'), ('Opp TS%', 'opp_ts_pct', '%'),
        ('Opp 2P%', 'opp_fg2_pct', '%'), ('Opp 3P%', 'opp_fg3_pct', '%'), ('DREB%', 'dreb_pct', '%'), ('Opp FT Rate', 'opp_ft_rate', ''), ('Opp TOV%', 'opp_tov_pct', '%'), ('STL%', 'stl_pct', '%'), ('BLK%', 'blk_pct', '%'),
        ('HKM%', 'hkm_pct', '%'), ('STL/TOV', 'stl_to', ''), ('PF Eff', 'pf_eff', ''), ('STL/PF', 'stl_pf', ''), ('BLK/PF', 'blk_pf', ''), ('PF/G', 'fc_per_40', '')]]
    def _mk(rows):
        t = Table(rows, colWidths=[1.5 * inch, 0.62 * inch, 0.62 * inch, 0.71 * inch])
        st = [('BACKGROUND', (0, 0), (-1, 0), c.OPP), ('INNERGRID', (0, 0), (-1, -1), 0.3, MGRAY), ('BOX', (0, 0), (-1, -1), 0.7, c.OPP),
              ('ALIGN', (0, 0), (-1, -1), 'CENTER'), ('ALIGN', (0, 1), (0, -1), 'LEFT'), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
              ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4), ('LEFTPADDING', (0, 0), (0, -1), 5)]
        st += [('BACKGROUND', (0, i), (-1, i), LGRAY if i % 2 == 1 else WHITE) for i in range(1, len(rows))]
        t.setStyle(TableStyle(st)); return t
    wr = Table([[_mk(off), '', _mk(dfn)]], colWidths=[3.45 * inch, 0.1 * inch, 3.45 * inch])
    wr.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0)]))
    SECTIONS.append('Advanced Offense / Defense tables')
    e += [wr, Spacer(1, 6), PageBreak()]
    return e

# ═══════════════════════════════════════════════════════════════════════════════════════
# TEAM PROFILE (EvanMiya's team page, scaled down: the leaderboard's Misc -> Rate rows)
# ═══════════════════════════════════════════════════════════════════════════════════════
PROFILE_BPR_POSS = 40   # top players by BPR: possessions on the floor in play-by-play games to be listed
PROFILE_BADGES = {'volatile': 'Volatile', 'consistent': 'Consistent', 'hot': 'Hot Streak', 'cold': 'Bad Recently',
                  'up': 'Better recently', 'down': 'Worse recently', 'cinderella': 'Cinderella Candidate'}

def _profile_slider(title, rk, n, left, right, value_txt, w=3.55 * inch):
    """Rank 1 sits at the right end; a colored run from the middle to the team's marker."""
    from reportlab.graphics.shapes import Drawing, Line, Circle, String, Rect
    d = Drawing(w, 0.62 * inch)
    d.add(Rect(0, 0, w, 0.62 * inch, strokeColor=colors.HexColor('#dde0ea'), fillColor=colors.white, strokeWidth=0.6))
    d.add(String(6, 0.46 * inch, title, fontName='Helvetica-Bold', fontSize=8, fillColor=DARK))
    d.add(String(w - 6, 0.46 * inch, f'{ordn(rk)} of {n}' if rk else '—', fontName='Helvetica-Bold', fontSize=8.5, fillColor=DARK, textAnchor='end'))
    x0, x1, y = 8, w - 8, 0.3 * inch
    d.add(Line(x0, y, x1, y, strokeColor=colors.HexColor('#e3e6ee'), strokeWidth=3))
    if rk:
        p = 1 - (rk - 1) / max(1, n - 1); mx, cx = x0 + p * (x1 - x0), (x0 + x1) / 2
        col = colors.HexColor('#c0564a') if p >= 0.5 else colors.HexColor('#4a7fb5')
        d.add(Line(min(mx, cx), y, max(mx, cx), y, strokeColor=col, strokeWidth=3))
        d.add(Circle(mx, y, 3.6, fillColor=colors.HexColor('#1a1f2e'), strokeColor=colors.white, strokeWidth=1))
    d.add(String(x0, 0.1 * inch, left, fontName='Helvetica', fontSize=6.5, fillColor=MID))
    d.add(String(x1, 0.1 * inch, right, fontName='Helvetica', fontSize=6.5, fillColor=MID, textAnchor='end'))
    d.add(String(w / 2, 0.1 * inch, value_txt, fontName='Helvetica', fontSize=6.5, fillColor=MID, textAnchor='middle'))
    return d

def page_profile(c):
    T = c.team
    path = os.path.join(HERE, 'internal_data', f'rate_rows_{c.season.replace("-", "_")}.json')
    rows = json.load(open(path)) if os.path.exists(path) else []
    me = next((r for r in rows if r.get('team') == T), None)
    N = len(rows)
    e = section('Team Profile', f'How {T} plays against what its ratings expect, ranked among the state’s {N} teams (the leaderboard’s '
                'Rate tab: each team measured against similarly ranked teams). 1st = the right end of each bar.' if me else None)
    if not me:
        e += [P(f'No relative ratings for {T} in {c.season} yet (the leaderboard’s Rate tab).', S(9, color=MID), 'note'), PageBreak()]
        return e
    def rank_of(key, high_is_1=True):
        vals = sorted((r for r in rows if r.get(key) is not None), key=lambda r: -r[key] if high_is_1 else r[key])
        return next((i + 1 for i, r in enumerate(vals) if r['team'] == T), None), len(vals)
    def box(label, big, sub):
        return Table([[Paragraph(label, S(7, True, MID, TA_CENTER))], [Paragraph(big, S(15, True, BLUE, TA_CENTER, leading=18))],
                      [Paragraph(sub, S(7, False, MID, TA_CENTER))]], colWidths=[1.18 * inch])
    o = lambda k: ordn(me[k]) if me.get(k) else '—'
    w = sum(g['result'] == 'W' for g in c.games); l = len(c.games) - w
    chg = me.get('change')
    bt = Table([[box('TEAM RANK', o('rank_rel'), f"Net {me['rel_rating']:+.1f} per 100"),
                 box('OFFENSE', o('rank_off'), f"O-Rate {me['o_rate']:+.1f}"),
                 box('DEFENSE', o('rank_def'), f"D-Rate {me['d_rate']:+.1f}"),
                 box('RECORD', f'{w}-{l}', f"Resume {o('rank_resume')} (WAB)" if me.get('rank_resume') else ''),
                 box('LAST 30 DAYS', '—' if chg is None else f'{chg:+.1f}', 'net rating change'),
                 box('HOME COURT', o('rank_home'), f"{me['home_adv']:+.1f} at home vs away" if me.get('home_adv') is not None else '')]],
               colWidths=[1.25 * inch] * 6)
    bt.setStyle(TableStyle([('BOX', (0, 0), (-1, -1), 0.6, MGRAY), ('INNERGRID', (0, 0), (-1, -1), 0.6, MGRAY),
                            ('BACKGROUND', (0, 0), (-1, -1), LGRAY), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                            ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4)]))
    e += [bt, Spacer(1, 8)]
    v = lambda k, f: f.format(me[k]) if me.get(k) is not None else '—'
    sl = [_profile_slider('True Tempo', *rank_of('tempo'), 'Slow', 'Fast', v('tempo', '{:.1f} possessions')),
          _profile_slider('Opponent Tilt', *rank_of('opp_adjust'), 'Better vs weak', 'Better vs strong', v('opp_adjust', '{:+.2f}')),
          _profile_slider('Kill Shots Margin', *rank_of('ksm_pg'), 'Allows more 10-0 runs', 'Makes more',
                          f"{me['ks_pg']:.1f} a game, {me['ksa_pg']:.1f} against" if me.get('ksm_pg') is not None else 'no play-by-play'),
          _profile_slider('Pace Tilt', *rank_of('pace_adjust'), 'Better slow', 'Better fast', v('pace_adjust', '{:+.2f}')),
          _profile_slider('Momentum', *rank_of('momentum'), 'Trending down', 'Trending up', v('momentum', '{:+.1f} per 100 vs expectation, last third')),
          _profile_slider('Consistency', *rank_of('volatility', False), 'Volatile', 'Steady', v('volatility', '±{:.1f} per 100 game to game'))]
    st = Table([[sl[0], sl[1]], [sl[2], sl[3]], [sl[4], sl[5]]], colWidths=[3.75 * inch, 3.75 * inch])
    st.setStyle(TableStyle([('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
                            ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0)]))
    e += [st, Spacer(1, 6)]
    # What stands out: only the top / bottom fifth of the state on each measure.
    def share(key, hi=True):
        rk, n = rank_of(key, hi); return rk / n if rk and n else None
    notes = []
    for key, hi, top, bottom in (
            ('opp_adjust', True, 'Plays up to good teams: beats its expectation against strong opponents and falls short of it against weak ones.',
             'Better against weaker teams than the best: beats its expectation below it and falls short of it against strong opponents.'),
            ('pace_adjust', True, 'Better in fast games: its results beat expectation as the pace rises.',
             'Better in slow games: its results fall short of expectation as the pace rises.'),
            ('volatility', False, 'Consistent: plays close to its rating night to night.',
             'Volatile: its results swing widely from game to game; the rating is a middle.'),
            ('momentum', True, 'Trending up: its recent games beat its earlier ones against expectation.',
             'Trending down: its recent games fall short of its earlier ones against expectation.'),
            ('ksm_pg', True, 'Run team: among the state’s best margins in 10-0 runs.',
             'Gives up runs: among the state’s worst margins in 10-0 runs.')):
        p = share(key, hi)
        if p is not None and p <= 0.2: notes.append(top)
        elif p is not None and p >= 0.8: notes.append(bottom)
    if me.get('rank_home') and me.get('home_adv') is not None:
        if me['rank_home'] <= N // 5: notes.append(f"Much better at home ({me['home_adv']:+.1f} per 100 against expectation, home vs away).")
        elif me['rank_home'] >= N - N // 5: notes.append(f"Better away than at home ({me['home_adv']:+.1f} per 100 against expectation, home vs away).")
    if me.get('badges'): notes.insert(0, 'Badges: ' + ', '.join(PROFILE_BADGES.get(b, b) for b in me['badges']) + '.')
    if not notes: notes = ['Nothing stands out: every measure sits in the middle fifth of the state or closer.']
    e += [Paragraph('WHAT STANDS OUT', S(8, True, BLUE))] + [P('• ' + x_(n), S(8, False, DARK), 'profile') for n in notes] + [Spacer(1, 8)]
    # Top players by BPR (play-by-play stints + box score), with BPM 2.0's position and role.
    sk = c.season.replace('-', '_')
    bp = os.path.join(HERE, 'internal_data', f'ccc_bpr_{sk}.json'); bm = os.path.join(HERE, 'internal_data', f'ccc_bpm_{sk}.json')
    lst = lambda f: (lambda d: d if isinstance(d, list) else d.get('players', []))(json.load(open(f))) if os.path.exists(f) else []
    allb = lst(bp); role = {r.get('player'): r for r in lst(bm) if r.get('team') == T}
    mine = sorted([r for r in allb if r.get('team') == T and (r.get('off_poss') or 0) >= PROFILE_BPR_POSS], key=lambda r: -r['bpr'])[:8]
    if mine:
        data = [['#', 'Player', 'Pos', 'Role', 'OBPR', 'DBPR', 'BPR', 'Poss']]
        for i, r in enumerate(mine):
            b = role.get(r['player'], {})
            data.append([str(i + 1), r['player'], f"{b['position_scale']:.1f}" if b.get('position_scale') is not None else '—',
                         f"{b['creation_role']:.1f}" if b.get('creation_role') is not None else '—',
                         f"{r['obpr']:+.2f}", f"{r['dbpr']:+.2f}", f"{r['bpr']:+.2f}", str(r.get('off_poss') or 0)])
        def shade(key, val):
            vs = sorted(x[key] for x in allb if x.get(key) is not None); lo, hi = vs[int(.05 * len(vs))], vs[int(.95 * len(vs)) - 1]
            t = max(0.0, min(1.0, (val - lo) / (hi - lo))) if hi > lo else 0.5
            return colors.HexColor(mix('#ffffff', '#e8913a', t))
        cmds = [('BACKGROUND', (0, 0), (-1, 0), TH_BG), ('TEXTCOLOR', (0, 0), (-1, 0), colors.white), ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 8), ('ALIGN', (0, 0), (-1, -1), 'CENTER'), ('ALIGN', (1, 0), (1, -1), 'LEFT'),
                ('INNERGRID', (0, 0), (-1, -1), 0.3, MGRAY), ('BOX', (0, 0), (-1, -1), 0.5, TH_BG),
                ('TOPPADDING', (0, 0), (-1, -1), 2.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 2.5), ('FONTNAME', (6, 1), (6, -1), 'Helvetica-Bold')]
        for i, r in enumerate(mine):
            for j, k in ((4, 'obpr'), (5, 'dbpr'), (6, 'bpr')): cmds.append(('BACKGROUND', (j, i + 1), (j, i + 1), shade(k, r[k])))
        pt = Table(data, colWidths=[0.3 * inch, 2.1 * inch, 0.55 * inch, 0.55 * inch, 1.0 * inch, 1.0 * inch, 1.0 * inch, 1.0 * inch])
        pt.setStyle(TableStyle(cmds))
        e += [Paragraph('TOP PLAYERS BY BPR', S(8, True, BLUE)),
              Paragraph(f'BPR = points per 100 possessions above a CCC-average player (OBPR offense + DBPR defense), from the play-by-play '
                        f'stints and box score. Pos 1 = point guard to 5 = center; Role 1 = creator to 5 = receiver. Poss = possessions on '
                        f'the floor in play-by-play games ({PROFILE_BPR_POSS}+ to be listed).', S(7, False, MID)), pt]
    else:
        e.append(Paragraph(f'Top players by BPR: no {T} player has {PROFILE_BPR_POSS}+ possessions in play-by-play games yet.', S(8, color=MID)))
    e.append(PageBreak())
    return e

def matchup_rows(c):
    """The four factors at both ends of this matchup. Each row puts an offense against the defense it faces: the
    expected value is the offense's number plus what the defense allows, minus the state average (an average offense
    against an average defense gets the average). The edge is that expected value against the state average, for the
    side it favors: a good offense against a defense that allows a lot is the offense's edge; a defense that allows
    little is the defense's. their = the edge for the opponent (negative = Moorpark's)."""
    me, mp, ab = c.me, c.mp, c.abbr
    out = []
    for side, (f, key, hb, off, dfn, offlab, deflab) in [(s_, r) for s_, rs in (
            ('them', [('eFG%', 'efg_pct', True, me['efg_pct'], mp['opp_efg_pct'], f'{ab} eFG%', 'Moorpark Opp eFG%'),
                      ('TOV%', 'tov_pct', False, me['tov_pct'], mp['opp_tov_pct'], f'{ab} TOV%', 'Moorpark Opp TOV%'),
                      ('OREB%', 'oreb_pct', True, me['oreb_pct'], 100 - mp['dreb_pct'], f'{ab} OREB%', 'Moorpark allows (100 - DREB%)'),
                      ('FT Rate', 'ft_rate', True, me['ft_rate'], mp['opp_ft_rate'], f'{ab} FT Rate', 'Moorpark Opp FT Rate')]),
            ('us', [('eFG%', 'efg_pct', True, mp['efg_pct'], me['opp_efg_pct'], 'Moorpark eFG%', f'{ab} Opp eFG%'),
                    ('TOV%', 'tov_pct', False, mp['tov_pct'], me['opp_tov_pct'], 'Moorpark TOV%', f'{ab} Opp TOV%'),
                    ('OREB%', 'oreb_pct', True, mp['oreb_pct'], 100 - me['dreb_pct'], 'Moorpark OREB%', f'{ab} allows (100 - DREB%)'),
                    ('FT Rate', 'ft_rate', True, mp['ft_rate'], me['opp_ft_rate'], 'Moorpark FT Rate', f'{ab} Opp FT Rate')])) for r in rs]:
        lg = AVG(c, key); exp = off + dfn - lg
        off_edge = (exp - lg) if hb else (lg - exp)
        out.append({'side': side, 'f': f, 'off': off, 'def': dfn, 'exp': exp, 'lg': lg, 'their': off_edge if side == 'them' else -off_edge,
                    'text': f'{offlab} {off:.1f} vs {deflab} {dfn:.1f} (state avg {lg:.1f}): expected {exp:.1f} in this matchup'})
    return out

# ═══════════════════════════════════════════════════════════════════════════════════════
# PAGE 2 — STATEWIDE CONTEXT + FOUR FACTORS VS MOORPARK
# ═══════════════════════════════════════════════════════════════════════════════════════
def page_analytics(c):
    e, T, me = [], c.team, c.me
    e += section('Advanced Analytics: Statewide Context', 'All key efficiency metrics with CCCAA state rank. Rank 1 = best in state.')
    def crow(label, key, val, unit, note):
        r, n, avg, diff = state_rank(c, key, val)
        return [Paragraph(label, S(8)), f'{val:.1f}{unit}', f'#{r}/{n}', f'{avg:.1f}{unit}', f'{diff:+.1f}{unit}', tier_p(r, n), Paragraph(note, S(8))]
    rows = [crow('Off. Rating (ORTg)', 'ortg', me['ortg'], '', 'Points scored per 100 possessions'),
            crow('Def. Rating (DRTg)', 'drtg', me['drtg'], '', 'Points allowed per 100 possessions'),
            crow('Net Rating', 'net_rtg', me['net_rtg'], '', 'ORTg minus DRTg'),
            crow('True Shooting%', 'ts_pct', me['ts_pct'], '%', 'Overall shooting efficiency (all types)'),
            crow('Opp True Shooting%', 'opp_ts_pct', me['opp_ts_pct'], '%', 'How well opponents shoot'),
            crow('eFG% (offense)', 'efg_pct', me['efg_pct'], '%', 'FG% adjusted for 3-point value'),
            crow('Opp eFG% (defense)', 'opp_efg_pct', me['opp_efg_pct'], '%', 'Opponent eFG%, shooting suppression'),
            crow('Turnover % (offense)', 'tov_pct', me['tov_pct'], '%', f'How often {T} turns it over'),
            crow('Opp Turnover % (def)', 'opp_tov_pct', me['opp_tov_pct'], '%', f'How often {T} forces opponent TOs'),
            crow('Off. Reb% (offense)', 'oreb_pct', me['oreb_pct'], '%', '% of own missed shots recovered'),
            crow('Def. Reb% (defense)', 'dreb_pct', me['dreb_pct'], '%', '% of opponent missed shots recovered'),
            crow('FT Rate (offense)', 'ft_rate', me['ft_rate'], '', 'FTA per FGA'),
            crow('Opp FT Rate (defense)', 'opp_ft_rate', me['opp_ft_rate'], '', 'How often opponents draw fouls'),
            crow('Pace (poss/game)', 'pace', me['pace'], '', 'Possessions per game'),
            crow('PPG', 'ppg', me['ppg'], '', 'Points per game'),
            crow('Opp PPG', 'oppg', me['oppg'], '', 'Points allowed per game')]
    rc = []
    for i, r in enumerate(rows):
        rv = int(r[2].split('/')[0][1:])
        if rv <= 15: rc.append(('BACKGROUND', (0, i + 1), (-1, i + 1), colors.HexColor('#f0fff4')))
        elif rv >= 86: rc.append(('BACKGROUND', (0, i + 1), (-1, i + 1), colors.HexColor('#fff0f0')))
    ct = Table([['METRIC', c.abbr, 'RANK', 'ST. AVG', 'VS AVG', 'TIER', 'CONTEXT']] + rows,
               colWidths=[1.65 * inch, 0.75 * inch, 0.7 * inch, 0.7 * inch, 0.7 * inch, 0.9 * inch, 1.55 * inch])
    ct.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), TH_BG), ('TEXTCOLOR', (0, 0), (-1, 0), WHITE), ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 8), ('ALIGN', (0, 0), (-1, -1), 'CENTER'), ('ALIGN', (0, 1), (0, -1), 'LEFT'), ('ALIGN', (6, 1), (6, -1), 'LEFT'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [WHITE, ALT]), ('INNERGRID', (0, 0), (-1, -1), 0.3, MGRAY), ('BOX', (0, 0), (-1, -1), 0.5, TH_BG),
        ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3), ('LEFTPADDING', (0, 0), (-1, -1), 4), ('RIGHTPADDING', (0, 0), (-1, -1), 4)] + rc))
    e += [ct, Spacer(1, 10)]

    e += section('Four Factors Comparison', f'{T} vs. Moorpark \u2014 the two matchup pillars. Expected = the offense\u2019s number + what the '
                 f'defense allows \u2212 the state average; the edge goes to the side it favors, by how far it lands from the average.')
    M, mp = matchup_rows(c), c.mp
    def edge(r):
        mine = r['their'] > 0; who = c.abbr if mine else 'MPC'
        return Paragraph(f'<b>{who} +{abs(r["their"]):.1f}</b>', S(8, True, RED_TXT if mine else GREEN_TXT, TA_CENTER))
    fmt = lambda v, f: f'{v:.1f}' + ('%' if f != 'FT Rate' else '')
    them, us = [r for r in M if r['side'] == 'them'], [r for r in M if r['side'] == 'us']
    ff = [[a['f'], fmt(me[k], a['f']), fmt(mpd, a['f']), edge(a), fmt(me[k2], a['f']), fmt(mpo, a['f']), edge(b)]
          for a, b, k, k2, mpd, mpo in zip(them, us, ['efg_pct', 'tov_pct', 'oreb_pct', 'ft_rate'], ['opp_efg_pct', 'opp_tov_pct', 'dreb_pct', 'opp_ft_rate'],
                                           [mp['opp_efg_pct'], mp['opp_tov_pct'], mp['dreb_pct'], mp['opp_ft_rate']], [mp['efg_pct'], mp['tov_pct'], mp['oreb_pct'], mp['ft_rate']])]
    ft = Table([['FACTOR', f'{c.abbr} OFF', 'MPC DEF', 'EDGE', f'{c.abbr} DEF', 'MPC OFF', 'EDGE']] + ff,
               colWidths=[1.0 * inch, 0.95 * inch, 0.95 * inch, 0.85 * inch, 0.95 * inch, 0.95 * inch, 0.85 * inch])
    ft.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), TH_BG), ('TEXTCOLOR', (0, 0), (-1, 0), WHITE), ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 8), ('ALIGN', (0, 0), (-1, -1), 'CENTER'), ('ALIGN', (0, 1), (0, -1), 'LEFT'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [WHITE, ALT]), ('INNERGRID', (0, 0), (-1, -1), 0.3, MGRAY), ('BOX', (0, 0), (-1, -1), 0.5, TH_BG),
        ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4), ('LEFTPADDING', (0, 0), (-1, -1), 4), ('RIGHTPADDING', (0, 0), (-1, -1), 4)]))
    e += [ft, PageBreak()]
    return e

# ═══════════════════════════════════════════════════════════════════════════════════════
# SYNERGY (the Moorpark report's Synergy layer, for any team with an export)
#   internal_data/synergy_team_<team>_<season>.json     play types, offense and defense
#   internal_data/synergy_players_<team>_<season>.json  players: scoring_summary, shot_types, drive_direction, notes
#   (players also come from synergy_archetypes.json rows whose "team" is this team)
# Both team-file layouts in use are read: Moorpark's (play_type, time_rank, ppp_rank, ppp_rating, two_fg_pct, to_pct)
# and Ventura's (name, pctile, rating, efg). A table shows the columns its file has.
# ═══════════════════════════════════════════════════════════════════════════════════════
def nkey(n): return re.sub(r'[^a-z0-9]', '', (n or '').lower())
def x_(t): return (t or '').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')   # export text into a Paragraph

def syn_path(kind, team, season):
    return os.path.join(HERE, 'internal_data', f'synergy_{kind}_{slug(team)}_{season.replace("-", "_")}.json')

def norm_pt(pt):
    return {'name': x_((pt.get('play_type') or pt.get('name') or '').replace('Offensive Rebounds (Put Backs)', 'OREB / Put Backs').replace('Miscellaneous Plays', 'Miscellaneous')),
            'poss': pt.get('poss', 0) or 0, 'pct_time': pt.get('pct_time'), 'time_rank': pt.get('time_rank'), 'ppp': pt.get('ppp'),
            'pctile': pt.get('ppp_rank', pt.get('pctile')), 'rating': pt.get('ppp_rating', pt.get('rating')) or '',
            'two_fg_pct': pt.get('two_fg_pct'), 'efg': pt.get('efg_pct', pt.get('efg')), 'to_pct': pt.get('to_pct')}

def load_team_syn(team, season):
    path = syn_path('team', team, season)
    if not os.path.exists(path): return None
    d = jload(path)
    return {'games': d.get('games_played', d.get('games')), 'off': [norm_pt(x) for x in d.get('offense', {}).get('play_types', [])],
            'def': [norm_pt(x) for x in d.get('defense', {}).get('play_types', [])], 'path': os.path.relpath(path, HERE)}

# The possession tracker's player labels (export_ratings.auto_labels, decided once for the tracker and these reports),
# for the profiles. The tracker's season only (the labels read the leaderboard's current State Ranks).
WEAK_LABELS = {'Non-shooter', 'Poor 3PT', 'Inefficient volume', 'Struggles inside', 'Bad FT', 'Non-passer', 'TO-prone',
               'Foul-prone', 'Help off', 'Attackable'}


def header_labels(c, name):
    """The player card header's label line: up to 3 strengths (green; Lockdown always among them), then up to 2 weak
    spots (red, Attackable first).
    The full list stays in the profile text."""
    lab = c.labels.get(name) or []
    st = [x for x in (getattr(c, 'status', None) or {}).get(name, [])]
    pre = [f'<font color="#7ee2a8"><b>{x_(x["l"])}</b></font>' for x in st]
    good = [l for l in lab if l not in WEAK_LABELS]
    good = good[:3] if 'Lockdown' in good[:3] or 'Lockdown' not in good else good[:2] + ['Lockdown']   # Lockdown always shows
    weak = sorted([l for l in lab if l in WEAK_LABELS], key=lambda l: l != 'Attackable')[:2]
    return ' · '.join(pre + [f'<font color="#7ee2a8"><b>{x_(l)}</b></font>' for l in good]
                      + [f'<font color="#ff8a80"><b>{x_(l)}</b></font>' for l in weak])


def load_labels(c, team, season):
    c.labels = {}
    try:
        from ccc_config import TRACKER_SEASON
        if season != TRACKER_SEASON:
            return
        import export_ratings as er
        rosters, ranks, totals = er.leaderboard_tables()
        r = rosters.get(team)
        if not r:
            return
        table = {"adv": r["adv"], "rankOf": totals, "rows": [dict(p, rank=ranks.get((p["name"], team), {})) for p in r["players"]]}
        c.labels = {row["name"]: [x["l"] for x in er.auto_labels(row, table)] for row in table["rows"]}
        # X Factor / Gone Off / Shot Hunter (export_ratings.status_labels), with their why lines, kept apart (O / Q are leaderboard-only)
        import adjust_lineups as al
        c.status = {n: [x for x in L if not x.get("st")] for n, L in er.status_labels(season, al.load_ratings(season), team, table["rows"]).items()}
        for n in set(c.labels) | set(c.status):   # labels that disagree (export_ratings.no_help_off)
            keep = set(er.no_help_off(c.labels.get(n, []) + [x["l"] for x in c.status.get(n, [])]))
            c.labels[n] = [l for l in c.labels.get(n, []) if l in keep]
            c.status[n] = [x for x in c.status.get(n, []) if x["l"] in keep]
    except Exception as err:
        print(f'  note: no player labels ({err})')


def load_synergy(c):
    c.syn_team, c.syn_mp, c.syn_players = load_team_syn(c.team, c.season), load_team_syn('Moorpark', c.season), {}
    arch = os.path.join(HERE, 'internal_data', 'synergy_archetypes.json')
    if os.path.exists(arch):
        for x in jload(arch):
            if x.get('team') == c.team: c.syn_players[nkey(x['name'])] = x
    pp = syn_path('players', c.team, c.season)
    if os.path.exists(pp):
        for x in jload(pp): c.syn_players[nkey(x['name'])] = x

def SYNP(c, p): return c.syn_players.get(nkey(p['name']))

def ordn(n):
    n = int(round(n)); return f'{n}{"th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")}'

# The Moorpark report's two archetypes, unchanged (generate_moorpark_scouting_report.py): computed from the Synergy
# play-type mix and shot profile; never shown without Synergy data.
_BIG_POS, _GUARD_POS = {'S-PF', 'PF/C', 'C'}, {'PG', 's-PG', 'CG'}
_BI_PATS = [('spotup', r'spot ?up|spots up'), ('pnr_bh', r'p&?r bh|pick.?and.?roll bh'),
            ('postup', r'post.?up'), ('iso', r'isolation|iso\b'), ('transition', r'transition'),
            ('offscreen', r'off.?screen'), ('handoff', r'hand.?off|dho'), ('cut', r'\bcut'),
            ('roll', r'roll man|p&?r man|p&?r roll'), ('putback', r'put.?back')]
def _parse_playtypes(summary):
    s_ = (summary or '').lower(); out = {}
    for k, pat in _BI_PATS:
        m = re.search('(?:' + pat + r')[^0-9]{0,18}?(\d+)\s*%', s_)
        if m and m.group(1): out[k] = int(m.group(1))
    return out

def bball_index_archetype(pos, adv, tot, sa):
    if not sa: return None
    st = sa.get('shot_types') or {}; pt = _parse_playtypes(sa.get('scoring_summary'))
    usg = adv.get('usage_pct', 0) or 0; ast = adv.get('ast_rate', 0) or 0
    fga = tot.get('FGA', 0) or 0
    ftr = (tot.get('FTA', 0) / fga * 100) if fga else 0
    tpar = (tot.get('3PA', 0) / fga * 100) if fga else 0
    rim = st.get('at_rim_pct_fga', 0) or 0; js = st.get('jump_shot_pct_fga', 0) or 0
    cs = st.get('catch_shoot_pct_of_js', 0) or 0; pullup = 100 - cs
    move = pt.get('offscreen', 0) + pt.get('handoff', 0)
    if pos in _BIG_POS:
        if tpar >= 20: return 'Stretch Big'
        if pt.get('postup', 0) >= 15 or usg >= 24: return 'Post-Up Big'
        if rim >= 45 or pt.get('cut', 0) + pt.get('roll', 0) + pt.get('putback', 0) >= 18: return 'Roll + Cut Big'
        return 'Versatile Big'
    creator = pt.get('pnr_bh', 0) + pt.get('iso', 0)
    if ast >= 22 and (creator >= 6 or usg >= 18): return 'Primary Ball Handler' if usg >= 22 else 'Secondary Ball Handler'
    if rim >= 45: return 'Slasher' if (ftr >= 20 or pt.get('iso', 0) >= 6) else 'Athletic Finisher'
    if (usg >= 23 and (creator >= 14 or pullup >= 45)) or creator >= 22: return 'Primary Ball Handler' if ast >= 18 else 'Shot Creator'
    has_shots = bool(st)
    if (has_shots and js >= 50 and cs >= 50) or (not has_shots and pt.get('spotup', 0) >= 28):
        if move >= 10: return 'Movement Shooter'
        if pt.get('spotup', 0) >= 30: return 'Stationary Shooter'
        return 'Off-Ball Shooter'
    if rim >= 30 or ftr >= 28 or pt.get('iso', 0) >= 10: return 'Slasher' if (ftr >= 25 or pt.get('iso', 0) >= 8) else 'Athletic Finisher'
    if ast >= 15 and creator >= 8: return 'Secondary Ball Handler'
    if cs >= 48 and js >= 45: return 'Off-Ball Shooter'
    return 'Connector / Role'

def synergy_archetype(pos, sa, tot=None, apg=None, adv=None, roster_pos=None, pbp=None):
    """The player's Synergy role (synergy_roles.role: 8 guard / wing and 4 big roles from his play-type mix, with each
    role's hard gates); None without a play-type mix."""
    import synergy_roles
    return synergy_roles.role((sa or {}).get('scoring_summary'), pos, roster_pos or (sa or {}).get('pos'),
                              (adv or {}).get('ast_rate'), ((sa or {}).get('shot_types') or {}).get('at_rim_pct_fga'),
                              *synergy_roles.page_inputs(sa, tot), pbp=pbp)

RATING_COLORS = {'Excellent': (GREEN_BG, GREEN_TXT), 'Very Good': (colors.HexColor('#c8e6c9'), GREEN_TXT),
                 'Good': (YELLOW_BG, colors.HexColor('#5c4200')), 'Average': (colors.HexColor('#f5f5f5'), MID),
                 'Below Average': (RED_BG, RED_TXT), 'Poor': (colors.HexColor('#f5c6cb'), RED_TXT)}

def pt_line(x, defense=False):
    pct = f'{x["pct_time"]:.1f}% of possessions, ' if x.get('pct_time') is not None else ''
    return (f'{x["name"]} ({pct}{x["ppp"]:.3f} PPP' + (f', {ordn(x["pctile"])} pctile' if x.get('pctile') is not None else '')
            + (f' — {x["rating"]}' if x.get('rating') else '') + ')')

GOOD_R, BAD_R = {'Excellent', 'Very Good'}, {'Below Average', 'Poor'}

def syn_key_numbers(c):
    """The Synergy page's highlighted key numbers, by rule from the team export (offense / defense: play types, shot types,
    situations) and the player pages: numbers only, a green mark for Excellent / Very Good, red for Below Average / Poor."""
    raw = jload(syn_path('team', c.team, c.season)) if os.path.exists(syn_path('team', c.team, c.season)) else {}
    T = c.team
    mark = lambda r: (' <font color="#1e7b34"><b>(' + r + ')</b></font>' if r in GOOD_R else
                      ' <font color="#b3261e"><b>(' + r + ')</b></font>' if r in BAD_R else (f' ({r})' if r else ''))
    sit = lambda side, name: next((x for x in (raw.get(side) or {}).get('overall') or [] if x.get('situation') == name), {})
    def pts(side):
        return [x for x in (raw.get(side) or {}).get('play_types') or [] if x.get('ppp') is not None and 'Miscellaneous' not in (x.get('play_type') or '')]
    nm = lambda x: x_((x.get('play_type') or '').replace('Offensive Rebounds (Put Backs)', 'Putbacks'))
    pt = lambda x, allowed=False: f'{nm(x)} {x["pct_time"]:.0f}% of possessions, {x["ppp"]:.3f} PPP{" allowed" if allowed else ""}' + mark(x.get('ppp_rating') or '')
    off_b, def_b = [], []
    po = sorted(pts('offense'), key=lambda x: -(x.get('poss') or 0))
    if po:
        off_b.append('Most-used play type: ' + pt(po[0]) + '.')
        g = [x for x in po if (x.get('pct_time') or 0) >= 5 and x.get('ppp_rating') in GOOD_R]
        b = [x for x in po[1:] if (x.get('pct_time') or 0) >= 5 and x.get('ppp_rating') in BAD_R]
        if g: off_b.append('Best: ' + '; '.join(pt(x) for x in g) + '.')
        if b: off_b.append('Worst: ' + '; '.join(pt(x) for x in b) + '.')
        pr = next((x for x in (raw.get('offense') or {}).get('play_types') or [] if x.get('play_type') == 'P&R Ball Handler'), None)
        if pr is not None and (pr.get('pct_time') or 0) < 8:
            off_b.append(f'P&amp;R ball handler: only {pr.get("pct_time") or 0:.0f}% of possessions.')
    sh = (raw.get('offense') or {}).get('shot_types') or {}
    allp = sit('offense', 'All Possessions')
    parts = []
    if allp.get('three_fg_pct') is not None: parts.append(f'{allp["three_fg_pct"]:.1f}% from three ({allp.get("three_fg_made")}-{allp.get("three_fg_att")})')
    l3 = (sh.get('shot_distances') or {}).get('long_3') or {}
    if l3.get('pct_time') is not None: parts.append(f'{l3["pct_time"]:.0f}% of their jumpers are threes')
    for k, lab in (('at_rim', 'at the rim'), ('catch_and_shoot', 'catch-and-shoot'), ('dribble_jumper', 'off-the-dribble jumpers')):
        v = sh.get(k) or {}
        if v.get('pps') is not None: parts.append(f'{lab} {v["pps"]:.2f} PPS' + mark(v.get('pps_rating') or ''))
    if parts: off_b.append('Shooting: ' + '; '.join(parts) + '.')
    ato = sit('offense', 'After Time Outs')
    if allp.get('to_pct') is not None or ato.get('ppp') is not None:
        off_b.append('Turnovers: ' + (f'{allp["to_pct"]:.1f}% of possessions' if allp.get('to_pct') is not None else '—')
                     + (f'. After timeouts: {ato["ppp"]:.3f} PPP' + mark(ato.get('ppp_rating') or '') if ato.get('ppp') is not None else '') + '.')
    hc, tr, dall = sit('defense', 'Overall Half Court'), sit('defense', 'Transition'), sit('defense', 'All Possessions')
    if hc.get('ppp') is not None:
        def_b.append(f'Half court: {hc["ppp"]:.3f} PPP allowed' + mark(hc.get('ppp_rating') or '')
                     + (f'; opponents {dall["three_fg_pct"]:.1f}% from three' if dall.get('three_fg_pct') is not None else '') + '.')
    if tr.get('ppp') is not None:
        tt = sit('defense', 'To Transition')
        def_b.append(f'Transition: {tr["pct_time"]:.0f}% of the possessions they defend, {tr["ppp"]:.3f} PPP allowed' + mark(tr.get('ppp_rating') or '')
                     + (f'; when their press gives up transition, {tt["ppp"]:.3f} PPP' + mark(tt.get('ppp_rating') or '') if tt.get('ppp') is not None and (tt.get('poss') or 0) >= 5 else '') + '.')
    dato = sit('defense', 'After Time Outs')
    if dato.get('ppp') is not None: def_b.append(f'After timeouts: {dato["ppp"]:.3f} PPP allowed' + mark(dato.get('ppp_rating') or '') + '.')
    dsh = (raw.get('defense') or {}).get('shot_types') or {}
    if (dsh.get('at_rim') or {}).get('pps') is not None:
        def_b.append(f'At the rim: {dsh["at_rim"]["pps"]:.2f} PPS allowed' + mark(dsh['at_rim'].get('pps_rating') or '') + '.')
    pd = [x for x in pts('defense') if (x.get('poss') or 0) >= 5]
    g = [x for x in pd if x.get('ppp_rating') in GOOD_R]; b = [x for x in pd if x.get('ppp_rating') in BAD_R]
    if g: def_b.append('Best-defended: ' + '; '.join(pt(x, True) for x in g) + '.')
    if b: def_b.append('Worst-defended: ' + '; '.join(pt(x, True) for x in b) + '.')
    # players with a Synergy page, in rotation order
    pl_b = []
    for p in c.rotation:
        sa = SYNP(c, p)
        if not sa: continue
        avg, tot, adv = A(p), p['totals'], ADV(c, p)
        arch = synergy_archetype(c.pos.get(p['name']) or '', sa, tot, avg.get('AST', 0), adv, _roster_pos(c).get(p['name']),
                                 __import__('pbp_creation').player(c.season, c.team, p['name']))
        ptp = _parse_playtypes(sa.get('scoring_summary'))
        top = max(ptp, key=ptp.get) if ptp else None
        ov, bits = sa.get('overall') or {}, []
        names = {'spotup': 'spot-ups', 'pnr_bh': 'P&amp;R ball handler', 'postup': 'post-ups', 'iso': 'isolation', 'transition': 'transition',
                 'offscreen': 'off screens', 'handoff': 'handoffs', 'cut': 'cuts', 'roll': 'P&amp;R roll', 'putback': 'putbacks'}
        if top: bits.append(f'{ptp[top]:.0f}% {names.get(top, top)}')
        if ov.get('ppp') is not None: bits.append(f'{ov["ppp"]:.3f} PPP overall' + mark(ov.get('ppp_rating') or ''))
        if ov.get('three_fg'): bits.append(f'{ov["three_fg"]} from three')
        su = sa.get('spot_up') or {}
        if su.get('drive_pct') is not None and su.get('poss', 0) >= 5: bits.append(f'drives on {su["drive_pct"]:.0f}% of spot-ups')
        st = sa.get('shot_types') or {}
        if st.get('at_rim_att'): bits.append(f'{round(st["at_rim_att"] * (st.get("at_rim_fg_pct") or 0) / 100)}-{st["at_rim_att"]} at the rim')
        d = sa.get('defense') or {}
        dtx = (f'Defense: {d["ppp"]:.3f} PPP allowed' + mark(d.get('ppp_rating') or '')) if d.get('ppp') is not None else ''
        # his weakest defensive action: the play type he allows the most points per possession on (2+ possessions)
        dpt = [x for x in d.get('play_types') or [] if (x.get('poss') or 0) >= 2 and x.get('ppp') is not None]
        if dpt:
            w = max(dpt, key=lambda x: (x['ppp'], x['poss']))
            dtx += f'; weakest: {x_(w["name"])} ({w["poss"]} poss, {w["ppp"]:.3f} PPP)'
        num = c.num.get(p['name']) or sa.get('number')
        pl_b.append(f'<b>{x_(p["name"])}' + (f' (#{num})' if num else '') + '</b>' + (f' — {arch}' if arch else '') + ': ' + ', '.join(bits)
                    + ('. ' + dtx if dtx else '') + '.')
    out = []
    for title, rows, bg in ((f'{T.upper()} OFFENSE', off_b, colors.HexColor('#eef4fb')), (f'{T.upper()} DEFENSE', def_b, colors.HexColor('#fdf3e7')),
                            ('PLAYERS (SYNERGY PAGES)', pl_b, colors.HexColor('#f1f7ee'))):
        if not rows: continue
        cells = [[Paragraph(title, S(9, True, BLUE))]] + [[P('• ' + r, S(8.5), 'note')] for r in rows]
        t = Table(cells, colWidths=[7.5 * inch])
        t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), bg), ('BOX', (0, 0), (-1, -1), 1.2, GOLD), ('TOPPADDING', (0, 0), (-1, -1), 3),
                               ('BOTTOMPADDING', (0, 0), (-1, -1), 3), ('LEFTPADDING', (0, 0), (-1, -1), 10), ('RIGHTPADDING', (0, 0), (-1, -1), 10)]))
        out += [t, Spacer(1, 6)]
    if out:
        out = [Paragraph('SYNERGY KEY NUMBERS', S(11, True, BLUE)), HR(GOLD, 1.5, 2, 4)] + out
    return out

def page_synergy(c):
    if not c.syn_team: return []   # the pre-Synergy edition has no Synergy section
    T = c.team
    e = section('Synergy Sports — Play Type Profile',
                (f'Play type breakdown across {c.syn_team["games"]} games. ' if c.syn_team and c.syn_team.get('games') else '')
                + f'Offense: how {T} generates offense by play type. Defense: how opponents score against {T} by play type. '
                'T-Rank = percentile for how often they run it vs. peers. Pctile = PPP percentile: on offense higher is better; '
                'on defense higher means opponents were held down (better defense).')
    def table(rows, defense):
        rows = sorted(rows, key=lambda x: -x['poss'])
        cols = [('Play Type', None, 2.1), ('Poss', lambda x: str(x['poss']), 0.6),
                ('%Time', lambda x: f'{x["pct_time"]:.1f}%' if x.get('pct_time') is not None else '—', 0.65)]
        if any(x.get('time_rank') is not None for x in rows): cols.append(('T-Rank', lambda x: str(x['time_rank']) if x.get('time_rank') is not None else '—', 0.6))
        cols += [('PPP', lambda x: f'{x["ppp"]:.3f}' if x.get('ppp') is not None else '—', 0.6), ('Pctile', lambda x: str(x['pctile']) if x.get('pctile') is not None else '—', 0.6), ('Rating', None, 1.1)]
        if any(x.get('two_fg_pct') is not None for x in rows): cols.append(('2FG%', lambda x: f'{x["two_fg_pct"]:.1f}%' if x.get('two_fg_pct') is not None else '—', 0.65))
        elif any(x.get('efg') is not None for x in rows): cols.append(('eFG%', lambda x: f'{x["efg"]:.1f}%' if x.get('efg') is not None else '—', 0.65))
        if any(x.get('to_pct') is not None for x in rows): cols.append(('TO%', lambda x: f'{x["to_pct"]:.1f}%' if x.get('to_pct') is not None else '—', 0.55))
        hdr = [Paragraph(h, S(8, True, WHITE, TA_CENTER)) for h, _, _ in cols]
        ri_rating, ri_ppp = [h for h, _, _ in cols].index('Rating'), [h for h, _, _ in cols].index('PPP')
        body, dyn = [], []
        for i, x in enumerate(rows, 1):
            bg, tc = RATING_COLORS.get(x['rating'], (WHITE, BLACK))
            dyn += [('BACKGROUND', (ri_rating, i), (ri_rating, i), bg)]
            if defense and x['ppp'] is not None:
                if x['ppp'] >= 1.0: dyn += [('TEXTCOLOR', (ri_ppp, i), (ri_ppp, i), RED_TXT), ('FONTNAME', (ri_ppp, i), (ri_ppp, i), 'Helvetica-Bold')]
                elif x['ppp'] < 0.75: dyn += [('TEXTCOLOR', (ri_ppp, i), (ri_ppp, i), GREEN_TXT), ('FONTNAME', (ri_ppp, i), (ri_ppp, i), 'Helvetica-Bold')]
            body.append([Paragraph(x['name'], S(8)) if h == 'Play Type' else Paragraph(x['rating'], S(8, True, tc, TA_CENTER)) if h == 'Rating' else f(x)
                         for h, f, _ in cols])
        widths = [w for _, _, w in cols]; k = 7.5 / sum(widths)
        t = Table([hdr] + body, colWidths=[w * k * inch for w in widths], repeatRows=1)
        t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), TH_BG), ('FONTSIZE', (0, 1), (-1, -1), 8), ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('ALIGN', (0, 1), (0, -1), 'LEFT'), ('ROWBACKGROUNDS', (0, 1), (-1, -1), [WHITE, ALT]), ('INNERGRID', (0, 0), (-1, -1), 0.3, MGRAY),
            ('BOX', (0, 0), (-1, -1), 0.5, TH_BG), ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
            ('LEFTPADDING', (0, 0), (-1, -1), 4), ('RIGHTPADDING', (0, 0), (-1, -1), 4), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE')] + dyn))
        return t
    st = c.syn_team
    e += [Spacer(1, 8), Paragraph(f'OFFENSE — How {T} Creates', S(10, True, BLUE)), Spacer(1, 4), table(st['off'], False)]
    e += [Spacer(1, 10), Paragraph(f'DEFENSE — How Opponents Score Against {T}', S(10, True, BLUE)),
          Paragraph('Pctile = how well they hold opponents vs. other teams; higher = better defense. PPP of 1.0+ in red, under 0.75 in green.',
                    S(8, False, MID, space_after=4)), Spacer(1, 4), table(st['def'], True)]
    # Key takeaways: the Moorpark report's box, written by rule from the tables.
    sig = lambda rows: [x for x in rows if (x.get('pct_time') or 0) >= 5 and x.get('ppp') is not None and x['name'] != 'Miscellaneous']
    take = []
    off, dfn = sorted(st['off'], key=lambda x: -x['poss']), sorted(st['def'], key=lambda x: -x['poss'])
    so, sd = sig(st['off']), sig(st['def'])
    if off:
        best = max(so, key=lambda x: x['ppp']) if so else None; worst = min(so, key=lambda x: x['ppp']) if so else None
        take.append((f'<b>Offensive Identity:</b> {T}’s most-used play types are ' + ' and '.join(pt_line(x) for x in off[:2]) + '.'
                     + (f' Most efficient of their regular play types (5%+ of possessions): {pt_line(best)}.' if best else '')
                     + (f' Least efficient: {pt_line(worst)}.' if worst and worst is not best else ''), LGRAY))
    if dfn:
        sd_p = [x for x in sd if x.get('pctile') is not None]
        bd = max(sd_p, key=lambda x: x['pctile']) if sd_p else None; wd = min(sd_p, key=lambda x: x['pctile']) if sd_p else None
        take.append((f'<b>Defense:</b> Opponents most often score against {T} through ' + ' and '.join(pt_line(x, True) for x in dfn[:2]) + '.'
                     + (f' Best-defended play type: {pt_line(bd, True)}.' if bd else '') + (f' Weakest: {pt_line(wd, True)}.' if wd and wd is not bd else ''), LGRAY))
    if c.syn_mp and dfn:
        dmap = {nkey(x['name']): x for x in st['def']}
        mo = [x for x in sorted(c.syn_mp['off'], key=lambda x: -x['poss']) if nkey(x['name']) in dmap and x['name'] != 'Miscellaneous'][:3]
        if mo:
            take.append(('<b>Moorpark’s Offense vs. Their Defense:</b> Moorpark’s most-used play types against how ' + T + ' defends them: '
                         + '; '.join(f'{x["name"]} — Moorpark {x["ppp"]:.3f} PPP ({ordn(x["pctile"])} pctile), {T} allows '
                                     f'{dmap[nkey(x["name"])]["ppp"]:.3f} ({ordn(dmap[nkey(x["name"])]["pctile"])} pctile)' for x in mo) + '.', ALT))
    e += [Spacer(1, 10), Paragraph('KEY TAKEAWAYS', S(9, True, BLUE)), HR(GOLD, 1, 2, 4)]
    for txt, bg in take:
        t = Table([[P(txt, S(8.5))]], colWidths=[7.5 * inch])
        t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), bg), ('BOX', (0, 0), (-1, -1), 0.5, MGRAY), ('TOPPADDING', (0, 0), (-1, -1), 6),
                               ('BOTTOMPADDING', (0, 0), (-1, -1), 6), ('LEFTPADDING', (0, 0), (-1, -1), 8), ('RIGHTPADDING', (0, 0), (-1, -1), 8)]))
        e += [t, Spacer(1, 4)]
    e.append(PageBreak())
    kn = syn_key_numbers(c)   # its own page, right before the player profiles
    if kn: e += kn + [PageBreak()]
    return e

SHOTS = [('at_rim', 'at the rim'), ('catch_shoot', 'catch-and-shoot'), ('dribble_jumper', 'off the dribble'), ('three_pt', 'from three')]

def syn_sentences(c, p):
    """The Moorpark report's Synergy narrative, written by rule: where his shots come from and how each grades."""
    sa = SYNP(c, p)
    if not sa: return []
    st, out = sa.get('shot_types') or {}, []
    if st.get('at_rim_pct_fga') is not None:
        rk = (f', {ordn(st["at_rim_pps_rank"])} pctile — {st.get("at_rim_pps_rating", "")}' if st.get('at_rim_pps_rank') is not None else '')   # Synergy ranks only on enough shots
        out.append(f'Synergy shot data: {st["at_rim_pct_fga"]:.1f}% of his attempts come at the rim ({st.get("at_rim_fg_pct", 0):.1f}% FG{rk})'
                   + (f'; {st["jump_shot_pct_fga"]:.1f}% are jumpers, {st.get("catch_shoot_pct_of_js", 0):.1f}% of them catch-and-shoot' if st.get('jump_shot_pct_fga') is not None else '') + '.')
    graded = [(st.get(f'{k}_pps_rank'), lab, st.get(f'{k}_fg_pct'), st.get(f'{k}_pps_rating')) for k, lab in SHOTS if st.get(f'{k}_pps_rank') is not None]
    if len(graded) >= 2:
        hi, lo = max(graded, key=lambda x: x[0]), min(graded, key=lambda x: x[0])
        out.append(f'His best-graded shot is {hi[1]} ({hi[2]:.1f}% FG, {ordn(hi[0])} pctile — {hi[3]}); his lowest is {lo[1]} '
                   f'({lo[2]:.1f}% FG, {ordn(lo[0])} pctile — {lo[3]}).')
    pr = sa.get('pnr')   # Synergy's P&R Ball Handler breakdown, when sent: off the screen or not, by side of the floor
    if pr and pr.get('poss'):
        out.append(f'Synergy pick-and-roll: {pr["poss"]} possessions as the ball handler, {pr["ppp"]:.3f} PPP; he came off the screen on '
                   f'{pr.get("off_pick", 0)} of {pr["poss"]}' + (f' and went away from it {pr["reject"]} time{"s" if pr["reject"] != 1 else ""}'
                   + (f' ({pr["reject_note"]})' if pr.get('reject_note') else '') if pr.get('reject') else '') + '. '
                   + '; '.join(f'{x_(w).capitalize()} P&amp;R: {n} possession{"s" if n != 1 else ""}, {pts} point{"s" if pts != 1 else ""} ({x_(note)})'
                               for w, n, pts, note in pr.get('parts') or []) + '.')
    for nm, n, ppp, note in sa.get('breakdowns') or []:   # a play type's Synergy detail, when sent (Transition, Spot Up...)
        out.append(f'Synergy {x_(nm)}: {n} possession{"s" if n != 1 else ""}, {ppp:.3f} PPP ({x_(note)}).')
    dfn = sa.get('defense')   # Synergy's player Defense tab, when sent: what his man scores on him
    if dfn and dfn.get('poss'):
        top = sorted(dfn.get('play_types') or [], key=lambda x: -x['poss'])[:3]
        out.append(f'Synergy defense: he allows {dfn["ppp"]:.3f} PPP on {dfn["poss"]} possessions'
                   + (f' ({ordn(dfn["ppp_rank"])} pctile — {dfn.get("ppp_rating", "")})' if dfn.get('ppp_rank') is not None else '')
                   + (', most often against ' + ', '.join(f'{x_(x["name"])} ({x["poss"]}, {x["ppp"]:.3f} PPP)' for x in top) if top else '') + '.'
                   + (lambda d: f' Shots his man takes: {d["fga"]} FGA, {d["fg_made"]} made; {d["jump_shot_pct_fga"]:.0f}% jumpers'
                      + (f' (catch-and-shoot {d["catch_shoot_fg"]}, off the dribble {d["dribble_jumper_fg"]})' if d.get('catch_shoot_fg') else '')
                      + (f', from three {d["three_pt_fg"]}' if d.get('three_pt_fg') else '') + '.' if d.get('fga') else '')(dfn.get('shot_types') or {}))
    pts = _parse_playtypes(sa.get('scoring_summary'))
    if pts:
        names = {'spotup': 'Spot Up', 'pnr_bh': 'P&amp;R ball handler', 'postup': 'Post-Up', 'iso': 'Isolation', 'transition': 'Transition',
                 'offscreen': 'Off Screen', 'handoff': 'Handoffs', 'cut': 'Cuts', 'roll': 'P&amp;R roll man', 'putback': 'Put Backs'}
        top = sorted(pts.items(), key=lambda kv: -kv[1])[:3]
        out.append('Most-used play types: ' + ', '.join(f'{names[k]} {v}%' for k, v in top) + ' of his possessions.')
    return out

def _roster_pos(c):
    """{name: listed position} from the team's typed-in roster (once per report), for players without a box-score one."""
    if not hasattr(c, '_rpos'):
        import synergy_roles
        c._rpos = synergy_roles.roster_positions(c.team, c.season)
    return c._rpos

def _bpm_role(c, name):
    """BPM 2.0's offensive role (1 creator - 5 receiver) and position (1 PG - 5 C) for a player, from
    internal_data/ccc_bpm_<season>.json (compute_ccc_bpm.py); None without one."""
    if not hasattr(c, '_bpmrole'):
        import re as _re
        key = lambda n: _re.sub(r'[^a-z0-9]+', '', (n or '').lower())
        c._bpmkey, c._bpmrole = key, {}
        path = os.path.join(HERE, 'internal_data', f'ccc_bpm_{c.season.replace("-", "_")}.json')
        if os.path.exists(path):
            for r in json.load(open(path)).get('players', []):
                if r.get('team') == c.team and r.get('creation_role') is not None:
                    c._bpmrole[key(r.get('player'))] = (r['creation_role'], r.get('position_scale'))
    return c._bpmrole.get(c._bpmkey(name))

def bpm_role_text(role):
    """BPM 2.0's offensive role (1 creator - 5 receiver) or position (1 PG - 5 C), one decimal."""
    return f'{float(role):.1f}'

def syn_rows(c, p):
    """The Moorpark report's Synergy rows under a player's header: archetypes and play-type mix, the left-hand driver flag,
    the shot profile strip, and the written scouting notes from the export."""
    sa = SYNP(c, p)
    if not sa: return []
    avg, tot, adv = A(p), p['totals'], ADV(c, p)
    pos = c.pos.get(p['name']) or sa.get('pos') or ''
    import pbp_creation, synergy_roles
    cre = pbp_creation.player(c.season, c.team, p['name'])   # who creates his shots (play-by-play, 2026-27 on)
    out = []
    cells = [Paragraph(f'<b>Synergy Archetype:</b>  {synergy_archetype(pos, sa, tot, avg.get("AST", 0), adv, _roster_pos(c).get(p['name']), cre) or '—'}', S(8.5, False, GOLD))]
    br = _bpm_role(c, p['name'])
    if br:
        if br[1] is not None: cells.append(Paragraph(f'<b>BPM Position:</b>  {bpm_role_text(br[1])}  <font size="7" color="#8b95a3">1 = point guard, 5 = center</font>', S(8.5, False, GOLD)))
        cells.append(Paragraph(f'<b>BPM Role:</b>  {bpm_role_text(br[0])}  <font size="7" color="#8b95a3">1 = creator, 5 = receiver</font>', S(8.5, False, GOLD)))
    bi = bball_index_archetype(pos, adv, tot, sa)
    if bi: cells.append(Paragraph(f'<b>bball-index Archetype:</b>  {bi}', S(8.5, False, colors.HexColor('#6fa8ff'))))
    if sa.get('scoring_summary'): cells.append(P(x_(sa['scoring_summary']), S(7.5, False, colors.HexColor('#aab8d0')), 'note'))
    if synergy_roles.creation_line(cre): cells.append(P(x_(synergy_roles.creation_line(cre)), S(7.5, False, colors.HexColor('#aab8d0')), 'note'))
    t = Table([[x] for x in cells], colWidths=[7.5 * inch])
    t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#0d1a2e')), ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                           ('LEFTPADDING', (0, 0), (-1, -1), 10), ('RIGHTPADDING', (0, 0), (-1, -1), 10), ('BOX', (0, 0), (-1, -1), 0.5, BLUE)]))
    out.append(t)
    dd = sa.get('drive_direction')
    if dd:   # flagged only for LEFT-dominant drivers (right is the norm): 55%+ of 10+ left/right drives
        lp = dd.get('drives_left_poss', dd.get('spot_up_left_poss', 0) + dd.get('iso_left_poss', 0))
        rp = dd.get('drives_right_poss', dd.get('spot_up_right_poss', 0) + dd.get('iso_right_poss', 0))
        mid = dd.get('drives_straight_poss', 0); dt = lp + rp
        if dt >= 10 and lp > rp and lp / dt >= 0.55:
            lppp = dd.get('drives_left_ppp', dd.get('spot_up_left_ppp', 0)) or 0; rppp = dd.get('drives_right_ppp', dd.get('spot_up_right_ppp', 0)) or 0
            eff = '  He is also more efficient going left.' if lppp > rppp + 0.05 else '  He is less efficient going left.' if rppp > lppp + 0.05 else ''
            note = dd.get('scouting_note', '')
            TEXT.append(('note', note))
            ft = (f'<b>&#9668; LEFT-HAND DOMINANT DRIVER &mdash;</b>  Of his directional drives, {round(lp / dt * 100)}% go left ({lp} left vs {rp} right'
                  f'{f", {mid} middle" if mid else ""}).' + eff + (f'<br/><i>{x_(note)}</i>' if note else ''))
            r = Table([[Paragraph(ft, S(8, False, colors.HexColor('#ffd54f')))]], colWidths=[7.5 * inch])
            r.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#2a1500')), ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                                   ('LEFTPADDING', (0, 0), (-1, -1), 10), ('RIGHTPADDING', (0, 0), (-1, -1), 10), ('BOX', (0, 0), (-1, -1), 0.8, colors.HexColor('#e8a000'))]))
            out.append(r)
    st = sa.get('shot_types')
    if st:
        TEAL, TEAL_DK, TEAL_BD = colors.HexColor('#b2dfdb'), colors.HexColor('#001a18'), colors.HexColor('#26a69a')
        labs = [f'AT RIM ({st["at_rim_att"]} att)' if st.get('at_rim_att') else 'AT RIM', 'CATCH & SHOOT', 'DRIB. JUMPER',
                f'3-PT ({st["three_pt_att"]} att)' if st.get('three_pt_att') else '3-PT']
        vals = [(st.get(f'{k}_fg_pct'), st.get(f'{k}_pps_rating', '')) for k, _ in SHOTS]   # None: no attempts of that kind ("—")
        inner = Table([[Paragraph(l, S(6.5, True, TEAL, TA_CENTER)) for l in labs],
                       [Paragraph((f'<b>{v:.1f}%</b>  <font color="#b2dfdb">{r_}</font>' if v is not None else '<b>—</b>'), S(8.5, False, WHITE, TA_CENTER)) for v, r_ in vals]], colWidths=[1.875 * inch] * 4)
        inner.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), TEAL_DK), ('INNERGRID', (0, 0), (-1, -1), 0.3, TEAL_BD), ('BOX', (0, 0), (-1, -1), 0.5, TEAL_BD),
                                   ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4), ('LEFTPADDING', (0, 0), (-1, -1), 4),
                                   ('RIGHTPADDING', (0, 0), (-1, -1), 4), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE')]))
        out.append(inner)
        if st.get('scouting_note'):
            TEXT.append(('note', st['scouting_note']))
            n = Table([[Paragraph(f'<i>{x_(st["scouting_note"])}</i>', S(7.5, False, TEAL))]], colWidths=[7.5 * inch])
            n.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), TEAL_DK), ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                                   ('LEFTPADDING', (0, 0), (-1, -1), 10), ('RIGHTPADDING', (0, 0), (-1, -1), 10), ('BOX', (0, 0), (-1, -1), 0.5, TEAL_BD)]))
            out.append(n)
    return out

# ═══════════════════════════════════════════════════════════════════════════════════════
# MATCHUP SUGGESTIONS — Moorpark's defenders against their rotation
# ═══════════════════════════════════════════════════════════════════════════════════════
MATCH_BOARDS = {'all': 'overall_player_defensive', 'spot': 'spot_up_player_defensive',
                'pnr': 'pr_ball_handler_player_defensive', 'post': 'post_up_player_defensive'}
MATCH_K = 10   # possessions of board average blended into a defender's PPP (small samples pull toward the state)

def _match_actions(c, p):
    """{category: weight} for what he does on offense: his Synergy play types when there's a page, else his labels."""
    sa = SYNP(c, p)
    pt = _parse_playtypes(sa.get('scoring_summary')) if sa else {}
    if pt:
        g = lambda *k: sum(pt.get(x, 0) for x in k)
        w = {'spot': g('spotup', 'offscreen', 'handoff'), 'pnr': g('pnr_bh', 'iso'), 'post': g('postup'), 'rim': g('cut', 'roll', 'putback')}
        src = 'Synergy: ' + ', '.join(f'{v:.0f}% {k}' for k, v in sorted(((n, pt[k]) for k, n in
              (('spotup', 'spot-up'), ('offscreen', 'off screen'), ('pnr_bh', 'P&R'), ('iso', 'iso'), ('postup', 'post-up'), ('cut', 'cut'),
               ('handoff', 'handoff'), ('putback', 'putback'), ('transition', 'transition')) if pt.get(k)), key=lambda x: -x[1])[:3])
    else:
        L = set(c.labels.get(p['name'], []))
        w = {'spot': 40 * bool(L & {'Shooter', 'Elite shooter', '3PT heavy', 'Avg 3PT'}),
             'pnr': 40 * bool(L & {'Floor general', 'Passer', 'Go-to', 'Star', 'Scorer', 'Drives left', 'Drives right'}),
             'post': 40 * bool(L & {'Post scorer', 'Interior scorer'}), 'rim': 40 * bool(L & {'Finisher', 'Slasher', 'Off. rebounder'})}
        src = 'labels: ' + (', '.join(sorted(L & {'Shooter', 'Elite shooter', '3PT heavy', 'Floor general', 'Passer', 'Go-to', 'Star', 'Scorer',
                                                   'Post scorer', 'Interior scorer', 'Finisher', 'Slasher', 'Drives left', 'Drives right'})) or 'none')
    if not any(w.values()): w['all'] = 1
    return w, src

def _assign(cost, names, cap=2, repeat=0.05):
    """The lowest total cost with each defender used at most cap times (a second use costs repeat more, so assignments
    spread across the roster): exact search over the defenders' use counts."""
    from functools import lru_cache
    n = len(names)
    @lru_cache(maxsize=None)
    def go(i, used):
        if i == len(cost): return 0.0, ()
        best = (float('inf'), ())
        for k in range(n):
            u = used[k]
            if u >= cap: continue
            nu = used[:k] + (u + 1,) + used[k + 1:]
            sub = go(i + 1, nu)
            v = cost[i][k] + repeat * u + sub[0]
            if v < best[0]: best = (v, (k,) + sub[1])
        return best
    return {i: names[k] for i, k in enumerate(go(0, (0,) * n)[1])}

def page_matchups(c):
    """Moorpark's defenders ranked against each rotation player: points per possession each defender allows on the
    actions that player runs most (Synergy's Spot Up / P&R Ball Handler / Post-Up player-defense leaderboards, else his
    overall defense), blended toward the board's average by MATCH_K possessions, plus a size penalty when the defender
    gives up height on post / rim players (or is much bigger against a perimeter player)."""
    import export_ratings as er
    tag = c.season.replace('-', '_')
    words = lambda n: frozenset(re.sub(r'[^a-z ]', ' ', str(n).lower()).split())
    boards = {}
    for k, key in MATCH_BOARDS.items():
        pth = os.path.join(HERE, 'internal_data', 'synergy_leaderboards', tag, key + '.json')
        rows = [r for r in (jload(pth).get('rows') if os.path.exists(pth) else []) if r.get('PPP') is not None and r.get('Poss')]
        lg = sum(r['PPP'] * r['Poss'] for r in rows) / max(1, sum(r['Poss'] for r in rows)) if rows else 0.85
        boards[k] = (lg, {words(r['Player']): r for r in rows if r.get('Team') == 'Moorpark'})
    try:
        rosters = er.leaderboard_tables()[0]
        mrows = (rosters.get('Moorpark') or {}).get('players') or []
    except Exception:
        mrows = []
    import season_rosters
    from ccc_config import fix_player_name
    hts = {words(fix_player_name(r['name'])): _parse_height_in(r.get('ht', '')) for r in season_rosters.load(c.season).get('Moorpark', [])}
    D = [r for r in mrows if (r.get('min_pct') or 0) >= 20 or ((r.get('gp') or 0) >= 1 and (r.get('mpg') or 0) >= 12)]
    if not D or not c.rotation: return []
    def ppp(d, k):
        lg, b = boards[k]; r = b.get(words(d['name']))
        if r: return (r['PPP'] * r['Poss'] + lg * MATCH_K) / (r['Poss'] + MATCH_K), r['Poss'], r['PPP']
        lg0, b0 = boards['all']; r0 = b0.get(words(d['name']))
        if r0: return (r0['PPP'] * r0['Poss'] + lg0 * MATCH_K) / (r0['Poss'] + MATCH_K) * (lg / lg0 if lg0 else 1), 0, None
        return lg, 0, None
    rows_out, plan = [], []
    for p in sorted(c.rotation, key=lambda p: -(A(p).get('MIN', 0) or 0))[:9]:
        w, src = _match_actions(c, p)
        tot = sum(w.values()) or 1
        oh = c.height.get(p['name'], 0)
        inside = (w.get('post', 0) + w.get('rim', 0)) / tot
        perim = (w.get('spot', 0) + w.get('pnr', 0)) / tot
        scored = []
        for d in D:
            dh = hts.get(words(d['name']), 0)
            sc = sum(wt * ppp(d, 'all' if k == 'rim' else k)[0] for k, wt in w.items()) / tot
            if oh and dh:
                gap = oh - dh
                if gap > 2: sc += 0.06 * (gap - 2) * (0.3 + inside)   # 11/12: 0.02 put a 6'1" guard on a 6'8" post scorer
                if gap < -4: sc += 0.01 * (-gap - 4) * perim
            scored.append((sc, d, dh))
        scored.sort(key=lambda x: x[0])
        plan.append((p, w, src, oh, scored))
    # One primary assignment per defender (the best total fit: linear_sum_assignment on the scores), so the best
    # defender isn't put on everyone; the next best is the best other defender for that player.
    names = [d['name'] for d in D]
    cost = [[next(sc for sc, d, _ in sc_ if d['name'] == n) for n in names] for _, _, _, _, sc_ in plan]
    pick = _assign(cost, names)
    LAB = {'spot': 'spot-up', 'pnr': 'P&amp;R / iso', 'post': 'post-up', 'rim': 'cuts / rim', 'all': 'overall'}
    def reasons(p, w, oh, d, dh):
        """(why, why not) for this defender on this player: numbers only."""
        pro, con, seen = [], [], set()
        tot = sum(w.values()) or 1
        for k, wt in sorted(w.items(), key=lambda x: -x[1]):
            if wt / tot < 0.15: continue
            bk = 'all' if k == 'rim' else k
            lg, b = boards[bk]
            r = b.get(words(d['name']))
            if r is None and bk != 'all':
                r0 = boards['all'][1].get(words(d['name']))
                if r0 and 'all' not in seen:
                    seen.add('all')
                    (pro if r0['PPP'] <= boards['all'][0] else con).append(
                        f'overall {r0["PPP"]:.2f} PPP allowed on {r0["Poss"]} (state {boards["all"][0]:.2f}; no {LAB[k]} data)')
                continue
            if r is None or bk in seen: continue
            seen.add(bk)
            txt = f'{LAB[k] if bk != "all" else "overall"} {r["PPP"]:.2f} PPP allowed on {r["Poss"]} (state {lg:.2f})'
            (pro if r['PPP'] <= lg else con).append(txt)
            if r['Poss'] < 10: con.append(f'small sample on {LAB[k] if bk != "all" else "overall"} ({r["Poss"]} poss)')
        if not any(boards[k][1].get(words(d['name'])) for k in boards):
            con.append('no Synergy defense yet (state average used)')
        if oh and dh:
            gap = oh - dh
            if gap > 2: con.append(f'gives up {gap} in ({_fmt_height(dh)} vs {_fmt_height(oh)})')
            elif gap < -4 and (w.get('spot', 0) + w.get('pnr', 0)) / tot >= 0.5: con.append(f'{-gap} in bigger against a perimeter player')
            elif abs(gap) <= 2 and (w.get('post', 0) + w.get('rim', 0)) / tot >= 0.25: pro.append(f'size match ({_fmt_height(dh)} vs {_fmt_height(oh)})')
            elif gap < 0 and (w.get('post', 0) + w.get('rim', 0)) / tot >= 0.25: pro.append(f'{-gap} in taller')
        fc = d.get('fc_per_40')
        if fc is not None and fc >= 5: con.append(f'{fc:.1f} fouls per 40')
        stl = d.get('stl_pct')
        if stl is not None and stl >= 3 and (w.get('pnr', 0) + w.get('spot', 0)) / tot >= 0.4: pro.append(f'steal rate {stl:.1f}%')
        return pro, con
    def cell(rank, p, w, oh, x):
        sc, d, dh = x
        pro, con = reasons(p, w, oh, d, dh)
        h = f'<b>{rank}. {x_(d["name"])}</b>' + (f' · {_fmt_height(dh)}' if dh else '')
        h += ''.join(f'<br/><font size="7" color="#1e7b34">+ {t}</font>' for t in pro[:3])
        h += ''.join(f'<br/><font size="7" color="#b3261e">− {t}</font>' for t in con[:3])
        return Paragraph(h, S(8))
    for i, (p, w, src, oh, scored) in enumerate(plan):
        best = next((x for x in scored if x[1]['name'] == pick.get(i)), scored[0])
        others = [x for x in scored if x is not best][:2]
        num = c.num.get(p['name'])
        rows_out.append([Paragraph(f'<b>{"#" + str(num) + " " if num else ""}{x_(p["name"])}</b>'
                                   + (f' · {_fmt_height(oh)}' if oh else '') + f'<br/><font size="7" color="#555555">{x_(src)}</font>', S(8))]
                        + [cell(k + 1, p, w, oh, x) for k, x in enumerate([best] + others)] + [''] * (2 - len(others)))
    e = section('Matchup Suggestions', 'Moorpark defenders ranked against each rotation player: the points per possession each defender '
                'allows on the actions that player runs most (Synergy player-defense leaderboards: Spot Up, P&R Ball Handler, Post-Up; '
                'else overall), pulled toward the state average on small samples, with a size adjustment for post and rim players. '
                'Three options each: + why (green), \u2212 why not (red).')
    t = Table([[Paragraph(h, S(8, True, WHITE)) for h in (f'{c.abbr} PLAYER · WHAT HE RUNS', '1. SUGGESTED', '2. OPTION', '3. OPTION')]] + rows_out,
              colWidths=[1.8 * inch, 1.9 * inch, 1.9 * inch, 1.9 * inch], repeatRows=1)
    t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), TH_BG), ('ROWBACKGROUNDS', (0, 1), (-1, -1), [WHITE, ALT]),
        ('INNERGRID', (0, 0), (-1, -1), 0.3, MGRAY), ('BOX', (0, 0), (-1, -1), 0.5, TH_BG), ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4), ('LEFTPADDING', (0, 0), (-1, -1), 5)]))
    e += [t, Spacer(1, 6)]
    thin = [d['name'] for d in D if not boards['all'][1].get(words(d['name']))]
    note = (f'Moorpark defenders on Synergy’s player-defense boards: ' + ', '.join(sorted({r['Player'] for k in boards for r in boards[k][1].values()}) or ['none'])
            + '. ' + (f'No Synergy defense yet for {", ".join(thin)} (state average used).' if thin else ''))
    e += [P(x_(note), S(7.5, color=MID), 'keys'), PageBreak()]
    return e

# ═══════════════════════════════════════════════════════════════════════════════════════
# PLAYER PROFILES
# ═══════════════════════════════════════════════════════════════════════════════════════
def narrative(c, p, idx):
    """The written profile: who he is in the offense, then each part of his game that stands out statewide."""
    avg, tot, adv = A(p), p['totals'], ADV(c, p)
    name, T = p['name'], c.team
    mpg, gp, ppg = avg.get('MIN', 0), avg.get('games', 0), avg.get('PTS', 0)
    usage = adv.get('usage_pct', 0)
    box = box_rates(tot, c.me['pace'] if c.min_ok else 0, c.box_lg)
    by_pts = rot_by(c, lambda q: A(q).get('PTS', 0)); prank = by_pts.index(p) + 1
    s = []
    pr, pn = pool_rank(c.all_players, 'ppg', ppg)
    mn = mins(c, p)
    if prank == 1: s.append(f'{name} is {T}’s leading scorer: {ppg:.1f} PPG (#{pr}/{pn} statewide){mn} ({gp} GP).')
    elif prank == 2: s.append(f'{name} is {T}’s second-leading scorer: {ppg:.1f} PPG (#{pr}/{pn} statewide){mn} ({gp} GP).')
    else: s.append(f'{name} averages {ppg:.1f} PPG (#{pr}/{pn} statewide){mn} ({gp} GP), #{prank} in scoring among {T}’s rotation players.')
    lab = c.labels.get(name) or []
    good, weak = [l for l in lab if l not in WEAK_LABELS], [l for l in lab if l in WEAK_LABELS]
    if lab:
        s.append('; '.join(filter(None, ['Labels: ' + ', '.join(f'<b>{l}</b>' for l in good) if good else '',
                                         ('weak spots: ' if good else 'Weak-spot labels: ') + ', '.join(f'<b>{l}</b>' for l in weak) if weak else ''])) + '.')
    for x in (getattr(c, 'status', None) or {}).get(name, []):
        s.append(f'<b>{x["l"]}</b>: {x["why"]}')
    rpg, apg = avg.get('REB', 0), avg.get('AST', 0)
    if not c.min_ok:   # no rates on these teams: the per-game lines and their state ranks stand in
        rr, rn = pool_rank(c.all_players, 'rpg', rpg); ar_, an = pool_rank(c.all_players, 'apg', apg)
        s.append(f'He adds {rpg:.1f} RPG (#{rr}/{rn}) and {apg:.1f} APG (#{ar_}/{an}); {avg.get("STL", 0):.1f} steals and {avg.get("TO", 0):.1f} turnovers a game.')
    if usage: s.append(f'He uses {usage:.1f}% of {T}’s possessions while on the floor ({kenpom_player_role(usage, mpg)[0]}).')
    ts = adv.get('ts_pct', 0)
    if ts and mpg >= 12:
        r, n = pool_rank(c.adv_players, 'ts_pct', ts); s.append(f'TS% {ts:.1f}% (#{r}/{n}) — {tw(r, n)} shooting efficiency among qualified players.')
        rel = [f'{lab} {box[k]:+.1f} (#{r}/{n})' for k, lab in (('rts', 'rTS%'), ('tsadd', 'TSAdd/100')) if box.get(k) is not None
               for r, n in [pool_rank(c.adv_players, k, box[k])] if n]
        if rel: s.append('Against a league-average shooter: ' + ', '.join(rel) + '.')
    tpa, tpp = avg.get('3PA', 0), avg.get('3P%', 0)
    if tpa >= 1.0:
        r, n = pool_rank(c.all_players, 'tpp', tpp, True, lambda q: q.get('tpa', 0) >= 2) if tpa >= 2 else (0, 0)
        s.append(f'He shoots {tpp:.1f}% on {tpa:.1f} 3PA a game' + (f' (#{r}/{n} among players with 2+ 3PA a game, {tw(r, n)}).' if r else '.'))
        tr = []
        if tpa >= 2 and box.get('tp_rts') is not None:
            r, n = pool_rank(c.all_players, 'tp_rts', box['tp_rts'], True, lambda q: q.get('tpa', 0) >= 2); tr.append(f'3P rTS% {box["tp_rts"]:+.1f} (#{r}/{n})')
        if box.get('tpr') is not None:
            r, n = pool_rank(c.all_players, 'tpr', box['tpr'], True, lambda q: q.get('fga', 0) >= 2); tr.append(f'3PR {box["tpr"]:.1f}% of his shots from three (#{r}/{n})')
        if tr: s.append('; '.join(tr) + '.')
    elif tot.get('3PA', 0) <= 3: s.append(f'He has taken {tot.get("3PA", 0)} three-point attempt{"s" if tot.get("3PA", 0) != 1 else ""} {"so far this season" if c.ongoing else "all season"}.')
    twoa = tot.get('FGA', 0) - tot.get('3PA', 0)
    if twoa >= 40:
        twop = (tot.get('FGM', 0) - tot.get('3PM', 0)) / twoa * 100; r, n = pool_rank(c.all_players, 'twop', twop, True, lambda q: q.get('fga', 0) >= 5)
        s.append(f'Two-point FG%: {twop:.1f}% (#{r}/{n}) on {twoa / max(gp, 1):.1f} attempts a game.')
    fta, ftp = avg.get('FTA', 0), avg.get('FT%', 0)
    if fta >= 1.0: s.append(f'At the line: {ftp:.1f}% on {fta:.1f} FTA a game.')
    if mpg >= 12:
        for key, lab, word in (('oreb_pct', 'OREB%', 'offensive rebounding'), ('dreb_pct', 'DREB%', 'defensive rebounding'),
                               ('ast_rate', 'AST Rate', 'playmaking'), ('stl_pct', 'STL%', 'steals'), ('blk_pct', 'BLK%', 'shot-blocking')):
            v = adv.get(key, 0)
            if v > 0:
                r, n = pool_rank(c.adv_players, key, v)
                if n and r <= 0.25 * n: s.append(f'{lab} {v:.1f}% (#{r}/{n}) — top {max(1, round(100 * r / n))}% statewide in {word}.')
        for key, lab, word in (('shots100', 'SHOTS/100', 'shot volume'), ('stl100', 'STL/100', 'steals'), ('blk100', 'BLK/100', 'shot-blocking')):
            v = box.get(key) or 0
            if v > 0:
                r, n = pool_rank(c.adv_players, key, v)
                if n and r <= 0.25 * n: s.append(f'{lab} {v:.1f} (#{r}/{n}) — top {max(1, round(100 * r / n))}% statewide in {word} per 100 possessions.')
        tv = adv.get('tov_pct', 0)
        if tv > 0:
            r, n = pool_rank(c.adv_players, 'tov_pct', tv, False)
            if r >= 0.8 * n: s.append(f'TOV% {tv:.1f}% (#{r}/{n}) — among the highest turnover rates statewide.')
            elif r <= 0.2 * n: s.append(f'TOV% {tv:.1f}% (#{r}/{n}) — among the lowest turnover rates statewide.')
    s += syn_sentences(c, p)
    pf40 = 40 * tot.get('PF', 0) / max(tot.get('MIN', 1), 1) if c.min_ok else 0
    if pf40 >= 5.0: s.append(f'Fouls: {avg.get("PF", 0):.1f} PF a game in {mpg:.1f} MPG ({pf40:.1f} per 40 minutes).')
    if gp < 0.8 * c.n_games: s.append(f'Played in {gp} of {c.n_games} team games.')
    return ' '.join(s)

# The Synergy leaderboards (internal_data/synergy_leaderboards/<season>/, statewide exports): each player card lists
# the boards he's on, with possessions, PPP, FG% and his rank by PPP on that board (defense: fewest points allowed).
SYN_BOARD_SHOW = [("at_rim_player_offensive", "At Rim"), ("around_basket_player_offensive", "Around Basket"),
                  ("post_ups_player_offensive", "Post Ups"), ("short_17_player_offensive", "Short (<17 ft)"),
                  ("medium_17_to_3_point_line_player_offensive", "Mid (17 ft to 3PT)"),
                  ("long_3_point_jump_shots_player_offensive", "Long 3"), ("catch_and_shoot_player_offensive", "Catch & Shoot"),
                  ("all_jump_shots_off_the_dribble_player_offensive", "Off-Dribble Jumpers"),
                  ("overall_player_defensive", "Defense (PPP allowed)")]
_SYN_BOARDS = {}
def syn_boards(season):
    if season not in _SYN_BOARDS:
        d = os.path.join(HERE, 'internal_data', 'synergy_leaderboards', season.replace('-', '_'))
        out = {}
        for key, label in SYN_BOARD_SHOW:
            p = os.path.join(d, key + '.json')
            if os.path.exists(p):
                b = jload(p)
                rows = [r for r in b.get('rows') or [] if r.get('PPP') is not None and r.get('Poss')]
                out[key] = (label, b.get('as_of'), rows)
        _SYN_BOARDS[season] = out
    return _SYN_BOARDS[season]

SYN_PROSE = {"at_rim_player_offensive": "at the rim", "around_basket_player_offensive": "around the basket",
             "post_ups_player_offensive": "post-ups", "short_17_player_offensive": "short jumpers (inside 17 feet)",
             "medium_17_to_3_point_line_player_offensive": "mid-range jumpers (17 feet to the arc)",
             "long_3_point_jump_shots_player_offensive": "long threes", "catch_and_shoot_player_offensive": "catch-and-shoot jumpers",
             "all_jump_shots_off_the_dribble_player_offensive": "jumpers off the dribble"}

def syn_board_sentence(c, name):
    """One sentence on what he does most by Synergy's leaderboards: his two offensive boards with the most possessions
    (Around Basket left out when At Rim is one of them), each with possessions, PPP and rank on the board; '' if none."""
    B = syn_boards(c.season)
    want = set(re.sub(r'[^a-z ]', ' ', name.lower()).split())
    mine, asof = [], None
    for key, (label, ao, rows) in B.items():
        if key not in SYN_PROSE: continue
        me = next((r for r in rows if r.get('Team') == c.team and set(re.sub(r'[^a-z ]', ' ', str(r.get('Player', '')).lower()).split()) == want), None)
        if me:
            mine.append((me['Poss'], key, me, 1 + sum(1 for r in rows if r['PPP'] > me['PPP']), len(rows)))
            asof = asof or ao
    mine.sort(key=lambda x: -x[0])
    if any(k == 'at_rim_player_offensive' for _, k, *_ in mine[:2]):
        mine = [m for m in mine if m[1] != 'around_basket_player_offensive']
    top = mine[:2]
    if not top: return ''
    part = lambda m: f'{SYN_PROSE[m[1]]} ({m[0]} possessions, {m[2]["PPP"]:.2f} PPP, #{m[3]} of {m[4]} statewide)'
    when = f' (as of {int(asof[5:7])}/{int(asof[8:10])})' if asof and len(asof) >= 10 else ''
    if len(top) == 1:
        return f'On Synergy’s leaderboards{when}, his most-used shot type is {part(top[0])}.'
    return f'On Synergy’s leaderboards{when}, his most-used shot types are {part(top[0])} and {part(top[1])}.'

def player_card(c, p):
    avg, tot, adv = A(p), p['totals'], ADV(c, p)
    name, gp, mpg = p['name'], avg.get('games', 0), avg.get('MIN', 0)
    pos_code = c.pos.get(name, '—'); pos_name = POS_FULL.get(pos_code, '')
    usage = adv.get('usage_pct', 0); role_lbl, role_hex = kenpom_player_role(usage, mpg)
    est = c.plyr_adv.get(name, {}) if not c.min_ok else {}   # minute-free estimates (update_advanced_analytics)
    role_s = (f'<font color="{role_hex}"><b>{role_lbl}</b></font>  ' if c.min_ok
              else f'<font color="#aab8d0"><b>{est["role_est"]}</b> (est)</font>  ' if est.get('role_est') else '')
    poss_s = f'  <font color="#ffd700">{usage:.1f}% poss</font>' if c.min_ok else ''
    if not c.min_ok and est.get('usage_est') is not None:
        poss_s = f'  <font color="#ffd700">{est["usage_est"]:.1f}% poss</font> <font color="#aab8d0">(est)</font>'
    io, idr = adv.get('ind_ortg', 0), adv.get('ind_drtg', 0); inet = io - idr
    net_c = '#34a853' if inet > 5 else '#e74c3c' if inet < -5 else '#aab8d0'
    ht = c.height.get(name, 0); ht_s = f' · {_fmt_height(ht)}' if ht else ''
    pos_tail = ' · ' + pos_name if pos_name else ''
    num = c.num.get(name); name_h = f'#{num} {name}' if num else name
    lab_line = header_labels(c, name)
    hdr = Table([[Paragraph(f'<b>{name_h}</b>' + (f'<br/><font size="7.5">{lab_line}</font>' if lab_line else ''), S(11, True, WHITE, leading=13)),
                  Paragraph(f'{role_s}<font color="#aab8d0">{pos_code}{ht_s}'
                            f'{pos_tail}</font>{poss_s}', S(8, False, GOLD, TA_CENTER)),
                  Paragraph(f'<font color="#aab8d0">{gp} GP · ' + (f'{tot.get("GS", 0)} GS · ' if any('GS' in (q.get('totals') or {}) for q in c.rotation) else '') + (f'{mpg:.1f} MPG' if c.min_ok else 'minutes not kept') + '</font>' + (f'<br/><font color="#aab8d0">ORtg</font> <b>{io:.1f}</b>  '
                            f'<font color="#aab8d0">DRtg</font> <b>{idr:.1f}</b>  <font color="{net_c}"><b>Net {inet:+.1f}</b></font>' if io > 0
                            else f'<br/><font color="#aab8d0">ORtg (est)</font> <b>{adv["ind_ortg_est"]:.1f}</b>' + (f'  <font color="#aab8d0">TO% (est)</font> <b>{est["tov_pct"]:.1f}</b>' if est.get('tov_pct') is not None else '') if not c.min_ok and adv.get('ind_ortg_est') else ''),
                            S(8, False, WHITE, TA_RIGHT))]], colWidths=[2.9 * inch, 2.5 * inch, 2.1 * inch])
    hdr.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), DARK), ('TOPPADDING', (0, 0), (-1, -1), 8), ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ('LEFTPADDING', (0, 0), (-1, -1), 8), ('RIGHTPADDING', (0, 0), (-1, -1), 8), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE')]))
    sr = syn_rows(c, p)
    if not sr:   # no Synergy page: BPM Role still shows (it comes from the box score), in the same strip
        br = _bpm_role(c, name)
        if br:
            t = Table(([[Paragraph(f'<b>BPM Position:</b>  {bpm_role_text(br[1])}  <font size="7" color="#8b95a3">1 = point guard, 5 = center</font>', S(8.5, False, GOLD))]] if br[1] is not None else []) + [[Paragraph(f'<b>BPM Role:</b>  {bpm_role_text(br[0])}  <font size="7" color="#8b95a3">1 = creator, 5 = receiver</font>', S(8.5, False, GOLD))]],
                      colWidths=[7.5 * inch])
            t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#0d1a2e')), ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                                   ('LEFTPADDING', (0, 0), (-1, -1), 10), ('RIGHTPADDING', (0, 0), (-1, -1), 10), ('BOX', (0, 0), (-1, -1), 0.5, BLUE)]))
            sr = [t]
    items = [hdr] + sr
    txt = narrative(c, p, 0)
    sb = syn_board_sentence(c, name)
    if sb: txt += ' ' + sb
    top100 = get_top100(c, avg, adv, tot, mpg)
    if top100: txt += ' Ranks top 100 statewide in ' + ', '.join(f'<b>{l} {v:.1f}{u}</b> (#{r}/{n})' for l, v, u, r, n in top100) + '.'
    items.append(Spacer(1, 4))   # a little air between the shot strip and the profile text
    items.append(P(txt, S(8.5, space_after=3), 'player:' + name))
    if mpg >= 12 and io > 0:
        twoa = tot.get('FGA', 0) - tot.get('3PA', 0); twop = round((tot.get('FGM', 0) - tot.get('3PM', 0)) / twoa * 100, 1) if twoa > 0 else 0.0
        ar = lambda k, v, hb=True: (lambda r, n: f'#{r}/{n}' if v > 0 and n else '—')(*pool_rank(c.adv_players, k, v, hb))
        items.append(Paragraph(
            f'Ind ORtg {io:.1f} ({ar("ind_ortg", io)}) · Ind DRtg {idr:.1f} ({ar("ind_drtg", idr, False)}) · %Poss {usage:.1f}% · '
            f'AST Rate {adv.get("ast_rate", 0):.1f}% ({ar("ast_rate", adv.get("ast_rate", 0))}) · TOV% {adv.get("tov_pct", 0):.1f}% ({ar("tov_pct", adv.get("tov_pct", 0), False)}) · '
            f'OREB% {adv.get("oreb_pct", 0):.1f}% ({ar("oreb_pct", adv.get("oreb_pct", 0))}) · DREB% {adv.get("dreb_pct", 0):.1f}% ({ar("dreb_pct", adv.get("dreb_pct", 0))}) · '
            f'STL% {adv.get("stl_pct", 0):.1f}% ({ar("stl_pct", adv.get("stl_pct", 0))}) · BLK% {adv.get("blk_pct", 0):.1f}% ({ar("blk_pct", adv.get("blk_pct", 0))}) · '
            f'FT Rate {adv.get("ft_rate", 0):.2f} · 2P% {twop:.1f}% ({ar("twop", twop)}) · 3P% {avg.get("3P%", 0):.1f}% ({ar("tpp", avg.get("3P%", 0))}) · '
            f'FT% {avg.get("FT%", 0):.1f}% ({ar("ftp", avg.get("FT%", 0))})', S(7.5, italic=True, color=colors.HexColor('#aab8d0'), space_after=3)))
    sv = lambda v, l: Paragraph(f'<b>{v}</b><br/><font size="7">{l}</font>', S(13, False, DARK, TA_CENTER))
    strip = Table([[sv(f'{avg.get("PTS", 0):.1f}', 'PPG'), sv(f'{avg.get("REB", 0):.1f}', 'RPG'), sv(f'{avg.get("AST", 0):.1f}', 'APG'),
                    sv(f'{avg.get("STL", 0):.1f}', 'SPG'), sv(f'{avg.get("BLK", 0):.1f}', 'BPG'), sv(f'{avg.get("TO", 0):.1f}', 'TO/G'),
                    sv(f'{adv.get("efg_pct", 0):.1f}%', 'eFG%'), sv(f'{avg.get("3P%", 0):.1f}%', f'3P% ({avg.get("3PA", 0):.1f}/G)'),
                    sv(f'{avg.get("FT%", 0):.1f}%', 'FT%'), sv(f'{adv.get("ts_pct", 0):.1f}%', 'TS%')]], colWidths=[0.75 * inch] * 10)
    strip.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), LGRAY), ('INNERGRID', (0, 0), (-1, -1), 0.3, MGRAY), ('BOX', (0, 0), (-1, -1), 0.5, MGRAY),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6)]))
    items.append(strip)
    parts = []
    for key, val, lab, hb in (('ppg', avg.get('PTS', 0), 'PPG', True), ('apg', avg.get('AST', 0), 'APG', True), ('ts_pct', adv.get('ts_pct', 0), 'TS%', True),
                              ('tpp', avg.get('3P%', 0), '3P%', True), ('tov_pct', adv.get('tov_pct', 0), 'TOV%', False)):
        if val > 0: r, n = pool_rank(c.all_players, key, val, hb); parts.append(f'{lab} #{r}/{n}')
    items.append(Paragraph(f'State context ({len(c.all_players)} players, Min% >10%): ' + ' · '.join(parts), S(7.5, italic=True, color=MID, space_after=4)))
    return KeepTogether(items + [Spacer(1, 10)])

def page_players(c):
    e = section(f'Player Profiles — {c.team} Rotation',
                (f'All rotation players ({ROT_MPG:.0f}+ MPG in {round(100 * ROT_GP_SHARE)}%+ of games), sorted by share of the team\u2019s possessions used (%Poss \u00d7 minutes).' if c.min_ok else
                 f'All rotation players (4+ PPG or 3+ RPG in {round(100 * ROT_GP_SHARE)}%+ of games; {c.team}’s box scores don’t keep reliable minutes), '
                 f'sorted by points.'))
    e += [player_card(c, p) for p in c.rotation]
    if c.gone:
        e.append(P('<b>Not in the last ' + str(GONE_GAMES) + ' games</b> (not profiled): ' + '; '.join(
            f'{p["name"]} — {A(p)["PTS"]:.1f} PPG{mins(c, p)} over {A(p)["games"]} games, last played {c.last_date[p["name"]]}' for p in c.gone) + '.',
            S(8.5, color=MID, space_after=6)))
    e.append(PageBreak())
    return e

# ═══════════════════════════════════════════════════════════════════════════════════════
# SITUATIONS + QUADRANTS + LOSSES
# ═══════════════════════════════════════════════════════════════════════════════════════
def page_situations(c):
    e, T, G = [], c.team, c.games
    e += section('Season Performance & Situational Analysis', f'How {T} performs by game type, opponent quality, and quadrant.')
    home = [g for g in G if g['location'] == 'Home']; away = [g for g in G if g['location'] == 'Away']; neut = [g for g in G if g['location'] == 'Neutral']
    conf = [g for g in G if g.get('is_conference')]; nconf = [g for g in G if not g.get('is_conference')]
    good = [g for g in G if g['opp_net'] is not None and g['opp_net'] > 0]; close = [g for g in G if abs(g['margin']) <= 8]
    early, late = G[:c.half], G[c.half:]
    worst_conf = sorted([g for g in conf if g['result'] == 'L'], key=lambda g: g['net'])[:1]
    for sp in [('OVERALL', rec(G), avg_net(G), f'{c.rec_all} overall record'), ('HOME', rec(home), avg_net(home), 'Home record'),
               ('AWAY', rec(away), avg_net(away), 'Away record'), ('NEUTRAL', rec(neut), avg_net(neut), 'Neutral-site record'),
               ('CONFERENCE', rec(conf), avg_net(conf), f'{c.conf}' + (f'; worst loss {worst_conf[0]["opponent"]} {worst_conf[0]["date"]}' if worst_conf else '')),
               ('NON-CONFERENCE', rec(nconf), avg_net(nconf), 'Non-conference record'),
               ('vs. QUALITY OPPS (net > 0)', rec(good), avg_net(good), f'{len(good)} games vs. opponents with positive net rating'),
               (f'FIRST HALF (G1-{len(early)})', rec(early), avg_net(early), f'Games 1-{len(early)}') if len(G) >= ARC_MIN_GAMES else
               ('FIRST HALF', '0-0', 0, f'Shown from game {ARC_MIN_GAMES}'),
               (f'SECOND HALF (G{len(early) + 1}-{len(G)})', rec(late), avg_net(late), f'Games {len(early) + 1}-{len(G)}') if len(G) >= ARC_MIN_GAMES else
               ('SECOND HALF', '0-0', 0, f'Shown from game {ARC_MIN_GAMES}'),
               ('CLOSE GAMES (≤8 pts)', rec(close), avg_net(close), f'{len(close)} games decided by 8 or fewer points')]:
        e += [splits_box(*sp), Spacer(1, 3)]
    e.append(Spacer(1, 10))
    e.append(Paragraph('<b>Quadrant Records (NCAA-style, scaled for 100 CCCAA teams)</b>', S(9, True, BLUE, space_after=3)))
    e.append(Paragraph('Q1A = elite (top ~4%). Q1 = top-tier (top ~9%). Q2 = strong (top ~21%). Q3 = adequate (top ~45%). Q4 = lower-tier. '
                       'Location-adjusted thresholds.', S(8, False, MID, space_after=4)))
    qr, qg = c.quad_rec, c.quad_games
    q1 = qg['Q1A'] + qg['Q1']; q12 = q1 + qg['Q2']
    q1w, q1l = qr['Q1A'][0] + qr['Q1'][0], qr['Q1A'][1] + qr['Q1'][1]; q12w, q12l = q1w + qr['Q2'][0], q1l + qr['Q2'][1]
    for ql, wr, lg, ex in [('Q1A (Elite — Top 4%)', f'{qr["Q1A"][0]}-{qr["Q1A"][1]}', qg['Q1A'], f'{len(qg["Q1A"])} game(s) vs elite opponents'),
                           ('Q1 (Top-Tier, incl. Q1A)', f'{q1w}-{q1l}', q1, f'{len(q1)} game(s) vs top-tier opponents'),
                           ('Q2 (Strong — Top 21%)', f'{qr["Q2"][0]}-{qr["Q2"][1]}', qg['Q2'], f'{len(qg["Q2"])} game(s) vs strong opponents'),
                           ('Q1+Q2 Combined', f'{q12w}-{q12l}', q12, f'{len(q12)} game(s) vs Q1 or Q2 opponents'),
                           ('Q3 (Adequate — Top 45%)', f'{qr["Q3"][0]}-{qr["Q3"][1]}', qg['Q3'], f'{len(qg["Q3"])} game(s) vs adequate opponents'),
                           ('Q4 (Lower-Tier)', f'{qr["Q4"][0]}-{qr["Q4"][1]}', qg['Q4'], f'{len(qg["Q4"])} game(s) vs lower-tier opponents')]:
        e += [splits_box(ql, wr, avg_net(lg), ex), Spacer(1, 3)]
    bad = sorted([g for g in qg['Q3'] + qg['Q4'] if g['result'] == 'L'], key=lambda g: g['opp_rank'])
    e.append(Spacer(1, 8))
    wl = lambda w, l: f'{w}-{l}' if w + l else '\u2014'   # no games in that quad yet
    e.append(P(f'<b>Quad Summary:</b> ' + (f'{T} {"is" if c.ongoing else "went"} <b>{wl(q1w, q1l)} in Q1 games</b> and <b>{wl(q12w, q12l)} in Q1+Q2 combined</b>{" so far" if c.ongoing else ""}. '
               if q12w + q12l else f'{T} has not played a Q1 or Q2 game{" yet" if c.ongoing else ""}. ') +
               f'Q3 record: {wl(*qr["Q3"])}. Q4 record: {wl(*qr["Q4"])}.'
               + (' Losses to Q3/Q4 opponents: ' + ', '.join(f'{g["opponent"]} (net rank #{g["opp_rank"]}, {g["date"]})' for g in bad) + '.' if bad else
                  ' No losses to Q3 or Q4 opponents.'), S(9, space_after=8)))
    losses = sorted([g for g in G if g['result'] == 'L'], key=lambda g: g['net'])
    head = section(f"{T}'s {len(losses)} Losses") + [Paragraph(f"{T}'s losses, sorted by {T} net rating:", S(9, False, MID, space_after=4))]
    lr = [['DATE', 'OPPONENT', 'SCORE', 'LOCATION', f'{c.abbr} NET', 'OPP NET RANK']] + [
        [g['date'], g['opponent'], f"{g['team_score']}-{g['opponent_score']}", g['location'], f"{g['net']:+.1f}",
         f"#{c.net_ranks.get(g.get('canonical_opponent', g['opponent']), '?')}"] for g in losses]
    lt = Table(lr, colWidths=[0.9 * inch, 2.0 * inch, 0.8 * inch, 0.8 * inch, 1.0 * inch, 2.0 * inch], repeatRows=1)
    lt.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), TH_BG), ('TEXTCOLOR', (0, 0), (-1, 0), WHITE), ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 8), ('ALIGN', (0, 0), (-1, -1), 'CENTER'), ('ALIGN', (1, 1), (1, -1), 'LEFT'),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [WHITE, ALT]), ('INNERGRID', (0, 0), (-1, -1), 0.3, MGRAY), ('BOX', (0, 0), (-1, -1), 0.5, TH_BG),
        ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4), ('LEFTPADDING', (0, 0), (-1, -1), 4), ('RIGHTPADDING', (0, 0), (-1, -1), 4)]))
    if not losses:   # no table for none
        e += [KeepTogether(head + [Paragraph('No losses so far.' if c.ongoing else 'No losses.', S(9, space_after=8))]), PageBreak()]
    else:
        e += [KeepTogether(head + [lt]), PageBreak()]
    return e

# ═══════════════════════════════════════════════════════════════════════════════════════
# HEAD-TO-HEAD + STRENGTHS / VULNERABILITIES + KEYS TO VICTORY
# ═══════════════════════════════════════════════════════════════════════════════════════
TEAM_FACTS = [  # key, label, unit, what it means (strength / vulnerability wording comes from the rank)
    ('ortg', 'Offensive rating', '', 'points per 100 possessions'), ('drtg', 'Defensive rating', '', 'points allowed per 100 possessions'),
    ('efg_pct', 'Shooting (eFG%)', '%', 'effective FG%'), ('ts_pct', 'True shooting', '%', 'TS%'),
    ('opp_efg_pct', 'Shooting suppression (Opp eFG%)', '%', 'opponent eFG%'), ('tov_pct', 'Ball security (TOV%)', '%', 'turnovers per possession'),
    ('opp_tov_pct', 'Turnover generation (Opp TOV%)', '%', 'opponent turnovers per possession'), ('oreb_pct', 'Offensive rebounding', '%', 'OREB%'),
    ('dreb_pct', 'Defensive rebounding', '%', 'DREB%'), ('ft_rate', 'Getting to the line (FT Rate)', '', 'FTA per FGA'),
    ('opp_ft_rate', 'Fouling (Opp FT Rate)', '', 'opponent FTA per FGA'), ('fc_per_40', 'Foul discipline (PF/G)', '', 'team fouls a game')]

def page_scouting_guide(c):
    e, T, me, mp = [], c.team, c.me, c.mp
    e += section(f'Head-to-Head: Moorpark vs. {T} {c.season}', f'Every {c.season} meeting, from Moorpark’s perspective.')
    if c.h2h:
        for g in c.h2h:
            loc = {'Away': f'Away (at {T})', 'Home': 'Home (Moorpark)'}.get(g['location'], 'Neutral')
            e.append(P(f'<b>{g["date"]} — {g["result"]} {g["team_score"]}–{g["opponent_score"]}  |  {loc}</b>  |  Moorpark ORTg: {g["ortg"]:.1f}  '
                       f'DRTg: {g["drtg"]:.1f}  Net: {g["ortg"] - g["drtg"]:+.1f}', S(9, space_after=3), 'data'))
        tot_m = sum(g['team_score'] - g['opponent_score'] for g in c.h2h)
        e.append(P(f'<b>Analysis:</b> In {len(c.h2h)} meeting{"s" if len(c.h2h) != 1 else ""}, Moorpark’s ORTg against {T} averaged '
                   f'{sum(g["ortg"] for g in c.h2h) / len(c.h2h):.1f} against {T}’s season DRTg of {c.ta["drtg"]:.1f}, and {T} scored '
                   f'{sum(g["drtg"] for g in c.h2h) / len(c.h2h):.1f} per 100 against Moorpark against their season ORTg of {c.ta["ortg"]:.1f}. '
                   f'Combined margin: {tot_m:+d} for Moorpark.', S(9.5, space_after=10)))
    else:
        e.append(P(f'Moorpark and {T} have not met in {c.season}.', S(9.5, space_after=10)))

    e += section('Scouting Guide — Strengths, Vulnerabilities & Keys to Victory')
    ranked = [(R(c, k), k, lab, u, what) for k, lab, u, what in TEAM_FACTS]
    fact = lambda r, k, lab, u, what: (f'<b>{lab}: {me[k]:.1f}{u} (#{r}/{c.n})</b>', f'{tw(r, c.n).capitalize()} statewide; state average {AVG(c, k)}{u} ({what}).')
    best, worst = sorted(ranked), sorted(ranked, reverse=True)
    # Their four best and four worst team numbers (best = the top of the state, worst = the bottom), never the same one twice.
    strengths = [fact(*x) for x in best[:4] if x[0] <= 50]
    vulns = [fact(*x) for x in worst[:4] if x[0] > 50]
    scorers = rot_by(c, lambda p: A(p).get('PTS', 0))[:2]
    for p in scorers:
        a = A(p); strengths.append((f'<b>{p["name"]}: {a["PTS"]:.1f} PPG, {a.get("REB", 0):.1f} RPG, {a.get("FG%", 0):.1f} FG%</b>',
                                    f'{mins(c, p, "")}{", " if c.min_ok else ""}{a.get("games", 0)} GP; {a.get("3P%", 0):.1f}% on {a.get("3PA", 0):.1f} 3PA a game, {a.get("FT%", 0):.1f}% FT on {a.get("FTA", 0):.1f} FTA.'))
    ft_poor = [p for p in c.rotation if A(p).get('FTA', 0) >= 1.0 and A(p).get('FT%', 100) < 65]
    for p in sorted(ft_poor, key=lambda p: A(p)['FT%'])[:1]:
        vulns.append((f'<b>{p["name"]} FT%: {A(p)["FT%"]:.1f}% on {A(p)["FTA"]:.1f} FTA a game</b>', 'Lowest FT% among rotation players with 1+ FTA a game.'))
    to_hi = rot_by(c, lambda p: A(p).get('TO', 0))[:1]
    for p in to_hi:
        if A(p).get('TO', 0) >= 2.0:
            vulns.append((f'<b>{p["name"]} turnovers: {A(p)["TO"]:.1f} a game (team high)</b>', f'{A(p).get("AST", 0):.1f} assists a game{mins(c, p, "; ")}.'))
    pf_hi = sorted(c.rotation, key=lambda p: -40 * p['totals'].get('PF', 0) / max(p['totals'].get('MIN', 1), 1))[:1]
    for p in pf_hi:
        pf40 = 40 * p['totals'].get('PF', 0) / max(p['totals'].get('MIN', 1), 1)
        if c.min_ok and pf40 >= 4.5: vulns.append((f'<b>{p["name"]} fouls: {A(p).get("PF", 0):.1f} PF a game in {A(p).get("MIN", 0):.1f} MPG</b>',
                                      f'{pf40:.1f} fouls per 40 minutes, the highest rate in the rotation.'))
    n = max(len(strengths), len(vulns))
    strengths += [('', '')] * (n - len(strengths)); vulns += [('', '')] * (n - len(vulns))
    for sk, sv in strengths: TEXT.append(('prose', re.sub(r'<[^>]+>', '', sk + ' ' + sv)))
    for vk, vv in vulns: TEXT.append(('prose', re.sub(r'<[^>]+>', '', vk + ' ' + vv)))
    sv_t = Table([[[Paragraph(sk, S(8.5, True, GREEN_TXT)), Paragraph(sv, S(8))], [Paragraph(vk, S(8.5, True, RED_TXT)), Paragraph(vv, S(8))]]
                  for (sk, sv), (vk, vv) in zip(strengths, vulns)], colWidths=[3.6 * inch, 3.6 * inch])
    sv_t.setStyle(TableStyle([('BACKGROUND', (0, 0), (0, -1), colors.HexColor('#f0fff4')), ('BACKGROUND', (1, 0), (1, -1), colors.HexColor('#fff5f5')),
        ('INNERGRID', (0, 0), (-1, -1), 0.5, MGRAY), ('BOX', (0, 0), (-1, -1), 0.5, BLUE), ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6), ('LEFTPADDING', (0, 0), (-1, -1), 6), ('RIGHTPADDING', (0, 0), (-1, -1), 6), ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
    e += [sv_t, Spacer(1, 14)]

    e += section('Keys to Victory — What Moorpark Must Do')
    keys = []
    for i, p in enumerate(scorers):
        a = A(p)
        keys.append((f'Contain {p["name"]} — {a["PTS"]:.1f} PPG.', f'{"Leading" if i == 0 else "Second-leading"} scorer: {a["PTS"]:.1f} PPG on {a.get("FG%", 0):.1f} FG% '
                     f'{mins(c, p, "in ")}{"; " if c.min_ok else ""}{a.get("3P%", 0):.1f}% on {a.get("3PA", 0):.1f} 3PA a game; {a.get("FT%", 0):.1f}% FT on {a.get("FTA", 0):.1f} FTA a game.'))
    # The four-factor table's eight rows (matchup_rows): their two biggest edges become keys (what Moorpark must fix) and
    # Moorpark's biggest edge the next (what to keep).
    word = {('them', 'eFG%'): 'Contest their shooting', ('them', 'TOV%'): 'Force turnovers', ('them', 'OREB%'): 'End their possessions with the rebound',
            ('them', 'FT Rate'): 'Defend without fouling', ('us', 'eFG%'): 'Shot quality', ('us', 'TOV%'): 'Protect the ball',
            ('us', 'OREB%'): 'Crash the offensive glass', ('us', 'FT Rate'): 'Get to the line'}
    keep = {('them', 'eFG%'): 'Keep their shooting down', ('them', 'TOV%'): 'Keep forcing turnovers', ('them', 'OREB%'): 'Keep winning the defensive glass',
            ('them', 'FT Rate'): 'Keep them off the line', ('us', 'eFG%'): 'Our shooting edge', ('us', 'TOV%'): 'Our ball-security edge',
            ('us', 'OREB%'): 'Our offensive-glass edge', ('us', 'FT Rate'): 'Our free-throw edge'}
    M = matchup_rows(c)
    for r in sorted(M, key=lambda r: -r['their'])[:2]:
        if r['their'] > 0: keys.append((f'{word[(r["side"], r["f"])]} ({r["f"]}).', f'{r["text"]} \u2014 {c.abbr} +{r["their"]:.1f}.'))
    for r in sorted(M, key=lambda r: r['their'])[:1]:
        if r['their'] < 0: keys.append((f'{keep[(r["side"], r["f"])]} ({r["f"]}).', f'{r["text"]} \u2014 Moorpark +{-r["their"]:.1f}.'))
    ft_lo = sorted(ft_poor, key=lambda p: A(p)['FT%'])[:1]
    if ft_lo:
        p = ft_lo[0]; keys.append((f'Late-game free throws: {p["name"]}.', f'{A(p)["FT%"]:.1f}% FT on {A(p)["FTA"]:.1f} FTA a game, the lowest among {T}’s rotation players with 1+ FTA a game.'))
    seen, uniq = set(), []
    for h, b in keys:
        if h not in seen: seen.add(h); uniq.append((h, b))
    blocks = []
    for i, (h, b) in enumerate(uniq[:6], 1):
        TEXT.append(('keys', h + ' ' + b))
        tbl = Table([[Paragraph(f'<b>{i}. {h}</b>', S(9, True, BLUE)), Paragraph(b, S(8.5))]], colWidths=[2.2 * inch, 5.3 * inch])
        tbl.setStyle(TableStyle([('BACKGROUND', (0, 0), (0, 0), ALT), ('BOX', (0, 0), (-1, -1), 0.5, BLUE), ('INNERGRID', (0, 0), (-1, -1), 0.3, MGRAY),
            ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6), ('LEFTPADDING', (0, 0), (-1, -1), 6), ('RIGHTPADDING', (0, 0), (-1, -1), 6),
            ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
        blocks.append([tbl, Spacer(1, 4)])
    c.n_keys = len(uniq[:6])
    for b in blocks[:-1]: e += b
    e.append(KeepTogether((blocks[-1] if blocks else []) + [Spacer(1, 6), P(f'<b>Summary:</b> {T} {"is " + c.rec_all + " so far" if c.ongoing else "finished " + c.rec_all} (Net Rating {sg(c.ta["net_rtg"])}, #{R(c, "net_rtg")}/{c.n} statewide). ORTg {c.ta["ortg"]:.1f} '
               f'(#{R(c, "ortg")}/{c.n}); DRTg {c.ta["drtg"]:.1f} (#{R(c, "drtg")}/{c.n}). Leading scorers: '
               + ', '.join(f'{p["name"]} ({A(p)["PTS"]:.1f} PPG)' for p in scorers) + f'. Moorpark’s offensive benchmark: an ORTg above {T}’s '
               f'season DRTg of {c.ta["drtg"]:.1f}.', S(10, space_after=0))]))
    return e

# ═══════════════════════════════════════════════════════════════════════════════════════
# THE STANDARD: a report that falls short is not written
# ═══════════════════════════════════════════════════════════════════════════════════════
REQUIRED = ['Who Is {T}?', 'Advanced Offense / Defense tables', 'Advanced Analytics: Statewide Context', 'Four Factors Comparison',
            'Player Profiles — {T} Rotation', 'Season Performance & Situational Analysis', "{T}'s {L} Losses",
            'Head-to-Head: Moorpark vs. {T} {S}', 'Scouting Guide — Strengths, Vulnerabilities & Keys to Victory', 'Keys to Victory — What Moorpark Must Do']

def check_report(c):
    probs = []
    L = sum(g['result'] == 'L' for g in c.games)
    for s in REQUIRED + (['Synergy Sports — Play Type Profile'] if c.syn_team else []):
        want = s.format(T=c.team, L=L, S=c.season)
        if want not in SECTIONS: probs.append(f'missing section: {want}')
    # How much data there is never stops a report (they're wanted from the first game): sections without enough show
    # "—"; the counts are printed as notes only.
    thin = []
    if len(c.rotation) < 5: thin.append(f'{len(c.rotation)} rotation players')
    for p in c.rotation:
        txt = next((t for k, t in TEXT if k == 'player:' + p['name']), '')
        if len(re.findall(r'[.!?](?:\s|$)', txt)) < 3: thin.append(f'short profile: {p["name"]}')
    if c.syn_team:
        miss = [p['name'] for p in c.rotation if not SYNP(c, p)]
        if miss: print(f'  note: {c.team} has a Synergy team export but no Synergy player data for: ' + ', '.join(miss))
    if getattr(c, 'n_keys', 0) < 4: thin.append(f'{getattr(c, "n_keys", 0)} keys to victory')
    if len(c.games) < 10: thin.append(f'{len(c.games)} games')
    if thin: print(f'  note: {c.team}: early-season report (' + ', '.join(thin) + ')')
    # Descriptive data only outside the Keys: lint_scouting_prose.py's patterns.
    sys.path.insert(0, HERE)
    import lint_scouting_prose as lint
    for kind, txt in TEXT:
        if kind in ('keys', 'note'): continue   # Keys may direct; the export's written notes are shown as submitted
        low = txt.lower()
        for label, pats in (('directive', lint.DIRECTIVE), ('film', lint.FILM), ('hedge', lint.HEDGE)):
            for pt in pats:
                m = re.search(pt, low)
                if m and not any(w in low[max(0, m.start() - 20):m.end() + 20] for w in lint.SAFE):
                    probs.append(f'{label} language "{m.group(0)}": {txt[:90]}')
    return probs

def next_free(path):
    if not os.path.exists(path): return path
    base, ext = os.path.splitext(path); i = 2
    while os.path.exists(f'{base}_v{i}{ext}'): i += 1
    return f'{base}_v{i}{ext}'

# The tracker's copies (--latest): one current report per team at ../poss/reports/<slug>.pdf, replaced each time, and
# ../poss/reports/index.json {team: {file, edition, generatedAt, season}}; the iPad downloads them and Scout opens them.
# The dated, never-overwritten archive in scouting_reports/ is for reports built by hand.
LATEST_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'poss', 'reports')

def tracker_teams(season):
    """The teams the tracker has files for (Moorpark's schedule + tracker_teams.txt): ../poss/ratings.json teamFiles."""
    try:
        R = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'poss', 'ratings.json')))
    except (OSError, ValueError):
        return []
    return [t for t in (R.get('teamFiles') or {}) if t != 'Moorpark'] if R.get('season') == season else []

def build_latest(teams, season, prune=False):
    os.makedirs(LATEST_DIR, exist_ok=True)
    ip = os.path.join(LATEST_DIR, 'index.json')
    try: index = json.load(open(ip))
    except (OSError, ValueError): index = {}
    # Only this season's reports stay (the tracker shows one season): others leave the index and the folder, and so do
    # teams the tracker no longer has files for (off the schedule and tracker_teams.txt), on every run (12/23/2026:
    # tournament fields we never played stayed in Scout).
    # prune: the teams to keep (the tracker's team files), True = only `teams`
    keepset = set(teams) if prune is True else (prune or None)
    index = {t: e for t, e in index.items() if e.get('season') == season and (keepset is None or t in keepset)}
    done = []
    for t in teams:
        f = f'{slug(t)}.pdf'; p = os.path.join(LATEST_DIR, f)
        tmp = p + '.new'
        if build(t, season, tmp, replace=True):
            os.replace(tmp, p); ed = 'synergy' if LAST_ED[0] == 'synergy' else 'pre_synergy'
            index[t] = {'file': f, 'edition': ed, 'generatedAt': datetime.now().astimezone().isoformat(timespec='seconds'), 'season': season}
            done.append(t)
            # the all-players profiles beside it (every player, any minutes): <slug>_all_players.pdf
            ff = f'{slug(t)}_all_players.pdf'; fp = os.path.join(LATEST_DIR, ff)
            try:
                if build_full(t, season, fp + '.new'):
                    os.replace(fp + '.new', fp); index[t]['full'] = ff
            except Exception as err:
                print(f'  note: {t}: all-players report not written ({err})')
            if os.path.exists(fp + '.new'): os.remove(fp + '.new')
        elif os.path.exists(tmp): os.remove(tmp)
    keep = {e['file'] for e in index.values()} | {e['full'] for e in index.values() if e.get('full')}
    for f in os.listdir(LATEST_DIR):
        if f.endswith('.pdf') and f not in keep: os.remove(os.path.join(LATEST_DIR, f))
    json.dump(index, open(ip, 'w'), indent=1, sort_keys=True)
    print(f'{len(done)} of {len(teams)} tracker reports updated -> {os.path.normpath(LATEST_DIR)}')
    return done

LAST_ED = [None]

def build(team, season, out=None, out_dir=None, replace=False):
    TEXT.clear(); SECTIONS.clear()
    if team == 'Moorpark': sys.exit('Moorpark is the home team: scout an opponent.')
    c = load(team, season)
    story = page_cover(c) + page_profile(c) + page_analytics(c) + page_synergy(c) + page_players(c) + page_situations(c) + page_scouting_guide(c)
    # page_matchups(c) (Matchup Suggestions, before page_players): on hold until more defensive data (11/12)
    probs = check_report(c)
    if probs:
        print(f'{team}: not written — below the report standard:\n  ' + '\n  '.join(probs)); return None
    od = out_dir or OUT_DIR; os.makedirs(od, exist_ok=True)
    # Two editions: pre-Synergy (box scores and leaderboard only) until the team's Synergy export is in internal_data, then
    # Synergy. Different file names, so the Synergy edition never replaces (or is mistaken for) the earlier one.
    ed = 'synergy' if c.syn_team else 'pre_synergy'
    LAST_ED[0] = ed
    path = out if (out and replace) else next_free(out or os.path.join(od, f'{slug(team)}_scouting_report_{season.replace("-", "_")}_{ed}.pdf'))
    today = date.today().strftime('%B ') + str(date.today().day) + date.today().strftime(', %Y')
    def on_page(canvas, doc):
        canvas.saveState(); canvas.setFillColor(c.OPP); canvas.rect(0.5 * inch, 10.32 * inch, 7.5 * inch, 0.28 * inch, fill=1, stroke=0)
        canvas.setFillColor(c.OPP_TXT); canvas.setFont('Helvetica-Bold', 7.5)
        canvas.drawString(0.62 * inch, 10.39 * inch, f'MOORPARK RAIDERS  |  OPPONENT SCOUTING REPORT  |  {team.upper()}  |  ' + season.replace('-', '–')
                          + ('  |  SYNERGY EDITION' if c.syn_team else '  |  PRE-SYNERGY EDITION'))
        canvas.setFont('Helvetica', 7.5); canvas.drawRightString(7.9 * inch, 10.39 * inch, f'Page {doc.page}')
        canvas.setFillColor(MID); canvas.setFont('Helvetica', 6.5)
        canvas.drawCentredString(4.25 * inch, 0.35 * inch, f'Internal Use Only  |  Moorpark Raiders Analytics  |  {today}')
        canvas.restoreState()
    doc = SimpleDocTemplate(path, pagesize=letter, leftMargin=0.5 * inch, rightMargin=0.5 * inch, topMargin=0.72 * inch, bottomMargin=0.55 * inch,
                            title=f'{team} Scouting Report {season}', author='Moorpark Raiders Analytics')
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    print(f'Saved: {path} ({round(os.path.getsize(path) / 1024)} KB, {len(c.rotation)} rotation players, {ed.replace("_", "-")} edition)')
    return path

def build_full(team, season, path):
    """The all-players report (internal, for Moorpark's staff): just the player profiles, every player who has played
    this season, whatever his minutes (the main report profiles the rotation only), sorted by games then points."""
    TEXT.clear(); SECTIONS.clear()
    c = load(team, season)
    allp = [p for p in c.players_raw if (A(p).get('games', 0) or 0) >= 1]
    if not allp: return None
    c.rotation = sorted(allp, key=lambda p: (-(A(p).get('MIN', 0) or 0) if c.min_ok else -(A(p).get('PTS', 0) or 0), -A(p).get('games', 0)))
    e = section(f'All Player Profiles \u2014 {team}',
                f'Every {team} player who has played in {season.replace("-", "\u2013")} ({len(allp)}), whatever his minutes: strengths, '
                'weak spots and numbers for each. Small samples are marked by games and minutes on each card.')
    story = e + [player_card(c, p) for p in c.rotation]
    def on_page(canvas, doc):
        canvas.saveState(); canvas.setFillColor(c.OPP); canvas.rect(0.5 * inch, 10.32 * inch, 7.5 * inch, 0.28 * inch, fill=1, stroke=0)
        canvas.setFillColor(c.OPP_TXT); canvas.setFont('Helvetica-Bold', 7.5)
        canvas.drawString(0.62 * inch, 10.39 * inch, f'MOORPARK RAIDERS  |  ALL PLAYER PROFILES  |  {team.upper()}  |  ' + season.replace('-', '\u2013'))
        canvas.setFont('Helvetica', 7.5); canvas.drawRightString(7.9 * inch, 10.39 * inch, f'Page {doc.page}')
        canvas.setFillColor(MID); canvas.setFont('Helvetica', 6.5)
        canvas.drawCentredString(4.25 * inch, 0.35 * inch, 'Internal Use Only  |  Moorpark Raiders Analytics  |  ' + date.today().strftime('%B ') + str(date.today().day) + date.today().strftime(', %Y'))
        canvas.restoreState()
    doc = SimpleDocTemplate(path, pagesize=letter, leftMargin=0.5 * inch, rightMargin=0.5 * inch, topMargin=0.72 * inch, bottomMargin=0.55 * inch,
                            title=f'{team} All Player Profiles {season}', author='Moorpark Raiders Analytics')
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    print(f'Saved: {path} ({round(os.path.getsize(path) / 1024)} KB, {len(allp)} players, all-players profiles)')
    return path

if __name__ == '__main__':
    ap = argparse.ArgumentParser(description='The standard opponent scouting report (Ventura layout) for any team.')
    ap.add_argument('team', nargs='?'); ap.add_argument('--team', dest='team_opt'); ap.add_argument('--season', default='2025-26')
    ap.add_argument('--out'); ap.add_argument('--out-dir'); ap.add_argument('--list', action='store_true')
    ap.add_argument('--all', action='store_true', help='every team in the season (Moorpark excluded)')
    ap.add_argument('--latest', action='store_true', help="the tracker's copies: every team it has files for (schedule + tracker_teams.txt), "
                    'or only those in --only, written to ../poss/reports/ (replaced each time) with index.json')
    ap.add_argument('--only', nargs='+', help='with --latest: just these teams (scrape.py passes the teams that played)')
    a = ap.parse_args()
    if a.list: list_teams(a.season); sys.exit(0)
    if a.latest:
        if '--season' not in sys.argv:   # the tracker's copies are always its season
            from ccc_config import TRACKER_SEASON; a.season = TRACKER_SEASON
        T = tracker_teams(a.season)
        keep = set(T)   # every run (--only too) drops reports for teams the tracker no longer has files for
        if a.only: T = [t for t in T if t in set(a.only)]
        build_latest(T, a.season, prune=keep); sys.exit(0)
    if a.all:
        root = stats_root(a.season)
        teams = sorted(t for cf in os.listdir(root) if os.path.isdir(os.path.join(root, cf)) for t in os.listdir(os.path.join(root, cf))
                       if t != 'Moorpark' and os.path.exists(os.path.join(root, cf, t, 'advanced_analytics.json')))
        done = [t for t in teams if build(t, a.season, None, a.out_dir)]
        print(f'{len(done)} of {len(teams)} reports written'); sys.exit(0 if len(done) == len(teams) else 1)
    t = a.team_opt or a.team
    if not t: ap.error('name a team (or --list)')
    sys.exit(0 if build(t, a.season, a.out) else 1)
