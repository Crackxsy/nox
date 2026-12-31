/**
 * The caption under the figure: the sentence Nox is saying, two lines at a time.
 *
 * It only exists when the user switched captions on (`pet.subtitles`): without that the core never
 * sends the words, so there is nothing here to hide. It is also kept off the stream overlay, out of
 * private mode, and away from a running game or a program that owns the screen - the core stops
 * sending in those cases, and the page does not show what it already holds either.
 *
 * Nothing loops: a long sentence moves on with one timer per piece, and the caption goes when the
 * core says the sentence is over (or `SUBTITLE_EXPIRY_MS` after its last piece if that word never
 * came). The text
 * is rendered as text, never as markup, and is not announced a second time to a screen reader that
 * already hears the voice.
 */

import { useEffect, useMemo, useState } from 'react';

import type { Subtitle as SubtitleState } from './petState';
import { SUBTITLE_EXPIRY_MS, pageDurationMs, paginate } from './captionLogic';

export interface SubtitleProps {
  subtitle: SubtitleState | null;
  /** Something that must keep the caption off the screen: the overlay, private mode, a game, a
   * lost connection, a still frame. */
  suppressed: boolean;
}

export function Subtitle({ subtitle, suppressed }: SubtitleProps) {
  const key = subtitle ? `${subtitle.id}\u0000${subtitle.text}` : '';
  const pages = useMemo(() => (subtitle ? paginate(subtitle.text) : []), [subtitle]);
  // Which piece is up, for which caption: a new caption starts at the first piece without an
  // effect having to reset anything (adjusting state while rendering, as in `App.tsx`).
  const [progress, setProgress] = useState({ key: '', index: 0 });
  const [expired, setExpired] = useState('');
  const index = progress.key === key ? progress.index : 0;
  const live = key !== '' && key !== expired && !suppressed;

  useEffect(() => {
    if (!live || index >= pages.length - 1) return;
    const timer = window.setTimeout(
      () => setProgress({ key, index: index + 1 }),
      pageDurationMs(pages[index]),
    );
    return () => window.clearTimeout(timer);
  }, [live, key, index, pages]);

  useEffect(() => {
    if (!live) return;
    // counted from the last piece: a slow voice may still be speaking a long sentence
    const reading = pages.length > 1 ? pages.reduce((ms, page) => ms + pageDurationMs(page), 0) : 0;
    const timer = window.setTimeout(() => setExpired(key), reading + SUBTITLE_EXPIRY_MS);
    return () => window.clearTimeout(timer);
  }, [live, key, pages]);

  if (!live || pages.length === 0) return null;
  return (
    <p className="pet-subtitle" data-testid="pet-subtitle" data-page={index + 1} data-pages={pages.length}>
      {pages[Math.min(index, pages.length - 1)]}
    </p>
  );
}
