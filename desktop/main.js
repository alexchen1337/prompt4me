"use strict";

const {
  app,
  BrowserWindow,
  clipboard,
  globalShortcut,
  ipcMain,
  Menu,
  nativeImage,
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
const PILL_WIDTH = 720;
const PILL_HEIGHT = 188;

app.commandLine.appendSwitch("enable-transparent-visuals");
app.commandLine.appendSwitch("no-sandbox");
app.commandLine.appendSwitch("disable-gpu-sandbox");
if (IS_SOFTWARE_GL) {
  app.disableHardwareAcceleration();
}

let pillWindow = null;
let tray = null;
let keepTopTimer = null;
let snapTop = false;

// Crisp 16x16 dark carbon rounded square tray icon (base64 PNG)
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
    return await res.json();
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

function positionPill(win) {
  if (!win || win.isDestroyed()) return;
  const display = screen.getPrimaryDisplay();
  const wa = display.workArea;
  const x = Math.round(wa.x + (wa.width - PILL_WIDTH) / 2);
  const y = snapTop
    ? Math.round(wa.y + 10)
    : Math.round(wa.y + wa.height - PILL_HEIGHT - 10);
  win.setBounds({ x, y, width: PILL_WIDTH, height: PILL_HEIGHT });
}

function createPillWindow() {
  pillWindow = new BrowserWindow({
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
  });

  pillWindow.setAlwaysOnTop(true, "screen-saver");
  try {
    pillWindow.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  } catch (_) {}

  positionPill(pillWindow);
  pillWindow.loadFile(path.join(__dirname, "pill.html"));

  pillWindow.once("ready-to-show", () => {
    if (pillWindow && !pillWindow.isDestroyed()) {
      pillWindow.showInactive();
      pillWindow.setAlwaysOnTop(true, "screen-saver");
      pillWindow.moveTop();
      if (!IS_SOFTWARE_GL) {
        try {
          pillWindow.setIgnoreMouseEvents(true, { forward: true });
        } catch (_) {}
      }
    }
  });

  clearInterval(keepTopTimer);
  keepTopTimer = setInterval(() => {
    if (pillWindow && !pillWindow.isDestroyed() && pillWindow.isVisible()) {
      pillWindow.setAlwaysOnTop(true, "screen-saver");
      pillWindow.moveTop();
    }
  }, 800);

  pillWindow.on("closed", () => {
    clearInterval(keepTopTimer);
    pillWindow = null;
  });
}

function registerShortcuts() {
  const shortcuts = [
    ["CommandOrControl+Shift+Space", () => daemonPost("/api/v1/desktop/accept", { choice: "primary" })],
    ["CommandOrControl+Shift+1", () => daemonPost("/api/v1/desktop/accept", { choice: "alt_0" })],
    ["CommandOrControl+Shift+2", () => daemonPost("/api/v1/desktop/accept", { choice: "alt_1" })],
    ["CommandOrControl+Shift+P", () => daemonPost("/api/v1/desktop/capture", {})],
    [
      "CommandOrControl+Shift+H",
      () => {
        if (!pillWindow) return;
        if (pillWindow.isVisible()) pillWindow.hide();
        else pillWindow.showInactive();
      },
    ],
  ];
  for (const [accel, handler] of shortcuts) {
    try {
      globalShortcut.register(accel, handler);
    } catch (_) {}
  }
}

function createTray() {
  try {
    const icon = nativeImage.createFromDataURL(TRAY_ICON_DATA_URL);
    tray = new Tray(icon);
    tray.setToolTip("prompt4me — Local Follow-Up Predictor");
    const menu = Menu.buildFromTemplate([
      {
        label: "Show / Hide Floating Pill",
        click: () => {
          if (!pillWindow) return;
          if (pillWindow.isVisible()) pillWindow.hide();
          else pillWindow.showInactive();
        },
      },
      {
        label: "Snap Top / Bottom",
        click: () => {
          snapTop = !snapTop;
          positionPill(pillWindow);
        },
      },
      { label: "Predict Now (Ctrl+Shift+P)", click: () => daemonPost("/api/v1/desktop/capture", {}) },
      { label: "Open Style DNA Studio", click: () => shell.openExternal(DAEMON_URL) },
      { type: "separator" },
      { label: "Quit prompt4me", click: () => app.quit() },
    ]);
    tray.setContextMenu(menu);
  } catch (_) {}
}

ipcMain.on("p4m:set-click-through", (_evt, ignore) => {
  if (IS_SOFTWARE_GL || !pillWindow || pillWindow.isDestroyed()) return;
  try {
    pillWindow.setIgnoreMouseEvents(Boolean(ignore), { forward: true });
  } catch (_) {}
});

ipcMain.on("p4m:move-by", (_evt, delta) => {
  if (!pillWindow || pillWindow.isDestroyed()) return;
  const dx = Number(delta && delta.dx) || 0;
  const dy = Number(delta && delta.dy) || 0;
  const bounds = pillWindow.getBounds();
  const center = { x: bounds.x + Math.round(bounds.width / 2), y: bounds.y + Math.round(bounds.height / 2) };
  const wa = screen.getDisplayNearestPoint(center).workArea;
  const nextX = Math.max(wa.x - 160, Math.min(wa.x + wa.width - PILL_WIDTH + 160, Math.round(bounds.x + dx)));
  const nextY = Math.max(wa.y, Math.min(wa.y + wa.height - PILL_HEIGHT, Math.round(bounds.y + dy)));
  // Always pass explicit width/height to prevent Windows HiDPI drift on setBounds/setPosition.
  pillWindow.setBounds({ x: nextX, y: nextY, width: PILL_WIDTH, height: PILL_HEIGHT });
});

ipcMain.on("p4m:snap-position", () => {
  snapTop = !snapTop;
  positionPill(pillWindow);
});

ipcMain.handle("p4m:copy", (_evt, text) => {
  clipboard.writeText(String(text || ""));
  return { ok: true };
});

ipcMain.handle("p4m:accept", async (_evt, payload) => {
  return await daemonPost("/api/v1/desktop/accept", payload || { choice: "primary" });
});

ipcMain.handle("p4m:capture", async () => {
  return await daemonPost("/api/v1/desktop/capture", {});
});

ipcMain.handle("p4m:switch-profile", async (_evt, profileId) => {
  return await daemonPost("/api/v1/profile/select", { profile_id: profileId });
});

ipcMain.handle("p4m:open-studio", async () => {
  await shell.openExternal(DAEMON_URL);
  return { ok: true };
});

ipcMain.handle("p4m:hide", () => {
  if (pillWindow) pillWindow.hide();
  return { ok: true };
});

app.whenReady().then(() => {
  // Brief settle lets X11 compositors (xcompmgr/picom) initialize ARGB visuals cleanly.
  setTimeout(() => {
    createPillWindow();
    registerShortcuts();
    createTray();
  }, 180);
});

app.on("will-quit", () => {
  globalShortcut.unregisterAll();
});

app.on("window-all-closed", (e) => {
  e.preventDefault();
});
