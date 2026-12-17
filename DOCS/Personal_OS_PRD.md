# Pacteus --- Product Requirements Document (PRD)

**Version:** 1.2\
**Status:** Implementation baseline; product decisions subject to
review\
**Product type:** Local-first, AI-powered personal companion and
life-management system\
**Primary platform:** Desktop-first (Linux first; Windows supported)\
**Document purpose:** Define what the product must do, its boundaries,
and how success will be evaluated. This document intentionally does not
lock the final technology stack.

------------------------------------------------------------------------

## 1. Product vision

Pacteus is a persistent AI companion that helps a person understand
and manage their life across four perspectives:

-   **Me:** Who am I, and how am I developing?
-   **Present:** What is happening in my life right now?
-   **Past:** What have I done, experienced, and decided?
-   **Future:** Where am I heading, and what might happen if my current
    trajectory continues?

The system should understand the user's context, help organize
responsibilities, evaluate behavior against the user's own constitution
and goals, and proactively intervene when appropriate.

It is not merely a chatbot, calendar, habit tracker, project manager, or
surveillance application. It should reduce the administrative burden of
managing life rather than become another system the user must constantly
maintain.

### Product principle

> The user should spend time living, learning, building relationships,
> pursuing ambitions, and experiencing life. The assistant should
> maintain the organizational complexity behind the scenes.

------------------------------------------------------------------------

## 2. Product objectives

1.  **Persistent personal understanding:** Maintain useful, evolving
    context about the user's identity, preferences, values, goals,
    responsibilities, and history.
2.  **Conversational management:** Allow the user to create and update
    tasks, commitments, events, goals, financial records, and other
    relevant information through natural conversation.
3.  **Continuous personal alignment evaluation:** Evaluate activities
    against the user's Constitution, commitments, goals, and priorities.
4.  **Proactive assistance:** Initiate timely, contextual interactions
    rather than waiting for the user to ask.
5.  **Accountability:** Assess Honor, Credibility, Discipline, and other
    personal-development dimensions using traceable evidence. Honor is a
    moral assessment; Discipline governs consistency and adaptive
    accountability strictness.
6.  **Planning and balance:** Help the user allocate time realistically,
    respond to disruptions, and choose what to do next.
7.  **Long-term direction:** Show progress toward goals and provide
    cautious, evidence-based scenario projections.
8.  **User autonomy and privacy:** Keep data under user control and
    constrain all autonomous actions through explicit permissions.

------------------------------------------------------------------------

## 3. Product principles and constraints

### 3.1 Reduce cognitive and interface complexity

-   Avoid duplicate pages and duplicate representations of the same
    information.
-   Pages are views over shared underlying records, not separate
    systems.
-   Do not introduce a new page or metric unless it solves a real user
    problem.
-   Keep the primary navigation limited to Me, Present, Past, and
    Future.
-   The floating companion is a persistent interface, not another
    navigation page.

### 3.2 Evidence before conclusions

The system must distinguish:

-   **Observation:** What the system actually detected.
-   **User report:** What the user said happened.
-   **Interpretation:** What the assistant thinks the evidence may mean.
-   **Assessment:** A reasoned evaluation based on accumulated evidence.
-   **Recommendation:** A proposed next action.
-   **Execution:** An action that was actually performed.

An LLM interpretation must never silently become a confirmed fact.

### 3.3 Personal values are user-defined

The user's Personal Constitution defines explicit rules, values,
priorities, and boundaries. The assistant may help interpret it but must
not silently invent, alter, or expand restrictions. Honor is a moral core;
Discipline is the core that may influence adaptive strictness. These
concepts must not be conflated.

### 3.4 Recreation and rest are legitimate

The system must not equate all non-work activity with waste. It must
distinguish intentional recreation, social interaction, recovery, and
avoidant behavior using context and user intent.

### 3.5 User authority is retained

Autonomy must operate within permissions explicitly granted by the user.
The assistant must never lock the user out of their device or prevent
them from disabling the system.

