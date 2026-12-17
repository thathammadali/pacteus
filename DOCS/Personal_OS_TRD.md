# Pacteus --- Technical Requirements Document (TRD)

**Version:** 0.2\
**Status:** Proposed technical architecture; technology choices are
provisional\
**Related document:** Pacteus PRD v1.2\
**Purpose:** Define the system boundaries, runtime behavior, data
architecture, interfaces, safety model, and implementation requirements
needed to deliver the PRD.

> This TRD deliberately separates architectural requirements from final
> framework selection. LangGraph, Pydantic AI, DSPy, and other agent
> frameworks are candidates, not settled dependencies. The system must
> remain usable if the agent framework or LLM provider is replaced.

------------------------------------------------------------------------

## 1. Technical objectives

The implementation must:

1.  Run locally and continue operating when the main UI is closed.
2.  Maintain durable personal state and recover unfinished work after
    restart.
3.  React to events without continuously invoking an LLM.
4.  Separate observation, reasoning, policy, authorization, and
    execution.
5.  Keep domain logic and user data independent of any agent framework.
6.  Support multiple views over shared records.
7.  Preserve provenance, audit history, and correction paths.
8.  Allow incremental development as a modular monolith.
9.  Keep the user in control of data, monitoring, and autonomous
    actions.

------------------------------------------------------------------------

## 2. Architectural style

### 2.1 Recommended baseline

Use a **local-first modular monolith with event-driven internal
workflows**.

Do not begin with microservices, distributed brokers, Kubernetes, or
multiple autonomous agents. The initial deployment is one user's desktop
machine. Module boundaries should be explicit, but modules should
communicate through typed application interfaces and internal events
rather than network services.

A separate process may be justified for OS-level integrations or desktop
lifecycle requirements, but this should be based on an actual isolation
or reliability need.

### 2.2 Logical architecture

``` text
                 ┌──────────────────────────┐
                 │       INTERFACES         │
                 │ Web UI / Desktop Widget  │
                 └────────────┬─────────────┘
                              │ API
                 ┌────────────▼─────────────┐
                 │       APPLICATION        │
                 │ API / Commands / Queries │
                 └──────┬─────────────┬─────┘
                        │             │
              ┌─────────▼─────┐ ┌─────▼──────────┐
              │ AGENT RUNTIME │ │ EVENT RUNTIME  │
              │ LLM reasoning │ │ Rules / timers │
              │ tool proposals│ │ event routing  │
              └──────┬───────┘ └─────┬──────────┘
                     │               │
              ┌──────▼───────────────▼──────┐
              │       DOMAIN SERVICES       │
              │ Identity / Constitution     │
              │ Tasks / Goals / Ongoing     │
              │ Finance / Relationships     │
              │ History / Core Assessment   │
              │ Planning / Interventions    │
              └──────────────┬──────────────┘
                             │
              ┌──────────────▼──────────────┐
              │       DATA LAYER            │
              │ Relational records          │
              │ Event and audit history     │
              │ Memory and search index     │
              └─────────────────────────────┘

 External/local adapters:
 Activity sources / OS notifications / App controller / LLM provider
```

### 2.3 Critical boundaries

-   **LLM:** Interprets language and context, proposes structured
    actions, explains assessments, and generates natural-language
    messages.
-   **Domain services:** Enforce business rules and own all state
    transitions.
-   **Policy engine:** Determines whether an action is allowed under the
    Constitution, user settings, and permission grants.
-   **Event runtime:** Routes events, evaluates deterministic triggers,
    schedules work, and manages retries.
-   **OS executor:** Performs only explicitly authorized
    operating-system actions.
-   **Database:** Source of truth for structured records and audit
    history.

The LLM must never have direct unrestricted database, filesystem, shell,
or process-control access.

------------------------------------------------------------------------

## 3. Proposed technology candidates

These are candidate technologies for evaluation, not final decisions.

  -------------------------------------------------------------------------
  Concern           Candidate         Reason              Decision status
  ----------------- ----------------- ------------------- -----------------
  Backend language  Python            Strong local AI,    Candidate
                                      data, and OS        
                                      integration         
                                      ecosystem           

  API               FastAPI           Typed HTTP API and  Candidate
                                      async support       

  Data validation   Pydantic          Typed domain        Candidate
                                      boundaries and      
                                      structured model    
                                      outputs             

  Agent interface   Pydantic AI or    Typed tools and     Open
                    custom provider   replaceable model   
                    adapter           integration         

  Workflow          Temporal          Durable workflows,  Preferred
  orchestration                       timers, retries,     candidate
                                      signals, recovery

  Prompt/program    DSPy              Evaluation-driven   Development
  optimization                        prompt/program      tool; runtime
                                      optimization        optional

  Primary database  PostgreSQL        Relational          Candidate
                                      integrity,          
                                      transactions,       
                                      mature migrations   

  Vector search     pgvector          Semantic retrieval  Candidate
                                      alongside           
                                      structured records  

  Cache / fast      Redis             Cache, ephemeral    Required
  coordination                        state, rate limits,
                                      pub/sub              

  Background        Temporal          Durable timers and  Preferred
  scheduling        schedules/workflows recurring work     candidate                             

  Frontend          Next.js           Rich dashboard and  Candidate
                                      conversational UI   

  Desktop shell     Tauri 2           Native window and   Candidate
                                      desktop integration 

  Local model       LM Studio         Existing local      Candidate
  runtime           initially         OpenAI-compatible   
                                      endpoint            

  Activity          ActivityWatch and Separate structured Candidate
  collection        Screenpipe        activity and        
                    adapters          screen-context      
                                      sources             
  -------------------------------------------------------------------------

