import React, { useEffect, useMemo, useState } from "react";
import { ScrollView } from "react-native";
import Svg, { Circle, Defs, G, Line, LinearGradient, Path, Rect, Stop, Text as SvgText } from "react-native-svg";
import { apiFetch, getCached } from "@pacteus/api";
import { Pressable, Text, TextInput, View } from "../ui";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Clock,
  Compass,
  Eye,
  Plus,
  RefreshCw,
  TrendingUp,
  X,
} from "../ui/icons";

interface TrajectoryEvent {
  id: string;
  kind: "activity" | "focus" | "task" | "subgoal";
  title: string;
  alignment: "on_goal" | "off_track";
  minutes: number;
  source: string;
  goal_id?: string | null;
  goal_title?: string | null;
  goal_color?: string | null;
}

interface TrajectoryDay {
  date: string;
  label: string;
  weekday: string;
  score: number;
  delta: number;
  status: "on_goal" | "off_track" | "idle";
  is_dotted: boolean;
  on_goal_minutes: number;
  off_track_minutes: number;
  focus_minutes: number;
  tasks_completed: number;
  milestones_completed: number;
  events: TrajectoryEvent[];
}

interface SubgoalNode {
  id: string;
  title: string;
  verification_status: "unverified" | "probable_complete" | "verified_complete";
  order_index: number;
  due_at?: string | null;
  completed_at?: string | null;
}

interface FinalGoalNode {
  id: string;
  title: string;
  color: string;
  description?: string | null;
  motivation?: string | null;
  kind: string;
  status: string;
  target_phrase?: string | null;
  progress_percent: number;
  direction: string;
  current_score: number;
  momentum_streak_days: number;
  alignment_score: number;
  on_goal_minutes: number;
  off_track_minutes: number;
  tasks_open: number;
  tasks_completed: number;
  subgoals: SubgoalNode[];
}

interface TrajectoryResponse {
  days: number;
  selected_goal_id: string | null;
  series: TrajectoryDay[];
  aggregate_series: TrajectoryDay[];
  goal_series: Record<string, TrajectoryDay[]>;
  goals: FinalGoalNode[];
  summary: {
    current_score: number;
    momentum_streak_days: number;
    alignment_rate_pct: number;
    total_on_goal_minutes: number;
    total_off_track_minutes: number;
    verified_subgoals: number;
    total_subgoals: number;
    has_data: boolean;
  };
  open_task_count: number;
  completed_task_count: number;
  note: string;
}

