/**
 * Presets: one sentence, several systems.
 *
 * The page holds the data and the two editors hold the forms. Saving goes through `config.set`,
 * the same path the Settings page uses, so the core validates the whole section before anything
 * is written - a preset pointing at a program that was just deleted fails here, loudly, with the
 * reason, instead of being stored in a shape that would quietly do nothing when the phrase is
 * said. After every write the list is read back, so what the page shows is what the core kept.
 */

import { useCallback, useState } from 'react';

import { useIpcAction, useRefreshOnConnect } from '../hooks';
import { type T } from '../i18n';
import { type IpcClient, api } from '../ipc';
import {
  type ActionTestResult,
  type Preset,
  type PresetAction,
  type PresetRunResult,
  type PresetsPayload,
  blankAction,
  blankPreset,
  parseActionTest,
  parsePresets,
  parseRunResult,
  slugify,
} from '../model';
import { usePinGate } from '../shell/pinGate';
import { useUnsaved } from '../shell/unsaved';
import { Tile } from '../ui';
import { ActionCard } from './presets/ActionCard';
import { ActionForm } from './presets/ActionForm';
import { PresetCard } from './presets/PresetCard';
import { PresetForm } from './presets/PresetForm';

export interface PresetsPageProps {
  t: T;
  client: IpcClient | null;
}

const EMPTY: PresetsPayload = { enabled: true, presets: [], actions: [] };

/** Whether an open editor holds something that is not in `stored` (a new one: not blank). */
function changed<E extends { id: string }>(open: E | null, stored: E[], blank: E): boolean {
  if (open === null) return false;
  const before = stored.find((entry) => entry.id === open.id) ?? blank;
  return JSON.stringify(open) !== JSON.stringify(before);
}