------------------------------------------------------------------------

## 4. Information architecture

The application has four primary sections. The following is the intended
initial navigation structure.

``` text
Pacteus
├── ME
│   ├── Personality
│   └── Cores
├── PRESENT
│   ├── Chat
│   ├── Calendar
│   ├── Matrix
│   ├── Ongoing
│   └── Opportunities
├── PAST
│   ├── Activity History
│   ├── Moral History
│   ├── Decision Journal
│   ├── Hall of Fame & Shame
│   └── Core History
└── FUTURE
    ├── Current Trajectory
    ├── Predictions
    └── Goals & Roadmaps
```

The floating companion remains available independently of this
navigation.

### 4.1 ME --- Who am I?

#### Personality

Stores user-controlled identity and profile information:

-   Name and age.
-   Education and occupation.
-   Background.
-   Interests.
-   Personal values.
-   Preferences.
-   Other user-approved profile attributes.

The assistant may generate and maintain an editable personal description
based on accumulated context. It must distinguish user-confirmed facts
from inferred descriptions.

#### Cores

The initial core dimensions are:

  -----------------------------------------------------------------------
  Core                    Meaning                 Evidence examples
  ----------------------- ----------------------- -----------------------
  Health                  Physical and mental     User reports,
                          well-being, recovery,   authorized
                          and healthy routines.   health/activity data,
                                                  sleep and exercise
                                                  records.

  Honor                   Integrity, honesty,     User-reported actions,
                          kindness, fairness, and conversations,
                          moral responsibility.   reflections,
                                                  corroborating context
                                                  where available.

  Credibility             Reliability in          Commitments, deadlines,
                          fulfilling commitments  completion,
                          and responsibilities.   renegotiation,
                                                  communication,
                                                  outcomes.

  Discipline              Consistency of effort   Routines, focus
                          despite resistance or   sessions, repeated
                          inconvenience.          behavior, task
                                                  follow-through.

  Wisdom                  Decision-making and     Decision journal,
                          learning from           reasoning, outcomes,
                          experience.             reflections.

  Mastery                 Development of          Learning activity,
                          meaningful skills and   projects, practice,
                          expertise.              milestones,
                                                  demonstrated outputs.

  Relationships           Responsibility, care,   Commitments involving
                          communication, and      people, roles,
                          commitments involving   collaborative work,
                          other people.           user-reported
                                                  interactions and
                                                  outcomes.

  Financial               Income, expenses,       Conversational
  Responsibility          savings, obligations,   transaction reports,
                          and financial           financial goals,
                          discipline.             budgets, commitments.
  -----------------------------------------------------------------------

Each core should expose:

-   Current assessment.
-   Historical trend.
-   Evidence and its source.
-   Strengths.
-   Areas requiring attention.
-   Suggested actions.
-   Confidence and uncertainty.

Cores are assessment dimensions, not independent AI agents or separate
databases. A single event may provide evidence for multiple cores, but
the system must avoid double-counting and explain how evidence was used.

**Important distinctions:**

-   Honor evaluates moral conduct.
-   Credibility evaluates reliability in keeping commitments.
-   Discipline evaluates consistency of effort.
-   Relationships evaluates responsibilities and care involving other
    people.
-   Financial Responsibility evaluates financial conduct against the
    user's stated goals and obligations.

The system must not infer the quality of a relationship solely from
interaction frequency, or make unsupported moral judgments about third
parties.

**Strictness is driven by Discipline, not Honor.** The Discipline
assessment may adjust how firmly and frequently the assistant holds the
user accountable, but only within user-approved policies and permissions.
Honor evaluates moral conduct and must never be used as an enforcement
control.

### 4.2 PRESENT --- What's happening?

#### Chat

The primary conversational interface. The user can:

