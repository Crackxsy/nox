/**
 * The Presets tab: what it shows, and the two things it must never do.
 *
 * Never: report a run as successful when a step failed, and swallow a rejection from the core
 * when a preset is saved. Both are the same mistake in different clothes - a screen that looks
 * like it worked is worse than one that plainly did not, because the user only finds out when
 * the phrase does nothing.
 */

import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

import { translator } from '../i18n';
import { type IpcClient, IpcError } from '../ipc';
import { PresetsPage } from '../pages/Presets';

const t = translator('de');

const LISTING = {
  enabled: true,
  presets: [
    {
      id: 'gaming',
      name: 'Gaming',
      enabled: true,
      triggers: {
        phrases: ['gaming mode'],
        at: '',
        days: [],
        on_process_start: 'RocketLeague.exe',
        on_process_end: '',
      },
      steps: [
        { kind: 'light', entity_ids: ['light.desk'], brightness_pct: 30 },
        { kind: 'run', action: 'dpi_low' },
      ],
    },
  ],
  actions: [
    {
      id: 'dpi_low',
      name: 'DPI 800',
      command: ['C:/Tools/ahk.exe', 'dpi.ahk'],
      working_dir: '',
      timeout_s: 20,
      report_failure: true,
    },
  ],
};

type Sent = { name: string; payload: unknown };

function fakeClient(overrides: Record<string, unknown> = {}): { client: IpcClient; sent: Sent[] } {
  const sent: Sent[] = [];
  const client = {
    request: (name: string, payload: Record<string, unknown>) => {
      sent.push({ name, payload });
      if (name in overrides) return Promise.resolve(overrides[name]);
      if (name === 'presets.list') return Promise.resolve(LISTING);
      return Promise.resolve({ ok: true });
    },
  } as unknown as IpcClient;
  return { client, sent };
}

async function renderPage(client: IpcClient | null) {
  await act(async () => {
    render(<PresetsPage t={t} client={client} />);
  });
}

