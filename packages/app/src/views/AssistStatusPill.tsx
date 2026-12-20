import React, { useEffect, useState } from "react";
import { Pressable, Text, TextInput, View } from "../ui";
import { invokeDesktop, isDesktopApp, listenAssist, type AssistEvent } from "../lib/native";

/** Desktop only: the screen assistant over the main window (the floating companion shows the same states itself). */
export function AssistStatusPill() {
  const [ev, setEv] = useState<AssistEvent | null>(null);
  const [text, setText] = useState("");
  const [note, setNote] = useState<string | null>(null);

  useEffect(() => {
    if (!isDesktopApp()) return;
    // Assistant mode stays on after each task; only the `exited` event closes the pill.
    const off = listenAssist((e) => {
      if (e.phase === "note") {
        setNote(e.say ?? null);
        return;
      }
      if (e.phase === "exited") {
        setEv(null);
        setNote(null);
        return;
      }
      setEv(e);
      if (e.phase === "awaiting" || e.phase === "looking") setNote(null);
    });
    return () => off();
  }, []);

  if (!ev) return null;
  const finished = ev.phase === "done" || ev.phase === "stopped" || ev.phase === "error";
  const awaiting = ev.phase === "awaiting" || finished; // ready for the next request
  const confirming = ev.phase === "confirm";
  const waiting = ev.phase === "waiting";
  const failed = ev.phase === "error";
  const working = ev.phase === "looking" || ev.phase === "thinking" || ev.phase === "step" || ev.phase === "approval" || ev.phase === "waiting" || ev.phase === "confirm";
  // A task has no step count: it takes as many steps as it needs. Only failures are shown.
  const retrying = (ev.retry ?? 0) > 0 ? ` · Retrying (${ev.retry}/${ev.max_retries ?? 10})` : "";
  const queuedNote = (ev.queued ?? 0) > 0 ? ` · ${ev.queued} waiting` : "";
  const label =
    ev.phase === "looking"
      ? `Looking at your screen…${retrying}${queuedNote}`
      : ev.phase === "thinking"
        ? `Thinking…${retrying}${queuedNote}`
        : ev.phase === "confirm"
          ? `${ev.say || "Do this?"}`
          : `${ev.say || (ev.phase === "stopped" ? "Stopped." : "")}${ev.phase === "step" || ev.phase === "waiting" ? retrying + queuedNote : ""}`;

  function send() {
    const t = text.trim();
    if (!t) return;
    setText("");
    void invokeDesktop("assist_submit", { text: t });
  }

  return (
    <View pointerEvents="box-none" className="absolute top-3 left-0 right-0 items-center z-50">
      <View
        className={`flex flex-col gap-2 px-4 py-2 rounded-2xl border shadow-lg max-w-[560px] ${
          failed ? "bg-rose-950 border-rose-500/50" : "bg-[#2a2b2e] border-white/[0.15]"
        }`}
      >
        <View className="flex flex-row items-center gap-2">
          {/* red blinking dot: the screen is being watched until you leave assistant mode */}
          <View className="w-2.5 h-2.5 rounded-full bg-red-500 animate-pulse" />
          <Text className="flex-1 text-xs text-[#ececec]">{label}</Text>
          {waiting ? (
            <Pressable onPress={() => void invokeDesktop("assist_next")} className="px-2 py-0.5 rounded bg-white/10">
              <Text className="text-[11px] text-[#ececec]">Next</Text>
            </Pressable>
          ) : null}
          {working ? (
            <Pressable onPress={() => void invokeDesktop("assist_stop")} className="px-2 py-0.5 rounded bg-white/10">
              <Text className="text-[11px] text-[#ececec]">Stop</Text>
            </Pressable>
          ) : null}
          <Pressable onPress={() => void invokeDesktop("assist_exit")} className="px-2 py-0.5 rounded bg-white/10">
            <Text className="text-[11px] text-[#ececec]">Exit</Text>
          </Pressable>
        </View>
        {confirming ? (
          <View className="flex flex-row gap-2">
            <Pressable onPress={() => void invokeDesktop("assist_confirm", { ok: true })} className="px-3 py-1 rounded bg-[#ececec]">
              <Text className="text-[11px] text-[#202123] font-medium">Do it</Text>
            </Pressable>
            <Pressable onPress={() => void invokeDesktop("assist_confirm", { ok: false })} className="px-3 py-1 rounded bg-white/10">
              <Text className="text-[11px] text-[#ececec]">Don't</Text>
            </Pressable>
          </View>
        ) : null}
        {awaiting || working ? (
          <View className="flex flex-row items-center gap-2">
            <TextInput
              value={text}
              onChangeText={setText}
              onSubmitEditing={send}
              autoFocus={awaiting}
              placeholder={awaiting ? "What do you need help with on screen?" : "Change it, add something, or say stop"}
              className="flex-1 bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-1.5 text-xs text-[#ececec]"
            />
            <Pressable onPress={() => void invokeDesktop("voice_toggle")} className="px-2 py-1 rounded bg-white/10">
              <Text className="text-[11px] text-[#ececec]">Mic</Text>
            </Pressable>
            <Pressable onPress={send} className="px-3 py-1 rounded bg-[#ececec]">
              <Text className="text-[11px] text-[#202123] font-medium">Go</Text>
            </Pressable>
          </View>
        ) : null}
        {note ? <Text className="text-[11px] text-amber-200">{note}</Text> : null}
      </View>
    </View>
  );
}