-   Report events and experiences.
-   Create, update, complete, cancel, or renegotiate commitments.
-   Discuss goals and plans.
-   Report income and expenses.
-   Ask questions about personal history.
-   Request summaries and recommendations.
-   Review or challenge assessments.
-   Approve or reject proposed changes.

The assistant extracts relevant information and proposes structured
updates. It asks for clarification when necessary information is missing
or ambiguous.

#### Calendar

A time-based view of tasks, deadlines, events, appointments, and planned
work. Calendar entries are linked to the underlying records and remain
synchronized with them.

#### Matrix

An Eisenhower Matrix for prioritizing tasks by urgency and importance.
Changes made in the Matrix must update the same task records shown
elsewhere.

#### Ongoing

A unified collection of things the user is currently involved in.
Examples:

-   Projects.
-   Academic responsibilities.
-   Organizations and societies.
-   Leadership roles.
-   Personal initiatives.
-   Events.
-   Long-term commitments.

Each Ongoing item may contain:

-   Name and description.
-   Category/type.
-   Start date and expected conclusion date.
-   Status.
-   Associated people and organizations.
-   Tasks and milestones.
-   Commitments.
-   Related goals and records.

When an item concludes, it moves to Past without losing its history.
Completion, cancellation, abandonment, and other outcomes should remain
distinguishable.

#### Opportunities

Relevant opportunities identified, researched, or reported by the
assistant, such as scholarships, competitions, career opportunities,
events, learning opportunities, and collaborations.

The assistant evaluates opportunities against the user's interests,
goals, availability, and existing commitments. An opportunity does not
become a commitment automatically; the user decides whether to pursue
it.

### 4.3 PAST --- What have I done?

#### Activity History

Records observed or reported activity over time, potentially using
authorized application/window activity, screen context, focus sessions,
and manual reports.

The system must distinguish application usage from actual task
accomplishment. An editor being open does not prove productive work.

#### Moral History

Records morally significant events and reflections, primarily from
conversations and user reports. Examples include keeping promises,
helping someone, acting dishonestly, taking responsibility, handling
disagreements, or admitting mistakes.

Each record must preserve whether it is a user report, observation, or
interpretation. The assistant must not claim objective moral certainty
from incomplete or one-sided information.

#### Decision Journal

Stores important decisions, including context, alternatives, reasoning,
expected outcomes, actual outcomes, and lessons learned.

#### Hall of Fame & Shame

A collection of meaningful successes and failures.

-   Hall of Fame: achievements, completed milestones, breakthroughs, and
    accomplishments.
-   Hall of Shame: failed commitments, abandoned initiatives, repeated
    mistakes, and significant setbacks.

Failures are historical learning material, not permanent labels of
personal worth.

#### Core History

Shows how each core assessment changes over time, with the evidence and
events contributing to each change.

### 4.4 FUTURE --- Where am I heading?

#### Current Trajectory

Goal-specific views of progress over time. Relevant measures may
include:

-   Consistency.
-   Discipline.
-   Time invested.
-   Milestone completion.
-   Progress against roadmap.
-   Relevant behavioral trends.

The system should identify progress, stagnation, and divergence from the
user's intended direction. A single overall life score is not required.

#### Predictions

Scenario-based projections based on current evidence and assumptions.
Examples:

-   Continue current behavior.
-   Improve consistency.
-   Reduce time invested.
-   Change priorities or roadmap.

Predictions may include estimated probabilities only when the model can
explain the assumptions, evidence, uncertainty, and confidence. They
must not be presented as scientifically established certainty or as a
guaranteed prediction of a person's future.

#### Goals & Roadmaps

A unified destination for goals and their execution plans. A goal may
include:

-   Description and motivation.
-   Target date.
-   Milestones.
-   Dependencies.
-   Progress and status.
-   Associated Ongoing items.
-   Risks and revised estimates.

The assistant should extract goals from conversations, propose
milestones, identify dependencies, monitor progress, detect risks, and
update plans when circumstances change.

