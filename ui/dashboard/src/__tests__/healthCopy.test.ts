/**
 * The health sentences are loaded lazily, with the health views. A language switch after they were
 * loaded, and a part that cannot be fetched, must still end in a sentence - never in a raw code
 * such as `disk_low` on screen.
 *
 * Each test imports a fresh copy of the dictionaries (`vi.resetModules`): the shared setup loads
 * everything up front, which is exactly the state these cases are not about.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';

type Core = typeof import('../i18n/core');
type Labels = typeof import('../i18n/labels');

async function fresh(): Promise<{ core: Core; labels: Labels }> {
  vi.resetModules();
  const core = await import('../i18n/core');
  const labels = await import('../i18n/labels');
  return { core, labels };
}

afterEach(() => {
  vi.doUnmock('../i18n/de.health');
  vi.doUnmock('../i18n/en.health');
  vi.resetModules();
});

describe('health sentences', () => {
  it('follow a switch from English to German after a health view was opened', async () => {
    const { core, labels } = await fresh();
    await core.loadLang('en');
    await core.withHealthCopy(async () => 'HealthTable');
    expect(labels.healthCodeText(core.translator('en'), 'disk_low')).toBe('Disk space is running low');

    await core.loadLang('de');

    expect(labels.healthCodeText(core.translator('de'), 'disk_low')).toBe('Der Speicherplatz wird knapp');
    expect(labels.reasonLine(core.translator('de'), 'de', 'disk_low').text).toBe(
      'Der Speicherplatz wird knapp',
    );
  });

  it('fall back to English when the German part cannot be fetched', async () => {
    vi.doMock('../i18n/de.health', () => {
      throw new Error('offline');
    });
    const { core, labels } = await fresh();
    await core.loadLang('de');

    await expect(core.withHealthCopy(async () => 'HealthTable')).resolves.toBe('HealthTable');

    const t = core.translator('de');
    expect(labels.healthCodeText(t, 'disk_low')).toBe('Disk space is running low');
    expect(labels.reasonLine(t, 'de', 'disk_low').text).not.toBe('disk_low');
  });

  it('refuse the view rather than show raw codes when no part can be fetched', async () => {
    for (const part of ['../i18n/de.health', '../i18n/en.health']) {
      vi.doMock(part, () => {
        throw new Error('offline');
      });
    }
    const { core } = await fresh();
    await core.loadLang('de');

    await expect(core.withHealthCopy(async () => 'HealthTable')).rejects.toThrow();
  });
});
