/**
 * The translator itself, kept apart from `labels.ts` so the two can import each other's pieces
 * without a cycle: `core.ts` knows nothing about identifiers, `labels.ts` knows nothing about
 * language detection, and `index.ts` is the single import site for both.
 */

import { type Lang, pickLang } from '../../../shared/lang';
import type { Key } from './de';

export type { Key, Lang };
export { pickLang };
export type T = (key: Key) => string;

/**
 * The dictionaries loaded so far. Each language comes in two parts - what the shell and Heute say
 * (`loadLang`, awaited by `main.tsx` before the first render) and what the lazily loaded areas say
 * (`loadMore`) - so a reader downloads one language, and only the part the page needs (Spec
 * UX-Neubau §12). The test setup loads everything.
 */
const tables: Record<Lang, Partial<Record<Key, string>>> = { de: {}, en: {} };
const loaded = {
  de: false,
  en: false,
  deMore: false,
  enMore: false,
  deNodes: false,
  enNodes: false,
  deHealth: false,
  enHealth: false,
  deFirst: false,
  enFirst: false,
  dePin: false,
  enPin: false,
};
/** The page's language, as `loadLang` was last asked for it. */
let active: Lang = 'de';
/**
 * Whether a health view has asked for its sentences. A language switch afterwards (`loadLang`)
 * fetches them in the new language too, or the open view would show the raw codes.
 */
let healthWanted = false;

/**
 * Every dictionary loaded so far. Complete once `loadLang` and `loadMore` have run for a language;
 * the test setup loads everything, so the parity tests see both full tables.
 */
export const DICT = tables as Record<Lang, Record<Key, string>>;

/**
 * The start dictionary of `lang` - and the one way to switch the page's language: whatever lazily
 * loaded copy is already in use (the health sentences) is fetched in the new language as well.
 */
export async function loadLang(lang: Lang): Promise<void> {
  active = lang;
  if (lang === 'de' && !loaded.de) {
    Object.assign(tables.de, (await import('./de')).de);
    loaded.de = true;
  }
  if (lang === 'en' && !loaded.en) {
    Object.assign(tables.en, (await import('./en')).en);
    loaded.en = true;
  }
  if (healthWanted) await loadHealth(lang);
}

/** The copy of the lazily loaded areas, for `lang`; awaited before such an area renders. */
export async function loadMore(lang: Lang): Promise<void> {
  if (lang === 'de' && !loaded.deMore) {
    Object.assign(tables.de, (await import('./de.more')).deMore);
    loaded.deMore = true;
  }
  if (lang === 'en' && !loaded.enMore) {
    Object.assign(tables.en, (await import('./en.more')).enMore);
    loaded.enMore = true;
  }
}

/** The copy of Geräte › Computer und Server, for `lang` (only that section uses it). */
export async function loadNodes(lang: Lang): Promise<void> {
  if (lang === 'de' && !loaded.deNodes) {
    Object.assign(tables.de, (await import('./de.nodes')).deNodes);
    loaded.deNodes = true;
  }
  if (lang === 'en' && !loaded.enNodes) {
    Object.assign(tables.en, (await import('./en.nodes')).enNodes);
    loaded.enNodes = true;
  }
}

/** The copy of the first start, for `lang`. */
export async function loadFirst(lang: Lang): Promise<void> {
  if (lang === 'de' && !loaded.deFirst) {
    Object.assign(tables.de, (await import('./de.first')).deFirst);
    loaded.deFirst = true;
  }
  if (lang === 'en' && !loaded.enFirst) {
    Object.assign(tables.en, (await import('./en.first')).enFirst);
    loaded.enFirst = true;
  }
}

/** The copy of the PIN dialog, for `lang`. */
export async function loadPin(lang: Lang): Promise<void> {
  if (lang === 'de' && !loaded.dePin) {
    Object.assign(tables.de, (await import('./de.pin')).dePin);
    loaded.dePin = true;
  }
  if (lang === 'en' && !loaded.enPin) {
    Object.assign(tables.en, (await import('./en.pin')).enPin);
    loaded.enPin = true;
  }
}

/** A lazily loaded module together with the PIN dialog's copy in the page's language. */
export function withPinCopy<M>(load: () => Promise<M>): Promise<M> {
  return Promise.all([load(), loadPin(active)]).then(([module]) => module);
}

async function loadHealthTable(lang: Lang): Promise<void> {
  if (lang === 'de' && !loaded.deHealth) {
    Object.assign(tables.de, (await import('./de.health')).deHealth);
    loaded.deHealth = true;
  }
  if (lang === 'en' && !loaded.enHealth) {
    Object.assign(tables.en, (await import('./en.health')).enHealth);
    loaded.enHealth = true;
  }
}

/**
 * The health codes' sentences, for `lang` (the health report, its history, the AI providers).
 *
 * A code is never shown without its sentence. If the German part cannot be fetched (a phone that
 * lost the network between two pages), the English one is used instead - `translator` falls back
 * to it. Only when no sentences can be had at all does this reject, so the view that needs them
 * reports its load error rather than a column of raw codes. A failed load is not remembered: the
 * next call tries again.
 */
export async function loadHealth(lang: Lang): Promise<void> {
  healthWanted = true;
  try {
    await loadHealthTable(lang);
    return;
  } catch (error) {
    if (lang === 'en') throw error;
  }
  await loadHealthTable('en');
}

/** A lazily loaded module together with the health copy of the page's language. */
export function withHealthCopy<M>(load: () => Promise<M>): Promise<M> {
  return Promise.all([load(), loadHealth(active)]).then(([module]) => module);
}

/** A lazily loaded module together with the computer copy of the page's language. */
export function withNodeCopy<M>(load: () => Promise<M>): Promise<M> {
  return Promise.all([load(), loadNodes(active)]).then(([module]) => module);
}

/** The first start: its own copy and the area copy (it shows settings tiles). */
export function withFirstCopy<M>(load: () => Promise<M>): Promise<M> {
  return Promise.all([load(), loadMore(active), loadFirst(active)]).then(([module]) => module);
}

/**
 * A lazily loaded module together with the area copy of the page's language - what every
 * `React.lazy` in the shell uses, so an area never renders before its words are there.
 */
export function withCopy<M>(load: () => Promise<M>): Promise<M> {
  return Promise.all([load(), loadMore(active)]).then(([module]) => module);
}

/** Whether `key` is in a loaded dictionary (`settingLabel` falls back to the path otherwise). */
export function hasKey(key: string): boolean {
  return key in tables[active] || key in tables.de || key in tables.en;
}

/**
 * A translator for `lang`. A string not loaded in that language falls back to German, then to
 * English (the health sentences, when the German part could not be fetched), and one not loaded at
 * all to its key - never to nothing.
 */
export function translator(lang: Lang): T {
  const table = tables[lang];
  return (key: Key) => table[key] ?? tables.de[key] ?? tables.en[key] ?? key;
}

/** Substitute `{0}`, `{1}` … in a translated pattern. Missing arguments stay as written. */
export function fill(pattern: string, ...args: (string | number)[]): string {
  return pattern.replace(/\{(\d+)\}/g, (match, index: string) => {
    const value = args[Number(index)];
    return value === undefined ? match : String(value);
  });
}
