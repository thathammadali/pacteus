"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  BookOpen,
  Brain,
  Briefcase,
  CalendarRange,
  Check,
  ChevronDown,
  ChevronRight,
  Compass,
  Copy,
  Feather,
  Loader2,
  Lock,
  MessageSquare,
  Plus,
  Scale,
  Send,
  Sparkles,
  Sun,
  Trash2,
  Upload,
  Wallet,
  X,
} from "lucide-react";
import { apiFetch, formatMinorMoney, getCached } from "@/lib/api";
import type {
  ChatMessage,
  ChatWorkTrace,
  CommandProposal,
  CompanionStateData,
  ConversationKind,
  InterventionSourceContext,
  LiveChatProgress,
  OnboardingState,
} from "./types";
import { PacteusMascot } from "./PacteusMascot";

interface ConversationItem {
  id: string;
  title: string;
  kind?: ConversationKind;
  daily_date?: string | null;
  is_protected?: boolean;
  is_locked?: boolean;
  updated_at: string;
}

type SpecializedKind = "planning" | "learning" | "working" | "reflection" | "custom";

const WORKSPACE_KINDS: {
  kind: SpecializedKind;
  label: string;
  shortLabel: string;
  description: string;
  placeholder: string;
}[] = [
  {
    kind: "planning",
    label: "Planning Chat",
    shortLabel: "Planning",
    description: "Schedules, deadlines, roadmaps, and trade-offs. Proactive reminders route to Daily Chat.",
    placeholder: "Plan tasks, deadlines, schedules, or review trade-offs...",
  },
  {
    kind: "learning",
    label: "Learning Chat",
    shortLabel: "Learning",
    description: "Study topics, skills, concepts, and practice. Follow-ups and nudges route to Daily Chat.",
    placeholder: "Explore a concept, study topic, or work through a skill...",
  },
  {
    kind: "working",
    label: "Working Chat",
    shortLabel: "Working",
    description: "Focused execution and problem-solving. Blockers and check-ins route to Daily Chat.",
    placeholder: "Work through tasks, blockers, drafts, or technical problems...",
  },
  {
    kind: "reflection",
    label: "Reflection Chat",
    shortLabel: "Reflection",
    description: "Personal reflections, lessons, and recovery check-ins. Follow-ups route to Daily Chat.",
    placeholder: "Reflect on what went well, lessons learned, or how you're feeling...",
  },
  {
    kind: "custom",
    label: "Custom Chat",
    shortLabel: "Custom",
    description: "Dedicated thread for any focused topic. Pacteus alerts remain centralized in Daily Chat.",
    placeholder: "Start a focused conversation on any topic...",
  },
];

function getWorkspaceMeta(kind?: string) {
  return WORKSPACE_KINDS.find((w) => w.kind === kind) || WORKSPACE_KINDS[4];
}

function WorkspaceIcon({ kind, className = "w-3.5 h-3.5" }: { kind?: string; className?: string }) {
  switch (kind) {
    case "daily":
      return <Sun className={className} />;
    case "onboarding":
      return <Lock className={className} />;
    case "planning":
      return <CalendarRange className={className} />;
    case "learning":
      return <BookOpen className={className} />;
    case "working":
      return <Briefcase className={className} />;
    case "reflection":
      return <Feather className={className} />;
    default:
      return <MessageSquare className={className} />;
  }
}

