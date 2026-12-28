/**
 * A number that may also be `null`: the retention of conversation text, where 0 keeps nothing and
 * `null` keeps everything ("forever"). Neither may be reachable by accident, so `null` is a
 * checkbox of its own beside the input, and it is sent as `null`, never as an empty string or 0.
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { translator } from '../i18n';
import type { IpcClient } from '../ipc';
import type { EditableConfig } from '../model';
import { ConfigForm } from '../pages/settings/ConfigForm';

const t = translator('de');
const PATH = 'privacy.retention.raw_transcripts_days';

function config(value: number | null): EditableConfig {
  return {
    values: { [PATH]: value },
    schema: [
      {
        path: PATH,
        type: 'int',
        options: [],
        ordered: false,
        nullable: true,
        min: 0,
        max: null,
        restartRequired: true,
        group: 'privacy',
      },
    ],
    userConfigPath: '',
  };
}

function fakeClient() {
  const sent: Record<string, unknown>[] = [];
  const client = {
    request: (name: string, payload: Record<string, unknown> = {}) => {
      if (name === 'config.set') sent.push(payload);
      return Promise.resolve({ ok: true, applied: [], restart_required: [PATH], errors: {} });
    },
  } as unknown as IpcClient;
  return { client, sent };
}

describe('a setting that may be null', () => {
  it('offers "forever" beside the number and sends it as null', async () => {
    const { client, sent } = fakeClient();
    render(<ConfigForm t={t} client={client} config={config(0)} onApplied={() => {}} paths={[PATH]} />);
    const days = screen.getByLabelText(t('setting_privacy_retention_raw_transcripts_days'));
    const forever = screen.getByRole('checkbox', { name: 'Für immer' });
    expect((days as HTMLInputElement).value).toBe('0');
    expect((forever as HTMLInputElement).checked).toBe(false);

    fireEvent.click(forever);
    expect((days as HTMLInputElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: t('settings_save') }));

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toEqual({ values: { [PATH]: null } });
  });

  it('shows "forever" as chosen, and leaving it brings the number back', () => {
    const { client } = fakeClient();
    render(
      <ConfigForm t={t} client={client} config={config(null)} onApplied={() => {}} paths={[PATH]} />,
    );
    const days = screen.getByLabelText(t('setting_privacy_retention_raw_transcripts_days'));
    const forever = screen.getByRole('checkbox', { name: 'Für immer' });
    expect((forever as HTMLInputElement).checked).toBe(true);
    expect((days as HTMLInputElement).value).toBe('');
    fireEvent.click(forever);
    expect((days as HTMLInputElement).disabled).toBe(false);
  });
});
