import { once } from '../core/lifecycle.mjs';
import {
  bindDialogCancel,
  esc,
  formatBytes,
  formatDate,
  modalActions,
  qualityOptions,
} from './shared.mjs';
import {
  createCreatorImportPoller,
  creatorImportListMarkup,
  runCreatorImportAction,
} from './creator-imports.mjs';

const TASK_STATUSES = new Set(['queued', 'running', 'success', 'skipped', 'failed', 'cancelled']);
const TASK_SORTS = new Set(['created_at', 'finished_at', 'user', 'status', 'destination']);
const COMMON_QUALITY_LABELS = Object.freeze([
  '127', '126', '125', '120', '116', '112', '80', '74', '64', '32', '16',
]);
const viewState = {
  data: [],
  summary: {},
  users: [],
  selected: new Set(),
  ownerUserId: '',
  status: '',
  destination: '',
  q: '',
  sort: 'created_at',
  direction: 'desc',
  groupByUser: false,
  connection: 'idle',
};

export function clearTaskPageSessionState() {
  viewState.selected.clear();
  Object.assign(viewState, {
    data: [],
    summary: {},
    users: [],
    ownerUserId: '',
    status: '',
    destination: '',
    q: '',
    sort: 'created_at',
    direction: 'desc',
    groupByUser: false,
    connection: 'idle',
  });
}

function ownerLabel(task) {
  return String(task.owner_label || task.owner?.display_name || task.owner?.username || task.owner_user_id || '未知用户');
}

function userOptions(selected = '') {
  return '<option value="">全部用户</option>' + viewState.users.map(user => {
    const label = `${user.display_name || user.username}（${user.username}）`;
    return `<option value="${esc(user.id)}" ${String(user.id) === String(selected) ? 'selected' : ''}>${esc(label)}</option>`;
  }).join('');
}

export function isPausedTask(task) {
  if (task.status !== 'cancelled') return false;
  if (task.phase === 'paused') return true;
  return `${String(task.error || '')}\n${String(task.progress_message || '')}`.includes('已暂停');
}

export function isStoppingTask(task) {
  return task.status === 'running' && ['cancelling', 'pausing'].includes(task.phase);
}

export function taskActionState(task) {
  const active = ['queued', 'running'].includes(task.status);
  const paused = isPausedTask(task);
  const stopping = isStoppingTask(task);
  return Object.freeze({
    active,
    paused,
    stopping,
    canPause: active && !stopping,
    canCancel: active && !stopping,
    canResume: paused,
  });
}

function taskStatusLabel(task) {
  if (isPausedTask(task)) return '已暂停';
  if (task.phase === 'cancelling') return '正在取消';
  if (task.phase === 'pausing') return '正在暂停';
  return ({
    queued: '排队中', running: '下载中', success: '已完成', skipped: '已跳过',
    failed: '失败', cancelled: '已取消',
  })[task.status] || task.status || '未知';
}

function taskStatusClass(task) {
  if (task.status === 'success') return 'good';
  if (isPausedTask(task) || task.status === 'queued' || task.status === 'running') return 'warn';
  if (task.status === 'failed' || task.status === 'cancelled') return 'bad';
  return 'neutral';
}

function filterMarkup(admin) {
  const adminFields = admin ? `<div class="enh-select-shell" data-icon="♙" title="按任务拥有者筛选"><select id="enhTaskOwner" class="select">${userOptions(viewState.ownerUserId)}</select></div>
    <div class="enh-select-shell" data-icon="⇩" title="按下载目标筛选"><select id="enhTaskDestination" class="select"><option value="">全部目标</option><option value="library">媒体库</option><option value="device">设备导出</option></select></div>` : '';
  const sortFields = admin ? `<div class="enh-select-shell" data-icon="↕" title="任务排序字段"><select id="enhTaskSort" class="select"><option value="created_at">创建时间</option><option value="finished_at">完成时间</option><option value="user">用户</option><option value="status">状态</option><option value="destination">目标</option></select></div>
    <div class="enh-select-shell" data-icon="⇅" title="任务排序方向"><select id="enhTaskDirection" class="select"><option value="desc">降序</option><option value="asc">升序</option></select></div>` : '';
  return `<div class="enh-task-filter-strip ${admin ? 'enh-task-filter-admin' : 'enh-task-filter-user'}">
    ${adminFields}
    <div class="enh-select-shell" data-icon="◉" title="按任务状态筛选"><select id="enhTaskStatus" class="select"><option value="">全部状态</option><option value="running">下载中</option><option value="queued">排队中</option><option value="success">已完成</option><option value="failed">失败</option><option value="cancelled">已取消</option><option value="skipped">已跳过</option></select></div>
    ${sortFields}
    <div class="enh-input-shell enh-task-query-shell" data-icon="⌕"><input id="enhTaskQuery" class="input" maxlength="200" value="${esc(viewState.q)}" placeholder="搜索标题、BV、源键、用户名或显示名"></div>
    <button type="button" id="enhTaskResetFilters" class="icon-button enh-filter-reset" title="清除筛选" aria-label="清除筛选">×</button>
  </div>${admin ? `<label class="enh-task-group-toggle"><input type="checkbox" id="enhTaskGroupByUser" ${viewState.groupByUser ? 'checked' : ''}> 按用户分组显示</label>` : ''}`;
}

