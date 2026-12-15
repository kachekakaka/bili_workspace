import { once } from '../core/lifecycle.mjs';
import { takeLibraryOpenRequest } from '../core/library-navigation.mjs';
import { resourceKey } from '../core/resource-cache.mjs';
import {
  bindCoverFallback,
  bindDialogCancel,
  coverUrl,
  esc,
  formatBytes,
  groupOptions,
  modalActions,
  qualityOptions,
} from './shared.mjs';

const UNTAGGED = '__untagged__';
export const LIBRARY_SELECTION_LIMIT = 100;

export function selectLibraryItems(selected, ids) {
  const next = new Set([...selected, ...ids]);
  if (next.size > LIBRARY_SELECTION_LIMIT) return false;
  for (const id of ids) selected.add(id);
  return true;
}
const SORT_ALIASES = Object.freeze({
  newest: ['newest', 'desc'],
  oldest: ['newest', 'asc'],
  recent: ['recent', 'desc'],
  title: ['title', 'asc'],
  size: ['size', 'desc'],
});
const SORT_FIELDS = new Set(['newest', 'recent', 'title', 'duration', 'size', 'group', 'tag']);
const OLD_COLORS = Object.freeze({
  '夯': '#dc2626',
  '顶级': '#7c3aed',
  '人上人': '#2563eb',
  'NPC': '#64748b',
  '不要': '#111827',
});
const DEFAULT_COLORS = Object.freeze({
  '夯': '#d4a017',
  '顶级': '#7c3aed',
  '人上人': '#2563eb',
  'NPC': '#0f766e',
  '不要': '#dc2626',
});
function fileRow(file, selected) {
  const progress = file.watch_position > 1 ? ` · 已看 ${Math.round(file.watch_position)} 秒` : '';
  return `<div class="file-row"><div><strong>${esc(file.filename)}</strong><div class="metric-foot">${file.kind === 'compatible' ? '兼容副本' : '原始文件'} · ${formatBytes(file.size)}${progress}</div></div><button type="button" class="btn small ${selected ? 'primary' : ''}" data-enh-play-file="${esc(file.id)}">播放</button></div>`;
}

function watchTranscodes({ api, url, media, body, signal, updateCopy }) {
  const button = body.querySelector('#enhGenerateCompatible');
  const status = body.querySelector('#enhCompatibleStatus');
  const jobs = new Map((media.active_transcodes || []).map(job => [job.source_file_id, job]));
  let selected;
  let timer;
  let reading;
  let delay = 1500;

  function cancelRead() {
    clearTimeout(timer);
    reading?.abort();
    reading = null;
  }
  function render(message = '') {
    button.disabled = jobs.has(selected.id) || selected.kind === 'compatible'
      || !/\.(mp4|mkv|flv|webm|mov|ts|m4v)$/i.test(selected.filename || '');
    status.textContent = message;
  }
  function observe(fileId, job) {
    if (signal.aborted) return;
    if (job.status === 'failed') jobs.delete(fileId);
    else jobs.set(fileId, job);
    if (selected.id !== fileId) return;
    cancelRead();
    delay = 1500;
    if (job.status === 'failed') {
      render(`${job.error || job.progress_message || '兼容副本生成失败'}；可重试`);
    } else if (job.status === 'submitting') {
      render('正在提交兼容副本任务…');
    } else if (job.status === 'success' || job.status === 'unknown') {
      render(job.status === 'success' ? '兼容副本已生成，正在更新文件列表…' : '正在确认提交结果…');
      void read();
    } else {
      render(job.progress_message || (job.status === 'queued' ? '等待生成兼容副本' : '正在生成兼容副本'));
      timer = setTimeout(read, delay);
    }
  }
  async function read() {
    const fileId = selected.id;
    const job = jobs.get(fileId);
    if (!job || job.status === 'submitting' || signal.aborted || reading) return;
    clearTimeout(timer);
    const controller = new AbortController();
    reading = controller;
    const refresh = job.status === 'success' || job.status === 'unknown';
    try {
      const path = refresh ? url : `/api/transcodes/${encodeURIComponent(job.id)}`;
      const { data } = await api(path, { signal: controller.signal });
      if (reading !== controller) return;
      reading = null;
      if (!refresh) {
        observe(fileId, data);
        return;
      }
      for (const file of data.files || []) {
        if (file.kind === 'compatible' && (!job.output_file_id || file.id === job.output_file_id)) {
          updateCopy(file);
        }
      }
      const active = data.active_transcodes?.find(item => item.source_file_id === fileId);
      if (active) {
        observe(fileId, active);
        return;
      }
      jobs.delete(fileId);
      if (job.status === 'unknown') render('未查到进行中的转码，提交结果未知，请查看文件列表');
      else if (data.files?.some(file => file.id === job.output_file_id)) render('兼容副本已生成，请在文件列表中选择播放');
      else render('转码已完成，副本记录暂不可用');
    } catch (error) {
      if (reading !== controller) return;
      reading = null;
      if ([401, 403, 404].includes(error.status)) {
        jobs.delete(fileId);
        render(error.message);
        return;
      }
      render(job.status === 'success' ? '兼容副本已生成，正在恢复文件列表…' : '暂时无法查询，正在自动恢复…');
      timer = setTimeout(read, delay);
      delay = Math.min(delay * 2, 30000);
    }
  }
  button.addEventListener('click', async () => {
    const fileId = selected.id;
    if (button.disabled || jobs.has(fileId)) return;
    observe(fileId, { status: 'submitting' });
    try {
      const { data } = await api(`${url}/compatible`, { method: 'POST', body: { file_id: fileId }, signal });
      observe(fileId, data);
    } catch (error) {
      if (signal.aborted) return;
      if (!error.status || error.code === 'invalid_response' || (error.status >= 500 && error.status !== 503)) {
        observe(fileId, { status: 'unknown' });
      } else {
        jobs.delete(fileId);
        if (selected.id === fileId) render(error.message);
      }
    }
  }, { signal });
  window.addEventListener('online', read, { signal });
  signal.addEventListener('abort', cancelRead, { once: true });
  return file => {
    cancelRead();
    selected = file;
    const job = jobs.get(file.id);
    if (job) observe(file.id, job);
    else render();
  };
}

