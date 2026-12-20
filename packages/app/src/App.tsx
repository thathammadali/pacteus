import "./global.css";
import React from "react";
import { SafeAreaProvider } from "react-native-safe-area-context";
import { StatusBar } from "react-native";
import { ConnectionProvider, useConnection } from "./lib/connection-store";
import { ConnectScreen } from "./screens/ConnectScreen";
import { Shell } from "./screens/Shell";
import { View, Text } from "./ui";

function Gate() {
  const { status, connection } = useConnection();
  if (status === "loading") {
    return (
      <View className="flex-1 items-center justify-center bg-[#212121]">
        <Text className="text-xs text-[#8e8e8e]">Loading…</Text>
      </View>
    );
  }
  if (status === "needs-setup") return <ConnectScreen />;
  return <Shell key={`${connection.baseUrl}|${connection.token ?? ""}`} />;
}

export default function App() {
  return (
    <SafeAreaProvider>
      <StatusBar barStyle="light-content" />
      <ConnectionProvider>
        <View className="flex-1 bg-[#212121]">
          <Gate />
        </View>
      </ConnectionProvider>
    </SafeAreaProvider>
  );
}
