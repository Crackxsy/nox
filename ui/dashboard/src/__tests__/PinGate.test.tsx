/**
 * The PIN dialog for `config.set` and `mcp.servers.add/approve/enable`:
 *  - the request goes out without a PIN first; only the core's PIN refusal opens the dialog;
 *  - a wrong PIN and a lockout are said in words, the field is emptied;
 *  - "set a PIN first" points at `nox pin set` and asks for nothing;
 *  - cancelling is not an error; the PIN is neither stored nor logged.
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { pluginBlockedProfile, translator } from '../i18n';
import { type IpcClient, IpcError } from '../ipc';
import { McpAddForm } from '../pages/capabilities/McpAddForm';
import { McpSection } from '../pages/capabilities/McpSection';
import { ConfigForm } from '../pages/settings/ConfigForm';
import { StreamTech } from '../pages/Stream';
import { INITIAL_STATE, parseEditableConfig } from '../model';

const t = translator('de');
const PATH = 'security.pin_required_for_security_changes';

type Handler = (payload: Record<string, unknown>) => unknown;

function fakeClient(handlers: Record<string, Handler>) {
  const sent: [string, Record<string, unknown>][] = [];
  const client = {
    request: async (name: string, payload: Record<string, unknown> = {}) => {
      sent.push([name, payload]);
      const h = handlers[name];
      if (!h) throw new IpcError('not_found', `unknown request ${name}`, false);
      return h(payload);
    },
  } as unknown as IpcClient;
  return { client, sent, of: (name: string) => sent.filter(([n]) => n === name).map(([, p]) => p) };
}

const denied = (message: string, details: Record<string, unknown> = {}) =>
  new IpcError('permission.denied', message, false, details);

/** Behaves like the core's gate: required without a PIN, `failure` for anything but `123456`. */
function gated(action: string, result: unknown, failure = 'wrong PIN'): Handler {
  return (p) => {
    if (!p.pin) throw denied(`${action} requires the security PIN`);
    if (p.pin !== '123456') throw denied(`${action} denied: ${failure}`);
    return result;
  };
}

const config = parseEditableConfig({
  values: { [PATH]: true },
  schema: [{ path: PATH, type: 'bool', group: 'security', restart_required: false }],
})!;

const OK = { ok: true, applied: [PATH], restart_required: [], errors: {} };

function renderSettings(handler: Handler) {
  const fake = fakeClient({ 'config.set': handler });
  const onApplied = vi.fn();
  render(<ConfigForm t={t} client={fake.client} config={config} onApplied={onApplied} paths={[PATH]} />);
  fireEvent.click(screen.getByRole('checkbox'));
  fireEvent.click(screen.getByRole('button', { name: t('settings_save') }));
  return { ...fake, onApplied };
}

const enterPin = (pin: string) => {
  const dialog = screen.getByRole('dialog');
  fireEvent.change(within(dialog).getByLabelText(t('pin_label')), { target: { value: pin } });
  fireEvent.click(within(dialog).getByRole('button', { name: t('pingate_submit') }));
};

afterEach(() => vi.restoreAllMocks());