### 3.1 Framework selection criteria

Evaluate agent frameworks against:

-   Local model compatibility.
-   Typed tool inputs and outputs.
-   Durable workflow state.
-   Human approval and pause/resume behavior.
-   Retries and failure recovery.
-   Observability and testability.
-   Ability to replace the framework.
-   Minimal coupling to storage and business logic.

Do not adopt a framework merely because it is popular. A simple domain
operation should remain a normal application service call.

### 3.2 Provider abstraction

Define an internal model-provider interface. Domain services must not
import a specific LLM vendor or framework.

Support at minimum:

-   Chat completion with structured output.
-   Tool/function calling where supported.
-   Model capability metadata.
-   Timeouts and cancellation.
-   Retry policy.
-   Token/context limits.
-   Provider health checks.

The application must degrade gracefully when the model server is
unavailable. Deterministic tasks, stored data, and basic UI operations
should continue to work.

### 3.3 DSPy for development-time optimization

DSPy is a development and evaluation tool, not the production workflow
engine and not a required runtime dependency.

Use it to optimize narrowly scoped LLM programs such as:

- Extracting tasks, commitments, deadlines, and people from chat.
- Classifying transaction reports and extracting structured fields.
- Mapping activity observations to candidate behavioral labels.
- Assessing whether a user-reported event is relevant to a core.
- Producing concise, constitution-grounded intervention messages.

Required process:

1. Build representative, versioned datasets with expected outputs.
2. Define task-specific metrics, including exact field accuracy,
   constraint compliance, calibration, and false-positive cost.
3. Optimize prompts/programs against a training set.
4. Evaluate on a held-out test set and adversarial examples.
5. Compare optimized programs across the actual target small models.
6. Freeze and version the resulting prompt/program configuration for
   deployment.

Do not optimize one giant prompt for the entire application. Prefer
small, specialized programs with narrow input/output contracts. DSPy
must not be allowed to weaken Constitution rules or bypass deterministic
validation. Production should be able to run the resulting prompts and
schemas without requiring the DSPy optimizer.

### 3.4 Temporal for durable workflows

Temporal is the preferred candidate for workflows that must survive
process restarts, machine restarts, long waits, retries, and human
interaction. Candidate workflows include:

- Daily planning and plan renegotiation.
- Deadline monitoring and escalation.
- Focus-session lifecycle and follow-up.
- Weekly finance and personal reviews.
- Multi-step goal/roadmap updates.
- Intervention sequences that wait for user responses.
- Permissioned enforcement sequences with warning, grace period, and
  final authorization check.

Use Temporal for durable orchestration, not for every ordinary function
call. Domain services remain normal application code. A workflow invokes
those services through stable interfaces and records references to
canonical domain records rather than duplicating them as workflow state.

Workflows must be idempotent. Activities that produce side effects must
use idempotency keys and re-check current authorization immediately
before execution. A workflow replay must not repeat an already completed
side effect. Human approval should be represented as a durable signal or
wait state, with timeout and cancellation behavior explicitly defined.

For a local single-user deployment, validate Temporal's operational
footprint, persistence, backup/restore, and upgrade behavior early. Do
not assume a cloud Temporal service; the initial design targets a
self-hosted/local Temporal deployment. If Temporal proves too heavy for
the target machine, preserve workflow interfaces so a lighter durable
runtime can replace it.

### 3.5 Redis responsibilities

Redis is a required supporting component, but it is not the source of
truth. Intended uses:

- Short-lived cache for frequently retrieved context and computed views.
- Debouncing and coalescing high-frequency activity events.
- Rate limits and intervention cooldown acceleration, backed by
  canonical policy/state in PostgreSQL where loss would matter.
- Pub/sub or stream-based notification to connected UI processes.
- Ephemeral presence, heartbeat, and runtime coordination.
- Short-lived locks where needed, with bounded leases and safe recovery.

Do not store canonical tasks, commitments, financial transactions,
Constitution rules, assessments, or irreplaceable audit events only in
Redis. Do not use Redis as a substitute for Temporal's durable workflow
history. Define persistence, memory limits, eviction policy, and restart
behavior explicitly. Cache loss must be recoverable from PostgreSQL and
other authoritative stores.

### 3.6 Small-LLM-first design requirements

The system should be designed so routine tasks can use small local
models reliably:

- Apply deterministic parsing and filtering before model invocation.
- Retrieve only the context needed for the current task.
- Use short, task-specific prompts and strict structured output schemas.
- Split extraction, classification, assessment, and message generation
  into bounded tasks rather than one broad agent prompt.
- Use confidence thresholds and clarification paths for uncertain
  outputs.
- Keep hard constraints and permission decisions outside the model.
- Maintain evaluation datasets and regression tests for every critical
  model task.
- Route only genuinely complex cases to a stronger model, if available.
- Track token use, latency, schema validity, and task-level accuracy.

The goal is not simply fewer tokens. It is to reduce the reasoning
burden placed on the model through better context selection, explicit
schemas, deterministic business logic, and measured prompt optimization.

------------------------------------------------------------------------

## 4. Backend module boundaries

Suggested package structure:

