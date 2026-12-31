/**
 * Geräte › Zuhause: the rooms of the house. Its own file so the start bundle carries only what
 * Heute needs of `Home.tsx`; the rooms come with the Geräte area.
 */

import type { Lang, T } from '../i18n';
import type { IpcClient } from '../ipc';
import { type DashboardState, byArea } from '../model';
import { EntityRow, type HomeController } from './Home';

export interface HomeRoomsProps {
  t: T;
  lang: Lang;
  state: DashboardState;
  client: IpcClient | null;
  home: HomeController;
  /** Takes the user to Settings › Zuhause, where the host and the token live. */
  onOpenSettings: () => void;
}

/** Geräte › Zuhause: every room with its devices, or what to do when Home Assistant is not there. */
export function HomeRooms({ t, state, client, home, onOpenSettings }: HomeRoomsProps) {
  const disabled = client === null;
  const rooms = byArea(state.home);
  const { blocked } = home;

  if (blocked) {
    return (
      <div className="empty">
        <div className="grow">
          <p className="row-t">{blocked.title}</p>
          <p className="muted">{blocked.body}</p>
          {blocked.detail && <p className="hint break detail-sub">{blocked.detail}</p>}
        </div>
        <button type="button" className="btn btn--sm" onClick={onOpenSettings}>
          {t('home_open_settings')}
        </button>
      </div>
    );
  }

  if (state.home.connected === false) {
    return (
      <div className="empty">
        <div className="grow">
          <p className="row-t">{t('home_disconnected')}</p>
          <p className="muted">
            {state.home.tokenPresent === false ? t('home_no_token') : t('home_disconnected_hint')}
          </p>
          {state.home.reason && <p className="hint break detail-sub">{state.home.reason}</p>}
          <dl className="facts">
            <dt>{t('setting_home_host')}</dt>
            <dd className="break">
              {state.home.host ? `${state.home.host}:${state.home.port ?? ''}` : t('home_state_unknown')}
            </dd>
          </dl>
        </div>
        <div className="btns">
          <button type="button" className="btn btn--sm" onClick={onOpenSettings}>
            {t('home_open_settings')}
          </button>
          <button type="button" className="btn btn--sm btn--plain" onClick={home.refresh} disabled={disabled}>
            {home.loading ? t('home_loading') : t('home_refresh')}
          </button>
        </div>
      </div>
    );
  }

  return (
    <>
      {/*
        Three different sentences, because "no rooms on screen" has three different causes:
        nothing has been fetched yet, Home Assistant really has nothing Nox may touch, or the
        list is there and this is just its description.
      */}
      <div className="sec-h">
        <p className="lede">
          {rooms.length > 0 ? t('home_hint') : state.home.loaded ? t('home_empty') : t('home_loading')}
        </p>
        <button type="button" className="btn btn--sm btn--plain" onClick={home.refresh} disabled={disabled}>
          {home.loading ? t('home_loading') : t('home_refresh')}
        </button>
      </div>
      {!state.home.areasAvailable && state.home.loaded && <p className="hint">{t('home_areas_unknown')}</p>}
      {rooms.map(({ area, entities }) => {
        const id = `home-area-${area ? area.replace(/[^a-zA-Z0-9]+/g, '-') : 'none'}`;
        return (
          <section key={area || 'home-no-area'} className="sub" aria-labelledby={id}>
            <h4 id={id} className="sub-h">
              {area || t('home_no_area')}
            </h4>
            <ul className="list list--rows">
              {entities.map((entity) => (
                <EntityRow key={entity.entityId} t={t} entity={entity} home={home} disabled={disabled} />
              ))}
            </ul>
          </section>
        );
      })}
      <p className="hint">{t('home_locks_note')}</p>
    </>
  );
}
