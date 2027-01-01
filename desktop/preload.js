"use strict";

const { contextBridge, ipcRenderer } = require("electron");

const urlArg = process.argv.find((a) => a.startsWith("--daemon-url="));
const daemonUrl = urlArg ? urlArg.slice("--daemon-url=".length) : "http://127.0.0.1:47821";

contextBridge.exposeInMainWorld("p4mDesktop", {
  daemonUrl,
  platform: process.platform,
  presentAtAnchor: (payload) => ipcRenderer.send("p4m:present-at-anchor", payload),
  hidePill: () => ipcRenderer.send("p4m:hide-pill"),
  setClickThrough: (ignore) => ipcRenderer.send("p4m:set-click-through", Boolean(ignore)),
  setFocusable: (focusable) => ipcRenderer.send("p4m:set-focusable", Boolean(focusable)),
  setSelectedChoice: (choice) => ipcRenderer.send("p4m:selected-choice", String(choice || "primary")),
  setHoverState: (hovered) => ipcRenderer.send("p4m:hover-state", Boolean(hovered)),
  setAlwaysShowIdle: (enabled) => ipcRenderer.send("p4m:set-always-show-idle", Boolean(enabled)),
  dragStart: () => ipcRenderer.send("p4m:drag-start"),
  dragMove: () => ipcRenderer.send("p4m:drag-move"),
  dragEnd: () => ipcRenderer.send("p4m:drag-end"),
  snapPosition: () => ipcRenderer.send("p4m:snap-position"),
  copyText: (text) => ipcRenderer.invoke("p4m:copy", text),
  accept: (choice, customText, predictionId) =>
    ipcRenderer.invoke("p4m:accept", {
      choice: choice || "primary",
      custom_text: customText || "",
      prediction_id: predictionId || "",
    }),
  dismiss: () => ipcRenderer.invoke("p4m:dismiss"),
  undo: () => ipcRenderer.invoke("p4m:undo"),
  snooze: (minutes) => ipcRenderer.invoke("p4m:snooze", minutes),
  capture: () => ipcRenderer.invoke("p4m:capture"),
  switchProfile: (profileId) => ipcRenderer.invoke("p4m:switch-profile", profileId),
  harvestAuto: () => ipcRenderer.invoke("p4m:harvest-auto"),
  openStudio: () => ipcRenderer.invoke("p4m:open-studio"),
  hide: () => ipcRenderer.invoke("p4m:hide"),
  onEdge: (cb) => ipcRenderer.on("p4m:edge", (_e, edge) => cb(edge)),
  onTabArmed: (cb) => ipcRenderer.on("p4m:tab-armed", (_e, armed) => cb(Boolean(armed))),
  onCycleChoice: (cb) => ipcRenderer.on("p4m:cycle-choice", (_e, dir) => cb(Number(dir) || 0)),
  onHotkeyFlash: (cb) => ipcRenderer.on("p4m:hotkey-flash", (_e, action) => cb(action)),
  onEditInline: (cb) => ipcRenderer.on("p4m:edit-inline", () => cb()),
  onToggleSnooze: (cb) => ipcRenderer.on("p4m:toggle-snooze", () => cb()),
  onSystemResume: (cb) => ipcRenderer.on("p4m:system-resume", () => cb()),
  onShortcutConflicts: (cb) => ipcRenderer.on("p4m:shortcut-conflicts", (_e, list) => cb(list)),
  onStartupReady: (cb) => ipcRenderer.on("p4m:startup-ready", () => cb()),
  onShowIdle: (cb) => ipcRenderer.on("p4m:show-idle", () => cb()),
  onToast: (cb) => ipcRenderer.on("p4m:toast", (_e, payload) => cb(payload || {})),
});
