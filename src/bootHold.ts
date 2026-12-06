// On a TV, the first picture of a boot switches the display mode and the HDMI
// link takes 4 to 8 seconds to come up, while Steam's boot video is already
// playing: it reached the screen nearly over. Where the kernel reports the link
// (the PS5), this holds the boot video at its start until the link is up, then
// plays it from the beginning. Steam ends the boot video when it finishes, or
// after 30 s, so the hold is capped.

import { call } from '@decky/api';

const FIND_MS = 20000; // the plugin can load before Steam's window and video exist
const MAX_HOLD_MS = 12000;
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
  try {
    hold = (await call<[], { hold: boolean }>('boot_video_hold')).hold;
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

  const held = new Set<HTMLVideoElement>();
  const keepPaused = (e: Event) => (e.target as HTMLVideoElement).pause();
  const holdAll = () => {
    for (const v of bootVideos()) {
      if (held.has(v)) continue;
      held.add(v);
      v.addEventListener('play', keepPaused);
      v.pause();
      v.currentTime = 0;
    }
  };

  const holdStart = Date.now();
  let up = false;
  while (!cancelled && Date.now() - holdStart < MAX_HOLD_MS) {
    holdAll();
    try {
      up = await call<[], boolean>('hdmi_link_up');
    } catch {
      up = true;
    }
    if (up) break;
    await sleep(TICK_MS);
  }
  for (const v of held) {
    v.removeEventListener('play', keepPaused);
    if (!v.isConnected) continue;
    v.currentTime = 0;
    v.play().catch(() => {});
  }
  log(`released after ${Date.now() - holdStart} ms (${up ? 'link up' : 'gave up'})`);
}

export function stopBootHold(): void {
  cancelled = true;
}
