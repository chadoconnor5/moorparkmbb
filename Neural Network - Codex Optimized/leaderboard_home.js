/* ═══ Home ════════════════════════════════════════════════════════════════
   The landing view: the key takeaways from every tab (EvanMiya's home page), the current season only.
   Read from the page's own data (TEAM_DATA, DATA, REL_RATINGS, WAB_DATA, STORYLINES, TEAM_LOGOS) and HOME_DATA
   (home_data.py: streaks, game scores, Record Watch). Nothing Moorpark-specific. Each card's "See all" opens its tab;
   cycling cards step with ‹ ›. Inserted verbatim into index.html by generate_leaderboard.py (leaderboard_home.js). */
var HM = { built: false, st: {} };

function hmEsc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]); }
function hmQ(s) { return String(s).replace(/\\/g, '\\\\').replace(/'/g, "\\'"); }
function hmLg(t, cls) { const s = TEAM_LOGOS[t]; return s ? '<img class="' + (cls || 'hm-lg') + '" src="' + s + '" alt="">' : '<span class="' + (cls || 'hm-lg') + '"></span>'; }
function hmTeam(t) { return hmLg(t) + '<a href="#" onclick="showTeamDetail(\'' + hmQ(t) + '\');return false">' + hmEsc(t) + '</a>'; }
function hmPlayer(n, s) { return typeof playerLink === 'function' ? playerLink(n, s, null, null, true) : hmEsc(n); }
function hmBox(date, a, b, cls) { return '<a href="#" class="' + (cls || 'hm-bxl') + '" onclick="openBoxScore(\'' + hmQ(date) + '\',\'' + hmQ(a) + '\',\'' + hmQ(b) + '\');return false">Box score &rarr;</a>'; }
function hmDate(s) { const [m, d, y] = String(s).split('/').map(Number); return new Date(y, m - 1, d); }
function hmMD(s) { return String(s).split('/').slice(0, 2).join('/'); }
function hmF(v, d) { return v == null || isNaN(v) ? '' : Number(v).toFixed(d); }
function hmS(v, d) { return v == null || isNaN(v) ? '' : (v > 0 ? '+' : '') + Number(v).toFixed(d); }
function hmHeat(x, k) { return 'background:rgba(' + k + ',' + (0.12 + 0.7 * Math.max(0, Math.min(1, x))).toFixed(2) + ')'; }
const HM_C = { o: '240,150,50', b: '74,134,200', g: '60,160,95', p: '135,95,190', t: '30,150,150' };
const HM_BANDS = [[28, 999, '28%+'], [24, 28, '24-28%'], [20, 24, '20-24%'], [16, 20, '16-20%'], [12, 16, '12-16%'], [0, 12, 'Under 12%']];
const HM_POS = ['PG', 's-PG', 'CG', 'WG', 'WF', 'S-PF', 'PF/C', 'C'];

// a card: dark header with a category stripe and a See all button
function hmCard(title, body, open, k, extra) {
  return '<div class="hm-card" style="--k:rgb(' + HM_C[k || 'o'] + ')"' + (extra || '') + '><div class="hm-ch"><span>' + title + '</span>'
    + (open ? '<a href="#" class="hm-arr" onclick="' + open + ';return false">See all <b>&rarr;</b></a>' : '') + '</div><div class="hm-cb">' + body + '</div></div>';
}
function hmCyc(id) {
  return '<div class="hm-cyc"><button onclick="hmStep(\'' + id + '\',-1)">&lsaquo;</button><b id="hm-' + id + '-h"></b><button onclick="hmStep(\'' + id + '\',1)">&rsaquo;</button></div>';
}
// a cycler: n() slides, draw(i) fills it; hmStep moves it
function hmCycler(id, n, draw) { HM.st[id] = { i: 0, n, draw }; }
function hmStep(id, k) { const c = HM.st[id]; if (!c) return; const n = c.n(); if (!n) { c.draw(-1); return; } c.i = ((c.i + k) % n + n) % n; c.draw(c.i); }
function hmTile(cls, icon, lab, inner, cycId) {
  return '<div class="hm-tile ' + cls + '"><div class="hm-ti">' + icon + '</div><div class="hm-tb"><div class="hm-hct">' + lab + '</div>' + inner + '</div>'
    + (cycId ? '<div class="hm-tcy" id="hm-' + cycId + '-c"><button onclick="hmStep(\'' + cycId + '\',-1)">&lsaquo;</button><button onclick="hmStep(\'' + cycId + '\',1)">&rsaquo;</button></div>' : '') + '</div>';
}
// See all -> Individual Stats, Advanced, on a stat (Stat Leaders' card), else the one Top 10 Players is sorted by
function hmOpenAdv(cat) {
  showView('individual');
  const m = document.getElementById('ind-mode-select');
  if (m) m.value = 'advanced';
  onIndModeChange('advanced');
  switchIndCat(cat || { porp: 'porp', bpm: 'bpm2', box_bpr: 'bpr' }[HM.pSort] || 'porp');
  window.scrollTo(0, 0);
}
// See all -> Hall of Fame, Awards, this season's races (the frame loads its data first)
function hmOpenAwards() {
  openHof();
  let n = 0;
  const go = () => {
    const f = document.getElementById('hof-frame'), d = f && f.contentDocument;
    const b = d && d.querySelector('.vw button[data-v="awards"]');
    if (!b || d.getElementById('hf-loading')) { if (++n < 100) setTimeout(go, 100); return; }
    b.click();
    const sel = d.getElementById('aseason'), want = activeSeason;
    if (sel && [...sel.options].some(o => o.value === want)) { sel.value = want; sel.onchange && sel.onchange(); }
  };
  go();
}
// See all -> Team Stats on the table that has Team Leaders' stat, sorted so the card's #1 team is on top
function hmOpenTeamStat() {
  const [k, top] = HM.tl || [];
  const mode = { tpa_pct: 'adv_offense', ast_pct: 'adv_offense', tempo: 'advanced', luck: 'advanced' }[k] || 'four_factors';
  showView('team');
  onTeamModeChange(mode);
  window.scrollTo(0, 0);
  const th = [...document.querySelectorAll('th[data-col="' + k + '"]')].find(t => t.offsetParent);
  if (!th) return;
  const first = () => { const b = th.closest('table').tBodies[0], r = b && b.rows[0]; return r ? r.textContent : ''; };
  th.click();
  if (top && !first().includes(top)) th.click();
}
function hmMiscTab(id, label) { return "showView('storylines');slSwitchTab('" + id + "','" + label + "')"; }
function hmPosOpts() {
  return '<option value="">All positions</option><option value="G">Guards</option><option value="W">Wings</option><option value="B">Bigs</option><option disabled>──────</option>'
    + HM_POS.map(p => '<option>' + p + '</option>').join('');
}
function hmBandOpts() { return '<option value="-1">All players</option>' + HM_BANDS.map((b, i) => '<option value="' + i + '">' + b[2] + ' %Poss</option>').join(''); }
function hmBandOk(up, b) { return b < 0 || (up != null && up >= HM_BANDS[b][0] && up < HM_BANDS[b][1]); }
function hmPosOk(p, v) { return !v || p.pos === v || p.sg === v; }
function hmZ(vals) {
  const v = vals.filter(x => x != null && !isNaN(x)); if (!v.length) return () => 0;
  const mu = v.reduce((a, b) => a + b, 0) / v.length, sd = Math.sqrt(v.reduce((a, b) => a + (b - mu) * (b - mu), 0) / v.length) || 1;
  return x => (x == null || isNaN(x)) ? 0 : (x - mu) / sd;
}

function hmData() {
  const T = TEAM_DATA.filter(t => t.ortg > 0 && t.drtg > 0), N = T.length;
  const byT = {}; T.forEach(t => byT[t.team] = t);
  const kp = {}; T.slice().sort((a, b) => b.net_rtg - a.net_rtg).forEach((t, i) => kp[t.team] = i + 1);
  const bar = t => Math.pow(t.ortg, 11.5) / (Math.pow(t.ortg, 11.5) + Math.pow(t.drtg, 11.5));
  const tv = {}; T.slice().sort((a, b) => bar(b) - bar(a)).forEach((t, i) => tv[t.team] = i + 1);
  const em = {}, rel = {}; (REL_RATINGS || []).forEach(r => { em[r.team] = r.rank_rel; rel[r.team] = r; });
  const sl = (typeof STORYLINES !== 'undefined' && STORYLINES) || {};
  const fm = sl.fanmatch_games || [];
  const played = fm.filter(g => !g.upcoming && g.score);
  const lastD = played.reduce((m, g) => { const d = hmDate(g.date); return !m || d > m ? d : m; }, null);
  const lastS = lastD ? (lastD.getMonth() + 1) + '/' + lastD.getDate() + '/' + lastD.getFullYear() : null;
  const last = played.filter(g => g.date === lastS);
  const up = fm.filter(g => g.upcoming && g.projected && (!lastD || hmDate(g.date) > lastD));
  const P = DATA.filter(p => p.porp != null);
  return { T, N, byT, kp, tv, em, rel, sl, fm, last, lastS, up, P };
}

function hmWatch(g, D) { return (1 - ((D.kp[g.winner] || D.N) + (D.kp[g.loser] || D.N)) / 2 / D.N) * (g.fanmatch_score || 0); }
function hmSides(g) { const h = g.home_team, w = g.winner, l = g.loser; return h === w ? [l, w] : h === l ? [w, l] : [w, l]; }   // [away, home]

// ---------- row 1: Top 10, the three systems, Last Night ----------
function hmTop10(D) {
  const r = D.T.slice().sort((a, b) => b.net_rtg - a.net_rtg).slice(0, 10);
  return '<table class="hm-t"><tr><th>#</th><th>Team</th><th>ORtg</th><th>DRtg</th><th>Net</th></tr>' + r.map((t, i) =>
    '<tr><td class="c">' + (i + 1) + '</td><td>' + hmTeam(t.team) + ' <span class="hm-g">' + hmEsc(t.record) + '</span></td>'
    + '<td class="c" style="' + hmHeat((t.ortg - 100) / 20, HM_C.o) + '">' + hmF(t.ortg, 1) + '</td><td class="c" style="' + hmHeat((100 - t.drtg) / 18, HM_C.o) + '">' + hmF(t.drtg, 1) + '</td>'
    + '<td class="c" style="' + hmHeat((t.net_rtg - 10) / 23, HM_C.o) + '"><b>' + hmS(t.net_rtg, 1) + '</b></td></tr>').join('') + '</table>';
}
function hmSystems(D) {
  const avg = t => (D.kp[t] + (D.tv[t] || D.N) + (D.em[t] || D.N)) / 3;
  const r = D.T.map(t => t.team).sort((a, b) => avg(a) - avg(b)).slice(0, 10);
  return '<table class="hm-t hm-sys"><tr><th>#</th><th>Team</th><th>KenPom</th><th>Torvik</th><th>EvanMiya</th><th>Avg</th></tr>' + r.map((t, i) => {
    const v = [D.kp[t], D.tv[t], D.em[t]], lo = Math.min(...v), hi = Math.max(...v);
    const c = x => '<td class="c' + (hi - lo >= 5 ? (x === lo ? ' hm-hi' : x === hi ? ' hm-lo' : '') : '') + '">' + (x == null ? '' : x) + '</td>';
    return '<tr><td class="c">' + (i + 1) + '</td><td>' + hmTeam(t) + '</td>' + v.map(c).join('') + '<td class="c"><b>' + avg(t).toFixed(1) + '</b></td></tr>';
  }).join('') + '</table><div class="hm-note">KenPom = Team Stats net rating, Torvik = Misc T-Rank, EvanMiya = Misc Rate. Green = the system that likes them most, red = least.</div>';
}
function hmLastNight(D) {
  const g = D.last.slice().sort((a, b) => (a.pregame_model_wp_winner || 1) - (b.pregame_model_wp_winner || 1));
  const rows = g.map(x => '<tr><td>' + hmTeam(x.winner) + ' ' + hmEsc(x.score) + ' ' + hmTeam(x.loser)
    + '<div class="hm-g">' + (x.mvp ? 'MVP ' + hmEsc(x.mvp.name) + ', ' + x.mvp.pts + ' pts &middot; ' : '') + hmBox(x.date, x.winner, x.loser) + '</div></td>'
    + '<td class="c">' + (x.pregame_model_wp_winner != null ? Math.round(x.pregame_model_wp_winner * 100) + '%' : '') + '</td></tr>');
  hmCycler('ln', () => Math.max(1, Math.ceil(rows.length / 6)), i => {
    const n = rows.length, a = Math.max(0, i) * 6;
    document.getElementById('hm-ln-b').innerHTML = n ? rows.slice(a, a + 6).join('') : '<tr><td class="hm-g">No games.</td></tr>';
    document.getElementById('hm-ln-h').textContent = (D.lastS ? hmMD(D.lastS) + ': ' : '') + (n ? 'games ' + (a + 1) + '\u2013' + Math.min(n, a + 6) + ' of ' + n : 'no games');
  });
  return hmCyc('ln') + '<table class="hm-t"><tr><th>Result</th><th>Winner\u2019s odds</th></tr><tbody id="hm-ln-b"></tbody></table><div class="hm-note">Biggest upsets first.</div>';
}

// ---------- team tiles ----------
function hmTeamTiles(D) {
  const ch = (REL_RATINGS || []).filter(r => r.change != null).sort((a, b) => b.change - a.change);
  const hot = ch[0], cold = ch[ch.length - 1];
  const lab = { pbp_dominance: 'Dominance', upsets: 'Upsets', pbp_tension: 'Tension', bust_games: 'Busts', pbp_excitement: 'Excitement',
                pbp_min_wp: 'Min WP (comeback)', pbp_max_deficit: 'Max Deficit (comeback)', pbp_window: 'Window' };
  const hits = [];
  Object.keys(lab).forEach(k => (D.sl[k] || []).slice(0, 100).forEach((g, i) => { if (g.date === D.lastS) hits.push([i + 1, lab[k], g]); }));
  hits.sort((a, b) => a[0] - b[0]);
  hmCycler('th', () => hits.length, i => {
    const e = document.getElementById('hm-th'), c = document.getElementById('hm-th-c');
    if (i < 0 || !hits.length) { e.innerHTML = '<div class="hm-hcn">None</div><div class="hm-tl">No game last night made a season top 100</div>'; c.style.display = 'none'; return; }
    const [r, l, g] = hits[i];
    e.innerHTML = '<div class="hm-hcn">#' + r + ' ' + l + '</div><div class="hm-tl">' + hmEsc(g.winner) + ' ' + hmEsc(g.score) + ' ' + hmEsc(g.loser) + ' &middot; ' + (i + 1) + ' of ' + hits.length + '</div>' + hmBox(g.date, g.winner, g.loser, 'hm-bxb');
    c.style.display = hits.length > 1 ? 'flex' : 'none';
  });
  const bw = D.last.filter(g => g.winner_game_net != null).sort((a, b) => b.winner_game_net - a.winner_game_net)[0];
  const t1 = hot ? hmTile('hm-hot', '&#128293;', 'Hottest team &middot; 30 days', '<div class="hm-hcn">' + hmTeam(hot.team) + '</div><div class="hm-tl">' + hmS(hot.change, 1) + ' net rating &middot; now #' + hot.rank_rel + '</div>') : '';
  const t2 = cold ? hmTile('hm-cold', '&#10052;', 'Coldest team &middot; 30 days', '<div class="hm-hcn">' + hmTeam(cold.team) + '</div><div class="hm-tl">' + hmS(cold.change, 1) + ' net rating &middot; now #' + cold.rank_rel + '</div>') : '';
  const t3 = hmTile('hm-ups', '&#9889;', 'Last night in the season top 100', '<div id="hm-th"></div>', 'th');
  const t4 = bw ? hmTile('hm-star', '&#11088;', 'Best win &middot; last night', '<div class="hm-hcn">' + hmTeam(bw.winner) + '</div><div class="hm-tl">' + hmS(bw.winner_game_net, 1) + ' game net rating &middot; beat ' + hmEsc(bw.loser) + ' ' + hmEsc(bw.score) + '</div>' + hmBox(bw.date, bw.winner, bw.loser, 'hm-bxb'))
                : hmTile('hm-star', '&#11088;', 'Best win &middot; last night', '<div class="hm-hcn">None</div>');
  return '<div class="hm-tiles">' + t1 + t2 + t3 + t4 + '</div>';
}

// ---------- streaks ----------
function hmStreaks(D) {
  const S = (HOME_DATA && HOME_DATA.streaks) || {};
  const pick = ty => Object.keys(S).filter(t => S[t][0] === ty && D.byT[t]).sort((a, b) => S[b][1] - S[a][1] || (ty === 'W' ? D.kp[a] - D.kp[b] : D.kp[b] - D.kp[a])).slice(0, 5);
  const chips = (ts, ty) => ts.map(t => '<div class="hm-skt"><div class="hm-skb ' + ty + '">' + ty + S[t][1] + '</div>' + hmLg(t, 'hm-skg')
    + '<a href="#" onclick="showTeamDetail(\'' + hmQ(t) + '\');return false">' + hmEsc(t) + '</a><div class="hm-g">' + hmEsc(D.byT[t].record) + '</div></div>').join('');
  return '<div class="hm-skst"><div class="hm-skh W"><div class="hm-skl">Win streaks</div><div class="hm-skrow">' + chips(pick('W'), 'W') + '</div></div>'
    + '<div class="hm-skh L"><div class="hm-skl">Losing streaks</div><div class="hm-skrow">' + chips(pick('L'), 'L') + '</div></div></div>';
}

// The latest game night's streak news (3+ games): streaks that went on, streaks that were snapped
function hmStreakNews(D) {
  const S = (HOME_DATA && HOME_DATA.streaks) || {}, ts = Object.keys(S).filter(t => D.byT[t] && S[t][6]);
  if (!ts.length) return '';
  const night = ts.map(t => S[t][6]).sort((a, b) => hmDate(b) - hmDate(a))[0], on = ts.filter(t => S[t][6] === night);
  const lk = t => '<a href="#" onclick="showTeamDetail(\'' + hmQ(t) + '\');return false">' + hmEsc(t) + '</a>';
  const cont = on.filter(t => S[t][1] >= 3).sort((a, b) => S[b][1] - S[a][1])
    .map(t => lk(t) + ' ' + (S[t][0] === 'W' ? 'won' : 'lost') + ' ' + S[t][1] + ' straight');
  const snap = on.filter(t => S[t][1] === 1 && S[t][8] >= 3).sort((a, b) => S[b][8] - S[a][8])
    .map(t => S[t][0] === 'W' ? lk(t) + ' ended a ' + S[t][8] + '-game losing streak (beat ' + hmEsc(S[t][7]) + ')'
                             : lk(t) + '\u2019s ' + S[t][8] + '-game win streak snapped (lost to ' + hmEsc(S[t][7]) + ')');
  return '<div class="hm-strips hm-skn"><div class="hm-strip s2"><b>Streaks continued ' + hmMD(night) + ':</b> ' + (cont.join(', ') || 'none') + '</div>'
    + '<div class="hm-strip s3"><b>Streaks snapped ' + hmMD(night) + ':</b> ' + (snap.join(', ') || 'none') + '</div></div>';
}

// ---------- Game of the Week + Top Games Coming Up ----------
function hmStar(D, t) {
  const q = D.P.filter(p => p.school === t && p.q === 1);
  const zp = hmZ(D.P.filter(p => p.q === 1).map(p => p.porp)), zb = hmZ(D.P.filter(p => p.q === 1).map(p => p.bpm));
  return q.sort((a, b) => (zp(b.porp) + zb(b.bpm)) - (zp(a.porp) + zb(a.bpm)))[0];
}
function hmGotw(D) {
  if (!D.up.length) return { html: '', id: null };
  const d0 = Math.min(...D.up.map(g => hmDate(g.date)));
  const c = D.up.filter(g => (hmDate(g.date) - d0) / 864e5 < 7);
  const g = c.sort((a, b) => hmWatch(b, D) - hmWatch(a, D))[0];
  const [away, home] = hmSides(g), sc = g.score.split('-'), scr = { [g.winner]: sc[0], [g.loser]: sc[1] };
  const wp = { [g.winner]: g.pregame_model_wp_winner, [g.loser]: 1 - g.pregame_model_wp_winner }, pa = wp[away] * 100;
  const S = (HOME_DATA && HOME_DATA.streaks) || {};
  const side = (t, al) => {
    const T = D.byT[t] || {}, x = S[t], p = hmStar(D, t);
    const dots = x ? x[4].split('').map(r => '<span class="hm-fd ' + r + '"></span>').join('') : '';
    return '<div class="hm-gws ' + al + '">' + hmLg(t, 'hm-gwl') + '<div class="hm-gwn"><a href="#" onclick="showTeamDetail(\'' + hmQ(t) + '\');return false">' + hmEsc(t) + '</a></div>'
      + '<div class="hm-g">' + hmEsc(T.record || '') + ' &middot; ' + hmEsc(T.conference || '') + ' ' + hmEsc(T.conf || '') + '</div>'
      + '<div class="hm-gwr"><span>KenPom <b>#' + (D.kp[t] || '') + '</b></span><span>Torvik <b>#' + (D.tv[t] || '') + '</b></span><span>EvanMiya <b>#' + (D.em[t] || '') + '</b></span></div>'
      + '<div class="hm-gwr"><span>ORtg <b>' + hmF(T.ortg, 1) + '</b></span><span>DRtg <b>' + hmF(T.drtg, 1) + '</b></span><span>Net <b>' + hmS(T.net_rtg, 1) + '</b></span></div>'
      + (x ? '<div class="hm-gwr"><span>Last 5 ' + dots + '</span><span>' + x[0] + x[1] + '</span></div>' : '')
      + (p ? '<div class="hm-gwp">Star: ' + hmPlayer(p.name, p.school) + ' &middot; ' + hmF(p.ppg, 1) + ' pts &middot; ' + hmF(p.porp, 2) + ' PRPG!</div>' : '') + '</div>';
  };
  const where = g.home_team ? 'at ' + hmEsc(home) : (g.host ? 'at ' + hmEsc(g.host) : 'neutral site');
  const mid = '<div class="hm-gwm"><div class="hm-g">' + hmMD(g.date) + (g.time ? ' &middot; ' + hmEsc(g.time) : '') + ' &middot; ' + where + (g.conference ? ' &middot; conference' : '') + '</div>'
    + '<div class="hm-th big">Watch ' + Math.round(hmWatch(g, D)) + '</div><div class="hm-g">both teams\u2019 ranks &times; how close it projects</div>'
    + '<div class="hm-gwsc"><span>' + scr[away] + '</span><i>projected</i><span>' + scr[home] + '</span></div>'
    + '<div class="hm-wpb"><div style="width:' + pa.toFixed(0) + '%"></div></div><div class="hm-wpl"><span>' + pa.toFixed(0) + '%</span><span>win odds</span><span>' + (100 - pa).toFixed(0) + '%</span></div></div>';
  return { html: hmCard('Game of the Week', '<div class="hm-gwb">' + side(away, 'l') + mid + side(home, 'r') + '</div>', "showView('fanmatch')", 't'), id: g };
}
function hmUpcoming(D, skip) {
  const days = [...new Set(D.up.map(g => g.date))].sort((a, b) => hmDate(a) - hmDate(b)).slice(0, 3);
  const g = D.up.filter(x => days.includes(x.date) && x !== skip).sort((a, b) => hmWatch(b, D) - hmWatch(a, D)).slice(0, 16);
  const tile = x => {
    const [away, home] = hmSides(x), sc = x.score.split('-'), scr = { [x.winner]: sc[0], [x.loser]: sc[1] };
    const pa = (x.winner === away ? x.pregame_model_wp_winner : 1 - x.pregame_model_wp_winner) * 100;
    const row = t => '<div class="hm-gr' + (t === x.winner ? ' fav' : '') + '">' + hmLg(t) + '<a class="hm-gn" href="#" onclick="showTeamDetail(\'' + hmQ(t) + '\');return false">' + hmEsc(t) + '</a><span class="hm-g">#' + (D.kp[t] || '') + '</span><span class="hm-gs">' + scr[t] + '</span></div>';
    return '<div class="hm-gt"><div class="hm-gh"><span>' + hmMD(x.date) + (x.time ? ' &middot; ' + hmEsc(x.time) : '') + '</span><span class="hm-th">Watch ' + Math.round(hmWatch(x, D)) + '</span></div>'
      + row(away) + row(home) + '<div class="hm-wpb"><div style="width:' + pa.toFixed(0) + '%"></div></div><div class="hm-wpl"><span>' + pa.toFixed(0) + '%</span><span>' + (100 - pa).toFixed(0) + '%</span></div></div>';
  };
  return hmCard('Top Games Coming Up', g.length ? '<div class="hm-gts" id="hm-gts">' + g.map(tile).join('') + '</div><div class="hm-note">Watch = both teams\u2019 ranks &times; how close the game projects (FanMatch).</div>' : '<div class="hm-g">No games scheduled.</div>', "showView('fanmatch')", 't');
}
function hmFitGames() {   // full rows only, at most 2
  const g = document.getElementById('hm-gts'); if (!g) return;
  const t = [...g.children]; t.forEach(x => x.style.display = '');
  const cols = getComputedStyle(g).gridTemplateColumns.split(' ').length || 1;
  const keep = Math.min(t.length, cols * 2) - (Math.min(t.length, cols * 2) % cols || 0);
  t.forEach((x, i) => { if (i >= Math.max(keep, Math.min(t.length, cols))) x.style.display = 'none'; });
}

// ---------- row 2: Top 10 Players, Regional Award Races, Conference Standings ----------
function hmPlayers(D) {
  const P = D.P.filter(p => (p.min_pct || 0) >= 30);
  HM.pSort = 'porp';
  hmCycler('pl', () => 1, () => {
    const b = +document.getElementById('hm-pb').value, ps = document.getElementById('hm-pp').value, k = HM.pSort;
    const r = P.filter(p => hmPosOk(p, ps) && hmBandOk(p.usage_pct, b) && p[k] != null).sort((x, y) => y[k] - x[k]).slice(0, 10);
    const mx = r.length ? r[0][k] : 1, mn = r.length ? r[r.length - 1][k] : 0;
    const hd = (key, l) => '<th class="hm-srt' + (k === key ? ' on' : '') + '" onclick="HM.pSort=\'' + key + '\';hmStep(\'pl\',0)">' + l + (k === key ? ' &#9660;' : '') + '</th>';
    const cell = (p, key, d) => '<td class="c"' + (k === key ? ' style="' + hmHeat(mx === mn ? 1 : (p[key] - mn) / (mx - mn), HM_C.b) + ';font-weight:700"' : '') + '>' + hmF(p[key], d) + '</td>';
    document.getElementById('hm-pt').innerHTML = r.length ? '<tr><th>#</th><th>Player</th><th>Pos</th><th>Team</th><th>%Poss</th>' + hd('porp', 'PRPG!') + hd('bpm', 'BPM') + hd('box_bpr', 'BPR') + '</tr>'
      + r.map((p, i) => '<tr><td class="c">' + (i + 1) + '</td><td>' + hmPlayer(p.name, p.school) + '</td><td class="c">' + hmEsc(p.pos || '') + '</td><td title="' + hmEsc(p.school) + '">' + hmLg(p.school) + '<span class="hm-tn">' + hmEsc(p.school) + '</span></td><td class="c">' + hmF(p.usage_pct, 1) + '</td>'
        + cell(p, 'porp', 2) + cell(p, 'bpm', 1) + cell(p, 'box_bpr', 2) + '</tr>').join('') : '<tr><td class="hm-g">No qualified players.</td></tr>';
  });
  return '<div class="hm-flt">%Poss band: <select id="hm-pb" onchange="hmStep(\'pl\',0)">' + hmBandOpts() + '</select> Position: <select id="hm-pp" onchange="hmStep(\'pl\',0)">' + hmPosOpts() + '</select> <span class="hm-g">Click PRPG!, BPM or BPR to rank by it. 30%+ of minutes.</span></div><table class="hm-t" id="hm-pt"></table>';
}
function hmAwards(D) {
  // The Hall of Fame's region awards (hall_of_fame.py REG_AW), on this season so far. PRPG! + BPM blended, half each
  // (the All-State rating); the Region POY is left out of the others but can be Freshman.
  const Q = D.P.filter(p => p.q === 1), zp = hmZ(Q.map(p => p.porp)), zb = hmZ(Q.map(p => p.bpm));
  const rat = p => p.bpm == null ? zp(p.porp) : (zp(p.porp) + zb(p.bpm)) / 2;
  const S = [];
  ['North', 'South'].forEach(rg => {
    const qa = Q.filter(p => p.region === rg); if (!qa.length) return;
    const poy = qa.slice().sort((a, b) => rat(b) - rat(a))[0], q = qa.filter(p => p !== poy), real = q.filter(p => !p.fm);
    const zs = hmZ(real.map(p => p.spg)), zk = hmZ(real.map(p => p.bpg)), zd = hmZ(real.map(p => p.drpg)), zi = hmZ(real.map(p => p.ind_drtg));
    const teams = [...new Set(q.map(p => p.school))], zn = hmZ(teams.map(t => (D.byT[t] || {}).net_rtg)), zr = hmZ(teams.map(t => (D.byT[t] || {}).drtg));
    const DEF = p => zs(p.spg) + zk(p.bpg) + .5 * zd(p.drpg) - (p.fm ? 0 : zi(p.ind_drtg)) - 1.5 * zr((D.byT[p.school] || {}).drtg);
    const VAL = p => .5 * (zp(p.porp) + (p.bpm == null ? 0 : zb(p.bpm))) + .5 * zn((D.byT[p.school] || {}).net_rtg);   // half his impact z, half his team's net z
    const top = (arr, f) => arr.slice().sort((a, b) => f(b) - f(a)).slice(0, 5);
    const fr = p => /^fr/i.test(p.cls || '');
    S.push([rg + ' Player of the Year', 'PRPG!+BPM', top(qa, rat), rat, 2]);
    S.push([rg + ' Offensive Player of the Year', 'Pts/g', top(q, p => p.ppg || 0), p => p.ppg, 1]);
    S.push([rg + ' Defensive Player of the Year', 'Def rating', top(q, DEF), DEF, 2]);
    S.push([rg + ' Sixth Man of the Year', 'Rating', top(q.filter(p => p.gp && (p.gs || 0) <= .35 * p.gp), VAL), VAL, 2]);
    S.push([rg + ' Freshman of the Year', 'Rating', top(qa.filter(fr), VAL), VAL, 2]);
  });
  hmCycler('aw', () => S.length, i => {
    if (i < 0) return;
    const [t, lab, r, f, d] = S[i];
    document.getElementById('hm-aw-h').textContent = t + ' (' + (i + 1) + '/' + S.length + ')';
    document.getElementById('hm-aw-t').innerHTML = '<tr><th>#</th><th>Player</th><th>Pos</th><th>Team</th><th>PPG</th><th>' + lab + '</th></tr>' + r.map((p, j) =>
      '<tr' + (j === 0 ? ' class="hm-lead"' : '') + '><td class="c">' + (j + 1) + '</td><td>' + hmPlayer(p.name, p.school) + '</td><td class="c">' + hmEsc(p.pos || '') + '</td><td title="' + hmEsc(p.school) + '">' + hmLg(p.school) + '<span class="hm-tn">' + hmEsc(p.school) + '</span></td><td class="c">' + hmF(p.ppg, 1) + '</td><td class="c"><b>' + hmF(f(p), d) + '</b></td></tr>').join('');
  });
  return hmCyc('aw') + '<table class="hm-t" id="hm-aw-t"></table><div class="hm-note">The Hall of Fame\u2019s region awards, on this season so far.</div>';
}
function hmStandings(D) {
  const confs = {}; D.T.forEach(t => (confs[t.conference] = confs[t.conference] || []).push(t));
  const cu = D.up.filter(g => g.conference);
  const pw = t => cu.reduce((s, g) => s + (g.winner === t ? g.pregame_model_wp_winner : g.loser === t ? 1 - g.pregame_model_wp_winner : 0), 0);
  const pg = t => cu.filter(g => g.winner === t || g.loser === t).length;
  // RSOS (remaining strength of schedule) and its state rank, toughest first, as on Team Stats
  const rr = {}; D.T.filter(t => t.rsos != null).sort((a, b) => b.rsos - a.rsos).forEach((t, i) => rr[t.team] = i + 1);
  const C = Object.keys(confs).sort().map(c => [c, confs[c].map(t => {
    const [w, l] = String(t.conf || '0-0').split('-').map(Number), x = pw(t.team);
    return [t.team, t.conf || '0-0', t.record, D.kp[t.team], Math.round(w + x) + '-' + Math.round(l + pg(t.team) - x), w - l, w + x, t.rsos, rr[t.team]];
  }).sort((a, b) => b[5] - a[5] || b[6] - a[6])]);
  hmCycler('cs', () => C.length, i => {
    if (i < 0) return;
    const [c, r] = C[i];
    document.getElementById('hm-cs-h').textContent = c + ' (' + (i + 1) + '/' + C.length + ')';
    document.getElementById('hm-cs-t').innerHTML = '<tr><th>#</th><th>Team</th><th>Conf</th><th>Overall</th><th>Rank</th><th>RSOS</th><th title="Projected conference record">Proj.</th></tr>' + r.map((x, j) =>
      '<tr><td class="c">' + (j + 1) + '</td><td>' + hmTeam(x[0]) + '</td><td class="c"><b>' + x[1] + '</b></td><td class="c">' + hmEsc(x[2]) + '</td><td class="c">#' + x[3] + '</td><td class="c">' + (x[7] != null ? hmF(x[7], 1) + '<span class="hm-rr">#' + x[8] + '</span>' : '&mdash;') + '</td><td class="c">' + x[4] + '</td></tr>').join('');
  });
  return hmCyc('cs') + '<table class="hm-t hm-cst" id="hm-cs-t"></table><div class="hm-note">Sorted by conference record, then projected conference record (FanMatch odds of the games left). RSOS: average net rating of the in-state opponents still to play, state rank (#1 = toughest).</div>';
}

// ---------- player tiles ----------
function hmPlayerTiles(D) {
  const G = (HOME_DATA && HOME_DATA.gs) || {}, h = G.hot, c = G.cold, top = G.top || [];
  const pl = (n, s) => DATA.some(p => p.name === n && p.school === s) ? hmPlayer(n, s) : hmEsc(n);
  const t1 = h ? hmTile('hm-hot', '&#128293;', 'Hottest player &middot; 30 days', '<div class="hm-hcn">' + pl(h[1], h[2]) + '</div><div class="hm-tl">' + hmEsc(h[2]) + ' &middot; ' + hmF(h[3], 1) + ' game score a game, up ' + hmF(h[0], 1) + ' on before</div>') : '';
  const t2 = c ? hmTile('hm-cold', '&#10052;', 'Coldest player &middot; 30 days', '<div class="hm-hcn">' + pl(c[1], c[2]) + '</div><div class="hm-tl">' + hmEsc(c[2]) + ' &middot; ' + hmF(c[3], 1) + ' game score a game, down ' + hmF(-c[0], 1) + ' on before</div>') : '';
  hmCycler('pg', () => top.length, i => {
    const e = document.getElementById('hm-pg'), cy = document.getElementById('hm-pg-c');
    if (i < 0) { e.innerHTML = '<div class="hm-hcn">None</div><div class="hm-tl">No player game last night made the season top 100</div>'; cy.style.display = 'none'; return; }
    const x = top[i];
    e.innerHTML = '<div class="hm-hcn">#' + x[0] + ' ' + pl(x[1], x[2]) + '</div><div class="hm-tl">' + x[5] + ' pts, ' + x[6] + ' reb, ' + x[7] + ' ast vs ' + hmEsc(x[3]) + ' &middot; game score ' + x[4] + ' &middot; ' + (i + 1) + ' of ' + top.length + '</div>' + hmBox(x[8], x[2], x[3], 'hm-bxb');
    cy.style.display = top.length > 1 ? 'flex' : 'none';
  });
  // Line of the week: the best Hollinger game scores of the 7 days ending last night (FanMatch's lines o' the night), top 5
  const end = D.lastS ? hmDate(D.lastS) : null, L = [];
  if (end) [D.sl.lines_of_night || {}, D.sl.lines_of_night_2 || {}].forEach((src, k) => Object.entries(src).forEach(([d, v]) => {
    const age = (end - hmDate(d)) / 864e5;
    if (age >= 0 && age < 7) (k ? v : [v]).forEach(x => x && L.push(Object.assign({ date: d }, x)));
  }));
  L.sort((a, b) => b.game_score - a.game_score).splice(5);
  hmCycler('lo', () => L.length, i => {
    const e = document.getElementById('hm-lo'), cy = document.getElementById('hm-lo-c');
    if (i < 0) { e.innerHTML = '<div class="hm-hcn">None</div>'; cy.style.display = 'none'; return; }
    const x = L[i], g = D.fm.find(g => g.date === x.date && g.score && (g.winner === x.team || g.loser === x.team));
    const opp = g ? (g.winner === x.team ? g.loser : g.winner) : '';
    e.innerHTML = '<div class="hm-hcn">' + pl(x.name, x.team) + '</div><div class="hm-tl">' + x.pts + ' pts, ' + x.reb + ' reb, ' + x.ast + ' ast'
      + (opp ? ' vs ' + hmEsc(opp) : '') + ' &middot; ' + hmMD(x.date) + ' &middot; game score ' + hmF(x.game_score, 1) + ' &middot; ' + (i + 1) + ' of ' + L.length + '</div>'
      + (g ? hmBox(g.date, g.winner, g.loser, 'hm-bxb') : '');
    cy.style.display = L.length > 1 ? 'flex' : 'none';
  });
  return '<div class="hm-tiles">' + t1 + t2 + hmTile('hm-ups', '&#9889;', 'Last night &middot; season top 100 games', '<div id="hm-pg"></div>', 'pg')
    + hmTile('hm-star', '&#11088;', 'Line of the week', '<div id="hm-lo"></div>', 'lo') + '</div>';
}

// ---------- row 3: Stat Leaders, Team Leaders, Record Watch ----------
function hmStatLeaders(D) {
  const AP = D.P.filter(p => (p.min_pct || 0) >= 30 && p.gp);
  const pg = (p, k) => (p[k] || 0) / p.gp;
  const SC = [['True Shooting %', 'ts_pct', 'TS%', p => (p.min_pct || 0) >= 50 && pg(p, 'fga') + 0.44 * pg(p, 'fta') >= 9.2, 0, '50%+ of minutes, 9.2+ shot attempts a game'],
    ['3-Point Shooters', 'tpp', '3P%', p => pg(p, 'tpa') >= 2.5, 0, '2.5+ threes a game'], ['Free Throw %', 'ftp', 'FT%', p => pg(p, 'fta') >= 2.5, 0, '2.5+ free throws a game'],
    ['Playmakers', 'ast_rate', 'ARate', null, 0], ['Ball Security', 'tov_pct', 'TO%', p => (p.usg_pct || 0) >= 18, 1, 'lowest, 18%+ usage'],
    ['Offensive Rebounders', 'oreb_pct', 'OREB%', null, 0], ['Defensive Rebounders', 'dreb_pct', 'DREB%', null, 0],
    ['Thieves', 'stl_pct', 'Stl%', null, 0], ['Shot Blockers', 'blk_pct', 'Blk%', null, 0],
    ['Highest Usage', 'usg_pct', 'Usg%', null, 0], ['Offensive Rating', 'ind_ortg', 'ORtg', p => (p.usage_pct || 0) >= 20, 0, '20%+ %Poss']];
  hmCycler('sl', () => SC.length, i => {
    if (i < 0) return;
    const [t, k, lab, f, low, nt] = SC[i], b = +document.getElementById('hm-sb').value, ps = document.getElementById('hm-sp').value;
    HM.sl = k;
    document.getElementById('hm-sl-h').textContent = t + ' (' + (i + 1) + '/' + SC.length + ')';
    const r = AP.filter(p => p[k] != null && (!f || f(p)) && hmPosOk(p, ps) && hmBandOk(p.usage_pct, b)).sort((x, y) => low ? x[k] - y[k] : y[k] - x[k]).slice(0, 10);
    document.getElementById('hm-sl-n').textContent = 'Qualifies: ' + (nt || '30%+ of minutes');
    if (!r.length) { document.getElementById('hm-sl-t').innerHTML = '<tr><td class="hm-g">No qualified players in this band</td></tr>'; return; }
    const v = r.map(p => p[k]), mx = Math.max(...v), mn = Math.min(...v);
    document.getElementById('hm-sl-t').innerHTML = '<tr><th>#</th><th>Player</th><th>Pos</th><th>Team</th><th>%Poss</th><th>' + lab + '</th></tr>' + r.map((p, j) =>
      '<tr><td class="c">' + (j + 1) + '</td><td>' + hmPlayer(p.name, p.school) + '</td><td class="c">' + hmEsc(p.pos || '') + '</td><td title="' + hmEsc(p.school) + '">' + hmLg(p.school) + '<span class="hm-tn">' + hmEsc(p.school) + '</span></td><td class="c">' + hmF(p.usage_pct, 1) + '</td>'
      + '<td class="c" style="font-weight:700;' + hmHeat(mx === mn ? 1 : (low ? mx - p[k] : p[k] - mn) / (mx - mn), HM_C.b) + '">' + hmF(p[k], 1) + '</td></tr>').join('');
  });
  return hmCyc('sl') + '<div class="hm-flt">%Poss band: <select id="hm-sb" onchange="hmStep(\'sl\',0)">' + hmBandOpts() + '</select> Position: <select id="hm-sp" onchange="hmStep(\'sl\',0)">' + hmPosOpts() + '</select></div><table class="hm-t" id="hm-sl-t"></table><div class="hm-note" id="hm-sl-n"></div>';
}
function hmTeamLeaders(D) {
  const TC = [['Effective FG%', 'efg_pct', 'eFG%', 0], ['Turnover %', 'tov_pct', 'TO%', 1], ['Offensive Rebound %', 'oreb_pct', 'OR%', 0], ['Free Throw Rate', 'ft_rate', 'FTR', 0],
    ['Defense: Opp eFG%', 'opp_efg_pct', 'Opp eFG%', 1], ['Defense: Forced TO%', 'opp_tov_pct', 'Opp TO%', 0], ['Defensive Rebound %', 'dreb_pct', 'DR%', 0], ['Defense: Opp FT Rate', 'opp_ft_rate', 'Opp FTR', 1],
    ['Fastest Tempo', 'tempo', 'Tempo', 0], ['Slowest Tempo', 'tempo', 'Tempo', 1], ['3-Point Attempt Rate', 'tpa_pct', '3PA%', 0], ['Assist Rate', 'ast_pct', 'Ast%', 0],
    ['Luckiest', 'luck', 'Luck', 0], ['Unluckiest', 'luck', 'Luck', 1]];
  hmCycler('tl', () => TC.length, i => {
    if (i < 0) return;
    const [t, k, lab, low] = TC[i];
    document.getElementById('hm-tl-h').textContent = t + ' (' + (i + 1) + '/' + TC.length + ')';
    const r = D.T.filter(x => x[k] != null).sort((a, b) => low ? a[k] - b[k] : b[k] - a[k]).slice(0, 10), v = r.map(x => x[k]), mx = Math.max(...v), mn = Math.min(...v);
    HM.tl = [k, r.length ? r[0].team : ''];
    document.getElementById('hm-tl-t').innerHTML = '<tr><th>#</th><th>Team</th><th>' + lab + '</th></tr>' + r.map((x, j) =>
      '<tr><td class="c">' + (j + 1) + '</td><td>' + hmTeam(x.team) + ' <span class="hm-g">' + hmEsc(x.record) + '</span></td><td class="c" style="font-weight:700;' + hmHeat(mx === mn ? 1 : (low ? mx - x[k] : x[k] - mn) / (mx - mn), HM_C.o) + '">'
      + (k === 'luck' ? hmS(x[k], 3) : hmF(x[k], 1)) + '</td></tr>').join('');
  });
  return hmCyc('tl') + '<table class="hm-t" id="hm-tl-t"></table>';
}
function hmRecordWatch() {
  const R = (HOME_DATA && HOME_DATA.recw) || [], S = [['Players', R.filter(r => r[1])], ['Teams', R.filter(r => !r[1])]];
  const f = v => Number.isInteger(v) ? v : Number(v).toFixed(1);
  hmCycler('rw', () => S.length, i => {
    if (i < 0) return;
    const [t, r] = S[i];
    document.getElementById('hm-rw-h').textContent = t + ' (' + (i + 1) + '/' + S.length + ')';
    document.getElementById('hm-rw-t').innerHTML = r.length ? '<tr><th>Stat</th><th>Leader</th><th>Now</th><th>All-time</th><th>Record</th></tr>' + r.map(x =>
      '<tr' + (x[5] === 1 ? ' class="hm-lead"' : '') + '><td>' + hmEsc(x[0]) + '</td><td>' + (x[1] ? hmPlayer(x[2], x[3]) + '<div class="hm-g">' + hmLg(x[3]) + hmEsc(x[3]) + '</div>' : hmTeam(x[2]) + ' <span class="hm-g">' + hmEsc(x[3]) + '</span>')
      + '</td><td class="c"><b>' + f(x[4]) + '</b></td><td class="c"><b class="hm-rk' + (x[5] === 1 ? ' one' : '') + '">' + (x[5] === 1 ? 'New #1' : '#' + x[5]) + '</b></td><td class="c">' + f(x[6]) + '<div class="hm-g">' + hmEsc(x[7]) + ', ' + hmEsc(x[8]) + '</div></td></tr>').join('')
      : '<tr><td class="hm-g">No leader on an all-time top-10 pace yet.</td></tr>';
  });
  return hmCyc('rw') + '<table class="hm-t hm-rw" id="hm-rw-t"></table><div class="hm-note">This season\u2019s leader in each stat that would make the state\u2019s all-time top 10 (the Record Book, 2016-17 on). Season so far.</div>';
}

// ---------- row 4: Resumes, Schedules, Conference Strength ----------
function hmResumes(D) {
  // South WAB and North WAB (the WAB tab's regional resumes, bubble = #24): WAB, Win / Loss Quality, Exp. Bubble Wins
  const W = (typeof WAB_SIM_2627 !== 'undefined' && WAB_SIM_2627) || {};
  const R = [['South', W.south || []], ['North', W.north || []]].filter(x => x[1].length);
  const sg = v => (v > 0 ? '+' : '') + Number(v).toFixed(2);
  hmCycler('rs', () => R.length, i => {
    if (i < 0) { document.getElementById('hm-rs-t').innerHTML = '<tr><td class="hm-g">No resumes yet.</td></tr>'; return; }
    const [reg, rows] = R[i];
    HM.rs = reg;
    document.getElementById('hm-rs-h').textContent = reg + ' WAB (' + (i + 1) + '/' + R.length + ')';
    const r = rows.filter(w => w.wab != null).sort((a, b) => b.wab - a.wab).slice(0, 10), mx = r.length ? r[0].wab : 1;
    document.getElementById('hm-rs-t').innerHTML = '<tr><th>#</th><th>Team</th><th>WAB</th><th title="Win Quality: each win is worth 1 minus the bubble team\u2019s chance to win that game">Win Q</th>'
      + '<th title="Loss Quality: each loss costs the bubble team\u2019s chance to win that game">Loss Q</th><th title="Expected Bubble Wins: wins a team right on the cutline (#24 in the region) would get against this schedule">Exp. BW</th></tr>'
      + r.map((w, k) => '<tr><td class="c">' + (k + 1) + '</td><td>' + hmTeam(w.team) + ' <span class="hm-g">' + hmEsc(D.byT[w.team] ? D.byT[w.team].record : '') + '</span></td>'
        + '<td class="c" style="font-weight:700;' + hmHeat(mx > 0 ? Math.max(0, w.wab) / mx : 0, HM_C.g) + '">' + hmS(w.wab, 1) + '</td>'
        + (w.wq != null ? '<td class="c">' + sg(w.wq) + '</td><td class="c">' + sg(w.lq) + '</td><td class="c">' + Number(w.ebw).toFixed(2) + '</td>' : '<td class="c">&mdash;</td><td class="c">&mdash;</td><td class="c">&mdash;</td>') + '</tr>').join('');
  });
  return hmCyc('rs') + '<table class="hm-t hm-cst" id="hm-rs-t"></table>';
}
// See all -> Misc, WAB, on the region the card shows
function hmOpenWab() {
  showView('storylines');
  slSwitchTab('wab', 'WAB');
  if (HM.rs && typeof slWabFilter === 'function') slWabFilter(HM.rs);
}
function hmSchedules(D) {
  const r = D.T.filter(t => t.sos != null).sort((a, b) => b.sos - a.sos).slice(0, 10), mx = r.length ? r[0].sos : 1;
  return '<table class="hm-t"><tr><th>#</th><th>Team</th><th>SOS</th><th>NCSOS</th></tr>' + r.map((t, i) => '<tr><td class="c">' + (i + 1) + '</td><td>' + hmTeam(t.team) + ' <span class="hm-g">' + hmEsc(t.record) + '</span></td><td class="c" style="' + hmHeat(t.sos / (mx || 1), HM_C.g) + '"><b>' + hmS(t.sos, 1) + '</b></td><td class="c">' + hmS(t.ncsos, 1) + '</td></tr>').join('') + '</table>';
}
function hmConfStrength(D) {
  // Avg net and T-3 Net (the three best teams' average) from today's ratings; Record / Win%: non-conference games
  // (the Conferences tab's default view, CONF_FF)
  const c = {}; D.T.forEach(t => (c[t.conference] = c[t.conference] || []).push(t.net_rtg));
  const nc = {}; (((typeof CONF_FF !== 'undefined' && CONF_FF[activeSeason]) || {}).nonconf || []).forEach(r => nc[r.conf] = r);
  const r = Object.keys(c).map(k => { const v = c[k].slice().sort((a, b) => b - a);
    return [k, v.length, v.reduce((a, b) => a + b, 0) / v.length, v.slice(0, 3).reduce((a, b) => a + b, 0) / Math.min(3, v.length), nc[k]]; }).sort((a, b) => b[2] - a[2]);
  return '<table class="hm-t hm-cst"><tr><th>#</th><th>Conference</th><th>Teams</th><th title="Non-conference record">Record</th><th title="Non-conference win %">Win%</th>'
    + '<th title="Average net rating of the conference\u2019s three best teams">T-3 Net</th><th>Avg net</th></tr>'
    + r.map((x, i) => '<tr><td class="c">' + (i + 1) + '</td><td>' + hmEsc(x[0]) + '</td><td class="c">' + x[1] + '</td>'
      + '<td class="c">' + (x[4] ? x[4].w + '-' + x[4].l : '&mdash;') + '</td><td class="c">' + (x[4] && x[4].win_pct != null ? (x[4].win_pct * 100).toFixed(1) : '&mdash;') + '</td>'
      + '<td class="c">' + hmS(x[3], 1) + '</td><td class="c" style="font-weight:700;' + hmHeat((x[2] + 10) / 20, HM_C.p) + '">' + hmS(x[2], 1) + '</td></tr>').join('') + '</table>';
}

// Efficiency Landscape (EvanMiya's chart): every team with a net rating of 0 or better at its offense (ORtg - 100, up)
// and defense (100 - DRtg, right), so net = the sum. EvanMiya's five areas, split where offense + defense = a past
// playoff round's average net (HOME_DATA.rounds, from the box scores): Title Favorites from the title game teams',
// Final Four Potential from the Final Four teams', Hit-or-Miss from the Elite Eight teams', Happy To Be Here from the
// playoff field's (Round 1, byes included), The Rest below.
// the chart's text styles: the page's CSS and the downloaded image's (an SVG drawn to a canvas sees no page CSS)
const HM_LS_CSS = ".hm-ls-n{font-size:17px;font-style:italic;font-weight:600;fill:#111;font-family:Georgia,'Times New Roman',serif}"
  + '.hm-ls-s{font-size:10px;fill:#333;font-family:Inter,system-ui,Arial,sans-serif}.hm-ls-t{font-size:12px;fill:#6b7885;font-family:Inter,system-ui,Arial,sans-serif}'
  + '.hm-ls-a{font-size:13px;font-weight:600;fill:#3d4a57;font-family:Inter,system-ui,Arial,sans-serif}';
const HM_LS_AREAS = [
  ['The Rest', '', null, '#dbe8f6'],
  ['Happy To Be Here', 'Playoff-level. Just make the', 'Round 1', '#eef4fb', 'playoffs, then we\u2019ll see'],
  ['Hit-or-Miss', 'Elite Eight-level. Some make noise', 'Elite Eight', '#ffffff', 'in March, others flame out'],
  ['Final Four Potential', 'Talented enough for a deep', 'Final Four', '#fbf4e8', 'run when playing well'],
  ['Title Favorites', 'Net of the average team', 'Title game', '#f5e2c4', 'in the state title game']];
function hmLandscape(D) {
  const T = D.T.filter(t => t.ortg > 0 && t.drtg > 0 && t.net_rtg >= 0), RR = ((HOME_DATA && HOME_DATA.rounds) || {}).rows || [];
  if (!T.length) return '<div class="hm-g">No ratings yet.</div>';
  const net = nm => { const r = RR.find(x => x[0] === nm); return r ? r[1] : null; };
  const A = HM_LS_AREAS.map(a => ({ name: a[0], s1: a[1], s2: a[4] || '', from: a[2] ? net(a[2]) : -999, fill: a[3] })).filter(a => a.from != null);
  // bottom left is 0, 0 (an average offense and defense); a team below average on one side sits on that edge
  const X = t => 100 - t.drtg, Y = t => t.ortg - 100, W = 1100, H = 620, ml = 40, mr = 8, mt = 8, mb = 38;
  const xs = T.map(X), ys = T.map(Y), x0 = 0, x1 = Math.max(...xs) + 1, y0 = 0, y1 = Math.max(...ys) + 1;
  const sx = v => ml + (v - x0) / (x1 - x0) * (W - ml - mr), sy = v => H - mb - (v - y0) / (y1 - y0) * (H - mt - mb);
  const P = (x, y) => sx(x).toFixed(1) + ',' + sy(y).toFixed(1);
  const hmLsXY = t => [Math.max(ml + 15, Math.min(W - mr - 15, sx(X(t)))), Math.max(mt + 15, Math.min(H - mb - 15, sy(Y(t))))];
  const lo = x0 - 60, hi = x1 + 60, band = (a, b) => P(lo, a - lo) + ' ' + P(hi, a - hi) + ' ' + P(hi, b - hi) + ' ' + P(lo, b - lo);
  let g = '<defs><clipPath id="hm-ls-clip"><rect x="' + ml + '" y="' + mt + '" width="' + (W - ml - mr) + '" height="' + (H - mt - mb) + '"/></clipPath></defs><g clip-path="url(#hm-ls-clip)">';
  A.forEach((a, i) => g += '<polygon points="' + band(a.from, i + 1 < A.length ? A[i + 1].from : 999) + '" fill="' + a.fill + '"/>');
  for (let v = Math.ceil(x0 / 5) * 5; v <= x1; v += 5) g += '<line x1="' + sx(v) + '" x2="' + sx(v) + '" y1="' + mt + '" y2="' + (H - mb) + '" stroke="#000" stroke-opacity=".06"/>';
  for (let v = Math.ceil(y0 / 5) * 5; v <= y1; v += 5) g += '<line x1="' + ml + '" x2="' + (W - mr) + '" y1="' + sy(v) + '" y2="' + sy(v) + '" stroke="#000" stroke-opacity=".06"/>';
  A.slice(1).forEach(a => g += '<line x1="' + sx(lo) + '" y1="' + sy(a.from - lo) + '" x2="' + sx(hi) + '" y2="' + sy(a.from - hi) + '" stroke="#2b2b2b" stroke-opacity=".7" stroke-width="2" stroke-dasharray="3 6" stroke-linecap="round"/>');
  // each area's label: on the middle of its band, where it sits farthest from the logos
  const pts = T.map(t => hmLsXY(t)), bw = 196, bh = 48, cmin = Math.min(...T.map(t => X(t) + Y(t))) - 3;
  const placed = [];
  A.forEach((a, i) => {
    const top = i + 1 < A.length ? A[i + 1].from : Math.max(...T.map(t => X(t) + Y(t))) + 4, bot = i === 0 ? Math.max(cmin, x0 + y0) : a.from, mid = (bot + top) / 2;
    let best = null;
    for (let k = 0; k <= 60 * 5; k++) {
      const m = bot + (top - bot) * (0.25 + 0.125 * (k % 5)), x = x0 + (x1 - x0) * Math.floor(k / 5) / 60, y = m - x, cx = sx(x), cy = sy(y);
      if (cx - bw / 2 < ml + 2 || cx + bw / 2 > W - mr - 2 || cy - bh / 2 < mt + 2 || cy + bh / 2 > H - mb - 2) continue;
      const d = Math.min(...pts.map(([px, py]) => Math.max(Math.abs(px - cx) - bw / 2, Math.abs(py - cy) - bh / 2)),
        ...placed.map(([px, py]) => Math.max(Math.abs(px - cx) - bw, Math.abs(py - cy) - bh)));
      if (!best || d > best[2]) best = [cx, cy, d];
    }
    if (!best) return;
    placed.push(best);
    const [cx, cy] = best, h = a.s1 ? bh : 30;
    g += '<g class="hm-ls-area"><rect x="' + (cx - bw / 2) + '" y="' + (cy - h / 2) + '" width="' + bw + '" height="' + h + '" rx="' + (h / 2) + '" fill="#fff" stroke="#1d1d1d" stroke-width="1.5"/>'
      + '<text x="' + cx + '" y="' + (cy - h / 2 + 19) + '" text-anchor="middle" class="hm-ls-n">' + a.name + '</text>'
      + (a.s1 ? '<text x="' + cx + '" y="' + (cy - h / 2 + 32) + '" text-anchor="middle" class="hm-ls-s">' + a.s1 + '</text><text x="' + cx + '" y="' + (cy - h / 2 + 43) + '" text-anchor="middle" class="hm-ls-s">' + a.s2 + '</text>' : '') + '</g>';
  });
  g += '</g>';
  let ax = '';
  for (let v = Math.ceil(x0 / 5) * 5; v <= x1; v += 5) ax += '<text x="' + sx(v) + '" y="' + (H - mb + 15) + '" text-anchor="middle" class="hm-ls-t">' + (v > 0 ? '+' : '') + v + '</text>';
  for (let v = Math.ceil(y0 / 5) * 5; v <= y1; v += 5) ax += '<text x="' + (ml - 6) + '" y="' + (sy(v) + 4) + '" text-anchor="end" class="hm-ls-t">' + (v > 0 ? '+' : '') + v + '</text>';
  ax += '<text x="' + ((ml + W - mr) / 2) + '" y="' + (H - 6) + '" text-anchor="middle" class="hm-ls-a">Defense: points per 100 possessions better than average (100 &minus; DRtg) &rarr;</text>'
    + '<text transform="translate(13 ' + ((mt + H - mb) / 2) + ') rotate(-90)" text-anchor="middle" class="hm-ls-a">Offense: ORtg &minus; 100 &rarr;</text>';
  const dots = T.slice().sort((a, b) => a.net_rtg - b.net_rtg).map(t => {
    const [cx, cy] = hmLsXY(t), s = 30, lg = TEAM_LOGOS[t.team];
    const tip = '<title>' + hmEsc(t.team) + ' (' + hmEsc(t.record || '') + '): ORtg ' + t.ortg.toFixed(1) + ', DRtg ' + t.drtg.toFixed(1) + ', net +' + t.net_rtg.toFixed(1) + '</title>';
    return '<g class="hm-ls-p" onclick="showTeamDetail(\'' + hmQ(t.team) + '\')">' + tip
      + (lg ? '<image href="' + lg + '" x="' + (cx - s / 2).toFixed(1) + '" y="' + (cy - s / 2).toFixed(1) + '" width="' + s + '" height="' + s + '" preserveAspectRatio="xMidYMid meet"/>'
        : '<circle cx="' + cx.toFixed(1) + '" cy="' + cy.toFixed(1) + '" r="7" fill="#4a86c8"/>') + '</g>';
  }).join('');
  const rs = ((HOME_DATA && HOME_DATA.rounds) || {}).seasons || [], yrs = rs.map(k => '20' + k.slice(0, 2) + '-' + k.slice(2));
  const cuts = A.slice(1).map(a => a.name + ' +' + a.from.toFixed(1)).join(', ');
  HM.lsAsOf = D.lastS || '';
  return '<div class="hm-ls-bar"><button onclick="hmLsDownload(this)">Download image</button></div><svg class="hm-ls" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="xMidYMid meet">' + g + ax + dots + '</svg>'
    + '<div class="hm-note">Teams with a net rating of 0 or better; 0, 0 is an average offense and defense, and a team below average on one side sits on that edge. The areas start at the average net of past playoff teams: '
    + 'Happy To Be Here at the playoff field\u2019s, Hit-or-Miss at the Elite Eight\u2019s, Final Four Potential at the Final Four\u2019s, Title Favorites at the title game\u2019s ('
    + cuts + (rs.length ? '; ' + rs.length + ' seasons, ' + yrs[0] + ' to ' + yrs[yrs.length - 1] + ', no 2019-20' : '') + '). Hover a logo for its ratings.</div>';
}

// Download image: the chart with a title and its note, as a PNG (2x). The logos are inlined as data URLs first, so the
// canvas isn't tainted (same-site files; on file:// the browser refuses and the button says so)
async function hmLsDownload(btn) {
  const svg = document.querySelector('.hm-ls'); if (!svg) return;
  const lab = btn.textContent; btn.textContent = 'Making image\u2026'; btn.disabled = true;
  try {
    const ns = 'http://www.w3.org/2000/svg', c = svg.cloneNode(true);
    c.setAttribute('xmlns', ns); c.setAttribute('width', 1100); c.setAttribute('height', 620);
    const st = document.createElementNS(ns, 'style'); st.textContent = HM_LS_CSS; c.insertBefore(st, c.firstChild);
    c.querySelectorAll('title').forEach(t => t.remove());
    await Promise.all([...c.querySelectorAll('image')].map(async im => {
      const b = await (await fetch(im.getAttribute('href'))).blob();
      im.setAttribute('href', await new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = no; r.readAsDataURL(b); }));
    }));
    const url = URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(c)], { type: 'image/svg+xml;charset=utf-8' }));
    const img = await new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = no; i.src = url; });
    const S = 2, W = 1100, top = 96, note = ((svg.parentNode.querySelector('.hm-note') || {}).textContent || '').replace(/ Hover a logo for its ratings\.$/, '');
    const cv = document.createElement('canvas'), x = cv.getContext('2d');
    x.font = '13px Inter, system-ui, Arial, sans-serif';
    const lines = [], words = note.split(' '); let ln = '';
    words.forEach(w => { if (x.measureText(ln + w).width > W - 60) { lines.push(ln.trim()); ln = ''; } ln += w + ' '; });
    if (ln.trim()) lines.push(ln.trim());
    const H = top + 620 + 18 + lines.length * 18 + 16;
    cv.width = W * S; cv.height = H * S; x.scale(S, S);
    x.fillStyle = '#fff'; x.fillRect(0, 0, W, H);
    x.fillStyle = '#111'; x.textAlign = 'center';
    x.font = 'bold 34px Inter, system-ui, Arial, sans-serif'; x.fillText('California Community College Efficiency Landscape', W / 2, 44);
    x.font = '15px Inter, system-ui, Arial, sans-serif'; x.fillStyle = '#444';
    x.fillText('Offense and defense in points per 100 possessions above or below the average California community college team' + (HM.lsAsOf ? ', through ' + HM.lsAsOf : ''), W / 2, 72);
    x.drawImage(img, 0, top, W, 620);
    x.font = '13px Inter, system-ui, Arial, sans-serif'; x.fillStyle = '#6b7885'; x.textAlign = 'left';
    lines.forEach((l, i) => x.fillText(l, 30, top + 620 + 22 + i * 18));
    URL.revokeObjectURL(url);
    const png = await new Promise(ok => cv.toBlob(ok, 'image/png'));
    const a = document.createElement('a'); a.href = URL.createObjectURL(png);
    a.download = 'efficiency-landscape-' + (HM.lsAsOf || '').replace(/\//g, '-') + '.png';
    document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 4000);
    btn.textContent = lab;
  } catch (e) {
    btn.textContent = 'Image needs the live site';
    setTimeout(() => btn.textContent = lab, 3000);
  }
  btn.disabled = false;
}

