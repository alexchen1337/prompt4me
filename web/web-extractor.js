(async function prompt4meWebExtractor() {
  "use strict";

  const opts = Object.assign(
    {
      daemonUrl: "http://127.0.0.1:47821",
      maxConversations: 0,
      scanSidebar: false,
      autoDownloadOnCsp: true,
      paceMs: 140,
      batchSize: 15,
      forceCspFallback: false,
      syncToken: "",
    },
    window.__PROMPT4ME_SYNC_OPTS || {}
  );

  const SLEEP = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const CLEAN = (s, maxLen = 480) => {
    const out = String(s || "").replace(/\s+/g, " ").trim();
    return out.length > maxLen ? out.slice(0, maxLen - 1).trimEnd() + "…" : out;
  };
  const MAX_CONVS = Number(opts.maxConversations) > 0 ? Number(opts.maxConversations) : 0;
  const BATCH_SIZE = Math.max(1, Number(opts.batchSize) || 15);
  const DAEMON_BASE = String(opts.daemonUrl || "http://127.0.0.1:47821").replace(/\/+$/, "");

  function syncHeaders(withJson) {
    const h = {};
    if (withJson) h["Content-Type"] = "application/json";
    if (opts.syncToken) h["X-Prompt4Me-Sync-Token"] = String(opts.syncToken);
    return h;
  }

  let stopRequested = false;

  function makeToast() {
    const old = document.getElementById("prompt4me-sync-toast-host");
    if (old) old.remove();
    const host = document.createElement("div");
    host.id = "prompt4me-sync-toast-host";
    host.style.cssText = "all:initial;position:fixed;right:18px;bottom:18px;z-index:2147483647;";
    const shadow = host.attachShadow({ mode: "open" });

    const dark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    const style = document.createElement("style");
    style.textContent = `
      .card {
        width: 352px; max-width: calc(100vw - 36px);
        background: ${dark ? "rgba(24,25,29,0.96)" : "rgba(255,255,255,0.96)"};
        color: ${dark ? "#f3f2ed" : "#161615"};
        border: 1px solid ${dark ? "rgba(255,255,255,0.12)" : "rgba(0,0,0,0.10)"};
        border-radius: 14px; padding: 12px 14px;
        font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", system-ui, sans-serif;
        font-size: 12.5px; line-height: 1.45;
        box-shadow: 0 16px 36px rgba(0,0,0,${dark ? "0.45" : "0.14"});
        backdrop-filter: blur(20px);
        display: flex; flex-direction: column; gap: 8px;
      }
      .hdr { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
      .title { font-size: 12px; font-weight: 600; display: flex; align-items: center; gap: 6px; }
      .dot { width: 7px; height: 7px; border-radius: 99px; background: #059669; }
      .close { border: none; background: transparent; color: ${dark ? "#a1a1aa" : "#71717a"}; font-size: 16px; line-height: 1; cursor: pointer; padding: 0 2px; }
      .status { color: ${dark ? "#d4d4d8" : "#3f3f46"}; }
      .status.err { color: ${dark ? "#f87171" : "#b91c1c"}; }
      .bar { height: 3px; border-radius: 99px; background: ${dark ? "rgba(255,255,255,0.10)" : "rgba(0,0,0,0.08)"}; overflow: hidden; }
      .bar-fill { height: 100%; width: 0%; background: #059669; border-radius: 99px; transition: width 160ms ease; }
      .actions { display: flex; gap: 6px; flex-wrap: wrap; }
      .btn {
        border: 1px solid ${dark ? "rgba(255,255,255,0.16)" : "rgba(0,0,0,0.14)"};
        background: ${dark ? "#27272a" : "#f4f4f0"};
        color: ${dark ? "#f4f4f5" : "#18181b"};
        border-radius: 8px; padding: 5px 10px; font-size: 11.5px; font-weight: 500; cursor: pointer;
      }
      .btn.primary {
        background: ${dark ? "#f4f4f5" : "#18181b"};
        color: ${dark ? "#18181b" : "#fafaf8"};
        border-color: transparent;
      }
    `;

    const card = document.createElement("div");
    card.className = "card";
    const hdr = document.createElement("div");
    hdr.className = "hdr";
    const title = document.createElement("div");
    title.className = "title";
    title.innerHTML = '<span class="dot"></span><span>prompt4me All-Time Sync</span>';
    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "close";
    closeBtn.textContent = "×";
    closeBtn.onclick = () => {
      stopRequested = true;
      host.remove();
    };
    hdr.append(title, closeBtn);

    const status = document.createElement("div");
    status.className = "status";
    status.textContent = "Preparing all-time scan…";

    const bar = document.createElement("div");
    bar.className = "bar";
    bar.style.display = "none";
    const barFill = document.createElement("div");
    barFill.className = "bar-fill";
    bar.appendChild(barFill);

    const actions = document.createElement("div");
    actions.className = "actions";
    actions.style.display = "none";

    card.append(hdr, status, bar, actions);
    shadow.append(style, card);
    document.body.appendChild(host);

    return {
      el: host,
      setStatus(msg, isError) {
        status.textContent = msg;
        status.className = isError ? "status err" : "status";
      },
      setProgress(done, total) {
        if (!total || total <= 0) {
          bar.style.display = "none";
          return;
        }
        bar.style.display = "block";
        const pct = Math.max(2, Math.min(100, Math.round((done / total) * 100)));
        barFill.style.width = pct + "%";
      },
      setActions(items) {
        actions.innerHTML = "";
        if (!items || !items.length) {
          actions.style.display = "none";
          return;
        }
        actions.style.display = "flex";
        for (const item of items) {
          const b = document.createElement("button");
          b.type = "button";
          b.className = item.primary ? "btn primary" : "btn";
          b.textContent = item.label;
          b.onclick = item.onClick;
          actions.appendChild(b);
        }
      },
      autoClose(delayMs) {
        setTimeout(() => {
          if (host.isConnected) host.remove();
        }, delayMs);
      },
    };
  }

  async function fetchWithRetry(url, init, maxRetries = 4) {
    let attempt = 0;
    while (true) {
      let resp;
      try {
        resp = await fetch(url, init);
      } catch (err) {
        if (attempt >= maxRetries || stopRequested) throw err;
        attempt += 1;
        await SLEEP(Math.min(6000, 400 * Math.pow(2, attempt)));
        continue;
      }
      if ((resp.status === 429 || resp.status === 502 || resp.status === 503 || resp.status === 504) && attempt < maxRetries && !stopRequested) {
        const retryAfterRaw = resp.headers && resp.headers.get ? resp.headers.get("retry-after") : null;
        let waitMs = Math.min(8000, 500 * Math.pow(2, attempt));
        if (retryAfterRaw) {
          const secs = Number(retryAfterRaw);
          if (Number.isFinite(secs) && secs >= 0) waitMs = Math.min(10000, secs * 1000 + 100);
        }
        attempt += 1;
        await SLEEP(waitMs);
        continue;
      }
      return resp;
    }
  }

  async function fetchSyncedIds(source) {
    if (opts.forceCspFallback) return new Set();
    try {
      const ac = typeof AbortController !== "undefined" ? new AbortController() : null;
      const timer = ac ? setTimeout(() => ac.abort(), 2500) : null;
      const url = DAEMON_BASE + "/api/v1/harvest/synced-ids?source=" + encodeURIComponent(source);
      const resp = await fetch(url, {
        method: "GET",
        headers: syncHeaders(false),
        signal: ac ? ac.signal : undefined,
      });
      if (timer) clearTimeout(timer);
      if (resp.ok) {
        const data = await resp.json();
        return new Set(Array.isArray(data.ids) ? data.ids.map(String) : []);
      }
    } catch (_) {}
    return new Set();
  }

  function dedupeConsecutive(messages) {
    const out = [];
    for (const m of messages) {
      if (!m || !m.content) continue;
      if (out.length && out[out.length - 1].role === m.role && out[out.length - 1].content === m.content) {
        continue;
      }
      out.push(m);
    }
    return out;
  }

  function inChrome(el) {
    return Boolean(el.closest && el.closest("nav, header, aside, footer, button"));
  }

  function extractGenericDom() {
    const nodes = document.querySelectorAll("[data-message-author-role], [data-role]");
    const messages = [];
    for (const node of nodes) {
      if (inChrome(node)) continue;
      const roleAttr = String(node.getAttribute("data-message-author-role") || node.getAttribute("data-role") || "").toLowerCase();
      const role = roleAttr === "user" || roleAttr === "human" ? "user" : roleAttr === "assistant" || roleAttr === "model" ? "assistant" : "";
      if (!role) continue;
      const content = CLEAN(node.innerText || node.textContent || "");
      if (content) messages.push({ role, content });
    }
    if (messages.length >= 2) {
      return [{ id: "dom-active", messages: dedupeConsecutive(messages) }];
    }
    const altNodes = document.querySelectorAll('[data-testid*="user-message"], [data-testid*="assistant-message"], [data-testid*="message"]');
    const altMsgs = [];
    for (const node of altNodes) {
      if (inChrome(node)) continue;
      const tid = String(node.getAttribute("data-testid") || "").toLowerCase();
      const role = tid.includes("user") ? "user" : tid.includes("assistant") || tid.includes("bot") || tid.includes("model") ? "assistant" : "";
      if (!role) continue;
      const content = CLEAN(node.innerText || node.textContent || "");
      if (content) altMsgs.push({ role, content });
    }
    const clean = dedupeConsecutive(altMsgs);
    return clean.length >= 2 ? [{ id: "dom-testid", messages: clean }] : [];
  }

  function extractClaudeDom() {
    const nodes = document.querySelectorAll('[data-testid="user-message"], .font-claude-message, .font-claude-response, [data-message-author-role]');
    const messages = [];
    for (const node of nodes) {
      if (inChrome(node)) continue;
      let role = "";
      const roleAttr = String(node.getAttribute("data-message-author-role") || "").toLowerCase();
      if (node.matches('[data-testid="user-message"]') || roleAttr === "user" || roleAttr === "human") {
        role = "user";
      } else if (node.matches(".font-claude-message, .font-claude-response") || roleAttr === "assistant") {
        role = "assistant";
      }
      if (!role) continue;
      const content = CLEAN(node.innerText || node.textContent || "");
      if (content) messages.push({ role, content });
    }
    const clean = dedupeConsecutive(messages);
    return clean.length >= 2 ? [{ id: "claude-dom", messages: clean }] : extractGenericDom();
  }

  function parseClaudeMessagesArray(rawList) {
    const messages = [];
    if (!Array.isArray(rawList)) return messages;
    for (const m of rawList) {
      if (!m) continue;
      const sender = String(m.sender || m.role || (m.message && m.message.role) || "").toLowerCase();
      const role = sender === "human" || sender === "user" ? "user" : sender === "assistant" || sender === "agent" ? "assistant" : "";
      if (!role) continue;
      let text = "";
      const contentSrc = m.content !== undefined ? m.content : (m.message && m.message.content);
      if (Array.isArray(contentSrc)) {
        text = contentSrc
          .filter((b) => b && (b.type === "text" || typeof b === "string"))
          .map((b) => (typeof b === "string" ? b : b.text || ""))
          .join(" ");
      } else if (typeof contentSrc === "string") {
        text = contentSrc;
      }
      if (!text && typeof m.text === "string") text = m.text;
      const cleaned = CLEAN(text);
      if (cleaned) messages.push({ role, content: cleaned });
    }
    return dedupeConsecutive(messages);
  }

  async function extractClaude(toast, syncedIds, pushConversation) {
    let totalFound = 0;
    let skippedExisting = 0;
    const seenIds = new Set();

    try {
      toast.setStatus("Reading Claude organizations…");
      const orgResp = await fetchWithRetry("/api/organizations", { credentials: "include" });
      if (orgResp.ok) {
        const orgs = await orgResp.json();
        const orgList = (Array.isArray(orgs) ? orgs : []).filter((o) => o && o.uuid);
        const targetOrgs = orgList.filter(
          (o) => !Array.isArray(o.capabilities) || o.capabilities.includes("chat") || o.capabilities.includes("code") || orgList.length === 1
        );
        const activeOrgs = targetOrgs.length ? targetOrgs : orgList;

        for (let oi = 0; oi < activeOrgs.length && !stopRequested; oi += 1) {
          const orgId = activeOrgs[oi].uuid;
          const allItems = [];
          const pageLimit = 100;
          let offset = 0;
          let keepPaging = true;

          while (keepPaging && !stopRequested) {
            toast.setStatus("Listing Claude chats (org " + (oi + 1) + "/" + activeOrgs.length + ", offset " + offset + ")…");
            const listUrl =
              "/api/organizations/" + encodeURIComponent(orgId) +
              "/chat_conversations?limit=" + pageLimit + "&offset=" + offset;
            const listResp = await fetchWithRetry(listUrl, { credentials: "include" });
            if (!listResp.ok) break;
            const pageData = await listResp.json();
            const items = Array.isArray(pageData) ? pageData : (Array.isArray(pageData && pageData.conversations) ? pageData.conversations : []);
            if (!items.length) break;
            let newInPage = 0;
            for (const item of items) {
              const cid = item && item.uuid ? String(item.uuid) : "";
              if (!cid || seenIds.has(cid)) continue;
              seenIds.add(cid);
              allItems.push(item);
              newInPage += 1;
              if (MAX_CONVS > 0 && allItems.length >= MAX_CONVS) {
                keepPaging = false;
                break;
              }
            }
            if (!newInPage || items.length < pageLimit) break;
            offset += items.length;
            if (opts.paceMs > 0) await SLEEP(opts.paceMs);
          }

          for (let i = 0; i < allItems.length && !stopRequested; i += 1) {
            const item = allItems[i];
            const cid = String(item.uuid);
            if (syncedIds.has(cid)) {
              skippedExisting += 1;
              continue;
            }
            toast.setProgress(i + 1, allItems.length);
            toast.setStatus("Syncing Claude " + (i + 1) + "/" + allItems.length + (skippedExisting ? " (" + skippedExisting + " cached)" : "") + "…");
            const detailUrl =
              "/api/organizations/" + encodeURIComponent(orgId) +
              "/chat_conversations/" + encodeURIComponent(cid) +
              "?tree=True&rendering_mode=messages&render_all_tools=true";
            const detailResp = await fetchWithRetry(detailUrl, { credentials: "include" });
            if (detailResp.ok) {
              const detail = await detailResp.json();
              const cleanMsgs = parseClaudeMessagesArray(detail.chat_messages || detail.messages || []);
              if (cleanMsgs.length >= 2) {
                totalFound += 1;
                await pushConversation({ id: cid, title: item.name || "", messages: cleanMsgs });
              }
            }
            if (opts.paceMs > 0 && i < allItems.length - 1) await SLEEP(opts.paceMs);
          }

          if (!stopRequested) {
            const codeEndpoints = [
              "/api/organizations/" + encodeURIComponent(orgId) + "/code_sessions?limit=100",
              "/api/organizations/" + encodeURIComponent(orgId) + "/claude_code/sessions?limit=100",
              "/api/organizations/" + encodeURIComponent(orgId) + "/sessions?limit=100",
            ];
            for (const ep of codeEndpoints) {
              if (stopRequested) break;
              try {
                const cResp = await fetchWithRetry(ep, { credentials: "include" }, 1);
                if (!cResp.ok) continue;
                const cData = await cResp.json();
                const sessions = Array.isArray(cData) ? cData : (Array.isArray(cData && (cData.data || cData.sessions || cData.items)) ? (cData.data || cData.sessions || cData.items) : []);
                for (let si = 0; si < sessions.length && !stopRequested; si += 1) {
                  const sess = sessions[si];
                  const sid = sess && (sess.id || sess.uuid) ? String(sess.id || sess.uuid) : "";
                  if (!sid || seenIds.has("code:" + sid) || syncedIds.has("code:" + sid)) {
                    if (syncedIds.has("code:" + sid)) skippedExisting += 1;
                    continue;
                  }
                  seenIds.add("code:" + sid);
                  const inlineMsgs = parseClaudeMessagesArray(sess.messages || sess.chat_messages || sess.events || []);
                  if (inlineMsgs.length >= 2) {
                    totalFound += 1;
                    await pushConversation({ id: "code:" + sid, title: sess.title || sess.name || "Claude Code Cloud", messages: inlineMsgs });
                    continue;
                  }
                  const detailEp = ep.split("?")[0] + "/" + encodeURIComponent(sid);
                  try {
                    const sdResp = await fetchWithRetry(detailEp, { credentials: "include" }, 1);
                    if (sdResp.ok) {
                      const sd = await sdResp.json();
                      const msgs = parseClaudeMessagesArray(sd.messages || sd.chat_messages || sd.events || []);
                      if (msgs.length >= 2) {
                        totalFound += 1;
                        await pushConversation({ id: "code:" + sid, title: sd.title || sd.name || "Claude Code Cloud", messages: msgs });
                      }
                    }
                  } catch (_) {}
                }
              } catch (_) {}
            }
          }
        }
      }
    } catch (_) {}

    if (!stopRequested) {
      try {
        const v1Resp = await fetchWithRetry("/v1/sessions", { credentials: "include" }, 1);
        if (v1Resp.ok) {
          const v1Data = await v1Resp.json();
          const v1List = Array.isArray(v1Data) ? v1Data : (Array.isArray(v1Data && v1Data.data) ? v1Data.data : []);
          for (const sess of v1List) {
            if (stopRequested) break;
            const sid = sess && sess.id ? String(sess.id) : "";
            if (!sid || seenIds.has("v1:" + sid) || syncedIds.has("v1:" + sid)) {
              if (syncedIds.has("v1:" + sid)) skippedExisting += 1;
              continue;
            }
            seenIds.add("v1:" + sid);
            let msgs = parseClaudeMessagesArray(sess.messages || sess.events || []);
            if (msgs.length < 2) {
              try {
                const evResp = await fetchWithRetry("/v1/sessions/" + encodeURIComponent(sid) + "/events", { credentials: "include" }, 1);
                if (evResp.ok) {
                  const evData = await evResp.json();
                  const evArr = Array.isArray(evData) ? evData : (Array.isArray(evData && (evData.data || evData.events)) ? (evData.data || evData.events) : []);
                  msgs = parseClaudeMessagesArray(evArr);
                }
              } catch (_) {}
            }
            if (msgs.length >= 2) {
              totalFound += 1;
              await pushConversation({ id: "v1:" + sid, title: sess.title || "Claude Code Cloud", messages: msgs });
            }
          }
        }
      } catch (_) {}
    }

    if (totalFound === 0 && skippedExisting === 0 && !stopRequested) {
      toast.setStatus("Falling back to live Claude DOM…");
      const domConvs = extractClaudeDom();
      for (const c of domConvs) {
        totalFound += 1;
        await pushConversation(c);
      }
    }
    return { totalFound, skippedExisting };
  }

  function linearizeChatGPTMapping(mapping, currentNode) {
    if (!mapping || typeof mapping !== "object") return [];
    let chain = [];
    if (currentNode && mapping[currentNode]) {
      const seen = new Set();
      let nodeId = currentNode;
      while (nodeId && mapping[nodeId] && !seen.has(nodeId)) {
        seen.add(nodeId);
        chain.push(mapping[nodeId]);
        nodeId = mapping[nodeId].parent;
      }
      chain.reverse();
    } else {
      chain = Object.values(mapping).sort((a, b) => {
        const ta = (a && a.message && a.message.create_time) || 0;
        const tb = (b && b.message && b.message.create_time) || 0;
        return ta - tb;
      });
    }
    const messages = [];
    for (const node of chain) {
      const msg = node && node.message;
      if (!msg) continue;
      if (msg.metadata && msg.metadata.is_visually_hidden_from_conversation) continue;
      if (msg.recipient && String(msg.recipient).toLowerCase() !== "all") continue;
      const role = msg.author && msg.author.role;
      if (role !== "user" && role !== "assistant") continue;
      let raw = "";
      if (typeof msg.content === "string") {
        raw = msg.content;
      } else if (msg.content && typeof msg.content === "object") {
        const ct = String(msg.content.content_type || "").toLowerCase();
        if (["thoughts", "reasoning_recap", "user_editable_context", "code", "system_error"].includes(ct)) continue;
        if (Array.isArray(msg.content.parts)) {
          raw = msg.content.parts.filter((p) => typeof p === "string").join(" ");
        } else if (typeof msg.content.text === "string") {
          raw = msg.content.text;
        }
      }
      const content = CLEAN(raw);
      if (content) messages.push({ role, content });
    }
    return dedupeConsecutive(messages);
  }

  async function extractChatGPT(toast, syncedIds, pushConversation) {
    let totalFound = 0;
    let skippedExisting = 0;
    const seenIds = new Set();

    try {
      toast.setStatus("Reading ChatGPT session…");
      const sessResp = await fetchWithRetry("/api/auth/session", { credentials: "include" });
      if (sessResp.ok) {
        const sess = await sessResp.json();
        const token = sess && sess.accessToken ? String(sess.accessToken) : "";
        const headers = token ? { Authorization: "Bearer " + token } : {};
        const allItems = [];
        const pageLimit = 100;

        for (const archivedFlag of [false, true]) {
          if (stopRequested) break;
          let offset = 0;
          let keepPaging = true;
          while (keepPaging && !stopRequested) {
            const label = archivedFlag ? "archived" : "active";
            toast.setStatus("Listing ChatGPT " + label + " chats (offset " + offset + ")…");
            const qs = "?offset=" + offset + "&limit=" + pageLimit + "&order=updated" + (archivedFlag ? "&is_archived=true" : "");
            const listResp = await fetchWithRetry("/backend-api/conversations" + qs, { credentials: "include", headers });
            if (!listResp.ok) break;
            const data = await listResp.json();
            const items = Array.isArray(data.items) ? data.items : [];
            if (!items.length) break;
            let newInPage = 0;
            for (const item of items) {
              const cid = item && item.id ? String(item.id) : "";
              if (!cid || seenIds.has(cid)) continue;
              seenIds.add(cid);
              allItems.push(item);
              newInPage += 1;
              if (MAX_CONVS > 0 && allItems.length >= MAX_CONVS) {
                keepPaging = false;
                break;
              }
            }
            const totalReported = typeof data.total === "number" ? data.total : 0;
            if (!newInPage || items.length < pageLimit || (totalReported > 0 && offset + items.length >= totalReported)) break;
            offset += items.length;
            if (opts.paceMs > 0) await SLEEP(opts.paceMs);
          }
          if (MAX_CONVS > 0 && allItems.length >= MAX_CONVS) break;
        }

        for (let i = 0; i < allItems.length && !stopRequested; i += 1) {
          const item = allItems[i];
          const cid = String(item.id);
          if (syncedIds.has(cid)) {
            skippedExisting += 1;
            continue;
          }
          toast.setProgress(i + 1, allItems.length);
          toast.setStatus("Syncing ChatGPT " + (i + 1) + "/" + allItems.length + (skippedExisting ? " (" + skippedExisting + " cached)" : "") + "…");
          const detailResp = await fetchWithRetry(
            "/backend-api/conversation/" + encodeURIComponent(cid),
            { credentials: "include", headers }
          );
          if (detailResp.ok) {
            const detail = await detailResp.json();
            const messages = linearizeChatGPTMapping(detail.mapping, detail.current_node);
            if (messages.length >= 2) {
              totalFound += 1;
              await pushConversation({ id: cid, title: item.title || "", messages });
            }
          }
          if (opts.paceMs > 0 && i < allItems.length - 1) await SLEEP(opts.paceMs);
        }

        if (!stopRequested) {
          try {
            const gzResp = await fetchWithRetry("/backend-api/gizmos/snorlax/sidebar", { credentials: "include", headers }, 1);
            if (gzResp.ok) {
              const gzData = await gzResp.json();
              const gzItems = Array.isArray(gzData && gzData.items) ? gzData.items : [];
              for (const entry of gzItems) {
                if (stopRequested) break;
                const gid = (entry && entry.gizmo && entry.gizmo.gizmo && entry.gizmo.gizmo.id) || (entry && entry.gizmo && entry.gizmo.id) || (entry && entry.id) || "";
                if (!gid) continue;
                try {
                  const gcResp = await fetchWithRetry("/backend-api/gizmos/" + encodeURIComponent(String(gid)) + "/conversations", { credentials: "include", headers }, 1);
                  if (!gcResp.ok) continue;
                  const gcData = await gcResp.json();
                  const gcList = Array.isArray(gcData && gcData.items) ? gcData.items : [];
                  for (const item of gcList) {
                    if (stopRequested) break;
                    const cid = item && item.id ? String(item.id) : "";
                    if (!cid || seenIds.has(cid)) continue;
                    seenIds.add(cid);
                    if (syncedIds.has(cid)) {
                      skippedExisting += 1;
                      continue;
                    }
                    const dResp = await fetchWithRetry("/backend-api/conversation/" + encodeURIComponent(cid), { credentials: "include", headers }, 1);
                    if (dResp.ok) {
                      const d = await dResp.json();
                      const msgs = linearizeChatGPTMapping(d.mapping, d.current_node);
                      if (msgs.length >= 2) {
                        totalFound += 1;
                        await pushConversation({ id: cid, title: item.title || "ChatGPT Project", messages: msgs });
                      }
                    }
                  }
                } catch (_) {}
              }
            }
          } catch (_) {}
        }

        if (!stopRequested) {
          try {
            const whResp = await fetchWithRetry("/backend-api/wham/tasks/list", { credentials: "include", headers }, 1);
            if (whResp.ok) {
              const whData = await whResp.json();
              const tasks = Array.isArray(whData) ? whData : (Array.isArray(whData && (whData.items || whData.tasks)) ? (whData.items || whData.tasks) : []);
              for (const task of tasks) {
                if (stopRequested) break;
                const tid = task && task.id ? String(task.id) : "";
                if (!tid || seenIds.has("codex:" + tid) || syncedIds.has("codex:" + tid)) {
                  if (syncedIds.has("codex:" + tid)) skippedExisting += 1;
                  continue;
                }
                seenIds.add("codex:" + tid);
                const rawTurns = task.messages || task.turns || [];
                const msgs = parseClaudeMessagesArray(rawTurns);
                if (msgs.length >= 2) {
                  totalFound += 1;
                  await pushConversation({ id: "codex:" + tid, title: task.title || "Codex Cloud", messages: msgs });
                }
              }
            }
          } catch (_) {}
        }
      }
    } catch (_) {}

    if (totalFound === 0 && skippedExisting === 0 && !stopRequested) {
      toast.setStatus("Falling back to live ChatGPT DOM…");
      const domConvs = extractGenericDom();
      for (const c of domConvs) {
        totalFound += 1;
        await pushConversation(c);
      }
    }
    return { totalFound, skippedExisting };
  }

  function extractGeminiActiveDom() {
    const nodes = document.querySelectorAll("user-query, model-response");
    const messages = [];
    for (const node of nodes) {
      const tag = node.tagName.toLowerCase();
      if (tag === "user-query") {
        const inner = node.querySelector(".query-text") || node;
        const content = CLEAN(inner.innerText || inner.textContent || "");
        if (content) messages.push({ role: "user", content });
      } else if (tag === "model-response") {
        const inner = node.querySelector(".model-response-text") || node;
        const content = CLEAN(inner.innerText || inner.textContent || "");
        if (content) messages.push({ role: "assistant", content });
      }
    }
    const clean = dedupeConsecutive(messages);
    if (clean.length >= 2) return [{ id: location.pathname || "gemini-active", messages: clean }];
    return extractGenericDom();
  }

  async function extractGemini(toast, pushConversation) {
    const seenKeys = new Set();
    let totalFound = 0;
    const emit = async (convs) => {
      for (const c of convs) {
        const key = c.messages.map((m) => m.role + ":" + m.content.slice(0, 40)).join("|");
        if (c.messages.length >= 2 && !seenKeys.has(key)) {
          seenKeys.add(key);
          totalFound += 1;
          await pushConversation(c);
        }
      }
    };

    toast.setStatus("Reading active Gemini conversation…");
    await emit(extractGeminiActiveDom());

    if (opts.scanSidebar && !stopRequested) {
      const allLinks = Array.from(document.querySelectorAll('a[href*="/app/"], [data-test-id="conversation"]')).filter((el) => {
        const href = String(el.getAttribute("href") || "");
        const txt = String(el.textContent || "").trim().toLowerCase();
        return !txt.includes("new chat") && (!href || /\/app\/[a-z0-9]{6,}/i.test(href));
      });
      const links = MAX_CONVS > 0 ? allLinks.slice(0, MAX_CONVS) : allLinks;
      for (let i = 0; i < links.length && !stopRequested; i += 1) {
        const prevSig = (document.querySelector("user-query, model-response")?.textContent || "").slice(0, 60);
        try {
          links[i].click();
        } catch (_) {
          continue;
        }
        toast.setProgress(i + 1, links.length);
        toast.setStatus("Scanning Gemini chat " + (i + 1) + "/" + links.length + "…");
        for (let w = 0; w < 8 && !stopRequested; w += 1) {
          await SLEEP(220);
          const nextSig = (document.querySelector("user-query, model-response")?.textContent || "").slice(0, 60);
          if (nextSig && nextSig !== prevSig) break;
        }
        await emit(extractGeminiActiveDom());
      }
    }
    return { totalFound, skippedExisting: 0 };
  }

  function extractDeepSeekDom() {
    const nodes = document.querySelectorAll(".ds-markdown, [class*='fbb737a4']");
    const messages = [];
    for (const n of nodes) {
      if (inChrome(n)) continue;
      const isAsst = n.classList.contains("ds-markdown");
      const content = CLEAN(n.innerText || n.textContent || "");
      if (content) messages.push({ role: isAsst ? "assistant" : "user", content });
    }
    const clean = dedupeConsecutive(messages);
    return clean.length >= 2 ? [{ id: "deepseek-dom", messages: clean }] : extractGenericDom();
  }

  function extractPerplexityDom() {
    const messages = [];
    const blocks = document.querySelectorAll("h1, [id^='markdown-content-'], [data-testid='user-query']");
    for (const n of blocks) {
      if (inChrome(n)) continue;
      const isAsst = String(n.id || "").startsWith("markdown-content-");
      const content = CLEAN(n.innerText || n.textContent || "");
      if (content) messages.push({ role: isAsst ? "assistant" : "user", content });
    }
    const clean = dedupeConsecutive(messages);
    return clean.length >= 2 ? [{ id: "perplexity-dom", messages: clean }] : extractGenericDom();
  }

  function extractGrokDom() {
    const nodes = document.querySelectorAll(".message-bubble, .response-content-markdown");
    const messages = [];
    for (const n of nodes) {
      if (inChrome(n)) continue;
      const isAsst = n.classList.contains("response-content-markdown");
      const content = CLEAN(n.innerText || n.textContent || "");
      if (content) messages.push({ role: isAsst ? "assistant" : "user", content });
    }
    const clean = dedupeConsecutive(messages);
    return clean.length >= 2 ? [{ id: "grok-dom", messages: clean }] : extractGenericDom();
  }

  async function copyClipboard(text) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_) {}
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.cssText = "position:fixed;left:-9999px;top:-9999px;opacity:0;";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      return Boolean(ok);
    } catch (_) {
      return false;
    }
  }

  function triggerDownload(filename, content) {
    try {
      const blob = new Blob([content], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 4000);
      return true;
    } catch (_) {
      return false;
    }
  }

  const toast = makeToast();
  toast.setActions([
    {
      label: "Stop & Save",
      onClick: () => {
        stopRequested = true;
        toast.setStatus("Stopping and saving collected chats…");
      },
    },
  ]);

  const host = String(location.hostname || "").toLowerCase();
  let source = "generic_web";
  if (host.includes("claude.ai")) source = "claude_web";
  else if (host.includes("chatgpt.com") || host.includes("chat.openai.com")) source = "chatgpt_web";
  else if (host.includes("gemini.google.com")) source = "gemini_web";
  else if (host.includes("deepseek.com")) source = "deepseek_web";
  else if (host.includes("perplexity.ai")) source = "perplexity_web";
  else if (host.includes("grok.com")) source = "grok_web";

  const syncedIds = await fetchSyncedIds(source);
  const allCollected = [];
  const pendingBatch = [];
  const fallbackBuffer = [];
  let directDisabled = Boolean(opts.forceCspFallback);
  let failReason = directDisabled ? "csp_or_lna" : "";
  let batchesFlushed = 0;
  let totalAddedPairs = 0;
  let totalScannedChats = 0;
  let lastResult = null;

  async function flushBatch() {
    if (!pendingBatch.length) return;
    const chunk = pendingBatch.splice(0, pendingBatch.length);
    if (directDisabled) {
      fallbackBuffer.push(...chunk);
      return;
    }
    const batchPayload = {
      schema: "prompt4me-web-sync-v1",
      source,
      host,
      extracted_at: new Date().toISOString(),
      conversations: chunk,
    };
    try {
      const ingestUrl = DAEMON_BASE + "/api/v1/harvest/web-ingest";
      const ac = typeof AbortController !== "undefined" ? new AbortController() : null;
      const timer = ac ? setTimeout(() => ac.abort(), 6000) : null;
      const resp = await fetch(ingestUrl, {
        method: "POST",
        headers: syncHeaders(true),
        body: JSON.stringify(batchPayload),
        signal: ac ? ac.signal : undefined,
      });
      if (timer) clearTimeout(timer);
      if (resp.ok) {
        const result = await resp.json();
        lastResult = result;
        batchesFlushed += 1;
        totalAddedPairs += Number(result.new_pairs_added ?? result.secondary_pairs_extracted ?? 0);
        totalScannedChats += Number(result.conversations_scanned ?? chunk.length);
        return;
      }
      failReason = "http_" + resp.status;
      directDisabled = true;
      fallbackBuffer.push(...chunk);
    } catch (_) {
      failReason = "csp_or_offline";
      directDisabled = true;
      fallbackBuffer.push(...chunk);
    }
  }

  async function pushConversation(conv) {
    if (!conv || !Array.isArray(conv.messages) || conv.messages.length < 2) return;
    allCollected.push(conv);
    pendingBatch.push(conv);
    if (pendingBatch.length >= BATCH_SIZE) {
      await flushBatch();
    }
  }

  let stats = { totalFound: 0, skippedExisting: 0 };
  if (source === "claude_web") {
    stats = await extractClaude(toast, syncedIds, pushConversation);
  } else if (source === "chatgpt_web") {
    stats = await extractChatGPT(toast, syncedIds, pushConversation);
  } else if (source === "gemini_web") {
    stats = await extractGemini(toast, pushConversation);
  } else if (source === "deepseek_web") {
    for (const c of extractDeepSeekDom()) {
      stats.totalFound += 1;
      await pushConversation(c);
    }
  } else if (source === "perplexity_web") {
    for (const c of extractPerplexityDom()) {
      stats.totalFound += 1;
      await pushConversation(c);
    }
  } else if (source === "grok_web") {
    for (const c of extractGrokDom()) {
      stats.totalFound += 1;
      await pushConversation(c);
    }
  } else {
    toast.setStatus("Scanning page DOM for chat turns…");
    for (const c of extractGenericDom()) {
      stats.totalFound += 1;
      await pushConversation(c);
    }
  }

  await flushBatch();

  if (!allCollected.length && stats.skippedExisting > 0) {
    toast.setStatus("All " + stats.skippedExisting + " chat(s) are already synced in prompt4me.");
    toast.setActions([]);
    toast.setProgress(1, 1);
    window.__PROMPT4ME_LAST_SYNC__ = {
      ok: true,
      mode: "up_to_date",
      source,
      skippedExisting: stats.skippedExisting,
      batchesFlushed: 0,
      stopped: stopRequested,
    };
    toast.autoClose(5000);
    return;
  }

  if (!allCollected.length) {
    toast.setStatus("No chat turns found on this page yet. Open a conversation and run again.", true);
    toast.setActions([]);
    window.__PROMPT4ME_LAST_SYNC__ = { ok: false, error: "no_conversations", source };
    return;
  }

  const payload = {
    schema: "prompt4me-web-sync-v1",
    source,
    host,
    extracted_at: new Date().toISOString(),
    conversations: fallbackBuffer.length ? fallbackBuffer : allCollected,
  };

  if (!directDisabled && batchesFlushed > 0 && !fallbackBuffer.length) {
    const suffix = stats.skippedExisting ? " · " + stats.skippedExisting + " already synced" : "";
    const stoppedNote = stopRequested ? " (stopped & saved)" : "";
    toast.setProgress(1, 1);
    toast.setActions([]);
    toast.setStatus("Synced +" + totalAddedPairs + " follow-ups (" + totalScannedChats + " chats)" + suffix + stoppedNote + ".");
    window.__PROMPT4ME_LAST_SYNC__ = {
      ok: true,
      mode: "direct_post",
      result: Object.assign({}, lastResult || {}, {
        new_pairs_added: totalAddedPairs,
        conversations_scanned: totalScannedChats,
      }),
      payload,
      batchesFlushed,
      skippedExisting: stats.skippedExisting,
      stopped: stopRequested,
    };
    toast.autoClose(6500);
    return;
  }

  const jsonBody = JSON.stringify(payload);
  const clipText = "PROMPT4ME_WEB_SYNC_V1:" + jsonBody;
  const clipboardCopied = await copyClipboard(clipText);
  let downloaded = false;
  const fname = "prompt4me-web-sync-" + source + "-" + new Date().toISOString().replace(/[:.]/g, "-") + ".json";
  if (opts.autoDownloadOnCsp !== false) {
    downloaded = triggerDownload(fname, jsonBody);
  }
  const msg = (failReason || "").startsWith("http_")
    ? "Local daemon rejected sync (" + failReason + "). Re-copy snippet from Studio or import JSON below."
    : "Direct localhost sync blocked by site CSP/LNA — " + (clipboardCopied ? "copied sync payload" : "click Copy below") + (downloaded ? " & downloaded JSON." : ".");
  toast.setStatus(msg, (failReason || "").startsWith("http_"));
  toast.setActions([
    {
      label: clipboardCopied ? "Copied Payload" : "Copy Sync Payload",
      primary: true,
      onClick: async () => {
        const ok = await copyClipboard(clipText);
        toast.setStatus(ok ? "Copied! Paste into Studio → All-Time Sync or copy with the pill running." : "Clipboard blocked — use Download JSON.");
      },
    },
    {
      label: "Download JSON",
      onClick: () => triggerDownload(fname, jsonBody),
    },
  ]);
  window.__PROMPT4ME_LAST_SYNC__ = {
    ok: true,
    mode: "csp_fallback",
    failReason: failReason || "csp_or_offline",
    clipboardCopied,
    downloaded,
    clipText,
    payload,
    skippedExisting: stats.skippedExisting,
    stopped: stopRequested,
  };
})();
