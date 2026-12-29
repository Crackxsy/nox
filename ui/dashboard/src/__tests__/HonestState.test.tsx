/**
 * The dashboard says what is so: a refused request is not a success, typed settings are not thrown
 * away without a question, "set up" is only claimed for what the core reports as working, and the
 * transcript is not emptied by one stray click.
 */

import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { Today } from '../areas/Today';
import { translator } from '../i18n';
import type { IpcClient } from '../ipc';
import { type ChatMessage, type DashboardState, INITIAL_STATE } from '../model';
import { ChatPage } from '../pages/Chat';
import type { HomeController } from '../pages/Home';
import { ConfigForm } from '../pages/settings/ConfigForm';
import { ProfileTile } from '../pages/settings/ProfileTile';
import type { AppData } from '../shell/useAppData';
import { useRoute } from '../shell/useRoute';

const t = translator('de');

afterEach(() => {
  vi.restoreAllMocks();
  window.history.replaceState(null, '', '#/today');
});

function fake(answers: Record<string, unknown>) {
  return {
    request: (name: string) => Promise.resolve(answers[name] ?? {}),
  } as unknown as IpcClient;
}

const FACT = { id: 7, type: 'user', text: 'Mag Tee.', createdAt: '', learned: true, unconfirmed: true };

const home: HomeController = {
  blocked: null,
  loading: false,
  pending: {},
  failed: {},
  refresh: () => undefined,
  toggle: vi.fn(),
  activate: vi.fn(),
};

async function renderToday(client: IpcClient, state: DashboardState, data: Partial<AppData> = {}) {
  await act(async () => {
    render(
      <Today
        t={t}
        lang="de"
        state={state}
        onState={() => undefined}
        client={client}
        device={false}
        prompts={[]}
        promptProps={{ pinSet: null, onAnswered: () => undefined }}
        home={home}
        data={{
          unconfirmed: [],
          fresh: [],
          skillsReady: 0,
          presets: [],
          userName: 'Mila',
          configLoaded: true,
          reload: () => undefined,
          dropFact: () => undefined,
          ...data,
        }}
        navigate={() => undefined}
        onAsk={() => undefined}
      />,
    );
  });
}

describe('a refusal by the core', () => {
  const list = { items: [{ id: 7, text: 'Mag Tee.', created_at: '', unconfirmed: true }] };

  it.each([
    ['memory.profile.forget', 'profile_forget', 'profile_forget_refused'],
    ['memory.profile.confirm', 'profile_confirm', 'profile_confirm_refused'],
  ] as const)('%s on the settings page keeps the fact and says so', async (name, button, message) => {
    render(<ProfileTile t={t} lang="de" client={fake({ 'memory.profile.list': list, [name]: { ok: false } })} />);
    const press = await screen.findByRole('button', { name: `${t(button)}: Mag Tee.` });
    await act(async () => fireEvent.click(press));
    expect(screen.getByRole('alert').textContent).toBe(t(message));
    expect(screen.getByText(t('profile_unconfirmed'))).toBeTruthy();
  });

  it.each([
    ['memory.profile.forget', 'ux_fact_forget', 'profile_forget_refused'],
    ['memory.profile.confirm', 'ux_fact_keep', 'profile_confirm_refused'],
  ] as const)('%s on Heute keeps the fact and says so', async (name, button, message) => {
    const dropFact = vi.fn();
    await renderToday(fake({ [name]: { ok: false } }), INITIAL_STATE, { unconfirmed: [FACT], dropFact });
    await act(async () => fireEvent.click(screen.getByRole('button', { name: t(button) })));
    expect(screen.getByRole('alert').textContent).toBe(t(message));
    expect(dropFact).not.toHaveBeenCalled();
  });
});