``` text
personal-os/
├── apps/
│   ├── web/                       # Dashboard and chat
│   └── desktop/                   # Floating companion shell
├── backend/
│   └── app/
│       ├── api/
│       │   ├── routes/
│       │   ├── schemas/
│       │   └── dependencies/
│       ├── application/
│       │   ├── commands/
│       │   ├── queries/
│       │   └── use_cases/
│       ├── agent/
│       │   ├── runtime/
│       │   ├── providers/
│       │   ├── prompts/
│       │   ├── tools/
│       │   └── evaluation/
│       ├── events/
│       │   ├── contracts/
│       │   ├── dispatcher/
│       │   ├── subscriptions/
│       │   └── idempotency/
│       ├── interventions/
│       │   ├── triggers/
│       │   ├── context/
│       │   ├── evaluator/
│       │   ├── policy/
│       │   ├── scheduler/
│       │   ├── delivery/
│       │   └── feedback/
│       ├── constitution/
│       ├── identity/
│       ├── tasks/
│       ├── calendar/
│       ├── goals/
│       ├── ongoing/
│       ├── opportunities/
│       ├── finance/
│       ├── relationships/
│       ├── activity/
│       ├── history/
│       ├── cores/
│       ├── planning/
│       ├── balance/
│       ├── memory/
│       ├── accountability/
│       ├── permissions/
│       ├── integrations/
│       │   ├── activitywatch/
│       │   ├── screenpipe/
│       │   └── os/
│       ├── jobs/
│       └── infrastructure/
├── knowledge/                     # Optional user-readable exports/docs
├── migrations/
├── tests/
├── infrastructure/
└── docs/
```

This is a logical structure, not a requirement to create every directory
on day one. Implement only the modules required by the current phase.

### 4.1 Domain ownership

  -----------------------------------------------------------------------
  Domain                              Owns
  ----------------------------------- -----------------------------------
  Identity                            User profile and editable
                                      personality description

  Constitution                        Rules, values, scopes, exceptions,
                                      versions

  Tasks                               Tasks, status, priority, estimates,
                                      completion

  Calendar                            Time blocks and calendar
                                      projections

  Goals                               Goals, roadmaps, milestones,
                                      dependencies

  Ongoing                             Active projects, roles, events,
                                      initiatives, lifecycle

  Opportunities                       Opportunity records and user
                                      decisions

  Finance                             Income, expenses, categories,
                                      financial goals and reviews

  Relationships                       People/organizations and
                                      relationship-linked commitments

  Activity                            Normalized activity observations
                                      and focus sessions

  History                             Moral events, decisions,
                                      achievements, failures, lifecycle
                                      records

  Cores                               Assessment definitions, evidence
                                      links, assessment snapshots

  Planning                            Schedule proposals and
                                      prioritization

  Balance                             Duration estimates, capacity,
                                      forecast and trade-offs

  Memory                              Context extraction, deduplication,
                                      retrieval, provenance

  Interventions                       Trigger evaluation, timing,
                                      delivery, cooldown, feedback

  Permissions                         Grants, revocation, action policies
                                      and audit

  Integrations                        External/local source adapters

  Agent                               LLM interaction, context assembly,
                                      structured proposals
  -----------------------------------------------------------------------

Do not create a separate AI agent or database per core.

------------------------------------------------------------------------

## 5. Event-driven architecture

### 5.1 Event model

Important state changes and observations should produce typed internal
events.

Example event envelope:

``` json
{
  "event_id": "uuid",
  "event_type": "activity.application_opened",
  "occurred_at": "2026-12-13T20:00:00+05:00",
  "recorded_at": "2026-12-13T20:00:01+05:00",
  "source": "activitywatch",
  "subject_id": "optional-user-or-record-id",
  "correlation_id": "uuid",
  "payload": {
    "application": "Spotify"
  },
  "provenance": {
    "kind": "observed",
    "source_record_id": "optional"
  }
}
```

Event names should be versioned or otherwise evolved compatibly.

Potential event types:

-   `conversation.message_received`
-   `commitment.created`
-   `commitment.updated`
-   `commitment.completed`
-   `commitment.renegotiated`
-   `task.created`
-   `task.completed`
-   `goal.milestone_updated`
-   `ongoing_item.concluded`
-   `finance.transaction_reported`
-   `activity.application_opened`
-   `activity.window_changed`
-   `activity.content_detected`
-   `focus.session_started`
-   `focus.session_ended`
-   `constitution.rule_created`
-   `constitution.rule_updated`
-   `deadline.approaching`
-   `schedule.became_infeasible`

### 5.2 Event processing requirements

-   Events are normalized at adapter boundaries.
-   Event processing is idempotent.
-   Duplicate source events do not create duplicate domain records.
-   Event handlers have explicit retry and failure behavior.
-   Events that require durable follow-up are persisted.
-   Long-running workflows survive process restarts through Temporal workflows.
-   Redis may be used to debounce or fan out transient events, but durable events must be persisted before acknowledgement and recoverable without Redis.
-   Raw observations and derived interpretations are stored separately.
-   Event volume is debounced or aggregated where appropriate.

------------------------------------------------------------------------

## 6. Intervention Engine technical design

The Intervention Engine is a first-class domain module. It decides
whether, when, and how the companion should intervene.

### 6.1 Processing pipeline

``` text
Source event
    ↓
Normalize and deduplicate
    ↓
Match trigger rules
    ↓
Build bounded context
    ↓
Evaluate deterministic policies
    ↓
If ambiguous, request LLM interpretation
    ↓
Apply permission and safety policy
    ↓
Choose: ignore / record / queue / notify / request approval
    ↓
Deliver through companion
    ↓
Record response and outcome
```

