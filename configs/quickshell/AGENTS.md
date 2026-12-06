# AGENTS.md — qs-mango

Context file for any AI agent (or human) resuming work on this project.
Read this whole file before editing anything. The hard-won lessons at the
bottom are not optional reading — most past breakage came from ignoring
exactly those rules.

## What this is

A modular quickshell desktop shell (bar + popups + OSD + notifications)
for **MangoWC** (wlroots compositor, dwl-style tags), owned by Ayush.

- OS: Arch Linux · shell: fish (+bash) · terminal: kitty
- Theme: **gruvbox dark**, font **Fantasque Sans Mono Bold everywhere**
- All colors/sizes come from `Services/Theme.qml`. fontSize is runtime-
  adjustable (12–24, persisted); `iconSize = fontSize + 9`; barHeight 44.
- Install target: `~/.config/quickshell` (copy shell.qml, Bar.qml,
  Services/, Widgets/, modules/).
- `README.md` is user-facing, suckless-style, 79 lines — keep it that way.
- `shell-monolith-backup.qml` is the pre-modular monolith. It is the
  **archaeological source of truth** for "restore how X used to be".

## User preferences (learned, respect them)

- Wants production-polish, DE-grade UX: visible state on every action
  (busy labels, yellow borders, toasts on failure), tooltips everywhere,
  hover/press feedback on everything clickable.
- Prefers simple, working behavior over clever behavior. Several "smart"
  features (merged saved+scan lists, control center, devices module,
  omarchy slat strip in the popup) were built and then removed on request.
  Don't resurrect removed features unasked — but know they're recoverable
  from the monolith backup / git-less history.
- Interaction grammar he approved: click connected = disconnect,
  right-click = forget, subtitles narrate what clicks do.
- He hand-edits files and has his own hotkey daemon + autostart scripts.
  Two-owner conflicts (his scripts vs the shell) caused the worst bugs.

## Tree layout & architecture rules

```
shell.qml      bars per screen + TipWindow per screen + WallPicker + Toasts + OsdWindow
Bar.qml        assembly ONLY: widget row, popup instances, popup manager
Services/      one pragma Singleton per backend + qmldir (register every new one!)
Widgets/       dumb reusable primitives (BarButton, StatusPill, ActionChip,
               GruvSlider, GruvScrollBar, ChipStat, MonRow, SectionLabel,
               CalNavButton, TogglePill, InfoPair, PowerAction, TrayMenuRow)
modules/<feature>/   Pill + Popup per feature; modules/_template/ shows the pattern
```

Hard rules (from `modules/_template/README`):
- State and CLI calls live ONLY in Services. Widgets/modules never spawn
  processes directly.
- Colors/sizes only via Theme. Wiring only in Bar.qml.
- Exported service members must be properties/functions — bare `id`s are
  file-private (this caused an invisible-bell bug once).
- `Process { ... }` needs `import Quickshell.Io` (a missing import once
  took the whole shell down with a misleading cascade error).

## Current bar order (verified in Bar.qml)

Single RowLayout, one `Item { Layout.fillWidth: true }` spacer:

LEFT: Tags · layout-button
SPACER
RIGHT: StatStrip · GpuPill · MediaPill · AudioPill · BtPill · DisplayPill
       · WallpaperPill · WifiPill · BatteryPill · clipboard(󰅍) · bell
       · Tray · clock

(The user iterated on this order several times; do not "improve" it.)

## Popup system

- All popups are `PanelWindow`s on `WlrLayer.Overlay` (xdg PopupWindow was
  abandoned: unreliable rect writes, blur on fractional scale).
- Positioned under their button via `bar.togglePopupAt(popup, item)` which
  sets `margins.left` from `item.mapToItem`, clamped to screen.
- Bar.qml keeps `allPopups`, `anyPopupOpen`, defensive `closeAllPopups()`
  (null-guard + try/catch — one broken popup once bricked every click),
  and a transparent catcher PanelWindow for click-away dismissal.
