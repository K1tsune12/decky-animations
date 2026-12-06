// When the system wakes, Steam plays the boot video again in a modal overlay over
// the home screen. Themes that keep a footer visible (DellyFooter) give every
// home-screen modal a bottom margin, which cut that video short: a bar of Steam
// showed under it and the picture was framed for the smaller box. This keeps the
// modals that hold a boot or suspend video full-screen; other modals keep the
// theme's margin.

const STYLE_ID = 'decky-animations-movie-frame';
const CSS = '.ModalOverlayContent:has(video[src*="uioverrides/movies/"]) { margin: 0 !important; }';
// the Big Picture window can be created after the plugin loads, or recreated
const CHECK_MS = 5000;

let timer: ReturnType<typeof setInterval> | undefined;

function mainDocument(): Document | undefined {
  return (window as any).SteamUIStore?.WindowStore?.MainWindowInstance?.BrowserWindow?.document;
}

function ensureStyle(): void {
  try {
    const doc = mainDocument();
    if (!doc?.head || doc.getElementById(STYLE_ID)) return;
    const style = doc.createElement('style');
    style.id = STYLE_ID;
    style.textContent = CSS;
    doc.head.appendChild(style);
  } catch {
    // the window is closing; the next check tries again
  }
}

export function startMovieFrame(): void {
  stopMovieFrame();
  ensureStyle();
  timer = setInterval(ensureStyle, CHECK_MS);
}

export function stopMovieFrame(): void {
  if (timer !== undefined) clearInterval(timer);
  timer = undefined;
  try {
    mainDocument()?.getElementById(STYLE_ID)?.remove();
  } catch {
    // nothing to remove
  }
}
