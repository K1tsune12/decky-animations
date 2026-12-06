// Watches the screensaver's active state while the plugin is loaded:
//
// - Turns the panel off after the last play of a screensaver (or a full pass
//   of the rotation) and back on as soon as the screensaver closes (any input
//   dismisses it). The screensaver page runs in an isolated browser view, so
//   it can't tell us when it finished; we time the plays from the file's
//   exact duration.
// - Works around a SteamUI bug: when the idle timer starts the screensaver
//   while the Quick Access or main menu is open, Steam hides the menu, gives
//   up on the screensaver ~0.5 s later and brings the menu back. Steam's own
//   NotifyActiveStateChanged lets us react within that window: close the menus
//   and re-start it as a forced screensaver, which only real input ends.
// - Stays out of the way around suspend: no re-forcing while the Deck goes to
//   sleep (a forced screensaver would survive it), and no screensaver right
//   after waking up.
// - Once the screensaver has finished (black or display off) the screen looks
//   off, so the power button wakes it instead of suspending; idle suspend
//   still goes through.

import { classicFolder } from './classics';
import { getClientSettings } from './clientSettings';
import { log } from './debug';
import { getState, setDisplayPower } from './backend';
import {
  folderFromId,
  holdSuspendFor,
  interceptSuspend,
  isScreensaverActive,
  onScreensaverActiveChanged,
  previewScreensaver,
  setPanelPower,
  stopScreensaver,
} from './steam';

const POLL_MS = 5000; // notifications do the work; this is only a safety net
const MENU_POLL_MS = 500;
const MENU_RECENT_MS = 1100; // menu counts as "open at activation" if seen this recently
const REFORCE_DELAY_MS = 150;
const BOUNCE_MS = 1000; // deactivated this soon after activating = Steam gave up, not the user
const REFORCE_WINDOW_MS = 10000;
const REFORCE_MAX = 2;
const MARGIN_MS = 1500; // fade-out + seek slack
const RESUME_GRACE_MS = 8000; // no screensaver this soon after waking up
const SLEEP_GAP_MS = 20000; // a timer this late means the Deck was asleep
const IDLE_SUSPEND_SLACK_MS = 5000; // a suspend this close to the idle timeout is the idle timer
const SUSPEND_VIDEO_SLACK_MS = 250; // the panel fades out a moment after Steam's wait ends
const SUSPEND_VIDEO_MAX_MS = 5000; // never hold a suspend longer than this

let pollTimer: number | undefined;
let menuTimer: number | undefined;
let offTimer: number | undefined;
let stopNotify: (() => void) | undefined;
let wasActive = false;
let displayOff = false;
let finished = false; // played to the end: black screen or display off
let currentId = '';
let menuSeenAt = 0;
let activatedAt = 0;
let reforces: number[] = [];
let suspending = false;
let resumedAt = 0;
let lastTick = Date.now();
let stopSuspendHooks: (() => void) | undefined;
let stopIntercept: (() => void) | undefined;

/** Keep the watcher aware of the active screensaver (fed from client settings). */
export function setCurrentScreensaverId(id: string): void {
  currentId = id;
}

let previewing = false;

/** A preview started by the user is on (or just ended): it is not an idle
 *  screensaver, so no re-forcing when it starts under a menu or ends quickly,
 *  and no display-off timer. */
export function setPreviewing(on: boolean): void {
  previewing = on;
  if (on) {
    window.clearTimeout(offTimer);
    offTimer = undefined;
    finished = false;
    reforces = [];
  }
}

function menuStore(): any {
  return (window as any).SteamUIStore?.WindowStore?.MainWindowInstance?.MenuStore;
}

const PER_ITEM_MS = 600; // start-up latency of each shuffle item
const PAGE_FADE_MS = 3500; // common.js fade to black

const playMs = (seconds: number, boomerang: boolean) => seconds * (boomerang ? 2 : 1) * 1000;

/** When the screensaver finishes: after the plays of a single video, or after
 *  one full pass of the Shuffle list (random order, but the total is fixed). */