- Popup-load failure → notify-send toast (never silent).
- Rounded surface pattern on all 14 popups: window `color: "transparent"`
  + inner `Rectangle { radius: 10; color: Theme.bg0h; border bg2 }`.
- Content margins 14; scroll lists: Flickable + `GruvScrollBar`, inner
  width = flickable width − 14 (scrollbar gutter).
- 90ms open-defer exists where DBus menus need layout (TrayMenu).

## IPC surface (qs ipc call <target> <fn>)

- `bar`: toggle / hide / show (session-only; hiding releases exclusive
  zone and closes popups)
- `night`: toggle (night light — see DisplayCtl below)
- `osd`: volumeUp/Down, mute, micMute, brightnessUp/Down
  NOTE: volume functions still work but show NO shell OSD anymore —
  the user runs an external OSD tool for volume (his hotkey daemon).
  The pipewire sink listener was deliberately removed. Brightness OSD
  still shows via these IPC calls. OsdWindow renders kinds
  "volume"/"brightness" only (mic kind was added then reverted).
- `wallpicker`: toggle / show / hide (fullscreen lightbox, bind SUPER+w)

## Per-subsystem knowledge (the important bits)

### Night light (`Services/DisplayCtl.qml`) — hardest-won code in the repo
- Flag file **is** the truth: `~/.config/mango/nightlight-on`.
- A 10s enforcer reconciles reality to the flag: flag on → ensure one
  LIVE wlsunset (any instance satisfies it — the user's own hotkey script
  runs `wlsunset -t 4000 -T 4001`; do NOT fight foreign instances);
  flag off → pkill all.
- Zombie filter: `grep -q zombie /proc/$p/status` — NEVER a `cut -d\ `
  field parse (a backslash lost through QML escaping made a zombie count
  as alive; the enforcer then never started wlsunset — 5-round saga).
- The user's login script can leave a defunct wlsunset (setsid without
  -f); harmless now, filtered out.
- wlsunset logs to /tmp/wlsunset.log with timestamped `enforce:` lines.
- UI toggle = optimistic flip + flag write + 250ms enforce kick; flag is
  re-checked on the shared 10s poll so his super+r hotkey stays in sync.
- Shell-started instances use `-t 4000 -T 4050` (forced-warm: wlsunset is
  a SCHEDULER; -T 6500 shows no tint at midday, which read as "broken").

### Wifi (`Services/Net.qml`, `modules/network/`)
- Saved-profile awareness (`savedProfiles` from nmcli). Secured+unsaved
  network → password prompt FIRST (never drops current connection until
  "join"). Busy state `wifiBusySsid` → "connecting…/joining…" yellow.
- Disconnect is DEVICE-level (`nmcli device disconnect <wifi-dev>`) —
  profile names ≠ SSID made `con down id` a silent no-op. Failures toast
  via notify-send. NM holds autoconnect after explicit disconnect (by
  design, KDE-like).
- Right-click forget; errors auto-clear (8s + on scan/attempt); fuzzy
  search bar; auto-scan on popup open, "scanning…" state, rescan chip.
- Pill name is TYPE-driven from active connections (`802-11-wireless` /
  `802-3-ethernet` filters) — NEVER from the default-route iface: under
  VPN that's the tunnel device (user saw "245447468" as network name).
  Wifi wins over ethernet for display; eth shows 󰈀 + profile name.

### Bluetooth (`Services/BtCtl.qml`, `modules/bluetooth/`)
- A long-lived `bluetoothctl --agent NoInputNoOutput` process holds a
  pairing agent. Without an agent, pairing is temporary JustWorks: BlueZ
  emits "Paired: no" on disconnect and the device must re-pair every
  time (blueman worked because it IS an agent). This was the root of the
  entire "can't reconnect after forget" saga.
