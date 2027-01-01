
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
  const w = h.wifi;                                  // Wi-Fi signal (or Wired)
  if (w && w.wired) rows.push(['Network', 'Wired <span class="sub">(' + esc(w.wired) + ')</span>']);
  else if (w) {
    const q = v => v == null ? '' : v >= -60 ? 'ok' : v >= -70 ? 'warn' : 'bad', word = v => v >= -60 ? 'good' : v >= -70 ? 'fair' : 'weak';
    const wl = [];
    if (!w.ok) wl.push('<span class="bad">not connected</span>');
    else if (w.dbm != null) wl.push(`<span class="${q(w.dbm)}" title="Signal at the Pi: better than −60 dBm is good, −60 to −70 fair, below −70 weak">${w.dbm} dBm</span> <span class="sub">(${word(w.dbm)})</span>`);
    if (w.band) wl.push(esc(w.band));
    if (w.weakest != null && w.weakest < (w.dbm == null ? 0 : w.dbm) - 3) wl.push(`weakest today <span class="${q(w.weakest)}">${w.weakest}</span>`);
    if (w.drops != null) wl.push(w.drops ? `<span class="${w.drops > 2 ? 'bad' : 'warn'}">${w.drops} drop${w.drops > 1 ? 's' : ''} in 24 h</span>` + (w.last_drop ? ` <span class="sub">(last ${esc(fmtT(w.last_drop * 1000))})</span>` : '') : 'no drops in 24 h');
    if (w.aos && w.aos.dbm != null) wl.push(`at last AOS <span class="${q(w.aos.dbm)}" title="${esc(w.aos.sat || '')}, ${esc(fmtT(w.aos.t * 1000))}">${w.aos.dbm}</span>`);
    rows.push(['Wi-Fi', wl.join(dot)]);
  }
  if (h.rotor_moves) rows.push(['Rotator', movesText(h.rotor_moves).replace('Rotator today: ', 'today ')]);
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
  if (V.kit) {                                       // the station was updated (by hand or automatically): load the new page
    if (!PAGE_KIT) PAGE_KIT = V.kit;
    else if (V.kit !== PAGE_KIT && !UPD.busy) {
      const sec = $('settings'), busy = !sec.hidden && (sec.querySelector('.changed') || PLdirty || SH_EDIT || (sec.contains(document.activeElement) && /INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName)));
      if (!busy) { location.reload(); return; }
    }
  }
  const upd = V.update && V.update.length;
  const satUpd = (S.behind && S.behind.length) || S.dev_update;
  $('verpill').innerHTML = (upd ? `<span class="net update" data-go="updnote" title="Station Kit version ${esc(V.latest)} is available: click for the update command">Update available</span>`
    : V.kit ? `<span class="net ver" title="SatNOGS Station Kit version${V.latest ? ' (up to date)' : ''}">v${esc(V.kit)}</span>` : '')
    + (satUpd ? ` <span class="net update" data-go="satnote" title="Newer SatNOGS software is available: click for details">${S.dev_update ? 'SatNOGS dev update' : 'SatNOGS update'}</span>` : '')
    + (S.start_error || S.trouble ? ` <span class="net offline" data-go="satnote" title="${S.start_error ? 'The SatNOGS client couldn\'t start' : 'The client isn\'t running properly on the chosen version'}">Client problem</span>` : '')
    + (!satUpd && !S.trouble && S.dev_available ? ` <span class="net ver" data-go="health" title="Development build ${esc(S.dev_available)} is published. For testing only: choose it in Settings > SatNOGS software if you want to try it.">Dev build available</span>` : '');
  $('verpill').insertAdjacentHTML('beforeend', sharePill(data.share));
  $('verpill').querySelectorAll('[data-go]').forEach(el => el.onclick = () => $(el.dataset.go).scrollIntoView({behavior: 'smooth', block: 'center'}));
  $('verpill').querySelectorAll('[data-share]').forEach(el => el.onclick = () => { showTab('set'); setPane('rotor'); setTimeout(() => $('sh_card').scrollIntoView({behavior: 'smooth', block: 'center'}), 600); });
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
['f_live', 'f_passes', 'f_history', 'f_pics', 'f_tlm', 'f_bysat', 'f_digi'].forEach(id => { const d = $(id);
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
const PAT = {int: /^\d{1,6}$/, num: /^-?\d+(\.\d+)?$/, rate: /^\d+(\.\d+)?([eE]\d+)?$/, token: /^[0-9a-fA-F]{40}$/, device: /^[A-Za-z0-9_=,.:\/ -]{1,120}$/, word: /^[A-Za-z0-9_. -]{1,40}$/, rotmodel: /^(ROT_MODEL_[A-Z0-9_]+|\d{1,6})$/, baud: /^(1200|2400|4800|9600|19200|38400|57600|115200)$/, rotstep: /^([2-9]|10)$/, port: /^[A-Za-z0-9_.:\/-]{1,120}$/, opts: /^[A-Za-z0-9_.:\/= -]{1,200}$/, image: /^librespace\/satnogs-client:[A-Za-z0-9][A-Za-z0-9._-]{0,60}$/};
const PRESETS = [['', 'SDR presets…'], ['rtl', 'RTL-SDR', 'driver=rtlsdr', '2.048e6', 'RX', '42'], ['rtl3', 'RTL-SDR on a Pi 3', 'driver=rtlsdr', '1.024e6', 'RX', '42'], ['airspyr2', 'Airspy R2', 'driver=airspy', '2.5e6', '', '43'], ['airspymini', 'Airspy Mini', 'driver=airspy', '3e6', '', '43'], ['lime', 'LimeSDR Mini', 'driver=lime', '2.048e6', 'LNAW', '20'], ['pluto', 'PlutoSDR', 'driver=plutosdr', '2e6', 'A_BALANCED', '50'], ['sdrplay', 'SDRplay', 'driver=sdrplay', '2e6', 'Tuner 1 50 ohm', '34'], ['usrp', 'USRP B200/B210', 'driver=uhd', '2e6', 'RX2', '50']];
let S = null, applyTimer = null;
function setPane(name) {
  document.querySelectorAll('#setnav button').forEach(b => b.classList.toggle('on', b.dataset.pane === name));
  document.querySelectorAll('.setpane').forEach(p => { p.hidden = !p.dataset.pane.split(' ').includes(name); });   // the Review/Apply bar shows on Station and Rotator
  try { localStorage.setItem('set_pane', name); } catch (e) {}
}
document.querySelectorAll('#setnav button').forEach(b => b.addEventListener('click', () => setPane(b.dataset.pane)));
try { setPane(localStorage.getItem('set_pane') || 'station'); } catch (e) { setPane('station'); }
async function openSstvLog() {
  const r = await fetch('/api/sstv', {cache: 'no-store'}).catch(() => null);
  if (!r || !r.ok) { $('sv_log').textContent = ''; return; }
  SV = await r.json(); svLog();
}
function showTab(name) {
  [['dash', 'tab_dash', 'dash'], ['res', 'tab_res', 'res'], ['sched', 'tab_sched', 'sched'], ['set', 'tab_set', 'settings']].forEach(([n, b, sec]) => {
    $(b).classList.toggle('on', n === name); $(sec).hidden = n !== name; });
  $('refresh').hidden = name !== 'dash' && name !== 'res';
  try { if (name === 'dash' || name === 'res') localStorage.setItem('dash_tab', name); } catch (e) {}
  if (name === 'res') { loadTlm(); if ($('f_digi').open) renderDigi(); openSstvLog(); }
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
  openMqtt(); openSstv(); openMeteor(); openRotor(); openWifi(); openDigi(); openTlm(); openCount(); openShare(); openKit(); openWatchdog();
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
  $('svlognote').textContent = L.length ? `last ${L.length}` : ''; $('sv_log').innerHTML = L.length ? '<ul>' + L.map(e => `<li>${esc(new Date(e.at * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}))} · <a href="https://network.satnogs.org/observations/${esc(e.obs)}/" target="_blank" rel="noopener">#${esc(e.obs)}</a> ${esc(svName(e.norad))}: ${esc(e.note || '')}${(e.pictures || []).length ? ' (' + esc(e.pictures.map(p => p.mode).join(', ')) + ')' : ''}</li>`).join('') + '</ul>'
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
// ---------- Wi-Fi: scan and choose (2026.48) ----------
let WF = null, WF_PICK = null, wfTimer = null;
function wfBars(sig) { return sig >= 70 ? '▂▄▆█' : sig >= 50 ? '▂▄▆<span class="sub">█</span>' : sig >= 30 ? '▂▄<span class="sub">▆█</span>' : '▂<span class="sub">▄▆█</span>'; }
function wfJob(j) {
  if (!j) return '';
  const cls = {ok: 'ok', rolledback: 'warn', failed: 'bad'}[j.state] || 'sub';
  return `<span class="${cls}">${esc(j.ssid ? j.ssid + ': ' : '')}${esc(j.msg || j.state)}</span>`;
}
async function openWifi() {
  const r = await fetch('/api/wifi', {cache: 'no-store'}).catch(() => null);
  if (!r || !r.ok) return;
  const d = await r.json();
  $('wf_card').hidden = !d.nm && !(d.now && d.now.iface);
  const w = d.now;
  $('wf_now').innerHTML = (w && w.wired ? 'Connected by cable (' + esc(w.wired) + ').' : w && w.ok ? `On Wi-Fi${w.band ? ', ' + esc(w.band) : ''}${w.dbm != null ? ', ' + w.dbm + ' dBm' : ''}.` : 'Not connected to Wi-Fi.')
    + (d.job && Date.now() / 1000 - d.job.at < 3600 ? ' ' + wfJob(d.job) : '')
    + (d.nm ? '' : ' <span class="sub">This Pi doesn\'t use NetworkManager, so Wi-Fi can\'t be changed here.</span>');
  $('wf_scan').hidden = !d.nm;
  clearTimeout(wfTimer);
  if (d.job && ['trying', 'rollback'].includes(d.job.state)) wfTimer = setTimeout(openWifi, 4000);
}
$('wf_scan').addEventListener('click', async () => {
  $('wf_msg').className = 'small sub'; $('wf_msg').textContent = 'Scanning (about 10 seconds)…';
  const r = await fetch('/api/wifi?scan=1', {cache: 'no-store'});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  WF = await r.json();
  if (WF.error) { $('wf_msg').className = 'small bad'; $('wf_msg').textContent = WF.error; return; }
  $('wf_msg').textContent = WF.networks.length ? '' : 'No networks heard.';
  $('wf_list').innerHTML = WF.networks.map((n, i) => `<button type="button" data-wf="${i}" class="${n.in_use ? 'on' : ''}"><span><b>${esc(n.ssid)}</b> <span class="sub small">${esc(n.bands.join(' + '))}${n.security === 'open' ? ' · open' : ''}${n.in_use ? ' · in use' + (WF.band_pin ? ' (' + (WF.band_pin === 'bg' ? '2.4 GHz only' : '5 GHz only') + ')' : '') : n.saved ? ' · saved' : ''}${n.enterprise ? ' · enterprise' : ''}</span></span><span class="sig" title="${n.signal}%">${wfBars(n.signal)} ${n.signal}%</span></button>`).join('');
});
$('wf_list').addEventListener('click', e => {
  const b = e.target.closest('[data-wf]'); if (!b) return;
  const n = WF.networks[+b.dataset.wf]; WF_PICK = n;
  $('wf_pick').hidden = false; $('wf_ssid').textContent = n.ssid;
  $('wf_info').textContent = `${n.signal}% · ${n.bands.join(' + ')} · ${n.security}` + (n.in_use ? ' · in use now: change its band here' : n.saved ? ' · saved: no password needed' : '');
  $('wf_pwbox').hidden = n.security === 'open' || n.saved || n.in_use; $('wf_pw').value = '';
  $('wf_band').value = n.in_use ? (WF.band_pin || '') : '';
  $('wf_go').textContent = n.in_use ? 'Save band' : 'Connect';
});
$('wf_cancel').addEventListener('click', () => { $('wf_pick').hidden = true; WF_PICK = null; });
$('wf_go').addEventListener('click', async () => {
  const n = WF_PICK; if (!n) return;
  if (!(await ask(n.in_use ? `Reconnect ${n.ssid} with the band set to "${$('wf_band').selectedOptions[0].text}"? The dashboard drops off for a few seconds.` : `Switch this Pi to ${n.ssid}? If it gets a different address, open the dashboard there. If it can't get online, it goes back to the current network within about 2 minutes.`, n.in_use ? 'Save band' : 'Connect'))) return;
  $('wf_msg').className = 'small sub'; $('wf_msg').textContent = 'Starting…';
  const r = await post('/api/wifi', {ssid: n.ssid, security: n.security, band: $('wf_band').value, password: $('wf_pw').value || null});
  $('wf_pw').value = '';
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('wf_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('wf_msg').textContent = r.j.msg || r.j.error || '';
  if (r.ok) { $('wf_pick').hidden = true; setTimeout(openWifi, 3000); }
});
// ---------- Meteor weather pictures ----------
let MT = null, mtTimer = null;
async function openMeteor() {
  const r = await fetch('/api/meteor', {cache: 'no-store'}); if (!r.ok) return;
  MT = await r.json();
  const why = !MT.grader ? 'Needs the station-side grader, which records and decodes the passes. Install it with the install.sh line shown under Grade publishing.' : '';
  $('mt_none').hidden = !why; $('mt_none').textContent = why; $('mt_form').hidden = !MT.grader;
  if (!mtTimer) { $('mt_on').checked = MT.on; $('mt_up').checked = MT.upload; }
  const missing = MT.sats.filter(n => !MT.in_prio.includes(n));
  $('mt_prio_l').hidden = !missing.length; if (!missing.length) $('mt_prio').checked = false;
  const I = MT.install || {}, st = [];
  if (I.state === 'busy') st.push(['sub', I.msg || 'Installing SatDump…']);
  else if (I.state === 'failed') st.push(['bad', 'SatDump install failed: ' + I.msg]);
  if (MT.satdump) st.push(['ok', 'SatDump ' + MT.satdump + ' installed']);
  else if (MT.on && I.state !== 'busy') st.push(['warn', 'SatDump isn\'t installed yet: Save again to retry.']);
  if (MT.on) {
    if (MT.applying) st.push(['sub', 'Applying the settings…']);
    else if (MT.hooks === 'ours' && MT.hooks_live) st.push(['ok', 'Recorder hooked into the SatNOGS client']);
    else if (MT.hooks === 'ours') st.push(['warn', 'The SatNOGS client hasn\'t picked up the before-pass script yet (check Settings > Apply output).']);
    if (!MT.recorder) st.push(['warn', 'The recorder (kit_meteor.py) appears when the grader restarts: run Update now if it doesn\'t.']);
  }
  $('mt_state').innerHTML = st.map(([c, t]) => `<span class="${c}">${esc(t)}</span>`).join(' · ');
  const L = MT.log || [];
  $('mt_log').innerHTML = L.length ? 'Recent passes:<ul>' + L.map(e => `<li>${esc(new Date(e.at * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}))} · <a href="https://network.satnogs.org/observations/${esc(e.obs)}/" target="_blank" rel="noopener">#${esc(e.obs)}</a> ${esc((MT.names || {})[e.norad] || e.norad || '')}: ${esc(e.note || '')}${(e.pictures || []).length ? ' — ' + esc(e.pictures.map(p => p.what).join(', ')) : ''}</li>`).join('') + '</ul>'
    : (MT.on ? 'No Meteor passes recorded yet.' : '');
  clearTimeout(mtTimer); mtTimer = null;
  if (I.state === 'busy' || MT.applying || (MT.on && MT.hooks === 'ours' && !MT.hooks_live)) mtTimer = setTimeout(openMeteor, 5000);
}
$('mt_save').addEventListener('click', async () => {
  $('mt_msg').className = 'small sub'; $('mt_msg').textContent = 'Saving…';
  const r = await post('/api/meteor', {on: $('mt_on').checked, upload: $('mt_up').checked, add_prio: $('mt_prio').checked});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('mt_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('mt_msg').textContent = r.j.msg || r.j.error || '';
  if (r.ok) { clearTimeout(mtTimer); mtTimer = null; openMeteor(); }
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
// ---------- telemetry from space ----------
let TL = null;
async function loadTlm() {
  const r = await fetch('/api/telemetry', {cache: 'no-store'}); if (!r.ok) return;
  TL = await r.json(); renderTlm();
}
function tlmSpark(h) {
  if (!h || h.length < 3) return '';
  const v = h.map(x => x[1]), W = 220, H = 38, t0 = h[0][0], t1 = h[h.length - 1][0] || t0 + 1;
  // never stretch a tiny wobble to the full height: the line covers at least ~2% of the value (or 1 unit near zero)
  let lo = Math.min(...v), hi = Math.max(...v);
  const span = Math.max(hi - lo, Math.abs((hi + lo) / 2) * 0.04, 1), mid = (hi + lo) / 2;
  lo = Math.min(lo, mid - span / 2); hi = Math.max(hi, mid + span / 2);
  const pts = h.map(([t, y]) => `${((t - t0) / (t1 - t0 || 1) * W).toFixed(1)},${(H - 3 - (hi === lo ? .5 : (y - lo) / (hi - lo)) * (H - 6)).toFixed(1)}`).join(' ');
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" width="${W}" height="${H}"><polyline points="${pts}" fill="none" stroke="var(--acc)" stroke-width="1.6"/></svg>`;
}
// a field called time / epoch holding a Unix time is shown as a date as well (the satellite's own clock)
function tlmVal(k, v) {
  if (typeof v === 'number' && /(^|_)(time|epoch|timestamp|unix)(_|$)/i.test(k)) {
    const ms = v > 1e12 && v < 3e12 ? v : v > 1e9 && v < 3e9 ? v * 1000 : null;
    if (ms) return v + '  (' + new Date(ms).toLocaleString([], {year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}) + ')';
  }
  return String(v);
}
function renderTlm() {
  const box = $('tlm'), d = TL;
  $('f_tlm').hidden = !d || (!d.on && !d.sats.length);
  if (!d || $('f_tlm').hidden) return;
  const nh = d.sats.filter(s => s.hidden).length, shown = d.sats.filter(s => !s.hidden);
  $('tlmnote').textContent = (shown.length ? `${shown.length} satellite${shown.length > 1 ? 's' : ''}` : '') + (nh ? ` · ${nh} hidden (Settings → Decoders)` : '') + (d.at ? ' · checked ' + new Date(d.at * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}) : '');
  if (!d.installed) { box.className = 'empty'; box.textContent = d.inst && d.inst.state === 'failed' ? 'The SatNOGS decoders couldn\'t be installed: ' + d.inst.msg : 'Installing the SatNOGS decoders… values appear within about 10 minutes.'; return; }
  if (!d.sats.length) { box.className = 'empty'; box.textContent = 'Nothing decoded yet. Values appear after passes of satellites SatNOGS has a decoder for (' + d.decoders + ' of them), for example FrontierSat, CANVAS, KNACKSAT-2 or SPRITE.'; return; }
  box.className = '';
  if (!shown.length) { box.className = 'empty'; box.textContent = 'All satellites are hidden: choose which to show under Settings → Decoders → Telemetry from space.'; return; }
  box.innerHTML = shown.map(s => {
    const when = s.t ? new Date(s.t * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}) : '';
    const tiles = s.hl.map(([label, key, val, unit]) => `<div class="tile" title="${esc(key)}"><div class="sub small">${esc(label)}</div><div class="tv${typeof val === 'string' ? ' txt' : ''}">${esc(String(val))}${unit ? ' <span class="sub">' + esc(unit) + '</span>' : ''}</div>${!unit && typeof val === 'number' ? '<div class="sub small" title="The decoder gives this number without a unit">raw value</div>' : ''}</div>`).join('');
    // the line shows something that changes with sunlight and use: battery first, never uptime or mode
    const sk = s.hl.find(h => !/^(Uptime|Mode)$/.test(h[0]) && s.hist[h[1]] && s.hist[h[1]].length >= 3 && typeof h[2] === 'number');
    const hv = sk ? s.hist[sk[1]].map(x => x[1]) : [];
    const spark = sk ? `<div class="sparkbox"><span class="sub small">${esc(sk[0])} over ${s.hist[sk[1]].length} packets</span>${tlmSpark(s.hist[sk[1]])}<span class="sub small">${esc(String(Math.min(...hv)))} – ${esc(String(Math.max(...hv)))}${sk[3] ? ' ' + esc(sk[3]) : ''}</span></div>` : '';
    const all = Object.entries(s.fields);
    return `<div class="tlmsat"><div class="tlmhead"><b>${esc(s.name || s.norad)}</b> <span class="sub small">last heard ${esc(when)} · ${s.frames} packet${s.frames === 1 ? '' : 's'} decoded · pass <a href="https://network.satnogs.org/observations/${esc(s.obs)}/" target="_blank" rel="noopener">#${esc(s.obs)}</a>${s.sat_id ? ` · <a href="https://db.satnogs.org/satellite/${esc(s.sat_id)}" target="_blank" rel="noopener">SatNOGS DB &#8599;</a>` : ''}${s.dash ? ` · <a href="${esc(s.dash)}" target="_blank" rel="noopener" title="SatNOGS's telemetry dashboard for this satellite: every station's packets, charted">charts &#8599;</a>` : ''}</span></div>
      <div class="tiles">${tiles || '<span class="sub small">No headline values recognised; see all values below.</span>'}</div>${spark}
      <details class="small"><summary>All ${all.length} values</summary><table class="kv">${all.map(([k, v]) => { const c = (s.shown || {})[k];
        return c ? `<tr><td class="sub">${c[0] ? esc(c[0]) + ' <span class="small">(' + esc(k) + ')</span>' : esc(k)}</td><td title="raw ${esc(String(v))}">${c[1] === 'out of range' ? '<span class="warn">out of range</span> <span class="sub">(raw ' + esc(String(v)) + ')</span>' : esc(String(c[1])) + (c[2] ? ' ' + esc(c[2]) : '')}</td></tr>`
                 : `<tr><td class="sub">${esc(k)}</td><td>${esc(tlmVal(k, v))}</td></tr>`; }).join('')}</table></details></div>`;
  }).join('');
}
async function openTlm() {
  const r = await fetch('/api/telemetry', {cache: 'no-store'}); if (!r.ok) return;
  const d = await r.json(); TL = d;
  $('tl_on').checked = d.on;
  $('tl_pick').hidden = !d.sats.length;
  if (!$('tl_list').contains(document.activeElement))
    $('tl_list').innerHTML = d.sats.slice().sort((a, b) => (a.name || '').localeCompare(b.name || '')).map(s =>
      `<label class="chk"><input type="checkbox" data-tn="${s.norad}" ${s.hidden ? '' : 'checked'}> ${esc(s.name || s.norad)} <span class="sub small">${s.frames} packets</span></label>`).join('');
  $('tl_state').textContent = d.installed ? `SatNOGS decoders ${d.ver || ''} installed: ${d.decoders} satellites have one.` + (d.err ? ' Last problem: ' + d.err : '')
    : d.inst && d.inst.state === 'busy' ? d.inst.msg : d.inst && d.inst.state === 'failed' ? 'Install failed: ' + d.inst.msg : 'Not installed yet: switching this on installs them.';
  const rf = d.refetch;
  $('tl_rf').textContent = rf ? rf.msg : ''; $('tl_rf').className = 'small ' + (rf && rf.state === 'failed' ? 'bad' : rf && rf.state === 'ok' ? 'ok' : 'sub');
  $('tl_refetch').disabled = !d.on || !d.installed || (rf && rf.state === 'busy');
  clearTimeout(openTlm.t);
  if (((d.on && !d.installed) || (rf && rf.state === 'busy')) && !$('settings').hidden) openTlm.t = setTimeout(openTlm, 3000);   // follow progress
}
$('tl_refetch').addEventListener('click', async () => {
  $('tl_msg').className = 'small sub'; $('tl_msg').textContent = '';
  const r = await post('/api/telemetry/refetch', {});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  if (!r.ok) { $('tl_msg').className = 'small bad'; $('tl_msg').textContent = r.j.error || ''; }
  setTimeout(openTlm, 800);
});
$('tl_save').addEventListener('click', async () => {
  $('tl_msg').className = 'small sub'; $('tl_msg').textContent = 'Saving…';
  const r = await post('/api/telemetry/config', {on: $('tl_on').checked, hidden: [...document.querySelectorAll('#tl_list input[data-tn]')].filter(x => !x.checked).map(x => +x.dataset.tn)});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('tl_msg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('tl_msg').textContent = r.j.msg || r.j.error || '';
  if (r.ok) setTimeout(openTlm, 1500);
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
let SH_EDIT = false;
function shDraw() {
  const m = $('sh_mode').value;
  $('sh_host').hidden = m !== 'host'; $('sh_client').hidden = m !== 'client'; $('sh_linkbox').hidden = m === 'off';
  if (!SH) return;
  const on = SH.mode && SH.mode !== 'off';
  $('sh_form').hidden = on && !SH_EDIT;
  if (!on) { $('sh_status').innerHTML = ''; $('sh_logbox').hidden = true; return; }
  const c = SH.conf || {}, ln = c.linked ? 'station ' + c.linked : 'the other station';
  const who = SH.holder ? (SH.holder_here ? 'this station' : SH.holder) : '';
  const st = [SH.mode === 'host' ? `<b>Sharing</b> this station's rotator with ${esc(ln)} (${esc(SH.address || '')})`
                                 : `<b>Using</b> the rotator of ${esc(ln)} (${esc(c.address || '')})`];
  st.push(SH.holder ? `In use by <b>${esc(who === 'this station' ? 'this station' : ln)}</b> since ${esc(hm(SH.since * 1000))}` : 'Free');
  if (SH.err) st.push(`<span class="bad">${esc(SH.err)}</span>`);
  if ((SH.pending || []).length) st.push('<span class="warn">settings apply after the pass</span>');
  $('sh_status').innerHTML = st.join(' · ') + (SH_EDIT ? '' : ' <button type="button" class="mini" id="sh_edit">Change</button>');
  if ($('sh_edit')) $('sh_edit').onclick = () => { SH_EDIT = true; shDraw(); };
  $('sh_flipbox').hidden = SH.mode !== 'host';
  if (SH.mode === 'host' && !SH_FLIPEDIT) { $('sh_flip').checked = !!SH.flip; $('sh_stop').value = SH.stop || 'N'; }
  const mv = SH.moves;
  $('sh_moves').hidden = !mv;
  if (mv) $('sh_moves').innerHTML = movesText(mv);
  $('sh_logbox').hidden = !(SH.log || []).length;
  $('sh_log').innerHTML = (SH.log || []).slice(0, 10).map(([t, msg]) => `<li>${esc(fmtT(t * 1000))} · ${esc(msg)}</li>`).join('');
}
let SH_FLIPEDIT = false;
function movesText(mv) {
  const t = mv.today || {}, a = mv.avg7, m = x => Math.round((x || 0) / 6) / 10;
  let s = `Rotator today: <b>${t.starts || 0}</b> moves, about ${m(t.secs)} min moving`
    + (t.swings ? `, <span class="warn">${t.swings} long swing${t.swings > 1 ? 's' : ''}</span>` : '');
  if (a) s += ` <span class="sub">· ${mv.days}-day average ${Math.round(a.starts)} moves, ${m(a.secs)} min${a.swings ? ', ' + a.swings + ' swings' : ''}</span>`;
  return s;
}
async function saveFlip() {
  SH_FLIPEDIT = true;
  $('sh_fmsg').className = 'small sub'; $('sh_fmsg').textContent = 'Saving…';
  const r = await post('/api/rotorshare/flip', {flip: $('sh_flip').checked, stop: $('sh_stop').value});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('sh_fmsg').className = 'small ' + (r.ok ? 'ok' : 'bad'); $('sh_fmsg').textContent = r.j.msg || r.j.error || '';
  SH_FLIPEDIT = false;
}
$('sh_flip').addEventListener('change', saveFlip);
$('sh_stop').addEventListener('change', saveFlip);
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
let PAGE_KIT = null;                                 // the version this page came from
function updShow(d) {
  const st = d.state;
  UPD.busy = st === 'running' || st === 'restarting';
  let gone = null; try { gone = localStorage.getItem('upd_hide'); } catch (e) {}
  $('updrun').hidden = !(UPD.busy || ((st === 'done' || st === 'failed') && d.finished && Date.now() / 1000 - d.finished < 600 && gone !== String(d.finished)));
  $('updx').hidden = UPD.busy;
  $('updx').onclick = () => { try { localStorage.setItem('upd_hide', String(d.finished)); } catch (e) {} $('updrun').hidden = true; };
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
  $('rt_wait').checked = !!j.wait;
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
$('rt_wait').addEventListener('change', async () => {
  const r = await post('/api/rotor', {cmd: 'wait', on: $('rt_wait').checked});
  if (r.status === 401) { afterLogin = 'set'; return openSettings(); }
  $('rt_pnote').className = 'small ' + (r.ok ? 'ok' : 'bad');
  $('rt_pnote').textContent = r.ok ? (r.j.wait ? 'Waits at the start of the next pass.' : 'Doesn\'t wait at the next pass.') : (r.j.error || 'Failed');
});
document.querySelector('.rtquick').addEventListener('click', e => { const q = e.target.dataset.q; if (!q) return; const [a, b] = q.split(','); $('rt_taz').value = a; $('rt_tel').value = b; });
function drawFields() {
  const groups = {};
  S.fields.forEach(f => (groups[f.group] = groups[f.group] || []).push(f));
  const card = ([g, fs]) => `<div class="card"><h2>${esc(g === 'Rotator' ? 'Rotator settings' : g)}</h2>`
    + (g === 'Radio' ? `<label>Fill in from a preset<select id="preset">${PRESETS.map(p => `<option value="${p[0]}">${esc(p[1])}</option>`).join('')}</select></label>` : '')
    + fs.map(f => f.kind === 'image' ? imageField(f) : f.kind === 'bool'
      ? `<label class="chk"><input type="checkbox" data-k="${f.key}" ${f.value ? 'checked' : ''}> ${esc(f.label)}</label>${f.help ? '<small class="sub">' + esc(f.help) + '</small>' : ''}`
      : `<label for="f_${f.key}">${esc(f.label)}<small>${esc(f.help)}</small></label>`
        + (f.kind === 'token'
          ? `<input id="f_${f.key}" data-k="${f.key}" type="password" autocomplete="off" placeholder="${f.set ? 'Set. Leave blank to keep it' : 'Not set'}">`
          : f.kind === 'baud'
          ? `<select id="f_${f.key}" data-k="${f.key}">${BAUDS.map(b => `<option value="${b}" ${String(f.value) === b ? 'selected' : ''}>${b || 'Not set (the client uses 19200)'}</option>`).join('')}</select>`
          : f.kind === 'rotstep'
          ? `<select id="f_${f.key}" data-k="${f.key}"><option value="" ${f.value ? '' : 'selected'}>Not set (4°)</option>${[2, 3, 4, 5, 6, 7, 8, 9, 10].map(n => `<option value="${n}" ${String(f.value) === String(n) ? 'selected' : ''}>${n}°</option>`).join('')}</select>`
          : f.kind === 'rotmodel'
          ? `<input id="f_${f.key}" data-k="${f.key}" value="${esc(f.value)}" spellcheck="false" list="rotmodels" placeholder="Type to find: 232, spid, easycomm…"><datalist id="rotmodels"></datalist>`
          : `<input id="f_${f.key}" data-k="${f.key}" value="${esc(f.value)}" spellcheck="false">`) + `<div class="ferr" id="e_${f.key}"></div>`).join('') + '</div>';
  $('groups').innerHTML = Object.entries(groups).filter(([g]) => g !== 'Rotator').map(card).join('');
  $('rotgroup').innerHTML = groups.Rotator ? card(['Rotator', groups.Rotator]) : '';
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
  $('f_grhint').textContent = SS.grsat_on ? '(marked GR; their passes use the GR transmitter)' : '(marked GR; gr-satellites is off on this station in Settings, so this only helps on other stations)';
  $('p_grnote').innerHTML = SS.grsat_on
    ? '<b>GR</b> ticked: passes use the transmitter gr-satellites ' + esc(SS.gr_version) + ' decodes (marked GR), so extra frames go to SatNOGS. Only satellites gr-satellites knows can be ticked.'
    : '<b>GR</b> ticks are greyed out: switch on <b>Decode with gr-satellites</b> in Settings to use them on this station. On other people\'s stations they still pick the gr-satellites frequency.';
  if (!PLdirty) { PL = JSON.parse(JSON.stringify(SS.cfg.priorities || [])); drawPL(); }
  if (document.activeElement !== $('s_minel')) { $('s_auto').checked = !!SS.cfg.auto; $('s_rare').checked = SS.cfg.skip_rare !== false; $('s_hours').value = String(SS.cfg.hours); $('s_minel').value = SS.cfg.min_el; }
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
    <td class="t">${esc(hm(p.start))}&ndash;${esc(hm(p.end))}</td><td><span id="kb_${i}">${kindBadge(p.tx.find(t => t.uuid === p.pick))}</span><b>${esc(p.name)}</b>${hereRec(p)}<span class="gr" id="gr_${i}" title="gr-satellites decodes this transmitter on this station: extra frames go to SatNOGS" ${grBadge(p, p.pick) ? '' : 'hidden'}>GR</span><div class="clashnote" id="cl_${i}"></div></td>
    <td class="${p.max_el >= 35 ? 'hi' : ''}">${esc(p.max_el)}°</td><td class="t">${esc(p.mins)} min</td>
    <td><select data-tx="${i}" class="txs">${p.tx.map(t => `<option value="${esc(t.uuid)}" data-full="${esc(txLabel(t))}" data-short="${esc(txShort(t))}" ${t.uuid === p.pick ? 'selected' : ''}>${esc(txShort(t))}</option>`).join('')}</select><div class="txh" id="th_${i}">${txHealth(p.tx.find(t => t.uuid === p.pick), p)}</div></td>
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
    if (sel) { sel.value = v; txFull(sel, false); const g = $('gr_' + i); if (g) g.hidden = !grBadge(p, v); const kb = $('kb_' + i); if (kb) kb.innerHTML = kindBadge(p.tx.find(t => t.uuid === v)); const th = $('th_' + i); if (th) th.innerHTML = txHealth(p.tx.find(t => t.uuid === v), p); } });
  const m = e.target.querySelector('option[value=""]'); if (m) m.remove();
});
$('f_rows').addEventListener('focusin', e => { if (e.target.classList.contains('txs')) txFull(e.target, true); });
$('f_rows').addEventListener('focusout', e => { if (e.target.classList.contains('txs')) txFull(e.target, false); });
$('f_rows').addEventListener('change', e => { if (e.target.classList.contains('txs')) txFull(e.target, false); if (e.target.dataset.tx !== undefined) { const i = +e.target.dataset.tx; SS.found[i].pick = e.target.value; $('kb_' + i).innerHTML = kindBadge(SS.found[i].tx.find(t => t.uuid === e.target.value)); $('th_' + i).innerHTML = txHealth(SS.found[i].tx.find(t => t.uuid === e.target.value), SS.found[i]); $('gr_' + i).hidden = !grBadge(SS.found[i], e.target.value);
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
// how often a transmitter is heard: SatNOGS's Good / not graded / Bad counts, plus this station's own record
function txHealth(t, p) {
  if (!t) return '';
  const out = [];
  if (t.refused) out.push('<span class="bad small" title="SatNOGS refused permission for this transmitter on this station before (remembered for 30 days)">refused here before</span>');
  const n = t.net;
  if (n && n[3]) {
    const tot = n[0] + n[1] + n[2] || 1, g = 100 * n[0] / tot, u = 100 * n[2] / tot, b = 100 - g - u;
    const pct = n[0] + n[1] ? Math.round(100 * n[0] / (n[0] + n[1])) + '% of graded passes had a signal' : 'none graded yet';
    out.push(`<span class="txbar" title="Across SatNOGS: ${n[0]} Good · ${n[2]} not graded · ${n[1]} Bad of ${n[3]} observations (${pct})"><i class="g" style="width:${g.toFixed(1)}%"></i><i class="u" style="width:${u.toFixed(1)}%"></i><i class="b" style="width:${b.toFixed(1)}%"></i></span>`);
  }
  if (t.new) out.push('<span class="sub small" title="Fewer than 20 observations on SatNOGS so far">new</span>');
  else if (t.rare) out.push('<span class="warn small" title="Heard on under 10% of graded passes">rarely heard</span>');
  return out.join(' ');
}
function hereRec(p) {
  return p.here ? ` <span class="sub small" title="This station's graded passes of this satellite: with a signal / graded">here ${p.here[0]}/${p.here[1]}</span>` : '';
}
const kindBadge = t => t && t.kind ? `<span class="kind k-${esc(t.kind)}" title="Transmitter type">${esc(KINDS[t.kind] || t.kind)}</span>` : '';
try { const k = localStorage.getItem('dash_kind'); if (k !== null) $('f_kind').value = k; } catch (e) {}
$('f_kind').addEventListener('change', () => { try { localStorage.setItem('dash_kind', $('f_kind').value); } catch (e) {} drawTags(); });
$('f_go').addEventListener('click', async () => {
  $('f_msg').className = 'sub'; $('f_msg').textContent = 'Starting…';
  const r = await post('/api/sched/find', {hours: +$('f_hours').value, min_el: +$('f_minel').value || 0, prio_only: !FSEL.length && $('f_prio').checked, station: $('f_st').value, only: FSEL.map(x => x.norad), kind: $('f_kind').value, skip_rare: $('f_rare').checked, gr_only: $('f_gr').checked});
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
  const r = await post('/api/sched/config', {auto: $('s_auto').checked, hours: +$('s_hours').value, min_el: +$('s_minel').value || 0, skip_rare: $('s_rare').checked});
  $('s_automsg').className = r.ok ? 'ok' : 'bad'; $('s_automsg').textContent = r.ok ? 'Saved.' : (r.j.error || 'Failed');
  if (r.ok && $('s_auto').checked && !PL.length) $('s_automsg').textContent = 'Saved. Add satellites to the priority list so it has something to schedule.';
  openSched();
});
function drawPL() {
  $('p_rows').innerHTML = PL.length ? PL.map((p, i) => {
    const txs = p.txs || (SATS && (SATS.find(s => s.norad === p.norad) || {}).tx) || [];
    // GR ticked: show the transmitter that will actually be used (the scheduler picks the GR one)
    if (SS && SS.grsat_on && p.gr !== false && GRN().has(p.norad) && txs.length && !(txs.find(t => t.uuid === p.tx) || {}).gr) p.tx = grTx(txs, p.tx);
    const meteor = SS && (SS.meteor_sats || []).includes(p.norad);
    const opts = meteor ? '<option value="">automatic: LRPT IQ recording (Meteor pictures)</option>' : txs.length ? txs.map(t => `<option value="${esc(t.uuid)}" ${t.uuid === p.tx ? 'selected' : ''}>${esc(txLabel(t))}</option>`).join('')
      : `<option value="${esc(p.tx)}">${p.tx ? 'saved transmitter' : 'first in range'}</option>`;
    const grc = GRN().has(p.norad)
      ? `<input type="checkbox" data-pgr="${i}" ${p.gr !== false ? 'checked' : ''} title="${SS && SS.grsat_on ? 'Use the transmitter gr-satellites decodes' : 'gr-satellites is off on this station (Settings). Still used on other people\'s stations.'}">`
      : '<span class="sub" title="gr-satellites doesn\'t know this satellite">&ndash;</span>';
    return `<tr><td><b>${esc(p.name)}</b> <span class="sub">${esc(p.norad)}</span></td>
      <td><select data-ptx="${i}" ${meteor ? 'disabled title="Meteor pictures (Settings > Decoders) always uses the LRPT IQ recording transmitter"' : ''}>${opts}</select></td>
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

load(); setInterval(load, 60000); loadUsage(); setInterval(loadUsage, 300000); loadPics(); setInterval(loadPics, 120000); loadDigi(); setInterval(loadDigi, 180000); loadTlm(); setInterval(loadTlm, 120000); setInterval(() => data && renderPasses(), 30000);

// ---------- live pass view (2026.43.0) ----------
const LAND = '-59.6,-80 -59.9,-80.5 -60.2,-81 -62.3,-80.9 -64.5,-80.9 -65.7,-80.6 -65.7,-80.5 -66.3,-80.3 -64,-80.3 -61.9,-80.4 -61.1,-80 -60.6,-79.6 -59.6,-80|-159.2,-79.5 -161.1,-79.6 -162.4,-79.3 -163,-78.9 -163.1,-78.9 -163.7,-78.6 -163.1,-78.2 -161.2,-78.4 -160.2,-78.7 -159.5,-79 -159.2,-79.5|-45.2,-78 -43.9,-78.5 -43.5,-79.1 -43.4,-79.5 -43.3,-80 -44.9,-80.3 -46.5,-80.6 -48.4,-80.8 -50.5,-81 -52.9,-81 -54.2,-80.6 -54,-80.2 -51.9,-79.9 -51,-79.6 -50.4,-79.2 -49.9,-78.8 -49.3,-78.5 -48.7,-78 -48.2,-78 -46.7,-77.8 -45.2,-78|-121.2,-73.5 -119.9,-73.7 -118.7,-73.5 -119.3,-73.8 -120.2,-74.1 -121.6,-74 -122.6,-73.7 -122.4,-73.3 -121.2,-73.5|-125.6,-73.5 -124,-73.9 -124.6,-73.8 -125.9,-73.7 -127.3,-73.5 -126.6,-73.2 -125.6,-73.5|-99,-71.9 -97.9,-72.1 -96.8,-72 -96.2,-72.5 -97,-72.4 -98.2,-72.5 -99.4,-72.4 -100.8,-72.5 -101.8,-72.3 -102.3,-71.9 -101.7,-71.7 -100.4,-71.9 -99,-71.9|-68.5,-71 -68.3,-71.4 -68.5,-71.8 -68.8,-72.2 -70,-72.3 -71.1,-72.5 -72.4,-72.5 -71.9,-72.1 -73.1,-72.2 -74.2,-72.4 -75,-72.1 -75,-71.7 -73.9,-71.3 -73.2,-71.2 -72.1,-71.2 -71.8,-70.7 -71.7,-70.3 -71.7,-69.5 -71.2,-69 -70.3,-68.9 -69.7,-69.3 -69.5,-69.6 -69.1,-70.1 -68.7,-70.5 -68.5,-71|-180,-84.7 -179.9,-84.7 -179.1,-84.1 -177.3,-84.5 -177.1,-84.4 -176.9,-84.3 -176.5,-84.2 -176.2,-84.1 -176.1,-84.1 -175.9,-84.1 -175.8,-84.1 -174.4,-84.5 -173.1,-84.1 -172.9,-84.1 -170,-83.9 -169,-84.1 -168.5,-84.2 -167,-84.6 -164.2,-84.8 -161.9,-85.1 -158.1,-85.4 -155.2,-85.1 -150.9,-85.3 -148.5,-85.6 -145.9,-85.3 -143.1,-85 -142.9,-84.6 -146.8,-84.5 -150.1,-84.3 -150.9,-83.9 -153.6,-83.7 -153.4,-83.2 -153,-82.8 -152.7,-82.5 -152.9,-82 -154.5,-81.8 -155.3,-81.4 -156.8,-81.1 -154.4,-81.2 -152.1,-81 -150.6,-81.3 -148.9,-81 -147.2,-80.7 -146.4,-80.3 -146.8,-79.9 -148.1,-79.7 -149.5,-79.4 -151.6,-79.3 -153.4,-79.2 -155.3,-79.1 -156,-78.7 -157.3,-78.4 -158.1,-78 -158.4,-76.9 -157.9,-77 -157,-77.3 -155.3,-77.2 -153.7,-77.1 -152.9,-77.5 -151.3,-77.4 -150,-77.2 -148.7,-76.9 -147.6,-76.6 -146.1,-76.5 -146.1,-76.1 -146.5,-75.7 -146.2,-75.4 -144.9,-75.2 -144.3,-75.5 -142.8,-75.3 -141.6,-75.1 -140.2,-75.1 -138.9,-75 -137.5,-74.7 -136.4,-74.5 -135.2,-74.3 -134.4,-74.4 -133.7,-74.4 -132.3,-74.3 -130.9,-74.5 -129.6,-74.5 -128.2,-74.3 -126.9,-74.4 -125.4,-74.5 -124,-74.5 -122.6,-74.5 -121.1,-74.5 -119.7,-74.5 -118.7,-74.2 -117.5,-74 -116.2,-74.2 -115,-74.1 -113.9,-73.7 -113.3,-74 -112.9,-74.4 -112.3,-74.7 -111.3,-74.4 -110.1,-74.8 -108.7,-74.9 -107.6,-75.2 -106.1,-75.1 -104.9,-74.9 -103.4,-75 -102,-75.1 -100.6,-75.3 -100.1,-74.9 -100.8,-74.5 -101.3,-74.2 -102.5,-74.1 -103.1,-73.7 -103.3,-73.4 -103.7,-72.6 -102.9,-72.8 -101.6,-72.8 -100.3,-72.8 -99.1,-72.9 -98.1,-73.2 -97.7,-73.6 -96.3,-73.6 -95,-73.5 -93.7,-73.3 -92.4,-73.2 -91.4,-73.4 -90.1,-73.3 -89.2,-72.6 -88.4,-73 -87.3,-73.2 -86,-73.1 -85.2,-73.5 -83.9,-73.5 -82.7,-73.6 -81.5,-73.9 -80.7,-73.5 -80.3,-73.1 -79.3,-73.5 -77.9,-73.4 -76.9,-73.6 -76.2,-74 -74.9,-73.9 -73.9,-73.7 -72.8,-73.4 -71.6,-73.3 -70.2,-73.1 -68.9,-73 -68,-72.8 -67.4,-72.5 -67.1,-72 -67.3,-71.6 -67.6,-71.2 -67.9,-70.9 -68.2,-70.5 -68.5,-70.1 -68.5,-69.7 -68.4,-69.3 -68,-69 -67.6,-68.5 -67.4,-68.2 -67.6,-67.7 -67.7,-67.3 -67.3,-66.9 -66.7,-66.6 -66.1,-66.2 -65.4,-65.9 -64.6,-65.6 -64.2,-65.2 -63.6,-64.9 -63,-64.6 -62,-64.6 -61.4,-64.3 -60.7,-64.1 -59.9,-64 -59.2,-63.7 -58.6,-63.4 -57.8,-63.3 -57.2,-63.5 -57.6,-63.9 -58.6,-64.2 -59,-64.4 -59.8,-64.2 -60.6,-64.3 -61.3,-64.5 -62,-64.8 -62.5,-65.1 -62.6,-65.5 -62.6,-65.9 -62.1,-66.2 -62.8,-66.4 -63.7,-66.5 -64.3,-66.8 -64.9,-67.1 -65.5,-67.6 -65.7,-68 -65.3,-68.4 -64.8,-68.7 -64,-68.9 -63.2,-69.2 -62.8,-69.6 -62.6,-70 -62.3,-70.4 -61.8,-70.7 -61.5,-71.1 -61.4,-72 -61.1,-72.4 -61,-72.8 -60.7,-73.2 -60.8,-73.7 -61.4,-74.1 -62,-74.4 -63.3,-74.6 -63.7,-74.9 -64.4,-75.3 -65.9,-75.6 -67.2,-75.8 -68.4,-76 -69.8,-76.2 -70.6,-76.6 -72.2,-76.7 -74,-76.6 -75.6,-76.7 -77.2,-76.7 -76.9,-77.1 -75.4,-77.3 -74.3,-77.6 -73.7,-77.9 -74.8,-78.2 -76.5,-78.1 -77.9,-78.4 -78,-78.8 -78,-79.2 -76.8,-79.5 -76.6,-79.9 -75.4,-80.3 -73.2,-80.4 -71.4,-80.7 -70,-81 -68.2,-81.3 -65.7,-81.5 -63.3,-81.7 -61.6,-82 -59.7,-82.4 -58.7,-82.8 -58.2,-83.2 -57,-82.9 -55.4,-82.6 -53.6,-82.3 -51.5,-82 -49.8,-81.7 -47.3,-81.7 -44.8,-81.8 -42.8,-82.1 -42.2,-81.7 -40.8,-81.4 -38.2,-81.3 -36.3,-81.1 -34.4,-80.9 -32.3,-80.8 -30.1,-80.6 -28.6,-80.3 -29.3,-80 -29.7,-79.6 -29.7,-79.3 -31.6,-79.3 -33.7,-79.5 -35.6,-79.5 -35.9,-79.1 -35.8,-78.3 -35.3,-78.1 -33.9,-77.9 -32.2,-77.7 -31,-77.4 -29.8,-77.1 -28.9,-76.7 -27.5,-76.5 -26.2,-76.4 -25.5,-76.3 -23.9,-76.2 -22.5,-76.1 -21.2,-75.9 -20,-75.7 -18.9,-75.4 -17.5,-75.1 -16.6,-74.8 -15.7,-74.5 -15.4,-74.1 -16.5,-73.9 -16.1,-73.5 -15.4,-73.1 -14.4,-73 -13.3,-72.7 -12.3,-72.4 -11.5,-72 -11,-71.5 -10.3,-71.3 -9.1,-71.3 -8.6,-71.7 -7.4,-71.7 -7.4,-71.3 -6.9,-70.9 -5.8,-71 -5.5,-71.4 -4.3,-71.5 -3,-71.3 -1.8,-71.2 -0.7,-71.2 -0.2,-71.6 0.9,-71.3 1.9,-71.1 3,-71 4.1,-70.9 5.2,-70.6 6.3,-70.5 7.1,-70.2 7.7,-69.9 8.5,-70.1 9.5,-70 10.3,-70.5 10.8,-70.8 12,-70.6 12.4,-70.2 13.4,-70 14.7,-70 15.1,-70.4 15.9,-70 17,-69.9 18.2,-69.9 19.3,-69.9 20.4,-70 21.5,-70.1 21.9,-70.4 22.6,-70.7 23.7,-70.5 24.8,-70.5 26,-70.5 27.1,-70.5 28.1,-70.3 29.2,-70.2 30,-69.9 31,-69.8 32,-69.7 32.8,-69.4 33.3,-68.8 33.9,-68.5 34.9,-68.7 35.3,-69 36.2,-69.2 37.2,-69.2 37.9,-69.5 38.6,-69.8 39.7,-69.5 40,-69.1 40.9,-68.9 42,-68.6 42.9,-68.5 44.1,-68.3 44.9,-68.1 45.7,-67.8 46.5,-67.6 47.4,-67.7 48.3,-67.4 49,-67.1 49.9,-67.1 50.8,-66.9 50.9,-66.5 51.8,-66.2 52.6,-66.1 53.6,-65.9 54.5,-65.8 55.4,-65.9 56.4,-66 57.2,-66.2 57.3,-66.7 58.1,-67 58.7,-67.3 59.9,-67.4 60.6,-67.7 61.4,-68 62.4,-68 63.2,-67.8 64.1,-67.4 65,-67.6 66,-67.7 66.9,-67.9 67.9,-67.9 68.9,-67.9 69.7,-69 69.7,-69.2 69.6,-69.7 68.6,-69.9 67.8,-70.3 67.9,-70.7 69.1,-70.7 68.9,-71.1 68.4,-71.4 67.9,-71.9 68.7,-72.2 69.9,-72.3 71,-72.1 71.6,-71.7 71.9,-71.3 72.5,-71 73.1,-70.7 73.3,-70.4 73.9,-69.9 74.5,-69.8 75.6,-69.7 76.6,-69.6 77.6,-69.5 78.1,-69.1 78.4,-68.7 79.1,-68.3 80.1,-68.1 80.9,-67.9 81.5,-67.5 82.1,-67.4 82.8,-67.2 83.8,-67.3 84.7,-67.2 85.7,-67.1 86.8,-67.1 87.5,-66.9 88,-66.2 88.4,-66.5 88.8,-67 89.7,-67.1 90.6,-67.2 91.6,-67.1 92.6,-67.2 93.5,-67.2 94.2,-67.1 95,-67.2 95.8,-67.4 96.7,-67.2 97.8,-67.2 98.7,-67.1 99.7,-67.2 100.4,-66.9 100.9,-66.6 101.6,-66.3 102.8,-65.6 103.5,-65.7 104.2,-66 104.9,-66.3 106.2,-66.9 107.2,-67 108.1,-67 109.2,-66.8 110.2,-66.7 111.1,-66.4 111.7,-66.1 112.9,-66.1 113.6,-65.9 114.4,-66.1 114.9,-66.4 115.6,-66.7 116.7,-66.7 117.4,-66.9 118.6,-67.2 119.8,-67.3 120.9,-67.2 121.7,-66.9 122.3,-66.6 123.2,-66.5 124.1,-66.6 125.2,-66.7 126.1,-66.6 127,-66.6 127.9,-66.7 128.8,-66.8 129.7,-66.6 130.8,-66.4 131.8,-66.4 132.9,-66.4 133.9,-66.3 134.8,-66.2 135,-65.7 135.1,-65.3 135.7,-65.6 135.9,-66 136.2,-66.4 136.6,-66.8 137.5,-67 138.6,-66.9 139.9,-66.9 140.8,-66.8 142.1,-66.8 143.1,-66.8 144.4,-66.8 145.5,-66.9 146.2,-67.2 146,-67.6 146.6,-67.9 147.7,-68.1 148.8,-68.4 150.1,-68.6 151.5,-68.7 152.5,-68.9 153.6,-68.9 154.3,-68.6 155.2,-68.8 155.9,-69.1 156.8,-69.4 158,-69.5 159.2,-69.6 159.7,-70 160.8,-70.2 161.6,-70.6 162.7,-70.7 163.8,-70.7 164.9,-70.8 166.1,-70.8 167.3,-70.8 168.4,-71 169.5,-71.2 170.5,-71.4 171.2,-71.7 171.1,-72.1 170.6,-72.4 170.1,-72.9 169.8,-73.2 169.3,-73.7 168,-73.8 167.4,-74.2 166.1,-74.4 165.6,-74.8 165,-75.1 164.2,-75.5 163.8,-75.9 163.6,-76.2 163.5,-76.7 163.5,-77.1 164.1,-77.5 164.3,-77.8 164.7,-78.2 166.6,-78.3 167,-78.8 165.2,-78.9 163.7,-79.1 161.8,-79.2 160.9,-79.7 160.7,-80.2 160.3,-80.6 159.8,-80.9 161.1,-81.3 161.6,-81.7 162.5,-82.1 163.7,-82.4 165.1,-82.7 166.6,-83 168.9,-83.3 169.4,-83.8 172.3,-84 172.5,-84.1 173.2,-84.4 176,-84.2 178.3,-84.5 -180,-84.7|-67.8,-53.8 -66.5,-54.5 -65.1,-54.7 -65.5,-55.2 -66.5,-55.2 -67,-54.9 -67.3,-55.3 -68.1,-55.6 -69.2,-55.5 -70,-55.2 -71,-55.1 -72.3,-54.5 -73.3,-54 -74.7,-52.8 -73.8,-53 -72.4,-53.7 -71.1,-54.1 -70.6,-53.6 -70.3,-52.9 -69.3,-52.5 -68.6,-52.6 -68.3,-53.1 -67.8,-53.8|-58.5,-51.1 -57.7,-51.5 -58,-51.9 -59.4,-52.2 -59.8,-51.8 -60.7,-52.3 -61.2,-51.8 -60,-51.3 -59.2,-51.5 -58.5,-51.1|70.3,-49.7 68.7,-49.8 68.7,-49.2 68.9,-48.8 68.9,-48.6 69.6,-48.9 70.5,-49.1 70.6,-49.3 70.3,-49.7|145.4,-40.8 146.4,-41.1 146.9,-41 147.7,-40.8 148.3,-40.9 148.4,-42.1 148,-42.4 147.9,-43.2 147.6,-42.9 146.9,-43.6 146.7,-43.6 146,-43.5 145.4,-42.7 145.3,-42 144.7,-41.2 144.7,-40.7 145.4,-40.8|173,-40.9 173.2,-41.3 174,-40.9 174.2,-41.3 174.2,-41.8 173.9,-42.2 173.2,-43 172.7,-43.4 173.1,-43.9 172.3,-43.9 171.5,-44.2 171.2,-44.9 170.6,-45.9 169.8,-46.4 169.3,-46.6 168.4,-46.6 167.8,-46.3 166.7,-46.2 166.5,-45.9 167,-45.1 168.3,-44.1 168.9,-43.9 169.7,-43.6 170.5,-43 171.1,-42.5 171.6,-41.8 172,-41.5 172.1,-41 172.8,-40.5 173,-40.9|174.6,-36.2 175.3,-37.2 175.4,-36.5 175.8,-36.8 176,-37.6 176.8,-37.9 177.4,-38 178,-37.6 178.5,-37.7 178.3,-38.6 178,-39.2 177.2,-39.1 176.9,-39.4 177,-39.9 176.9,-40.1 176.5,-40.6 176,-41.3 175.2,-41.7 175.1,-41.4 174.7,-41.3 175.2,-40.5 174.9,-39.9 173.8,-39.5 173.9,-39.1 174.6,-38.8 174.7,-38 174.7,-37.4 174.3,-36.7 174.3,-36.5 173.8,-36.1 173.1,-35.2 172.6,-34.5 173,-34.5 173.6,-35 174.3,-35.3 174.6,-36.2|167.1,-22.2 166.7,-22.4 166.2,-22.1 165.5,-21.7 164.8,-21.1 164.2,-20.4 164,-20.1 164.5,-20.1 165,-20.5 165.5,-20.8 165.8,-21.1 166.6,-21.7 167.1,-22.2|178.4,-17.3 178.7,-17.6 178.6,-18.2 177.9,-18.3 177.4,-18.2 177.3,-17.7 177.7,-17.4 178.1,-17.5 178.4,-17.3|-180,-16.6 179.4,-16.8 178.7,-17 178.6,-16.6 179.1,-16.4 179.4,-16.4 -180,-16.1 -179.8,-16 -179.9,-16.5 -180,-16.6|167.8,-16.5 167.5,-16.6 167.2,-16.2 167.2,-15.9 167.8,-16.5|167.1,-14.9 167.3,-15.7 167,-15.6 166.8,-15.7 166.7,-15.4 166.6,-14.6 167.1,-14.9|50.1,-13.6 50.2,-14.8 50.5,-15.2 50.4,-15.7 50.2,-16 49.9,-15.4 49.7,-15.7 49.9,-16.5 49.8,-16.9 49.5,-17.1 49.4,-18 49,-19.1 48.5,-20.5 47.9,-22.4 47.5,-23.8 47.1,-24.9 46.3,-25.2 45.4,-25.6 44.8,-25.3 44,-25 43.8,-24.5 43.7,-23.6 43.3,-22.8 43.3,-22.1 43.4,-21.3 43.9,-21.2 43.9,-20.8 44.4,-20.1 44.5,-19.4 44.2,-19 44,-18.3 44,-17.4 44.3,-16.9 44.4,-16.2 44.9,-16.2 45.5,-16 45.9,-15.8 46.3,-15.8 46.9,-15.2 47.7,-14.6 48,-14.1 47.9,-13.7 48.3,-13.8 48.8,-13.1 48.9,-12.5 49.2,-12 49.5,-12.5 49.8,-12.9 50.1,-13.6|143.6,-13.8 143.9,-14.5 144.6,-14.2 144.9,-14.6 145.4,-15 145.3,-15.4 145.5,-16.3 145.6,-16.8 145.9,-16.9 146.2,-17.8 146.1,-18.3 146.4,-19 147.5,-19.5 148.2,-20 148.8,-20.4 148.7,-20.6 149.3,-21.3 149.7,-22.3 150.1,-22.1 150.5,-22.6 150.7,-22.4 150.9,-23.5 151.6,-24.1 152.1,-24.5 152.9,-25.3 153.1,-26.1 153.2,-26.6 153.1,-27.3 153.6,-28.1 153.5,-29 153.3,-29.5 153.1,-30.4 153.1,-30.9 152.9,-31.6 152.4,-32.6 151.7,-33 151.3,-33.8 151,-34.3 150.7,-35.2 150.3,-35.7 150.1,-36.4 149.9,-37.1 150,-37.4 149.4,-37.8 148.3,-37.8 147.4,-38.2 146.9,-38.6 146.3,-39 145.5,-38.6 144.9,-38.4 145,-37.9 144.5,-38.1 143.6,-38.8 142.7,-38.5 142.2,-38.4 141.6,-38.3 140.6,-38 140,-37.4 139.8,-36.6 139.6,-36.1 139.1,-35.7 138.1,-35.6 138.4,-35.1 138.2,-34.4 137.7,-35.1 136.8,-35.3 137.4,-34.7 137.5,-34.1 137.9,-33.6 137.8,-32.9 137,-33.8 136.4,-34.1 136,-34.9 135.2,-34.5 135.2,-33.9 134.6,-33.2 134.1,-32.8 134.3,-32.6 133,-32 132.3,-32 131.3,-31.5 129.5,-31.6 128.2,-31.9 127.1,-32.3 126.1,-32.2 125.1,-32.7 124.2,-33 124,-33.5 123.7,-33.9 122.8,-33.9 122.2,-34 121.3,-33.8 120.6,-33.9 119.9,-34 119.3,-34.5 119,-34.5 118.5,-34.7 118,-35.1 117.3,-35 116.6,-35 115.6,-34.4 115,-34.2 115,-33.6 115.5,-33.5 115.7,-33.3 115.7,-32.9 115.8,-32.2 115.7,-31.6 115.2,-30.6 115,-30 115,-29.5 114.6,-28.8 114.6,-28.5 114.2,-28.1 114,-27.3 113.5,-26.5 113.3,-26.1 113.8,-26.5 113.4,-25.6 113.9,-25.9 114.2,-26.3 114.2,-25.8 113.7,-25 113.6,-24.7 113.4,-24.4 113.5,-23.8 113.7,-23.6 113.8,-23.1 113.7,-22.5 114.1,-21.8 114.2,-22.5 114.6,-21.8 115.5,-21.5 115.9,-21.1 116.7,-20.7 117.2,-20.6 117.4,-20.7 118.2,-20.4 118.8,-20.3 119,-20 119.3,-20 119.8,-20 120.9,-19.7 121.4,-19.2 121.7,-18.7 122.2,-18.2 122.3,-17.8 122.3,-17.3 123,-16.4 123.4,-17.3 123.9,-17.1 123.5,-16.6 123.8,-16.1 124.3,-16.3 124.4,-15.6 124.9,-15.1 125.2,-14.7 125.7,-14.5 125.7,-14.2 126.1,-14.3 126.1,-14.1 126.6,-14 127.1,-13.8 127.8,-14.3 128.4,-14.9 129,-14.9 129.6,-15 129.4,-14.4 129.9,-13.6 130.3,-13.4 130.2,-13.1 130.6,-12.5 131.2,-12.2 131.7,-12.3 132.6,-12.1 132.6,-11.6 131.8,-11.3 132.4,-11.1 133,-11.4 133.6,-11.8 134.4,-12 134.7,-11.9 135.3,-12.2 135.9,-12 136.3,-12 136.5,-11.9 137,-12.4 136.7,-12.9 136.3,-13.3 136,-13.3 136.1,-13.7 135.8,-14.2 135.4,-14.7 135.5,-15 136.3,-15.6 137.1,-15.9 137.6,-16.2 138.3,-16.8 138.6,-16.8 139.1,-17.1 139.3,-17.4 140.2,-17.7 140.9,-17.4 141.1,-16.8 141.3,-16.4 141.4,-15.8 141.7,-15 141.6,-14.6 141.6,-14.3 141.5,-13.7 141.7,-12.9 141.8,-12.7 141.7,-12.4 141.9,-11.9 142.1,-11.3 142.1,-11 142.5,-10.7 142.8,-11.2 142.9,-11.8 143.1,-11.9 143.2,-12.3 143.5,-12.8 143.6,-13.4 143.6,-13.8|162.1,-10.5 162.4,-10.8 161.7,-10.8 161.3,-10.2 161.9,-10.4 162.1,-10.5|120.7,-10.2 120.3,-10.3 119,-9.6 119.9,-9.4 120.4,-9.7 120.8,-10 120.7,-10.2|160.9,-9.9 160.5,-9.9 159.9,-9.8 159.6,-9.6 159.7,-9.2 160.4,-9.4 160.7,-9.6 160.9,-9.9|161.7,-9.6 161.5,-9.8 160.8,-8.9 160.6,-8.3 160.9,-8.3 161.3,-9.1 161.7,-9.6|124.4,-10.1 123.6,-10.4 123.5,-10.2 123.6,-9.9 124,-9.3 125,-8.9 125.1,-8.7 125.9,-8.4 126.6,-8.4 127,-8.3 127.3,-8.4 127,-8.7 125.9,-9.1 125.1,-9.4 124.4,-10.1|117.9,-8.1 118.3,-8.4 118.9,-8.3 119.1,-8.7 118,-8.9 117.3,-9 116.7,-9 117.1,-8.5 117.6,-8.4 117.9,-8.1|122.9,-8.1 122.8,-8.7 121.3,-8.9 119.9,-8.8 119.9,-8.4 120.7,-8.2 121.3,-8.5 122,-8.5 122.9,-8.1|159.9,-8.3 159.9,-8.5 159.1,-8.1 158.6,-7.8 158.2,-7.4 158.4,-7.3 158.8,-7.6 159.6,-8 159.9,-8.3|157.5,-7.3 157.3,-7.4 156.9,-7.2 156.5,-6.8 156.5,-6.6 157.1,-7 157.5,-7.3|108.6,-6.8 110.5,-6.9 110.8,-6.5 112.6,-6.9 113,-7.6 114.5,-7.8 115.7,-8.4 114.6,-8.8 113.5,-8.3 112.6,-8.4 111.5,-8.3 110.6,-8.1 109.4,-7.7 108.7,-7.6 108.3,-7.8 106.5,-7.4 106.3,-6.9 105.4,-6.9 106.1,-5.9 107.3,-6 108.1,-6.3 108.5,-6.4 108.6,-6.8|134.7,-6.2 134.2,-6.9 134.1,-6.1 134.3,-5.8 134.5,-5.4 134.7,-5.7 134.7,-6.2|155.9,-6.8 155.6,-6.9 155.2,-6.5 154.7,-5.9 154.5,-5.1 154.7,-5 154.8,-5.3 155.1,-5.6 155.5,-6.2 156,-6.5 155.9,-6.8|152,-5.5 151.5,-5.6 151.3,-5.8 150.8,-6.1 150.2,-6.3 149.7,-6.3 148.9,-6 148.3,-5.7 148.4,-5.4 149.3,-5.6 149.8,-5.5 150,-5 150.1,-5 150.2,-5.5 150.8,-5.5 151.1,-5.1 151.6,-4.8 151.5,-4.2 152.1,-4.1 152.3,-4.3 152.3,-4.9 152,-5.5|127.2,-3.5 126.9,-3.8 126.2,-3.6 126,-3.2 127,-3.1 127.2,-3.5|130.5,-3.1 130.8,-3.9 130,-3.4 129.2,-3.4 128.6,-3.4 127.9,-3.4 128.1,-2.8 129.4,-2.8 130.5,-3.1|153.1,-4.5 152.8,-4.8 152.6,-4.2 152.4,-3.8 152,-3.5 151.4,-3 150.7,-2.7 150.9,-2.5 151.5,-2.8 151.8,-3 152.2,-3.2 152.6,-3.7 153,-4 153.1,-4.5|134.1,-1.2 134.4,-2.8 135.5,-3.4 136.3,-2.3 137.4,-1.7 138.3,-1.7 139.2,-2.1 139.9,-2.4 141,-2.6 142.7,-3.3 144.6,-3.9 145.3,-4.4 145.8,-4.9 146,-5.5 147.6,-6.1 147.9,-6.6 147,-6.7 147.2,-7.4 148.1,-8 148.7,-9.1 149.3,-9.1 149.3,-9.5 150,-9.7 149.7,-9.9 150.8,-10.3 150.7,-10.6 150,-10.7 149.8,-10.4 148.9,-10.3 147.9,-10.1 147.1,-9.5 146.6,-8.9 146,-8.1 144.7,-7.6 143.9,-7.9 143.3,-8.2 143.4,-9 142.6,-9.3 142.1,-9.2 141,-9.1 140.1,-8.3 139.1,-8.1 138.9,-8.4 137.6,-8.4 138,-7.6 138.7,-7.3 138.4,-6.2 137.9,-5.4 136,-4.5 135.2,-4.5 133.7,-3.5 133.4,-4 133,-4.1 132.8,-3.7 132.8,-3.3 132,-2.8 133.1,-2.5 133.8,-2.5 133.7,-2.2 132.2,-2.2 131.8,-1.6 130.9,-1.4 130.5,-0.9 131.9,-0.7 132.4,-0.4 134,-0.8 134.1,-1.2|125.2,1.4 124.4,0.4 123.7,0.2 122.7,0.4 121.1,0.4 120.2,0.2 120,-0.5 120.9,-1.4 121.5,-1 123.3,-0.6 123.3,-1.1 122.8,-0.9 122.4,-1.5 121.5,-1.9 122.5,-3.2 122.3,-3.5 123.2,-4.7 123.2,-5.3 122.6,-5.6 122.2,-5.3 122.7,-4.5 121.7,-4.9 121.5,-4.6 121.6,-4.2 120.9,-3.6 121,-2.6 120.3,-2.9 120.4,-4.1 120.4,-5.5 119.8,-5.7 119.4,-5.4 119.7,-4.5 119.5,-3.5 119.1,-3.5 118.8,-2.8 119.2,-2.1 119.3,-1.4 119.8,0.2 120,0.6 120.9,1.3 121.7,1 122.9,0.9 124.1,0.9 125.1,1.6 125.2,1.4|128.7,1.1 128.6,0.3 128.1,0.4 128,-0.3 128.4,-0.8 128.1,-0.9 127.7,-0.3 127.4,1 127.6,1.8 127.9,2.2 128,1.6 128.6,1.5 128.7,1.1|105.8,-5.9 104.7,-5.9 103.9,-5 102.6,-4.2 102.2,-3.6 101.4,-2.8 100.9,-2.1 100.1,-0.7 99.3,0.2 99,1 98.6,1.8 97.7,2.5 97.2,3.3 96.4,3.9 95.4,5 95.3,5.5 95.9,5.4 97.5,5.2 98.4,4.3 99.1,3.6 99.7,3.2 100.6,2.1 101.7,2.1 102.5,1.4 103.1,0.6 103.8,0.1 103.4,-0.7 104,-1.1 104.4,-1.1 104.5,-1.8 104.9,-2.3 105.6,-2.4 106.1,-3.1 105.9,-4.3 105.8,-5.9|117.9,1.8 119,0.9 117.8,0.8 117.5,0.1 117.5,-0.8 116.6,-1.5 116.5,-2.5 116.1,-4 116,-3.7 114.9,-4.1 114.5,-3.5 113.8,-3.4 113.3,-3.1 112.1,-3.5 111.7,-3 111,-3 110.2,-2.9 110.1,-1.6 109.6,-1.3 109.1,-0.5 109,0.4 109.1,1.3 109.7,2 110.4,1.7 111.2,1.9 111.4,2.7 111.8,2.9 113,3.1 113.7,3.9 114.2,4.5 114.6,4.9 115.5,5.4 116.2,6.1 116.7,6.9 117.1,6.9 117.6,6.4 117.7,6 118.3,5.7 119.2,5.4 119.1,5 118.4,5 118.6,4.5 117.9,4.1 117.3,3.2 118,2.3 117.9,1.8|126.4,8.4 126.5,7.8 126.5,7.2 126.2,6.3 125.8,7.3 125.4,6.8 125.7,6 125.4,5.6 124.2,6.2 123.9,6.9 124.2,7.4 123.6,7.8 123.3,7.4 122.8,7.5 122.1,6.9 121.9,7.2 122.3,8 122.9,8.3 123.5,8.7 123.8,8.2 124.6,8.5 124.8,9 125.5,9 125.4,9.8 126.2,9.3 126.3,8.8 126.4,8.4|81.2,6.2 80.3,6 79.9,6.8 79.7,8.2 80.1,9.8 80.8,9.3 81.3,8.6 81.8,7.5 81.6,6.5 81.2,6.2|-60.9,10.1 -61.8,10 -62,10.1 -61.7,10.4 -61.7,10.8 -61.1,10.9 -60.9,10.9 -60.9,10.1|124,10.3 123.6,9.9 123.3,9.3 123,9 122.4,9.7 122.6,10 122.8,10.3 122.9,10.9 123.5,10.9 123.3,10.3 124.1,11.2 124,10.3|118.5,9.3 117.2,8.4 117.7,9.1 118.4,9.7 119,10.4 119.5,11.4 119.7,10.6 119,10 118.5,9.3|121.9,11.9 122.5,11.6 123.1,11.6 123.1,11.2 122.6,10.7 122,10.4 122,10.9 122,11.4 121.9,11.9|125.5,12.2 125.8,11 125,11.3 125,11 125.3,10.4 124.8,10.1 124.8,10.8 124.5,10.9 124.3,11.5 124.9,11.4 124.9,11.8 124.3,12.6 125.2,12.5 125.5,12.2|121.5,13.1 121.3,12.2 120.8,12.7 120.3,13.5 121.2,13.4 121.5,13.1|121.3,18.5 121.9,18.2 122.2,18.5 122.3,18.2 122.2,17.8 122.5,17.1 122.3,16.3 121.7,15.9 121.5,15.1 121.7,14.3 122.3,14.2 122.7,14.3 124,13.8 123.9,13.2 124.2,13 124.1,12.5 123.3,13 122.9,13.6 122.7,13.2 122,13.8 121.1,13.6 120.6,13.9 120.7,14.3 121,14.5 120.7,14.8 120.6,14.4 120.1,15 119.9,15.4 119.9,16.4 120.3,16 120.4,17.6 120.7,18.5 121.3,18.5|-65.6,18.2 -65.8,18 -66.6,18 -67.2,17.9 -67.2,18.4 -67.1,18.5 -66.3,18.5 -65.8,18.4 -65.6,18.2|-76.9,17.9 -77.2,17.7 -77.8,17.9 -78.3,18.2 -78.2,18.5 -77.8,18.5 -77.6,18.5 -76.9,18.4 -76.4,18.2 -76.2,17.9 -76.9,17.9|-72.6,19.9 -71.7,19.7 -71.6,19.9 -70.8,19.9 -70.2,19.6 -70,19.6 -69.8,19.3 -69.2,19.3 -69.3,19 -68.8,19 -68.3,18.6 -68.7,18.2 -69.2,18.4 -69.6,18.4 -70,18.4 -70.1,18.2 -70.5,18.2 -70.7,18.4 -71,18.3 -71.4,17.6 -71.7,17.8 -71.7,18 -72.4,18.2 -72.8,18.1 -73.5,18.2 -73.9,18 -74.5,18.3 -74.4,18.7 -73.4,18.5 -72.7,18.4 -72.3,18.7 -72.8,19.1 -72.8,19.5 -73.4,19.6 -73.2,19.9 -72.6,19.9|110.3,18.7 109.5,18.2 108.7,18.5 108.6,19.4 109.1,19.8 110.2,20.1 110.8,20.1 111,19.7 110.6,19.3 110.3,18.7|-155.5,19.1 -155.7,18.9 -155.9,19.1 -155.9,19.3 -156.1,19.7 -156,19.8 -155.9,20 -155.9,20.2 -155.9,20.3 -155.8,20.2 -155.4,20.1 -155.2,20 -155.1,19.9 -154.8,19.5 -155.2,19.2 -155.5,19.1|-156.1,20.6 -156.4,20.6 -156.6,20.8 -156.7,20.9 -156.6,21 -156.3,20.9 -156,20.8 -156.1,20.6|-156.8,21.2 -156.8,21.1 -157.3,21.1 -157.3,21.2 -156.8,21.2|-157.7,21.3 -157.8,21.3 -158.1,21.3 -158.3,21.5 -158.3,21.6 -158,21.7 -157.9,21.7 -157.7,21.3|-159.3,22 -159.5,21.9 -159.8,22.1 -159.7,22.1 -159.6,22.2 -159.4,22.2 -159.3,22|-79.7,22.8 -79.3,22.4 -78.3,22.5 -78,22.3 -77.1,21.7 -76.5,21.2 -76.2,21.2 -75.6,21 -75.7,20.7 -74.9,20.7 -74.2,20.3 -74.3,20.1 -75,19.9 -75.6,19.9 -76.3,20 -77.8,19.9 -77.1,20.4 -77.5,20.7 -78.1,20.7 -78.5,21 -78.7,21.6 -79.3,21.6 -80.2,21.8 -80.5,22 -81.8,22.2 -82.2,22.4 -81.8,22.6 -82.8,22.7 -83.5,22.2 -83.9,22.2 -84.1,21.9 -84.5,21.8 -85,21.9 -84.4,22.2 -84.2,22.6 -83.8,22.8 -83.3,23 -82.5,23.1 -82.3,23.2 -81.4,23.1 -80.6,23.1 -79.7,22.8|-77.5,23.8 -77.8,23.7 -78,24.3 -78.4,24.6 -78.2,25.2 -77.9,25.2 -77.5,24.3 -77.5,23.8|121.2,22.8 120.7,22 120.2,22.8 120.1,23.6 120.7,24.5 121.5,25.3 122,25 121.8,24.4 121.2,22.8|-77.8,26.6 -78.9,26.4 -79,26.8 -78.5,26.9 -77.8,26.8 -77.8,26.6|-77,26.6 -77.2,25.9 -77.4,26 -77.3,26.5 -77.8,26.9 -77.8,27 -77,26.6|134.6,34.1 134.8,33.8 134.2,33.2 133.8,33.5 133.3,33.3 133,32.7 132.4,33 132.4,33.5 132.9,34.1 133.5,33.9 133.9,34.4 134.6,34.1|34.6,35.7 33.9,35.2 34,35.1 34,35 33,34.6 32.5,34.7 32.3,35.1 32.7,35.1 32.8,35.1 32.9,35.4 33.7,35.4 34.6,35.7|23.7,35.7 24.2,35.4 25,35.4 25.8,35.4 25.7,35.2 26.3,35.3 26.2,35 24.7,34.9 24.7,35.1 23.5,35.3 23.7,35.7|15.5,38.2 15.2,37.4 15.3,37.1 15.1,36.6 14.3,37 13.8,37.1 12.4,37.6 12.6,38.1 13.7,38 14.8,38.1 15.5,38.2|9.2,41.2 9.8,40.5 9.7,39.2 9.2,39.2 8.8,38.9 8.4,39.2 8.4,40.4 8.2,41 8.7,40.9 9.2,41.2|141,37.1 140.6,36.3 140.8,35.8 140.3,35.1 139,34.7 137.2,34.6 135.8,33.5 135.1,33.8 135.1,34.6 133.3,34.4 132.2,33.9 131,33.9 132,33.1 131.3,31.5 130.7,31 130.2,31.4 130.4,32.3 129.8,32.6 129.4,33.3 130.4,33.6 130.9,34.2 131.9,34.8 132.6,35.4 134.6,35.7 135.7,35.5 136.7,37.3 137.4,36.8 138.9,37.8 139.4,38.2 140.1,39.4 139.9,40.6 140.3,41.2 141.4,41.4 141.9,40 141.9,39.2 141,38.2 141,37.1|9.6,42.2 9.2,41.4 8.8,41.6 8.5,42.3 8.7,42.6 9.4,43 9.6,42.2|143.9,44.2 144.6,44 145.3,44.4 145.5,43.3 144.1,43 143.2,42 141.6,42.7 141.1,41.6 140,41.6 139.8,42.6 140.3,43.3 141.4,43.4 141.7,44.8 142,45.6 143.1,44.5 143.9,44.2|-63.7,46.5 -62.9,46.4 -62,46.4 -62.5,46 -62.9,46 -64.1,46.4 -64.4,46.7 -64,47 -63.7,46.5|-61.8,49.1 -62.3,49.1 -63.6,49.4 -64.5,49.9 -64.2,50 -62.9,49.7 -61.8,49.3 -61.8,49.1|-123.5,48.5 -124,48.4 -125.7,48.8 -126,49.2 -126.8,49.5 -127,49.8 -128.1,50 -128.4,50.5 -128.4,50.8 -127.3,50.6 -126.7,50.4 -125.8,50.3 -125.4,49.9 -124.9,49.5 -123.9,49.1 -123.5,48.5|-56.1,50.7 -56.8,49.8 -56.1,50.1 -55.5,49.9 -55.8,49.6 -54.9,49.3 -54.5,49.6 -53.5,49.2 -53.8,48.5 -53.1,48.7 -53,48.2 -52.6,47.5 -53.1,46.7 -53.5,46.6 -54.2,46.8 -54,47.6 -54.2,47.8 -55.4,46.9 -56,46.9 -55.3,47.4 -56.3,47.6 -57.3,47.6 -59.3,47.6 -59.4,47.9 -58.8,48.3 -59.2,48.5 -58.4,49.1 -57.4,50.7 -56.7,51.3 -55.9,51.6 -55.4,51.6 -55.6,51.3 -56.1,50.7|-132.7,54 -131.7,54.1 -132.1,53 -131.2,52.2 -131.6,52.2 -132.2,52.6 -132.6,53.1 -133.1,53.4 -133.2,53.9 -133.2,54.2 -132.7,54|143.6,50.7 144.7,49 143.2,49.3 142.6,47.9 143.5,46.8 143.5,46.1 142.7,46.7 142.1,46 141.9,46.8 142,47.8 141.9,48.9 142.1,49.6 142.2,51 141.6,51.9 141.7,53.3 142.6,53.8 142.2,54.2 142.7,54.4 142.9,53.7 143.3,52.7 143.2,51.8 143.6,50.7|-6.8,52.3 -8.6,51.7 -10,51.8 -9.2,52.9 -9.7,53.9 -8.3,54.7 -7.6,55.1 -6.7,55.2 -5.7,54.6 -6.2,53.9 -6,53.2 -6.8,52.3|12.7,55.6 12.1,54.8 11,55.4 10.9,55.8 12.4,56.1 12.7,55.6|-153,57.1 -154,56.7 -154.5,57 -154.7,57.5 -153.8,57.8 -153.2,58 -152.6,57.9 -152.1,57.6 -153,57.1|-3,58.6 -4.1,57.6 -3.1,57.7 -2,57.7 -2.2,56.9 -3.1,56 -2.1,55.9 -1.1,54.6 -0.4,54.5 0.2,53.3 0.5,52.9 1.7,52.7 1.6,52.1 1,51.8 1.4,51.3 0.5,50.8 -0.8,50.8 -2.5,50.5 -3,50.7 -3.6,50.2 -4.5,50.3 -5.2,50 -5.8,50.2 -4.3,51.2 -3.4,51.4 -5,51.6 -5.3,52 -4.2,52.3 -4.8,52.8 -4.6,53.5 -3.1,53.4 -2.9,54 -3.6,54.6 -4.8,54.8 -5.1,55.1 -4.7,55.5 -5,55.8 -5.6,55.3 -5.6,56.3 -6.2,56.8 -5.8,57.8 -5,58.6 -4.2,58.6 -3,58.6|-165.6,59.9 -166.2,59.8 -166.8,59.9 -167.5,60.2 -166.5,60.4 -165.7,60.3 -165.6,59.9|-79.3,62.2 -79.7,61.6 -80.1,61.7 -80.4,62 -80.3,62.1 -79.9,62.4 -79.5,62.4 -79.3,62.2|-81.9,62.7 -83.1,62.2 -83.8,62.2 -84,62.5 -83.2,62.9 -81.9,62.9 -81.9,62.7|-171.7,63.8 -171.1,63.6 -170.5,63.7 -169.7,63.4 -168.7,63.3 -168.8,63.2 -169.5,63 -170.3,63.2 -170.7,63.4 -171.6,63.3 -171.8,63.4 -171.7,63.8|-85.2,65.7 -85,65.2 -84.5,65.4 -83.9,65.1 -82.8,64.8 -81.6,64.5 -81.6,64 -80.8,64.1 -80.1,63.7 -81,63.4 -82.5,63.7 -83.1,64.1 -84.1,63.6 -85.5,63.1 -85.9,63.6 -87.2,63.5 -86.4,64 -86.2,64.8 -85.9,65.7 -85.2,65.7|-14.5,66.5 -14.7,65.8 -13.6,65.1 -14.9,64.4 -17.8,63.7 -18.7,63.5 -20,63.6 -22.8,64 -21.8,64.4 -24,64.9 -22.2,65.1 -22.2,65.4 -24.3,65.6 -23.7,66.3 -22.1,66.4 -20.6,65.7 -19.1,66.3 -17.8,66 -16.2,66.5 -14.5,66.5|-75.9,67.1 -77,67.1 -77.2,67.6 -76.8,68.1 -75.9,68.3 -75.1,68 -75.1,67.6 -75.2,67.4 -75.9,67.1|-180,69 -177.5,68.2 -174.9,67.2 -175,66.6 -174.3,66.3 -174.6,67.1 -171.9,66.9 -169.9,66 -170.9,65.5 -172.5,65.4 -172.6,64.5 -173,64.3 -173.9,64.3 -174.7,64.6 -176,64.9 -176.2,65.4 -177.2,65.5 -178.4,65.4 -178.9,65.7 -178.7,66.1 -179.9,65.9 -179.4,65.4 -180,65 180,65 178.7,64.5 177.4,64.6 178.3,64.1 178.9,63.3 179.4,63 179.5,62.6 179.2,62.3 177.4,62.5 174.6,61.8 173.7,61.7 172.1,60.9 170.7,60.3 170.3,59.9 168.9,60.6 166.3,59.8 165.8,60.2 164.9,59.7 163.5,59.9 163.2,59.2 162,58.2 162.1,57.8 163.2,57.6 163.1,56.2 162.1,56.1 161.7,55.3 162.1,54.9 160.4,54.3 160,53.2 158.5,53 158.2,51.9 156.8,51 156.4,51.7 156,53.2 155.4,55.4 155.9,56.8 156.8,57.4 156.8,57.8 158.4,58.1 160.1,59.3 161.9,60.3 163.7,61.1 164.5,62.6 163.3,62.5 162.7,61.6 160.1,60.5 159.3,61.8 156.7,61.4 154.2,59.8 155,59.1 152.8,58.9 151.3,58.8 151.3,59.5 149.8,59.7 148.5,59.2 145.5,59.3 142.2,59 139,57.1 135.1,54.7 136.7,54.6 137.2,54 138.2,53.8 138.8,54.3 139.9,54.2 141.3,53.1 141.4,52.2 140.6,51.2 140.5,50 140.1,48.4 138.6,47 138.2,46.3 136.9,45.1 135.5,44 134.9,43.4 133.5,42.8 132.9,42.8 132.3,43.3 130.9,42.6 130.8,42.2 130.4,42.3 130,41.9 129.7,41.6 129.7,40.9 129.2,40.7 129,40.5 128.6,40.2 128,40 127.5,39.8 127.5,39.3 127.4,39.2 127.8,39.1 128.4,38.6 129.2,37.4 129.5,36.8 129.5,35.6 129.1,35.1 128.2,34.9 127.4,34.5 126.5,34.4 126.4,34.9 126.6,35.7 126.1,36.7 126.9,36.9 126.2,37.7 125.7,37.9 125.6,37.8 125.3,37.7 125.2,37.9 125,37.9 124.7,38.1 125,38.5 125.2,38.7 125.1,38.8 125.4,39.4 125.3,39.6 124.7,39.7 124.3,39.9 122.9,39.6 122.1,39.2 121.1,38.9 121.6,39.4 121.4,39.8 122.2,40.4 121.6,40.9 120.8,40.6 119.6,39.9 119,39.3 118,39.2 117.5,38.7 118.1,38.1 118.9,37.9 118.9,37.4 119.7,37.2 120.8,37.9 121.7,37.5 122.4,37.5 122.5,36.9 121.1,36.7 120.6,36.1 119.7,35.6 119.2,34.9 120.2,34.4 120.6,33.4 121.2,32.5 121.9,31.7 121.9,30.9 121.3,30.7 121.5,30.1 122.1,29.8 121.9,29 121.7,28.2 121.1,28.1 120.4,27.1 119.6,25.7 118.7,24.5 117.3,23.6 115.9,22.8 114.8,22.7 114.2,22.2 113.8,22.5 113.2,22.1 111.8,21.6 110.8,21.4 110.4,20.3 109.9,20.3 109.6,21 109.9,21.4 108.5,21.7 108,21.6 106.7,20.7 105.9,19.8 105.7,19.1 106.4,18 107.4,16.7 108.3,16.1 108.9,15.3 109.3,13.4 109.2,11.7 108.4,11 107.2,10.4 106.4,9.5 105.2,8.6 104.8,9.2 105.1,9.9 104.3,10.5 103.5,10.6 103.1,11.2 102.6,12.2 101.7,12.6 100.8,12.6 101,13.4 100.1,13.4 100,12.3 99.5,10.8 99.2,10 99.2,9.2 99.9,9.2 100.3,8.3 100.5,7.4 101,6.9 101.6,6.7 102.1,6.2 102.4,6.1 103,5.5 103.4,4.9 103.4,4.2 103.3,3.7 103.4,3.4 103.5,2.8 103.9,2.5 104.2,1.6 104.2,1.3 103.5,1.2 102.6,2 101.4,2.8 101.3,3.3 100.7,3.9 100.6,4.8 100.2,5.3 100.3,6 100.1,6.5 99.7,6.8 99.5,7.3 99,7.9 98.5,8.4 98.3,7.8 98.1,8.3 98.3,9 98.6,9.9 98.5,10.7 98.8,11.4 98.4,12 98.5,13.1 98.1,13.6 97.8,14.8 97.6,16.1 97.2,16.9 96.5,16.4 95.4,15.7 94.8,15.8 94.2,16 94.5,17.3 94.3,18.2 93.5,19.4 93.7,19.7 93.1,19.9 92.4,20.7 92.1,21.2 92,21.7 91.8,22.2 91.4,22.8 90.5,22.8 90.6,22.4 90.3,21.8 89.8,22 89.7,21.9 89.4,22 89,22.1 88.9,21.7 88.2,21.7 87,21.5 87,20.7 86.5,20.2 85.1,19.5 83.9,18.3 83.2,17.7 82.2,17 82.2,16.6 81.7,16.3 80.8,16 80.3,15.9 80,15.1 80.2,13.8 80.3,13 79.9,12.1 79.9,10.4 79.3,10.3 78.9,9.5 79.2,9.2 78.3,8.9 77.9,8.3 77.5,8 76.6,8.9 76.1,10.3 75.7,11.3 75.4,11.8 74.9,12.7 74.6,14 74.4,14.6 73.5,16 73.1,17.9 72.8,19.2 72.8,20.4 72.6,21.4 71.2,20.8 70.5,20.9 69.2,22.1 69.6,22.5 69.3,22.8 68.2,23.7 67.4,23.9 67.1,24.7 66.4,25.4 64.5,25.2 62.9,25.2 61.5,25.1 59.6,25.4 58.5,25.6 57.4,25.7 57,27 56.5,27.1 55.7,27 54.7,26.5 53.5,26.8 52.5,27.6 51.5,27.9 50.9,28.8 50.1,30.1 49.6,30 48.9,30.3 48.6,29.9 48,30 48.2,29.5 48.1,29.3 48.4,28.6 48.8,27.7 49.3,27.5 49.5,27.1 50.2,26.7 50.2,26.3 50.1,25.9 50.2,25.6 50.5,25.3 50.7,25 50.8,24.8 50.7,25.5 51,26 51.3,26.1 51.6,25.8 51.6,25.2 51.4,24.6 51.6,24.2 51.8,24.3 51.8,24 52.6,24.2 53.4,24.2 54,24.1 54.7,24.8 55.4,25.4 56.1,26.1 56.4,26.4 56.5,26.3 56.4,25.9 56.3,25.7 56.4,24.9 56.8,24.2 57.4,23.9 58.1,23.7 58.7,23.6 59.2,23 59.4,22.7 59.8,22.5 59.8,22.3 59.4,21.7 59.3,21.4 58.9,21.1 58.5,20.4 58,20.5 57.8,20.2 57.7,19.7 57.8,19.1 57.7,18.9 57.2,18.9 56.6,18.6 56.5,18.1 56.3,17.9 55.7,17.9 55.3,17.6 55.3,17.2 54.8,16.9 54.2,17 53.6,16.7 53.1,16.7 52.4,16.4 52.2,15.9 52.2,15.6 51.2,15.2 49.6,14.7 48.7,14 48.2,13.9 47.9,14 47.4,13.6 46.7,13.4 45.9,13.3 45.6,13.3 45.4,13 45.1,13 45,12.7 44.5,12.7 44.2,12.6 43.5,12.6 43.2,13.2 43.3,13.8 43.1,14.1 42.9,14.8 42.6,15.2 42.8,15.3 42.7,15.7 42.8,15.9 42.8,16.3 42.7,16.8 42.3,17.1 42.3,17.5 41.8,17.8 41.2,18.7 40.9,19.5 40.2,20.2 39.8,20.3 39.1,21.3 39,22 39.1,22.6 38.5,23.7 38,24.1 37.5,24.3 37.2,24.9 37.2,25.1 36.9,25.6 36.6,25.8 36.3,26.6 35.6,27.4 35.1,28.1 34.6,28.1 34.8,28.6 34.8,29 35,29.4 34.9,29.5 34.6,29.1 34.4,28.3 34.2,27.8 33.9,27.6 33.6,28 33.1,28.4 32.4,29.9 32.3,29.8 32.7,28.7 33.3,27.7 34.1,26.1 34.5,25.6 34.8,25 35.7,23.9 35.5,23.8 35.5,23.1 36.7,22.2 36.9,22 37.2,21 37,20.8 37.1,19.8 37.5,18.6 37.9,18.4 38.4,18 39,16.8 39.3,15.9 39.8,15.4 41.2,14.5 41.7,13.9 42.3,13.3 42.6,13 43.1,12.7 43.3,12.4 43.3,12 42.7,11.7 43.1,11.5 43.5,11.3 43.7,10.9 44.1,10.4 44.6,10.4 45.6,10.7 46.6,10.8 47.5,11.1 48,11.2 48.4,11.4 48.9,11.4 49.3,11.4 49.7,11.6 50.3,11.7 50.7,12 51.1,12 51.1,11.7 51,11.2 51,10.6 50.8,10.3 50.6,9.2 50.1,8.1 49.5,6.8 48.6,5.3 47.7,4.2 46.6,2.9 45.6,2 44.1,1.1 43.1,0.3 42,-0.9 41.8,-1.4 41.6,-1.7 40.9,-2.1 40.6,-2.5 40.3,-2.6 40.1,-3.3 39.8,-3.7 39.6,-4.3 39.2,-4.7 38.7,-5.9 38.8,-6.5 39.4,-6.8 39.5,-7.1 39.2,-7.7 39.3,-8 39.2,-8.5 39.5,-9.1 40,-10.1 40.3,-10.3 40.5,-10.8 40.4,-11.8 40.6,-12.6 40.6,-14.2 40.8,-14.7 40.5,-15.4 40.1,-16.1 39.5,-16.7 38.5,-17.1 37.4,-17.6 36.3,-18.7 35.9,-18.8 35.2,-19.6 34.8,-19.8 34.7,-20.5 35.2,-21.3 35.4,-21.8 35.4,-22.1 35.6,-22.1 35.5,-23.1 35.4,-23.5 35.6,-23.7 35.5,-24.1 35,-24.5 34.2,-24.8 33,-25.4 32.6,-25.7 32.7,-26.1 32.9,-26.2 32.8,-26.7 32.6,-27.5 32.5,-28.3 32.2,-28.8 31.5,-29.3 31.3,-29.4 30.9,-29.9 30.6,-30.4 30.1,-31.1 28.9,-32.2 28.2,-32.8 27.5,-33.2 26.4,-33.6 25.9,-33.7 25.8,-33.9 25.2,-33.8 24.7,-34 23.6,-33.8 23,-33.9 22.6,-33.9 21.5,-34.3 20.7,-34.4 20.1,-34.8 19.6,-34.8 19.2,-34.5 18.9,-34.4 18.4,-34 18.4,-34.1 18.2,-33.9 18.3,-33.3 17.9,-32.6 18.2,-32.4 18.2,-31.7 17.6,-30.7 17.1,-29.9 16.3,-28.6 15.6,-27.8 15.2,-27.1 15,-26.1 14.7,-25.4 14.4,-23.9 14.4,-22.7 14.3,-22.1 13.9,-21.7 13.4,-20.9 12.8,-19.7 12.6,-19 11.8,-18.1 11.7,-17.3 11.6,-16.7 11.8,-15.8 12.1,-14.9 12.2,-14.4 12.5,-13.5 12.7,-13.1 13.3,-12.5 13.6,-12 13.7,-11.3 13.7,-10.7 13.4,-10.4 13.1,-9.8 12.9,-9.2 12.9,-9 13.2,-8.6 12.9,-7.6 12.7,-6.9 12.2,-6.3 12.3,-6.1 12.2,-5.8 11.9,-5 11.1,-4 10.1,-3 9.4,-2.1 8.8,-1.1 8.8,-0.8 9,-0.5 9.3,0.3 9.5,1 9.3,1.2 9.6,2.3 9.8,3.1 9.4,3.7 8.9,3.9 8.7,4.4 8.5,4.5 8.5,4.8 7.5,4.4 7.1,4.5 6.7,4.2 5.9,4.3 5.4,4.9 5,5.6 4.3,6.3 3.6,6.3 2.7,6.3 1.9,6.1 1.1,5.9 -0.5,5.3 -1.1,5 -2,4.7 -2.9,5 -3.3,5 -4,5.2 -4.6,5.2 -5.8,5 -6.5,4.7 -7.5,4.3 -7.7,4.4 -8,4.4 -9,4.8 -9.9,5.6 -10.8,6.1 -11.4,6.8 -11.7,6.9 -12.4,7.3 -12.9,7.8 -13.1,8.2 -13.2,8.9 -13.7,9.5 -14.1,9.9 -14.3,10 -14.6,10.2 -14.7,10.7 -14.8,10.9 -15.1,11 -15.7,11.5 -16.1,11.5 -16.3,11.8 -16.3,12 -16.6,12.2 -16.7,12.4 -16.8,13.2 -16.7,13.6 -17.1,14.4 -17.6,14.7 -17.2,14.9 -16.7,15.6 -16.5,16.1 -16.6,16.7 -16.3,17.2 -16.1,18.1 -16.3,19.1 -16.4,19.6 -16.3,20.1 -16.5,20.6 -17.1,21 -17,21.4 -17,21.9 -16.6,22.2 -16.3,22.7 -16.3,23 -16,23.7 -15.4,24.4 -15.1,24.5 -14.8,25.1 -14.8,25.6 -14.4,26.3 -13.8,26.6 -13.1,27.6 -12.6,28 -11.7,28.1 -10.9,28.8 -10.4,29.1 -9.6,29.9 -9.8,31.2 -9.4,32 -9.3,32.6 -8.7,33.2 -7.7,33.7 -6.9,34.1 -6.2,35.1 -5.9,35.8 -5.2,35.8 -4.6,35.3 -3.6,35.4 -2.6,35.2 -2.2,35.2 -1.2,35.7 -0.1,35.9 0.5,36.3 1.5,36.6 3.2,36.8 4.8,36.9 5.3,36.7 6.3,37.1 7.3,37.1 7.7,36.9 8.4,36.9 9.5,37.4 10.2,37.2 10.2,36.7 11,37.1 11.1,36.9 10.6,36.4 10.6,35.9 10.9,35.7 10.8,34.8 10.2,34.3 10.3,33.8 10.9,33.8 11.1,33.3 11.5,33.1 12.7,32.8 13.1,32.9 13.9,32.7 15.2,32.3 15.7,31.4 16.6,31.2 18,30.8 19.1,30.3 19.6,30.5 20.1,31 19.8,31.8 20.1,32.2 20.9,32.7 21.5,32.8 22.9,32.6 23.2,32.2 23.6,32.2 23.9,32 24.9,31.9 25.2,31.6 26.5,31.6 27.5,31.3 28.4,31 28.9,30.9 29.7,31.2 30.1,31.5 31,31.6 31.7,31.4 32,30.9 32.2,31.3 33,31 33.8,31 34.3,31.2 34.6,31.5 34.5,31.6 34.8,32.1 35,32.8 35.1,33.1 35.5,33.9 36,34.6 35.9,35.4 36.1,35.8 35.8,36.3 36.2,36.7 35.6,36.6 34.7,36.8 34,36.2 32.5,36.1 31.7,36.6 30.6,36.7 30.4,36.3 29.7,36.1 28.7,36.7 27.6,36.7 27,37.7 26.3,38.2 26.8,39 26.2,39.5 27.3,40.4 28.8,40.5 29.2,41.2 31.1,41.1 32.3,41.7 33.5,42 35.2,42 36.9,41.3 38.3,40.9 39.5,41.1 40.4,41 41.6,41.5 41.7,42 41.5,42.6 40.9,43 40.3,43.1 40,43.4 38.7,44.3 37.5,44.7 36.7,45.2 37.4,45.4 38.2,46.2 37.7,46.6 39.1,47 39.1,47.3 38.2,47.1 37.4,47 36.8,46.7 35.8,46.6 35,46.3 35,45.7 35.5,45.4 36.5,45.5 36.3,45.1 35.2,44.9 33.9,44.4 33.3,44.6 33.5,45 32.5,45.3 32.6,45.5 33.6,45.9 33.3,46.1 31.7,46.3 31.7,46.7 30.7,46.6 30.4,46 29.6,45.3 29.6,45 29.1,44.8 28.8,44.9 28.6,43.7 28,43.3 27.7,42.6 28,42 28.1,41.6 29,41.3 28.8,41.1 27.6,41 27.2,40.7 26.4,40.2 26,40.6 26.1,40.8 25.4,40.9 24.9,40.9 23.7,40.7 24.4,40.1 23.9,40 23.3,40 22.8,40.5 22.6,40.3 22.9,39.7 23.4,39.2 23,39 23.5,38.5 24,38.2 24,37.7 23.1,37.9 23.4,37.4 22.8,37.3 23.2,36.4 22.5,36.4 21.7,36.8 21.3,37.6 21.1,38.3 20.7,38.8 20.2,39.3 20.2,39.6 20,39.7 20,39.9 19.4,40.3 19.3,40.7 19.4,41.4 19.5,41.7 19.4,41.9 19.2,42 18.9,42.3 18.4,42.5 17.5,42.8 16.9,43.2 16,43.5 15.2,44.2 15.4,44.3 14.9,44.7 14.9,45.1 14.3,45.2 14,44.8 13.7,45.1 13.7,45.5 13.9,45.6 13.1,45.7 12.3,45.4 12.4,44.9 12.3,44.6 12.6,44.1 13.5,43.6 14,42.8 15.1,42 15.9,42 16.2,41.7 15.9,41.5 16.8,41.2 17.5,40.9 18.4,40.4 18.5,40.2 18.3,39.8 17.7,40.3 16.9,40.4 16.5,39.8 17.2,39.4 17.1,38.9 16.6,38.8 16.1,38 15.7,37.9 15.7,38.2 15.9,38.8 16.1,39 15.7,39.5 15.4,40 15,40.2 14.7,40.6 14.1,40.8 13.6,41.2 12.9,41.3 12.1,41.7 11.2,42.4 10.5,42.9 10.2,43.9 9.7,44 8.9,44.4 8.4,44.2 7.8,43.8 7.4,43.7 6.5,43.1 4.6,43.4 3.1,43.1 3,42.5 3,41.9 2.1,41.2 0.8,41 0.7,40.7 0.1,40.1 -0.3,39.3 0.1,38.7 -0.5,38.3 -0.7,37.6 -1.4,37.4 -2.1,36.7 -3.4,36.7 -4.4,36.7 -5,36.3 -5.4,35.9 -5.9,36 -6.2,36.4 -6.5,36.9 -7.5,37.1 -7.9,36.8 -8.4,37 -8.9,36.9 -8.7,37.7 -8.8,38.3 -9.3,38.4 -9.5,38.7 -9.4,39.4 -9,39.8 -9,40.2 -8.8,40.8 -8.8,41.2 -9,41.5 -9,41.9 -9,42.6 -9.4,43 -8,43.7 -6.8,43.6 -5.4,43.6 -4.3,43.4 -3.5,43.5 -1.9,43.4 -1.4,44 -1.2,46 -2.2,47.1 -3,47.6 -4.5,48 -4.6,48.7 -3.3,48.9 -1.6,48.6 -1.9,49.8 -1,49.3 1.3,50.1 1.6,50.9 2.5,51.1 3.3,51.3 3.8,51.6 4.7,53.1 6.1,53.5 6.9,53.5 7.1,53.7 7.9,53.7 8.1,53.5 8.8,54 8.6,54.4 8.5,55 8.1,55.5 8.1,56.5 8.3,56.8 8.5,57.1 9.4,57.2 9.8,57.4 10.6,57.7 10.5,57.2 10.3,56.9 10.4,56.6 10.9,56.5 10.7,56.1 10.4,56.2 9.6,55.5 9.9,55 9.9,54.6 10.9,54.4 10.9,54 12,54.2 12.5,54.5 13.6,54.1 14.1,53.8 14.8,54.1 16.4,54.5 17.6,54.9 18.6,54.7 18.7,54.4 19.7,54.4 19.9,54.9 21.3,55.2 21.1,56 21.1,56.8 21.6,57.4 22.5,57.8 23.3,57 24.1,57 24.3,57.8 24.4,58.4 24.1,58.3 23.4,58.6 23.3,59.2 24.6,59.5 25.9,59.6 26.9,59.4 28,59.5 29.1,60 28.1,60.5 26.3,60.4 24.5,60.1 22.9,59.8 22.3,60.4 21.3,60.7 21.5,61.7 21.1,62.6 21.5,63.2 22.4,63.8 24.7,64.9 25.4,65.1 25.3,65.5 23.9,66 22.2,65.7 21.2,65 21.4,64.4 19.8,63.6 17.8,62.7 17.1,61.3 17.8,60.6 18.8,60.1 17.9,59 16.8,58.7 16.4,57 15.9,56.1 14.7,56.2 14.1,55.4 12.9,55.4 12.6,56.3 11.8,57.4 11,58.9 10.4,59.5 8.4,58.3 7.1,58.1 5.7,58.6 5.3,59.7 5,62 5.9,62.6 8.6,63.5 10.5,64.5 12.4,65.9 14.8,67.8 16.4,68.6 19.2,69.8 21.4,70.3 23,70.2 24.5,71 26.4,71 28.2,71.2 31.3,70.5 30,70.2 31.1,69.6 32.1,69.9 33.8,69.3 36.5,69.1 40.3,67.9 41.1,67.5 41.1,66.8 40,66.3 38.4,66 33.9,66.8 33.2,66.6 34.8,65.9 34.9,64.4 36.2,64.1 37,63.9 37.1,64.3 36.5,64.8 37.2,65.1 39.6,64.5 40.4,64.8 39.8,65.5 42.1,66.5 43,66.4 44,66.1 44.5,66.8 43.7,67.4 44.2,68 43.5,68.6 46.3,68.2 46.8,67.7 45.6,67.6 45.6,67 46.3,66.7 47.9,66.9 48.1,67.5 50.2,68 53.7,68.9 54.5,68.8 53.5,68.2 54.7,68.1 55.4,68.4 57.3,68.5 58.8,68.9 59.9,68.3 61.1,68.9 60,69.5 60.6,69.9 63.5,69.5 64.9,69.2 68.5,68.1 69.2,68.6 68.2,69.1 68.1,69.4 66.9,69.5 67.3,69.9 66.7,70.7 66.7,71 68.5,71.9 69.2,72.8 69.9,73 72.6,72.8 72.8,72.2 71.8,71.4 72.5,71.1 72.8,70.4 72.6,69 73.7,68.4 73.2,67.7 71.3,66.3 72.4,66.2 72.8,66.5 73.9,66.8 74.2,67.3 75.1,67.8 74.5,68.3 74.9,69 73.8,69.1 73.6,69.6 74.4,70.6 73.1,71.4 74.9,72.1 74.7,72.8 75.2,72.9 75.7,72.3 75.3,71.3 76.4,71.2 75.9,71.9 77.6,72.3 79.7,72.3 81.5,71.7 80.6,72.6 80.5,73.6 82.3,73.9 84.7,73.8 86.8,73.9 86,74.5 87.2,75.1 88.3,75.1 90.3,75.6 92.9,75.8 93.2,76 95.9,76.1 96.7,75.9 98.9,76.4 100.8,76.4 101,76.9 102,77.3 104.4,77.7 106.1,77.4 104.7,77.1 107,77 107.2,76.5 108.2,76.7 111.1,76.7 113.3,76.2 114.1,75.8 113.9,75.3 112.8,75 110.2,74.5 109.4,74.2 110.6,74 112.1,73.8 113,74 113.5,73.3 114,73.6 115.6,73.8 118.8,73.6 119,73.1 123.2,73 123.3,73.7 125.4,73.6 127,73.6 128.6,73 129.1,72.4 128.5,72 129.7,71.2 131.3,70.8 132.3,71.8 133.9,71.4 135.6,71.7 137.5,71.3 138.2,71.6 139.9,71.5 139.1,72.4 140.5,72.8 149.5,72.2 150.4,71.6 153,70.8 157,71 159,70.9 159.8,70.5 159.7,69.7 160.9,69.4 162.3,69.6 164.1,69.7 165.9,69.5 167.8,69.6 169.6,68.7 170.8,69 170,69.7 170.5,70.1 173.6,69.8 175.7,69.9 178.6,69.4 -180,69|-95.6,69.1 -96.3,68.8 -97.6,69.1 -98.4,69 -99.8,69.4 -98.9,69.7 -98.2,70.1 -97.2,69.9 -96.6,69.7 -96.3,69.5 -95.6,69.1|-180,71.5 180,70.8 178.9,70.8 178.7,71.1 -180,71.5|-180,71.5 -179.9,71.6 -179,71.6 -177.6,71.3 -177.7,71.1 -178.7,70.9 -180,70.8 -180,71.5|-90.5,69.5 -90.5,68.5 -89.2,69.3 -88,68.6 -88.3,67.9 -87.3,67.2 -86.3,67.9 -85.6,68.8 -85.5,69.9 -84.1,69.8 -82.6,69.7 -81.3,69.2 -81.2,68.7 -82,68.1 -81.3,67.6 -81.4,67.1 -83.3,66.4 -84.7,66.3 -85.8,66.6 -86.1,66.1 -87,65.2 -87.3,64.8 -88.5,64.1 -89.9,64 -90.7,63.6 -90.8,63 -91.9,62.8 -93.2,62 -94.2,60.9 -94.6,60.1 -94.7,58.9 -93.2,58.8 -92.8,57.8 -92.3,57.1 -90.9,57.3 -89,56.9 -88,56.5 -87.3,56 -86.1,55.7 -85,55.3 -83.4,55.2 -82.3,55.1 -82.4,54.3 -82.1,53.3 -81.4,52.2 -79.9,51.2 -79.1,51.5 -78.6,52.6 -79.1,54.1 -79.8,54.7 -78.2,55.1 -77.1,55.8 -76.5,56.5 -76.6,57.2 -77.3,58.1 -78.5,58.8 -77.3,59.9 -77.8,60.8 -78.1,62.3 -77.4,62.6 -75.7,62.3 -74.7,62.2 -73.8,62.4 -72.9,62.1 -71.7,61.5 -71.4,61.1 -69.6,61.1 -69.6,60.2 -69.3,59 -68.4,58.8 -67.7,58.2 -66.2,58.8 -65.2,59.9 -64.6,60.3 -63.8,59.4 -62.5,58.2 -61.4,57 -61.8,56.3 -60.5,55.8 -59.6,55.2 -58,54.9 -57.3,54.6 -56.9,53.8 -56.2,53.6 -55.8,53.3 -55.7,52.1 -56.4,51.8 -57.1,51.4 -58.8,51.1 -60,50.2 -61.7,50.1 -63.9,50.3 -65.4,50.3 -66.4,50.2 -67.2,49.5 -68.5,49.1 -70,47.7 -71.1,46.8 -70.3,47 -68.7,48.3 -66.6,49.1 -65.1,49.2 -64.2,48.7 -65.1,48.1 -64.8,47 -64.5,46.2 -63.2,45.7 -61.5,45.9 -60.5,47 -60.5,46.3 -59.8,45.9 -61,45.3 -63.3,44.7 -64.2,44.3 -65.4,43.5 -66.1,43.6 -66.2,44.5 -64.4,45.3 -66,45.3 -67.1,45.1 -67,44.8 -68,44.3 -69.1,44 -70.1,43.7 -70.7,43 -70.8,42.9 -70.8,42.3 -70.5,41.8 -70.1,41.8 -70.2,42.1 -69.9,41.9 -70,41.6 -70.6,41.5 -71.1,41.5 -71.9,41.3 -72.3,41.3 -72.9,41.2 -73.7,40.9 -72.2,41.1 -71.9,40.9 -73.3,40.6 -74,40.6 -74,40.8 -74.3,40.5 -74,40.4 -74.2,39.7 -74.9,38.9 -75,39.2 -75.2,39.2 -75.5,39.5 -75.3,39 -75.1,38.8 -75.1,38.4 -75.4,38 -75.9,37.2 -76,37.3 -75.7,37.9 -76.2,38.3 -76.4,39.1 -76.5,38.7 -76.3,38.1 -77,38.2 -76.3,37.9 -76.3,37 -76,36.9 -75.9,36.6 -75.7,35.6 -76.4,34.8 -77.4,34.5 -78.1,33.9 -78.6,33.9 -79.1,33.5 -79.2,33.2 -80.3,32.5 -80.9,32 -81.3,31.4 -81.5,30.7 -81.3,30 -81,29.2 -80.5,28.5 -80.5,28 -80.1,26.9 -80.1,26.2 -80.1,25.8 -80.4,25.2 -80.7,25.1 -81.2,25.2 -81.3,25.6 -81.7,25.9 -82.2,26.7 -82.7,27.5 -82.9,27.9 -82.7,28.6 -82.9,29.1 -83.7,29.9 -84.1,30.1 -85.1,29.6 -85.3,29.7 -85.8,30.2 -86.4,30.4 -87.5,30.3 -88.4,30.4 -89.2,30.3 -89.6,30.2 -89.4,29.9 -89.4,29.5 -89.2,29.3 -89.4,29.2 -89.8,29.3 -90.2,29.1 -90.9,29.1 -91.6,29.7 -92.5,29.6 -93.2,29.8 -93.8,29.7 -94.7,29.5 -95.6,28.7 -96.6,28.3 -97.1,27.8 -97.4,27.4 -97.4,26.7 -97.3,26.2 -97.1,25.9 -97.5,25 -97.7,24.3 -97.8,22.9 -97.9,22.4 -97.7,21.9 -97.4,21.4 -97.2,20.6 -96.5,19.9 -96.3,19.3 -95.9,18.8 -94.8,18.6 -94.4,18.1 -93.5,18.4 -92.8,18.5 -92,18.7 -91.4,18.9 -90.8,19.3 -90.5,19.9 -90.5,20.7 -90.3,21 -89.6,21.3 -88.5,21.5 -87.7,21.5 -87.1,21.5 -86.8,21.3 -86.8,20.8 -87.4,20.3 -87.6,19.6 -87.4,19.5 -87.6,19 -87.8,18.3 -88.1,18.5 -88.3,18.5 -88.3,18.4 -88.1,18.3 -88.1,18.1 -88.3,17.6 -88.2,17.5 -88.3,17.1 -88.2,17 -88.4,16.5 -88.6,16.3 -88.7,16.2 -88.9,15.9 -88.6,15.7 -88.5,15.9 -88.2,15.7 -88.1,15.7 -87.9,15.9 -87.6,15.9 -87.5,15.8 -87.4,15.8 -86.9,15.8 -86.4,15.8 -86.1,15.9 -86,16 -85.7,16 -85.4,15.9 -85.2,15.9 -85,16 -84.5,15.9 -84.4,15.8 -84.1,15.6 -83.8,15.4 -83.4,15.3 -83.1,15 -83.2,14.9 -83.3,14.7 -83.2,14.3 -83.4,14 -83.5,13.6 -83.6,13.1 -83.5,12.9 -83.5,12.4 -83.6,12.3 -83.7,11.9 -83.7,11.6 -83.9,11.4 -83.8,11.1 -83.7,10.9 -83.4,10.4 -83,10 -82.5,9.6 -82.2,9.2 -82.2,9 -81.8,9 -81.7,9 -81.4,8.8 -80.9,8.9 -80.5,9.1 -79.9,9.3 -79.6,9.6 -79,9.6 -79.1,9.5 -78.5,9.4 -78.1,9.2 -77.7,8.9 -77.4,8.7 -76.8,8.6 -76.1,9.3 -75.7,9.4 -75.7,9.8 -75.5,10.6 -74.9,11.1 -74.3,11.1 -74.2,11.3 -73.4,11.2 -72.6,11.7 -72.2,12 -71.8,12.4 -71.4,12.4 -71.1,12.1 -71.3,11.8 -71.4,11.5 -71.9,11.4 -71.6,11 -71.6,10.4 -72.1,9.9 -71.7,9.1 -71.3,9.1 -71,9.9 -71.4,10.2 -71.4,11 -70.2,11.4 -70.3,11.8 -69.9,12.2 -69.6,11.5 -68.9,11.4 -68.2,10.9 -68.2,10.6 -67.3,10.5 -66.2,10.6 -65.7,10.2 -64.9,10.1 -64.3,10.4 -64.3,10.6 -63.1,10.7 -61.9,10.7 -62.7,10.4 -62.4,9.9 -61.6,9.9 -60.8,9.4 -60.7,8.6 -60.2,8.6 -59.8,8.4 -59.1,8 -58.5,7.3 -58.5,6.8 -58.1,6.8 -57.5,6.3 -57.1,6 -55.9,5.8 -55.8,6 -55,6 -54,5.8 -53.6,5.6 -52.9,5.4 -51.8,4.6 -51.7,4.2 -51.3,4.2 -51.1,3.6 -50.5,1.9 -50,1.7 -49.9,1 -50.7,0.2 -50.4,-0.1 -48.6,-0.2 -48.6,-1.2 -47.8,-0.6 -46.6,-0.9 -44.9,-1.6 -44.4,-2.1 -44.6,-2.7 -43.4,-2.4 -41.5,-2.9 -40,-2.9 -38.5,-3.7 -37.2,-4.8 -36.5,-5.1 -35.6,-5.1 -35.2,-5.5 -34.9,-6.7 -34.7,-7.3 -35.1,-9 -35.6,-9.6 -37,-11 -37.7,-12.2 -38.4,-13 -38.7,-13.1 -39,-13.8 -38.9,-15.7 -39.2,-17.2 -39.3,-17.9 -39.6,-18.3 -39.8,-19.6 -40.8,-20.9 -40.9,-21.9 -41.8,-22.4 -42,-23 -43.1,-23 -44.6,-23.4 -45.4,-23.8 -46.5,-24.1 -47.6,-24.9 -48.5,-25.9 -48.6,-26.6 -48.5,-27.2 -48.7,-28.2 -48.9,-28.7 -49.6,-29.2 -50.7,-31 -51.6,-31.8 -52.3,-32.2 -52.7,-33.2 -53.4,-33.8 -53.8,-34.4 -54.9,-35 -55.7,-34.8 -56.2,-34.9 -57.1,-34.4 -57.8,-34.5 -58.4,-33.9 -58.5,-34.4 -57.2,-35.3 -57.4,-36 -56.7,-36.4 -56.8,-36.9 -57.7,-38.2 -59.2,-38.7 -61.2,-38.9 -62.3,-38.8 -62.1,-39.4 -62.3,-40.2 -62.1,-40.7 -62.7,-41 -63.8,-41.2 -64.7,-40.8 -65.1,-41.1 -65,-42.1 -64.3,-42.4 -63.8,-42 -63.5,-42.6 -64.4,-42.9 -65.2,-43.5 -65.3,-44.5 -65.6,-45 -66.5,-45 -67.3,-45.6 -67.6,-46.3 -66.6,-47 -65.6,-47.2 -66,-48.1 -67.2,-48.7 -67.8,-49.9 -68.7,-50.3 -69.1,-50.7 -68.8,-51.8 -68.2,-52.4 -68.6,-52.3 -69.5,-52.3 -69.9,-52.5 -70.8,-52.9 -71,-53.8 -71.4,-53.9 -72.6,-53.5 -73.7,-52.8 -74.9,-52.3 -75.3,-51.6 -75,-51 -75.5,-50.4 -75.6,-48.7 -75.2,-47.7 -74.1,-46.9 -75.6,-46.6 -74.7,-45.8 -74.4,-44.1 -73.2,-44.5 -72.7,-42.4 -73.4,-42.1 -73.7,-43.4 -74.3,-43.2 -74,-41.8 -73.7,-39.9 -73.2,-39.3 -73.5,-38.3 -73.6,-37.2 -73.2,-37.1 -72.6,-35.5 -71.9,-33.9 -71.4,-32.4 -71.7,-30.9 -71.4,-30.1 -71.5,-28.9 -70.9,-27.6 -70.7,-25.7 -70.4,-23.6 -70.1,-21.4 -70.2,-19.8 -70.4,-18.3 -71.4,-17.8 -71.5,-17.4 -73.4,-16.4 -75.2,-15.3 -76,-14.6 -76.4,-13.8 -76.3,-13.5 -77.1,-12.2 -78.1,-10.4 -79,-8.4 -79.4,-7.9 -79.8,-7.2 -80.5,-6.5 -81.3,-6.1 -80.9,-5.7 -81.4,-4.7 -81.1,-4 -80.3,-3.4 -79.8,-2.7 -80,-2.2 -80.4,-2.7 -81,-2.2 -80.8,-2 -80.9,-1.1 -80.6,-0.9 -80.4,-0.3 -80,0.4 -80.1,0.8 -79.5,1 -78.9,1.4 -79,1.7 -78.6,1.8 -78.7,2.3 -78.4,2.6 -77.9,2.7 -77.5,3.3 -77.1,3.8 -77.5,4.1 -77.3,4.7 -77.5,5.6 -77.3,5.8 -77.5,6.7 -77.9,7.2 -78.2,7.5 -78.4,8.1 -78.2,8.3 -78.4,8.4 -78.6,8.7 -79.1,9 -79.6,8.9 -79.8,8.6 -80.2,8.3 -80.4,8.3 -80.5,8.1 -80,7.5 -80.3,7.4 -80.4,7.3 -80.9,7.2 -81.1,7.8 -81.2,7.6 -81.5,7.7 -81.7,8.1 -82.1,8.2 -82.4,8.3 -82.8,8.3 -82.8,8.1 -83,8.2 -83.5,8.4 -83.7,8.7 -83.6,8.8 -83.6,9.1 -83.9,9.3 -84.3,9.5 -84.6,9.6 -84.7,9.9 -85,10.1 -84.9,9.8 -85.1,9.6 -85.3,9.8 -85.7,9.9 -85.8,10.1 -85.8,10.4 -85.7,10.8 -85.9,10.9 -85.7,11.1 -86.1,11.4 -86.5,11.8 -86.7,12.1 -87.2,12.5 -87.7,12.9 -87.6,13.1 -87.4,12.9 -87.3,13 -87.5,13.3 -87.8,13.4 -87.9,13.1 -88.5,13.2 -88.8,13.3 -89.3,13.5 -89.8,13.5 -90.1,13.7 -90.6,13.9 -91.2,13.9 -91.7,14.1 -92.2,14.5 -93.4,15.6 -93.9,15.9 -94.7,16.2 -95.3,16.1 -96.1,15.8 -96.6,15.7 -97.3,15.9 -98,16.1 -98.9,16.6 -99.7,16.7 -100.8,17.2 -101.7,17.6 -101.9,17.9 -102.5,18 -103.5,18.3 -103.9,18.7 -105,19.3 -105.5,19.9 -105.7,20.4 -105.4,20.5 -105.5,20.8 -105.3,21.1 -105.3,21.4 -105.6,21.9 -105.7,22.3 -106,22.8 -106.9,23.8 -107.9,24.5 -108.4,25.2 -109.3,25.6 -109.4,25.8 -109.3,26.4 -109.8,26.7 -110.4,27.2 -110.6,27.9 -111.2,27.9 -111.8,28.5 -112.2,29 -112.3,29.3 -112.8,30 -113.2,30.8 -113.1,31.2 -113.9,31.6 -114.2,31.5 -114.8,31.8 -114.9,31.4 -114.8,30.9 -114.7,30.2 -114.3,29.8 -113.6,29.1 -113.4,28.8 -113.3,28.8 -113.1,28.4 -113,28.4 -112.8,27.8 -112.5,27.5 -112.2,27.2 -111.6,26.7 -111.3,25.7 -111,25.3 -110.7,24.8 -110.7,24.3 -110.2,24.3 -109.8,23.8 -109.4,23.4 -109.4,23.2 -109.9,22.8 -110,22.8 -110.3,23.4 -111,24 -111.7,24.5 -112.2,24.7 -112.2,25.5 -112.3,26 -112.8,26.3 -113.5,26.8 -113.6,26.6 -113.8,26.9 -114.5,27.1 -115.1,27.7 -115,27.8 -114.6,27.7 -114.2,28.1 -114.2,28.6 -114.9,29.3 -115.5,29.6 -115.9,30.2 -116.3,30.8 -116.7,31.6 -117.1,32.5 -117.3,33 -117.9,33.6 -118.4,33.7 -118.5,34 -119.1,34.1 -119.4,34.3 -120.4,34.4 -120.6,34.6 -120.7,35.2 -121.7,36.2 -122.5,37.6 -122.5,37.8 -123,38.1 -123.7,39 -123.9,39.8 -124.4,40.3 -124.2,41.1 -124.2,42 -124.5,42.8 -124.1,43.7 -123.9,45.5 -124.1,46.9 -124.4,47.7 -124.7,48.2 -124.6,48.4 -123.1,48 -122.6,47.1 -122.3,47.4 -122.5,48.2 -122.8,49 -123,49 -124.9,50 -125.6,50.4 -127.4,50.8 -128,51.7 -127.8,52.3 -129.1,52.8 -129.3,53.6 -130.5,54.3 -130.5,54.8 -131.1,55.2 -132,55.5 -132.2,56.4 -133.5,57.2 -134.1,58.1 -135,58.2 -136.6,58.2 -137.8,58.5 -139.9,59.5 -140.8,59.7 -142.6,60.1 -144,60 -145.9,60.5 -147.1,60.9 -148.2,60.7 -148,60 -148.6,59.9 -149.7,59.7 -150.6,59.4 -151.7,59.2 -151.9,59.7 -151.4,60.7 -150.3,61 -150.6,61.3 -151.9,60.7 -152.6,60.1 -154,59.4 -153.3,58.9 -154.2,58.1 -155.3,57.7 -156.3,57.4 -156.6,57 -158.1,56.5 -158.4,56 -159.6,55.6 -160.3,55.6 -161.2,55.4 -162.2,55 -163.1,54.7 -164.8,54.4 -164.9,54.6 -163.8,55 -162.9,55.3 -161.8,55.9 -160.6,56 -160.1,56.4 -158.7,57 -158.5,57.2 -157.7,57.6 -157.6,58.3 -157,58.9 -158.2,58.6 -158.5,58.8 -159.1,58.4 -159.7,58.9 -160,58.6 -160.4,59.1 -161.4,58.7 -162,58.7 -162.1,59.3 -161.9,59.6 -162.5,60 -163.8,59.8 -164.7,60.3 -165.3,60.5 -165.4,61.1 -166.1,61.5 -165.7,62.1 -164.9,62.6 -164.6,63.1 -163.8,63.2 -163.1,63.1 -162.3,63.5 -161.5,63.5 -160.8,63.8 -161,64.2 -161.5,64.4 -160.8,64.8 -161.4,64.8 -162.5,64.6 -162.8,64.3 -163.5,64.6 -165,64.4 -166.4,64.7 -166.8,65.1 -168.1,65.7 -166.7,66.1 -164.5,66.6 -163.7,66.6 -163.8,66.1 -161.7,66.1 -162.5,66.7 -163.7,67.1 -164.4,67.6 -165.4,68 -166.8,68.4 -166.2,68.9 -164.4,68.9 -163.2,69.4 -162.9,69.9 -161.9,70.3 -160.9,70.4 -159,70.9 -158.1,70.8 -156.6,71.4 -155.1,71.1 -154.3,70.7 -153.9,70.9 -152.2,70.8 -152.3,70.6 -150.7,70.4 -149.7,70.5 -147.6,70.2 -145.7,70.1 -144.9,70 -143.6,70.2 -142.1,69.9 -141,69.7 -139.1,69.5 -137.5,69 -136.5,68.9 -135.6,69.3 -134.4,69.6 -132.9,69.5 -131.4,69.9 -129.8,70.2 -129.1,69.8 -128.4,70 -128.1,70.5 -127.4,70.4 -125.8,69.5 -124.4,70.2 -124.3,69.4 -123.1,69.6 -122.7,69.9 -121.5,69.8 -119.9,69.4 -117.6,69 -116.2,68.8 -115.2,68.9 -113.9,68.4 -115.3,67.9 -113.5,67.7 -110.8,67.8 -109.9,68 -108.9,67.4 -107.8,67.9 -108.8,68.3 -108.2,68.7 -107,68.7 -106.1,68.8 -105.3,68.6 -104.3,68 -103.2,68.1 -101.5,67.6 -99.9,67.8 -98.4,67.8 -98.6,68.4 -97.7,68.6 -96.1,68.2 -96.1,67.3 -95.5,68.1 -94.7,68.1 -94.2,69.1 -95.3,69.7 -96.5,70.1 -96.4,71.2 -95.2,71.9 -93.9,71.8 -92.9,71.3 -91.5,70.2 -92.4,69.7 -90.5,69.5|-114.2,73.1 -114.7,72.7 -112.4,73 -111.1,72.5 -109.9,73 -109,72.6 -108.2,71.7 -107.7,72.1 -108.4,73.1 -107.5,73.2 -106.5,73.1 -105.4,72.7 -104.8,71.7 -104.5,71 -102.8,70.5 -101,70 -101.1,69.6 -102.7,69.5 -102.1,69.1 -102.4,68.8 -104.2,68.9 -106,69.2 -107.1,69.1 -109,68.8 -112,68.6 -113.3,68.5 -113.9,69 -115.2,69.3 -116.1,69.2 -117.3,70 -116.7,70.1 -115.1,70.2 -113.7,70.2 -112.4,70.4 -114.3,70.6 -116.5,70.5 -117.9,70.5 -118.4,70.9 -116.1,71.3 -117.7,71.3 -119.4,71.6 -118.6,72.3 -117.9,72.7 -115.2,73.3 -114.2,73.1|-104.5,73.4 -105.4,72.8 -106.9,73.5 -106.6,73.6 -105.3,73.6 -104.5,73.4|-76.3,73.1 -76.3,72.8 -77.3,72.9 -78.4,72.9 -79.5,72.7 -79.8,72.8 -80.9,73.3 -80.8,73.7 -80.4,73.8 -78.1,73.7 -76.3,73.1|-86.6,73.2 -85.8,72.5 -84.9,73.3 -82.3,73.8 -80.6,72.7 -80.8,72.1 -78.8,72.4 -77.8,72.8 -75.6,72.2 -74.2,71.8 -74.1,71.3 -72.2,71.6 -71.2,70.9 -68.8,70.5 -67.9,70.1 -67,69.2 -68.8,68.7 -66.5,68.1 -64.9,67.8 -63.4,66.9 -61.9,66.9 -62.2,66.2 -63.9,65 -65.1,65.4 -66.7,66.4 -68,66.3 -68.1,65.7 -67.1,65.1 -65.7,64.6 -65.3,64.4 -64.7,63.4 -65,62.7 -66.3,62.9 -68.8,63.7 -67.4,62.9 -66.3,62.3 -66.2,61.9 -68.9,62.3 -71,62.9 -72.2,63.4 -71.9,63.7 -73.4,64.2 -74.8,64.7 -74.8,64.4 -77.7,64.2 -78.6,64.6 -77.9,65.3 -76,65.3 -74,65.5 -74.3,65.8 -73.9,66.3 -72.7,67.3 -72.9,67.7 -73.3,68.1 -74.8,68.6 -76.9,68.9 -76.2,69.1 -77.3,69.8 -78.2,69.8 -79,70.2 -79.5,69.9 -81.3,69.7 -84.9,70 -87.1,70.3 -88.7,70.4 -89.5,70.8 -88.5,71.2 -89.9,71.2 -90.2,72.2 -89.4,73.1 -88.4,73.5 -85.8,73.8 -86.6,73.2|-100.4,73.8 -99.2,73.6 -97.4,73.8 -97.1,73.5 -98.1,73 -96.5,72.6 -96.7,71.7 -98.4,71.3 -99.3,71.4 -100,71.7 -102.5,72.5 -102.5,72.8 -100.4,72.7 -101.5,73.4 -100.4,73.8|143.6,73.2 142.1,73.2 140,73.3 139.9,73.4 140.8,73.8 142.1,73.9 143.5,73.5 143.6,73.2|-93.2,72.8 -94.3,72 -95.4,72.1 -96,72.9 -96,73.4 -95.5,73.9 -94.5,74.1 -92.4,74.1 -90.5,73.9 -92,73 -93.2,72.8|-120.5,71.4 -123.1,70.9 -123.6,71.3 -125.9,71.9 -125.6,72.2 -124.8,73 -123.9,73.7 -124.9,74.3 -121.5,74.4 -120.1,74.2 -117.6,74.2 -116.6,73.9 -115.5,73.5 -116.8,73.2 -119.2,72.5 -120.5,71.8 -120.5,71.4|150.7,75.1 149.6,74.7 148,74.8 146.1,75.2 146.4,75.5 148.2,75.3 150.7,75.1|-93.6,75 -94.2,74.6 -95.6,74.7 -96.8,74.9 -96.3,75.4 -94.9,75.6 -94,75.3 -93.6,75|145.1,75.6 144.3,74.8 140.6,74.8 139,74.6 137,75.3 137.5,75.9 138.8,76.1 141.5,76.1 145.1,75.6|-98.5,76.7 -97.7,76.3 -97.7,75.7 -98.2,75 -99.8,74.9 -100.9,75.1 -100.9,75.6 -102.5,75.6 -102.6,76.3 -101.5,76.3 -100,76.6 -98.6,76.6 -98.5,76.7|-108.2,76.2 -107.8,75.8 -106.9,76 -105.9,76 -105.7,75.5 -106.3,75 -109.7,74.9 -112.2,74.4 -113.7,74.4 -113.9,74.7 -111.8,75.2 -116.3,75 -117.7,75.2 -116.3,76.2 -115.4,76.5 -112.6,76.1 -110.8,75.5 -109.1,75.5 -110.5,76.4 -109.6,76.8 -108.6,76.7 -108.2,76.2|57.5,70.7 56.9,70.6 53.7,70.8 53.4,71.2 51.6,71.5 51.5,72 52.5,72.2 52.4,72.8 54.4,73.6 53.5,73.8 55.9,74.6 55.6,75.1 57.9,75.6 61.2,76.3 64.5,76.4 66.2,76.8 68.2,76.9 68.9,76.5 68.2,76.2 64.6,75.7 61.6,75.3 58.5,74.3 57,73.3 55.4,72.4 55.6,71.5 57.5,70.7|-94.7,77.1 -93.6,76.8 -91.6,76.8 -90.7,76.5 -91,76.1 -89.8,75.8 -89.2,75.6 -87.8,75.6 -86.4,75.5 -84.8,75.7 -82.8,75.8 -81.1,75.7 -80.1,75.3 -79.8,74.9 -80.5,74.7 -81.9,74.4 -83.2,74.6 -86.1,74.4 -88.1,74.4 -89.8,74.5 -92.4,74.8 -92.8,75.4 -92.9,75.9 -93.9,76.3 -96,76.4 -97.1,76.8 -96.7,77.2 -94.7,77.1|-116.2,77.6 -116.3,76.9 -117.1,76.5 -118,76.5 -119.9,76.1 -121.5,75.9 -122.9,76.1 -121.2,76.9 -119.1,77.5 -117.6,77.5 -116.2,77.6|-93.8,77.5 -94.3,77.5 -96.2,77.6 -96.4,77.8 -94.4,77.8 -93.7,77.6 -93.8,77.5|-110.2,77.7 -112.1,77.4 -113.5,77.7 -112.7,78.1 -111.3,78.2 -109.9,78 -110.2,77.7|24.7,77.9 22.5,77.4 20.7,77.7 21.4,77.9 20.8,78.3 22.9,78.5 23.3,78.1 24.7,77.9|-109.7,78.6 -110.9,78.4 -112.5,78.4 -112.5,78.6 -111.5,78.9 -111,78.8 -109.7,78.6|-95.8,78.1 -97.3,77.8 -98.1,78.1 -98.6,78.5 -98.6,78.9 -97.3,78.8 -96.8,78.8 -95.6,78.4 -95.8,78.1|-100.1,78.3 -99.7,77.9 -101.3,78 -102.9,78.3 -105.2,78.4 -104.2,78.7 -105.4,78.9 -105.5,79.3 -103.5,79.2 -100.8,78.8 -100.1,78.3|105.1,78.3 99.4,77.9 101.3,79.2 102.1,79.3 102.8,79.3 105.4,78.7 105.1,78.3|18.3,79.7 21.5,79 19,78.6 18.5,77.8 17.6,77.6 17.1,76.8 15.9,76.8 13.8,77.4 14.7,77.7 13.2,78 11.2,78.9 10.4,79.7 13.2,80 13.7,79.7 15.1,79.7 15.5,80 17,80.1 18.3,79.7|25.4,80.4 27.4,80.1 25.9,79.5 23,79.4 20.1,79.6 19.9,79.8 18.5,79.9 17.4,80.3 20.5,80.6 21.9,80.4 22.9,80.7 25.4,80.4|51.1,80.5 49.8,80.4 48.9,80.3 48.8,80.2 47.6,80 46.5,80.2 47.1,80.6 44.8,80.6 46.8,80.8 48.3,80.8 48.5,80.5 49.1,80.8 50,80.9 51.5,80.7 51.1,80.5|99.9,78.9 97.8,78.8 95,79 93.3,79.4 92.5,80.1 91.2,80.3 93.8,81 95.9,81.3 97.9,80.7 100.2,79.8 99.9,78.9|-87,79.7 -85.8,79.3 -87.2,79 -89,78.3 -90.8,78.2 -92.9,78.3 -94,78.8 -93.9,79.1 -93.1,79.4 -95,79.4 -96.1,79.7 -96.7,80.2 -96,80.6 -95.3,80.9 -94.3,81 -94.7,81.2 -92.4,81.3 -91.1,80.7 -89.4,80.5 -87.8,80.3 -87,79.7|-68.5,83.1 -65.8,83 -63.7,82.9 -61.9,82.6 -61.9,82.4 -64.3,81.9 -66.8,81.7 -67.7,81.5 -65.5,81.5 -67.8,80.9 -69.5,80.6 -71.2,79.8 -73.2,79.6 -73.9,79.4 -76.9,79.3 -75.5,79.2 -76.2,79 -75.4,78.5 -76.3,78.2 -77.9,77.9 -78.4,77.5 -79.8,77.2 -79.6,77 -77.9,77 -77.9,76.8 -80.6,76.2 -83.2,76.5 -86.1,76.3 -87.6,76.4 -89.5,76.5 -89.6,77 -87.8,77.2 -88.3,77.9 -87.6,78 -85,77.5 -86.3,78.2 -88,78.4 -87.2,78.8 -85.4,79 -85.1,79.3 -86.5,79.7 -86.9,80.3 -84.2,80.2 -83.4,80.1 -81.8,80.5 -84.1,80.6 -87.6,80.5 -89.4,80.9 -90.2,81.3 -91.4,81.6 -91.6,81.9 -90.1,82.1 -88.9,82.1 -87,82.3 -85.5,82.7 -84.3,82.6 -83.2,82.3 -82.4,82.9 -81.1,83 -79.3,83.1 -76.3,83.2 -75.7,83.1 -72.8,83.2 -70.7,83.2 -68.5,83.1|-27.1,83.5 -20.8,82.7 -22.7,82.3 -26.5,82.3 -31.9,82.2 -31.4,82 -27.9,82.1 -24.8,81.8 -22.9,82.1 -22.1,81.7 -23.2,81.2 -20.6,81.5 -15.8,81.9 -12.8,81.7 -12.2,81.3 -16.3,80.6 -16.8,80.3 -20,80.2 -17.7,80.1 -18.9,79.4 -19.7,78.8 -19.7,77.6 -18.5,77 -20,76.9 -21.7,76.6 -19.8,76.1 -19.6,75.2 -20.7,75.2 -19.4,74.3 -21.6,74.2 -20.4,73.8 -20.8,73.5 -22.2,73.3 -23.6,73.3 -22.3,72.6 -22.3,72.2 -24.3,72.6 -24.8,72.3 -23.4,72.1 -22.1,71.5 -21.8,70.7 -23.5,70.5 -24.3,70.9 -25.5,71.4 -25.2,70.8 -26.4,70.2 -23.7,70.2 -22.3,70.1 -25,69.3 -27.7,68.5 -30.7,68.1 -31.8,68.1 -32.8,67.7 -34.2,66.7 -36.4,66 -37,65.9 -38.4,65.7 -39.8,65.5 -40.7,64.8 -40.7,64.1 -41.2,63.5 -42.8,62.7 -42.4,61.9 -42.9,61.1 -43.4,60.1 -44.8,60 -46.3,60.9 -48.3,60.9 -49.2,61.4 -49.9,62.4 -51.6,63.6 -52.1,64.3 -52.3,65.2 -53.7,66.1 -53.3,66.8 -54,67.2 -53,68.4 -51.5,68.7 -51.1,69.1 -50.9,69.9 -52,69.6 -52.6,69.4 -53.5,69.3 -54.7,69.6 -54.8,70.3 -54.4,70.8 -53.4,70.8 -51.4,70.6 -53.1,71.2 -54,71.5 -55,71.4 -55.8,71.7 -54.7,72.6 -55.3,73 -56.1,73.7 -57.3,74.7 -58.6,75.1 -58.6,75.5 -61.3,76.1 -63.4,76.2 -66.1,76.1 -68.5,76.1 -69.7,76.4 -71.4,77 -68.8,77.3 -66.8,77.4 -71,77.6 -73.3,78 -73.2,78.4 -69.4,78.9 -65.7,79.4 -65.3,79.8 -68,80.1 -67.1,80.5 -63.7,81.2 -62.2,81.3 -62.6,81.8 -60.3,82 -57.2,82.2 -54.1,82.2 -53,81.9 -50.4,82.4 -48,82.1 -46.6,82 -44.5,81.7 -46.9,82.2 -46.8,82.6 -43.4,83.2 -39.9,83.2 -38.6,83.5 -35.1,83.6 -27.1,83.5';
let LANDR = null;
const LV = {d: null, at: 0, timer: null};
const rad = Math.PI / 180;
function lvColors() {
  const cs = getComputedStyle(document.documentElement);
  const v = k => cs.getPropertyValue(k).trim();
  return {bg: v('--bg'), card: v('--card'), ink: v('--ink'), mute: v('--mute'), line: v('--line'), acc: v('--acc'), ok: v('--ok'), warn: v('--warn')};
}
function lvInterp(rows, t, cols) {           // linear between the two rows around time t
  if (!rows || !rows.length) return null;
  if (t <= rows[0][0]) return rows[0];
  for (let i = 1; i < rows.length; i++) {
    if (t <= rows[i][0]) {
      const a = rows[i - 1], b = rows[i], f = (t - a[0]) / (b[0] - a[0]);
      return a.map((v, k) => {
        if (k === 0) return t;
        let d = b[k] - v;
        if (cols && cols[k] === 360 && Math.abs(d) > 180) d -= Math.sign(d) * 360;   // azimuth / longitude wrap
        if (cols && cols[k] === 180 && Math.abs(d) > 180) d -= Math.sign(d) * 360;
        let x = v + d * f;
        if (cols && cols[k] === 360) x = (x + 360) % 360;
        if (cols && cols[k] === 180) x = ((x + 540) % 360) - 180;
        return x;
      });
    }
  }
  return rows[rows.length - 1];
}
function lvProj(lat, lon, lat0, lon0, R, cx, cy) {
  const p = lat * rad, l = (lon - lon0) * rad, p0 = lat0 * rad;
  const cosc = Math.sin(p0) * Math.sin(p) + Math.cos(p0) * Math.cos(p) * Math.cos(l);
  let x = Math.cos(p) * Math.sin(l), y = Math.cos(p0) * Math.sin(p) - Math.sin(p0) * Math.cos(p) * Math.cos(l);
  if (cosc < 0) { const n = Math.hypot(x, y) || 1; x /= n; y /= n; }   // behind: pin to the edge
  return [cx + R * x, cy - R * y, cosc >= 0];
}
// Outline of an area on the globe (land, a footprint) as a canvas path, cut at the Earth's edge: a stretch
// that goes behind the Earth is replaced by the shorter arc of the edge between where it leaves and comes
// back. Returns false (and draws nothing) when all of it is behind.
function lvArea(g, ring, P, cx, cy, Rz) {
  const q = ring.map(([la, lo]) => P(la, lo)), n = q.length;
  const s = q.findIndex(p => p[2]);
  if (s < 0) return false;
  const ang = p => Math.atan2(p[1] - cy, p[0] - cx);
  g.moveTo(q[s][0], q[s][1]);
  let out = null, last = null;
  for (let k = 1; k <= n; k++) {
    const p = q[(s + k) % n];
    if (!p[2]) { if (!out) out = p; last = p; continue; }
    if (out) {
      const a1 = ang(out), a2 = ang(last), dd = Math.atan2(Math.sin(a2 - a1), Math.cos(a2 - a1));
      g.lineTo(out[0], out[1]); g.arc(cx, cy, Rz, a1, a1 + dd, dd < 0); out = null;
    }
    g.lineTo(p[0], p[1]);
  }
  g.closePath();
  return true;
}
function lvFootprint(lat, lon, altkm, minEl) {
  // ground radius (as an angle at the Earth's centre) of where the satellite is at least minEl above the horizon
  const e = (minEl || 0) * rad, ang = Math.acos(6378.137 * Math.cos(e) / (6378.137 + altkm)) - e, p1 = lat * rad, l1 = lon * rad, pts = [];
  for (let b = 0; b <= 360; b += 5) {
    const br = b * rad;
    const p2 = Math.asin(Math.sin(p1) * Math.cos(ang) + Math.cos(p1) * Math.sin(ang) * Math.cos(br));
    const l2 = l1 + Math.atan2(Math.sin(br) * Math.sin(ang) * Math.cos(p1), Math.cos(ang) - Math.sin(p1) * Math.sin(p2));
    pts.push([p2 / rad, l2 / rad]);
  }
  return pts;
}
const LV_STILL = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : {matches: false};
// the downlink, from the satellite (x1,y1) to the station (x2,y2), drawn as what the transmitter sends:
// 0s and 1s for data, Morse (the satellite's name) for CW, bits of picture for SSTV, sound waves for voice
const LV_MORSE = {A: '.-', B: '-...', C: '-.-.', D: '-..', E: '.', F: '..-.', G: '--.', H: '....', I: '..', J: '.---', K: '-.-', L: '.-..', M: '--',
  N: '-.', O: '---', P: '.--.', Q: '--.-', R: '.-.', S: '...', T: '-', U: '..-', V: '...-', W: '.--', X: '-..-', Y: '-.--', Z: '--..',
  0: '-----', 1: '.----', 2: '..---', 3: '...--', 4: '....-', 5: '.....', 6: '-....', 7: '--...', 8: '---..', 9: '----.'};
function lvKind(d) {
  const m = String(d.mode || ''), tx = String(d.tx || '');
  if (/sstv/i.test(m + ' ' + tx)) return 'sstv';
  if (/^cw/i.test(m) || /\bcw\b|beacon.*cw/i.test(m)) return 'cw';
  if (/aprs|digi|afsk|packet|ax\.?25|bps|fsk|psk|msk|lora|tlm|telemetry/i.test(m + ' ' + tx)) return 'data';
  if (/^(fm|nfm|am|ssb|usb|lsb)\b/i.test(m)) return 'voice';
  return 'data';
}
function lvMorseSeq(name) {
  if (LV.morseFor === name) return LV.morse;
  const seq = [];
  for (const ch of String(name || 'CQ').toUpperCase()) {
    const c = LV_MORSE[ch];
    if (c) { for (const e of c) seq.push(e); seq.push(' '); }
  }
  seq.push(' ', ' ');
  LV.morseFor = name; LV.morse = seq;
  return seq;
}
function lvHash(n) { n = Math.imul(n ^ 0x5bd1e995, 0x27d4eb2d); n ^= n >>> 15; return (n >>> 0) / 4294967296; }
function lvLink(g, x1, y1, x2, y2, C, d) {
  const still = LV_STILL.matches, t = still ? 0 : performance.now() / 1000;
  const L = Math.hypot(x2 - x1, y2 - y1), ang = Math.atan2(y2 - y1, x2 - x1);
  g.save();
  g.strokeStyle = C.acc; g.lineWidth = 2; g.globalAlpha = .25;
  g.beginPath(); g.moveTo(x1, y1); g.lineTo(x2, y2); g.stroke();
  const kind = d ? lvKind(d) : 'data', gap = kind === 'cw' ? 7 : kind === 'sstv' ? 8 : 10, speed = 22;
  const n = Math.floor(L / gap);
  if (n < 3) {                                                     // too short for symbols: the old packets
    for (let k = 0; k < 2; k++) {
      const f = ((t * 0.6) + k / 2) % 1;
      g.globalAlpha = still ? .9 : Math.sin(Math.PI * f); g.fillStyle = C.warn;
      g.beginPath(); g.arc(x1 + (x2 - x1) * f, y1 + (y2 - y1) * f, 2.6, 0, 2 * Math.PI); g.fill();
    }
    g.restore(); return;
  }
  const shift = t * speed, base = Math.floor(shift / gap), off = shift - base * gap;
  const flip = Math.abs(ang) > Math.PI / 2, rot = flip ? ang + Math.PI : ang;   // keep digits the right way up
  const seq = kind === 'cw' ? lvMorseSeq(d && d.sat) : null;
  g.textAlign = 'center'; g.textBaseline = 'middle'; g.lineJoin = 'round';
  for (let k = 0; k <= n; k++) {
    const s = k * gap + off;                                       // distance from the satellite
    if (s < 4 || s > L - 6) continue;
    const slot = k - base, x = x1 + Math.cos(ang) * s, y = y1 + Math.sin(ang) * s;
    g.globalAlpha = Math.min(1, 1.6 * Math.sin(Math.PI * s / L));
    g.save(); g.translate(x, y); g.rotate(rot);
    if (kind === 'data') {
      g.font = '700 9px ui-monospace, Menlo, Consolas, monospace';
      const ch = lvHash(slot) < .5 ? '0' : '1';
      g.strokeStyle = C.card; g.lineWidth = 2.5; g.strokeText(ch, 0, 0); g.fillStyle = C.warn; g.fillText(ch, 0, 0);
    } else if (kind === 'cw') {
      const e = seq[(((-slot) % seq.length) + seq.length) % seq.length];   // sent in order, first letter first
      g.fillStyle = C.warn; g.strokeStyle = C.card; g.lineWidth = 1.5;
      if (e === '.') { g.beginPath(); g.arc(0, 0, 1.8, 0, 2 * Math.PI); g.stroke(); g.fill(); }
      else if (e === '-') { g.beginPath(); g.rect(-3, -1.3, 6, 2.6); g.stroke(); g.fill(); }
    } else if (kind === 'sstv') {
      const h = lvHash(slot), hues = [205, 190, 140, 45, 25, 280];
      g.fillStyle = `hsl(${hues[Math.floor(h * hues.length)]} 75% ${50 + lvHash(slot + 7) * 15}%)`;
      g.strokeStyle = C.card; g.lineWidth = 1; g.beginPath(); g.rect(-2.6, -2.6, 5.2, 5.2); g.stroke(); g.fill();
    } else {                                                       // voice: a little sound wave across the line
      g.strokeStyle = C.warn; g.lineWidth = 1.4; g.beginPath();
      const a = 1.5 + 2 * lvHash(slot);
      for (let u = -3.5; u <= 3.5; u += .5) { const v = Math.sin(u * 1.8) * a; u === -3.5 ? g.moveTo(v, u) : g.lineTo(v, u); }
      g.stroke();
    }
    g.restore();
  }
  g.restore();
}
// draw at whatever size the screen gives the canvas: W is the drawing's own size, k scales it to fit
function lvSize(c, W) {
  const S = Math.round(c.getBoundingClientRect().width) || W, px = Math.round(S * (window.devicePixelRatio || 1));
  if (c.width !== px) c.width = c.height = px;
  return S / W;
}
// the station is a little house, the satellite is the kit's own cubesat logo
function lvHouse(g, x, y, C) {
  g.save(); g.translate(x, y); g.scale(.6, .6);
  g.beginPath(); g.moveTo(0, -8); g.lineTo(7.5, -1); g.lineTo(5.5, -1); g.lineTo(5.5, 6); g.lineTo(-5.5, 6); g.lineTo(-5.5, -1); g.lineTo(-7.5, -1); g.closePath();
  g.fillStyle = C.ok; g.strokeStyle = C.card; g.lineWidth = 2; g.lineJoin = 'round'; g.stroke(); g.fill();
  g.fillStyle = C.card; g.fillRect(-1.6, 1.5, 3.2, 4.5);              // the door
  g.restore();
}
let LV_LOGO = null;
function lvLogo() {
  if (LV_LOGO) return LV_LOGO.complete && LV_LOGO.naturalWidth ? LV_LOGO : null;
  const svg = document.querySelector('svg.kitlogo');
  LV_LOGO = new Image();
  if (svg) {                       // give the copy a real size: without one some browsers make it 300 × 150 and squash it
    const cp = svg.cloneNode(true); cp.setAttribute('width', '200'); cp.setAttribute('height', '200'); cp.removeAttribute('class');
    LV_LOGO.onload = () => lvTick(); LV_LOGO.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(new XMLSerializer().serializeToString(cp));
  }
  return null;
}
function lvSat(g, x, y, C, size, dim) {
  const img = lvLogo();
  g.save(); g.globalAlpha = dim ? .5 : 1;
  g.shadowColor = C.card; g.shadowBlur = 4;                            // a soft edge so it stands out from the orange path
  if (img) g.drawImage(img, x - size / 2, y - size / 2, size, size);
  else { g.beginPath(); g.arc(x, y, 6, 0, 2 * Math.PI); g.fillStyle = dim ? C.mute : C.acc; g.fill(); }
  g.restore();
}
// zoom: during a pass the globe closes in on the station and the satellite; a click swaps views.
// f runs 0 (whole globe on the station) .. 1 (zoomed in), easing over about a second.
function lvWantZoom(d, t) {
  if (LV.manual && LV.manual.start === d.start) return LV.manual.z;
  return t >= d.start && t <= d.end;
}
function lvZoomF(d, t) {
  const want = lvWantZoom(d, t) ? 1 : 0, now = performance.now();
  if (LV.fTo === undefined) { LV.fTo = LV.fFrom = want; LV.fAt = 0; }
  if (want !== LV.fTo) { LV.fFrom = lvZoomNow(now); LV.fTo = want; LV.fAt = now; lvZoomKick(); }
  return lvZoomNow(now);
}
function lvZoomNow(now) {
  if (LV_STILL.matches) return LV.fTo;
  const e = Math.min(1, (now - LV.fAt) / 900), ease = e < .5 ? 2 * e * e : 1 - 2 * (1 - e) * (1 - e);
  return LV.fFrom + (LV.fTo - LV.fFrom) * ease;
}
function lvZoomKick() {                                                // redraw smoothly while the zoom changes
  if (LV.zanim || LV_STILL.matches) return;
  LV.zanim = true;
  const step = () => { lvTick(); if (performance.now() - LV.fAt < 950) requestAnimationFrame(step); else LV.zanim = false; };
  requestAnimationFrame(step);
}
function lvGlobe(d, pos, live) {
  const c = $('lv_globe'), g = c.getContext('2d'), C = lvColors();
  const dpr = window.devicePixelRatio || 1, W = 300, k = lvSize(c, W);
  g.setTransform(dpr * k, 0, 0, dpr * k, 0, 0); g.clearRect(0, 0, W, W);
  const R = 138, cx = W / 2, cy = W / 2, lat0 = d.station.lat, lon0 = d.station.lon;
  // view centre and zoom: halfway between house and satellite, close enough to tell them apart
  let latc = lat0, lonc = lon0, Z = 1;
  const f = pos ? lvZoomF(d, Date.now() / 1000) : 0;
  if (f > 0.001) {
    const dl = ((pos[2] - lon0 + 540) % 360) - 180;
    const sep = Math.acos(Math.max(-1, Math.min(1, Math.sin(lat0 * rad) * Math.sin(pos[1] * rad) + Math.cos(lat0 * rad) * Math.cos(pos[1] * rad) * Math.cos(dl * rad)))) / rad;
    const ang = Math.acos(6378.137 / (6378.137 + pos[3])) / rad;          // footprint radius, degrees
    // close by (a pass): frame the house and the satellite together. Far round the Earth (before a pass):
    // follow the satellite itself, with its footprint around it
    const near = sep < 60, m = near ? .5 : 1;
    const view = near ? Math.max(8, Math.min(40, sep * .62 + ang * .35)) : Math.max(15, Math.min(40, ang * 1.35));
    latc = lat0 + (pos[1] - lat0) * m * f; lonc = lon0 + dl * m * f;
    Z = 1 + f * (1 / Math.sin(view * rad) - 1);
  }
  const P = (la, lo) => lvProj(la, lo, latc, lonc, R * Z, cx, cy);
  c.style.cursor = 'pointer';
  if (!c.dataset.zoomclick) {
    c.dataset.zoomclick = '1';
    c.title = 'Click to zoom in or out';
    c.addEventListener('click', () => { const d2 = LV.d; if (!d2) return; LV.manual = {start: d2.start, z: !lvWantZoom(d2, Date.now() / 1000)}; lvTick(); });
  }
  g.beginPath(); g.arc(cx, cy, R, 0, 2 * Math.PI); g.fillStyle = C.bg; g.fill();
  g.strokeStyle = C.line; g.lineWidth = 1; g.stroke();
  g.save(); g.beginPath(); g.arc(cx, cy, R, 0, 2 * Math.PI); g.clip();
  const gs = Z > 2 ? 10 : 30;
  g.strokeStyle = C.line; g.globalAlpha = .7;                         // graticule every 30° (10° when zoomed in)
  for (let lo = -180; lo < 180; lo += gs) { g.beginPath(); let on = false; for (let la = -90; la <= 90; la += 1) { const [x, y, v] = P(la, lo); if (v) { on ? g.lineTo(x, y) : g.moveTo(x, y); on = true; } else on = false; } g.stroke(); }
  for (let la = -90 + gs; la < 90; la += gs) { g.beginPath(); let on = false; for (let lo = -180; lo <= 180; lo += 1) { const [x, y, v] = P(la, lo); if (v) { on ? g.lineTo(x, y) : g.moveTo(x, y); on = true; } else on = false; } g.stroke(); }
  g.globalAlpha = 1;
  if (!LANDR) LANDR = LAND.split('|').map(r => r.split(' ').map(p => p.split(',').map(Number)));
  g.fillStyle = C.mute; g.globalAlpha = .28;                            // land
  for (const r of LANDR) {
    g.beginPath();
    if (lvArea(g, r.map(([lo, la]) => [la, lo]), P, cx, cy, R * Z)) g.fill();
  }
  g.globalAlpha = 1;
  if (pos) {                                                            // footprint
    const fp = lvFootprint(pos[1], pos[2], pos[3]);
    // all of it behind the Earth: draw nothing (pinned to the edge it would wrap the whole globe in orange)
    g.beginPath();
    const fpVis = lvArea(g, fp, P, cx, cy, R * Z);
    if (fpVis) {
    g.fillStyle = C.acc; g.globalAlpha = .13; g.fill(); g.globalAlpha = .8; g.setLineDash([4, 4]); g.strokeStyle = C.acc; g.lineWidth = 1.2; g.stroke(); g.setLineDash([]); g.globalAlpha = 1;
    }
    const me = +d.station.min_el;
    if (me > 0 && fpVis) {                                                       // where it's at least the station's minimum elevation
      const fi = lvFootprint(pos[1], pos[2], pos[3], me);
      g.beginPath(); lvArea(g, fi, P, cx, cy, R * Z);
      g.strokeStyle = C.acc; g.globalAlpha = .45; g.lineWidth = 1; g.setLineDash([1.5, 3]); g.stroke(); g.setLineDash([]); g.globalAlpha = 1;
    }
  }
  // the orbit, on the side of the Earth we're looking at
  const tr = d.track;
  for (const near of [true]) {
    g.beginPath(); let on = false;
    for (const [, la, lo] of tr) {
      const [x, y, v] = P(la, lo);
      // the globe's maths handles the jump from 180°W to 180°E by itself, so only break where the path goes behind the Earth
      if (v === near) { on ? g.lineTo(x, y) : g.moveTo(x, y); on = true; } else on = false;
    }
    g.strokeStyle = C.acc; g.lineWidth = near ? 2.2 : 1.2; g.globalAlpha = near ? 1 : .45; g.setLineDash(near ? [] : [3, 4]); g.stroke();
    g.setLineDash([]); g.globalAlpha = 1;
  }
  const [sx, sy] = P(lat0, lon0);                                       // the station
  if (pos && live) { const [x, y] = P(pos[1], pos[2]); lvLink(g, x, y, sx, sy, C, d); }
  lvHouse(g, sx, sy, C);
  if (pos) { const [x, y, v] = P(pos[1], pos[2]); lvSat(g, x, y, C, 30, !v); }
  g.restore();
}
function lvSky(d, cur, t) {
  const c = $('lv_sky'), g = c.getContext('2d'), C = lvColors();
  const dpr = window.devicePixelRatio || 1, W = 240, k = lvSize(c, W);
  g.setTransform(dpr * k, 0, 0, dpr * k, 0, 0); g.clearRect(0, 0, W, W);
  const R = 100, cx = W / 2, cy = W / 2;
  const P = (az, el) => { const r = R * (90 - Math.max(el, 0)) / 90; return [cx + r * Math.sin(az * rad), cy - r * Math.cos(az * rad)]; };
  g.strokeStyle = C.line; g.lineWidth = 1;
  for (const el of [0, 30, 60]) { g.beginPath(); g.arc(cx, cy, R * (90 - el) / 90, 0, 2 * Math.PI); g.stroke(); }
  g.beginPath(); g.moveTo(cx - R, cy); g.lineTo(cx + R, cy); g.moveTo(cx, cy - R); g.lineTo(cx, cy + R); g.stroke();
  g.fillStyle = C.mute; g.font = '11px system-ui, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
  [['N', 0], ['E', 90], ['S', 180], ['W', 270]].forEach(([s, a]) => { const r = R + 11; g.fillText(s, cx + r * Math.sin(a * rad), cy - r * Math.cos(a * rad)); });
  const sky = d.sky;
  if (!sky.length) return;
  for (const past of [true, false]) {                                   // flown part bright, the rest faint
    g.beginPath(); let on = false;
    for (const [tt, az, el] of sky) {
      if ((tt <= t) !== past) continue;
      const [x, y] = P(az, el); on ? g.lineTo(x, y) : g.moveTo(x, y); on = true;
    }
    if (past && cur) { const [x, y] = P(cur[1], cur[2]); g.lineTo(x, y); }
    g.strokeStyle = C.acc; g.lineWidth = past ? 2.6 : 1.6; g.globalAlpha = past ? 1 : .5; g.stroke(); g.globalAlpha = 1;
  }
  const a = sky[0], b = sky[sky.length - 1];
  g.fillStyle = C.mute; g.font = '10px system-ui, sans-serif';
  const sat = cur && t >= a[0] && t <= b[0] ? P(cur[1], cur[2]) : null;
  [[a, 'AOS'], [b, 'LOS']].forEach(([p, s]) => {
    const [x, y] = P(p[1], p[2]), lx = x + (x < cx ? 14 : -14);
    if (sat && Math.hypot(sat[0] - lx, sat[1] - y) < 22) return;      // the satellite is sitting on it: leave it out for now
    g.fillText(s, lx, y); });
  const live = cur && t >= a[0] && t <= b[0];
  if (live) { const [x, y] = P(cur[1], cur[2]); lvLink(g, x, y, cx, cy, C, d); }
  lvHouse(g, cx, cy, C);                                                 // you, looking up
  if (live) { const [x, y] = P(cur[1], cur[2]); lvSat(g, x, y, C, 26, false); }
}
// elevation over time: the pass as a hump from AOS to LOS, a marker riding along it now, the station's
// minimum elevation as a dashed line, and the rise, peak and set times underneath
function lvElev(d, t) {
  const c = $('lv_elev'); if (!c) return;
  const sky = d.sky || [];
  c.hidden = sky.length < 2;
  if (c.hidden) return;
  const C = lvColors(), dpr = window.devicePixelRatio || 1, r = c.getBoundingClientRect();
  const W = Math.round(r.width) || 400, H = Math.round(r.height) || 86;
  if (c.width !== Math.round(W * dpr) || c.height !== Math.round(H * dpr)) { c.width = Math.round(W * dpr); c.height = Math.round(H * dpr); }
  const g = c.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  const fs = Math.max(10, Math.min(14, H / 8)), L = fs * 2.2, B = fs + 6, T = fs + 4, R = 6;
  const t0 = sky[0][0], t1 = sky[sky.length - 1][0];
  let pk = sky[0]; for (const row of sky) if (row[2] > pk[2]) pk = row;
  const top = pk[2] <= 28 ? 30 : pk[2] <= 58 ? 60 : 90;                // a low pass still gets a readable hump
  const X = tt => L + (W - L - R) * (tt - t0) / Math.max(1, t1 - t0), Y = el => H - B - (H - B - T) * Math.min(top, Math.max(0, el)) / top;
  g.font = fs + 'px system-ui, sans-serif'; g.textBaseline = 'middle';
  g.strokeStyle = C.line; g.lineWidth = 1; g.fillStyle = C.mute; g.textAlign = 'right';
  for (const el of (top === 30 ? [0, 10, 20, 30] : top === 60 ? [0, 30, 60] : [0, 30, 60, 90])) {   // faint levels
    g.globalAlpha = el ? .6 : 1; g.beginPath(); g.moveTo(L, Y(el)); g.lineTo(W - R, Y(el)); g.stroke();
    g.globalAlpha = 1; if (el) g.fillText(el + '°', L - 4, Y(el));
  }
  const me = +d.station.min_el;
  if (me > 0 && me < top) {
    g.setLineDash([3, 4]); g.strokeStyle = C.acc; g.globalAlpha = .5;
    g.beginPath(); g.moveTo(L, Y(me)); g.lineTo(W - R, Y(me)); g.stroke(); g.setLineDash([]); g.globalAlpha = 1;
  }
  const upto = Math.min(Math.max(t, t0), t1);
  const path = (from, to) => { g.beginPath(); let on = false;
    for (const row of sky) { if (row[0] < from || row[0] > to) continue; const x = X(row[0]), y = Y(row[2]); on ? g.lineTo(x, y) : g.moveTo(x, y); on = true; }
    return on; };
  if (upto > t0 && path(t0, upto)) {                                    // flown part: filled and bright
    const cur = lvInterp(sky, upto, [0, 0, 0, 0, 0]);
    g.lineTo(X(upto), Y(cur[2])); g.strokeStyle = C.acc; g.lineWidth = 2.4; g.stroke();
    g.lineTo(X(upto), Y(0)); g.lineTo(X(t0), Y(0)); g.closePath(); g.fillStyle = C.acc; g.globalAlpha = .14; g.fill(); g.globalAlpha = 1;
  }
  if (path(upto, t1)) { g.strokeStyle = C.acc; g.lineWidth = 1.6; g.globalAlpha = .5; g.stroke(); g.globalAlpha = 1; }
  g.fillStyle = C.ink; g.textAlign = 'center'; g.textBaseline = 'bottom';
  g.fillText(Math.round(pk[2]) + '°', Math.min(Math.max(X(pk[0]), L + fs), W - R - fs), Y(pk[2]) - 2);
  g.fillStyle = C.mute; g.textBaseline = 'top';
  const tm = tt => new Date(tt * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
  g.textAlign = 'left'; g.fillText(tm(t0), L, H - B + 3);
  g.textAlign = 'right'; g.fillText(tm(t1), W - R, H - B + 3);
  const px = X(pk[0]);
  if (px - L > fs * 4 && W - R - px > fs * 4) { g.textAlign = 'center'; g.fillText(tm(pk[0]), px, H - B + 3); }
  if (t >= t0 && t <= t1) {                                            // now
    const cur = lvInterp(sky, t, [0, 0, 0, 0, 0]), x = X(t), y = Y(cur[2]);
    g.strokeStyle = C.ink; g.globalAlpha = .35; g.lineWidth = 1; g.beginPath(); g.moveTo(x, T); g.lineTo(x, H - B); g.stroke(); g.globalAlpha = 1;
    g.beginPath(); g.arc(x, y, 4.5, 0, 2 * Math.PI); g.fillStyle = C.acc; g.fill(); g.strokeStyle = C.card; g.lineWidth = 2; g.stroke();
  }
}
function lvClock(s) { s = Math.max(0, Math.round(s)); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60; return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(x).padStart(2, '0'); }
function lvTick() {
  const d = LV.d; if (!d || d.state === 'none') return;
  const t = Date.now() / 1000;
  if (t > d.end + 5) { lvLoad(); return; }                             // pass over: fetch the next one
  const pos = lvInterp(d.track, t, [0, 0, 180, 0]);
  const inPass = t >= d.start && t <= d.end;
  const cur = lvInterp(d.sky, Math.min(Math.max(t, d.start), d.end), [0, 360, 0, 0, 0]);
  lvGlobe(d, pos, inPass); lvSky(d, inPass ? cur : null, t); lvElev(d, t);
  if (inPass && !LV_STILL.matches && !LV.anim) {                       // smooth motion only during a pass
    LV.anim = true;
    let last = 0;
    const step = ts => {
      const d2 = LV.d, now = Date.now() / 1000;
      if (!d2 || now < d2.start || now > d2.end || $('dash').hidden || !$('f_live').open || document.hidden) { LV.anim = false; return; }
      if (ts - last > 40) { last = ts; lvTick(); }                  // about 25 frames a second
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }
  $('lv_title').textContent = inPass ? 'Live pass' : 'Next pass';
  $('lv_sub').textContent = `${d.sat || 'satellite'}${d.mode ? ' · ' + d.mode : ''}${d.freq ? ' · ' + (d.freq / 1e6).toFixed(3) + ' MHz' : ''}`;
  $('lv_big').textContent = inPass ? `${d.sat}: LOS in ${lvClock(d.end - t)}` : `${d.sat}: AOS in ${lvClock(d.start - t)}`;
  const rows = [];
  if (inPass && cur) {
    rows.push(['Azimuth', cur[1].toFixed(1) + '°'], ['Elevation', cur[2].toFixed(1) + '°'], ['Range', Math.round(cur[3]) + ' km']);
    if (d.freq) rows.push(['Doppler', (-d.freq * cur[4] / 299792.458 / 1000).toFixed(2) + ' kHz']);
  } else {
    rows.push(['Starts', hm(d.start * 1000)], ['Max elevation', (d.max_el != null ? Math.round(d.max_el) : '?') + '°'],
              ['Rises in the', compass(d.sky.length ? d.sky[0][1] : 0)]);
  }
  if (pos) rows.push(['Over', `${Math.abs(pos[1]).toFixed(1)}°${pos[1] >= 0 ? 'N' : 'S'} ${Math.abs(pos[2]).toFixed(1)}°${pos[2] >= 0 ? 'E' : 'W'}, ${Math.round(pos[3])} km up`]);
  $('lv_now').innerHTML = rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
  const el = d.elements, age = (t - el.epoch) / 3600;
  $('lv_orbit').innerHTML = [['Height', `${el.perigee_km} × ${el.apogee_km} km`], ['Inclination', el.incl_deg + '°'], ['Period', el.period_min + ' min'],
    ['Orbit data', age < 48 ? `${age.toFixed(1)} h old` : `${(age / 24).toFixed(1)} days old`]].map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('');
  $('lv_note').textContent = age > 168 ? 'The orbit data is over a week old, so positions may be off.' : '';
}
function compass(az) { return ['north', 'northeast', 'east', 'southeast', 'south', 'southwest', 'west', 'northwest'][Math.round(az / 45) % 8]; }
async function lvLoad() {
  let d = null;
  try { const r = await fetch('/api/live', {cache: 'no-store'}); if (r.ok) d = await r.json(); } catch (e) {}
  LV.d = d; LV.at = Date.now();
  $('f_live').hidden = !d || d.state === 'none' || !d.track || !d.track.length;
  if (!$('f_live').hidden) lvTick();
}
lvLoad();
// the card opens itself once when a pass starts (AOS); close it during the pass and it stays closed
function lvAutoOpen() {
  const d = LV.d, f = $('f_live'), t = Date.now() / 1000;
  if (!d || f.hidden || t < d.start || t > d.end || LV.opened === d.start) return;
  LV.opened = d.start;
  if (!f.open) f.open = true;
}
setInterval(() => { lvAutoOpen(); if (!$('dash').hidden && !document.hidden && $('f_live').open) lvTick(); }, 1000);
setInterval(lvLoad, 30000);
// remember the "Hide transmitters that rarely have a signal" choice in this browser
try { if (localStorage.getItem('f_rare') === '0') $('f_rare').checked = false; } catch (e) {}
try { if (localStorage.getItem('f_gr') === '1') $('f_gr').checked = true; } catch (e) {}
$('f_gr').addEventListener('change', () => { try { localStorage.setItem('f_gr', $('f_gr').checked ? '1' : '0'); } catch (e) {} });
$('f_rare').addEventListener('change', () => { try { localStorage.setItem('f_rare', $('f_rare').checked ? '1' : '0'); } catch (e) {} });

// ---------- full-screen classroom view (/view): the live pass, large, with that satellite's own telemetry ----------
function clTlm() {
  const box = $('cl_tlm'), d = LV.d;
  if (!document.body.classList.contains('classroom')) { box.hidden = true; return; }
  box.hidden = false;
  if (!d || !d.norad) { box.innerHTML = ''; return; }
  const s = TL && TL.sats.find(x => x.norad === d.norad && !x.hidden);
  if (!s) { box.innerHTML = `<p class="sub">${esc(d.sat || 'This satellite')}: no telemetry decoded here yet${TL && TL.on ? '' : ' (telemetry is off in Settings)'}.</p>`; return; }
  const when = s.t ? new Date(s.t * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}) : '';
  box.innerHTML = `<h3>${esc(s.name)} <span class="sub">reports · last heard ${esc(when)}</span></h3><div class="tiles">` +
    s.hl.slice(0, 8).map(([label, key, val, unit]) => { const t = typeof val === 'string' ? val.replace(/_/g, ' ') : String(val);
      return `<div class="tile" title="${esc(label + ': ' + t + (unit ? ' ' + unit : ''))}"><div class="sub">${esc(label)}</div><div class="tv${typeof val === 'string' ? ' txt' : ''}">${esc(t)}${unit ? ' <span class="sub">' + esc(unit) + '</span>' : ''}</div></div>`; }).join('') + '</div>';
}
if (location.pathname === '/view') {
  document.body.classList.add('classroom');
  showTab('dash');
  const f = $('f_live'); f.open = true;
  const bar = document.createElement('div'); bar.className = 'clbar';
  bar.innerHTML = '<button type="button" id="cl_fs">Full screen</button> <a href="/">Back to the dashboard</a>';
  document.body.appendChild(bar);
  $('cl_fs').addEventListener('click', () => { const el = document.documentElement; (el.requestFullscreen ? el.requestFullscreen() : el.webkitRequestFullscreen && el.webkitRequestFullscreen()); });
  const idle = document.createElement('div'); idle.id = 'cl_idle'; idle.className = 'clidle'; document.querySelector('main') ? document.querySelector('main').prepend(idle) : document.body.prepend(idle);
  setInterval(() => { const none = $('f_live').hidden; idle.hidden = !none; idle.textContent = none ? 'No pass scheduled on this station right now. The view comes back on its own with the next one.' : '';
    if (!$('f_live').open) $('f_live').open = true; }, 2000);
  setInterval(() => { if (!$('dash').hidden && !document.hidden) lvTick(); }, 1000);   // keep it running whatever the card state
  setInterval(lvLoad, 30000);
}
setInterval(clTlm, 5000); setTimeout(clTlm, 1500);
