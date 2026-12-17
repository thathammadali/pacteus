# Pacteus Daily Chat & Persistent Companion

## Implementation Plan

**Status:** Proposed implementation specification\
**Scope:** Daily Chat, interventions, task engagement, minimized mascot
companion, and intervention modes.

------------------------------------------------------------------------

## 1. Product Goal

Build one continuous daily conversation between the user and Pacteus,
presented through two synchronized interfaces:

1.  **Main window:** The complete Daily Chat, including conversation
    history, detailed responses, interventions, and the mascot displayed
    beside Pacteus's messages.
2.  **Minimized companion:** The animated mascot, its current persistent
    speech bubble, and a response bubble when Pacteus is waiting for the
    user.

These are two presentations of the **same conversation and state**. The
minimized companion is not a separate chatbot, notification feed, or
second conversation.

The speech bubble is persistent and state-driven. It changes when
Pacteus has a new message or its current communication needs to be
updated. It must not disappear after an arbitrary timeout.

## 2. Core Product Principles

-   One Daily Chat per day.
-   One source of truth for messages and conversation state.
-   The mascot's speech bubble always corresponds to a message or
    current communication state in Daily Chat.
-   User responses from either interface enter the same conversation.
-   Interventions are special conversational messages that require
    attention or resolution.
-   Pacteus continues observing the user while waiting for a response.
-   Only one active task is the primary focus at a time.
-   Task monitoring and intervention scheduling are based on task
    context, not arbitrary repeated timers.
-   Critical interventions override the selected routine intervention
    mode.
-   The LLM handles language and contextual understanding; deterministic
    backend logic handles state, queues, timing, and enforcement.

## 3. User Experience

### 3.1 Main Window

The main window contains:

-   Daily Chat history.
-   User and Pacteus messages.
-   Visually distinct intervention messages (retain the existing orange
    treatment).
-   The mascot displayed near Pacteus's messages on the left.
-   Normal chat input and existing detailed conversation functionality.

Detailed explanations and lists belong in Daily Chat. The mascot bubble
should remain concise.

### 3.2 Minimized Companion

When the main window is minimized, show only:

-   Animated mascot.
-   Persistent Pacteus speech bubble.
-   User response bubble when a response is required.
-   Appropriate mascot expression and animation.

Do not show the existing floating chat box in this presentation.
Preserve the existing window positioning, dragging, resizing,
multi-monitor, visibility, and z-index behavior unless a change is
explicitly required for this companion presentation.

### 3.3 Persistent Speech Bubble

The speech bubble is a live projection of the current Pacteus
communication.

Examples:

-   `Good morning! You have 5 tasks pending for tomorrow.`
-   `Let's start with this task: [task description]`
-   `Get started. I'll check on you.`
-   `What's the progress on this task?`
-   `Answered in the chat!`

Rules:

1.  Do not auto-dismiss the bubble after five seconds.
2.  Keep the current relevant message visible until a new message or
    state transition replaces it.
3.  If a message is too long or requires detail, use a concise preview
    or `Answered in the chat!` in the companion while retaining the full
    message in Daily Chat.
4.  Do not create a second message just to populate the bubble. Link the
    bubble to the corresponding Daily Chat message or communication
    state.
5.  If a new message supersedes the current bubble, update the bubble to
    the new message.
6.  A user response bubble appears when Pacteus is explicitly waiting
    for input. It should disappear when the response is submitted or the
    prompt is otherwise resolved.
7.  Do not show stale response prompts after their associated
    intervention or question has been resolved.
8.  If the companion is not currently waiting for a response, do not
    display an empty or misleading response bubble.

### 3.4 Example Interaction

1.  User opens Pacteus for the first time that day.
2.  Pacteus wakes from its sleeping state.
3.  Daily Chat receives a greeting intervention:
    `Good morning! You have 5 tasks pending for tomorrow.`
4.  The same message appears in the persistent mascot bubble. A response
    bubble appears below it.
5.  User asks: `Which ones?`
6.  Pacteus provides the detailed task list in Daily Chat. The companion
    bubble displays `Answered in the chat!`
7.  User asks: `Tell me the one we should do first.`
8.  Pacteus recommends a task, explaining the choice in Daily Chat and
    showing a concise recommendation in the companion.
9.  User agrees.
10. Pacteus sets that task as the active focus and says:
    `Alright! Get started. I'll check on you.`