describe('PIN dialog on a settings change', () => {
  it('asks after the refusal and resends the same change with the PIN', async () => {
    const stored = vi.spyOn(Storage.prototype, 'setItem');
    const logs = (['log', 'info', 'warn', 'error', 'debug'] as const).map((k) => vi.spyOn(console, k));
    const { of, onApplied } = renderSettings(gated('config.set', OK));

    const dialog = await screen.findByRole('dialog', { name: t('pingate_title') });
    const field = within(dialog).getByLabelText(t('pin_label')) as HTMLInputElement;
    expect(field.type).toBe('password');
    expect(field.getAttribute('autocomplete')).toBe('off');
    expect(document.activeElement).toBe(field);
    expect(of('config.set')).toEqual([{ values: { [PATH]: false } }]);

    enterPin('123456');
    await waitFor(() => expect(onApplied).toHaveBeenCalledWith({ [PATH]: false }));
    expect(of('config.set')[1]).toEqual({ values: { [PATH]: false }, pin: '123456' });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(JSON.stringify(stored.mock.calls)).not.toContain('123456');
    for (const log of logs) expect(JSON.stringify(log.mock.calls)).not.toContain('123456');
  });

  it('says that the PIN was wrong, empties the field and lets the user try again', async () => {
    const { onApplied } = renderSettings(gated('config.set', OK));
    await screen.findByRole('dialog');
    enterPin('000000');
    expect((await screen.findByRole('alert')).textContent).toBe(t('pingate_wrong'));
    expect((screen.getByLabelText(t('pin_label')) as HTMLInputElement).value).toBe('');
    enterPin('123456');
    await waitFor(() => expect(onApplied).toHaveBeenCalled());
  });

  it.each(['locked out', 'too many failed attempts'])('explains the lockout (%s)', async (reason) => {
    renderSettings(gated('config.set', OK, reason));
    await screen.findByRole('dialog');
    enterPin('000000');
    expect((await screen.findByRole('alert')).textContent).toBe(t('pingate_locked'));
    expect(screen.getByRole('button', { name: t('pingate_submit') })).toHaveProperty('disabled', true);
    expect(screen.getByLabelText(t('pin_label'))).toHaveProperty('disabled', true);
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole('button', { name: t('secret_cancel') })),
    );
  });

  it('cannot be closed while the core is checking', async () => {
    let release: (value: unknown) => void = () => undefined;
    const { onApplied } = renderSettings((p) => {
      if (!p.pin) throw denied('config.set requires the security PIN');
      return new Promise((resolve) => (release = resolve));
    });
    const dialog = await screen.findByRole('dialog');
    enterPin('123456');
    const cancel = within(dialog).getByRole('button', { name: t('secret_cancel') });
    expect(cancel).toHaveProperty('disabled', true);
    expect(document.activeElement).toBe(within(dialog).getByLabelText(t('pin_label')));
    fireEvent.click(cancel);
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
    fireEvent(dialog, new Event('cancel', { cancelable: true }));
    fireEvent.click(dialog); // the backdrop
    expect(screen.getByRole('dialog')).toBe(dialog);
    release(OK);
    await waitFor(() => expect(onApplied).toHaveBeenCalled());
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('cancel closes without an error and keeps the draft', async () => {
    const { onApplied } = renderSettings(gated('config.set', OK));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByRole('button', { name: t('secret_cancel') }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() =>
      expect(screen.getByRole('button', { name: t('settings_save') })).toHaveProperty('disabled', false),
    );
    expect(screen.queryByRole('alert')).toBeNull();
    expect(onApplied).not.toHaveBeenCalled();
  });

  it('points at `nox pin set` when a PIN has to exist first', async () => {
    renderSettings(() => {
      throw denied('set a security PIN first (nox pin set), then switch on: ipc.lan.enabled');
    });
    expect((await screen.findByRole('alert')).textContent).toContain(t('pingate_set_first'));
    expect(t('pingate_set_first')).toContain('nox pin set');
    expect(translator('en')('pingate_set_first')).toContain('nox pin set');
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('leaves a refusal with its own reason alone', async () => {
    renderSettings(() => {
      throw denied('the PIN is needed while a PC is controlled', { reason: 'node_session' });
    });
    await screen.findByRole('alert');
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

const SERVER = {
  id: 'files',
  name: 'Dateien',
  transport: 'stdio',
  command: ['npx', '-y', '@mcp/files@1.2.3'],
  url: '',
  version: '1.2.3',
  enabled: false,
  network: false,
  state: 'needs_approval',
  reason: '',
  sandboxed: true,
  secrets: [],
  tools: [],
};

describe('PIN dialog on MCP servers', () => {
  it.each([
    ['approve', 'needs_approval', 'caps_mcp_approve', { id: 'files' }],
    ['enable', 'disabled', 'caps_mcp_enable', { id: 'files', enabled: true }],
  ] as const)('%s resends with the PIN', async (verb, state, label, payload) => {
    const name = `mcp.servers.${verb}`;
    const { client, of } = fakeClient({
      'mcp.servers.list': () => ({ sandboxed: true, servers: [{ ...SERVER, state }] }),
      [name]: gated(name, { ok: true, reason: '' }),
    });
    render(<McpSection t={t} client={client} revision={0} pinConfigured />);
    fireEvent.click(await screen.findByRole('button', { name: new RegExp(t(label)) }));
    await screen.findByRole('dialog', { name: t('pingate_title') });
    enterPin('123456');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(of(name)).toEqual([payload, { ...payload, pin: '123456' }]);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('add resends with the PIN and keeps it out of the form', async () => {
    const { client, of } = fakeClient({
      'mcp.servers.add': gated('mcp.servers.add', { ok: true, reason: '' }),
    });
    const onAdded = vi.fn();
    render(
      <McpAddForm t={t} client={client} takenIds={[]} pinConfigured onAdded={onAdded} onCancel={() => undefined} />,
    );
    fireEvent.change(screen.getByLabelText(t('caps_add_id')), { target: { value: 'files' } });
    fireEvent.click(screen.getByRole('radio', { name: t('caps_add_kind_address') }));
    fireEvent.change(screen.getByLabelText(t('caps_add_url')), { target: { value: 'https://example.org/mcp' } });
    fireEvent.click(screen.getByRole('button', { name: t('caps_add_submit') }));
    const dialog = await screen.findByRole('dialog');
    // A form inside a form is dropped by the browser.
    expect(dialog.closest('form')).toBeNull();
    enterPin('123456');
    await waitFor(() => expect(onAdded).toHaveBeenCalledWith('files'));
    expect(of('mcp.servers.add')[1]!.pin).toBe('123456');
  });
});

const BLOCKED = "profile 'work' does not allow the stream plugins";

function renderStreamTech(handler: Handler) {
  const fake = fakeClient({ 'mode.set': handler });
  const state = {
    ...INITIAL_STATE,
    stream: { ...INITIAL_STATE.stream, pluginReason: BLOCKED },
  };
  render(
    <StreamTech
      t={t}
      lang="de"
      state={state}
      client={fake.client}
      device={false}
      onState={() => {}}
      onOpenStreamSettings={() => {}}
    />,
  );
  const button = screen.getByRole('button', { name: t('ux_stream_to_mode') }) as HTMLButtonElement;
  fireEvent.click(button);
  return { ...fake, button };
}

describe('PIN dialog on the stream page mode switch', () => {
  it('asks after the refusal and resends the mode with the PIN', async () => {
    expect(pluginBlockedProfile(BLOCKED)).toBe('work');
    const { of } = renderStreamTech(gated('mode.set', { ok: true, mode: 'stream', profile: 'stream' }));

    await screen.findByRole('dialog', { name: t('pingate_title') });
    enterPin('123456');

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(of('mode.set')).toEqual([{ mode: 'stream' }, { mode: 'stream', pin: '123456' }]);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('says nothing went wrong when the dialog is cancelled', async () => {
    const { of, button } = renderStreamTech(gated('mode.set', { ok: true }));

    const dialog = await screen.findByRole('dialog', { name: t('pingate_title') });
    fireEvent.click(within(dialog).getByRole('button', { name: t('secret_cancel') }));

    await waitFor(() => expect(button.disabled).toBe(false));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(of('mode.set')).toEqual([{ mode: 'stream' }]);
  });

  it('points at `nox pin set` when no PIN exists yet', async () => {
    renderStreamTech(() => {
      throw denied('mode.set: set a security PIN first');
    });

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('nox pin set');
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('words any other refusal in this UI', async () => {
    renderStreamTech(() => {
      throw new IpcError('unavailable', 'the profile could not be switched', false);
    });

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('the profile could not be switched');
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