describe('unsaved settings', () => {
  const config = {
    userConfigPath: '',
    values: { 'identity.name': 'Nox' },
    schema: [
      {
        path: 'identity.name',
        type: 'string' as const,
        group: 'identity',
        options: [],
        ordered: false,
        nullable: false,
        min: null,
        max: null,
        restartRequired: false,
      },
    ],
  };

  function start() {
    window.history.replaceState(null, '', '#/settings/nox');
    const route = renderHook(() => useRoute());
    const form = render(<ConfigForm t={t} client={fake({})} config={config} onApplied={() => undefined} />);
    const type = () => fireEvent.change(screen.getByDisplayValue('Nox'), { target: { value: 'Mila' } });
    return { route, form, type };
  }

  it('keeps the page when leaving is declined, and goes when it is accepted', () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const { route, type } = start();
    type();
    act(() => void route.result.current[1]({ area: 'today' }));
    expect(confirm).toHaveBeenCalledWith(t('settings_leave_confirm'));
    expect(route.result.current[0]).toEqual({ area: 'settings', page: 'nox' });
    expect(window.location.hash).toBe('#/settings/nox');
    confirm.mockReturnValue(true);
    act(() => void route.result.current[1]({ area: 'today' }));
    expect(route.result.current[0]).toEqual({ area: 'today' });
  });

  it('asks on the back gesture and puts the address back', () => {
    vi.spyOn(window, 'confirm').mockReturnValue(false);
    const { route, type } = start();
    type();
    act(() => {
      window.history.replaceState(null, '', '#/settings');
      window.dispatchEvent(new HashChangeEvent('hashchange'));
    });
    expect(route.result.current[0]).toEqual({ area: 'settings', page: 'nox' });
    expect(window.location.hash).toBe('#/settings/nox');
  });

  it('warns before a reload only while something is unsaved', () => {
    const { form, type } = start();
    const unload = () => {
      const event = new Event('beforeunload', { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    };
    expect(unload()).toBe(false);
    type();
    expect(unload()).toBe(true);
    form.unmount();
    expect(unload()).toBe(false);
  });
});

describe('"Nox is set up"', () => {
  const day = { 'day.today': { configured: false, events: [], reminders: [], later: [], calendars: [] } };
  const health = (voice: string, ai: string): DashboardState => ({
    ...INITIAL_STATE,
    health: {
      generatedAt: null,
      components: [
        { component: 'voice', status: voice, reason: '' },
        { component: 'ai.ollama', status: ai, reason: '' },
        { component: 'ai.rules', status: 'available', reason: '' },
      ],
    } as DashboardState['health'],
  });

  it('is claimed when the core reports thinking and voice as working', async () => {
    await renderToday(fake(day), health('available', 'available'));
    expect(screen.getByText(t('ux_today_empty_title'))).toBeTruthy();
  });

  it('is not claimed without a language model or a working voice, which are listed instead', async () => {
    await renderToday(fake(day), health('limited', 'limited'));
    expect(screen.queryByText(t('ux_today_empty_title'))).toBeNull();
    expect(screen.getByText(t('ux_open_think'))).toBeTruthy();
    expect(screen.getByText(t('ux_open_voice'))).toBeTruthy();
  });

  it('is not claimed before the core has reported its health', async () => {
    await renderToday(fake(day), INITIAL_STATE);
    expect(screen.queryByText(t('ux_today_empty_title'))).toBeNull();
    expect(screen.getByText(t('ux_today_quiet_title'))).toBeTruthy();
  });
});

describe('emptying the transcript', () => {
  it('asks first and keeps everything when declined', async () => {
    const message: ChatMessage = {
      id: 'u-1',
      role: 'user',
      text: 'Hallo',
      streaming: false,
      provider: null,
      degraded: false,
      error: null,
      tools: [],
    };
    const onMessages = vi.fn();
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    render(
      <ChatPage t={t} lang="de" client={null} providers={null} messages={[message]} onMessages={onMessages} draft="" onDraft={() => undefined} />,
    );
    const clear = screen.getByRole('button', { name: t('chat_clear') });
    fireEvent.click(clear);
    expect(confirm).toHaveBeenCalledWith(t('chat_clear_confirm'));
    expect(onMessages).not.toHaveBeenCalled();
    confirm.mockReturnValue(true);
    fireEvent.click(clear);
    await waitFor(() => expect(onMessages).toHaveBeenCalledTimes(1));
  });
});
