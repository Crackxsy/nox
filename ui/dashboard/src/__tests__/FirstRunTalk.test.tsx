/**
 * The last page of the first start says how to talk to Nox - with the key that is really set, and
 * without promising a voice that is not there yet.
 */

import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import FirstRun from '../areas/FirstRun';
import { type Heard, heardFrom } from '../areas/firstRunHeard';
import { FIRST_RUN_KEY } from '../areas/firstRunFlag';
import { translator } from '../i18n';
import type { IpcClient } from '../ipc';

const t = translator('de');

const PRESENT = { files: 1, present: true, missing: [] };
const MISSING = { files: 1, present: false, missing: ['a'] };

const config = (values: Record<string, unknown> = {}) => ({
  values: {
    'voice.stt.push_to_talk_hotkey': 'ctrl+alt+space',
    'voice.stt.listening_mode': 'ptt_only',
    'privacy.capture.microphone': true,
    ...values,
  },
  schema: [],
});

async function toTalk(replies: Record<string, unknown> = {}, heard: Heard | null = null) {
  const all: Record<string, unknown> = {
    'config.get': config(),
    'voice.model.status': PRESENT,
    'voice.hearing.status': PRESENT,
    'health.get': { components: {} },
    ...replies,
  };
  const client = {
    request: async (name: string) => all[name] ?? {},
  } as unknown as IpcClient;
  await act(async () => {
    render(<FirstRun t={t} lang="de" client={client} onDone={vi.fn()} heard={heard} />);
  });
  const click = (name: string) => act(async () => screen.getByRole('button', { name }).click());
  for (let i = 0; i < 5; i += 1) await click(t('ux_first_next'));
  // The microphone question and what Nox remembers have their own tests.
  await click(t('ux_first_skip'));
  await click(t('ux_first_skip'));
  await click(t('ux_first_next'));
}

const page = () => screen.getByRole('dialog').textContent ?? '';

beforeEach(() => {
  window.localStorage.removeItem(FIRST_RUN_KEY);
  vi.spyOn(window.navigator, 'userAgent', 'get').mockReturnValue('Mozilla/5.0 (Windows NT 10.0)');
});
afterEach(() => vi.restoreAllMocks());

describe('the first run: how to talk to Nox', () => {
  it('names the push-to-talk key in words, and where to type instead', async () => {
    await toTalk();
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe(t('first_talk_title'));
    expect(page()).toContain('Halte Strg + Alt + Leertaste');
    expect(page()).toContain(t('first_talk_closed'));
    expect(page()).toContain(t('first_talk_type'));
    expect(screen.getByRole('button', { name: t('ux_first_done') })).toBeTruthy();
  });

  it('shows the key that is configured, and the wake word when Nox listens for it', async () => {
    await toTalk({
      'config.get': config({
        'voice.stt.push_to_talk_hotkey': 'ctrl+shift+n',
        'voice.stt.listening_mode': 'continuous',
      }),
    });
    expect(page()).toContain('Strg + Umschalt + N');
    expect(page()).toContain(t('first_talk_wake'));
    expect(page()).not.toContain(t('first_talk_closed'));
  });

  it('does not promise a voice that is still missing', async () => {
    await toTalk({ 'voice.hearing.status': MISSING });
    expect(page()).toContain(`Noch nicht bereit: ${t('voicehearing_title')}`);
  });

  it('says that freshly downloaded files count from the next start', async () => {
    await toTalk({ 'voice.model.status': { ...PRESENT, restart_required: true } });
    expect(page()).toContain(t('first_talk_restart'));
  });

  it('says when the microphone is off', async () => {
    await toTalk({ 'config.get': config({ 'privacy.capture.microphone': false }) });
    expect(page()).toContain(t('first_talk_mic_off'));
    expect(page()).not.toContain('Halte Strg');
  });

  it('says when voice is not running or the microphone fails', async () => {
    await toTalk({
      'health.get': { components: { voice: { status: 'limited', reason: 'mic_missing' } } },
    });
    expect(page()).toContain(t('first_talk_mic_trouble'));
  });

  it('offers no key where there is none', async () => {
    vi.spyOn(window.navigator, 'userAgent', 'get').mockReturnValue('Mozilla/5.0 (X11; Linux)');
    await toTalk();
    expect(page()).toContain(t('first_talk_no_hotkey'));
    expect(page()).not.toContain('Halte Strg');
  });
});

describe('the first run: say hello', () => {
  const probe = () => screen.getByTestId('first-talk-probe').textContent ?? '';

  it('says that nothing was heard yet', async () => {
    await toTalk();
    expect(probe()).toBe(t('first_probe_waiting'));
  });

  it('shows the sentence Nox understood and what to check when no answer is audible', async () => {
    await toTalk({}, { kind: 'text', text: 'Hallo Nox', addressed: true });
    expect(probe()).toContain('Hallo Nox');
    expect(probe()).toContain(t('first_probe_answer'));
  });

  it('says why nothing happens when the sentence was not meant for Nox', async () => {
    await toTalk({}, { kind: 'text', text: 'Guten Morgen', addressed: false });
    expect(probe()).toContain('Guten Morgen');
    expect(probe()).toContain(t('first_probe_not_addressed'));
  });

  it('says what to do when the words could not be understood', async () => {
    await toTalk({}, { kind: 'unclear' });
    expect(probe()).toBe(t('first_probe_unclear'));
  });

  it('asks for no test while the microphone is off', async () => {
    await toTalk({ 'config.get': config({ 'privacy.capture.microphone': false }) });
    expect(screen.queryByTestId('first-talk-probe')).toBeNull();
  });

  it('reads what was heard from the voice events', () => {
    expect(heardFrom(null, 'voice.input_started', {})).toEqual({ kind: 'listening' });
    expect(heardFrom(null, 'voice.input_stopped', { dropped: true })).toEqual({ kind: 'unclear' });
    const text = heardFrom(null, 'voice.transcript_ready', { text: ' Hallo ', addressed_to_nox: true });
    expect(text).toEqual({ kind: 'text', text: 'Hallo', addressed: true });
    expect(heardFrom(null, 'voice.transcript_ready', { text: '' })).toEqual({ kind: 'unclear' });
    expect(heardFrom(text, 'voice.input_stopped', {})).toBe(text);
    expect(heardFrom(text, 'state.changed', {})).toBe(text);
  });
});