function plannedEndMs(): number | null {
  const { playback, installed, shuffle, shuffleFolder, classics, classicOptions } = getState();
  const folder = folderFromId(currentId);

  // classics and clocks never end by themselves; the page fades to black
  // after pageMinutes (see common.js), and the display can follow
  const classic = classics.find((c) => classicFolder(c) === folder);
  if (classic) return playback.pageMinutes ? playback.pageMinutes * 60000 + PAGE_FADE_MS : null;

  if (!playback.limit) return null;

  if (folder === shuffleFolder) {
    const videos = installed.filter((e) => e.screensaver && !e.disabled && e.shuffleInclude !== false);
    const pageCount = classics.filter((c) => classicOptions[c]?.shuffleInclude && !classicOptions[c]?.disabled).length;
    if (!videos.length && !pageCount) return null;
    const one = videos.length + pageCount === 1;
    const total =
      videos.reduce(
        (sum, e) => sum + shuffle.playsPerVideo * playMs(e.videoDuration || e.duration || 0, shuffle.boomerang || e.boomerang),
        0,
      ) +
      pageCount * shuffle.classicSeconds * 1000 +
      (one ? 0 : (videos.length + pageCount) * PER_ITEM_MS);
    return total + MARGIN_MS;
  }

  const entry = installed.find((e) => e.folder === folder);
  const seconds = entry ? entry.videoDuration || entry.duration : 0;
  if (!entry || !seconds) return null;
  return playback.plays * playMs(seconds, entry.boomerang) + MARGIN_MS;
}

/** Panel off/on: gamescope switches the display itself off; the backend's
 *  backlight route is only a fallback (it can only darken the panel). */
function onFinished(): void {
  finished = true;
  if (getState().playback.after === 'off') void setDisplay(false);
}

/** Smallest enabled value (0 = none); a TV box only uses the plugged-in ones,
 *  since leftover battery values (e.g. copied from a Deck) never apply there. */
function minEnabled(battery: number | undefined, ac: number | undefined): number {
  const values = (getState().device.kind === 'tv' ? [ac ?? 0] : [battery ?? 0, ac ?? 0]).filter((v) => v > 0);
  return values.length ? Math.min(...values) : 0;
}

/** Seconds of idle before Steam suspends by itself (0 = never). */
function idleSuspendSec(): number {
  const s = getClientSettings();
  return minEnabled(s?.idleSuspendBatterySec, s?.idleSuspendAcSec);
}

/** Power button while the screensaver looks like a dark screen: wake it up. */
function onSuspendRequest(): boolean {
  if (!finished || suspending || !wasActive) return false;
  const s = getClientSettings();
  const suspendSec = idleSuspendSec();
  if (suspendSec) {
    const ssSec = Math.min(minEnabled(s?.idleScreensaverBatterySec, s?.idleScreensaverAcSec) || suspendSec, suspendSec);
    // the screensaver started ssSec into the idle time; Steam's own timer is due now
    if (Date.now() - activatedAt >= (suspendSec - ssSec) * 1000 - IDLE_SUSPEND_SLACK_MS) return false;
  }
  finished = false;
  if (displayOff) void setDisplay(true);
  void stopScreensaver().catch(() => {});
  return true;
}

async function setDisplay(on: boolean): Promise<void> {
  const viaGamescope = await setPanelPower(on).catch(() => false);
  // gamescope did it: the state is settled even if the backlight cleanup below
  // fails (a TV or monitor has no backlight at all), so the 5 s poll doesn't
  // keep switching the display on forever
  if (viaGamescope) displayOff = !on;
  try {
    // on "on" also undo a backlight change (fallback, or an older version)
    if (!viaGamescope || on) await setDisplayPower(on);
    displayOff = !on;
  } catch (err) {
    if (!viaGamescope) console.warn('[decky-animations] display power change failed', err);
  }
}

/** Restart the screensaver as a forced one (only real input ends that kind). */
function reforce(): void {
  log('screensaver: reforce');
  const now = Date.now();
  reforces = reforces.filter((t) => now - t < REFORCE_WINDOW_MS);
  if (reforces.length >= REFORCE_MAX) return; // something else keeps ending it: don't fight
  reforces.push(now);
  menuStore()?.CloseSideMenus?.();
  window.setTimeout(() => void previewScreensaver().catch(() => {}), REFORCE_DELAY_MS);
}

const justWoke = () => Date.now() - resumedAt < RESUME_GRACE_MS;

