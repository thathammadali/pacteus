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
  llm_provider?: string;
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
  status: "pending_approval" | "needs_clarification" | "approved" | "rejected" | "auto_executed" | "undone";
  rationale: string;
  created_record_id?: string | null;
  revision_count?: number;
  revision_history?: ProposalRevision[];
  created_at: string;
  /** The assistant saved this itself (or it was approved) and it can be reversed. */
  undoable?: boolean;
}

/** What the agent did in one turn (message.metadata_json.agent). */
export interface AgentTurnMeta {
  engine?: string;
  thoughts?: string[];
  actions?: { tool: string; label: string; ok: boolean; proposal_id?: string | null; undoable?: boolean; kind?: string }[];
  tools_used?: string[];
  memory_updates?: string[];
  sources?: { title: string; url: string }[];
}

export interface AgentSettings {
  autonomy: "undo" | "ask";
  memory: boolean;
  about: string | null;
  about_updated_at?: string | null;
  mentor: { enabled: boolean; notify: boolean; bubble: boolean; speak: boolean; phone: boolean };
  web: { enabled: boolean; provider: "duckduckgo" | "brave" | "tavily" | "searxng"; url: string; has_key: boolean };
}

export interface MentorSignal {
  key: string;
  kind: string;
  priority: number;
  facts: string;
  ask: string;
  praise: boolean;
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
  goal_id?: string | null;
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
  task_id?: string | null;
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
  goal_id?: string | null;
  milestone_id?: string | null;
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

// ---- Model vendor settings (/api/v1/llm/*) -------------------------------------------------------------------
export type LLMProviderId = "lmstudio" | "ollama" | "openai" | "anthropic" | "gemini" | "mistral" | "openrouter" | "groq";

export interface LLMProviderInfo {
  id: LLMProviderId;
  label: string;
  kind: "local" | "cloud";
  default_base_url: string;
  default_model: string;
  needs_key: boolean;
  supports_embeddings: boolean;
  default_embedding_model: string | null;
  note: string;
}

export interface LLMProviderConfig {
  model: string;
  base_url: string;
  embedding_model: string | null;
  has_key: boolean;
  key_source: "env" | "saved" | "none";
  key_hint: string | null;
}

export interface BuiltinEmbeddingModel {
  id: string;
  label: string;
  size_mb: number;
  note: string;
}

/** The embedder that runs inside the Pacteus server (no LM Studio or vendor needed for memory search). */
export interface BuiltinEmbedding {
  model: string;
  models: BuiltinEmbeddingModel[];
  keep_loaded_s: number;
  installed: boolean;
  downloaded: boolean;
  loaded: boolean;
  loaded_model: string | null;
  state: "idle" | "downloading" | "ready" | "error";
  message: string;
}

export interface LLMTuningSummary {
  measured_at: string | null;
  structured: "native" | "prompted";
  no_think: boolean;
  sampling: string | null;
  score: string | null;
  notes: string[];
}

export interface LLMTuneStatus {
  state: "idle" | "running" | "done" | "error" | "cancelled";
  phase: string;
  done: number;
  total: number;
  lines: string[];
  error: string;
  seconds: number;
  provider?: LLMProviderId;
  model?: string;
  local?: boolean;
  profile?: LLMTuningSummary | null;
}

export interface LLMConfig {
  provider: LLMProviderId;
  model: string;
  /** Use what "Tune for this model" measured for the chat model. */
  adapt_text_to_model: boolean;
  text_tuning: LLMTuningSummary | null;
  builtin_embedding: BuiltinEmbedding;
  embedding_provider_choice: string; // auto | builtin | off | <provider id>
  embedding_provider: LLMProviderId | "builtin" | null; // what "auto" resolved to; null = off
  embedding_model: string;
  embedding_dim: number;
  providers: Record<LLMProviderId, LLMProviderConfig>;
}

export interface LLMConfigUpdate {
  provider?: LLMProviderId;
  model?: string;
  base_url?: string;
  /** Write-only. "" removes the saved key. Omit to leave it unchanged. */
  api_key?: string;
  embedding_provider?: string;
  embedding_model?: string;
  embedding_keep_loaded_s?: number;
  adapt_text_to_model?: boolean;
}

export interface LLMTestRequest {
  provider?: LLMProviderId;
  base_url?: string;
  api_key?: string;
  model?: string;
  deep?: boolean;
}

export interface LLMTestResult {
  ok: boolean;
  provider: LLMProviderId;
  error?: string;
  models: string[];
  embedding_models: string[];
  model_found?: boolean | null;
  latency_ms?: number;
  completion_ok?: boolean;
  completion_ms?: number;
  tokens?: number;
}

// ---- Voice input (/api/v1/stt/*) ------------------------------------------------------------------------------
export type STTEngineId = "local" | "openai" | "gemini";

export interface STTEngineInfo {
  id: STTEngineId;
  label: string;
  kind: "local" | "cloud";
  needs_key: boolean;
  models: string[];
  note: string;
  has_key?: boolean;
  key_source?: "env" | "saved" | "none";
}

export interface STTLocalStatus {
  installed: boolean;
  downloaded: boolean;
  loaded: boolean;
  loaded_model: string | null;
  state: "idle" | "downloading" | "loading" | "ready" | "error";
  message: string;
}

export interface STTConfig {
  engine: STTEngineId;
  model: string;
  models: Record<STTEngineId, string>;
  language: string;
  silence_ms: number;
  max_seconds: number;
  keep_loaded_s: number;
  engines: STTEngineInfo[];
  local: STTLocalStatus;
}

export interface STTConfigUpdate {
  engine?: STTEngineId;
  model?: string;
  language?: string;
  silence_ms?: number;
  max_seconds?: number;
  keep_loaded_s?: number;
}

// ---- Voice output (text-to-speech) ----
export type TTSEngineId = "local" | "openai" | "gemini";
export type TTSMode = "off" | "voice" | "always";

export interface TTSEngineInfo {
  id: TTSEngineId;
  label: string;
  kind: "local" | "cloud";
  needs_key: boolean;
  models: string[];
  voices: string[];
  note: string;
  has_key?: boolean;
  key_source?: string | null;
}

export interface TTSLocalStatus {
  installed: boolean;
  downloaded: boolean;
  loaded: boolean;
  loaded_voice: string | null;
  state: "idle" | "downloading" | "ready" | "error";
  message: string;
}

export interface TTSConfig {
  mode: TTSMode;
  engine: TTSEngineId;
  model: string;
  voice: string | null;
  models: Record<string, string>;
  voices: Record<string, string>;
  speed: number;
  max_chars: number;
  keep_loaded_s: number;
  engines: TTSEngineInfo[];
  local: TTSLocalStatus;
}

export interface TTSConfigUpdate {
  mode?: TTSMode;
  engine?: TTSEngineId;
  model?: string;
  voice?: string;
  speed?: number;
  max_chars?: number;
  keep_loaded_s?: number;
}

// ---- Screen assistant ----
export type ScreenControl = "off" | "ask" | "auto";

export interface ScreenVisionInfo {
  provider: LLMProviderId;
  provider_label: string;
  kind: "local" | "cloud";
  model: string;
  ready: boolean;
  looks_capable: boolean;
  uses_chat_model: boolean;
  sends_to_cloud: boolean;
}

export interface ScreenAssistantConfig {
  control: ScreenControl;
  vision_provider: LLMProviderId | "auto";
  vision_model: string;
  /** Failed tries (not steps) before the assistant gives up. A task has no step limit. */
  max_retries: number;
  /** Use app integrations (shortcuts and commands) where one exists, before looking at the screen. */
  integrations: boolean;
  /** Ids of integrations switched off. */
  disabled_integrations: string[];
  /** Let integrations you added yourself run programs. Built-in ones are always allowed to. */
  integration_commands: boolean;
  confirm_sensitive: boolean;
  refine_pointing: boolean;
  /** Use what "Tune for this model" measured (picture size, output mode, coordinates, pointing method). */
  adapt_to_model: boolean;
  /** What was measured for the current vision model, or null when it has not been tuned yet. */
  tuning: ScreenTuningSummary | null;
  vision: ScreenVisionInfo;
  levels: { id: ScreenControl; label: string; note: string }[];
}

export interface ScreenIntegrationAction {
  id: string;
  title: string;
  params: string[];
  runs_program: boolean;
}

export interface ScreenIntegrationItem {
  id: string;
  name: string;
  description: string;
  version: string;
  author: string;
  source: string;
  path: string;
  /** Built in: may run programs without the "my own integrations" switch. */
  trusted: boolean;
  overrides_builtin: boolean;
  apps: string[];
  platforms: string[];
  has_launch: boolean;
  actions: ScreenIntegrationAction[];
  runs_programs: boolean;
  vision_notes: boolean;
  enabled: boolean;
}

export interface ScreenIntegrationsInfo {
  enabled: boolean;
  commands_allowed: boolean;
  /** Where your own integration files go. */
  folder: string;
  items: ScreenIntegrationItem[];
  problems: string[];
}

export interface ScreenTuningSummary {
  measured_at: string | null;
  format: "schema" | "object" | "none";
  max_side: number;
  coords: string;
  pointing: "direct" | "verify" | "zoom";
  step_s: number | null;
  notes: string[];
}

export interface ScreenTuneStatus {
  state: "idle" | "running" | "done" | "error" | "cancelled";
  phase: string;
  done: number;
  total: number;
  lines: string[];
  error: string;
  seconds: number;
  model?: string;
  provider?: LLMProviderId;
  profile?: ScreenTuningSummary | null;
}

export interface ScreenAssistantUpdate {
  control?: ScreenControl;
  vision_provider?: LLMProviderId | "auto";
  vision_model?: string;
  max_retries?: number;
  integrations?: boolean;
  disabled_integrations?: string[];
  integration_commands?: boolean;
  confirm_sensitive?: boolean;
  refine_pointing?: boolean;
  adapt_to_model?: boolean;
}

export interface ScreenModelsResult {
  ok: boolean;
  provider: LLMProviderId;
  models: { id: string; vision: boolean }[];
  error?: string;
}


// ---------------------------------------------------------------------------------------------------- MCP servers
export type McpMode = "allow" | "ask" | "deny";

export interface McpTool {
  name: string;
  title: string;
  description: string;
  read_only: boolean | null;
  destructive: boolean | null;
  /** What happens when something calls it, given the server's default and any per-tool choice. */
  decision: McpMode;
}

export interface McpServer {
  name: string;
  title: string;
  description: string;
  transport: "stdio" | "http" | "sse";
  command: string;
  args: string[];
  url: string;
  cwd: string;
  /** Names of environment variables and whether each has a value. Values are never returned. */
  env: Record<string, boolean>;
  headers: Record<string, boolean>;
  secret_names: string[];
  /** Placeholders copied from another editor that still need a value (the server cannot be switched on until they are filled). */
  needs_input: string[];
  enabled: boolean;
  running: boolean;
  source: "manual" | "import" | "bundle" | "registry";
  policy: { default: "auto" | "ask" | "allow" | "deny"; tools: Record<string, McpMode> };
  /** null until the server has been started once. */
  tools: McpTool[] | null;
  /** Is it really linked? linked = started and listed its tools; failed = could not (see error); unknown = not checked yet. */
  health?: {
    state: "linked" | "failed" | "unknown" | "off";
    tools?: number;
    error?: string;
    checked_at?: string;
    last_used?: { tool: string; ok: boolean; at: string; error?: string };
  };
}

export interface McpInfo {
  servers: McpServer[];
  runtimes: Record<string, boolean>;
  bundles_dir: string;
}

export interface McpDiscovered {
  found: { id: string; label: string; path: string; servers: string[]; problems: string[] }[];
}

export interface McpImportPreview {
  where: string;
  problems: string[];
  notes: Record<string, string[]>;
  servers: (McpServer & { exists: boolean })[];
}

export interface McpBundleInfo {
  name: string;
  title: string;
  version: string;
  description: string;
  author: string;
  server_type: string;
  platforms: string[];
  tools: string[];
  problems: string[];
  warnings: string[];
  privacy_policies: string[];
  user_config: {
    key: string;
    title: string;
    description: string;
    type: "string" | "number" | "boolean" | "directory" | "file";
    required: boolean;
    sensitive: boolean;
    default: unknown;
    multiple: boolean;
  }[];
}

export interface McpRegistryResult {
  name: string;
  title: string;
  description: string;
  version: string;
  repository: string;
  options: { label: string; server: Record<string, unknown> }[];
}
