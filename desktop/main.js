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
const http = require("http");
const https = require("https");

const DAEMON_URL = (process.env.PROMPT4ME_DAEMON_URL || "http://127.0.0.1:47821").replace(/\/$/, "");
const IS_SOFTWARE_GL =
  process.env.PROMPT4ME_SOFTWARE_GL === "1" ||
  process.env.DISPLAY === ":98" ||
  process.env.DISPLAY === ":99";

// Sculpted Smoked-Obsidian anchor canvas (28px side, 20px top, 54px bottom flight runway).
const PILL_WIDTH = 704;
const PILL_HEIGHT = 210;
const SHADOW_TOP = 20;
const SHADOW_BOTTOM = 54;
const AUTO_FADE_MS = 20_000;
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
let alwaysShowIdle = process.env.PROMPT4ME_ALWAYS_SHOW_IDLE === "1";
let tabAcceptEnabled = true;
let tabArmed = false;
let armedIsTerminal = null;
let armedChoice = "primary";
let escapeArmed = false;
let cycleDownArmed = false;
let cycleUpArmed = false;
let armedPredictionId = "";
let autoFadeTimer = null;
let isPointerOverPill = false;
let snapTop = false;
let dragOriginCursor = null;
let dragOriginBounds = null;
let shortcutConflicts = [];
let trayMenuRebuild = null;

// Crisp 32x32 (@2x HiDPI) dark carbon rounded tray icon
const TRAY_ICON_DATA_URL =
  "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAA" +
  "SElEQVR4nGNgoBAwMjAw/GfAAxgZGBgY/hPAf0wMjAwMDEwMDAwMTCB5JigfXQNGAY4B" +
  "w8IAQhoYjQFcYDQGDAUDA6MBACs4CQW83f5BAAAAAElFTkSuQmCC";

function daemonPost(endpoint, payload = {}, timeoutMs = 8000) {
  return new Promise((resolve) => {
    let url;
    try {
      url = new URL(`${DAEMON_URL}${endpoint}`);
    } catch (err) {
      resolve({ ok: false, error: String(err) });
      return;
    }
    const body = Buffer.from(JSON.stringify(payload), "utf8");
    const transport = url.protocol === "https:" ? https : http;
    const req = transport.request(
      {
        protocol: url.protocol,
        hostname: url.hostname,
        port: url.port || (url.protocol === "https:" ? 443 : 80),
        path: `${url.pathname}${url.search}`,
        method: "POST",
        agent: false,
        timeout: timeoutMs,
        headers: {
          "Content-Type": "application/json",
          "Content-Length": body.length,
          Connection: "close",
        },
      },
      (res) => {
        const chunks = [];
        res.on("data", (chunk) => chunks.push(chunk));
        res.on("end", () => {
          const raw = Buffer.concat(chunks).toString("utf8");
          let data = {};
          try {
            data = raw ? JSON.parse(raw) : {};
          } catch (_) {
            data = {};
          }
          const status = res.statusCode || 0;
          if (status >= 400 || status === 0) {
            resolve({
              ok: false,
              status,
              error: data.detail || data.error || `HTTP ${status}`,
            });
            return;
          }
          resolve(data);
        });
      },
    );
    req.on("timeout", () => {
      req.destroy(new Error(`daemonPost timed out after ${timeoutMs}ms (${endpoint})`));
    });
    req.on("error", (err) => {
      resolve({ ok: false, error: String(err) });
    });
    req.write(body);
    req.end();
  });
}

function activeDisplay() {
  try {
    return screen.getDisplayNearestPoint(screen.getCursorScreenPoint());
  } catch (_) {
    return screen.getPrimaryDisplay();
  }
}

function setPillBounds(win, x, y) {
  if (!win || win.isDestroyed()) return;
  const target = { x: Math.round(x), y: Math.round(y), width: PILL_WIDTH, height: PILL_HEIGHT };
  win.setBounds(target);
  if (process.platform === "win32") {
    try {
      const actual = win.getBounds();
      if (Math.abs(actual.x - target.x) > 2 || Math.abs(actual.y - target.y) > 2) {
        win.setBounds(target);
      }
    } catch (_) {}
  }
}

