import "./global.css";
import React from "react";
import { SafeAreaProvider } from "react-native-safe-area-context";
import { StatusBar } from "react-native";
import { AuthProvider, useAuth } from "./lib/auth-store";
import { ConnectionProvider, useConnection } from "./lib/connection-store";
import { AuthScreen } from "./screens/AuthScreen";
import { ConnectScreen } from "./screens/ConnectScreen";
import { Shell } from "./screens/Shell";
import { ThemeProvider, useTheme } from "./theme/ThemeProvider";
import { View, Text } from "./ui";

function Gate() {
  const { status: connStatus, connection } = useConnection();
  const { status: authStatus, user } = useAuth();
  const { theme } = useTheme();

  if (connStatus === "loading" || (connStatus === "ready" && authStatus === "loading")) {
    return (
      <View className="flex-1 items-center justify-center" style={{ backgroundColor: theme.bg }}>
        <Text className="text-sm" style={{ color: theme.textMuted }}>Verifying Pacteus session…</Text>
      </View>
    );
  }
  if (connStatus === "needs-setup") return <ConnectScreen />;
  if (authStatus !== "authenticated") return <AuthScreen />;
  return <Shell key={`${connection.baseUrl}|${user?.id ?? ""}|${connection.token ?? ""}`} />;
}

function ThemedRoot() {
  const { theme } = useTheme();
  return (
    <>
      <StatusBar barStyle={theme.isDark ? "light-content" : "dark-content"} />
      <ConnectionProvider>
        <AuthProvider>
          <View className="flex-1" style={{ backgroundColor: theme.bg }}>
            <Gate />
          </View>
        </AuthProvider>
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