11. The mascot transitions into its working/observing state.
12. After an interval calculated from task context and the selected
    intervention mode, Pacteus asks for progress.
13. User responds. Pacteus evaluates the response, updates task
    engagement information, and schedules the next appropriate check.
14. When the task is completed, Pacteus acknowledges it and helps
    determine the next step.

------------------------------------------------------------------------

## 4. Message and Conversation Model

Use the existing message storage and chat infrastructure wherever
possible. Extend it rather than creating a separate companion
conversation.

### 4.1 Message Types

At minimum, distinguish:

-   `user`
-   `assistant`
-   `intervention`

Retain existing message fields and conventions where possible.

An intervention is a special Daily Chat message with its own lifecycle
and metadata. It is not merely an orange-styled ordinary message.

### 4.2 Message-to-Companion Projection

The companion presentation should reference the underlying message, for
example through:

-   `message_id`
-   `display_text` or a generated concise preview
-   `requires_response`
-   `companion_state`
-   `updated_at`

The exact schema should follow the existing project conventions.

Do not store a duplicate copy of the conversation for the minimized
companion. A short display string may be stored as presentation metadata
if necessary, but it must remain associated with the canonical message.

### 4.3 Response Evaluation

When a user responds:

1.  Identify the active question or intervention.
2.  Determine whether the response addresses it.
3.  Determine whether clarification is needed.
4.  Determine whether the response also answers any deferred question.
5.  Resolve only the conversational obligation(s) actually answered.
6.  Generate a normal Pacteus reply only when a reply is useful or
    necessary.

Do not assume every user message answers the active intervention. For
example, replying `I'm working on my assignment` to
`Why are you using Spotify?` does not necessarily answer the question.

The LLM may interpret natural language, but the backend must validate
and apply the resulting state transition.

------------------------------------------------------------------------

## 5. Intervention Engine

Interventions are persistent conversational obligations. They may be
updated, resolved by the user, or resolved automatically when the
underlying condition is handled.

### 5.1 Lifecycle

Recommended states:

  -----------------------------------------------------------------------
  State                               Meaning
  ----------------------------------- -----------------------------------
  `pending`                           Created but not currently presented
                                      as the active intervention

  `active`                            Currently presented and awaiting
                                      resolution or acknowledgement

  `updated`                           Existing intervention has new
                                      context, severity, or urgency

  `resolved`                          The user or system handled the
                                      underlying issue

  `superseded`                        Replaced or consolidated into
                                      another intervention

  `dismissed`                         Explicitly dismissed, only where
                                      the intervention's policy permits
                                      it
  -----------------------------------------------------------------------

Use a stable intervention ID. Updating an intervention must not create a
new unresolved message every time its context changes.

Retain an internal version/change history for auditing and debugging.
Avoid flooding the visible chat with every minor update. The visible
message should represent the latest useful state.

### 5.2 Resolution Types

Support explicit resolution reasons:

-   `user_response`
-   `condition_satisfied`
-   `system_action`
-   `expired`
-   `superseded`

For example, if Pacteus closes an explicitly configured distracting
application under the user's enforcement rules, the corresponding
distraction intervention can be resolved with `system_action`. Pacteus
can then create a separate follow-up intervention if it needs a task
progress update.

Never terminate arbitrary applications, system processes, or Pacteus
itself. Application enforcement must follow the existing Constitution,
permissions, warning, and unsaved-work safeguards.

### 5.3 Consolidation and Prioritization

When several conditions arise:

1.  Check whether a new event belongs to an existing intervention.
2.  Update the existing intervention if it represents the same
    underlying issue.
3.  Otherwise create a pending intervention.
4.  Rank pending interventions using urgency, severity, deadline
    proximity, duration, relevance, and whether the issue is already
    handled.
5.  Present one active intervention at a time.
6.  Preserve unresolved lower-priority items for later review.
7.  Allow critical interventions to take precedence without silently
    losing the previous obligation.

Do not generate repetitive messages for the same ongoing condition. For
example, Spotify usage should update one Spotify intervention as
duration and severity increase.

------------------------------------------------------------------------

## 6. Deferred Conversation Obligations

A question Pacteus has asked must not be forgotten just because a
higher-priority intervention interrupts the conversation.

Implement a Deferred Conversation Manager, separate from the
intervention queue.

Each deferred item should track:

-   Original message/question ID.
-   The question or obligation.
-   Status (`awaiting_response`, `answered`, `cancelled`, or
    equivalent).