function taskCard(task, admin) {
  const selected = viewState.selected.has(task.id);
  const { active, paused, stopping } = taskActionState(task);
  const terminal = ['success', 'skipped', 'failed', 'cancelled'].includes(task.status);
  const percent = task.progress_percent == null ? null : Math.max(0, Math.min(100, Number(task.progress_percent)));
  const size = task.downloaded_bytes != null ? `${formatBytes(task.downloaded_bytes)}${task.total_bytes ? ` / ${formatBytes(task.total_bytes)}` : ''}` : '';
  const part = task.part_total ? `分 P ${task.current_part || '?'} / ${task.part_total}` : '';
  const quality = [task.selected_quality, task.selected_resolution, task.selected_codec, task.selected_fps].filter(Boolean).join(' · ');
  const exportReady = task.destination === 'device' && task.export_available;
  const owner = admin ? `<div class="enh-task-owner">用户：${esc(ownerLabel(task))}</div>` : '';
  return `<div class="task-main"><div class="toolbar"><label class="enh-task-selector"><input type="checkbox" data-task-select="${esc(task.id)}" ${selected ? 'checked' : ''}> 选择</label><span class="badge ${taskStatusClass(task)}">${esc(taskStatusLabel(task))}</span><span class="badge ${task.destination === 'device' ? 'warn' : 'brand'}">${esc(task.destination_label || (task.destination === 'device' ? '设备导出' : '媒体库'))}</span>${task.selected_quality ? `<span class="badge neutral">${esc(task.selected_quality)}</span>` : ''}</div>${owner}<div class="task-title" style="margin-top:9px">${esc(task.display_title || task.title || task.bvid || task.key)}</div><div class="task-sub"><span>${esc(task.bvid || task.key)}</span>${task.destination === 'library' ? `<span>分组：${esc(task.group || '未分组')}</span>` : ''}<span>最低：${esc(task.min_height_label || task.min_height || '不限制')}</span><span>${task.preferred_quality ? `指定：${esc(task.preferred_quality)}` : '自动最高'}</span>${task.duration ? `<span>时长：${esc(task.duration)}</span>` : ''}${part ? `<span>${esc(part)}</span>` : ''}<span>${esc(task.phase_label || '')}</span>${task.created_at ? `<span>创建：${esc(formatDate(task.created_at))}</span>` : ''}</div><div class="enh-task-meta">${size ? `<span>当前大小 <strong>${esc(size)}</strong></span>` : ''}${task.speed_text ? `<span>速度 <strong>${esc(task.speed_text)}</strong></span>` : ''}${task.eta_text ? `<span>剩余 <strong>${esc(task.eta_text)}</strong></span>` : ''}${percent != null ? `<span>进度 <strong>${percent.toFixed(percent >= 10 ? 0 : 1)}%</strong></span>` : ''}${task.queue_position ? `<span>队列位置 <strong>${task.queue_position}</strong></span>` : ''}${task.elapsed_sec ? `<span>耗时 <strong>${Math.round(task.elapsed_sec)} 秒</strong></span>` : ''}</div>${quality ? `<div class="metric-foot" style="margin-top:7px">实际：${esc(quality)}</div>` : ''}${active ? `<div class="progress ${percent == null ? 'indeterminate' : ''}" title="${esc(task.progress_message || task.phase_label || '')}"><span style="width:${percent == null ? 38 : percent}%"></span></div>` : ''}${paused && size ? `<div class="progress"><span style="width:${percent == null ? 0 : percent}%"></span></div>` : ''}${task.progress_message && active ? `<div class="metric-foot enh-progress-message">${esc(task.progress_message)}</div>` : ''}${task.error && ['failed', 'cancelled'].includes(task.status) ? `<div class="notice ${paused ? 'warn' : 'bad'}" style="margin-top:10px">${esc(task.error)}</div>` : ''}</div><div class="task-side"><button type="button" class="btn small" data-task-log="${esc(task.id)}">日志</button>${active && !stopping ? `<button type="button" class="btn small" data-task-action="pause" data-task-action-id="${esc(task.id)}">暂停</button><button type="button" class="btn danger small" data-task-action="cancel" data-task-action-id="${esc(task.id)}">取消</button>` : ''}${paused ? `<button type="button" class="btn primary small" data-task-action="resume" data-task-action-id="${esc(task.id)}">继续</button><button type="button" class="btn small" data-task-edit-retry="${esc(task.id)}">编辑后重试</button>` : ''}${task.status === 'failed' || (task.status === 'cancelled' && !paused) ? `<button type="button" class="btn primary small" data-task-action="retry" data-task-action-id="${esc(task.id)}">重试</button><button type="button" class="btn small" data-task-edit-retry="${esc(task.id)}">编辑画质</button>` : ''}${terminal && !active ? `<button type="button" class="btn danger small" data-task-action="delete" data-task-action-id="${esc(task.id)}">删除记录</button>` : ''}${admin && task.destination === 'library' && task.status === 'success' ? `<button type="button" class="btn small" data-task-library="${esc(task.bvid || task.key)}">作品库</button>` : ''}${exportReady ? `<a class="btn primary small" href="/api/exports/${encodeURIComponent(task.id)}/download">下载到设备</a><button type="button" class="btn danger small" data-task-discard-export="${esc(task.id)}">删除临时文件</button>` : ''}</div></div>`;
}

