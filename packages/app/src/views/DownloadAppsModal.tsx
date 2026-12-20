import React, { useEffect, useState } from "react";
import { Linking, Platform } from "react-native";
import * as Clipboard from "expo-clipboard";
import { useConnection } from "../lib/connection-store";
import { useTheme } from "../theme/ThemeProvider";
import { Modal, Pressable, ScrollView, Text, View } from "../ui";
import { Download, X } from "../ui/icons";

interface DownloadStatus {
  server_url: string;
  desktop_available: boolean;
  desktop_filename: string;
  desktop_size_mb: number | null;
  desktop_windows_url: string | null;
  mobile_apk_available: boolean;
  mobile_filename: string;
  mobile_size_mb: number | null;
  mobile_apk_url: string | null;
  mobile_pwa_supported: boolean;
}

export function DownloadAppsModal({
  open,
  initialFocus = "desktop",
  onClose,
}: {
  open: boolean;
  initialFocus?: "desktop" | "mobile";
  onClose: () => void;
}) {
  const { theme } = useTheme();
  const { connection } = useConnection();
  const [info, setInfo] = useState<DownloadStatus | null>(null);
  const [copied, setCopied] = useState(false);
  const [mobileHint, setMobileHint] = useState<string | null>(null);

  const apiBase = connection.baseUrl || "";
  const resolvedServerUrl =
    info?.server_url ||
    apiBase ||
    (Platform.OS === "web" && typeof window !== "undefined" ? window.location.origin : "");

  useEffect(() => {
    if (!open) return;
    setCopied(false);
    setMobileHint(null);
    let cancelled = false;
    fetch(`${apiBase}/api/v1/downloads/status`)
      .then((r) => (r.ok ? r.json() : null))
      .then((data: DownloadStatus | null) => {
        if (!cancelled && data) setInfo(data);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [open, apiBase]);

  if (!open) return null;

  const triggerDownload = (relativeOrAbsUrl: string) => {
    const fullUrl = relativeOrAbsUrl.startsWith("http")
      ? relativeOrAbsUrl
      : `${apiBase}${relativeOrAbsUrl}`;
    if (Platform.OS === "web" && typeof window !== "undefined") {
      window.open(fullUrl, "_blank", "noopener,noreferrer");
    } else {
      void Linking.openURL(fullUrl);
    }
  };

  const copyServerUrl = async () => {
    if (!resolvedServerUrl) return;
    try {
      await Clipboard.setStringAsync(resolvedServerUrl);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      /* clipboard unavailable */
    }
  };

  const desktopUrl = info?.desktop_windows_url || "/api/v1/downloads/desktop";
  const mobileApkUrl = info?.mobile_apk_url;

  return (
    <Modal visible transparent animationType="fade" onRequestClose={onClose}>
      <View
        className="flex-1 items-center justify-center p-4"
        style={{ backgroundColor: "rgba(0,0,0,0.72)" }}
      >
        <View
          className="w-full max-w-xl rounded-2xl border overflow-hidden"
          style={{
            backgroundColor: theme.surface,
            borderColor: theme.borderStrong,
            maxHeight: "90%",
          }}
        >
          {/* Header */}
          <View
            className="flex-row items-center justify-between px-5 py-4 border-b"
            style={{ borderBottomColor: theme.border }}
          >
            <View className="flex-row items-center gap-2.5">
              <Download className="w-4 h-4" color={theme.accent} />
              <Text className="text-base font-bold" style={{ color: theme.text }}>
                Download Pacteus Apps
              </Text>
            </View>
            <Pressable onPress={onClose} className="p-1.5 rounded-lg" style={{ backgroundColor: theme.surfaceElevated }}>
              <X className="w-4 h-4" color={theme.textSecondary} />
            </Pressable>
          </View>

          <ScrollView contentContainerStyle={{ padding: 20, gap: 16 }}>
            {/* Connected Server URL Card */}
            <View
              className="rounded-xl p-3.5 border gap-2"
              style={{ backgroundColor: theme.surfaceElevated, borderColor: theme.border }}
            >
              <Text className="text-xs font-semibold uppercase" style={{ color: theme.textMuted, letterSpacing: 0.8 }}>
                Connected Server Address
              </Text>
              <View className="flex-row items-center justify-between gap-3">
                <Text
                  className="text-sm font-mono flex-1"
                  numberOfLines={1}
                  style={{ color: theme.accent }}
                >
                  {resolvedServerUrl || "Current Pacteus Server"}
                </Text>
                <Pressable
                  onPress={() => void copyServerUrl()}
                  className="px-3 py-1.5 rounded-lg border"
                  style={{
                    backgroundColor: copied ? theme.accentSoft : theme.surface,
                    borderColor: copied ? theme.accent : theme.borderStrong,
                  }}
                >
                  <Text
                    className="text-xs font-semibold"
                    style={{ color: copied ? theme.accent : theme.text }}
                  >
                    {copied ? "Copied!" : "Copy URL"}
                  </Text>
                </Pressable>
              </View>
              <Text className="text-xs" style={{ color: theme.textMuted }}>
                Paste this URL on first launch in the Desktop or Mobile app to sync with this exact backend & account.
              </Text>
            </View>

            {/* Desktop App Card */}
            <View
              className="rounded-xl p-4 border gap-3"
              style={{
                backgroundColor: theme.surfaceElevated,
                borderColor: initialFocus === "desktop" ? theme.accent : theme.border,
                borderWidth: initialFocus === "desktop" ? 1.5 : 1,
              }}
            >
              <View className="flex-row items-center justify-between">
                <Text className="text-base font-bold" style={{ color: theme.text }}>
                  Desktop App (Windows)
                </Text>
                <View className="px-2.5 py-0.5 rounded-full" style={{ backgroundColor: theme.accentSoft }}>
                  <Text className="text-xs font-semibold" style={{ color: theme.accent }}>
                    {info?.desktop_size_mb ? `${info.desktop_size_mb} MB · .exe` : "Windows x64"}
                  </Text>
                </View>
              </View>
              <Text className="text-sm" style={{ color: theme.textSecondary, lineHeight: 20 }}>
                Native Tauri desktop app with Floating Companion window, system tray, ActivityWatch collector, and local voice.
              </Text>
              <Pressable
                onPress={() => triggerDownload(desktopUrl)}
                className="flex-row items-center justify-center gap-2 py-2.5 px-4 rounded-xl"
                style={{ backgroundColor: theme.accent }}
              >
                <Download className="w-4 h-4" color={theme.accentText} />
                <Text className="text-sm font-bold" style={{ color: theme.accentText }}>
                  Download Desktop App (.exe)
                </Text>
              </Pressable>
            </View>

            {/* Mobile App Card */}
            <View
              className="rounded-xl p-4 border gap-3"
              style={{
                backgroundColor: theme.surfaceElevated,
                borderColor: initialFocus === "mobile" ? theme.accent : theme.border,
                borderWidth: initialFocus === "mobile" ? 1.5 : 1,
              }}
            >
              <View className="flex-row items-center justify-between">
                <Text className="text-base font-bold" style={{ color: theme.text }}>
                  Mobile App (Android & iOS)
                </Text>
                <View className="px-2.5 py-0.5 rounded-full" style={{ backgroundColor: theme.accentSoft }}>
                  <Text className="text-xs font-semibold" style={{ color: theme.accent }}>
                    {mobileApkUrl ? `APK · ${info?.mobile_size_mb ?? ""} MB` : "Installable App"}
                  </Text>
                </View>
              </View>
              <Text className="text-sm" style={{ color: theme.textSecondary, lineHeight: 20 }}>
                {mobileApkUrl
                  ? "Download the Android APK directly from this server, or install Pacteus to your home screen on Android & iOS."
                  : "Install Pacteus directly to your phone's home screen — it runs full-screen and stays automatically connected to this exact server."}
              </Text>

              <View className="flex-row flex-wrap gap-2.5">
                {mobileApkUrl ? (
                  <Pressable
                    onPress={() => triggerDownload(mobileApkUrl)}
                    className="flex-row items-center justify-center gap-2 py-2.5 px-4 rounded-xl flex-1"
                    style={{ backgroundColor: theme.accent }}
                  >
                    <Download className="w-4 h-4" color={theme.accentText} />
                    <Text className="text-sm font-bold" style={{ color: theme.accentText }}>
                      Download Android APK
                    </Text>
                  </Pressable>
                ) : null}

                <Pressable
                  onPress={() => {
                    if (Platform.OS === "web" && typeof window !== "undefined") {
                      window.open("/download/", "_blank", "noopener,noreferrer");
                    }
                    setMobileHint(
                      "On Android (Chrome): open this server URL → tap ⋮ menu → 'Install app'. On iPhone (Safari): tap Share (↑) → 'Add to Home Screen'."
                    );
                  }}
                  className="flex-row items-center justify-center gap-2 py-2.5 px-4 rounded-xl flex-1 border"
                  style={{
                    backgroundColor: mobileApkUrl ? theme.surface : theme.accent,
                    borderColor: mobileApkUrl ? theme.borderStrong : theme.accent,
                  }}
                >
                  <Download className="w-4 h-4" color={mobileApkUrl ? theme.text : theme.accentText} />
                  <Text
                    className="text-sm font-bold"
                    style={{ color: mobileApkUrl ? theme.text : theme.accentText }}
                  >
                    {mobileApkUrl ? "Install on iOS / Web" : "Install Mobile App"}
                  </Text>
                </Pressable>
              </View>

              {mobileHint ? (
                <View
                  className="rounded-lg p-3 border"
                  style={{ backgroundColor: theme.surface, borderColor: theme.border }}
                >
                  <Text className="text-xs" style={{ color: theme.textSecondary, lineHeight: 18 }}>
                    {mobileHint}
                  </Text>
                </View>
              ) : null}
            </View>
          </ScrollView>
        </View>
      </View>
    </Modal>
  );
}
