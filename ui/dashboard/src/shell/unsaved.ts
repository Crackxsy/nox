/**
 * What is typed but not saved yet. A form registers its question while it is dirty; the route asks
 * it before the page (and with it the form) goes away, and the browser asks before a reload.
 */

import { useEffect } from 'react';

const open = new Map<symbol, string>();

export function useUnsaved(dirty: boolean, question: string): void {
  useEffect(() => {
    if (!dirty) return;
    const token = Symbol();
    open.set(token, question);
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener('beforeunload', warn);
    return () => {
      open.delete(token);
      window.removeEventListener('beforeunload', warn);
    };
  }, [dirty, question]);
}

/** True when nothing is unsaved, or the person agrees to lose it. */
export function mayLeave(): boolean {
  const [question] = open.values();
  return question === undefined || window.confirm(question);
}