Milestones must distinguish verified completion, probable completion,
and unverified progress. The assistant must not mark a milestone
complete solely because it guessed that the user probably completed it.

------------------------------------------------------------------------

## 5. Personal Constitution

The Constitution is a user-authored, user-approved document defining
explicit rules, values, priorities, and boundaries.

It is an operational input to the evaluation and intervention system,
not merely a document the assistant reads for inspiration.

Examples:

-   No YouTube Shorts.
-   No music.
-   Do not miss agreed deadlines without communicating.
-   Protect time for health and recovery.
-   Prioritize specified responsibilities.

### 5.1 Rule types

The system should distinguish at least:

1.  **Explicit prohibitions:** Clear rules such as "No music."
2.  **Explicit limits:** Rules with measurable thresholds, such as a
    maximum recreational duration.
3.  **Commitment rules:** Expectations about promises, deadlines, and
    communication.
4.  **Values and principles:** Contextual rules such as honesty,
    kindness, and responsibility.
5.  **Goals and priorities:** Directional preferences used for
    recommendations and trade-off analysis.

### 5.2 Constitution management

-   The user authors or explicitly approves rules.
-   The assistant may suggest a rule but cannot silently activate it.
-   Rules can have scope, exceptions, schedules, and effective dates.
-   Changes must be versioned and auditable.
-   The assistant must explain which rule caused an intervention.
-   The user must be able to review, amend, suspend, or revoke rules.

### 5.3 Rule evaluation

Explicit, machine-detectable rules should be evaluated deterministically
whenever possible.

Examples:

-   If Spotify is opened and the active rule prohibits Spotify/music,
    immediately challenge the action.
-   If YouTube Shorts content is reliably detected and prohibited,
    immediately challenge it.
-   If only YouTube is detected but content cannot be identified, do not
    claim Shorts were watched. Use a cautious prompt or request
    clarification.

Contextual principles require AI-assisted interpretation. The assistant
must communicate uncertainty and avoid pretending that ambiguous
evidence proves a violation.

### 5.4 Discipline-based accountability strictness

Discipline, not Honor, determines adaptive accountability strictness.

- A stronger or improving Discipline assessment may allow the assistant
to reduce routine prompting within the user's configured policy.
- A declining Discipline assessment may lead to more frequent check-ins,
firmer challenges, and earlier escalation within the user's approved
limits.
- Honor evaluates moral conduct only. It must never increase or reduce
enforcement strictness.
- Credibility evaluates commitment reliability and remains a separate
assessment dimension.
- No core assessment may grant new operating-system permissions or
expand the application allowlist.
- Every automatic strictness adjustment must be explainable, bounded,
reversible, and recorded.

------------------------------------------------------------------------

## 6. Continuous Personal Alignment Evaluation

The system must evaluate relevant observed and reported activities
against the user's Constitution, commitments, goals, and priorities.

Evaluation continues even when all scheduled tasks are complete.

It should identify:

-   Explicit constitutional violations.
-   Conflicts between behavior and commitments.
-   Goal misalignment.
-   Excessive recreational activity.
-   Possible procrastination or avoidance.
-   Opportunities for meaningful action.
-   Need for rest or recovery.

The system must distinguish intentional recreation, necessary recovery,
social connection, and avoidant behavior. Duration alone does not prove
procrastination.

### 6.1 Post-completion recommendations

When the current task queue is complete, the assistant should not simply
stop evaluating or manufacture work.

It should consider:

-   Advancing an existing long-term goal.
-   Important but non-urgent responsibilities.
-   Learning and skill development.
-   Relationships and meaningful social interaction.
-   Health and exercise.
-   Rest and recovery.
-   Recreation permitted by the Constitution.

Recommendations must consider workload, recent effort, recovery needs,
available time, and the user's preferences.

### 6.2 Excessive activity and procrastination

The assistant should detect when an activity continues beyond its
intended or reasonable duration, especially when the original purpose
has ended.

