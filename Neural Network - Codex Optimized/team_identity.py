"""Team Identity card for the leaderboard team page (current season only).

build_identity(players, teams, season) -> {team: card dict}, embedded as TEAM_IDENTITY and drawn by
__tdIdentityCard in generate_leaderboard.py under the True Shot Battle card. Everything is read from what the
build already has: the team rows and player rows that go into the page, the season's rosters (heights),
"<season> Team Statistics/*/*/player_stats.json" (who leads each stat) and internal_data/ccc_bpm_<season>.json.
See PIPELINE_NOTES.md "Team Identity" for the rules.
"""
import collections
import glob
import json
import re
import statistics as st
from pathlib import Path

import numpy as np


def _ordn(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _ftin(x):
    x = round(x)
    return f"{x // 12}'{x % 12}\""


# stat key -> (team field, higher is "more", text)
ST = {'tpa': ('tpa_pct', 1, '{:.1f}% of shots are threes'), 'tpp': ('tpp', 1, '{:.1f}% from three'),
      'twop': ('twop', 1, '{:.1f}% inside the arc'), 'ftp': ('ftp', 1, '{:.1f}% at the line'),
      'ftr': ('adj_ft_rate', 1, 'free-throw rate {:.1f}'), 'tov': ('adj_tov_pct', 0, '{:.1f}% turnover rate'),
      'orb': ('adj_oreb_pct', 1, '{:.1f}% of its misses rebounded'), 'ast': ('ast_pct', 1, '{:.1f}% of baskets assisted'),
      'atov': ('ast_tov', 1, '{:.2f} assists per turnover'), 'pace': ('tempo', 1, '{:.1f} possessions a game'),
      'oefg': ('adj_opp_efg_pct', 0, 'opponents {:.1f} eFG%'),
      'otpp': ('opp_tpp_s', 0, 'opponents {:.1f}% from three (luck-adjusted)'),
      'otpa': ('opp_tpa_pct', 0, 'opponents take {:.1f}% threes'), 'otwo': ('opp_twop', 0, 'opponents {:.1f}% inside the arc'),
      'blk': ('blk_pct', 1, 'blocks {:.1f}% of shots'), 'stl': ('stl_pct', 1, 'steals on {:.1f}% of possessions'),
      'otov': ('adj_opp_tov_pct', 1, 'forces turnovers on {:.1f}%'), 'drb': ('adj_dreb_pct', 1, '{:.1f}% of defensive rebounds'),
      'oftr': ('adj_opp_ft_rate', 0, 'opponent free-throw rate {:.1f}'), 'oast': ('opp_ast_pct', 0, 'opponents assisted on {:.1f}%'),
      'bench': ('bench_pct', 1, 'bench scores {:.1f}% of points')}
STYLE = {'tpa', 'pace', 'ast', 'otpa', 'oast', 'bench'}
# identities: (stat, toward good / more)
OFF = {'Pace and Space': [('pace', 1), ('tpa', 1)], 'Three-Point Shooters': [('tpa', 1), ('tpp', 1)],
       'Inside Attack': [('tpa', 0), ('twop', 1)], 'Glass Crashers': [('orb', 1), ('tpa', 0)],
       'Motion Offense': [('ast', 1), ('atov', 1)], 'Free-Throw Line Team': [('ftr', 1), ('ftp', 1)],
       'Ball Control': [('tov', 1), ('pace', 0)]}
DEF = {'Full-Court Pressure': [('stl', 1), ('otov', 1), ('pace', 1)], 'Half-Court Pressure': [('stl', 1), ('otov', 1), ('pace', 0)],
       'Gamblers': [('stl', 1), ('oftr', 0)], 'Paint Protectors': [('blk', 1), ('otwo', 1)], 'Big Defense': [('blk', 1), ('drb', 1)],
       'Perimeter Lockdown': [('otpa', 1), ('otpp', 1)], 'One-and-Done': [('drb', 1), ('oftr', 1)],
       'Contain and Contest': [('oast', 1), ('oefg', 1)], 'Grind Defense': [('pace', 0), ('oefg', 1)]}
PAIR_MIN = {'off': 0.5, 'def': 2 / 3}   # a defensive style needs both stats in the top third of the state
SINGLE_O = {'tpp': 'Shooters', 'twop': 'Finishers', 'ftp': 'Free-Throw Shooters', 'ftr': 'Downhill Attackers',
            'tov': 'Ball Control', 'orb': 'Glass Crashers', 'ast': 'Ball Movers'}
SINGLE_D = {'oefg': 'Shot Contesters', 'otpp': 'Perimeter Defense', 'otwo': 'Paint Defense', 'blk': 'Shot Blockers',
            'stl': 'Ball Hawks', 'otov': 'Turnover Forcers', 'drb': 'Glass Cleaners', 'oast': 'Limits Assists'}
# strengths / weaknesses, ordered by how much each separates the bottom quarter of the state
Q_O = ['tpp', 'twop', 'tov', 'atov', 'orb', 'ftp', 'ftr']
Q_D = ['drb', 'otwo', 'oefg', 'oast', 'blk', 'stl', 'otov']
GOOD = {'tpp': 'Sharpshooting', 'twop': 'Finishes inside', 'ftp': 'Makes free throws', 'ftr': 'Gets to the line',
        'tov': 'Takes care of the ball', 'orb': 'Offensive rebounding', 'atov': 'Assists over turnovers',
        'oefg': 'Contests shots', 'otwo': 'Protects the paint', 'blk': 'Shot-blocking', 'stl': 'Steals',
        'otov': 'Forces turnovers', 'drb': 'Defensive glass', 'oast': 'Limits assists'}
BAD = {'tpp': 'Poor 3-point shooting', 'twop': 'Poor finishing inside', 'ftp': 'Poor free-throw shooting',
       'ftr': 'Rarely gets to the line', 'tov': 'Turnover-prone', 'orb': 'Weak on the offensive glass',
       'atov': 'Few assists per turnover', 'oefg': 'Gives up good shots', 'otwo': 'Soft inside', 'blk': 'No rim protection',
       'stl': 'Few steals', 'otov': 'Forces few turnovers', 'drb': 'Weak on the defensive glass',
       'oast': 'Opponents assisted a lot'}
STAT_WORD = {'PTS': 'points', '3PA': 'threes', 'OREB': 'offensive rebounds', 'DREB': 'defensive rebounds', 'BLK': 'blocks',
             'STL': 'steals', 'AST': 'assists', 'FTA': 'free throws'}
DRIVER = {'tpa': '3PA', 'tpp': '3PA', 'orb': 'OREB', 'drb': 'DREB', 'blk': 'BLK', 'otwo': 'BLK', 'stl': 'STL', 'otov': 'STL',
          'ast': 'AST', 'atov': 'AST', 'ftr': 'FTA', 'ftp': 'FTA', 'twop': 'PTS'}


def _tier(u, m):
    """The user's possession tiers (by %Poss; under 10% of minutes is a Benchwarmer)."""
    if (m or 0) < 10:
        return 'Benchwarmer'
    return ('Go-to-guys' if u > 28 else 'Major Contributor' if u >= 24 else 'Significant Contributor' if u >= 20
            else 'Role Players' if u >= 16 else 'Limited Roles' if u >= 12 else 'Nearly Invisible')


def _grade(r):
    return ('Elite' if r <= 10 else 'Very good' if r <= 25 else 'Good' if r <= 40 else 'Average' if r <= 60
            else 'Below average' if r <= 80 else 'Poor')


def _heights(season, T):
    norm = lambda s: re.sub(r'[^a-z]', '', s.lower())
    out = {}
    for f in glob.glob(f'{season} Team Statistics/*/*/player_stats.json'):
        team = f.split('/')[-2]
        rf = glob.glob(f'{season} Rosters/*/{team}/roster.json')
        if team not in T or not rf:
            continue
        R = json.load(open(rf[0]))
        adj = R.get('height_adjustment_in') or 0
        H = {}
        for p in R.get('players', []):
            if p.get('height_in'):
                H[norm(p.get('first', '') + p.get('last', ''))] = p['height_in'] + adj
                H.setdefault(norm(p.get('last', '')), p['height_in'] + adj)
        P = json.load(open(f))['players']
        g = max((p['totals'].get('games') or 0) for p in P) if P else 0
        if not g:
            continue
        totmin = sum(p['totals'].get('MIN') or 0 for p in P)
        real = 190 * g * 0.85 <= totmin <= 215 * g
        rows = []
        for p in P:
            h = H.get(norm(p['name'])) or H.get(norm(p['name'].split()[-1])) if p['name'].split() else None
            w = (p['totals'].get('MIN') or 0) if real else (p['totals'].get('PTS', 0) + p['totals'].get('REB', 0)
                                                           + p['totals'].get('games', 0) * 2)
            rows.append((h, w))
        known = [(h, w) for h, w in rows if h and w > 0]
        allw = sum(w for _, w in rows if w > 0)
        if not known or sum(w for _, w in known) < 0.6 * allw:
            continue
        rot = sorted([r for r in rows if r[0]], key=lambda r: -r[1])[:8]
        out[team] = {'mw': sum(h * w for h, w in known) / sum(w for _, w in known),
                     'front': st.mean(sorted([r[0] for r in rot], reverse=True)[:3])}
    return out


def _leaders(season, T):
    out = {}
    for f in glob.glob(f'{season} Team Statistics/*/*/player_stats.json'):
        team = f.split('/')[-2]
        if team not in T:
            continue
        Pl = [q for q in json.load(open(f))['players'] if q['totals'].get('games')]
        if not Pl:
            continue
        lead, share = {}, {}
        for s in ('3PA', 'OREB', 'DREB', 'BLK', 'STL', 'AST', 'FTA', 'PTS'):
            tot = sum(q['totals'].get(s, 0) or 0 for q in Pl) or 1
            q = max(Pl, key=lambda q: q['totals'].get(s, 0) or 0)
            lead[s] = (q['name'], 100 * (q['totals'].get(s, 0) or 0) / tot)
            share[s] = {q['name']: 100 * (q['totals'].get(s, 0) or 0) / tot for q in Pl}
        out[team] = {'lead': lead, 'share': share}
    return out


def _roles(players, T):
    """Per team: every player with a %Poss (tier), the regulars, and the approach."""
    def val(r):
        if not r.get('fm'):
            return r.get('usage_pct'), r.get('ind_ortg'), r.get('porp'), False
        return r.get('usg_est'), r.get('ortg_est'), r.get('porp_est'), True

    by = collections.defaultdict(list)
    for r in players:
        by[r.get('school')].append(r)
    out = {}
    for sch, L in by.items():
        if sch not in T:
            continue
        g = max((r.get('gp') or 0) for r in L) or 1
        roster, regs = [], []
        top7 = sorted([x for x in L if (x.get('gp') or 0) >= g / 2], key=lambda x: -(x.get('ppg') or 0))[:7]
        for r in L:
            u, o, pr, est = val(r)
            if u is None or not (r.get('gp') or 0):
                continue
            m = r.get('min_pct')
            roster.append([r['name'], _tier(u, m), round(u, 1), round(o or 0, 1), round(pr, 2) if pr is not None else None, round(m, 1) if m is not None else None,
                           None if est or r.get('usg_pct') is None else round(r['usg_pct'], 1)])
            if o is None or pr is None:
                continue
            regular = (m or 0) >= 40 if not est else r in top7
            if regular:
                regs.append({'name': r['name'], 'u': u, 'o': o, 'pr': pr, 'est': est,
                             'pshare': u * min(m or 0, 100) / 100 if not est else None})
        roster.sort(key=lambda x: -(x[5] or 0))
        if not regs:
            continue
        regs.sort(key=lambda r: -r['pr'])
        goto = [r for r in regs if r['u'] > 28 and r['o'] >= 100]
        helpers = [r for r in regs if r not in goto and ((r['u'] >= 20 and r['o'] >= 107) or (r['u'] < 20 and r['o'] >= 114.7))]
        options = [r for r in regs if r['u'] >= 22 and r['o'] >= 103]
        contrib = [r for r in regs if r['pr'] >= 1.3]
        ps = sorted([r['pshare'] for r in regs if r['pshare'] is not None], reverse=True)
        poss2 = sum(ps[:2]) if len(ps) >= 2 else None
        if goto and len(helpers) >= 2:
            a = 'Go-To Guy + Efficient Cast'
        elif goto and len(helpers) == 1:
            a = 'Go-To Guy + Sidekick'
        elif goto:
            a = 'Go-To Guy, No Help'
        elif len(options) >= 3:
            a = 'Big Three'
        elif len(options) == 2:
            a = 'Big Two'
        elif len(contrib) >= 4 and max(r['u'] for r in regs) < 25:
            a = 'Balanced'
        elif poss2 is not None and poss2 >= 40:
            a = 'Top-Heavy'
        elif not options:
            a = 'No Reliable Scorer'
        else:
            a = 'Lead Scorer + Committee'
        reg_names = {r['name'] for r in regs}
        who = sorted([r for r in roster if r[0] in reg_names and r[2] >= 20], key=lambda r: -r[2]) \
            or sorted([r for r in roster if r[0] in reg_names], key=lambda r: -r[2])[:2]
        mod = 'Top-heavy' if poss2 and poss2 >= 36 else 'Spread' if poss2 and poss2 <= 27 else ''
        out[sch] = {'name': a, 'mod': mod, 'modtxt': f"top two use {poss2:.1f}% of team possessions" if poss2 else '',
                    'who': [[r[1], r[0], r[2], r[3]] for r in who[:3]], 'est': regs[0]['est'], 'roster': roster,
                    'regs': regs}
    return out


def build_identity(players, teams, season='2026-27'):
    T = {t['team']: dict(t) for t in teams if t.get('team')}
    need = [v[0] for k, v in ST.items() if k != 'otpp'] + ['opp_tpp', 'net_rtg', 'ortg', 'drtg']
    T = {k: t for k, t in T.items() if all(isinstance(t.get(f), (int, float)) for f in need)}
    if len(T) < 20:
        return {}
    N = len(T)
    lg3 = st.mean(t['opp_tpp'] for t in T.values())
    for t in T.values():
        t['opp_tpp_s'] = lg3 + 0.5 * (t['opp_tpp'] - lg3)   # opponent 3P% behaves like luck: pulled halfway in
    cols = {k: [x[k] for x in T.values()] for k in {v[0] for v in ST.values()} | {'ortg', 'drtg'}}

    def P(t, k, hi):
        v, x = cols[k], t[k]
        b = sum(1 for y in v if (y < x if hi else y > x))
        e = sum(1 for y in v if y == x)
        return (b + 0.5 * (e - 1)) / (len(v) - 1)

    def R(t, k, hi):
        return 1 + sum(1 for y in cols[k] if (y > t[k] if hi else y < t[k]))

    def p(t, s, good=True):
        k, hi, _ = ST[s]
        return P(t, k, bool(hi) == good)

    def rank_txt(t, s, good):
        k, hi, fmt = ST[s]
        if p(t, s, good) < 0.5:
            good = not good
        r = R(t, k, bool(hi) == good)
        word = ('most' if good else 'fewest') if s in STYLE else ('best' if good else 'worst')
        if s == 'pace':
            word = 'fastest' if good else 'slowest'
        if s in ('otpa', 'oast'):
            word = 'fewest' if good else 'most'
        if s == 'bench':
            word = 'largest' if good else 'smallest'
        return fmt.format(t[k]) + f" ({_ordn(r)}-{word})"

    H = _heights(season, T)
    LD = _leaders(season, T)
    RO = _roles(players, T)
    hk = [k for k in T if k in H]
    SIZE = {}
    if len(hk) >= 20:
        for s in ('orb', 'drb', 'blk', 'otwo'):
            x = np.array([H[k]['front'] for k in hk])
            y = np.array([T[k][ST[s][0]] for k in hk])
            m, c = np.polyfit(x, y, 1)
            res = {k: T[k][ST[s][0]] - (m * H[k]['front'] + c) for k in hk}
            SIZE[s] = (res, float(np.std(list(res.values()))), (m, c))

    # trend and consistency: opponent-adjusted game margins, last 10 vs the rest
    TR = {}
    for k, t in T.items():
        v = []
        for g in t.get('game_ratings') or []:
            o = g.get('canonical_opponent')
            if not g.get('in_system') or o not in T or g.get('ortg') is None or g.get('drtg') is None:
                continue
            v.append(((g['ortg'] - g['drtg']) + T[o]['net_rtg'] + {'Home': -1.5, 'Away': 1.5}.get(g.get('location'), 0), g))
        if len(v) < 8:
            continue
        y = np.array([a for a, _ in v])
        x = np.arange(len(y))
        m, c = np.polyfit(x, y, 1)
        last = v[-10:] if len(v) >= 14 else v[len(v) // 2:]
        first = v[:len(v) - len(last)]

        def mean(L, f):
            a = [f(g) for _, g in L if f(g) is not None]
            return st.mean(a) if len(a) >= max(3, len(L) // 2) else None
        ch = []
        for lab, f, th, good in (('Turnover rate', lambda g: g.get('o_tov'), 3, -1),
                                 ('Opponent eFG%', lambda g: g.get('d_efg'), 4, -1),
                                 ('Pace', lambda g: g.get('pace'), 3, 0),
                                 ('Share of shots that are threes',
                                  lambda g: 100 * g['g_3pa'] / g['g_fga'] if g.get('g_3pa') is not None and g.get('g_fga') else None, 6, 0)):
            a, b = mean(first, f), mean(last, f)
            if a is not None and b is not None and abs(b - a) >= th:
                ch.append([lab, round(a, 1), round(b, 1), good])
        TR[k] = {'d': st.mean(a for a, _ in last) - st.mean(a for a, _ in first), 'nf': len(first), 'nl': len(last),
                 'sd': float(np.std(y - (m * x + c))), 'ch': ch}
    sds = sorted(t['sd'] for t in TR.values())

    # talent vs effort
    TE, cut = {}, None
    bpm_path = Path(f"internal_data/ccc_bpm_{season.replace('-', '_')}.json")
    if bpm_path.exists() and SIZE:
        top = collections.defaultdict(list)
        for q in json.load(open(bpm_path)).get('players', []):
            if (q.get('min_pct') or 0) >= 25 and q.get('adj_pts_per100') is not None:
                top[q.get('team')].append(q['adj_pts_per100'])
        tk = [k for k in hk if len(top.get(k, [])) >= 3]
        if len(tk) >= 20:
            z = lambda v: (np.array(v, dtype=float) - np.mean(v)) / (np.std(v) or 1)
            talent = (z([H[k]['mw'] for k in tk]) + z([T[k]['ftp'] for k in tk])
                      + z([np.mean(sorted(top[k], reverse=True)[:3]) for k in tk])) / 3
            effort = (z([SIZE['drb'][0][k] for k in tk]) + z([SIZE['orb'][0][k] for k in tk])
                      + z([T[k]['stl_pct'] for k in tk]) + z([-T[k]['opp_ast_pct'] for k in tk])) / 4
            net = np.array([T[k]['net_rtg'] for k in tk])
            m, c = np.polyfit(talent, net, 1)
            under = net - (m * talent + c)
            TE = {k: {'t': talent[i], 'e': effort[i], 'u': under[i], 'tr': 1 + int(sum(talent > talent[i])),
                      'er': 1 + int(sum(effort > effort[i])), 'n': len(tk)} for i, k in enumerate(tk)}
            cut = (np.percentile(talent, 60), np.percentile(talent, 40), np.percentile(effort, 35), np.percentile(effort, 65))

    ast_rank = {k: 1 + sum(1 for y in cols['ast_pct'] if y < T[k]['ast_pct']) for k in T}
    out = {}
    for k, t in T.items():
        def side(D, SINGLE, Q, rk, which):
            sc = []
            for n, comp in D.items():
                ps = [p(t, s, bool(d)) for s, d in comp]
                if min(ps) >= PAIR_MIN[which]:
                    sc.append((st.mean(ps), n))
            if sc:
                s, n = max(sc)
                comp = D[n]
            else:
                s, s1 = max((p(t, x, True), x) for x in SINGLE)
                n = SINGLE[s1] if s >= 0.5 else 'No Standout'
                comp = [(s1, 1)]
            word = 'Strong' if s >= 0.8 else 'Leans' if s >= 0.65 else 'Slight'
            ids = [c for c, d_ in comp if d_]   # who drives it: only stats the team does a lot of
            return {'name': n, 'word': word if n != 'No Standout' else '',
                    'why': [('best trait: ' if n == 'No Standout' else '') + rank_txt(t, s_, bool(d)) for s_, d in comp],
                    'grade': _grade(rk), 'rank': _ordn(rk), 'comp': ids,
                    'good': [[GOOD[s_], rank_txt(t, s_, True)] for s_ in Q if p(t, s_, True) >= 0.8][:4],
                    'bad': [[BAD[s_], rank_txt(t, s_, False)] for s_ in Q if p(t, s_, False) >= 0.8][:3]}
        o = side(OFF, SINGLE_O, Q_O, R(t, 'ortg', 1), 'off')
        d = side(DEF, SINGLE_D, Q_D, R(t, 'drtg', 0), 'def')
        d['style'] = [['Fouls a lot', rank_txt(t, 'oftr', False)]] if p(t, 'oftr', False) >= 0.8 else []
        ld = LD.get(k)
        if ld:
            for sd_ in (o, d):
                for s_ in sd_['comp']:
                    if s_ in DRIVER:
                        nm, shr = ld['lead'][DRIVER[s_]]
                        sd_['driver'] = [nm, f"{shr:.0f}% of the team's {STAT_WORD[DRIVER[s_]]}"]
                        break
        # iso: few assisted baskets and a real creator going at defenders (or two of them taking turns)
        ro = RO.get(k)
        if ld and ro and ast_rank[k] <= 0.3 * N:
            creators = []
            for r in ro['regs']:
                if r['u'] < 24 or r['est']:
                    continue
                fta, pts = ld['share']['FTA'].get(r['name'], 0), ld['share']['PTS'].get(r['name'], 0)
                if fta >= 25 or pts >= 25:
                    creators.append((r['name'], r['u'], 'free throws' if fta >= pts else 'points', max(fta, pts)))
            astxt = f"{t['ast_pct']:.1f}% of baskets assisted ({_ordn(ast_rank[k])}-fewest)"
            if creators:
                c0 = max(creators, key=lambda c: c[1])
                o['iso'] = {'word': 'Iso', 'who': c0[0],
                            'txt': f"{c0[1]:.1f}% Poss, {c0[3]:.0f}% of the team's {c0[2]} · {astxt}"}
            else:
                two = sorted(ro['regs'], key=lambda r: -r['u'])[:2]
                if len(two) == 2 and two[1]['u'] >= 21 and ast_rank[k] <= 0.2 * N:
                    o['iso'] = {'word': 'Iso by committee', 'who': f"{two[0]['name']} and {two[1]['name']}",
                                'txt': f"{two[0]['u']:.1f}% and {two[1]['u']:.1f}% Poss · {astxt}"}
        del o['comp'], d['comp']
        size = None
        if k in H and SIZE:
            fr = H[k]['front']
            hr = 1 + sum(1 for x in H.values() if x['front'] > fr)
            nh = len(H)
            notes = []
            for s_, lab in (('orb', 'offensive rebounding'), ('drb', 'defensive rebounding'), ('blk', 'shot-blocking'),
                            ('otwo', 'inside defense')):
                res_, sd, (mm, cc) = SIZE[s_]
                res = res_[k] * (1 if s_ != 'otwo' else -1)
                exp = mm * fr + cc
                if res <= -sd:
                    notes.append(['bad', f"Below its size: {lab}", f"{t[ST[s_][0]]:.1f} vs {exp:.1f} expected for its height"])
                elif res >= sd and hr > nh * 0.5:
                    notes.append(['good', f"Plays bigger than its size: {lab}", f"{t[ST[s_][0]]:.1f} vs {exp:.1f} expected"])
            size = {'word': 'Big' if hr <= nh * 0.25 else 'Small' if hr > nh * 0.75 else 'Average size',
                    'txt': f"frontcourt {_ftin(fr)} ({_ordn(hr)} of {nh})", 'notes': notes}
        tr, trend = TR.get(k), None
        if tr:
            trend = {'word': 'Hot' if tr['d'] >= 8 else 'Cooling' if tr['d'] <= -8 else 'Steady',
                     'txt': f"{tr['d']:+.1f} per 100 in the last {tr['nl']} vs the first {tr['nf']}", 'ch': tr['ch'],
                     'cons': ('Consistent' if tr['sd'] <= sds[len(sds) // 4] else
                              'Streaky' if tr['sd'] >= sds[3 * len(sds) // 4] else 'Normal swings')}
        te, tal = TE.get(k), None
        if te:
            u = te['u']
            tag = ''
            if te['t'] >= cut[0] and te['e'] <= cut[2] and u < 0:
                tag = 'Talented but lazy'
            if te['t'] <= cut[1] and te['e'] >= cut[3] and u > 0:
                tag = 'Scrappy'
            tal = {'word': 'Overachiever' if u >= 5 else 'Underachiever' if u <= -5 else 'As expected', 'tag': tag,
                   'txt': f"talent {_ordn(te['tr'])}, effort {_ordn(te['er'])} of {te['n']} · {u:+.1f} vs talent"}
        appr = None
        if ro:
            appr = {x: ro[x] for x in ('name', 'mod', 'modtxt', 'who', 'est', 'roster')}
        rr = R(t, 'tempo', 1)
        bp = p(t, 'bench', True)
        out[k] = {'appr': appr, 'off': o, 'def': d, 'size': size, 'trend': trend, 'tal': tal,
                  'pace': ['Up-Tempo' if rr <= 25 else 'Slow' if rr > N - 25 else 'Average Pace', rank_txt(t, 'pace', rr <= N / 2)],
                  'rot': ['Deep Bench' if bp >= .75 else 'Starter-Heavy' if bp <= .25 else 'Normal Rotation',
                          rank_txt(t, 'bench', bp >= .5)]}
    return out


if __name__ == '__main__':   # quick look: python team_identity.py <pickle of (players, teams)>
    import pickle
    import sys
    pl, tm = pickle.load(open(sys.argv[1], 'rb'))
    res = build_identity(pl, tm)
    print(len(res), 'teams')
    print(json.dumps(res.get(sys.argv[2] if len(sys.argv) > 2 else 'Moorpark'), indent=1)[:4000])
