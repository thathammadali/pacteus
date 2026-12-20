import React, { useEffect, useMemo, useState } from "react";
import { ScrollView } from "react-native";
import Svg, { Circle, G, Line, Text as SvgText } from "react-native-svg";
import { apiFetch, getCached } from "@pacteus/api";
import { Pressable, Text, TextInput, View } from "../ui";
import {
  AlertTriangle,
  BookOpen,
  Brain,
  Check,
  CheckCircle2,
  Clock,
  Plus,
  RefreshCw,
  Sparkles,
  TrendingUp,
  X,
} from "../ui/icons";

interface DecisionItem {
  id: string;
  title: string;
  context: string;
  alternatives: string[];
  reasoning: string;
  expected_outcome?: string | null;
  actual_outcome?: string | null;
  outcome_polarity?: "positive" | "negative" | "mixed" | null;
  lessons_learned?: string | null;
  wisdom_delta?: number | null;
  outcome_recorded_at?: string | null;
  decided_at: string;
}

interface ImpactPoint {
  id: string;
  title: string;
  polarity: "positive" | "negative" | "mixed";
  delta: number;
  cumulative: number;
  date: string;
}

interface DecisionAnalytics {
  total: number;
  positive: number;
  negative: number;
  mixed: number;
  pending: number;
  positive_rate_pct: number;
  lessons_count: number;
  wisdom_score: number;
  impact_series: ImpactPoint[];
}

function formatDate(iso?: string | null): string {
  if (!iso) return "";
  try {
    const d = new Date(iso);
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  } catch {
    return iso.slice(0, 10);
  }
}

/** Pure React Native SVG Donut Ring showing Positive / Mixed / Negative / Pending decisions */
function OutcomeDonut({ analytics }: { analytics: DecisionAnalytics }) {
  const size = 112;
  const stroke = 11;
  const r = (size - stroke) / 2;
  const circ = 2 * Math.PI * r;
  const total = Math.max(1, analytics.total);

  const segments = [
    { key: "positive", count: analytics.positive, color: "#10b981", label: "Positive" },
    { key: "mixed", count: analytics.mixed, color: "#38bdf8", label: "Mixed" },
    { key: "negative", count: analytics.negative, color: "#f43f5e", label: "Negative" },
    { key: "pending", count: analytics.pending, color: "#52525b", label: "Pending" },
  ];

  let accFrac = 0;
  const arcs = segments
    .filter((s) => s.count > 0)
    .map((s) => {
      const frac = s.count / total;
      const startDeg = -90 + accFrac * 360;
      accFrac += frac;
      return {
        ...s,
        dash: `${Math.max(2, frac * circ - 2)} ${circ}`,
        rotation: startDeg,
      };
    });

  return (
    <View className="flex-row items-center gap-4">
      <View style={{ width: size, height: size, alignItems: "center", justifyContent: "center" }}>
        <Svg width={size} height={size}>
          <Circle cx={size / 2} cy={size / 2} r={r} stroke="rgba(255,255,255,0.07)" strokeWidth={stroke} fill="none" />
          {arcs.map((a) => (
            <Circle
              key={a.key}
              cx={size / 2}
              cy={size / 2}
              r={r}
              stroke={a.color}
              strokeWidth={stroke}
              strokeDasharray={a.dash}
              strokeLinecap="round"
              fill="none"
              rotation={a.rotation}
              origin={`${size / 2}, ${size / 2}`}
            />
          ))}
        </Svg>
        <View style={{ position: "absolute", alignItems: "center" }}>
          <Text className="text-base font-bold text-[#ececec]">{analytics.positive_rate_pct}%</Text>
          <Text className="text-[9px] text-[#8e8e8e]">Positive</Text>
        </View>
      </View>

      <View className="space-y-1.5 flex-1">
        {segments.map((s) => (
          <View key={s.key} className="flex-row items-center justify-between gap-3">
            <View className="flex-row items-center gap-2">
              <View className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: s.color }} />
              <Text className="text-xs text-[#cccccc]">{s.label}</Text>
            </View>
            <Text className="text-xs font-semibold text-[#ececec]">{s.count}</Text>
          </View>
        ))}
      </View>
    </View>
  );
}

