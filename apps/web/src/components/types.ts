export type ConversationKind =
  | "daily"
  | "onboarding"
  | "planning"
  | "learning"
  | "working"
  | "reflection"
  | "custom"
  | "general";

export interface InterventionSourceContext {
  source_conversation_id?: string;
  source_conversation_kind?: string;
  source_conversation_label?: string;
  source_conversation_title?: string;
  source_message_id?: string;
  source_excerpt?: string;
  source_record_type?: string;
  source_record_id?: string;
  reason?: string;
  local_date?: string;
}

export interface HealthStatus {
  status: string;
  database: string;
  database_error?: string | null;
  database_logs?: string[];
  cache_mode: string;
  llm_available: boolean;
  llm_model: string;
  llm_available_models: string[];
  llm_error?: string | null;
  embedding_error?: string | null;
}

export interface ChatWorkStep {
  id: string;
  label: string;
  status: "running" | "done";
  thinking?: boolean;
  duration_seconds?: number | null;
  detail?: string | null;
}

export interface ChatWorkTrace {
  summary: string;
  used_reasoning: boolean;
  elapsed_seconds: number;
  steps: ChatWorkStep[];
  reasoning_text?: string | null;
}

export interface LiveChatProgress {
  conversation_id: string;
  status: "running" | "done";
  current_label?: string | null;
  is_thinking?: boolean;
  elapsed_seconds: number;
  steps: ChatWorkStep[];
}

export interface ChatMessage {
  id: string;
  conversation_id: string;
  role: "user" | "assistant" | "system";
  message_type?: "user" | "assistant" | "intervention" | string;
  content: string;
  metadata_json: Record<string, unknown>;
  created_at: string;
}

export type MascotState =
  | "sleeping"
  | "waking"
  | "idle"
  | "listening"
  | "thinking"
  | "curious"
  | "patient"
  | "concerned"
  | "impatient"
  | "happy"
  | "angry"
  | "celebrating"
  | "working";

export type InterventionMode = "rapid" | "balanced" | "smooth";

export interface ActiveInterventionInfo {
  id: string;
  category: string;
  level: number;
  urgency: string;
  lifecycle_state: string;
  is_critical: boolean;
  requires_response: boolean;
  version: number;
  message: string;
  message_id?: string | null;
  resolution_reason?: string | null;
  source_context?: Record<string, unknown>;
  updated_at?: string | null;
}

export interface ActiveTaskEngagementInfo {
  id: string;
  task_id: string;
  task_title?: string | null;
  task_status?: string | null;
  state: string;
  estimated_minutes: number;
  expected_progress_pct: number;
  reported_progress_pct: number;
  reported_progress_note?: string | null;
  check_count: number;
  intervention_mode: InterventionMode;
  started_at?: string | null;
  last_check_at?: string | null;
  next_check_at?: string | null;
}

export interface CompanionStateData {
  conversation_id?: string | null;
  daily_date?: string | null;
  current_message_id?: string | null;
  display_text: string;
  is_summary_in_chat: boolean;
  requires_response: boolean;
  response_prompt?: string | null;
  mascot_state: MascotState;
  intervention_mode: InterventionMode;
  pending_interventions_count: number;
  deferred_count: number;
  active_intervention?: ActiveInterventionInfo | null;
  active_engagement?: ActiveTaskEngagementInfo | null;
  updated_at?: string | null;
}

export interface ProposalRevision {
  version: number;
  updated_at: string;
  summary: string;
  action?: string;
}

export interface CommandProposal {
  id: string;
  conversation_id: string;
  message_id: string;
  command_type: string;
  arguments_json: Record<string, unknown>;
  status: "pending_approval" | "needs_clarification" | "approved" | "rejected" | "auto_executed";
  rationale: string;
  created_record_id?: string | null;
  revision_count?: number;
  revision_history?: ProposalRevision[];
  created_at: string;
}

export interface SubtaskItem {
  title: string;
  done: boolean;
}

