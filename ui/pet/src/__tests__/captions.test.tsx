/**
 * Captions on the pet page: how a sentence is cut and timed, when the chip is shown, and that the
 * words only ever come from the one event meant for them.
 */

import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { Subtitle } from '../Subtitle';
import { INITIAL_STATE, SUBTITLE_MAX_CHARS, reduceEvent } from '../petState';
import { PET_PATTERNS } from '../ipc';
import {
  PAGE_CHARS,
  SUBTITLE_EXPIRY_MS,
  captionSuppressed,
  pageDurationMs,
  paginate,
} from '../captionLogic';

beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('paginate', () => {
  it('keeps a short sentence in one piece', () => {
    expect(paginate('Das Licht ist an.')).toEqual(['Das Licht ist an.']);
  });

  it('cuts between words and never makes an empty or oversized piece', () => {
    const text = Array.from({ length: 40 }, (_, i) => `wort${i}`).join(' ');
    const pages = paginate(text);
    expect(pages.length).toBeGreaterThan(2);
    for (const page of pages) {
      expect(page.length).toBeGreaterThan(0);
      expect(page.length).toBeLessThanOrEqual(PAGE_CHARS);
      expect(page).not.toMatch(/^\s|\s$/);
    }
    expect(pages.join(' ')).toBe(text);
  });

  it('cuts a word that is longer than a piece', () => {
    const pages = paginate(`a ${'x'.repeat(PAGE_CHARS * 2 + 5)} b`);
    expect(pages.every((p) => p.length <= PAGE_CHARS)).toBe(true);
    expect(pages.join('')).toContain('x'.repeat(PAGE_CHARS * 2 + 5));
  });

  it('has nothing for blank text', () => {
    expect(paginate('   \n ')).toEqual([]);
  });
});

describe('pageDurationMs', () => {
  it('follows the length within fixed bounds', () => {
    expect(pageDurationMs('Ja.')).toBe(1400);
    expect(pageDurationMs('x'.repeat(42))).toBe(3000);
    expect(pageDurationMs('x'.repeat(5000))).toBe(6000);
  });
});

describe('the caption in the pet state', () => {
  it('starts empty and takes its words from subtitle.shown only', () => {
    expect(INITIAL_STATE.subtitle).toBeNull();
    const shown = reduceEvent(INITIAL_STATE, 'subtitle.shown', { utterance_id: 'u1', text: ' Hallo ' });
    expect(shown.subtitle).toEqual({ id: 'u1', text: 'Hallo' });
    // the other events about speech carry no words and leave it alone
    expect(reduceEvent(shown, 'tts.started', { utterance_id: 'u1', text: 'other' }).subtitle).toEqual(
      shown.subtitle,
    );
    expect(reduceEvent(INITIAL_STATE, 'tts.chunk', { text: 'secret' }).subtitle).toBeNull();
  });

  it('ignores a caption without words and cuts one that is too long', () => {
    expect(reduceEvent(INITIAL_STATE, 'subtitle.shown', { utterance_id: 'u1', text: '  ' })).toBe(INITIAL_STATE);
    expect(reduceEvent(INITIAL_STATE, 'subtitle.shown', { utterance_id: 'u1', text: 7 })).toBe(INITIAL_STATE);
    const long = reduceEvent(INITIAL_STATE, 'subtitle.shown', { utterance_id: 'u1', text: 'x'.repeat(9000) });
    expect(long.subtitle?.text.length).toBe(SUBTITLE_MAX_CHARS);
  });

  it('clears for its own sentence, not for another one', () => {
    const shown = reduceEvent(INITIAL_STATE, 'subtitle.shown', { utterance_id: 'u2', text: 'Zwei.' });
    expect(reduceEvent(shown, 'subtitle.cleared', { utterance_id: 'u1' })).toBe(shown);
    expect(reduceEvent(shown, 'subtitle.cleared', { utterance_id: 'u2' }).subtitle).toBeNull();
    expect(reduceEvent(shown, 'subtitle.cleared', {}).subtitle).toBeNull();
    expect(reduceEvent(INITIAL_STATE, 'subtitle.cleared', { utterance_id: 'u2' })).toBe(INITIAL_STATE);
  });

  it('is gone when the core says it is stopping', () => {
    const shown = reduceEvent(INITIAL_STATE, 'subtitle.shown', { utterance_id: 'u1', text: 'Hallo' });
    expect(reduceEvent(shown, 'system.stopping', {}).subtitle).toBeNull();
  });

  it('asks the core for subtitle events', () => {
    expect(PET_PATTERNS).toContain('subtitle.*');
  });
});

describe('captionSuppressed', () => {
  const calm = {
    overlay: false,
    preview: false,
    gameActive: false,
    connected: true,
    muted: false,
    privateSession: false,
    privacyMode: 'balanced',
  };

  it('lets a caption through when nothing asks for quiet', () => {
    expect(captionSuppressed(calm)).toBe(false);
  });

  it.each([
    ['the stream overlay', { overlay: true }],
    ['a preview frame', { preview: true }],
    ['a game or a program owning the screen', { gameActive: true }],
    ['no connection', { connected: false }],
    ['muted', { muted: true }],
    ['private mode', { privateSession: true }],
    ['the privacy mode private', { privacyMode: 'private' }],
  ])('keeps it off for %s', (_name, over) => {
    expect(captionSuppressed({ ...calm, ...over })).toBe(true);
  });
});