function taskSignature(task) {
  return JSON.stringify([
    task.id, task.status, task.phase, task.progress_percent, task.progress_message,
    task.downloaded_bytes, task.total_bytes, task.speed_text, task.eta_text,
    task.selected_quality, task.selected_resolution, task.selected_codec, task.selected_fps,
    task.phase_label, task.queue_position, task.error, task.export_state,
    task.display_title, task.title, task.group, task.elapsed_sec,
    task.current_part, task.part_total, task.quality_summary,
    task.export_available, ownerLabel(task), task.destination_label, task.min_height_label,
    task.min_height, task.preferred_quality, task.duration, task.created_at, task.bvid, task.key,
  ]);
}

export function taskQuery(filters, admin) {
  const params = new URLSearchParams();
  if (admin && filters.ownerUserId) params.set('owner_user_id', filters.ownerUserId);
  if (TASK_STATUSES.has(filters.status)) params.set('status', filters.status);
  if (admin && filters.destination) params.set('destination', filters.destination);
  if (filters.q?.trim()) params.set('q', filters.q.trim());
  if (admin && TASK_SORTS.has(filters.sort) && filters.sort !== 'created_at') params.set('sort', filters.sort);
  if (admin && filters.direction === 'asc') params.set('direction', 'asc');
  return params.toString();
}

export function connectTaskList(context, onResult) {
  let query = null;
  let revision = 0;
  let release;
  const unsubscribe = context.taskStream.subscribe(snapshot => {
    if (!snapshot.receivedAt || !context.isCurrent()) return;
    revision++;
    onResult(snapshot.tasks, snapshot.summary);
  }, { mode: 'full' });
  const dispose = once(() => {
    revision++;
    unsubscribe();
    release?.();
  });
  context.signal.addEventListener('abort', dispose, { once: true });
  const reload = async next => {
    if (!context.isCurrent()) return;
    if (query !== next) {
      query = next;
      const previous = release;
      release = context.taskStream.acquire('full', { signal: context.signal, query });
      previous?.();
    }
    const request = ++revision;
    try {
      const response = await context.api(`/api/tasks${query ? `?${query}` : ''}`, { signal: context.signal });
      if (request === revision && context.isCurrent()) onResult(response.data || [], response.summary || {});
    } catch (error) {
      if (request === revision && context.isCurrent()) context.toast.show(error.message, 'bad');
    }
  };
  return { reload, dispose };
}

function eligible(task, action, failedOnly) {
  if (failedOnly) return task.status === 'failed';
  if (action === 'delete' || action === 'retry') return ['success', 'skipped', 'failed', 'cancelled'].includes(task.status);
  const state = taskActionState(task);
  if (action === 'cancel') return state.canCancel;
  if (action === 'pause') return state.canPause;
  return action === 'resume' && state.canResume;
}

