/**
 * The first start asks before it listens - yes or no to the microphone, nothing preselected - and
 * says in a step of its own what Nox remembers, for how long and where to delete it, with the
 * learning switch beside it. Skipping or leaving writes nothing.
 */

import { act, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import FirstRun from '../areas/FirstRun';
import { FIRST_RUN_KEY } from '../areas/firstRunFlag';
import { type Lang, translator } from '../i18n';
import type { IpcClient } from '../ipc';

const t = translator('de');

const PRESENT = { files: 1, present: true, missing: [] };
const MIC = 'privacy.capture.microphone';
const LEARN = 'memory.capture_enabled';
const KEEP = 'privacy.retention.raw_transcripts_days';

interface Core {
  values?: Record<string, unknown>;
  /** The answer to `config.set`; a thrown error stands for the core's refusal. */
  set?: (payload: { values: Record<string, unknown>; pin?: string }) => unknown;
  /** `config.get` fails. */
  blind?: boolean;
}

function fake({ values = {}, set, blind = false }: Core = {}) {
  const state: Record<string, unknown> = { [MIC]: false, [LEARN]: true, [KEEP]: 7, ...values };
  const sent: Record<string, unknown>[] = [];
  const client = {
    request: async (name: string, payload: { values: Record<string, unknown>; pin?: string }) => {
      if (name === 'config.get') {
        if (blind) throw new Error('offline');
        return { values: { ...state }, schema: [] };
      }
      if (name === 'config.set') {
        sent.push(payload.values);
        if (set) return set(payload);
        Object.assign(state, payload.values);
        return { ok: true, applied: Object.keys(payload.values), restart_required: [], errors: {} };
      }
      if (name.startsWith('voice.')) return PRESENT;
      if (name === 'health.get') return { components: {} };
      return {};
    },
  } as unknown as IpcClient;
  return { client, sent };
}

const button = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement;
const click = async (name: string) => act(async () => button(name).click());
const heading = () => screen.getByRole('heading', { level: 1 }).textContent;
const page = () => screen.getByRole('dialog').textContent ?? '';
const radio = (name: string) => screen.getByRole('radio', { name: new RegExp(`^${name}`) }) as HTMLInputElement;
const pick = async (name: string) => act(async () => radio(name).click());
const learnBox = () => screen.getByRole('checkbox', { name: t('setting_memory_capture_enabled') }) as HTMLInputElement;

/** Name, thinking, voice, downloads, privacy - then the microphone. */
async function toMic(core: Core = {}, lang: Lang = 'de') {
  const found = fake(core);
  const done = vi.fn();
  const words = translator(lang);
  await act(async () => {
    render(<FirstRun t={words} lang={lang} client={found.client} onDone={done} />);
  });
  for (let i = 0; i < 5; i += 1) await click(words('ux_first_next'));
  return { ...found, done };
}

async function toMemory(core: Core = {}) {
  const found = await toMic(core);
  await click(t('ux_first_skip'));
  return found;
}

beforeEach(() => window.localStorage.removeItem(FIRST_RUN_KEY));
afterEach(() => vi.restoreAllMocks());

describe('the first run: the microphone', () => {
  it('asks yes or no, with neither chosen, and waits for an answer', async () => {
    await toMic();
    expect(heading()).toBe(t('first_mic_title'));
    const question = screen.getByRole('group', { name: t('first_mic_title') });
    expect(within(question).getAllByRole('radio')).toHaveLength(2);
    expect(radio(t('first_mic_yes')).checked).toBe(false);
    expect(radio(t('first_mic_no')).checked).toBe(false);
    expect(button(t('ux_first_next')).disabled).toBe(true);
    expect(page()).toContain(t('first_mic_now_off'));
  });

  it('keeps it off on no, and says so where talking is explained', async () => {
    vi.spyOn(window.navigator, 'userAgent', 'get').mockReturnValue('Mozilla/5.0 (Windows NT 10.0)');
    const { sent } = await toMic();
    await pick(t('first_mic_no'));
    await click(t('ux_first_next'));
    expect(sent).toEqual([{ [MIC]: false }]);
    await click(t('ux_first_skip'));
    await click(t('ux_first_skip'));
    expect(heading()).toBe(t('first_talk_title'));
    expect(page()).toContain(t('first_talk_mic_off'));
  });

  it('opens it on yes', async () => {
    const { sent } = await toMic();
    await pick(t('first_mic_yes'));
    await click(t('ux_first_next'));
    expect(sent).toEqual([{ [MIC]: true }]);
    expect(heading()).toBe(t('first_mem_title'));
  });

  it('changes nothing when the step is skipped, even after a choice', async () => {
    const { sent } = await toMic({ values: { [MIC]: true } });
    expect(page()).toContain(t('first_mic_now_on'));
    await pick(t('first_mic_no'));
    await click(t('ux_first_skip'));
    expect(sent).toEqual([]);
  });

  it('changes nothing when the first start is put off at the question', async () => {
    const { sent, done } = await toMic();
    await pick(t('first_mic_yes'));
    await click(t('ux_first_skip_all'));
    expect(sent).toEqual([]);
    expect(done).toHaveBeenCalled();
  });

  it('does not move on when the core could not switch it now', async () => {
    await toMic({
      set: () => ({ ok: true, applied: [], restart_required: [MIC], errors: {} }),
    });
    await pick(t('first_mic_no'));
    await click(t('ux_first_next'));
    expect(heading()).toBe(t('first_mic_title'));
    expect(screen.getByRole('alert').textContent).toContain(t('first_not_applied'));
  });

  it('asks for the PIN when the core wants one', async () => {
    const refusal = Object.assign(new Error('config.set requires the security PIN'), { code: 'permission.denied' });
    await toMic({
      set: () => {
        throw refusal;
      },
    });
    await pick(t('first_mic_yes'));
    await click(t('ux_first_next'));
    expect(await screen.findByLabelText(t('pin_label'))).toBeTruthy();
    expect(heading()).toBe(t('first_mic_title'));
  });
});

describe('the first run: what Nox remembers', () => {
  it('says what, how long and where to delete it', async () => {
    await toMemory({ values: { [KEEP]: 30 } });
    expect(heading()).toBe(t('first_mem_title'));
    expect(page()).toContain('nach 30 Tagen');
    expect(page()).toContain(t('first_mem_talk_where'));
    expect(page()).toContain(t('first_mem_facts_where'));
    expect(page()).toContain(t('first_mem_backup'));
  });

  it.each([
    [1, 'first_mem_keep_day'],
    [0, 'first_mem_keep_none'],
    [null, 'first_mem_keep_forever'],
  ] as const)('words a retention of %s days', async (days, key) => {
    await toMemory({ values: { [KEEP]: days } });
    expect(page()).toContain(t(key));
  });

  it('switches learning off', async () => {
    const { sent } = await toMemory();
    expect(learnBox().checked).toBe(true);
    await act(async () => learnBox().click());
    expect(learnBox().checked).toBe(false);
    await click(t('ux_first_next'));
    expect(sent).toEqual([{ [LEARN]: false }]);
    expect(heading()).toBe(t('first_pin_title'));
  });

  it('writes nothing when the switch is left as it is, or the step skipped', async () => {
    const { sent } = await toMemory({ values: { [LEARN]: false } });
    expect(learnBox().checked).toBe(false);
    await click(t('ux_first_next'));
    expect(sent).toEqual([]);
  });

  it('shows no switch it could not read', async () => {
    await toMemory({ blind: true });
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(page()).toContain(t('first_mem_unknown'));
  });
});

describe('the first run: what it promises about backups', () => {
  it.each([
    ['de', /14 Tage.*länger/],
    ['en', /14 days.*longer/],
  ] as const)('does not call 14 days the limit (%s)', (lang, truth) => {
    expect(translator(lang)('first_mem_backup')).toMatch(truth);
  });
});

describe('the first run in English', () => {
  it('asks and explains in English', async () => {
    const en = translator('en');
    await toMic({}, 'en');
    await act(async () => undefined);
    expect(heading()).toBe('May Nox use the microphone?');
    await click(en('ux_first_skip'));
    expect(heading()).toBe('What Nox remembers');
    expect(page()).toContain('after 7 days');
  });
});
