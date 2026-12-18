(() => {
const form = document.getElementById('event-form');
if (!form) return;
const data = JSON.parse(document.getElementById('preview-data').textContent);
const $ = id => document.getElementById(id);
const val = id => ($(id) || {}).value || '';

// ── 插入可用參數：點選輸入框時在下方顯示選單，點選參數就插入到游標位置 ──
const menu = document.createElement('div');
menu.className = 'var-menu'; menu.hidden = true;
menu.setAttribute('role', 'dialog'); menu.setAttribute('aria-label', '插入可用參數');
menu.innerHTML = '<div class="var-menu-head"><span>插入可用參數</span>' +
  '<button type="button" class="icon-btn sm" data-close aria-label="關閉"><span class="ms">close</span></button></div>' +
  '<input type="text" class="var-search" placeholder="搜尋參數" aria-label="搜尋參數" autocomplete="off">' +
  '<div class="var-list" role="listbox"></div>';
document.body.append(menu);
const search = menu.querySelector('.var-search'), list = menu.querySelector('.var-list');
let target = null, closedFor = null;

function fillList() {
  const q = search.value.trim().toLowerCase();
  list.replaceChildren();
  for (const [key, desc] of data.menu[target.dataset.vars] || []) {
    if (q && !key.toLowerCase().includes(q) && !desc.toLowerCase().includes(q)) continue;
    const item = document.createElement('button');
    item.type = 'button'; item.className = 'var-item'; item.setAttribute('role', 'option'); item.dataset.key = key;
    const code = document.createElement('code'); code.textContent = key;
    const span = document.createElement('span'); span.textContent = desc;
    item.append(code, span); list.append(item);
  }
  if (!list.children.length) {
    const none = document.createElement('div'); none.className = 'var-empty'; none.textContent = '找不到符合的參數';
    list.append(none);
  }
}
function place() {
  const r = target.getBoundingClientRect();
  menu.style.width = Math.max(r.width, 260) + 'px';
  const left = Math.min(r.left, document.documentElement.clientWidth - menu.offsetWidth - 8);
  menu.style.left = (Math.max(8, left) + scrollX) + 'px';
  const below = r.bottom + 4, h = menu.offsetHeight;
  const top = below + h > innerHeight - 8 && r.top - h - 4 > 8 ? r.top - h - 4 : below;
  menu.style.top = (top + scrollY) + 'px';
}
function openMenu(t) {
  if (target !== t) search.value = '';
  target = t; closedFor = null;
  search.hidden = t.dataset.vars === 'url';  // 網址參數只有兩個，不用搜尋
  fillList(); menu.hidden = false; place();
}
function closeMenu() { menu.hidden = true; closedFor = target; }
function insert(key) {
  const t = target, end = t.selectionEnd ?? t.value.length;
  t.focus(); t.setRangeText(key, t.selectionStart ?? end, end, 'end');
  t.dispatchEvent(new Event('input', { bubbles: true }));
  closeMenu();
}
form.addEventListener('focusin', ev => {
  const t = ev.target.closest('.var-target');
  if (t && t !== closedFor) openMenu(t);
});
form.addEventListener('click', ev => {  // 關掉之後再點一次同一個輸入框，可以重新打開
  const t = ev.target.closest('.var-target');
  if (t && menu.hidden) openMenu(t);
});
// 按住選單時不讓輸入框失去游標位置
menu.addEventListener('mousedown', ev => { if (ev.target !== search) ev.preventDefault(); });
menu.addEventListener('click', ev => {
  const item = ev.target.closest('.var-item');
  if (item) insert(item.dataset.key);
  else if (ev.target.closest('[data-close]')) { closeMenu(); target.focus(); }
});
search.addEventListener('input', () => { fillList(); place(); });
search.addEventListener('keydown', ev => {
  if (ev.key === 'Enter') { ev.preventDefault(); const first = list.querySelector('.var-item'); if (first) insert(first.dataset.key); }
  if (ev.key === 'ArrowDown') { ev.preventDefault(); list.querySelector('.var-item')?.focus(); }
});
list.addEventListener('keydown', ev => {
  const items = [...list.querySelectorAll('.var-item')], i = items.indexOf(document.activeElement);
  if (ev.key === 'ArrowDown') { ev.preventDefault(); items[Math.min(i + 1, items.length - 1)]?.focus(); }
  if (ev.key === 'ArrowUp') { ev.preventDefault(); (i > 0 ? items[i - 1] : search.hidden ? items[0] : search).focus(); }
});
document.addEventListener('keydown', ev => {
  if (ev.key === 'Escape' && !menu.hidden) { closeMenu(); target.focus(); }
});
// 點到輸入框和選單以外的地方，或游標移到其他欄位時關閉
document.addEventListener('focusin', ev => {
  if (!menu.hidden && !menu.contains(ev.target) && !ev.target.closest?.('.var-target')) menu.hidden = true;
});
document.addEventListener('mousedown', ev => {
  if (!menu.hidden && !menu.contains(ev.target) && ev.target !== target) menu.hidden = true;
});
addEventListener('resize', () => { if (!menu.hidden) place(); });
addEventListener('scroll', () => { if (!menu.hidden) place(); }, { passive: true });

// Embed 開關
const embedOn = $('f_embed_enabled'), editor = $('embed-editor');
const syncEditor = () => { editor.hidden = !embedOn.checked; };
embedOn.addEventListener('change', syncEditor); syncEditor();

// 顏色
function setColor(c) {
  $('f_color').value = c; $('color-label').textContent = c || '未設定';
  if (c) $('f_color_picker').value = c;
  document.querySelectorAll('.swatch[data-color]').forEach(s => s.classList.toggle('selected', s.dataset.color.toLowerCase() === c.toLowerCase()));
  render();
}
document.querySelectorAll('.swatch[data-color]').forEach(s => s.addEventListener('click', () => setColor(s.dataset.color)));
$('f_color_picker').addEventListener('input', ev => setColor(ev.target.value.toUpperCase()));

// 欄位：新增 / 移除 / 排序 / 並排
const fields = $('fields');
function renumber() {
  fields.querySelectorAll('.field-label').forEach((l, i) => l.textContent = '欄位 ' + (i + 1));
  $('add-field').disabled = fields.children.length >= 25;
}
$('add-field').addEventListener('click', () => {
  fields.append($('field-template').content.firstElementChild.cloneNode(true)); renumber(); render();
});
fields.addEventListener('click', ev => {
  const item = ev.target.closest('.field-item'); if (!item) return;
  const mv = ev.target.closest('[data-move]');
  if (mv) {
    const sib = mv.dataset.move === '-1' ? item.previousElementSibling : item.nextElementSibling;
    if (sib) mv.dataset.move === '-1' ? fields.insertBefore(item, sib) : fields.insertBefore(sib, item);
  } else if (ev.target.closest('[data-remove]')) item.remove();
  renumber(); render();
});
fields.addEventListener('change', ev => {
  if (ev.target.classList.contains('inline-toggle'))
    ev.target.closest('.field-item').querySelector('input[name=field_inline]').value = ev.target.checked ? '1' : '0';
});
renumber();

// ── 預覽 ──
const V = data.vars, MENTION = data.names;
const OPEN = '', CLOSE = '';
const sub = text => (text || '').replace(/\{[a-z_]+\}/g, m => m in MENTION ? OPEN + MENTION[m] + CLOSE : (m in V ? V[m] : m));
const url = text => { const u = sub(text).trim(); return /^https?:\/\/\S+$/.test(u) ? u : ''; };
const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
const img = (src, cls) => { const i = el('img', cls); i.src = src; i.alt = ''; return i; };
function rich(node, text) {
  for (const part of sub(text).split(/(\*\*[^*]+?\*\*)/)) {
    let target = node, s = part;
    if (/^\*\*[^*]+?\*\*$/.test(part)) { target = el('strong'); node.append(target); s = part.slice(2, -2); }
    for (const seg of s.split(new RegExp('(' + OPEN + '[^' + CLOSE + ']*' + CLOSE + ')'))) {
      if (seg.startsWith(OPEN)) target.append(el('span', 'mention', seg.slice(1, -1)));
      else if (seg) target.append(seg);
    }
  }
  return node;
}
const now = () => '今天 ' + new Date().toLocaleTimeString('zh-TW', {hour: 'numeric', minute: '2-digit'});

function buildEmbed() {
  const title = sub(val('f_title')).trim(), desc = val('f_description').trim();
  const author = sub(val('f_author_name')).trim(), footer = sub(val('f_footer_text')).trim();
  const thumb = url(val('f_thumbnail')), image = url(val('f_image')), footIcon = url(val('f_footer_icon'));
  const items = [...fields.querySelectorAll('.field-item')].map(f => ({
    name: f.querySelector('[name=field_name]').value.trim(), value: f.querySelector('[name=field_value]').value.trim(),
    inline: f.querySelector('.inline-toggle').checked })).filter(f => f.name || f.value);
  if (!(title || desc || author || footer || thumb || image || items.length)) return null;

  const box = el('div', 'dc-embed');
  box.style.borderLeftColor = val('f_color') || 'var(--dc-embed-border)';
  const main = el('div', 'dc-embed-main');
  if (author) {
    const row = el('div', 'dc-author'), ai = url(val('f_author_icon'));
    if (ai) row.append(img(ai, 'dc-author-icon'));
    row.append(el('span', url(val('f_author_url')) ? 'dc-link' : '', author));
    main.append(row);
  }
  if (title) main.append(el('div', 'dc-title' + (url(val('f_url')) ? ' dc-link' : ''), title));
  if (desc) main.append(rich(el('div', 'dc-desc'), desc));
  if (items.length) {
    const grid = el('div', 'dc-fields');
    for (const f of items) {
      const cell = el('div', 'dc-field' + (f.inline ? ' inline' : ''));
      cell.append(rich(el('div', 'dc-field-name'), f.name || '​'), rich(el('div', 'dc-field-value'), f.value || '​'));
      grid.append(cell);
    }
    main.append(grid);
  }
  if (image) main.append(img(image, 'dc-image'));
  const ts = $('f_timestamp').checked;
  if (footer || footIcon || ts) {
    const row = el('div', 'dc-footer');
    if (footIcon) row.append(img(footIcon, 'dc-footer-icon'));
    row.append(el('span', '', [footer, ts ? now() : ''].filter(Boolean).join(' • ')));
    main.append(row);
  }
  box.append(main);
  if (thumb) box.append(img(thumb, 'dc-thumb'));
  return box;
}

function render() {
  const root = $('dc-preview'); root.textContent = '';
  const msg = el('div', 'dc-msg');
  msg.append(img(data.bot.avatar, 'avatar dc-avatar'));
  const body = el('div', 'dc-body');
  const head = el('div', 'dc-head');
  head.append(el('span', 'dc-name', data.bot.name), el('span', 'bot-tag', 'APP'), el('span', 'dc-time', now()));
  body.append(head);
  const content = val('f_content').trim();
  if (content) body.append(rich(el('div', 'dc-content'), content));
  const embed = embedOn.checked ? buildEmbed() : null;
  if (embed) body.append(embed);
  if (!content && !embed) body.append(el('div', 'dc-empty', '（沒有內容，這則訊息不會發送）'));
  msg.append(body); root.append(msg);
}
form.addEventListener('input', render);
form.addEventListener('change', render);
setColor(val('f_color'));  // 會順便畫出第一次的預覽
})();
