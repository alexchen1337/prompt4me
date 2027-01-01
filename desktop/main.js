"use strict";

const {
  app,
  BrowserWindow,
  clipboard,
  globalShortcut,
  ipcMain,
  Menu,
  nativeImage,
  powerMonitor,
  screen,
  shell,
  Tray,
} = require("electron");
const path = require("path");

const DAEMON_URL = (process.env.PROMPT4ME_DAEMON_URL || "http://127.0.0.1:47821").replace(/\/$/, "");
const IS_SOFTWARE_GL =
  process.env.PROMPT4ME_SOFTWARE_GL === "1" ||
  process.env.DISPLAY === ":98" ||
  process.env.DISPLAY === ":99";
const PILL_WIDTH = 660;
const PILL_HEIGHT = 216;
const IS_MAC = process.platform === "darwin";
const IS_LINUX = process.platform === "linux";

if (IS_LINUX) {
  app.commandLine.appendSwitch("enable-transparent-visuals");
  app.commandLine.appendSwitch("no-sandbox");
  app.commandLine.appendSwitch("disable-gpu-sandbox");
}
if (IS_SOFTWARE_GL) {
  app.disableHardwareAcceleration();
}

let pillWindow = null;
let tray = null;
let snapTop = false;
let dragOriginCursor = null;
let dragOriginBounds = null;
let shortcutConflicts = [];

// Crisp 32x32 (@2x HiDPI) dark carbon rounded tray icon
const TRAY_ICON_DATA_URL =
  "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAA" +
  "SElEQVR4nGNgoBAwMjAw/GfAAxgZGBgY/hPAf0wMjAwMDEwMDAwMTCB5JigfXQNGAY4B" +
  "w8IAQhoYjQFcYDQGDAUDA6MBACs4CQW83f5BAAAAAElFTkSuQmCC";