### 6.2 Separate evaluation responsibilities

1.  **Constitution Compliance:** Evaluate explicit rules and measurable
    limits.
2.  **Behavioral Evaluation:** Interpret activity in relation to
    context, intent, goals, duration, and workload.
3.  **Recommendation Engine:** Identify useful next actions, including
    work, relationships, health, rest, and permitted recreation.
4.  **Intervention Policy:** Decide urgency, channel, cooldown, and
    delivery time.
5.  **Permission Policy:** Verify that the proposed action is
    authorized.

### 6.3 Deterministic versus LLM evaluation

Use deterministic evaluation for clear machine-checkable rules:

-   A prohibited application is opened.
-   A configured duration limit is exceeded.
-   A deadline reaches a configured threshold.
-   A task is marked complete.
-   A user-defined quiet period begins.

Use LLM reasoning for ambiguous context:

-   Whether an activity appears to be procrastination.
-   Whether a conversation contains a meaningful commitment.
-   Whether a reported event is relevant to Honor or Relationships.
-   Whether an opportunity fits the user's goals.
-   What recommendation best fits a completed schedule.

Do not call an LLM for every screenshot, window change, or timer tick.

### 6.4 Constitution rule representation

A rule should be structured, versioned, and user-approved. Example:

``` json
{
  "rule_id": "uuid",
  "title": "No music",
  "rule_type": "explicit_prohibition",
  "scope": {
    "applications": ["Spotify"],
    "content_categories": ["music"]
  },
  "severity": "high",
  "evaluation_mode": "immediate",
  "exceptions": [],
  "active": true,
  "user_approved": true,
  "version": 1
}
```

This is illustrative. The final schema must support different scopes,
schedules, exceptions, detection confidence, and effective dates.

The rule evaluator should return a structured result:

``` json
{
  "rule_id": "uuid",
  "result": "violation_detected",
  "confidence": 1.0,
  "evidence_ids": ["uuid"],
  "explanation": "Spotify was opened and is explicitly prohibited.",
  "recommended_intervention": "immediate_challenge"
}
```

If content detection is uncertain, return an uncertain result rather
than a false assertion.

### 6.5 Intervention decision record

Every candidate and delivered intervention should be traceable:

-   Triggering event IDs.
-   Relevant Constitution rule IDs.
-   Context summary.
-   Evaluation factors.
-   Confidence.
-   Decision: ignore, record, queue, notify, or request approval.
-   Chosen severity.
-   Cooldown decision.
-   Message shown.
-   User response.
-   Subsequent outcome.

### 6.6 Cooldowns and intervention budget

Maintain cooldowns by event/rule/category, not only a single global
counter. Allow explicitly configured urgent rules to bypass ordinary
cooldowns. Suppress repetitive messages about the same unchanged
condition.

Learn preferences for timing and style, but never silently weaken an
explicit user-approved prohibition.

------------------------------------------------------------------------

## 7. Agent runtime and tool execution

### 7.1 Agent responsibilities

The agent may:

-   Understand user messages.
-   Retrieve relevant context.
-   Extract candidate facts and commitments.
-   Propose typed domain commands.
-   Explain recommendations and assessments.
-   Ask clarifying questions.
-   Summarize historical information.

The agent may not:

-   Write directly to database tables.
-   Run arbitrary shell commands.
-   Read arbitrary files.
-   Terminate arbitrary processes.
-   Grant or expand its own permissions.
-   Turn uncertain inferences into confirmed records.

### 7.2 Command proposal pattern

Use a two-step process:

1.  The LLM returns a typed proposal.
2.  The application validates, authorizes, and executes it through a
    domain service.

Example:

``` json
{
  "command": "finance.record_transaction",
  "arguments": {
    "type": "income",
    "amount_minor": 1500000,
    "currency": "PKR",
    "description": "Freelance project",
    "transaction_date": "2026-12-13"
  },
  "confidence": 0.98,
  "requires_clarification": false
}
```

Use integer minor units for money where practical; do not use
floating-point arithmetic for financial amounts.

A command may be auto-executed only if the user has explicitly
configured that category for automation and the data is sufficiently
unambiguous. Otherwise ask for confirmation or clarification.

### 7.3 Workflow persistence

Temporal is the preferred durable workflow runtime. Workflows should
store stable identifiers and references to canonical domain records,
not copy the entire personal database into workflow state.

Long-running workflows need:

-   Workflow ID and business correlation ID.
-   Workflow type and version.
-   Current state and relevant record references.
-   Pending user question or approval.
-   Timers, retry policy, cancellation, and timeout behavior.
-   Completion, failure, or compensation status.

Activities that mutate domain state must be idempotent. Before an
external or privileged side effect, re-check current permissions and
policy. Workflow history must be backed up and restored as part of the
operational design. Redis may accelerate transient coordination but
must never be the only persistence for workflow state.

------------------------------------------------------------------------

## 8. Data architecture

### 8.1 Source of truth

Use a relational database as the authoritative store for structured
state. The selected LLM framework must not own the canonical memory or
domain records.

Vector search is supplementary and must not replace relational queries
or explicit links.

### 8.2 Initial conceptual entities

The final schema will be refined during implementation. Initial entity
groups:

**Identity and policy** - `user_profile` - `personality_description` -
`constitution` - `constitution_rule` - `constitution_rule_version` -
`permission_grant`

