(() => {
  "use strict";

  const SURFACE_META = {
    antigravity: {
      badge: "Antigravity",
      meta: "workspace",
      assistantLabel: "Gemini · Antigravity",
      placeholder: "Press Tab to draft, or type your own…",
    },
    chatgpt: {
      badge: "ChatGPT Web",
      meta: "Zero extension",
      assistantLabel: "ChatGPT",
      placeholder: "Press Tab to pre-fill, or ask anything…",
    },
    claude: {
      badge: "Claude Web",
      meta: "Zero API keys",
      assistantLabel: "Claude",
      placeholder: "Press Tab to draft your reply…",
    },
    terminal: {
      badge: "Terminal",
      meta: "bash / zsh / pwsh",
      assistantLabel: "stdout",
      placeholder: "type next command (Tab to pre-fill)…",
    },
    mobile: {
      badge: "Mobile PWA",
      meta: "Edge preview",
      assistantLabel: "Assistant",
      placeholder: "Tap pill or press Space…",
    },
  };

  const STUDIO_TITLES = {
    harvest: "Local Agents",
    websync: "All-Time Sync",
    dna: "Style Extractor",
    import: "Import File",
    memory: "Learned Memory",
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
            "I benchmarked three sub-1B GGUF options for mobile follow-up prediction:\n\n• Qwen3 0.6B (Q4_K_M, 378 MB) — 66–80% KV cache reuse, fast desktop + mobile (~580 MB RAM).\n• SmolLM2 360M (Q4_K_M, 258 MB) — lightest footprint (~420 MB RAM), great for terse prompts.\n• Qwen2.5 0.5B (Q4_K_M, 468 MB) — reliable non-thinking fallback (~690 MB RAM).\n\nWant me to benchmark peak KV-cache usage or draft a comparison table?",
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
        { role: "assistant", tools: ["Planned migration"], content: "I drafted a dual-write middleware with a Redis revocation store, key rotation daemon, and migration script." },
        { role: "user", content: "too heavy, drop redis and keep token state in sqlite" },
        { role: "assistant", tools: ["Edited auth.py", "Edited store.py"], content: "Removed Redis and moved token revocation to a local SQLite table with WAL mode enabled." },
        { role: "user", content: "add expiry + revoked token tests and run pytest" },
        { role: "assistant", tools: ["Added test_auth.py", "Ran pytest -v"], content: "Added tests for expired, revoked, and malformed tokens. pytest passed: 16/16 in 0.48s." },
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
    workspaceName: "workspace",
    themeOverride: localStorage.getItem("p4m_theme") || null,
    lastEngineState: "starting",
    healthPollTimer: null,
    metaPrompt: "",
    sampleDna: "",
    sampleHistory: "",
    webExtractorSnippet: "",
    webBookmarklet: "",
    simIdx: 0,
    lastFocusBeforeModal: null,
  };

  const els = {
    appShell: document.getElementById("appShell"),
    drawerScrim: document.getElementById("drawerScrim"),
    engineDot: document.getElementById("engineDot"),
    engineStatusText: document.getElementById("engineStatusText"),
    themeToggleBtn: document.getElementById("themeToggleBtn"),
    toggleSidebarBtn: document.getElementById("toggleSidebarBtn"),
    surfaceNav: document.getElementById("surfaceNav"),
    threadList: document.getElementById("threadList"),
    profileSelect: document.getElementById("profileSelect"),
    learnedCount: document.getElementById("learnedCount"),
    openStudioBtn: document.getElementById("openStudioBtn"),
    modelSelect: document.getElementById("modelSelect"),
    modelSizeTag: document.getElementById("modelSizeTag"),
    stage: document.getElementById("stage"),
    hostBadge: document.getElementById("hostBadge"),
    threadHeading: document.getElementById("threadHeading"),
    hostMeta: document.getElementById("hostMeta"),
    headerTelemetryPill: document.getElementById("headerTelemetryPill"),
    headerTelemetryText: document.getElementById("headerTelemetryText"),
    pillStatusDot: document.getElementById("pillStatusDot"),
    predictNowBtn: document.getElementById("predictNowBtn"),
    toggleInspectorBtn: document.getElementById("toggleInspectorBtn"),
    closeInspectorBtn: document.getElementById("closeInspectorBtn"),
    firstRunBanner: document.getElementById("firstRunBanner"),
    firstRunBannerText: document.getElementById("firstRunBannerText"),
    quickLearnBtn: document.getElementById("quickLearnBtn"),
    dismissBannerBtn: document.getElementById("dismissBannerBtn"),
    phoneModelLabel: document.getElementById("phoneModelLabel"),
    messagesContainer: document.getElementById("messagesContainer"),
    conversationViewport: document.getElementById("conversationViewport"),
    composerInner: document.getElementById("composerInner"),
    composerHints: document.getElementById("composerHints"),
    promptInput: document.getElementById("promptInput"),
    terminalPromptPrefix: document.getElementById("terminalPromptPrefix"),
    sendBtn: document.getElementById("sendBtn"),
    // Waterfall telemetry
    telTtfa: document.getElementById("telTtfa"),
    telKvBadge: document.getElementById("telKvBadge"),
    wfRetrieve: document.getElementById("wfRetrieve"),
    wfPrefill: document.getElementById("wfPrefill"),
    wfDecode: document.getElementById("wfDecode"),
    telRet: document.getElementById("telRet"),
    telPrefill: document.getElementById("telPrefill"),
    telDecode: document.getElementById("telDecode"),
    telLatency: document.getElementById("telLatency"),
    telSpeed: document.getElementById("telSpeed"),
    telCached: document.getElementById("telCached"),
    telRam: document.getElementById("telRam"),
    telemetryModelLine: document.getElementById("telemetryModelLine"),
    ctxStageBadge: document.getElementById("ctxStageBadge"),
    ctxStepper: document.getElementById("ctxStepper"),
    ctxBudget: document.getElementById("ctxBudget"),
    ctxGoal: document.getElementById("ctxGoal"),
    ctxPrior: document.getElementById("ctxPrior"),
    ctxPriorRow: document.getElementById("ctxPriorRow"),
    matchedCues: document.getElementById("matchedCues"),
    retrievedList: document.getElementById("retrievedList"),
    adapterList: document.getElementById("adapterList"),
    // Studio Modal
    studioModal: document.getElementById("studioModal"),
    studioPaneTitle: document.getElementById("studioPaneTitle"),
    closeStudioBtn: document.getElementById("closeStudioBtn"),
    vfName: document.getElementById("vfName"),
    vfMeta: document.getElementById("vfMeta"),
    vfRhythm: document.getElementById("vfRhythm"),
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
    memoryRefreshBtn: document.getElementById("memoryRefreshBtn"),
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
    claudeRetentionText: document.getElementById("claudeRetentionText"),
    protectClaudeBtn: document.getElementById("protectClaudeBtn"),
    sshHostsInput: document.getElementById("sshHostsInput"),
    runSshHarvestBtn: document.getElementById("runSshHarvestBtn"),
  };

  function currentThread() {
    return state.threads.find((t) => t.id === state.threadId) || state.threads[0];
  }

  function applyTheme() {
    const theme = state.themeOverride || (state.surface === "terminal" ? "dark" : "light");
    document.documentElement.dataset.theme = theme;
  }

  function activeModelObj() {
    return state.models.find((m) => m.active || m.id === state.activeModelId) || state.models[0] || null;
  }

  function setInspectorCollapsed(collapsed) {
    els.appShell.classList.toggle("inspector-collapsed", collapsed);
    els.toggleInspectorBtn.setAttribute("aria-expanded", String(!collapsed));
    els.headerTelemetryPill.setAttribute("aria-expanded", String(!collapsed));
    els.drawerScrim.hidden = collapsed || window.innerWidth > 1080;
    localStorage.setItem("p4m_inspector_collapsed", collapsed ? "1" : "0");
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
        els.appShell.classList.remove("sidebar-open");
        els.drawerScrim.hidden = true;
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
    applyTheme();

    els.surfaceNav.querySelectorAll(".surface-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.surface === surface);
    });

    const meta = SURFACE_META[surface];
    const mObj = activeModelObj();
    els.hostBadge.textContent = meta.badge;
    if (surface === "antigravity") {
      els.hostMeta.textContent = state.workspaceName;
    } else if (surface === "mobile" && mObj) {
      els.hostMeta.textContent = `${mObj.name} · ~${mObj.mobile_ram_mb} MB RAM`;
      els.phoneModelLabel.textContent = `${mObj.name} · ~${mObj.mobile_ram_mb} MB`;
    } else {
      els.hostMeta.textContent = meta.meta;
    }
    els.promptInput.placeholder = meta.placeholder;
    els.terminalPromptPrefix.hidden = surface !== "terminal";
    els.composerHints.textContent = surface === "mobile" ? "Draft only · Space or Tap" : "Draft only · never auto-sends";

    els.appShell.classList.remove("sidebar-open");
    els.drawerScrim.hidden = true;
    overlay.refreshKeycap();
    renderMessages();
    if (autoPredict) overlay.predict({ force: true });
  }

  function updateInspectorTelemetry(data) {
    const tel = data.telemetry || {};
    const ttfa = tel.ttfa_ms || tel.latency_ms || 0;
    const total = tel.latency_ms || 0;
    const retMs = tel.retrieval_ms || 0;
    const preMs = tel.prompt_ms || 0;
    const decMs = tel.predicted_ms || 0;
    const sum = Math.max(1, retMs + preMs + decMs);
    const kvPct = Math.round((tel.cache_hit_ratio || 0) * 100);
    const turnN = (data.context && data.context.next_turn_number) || 2;

    els.telTtfa.textContent = ttfa < 10 ? `${ttfa.toFixed(1)}ms` : `${Math.round(ttfa)}ms`;
    els.telRet.textContent = `${retMs < 10 ? retMs.toFixed(1) : Math.round(retMs)}ms`;
    els.telPrefill.textContent = `${Math.round(preMs)}ms`;
    els.telDecode.textContent = `${Math.round(decMs)}ms`;

    els.wfRetrieve.style.width = `${Math.max(4, Math.round((retMs / sum) * 100))}%`;
    els.wfPrefill.style.width = `${Math.max(tel.tier === "llm" ? 8 : 0, Math.round((preMs / sum) * 100))}%`;
    els.wfDecode.style.width = `${Math.max(8, Math.round((decMs / sum) * 100))}%`;

    if (tel.tier === "llm") {
      els.telKvBadge.hidden = false;
      els.telKvBadge.textContent = kvPct > 0 ? `KV ${kvPct}%` : "Cold";
      els.telKvBadge.classList.toggle("cold", kvPct === 0);
      els.headerTelemetryText.textContent = `${tel.model_name} · ${ttfa.toFixed(0)}→${Math.round(total)}ms · T${turnN}`;
    } else if (tel.tier === "cache") {
      els.telKvBadge.hidden = false;
      els.telKvBadge.textContent = "Cache Hit";
      els.telKvBadge.classList.remove("cold");
      els.headerTelemetryText.textContent = `${ttfa.toFixed(1)}ms cache · T${turnN}`;
    } else {
      els.telKvBadge.hidden = false;
      els.telKvBadge.textContent = "Instant";
      els.telKvBadge.classList.remove("cold");
      els.headerTelemetryText.textContent = `${ttfa.toFixed(1)}ms instant · T${turnN}`;
    }

    els.telLatency.textContent = `${Math.round(total)} ms`;
    els.telSpeed.textContent = tel.tokens_per_sec ? `${tel.tokens_per_sec.toFixed(1)} t/s` : "—";
    els.telCached.textContent = `${tel.cached_tokens || 0} tok`;
    els.telRam.textContent = `~${tel.mobile_ram_mb || 0} MB`;
    const speedPart = tel.tokens_per_sec ? ` · ${tel.tokens_per_sec.toFixed(1)} tok/s` : "";
    els.telemetryModelLine.textContent = `${tel.model_name} (${tel.model_size_mb} MB)${speedPart} · ${tel.engine}`;

    const ctx = data.context || null;
    if (ctx && els.ctxStepper) {
      const stage = ctx.turn_stage || "early_steer";
      els.ctxStepper.dataset.stage = stage;
      const order = ["early_steer", "mid_verify", "late_ship"];
      const curIdx = Math.max(0, order.indexOf(stage));
      els.ctxStepper.querySelectorAll(".step-node").forEach((node) => {
        const idx = order.indexOf(node.dataset.step);
        node.classList.toggle("active", idx === curIdx);
        node.classList.toggle("done", idx < curIdx);
      });
      const pct = Math.round((ctx.compression_ratio || 0) * 100);
      els.ctxBudget.textContent = pct > 0 ? `~${ctx.estimated_tokens}t (-${pct}%)` : `~${ctx.estimated_tokens}t`;
      els.ctxGoal.textContent = ctx.goal_prompt || "—";
      if (ctx.previous_user_prompt) {
        els.ctxPriorRow.hidden = false;
        els.ctxPrior.textContent = ctx.previous_user_prompt;
      } else {
        els.ctxPriorRow.hidden = true;
      }
    }

    // Deduplicate voice style words from contextual cues
    els.matchedCues.innerHTML = "";
    const skipCues = new Set(["lowercase", "sentence case", "no period"]);
    const filteredCues = (data.matched_cues || []).filter((c) => !skipCues.has(String(c).toLowerCase()));
    filteredCues.forEach((cue) => {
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
      top.textContent = `${ex.source} · ${ex.turn_number >= 4 ? "T4+" : `T${ex.turn_number || 2}`} · ${item.score.toFixed(2)}`;
      const ctxLine = document.createElement("div");
      ctxLine.className = "retrieved-ctx";
      ctxLine.textContent = `AI: ${ex.assistant_context.slice(0, 76)}${ex.assistant_context.length > 76 ? "…" : ""}`;
      const rep = document.createElement("div");
      rep.className = "retrieved-reply";
      rep.textContent = `“${ex.user_followup}”`;
      card.append(top, ctxLine, rep);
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
      thread.messages.push({ role: "assistant", tools: reply.tools, content: reply.content });
      renderMessages();
      overlay.predict({ force: true });
    }, 450);
  }

  async function loadHealth() {
    try {
      const r = await fetch("/api/v1/health");
      const data = await r.json();
      if (data.workspace_name) {
        state.workspaceName = data.workspace_name;
        if (state.surface === "antigravity") els.hostMeta.textContent = state.workspaceName;
      }
      const eng = data.engine || {};
      const engState = eng.state || (eng.status === "ok" ? "ready" : "starting");
      const prev = state.lastEngineState;
      state.lastEngineState = engState;
      const ok = engState === "ready";
      els.engineDot.className = "status-dot " + (ok ? "online" : "busy");
      els.pillStatusDot.className = "status-dot " + (ok ? "online" : "busy");
      els.engineStatusText.textContent = ok
        ? `Local · ${eng.model.name}`
        : engState === "missing_runtime"
        ? "Tier-0 Instant · no LLM"
        : "Warming local LLM…";
      if (engState === "starting") {
        clearTimeout(state.healthPollTimer);
        state.healthPollTimer = setTimeout(loadHealth, 1500);
      } else if (prev === "starting" && ok) {
        overlay.predict({ force: true });
      }
    } catch {
      els.engineDot.className = "status-dot";
      els.engineStatusText.textContent = "Offline";
    }
  }

  async function loadOnboarding() {
    if (localStorage.getItem("p4m_banner_dismissed") === "1") return;
    try {
      const r = await fetch("/api/v1/onboarding/status");
      if (!r.ok) return;
      const data = await r.json();
      if (data.is_seeded_only && data.total_files_found > 0) {
        const names = (data.discovered_sources || [])
          .filter((s) => s.available)
          .map((s) => `${s.label} (${s.file_count})`)
          .slice(0, 3)
          .join(" · ");
        els.firstRunBannerText.textContent = `Found your local histories: ${names}`;
        els.firstRunBanner.hidden = false;
      } else {
        els.firstRunBanner.hidden = true;
      }
    } catch {}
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
    if (els.harvestNewProfileCheck) {
      els.harvestNewProfileCheck.checked = data.active && data.active.source === "seeded";
    }
    els.learnedCount.textContent = `${data.stats.total_examples} pairs`;
    renderVoiceFingerprint(data.active, data.stats.total_examples);
  }

  function renderVoiceFingerprint(profile, totalExamples) {
    if (!els.vfName || !profile) return;
    const v = profile.voice || {};
    const punct = v.trailing_punctuation === "none" ? "no period" : v.trailing_punctuation || "standard";
    els.vfName.textContent = profile.name || "Active Voice";
    els.vfMeta.textContent = `${v.casing || "mixed"} · ${punct} · ${totalExamples || 0} pairs`;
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
      lbl.textContent = `${label} ${val.toFixed(1)}w`;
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
      opt.textContent = `${m.name}${m.installed ? "" : " (run setup)"}`;
      els.modelSelect.appendChild(opt);
    });
    const active = activeModelObj();
    if (active) {
      els.modelSizeTag.textContent = `${active.size_mb} MB`;
      els.telRam.textContent = `~${active.mobile_ram_mb} MB`;
      if (state.surface === "mobile") {
        els.hostMeta.textContent = `${active.name} · ~${active.mobile_ram_mb} MB RAM`;
        els.phoneModelLabel.textContent = `${active.name} · ~${active.mobile_ram_mb} MB`;
      }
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
      name.textContent = a.name;
      const badge = document.createElement("span");
      badge.className = "src-badge";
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
    els.memorySummary.textContent = `${data.count} secondary follow-up pairs stored locally for ${state.activeProfile ? state.activeProfile.name : "active profile"}.`;
    els.memoryTableBody.innerHTML = "";
    (data.examples || []).forEach((ex) => {
      const tr = document.createElement("tr");
      const tdTurn = document.createElement("td");
      tdTurn.textContent = ex.turn_number >= 4 ? "T4+" : `T${ex.turn_number || 2}`;
      const tdSrc = document.createElement("td");
      tdSrc.textContent = ex.source;
      const tdCtx = document.createElement("td");
      tdCtx.textContent = ex.assistant_context.slice(0, 88) + (ex.assistant_context.length > 88 ? "…" : "");
      const tdRep = document.createElement("td");
      tdRep.textContent = ex.user_followup;
      const tdWt = document.createElement("td");
      tdWt.textContent = ex.weight.toFixed(1);
      tr.append(tdTurn, tdSrc, tdCtx, tdRep, tdWt);
      els.memoryTableBody.appendChild(tr);
    });
  }

  const HARVEST_ICONS = {
    claude_code: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M12 3v18M3 12h18M5.6 5.6l12.8 12.8M18.4 5.6 5.6 18.4"/></svg>',
    codex: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>',
    antigravity: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3Z"/></svg>',
    gemini_cli: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l2.2 6.8L21 12l-6.8 2.2L12 21l-2.2-6.8L3 12l6.8-2.2Z"/></svg>',
    cursor: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="m4 4 7 16 2.5-6.5L20 11Z"/></svg>',
    cline: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect width="16" height="12" x="4" y="6" rx="2"/><circle cx="9" cy="12" r="1"/><circle cx="15" cy="12" r="1"/></svg>',
    opencode: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>',
    downloads: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
  };

  function syncHarvestBtnState() {
    if (!els.runHarvestBtn || !els.harvestSourcesGrid) return;
    const count = els.harvestSourcesGrid.querySelectorAll('input[type="checkbox"]:checked').length;
    els.runHarvestBtn.disabled = count === 0;
  }

  async function loadHarvestSources() {
    if (!els.harvestSourcesGrid) return;
    try {
      const r = await fetch("/api/v1/harvest/discover");
      const data = await r.json();
      const sources = (data.sources || []).sort((a, b) => Number(b.available) - Number(a.available));
      els.harvestSourcesGrid.innerHTML = "";
      let anyFound = false;
      sources.forEach((s) => {
        if (s.available) anyFound = true;
        const label = document.createElement("label");
        label.className = "harvest-row" + (s.available ? " available" : "");
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.value = s.id;
        cb.checked = Boolean(s.available);
        cb.addEventListener("change", syncHarvestBtnState);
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
      if (!anyFound) {
        const note = document.createElement("div");
        note.className = "empty-note";
        note.textContent = "No local logs found in standard paths yet — use Web Chat Sync to pull Claude, ChatGPT, or Gemini chats.";
        els.harvestSourcesGrid.appendChild(note);
      }
      syncHarvestBtnState();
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
      if (state.webBookmarklet) els.webBookmarkletLink.href = state.webBookmarklet;
    } catch {}
  }

  async function loadClaudeRetention() {
    if (!els.claudeRetentionText) return;
    try {
      const r = await fetch("/api/v1/harvest/claude-retention");
      if (!r.ok) return;
      const d = await r.json();
      const histNote = d.history_jsonl_exists ? ` · ${d.history_jsonl_prompts} all-time prompts in history.jsonl` : "";
      const webTotal = Number((d.sync_summary && d.sync_summary.total_web_chats) || 0);
      const webNote = webTotal > 0 ? ` · ${webTotal} web chat(s) synced` : "";
      if (d.protected) {
        els.claudeRetentionText.textContent = `Protected (${d.effective_cleanup_days} days retention)${histNote}${webNote}`;
        if (els.protectClaudeBtn) {
          els.protectClaudeBtn.textContent = "Protected ✓";
          els.protectClaudeBtn.disabled = true;
        }
      } else {
        els.claudeRetentionText.textContent = `Claude Code auto-deletes session logs after ${d.effective_cleanup_days} days${histNote}${webNote}`;
        if (els.protectClaudeBtn) {
          els.protectClaudeBtn.textContent = "Protect Future Logs";
          els.protectClaudeBtn.disabled = false;
        }
      }
    } catch {
      els.claudeRetentionText.textContent = "Could not inspect ~/.claude/settings.json.";
    }
  }

  function showStudioTab(tabName) {
    els.studioModal.querySelectorAll(".studio-nav-btn").forEach((b) => {
      const active = b.dataset.tab === tabName;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", String(active));
    });
    els.studioModal.querySelectorAll(".studio-panel").forEach((p) => {
      const id = `panel${tabName[0].toUpperCase()}${tabName.slice(1)}`;
      p.classList.toggle("active", p.id === id);
    });
    if (els.studioPaneTitle) els.studioPaneTitle.textContent = STUDIO_TITLES[tabName] || "Style Studio";
    if (tabName === "memory") loadMemoryTable();
    if (tabName === "harvest") loadHarvestSources();
    if (tabName === "websync") {
      loadWebExtractor();
      loadClaudeRetention();
    }
  }

  function openStudio(tabName = "harvest") {
    state.lastFocusBeforeModal = document.activeElement;
    els.studioModal.hidden = false;
    showStudioTab(tabName);
    els.closeStudioBtn.focus();
  }

  function closeStudio() {
    els.studioModal.hidden = true;
    state.lastFocusBeforeModal?.focus?.();
  }

  function renderSamplePairsSuffix(samples) {
    if (!Array.isArray(samples) || !samples.length) return "";
    return "\n" + samples.slice(0, 2).map((p) => `• “${p.user_followup}”`).join("\n");
  }

  // Event wiring
  els.surfaceNav.querySelectorAll(".surface-btn").forEach((btn) => {
    btn.addEventListener("click", () => setSurface(btn.dataset.surface, true));
  });

  els.themeToggleBtn.addEventListener("click", () => {
    const cur = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
    state.themeOverride = cur === "dark" ? "light" : "dark";
    localStorage.setItem("p4m_theme", state.themeOverride);
    applyTheme();
  });

  els.toggleSidebarBtn.addEventListener("click", () => {
    const open = els.appShell.classList.toggle("sidebar-open");
    els.drawerScrim.hidden = !open;
  });

  els.drawerScrim.addEventListener("click", () => {
    els.appShell.classList.remove("sidebar-open");
    if (window.innerWidth <= 1080) setInspectorCollapsed(true);
    els.drawerScrim.hidden = true;
  });

  els.profileSelect.addEventListener("change", async () => {
    await fetch("/api/v1/profile/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile_id: els.profileSelect.value }),
    });
    await loadProfiles();
    overlay.predict({ force: true });
  });

  els.modelSelect.addEventListener("change", async () => {
    els.engineDot.className = "status-dot busy";
    els.engineStatusText.textContent = "Swapping model…";
    const r = await fetch("/api/v1/models/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_id: els.modelSelect.value }),
    });
    await loadModels();
    await loadHealth();
    if (r.ok) overlay.predict({ force: true });
  });

  els.predictNowBtn.addEventListener("click", () => overlay.predict({ force: true, bypassCache: true }));
  els.headerTelemetryPill.addEventListener("click", () => setInspectorCollapsed(!els.appShell.classList.contains("inspector-collapsed")));
  els.toggleInspectorBtn.addEventListener("click", () => setInspectorCollapsed(!els.appShell.classList.contains("inspector-collapsed")));
  els.closeInspectorBtn.addEventListener("click", () => setInspectorCollapsed(true));

  els.sendBtn.addEventListener("click", sendMessage);
  els.promptInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });

  // Global keyboard shortcuts: Cmd/Ctrl+I toggles Inspector, Escape closes Studio
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "i") {
      e.preventDefault();
      setInspectorCollapsed(!els.appShell.classList.contains("inspector-collapsed"));
    } else if (e.key === "Escape" && !els.studioModal.hidden) {
      e.preventDefault();
      closeStudio();
    }
  });

  // Banner
  els.quickLearnBtn.addEventListener("click", async () => {
    els.quickLearnBtn.textContent = "Learning…";
    const r = await fetch("/api/v1/harvest/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ create_new_profile: true }),
    });
    if (r.ok) {
      els.firstRunBanner.hidden = true;
      await loadProfiles();
      overlay.predict({ force: true });
    } else {
      openStudio("harvest");
    }
  });
  els.dismissBannerBtn.addEventListener("click", () => {
    localStorage.setItem("p4m_banner_dismissed", "1");
    els.firstRunBanner.hidden = true;
  });

  // Studio Modal events
  els.openStudioBtn.addEventListener("click", () => openStudio("harvest"));
  els.closeStudioBtn.addEventListener("click", closeStudio);
  els.studioModal.addEventListener("click", (e) => {
    if (e.target === els.studioModal) closeStudio();
  });
  els.studioModal.querySelectorAll(".studio-nav-btn").forEach((b) => {
    b.addEventListener("click", () => showStudioTab(b.dataset.tab));
  });
  els.memoryRefreshBtn.addEventListener("click", loadMemoryTable);
  els.refreshDiscoverBtn.addEventListener("click", loadHarvestSources);

  // Prevent clicking the bookmarklet from executing inside Studio itself
  els.webBookmarkletLink.addEventListener("click", (e) => {
    e.preventDefault();
    els.webSyncResultBox.hidden = false;
    els.webSyncResultBox.className = "studio-feedback";
    els.webSyncResultBox.textContent = "Drag this button to your bookmarks bar, or click Copy Web Extractor and run it inside Claude/ChatGPT/Gemini.";
  });

  els.runHarvestBtn.addEventListener("click", async () => {
    const checked = Array.from(els.harvestSourcesGrid.querySelectorAll('input[type="checkbox"]:checked')).map((el) => el.value);
    if (!checked.length) return;
    els.harvestResultBox.hidden = false;
    els.harvestResultBox.className = "studio-feedback";
    els.harvestResultBox.textContent = "Scanning selected local folders…";
    const r = await fetch("/api/v1/harvest/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        sources: checked,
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
      `Scanned ${data.total_files_scanned} file(s) → +${data.new_pairs_added} follow-ups (${data.duplicates_skipped} dupes, ${data.opening_prompts_skipped} openings skipped).` +
      renderSamplePairsSuffix(data.sample_pairs);
    els.firstRunBanner.hidden = true;
    await loadProfiles();
    await loadMemoryTable();
    overlay.predict({ force: true });
  });

  els.copyWebExtractorBtn.addEventListener("click", async () => {
    if (!state.webExtractorSnippet) await loadWebExtractor();
    try {
      await navigator.clipboard.writeText(state.webExtractorSnippet);
      els.copyWebExtractorBtn.textContent = "Copied!";
      setTimeout(() => (els.copyWebExtractorBtn.textContent = "Copy All-Time Extractor"), 1600);
    } catch {
      els.webSyncPasteInput.value = state.webExtractorSnippet;
      els.webSyncPasteInput.closest("details")?.setAttribute("open", "");
      els.webSyncPasteInput.select();
    }
  });

  if (els.protectClaudeBtn) {
    els.protectClaudeBtn.addEventListener("click", async () => {
      els.protectClaudeBtn.disabled = true;
      els.protectClaudeBtn.textContent = "Saving…";
      const r = await fetch("/api/v1/harvest/protect-claude-retention", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ days: 99999 }),
      });
      if (r.ok) {
        await loadClaudeRetention();
        els.webSyncResultBox.hidden = false;
        els.webSyncResultBox.className = "studio-feedback";
        els.webSyncResultBox.textContent = "Saved cleanupPeriodDays: 99999 in ~/.claude/settings.json — future Claude Code logs are kept indefinitely.";
      } else {
        els.protectClaudeBtn.disabled = false;
        els.protectClaudeBtn.textContent = "Protect Future Logs";
        els.webSyncResultBox.hidden = false;
        els.webSyncResultBox.className = "studio-feedback error";
        els.webSyncResultBox.textContent = "Could not update ~/.claude/settings.json.";
      }
    });
  }

  if (els.runSshHarvestBtn) {
    els.runSshHarvestBtn.addEventListener("click", async () => {
      const hosts = (els.sshHostsInput?.value || "")
        .split(",")
        .map((h) => h.trim())
        .filter(Boolean);
      els.webSyncResultBox.hidden = false;
      if (!hosts.length) {
        els.webSyncResultBox.className = "studio-feedback error";
        els.webSyncResultBox.textContent = "Enter one or more SSH hosts (e.g. macbook.local, user@devbox).";
        return;
      }
      els.runSshHarvestBtn.disabled = true;
      els.runSshHarvestBtn.textContent = "Pulling…";
      els.webSyncResultBox.className = "studio-feedback";
      els.webSyncResultBox.textContent = `Pulling history over read-only SSH from ${hosts.join(", ")}…`;
      try {
        const r = await fetch("/api/v1/harvest/ssh", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ hosts }),
        });
        const data = await r.json();
        if (!r.ok) {
          els.webSyncResultBox.className = "studio-feedback error";
          els.webSyncResultBox.textContent = data.detail || "SSH harvest failed.";
          return;
        }
        const warn = data.errors && data.errors.length ? `\nWarnings: ${data.errors.slice(0, 2).join("; ")}` : "";
        els.webSyncResultBox.textContent =
          `Pulled ${data.total_files_scanned} file(s) → +${data.new_pairs_added} follow-ups (${data.duplicates_skipped} dupes skipped).` +
          renderSamplePairsSuffix(data.sample_pairs) +
          warn;
        await loadProfiles();
        await loadMemoryTable();
        overlay.predict({ force: true });
      } catch {
        els.webSyncResultBox.className = "studio-feedback error";
        els.webSyncResultBox.textContent = "SSH harvest request failed.";
      } finally {
        els.runSshHarvestBtn.disabled = false;
        els.runSshHarvestBtn.textContent = "Pull via SSH";
      }
    });
  }

  els.applyWebSyncBtn.addEventListener("click", async () => {
    els.webSyncResultBox.hidden = false;
    els.webSyncResultBox.className = "studio-feedback";
    const raw = (els.webSyncPasteInput.value || "").trim();
    if (!raw) {
      els.webSyncPasteInput.closest("details")?.setAttribute("open", "");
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
      `Synced ${data.format_detected} · +${data.new_pairs_added} follow-ups (${data.duplicates_skipped} dupes skipped).` +
      renderSamplePairsSuffix(data.sample_pairs);
    await loadProfiles();
    await loadMemoryTable();
    overlay.predict({ force: true });
  });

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
      els.historyPasteInput.value = `[ZIP archive staged: ${file.name} (${Math.max(1, Math.round(file.size / 1024))} KB)]`;
    } else {
      els.historyPasteInput.dataset.encoding = "text";
      delete els.historyPasteInput.dataset.zipBase64;
      els.historyPasteInput.value = await file.text();
    }
  }

  ["dragover", "dragenter"].forEach((evt) => {
    els.dropZone.addEventListener(evt, (e) => { e.preventDefault(); els.dropZone.classList.add("dragover"); });
  });
  ["dragleave", "drop"].forEach((evt) => {
    els.dropZone.addEventListener(evt, (e) => { e.preventDefault(); els.dropZone.classList.remove("dragover"); });
  });
  els.dropZone.addEventListener("drop", async (e) => {
    await stageImportedFile(e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]);
  });
  els.historyFileInput.addEventListener("change", async () => {
    await stageImportedFile(els.historyFileInput.files && els.historyFileInput.files[0]);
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
      `Detected ${data.format_detected} · +${data.new_pairs_added ?? data.secondary_pairs_extracted} follow-ups (${data.opening_prompts_skipped} openings skipped).` +
      renderSamplePairsSuffix(data.sample_pairs);
    await loadProfiles();
    await loadMemoryTable();
    overlay.predict({ force: true });
  });

  // Boot
  async function init() {
    applyTheme();
    const savedCollapsed = localStorage.getItem("p4m_inspector_collapsed");
    setInspectorCollapsed(savedCollapsed === null ? true : savedCollapsed === "1");
    renderThreads();
    setSurface("antigravity", false);
    await Promise.all([loadHealth(), loadProfiles(), loadModels(), loadAdapters(), loadMetaPrompt(), loadOnboarding()]);
    if (location.hash === "#studio") openStudio("harvest");
    overlay.predict({ force: true });
  }

  init();
})();