function hmStrips(D) {
  const avg = t => (D.kp[t] + (D.tv[t] || D.N) + (D.em[t] || D.N)) / 3, spread = t => Math.max(D.kp[t], D.tv[t] || 0, D.em[t] || 0) - Math.min(D.kp[t], D.tv[t] || D.N, D.em[t] || D.N);
  const top40 = D.T.map(t => t.team).sort((a, b) => avg(a) - avg(b)).slice(0, 40), dis = top40.sort((a, b) => spread(b) - spread(a))[0];
  return '<div class="hm-strips"><div class="hm-strip"><b>Most disputed:</b> ' + (dis ? hmEsc(dis) + ' is #' + D.kp[dis] + ' KenPom, #' + D.tv[dis] + ' Torvik, #' + D.em[dis] + ' EvanMiya' : '') + '</div>'
    + '<div class="hm-strip s2"><b>Undefeated:</b> ' + (Object.entries((HOME_DATA && HOME_DATA.streaks) || {}).filter(([t, x]) => x[3] === 0 && x[2] > 0 && D.byT[t]).map(([t, x]) => hmEsc(t) + ' ' + x[2] + '-0').join(', ') || 'none') + '</div></div>';
}

function renderHome() {
  const el = document.getElementById('home-view'); if (!el) return;
  if (HM.built) { hmFitGames(); return; }
  let D; try { D = hmData(); } catch (e) { el.innerHTML = '<div class="hm-g" style="padding:20px">Home could not load: ' + hmEsc(e.message) + '</div>'; return; }
  // the Efficiency Landscape is off Home (12/30): only at index.html#landscape, rebuilt with the page every build
  if (location.hash === '#landscape') {
    el.innerHTML = '<div class="hm-sec">' + hmCard('Efficiency Landscape', hmLandscape(D), "showView('team')", 'o') + '</div>';
    return;
  }
  const gw = hmGotw(D);
  const sec = (cls, ...c) => '<div class="hm-sec ' + cls + '">' + c.join('') + '</div>';
  el.innerHTML = sec('', hmCard('Top 10 Teams', hmTop10(D), "showView('team')", 'o'), hmCard('KenPom vs Torvik vs EvanMiya', hmSystems(D), hmMiscTab('trank', 'T-Rank'), 'o'), hmCard('Last Night', hmLastNight(D), "showView('fanmatch')", 't'))
    + hmTeamTiles(D) + hmStreaks(D) + hmStreakNews(D) + gw.html + hmUpcoming(D, gw.id)
    + sec('hm-wide1', hmCard('Top 10 Players', hmPlayers(D), 'hmOpenAdv()', 'b'), hmCard('Regional Award Races', hmAwards(D), 'hmOpenAwards()', 'b'), hmCard('Conference Standings', hmStandings(D), hmMiscTab('conf', 'Conferences'), 'p'))
    + hmPlayerTiles(D) + hmStrips(D)
    + sec('', hmCard('Stat Leaders', hmStatLeaders(D), 'hmOpenAdv(HM.sl)', 'b'), hmCard('Team Leaders', hmTeamLeaders(D), 'hmOpenTeamStat()', 'o'), hmCard('Record Watch', hmRecordWatch(), hmMiscTab('records', 'Records'), 'g'))
    + sec('', hmCard('Top Resumes', hmResumes(D), 'hmOpenWab()', 'g'), hmCard('Toughest Schedules', hmSchedules(D), "showView('team')", 'g'), hmCard('Conference Strength', hmConfStrength(D), hmMiscTab('conf', 'Conferences'), 'p'));
  Object.keys(HM.st).forEach(id => hmStep(id, 0));
  HM.built = true;
  hmFitGames();
  window.addEventListener('resize', hmFitGames);
}

