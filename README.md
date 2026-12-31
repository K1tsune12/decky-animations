<div align="center">

# 🎬 Decky Animations

**Everything your Steam Deck shows when you're not playing, in one place:**
**boot & suspend videos, screensavers, GIFs, clocks and live-generated classics.**

[![Release](https://img.shields.io/github/v/release/K1tsune12/decky-animations?style=for-the-badge&color=ff6a00&label=release)](../../releases/latest)
[![Downloads](https://img.shields.io/github/downloads/K1tsune12/decky-animations/total?style=for-the-badge&color=a64dff)](../../releases)
[![Decky Loader](https://img.shields.io/badge/Decky-Loader-1a9fff?style=for-the-badge)](https://github.com/SteamDeckHomebrew/decky-loader)
[![License](https://img.shields.io/github/license/K1tsune12/decky-animations?style=for-the-badge&color=33e6ff)](LICENSE)

🇺🇸 English · 🇧🇷 Português (Brasil)

</div>

A [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) plugin. Browse thousands of community animations, build a library, pick what plays at boot, at suspend and when the Deck is idle, and let it rotate for you. Works on the Steam Deck LCD, OLED and on a TV.

> 🦊 Made by **K1tsune12**. Picks up where [Animation Changer](https://github.com/TheLogicMaster/SDH-AnimationChanger) left off, and imports everything you already downloaded with it.
>
> 🔤 **Formerly "Deck Animations".** Updating keeps your library, settings, rotation and `~/Videos` folder (see [Updating from Deck Animations](#-updating-from-deck-animations)).

---

## ✨ Features

### 🔍 Explore
- 🚀 **Boot & suspend videos**: browse ~8,700 animations from [steamdeckrepo.com](https://steamdeckrepo.com) with search, sorting and a full-screen preview.
- 🕹️ **Classics**: six screensavers generated live, sharp at any size and endless: Polygon Trails, Starfield, Pipes, **Digital Rain** (any colour 🎨), Bubbles and Curves.
- ⚫ **OLED**: true-black art that keeps most pixels off.
  - 🕰️ **Clocks**: Digital, Analog, Rings and Aurora.
  - ✨ **Ambient art**: Fireflies, Northern Lights, Fireworks, Lava Lamp and Silk.
- 🐸 **GIFs**: search GIPHY in a grid (with your own free API key) or just paste a GIPHY link.
- 📁 **Your own videos**: `.webm` or `.mp4` (H.264, HEVC, VP9, AV1) from a direct `https` link, any file on the Deck, or a whole folder at once.

### 📚 Library
- 🗂️ Everything you add in one list, as a list or a grid, with **filters** (screensavers, boot, suspend, custom, GIFs, classics) and **search** by name, author, type or **#tags**.
- ✏️ Rename items and tag them; GIFs get tags automatically.
- 👀 **Full-screen preview** of anything, exactly as it will look, without changing what's active.
- 🔁 Per item: **Boomerang** (forward, then in reverse) and **size on screen** (fill, fit or original), with a global default.

### 🔄 Rotation
- 🌅 **Boot**, 🌙 **Suspend** and 🖼️ **Screensaver**, each with what's in use, its randomization and the list of what's in the rotation, with batch select.
- 🎲 Randomize boot/suspend **on every boot** (once per real boot) and/or **every X minutes**: never while a game is running, and it never wakes the Deck.
- 🖼️ **Screensaver rotation**: random order or **your own order** (▲ ▼), videos and GIFs by **number of plays**, classics by **seconds**, with crossfades.
- 🌑 **When it finishes**: stop after N plays (one video) or after one full pass (rotation), then go black (pixels off, notifications still show) or **turn the display off** for real. Any button brings it back.

### 📺 TV & Steam Machine
- 🔎 Detects whether it's running on a Deck or on a TV, and adapts: no battery settings, videos fill the screen.
- 🎞️ Steam crops 16:10 boot videos on a 16:9 TV: pick **contain**, **cover** or **stretch** and the chosen videos are re-encoded to 1920×1080 once.

### ⚙️ Settings
- ⏱️ Steam's own **screensaver and sleep timeouts** (battery and plugged in) and "show while playing a game", without leaving the plugin.
- 💾 **Storage**: what the library uses by type, and a one-tap cache cleanup.
- 🔔 **Check for updates** right from the plugin.
- 🌐 **English** and **Português (Brasil)**, following Steam's language by default.

### 🧳 Coming from Animation Changer?
Decky Animations warns you while it's still installed, and **Settings → Migrate from Animation Changer** explains every option:
- 📥 **Import**: brings its videos and your choices (current videos, randomize on boot, exclusions) into the library through hardlinks: nothing downloaded again, no extra space. Its own files stay, so it keeps working until you remove it.
- 💾 **Back up**: saves its videos and settings to `~/Backups`, without importing anything.
- ♻️ **Restore**: puts a backup back into Animation Changer (its current settings are kept aside first).
- 🗑️ **Delete**: removes a backup; videos still used elsewhere stay.

---

## 📦 Install

> [!WARNING]
> **Remove any other plugin that changes boot or suspend animations first** (Animation Changer or similar). They write to the same Steam folder (`uioverrides/movies`), so whichever runs last wins. Coming from Animation Changer? Import first (see above), then uninstall it.

**From ZIP (Decky Developer Mode)**
1. Decky → ⚙️ Settings → General → enable **Developer Mode**.
2. Developer → **Install Plugin from ZIP** → pick `Decky-Animations.zip` from the [latest release](../../releases/latest).

**Manual:** copy the `Decky Animations` folder (with `dist/`, `assets/`, `main.py`, `plugin.json`) into `~/homebrew/plugins/` and restart Decky.

### 🔤 Updating from Deck Animations
Install `Decky-Animations.zip` as above. On first start it moves your settings, library and `~/Videos/Deck Animations` over to the new name and removes the old **Deck Animations** entry, so the two never run side by side. Restart Decky once when it asks.

---

## 🛠️ How it works

| What | How |
|---|---|
| 🖼️ Screensavers | Steam lists every folder in `~/.steam/root/config/uioverrides/screensavers/` that has an `index.html`. Each one is served from `https://uioverride-<folder>.steamscreensavers.host`, so folder names are kept to lowercase letters, digits and hyphens. |
| 🎞️ Player | A small page per screensaver (`assets/player/`) with a hardlink to the video. The rotation folder holds every item; classics run in a same-origin iframe. |
| 🔁 Boomerang | Chromium can't play video backwards, so the first forward pass snapshots each frame (`requestVideoFrameCallback`) and plays them back on a canvas. |
| 🌅 Boot & suspend | Symlinks in `~/.steam/root/config/uioverrides/movies/`. Only symlinks are ever replaced; a real file you put there is kept as `*.orig`. Any WebM or MP4 works, since Steam's player detects the format from the content. |
| ⚙️ Active screensaver & timeouts | Steam client settings, written with `SteamClient.Settings.SetSetting` and read live from `RegisterForSettingsArrayChanges`. |
| 🌑 Display off | Steam's own Gamescope service switches the panel off (the backlight in `/sys/class/backlight` is only a fallback). The display always comes back on when the screensaver closes or the plugin reloads. |
| 🔒 Why it asks for root | Two things need it: the backlight fallback above, and reading the kernel log (`/dev/kmsg`), which tells when a TV has finished switching modes so the first boot video isn't cut. The plugin opens those two when it starts, hands your user any file an older version left owned by root, removes its own old copy if you had it under an earlier name, and then gives up root for good. Everything else, downloads and `ffmpeg` included, runs as your user, without extra groups. `ffmpeg` only reads local WebM and MP4 files, with a memory limit, and importing from a link takes `https` only, redirects included. |
| 🧩 Steam quirks handled | The idle screensaver no longer flickers away when a menu is open (it's restarted as a forced one), and touch scrolling no longer snaps back to the focused item. |

🗂️ Uninstalling only removes the screensaver folders the plugin generated. Your library, settings and backups stay on the Deck.

## 🧑‍💻 Build

```bash
pnpm install
pnpm run build   # outputs dist/index.js
```

---

## 💛 Credits

- 🎥 Boot and suspend videos are made by the [steamdeckrepo.com](https://steamdeckrepo.com) community and belong to their authors; the plugin only downloads them to your Deck.
- 🐸 GIF search is **Powered by GIPHY**.
- 🧩 Catalog API and boot/suspend override layout based on [Animation Changer](https://github.com/TheLogicMaster/SDH-AnimationChanger) by TheLogicMaster.
- 🕹️ Classics are original recreations inspired by the screensavers of the 90s.

📄 License: [BSD-3-Clause](LICENSE)
