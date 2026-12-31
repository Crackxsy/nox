/**
 * Dashboard-role IPC client. Role `dashboard` may send read requests plus mode.set, privacy.set,
 * security.*, voice.mute and chat.send (IPC Model §Security rules) — this module exposes exactly
 * those and nothing else, so the UI cannot accidentally try a request the hub will reject.
 */

import type { Envelope } from '../../shared/envelope';
import type { Auth } from './auth';
import {
  type ConnStatus,
  IpcClient,
  IpcError,
  SIGNED_OUT_DETAIL,
  resolveWsUrl,
} from '../../shared/ipc';
import type { McpServerAddPayload } from './model/capabilities';
import { CHAT_IDLE_TIMEOUT_MS } from './model/chat';

export type { Envelope, ConnStatus };
export { IpcClient, IpcError, SIGNED_OUT_DETAIL };

export const DASHBOARD_PATTERNS = [
  'system.*',
  'state.changed',
  'health.*',
  'privacy.*',
  'security.*',
  'voice.*',
  'tts.*',
  'ai.*',
  'pet.*',
  'stream.*',
  'obs.*',
  'twitch.*',
  'proactive.*',
  'clip.*',
  // The Zuhause page's live view: `home.connected`, `home.disconnected`, `home.state_changed`.
  'home.*',
  // `plugin.failed` carries the reason a stream plugin did not load (usually the active security
  // profile). It is emitted during boot, i.e. normally before this page connects, so the Stream
  // tab only shows it for a failure that happens *during* the session — a profile switch, say.
  // See the report: a `plugin.status` read request would let the page ask at connect time.
  'plugin.*',
  // Settings page: `settings.changed {paths}` and `twitch.auth.changed {state}` (the latter is
  // already covered by `twitch.*`, listed here only so the pairing is obvious).
  'settings.*',
  // Devices: `remote.paired` / `remote.revoked` (channel `lan` or `telegram`), so a pairing screen
  // on one device sees the new one arrive. Exactly these two: `remote.*` would also deliver the
  // raw Telegram traffic, which no dashboard needs and a paired device must not see.
  'remote.paired',
  'remote.revoked',
  // `desktop.computer_use {active, reason, stop}`: the global banner while Nox steers mouse and
  // keyboard. Only this one event, not the whole `desktop.*` namespace.
  'desktop.computer_use',
];

export interface DashboardIpcHandlers {
  onEvent: (env: Envelope) => void;
  onStatus: (status: ConnStatus, detail?: string) => void;
}

export async function createDashboardClient(
  auth: Auth,
  handlers: DashboardIpcHandlers,
): Promise<IpcClient> {
  const url = await resolveWsUrl(window.location);
  const client = new IpcClient({
    url,
    token: auth.token,
    // A paired device authenticates as itself; the hub only accepts it through the network
    // listener, and only for its own device id.
    role: auth.kind === 'device' ? 'device' : 'dashboard',
    id: auth.kind === 'device' ? auth.clientId : `dashboard:${Math.random().toString(36).slice(2, 8)}`,
    patterns: DASHBOARD_PATTERNS,
    clientVersion: '0.1.0',
    onEvent: handlers.onEvent,
    onStatus: handlers.onStatus,
  });
  client.connect();
  return client;
}

/** Longer than the core's default MCP start timeout, so its own refusal arrives first. */
export const MCP_START_TIMEOUT_MS = 70_000;

