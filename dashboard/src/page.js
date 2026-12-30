
const $ = i => document.getElementById(i);
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let data = null;
const fmtT = t => t ? new Date(t).toLocaleString([], {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'}) : '';
function countdown(start, end) {
  const now = Date.now(), s = new Date(start).getTime(), e = new Date(end).getTime();
  if (now >= s && now < e) return {txt: 'in progress, ' + Math.ceil((e - now) / 60000) + ' min left', now: true};
  let m = Math.round((s - now) / 60000); const h = Math.floor(m / 60); m %= 60;
  return {txt: 'in ' + (h ? h + ' h ' : '') + m + ' min', now: false};
}
const vcls = v => v === 'signal' ? 'ok' : v === 'possible' ? 'warn' : 'mute';
const vtxt = v => v === 'signal' ? 'Signal' : v === 'possible' ? 'Possible' : v === 'no_signal' ? 'No signal' : (v || '?');
function strip(g) {
  return '<div class="strip">' + g.packets.map(p => `<span class="tick p" style="left:calc(${(p*100).toFixed(2)}% - 1px)"></span>`).join('')
    + g.bursts.map(p => `<span class="tick b" style="left:calc(${(p*100).toFixed(2)}% - 1px)"></span>`).join('') + '</div>'
    + '<div class="legend" style="font-size:12px"><span class="ok">■</span> packet at centre &nbsp; <span class="warn">■</span> full-width burst &nbsp; pass start → end</div>';
}
function render() {
  if (!data) return;
  const st = data.station || {}, h = data.health || {};
  $('title').textContent = 'SatNOGS station ' + (data.station_id || '?') + (st.name ? ' · ' + st.name : '');
  document.title = 'SatNOGS station ' + (data.station_id || '?');
  let pill = '';
  if (st.status) {
    // SatNOGS says "Offline" both when the station isn't checking in and when "Available" is unticked
    const notAvail = st.status === 'Offline' && st.is_connected === true && st.is_available === false;
    const txt = notAvail ? 'Connected, not available' : st.status;
    // same colours as SatNOGS Network: green online, orange testing, red offline, black not available
    const cls = notAvail ? 'na' : st.status === 'Online' ? 'online' : st.status === 'Testing' ? 'testing' : 'offline';
    pill = 'Network: <span class="net ' + cls + '"' + (notAvail ? ' title="The station is checking in, but Available is unticked on its SatNOGS page: your own observations still run, other users can\'t schedule on it."' : '') + '>' + esc(txt) + '</span>';
  }
  $('net').innerHTML = pill;
  $('upd').textContent = 'Updated ' + new Date(data.now).toLocaleTimeString();
  const n = data.network || {};
  const stale = n.error && (!n.ok_at || n.error_at > n.ok_at);
  $('stale').hidden = !stale;
  if (stale) $('stale').textContent = 'SatNOGS Network data may be out of date: ' + n.error + (n.ok_at ? '. Last good update ' + new Date(n.ok_at * 1000).toLocaleTimeString() + '.' : '.') + ' Station health is live.';
  // compact: related readings share a line (they wrap on a narrow screen); problems keep full text
  const rows = [], dot = ' <span class="sub">·</span> ';
  if (h.model) rows.push(['Board', esc(h.model.replace(/^Raspberry Pi/, 'Pi'))]);
  const sys = [];
  if (h.temp_c != null) sys.push(`CPU <span class="${h.temp_c >= 80 ? 'bad' : h.temp_c >= 70 ? 'warn' : 'ok'}">${h.temp_c} °C</span>`);
  if (h.throttled) sys.push('Power ' + (h.throttle_flags.length ? `<span class="${h.throttle_flags.some(f => f.includes('now')) ? 'bad' : 'warn'}">${esc(h.throttle_flags.join(', '))}</span>` : '<span class="ok">OK</span>'));
  if (h.load != null) sys.push('Load ' + esc(h.load));
  if (h.mem_used_pct != null) sys.push('Memory ' + h.mem_used_pct + '%');
  if (h.disk_free_gb != null) sys.push(`Disk <span class="${h.disk_free_gb < 2 ? 'bad' : h.disk_free_gb < 5 ? 'warn' : ''}">${h.disk_free_gb} GB free</span>`);
  if (h.uptime_s != null) sys.push('Up ' + Math.floor(h.uptime_s / 86400) + ' d ' + Math.floor(h.uptime_s % 86400 / 3600) + ' h');
  if (sys.length) rows.push(['System', sys.join(dot)]);
  const img = (h.containers || []).find(c => c.name === 'satnogs_satnogs-client');
  const S = (data.versions || {}).satnogs || {};
  const cli = [];
  if (h.client) cli.push(h.client.state === 'running' && !h.client.restarts ? '<span class="ok">running</span>' : `<span class="bad">${esc(h.client.state)}, ${h.client.restarts} restarts</span>`);
  let notes = '';
  if (img) {
    const cl = S.client;
    let tag = '';
    if (S.track === 'development') tag = S.dev_update ? ' <span class="warn">(Development: newer build available)</span>' : ' <span class="warn">(Development)</span>';
    else if (S.track === 'fixed') tag = ' <span class="sub">(fixed version chosen in Settings)</span>';
    else if (S.behind && S.behind.length) tag = ' <span class="warn">SatNOGS update available</span>';
    else if (cl && cl.running === cl.pinned) tag = ' <span class="sub">(Stable, latest)</span>';
    cli.push(esc(img.image.replace(/^librespace\/satnogs-client:/, '')) + tag);
    if (S.start_error) notes += `<div class="bad">The SatNOGS client couldn't start: ${esc(startWhy(S.start_error))}</div>`;
    else if (S.trouble) notes += `<div class="bad">The client isn't running properly on this version. Settings > SatNOGS software > choose Stable and apply to go back.</div>`;
    if (h.client_restart && h.client_restart.at && Date.now() / 1000 - h.client_restart.at < 7 * 86400)
      notes += `<div class="sub small">Started again by the grader ${esc(fmtT(h.client_restart.at * 1000))}: ${esc(h.client_restart.why || '')}</div>`;
    const more = [];
    if (S.track === 'stable' && S.published) more.push(`${esc(S.published)} on Docker Hub (not in SatNOGS setup yet)`);
    if (S.dev_available) more.push(`Dev build ${esc(S.dev_available)} available in Settings`);
    if (more.length) notes += `<div class="sub small">${more.join(' · ')}</div>`;
  }
  if (st.client_version || st.last_seen) cli.push('SatNOGS sees ' + esc(st.client_version || '?') + (st.last_seen ? ', heard ' + esc(fmtT(st.last_seen)) : ', <span class="warn">never heard from</span>'));
  if (cli.length || notes) rows.push(['Client', cli.join(dot) + notes]);
  if (st.status === 'Offline' && st.is_connected === true && st.is_available === false)
    rows.push(['SatNOGS', '<span class="warn">Connected, but <b>Available</b> is unticked on the station\'s SatNOGS page: observations you schedule still run, but other SatNOGS users can\'t schedule on it.</span>']);
  const add = [];
  const GS = data.grsat;
  if (GS) add.push('gr-satellites ' + (GS.on ? (GS.feed ? '<span class="ok">on</span>' : '<span class="warn">on, but no signal feed (udp_dump_host is empty): switch it off and on in Settings</span>') : '<span class="sub">off</span>'));
  const gr = data.grader;
  let mq = '';
  if (gr && gr.installed) {
    add.push('Grader ' + (gr.active === 'active' ? '<span class="ok">running</span>' : `<span class="bad">${esc(gr.active)}</span>`));
    if (!gr.mqtt) mq = 'MQTT <span class="sub">off</span>';
    else {
      const tgt = esc(gr.mqtt.host + (gr.mqtt.port !== '1883' ? ':' + gr.mqtt.port : '') + ' → ' + gr.mqtt.topic);
      const failing = gr.last_err && (!gr.last_ok || gr.err_at > gr.last_ok);
      mq = 'MQTT ' + tgt + (failing ? `<div class="warn">Last send failed${gr.err_at ? ' ' + esc(fmtT(gr.err_at * 1000)) : ''}: ${esc(gr.last_err)}${gr.waiting ? ` (${gr.waiting} grade${gr.waiting > 1 ? 's' : ''} waiting)` : ''}</div>`
        : gr.last_ok ? ` <span class="sub">· last sent ${esc(fmtT(gr.last_ok * 1000))}${gr.last_obs ? ' (#' + esc(gr.last_obs) + ')' : ''}</span>` : ' <span class="sub">· nothing sent yet</span>');
    }
  } else if (gr) add.push('Grader <span class="sub">not installed</span>');
  if (add.length) rows.push(['Add-ons', add.join(dot)]);
  if (mq) rows.push(['MQTT', mq.replace(/^MQTT /, '')]);
  const short = t => t.replace(/^Up /, 'up ').replace(/About an? /i, '1 ').replace(/ hours?/, ' h').replace(/ days?/, ' d').replace(/ minutes?/, ' min').replace(/ weeks?/, ' wk').replace(/ seconds?/, ' s');
  rows.push(['Containers', (h.containers || []).map(c => `<span class="${/^Up/.test(c.status) && !/Restarting/.test(c.status) ? '' : 'bad'}" title="${esc(c.status)}">${esc(c.name.replace(/^(satnogs|ansible)_/, ''))} ${esc(short(c.status))}</span>`).join(dot) || '<span class="empty">none</span>']);
  const V = data.versions || {};
  const verTxt = v => v === null || v === undefined ? '' : v === '' ? '<span class="warn">older (before version numbers)</span>' : esc(v);
  const ver = [];
  if (V.kit) ver.push('Kit ' + esc(V.kit) + (V.latest && !V.update.length ? ' <span class="sub">(latest)</span>' : ''));
  if ('grader' in V) { const gv = V.grader === '' || V.watcher === '' ? '' : V.grader; ver.push('Grader ' + verTxt(gv)); }
  if (ver.length) rows.push(['Versions', ver.join(dot)]);
  $('health').innerHTML = rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('');
  const upd = V.update && V.update.length;
  const satUpd = (S.behind && S.behind.length) || S.dev_update;
  $('verpill').innerHTML = (upd ? `<span class="net update" data-go="updnote" title="Station Kit version ${esc(V.latest)} is available: click for the update command">Update available</span>`
    : V.kit ? `<span class="net ver" title="SatNOGS Station Kit version${V.latest ? ' (up to date)' : ''}">v${esc(V.kit)}</span>` : '')
    + (satUpd ? ` <span class="net update" data-go="satnote" title="Newer SatNOGS software is available: click for details">${S.dev_update ? 'SatNOGS dev update' : 'SatNOGS update'}</span>` : '')
    + (S.start_error || S.trouble ? ` <span class="net offline" data-go="satnote" title="${S.start_error ? 'The SatNOGS client couldn\'t start' : 'The client isn\'t running properly on the chosen version'}">Client problem</span>` : '')
    + (!satUpd && !S.trouble && S.dev_available ? ` <span class="net ver" data-go="health" title="Development build ${esc(S.dev_available)} is published. For testing only: choose it in Settings > SatNOGS software if you want to try it.">Dev build available</span>` : '');
  $('verpill').insertAdjacentHTML('beforeend', sharePill(data.share));
  $('verpill').querySelectorAll('[data-go]').forEach(el => el.onclick = () => $(el.dataset.go).scrollIntoView({behavior: 'smooth', block: 'center'}));
  $('verpill').querySelectorAll('[data-share]').forEach(el => el.onclick = () => { showTab('set'); setTimeout(() => $('sh_card').scrollIntoView({behavior: 'smooth', block: 'center'}), 600); });
  $('satnote').hidden = !(satUpd || S.trouble || S.start_error);
  let sn = '';
  if (S.start_error) sn += `<b>Client problem:</b> the SatNOGS client couldn't start: ${esc(startWhy(S.start_error))}<br>`;
  else if (S.trouble) sn += `<b>Client problem:</b> the SatNOGS client keeps stopping on the version chosen in Settings (${esc(S.chosen)}). To go back: Settings > SatNOGS software > <b>Stable</b> > Review > Apply.<br>`;
  if (S.dev_update) sn += `<b>SatNOGS dev update:</b> development build <b>${esc(S.dev_update.newest)}</b> is available (this station runs ${esc(S.dev_update.running)}). To update: Settings > SatNOGS software > <b>Development</b> > Review > Apply, between passes.`;
  else if (S.behind && S.behind.length) sn += `<b>SatNOGS update available:</b> SatNOGS's setup tool now installs `
    + S.behind.map(b => `${esc(b.image.replace(/^librespace\//, ''))} <b>${esc(b.pinned)}</b> (this station runs ${esc(b.running)})`).join(', ')
    + `. To update, log in to this Pi with PuTTY, run <code>sudo satnogs-setup</code>, choose <b>Update</b>, then <b>Apply</b>. Do it between passes, and read the release notes on community.libre.space first.`;
  if (sn) $('satnote').innerHTML = sn;
  $('updnote').hidden = !upd;
  if (upd && !UPD.busy) $('updnote').innerHTML = `<b>Update available:</b> version ${esc(V.latest)} is on GitHub (this station's ${esc(V.update.join(' and '))} ${V.update.length > 1 ? 'are' : 'is'} older). `
    + `<button type="button" class="primary mini" id="upd_go">Update now</button>`
    + `<details class="small"><summary class="sub">Or update with PuTTY</summary>Log in to this Pi and run:<br><code style="user-select:all;word-break:break-all">${esc(V.command)}</code></details>`;
  if ($('upd_go')) $('upd_go').onclick = updateNow;
  $('updnote').hidden = !upd || UPD.busy;

  const G = data.grades, TG = data.to_grade;
  // only say "everything graded" when SatNOGS actually answered with none waiting
  $('tograde').innerHTML = !TG ? '<span class="sub">checking SatNOGS for passes waiting to be graded…</span>'
    : typeof TG.n === 'number' && TG.n > 0
    ? `<a href="${esc(TG.link)}" target="_blank" rel="noopener" title="Observations SatNOGS still lists as not graded (with a waterfall)">${TG.n}${TG.more ? '+' : ''} waiting to be graded on SatNOGS &#8599;</a>`
      + (TG.error ? ' <span class="sub" title="' + esc(TG.error) + '">(last check failed, count from earlier)</span>' : '')
    : TG.n === 0 && !TG.error ? '<span class="ok">Everything graded on SatNOGS</span>'
    : `<span class="warn" title="${esc(TG.error || '')}">Couldn't check SatNOGS for passes waiting to be graded</span>`;
  WFK = new Set(data.waterfalls || []);
  showWF(G);
  if (G === null) {
    $('latest').innerHTML = '<span class="empty">The station-side grader isn\'t installed on this station, so there are no grades to show.</span>';
    $('history').innerHTML = $('bysat').innerHTML = '<span class="empty">No grader installed.</span>';
  } else if (!G.length) {
    $('latest').innerHTML = '<span class="empty">No observations graded yet.</span>';
    $('history').innerHTML = $('bysat').innerHTML = '<span class="empty">Nothing yet.</span>';
  } else {
    const g = G[0];
    // one compact line (wraps on a narrow screen), so the waterfall below gets the room
    $('latest').innerHTML = `<div class="lgline"><span class="pill ${vcls(g.verdict)}">${esc(vtxt(g.verdict))}</span>
      <b>${esc(g.sat || 'Observation ' + g.obs_id)}</b> <a href="${esc(obsUrl(g))}" target="_blank" rel="noopener">#${esc(g.obs_id)}</a>
      <span class="sub">${esc(fmtT(g.start))}${g.max_alt != null ? ' · max ' + esc(g.max_alt) + '°' : ''}${g.mode ? ' · ' + esc(g.mode) : ''}${g.confidence ? ' · ' + esc(g.confidence) + ' confidence' : ''} · ${g.packets.length} packet${g.packets.length === 1 ? '' : 's'}</span></div>
      ${strip(g)}${g.note ? '<div class="warn small" style="margin-top:4px">' + esc(g.note) + '</div>' : ''}`;
    $('history').innerHTML = '<table><thead><tr><th>When</th><th>Satellite</th><th>Max el</th><th>Verdict</th><th>Packets</th><th>Notes</th><th></th></tr></thead><tbody>'
      + G.map(g => `<tr><td>${esc(fmtT(g.start || g.graded_at))}</td><td><a href="https://network.satnogs.org/observations/${esc(g.obs_id)}/" target="_blank" rel="noopener">${esc(g.sat || '#' + g.obs_id)}</a></td><td>${g.max_alt != null ? esc(g.max_alt) + '°' : ''}</td><td class="${vcls(g.verdict)}">${esc(vtxt(g.verdict))}</td><td>${g.packets.length}</td><td>${esc(g.note)}</td>`
        + `<td class="t">${WFK.has(+g.obs_id) ? `<button type="button" class="mini" data-wf="${esc(g.obs_id)}" title="Show this waterfall in the Last pass waterfall box">waterfall</button> ` : ''}<a href="${esc(obsUrl(g))}" target="_blank" rel="noopener" class="small" title="Opens this observation on SatNOGS Network, where you grade it">Grade &#8599;</a></td></tr>`).join('') + '</tbody></table>';
    const by = {};
    G.filter(g => g.sat).forEach(g => { const k = g.sat; (by[k] = by[k] || {n: 0, s: 0}).n++; if (g.verdict === 'signal') by[k].s++; });
    const pend = G.filter(g => !g.sat).length;
    $('bysat').innerHTML = (pend ? `<div class="sub" style="margin-bottom:6px">${pend} observation${pend > 1 ? 's' : ''} still being looked up; they'll appear after the next refresh or two.</div>` : '') + Object.entries(by).sort((a, b) => b[1].s / b[1].n - a[1].s / a[1].n || b[1].n - a[1].n)
      .map(([k, v]) => { const p = Math.round(100 * v.s / v.n); return `<div class="bar"><span title="${esc(k)}">${esc(k)}</span><div><i style="width:${p}%"></i></div><span>${p}% <span class="sub">(${v.s}/${v.n})</span></span></div>`; }).join('');
    { const E = Object.entries(by), best = E.filter(e => e[1].n >= 3).sort((a, b) => b[1].s / b[1].n - a[1].s / a[1].n)[0];
      $('bysatnote').textContent = E.length + ' satellite' + (E.length === 1 ? '' : 's') + (best ? ` · best with 3+ passes: ${best[0]} ${Math.round(100 * best[1].s / best[1].n)}%` : ''); }
  }
  renderPasses();
}
function renderPasses() {
  const U = (data.upcoming || []).filter(p => new Date(p.end).getTime() > Date.now());
  if (data.upcoming && data.upcoming.error) { $('passes').innerHTML = '<span class="empty">Couldn\'t reach SatNOGS Network: ' + esc(data.upcoming.error) + '</span>'; return; }
  const day = U.filter(p => new Date(p.start).getTime() < Date.now() + 86400000), mine = day.filter(p => isMe(p.observer)).length;
  $('passcount').textContent = U.length ? `${U.length} scheduled · ${day.length} in the next 24 h` : '';
  $('passes').innerHTML = U.length ? '<table><thead><tr><th>Start</th><th>Countdown</th><th>Satellite</th><th>Max el</th><th>Mode</th><th>Scheduled by</th></tr></thead><tbody>'
    + U.map(p => { const c = countdown(p.start, p.end); return `<tr class="${c.now ? 'now' : p.observer && !isMe(p.observer) ? 'other' : ''}"><td>${esc(fmtT(p.start))}</td><td>${esc(c.txt)}</td><td><a href="https://network.satnogs.org/observations/${esc(p.id)}/" target="_blank" rel="noopener">${esc(p.sat || '#' + p.id)}</a></td><td class="${p.max_altitude >= 35 ? 'hi' : ''}">${esc(p.max_altitude)}°</td><td>${esc(p.transmitter_mode)}</td><td>${who(p.observer)}</td></tr>`; }).join('') + '</tbody></table>'
    + (day.length && OWNER() ? `<div class="sub small" style="margin-top:8px">Next 24 h: ${mine} pass${mine === 1 ? '' : 'es'} by you, ${day.length - mine} by other operators (lightly tinted).</div>` : '')
    : '<span class="empty">No passes scheduled.</span>';
}
// ---------- who scheduled / who uses this station ----------
// Docker's start error in plain words (a missing rotator device is the usual one after a reboot)
function startWhy(e) {
  const m = /(\/dev\/[\w\/.-]+)/.exec(e || '');
  if (m && /no such file|not found|error gathering device/i.test(e)) return `the device ${m[1]} isn't there (rotator unplugged, switched off or not ready yet). The grader starts the client again once it appears. (Docker said: ${e})`;
  return e;
}
const OWNER = () => ((data && data.station) || {}).owner || '';
const isMe = u => !!u && !!OWNER() && u.toLowerCase() === OWNER().toLowerCase();
const who = u => !u ? '<span class="sub">?</span>' : isMe(u) ? `<b class="you" title="${esc(u)}">You</b>`
  : `<a href="https://network.satnogs.org/users/${encodeURIComponent(u)}/" target="_blank" rel="noopener" title="SatNOGS profile">${esc(u)}</a>`;
let USE = null, UP = 'week';
try { UP = localStorage.getItem('dash_useperiod') || 'week'; } catch (e) {}
async function loadUsage() {
  try { USE = await (await fetch('/api/usage', {cache: 'no-store'})).json(); renderUsage(); } catch (e) {}
}
const hrs = s => s >= 36000 ? Math.round(s / 3600) + ' h' : (s / 3600).toFixed(1) + ' h';
function renderUsage() {
  document.querySelectorAll('#useseg button').forEach(b => b.classList.toggle('on', b.dataset.p === UP));
  if (!USE) return;
  const P = USE.periods[UP], el = $('usage'), lbl = {week: '7 days', month: '30 days', year: '365 days'}[UP];
  if (!P.rows.length) { el.className = 'empty'; el.textContent = USE.at ? 'No finished observations in the last ' + lbl + '.' : 'Collecting this station\'s history from SatNOGS: the week shows within a few minutes.' + (USE.err ? ' (' + USE.err + ')' : ''); return; }
  const top = P.rows[0].secs || 1, total = P.busy || 1;
  el.className = '';
  el.innerHTML = '<table><thead><tr><th>#</th><th>Operator</th><th>Passes</th><th>Time</th><th>Share</th><th title="Share of rated passes SatNOGS rated good">Good</th></tr></thead><tbody>'
    + P.rows.slice(0, 10).map((r, i) => { const sh = Math.round(100 * r.secs / total), g = r.rated ? Math.round(100 * r.good / r.rated) : null;
      return `<tr class="${isMe(r.user) ? 'me' : ''}"><td>${i + 1}</td><td>${who(r.user)}</td><td>${r.passes}</td><td class="t">${hrs(r.secs)}</td>`
        + `<td class="t"><span class="shb" style="width:${Math.max(2, Math.round(70 * r.secs / top))}px"></span>${sh}%</td><td class="${g != null && g >= 50 ? 'hi' : ''}">${g == null ? '<span class="sub">&ndash;</span>' : g + '%'}</td></tr>`; }).join('')
    + '</tbody></table>'
    + (P.rows.length > 10 ? `<div class="sub small">…and ${P.rows.length - 10} more</div>` : '')
    + `<div class="sub small" style="margin-top:8px">Last ${lbl}: recording <b>${Math.round(100 * P.busy / P.span)}%</b> of the time (${hrs(P.busy)} of ${Math.round(P.span / 3600)} h) · ${P.rows.reduce((a, r) => a + r.passes, 0)} passes by ${P.rows.length} operator${P.rows.length === 1 ? '' : 's'}</div>`
    + (P.complete ? '' : `<div class="warn small">Still collecting: ${P.have_days} of ${UP === 'month' ? 30 : 365} days so far.</div>`);
}
$('useseg').addEventListener('click', e => { const p = e.target.dataset.p; if (!p) return; UP = p; try { localStorage.setItem('dash_useperiod', p); } catch (x) {} renderUsage(); });
// ---------- pictures the station decoded (SSTV, weather images, ...) ----------
let PICS = null;
async function loadPics() {
  try { PICS = (await (await fetch('/api/pictures', {cache: 'no-store'})).json()).pictures || []; renderPics(); } catch (e) {}
}
function renderPics() {
  if (!PICS) return;
  const el = $('pics');
  if (!PICS.length) { el.className = 'empty'; $('picnote').textContent = 'none yet';
    el.textContent = 'No pictures yet. Pictures your station decodes (for example ISS SSTV in PD-120, or images someone else decoded from your recordings) show here.'; return; }
  el.className = 'strip2';
  $('picnote').textContent = PICS.length + ' picture' + (PICS.length === 1 ? '' : 's') + ` · newest ${PICS[0].sat || 'observation'}, ${fmtT(PICS[0].t * 1000)}` + ($('f_pics').open ? ' · click one to open it full size' : '');
  el.innerHTML = PICS.map(p => `<div class="pic"><a href="${esc(p.url)}" target="_blank" rel="noopener"><img src="${esc(p.url)}" alt="" loading="lazy"></a>`
    + `<div><b>${esc(p.sat || 'Observation')}</b></div><div>${esc(fmtT(p.t * 1000))}</div>`
    + `<div><a href="https://network.satnogs.org/observations/${esc(p.obs)}/" target="_blank" rel="noopener">#${esc(p.obs)}</a>${p.who && !isMe(p.who) ? ' · ' + esc(p.who) : ''}</div></div>`).join('');
}
// folding cards (Upcoming passes on the Dashboard; the Results tab's cards) start open;
// after that each browser remembers how you left them
['f_passes', 'f_history', 'f_pics', 'f_bysat', 'f_digi'].forEach(id => { const d = $(id);
  let v = null; try { v = localStorage.getItem('dash_' + id); } catch (e) {}
  d.open = v === null ? d.dataset.open === '1' : v === '1';
  d.addEventListener('toggle', () => { try { localStorage.setItem('dash_' + id, d.open ? '1' : '0'); } catch (e) {} if (id === 'f_pics') renderPics(); if (id === 'f_digi' && d.open) renderDigi(); }); });
// ---------- digipeater traffic (APRS / AX.25 heard through satellites) ----------
let DG = null, DGD = 7, MAP = null, MAPL = null, MARK = {};
try { DGD = +localStorage.getItem('dash_digidays') || 7; } catch (e) {}
async function loadDigi() {
  try { DG = await (await fetch('/api/digi?days=30&beacons=1', {cache: 'no-store'})).json(); } catch (e) { return; }
  $('f_digi').hidden = !DG.on; if (DG.on) renderDigi();
}
function digiPk() { const cut = Date.now() / 1000 - DGD * 86400; return (DG.packets || []).filter(p => p.t >= cut && ($('digibeac').checked || !p.own)); }
function digiWhat(p) {
  if (p.kind === 'msg') return `<span class="kind msg">MSG</span>to <b>${esc(p.to)}</b>: ${esc(p.text)}`;
  if (p.kind === 'pos') return `<span class="kind pos">POS</span>${esc(p.grid)}${p.km != null ? ' · ' + esc(p.km) + ' km' : ''}${p.object ? ' · object ' + esc(p.object) : ''}${p.text ? ' · ' + esc(p.text) : ''}`;
  if (p.kind === 'status') return `<span class="kind">STATUS</span>${esc(p.text)}`;
  if (p.kind === 'ack') return `<span class="kind">ACK</span>to ${esc(p.to)}`;
  return esc(p.text || '');
}
function renderDigi() {
  if (!DG) return;
  [...$('digiseg').children].forEach(b => b.classList.toggle('on', +b.dataset.d === DGD));
  const P = digiPk(), users = new Set(P.filter(p => !p.own).map(p => p.src)), sats = new Set(P.map(p => p.sat || p.norad));
  const span = DGD === 1 ? '24 h' : DGD + ' days';
  $('diginote').textContent = P.length ? `${users.size} station${users.size === 1 ? '' : 's'} via ${sats.size} satellite${sats.size === 1 ? '' : 's'} · last ${span}` : `nothing heard in the last ${span}`;
  if (!$('f_digi').open) return;
  $('digilist').innerHTML = P.length ? '<table><thead><tr><th>Time</th><th>Satellite</th><th>From</th><th>Path</th><th>Heard</th></tr></thead><tbody>'
    + P.slice(0, 400).map((p, i) => `<tr data-k="${i}" class="${p.own ? 'own' : ''}"><td class="t">${esc(fmtT(p.t * 1000))}</td><td>${esc(p.sat || '#' + p.norad)}</td>`
      + `<td class="call"><a href="https://aprs.fi/#!call=a%2F${encodeURIComponent(p.src)}" target="_blank" rel="noopener">${esc(p.src)}</a>${p.own ? ' <span class="sub small">(satellite)</span>' : ''}</td>`
      + `<td class="path">${esc([p.dst].concat(p.path || []).join(','))}</td><td>${digiWhat(p)}</td></tr>`).join('') + '</tbody></table>'
    : `<span class="empty">No packets in the last ${span}. Schedule passes of a digipeater satellite (ISS APRS 145.825, ERMINAZ-2U 435.900…) on its digipeater transmitter.</span>`;
  digiMap(P);
}
$('digiseg').addEventListener('click', e => { const d = +e.target.dataset.d; if (!d) return; DGD = d; try { localStorage.setItem('dash_digidays', d); } catch (x) {} renderDigi(); });
$('digibeac').addEventListener('change', renderDigi);
$('digilist').addEventListener('click', e => { const tr = e.target.closest('tr[data-k]'); if (!tr || e.target.tagName === 'A') return;
  const p = digiPk()[+tr.dataset.k]; if (MAP && p && p.lat != null) { MAP.setView([p.lat, p.lon], Math.max(MAP.getZoom(), 6)); const m = MARK[p.src]; if (m) m.openPopup(); } });
let LEAFLET = null;
function leaflet() {   // the map library loads only when this card is opened with positions to show
  if (LEAFLET) return LEAFLET;
  LEAFLET = new Promise((res, rej) => {
    const css = document.createElement('link'); css.rel = 'stylesheet'; css.href = 'https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.css';
    css.integrity = 'sha512-Zcn6bjR/8RZbLEpLIeOwNtzREBAJnUKESxces60Mpoj+2okopSAcSUIUOseddDm0cxnGQzxIR7vJgsLZbdLE3w=='; css.crossOrigin = 'anonymous'; document.head.appendChild(css);
    const js = document.createElement('script'); js.src = 'https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.js';
    js.integrity = 'sha512-BwHfrr4c9kmRkLw6iXFdzcdWV/PGkVgiIyIWLLlTSXzWQzxuSg4DiQUCpauz/EWjgk5TYQqX/kvn9pG1NpYfqg=='; js.crossOrigin = 'anonymous';
    js.onload = () => res(window.L); js.onerror = () => { LEAFLET = null; rej(); }; document.head.appendChild(js);
  });
  return LEAFLET;
}
async function digiMap(P) {
  const pos = {}; P.filter(p => p.lat != null).forEach(p => { if (!pos[p.src] || pos[p.src].t < p.t) pos[p.src] = p; });
  const list = Object.values(pos);
  $('digimap').hidden = !list.length; $('digimapnote').hidden = true;
  if (!list.length) return;
  let L; try { L = await leaflet(); } catch (e) { $('digimap').hidden = true; $('digimapnote').hidden = false; $('digimapnote').textContent = 'The map needs internet access in this browser (it loads from cdnjs and OpenStreetMap).'; return; }
  if (!MAP) {
    MAP = L.map('digimap', {worldCopyJump: true});
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom: 12, attribution: '&copy; OpenStreetMap contributors'}).addTo(MAP);
    MAPL = L.layerGroup().addTo(MAP);
  }
  MAPL.clearLayers(); MARK = {};
  const acc = getComputedStyle(document.documentElement).getPropertyValue('--acc').trim() || '#ff4a1c', b = [];
  if (DG.me) { L.circleMarker(DG.me, {radius: 7, color: '#fff', weight: 2, fillColor: '#111', fillOpacity: 1}).bindPopup('This station').addTo(MAPL); b.push(DG.me); }
  list.forEach(p => { const m = L.circleMarker([p.lat, p.lon], {radius: 6, color: p.own ? '#888' : acc, weight: 2, fillOpacity: .6})
    .bindPopup(`<b>${esc(p.src)}</b> via ${esc(p.sat || '')}<br>${esc(fmtT(p.t * 1000))}<br>${esc(p.grid)}${p.km != null ? ' · ' + esc(p.km) + ' km' : ''}${p.text ? '<br>' + esc(p.text) : ''}`).addTo(MAPL);
    MARK[p.src] = m; b.push([p.lat, p.lon]); });
  setTimeout(() => { MAP.invalidateSize(); if (b.length > 1) MAP.fitBounds(b, {padding: [24, 24], maxZoom: 7}); else MAP.setView(b[0], 5); }, 50);
}
// ---------- last pass waterfall (the picture the grader kept) ----------
const obsUrl = g => g.url || ('https://network.satnogs.org/observations/' + g.obs_id + '/');
let WFK = new Set(), WFsel = null, WFshown = null, WFG = null;
function showWF(G) {
  WFG = G;
  if (G === null) { WFshown = null; $('wf').className = 'empty'; $('wf').textContent = 'Needs the station-side grader: it keeps a copy of each waterfall.'; return; }
  const list = (G || []).filter(x => WFK.has(+x.obs_id));       // passes with a kept picture, newest first
  let n = WFsel ? list.findIndex(x => +x.obs_id === WFsel) : 0;
  if (n < 0) { WFsel = null; n = 0; }
  const g = list[n];
  if (!g) { WFshown = null; $('wf').className = 'empty'; $('wf').textContent = 'The waterfall of the next graded pass will show here. The grader keeps the last 10.'; return; }
  const key = [g.obs_id, g.sat, g.verdict, g.packets.length, n, list.length].join('|');
  if (key === WFshown) return;
  WFshown = key; $('wf').className = '';
  const latest = +g.obs_id === +(G[0] || {}).obs_id;
  $('wf').innerHTML = `<div id="wfbox" tabindex="0" title="Click to open the full waterfall. Left/right arrow keys: older/newer"><canvas id="wfc"></canvas></div>
    <div class="wfcap"><button type="button" class="mini" id="wfold" ${n >= list.length - 1 ? 'disabled' : ''} title="Older pass">&#8249; Older</button>
    <span style="flex:1;text-align:center"><b>${esc(g.sat || '#' + g.obs_id)}</b> <span class="sub">${g.sat ? '#' + esc(g.obs_id) + ' · ' : ''}${esc(fmtT(g.start || g.graded_at))}</span>
    · <span class="${vcls(g.verdict)}">${esc(vtxt(g.verdict))}</span> <span class="sub">(${n + 1} of ${list.length}${latest ? ', latest' : ''})</span></span>
    <button type="button" class="mini" id="wfnew" ${n <= 0 ? 'disabled' : ''} title="Newer pass">Newer &#8250;</button></div>
    <div class="sub small">Time runs upward (start at the bottom). The satellite's signal is near the centre line${g.packets.length ? '; green marks: packets the grader found' : ''}.
    <a href="${esc(obsUrl(g))}" target="_blank" rel="noopener" title="Opens this observation on SatNOGS Network, where you grade it (With / Without signal)"><b>Grade on SatNOGS &#8599;</b></a></div>`;
  const go = k => { const t = list[n + k]; if (!t) return; WFsel = k === -n ? null : +t.obs_id; WFshown = null; showWF(WFG); $('wfbox').focus(); };
  $('wfold').onclick = () => go(1); $('wfnew').onclick = () => go(-1);
  $('wfbox').onkeydown = e => { if (e.key === 'ArrowLeft') { e.preventDefault(); go(1); } else if (e.key === 'ArrowRight') { e.preventDefault(); go(-1); } };
  $('wfbox').onclick = () => window.open('/waterfall/' + g.obs_id + '.png', '_blank', 'noopener');
  const img = new Image();
  img.onload = () => { WFimg = {img, g}; drawWF(); };
  img.onerror = () => { $('wf').className = 'empty'; $('wf').textContent = 'Couldn\'t load the waterfall picture.'; WFshown = null; };
  img.src = '/waterfall/' + g.obs_id + '.png';
}
let WFimg = null;
function drawWF() {
  const c = $('wfc'); if (!c || !WFimg) return;
  const {img, g} = WFimg, box = $('wfbox'), dpr = window.devicePixelRatio || 1;
  // hidden (another tab showing): its box has no size, and a picture drawn now would come out
  // 50 x 50 and look blurry once shown. Draw it when the box is visible again (see showTab, resize).
  if (!box || box.clientWidth < 20 || box.clientHeight < 20) { drawWF.pending = true; return; }
  drawWF.pending = false;
  const W = Math.max(50, Math.round(box.clientWidth * dpr)), H = Math.max(50, Math.round(box.clientHeight * dpr));
  c.width = W; c.height = H;
  // plot area of a SatNOGS waterfall picture (832 x 1603: x 75-677, y 10-1590), scaled if the size differs
  const sx = img.naturalWidth / 832, sy = img.naturalHeight / 1603;
  let x0 = Math.round(75 * sx), x1 = Math.round(677 * sx), y0 = Math.round(10 * sy), y1 = Math.round(1590 * sy);
  const src = document.createElement('canvas'); src.width = img.naturalWidth; src.height = img.naturalHeight;
  const sc = src.getContext('2d', {willReadFrequently: true}); sc.drawImage(img, 0, 0);
  // some pictures' plot ends a little short of those lines: trim any white border left inside
  const isW = p => p[0] > 235 && p[1] > 235 && p[2] > 235;
  const rowW = y => { const p = sc.getImageData(x0, y, x1 - x0, 1).data; let n = 0; for (let i = 0; i < p.length; i += 4) n += isW(p.subarray(i, i + 3)); return n * 4 > p.length / 2; };
  const colW = x => { const p = sc.getImageData(x, y0, 1, y1 - y0).data; let n = 0; for (let i = 0; i < p.length; i += 4) n += isW(p.subarray(i, i + 3)); return n * 4 > p.length / 2; };
  while (y1 - y0 > 100 && rowW(y1 - 1)) y1--;
  while (y1 - y0 > 100 && rowW(y0)) y0++;
  while (x1 - x0 > 100 && colW(x1 - 1)) x1--;
  while (x1 - x0 > 100 && colW(x0)) x0++;
  const d = sc.getImageData(x0, y0, x1 - x0, y1 - y0).data, PW = x1 - x0, PH = y1 - y0;
  // smooth each row a little (3 pixels across) so wide packets stand out of the speckle, then
  // squeeze the pass into the box: each output pixel is the average of its group of rows, unless
  // the group holds something much brighter than the noise (a packet or CW line), which is kept,
  // so short bursts don't vanish and the background doesn't get brighter
  const sm = new Float32Array(PW * PH * 3);
  for (let r = 0; r < PH; r++) for (let x = 0; x < PW; x++) for (let ch = 0; ch < 3; ch++) {
    const k = (r * PW + x) * 4 + ch; let t = d[k], n = 1;
    if (x > 0) { t += d[k - 4]; n++; } if (x < PW - 1) { t += d[k + 4]; n++; }
    sm[(r * PW + x) * 3 + ch] = t / n;
  }
  const N = W * H, avg = new Float32Array(N * 3), mx = new Int32Array(N), jump = new Float32Array(N);
  for (let y = 0; y < H; y++) {
    const ra = Math.floor(y * PH / H), rb = Math.max(ra + 1, Math.floor((y + 1) * PH / H));
    for (let x = 0; x < W; x++) {
      const px = Math.min(PW - 1, Math.floor(x * PW / W));
      let best = -1, bk = 0, r0 = 0, g0 = 0, b0 = 0, lsum = 0;
      for (let r = ra; r < rb; r++) { const k = (r * PW + px) * 3, l = 3 * sm[k] + 6 * sm[k + 1] + sm[k + 2];
        r0 += sm[k]; g0 += sm[k + 1]; b0 += sm[k + 2]; lsum += l; if (l > best) { best = l; bk = k; } }
      const n = rb - ra, i = y * W + x;
      avg[i * 3] = r0 / n; avg[i * 3 + 1] = g0 / n; avg[i * 3 + 2] = b0 / n; mx[i] = bk; jump[i] = best - lsum / n;
    }
  }
  const sorted = Float32Array.from(jump).sort(), med = sorted[N >> 1];
  const mad = Float32Array.from(jump, v => Math.abs(v - med)).sort()[N >> 1] || 1, lim = med + 4 * 1.4826 * mad;
  const ctx = c.getContext('2d'), out = ctx.createImageData(W, H), o = out.data;
  for (let i = 0; i < N; i++) {
    const q = i * 4;
    if (jump[i] > lim) { const k = mx[i]; o[q] = sm[k]; o[q + 1] = sm[k + 1]; o[q + 2] = sm[k + 2]; }
    else { o[q] = avg[i * 3]; o[q + 1] = avg[i * 3 + 1]; o[q + 2] = avg[i * 3 + 2]; }
    o[q + 3] = 255;
  }
  ctx.putImageData(out, 0, 0);
  ctx.fillStyle = 'rgba(255,255,255,.55)';
  ctx.fillRect(Math.round(W / 2), 0, Math.max(1, dpr), 6 * dpr); ctx.fillRect(Math.round(W / 2), H - 6 * dpr, Math.max(1, dpr), 6 * dpr);
  ctx.fillStyle = '#5fd38d';
  ;(g.packets || []).forEach(f => { const y = Math.round(H * ((1590 - f * 1580) * sy - y0) / (y1 - y0));  /* grader positions use rows 10-1590 */ ctx.fillRect(0, y - dpr, 7 * dpr, 2 * dpr); ctx.fillRect(W - 7 * dpr, y - dpr, 7 * dpr, 2 * dpr); });
}
window.addEventListener('resize', () => { clearTimeout(drawWF.t); drawWF.t = setTimeout(drawWF, 150); });
$('history').addEventListener('click', e => { const id = e.target.dataset.wf; if (!id) return;
  WFsel = +id === +((WFG || [])[0] || {}).obs_id ? null : +id; WFshown = null; showTab('dash'); showWF(WFG); $('wf').scrollIntoView({behavior: 'smooth', block: 'center'}); });
