const TIMEOUT_MS = 5000;
const RETRY_MS = 2000;
const MAX_RETRY_MS = 60000;

function text(value) {
  return typeof value === 'string' ? value.trim() : '';
}

function version(value) {
  const label = text(value);
  return label === 'unknown' ? '' : label;
}

function applicationVersion(brandNode) {
  const match = text(brandNode?.textContent).match(/V([0-9]+(?:\.[0-9]+)*)/i);
  return match?.[1] || '';
}

export function createVersionChecker({
  badge,
  brandNode,
  loadedVersion,
  expectedVersion,
  fetchImpl = globalThis.fetch,
  windowRef = globalThis.window,
} = {}) {
  if (!badge) throw new TypeError('badge is required');
  if (typeof fetchImpl !== 'function') throw new TypeError('fetchImpl is required');
  const loaded = version(loadedVersion);
  const expected = version(expectedVersion);
  const localConflict = loaded && expected && expected !== loaded ? `页面 ${expected} / 脚本 ${loaded}` : '';
  const doc = windowRef.document;
  let listeners = null;
  let active = null;
  let retryTimer;
  let delay = RETRY_MS;
  let offline = false;
  let suspended = false;
  let pending = false;

  function render(server, checking = false) {
    const serverFrontend = version(server?.frontend_version);
    const mismatch = localConflict || (loaded && serverFrontend && serverFrontend !== loaded
      ? `服务 ${serverFrontend} / 脚本 ${loaded}` : '');
    const matched = loaded && expected === loaded && serverFrontend === loaded;
    const application = text(server?.version) || applicationVersion(brandNode);
    const build = text(server?.build_id);
    const status = mismatch ? 'false' : matched ? 'true' : checking ? 'checking' : 'unknown';
    badge.className = `badge ${mismatch ? 'warn' : 'neutral'} browser-version-badge`;
    if (mismatch) {
      badge.textContent = `版本不一致 · ${mismatch} · 点击重新加载`;
      badge.title = `${mismatch}。点击重新加载页面，未保存的输入将丢失。`;
    } else if (matched) {
      badge.textContent = `${application ? `应用 ${application} · ` : ''}前端 ${loaded}${build ? ` · 构建 ${build.slice(0, 8)}` : ''}`;
      badge.title = `应用版本：${application || '未知'}；页面资源：${expected}；已载入脚本：${loaded}；服务资源：${serverFrontend}；服务构建：${build || '未知'}`;
    } else {
      badge.textContent = checking ? `前端 ${loaded || '未知'} · 检查服务` : '版本暂时无法确认 · 点击重查';
      badge.title = checking ? '正在检查版本' : '点击重新检查版本，不会重新加载页面';
    }
    badge.dataset.loadedFrontendVersion = loaded;
    badge.dataset.expectedFrontendVersion = expected;
    badge.dataset.serverFrontendVersion = serverFrontend;
    badge.dataset.serverBuildId = build;
    badge.dataset.cacheMatch = status;
    badge.dataset.recoveryAction = mismatch ? 'reload' : status === 'unknown' ? 'retry' : '';
  }

  function cancelRequest() {
    if (!active) return;
    const request = active;
    active = null;
    windowRef.clearTimeout(request.timeout);
    request.controller.abort();
  }

  function retry() {
    render(null);
    if (localConflict) return;
    pending = true;
    if (suspended || doc.hidden) return;
    retryTimer = windowRef.setTimeout(refresh, offline ? MAX_RETRY_MS : delay);
    delay = Math.min(delay * 2, MAX_RETRY_MS);
  }

  async function read(request) {
    let server = null;
    try {
      const response = await fetchImpl(`/healthz?_=${Date.now()}`, {
        signal: request.controller.signal,
        cache: 'no-store',
        credentials: 'same-origin',
        headers: { Accept: 'application/json', 'Cache-Control': 'no-cache' },
      });
      if (response.ok && active === request) {
        const data = await response.json();
        if (data?.ok === true && data.service === 'bili_workspace' && text(data.frontend_version)) {
          server = data;
        }
      }
    } catch {
      // A failed read gives no evidence about the frontend version.
    }
    if (active !== request) return;
    active = null;
    windowRef.clearTimeout(request.timeout);
    if (!server) return retry();
    // The service caches "unknown" at startup. A timer cannot resolve that value.
    delay = RETRY_MS;
    render(server);
  }

  function refresh() {
    if (!listeners) return;
    windowRef.clearTimeout(retryTimer);
    pending = suspended || doc.hidden;
    if (pending) return;
    if (active) return active.promise;
    const request = { controller: new AbortController() };
    active = request;
    request.timeout = windowRef.setTimeout(() => {
      if (active !== request) return;
      cancelRequest();
      retry();
    }, TIMEOUT_MS);
    request.promise = read(request);
    return request.promise;
  }

  function stop() {
    if (!listeners) return false;
    listeners.abort();
    listeners = null;
    windowRef.clearTimeout(retryTimer);
    cancelRequest();
    return true;
  }

  function start() {
    if (listeners) return false;
    listeners = new AbortController();
    const options = { signal: listeners.signal };
    suspended = false;
    delay = RETRY_MS;
    offline = windowRef.navigator?.onLine === false;
    badge.addEventListener('click', () => {
      if (badge.dataset.recoveryAction === 'retry') void refresh();
      else if (badge.dataset.recoveryAction === 'reload') windowRef.location.reload();
    }, options);
    windowRef.addEventListener('offline', () => {
      offline = true;
      if (!active && !pending) return;
      cancelRequest();
      windowRef.clearTimeout(retryTimer);
      retry();
    }, options);
    windowRef.addEventListener('online', () => {
      offline = false;
      void refresh();
    }, options);
    doc.addEventListener('visibilitychange', () => {
      if (doc.hidden) windowRef.clearTimeout(retryTimer);
      else if (pending) void refresh();
    }, options);
    windowRef.addEventListener('pagehide', event => {
      if (!event.persisted) return stop();
      suspended = true;
      windowRef.clearTimeout(retryTimer);
      cancelRequest();
    }, options);
    windowRef.addEventListener('pageshow', event => {
      if (!event.persisted) return;
      suspended = false;
      void refresh();
    }, options);
    render(null, true);
    void refresh();
    return true;
  }

  return Object.freeze({ start, stop, refresh });
}
