/**
 * The editable configuration, group by group, one row per path, in the input type the schema names.
 *
 * Nothing is invented: a path the core does not report is not shown, a type this page cannot render
 * is dropped by the parser, and every option is labelled through `optionLabel` so a select never
 * offers `ptt_only` as if it were a sentence.
 *
 * The "Neustart nötig" note is a group-level line, not a badge on every row. On the voice group it
 * used to appear eleven times out of eleven, which is the same as not appearing at all.
 */

import { Suspense, lazy, useMemo, useState } from "react";

import { errorText } from "../../../../shared/errors";
import {
  type T,
  fill,
  groupLabel,
  optionLabel,
  settingLabel,
  settingNullLabel,
} from "../../i18n";
import { type IpcClient, IpcError, api } from "../../ipc";
import {
  type ConfigSetResult,
  type EditableConfig,
  type SettingSpec,
  parseConfigSetResult,
} from "../../model";
import { PinCancelled } from "../../shell/pinCancelled";
import { usePinGate } from "../../shell/pinGate";
import { useUnsaved } from "../../shell/unsaved";
import { HotkeyField, MultiChoice } from "./ChoiceFields";
import { PetPreview } from "./PetPreview";

// Loaded with the page that shows it: its words and code are of no use anywhere else.
const ZonesField = lazy(() => import("./ZonesField"));

export interface ConfigFormProps {
  t: T;
  client: IpcClient | null;
  config: EditableConfig;
  onApplied: (values: Record<string, unknown>) => void;
  /**
   * Only these paths, in this order, without group headings (one section of a Settings page).
   * Paths the core does not report are skipped. Without it, every group is shown.
   */
  paths?: readonly string[];
  /** Rarely needed paths, behind "Mehr Optionen" under the visible ones. */
  morePaths?: readonly string[];
  /** Section heading (level 2) shown above the rows, when there are rows to show. */
  title?: string;
}

function pick(config: EditableConfig, paths: readonly string[]): SettingSpec[] {
  const byPath = new Map(config.schema.map((spec) => [spec.path, spec]));
  return paths
    .map((path) => byPath.get(path))
    .filter((spec): spec is SettingSpec => spec !== undefined && spec.type !== "structured");
}

/** Groups in reading order; anything the core reports beyond these is appended in schema order. */
const GROUP_ORDER = [
  "identity",
  "voice",
  "privacy",
  "ai",
  "pet",
  "memory",
  "plugins",
  "remote",
  "integrations",
  "home",
];

export const fieldId = (path: string) =>
  `set-${path.replace(/[^a-zA-Z0-9]+/g, "-")}`;
export const groupId = (group: string) => `settings-group-${group}`;

/** The current editor value for one path: the unsaved draft, else what the core last reported. */
function valueOf(
  config: EditableConfig,
  draft: Record<string, unknown>,
  path: string,
): unknown {
  return path in draft ? draft[path] : config.values[path];
}

function asText(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (Array.isArray(value)) return value.map((v) => String(v)).join("\n");
  return String(value);
}

export function groupsOf(
  config: EditableConfig,
): { group: string; specs: SettingSpec[] }[] {
  const byGroup = new Map<string, SettingSpec[]>();
  for (const spec of config.schema) {
    // Structured settings (presets and their programs) are lists of models. They are edited on
    // the Presets page, which knows what a step is; a generic control could only mangle them.
    if (spec.type === "structured") continue;
    const list = byGroup.get(spec.group);
    if (list) list.push(spec);
    else byGroup.set(spec.group, [spec]);
  }
  const ordered = [
    ...GROUP_ORDER.filter((g) => byGroup.has(g)),
    ...[...byGroup.keys()].filter((g) => !GROUP_ORDER.includes(g)),
  ];
  return ordered.map((group) => ({ group, specs: byGroup.get(group) ?? [] }));
}