function mountLibraryPlayer({ api, url, media, body, signal, initial }) {
  const player = body.querySelector('#enhMediaPlayer');
  const status = body.querySelector('#enhCompatibleStatus');
  const files = media.files;
  const list = body.querySelector('.file-list');
  let current;
  let load;
  let lastSave = 0;
  const buttons = () => list.querySelectorAll('[data-enh-play-file]');
  const updateCopy = fresh => {
    const existing = files.find(file => file.id === fresh.id);
    const row = [...buttons()].find(node => node.dataset.enhPlayFile === fresh.id)?.closest('.file-row');
    if (existing) {
      if (existing === current) fresh.watch_position = current.watch_position;
      Object.assign(existing, fresh);
    } else files.push(fresh);
    const html = fileRow(fresh, current.id === fresh.id);
    if (row) row.outerHTML = html;
    else list.insertAdjacentHTML('beforeend', html);
  };
  const select = watchTranscodes({ api, url, media, body, signal, updateCopy });

  function save() {
    if (!load?.ready || player.error || !Number.isFinite(player.duration) || player.duration <= 0) return;
    current.watch_position = player.currentTime;
    current.watch_duration = player.duration;
    api(`${url}/progress`, {
      method: 'PUT',
      body: { file_id: current.id, position_sec: player.currentTime, duration_sec: player.duration },
    }).catch(() => {});
  }
  async function recover(source) {
    if (source.refreshing || source !== load || signal.aborted) return;
    if (!source.version) {
      if (!status.textContent) status.textContent = '当前文件无法播放；视频编码不兼容时可生成兼容副本';
      return;
    }
    source.refreshing = true;
    try {
      const { data } = await api(url, { signal: source.controller.signal });
      if (load !== source || signal.aborted) return;
      const fresh = data.files?.find(file => file.id === current.id);
      if (fresh?.content_version && fresh.content_version !== source.version) {
        updateCopy(fresh);
        open(current, source.playing, source.position);
      } else if (player.error) status.textContent = '当前兼容副本无法播放';
    } catch {
      if (load === source && !signal.aborted) status.textContent = '暂时无法刷新兼容副本';
    } finally {
      source.refreshing = false;
    }
  }
  function open(file, play, resume) {
    load?.controller.abort();
    player.pause();
    current = file;
    const source = {
      controller: new AbortController(), version: file.content_version,
      playing: play, position: resume ?? Number(file.watch_position || 0), ready: false,
    };
    load = source;
    const options = { signal: source.controller.signal };
    player.addEventListener('loadedmetadata', () => {
      const position = source.position;
      if (Number.isFinite(player.duration) && (resume !== undefined
        || (position > 1 && position < player.duration - 2))) {
        player.currentTime = Math.min(position, player.duration);
      }
      source.ready = true;
    }, { ...options, once: true });
    player.addEventListener('play', () => { source.playing = true; }, options);
    player.addEventListener('pause', () => {
      if (!source.ready || player.error || !player.paused) return;
      source.playing = false;
      save();
    }, options);
    const remember = () => {
      if (source.ready && !player.error) source.position = player.currentTime;
    };
    player.addEventListener('seeking', remember, options);
    player.addEventListener('timeupdate', () => {
      remember();
      if (source.ready && Date.now() - lastSave > 8000) {
        lastSave = Date.now();
        save();
      }
    }, options);
    player.addEventListener('ended', save, options);
    player.addEventListener('error', () => void recover(source), options);
    player.addEventListener('stalled', () => {
      if (source.version && player.seeking) void recover(source);
    }, options);
    const stream = `/api/media/${encodeURIComponent(file.id)}`;
    player.src = `${stream}/stream${source.version ? `?v=${encodeURIComponent(source.version)}` : ''}`;
    body.querySelector('#enhDownloadCurrent').href = `${stream}/download`;
    for (const node of buttons()) node.classList.toggle('primary', node.dataset.enhPlayFile === file.id);
    select(file);
    if (play) player.play().catch(() => {});
  }
  list.addEventListener('click', event => {
    const id = event.target.closest('[data-enh-play-file]')?.dataset.enhPlayFile;
    const file = files.find(item => item.id === id);
    if (!file) return;
    save();
    open(file, true);
  }, { signal });
  signal.addEventListener('abort', () => {
    load.controller.abort();
    player.pause();
    player.removeAttribute('src');
    player.load();
  }, { once: true });
  open(initial, false);
  return save;
}

const libraryState = {
  page: 1,
  data: null,
  selected: new Set(),
  q: '',
  groupId: '',
  sort: 'newest',
  codec: '',
  minHeight: 0,
  watched: '',
  tag: '',
};

export function clearLibrarySessionState() {
  libraryState.selected.clear();
  Object.assign(libraryState, {
    page: 1,
    data: null,
    q: '',
    groupId: '',
    sort: 'newest',
    codec: '',
    minHeight: 0,
    watched: '',
    tag: '',
  });
}

