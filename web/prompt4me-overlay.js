/**
 * prompt4me Embeddable Overlay SDK (Zero Browser Extension)
 *
 * Features:
 * - SSE streaming (`/api/v1/predict/stream`): paints Tier-0 Instant in <10ms, upgrades smoothly via Tier-1 LLM
 * - Zero double-echo: shows primary in pill when empty; inline ghost text STRICTLY for 0ms client prefix-matching
 * - Anti-jitter upgrade lock: never jumps text under hovered cursor, cycling, or active typing
 * - Full keyboard map: Tab, Alt+Right (next word), Alt+]/[ (cycle), Alt+1/2, Ctrl/Cmd+Z undo, Esc, Alt+R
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
      this.pendingTier1 = null;
      this.candidatePool = [];
      this.cycleIndex = 0;
      this.lastAcceptedPredicted = null;
      this.lastUndoSnapshot = null;
      this.lastAssistantContext = "";
      this.isLoading = false;
      this.isError = false;
      this.dismissed = false;
      this.hovered = false;
      this.hoverLockTimer = null;
      this.upgradeLocked = false;
      this.abortController = null;
      this.prefillNoticeTimer = null;
      this.requestSeq = 0;
      this.activeSuffixMatch = "";
      this._pendingCommit = null;

      this._mountUI();
      this._bindEvents();
    }

    _mountUI() {
      this.composerEl.classList.add("p4m-composer-host");

      this.pill = el("div", "p4m-pill");
      this.pill.setAttribute("role", "region");
      this.pill.setAttribute("aria-live", "polite");
      this.pill.setAttribute("aria-label", "prompt4me follow-up prediction");
      this.pill.dataset.state = "hidden";

      const mainRow = el("div", "p4m-pill-main");
      this.acceptBtn = el("button", "p4m-pill-primary");
      this.acceptBtn.type = "button";
      this.acceptBtn.title = "Accept into draft (never auto-sends)";

      this.indicator = el("span", "p4m-indicator");
      this.dot = el("span", "p4m-local-dot");
      this.dot.setAttribute("aria-hidden", "true");
      this.dot.innerHTML =
        '<svg viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M3 2.75v3.1a2.6 2.6 0 0 0 2.6 2.6H11"/><path d="M8.5 5.95 11.2 8.45 8.5 10.95"/></svg>';
      this.wave = el("span", "p4m-wave");
      this.wave.setAttribute("aria-hidden", "true");
      for (let i = 0; i < 5; i += 1) {
        this.wave.appendChild(document.createElement("span"));
      }
      this.indicator.append(this.dot, this.wave);

      this.primaryText = el("span", "p4m-pill-text", "");
      this.keycap = el("kbd", "p4m-keycap", "Tab ⇥");
      this.acceptBtn.append(this.indicator, this.primaryText, this.keycap);

      const actions = el("div", "p4m-pill-actions");
      this.refinedBtn = el("button", "p4m-refined-btn", "Refined");
      this.refinedBtn.type = "button";
      this.refinedBtn.hidden = true;
      this.refinedBtn.title = "Apply refined local LLM draft";

      this.regenBtn = el("button", "p4m-icon-btn");
      this.regenBtn.type = "button";
      this.regenBtn.title = "Regenerate (Alt+R)";
      this.regenBtn.setAttribute("aria-label", "Regenerate prediction");
      this.regenBtn.innerHTML =
        '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>';

      this.dismissBtn = el("button", "p4m-icon-btn");
      this.dismissBtn.type = "button";
      this.dismissBtn.title = "Dismiss (Esc)";
      this.dismissBtn.setAttribute("aria-label", "Dismiss prediction");
      this.dismissBtn.innerHTML =
        '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';

      actions.append(this.refinedBtn, this.regenBtn, this.dismissBtn);
      mainRow.append(this.acceptBtn, actions);

      this.subRow = el("div", "p4m-pill-sub");
      this.altContainer = el("div", "p4m-alts");
      this.metaBadge = el("span", "p4m-meta-badge", "");
      this.subRow.append(this.altContainer, this.metaBadge);

      this.anchorCaret = el("span", "p4m-anchor-caret");
      this.anchorCaret.setAttribute("aria-hidden", "true");

      this.pill.append(mainRow, this.subRow, this.anchorCaret);

      this.noticeBar = el("div", "p4m-notice");
      this.noticeBar.dataset.state = "hidden";
      this.noticeBar.innerHTML =
        '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';
      this.noticeText = el("span", "", "Filled · edit freely");
      this.noticeBar.appendChild(this.noticeText);

      this.composerEl.insertBefore(this.pill, this.composerEl.firstChild);
      this.composerEl.insertBefore(this.noticeBar, this.pill.nextSibling);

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
      this.keycap.textContent = mobile ? "Tap" : "Tab ⇥";
      this.pill.dataset.mobile = mobile ? "true" : "false";
    }

    _allCandidates() {
      if (!this.currentPrediction) return [];
      return [this.currentPrediction.primary, ...(this.currentPrediction.alternates || [])].filter(Boolean);
    }

    _activeCandidateText() {
      const list = this._allCandidates();
      if (!list.length) return "";
      return list[Math.min(this.cycleIndex, list.length - 1)] || list[0];
    }

    _bindEvents() {
      this.pill.addEventListener("mouseenter", () => {
        this.hovered = true;
        clearTimeout(this.hoverLockTimer);
        this.hoverLockTimer = setTimeout(() => { this.upgradeLocked = true; }, 60);
      });
      this.pill.addEventListener("mouseleave", () => {
        this.hovered = false;
        clearTimeout(this.hoverLockTimer);
        this.upgradeLocked = false;
        if (this.pendingTier1 && this.currentPrediction) {
          const next = this.pendingTier1;
          this.pendingTier1 = null;
          this.refinedBtn.hidden = true;
          this.renderPrediction(next, { isUpgrade: true });
        }
      });

      this.refinedBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (this.pendingTier1) {
          const next = this.pendingTier1;
          this.pendingTier1 = null;
          this.refinedBtn.hidden = true;
          this.renderPrediction(next, { isUpgrade: true });
        }
      });

      this.acceptBtn.addEventListener("click", () => {
        if (this.isError) {
          this.predict({ force: true, bypassCache: true });
          return;
        }
        if (this.isLoading || !this.currentPrediction) return;
        this.accept(this._activeCandidateText(), "primary");
      });

      this.regenBtn.addEventListener("click", () => {
        this.predict({ temperature: 0.65, force: true, bypassCache: true });
      });

      this.dismissBtn.addEventListener("click", () => {
        this.dismiss(true);
      });

      this.inputEl.addEventListener("scroll", () => {
        if (this.ghostEl) this.ghostEl.scrollTop = this.inputEl.scrollTop;
      });

      this.inputEl.addEventListener("keydown", (e) => {
        if (this._pendingCommit) {
          this._flushPendingAccept();
        }
        // Alt+R regenerates anytime
        if (e.altKey && e.key.toLowerCase() === "r") {
          e.preventDefault();
          this.predict({ temperature: 0.65, force: true, bypassCache: true });
          return;
        }

        // Ctrl/Cmd+Z immediately after accepting restores prior draft and resurfaces pill
        if ((e.metaKey || e.ctrlKey) && !e.shiftKey && e.key.toLowerCase() === "z" && this.lastUndoSnapshot) {
          const snap = this.lastUndoSnapshot;
          this.lastUndoSnapshot = null;
          this.lastAcceptedPredicted = null;
          if (snap.prediction) {
            this.currentPrediction = snap.prediction;
            this.dismissed = false;
            setTimeout(() => {
              this.inputEl.value = snap.prevValue;
              this._syncGhost();
              this.pill.dataset.state = snap.prevValue.trim() ? "quiet" : "ready";
            }, 0);
          }
          return;
        }

        if (!this.currentPrediction || this.dismissed || this.isLoading || this.isError) return;
        const val = this.inputEl.value;
        const isEmpty = val.trim().length === 0;

        // 0ms inline suffix accept when typing a matching prefix
        if (e.key === "Tab" && !isEmpty && this.activeSuffixMatch) {
          e.preventDefault();
          this.accept(val + this.activeSuffixMatch, "tab_suffix");
          return;
        }
        // Accept next word of inline ghost suffix
        if (e.altKey && e.key === "ArrowRight" && !isEmpty && this.activeSuffixMatch) {
          e.preventDefault();
          const m = this.activeSuffixMatch.match(/^\s*\S+/);
          if (m) {
            this._insertTextNative(val + m[0]);
            this._syncGhost();
          }
          return;
        }
        // Full accept when empty
        if (e.key === "Tab" && isEmpty) {
          e.preventDefault();
          this.accept(this._activeCandidateText(), "tab");
          return;
        }
        if (e.key === " " && isEmpty && this.isMobileMode()) {
          e.preventDefault();
          this.accept(this._activeCandidateText(), "space");
          return;
        }
        // Alt+] / Alt+[ cycles primary -> alt_0 -> alt_1
        if (e.altKey && (e.key === "]" || e.key === "[")) {
          e.preventDefault();
          const list = this._allCandidates();
          if (list.length > 1) {
            this.upgradeLocked = true;
            this.cycleIndex = (this.cycleIndex + (e.key === "]" ? 1 : -1) + list.length) % list.length;
            this._syncCycleHighlight();
          }
          return;
        }
        // Alt+1 / Alt+2 direct accept alternate
        if (e.altKey && (e.key === "1" || e.key === "2")) {
          const alts = this.currentPrediction.alternates || [];
          const idx = Number(e.key) - 1;
          if (alts[idx]) {
            e.preventDefault();
            this.accept(alts[idx], "alternate");
          }
          return;
        }
        if (e.key === "Escape") {
          e.preventDefault();
          this.dismiss(true);
        }
      });

      this.inputEl.addEventListener("input", () => {
        this._syncGhost();
        if (this.inputEl.value.length > 0 && !this.lastAcceptedPredicted) {
          this.upgradeLocked = true;
          this.pill.dataset.state = "quiet";
        } else if (this.inputEl.value.length === 0 && this.currentPrediction && !this.dismissed) {
          this.upgradeLocked = false;
          this.pill.dataset.state = "ready";
        }
      });
    }

    _syncCycleHighlight() {
      const list = this._allCandidates();
      const active = list[this.cycleIndex] || list[0] || "";
      this.primaryText.textContent = active;
      this.primaryText.classList.remove("p4m-text-slide");
      void this.primaryText.offsetWidth;
      this.primaryText.classList.add("p4m-text-slide");
      this.altContainer.querySelectorAll(".p4m-alt-chip").forEach((chip, idx) => {
        chip.classList.toggle("cycled", idx + 1 === this.cycleIndex);
      });
    }

    _syncGhost() {
      if (!this.ghostEl) return;
      const val = this.inputEl.value;
      this.activeSuffixMatch = "";
      // Zero double-echo: NEVER duplicate primary inside textarea when empty!
      // Reserve inline ghost strictly for 0ms client prefix-match suffix completion.
      if (!val || !this.currentPrediction || this.dismissed || this.isLoading || this.isError) {
        this.ghostEl.innerHTML = "";
        this.ghostEl.dataset.visible = "false";
        return;
      }
      const valLow = val.toLowerCase();
      const pool = [...this._allCandidates(), ...this.candidatePool];
      const match = pool.find((c) => c && c.toLowerCase().startsWith(valLow) && c.length > val.length);
      if (!match) {
        this.ghostEl.innerHTML = "";
        this.ghostEl.dataset.visible = "false";
        return;
      }
      const suffix = match.slice(val.length);
      this.activeSuffixMatch = suffix;
      this.ghostEl.innerHTML = "";
      this.ghostEl.append(
        el("span", "p4m-ghost-spacer", val),
        el("span", "p4m-ghost-tail", suffix)
      );
      this.ghostEl.scrollTop = this.inputEl.scrollTop;
      this.ghostEl.dataset.visible = "true";
    }

    _insertTextNative(text) {
      this.inputEl.focus();
      try {
        this.inputEl.select();
        const ok = document.execCommand("insertText", false, text);
        if (!ok) this.inputEl.value = text;
      } catch {
        this.inputEl.value = text;
      }
      const len = text.length;
      if (this.inputEl.setSelectionRange) {
        this.inputEl.setSelectionRange(len, len);
      }
    }

    showNotice(text) {
      this.noticeText.textContent = text;
      this.noticeBar.dataset.state = "visible";
      clearTimeout(this.prefillNoticeTimer);
      this.prefillNoticeTimer = setTimeout(() => {
        this.noticeBar.dataset.state = "hidden";
      }, 2400);
    }

    _flushPendingAccept() {
      const pending = this._pendingCommit;
      if (!pending) return;
      this._pendingCommit = null;
      clearTimeout(pending.timer);
      if (pending.ghost && pending.ghost.parentNode) {
        pending.ghost.parentNode.removeChild(pending.ghost);
      }
      this._insertTextNative(pending.text);
      this.inputEl.dispatchEvent(new Event("input", { bubbles: true }));
      this.pill.dataset.state = "hidden";
      this._syncGhost();
      const box = this.composerEl.querySelector(".composer-box") || this.composerEl;
      box.classList.remove("p4m-landed");
      void box.offsetWidth;
      box.classList.add("p4m-landed");
      setTimeout(() => box.classList.remove("p4m-landed"), 360);
      this.showNotice(pending.noticeLabel);
      this.onPrefill({ text: pending.text, via: pending.via, prediction: pending.prediction });
    }

    accept(text, via = "click", sourceEl = null) {
      if (!text) return;
      if (this._pendingCommit) {
        this._flushPendingAccept();
      }
      const prediction = this.currentPrediction;
      this.lastUndoSnapshot = {
        prevValue: this.inputEl.value,
        prediction,
      };
      this.lastAcceptedPredicted = text;
      const noticeLabel =
        via === "tab" || via === "tab_suffix"
          ? "Filled via Tab · edit freely"
          : via === "space"
          ? "Filled via Space · edit freely"
          : "Filled · edit freely";

      const prefersReduced =
        typeof window.matchMedia === "function" &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      const originEl = sourceEl || this.primaryText;
      const srcRect = originEl?.getBoundingClientRect?.();
      const dstRect = this.inputEl?.getBoundingClientRect?.();
      const canAnimate =
        !prefersReduced &&
        srcRect &&
        dstRect &&
        srcRect.width > 0 &&
        dstRect.width > 0 &&
        typeof document.createElement("div").animate === "function";

      if (!canAnimate) {
        this._insertTextNative(text);
        this.inputEl.dispatchEvent(new Event("input", { bubbles: true }));
        this.pill.dataset.state = "hidden";
        this._syncGhost();
        this.showNotice(noticeLabel);
        this.onPrefill({ text, via, prediction });
        return;
      }

      const cs = window.getComputedStyle(this.inputEl);
      const dstX = dstRect.left + (parseFloat(cs.paddingLeft) || 0);
      const dstY = dstRect.top + (parseFloat(cs.paddingTop) || 0);
      const dx = dstX - srcRect.left;
      const dy = dstY - srcRect.top;
      const srcStyle = window.getComputedStyle(originEl);

      const ghost = el("div", "p4m-flight-ghost", text);
      ghost.setAttribute("aria-hidden", "true");
      ghost.style.left = `${srcRect.left}px`;
      ghost.style.top = `${srcRect.top}px`;
      ghost.style.maxWidth = `${Math.max(180, dstRect.width - 12)}px`;
      ghost.style.fontFamily = cs.fontFamily;
      ghost.style.fontSize = srcStyle.fontSize || "14px";
      ghost.style.lineHeight = cs.lineHeight || "1.5";
      document.body.appendChild(ghost);

      this.pill.dataset.state = "launching";
      const anim = ghost.animate(
        [
          {
            transform: "translate3d(0, 0, 0) scale(1)",
            opacity: 0.98,
            color: "#f6f5f1",
            backgroundColor: "rgba(22, 23, 27, 0.94)",
            boxShadow: "0 12px 28px -8px rgba(0, 0, 0, 0.42)",
          },
          {
            transform: `translate3d(${dx * 0.65}px, ${dy * 0.65}px, 0) scale(0.99)`,
            opacity: 0.96,
            color: cs.color || "#141413",
            backgroundColor: "rgba(22, 23, 27, 0.16)",
            boxShadow: "0 4px 12px -4px rgba(0, 0, 0, 0.16)",
            offset: 0.65,
          },
          {
            transform: `translate3d(${dx}px, ${dy}px, 0) scale(1)`,
            opacity: 0,
            color: cs.color || "#141413",
            backgroundColor: "rgba(22, 23, 27, 0)",
            boxShadow: "0 0 0 0 rgba(0, 0, 0, 0)",
          },
        ],
        {
          duration: 220,
          easing: "cubic-bezier(0.22, 1, 0.36, 1)",
          fill: "forwards",
        }
      );

      const timer = setTimeout(() => {
        this._flushPendingAccept();
      }, 175);
      this._pendingCommit = { text, via, prediction, noticeLabel, ghost, timer };
      anim.onfinish = () => {
        if (ghost.parentNode) ghost.parentNode.removeChild(ghost);
      };
    }

    consumeSubmission(submittedText) {
      if (this._pendingCommit) {
        this._flushPendingAccept();
      }
      const assistantCtx = this.lastAssistantContext;
      const predText = this.lastAcceptedPredicted || (this.currentPrediction ? this.currentPrediction.primary : "");
      let action = "manual";
      if (this.lastAcceptedPredicted) {
        action = submittedText.trim() === this.lastAcceptedPredicted.trim() ? "accepted" : "accepted_edited";
      }
      this.lastAcceptedPredicted = null;
      this.lastUndoSnapshot = null;
      this.noticeBar.dataset.state = "hidden";

      if (assistantCtx && submittedText.trim()) {
        const msgs = (this.getMessages() || []).filter((m) => m.role === "user");
        const lastMsg = msgs[msgs.length - 1];
        const priorUsers = lastMsg && lastMsg.content.trim() === submittedText.trim() ? msgs.slice(0, -1) : msgs;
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
          .then((data) => { if (data) this.onFeedback({ action, data }); })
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
      this.pendingTier1 = null;
      this.cycleIndex = 0;
      this.isLoading = false;
      this.isError = false;
      this.dismissed = false;
      this.refinedBtn.hidden = true;
      this.pill.dataset.state = "hidden";
      this._syncGhost();
    }

    refreshKeycap() {
      this._updateKeycapLabel();
    }

    renderPrediction(data, { isInstantFrame = false } = {}) {
      this.currentPrediction = data;
      this.dismissed = false;
      this.isLoading = false;
      this.isError = false;
      this.cycleIndex = 0;
      this.refinedBtn.hidden = true;
      this._updateKeycapLabel();

      // Retain seen candidates for instant prefix matching
      this.candidatePool = Array.from(
        new Set([data.primary, ...(data.alternates || []), ...this.candidatePool])
      ).slice(0, 12);

      this.primaryText.textContent = data.primary;
      this.altContainer.innerHTML = "";
      (data.alternates || []).slice(0, 2).forEach((alt, idx) => {
        const chip = el("button", "p4m-alt-chip");
        chip.type = "button";
        chip.title = `Alt+${idx + 1} to pre-fill`;
        const altLabel = el("span", "p4m-alt-label", alt);
        chip.append(el("span", "p4m-alt-idx", String(idx + 1)), altLabel);
        chip.addEventListener("click", () => this.accept(alt, "alternate", altLabel));
        this.altContainer.appendChild(chip);
      });

      const tel = data.telemetry || {};
      const ctx = data.context || {};
      const n = ctx.next_turn_number || 2;
      const turnLabel = n <= 2 ? "T2" : n === 3 ? "T3" : `T${n}`;
      if (tel.tier === "cache") {
        this.metaBadge.textContent = `${turnLabel} · ${Number(tel.latency_ms || 0).toFixed(1)}ms cache`;
      } else if (tel.tier === "instant" || isInstantFrame) {
        this.metaBadge.textContent = `${turnLabel} · ${Math.round(tel.latency_ms || 0)}ms instant`;
      } else {
        const kv = tel.cache_hit_ratio ? ` · ${Math.round(tel.cache_hit_ratio * 100)}% KV` : "";
        this.metaBadge.textContent = `${turnLabel} · ${Math.round(tel.ttfa_ms || 0)}→${Math.round(tel.latency_ms || 0)}ms${kv}`;
      }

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
      this.requestSeq += 1;
      const mySeq = this.requestSeq;

      this.lastAssistantContext = lastAssistant.content;
      this.lastAcceptedPredicted = null;
      this.pendingTier1 = null;
      this.currentPrediction = null;
      this.cycleIndex = 0;
      this.dismissed = false;
      this.isError = false;
      this.isLoading = true;
      this.refinedBtn.hidden = true;
      this._updateKeycapLabel();

      this.primaryText.textContent = "Drafting locally…";
      this.altContainer.innerHTML = "";
      this.metaBadge.textContent = "instant";
      this.pill.dataset.state = "loading";
      this._syncGhost();

      const body = JSON.stringify({
        surface: this.getSurface(),
        messages,
        draft_prefix: this.inputEl.value.trim(),
        profile_id: this.getProfileId(),
        model_id: this.getModelId(),
        temperature: opts.temperature ?? 0.25,
        bypass_cache: Boolean(opts.bypassCache),
        mode: "hybrid",
        scope: "workbench",
        request_seq: mySeq,
      });

      try {
        const res = await fetch(`${this.apiBase}/api/v1/predict/stream`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body,
        });
        if (!res.ok || !res.body) {
          throw new Error(`HTTP ${res.status}`);
        }

        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        let lastData = null;

        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          if (controller.signal.aborted || mySeq !== this.requestSeq) return null;
          buffer += decoder.decode(value, { stream: true });

          let splitIdx;
          while ((splitIdx = buffer.indexOf("\n\n")) !== -1) {
            const rawEvent = buffer.slice(0, splitIdx);
            buffer = buffer.slice(splitIdx + 2);
            let evName = "message";
            let dataStr = "";
            for (const line of rawEvent.split("\n")) {
              if (line.startsWith("event:")) evName = line.slice(6).trim();
              else if (line.startsWith("data:")) dataStr += line.slice(5).trim();
            }
            if (!dataStr) continue;
            let payload;
            try { payload = JSON.parse(dataStr); } catch { continue; }

            if (evName === "instant") {
              lastData = payload;
              this.renderPrediction(payload, { isInstantFrame: true });
            } else if (evName === "final") {
              lastData = payload;
              const isUpgrade = Boolean(this.currentPrediction && this.currentPrediction.primary !== payload.primary && this.currentPrediction.tier !== "llm");
              if (isUpgrade && (this.upgradeLocked || this.hovered)) {
                this.pendingTier1 = payload;
                this.refinedBtn.hidden = false;
                this.onTelemetry(payload);
              } else {
                this.renderPrediction(payload, { isInstantFrame: false });
              }
            }
          }
        }
        return lastData;
      } catch (err) {
        if (err && err.name === "AbortError") return null;
        this.isLoading = false;
        this.isError = true;
        this.currentPrediction = null;
        this.primaryText.textContent = "Local engine unavailable — click to retry";
        this.metaBadge.textContent = "offline";
        this.pill.dataset.state = "error";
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
