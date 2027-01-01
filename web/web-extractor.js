(async function prompt4meWebExtractor() {
  "use strict";

  const opts = Object.assign(
    {
      daemonUrl: "http://127.0.0.1:47821",
      maxConversations: 30,
      scanSidebar: false,
      autoDownloadOnCsp: true,
      paceMs: 180,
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
        width: 340px; max-width: calc(100vw - 36px);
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
    title.innerHTML = '<span class="dot"></span><span>prompt4me Sync</span>';
    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "close";
    closeBtn.textContent = "×";
    closeBtn.onclick = () => host.remove();
    hdr.append(title, closeBtn);

    const status = document.createElement("div");
    status.className = "status";
    status.textContent = "Scanning chat history…";
    const actions = document.createElement("div");
    actions.className = "actions";
    actions.style.display = "none";

    card.append(hdr, status, actions);
    shadow.append(style, card);
    document.body.appendChild(host);

    return {
      el: host,
      setStatus(msg, isError) {
        status.textContent = msg;
        status.className = isError ? "status err" : "status";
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

  async function extractClaude(toast) {
    const conversations = [];
    try {
      toast.setStatus("Reading Claude organizations…");
      const orgResp = await fetch("/api/organizations", { credentials: "include" });
      if (orgResp.ok) {
        const orgs = await orgResp.json();
        const orgList = Array.isArray(orgs) ? orgs : [];
        const chatOrg = orgList.find((o) => o && o.uuid && Array.isArray(o.capabilities) && o.capabilities.includes("chat")) || orgList[0];
        if (chatOrg && chatOrg.uuid) {
          const orgId = chatOrg.uuid;
          const listResp = await fetch(
            "/api/organizations/" + encodeURIComponent(orgId) + "/chat_conversations?limit=" + encodeURIComponent(String(opts.maxConversations)),
            { credentials: "include" }
          );
          if (listResp.ok) {
            const list = await listResp.json();
            const items = Array.isArray(list) ? list.slice(0, opts.maxConversations) : [];
            for (let i = 0; i < items.length; i += 1) {
              const item = items[i];
              if (!item || !item.uuid) continue;
              toast.setStatus("Fetching Claude chat " + (i + 1) + "/" + items.length + "…");
              const detailResp = await fetch(
                "/api/organizations/" + encodeURIComponent(orgId) + "/chat_conversations/" + encodeURIComponent(item.uuid),
                { credentials: "include" }
              );
              if (detailResp.ok) {
                const detail = await detailResp.json();
                const chatMsgs = Array.isArray(detail.chat_messages) ? detail.chat_messages : [];
                const messages = [];
                for (const m of chatMsgs) {
                  if (!m) continue;
                  const sender = String(m.sender || m.role || "").toLowerCase();
                  const role = sender === "human" || sender === "user" ? "user" : sender === "assistant" ? "assistant" : "";
                  if (!role) continue;
                  let text = "";
                  if (Array.isArray(m.content)) {
                    text = m.content.filter((b) => b && b.type === "text" && typeof b.text === "string").map((b) => b.text).join(" ");
                  }
                  if (!text && typeof m.text === "string") text = m.text;
                  const cleaned = CLEAN(text);
                  if (cleaned) messages.push({ role, content: cleaned });
                }
                const cleanMsgs = dedupeConsecutive(messages);
                if (cleanMsgs.length >= 2) {
                  conversations.push({ id: item.uuid, title: item.name || "", messages: cleanMsgs });
                }
              }
              if (opts.paceMs > 0 && i < items.length - 1) await SLEEP(opts.paceMs);
            }
          }
        }
      }
    } catch (_) {}
    if (conversations.length > 0) return conversations;
    toast.setStatus("Falling back to live Claude DOM…");
    return extractClaudeDom();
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

  async function extractChatGPT(toast) {
    const conversations = [];
    try {
      toast.setStatus("Reading ChatGPT session…");
      const sessResp = await fetch("/api/auth/session", { credentials: "include" });
      if (sessResp.ok) {
        const sess = await sessResp.json();
        const token = sess && sess.accessToken ? String(sess.accessToken) : "";
        const headers = token ? { Authorization: "Bearer " + token } : {};
        const listResp = await fetch(
          "/backend-api/conversations?offset=0&limit=" + encodeURIComponent(String(opts.maxConversations)),
          { credentials: "include", headers }
        );
        if (listResp.ok) {
          const data = await listResp.json();
          const items = Array.isArray(data.items) ? data.items.slice(0, opts.maxConversations) : [];
          for (let i = 0; i < items.length; i += 1) {
            const item = items[i];
            if (!item || !item.id) continue;
            toast.setStatus("Fetching ChatGPT chat " + (i + 1) + "/" + items.length + "…");
            const detailResp = await fetch(
              "/backend-api/conversation/" + encodeURIComponent(item.id),
              { credentials: "include", headers }
            );
            if (detailResp.ok) {
              const detail = await detailResp.json();
              const messages = linearizeChatGPTMapping(detail.mapping, detail.current_node);
              if (messages.length >= 2) {
                conversations.push({ id: item.id, title: item.title || "", messages });
              }
            }
            if (opts.paceMs > 0 && i < items.length - 1) await SLEEP(opts.paceMs);
          }
        }
      }
    } catch (_) {}
    if (conversations.length > 0) return conversations;
    toast.setStatus("Falling back to live ChatGPT DOM…");
    return extractGenericDom();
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

  async function extractGemini(toast) {
    const seenKeys = new Set();
    const conversations = [];
    const pushConvs = (convs) => {
      for (const c of convs) {
        const key = c.messages.map((m) => m.role + ":" + m.content.slice(0, 40)).join("|");
        if (c.messages.length >= 2 && !seenKeys.has(key)) {
          seenKeys.add(key);
          conversations.push(c);
        }
      }
    };

    toast.setStatus("Reading active Gemini conversation…");
    pushConvs(extractGeminiActiveDom());

    if (opts.scanSidebar) {
      const links = Array.from(document.querySelectorAll('a[href*="/app/"], [data-test-id="conversation"]'))
        .filter((el) => {
          const href = String(el.getAttribute("href") || "");
          const txt = String(el.textContent || "").trim().toLowerCase();
          return !txt.includes("new chat") && (!href || /\/app\/[a-z0-9]{6,}/i.test(href));
        })
        .slice(0, opts.maxConversations);
      for (let i = 0; i < links.length; i += 1) {
        const prevSig = (document.querySelector("user-query, model-response")?.textContent || "").slice(0, 60);
        try {
          links[i].click();
        } catch (_) {
          continue;
        }
        toast.setStatus("Scanning Gemini chat " + (i + 1) + "/" + links.length + "…");
        for (let w = 0; w < 8; w += 1) {
          await SLEEP(220);
          const nextSig = (document.querySelector("user-query, model-response")?.textContent || "").slice(0, 60);
          if (nextSig && nextSig !== prevSig) break;
        }
        pushConvs(extractGeminiActiveDom());
      }
    }
    return conversations;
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
  const host = String(location.hostname || "").toLowerCase();
  let source = "generic_web";
  let conversations = [];

  if (host.includes("claude.ai")) {
    source = "claude_web";
    conversations = await extractClaude(toast);
  } else if (host.includes("chatgpt.com") || host.includes("chat.openai.com")) {
    source = "chatgpt_web";
    conversations = await extractChatGPT(toast);
  } else if (host.includes("gemini.google.com")) {
    source = "gemini_web";
    conversations = await extractGemini(toast);
  } else if (host.includes("deepseek.com")) {
    source = "deepseek_web";
    conversations = extractDeepSeekDom();
  } else if (host.includes("perplexity.ai")) {
    source = "perplexity_web";
    conversations = extractPerplexityDom();
  } else if (host.includes("grok.com")) {
    source = "grok_web";
    conversations = extractGrokDom();
  } else {
    source = "generic_web";
    toast.setStatus("Scanning page DOM for chat turns…");
    conversations = extractGenericDom();
  }

  if (!conversations.length) {
    toast.setStatus("No chat turns found on this page yet. Open a conversation and run again.", true);
    window.__PROMPT4ME_LAST_SYNC__ = { ok: false, error: "no_conversations", source };
    return;
  }

  const payload = {
    schema: "prompt4me-web-sync-v1",
    source,
    host,
    extracted_at: new Date().toISOString(),
    conversations,
  };

  let failReason = "csp_or_lna";
  if (!opts.forceCspFallback) {
    try {
      toast.setStatus("Sending " + conversations.length + " chat(s) to local prompt4me…");
      const ingestUrl = String(opts.daemonUrl).replace(/\/+$/, "") + "/api/v1/harvest/web-ingest";
      const headers = { "Content-Type": "application/json" };
      if (opts.syncToken) headers["X-Prompt4Me-Sync-Token"] = String(opts.syncToken);
      const ac = typeof AbortController !== "undefined" ? new AbortController() : null;
      const timer = ac ? setTimeout(() => ac.abort(), 4000) : null;
      const resp = await fetch(ingestUrl, {
        method: "POST",
        headers,
        body: JSON.stringify(payload),
        signal: ac ? ac.signal : undefined,
      });
      if (timer) clearTimeout(timer);
      if (resp.ok) {
        const result = await resp.json();
        const added = result.new_pairs_added ?? result.secondary_pairs_extracted ?? 0;
        const scanned = result.conversations_scanned ?? conversations.length;
        toast.setStatus("Synced +" + added + " follow-ups (" + scanned + " chats) into prompt4me.");
        window.__PROMPT4ME_LAST_SYNC__ = { ok: true, mode: "direct_post", result, payload };
        toast.autoClose(6000);
        return;
      }
      failReason = "http_" + resp.status;
    } catch (_) {
      failReason = "csp_or_offline";
    }
  }

  const jsonBody = JSON.stringify(payload);
  const clipText = "PROMPT4ME_WEB_SYNC_V1:" + jsonBody;
  const clipboardCopied = await copyClipboard(clipText);
  let downloaded = false;
  const fname = "prompt4me-web-sync-" + source + "-" + new Date().toISOString().replace(/[:.]/g, "-") + ".json";
  if (opts.autoDownloadOnCsp !== false) {
    downloaded = triggerDownload(fname, jsonBody);
  }
  const msg = failReason.startsWith("http_")
    ? "Local daemon rejected sync (" + failReason + "). Re-copy snippet from Studio or import JSON below."
    : "Direct localhost sync blocked by site CSP/LNA — " + (clipboardCopied ? "copied sync payload" : "click Copy below") + (downloaded ? " & downloaded JSON." : ".");
  toast.setStatus(msg, failReason.startsWith("http_"));
  toast.setActions([
    {
      label: clipboardCopied ? "Copied Payload" : "Copy Sync Payload",
      primary: true,
      onClick: async () => {
        const ok = await copyClipboard(clipText);
        toast.setStatus(ok ? "Copied! Paste into Studio → Web Chat Sync or copy with the pill running." : "Clipboard blocked — use Download JSON.");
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
    failReason,
    clipboardCopied,
    downloaded,
    clipText,
    payload,
  };
})();