Example: the user opens Discord to coordinate an organizational
responsibility but remains in unrelated conversations for an extended
period.

The assistant may say:

> "You opened Discord to coordinate the CSS work, but that appears to be
> finished. You've been here for quite a while. Continuing may be
> procrastination. You could take a proper break or return to your
> Blender roadmap."

The system should consider original intent, current activity, duration,
Constitution, remaining commitments, recent workload, and whether the
user has intentionally chosen to rest.

------------------------------------------------------------------------

## 7. Intervention Engine

The Intervention Engine determines when and how the assistant
communicates proactively.

It must not rely on a continuously reasoning LLM. Most events should be
filtered using deterministic rules and inexpensive evaluation. LLM
reasoning is invoked selectively for ambiguous or context-heavy cases.

### 7.1 Event triggers

Initial trigger categories:

-   **Time-based:** Daily greeting, weekly review, approaching deadline.
-   **Activity-based:** Application opened, activity changed, returning
    to a project.
-   **Constitution-based:** Explicit rule appears to be violated.
-   **Commitment-based:** Promise or deadline is at risk.
-   **Progress-based:** Milestone completed, progress stalled.
-   **Behavioral:** Repeated postponement, excessive duration, task
    switching.
-   **Conversational:** A significant decision, commitment, problem,
    transaction, or opportunity is mentioned.
-   **State-based:** Tasks completed, focus session ended, schedule
    became infeasible.

An event is not automatically a notification. It is an input to
evaluation.

### 7.2 Evaluation factors

A candidate intervention may consider:

-   Constitution rule match and severity.
-   Relevance to active goals.
-   Urgency and deadline proximity.
-   Commitment impact.
-   Duration and deviation from intended activity.
-   Historical pattern and recurrence.
-   Current focus, meeting, rest, or quiet state.
-   Recent interventions and user responses.
-   Confidence in the underlying observation.

### 7.3 Intervention levels

  -----------------------------------------------------------------------
  Level                   Behavior                Example
  ----------------------- ----------------------- -----------------------
  0 --- Observe           Record without          Ordinary activity with
                          notifying.              no meaningful concern.

  1 --- Gentle            Contextual suggestion.  "Want to continue where
                                                  you left off?"

  2 --- Reminder          Direct reminder.        "You planned to finish
                                                  this today."

  3 --- Accountability    Firm challenge with     "This is the third time
                          evidence.               you've postponed this
                                                  milestone."

  4 --- Authorized        Execute an explicitly   Close an allowlisted
  enforcement             permitted action.       recreational
                                                  application under a
                                                  pre-approved policy.
  -----------------------------------------------------------------------

An explicit, high-priority Constitution rule can trigger an immediate
challenge. A simple rule violation does not automatically authorize
forced application termination.

### 7.4 Intervention budget and cooldowns

The system must avoid becoming a source of constant interruptions.

-   Critical or explicit rule violations may bypass ordinary cooldowns
    if the user configured them that way.
-   Repeated notifications about the same event should be suppressed.
-   Minor observations should normally be recorded silently or queued.
-   Quiet hours, meetings, and focus states should be respected unless
    an explicitly configured urgent rule overrides them.
-   The system should learn which intervention styles and times are
    useful, without silently weakening explicit constitutional rules.

### 7.5 Feedback loop

Record whether the user accepted, dismissed, postponed, challenged, or
acted on an intervention.

Use feedback to improve timing and relevance. Repeated dismissal should
prompt reconsideration of the interpretation or timing, not automatic
escalation.

------------------------------------------------------------------------

## 8. Floating Companion and Focus Sessions

The floating companion is the always-available proactive interface.

Requirements:

-   Persistent floating window.
-   Always-on-top option where supported.
-   Movable and resizable.
-   Remembers position and display.
-   Compact and expanded modes.
-   Global shortcut.
-   Background operation.
-   Automatic startup after user login.
-   Notifications and conversational interaction.

