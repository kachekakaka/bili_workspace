import test from 'node:test';
import assert from 'node:assert/strict';

import {
  isPausedTask,
  isStoppingTask,
  taskActionState,
} from '../../web/assets/app/pages/tasks.mjs';
import { taskQuery, submitTaskBatch } from '../../web/assets/app/pages/tasks-impl.mjs';

const tasks = [
  { id: 'a', title: '管理员作品', owner_user_id: 'u1', owner_label: '甲', status: 'failed', destination: 'library', created_at: 1 },
  { id: 'b', title: '普通设备导出', owner_user_id: 'u2', owner_label: '乙', status: 'success', destination: 'device', created_at: 3 },
  { id: 'c', title: '暂停中的任务', owner_user_id: 'u2', owner_label: '乙', status: 'cancelled', error: '已暂停', destination: 'device', created_at: 2 },
];

function filters(overrides = {}) {
  return {
    ownerUserId: '', status: '', destination: '', q: '', sort: 'created_at', direction: 'desc',
    ...overrides,
  };
}

test('filters share one query and grouping is presentation only', () => {
  const values = filters({ ownerUserId: 'u2', destination: 'device', q: ' %_ ', groupByUser: true });
  assert.equal(taskQuery(values, true), 'owner_user_id=u2&destination=device&q=%25_');
  assert.equal(taskQuery(filters(), true), '');
});

test('normal users cannot activate admin-only owner and destination filters', () => {
  const result = taskQuery(filters({ ownerUserId: 'u1', destination: 'library', sort: 'user', direction: 'asc' }), false);
  assert.equal(result, '');
});

test('paused tasks remain selectable through the cancelled status filter', () => {
  assert.equal(taskQuery(filters({ status: 'cancelled', direction: 'asc' }), true), 'status=cancelled&direction=asc');
  assert.equal(taskActionState(tasks[2]).canResume, true);
});

function batchContext(accept = () => true) {
  const requests = [], messages = [];
  return {
    requests, messages, confirm: accept, isCurrent: () => true,
    toast: { show: text => messages.push(text) },
    api: (_path, { body }) => requests.push(body),
  };
}

test('batch limits use unique current targets and do not truncate or clear selection', async () => {
  const items = Array.from({ length: 101 }, (_, i) => ({ id: String(i), status: 'failed' }));
  const selected = new Set(items.map(item => item.id));
  const context = batchContext();
  await submitTaskBatch(context, 'retry', selected, () => items);
  assert.equal(selected.size, 101);
  assert.equal(context.requests.length, 0);
  assert.match(context.messages[0], /100/);
  await submitTaskBatch(context, 'retry', [...selected, '1'], () => items.slice(0, 100));
  assert.equal(context.requests.length, 1);
  assert.deepEqual(context.requests[0].task_ids, items.slice(0, 100).map(item => item.id));
});

test('confirmation intersects the original IDs and preserves the original execution and export', async () => {
  let current = [tasks[0], { ...tasks[1], finished_at: 10, export_created_at: 5 }, tasks[2]];
  const context = batchContext(() => {
    current = [{ ...tasks[1], finished_at: 20, export_created_at: 15 },
      { id: 'new', status: 'success' }, { ...tasks[2], status: 'running' }];
    return true;
  });
  await submitTaskBatch(context, 'delete', ['a', 'b', 'c', 'new'], () => current);
  assert.deepEqual(context.requests[0].task_ids, ['b']);
  assert.deepEqual(context.requests[0].expected, { b: { status: 'success', finished_at: 10, export_created_at: 5 } });
});

test('retry all failed does not replace a recovered target or submit an empty batch', async () => {
  let current = tasks, reloads = 0;
  const context = batchContext(() => {
    current = [{ ...tasks[0], status: 'success' }, { ...tasks[1], status: 'failed' }, tasks[2]];
    return true;
  });
  await submitTaskBatch(context, 'retry', ['a', 'b', 'c'], () => current, () => reloads++, true);
  assert.equal(context.requests.length, 0);
  assert.equal(reloads, 1);
  assert.match(context.messages[0], /重新选择/);
});

test('paused classification prefers phase and keeps legacy snapshots compatible', () => {
  assert.equal(isPausedTask({ status: 'cancelled', phase: 'paused' }), true);
  assert.equal(isPausedTask({ status: 'cancelled', phase: 'cancelled', error: '任务已暂停' }), true);
  assert.equal(isPausedTask({ status: 'cancelled', phase: 'cancelled', error: '任务已取消' }), false);
});

test('stopping phases hide conflicting actions until the terminal event arrives', () => {
  const cancelling = { status: 'running', phase: 'cancelling' };
  assert.equal(isStoppingTask(cancelling), true);
  assert.deepEqual(taskActionState(cancelling), {
    active: true,
    paused: false,
    stopping: true,
    canPause: false,
    canCancel: false,
    canResume: false,
  });
  assert.equal(taskActionState({ status: 'cancelled', phase: 'paused' }).canResume, true);
});