- One-shot ops serialize via `flock /tmp/btctl.lock` (parallel one-shots
  raced → Error.InProgress → the 2-4-clicks-to-connect tax).
- `pairDevice` is IDEMPOTENT: pair; trust; connect — pair failing on an
  already-paired device must not abort (it did, via &&). `connectDevice`
  = trust + connect (heals half-trusted devices). Logs /tmp/btctl.log,
  failures toast.
- Sticky `knownAddrs` = session union of bluetoothctl devices
  Paired/Bonded/paired-devices — quickshell's `paired` property reads
  false after disconnect on this stack, so labels trust BlueZ, not the
  QML mapping.
- `batteries` map polled from `bluetoothctl info` (Battery Percentage) —
  independent of quickshell's property surface. Shown on pill
  ("Buds · 82%"), tooltip, and rows (glyph + %, red <20%). If absent on
  the user's machine: needs `Experimental = true` in
  /etc/bluetooth/main.conf (unconfirmed as of 2026-12-06).
- Scan: `bluetoothctl --timeout 12 scan on`; chip label binds ONLY to
  `BtCtl.scanning` — `adapter.discovering` is BlueZ-GLOBAL (true when
  blueman etc. scans) and once pinned the label at "scanning…" forever.
- busyAddr/busyAction drive per-row "pairing…/connecting…" (yellow),
  cleared reactively on connect or 20s. Auto-scan on popup open.
- PIN-entry devices still need bluetoothctl once (rows say so).
- Possible dual-agent coexistence with blueman applet: harmless, last
  default-agent wins.

### Tooltips (`Services/TipSvc.qml`, `modules/tooltip/TipWindow.qml`)
- Qt's attached ToolTip is a Popup; its close-on-press EATS the first
  click (user: "have to click twice"). Never reintroduce Controls
  ToolTip anywhere.
- Design: widgets call `TipSvc.show(text, centerX, screenName)` after a
  hover delay; a per-screen TipWindow (Overlay layer, 2px below bar,
  `mask: Region {}` = fully click-through) renders it centered under the
  widget, clamped to screen.
- Attached-property law: `item.Window.window` is only valid UNQUALIFIED
  in the owner's scope. Pattern: root captures
  `readonly property var winRef: Window.window`, everything references
  the root id. `Timer` has no `parent` — reference ids explicitly.
- TipWindow binds visible/width to `modelData` (the static ShellScreen
  from Variants), never `window.screen` (binding loop).
- Tips also hide on press. ChipStat's MouseArea is `Qt.NoButton`
  (hover-only, stays display-only).

### StatStrip (`modules/sysmon/StatStrip.qml`, `Services/SysMon.qml`)
- Display-only (user explicitly removed popup + btop click). Original
  SysChip visuals from the monolith: ChipStat pairs — cpu "42% 3.8GHz",
  mem "3.2/16G", disk, net 󰇚/󰕒 via `fmtRateShort` (shows small rates).
- Disk = **all local /dev/-backed filesystems, deduped by device**
  (btrfs subvols count once), displayed **used/TOTAL** (was `df /` +
  used/avail → read as "half my disk").
- ChipStat root is a plain Item (MouseArea inside a RowLayout root was
  layout-managed → "anchors in layout" warnings).

### GPU (`Services/Gpu.qml`, `modules/gpu/`)
- Was deleted, then resurrected from the session transcript + patches
  replayed. Per-card sysfs + nvidia-smi fold-in; lspci names with
  bracket extraction ("Navi 33 [Radeon RX 7700S]" → bracket content);
  `fmtG` honest units (<1G → "512M"; ≥10G integer); `selected` card
  drives the pill (busy% · vram used/total · vendor on multi-GPU);
  popup 390w, elided names, click-name-to-switch, DRI_PRIME copy helper.

### Clipboard (`Services/Clip.qml`, `modules/clipboard/`)
- cliphist persists on disk already (~/.cache/cliphist/db) — the
  wl-paste watcher only feeds it. Loader `running: true` at startup.
