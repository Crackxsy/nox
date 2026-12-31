/**
 * The caption's pure part: how a sentence is cut into pieces of two lines, and how long each piece
 * stays. No DOM, no clock; `Subtitle.tsx` does the showing.
 */

/** Characters that fit two lines of the caption chip in the pet window (260 px wide, 14 px type),
 * with room for words that wrap early. The chip clamps to two lines whatever happens. */
export const PAGE_CHARS = 60;
/** Speaking speed the pieces are timed with: about what the voice does, a little slower. */
const CHARS_PER_SECOND = 14;
const MIN_PAGE_MS = 1400;
const MAX_PAGE_MS = 6000;
/** A caption nobody cleared (a lost event) goes by itself this long after its pieces are through. */
export const SUBTITLE_EXPIRY_MS = 30_000;

/** `text` in pieces of at most `limit` characters, cut between words; a word longer than a piece
 * is cut inside it. Never returns an empty list for non-blank text, never an empty piece. */
export function paginate(text: string, limit: number = PAGE_CHARS): string[] {
  const pages: string[] = [];
  let line = '';
  for (const word of text.split(/\s+/).filter(Boolean)) {
    let rest = word;
    while (rest.length > limit) {
      if (line) {
        pages.push(line);
        line = '';
      }
      pages.push(rest.slice(0, limit));
      rest = rest.slice(limit);
    }
    if (line && line.length + 1 + rest.length > limit) {
      pages.push(line);
      line = rest;
    } else {
      line = line ? `${line} ${rest}` : rest;
    }
  }
  if (line) pages.push(line);
  return pages;
}

/** How long a piece stays before the next one follows. */
export function pageDurationMs(page: string): number {
  const ms = (page.length / CHARS_PER_SECOND) * 1000;
  return Math.round(Math.min(MAX_PAGE_MS, Math.max(MIN_PAGE_MS, ms)));
}

export interface QuietReasons {
  /** The OBS overlay: it is never shown words. */
  overlay: boolean;
  /** A dev still or preview frame. */
  preview: boolean;
  /** The shell says a game runs or a program owns the screen. */
  gameActive: boolean;
  connected: boolean;
  muted: boolean;
  privateSession: boolean;
  privacyMode: string;
}

/** Whether a caption the page holds must stay off the screen. The core already stops sending in
 * these cases; this is the page not showing what it still has (a game that starts, private mode
 * that is switched on, a connection that drops while a caption is up). */
export function captionSuppressed(r: QuietReasons): boolean {
  return (
    r.overlay ||
    r.preview ||
    r.gameActive ||
    !r.connected ||
    r.muted ||
    r.privateSession ||
    r.privacyMode === 'private'
  );
}
