/**
 * The first start says what Nox can think with: it recognises what is there, offers the local
 * setup (size shown, started only by a click) when nothing is, and says what a strict privacy
 * level means for it.
 */

import { act, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import FirstRun from '../areas/FirstRun';
import { FIRST_RUN_KEY } from '../areas/firstRunFlag';
import { translator } from '../i18n';
import type { IpcClient } from '../ipc';

const t = translator('de');

const health = (claude: string, ollama: string) => ({
  components: {
    'ai.claude_code': { component: 'ai.claude_code', status: claude },
    'ai.ollama': { component: 'ai.ollama', status: ollama },
  },
});

const LOCAL_AI = {
  running: false,
  phase: 'idle',
  outcome: 'recommended',
  hardware: { ram_gb: 16, vram_gb: 8, machine: 'amd64' },
  recommendation: { model: 'qwen3:8b', reason: 'vram', download_gb: 5.2, measured: true },
  ollama: { reachable: true, installed: true, version: '0.5', has_model: false },
  privacy_mode: 'balanced',
};

const PRESENT = { files: 1, present: true, missing: [] };

function fake(replies: Record<string, unknown>) {
  const calls: string[] = [];
  const client = {
    request: async (name: string) => {
      calls.push(name);
      return replies[name] ?? {};
    },
  } as unknown as IpcClient;
  return { client, calls };
}

const click = async (name: string) =>
  act(async () => screen.getByRole('button', { name }).click());

async function toThinking(replies: Record<string, unknown>, currentPrivacy = 'balanced') {
  const { client, calls } = fake({
    'voice.model.status': PRESENT,
    'voice.hearing.status': PRESENT,
    'ai.setup.status': LOCAL_AI,
    ...replies,
  });
  await act(async () => {
    render(
      <FirstRun t={t} lang="de" client={client} currentPrivacy={currentPrivacy} onDone={vi.fn()} />,
    );
  });
  await click(t('ux_first_next'));
  return calls;
}

beforeEach(() => window.localStorage.removeItem(FIRST_RUN_KEY));

describe('the first run: a model to think with', () => {
  it('says so when Nox has none, and offers the local one with its size, unstarted', async () => {
    const calls = await toThinking({ 'health.get': health('unavailable', 'unavailable') });
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe(t('first_think_title'));
    expect(screen.getByText(t('first_think_none'))).toBeTruthy();
    expect(await screen.findByText(/qwen3:8b/)).toBeTruthy();
    expect(screen.getByText(/5,2/)).toBeTruthy();
    expect(screen.getByRole('button', { name: t('localai_setup') })).toBeTruthy();
    expect(calls).not.toContain('ai.setup.start');
  });

  it('recognises a signed-in Claude Code and says where the questions go', async () => {
    await toThinking({ 'health.get': health('available', 'unavailable') });
    expect(await screen.findByText(t('first_think_claude'))).toBeTruthy();
    expect(screen.queryByText(t('first_think_none'))).toBeNull();
  });

  it('recognises a local model and offers no second one', async () => {
    await toThinking({ 'health.get': health('unavailable', 'available') });
    expect(await screen.findByText(t('first_think_local'))).toBeTruthy();
    expect(screen.queryByRole('button', { name: t('localai_setup') })).toBeNull();
  });

  it('does not count an Ollama without the model', async () => {
    await toThinking({ 'health.get': health('unavailable', 'limited') });
    expect(await screen.findByText(t('first_think_none'))).toBeTruthy();
  });

  it('says it is still looking while the core has not checked yet', async () => {
    await toThinking({ 'health.get': { components: {} } });
    expect(screen.getByText(t('first_think_checking'))).toBeTruthy();
    expect(screen.queryByText(t('first_think_none'))).toBeNull();
  });

  it('does not promise Claude in a level that keeps it out', async () => {
    await toThinking({ 'health.get': health('available', 'unavailable') }, 'offline');
    expect(await screen.findByText(t('first_think_claude_blocked'))).toBeTruthy();
    expect(screen.queryByText(t('first_think_claude'))).toBeNull();
  });

  it('warns at the privacy choice that a strict level leaves only fixed sentences', async () => {
    await toThinking({ 'health.get': health('available', 'unavailable') });
    for (let i = 0; i < 3; i += 1) await click(t('ux_first_next'));
    await act(async () => screen.getByRole('radio', { name: /^Nur lokal/ }).click());
    expect((await screen.findByRole('alert')).textContent).toContain(t('first_privacy_no_thinking'));
    await click(t('first_back_think'));
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe(t('first_think_title'));
  });

  it('with Claude and a local model, says Claude answers first and promises nothing else', async () => {
    await toThinking({ 'health.get': health('available', 'available') });
    expect(await screen.findByText(t('first_think_claude_first'))).toBeTruthy();
    expect(screen.queryByText(t('first_think_claude'))).toBeNull();
    expect(screen.queryByText(t('first_think_local'))).toBeNull();
  });

  it('keeps "stays on this computer" for a level that keeps Claude out', async () => {
    await toThinking({ 'health.get': health('available', 'available') }, 'offline');
    expect(await screen.findByText(t('first_think_local'))).toBeTruthy();
    expect(screen.queryByText(t('first_think_claude_first'))).toBeNull();
  });

  it('warns that a strict level stops the running model download', async () => {
    await toThinking({
      'health.get': health('available', 'limited'),
      'ai.setup.status': { ...LOCAL_AI, running: true, phase: 'pull', outcome: null },
    });
    for (let i = 0; i < 3; i += 1) await click(t('ux_first_next'));
    await act(async () => screen.getByRole('radio', { name: /^Offline/ }).click());
    const warning = await screen.findByRole('alert');
    expect(warning.textContent).toContain(t('first_privacy_stops_model'));
    expect(warning.textContent).toContain(t('first_privacy_no_thinking'));
  });

  it('offers the Ollama download as a link in the page language', async () => {
    const missing = {
      reachable: false,
      installed: false,
      instructions: [
        'winget install --id Ollama.Ollama -e',
        'or the installer from https://ollama.com/download',
      ],
    };
    await toThinking({
      'health.get': health('unavailable', 'unavailable'),
      'ai.setup.status': { ...LOCAL_AI, ollama: missing },
    });
    const link = await screen.findByRole('link', { name: 'ollama.com/download' });
    expect(link.getAttribute('href')).toBe('https://ollama.com/download');
    expect(screen.queryByText(/or the installer from/)).toBeNull();
    expect(screen.getByText(/winget install/)).toBeTruthy();
  });
});
