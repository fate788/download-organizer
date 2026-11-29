const byId = id => document.getElementById(id);
const entries = [
  { name: '活动预算.csv', type: 'CSV', target: '文档', kind: 'ready' },
  { name: '资料清单.txt', type: 'TXT', target: '文档', kind: 'ready' },
  { name: '报名须知.pdf', type: 'PDF', target: '文档', kind: 'conflict' },
  { name: '校园夜景.png', type: 'PNG', target: '图片', kind: 'ready' },
  { name: '参考资料.zip', type: 'ZIP', target: '压缩包', kind: 'ready' },
  { name: '正在下载.crdownload', type: 'TMP', target: '', kind: 'skipped' },
];
const current = { folder: 'root', organized: false };
const labels = { ready: '可整理', conflict: '同名，跳过', skipped: '下载中，跳过', stored: '已归类', existing: '原有文件' };
const example = { name: '报名须知.pdf', type: 'PDF', target: '文档', kind: 'existing' };

function text(tag, value, name) {
  const element = document.createElement(tag);
  if (name) element.className = name;
  element.textContent = value;
  return element;
}

function actualRows(folder) {
  if (folder === 'root') return entries.filter(row => !current.organized || row.kind !== 'ready');
  const moved = current.organized ? entries.filter(row => row.kind === 'ready' && row.target === folder)
    .map(row => ({ ...row, kind: 'stored' })) : [];
  return folder === '文档' ? [example, ...moved] : moved;
}

function rowFor(file) {
  const row = document.createElement('tr');
  const name = document.createElement('td');
  const status = document.createElement('td');
  const badge = text('span', labels[file.kind], 'badge');
  badge.dataset.kind = file.kind;
  name.append(text('span', file.type, 'type'), document.createTextNode(file.name));
  status.append(badge);
  row.append(name, text('td', file.target || '—'), status);
  return row;
}

function render(message) {
  const folder = current.folder;
  const rows = actualRows(folder);
  byId('files-title').textContent = folder === 'root' ? '文件预览' : folder;
  byId('directory-path').textContent = '示例目录 / 下载文件' + (folder === 'root' ? '' : ' / ' + folder);
  byId('root-count').textContent = actualRows('root').length;
  for (const item of document.querySelectorAll('[data-count]')) item.textContent = actualRows(item.dataset.count).length;
  for (const tab of document.querySelectorAll('[data-view]')) tab.setAttribute('aria-pressed', String(folder === tab.dataset.view));
  byId('summary').textContent = folder === 'root' ? current.organized ? '已整理 4 项 · 保留 2 项' : '可整理 4 项 · 跳过 2 项' : rows.length + ' 个文件';
  byId('apply').disabled = current.organized;
  byId('undo').disabled = !current.organized;
  const body = byId('entries');
  if (rows.length) body.replaceChildren(...rows.map(rowFor));
  else {
    const blank = document.createElement('tr');
    const cell = text('td', '这个分类目录目前为空。');
    cell.colSpan = 3;
    blank.append(cell);
    body.replaceChildren(blank);
  }
  if (message) byId('status').textContent = message;
}

for (const tab of document.querySelectorAll('[data-view]')) {
  tab.addEventListener('click', () => {
    current.folder = tab.dataset.view;
    render();
  });
}
const confirm = byId('confirm');
byId('apply').addEventListener('click', () => {
  if (!current.organized) {
    confirm.returnValue = '';
    confirm.showModal();
  }
});
confirm.addEventListener('close', () => {
  if (confirm.returnValue !== 'apply' || current.organized) return;
  current.organized = true;
  current.folder = 'root';
  render('已将 4 个文件放进对应目录。可以打开左侧目录查看，也可撤销。');
  byId('undo').focus();
});
byId('undo').addEventListener('click', () => {
  current.organized = false;
  current.folder = 'root';
  render('已将 4 个文件恢复到原位置。已有的同名 PDF 保留。');
  byId('apply').focus();
});
byId('reset').addEventListener('click', () => {
  current.organized = false;
  current.folder = 'root';
  render('示例已重置，可以重新体验。');
});
render('查看文件的去向，确认后再整理。');
