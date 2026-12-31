/** Leaving a page with a draft in the personality or the preset editor asks first. */

import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { translator } from '../i18n';
import type { IpcClient } from '../ipc';
import { PresetsPage } from '../pages/Presets';
import { PersonalityTile } from '../pages/settings/PersonalityTile';
import { mayLeave } from '../shell/unsaved';

const t = translator('de');

const client = {
  request: (name: string) =>
    Promise.resolve(name === 'presets.list' ? { enabled: true, presets: [], actions: [] } : { ok: true }),
} as unknown as IpcClient;

afterEach(() => vi.restoreAllMocks());

function asked(): boolean {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  mayLeave();
  const called = confirm.mock.calls.length > 0;
  confirm.mockRestore();
  return called;
}

describe('a draft is not lost without a question', () => {
  it('asks while the personality text is changed, and no longer once saved', async () => {
    render(
      <PersonalityTile
        t={t}
        client={client}
        personality={{ text: 'Kurz.', path: '' }}
        failed={false}
        onSaved={() => undefined}
      />,
    );
    const box = screen.getByLabelText(t('personality_label'));
    expect(asked()).toBe(false);
    fireEvent.change(box, { target: { value: 'Kurz und trocken.' } });
    expect(asked()).toBe(true);
    await act(async () => fireEvent.click(screen.getByRole('button', { name: t('personality_save') })));
    expect(asked()).toBe(false);
  });

  it.each(['presets_add', 'presets_action_add'] as const)(
    'asks while a new entry is being typed (%s)',
    async (button) => {
      await act(async () => {
        render(<PresetsPage t={t} client={client} />);
      });
      fireEvent.click(screen.getByText(t(button), { selector: 'button' }));
      expect(asked()).toBe(false);
      const [name] = screen.getAllByRole('textbox').filter((el) => (el as HTMLInputElement).type === 'text');
      fireEvent.change(name!, { target: { value: 'Abend' } });
      expect(asked()).toBe(true);
    },
  );

  it('keeps the program draft when the preset beside it is saved', async () => {
    await act(async () => {
      render(<PresetsPage t={t} client={client} />);
    });
    fireEvent.click(screen.getByText(t('presets_action_add'), { selector: 'button' }));
    const typed = () => screen.queryAllByDisplayValue('Programm A').length;
    fireEvent.change(screen.getAllByRole('textbox')[0]!, { target: { value: 'Programm A' } });
    expect(typed()).toBe(1);
    fireEvent.click(screen.getByText(t('presets_add'), { selector: 'button' }));
    const names = screen.getAllByRole('textbox');
    fireEvent.change(names[0]!, { target: { value: 'Abend' } });
    const [save] = screen.getAllByRole('button', { name: t('presets_save') });
    await act(async () => fireEvent.click(save!));
    expect(typed()).toBe(1);
    expect(asked()).toBe(true);
  });
});
