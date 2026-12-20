import React from "react";
import { useEffect, useRef } from "react";
import { Animated, Easing } from "react-native";
import { View } from "../ui";
import Svg, { Circle, Defs, Ellipse, G, Line, Path, RadialGradient, Rect, Stop, Text as SvgText } from "react-native-svg";
import type { MascotState } from "@pacteus/api";

/**
 * Rive state-machine input mapping so a drop-in `.riv` asset can drive the exact same
 * canonical `MascotState` contract without rewriting UI consumers.
 */
export const MASCOT_STATE_TO_RIVE_INPUT: Record<MascotState, number> = {
  sleeping: 0,
  waking: 1,
  idle: 2,
  listening: 3,
  thinking: 4,
  curious: 5,
  patient: 6,
  concerned: 7,
  impatient: 8,
  happy: 9,
  angry: 10,
  celebrating: 11,
  working: 12,
};

interface PacteusMascotProps {
  state?: MascotState | string;
  size?: "xs" | "sm" | "md" | "lg";
  className?: string;
  title?: string;
  /** Optional future Rive asset URL & state machine name */
  riveSrc?: string;
  stateMachineName?: string;
}

const SIZE_MAP = {
  xs: 26,
  sm: 34,
  md: 56,
  lg: 88,
};

function getVisualSpec(state: string) {
  switch (state) {
    case "sleeping":
      return {
        glow: "#64748b",
        shell: "#2c313d",
        accent: "#94a3b8",
        browLeft: "M22 25 Q27 26 32 25",
        browRight: "M48 25 Q53 26 58 25",
        eyes: "closed",
        mouth: "M36 45 Q40 47 44 45",
        badge: "Zzz",
        motion: "pacteus-float-slow",
      };
    case "waking":
      return {
        glow: "#fbbf24",
        shell: "#2b3240",
        accent: "#fde68a",
        browLeft: "M22 22 Q27 19 32 22",
        browRight: "M48 22 Q53 19 58 22",
        eyes: "half",
        mouth: "M36 45 Q40 48 44 45",
        badge: "✦",
        motion: "pacteus-float",
      };
    case "thinking":
      return {
        glow: "#38bdf8",
        shell: "#263344",
        accent: "#7dd3fc",
        browLeft: "M22 21 Q27 18 32 21",
        browRight: "M48 23 Q53 22 58 21",
        eyes: "look-up",
        mouth: "M36 45 L44 44",
        badge: "⋯",
        motion: "pacteus-thinking",
      };
    case "curious":
      return {
        glow: "#fbbf24",
        shell: "#2d3442",
        accent: "#fcd34d",
        browLeft: "M22 21 Q27 17 32 21",
        browRight: "M48 23 Q53 22 58 22",
        eyes: "wide",
        mouth: "M37 45 Q40 47 43 44",
        badge: "?",
        motion: "pacteus-float",
      };
    case "listening":
      return {
        glow: "#34d399",
        shell: "#253634",
        accent: "#6ee7b7",
        browLeft: "M22 22 Q27 19 32 22",
        browRight: "M48 22 Q53 19 58 22",
        eyes: "wide",
        mouth: "M36 45 Q40 46 44 45",
        badge: "",
        motion: "pacteus-float",
      };
    case "working":
      return {
        glow: "#38bdf8",
        shell: "#243242",
        accent: "#38bdf8",
        browLeft: "M22 22 L32 23",
        browRight: "M48 23 L58 22",
        eyes: "focused",
        mouth: "M36 45 Q40 46 44 45",
        badge: "⚡",
        motion: "pacteus-float",
      };
    case "patient":
      return {
        glow: "#fbbf24",
        shell: "#2f333d",
        accent: "#fcd34d",
        browLeft: "M22 23 Q27 21 32 23",
        browRight: "M48 23 Q53 21 58 23",
        eyes: "normal",
        mouth: "M36 45 Q40 47 44 45",
        badge: "◷",
        motion: "pacteus-float-slow",
      };
    case "concerned":
      return {
        glow: "#f59e0b",
        shell: "#392e25",
        accent: "#fbbf24",
        browLeft: "M22 24 L32 20",
        browRight: "M48 20 L58 24",
        eyes: "normal",
        mouth: "M35 47 Q40 43 45 47",
        badge: "!",
        motion: "pacteus-float",
      };
    case "impatient":
      return {
        glow: "#f97316",
        shell: "#3d2a23",
        accent: "#fb923c",
        browLeft: "M22 21 L32 25",
        browRight: "M48 25 L58 21",
        eyes: "focused",
        mouth: "M35 46 L45 46",
        badge: "!",
        motion: "pacteus-alert",
      };
    case "angry":
      return {
        glow: "#fb7185",
        shell: "#42232c",
        accent: "#fb7185",
        browLeft: "M21 19 L33 25",
        browRight: "M47 25 L59 19",
        eyes: "narrow",
        mouth: "M34 48 Q40 42 46 48",
        badge: "‼",
        motion: "pacteus-alert",
      };
    case "happy":
      return {
        glow: "#34d399",
        shell: "#243934",
        accent: "#6ee7b7",
        browLeft: "M22 21 Q27 18 32 21",
        browRight: "M48 21 Q53 18 58 21",
        eyes: "happy",
        mouth: "M34 43 Q40 50 46 43",
        badge: "",
        motion: "pacteus-float",
      };
    case "celebrating":
      return {
        glow: "#fbbf24",
        shell: "#2b3b34",
        accent: "#fde047",
        browLeft: "M22 19 Q27 16 32 19",
        browRight: "M48 19 Q53 16 58 19",
        eyes: "happy",
        mouth: "M33 42 Q40 52 47 42",
        badge: "★",
        motion: "pacteus-celebrate",
      };
    default:
      return {
        glow: "#94a3b8",
        shell: "#282c36",
        accent: "#e2e8f0",
        browLeft: "M22 22 Q27 20 32 22",
        browRight: "M48 22 Q53 20 58 22",
        eyes: "normal",
        mouth: "M35 45 Q40 48 45 45",
        badge: "",
        motion: "pacteus-float-slow",
      };
  }
}

