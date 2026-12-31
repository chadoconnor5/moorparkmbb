// Misc -> Streaks (pbp_streaks.py -> STREAKS_DATA), laid out like CBB Analytics' Streaks and Droughts page (12/31/2026):
// Teams / Players and Scoring / Shooting buttons, Team and Opponent conference + team filters, a minimum run size,
// tables with grouped headers, a Min / Search box under each column, and click-to-sort headers.
// Runs, droughts and player runs come in full (the filters search every one); make / miss lists are each one's top 50.
let stkWho = 'team', stkType = 'scoring';
const stkF = { tconf: '', tteam: '', oconf: '', oteam: '', runMin: 10, drMin: 4, prMin: 8, show: 20, cat: '3', mm: 'make' };
const stkTbl = {};   // per table: { cols, rows, sort: {k, dir}, colf: {k: value} }

function stkConfOf(t) {
  if (!window.__stkConf) {
    window.__stkConf = {};
    try { activeFullTeamData().forEach(x => { window.__stkConf[x.team] = x.conference; }); } catch (e) {}
  }
  return window.__stkConf[t] || '';
}
// 12/31 (the user): out-of-state teams don't matter: they're off the filter lists, rows against them are dropped and
// their logos are left out of a multi-game streak's Opponents.
function stkCA(t) { return !!stkConfOf(t); }
function stkEsc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }

function stkControls() {
  const seg = (val, opts, set) => opts.map(([v, l]) => `<button class="${v === val ? 'on' : ''}" onclick="${set}='${v}';stkRender()">${l}</button>`).join('');
  const S = STREAKS_DATA || {};
  const teams = new Set();
  ['runs', 'droughts', 'pruns'].forEach(k => (S[k] || []).forEach(r => { teams.add(r.team); teams.add(r.opp); }));
  const tl = [...teams].filter(stkCA).sort();
  const confs = [...new Set(tl.map(stkConfOf).filter(Boolean))].sort();
  const sel = (key, ph, list) => `<select onchange="stkF.${key}=this.value;${key.endsWith('conf') ? `stkF.${key.replace('conf', 'team')}='';` : ''}stkRender()"><option value="">${ph}</option>`
    + list.map(x => `<option value="${stkEsc(x)}"${stkF[key] === x ? ' selected' : ''}>${stkEsc(x)}</option>`).join('') + '</select>';
  const tIn = c => tl.filter(t => !c || stkConfOf(t) === c);
  const num = (key, w) => `<input type="number" class="stk-num" style="width:${w || 52}px" value="${stkF[key]}" min="0" onchange="stkF.${key}=Math.max(0,+this.value||0);stkRender()">`;
  let thr;
  if (stkType === 'scoring' && stkWho === 'team')
    thr = `<div class="stk-thr">At least ${num('runMin')} consecutive points scored by the team, or a ${num('drMin')} minute scoring drought.</div>`;
  else if (stkType === 'scoring')
    thr = `<div class="stk-thr">At least ${num('prMin')} consecutive points scored by the player for his team.</div>`;
  else
    thr = `<div class="stk-thr">Stat <select onchange="stkF.cat=this.value;stkRender()">${[['3', '3 Point'], ['2', '2 Point'], ['fg', 'Field Goal'], ['ft', 'Free Throw'], ['ast', 'Assists']].map(([v, l]) => `<option value="${v}"${stkF.cat === v ? ' selected' : ''}>${l}</option>`).join('')}</select>`
      + ` <select onchange="stkF.mm=this.value;stkRender()"><option value="make"${stkF.mm === 'make' ? ' selected' : ''}>Makes</option><option value="miss"${stkF.mm === 'miss' ? ' selected' : ''}>Misses</option></select>`
      + ` <span class="stk-dim">(each list holds its top 50; the filters search those)</span></div>`;
  return `<div class="stk-head"><svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true"><path d="M13 2 4 14h7l-1 8 9-12h-7z" fill="none" stroke="#e8822a" stroke-width="2" stroke-linejoin="round"/></svg>`
    + `<b>Streaks and Droughts:</b> <span>the patterns behind scoring runs and cold spells</span></div>`
    + `<div class="stk-btns"><div class="stk-bg"><div class="stk-bl">Teams or Players</div>${seg(stkWho, [['team', 'Teams'], ['player', 'Players']], 'stkWho')}</div>`
    + `<div class="stk-bg"><div class="stk-bl">Streak Type</div>${seg(stkType, [['scoring', 'Scoring Streaks'], ['shooting', 'Shooting Streaks']], 'stkType')}</div></div>`
    + `<div class="stk-flt"><div><div class="stk-fl">Team</div>${sel('tconf', 'Select Conferences', confs)}${sel('tteam', 'Select Teams', tIn(stkF.tconf))}</div>`
    + `<div><div class="stk-fl">Opponent</div>${sel('oconf', 'Select Conferences', confs)}${sel('oteam', 'Select Teams', tIn(stkF.oconf))}</div></div>`
    + thr;
}

