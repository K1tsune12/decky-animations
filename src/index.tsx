import { definePlugin, routerHook } from '@decky/api';
import {
  ButtonItem,
  DialogButton,
  DropdownItem,
  Focusable,
  Navigation,
  PanelSection,
  PanelSectionRow,
  ToggleField,
  staticClasses,
} from '@decky/ui';
import { useEffect } from 'react';
import { FaFilm, FaPhotoVideo } from 'react-icons/fa';

import { fitsSlot, toast, useScreensaverChoices } from './actions';
import { getState, refreshState, setLocale, setMovie, setMovieOptions, setOptions, shuffleMovies, useBackendState } from './backend';
import { startClientSettings, stopClientSettings } from './clientSettings';
import { getLocale, initLanguage, t, useLanguage } from './i18n';
import { MANAGER_ROUTE, ManagerPage, openManager } from './ManagerPage';
import { setRotation } from './SettingsPanel';
import { startAutoRandomize, stopAutoRandomize } from './autoRandomize';
import { startBootHold, stopBootHold } from './bootHold';
import { startMovieFrame, stopMovieFrame } from './movieFrame';
import { startScreenOffWatcher, stopScreenOffWatcher } from './screenOff';
import { UpdateCheckButton } from './updateCheck';
import { previewScreensaver } from './steam';
import { MOVIE_FITS, MOVIE_SLOTS, MovieFit, PLUGIN_NAME } from './types';

const DEFAULT_MOVIE = '__steam__';
const REPO = 'K1tsune12/decky-animations';

function QuickPanel() {
  const lang = useLanguage();
  const state = useBackendState();
  const { options, selected, choose, activeFolder } = useScreensaverChoices();

  useEffect(() => {
    refreshState().catch(() => {});
  }, []);

  const activeEntry = state.installed.find((e) => e.folder === activeFolder);
  const rotating = state.shuffle.enabled && activeFolder === state.shuffleFolder;
  const fail = (err: unknown) => toast(String((err as Error)?.message ?? err));

  return (
    <>
      {state.removedOldInstalls.length > 0 && (
        <PanelSection>
          <PanelSectionRow>
            <div style={{ fontSize: '12px', lineHeight: 1.4, color: '#ffc04d' }}>⚠️ {t('qam.restartDecky')}</div>
          </PanelSectionRow>
        </PanelSection>
      )}
      <PanelSection title={t('qam.screensaver')}>
        <PanelSectionRow>
          <DropdownItem
            label={t('qam.active')}
            strDefaultLabel={t('qam.choose')}
            rgOptions={options}
            selectedOption={selected}
            onChange={(o) => void choose(o.data as string)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ToggleField
            label={t('settings.shuffleToggle')}
            checked={rotating}
            onChange={(v) => setRotation(v, state.shuffleFolder).catch(fail)}
          />
        </PanelSectionRow>
        {activeEntry && (
          <PanelSectionRow>
            <ToggleField
              label={t('common.boomerang')}
              description={t('common.boomerangDesc')}
              checked={activeEntry.boomerang}
              onChange={(v) => setOptions(activeEntry.id, { boomerang: v }).catch(fail)}
            />
          </PanelSectionRow>
        )}
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            onClick={() => {
              Navigation.CloseSideMenus();
              setTimeout(() => void previewScreensaver(), 400);
            }}
          >
            {t('qam.preview')}
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title={t('qam.movies')}>
        {MOVIE_SLOTS.map((slot) => (
          <PanelSectionRow key={slot}>
            <DropdownItem
              label={t(`slotLong.${slot}`).split(' (')[0]}
              rgOptions={[
                { data: DEFAULT_MOVIE, label: t('movies.default') },
                ...state.installed
                  .filter((e) => fitsSlot(e, slot) && !e.disabled)
                  .sort((a, b) => a.title.localeCompare(b.title))
                  .map((e) => ({ data: e.id, label: e.title })),
              ]}
              selectedOption={state.movies[slot] || DEFAULT_MOVIE}
              onChange={(o) => setMovie(slot, o.data === DEFAULT_MOVIE ? '' : (o.data as string)).catch(fail)}
            />
          </PanelSectionRow>
        ))}
        <PanelSectionRow>
          <DropdownItem
            label={t('movies.fitShort')}
            description={t(state.device.kind === 'tv' ? 'movies.fitDescTv' : 'movies.fitDesc')}
            rgOptions={MOVIE_FITS.map((f) => ({ data: f, label: t(`movies.fit.${f}`) }))}
            selectedOption={state.movies.fit ?? 'original'}
            onChange={(o) =>
              setMovieOptions({ fit: o.data as MovieFit })
                .then(() => toast(t('movies.fitApplied')))
                .catch(fail)
            }
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            onClick={() =>
              shuffleMovies()
                .then(() => toast(t('movies.shuffled')))
                .catch(fail)
            }
          >
            {t('movies.shuffleNow')}
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      {/* the library has its own button in the title bar */}
      <PanelSection>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={() => openManager('boot')}>
            {t('qam.browseMovies')}
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={() => openManager('clocks')}>
            {t('qam.browseSs')}
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={() => openManager('rotation')}>
            {t('tab.rotation')}
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={() => openManager('settings')}>
            {t('qam.settings')}
          </ButtonItem>
        </PanelSectionRow>
        <UpdateCheckButton repo={REPO} pluginName={PLUGIN_NAME} lang={lang} />
      </PanelSection>
    </>
  );
}

export default definePlugin(() => {
  // first, so it catches Steam's boot video as early as it can
  void startBootHold();
  routerHook.addRoute(MANAGER_ROUTE, ManagerPage);
  // the clocks' date line follows the UI language
  initLanguage()
    .then(() => setLocale(getLocale()))
    .catch(() => {});
  startClientSettings();
  refreshState()
    .then(() => {
      // this version replaced an install under the old name (see _remove_old_installs)
      if (getState().removedOldInstalls.length) toast(t('toast.oldRemoved'));
    })
    .catch(() => {});
  startScreenOffWatcher();
  startAutoRandomize();
  startMovieFrame();

  return {
    name: PLUGIN_NAME,
    // title with a shortcut to the library on the right, like CSS Loader's header buttons
    titleView: (
      <Focusable
        className={staticClasses.Title}
        style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', width: '100%', padding: 0 }}
      >
        <div>{PLUGIN_NAME}</div>
        <DialogButton
          style={{ height: '28px', width: '40px', minWidth: 0, padding: '0', display: 'flex', alignItems: 'center', justifyContent: 'center' }}
          onClick={() => openManager('library')}
        >
          <FaPhotoVideo />
        </DialogButton>
      </Focusable>
    ),
    content: <QuickPanel />,
    icon: <FaFilm />,
    onDismount() {
      stopScreenOffWatcher();
      stopAutoRandomize();
      stopMovieFrame();
      stopBootHold();
      stopClientSettings();
      routerHook.removeRoute(MANAGER_ROUTE);
    },
  };
});
