/**
 * Setting, changing and removing the security PIN from the dashboard (`security.pin.set`), and
 * what to do when it is forgotten. The PIN is neither stored nor logged.
 */

import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { translator, withPinCopy } from '../i18n';
import { type IpcClient, IpcError } from '../ipc';
import PinManage from '../pages/settings/PinManage';

const t = translator('de');

function fake(configured: boolean, set: (p: Record<string, unknown>) => unknown = () => ({ ok: true })) {
  const sent: Record<string, unknown>[] = [];
  const client = {
    request: async (name: string, payload: Record<string, unknown> = {}) => {
      if (name === 'security.pin.status') return { configured };
      if (name !== 'security.pin.set') throw new IpcError('not_found', name, false);
      sent.push(payload);
      const result = set(payload);
      configured = payload.new_pin !== '';
      return result;
    },
  } as unknown as IpcClient;
  return { client, sent };
}

async function show(client: IpcClient, onChanged = vi.fn()) {
  await withPinCopy(async () => undefined);
  await act(async () => {
    render(<PinManage t={t} client={client} onChanged={onChanged} />);
  });
  return onChanged;
}

const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const press = (name: string) => act(async () => screen.getByRole('button', { name }).click());

afterEach(() => vi.restoreAllMocks());

describe('the security PIN in the dashboard', () => {
  it('sets a first PIN, typed twice, and keeps it nowhere', async () => {
    const stored = vi.spyOn(Storage.prototype, 'setItem');
    const { client, sent } = fake(false);
    const changed = await show(client);
    type(t('pinmanage_new'), '471147');
    type(t('pinmanage_again'), '471148');
    await press(t('pinmanage_set'));
    expect(screen.getByRole('alert').textContent).toBe(t('pinmanage_differ'));
    expect(sent).toEqual([]);

    type(t('pinmanage_new'), '471147');
    type(t('pinmanage_again'), '471147');
    await press(t('pinmanage_set'));
    expect(sent).toEqual([{ current_pin: '', new_pin: '471147' }]);
    expect(screen.getByRole('status').textContent).toBe(t('pinmanage_saved'));
    expect(changed).toHaveBeenCalled();
    expect(stored).not.toHaveBeenCalled();
  });

  it('refuses a short PIN before asking the core', async () => {
    const { client, sent } = fake(false);
    await show(client);
    type(t('pinmanage_new'), '123');
    type(t('pinmanage_again'), '123');
    await press(t('pinmanage_set'));
    expect(screen.getByRole('alert').textContent).toBe(t('pinmanage_short'));
    expect(sent).toEqual([]);
  });

  it('changes a PIN with the old one and says when that is wrong', async () => {
    let wrong = true;
    const { client, sent } = fake(true, () => {
      if (wrong) throw new IpcError('permission.denied', 'no', false, { reason: 'wrong_pin' });
      return { ok: true };
    });
    await show(client);
    const fill = () => {
      type(t('pinmanage_current'), 'old-111');
      type(t('pinmanage_new'), 'new-222');
      type(t('pinmanage_again'), 'new-222');
    };
    fill();
    await press(t('pinmanage_change'));
    expect(screen.getByRole('alert').textContent).toBe(t('pingate_wrong'));
    wrong = false;
    fill();
    await press(t('pinmanage_change'));
    expect(sent.at(-1)).toEqual({ current_pin: 'old-111', new_pin: 'new-222' });
  });

  it('removes a PIN only after saying what gets switched off', async () => {
    const { client, sent } = fake(true);
    await show(client);
    expect(screen.getByText(t('pinmanage_remove_hint'))).toBeTruthy();
    type(t('pinmanage_current'), 'old-111');
    await press(t('pinmanage_remove'));
    expect(sent).toEqual([{ current_pin: 'old-111', new_pin: '' }]);
    expect(screen.getByRole('status').textContent).toBe(t('pinmanage_removed'));
  });

  it('says what to do when the PIN is forgotten, without a command line', async () => {
    const { client } = fake(true);
    await show(client);
    expect(screen.getByText(t('pinmanage_forgot'))).toBeTruthy();
    expect(screen.getByText(t('pinmanage_forgot_body')).textContent).toContain('Nox – PIN zurücksetzen');
  });
});
