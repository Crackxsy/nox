/**
 * Deleting backups and history: only with a PIN, only after a second click that says what goes,
 * and a refusal is worded for a person. The PIN is sent once and cleared.
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeAll, describe, expect, it } from 'vitest';

import { loadPin, translator } from '../i18n';
import { type IpcClient, IpcError } from '../ipc';
import { DataTile } from '../pages/settings/DataTile';

const t = translator('de');

beforeAll(async () => {
  await loadPin('de');
});

function fakeClient(options: { backups?: number; held?: boolean; fail?: IpcError } = {}) {
  const sent: [string, Record<string, unknown>][] = [];
  const client = {
    request: async (name: string, payload: Record<string, unknown> = {}) => {
      sent.push([name, payload]);
      if (name === 'data.status') {
        return {
          backups: options.backups ?? 2,
          newest: '2030-03-01T12:00:00+00:00',
          automatic: true,
          held: options.held ?? false,
          pin_set: true,
        };
      }
      if (options.fail) throw options.fail;
      return { ok: true, files: 2, entries: 3 };
    },
  } as unknown as IpcClient;
  const deletions = () => sent.filter(([name]) => name !== 'data.status');
  return { client, sent, deletions };
}

const button = (name: string) => screen.getByRole('button', { name });
const pinField = () => screen.getByLabelText(t('data_pin')) as HTMLInputElement;
const typePin = (value: string) => fireEvent.change(pinField(), { target: { value } });

describe('DataTile', () => {
  it('deletes the backups only after the PIN and a second click', async () => {
    const { client, deletions } = fakeClient();
    render(<DataTile t={t} lang="de" client={client} pinConfigured />);
    await screen.findByText(/2 Sicherungen/);
    expect((button(t('data_delete_backups')) as HTMLButtonElement).disabled).toBe(true);

    typePin('4711-test');
    fireEvent.click(button(t('data_delete_backups')));
    expect(deletions()).toEqual([]);
    screen.getByText(t('data_confirm_backups'));
    fireEvent.click(button(t('data_confirm')));

    await screen.findByText(t('data_done_backups'));
    expect(deletions()).toEqual([['data.backups.delete', { pin: '4711-test' }]]);
    expect(pinField().value).toBe('');
  });

  it('keeps the backups with the history unless asked to delete them too', async () => {
    const { client, deletions } = fakeClient();
    render(<DataTile t={t} lang="de" client={client} pinConfigured />);
    await screen.findByText(/2 Sicherungen/);

    typePin('4711-test');
    fireEvent.click(button(t('data_delete_history')));
    fireEvent.click(button(t('data_confirm')));
    await screen.findByText(t('data_done_history'));

    fireEvent.click(screen.getByLabelText(t('data_with_backups')));
    typePin('4711-test');
    fireEvent.click(button(t('data_delete_history')));
    fireEvent.click(button(t('data_confirm')));
    await waitFor(() => expect(deletions()).toHaveLength(2));

    expect(deletions()).toEqual([
      ['data.history.delete', { pin: '4711-test', backups: false }],
      ['data.history.delete', { pin: '4711-test', backups: true }],
    ]);
  });

  it('can be left without deleting anything', async () => {
    const { client, deletions } = fakeClient();
    render(<DataTile t={t} lang="de" client={client} pinConfigured />);
    await screen.findByText(/2 Sicherungen/);
    typePin('4711-test');
    fireEvent.click(button(t('data_delete_history')));
    fireEvent.click(button(t('data_cancel')));
    expect(deletions()).toEqual([]);
    expect(screen.queryByRole('button', { name: t('data_confirm') })).toBeNull();
  });

  it('words a wrong PIN and says that nothing went', async () => {
    const fail = new IpcError('permission', 'the current PIN is not right', false, {
      reason: 'wrong_pin',
    });
    const { client } = fakeClient({ fail });
    render(<DataTile t={t} lang="de" client={client} pinConfigured />);
    await screen.findByText(/2 Sicherungen/);
    typePin('0000');
    fireEvent.click(button(t('data_delete_backups')));
    fireEvent.click(button(t('data_confirm')));
    await screen.findByText(t('data_err_wrong_pin'));
    expect(screen.queryByText(t('data_done_backups'))).toBeNull();
  });

  it('asks for a PIN to be set up first', async () => {
    const client = {
      request: async () => ({
        backups: 0,
        newest: null,
        automatic: true,
        held: false,
        pin_set: false,
      }),
    } as unknown as IpcClient;
    render(<DataTile t={t} lang="de" client={client} pinConfigured={false} />);
    await screen.findByText(t('data_backups_none'));
    screen.getByText(t('data_need_pin'));
    expect(screen.queryByLabelText(t('data_pin'))).toBeNull();
    expect((button(t('data_delete_history')) as HTMLButtonElement).disabled).toBe(true);
  });

  it('leaves held backups alone', async () => {
    const { client } = fakeClient({ held: true });
    render(<DataTile t={t} lang="de" client={client} pinConfigured />);
    await screen.findByText(t('data_held'));
    typePin('4711-test');
    expect((button(t('data_delete_backups')) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByLabelText(t('data_with_backups')) as HTMLInputElement).disabled).toBe(true);
    expect((button(t('data_delete_history')) as HTMLButtonElement).disabled).toBe(false);
  });
});
