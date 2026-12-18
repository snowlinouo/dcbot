// 點選自訂表情
const emojiInput = document.getElementById('echo_emoji');
function markEmoji() {
  document.querySelectorAll('.emoji').forEach(b => b.classList.toggle('selected', emojiInput && b.dataset.name === emojiInput.value));
}
document.querySelectorAll('.emoji').forEach(b => b.addEventListener('click', () => { emojiInput.value = b.dataset.name; markEmoji(); }));
if (emojiInput) { emojiInput.addEventListener('input', markEmoji); markEmoji(); }

// 全部取消勾選
const clr = document.getElementById('clear-channels');
if (clr) clr.addEventListener('click', () => document.querySelectorAll('input[name=echo_channels]').forEach(c => c.checked = false));

// 刪除前確認
document.querySelectorAll('form[data-confirm]').forEach(f => f.addEventListener('submit', ev => {
  if (!confirm(f.dataset.confirm)) ev.preventDefault();
}));
document.querySelectorAll('button[data-confirm]').forEach(b => b.addEventListener('click', ev => {
  if (!confirm(b.dataset.confirm)) ev.preventDefault();
}));

// 伺服器切換選單：點外面關閉
document.addEventListener('click', ev => {
  document.querySelectorAll('details.guild-switch[open]').forEach(d => { if (!d.contains(ev.target)) d.open = false; });
});

// 手機版功能選單：按鈕開關，點外面或按 Esc 關閉；和伺服器選單同時只開一個
const navWrap = document.querySelector('.nav-wrap');
if (navWrap) {
  const toggle = navWrap.querySelector('.nav-toggle');
  const setNav = open => { navWrap.classList.toggle('open', open); toggle.setAttribute('aria-expanded', open); };
  toggle.addEventListener('click', () => {
    const open = !navWrap.classList.contains('open');
    if (open) document.querySelectorAll('details.guild-switch[open]').forEach(d => d.open = false);
    setNav(open);
  });
  document.addEventListener('click', ev => { if (!navWrap.contains(ev.target)) setNav(false); });
  document.addEventListener('keydown', ev => { if (ev.key === 'Escape') setNav(false); });
}

// Snackbar 4 秒後自動消失，並把網址上的 ?msg= 拿掉（重新整理不會再跳出）
const sb = document.querySelector('.snackbar');
if (sb) {
  setTimeout(() => { sb.classList.add('hide'); setTimeout(() => sb.remove(), 400); }, 4000);
  history.replaceState(null, '', location.pathname);
}