async function load() {
  try { const r = await fetch('/api/status', {cache: 'no-store'}); data = await r.json(); render(); renderUsage(); }
  catch (e) { $('upd').textContent = 'Can\'t reach the station page server'; }
}
$('refresh').addEventListener('click', load);
// the header stays at the top; once the page is scrolled it shrinks to save room (on a phone, to the tabs)
{ let was = null; const onScroll = () => { const sc = window.scrollY > 30; if (sc !== was) { document.body.classList.toggle('scrolled', sc); was = sc; } };
  window.addEventListener('scroll', onScroll, {passive: true}); onScroll(); }
// colours: Auto follows the device's Light/Dark setting; Dark or Light is remembered per browser
function themeShow() { const t = document.documentElement.dataset.theme || 'auto'; $('theme').textContent = {auto: '◐ Auto', dark: '● Dark', light: '○ Light'}[t];
  const m = document.querySelectorAll('meta[name=theme-color]'); if (t !== 'auto') m.forEach(x => x.content = t === 'dark' ? '#120d0b' : '#f6f4f1'); }
$('theme').addEventListener('click', () => { const order = ['auto', 'dark', 'light'], cur = document.documentElement.dataset.theme || 'auto', nx = order[(order.indexOf(cur) + 1) % 3];
  if (nx === 'auto') delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = nx;
  try { localStorage.setItem('dash_theme', nx); } catch (e) {} themeShow(); if (MAP) MAP.invalidateSize(); });