function truncateLabel(text: string, max = 22): string {
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

/** Pure React Native SVG Node-Link Graph: Final Goal Hubs (colored) connected by Bezier edges to Subgoal Nodes */
function GoalNodeGraph({
  goals,
  focusedGoalId,
  activeSubgoalId,
  onFocusGoal,
  onSelectSubgoal,
}: {
  goals: FinalGoalNode[];
  focusedGoalId: string | null;
  activeSubgoalId: string | null;
  onFocusGoal: (goalId: string) => void;
  onSelectSubgoal: (goalId: string, subgoal: SubgoalNode) => void;
}) {
  const layout = useMemo(() => {
    const W = 740;
    const goalX = 135;
    const subX = 470;
    const rowSpacing = 54;
    const goalGap = 38;
    let cursorY = 34;

    const placed = goals.map((goal) => {
      const subCount = Math.max(1, goal.subgoals.length);
      const bandH = Math.max(90, subCount * rowSpacing);
      const hubY = cursorY + bandH / 2;

      const subNodes = goal.subgoals.map((sg, idx) => {
        const y =
          goal.subgoals.length === 1
            ? hubY
            : cursorY + 24 + (idx * (bandH - 48)) / Math.max(1, goal.subgoals.length - 1);
        return { sg, x: subX, y };
      });

      const item = { goal, x: goalX, y: hubY, subNodes };
      cursorY += bandH + goalGap;
      return item;
    });

    return { width: W, height: Math.max(150, cursorY), subX, placed };
  }, [goals]);

  return (
    <ScrollView horizontal showsHorizontalScrollIndicator={false}>
      <Svg width={layout.width} height={layout.height}>
        {layout.placed.map(({ goal, x, y, subNodes }) => {
          const gColor = goal.color || "#10b981";
          const isFocused = focusedGoalId === goal.id;
          const r = 24;
          const circ = 2 * Math.PI * r;
          const dashOff = circ - (Math.max(0, Math.min(100, goal.progress_percent)) / 100) * circ;

          return (
            <G key={goal.id}>
              {/* Curved Bezier Edges from Final Goal Hub -> Subgoal Nodes */}
              {subNodes.map(({ sg, x: sx, y: sy }) => {
                const isVerified = sg.verification_status === "verified_complete";
                const isProbable = sg.verification_status === "probable_complete";
                const edgeColor = isVerified ? gColor : isProbable ? "#38bdf8" : "#52525b";
                const ctrl1X = x + 135;
                const ctrl2X = sx - 135;
                const d = `M ${x + 30} ${y} C ${ctrl1X} ${y}, ${ctrl2X} ${sy}, ${sx - 18} ${sy}`;
                return (
                  <Path
                    key={`edge-${sg.id}`}
                    d={d}
                    fill="none"
                    stroke={edgeColor}
                    strokeWidth={isVerified ? 2.6 : 1.8}
                    strokeDasharray={isVerified ? undefined : "5,5"}
                    strokeOpacity={isVerified ? 0.92 : 0.7}
                  />
                );
              })}

              {/* Final Goal Hub Node */}
              <G onPress={() => onFocusGoal(goal.id)}>
                {isFocused && <Circle cx={x} cy={y} r={34} fill={gColor} fillOpacity={0.18} />}
                <Circle cx={x} cy={y} r={28} fill="#1f1f23" stroke={gColor} strokeWidth={isFocused ? 2.4 : 1.4} strokeOpacity={isFocused ? 1 : 0.55} />
                <Circle cx={x} cy={y} r={r} fill="none" stroke="rgba(255,255,255,0.08)" strokeWidth={3.5} />
                <Circle
                  cx={x}
                  cy={y}
                  r={r}
                  fill="none"
                  stroke={gColor}
                  strokeWidth={3.5}
                  strokeDasharray={`${circ} ${circ}`}
                  strokeDashoffset={dashOff}
                  strokeLinecap="round"
                  rotation="-90"
                  origin={`${x}, ${y}`}
                />
                <SvgText x={x} y={y + 4} fill="#ececec" fontSize={11} fontWeight="600" textAnchor="middle">
                  {goal.progress_percent}%
                </SvgText>
                <SvgText x={x} y={y + 44} fill={isFocused ? gColor : "#ececec"} fontSize={11.5} fontWeight="600" textAnchor="middle">
                  {truncateLabel(goal.title, 26)}
                </SvgText>
                <SvgText x={x} y={y + 58} fill="#71717a" fontSize={10} textAnchor="middle">
                  Score {Math.round(goal.current_score)} · {goal.on_goal_minutes}m aligned
                </SvgText>
              </G>

              {/* Subgoal Nodes */}
              {subNodes.map(({ sg, x: sx, y: sy }) => {
                const isVerified = sg.verification_status === "verified_complete";
                const isProbable = sg.verification_status === "probable_complete";
                const isActive = activeSubgoalId === sg.id;
                const nodeStroke = isActive ? "#ffffff" : isVerified ? gColor : isProbable ? "#38bdf8" : "#71717a";
                const nodeFill = isVerified ? gColor : "#1f1f23";

                return (
                  <G key={`sub-${sg.id}`} onPress={() => onSelectSubgoal(goal.id, sg)}>
                    {isActive && <Circle cx={sx} cy={sy} r={19} fill={gColor} fillOpacity={0.22} />}
                    <Circle
                      cx={sx}
                      cy={sy}
                      r={12}
                      fill={nodeFill}
                      stroke={nodeStroke}
                      strokeWidth={isActive ? 2.5 : 2}
                      strokeDasharray={isVerified || isProbable ? undefined : "3,3"}
                    />
                    {isVerified && (
                      <SvgText x={sx} y={sy + 4} fill="#09090b" fontSize={11} fontWeight="700" textAnchor="middle">
                        ✓
                      </SvgText>
                    )}
                    {isProbable && <Circle cx={sx} cy={sy} r={4} fill="#38bdf8" />}

                    <Rect
                      x={sx + 20}
                      y={sy - 15}
                      width={235}
                      height={30}
                      rx={9}
                      fill={isActive ? "rgba(255,255,255,0.10)" : "#26262a"}
                      stroke={isActive ? gColor : isVerified ? gColor : "rgba(255,255,255,0.08)"}
                      strokeOpacity={isActive ? 1 : isVerified ? 0.45 : 1}
                      strokeWidth={1}
                    />
                    <SvgText
                      x={sx + 32}
                      y={sy + 4}
                      fill={isVerified ? "#ececec" : isProbable ? "#bae6fd" : "#d4d4d8"}
                      fontSize={11.5}
                      fontWeight="500"
                    >
                      {truncateLabel(sg.title, 29)}
                    </SvgText>
                  </G>
                );
              })}

              {subNodes.length === 0 && (
                <G>
                  <Line x1={x + 30} y1={y} x2={layout.subX - 18} y2={y} stroke="#3f3f46" strokeWidth={1.5} strokeDasharray="4,4" />
                  <SvgText x={layout.subX} y={y + 4} fill="#71717a" fontSize={11}>
                    No subgoals yet — add a node below
                  </SvgText>
                </G>
              )}
            </G>
          );
        })}
      </Svg>
    </ScrollView>
  );
}

export function TrajectoryView({ refreshTick = 0 }: { refreshTick?: number }) {
  const [days, setDays] = useState<14 | 30>(14);
  const [viewMode, setViewMode] = useState<"aggregate" | "individual">("aggregate");
  const [focusedGoalId, setFocusedGoalId] = useState<string | null>(null);
  const [hiddenGoalIds, setHiddenGoalIds] = useState<Record<string, boolean>>({});
  const [showAggregateLine, setShowAggregateLine] = useState(true);

  const [data, setData] = useState<TrajectoryResponse | null>(() => getCached<TrajectoryResponse>("/api/v1/future/trajectory") ?? null);
  const [loading, setLoading] = useState(false);

  // Interactive selections
  const [selectedDayIdx, setSelectedDayIdx] = useState<number | null>(null);
  const [activeSubgoal, setActiveSubgoal] = useState<{ goalId: string; subgoal: SubgoalNode } | null>(null);

  // Quick Pulse Check-In
  const [pulseTitle, setPulseTitle] = useState("");
  const [pulseMinutes, setPulseMinutes] = useState<15 | 30 | 60>(30);
  const [pulseGoalId, setPulseGoalId] = useState<string | null>(null);
  const [pulseBusy, setPulseBusy] = useState(false);

  // Inline Add Subgoal Node
  const [addTargetGoalId, setAddTargetGoalId] = useState<string | null>(null);
  const [newSubgoalTitle, setNewSubgoalTitle] = useState("");

  const queryPath = useMemo(() => {
    const params = new URLSearchParams({ days: String(days) });
    if (viewMode === "individual" && focusedGoalId) {
      params.set("goal_id", focusedGoalId);
    }
    return `/api/v1/future/trajectory?${params.toString()}`;
  }, [days, viewMode, focusedGoalId]);

  async function load() {
    setLoading(true);
    try {
      const res = await apiFetch<TrajectoryResponse>(queryPath);
      setData(res);
      if (res.series.length > 0) {
        setSelectedDayIdx((prev) => (prev !== null && prev < res.series.length ? prev : res.series.length - 1));
      }
      if (res.goals.length > 0) {
        setAddTargetGoalId((prev) => prev || res.goals[0].id);
        setFocusedGoalId((prev) => prev || res.goals[0].id);
      }
    } catch {
      // keep cached data
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
  }, [queryPath, refreshTick]);

  function toggleGoalVisibility(goalId: string) {
    setHiddenGoalIds((prev) => ({ ...prev, [goalId]: !prev[goalId] }));
  }

  function focusSingleGoal(goalId: string) {
    setFocusedGoalId(goalId);
    setPulseGoalId(goalId);
    setAddTargetGoalId(goalId);
    setViewMode("individual");
  }

  async function submitPulse(alignment: "on_goal" | "off_track", customTitle?: string, customGoalId?: string | null) {
    const text = (customTitle ?? pulseTitle).trim();
    if (!text) return;
    setPulseBusy(true);
    try {
      const resolvedGoalId =
        customGoalId !== undefined
          ? customGoalId
          : viewMode === "individual"
            ? focusedGoalId
            : pulseGoalId;
      await apiFetch("/api/v1/future/trajectory/pulse", {
        method: "POST",
        body: JSON.stringify({
          title: text,
          alignment,
          duration_minutes: pulseMinutes,
          goal_id: resolvedGoalId,
        }),
      });
      if (!customTitle) setPulseTitle("");
      await load();
    } finally {
      setPulseBusy(false);
    }
  }

  async function updateSubgoalStatus(subgoalId: string, status: SubgoalNode["verification_status"]) {
    await apiFetch(`/api/v1/goals/milestones/${subgoalId}/status`, {
      method: "POST",
      body: JSON.stringify({ verification_status: status, actor: "user" }),
    });
    setActiveSubgoal(null);
    await load();
  }

  async function addSubgoalNode() {
    const targetId = (viewMode === "individual" ? focusedGoalId : addTargetGoalId) || data?.goals[0]?.id;
    const title = newSubgoalTitle.trim();
    if (!targetId || !title) return;
    await apiFetch(`/api/v1/goals/${targetId}/milestones`, {
      method: "POST",
      body: JSON.stringify({ title }),
    });
    setNewSubgoalTitle("");
    await load();
  }

  // SVG Chart Geometry
  const chartW = 740;
  const chartH = 235;
  const padL = 36;
  const padR = 18;
  const padT = 20;
  const padB = 34;
  const plotW = chartW - padL - padR;
  const plotH = chartH - padT - padB;

  const goals = data?.goals || [];
  const visibleGoals = useMemo(() => {
    if (viewMode === "individual") {
      return goals.filter((g) => g.id === focusedGoalId);
    }
    return goals.filter((g) => !hiddenGoalIds[g.id]);
  }, [goals, viewMode, focusedGoalId, hiddenGoalIds]);

  const primarySeries = useMemo(() => {
    if (!data) return [];
    if (viewMode === "individual" && focusedGoalId && data.goal_series?.[focusedGoalId]) {
      return data.goal_series[focusedGoalId];
    }
    return data.aggregate_series || data.series || [];
  }, [data, viewMode, focusedGoalId]);

  const toCoords = (ser: TrajectoryDay[]) => {
    const stepX = ser.length > 1 ? plotW / (ser.length - 1) : 0;
    return ser.map((pt, i) => ({
      ...pt,
      index: i,
      x: padL + i * stepX,
      y: padT + plotH - (Math.max(0, Math.min(100, pt.score)) / 100) * plotH,
    }));
  };

  const primaryPoints = useMemo(() => toCoords(primarySeries), [primarySeries, plotW, plotH]);

  const overlayGoalCoords = useMemo(() => {
    if (!data?.goal_series) return [];
    return visibleGoals
      .map((g) => {
        const ser = data.goal_series[g.id];
        if (!ser || !ser.length) return null;
        return { goal: g, pts: toCoords(ser) };
      })
      .filter((item): item is { goal: FinalGoalNode; pts: ReturnType<typeof toCoords> } => item !== null);
  }, [data, visibleGoals, plotW, plotH]);

  const focusedGoalObj = useMemo(() => goals.find((g) => g.id === focusedGoalId) || null, [goals, focusedGoalId]);
  const accentColor = viewMode === "individual" && focusedGoalObj ? focusedGoalObj.color : "#10b981";

  const areaPath = useMemo(() => {
    if (primaryPoints.length < 2) return "";
    const top = primaryPoints.map((p, i) => `${i === 0 ? "M" : "L"} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(" ");
    const baseY = padT + plotH;
    return `${top} L ${primaryPoints[primaryPoints.length - 1].x.toFixed(1)} ${baseY} L ${primaryPoints[0].x.toFixed(1)} ${baseY} Z`;
  }, [primaryPoints, plotH]);

  const selectedDay = selectedDayIdx !== null && primarySeries[selectedDayIdx] ? primarySeries[selectedDayIdx] : null;
  const summary = data?.summary;
  const lastPoint = primarySeries.length ? primarySeries[primarySeries.length - 1] : null;
  const isTrendingUp = lastPoint ? !lastPoint.is_dotted && lastPoint.delta >= 0 : false;
  const activeGoalForAdd = goals.find((g) => g.id === (viewMode === "individual" ? focusedGoalId : addTargetGoalId)) || goals[0];

  return (
    <View className="space-y-5">
      {/* Header Row */}
      <View className="flex-row flex-wrap items-center justify-between gap-3">
        <View className="flex-row items-center gap-2.5">
          <View
            className="w-9 h-9 rounded-xl border items-center justify-center"
            style={{ backgroundColor: `${accentColor}22`, borderColor: `${accentColor}55` }}
          >
            <TrendingUp className="w-5 h-5 text-emerald-400" />
          </View>
          <View>
            <View className="flex-row items-center gap-2 flex-wrap">
              <Text className="text-lg font-semibold text-[#ececec]">Current Trajectory</Text>
              {lastPoint && (
                <View
                  className={`px-2 py-0.5 rounded-full border ${
                    isTrendingUp
                      ? "bg-emerald-500/15 border-emerald-500/30"
                      : lastPoint.status === "off_track"
                        ? "bg-rose-500/15 border-rose-500/30"
                        : "bg-white/[0.06] border-white/15"
                  }`}
                >
                  <Text
                    className={`text-[11px] font-medium ${
                      isTrendingUp
                        ? "text-emerald-300"
                        : lastPoint.status === "off_track"
                          ? "text-rose-300"
                          : "text-[#a1a1aa]"
                    }`}
                  >
                    {isTrendingUp ? "↑ On-Goal Climb" : lastPoint.status === "off_track" ? "┄ Off-Track Drift" : "┄ Idle / Dotted"}
                  </Text>
                </View>
              )}
            </View>
            <Text className="text-xs text-[#8e8e8e]">
              Every goal has its own color & line · Auto-updated from Chat & Activity History
            </Text>
          </View>
        </View>

        {/* Mode Switcher (Aggregate vs Individual) + Days */}
        <View className="flex-row flex-wrap items-center gap-2">
          <View className="flex-row rounded-lg bg-[#252525] border border-white/[0.08] p-0.5">
            <Pressable
              onPress={() => setViewMode("aggregate")}
              className={`px-3 py-1 rounded-md ${viewMode === "aggregate" ? "bg-white/15" : "bg-transparent"}`}
            >
              <Text className={`text-xs font-medium ${viewMode === "aggregate" ? "text-[#ececec]" : "text-[#8e8e8e]"}`}>
                Aggregate
              </Text>
            </Pressable>
            <Pressable
              onPress={() => {
                if (!focusedGoalId && goals.length > 0) setFocusedGoalId(goals[0].id);
                setViewMode("individual");
              }}
              className={`px-3 py-1 rounded-md ${viewMode === "individual" ? "bg-white/15" : "bg-transparent"}`}
            >
              <Text className={`text-xs font-medium ${viewMode === "individual" ? "text-[#ececec]" : "text-[#8e8e8e]"}`}>
                Individual
              </Text>
            </Pressable>
          </View>

          {([14, 30] as const).map((d) => (
            <Pressable
              key={d}
              onPress={() => setDays(d)}
              className={`px-2.5 py-1.5 rounded-lg border ${
                days === d ? "bg-emerald-500/20 border-emerald-400/40" : "bg-[#2a2a2a] border-white/[0.08]"
              }`}
            >
              <Text className={`text-xs font-medium ${days === d ? "text-emerald-200" : "text-[#a3a3a3]"}`}>{d}D</Text>
            </Pressable>
          ))}
          <Pressable
            onPress={() => void load()}
            className="px-2.5 py-1.5 rounded-lg bg-[#2a2a2a] border border-white/[0.08]"
          >
            <RefreshCw className="w-3.5 h-3.5 text-[#a3a3a3]" />
          </Pressable>
        </View>
      </View>

      {/* KPI Cards */}
      {summary && (
        <View className="flex-row flex-wrap gap-3">
          <View className="flex-1 min-w-[140px] bg-[#2a2a2a] border border-white/[0.08] rounded-xl p-3.5">
            <Text className="text-[11px] text-[#8e8e8e] uppercase tracking-wider">
              {viewMode === "individual" && focusedGoalObj ? truncateLabel(focusedGoalObj.title, 16) : "Aggregate Score"}
            </Text>
            <View className="flex-row items-baseline gap-1.5 mt-1">
              <Text className="text-2xl font-bold text-[#ececec]">{Math.round(summary.current_score)}</Text>
              <Text className="text-xs text-[#8e8e8e]">/ 100</Text>
            </View>
            <Text className={`text-[11px] mt-0.5 ${lastPoint && lastPoint.delta >= 0 ? "text-emerald-400" : "text-[#a1a1aa]"}`}>
              {lastPoint ? `${lastPoint.delta >= 0 ? "+" : ""}${lastPoint.delta} today` : "Baseline"}
            </Text>
          </View>

          <View className="flex-1 min-w-[140px] bg-[#2a2a2a] border border-white/[0.08] rounded-xl p-3.5">
            <Text className="text-[11px] text-[#8e8e8e] uppercase tracking-wider">Momentum Streak</Text>
            <View className="flex-row items-baseline gap-1.5 mt-1">
              <Text className="text-2xl font-bold text-emerald-300">{summary.momentum_streak_days}</Text>
              <Text className="text-xs text-[#8e8e8e]">days</Text>
            </View>
            <Text className="text-[11px] text-[#a3a3a3] mt-0.5">Consecutive on-goal days</Text>
          </View>

          <View className="flex-1 min-w-[140px] bg-[#2a2a2a] border border-white/[0.08] rounded-xl p-3.5">
            <Text className="text-[11px] text-[#8e8e8e] uppercase tracking-wider">Goal Alignment</Text>
            <View className="flex-row items-baseline gap-1.5 mt-1">
              <Text className="text-2xl font-bold text-sky-300">{summary.alignment_rate_pct}%</Text>
            </View>
            <Text className="text-[11px] text-[#a3a3a3] mt-0.5">
              {summary.total_on_goal_minutes}m aligned · {summary.total_off_track_minutes}m drift
            </Text>
          </View>

          <View className="flex-1 min-w-[140px] bg-[#2a2a2a] border border-white/[0.08] rounded-xl p-3.5">
            <Text className="text-[11px] text-[#8e8e8e] uppercase tracking-wider">Subgoal Nodes</Text>
            <View className="flex-row items-baseline gap-1.5 mt-1">
              <Text className="text-2xl font-bold text-indigo-300">{summary.verified_subgoals}</Text>
              <Text className="text-xs text-[#8e8e8e]">/ {summary.total_subgoals} verified</Text>
            </View>
            <Text className="text-[11px] text-[#a3a3a3] mt-0.5">
              {data?.completed_task_count ?? 0} tasks done · {data?.open_task_count ?? 0} open
            </Text>
          </View>
        </View>
      )}

      {/* Multi-Goal Color Filter Chips */}
      {goals.length > 0 && (
        <View className="space-y-1.5">
          <View className="flex-row items-center justify-between">
            <Text className="text-[11px] text-[#8e8e8e]">
              {viewMode === "aggregate"
                ? "Tap goal chips to show/hide lines on Aggregate Graph"
                : "Select a goal to view its individual trajectory"}
            </Text>
            {viewMode === "aggregate" && (
              <Pressable
                onPress={() => setShowAggregateLine((v) => !v)}
                className="flex-row items-center gap-1.5 px-2 py-0.5 rounded-md bg-white/[0.06]"
              >
                <Eye className="w-3 h-3 text-[#d4d4d8]" />
                <Text className="text-[10px] text-[#d4d4d8]">
                  {showAggregateLine ? "Aggregate: ON" : "Aggregate: OFF"}
                </Text>
              </Pressable>
            )}
          </View>

          <ScrollView horizontal showsHorizontalScrollIndicator={false}>
            <View className="flex-row items-center gap-2 py-0.5">
              {goals.map((g) => {
                const isSelected = viewMode === "individual" ? focusedGoalId === g.id : !hiddenGoalIds[g.id];
                return (
                  <Pressable
                    key={g.id}
                    onPress={() => {
                      if (viewMode === "individual") {
                        setFocusedGoalId(g.id);
                        setPulseGoalId(g.id);
                        setAddTargetGoalId(g.id);
                      } else {
                        toggleGoalVisibility(g.id);
                      }
                    }}
                    className="px-3 py-1.5 rounded-full border flex-row items-center gap-2"
                    style={{
                      backgroundColor: isSelected ? `${g.color}20` : "#242427",
                      borderColor: isSelected ? `${g.color}88` : "rgba(255,255,255,0.08)",
                      opacity: isSelected ? 1 : 0.55,
                    }}
                  >
                    <View className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: g.color }} />
                    <Text className="text-xs font-medium text-[#ececec]">{truncateLabel(g.title, 22)}</Text>
                    <Text className="text-[10px] text-[#a1a1aa]">{Math.round(g.current_score)}</Text>
                  </Pressable>
                );
              })}
            </View>
          </ScrollView>
        </View>
      )}

      {/* Multi-Line / Individual SVG Trajectory Graph */}
      <View className="bg-[#252525] border border-white/[0.08] rounded-2xl p-4 space-y-3">
        <View className="flex-row flex-wrap items-center justify-between gap-2">
          <View className="flex-row flex-wrap items-center gap-4">
            {viewMode === "aggregate" && showAggregateLine && (
              <View className="flex-row items-center gap-1.5">
                <View className="w-4 h-0.5 bg-[#ececec] rounded" />
                <Text className="text-[11px] text-[#ececec]">Aggregate</Text>
              </View>
            )}
            <View className="flex-row items-center gap-1.5">
              <View className="w-4 h-0.5 rounded" style={{ backgroundColor: accentColor }} />
              <Text className="text-[11px] text-[#b4b4b4]">On-Goal (Solid)</Text>
            </View>
            <View className="flex-row items-center gap-1.5">
              <View className="w-4 h-0.5 border-b border-dashed border-[#71717a]" />
              <Text className="text-[11px] text-[#b4b4b4]">Idle (Dotted)</Text>
            </View>
            <View className="flex-row items-center gap-1.5">
              <View className="w-4 h-0.5 border-b border-dashed border-rose-400" />
              <Text className="text-[11px] text-[#b4b4b4]">Drift (Dotted)</Text>
            </View>
          </View>
          <Text className="text-[11px] text-[#8e8e8e]">Tap any node to inspect actions</Text>
        </View>

        <ScrollView horizontal showsHorizontalScrollIndicator={false}>
          <Svg width={chartW} height={chartH}>
            <Defs>
              <LinearGradient id="trajGrad" x1="0" y1="0" x2="0" y2="1">
                <Stop offset="0%" stopColor={accentColor} stopOpacity="0.22" />
                <Stop offset="100%" stopColor={accentColor} stopOpacity="0.0" />
              </LinearGradient>
            </Defs>

            {/* Horizontal Grid Lines */}
            {[25, 50, 75, 100].map((val) => {
              const gy = padT + plotH - (val / 100) * plotH;
              return (
                <G key={val}>
                  <Line x1={padL} y1={gy} x2={chartW - padR} y2={gy} stroke="rgba(255,255,255,0.06)" strokeWidth={1} />
                  <SvgText x={6} y={gy + 4} fill="#71717a" fontSize={10}>
                    {val}
                  </SvgText>
                </G>
              );
            })}

            {/* Area Fill (for Individual Goal or Aggregate) */}
            {(viewMode === "individual" || showAggregateLine) && areaPath ? (
              <Path d={areaPath} fill="url(#trajGrad)" />
            ) : null}

            {/* Per-Goal Colored Trajectory Lines */}
            {overlayGoalCoords.map(({ goal, pts }) => {
              const isIndividual = viewMode === "individual";
              return (
                <G key={`line-${goal.id}`}>
                  {pts.map((pt, i) => {
                    if (i === 0) return null;
                    const prev = pts[i - 1];
                    const strokeColor =
                      pt.status === "on_goal"
                        ? goal.color
                        : pt.status === "off_track"
                          ? "#f43f5e"
                          : goal.color;
                    return (
                      <Line
                        key={`gseg-${goal.id}-${pt.date}`}
                        x1={prev.x}
                        y1={prev.y}
                        x2={pt.x}
                        y2={pt.y}
                        stroke={strokeColor}
                        strokeWidth={isIndividual ? (pt.is_dotted ? 2.4 : 3.2) : pt.is_dotted ? 1.6 : 2.3}
                        strokeOpacity={isIndividual ? 1 : pt.is_dotted ? 0.48 : 0.88}
                        strokeDasharray={pt.is_dotted ? "5,5" : undefined}
                        strokeLinecap="round"
                      />
                    );
                  })}
                  {/* Nodes for each goal line */}
                  {pts.map((pt) => {
                    const isSelected = selectedDayIdx === pt.index;
                    return (
                      <Circle
                        key={`gn-${goal.id}-${pt.date}`}
                        cx={pt.x}
                        cy={pt.y}
                        r={isIndividual ? (isSelected ? 6.5 : 4.5) : isSelected ? 4.8 : 3.2}
                        fill={pt.status === "on_goal" ? goal.color : "#252525"}
                        stroke={pt.status === "off_track" ? "#fb7185" : goal.color}
                        strokeWidth={isIndividual ? 2.2 : 1.6}
                        strokeDasharray={pt.is_dotted ? "2,2" : undefined}
                        onPress={() => setSelectedDayIdx(pt.index)}
                      />
                    );
                  })}
                </G>
              );
            })}

            {/* Bold Aggregate Trajectory Curve (in Aggregate mode) */}
            {viewMode === "aggregate" && showAggregateLine && (
              <G>
                {primaryPoints.map((pt, i) => {
                  if (i === 0) return null;
                  const prev = primaryPoints[i - 1];
                  const strokeColor =
                    pt.status === "on_goal" ? "#ececec" : pt.status === "off_track" ? "#f43f5e" : "#71717a";
                  return (
                    <Line
                      key={`agg-${pt.date}`}
                      x1={prev.x}
                      y1={prev.y}
                      x2={pt.x}
                      y2={pt.y}
                      stroke={strokeColor}
                      strokeWidth={pt.is_dotted ? 2.2 : 3.2}
                      strokeDasharray={pt.is_dotted ? "5,5" : undefined}
                      strokeLinecap="round"
                    />
                  );
                })}
                {primaryPoints.map((pt) => {
                  const isSelected = selectedDayIdx === pt.index;
                  const stroke =
                    pt.status === "on_goal" ? "#ececec" : pt.status === "off_track" ? "#fb7185" : "#a1a1aa";
                  return (
                    <G key={`aggn-${pt.date}`}>
                      {isSelected && <Circle cx={pt.x} cy={pt.y} r={11} fill={stroke} fillOpacity={0.2} />}
                      <Circle
                        cx={pt.x}
                        cy={pt.y}
                        r={isSelected ? 6.2 : 4.5}
                        fill={pt.status === "on_goal" ? "#ececec" : "#252525"}
                        stroke={stroke}
                        strokeWidth={2}
                        strokeDasharray={pt.is_dotted ? "2,2" : undefined}
                        onPress={() => setSelectedDayIdx(pt.index)}
                      />
                    </G>
                  );
                })}
              </G>
            )}

            {/* X-Axis Date Labels */}
            {primaryPoints.map((pt) => {
              const isSelected = selectedDayIdx === pt.index;
              const showLabel = days <= 14 || pt.index % 3 === 0 || pt.index === primaryPoints.length - 1;
              if (!showLabel) return null;
              return (
                <SvgText
                  key={`lbl-${pt.date}`}
                  x={pt.x}
                  y={chartH - 10}
                  fill={isSelected ? "#ececec" : "#71717a"}
                  fontSize={10}
                  textAnchor="middle"
                >
                  {pt.label}
                </SvgText>
              );
            })}
          </Svg>
        </ScrollView>

        {/* Selected Day Inspector */}
        {selectedDay && (
          <View className="bg-[#1e1e1e] border border-white/[0.07] rounded-xl p-3 space-y-2">
            <View className="flex-row flex-wrap items-center justify-between gap-2">
              <View className="flex-row items-center gap-2">
                <Text className="text-xs font-semibold text-[#ececec]">
                  {selectedDay.weekday}, {selectedDay.label}
                </Text>
                <View
                  className={`px-2 py-0.5 rounded-full ${
                    selectedDay.status === "on_goal"
                      ? "bg-emerald-500/15"
                      : selectedDay.status === "off_track"
                        ? "bg-rose-500/15"
                        : "bg-white/[0.07]"
                  }`}
                >
                  <Text
                    className={`text-[10px] font-semibold ${
                      selectedDay.status === "on_goal"
                        ? "text-emerald-300"
                        : selectedDay.status === "off_track"
                          ? "text-rose-300"
                          : "text-[#a1a1aa]"
                    }`}
                  >
                    {selectedDay.status === "on_goal"
                      ? `ON-GOAL (${selectedDay.delta >= 0 ? "+" : ""}${selectedDay.delta})`
                      : selectedDay.status === "off_track"
                        ? `DRIFT (${selectedDay.delta})`
                        : `IDLE (${selectedDay.delta})`}
                  </Text>
                </View>
              </View>
              <Text className="text-[11px] text-[#8e8e8e]">
                Score: {selectedDay.score} · {selectedDay.on_goal_minutes}m aligned · {selectedDay.off_track_minutes}m drift
              </Text>
            </View>

            {selectedDay.events.length === 0 ? (
              <Text className="text-xs text-[#71717a]">No logged activity on this day (dotted idle segment).</Text>
            ) : (
              <View className="flex-row flex-wrap gap-2">
                {selectedDay.events.map((ev) => {
                  const evColor = ev.alignment === "off_track" ? "#f43f5e" : ev.goal_color || "#10b981";
                  return (
                    <View
                      key={`${ev.kind}-${ev.id}`}
                      className="px-2.5 py-1 rounded-lg border flex-row items-center gap-1.5"
                      style={{ backgroundColor: `${evColor}18`, borderColor: `${evColor}44` }}
                    >
                      <View className="w-2 h-2 rounded-full" style={{ backgroundColor: evColor }} />
                      <Text className="text-[11px] text-[#e5e5e5]">{ev.title}</Text>
                      <Text className="text-[10px] text-[#8e8e8e]">{ev.minutes}m</Text>
                    </View>
                  );
                })}
              </View>
            )}
          </View>
        )}
      </View>

      {/* Quick Pulse Check-In Bar */}
      <View className="bg-[#2a2a2a] border border-white/[0.08] rounded-2xl p-3.5 space-y-2.5">
        <View className="flex-row flex-wrap items-center justify-between gap-2">
          <View className="flex-row items-center gap-1.5">
            <Clock className="w-3.5 h-3.5 text-emerald-400" />
            <Text className="text-xs font-semibold text-[#ececec]">Quick Activity Pulse (or just tell Pacteus in Chat)</Text>
          </View>
          <View className="flex-row items-center gap-1">
            {([15, 30, 60] as const).map((m) => (
              <Pressable
                key={m}
                onPress={() => setPulseMinutes(m)}
                className={`px-2 py-0.5 rounded-md border ${
                  pulseMinutes === m ? "bg-white/15 border-white/25" : "bg-transparent border-white/[0.08]"
                }`}
              >
                <Text className="text-[11px] text-[#d4d4d4]">{m}m</Text>
              </Pressable>
            ))}
          </View>
        </View>
        <View className="flex-row flex-wrap items-center gap-2">
          <TextInput
            value={pulseTitle}
            onChangeText={setPulseTitle}
            placeholder="e.g., Worked on backend API or Got distracted on YouTube..."
            placeholderTextColor="#71717a"
            className="flex-1 min-w-[200px] bg-[#1e1e1e] border border-white/10 rounded-xl px-3 py-2 text-xs text-[#ececec]"
          />
          <Pressable
            onPress={() => void submitPulse("on_goal")}
            disabled={pulseBusy || !pulseTitle.trim()}
            className="px-3.5 py-2 rounded-xl bg-emerald-500 flex-row items-center gap-1.5"
          >
            <TrendingUp className="w-3.5 h-3.5 text-[#09090b]" />
            <Text className="text-xs font-semibold text-[#09090b]">Log On-Goal ↑</Text>
          </Pressable>
          <Pressable
            onPress={() => void submitPulse("off_track")}
            disabled={pulseBusy || !pulseTitle.trim()}
            className="px-3.5 py-2 rounded-xl bg-rose-500/15 border border-rose-500/35 flex-row items-center gap-1.5"
          >
            <AlertTriangle className="w-3.5 h-3.5 text-rose-300" />
            <Text className="text-xs font-semibold text-rose-200">Log Drift ┄</Text>
          </Pressable>
        </View>
      </View>

      {/* Interactive SVG Final Goals & Subgoal Node-Link Graph */}
      <View className="bg-[#252525] border border-white/[0.08] rounded-2xl p-4 space-y-3">
        <View className="flex-row flex-wrap items-center justify-between gap-2">
          <View className="flex-row items-center gap-2">
            <Compass className="w-4 h-4 text-sky-400" />
            <Text className="text-sm font-semibold text-[#ececec]">
              {viewMode === "individual" && focusedGoalObj
                ? `${focusedGoalObj.title} — Subgoal Graph`
                : "Final Goals & Subgoal Node Graph"}
            </Text>
          </View>
          <View className="flex-row items-center gap-3">
            <View className="flex-row items-center gap-1">
              <View className="w-2.5 h-2.5 rounded-full bg-emerald-400" />
              <Text className="text-[10px] text-[#a1a1aa]">Verified</Text>
            </View>
            <View className="flex-row items-center gap-1">
              <View className="w-2.5 h-2.5 rounded-full border border-sky-400 bg-[#1f1f23]" />
              <Text className="text-[10px] text-[#a1a1aa]">In Progress</Text>
            </View>
            <View className="flex-row items-center gap-1">
              <View className="w-2.5 h-2.5 rounded-full border border-dashed border-[#71717a]" />
              <Text className="text-[10px] text-[#a1a1aa]">Pending</Text>
            </View>
          </View>
        </View>

        {visibleGoals.length === 0 ? (
          <View className="border border-dashed border-white/10 rounded-xl p-6 items-center">
            <Text className="text-xs text-[#8e8e8e]">
              {goals.length === 0
                ? "No final goals yet. Create a goal in Goals & Roadmaps or tell Pacteus in Chat."
                : "All goals are filtered out. Tap any goal chip above to display it."}
            </Text>
          </View>
        ) : (
          <>
            <GoalNodeGraph
              goals={visibleGoals}
              focusedGoalId={viewMode === "individual" ? focusedGoalId : null}
              activeSubgoalId={activeSubgoal?.subgoal.id ?? null}
              onFocusGoal={(gid) => focusSingleGoal(gid)}
              onSelectSubgoal={(gid, sg) => {
                setActiveSubgoal((prev) => (prev?.subgoal.id === sg.id ? null : { goalId: gid, subgoal: sg }));
              }}
            />

            {/* Interactive Subgoal Node Action Drawer */}
            {activeSubgoal && (
              <View className="bg-[#1b1f24] border border-sky-400/30 rounded-xl p-3 space-y-2.5">
                <View className="flex-row items-center justify-between">
                  <View className="flex-row items-center gap-2">
                    <CheckCircle2 className="w-4 h-4 text-sky-400" />
                    <Text className="text-xs font-semibold text-[#ececec]">
                      Subgoal Node: {activeSubgoal.subgoal.title}
                    </Text>
                  </View>
                  <Pressable onPress={() => setActiveSubgoal(null)}>
                    <X className="w-4 h-4 text-[#8e8e8e]" />
                  </Pressable>
                </View>
                <View className="flex-row flex-wrap gap-2">
                  <Pressable
                    onPress={() => void updateSubgoalStatus(activeSubgoal.subgoal.id, "verified_complete")}
                    className="px-3 py-1.5 rounded-lg bg-emerald-500 flex-row items-center gap-1"
                  >
                    <Check className="w-3 h-3 text-[#09090b]" />
                    <Text className="text-xs font-semibold text-[#09090b]">Verify Complete</Text>
                  </Pressable>
                  <Pressable
                    onPress={() => void updateSubgoalStatus(activeSubgoal.subgoal.id, "probable_complete")}
                    className="px-3 py-1.5 rounded-lg bg-sky-500/15 border border-sky-400/40"
                  >
                    <Text className="text-xs font-medium text-sky-200">Mark In Progress</Text>
                  </Pressable>
                  <Pressable
                    onPress={() => void updateSubgoalStatus(activeSubgoal.subgoal.id, "unverified")}
                    className="px-3 py-1.5 rounded-lg bg-white/[0.06] border border-white/10"
                  >
                    <Text className="text-xs text-[#b4b4b4]">Reset Pending</Text>
                  </Pressable>
                  <Pressable
                    onPress={() => {
                      const sgTitle = activeSubgoal.subgoal.title;
                      const gId = activeSubgoal.goalId;
                      setActiveSubgoal(null);
                      void submitPulse("on_goal", `Worked on subgoal: ${sgTitle}`, gId);
                    }}
                    className="px-3 py-1.5 rounded-lg bg-emerald-500/15 border border-emerald-400/40 flex-row items-center gap-1"
                  >
                    <TrendingUp className="w-3 h-3 text-emerald-300" />
                    <Text className="text-xs font-medium text-emerald-200">+ Log {pulseMinutes}m Progress ↑</Text>
                  </Pressable>
                </View>
              </View>
            )}

            {/* Inline Add Subgoal Node Bar */}
            {activeGoalForAdd && (
              <View className="flex-row flex-wrap items-center gap-2 pt-1 border-t border-white/[0.06]">
                <View className="flex-row items-center gap-1.5">
                  <View className="w-2 h-2 rounded-full" style={{ backgroundColor: activeGoalForAdd.color }} />
                  <Text className="text-[11px] text-[#8e8e8e]">Add node to "{truncateLabel(activeGoalForAdd.title, 22)}":</Text>
                </View>
                <TextInput
                  value={newSubgoalTitle}
                  onChangeText={setNewSubgoalTitle}
                  placeholder="New subgoal node..."
                  placeholderTextColor="#71717a"
                  className="flex-1 min-w-[160px] bg-[#1e1e1e] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec]"
                />
                <Pressable
                  onPress={() => void addSubgoalNode()}
                  className="px-3 py-1.5 rounded-lg bg-white/[0.08] flex-row items-center gap-1"
                >
                  <Plus className="w-3.5 h-3.5 text-[#ececec]" />
                  <Text className="text-xs font-medium text-[#ececec]">Add Node</Text>
                </Pressable>
              </View>
            )}
          </>
        )}
      </View>

      {loading && <Text className="text-[11px] text-[#71717a]">Syncing trajectory...</Text>}
    </View>
  );
}