- Per-row hover 󰅖 delete at `z: 2` (below the row's copy-MouseArea it
  copied+closed instead), "clear all" chip, fuzzy search, Enter copies
  top, 15s background poll. Icon always visible (user reverted
  auto-hide). Popup opens under its icon via togglePopupAt.

### Display/brightness (`Services/DisplayCtl.qml`, `modules/display/`)
- Brightness: optimistic property write + 120ms debounced brightnessctl
  (continuous slider drag). External changes: `udevadm monitor -k -s
  backlight` → re-read in ~120ms, plus a 2s fallback poll.
- Monitors: wlr-randr; persistence via ~/.config/mango/monitors.json
  (source of truth, self-applied 1.5s after start) + monitors.sh mirror.
  Scale presets, resolution dropdown, rotation, relative position chips,
  output on/off (won't disable last), font A−/A+ stepper.

### Wallpaper (`Services/Wallpaper.qml`, `modules/wallpaper/`)
- Backend: awww (swww fork; bin configurable), wallDir ~/wall (2 levels),
  grow transition. Needs `exec-once=awww-daemon`; awww self-restores.
- `toUrl()` percent-encodes `% # ?` for every Image source — raw
  "file://"+path renders the WRONG file for such names. Apply uses argv
  (no URL), so thumb/apply mismatched. Always use Wallpaper.toUrl.
- Grid popup: 3-col thumbs in Flickable (cap 420) + GruvScrollBar.
- WallPicker (SUPER+w, IPC `wallpicker`): fullscreen lightbox — large
  centered crossfading preview + thumbnail rail; ←/→, Enter, Esc, wheel;
  selection is the PATH string, never an index (rescan can't desync it);
  crossfade loads into the buffer that becomes visible AFTER the flip
  (was inverted → preview lagged one selection behind).
- Deliberately NOT the omarchy slat/parallelogram design (user asked for
  something unique). The skew/counter-skew slat code exists in history
  if ever wanted.

### Others, briefly
- Battery pill: glyph + "% · saver/bal/perf" text label (profile glyphs
  were too small); popup has profile rows.
- Calendar: drill-up picker (title "Sept 2026 ▾" → month grid → year ▾ →
  12-year grid with «» paging); today chip resets; clock format
  "ddd dd MMM  h:mm AP" (12h AM/PM).
- Tray: icons iconSize−2, Passive SNI hidden, substring blocklist
  ["mic"] in modules/tray/Tray.qml, collapses when empty, TrayMenu is a
  PanelWindow (90ms defer).
- Notifications: shell IS the daemon (kill mako/dunst). DND switch in
  center header + bell right-click. NotifSvc exports via alias
  properties (bare ids are file-private!).
- ActionChip: hover/press feedback both variants (accent darkens, scale
  0.94). GruvScrollBar: 8px thumb, yellow when dragged, AsNeeded.

## State files

~/.config/mango/: `monitors.json`, `monitors.sh`, `shell-ui.json`
(fontSize), `nightlight-on` (flag = truth), plus the user's own hotkey
daemon state. /tmp: wlsunset.log, btctl.log, btctl.lock.

## User's environment couplings (not shell code, but interacts)

- Hotkey daemon binds: volume/brightness/mic via his own OSD tool (shell
  volume OSD intentionally silent); night light super+r (his script
  touches our flag file — compatible; recommended: `qs ipc call night
  toggle`); SUPER+w → wallpicker; SUPER+b → bar toggle (suggested).
- Autostart: quickshell, `wl-paste --watch cliphist store`, awww-daemon,
  possibly wlsunset (tolerated by the enforcer), swayidle one-liner
  (kitty screensaver 300s + battery-gated suspend 600s), possibly
  blueman applet. `~/.local/bin/caffeine` = systemd/elogind-inhibit
  script.

## WORKFLOW RULES — how to work on this repo without breaking it

1. **Canonical tree**: `/mnt/user-data/outputs/qs-mango/` (in the Claude
   cloud environment). Working copy `/home/claude/qs-mango` — containers
   reset; restore with `cp -r /mnt/user-data/outputs/qs-mango/* ...`.
   Tarball `qs-mango-modular.tar.gz` = what the user extracts. After ANY
   change: copy changed files to outputs AND rebuild the tarball.
   The user's ~/.config/quickshell drifts (hand edits + partial copies);
   after multi-file or file-adding changes tell him to RE-EXTRACT, not
   cherry-pick — stale pairings produce "X is not a type" at load.
2. **Patch discipline**: patch by exact-string replace with
   `assert old in s` (and count==1) on REAL anchors read from the file
   first — never from memory of what the code looked like. A silent
   no-op patch once shipped a feature that didn't exist. grep-verify the
   result and SHOW the grep.
3. **Escape-layer law**: any shell snippet crossing Python→QML→sh MUST be
   executed before shipping — extract the exact string (JSON-decode the
   QML literals) and run it against stubbed CLIs (nmcli, bluetoothctl,
   df, cliphist stubs in /tmp/stub). Both the nightlight zombie bug and
   a wifi-disconnect brick came from untested escaping. Prefer
   constructions with zero backslashes (substr() over regex, grep over
   cut -d'\ ').
4. **Ship gate**: lint EVERY qml file (`/usr/lib/qt6/bin/qmlformat` —
   container resets lose it; `apt-get update && apt-get install -y
   qt6-declarative-dev-tools`) and ship only on a fully green tree.
   qmlformat is syntax-only: missing imports/types pass it and fail at
   load — recommend `qmllint` to the user for type resolution. Also
   brace-audit with awk when qmlformat is unavailable.
5. **Verification over theory**: when the user reports "still broken",
   do NOT ship another guess. Make failures loud (notify-send toasts,
   timestamped logs) and ask for ONE command's output — every saga here
   (nightlight, BT pairing, disconnect) died within one round of real
   machine output arriving, after multiple blind rewrites failed.
6. **Restores come from artifacts**: "put it back how it was" means the
   monolith backup or the actual old file text — not a rewrite from
   memory (a from-spec "restore" of the stat strip lost the scrollbar,
   human-readable units, and small-rate display in one go).
7. **Optimistic UI pattern**: any control backed by a slow poll decides
   from its own known state, updates the property immediately, then
   confirms/corrects from reality (brightness slider, night toggle).
   Never re-probe at click time; never let the UI poll race the click.
8. **One owner per resource**: flag-file + enforcer beats two scripts
   both killing/starting a process. If the user's own scripts must stay
   (his constraint), make the shell tolerate foreign instances.
9. Fish quoting ≠ bash; `setsid -f` (plain setsid leaves zombies);
   `{a,b}` brace expansion is not POSIX sh (silently no-ops in rm);
   pip needs --break-system-packages in the cloud container.

## Known open items / watch list

- BT battery %: display complete; whether the user's BlueZ reports it
  (bluetoothctl info | grep -i battery; possibly needs Experimental=true)
  was never confirmed.
- Wallpicker thumb/apply mismatch: fixed by crossfade-buffer fix +
  toUrl; user confirmed preview lag was THE symptom. If multi-monitor
  mismatch ever reappears → `awww query` (per-output application).
- Lightbox picker appears on the compositor-chosen output; pinning to
  the focused monitor (via mmsg) is a possible follow-up.
- Tray menu caps at 560px without scrolling (no real menu exceeds it).
- OSD "volume" render path is dead code while the external OSD owns
  volume; strip to brightness-only if that arrangement becomes final.
- Old session transcripts/monolith hold removed features (control
  center with keybind viewer + dependency check + self-heal, devices
  module, slat picker) — recoverable if ever requested again.