Closing or hiding the widget must not stop the background agent.

### 8.1 Daily greeting

On the first desktop login of the day, the assistant should:

1.  Identify local time.
2.  Greet the user appropriately.
3.  Retrieve relevant commitments and deadlines.
4.  Identify unfinished work and risks.
5.  Offer a daily overview and planning conversation.

### 8.2 Focus sessions

Focus Mode is not a navigation page. It is a state and timer exposed
through the floating companion.

-   The user and assistant can agree to start a focus session.
-   A session may start when the user begins the agreed task, based on
    an authorized signal.
-   The timer records focus duration and task association.
-   Pauses, breaks, interruptions, and task switches should be
    represented honestly.
-   The assistant may encourage the user to begin, but should not
    fabricate a focus session.
-   The user can pause or end a session.

------------------------------------------------------------------------

## 9. Planning and Balance Engine

The system should help the user make realistic decisions about available
time.

Inputs include:

-   Available hours.
-   Task duration estimates.
-   Deadlines.
-   Dependencies.
-   Priority.
-   Existing commitments.
-   Breaks and recovery.
-   Historical completion times.
-   Unexpected interruptions.

It should propose schedules, explain trade-offs, and recalculate when
circumstances change.

Example:

> "If you spend another 20 minutes on this task, you can still complete
> everything tonight. If it takes 45 minutes, I'd recommend moving your
> portfolio work to tomorrow."

The system must not silently overwrite user commitments. Material
schedule changes should be proposed or confirmed according to
user-defined autonomy settings.

------------------------------------------------------------------------

## 10. Financial Responsibility

The system maintains a conversational financial ledger.

Example user reports:

-   "I earned 15,000 PKR from freelancing."
-   "I spent 2,000 PKR on groceries."
-   "I received 5,000 PKR."

Extract:

-   Transaction type.
-   Amount.
-   Currency.
-   Date.
-   Source or category.
-   Description.
-   Provenance and confidence.

Ambiguous transactions require clarification. The assistant must not
invent or silently assume transactions.

A weekly review should summarize income, expenses, net cash flow,
spending categories, savings progress, outstanding obligations, and
notable patterns.

The assistant evaluates financial behavior against user-defined goals
and commitments. It does not require direct bank access for the initial
product.

------------------------------------------------------------------------

## 11. Relationships and commitments

The system should model people and organizations associated with the
user's commitments and activities.

Examples include responsibilities in a society, class representative
role, promises to friends or family, collaborative projects, and helping
someone.

It may evaluate:

-   Whether commitments were fulfilled.
-   Whether changes were communicated.
-   Whether the user demonstrated care and consideration.
-   How disagreements were handled.
-   Whether others depended on the user's follow-through.

It must avoid unsupported assumptions about other people's intentions,
feelings, or character. Sensitive relationship conclusions should remain
tentative and evidence-linked.

------------------------------------------------------------------------

## 12. Memory and historical integrity

Memory is persistent and independent of the chosen LLM provider.

The system should:

-   Extract potentially useful information.
-   Store provenance and timestamps.
-   Distinguish facts, user reports, observations, and interpretations.
-   Deduplicate records.
-   Handle contradictions carefully.
-   Preserve historical changes.
-   Retrieve relevant context for conversations and evaluations.
-   Allow the user to inspect, correct, and manage stored information.

Not every sentence should become permanent memory. Memory extraction
must be selective and reviewable.

------------------------------------------------------------------------

## 13. Privacy, security, and permissions

### Mandatory requirements

1.  User data remains under user control.
2.  Core functionality must not require an external cloud service.
3.  No arbitrary file access, modification, or deletion without
    appropriate explicit permission.
4.  Screen and application monitoring must be explicitly authorized and
    configurable.
5.  Sensitive information must not be unnecessarily collected.
6.  The user can disable monitoring and automation.
7.  Important actions and permission changes are auditable.
8.  Data export, backup, and restoration are supported.
9.  The agent cannot obtain unrestricted shell or process-control
    privileges.
