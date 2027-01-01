(() => {
  "use strict";

  const api = window.p4mDesktop;
  const daemonUrl = api ? api.daemonUrl : "http://127.0.0.1:47821";
  const isMac = Boolean(api && api.platform === "darwin");
  const wsUrl = daemonUrl.replace(/^http/, "ws") + "/ws/overlay";

  const SURFACE_ICONS = {
    antigravity:
      '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3Z"/><path d="M12 12l8-4.5M12 12v9M12 12 4 7.5"/></svg>',
    chatgpt:
      '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
    claude:
      '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v18M3 12h18M5.6 5.6l12.8 12.8M18.4 5.6 5.6 18.4"/></svg>',
    terminal:
      '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>',
    generic:
      '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="14" x="3" y="5" rx="2"/><line x1="3" y1="10" x2="21" y2="10"/></svg>',
  };

  const els = {
    pill: document.getElementById("pill"),
    idleSurfaceIcon: document.getElementById("idleSurfaceIcon"),
    watchingLabel: document.getElementById("watchingLabel"),
    idleVoiceBtn: document.getElementById("idleVoiceBtn"),
    idleVoiceLabel: document.getElementById("idleVoiceLabel"),
    idlePredictBtn: document.getElementById("idlePredictBtn"),
    idleStudioBtn: document.getElementById("idleStudioBtn"),
    thinkingText: document.getElementById("thinkingText"),
    thinkingAppBadge: document.getElementById("thinkingAppBadge"),
    activeSurfaceIcon: document.getElementById("activeSurfaceIcon"),
    appBadge: document.getElementById("appBadge"),
    turnBadge: document.getElementById("turnBadge"),
    activeVoiceBtn: document.getElementById("activeVoiceBtn"),
    activeVoiceLabel: document.getElementById("activeVoiceLabel"),
    telemetryLabel: document.getElementById("telemetryLabel"),
    refreshBtn: document.getElementById("refreshBtn"),
    copyBtn: document.getElementById("copyBtn"),
    studioBtn: document.getElementById("studioBtn"),
    themeBtn: document.getElementById("themeBtn"),
    themeIcon: document.getElementById("themeIcon"),
    dismissBtn: document.getElementById("dismissBtn"),
    primaryBtn: document.getElementById("primaryBtn"),
    primaryText: document.getElementById("primaryText"),
    keycapCluster: document.getElementById("keycapCluster"),
    altsContainer: document.getElementById("altsContainer"),
    toast: document.getElementById("toast"),
    toastText: document.getElementById("toastText"),
  };

  let toastTimer = null;
  let activeWindow = null;
  let profiles = [];
  let activeProfileId = null;
  let currentPrediction = null;
  let manualTheme = null; // null = auto (dark on terminal, light otherwise)

  function renderKeycaps() {
    if (!els.keycapCluster) return;
    const keys = isMac ? ["⌘", "⇧", "Space"] : ["Ctrl", "⇧", "Space"];
    els.keycapCluster.innerHTML = keys.map((k) => `<kbd>${k}</kbd>`).join("");
  }

  function showToast(text) {
    els.toastText.textContent = text;
    els.toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      els.toast.hidden = true;
    }, 2800);
  }

  function shortVoiceLabel(profile) {
    if (!profile) return "@alex";
    if (profile.handle && profile.handle.startsWith("@") && profile.handle.length <= 14) {
      return profile.handle;
    }
    const first = String(profile.name || "Voice").split("·")[0].trim();
    return first.slice(0, 13);
  }

  function activeProfile() {
    return profiles.find((p) => p.id === activeProfileId) || profiles[0] || null;
  }

  function updateVoiceUI() {
    const label = shortVoiceLabel(activeProfile());
    els.idleVoiceLabel.textContent = label;
    els.activeVoiceLabel.textContent = label;
    els.thinkingText.textContent = `Drafting in ${label}…`;
  }

  function applyTheme(theme) {
    els.pill.dataset.theme = theme;
    if (els.themeIcon) {
      els.themeIcon.innerHTML =
        theme === "dark"
          ? '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>'
          : '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>';
    }
  }

  function applyWindow(win) {
    if (!win) return;
    activeWindow = win;
    const label = win.display_label || win.title || "Desktop";
    const iconSvg = SURFACE_ICONS[win.surface] || SURFACE_ICONS.generic;
    els.appBadge.textContent = label;
    els.watchingLabel.textContent = label;
    els.thinkingAppBadge.textContent = label;
    els.idleSurfaceIcon.innerHTML = iconSvg;
    els.activeSurfaceIcon.innerHTML = iconSvg;
    if (!manualTheme) {
      applyTheme(win.is_terminal ? "dark" : "light");
    }
  }

  function applyThinking(payload) {
    if (payload && payload.target_window) applyWindow(payload.target_window);
    updateVoiceUI();
    els.pill.dataset.mode = "thinking";
  }

  function compactTurnLabel(ctx) {
    const n = (ctx && ctx.next_turn_number) || 2;
    if (n <= 2) return "T2 · Steer";
    if (n === 3) return "T3 · Verify";
    return `T${n} · Ship`;
  }

  function applyPrediction(pred, targetWin) {
    if (targetWin) applyWindow(targetWin);
    if (!pred || !pred.primary) return;
    currentPrediction = pred;

    if (pred.profile_id) {
      activeProfileId = pred.profile_id;
      updateVoiceUI();
    }

    els.pill.dataset.mode = "active";
    els.primaryText.textContent = pred.primary;

    const ctx = pred.context || {};
    els.turnBadge.textContent = compactTurnLabel(ctx);
    els.turnBadge.dataset.stage = ctx.turn_stage || "early_steer";

    const tel = pred.telemetry || {};
    const msStr = tel.latency_ms
      ? tel.latency_ms >= 1000
        ? `${(tel.latency_ms / 1000).toFixed(1)}s`
        : `${Math.round(tel.latency_ms)}ms`
      : "local";
    const modelShort = String(tel.model_name || "local").replace(/\s+0\./, " 0.");
    els.telemetryLabel.textContent = `${modelShort} · ${msStr}`;

    els.altsContainer.innerHTML = "";
    (pred.alternates || []).slice(0, 2).forEach((alt, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "alt-chip";
      btn.title = `Inject alternate ${idx + 1} (${isMac ? "⌘" : "Ctrl"}+Shift+${idx + 1})`;
      const badge = document.createElement("span");
      badge.className = "alt-idx";
      badge.textContent = String(idx + 1);
      const label = document.createElement("span");
      label.className = "alt-label";
      label.textContent = alt;
      btn.append(badge, label);
      btn.addEventListener("click", () => accept(`alt_${idx}`));
      els.altsContainer.appendChild(btn);
    });
  }

  async function accept(choice) {
    els.primaryBtn.classList.add("flash");
    setTimeout(() => els.primaryBtn.classList.remove("flash"), 260);
    const res = await api.accept(choice);
    if (res && res.ok) {
      showToast(`Pre-filled into ${res.target_label || "window"}`);
    } else if (res && res.error) {
      showToast("No target window yet");
    }
  }

  async function cycleVoice() {
    if (!profiles.length) await loadProfiles();
    if (profiles.length < 2) return;
    const idx = profiles.findIndex((p) => p.id === activeProfileId);
    const next = profiles[(idx + 1) % profiles.length];
    activeProfileId = next.id;
    updateVoiceUI();
    els.pill.dataset.mode = "thinking";
    await api.switchProfile(next.id);
    await api.capture();
  }

  async function loadProfiles() {
    try {
      const res = await fetch(`${daemonUrl}/api/v1/profile`);
      const data = await res.json();
      profiles = data.profiles || [];
      const active = profiles.find((p) => p.active);
      activeProfileId = active ? active.id : profiles[0]?.id || null;
      updateVoiceUI();
    } catch (_) {}
  }

  async function loadStatus() {
    try {
      const res = await fetch(`${daemonUrl}/api/v1/desktop/status`);
      const data = await res.json();
      if (data.active_window) applyWindow(data.active_window);
      if (data.last_prediction) applyPrediction(data.last_prediction, data.active_window);
    } catch (_) {}
  }

  function connectWS() {
    let ws;
    try {
      ws = new WebSocket(wsUrl);
    } catch (_) {
      setTimeout(connectWS, 1500);
      return;
    }
    ws.addEventListener("message", (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.event === "active_window") {
          applyWindow(msg.data);
        } else if (msg.event === "desktop_predicting") {
          applyThinking(msg.data);
        } else if (msg.event === "desktop_prediction") {
          applyPrediction(msg.data.prediction, msg.data.target_window);
        } else if (msg.event === "prediction") {
          applyPrediction(msg.data, activeWindow);
        } else if (msg.event === "injected") {
          if (msg.data && msg.data.ok) {
            showToast(`Pre-filled into ${msg.data.target_label || "window"}`);
          }
        } else if (msg.event === "profile_changed" || msg.event === "dna_imported") {
          loadProfiles();
        } else if (msg.event === "web_sync_imported" || msg.event === "history_imported") {
          loadProfiles();
          const count = (msg.data && (msg.data.new_pairs_added ?? msg.data.secondary_pairs_extracted)) || 0;
          showToast(`Synced +${count} follow-ups`);
        }
      } catch (_) {}
    });
    ws.addEventListener("close", () => setTimeout(connectWS, 1200));
    ws.addEventListener("error", () => {
      try { ws.close(); } catch (_) {}
    });
  }

  // Click-through outside pill card (no-op under Xvfb software GL)
  if (api && api.setClickThrough) {
    els.pill.addEventListener("mouseenter", () => api.setClickThrough(false));
    els.pill.addEventListener("mouseleave", () => api.setClickThrough(true));
  }

  // Pointer drag on grips/header + double-click snap top/bottom
  let dragState = null;
  document.addEventListener("pointerdown", (e) => {
    const handle = e.target.closest("[data-drag-handle]");
    if (!handle || e.target.closest("button:not([data-drag-handle]), .voice-pill, .icon-group")) {
      return;
    }
    dragState = { x: e.screenX, y: e.screenY };
  });
  document.addEventListener("pointermove", (e) => {
    if (!dragState || !api || !api.moveWindowBy) return;
    const dx = e.screenX - dragState.x;
    const dy = e.screenY - dragState.y;
    if (dx || dy) {
      dragState = { x: e.screenX, y: e.screenY };
      api.moveWindowBy(dx, dy);
    }
  });
  document.addEventListener("pointerup", () => {
    dragState = null;
  });
  document.addEventListener("dblclick", (e) => {
    if (e.target.closest("[data-drag-handle]") && api && api.snapPosition) {
      api.snapPosition();
    }
  });

  // Actions
  els.primaryBtn.addEventListener("click", () => accept("primary"));
  els.idlePredictBtn.addEventListener("click", () => {
    applyThinking({ target_window: activeWindow });
    api.capture();
  });
  els.refreshBtn.addEventListener("click", () => {
    applyThinking({ target_window: activeWindow });
    api.capture();
  });
  els.copyBtn.addEventListener("click", async () => {
    if (!currentPrediction || !currentPrediction.primary) return;
    if (api && api.copyText) {
      await api.copyText(currentPrediction.primary);
    } else if (navigator.clipboard) {
      await navigator.clipboard.writeText(currentPrediction.primary);
    }
    showToast("Copied draft");
  });
  els.studioBtn.addEventListener("click", () => api && api.openStudio && api.openStudio());
  els.idleStudioBtn.addEventListener("click", () => api && api.openStudio && api.openStudio());
  els.themeBtn.addEventListener("click", () => {
    manualTheme = els.pill.dataset.theme === "dark" ? "light" : "dark";
    applyTheme(manualTheme);
  });
  els.dismissBtn.addEventListener("click", () => {
    els.pill.dataset.mode = "idle";
  });
  els.idleVoiceBtn.addEventListener("click", cycleVoice);
  els.activeVoiceBtn.addEventListener("click", cycleVoice);

  renderKeycaps();
  applyWindow({ surface: "generic", display_label: "Desktop", is_terminal: false });
  loadProfiles();
  loadStatus();
  connectWS();
})();
