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
    voiceBtn: document.getElementById("voiceBtn"),
    refinedBtn: document.getElementById("refinedBtn"),
    metaHint: document.getElementById("metaHint"),
    refreshBtn: document.getElementById("refreshBtn"),
    editBtn: document.getElementById("editBtn"),
    dismissBtn: document.getElementById("dismissBtn"),
    primaryBtn: document.getElementById("primaryBtn"),
    primaryText: document.getElementById("primaryText"),
    shortcutPill: document.getElementById("shortcutPill"),
    inlineEdit: document.getElementById("inlineEdit"),
    altsContainer: document.getElementById("altsContainer"),
    toastRail: document.getElementById("toastRail"),
    toastText: document.getElementById("toastText"),
    toastAction: document.getElementById("toastAction"),
    flightPill: document.getElementById("flightPill"),
    flightText: document.getElementById("flightText"),
  };

  const SHIFT_SVG = `<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.35" stroke-linejoin="round"><path d="M6 1.8L10.3 6.2H7.8v4H4.2v-4H1.7L6 1.8Z"/></svg>`;

  let activeWindow = null;
  let lastAnchor = null;
  let currentPrediction = null;
  let pendingTier1 = null;
  let profiles = [];
  let activeProfileId = null;
  let tabIsArmed = false;
  let selectedIndex = 0;
  let isAccepting = false;
  let isHovered = false;
  let hoverLockTimer = null;
  let upgradeLocked = false;
  let isEditing = false;
  let snoozedUntil = 0;
  let lastBootId = "";
  let lastSeq = -1;
  let lastTier = -1;
  let lastToastPredId = "";
  let toastTimer = null;
  let toastHardTimer = null;
  let toastDelayTimer = null;
  let hideTimer = null;
  let draftingWatchdog = null;
  let flightEndAt = 0;
  let ws = null;
  let wsRetryMs = 300;
  let wsTimer = null;
  let dragging = false;

  function renderIdleState() {
    clearTimeout(toastTimer);
    clearTimeout(toastHardTimer);
    clearTimeout(toastDelayTimer);
    clearTimeout(hideTimer);
    flightEndAt = 0;
    els.flightPill?.classList.remove("flying");
    els.shortcutPill?.classList.remove("key-pressed");
    currentPrediction = null;
    pendingTier1 = null;
    isEditing = false;
    resetInteractionState();
    els.toastRail.hidden = true;
    els.inlineEdit.hidden = true;
    els.refinedBtn.hidden = true;
    els.primaryBtn.hidden = false;
    els.altsContainer.innerHTML = "";
    els.metaHint.textContent = "";
    els.primaryText.textContent = "prompt4me ready — copy an AI reply";
    els.shortcutPill.className = "shortcut-pill";
    els.shortcutPill.textContent = IS_MAC ? "⌘⌥P" : "Ctrl+Alt+P";
    els.pill.classList.remove("exiting");
    setState("idle");
    els.pill.classList.add("visible");
  }

  function setState(st) {
    els.pill.dataset.state = st;
    if (st === "drafting" || st === "active") {
      els.pill.classList.remove("exiting");
      els.pill.classList.add("visible");
    }
    if (st !== "drafting") {
      clearTimeout(draftingWatchdog);
    } else {
      clearTimeout(draftingWatchdog);
      draftingWatchdog = setTimeout(() => {
        if (els.pill.dataset.state === "drafting" && !currentPrediction) {
          dissolveAndHide();
        }
      }, 8000);
    }
  }

  function resetInteractionState() {
    isHovered = false;
    isAccepting = false;
    selectedIndex = 0;
    upgradeLocked = false;
    clearTimeout(hoverLockTimer);
    els.pill.classList.remove("is-hovered");
    api?.setHoverState(false);
    api?.setSelectedChoice("primary");
  }

  function dissolveAndHide() {
    clearTimeout(hideTimer);
    clearTimeout(toastTimer);
    clearTimeout(toastHardTimer);
    clearTimeout(toastDelayTimer);
    flightEndAt = 0;
    els.flightPill?.classList.remove("flying");
    els.shortcutPill?.classList.remove("key-pressed");
    currentPrediction = null;
    pendingTier1 = null;
    resetInteractionState();
    els.refinedBtn.hidden = true;
    els.pill.classList.add("exiting");
    hideTimer = setTimeout(() => {
      els.pill.classList.remove("visible", "exiting");
      setState("idle");
      api?.hidePill();
    }, 135);
  }

  function renderShortcut(altNum = null, { preferTab = false } = {}) {
    const mod = IS_MAC ? "⌘" : "Ctrl";
    if (altNum !== null) {
      els.shortcutPill.className = "shortcut-pill alt-hl";
      els.shortcutPill.textContent =
        preferTab && tabIsArmed ? "Tab ⇥" : `${mod} ${IS_MAC ? "⌥" : "Alt"} ${altNum}`;
      return;
    }
    els.shortcutPill.className = "shortcut-pill";
    if (tabIsArmed) {
      els.shortcutPill.textContent = "Tab ⇥";
    } else {
      els.shortcutPill.innerHTML = `${mod} ${SHIFT_SVG} Space`;
    }
  }

  function syncTheme(win) {
    const isTerm = Boolean((win && win.is_terminal) || (activeWindow && activeWindow.is_terminal));
    els.pill.dataset.theme = isTerm ? "dark" : "light";
  }

  function updateTooltips() {
    const mod = IS_MAC ? "⌘⌥" : "Ctrl+Alt+";
    els.refreshBtn.title = `Regenerate (${mod}P)`;
    els.editBtn.title = `Quick-edit draft (${mod}E)`;
  }

  function formatSpeedMeta(tel) {
    if (!tel) return "";
    if (tel.tier === "cache") return `${Number(tel.latency_ms || 0).toFixed(1)}ms`;
    if (tel.tier === "instant") return `${Math.round(tel.latency_ms || 0)}ms`;
    const kv = tel.cache_hit_ratio ? ` · ${Math.round(tel.cache_hit_ratio * 100)}% KV` : "";
    return `${Math.round(tel.ttfa_ms || 0)}ms${kv}`;
  }

  function showToast(msg, { isError = false, actionLabel = "", onAction = null, durationMs = 1800 } = {}) {
    clearTimeout(toastTimer);
    clearTimeout(toastHardTimer);
    clearTimeout(hideTimer);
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
    setState(isError ? "error" : "injected");

    const scheduleDismiss = (delay) => {
      clearTimeout(toastTimer);
      toastTimer = setTimeout(() => {
        if (isHovered) {
          scheduleDismiss(600);
          return;
        }
        els.toastRail.hidden = true;
        dissolveAndHide();
      }, delay);
    };
    scheduleDismiss(durationMs);

    // Guarantee toast always dissolves within 3.8s even if pointer remains parked over it.
    toastHardTimer = setTimeout(() => {
      els.toastRail.hidden = true;
      dissolveAndHide();
    }, Math.max(durationMs, 3800));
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

  function applySelectedChoice(idx) {
    if (!currentPrediction) return;
    const alts = (currentPrediction.alternates || []).slice(0, 2);
    const total = 1 + alts.length;
    selectedIndex = ((idx % total) + total) % total;
    const choice = selectedIndex === 0 ? "primary" : `alt_${selectedIndex - 1}`;
    const displayText = selectedIndex === 0 ? (currentPrediction.primary || "") : (alts[selectedIndex - 1] || "");
    els.primaryText.textContent = displayText;
    els.primaryText.classList.remove("hero-slide");
    void els.primaryText.offsetWidth;
    els.primaryText.classList.add("hero-slide");
    els.altsContainer.querySelectorAll(".alt-item").forEach((el, i) => {
      el.classList.toggle("selected", i === selectedIndex - 1);
    });
    renderShortcut(selectedIndex === 0 ? null : selectedIndex, { preferTab: true });
    api?.setSelectedChoice(choice);
  }

  function renderPrediction(pred, { tier = 1, isUpgrade = false, isFinal = false, prevText = "", anchor = null, win = null } = {}) {
    clearTimeout(toastTimer);
    clearTimeout(toastHardTimer);
    clearTimeout(toastDelayTimer);
    clearTimeout(hideTimer);
    flightEndAt = 0;
    els.flightPill?.classList.remove("flying");
    els.shortcutPill?.classList.remove("key-pressed");
    if (!isUpgrade) {
      resetInteractionState();
    } else {
      isAccepting = false;
      selectedIndex = 0;
      api?.setSelectedChoice("primary");
    }
    currentPrediction = pred;
    pendingTier1 = null;
    els.refinedBtn.hidden = true;
    els.toastRail.hidden = true;
    els.inlineEdit.hidden = true;
    els.primaryBtn.hidden = false;
    isEditing = false;

    if (win) activeWindow = win;
    if (anchor) lastAnchor = anchor;
    const isTerm = Boolean((win && win.is_terminal) || (pred.surface === "terminal"));
    els.pill.dataset.surface = pred.surface || (activeWindow && activeWindow.surface) || "generic";
    els.pill.dataset.theme = isTerm ? "dark" : "light";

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
          applySelectedChoice(selectedIndex);
        }
      });
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        doAccept(`alt_${idx}`);
      });
      els.altsContainer.appendChild(btn);
    });

    setState(tier === 0 && !isFinal ? "drafting" : "active");

    // Pop the sleek bar directly ABOVE the active prompt box and arm Tab (except terminals)!
    api?.presentAtAnchor({
      anchor: lastAnchor,
      isTerminal: isTerm,
      predictionId: pred.prediction_id || "",
      armTab: true,
      isUpgrade: Boolean(isUpgrade),
    });
  }

  function handleIncomingPrediction(data, tierNum, { isFinal = false } = {}) {
    if (!data || !data.prediction) return;
    if (data.scope && data.scope !== "desktop") return;
    if (snoozedUntil > Date.now() / 1000 && data.source_event !== "undo") return;
    const seq = Number(data.request_seq ?? 0);
    if (seq < lastSeq) return;
    if (seq === lastSeq && tierNum < lastTier) return;
    if (data.target_window) {
      activeWindow = data.target_window;
      syncTheme(data.target_window);
    }
    if (data.anchor) {
      lastAnchor = data.anchor;
    }

    if (isFinal && seq === lastSeq && currentPrediction && data.prediction.primary === currentPrediction.primary) {
      currentPrediction = data.prediction;
      els.metaHint.textContent = formatSpeedMeta(data.prediction.telemetry);
      lastTier = Math.max(lastTier, tierNum);
      setState("active");
      return;
    }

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
    renderPrediction(data.prediction, {
      tier: tierNum,
      isUpgrade: Boolean(isSameSeqUpgrade),
      isFinal,
      prevText,
      anchor: data.anchor || lastAnchor,
      win: data.target_window || activeWindow,
    });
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
      await api.capture();
    }
  }

  function getChoiceText(choice = "primary", customText = "") {
    if (customText) return customText;
    if (!currentPrediction) return "";
    if (choice === "alt_0") return (currentPrediction.alternates || [])[0] || currentPrediction.primary || "";
    if (choice === "alt_1") return (currentPrediction.alternates || [])[1] || currentPrediction.primary || "";
    return currentPrediction.primary || "";
  }

  function launchFlight(choice = "primary", customText = "") {
    const text = getChoiceText(choice, customText);
    isAccepting = true;
    els.shortcutPill?.classList.add("key-pressed");
    if (!text || !els.flightPill || !els.flightText) return;
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches) return;
    if (els.pill.dataset.state === "launching") return;
    els.flightText.textContent = text;
    els.pill.dataset.state = "launching";
    els.flightPill.classList.remove("flying");
    void els.flightPill.offsetWidth;
    els.flightPill.classList.add("flying");
    flightEndAt = Date.now() + 235;
  }

  async function doAccept(choice = "primary", customText = "") {
    if (!api) return;
    const predId = currentPrediction?.prediction_id || "";
    const flashEl = choice === "primary" ? els.pill : els.altsContainer.querySelector(`[data-choice="${choice}"]`);
    if (flashEl) {
      flashEl.classList.add(choice === "primary" ? "flash-primary" : "flash-alt");
      setTimeout(() => flashEl.classList.remove("flash-primary", "flash-alt"), 130);
    }
    launchFlight(choice, customText);
    await new Promise((r) => setTimeout(r, 75));
    const res = await api.accept(choice, customText, predId);
    if (res && res.ok) {
      handleInjected(res);
    } else if (res && res.error) {
      showToast(res.error, { isError: true, durationMs: 2600 });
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
    const waitMs = Math.max(0, flightEndAt - Date.now());
    clearTimeout(toastDelayTimer);
    const present = () => {
      els.flightPill?.classList.remove("flying");
      els.shortcutPill?.classList.remove("key-pressed");
      showToast("✓ Filled", {
        actionLabel: payload.can_undo ? "Undo" : "",
        onAction: payload.can_undo ? () => api.undo() : null,
        durationMs: 1850,
      });
    };
    if (waitMs > 0) {
      toastDelayTimer = setTimeout(present, waitMs);
    } else {
      present();
    }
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
      return;
    }

    ws.addEventListener("open", () => {
      wsRetryMs = 300;
      loadProfiles();
    });

    ws.addEventListener("message", (evt) => {
      let msg;
      try { msg = JSON.parse(evt.data); } catch { return; }
      const { event, data } = msg || {};

      if (event === "hello") {
        if (data.boot_id && data.boot_id !== lastBootId) {
          lastBootId = data.boot_id;
          lastSeq = -1;
          lastTier = -1;
        }
        if (data.active_window) {
          activeWindow = data.active_window;
          syncTheme(data.active_window);
        }
        if (data.anchor) lastAnchor = data.anchor;
        if (data.snoozed_until) snoozedUntil = data.snoozed_until;
        if (typeof data.request_seq === "number" && data.request_seq > lastSeq) {
          lastSeq = data.request_seq - 1;
        }
      } else if (event === "active_window") {
        activeWindow = data;
        if (data.anchor) lastAnchor = data.anchor;
        syncTheme(data);
      } else if (event === "desktop_hide") {
        dissolveAndHide();
      } else if (event === "desktop_draft") {
        handleIncomingPrediction(data, 0, { isFinal: Boolean(data.final) });
      } else if (event === "desktop_prediction") {
        handleIncomingPrediction(data, data.tier === 1 ? 1 : 0, { isFinal: data.final !== false });
      } else if (event === "injected") {
        handleInjected(data);
      } else if (event === "snooze_changed") {
        snoozedUntil = Number(data.snoozed_until || 0);
        if (snoozedUntil > Date.now() / 1000) dissolveAndHide();
      } else if (event === "profile_changed" || event === "dna_imported" || event === "history_imported" || event === "web_sync_imported") {
        loadProfiles();
      }
    });

    ws.addEventListener("close", () => {
      ws = null;
      wsTimer = setTimeout(connectWs, wsRetryMs);
      wsRetryMs = Math.min(4000, Math.round(wsRetryMs * 1.6));
    });
    ws.addEventListener("error", () => {
      try { ws.close(); } catch (_) {}
    });
  }

  // Click-through everywhere outside the glass strip!
  els.pill.addEventListener("mouseenter", () => {
    isHovered = true;
    els.pill.classList.add("is-hovered");
    api?.setHoverState(true);
    clearTimeout(hoverLockTimer);
    hoverLockTimer = setTimeout(() => { upgradeLocked = true; }, 120);
    api?.setClickThrough(false);
  });

  els.pill.addEventListener("mouseleave", () => {
    isHovered = false;
    els.pill.classList.remove("is-hovered");
    api?.setHoverState(false);
    clearTimeout(hoverLockTimer);
    upgradeLocked = false;
    if (!dragging && !isEditing) api?.setClickThrough(true);
    if (els.pill.dataset.state === "injected" || els.pill.dataset.state === "error") {
      setTimeout(() => {
        if (!isHovered && (els.pill.dataset.state === "injected" || els.pill.dataset.state === "error")) {
          els.toastRail.hidden = true;
          dissolveAndHide();
        }
      }, 350);
    }
  });

  // Top grab handle nudge / double-click snap
  els.dragBar.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    dragging = true;
    api?.setClickThrough(false);
    api?.dragStart();
    try { els.dragBar.setPointerCapture(e.pointerId); } catch (_) {}
  });
  els.dragBar.addEventListener("pointermove", () => {
    if (dragging) api?.dragMove();
  });
  const endDrag = (e) => {
    if (!dragging) return;
    dragging = false;
    api?.dragEnd();
    try { els.dragBar.releasePointerCapture(e.pointerId); } catch (_) {}
    if (!isHovered && !isEditing) api?.setClickThrough(true);
  };
  els.dragBar.addEventListener("pointerup", endDrag);
  els.dragBar.addEventListener("pointercancel", endDrag);
  els.dragBar.addEventListener("dblclick", () => api?.snapPosition());

  const currentChoiceKey = () => (selectedIndex === 0 ? "primary" : `alt_${selectedIndex - 1}`);

  async function triggerIdleCapture() {
    if (!api) return;
    const res = await api.capture();
    if (res && res.ok === false) {
      showToast(res.error || "Copy any AI reply first", { isError: true, durationMs: 3000 });
    }
  }

  // 1-click autofill on primary text OR keycap (uses currently cycled choice, or captures when idle)
  els.primaryBtn.addEventListener("click", () => {
    if (!currentPrediction) {
      triggerIdleCapture();
      return;
    }
    doAccept(currentChoiceKey());
  });
  els.shortcutPill.addEventListener("click", () => {
    if (!currentPrediction) {
      triggerIdleCapture();
      return;
    }
    doAccept(currentChoiceKey());
  });
  els.voiceBtn.addEventListener("click", cycleVoice);
  els.refinedBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (pendingTier1) {
      renderPrediction(pendingTier1, { tier: 1, isUpgrade: true, isFinal: true, prevText: currentPrediction?.primary || "" });
    }
  });
  els.refreshBtn.addEventListener("click", async (e) => {
    e.stopPropagation();
    setState("drafting");
    await api.capture();
  });
  els.editBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    enterInlineEdit();
  });
  els.dismissBtn.addEventListener("click", async (e) => {
    e.stopPropagation();
    await api.dismiss();
    dissolveAndHide();
  });

  els.inlineEdit.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const custom = els.inlineEdit.value.trim();
      exitInlineEdit();
      if (custom) doAccept("primary", custom);
    } else if (e.key === "Escape") {
      e.preventDefault();
      exitInlineEdit();
    }
  });
  els.inlineEdit.addEventListener("blur", () => {
    if (isEditing) exitInlineEdit();
  });

  if (api) {
    api.onEdge((edge) => { els.stage.dataset.edge = edge || "bottom"; });
    api.onTabArmed((armed) => {
      if (!armed && (isAccepting || els.pill.dataset.state === "injected")) {
        return;
      }
      tabIsArmed = Boolean(armed);
      renderShortcut(selectedIndex === 0 ? null : selectedIndex, { preferTab: true });
    });
    api.onCycleChoice?.((dir) => {
      if (!currentPrediction || isEditing || !dir) return;
      applySelectedChoice(selectedIndex + (dir > 0 ? 1 : -1));
    });
    api.onHotkeyFlash((action) => {
      if (action === "primary" || action === "alt_0" || action === "alt_1") {
        launchFlight(action);
      }
      if (action === "primary") {
        els.pill.classList.add("flash-primary");
        setTimeout(() => els.pill.classList.remove("flash-primary"), 130);
      } else if (action === "alt_0" || action === "alt_1") {
        const chip = els.altsContainer.querySelector(`[data-choice="${action}"]`);
        if (chip) {
          chip.classList.add("flash-alt");
          setTimeout(() => chip.classList.remove("flash-alt"), 130);
        }
      }
    });
    api.onEditInline(() => enterInlineEdit());
    api.onToggleSnooze(async () => {
      if (snoozedUntil > Date.now() / 1000) await api.snooze(0);
      else await api.snooze(15);
    });
    api.onSystemResume(() => connectWs());
    api.onShortcutConflicts((list) => {
      if (list && list.length) showToast(`Hotkey busy: ${list[0]}`, { isError: true, durationMs: 3600 });
    });
    api.onStartupReady?.(() => {
      if (currentPrediction) return;
      showToast(`prompt4me ready · Copy a reply or ${IS_MAC ? "⌘⌥P" : "Ctrl+Alt+P"}`, {
        actionLabel: "Pin bar",
        onAction: () => api.setAlwaysShowIdle?.(true),
        durationMs: 3600,
      });
    });
    api.onShowIdle?.(() => {
      if (!currentPrediction && els.pill.dataset.state !== "injected" && els.pill.dataset.state !== "error") {
        renderIdleState();
      }
    });
    api.onToast?.((payload) => {
      if (currentPrediction) return;
      showToast(payload?.message || "", {
        isError: Boolean(payload?.isError),
        durationMs: Number(payload?.durationMs) || 3000,
      });
    });
  }

  updateTooltips();
  renderShortcut(null);
  connectWs();
})();
