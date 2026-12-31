/**
 * The first start must not lock itself out: the downloads come before the privacy choice, and a
 * level that downloads nothing says what is still missing before it is saved.
 */

import { act, render, screen } from '@testing-library/react';
import type { ReactElement } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import FirstRun from '../areas/FirstRun';
import { FIRST_RUN_KEY } from '../areas/firstRunFlag';
import { translator } from '../i18n';
import type { IpcClient } from '../ipc';

const t = translator('de');

const MODEL = {
  engine: 'supertonic',
  configured_engine: 'supertonic',
  directory: 'models',
  files: 2,
  missing: ['a', 'b'],
  present: false,
  size_bytes: 401_000_000,
  missing_bytes: 401_000_000,
  license: '',
  running: false,
  outcome: null,
  detail: '',
  progress: null,
  privacy_mode: 'balanced',
  download_blocked: false,
  restart_required: false,
};

const PRESENT = { ...MODEL, missing: [], present: true, missing_bytes: 0 };

/** A local model is ready, so the privacy step has nothing to say about thinking. */
const THINKING = {
  components: {
    'ai.claude_code': { status: 'unavailable' },
    'ai.ollama': { status: 'available' },
  },
};

function fake(replies: Record<string, unknown>) {
  const calls: string[] = [];
  const client = {
    request: async (name: string) => {
      calls.push(name);
      return replies[name] ?? (name === 'health.get' ? THINKING : {});
    },
  } as unknown as IpcClient;
  return { client, calls };
}

const click = async (name: string) =>
  act(async () => screen.getByRole('button', { name }).click());

const heading = () => screen.getByRole('heading', { level: 1 }).textContent;

/** Name, thinking, voice, downloads, privacy. */
async function toPrivacy(replies: Record<string, unknown>) {
  const { client, calls } = fake(replies);
  await act(async () => {
    render(<FirstRun t={t} lang="de" client={client} onDone={vi.fn()} />);
  });
  for (let i = 0; i < 4; i += 1) await click(t('ux_first_next'));
  return calls;
}

const pick = async (name: RegExp) => act(async () => screen.getByRole('radio', { name }).click());

beforeEach(() => window.localStorage.removeItem(FIRST_RUN_KEY));

describe('the first run: privacy and downloads', () => {
  it('offers the downloads before it asks how private Nox should be', async () => {
    const { client } = fake({ 'voice.model.status': MODEL, 'voice.hearing.status': MODEL });
    await act(async () => {
      render(<FirstRun t={t} lang="de" client={client} onDone={vi.fn()} />);
    });
    await click(t('ux_first_next'));
    await click(t('ux_first_next'));
    expect(heading()).toBe(t('ux_first_voice_title'));
    await click(t('ux_first_next'));
    expect(heading()).toBe(t('ux_first_download_title'));
    await click(t('ux_first_next'));
    expect(heading()).toBe(t('ux_first_privacy_title'));
  });

  it('says what a level without downloads leaves missing, and leads back to them', async () => {
    await toPrivacy({ 'voice.model.status': MODEL, 'voice.hearing.status': PRESENT });
    expect(screen.queryByRole('alert')).toBeNull();
    await pick(/^Offline/);
    const warning = await screen.findByRole('alert');
    expect(warning.textContent).toContain(t('voicemodel_title'));
    expect(warning.textContent).not.toContain(t('voicehearing_title'));
    await click(t('ux_first_back_downloads'));
    expect(heading()).toBe(t('ux_first_download_title'));
  });

  it('says that a running download would be stopped', async () => {
    await toPrivacy({
      'voice.model.status': PRESENT,
      'voice.hearing.status': { ...MODEL, running: true },
    });
    await pick(/^Nur lokal/);
    expect((await screen.findByRole('alert')).textContent).toContain(
      t('ux_first_privacy_stops_download'),
    );
  });

  it('offers a security PIN after the privacy choice, and it can be skipped', async () => {
    await toPrivacy({ 'voice.model.status': PRESENT, 'voice.hearing.status': PRESENT });
    await click(t('ux_first_next'));
    // Between the two: the microphone question and what Nox remembers.
    await click(t('ux_first_skip'));
    await click(t('ux_first_skip'));
    expect(heading()).toBe(t('first_pin_title'));
    expect(await screen.findByLabelText(t('pinmanage_new'))).toBeTruthy();
    await click(t('ux_first_skip'));
    expect(heading()).toBe(t('first_talk_title'));
  });

  it('warns about nothing when both models are there', async () => {
    await toPrivacy({ 'voice.model.status': PRESENT, 'voice.hearing.status': PRESENT });
    await pick(/^Offline/);
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('the first run: a privacy level changed elsewhere', () => {
  /** Opens at Standard; `change` is what a voice command or another view does meanwhile. */
  async function atPrivacy() {
    const { client, calls } = fake({ 'voice.model.status': PRESENT, 'voice.hearing.status': PRESENT });
    const view = (level: string) => (
      <FirstRun t={t} lang="de" client={client} currentPrivacy={level} onDone={vi.fn()} />
    );
    let rerender: (ui: ReactElement) => void = () => undefined;
    await act(async () => {
      ({ rerender } = render(view('balanced')));
    });
    for (let i = 0; i < 4; i += 1) await click(t('ux_first_next'));
    const change = async (level: string) => act(async () => rerender(view(level)));
    return { calls, change };
  }

  const checked = (name: RegExp) => (screen.getByRole('radio', { name }) as HTMLInputElement).checked;

  it('shows the stricter level and does not loosen it again', async () => {
    const { calls, change } = await atPrivacy();
    await change('offline');
    expect(checked(/^Offline/)).toBe(true);
    await click(t('ux_first_next'));
    expect(calls).not.toContain('privacy.set');
  });

  it('does not take back a tightening that came after the choice', async () => {
    const { calls, change } = await atPrivacy();
    await pick(/^Nur lokal/);
    await change('offline');
    expect(checked(/^Offline/)).toBe(true);
    await click(t('ux_first_next'));
    expect(calls).not.toContain('privacy.set');
  });

  it('still saves a chosen level that is stricter than the one in force', async () => {
    const { calls, change } = await atPrivacy();
    await pick(/^Offline/);
    await change('private');
    expect(checked(/^Offline/)).toBe(true);
    await click(t('ux_first_next'));
    expect(calls).toContain('privacy.set');
  });
});
