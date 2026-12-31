/**
 * `health.get` / `health.report` / `health.history` — the system-health view model.
 *
 * A component the core did not describe is dropped, never defaulted to "available": the health
 * table is the one screen whose whole job is to be believed.
 */

import type { HealthHistoryEntry as WireHealthHistoryEntry } from '../../../shared/generated/ipc';
import { isRecord, numOrNull, str } from '../../../shared/guards';
import type { FieldMap } from './wire';

export type HealthStatus = 'available' | 'limited' | 'unavailable';

export interface HealthComponent {
  component: string;
  status: string;
  reason: string;
}

/** Which copy of Nox answers: its version and the short commit ("unknown" when it cannot say). */
export interface BuildInfo {
  version: string;
  commit: string;
}

export interface HealthState {
  components: HealthComponent[];
  generatedAt: string | null;
  /** Only `health.get` names it; the `health.report` events do not, and keep what is known. */
  build?: BuildInfo;
}

export interface HealthHistoryEntry {
  id: number;
  ts: string;
  component: string;
  status: string;
  reason: string;
}

/** See `model/wire.ts`: renaming a field on either side breaks this table, and the build. */
export const HEALTH_HISTORY_FIELDS: FieldMap<WireHealthHistoryEntry, HealthHistoryEntry> = {
  id: 'id',
  ts: 'ts',
  component: 'component',
  status: 'status',
  reason: 'reason',
};

/** `health.get` response / `health.report` event → HealthReport (components: dict[str, HealthChanged]). */
export function parseHealthReport(payload: unknown): HealthState | null {
  if (!isRecord(payload)) return null;
  const raw = payload.components;
  if (!isRecord(raw)) return null;
  const components: HealthComponent[] = Object.entries(raw).map(([name, value]) => ({
    component: isRecord(value) ? str(value.component, name) : name,
    status: isRecord(value) ? str(value.status, 'unavailable') : 'unavailable',
    reason: isRecord(value) ? str(value.reason) : '',
  }));
  components.sort((a, b) => a.component.localeCompare(b.component));
  const version = str(payload.version);
  return {
    components,
    generatedAt: typeof payload.generated_at === 'string' ? payload.generated_at : null,
    ...(version ? { build: { version, commit: str(payload.commit, 'unknown') } } : {}),
  };
}

/** `health.history {}` response (`nox.ipc.protocol.HealthHistoryResult`). */
export function parseHealthHistory(payload: unknown): HealthHistoryEntry[] {
  if (!isRecord(payload) || !Array.isArray(payload.entries)) return [];
  const out: HealthHistoryEntry[] = [];
  for (const entry of payload.entries) {
    if (!isRecord(entry)) continue;
    const id = numOrNull(entry.id);
    if (id === null) continue;
    out.push({
      id,
      ts: str(entry.ts),
      component: str(entry.component),
      status: str(entry.status, 'unavailable'),
      reason: str(entry.reason),
    });
  }
  return out;
}

/** One entry of the small error log (`health.errors`): codes, never message text. */
export interface ErrorEntry {
  ts: string;
  source: string;
  event: string;
  errorType: string;
}

export function parseErrors(payload: unknown): ErrorEntry[] {
  if (!isRecord(payload) || !Array.isArray(payload.entries)) return [];
  return payload.entries.filter(isRecord).map((entry) => ({
    ts: str(entry.ts),
    source: str(entry.source),
    event: str(entry.event),
    errorType: str(entry.error_type),
  }));
}

/** One `system.health_changed` event folded into the component list, keeping it sorted. */
export function applyHealthChanged(
  current: HealthState | null,
  payload: Record<string, unknown>,
): HealthState | null {
  const component = str(payload.component);
  if (!component) return current;
  const entry: HealthComponent = {
    component,
    status: str(payload.status, 'unavailable'),
    reason: str(payload.reason),
  };
  const components = (current?.components ?? []).filter((c) => c.component !== component);
  components.push(entry);
  components.sort((a, b) => a.component.localeCompare(b.component));
  return { ...current, components, generatedAt: current?.generatedAt ?? null };
}