// one table: cols [{k, l, g (group), v: row -> sort value, h: row -> html, num, lft}]
function stkTable(id, title, desc, cols, rows, sortK) {
  const T = stkTbl[id] = stkTbl[id] && stkTbl[id].sig === cols.map(c => c.k).join() ? stkTbl[id] : { sort: { k: sortK, dir: -1 }, colf: {}, sig: cols.map(c => c.k).join() };
  T.cols = cols; T.rows = rows;
  const groups = [];
  cols.forEach(c => { const g = c.g || ''; if (groups.length && groups[groups.length - 1].g === g) groups[groups.length - 1].n++; else groups.push({ g, n: 1 }); });
  const gh = '<tr class="stk-gr">' + groups.map(x => `<th colspan="${x.n}" class="${x.g ? 'stk-gn' : ''}">${x.g}</th>`).join('') + '</tr>';
  const hh = '<tr class="stk-hr">' + cols.map(c => `<th class="${c.num && !c.l2 ? 'n' : 'l'}${c.v ? ' s' : ''}${T.sort.k === c.k ? ' on' : ''}${c.gs ? ' gs' : ''}" ${c.v ? `onclick="stkSort('${id}','${c.k}')"` : ''}>${c.l}</th>`).join('') + '</tr>';
  const fh = '<tr class="stk-fr">' + cols.map(c => `<th class="${c.gs ? 'gs' : ''}">${c.f === false || !c.v ? '' : `<input placeholder="${c.num ? 'Min' : 'Search'}" value="${stkEsc(T.colf[c.k] || '')}" oninput="stkTbl['${id}'].colf['${c.k}']=this.value;stkFill('${id}')" style="width:${c.num ? 34 : 86}px">`}</th>`).join('') + '</tr>';
  return `<div class="stk-tt"><b>${title}</b> ${desc}</div><div class="sl-table-outer"><div class="sl-table-wrap"><table class="stk-t" id="stk-${id}"><thead>${gh}${hh}${fh}</thead><tbody></tbody></table></div></div>`;
}
function stkSort(id, k) {
  const T = stkTbl[id], c = T.cols.find(x => x.k === k);
  T.sort = T.sort.k === k ? { k, dir: -T.sort.dir } : { k, dir: c.num ? -1 : 1 };
  document.querySelectorAll(`#stk-${id} tr.stk-hr th`).forEach((th, i) => th.classList.toggle('on', T.cols[i].k === k));
  stkFill(id);
}
function stkFill(id) {
  const T = stkTbl[id], tb = document.querySelector(`#stk-${id} tbody`);
  if (!T || !tb) return;
  let rows = T.rows.filter(r => T.cols.every(c => {
    const f = (T.colf[c.k] || '').trim();
    if (!f || !c.v) return true;
    const v = c.v(r);
    if (c.num) return !(parseFloat(f) > (+v || 0));
    return String(c.fs ? c.fs(r) : v).toLowerCase().includes(f.toLowerCase());
  }));
  const c = T.cols.find(x => x.k === T.sort.k), d = T.sort.dir;
  if (c) rows = rows.map((r, i) => [r, i]).sort((a, b) => {
    const x = c.v(a[0]), y = c.v(b[0]);
    const r = c.num ? (x - y) : String(x).localeCompare(String(y));
    return r ? r * d : a[1] - b[1];
  }).map(x => x[0]);
  const shown = rows.slice(0, stkF.show);
  tb.innerHTML = shown.length ? shown.map((r, i) => `<tr class="${r.team === 'Moorpark' ? 'stk-us' : ''}">` + T.cols.map(c =>
      `<td class="${c.num && !c.l2 ? 'n' : 'l'}${c.gs ? ' gs' : ''}">${c.k === '#' ? i + 1 : (c.h ? c.h(r) : stkEsc(c.v(r)))}</td>`).join('') + '</tr>').join('')
    : `<tr><td colspan="${T.cols.length}" class="stk-none">No streaks match</td></tr>`;
  const more = document.getElementById(`stk-more-${id}`);
  if (more) more.textContent = rows.length > shown.length ? `Showing ${shown.length} of ${rows.length}` : `${rows.length} shown`;
}