**Planning and execution** - `task` - `commitment` - `calendar_event` -
`goal` - `milestone` - `goal_dependency` - `ongoing_item` -
`ongoing_item_person` - `opportunity`

**People and finance** - `person` - `organization` - `relationship` -
`financial_transaction` - `financial_category` - `financial_goal` -
`financial_review`

**Evidence and history** - `observation` - `activity_session` -
`focus_session` - `conversation` - `message` - `memory_item` -
`evidence` - `moral_event` - `decision_record` - `achievement_record` -
`failure_record` - `core_definition` - `core_assessment` -
`core_assessment_evidence`

**Runtime and audit** - `domain_event` - `workflow` - `scheduled_job` -
`intervention_candidate` - `intervention` - `intervention_feedback` -
`action_audit`

### 8.3 Provenance model

Evidence records should include:

-   Evidence ID.
-   Evidence type.
-   Source type.
-   Source record ID.
-   Occurrence timestamp.
-   Ingestion timestamp.
-   User-confirmed status.
-   Confidence where applicable.
-   Related entities.
-   Retention/privacy classification.

Suggested evidence kinds:

-   `user_report`
-   `direct_observation`
-   `imported_record`
-   `assistant_inference`
-   `user_confirmed_inference`

Never conflate an inference with a direct observation.

### 8.4 Historical snapshots

Core assessments and predictions should be stored as timestamped
snapshots. Do not overwrite history when a score or assessment changes.

The system should be able to answer:

-   What did the assistant assess at that time?
-   Which evidence was available?
-   Which rubric/version was used?
-   Why did the assessment change?

### 8.5 Database integrity

-   Use transactions for multi-record operations.
-   Enforce foreign keys and appropriate uniqueness constraints.
-   Use soft deletion or explicit archival where history must be
    retained.
-   Record audit events for sensitive state changes.
-   Use schema migrations from the beginning.
-   Store timestamps with timezone-aware semantics; normalize
    consistently and retain the user's timezone.

------------------------------------------------------------------------

## 9. Memory subsystem

Memory is not a transcript dump.

### 9.1 Memory lifecycle

``` text
Conversation or event
       ↓
Candidate extraction
       ↓
Classification and provenance
       ↓
Deduplication and conflict check
       ↓
Relevance / retention decision
       ↓
User confirmation if needed
       ↓
Persist structured memory
       ↓
Index for retrieval
```

### 9.2 Memory categories

-   Identity and preferences.
-   Constitution and values.
-   Goals and roadmaps.
-   Projects and ongoing responsibilities.
-   Commitments.
-   People and organizations.
-   Financial records.
-   Important events and decisions.
-   Behavioral patterns.
-   Reflections and lessons.

### 9.3 Retrieval

Retrieve context based on the current task, not the entire personal
history. Use structured queries first for known entities and
constraints; use semantic search for fuzzy recall. Return provenance
with retrieved facts.

### 9.4 Conflict handling

If a new statement conflicts with existing information:

-   Preserve the prior record and its validity period.
-   Determine whether the user is correcting, updating, or describing a
    temporary exception.
-   Ask when the difference matters.
-   Do not silently choose one version.

------------------------------------------------------------------------

## 10. Core assessment subsystem

### 10.1 Assessment structure

Each assessment should include:

-   Core identifier.
-   Assessment timestamp.
-   Rubric version.
-   Summary.
-   Strengths.
-   Areas for improvement.
-   Evidence references.
-   Confidence.
-   Limitations and uncertainty.
-   Recommended actions.

Avoid false precision. Numeric scores should only be used where the
rubric defines a defensible scale and the evidence supports it.
Qualitative states may be more appropriate.

### 10.2 Shared evidence

A single event may be relevant to multiple cores. For example,
fulfilling an organizational commitment may be relevant to Credibility
and Relationships. The assessment engine should reuse the evidence
reference, but each core must explain its own interpretation.

### 10.3 Honor, Discipline, and enforcement separation

- **Honor** is a moral assessment only: integrity, honesty, kindness,
  fairness, and moral responsibility. It must not determine strictness.
- **Discipline** measures consistency of effort and follow-through
  despite resistance. It is the only core permitted to influence the
  assistant's adaptive accountability strictness.
- **Credibility** measures reliability in honoring commitments and
  communicating changes. It is evidence for assessment and planning,
  not an enforcement-level selector.
- Strictness changes are bounded by user-configured floors, ceilings,
  approved policies, and application permissions. Discipline cannot
  grant new permissions or expand the allowlist.
- Every automatic strictness adjustment records the previous level,
  new level, evidence window, rubric version, explanation, and rollback
  path.

### 10.4 Assessment cadence

-   Explicitly reported events may update candidate evidence
    immediately.
-   Core reassessments can occur after meaningful evidence changes or on
    scheduled reviews.
-   Do not recompute every core on every raw activity event.
-   The user must be able to challenge or correct an assessment.

------------------------------------------------------------------------

## 11. Planning, balance, and recommendations

### 11.1 Shared task model

Calendar, Matrix, Daily Queue (if used internally), and Ongoing item
task lists must reference the same task and commitment records. They are
views, not separate copies.

### 11.2 Scheduling inputs

-   Task estimates and uncertainty.
-   Deadlines.
-   Priority and importance.
-   Dependencies.
-   Available time.
-   Existing calendar events.
-   Breaks and recovery.
-   User-defined constraints.
-   Historical duration data.

### 11.3 Duration calibration

