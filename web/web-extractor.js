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
    },
    window.__PROMPT4ME_SYNC_OPTS || {}
  );

  const SLEEP = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const CLEAN = (s, maxLen = 480) => {
    const out = String(s || "").replace(/\s+/g, " ").trim();
    return out.length > maxLen ? out.slice(0, maxLen - 1).trimEnd() + "…" : out;
  };

  function makeToast() {
    const old = document.getElementById("prompt4me-sync-toast");
    if (old) old.remove();
    const el = document.createElement("div");
    el.id = "prompt4me-sync-toast";
    el.style.cssText = [
      "position:fixed",
      "right:18px",
      "bottom:18px",
      "z-index:2147483647",
      "max-width:360px",
      "background:#ffffff",
      "color:#18181b",
      "border:1px solid #d4d4d0",
      "border-radius:12px",
      "padding:12px 14px",
      "font-family:Inter,system-ui,-apple-system,sans-serif",
      "font-size:12.5px",
      "line-height:1.45",
      "box-shadow:0 12px 32px rgba(24,24,27,0.14)",
      "display:flex",
      "flex-direction:column",
      "gap:6px",
    ].join(";");

    const header = document.createElement("div");
    header.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:10px;";
    const title = document.createElement("strong");
    title.textContent = "prompt4me Web Sync";
    title.style.cssText = "font-size:12px;font-weight:600;letter-spacing:-0.01em;";
    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.textContent = "×";
    closeBtn.style.cssText = "border:none;background:transparent;color:#71717a;font-size:16px;line-height:1;cursor:pointer;padding:0 2px;";
    closeBtn.onclick = () => el.remove();
    header.append(title, closeBtn);

    const status = document.createElement("div");
    status.style.cssText = "color:#52525b;";
    status.textContent = "Scanning chat history…";
    el.append(header, status);
    document.body.appendChild(el);
    return {
      el,
      setStatus(msg, isError) {
        status.textContent = msg;
        status.style.color = isError ? "#b91c1c" : "#3f3f46";
      },
      autoClose(delayMs) {
        setTimeout(() => {
          if (el.isConnected) el.remove();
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

  function extractGenericDom() {
    const nodes = document.querySelectorAll("[data-message-author-role], [data-role]");
    const messages = [];
    for (const node of nodes) {
      const roleAttr = String(node.getAttribute("data-message-author-role") || node.getAttribute("data-role") || "").toLowerCase();
      const role = roleAttr === "user" || roleAttr === "human" ? "user" : roleAttr === "assistant" || roleAttr === "model" ? "assistant" : "";
      if (!role) continue;
      const content = CLEAN(node.innerText || node.textContent || "");
      if (content) messages.push({ role, content });
    }
    if (messages.length >= 2) {
      return [{ id: "dom-active", messages: dedupeConsecutive(messages) }];
    }
    const altNodes = document.querySelectorAll('[data-testid*="user"], [data-testid*="assistant"]');
    const altMsgs = [];
    for (const node of altNodes) {
      const tid = String(node.getAttribute("data-testid") || "").toLowerCase();
      const role = tid.includes("user") ? "user" : tid.includes("assistant") ? "assistant" : "";
      if (!role) continue;
      const content = CLEAN(node.innerText || node.textContent || "");
      if (content) altMsgs.push({ role, content });
    }
    const clean = dedupeConsecutive(altMsgs);
    return clean.length >= 2 ? [{ id: "dom-testid", messages: clean }] : [];
  }

  function extractClaudeDom() {
    const nodes = document.querySelectorAll('[data-testid="user-message"], .font-claude-message, [data-message-author-role]');
    const messages = [];
    for (const node of nodes) {
      let role = "";
      const roleAttr = String(node.getAttribute("data-message-author-role") || "").toLowerCase();
      if (node.matches('[data-testid="user-message"]') || roleAttr === "user" || roleAttr === "human") {
        role = "user";
      } else if (node.matches(".font-claude-message") || roleAttr === "assistant") {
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
        if (orgList.length && orgList[0].uuid) {
          const orgId = orgList[0].uuid;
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
                  let text = typeof m.text === "string" ? m.text : "";
                  if (!text && Array.isArray(m.content)) {
                    text = m.content.filter((b) => b && b.type === "text" && typeof b.text === "string").map((b) => b.text).join(" ");
                  }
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
      const role = msg.author && msg.author.role;
      if (role !== "user" && role !== "assistant") continue;
      let raw = "";
      if (typeof msg.content === "string") {
        raw = msg.content;
      } else if (msg.content && Array.isArray(msg.content.parts)) {
        raw = msg.content.parts.filter((p) => typeof p === "string").join(" ");
      } else if (msg.content && typeof msg.content.text === "string") {
        raw = msg.content.text;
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
      const links = Array.from(document.querySelectorAll('a[href*="/app/"], [data-test-id="conversation"]')).slice(0, opts.maxConversations);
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

  if (!opts.forceCspFallback) {
    try {
      toast.setStatus("Sending " + conversations.length + " chat(s) to local prompt4me…");
      const ingestUrl = String(opts.daemonUrl).replace(/\/+$/, "") + "/api/v1/harvest/web-ingest";
      const resp = await fetch(ingestUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (resp.ok) {
        const result = await resp.json();
        const added = result.new_pairs_added ?? result.secondary_pairs_extracted ?? 0;
        const scanned = result.conversations_scanned ?? conversations.length;
        toast.setStatus("Synced +" + added + " follow-ups (" + scanned + " chats) into prompt4me.");
        window.__PROMPT4ME_LAST_SYNC__ = { ok: true, mode: "direct_post", result, payload };
        toast.autoClose(8000);
        return;
      }
    } catch (_) {}
  }

  const jsonBody = JSON.stringify(payload);
  const clipText = "PROMPT4ME_WEB_SYNC_V1:" + jsonBody;
  const clipboardCopied = await copyClipboard(clipText);
  let downloaded = false;
  if (opts.autoDownloadOnCsp !== false) {
    const stamp = new Date().toISOString().replace(/[:.]/g, "-");
    downloaded = triggerDownload("prompt4me-web-sync-" + source + "-" + stamp + ".json", jsonBody);
  }
  toast.setStatus(
    "Direct localhost sync blocked by site CSP or browser Local Network Access — " +
      (clipboardCopied ? "copied sync payload for the desktop pill" : "ready") +
      (downloaded ? " & downloaded JSON to ~/Downloads." : ".")
  );
  window.__PROMPT4ME_LAST_SYNC__ = {
    ok: true,
    mode: "csp_fallback",
    clipboardCopied,
    downloaded,
    clipText,
    payload,
  };
  toast.autoClose(8000);
})();
