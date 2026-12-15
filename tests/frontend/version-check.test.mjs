import test from 'node:test';
import assert from 'node:assert/strict';
import { setImmediate } from 'node:timers/promises';

import { createVersionChecker } from '../../web/assets/app/core/version-check.mjs';

const healthy = { ok: true, service: 'bili_workspace', frontend_version: '2', version: '0.7.0', build_id: 'abcdef123456' };

function fixture({ expected = '2', loaded = '2', hidden = false } = {}) {
  const timers = new Map();
  const reads = [];
  const badge = Object.assign(new EventTarget(), { dataset: {} });
  const doc = Object.assign(new EventTarget(), { hidden });
  let reloads = 0;
  const win = Object.assign(new EventTarget(), {
    document: doc,
    location: { reload() { reloads += 1; } },
    setTimeout(fn, ms) {
      const timer = { fn, ms };
      timers.set(timer, ms);
      return timer;
    },
    clearTimeout(timer) { timers.delete(timer); },
  });
  const checker = createVersionChecker({
    badge, expectedVersion: expected, loadedVersion: loaded, windowRef: win,
    fetchImpl(url, options) {
      const request = Promise.withResolvers();
      reads.push({ url, ...options, ...request });
      return request.promise;
    },
  });

  return {
    checker, badge, timers, reads,
    get reloads() { return reloads; },
    click() { badge.dispatchEvent(new Event('click')); },
    emit(type, persisted = false) {
      win.dispatchEvent(Object.assign(new Event(type), { persisted }));
    },
    hide(value) {
      doc.hidden = value;
      doc.dispatchEvent(new Event('visibilitychange'));
    },
    tick(ms) {
      assert.equal(timers.size, 1);
      const [[timer, wait]] = timers;
      assert.equal(wait, ms);
      timers.delete(timer);
      timer.fn();
    },
    async reply(payload = healthy, request = reads.at(-1)) {
      request.resolve({ ok: true, json: async () => payload });
      await setImmediate();
    },
    state(match, action = '') {
      assert.equal(badge.dataset.cacheMatch, match);
      assert.equal(badge.dataset.recoveryAction, action);
      assert.doesNotMatch(badge.title, /重启|重新启动/);
    },
  };
}

test('one initial check, no polling or reload on a match, a build change alone is harmless', async () => {
  const f = fixture();
  assert.equal(f.checker.start(), true);
  assert.equal(f.checker.start(), false);
  f.state('checking');
  f.emit('pageshow');
  assert.equal(f.checker.refresh(), f.checker.refresh());
  f.click();
  assert.equal(f.reads.length, 1);
  assert.match(f.reads[0].url, /^\/healthz\?/);
  assert.equal(f.reads[0].credentials, 'same-origin');
  assert.equal(f.reads[0].cache, 'no-store');
  await f.reply();
  f.state('true');
  assert.match(f.badge.textContent, /应用 0\.7\.0.*前端 2.*abcdef12/);
  f.emit('pageshow');
  f.hide(true);
  f.hide(false);
  f.click();
  assert.equal(f.reads.length, 1);
  f.checker.refresh();
  await f.reply({ ...healthy, build_id: '000000000000', version: '1' });
  f.state('true');
  assert.equal(f.badge.dataset.serverBuildId, '000000000000');
  assert.equal(f.reloads, 0);
  assert.equal(f.timers.size, 0);
});

test('a local conflict survives failed or unknown service reads and reload requires a click', async () => {
  const f = fixture({ expected: '1' });
  f.checker.start();
  f.state('false', 'reload');
  f.reads[0].reject(new Error('offline'));
  await setImmediate();
  f.state('false', 'reload');
  assert.equal(f.timers.size, 0);
  f.checker.refresh();
  await f.reply({ ...healthy, frontend_version: 'unknown' });
  f.state('false', 'reload');
  assert.match(f.badge.textContent, /页面 1.*脚本 2/);
  assert.equal(f.reloads, 0);
  f.click();
  assert.equal(f.reloads, 1);
});

test('missing declarations and the service sentinel do not imply a match, conflict or recurring work', async () => {
  for (const [expected, loaded, remote] of [['', '2', '2'], ['2', 'unknown', '2'], ['2', '2', ' unknown ']]) {
    const f = fixture({ expected, loaded });
    f.checker.start();
    await f.reply({ ...healthy, frontend_version: remote });
    f.state('unknown', 'retry');
    assert.equal(f.timers.size, 0);
    f.click();
    assert.equal(f.reads.length, 2);
    assert.equal(f.reloads, 0);
    await f.reply({ ...healthy, frontend_version: '1' });
    if (loaded === '2') f.state('false', 'reload');
    else f.state('unknown', 'retry');
  }
});

