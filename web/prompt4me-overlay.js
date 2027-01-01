/**
 * prompt4me Embeddable Overlay SDK (Zero Browser Extension)
 *
 * Attaches two synchronized, non-destructive suggestion surfaces to any composer:
 *  1. Floating Wispr Flow pill anchored directly above the input box
 *  2. Inline ghost text rendered behind an empty transparent textarea (Codex style)
 *
 * Never auto-sends. Desktop: Tab accepts into editable draft. Mobile: Space or Tap.
 */
(function (global) {
  "use strict";

  const INTENT_LABELS = {
    refine: "Refine",
    ship: "Ship",
    probe: "Probe",
    verify: "Verify",
    pivot: "Pivot",
    simplify: "Simplify",
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  class Prompt4MeOverlayInstance {
    constructor(opts) {
      this.inputEl = opts.inputEl;
      this.composerEl = opts.composerEl;
      this.apiBase = (opts.apiBase || "").replace(/\/$/, "");
      this.getSurface = typeof opts.surface === "function" ? opts.surface : () => opts.surface || "antigravity";
      this.getMessages = opts.getMessages || (() => []);
      this.getProfileId = opts.getProfileId || (() => null);
      this.getModelId = opts.getModelId || (() => null);
      this.isMobileMode = opts.isMobileMode || (() => this.getSurface() === "mobile");
      this.onTelemetry = opts.onTelemetry || (() => {});
      this.onPrefill = opts.onPrefill || (() => {});
      this.onFeedback = opts.onFeedback || (() => {});

      this.currentPrediction = null;
      this.lastAcceptedPredicted = null;
      this.lastAssistantContext = "";
      this.isLoading = false;
      this.dismissed = false;
      this.abortController = null;
      this.prefillNoticeTimer = null;

      this._mountUI();
      this._bindEvents();
    }

    _mountUI() {
      this.composerEl.classList.add("p4m-composer-host");

      // Floating Wispr Flow pill (anchored above composer)
      this.pill = el("div", "p4m-pill");
      this.pill.setAttribute("role", "region");
      this.pill.setAttribute("aria-label", "prompt4me follow-up prediction");
      this.pill.dataset.state = "hidden";

      const mainRow = el("div", "p4m-pill-main");
      this.acceptBtn = el("button", "p4m-pill-primary");
      this.acceptBtn.type = "button";
      this.acceptBtn.title = "Accept into prompt box (never auto-sends)";

      this.indicator = el("span", "p4m-indicator");
      this.dot = el("span", "p4m-local-dot");
      this.wave = el("span", "p4m-wave");
      this.wave.setAttribute("aria-hidden", "true");
      for (let i = 0; i < 5; i += 1) {
        this.wave.appendChild(document.createElement("span"));
      }
      this.indicator.append(this.dot, this.wave);

      this.primaryText = el("span", "p4m-pill-text", "");
      this.keycap = el("kbd", "p4m-keycap", "Tab");

      this.acceptBtn.append(this.indicator, this.primaryText, this.keycap);

      const actions = el("div", "p4m-pill-actions");
      this.regenBtn = el("button", "p4m-icon-btn");
      this.regenBtn.type = "button";
      this.regenBtn.title = "Regenerate follow-up";
      this.regenBtn.setAttribute("aria-label", "Regenerate prediction");
      this.regenBtn.innerHTML =
        '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>';

      this.dismissBtn = el("button", "p4m-icon-btn");
      this.dismissBtn.type = "button";
      this.dismissBtn.title = "Dismiss (Esc)";
      this.dismissBtn.setAttribute("aria-label", "Dismiss prediction");
      this.dismissBtn.innerHTML =
        '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';

      actions.append(this.regenBtn, this.dismissBtn);
      mainRow.append(this.acceptBtn, actions);

      this.subRow = el("div", "p4m-pill-sub");
      this.altContainer = el("div", "p4m-alts");
      this.metaBadge = el("span", "p4m-meta-badge", "");
      this.subRow.append(this.altContainer, this.metaBadge);

      this.pill.append(mainRow, this.subRow);

      // Subtle post-prefill confirmation strip with crisp checkmark
      this.noticeBar = el("div", "p4m-notice");
      this.noticeBar.dataset.state = "hidden";
      this.noticeBar.innerHTML =
        '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';
      this.noticeText = el("span", "", "Pre-filled · edit freely, press Enter to send");
      this.noticeBar.appendChild(this.noticeText);

      // Insert pill & notice above the composer surface
      this.composerEl.insertBefore(this.pill, this.composerEl.firstChild);
      this.composerEl.insertBefore(this.noticeBar, this.pill.nextSibling);

      // Inline ghost mirror wrapped cleanly around textarea
      const parent = this.inputEl.parentElement;
      if (parent && !parent.classList.contains("p4m-input-wrap")) {
        const wrap = el("div", "p4m-input-wrap");
        parent.insertBefore(wrap, this.inputEl);
        this.ghostEl = el("div", "p4m-ghost");
        this.ghostEl.setAttribute("aria-hidden", "true");
        wrap.append(this.ghostEl, this.inputEl);
        this.inputEl.classList.add("p4m-input");
      }
      this._updateKeycapLabel();
    }

    _updateKeycapLabel() {
      const mobile = this.isMobileMode();
      this.keycap.textContent = mobile ? "Tap / Space" : "Tab";
      this.pill.dataset.mobile = mobile ? "true" : "false";
    }

    _bindEvents() {
      this.acceptBtn.addEventListener("click", () => {
        if (this.currentPrediction && this.currentPrediction.primary) {
          this.accept(this.currentPrediction.primary, "primary");
        }
      });

      this.regenBtn.addEventListener("click", () => {
        this.predict({ temperature: 0.72, force: true });
      });

      this.dismissBtn.addEventListener("click", () => {
        this.dismiss(true);
      });

      this.inputEl.addEventListener("keydown", (e) => {
        if (this.currentPrediction && !this.dismissed) {
          const isEmpty = this.inputEl.value.trim().length === 0;
          if (e.key === "Tab" && isEmpty) {
            e.preventDefault();
            this.accept(this.currentPrediction.primary, "tab");
            return;
          }
          if (e.key === " " && isEmpty && this.isMobileMode()) {
            e.preventDefault();
            this.accept(this.currentPrediction.primary, "space");
            return;
          }
          if (e.key === "Escape") {
            e.preventDefault();
            this.dismiss(true);
            return;
          }
        }
      });

      this.inputEl.addEventListener("input", () => {
        this._syncGhost();
        if (this.inputEl.value.length > 0 && !this.lastAcceptedPredicted) {
          this.pill.dataset.state = "quiet";
        } else if (this.inputEl.value.length === 0 && this.currentPrediction && !this.dismissed) {
          this.pill.dataset.state = "ready";
        }
      });
    }

    _syncGhost() {
      if (!this.ghostEl) return;
      const val = this.inputEl.value;
      if (!val && this.currentPrediction && !this.dismissed && !this.isLoading) {
        this.ghostEl.textContent = this.currentPrediction.primary;
        this.ghostEl.dataset.visible = "true";
        this.inputEl.dataset.hasGhost = "true";
      } else {
        this.ghostEl.textContent = "";
        this.ghostEl.dataset.visible = "false";
        this.inputEl.dataset.hasGhost = "false";
      }
    }

    showNotice(text) {
      this.noticeText.textContent = text;
      this.noticeBar.dataset.state = "visible";
      clearTimeout(this.prefillNoticeTimer);
      this.prefillNoticeTimer = setTimeout(() => {
        this.noticeBar.dataset.state = "hidden";
      }, 2800);
    }

    accept(text, via = "click") {
      if (!text) return;
      this.lastAcceptedPredicted = text;
      this.inputEl.value = text;
      this.inputEl.focus();
      const len = text.length;
      if (this.inputEl.setSelectionRange) {
        this.inputEl.setSelectionRange(len, len);
      }
      this.inputEl.dispatchEvent(new Event("input", { bubbles: true }));
      this.pill.dataset.state = "hidden";
      this._syncGhost();
      this.showNotice(
        via === "tab"
          ? "Pre-filled via Tab · edit freely, then press Enter"
          : via === "space"
          ? "Pre-filled via Space · edit freely, then tap Send"
          : "Pre-filled · edit freely, then press Enter"
      );
      this.onPrefill({ text, via, prediction: this.currentPrediction });
    }

    consumeSubmission(submittedText) {
      const assistantCtx = this.lastAssistantContext;
      const predText = this.lastAcceptedPredicted || (this.currentPrediction ? this.currentPrediction.primary : "");
      let action = "manual";
      if (this.lastAcceptedPredicted) {
        action = submittedText.trim() === this.lastAcceptedPredicted.trim() ? "accepted" : "accepted_edited";
      }
      this.lastAcceptedPredicted = null;
      this.noticeBar.dataset.state = "hidden";

      if (assistantCtx && submittedText.trim()) {
        const msgs = (this.getMessages() || []).filter((m) => m.role === "user");
        const lastMsg = msgs[msgs.length - 1];
        const priorUsers =
          lastMsg && lastMsg.content.trim() === submittedText.trim()
            ? msgs.slice(0, -1)
            : msgs;
        const turnNumber = Math.max(2, priorUsers.length + 1);
        const priorUserPrompt = priorUsers.length >= 1 ? priorUsers[priorUsers.length - 1].content.trim() : "";

        fetch(`${this.apiBase}/api/v1/feedback`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            profile_id: this.getProfileId(),
            surface: this.getSurface(),
            action,
            assistant_context: assistantCtx,
            predicted_text: predText,
            final_text: submittedText.trim(),
            turn_number: turnNumber,
            prior_user_prompt: priorUserPrompt,
          }),
        })
          .then((r) => (r.ok ? r.json() : null))
          .then((data) => {
            if (data) this.onFeedback({ action, data });
          })
          .catch(() => {});
      }
      this.clear();
    }

    dismiss(sendFeedback = false) {
      this.dismissed = true;
      this.pill.dataset.state = "hidden";
      this._syncGhost();
      if (sendFeedback && this.currentPrediction && this.lastAssistantContext) {
        const ctx = this.currentPrediction.context || {};
        fetch(`${this.apiBase}/api/v1/feedback`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            profile_id: this.getProfileId(),
            surface: this.getSurface(),
            action: "dismissed",
            assistant_context: this.lastAssistantContext,
            predicted_text: this.currentPrediction.primary,
            final_text: "",
            turn_number: ctx.next_turn_number || 2,
            prior_user_prompt: ctx.previous_user_prompt || "",
          }),
        }).catch(() => {});
      }
    }

    clear() {
      if (this.abortController) {
        this.abortController.abort();
        this.abortController = null;
      }
      this.currentPrediction = null;
      this.isLoading = false;
      this.dismissed = false;
      this.pill.dataset.state = "hidden";
      this._syncGhost();
    }

    refreshKeycap() {
      this._updateKeycapLabel();
    }

    renderPrediction(data) {
      this.currentPrediction = data;
      this.dismissed = false;
      this.isLoading = false;
      this._updateKeycapLabel();

      this.primaryText.textContent = data.primary;
      this.altContainer.innerHTML = "";
      (data.alternates || []).slice(0, 2).forEach((alt, idx) => {
        const chip = el("button", "p4m-alt-chip");
        chip.type = "button";
        chip.title = "Pre-fill this alternate follow-up";
        const num = el("span", "p4m-alt-idx", String(idx + 1));
        const txt = el("span", "p4m-alt-label", alt);
        chip.append(num, txt);
        chip.addEventListener("click", () => this.accept(alt, "alternate"));
        this.altContainer.appendChild(chip);
      });

      const tel = data.telemetry || {};
      const ctx = data.context || {};
      const n = ctx.next_turn_number || 2;
      const turnLabel = ctx.turn_stage_label
        ? (n <= 2 ? "T2 · Steer" : n === 3 ? "T3 · Verify" : `T${n} · Ship`)
        : (INTENT_LABELS[data.intent] || "Follow-up");
      const ms = tel.latency_ms
        ? tel.latency_ms >= 1000
          ? `${(tel.latency_ms / 1000).toFixed(1)}s`
          : `${Math.round(tel.latency_ms)}ms`
        : "local";
      const modelShort = tel.model_name || "local LLM";
      this.metaBadge.textContent = `${turnLabel} · ${modelShort} · ${ms}`;

      const hasText = this.inputEl.value.trim().length > 0;
      this.pill.dataset.state = hasText ? "quiet" : "ready";
      this._syncGhost();
      this.onTelemetry(data);
    }

    async predict(opts = {}) {
      const messages = this.getMessages() || [];
      const lastAssistant = [...messages].reverse().find((m) => m.role === "assistant");
      if (!lastAssistant) {
        this.clear();
        return null;
      }

      if (this.abortController) {
        this.abortController.abort();
      }
      const controller = new AbortController();
      this.abortController = controller;

      this.lastAssistantContext = lastAssistant.content;
      this.lastAcceptedPredicted = null;
      this.dismissed = false;
      this.isLoading = true;
      this._updateKeycapLabel();

      this.primaryText.textContent = "Drafting your next reply locally…";
      this.altContainer.innerHTML = "";
      this.metaBadge.textContent = "local LLM · zero API key";
      this.pill.dataset.state = "loading";
      this._syncGhost();

      try {
        const res = await fetch(`${this.apiBase}/api/v1/predict`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body: JSON.stringify({
            surface: this.getSurface(),
            messages,
            draft_prefix: this.inputEl.value.trim(),
            profile_id: this.getProfileId(),
            model_id: this.getModelId(),
            temperature: opts.temperature ?? 0.35,
          }),
        });
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        const data = await res.json();
        if (controller.signal.aborted) return null;
        this.renderPrediction(data);
        return data;
      } catch (err) {
        if (err && err.name === "AbortError") return null;
        this.isLoading = false;
        this.primaryText.textContent = "Local engine unavailable — retry";
        this.metaBadge.textContent = "offline";
        this.pill.dataset.state = "ready";
        this._syncGhost();
        return null;
      }
    }
  }

  global.Prompt4MeOverlay = {
    attach(opts) {
      return new Prompt4MeOverlayInstance(opts);
    },
  };
})(window);