/** Pure React Native SVG Sparkline of Cumulative Wisdom Impact from Decisions */
function WisdomImpactSparkline({ series }: { series: ImpactPoint[] }) {
  const W = 320;
  const H = 112;
  const padL = 24;
  const padR = 16;
  const padT = 18;
  const padB = 22;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  if (!series.length) {
    return (
      <View className="h-[112px] items-center justify-center border border-dashed border-white/10 rounded-xl px-4">
        <Text className="text-xs text-[#71717a] text-center">
          Record outcomes on your decisions to see your Wisdom Core impact curve here.
        </Text>
      </View>
    );
  }

  const vals = series.map((s) => s.cumulative);
  const minV = Math.min(0, ...vals) - 1;
  const maxV = Math.max(2, ...vals) + 1;
  const span = Math.max(1, maxV - minV);
  const stepX = series.length > 1 ? plotW / (series.length - 1) : 0;

  const pts = series.map((s, i) => ({
    ...s,
    x: series.length === 1 ? padL + plotW / 2 : padL + i * stepX,
    y: padT + plotH - ((s.cumulative - minV) / span) * plotH,
  }));
  const zeroY = padT + plotH - ((0 - minV) / span) * plotH;

  return (
    <ScrollView horizontal showsHorizontalScrollIndicator={false}>
      <Svg width={W} height={H}>
        <Line x1={padL} y1={zeroY} x2={W - padR} y2={zeroY} stroke="rgba(255,255,255,0.12)" strokeWidth={1} strokeDasharray="3,3" />
        <SvgText x={4} y={zeroY + 3} fill="#71717a" fontSize={9}>
          0
        </SvgText>

        {pts.map((p, i) => {
          if (i === 0) return null;
          const prev = pts[i - 1];
          const col = p.polarity === "positive" ? "#10b981" : p.polarity === "negative" ? "#f43f5e" : "#38bdf8";
          return (
            <Line
              key={`seg-${p.id}-${i}`}
              x1={prev.x}
              y1={prev.y}
              x2={p.x}
              y2={p.y}
              stroke={col}
              strokeWidth={2.5}
              strokeDasharray={p.polarity === "negative" ? "4,4" : undefined}
              strokeLinecap="round"
            />
          );
        })}

        {pts.map((p, i) => {
          const col = p.polarity === "positive" ? "#10b981" : p.polarity === "negative" ? "#f43f5e" : "#38bdf8";
          return (
            <G key={`pt-${p.id}-${i}`}>
              <Circle cx={p.x} cy={p.y} r={4.5} fill={col} stroke="#1f1f23" strokeWidth={1.5} />
              <SvgText x={p.x} y={H - 5} fill="#71717a" fontSize={9} textAnchor="middle">
                {p.date}
              </SvgText>
            </G>
          );
        })}
      </Svg>
    </ScrollView>
  );
}

