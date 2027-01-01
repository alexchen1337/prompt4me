"use strict";

const { contextBridge, ipcRenderer } = require("electron");

const urlArg = process.argv.find((a) => a.startsWith("--daemon-url="));
const daemonUrl = urlArg ? urlArg.slice("--daemon-url=".length) : "http://127.0.0.1:47821";

contextBridge.exposeInMainWorld("p4mDesktop", {
  daemonUrl,
  platform: process.platform,
  accept: (choice = "primary", customText = "") =>
    ipcRenderer.invoke("p4m:accept", { choice, custom_text: customText }),
  capture: () => ipcRenderer.invoke("p4m:capture"),
  switchProfile: (profileId) => ipcRenderer.invoke("p4m:switch-profile", profileId),
  openStudio: () => ipcRenderer.invoke("p4m:open-studio"),
  hide: () => ipcRenderer.invoke("p4m:hide"),
  copyText: (text) => ipcRenderer.invoke("p4m:copy", text),
  setClickThrough: (ignore) => ipcRenderer.send("p4m:set-click-through", Boolean(ignore)),
  moveWindowBy: (dx, dy) => ipcRenderer.send("p4m:move-by", { dx, dy }),
  snapPosition: () => ipcRenderer.send("p4m:snap-position"),
});