-   Context and relevance.
-   Priority.
-   Reason it was deferred.
-   Creation and last-updated timestamps.

When blocking interventions are resolved:

1.  Re-evaluate deferred questions.
2.  Check whether the user's intervening messages already answered them.
3.  Discard or resolve questions that are no longer relevant.
4.  Resume the most relevant unanswered question naturally.
5.  Do not ask the same question twice.

Deferred questions are conversational obligations, not necessarily
interventions. Keep the two queues separate.

------------------------------------------------------------------------

## 7. Task Engagement Engine

Once the user agrees to work on a recommended task, Pacteus enters a
focused task-engagement state.

### 7.1 Active Task Context

Track or derive the following from the existing task system:

-   Task ID.
-   Task description.
-   Estimated duration.
-   Start time.
-   Expected progress, if available.
-   Reported or observed progress.
-   Last progress check.
-   Next scheduled progress check.
-   Selected intervention mode.
-   Current engagement status.

Do not create a duplicate task database. Reuse existing task records and
connect task engagement to them.

### 7.2 Task Engagement States

Suggested states:

-   `awaiting_selection`
-   `awaiting_acceptance`
-   `focused`
-   `progress_check_due`
-   `awaiting_progress_response`
-   `paused`
-   `completed`
-   `abandoned` or `reassigned`, if supported by the existing task
    system

Only one task should be the primary active focus unless multitasking is
explicitly supported later.

### 7.3 Progress Check Behavior

After a task is accepted:

1.  Estimate a reasonable first check time.
2.  Calculate the interval using task duration and the selected mode.
3.  Observe relevant activity while the user works.
4.  Trigger a progress intervention when the check becomes due or when
    meaningful evidence warrants one.
5.  Avoid asking for progress if reliable existing information already
    answers the question.
6.  When the user reports progress, update the engagement context and
    recalculate the next check.
7.  When the task is completed, resolve its active progress intervention
    and transition to the next appropriate step.

Do not infer task completion from application activity alone. Treat
uncertain observations as evidence for a question, not as confirmed
completion.

------------------------------------------------------------------------

## 8. Intervention Modes

Provide three user-selectable modes, ordered by increasing delay between
routine progress checks:

  Mode         Character                               Relative frequency
  ------------ --------------------------------------- --------------------
  `Rapid`      Energetic, proactive, more persistent   Highest
  `Balanced`   Supportive and attentive                Moderate
  `Smooth`     Calm, patient, less intrusive           Lowest

These modes control routine task check-ins, not the severity or validity
of critical interventions.

### 8.1 Initial Example Defaults

For a task estimated at 60 minutes, initial configurable defaults could
be:

  Mode         First check      Subsequent checks
  ---------- ------------- ----------------------
  Rapid         15 minutes   Every 10--15 minutes
  Balanced      25 minutes   Every 20--25 minutes
  Smooth        40 minutes   Every 35--40 minutes

These are starting values for configuration and testing, not universal
fixed intervals.

### 8.2 Dynamic Scheduling Inputs

Calculate check timing using:

-   Estimated task duration.
-   Time already spent.
-   Expected progress.
-   User-reported progress.
-   Deadline proximity.
-   Recent progress checks.
-   Whether the user appears to be actively working, paused, or
    distracted.
-   Selected intervention mode.

Avoid applying the same fixed interval to a 10-minute task and a 3-hour
task.

### 8.3 Critical Intervention Override

Critical events must not be delayed by Smooth mode. Examples include:

-   Serious Constitution violations.
-   Explicitly configured prohibited-application use.
-   Imminent deadline risk.
-   Other high-severity conditions defined by the product's policies.

Keep critical-event rules separate from routine progress-check cadence.

------------------------------------------------------------------------

## 9. Observation and Event Processing

The Observation Engine should continue running while Pacteus is waiting
for a response.

It consumes events from existing infrastructure, such as:

-   Task changes and deadlines.
-   Application/activity monitoring.
-   Constitution violations.
-   Workload and time-use signals.
-   Task progress or completion signals.

The event flow should be:

1.  Receive an observation event.
2.  Normalize and classify it.
3.  Check whether it updates an existing intervention.
4.  Evaluate whether it requires a new intervention.
5.  Apply priority and scheduling rules.
6.  Update the conversation and companion state when appropriate.