// 多選選擇器：把 <div class="checks" data-picker="名稱"> 裡的勾選框變成「已選標籤 + 搜尋下拉選單」。
// 勾選框本身留著（隱藏）並跟著同步，表單送出的內容不變；沒有 JS 時就是原本的勾選清單。
const PICKER_ICONS = { text: 'tag', voice: 'volume_up', stage: 'podcasts', forum: 'forum', role: 'alternate_email' };
function pickerIcon(kind) {
  const s = document.createElement('span');
  s.className = 'ms'; s.setAttribute('aria-hidden', 'true'); s.textContent = PICKER_ICONS[kind] || 'tag';
  return s;
}
document.querySelectorAll('.checks[data-picker]').forEach(list => {
  const noun = list.dataset.picker;
  const items = [...list.querySelectorAll('label.check')].map(label => ({
    input: label.querySelector('input'), kind: label.dataset.kind, name: label.dataset.label,
    group: label.dataset.group || '', color: label.dataset.color || '',
  }));
  list.hidden = true;

  const picker = document.createElement('div');
  picker.className = 'picker';
  const box = document.createElement('div');
  box.className = 'picker-box';
  const chips = document.createElement('div');
  chips.className = 'picker-chips';
  const search = document.createElement('input');
  search.type = 'text'; search.className = 'picker-search'; search.placeholder = `搜尋${noun}`;
  search.setAttribute('aria-label', `搜尋${noun}`); search.autocomplete = 'off';
  const add = pickerIcon('');
  add.textContent = 'add_circle'; add.classList.add('picker-add');
  box.append(chips, add, search);

  const menu = document.createElement('div');
  menu.className = 'picker-menu'; menu.hidden = true; menu.setAttribute('role', 'listbox');
  menu.setAttribute('aria-multiselectable', 'true');
  picker.append(box, menu);
  list.after(picker);

  function label(item, el) {
    const ic = pickerIcon(item.kind);
    if (item.color) ic.style.color = item.color;
    const name = document.createElement('span');
    name.className = 'picker-name'; name.textContent = item.name;
    if (item.color) name.style.color = item.color;
    el.append(ic, name);
  }

  function renderChips() {
    chips.replaceChildren();
    items.filter(i => i.input.checked).forEach(item => {
      const chip = document.createElement('span');
      chip.className = 'picker-chip';
      const x = document.createElement('button');
      x.type = 'button'; x.className = 'picker-x'; x.title = `移除 ${item.name}`;
      x.setAttribute('aria-label', `移除 ${item.name}`);
      x.append(pickerIcon('')); x.firstChild.textContent = 'close';
      x.addEventListener('click', ev => { ev.stopPropagation(); item.input.checked = false; update(); });
      chip.append(x);
      label(item, chip);
      chips.append(chip);
    });
    search.placeholder = items.some(i => i.input.checked) ? `搜尋${noun}` : `選擇${noun}…`;
  }

  function renderMenu() {
    const q = search.value.trim().toLowerCase();
    menu.replaceChildren();
    const head = document.createElement('div');
    head.className = 'picker-head'; head.textContent = '選項';
    const all = document.createElement('button');
    all.type = 'button'; all.className = 'picker-opt picker-all';
    const allChecked = items.every(i => i.input.checked);
    all.append(pickerIcon('')); all.firstChild.textContent = allChecked ? 'remove_circle' : 'add_circle';
    all.append(document.createTextNode(allChecked ? `移除全部${noun}` : `新增全部${noun}`));
    all.addEventListener('click', () => { items.forEach(i => i.input.checked = !allChecked); update(); });
    const sub = document.createElement('div');
    sub.className = 'picker-head'; sub.textContent = noun;
    menu.append(head, all, sub);

    const shown = items.filter(i => !q || i.name.toLowerCase().includes(q) || i.group.toLowerCase().includes(q));
    let lastGroup = null;
    shown.forEach(item => {
      if (item.group !== lastGroup && items.some(i => i.group)) {
        lastGroup = item.group;
        if (item.group) {
          const g = document.createElement('div');
          g.className = 'picker-group'; g.textContent = item.group;
          menu.append(g);
        }
      }
      const opt = document.createElement('button');
      opt.type = 'button'; opt.className = 'picker-opt' + (item.input.checked ? ' selected' : '');
      opt.setAttribute('role', 'option'); opt.setAttribute('aria-selected', item.input.checked);
      const tick = document.createElement('span');
      tick.className = 'picker-tick';
      opt.append(tick);
      label(item, opt);
      opt.addEventListener('click', () => { item.input.checked = !item.input.checked; update(); search.focus(); });
      menu.append(opt);
    });
    if (!shown.length) {
      const empty = document.createElement('div');
      empty.className = 'picker-empty'; empty.textContent = `找不到符合的${noun}`;
      menu.append(empty);
    }
  }

  function update() { renderChips(); if (!menu.hidden) renderMenu(); }
  function open() { if (menu.hidden) { menu.hidden = false; picker.classList.add('open'); renderMenu(); } }
  function close() { menu.hidden = true; picker.classList.remove('open'); search.value = ''; }

  box.addEventListener('click', () => { search.focus(); open(); });
  search.addEventListener('focus', open);
  search.addEventListener('input', () => { open(); renderMenu(); });
  search.addEventListener('keydown', ev => {
    if (ev.key === 'Escape') { close(); search.blur(); }
    if (ev.key === 'Enter') {  // Enter：選第一個搜尋結果，不送出表單
      ev.preventDefault();
      const first = menu.querySelector('.picker-opt:not(.picker-all)');
      if (first && search.value.trim()) first.click();
    }
    if (ev.key === 'Backspace' && !search.value) {  // 空白時倒退鍵：移除最後一個
      const last = items.filter(i => i.input.checked).pop();
      if (last) { last.input.checked = false; update(); }
    }
  });
  // 用 composedPath：點選項後選單會重畫，被點的元素已經不在畫面上，用 contains 會誤判成點到外面
  document.addEventListener('click', ev => { if (!ev.composedPath().includes(picker)) close(); });
  renderChips();
});