(function () {
  const css = `
#home-view{padding:6px 0 30px}#home-view>*{margin-bottom:14px}
.hm-sec{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:14px;align-items:start}
@media (min-width:1300px){.hm-sec.hm-wide1{grid-template-columns:minmax(0,1.25fr) minmax(0,1.1fr) minmax(0,1fr)}}
.hm-card{background:#fff;border:1px solid #e1e6ec;border-radius:4px;overflow:hidden;container-type:inline-size}
.hm-ch{display:flex;justify-content:space-between;align-items:center;background:#242f3c;color:#fff;font-weight:700;font-size:16px;padding:8px 10px 8px 14px;border-bottom:4px solid var(--k)}
.hm-arr{color:#fff!important;text-decoration:none!important;font-size:13px;font-weight:600;display:inline-flex;align-items:center;gap:6px;padding:5px 12px;min-height:30px;box-sizing:border-box;border:1px solid rgba(255,255,255,.35);border-radius:4px}
.hm-arr b{font-size:20px;line-height:1}.hm-arr:hover{background:var(--k);border-color:var(--k)}
.hm-cb{padding:10px 12px}
.hm-t{width:100%;border-collapse:collapse;font-size:13px}.hm-t th{font-size:11px;color:#4a5866;font-weight:600;text-align:left;padding:4px;border-bottom:2px solid var(--k);background:#f3f5f8;white-space:nowrap}
.hm-t td{padding:4px;border-bottom:1px solid #eef1f4;white-space:nowrap}.hm-t td.c,.hm-t th:not(:nth-child(2)){text-align:center}
.hm-t a{color:inherit}.hm-t tr.hm-lead td{background:#eef5ee}
@media (max-width:1700px){.hm-sec .hm-t{font-size:12px}.hm-sec .hm-t td,.hm-sec .hm-t th{padding:3px}}
@container (max-width:470px){.hm-tn{display:none}}
.hm-sys td:nth-child(2){max-width:150px;overflow:hidden;text-overflow:ellipsis}.hm-sys th{font-size:10px}.hm-rw td{white-space:normal}.hm-rw td:last-child{font-size:12px}
.hm-lg{width:16px;height:16px;object-fit:contain;vertical-align:-3px;margin-right:5px;display:inline-block}
.hm-ls{width:100%;height:auto;display:block}.hm-ls-p{cursor:pointer}.hm-ls-p:hover image{filter:drop-shadow(0 0 3px #000)}${HM_LS_CSS}
.hm-ls-bar{display:flex;justify-content:flex-end;margin:-2px 0 6px}.hm-ls-bar button{font:600 12px inherit;font-family:inherit;padding:5px 12px;border:1px solid #c9d2dc;border-radius:4px;background:#f3f5f8;color:#242f3c;cursor:pointer}.hm-ls-bar button:hover{background:#e6ebf1}
.hm-g{color:#7a8794;font-size:11px}.hm-note{color:#7a8794;font-size:11px;margin-top:6px}
.hm-hi{background:#cdebd6}.hm-lo{background:#f6d2d2}
.hm-srt{cursor:pointer;text-decoration:underline dotted}.hm-srt.on{color:#1d2733}
.hm-flt{margin:0 0 6px;font-size:12px}.hm-flt select{font-size:12px}
.hm-cyc{display:flex;align-items:center;gap:10px;margin-bottom:6px}.hm-cyc b{font-size:13px}
.hm-cyc button,.hm-tcy button{border:1px solid #cfd6de;background:#fff;color:var(--k,#5b9bd5);border-radius:3px;width:24px;height:24px;cursor:pointer;font-size:16px;line-height:1}
.hm-bxl{font-weight:700;color:#1e7f7f!important;cursor:pointer}
.hm-bxb{display:inline-block;margin-top:4px;font-size:11px;font-weight:700;color:#fff!important;background:#242f3c;padding:2px 8px;border-radius:3px;text-decoration:none!important}
.hm-tiles{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px}
@media (max-width:1100px){.hm-tiles{grid-template-columns:repeat(2,minmax(0,1fr))}}
.hm-tile{display:flex;gap:12px;align-items:center;background:#fff;border:1px solid #e1e6ec;border-radius:4px;padding:10px 12px}
.hm-ti{width:52px;height:52px;display:flex;align-items:center;justify-content:center;font-size:24px;border-radius:4px;color:#fff;flex:none}
.hm-hot .hm-ti{background:#f0962f}.hm-cold .hm-ti{background:#4a86c8}.hm-ups .hm-ti{background:#242f3c}.hm-star .hm-ti{background:#875fbe}
.hm-tb{flex:1;min-width:0}.hm-hct{font-size:10px;letter-spacing:1px;text-transform:uppercase;color:#7a8794}
.hm-hcn{font-size:16px;font-weight:800;color:#1d2733}.hm-hcn a{color:inherit;text-decoration:none}.hm-hcn .hm-lg{display:none}
.hm-tl{font-size:12px;color:#4a5866}.hm-tcy{display:flex;flex-direction:column;gap:4px}
.hm-skst{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.hm-skh{background:#fff;border:1px solid #e1e6ec;border-radius:4px;border-top:4px solid #3ca05f;padding:8px 10px 10px}.hm-skh.L{border-top-color:#d05050}
.hm-skl{font-weight:800;font-size:12px;text-transform:uppercase;letter-spacing:.5px;color:#242f3c;margin-bottom:6px}
.hm-skrow{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:6px}
.hm-skt{text-align:center;font-size:12px;line-height:1.25}.hm-skt a{display:block;font-weight:600;color:inherit}
.hm-skb{font-size:22px;font-weight:800;color:#fff;border-radius:4px;padding:2px 0;margin-bottom:6px}.hm-skb.W{background:#3ca05f}.hm-skb.L{background:#d05050}
.hm-skg{width:30px;height:30px;object-fit:contain;display:block;margin:0 auto 3px}
.hm-fd{display:inline-block;width:8px;height:8px;border-radius:2px;margin:0 1px}.hm-fd.W{background:#3ca05f}.hm-fd.L{background:#d05050}
.hm-gwb{display:grid;grid-template-columns:1fr 1.1fr 1fr;gap:18px;padding:6px 8px;align-items:center}
.hm-gws{text-align:center}.hm-gws .hm-gwr{justify-content:center}.hm-gws .hm-gwl{display:block;margin:0 auto}
.hm-gwl{width:56px;height:56px;object-fit:contain}.hm-gwn{font-size:22px;font-weight:800;margin:4px 0 2px}.hm-gwn a{color:inherit;text-decoration:none}
.hm-gwr{display:flex;gap:12px;margin-top:6px;font-size:12px;color:#4a5866}.hm-gwp{margin-top:8px;font-size:12px}
.hm-gwm{text-align:center}.hm-gwsc{display:flex;justify-content:center;align-items:center;gap:18px;font-size:40px;font-weight:800;margin:4px 0 8px}
.hm-gwsc i{font-size:11px;font-weight:400;color:#7a8794;font-style:normal}
.hm-th{background:#1e9696;color:#fff;font-size:10px;font-weight:700;padding:1px 6px;border-radius:3px}.hm-th.big{display:inline-block;margin:6px 0;font-size:14px;padding:3px 10px}
.hm-gts{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:10px}
.hm-gt{border:1px solid #e1e6ec;border-radius:4px;padding:8px 10px}
.hm-gh{display:flex;justify-content:space-between;font-size:11px;color:#7a8794;margin-bottom:4px}
.hm-gr{display:flex;align-items:center;gap:4px;padding:2px 0;font-size:13px}.hm-gr .hm-gn{flex:1;color:inherit;text-decoration:none;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hm-gr.fav .hm-gn{font-weight:700}.hm-gs{font-weight:800;font-size:15px;width:28px;text-align:right}
.hm-wpb{height:5px;background:#dfe5eb;border-radius:3px;margin-top:6px;overflow:hidden}.hm-wpb div{height:100%;background:#1e9696}
.hm-wpl{display:flex;justify-content:space-between;font-size:10px;color:#7a8794}
.hm-rk.one{background:#3ca05f;color:#fff;padding:1px 6px;border-radius:3px}
.hm-rr{font-size:10px;color:#7a8794;margin-left:3px}.hm-cst td,.hm-cst th{padding-left:3px;padding-right:3px;white-space:nowrap}.hm-cst{font-size:12px}.hm-cst td:nth-child(2){white-space:normal}.hm-cst .hm-g{font-size:10px;white-space:nowrap}
.hm-strips{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.hm-strip{background:#242f3c;color:#fff;padding:10px 14px;border-left:6px solid #f0962f;border-radius:4px;font-size:13px}.hm-strip.s2{border-left-color:#3ca05f}.hm-strip.s3{border-left-color:#d94141}.hm-strip a{color:#fff}.hm-skn{margin-top:-4px}
@media (max-width:900px){.hm-skst,.hm-strips{grid-template-columns:1fr}.hm-gwb{grid-template-columns:1fr}}
`;
  const s = document.createElement('style'); s.textContent = css; document.head.appendChild(s);
})();

