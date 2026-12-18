// 機器人設定：整組開關 ↔ 組內各指令開關同步，並更新「已啟用 n / m」
document.querySelectorAll('.cmd-group').forEach(group => {
  const master = group.querySelector('.group-switch');
  const items = [...group.querySelectorAll('input[name="enabled"]')];
  const count = group.querySelector('.cmd-group-count');
  const update = () => {
    const on = items.filter(i => i.checked).length;
    master.checked = on === items.length;
    master.indeterminate = on > 0 && on < items.length;
    count.textContent = `已啟用 ${on} / ${items.length} 個指令`;
  };
  master.addEventListener('change', () => { items.forEach(i => { i.checked = master.checked; }); update(); });
  items.forEach(i => i.addEventListener('change', update));
  update();
});

// 摺疊：預設收合，展開狀態記在瀏覽器（localStorage）
const OPEN_KEY = 'dcbot.cmdGroupsOpen';
const loadOpen = () => { try { return new Set(JSON.parse(localStorage.getItem(OPEN_KEY)) || []); } catch { return new Set(); } };
const openGroups = loadOpen();
const setOpen = (group, open, save = true) => {
  group.classList.toggle('collapsed', !open);
  group.querySelector('.cmd-group-toggle').setAttribute('aria-expanded', open);
  if (!save) return;
  open ? openGroups.add(group.dataset.group) : openGroups.delete(group.dataset.group);
  try { localStorage.setItem(OPEN_KEY, JSON.stringify([...openGroups])); } catch {}
};
document.querySelectorAll('.cmd-group').forEach(group => {
  setOpen(group, openGroups.has(group.dataset.group), false);
  group.querySelector('.cmd-group-toggle').addEventListener('click', () =>
    setOpen(group, group.classList.contains('collapsed')));
});
document.getElementById('cmd-expand-all')?.addEventListener('click', () =>
  document.querySelectorAll('.cmd-group').forEach(g => setOpen(g, true)));
document.getElementById('cmd-collapse-all')?.addEventListener('click', () =>
  document.querySelectorAll('.cmd-group').forEach(g => setOpen(g, false)));
