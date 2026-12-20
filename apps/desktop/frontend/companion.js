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
  const micBtnEl = document.getElementById("btn-mic");

  const COMPANION_DRAFT_STORAGE_KEY = "pacteus_companion_draft_v1";
  const LEGACY_COMPANION_DRAFT_STORAGE_KEY = "personal_os_companion_draft_v1";

  let companionState = null;
  let sending = false;
  let liveThinking = false;
  let lastLoadedDateStr = new Date().toDateString();
  let eventSocket = null;
  let apiToken = null;
  let lastOpenFullAppAt = 0;
  let lastTrayState = "";
  let inFlightRefresh = null;
  let lastRefreshAt = 0;
  // Voice input (driven by the native app): { phase: "listening" | "transcribing" | "sending", text?: string } or null.
  let voice = null;
  let voiceHotkeyLabel = "the hotkey";
  // Screen assistant (driven by the native app): the last `assist-state` event while it is active, else null.
  let assist = null;
  let assistNote = "";

  // Render idle mascot sprite immediately before async backend checks
  if (window.PacteusMascotController && mascotEl) {
    window.PacteusMascotController.renderPacteusMascot(mascotEl, "idle");
  }

  if (invoke) {
    try {
      const cfg = await invoke("get_config");
      if (cfg?.api_base) apiBase = cfg.api_base;
      if (cfg?.token) apiToken = cfg.token;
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
        headers: {
          "Content-Type": "application/json",
          ...(apiToken ? { Authorization: `Bearer ${apiToken}` } : {}),
          ...(init?.headers || {}),
        },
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

    let bubbleCopy = liveThinking
      ? "Thinking…"
      : state.display_text || "I'm here whenever you need me.";
    if (assist) bubbleCopy = assistCopy();
    if (voice) bubbleCopy = voiceCopy();
    speechBubbleEl.classList.toggle("assist", Boolean(assist));
    appendFormattedText(bubbleTextEl, bubbleCopy);

    if (openChatInlineBtn) {
      openChatInlineBtn.classList.toggle("hidden", !state.is_summary_in_chat);
    }

    let effectiveMascotState = liveThinking ? "thinking" : state.mascot_state || "idle";
    if (assist) effectiveMascotState = assistMood();
    if (voice) effectiveMascotState = voice.phase === "listening" ? "listening" : "thinking";
    micBtnEl?.classList.toggle("live", voice?.phase === "listening");
    if (window.PacteusMascotController && mascotEl) {
      window.PacteusMascotController.renderPacteusMascot(mascotEl, effectiveMascotState);
    }
    if (invoke && effectiveMascotState !== lastTrayState) {
      lastTrayState = effectiveMascotState;
      invoke("set_tray_mascot_state", { state: effectiveMascotState }).catch(() => {});
    }

    const needsReply = Boolean(state.requires_response) && !sending && !liveThinking;
    responseFormEl.classList.toggle("awaiting-reply", needsReply);
    responseInputEl.placeholder = assist
      ? assistIdle() ? "Ask about your screen…" : "Change it, add something, or say stop"
      : needsReply
        ? state.response_prompt || "Reply to Pacteus..."
        : "Message Pacteus…";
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
    if (eventSocket) {
      const old = eventSocket;
      eventSocket = null;
      old.onclose = null;
      try {
        old.close();
      } catch {
        // ignore
      }
    }
    try {
      const wsBase = apiBase.replace(/^http/, "ws");
      const query = apiToken ? `?token=${encodeURIComponent(apiToken)}` : "";
      const socket = new WebSocket(`${wsBase}/api/v1/events/ws${query}`);
      eventSocket = socket;
      socket.onmessage = (evt) => {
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
          if (parsed.event_type === "screen.run" && parsed.data?.goal && invoke) {
            // the chat asked Pacteus to act on the screen: same assistant, acting
            invoke("assist_run", { text: String(parsed.data.goal) }).catch(() => {});
          }
          if (parsed.event_type === "intervention.delivered" || (parsed.event_type === "intervention.updated" && parsed.data?.category === "mentor")) {
            // Mentor follow-ups carry the user's channel choices (Settings > Assistant); other interventions keep notifying.
            const sc = parsed.data?.source_context || {};
            const isMentor = parsed.data?.category === "mentor";
            if (parsed.data?.message && invoke && (!isMentor || sc.notify !== false)) {
              invoke("notify_native", {
                title: isMentor ? "Pacteus · follow-up" : "Pacteus",
                body: String(parsed.data.message),
              }).catch(() => {});
            }
            if (isMentor && sc.speak && parsed.data?.message && invoke) {
              invoke("speak_reply", { text: String(parsed.data.message), force: true }).catch(() => {}); // the user turned on spoken follow-ups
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
      };
      socket.onclose = () => {
        if (eventSocket === socket) {
          eventSocket = null;
          setTimeout(connectEvents, 3000);
        }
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

    // In assistant mode what you type is the next request for the screen assistant, not a chat message.
    // Working: the text goes to the assistant as an intervention (stop / change / add). The server decides which.
    if (assist && invoke) {
      responseInputEl.value = "";
      saveDraft("");
      resizeComposer();
      invoke("assist_submit", { text }).catch(() => {});
      return;
    }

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
      const reply = await api("/api/v1/chat/messages", {
        method: "POST",
        body: JSON.stringify({
          conversation_id: null,
          kind: "daily",
          content: text,
        }),
      });
      liveThinking = false;
      await refreshCompanionState(true);
      // Spoken only when Settings > Voice > "Speak replies" is "Always"; the desktop app checks that itself.
      const said = reply?.assistant_message?.content;
      if (said && invoke) invoke("speak_reply", { text: said }).catch(() => {});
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
    if (invoke) {
      // The main window can switch servers / tokens; follow it without a restart.
      try {
        const cfg = await invoke("get_config");
        const nextToken = cfg?.token || null;
        if (cfg?.api_base && (cfg.api_base !== apiBase || nextToken !== apiToken)) {
          apiBase = cfg.api_base;
          apiToken = nextToken;
          connectEvents();
          await refreshCompanionState(true);
        }
      } catch {
        // ignore
      }
    }
    const todayStr = new Date().toDateString();
    const dayRolled = todayStr !== lastLoadedDateStr;
    if (dayRolled || !companionState) {
      lastLoadedDateStr = todayStr;
    }
    const socketOpen = Boolean(eventSocket && eventSocket.readyState === WebSocket.OPEN);
    if (dayRolled || !socketOpen || tickCount % 4 === 0) {
      await refreshCompanionState(dayRolled);
    }
  }, 15000);

  // ---- Voice input -------------------------------------------------------------------------------------------------
  let speaking = false;
  micBtnEl?.addEventListener("click", () => {
    if (invoke) invoke("voice_toggle").catch(() => {}); // starting to listen also silences a spoken reply
  });
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && invoke) {
      if (assist && voice?.phase !== "listening") {
        e.preventDefault();
        invoke("assist_stop").catch(() => {});
        return;
      }
      if (voice?.phase === "listening") {
        e.preventDefault();
        invoke("voice_cancel").catch(() => {});
      } else if (speaking) {
        e.preventDefault();
        invoke("voice_stop_speaking").catch(() => {});
      }
    }
  });
  function voiceCopy() {
    if (voice.phase === "listening") return `Listening… press ${voiceHotkeyLabel} again to finish (Esc cancels).`;
    if (voice.phase === "transcribing") return "Transcribing…";
    return `“${voice.text || ""}” — thinking…`;
  }
  function applyVoiceState(p) {
    if (!p) return;
    if (p.phase === "speaking" || p.phase === "spoken" || p.phase === "speech_error") {
      // The reply is already on screen; only the mascot and the tray show that it is being read aloud.
      speaking = p.phase === "speaking";
      micBtnEl?.classList.toggle("speaking", speaking);
      if (speaking) {
        if (window.PacteusMascotController && mascotEl) window.PacteusMascotController.renderPacteusMascot(mascotEl, "happy");
        if (invoke) invoke("set_tray_mascot_state", { state: "happy" }).catch(() => {});
      } else if (p.phase === "speech_error") {
        appendFormattedText(bubbleTextEl, `Couldn't speak that: ${p.message || "speech failed."}`);
        if (window.PacteusMascotController && mascotEl) window.PacteusMascotController.renderPacteusMascot(mascotEl, "concerned");
      } else {
        refreshCompanionState(true);
      }
      return;
    }
    if (p.phase === "listening" || p.phase === "transcribing" || p.phase === "sending") {
      voice = { phase: p.phase, text: p.text };
      if (companionState) renderCompanionState(companionState);
      appendFormattedText(bubbleTextEl, voiceCopy()); // also when the server has not answered yet
      micBtnEl?.classList.toggle("live", p.phase === "listening");
      if (window.PacteusMascotController && mascotEl) {
        window.PacteusMascotController.renderPacteusMascot(mascotEl, p.phase === "listening" ? "listening" : "thinking");
      }
      if (invoke) invoke("set_tray_mascot_state", { state: p.phase === "listening" ? "listening" : "thinking" }).catch(() => {});
      return;
    }
    voice = null;
    if (p.phase === "error") {
      appendFormattedText(bubbleTextEl, p.message || "Voice input failed.");
      if (window.PacteusMascotController && mascotEl) {
        window.PacteusMascotController.renderPacteusMascot(mascotEl, "concerned");
      }
      micBtnEl?.classList.remove("live");
      if (p.text && !responseInputEl.value) {
        // the words were understood but could not be delivered: keep them so nothing is lost
        responseInputEl.value = p.text;
        saveDraft(p.text);
        resizeComposer();
      }
      return;
    }
    // done / cancelled: show the assistant's reply (or the normal state again)
    micBtnEl?.classList.remove("live");
    if (assist && p.to === "assist") {
      assistNote = p.text ? `Heard: “${p.text}”` : "";
      renderAssist();
      return;
    }
    refreshCompanionState(true);
  }
  // ---- Screen assistant (assistant mode) -----------------------------------------------------------------------------
  // The mode stays on after each task: `assist` is only cleared by the native `exited` event.
  const assistBarEl = document.getElementById("assist-bar");
  const assistNextEl = document.getElementById("assist-next");
  const assistYesEl = document.getElementById("assist-yes");
  const assistNoEl = document.getElementById("assist-no");
  const assistStopEl = document.getElementById("assist-stop");
  const assistExitEl = document.getElementById("assist-exit");
  const WORKING = ["looking", "thinking", "waiting", "confirm", "approval", "step"];
  // No step counter: a task takes as many steps as it needs. Only failures are shown, as "Retrying (n/max)".
  const stepTag = (a) => {
    const r = (a.retry || 0) > 0 ? ` · Retrying (${a.retry}/${a.max_retries || 10})` : "";
    const q = (a.queued || 0) > 0 ? ` · ${a.queued} waiting` : "";
    return r + q;
  };
  const assistIdle = () => Boolean(assist) && !WORKING.includes(assist.phase);
  function assistCopy() {
    const a = assist;
    let t;
    switch (a.phase) {
      case "awaiting":
        t = a.say || "Assistant mode is on. What do you need help with on screen?";
        break;
      case "looking":
        t = `Looking at your screen…${stepTag(a)}`;
        break;
      case "thinking":
        t = `Thinking…${stepTag(a)}`;
        break;
      case "waiting":
        t = `${a.say || ""}\nDo it, and I'll look again. Press Next if I'm slow.${stepTag(a)}`.trim();
        break;
      case "confirm":
        t = `${a.say || "I'm about to act."}\nShall I?`;
        break;
      case "done":
      case "stopped":
      case "error":
        t = `${a.say || ""}\nAnything else? Ask me, or press Exit to leave assistant mode.`.trim();
        break;
      default:
        t = `${a.say || ""}${WORKING.includes(a.phase) ? stepTag(a) : ""}`;
    }
    return assistNote ? `${t}\n${assistNote}` : t;
  }
  function assistMood() {
    if (!assist) return null;
    if (assist.phase === "error") return "concerned";
    if (assist.phase === "done") return "happy";
    if (assist.phase === "awaiting" || assist.phase === "stopped") return "listening";
    return "thinking";
  }
  function renderAssist() {
    const idle = assistIdle();
    mascotWrapEl?.classList.toggle("rec", Boolean(assist)); // blinking red glow while the mode is on
    assistBarEl?.classList.toggle("hidden", !assist);
    assistNextEl?.classList.toggle("hidden", assist?.phase !== "waiting");
    assistYesEl?.classList.toggle("hidden", assist?.phase !== "confirm");
    assistNoEl?.classList.toggle("hidden", assist?.phase !== "confirm");
    assistStopEl?.classList.toggle("hidden", !assist || idle);
    if (assist) {
      responseInputEl.placeholder = idle ? "Ask about your screen…" : "Change it, add something, or say stop";
      if (idle && document.hasFocus()) responseInputEl.focus();
    }
    const mood = assistMood();
    if (mood && window.PacteusMascotController && mascotEl) window.PacteusMascotController.renderPacteusMascot(mascotEl, mood);
    if (mood && invoke) invoke("set_tray_mascot_state", { state: mood }).catch(() => {});
    if (companionState) renderCompanionState(companionState);
    else appendFormattedText(bubbleTextEl, assist ? assistCopy() : "");
  }
  function applyAssistState(p) {
    if (!p) return;
    if (p.phase === "note") {
      assistNote = p.say || "";
      if (assist) renderAssist();
      return;
    }
    if (p.phase === "exited") {
      assist = null;
      assistNote = "";
      responseInputEl.placeholder = "Message Pacteus…";
      renderAssist();
      refreshCompanionState(true);
      return;
    }
    if (p.phase === "awaiting" || p.phase === "looking") assistNote = "";
    assist = p;
    renderAssist();
  }
  assistNextEl?.addEventListener("click", () => invoke?.("assist_next").catch(() => {}));
  assistYesEl?.addEventListener("click", () => invoke?.("assist_confirm", { ok: true }).catch(() => {}));
  assistNoEl?.addEventListener("click", () => invoke?.("assist_confirm", { ok: false }).catch(() => {}));
  assistStopEl?.addEventListener("click", () => invoke?.("assist_stop").catch(() => {}));
  assistExitEl?.addEventListener("click", () => invoke?.("assist_exit").catch(() => {}));

  const eventApi = window.__TAURI__?.event;
  if (eventApi?.listen) {
    eventApi.listen("voice-state", (ev) => applyVoiceState(ev?.payload)).catch(() => {});
    eventApi.listen("assist-state", (ev) => applyAssistState(ev?.payload)).catch(() => {});
  }
  if (invoke) {
    invoke("get_voice_settings")
      .then((v) => {
        if (v?.enabled && v.hotkey) voiceHotkeyLabel = v.hotkey;
      })
      .catch(() => {});
  }

  // Keep the (transparent) native window exactly as tall as the content so it leaves no invisible, click-blocking box.
  const stageEl = document.querySelector(".companion-stage");
  let lastFitHeight = 0;
  let fitQueued = false;
  function fitWindowToContent() {
    if (!invoke || !stageEl || fitQueued) return;
    fitQueued = true;
    requestAnimationFrame(() => {
      fitQueued = false;
      const h = Math.ceil(stageEl.getBoundingClientRect().height + 20); // + body padding
      if (h !== lastFitHeight) {
        lastFitHeight = h;
        invoke("fit_companion_height", { height: h }).catch(() => {});
      }
    });
  }
  if (stageEl && typeof ResizeObserver !== "undefined") {
    new ResizeObserver(fitWindowToContent).observe(stageEl);
  }
  window.addEventListener("resize", () => {
    lastFitHeight = 0; // the user may have dragged the window edge: snap back to the content height
    fitWindowToContent();
  });
  fitWindowToContent();
})();