function stkRender() {
  const S = STREAKS_DATA || {}, root = document.getElementById('stk-root');
  if (!root) return;
  if (!S.games) { root.innerHTML = stkControls() + '<div class="stk-none">No play-by-play yet</div>'; return; }
  const lg = t => TEAM_LOGOS[t] ? `<img class="stk-logo" src="${TEAM_LOGOS[t]}" alt="">` : '';
  const tl = t => `<span class="stk-tm">${lg(t)}${teamPageLink(t, 'color:#1a1a1a')}</span>`;
  const pl = (n, t) => playerLink(n, t, 'color:#1a1a1a', '', true);
  const box = r => `<a href="#" class="stk-box" onclick="openBoxScore('${r.date}','${__ppEsc(r.team)}','${__ppEsc(r.opp)}');return false">Box</a>`;
  const pct = (m, a) => a ? (100 * m / a).toFixed(1) + '%' : '-';
  const mmss = x => Math.floor(x / 60) + ':' + String(x % 60).padStart(2, '0');
  const dnum = s => { const [m, d, y] = String(s).split('/'); return +y * 10000 + +m * 100 + +d; };
  const iso = s => { const [m, d, y] = String(s).split('/'); return `${y}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}`; };
  const keep = (t, o) => stkCA(t) && (Array.isArray(o) || stkCA(o)) && (!stkF.tconf || stkConfOf(t) === stkF.tconf) && (!stkF.tteam || t === stkF.tteam)
    && (!stkF.oconf || [].concat(o).some(x => stkConfOf(x) === stkF.oconf)) && (!stkF.oteam || [].concat(o).includes(stkF.oteam));
  const N = (k, l, g, f, o) => Object.assign({ k, l, g, v: f, num: true }, o || {});
  const base = [{ k: '#', l: '', num: true }, { k: 'box', l: '', h: box },
    { k: 'date', l: 'Date', v: r => dnum(r.date), h: r => iso(r.date), num: true, f: false, l2: 1 },
    { k: 'team', l: 'Team', v: r => r.team, h: r => tl(r.team) }, { k: 'opp', l: 'Opp', v: r => r.opp, h: r => tl(r.opp) }];
  const showSel = `<div class="stk-show">Rows <select onchange="stkF.show=+this.value;stkRender()">${[20, 50, 100, 500].map(n => `<option${stkF.show === n ? ' selected' : ''}>${n}</option>`).join('')}</select></div>`;
  let html = stkControls() + showSel;
  const after = [];
  if (stkType === 'scoring' && stkWho === 'team') {
    const shoot = (g, s) => [
      N(g[0] + '2m', '2PM', g, r => s(r)['2m'], { gs: 1 }), N(g[0] + '2a', '2PA', g, r => s(r)['2a']), N(g[0] + '2p', '2P%', g, r => s(r)['2a'] ? s(r)['2m'] / s(r)['2a'] : -1, { h: r => pct(s(r)['2m'], s(r)['2a']) }),
      N(g[0] + '3m', '3PM', g, r => s(r)['3m']), N(g[0] + '3a', '3PA', g, r => s(r)['3a']), N(g[0] + '3p', '3P%', g, r => s(r)['3a'] ? s(r)['3m'] / s(r)['3a'] : -1, { h: r => pct(s(r)['3m'], s(r)['3a']) }),
      N(g[0] + 'fm', 'FTM', g, r => s(r).ftm), N(g[0] + 'fa', 'FTA', g, r => s(r).fta)];
    const stats = (g, s, ast) => [].concat(ast ? [N(g[0] + 'as', 'AST', g, r => s(r).ast, { gs: 1 })] : [],
      [N(g[0] + 'or', 'ORB', g, r => s(r).orb, ast ? {} : { gs: 1 }), N(g[0] + 'dr', 'DRB', g, r => s(r).drb), N(g[0] + 'st', 'STL', g, r => s(r).stl),
       N(g[0] + 'bk', 'BLK', g, r => s(r).blk), N(g[0] + 'to', 'TOV', g, r => s(r).to), N(g[0] + 'pf', 'PF', g, r => s(r).pf)]);
    const cols = drought => base.concat([
      { k: 'spot', l: 'Spot', g: 'Streak Info', v: r => r.spot, gs: 1 },
      N('size', drought ? 'Opp' : 'Size', 'Streak Info', r => r.size, { h: r => drought ? r.size : `<b>${r.size}</b>` }),
      { k: 'start', l: 'Start', g: 'Streak Info', v: r => r.start.join('-'), f: false }, { k: 'end', l: 'End', g: 'Streak Info', v: r => r.end.join('-'), f: false },
      N('secs', 'Time', 'Streak Clock', r => r.secs, { gs: 1, h: r => drought ? `<b>${mmss(r.secs)}</b>` : mmss(r.secs) }),
      { k: 'from', l: 'Start', g: 'Streak Clock', v: r => r.from, f: false }, { k: 'to', l: 'End', g: 'Streak Clock', v: r => r.to, f: false }],
      shoot('Team Shooting', r => r.st), stats('Team Stats', r => r.st, true), stats('Opponent Stats', r => r.ost, false),
      [{ k: 'wl', l: 'W/L', g: 'Game', v: r => r.wl, gs: 1, h: r => `${r.wl === 'W' ? 'Win' : 'Loss'} ${r.fin[0]}-${r.fin[1]}` }]);
    const runs = (S.runs || []).filter(r => r.size >= stkF.runMin && keep(r.team, r.opp));
    const drs = (S.droughts || []).filter(r => r.secs >= stkF.drMin * 60 && keep(r.team, r.opp));
    html += stkTable('runs', `Top ${stkF.show} Scoring Streaks:`, 'points in a row before the other team scores (Time runs from the streak\u2019s first points to the other team\u2019s next)', cols(false), runs, 'size')
      + `<div class="stk-cnt" id="stk-more-runs"></div>`
      + stkTable('dr', `Top ${stkF.show} Scoring Droughts:`, 'longest time without a point, from the team\u2019s last points (or the tip) to its next; Opp is what the other team scored meanwhile', cols(true), drs, 'secs')
      + `<div class="stk-cnt" id="stk-more-dr"></div>`;
    after.push('runs', 'dr');
  } else if (stkType === 'scoring') {
    const g = 'Streak Stats';
    const cols = [{ k: '#', l: '', num: true }, { k: 'box', l: '', h: box },
      { k: 'date', l: 'Date', v: r => dnum(r.date), h: r => iso(r.date), num: true, f: false, l2: 1 },
      { k: 'opp', l: 'Opponent', v: r => r.opp, h: r => tl(r.opp) }, { k: 'team', l: 'Team', v: r => r.team, h: r => tl(r.team) },
      { k: 'player', l: 'Player', v: r => r.player, h: r => pl(r.player, r.team) },
      { k: 'spot', l: 'Spot', g, v: r => r.spot, gs: 1 }, N('size', 'Size', g, r => r.size, { h: r => `<b>${r.size}</b>` }),
      { k: 'start', l: 'Score', g, v: r => r.start.join('-'), f: false },
      N('2m', '2PM', g, r => r.st['2m']), N('2a', '2PA', g, r => r.st['2a']), N('3m', '3PM', g, r => r.st['3m']), N('3a', '3PA', g, r => r.st['3a']),
      N('fm', 'FTM', g, r => r.st.ftm), N('fa', 'FTA', g, r => r.st.fta)];
    const rows = (S.pruns || []).filter(r => r.size >= stkF.prMin && keep(r.team, r.opp));
    html += stkTable('pr', `Top ${stkF.show} streaks of consecutive points scored by a player for his team`, '(a teammate\u2019s points end it)', cols, rows, 'size')
      + `<div class="stk-cnt" id="stk-more-pr"></div>`;
    after.push('pr');
  } else {
    const sc0 = stkWho === 'team' ? 't' : 'p', cat = stkF.cat, mm = stkF.mm;
    const nm = { '3': '3-point', '2': '2-point', fg: 'field goal', ft: 'free throw' }[cat];
    const what = cat === 'ast' ? (mm === 'make' ? 'assists in a row without a turnover' : 'turnovers in a row without an assist') : `${nm} ${mm === 'make' ? 'makes' : 'misses'} in a row`;
    const who = stkWho === 'team' ? 'by a team' : 'by a player';
    const P = stkWho === 'player' ? [{ k: 'player', l: 'Player', v: r => r.player, h: r => pl(r.player, r.team) }] : [];
    const multi = (S[`${sc0}_${cat}_${mm}_multi`] || []).filter(r => keep(r.team, r.opps || []));
    const game = (S[`${sc0}_${cat}_${mm}_game`] || []).filter(r => keep(r.team, r.opp));
    const mcols = [{ k: '#', l: '', num: true }, { k: 'd0', l: 'Game Dates', v: r => dnum(r.d1), num: true, f: false, l2: 1, h: r => r.g > 1 ? `${iso(r.d0)} to ${iso(r.d1)} (${r.g} games)` : `${iso(r.d0)}` },
      { k: 'opps', l: 'Opponents', v: r => r.opps.filter(stkCA).join(' '), h: r => `<span class="stk-opps">${r.opps.filter(stkCA).map(o => lg(o) || stkEsc(o)).join('')}</span>` }]
      .concat(P, [{ k: 'team', l: 'Team', v: r => r.team, h: r => tl(r.team) }, N('n', 'Size', '', r => r.n, { h: r => `<b>${r.n}</b>` }),
        { k: 'act', l: 'Active', v: r => r.active ? 'Yes' : '', h: r => r.active ? 'Active' : '' }]);
    const gcols = [{ k: '#', l: '', num: true }, { k: 'box', l: '', h: box }, { k: 'date', l: 'Date', v: r => dnum(r.date), h: r => iso(r.date), num: true, f: false, l2: 1 }]
      .concat(P, [{ k: 'team', l: 'Team', v: r => r.team, h: r => tl(r.team) }, { k: 'opp', l: 'Opp', v: r => r.opp, h: r => tl(r.opp) }, N('n', 'Size', '', r => r.n, { h: r => `<b>${r.n}</b>` })]);
    html += stkTable('mm', `Across any number of games:`, `streaks of ${what} ${who} (Active: still going)`, mcols, multi, 'n') + `<div class="stk-cnt" id="stk-more-mm"></div>`
      + stkTable('mg', `Within a single game:`, `streaks of ${what} ${who} in one game`, gcols, game, 'n') + `<div class="stk-cnt" id="stk-more-mg"></div>`;
    after.push('mm', 'mg');
  }
  html += `<div class="stk-note">${S.games} games with play-by-play (games entered from screenshots have none). Stretches where the play-by-play has a hole (2:30+ with no play logged) are left out. Member teams only.</div>`;
  root.innerHTML = html;
  after.forEach(stkFill);
}