themeShow();

// ---------- settings ----------
// The page's own yes/no box. Browser confirm() pop-ups can be switched off ("don't let this page
// create more dialogs", or inside a frame), and then silently answer Cancel.
function ask(msg, ok) {
  return new Promise(res => {
    const d = $('askdlg');
    if (!d || typeof d.showModal !== 'function') return res(window.confirm(msg));
    $('askmsg').textContent = msg; $('askok').textContent = ok || 'OK';
    const done = v => { $('askok').onclick = $('askno').onclick = d.oncancel = null; if (d.open) d.close(); res(v); };
    $('askok').onclick = () => done(true); $('askno').onclick = () => done(false);
    d.oncancel = e => { e.preventDefault(); done(false); };
    d.showModal(); $('askok').focus();
  });
}
const post = (u, b) => fetch(u, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Dash': '1'}, body: JSON.stringify(b || {})}).then(async r => ({ok: r.ok, status: r.status, j: await r.json().catch(() => ({}))}));
const PAT = {int: /^\d{1,6}$/, num: /^-?\d+(\.\d+)?$/, rate: /^\d+(\.\d+)?([eE]\d+)?$/, token: /^[0-9a-fA-F]{40}$/, device: /^[A-Za-z0-9_=,.:\/ -]{1,120}$/, word: /^[A-Za-z0-9_. -]{1,40}$/, rotmodel: /^(ROT_MODEL_[A-Z0-9_]+|\d{1,6})$/, baud: /^(1200|2400|4800|9600|19200|38400|57600|115200)$/, port: /^[A-Za-z0-9_.:\/-]{1,120}$/, opts: /^[A-Za-z0-9_.:\/= -]{1,200}$/, image: /^librespace\/satnogs-client:[A-Za-z0-9][A-Za-z0-9._-]{0,60}$/};
const PRESETS = [['', 'SDR presets…'], ['rtl', 'RTL-SDR', 'driver=rtlsdr', '2.048e6', 'RX', '42'], ['rtl3', 'RTL-SDR on a Pi 3', 'driver=rtlsdr', '1.024e6', 'RX', '42'], ['airspyr2', 'Airspy R2', 'driver=airspy', '2.5e6', '', '43'], ['airspymini', 'Airspy Mini', 'driver=airspy', '3e6', '', '43'], ['lime', 'LimeSDR Mini', 'driver=lime', '2.048e6', 'LNAW', '20'], ['pluto', 'PlutoSDR', 'driver=plutosdr', '2e6', 'A_BALANCED', '50'], ['sdrplay', 'SDRplay', 'driver=sdrplay', '2e6', 'Tuner 1 50 ohm', '34'], ['usrp', 'USRP B200/B210', 'driver=uhd', '2e6', 'RX2', '50']];
let S = null, applyTimer = null;
function showTab(name) {
  [['dash', 'tab_dash', 'dash'], ['res', 'tab_res', 'res'], ['sched', 'tab_sched', 'sched'], ['set', 'tab_set', 'settings']].forEach(([n, b, sec]) => {
    $(b).classList.toggle('on', n === name); $(sec).hidden = n !== name; });
  $('refresh').hidden = name !== 'dash' && name !== 'res';
  try { if (name === 'dash' || name === 'res') localStorage.setItem('dash_tab', name); } catch (e) {}
  if (name === 'res') { renderPics(); if ($('f_digi').open) renderDigi(); }
  if (name === 'dash' && drawWF.pending) setTimeout(drawWF, 0);
  if (name === 'set') openSettings();
  if (name === 'sched') openSched();
}
$('tab_dash').addEventListener('click', () => showTab('dash'));
$('tab_sched').addEventListener('click', () => showTab('sched'));
$('tab_res').addEventListener('click', () => showTab('res'));
try { if (localStorage.getItem('dash_tab') === 'res') showTab('res'); } catch (e) {}
$('tab_set').addEventListener('click', () => showTab('set'));
async function openSettings() {
  const r = await fetch('/api/settings', {cache: 'no-store'});
  if (r.status === 401) { $('login').hidden = false; $('editor').hidden = true; $('lp').focus(); return; }
  S = await r.json(); $('login').hidden = true; $('editor').hidden = false;
  const who = await (await fetch('/api/session')).json(); $('who').textContent = who.user || '';
  drawFields(); $('diff').hidden = true; $('emsg').textContent = '';
  openMqtt(); openSstv(); openRotor(); openDigi(); openCount(); openShare(); openKit(); openWatchdog();
  if (S.apply && (S.apply.running || S.apply.started)) showApply(S.apply);
  $('undo').disabled = !S.backups.length; $('undo').title = S.backups.length ? 'Restore the settings from before the last change' : 'Nothing to undo yet';
}
$('loginf').addEventListener('submit', async e => {
  e.preventDefault(); $('lmsg').textContent = '';
  const r = await post('/api/login', {user: $('lu').value.trim(), password: $('lp').value});
  $('lp').value = '';
  if (r.ok) { const back = afterLogin; afterLogin = null; if (back) showTab(back); else openSettings(); } else $('lmsg').textContent = r.j.error || 'Login failed';
});
$('logout').addEventListener('click', async () => { await post('/api/logout'); openSettings(); });

// ---------- grade publishing (MQTT) ----------
let MQ = null;
async function openMqtt() {
  const r = await fetch('/api/mqtt', {cache: 'no-store'});
  if (!r.ok) return;
  MQ = await r.json();
  $('mq_none').hidden = MQ.installed; $('mq_form').hidden = !MQ.installed;
  if (!MQ.installed) return;
  $('mq_on').checked = MQ.enabled; $('mq_host').value = MQ.host; $('mq_port').value = MQ.port;
  $('mq_topic').value = MQ.topic; $('mq_user').value = MQ.user; $('mq_pass').value = ''; $('mq_clear').checked = false;
  $('mq_pwhint').textContent = MQ.pass_set ? 'saved; leave blank to keep it' : 'none saved';
  $('mq_clearbox').hidden = !MQ.pass_set;
  $('mq_client').textContent = MQ.have_client ? '' : 'mosquitto-clients isn\'t installed yet; turning MQTT on or sending a test installs it (about a minute on a Pi 3).';
  $('mq_undo').disabled = !MQ.backups.length;
  mqState(); mqErr({});
}
function mqState() { ['mq_host', 'mq_port', 'mq_topic', 'mq_user', 'mq_pass'].forEach(i => $(i).disabled = !$('mq_on').checked); $('mq_test').disabled = !$('mq_on').checked; }
function mqErr(f) { ['host', 'port', 'topic', 'user', 'password'].forEach(k => { $('mqe_' + k).textContent = f[k] || ''; const i = $(k === 'password' ? 'mq_pass' : 'mq_' + k); if (i) i.classList.toggle('err', !!f[k]); }); }
function mqBody() { return {enabled: $('mq_on').checked, host: $('mq_host').value.trim(), port: $('mq_port').value.trim(), topic: $('mq_topic').value.trim(), user: $('mq_user').value.trim(), password: $('mq_pass').value, clear_pass: $('mq_clear').checked}; }
async function mqSend(url, busy) {
  const btns = ['mq_save', 'mq_test', 'mq_undo'].map($); btns.forEach(b => b.disabled = true);
  $('mq_msg').className = 'small sub'; $('mq_msg').textContent = busy;
  const r = await post(url, url.endsWith('undo') ? {} : mqBody());
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  mqErr(r.j.fields || {});
  $('mq_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('mq_msg').textContent = r.j.msg || r.j.error || (r.ok ? 'Done.' : 'Failed.');
  btns.forEach(b => b.disabled = false); mqState();
  if (r.ok && !url.endsWith('test')) { const m = $('mq_msg').textContent, c = $('mq_msg').className; await openMqtt(); $('mq_msg').textContent = m; $('mq_msg').className = c; load(); }
}
$('mq_on').addEventListener('change', mqState);
$('mq_save').addEventListener('click', () => mqSend('/api/mqtt', 'Saving…'));
$('mq_test').addEventListener('click', () => mqSend('/api/mqtt/test', 'Sending a test message…'));
$('mq_undo').addEventListener('click', async () => { if (await ask('Put back the MQTT settings from before the last change?')) mqSend('/api/mqtt/undo', 'Restoring…'); });
$('mq_copy').addEventListener('click', () => navigator.clipboard && navigator.clipboard.writeText($('mq_cmd').textContent));
// ---------- SSTV pictures ----------
let SV = null;
async function openSstv() {
  const r = await fetch('/api/sstv', {cache: 'no-store'}); if (!r.ok) return;
  SV = await r.json();
  const why = !SV.grader ? 'Needs the station-side grader, which runs the decoder after each pass. Install it with the install.sh line shown under Grade publishing.'
    : !SV.decoder ? 'The SSTV decoder (kit_sstv.py) isn\'t on this station yet: re-run install.sh to add it.' : '';
  $('sv_none').hidden = !why; $('sv_none').textContent = why; $('sv_form').hidden = !SV.grader;
  $('sv_on').checked = SV.on; $('sv_up').checked = SV.upload; svTags(); svLog();
}
function svName(n) { return (SV.names && SV.names[n]) || ('#' + n); }
function svTags() { $('sv_tags').innerHTML = SV.sats.map((n, i) => `<span class="tag" title="NORAD ${esc(n)}">${esc(svName(n))}<button type="button" data-unsv="${i}" title="Remove">&times;</button></span>`).join(''); }
function svLog() {
  const L = SV.log || [];
  $('sv_log').innerHTML = L.length ? 'Recent SSTV checks:<ul>' + L.map(e => `<li>${esc(new Date(e.at * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}))} · <a href="https://network.satnogs.org/observations/${esc(e.obs)}/" target="_blank" rel="noopener">#${esc(e.obs)}</a> ${esc(svName(e.norad))}: ${esc(e.note || '')}${(e.pictures || []).length ? ' (' + esc(e.pictures.map(p => p.mode).join(', ')) + ')' : ''}</li>`).join('') + '</ul>'
    : (SV.on ? 'No SSTV passes checked yet.' : '');
}
$('sv_tags').addEventListener('click', e => { const i = e.target.dataset.unsv; if (i === undefined) return; SV.sats.splice(+i, 1); svTags(); });
$('sv_add').addEventListener('keydown', e => {
  if (e.key !== 'Enter' && e.key !== ',') return; e.preventDefault();
  const n = parseInt($('sv_add').value, 10); if (n > 0 && !SV.sats.includes(n)) { SV.sats.push(n); svTags(); } $('sv_add').value = '';
});
$('sv_add').addEventListener('blur', () => { const n = parseInt($('sv_add').value, 10); if (n > 0 && !SV.sats.includes(n)) { SV.sats.push(n); svTags(); } $('sv_add').value = ''; });
$('sv_reset').addEventListener('click', () => { SV.sats = SV.default.slice(); svTags(); $('sv_msg').className = 'small sub'; $('sv_msg').textContent = 'Default list back: click Save.'; });
$('sv_save').addEventListener('click', async () => {
  $('sv_msg').className = 'small sub'; $('sv_msg').textContent = 'Saving…';
  const r = await post('/api/sstv', {on: $('sv_on').checked, upload: $('sv_up').checked, sats: SV.sats});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('sv_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('sv_msg').textContent = r.j.msg || r.j.error || '';
  if (r.ok) { const m = $('sv_msg').textContent; await openSstv(); $('sv_msg').textContent = m; $('sv_msg').className = 'small ok'; }
});
// ---------- digipeater traffic settings ----------
async function openDigi() {
  const r = await fetch('/api/digi/config', {cache: 'no-store'}); if (!r.ok) return;
  const c = await r.json();
  $('dg_none').hidden = c.grader; $('dg_none').textContent = c.grader ? '' : 'Without the station-side grader only passes from SatNOGS (the last week) are shown; the grader keeps every pass\'s frames.';
  $('dg_on').checked = c.on; $('dg_mqtt').checked = c.mqtt; $('dg_topic').value = c.topic; $('dg_topic').placeholder = c.default_topic;
  $('dg_mqhint').textContent = c.mqtt_host ? `(broker ${c.mqtt_host}, set under Grade publishing)` : '(set up the broker under Grade publishing first)';
}
$('dg_save').addEventListener('click', async () => {
  $('dg_msg').className = 'small sub'; $('dg_msg').textContent = 'Saving…';
  const r = await post('/api/digi/config', {on: $('dg_on').checked, mqtt: $('dg_mqtt').checked, topic: $('dg_topic').value.trim()});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('dg_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('dg_msg').textContent = r.j.msg || r.j.error || '';
  if (r.ok) loadDigi();
});
// ---------- shared rotator ----------
let SH = null;
function sharePill(sh) {
  if (!sh) return '';
  const other = sh.linked ? 'station ' + sh.linked : 'the other station';
  const [cls, txt, tip] = {
    free: ['ver', `Rotator: shared with ${sh.linked || 'another station'}`, 'The shared rotator is free: the first pass to start takes it'],
    here: ['online', 'Rotator: in use here', "This station's pass has the shared rotator"],
    other: ['update', `Rotator: in use by ${sh.linked || 'another station'}`, `${other} has the shared rotator; a pass here records with the antenna where that pass points it`],
    down: ['offline', `Rotator: ${sh.linked || 'host'} not answering`, sh.err || "Can't reach the station that has the rotator"],
    trouble: ['offline', 'Rotator: problem', sh.err || "rotctld isn't running"],
  }[sh.state] || ['ver', 'Rotator: shared', ''];
  return ` <span class="net ${cls} sharepill" data-share="1" title="${esc(tip)}">${esc(txt)}</span>`;
}
function shWho(ip) { return !ip ? '' : (SH && (ip === SH.me || /^172\.(1[6-9]|2\d|3[01])\./.test(ip))) ? 'this station' : ip; }
let SH_EDIT = false;
function shDraw() {
  const m = $('sh_mode').value;
  $('sh_host').hidden = m !== 'host'; $('sh_client').hidden = m !== 'client'; $('sh_linkbox').hidden = m === 'off';
  if (!SH) return;
  const on = SH.mode && SH.mode !== 'off';
  $('sh_form').hidden = on && !SH_EDIT;
  if (!on) { $('sh_status').innerHTML = ''; $('sh_logbox').hidden = true; return; }
  const c = SH.conf || {}, ln = c.linked ? 'station ' + c.linked : 'the other station';
  const who = SH.holder ? shWho(SH.holder) : '';
  const st = [SH.mode === 'host' ? `<b>Sharing</b> this station's rotator with ${esc(ln)} (${esc(SH.address || '')})`
                                 : `<b>Using</b> the rotator of ${esc(ln)} (${esc(c.address || '')})`];
  st.push(SH.holder ? `In use by <b>${esc(who === 'this station' ? 'this station' : ln)}</b> since ${esc(hm(SH.since * 1000))}` : 'Free');
  if (SH.err) st.push(`<span class="bad">${esc(SH.err)}</span>`);
  if ((SH.pending || []).length) st.push('<span class="warn">settings apply after the pass</span>');
  $('sh_status').innerHTML = st.join(' · ') + (SH_EDIT ? '' : ' <button type="button" class="mini" id="sh_edit">Change</button>');
  if ($('sh_edit')) $('sh_edit').onclick = () => { SH_EDIT = true; shDraw(); };
  $('sh_logbox').hidden = !(SH.log || []).length;
  $('sh_log').innerHTML = (SH.log || []).slice(0, 10).map(([t, msg]) => `<li>${esc(fmtT(t * 1000))} · ${esc(msg)}</li>`).join('');
}
async function openShare() {
  const r = await fetch('/api/rotorshare', {cache: 'no-store'}); if (!r.ok) return;
  SH = await r.json();
  const c = SH.conf || {};
  $('sh_mode').value = SH.mode || 'off';
  $('sh_baud').innerHTML = BAUDS.map(b => `<option value="${b}">${b || 'Not set (Hamlib default)'}</option>`).join('');
  // host mode: start from this station's own USB rotator settings, if it has one
  const fv = k => (document.querySelector(`[data-k="${k}"]`) || {}).value || '';
  const direct = fv('satnogs_rot_port').startsWith('/dev/');
  $('sh_model').value = c.model || (direct ? fv('satnogs_rot_model') : '');
  $('sh_dev').value = c.device || (direct ? fv('satnogs_rot_port') : '');
  $('sh_baud').value = c.baud != null ? c.baud : (direct ? fv('satnogs_rot_baud') : '9600');
  $('sh_addr').value = c.address || ''; $('sh_linked').value = c.linked || '';
  shDraw();
}
$('sh_mode').addEventListener('change', shDraw);
$('sh_save').addEventListener('click', async () => {
  const mode = $('sh_mode').value;
  const apply = mode !== 'off' && await ask((mode === 'host'
    ? "Save, and point this station's own SatNOGS client at the shared rotator?"
    : "Save, and point this station's SatNOGS client at the shared rotator?")
    + ' Applying restarts the client for a few seconds; during a pass it waits until the pass ends.', 'Save and apply');
  $('sh_msg').className = 'small sub'; $('sh_msg').textContent = 'Saving…';
  const r = await post('/api/rotorshare', {mode, model: $('sh_model').value.trim(), device: $('sh_dev').value.trim(), apply,
    baud: $('sh_baud').value, address: $('sh_addr').value.trim(), linked: $('sh_linked').value.trim()});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('sh_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('sh_msg').textContent = r.j.msg || r.j.error || '';
  if (r.ok && r.j.fill) Object.entries(r.j.fill).forEach(([k, v]) => { const el = document.querySelector(`[data-k="${k}"]`); if (!el) return;
    if (el.type === 'checkbox') el.checked = !!v; else el.value = v; el.classList.add('changed'); });
  if (r.ok && r.j.applying) pollApply();
  if (r.ok) { SH_EDIT = false; setTimeout(openShare, 1500); }
});
// ---------- kit user count (opt out per station) ----------
// ---------- updating the kit from the page (2026.41.0) ----------
const UPD = {busy: false, timer: null, from: null};
function updShow(d) {
  const st = d.state;
  UPD.busy = st === 'running' || st === 'restarting';
  $('updrun').hidden = !(UPD.busy || ((st === 'done' || st === 'failed') && d.finished && Date.now() / 1000 - d.finished < 600));
  if (!$('updrun').hidden) $('updnote').hidden = true;
  $('updmsg').innerHTML = st === 'running' ? `<b>Updating to ${esc(d.to)}…</b> <span class="sub">Installing; the dashboard restarts on its own when it's done. The SatNOGS client keeps running.</span>`
    : st === 'restarting' ? `<b>Updated to ${esc(d.to)}.</b> <span class="sub">The dashboard is restarting…</span>`
    : st === 'done' ? `<b class="ok">Updated to ${esc(d.to)}.</b>` + (d.auto ? ' <span class="sub">(automatic)</span>' : '')
    : st === 'failed' ? `<b class="bad">The update to ${esc(d.to)} didn't finish${d.why ? ': ' + esc(d.why) : ''}.</b> <span class="sub">This station still runs ${esc(d.kit)}. The installer output below says why.</span>` : '';
  if (d.log) $('updlog').textContent = d.log.join('\n');
  $('updlogbox').open = st === 'failed';
}
async function updPoll() {
  clearTimeout(UPD.timer);
  let d = null;
  try { const r = await fetch('/api/update', {cache: 'no-store'}); if (r.ok) d = await r.json(); } catch (e) {}
  if (!d) {                                          // the dashboard is restarting: keep asking
    $('updmsg').innerHTML = '<b>The dashboard is restarting…</b>';
    UPD.timer = setTimeout(updPoll, 2000);
    return;
  }
  if (UPD.from && d.kit !== UPD.from) {              // the new dashboard is answering: load its page
    $('updmsg').innerHTML = `<b class="ok">Updated to ${esc(d.kit)}.</b> Reloading…`;
    setTimeout(() => location.reload(), 1500);
    return;
  }
  updShow(d);
  kuShow(d);
  if (UPD.busy) UPD.timer = setTimeout(updPoll, 2000);
}
async function updateNow() {
  const r0 = await fetch('/api/update', {cache: 'no-store'}).then(r => r.json()).catch(() => ({}));
  if (!(await ask(`Update this station to ${r0.latest || 'the latest version'}? It takes a minute or two. The dashboard and the grader restart; the SatNOGS client keeps running.`, 'Update now'))) return;
  const r = await post('/api/update', {action: 'start'});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  if (!r.ok) {
    $('updrun').hidden = false; $('updnote').hidden = true;
    $('updmsg').innerHTML = `<b class="bad">${esc(r.j.error || 'The update didn\'t start.')}</b>`;
    return;
  }
  UPD.from = r0.kit;
  UPD.busy = true;
  updPoll();
}
function kuShow(d) {
  const newer = d.newer && !UPD.busy;
  $('ku_ver').innerHTML = `This station runs <b>${esc(d.kit)}</b>. ` + (d.latest ? (newer ? `Version <b>${esc(d.latest)}</b> is available.` : 'That\'s the latest.') : (d.check_error ? 'Couldn\'t check GitHub: ' + esc(d.check_error) : ''));
  $('ku_go').hidden = !newer;
  $('ku_auto').checked = !!d.auto;
}
function wdShow(d) {
  $('wd_freeze').checked = !!d.freeze;
  $('wd_net').checked = !!d.net;
  const m = [];
  if (d.freeze) m.push(`Freeze watchdog on (${esc(d.freeze_sec)})` + (d.freeze_by === 'by hand' ? ', set up by hand' : ''));
  if (d.net) m.push(d.net_timer === 'active' ? 'Network watchdog running' : `<span class="bad">Network watchdog timer ${esc(d.net_timer || 'not installed')}</span>`);
  $('wd_msg').className = 'small sub'; $('wd_msg').innerHTML = m.join(' · ');
  $('wd_logbox').hidden = !(d.net_log || []).length;
  $('wd_log').innerHTML = (d.net_log || []).map(l => `<li>${esc(l)}</li>`).join('');
}
async function openWatchdog() {
  const d = await fetch('/api/watchdog', {cache: 'no-store'}).then(r => r.json()).catch(() => null);
  if (d) wdShow(d);
}
for (const [id, key] of [['wd_freeze', 'freeze'], ['wd_net', 'net']]) {
  $(id).addEventListener('change', async () => {
    const r = await post('/api/watchdog', {[key]: $(id).checked});
    if (r.status === 401) { afterLogin = 'set'; $(id).checked = !$(id).checked; return openSettings(); }
    if (r.ok) wdShow(r.j); else { $('wd_msg').className = 'small bad'; $('wd_msg').textContent = r.j.error || 'Failed'; }
  });
}
async function openKit() {
  const d = await fetch('/api/update', {cache: 'no-store'}).then(r => r.json()).catch(() => null);
  if (d) kuShow(d);
}
$('ku_go').addEventListener('click', updateNow);
$('ku_check').addEventListener('click', async () => {
  $('ku_msg').className = 'small sub'; $('ku_msg').textContent = 'Checking GitHub…';
  const r = await post('/api/update', {action: 'check'});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('ku_msg').textContent = r.j.error ? 'Couldn\'t check: ' + r.j.error : '';
  openKit();
  load();
});
$('ku_auto').addEventListener('change', async () => {
  const r = await post('/api/update', {action: 'auto', on: $('ku_auto').checked});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('ku_msg').className = 'small ' + (r.ok ? 'ok' : 'bad');
  $('ku_msg').textContent = r.ok ? (r.j.auto ? 'This station installs new releases by itself.' : 'Updates only when you click Update now.') : (r.j.error || 'Failed');
});
fetch('/api/update', {cache: 'no-store'}).then(r => r.json()).then(d => {           // an update under way when the page opened
  if (d.state === 'running' || d.state === 'restarting') { UPD.from = d.from; UPD.busy = true; updPoll(); }
  else updShow(d);
}).catch(() => {});

async function openCount() { const r = await fetch('/api/count', {cache: 'no-store'}); if (r.ok) $('ct_on').checked = (await r.json()).count; }
$('ct_save').addEventListener('click', async () => {
  const r = await post('/api/count', {count: $('ct_on').checked});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('ct_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('ct_msg').textContent = r.j.msg || r.j.error || '';
});
// ---------- rotator test ----------
let RT_POLL = null;
let RTP = null;
function rtShow(j) {
  if (j.az !== undefined) { $('rt_az').textContent = Math.round(j.az) + '°'; $('rt_el').textContent = Math.round(j.el) + '°'; }
  if (j.error) { $('rt_msg').className = 'small bad'; $('rt_msg').textContent = j.error; }
  else if (j.warn) { $('rt_msg').className = 'small warn'; $('rt_msg').textContent = j.warn; }
}
async function openRotor() {
  const r = await fetch('/api/rotor', {cache: 'no-store'}); if (!r.ok) return;
  const j = await r.json();
  $('rt_none').hidden = j.enabled; $('rt_form').hidden = !j.enabled;
  $('rt_none').className = 'small sub';
  $('rt_none').textContent = j.enabled ? '' : 'No rotator is set up on this station ("Rotator in use" is off above).';
  $('rt_tel').max = j.flip ? 180 : 90;
  if (j.enabled) { $('rt_msg').className = 'small sub'; $('rt_msg').textContent = j.model ? `${j.model}${j.port ? ' on ' + j.port : ''}` : ''; rtShow(j); }
  $('rt_after').checked = !!j.park_after;
  RTP = j.park; $('rt_paz').value = RTP ? RTP.az : ''; $('rt_pel').value = RTP ? RTP.el : '';
  $('rt_pnote').textContent = RTP ? '' : "not set: Park uses the controller's own park, if it has one";
}
async function rtCmd(cmd, extra, busy) {
  clearInterval(RT_POLL); RT_POLL = null;
  ['rt_go', 'rt_park', 'rt_read'].forEach(i => $(i).disabled = true);
  $('rt_msg').className = 'small sub'; $('rt_msg').textContent = busy;
  const r = await post('/api/rotor', Object.assign({cmd}, extra || {}));
  ['rt_go', 'rt_park', 'rt_read'].forEach(i => $(i).disabled = false);
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  rtShow(r.j);
  if (!r.ok) return;
  if (r.j.warn) return;                       // moved, but passes won't track until settings are applied
  $('rt_msg').className = 'small ok';
  if (cmd === 'goto' || cmd === 'park') {
    $('rt_msg').textContent = 'Moving… (position updates every 3 s; Stop halts it)';
    let n = 0, last = '';
    RT_POLL = setInterval(async () => {
      const p = await post('/api/rotor', {cmd: 'read'}); rtShow(p.j);
      const now = p.j.az + ',' + p.j.el;
      if (!p.ok || ++n > 60 || now === last) { clearInterval(RT_POLL); RT_POLL = null; if (p.ok) { $('rt_msg').className = 'small ok'; $('rt_msg').textContent = 'Stopped moving.'; } }
      last = now;
    }, 3000);
  } else $('rt_msg').textContent = cmd === 'stop' ? 'Stop sent.' : 'Position read.';
}
$('rt_read').addEventListener('click', () => rtCmd('read', null, 'Reading…'));
$('rt_go').addEventListener('click', () => rtCmd('goto', {az: $('rt_taz').value, el: $('rt_tel').value}, 'Sending…'));
$('rt_stop').addEventListener('click', () => rtCmd('stop', null, 'Stopping…'));
$('rt_park').addEventListener('click', async () => { if (await ask(RTP ? `Send the rotator to its park position (az ${RTP.az}°, el ${RTP.el}°)?` : "Send the rotator to the controller's own park position? (No park position is saved here.)", 'Park')) rtCmd('park', null, 'Parking…'); });
$('rt_psave').addEventListener('click', async () => {
  const r = await post('/api/rotor', {cmd: 'setpark', az: $('rt_paz').value, el: $('rt_pel').value});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  if (r.ok) { RTP = r.j.park; $('rt_pnote').className = 'small ok'; $('rt_pnote').textContent = 'Saved.'; }
  else { $('rt_pnote').className = 'small bad'; $('rt_pnote').textContent = r.j.error || 'Failed'; }
});
$('rt_after').addEventListener('change', async () => {
  const r = await post('/api/rotor', {cmd: 'parkafter', on: $('rt_after').checked});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('rt_pnote').className = 'small ' + (r.ok ? 'ok' : 'bad');
  $('rt_pnote').textContent = r.ok ? (r.j.park_after ? 'Parks 30 s after each pass (unless the next pass starts within 10 minutes).' : 'No parking after passes.') : (r.j.error || 'Failed');
});
document.querySelector('.rtquick').addEventListener('click', e => { const q = e.target.dataset.q; if (!q) return; const [a, b] = q.split(','); $('rt_taz').value = a; $('rt_tel').value = b; });
function drawFields() {
  const groups = {};
  S.fields.forEach(f => (groups[f.group] = groups[f.group] || []).push(f));
  $('groups').innerHTML = Object.entries(groups).map(([g, fs]) => `<div class="card"><h2>${esc(g)}</h2>`
    + (g === 'Radio' ? `<label>Fill in from a preset<select id="preset">${PRESETS.map(p => `<option value="${p[0]}">${esc(p[1])}</option>`).join('')}</select></label>` : '')
    + fs.map(f => f.kind === 'image' ? imageField(f) : f.kind === 'bool'
      ? `<label class="chk"><input type="checkbox" data-k="${f.key}" ${f.value ? 'checked' : ''}> ${esc(f.label)}</label>${f.help ? '<small class="sub">' + esc(f.help) + '</small>' : ''}`
      : `<label for="f_${f.key}">${esc(f.label)}<small>${esc(f.help)}</small></label>`
        + (f.kind === 'token'
          ? `<input id="f_${f.key}" data-k="${f.key}" type="password" autocomplete="off" placeholder="${f.set ? 'Set. Leave blank to keep it' : 'Not set'}">`
          : f.kind === 'baud'
          ? `<select id="f_${f.key}" data-k="${f.key}">${BAUDS.map(b => `<option value="${b}" ${String(f.value) === b ? 'selected' : ''}>${b || 'Not set (the client uses 19200)'}</option>`).join('')}</select>`
          : f.kind === 'rotmodel'
          ? `<input id="f_${f.key}" data-k="${f.key}" value="${esc(f.value)}" spellcheck="false" list="rotmodels" placeholder="Type to find: 232, spid, easycomm…"><datalist id="rotmodels"></datalist>`
          : `<input id="f_${f.key}" data-k="${f.key}" value="${esc(f.value)}" spellcheck="false">`) + `<div class="ferr" id="e_${f.key}"></div>`).join('') + '</div>').join('');
  if ($('rotmodels')) rotModels();
  $('other').textContent = (S.other_keys.length ? S.other_keys.join(', ') + ' (kept as they are)' : 'None.')
    + ((S.old_keys || []).length ? ' Left over from older SatNOGS setups (current SatNOGS ignores them, harmless): ' + S.old_keys.join(', ') + '.' : '');
  $('preset').addEventListener('change', e => {
    const p = PRESETS.find(x => x[0] === e.target.value); if (!p || !p[0]) return;
    [['satnogs_soapy_rx_device', p[2]], ['satnogs_rx_samp_rate', p[3]], ['satnogs_antenna', p[4]], ['satnogs_rf_gain', p[5]]].forEach(([k, v]) => { const i = document.querySelector(`[data-k="${k}"]`); if (i) i.value = v; });
    $('emsg').textContent = 'Preset filled in device, sample rate, antenna and gain. Check the gain suits your setup before applying.';
  });
  const img = document.querySelector('[data-k="docker_satnogs_client_image"]');
  if (img) { img.addEventListener('change', imageNote); imageNote(); }
}
const BAUDS = ['', '1200', '2400', '4800', '9600', '19200', '38400', '57600', '115200'];
// Rotator model: the Hamlib models the SatNOGS client knows, shown by maker and name, saved as the name
let RMOD = null;
async function rotModels() {
  if (!RMOD) { try { const r = await fetch('/api/rotor/models', {cache: 'no-store'}); if (r.ok) RMOD = await r.json(); } catch (e) {} }
  if (!RMOD || !$('rotmodels')) return;
  const lab = m => (m[2] || m[3] ? `${m[2]} – ${m[3]}` : m[0].replace('ROT_MODEL_', '')) + ` (${m[1]})`;
  const com = RMOD.common.map(n => RMOD.models.find(m => m[0] === n)).filter(Boolean);
  const rest = RMOD.models.filter(m => !RMOD.common.includes(m[0])).sort((a, b) => (a[2] + a[3]).localeCompare(b[2] + b[3]));
  $('rotmodels').innerHTML = com.concat(rest).map(m => `<option value="${esc(m[0])}" label="${esc(lab(m))}">${esc(lab(m))}</option>`).join('');
}
const IMG = 'librespace/satnogs-client:';
function imageField(f) {
  const cur = f.value || '', opts = [['', 'Stable: what SatNOGS setup installs' + (f.stable ? ' (' + f.stable + ')' : '')]];
  if (f.dev) opts.push([IMG + f.dev, 'Development: newest test build (' + f.dev + ')']);
  (f.choices || []).forEach(t => { if (t !== f.dev) opts.push([IMG + t, (t.includes('unstable') ? 'Development build ' : 'Release ') + t]); });
  if (cur && !opts.some(o => o[0] === cur)) opts.push([cur, 'Current choice: ' + cur.replace(IMG, '')]);
  return `<label for="f_${f.key}">${esc(f.label)}<small>${esc(f.help)}</small></label>`
    + `<select id="f_${f.key}" data-k="${f.key}">${opts.map(o => `<option value="${esc(o[0])}" ${o[0] === cur ? 'selected' : ''}>${esc(o[1])}</option>`).join('')}</select>`
    + `<div class="ferr" id="e_${f.key}"></div><p class="small" id="imgnote"></p>`;
}
function imageNote() {
  const v = document.querySelector('[data-k="docker_satnogs_client_image"]').value;
  $('imgnote').className = 'small ' + (v.includes('unstable') ? 'warn' : 'sub');
  $('imgnote').textContent = !v ? 'The station follows SatNOGS\'s normal updates (sudo satnogs-setup > Update).'
    : v.includes('unstable') ? 'Development builds are for testing and can break observations. If the client keeps stopping, choose Stable here again. Applying downloads about 1 GB; on a Pi 3 that can take 10-20 minutes.'
    : 'The station stays on this release until you change it here; SatNOGS setup updates won\'t change it. Applying may download about 1 GB.';
}
function changes() {
  const ch = {}, errs = {};
  S.fields.forEach(f => {
    const i = document.querySelector(`[data-k="${f.key}"]`); if (!i) return;
    $('e_' + f.key) && ($('e_' + f.key).textContent = ''); i.classList.remove('err');
    if (f.kind === 'bool') { if (i.checked !== f.value) ch[f.key] = i.checked; return; }
    const v = i.value.trim();
    if (f.kind === 'token') { if (!v) return; if (!PAT.token.test(v)) errs[f.key] = 'Tokens are 40 letters and digits.'; else ch[f.key] = v; return; }
    if (v === String(f.value)) return;
    if (v && !PAT[f.kind].test(v)) errs[f.key] = 'Use a plain value like the example.';
    ch[f.key] = v;
  });
  return {ch, errs};
}
function markErrs(errs) {
  Object.entries(errs).forEach(([k, m]) => { const i = document.querySelector(`[data-k="${k}"]`); if (i) i.classList.add('err'); if ($('e_' + k)) $('e_' + k).textContent = m; });
}
$('review').addEventListener('click', () => {
  const {ch, errs} = changes();
  if (Object.keys(errs).length) { markErrs(errs); $('emsg').textContent = 'Please fix the marked fields.'; return; }
  const keys = Object.keys(ch);
  if (!keys.length) { $('emsg').textContent = 'Nothing changed yet.'; return; }
  $('emsg').textContent = '';
  $('difflist').innerHTML = keys.map(k => { const f = S.fields.find(x => x.key === k);
    const imgTxt = v => v ? v.replace(IMG, '') : 'Stable (SatNOGS setup default)';
    const from = f.kind === 'image' ? imgTxt(f.value) : f.kind === 'token' ? (f.set ? '(set)' : '(not set)') : f.kind === 'bool' ? (f.value ? 'on' : 'off') : (f.value || '(empty)');
    const to = f.kind === 'image' ? imgTxt(ch[k]) : f.kind === 'token' ? '(new token)' : f.kind === 'bool' ? (ch[k] ? 'on' : 'off') : (ch[k] || '(removed)');
    return `<li><span class="chg">${esc(f.label)}</span>: ${esc(from)} → ${esc(to)}</li>`; }).join('');
  $('diffnote').textContent = keys.includes('docker_satnogs_client_image')
    ? 'Applying first downloads the chosen SatNOGS client (about 1 GB; 10-20 minutes on a Pi 3), then restarts the client with it. This needs a 30-minute gap before the next pass. The old settings are saved, so Undo can put them back.'
    : 'Applying restarts the SatNOGS client for a few seconds. The old settings are saved, so Undo can put them back.';
  $('diff').hidden = false; $('forcebox').hidden = true; $('force').checked = false; $('diff').scrollIntoView({behavior: 'smooth'});
});
$('cancel').addEventListener('click', () => { $('diff').hidden = true; });
$('go').addEventListener('click', () => doApply('/api/settings', {changes: changes().ch, force: $('force').checked}));
$('undo').addEventListener('click', async () => {
  if (!await ask('Put back the settings from before the last change, and apply them?', 'Undo and apply')) return;
  let r = await post('/api/undo', {force: false});
  if (!r.ok && r.j.can_force && await ask(r.j.error + ' Undo anyway? Only do this if no observation is running.')) r = await post('/api/undo', {force: true});
  if (r.status === 401) return openSettings();
  if (!r.ok) { $('emsg').textContent = r.j.error || 'Failed'; return; }
  pollApply();
});
async function doApply(url, body) {
  $('go').disabled = true;
  const r = await post(url, body); $('go').disabled = false;
  if (r.status === 401) return openSettings();
  if (!r.ok) { $('emsg').textContent = r.j.error || 'Failed'; if (r.j.fields) markErrs(r.j.fields); if (r.j.can_force) { $('forcebox').hidden = false; $('diff').hidden = false; } return; }
  $('diff').hidden = true; $('emsg').textContent = '';
  pollApply();
}
function showApply(a) {
  $('applybox').hidden = false;
  $('alog').textContent = (a.lines || []).join('\n'); $('alog').scrollTop = $('alog').scrollHeight;
  $('astatus').innerHTML = a.running ? '<span class="warn">Running… ' + esc(a.what) + '</span>'
    : a.rc === 0 ? '<span class="ok">Applied. ' + esc(a.what) + '. The client restarts in a few seconds.</span>'
    : a.rc != null ? '<span class="bad">Apply failed (code ' + esc(a.rc) + '). Your old settings are saved: use Undo to put them back.</span>' : '';
}
async function pollApply() {
  clearTimeout(applyTimer);
  const r = await fetch('/api/apply', {cache: 'no-store'}); if (!r.ok) return;
  const a = await r.json(); showApply(a);
  if (a.running) applyTimer = setTimeout(pollApply, 2000); else openSettings();
}

// ---------- scheduler ----------
let SS = null, SATS = null, PL = [], PLdirty = false, sTimer = null, afterLogin = null, STN = null;
const hm = t => new Date(t).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
const fmtLocal = t => new Date(t).toLocaleString([], {weekday: 'short', hour: '2-digit', minute: '2-digit'});
const txLabel = t => (t.mode || '?') + ' · ' + t.freq + (t.desc ? ' · ' + t.desc : '') + (t.gr ? ' · GR' : '');
const txShort = t => (t.fv ? '⚠ ' : '') + (t.mode || '?') + ' · ' + t.freq + (t.gr ? ' · GR' : '');
// pass list drop-downs: short label when closed, full labels while open, full one on hover
const txFull = (sel, full) => { [...sel.options].forEach(o => o.textContent = full ? o.dataset.full : o.dataset.short);
  sel.title = (sel.selectedOptions[0] || {}).dataset ? sel.selectedOptions[0].dataset.full : ''; };
const GRN = () => new Set((SS && SS.gr_norads) || []);
const grTx = (txs, fallback) => { const g = txs.filter(t => t.gr && !t.fv).concat(txs.filter(t => t.gr && t.fv)); return g.length ? g[0].uuid : fallback; };
async function openSched() {
  clearTimeout(sTimer);
  const r = await fetch('/api/sched/state', {cache: 'no-store'});
  if (r.status === 401) { afterLogin = 'sched'; showTab('set'); return; }
  SS = await r.json(); $('s_login').hidden = true; $('s_main').hidden = false;
  if (!STN) { STN = {stations: []}; loadStations(); loadOthers(); }
  const w = [];
  if (!SS.have_sgp4) w.push('The scheduler needs python3-sgp4 on this Pi: run sudo apt install python3-sgp4, then re-run the installer.');
  if (!SS.have_net_token) w.push('No Network API token in Settings.');
  if (!SS.have_db_token) w.push('No SatNOGS DB API token: add it in Settings under Artifacts (it is needed for orbit data).');
  $('s_warn').hidden = !w.length; $('s_warn').textContent = w.join(' ');
  $('p_grnote').innerHTML = SS.grsat_on
    ? '<b>GR</b> ticked: passes use the transmitter gr-satellites ' + esc(SS.gr_version) + ' decodes (marked GR), so extra frames go to SatNOGS. Only satellites gr-satellites knows can be ticked.'
    : '<b>GR</b> ticks are greyed out: switch on <b>Decode with gr-satellites</b> in Settings to use them on this station. On other people\'s stations they still pick the gr-satellites frequency.';
  if (!PLdirty) { PL = JSON.parse(JSON.stringify(SS.cfg.priorities || [])); drawPL(); }
  if (document.activeElement !== $('s_minel')) { $('s_auto').checked = !!SS.cfg.auto; $('s_hours').value = String(SS.cfg.hours); $('s_minel').value = SS.cfg.min_el; }
  $('s_autostate').textContent = SS.cfg.auto
    ? (SS.last_auto ? 'Last automatic run ' + new Date(SS.last_auto * 1000).toLocaleTimeString() + '. ' : '') + (SS.next_auto ? 'Next about ' + new Date(SS.next_auto * 1000).toLocaleTimeString() + '.' : 'First run in a minute or two.')
    : 'Automatic scheduling is off.';
  $('s_log').innerHTML = SS.log.length ? SS.log.map(l => '<div>' + esc(new Date(l[0]).toLocaleString()) + ' &middot; ' + esc(l[1]) + '</div>').join('') : 'Nothing yet.';
  $('f_go').disabled = SS.busy;
  $('f_guard').checked = !!SS.guard_find;
  $('f_guardhint').textContent = SS.light_pi ? '(recommended on this Pi: it protects recordings; picked satellites can still be searched)' : '(optional on a Pi 4 or 5; also applies to automatic scheduling; picked satellites can still be searched)';
  $('f_msg').textContent = SS.busy ? SS.what + '…' : (SS.error ? SS.error : (SS.found_at ? 'Found ' + SS.found.length + ' passes at ' + new Date(SS.found_at * 1000).toLocaleTimeString() + '.' : ''));
  $('f_msg').className = SS.error && !SS.busy ? 'bad' : 'sub';
  if (SS.found && !SS.busy) drawFound();
  if (SS.busy) sTimer = setTimeout(openSched, 2000);
}
function drawFound() {
  const F = SS.found, FS = SS.found_station;
  $('f_box').hidden = false;
  $('f_title').textContent = FS ? `Passes for station ${FS.id} · ${FS.name}` + (FS.owner ? ` (${FS.owner})` : '') : 'Passes for this station';
  $('f_note').hidden = !FS;
  if (FS) $('f_note').textContent = F.some(p => p.preselect)
    ? 'Pre-ticked: the best free passes from your priority list (highest priority, then highest elevation, up to 10, never overlapping). Check them before scheduling. The station owner can delete observations on their station.'
    : 'Nothing pre-ticked: none of your priority satellites has a free pass there. Tick passes yourself. The station owner can delete observations on their station.';
  let lastDay = '';
  const dayRow = p => { const d = new Date(p.start).toLocaleDateString([], {weekday: 'long', day: 'numeric', month: 'short'});
    if (d === lastDay) return ''; lastDay = d; return `<tr class="day"><td colspan="8">${esc(d)}</td></tr>`; };
  $('f_rows').innerHTML = F.length ? F.map((p, i) => dayRow(p) + `<tr${p.conflict ? ' class="dim"' : ''}>
    <td><input type="checkbox" data-i="${i}" ${p.conflict ? 'disabled' : ''} ${p.preselect && !p.conflict ? 'checked' : ''}></td>
    <td class="t">${esc(hm(p.start))}&ndash;${esc(hm(p.end))}</td><td><span id="kb_${i}">${kindBadge(p.tx.find(t => t.uuid === p.pick))}</span><b>${esc(p.name)}</b><span class="gr" id="gr_${i}" title="gr-satellites decodes this transmitter on this station: extra frames go to SatNOGS" ${grBadge(p, p.pick) ? '' : 'hidden'}>GR</span><div class="clashnote" id="cl_${i}"></div></td>
    <td class="${p.max_el >= 35 ? 'hi' : ''}">${esc(p.max_el)}°</td><td class="t">${esc(p.mins)} min</td>
    <td><select data-tx="${i}" class="txs">${p.tx.map(t => `<option value="${esc(t.uuid)}" data-full="${esc(txLabel(t))}" data-short="${esc(txShort(t))}" ${t.uuid === p.pick ? 'selected' : ''}>${esc(txShort(t))}</option>`).join('')}</select></td>
    <td>${p.prio ? esc(p.prio) : ''}</td>
    <td>${p.scheduled ? '<span class="ok">scheduled</span> ' : p.conflict ? (!FS && p.clash && p.clash.length ? clashCell(p) : `<span class="sub">${FS ? 'already taken on that station' : 'overlaps a scheduled pass'}</span> `) : ''}<button type="button" class="mini" data-star="${i}" title="Add this satellite to the priority list">+ priority</button></td></tr>`).join('')
    : '<tr><td colspan="8" class="empty">No passes found. Try more hours or a lower elevation.</td></tr>';
  document.querySelectorAll('#f_rows select.txs').forEach(sel => txFull(sel, false));
  // all passes for one satellite: one choice of transmitter sets every row
  const one = F.length > 1 && new Set(F.map(p => p.norad)).size === 1 ? F[0] : null;
  $('f_txall').hidden = !one;
  if (one) {
    const picks = new Set(F.map(p => p.pick));
    $('f_txallsel').innerHTML = (picks.size > 1 ? '<option value="">(mixed)</option>' : '')
      + one.tx.map(t => `<option value="${esc(t.uuid)}" ${picks.size === 1 && picks.has(t.uuid) ? 'selected' : ''}>${esc(txLabel(t))}</option>`).join('');
  }
  markClashes();
}
function grBadge(p, uuid) {   // only on your own station, with gr-satellites switched on
  if (SS.found_station || !SS.grsat_on) return false;
  const t = p.tx.find(x => x.uuid === uuid); return !!(t && t.gr);
}
// same rule as pre-ticking and auto-scheduling: passes need 60 s between them (rotator time)
const near = (a, b) => Date.parse(a.start) < Date.parse(b.end) + 60000 && Date.parse(b.start) < Date.parse(a.end) + 60000;
function markClashes() {
  // red: ticked passes that overlap each other (must untick one); light red: passes you could
  // still tick that would overlap one already ticked, shown as soon as you tick
  const F = SS.found || [], on = [...document.querySelectorAll('#f_rows input[type=checkbox]:checked')].map(c => +c.dataset.i);
  let bad = false;
  F.forEach((p, i) => { const box = document.querySelector(`[data-i="${i}"]`); if (!box) return; const tr = box.closest('tr');
    const others = on.filter(j => j !== i && near(F[j], p)).map(j => F[j].name);
    const ticked = box.checked, hit = others.length > 0 && !box.disabled;
    tr.classList.toggle('clash', hit && ticked); tr.classList.toggle('near', hit && !ticked);
    if (hit && ticked) bad = true;
    $('cl_' + i).textContent = hit ? (ticked ? 'overlaps ' : 'would overlap ') + others.join(', ') : ''; });
  return bad;
}
$('f_txallsel').addEventListener('change', e => {
  const v = e.target.value; if (!v) return;
  (SS.found || []).forEach((p, i) => { p.pick = v; const sel = document.querySelector(`[data-tx="${i}"]`);
    if (sel) { sel.value = v; txFull(sel, false); const g = $('gr_' + i); if (g) g.hidden = !grBadge(p, v); const kb = $('kb_' + i); if (kb) kb.innerHTML = kindBadge(p.tx.find(t => t.uuid === v)); } });
  const m = e.target.querySelector('option[value=""]'); if (m) m.remove();
});
$('f_rows').addEventListener('focusin', e => { if (e.target.classList.contains('txs')) txFull(e.target, true); });
$('f_rows').addEventListener('focusout', e => { if (e.target.classList.contains('txs')) txFull(e.target, false); });
$('f_rows').addEventListener('change', e => { if (e.target.classList.contains('txs')) txFull(e.target, false); if (e.target.dataset.tx !== undefined) { const i = +e.target.dataset.tx; SS.found[i].pick = e.target.value; $('kb_' + i).innerHTML = kindBadge(SS.found[i].tx.find(t => t.uuid === e.target.value)); $('gr_' + i).hidden = !grBadge(SS.found[i], e.target.value);
    const ps = new Set(SS.found.map(p => p.pick)); if ($('f_txall').hidden === false) { if (ps.size === 1) $('f_txallsel').value = e.target.value; else if (!$('f_txallsel').querySelector('option[value=""]')) { $('f_txallsel').insertAdjacentHTML('afterbegin', '<option value="">(mixed)</option>'); $('f_txallsel').value = ''; } else $('f_txallsel').value = ''; } }
  if (e.target.dataset.i !== undefined) { const c = markClashes(); $('f_smsg').className = c ? 'bad' : 'sub'; $('f_smsg').textContent = c ? 'Passes marked in red overlap or are less than a minute apart: untick one of each pair.' : ''; } });
// what's in the way on your own station, with Delete (as the station owner can on the SatNOGS site)
function clashCell(p) {
  return p.clash.map(c => `<span class="clashby"><span class="sub">overlaps <a href="https://network.satnogs.org/observations/${esc(c.id)}/" target="_blank" rel="noopener">#${esc(c.id)}</a> ${esc(c.sat || '')}${c.station ? ' on station ' + esc(c.station) + ' (shares the rotator)' : ''}${c.observer ? ' by ' + esc(c.observer) + (isMe(c.observer) ? ' (you)' : '') : ''}</span>
    <button type="button" class="mini danger" data-del="${esc(c.id)}" title="Delete this observation from your station">Delete</button></span>`).join('') + ' ';
}
async function delObs(id, btn) {
  const c = SS.found.flatMap(p => p.clash || []).find(x => String(x.id) === String(id)) || {id};
  const when = c.start ? new Date(c.start).toLocaleString([], {weekday: 'short', hour: '2-digit', minute: '2-digit'}) : '';
  if (!await ask(`Delete observation #${id}${c.sat ? ' (' + c.sat + ')' : ''}${when ? ' at ' + when : ''}${c.observer ? ', scheduled by ' + c.observer : ''}, from your station?\n\nThis can't be undone. SatNOGS lets station owners do this; it's polite to only remove passes that really get in the way.`, 'Delete')) return;
  btn.disabled = true; $('f_smsg').className = 'sub'; $('f_smsg').textContent = `Deleting #${id}…`;
  const r = await post('/api/sched/delete', {id: +id});
  if (r.status === 401) { afterLogin = 'sched'; return openSettings(); }
  $('f_smsg').className = r.ok ? 'ok' : 'bad'; $('f_smsg').textContent = r.j.msg || r.j.error || (r.ok ? 'Deleted.' : 'Failed.');
  if (!r.ok) { btn.disabled = false; return; }
  SS.found.forEach(p => { if (p.clash) { p.clash = p.clash.filter(x => String(x.id) !== String(id)); if (!p.clash.length && !p.scheduled) { p.conflict = false; delete p.clash; } } });
  drawFound(); load();
}
$('f_rows').addEventListener('click', e => {
  if (e.target.dataset.del !== undefined) return delObs(e.target.dataset.del, e.target);
  const i = e.target.dataset.star; if (i === undefined) return;
  const p = SS.found[+i], tx = document.querySelector(`[data-tx="${i}"]`).value;
  if (!PL.some(x => x.norad === p.norad)) { PL.push({norad: p.norad, name: p.name, prio: 50, tx: (p.tx.find(t => t.uuid === tx) || {}).gr ? tx : grTx(p.tx, tx), txs: p.tx}); PLdirty = true; drawPL(); $('p_msg').textContent = p.name + ' added: click Save list.'; }
});
// ---------- satellite search in Find passes ----------
let FSEL = [], SRES = [], SHL = -1;
function drawTags() {
  $('f_tags').innerHTML = FSEL.map((x, i) => `<span class="tag">${esc(x.name)}<button type="button" data-untag="${i}" title="Remove">&times;</button></span>`).join('');
  // longer windows only make sense (and stay quick) for a few chosen satellites
  const light = FSEL.length > 0 || ['sstv', 'digi'].includes($('f_kind').value);
  [...$('f_hours').options].forEach(o => { if (o.dataset.only !== undefined) { o.disabled = !light; o.hidden = !light; } });
  if (!light && +$('f_hours').value > 24) $('f_hours').value = '24';
  $('f_prio').disabled = FSEL.length > 0;
}
$('f_tags').addEventListener('click', e => { const i = e.target.dataset.untag; if (i === undefined) return; FSEL.splice(+i, 1); drawTags(); $('f_sat').focus(); });
function pickRes(i) { const r = SRES[i]; if (!r || !r.ok) return;
  if (!FSEL.some(x => x.norad === r.norad) && FSEL.length < 10) FSEL.push({norad: r.norad, name: r.name});
  $('f_sat').value = ''; $('f_sres').hidden = true; drawTags(); $('f_sat').focus(); }
let sT = null, sSeq = 0;
$('f_sat').addEventListener('input', () => { clearTimeout(sT); const q = $('f_sat').value.trim();
  if (q.length < 2) { $('f_sres').hidden = true; return; }
  sT = setTimeout(async () => { const seq = ++sSeq;
    try { const r = await fetch('/api/sched/search?q=' + encodeURIComponent(q) + '&station=' + encodeURIComponent($('f_st').value || ''), {cache: 'no-store'});
      const j = await r.json(); if (seq !== sSeq) return;
      SRES = j.sats || []; SHL = SRES.findIndex(x => x.ok);
      $('f_sres').innerHTML = j.error ? `<div class="no">${esc(j.error)}</div>` : SRES.length ? SRES.map((x, i) => `<div data-ri="${i}" class="${x.ok ? '' : 'no'}${i === SHL ? ' hl' : ''}">`
        + `<b>${esc(x.name)}</b> <span class="sub">${esc(x.norad)}${x.aka.length ? ' · ' + esc(x.aka.join(', ')) : ''}</span>`
        + (x.ok ? '' : `<div class="sub small" style="border:0;padding:2px 0 0">Can't be scheduled here: ${esc(x.why)}</div>`) + '</div>').join('') : '<div class="no">No satellite matches that.</div>';
      $('f_sres').hidden = false;
    } catch (e) {} }, 250); });
$('f_sres').addEventListener('mousedown', e => { const el = e.target.closest('[data-ri]'); if (el) { e.preventDefault(); pickRes(+el.dataset.ri); } });
$('f_sat').addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); if (!$('f_sres').hidden) pickRes(SHL); }
  else if (e.key === 'Backspace' && !$('f_sat').value && FSEL.length) { FSEL.pop(); drawTags(); }
  else if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && SRES.length) { e.preventDefault();
    const ok = SRES.map((x, i) => x.ok ? i : -1).filter(i => i >= 0); if (!ok.length) return;
    const k = ok.indexOf(SHL); SHL = ok[(k + (e.key === 'ArrowDown' ? 1 : ok.length - 1)) % ok.length];
    $('f_sres').querySelectorAll('[data-ri]').forEach(d => d.classList.toggle('hl', +d.dataset.ri === SHL)); }
  else if (e.key === 'Escape') $('f_sres').hidden = true; });
$('f_sat').addEventListener('blur', () => setTimeout(() => { $('f_sres').hidden = true; }, 150));
$('f_st').addEventListener('change', () => { $('f_sres').hidden = true; });
drawTags();
// Type: SSTV, APRS/digipeaters, voice, data, CW (from SatNOGS DB modes and descriptions); remembered per browser
const KINDS = {sstv: 'SSTV', digi: 'APRS/DIGI', voice: 'VOICE', data: 'DATA', cw: 'CW'};
const kindBadge = t => t && t.kind ? `<span class="kind k-${esc(t.kind)}" title="Transmitter type">${esc(KINDS[t.kind] || t.kind)}</span>` : '';
try { const k = localStorage.getItem('dash_kind'); if (k !== null) $('f_kind').value = k; } catch (e) {}
$('f_kind').addEventListener('change', () => { try { localStorage.setItem('dash_kind', $('f_kind').value); } catch (e) {} drawTags(); });
$('f_go').addEventListener('click', async () => {
  $('f_msg').className = 'sub'; $('f_msg').textContent = 'Starting…';
  const r = await post('/api/sched/find', {hours: +$('f_hours').value, min_el: +$('f_minel').value || 0, prio_only: !FSEL.length && $('f_prio').checked, station: $('f_st').value, only: FSEL.map(x => x.norad), kind: $('f_kind').value});
  if (r.status === 401) return openSched();
  if (!r.ok) { $('f_msg').className = 'bad'; $('f_msg').textContent = r.j.error || 'Failed'; return; }
  setTimeout(openSched, 800);
});
$('f_sched').addEventListener('click', async () => {
  const picks = [...document.querySelectorAll('#f_rows input[type=checkbox]:checked')].map(c => { const p = SS.found[+c.dataset.i];
    return {norad: p.norad, tx: document.querySelector(`[data-tx="${c.dataset.i}"]`).value, start: p.start, end: p.end}; });
  if (!picks.length) { $('f_smsg').className = 'bad'; $('f_smsg').textContent = 'Tick at least one pass.'; return; }
  if (markClashes()) { $('f_smsg').className = 'bad'; $('f_smsg').textContent = 'Passes marked in red overlap or are less than a minute apart: untick one of each pair.'; return; }
  const FS = SS.found_station;
  if (FS && picks.length > 20) { $('f_smsg').className = 'bad'; $('f_smsg').textContent = 'At most 20 at a time on someone else\'s station: untick some.'; return; }
  if (!await ask('Schedule ' + picks.length + ' observation' + (picks.length > 1 ? 's' : '') + ' on SatNOGS Network for '
    + (FS ? 'station ' + FS.id + ' (' + FS.name + (FS.owner ? ', owner ' + FS.owner : '') + ')' : 'this station') + '?', 'Schedule')) {
    $('f_smsg').className = 'sub'; $('f_smsg').textContent = 'Not scheduled (cancelled).'; return; }
  $('f_sched').disabled = true; $('f_smsg').className = 'sub'; $('f_smsg').textContent = 'Scheduling…';
  const r = await post('/api/sched/schedule', {passes: picks, station: FS ? FS.id : ''}); $('f_sched').disabled = false;
  $('f_smsg').className = r.ok ? 'ok' : 'bad'; $('f_smsg').textContent = r.j.msg || r.j.error || 'Failed';
  if (r.ok) { SS.found.forEach((p, i) => { if (picks.some(x => x.start === p.start && x.norad === p.norad)) { p.conflict = true; p.scheduled = true; p.preselect = false; } }); drawFound(); load(); if (FS) loadOthers(); }
});
$('s_saveauto').addEventListener('click', async () => {
  const r = await post('/api/sched/config', {auto: $('s_auto').checked, hours: +$('s_hours').value, min_el: +$('s_minel').value || 0});
  $('s_automsg').className = r.ok ? 'ok' : 'bad'; $('s_automsg').textContent = r.ok ? 'Saved.' : (r.j.error || 'Failed');
  if (r.ok && $('s_auto').checked && !PL.length) $('s_automsg').textContent = 'Saved. Add satellites to the priority list so it has something to schedule.';
  openSched();
});
function drawPL() {
  $('p_rows').innerHTML = PL.length ? PL.map((p, i) => {
    const txs = p.txs || (SATS && (SATS.find(s => s.norad === p.norad) || {}).tx) || [];
    // GR ticked: show the transmitter that will actually be used (the scheduler picks the GR one)
    if (SS && SS.grsat_on && p.gr !== false && GRN().has(p.norad) && txs.length && !(txs.find(t => t.uuid === p.tx) || {}).gr) p.tx = grTx(txs, p.tx);
    const opts = txs.length ? txs.map(t => `<option value="${esc(t.uuid)}" ${t.uuid === p.tx ? 'selected' : ''}>${esc(txLabel(t))}</option>`).join('')
      : `<option value="${esc(p.tx)}">${p.tx ? 'saved transmitter' : 'first in range'}</option>`;
    const grc = GRN().has(p.norad)
      ? `<input type="checkbox" data-pgr="${i}" ${p.gr !== false ? 'checked' : ''} title="${SS && SS.grsat_on ? 'Use the transmitter gr-satellites decodes' : 'gr-satellites is off on this station (Settings). Still used on other people\'s stations.'}">`
      : '<span class="sub" title="gr-satellites doesn\'t know this satellite">&ndash;</span>';
    return `<tr><td><b>${esc(p.name)}</b> <span class="sub">${esc(p.norad)}</span></td>
      <td><select data-ptx="${i}">${opts}</select></td>
      <td style="${SS && SS.grsat_on ? '' : 'opacity:.5'}">${grc}</td>
      <td><input data-pp="${i}" inputmode="numeric" value="${esc(p.prio)}" style="max-width:90px"></td>
      <td class="t"><button type="button" class="mini" data-pfind="${i}" title="Find passes for just this satellite">Find passes</button> <button type="button" class="mini" data-del="${i}">Remove</button></td></tr>`; }).join('')
    : '<tr><td colspan="5" class="empty">No satellites yet. Use "+ priority" on a found pass, or add one by name.</td></tr>';
}
$('p_rows').addEventListener('click', e => { const i = e.target.dataset.pfind; if (i === undefined) return;
  const p = PL[+i]; FSEL = [{norad: p.norad, name: p.name}]; drawTags(); $('f_sat').scrollIntoView({behavior: 'smooth', block: 'center'}); $('f_go').click(); });
$('p_rows').addEventListener('change', e => {
  PLdirty = true;
  if (e.target.dataset.ptx !== undefined) PL[+e.target.dataset.ptx].tx = e.target.value;
  if (e.target.dataset.pp !== undefined) PL[+e.target.dataset.pp].prio = Math.max(1, Math.min(100, parseInt(e.target.value) || 50));
  if (e.target.dataset.pgr !== undefined) {
    const p = PL[+e.target.dataset.pgr]; p.gr = e.target.checked;
    // ticking GR switches the transmitter to one gr-satellites decodes, so what you see is what gets scheduled
    const txs = p.txs || (SATS && (SATS.find(s => s.norad === p.norad) || {}).tx) || [];
    const cur = txs.find(t => t.uuid === p.tx), good = txs.filter(t => t.gr && !t.fv).concat(txs.filter(t => t.gr && t.fv));
    if (p.gr && good.length && !(cur && cur.gr)) { p.tx = good[0].uuid; drawPL(); }
    $('p_msg').className = 'sub'; $('p_msg').textContent = (p.gr ? 'GR on' : 'GR off') + ' for ' + p.name + ': click Save list.';
  }
});
$('p_rows').addEventListener('click', e => { if (e.target.dataset.del !== undefined) { PL.splice(+e.target.dataset.del, 1); PLdirty = true; drawPL(); $('p_msg').textContent = 'Removed: click Save list.'; } });
$('p_load').addEventListener('click', async () => {
  $('p_msg').className = 'sub'; $('p_msg').textContent = 'Loading satellites your antenna can hear…';
  const r = await fetch('/api/sched/sats', {cache: 'no-store'}); const j = await r.json().catch(() => ({}));
  if (!r.ok) { $('p_msg').className = 'bad'; $('p_msg').textContent = j.error || 'Failed'; return; }
  SATS = j.sats; $('p_sats').innerHTML = SATS.map(s => `<option value="${esc(s.name + ' (' + s.norad + ')')}">`).join('');
  $('p_msg').textContent = SATS.length + ' satellites in range. Type a name above and click Add.'; drawPL();
});
$('p_addbtn').addEventListener('click', () => {
  if (!SATS) { $('p_msg').className = 'bad'; $('p_msg').textContent = 'Click "Load satellite list" first.'; return; }
  const v = $('p_add').value.trim(), m = /\((\d+)\)\s*$/.exec(v);
  const s = SATS.find(x => m ? x.norad === +m[1] : x.name.toLowerCase() === v.toLowerCase());
  if (!s) { $('p_msg').className = 'bad'; $('p_msg').textContent = 'Not found in range: pick a name from the list.'; return; }
  if (!PL.some(x => x.norad === s.norad)) { PL.push({norad: s.norad, name: s.name, prio: 50, tx: grTx(s.tx, s.tx[0].uuid), txs: s.tx}); PLdirty = true; }
  $('p_add').value = ''; $('p_msg').className = 'sub'; $('p_msg').textContent = s.name + ' added: click Save list.'; drawPL();
});
$('p_save').addEventListener('click', async () => {
  const r = await post('/api/sched/config', {priorities: PL.map(p => ({norad: p.norad, name: p.name, prio: p.prio, tx: p.tx, gr: p.gr !== false}))});
  if (r.ok) PLdirty = false;
  $('p_msg').className = r.ok ? 'ok' : 'bad'; $('p_msg').textContent = r.ok ? 'Priority list saved (' + PL.length + ').' : (r.j.error || 'Failed');
});
$('s_gologin').addEventListener('click', () => { afterLogin = 'sched'; showTab('set'); });
// ---------- other people's stations ----------
const stLabel = x => `${x.id} · ${x.name} · ${x.km.toLocaleString()} km · ${x.bands}` + (x.mine ? ' (yours)' : '');
async function loadStations() {
  $('f_stinfo').textContent = 'Loading SatNOGS stations…';
  const r = await fetch('/api/sched/stations', {cache: 'no-store'}); const j = await r.json().catch(() => ({}));
  if (!r.ok) { $('f_stinfo').className = 'bad small'; $('f_stinfo').textContent = 'Other stations: ' + (j.error || 'couldn\'t load the list'); return; }
  STN = j; const keep = $('f_st').value, F = j.stations.filter(x => x.fav), A = j.stations.filter(x => !x.fav);
  $('f_st').innerHTML = '<option value="">This station' + (SS && SS.cfg ? '' : '') + '</option>'
    + (F.length ? '<optgroup label="&#9733; Favourites">' + F.map(x => `<option value="${x.id}">&#9733; ${esc(stLabel(x))}</option>`).join('') + '</optgroup>' : '')
    + `<optgroup label="Other green stations, nearest first (${A.length})">` + A.map(x => `<option value="${x.id}">${esc(stLabel(x))}</option>`).join('') + '</optgroup>';
  [...$('f_st').options].forEach(o => o.disabled = !!o.value && !j.can_others);
  $('f_st').value = j.stations.some(x => String(x.id) === keep) && j.can_others ? keep : '';
  stationInfo();
}
function stationInfo() {
  const id = $('f_st').value, x = STN && STN.stations.find(s => String(s.id) === id);
  $('f_fav').hidden = !x; $('f_stinfo').className = 'sub small';
  const off = STN && STN.favs_offline && STN.favs_offline.length ? ' Not green right now: favourite ' + STN.favs_offline.join(', ') + '.' : '';
  if (STN && STN.stations.length && !STN.can_others) {
    $('f_stinfo').className = 'warn small';
    $('f_stinfo').textContent = 'SatNOGS only lets you schedule on other people\'s stations while one of your own stations is online (green, not testing).' + off;
  } else if (x) {
    $('f_fav').innerHTML = x.fav ? '&#9733;' : '&#9734;'; $('f_fav').title = x.fav ? 'Remove from favourites' : 'Star this station as a favourite';
    $('f_stinfo').textContent = `Owner ${x.owner || '?'}` + (x.qth ? ` · ${x.qth}` : '') + ` · ${x.km.toLocaleString()} km away · antenna ${x.bands} · ${x.future} observations scheduled`
      + (x.target != null ? ` · owner's target use ${x.target}%` : '') + (x.success != null ? ` · success ${x.success}%` : '') + '.' + off;
  } else $('f_stinfo').textContent = STN && STN.stations.length ? 'Pick another station to schedule on it: ' + STN.stations.length + ' green stations.' + off : '';
  $('f_hint').textContent = x ? `Lists satellites station ${x.id}'s antenna can hear. Your best free priority passes are pre-ticked; passes already taken there can't be ticked.`
    : 'Lists satellites with an active transmitter your antenna can hear, using the latest orbit data from SatNOGS DB.';
}
$('f_st').addEventListener('change', stationInfo);
$('f_guard').addEventListener('change', async () => {
  const r = await post('/api/sched/config', {guard_find: $('f_guard').checked});
  $('f_msg').className = r.ok ? 'sub' : 'bad';
  $('f_msg').textContent = r.ok ? ($('f_guard').checked ? 'Finding passes now waits while this station records.' : 'Finding passes no longer waits for this station\'s passes.') : (r.j.error || 'Failed');
});
$('f_fav').addEventListener('click', async () => {
  const id = +$('f_st').value; if (!id || !STN) return;
  const favs = STN.stations.filter(x => x.fav).map(x => x.id).concat(STN.favs_offline || []);
  const next = favs.includes(id) ? favs.filter(f => f !== id) : favs.concat(id);
  const r = await post('/api/sched/config', {favs: next});
  if (r.ok) loadStations(); else { $('f_stinfo').className = 'bad small'; $('f_stinfo').textContent = r.j.error || 'Couldn\'t save the favourite.'; }
});
async function loadOthers() {
  const r = await fetch('/api/sched/others', {cache: 'no-store'}); if (!r.ok) return;
  const O = (await r.json()).obs || []; $('o_box').hidden = !O.length;
  const cls = {good: 'ok', bad: 'bad', failed: 'bad', future: 'sub', unknown: 'warn'};
  $('o_rows').innerHTML = O.map(o => `<tr><td>${esc(fmtLocal(o.start))}</td><td>${esc(o.station)} · ${esc(o.station_name)}</td><td><b>${esc(o.name)}</b></td>
    <td><span class="${cls[o.status] || 'sub'}">${esc(o.status === 'future' ? 'upcoming' : o.status || '')}</span></td>
    <td>${o.id ? `<a href="https://network.satnogs.org/observations/${esc(o.id)}/" target="_blank" rel="noopener">${esc(o.id)}</a>` : ''}</td></tr>`).join('');
}

load(); setInterval(load, 60000); loadUsage(); setInterval(loadUsage, 300000); loadPics(); setInterval(loadPics, 120000); loadDigi(); setInterval(loadDigi, 180000); setInterval(() => data && renderPasses(), 30000);
