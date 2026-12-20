import "./global.css";
import React from "react";
import { SafeAreaProvider } from "react-native-safe-area-context";
import { StatusBar } from "react-native";
import { ConnectionProvider, useConnection } from "./lib/connection-store";
import { ConnectScreen } from "./screens/ConnectScreen";
import { Shell } from "./screens/Shell";
import { ThemeProvider, useTheme } from "./theme/ThemeProvider";
import { View, Text } from "./ui";

function Gate() {
  const { status, connection } = useConnection();
  const { theme } = useTheme();

  if (status === "loading") {
    return (
      <View className="flex-1 items-center justify-center" style={{ backgroundColor: theme.bg }}>
        <Text className="text-xs" style={{ color: theme.textMuted }}>Loading Pacteus…</Text>
      </View>
    );
  }
  if (status === "needs-setup") return <ConnectScreen />;
  return <Shell key={`${connection.baseUrl}|${connection.token ?? ""}`} />;
}

function ThemedRoot() {
  const { theme } = useTheme();
  return (
    <>
      <StatusBar barStyle={theme.isDark ? "light-content" : "dark-content"} />
      <ConnectionProvider>
        <View className="flex-1" style={{ backgroundColor: theme.bg }}>
          <Gate />
        </View>
      </ConnectionProvider>
    </>
  );
}

export default function App() {
  return (
    <SafeAreaProvider>
      <ThemeProvider>
        <ThemedRoot />
      </ThemeProvider>
    </SafeAreaProvider>
  );
}