export const api = {
  stateGet: (c: IpcClient) => c.request('state.get', {}),
  healthGet: (c: IpcClient) => c.request('health.get', {}),
  providers: (c: IpcClient) => c.request('ai.providers', {}),
  /**
   * Same PIN rule as `secretSet`: sent only when there is one (relaxing privacy may need it).
   * `confirmed` is the person's explicit yes to "Alles erlaubt" - the core ignores that switch
   * without it - and is only ever set after the page asked.
   */
  setPrivacy: (c: IpcClient, mode: string, pin = '', confirmed = false) =>
    c.request('privacy.set', {
      mode,
      ...(pin ? { pin } : {}),
      ...(confirmed ? { confirmed: true } : {}),
    }),
  /** Private mode on or off; local dashboard only. */
  setPrivateSession: (c: IpcClient, active: boolean) =>
    c.request('privacy.private_session', { active }),
  /** The PIN only when the core asks for it: a mode that allows more than the configured setup. */
  setMode: (c: IpcClient, mode: string, pin = '') =>
    c.request('mode.set', pin ? { mode, pin } : { mode }),
  setMuted: (c: IpcClient, muted: boolean) => c.request('voice.mute', { muted }),
  kill: (c: IpcClient, reason: string) => c.request('security.kill', { reason, origin: 'ui' }),
  /**
   * Leave safe mode (`{ok}`). Only the machine Nox runs on may ask; after a security-path stop the
   * core wants the PIN, and answers `ok: false` without one. An empty PIN is not sent.
   */
  resume: (c: IpcClient, pin = '') => c.request('security.resume', pin ? { pin } : {}),
  // A model on a cold cache can take well past the 10 s default before the first token; the
  // timeout is an idle timeout (`shared/ipc.ts`), so every arriving frame restarts it.
  chat: (c: IpcClient, text: string, onChunk: (env: Envelope) => void) =>
    c.request('chat.send', { text }, onChunk, CHAT_IDLE_TIMEOUT_MS),
  panic: (c: IpcClient) => c.request('security.panic', { origin: 'ui' }),
  streamStatus: (c: IpcClient) => c.request('stream.session.status', {}),
  dayToday: (c: IpcClient) => c.request('day.today', {}),
  dayReminderAdd: (c: IpcClient, text: string, dueAt: string) =>
    c.request('day.reminder.add', { text, due_at: dueAt }),
  dayReminderCancel: (c: IpcClient, id: string) => c.request('day.reminder.cancel', { id }),
  // -- local model setup (Settings -> Lokale KI) -------------------------------------------------
  localAiStatus: (c: IpcClient) => c.request('ai.setup.status', {}),
  /** A dry run: measure, recommend, ask Ollama. Downloads and writes nothing. */
  localAiCheck: (c: IpcClient) => c.request('ai.setup.check', {}),
  /** Starts a run in the core; the tile then polls `ai.setup.status`. */
  localAiStart: (c: IpcClient, installOllama: boolean) =>
    c.request('ai.setup.start', { install_ollama: installOllama }),
  // -- voice model download (Settings -> Stimme) ------------------------------------------------
  voiceModelStatus: (c: IpcClient) => c.request('voice.model.status', {}),
  /** Starts the download in the core (the click is the consent); the tile then polls `status`. */
  voiceModelDownload: (c: IpcClient) => c.request('voice.model.download', {}),
  voiceHearingStatus: (c: IpcClient) => c.request('voice.hearing.status', {}),
  voiceHearingDownload: (c: IpcClient) => c.request('voice.hearing.download', {}),
  profileList: (c: IpcClient) => c.request('memory.profile.list', {}),
  profileAdd: (c: IpcClient, text: string) => c.request('memory.profile.add', { text }),
  profileForget: (c: IpcClient, id: number) => c.request('memory.profile.forget', { id }),
  profileConfirm: (c: IpcClient, id: number) => c.request('memory.profile.confirm', { id }),
  funkenTop: (c: IpcClient, limit = 10) => c.request('stream.funken.top', { limit }),
  /** Whether an overlay credential exists - never the credential itself. */
  overlayStatus: (c: IpcClient) => c.request('stream.overlay.status', {}),
  /** Creates/updates the OBS browser source; the shell asks the user to confirm. */
  overlaySetup: (c: IpcClient) => c.request('stream.overlay.setup', {}),
  overlayRevoke: (c: IpcClient) => c.request('stream.overlay.revoke', {}),
  audioTrackSetup: (c: IpcClient, tracks: number[]) =>
    c.request('stream.audio_track.setup', { tracks }),
  remoteDevices: (c: IpcClient) => c.request('remote.devices.list', {}),
  remotePairStart: (c: IpcClient, name: string) => c.request('remote.pair.start', { name }),
  remoteUnpair: (c: IpcClient, deviceId: string) =>
    c.request('remote.unpair', { device_id: deviceId }),
  healthHistory: (c: IpcClient, limit = 50, component = '') =>
    c.request('health.history', { limit, component }),
  healthErrors: (c: IpcClient, limit = 30) => c.request('health.errors', { limit }),
  clipList: (c: IpcClient, status: string | null = null, limit = 50) =>
    c.request('clip.list', { status, limit }),
  clipTag: (c: IpcClient, clipId: string, tags: string[] | null, notes: string | null = null) =>
    c.request('clip.tag', { clip_id: clipId, tags, notes }),
  clipExport: (c: IpcClient, clipId: string) => c.request('clip.export', { clip_id: clipId }),

  // -- Zuhause (Home Assistant) ------------------------------------------------------------------
  homeStatus: (c: IpcClient) => c.request('home.status', {}),
  homeList: (c: IpcClient, area = '', domain = '') => c.request('home.list', { area, domain }),
  homeLight: (c: IpcClient, entityIds: string[], on: boolean) =>
    c.request('home.light', { entity_ids: entityIds, on }),
  homeSwitch: (c: IpcClient, entityIds: string[], on: boolean) =>
    c.request('home.switch', { entity_ids: entityIds, on }),
  homeScene: (c: IpcClient, entityId: string) => c.request('home.scene', { entity_id: entityId }),
  /** One sentence for the deterministic intent layer; no model is involved on a match. */
  homeCommand: (c: IpcClient, text: string) => c.request('home.command', { text }),
  /** The real connection test behind Settings -> Zuhause -> "Verbindung testen". */
  homeTest: (c: IpcClient) => c.request('home.test', {}),

  // -- presets ---------------------------------------------------------------------------------
  presetsList: (c: IpcClient) => c.request('presets.list', {}),
  viewsList: (c: IpcClient) => c.request('views.list', {}),
  viewsClear: (c: IpcClient) => c.request('views.clear', {}),
  /** Runs every step of one preset; the result says which step failed, if any. */
  presetsActivate: (c: IpcClient, preset: string) => c.request('presets.activate', { preset }),
  /** Starts one registered program on its own, through the same starter a step uses. */
  presetsTestAction: (c: IpcClient, action: string) =>
    c.request('presets.test_action', { action }),

  // -- editable settings (Settings page) ---------------------------------------------------------
  configGet: (c: IpcClient) => c.request('config.get', {}),
  configSet: (c: IpcClient, values: Record<string, unknown>, pin?: string) =>
    c.request('config.set', pin ? { values, pin } : { values }),
  secretsStatus: (c: IpcClient) => c.request('secrets.status', {}),
  /** `{configured}` — whether a secret change has to carry a PIN (#23). */
  pinStatus: (c: IpcClient) => c.request('security.pin.status', {}),
  /** An empty `newPin` removes the PIN; a change or removal carries the one in force. */
  pinSet: (c: IpcClient, currentPin: string, newPin: string) =>
    c.request('security.pin.set', { current_pin: currentPin, new_pin: newPin }),
  // The PIN is only ever a request field: it is passed in per call, sent when there is one, and
  // never stored anywhere in this UI. An empty string is no PIN at all, so it is not sent —
  // that way the core answers "PIN required" instead of "PIN wrong".
  secretSet: (c: IpcClient, name: string, value: string, pin = '') =>
    c.request('secrets.set', pin ? { name, value, pin } : { name, value }),
  secretDelete: (c: IpcClient, name: string, pin = '') =>
    c.request('secrets.delete', pin ? { name, pin } : { name }),
  twitchAuthStart: (c: IpcClient) => c.request('twitch.auth.start', {}),
  twitchAuthStatus: (c: IpcClient) => c.request('twitch.auth.status', {}),
  twitchAuthDisconnect: (c: IpcClient) => c.request('twitch.auth.disconnect', {}),
  personalityGet: (c: IpcClient) => c.request('personality.get', {}),
  personalitySet: (c: IpcClient, text: string) => c.request('personality.set', { text }),

  // -- devices in the home network (`nox.lan`) ---------------------------------------------------
  lanStatus: (c: IpcClient) => c.request('lan.status', {}),
  lanDevices: (c: IpcClient) => c.request('lan.devices.list', {}),
  /** `networks`: `lan.status`'s, when the person saw that all of them become home. */
  lanPairStart: (c: IpcClient, name: string, pin = '', networks = '') =>
    c.request('lan.pair.start', { name, ...(pin && { pin }), ...(networks && { confirmed_networks: networks }) }),
  lanUnpair: (c: IpcClient, deviceId: string, pin = '') =>
    c.request('lan.unpair', pin ? { device_id: deviceId, pin } : { device_id: deviceId }),
  // -- Nox-OS remote maintenance (`nox.noxos`) -----------------------------------------------------
  sshStatus: (c: IpcClient) => c.request('noxos.ssh.status', {}),
  /** Pasted public keys replace the stored ones (kept by the Pi's root helper, not by Nox). */
  // The maintenance passphrase, like the PIN, is passed per call and never kept in this UI.
  sshKeysSet: (c: IpcClient, keys: string, passphrase: string, pin = '') =>
    c.request('noxos.ssh.keys.set', { keys, passphrase, ...(pin ? { pin } : {}) }),
  /** `fingerprints`: the stored keys exactly as the owner saw and confirmed them. */
  sshEnable: (c: IpcClient, minutes: number, fingerprints: string[], passphrase: string, pin = '') =>
    c.request('noxos.ssh.enable', { minutes, fingerprints, passphrase, ...(pin ? { pin } : {}) }),
  /** Only during the first-boot setup; later with the old one (`sshPassphraseChange`). */
  sshPassphraseSet: (c: IpcClient, next: string, pin = '') =>
    c.request('noxos.ssh.passphrase.set', { new: next, ...(pin ? { pin } : {}) }),
  sshPassphraseChange: (c: IpcClient, old: string, next: string, pin = '') =>
    c.request('noxos.ssh.passphrase.change', { old, new: next, ...(pin ? { pin } : {}) }),
  sshDisable: (c: IpcClient, forgetKeys = false) =>
    c.request('noxos.ssh.disable', forgetKeys ? { forget_keys: true } : {}),
  // -- PCs, laptops and servers as nodes (`nox.node`) -------------------------------------------
  nodeList: (c: IpcClient) => c.request('node.list', {}),
  /** Computer-use sessions on paired PCs right now (`{sessions}`), for the header after a (re)connect. */
  nodeComputerStatus: (c: IpcClient) => c.request('node.computer.status', {}),
  /** Lift a stuck computer-use lock by hand: only on the computer Nox runs on, with the PIN. */
  nodeComputerRelease: (c: IpcClient, pin: string) => c.request('node.computer.release', { pin }),
  nodePairStart: (c: IpcClient, name: string, pin = '') =>
    c.request('node.pair.start', pin ? { name, pin } : { name }),
  nodeUnpair: (c: IpcClient, nodeId: string, pin = '') =>
    c.request('node.unpair', pin ? { device_id: nodeId, pin } : { device_id: nodeId }),
  /** Turn a group off here (`narrowed`), or give back one the device allows - never more. */
  nodeNarrow: (c: IpcClient, nodeId: string, group: string, narrowed: boolean, pin = '') =>
    c.request(
      'node.narrow',
      pin ? { node_id: nodeId, group, narrowed, pin } : { node_id: nodeId, group, narrowed },
    ),
  /** `device`: `auto`, `core`, `origin` or a node id. */
  nodeDefaultsSet: (c: IpcClient, group: string, device: string, pin = '') =>
    c.request('node.defaults.set', pin ? { group, device, pin } : { group, device }),
  /**
   * The answer to a permission prompt; `remember` is ignored by the core for a paired device, which
   * needs the PIN to allow anything at high or critical risk. An empty PIN is not sent.
   */
  permissionReply: (
    c: IpcClient,
    grantId: string,
    decision: 'allow' | 'deny',
    remember: boolean,
    pin = '',
  ) =>
    c.request(
      'security.permission.reply',
      pin
        ? { grant_id: grantId, decision, remember, pin }
        : { grant_id: grantId, decision, remember },
    ),
  /** The questions still open, for a dashboard that (re)connects while one waits. */
  permissionPending: (c: IpcClient) => c.request('security.permission.pending', {}),
  // -- recording consents (Settings page) -------------------------------------------------------
  /** `{consents: [...]}`, active ones only; `mic.record_long` looks these up by context. */
  consentList: (c: IpcClient) => c.request('consent.list', {}),
  /** Same PIN rule as `secretSet`: sent only when there is one, never stored here. */
  consentGrant: (c: IpcClient, grant: ConsentGrantRequest, pin = '') =>
    c.request(
      'consent.grant',
      pin
        ? { context: grant.context, who: grant.who, wording: grant.wording, pin }
        : { context: grant.context, who: grant.who, wording: grant.wording },
    ),
  /** Withdraws every active consent for `context`. No PIN: it can only make Nox stricter. */
  consentRevoke: (c: IpcClient, context: string) => c.request('consent.revoke', { context }),

  // -- Fähigkeiten: external MCP servers, learned skills, watchers --------------------------------
  mcpServers: (c: IpcClient) => c.request('mcp.servers.list', {}),
  // add / approve / enable bring a server up before they answer, and a start may take the core's
  // whole `mcp.start_timeout_s` (30 s by default) - well past the 10 s request default.
  /** Secret values never travel here: the page stores them first and sends `secret:` references. */
  mcpServerAdd: (c: IpcClient, payload: McpServerAddPayload, pin = '') =>
    c.request('mcp.servers.add', pin ? { ...payload, pin } : { ...payload }, undefined, MCP_START_TIMEOUT_MS),
  mcpServerApprove: (c: IpcClient, id: string, pin = '') =>
    c.request('mcp.servers.approve', pin ? { id, pin } : { id }, undefined, MCP_START_TIMEOUT_MS),
  mcpServerEnable: (c: IpcClient, id: string, enabled: boolean, pin = '') =>
    c.request('mcp.servers.enable', pin ? { id, enabled, pin } : { id, enabled }, undefined, MCP_START_TIMEOUT_MS),
  mcpServerRemove: (c: IpcClient, id: string) => c.request('mcp.servers.remove', { id }),
  skillsList: (c: IpcClient) => c.request('skills.list', {}),
  /** Same PIN rule as `secretSet`: an empty PIN is not sent, so the core can ask for one. */
  skillActivate: (c: IpcClient, id: string, pin = '') =>
    c.request('skills.activate', pin ? { id, pin } : { id }),
  skillDeactivate: (c: IpcClient, id: string) => c.request('skills.deactivate', { id }),
  skillForget: (c: IpcClient, id: string) => c.request('skills.forget', { id }),
  watchList: (c: IpcClient) => c.request('watch.list', {}),
  watchDelete: (c: IpcClient, id: string) => c.request('watch.delete', { id }),
};

/** The fields of one `consent.grant` request, already trimmed and validated by the caller. */
export interface ConsentGrantRequest {
  context: string;
  who: string;
  wording: string;
}
