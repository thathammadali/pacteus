import React, { useState } from "react";
import { KeyboardAvoidingView, Platform } from "react-native";
import { Pressable, ScrollView, Text, TextInput, View } from "../ui";
import { AlertCircle, Loader2, Lock, Server } from "../ui/icons";
import { useConnection } from "../lib/connection-store";
import { isDesktopApp } from "../lib/native";

/** First-run / re-auth screen: where is the Pacteus server and what is its API token. */
export function ConnectScreen({
  onCancel,
  onSaved,
  embedded = false,
}: {
  onCancel?: () => void;
  onSaved?: () => void;
  /** Inside Settings: just the form, no full-screen frame. */
  embedded?: boolean;
}) {
  const { connection, reason, save } = useConnection();
  const [baseUrl, setBaseUrl] = useState(connection.baseUrl || "");
  const [token, setToken] = useState(connection.token ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const sameOriginHint =
    Platform.OS === "web" && !isDesktopApp()
      ? "Leave empty to use the server that served this page."
      : "Example: https://pacteus.example.com or http://192.168.1.20:18420";

  async function connect() {
    if (busy) return;
    setBusy(true);
    setError(null);
    const result = await save(baseUrl, token.trim() || null);
    setBusy(false);
    if (result.ok) {
      onSaved?.();
      return;
    }
    {
      setError(
        result.status === "unauthorized"
          ? "The server requires an API token and rejected this one."
          : result.message || "Could not reach the server.",
      );
    }
  }

  const card = (
        <View className="w-full max-w-md rounded-2xl bg-[#202123] border border-white/[0.08] p-6 gap-5">
          <View className="gap-1.5">
            <View className="flex items-center gap-2">
              <Server className="w-5 h-5 text-violet-400" />
              <Text className="text-lg font-semibold text-[#ececec]">Connect to Pacteus</Text>
            </View>
            <Text className="text-xs text-[#b4b4b4]">
              Pacteus runs on your server (database + backend). This app is a client for it.
            </Text>
          </View>

          {reason ? (
            <View className="flex items-start gap-2 rounded-lg bg-amber-950/50 border border-amber-500/30 px-3 py-2">
              <AlertCircle className="w-4 h-4 text-amber-300" />
              <Text className="flex-1 text-xs text-amber-200">{reason}</Text>
            </View>
          ) : null}

          <View className="gap-1.5">
            <Text className="text-[11px] font-semibold uppercase tracking-wider text-[#8e8e8e]">Server URL</Text>
            <TextInput
              value={baseUrl}
              onChangeText={setBaseUrl}
              placeholder="https://pacteus.example.com"
              keyboardType="url"
              autoCapitalize="none"
              className="bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2.5 text-sm"
            />
            <Text className="text-[11px] text-[#8e8e8e]">{sameOriginHint}</Text>
          </View>

          <View className="gap-1.5">
            <View className="flex items-center gap-1.5">
              <Lock className="w-3 h-3 text-[#8e8e8e]" />
              <Text className="text-[11px] font-semibold uppercase tracking-wider text-[#8e8e8e]">API token</Text>
            </View>
            <TextInput
              value={token}
              onChangeText={setToken}
              placeholder="PACTEUS_API_TOKEN from the server"
              secureTextEntry
              autoCapitalize="none"
              className="bg-[#212121] border border-white/[0.1] rounded-lg px-3 py-2.5 text-sm"
              onSubmitEditing={connect}
            />
          </View>

          {error ? <Text className="text-xs text-rose-300">{error}</Text> : null}

          <View className="flex flex-row items-center gap-2">
            <Pressable
              onPress={connect}
              disabled={busy}
              className="flex-1 flex flex-row items-center justify-center gap-2 rounded-lg bg-[#ececec] px-4 py-2.5 disabled:opacity-50"
            >
              {busy ? <Loader2 className="w-4 h-4 text-[#202123]" /> : null}
              <Text className="text-sm font-medium text-[#202123]">{busy ? "Connecting…" : "Connect"}</Text>
            </Pressable>
            {onCancel ? (
              <Pressable onPress={onCancel} className="rounded-lg border border-white/[0.12] px-4 py-2.5">
                <Text className="text-sm text-[#b4b4b4]">Cancel</Text>
              </Pressable>
            ) : null}
          </View>
          {Platform.OS === "web" && !isDesktopApp() ? (
            <Pressable onPress={() => window.location.assign("/download/")} className="items-center py-1">
              <Text className="text-xs text-[#8e8ea0] underline">Get the desktop and mobile apps</Text>
            </Pressable>
          ) : null}
        </View>
  );
  if (embedded) return card;
  return (
    <KeyboardAvoidingView behavior={Platform.OS === "ios" ? "padding" : undefined} className="flex-1 bg-[#212121]">
      <ScrollView className="flex-1" contentClassName="flex-grow items-center justify-center p-6">
        {card}
      </ScrollView>
    </KeyboardAvoidingView>
  );
}