describe('Presets page', () => {
  it('lists a preset with its phrase and its steps', async () => {
    const { client } = fakeClient();

    await renderPage(client);

    expect(await screen.findByText('Gaming')).toBeTruthy();
    expect(screen.getByText(/gaming mode/)).toBeTruthy();
    expect(screen.getByText('Licht · Programm starten')).toBeTruthy();
  });

  it('says when the flows could not be loaded, and loads them again on request', async () => {
    let fail = true;
    const client = {
      request: (name: string) =>
        name === 'presets.list'
          ? fail
            ? Promise.reject(new Error('unknown request presets.list'))
            : Promise.resolve(LISTING)
          : Promise.resolve({ ok: true }),
    } as unknown as IpcClient;

    await renderPage(client);

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain(t('presets_load_failed'));
    fail = false;
    await act(async () => screen.getByRole('button', { name: t('ux_reload') }).click());
    expect(await screen.findByText('Gaming')).toBeTruthy();
    expect(screen.queryByText(t('presets_load_failed'), { exact: false })).toBeNull();
  });

  it('says so when nothing is configured yet', async () => {
    const { client } = fakeClient({ 'presets.list': { enabled: true, presets: [], actions: [] } });

    await renderPage(client);

    expect(await screen.findByText(t('presets_none'))).toBeTruthy();
  });

  it('names the step that failed instead of claiming the run worked', async () => {
    const { client } = fakeClient({
      'presets.activate': {
        preset_id: 'gaming',
        name: 'Gaming',
        trigger: 'manual',
        ok: false,
        duration_ms: 12,
        steps: [
          { index: 1, kind: 'light', ok: false, error: 'die Lampe antwortet nicht', duration_ms: 5 },
          { index: 2, kind: 'run', ok: true, error: '', duration_ms: 7 },
        ],
      },
    });
    await renderPage(client);

    await userEvent.click(await screen.findByRole('button', { name: t('presets_run') }));

    await waitFor(() => {
      expect(screen.getByText(t('presets_run_partial'))).toBeTruthy();
    });
    expect(screen.getByText(/die Lampe antwortet nicht/)).toBeTruthy();
  });

  it('reports a program that could not be started', async () => {
    const { client } = fakeClient({
      'presets.test_action': {
        ok: false,
        exit_code: null,
        error: "the program for 'DPI 800' was not found",
        duration_ms: 3,
        timed_out: false,
      },
    });
    await renderPage(client);

    await userEvent.click(await screen.findByRole('button', { name: t('presets_action_test') }));

    await waitFor(() => {
      expect(screen.getByText(t('presets_action_failed'))).toBeTruthy();
    });
    expect(screen.getByText(/was not found/)).toBeTruthy();
  });

  it('saves through config.set so the core validates the whole section', async () => {
    const { client, sent } = fakeClient({ 'config.set': { ok: true, errors: {} } });
    await renderPage(client);

    const [editPreset] = await screen.findAllByRole('button', { name: t('presets_edit') });
    await userEvent.click(editPreset!);
    await userEvent.click(screen.getByRole('button', { name: t('presets_save') }));

    await waitFor(() => {
      expect(sent.some((entry) => entry.name === 'config.set')).toBe(true);
    });
    const write = sent.find((entry) => entry.name === 'config.set');
    // The key is the literal dotted path, not a nested object, so it is looked up as one.
    const values = (write?.payload as { values: Record<string, unknown> }).values;
    expect(Object.keys(values)).toContain('presets.items');
  });

  it('keeps tool steps and the wait setting when something is saved', async () => {
    const [preset] = LISTING.presets;
    const tool = { kind: 'tool', tool: 'obs.scene.switch', arguments: { scene: 'Start' } };
    const [action] = LISTING.actions;
    const { client, sent } = fakeClient({
      'presets.list': {
        enabled: true,
        presets: [{ ...preset!, steps: [tool] }],
        actions: [{ ...action!, wait: false }],
      },
      'config.set': { ok: true, errors: {} },
    });
    await renderPage(client);

    const [editPreset, editAction] = await screen.findAllByRole('button', { name: t('presets_edit') });
    await userEvent.click(editPreset!);
    expect((screen.getByLabelText(t('presets_field_tool')) as HTMLInputElement).value).toBe(
      'obs.scene.switch',
    );
    await userEvent.click(screen.getByRole('button', { name: t('presets_save') }));
    await waitFor(() => expect(sent.some((entry) => entry.name === 'config.set')).toBe(true));
    await userEvent.click(editAction!);
    await userEvent.click(screen.getByRole('button', { name: t('presets_save') }));

    const writes = () =>
      sent
        .filter((entry) => entry.name === 'config.set')
        .map((entry) => (entry.payload as { values: Record<string, unknown[]> }).values);
    await waitFor(() => expect(writes()).toHaveLength(2));
    expect(writes()[0]!['presets.items']).toMatchObject([{ steps: [tool] }]);
    expect(writes()[1]!['presets.actions']).toMatchObject([{ wait: false }]);
  });

  it('asks for the PIN for every change and sends it along (also marking for satellites)', async () => {
    const { client, sent } = fakeClient({ 'config.set': { ok: true, errors: {} } });
    await renderPage(client);

    const [editPreset] = await screen.findAllByRole('button', { name: t('presets_edit') });
    await userEvent.click(editPreset!);
    await userEvent.click(screen.getByRole('checkbox', { name: t('presets_from_satellites') }));
    await userEvent.type(screen.getByLabelText(t('presets_pin')), '2468');
    await userEvent.click(screen.getByRole('button', { name: t('presets_save') }));

    await waitFor(() => {
      expect(sent.some((entry) => entry.name === 'config.set')).toBe(true);
    });
    const write = sent.find((entry) => entry.name === 'config.set')?.payload as {
      values: Record<string, { id: string; from_satellites?: boolean }[]>;
      pin?: string;
    };
    expect(write.pin).toBe('2468');
    expect(write.values['presets.items']?.find((p) => p.id === 'gaming')?.from_satellites).toBe(true);
  });

  it('shows the reason when the core refuses a preset', async () => {
    const { client } = fakeClient({
      'config.set': { ok: false, errors: { 'presets.items': "unknown action 'ghost'" } },
    });
    await renderPage(client);

    const [editPreset] = await screen.findAllByRole('button', { name: t('presets_edit') });
    await userEvent.click(editPreset!);
    await userEvent.click(screen.getByRole('button', { name: t('presets_save') }));

    await waitFor(() => {
      expect(screen.getByText(/unknown action 'ghost'/)).toBeTruthy();
    });
  });

  it.each(['refused', 'failed', 'cancelled'])('empties the PIN field when a save is %s', async (how) => {
    const { client } = fakeClient();
    const request = client.request.bind(client);
    client.request = ((name: string, payload: Record<string, unknown>) => {
      if (name !== 'config.set') return request(name, payload);
      if (how === 'refused') return Promise.resolve({ ok: false, errors: { 'presets.items': 'no' } });
      if (how === 'failed') return Promise.reject(new IpcError('timeout', 'no answer', false));
      return Promise.reject(new IpcError('permission.denied', 'config.set denied: wrong PIN', false));
    }) as IpcClient['request'];
    await renderPage(client);

    const [editPreset] = await screen.findAllByRole('button', { name: t('presets_edit') });
    await userEvent.click(editPreset!);
    const field = screen.getByLabelText(t('presets_pin')) as HTMLInputElement;
    await userEvent.type(field, '2468');
    await userEvent.click(screen.getByRole('button', { name: t('presets_save') }));
    if (how === 'cancelled') {
      const dialog = await screen.findByRole('dialog');
      await userEvent.click(within(dialog).getByRole('button', { name: t('secret_cancel') }));
    }

    await waitFor(() => expect(field.value).toBe(''));
  });
});
