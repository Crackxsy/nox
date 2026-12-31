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
type Part = Partial<Record<Key, string>>;

/**
 * The copy fetched later than the start dictionary, one part per place that says it. Each `import()`
 * is written out so the build makes one chunk per file.
 */
const PARTS = {
  more: {
    de: async () => (await import('./de.more')).deMore,
    en: async () => (await import('./en.more')).enMore,
  },
  devices: {
    de: async () => (await import('./de.devices')).deDevices,
    en: async () => (await import('./en.devices')).enDevices,
  },
  caps: {
    de: async () => (await import('./de.caps')).deCaps,
    en: async () => (await import('./en.caps')).enCaps,
  },
  nodes: {
    de: async () => (await import('./de.nodes')).deNodes,
    en: async () => (await import('./en.nodes')).enNodes,
  },
  tiles: {
    de: async () => (await import('./de.tiles')).deTiles,
    en: async () => (await import('./en.tiles')).enTiles,
  },
  health: {
    de: async () => (await import('./de.health')).deHealth,
    en: async () => (await import('./en.health')).enHealth,
  },
  first: {
    de: async () => (await import('./de.first')).deFirst,
    en: async () => (await import('./en.first')).enFirst,
  },
  pin: {
    de: async () => (await import('./de.pin')).dePin,
    en: async () => (await import('./en.pin')).enPin,
  },
} satisfies Record<string, Record<Lang, () => Promise<Part>>>;

/** The files already merged into `tables`. A failed load is not remembered: the next call retries. */
const loaded = new Set<string>();

async function load(name: string, lang: Lang, fetchPart: () => Promise<Part>): Promise<void> {
  const file = `${lang}.${name}`;
  if (loaded.has(file)) return;
  Object.assign(tables[lang], await fetchPart());
  loaded.add(file);
}

const loadPart = (name: keyof typeof PARTS, lang: Lang) => load(name, lang, PARTS[name][lang]);

const loadHealthTable = (lang: Lang) => loadPart('health', lang);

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
  await load('start', lang, async () =>
    lang === 'de' ? (await import('./de')).de : (await import('./en')).en,
  );
  if (healthWanted) await loadHealth(lang);
}

/** The copy of the lazily loaded areas, for `lang`; awaited before such an area renders. */
export const loadMore = (lang: Lang) => loadPart('more', lang);
/** Geräte & Fähigkeiten › Geräte: fetched with that area only. */
export const loadDevicesCopy = (lang: Lang) => loadPart('devices', lang);
/** Geräte & Fähigkeiten › Fähigkeiten: fetched with that tab only. */
export const loadCaps = (lang: Lang) => loadPart('caps', lang);
/** Geräte › Computer und Server (only that section uses it). */
export const loadNodes = (lang: Lang) => loadPart('nodes', lang);
/** The settings tiles that are fetched on their own. */
export const loadTiles = (lang: Lang) => loadPart('tiles', lang);
/** The copy of the first start. */
export const loadFirst = (lang: Lang) => loadPart('first', lang);
/** The copy of the PIN dialog. */
export const loadPin = (lang: Lang) => loadPart('pin', lang);

/** A lazily loaded module together with the parts it says, in the page's language. */
function withParts<M>(module: () => Promise<M>, ...names: (keyof typeof PARTS)[]): Promise<M> {
  return Promise.all([module(), ...names.map((name) => loadPart(name, active))]).then(([m]) => m as M);
}

/** A lazily loaded module together with the PIN dialog's copy. */
export const withPinCopy = <M>(module: () => Promise<M>) => withParts(module, 'pin');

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
export function withHealthCopy<M>(module: () => Promise<M>): Promise<M> {
  return Promise.all([module(), loadHealth(active)]).then(([m]) => m);
}

/** A lazily loaded module together with the computer copy of the page's language. */
export const withNodeCopy = <M>(module: () => Promise<M>) => withParts(module, 'nodes');
/** A lazily loaded module together with the Fähigkeiten copy. */
export const withCapsCopy = <M>(module: () => Promise<M>) => withParts(module, 'caps');
/** A settings tile together with the tiles' copy. */
export const withTilesCopy = <M>(module: () => Promise<M>) => withParts(module, 'tiles');
/** The Geräte area: the area copy and its own. */
export const withDevicesCopy = <M>(module: () => Promise<M>) => withParts(module, 'more', 'devices');
/** The first start: its own copy, the area copy and the tiles' (it shows settings tiles). */
export const withFirstCopy = <M>(module: () => Promise<M>) => withParts(module, 'more', 'tiles', 'first');
/**
 * A lazily loaded module together with the area copy of the page's language - what every
 * `React.lazy` in the shell uses, so an area never renders before its words are there.
 */
export const withCopy = <M>(module: () => Promise<M>) => withParts(module, 'more');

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
