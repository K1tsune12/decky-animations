// On a TV, the display is not showing the picture yet when Steam's boot video
// starts on the first start of a system boot: on the PS5 the start of the video
// played to a dark screen (its sound only), and how much was lost varied from
// boot to boot. So, where the kernel reports the HDMI link (the PS5), this holds
// the boot video at its start, looping its black, silent lead-in, and then
// plays it from the beginning. Holding 12 to 15 s after the video starts showed
// it whole; the kernel's "FRL link up" arrives even later (a second mode switch
// that did not blank the picture), so it only ends the hold early when it comes
// first. Without a lead-in the hold can only pause the video, which seemed to
// delay that switch. Steam ends the boot video when it finishes, or 30 s after
// its window opens, so the hold is shortened for long videos.

import { call } from '@decky/api';

const FIND_MS = 20000; // the plugin can load before Steam's window and video exist
const HOLD_MS = 15000;
const STEAM_LIMIT_S = 28; // Steam's 30 s, less a margin
const REWIND_MARGIN_S = 0.5; // back to 0 this long before the lead-in ends
const TICK_MS = 150;

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function log(message: string): void {
  call<[string], boolean>('log_frontend', `boot hold: ${message}`).catch(() => {});
}

function bootVideos(): HTMLVideoElement[] {
  const doc: Document | undefined = (window as any).SteamUIStore?.WindowStore?.MainWindowInstance?.BrowserWindow?.document;
  if (!doc) return [];
  return Array.from(doc.querySelectorAll('video')).filter((v) => {
    const src = v.currentSrc || v.src || '';
    return src.includes('/uioverrides/movies/') && !src.includes('suspend');
  });
}

let cancelled = false;

export async function startBootHold(): Promise<void> {
  cancelled = false;
  let hold = false;
  let leadSec = 0;
  try {
    ({ hold, leadSec = 0 } = await call<[], { hold: boolean; leadSec?: number }>('boot_video_hold'));
  } catch {
    return;
  }
  if (!hold) return;

  const start = Date.now();
  let videos: HTMLVideoElement[] = [];
  while (!cancelled && Date.now() - start < FIND_MS) {
    videos = bootVideos();
    if (videos.length) break;
    await sleep(100);
  }
  if (!videos.length) {
    log('no boot video found');
    return;
  }
  log(`video found after ${Date.now() - start} ms at ${videos[0].currentTime.toFixed(2)} s`);

  const loop = leadSec > REWIND_MARGIN_S + 0.5;
  const held = new Set<HTMLVideoElement>();
  const keepPaused = (e: Event) => (e.target as HTMLVideoElement).pause();
  const holdAll = () => {
    for (const v of bootVideos()) {
      if (!held.has(v)) {
        held.add(v);
        if (!loop) {
          v.addEventListener('play', keepPaused);
          v.pause();
        }
        v.currentTime = 0;
      } else if (loop && v.currentTime > leadSec - REWIND_MARGIN_S) {
        v.currentTime = 0;
      }
    }
  };
  // the rewind must not wait for the backend's answer
  const rewind = loop ? setInterval(holdAll, 100) : undefined;

  // what is left of Steam's limit once the whole video has played
  const spareMs = (STEAM_LIMIT_S - videos[0].currentTime - (videos[0].duration || 0)) * 1000;
  const holdMs = Math.max(0, Math.min(HOLD_MS, Number.isFinite(spareMs) ? spareMs : HOLD_MS));
  const holdStart = Date.now();
  let up = false;
  while (!cancelled && Date.now() - holdStart < holdMs) {
    holdAll();
    try {
      up = await call<[], boolean>('hdmi_link_up');
    } catch {
      up = true;
    }
    if (up) break;
    await sleep(TICK_MS);
  }
  if (rewind !== undefined) clearInterval(rewind);
  for (const v of held) {
    v.removeEventListener('play', keepPaused);
    if (!v.isConnected) continue;
    v.currentTime = 0;
    v.play().catch(() => {});
  }
  log(`released after ${Date.now() - holdStart} ms (${up ? 'link up' : `held ${holdMs} ms`}, ${loop ? 'looped the lead-in' : 'paused'})`);
}

export function stopBootHold(): void {
  cancelled = true;
}
