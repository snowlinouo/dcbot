// 等級設定頁

// 升級公告：選「自訂頻道」才顯示頻道選單
const announce = document.getElementById('f_announce');
const channelField = document.getElementById('announce-channel-field');
function syncAnnounce() {
  channelField.hidden = announce.value !== 'channel';
  document.getElementById('f_level_message').readOnly = announce.value === 'off';  // 停用時仍保留文字（readOnly 會送出）
}
if (announce) { announce.addEventListener('change', syncAnnounce); syncAnnounce(); }

// 點參數插入到公告訊息的游標位置
const msg = document.getElementById('f_level_message');
document.querySelectorAll('.var-chip').forEach(chip => chip.addEventListener('click', () => {
  if (msg.readOnly) return;
  const text = chip.dataset.insert;
  const start = msg.selectionStart ?? msg.value.length, end = msg.selectionEnd ?? msg.value.length;
  msg.setRangeText(text, start, end, 'end');
  msg.focus();
}));

// 身分組獎勵：新增 / 移除
const rewards = document.getElementById('rewards');
const tpl = document.getElementById('reward-template');
document.getElementById('add-reward')?.addEventListener('click', () => {
  rewards.appendChild(tpl.content.cloneNode(true));
  rewards.lastElementChild.querySelector('input').focus();
});
rewards?.addEventListener('click', ev => {
  const btn = ev.target.closest('[data-remove-reward]');
  if (btn) btn.closest('.reward-row').remove();
});

// 經驗值倍率滑桿：更新填色、刻度標籤與讀屏文字
const multWrap = document.querySelector('.mult-slider');
if (multWrap) {
  const range = multWrap.querySelector('input[type=range]');
  const labels = [...multWrap.querySelectorAll('.mult-labels span')];
  const values = range.dataset.values.split(',');
  const last = labels.length - 1;
  labels.forEach((l, i) => { l.style.left = `${100 * i / last}%`; });
  const sync = () => {
    const i = Number(range.value);
    multWrap.style.setProperty('--f', i / last);
    labels.forEach((l, j) => l.classList.toggle('on', j === i));
    range.setAttribute('aria-valuetext', `x${values[i]}`);
  };
  range.addEventListener('input', sync);
  sync();
}
