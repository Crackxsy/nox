/**
 * The security PIN for one change the core's gate refused.
 *
 * `withPin(send)` sends the request as it is; only a PIN refusal opens the dialog, and `send` runs
 * again with the typed PIN. Dialog and copy are fetched then (`PinDialog`, `de.pin` / `en.pin`).
 */

import { type ReactNode, useCallback, useEffect, useRef, useState } from 'react';

import { type T, withPinCopy } from '../i18n';
import { type PinRefusal, pinRefusal } from '../model';
import type { PinDialogProps } from './PinDialog';
import { PinCancelled } from './pinCancelled';

interface Pending {
  send: PinDialogProps['send'];
  resolve: (value: unknown) => void;
  reject: (error: unknown) => void;
  /** What had focus when the change was started; it gets it back. */
  trigger: Element | null;
}

export interface PinGate {
  withPin: <R>(send: (pin: string) => Promise<R>, pin?: string) => Promise<R>;
  /** Render once, outside any `<form>`. */
  dialog: ReactNode;
}

export function usePinGate(t: T): PinGate {
  const pendingRef = useRef<Pending | null>(null);
  const mountedRef = useRef(true);
  const [asking, setAsking] = useState<{
    Dialog: typeof import('./PinDialog').PinDialog;
    refusal: PinRefusal;
  } | null>(null);

  const finish = useCallback((settle: (pending: Pending) => void) => {
    const pending = pendingRef.current;
    if (!pending) return;
    pendingRef.current = null;
    setAsking(null);
    settle(pending);
    // After the caller has re-enabled its button.
    window.setTimeout(() => {
      const target = pending.trigger;
      if (target instanceof HTMLElement && target.isConnected) target.focus();
    }, 0);
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      pendingRef.current?.reject(new PinCancelled());
      pendingRef.current = null;
    };
  }, []);

  const withPin = async <R,>(send: (pin: string) => Promise<R>, first = ''): Promise<R> => {
    const trigger = document.activeElement;
    try {
      return await send(first);
    } catch (e) {
      const why = pinRefusal(e);
      if (!why) throw e;
      const { PinDialog } = await withPinCopy(() => import('./PinDialog'));
      // No PIN typed here can answer these two: said by the caller, in this UI's words.
      if (why === 'set_first' || why === 'unchecked') {
        throw new Error(t(why === 'set_first' ? 'pingate_set_first' : 'pingate_unchecked'));
      }
      if (!mountedRef.current || pendingRef.current) throw new PinCancelled();
      return new Promise<R>((resolve, reject) => {
        pendingRef.current = { send, resolve: resolve as (value: unknown) => void, reject, trigger };
        setAsking({ Dialog: PinDialog, refusal: why });
      });
    }
  };

  const dialog = asking && (
    <asking.Dialog
      t={t}
      refusal={asking.refusal}
      send={(pin) => pendingRef.current!.send(pin)}
      onDone={(value) => finish((p) => p.resolve(value))}
      onFail={(error) => finish((p) => p.reject(error))}
      onCancel={() => finish((p) => p.reject(new PinCancelled()))}
    />
  );

  return { withPin, dialog };
}
