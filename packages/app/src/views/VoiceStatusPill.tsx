import React, { useEffect, useState } from "react";
import { Pressable, Text, View } from "../ui";
import { invokeDesktop, isDesktopApp, listenVoice, type VoiceEvent } from "../lib/native";

/** Desktop only: shows "Listening…" etc. over the main window while voice input is running. */
export function VoiceStatusPill() {
  const [ev, setEv] = useState<VoiceEvent | null>(null);

  useEffect(() => {
    if (!isDesktopApp()) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const off = listenVoice((e) => {
      if (timer) clearTimeout(timer);
      if (e.phase === "cancelled" || e.phase === "spoken") {
        setEv(null);
        return;
      }
      setEv(e);
      if (e.phase === "done") timer = setTimeout(() => setEv((cur) => (cur?.phase === "done" ? null : cur)), 2500);
      if (e.phase === "error" || e.phase === "speech_error") timer = setTimeout(() => setEv(null), 6000);
    });
    return () => {
      off();
      if (timer) clearTimeout(timer);
    };
  }, []);

  if (!ev) return null;
  const listening = ev.phase === "listening";
  const speaking = ev.phase === "speaking";
  const failed = ev.phase === "error" || ev.phase === "speech_error";
  const label =
    ev.phase === "listening"
      ? "Listening… press the hotkey again to finish"
      : ev.phase === "transcribing"
        ? "Transcribing…"
        : ev.phase === "sending"
          ? `“${ev.text ?? ""}”`
          : ev.phase === "done"
            ? "Sent"
            : ev.phase === "speaking"
              ? "Speaking…"
              : ev.phase === "speech_error"
                ? `Couldn't speak that: ${ev.message ?? "speech failed"}`
                : ev.message || "Voice input failed";
  return (
    <View pointerEvents="box-none" className="absolute top-3 left-0 right-0 items-center z-50">
      <View
        className={`flex flex-row items-center gap-2 px-4 py-2 rounded-full border shadow-lg ${
          failed ? "bg-rose-950 border-rose-500/50" : "bg-[#2a2b2e] border-white/[0.15]"
        }`}
      >
        <View className={`w-2.5 h-2.5 rounded-full ${listening ? "bg-red-500" : failed ? "bg-rose-400" : "bg-emerald-400"}`} />
        <Text className="text-xs text-[#ececec]">{label}</Text>
        {listening ? (
          <Pressable onPress={() => void invokeDesktop("voice_cancel")} className="px-2 py-0.5 rounded bg-white/10">
            <Text className="text-[11px] text-[#ececec]">Cancel</Text>
          </Pressable>
        ) : null}
        {speaking ? (
          <Pressable onPress={() => void invokeDesktop("voice_stop_speaking")} className="px-2 py-0.5 rounded bg-white/10">
            <Text className="text-[11px] text-[#ececec]">Stop</Text>
          </Pressable>
        ) : null}
      </View>
    </View>
  );
}
