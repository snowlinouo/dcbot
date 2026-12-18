// 指令介紹頁：分類篩選、搜尋、複製指令

const search = document.getElementById('cmd-search');
const rows = [...document.querySelectorAll('.cmd-row')];
const mods = [...document.querySelectorAll('.cmd-mod')];
const empty = document.getElementById('cmd-empty');
const total = document.getElementById('cmd-total');
let cat = 'all';

function apply() {
  const q = search.value.trim().toLowerCase();
  let shown = 0;
  rows.forEach(r => {
    const ok = (cat === 'all' || r.dataset.cat === cat) && (!q || r.dataset.search.includes(q));
    r.hidden = !ok;
    if (ok) shown++;
  });
  empty.hidden = shown > 0;
  total.textContent = `${shown} 個指令`;
}

function selectCat(value) {
  cat = value;
  mods.forEach(m => m.classList.toggle('active', m.dataset.cat === value));
  apply();
}

mods.forEach(m => m.addEventListener('click', () => {
  selectCat(m.dataset.cat);
  history.replaceState(null, '', location.pathname + (cat === 'all' ? '' : `?cat=${cat}`));
  if (window.scrollY > 200) window.scrollTo({ top: 0, behavior: 'smooth' });
}));
search.addEventListener('input', apply);

// 複製指令
document.querySelectorAll('.cmd-copy').forEach(btn => btn.addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(btn.dataset.copy);
    const ic = btn.querySelector('.ms');
    ic.textContent = 'check';
    setTimeout(() => { ic.textContent = 'content_copy'; }, 1500);
  } catch { /* 沒有剪貼簿權限就算了 */ }
}));

// 從 /help 的連結（#cmd-名稱）進來時，顯示全部並標亮那個指令
function highlight() {
  const id = decodeURIComponent(location.hash.slice(1));
  const el = id && document.getElementById(id);
  if (el && el.classList.contains('cmd-row')) {
    if (el.hidden) { search.value = ''; selectCat('all'); }
    el.scrollIntoView({ block: 'start' });
    el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash');
  }
}
window.addEventListener('hashchange', highlight);

const startCat = new URLSearchParams(location.search).get('cat');
if (startCat && mods.some(m => m.dataset.cat === startCat)) selectCat(startCat);
highlight();