export async function submitTaskBatch(context, action, ids, currentTasks, reload, failedOnly = false) {
  const selected = new Set(ids);
  const targets = new Map();
  for (const task of currentTasks()) {
    if (!selected.has(task.id) || !eligible(task, action, failedOnly)) continue;
    let expected;
    if (action === 'delete') {
      expected = { status: task.status, finished_at: task.finished_at ?? null };
      if (task.destination === 'device') expected.export_created_at = task.export_created_at ?? null;
    }
    targets.set(task.id, expected);
  }
  if (!targets.size) {
    context.toast.show(failedOnly ? '当前没有失败任务' : '请先勾选可执行此操作的任务', 'warn');
    return;
  }
  if (targets.size > 100) {
    context.toast.show('一次最多处理 100 个任务，请缩小筛选范围或减少勾选', 'warn');
    return;
  }
  if (failedOnly || ['delete', 'cancel'].includes(action)) {
    const accepted = await context.confirm(failedOnly ? {
      title: '重试全部失败任务', message: `确定原地重试当前结果中的 ${targets.size} 个失败任务吗？`, confirmLabel: '全部重试',
    } : {
      title: action === 'delete' ? '删除任务记录' : '取消任务',
      message: `确定对选中的 ${targets.size} 个任务执行“${action === 'delete' ? '删除记录' : '取消'}”吗？`,
      confirmLabel: action === 'delete' ? '删除' : '取消任务',
      danger: true,
    });
    if (!accepted || !context.isCurrent()) return;
    const valid = new Set(currentTasks().filter(task => eligible(task, action, failedOnly)).map(task => task.id));
    for (const id of targets.keys()) if (!valid.has(id)) targets.delete(id);
    if (!targets.size) {
      context.toast.show('任务状态已更新，请重新选择', 'warn');
      await reload();
      return;
    }
  }
  const body = { task_ids: [...targets.keys()], action, force: false, min_height: null, preferred_quality: null };
  if (action === 'delete') body.expected = Object.fromEntries(targets);
  return context.api('/api/enhancements/tasks/batch', { method: 'POST', body, signal: context.signal });
}

function renderTaskCards(results, admin) {
  const cards = new Map();
  const sections = new Map();
  return tasks => {
    if (!tasks.length) {
      results.innerHTML = '<div class="empty">没有符合条件的任务</div>';
      cards.clear();
      sections.clear();
      return;
    }
    const grouped = admin && viewState.groupByUser;
    const groups = new Map();
    const ids = new Set();
    for (const task of tasks) {
      const key = grouped ? task.owner_user_id : null;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(task);
      ids.add(task.id);
    }
    for (const [id, card] of cards) {
      if (ids.has(id)) continue;
      card.node.remove();
      cards.delete(id);
    }
    for (const [key, section] of sections) {
      if (groups.has(key)) continue;
      section.node.remove();
      sections.delete(key);
    }
    if (!sections.size) results.replaceChildren();
    let nextSection = results.firstElementChild;
    for (const [key, items] of groups) {
      if (!sections.has(key)) {
        const list = document.createElement('div');
        list.className = 'task-list';
        const node = grouped ? document.createElement('section') : list;
        if (grouped) {
          node.className = 'enh-task-user-group';
          node.innerHTML = '<div class="enh-task-user-group-head"><h3></h3><span class="badge neutral"></span></div>';
          node.append(list);
        }
        sections.set(key, { node, list });
      }
      const { node, list } = sections.get(key);
      if (grouped) {
        node.querySelector('h3').textContent = ownerLabel(items[0]);
        node.querySelector('.badge').textContent = `${items.length} 个任务`;
      }
      if (node !== nextSection) results.insertBefore(node, nextSection);
      nextSection = node.nextElementSibling;
      let next = list.firstElementChild;
      for (const task of items) {
        const signature = taskSignature(task);
        let card = cards.get(task.id);
        if (!card || card.signature !== signature) {
          const article = document.createElement('article');
          article.className = 'task-card';
          article.dataset.taskId = task.id;
          article.dataset.ownerUserId = task.owner_user_id || '';
          article.innerHTML = taskCard(task, admin);
          if (card?.node === next) next = next.nextElementSibling;
          card?.node.remove();
          card = { node: article, signature, input: article.querySelector('[data-task-select]') };
          cards.set(task.id, card);
        }
        card.input.checked = viewState.selected.has(task.id);
        if (card.node !== next) list.insertBefore(card.node, next);
        next = card.node.nextElementSibling;
      }
    }
  };
}

