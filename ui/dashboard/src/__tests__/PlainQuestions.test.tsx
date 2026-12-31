/** Every question says in one plain sentence what the tool does and whether it can be undone. */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { translator } from '../i18n';
import type { IpcClient } from '../ipc';
import type { PermissionPrompt } from '../model';
import { PermissionPromptDialog } from '../PermissionPrompt';
import { SENTENCES } from '../permissionSentences';

const client = { request: vi.fn() } as unknown as IpcClient;

function plain(tool: string, action: string, lang: 'de' | 'en' = 'de'): string {
  const prompt: PermissionPrompt = {
    id: 'g1',
    agent: 'companion',
    tool,
    action,
    target: 'notiz.txt',
    risk: 'high',
    deadline: null,
    rememberTtlS: 0,
  };
  render(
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
  return sentence.textContent ?? '';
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