(function () {
  const css = `
#stk-root{font-size:13px;color:#1a1a1a;padding:0 6px 20px}
.stk-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:24px;margin:4px 0 14px}.stk-head b{font-weight:800}
.stk-head span{font-family:Georgia,'Times New Roman',serif;font-size:20px;color:#333}
.stk-btns{display:flex;justify-content:center;gap:28px;flex-wrap:wrap;margin:0 0 18px}
.stk-bg{display:grid;gap:6px;justify-items:stretch;min-width:150px}.stk-bl{text-align:center;font-size:12px;color:#333}
.stk-bg button{border:1px solid #444;background:#fff;color:#222;font-size:14px;padding:6px 16px;border-radius:3px;cursor:pointer}
.stk-bg button.on{background:#a9c1ea;border-color:#6f8fc7;color:#0f1d33}
.stk-bg button:not(.on):hover{background:#eef3fb}
.stk-flt{display:flex;gap:10px;flex-wrap:wrap;margin:0 0 8px}.stk-flt>div{display:grid;gap:4px;min-width:220px;flex:0 1 380px}
.stk-fl{font-size:12px;color:#333}
.stk-flt select,.stk-thr select{border:1px solid #9aa3ad;border-radius:3px;padding:6px 8px;font-size:13px;background:#fff;max-width:100%}
.stk-thr{margin:8px 0 4px;color:#333}.stk-num{border:1px solid #9aa3ad;border-radius:3px;padding:3px 5px;font-size:13px}
.stk-dim{color:#888;font-size:12px}
.stk-show{text-align:right;font-size:12px;color:#555;margin:-4px 0 0}.stk-show select{font-size:12px;padding:2px 4px}
.stk-tt{font-size:17px;margin:16px 0 4px}.stk-tt b{font-weight:700}
.stk-t{border-collapse:collapse;font-size:12.5px;width:max-content;min-width:100%;background:#fff}
#stk-root .stk-t th,#stk-root .stk-t td{padding:3px 7px;white-space:nowrap;text-align:left}
#stk-root .stk-t th.n,#stk-root .stk-t td.n{text-align:right}
#stk-root .stk-t thead th{background:#fff!important;color:#1a1a1a!important;font-weight:700;border-top:0;position:static}
#stk-root .stk-t td{font-weight:400;color:#1a1a1a}
#stk-root .stk-t th.l,#stk-root .stk-t td.l{text-align:left}
#stk-root .sl-table-outer{margin:0;max-width:100%}#stk-root .sl-table-wrap{overflow-x:auto;border:0;box-shadow:none;border-radius:0}
#stk-root .stk-t tr.stk-gr th{text-align:center;font-size:13px}#stk-root .stk-t tr.stk-gr th.stk-gn{border-bottom:1px solid #888}
#stk-root .stk-t tr.stk-hr th{padding-top:4px}#stk-root .stk-t tr.stk-hr th.s{cursor:pointer}#stk-root .stk-t tr.stk-hr th.s:hover{color:#2457a8}
#stk-root .stk-t tr.stk-hr th.on{text-decoration:underline;text-decoration-color:#2b6fd6;text-decoration-thickness:2px;text-underline-offset:4px}
#stk-root .stk-t tr.stk-fr th{border-bottom:1px solid #444;padding-bottom:4px}
.stk-t tr.stk-fr input{font-size:10px;padding:1px 3px;border:1px solid #9aa3ad;border-radius:2px;font-weight:400}
#stk-root .stk-t th.gs,#stk-root .stk-t td.gs{border-left:1px solid #c9ced4}
#stk-root .stk-t tbody tr:nth-child(even) td{background:#f4f5f7}
#stk-root .stk-t tbody tr.stk-us td{background:#ffe599}
#stk-root .stk-t tbody td{border-bottom:1px solid #eceef1}
.stk-t a{text-decoration:underline!important;text-underline-offset:2px}
.stk-tm{display:inline-flex;align-items:center;gap:6px}
.stk-logo{width:20px;height:20px;object-fit:contain}
.stk-opps{display:inline-flex;flex-wrap:wrap;gap:3px;max-width:280px;white-space:normal}
.stk-box{color:#1a1a1a!important}
.stk-cnt{font-size:11px;color:#777;margin:3px 2px 0}
.stk-none{text-align:center;color:#888;padding:14px}
.stk-note{color:#888;font-size:11.5px;margin:16px 2px 0}
@media (max-width:700px){.stk-head{font-size:19px}.stk-head span{font-size:15px}.stk-btns{gap:12px}.stk-bg{min-width:0;flex:1}.stk-flt>div{min-width:0;flex:1 1 100%}}
`;
  const s = document.createElement('style'); s.textContent = css; document.head.appendChild(s);
})();