Record estimated and actual duration. Use history to improve future
estimates, but account for changes in task type and context. Do not
assume a single historical average is universally applicable.

### 11.4 Post-completion recommendation

When the scheduled queue is empty, generate recommendations using:

-   Active goals and roadmap gaps.
-   Non-urgent commitments.
-   Available time.
-   Recent effort and recovery.
-   Relationship responsibilities.
-   Health needs.
-   Constitution rules.
-   User preferences and permitted recreation.

The best recommendation may be rest. The system must not invent work
solely to maximize activity.

------------------------------------------------------------------------

## 12. Activity collection and interpretation

### 12.1 Adapter model

Each activity source is an adapter that emits normalized observations.
The core application must not depend directly on one collector's
proprietary data model.

Potential sources:

-   Application/window activity.
-   Idle/AFK state.
-   Screen context or OCR, when explicitly enabled.
-   Manual activity reports.
-   Focus session state.

### 12.2 Observation versus interpretation

Example:

-   Observation: `Spotify` became the active application.
-   Interpretation: The user may be listening to music.
-   Policy result: The Constitution prohibits music; an immediate
    challenge is warranted if the configured rule matches this
    observation.

Do not infer the content of a webpage or application unless the source
provides sufficient evidence.

### 12.3 Collection controls

-   Per-source enable/disable.
-   Per-application allow/deny configuration where supported.
-   Clear indicator when screen observation is active.
-   Configurable retention.
-   Pause monitoring.
-   Local storage by default.
-   No collection of arbitrary files or unrelated personal data.

------------------------------------------------------------------------

## 13. Desktop companion and OS integration

### 13.1 Runtime lifecycle

The desktop shell and background agent have separate lifecycles.

-   Hiding or closing the widget does not stop the background runtime.
-   User logout or shutdown stops the runtime cleanly.
-   Startup launches the runtime according to user settings.
-   Runtime health is visible.
-   Restart recovery restores scheduled work and pending workflows.

### 13.2 Window behavior

Support, where the operating system permits:

-   Always-on-top.
-   Position and size persistence.
-   Multiple displays.
-   Compact and expanded layouts.
-   Global shortcut.
-   Native notifications.

Desktop behavior must be evaluated separately for Linux and Windows.
The UI should expose capability-aware behavior rather than pretending
that every operating system provides identical window-management APIs.

| Capability | Linux (Wayland) | Linux (X11) | Windows |
|---|---|---|---|
| Always-on-top | Compositor/toolkit dependent; may be restricted | Generally supported through window-manager hints | Supported through native window flags |
| Global shortcut | Desktop-environment/portal dependent; not universally reliable | Depends on desktop environment and permissions | RegisterHotKey/native registration generally available |
| Absolute window placement | Often restricted or compositor-controlled | Usually available, subject to window manager | Generally available |
| Multi-monitor | Toolkit/compositor APIs; test fractional scaling and monitor changes | XRandR/X11 APIs; test scaling and hotplug | Native display APIs; test DPI scaling and monitor hotplug |
| Startup | XDG autostart or user service; session-specific | XDG autostart or user service | Startup folder or per-user startup registration |
| Notifications | Desktop notification daemon/portal | Desktop notification daemon | Windows notification platform |
| App identification/control | Desktop entry, PID, process metadata; sandbox/Flatpak complicates mapping | PID/process metadata and desktop entry | Process metadata, window handles, packaged-app identity |

On Wayland, do not promise reliable global hooks, arbitrary window
positioning, or cross-application screen inspection. Use supported
portals and compositor APIs where available, and provide graceful
fallbacks. X11 offers more direct window control but has different
security and compatibility trade-offs. Windows should use a dedicated
native adapter for window enumeration, notifications, startup, and
application close requests.

For both platforms, isolate OS integration behind a capability-based
adapter. At startup, detect available capabilities and expose them to
the application. Unsupported features must be visibly marked unavailable
rather than silently emulated with unsafe workarounds.

### 13.3 Application control

Application control must be isolated behind a narrow executor interface.

-   Only explicitly allowlisted user applications may be targeted.
-   No system processes.
-   No arbitrary process names supplied directly by the LLM.
-   Resolve targets against a trusted application registry.
-   Prefer graceful close requests.
-   Warn where configured.
-   Do not destroy unsaved work.
-   Record every action and result.
-   Provide emergency override and a reliable way to disable
    enforcement.

------------------------------------------------------------------------

## 14. API design

Use versioned API routes and typed request/response schemas.

Potential route groups:

``` text
/api/v1/chat
/api/v1/profile
/api/v1/constitution
/api/v1/cores
/api/v1/tasks
/api/v1/commitments
/api/v1/calendar
/api/v1/matrix
/api/v1/ongoing
/api/v1/goals
/api/v1/opportunities
/api/v1/finance
/api/v1/relationships
/api/v1/activity
/api/v1/history
/api/v1/interventions
/api/v1/focus
/api/v1/permissions
/api/v1/settings
/api/v1/export
```

Do not expose database tables as a generic CRUD API. APIs should
represent validated domain operations.

### 14.1 Command and query examples

-   `POST /tasks` --- create a task through a validated domain command.
-   `POST /commitments` --- create a commitment with optional
    person/organization links.
-   `POST /finance/transactions` --- record a transaction.
-   `POST /constitution/rules` --- create a rule requiring user
    approval.
-   `POST /interventions/{id}/feedback` --- record user response.
-   `GET /goals/{id}/trajectory` --- retrieve a goal-specific
    trajectory.