Avoid polling or invoking the LLM continuously when no meaningful event
has occurred. Use event-driven processing and scheduled jobs for
time-based checks.

------------------------------------------------------------------------

## 10. Mascot State and Animation

The mascot's expression should reflect the actual companion and
conversation state, not independently generated random emotions.

Suggested states:

  -----------------------------------------------------------------------
  Situation                           Mascot behavior
  ----------------------------------- -----------------------------------
  App starts / morning                Waking up

  No active interaction               Idle / observing

  Listening to user                   Listening

  Processing response                 Thinking

  Waiting for a response              Curious / attentive

  Routine progress check unanswered   Patient, then concerned or
                                      impatient according to context

  User cooperates                     Happy / encouraging

  Serious rule violation              Concerned or angry, within the
                                      established personality

  User completes a task               Celebratory

  Rest is recommended                 Calm / concerned

  End of day / sleeping               Sleeping
  -----------------------------------------------------------------------

The mascot in the main window and minimized companion must use the same
underlying state. Do not run separate emotion logic for each
presentation.

Reuse the existing Rive mascot asset and state machine if already
integrated. Extend its inputs and transitions rather than replacing the
character or introducing unrelated animation systems.

------------------------------------------------------------------------

## 11. Suggested Component Boundaries

Adapt names to the existing repository and architecture. These are
responsibility boundaries, not a requirement to create one file per
item.

``` text
Daily Chat
|
+-- Conversation Manager
|   +-- Message History
|   +-- Response Evaluation
|   +-- Conversation Context
|   +-- Deferred Conversation Manager
|
+-- Intervention Manager
|   +-- Intervention Lifecycle
|   +-- Intervention Updates
|   +-- Resolution Handling
|   +-- Consolidation and Prioritization
|
+-- Task Engagement Manager
|   +-- Task Selection and Acceptance
|   +-- Active Task Context
|   +-- Progress Monitoring
|   +-- Completion Handling
|
+-- Observation and Event System
|   +-- Activity Events
|   +-- Task Events
|   +-- Constitution Events
|   +-- Workload Events
|
+-- Companion State Manager
|   +-- Current Message Projection
|   +-- Response Prompt Projection
|   +-- Mascot State
|   +-- Intervention Mode
|
+-- Companion UI
    +-- Main Chat Mascot
    +-- Minimized Mascot
    +-- Persistent Speech Bubble
    +-- User Response Bubble
    +-- Animation Controller
```

### Backend responsibilities

The backend is authoritative for:

-   Conversation and intervention state transitions.
-   Active and pending intervention selection.
-   Deferred question tracking.
-   Task engagement state.
-   Progress-check scheduling.
-   Resolution and audit history.
-   Companion state exposed to the frontend.

### Frontend responsibilities

The frontend is responsible for:

-   Rendering the same conversation in the main chat.
-   Rendering the minimized mascot presentation.
-   Showing the current persistent speech bubble.
-   Showing or hiding the response bubble based on backend state.
-   Reflecting mascot animation state.
-   Sending user input through the existing Daily Chat endpoint or
    message flow.

Do not duplicate business rules in the frontend.

------------------------------------------------------------------------

## 12. LLM vs. Deterministic Logic

Use deterministic backend logic for:

-   Queue operations and prioritization.
-   Intervention lifecycle transitions.
-   Deduplication and consolidation.
-   Task timing and progress-check scheduling.
-   Task state changes.
-   Automatic resolution based on verified events.
-   Companion state synchronization.

Use the LLM for:

-   Understanding natural-language user responses.
-   Determining whether a response addresses a question.
-   Identifying whether clarification is needed.
-   Generating natural conversational replies.
-   Summarizing detailed content for the companion bubble.
-   Maintaining Pacteus's personality and tone.
-   Interpreting ambiguous task-progress reports.

The LLM should return structured decisions where a decision affects
application state. Validate these decisions before applying them. Do not
allow free-form model output to directly mutate queues, task records, or
system state.

------------------------------------------------------------------------

## 13. Synchronization and Reliability

-   Main Chat and minimized companion must subscribe to the same
    canonical state.
-   Use the project's existing real-time transport if available;
    otherwise use the existing synchronization approach.
-   Ensure message and intervention updates are idempotent.
-   Use stable IDs so retries do not create duplicate messages or
    interventions.
-   Persist state transitions so restarting the app does not lose the
    active intervention, deferred questions, active task, or companion
    message.
