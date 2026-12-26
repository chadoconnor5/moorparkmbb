#!/usr/bin/env python3
"""Compute simulated WAB: North/South split with bubble at rank 24 each."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from calculate_wab import (load_team_data, load_ratings, calculate_wab_for_team, wab_hca)

CONF_REGION = {
    'WSC North': 'South', 'WSC South': 'South', 'Orange Empire Athletic': 'South',
    'Pacific Coast Athletic': 'South', 'South Coast-South': 'South', 'South Coast-North': 'South',
    'Inland Empire Athletic': 'South', 'Coast-North': 'North', 'Big Eight': 'North',
    'Coast-South': 'North', 'Bay Valley': 'North', 'Central Valley': 'North', 'Golden Valley': 'North',
}

def sim_wab(ratings, teams, bubble_rank=24, region_filter=None, bubble_min=10, list_min=5, hca=2.2):
    pool = {k: v for k, v in ratings.items()
            if region_filter is None or CONF_REGION.get(v['conference']) == region_filter}
    qualified = sorted([(v['net'], v['ortg'], v['drtg']) for v in pool.values() if v['games'] >= bubble_min],
                        key=lambda x: -x[0])
    if not qualified:
        return []
    idx = min(bubble_rank - 1, len(qualified) - 1)
    bnet, bortg, bdrtg = qualified[idx]
    bubble = {'net': bnet, 'ortg': bortg, 'drtg': bdrtg}
    print(f"  Region={region_filter or 'All'}, bubble @{idx+1}: NET={bnet:.2f}, ORTG={bortg:.1f}, DRTG={bdrtg:.1f}")

    results = []
    for name, td in teams.items():
        r = ratings.get(name)
        if not r or r['games'] < list_min:
            continue
        if region_filter and CONF_REGION.get(r['conference']) != region_filter:
            continue
        gd = []
        wab = calculate_wab_for_team(name, td, ratings, bubble, hca, detail=gd)
        # Resume Quality (= WAB) split: Win Quality (sum over wins), Loss Quality (sum over losses), Expected Bubble
        # Wins (the bubble team's expected wins on this schedule; actual wins minus it = WAB); gd = each game
        results.append({
            'team': name, 'conference': r['conference'],
            'region': CONF_REGION.get(r['conference'], ''),
            'wab': round(wab, 4), 'net': round(r['net'], 2),
            'games': r['games'],
            'wq': round(sum(g[4] for g in gd if g[3] == 'W'), 3), 'lq': round(sum(g[4] for g in gd if g[3] != 'W'), 3),
            'ebw': round(sum(g[5] for g in gd), 3), 'w': sum(1 for g in gd if g[3] == 'W'), 'l': sum(1 for g in gd if g[3] != 'W'),
            'gd': [[g[0], g[1], g[2][:1], g[3], g[4]] for g in gd],
        })
    results.sort(key=lambda x: -x['wab'])
    return results

def run_for_season(season_dir, out_path):
    print(f"Loading {season_dir} team data...")
    teams = load_team_data(season_dir)
    ratings, bmin, lmin = load_ratings(season_dir, teams)   # the adjusted ratings from 2026-27 on
    print(f"\nComputing simulation: split North/South, bubble @24")
    north = sim_wab(ratings, teams, bubble_rank=24, region_filter='North', bubble_min=bmin, list_min=lmin, hca=wab_hca(season_dir))
    south = sim_wab(ratings, teams, bubble_rank=24, region_filter='South', bubble_min=bmin, list_min=lmin, hca=wab_hca(season_dir))
    with open(out_path, 'w') as f:
        json.dump({'north': north, 'south': south}, f)
    print(f"Saved {out_path}")
    return north, south

if __name__ == '__main__':
    if len(sys.argv) > 2 and sys.argv[1] == '--season':   # one season (the nightly rebuild): wab_sim_split24_<season>.json
        s = sys.argv[2]
        run_for_season(s, f"wab_sim_split24_{s.replace('-', '_')}.json")
        sys.exit(0)
    run_for_season('2025-26', 'wab_sim_split24.json')
    run_for_season('2024-25', 'wab_sim_split24_2024_25.json')
    run_for_season('2023-24', 'wab_sim_split24_2023_24.json')