export function ConfigForm({
  t,
  client,
  config,
  onApplied,
  paths,
  morePaths,
  title,
}: ConfigFormProps) {
  const [draft, setDraft] = useState<Record<string, unknown>>({});
  const [saving, setSaving] = useState(false);
  const [result, setResult] = useState<ConfigSetResult | null>(null);
  const [error, setError] = useState("");
  const pinGate = usePinGate(t);

  const groups = useMemo(() => {
    if (!paths) return groupsOf(config);
    const main = pick(config, paths);
    return main.length > 0 ? [{ group: "", specs: main }] : [];
  }, [config, paths]);
  const more = useMemo(
    () => (morePaths ? pick(config, morePaths) : []),
    [config, morePaths],
  );
  const dirty = Object.keys(draft).length > 0;
  const disabled = client === null;
  useUnsaved(dirty, t("settings_leave_confirm"));

  const setValue = (path: string, value: unknown) => {
    setDraft((d) => ({ ...d, [path]: value }));
    setResult(null);
  };

  const save = async () => {
    if (!client || saving || !dirty) return;
    setSaving(true);
    setError("");
    const sent = { ...draft };
    try {
      const parsed = parseConfigSetResult(
        await pinGate.withPin((pin) => api.configSet(client, sent, pin)),
      );
      setResult(parsed);
      // `applied` is the authority. An `ok` answer that names no paths still means "all of them" —
      // otherwise the form would stay dirty forever over a detail of the core's reply.
      const appliedPaths =
        parsed.ok && parsed.applied.length === 0
          ? Object.keys(sent)
          : parsed.applied;
      const applied: Record<string, unknown> = {};
      for (const path of appliedPaths) applied[path] = sent[path];
      onApplied(applied);
      setDraft((d) => {
        const next: Record<string, unknown> = {};
        for (const [path, value] of Object.entries(d)) {
          if (!(path in applied)) next[path] = value;
        }
        return next;
      });
    } catch (e) {
      if (e instanceof IpcError && e.code === "config.unreadable") {
        setError(fill(t("settings_file_broken"), String(e.details?.line ?? "?")));
      } else if (!(e instanceof PinCancelled)) {
        setError(errorText(t("error_prefix"), e));
      }
    } finally {
      setSaving(false);
    }
  };

  /**
   * A number that may also be `null` - a value of its own, not "empty": for the retention of
   * conversation text it means "forever". The choice is a checkbox beside the input, so neither
   * meaning can be typed by accident.
   */
  const renderNullableNumber = (spec: SettingSpec, id: string, value: unknown) => {
    const isNull = value === null;
    const reported = config.values[spec.path];
    return (
      <span className="nullable-number">
        <input
          id={id}
          className="input"
          disabled={disabled || isNull}
          type="number"
          inputMode="numeric"
          step={spec.type === "int" ? 1 : "any"}
          min={spec.min ?? undefined}
          max={spec.max ?? undefined}
          value={isNull ? "" : asText(value)}
          aria-describedby={`${id}-hint`}
          onChange={(e) => {
            const raw = e.target.value;
            const parsed = spec.type === "int" ? parseInt(raw, 10) : parseFloat(raw);
            setValue(spec.path, raw === "" || Number.isNaN(parsed) ? raw : parsed);
          }}
        />
        <label className="nullable-number-choice">
          <input
            id={`${id}-null`}
            type="checkbox"
            checked={isNull}
            disabled={disabled}
            onChange={(e) =>
              setValue(
                spec.path,
                e.target.checked ? null : typeof reported === "number" ? reported : "",
              )
            }
          />
          {settingNullLabel(t, spec.path)}
        </label>
      </span>
    );
  };

  const renderControl = (spec: SettingSpec) => {
    const id = fieldId(spec.path);
    const value = valueOf(config, draft, spec.path);

    switch (spec.type) {
      case "bool":
        return (
          <span className="switch">
            <input
              id={id}
              type="checkbox"
              checked={value === true}
              disabled={disabled}
              aria-describedby={
                spec.path === "desktop.computer_use.enabled" ||
                spec.path === "memory.capture_enabled"
                  ? `${id}-hint`
                  : undefined
              }
              onChange={(e) => setValue(spec.path, e.target.checked)}
            />
            <span className="switch-track" aria-hidden="true">
              <span className="switch-knob" />
            </span>
          </span>
        );
      case "enum":
        return (
          <select
            id={id}
            className="select"
            disabled={disabled}
            value={asText(value)}
            onChange={(e) => setValue(spec.path, e.target.value)}
          >
            {spec.options.length === 0 && (
              <option value={asText(value)}>
                {asText(value) || t("unknown")}
              </option>
            )}
            {spec.options.map((option) => (
              <option key={option} value={option}>
                {optionLabel(t, spec.path, option)}
              </option>
            ))}
          </select>
        );
      case "int":
      case "float":
        if (spec.nullable) return renderNullableNumber(spec, id, value);
        return (
          <input
            id={id}
            className="input"
            disabled={disabled}
            type="number"
            inputMode={spec.type === "int" ? "numeric" : "decimal"}
            step={spec.type === "int" ? 1 : "any"}
            min={spec.min ?? undefined}
            max={spec.max ?? undefined}
            value={asText(value)}
            onChange={(e) => {
              const raw = e.target.value;
              const parsed =
                spec.type === "int" ? parseInt(raw, 10) : parseFloat(raw);
              setValue(
                spec.path,
                raw === "" || Number.isNaN(parsed) ? raw : parsed,
              );
            }}
          />
        );
      case "multi":
        return (
          <MultiChoice
            id={id}
            t={t}
            options={spec.options}
            value={Array.isArray(value) ? value.map(String) : []}
            ordered={spec.ordered}
            disabled={disabled}
            label={(option) => optionLabel(t, spec.path, option)}
            onChange={(next) => setValue(spec.path, next)}
          />
        );
      case "hotkey":
        return (
          <HotkeyField
            id={id}
            t={t}
            lang={String(
              valueOf(config, draft, "identity.ui_language") ?? "de",
            )}
            value={asText(value)}
            disabled={disabled}
            onChange={(combo) => setValue(spec.path, combo)}
          />
        );
      case "list[str]":
        if (spec.path === "privacy.zones") {
          return (
            <Suspense fallback={null}>
              <ZonesField
                id={id}
                t={t}
                options={spec.options}
                value={Array.isArray(value) ? value.map(String) : []}
                disabled={disabled}
                onChange={(next) => setValue(spec.path, next)}
              />
            </Suspense>
          );
        }
        return (
          <textarea
            id={id}
            className="textarea"
            rows={4}
            disabled={disabled}
            aria-describedby={`${id}-hint`}
            value={asText(value)}
            onChange={(e) =>
              setValue(
                spec.path,
                e.target.value
                  .split("\n")
                  .map((line) => line.trim())
                  .filter((line) => line.length > 0),
              )
            }
          />
        );
      default:
        return (
          <input
            id={id}
            className="input"
            disabled={disabled}
            type="text"
            value={asText(value)}
            onChange={(e) => setValue(spec.path, e.target.value)}
          />
        );
    }
  };

  const renderRow = (spec: SettingSpec, restartGroup: boolean) => {
    const id = fieldId(spec.path);
    const message = result?.errors[spec.path];
    return (
      <div key={spec.path} className="setting">
        <span className="setting-name">
          <label htmlFor={id}>{settingLabel(t, spec.path)}</label>
          {spec.restartRequired && !restartGroup && (
            <span className="badge badge--warn">
              {t("settings_restart_badge")}
            </span>
          )}
          {spec.path in draft && (
            <span className="badge">{t("settings_dirty_badge")}</span>
          )}
        </span>
        <span className="setting-control">
          {renderControl(spec)}
          {spec.type === "list[str]" &&
            spec.path !== "voice.stt.vocabulary" &&
            spec.path !== "privacy.zones" && (
              <span id={`${id}-hint`} className="hint">
                {t("settings_list_hint")}
              </span>
            )}
          {spec.path === "voice.stt.vocabulary" && (
            <span className="hint">
              {t("setting_voice_stt_vocabulary_hint")}
            </span>
          )}
          {spec.path === "desktop.computer_use.enabled" && (
            <span id={`${id}-hint`} className="hint">
              {t("setting_desktop_computer_use_enabled_hint")}
            </span>
          )}
          {spec.path === "memory.capture_enabled" && (
            <span id={`${id}-hint`} className="hint">
              {t("setting_memory_capture_enabled_hint")}
            </span>
          )}
          {spec.path === "privacy.retention.raw_transcripts_days" && (
            <span id={`${id}-hint`} className="hint">
              {t("setting_privacy_retention_raw_transcripts_days_hint")}
            </span>
          )}
          {spec.path === "voice.tts.steps" && (
            <span id={`${id}-hint`} className="hint">
              {t("setting_voice_tts_steps_hint")}
            </span>
          )}
          {spec.path === "stream.ai_voice_disclosure.chat_text" && (
            <span id={`${id}-hint`} className="hint">
              {t("setting_stream_ai_voice_disclosure_chat_text_hint")}
            </span>
          )}
          {spec.path === "pet.variant" && (
            <>
              <PetPreview
                variant={String(
                  valueOf(config, draft, spec.path) ?? "",
                )}
                alt={optionLabel(
                  t,
                  spec.path,
                  String(valueOf(config, draft, spec.path) ?? ""),
                )}
              />
              <span id={`${id}-hint`} className="hint">
                {t("setting_pet_variant_hint")}
              </span>
            </>
          )}
        </span>
        {message && (
          <span role="alert" className="setting-error">
            {message}
          </span>
        )}
      </div>
    );
  };

  return (
    <>
      {pinGate.dialog}
      {error && (
        <p role="alert" className="alert">
          {error}
        </p>
      )}

      {groups.length === 0 && more.length === 0 && !paths && (
        <p className="muted">{t("settings_empty")}</p>
      )}

      {title && (groups.length > 0 || more.length > 0) && (
        <h2 className="sec-title">{title}</h2>
      )}
      {groups.map(({ group, specs }) => {
        const restartGroup = specs.every((s) => s.restartRequired);
        return (
          <div
            key={group || "section"}
            id={group ? groupId(group) : undefined}
            className="settings-group"
          >
            {group && <h4 className="group-title">{groupLabel(t, group)}</h4>}
            {restartGroup && (
              <p className="hint">{t("settings_restart_group")}</p>
            )}
            {specs.map((spec) => renderRow(spec, restartGroup))}
          </div>
        );
      })}
      {more.length > 0 && (
        <details className="more">
          <summary>{t("ux_more_options")}</summary>
          <div className="settings-group">
            {more.map((spec) => renderRow(spec, false))}
          </div>
        </details>
      )}

      {(groups.length > 0 || more.length > 0) && (dirty || result) && (
        <div className="savebar">
          <p role="status" aria-live="polite" className="hint">
            {saving
              ? t("settings_saving")
              : dirty
                ? t("settings_dirty")
                : result?.ok
                  ? result.restartRequired.length > 0
                    ? `${t("settings_saved")} ${t("settings_restart_hint")}`
                    : t("settings_saved")
                  : ""}
          </p>
          <span className="savebar-actions">
            {dirty && (
              <button
                type="button"
                className="link link--plain"
                onClick={() => {
                  setDraft({});
                  setResult(null);
                }}
              >
                {t("settings_discard")}
              </button>
            )}
            <button
              type="button"
              className="btn"
              disabled={disabled || saving || !dirty}
              onClick={() => void save()}
            >
              {saving ? t("settings_saving") : t("settings_save")}
            </button>
          </span>
        </div>
      )}
    </>
  );
}