test('invalid responses never prove a conflict, retries back off, recover and reset', async () => {
  const f = fixture();
  f.checker.start();
  await f.reply();
  f.checker.refresh();
  const invalid = [
    { ...healthy, ok: false }, { ...healthy, service: 'other' }, { ...healthy, frontend_version: 3 },
    { ...healthy, frontend_version: ' ' }, { ok: true, service: 'bili_workspace' }, null,
  ];
  for (const [i, response] of invalid.entries()) {
    await f.reply(response);
    f.state('unknown', 'retry');
    assert.equal(f.badge.dataset.serverBuildId, '');
    f.tick(Math.min(2000 * 2 ** i, 60000));
  }
  f.reads.at(-1).resolve({ ok: false, json: async () => healthy });
  await setImmediate();
  f.state('unknown', 'retry');
  f.tick(60000);
  f.reads.at(-1).resolve({ ok: true, json() { throw new SyntaxError(); } });
  await setImmediate();
  f.state('unknown', 'retry');
  f.tick(60000);
  await f.reply();
  f.state('true');
  assert.equal(f.timers.size, 0);
  f.checker.refresh();
  f.reads.at(-1).reject(new Error('unavailable'));
  await setImmediate();
  f.tick(2000);
  await f.reply();
  f.state('true');
});

test('offline invalidates the old response and reconnect shares only the new request', async () => {
  const f = fixture();
  f.checker.start();
  const body = Promise.withResolvers();
  f.reads[0].resolve({ ok: true, json: () => body.promise });
  await setImmediate();
  f.emit('offline');
  assert.ok(f.reads[0].signal.aborted);
  f.state('unknown', 'retry');
  f.emit('online');
  f.click();
  f.hide(false);
  assert.equal(f.reads.length, 2);
  body.resolve({ ...healthy, frontend_version: '1' });
  await setImmediate();
  f.state('unknown', 'retry');
  assert.equal(f.timers.size, 1);
  await f.reply();
  f.state('true');
  assert.equal(f.timers.size, 0);
});

test('offline hints do not prevent local recovery, hidden pages defer work', async () => {
  const f = fixture();
  f.checker.start();
  f.reads[0].reject(new Error('network'));
  await setImmediate();
  f.emit('offline');
  f.tick(60000);
  await f.reply();
  f.state('true');
  f.emit('offline');
  assert.equal(f.timers.size, 0);
  f.hide(true);
  f.emit('online');
  assert.equal(f.reads.length, 2);
  f.hide(false);
  assert.equal(f.reads.length, 3);
  f.reads[2].reject(new Error('network'));
  await setImmediate();
  f.hide(true);
  assert.equal(f.timers.size, 0);
  f.hide(false);
  await f.reply();
  f.state('true');
});

test('timeout covers the body, late responses cannot overwrite a retry', async () => {
  const f = fixture();
  f.checker.start();
  const body = Promise.withResolvers();
  f.reads[0].resolve({ ok: true, json: () => body.promise });
  await setImmediate();
  f.tick(5000);
  assert.ok(f.reads[0].signal.aborted);
  f.state('unknown', 'retry');
  f.click();
  await f.reply();
  body.resolve({ ...healthy, frontend_version: 'old' });
  await setImmediate();
  f.state('true');
  assert.equal(f.timers.size, 0);
});

test('cached page restores once, real exit and stop detach listeners and isolate later sessions', async () => {
  const f = fixture({ hidden: true });
  f.checker.start();
  assert.equal(f.reads.length, 0);
  f.hide(false);
  f.emit('pagehide', true);
  assert.ok(f.reads[0].signal.aborted);
  f.emit('online');
  assert.equal(f.timers.size, 0);
  f.emit('pageshow', true);
  assert.equal(f.reads.length, 2);
  f.emit('pagehide');
  assert.ok(f.reads[1].signal.aborted);
  f.emit('online');
  f.checker.refresh();
  assert.equal(f.reads.length, 2);
  assert.equal(f.checker.start(), true);
  f.state('checking');
  await f.reply();
  f.reads[1].reject(new Error('old request'));
  await setImmediate();
  f.state('true');
  assert.equal(f.timers.size, 0);
  f.checker.refresh();
  await f.reply(null);
  assert.equal(f.checker.stop(), true);
  assert.equal(f.checker.stop(), false);
  f.click();
  f.emit('online');
  assert.equal(f.reads.length, 4);
  assert.equal(f.timers.size, 0);
});
