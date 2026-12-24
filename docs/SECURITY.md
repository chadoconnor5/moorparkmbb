# Security and risk: what must never happen

Read before any change to scraping, publishing, or what the site shows. When a rule here and a request seem to
conflict, stop and ask.

## 1. Never get the user blocked by the state stats site (cccmbca.org / prestosports)
Being blocked puts the user's job at risk. This outranks speed and completeness.
- No scraping from the cloud, ever: no fetch of cccmbca.org, cccmbca.prestosports.com or 3c2asports.org from a
  cloud session or a GitHub Action, even though the network allows those hosts. Scrapes run only on the user's PC
  (`scrape.py`), started by the user.
- `scrape.py` pacing stays as built: one request at a time, 25-45 s between pages, 40 pages a run at most, text only,
  stop at the first refusal / rate limit / bot check, never retry. Never raise those limits.
- One scrape a night. Old-season scrapers keep their 24 h cooldown after any STOPPED: never delete
  `internal_data/old_seasons/.cooldown`, never use `--force`, never shorten COOL_HOURS.
- A plain `missing` run doesn't re-read a page read in the last 6 hours (REST_HOURS). Keep it.
- Don't push or merge while the user is mid-scrape (their run pulls and pushes at the end).

## 2. Moorpark's private data stays private
- Moorpark's lineups never appear on the public leaderboard (generate_leaderboard.LINEUPS_HIDDEN). They live in the
  trackers only.
- The tracker baseline (poss/baseline.enc.json) is encrypted with a passcode. Never decrypt it, never commit a
  decrypted copy.
- Practice and game tracker data on the iPad is the team's: no exports of it to outside services.

## 3. The user's privacy
- The user's email and personal details never go into the repo, a commit, a PR, or a request to an outside service.
- Personal documents stay out of the repo.
- Files made for other people carry no mention of Claude or AI in their names or contents.

## 4. Publishing
- Everything in the repo root (index.html, season_data/, hof.html, poss/, tracker/) is public on GitHub Pages.
  Anything internal goes under `Neural Network - Codex Optimized/internal_data/`, which isn't served as a page but is
  still in a public repository: nothing secret there either.
- The repository is public: everything committed is readable by anyone, internal_data included. Synergy exports
  (from the user's login) are committed there today; don't copy them anywhere more visible (the site, a report
  someone outside the program gets), and ask before committing anything more sensitive.
