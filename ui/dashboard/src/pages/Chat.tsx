/**
 * Nox › Gespräch: `chat.send` with streamed display, in the 720 px reading column. Stream frames append
 * their delta live, the final response replaces the accumulated text with the authoritative
 * `AiResponse.text` and names the provider. Failures are shown as failures — no placeholder answer
 * is ever invented.
 *
 * Every turn stays an <article> with an <h3> byline (author, provider, degraded marker) and a <p>
 * bubble, so the structure screen readers and the e2e smoke test rely on is unchanged.
 *
 * Announcements: the transcript itself is `aria-live="off"`. A polite status region above it says
 * "Antwort vollständig." once per turn instead — otherwise a screen reader re-reads the whole
 * growing answer on every single delta.
 *
 * The transcript and the composer draft live in `App`, not here: a tab switch unmounts this
 * component, and losing a conversation to a stray click is not an acceptable way to lose it.
 */

import { type ReactNode, useEffect, useRef, useState } from 'react';

import { uuid } from '../../../shared/envelope';
import { errorText } from '../../../shared/errors';
import { IpcError } from '../../../shared/ipc';
import { type Key, type Lang, type T, providerByline } from '../i18n';
import { type Envelope, type IpcClient, api } from '../ipc';
import { type ChatMessage, type Provider, finalAnswer, providerName, streamDelta } from '../model';

export interface ChatPageProps {
  t: T;
  lang: Lang;
  client: IpcClient | null;
  /** For the byline: the provider list is the only place display names exist. */
  providers: Provider[] | null;
  messages: ChatMessage[];
  onMessages: (update: (list: ChatMessage[]) => ChatMessage[]) => void;
  draft: string;
  onDraft: (value: string) => void;
  /** Text sent from the command palette ("Nox fragen"); a new `seq` sends it once. */
  outbox?: { text: string; seq: number } | null;
  /** Nox is stopped: the field is locked and says why. */
  stopped?: boolean;
  /** Nox controls mouse and keyboard on a paired PC and this is a paired device: what is sent
   * from here counts as unchecked (the core treats it as untrusted content). */
  untrusted?: boolean;
  /** This browser runs on the PC Nox controls: the core refuses messages from here. */
  controlledHere?: boolean;
  /** The open permission question, at the place of the action (under the newest message). */
  inline?: ReactNode;
}

const EXAMPLES: Key[] = ['chat_example_1', 'chat_example_2', 'chat_example_3'];

/** A stop phrase the core understands in every language: it ends what runs and asks no model. */
const STOP_PHRASE = 'Stopp';

/** The core ended the answer on purpose (stop, or newer input): that is not a failure. */
const endedByStop = (e: unknown) => e instanceof IpcError && e.details.reason === 'stopped';