10. The user can always disable the agent and retain access to the
    operating system.

### Permission categories

Examples:

-   Read active application identity.
-   Observe authorized screen context.
-   Read authorized activity records.
-   Create or update tasks.
-   Modify calendar entries.
-   Record financial transactions.
-   Send notifications.
-   Close explicitly allowlisted applications.

Application termination must use an allowlist, warn where appropriate,
attempt graceful termination, avoid system processes, and respect
unsaved-work safeguards. No enforcement action may prevent the user from
using the OS, files, or terminal.

------------------------------------------------------------------------

## 14. Functional requirements and priorities

  ID      Requirement                                             Priority
  ------- ------------------------------------------------------- ----------
  FR-01   Conversational interface                                P0
  FR-02   Persistent, inspectable memory                          P0
  FR-03   Personality and Constitution                            P0
  FR-04   Core definitions and evidence model                     P0
  FR-05   Conversational task and commitment management           P0
  FR-06   Goals and roadmaps                                      P0
  FR-07   Ongoing item lifecycle                                  P0
  FR-08   Calendar and Matrix views                               P0
  FR-09   Structured event and history records                    P0
  FR-10   Data export, backup, and restore                        P0
  FR-11   Constitution compliance evaluation                      P1
  FR-12   Intervention engine and cooldowns                       P1
  FR-13   Floating desktop companion                              P1
  FR-14   Activity collection integration                         P1
  FR-15   Focus session tracking                                  P1
  FR-16   Balance and schedule recalculation                      P1
  FR-17   Financial ledger and weekly review                      P1
  FR-18   Relationship and commitment tracking                    P1
  FR-19   Moral History, Decision Journal, Hall of Fame & Shame   P1
  FR-20   Core assessments and Core History                       P1
  FR-21   Current Trajectory                                      P2
  FR-22   Scenario-based Predictions                              P2
  FR-23   Opportunities identification                            P2
  FR-24   Discipline-based adaptive accountability strictness     P2
  FR-25   Authorized application control                          P2

Priority definitions:

-   **P0:** Foundation required for a useful first release.
-   **P1:** Important capabilities after the foundation.
-   **P2:** Advanced capabilities requiring reliable evidence and policy
    infrastructure.

------------------------------------------------------------------------

## 15. Non-functional requirements

### Reliability

-   Background work survives UI closure and recovers after process
    restart.
-   Scheduled jobs are persistent or reconstructable.
-   Failed operations are visible and recoverable.
-   Critical updates are transactional and auditable.
-   Duplicate event delivery must not create duplicate transactions or
    commitments.

### Performance

-   Routine deterministic operations do not require LLM calls.
-   UI remains responsive during background processing.
-   Expensive reasoning runs asynchronously where appropriate.
-   Event bursts are debounced and deduplicated.

### Modularity

-   Agent reasoning is independent of the frontend.
-   Memory and domain logic are independent of the LLM provider.
-   Domain services are independent of the agent framework.
-   Collection sources are replaceable adapters.
-   The product begins as a modular system, not a fleet of
    microservices.

### Portability

-   Structured export and restore.
-   Human-readable personal records where useful.
-   Database backup and versioned schema migrations.
-   No proprietary agent framework should own the user's data.

### Extensibility

Future integrations may include mobile devices, browser extensions,
voice, messaging platforms, additional activity sources, and alternative
LLM providers. They are not prerequisites for the initial release.

------------------------------------------------------------------------

## 16. Development phases

### Phase 1 --- Personal Foundation

-   Chat.
-   Persistent memory.
-   Personality and Constitution.
-   Eight core definitions.
-   Goals and roadmaps.
-   Ongoing items.
-   Tasks and commitments.
-   Calendar and Matrix.
-   Basic historical records.
-   Conversational creation and updates.
-   Export and backup.

**Exit criterion:** The user can manage everyday goals and commitments
conversationally without manually maintaining duplicate records.