describe('Subtitle', () => {
  const caption = { id: 'u1', text: 'Das Licht im Wohnzimmer ist jetzt an.' };

  it('shows the sentence as plain text', () => {
    render(<Subtitle subtitle={caption} suppressed={false} />);
    expect(screen.getByTestId('pet-subtitle').textContent).toBe(caption.text);
  });

  it('renders markup as text, not as elements', () => {
    render(<Subtitle subtitle={{ id: 'u1', text: '<img src=x onerror=alert(1)> hi' }} suppressed={false} />);
    const chip = screen.getByTestId('pet-subtitle');
    expect(chip.querySelector('img')).toBeNull();
    expect(chip.textContent).toContain('<img');
  });

  it('shows nothing without a caption or while suppressed', () => {
    const { container, rerender } = render(<Subtitle subtitle={null} suppressed={false} />);
    expect(container.innerHTML).toBe('');
    rerender(<Subtitle subtitle={caption} suppressed />);
    expect(container.innerHTML).toBe('');
    rerender(<Subtitle subtitle={caption} suppressed={false} />);
    expect(screen.getByTestId('pet-subtitle')).toBeTruthy();
  });

  it('is not announced a second time to a screen reader', () => {
    render(<Subtitle subtitle={caption} suppressed={false} />);
    const chip = screen.getByTestId('pet-subtitle');
    expect(chip.getAttribute('aria-live')).toBeNull();
    expect(chip.getAttribute('role')).toBeNull();
  });

  it('moves through a long sentence two lines at a time, one timer per piece', () => {
    const text = Array.from({ length: 30 }, (_, i) => `wort${i}`).join(' ');
    const pages = paginate(text);
    render(<Subtitle subtitle={{ id: 'u1', text }} suppressed={false} />);
    const chip = () => screen.getByTestId('pet-subtitle');
    expect(chip().textContent).toBe(pages[0]);
    expect(chip().getAttribute('data-pages')).toBe(String(pages.length));
    act(() => {
      vi.advanceTimersByTime(pageDurationMs(pages[0]));
    });
    expect(chip().textContent).toBe(pages[1]);
    for (const page of pages.slice(1, -1)) {
      act(() => {
        vi.advanceTimersByTime(pageDurationMs(page));
      });
    }
    expect(chip().textContent).toBe(pages[pages.length - 1]);
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    // the last piece stays until the core clears the caption (or it expires)
    expect(chip().textContent).toBe(pages[pages.length - 1]);
  });

  it('starts the next sentence at its first piece', () => {
    const text = Array.from({ length: 30 }, (_, i) => `wort${i}`).join(' ');
    const { rerender } = render(<Subtitle subtitle={{ id: 'u1', text }} suppressed={false} />);
    act(() => {
      vi.advanceTimersByTime(pageDurationMs(paginate(text)[0]));
    });
    expect(screen.getByTestId('pet-subtitle').getAttribute('data-page')).toBe('2');
    rerender(<Subtitle subtitle={{ id: 'u2', text: 'Neu.' }} suppressed={false} />);
    expect(screen.getByTestId('pet-subtitle').textContent).toBe('Neu.');
  });

  it('goes by itself if the core never says the sentence is over', () => {
    const { container } = render(<Subtitle subtitle={caption} suppressed={false} />);
    act(() => {
      vi.advanceTimersByTime(SUBTITLE_EXPIRY_MS);
    });
    expect(container.innerHTML).toBe('');
  });
});

describe('a long caption', () => {
  // the longest the core sends
  const text = 'Heute Abend bleibt es in der Stadt trocken und ruhig. '.repeat(8).trim().slice(0, 400);

  it('is timed as the core expects (`nox.pet.subtitles.reading_s`)', () => {
    const total = paginate(text).reduce((ms, page) => ms + pageDurationMs(page), 0);
    expect(Math.abs(total - 28071)).toBeLessThan(10);
  });

  it('shows every piece for at least 1.4 s and outlasts a slow voice', () => {
    render(<Subtitle subtitle={{ id: 'u1', text }} suppressed={false} />);
    const pages = paginate(text);
    let shown = 0;
    for (let i = 0; i < pages.length - 1; i += 1) {
      expect(screen.getByTestId('pet-subtitle').textContent).toBe(pages[i]);
      const ms = pageDurationMs(pages[i]);
      expect(ms).toBeGreaterThanOrEqual(1400);
      act(() => void vi.advanceTimersByTime(ms));
      shown += ms;
    }
    expect(screen.getByTestId('pet-subtitle').textContent).toBe(pages[pages.length - 1]);
    // the voice is still speaking: the safety net for a lost event must not take it down yet
    act(() => void vi.advanceTimersByTime(SUBTITLE_EXPIRY_MS + 1000 - shown));
    expect(screen.queryByTestId('pet-subtitle')).not.toBeNull();
    act(() => void vi.advanceTimersByTime(SUBTITLE_EXPIRY_MS));
    expect(screen.queryByTestId('pet-subtitle')).toBeNull();
  });
});