export function PresetsPage({ t, client }: PresetsPageProps) {
  const [data, setData] = useState<PresetsPayload>(EMPTY);
  const [editing, setEditing] = useState<Preset | null>(null);
  const [editingAction, setEditingAction] = useState<PresetAction | null>(null);
  const [runs, setRuns] = useState<Record<string, PresetRunResult>>({});
  const [tests, setTests] = useState<Record<string, ActionTestResult>>({});
  const [saveError, setSaveError] = useState('');
  // Presets start programs (and can be marked for voice satellites): every change needs the
  // security PIN when one is set.
  const [pin, setPin] = useState('');
  const [loadFailed, setLoadFailed] = useState(false);
  const action = useIpcAction(client, t);
  const pinGate = usePinGate(t);
  useUnsaved(
    changed(editing, data.presets, blankPreset('')) ||
      changed(editingAction, data.actions, blankAction('')),
    t('settings_leave_confirm'),
  );

  // A failed listing is said in the page (with a way to try again), never an unhandled rejection.
  const load = useCallback(async (c: IpcClient, cancelled: () => boolean) => {
    try {
      const payload = await api.presetsList(c);
      if (cancelled()) return;
      setData(parsePresets(payload));
      setLoadFailed(false);
    } catch {
      if (!cancelled()) setLoadFailed(true);
    }
  }, []);

  useRefreshOnConnect(client, load);

  /**
   * Write one list back through the settings path, then re-read what the core accepted; `done`
   * closes the editor whose entry that was, and only that one.
   */
  const persist = async (path: string, value: unknown, done: () => void) => {
    if (!client) return;
    setSaveError('');
    try {
      const response = await pinGate.withPin(
        (p) => api.configSet(client, { [path]: value }, p),
        pin.trim(),
      );
      const errors = (response as { errors?: Record<string, string> }).errors ?? {};
      const reason = errors[path];
      if (reason) {
        setSaveError(reason);
        return;
      }
      const listing = await api.presetsList(client);
      setData(parsePresets(listing));
      done();
    } finally {
      // One attempt, one PIN - whatever came of it.
      setPin('');
    }
  };

  const closePreset = (id: string) => () =>
    setEditing((open) => (open && (open.id || slugify(open.name)) === id ? null : open));
  const closeAction = (id: string) => () =>
    setEditingAction((open) => (open && (open.id || slugify(open.name)) === id ? null : open));

  const savePreset = (preset: Preset) => {
    const id = preset.id || slugify(preset.name);
    const others = data.presets.filter((entry) => entry.id !== id);
    void action.run(`save:${id}`, () => persist('presets.items', [...others, { ...preset, id }], closePreset(id)));
  };

  const deletePreset = (id: string) => {
    const remaining = data.presets.filter((entry) => entry.id !== id);
    void action.run(`delete:${id}`, () => persist('presets.items', remaining, closePreset(id)));
  };

  const saveAction = (entry: PresetAction) => {
    const id = entry.id || slugify(entry.name);
    const others = data.actions.filter((other) => other.id !== id);
    void action.run(`save-action:${id}`, () =>
      persist('presets.actions', [...others, { ...entry, id }], closeAction(id)),
    );
  };

  const deleteAction = (id: string) => {
    const remaining = data.actions.filter((entry) => entry.id !== id);
    void action.run(`delete-action:${id}`, () => persist('presets.actions', remaining, closeAction(id)));
  };

  const runPreset = (id: string) => {
    void action.run(`run:${id}`, async (c) => {
      const response = await api.presetsActivate(c, id);
      const result = parseRunResult(response);
      if (result) setRuns((previous) => ({ ...previous, [id]: result }));
    });
  };

  const testAction = (id: string) => {
    void action.run(`test:${id}`, async (c) => {
      const response = await api.presetsTestAction(c, id);
      setTests((previous) => ({ ...previous, [id]: parseActionTest(response) }));
    });
  };

  const addingPreset = editing !== null && !data.presets.some((entry) => entry.id === editing.id);
  const addingAction =
    editingAction !== null && !data.actions.some((entry) => entry.id === editingAction.id);

  return (
    <>
      {pinGate.dialog}
      {loadFailed && client && (
        <p role="alert" className="alert">
          {t('presets_load_failed')}{' '}
          <button type="button" className="btn btn--plain" onClick={() => void load(client, () => false)}>
            {t('ux_reload')}
          </button>
        </p>
      )}
      {saveError && <p className="alert">{`${t('presets_save_failed')}: ${saveError}`}</p>}
      {client && (
        <div className="field">
          <label htmlFor="preset-pin" className="label">
            {t('presets_pin')}
          </label>
          <input
            id="preset-pin"
            className="input"
            type="password"
            inputMode="numeric"
            autoComplete="off"
            value={pin}
            onChange={(e) => setPin(e.target.value)}
            aria-describedby="preset-pin-hint"
          />
          <p id="preset-pin-hint" className="hint">
            {t('presets_pin_hint')}
          </p>
        </div>
      )}
      {action.error && <p className="alert">{action.error}</p>}

      <section aria-labelledby="h-presets" className="sec">
        <h2 id="h-presets" className="sec-title">
          {t('presets_title')}
        </h2>
        <p className="lede">{t('presets_lede')}</p>

        {data.presets.length === 0 && !addingPreset && (
          <Tile level={4} title={t('presets_none')}>
            <p className="muted">{t('presets_none_hint')}</p>
          </Tile>
        )}

        {data.presets.map((preset) => (
          <PresetCard
            key={preset.id}
            t={t}
            preset={preset}
            actions={data.actions}
            run={runs[preset.id]}
            busy={action.busy}
            editing={editing}
            connected={client !== null}
            onEdit={setEditing}
            onSave={savePreset}
            onDelete={deletePreset}
            onRun={runPreset}
          />
        ))}

        {addingPreset && editing && (
          <Tile level={4} title={editing.name || t('presets_add')}>
            <PresetForm t={t} preset={editing} actions={data.actions} onChange={setEditing} />
            <div className="savebar-actions">
              <button
                type="button"
                className="btn"
                onClick={() => savePreset(editing)}
                disabled={action.busy !== null || editing.name.trim() === ''}
              >
                {t('presets_save')}
              </button>
              <button type="button" className="btn btn--sm" onClick={() => setEditing(null)}>
                {t('presets_cancel')}
              </button>
            </div>
          </Tile>
        )}

        {editing === null && (
          <button
            type="button"
            className="btn"
            onClick={() => setEditing(blankPreset(''))}
            disabled={client === null}
          >
            {t('presets_add')}
          </button>
        )}
      </section>

      <details className="more">
      <summary>{t('ux_more_options')}</summary>
      <section aria-labelledby="h-preset-actions">
        <h3 id="h-preset-actions" className="sub-h">
          {t('presets_actions_title')}
        </h3>
        <p className="muted">{t('presets_actions_lede')}</p>

        {data.actions.length === 0 && !addingAction && (
          <Tile level={4} title={t('presets_actions_none')} />
        )}

        {data.actions.map((entry) => (
          <ActionCard
            key={entry.id}
            t={t}
            action={entry}
            test={tests[entry.id]}
            busy={action.busy}
            editing={editingAction}
            connected={client !== null}
            onEdit={setEditingAction}
            onSave={saveAction}
            onDelete={deleteAction}
            onTest={testAction}
          />
        ))}

        {addingAction && editingAction && (
          <Tile level={4} title={editingAction.name || t('presets_action_add')}>
            <ActionForm t={t} action={editingAction} onChange={setEditingAction} />
            <div className="savebar-actions">
              <button
                type="button"
                className="btn"
                onClick={() => saveAction(editingAction)}
                disabled={action.busy !== null || editingAction.name.trim() === ''}
              >
                {t('presets_save')}
              </button>
              <button type="button" className="btn btn--sm" onClick={() => setEditingAction(null)}>
                {t('presets_cancel')}
              </button>
            </div>
          </Tile>
        )}

        {editingAction === null && (
          <button
            type="button"
            className="btn"
            onClick={() => setEditingAction(blankAction(''))}
            disabled={client === null}
          >
            {t('presets_action_add')}
          </button>
        )}
      </section>
      </details>
    </>
  );
}
