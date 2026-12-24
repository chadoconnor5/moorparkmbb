---
name: verify
description: "Check a change to the site the way the user will use it: build, open the leaderboard and the possession tracker in a browser and click through them, build scouting reports, then review the diff. Use before opening or merging any PR that changes the leaderboard, the tracker, the scouting reports or the build pipeline; not for data-only commits (schedules, rosters) or docs."
user-invocable: true
---

Run everything from the repository root. Nothing here contacts the state site: never run a scrape to verify.

1. Build what the change touches (generated files are reverted before committing, so building is safe):
   - Leaderboard or pipeline change: `cd "Neural Network - Codex Optimized" && python3 generate_leaderboard.py --fast`
     (current season only, about 2 minutes; the full build without --fast takes about 10). It also writes the
     tracker's ratings.json and team files.
   - Tracker-only change (poss/index.html): no build.
2. Browser smoke test: `node tools/verify/smoke.js` (or `leaderboard` / `tracker` for one). It serves the repo itself,
   opens both pages in Chromium and fails on any JavaScript error or broken check: every season's conference list,
   every main view, every Misc tab, each Team Stats mode's team-name click, and in the tracker a play, Set score, the
   note button and every tab. Screenshots in /tmp/verify. A failure on the site's current index.html that the change
   didn't touch is a page not rebuilt since an earlier merge: build first.
3. Then try to break the change itself in the same browser (Playwright, `require('playwright')`): the flows the
   user will tap, odd input, the same thing twice, Undo, another season, an iPad viewport (1180x820). Add a check to
   smoke.js for anything that should never break again.
4. Scouting report change: `python3 tools/verify/report_check.py ["Team" ...]` builds reports and checks the pages;
   look at the page you changed (`pdftoppm -r 70 -png -f N -l N <pdf> /tmp/verify/p`, then read the image).
5. Review the diff: `/code-review medium` on the change; fix what it finds before the PR.
6. Revert generated outputs before committing (index.html, season_data, poss/ratings.json, poss/teams, poss/reports,
   daily_ranks, internal_data); never delete season_data/splits_*.js.
7. Say what you ran and what it showed, pass or fail, with the failing lines. If a build didn't finish, give the error.