-   `GET /history/activity` --- query activity records.

### 14.2 Real-time updates

The UI should receive relevant changes through a real-time channel or
polling strategy selected during implementation. It must not require a
page reload after every assistant action.

------------------------------------------------------------------------

## 15. Security and authorization model

### 15.1 Least privilege

The agent should not run with more operating-system privileges than
required. Prefer a normal user process and narrow, separately
permissioned integrations.

### 15.2 Permission checks

Every privileged operation must pass through an authorization service
that checks:

-   User permission grant.
-   Target identity.
-   Action type.
-   Current policy.
-   Rule scope and exceptions.
-   Whether fresh confirmation is required.

### 15.3 Filesystem boundary

The agent must not access arbitrary user files. If a future feature
needs file access, it must request access to a specific file or
directory and perform only the authorized operation. No general-purpose
file tools should be exposed to the LLM by default.

### 15.4 Audit

Record:

-   Permission grants and revocations.
-   Constitution changes.
-   Automated state changes.
-   Financial transaction creation and correction.
-   Application-control attempts.
-   User approvals and rejections.
-   Data export and restore operations.

### 15.5 Failure-safe behavior

If the LLM, database, event processor, or permission service is
unavailable:

-   Do not perform unvalidated autonomous actions.
-   Do not bypass policy checks.
-   Preserve pending events where possible.
-   Make failures visible.
-   Allow the user to continue using stored data and basic manual
    functions.

------------------------------------------------------------------------

## 16. Scheduling and background jobs

Background jobs include:

-   First-login daily greeting.
-   Deadline checks.
-   Scheduled reviews.
-   Weekly financial summary.
-   Weekly personal reflection.
-   Delayed intervention delivery.
-   Workflow retries.
-   Memory maintenance.
-   Periodic assessment refresh.

Requirements:

-   Jobs must be durable or reconstructable from authoritative records.
-   Jobs must be idempotent.
-   Timezone and daylight-saving behavior must be handled.
-   Missed jobs after downtime must follow an explicit catch-up policy.
-   Do not execute every missed notification after the machine returns;
    expire or summarize stale notifications appropriately.

------------------------------------------------------------------------

## 17. Observability and diagnostics

Provide structured local logs and an inspectable diagnostic view.

Track:

-   Event ingestion and processing failures.
-   Agent/provider latency and errors.
-   Tool proposal validation failures.
-   Workflow status and retries.
-   Intervention decisions and suppression reasons.
-   Scheduled job status.
-   Permission denials.
-   OS integration health.
-   Database backup and migration status.

Avoid logging unnecessary sensitive conversation content. Logs should
use record IDs and minimized context where possible.

------------------------------------------------------------------------

## 18. Testing strategy

### Unit tests

-   Constitution rule matching.
-   Permission decisions.
-   Task and commitment state transitions.
-   Financial amount parsing and storage.
-   Cooldown and intervention policy.
-   Evidence provenance.
-   Idempotency.

### Integration tests

-   Conversation to structured command.
-   Command validation and persistence.
-   Event to intervention.
-   Activity adapter to normalized observation.
-   Workflow pause/resume.
-   Scheduled job recovery.
-   Export and restore.

### LLM evaluation tests

Maintain a versioned evaluation dataset for:

-   Commitment extraction.
-   Financial transaction extraction.
-   Goal and milestone extraction.
-   Honor/relationship evidence classification.
-   Procrastination interpretation.
-   Recommendation quality.
-   Constitution-rule ambiguity.

Evaluate false positives as well as missed detections. A model update
must not silently change the meaning of a Constitution rule.

### Safety tests

-   Attempted unauthorized file access.
-   Attempted arbitrary shell execution.
-   Attempted system-process termination.
-   Revoked permission.
-   Uncertain content detection.
-   Duplicate event delivery.
-   Database or model server unavailable.
-   User emergency override.

### End-to-end scenarios

1.  User reports income; transaction is recorded once and appears in
    weekly review.
2.  User reports a commitment involving an organization; it links to the
    Ongoing item and relevant people.
3.  User opens an explicitly prohibited application; an immediate
    challenge is delivered.
4.  User opens a general website but prohibited content is not
    confidently detected; the system does not falsely claim a violation.
5.  User finishes all tasks; the assistant recommends a contextually
    appropriate next action, including rest if appropriate.
6.  User remains in an application after its original purpose has ended;
    the system evaluates context and duration before challenging.
7.  User closes the desktop widget; background event processing
    continues.
8.  The machine restarts during a workflow; the workflow resumes without
    duplicating side effects.
9.  User revokes application-control permission; subsequent attempts are
    denied.
10. A core assessment changes; the system can show the evidence and
    rubric version responsible.

------------------------------------------------------------------------

## 19. Deployment and operations

### Initial deployment assumptions

-   Single-user desktop installation.
-   Local database and model endpoint.
-   No VPS or remote sync requirement.
-   Linux is the first implementation target; Windows is a required supported target for the desktop architecture and must be evaluated in parallel through an OS capability matrix and proof-of-concept tests.
-   Desktop and backend can be started automatically at user login.
-   Local backups are supported.

Containerization may be used for services where it simplifies setup, but
the desktop shell and OS integrations must be tested outside assumptions
that only work inside containers.

### Backup and restore

Support:

-   Database backup.
-   Export of user-readable records.
-   Structured JSON export.
-   Restore validation.
-   Schema migration compatibility.
-   Clear backup status.