// 12/31: every Home table sorts by a click on its header (numbers high-first, names A-Z; a second click flips).
// Rows keep their own # (the card's ranking), like the full tables. A table with a merged row is left alone.
(function () {
  const val = td => {
    const t = (td.textContent || '').trim().replace(/\u2212/g, '-');
    let m = t.match(/^(\d+)-(\d+)(?:-(\d+))?$/);                       // a record: win share
    if (m) { const w = +m[1], l = +m[2]; return w + l ? w / (w + l) + w / 1e4 : -1; }
    m = t.match(/^[+-]?\$?\d[\d,]*\.?\d*%?$/);
    if (m) return parseFloat(t.replace(/[,$%+]/g, ''));
    return t ? t.toLowerCase() : null;
  };
  document.addEventListener('click', e => {
    const th = e.target.closest && e.target.closest('#home-view table.hm-t th');
    if (!th || e.target.closest('a,button,select,input')) return;
    const hr = th.parentElement, tb = hr.closest('table');
    const rows = [...tb.querySelectorAll('tr')].filter(r => r !== hr && r.querySelector('td'));
    const n = hr.children.length;
    if (rows.length < 2 || rows.some(r => r.children.length !== n)) return;
    const ci = [...hr.children].indexOf(th);
    const vs = rows.map(r => val(r.children[ci]));
    const num = vs.every(v => v === null || typeof v === 'number');
    const low = ci === 0 || /^(DRtg|Rk|Rank|KenPom|Torvik|EvanMiya|Avg|SOS Rk)$/i.test(th.textContent.trim());   // lower is better
    const first = num && !low ? -1 : 1;                                  // numbers high-first, ranks / DRtg / names low-first
    const dir = tb.dataset.sc === String(ci) ? -Number(tb.dataset.sd) : first;
    tb.dataset.sc = ci; tb.dataset.sd = dir;
    const idx = rows.map((r, i) => i).sort((a, b) => {
      const x = vs[a], y = vs[b];
      if (x === null || y === null) return x === y ? a - b : (x === null ? 1 : -1);   // blanks last
      const c = num ? x - y : String(x).localeCompare(String(y));
      return c ? c * dir : a - b;
    });
    const host = rows[0].parentElement;
    idx.forEach(i => host.appendChild(rows[i]));
    [...hr.children].forEach((h, i) => h.classList.toggle('hm-sorted', i === ci));
    hr.dataset.dir = dir > 0 ? 'up' : 'down';
  });
  const s = document.createElement('style');
  s.textContent = '#home-view table.hm-t th{cursor:pointer;user-select:none}#home-view table.hm-t th:hover{color:#1b2733}'
    + '#home-view table.hm-t th.hm-sorted{color:#1b2733;text-decoration:underline;text-underline-offset:3px}'
    + '#home-view table.hm-t tr[data-dir=up] th.hm-sorted::after{content:" \\25B2";font-size:9px}'
    + '#home-view table.hm-t tr[data-dir=down] th.hm-sorted::after{content:" \\25BC";font-size:9px}';
  document.head.appendChild(s);
})();