export function splitLibrarySort(value) {
  const text = String(value || 'newest');
  if (SORT_ALIASES[text]) return [...SORT_ALIASES[text]];
  const match = text.match(/^(newest|recent|title|duration|size|group|tag)_(asc|desc)$/);
  return match ? [match[1], match[2]] : ['newest', 'desc'];
}

export function librarySortValue(field, direction) {
  const safeField = SORT_FIELDS.has(field) ? field : 'newest';
  return `${safeField}_${direction === 'asc' ? 'asc' : 'desc'}`;
}

function safeColor(value) {
  return /^#[0-9a-fA-F]{3,8}$/.test(String(value || '')) ? String(value) : '#64748b';
}

export function libraryTagColor(tag) {
  const name = String(tag?.name || tag || '');
  const configured = String(tag?.color || '').toLowerCase();
  const old = String(OLD_COLORS[name] || '').toLowerCase();
  if (DEFAULT_COLORS[name] && (!configured || configured === old)) return DEFAULT_COLORS[name];
  return safeColor(tag?.color || DEFAULT_COLORS[name] || '#64748b');
}

export function libraryResponseSignature(data) {
  const value = data || {};
  return JSON.stringify([
    value.page,
    value.pages,
    value.total,
    (value.items || []).map(item => [
      item.id,
      item.source_key,
      item.title,
      item.cover,
      item.duration_text,
      item.author,
      item.bvid,
      item.group_id,
      item.group_name,
      item.total_size,
      item.watch_position,
      item.watch_duration,
      item.selected_quality,
      item.selected_resolution,
      item.selected_codec,
      item.primary_file_id,
      item.tags,
    ]),
  ]);
}

function libraryQuery() {
  return {
    page: Math.max(1, Number(libraryState.page || 1)),
    page_size: 36,
    q: libraryState.q,
    group_id: libraryState.groupId,
    sort: libraryState.sort,
    codec: libraryState.codec,
    min_height: Number(libraryState.minHeight || 0),
    watched: libraryState.watched,
    tag: libraryState.tag,
  };
}

function tagOptions(tags, selected = '', includeAll = false) {
  const prefix = includeAll ? '<option value="">全部标签</option><option value="__untagged__">无标签</option>' : '<option value="">选择标签</option>';
  return prefix + (tags || []).map(tag => (
    `<option value="${esc(tag.name)}" ${String(tag.name) === String(selected) ? 'selected' : ''}>${esc(tag.name)}</option>`
  )).join('');
}

function tagChips(tags, sourceKey, selectedTags = []) {
  const selected = new Set((selectedTags || []).map(value => String(value).toLowerCase()));
  return `<div class="enh-tag-row" data-tag-row="${esc(sourceKey)}">${(tags || []).map(tag => {
    const active = selected.has(String(tag.name).toLowerCase());
    return `<button type="button" class="enh-tag-chip ${active ? 'active' : ''}" style="--tag-color:${libraryTagColor(tag)}" data-tag-key="${esc(sourceKey)}" data-tag-name="${esc(tag.name)}" aria-pressed="${active ? 'true' : 'false'}">${esc(tag.name)}</button>`;
  }).join('')}</div>`;
}

function groupFilterChips(groups) {
  const current = String(libraryState.groupId || '');
  return `<button type="button" class="enh-filter-chip ${current ? '' : 'active'}" data-library-group-chip="">全部分组</button>${(groups || []).map(group => (
    `<button type="button" class="enh-filter-chip ${String(group.id) === current ? 'active' : ''}" data-library-group-chip="${esc(group.id)}">${esc(group.display_name)}</button>`
  )).join('')}`;
}

function tagFilterChips(tags) {
  const current = String(libraryState.tag || '');
  const all = `<button type="button" class="enh-filter-chip ${current ? '' : 'active'}" data-library-tag-chip="">全部标签</button>`;
  const untagged = `<button type="button" class="enh-filter-chip enh-untagged-chip ${current === UNTAGGED ? 'active' : ''}" data-library-tag-chip="${UNTAGGED}">无标签</button>`;
  const values = (tags || []).map(tag => (
    `<button type="button" class="enh-filter-chip enh-colored-filter-chip ${String(tag.name) === current ? 'active' : ''}" style="--tag-color:${libraryTagColor(tag)}" data-library-tag-chip="${esc(tag.name)}">${esc(tag.name)}</button>`
  )).join('');
  return all + untagged + values;
}

function paginationHtml(page, pages) {
  const total = Math.max(1, Number(pages || 1));
  const current = Math.max(1, Math.min(total, Number(page || 1)));
  const wanted = new Set([1, total, current - 2, current - 1, current, current + 1, current + 2]);
  const values = [...wanted].filter(value => value >= 1 && value <= total).sort((a, b) => a - b);
  const controls = [];
  let previous = 0;
  for (const value of values) {
    if (previous && value - previous > 1) controls.push('<span class="enh-page-gap">…</span>');
    controls.push(`<button type="button" class="btn small ${value === current ? 'primary active' : ''}" data-library-page="${value}">${value}</button>`);
    previous = value;
  }
  return `<div class="enh-pagination"><button type="button" class="btn small" data-library-page="${Math.max(1, current - 1)}" ${current <= 1 ? 'disabled' : ''}>上一页</button>${controls.join('')}<button type="button" class="btn small" data-library-page="${Math.min(total, current + 1)}" ${current >= total ? 'disabled' : ''}>下一页</button><input class="input enh-page-jump" type="number" min="1" max="${total}" value="${current}" data-library-jump><button type="button" class="btn small" data-library-jump-button>跳转</button></div>`;
}

