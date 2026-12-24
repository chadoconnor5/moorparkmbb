"""South non-conference resume check-in: every South team ranked on KenPom net, T-Rank Barthag, Rate, WAB, NCSOS,
win points (non-conference wins over .800+ = 3, .750+ = 2, .600+ = 1), .500+ wins (1 each, its own category) and
head-to-head against the South top 24; score = average rank, with an adjacent head-to-head tiebreak (within 1.0).
Reads only built files (run after a rebuild). Usage, from "Neural Network - Codex Optimized":
    PYTHONPATH=. python3 ../tools/weekly/south_resume.py [out.md]      (default /tmp/south_resume.md)
"""
import glob, json, sys
from datetime import date
from generate_leaderboard import CONF_REGION
OUT = sys.argv[1] if len(sys.argv) > 1 else "/tmp/south_resume.md"
A, S = {}, {}
for f in glob.glob('2026-27 Team Statistics/*/*/advanced_analytics.json'):
    t=f.split('/')[2]; a=json.load(open(f))['team']
    if a.get('game_ratings'): A[t]=a
for f in glob.glob('2026-27 Team Statistics/*/*/season_stats.json'):
    t=f.split('/')[2]; r=json.load(open(f)).get('record',{}); o=next((v for k,v in r.items() if k.startswith('Overall')),None)
    if o: S[t]=tuple(int(x) for x in o.split('-')[:2])
pct={t:w/(w+l) for t,(w,l) in S.items() if w+l}
rate={x['team']:x for x in json.load(open('internal_data/rate_rows_2026_27.json'))}
wab={x['team']:x['wab'] for x in json.load(open('wab_results_2026_27.json'))}
conf={x['team']:x['conference'] for x in rate.values()}
south=[t for t in A if CONF_REGION.get(conf.get(t))=='South']
rows={}
for t in south:
    a=A[t]; nc=[g for g in a['game_ratings'] if not g.get('is_conference') and g.get('in_system')]
    pts=w500=0; qw=[]
    for g in nc:
        if g.get('result')!='W': continue
        o=g.get('canonical_opponent'); p=pct.get(o)
        if p is None: continue
        pts += 3 if p>=.8 else 2 if p>=.75 else 1 if p>=.6 else 0
        if p>=.5: w500+=1
        if p>=.75: qw.append(f"{o} ({S[o][0]}-{S[o][1]})")
    o_,d_=a['ortg'],a['drtg']
    rows[t]=dict(rec=f"{S[t][0]}-{S[t][1]}", nc=f"{sum(g.get('result')=='W' for g in nc)}-{sum(g.get('result')=='L' for g in nc)}",
        net=a['net_rtg'], bart=o_**11.5/(o_**11.5+d_**11.5), rate=rate[t]['rel_rating'], wab=wab.get(t,-99), ncsos=a.get('ncsos') or 0, pts=pts, w500=w500, qw=qw)
meet={}
for t in south:
    for g in A[t]['game_ratings']:
        o=g.get('canonical_opponent')
        if o in rows and g.get('in_system') and g.get('result') in ('W','L'):
            meet.setdefault((t,o),[]).append((g['result'],g.get('team_score'),g.get('opponent_score')))
def rank_of(vals):
    order=sorted(vals,key=lambda t:-vals[t]); r={}
    for i,t in enumerate(order,1): r[t]=r[order[i-2]] if i>1 and vals[t]==vals[order[i-2]] else i
    return r
base=['net','bart','rate','wab','ncsos','pts','w500']
rk={k:rank_of({t:rows[t][k] for t in rows}) for k in base}
pre=sorted(rows,key=lambda t:(sum(rk[k][t] for k in base)/len(base),-rows[t]['wab']))
for t in rows:
    w=l=0; vs=[]
    for o in pre[:24]:
        if o==t: continue
        for m in meet.get((t,o),[]):
            w+=m[0]=='W'; l+=m[0]=='L'; vs.append(f"{m[0]} {o} {m[1]}-{m[2]}")
    rows[t].update(h2h=w-l, h2hr=f"{w}-{l}", vs=vs)
rk['h2h']=rank_of({t:rows[t]['h2h'] for t in rows})
keys=base+['h2h']
for t in rows: rows[t]['avg']=sum(rk[k][t] for k in keys)/len(keys)
order=sorted(rows,key=lambda t:(rows[t]['avg'],-rows[t]['wab']))
swaps=[]; i=1
while i < len(order):
    hi,lo=order[i-1],order[i]; ms=meet.get((lo,hi),[])
    if ms and rows[lo]['avg']-rows[hi]['avg']<=1.0 and sum(m[0]=='W' for m in ms)>sum(m[0]=='L' for m in ms):
        order[i-1],order[i]=lo,hi; swaps.append((lo,hi)); i+=2
    else: i+=1
L=[f"# South non-conference resume check-in ({date.today():%m/%d/%Y})","",
f"{len(rows)} South teams. Each column ranks the team within the South (#). **Score** = the average of the eight South ranks, lowest is best (ties go to the higher WAB). Two teams next to each other within 1.0 on the score: the one that won their meeting(s) goes first (⇅).","",
"- **KenPom** = the leaderboard's net rating (opponent-adjusted). **T-Rank** = Torvik's Barthag from the same ratings. **Rate** = EvanMiya's Rate tab.",
"- **WAB** = wins above bubble. **NCSOS** = average current net of non-conference opponents.",
"- **Pts** = non-conference wins over teams at .800+ (3 points), .750-.799 (2) and .600-.749 (1), by the opponent's overall record today.",
"- **.500+** = non-conference wins over teams at .500-1.000 (1 point each), its own category.",
"- **H2H** = record against the South's top 24 (by the first seven measures), any game; ranked by wins minus losses.",
"- Records are CCCAA games; non-conference = every game not flagged conference.","",
"| Seed | Team | Record | Non-conf | KenPom | T-Rank | Rate | WAB | NCSOS | Pts | .500+ | H2H | Score | Best wins (.750+) | Meetings with the top 24 |","|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
sw={s[0] for s in swaps}
for i,t in enumerate(order,1):
    x=rows[t]
    L.append(f"| {i}{' ⇅' if t in sw else ''} | {t} | {x['rec']} | {x['nc']} | {x['net']:+.1f} (#{rk['net'][t]}) | {x['bart']:.3f} (#{rk['bart'][t]}) | {x['rate']:+.1f} (#{rk['rate'][t]}) | {x['wab']:+.2f} (#{rk['wab'][t]}) | {x['ncsos']:+.1f} (#{rk['ncsos'][t]}) | {x['pts']} (#{rk['pts'][t]}) | {x['w500']} (#{rk['w500'][t]}) | {x['h2hr']} (#{rk['h2h'][t]}) | {x['avg']:.2f} | {', '.join(x['qw']) or '—'} | {'; '.join(x['vs']) or '—'} |")
if swaps: L+=["","Head-to-head tiebreaks: "+"; ".join(f"{a} over {b}" for a,b in swaps)]
open(OUT,'w').write("\n".join(L)+"\n")
for i,t in enumerate(order[:12],1): x=rows[t]; print(i,t,x['nc'],round(x['avg'],2),'pts',x['pts'],'w500',x['w500'],'h2h',x['h2hr'],'wab',round(x['wab'],2),'ncsos',x['ncsos'])
print("swaps",swaps)
