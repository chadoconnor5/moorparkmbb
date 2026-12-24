# Design principles

## The leaderboard (index.html, generate_leaderboard.py)
- Modeled on KenPom (ratings, FanMatch, archive), Bart Torvik (T-Rank, win-probability charts, PORPAGATU!) and
  EvanMiya (Rate tab, badges, BPR). When adding a view, follow the site it comes from.
- Every season the leaderboard carries behaves the same: a new feature either works for past seasons or says why not.
  A season only shows what it had (its own conferences, its own teams).
- Opening a team or player page replaces the table it came from; Back returns to that table.
- Ranks show as "#15/99"; tiers Elite / Above Avg / Average / Below Avg / Poor in green to red.
- Light theme, left sidebar on PC / iPad landscape, a drawer on phones; no sideways page scroll at 320-1280 px.

## The possession tracker (poss/index.html)
- Built for an iPad in landscape (1180x820) under game pressure: big targets, nothing floats over the logging buttons.

## Scouting reports (generate_opponent_report.py)
- The Ventura report is the standard: every section for every team, "—" where there's no data yet.
- A table never splits across pages.

## Checking work
- Every change to the site is checked in a browser before it ships (.claude/skills/verify).
