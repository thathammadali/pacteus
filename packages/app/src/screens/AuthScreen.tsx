import React, { useMemo, useState } from "react";
import { ActivityIndicator, KeyboardAvoidingView, Platform, ScrollView } from "react-native";
import { evaluatePasswordStrength, useAuth } from "../lib/auth-store";
import { useConnection } from "../lib/connection-store";
import { useTheme } from "../theme/ThemeProvider";
import { PacteusMascot } from "../views/PacteusMascot";
import { DownloadAppsModal } from "../views/DownloadAppsModal";
import { Pressable, Text, TextInput, View } from "../ui";

export function AuthScreen() {
  const { mode, setMode, notice, clearNotice, login, signup } = useAuth();
  const { requestSetup } = useConnection();
  const { theme } = useTheme();

  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirm, setShowConfirm] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [downloadModal, setDownloadModal] = useState<"desktop" | "mobile" | null>(null);

  const isSignup = mode === "signup";

  const pwCheck = useMemo(() => evaluatePasswordStrength(password, email), [password, email]);
  const passwordsMatch = !isSignup || (confirmPassword.length > 0 && password === confirmPassword);

  const strengthColor = useMemo(() => {
    if (pwCheck.allPassed) return theme.success;
    if (pwCheck.score >= 3) return theme.accent;
    return theme.danger;
  }, [pwCheck.allPassed, pwCheck.score, theme.success, theme.accent, theme.danger]);

  const canSubmit = useMemo(() => {
    if (submitting) return false;
    if (!email.trim() || !password) return false;
    if (isSignup) {
      return name.trim().length >= 2 && pwCheck.allPassed && password === confirmPassword;
    }
    return true;
  }, [submitting, email, password, isSignup, name, pwCheck.allPassed, confirmPassword]);

  const switchMode = (next: "login" | "signup") => {
    setError(null);
    clearNotice();
    setPassword("");
    setConfirmPassword("");
    setMode(next);
  };

  const handleSubmit = async () => {
    if (!canSubmit) return;
    setError(null);
    clearNotice();
    setSubmitting(true);
    try {
      if (isSignup) {
        await signup(name, email, password);
      } else {
        await login(email, password);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setSubmitting(false);
    }
  };

  const inputBoxStyle = {
    backgroundColor: theme.input,
    borderColor: theme.borderStrong,
    borderWidth: 1,
    borderRadius: 12,
    paddingHorizontal: 14,
    paddingVertical: Platform.OS === "web" ? 11 : 12,
    color: theme.text,
    fontSize: 15,
  } as const;

  const rules = [
    { ok: pwCheck.minLength, label: "At least 12 characters" },
    { ok: pwCheck.hasUpper, label: "Uppercase letter (A-Z)" },
    { ok: pwCheck.hasLower, label: "Lowercase letter (a-z)" },
    { ok: pwCheck.hasDigit, label: "Number (0-9)" },
    { ok: pwCheck.hasSymbol, label: "Special symbol (!@#$%^&*)" },
  ];

  return (
    <KeyboardAvoidingView
      style={{ flex: 1, backgroundColor: theme.bg }}
      behavior={Platform.OS === "ios" ? "padding" : undefined}
    >
      <ScrollView
        contentContainerStyle={{
          flexGrow: 1,
          alignItems: "center",
          justifyContent: "center",
          paddingHorizontal: 20,
          paddingVertical: 32,
        }}
        keyboardShouldPersistTaps="handled"
      >
        <View
          style={{
            width: "100%",
            maxWidth: 440,
            backgroundColor: theme.surface,
            borderColor: theme.borderStrong,
            borderWidth: 1,
            borderRadius: 20,
            padding: 28,
            gap: 20,
          }}
        >
          {/* Brand Header */}
          <View style={{ alignItems: "center", gap: 10 }}>
            <View
              style={{
                width: 64,
                height: 64,
                borderRadius: 18,
                backgroundColor: theme.accentSoft,
                borderColor: theme.border,
                borderWidth: 1,
                alignItems: "center",
                justifyContent: "center",
              }}
            >
              <PacteusMascot state="idle" size="sm" />
            </View>
            <View style={{ alignItems: "center", gap: 3 }}>
              <Text
                style={{
                  fontSize: 22,
                  fontWeight: "700",
                  letterSpacing: 1.5,
                  color: theme.text,
                }}
              >
                PACTEUS
              </Text>
              <Text style={{ fontSize: 14, color: theme.textSecondary }}>
                {isSignup ? "Create your protected Personal OS account" : "Sign in to your Personal OS"}
              </Text>
            </View>
          </View>

          {/* Segmented Mode Switcher */}
          <View
            style={{
              flexDirection: "row",
              backgroundColor: theme.surfaceElevated,
              borderColor: theme.border,
              borderWidth: 1,
              borderRadius: 12,
              padding: 4,
              gap: 4,
            }}
          >
            <Pressable
              onPress={() => switchMode("login")}
              style={{
                flex: 1,
                paddingVertical: 10,
                borderRadius: 9,
                alignItems: "center",
                backgroundColor: !isSignup ? theme.accent : "transparent",
              }}
            >
              <Text
                style={{
                  fontSize: 14,
                  fontWeight: "600",
                  color: !isSignup ? theme.accentText : theme.textSecondary,
                }}
              >
                Sign In
              </Text>
            </Pressable>
            <Pressable
              onPress={() => switchMode("signup")}
              style={{
                flex: 1,
                paddingVertical: 10,
                borderRadius: 9,
                alignItems: "center",
                backgroundColor: isSignup ? theme.accent : "transparent",
              }}
            >
              <Text
                style={{
                  fontSize: 14,
                  fontWeight: "600",
                  color: isSignup ? theme.accentText : theme.textSecondary,
                }}
              >
                Create Account
              </Text>
            </Pressable>
          </View>

          {/* Session Notice Banner */}
          {notice ? (
            <View
              style={{
                backgroundColor: theme.accentSoft,
                borderColor: theme.accent,
                borderWidth: 1,
                borderRadius: 12,
                paddingHorizontal: 14,
                paddingVertical: 10,
              }}
            >
              <Text style={{ fontSize: 13, color: theme.text, lineHeight: 19 }}>{notice}</Text>
            </View>
          ) : null}

          {/* Error / Lockout Banner */}
          {error ? (
            <View
              style={{
                backgroundColor: theme.isDark ? "rgba(239,68,68,0.14)" : "rgba(220,38,38,0.10)",
                borderColor: theme.danger,
                borderWidth: 1,
                borderRadius: 12,
                paddingHorizontal: 14,
                paddingVertical: 10,
              }}
            >
              <Text style={{ fontSize: 13, fontWeight: "500", color: theme.danger, lineHeight: 19 }}>
                {error}
              </Text>
            </View>
          ) : null}

          {/* Form Fields */}
          <View style={{ gap: 14 }}>
            {isSignup ? (
              <View style={{ gap: 6 }}>
                <Text style={{ fontSize: 13, fontWeight: "600", color: theme.textSecondary }}>
                  Full Name
                </Text>
                <TextInput
                  value={name}
                  onChangeText={setName}
                  placeholder="Enter your full name"
                  placeholderTextColor={theme.textMuted}
                  autoCapitalize="words"
                  autoComplete="name"
                  style={inputBoxStyle}
                />
              </View>
            ) : null}

            <View style={{ gap: 6 }}>
              <Text style={{ fontSize: 13, fontWeight: "600", color: theme.textSecondary }}>
                Email Address
              </Text>
              <TextInput
                value={email}
                onChangeText={setEmail}
                placeholder="you@example.com"
                placeholderTextColor={theme.textMuted}
                autoCapitalize="none"
                autoCorrect={false}
                keyboardType="email-address"
                autoComplete="email"
                style={inputBoxStyle}
              />
            </View>

            <View style={{ gap: 6 }}>
              <View style={{ flexDirection: "row", justifyContent: "space-between", alignItems: "center" }}>
                <Text style={{ fontSize: 13, fontWeight: "600", color: theme.textSecondary }}>
                  Password
                </Text>
                <Pressable onPress={() => setShowPassword((v) => !v)}>
                  <Text style={{ fontSize: 12, fontWeight: "600", color: theme.accent }}>
                    {showPassword ? "Hide" : "Show"}
                  </Text>
                </Pressable>
              </View>
              <TextInput
                value={password}
                onChangeText={setPassword}
                placeholder={isSignup ? "Min 12 chars with A-Z, a-z, 0-9 & symbol" : "Enter your password"}
                placeholderTextColor={theme.textMuted}
                secureTextEntry={!showPassword}
                autoCapitalize="none"
                autoCorrect={false}
                autoComplete={isSignup ? "new-password" : "current-password"}
                onSubmitEditing={!isSignup ? handleSubmit : undefined}
                style={inputBoxStyle}
              />
            </View>

            {/* Live Strong Password Meter & Checklist (Sign Up only) */}
            {isSignup ? (
              <View
                style={{
                  backgroundColor: theme.surfaceElevated,
                  borderColor: theme.border,
                  borderWidth: 1,
                  borderRadius: 12,
                  padding: 12,
                  gap: 10,
                }}
              >
                <View style={{ flexDirection: "row", justifyContent: "space-between", alignItems: "center" }}>
                  <Text style={{ fontSize: 12, fontWeight: "600", color: theme.textSecondary }}>
                    Password Strength
                  </Text>
                  <Text style={{ fontSize: 12, fontWeight: "700", color: password ? strengthColor : theme.textMuted }}>
                    {password ? pwCheck.label : "Required"}
                  </Text>
                </View>

                {/* 5-bar meter */}
                <View style={{ flexDirection: "row", gap: 6 }}>
                  {[1, 2, 3, 4, 5].map((idx) => (
                    <View
                      key={idx}
                      style={{
                        flex: 1,
                        height: 5,
                        borderRadius: 99,
                        backgroundColor: pwCheck.score >= idx ? strengthColor : theme.border,
                      }}
                    />
                  ))}
                </View>

                {/* 5-rule live checklist */}
                <View style={{ gap: 5 }}>
                  {rules.map((r) => (
                    <View key={r.label} style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
                      <Text
                        style={{
                          fontSize: 13,
                          fontWeight: "700",
                          color: r.ok ? theme.success : theme.textMuted,
                        }}
                      >
                        {r.ok ? "✓" : "○"}
                      </Text>
                      <Text
                        style={{
                          fontSize: 13,
                          color: r.ok ? theme.text : theme.textMuted,
                        }}
                      >
                        {r.label}
                      </Text>
                    </View>
                  ))}
                  {!pwCheck.noEmailPrefix ? (
                    <Text style={{ fontSize: 12, color: theme.danger, marginTop: 2 }}>
                      Password must not contain your email username.
                    </Text>
                  ) : null}
                </View>
              </View>
            ) : null}

            {isSignup ? (
              <View style={{ gap: 6 }}>
                <View style={{ flexDirection: "row", justifyContent: "space-between", alignItems: "center" }}>
                  <Text style={{ fontSize: 13, fontWeight: "600", color: theme.textSecondary }}>
                    Confirm Password
                  </Text>
                  <Pressable onPress={() => setShowConfirm((v) => !v)}>
                    <Text style={{ fontSize: 12, fontWeight: "600", color: theme.accent }}>
                      {showConfirm ? "Hide" : "Show"}
                    </Text>
                  </Pressable>
                </View>
                <TextInput
                  value={confirmPassword}
                  onChangeText={setConfirmPassword}
                  placeholder="Re-enter your strong password"
                  placeholderTextColor={theme.textMuted}
                  secureTextEntry={!showConfirm}
                  autoCapitalize="none"
                  autoCorrect={false}
                  onSubmitEditing={handleSubmit}
                  style={inputBoxStyle}
                />
                {confirmPassword.length > 0 && !passwordsMatch ? (
                  <Text style={{ fontSize: 12, color: theme.danger }}>Passwords do not match.</Text>
                ) : null}
              </View>
            ) : null}
          </View>

          {/* Primary Action Button */}
          <Pressable
            onPress={handleSubmit}
            disabled={!canSubmit}
            style={{
              backgroundColor: canSubmit ? theme.accent : theme.borderStrong,
              borderRadius: 12,
              paddingVertical: 13,
              alignItems: "center",
              justifyContent: "center",
              flexDirection: "row",
              gap: 8,
              opacity: canSubmit ? 1 : 0.65,
            }}
          >
            {submitting ? (
              <ActivityIndicator size="small" color={theme.accentText} />
            ) : null}
            <Text
              style={{
                fontSize: 15,
                fontWeight: "700",
                color: canSubmit ? theme.accentText : theme.textMuted,
              }}
            >
              {submitting
                ? isSignup
                  ? "Creating Secure Account…"
                  : "Verifying Credentials…"
                : isSignup
                  ? "Create Protected Account"
                  : "Sign In"}
            </Text>
          </Pressable>

          {/* Footer Security Info, App Downloads & Server Connection */}
          <View style={{ alignItems: "center", gap: 10, paddingTop: 4 }}>
            {Platform.OS === "web" ? (
              <View style={{ flexDirection: "row", gap: 8, width: "100%" }}>
                <Pressable
                  onPress={() => setDownloadModal("desktop")}
                  style={{
                    flex: 1,
                    paddingVertical: 9,
                    paddingHorizontal: 10,
                    borderRadius: 10,
                    borderWidth: 1,
                    borderColor: theme.borderStrong,
                    backgroundColor: theme.accentSoft,
                    alignItems: "center",
                  }}
                >
                  <Text style={{ fontSize: 12.5, fontWeight: "700", color: theme.accent }}>
                    Download Desktop App
                  </Text>
                </Pressable>
                <Pressable
                  onPress={() => setDownloadModal("mobile")}
                  style={{
                    flex: 1,
                    paddingVertical: 9,
                    paddingHorizontal: 10,
                    borderRadius: 10,
                    borderWidth: 1,
                    borderColor: theme.borderStrong,
                    backgroundColor: theme.surfaceElevated,
                    alignItems: "center",
                  }}
                >
                  <Text style={{ fontSize: 12.5, fontWeight: "700", color: theme.text }}>
                    Download Mobile App
                  </Text>
                </Pressable>
              </View>
            ) : null}
            <Text style={{ fontSize: 12, color: theme.textMuted, textAlign: "center" }}>
              Protected with salted scrypt hashing, brute-force lockout & revocable JWT sessions.
            </Text>
            <Pressable onPress={() => requestSetup()}>
              <Text style={{ fontSize: 12, fontWeight: "600", color: theme.textSecondary }}>
                Configure Server Connection
              </Text>
            </Pressable>
          </View>
        </View>
      </ScrollView>
      <DownloadAppsModal
        open={downloadModal !== null}
        initialFocus={downloadModal ?? "desktop"}
        onClose={() => setDownloadModal(null)}
      />
    </KeyboardAvoidingView>
  );
}