-   On startup, restore the current Daily Chat and companion state
    before generating a new greeting.
-   Handle multiple events arriving close together without racing to
    create multiple active interventions.
-   Ensure an intervention resolved by a system action cannot remain
    stuck in the waiting state.
-   Keep an audit trail for important intervention updates and
    enforcement actions.

------------------------------------------------------------------------

## 14. Implementation Phases

Implement in this order. Inspect the current repository first and map
these responsibilities onto existing code. Do not rewrite unrelated
systems.

### Phase 0 --- Repository Audit

-   Inspect Daily Chat, message storage, and message rendering.
-   Inspect existing intervention implementation and orange styling.
-   Inspect the floating companion/window implementation.
-   Inspect mascot/Rive integration and animation state.
-   Inspect task storage, task APIs, and task status transitions.
-   Inspect activity monitoring and Constitution enforcement.
-   Identify existing real-time synchronization and scheduling
    infrastructure.
-   Produce a short mapping of existing components to the proposed
    architecture.
-   Identify schema migrations and compatibility requirements before
    changing data structures.

**Deliverable:** Architecture mapping and implementation checklist. No
unrelated refactors.

### Phase 1 --- Canonical Daily Chat and Companion State

-   Confirm one Daily Chat per day.
-   Establish canonical message IDs and message types.
-   Define the backend companion-state contract.
-   Connect mascot messages to canonical Daily Chat messages.
-   Ensure the frontend can render the current companion message and
    response requirement.

**Acceptance criteria:** - A message appears once in Daily Chat and is
projected into the companion. - User input from either presentation
enters the same conversation. - No separate companion conversation or
duplicate message history exists.

### Phase 2 --- Persistent Companion UI

-   Implement the minimized mascot-only presentation.
-   Remove the old floating chat box from the minimized presentation.
-   Add the persistent Pacteus speech bubble.
-   Add the conditional user response bubble.
-   Synchronize mascot state and bubble content with backend state.
-   Preserve existing window behavior and main-window functionality.

**Acceptance criteria:** - The bubble does not disappear due to a
timeout. - It updates when the canonical communication changes. - Long
or detailed messages can show `Answered in the chat!`. - The main and
minimized presentations remain synchronized.

### Phase 3 --- Intervention Lifecycle

-   Implement intervention states and stable IDs.
-   Add update-in-place behavior.
-   Add resolution reasons.
-   Preserve version/change history.
-   Prevent duplicate interventions for the same ongoing condition.

**Acceptance criteria:** - Repeated Spotify observations update one
intervention. - User responses can resolve an intervention when they
genuinely address it. - Verified system actions can resolve the relevant
intervention. - Resolved interventions no longer block the conversation.

### Phase 4 --- Intervention Queue and Consolidation

-   Implement one active intervention and pending interventions.
-   Add priority scoring and tie-breaking.
-   Consolidate related observations.
-   Support critical intervention precedence.
-   Preserve lower-priority unresolved items.

**Acceptance criteria:** - Only one intervention blocks the conversation
at a time. - Multiple events do not produce a flood of messages. -
Higher-priority interventions can take precedence without losing
unresolved context.

### Phase 5 --- Deferred Questions

-   Implement a separate deferred conversation queue.
-   Store unanswered Pacteus questions and their context.
-   Detect whether later user messages answer deferred questions.
-   Resume relevant questions after blocking interventions are resolved.

**Acceptance criteria:** - An unanswered task question survives an
interruption. - Pacteus does not repeat questions already answered
indirectly. - Deferred questions do not incorrectly block the
conversation as interventions.

### Phase 6 --- Task Engagement

-   Connect task selection and acceptance to existing task records.
-   Track the active task and engagement state.
-   Implement task-specific progress monitoring.
-   Recalculate check timing after user progress reports.
-   Handle completion and transition to the next task.

**Acceptance criteria:** - Pacteus can recommend a task and wait for
acceptance. - Once accepted, the task becomes the primary focus. -
Progress checks are based on task context. - Completion updates the
existing task system rather than creating duplicate task records.

### Phase 7 --- Intervention Modes

-   Add Rapid, Balanced, and Smooth settings.
-   Implement configurable cadence parameters.
-   Calculate task-aware progress-check schedules.
-   Ensure critical interventions override routine cadence.
-   Persist the user's selected mode.