function libraryCard(item, tags) {
  const selected = libraryState.selected.has(item.id);
  const progress = Number(item.watch_duration) > 0
    ? Math.min(100, Number(item.watch_position || 0) / Number(item.watch_duration) * 100)
    : 0;
  return `<article class="media-card" data-library-id="${esc(item.id)}"><div class="cover-wrap"><img data-cover-img src="${esc(coverUrl(item.cover))}" alt="${esc(item.title)}" loading="lazy" referrerpolicy="no-referrer"><label class="enh-card-select"><input type="checkbox" data-library-select="${esc(item.id)}" ${selected ? 'checked' : ''}> 选择</label><div class="cover-badges"><span></span><span class="badge brand">${esc(item.selected_quality || item.selected_resolution || '媒体')}</span></div>${item.duration_text ? `<span class="duration-chip">${esc(item.duration_text)}</span>` : ''}</div><div class="media-body"><button type="button" class="media-title enh-title-button" data-library-open="${esc(item.id)}">${esc(item.title || item.bvid || item.source_key)}</button><div class="media-meta"><span>${esc(item.author || '-')}</span><span>${esc(item.bvid || item.source_key)}</span></div><div class="media-meta"><span>${esc(item.group_name || '未分组')}</span><span>${formatBytes(item.total_size)}</span><span>${esc(item.selected_codec || '')}</span></div>${tagChips(tags, item.source_key, item.tags)}${progress ? `<div class="progress" title="观看进度 ${Math.round(progress)}%"><span style="width:${progress}%"></span></div>` : ''}<div class="media-actions"><button type="button" class="btn primary small" data-library-open="${esc(item.id)}">播放</button><button type="button" class="btn small" data-library-move="${esc(item.id)}">▦ 改分组</button>${item.primary_file_id ? `<a class="btn small" href="/api/media/${encodeURIComponent(item.primary_file_id)}/download">下载到设备</a>` : ''}</div></div></article>`;
}

async function mapLimit(items, limit, callback) {
  const queue = [...items];
  const workers = Array.from({ length: Math.min(limit, queue.length) }, async () => {
    while (queue.length) {
      const item = queue.shift();
      await callback(item);
    }
  });
  await Promise.all(workers);
}

function requestedQuery() {
  try {
    const value = sessionStorage.getItem('bili-v070-library-query') || '';
    if (value) sessionStorage.removeItem('bili-v070-library-query');
    return value;
  } catch {
    return '';
  }
}