/** Native-driver replacement for the old CSS keyframes (float / thinking / alert / celebrate). */
function useMascotMotion(kind: string) {
  const t = useRef(new Animated.Value(0)).current;
  useEffect(() => {
    const periods: Record<string, number> = {
      "pacteus-float": 3200,
      "pacteus-float-slow": 4800,
      "pacteus-thinking": 2000,
      "pacteus-alert": 900,
      "pacteus-celebrate": 1300,
    };
    const duration = periods[kind] ?? 3200;
    t.setValue(0);
    const loop = Animated.loop(
      Animated.sequence([
        Animated.timing(t, { toValue: 1, duration: duration / 2, easing: Easing.inOut(Easing.ease), useNativeDriver: true }),
        Animated.timing(t, { toValue: 0, duration: duration / 2, easing: Easing.inOut(Easing.ease), useNativeDriver: true }),
      ]),
    );
    loop.start();
    return () => loop.stop();
  }, [kind, t]);

  switch (kind) {
    case "pacteus-float-slow":
      return { transform: [{ translateY: t.interpolate({ inputRange: [0, 1], outputRange: [0, -1.5] }) }] };
    case "pacteus-thinking":
      return {
        transform: [
          { translateY: t.interpolate({ inputRange: [0, 1], outputRange: [0, -2] }) },
          { rotate: t.interpolate({ inputRange: [0, 0.5, 1], outputRange: ["0deg", "-3deg", "3deg"] }) },
        ],
      };
    case "pacteus-alert":
      return { transform: [{ translateX: t.interpolate({ inputRange: [0, 0.5, 1], outputRange: [-1.5, 0, 1.5] }) }] };
    case "pacteus-celebrate":
      return {
        transform: [
          { translateY: t.interpolate({ inputRange: [0, 1], outputRange: [0, -5] }) },
          { scale: t.interpolate({ inputRange: [0, 1], outputRange: [1, 1.06] }) },
        ],
      };
    default:
      return { transform: [{ translateY: t.interpolate({ inputRange: [0, 1], outputRange: [0, -3] }) }] };
  }
}