Export is not synchronization. Multi-device sync is a separate future
feature requiring authentication, encryption, conflict handling, and
synchronization semantics.

------------------------------------------------------------------------

## 20. Implementation sequence

### Technical Phase 0 --- Architecture proof

-   Confirm local API and model-provider compatibility.
-   Test structured tool outputs with selected local models.
-   Validate database migrations and transaction model.
-   Test desktop window behavior on the target Linux session.
-   Prove background service startup and restart recovery on Linux; run a Windows desktop-shell feasibility spike.
-   Prototype event delivery and idempotency.
-   Benchmark self-hosted Temporal resource usage and recovery on the target machine.
-   Validate Redis persistence, eviction, reconnect, and cache-loss behavior.
-   Build a DSPy evaluation/optimization loop for at least two critical small-model tasks.

### Technical Phase 1 --- Domain foundation

-   Identity and Constitution.
-   Tasks and commitments.
-   Goals and milestones.
-   Ongoing items.
-   Chat-to-command pipeline.
-   Database and audit history.
-   Calendar and Matrix projections.
-   Export and backup.

### Technical Phase 2 --- Event and intervention foundation

-   Event contracts and dispatcher.
-   Trigger registry.
-   Deterministic Constitution evaluator.
-   Intervention records, cooldowns, and delivery.
-   User feedback.
-   Temporal workflow definitions for durable jobs and long-running processes.
-   Redis-backed ephemeral cache, event coalescing, and UI fan-out.

### Technical Phase 3 --- Desktop and activity

-   Floating companion.
-   Startup lifecycle.
-   Activity adapters.
-   Focus sessions.
-   Context-aware interventions.

### Technical Phase 4 --- Evidence and assessment

-   Memory lifecycle.
-   Evidence/provenance model.
-   Core assessment engine.
-   Moral and decision history.
-   Relationship and finance modules.

### Technical Phase 5 --- Planning and autonomy

-   Balance engine.
-   Post-completion recommendations.
-   Behavioral duration analysis.
-   Trajectory and scenario projections.
-   Discipline-based adaptive strictness; Honor remains moral-only.
-   Permissioned application executor.

------------------------------------------------------------------------

## 21. Architecture acceptance criteria

The technical architecture is acceptable when:

1.  The LLM provider and agent framework can be replaced without
    migrating core user data.
2.  The system can process deterministic events without an LLM call.
3.  The system can recover pending workflows after restart.
4.  The same task or commitment is represented once and displayed in
    multiple views.
5.  Every assessment can reference its evidence and rubric version.
6.  Every intervention can explain its trigger and decision.
7.  Every privileged action is checked by a permission service and
    audited.
8.  Uncertain interpretation is not stored as confirmed fact.
9.  Duplicate events do not duplicate side effects.
10. The desktop UI can close while the background runtime remains
    active.
11. The system remains useful when the local LLM is unavailable.
12. Data can be exported and restored without dependence on the agent
    framework.
13. Temporal workflows resume safely after restart and do not duplicate side effects.
14. Redis loss or restart does not destroy canonical records or durable workflow state.
15. Small-model task quality is measured with versioned evaluation datasets and regression tests.
16. Honor assessments cannot change enforcement strictness; Discipline-based adjustments are bounded and auditable.
17. Linux Wayland, Linux X11, and Windows capabilities are detected and tested independently.

------------------------------------------------------------------------

## 22. Open technical decisions

These decisions should be made after reviewing the requirements and
running small proofs of concept:

1.  **Agent runtime/framework:** Pydantic AI, LangGraph, a combination, or a thin custom runtime; keep it replaceable.
2.  **Temporal deployment:** Self-hosted Temporal footprint, persistence backend, packaging, and recovery on a single-user desktop. Temporal is the preferred candidate, pending proof of concept.
3.  **Redis deployment:** Native service versus container, persistence settings, memory limits, and lifecycle management. Redis is required; its exact deployment mode remains open.
4.  **Database deployment:** Native local PostgreSQL versus containerized PostgreSQL.
5.  **Desktop shell:** Tauri 2 versus alternatives, plus Wayland/X11/Windows capability behavior.
6.  **Local inference:** LM Studio compatibility, model selection, structured-output reliability, routing, and fallback behavior.
7.  **DSPy workflow:** Dataset format, metrics, optimization strategy, and artifact/version management. DSPy is a development-time optimization candidate.
8.  **Memory retrieval:** PostgreSQL full-text search plus pgvector, and whether additional indexing is needed.
9.  **Activity collection:** Which ActivityWatch and Screenpipe data is necessary and supported on each OS.
10. **Real-time UI:** WebSocket, server-sent events, Redis pub/sub, or a combination.
11. **Packaging and updates:** Installation, service startup, migrations, backups, and safe application updates.

These are implementation decisions, not reasons to delay the domain
model and safety boundaries.

------------------------------------------------------------------------

## 23. Final technical principle

The architecture must preserve this pipeline:

``` text
OBSERVATION
    ↓
NORMALIZATION
    ↓
INTERPRETATION
    ↓
ASSESSMENT
    ↓
RECOMMENDATION
    ↓
AUTHORIZATION
    ↓
EXECUTION
    ↓
AUDIT AND FEEDBACK
```

The LLM contributes intelligence, but the application owns state, rules,
permissions, and execution.

Build a dependable personal system first. Add autonomy only when the
evidence model, policy engine, and recovery mechanisms are reliable.
