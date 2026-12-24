# Product principles: how the user wants things done

## Numbers
- Never make up a number. A stat comes from data on disk; if it isn't there, show "—" or say it's missing.
- Hand-entered data says where it came from (box["provisional"], box["hand_entered"], "to_source", "min_source").
- A rule the user sets is the rule: when the tracker's Set score is used, the score is what was typed; a badge
  means what the user said it means. Don't add conditions the user didn't ask for.
- Badges and labels need real evidence, not a statistical artifact. 12/23/2026: Cinderella went to teams with a steep
  slope against weak schedules; the user's definition was "a prospective 10-24 seed who knocks off a team or two".

## The possession tracker (used live on an iPad during games)
- Logging plays is never interrupted: no modal, no window, no button moving under a finger mid-game.
- Every tracker change raises VERSION (the iPad offers Update only when the site's is newer).
- Offline first: what the tracker needs at a game is kept on the iPad.

## Scouting reports
- Prose outside the Keys is descriptive (what the team does), never coaching instructions or film language
  (lint_scouting_prose enforces it).
- Keep the Synergy and bball-index archetypes.
- Every opponent on the schedule should have a current report before the game.

## Working with the user
- Short answers; the numbers first.
- Ask the user only for decisions that are theirs (a definition, a threshold that changes who's included). For
  anything else, pick and say what was picked.
- For a new rating, badge or ranking: write back the mechanics with a 5-team preview in one message, then build.
- The PC runs Windows cmd with `python`; give commands in that form.
