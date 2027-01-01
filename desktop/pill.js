(() => {
  "use strict";

  const api = window.p4mDesktop;
  const daemonUrl = api ? api.daemonUrl : "http://127.0.0.1:47821";
  const wsUrl = daemonUrl.replace(/^http/, "ws") + "/ws/overlay";

  const els = {
    pill: document.getElementById("pill"),
    watchingLabel: document.getElementById("watchingLabel"),
    idlePredictBtn: document.getElementById("idlePredictBtn"),
    appBadge: document.getElementById("appBadge"),
    turnBadge: document.getElementById("turnBadge"),
    personaSelect: document.getElementById("personaSelect"),
    telemetryLabel: document.getElementById("telemetryLabel"),
    refreshBtn: document.getElementById("refreshBtn"),
    dismissBtn: document.getElementById("dismissBtn"),
    primaryBtn: document.getElementById("primaryBtn"),
    primaryText: document.getElementById("primaryText"),
    altsContainer: document.getElementById("altsContainer"),
    toast: document.getElementById("toast"),
  };

  let toastTimer = null;
  let activeWindow = null;

  function showToast(text) {
    els.toast.textContent = text;
    els.toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      els.toast.hidden = true;
    }, 3000);
  }

  function applyWindow(win) {
    if (!win) return;
    activeWindow = win;
    const label = win.display_label || win.title || "Desktop";
    els.appBadge.textContent = label;
    els.watchingLabel.textContent = `watching ${label}`;
    els.pill.dataset.theme = win.is_terminal ? "dark" : "light";
  }

  function applyPrediction(pred, targetWin) {
    if (targetWin) applyWindow(targetWin);
    if (!pred || !pred.primary) return;

    els.pill.dataset.mode = "active";
    els.primaryText.textContent = pred.primary;

    const ctx = pred.context || {};
    els.turnBadge.textContent = ctx.turn_stage_label || "Follow-up";

    const tel = pred.telemetry || {};
    const ms = tel.latency_ms ? `${Math.round(tel.latency_ms)}ms` : "local";
    els.telemetryLabel.textContent = `${tel.model_name || "local"} · ${ms}`;

    els.altsContainer.innerHTML = "";
    (pred.alternates || []).slice(0, 2).forEach((alt, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "alt-chip";
      btn.textContent = alt;
      btn.title = `Inject alternate ${idx + 1}`;
      btn.addEventListener("click", () => accept(`alt_${idx}`));
      els.altsContainer.appendChild(btn);
    });
  }

  async function accept(choice) {
    const res = await api.accept(choice);
    if (res && res.ok) {
      showToast(`Pre-filled into ${res.target_label || "window"}`);
    } else if (res && res.error) {
      showToast("No target window yet");
    }
  }

  async function loadProfiles() {
    try {
      const res = await fetch(`${daemonUrl}/api/v1/profile`);
      const data = await res.json();
      els.personaSelect.innerHTML = "";
      (data.profiles || []).forEach((p) => {
        const opt = document.createElement("option");
        opt.value = p.id;
        opt.textContent = p.name;
        opt.selected = p.active;
        els.personaSelect.appendChild(opt);
      });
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

  els.primaryBtn.addEventListener("click", () => accept("primary"));
  els.refreshBtn.addEventListener("click", () => api.capture());
  els.idlePredictBtn.addEventListener("click", () => api.capture());
  els.dismissBtn.addEventListener("click", () => {
    els.pill.dataset.mode = "idle";
  });
  els.personaSelect.addEventListener("change", async () => {
    await api.switchProfile(els.personaSelect.value);
    await api.capture();
  });

  loadProfiles();
  loadStatus();
  connectWS();
})();