export interface TaskItem {
  id: string;
  title: string;
  description?: string | null;
  kind: "task" | "commitment" | "event";
  status: string;
  is_important: boolean;
  is_urgent_override?: boolean | null;
  due_at?: string | null;
  scheduled_start?: string | null;
  scheduled_end?: string | null;
  estimated_minutes?: number | null;
  counterparty?: string | null;
  person_id?: string | null;
  organization_id?: string | null;
  ongoing_item_id?: string | null;
  subtasks?: SubtaskItem[];
  provenance: string;
}

export interface ReminderItem {
  id: string;
  title: string;
  message?: string | null;
  remind_at: string;
  status: "scheduled" | "triggered" | "dismissed" | "cancelled" | string;
  urgency: "low" | "medium" | "high" | string;
  recurrence?: string | null;
  source_conversation_id?: string | null;
  source_message_id?: string | null;
  triggered_at?: string | null;
  triggered_intervention_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface MatrixData {
  do_now: TaskItem[];
  schedule: TaskItem[];
  delegate: TaskItem[];
  eliminate: TaskItem[];
}

export interface MilestoneItem {
  id: string;
  goal_id: string;
  title: string;
  verification_status: "unverified" | "probable_complete" | "verified_complete";
}

export interface GoalItem {
  id: string;
  title: string;
  description?: string | null;
  motivation?: string | null;
  kind: string;
  status: string;
  target_phrase?: string | null;
  progress_percent: number;
  milestones: MilestoneItem[];
  direction?: string | null;
  tasks_open?: number;
  tasks_completed?: number;
  minutes_invested?: number;
}

export interface AgentPreferences {
  response_length: "short" | "balanced" | "detailed";
  include_references: boolean;
  tone: string;
  proactivity: string;
  custom_rules: string[];
}

export interface OnboardingQuestion {
  id: string;
  section: "core" | "subjective" | string;
  core_slug?: string | null;
  objective: boolean;
  title: string;
  prompt: string;
  note_placeholder?: string;
  options: { value: string; label: string; state?: string }[];
  answered?: boolean;
}

export interface OnboardingState {
  conversation_id: string;
  is_protected: boolean;
  total_questions: number;
  answered_count: number;
  completed: boolean;
  answered_ids: string[];
  next_question: OnboardingQuestion | null;
  questions: OnboardingQuestion[];
  persona_schema_version?: string;
  chatgpt_import_prompt?: string;
}

export interface DistractionRule {
  id: string;
  title: string;
  description: string;
  rule_type: string;
  applications: string[];
  content_patterns: string[];
  trigger_mode: "always" | "during_focus" | "when_urgent_due" | "after_minutes" | string;
  grace_minutes: number;
  severity: string;
  exceptions: string[];
  active: boolean;
  user_approved: boolean;
  allow_close: boolean;
  version: number;
}

export interface OngoingItem {
  id: string;
  name: string;
  description?: string | null;
  category: string;
  status: string;
  start_date: string;
  conclusion_notes?: string | null;
  associated_people?: string[];
  associated_orgs?: string[];
}

export interface OpportunityItem {
  id: string;
  title: string;
  description?: string | null;
  category: string;
  fit_assessment: string;
  blockers: string[];
  user_decision: string;
}

export interface ConstitutionRule {
  id: string;
  title: string;
  description: string;
  rule_type: string;
  scope: Record<string, unknown>;
  exceptions: string[];
  severity: string;
  active: boolean;
  user_approved: boolean;
  version: number;
}

export interface CoreSummary {
  definition: {
    slug: string;
    name: string;
    meaning: string;
    controls_strictness: boolean;
  };
  latest_assessment: {
    id: string;
    qualitative_state: string;
    score?: number;
    previous_score?: number;
    delta?: number;
    impact_scale?: string;
    event_source?: string;
    summary: string;
    rubric_version: string;
    confidence: string;
    uncertainty_note: string;
    assessed_at: string;
  } | null;
}

export interface FocusSession {
  id: string;
  label: string;
  status: "active" | "paused" | "ended";
  started_at: string;
  elapsed_seconds: number;
  pause_count: number;
}

export interface InterventionItem {
  id: string;
  category: string;
  level: number;
  urgency: string;
  decision: string;
  message: string;
  explanation: string;
  source_context?: InterventionSourceContext;
  created_at: string;
}
