/**
 * Where somebody new gets stuck: a page that is not signed in, settings without their
 * explanation, a skipped first start that cannot be opened again, and no way to look for a new
 * version.
 */

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { Auth } from '../auth';
import { DICT, type Key, translator } from '../i18n';
import type { DashboardIpcHandlers, IpcClient } from '../ipc';
import type { EditableConfig } from '../model';

const harness = vi.hoisted(() => ({
  handlers: null as DashboardIpcHandlers | null,
}));

vi.mock('../ipc', async (importOriginal) => {
  const real = await importOriginal<typeof import('../ipc')>();
  return {
    ...real,
    createDashboardClient: vi.fn(async (_auth: Auth, handlers: DashboardIpcHandlers) => {
      harness.handlers = handlers;
      return {
        request: (name: string) =>
          Promise.resolve(
            name === 'state.get'
              ? { system: { level: 'running' }, assistant: { mode: 'companion' } }
              : name === 'config.get'
                ? { values: { 'identity.user_display_name': 'Ada' }, schema: [] }
                : {},
          ),
        close: () => undefined,
      };
    }),
  };
});

const { App } = await import('../App');
const { ConfigForm } = await import('../pages/settings/ConfigForm');
const { AboutTile } = await import('../pages/settings/AboutTile');
const { default: SettingsArea } = await import('../areas/SettingsArea');
const { INITIAL_STATE } = await import('../model');

const t = translator('de');
const LOCAL: Auth = { kind: 'local', token: 'tok' };

beforeEach(() => {
  harness.handlers = null;
  window.localStorage.clear();
});

describe('a page that is not signed in', () => {
  it.each(['de', 'en'] as const)('says in everyday words how to open it (%s)', (lang) => {
    const text = DICT[lang].no_token;
    expect(text).not.toMatch(/token|shell|session|sitzung/i);
    expect(text).toContain(lang === 'de' ? 'Dashboard öffnen' : 'Open dashboard');
  });
});

describe('settings explain themselves', () => {
  const paths = [
    'voice.patience.learn',
    'voice.patience.adjust_ms',
    'voice.feedback.sounds',
    'voice.feedback.waiting_sign',
    'voice.feedback.silent_receipt',
    'pet.subtitles',
    'pet.subtitles_private',
    'memory.capture_enabled',
  ];

  it.each(paths)('shows the explanation written for %s', (path) => {
    const config: EditableConfig = {
      values: { [path]: false },
      schema: [{ path, type: 'bool', restartRequired: false, group: 'voice', options: [] }],
      userConfigPath: '',
    } as unknown as EditableConfig;
    render(<ConfigForm t={t} client={null} config={config} onApplied={() => undefined} />);

    const hint = t(`setting_${path.replace(/\./g, '_')}_hint` as Key);
    const shown = screen.getByText(hint);
    // Read out with the switch, not only printed beside it.
    expect(screen.getByRole('checkbox').getAttribute('aria-describedby')).toBe(shown.id);
  });
});

describe('the first start and new versions', () => {
  it('can be walked through again from Settings', async () => {
    window.localStorage.setItem('nox.firstRun', 'done');
    window.history.replaceState(null, '', '#/settings/system');
    await act(async () => {
      render(<App auth={LOCAL} lang="de" theme="system" />);
    });
    await act(async () => {
      harness.handlers!.onStatus('online');
    });
    expect(screen.queryByRole('dialog', { name: t('ux_first_name_title') })).toBeNull();

    const again = await screen.findByRole('button', { name: t('about_setup_again') });
    await act(async () => again.click());

    expect(await screen.findByRole('dialog', { name: t('ux_first_name_title') })).toBeTruthy();
  });

  it('links to the download page and says what to do, without asking the network itself', () => {
    const request = vi.fn(() => Promise.resolve({}));
    render(<AboutTile t={t} client={{ request } as unknown as IpcClient} version="0.6.0" />);

    const link = screen.getByRole('link', { name: t('about_update_link') });
    expect(link.getAttribute('href')).toBe('https://github.com/Crackxsy/nox/releases/latest');
    expect(link.getAttribute('rel')).toContain('noreferrer');
    const tile = link.closest('section')!;
    expect(within(tile).getByText(/0\.6\.0/)).toBeTruthy();
    expect(request).not.toHaveBeenCalled();
  });

  it('is not offered to a paired device, which may not set Nox up', async () => {
    const client = { request: () => Promise.resolve({}) } as unknown as IpcClient;
    render(
      <SettingsArea
        t={t}
        lang="de"
        state={INITIAL_STATE}
        client={client}
        device
        page="system"
        navigate={() => undefined}
        theme="system"
        onTheme={() => undefined}
        providersFailed={false}
        onRefreshProviders={() => undefined}
      />,
    );

    await screen.findByRole('link', { name: t('about_update_link') });
    expect(screen.queryByRole('button', { name: t('about_setup_again') })).toBeNull();
    expect(screen.queryByText(t('about_setup_hint'))).toBeNull();
  });

  it('can be opened only where the core is reachable', () => {
    render(<AboutTile t={t} client={null} />);
    expect(screen.getByRole('button', { name: t('about_setup_again') })).toHaveProperty('disabled', true);
    fireEvent.click(screen.getByRole('button', { name: t('about_setup_again') }));
  });
});
