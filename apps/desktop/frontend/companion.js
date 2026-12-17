(async function () {
  const invoke = window.__TAURI__?.core?.invoke;
  let apiBase = "http://127.0.0.1:18420";

  const speechBubbleEl = document.getElementById("speech-bubble");
  const bubbleTextEl = document.getElementById("bubble-text");
  const openChatInlineBtn = document.getElementById("btn-open-chat-inline");
  const mascotWrapEl = document.getElementById("mascot-wrap");
  const mascotEl = document.getElementById("pacteus-mascot");
  const responseFormEl = document.getElementById("response-form");
  const responseInputEl = document.getElementById("response-input");
  const sendBtnEl = document.getElementById("btn-send");

  const COMPANION_DRAFT_STORAGE_KEY = "pacteus_companion_draft_v1";
  const LEGACY_COMPANION_DRAFT_STORAGE_KEY = "personal_os_companion_draft_v1";

  let companionState = null;
  let sending = false;
  let liveThinking = false;
  let lastLoadedDateStr = new Date().toDateString();
  let eventSource = null;
  let lastOpenFullAppAt = 0;
  let lastTrayState = "";
  let inFlightRefresh = null;
  let lastRefreshAt = 0;

  // Render idle mascot sprite immediately before async backend checks
  if (window.PacteusMascotController && mascotEl) {
    window.PacteusMascotController.renderPacteusMascot(mascotEl, "idle");
  }

  if (invoke) {
    try {
      const cfg = await invoke("get_config");
      if (cfg?.api_base) apiBase = cfg.api_base;
    } catch {
      // keep default port 18420
    }
  }

  function loadDraft() {
    try {
      const cur = window.localStorage.getItem(COMPANION_DRAFT_STORAGE_KEY);
      if (cur !== null) return cur;
      return window.localStorage.getItem(LEGACY_COMPANION_DRAFT_STORAGE_KEY) || "";
    } catch {
      return "";
    }
  }

  function saveDraft(value) {
    try {
      if (!value) {
        window.localStorage.removeItem(COMPANION_DRAFT_STORAGE_KEY);
        window.localStorage.removeItem(LEGACY_COMPANION_DRAFT_STORAGE_KEY);
      } else {
        window.localStorage.setItem(COMPANION_DRAFT_STORAGE_KEY, value);
      }
    } catch {
      // ignore storage errors
    }
  }

  function resizeComposer() {
    if (!responseInputEl.value) {
      responseInputEl.style.height = "34px";
      responseInputEl.style.overflowY = "hidden";
      return;
    }
    responseInputEl.style.height = "34px";
    // Up to 6 lines (~18px * 6 + 14px vertical padding = 122px)
    const maxPx = 122;
    const nextH = Math.max(34, Math.min(responseInputEl.scrollHeight, maxPx));
    responseInputEl.style.height = `${nextH}px`;
    responseInputEl.style.overflowY = responseInputEl.scrollHeight > maxPx ? "auto" : "hidden";
  }

  function appendFormattedText(container, text) {
    container.innerHTML = "";
    const tagRepl = (_m, kind, label) =>
      `\`${kind.charAt(0).toUpperCase()}${kind.slice(1).toLowerCase()} > ${label.trim().replace(/\s+/g, " ")}\``;
    const normalized = String(text || "")
      .replace(
        /`?\[\s*(Core|Rule|Memory|Task|Reminder|Goal|Person|Organization|Opportunity|Decision)\s*:\s*([^\]\n]+?)\s*\]`?/gi,
        tagRepl
      )
      .replace(
        /``\s*`\s*(Core|Rule|Memory|Task|Reminder|Goal|Person|Organization|Opportunity|Decision)\s*>\s*([^`\n]+?)\s*`\s*``/gi,
        tagRepl
      )
      .replace(
        /`+\s*(Core|Rule|Memory|Task|Reminder|Goal|Person|Organization|Opportunity|Decision)\s*>\s*([^`\n]+?)\s*`+/gi,
        tagRepl
      );
    const parts = normalized.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g);
    for (const part of parts) {
      if (part.startsWith("`") && part.endsWith("`") && part.length >= 2) {
        const codeEl = document.createElement("code");
        codeEl.textContent = part.slice(1, -1);
        container.appendChild(codeEl);
      } else if (part.startsWith("**") && part.endsWith("**") && part.length >= 4) {
        const strongEl = document.createElement("strong");
        strongEl.textContent = part.slice(2, -2);
        container.appendChild(strongEl);
      } else if (part) {
        container.appendChild(document.createTextNode(part));
      }
    }
  }

  function openFullApp() {
    const now = Date.now();
    if (now - lastOpenFullAppAt < 350) return;
    lastOpenFullAppAt = now;
    if (invoke) {
      invoke("open_full_app").catch(() => {});
    }
  }

  function startWindowDrag() {
    const winApi = window.__TAURI__?.window?.getCurrentWindow?.();
    if (winApi?.startDragging) {
      winApi.startDragging().catch(() => {});
      return;
    }
    if (invoke) {
      invoke("plugin:window|start_dragging").catch(() => {});
    }
  }

  openChatInlineBtn?.addEventListener("click", openFullApp);
  mascotWrapEl?.addEventListener("dblclick", (e) => {
    e.preventDefault();
    openFullApp();
  });
  mascotWrapEl?.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    if (e.detail >= 2) {
      e.preventDefault();
      openFullApp();
      return;
    }
    const startX = e.clientX;
    const startY = e.clientY;
    const cleanup = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    const onMove = (mv) => {
      if (Math.hypot(mv.clientX - startX, mv.clientY - startY) > 4) {
        cleanup();
        startWindowDrag();
      }
    };
    const onUp = () => {
      cleanup();
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  });

  async function api(path, init) {
    const controller = new AbortController();
    const isChatSend = path === "/api/v1/chat/messages";
    const timer = setTimeout(() => controller.abort(), isChatSend ? 120000 : 12000);
    try {
      const res = await fetch(`${apiBase}${path}`, {
        ...init,
        signal: controller.signal,
        headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
        cache: "no-store",
      });
      if (!res.ok) throw new Error(await res.text());
      return res.json();
    } finally {
      clearTimeout(timer);
    }
  }

  async function syncFloatingMaxSize(overrideWidth, overrideHeight) {
    if (!invoke) return;
    try {
      let mw = overrideWidth;
      let mh = overrideHeight;
      if (mw == null || mh == null) {
        const st = await api("/api/v1/settings");
        mw = st?.floating_max_width;
        mh = st?.floating_max_height;
      }
      if (mw != null && mh != null) {
        await invoke("set_companion_max_size", { maxWidth: Number(mw), maxHeight: Number(mh) });
      }
    } catch {
      // ignore if unavailable
    }
  }

  function renderCompanionState(state) {
    if (!state) return;
    companionState = state;

    const activeIv = state.active_intervention;
    const isIv = Boolean(activeIv);
    const isCritical = Boolean(activeIv?.is_critical);

    speechBubbleEl.classList.toggle("intervention", isIv && !isCritical);
    speechBubbleEl.classList.toggle("critical", isCritical);

    const bubbleCopy = liveThinking
      ? "Thinking…"
      : state.display_text || "I'm here whenever you need me.";
    appendFormattedText(bubbleTextEl, bubbleCopy);

    if (openChatInlineBtn) {
      openChatInlineBtn.classList.toggle("hidden", !state.is_summary_in_chat);
    }

    const effectiveMascotState = liveThinking ? "thinking" : state.mascot_state || "idle";
    if (window.PacteusMascotController && mascotEl) {
      window.PacteusMascotController.renderPacteusMascot(mascotEl, effectiveMascotState);
    }
    if (invoke && effectiveMascotState !== lastTrayState) {
      lastTrayState = effectiveMascotState;
      invoke("set_tray_mascot_state", { state: effectiveMascotState }).catch(() => {});
    }

    const needsReply = Boolean(state.requires_response) && !sending && !liveThinking;
    responseFormEl.classList.toggle("awaiting-reply", needsReply);
    responseInputEl.placeholder = needsReply
      ? state.response_prompt || "Reply to Pacteus..."
      : "Message Pacteus (Enter to send, Shift+Enter newline)...";
  }

  async function refreshCompanionState(force = false) {
    const now = Date.now();
    if (!force && now - lastRefreshAt < 1000 && companionState) {
      return true;
    }
    if (inFlightRefresh) {
      return inFlightRefresh;
    }
    inFlightRefresh = (async () => {
      try {
        const state = await api("/api/v1/companion/state");
        lastRefreshAt = Date.now();
        lastLoadedDateStr = new Date().toDateString();
        renderCompanionState(state);
        return true;
      } catch {
        return false;
      } finally {
        inFlightRefresh = null;
      }
    })();
    return inFlightRefresh;
  }

  function connectEvents() {
    if (eventSource) {
      try {
        eventSource.close();
      } catch {
        // ignore
      }
      eventSource = null;
    }
    try {
      eventSource = new EventSource(`${apiBase}/api/v1/events/stream`);
      eventSource.addEventListener("domain_event", (evt) => {
        try {
          const parsed = JSON.parse(evt.data);
          if (parsed.event_type === "chat.progress") {
            const pdata = parsed.data;
            if (!companionState?.conversation_id || !pdata?.conversation_id || pdata.conversation_id === companionState.conversation_id) {
              liveThinking = pdata?.status !== "done";
              if (companionState) renderCompanionState(companionState);
            }
            return;
          }
          if (parsed.event_type === "companion.state_updated") {
            liveThinking = false;
            renderCompanionState(parsed.data);
            return;
          }
          if (parsed.event_type === "intervention.delivered") {
            if (parsed.data?.message && invoke) {
              invoke("notify_native", {
                title: "Pacteus",
                body: String(parsed.data.message),
              }).catch(() => {});
            }
            refreshCompanionState();
          } else if (parsed.event_type === "settings.updated") {
            const mw = parsed.data?.floating_max_width;
            const mh = parsed.data?.floating_max_height;
            if (mw != null && mh != null) {
              syncFloatingMaxSize(mw, mh);
            }
            refreshCompanionState();
          } else if (
            parsed.event_type === "chat.turn_completed" ||
            parsed.event_type === "intervention.updated" ||
            parsed.event_type === "intervention.resolved" ||
            parsed.event_type === "proposal.updated" ||
            parsed.event_type === "proposal.withdrawn"
          ) {
            refreshCompanionState();
          }
        } catch {
          // ignore parse errors
        }
      });
      eventSource.onerror = () => {
        try {
          eventSource?.close();
        } catch {
          // ignore
        }
        eventSource = null;
        setTimeout(connectEvents, 3000);
      };
    } catch {
      setTimeout(connectEvents, 3000);
    }
  }

  responseInputEl.value = loadDraft();
  resizeComposer();

  responseInputEl.addEventListener("input", () => {
    saveDraft(responseInputEl.value);
    resizeComposer();
  });

  responseInputEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      if (responseInputEl.value.trim() && !sending) {
        responseFormEl.requestSubmit();
      }
    }
  });

  responseFormEl.addEventListener("submit", async (e) => {
    e.preventDefault();
    const rawText = responseInputEl.value;
    const text = rawText.trim();
    if (!text || sending) return;

    sending = true;
    liveThinking = true;
    sendBtnEl.disabled = true;
    responseInputEl.value = "";
    saveDraft("");
    resizeComposer();
    if (companionState) {
      renderCompanionState(companionState);
    } else if (window.PacteusMascotController && mascotEl) {
      window.PacteusMascotController.renderPacteusMascot(mascotEl, "thinking");
    }

    try {
      await api("/api/v1/chat/messages", {
        method: "POST",
        body: JSON.stringify({
          conversation_id: null,
          kind: "daily",
          content: text,
        }),
      });
      liveThinking = false;
      await refreshCompanionState(true);
    } catch {
      liveThinking = false;
      if (!responseInputEl.value) {
        responseInputEl.value = rawText;
        saveDraft(rawText);
        resizeComposer();
      }
      appendFormattedText(bubbleTextEl, "Backend unavailable. Try again in a moment.");
      if (window.PacteusMascotController && mascotEl) {
        window.PacteusMascotController.renderPacteusMascot(mascotEl, "concerned");
      }
    } finally {
      sending = false;
      sendBtnEl.disabled = false;
      if (companionState) renderCompanionState(companionState);
      responseInputEl.focus();
    }
  });

  window.addEventListener("focus", () => {
    refreshCompanionState(false);
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      refreshCompanionState(false);
    }
  });

  connectEvents();
  await syncFloatingMaxSize();

  // Retry every 1.5s while initial state has not yet loaded
  if (!(await refreshCompanionState(true))) {
    const bootRetry = setInterval(async () => {
      if (await refreshCompanionState(true)) {
        clearInterval(bootRetry);
      }
    }, 1500);
  }

  let tickCount = 0;
  setInterval(async () => {
    tickCount += 1;
    const todayStr = new Date().toDateString();
    const dayRolled = todayStr !== lastLoadedDateStr;
    if (dayRolled || !companionState) {
      lastLoadedDateStr = todayStr;
    }
    const sseOpen = Boolean(eventSource && eventSource.readyState === EventSource.OPEN);
    if (dayRolled || !sseOpen || tickCount % 4 === 0) {
      await refreshCompanionState(dayRolled);
    }
  }, 15000);
})();