**Acceptance criteria:** - Rapid checks occur more frequently than
Balanced. - Balanced checks occur more frequently than Smooth. -
Different task durations produce appropriately different schedules. -
Critical events are not delayed by Smooth mode.

### Phase 8 --- Mascot Synchronization and Polish

-   Map conversation and monitoring states to Rive inputs.
-   Synchronize expressions in main and minimized presentations.
-   Add transitions for waking, listening, thinking, waiting, working,
    concern, happiness, anger, celebration, and sleeping as supported by
    the character design.
-   Ensure speech bubble changes and animation transitions do not
    conflict.

**Acceptance criteria:** - The mascot's expression reflects the actual
companion state. - Waiting behavior persists while an intervention
requires a response. - The mascot does not randomly change states or
invent communications.

### Phase 9 --- Reliability and Edge-Case Testing

Test persistence, synchronization, event races, app restarts, and
intervention resolution. See the test plan below.

------------------------------------------------------------------------

## 15. Test Scenarios

### Conversation and companion

-   Open the app for the first time that day and receive one greeting.
-   Minimize the main window and verify the same message appears in the
    companion.
-   Respond in the companion and verify the response appears in Daily
    Chat.
-   Restore the main window and verify conversation continuity.
-   Send a long Pacteus response and verify the companion displays a
    concise preview.
-   Confirm no message disappears merely because time has passed.

### Intervention behavior

-   Trigger the same distraction event repeatedly and verify one
    intervention is updated.
-   Trigger multiple different interventions and verify prioritization.
-   Resolve an intervention through a user response.
-   Resolve an intervention through a verified system action.
-   Verify a resolved intervention no longer blocks conversation.
-   Verify a critical intervention can take precedence over a routine
    one.

### Deferred questions

-   Have Pacteus ask a question.
-   Leave it unanswered.
-   Trigger a higher-priority intervention.
-   Resolve the intervention.
-   Verify Pacteus resumes the original question.
-   Repeat the scenario but answer the original question indirectly
    during the interruption; verify Pacteus does not ask it again.

### Task engagement and modes

-   Accept a short task and verify an appropriately short check
    interval.
-   Accept a long task and verify a longer check interval.
-   Compare Rapid, Balanced, and Smooth.
-   Report partial progress and verify the next check is recalculated.
-   Complete the task and verify the progress intervention is resolved.
-   Trigger a critical event while Smooth is selected and verify it is
    not delayed.

### Reliability

-   Restart the app with an active intervention.
-   Restart the app with a deferred question.
-   Restart the app during an active task.
-   Deliver duplicate or out-of-order observation events.
-   Simulate multiple events arriving at the same time.
-   Verify no duplicate messages, lost obligations, or stuck waiting
    states.

------------------------------------------------------------------------

## 16. Out of Scope for This Implementation

Unless already implemented and required for integration, do not expand
this work into:

-   A second chatbot or separate companion conversation.
-   A new task-management system.
-   A redesign of the entire Daily Chat.
-   A new mascot character or replacement animation technology.
-   Autonomous task creation, editing, or deletion by the mascot.
-   Unrestricted application termination.
-   Reinforcement-learning implementation.
-   Arbitrary background LLM polling.

Keep the work focused on the conversation model, intervention lifecycle,
task engagement, and synchronized companion presentation.

------------------------------------------------------------------------

## 17. Definition of Done

The implementation is complete when:

1.  Daily Chat is the single source of truth for the day's conversation.
2.  The main window and minimized companion are two synchronized
    presentations of that conversation.
3.  The minimized companion shows the mascot, persistent speech bubble,
    and response bubble when required.
4.  Interventions can be updated, consolidated, prioritized, and
    resolved.
5.  Pacteus continues observing while waiting for the user.
6.  Unanswered questions survive interruptions and resume when relevant.
7.  Task engagement supports one primary active task and context-aware
    progress checks.
8.  Rapid, Balanced, and Smooth produce increasingly patient routine
    check-in schedules.
9.  Critical interventions override routine cadence.
10. Mascot animation reflects the actual conversation and companion
    state.
11. State survives app restarts without duplicate messages or lost
    obligations.
12. Existing task, activity-monitoring, Constitution, and window
    infrastructure is reused wherever practical.

**Implementation instruction:** Before coding, audit the existing
repository and report the current architecture, files/components to
change, required migrations, and any conflicts with this plan. Then
implement phase by phase, testing each phase before proceeding. Do not
replace working infrastructure or refactor unrelated code.