export function ChatPage({
  t,
  lang,
  client,
  providers,
  messages,
  onMessages,
  draft,
  onDraft,
  outbox = null,
  stopped = false,
  untrusted = false,
  controlledHere = false,
  inline = null,
}: ChatPageProps) {
  const [pending, setPending] = useState(false);
  const [announcement, setAnnouncement] = useState('');
  const [stopError, setStopError] = useState('');
  /** Answers the person stopped: nothing more of them is shown. */
  const stoppedIds = useRef(new Set<string>());
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const logRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  useEffect(() => {
    const el = logRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages]);

  const patch = (id: string, update: Partial<ChatMessage>) =>
    onMessages((list) => list.map((m) => (m.id === id ? { ...m, ...update } : m)));

  const send = async (text: string) => {
    if (!text || !client || pending) return;
    const answerId = `a-${uuid()}`;
    onMessages((list) => [
      ...list,
      {
        id: `u-${uuid()}`,
        role: 'user',
        text,
        streaming: false,
        provider: null,
        degraded: false,
        error: null,
        tools: [],
      },
      {
        id: answerId,
        role: 'nox',
        text: '',
        streaming: true,
        provider: null,
        degraded: false,
        error: null,
        tools: [],
      },
    ]);
    onDraft('');
    setPending(true);
    setAnnouncement('');
    setStopError('');
    let streamed = '';
    try {
      const result = await api.chat(client, text, (env: Envelope) => {
        if (stoppedIds.current.has(answerId)) return;
        streamed += streamDelta(env.payload);
        patch(answerId, { text: streamed });
      });
      const final = finalAnswer(result);
      patch(answerId, {
        // The final AiResponse wins; the stream is only a preview of it.
        text: final.text ?? streamed,
        streaming: false,
        provider: final.provider,
        degraded: final.degraded,
        tools: final.tools,
        // It finished before the stop reached it: this is the whole answer.
        stopped: false,
        error: final.text === null && streamed === '' ? t('chat_failed') : null,
      });
      setAnnouncement(t('chat_answered'));
    } catch (e) {
      if (stoppedIds.current.has(answerId) || endedByStop(e)) {
        patch(answerId, { streaming: false, stopped: true });
        setAnnouncement(t('chat_stopped'));
      } else {
        patch(answerId, { streaming: false, text: streamed, error: errorText(t('chat_failed'), e) });
        setAnnouncement(t('chat_failed'));
      }
    } finally {
      setPending(false);
      inputRef.current?.focus();
    }
  };

  // From the transcript too: an answer keeps streaming while another tab is shown.
  const busy = pending || messages.some((m) => m.streaming);

  const stop = async () => {
    if (!client) return;
    const open = messages.filter((m) => m.streaming).map((m) => m.id);
    for (const id of open) {
      stoppedIds.current.add(id);
      patch(id, { stopped: true });
    }
    setStopError('');
    try {
      await api.chat(client, STOP_PHRASE, () => undefined);
    } catch (e) {
      // It still runs: show it again and say so.
      for (const id of open) {
        stoppedIds.current.delete(id);
        patch(id, { stopped: false });
      }
      setStopError(errorText(t('chat_stop_failed'), e));
    }
  };

  const sentSeq = useRef<number | null>(null);
  const sendRef = useRef(send);
  useEffect(() => {
    sendRef.current = send;
  });
  useEffect(() => {
    if (!outbox || outbox.seq === sentSeq.current || !client) return;
    sentSeq.current = outbox.seq;
    void sendRef.current(outbox.text);
  }, [outbox, client]);

  const disabled = client === null || stopped;

  return (
    <div className="talk">
      <div className="talk-tools">
        <button
          type="button"
          className="btn btn--sm btn--plain"
          onClick={() => {
            if (window.confirm(t('chat_clear_confirm'))) onMessages(() => []);
          }}
          disabled={messages.length === 0 || pending}
        >
          {t('chat_clear')}
        </button>
      </div>
      <div className="chat">
        <p role="status" aria-live="polite" className="sr-only">
          {announcement}
        </p>
        <div
          ref={logRef}
          role="log"
          aria-live="off"
          aria-label={t('chat_title')}
          className="chat-log"
        >
          {messages.length === 0 && (
            <div className="chat-empty">
              <p className="muted">{t('chat_empty')}</p>
              <div className="chat-examples">
                {EXAMPLES.map((key) => (
                  <button
                    key={key}
                    type="button"
                    className="chip"
                    disabled={disabled || pending}
                    onClick={() => void send(t(key))}
                  >
                    {t(key)}
                  </button>
                ))}
              </div>
            </div>
          )}
          {messages.map((m) => (
            <article key={m.id} className={`msg ${m.role === 'user' ? 'msg--user' : 'msg--nox'}`}>
              <h3 className="msg-meta">
                {m.role === 'user' ? t('chat_you') : t('chat_nox')}
                {m.streaming && !m.stopped && <span> · {t('chat_sending')}</span>}
                {m.stopped && <span> · {t('chat_stopped')}</span>}
                {m.provider && (
                  <span>
                    {' '}
                    · {providerByline(t, lang, m.provider, providerName(providers, m.provider))}
                    {m.degraded ? ` (${t('chat_degraded')})` : ''}
                  </span>
                )}
              </h3>
              <p className="msg-text">{m.text}</p>
              {m.tools.length > 0 && (
                <p className="msg-tools">
                  {t('chat_tools_used')}: {m.tools.join(', ')}
                </p>
              )}
              {m.error && (
                <p role="alert" className="msg-error">
                  {m.error}
                </p>
              )}
            </article>
          ))}
        </div>
        {inline}
        {stopError && (
          <p role="alert" className="msg-error">
            {stopError}
          </p>
        )}

        <form
          onSubmit={(e) => {
            e.preventDefault();
            void send(draft.trim());
          }}
        >
          <label htmlFor="chat-input" className="sr-only">
            {t('chat_input_label')}
          </label>
          <div className="composer">
            <textarea
              id="chat-input"
              ref={inputRef}
              rows={2}
              maxLength={16000}
              value={draft}
              disabled={disabled}
              placeholder={stopped ? t('ux_input_stopped_short') : t('ux_composer_placeholder')}
              aria-describedby="chat-hint"
              aria-keyshortcuts="Control+Enter"
              className="textarea textarea--fixed"
              onChange={(e) => onDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                  e.preventDefault();
                  void send(draft.trim());
                } else if (e.key === 'Escape' && busy) {
                  e.preventDefault();
                  void stop();
                }
              }}
            />
            <div className="composer-row">
              <span id="chat-hint" className="hint">
                {stopped
                  ? t('ux_input_stopped')
                  : controlledHere
                    ? t('chat_controlled_here')
                    : untrusted
                      ? t('chat_unchecked_node')
                      : t('chat_hint')}
              </span>
              {/* Two elements, not one that changes its type: a click must never submit by accident. */}
              {busy ? (
                <button
                  key="stop"
                  type="button"
                  className="btn"
                  disabled={client === null}
                  onClick={(e) => {
                    if (e.detail < 2) void stop(); // not the second half of a double click on "send"
                  }}
                >
                  {t('chat_stop')}
                </button>
              ) : (
                <button key="send" type="submit" className="btn" disabled={disabled || draft.trim() === ''}>
                  {t('chat_send')}
                </button>
              )}
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
