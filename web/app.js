(() => {
  "use strict";

  const SURFACE_META = {
    antigravity: {
      badge: "Antigravity App",
      meta: "alexchen1337/prompt4me",
      assistantLabel: "Gemini Neon · Antigravity",
      placeholder: "Reply to the agent, or press Tab to accept prediction…",
      footnote: "Simulated host reply · Predictions run 100% locally via llama.cpp (zero API keys)",
    },
    chatgpt: {
      badge: "ChatGPT Web",
      meta: "No extension required",
      assistantLabel: "ChatGPT",
      placeholder: "Ask anything or press Tab to pre-fill…",
      footnote: "Same local daemon + overlay SDK attached to a ChatGPT-style composer",
    },
    claude: {
      badge: "Claude Web",
      meta: "Zero API keys",
      assistantLabel: "Claude",
      placeholder: "Reply to Claude, or press Tab to accept prediction…",
      footnote: "Same local daemon + overlay SDK attached to a Claude-style composer",
    },
    terminal: {
      badge: "Terminal / CLI",
      meta: "prompt4me predict --surface terminal",
      assistantLabel: "agy-cli stdout",
      placeholder: "type next command or follow-up (Tab to pre-fill)…",
      footnote: "Terminal adapter strips ANSI and pushes follow-ups over /ws/overlay",
    },
    mobile: {
      badge: "Mobile PWA",
      meta: "SmolLM2 360M · ~420 MB RAM",
      assistantLabel: "Assistant",
      placeholder: "Tap pill or press Space to pre-fill…",
      footnote: "On phones, swap llama-server for llama.rn (Metal/Vulkan) or wllama WASM",
    },
  };

  const THREADS = [
    {
      id: "daemon-refactor",
      title: "Local Daemon Refactor",
      subtitle: "retry backoff + circuit breaker",
      surfaceHint: "antigravity",
      messages: [
        { role: "user", content: "Make the local prediction daemon resilient if llama-server restarts." },
        {
          role: "assistant",
          tools: ["Edited llama_server.py", "Edited config.py", "Added yaml_loader.py"],
          content:
            "I added retry backoff, a circuit breaker wrapper class, and a YAML config loader for the local daemon. All settings can now live in config.yaml, and the health endpoint reports circuit state. Ready for the next step.",
        },
      ],
    },
    {
      id: "mobile-quant",
      title: "Tiny Mobile LLM Eval",
      subtitle: "Qwen3 0.6B vs SmolLM2 360M",
      surfaceHint: "chatgpt",
      messages: [
        { role: "user", content: "Compare the smallest local LLMs that can run prompt prediction on a phone." },
        {
          role: "assistant",
          tools: [],
          content:
            "I benchmarked three sub-1B GGUF options for mobile follow-up prediction:\n\n• Qwen3 0.6B (Q4_K_M, 378 MB) — best style fidelity and clean JSON output when thinking is disabled (~580 MB RAM).\n• SmolLM2 360M (Q4_K_M, 258 MB) — lightest footprint (~420 MB RAM), great for terse prompts.\n• Qwen2.5 0.5B (Q4_K_M, 468 MB) — reliable non-thinking fallback (~690 MB RAM).\n\nWant me to benchmark peak KV-cache usage or wire up the model picker?",
        },
      ],
    },
    {
      id: "cli-tests",
      title: "Test Suite & CLI Output",
      subtitle: "pytest · 18 passed",
      surfaceHint: "terminal",
      messages: [
        { role: "user", content: "pytest -v tests/" },
        {
          role: "assistant",
          tools: ["Ran pytest -v", "18 passed · 0.64s"],
          content:
            "tests/test_importers.py::test_chatgpt_skips_opening_prompt PASSED\ntests/test_importers.py::test_antigravity_jsonl_pairs PASSED\ntests/test_retriever.py::test_feedback_boost PASSED\ntests/test_api_e2e.py::test_persona_shift PASSED\n\n18 passed in 0.64s. Working tree has 3 modified files not yet committed.",
        },
      ],
    },
    {
      id: "auth-migration",
      title: "Deep 8-Turn Auth Migration",
      subtitle: "rolling compression · Turn #5",
      surfaceHint: "antigravity",
      messages: [
        { role: "user", content: "Migrate session auth from cookies to short-lived local tokens without breaking offline mode." },
        {
          role: "assistant",
          tools: ["Planned migration"],
          content: "I drafted a dual-write middleware with a Redis revocation store, key rotation daemon, and migration script.",
        },
        { role: "user", content: "too heavy, drop redis and keep token state in sqlite" },
        {
          role: "assistant",
          tools: ["Edited auth.py", "Edited store.py"],
          content: "Removed Redis and moved token revocation to a local SQLite table with WAL mode enabled.",
        },
        { role: "user", content: "add expiry + revoked token tests and run pytest" },
        {
          role: "assistant",
          tools: ["Added test_auth.py", "Ran pytest -v"],
          content: "Added tests for expired, revoked, and malformed tokens. pytest passed: 16/16 in 0.48s.",
        },
        { role: "user", content: "check startup latency and confirm offline fallback still works" },
        {
          role: "assistant",
          tools: ["Benchmarked cold start", "Updated docs"],
          content:
            "Cold start stayed at 42ms with SQLite WAL, and offline fallback validated cleanly against cached tokens when the network drops. Only 2 files remain modified (auth.py, test_auth.py) and all 16 checks are green. Ready to inspect the diff or wrap up?",
        },
      ],
    },
  ];

  const SIMULATED_REPLIES = [
    {
      tools: ["Simplified llama_server.py", "Added test_daemon.py"],
      content:
        "Done — I stripped the YAML loader and kept retry backoff + circuit state flat inside llama_server.py with zero new dependencies. I added 4 unit tests in tests/test_daemon.py for restart recovery, though I have not run them yet. Want me to run pytest next?",
    },
    {
      tools: ["Ran pytest -v", "14 passed · 0.52s"],
      content:
        "All 14 tests passed in 0.52s, including the mid-request restart and timeout edge cases. Only 2 files are modified in the working tree (llama_server.py and tests/test_daemon.py). Want to check git diff or ship it?",
    },
    {
      tools: ["Ran git diff --stat"],
      content:
        "Clean diff: +64 / -19 lines across 2 files with zero stray artifacts. Everything is verified and ready to wrap up — anything else to tweak before closing this thread?",
    },
  ];

  const state = {
    surface: "antigravity",
    threadId: THREADS[0].id,
    threads: JSON.parse(JSON.stringify(THREADS)),
    activeProfile: null,
    profiles: [],
    models: [],
    activeModelId: null,
    metaPrompt: "",
    sampleDna: "",
    sampleHistory: "",
    webExtractorSnippet: "",
    webBookmarklet: "",
    simIdx: 0,
  };

  const els = {
    appShell: document.getElementById("appShell"),
    engineDot: document.getElementById("engineDot"),
    engineStatusText: document.getElementById("engineStatusText"),
    surfaceNav: document.getElementById("surfaceNav"),
    threadList: document.getElementById("threadList"),
    profileSelect: document.getElementById("profileSelect"),
    voiceTags: document.getElementById("voiceTags"),
    learnedCount: document.getElementById("learnedCount"),
    openStudioBtn: document.getElementById("openStudioBtn"),
    modelSelect: document.getElementById("modelSelect"),
    modelSizeTag: document.getElementById("modelSizeTag"),
    modelFoot: document.getElementById("modelFoot"),
    stage: document.getElementById("stage"),
    hostBadge: document.getElementById("hostBadge"),
    threadHeading: document.getElementById("threadHeading"),
    hostMeta: document.getElementById("hostMeta"),
    predictNowBtn: document.getElementById("predictNowBtn"),
    toggleInspectorBtn: document.getElementById("toggleInspectorBtn"),
    messagesContainer: document.getElementById("messagesContainer"),
    conversationViewport: document.getElementById("conversationViewport"),
    composerInner: document.getElementById("composerInner"),
    composerHints: document.getElementById("composerHints"),
    promptInput: document.getElementById("promptInput"),
    terminalPromptPrefix: document.getElementById("terminalPromptPrefix"),
    hostFootnote: document.getElementById("hostFootnote"),
    sendBtn: document.getElementById("sendBtn"),
    telLatency: document.getElementById("telLatency"),
    telSpeed: document.getElementById("telSpeed"),
    telCached: document.getElementById("telCached"),
    telRam: document.getElementById("telRam"),
    telemetryModelLine: document.getElementById("telemetryModelLine"),
    ctxStageBadge: document.getElementById("ctxStageBadge"),
    ctxStepper: document.getElementById("ctxStepper"),
    ctxBudget: document.getElementById("ctxBudget"),
    vfName: document.getElementById("vfName"),
    vfMeta: document.getElementById("vfMeta"),
    vfRhythm: document.getElementById("vfRhythm"),
    ctxGoal: document.getElementById("ctxGoal"),
    ctxPrior: document.getElementById("ctxPrior"),
    ctxPriorRow: document.getElementById("ctxPriorRow"),
    matchedCues: document.getElementById("matchedCues"),
    retrievedList: document.getElementById("retrievedList"),
    adapterList: document.getElementById("adapterList"),
    // Modal
    studioModal: document.getElementById("studioModal"),
    closeStudioBtn: document.getElementById("closeStudioBtn"),
    metaPromptBox: document.getElementById("metaPromptBox"),
    copyMetaPromptBtn: document.getElementById("copyMetaPromptBtn"),
    dnaPasteInput: document.getElementById("dnaPasteInput"),
    loadSampleDnaBtn: document.getElementById("loadSampleDnaBtn"),
    applyDnaBtn: document.getElementById("applyDnaBtn"),
    dnaResultBox: document.getElementById("dnaResultBox"),
    dropZone: document.getElementById("dropZone"),
    historyFileInput: document.getElementById("historyFileInput"),
    loadSampleHistoryBtn: document.getElementById("loadSampleHistoryBtn"),
    historyPasteInput: document.getElementById("historyPasteInput"),
    createNewProfileCheck: document.getElementById("createNewProfileCheck"),
    runImportBtn: document.getElementById("runImportBtn"),
    historyResultBox: document.getElementById("historyResultBox"),
    memorySummary: document.getElementById("memorySummary"),
    memoryTableBody: document.getElementById("memoryTableBody"),
    harvestSourcesGrid: document.getElementById("harvestSourcesGrid"),
    refreshDiscoverBtn: document.getElementById("refreshDiscoverBtn"),
    harvestNewProfileCheck: document.getElementById("harvestNewProfileCheck"),
    runHarvestBtn: document.getElementById("runHarvestBtn"),
    harvestResultBox: document.getElementById("harvestResultBox"),
    copyWebExtractorBtn: document.getElementById("copyWebExtractorBtn"),
    webBookmarkletLink: document.getElementById("webBookmarkletLink"),
    webSyncPasteInput: document.getElementById("webSyncPasteInput"),
    applyWebSyncBtn: document.getElementById("applyWebSyncBtn"),
    webSyncResultBox: document.getElementById("webSyncResultBox"),
  };

  function currentThread() {
    return state.threads.find((t) => t.id === state.threadId) || state.threads[0];
  }

  const overlay = window.Prompt4MeOverlay.attach({
    inputEl: els.promptInput,
    composerEl: els.composerInner,
    apiBase: "",
    surface: () => state.surface,
    isMobileMode: () => state.surface === "mobile",
    getMessages: () => currentThread().messages,
    getProfileId: () => (state.activeProfile ? state.activeProfile.id : null),
    getModelId: () => state.activeModelId,
    onTelemetry: (data) => updateInspectorTelemetry(data),
    onFeedback: ({ action, data }) => {
      if (data && typeof data.total_examples === "number") {
        els.learnedCount.textContent = `${data.total_examples} pairs`;
      }
      if (action === "accepted" || action === "accepted_edited" || action === "manual") {
        loadProfiles();
      }
    },
  });

  function renderThreads() {
    els.threadList.innerHTML = "";
    state.threads.forEach((t) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "thread-btn" + (t.id === state.threadId ? " active" : "");
      btn.dataset.threadId = t.id;
      const title = document.createElement("span");
      title.className = "thread-btn-title";
      title.textContent = t.title;
      const sub = document.createElement("span");
      sub.className = "thread-btn-sub";
      sub.textContent = t.subtitle;
      btn.append(title, sub);
      btn.addEventListener("click", () => {
        state.threadId = t.id;
        renderThreads();
        renderMessages();
        overlay.predict({ force: true });
      });
      els.threadList.appendChild(btn);
    });
  }

  function renderMessages() {
    const thread = currentThread();
    const meta = SURFACE_META[state.surface] || SURFACE_META.antigravity;
    els.threadHeading.textContent = thread.title;
    els.messagesContainer.innerHTML = "";

    thread.messages.forEach((m) => {
      const wrap = document.createElement("div");
      wrap.className = `msg ${m.role}`;

      const roleLine = document.createElement("div");
      roleLine.className = "msg-role";
      roleLine.textContent = m.role === "user" ? "You" : meta.assistantLabel;
      if (m.learnedTag) {
        const tag = document.createElement("span");
        tag.className = "msg-tag";
        tag.textContent = m.learnedTag;
        roleLine.appendChild(tag);
      }
      wrap.appendChild(roleLine);

      if (m.tools && m.tools.length) {
        const toolRow = document.createElement("div");
        toolRow.className = "tool-row";
        m.tools.forEach((t) => {
          const chip = document.createElement("span");
          chip.className = "tool-chip";
          chip.textContent = t;
          toolRow.appendChild(chip);
        });
        wrap.appendChild(toolRow);
      }

      const bubble = document.createElement("div");
      bubble.className = "msg-bubble";
      bubble.textContent = m.content;
      wrap.appendChild(bubble);

      els.messagesContainer.appendChild(wrap);
    });

    els.conversationViewport.scrollTop = els.conversationViewport.scrollHeight;
  }

  function setSurface(surface, autoPredict = true) {
    if (!SURFACE_META[surface]) return;
    state.surface = surface;
    els.stage.dataset.surface = surface;

    els.surfaceNav.querySelectorAll(".surface-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.surface === surface);
    });

    const meta = SURFACE_META[surface];
    els.hostBadge.textContent = meta.badge;
    els.hostMeta.textContent = meta.meta;
    els.promptInput.placeholder = meta.placeholder;
    els.hostFootnote.textContent = meta.footnote;
    els.terminalPromptPrefix.hidden = surface !== "terminal";
    if (els.composerHints) {
      const acceptHint = surface === "mobile" ? "<kbd>Space</kbd> / Tap accept" : "<kbd>Tab</kbd> accept";
      els.composerHints.innerHTML = `<span>${acceptHint}</span><span><kbd>Esc</kbd> dismiss</span><span class="no-autosend">Never auto-sends</span>`;
    }

    overlay.refreshKeycap();
    renderMessages();
    if (autoPredict) {
      overlay.predict({ force: true });
    }
  }

  function updateInspectorTelemetry(data) {
    const tel = data.telemetry || {};
    els.telLatency.textContent = tel.latency_ms ? `${Math.round(tel.latency_ms)} ms` : "—";
    els.telSpeed.textContent = tel.tokens_per_sec ? `${tel.tokens_per_sec.toFixed(1)} t/s` : "—";
    els.telCached.textContent = `${tel.cached_tokens || 0} tok`;
    els.telRam.textContent = `~${tel.mobile_ram_mb || 0} MB`;
    els.telemetryModelLine.textContent = `${tel.model_name} (${tel.model_size_mb} MB) · ${tel.engine} · local`;

    const ctx = data.context || null;
    if (ctx && els.ctxStageBadge) {
      const stage = ctx.turn_stage || "early_steer";
      if (els.ctxStepper) {
        els.ctxStepper.dataset.stage = stage;
        const order = ["early_steer", "mid_verify", "late_ship"];
        const curIdx = Math.max(0, order.indexOf(stage));
        els.ctxStepper.querySelectorAll(".step-node").forEach((node) => {
          const idx = order.indexOf(node.dataset.step);
          node.classList.toggle("active", idx === curIdx);
          node.classList.toggle("done", idx < curIdx);
        });
      }
      els.ctxStageBadge.textContent = ctx.turn_stage_label || `Prompt #${ctx.next_turn_number}`;
      const pct = Math.round((ctx.compression_ratio || 0) * 100);
      els.ctxBudget.textContent =
        pct > 0
          ? `${ctx.total_messages} msgs → ~${ctx.estimated_tokens}t (${pct}% saved)`
          : `${ctx.total_messages} msgs → ~${ctx.estimated_tokens}t`;
      els.ctxGoal.textContent = ctx.goal_prompt || "—";
      if (ctx.previous_user_prompt) {
        els.ctxPriorRow.hidden = false;
        els.ctxPrior.textContent = ctx.previous_user_prompt;
      } else {
        els.ctxPriorRow.hidden = true;
      }
    }

    els.matchedCues.innerHTML = "";
    (data.matched_cues || []).forEach((cue) => {
      const chip = document.createElement("span");
      chip.className = "cue-chip";
      chip.textContent = cue;
      els.matchedCues.appendChild(chip);
    });

    els.retrievedList.innerHTML = "";
    const retrieved = data.retrieved_examples || [];
    if (!retrieved.length) {
      const empty = document.createElement("div");
      empty.className = "empty-note";
      empty.textContent = "No matched examples yet.";
      els.retrievedList.appendChild(empty);
      return;
    }

    retrieved.forEach((item) => {
      const ex = item.example;
      const card = document.createElement("div");
      card.className = "retrieved-item";

      const top = document.createElement("div");
      top.className = "retrieved-top";
      const leftTags = document.createElement("span");
      const src = document.createElement("span");
      src.className = "src-badge";
      src.textContent = ex.source;
      const turnTag = document.createElement("span");
      turnTag.className = "turn-mini-badge";
      turnTag.textContent = ex.turn_number >= 4 ? "T4+" : `T${ex.turn_number || 2}`;
      leftTags.append(src, turnTag);
      const sc = document.createElement("span");
      sc.className = "model-size-tag";
      sc.textContent = `score ${item.score.toFixed(2)}`;
      top.append(leftTags, sc);

      const ctx = document.createElement("div");
      ctx.className = "retrieved-ctx";
      ctx.textContent = `AI: ${ex.assistant_context.slice(0, 88)}${ex.assistant_context.length > 88 ? "…" : ""}`;

      const rep = document.createElement("div");
      rep.className = "retrieved-reply";
      rep.textContent = `You: "${ex.user_followup}"`;

      card.append(top, ctx, rep);
      els.retrievedList.appendChild(card);
    });
  }

  function sendMessage() {
    const text = els.promptInput.value.trim();
    if (!text) return;

    const wasPrefilled = Boolean(overlay.lastAcceptedPredicted);
    const edited = wasPrefilled && text !== overlay.lastAcceptedPredicted.trim();
    const thread = currentThread();
    thread.messages.push({
      role: "user",
      content: text,
      learnedTag: wasPrefilled ? (edited ? "edited & learned" : "accepted") : "learned",
    });

    overlay.consumeSubmission(text);
    els.promptInput.value = "";
    renderMessages();

    setTimeout(() => {
      const reply = SIMULATED_REPLIES[state.simIdx % SIMULATED_REPLIES.length];
      state.simIdx += 1;
      thread.messages.push({
        role: "assistant",
        tools: reply.tools,
        content: reply.content,
      });
      renderMessages();
      overlay.predict({ force: true });
    }, 520);
  }

  async function loadHealth() {
    try {
      const r = await fetch("/api/v1/health");
      const data = await r.json();
      const ok = data.engine && data.engine.status === "ok";
      els.engineDot.className = "status-dot " + (ok ? "online" : "busy");
      els.engineStatusText.textContent = ok
        ? `Local · ${data.engine.model.name}`
        : "Warming up local LLM…";
    } catch {
      els.engineDot.className = "status-dot";
      els.engineStatusText.textContent = "Offline";
    }
  }

  async function loadProfiles() {
    const r = await fetch("/api/v1/profile");
    const data = await r.json();
    state.activeProfile = data.active;
    state.profiles = data.profiles;

    els.profileSelect.innerHTML = "";
    data.profiles.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = p.name;
      opt.selected = p.active;
      els.profileSelect.appendChild(opt);
    });

    const v = data.active.voice;
    els.learnedCount.textContent = `${data.stats.total_examples} pairs`;
    els.voiceTags.innerHTML = "";
    [v.casing, `${Math.round(v.avg_words)}w avg`, v.trailing_punctuation === "none" ? "no period" : v.trailing_punctuation].forEach((tag) => {
      const s = document.createElement("span");
      s.className = "voice-tag";
      s.textContent = tag;
      els.voiceTags.appendChild(s);
    });
    renderVoiceFingerprint(data.active, data.stats.total_examples);
  }

  function renderVoiceFingerprint(profile, totalExamples) {
    if (!els.vfName || !profile) return;
    const v = profile.voice || {};
    const punct = v.trailing_punctuation === "none" ? "no period" : v.trailing_punctuation || "standard";
    els.vfName.textContent = profile.name || "Active Voice";
    els.vfMeta.textContent = `${v.casing || "mixed"} · ${punct} · ~${Math.round(v.avg_words || 0)}w avg · ${totalExamples || 0} pairs`;
    if (!els.vfRhythm) return;
    const byTurn = profile.avg_words_by_turn || {};
    const rows = [
      ["T2", Number(byTurn["2"] ?? v.avg_words ?? 8)],
      ["T3", Number(byTurn["3"] ?? v.avg_words ?? 8)],
      ["T4+", Number(byTurn["4+"] ?? v.avg_words ?? 7)],
    ];
    const maxW = Math.max(16, ...rows.map((r) => r[1]));
    els.vfRhythm.innerHTML = "";
    rows.forEach(([label, val]) => {
      const group = document.createElement("div");
      group.className = "vf-bar-group";
      const track = document.createElement("div");
      track.className = "vf-bar-track";
      const fill = document.createElement("div");
      fill.className = "vf-bar-fill";
      fill.style.width = `${Math.max(14, Math.min(100, Math.round((val / maxW) * 100)))}%`;
      track.appendChild(fill);
      const lbl = document.createElement("span");
      lbl.className = "vf-bar-label";
      lbl.textContent = `${label} · ${val.toFixed(1)}w`;
      group.append(track, lbl);
      els.vfRhythm.appendChild(group);
    });
  }

  async function loadModels() {
    const r = await fetch("/api/v1/models");
    const data = await r.json();
    state.models = data.models;
    state.activeModelId = data.active_model_id;

    els.modelSelect.innerHTML = "";
    data.models.forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m.id;
      opt.disabled = !m.installed;
      opt.selected = m.active;
      opt.textContent = `${m.name} (${m.size_mb} MB)${m.installed ? "" : " — not downloaded"}`;
      els.modelSelect.appendChild(opt);
    });

    const active = data.models.find((m) => m.active) || data.models[0];
    if (active) {
      els.modelSizeTag.textContent = `${active.size_mb} MB`;
      els.modelFoot.textContent = `~${active.mobile_ram_mb} MB mobile RAM · ${active.tier}`;
      els.telRam.textContent = `~${active.mobile_ram_mb} MB`;
    }
  }

  async function loadAdapters() {
    const r = await fetch("/api/v1/adapters");
    const data = await r.json();
    els.adapterList.innerHTML = "";
    (data.adapters || []).forEach((a) => {
      const item = document.createElement("div");
      item.className = "adapter-item";
      const top = document.createElement("div");
      top.className = "adapter-top";
      const name = document.createElement("span");
      name.className = "adapter-name";
      name.textContent = a.name;
      const badge = document.createElement("span");
      badge.className = `src-badge ${a.mode}`;
      badge.textContent = a.mode;
      top.append(name, badge);
      const desc = document.createElement("div");
      desc.className = "adapter-desc";
      desc.textContent = a.description;
      item.append(top, desc);
      els.adapterList.appendChild(item);
    });
  }

  async function loadMetaPrompt() {
    const r = await fetch("/api/v1/meta-prompt");
    const data = await r.json();
    state.metaPrompt = data.prompt;
    state.sampleDna = data.sample_output;
    state.sampleHistory = data.sample_antigravity_transcript;
    els.metaPromptBox.value = data.prompt;
  }

  async function loadMemoryTable() {
    const r = await fetch("/api/v1/profile/examples");
    const data = await r.json();
    els.memorySummary.textContent = `${data.count} secondary follow-up pairs stored locally in SQLite for ${state.activeProfile ? state.activeProfile.name : "active profile"}.`;
    els.memoryTableBody.innerHTML = "";
    (data.examples || []).forEach((ex) => {
      const tr = document.createElement("tr");
      const tdTurn = document.createElement("td");
      const tBadge = document.createElement("span");
      tBadge.className = "turn-mini-badge";
      tBadge.style.marginLeft = "0";
      tBadge.textContent = ex.turn_number >= 4 ? "T4+" : `T${ex.turn_number || 2}`;
      tdTurn.appendChild(tBadge);
      const tdSrc = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = "src-badge";
      badge.textContent = ex.source;
      tdSrc.appendChild(badge);
      const tdCtx = document.createElement("td");
      tdCtx.textContent = ex.assistant_context.slice(0, 95) + (ex.assistant_context.length > 95 ? "…" : "");
      const tdRep = document.createElement("td");
      tdRep.textContent = ex.user_followup;
      const tdWt = document.createElement("td");
      tdWt.textContent = ex.weight.toFixed(1);
      tr.append(tdTurn, tdSrc, tdCtx, tdRep, tdWt);
      els.memoryTableBody.appendChild(tr);
    });
  }

  const HARVEST_ICONS = {
    claude_code: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 3v18M3 12h18M5.6 5.6l12.8 12.8M18.4 5.6 5.6 18.4"/></svg>',
    codex: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>',
    antigravity: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3Z"/></svg>',
    gemini_cli: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l2.2 6.8L21 12l-6.8 2.2L12 21l-2.2-6.8L3 12l6.8-2.2Z"/></svg>',
    cursor: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m4 4 7 16 2.5-6.5L20 11Z"/></svg>',
    cline: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="16" height="12" x="4" y="6" rx="2"/><circle cx="9" cy="12" r="1"/><circle cx="15" cy="12" r="1"/></svg>',
    opencode: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>',
    downloads: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
  };

  async function loadHarvestSources() {
    if (!els.harvestSourcesGrid) return;
    try {
      const r = await fetch("/api/v1/harvest/discover");
      const data = await r.json();
      const sources = data.sources || [];
      els.harvestSourcesGrid.innerHTML = "";
      sources.forEach((s) => {
        const label = document.createElement("label");
        label.className = "harvest-item" + (s.available ? " available" : "");
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.value = s.id;
        cb.checked = Boolean(s.available);
        const glyph = document.createElement("span");
        glyph.className = "harvest-glyph";
        glyph.setAttribute("aria-hidden", "true");
        glyph.innerHTML = HARVEST_ICONS[s.id] || HARVEST_ICONS.downloads;
        const copy = document.createElement("div");
        copy.className = "harvest-item-copy";
        const title = document.createElement("span");
        title.className = "harvest-item-title";
        title.textContent = s.label;
        const hint = document.createElement("span");
        hint.className = "harvest-item-hint";
        hint.textContent = s.hint;
        copy.append(title, hint);
        const count = document.createElement("span");
        count.className = "harvest-count" + (s.available ? " found" : "");
        count.textContent = s.available ? `${s.file_count} found` : "0";
        label.append(cb, glyph, copy, count);
        els.harvestSourcesGrid.appendChild(label);
      });
    } catch {
      els.harvestSourcesGrid.innerHTML = '<div class="empty-note">Could not scan local sources right now.</div>';
    }
  }

  async function loadWebExtractor() {
    if (!els.webBookmarkletLink) return;
    try {
      const r = await fetch("/api/v1/harvest/web-extractor");
      const data = await r.json();
      state.webExtractorSnippet = data.console_snippet || "";
      state.webBookmarklet = data.bookmarklet || "";
      if (state.webBookmarklet) {
        els.webBookmarkletLink.href = state.webBookmarklet;
      }
    } catch {}
  }

  function showStudioTab(tabName) {
    els.studioModal.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tabName);
    });
    els.studioModal.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `panel${tabName[0].toUpperCase()}${tabName.slice(1)}`);
    });
    if (tabName === "memory") loadMemoryTable();
    if (tabName === "harvest") {
      loadHarvestSources();
      loadWebExtractor();
    }
  }

  // Event wiring
  els.surfaceNav.querySelectorAll(".surface-btn").forEach((btn) => {
    btn.addEventListener("click", () => setSurface(btn.dataset.surface, true));
  });

  els.profileSelect.addEventListener("change", async () => {
    const pid = els.profileSelect.value;
    await fetch("/api/v1/profile/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile_id: pid }),
    });
    await loadProfiles();
    overlay.predict({ force: true });
  });

  els.modelSelect.addEventListener("change", async () => {
    const mid = els.modelSelect.value;
    els.engineDot.className = "status-dot busy";
    els.engineStatusText.textContent = "Swapping local model…";
    const r = await fetch("/api/v1/models/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_id: mid }),
    });
    if (r.ok) {
      await loadModels();
      await loadHealth();
      overlay.predict({ force: true });
    } else {
      await loadHealth();
    }
  });

  els.predictNowBtn.addEventListener("click", () => overlay.predict({ force: true }));

  els.toggleInspectorBtn.addEventListener("click", () => {
    const collapsed = els.appShell.classList.toggle("inspector-collapsed");
    els.toggleInspectorBtn.setAttribute("aria-expanded", String(!collapsed));
  });

  els.sendBtn.addEventListener("click", sendMessage);
  els.promptInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });

  // Modal events
  els.openStudioBtn.addEventListener("click", () => {
    els.studioModal.hidden = false;
    loadHarvestSources();
    loadWebExtractor();
    loadMemoryTable();
  });
  els.closeStudioBtn.addEventListener("click", () => {
    els.studioModal.hidden = true;
  });
  els.studioModal.addEventListener("click", (e) => {
    if (e.target === els.studioModal) els.studioModal.hidden = true;
  });
  els.studioModal.querySelectorAll(".tab-btn").forEach((b) => {
    b.addEventListener("click", () => showStudioTab(b.dataset.tab));
  });

  if (els.refreshDiscoverBtn) {
    els.refreshDiscoverBtn.addEventListener("click", () => loadHarvestSources());
  }

  if (els.runHarvestBtn) {
    els.runHarvestBtn.addEventListener("click", async () => {
      const checked = Array.from(els.harvestSourcesGrid.querySelectorAll('input[type="checkbox"]:checked')).map((el) => el.value);
      els.harvestResultBox.hidden = false;
      els.harvestResultBox.className = "studio-feedback";
      els.harvestResultBox.textContent = "Scanning selected local folders…";
      const r = await fetch("/api/v1/harvest/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          sources: checked.length ? checked : null,
          include_downloads: checked.includes("downloads"),
          create_new_profile: els.harvestNewProfileCheck.checked,
        }),
      });
      const data = await r.json();
      if (!r.ok) {
        els.harvestResultBox.className = "studio-feedback error";
        els.harvestResultBox.textContent = data.detail || "Harvest failed.";
        return;
      }
      els.harvestResultBox.textContent =
        `Scanned ${data.total_files_scanned} file(s), ${data.conversations_scanned} chat(s) · ` +
        `+${data.new_pairs_added} new follow-ups (${data.duplicates_skipped} duplicates skipped, ` +
        `${data.opening_prompts_skipped} opening prompts skipped).`;
      await loadProfiles();
      await loadMemoryTable();
      overlay.predict({ force: true });
    });
  }

  if (els.copyWebExtractorBtn) {
    els.copyWebExtractorBtn.addEventListener("click", async () => {
      if (!state.webExtractorSnippet) await loadWebExtractor();
      try {
        await navigator.clipboard.writeText(state.webExtractorSnippet);
        els.copyWebExtractorBtn.textContent = "Copied!";
        setTimeout(() => (els.copyWebExtractorBtn.textContent = "Copy Web Extractor"), 1600);
      } catch {
        els.webSyncPasteInput.value = state.webExtractorSnippet;
        els.webSyncPasteInput.select();
      }
    });
  }

  if (els.applyWebSyncBtn) {
    els.applyWebSyncBtn.addEventListener("click", async () => {
      els.webSyncResultBox.hidden = false;
      els.webSyncResultBox.className = "studio-feedback";
      const raw = (els.webSyncPasteInput.value || "").trim();
      if (!raw) {
        els.webSyncResultBox.className = "studio-feedback error";
        els.webSyncResultBox.textContent = "Paste a PROMPT4ME_WEB_SYNC_V1: payload first.";
        return;
      }
      const r = await fetch("/api/v1/harvest/web-ingest", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ raw_payload: raw }),
      });
      const data = await r.json();
      if (!r.ok) {
        els.webSyncResultBox.className = "studio-feedback error";
        els.webSyncResultBox.textContent = data.detail || "Could not parse web-sync payload.";
        return;
      }
      els.webSyncResultBox.textContent =
        `Synced ${data.format_detected} · +${data.new_pairs_added} new follow-ups ` +
        `(${data.duplicates_skipped} duplicates skipped, ${data.conversations_scanned} chat(s)).`;
      await loadProfiles();
      await loadMemoryTable();
      overlay.predict({ force: true });
    });
  }

  els.copyMetaPromptBtn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(els.metaPromptBox.value);
      els.copyMetaPromptBtn.textContent = "Copied!";
      setTimeout(() => (els.copyMetaPromptBtn.textContent = "Copy Prompt"), 1600);
    } catch {
      els.metaPromptBox.select();
    }
  });

  els.loadSampleDnaBtn.addEventListener("click", () => {
    els.dnaPasteInput.value = state.sampleDna;
  });

  els.applyDnaBtn.addEventListener("click", async () => {
    els.dnaResultBox.hidden = false;
    els.dnaResultBox.className = "studio-feedback";
    const r = await fetch("/api/v1/profile/import-dna", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ raw_text: els.dnaPasteInput.value, activate: true }),
    });
    const data = await r.json();
    if (!r.ok) {
      els.dnaResultBox.className = "studio-feedback error";
      els.dnaResultBox.textContent = data.detail || "Could not import Style DNA.";
      return;
    }
    els.dnaResultBox.textContent = `Activated "${data.profile.name}" · imported ${data.examples_imported} follow-up pairs · ${data.profile.voice.casing}, ~${data.profile.voice.avg_words}w avg.`;
    await loadProfiles();
    await loadMemoryTable();
    overlay.predict({ force: true });
  });

  els.loadSampleHistoryBtn.addEventListener("click", () => {
    els.historyPasteInput.value = state.sampleHistory;
    els.historyPasteInput.dataset.encoding = "text";
    els.historyPasteInput.dataset.filename = "transcript.jsonl";
    delete els.historyPasteInput.dataset.zipBase64;
  });

  async function stageImportedFile(file) {
    if (!file) return;
    els.historyPasteInput.dataset.filename = file.name;
    if (file.name.toLowerCase().endsWith(".zip")) {
      const buf = new Uint8Array(await file.arrayBuffer());
      let bin = "";
      for (let i = 0; i < buf.length; i += 0x8000) {
        bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
      }
      els.historyPasteInput.dataset.encoding = "base64";
      els.historyPasteInput.dataset.zipBase64 = btoa(bin);
      els.historyPasteInput.value = `[ZIP archive staged: ${file.name} (${Math.max(1, Math.round(file.size / 1024))} KB) — click Extract Follow-Ups]`;
    } else {
      els.historyPasteInput.dataset.encoding = "text";
      delete els.historyPasteInput.dataset.zipBase64;
      els.historyPasteInput.value = await file.text();
    }
  }

  ["dragover", "dragenter"].forEach((evt) => {
    els.dropZone.addEventListener(evt, (e) => {
      e.preventDefault();
      els.dropZone.classList.add("dragover");
    });
  });
  ["dragleave", "drop"].forEach((evt) => {
    els.dropZone.addEventListener(evt, (e) => {
      e.preventDefault();
      els.dropZone.classList.remove("dragover");
    });
  });
  els.dropZone.addEventListener("drop", async (e) => {
    const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    await stageImportedFile(file);
  });
  els.historyFileInput.addEventListener("change", async () => {
    const file = els.historyFileInput.files && els.historyFileInput.files[0];
    await stageImportedFile(file);
  });

  els.runImportBtn.addEventListener("click", async () => {
    els.historyResultBox.hidden = false;
    els.historyResultBox.className = "studio-feedback";
    const isB64 = els.historyPasteInput.dataset.encoding === "base64" && Boolean(els.historyPasteInput.dataset.zipBase64);
    const r = await fetch("/api/v1/profile/import-history", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        filename: els.historyPasteInput.dataset.filename || "transcript.jsonl",
        content: isB64 ? els.historyPasteInput.dataset.zipBase64 : els.historyPasteInput.value,
        encoding: isB64 ? "base64" : "text",
        create_new_profile: els.createNewProfileCheck.checked,
      }),
    });
    const data = await r.json();
    if (!r.ok) {
      els.historyResultBox.className = "studio-feedback error";
      els.historyResultBox.textContent = data.detail || "Could not parse history.";
      return;
    }
    els.historyResultBox.textContent =
      `Detected ${data.format_detected} · +${data.new_pairs_added ?? data.secondary_pairs_extracted} new follow-ups ` +
      `(skipped ${data.opening_prompts_skipped} opening prompts, ${data.duplicates_skipped || 0} duplicates) · ` +
      `avg ${data.updated_voice.avg_words}w, ${data.updated_voice.casing}.`;
    await loadProfiles();
    await loadMemoryTable();
    overlay.predict({ force: true });
  });

  // Boot
  async function init() {
    renderThreads();
    setSurface("antigravity", false);
    await Promise.all([loadHealth(), loadProfiles(), loadModels(), loadAdapters(), loadMetaPrompt()]);
    overlay.predict({ force: true });
  }

  init();
})();
