(() => {
const root = document.getElementById('music');
if (!root) return;
const base = `/guild/${root.dataset.guild}/music`;
const csrf = root.dataset.csrf;
const $ = id => document.getElementById(id);
const LOOP = { off: ['repeat', '循環：關閉'], track: ['repeat_one', '循環：單曲'], queue: ['repeat', '循環：佇列'] };
const LOOP_NEXT = { off: 'track', track: 'queue', queue: 'off' };
let state = null, stateAt = 0, busy = false, dragging = false;

const fmt = s => {
  if (s === 0) return '直播';
  if (!s) return '?';
  s = Math.floor(s);
  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), sec = String(s % 60).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${sec}` : `${m}:${sec}`;
};
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};
const ms = name => el('span', 'ms', name);
const safeUrl = u => (typeof u === 'string' && /^https?:\/\//i.test(u)) ? u : null;
const thumb = (url, cls) => {
  const box = el('div', cls);
  const src = safeUrl(url);
  if (src) { const img = el('img'); img.src = src; img.alt = ''; img.referrerPolicy = 'no-referrer'; img.loading = 'lazy'; box.append(img); }
  else box.append(ms('music_note'));
  return box;
};

function toast(text) {
  document.querySelectorAll('.snackbar').forEach(s => s.remove());
  const sb = el('div', 'snackbar', text);
  sb.setAttribute('role', 'status');
  document.body.append(sb);
  setTimeout(() => { sb.classList.add('hide'); setTimeout(() => sb.remove(), 400); }, 4000);
}

async function api(path, body) {
  const opts = body === undefined ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, body: JSON.stringify(body) };
  const r = await fetch(base + path, opts);
  if (r.status === 403 || r.status === 401) throw new Error('登入已過期或沒有權限，請重新整理頁面。');
  if (!r.ok) throw new Error((await r.text()) || `伺服器錯誤（${r.status}）`);
  return r.json();
}

// ───── 正在播放 ─────
function renderNow() {
  const s = state || {};
  const cur = s.current;
  $('np-empty').hidden = !!cur;
  $('np').hidden = !cur;
  $('np-channel').textContent = s.channel ? `🔊 ${s.channel.name} · ${s.channel.listeners} 位聽眾` : '';
  $('voice-pick').hidden = !!s.active;
  if (!cur) return;
  const link = safeUrl(cur.link);
  const title = $('np-title');
  title.textContent = cur.title;
  link ? title.href = link : title.removeAttribute('href');
  const art = $('np-art');
  link ? art.href = link : art.removeAttribute('href');
  const img = art.querySelector('img');
  const src = safeUrl(cur.thumbnail);
  if (src) { if (img.getAttribute('src') !== src) img.src = src; img.hidden = false; } else img.hidden = true;
  art.querySelector('.np-art-icon').hidden = !!src;
  const meta = [cur.source];
  if (cur.requester) meta.push(`${cur.requester.name} 點播`);
  if (cur.loading) meta.push('載入中…');
  else if (s.paused) meta.push('已暫停');
  $('np-meta').textContent = meta.join(' · ');
  const play = $('btn-play');
  play.querySelector('.ms').textContent = s.paused ? 'play_arrow' : 'pause';
  play.title = s.paused ? '繼續' : '暫停';
  const loop = $('btn-loop');
  loop.querySelector('.ms').textContent = LOOP[s.loop][0];
  loop.title = LOOP[s.loop][1];
  loop.classList.toggle('on', s.loop !== 'off');
  if (!dragging && document.activeElement !== $('np-volume-num')) { $('np-volume').value = s.volume; $('np-volume-num').value = s.volume; }
  tick();
}

let seekPreview = null;   // 拖移中或等待跳轉完成時顯示的位置（秒）
function tick() {
  const cur = state && state.current;
  if (!cur) return;
  let elapsed = cur.elapsed || 0;
  if (!state.paused && !cur.loading && !cur.seeking) elapsed += (Date.now() - stateAt) / 1000;
  if (seekPreview != null) elapsed = seekPreview;
  if (cur.duration) elapsed = Math.min(elapsed, cur.duration);
  const ratio = cur.duration ? Math.min(elapsed / cur.duration, 1) * 100 : 0;
  $('np-elapsed').textContent = elapsed < 1 ? '0:00' : fmt(elapsed);
  $('np-duration').textContent = fmt(cur.duration);
  $('np-bar').style.width = `${ratio}%`;
  $('np-thumb').style.left = `${ratio}%`;
  const seek = $('np-seek');
  const can = !!cur.duration && !cur.loading;
  seek.classList.toggle('disabled', !can);
  seek.classList.toggle('pending', seekPreview != null && !seek.classList.contains('dragging'));
  seek.setAttribute('aria-valuemax', Math.floor(cur.duration || 0));
  seek.setAttribute('aria-valuenow', Math.floor(elapsed));
  seek.setAttribute('aria-valuetext', `${fmt(elapsed)} / ${fmt(cur.duration)}`);
}

// ───── 拖移進度條 ─────
const seekEl = $('np-seek');
const canSeek = () => state && state.current && state.current.duration && !state.current.loading;
const posAt = x => {
  const r = seekEl.getBoundingClientRect();
  return Math.min(Math.max((x - r.left) / r.width, 0), 1) * state.current.duration;
};
async function seekTo(sec) {
  seekPreview = Math.min(Math.max(sec, 0), state.current.duration);
  tick();
  await act('seek', Math.round(seekPreview * 10) / 10);
  seekPreview = null;
  tick();
}
seekEl.addEventListener('pointerdown', ev => {
  if (!canSeek() || seekPreview != null || ev.button !== 0) return;
  ev.preventDefault();
  seekEl.setPointerCapture(ev.pointerId);
  seekEl.classList.add('dragging');
  seekPreview = posAt(ev.clientX); tick();
});
seekEl.addEventListener('pointermove', ev => {
  if (!seekEl.classList.contains('dragging')) return;
  seekPreview = posAt(ev.clientX); tick();
});
const endDrag = ev => {
  if (!seekEl.classList.contains('dragging')) return;
  seekEl.classList.remove('dragging');
  if (ev.type === 'pointercancel') { seekPreview = null; tick(); return; }
  seekTo(posAt(ev.clientX));
};
seekEl.addEventListener('pointerup', endDrag);
seekEl.addEventListener('pointercancel', endDrag);
seekEl.addEventListener('keydown', ev => {
  const step = { ArrowLeft: -5, ArrowRight: 5, ArrowDown: -5, ArrowUp: 5 }[ev.key];
  if (!step || !canSeek() || seekPreview != null) return;
  ev.preventDefault();
  let now = state.current.elapsed || 0;
  if (!state.paused) now += (Date.now() - stateAt) / 1000;
  seekTo(now + step);
});

// ───── 佇列 ─────
let queueKey = '';
function renderQueue() {
  const q = (state && state.queue) || [];
  $('queue-info').textContent = q.length ? `共 ${q.length} 首 · 總長約 ${state.total ? fmt(state.total) : '0:00'}` : '佇列是空的';
  const key = q.map(t => t.uid).join(',');
  if (key === queueKey) return;  // 沒變就不重畫（避免按鈕在滑鼠下面跳動）
  queueKey = key;
  const list = $('queue');
  list.replaceChildren();
  if (!q.length) {
    const empty = el('div', 'empty');
    empty.append(ms('queue_music'), el('span', null, '佇列是空的，搜尋歌曲後按「加入佇列」'));
    list.append(empty);
    return;
  }
  q.forEach((t, i) => {
    const row = el('div', 'list-row track-row');
    const text = el('div', 'list-text');
    const title = el(safeUrl(t.link) ? 'a' : 'div', 'title-s track-title', t.title);
    if (safeUrl(t.link)) { title.href = t.link; title.target = '_blank'; title.rel = 'noopener noreferrer'; }
    const sub = [t.source, fmt(t.duration)];
    if (t.requester) sub.push(`${t.requester.name} 點播`);
    text.append(title, el('div', 'body-s supporting', sub.join(' · ')));
    const btns = el('div', 'row-btns');
    const mk = (act, ic, tip) => {
      const b = el('button', 'icon-btn sm' + (act === 'remove' ? ' danger' : ''));
      b.type = 'button'; b.title = tip; b.setAttribute('aria-label', tip);
      b.dataset.act = act; b.dataset.uid = t.uid;
      b.append(ms(ic));
      return b;
    };
    btns.append(mk('play_now', 'play_arrow', '立即播放'));
    if (i > 0) btns.append(mk('front', 'vertical_align_top', '移到下一首'));
    btns.append(mk('remove', 'close', '從佇列移除'));
    row.append(el('span', 'track-no', String(i + 1)), thumb(t.thumbnail, 'track-art'), text, btns);
    list.append(row);
  });
}

function apply(s) {
  if (!s) return;
  state = s; stateAt = Date.now();
  renderNow(); renderQueue();
}

async function refresh() {
  if (busy) return;
  try { apply(await api('/state')); } catch (e) { /* 網路暫時不通就等下一次 */ }
}

async function act(action, value) {
  busy = true;
  try {
    const r = await api('/action', { action, value });
    if (r.state) apply(r.state);
    toast(r.ok ? r.message : r.error);
  } catch (e) { toast(e.message); }
  finally { busy = false; }
}

root.addEventListener('click', ev => {
  const b = ev.target.closest('button[data-act]');
  if (!b || !root.contains(b)) return;
  if (b.dataset.ask && !confirm(b.dataset.ask)) return;
  let a = b.dataset.act, value = b.dataset.uid;
  if (a === 'toggle') a = state && state.paused ? 'resume' : 'pause';
  if (a === 'loop') value = LOOP_NEXT[(state && state.loop) || 'off'];
  act(a, value);
});

const vol = $('np-volume'), volNum = $('np-volume-num');
vol.addEventListener('input', () => { dragging = true; volNum.value = vol.value; });
vol.addEventListener('change', async () => { await act('volume', Number(vol.value)); dragging = false; });
// 直接輸入音量：按 Enter 或離開欄位時送出
volNum.addEventListener('change', () => {
  const v = Math.round(Number(volNum.value));
  if (!Number.isFinite(v) || !volNum.value.trim()) { volNum.value = state ? state.volume : 20; return; }
  const clamped = Math.min(Math.max(v, 1), 200);
  volNum.value = vol.value = clamped;
  if (!state || clamped !== state.volume) act('volume', clamped);
});
volNum.addEventListener('keydown', ev => { if (ev.key === 'Enter') { ev.preventDefault(); volNum.blur(); } });

// ───── 搜尋 / 點播 ─────
const q = $('q');
const isUrl = v => /^\s*<?https?:\/\//i.test(v);
const searchLabel = () => {
  $('search-btn').querySelector('span:last-child').textContent = isUrl(q.value) ? '加入佇列' : '搜尋';
  $('search-btn').querySelector('.ms').textContent = isUrl(q.value) ? 'playlist_add' : 'search';
};
q.addEventListener('input', searchLabel);

async function play(query, front, btn) {
  const voice = $('voice');
  if (!(state && state.active) && voice && !voice.value) { toast('請先選擇要加入的語音頻道'); voice.focus(); return; }
  if (btn) btn.disabled = true;
  busy = true;
  try {
    const r = await api('/play', { query, front, platform: $('platform').value, channel: voice ? voice.value : '' });
    if (r.state) apply(r.state);
    toast(r.ok ? r.message : r.error);
  } catch (e) { toast(e.message); }
  finally { busy = false; if (btn) btn.disabled = false; }
}

function renderResults(results) {
  const list = $('results');
  list.replaceChildren();
  results.forEach(t => {
    const row = el('div', 'list-row track-row');
    const text = el('div', 'list-text');
    const title = el(safeUrl(t.url) ? 'a' : 'div', 'title-s track-title', t.title);
    if (safeUrl(t.url)) { title.href = t.url; title.target = '_blank'; title.rel = 'noopener noreferrer'; }
    text.append(title, el('div', 'body-s supporting', `${t.source} · ${fmt(t.duration)}`));
    const btns = el('div', 'row-btns');
    const add = el('button', 'btn tonal sm');
    add.type = 'button'; add.append(ms('playlist_add'), el('span', null, '加入佇列'));
    add.addEventListener('click', () => play(t.url, false, add));
    const front = el('button', 'icon-btn sm');
    front.type = 'button'; front.title = '插隊（下一首播）'; front.setAttribute('aria-label', '插隊');
    front.append(ms('queue_play_next'));
    front.addEventListener('click', () => play(t.url, true, front));
    btns.append(front, add);
    row.append(thumb(t.thumbnail, 'track-art'), text, btns);
    list.append(row);
  });
}

$('music-search').addEventListener('submit', async ev => {
  ev.preventDefault();
  const value = q.value.trim();
  if (!value) return;
  const btn = $('search-btn');
  if (isUrl(value)) { await play(value, false, btn); q.value = ''; searchLabel(); return; }
  btn.disabled = true;
  const list = $('results');
  list.replaceChildren(el('div', 'empty', '搜尋中…'));
  try {
    const r = await api('/search', { query: value, platform: $('platform').value });
    if (r.ok) renderResults(r.results);
    else { list.replaceChildren(); toast(r.error); }
  } catch (e) { list.replaceChildren(); toast(e.message); }
  finally { btn.disabled = false; }
});

// 每 2 秒更新一次（分頁在背景時 10 秒），進度條每秒走
refresh();
setInterval(tick, 1000);
let timer = null;
const schedule = () => { clearInterval(timer); timer = setInterval(refresh, document.hidden ? 10000 : 2000); };
document.addEventListener('visibilitychange', () => { schedule(); if (!document.hidden) refresh(); });
schedule();
})();
