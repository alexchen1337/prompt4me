"use strict";

(() => {
  const api = window.p4mDesktop;
  const DAEMON_URL = (api && api.daemonUrl) || "http://127.0.0.1:47821";
  const WS_URL = DAEMON_URL.replace(/^http/i, "ws") + "/ws/overlay";
  const IS_MAC = (api && api.platform === "darwin") || /Mac/i.test(navigator.platform);

  const els = {
    stage: document.getElementById("stage"),
    pill: document.getElementById("pill"),
    dragBar: document.getElementById("dragBar"),
    surfaceIcon: document.getElementById("surfaceIcon"),
    surfaceLabel: document.getElementById("surfaceLabel"),
    voiceBtn: document.getElementById("voiceBtn"),
    onboardBtn: document.getElementById("onboardBtn"),
    refinedBtn: document.getElementById("refinedBtn"),
    metaHint: document.getElementById("metaHint"),
    predictBtn: document.getElementById("predictBtn"),
    idleStudioBtn: document.getElementById("idleStudioBtn"),
    refreshBtn: document.getElementById("refreshBtn"),
    editBtn: document.getElementById("editBtn"),
    copyBtn: document.getElementById("copyBtn"),
    themeBtn: document.getElementById("themeBtn"),
    dismissBtn: document.getElementById("dismissBtn"),
    primaryBtn: document.getElementById("primaryBtn"),
    primaryText: document.getElementById("primaryText"),
    shortcutPill: document.getElementById("shortcutPill"),
    inlineEdit: document.getElementById("inlineEdit"),
    altsContainer: document.getElementById("altsContainer"),
    toastRail: document.getElementById("toastRail"),
    toastText: document.getElementById("toastText"),
    toastAction: document.getElementById("toastAction"),
  };

  const SURFACE_ICONS = {
    antigravity: `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M8 1.5l5.5 3.1v6.8L8 14.5l-5.5-3.1V4.6L8 1.5Z"/><path d="M2.5 4.6L8 7.7l5.5-3.1M8 7.7v6.8"/></svg>`,
    chatgpt: `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M3 3.5h10v7H6.5L3 13.5v-10Z"/></svg>`,
    claude: `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M8 2v12M2.8 5l10.4 6M13.2 5L2.8 11"/></svg>`,
    terminal: `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M3 4.5l3.5 3.5L3 11.5M8 11.5h5"/></svg>`,
    generic: `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="2.5" y="2.5" width="11" height="11" rx="2.5"/></svg>`,
  };

  const SHIFT_SVG = `<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.35" stroke-linejoin="round"><path d="M6 1.8L10.3 6.2H7.8v4H4.2v-4H1.7L6 1.8Z"/></svg>`;

  let activeWindow = null;
  let currentPrediction = null;
  let pendingTier1 = null;
  let profiles = [];
  let activeProfileId = null;
  let themeOverride = null;
  let isHovered = false;
  let hoverLockTimer = null;
  let upgradeLocked = false;
  let isEditing = false;
  let snoozedUntil = 0;
  let lastSeq = -1;
  let lastTier = -1;
  let lastToastPredId = "";
  let toastTimer = null;
  let draftingWatchdog = null;
  let ws = null;
  let wsRetryMs = 300;
  let wsTimer = null;
  let dragging = false;

  function setState(st) {
    els.pill.dataset.state = st;
    if (st !== "drafting") {
      clearTimeout(draftingWatchdog);
    } else {
      clearTimeout(draftingWatchdog);
      draftingWatchdog = setTimeout(() => {
        if (els.pill.dataset.state === "drafting" && !currentPrediction) {
          setState("idle");
        }
      }, 8000);
    }
  }

  function renderShortcut(altNum = null) {
    const mod = IS_MAC ? "⌘" : "Ctrl";
    if (altNum !== null) {
      els.shortcutPill.className = "shortcut-pill alt-hl";
      els.shortcutPill.textContent = `${mod} ${IS_MAC ? "⌥" : "Alt"} ${altNum}`;
      return;
    }
    els.shortcutPill.className = "shortcut-pill";
    els.shortcutPill.innerHTML = `${mod} ${SHIFT_SVG} Space`;
  }

  function syncTheme() {
    if (themeOverride) {
      els.pill.dataset.theme = themeOverride;
      return;
    }
    els.pill.dataset.theme = activeWindow && activeWindow.is_terminal ? "dark" : "light";
  }

  function updateTooltips() {
    const mod = IS_MAC ? "⌘⌥" : "Ctrl+Alt+";
    els.predictBtn.title = `Predict now (${mod}P)`;
    els.refreshBtn.title = `Regenerate (${mod}P)`;
    els.editBtn.title = `Quick-edit draft (${mod}E)`;
  }

  function showToast(msg, { isError = false, actionLabel = "", onAction = null, durationMs = 2000 } = {}) {
    clearTimeout(toastTimer);
    els.toastText.textContent = msg;
    if (actionLabel && onAction) {
      els.toastAction.hidden = false;
      els.toastAction.textContent = actionLabel;
      els.toastAction.onclick = (e) => {
        e.stopPropagation();
        els.toastRail.hidden = true;
        onAction();
      };
    } else {
      els.toastAction.hidden = true;
      els.toastAction.onclick = null;
    }
    els.toastRail.hidden = false;
    if (isError && !currentPrediction) {
      setState("error");
    }
    toastTimer = setTimeout(() => {
      if (isHovered) return;
      els.toastRail.hidden = true;
      if (els.pill.dataset.state === "injected" || els.pill.dataset.state === "error") {
        setState(snoozedUntil > Date.now() / 1000 ? "snoozed" : currentPrediction ? "active" : "idle");
      }
    }, durationMs);
  }

  function setPrimaryWithMorph(prevText, nextText) {
    if (!prevText || prevText === nextText) {
      els.primaryText.textContent = nextText;
      return;
    }
    const prevWords = prevText.split(/\s+/);
    const nextWords = nextText.split(/\s+/);
    let common = 0;
    while (common < prevWords.length && common < nextWords.length && prevWords[common].toLowerCase() === nextWords[common].toLowerCase()) {
      common += 1;
    }
    const prefix = nextWords.slice(0, common).join(" ");
    const tail = nextWords.slice(common).join(" ");
    els.primaryText.textContent = "";
    if (prefix) {
      const pSpan = document.createElement("span");
      pSpan.textContent = tail ? prefix + " " : prefix;
      els.primaryText.appendChild(pSpan);
    }
    if (tail) {
      const tSpan = document.createElement("span");
      tSpan.className = "morph-tail";
      tSpan.textContent = tail;
      els.primaryText.appendChild(tSpan);
    }
  }

  function applySurface(win) {
    activeWindow = win || null;
    const surf = (win && win.surface) || "generic";
    els.pill.dataset.surface = surf;
    els.surfaceIcon.innerHTML = SURFACE_ICONS[surf] || SURFACE_ICONS.generic;
    els.surfaceLabel.textContent = (win && win.display_label) || "Desktop";
    syncTheme();
  }

  function formatSpeedMeta(tel) {
    if (!tel) return "";
    if (tel.tier === "cache") return `${Number(tel.latency_ms || 0).toFixed(1)}ms · cache`;
    if (tel.tier === "instant") return `${Math.round(tel.latency_ms || 0)}ms · instant`;
    const kv = tel.cache_hit_ratio ? ` · ${Math.round(tel.cache_hit_ratio * 100)}% KV` : "";
    return `${Math.round(tel.ttfa_ms || 0)}ms → ${Math.round(tel.latency_ms || 0)}ms${kv}`;
  }

  function renderPrediction(pred, { tier = 1, isUpgrade = false, prevText = "" } = {}) {
    currentPrediction = pred;
    pendingTier1 = null;
    els.refinedBtn.hidden = true;
    els.onboardBtn.hidden = true;
    clearTimeout(toastTimer);
    els.toastRail.hidden = true;
    els.inlineEdit.hidden = true;
    els.primaryBtn.hidden = false;
    isEditing = false;

    if (pred.surface) {
      els.pill.dataset.surface = pred.surface;
      if (!activeWindow || activeWindow.surface !== pred.surface) {
        els.surfaceIcon.innerHTML = SURFACE_ICONS[pred.surface] || SURFACE_ICONS.generic;
      }
    }

    const prof = profiles.find((p) => p.id === pred.profile_id);
    if (prof) {
      activeProfileId = prof.id;
      els.voiceBtn.textContent = prof.handle;
    }

    els.metaHint.textContent = formatSpeedMeta(pred.telemetry);
    setPrimaryWithMorph(prevText, pred.primary || "");
    renderShortcut(null);

    if (isUpgrade) {
      els.pill.classList.remove("lock-pulse");
      void els.pill.offsetWidth;
      els.pill.classList.add("lock-pulse");
    }

    els.altsContainer.innerHTML = "";
    (pred.alternates || []).slice(0, 2).forEach((altText, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "alt-item";
      btn.dataset.choice = `alt_${idx}`;
      btn.title = altText;
      btn.innerHTML = `<span class="alt-num">${idx + 1}</span><span class="alt-label"></span>`;
      btn.querySelector(".alt-label").textContent = altText;
      btn.addEventListener("mouseenter", () => {
        els.primaryText.textContent = altText;
        renderShortcut(idx + 1);
      });
      btn.addEventListener("mouseleave", () => {
        if (currentPrediction) {
          els.primaryText.textContent = currentPrediction.primary || "";
          renderShortcut(null);
        }
      });
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        doAccept(`alt_${idx}`);
      });
      els.altsContainer.appendChild(btn);
    });

    setState(tier === 0 ? "drafting" : "active");
  }

  function handleIncomingPrediction(data, tierNum) {
    if (!data || !data.prediction) return;
    if (data.scope && data.scope !== "desktop") return;
    if (snoozedUntil > Date.now() / 1000 && data.source_event !== "undo") return;
    const seq = Number(data.request_seq ?? 0);
    if (seq < lastSeq) return;
    if (seq === lastSeq && tierNum < lastTier) return;
    if (data.target_window_id && activeWindow && activeWindow.window_id && data.target_window_id !== activeWindow.window_id && data.source_event !== "antigravity_transcript" && data.source_event !== "undo") {
      return;
    }
    if (data.target_window) applySurface(data.target_window);

    // Anti-jitter upgrade lock: if user hovered/is editing, stage Tier-1 behind subtle chip!
    const isSameSeqUpgrade = seq === lastSeq && tierNum === 1 && lastTier === 0 && currentPrediction;
    if (isSameSeqUpgrade && (upgradeLocked || isEditing) && data.prediction.primary !== currentPrediction.primary) {
      pendingTier1 = data.prediction;
      els.refinedBtn.hidden = false;
      lastTier = tierNum;
      return;
    }

    const prevText = isSameSeqUpgrade ? (currentPrediction?.primary || "") : "";
    lastSeq = seq;
    lastTier = tierNum;
    renderPrediction(data.prediction, { tier: tierNum, isUpgrade: Boolean(isSameSeqUpgrade), prevText });
  }

  async function loadProfiles() {
    try {
      const r = await fetch(`${DAEMON_URL}/api/v1/profile`);
      if (!r.ok) return;
      const data = await r.json();
      profiles = data.profiles || [];
      activeProfileId = data.active ? data.active.id : null;
      els.voiceBtn.textContent = data.active ? data.active.handle : "@voice";
    } catch (_) {}
  }

  async function checkOnboarding() {
    try {
      const r = await fetch(`${DAEMON_URL}/api/v1/onboarding/status`);
      if (!r.ok) return;
      const data = await r.json();
      if (data.is_seeded_only && data.total_files_found > 0 && !currentPrediction) {
        els.onboardBtn.textContent = `${data.total_files_found} threads · Learn my voice`;
        els.onboardBtn.hidden = false;
        els.pill.classList.add("show-onboard");
      } else {
        els.onboardBtn.hidden = true;
        els.pill.classList.remove("show-onboard");
      }
    } catch (_) {}
  }

  async function cycleVoice(e) {
    e.stopPropagation();
    if (!profiles.length) await loadProfiles();
    if (profiles.length < 2) return;
    const idx = profiles.findIndex((p) => p.id === activeProfileId);
    const next = profiles[(idx + 1) % profiles.length];
    activeProfileId = next.id;
    els.voiceBtn.textContent = next.handle;
    await api.switchProfile(next.id);
    if (currentPrediction) {
      setState("drafting");
      const res = await api.capture();
      if (!res || res.ok === false || res.detail || res.error) {
        setState(currentPrediction ? "active" : "idle");
        showToast(res?.error || res?.detail || "Copy an AI reply to predict", { isError: true });
      }
    }
  }

  async function doAccept(choice = "primary", customText = "") {
    if (!api) return;
    const predId = currentPrediction?.prediction_id || "";
    const flashEl = choice === "primary" ? els.pill : els.altsContainer.querySelector(`[data-choice="${choice}"]`);
    if (flashEl) {
      flashEl.classList.add(choice === "primary" ? "flash-primary" : "flash-alt");
      setTimeout(() => flashEl.classList.remove("flash-primary", "flash-alt"), 140);
    }
    const res = await api.accept(choice, customText, predId);
    if (res && res.ok) {
      handleInjected(res);
    } else if (res && res.error) {
      showToast(res.error, { isError: true, durationMs: 3200 });
    }
  }

  function handleInjected(payload) {
    if (!payload) return;
    const pid = payload.prediction_id || `${payload.target_window_id}:${payload.text}`;
    if (pid === lastToastPredId) return;
    lastToastPredId = pid;
    currentPrediction = null;
    pendingTier1 = null;
    els.refinedBtn.hidden = true;
    setState("injected");
    const dest = payload.target_label || "active window";
    showToast(`✓ Pre-filled in ${dest}`, {
      actionLabel: payload.can_undo ? "Undo" : "",
      onAction: payload.can_undo ? () => api.undo() : null,
      durationMs: 2200,
    });
  }

  function enterInlineEdit() {
    if (!currentPrediction || !api) return;
    isEditing = true;
    els.primaryBtn.hidden = true;
    els.inlineEdit.hidden = false;
    els.inlineEdit.value = currentPrediction.primary || "";
    api.setFocusable(true);
    setTimeout(() => {
      els.inlineEdit.focus();
      els.inlineEdit.setSelectionRange(els.inlineEdit.value.length, els.inlineEdit.value.length);
    }, 20);
  }

  function exitInlineEdit() {
    isEditing = false;
    els.inlineEdit.hidden = true;
    els.primaryBtn.hidden = false;
    api?.setFocusable(false);
  }

  function connectWs() {
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    clearTimeout(wsTimer);
    try {
      ws = new WebSocket(WS_URL);
    } catch (_) {
      wsTimer = setTimeout(connectWs, wsRetryMs);
      wsRetryMs = Math.min(5000, wsRetryMs * 1.6);
      return;
    }

    ws.onopen = () => {
      wsRetryMs = 300;
      loadProfiles();
      checkOnboarding();
    };

    ws.onmessage = (evt) => {
      let msg;
      try { msg = JSON.parse(evt.data); } catch { return; }
      const { event, data } = msg;
      if (event === "hello") {
        if (data.active_window) applySurface(data.active_window);
        if (typeof data.request_seq === "number") lastSeq = Math.max(lastSeq, data.request_seq);
        if (data.snoozed_until) snoozedUntil = data.snoozed_until;
        if (snoozedUntil > Date.now() / 1000) {
          setState("snoozed");
        } else if (data.last_prediction) {
          renderPrediction(data.last_prediction, { tier: data.last_prediction.tier === "llm" ? 1 : 0 });
        }
      } else if (event === "active_window") {
        applySurface(data);
      } else if (event === "desktop_predicting") {
        if (data.target_window) applySurface(data.target_window);
        if (!currentPrediction) setState("drafting");
      } else if (event === "desktop_draft") {
        handleIncomingPrediction(data, 0);
      } else if (event === "desktop_prediction") {
        handleIncomingPrediction(data, data.tier === 0 ? 0 : 1);
      } else if (event === "desktop_dismissed") {
        currentPrediction = null;
        pendingTier1 = null;
        els.refinedBtn.hidden = true;
        setState("idle");
      } else if (event === "injected") {
        if (data.ok) handleInjected(data);
        else if (data.error) showToast(data.error, { isError: true, durationMs: 3200 });
      } else if (event === "snooze_changed") {
        snoozedUntil = data.snoozed_until || 0;
        if (data.snoozed) {
          currentPrediction = null;
          setState("snoozed");
          showToast(`Paused for ${data.minutes}m`, { durationMs: 1800 });
        } else {
          setState("idle");
          showToast("Resumed", { durationMs: 1400 });
        }
      } else if (event === "profile_changed" || event === "dna_imported" || event === "history_imported" || event === "web_sync_imported") {
        loadProfiles();
        checkOnboarding();
        if (event === "web_sync_imported") {
          const added = data.new_pairs_added ?? data.secondary_pairs_extracted ?? 0;
          showToast(`Synced +${added} web follow-ups`, { durationMs: 3200 });
        }
      }
    };

    ws.onclose = () => {
      ws = null;
      wsTimer = setTimeout(connectWs, wsRetryMs);
      wsRetryMs = Math.min(5000, wsRetryMs * 1.5);
    };
    ws.onerror = () => {
      try { ws?.close(); } catch (_) {}
    };
  }

  // Click-through & pointer-captured drag
  els.pill.addEventListener("mouseenter", () => {
    isHovered = true;
    api?.setClickThrough(false);
    clearTimeout(hoverLockTimer);
    hoverLockTimer = setTimeout(() => { upgradeLocked = true; }, 60);
  });

  els.pill.addEventListener("mouseleave", () => {
    if (dragging) return;
    isHovered = false;
    clearTimeout(hoverLockTimer);
    upgradeLocked = false;
    api?.setClickThrough(true);
    if (pendingTier1 && currentPrediction && !isEditing) {
      const staged = pendingTier1;
      pendingTier1 = null;
      els.refinedBtn.hidden = true;
      renderPrediction(staged, { tier: 1, isUpgrade: true, prevText: currentPrediction.primary });
    }
  });

  els.dragBar.addEventListener("pointerdown", (e) => {
    if (e.target.closest("button")) return;
    dragging = true;
    els.dragBar.setPointerCapture?.(e.pointerId);
    api?.dragStart();
  });

  window.addEventListener("pointermove", () => {
    if (dragging) api?.dragMove();
  });

  const stopDrag = () => {
    if (!dragging) return;
    dragging = false;
    api?.dragEnd();
  };
  window.addEventListener("pointerup", stopDrag);
  window.addEventListener("pointercancel", stopDrag);
  window.addEventListener("blur", stopDrag);

  els.dragBar.addEventListener("dblclick", (e) => {
    if (e.target.closest("button")) return;
    api?.snapPosition();
  });

  // Control handlers
  els.voiceBtn.addEventListener("click", cycleVoice);
  els.onboardBtn.addEventListener("click", async (e) => {
    e.stopPropagation();
    els.onboardBtn.textContent = "Learning…";
    const res = await api.harvestAuto();
    els.onboardBtn.hidden = true;
    els.pill.classList.remove("show-onboard");
    if (res && res.new_pairs_added >= 0) {
      showToast(`Learned ${res.total_examples || res.new_pairs_added} follow-ups`, { durationMs: 2800 });
      await loadProfiles();
    } else {
      showToast("Open Studio to import history", { isError: true });
    }
  });
  els.refinedBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (pendingTier1) {
      const next = pendingTier1;
      renderPrediction(next, { tier: 1, isUpgrade: true, prevText: currentPrediction?.primary || "" });
    }
  });

  const runCapture = async (e) => {
    e?.stopPropagation();
    if (!api) return;
    if (!currentPrediction) setState("drafting");
    const res = await api.capture();
    if (!res || res.ok === false || res.detail || res.error) {
      setState(currentPrediction ? "active" : "idle");
      showToast(res?.error || res?.detail || "Copy an AI reply first", { isError: true, durationMs: 2800 });
    }
  };
  els.predictBtn.addEventListener("click", runCapture);
  els.refreshBtn.addEventListener("click", runCapture);
  els.idleStudioBtn.addEventListener("click", (e) => { e.stopPropagation(); api?.openStudio(); });
  els.editBtn.addEventListener("click", (e) => { e.stopPropagation(); enterInlineEdit(); });
  els.copyBtn.addEventListener("click", async (e) => {
    e.stopPropagation();
    if (!currentPrediction) return;
    await api?.copyText(currentPrediction.primary);
    showToast("Copied", { durationMs: 1400 });
  });
  els.themeBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    themeOverride = els.pill.dataset.theme === "dark" ? "light" : "dark";
    syncTheme();
  });
  els.dismissBtn.addEventListener("click", async (e) => {
    e.stopPropagation();
    currentPrediction = null;
    pendingTier1 = null;
    els.refinedBtn.hidden = true;
    setState("idle");
    await api?.dismiss();
  });
  els.primaryBtn.addEventListener("click", () => doAccept("primary"));

  els.inlineEdit.addEventListener("keydown", async (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const val = els.inlineEdit.value.trim();
      exitInlineEdit();
      if (val) await doAccept("primary", val);
    } else if (e.key === "Escape") {
      e.preventDefault();
      exitInlineEdit();
    }
  });
  els.inlineEdit.addEventListener("blur", () => {
    if (isEditing) exitInlineEdit();
  });

  // Main-process IPC events
  api?.onEdge((edge) => { els.stage.dataset.edge = edge; });
  api?.onFlash((action) => {
    if (action === "primary") {
      els.pill.classList.add("flash-primary");
      setTimeout(() => els.pill.classList.remove("flash-primary"), 140);
    } else if (action === "alt_0" || action === "alt_1") {
      const el = els.altsContainer.querySelector(`[data-choice="${action}"]`);
      if (el) { el.classList.add("flash-alt"); setTimeout(() => el.classList.remove("flash-alt"), 160); }
    }
  });
  api?.onEditInline(() => enterInlineEdit());
  api?.onToggleSnooze(async () => {
    const mins = snoozedUntil > Date.now() / 1000 ? 0 : 15;
    await api?.snooze(mins);
  });
  api?.onResume(() => {
    wsRetryMs = 300;
    connectWs();
  });
  api?.onShortcutConflicts((list) => {
    if (Array.isArray(list) && list.length) {
      showToast(`Hotkey in use: ${list[0]}`, { isError: true, durationMs: 3600 });
    }
  });

  updateTooltips();
  renderShortcut(null);
  syncTheme();
  connectWs();
})();
