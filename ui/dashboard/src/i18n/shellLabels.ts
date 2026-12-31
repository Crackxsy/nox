/**
 * The identifier → word tables the shell and Heute need before the first render. Everything only a
 * lazily loaded area shows lives in `labels.ts`, so it stays out of the start bundle
 * (`scripts/bundle-budget.mjs`). Same honesty rule: an id a table does not know is shown verbatim.
 */

import { type Key, type T, fill, hasKey } from './core';

export function lookup(t: T, table: Record<string, Key>, value: string): string {
  const key = table[value];
  return key ? t(key) : value;
}

const MODE_KEYS: Record<string, Key> = {
  companion: 'mode_companion',
  coding: 'mode_coding',
  project: 'mode_project',
  stream: 'mode_stream',
  rocket_league: 'mode_rocket_league',
  creative: 'mode_creative',
  research: 'mode_research',
  focus: 'mode_focus',
  idle: 'mode_idle',
  work: 'mode_work',
};

/** `assistant.mode` as a plain noun ("Begleiter"), for a select option. */
export function modeLabel(t: T, mode: string): string {
  return lookup(t, MODE_KEYS, mode);
}

/** The same mode as a headline ("Begleiter-Modus"). */
export function modeHeadline(t: T, mode: string): string {
  return fill(t('mode_suffix'), modeLabel(t, mode));
}

const PRIVACY_KEYS: Record<string, Key> = {
  full: 'privacy_full',
  balanced: 'privacy_balanced',
  private: 'privacy_private',
  offline: 'privacy_offline',
};

export function privacyLabel(t: T, mode: string): string {
  return lookup(t, PRIVACY_KEYS, mode);
}

const COMPONENT_KEYS: Record<string, Key> = {
  'ai.claude_code': 'component_ai_claude_code',
  'ai.ollama': 'component_ai_ollama',
  'ai.rules': 'component_ai_rules',
  db: 'component_db',
  vault: 'component_vault',
  voice: 'component_voice',
  'memory.embeddings': 'component_memory_embeddings',
  pm: 'component_pm',
  sensors: 'component_sensors',
  tokens: 'component_tokens',
};

/** Health component id → the thing a user recognises. */
export function componentLabel(t: T, component: string): string {
  return lookup(t, COMPONENT_KEYS, component);
}

/**
 * The core's machine-readable refusal reasons (`IpcError.details.reason`) for network access, the
 * device PIN and pairing, as sentences. An unknown reason gives `null`: the caller then falls back
 * to its general error line rather than inventing a meaning.
 */
const IPC_REASON_KEYS: Record<string, Key> = {
  off: 'reason_off',
  starting: 'reason_starting',
  failed: 'reason_failed',
  no_address: 'reason_no_address',
  paused: 'reason_paused',
  home_network: 'reason_home_network',
  router_unknown: 'reason_router_unknown',
  several_networks: 'reason_several_networks',
  pin_not_set: 'reason_pin_not_set',
  pin_required: 'reason_pin_required',
  pin_wrong: 'reason_pin_wrong',
  removed: 'reason_removed',
  // While Nox controls mouse and keyboard on a paired PC (`nox.node.hub.session_access.NodeSessionCondition`).
  node_session_linked: 'reason_node_session_linked',
  node_session_remote: 'reason_node_session_remote',
  node_session_no_pin: 'reason_node_session_no_pin',
  node_session_saturated: 'reason_node_session_saturated',
  node_session_role: 'reason_node_session_role',
  node_session_pin: 'reason_pin_wrong',
};

export function ipcReasonLabel(t: T, reason: string): string | null {
  const key = IPC_REASON_KEYS[reason];
  // The node-session sentences are area copy: before it is fetched the caller's own line stands.
  return key && hasKey(key) ? t(key) : null;
}