/** Let Steam play the chosen suspend video to the end before it suspends
 *  (it waits ~0.9 s on its own). Steam's default video is left alone. */
function holdForSuspendVideo(): void {
  const { movies, installed } = getState();
  if (!movies.suspend) return;
  const entry = installed.find((e) => e.id === movies.suspend);
  const seconds = entry ? entry.videoDuration || entry.duration || 0 : 0;
  if (seconds > 0) holdSuspendFor(Math.min(Math.round(seconds * 1000) + SUSPEND_VIDEO_SLACK_MS, SUSPEND_VIDEO_MAX_MS));
}

function onSuspend(): void {
  // Steam may reset its wait while preparing: ours runs after its own handler
  holdForSuspendVideo();
  if (suspending) return;
  suspending = true;
  window.clearTimeout(offTimer);
  offTimer = undefined;
  finished = false;
  if (wasActive) void stopScreensaver().catch(() => {});
}

function onResume(): void {
  suspending = false;
  resumedAt = Date.now();
  reforces = [];
  if (displayOff) void setDisplay(true);
  // a screensaver left over from before the suspend (or started by the idle
  // timer counting the time asleep) shouldn't be the first thing you see
  void isScreensaverActive()
    .then((active) => (active ? stopScreensaver() : undefined))
    .catch(() => {});
}

function onActiveChange(active: boolean): void {
  if (active !== wasActive) log('screensaver', active ? 'active' : 'inactive', { previewing, suspending, currentId });
  if (suspending || (active && justWoke())) {
    if (active && !suspending) void stopScreensaver().catch(() => {});
    wasActive = active;
    return;
  }
  if (previewing) {
    if (!active && displayOff) void setDisplay(true);
    wasActive = active;
    return;
  }
  if (active && !wasActive) {
    activatedAt = Date.now();
    if (Date.now() - menuSeenAt < MENU_RECENT_MS) {
      menuSeenAt = 0;
      reforce();
    }
    window.clearTimeout(offTimer);
    finished = false;
    const ms = plannedEndMs();
    if (ms !== null) offTimer = window.setTimeout(onFinished, ms);
  } else if (!active && wasActive) {
    window.clearTimeout(offTimer);
    offTimer = undefined;
    finished = false;
    // Steam sometimes drops an idle-started screensaver right away (a menu or
    // overlay grabbing focus); after a minute idle that's not the user
    if (Date.now() - activatedAt < BOUNCE_MS) reforce();
  }
  if (!active && displayOff) void setDisplay(true);
  wasActive = active;
}

async function poll(): Promise<void> {
  const now = Date.now();
  if (now - lastTick > SLEEP_GAP_MS) onResume(); // fallback if the resume event was missed
  lastTick = now;
  try {
    onActiveChange(await isScreensaverActive());
  } catch {
    // keep the last known state
  }
}

function registerSuspendHooks(): () => void {
  const user = (window as any).SteamClient?.User;
  const handles = [
    user?.RegisterForPrepareForSystemSuspendProgress?.(() => onSuspend()),
    user?.RegisterForResumeSuspendedGamesProgress?.(() => onResume()),
  ];
  return () => handles.forEach((h) => h?.unregister?.());
}

export function startScreenOffWatcher(): void {
  stopNotify = onScreensaverActiveChanged(onActiveChange);
  try {
    stopSuspendHooks = registerSuspendHooks();
  } catch (err) {
    console.warn('[decky-animations] suspend hooks unavailable', err);
  }
  try {
    stopIntercept = interceptSuspend(onSuspendRequest, holdForSuspendVideo);
  } catch (err) {
    console.warn('[decky-animations] power button handling unavailable', err);
  }
  menuTimer = window.setInterval(() => {
    if (menuStore()?.IsAnySideMenuVisible?.()) menuSeenAt = Date.now();
  }, MENU_POLL_MS);
  // fallback (and retry for a failed "display on") in case a notification is missed
  pollTimer = window.setInterval(() => void poll(), POLL_MS);
}

export function stopScreenOffWatcher(): void {
  stopNotify?.();
  stopSuspendHooks?.();
  stopIntercept?.();
  window.clearInterval(menuTimer);
  window.clearInterval(pollTimer);
  window.clearTimeout(offTimer);
  if (displayOff) void setDisplay(true);
}
