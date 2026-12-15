import * as implementation from './tasks-impl.mjs';

export {
  clearTaskPageSessionState,
  isPausedTask,
  isStoppingTask,
  taskActionState,
} from './tasks-impl.mjs';

function takeRequestedOwner() {
  try {
    const value = sessionStorage.getItem('bili-v070-task-owner') || '';
    if (value) sessionStorage.removeItem('bili-v070-task-owner');
    return value;
  } catch {
    return '';
  }
}

export async function mount(root, context) {
  const requestedOwner = takeRequestedOwner();
  return implementation.mount(root, context, requestedOwner);
}
