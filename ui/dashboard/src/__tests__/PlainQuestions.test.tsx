/** Every question says in one plain sentence what the tool does and whether it can be undone. */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { translator } from '../i18n';
import type { IpcClient } from '../ipc';
import type { PermissionPrompt } from '../model';
import { PermissionPromptDialog } from '../PermissionPrompt';
import { SENTENCES } from '../permissionSentences';

const client = { request: vi.fn() } as unknown as IpcClient;

function plain(tool: string, action: string, lang: 'de' | 'en' = 'de', target = 'notiz.txt'): string {
  const prompt: PermissionPrompt = {
    id: 'g1',
    agent: 'companion',
    tool,
    action,
    target,
    risk: 'high',
    deadline: null,
    rememberTtlS: 0,
  };
  const { unmount } = render(
    <PermissionPromptDialog
      t={translator(lang)}
      client={client}
      queue={[prompt]}
      device={false}
      pinSet={null}
      onAnswered={() => undefined}
      armDelayMs={0}
    />,
  );
  const sentence = screen.getByTestId('perm-plain');
  expect(screen.getByRole('alertdialog').getAttribute('aria-describedby')).toContain(sentence.id);
  const text = sentence.textContent ?? '';
  unmount(); // a test may ask in both languages
  return text;
}

describe('the plain sentence of a question', () => {
  it.each(['de', 'en'] as const)('names the cloud model when a file is read (%s)', (lang) => {
    expect(plain('file', 'read', lang)).toMatch(/Claude/);
  });

  it('says what a tool does, also for a dotted action', () => {
    expect(plain('home', 'automation.trigger')).toBe(SENTENCES.de.home_automation_trigger);
  });

  it('knows an OBS request by its prefix', () => {
    expect(plain('obs', 'request.StartStream')).toBe(SENTENCES.de.obs_request);
  });

  it('admits that it has no description rather than leave the line out', () => {
    expect(plain('mcp', 'anything')).toBe(SENTENCES.de.unknown);
  });
});

describe('a sentence names the worst that can follow', () => {
  it('says that a consent is the one of other people, who may then be recorded', () => {
    const de = plain('consent', 'grant');
    expect(de).toMatch(/genannten Personen.*zugestimmt/);
    expect(de).toMatch(/aufnehmen/);
    expect(de).not.toMatch(/deine Zustimmung/);
  });

  it('says it in English too', () => {
    const en = plain('consent', 'grant', 'en');
    expect(en).toMatch(/people you name.*agreed/);
    expect(en).not.toMatch(/your consent/);
  });

  it.each(['all', '<redacted>', ''])('says that all pictures go without a kind (%j)', (target) => {
    expect(plain('captures', 'delete', 'de', target)).toMatch(/ALLE .*Bildschirm.*Kamera.*Internetseiten/);
  });

  it.each([
    ['screen', /alle .*Bildschirm/, /Kamera/],
    ['camera', /alle .*Kamera/, /Bildschirm/],
    ['browser', /alle .*Internetseiten/, /Kamera/],
  ])('says that every picture of the kind %s goes', (target, named, other) => {
    const text = plain('captures', 'delete', 'de', target);
    expect(text).toMatch(named);
    expect(text).not.toMatch(other);
  });

  it('does not take the target of another tool for a variant', () => {
    expect(plain('home', 'cover', 'de', 'stop')).toBe(SENTENCES.de.home_cover);
  });

  it.each(['de', 'en'] as const)('says where a picture and its description may go (%s)', (lang) => {
    expect(plain('vision', 'describe', lang)).toMatch(/Claude/);
  });

  it('says that the audio is dropped and the transcript may reach a cloud model', () => {
    const de = plain('mic', 'record_long');
    expect(de).toMatch(/verworfen/);
    expect(de).toMatch(/Abschrift.*Cloud-Modell/);
    const en = plain('mic', 'record_long', 'en');
    expect(en).toMatch(/transcript.*cloud model/);
  });
});
