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

// Snackbar 4 秒後自動消失，並把網址上的 ?msg= 拿掉（重新整理不會再跳出）
const sb = document.querySelector('.snackbar');
if (sb) {
  setTimeout(() => { sb.classList.add('hide'); setTimeout(() => sb.remove(), 400); }, 4000);
  history.replaceState(null, '', location.pathname);
}