export async function mount(root, context) {
  const groups = context.shared.get().groups || [];
  const tags = context.shared.get().tags || [];
  const requested = requestedQuery();
  let requestedMedia = '';
  try {
    requestedMedia = takeLibraryOpenRequest(sessionStorage);
  } catch {
    requestedMedia = '';
  }
  if (requested) {
    libraryState.q = requested;
    libraryState.page = 1;
  }

  const [sortField, sortDirection] = splitLibrarySort(libraryState.sort);
  const host = document.createElement('div');
  host.innerHTML = `<div data-enhanced-view="library">
    <section class="card enh-library-filter-card">
      <div class="card-head"><div><h2>作品库</h2><p>筛选、标签、排序和批量操作都使用 userdata 中的作品数据库。</p></div><span class="badge brand">SQLite 作品库</span></div>
      <div id="enhLibraryChipFilters" class="enh-library-chip-filters"><div class="enh-chip-filter-row"><span class="enh-chip-filter-label">▦ 分组</span><div class="enh-chip-strip">${groupFilterChips(groups)}</div></div><div class="enh-chip-filter-row"><span class="enh-chip-filter-label">⌁ 标签</span><div class="enh-chip-strip">${tagFilterChips(tags)}</div></div></div>
      <div class="enh-filter-grid">
        <div class="field enh-filter-wide"><label>作品关键词</label><div class="enh-input-shell" data-icon="⌕"><input id="enhLibraryQuery" class="input" value="${esc(libraryState.q)}" placeholder="标题、BV号或UP主"></div></div>
        <div class="field enh-native-chip-filter"><label>分组</label><select id="enhLibraryGroup" class="select">${groupOptions(groups, libraryState.groupId, true)}</select></div>
        <div class="field enh-native-chip-filter"><label>标签</label><select id="enhLibraryTag" class="select">${tagOptions(tags, libraryState.tag, true)}</select></div>
        <div class="field"><label>排序字段</label><div class="enh-select-shell" data-icon="⇅"><select id="enhLibrarySortField" class="select"><option value="newest">下载时间</option><option value="recent">最近观看</option><option value="title">标题</option><option value="duration">时长</option><option value="size">文件大小</option><option value="group">分组</option><option value="tag">标签</option></select></div></div>
        <div class="field"><label>排序方向</label><div class="enh-select-shell" data-icon="↕"><select id="enhLibrarySortDirection" class="select"><option value="desc">降序 / 新→旧 / 大→小</option><option value="asc">升序 / 旧→新 / 小→大</option></select></div></div>
        <div class="field"><label>视频编码</label><div class="enh-select-shell" data-icon="◫"><select id="enhLibraryCodec" class="select"><option value="">全部编码</option><option value="AVC">AVC / H.264</option><option value="HEVC">HEVC / H.265</option><option value="AV1">AV1</option></select></div></div>
        <div class="field"><label>最低实际清晰度</label><div class="enh-select-shell" data-icon="▣"><select id="enhLibraryHeight" class="select">${qualityOptions(libraryState.minHeight)}</select></div></div>
        <div class="field"><label>观看状态</label><div class="enh-select-shell" data-icon="▶"><select id="enhLibraryWatched" class="select"><option value="">全部</option><option value="unwatched">未观看</option><option value="watching">观看中</option><option value="completed">已看完</option></select></div></div>
        <div class="field enh-filter-submit"><button type="button" id="enhLibraryApply" class="btn primary"><span aria-hidden="true">↻</span> 应用筛选</button></div>
      </div>
    </section>
    <section class="enh-library-toolbar" style="margin-top:16px"><div class="enh-batch-layout"><span id="enhLibrarySummary" class="metric-foot">正在读取作品库…</span><div class="enh-batch-actions"><button type="button" id="enhLibrarySelectVisible" class="btn small" title="选择当前页全部作品"><span aria-hidden="true">✓</span> 本页</button><button type="button" id="enhLibraryClear" class="btn small" title="清空跨页选择"><span aria-hidden="true">×</span> 清空</button><div class="enh-select-shell enh-batch-select" data-icon="⌁"><select id="enhLibraryBatchTag" class="select enh-inline-select">${tagOptions(tags)}</select></div><button type="button" id="enhLibraryAddTag" class="btn small"><span aria-hidden="true">＋</span> 标签</button><button type="button" id="enhLibraryRemoveTag" class="btn small"><span aria-hidden="true">－</span> 标签</button><button type="button" id="enhLibraryDownload" class="btn small"><span aria-hidden="true">↓</span> 下载 ${libraryState.selected.size}</button><button type="button" id="enhLibraryDelete" class="btn danger small"><span aria-hidden="true">⌫</span> 删除 ${libraryState.selected.size}</button></div></div></section>
    <div id="enhLibraryStale" class="hidden" style="margin-top:12px"></div>
    <section id="enhLibraryResults" style="margin-top:16px"><div class="loading-card">正在读取作品库…</div></section>
  </div>`;
  context.commit(() => root.replaceChildren(host));

  let ownsModal = false;
  let currentResourceKey = '';
  let currentSignature = '';
  let loadError = null;
  const results = host.querySelector('#enhLibraryResults');
  const summary = host.querySelector('#enhLibrarySummary');
  host.querySelector('#enhLibrarySortField').value = sortField;
  host.querySelector('#enhLibrarySortDirection').value = sortDirection;
  host.querySelector('#enhLibraryCodec').value = libraryState.codec;
  host.querySelector('#enhLibraryHeight').value = String(libraryState.minHeight || 0);
  host.querySelector('#enhLibraryWatched').value = libraryState.watched;

  const updateSelectionUi = () => {
    const data = libraryState.data || { items: [], page: 1, pages: 0, total: 0 };
    summary.textContent = `共 ${data.total || 0} 个作品 · 第 ${data.page || 1} / ${data.pages || 0} 页 · 已选择 ${libraryState.selected.size} / ${LIBRARY_SELECTION_LIMIT}`;
    host.querySelector('#enhLibraryDownload').innerHTML = `<span aria-hidden="true">↓</span> 下载 ${libraryState.selected.size}`;
    host.querySelector('#enhLibraryDelete').innerHTML = `<span aria-hidden="true">⌫</span> 删除 ${libraryState.selected.size}`;
    for (const input of host.querySelectorAll('[data-library-select]')) {
      input.checked = libraryState.selected.has(input.dataset.librarySelect);
    }
  };

  const updateFilterUi = () => {
    for (const button of host.querySelectorAll('[data-library-group-chip]')) {
      button.classList.toggle(
        'active',
        String(button.dataset.libraryGroupChip || '') === String(libraryState.groupId || ''),
      );
    }
    for (const button of host.querySelectorAll('[data-library-tag-chip]')) {
      button.classList.toggle(
        'active',
        String(button.dataset.libraryTagChip || '') === String(libraryState.tag || ''),
      );
    }
  };

  const renderStale = () => {
    const node = host.querySelector('#enhLibraryStale');
    const entry = currentResourceKey ? context.resources.peek(currentResourceKey) : null;
    if (!loadError && !entry?.stale) {
      node.className = 'hidden';
      node.replaceChildren();
      return;
    }
    node.className = `notice ${libraryState.data ? 'warn' : 'bad'}`;
    node.innerHTML = `作品库刷新失败，当前显示${libraryState.data ? '最近一次缓存' : '空状态'}。<button type="button" class="btn small" data-library-retry>重试</button>`;
  };

  const renderResults = () => {
    if (!context.isCurrent()) return;
    const data = libraryState.data || { items: [], page: 1, pages: 0, total: 0 };
    const validIds = new Set((data.items || []).map(item => String(item.id)));
    for (const id of [...libraryState.selected]) {
      if (!validIds.has(String(id)) && data.pages <= 1) libraryState.selected.delete(id);
    }
    results.innerHTML = (data.items || []).length
      ? `<div class="media-grid">${data.items.map(item => libraryCard(item, tags)).join('')}</div>${paginationHtml(data.page || 1, data.pages || 1)}`
      : '<div class="empty">没有符合条件的作品</div>';
    bindCoverFallback(results, context.signal);
    updateSelectionUi();
    renderStale();
  };

  const loadLibrary = async (page = libraryState.page) => {
    libraryState.page = Math.max(1, Number(page || 1));
    const query = libraryQuery();
    const key = resourceKey('library-query', query);
    if (key !== currentResourceKey) currentSignature = '';
    currentResourceKey = key;
    loadError = null;
    const cached = context.resources.peek(key);
    if (cached?.value) {
      const signature = libraryResponseSignature(cached.value);
      libraryState.data = cached.value;
      libraryState.page = Number(cached.value.page || libraryState.page);
      if (signature !== currentSignature) {
        currentSignature = signature;
        renderResults();
      } else {
        renderStale();
      }
    } else {
      libraryState.data = null;
      results.innerHTML = '<div class="loading-card">正在读取作品库…</div>';
      updateSelectionUi();
    }
    const params = new URLSearchParams(
      Object.fromEntries(Object.entries(query).map(([name, value]) => [name, String(value)])),
    );
    try {
      const data = await context.resources.refresh(
        key,
        async ({ signal }) => (
          (await context.api(`/api/enhancements/library?${params}`, { signal })).data
          || { items: [], page: 1, pages: 0, total: 0 }
        ),
        { signal: context.signal },
      );
      if (!context.isCurrent() || currentResourceKey !== key) return;
      const signature = libraryResponseSignature(data);
      libraryState.data = data;
      libraryState.page = Number(data.page || libraryState.page);
      loadError = null;
      if (signature !== currentSignature) {
        currentSignature = signature;
        renderResults();
      } else {
        renderStale();
      }
    } catch (error) {
      if (error?.name === 'AbortError' || currentResourceKey !== key) return;
      loadError = error;
      if (!libraryState.data) results.innerHTML = '<div class="empty">作品库暂时无法读取</div>';
      renderStale();
    }
  };

  const assignTags = async (item, values) => {
    const response = await context.api('/api/enhancements/tags', {
      method: 'PUT',
      body: { source_key: item.source_key || '', media_id: item.id || '', tags: values },
      signal: context.signal,
    });
    item.tags = response.data?.tags || [];
    return item.tags;
  };

  const invalidateLibraryPages = () => {
    context.resources.invalidateWhere(
      key => (
        key.startsWith('library-query:')
        || key.startsWith('library-summary:')
        || key.startsWith('library:')
      ),
    );
  };

  const saveCurrentPageToCache = () => {
    if (!currentResourceKey || !libraryState.data) return;
    currentSignature = libraryResponseSignature(libraryState.data);
    context.resources.set(currentResourceKey, libraryState.data);
  };

  const patchTagRow = item => {
    const row = [...results.querySelectorAll('[data-tag-row]')].find(
      node => String(node.dataset.tagRow) === String(item.source_key),
    );
    if (row) row.outerHTML = tagChips(tags, item.source_key, item.tags);
  };

  const selectedLibraryItems = async () => {
    const ids = [...libraryState.selected];
    if (!ids.length) return [];
    if (ids.length > LIBRARY_SELECTION_LIMIT) throw new Error(`每次最多选择 ${LIBRARY_SELECTION_LIMIT} 个作品，请减少选择后重试`);
    const response = await context.api('/api/enhancements/library/items', {
      method: 'POST',
      body: { media_ids: ids },
      signal: context.signal,
    });
    return response.data || [];
  };

  const batchTag = async add => {
    const tag = host.querySelector('#enhLibraryBatchTag')?.value || '';
    if (!tag || !libraryState.selected.size) {
      context.toast.show('请选择标签和作品', 'warn');
      return;
    }
    try {
      const items = await selectedLibraryItems();
      const updated = new Map();
      await mapLimit(items, 6, async item => {
        const values = new Set(item.tags || []);
        if (add) values.add(tag);
        else values.delete(tag);
        await assignTags(item, [...values]);
        updated.set(String(item.id), item.tags);
      });
      for (const item of libraryState.data?.items || []) {
        if (!updated.has(String(item.id))) continue;
        item.tags = updated.get(String(item.id));
        patchTagRow(item);
      }
      invalidateLibraryPages();
      saveCurrentPageToCache();
      context.toast.show(`已${add ? '添加' : '移除'}标签“${tag}”`, 'good');
      if (libraryState.tag || splitLibrarySort(libraryState.sort)[0] === 'tag') {
        void loadLibrary();
      }
    } catch (error) {
      if (error?.name !== 'AbortError') context.toast.show(error.message, 'bad');
    }
  };

  const moveMedia = async mediaId => {
    const item = (libraryState.data?.items || []).find(value => String(value.id) === String(mediaId));
    const modal = context.modal.open({
      title: '修改作品分组',
      narrow: true,
      onClose: () => { ownsModal = false; },
      body: `<form id="enhMoveMediaForm" class="form-grid"><div class="field full"><label>目标分组</label><select id="enhMoveMediaGroup" class="select">${groupOptions(groups, item?.group_id || '')}</select><small>修改的是作品库逻辑分组，不会重复下载媒体文件。</small></div><div class="field full">${modalActions('保存分组')}</div></form>`,
    });
    ownsModal = true;
    bindDialogCancel(modal);
    modal.body.querySelector('#enhMoveMediaForm').addEventListener('submit', async event => {
      event.preventDefault();
      const button = event.currentTarget.querySelector('button[type="submit"]');
      button.disabled = true;
      try {
        const groupId = modal.body.querySelector('#enhMoveMediaGroup').value;
        await context.api(`/api/library/${encodeURIComponent(mediaId)}/move`, {
          method: 'POST',
          body: { group_id: groupId },
        });
        modal.close('saved');
        context.toast.show('作品分组已修改', 'good');
        invalidateLibraryPages();
        await loadLibrary();
      } catch (error) {
        context.toast.show(error.message, 'bad');
      } finally {
        button.disabled = false;
      }
    });
  };

  const deleteMedia = async ids => {
    if (ids.length > LIBRARY_SELECTION_LIMIT) {
      context.toast.show(`每次最多选择 ${LIBRARY_SELECTION_LIMIT} 个作品，请减少选择后重试`, 'warn');
      return false;
    }
    const accepted = await context.confirm({
      title: ids.length > 1 ? '批量删除作品' : '删除作品',
      message: `确定删除选中的 ${ids.length} 个作品及其媒体文件吗？删除历史会被记录。`,
      confirmLabel: '删除作品',
      danger: true,
    });
    if (!accepted) return false;
    const response = await context.api('/api/enhancements/library/delete', {
      method: 'POST',
      body: { media_ids: ids, delete_files: true, mark_tag: '' },
    });
    const deleted = response.data?.deleted || [];
    for (const id of deleted) libraryState.selected.delete(id);
    const errorCount = Object.keys(response.data?.errors || {}).length;
    context.toast.show(`已删除 ${deleted.length} 个作品${errorCount ? `，${errorCount} 个失败` : ''}`, errorCount ? 'warn' : 'good');
    invalidateLibraryPages();
    await loadLibrary();
    return true;
  };

  const openMedia = async mediaId => {
    let save = () => {};
    const dialogController = new AbortController();
    let closed = false;
    const stopPolling = () => {
      closed = true;
      dialogController.abort();
    };
    context.signal.addEventListener('abort', stopPolling, { once: true, signal: dialogController.signal });
    const modal = context.modal.open({
      title: '作品详情',
      body: '<div class="loading-card">正在载入播放器…</div>',
      onClose: () => {
        ownsModal = false;
        save();
        stopPolling();
      },
    });
    ownsModal = true;
    try {
      const url = `/api/library/${encodeURIComponent(mediaId)}`;
      const response = await context.api(url, { signal: dialogController.signal });
      if (closed || !context.isCurrent()) return;
      const media = response.data || {};
      const files = media.files || [];
      const currentFile = files.find(file => file.is_primary) || files.find(file => file.kind === 'media') || files[0];
      if (!currentFile) {
        modal.body.innerHTML = '<div class="empty">作品没有可播放文件</div>';
        return;
      }
      modal.root.querySelector('.modal-head h2').textContent = media.title || media.bvid || '作品详情';
      modal.body.innerHTML = `<div class="player-shell"><video id="enhMediaPlayer" controls playsinline preload="metadata" poster="${esc(coverUrl(media.cover))}"></video></div><div class="card flat" style="margin-top:14px;padding:0"><div class="card-head"><div><h3>${esc(media.title || media.bvid)}</h3><p>${esc(media.bvid || media.source_key)} · ${esc(media.author || '-')} · ${esc(media.duration_text || '-')} · ${esc(media.selected_quality || media.selected_resolution || '-')} · ${esc(media.selected_codec || '-')}</p></div><span class="badge brand">${esc(media.group_name || '未分组')}</span></div><div class="toolbar"><a id="enhDownloadCurrent" class="btn primary" href="/api/media/${encodeURIComponent(currentFile.id)}/download">下载当前文件</a>${media.source_url ? `<a class="btn" href="${esc(media.source_url)}" target="_blank" rel="noopener noreferrer">B站原页面</a>` : ''}<button type="button" id="enhMoveCurrentMediaGroup" class="btn">▦ 修改分组</button><button type="button" id="enhDeleteCurrentMedia" class="btn danger">删除作品</button></div></div><div class="toolbar" style="margin-top:14px"><button type="button" id="enhGenerateCompatible" class="btn">生成兼容副本</button><span id="enhCompatibleStatus" role="status" class="metric-foot"></span></div><h3 style="margin:20px 0 10px">文件与分 P</h3><div class="file-list">${files.map(file => fileRow(file, file.id === currentFile.id)).join('')}</div>`;
      save = mountLibraryPlayer({
        api: context.api, url, media, body: modal.body, signal: dialogController.signal, initial: currentFile,
      });
      modal.body.querySelector('#enhMoveCurrentMediaGroup').addEventListener('click', () => {
        modal.close('move');
        void moveMedia(mediaId);
      });
      modal.body.querySelector('#enhDeleteCurrentMedia').addEventListener('click', async () => {
        modal.close('delete-confirm');
        await deleteMedia([mediaId]);
      });
    } catch (error) {
      if (!closed && error?.name !== 'AbortError') modal.body.innerHTML = `<div class="notice bad">${esc(error.message)}</div>`;
    }
  };

  const applyFilters = async () => {
    libraryState.q = host.querySelector('#enhLibraryQuery').value.trim();
    libraryState.groupId = host.querySelector('#enhLibraryGroup').value;
    libraryState.tag = host.querySelector('#enhLibraryTag').value;
    libraryState.sort = librarySortValue(
      host.querySelector('#enhLibrarySortField').value,
      host.querySelector('#enhLibrarySortDirection').value,
    );
    libraryState.codec = host.querySelector('#enhLibraryCodec').value;
    libraryState.minHeight = Number(host.querySelector('#enhLibraryHeight').value);
    libraryState.watched = host.querySelector('#enhLibraryWatched').value;
    libraryState.page = 1;
    updateFilterUi();
    await loadLibrary();
  };

  host.querySelector('#enhLibraryApply').addEventListener('click', () => void applyFilters(), { signal: context.signal });
  host.querySelector('#enhLibraryQuery').addEventListener('keydown', event => {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    void applyFilters();
  }, { signal: context.signal });
  host.querySelector('#enhLibrarySortField').addEventListener('change', () => void applyFilters(), { signal: context.signal });
  host.querySelector('#enhLibrarySortDirection').addEventListener('change', () => void applyFilters(), { signal: context.signal });

  host.addEventListener('change', event => {
    const input = event.target.closest('[data-library-select]');
    if (!input) return;
    if (input.checked) {
      if (!selectLibraryItems(libraryState.selected, [input.dataset.librarySelect])) {
        input.checked = false;
        context.toast.show(`每次最多选择 ${LIBRARY_SELECTION_LIMIT} 个作品`, 'warn');
      }
    }
    else libraryState.selected.delete(input.dataset.librarySelect);
    updateSelectionUi();
  }, { signal: context.signal });

  host.addEventListener('click', async event => {
    const target = event.target.closest('button');
    if (!target) return;
    if (target.dataset.libraryRetry !== undefined) {
      await loadLibrary();
    } else if (target.dataset.libraryGroupChip !== undefined) {
      libraryState.groupId = target.dataset.libraryGroupChip || '';
      host.querySelector('#enhLibraryGroup').value = libraryState.groupId;
      libraryState.page = 1;
      updateFilterUi();
      await loadLibrary();
    } else if (target.dataset.libraryTagChip !== undefined) {
      libraryState.tag = target.dataset.libraryTagChip || '';
      host.querySelector('#enhLibraryTag').value = libraryState.tag;
      libraryState.page = 1;
      updateFilterUi();
      await loadLibrary();
    } else if (target.dataset.tagKey !== undefined) {
      const item = (libraryState.data?.items || []).find(value => String(value.source_key) === String(target.dataset.tagKey));
      if (!item) return;
      const values = new Set(item.tags || []);
      const tagName = target.dataset.tagName || '';
      if (values.has(tagName)) values.delete(tagName);
      else values.add(tagName);
      target.disabled = true;
      try {
        await assignTags(item, [...values]);
        patchTagRow(item);
        invalidateLibraryPages();
        saveCurrentPageToCache();
        if (libraryState.tag || splitLibrarySort(libraryState.sort)[0] === 'tag') {
          void loadLibrary();
        }
      } catch (error) {
        context.toast.show(error.message, 'bad');
      } finally {
        target.disabled = false;
      }
    } else if (target.dataset.libraryOpen !== undefined) {
      await openMedia(target.dataset.libraryOpen);
    } else if (target.dataset.libraryMove !== undefined) {
      await moveMedia(target.dataset.libraryMove);
    } else if (target.dataset.libraryPage !== undefined) {
      await loadLibrary(Number(target.dataset.libraryPage));
    } else if (target.dataset.libraryJumpButton !== undefined) {
      const total = Math.max(1, Number(libraryState.data?.pages || 1));
      const value = Math.max(1, Math.min(total, Number(results.querySelector('[data-library-jump]')?.value || 1)));
      await loadLibrary(value);
    } else if (target.id === 'enhLibrarySelectVisible') {
      if (!selectLibraryItems(libraryState.selected, (libraryState.data?.items || []).map(item => item.id))) {
        context.toast.show(`本页全选会超过 ${LIBRARY_SELECTION_LIMIT} 项，当前已选 ${libraryState.selected.size} 项，还可选择 ${Math.max(0, LIBRARY_SELECTION_LIMIT - libraryState.selected.size)} 项`, 'warn');
      }
      updateSelectionUi();
    } else if (target.id === 'enhLibraryClear') {
      libraryState.selected.clear();
      updateSelectionUi();
    } else if (target.id === 'enhLibraryAddTag') {
      await batchTag(true);
    } else if (target.id === 'enhLibraryRemoveTag') {
      await batchTag(false);
    } else if (target.id === 'enhLibraryDownload') {
      if (!libraryState.selected.size) {
        context.toast.show('请先选择作品', 'warn');
        return;
      }
      try {
        const items = await selectedLibraryItems();
        const downloadable = items.filter(item => item.primary_file_id);
        if (!downloadable.length) {
          context.toast.show('所选作品没有可下载的主文件', 'warn');
          return;
        }
        if (downloadable.length > 5) {
          const accepted = await context.confirm({
            title: '批量下载',
            message: `浏览器将依次发起 ${downloadable.length} 个文件下载，可能需要允许“多个文件下载”。是否继续？`,
            confirmLabel: '继续下载',
          });
          if (!accepted) return;
        }
        for (const item of downloadable) {
          const anchor = document.createElement('a');
          anchor.href = `/api/media/${encodeURIComponent(item.primary_file_id)}/download`;
          anchor.download = '';
          host.appendChild(anchor);
          anchor.click();
          anchor.remove();
          await new Promise(resolve => setTimeout(resolve, 250));
        }
        context.toast.show(`已发起 ${downloadable.length} 个下载`, 'good');
      } catch (error) {
        context.toast.show(error.message, 'bad');
      }
    } else if (target.id === 'enhLibraryDelete') {
      const ids = [...libraryState.selected];
      if (!ids.length) context.toast.show('请先选择作品', 'warn');
      else await deleteMedia(ids);
    }
  }, { signal: context.signal });

  void loadLibrary().then(() => {
    if (requestedMedia && context.isCurrent()) return openMedia(requestedMedia);
    return undefined;
  }).catch(error => {
    if (error?.name !== 'AbortError') context.toast.show(error.message, 'bad');
  });
  return Object.freeze({
    dispose: once(() => {
      if (ownsModal) context.modal.close('route');
    }),
  });
}