function positionPillFallback(win) {
  if (!win || win.isDestroyed()) return;
  const wa = activeDisplay().workArea;
  const x = Math.round(wa.x + (wa.width - PILL_WIDTH) / 2);
  const y = snapTop
    ? Math.round(wa.y)
    : Math.round(wa.y + wa.height - PILL_HEIGHT - 10);
  setPillBounds(win, x, y);
  win.webContents.send("p4m:edge", snapTop ? "top" : "bottom");
}

function positionPillAtAnchor(win, anchor) {
  if (!win || win.isDestroyed()) return;
  if (!anchor || typeof anchor.x !== "number" || typeof anchor.y !== "number") {
    positionPillFallback(win);
    return;
  }

  let ax = anchor.x;
  let ay = anchor.y;
  let aw = anchor.width || 0;
  let ah = anchor.height || 52;

  let display = activeDisplay();
  if (anchor.physical_pixels && process.platform === "win32") {
    try {
      const p1 = screen.screenToDipPoint({ x: Math.round(ax), y: Math.round(ay) });
      const p2 = screen.screenToDipPoint({ x: Math.round(ax + aw), y: Math.round(ay + ah) });
      display = screen.getDisplayNearestPoint(p1);
      const sf = display.scaleFactor || 1;
      const dw = p2.x - p1.x;
      const dh = p2.y - p1.y;
      ax = p1.x;
      ay = p1.y;
      aw = dw > 0 ? dw : aw / sf;
      ah = dh > 0 ? dh : ah / sf;
    } catch (_) {
      display = activeDisplay();
    }
  } else {
    try {
      display = screen.getDisplayNearestPoint({ x: Math.round(ax + aw / 2), y: Math.round(ay) });
    } catch (_) {
      display = activeDisplay();
    }
  }

  const wa = display.workArea;
  const centerX = ax + aw / 2;
  let x = Math.round(centerX - PILL_WIDTH / 2);
  // Align bottom edge of the visible sculpted anchor cleanly 12px ABOVE anchor.y!
  let y = Math.round(ay - (PILL_HEIGHT - SHADOW_BOTTOM) - 12);
  let edge = "bottom";

  if (y + SHADOW_TOP < wa.y + 4) {
    // Flip cleanly BELOW the prompt box if top of screen has no room.
    y = Math.round(ay + ah + 8 - SHADOW_TOP);
    edge = "top";
  }

  x = Math.max(wa.x - 16, Math.min(wa.x + wa.width - PILL_WIDTH + 16, x));
  y = Math.max(wa.y - SHADOW_TOP + 2, Math.min(wa.y + wa.height - PILL_HEIGHT + SHADOW_BOTTOM - 2, y));

  setPillBounds(win, x, y);
  win.webContents.send("p4m:edge", edge);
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

function sendFlash(action) {
  pillWindow?.webContents.send("p4m:hotkey-flash", action);
}

function clearAutoFade() {
  if (autoFadeTimer) {
    clearTimeout(autoFadeTimer);
    autoFadeTimer = null;
  }
}

function scheduleAutoFade() {
  clearAutoFade();
  if (alwaysShowIdle) return;
  autoFadeTimer = setTimeout(() => {
    if (isPointerOverPill) {
      scheduleAutoFade();
      return;
    }
    disarmTabShortcut({ silent: false });
    if (pillWindow && !pillWindow.isDestroyed()) {
      pillWindow.hide();
    }
  }, AUTO_FADE_MS);
}

function disarmTabShortcut({ silent = false } = {}) {
  clearAutoFade();
  if (tabArmed) {
    try { globalShortcut.unregister("Tab"); } catch (_) {}
    tabArmed = false;
  }
  if (escapeArmed) {
    try { globalShortcut.unregister("Escape"); } catch (_) {}
    escapeArmed = false;
  }
  if (cycleDownArmed) {
    try { globalShortcut.unregister("Alt+Down"); } catch (_) {}
    cycleDownArmed = false;
  }
  if (cycleUpArmed) {
    try { globalShortcut.unregister("Alt+Up"); } catch (_) {}
    cycleUpArmed = false;
  }
  armedIsTerminal = null;
  armedChoice = "primary";
  if (!silent) {
    pillWindow?.webContents.send("p4m:tab-armed", false);
  }
}

function armTabShortcut(isTerminal, predictionId) {
  const wantTerminal = Boolean(isTerminal);
  const wantTab = !wantTerminal && tabAcceptEnabled;
  if (
    armedIsTerminal === wantTerminal &&
    (wantTab ? tabArmed : !tabArmed) &&
    escapeArmed
  ) {
    armedPredictionId = predictionId || "";
    scheduleAutoFade();
    pillWindow?.webContents.send("p4m:tab-armed", Boolean(tabArmed));
    return;
  }
  armedPredictionId = predictionId || "";
  disarmTabShortcut({ silent: true });
  // Never hijack shell Tab completion in terminals!
  if (wantTab) {
    try {
      tabArmed = globalShortcut.register("Tab", () => {
        const pid = armedPredictionId;
        const choice = armedChoice || "primary";
        disarmTabShortcut({ silent: true });
        sendFlash(choice);
        setTimeout(() => {
          daemonPost("/api/v1/desktop/accept", { choice, prediction_id: pid });
        }, 80);
      });
    } catch (_) {
      tabArmed = false;
    }
  }
  try {
    escapeArmed = globalShortcut.register("Escape", () => {
      disarmTabShortcut({ silent: false });
      daemonPost("/api/v1/desktop/dismiss", {});
      if (!alwaysShowIdle && pillWindow && !pillWindow.isDestroyed()) {
        pillWindow.hide();
      }
    });
  } catch (_) {
    escapeArmed = false;
  }
  try {
    cycleDownArmed = globalShortcut.register("Alt+Down", () => {
      scheduleAutoFade();
      pillWindow?.webContents.send("p4m:cycle-choice", 1);
    });
  } catch (_) {
    cycleDownArmed = false;
  }
  try {
    cycleUpArmed = globalShortcut.register("Alt+Up", () => {
      scheduleAutoFade();
      pillWindow?.webContents.send("p4m:cycle-choice", -1);
    });
  } catch (_) {
    cycleUpArmed = false;
  }
  armedIsTerminal = wantTerminal;
  armedChoice = "primary";
  scheduleAutoFade();
  pillWindow?.webContents.send("p4m:tab-armed", Boolean(tabArmed));
}

function setAlwaysShowIdleMode(enabled) {
  alwaysShowIdle = Boolean(enabled);
  trayMenuRebuild?.();
  if (!pillWindow || pillWindow.isDestroyed()) return;
  if (alwaysShowIdle) {
    positionPillFallback(pillWindow);
    pillWindow.showInactive();
    raisePill();
    if (!tabArmed) {
      pillWindow.webContents.send("p4m:show-idle");
    }
  } else if (!tabArmed) {
    pillWindow.hide();
  }
}

async function triggerCapture() {
  sendFlash("capture");
  const res = await daemonPost("/api/v1/desktop/capture", {});
  if (res && res.ok === false && pillWindow && !pillWindow.isDestroyed()) {
    positionPillFallback(pillWindow);
    pillWindow.showInactive();
    raisePill();
    pillWindow.webContents.send("p4m:toast", {
      message: res.error || "Copy any AI reply first, then press Ctrl+Alt+P",
      isError: true,
      durationMs: 3200,
    });
  }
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
      backgroundThrottling: false,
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

  positionPillFallback(pillWindow);
  pillWindow.loadFile(path.join(__dirname, "pill.html"));

  let startupReadyDone = false;
  const onStartupReady = () => {
    if (startupReadyDone || !pillWindow || pillWindow.isDestroyed()) return;
    startupReadyDone = true;
    pillWindow.webContents.send("p4m:edge", "bottom");
    if (shortcutConflicts.length) {
      pillWindow.webContents.send("p4m:shortcut-conflicts", shortcutConflicts);
    }
    if (!IS_SOFTWARE_GL) {
      try {
        pillWindow.setIgnoreMouseEvents(true, { forward: true });
      } catch (_) {}
    }
    if (alwaysShowIdle) {
      positionPillFallback(pillWindow);
      pillWindow.showInactive();
      raisePill();
      pillWindow.webContents.send("p4m:show-idle");
    } else if (process.env.PROMPT4ME_NO_STARTUP_TOAST !== "1") {
      setTimeout(() => {
        if (!pillWindow || pillWindow.isDestroyed()) return;
        if (!pillWindow.isVisible() && !tabArmed) {
          positionPillFallback(pillWindow);
          pillWindow.showInactive();
          raisePill();
          pillWindow.webContents.send("p4m:startup-ready");
        }
      }, 120);
    }
  };

  pillWindow.once("ready-to-show", onStartupReady);
  pillWindow.webContents.once("did-finish-load", onStartupReady);

  pillWindow.on("show", raisePill);
  pillWindow.on("hide", () => {
    disarmTabShortcut();
    if (!IS_SOFTWARE_GL && pillWindow && !pillWindow.isDestroyed()) {
      try {
        pillWindow.setIgnoreMouseEvents(true, { forward: true });
      } catch (_) {}
    }
  });
  pillWindow.on("closed", () => {
    disarmTabShortcut();
    pillWindow = null;
  });

  screen.on("display-metrics-changed", () => clampWindowToDisplays(pillWindow));
  screen.on("display-removed", () => positionPillFallback(pillWindow));
  powerMonitor.on("resume", () => {
    pillWindow?.webContents.send("p4m:system-resume");
  });
}

function registerShortcuts() {
  shortcutConflicts = [];
  // Conflict-free global hotkeys (never hijacks VS Code/Cursor Cmd/Ctrl+Shift+P Command Palette).
  const shortcuts = [
    ["CommandOrControl+Shift+Space", () => {
      const pid = armedPredictionId;
      const choice = armedChoice || "primary";
      disarmTabShortcut({ silent: true });
      sendFlash(choice);
      setTimeout(() => {
        daemonPost("/api/v1/desktop/accept", { choice, prediction_id: pid });
      }, 80);
    }],
    ["CommandOrControl+Alt+1", () => {
      const pid = armedPredictionId;
      disarmTabShortcut();
      sendFlash("alt_0");
      setTimeout(() => {
        daemonPost("/api/v1/desktop/accept", { choice: "alt_0", prediction_id: pid });
      }, 80);
    }],
    ["CommandOrControl+Alt+2", () => {
      const pid = armedPredictionId;
      disarmTabShortcut();
      sendFlash("alt_1");
      setTimeout(() => {
        daemonPost("/api/v1/desktop/accept", { choice: "alt_1", prediction_id: pid });
      }, 80);
    }],
    ["CommandOrControl+Alt+P", () => { triggerCapture(); }],
    ["CommandOrControl+Alt+E", () => {
      disarmTabShortcut();
      pillWindow?.webContents.send("p4m:edit-inline");
    }],
    ["CommandOrControl+Alt+Z", () => { sendFlash("undo"); daemonPost("/api/v1/desktop/undo", {}); }],
    ["CommandOrControl+Alt+M", () => { disarmTabShortcut(); pillWindow?.webContents.send("p4m:toggle-snooze"); }],
    [
      "CommandOrControl+Alt+H",
      () => {
        if (!pillWindow) return;
        if (pillWindow.isVisible()) {
          disarmTabShortcut();
          pillWindow.hide();
        } else {
          if (!tabArmed) {
            positionPillFallback(pillWindow);
            pillWindow.webContents.send("p4m:show-idle");
          }
          pillWindow.showInactive();
          raisePill();
        }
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

function buildTrayMenu() {
  const mod = IS_MAC ? "⌘⌥" : "Ctrl+Alt+";
  return Menu.buildFromTemplate([
    { label: `Predict Now (${mod}P)`, click: () => triggerCapture() },
    {
      label: "Tab to Autofill (Chat & IDE)",
      type: "checkbox",
      checked: tabAcceptEnabled,
      click: (item) => {
        tabAcceptEnabled = Boolean(item.checked);
        if (!tabAcceptEnabled) disarmTabShortcut();
      },
    },
    {
      label: "Always Show Idle Bar",
      type: "checkbox",
      checked: alwaysShowIdle,
      click: (item) => {
        setAlwaysShowIdleMode(item.checked);
      },
    },
    { type: "separator" },
    {
      label: `Show / Hide Bar (${mod}H)`,
      click: () => {
        if (!pillWindow) return;
        if (pillWindow.isVisible()) {
          disarmTabShortcut();
          pillWindow.hide();
        } else {
          if (!tabArmed) {
            positionPillFallback(pillWindow);
            pillWindow.webContents.send("p4m:show-idle");
          }
          pillWindow.showInactive();
          raisePill();
        }
      },
    },
    { label: "Snooze 15 Minutes", click: () => { disarmTabShortcut(); daemonPost("/api/v1/desktop/snooze", { minutes: 15 }); } },
    { label: "Resume Predictions", click: () => daemonPost("/api/v1/desktop/snooze", { minutes: 0 }) },
    { type: "separator" },
    { label: "Open Style DNA & All-Time Sync", click: () => shell.openExternal(`${DAEMON_URL}/#studio`) },
    { label: "Quit prompt4me", click: () => app.quit() },
  ]);
}

function createTray() {
  try {
    const icon = nativeImage.createFromDataURL(TRAY_ICON_DATA_URL);
    icon.setTemplateImage?.(IS_MAC);
    tray = new Tray(icon);
    tray.setToolTip("prompt4me — Prompt-Anchored Follow-Up Predictor");
    trayMenuRebuild = () => tray?.setContextMenu(buildTrayMenu());
    trayMenuRebuild();
    tray.on("click", () => {
      if (!pillWindow) return;
      if (pillWindow.isVisible()) {
        disarmTabShortcut();
        pillWindow.hide();
      } else {
        triggerCapture();
      }
    });
  } catch (_) {}
}

ipcMain.on("p4m:present-at-anchor", (_evt, payload) => {
  if (!pillWindow || pillWindow.isDestroyed()) return;
  const p = payload || {};
  if (!(p.isUpgrade && pillWindow.isVisible())) {
    positionPillAtAnchor(pillWindow, p.anchor || null);
  }
  if (p.armTab) {
    armTabShortcut(Boolean(p.isTerminal), p.predictionId || "");
  } else {
    armedPredictionId = p.predictionId || "";
  }
  pillWindow.showInactive();
  raisePill();
});

ipcMain.on("p4m:hide-pill", () => {
  disarmTabShortcut();
  if (alwaysShowIdle && pillWindow && !pillWindow.isDestroyed()) {
    positionPillFallback(pillWindow);
    pillWindow.webContents.send("p4m:show-idle");
    return;
  }
  if (pillWindow && !pillWindow.isDestroyed()) {
    pillWindow.hide();
  }
});

ipcMain.on("p4m:set-always-show-idle", (_evt, enabled) => {
  setAlwaysShowIdleMode(enabled);
});

ipcMain.on("p4m:set-click-through", (_evt, ignore) => {
  if (IS_SOFTWARE_GL || !pillWindow || pillWindow.isDestroyed()) return;
  try {
    pillWindow.setIgnoreMouseEvents(Boolean(ignore), { forward: true });
  } catch (_) {}
});

ipcMain.on("p4m:selected-choice", (_evt, choice) => {
  armedChoice = String(choice || "primary");
  scheduleAutoFade();
});

ipcMain.on("p4m:hover-state", (_evt, hovered) => {
  isPointerOverPill = Boolean(hovered);
  if (!isPointerOverPill && (tabArmed || escapeArmed)) {
    scheduleAutoFade();
  }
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
  pillWindow.setBounds({ x, y, width: PILL_WIDTH, height: PILL_HEIGHT });
});

ipcMain.on("p4m:drag-end", () => {
  dragOriginCursor = null;
  dragOriginBounds = null;
});

ipcMain.on("p4m:snap-position", () => {
  snapTop = !snapTop;
  positionPillFallback(pillWindow);
});

ipcMain.on("p4m:set-focusable", (_evt, focusable) => {
  if (!pillWindow || pillWindow.isDestroyed()) return;
  try {
    if (focusable) disarmTabShortcut({ silent: false });
    pillWindow.setFocusable(Boolean(focusable));
    if (focusable) pillWindow.focus();
  } catch (_) {}
});

ipcMain.handle("p4m:copy", async (_evt, text) => {
  const clean = String(text || "");
  await daemonPost("/api/v1/desktop/clipboard-self-write", { text: clean });
  clipboard.writeText(clean);
  return { ok: true };
});

ipcMain.handle("p4m:accept", async (_evt, payload) => {
  disarmTabShortcut({ silent: true });
  return await daemonPost("/api/v1/desktop/accept", payload || { choice: armedChoice || "primary", prediction_id: armedPredictionId });
});

ipcMain.handle("p4m:dismiss", async () => {
  disarmTabShortcut();
  return await daemonPost("/api/v1/desktop/dismiss", {});
});

ipcMain.handle("p4m:undo", async () => {
  return await daemonPost("/api/v1/desktop/undo", {});
});

ipcMain.handle("p4m:snooze", async (_evt, minutes) => {
  disarmTabShortcut();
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
  disarmTabShortcut();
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
  disarmTabShortcut();
  globalShortcut.unregisterAll();
});

app.on("window-all-closed", (e) => {
  e.preventDefault();
});