async function daemonPost(endpoint, payload = {}) {
  try {
    const res = await fetch(`${DAEMON_URL}${endpoint}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return { ok: false, status: res.status, error: data.detail || data.error || `HTTP ${res.status}` };
    }
    return data;
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

function activeDisplay() {
  try {
    return screen.getDisplayNearestPoint(screen.getCursorScreenPoint());
  } catch (_) {
    return screen.getPrimaryDisplay();
  }
}

function positionPill(win) {
  if (!win || win.isDestroyed()) return;
  const wa = activeDisplay().workArea;
  const x = Math.round(wa.x + (wa.width - PILL_WIDTH) / 2);
  const y = snapTop
    ? Math.round(wa.y)
    : Math.round(wa.y + wa.height - PILL_HEIGHT);
  win.setBounds({ x, y, width: PILL_WIDTH, height: PILL_HEIGHT });
  win.webContents.send("p4m:edge", snapTop ? "top" : "bottom");
}

function clampWindowToDisplays(win) {
  if (!win || win.isDestroyed()) return;
  const b = win.getBounds();
  const center = { x: b.x + Math.round(b.width / 2), y: b.y + Math.round(b.height / 2) };
  const wa = screen.getDisplayNearestPoint(center).workArea;
  const x = Math.max(wa.x - 140, Math.min(wa.x + wa.width - PILL_WIDTH + 140, b.x));
  const y = Math.max(wa.y, Math.min(wa.y + wa.height - PILL_HEIGHT, b.y));
  win.setBounds({ x, y, width: PILL_WIDTH, height: PILL_HEIGHT });
}

function raisePill() {
  if (!pillWindow || pillWindow.isDestroyed()) return;
  pillWindow.setAlwaysOnTop(true, IS_MAC ? "floating" : "pop-up-menu");
}

function createPillWindow() {
  const winOpts = {
    width: PILL_WIDTH,
    height: PILL_HEIGHT,
    title: "prompt4me-overlay",
    frame: false,
    transparent: true,
    alwaysOnTop: true,
    skipTaskbar: true,
    resizable: false,
    movable: true,
    focusable: false,
    hasShadow: false,
    backgroundColor: "#00000000",
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      additionalArguments: [`--daemon-url=${DAEMON_URL}`],
    },
  };
  if (IS_MAC) {
    winOpts.vibrancy = "hud-window";
    winOpts.visualEffectState = "active";
  }

  pillWindow = new BrowserWindow(winOpts);
  raisePill();
  try {
    pillWindow.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  } catch (_) {}

  positionPill(pillWindow);
  pillWindow.loadFile(path.join(__dirname, "pill.html"));

  pillWindow.once("ready-to-show", () => {
    if (pillWindow && !pillWindow.isDestroyed()) {
      pillWindow.showInactive();
      raisePill();
      pillWindow.webContents.send("p4m:edge", snapTop ? "top" : "bottom");
      if (shortcutConflicts.length) {
        pillWindow.webContents.send("p4m:shortcut-conflicts", shortcutConflicts);
      }
      if (!IS_SOFTWARE_GL) {
        try {
          pillWindow.setIgnoreMouseEvents(true, { forward: true });
        } catch (_) {}
      }
    }
  });

  pillWindow.on("show", raisePill);
  pillWindow.on("closed", () => {
    pillWindow = null;
  });

  screen.on("display-metrics-changed", () => clampWindowToDisplays(pillWindow));
  screen.on("display-removed", () => positionPill(pillWindow));
  powerMonitor.on("resume", () => {
    pillWindow?.webContents.send("p4m:system-resume");
    raisePill();
  });
}

function sendFlash(action) {
  pillWindow?.webContents.send("p4m:hotkey-flash", action);
}

function registerShortcuts() {
  shortcutConflicts = [];
  // Conflict-free defaults: never hijacks VS Code/Cursor Cmd/Ctrl+Shift+P Command Palette!
  const shortcuts = [
    ["CommandOrControl+Shift+Space", () => { sendFlash("primary"); daemonPost("/api/v1/desktop/accept", { choice: "primary" }); }],
    ["CommandOrControl+Alt+1", () => { sendFlash("alt_0"); daemonPost("/api/v1/desktop/accept", { choice: "alt_0" }); }],
    ["CommandOrControl+Alt+2", () => { sendFlash("alt_1"); daemonPost("/api/v1/desktop/accept", { choice: "alt_1" }); }],
    ["CommandOrControl+Alt+P", () => { sendFlash("capture"); daemonPost("/api/v1/desktop/capture", {}); }],
    ["CommandOrControl+Alt+E", () => { pillWindow?.webContents.send("p4m:edit-inline"); }],
    ["CommandOrControl+Alt+Z", () => { sendFlash("undo"); daemonPost("/api/v1/desktop/undo", {}); }],
    ["CommandOrControl+Alt+M", () => { pillWindow?.webContents.send("p4m:toggle-snooze"); }],
    [
      "CommandOrControl+Alt+H",
      () => {
        if (!pillWindow) return;
        if (pillWindow.isVisible()) pillWindow.hide();
        else { pillWindow.showInactive(); raisePill(); }
      },
    ],
  ];
  for (const [accel, handler] of shortcuts) {
    try {
      const ok = globalShortcut.register(accel, handler);
      if (!ok) shortcutConflicts.push(accel);
    } catch (_) {
      shortcutConflicts.push(accel);
    }
  }
}

function createTray() {
  try {
    const icon = nativeImage.createFromDataURL(TRAY_ICON_DATA_URL);
    icon.setTemplateImage?.(IS_MAC);
    tray = new Tray(icon);
    tray.setToolTip("prompt4me — Instant Local Follow-Up Predictor");
    const mod = IS_MAC ? "⌘⌥" : "Ctrl+Alt+";
    const menu = Menu.buildFromTemplate([
      {
        label: `Show / Hide Pill (${mod}H)`,
        click: () => {
          if (!pillWindow) return;
          if (pillWindow.isVisible()) pillWindow.hide();
          else { pillWindow.showInactive(); raisePill(); }
        },
      },
      {
        label: "Snap Top / Bottom",
        click: () => {
          snapTop = !snapTop;
          positionPill(pillWindow);
        },
      },
      { label: `Predict Now (${mod}P)`, click: () => daemonPost("/api/v1/desktop/capture", {}) },
      { label: "Snooze 15 Minutes", click: () => daemonPost("/api/v1/desktop/snooze", { minutes: 15 }) },
      { label: "Resume Predictions", click: () => daemonPost("/api/v1/desktop/snooze", { minutes: 0 }) },
      { type: "separator" },
      { label: "Open Style DNA Studio", click: () => shell.openExternal(`${DAEMON_URL}/#studio`) },
      { label: "Quit prompt4me", click: () => app.quit() },
    ]);
    tray.setContextMenu(menu);
    tray.on("click", () => {
      if (!pillWindow) return;
      if (pillWindow.isVisible()) pillWindow.hide();
      else { pillWindow.showInactive(); raisePill(); }
    });
  } catch (_) {}
}