export async function mount(root, context, requestedOwner = '') {
  const admin = context.session.isAdmin();
  const host = document.createElement('div');
  host.innerHTML = `<div data-enhanced-view="tasks" data-task-role="${admin ? 'admin' : 'user'}">
    <section class="card"><div class="card-head"><div><h2>${admin ? '任务中心' : '我的任务'}</h2><p>${admin ? '按用户、状态、目标和时间查看全部任务；所有操作仍由后端校验任务所有权。' : '这里只显示当前账号创建的设备导出任务。'}</p></div><span class="badge brand">实时任务</span></div><div id="enhTaskFilters"><div class="loading-card">正在读取筛选项…</div></div><div class="enh-batch-layout" style="margin-top:14px"><span id="enhTaskSummary" class="metric-foot">正在读取任务…</span><div class="enh-batch-actions"><button type="button" id="enhTaskSelectVisible" class="btn small"><span aria-hidden="true">✓</span> 当前</button><button type="button" id="enhTaskSelectFailed" class="btn small"><span aria-hidden="true">!</span> 失败</button><button type="button" id="enhTaskClearSelection" class="btn small"><span aria-hidden="true">×</span> 清空</button><button type="button" data-enh-task-batch="retry" class="btn small"><span aria-hidden="true">↻</span> 重试</button><button type="button" id="enhTaskRetryAllFailed" class="btn small">全部重试失败</button><button type="button" data-enh-task-batch="pause" class="btn small"><span aria-hidden="true">Ⅱ</span> 暂停</button><button type="button" data-enh-task-batch="resume" class="btn small"><span aria-hidden="true">▶</span> 继续</button><button type="button" data-enh-task-batch="cancel" class="btn danger small"><span aria-hidden="true">■</span> 取消</button><button type="button" data-enh-task-batch="delete" class="btn danger small"><span aria-hidden="true">⌫</span> 删除</button><button type="button" id="enhTaskClearFailed" class="btn danger small">清理失败/取消</button></div></div></section>
    <section id="enhTaskResults" style="margin-top:16px"><div class="loading-card">正在读取任务…</div></section>
  </div>`;
  context.commit(() => root.replaceChildren(host));

  const results = host.querySelector('#enhTaskResults');
  const summaryNode = host.querySelector('#enhTaskSummary');
  const importRoot = admin ? document.createElement('section') : null;
  let importJobs = [];
  if (importRoot) {
    importRoot.className = 'card creator-import-panel';
    importRoot.style.marginTop = '16px';
    results.before(importRoot);
  }
  const renderImports = () => {
    if (!importRoot || !context.isCurrent()) return;
    importRoot.innerHTML = `<div class="card-head"><div><h2>全量入库作业</h2><p>这里只显示当前服务运行期的后台遍历；已创建的下载任务仍在下方管理。</p></div><span class="badge brand">管理员</span></div>${creatorImportListMarkup(importJobs)}`;
  };
  const importPoller = importRoot
    ? createCreatorImportPoller(context, jobs => {
      importJobs = jobs;
      renderImports();
    })
    : null;
  renderImports();
  const renderCards = renderTaskCards(results, admin);
  let loaded = false;
  viewState.data = [];
  const renderSummary = () => {
    if (!context.isCurrent() || !loaded) return;
    const summary = viewState.summary || {};
    const connectionNote = ['reconnecting', 'error'].includes(viewState.connection) ? ' · 实时连接正在重连' : '';
    summaryNode.textContent = `共 ${summary.all ?? viewState.data.length} 个 · 排队 ${summary.queued || 0} · 下载 ${summary.running || 0} · 失败 ${summary.failed || 0} · 已选择 ${viewState.selected.size}${connectionNote}`;
  };
  const renderResults = () => {
    if (!context.isCurrent() || !loaded) return;
    renderSummary();
    renderCards(viewState.data);
  };

  if (admin) {
    const usersResponse = await context.api('/api/admin/users', { signal: context.signal });
    if (!context.isCurrent()) return;
    viewState.users = usersResponse.data?.items || [];
    if (requestedOwner && viewState.users.some(user => user.id === requestedOwner)) viewState.ownerUserId = requestedOwner;
  } else {
    viewState.users = [];
    viewState.ownerUserId = '';
    viewState.destination = '';
    viewState.groupByUser = false;
  }
  host.querySelector('#enhTaskFilters').innerHTML = filterMarkup(admin);
  host.querySelector('#enhTaskStatus').value = TASK_STATUSES.has(viewState.status) ? viewState.status : '';
  if (admin) {
    host.querySelector('#enhTaskOwner').value = viewState.ownerUserId;
    host.querySelector('#enhTaskDestination').value = viewState.destination;
    host.querySelector('#enhTaskSort').value = TASK_SORTS.has(viewState.sort) ? viewState.sort : 'created_at';
    host.querySelector('#enhTaskDirection').value = viewState.direction === 'asc' ? 'asc' : 'desc';
  }

  const list = connectTaskList(context, (tasks, summary) => {
    loaded = true;
    results.hidden = false;
    viewState.data = tasks;
    viewState.summary = summary;
    const validIds = new Set(tasks.map(task => task.id));
    for (const id of viewState.selected) if (!validIds.has(id)) viewState.selected.delete(id);
    renderResults();
  });
  const reload = () => list.reload(taskQuery(viewState, admin));
  const changeQuery = () => {
    loaded = false;
    viewState.data = [];
    results.hidden = true;
    summaryNode.textContent = '正在读取任务…';
    return reload();
  };
  const updateFilter = (key, value) => {
    const previous = taskQuery(viewState, admin);
    viewState[key] = value;
    if (previous !== taskQuery(viewState, admin)) return changeQuery();
  };
  host.querySelector('#enhTaskStatus').addEventListener('change', event => void updateFilter('status', event.currentTarget.value), { signal: context.signal });
  host.querySelector('#enhTaskQuery').addEventListener('change', event => void updateFilter('q', event.currentTarget.value.trim()), { signal: context.signal });
  host.querySelector('#enhTaskQuery').addEventListener('keydown', event => {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    void updateFilter('q', event.currentTarget.value.trim());
  }, { signal: context.signal });
  if (admin) {
    host.querySelector('#enhTaskOwner').addEventListener('change', event => void updateFilter('ownerUserId', event.currentTarget.value), { signal: context.signal });
    host.querySelector('#enhTaskDestination').addEventListener('change', event => void updateFilter('destination', event.currentTarget.value), { signal: context.signal });
    host.querySelector('#enhTaskSort').addEventListener('change', event => void updateFilter('sort', event.currentTarget.value), { signal: context.signal });
    host.querySelector('#enhTaskDirection').addEventListener('change', event => void updateFilter('direction', event.currentTarget.value), { signal: context.signal });
    host.querySelector('#enhTaskGroupByUser').addEventListener('change', event => {
      viewState.groupByUser = event.currentTarget.checked;
      renderResults();
    }, { signal: context.signal });
  }
  host.querySelector('#enhTaskResetFilters').addEventListener('click', () => {
    const defaults = { status: '', destination: '', q: '', ownerUserId: '', sort: 'created_at', direction: 'desc', groupByUser: false };
    for (const [id, key] of Object.entries({ Status: 'status', Destination: 'destination', Query: 'q', Owner: 'ownerUserId', Sort: 'sort', Direction: 'direction' })) {
      const field = host.querySelector(`#enhTask${id}`);
      if (field) field.value = defaults[key];
    }
    if (admin) host.querySelector('#enhTaskGroupByUser').checked = false;
    const previous = taskQuery(viewState, admin);
    Object.assign(viewState, defaults);
    if (previous) void changeQuery();
    else renderResults();
  }, { signal: context.signal });

  const singleTaskAction = async (taskId, action, body = {}) => {
    try {
      await context.api(`/api/enhancements/tasks/${encodeURIComponent(taskId)}/${encodeURIComponent(action)}`, {
        method: 'POST', body: { force: false, min_height: null, preferred_quality: null, ...body },
      });
      context.toast.show(({ retry: '任务已原地重试', pause: '已提交暂停', resume: '任务已继续', cancel: '已提交取消', delete: '任务记录已删除' })[action] || '操作完成', 'good');
      if (action === 'delete') viewState.selected.delete(taskId);
      await reload();
    } catch (error) {
      if (action === 'cancel' && error.status === 409) {
        await reload();
        context.toast.show('任务状态已更新，请按最新状态继续操作', 'warn');
        return;
      }
      context.toast.show(error.message, 'bad');
    }
  };

  const batchTaskAction = async (action, failedOnly = false) => {
    const ids = failedOnly ? viewState.data.map(task => task.id) : viewState.selected;
    try {
      const response = await submitTaskBatch(context, action, ids, () => viewState.data, reload, failedOnly);
      if (!response || !context.isCurrent()) return;
      const done = response.data?.items?.length || 0;
      const errors = Object.values(response.data?.errors || {});
      if (action === 'delete') for (const task of response.data.items) viewState.selected.delete(task.id);
      context.toast.show(`已处理 ${done} 个任务${errors.length ? `，${errors.length} 个未处理（${errors[0]}）` : ''}`, errors.length ? 'warn' : 'good');
      await reload();
    } catch (error) {
      context.toast.show(error.message, 'bad');
    }
  };

  const openTaskLog = async taskId => {
    const modal = context.modal.open({ title: '任务日志', body: '<div class="loading-card">正在读取日志…</div>' });
    try {
      const response = await context.api(`/api/tasks/${encodeURIComponent(taskId)}/log?tail=250000`);
      modal.body.innerHTML = `<div class="toolbar" style="margin-bottom:10px"><a class="btn small" href="/api/tasks/${encodeURIComponent(taskId)}/log/download">下载完整日志</a><button type="button" id="enhCopyTaskLog" class="btn small">复制</button></div><pre class="log-box">${esc(response.data?.text || '暂无日志')}</pre>`;
      modal.body.querySelector('#enhCopyTaskLog').addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(response.data?.text || '');
          context.toast.show('日志已复制', 'good');
        } catch {
          context.toast.show('浏览器不允许复制', 'bad');
        }
      });
    } catch (error) {
      modal.body.innerHTML = `<div class="notice bad">${esc(error.message)}</div>`;
    }
  };

  const openRetryEditor = async taskId => {
    const modal = context.modal.open({ title: '编辑画质并重试', narrow: true, body: '<div class="loading-card">正在读取任务…</div>' });
    try {
      const response = await context.api(`/api/tasks/${encodeURIComponent(taskId)}`);
      const task = response.data || {};
      modal.body.innerHTML = `<form id="enhRetryForm" class="form-grid"><div class="notice full"><strong>${esc(task.display_title || task.title || task.bvid || task.key)}</strong><br>${esc(task.bvid || task.key)} · 当前最低 ${esc(task.min_height_label || task.min_height || '不限制')}</div><div class="field full"><label>最低清晰度</label><select id="enhRetryHeight" class="select">${qualityOptions(task.min_height || 0)}</select></div><div class="field full"><label>指定画质档位</label><select id="enhRetryPreferred" class="select"><option value="">自动最高</option>${COMMON_QUALITY_LABELS.map(label => `<option value="${esc(label)}" ${task.preferred_quality === label ? 'selected' : ''}>${esc(label)}</option>`).join('')}</select><small>可先读取该作品实际可用的共同画质，再选择严格档位。</small></div><div class="field full"><button type="button" id="enhRetryLoadQuality" class="btn">读取实际可用画质</button></div><div class="field full">${modalActions('保存并使用原任务 ID 重试')}</div></form>`;
      bindDialogCancel(modal);
      modal.body.querySelector('#enhRetryLoadQuality').addEventListener('click', async event => {
        const button = event.currentTarget;
        button.disabled = true;
        button.textContent = '正在读取…';
        try {
          const preview = await context.api('/api/preview', {
            method: 'POST',
            body: {
              item: {
                bvid: task.bvid, url: task.url, title: task.title, cover: task.cover,
                author: task.author, pubdate: task.pubdate, duration: task.duration,
                play: task.play, preferred_quality: '',
              },
              min_height: Number(modal.body.querySelector('#enhRetryHeight').value || 0),
              preferred_quality: '',
            },
          });
          const parts = preview.data?.quality?.parts || [];
          let common = null;
          for (const part of parts) {
            const available = new Set((part.available || []).map(track => track.dfn).filter(Boolean));
            common = common === null ? available : new Set([...common].filter(value => available.has(value)));
          }
          const choices = [...(common || [])];
          const select = modal.body.querySelector('#enhRetryPreferred');
          const current = select.value;
          select.innerHTML = `<option value="">自动最高</option>${choices.map(label => `<option value="${esc(label)}">${esc(label)}</option>`).join('')}`;
          if (choices.includes(current)) select.value = current;
          context.toast.show(`读取到 ${choices.length} 个所有分 P 共同可用档位`, 'good');
        } catch (error) {
          context.toast.show(error.message, 'bad');
        } finally {
          button.disabled = false;
          button.textContent = '重新读取实际可用画质';
        }
      });
      modal.body.querySelector('#enhRetryForm').addEventListener('submit', async event => {
        event.preventDefault();
        const submit = event.currentTarget.querySelector('button[type="submit"]');
        submit.disabled = true;
        try {
          await context.api(`/api/enhancements/tasks/${encodeURIComponent(taskId)}/retry`, {
            method: 'POST',
            body: {
              force: false,
              min_height: Number(modal.body.querySelector('#enhRetryHeight').value || 0),
              preferred_quality: modal.body.querySelector('#enhRetryPreferred').value,
            },
          });
          modal.close('retried');
          context.toast.show('画质已更新，任务已使用原 ID 重新排队', 'good');
          await reload();
        } catch (error) {
          context.toast.show(error.message, 'bad');
        } finally {
          submit.disabled = false;
        }
      });
    } catch (error) {
      modal.body.innerHTML = `<div class="notice bad">${esc(error.message)}</div>`;
    }
  };

  const handleCreatorImportAction = async button => {
    const action = button.dataset.creatorImportAction || '';
    const jobId = button.dataset.creatorImportId || '';
    if (!action || !jobId) return;
    if (action === 'cancel') {
      const accepted = await context.confirm({
        title: '取消全量入库作业',
        message: '只停止后续投稿发现和入队；已经创建的下载任务会继续执行。确认取消？',
        confirmLabel: '取消后续入队',
        danger: true,
      });
      if (!accepted) return;
    }
    button.disabled = true;
    try {
      const response = await runCreatorImportAction(context, jobId, action);
      const job = response.data;
      importJobs = [job, ...importJobs.filter(item => String(item.id) !== String(job?.id))];
      renderImports();
      context.toast.show(action === 'cancel' ? '已请求停止后续入队' : '作业已重新进入等待队列', 'good');
      await importPoller?.refresh({ quiet: true });
    } catch (error) {
      if (error?.name !== 'AbortError') context.toast.show(error.message, 'bad');
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  };

  host.addEventListener('change', event => {
    const input = event.target.closest('[data-task-select]');
    if (!input) return;
    if (input.checked) viewState.selected.add(input.dataset.taskSelect);
    else viewState.selected.delete(input.dataset.taskSelect);
    renderSummary();
  }, { signal: context.signal });

  host.addEventListener('click', async event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.dataset.creatorImportAction !== undefined) {
      await handleCreatorImportAction(button);
    } else if (button.id === 'enhTaskSelectVisible') {
      for (const task of viewState.data) viewState.selected.add(task.id);
      renderResults();
    } else if (button.id === 'enhTaskSelectFailed') {
      for (const task of viewState.data) if (['failed', 'cancelled'].includes(task.status)) viewState.selected.add(task.id);
      renderResults();
    } else if (button.id === 'enhTaskClearSelection') {
      viewState.selected.clear();
      renderResults();
    } else if (button.dataset.enhTaskBatch) {
      await batchTaskAction(button.dataset.enhTaskBatch);
    } else if (button.id === 'enhTaskRetryAllFailed') {
      await batchTaskAction('retry', true);
    } else if (button.id === 'enhTaskClearFailed') {
      const accepted = await context.confirm({ title: '清理任务记录', message: '确定清理所有失败和已取消任务记录吗？媒体库中的已完成文件不会删除。', confirmLabel: '清理', danger: true });
      if (!accepted) return;
      try {
        const response = await context.api('/api/enhancements/tasks/clear', { method: 'POST', body: { statuses: ['failed', 'cancelled'], destination: 'all' } });
        viewState.selected.clear();
        context.toast.show(`已清理 ${response.data?.removed || 0} 个任务记录`, 'good');
        await reload();
      } catch (error) {
        context.toast.show(error.message, 'bad');
      }
    } else if (button.dataset.taskLog) {
      await openTaskLog(button.dataset.taskLog);
    } else if (button.dataset.taskAction) {
      await singleTaskAction(button.dataset.taskActionId, button.dataset.taskAction);
    } else if (button.dataset.taskEditRetry) {
      await openRetryEditor(button.dataset.taskEditRetry);
    } else if (button.dataset.taskLibrary !== undefined) {
      try {
        sessionStorage.setItem('bili-v070-library-query', button.dataset.taskLibrary || '');
      } catch {}
      context.navigate('library');
    } else if (button.dataset.taskDiscardExport) {
      const accepted = await context.confirm({ title: '删除临时文件', message: '确定删除这个设备导出的临时文件吗？', confirmLabel: '删除', danger: true });
      if (!accepted) return;
      try {
        await context.api(`/api/exports/${encodeURIComponent(button.dataset.taskDiscardExport)}`, { method: 'DELETE' });
        context.toast.show('临时文件已清理', 'good');
        await reload();
      } catch (error) {
        context.toast.show(error.message, 'bad');
      }
    }
  }, { signal: context.signal });

  const unsubscribeConnection = context.taskStream.subscribeConnection(connection => {
    viewState.connection = connection;
    renderSummary();
  }, { immediate: true });

  await reload();
  void importPoller?.refresh();
  return Object.freeze({
    dispose: once(() => {
      list.dispose();
      unsubscribeConnection();
      importPoller?.stop();
    }),
  });
}