export function PacteusMascot({
  state = "idle",
  size = "sm",
  className = "",
  title,
  riveSrc: _riveSrc,
}: PacteusMascotProps) {
  const px = SIZE_MAP[size] ?? 34;
  const spec = getVisualSpec(state);
  const motionStyle = useMascotMotion(spec.motion);

  return (
    <View className={`relative items-center justify-center shrink-0 ${className}`} accessibilityLabel={title}>
    <Animated.View style={[{ width: px, height: px }, motionStyle]}>
      <Svg viewBox="0 0 80 80" width={px} height={px} style={{ overflow: "visible" }}>
        <Defs>
          <RadialGradient id={`pacteus-aura-${size}-${state}`} cx="50%" cy="45%" r="55%">
            <Stop offset="0%" stopColor={spec.glow} stopOpacity="0.34" />
            <Stop offset="100%" stopColor={spec.glow} stopOpacity="0" />
          </RadialGradient>
        </Defs>

        {/* Soft ambient aura */}
        <Circle cx="40" cy="40" r="38" fill={`url(#pacteus-aura-${size}-${state})`} />

        {/* Antenna / crest */}
        <Line x1="40" y1="7" x2="40" y2="15" stroke={spec.accent} strokeWidth="2.5" strokeLinecap="round" />
        <Circle cx="40" cy="6" r="3.4" fill={spec.accent} />

        {/* Ears / side sensors */}
        <Rect x="8" y="31" width="6" height="16" rx="3" fill={spec.accent} fillOpacity="0.7" />
        <Rect x="66" y="31" width="6" height="16" rx="3" fill={spec.accent} fillOpacity="0.7" />

        {/* Rounded body / visor shell */}
        <Rect
          x="13"
          y="14"
          width="54"
          height="52"
          rx="20"
          fill={spec.shell}
          stroke={spec.accent}
          strokeOpacity="0.55"
          strokeWidth="2"
        />

        {/* Inner face visor */}
        <Rect x="19" y="20" width="42" height="36" rx="14" fill="#14161b" />

        {/* Eyebrows */}
        <Path d={spec.browLeft} stroke={spec.accent} strokeWidth="2.2" strokeLinecap="round" fill="none" />
        <Path d={spec.browRight} stroke={spec.accent} strokeWidth="2.2" strokeLinecap="round" fill="none" />

        {/* Eyes */}
        {spec.eyes === "closed" && (
          <>
            <Path d="M25 34 Q29 37 33 34" stroke={spec.accent} strokeWidth="2.4" strokeLinecap="round" fill="none" />
            <Path d="M47 34 Q51 37 55 34" stroke={spec.accent} strokeWidth="2.4" strokeLinecap="round" fill="none" />
          </>
        )}
        {spec.eyes === "happy" && (
          <>
            <Path d="M25 35 Q29 29 33 35" stroke={spec.accent} strokeWidth="2.6" strokeLinecap="round" fill="none" />
            <Path d="M47 35 Q51 29 55 35" stroke={spec.accent} strokeWidth="2.6" strokeLinecap="round" fill="none" />
          </>
        )}
        {spec.eyes === "half" && (
          <>
            <Ellipse cx="29" cy="34" rx="3.8" ry="2.2" fill={spec.accent} />
            <Ellipse cx="51" cy="34" rx="3.8" ry="2.2" fill={spec.accent} />
          </>
        )}
        {spec.eyes === "narrow" && (
          <>
            <Ellipse cx="29" cy="34" rx="4.2" ry="2.4" fill={spec.accent} />
            <Ellipse cx="51" cy="34" rx="4.2" ry="2.4" fill={spec.accent} />
          </>
        )}
        {spec.eyes === "look-up" && (
          <>
            <Circle cx="29" cy="33" r="4.2" fill={spec.accent} />
            <Circle cx="51" cy="33" r="4.2" fill={spec.accent} />
            <Circle cx="30" cy="31.5" r="1.4" fill="#ffffff" />
            <Circle cx="52" cy="31.5" r="1.4" fill="#ffffff" />
          </>
        )}
        {(spec.eyes === "normal" || spec.eyes === "wide" || spec.eyes === "focused") && (
          <>
            <Circle cx="29" cy="34" r={spec.eyes === "wide" ? 4.8 : 4.1} fill={spec.accent} />
            <Circle cx="51" cy="34" r={spec.eyes === "wide" ? 4.8 : 4.1} fill={spec.accent} />
            <Circle cx="30.4" cy="32.6" r="1.4" fill="#ffffff" />
            <Circle cx="52.4" cy="32.6" r="1.4" fill="#ffffff" />
          </>
        )}

        {/* Mouth */}
        <Path d={spec.mouth} stroke={spec.accent} strokeWidth="2.3" strokeLinecap="round" fill="none" />

        {/* Subtle status badge when relevant */}
        {spec.badge && (
          <G transform="translate(59, 6)">
            <Circle cx="7" cy="7" r="7.5" fill="#18191e" stroke={spec.accent} strokeWidth="1.4" />
            <SvgText
              x="7"
              y="10.2"
              textAnchor="middle"
              fontSize="8.5"
              fontWeight="700"
              fill={spec.accent}
            >
              {spec.badge}
            </SvgText>
          </G>
        )}
      </Svg>
    </Animated.View>
    </View>
  );
}