ipcMain.on("p4m:set-click-through", (_evt, ignore) => {
  if (IS_SOFTWARE_GL || !pillWindow || pillWindow.isDestroyed()) return;
  try {
    pillWindow.setIgnoreMouseEvents(Boolean(ignore), { forward: true });
  } catch (_) {}
});

ipcMain.on("p4m:drag-start", () => {
  if (!pillWindow || pillWindow.isDestroyed()) return;
  dragOriginCursor = screen.getCursorScreenPoint();
  dragOriginBounds = pillWindow.getBounds();
});

ipcMain.on("p4m:drag-move", () => {
  if (!pillWindow || pillWindow.isDestroyed() || !dragOriginCursor || !dragOriginBounds) return;
  const cur = screen.getCursorScreenPoint();
  const dx = cur.x - dragOriginCursor.x;
  const dy = cur.y - dragOriginCursor.y;
  const wa = screen.getDisplayNearestPoint(cur).workArea;
  const x = Math.round(Math.max(wa.x - 160, Math.min(wa.x + wa.width - PILL_WIDTH + 160, dragOriginBounds.x + dx)));
  const y = Math.round(Math.max(wa.y, Math.min(wa.y + wa.height - PILL_HEIGHT, dragOriginBounds.y + dy)));
  // Pure DIP absolute bounds prevent Windows 150% DPI drift & allow seamless multi-monitor drag!
  pillWindow.setBounds({ x, y, width: PILL_WIDTH, height: PILL_HEIGHT });
});

ipcMain.on("p4m:drag-end", () => {
  dragOriginCursor = null;
  dragOriginBounds = null;
});

ipcMain.on("p4m:snap-position", () => {
  snapTop = !snapTop;
  positionPill(pillWindow);
});

ipcMain.on("p4m:set-focusable", (_evt, focusable) => {
  if (!pillWindow || pillWindow.isDestroyed()) return;
  try {
    pillWindow.setFocusable(Boolean(focusable));
    if (focusable) pillWindow.focus();
  } catch (_) {}
});

ipcMain.handle("p4m:copy", async (_evt, text) => {
  const clean = String(text || "");
  // Suppress ClipboardWatcher echo loop BEFORE writing to OS clipboard!
  await daemonPost("/api/v1/desktop/clipboard-self-write", { text: clean });
  clipboard.writeText(clean);
  return { ok: true };
});

ipcMain.handle("p4m:accept", async (_evt, payload) => {
  return await daemonPost("/api/v1/desktop/accept", payload || { choice: "primary" });
});

ipcMain.handle("p4m:dismiss", async () => {
  return await daemonPost("/api/v1/desktop/dismiss", {});
});

ipcMain.handle("p4m:undo", async () => {
  return await daemonPost("/api/v1/desktop/undo", {});
});

ipcMain.handle("p4m:snooze", async (_evt, minutes) => {
  return await daemonPost("/api/v1/desktop/snooze", { minutes: Number(minutes) || 0 });
});

ipcMain.handle("p4m:capture", async () => {
  return await daemonPost("/api/v1/desktop/capture", {});
});

ipcMain.handle("p4m:switch-profile", async (_evt, profileId) => {
  return await daemonPost("/api/v1/profile/select", { profile_id: profileId });
});

ipcMain.handle("p4m:harvest-auto", async () => {
  return await daemonPost("/api/v1/harvest/scan", { create_new_profile: true });
});

ipcMain.handle("p4m:open-studio", async () => {
  await shell.openExternal(`${DAEMON_URL}/#studio`);
  return { ok: true };
});

ipcMain.handle("p4m:hide", () => {
  if (pillWindow) pillWindow.hide();
  return { ok: true };
});

app.whenReady().then(() => {
  setTimeout(() => {
    createPillWindow();
    registerShortcuts();
    createTray();
  }, 150);
});

app.on("will-quit", () => {
  globalShortcut.unregisterAll();
});

app.on("window-all-closed", (e) => {
  e.preventDefault();
});