function formatMessageDateLabel(iso?: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const today = new Date();
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  const sameDay = (a: Date, b: Date) =>
    a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
  if (sameDay(d, today)) return "Today";
  if (sameDay(d, yesterday)) return "Yesterday";
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

interface DeleteImpact {
  conversation_id: string;
  title: string;
  messages: number;
  pending_proposals: number;
  linked_records: Record<string, number>;
  total_linked_records: number;
}

const IMPACT_LABELS: { key: string; singular: string; plural: string }[] = [
  { key: "memories", singular: "memory", plural: "memories" },
  { key: "personality_notes", singular: "personality note", plural: "personality notes" },
  { key: "tasks", singular: "task / commitment", plural: "tasks / commitments" },
  { key: "transactions", singular: "transaction", plural: "transactions" },
  { key: "financial_goals", singular: "financial goal", plural: "financial goals" },
  { key: "goals", singular: "goal", plural: "goals" },
  { key: "rules", singular: "constitution rule", plural: "constitution rules" },
  { key: "core_evidence", singular: "core evidence item", plural: "core evidence items" },
  { key: "moral_events", singular: "moral event", plural: "moral events" },
  { key: "decisions", singular: "decision record", plural: "decision records" },
  { key: "hall_records", singular: "Hall record", plural: "Hall records" },
  { key: "opportunities", singular: "opportunity", plural: "opportunities" },
  { key: "focus_sessions", singular: "focus session", plural: "focus sessions" },
  { key: "ongoing_items", singular: "ongoing item", plural: "ongoing items" },
  { key: "people", singular: "person", plural: "people" },
  { key: "organizations", singular: "organization", plural: "organizations" },
];

interface Props {
  refreshTick?: number;
  interventionNoticeTick?: number;
  liveProgress?: LiveChatProgress | null;
  companionState?: CompanionStateData | null;
  onDataChanged: () => void;
  isVisible?: boolean;
}

const CHAT_DRAFTS_STORAGE_KEY = "pacteus_chat_drafts_v1";
const LEGACY_CHAT_DRAFTS_STORAGE_KEY = "personal_os_chat_drafts_v1";

function readStoredDrafts(): Record<string, string> {
  if (typeof window === "undefined") return {};
  try {
    const raw =
      window.localStorage.getItem(CHAT_DRAFTS_STORAGE_KEY) ||
      window.localStorage.getItem(LEGACY_CHAT_DRAFTS_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const clean: Record<string, string> = {};
    for (const [k, v] of Object.entries(parsed)) {
      if (typeof v === "string" && v.length > 0) {
        clean[k] = v;
      }
    }
    return clean;
  } catch {
    return {};
  }
}

function writeStoredDrafts(next: Record<string, string>): void {
  if (typeof window === "undefined") return;
  try {
    if (Object.keys(next).length === 0) {
      window.localStorage.removeItem(CHAT_DRAFTS_STORAGE_KEY);
    } else {
      window.localStorage.setItem(CHAT_DRAFTS_STORAGE_KEY, JSON.stringify(next));
    }
  } catch {
    // ignore storage quota/availability errors
  }
}

const COMMAND_LABELS: Record<string, string> = {
  "profile.update": "Update Profile",
  "personality.add": "Save Personality Note",
  "tasks.create": "Create Task",
  "tasks.update": "Update Task Details",
  "tasks.move_quadrant": "Move Matrix Quadrant",
  "tasks.complete": "Complete Task",
  "tasks.cancel": "Cancel Task",
  "reminders.create": "Set Reminder",
  "reminders.update": "Update Reminder",
  "reminders.cancel": "Cancel Reminder",
  "commitments.create": "Log Commitment",
  "commitments.renegotiate": "Renegotiate Commitment",
  "finance.record_transaction": "Record Transaction",
  "finance.create_goal": "Create Financial Goal",
  "memory.add": "Save Memory",
  "goals.create": "Create Goal",
  "goals.update": "Update Goal Details",
  "goals.add_milestone": "Add Goal Milestone",
  "goals.update_milestone": "Update Milestone",
  "goals.update_status": "Update Goal Status",
  "constitution.propose_rule": "Propose Constitution Rule",
  "cores.record_evidence": "Adjust Core Score & Evidence",
  "cores.calibrate": "Calibrate Core Score",
  "history.add_moral_event": "Record Moral Event",
  "history.add_decision": "Log Decision Record",
  "history.record_decision_outcome": "Record Decision Outcome",
  "history.add_hall_record": "Add Hall Record",
  "focus.start": "Start Focus Session",
  "focus.end": "End Focus Session",
  "opportunities.create": "Save Opportunity",
  "opportunities.decide": "Decide Opportunity",
  "ongoing.upsert": "Save Ongoing Item",
  "ongoing.conclude": "Conclude Ongoing Item",
  "relationships.upsert_person": "Save Person & Relationship",
  "relationships.upsert_organization": "Save Organization",
  "os.close_app": "Close Application",
};

const MEMORY_TYPE_LABELS: Record<string, string> = {
  identity_preference: "Identity & Preferences",
  project: "Projects & Roles",
  behavior_note: "Behavioral Patterns",
  reflection: "Reflections & Lessons",
  person_org: "People & Organizations",
  event_decision: "Events & Decisions",
};

function summarizeProposal(p: CommandProposal): string {
  const a = p.arguments_json || {};
  if (p.command_type === "finance.record_transaction") {
    const minor = Number(a.amount_minor || 0);
    const curr = String(a.currency || "PKR");
    const kind = String(a.tx_type || "transaction");
    const cat = a.category ? ` · ${String(a.category)}` : "";
    return `${kind}: ${formatMinorMoney(minor, curr)}${cat}`;
  }
  if (p.command_type === "finance.create_goal") {
    const minor = Number(a.target_amount_minor || 0);
    const curr = String(a.currency || "PKR");
    return `${String(a.title || "Goal")} (${formatMinorMoney(minor, curr)})`;
  }
  if (p.command_type === "reminders.create" || p.command_type === "reminders.update") {
    const title = String(a.title || "Reminder");
    const rawWhen = a.remind_at ? String(a.remind_at) : null;
    let whenLabel = a.remind_at_phrase ? String(a.remind_at_phrase) : "";
    if (rawWhen) {
      const dt = new Date(rawWhen);
      if (!Number.isNaN(dt.getTime())) {
        whenLabel = dt.toLocaleString(undefined, {
          month: "short",
          day: "numeric",
          hour: "2-digit",
          minute: "2-digit",
        });
      }
    }
    return whenLabel ? `${title} · ${whenLabel}` : title;
  }
  if (p.command_type === "cores.calibrate") {
    const tgt = Number(a.target_score || 0);
    return `${String(a.core_slug || "core")} -> ${tgt > 0 ? "+" : ""}${tgt.toFixed(2)} (${String(a.reason || "")})`;
  }
  if (p.command_type === "profile.update" && a.updates && typeof a.updates === "object") {
    return Object.entries(a.updates as Record<string, unknown>)
      .map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join(", ") : String(v)}`)
      .join(" · ");
  }
  if (p.command_type === "ongoing.conclude") {
    return `${String(a.name || "Ongoing")} -> ${String(a.outcome || "concluded")}`;
  }
  if (p.command_type === "opportunities.decide") {
    return `${String(a.title || "Opportunity")} -> ${String(a.decision || "pursue")}`;
  }
  if (a.content) return String(a.content);
  if (a.target) return String(a.target);
  if (a.title) return String(a.title);
  if (a.name) {
    const detail = a.role_or_relation || a.role || a.category;
    return detail ? `${String(a.name)} (${String(detail)})` : String(a.name);
  }
  if (a.description) return String(a.description);
  if (a.statement) return String(a.statement);
  if (a.summary) return String(a.summary);
  return p.rationale || COMMAND_LABELS[p.command_type] || p.command_type;
}

function WorkTraceBlock({ trace }: { trace: ChatWorkTrace }) {
  const steps = Array.isArray(trace.steps) ? trace.steps : [];
  return (
    <details className="group mb-2">
      <summary className="list-none inline-flex items-center gap-1.5 text-xs text-[#b4b4b4] hover:text-[#ececec] cursor-pointer select-none">
        {trace.used_reasoning ? (
          <Brain className="w-3.5 h-3.5 text-[#b4b4b4] shrink-0" />
        ) : (
          <Sparkles className="w-3.5 h-3.5 text-[#b4b4b4] shrink-0" />
        )}
        <span>{trace.summary}</span>
        <ChevronRight className="w-3.5 h-3.5 transition-transform group-open:rotate-90" />
      </summary>
      <div className="mt-1.5 ml-1.5 pl-2.5 border-l border-white/10 space-y-1.5 text-[11px] text-[#b4b4b4]">
        {steps.map((st, idx) => (
          <div key={`${st.id}-${idx}`} className="flex items-start justify-between gap-3">
            <div className="flex items-start gap-1.5 min-w-0">
              {st.status === "running" ? (
                <Loader2 className="w-3 h-3 mt-0.5 text-[#ececec] animate-spin shrink-0" />
              ) : (
                <Check className="w-3 h-3 mt-0.5 text-emerald-400/85 shrink-0" />
              )}
              <span className="text-[#ececec] break-words">
                {st.label}
                {st.detail ? <span className="text-[#8e8e8e]"> · {st.detail}</span> : null}
              </span>
            </div>
            {st.duration_seconds != null && (
              <span className="text-[10px] text-[#8e8e8e] tabular-nums shrink-0">
                {st.duration_seconds.toFixed(1)}s
              </span>
            )}
          </div>
        ))}
        {trace.reasoning_text && (
          <details className="pt-1">
            <summary className="cursor-pointer text-[10.5px] text-[#8e8e8e] hover:text-[#ececec] select-none">
              Model reasoning notes
            </summary>
            <div className="mt-1 max-h-40 overflow-y-auto rounded bg-[#202123] border border-white/[0.08] p-2 text-[10.5px] leading-relaxed text-[#b4b4b4] whitespace-pre-wrap">
              {trace.reasoning_text}
            </div>
          </details>
        )}
      </div>
    </details>
  );
}

function renderInlineMarkdown(text: string): React.ReactNode {
  const tagRepl = (_m: string, kind: string, label: string) =>
    `\`${kind.charAt(0).toUpperCase()}${kind.slice(1).toLowerCase()} > ${label.trim().replace(/\s+/g, " ")}\``;
  const normalized = String(text || "")
    .replace(
      /`?\[\s*(Core|Rule|Memory|Task|Reminder|Goal|Person|Organization|Opportunity|Decision)\s*:\s*([^\]\n]+?)\s*\]`?/gi,
      tagRepl
    )
    .replace(
      /``\s*`\s*(Core|Rule|Memory|Task|Reminder|Goal|Person|Organization|Opportunity|Decision)\s*>\s*([^`\n]+?)\s*`\s*``/gi,
      tagRepl
    )
    .replace(
      /`+\s*(Core|Rule|Memory|Task|Reminder|Goal|Person|Organization|Opportunity|Decision)\s*>\s*([^`\n]+?)\s*`+/gi,
      tagRepl
    );
  const tokens = normalized.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g);
  return tokens.map((part, idx) => {
    if (part.startsWith("`") && part.endsWith("`") && part.length >= 2) {
      return (
        <code
          key={idx}
          className="px-1.5 py-0.5 mx-0.5 rounded bg-white/[0.1] border border-white/[0.15] font-mono text-[0.88em] text-[#fef3c7]"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    if (part.startsWith("**") && part.endsWith("**") && part.length >= 4) {
      return (
        <strong key={idx} className="font-semibold text-white">
          {part.slice(2, -2)}
        </strong>
      );
    }
    return <React.Fragment key={idx}>{part}</React.Fragment>;
  });
}

export function ChatView({
  refreshTick = 0,
  interventionNoticeTick = 0,
  liveProgress = null,
  companionState = null,
  onDataChanged,
  isVisible = true,
}: Props) {
  const cachedConvs = getCached<ConversationItem[]>("/api/v1/chat/conversations");
  const initialDaily = cachedConvs?.find((c) => c.kind === "daily") || (cachedConvs && cachedConvs.length > 0 ? cachedConvs[0] : null);
  const initialCid = initialDaily ? initialDaily.id : null;
  const [conversations, setConversations] = useState<ConversationItem[]>(() => cachedConvs || []);
  const [todayDailyId, setTodayDailyId] = useState<string | null>(() => initialDaily?.id || null);
  const [prevDaysOpen, setPrevDaysOpen] = useState(false);
  const [conversationId, setConversationId] = useState<string | null>(initialCid);
  const [isDraftNewChat, setIsDraftNewChat] = useState(false);
  const [draftKind, setDraftKind] = useState<SpecializedKind>("custom");
  const [workspaceMenuOpen, setWorkspaceMenuOpen] = useState(false);
  const [dailyUnreadCount, setDailyUnreadCount] = useState(0);
  const [messages, setMessages] = useState<ChatMessage[]>(() =>
    initialCid ? getCached<ChatMessage[]>(`/api/v1/chat/conversations/${initialCid}/messages`) || [] : []
  );
  const [proposals, setProposals] = useState<CommandProposal[]>(() =>
    initialCid ? getCached<CommandProposal[]>(`/api/v1/chat/proposals?conversation_id=${initialCid}`) || [] : []
  );
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [sending, setSending] = useState(false);
  const [pendingUserText, setPendingUserText] = useState<string | null>(null);
  const [liveElapsed, setLiveElapsed] = useState(0);
  const [weeklyNet, setWeeklyNet] = useState<Record<string, { income_minor: number; expense_minor: number; net_minor: number }>>(
    () => getCached<{ totals_by_currency: Record<string, { income_minor: number; expense_minor: number; net_minor: number }> }>("/api/v1/finance/weekly-review")?.totals_by_currency || {}
  );
  const [nextRec, setNextRec] = useState<{ recommended: { title: string; kind: string }; reason_code: string } | null>(null);
  const [balanceRes, setBalanceRes] = useState<{ feasible: boolean; summary: string } | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ConversationItem | null>(null);
  const [deleteImpact, setDeleteImpact] = useState<DeleteImpact | null>(null);
  const [deletingChat, setDeletingChat] = useState(false);
  const [onboarding, setOnboarding] = useState<OnboardingState | null>(() => getCached<OnboardingState>("/api/v1/onboarding") ?? null);
  const [selectedOnbOpt, setSelectedOnbOpt] = useState<string>("");
  const [onbNote, setOnbNote] = useState("");
  const [submittingOnb, setSubmittingOnb] = useState(false);
  const [onbMode, setOnbMode] = useState<"qa" | "import">("qa");
  const [personaRawText, setPersonaRawText] = useState("");
  const [importingPersona, setImportingPersona] = useState(false);
  const [copiedPrompt, setCopiedPrompt] = useState(false);
  const [personaImportSummary, setPersonaImportSummary] = useState<string | null>(null);
  const [fetchedCompanion, setFetchedCompanion] = useState<CompanionStateData | null>(
    () => getCached<CompanionStateData>("/api/v1/companion/state") ?? null
  );
  const [error, setError] = useState<string | null>(null);
  const messagesEndRef = useRef<HTMLDivElement | null>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const lastSeenInterventionTickRef = useRef<number>(interventionNoticeTick);
  const lastDailyDateRef = useRef<string>("");
  const workspaceMenuRef = useRef<HTMLDivElement | null>(null);

  const activeDraftKey =
    isDraftNewChat && !conversationId
      ? `new:${draftKind}`
      : conversationId
      ? `conv:${conversationId}`
      : "daily:default";
  const input = drafts[activeDraftKey] ?? "";

  useEffect(() => {
    setDrafts(readStoredDrafts());
  }, []);

  const setDraftForKey = useCallback((key: string, value: string) => {
    setDrafts((prev) => {
      if ((prev[key] ?? "") === value) return prev;
      const next = { ...prev };
      if (value.length === 0) {
        delete next[key];
      } else {
        next[key] = value;
      }
      writeStoredDrafts(next);
      return next;
    });
  }, []);

  const restoreDraftIfEmpty = useCallback((key: string, value: string) => {
    if (!value) return;
    setDrafts((prev) => {
      if (prev[key]) return prev;
      const next = { ...prev, [key]: value };
      writeStoredDrafts(next);
      return next;
    });
  }, []);

  const resizeComposer = useCallback((el?: HTMLTextAreaElement | null) => {
    const target = el || composerRef.current;
    if (!target) return;
    target.style.height = "auto";
    // Up to 6 lines (~20px line-height * 6 + 16px vertical padding = 136px)
    const maxPx = 136;
    target.style.height = `${Math.min(target.scrollHeight, maxPx)}px`;
    target.style.overflowY = target.scrollHeight > maxPx ? "auto" : "hidden";
  }, []);

  useEffect(() => {
    if (isVisible) {
      resizeComposer();
    }
  }, [input, activeDraftKey, isVisible, resizeComposer]);

  const loadThread = useCallback(async (cid: string) => {
    const [msgs, props] = await Promise.all([
      apiFetch<ChatMessage[]>(`/api/v1/chat/conversations/${cid}/messages`),
      apiFetch<CommandProposal[]>(`/api/v1/chat/proposals?conversation_id=${cid}`),
    ]);
    setMessages(msgs);
    setProposals(props);
  }, []);

  const loadOnboarding = useCallback(async () => {
    try {
      const ob = await apiFetch<OnboardingState>("/api/v1/onboarding");
      setOnboarding(ob);
    } catch {
      // ignore if unavailable
    }
  }, []);

  const syncState = useCallback(
    async (preferredCid?: string | null, keepDraft = false) => {
      try {
        const todayStr = new Date().toDateString();
        let fetchedDaily: ConversationItem | null = null;
        if (lastDailyDateRef.current !== todayStr || !todayDailyId) {
          lastDailyDateRef.current = todayStr;
          fetchedDaily = await apiFetch<ConversationItem>("/api/v1/chat/daily").catch(() => null);
          if (fetchedDaily?.id) setTodayDailyId(fetchedDaily.id);
        }
        const [convs, review, compRes] = await Promise.all([
          apiFetch<ConversationItem[]>("/api/v1/chat/conversations"),
          apiFetch<{ totals_by_currency: typeof weeklyNet }>("/api/v1/finance/weekly-review"),
          apiFetch<CompanionStateData>("/api/v1/companion/state").catch(() => null),
        ]);
        setConversations(convs);
        setWeeklyNet(review.totals_by_currency || {});
        if (compRes) setFetchedCompanion(compRes);
        if (keepDraft && !preferredCid) {
          return;
        }
        const resolvedTodayId = fetchedDaily?.id || todayDailyId;
        const dailyConv =
          (resolvedTodayId ? convs.find((c) => c.id === resolvedTodayId) : null) ||
          convs.find((c) => c.kind === "daily");
        if (dailyConv?.id && dailyConv.id !== todayDailyId) {
          setTodayDailyId(dailyConv.id);
        }
        const targetId =
          preferredCid && convs.some((c) => c.id === preferredCid)
            ? preferredCid
            : dailyConv
            ? dailyConv.id
            : convs.length > 0
            ? convs[0].id
            : null;
        if (targetId) {
          setDrafts((prev) => {
            const pendingDefault = prev["daily:default"];
            const convKey = `conv:${targetId}`;
            if (!pendingDefault || prev[convKey]) return prev;
            const next = { ...prev, [convKey]: pendingDefault };
            delete next["daily:default"];
            writeStoredDrafts(next);
            return next;
          });
          setIsDraftNewChat(false);
          setConversationId(targetId);
          await loadThread(targetId);
          const sel = convs.find((c) => c.id === targetId);
          if (sel?.kind === "daily") {
            setDailyUnreadCount(0);
          }
          if (sel?.kind === "onboarding") {
            loadOnboarding();
          }
        } else {
          setConversationId(null);
          setMessages([]);
          setProposals([]);
        }
      } catch (e) {
        setError(e instanceof Error ? e.message : "Could not connect to Pacteus backend");
      }
    },
    [loadThread, loadOnboarding]
  );

  useEffect(() => {
    syncState(conversationId, isDraftNewChat);
  }, [refreshTick, syncState]);

  useEffect(() => {
    const id = window.setInterval(() => {
      const todayStr = new Date().toDateString();
      if (lastDailyDateRef.current && lastDailyDateRef.current !== todayStr) {
        const active = conversations.find((c) => c.id === conversationId);
        const onDaily = Boolean(
          !isDraftNewChat && (conversationId === todayDailyId || active?.kind === "daily")
        );
        syncState(onDaily ? null : conversationId, onDaily ? false : isDraftNewChat);
      }
    }, 60000);
    return () => window.clearInterval(id);
  }, [conversationId, conversations, isDraftNewChat, syncState, todayDailyId]);

  useEffect(() => {
    if (interventionNoticeTick === lastSeenInterventionTickRef.current) return;
    lastSeenInterventionTickRef.current = interventionNoticeTick;
    const active = conversations.find((c) => c.id === conversationId);
    if (active?.kind === "daily") {
      if (conversationId) loadThread(conversationId);
    } else {
      setDailyUnreadCount((n) => n + 1);
    }
  }, [interventionNoticeTick, conversations, conversationId, loadThread]);

  useEffect(() => {
    if (!workspaceMenuOpen) return;
    const onDocClick = (ev: MouseEvent) => {
      if (workspaceMenuRef.current && !workspaceMenuRef.current.contains(ev.target as Node)) {
        setWorkspaceMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, [workspaceMenuOpen]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length, sending, liveProgress?.steps?.length]);

  useEffect(() => {
    if (!sending) {
      setLiveElapsed(0);
      return;
    }
    const started = performance.now();
    const id = window.setInterval(() => {
      setLiveElapsed((performance.now() - started) / 1000);
    }, 250);
    return () => window.clearInterval(id);
  }, [sending]);

  useEffect(() => {
    if (!deleteTarget) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        setDeleteTarget(null);
        setDeleteImpact(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [deleteTarget]);

  async function handleSelectThread(cid: string) {
    setIsDraftNewChat(false);
    setConversationId(cid);
    await loadThread(cid);
    const sel = conversations.find((c) => c.id === cid);
    if (sel?.kind === "daily") {
      setDailyUnreadCount(0);
    }
    if (sel?.kind === "onboarding") {
      loadOnboarding();
    }
  }

  async function submitOnboardingChoice(e: React.FormEvent) {
    e.preventDefault();
    const q = onboarding?.next_question;
    if (!q || submittingOnb) return;
    const chosen = selectedOnbOpt || (onbNote.trim() ? "skip" : "");
    if (!chosen) return;
    setSubmittingOnb(true);
    try {
      const updated = await apiFetch<OnboardingState>("/api/v1/onboarding/answer", {
        method: "POST",
        body: JSON.stringify({ question_id: q.id, selected_value: chosen, note: onbNote.trim() || null }),
      });
      setOnboarding(updated);
      setSelectedOnbOpt("");
      setOnbNote("");
      if (conversationId) await loadThread(conversationId);
      onDataChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save onboarding answer");
    } finally {
      setSubmittingOnb(false);
    }
  }

  async function restartOnboardingQuestions() {
    const updated = await apiFetch<OnboardingState>("/api/v1/onboarding/reset", { method: "POST" });
    setOnboarding(updated);
    setSelectedOnbOpt("");
    setOnbNote("");
    setOnbMode("qa");
    setPersonaImportSummary(null);
  }

  async function copyChatGptPrompt() {
    const promptTxt = onboarding?.chatgpt_import_prompt;
    if (!promptTxt) return;
    try {
      await navigator.clipboard.writeText(promptTxt);
      setCopiedPrompt(true);
      window.setTimeout(() => setCopiedPrompt(false), 2000);
    } catch {
      setError("Could not copy to clipboard — expand the prompt preview below and copy manually.");
    }
  }

  async function submitPersonaImport(e: React.FormEvent) {
    e.preventDefault();
    if (!personaRawText.trim() || importingPersona) return;
    setImportingPersona(true);
    setError(null);
    setPersonaImportSummary(null);
    try {
      const res = await apiFetch<{
        onboarding: OnboardingState;
        imported: {
          memories_added: number;
          cores_updated: string[];
          organizations_saved: number;
          people_saved: number;
          goals_created: number;
          distractions_created: number;
        };
      }>("/api/v1/onboarding/import-persona", {
        method: "POST",
        body: JSON.stringify({ raw_text: personaRawText, mark_onboarding_complete: true }),
      });
      setOnboarding(res.onboarding);
      setPersonaRawText("");
      setPersonaImportSummary(
        `Imported ${res.imported.memories_added} memories, ${res.imported.cores_updated.length} cores, ${res.imported.organizations_saved} orgs, ${res.imported.people_saved} people, ${res.imported.goals_created} goals, ${res.imported.distractions_created} rules.`
      );
      if (conversationId) await loadThread(conversationId);
      onDataChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not parse persona JSON");
    } finally {
      setImportingPersona(false);
    }
  }

  function handleNewWorkspace(kind: SpecializedKind) {
    setWorkspaceMenuOpen(false);
    setDraftKind(kind);
    setIsDraftNewChat(true);
    setConversationId(null);
    setMessages([]);
    setProposals([]);
  }

  async function requestDeleteChat(conv: ConversationItem, e?: React.MouseEvent) {
    e?.stopPropagation();
    setDeleteTarget(conv);
    setDeleteImpact(null);
    try {
      const impact = await apiFetch<DeleteImpact>(`/api/v1/chat/conversations/${conv.id}/delete-impact`);
      setDeleteImpact(impact);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not inspect chat deletion impact");
    }
  }

  async function confirmDeleteChat() {
    if (!deleteTarget) return;
    const cid = deleteTarget.id;
    setDeletingChat(true);
    try {
      await apiFetch(`/api/v1/chat/conversations/${cid}`, { method: "DELETE" });
      setDraftForKey(`conv:${cid}`, "");
      const remaining = conversations.filter((c) => c.id !== cid);
      setConversations(remaining);
      setDeleteTarget(null);
      setDeleteImpact(null);
      if (conversationId === cid) {
        const nextId = remaining.length > 0 ? remaining[0].id : null;
        setIsDraftNewChat(false);
        setConversationId(nextId);
        if (nextId) {
          await loadThread(nextId);
        } else {
          setMessages([]);
          setProposals([]);
        }
      }
      onDataChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete chat");
      setDeleteTarget(null);
      setDeleteImpact(null);
    } finally {
      setDeletingChat(false);
    }
  }

  async function handleSend(e?: React.FormEvent) {
    e?.preventDefault();
    const rawInput = input;
    const text = rawInput.trim();
    const targetDraftKey = activeDraftKey;
    if (!text || sending || isLockedConv) return;
    setSending(true);
    setPendingUserText(text);
    setDraftForKey(targetDraftKey, "");
    if (composerRef.current) {
      composerRef.current.style.height = "auto";
    }
    setError(null);
    try {
      const activeKind = conversations.find((c) => c.id === conversationId)?.kind;
      const sendKind = conversationId ? (activeKind === "daily" ? "daily" : undefined) : draftKind;
      const res = await apiFetch<{
        conversation_id: string;
        user_message: ChatMessage;
        assistant_message: ChatMessage;
        proposals: CommandProposal[];
      }>("/api/v1/chat/messages", {
        method: "POST",
        body: JSON.stringify({
          conversation_id: conversationId,
          ...(sendKind ? { kind: sendKind } : {}),
          content: text,
        }),
      });
      setIsDraftNewChat(false);
      setConversationId(res.conversation_id);
      setMessages((prev) => [...prev, res.user_message, res.assistant_message]);
      const [latestProps, convs] = await Promise.all([
        apiFetch<CommandProposal[]>(`/api/v1/chat/proposals?conversation_id=${res.conversation_id}`),
        apiFetch<ConversationItem[]>("/api/v1/chat/conversations"),
      ]);
      setProposals(latestProps);
      setConversations(convs);
      onDataChanged();
    } catch (err) {
      restoreDraftIfEmpty(targetDraftKey, rawInput);
      const errMsg = err instanceof Error ? err.message : "Failed to send message";
      setError(errMsg);
      if (/closed|ended|423/i.test(errMsg)) {
        syncState(null, false);
      }
    } finally {
      setSending(false);
      setPendingUserText(null);
    }
  }

  async function resolveProposal(id: string, action: "approve" | "reject") {
    try {
      const updated = await apiFetch<CommandProposal>(`/api/v1/chat/proposals/${id}/${action}`, {
        method: "POST",
      });
      setProposals((prev) => prev.map((p) => (p.id === id ? updated : p)));
      const review = await apiFetch<{ totals_by_currency: typeof weeklyNet }>("/api/v1/finance/weekly-review");
      setWeeklyNet(review.totals_by_currency || {});
      onDataChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Action failed");
    }
  }

  async function askWhatNext() {
    const res = await apiFetch<typeof nextRec>("/api/v1/planning/recommend-next", {
      method: "POST",
      body: JSON.stringify({ available_minutes: 60, fatigue_level: "moderate", use_llm: false }),
    });
    setNextRec(res);
  }

  async function checkBalance() {
    const res = await apiFetch<typeof balanceRes>("/api/v1/planning/balance", {
      method: "POST",
      body: JSON.stringify({ available_minutes: 180 }),
    });
    setBalanceRes(res);
  }

  const pendingProposals = proposals.filter((p) => p.status === "pending_approval" || p.status === "needs_clarification");
  const allDailyConvs = conversations
    .filter((c) => c.kind === "daily")
    .sort((a, b) => (b.daily_date || b.updated_at || "").localeCompare(a.daily_date || a.updated_at || ""));
  const dailyConv =
    (todayDailyId ? allDailyConvs.find((c) => c.id === todayDailyId && !c.is_locked) : null) ||
    allDailyConvs.find((c) => !c.is_locked) ||
    allDailyConvs[0] ||
    null;
  const previousDailyConvs = allDailyConvs.filter((c) => c.id !== dailyConv?.id);
  const onboardingConv = conversations.find((c) => c.kind === "onboarding") || null;
  const workspaceConvs = conversations.filter((c) => c.kind !== "daily" && c.kind !== "onboarding");
  const activeConv = conversations.find((c) => c.id === conversationId);
  const isTodayDailyConv = Boolean(!isDraftNewChat && dailyConv && activeConv?.id === dailyConv.id && !activeConv?.is_locked);
  const isPreviousDailyConv = Boolean(!isDraftNewChat && activeConv?.kind === "daily" && !isTodayDailyConv);
  const isLockedConv = Boolean(!isDraftNewChat && activeConv && (activeConv.is_locked || isPreviousDailyConv));
  const isDailyConv = isTodayDailyConv || isPreviousDailyConv;
  const isOnboardingConv = Boolean(!isDraftNewChat && activeConv?.kind === "onboarding");
  const isProtectedConv = Boolean(!isDraftNewChat && activeConv && (activeConv.is_protected || activeConv.kind === "daily" || activeConv.kind === "onboarding"));
  const activeWorkspaceMeta = getWorkspaceMeta(isDraftNewChat ? draftKind : activeConv?.kind);
  const liveCompanion = companionState || fetchedCompanion;
  const effectiveMascotState = sending
    ? "thinking"
    : liveCompanion?.mascot_state || "idle";

  return (
    <div className="flex flex-col h-full min-h-0 gap-3">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.07] pb-3 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <h2 className="text-base font-semibold truncate">
            {isDraftNewChat && !conversationId
              ? `New ${activeWorkspaceMeta.label}`
              : activeConv?.title || "Daily Chat"}
          </h2>
          {isTodayDailyConv && (
            <span
              title="Today's Daily Chat — all Pacteus interventions arrive here"
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-500/15 border border-amber-500/30 text-[10px] text-amber-200 shrink-0"
            >
              <Sun className="w-2.5 h-2.5" /> Today
            </span>
          )}
          {isLockedConv && (
            <div className="flex items-center gap-1.5 shrink-0">
              <span
                title="This past-day Daily Chat is closed read-only"
                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-white/[0.06] border border-white/[0.1] text-[10px] text-[#b4b4b4] shrink-0"
              >
                <Lock className="w-2.5 h-2.5 text-[#8e8e8e]" /> Closed
              </span>
              {dailyConv && !dailyConv.is_locked && (
                <button
                  type="button"
                  onClick={() => handleSelectThread(dailyConv.id)}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.12] text-[10px] text-[#ececec] shrink-0"
                >
                  <Sun className="w-2.5 h-2.5 text-amber-400" /> Go to Today
                </button>
              )}
            </div>
          )}
          {isOnboardingConv && (
            <span
              title="Protected onboarding chat — cannot be deleted"
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-[#303030] border border-white/[0.1] text-[10px] text-[#b4b4b4] shrink-0"
            >
              <Lock className="w-2.5 h-2.5" /> Protected
            </span>
          )}
          {!isDailyConv && !isOnboardingConv && (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-[#303030] border border-white/[0.1] text-[10px] text-[#b4b4b4] shrink-0">
              <WorkspaceIcon kind={isDraftNewChat ? draftKind : activeConv?.kind} className="w-2.5 h-2.5" />
              {activeWorkspaceMeta.shortLabel}
            </span>
          )}
          {activeConv && !isDraftNewChat && !isProtectedConv && (
            <button
              type="button"
              onClick={() => requestDeleteChat(activeConv)}
              title="Delete chat"
              className="p-1 rounded hover:bg-rose-500/15 text-[#64748b] hover:text-rose-300 transition-colors"
            >
              <Trash2 className="w-3.5 h-3.5" />
            </button>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={askWhatNext}
            className="px-2.5 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-xs text-[#ececec] flex items-center gap-1.5"
          >
            <Compass className="w-3.5 h-3.5 text-[#b4b4b4]" /> What Next?
          </button>
          <button
            onClick={checkBalance}
            className="px-2.5 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-xs text-[#ececec] flex items-center gap-1.5"
          >
            <Scale className="w-3.5 h-3.5 text-amber-400" /> Check Balance
          </button>
          <div className="flex items-center gap-2 bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs">
            <Wallet className="w-3.5 h-3.5 text-emerald-400" />
            <span className="text-[#8e8e8e]">7d Net</span>
            {Object.keys(weeklyNet).length === 0 ? (
              <span>PKR 0</span>
            ) : (
              Object.entries(weeklyNet).map(([curr, t]) => (
                <span key={curr} className="font-medium text-emerald-300">
                  {formatMinorMoney(t.net_minor, curr)}
                </span>
              ))
            )}
          </div>
        </div>
      </div>

      {(nextRec || balanceRes) && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2 shrink-0">
          {nextRec && (
            <div className="bg-[#303030] border border-white/[0.1] rounded-lg px-3 py-2 text-xs flex justify-between items-center gap-2">
              <span>
                <strong className="text-[#ececec]">Next ({nextRec.recommended.kind}):</strong> {nextRec.recommended.title}
              </span>
              <button onClick={() => setNextRec(null)} className="text-[#8e8e8e] hover:text-white">
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          )}
          {balanceRes && (
            <div
              className={`border rounded-lg px-3 py-2 text-xs flex justify-between items-center gap-2 ${
                balanceRes.feasible
                  ? "bg-emerald-950/30 border-emerald-500/25 text-emerald-200"
                  : "bg-amber-950/30 border-amber-500/25 text-amber-200"
              }`}
            >
              <span>
                <strong>Balance:</strong> {balanceRes.summary}
              </span>
              <button onClick={() => setBalanceRes(null)} className="text-[#8e8e8e] hover:text-white">
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          )}
        </div>
      )}

      {error && (
        <div className="flex items-center gap-2 text-xs text-rose-300 bg-rose-950/40 border border-rose-500/30 rounded-lg px-3 py-2 shrink-0">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      <div className="flex flex-1 min-h-0 gap-3">
        <div className="w-52 shrink-0 hidden md:flex flex-col bg-[#202123] border border-white/[0.08] rounded-xl p-2.5 gap-2.5">
          <div className="space-y-1">
            <div className="px-1.5 text-[10px] font-semibold tracking-wider text-[#8e8e8e] uppercase">
              Central Channel
            </div>
            {dailyConv && (
              <div
                onClick={() => handleSelectThread(dailyConv.id)}
                role="button"
                tabIndex={0}
                onKeyDown={(ev) => {
                  if (ev.key === "Enter" || ev.key === " ") handleSelectThread(dailyConv.id);
                }}
                className={`w-full flex items-center justify-between gap-1.5 px-2.5 py-2 rounded-lg text-xs transition-colors cursor-pointer ${
                  !isDraftNewChat && dailyConv.id === conversationId
                    ? "bg-[#303030] text-[#ececec] border border-amber-500/35"
                    : "text-[#ececec] hover:bg-white/[0.05] border border-white/[0.06]"
                }`}
              >
                <span className="truncate font-medium flex-1 flex items-center gap-1.5">
                  <Sun className="w-3.5 h-3.5 text-amber-400 shrink-0" />
                  <span className="truncate">Daily Chat</span>
                </span>
                {dailyUnreadCount > 0 ? (
                  <span className="px-1.5 py-0.5 rounded-full bg-amber-500/25 border border-amber-400/40 text-[10px] font-semibold text-amber-200 tabular-nums shrink-0">
                    {dailyUnreadCount}
                  </span>
                ) : !isTodayDailyConv && drafts[`conv:${dailyConv.id}`]?.trim() ? (
                  <span className="px-1.5 py-0.5 rounded bg-amber-500/20 text-[9.5px] font-medium text-amber-300 shrink-0">
                    Draft
                  </span>
                ) : (
                  <span className="text-[9.5px] text-[#8e8e8e] shrink-0">
                    {dailyConv.daily_date ? dailyConv.daily_date.slice(5) : "Today"}
                  </span>
                )}
              </div>
            )}
            <div>
              <button
                type="button"
                onClick={() => setPrevDaysOpen((o) => !o)}
                className={`w-full flex items-center justify-between gap-1.5 px-2.5 py-1.5 rounded-lg text-xs transition-colors ${
                  isPreviousDailyConv
                    ? "bg-[#303030] text-[#ececec] border border-white/[0.12]"
                    : "text-[#b4b4b4] hover:bg-white/[0.05] hover:text-[#ececec] border border-transparent"
                }`}
              >
                <span className="truncate font-medium flex-1 flex items-center gap-1.5 text-left">
                  <CalendarRange className="w-3.5 h-3.5 text-[#8e8e8e] shrink-0" />
                  <span className="truncate">Previous Days Chat</span>
                </span>
                <span className="flex items-center gap-1 shrink-0 text-[10px] text-[#8e8e8e]">
                  {previousDailyConvs.length > 0 && <span>{previousDailyConvs.length}</span>}
                  <ChevronRight className={`w-3 h-3 transition-transform ${prevDaysOpen ? "rotate-90" : ""}`} />
                </span>
              </button>
              {prevDaysOpen && (
                <div className="mt-1 ml-2 pl-2 border-l border-white/[0.08] space-y-1 max-h-40 overflow-y-auto">
                  {previousDailyConvs.length === 0 ? (
                    <div className="px-2 py-1 text-[11px] text-[#8e8e8e]">
                      No previous days&apos; chats yet.
                    </div>
                  ) : (
                    previousDailyConvs.map((pc) => {
                      const activePrev = !isDraftNewChat && pc.id === conversationId;
                      return (
                        <button
                          key={pc.id}
                          type="button"
                          onClick={() => handleSelectThread(pc.id)}
                          className={`w-full flex items-center justify-between gap-1.5 px-2 py-1 rounded-md text-left text-[11px] transition-colors ${
                            activePrev
                              ? "bg-[#303030] text-[#ececec]"
                              : "text-[#b4b4b4] hover:bg-white/[0.05] hover:text-[#ececec]"
                          }`}
                        >
                          <span className="truncate">{pc.daily_date || pc.title}</span>
                          <span className="inline-flex items-center gap-1 text-[9.5px] text-[#8e8e8e] shrink-0">
                            <Lock className="w-2.5 h-2.5" /> Closed
                          </span>
                        </button>
                      );
                    })
                  )}
                </div>
              )}
            </div>
            {onboardingConv && (
              <div
                onClick={() => handleSelectThread(onboardingConv.id)}
                role="button"
                tabIndex={0}
                onKeyDown={(ev) => {
                  if (ev.key === "Enter" || ev.key === " ") handleSelectThread(onboardingConv.id);
                }}
                className={`w-full flex items-center justify-between gap-1.5 px-2.5 py-1.5 rounded-lg text-xs transition-colors cursor-pointer ${
                  !isDraftNewChat && onboardingConv.id === conversationId
                    ? "bg-[#303030] text-[#ececec] border border-white/[0.12]"
                    : "text-[#b4b4b4] hover:bg-white/[0.05] hover:text-[#ececec] border border-transparent"
                }`}
              >
                <span className="truncate font-medium flex-1 flex items-center gap-1.5">
                  <Lock className="w-3 h-3 text-[#8e8e8e] shrink-0" />
                  <span className="truncate">Onboarding &amp; Setup</span>
                </span>
                {(isDraftNewChat || onboardingConv.id !== conversationId) && drafts[`conv:${onboardingConv.id}`]?.trim() && (
                  <span className="px-1.5 py-0.5 rounded bg-amber-500/20 text-[9.5px] font-medium text-amber-300 shrink-0">
                    Draft
                  </span>
                )}
              </div>
            )}
          </div>

          <div className="border-t border-white/[0.07] pt-2 flex flex-col flex-1 min-h-0 gap-2">
            <div className="relative" ref={workspaceMenuRef}>
              <button
                type="button"
                onClick={() => setWorkspaceMenuOpen((o) => !o)}
                className="w-full flex items-center justify-between gap-1.5 px-2.5 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.1] text-[#ececec] text-xs font-medium"
              >
                <span className="flex items-center gap-1.5">
                  <Plus className="w-3.5 h-3.5" /> New Workspace
                </span>
                <ChevronDown className="w-3.5 h-3.5 text-[#8e8e8e]" />
              </button>
              {workspaceMenuOpen && (
                <div className="absolute left-0 right-0 mt-1 z-30 bg-[#202123] border border-white/[0.12] rounded-lg shadow-xl p-1 space-y-0.5">
                  {WORKSPACE_KINDS.map((wk) => (
                    <button
                      key={wk.kind}
                      type="button"
                      onClick={() => handleNewWorkspace(wk.kind)}
                      className="w-full flex items-center gap-2 px-2 py-1.5 rounded-md text-left text-xs text-[#ececec] hover:bg-white/[0.08] transition-colors"
                    >
                      <WorkspaceIcon kind={wk.kind} className="w-3.5 h-3.5 text-[#b4b4b4] shrink-0" />
                      <span className="truncate">{wk.label}</span>
                    </button>
                  ))}
                </div>
              )}
            </div>

            <div className="px-1.5 text-[10px] font-semibold tracking-wider text-[#8e8e8e] uppercase">
              Workspaces
            </div>
            <div className="flex-1 overflow-y-auto space-y-1 pr-0.5">
              {workspaceConvs.length === 0 && (
                <p className="px-2 py-2 text-[11px] text-[#8e8e8e] leading-snug">
                  Create focused Planning, Learning, Working, Reflection, or Custom workspaces above.
                </p>
              )}
              {workspaceConvs.map((c) => {
                const isCurrent = !isDraftNewChat && c.id === conversationId;
                const wkMeta = getWorkspaceMeta(c.kind);
                return (
                  <div
                    key={c.id}
                    onClick={() => handleSelectThread(c.id)}
                    role="button"
                    tabIndex={0}
                    onKeyDown={(ev) => {
                      if (ev.key === "Enter" || ev.key === " ") handleSelectThread(c.id);
                    }}
                    className={`group w-full flex items-center justify-between gap-1.5 px-2.5 py-2 rounded-lg text-xs transition-colors cursor-pointer ${
                      isCurrent
                        ? "bg-[#303030] text-[#ececec] border border-white/[0.12]"
                        : "text-[#b4b4b4] hover:bg-white/[0.05] hover:text-[#ececec] border border-transparent"
                    }`}
                  >
                    <span className="truncate font-medium flex-1 flex items-center gap-1.5 min-w-0">
                      <WorkspaceIcon kind={c.kind} className="w-3 h-3 text-[#8e8e8e] shrink-0" />
                      <span className="truncate">{c.title}</span>
                    </span>
                    {!isCurrent && drafts[`conv:${c.id}`]?.trim() ? (
                      <span className="px-1.5 py-0.5 rounded bg-amber-500/20 text-[9.5px] font-medium text-amber-300 group-hover:hidden shrink-0">
                        Draft
                      </span>
                    ) : (
                      <span className="text-[9.5px] text-[#8e8e8e] group-hover:hidden shrink-0">
                        {wkMeta.shortLabel}
                      </span>
                    )}
                    <button
                      type="button"
                      onClick={(ev) => requestDeleteChat(c, ev)}
                      title="Delete chat"
                      className="hidden group-hover:inline-flex p-0.5 rounded hover:bg-rose-500/20 text-[#8e8e8e] hover:text-rose-300 shrink-0"
                    >
                      <Trash2 className="w-3 h-3" />
                    </button>
                  </div>
                );
              })}
            </div>
          </div>
        </div>

        <div className="flex-1 flex flex-col min-w-0 bg-[#212121] border border-white/[0.08] rounded-xl overflow-hidden">
          {isDailyConv && liveCompanion?.active_engagement && liveCompanion.active_engagement.task_title && (
            <div className="px-3.5 py-2 bg-[#1a2430] border-b border-sky-500/25 flex flex-wrap items-center justify-between gap-2 text-xs text-sky-100 shrink-0">
              <div className="flex items-center gap-2 min-w-0">
                <span className="w-2 h-2 rounded-full bg-sky-400 shrink-0" />
                <span className="truncate font-medium">
                  Active Focus: {liveCompanion.active_engagement.task_title}
                </span>
                <span className="px-1.5 py-0.5 rounded bg-sky-500/15 border border-sky-400/25 text-[10px] text-sky-200 tabular-nums shrink-0">
                  {liveCompanion.active_engagement.reported_progress_pct}% · {liveCompanion.active_engagement.intervention_mode}
                </span>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <span className="text-[11px] text-sky-200/80">
                  {liveCompanion.active_engagement.state.replace(/_/g, " ")}
                </span>
                <button
                  type="button"
                  onClick={async () => {
                    const engId = liveCompanion.active_engagement?.id;
                    if (!engId) return;
                    await apiFetch("/api/v1/companion/engagement/complete", {
                      method: "POST",
                      body: JSON.stringify({ engagement_id: engId }),
                    }).catch(() => {});
                    await syncState(conversationId, isDraftNewChat);
                    onDataChanged();
                  }}
                  className="px-2 py-0.5 rounded bg-emerald-500/20 hover:bg-emerald-500/30 border border-emerald-400/35 text-[10.5px] font-medium text-emerald-200"
                >
                  Complete
                </button>
              </div>
            </div>
          )}
          {!isDailyConv && dailyUnreadCount > 0 && dailyConv && (
            <div className="px-3.5 py-2 bg-amber-950/35 border-b border-amber-500/25 flex items-center justify-between gap-2 text-xs text-amber-100 shrink-0">
              <span>
                New Pacteus check-in delivered to <strong>Daily Chat</strong> ({dailyUnreadCount} unread).
              </span>
              <button
                type="button"
                onClick={() => handleSelectThread(dailyConv.id)}
                className="px-2.5 py-1 rounded-md bg-amber-500/20 hover:bg-amber-500/30 border border-amber-400/35 text-[11px] font-medium text-amber-100 shrink-0"
              >
                Open Daily Chat
              </button>
            </div>
          )}
          <div className="flex-1 overflow-y-auto p-4 space-y-3">
            {messages.length === 0 && (
              <div className="text-sm text-[#8e8e8e] py-12 text-center space-y-2 max-w-md mx-auto">
                <WorkspaceIcon
                  kind={isDailyConv ? "daily" : isDraftNewChat ? draftKind : activeConv?.kind}
                  className="w-6 h-6 mx-auto text-[#b4b4b4]"
                />
                <p className="text-[#ececec] font-medium">
                  {isDailyConv ? "Daily Chat" : activeWorkspaceMeta.label}
                </p>
                <p className="text-xs leading-relaxed">
                  {isDailyConv
                    ? "Your single persistent channel with Pacteus. Daily greetings, reminders, constitution check-ins, and cross-workspace updates appear here."
                    : activeWorkspaceMeta.description}
                </p>
              </div>
            )}
            {(() => {
              let lastDateKey = "";
              let lastAssistantMsgId: string | null = null;
              for (let i = messages.length - 1; i >= 0; i--) {
                if (messages[i].role !== "user") {
                  lastAssistantMsgId = messages[i].id;
                  break;
                }
              }
              return messages.map((m) => {
                const dateLabel = formatMessageDateLabel(m.created_at);
                const showDateDivider = Boolean(dateLabel && dateLabel !== lastDateKey);
                if (dateLabel) lastDateKey = dateLabel;

                const meta = m.metadata_json || {};
                const isIntervention = m.message_type === "intervention" || meta.kind === "intervention";
                const ivLifecycle = typeof meta.lifecycle_state === "string" ? meta.lifecycle_state : null;
                const ivVersion = typeof meta.version === "number" ? meta.version : 1;
                const ivResolution = typeof meta.resolution_reason === "string" ? meta.resolution_reason : null;
                const categoryLabel =
                  typeof meta.category_label === "string"
                    ? meta.category_label
                    : typeof meta.category === "string"
                    ? meta.category.replace(/_/g, " ")
                    : "Check-in";
                const srcCtx = meta.source_context as InterventionSourceContext | undefined;
                const explanationText =
                  typeof srcCtx?.reason === "string" && srcCtx.reason
                    ? srcCtx.reason
                    : typeof meta.explanation === "string"
                    ? meta.explanation
                    : "";
                const trace = m.role === "assistant" ? (meta.work_trace as ChatWorkTrace | undefined) : undefined;
                const canJumpToSource = Boolean(
                  srcCtx?.source_conversation_id &&
                    conversations.some((c) => c.id === srcCtx.source_conversation_id)
                );
                const isLatestPacteus = !sending && m.id === lastAssistantMsgId;
                const bubbleMascotState = isLatestPacteus
                  ? effectiveMascotState
                  : isIntervention
                  ? ivLifecycle === "resolved"
                    ? "happy"
                    : "concerned"
                  : "idle";

                return (
                  <React.Fragment key={m.id}>
                    {showDateDivider && (
                      <div className="flex justify-center py-1">
                        <span className="px-2.5 py-0.5 rounded-full bg-[#2a2b2e] border border-white/[0.07] text-[10px] text-[#8e8e8e]">
                          {dateLabel}
                        </span>
                      </div>
                    )}
                    <div className={`flex items-start gap-2.5 ${m.role === "user" ? "justify-end" : "justify-start"}`}>
                      {m.role !== "user" && (
                        <PacteusMascot
                          state={bubbleMascotState}
                          size="sm"
                          className="mt-1"
                        />
                      )}
                      <div
                        className={`max-w-[82%] rounded-2xl px-3.5 py-2.5 text-sm leading-relaxed ${
                          m.role === "user"
                            ? "bg-[#303030] border border-white/[0.1] text-[#ececec]"
                            : isIntervention
                            ? "bg-amber-950/30 border border-amber-500/35 text-amber-50"
                            : "bg-[#202123] border border-white/[0.08] text-[#ececec]"
                        }`}
                      >
                        <div className="flex items-center gap-2 text-[10px] uppercase tracking-wider text-[#8e8e8e] mb-1">
                          <span>{m.role === "user" ? "You" : isIntervention ? categoryLabel : "Pacteus"}</span>
                          {isIntervention && ivLifecycle && (
                            <span
                              className={`px-1.5 py-0.2 rounded text-[9px] font-medium ${
                                ivLifecycle === "resolved"
                                  ? "bg-emerald-500/15 text-emerald-300"
                                  : "bg-amber-500/20 text-amber-200"
                              }`}
                            >
                              {ivLifecycle}
                              {ivVersion > 1 ? ` v${ivVersion}` : ""}
                              {ivResolution ? ` · ${ivResolution.replace(/_/g, " ")}` : ""}
                            </span>
                          )}
                        </div>
                        {isIntervention && srcCtx?.source_conversation_label && (
                          <div className="mb-1.5">
                            {canJumpToSource && srcCtx.source_conversation_id ? (
                              <button
                                type="button"
                                onClick={() => handleSelectThread(srcCtx.source_conversation_id!)}
                                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-amber-500/15 hover:bg-amber-500/25 border border-amber-500/30 text-[10.5px] text-amber-200 transition-colors"
                              >
                                From {srcCtx.source_conversation_label}
                                {srcCtx.source_conversation_title ? ` · ${srcCtx.source_conversation_title}` : ""}
                              </button>
                            ) : (
                              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-amber-500/15 border border-amber-500/30 text-[10.5px] text-amber-200">
                                From {srcCtx.source_conversation_label}
                                {srcCtx.source_conversation_title ? ` · ${srcCtx.source_conversation_title}` : ""}
                              </span>
                            )}
                          </div>
                        )}
                        {trace && trace.summary && <WorkTraceBlock trace={trace} />}
                        <p className="whitespace-pre-wrap">{renderInlineMarkdown(m.content)}</p>
                        {isIntervention && explanationText && (
                          <details className="mt-1.5 text-[11px] text-amber-200/80">
                            <summary className="cursor-pointer hover:text-amber-100 select-none text-[10.5px]">
                              Why this check-in?
                            </summary>
                            <p className="mt-1 text-amber-100/80 leading-snug">{explanationText}</p>
                          </details>
                        )}
                      </div>
                    </div>
                  </React.Fragment>
                );
              });
            })()}
            {sending && pendingUserText && (
              <>
                <div className="flex justify-end">
                  <div className="max-w-[82%] rounded-2xl px-3.5 py-2.5 text-sm leading-relaxed bg-[#303030] border border-white/[0.1] text-[#ececec]">
                    <div className="text-[10px] uppercase tracking-wider text-[#8e8e8e] mb-1">You</div>
                    <p className="whitespace-pre-wrap">{pendingUserText}</p>
                  </div>
                </div>
                <div className="flex items-start gap-2.5 justify-start">
                  <PacteusMascot state="thinking" size="sm" className="mt-1" />
                  <div className="max-w-[82%] rounded-2xl px-3.5 py-2.5 text-sm leading-relaxed bg-[#202123] border border-white/[0.08] text-[#ececec]">
                    <div className="text-[10px] uppercase tracking-wider text-[#8e8e8e] mb-1">Pacteus</div>
                    {(() => {
                      const activeProg =
                        liveProgress && (!conversationId || liveProgress.conversation_id === conversationId)
                          ? liveProgress
                          : null;
                      const isThinking = Boolean(activeProg?.is_thinking);
                      const verb = isThinking ? "Thinking" : "Working";
                      const elapsedStr = `${Math.max(0.1, activeProg?.elapsed_seconds ?? liveElapsed).toFixed(1)}s`;
                      const steps = activeProg?.steps || [];
                      return (
                        <details open className="group">
                          <summary className="list-none inline-flex items-center gap-1.5 text-xs text-[#ececec] cursor-pointer select-none">
                            <span className="w-2 h-2 rounded-full bg-[#ececec] animate-pulse shrink-0" />
                            <span>
                              {verb}… {elapsedStr}
                              {activeProg?.current_label ? ` · ${activeProg.current_label}` : ""}
                            </span>
                            <ChevronRight className="w-3.5 h-3.5 transition-transform group-open:rotate-90 text-[#8e8e8e]" />
                          </summary>
                          {steps.length > 0 && (
                            <div className="mt-1.5 ml-1.5 pl-2.5 border-l border-white/10 space-y-1 text-[11px] text-[#b4b4b4]">
                              {steps.map((st, idx) => (
                                <div key={`${st.id}-${idx}`} className="flex items-center justify-between gap-3">
                                  <span className="flex items-center gap-1.5">
                                    {st.status === "running" ? (
                                      <Loader2 className="w-3 h-3 text-[#ececec] animate-spin shrink-0" />
                                    ) : (
                                      <Check className="w-3 h-3 text-emerald-400/85 shrink-0" />
                                    )}
                                    <span>{st.label}</span>
                                  </span>
                                  {st.duration_seconds != null && (
                                    <span className="text-[10px] text-[#8e8e8e] tabular-nums">
                                      {st.duration_seconds.toFixed(1)}s
                                    </span>
                                  )}
                                </div>
                              ))}
                            </div>
                          )}
                        </details>
                      );
                    })()}
                  </div>
                </div>
              </>
            )}
            <div ref={messagesEndRef} />
          </div>

          {isOnboardingConv && onboarding && (
            <div className="border-t border-white/[0.08] bg-[#202123] p-3 shrink-0 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="inline-flex rounded-lg bg-[#2a2a2a] p-0.5 border border-white/[0.08] text-[11px]">
                  <button
                    type="button"
                    onClick={() => setOnbMode("qa")}
                    className={`px-2.5 py-1 rounded-md transition-colors ${
                      onbMode === "qa" ? "bg-[#ececec] text-[#202123] font-medium" : "text-[#b4b4b4] hover:text-white"
                    }`}
                  >
                    Guided Q&amp;A
                  </button>
                  <button
                    type="button"
                    onClick={() => setOnbMode("import")}
                    className={`px-2.5 py-1 rounded-md transition-colors flex items-center gap-1.5 ${
                      onbMode === "import" ? "bg-[#ececec] text-[#202123] font-medium" : "text-[#b4b4b4] hover:text-white"
                    }`}
                  >
                    <Upload className="w-3 h-3" /> Import from ChatGPT (1-Step)
                  </button>
                </div>
                <span className="text-[11px] text-[#8e8e8e]">
                  {onboarding.answered_count} / {onboarding.total_questions} calibrated
                </span>
              </div>

              {onbMode === "import" ? (
                <form onSubmit={submitPersonaImport} className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <span className="text-[#b4b4b4]">
                      1. Copy this prompt into ChatGPT &rarr; 2. Paste its JSON reply below &rarr; Done.
                    </span>
                    <button
                      type="button"
                      onClick={copyChatGptPrompt}
                      className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.1] text-[#ececec] text-xs font-medium"
                    >
                      {copiedPrompt ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5" />}
                      {copiedPrompt ? "Copied Prompt!" : "Copy Prompt for ChatGPT"}
                    </button>
                  </div>
                  {onboarding.chatgpt_import_prompt && (
                    <details className="text-[11px] text-[#8e8e8e]">
                      <summary className="cursor-pointer hover:text-[#ececec] select-none">
                        Preview ChatGPT Export Prompt ({onboarding.persona_schema_version || "personal_os_persona_v1"})
                      </summary>
                      <pre className="mt-1.5 max-h-36 overflow-y-auto rounded-lg bg-[#171717] border border-white/[0.08] p-2 text-[10.5px] text-[#d4d4d4] whitespace-pre-wrap select-all">
                        {onboarding.chatgpt_import_prompt}
                      </pre>
                    </details>
                  )}
                  <textarea
                    value={personaRawText}
                    onChange={(e) => setPersonaRawText(e.target.value)}
                    rows={4}
                    placeholder="Paste ChatGPT's ```json ... ``` response here..."
                    className="w-full bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-2 font-mono text-[11.5px] text-[#ececec] placeholder:text-[#8e8e8e]"
                  />
                  {personaImportSummary && (
                    <div className="text-xs text-emerald-300 bg-emerald-500/10 border border-emerald-500/25 rounded-lg px-2.5 py-1.5">
                      {personaImportSummary}
                    </div>
                  )}
                  <div className="flex justify-end gap-2">
                    <button
                      type="submit"
                      disabled={importingPersona || !personaRawText.trim()}
                      className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] disabled:opacity-40 text-xs font-medium"
                    >
                      {importingPersona ? "Importing Persona..." : "Import Persona & Complete Setup"}
                    </button>
                  </div>
                </form>
              ) : onboarding.next_question ? (
                <form onSubmit={submitOnboardingChoice} className="space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex items-center gap-2">
                      <span
                        className={`px-2 py-0.5 rounded text-[10px] font-medium uppercase ${
                          onboarding.next_question.objective
                            ? "bg-emerald-500/15 text-emerald-300"
                            : "bg-purple-500/15 text-purple-300"
                        }`}
                      >
                        {onboarding.next_question.objective ? "Objective Core Check" : "Subjective / Preferences"}
                      </span>
                      <span className="font-semibold text-[#ececec]">{onboarding.next_question.title}</span>
                    </div>
                  </div>
                  <p className="text-xs text-[#b4b4b4]">{onboarding.next_question.prompt}</p>
                  <div className="flex flex-wrap gap-1.5">
                    {onboarding.next_question.options.map((opt) => {
                      const activeOpt = selectedOnbOpt === opt.value;
                      return (
                        <button
                          key={opt.value}
                          type="button"
                          onClick={() => setSelectedOnbOpt(opt.value)}
                          className={`px-2.5 py-1 rounded-lg border text-xs text-left transition-colors ${
                            activeOpt
                              ? "bg-[#ececec] text-[#202123] border-[#ececec] font-medium"
                              : "bg-[#303030] text-[#ececec] border-white/[0.08] hover:bg-[#3a3a3a]"
                          }`}
                        >
                          {opt.label}
                        </button>
                      );
                    })}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <input
                      value={onbNote}
                      onChange={(e) => setOnbNote(e.target.value)}
                      placeholder={onboarding.next_question.note_placeholder || "Add optional details..."}
                      className="flex-1 min-w-[200px] bg-[#303030] border border-white/[0.08] rounded-lg px-3 py-1.5 text-xs text-[#ececec] placeholder:text-[#8e8e8e]"
                    />
                    <button
                      type="submit"
                      disabled={submittingOnb || (!selectedOnbOpt && !onbNote.trim())}
                      className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] disabled:opacity-40 text-xs font-medium"
                    >
                      {submittingOnb ? "Saving..." : "Save & Next"}
                    </button>
                  </div>
                </form>
              ) : (
                <div className="flex items-center justify-between text-xs text-[#b4b4b4]">
                  <span>
                    Onboarding calibrated ({onboarding.answered_count}/{onboarding.total_questions} complete). Ask or update anything below or re-import from ChatGPT.
                  </span>
                  <button
                    type="button"
                    onClick={restartOnboardingQuestions}
                    className="px-2.5 py-1 rounded bg-[#303030] hover:bg-[#3a3a3a] border border-white/[0.08] text-[#ececec]"
                  >
                    Re-run Questions
                  </button>
                </div>
              )}
            </div>
          )}

          {isLockedConv ? (
            <div className="p-3 border-t border-white/[0.08] flex items-center justify-between gap-3 bg-[#202123]">
              <div className="flex items-center gap-2 text-xs text-[#b4b4b4] min-w-0">
                <Lock className="w-3.5 h-3.5 text-[#8e8e8e] shrink-0" />
                <span className="truncate">
                  Daily Chat for {activeConv?.daily_date || "this day"} is closed because that day has ended.
                </span>
              </div>
              {dailyConv && !dailyConv.is_locked && (
                <button
                  type="button"
                  onClick={() => handleSelectThread(dailyConv.id)}
                  className="px-3 py-1.5 rounded-lg bg-[#ececec] hover:bg-white text-[#202123] text-xs font-medium inline-flex items-center gap-1.5 shrink-0 transition-colors"
                >
                  <Sun className="w-3.5 h-3.5 text-amber-600" /> Open Today&apos;s Daily Chat
                </button>
              )}
            </div>
          ) : (
            <form onSubmit={handleSend} className="p-3 border-t border-white/[0.08] flex items-end gap-2 bg-[#202123]">
              <textarea
                ref={composerRef}
                rows={1}
                value={input}
                onChange={(e) => {
                  setDraftForKey(activeDraftKey, e.target.value);
                  resizeComposer(e.currentTarget);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                    e.preventDefault();
                    if (input.trim() && !sending) {
                      e.currentTarget.form?.requestSubmit();
                    }
                  }
                }}
                placeholder={
                  isDailyConv
                    ? "Message Daily Chat (Enter to send, Shift+Enter for newline)..."
                    : `${activeWorkspaceMeta.placeholder} (Enter to send, Shift+Enter for newline)`
                }
                className="flex-1 bg-[#303030] border border-white/[0.08] rounded-xl px-3.5 py-2 text-sm leading-5 text-[#ececec] placeholder:text-[#8e8e8e] resize-none overflow-y-hidden max-h-[136px] focus:outline-none focus:border-white/25"
              />
              <button
                type="submit"
                disabled={sending || !input.trim()}
                className="px-4 py-2 bg-[#ececec] hover:bg-white text-[#202123] disabled:opacity-40 rounded-xl text-sm font-medium flex items-center gap-1.5 transition-colors shrink-0"
              >
                <Send className="w-4 h-4" />
                {sending ? "Sending" : "Send"}
              </button>
            </form>
          )}
        </div>

        <div className="w-72 shrink-0 hidden xl:flex flex-col bg-[#202123] border border-white/[0.08] rounded-xl p-3.5 min-h-0">
          <div className="flex items-center justify-between mb-3">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-[#8e8e8e]">Proposed Actions</h3>
            {pendingProposals.length > 0 && (
              <span className="text-[11px] px-2 py-0.5 rounded-full bg-[#303030] text-[#ececec]">
                {pendingProposals.length} pending
              </span>
            )}
          </div>
          <div className="space-y-2.5 overflow-y-auto flex-1 pr-0.5">
            {proposals.length === 0 && (
              <p className="text-xs text-[#8e8e8e]">
                Extracted tasks, commitments, expenses, and goals appear here when confirmation is needed.
              </p>
            )}
            {proposals.map((p) => {
              const revCount = Number(p.revision_count || 1);
              const revHist = Array.isArray(p.revision_history) ? p.revision_history : [];
              const isWithdrawn = p.status === "rejected" && p.rationale.toLowerCase().startsWith("withdrawn");
              const rawSubtasks = Array.isArray(p.arguments_json?.subtasks)
                ? (p.arguments_json.subtasks as { title?: string; done?: boolean }[])
                : [];
              return (
              <div key={p.id} className="bg-[#303030] border border-white/[0.08] rounded-lg p-3 space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-medium text-[#ececec] flex items-center gap-1.5 min-w-0">
                    <span className="truncate">{COMMAND_LABELS[p.command_type] || p.command_type}</span>
                    {revCount > 1 && (
                      <span
                        title={`Updated in place (${revCount} revisions)`}
                        className="text-[9.5px] px-1.5 py-0.5 rounded bg-amber-500/15 border border-amber-500/30 text-amber-200 shrink-0"
                      >
                        Updated · v{revCount}
                      </span>
                    )}
                  </span>
                  <span
                    className={`text-[10px] px-1.5 py-0.5 rounded-full uppercase shrink-0 ${
                      p.status === "approved" || p.status === "auto_executed"
                        ? "bg-emerald-500/15 text-emerald-300"
                        : p.status === "rejected"
                        ? "bg-rose-500/15 text-rose-300"
                        : p.status === "needs_clarification"
                        ? "bg-amber-500/15 text-amber-300"
                        : "bg-white/10 text-[#ececec]"
                    }`}
                  >
                    {isWithdrawn ? "withdrawn" : p.status.replace("_", " ")}
                  </span>
                </div>
                <p className="text-xs text-[#ececec] leading-snug">{summarizeProposal(p)}</p>
                {p.command_type === "memory.add" && Boolean(p.arguments_json?.category) && (
                  <div className="text-[10px] text-[#b4b4b4]">
                    Type: {MEMORY_TYPE_LABELS[String(p.arguments_json.category)] || String(p.arguments_json.category)}
                  </div>
                )}
                {p.command_type === "cores.record_evidence" && Array.isArray(p.arguments_json?.score_previews) && (
                  <div className="flex flex-wrap gap-1 pt-0.5">
                    {(p.arguments_json.score_previews as { core_slug: string; current_score: number; projected_score: number; projected_delta: number; impact_scale: string }[]).map((pv, idx) => (
                      <span
                        key={`${p.id}-pv-${idx}`}
                        className={`text-[10px] px-1.5 py-0.5 rounded tabular-nums border ${
                          pv.projected_delta >= 0
                            ? "bg-emerald-500/10 border-emerald-500/25 text-emerald-300"
                            : "bg-rose-500/10 border-rose-500/25 text-rose-300"
                        }`}
                      >
                        {pv.core_slug}: {pv.current_score.toFixed(2)} → {pv.projected_score.toFixed(2)} ({pv.projected_delta > 0 ? "+" : ""}{pv.projected_delta.toFixed(2)} · {pv.impact_scale})
                      </span>
                    ))}
                  </div>
                )}
                {p.command_type === "constitution.propose_rule" && (
                  <div className="flex flex-wrap gap-1 pt-0.5">
                    {Array.isArray(p.arguments_json?.applications) &&
                      (p.arguments_json.applications as string[]).map((appName, idx) => (
                        <span key={`${p.id}-app-${idx}`} className="text-[10px] px-1.5 py-0.5 rounded bg-white/[0.07] text-[#ececec]">
                          App: {appName}
                        </span>
                      ))}
                    {Array.isArray(p.arguments_json?.content_patterns) &&
                      (p.arguments_json.content_patterns as string[]).map((pat, idx) => (
                        <span key={`${p.id}-pat-${idx}`} className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-200">
                          Match: {pat}
                        </span>
                      ))}
                    {Boolean(p.arguments_json?.trigger_mode) && (
                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-white/[0.05] text-[#b4b4b4]">
                        {String(p.arguments_json.trigger_mode)}
                        {Number(p.arguments_json?.grace_minutes || 0) > 0 ? ` · grace ${String(p.arguments_json.grace_minutes)}m` : ""}
                        {p.arguments_json?.allow_close ? " · auto-close" : ""}
                      </span>
                    )}
                  </div>
                )}
                {Boolean(p.arguments_json?.counterparty || p.arguments_json?.due_phrase) && (
                  <div className="text-[11px] text-[#8e8e8e]">
                    {p.arguments_json?.counterparty ? `With: ${String(p.arguments_json.counterparty)}` : ""}
                    {p.arguments_json?.counterparty && p.arguments_json?.due_phrase ? " · " : ""}
                    {p.arguments_json?.due_phrase ? `Due: ${String(p.arguments_json.due_phrase)}` : ""}
                  </div>
                )}
                {rawSubtasks.length > 0 && (
                  <ul className="space-y-1 pl-1 pt-0.5 text-[11px] text-[#b4b4b4]">
                    {rawSubtasks.map((st, idx) => (
                      <li key={`${p.id}-sub-${idx}`} className="flex items-start gap-1.5">
                        <span className="text-[#8e8e8e] mt-0.5">{st.done ? "☑" : "☐"}</span>
                        <span className={st.done ? "line-through text-[#8e8e8e]" : "text-[#ececec]"}>
                          {String(st.title || st)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
                <details className="text-[11px] text-[#8e8e8e]">
                  <summary className="cursor-pointer hover:text-[#ececec]">Details</summary>
                  {revHist.length > 0 && (
                    <div className="mt-1.5 mb-1.5 space-y-1 bg-[#202123] rounded p-2 text-[10px] text-[#b4b4b4]">
                      <div className="font-semibold text-[#ececec]">Revision History</div>
                      {revHist.map((rv, idx) => (
                        <div key={`${p.id}-rev-${idx}`} className="flex items-start justify-between gap-2">
                          <span>v{rv.version}: {rv.summary}</span>
                        </div>
                      ))}
                    </div>
                  )}
                  <pre className="mt-1.5 text-[10px] text-[#b4b4b4] bg-[#202123] rounded p-2 overflow-x-auto">
                    {JSON.stringify(p.arguments_json, null, 2)}
                  </pre>
                </details>
                {(p.status === "pending_approval" || p.status === "needs_clarification") && (
                  <div className="flex gap-2 pt-1">
                    <button
                      onClick={() => resolveProposal(p.id, "approve")}
                      className="flex-1 text-xs py-1 rounded bg-emerald-600/20 hover:bg-emerald-600/35 text-emerald-300 border border-emerald-500/30 flex items-center justify-center gap-1"
                    >
                      <Check className="w-3.5 h-3.5" /> Approve
                    </button>
                    <button
                      onClick={() => resolveProposal(p.id, "reject")}
                      className="flex-1 text-xs py-1 rounded bg-rose-600/20 hover:bg-rose-600/35 text-rose-300 border border-rose-500/30 flex items-center justify-center gap-1"
                    >
                      <X className="w-3.5 h-3.5" /> Dismiss
                    </button>
                  </div>
                )}
              </div>
              );
            })}
          </div>
        </div>
      </div>

      {deleteTarget && (
        <div
          className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4"
          onClick={() => {
            setDeleteTarget(null);
            setDeleteImpact(null);
          }}
        >
          <div
            className="bg-[#202123] border border-white/10 rounded-xl max-w-md w-full p-5 space-y-3 shadow-2xl"
            onClick={(ev) => ev.stopPropagation()}
          >
            <h3 className="text-sm font-semibold text-white">Delete &ldquo;{deleteTarget.title}&rdquo;?</h3>
            {!deleteImpact ? (
              <p className="text-xs text-[#8e8e8e]">Checking tied memories, tasks, and records...</p>
            ) : (
              <div className="space-y-2 text-xs text-[#b4b4b4]">
                <p>
                  This will permanently remove {deleteImpact.messages} message{deleteImpact.messages === 1 ? "" : "s"}
                  {deleteImpact.pending_proposals > 0
                    ? ` and ${deleteImpact.pending_proposals} pending proposal${deleteImpact.pending_proposals === 1 ? "" : "s"}`
                    : ""}
                  .
                </p>
                {deleteImpact.total_linked_records > 0 ? (
                  <div className="bg-[#303030] border border-rose-500/25 rounded-lg p-3 space-y-1">
                    <div className="text-[11px] font-medium text-rose-300">
                      Tied records that will also be deleted:
                    </div>
                    <ul className="list-disc list-inside text-[11px] text-[#ececec] space-y-0.5">
                      {IMPACT_LABELS.map(({ key, singular, plural }) => {
                        const count = deleteImpact.linked_records[key] || 0;
                        if (!count) return null;
                        return (
                          <li key={key}>
                            {count} {count === 1 ? singular : plural}
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                ) : (
                  <p className="text-[#8e8e8e]">No memories, tasks, or other records are tied to this chat.</p>
                )}
              </div>
            )}
            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => {
                  setDeleteTarget(null);
                  setDeleteImpact(null);
                }}
                className="px-3 py-1.5 rounded-lg bg-[#303030] hover:bg-[#3a3a3a] border border-white/10 text-xs text-[#ececec]"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={deletingChat}
                onClick={confirmDeleteChat}
                className="px-3 py-1.5 rounded-lg bg-rose-600/25 hover:bg-rose-600/40 border border-rose-500/40 text-xs font-medium text-rose-200 disabled:opacity-50"
              >
                {deletingChat ? "Deleting..." : "Delete Chat"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
