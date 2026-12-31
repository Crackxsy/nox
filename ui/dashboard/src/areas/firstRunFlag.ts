/**
 * Whether the first start was finished or skipped in this browser, or is still open (shown but not
 * finished: a reload brings it back). Kept apart from the flow itself so the shell can ask without
 * loading it.
 */

export const FIRST_RUN_KEY = 'nox.firstRun';

function stored(): string | null {
  try {
    return window.localStorage.getItem(FIRST_RUN_KEY);
  } catch {
    return null;
  }
}

function store(state: 'open' | 'done'): void {
  try {
    window.localStorage.setItem(FIRST_RUN_KEY, state);
  } catch {
    // Blocked storage: the flow simply finishes for this session.
  }
}

export const firstRunDone = (): boolean => stored() === 'done';
export const firstRunOpen = (): boolean => stored() === 'open';
export const markFirstRunOpen = (): void => store('open');
export const markFirstRunDone = (): void => store('done');