// 底部儲存條：<form data-savebar> 的內容一有變更，就從下方跳出「偵測到變更！請儲存或取消。」
// 原本的儲存按鈕（data-savebar-hide）在有 JS 時隱藏；沒有 JS 時照舊用原本的按鈕儲存。
document.querySelectorAll('form[data-savebar]').forEach(form => {
  document.querySelectorAll(`[data-savebar-hide="${form.id}"]`).forEach(el => el.hidden = true);
  const actions = document.querySelectorAll('.actions');
  actions.forEach(a => { if (![...a.children].some(c => !c.hidden)) a.hidden = true; });

  const bar = document.createElement('div');
  bar.className = 'savebar'; bar.setAttribute('role', 'status'); bar.setAttribute('aria-live', 'polite');
  bar.innerHTML = '<span class="savebar-text">偵測到變更！請儲存或取消。</span>'
    + '<button type="button" class="btn text savebar-cancel">取消</button>'
    + '<button type="button" class="btn filled savebar-save"><span class="ms" aria-hidden="true">save</span>儲存</button>';
  document.body.append(bar);
  // 從內容欄左邊開始，寬度和一般內容欄一樣；窄螢幕時左右各留 16px
  const content = form.closest('.content') || document.querySelector('.content');
  const layout = content && content.closest('.layout');
  function place() {
    if (!content || !layout || innerWidth <= 840) { bar.style.left = bar.style.right = bar.style.width = ''; return; }
    const pad = parseFloat(getComputedStyle(content).paddingLeft) || 0;
    const left = content.getBoundingClientRect().left + pad;
    bar.style.left = `${left}px`;
    bar.style.right = 'auto';
    // 一律用一般內容欄的寬度（.content 的 max-width 960px，扣掉左右內距），每一頁長度相同
    bar.style.width = `${Math.min(960 - 2 * pad, layout.getBoundingClientRect().right - pad - left)}px`;
  }
  place();
  window.addEventListener('resize', place);

  const state = () => [...new FormData(form)].filter(([k]) => k !== 'csrf')
    .map(([k, v]) => `${k}=${typeof v === 'string' ? v : v.name}`).join('&');
  let initial = null, dirty = false, submitting = false;

  function check() {
    if (initial === null) return;
    const now = state() !== initial;
    if (now === dirty) return;
    dirty = now;
    bar.classList.toggle('show', dirty);
    document.body.classList.toggle('has-savebar', dirty);
  }
  // 等各頁自己的 JS 跑完（例如預覽、選擇器初始化）再記下原始狀態
  window.addEventListener('load', () => setTimeout(() => { initial = state(); }, 200));
  ['input', 'change', 'click', 'keyup'].forEach(t => document.addEventListener(t, () => setTimeout(check, 0), true));
  setInterval(check, 800);  // 保險：有些欄位是程式改的，不會觸發事件

  bar.querySelector('.savebar-save').addEventListener('click', () => {
    if (!form.reportValidity()) return;
    submitting = true;
    form.requestSubmit();
  });
  bar.querySelector('.savebar-cancel').addEventListener('click', () => {
    submitting = true;
    location.replace(location.pathname);  // 重新載入 = 回到上次儲存的設定
  });
  form.addEventListener('submit', () => { submitting = true; });
  window.addEventListener('beforeunload', ev => {
    if (dirty && !submitting) { ev.preventDefault(); ev.returnValue = ''; }
  });
});