### Phase 2 --- Persistent Companion

-   Floating desktop companion.
-   Startup and background runtime.
-   Activity source adapters.
-   Constitution rule evaluation for detectable events.
-   Contextual notifications.
-   Focus sessions.
-   Activity History.

**Exit criterion:** The companion can react to relevant events without
the user opening the main application.

### Phase 3 --- Accountability and Assessment

-   Evidence-backed core assessments.
-   Moral History.
-   Decision Journal.
-   Hall of Fame & Shame.
-   Core History.
-   Relationship tracking.
-   Financial ledger and weekly reviews.

**Exit criterion:** Assessments are explainable, traceable, and open to
correction.

### Phase 4 --- Intelligent Planning

-   Balance engine.
-   Duration estimation and calibration.
-   Schedule recalculation.
-   Deadline risk detection.
-   Post-completion recommendations.
-   Excessive-duration and procrastination evaluation.
-   Weekly reviews.

**Exit criterion:** The assistant can identify unrealistic plans,
explain trade-offs, and help the user recover when plans change.

### Phase 5 --- Controlled Autonomy

-   Discipline-based adaptive strictness.
-   Honor remains a separate moral assessment and does not control enforcement.
-   Authorized application control.
-   Current Trajectory.
-   Scenario-based Predictions.
-   Opportunities identification.

**Exit criterion:** The assistant can initiate permitted interventions
while remaining transparent, auditable, and under user control.

------------------------------------------------------------------------

## 17. Success metrics

Do not optimize for message count or notification volume.

Measure:

### User effort

-   Reduction in manual task and calendar maintenance.
-   Percentage of relevant information captured conversationally.
-   Time required to organize commitments.

### Reliability

-   Accuracy of extracted commitments and transactions.
-   Duplicate-operation rate.
-   Correctness of automated updates.
-   Recovery after interrupted operations.

### Accountability

-   Commitment completion and renegotiation rates.
-   Deadline adherence.
-   Reduction in repeated postponements.
-   Improvement in duration estimates.

### Personal development

-   Progress against goals.
-   Changes in core assessments with evidence.
-   Identification of recurring behavioral patterns.
-   Alignment between intended and actual direction.

### Intervention quality

-   Relevance and acceptance of interventions.
-   Unnecessary interruption rate.
-   False-positive constitutional violation rate.
-   User ability to understand why an intervention occurred.
-   Whether interventions lead to useful action or better decisions.

------------------------------------------------------------------------

## 18. Explicit non-goals

The initial product is not:

-   A social network.
-   A replacement for professional medical or psychological services.
-   A banking application with direct financial access.
-   An unrestricted autonomous computer operator.
-   A surveillance system that treats all observed activity as
    productivity or moral evidence.
-   A collection of disconnected AI agents.
-   A complex project-management platform requiring extensive manual
    administration.
-   A system that treats every leisure activity as failure.

------------------------------------------------------------------------

## 19. Definition of done

The product is successful when:

1.  It maintains persistent and useful personal context.
2.  The user manages goals, projects, events, and commitments
    conversationally.
3.  It presents coherent views of the user's identity, present, past,
    and future.
4.  It evaluates behavior against the user's Constitution and goals.
5.  It proactively intervenes at appropriate times.
6.  It recommends meaningful next actions, including rest and
    recreation.
7.  It assesses personal development using explainable evidence.
8.  It helps balance responsibilities and available time.
9.  It runs continuously in the desktop background.
10. It respects privacy, permissions, and user authority.
11. Its data remains portable and independent of any particular AI
    model.

------------------------------------------------------------------------

## 20. Guiding principle

The system must preserve the distinction between:

**Observation → Interpretation → Assessment → Recommendation →
Authorization → Execution**

An LLM may reason autonomously, but it must not turn an uncertain
interpretation into a confirmed fact, grant itself new permissions, or
bypass validated application logic.