export function DecisionJournalView({ refreshTick = 0 }: { refreshTick?: number }) {
  const [decisions, setDecisions] = useState<DecisionItem[]>(() => getCached<DecisionItem[]>("/api/v1/history/decisions") || []);
  const [analytics, setAnalytics] = useState<DecisionAnalytics | null>(
    () => getCached<DecisionAnalytics>("/api/v1/history/decisions/analytics") ?? null
  );
  const [filter, setFilter] = useState<"all" | "pending" | "positive" | "mixed" | "negative">("all");
  const [loading, setLoading] = useState(false);

  // New Decision Composer
  const [showCreate, setShowCreate] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [newContext, setNewContext] = useState("");
  const [newAlternatives, setNewAlternatives] = useState("");
  const [newReasoning, setNewReasoning] = useState("");
  const [newExpected, setNewExpected] = useState("");
  const [creating, setCreating] = useState(false);

  // Inline Outcome Editor
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editPolarity, setEditPolarity] = useState<"positive" | "mixed" | "negative">("positive");
  const [editOutcome, setEditOutcome] = useState("");
  const [editLessons, setEditLessons] = useState("");
  const [savingOutcome, setSavingOutcome] = useState(false);
  const [lastFeedback, setLastFeedback] = useState<string | null>(null);

  async function load() {
    setLoading(true);
    try {
      const [rows, stats] = await Promise.all([
        apiFetch<DecisionItem[]>("/api/v1/history/decisions"),
        apiFetch<DecisionAnalytics>("/api/v1/history/decisions/analytics"),
      ]);
      setDecisions(rows);
      setAnalytics(stats);
    } catch {
      // keep cached
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
  }, [refreshTick]);

  async function createDecision() {
    if (!newTitle.trim() || !newReasoning.trim()) return;
    setCreating(true);
    try {
      const alts = newAlternatives
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      await apiFetch("/api/v1/history/decisions", {
        method: "POST",
        body: JSON.stringify({
          title: newTitle.trim(),
          context: newContext.trim() || newTitle.trim(),
          alternatives: alts,
          reasoning: newReasoning.trim(),
          expected_outcome: newExpected.trim() || null,
        }),
      });
      setNewTitle("");
      setNewContext("");
      setNewAlternatives("");
      setNewReasoning("");
      setNewExpected("");
      setShowCreate(false);
      await load();
    } finally {
      setCreating(false);
    }
  }

  function openOutcomeEditor(d: DecisionItem) {
    setEditingId(d.id);
    setEditPolarity(d.outcome_polarity || "positive");
    setEditOutcome(d.actual_outcome || "");
    setEditLessons(d.lessons_learned || "");
    setLastFeedback(null);
  }

  async function saveOutcome(decisionId: string) {
    if (!editOutcome.trim()) return;
    setSavingOutcome(true);
    try {
      const res = await apiFetch<{ wisdom_delta?: number | null; wisdom_score?: number }>(
        `/api/v1/history/decisions/${decisionId}/outcome`,
        {
          method: "PATCH",
          body: JSON.stringify({
            actual_outcome: editOutcome.trim(),
            lessons_learned: editLessons.trim() || null,
            outcome_polarity: editPolarity,
          }),
        }
      );
      setEditingId(null);
      if (typeof res.wisdom_delta === "number") {
        const sign = res.wisdom_delta >= 0 ? "+" : "";
        setLastFeedback(`Outcome saved · Wisdom Core updated (${sign}${res.wisdom_delta} → ${res.wisdom_score ?? ""})`);
      }
      await load();
    } finally {
      setSavingOutcome(false);
    }
  }

  const filtered = useMemo(() => {
    return decisions.filter((d) => {
      if (filter === "all") return true;
      if (filter === "pending") return !d.actual_outcome;
      if (filter === "positive") return d.outcome_polarity === "positive";
      if (filter === "negative") return d.outcome_polarity === "negative";
      if (filter === "mixed") return d.outcome_polarity === "mixed" || (Boolean(d.actual_outcome) && !d.outcome_polarity);
      return true;
    });
  }, [decisions, filter]);

  const wisdomPreviewHint = useMemo(() => {
    if (editPolarity === "positive") return "Smart Wisdom Rule: Positive outcome → Wisdom +moderate";
    if (editPolarity === "negative") {
      return editLessons.trim()
        ? "Smart Wisdom Rule: Negative + Lessons Learned → Wisdom -tiny (reflection cushions drop)"
        : "Smart Wisdom Rule: Negative without lessons → Wisdom -minor (add lessons to soften hit)";
    }
    return "Smart Wisdom Rule: Mixed outcome & reflection → Wisdom +tiny";
  }, [editPolarity, editLessons]);

  return (
    <View className="space-y-5">
      {/* Header Row */}
      <View className="flex-row flex-wrap items-center justify-between gap-3">
        <View className="flex-row items-center gap-2.5">
          <View className="w-9 h-9 rounded-xl bg-indigo-500/15 border border-indigo-400/30 items-center justify-center">
            <BookOpen className="w-5 h-5 text-indigo-400" />
          </View>
          <View>
            <Text className="text-lg font-semibold text-[#ececec]">Decision Journal</Text>
            <Text className="text-xs text-[#8e8e8e]">
              Track expected vs actual outcomes, lessons learned & live Wisdom Core shifts
            </Text>
          </View>
        </View>

        <View className="flex-row items-center gap-2">
          <Pressable
            onPress={() => setShowCreate((v) => !v)}
            className="px-3.5 py-2 rounded-xl bg-emerald-500 flex-row items-center gap-1.5"
          >
            <Plus className="w-3.5 h-3.5 text-[#09090b]" />
            <Text className="text-xs font-semibold text-[#09090b]">
              {showCreate ? "Close Form" : "Log Decision"}
            </Text>
          </Pressable>
          <Pressable
            onPress={() => void load()}
            className="px-2.5 py-2 rounded-xl bg-[#2a2a2a] border border-white/[0.08]"
          >
            <RefreshCw className="w-3.5 h-3.5 text-[#a3a3a3]" />
          </Pressable>
        </View>
      </View>

      {lastFeedback && (
        <View className="bg-indigo-500/15 border border-indigo-400/35 rounded-xl px-3.5 py-2.5 flex-row items-center justify-between gap-2">
          <View className="flex-row items-center gap-2 flex-1">
            <Brain className="w-4 h-4 text-indigo-300" />
            <Text className="text-xs font-medium text-indigo-200">{lastFeedback}</Text>
          </View>
          <Pressable onPress={() => setLastFeedback(null)}>
            <X className="w-3.5 h-3.5 text-indigo-300" />
          </Pressable>
        </View>
      )}

      {/* KPI Strip */}
      {analytics && (
        <View className="flex-row flex-wrap gap-3">
          <View className="flex-1 min-w-[135px] bg-[#2a2a2a] border border-white/[0.08] rounded-xl p-3.5">
            <Text className="text-[11px] text-[#8e8e8e] uppercase tracking-wider">Wisdom Core</Text>
            <View className="flex-row items-baseline gap-1.5 mt-1">
              <Text className="text-2xl font-bold text-indigo-300">
                {analytics.wisdom_score >= 0 ? `+${analytics.wisdom_score}` : analytics.wisdom_score}
              </Text>
            </View>
            <Text className="text-[11px] text-[#a3a3a3] mt-0.5">Updated by outcomes</Text>
          </View>

          <View className="flex-1 min-w-[135px] bg-[#2a2a2a] border border-white/[0.08] rounded-xl p-3.5">
            <Text className="text-[11px] text-[#8e8e8e] uppercase tracking-wider">Positive Rate</Text>
            <View className="flex-row items-baseline gap-1.5 mt-1">
              <Text className="text-2xl font-bold text-emerald-300">{analytics.positive_rate_pct}%</Text>
            </View>
            <Text className="text-[11px] text-[#a3a3a3] mt-0.5">
              {analytics.positive} positive · {analytics.negative} negative
            </Text>
          </View>

          <View className="flex-1 min-w-[135px] bg-[#2a2a2a] border border-white/[0.08] rounded-xl p-3.5">
            <Text className="text-[11px] text-[#8e8e8e] uppercase tracking-wider">Lessons Captured</Text>
            <View className="flex-row items-baseline gap-1.5 mt-1">
              <Text className="text-2xl font-bold text-sky-300">{analytics.lessons_count}</Text>
              <Text className="text-xs text-[#8e8e8e]">/ {analytics.total}</Text>
            </View>
            <Text className="text-[11px] text-[#a3a3a3] mt-0.5">Reflections saved</Text>
          </View>

          <View className="flex-1 min-w-[135px] bg-[#2a2a2a] border border-white/[0.08] rounded-xl p-3.5">
            <Text className="text-[11px] text-[#8e8e8e] uppercase tracking-wider">Pending Outcomes</Text>
            <View className="flex-row items-baseline gap-1.5 mt-1">
              <Text className="text-2xl font-bold text-[#ececec]">{analytics.pending}</Text>
            </View>
            <Text className="text-[11px] text-[#a3a3a3] mt-0.5">Awaiting review</Text>
          </View>
        </View>
      )}

      {/* Visual Analytics Panel: Donut + Wisdom Impact Sparkline */}
      {analytics && (
        <View className="flex-row flex-wrap gap-3">
          <View className="flex-1 min-w-[260px] bg-[#252525] border border-white/[0.08] rounded-2xl p-4 space-y-2.5">
            <Text className="text-xs font-semibold text-[#ececec]">Outcome Distribution</Text>
            <OutcomeDonut analytics={analytics} />
          </View>
          <View className="flex-1 min-w-[280px] bg-[#252525] border border-white/[0.08] rounded-2xl p-4 space-y-2.5">
            <View className="flex-row items-center justify-between">
              <Text className="text-xs font-semibold text-[#ececec]">Wisdom Impact Trend</Text>
              <Text className="text-[10px] text-[#8e8e8e]">Cumulative delta</Text>
            </View>
            <WisdomImpactSparkline series={analytics.impact_series} />
          </View>
        </View>
      )}

      {/* Log New Decision Form */}
      {showCreate && (
        <View className="bg-[#252525] border border-emerald-500/30 rounded-2xl p-4 space-y-3">
          <Text className="text-sm font-semibold text-[#ececec]">Log a New Decision</Text>
          <TextInput
            value={newTitle}
            onChangeText={setNewTitle}
            placeholder="Decision title (e.g., Use pgvector + FastEmbed instead of external vector SaaS)"
            placeholderTextColor="#71717a"
            className="bg-[#1e1e1e] border border-white/10 rounded-xl px-3 py-2 text-xs text-[#ececec]"
          />
          <TextInput
            value={newContext}
            onChangeText={setNewContext}
            placeholder="Context / situation..."
            placeholderTextColor="#71717a"
            className="bg-[#1e1e1e] border border-white/10 rounded-xl px-3 py-2 text-xs text-[#ececec]"
          />
          <TextInput
            value={newAlternatives}
            onChangeText={setNewAlternatives}
            placeholder="Alternatives considered (comma-separated)..."
            placeholderTextColor="#71717a"
            className="bg-[#1e1e1e] border border-white/10 rounded-xl px-3 py-2 text-xs text-[#ececec]"
          />
          <TextInput
            value={newReasoning}
            onChangeText={setNewReasoning}
            placeholder="Why you chose this path (reasoning)..."
            placeholderTextColor="#71717a"
            multiline
            className="bg-[#1e1e1e] border border-white/10 rounded-xl px-3 py-2 text-xs text-[#ececec] min-h-[60px]"
          />
          <TextInput
            value={newExpected}
            onChangeText={setNewExpected}
            placeholder="Expected outcome..."
            placeholderTextColor="#71717a"
            className="bg-[#1e1e1e] border border-white/10 rounded-xl px-3 py-2 text-xs text-[#ececec]"
          />
          <View className="flex-row items-center gap-2">
            <Pressable
              onPress={() => void createDecision()}
              disabled={creating || !newTitle.trim() || !newReasoning.trim()}
              className="px-4 py-2 rounded-xl bg-emerald-500"
            >
              <Text className="text-xs font-semibold text-[#09090b]">
                {creating ? "Saving..." : "Save Decision"}
              </Text>
            </Pressable>
            <Pressable
              onPress={() => setShowCreate(false)}
              className="px-3.5 py-2 rounded-xl bg-white/[0.06]"
            >
              <Text className="text-xs text-[#a1a1aa]">Cancel</Text>
            </Pressable>
          </View>
        </View>
      )}

      {/* Filter Pills */}
      <ScrollView horizontal showsHorizontalScrollIndicator={false}>
        <View className="flex-row items-center gap-2">
          {(
            [
              { key: "all", label: `All (${decisions.length})` },
              { key: "pending", label: `Pending (${analytics?.pending ?? 0})` },
              { key: "positive", label: `Positive (${analytics?.positive ?? 0})` },
              { key: "mixed", label: `Mixed (${analytics?.mixed ?? 0})` },
              { key: "negative", label: `Negative (${analytics?.negative ?? 0})` },
            ] as const
          ).map((tab) => {
            const active = filter === tab.key;
            return (
              <Pressable
                key={tab.key}
                onPress={() => setFilter(tab.key)}
                className={`px-3 py-1.5 rounded-full border ${
                  active ? "bg-indigo-500/20 border-indigo-400/50" : "bg-[#2a2a2a] border-white/[0.08]"
                }`}
              >
                <Text className={`text-xs font-medium ${active ? "text-indigo-200" : "text-[#a1a1aa]"}`}>
                  {tab.label}
                </Text>
              </Pressable>
            );
          })}
        </View>
      </ScrollView>

      {/* Decision Cards List */}
      {filtered.length === 0 ? (
        <View className="bg-[#252525] border border-dashed border-white/10 rounded-2xl p-6 items-center">
          <Text className="text-xs text-[#8e8e8e]">
            {decisions.length === 0
              ? "No decisions logged yet. Click 'Log Decision' above or mention a decision in Chat."
              : "No decisions match this filter."}
          </Text>
        </View>
      ) : (
        <View className="space-y-3">
          {filtered.map((d) => {
            const isEditing = editingId === d.id;
            const pol = d.outcome_polarity;
            const polColor =
              pol === "positive" ? "#10b981" : pol === "negative" ? "#f43f5e" : pol === "mixed" ? "#38bdf8" : "#71717a";
            const polLabel =
              pol === "positive" ? "Positive" : pol === "negative" ? "Negative" : pol === "mixed" ? "Mixed" : "Pending Outcome";

            return (
              <View
                key={d.id}
                className="bg-[#252525] border border-white/[0.08] rounded-2xl p-4 space-y-3"
              >
                {/* Card Top Row */}
                <View className="flex-row flex-wrap items-start justify-between gap-2">
                  <View className="flex-1 min-w-[200px] space-y-1">
                    <View className="flex-row flex-wrap items-center gap-2">
                      <Text className="text-sm font-semibold text-[#ececec]">{d.title}</Text>
                      <View
                        className="px-2 py-0.5 rounded-full border"
                        style={{ backgroundColor: `${polColor}1c`, borderColor: `${polColor}55` }}
                      >
                        <Text className="text-[10px] font-semibold" style={{ color: polColor }}>
                          {polLabel}
                        </Text>
                      </View>
                      {typeof d.wisdom_delta === "number" && (
                        <View className="px-2 py-0.5 rounded-full bg-indigo-500/15 border border-indigo-400/35">
                          <Text className="text-[10px] font-semibold text-indigo-200">
                            Wisdom {d.wisdom_delta >= 0 ? `+${d.wisdom_delta}` : d.wisdom_delta}
                          </Text>
                        </View>
                      )}
                    </View>
                    <Text className="text-[11px] text-[#71717a]">Decided {formatDate(d.decided_at)}</Text>
                  </View>

                  <Pressable
                    onPress={() => (isEditing ? setEditingId(null) : openOutcomeEditor(d))}
                    className="px-3 py-1.5 rounded-lg bg-white/[0.07] border border-white/10"
                  >
                    <Text className="text-xs font-medium text-[#ececec]">
                      {isEditing ? "Close" : d.actual_outcome ? "Edit Outcome" : "Record Outcome"}
                    </Text>
                  </Pressable>
                </View>

                {/* Context, Reasoning & Alternatives */}
                <View className="space-y-1.5">
                  {d.context && d.context !== d.title && (
                    <Text className="text-xs text-[#a3a3a3]">
                      <Text className="font-semibold text-[#cccccc]">Context: </Text>
                      {d.context}
                    </Text>
                  )}
                  <Text className="text-xs text-[#b4b4b4]">
                    <Text className="font-semibold text-[#cccccc]">Reasoning: </Text>
                    {d.reasoning}
                  </Text>
                  {Array.isArray(d.alternatives) && d.alternatives.length > 0 && (
                    <View className="flex-row flex-wrap items-center gap-1.5 pt-0.5">
                      <Text className="text-[11px] text-[#8e8e8e]">Alternatives:</Text>
                      {d.alternatives.map((alt, idx) => (
                        <View key={`${d.id}-alt-${idx}`} className="px-2 py-0.5 rounded-md bg-white/[0.06]">
                          <Text className="text-[11px] text-[#d4d4d8]">{alt}</Text>
                        </View>
                      ))}
                    </View>
                  )}
                </View>

                {/* Expected vs Actual Outcome Comparison */}
                {(d.expected_outcome || d.actual_outcome) && (
                  <View className="flex-row flex-wrap gap-2.5">
                    {d.expected_outcome && (
                      <View className="flex-1 min-w-[180px] bg-[#1e1e1e] border border-white/[0.07] rounded-xl p-3 space-y-1">
                        <View className="flex-row items-center gap-1.5">
                          <Clock className="w-3 h-3 text-[#8e8e8e]" />
                          <Text className="text-[10px] uppercase tracking-wider text-[#8e8e8e] font-semibold">
                            Expected Outcome
                          </Text>
                        </View>
                        <Text className="text-xs text-[#d4d4d8]">{d.expected_outcome}</Text>
                      </View>
                    )}
                    {d.actual_outcome && (
                      <View
                        className="flex-1 min-w-[180px] rounded-xl p-3 space-y-1 border"
                        style={{ backgroundColor: `${polColor}12`, borderColor: `${polColor}40` }}
                      >
                        <View className="flex-row items-center gap-1.5">
                          {pol === "negative" ? (
                            <AlertTriangle className="w-3 h-3 text-rose-400" />
                          ) : (
                            <CheckCircle2 className="w-3 h-3 text-emerald-400" />
                          )}
                          <Text className="text-[10px] uppercase tracking-wider font-semibold" style={{ color: polColor }}>
                            Actual Outcome ({polLabel})
                          </Text>
                        </View>
                        <Text className="text-xs text-[#ececec]">{d.actual_outcome}</Text>
                      </View>
                    )}
                  </View>
                )}

                {/* Lessons Learned Callout */}
                {d.lessons_learned && (
                  <View className="bg-indigo-500/10 border border-indigo-400/25 rounded-xl p-3 flex-row items-start gap-2">
                    <Sparkles className="w-3.5 h-3.5 text-indigo-300 mt-0.5" />
                    <View className="flex-1">
                      <Text className="text-[10px] uppercase tracking-wider text-indigo-300 font-semibold">
                        Lessons Learned
                      </Text>
                      <Text className="text-xs text-[#e5e5e5] mt-0.5">{d.lessons_learned}</Text>
                    </View>
                  </View>
                )}

                {/* Inline Outcome & Wisdom Polarity Editor */}
                {isEditing && (
                  <View className="bg-[#1b1f24] border border-indigo-400/35 rounded-xl p-3.5 space-y-3">
                    <Text className="text-xs font-semibold text-[#ececec]">
                      Was the actual outcome Positive, Mixed, or Negative?
                    </Text>
                    <View className="flex-row flex-wrap gap-2">
                      {(
                        [
                          { key: "positive", label: "Positive ✓", color: "#10b981" },
                          { key: "mixed", label: "Mixed ≈", color: "#38bdf8" },
                          { key: "negative", label: "Negative ✕", color: "#f43f5e" },
                        ] as const
                      ).map((opt) => {
                        const active = editPolarity === opt.key;
                        return (
                          <Pressable
                            key={opt.key}
                            onPress={() => setEditPolarity(opt.key)}
                            className="px-3.5 py-1.5 rounded-lg border"
                            style={{
                              backgroundColor: active ? `${opt.color}28` : "#242427",
                              borderColor: active ? opt.color : "rgba(255,255,255,0.1)",
                            }}
                          >
                            <Text
                              className="text-xs font-semibold"
                              style={{ color: active ? opt.color : "#a1a1aa" }}
                            >
                              {opt.label}
                            </Text>
                          </Pressable>
                        );
                      })}
                    </View>

                    <TextInput
                      value={editOutcome}
                      onChangeText={setEditOutcome}
                      placeholder="What actually happened?"
                      placeholderTextColor="#71717a"
                      multiline
                      className="bg-[#1e1e1e] border border-white/10 rounded-xl px-3 py-2 text-xs text-[#ececec] min-h-[54px]"
                    />
                    <TextInput
                      value={editLessons}
                      onChangeText={setEditLessons}
                      placeholder="Lessons learned (recommended — cushions negative Wisdom impact)..."
                      placeholderTextColor="#71717a"
                      multiline
                      className="bg-[#1e1e1e] border border-white/10 rounded-xl px-3 py-2 text-xs text-[#ececec] min-h-[54px]"
                    />

                    <View className="flex-row items-center gap-1.5">
                      <TrendingUp className="w-3.5 h-3.5 text-indigo-300" />
                      <Text className="text-[11px] text-indigo-200">{wisdomPreviewHint}</Text>
                    </View>

                    <View className="flex-row items-center gap-2">
                      <Pressable
                        onPress={() => void saveOutcome(d.id)}
                        disabled={savingOutcome || !editOutcome.trim()}
                        className="px-4 py-2 rounded-xl bg-indigo-500 flex-row items-center gap-1.5"
                      >
                        <Check className="w-3.5 h-3.5 text-white" />
                        <Text className="text-xs font-semibold text-white">
                          {savingOutcome ? "Updating Wisdom..." : "Save Outcome & Update Wisdom"}
                        </Text>
                      </Pressable>
                      <Pressable
                        onPress={() => setEditingId(null)}
                        className="px-3 py-2 rounded-xl bg-white/[0.06]"
                      >
                        <Text className="text-xs text-[#a1a1aa]">Cancel</Text>
                      </Pressable>
                    </View>
                  </View>
                )}
              </View>
            );
          })}
        </View>
      )}

      {loading && <Text className="text-[11px] text-[#71717a]">Syncing decision journal...</Text>}
    </View>
  );
}
