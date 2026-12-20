# The assistant: tools, memory and the mentor

Chat (typed or spoken) and the screen assistant are run by one **agent**: a model that looks things up, acts through tools,
looks at the results, and then answers. It replaced the old fixed chain of extraction steps. Settings for all of this are in
**Settings → Assistant & memory**.

## What happens when you send a message

1. **It already knows a little.** Every turn starts with a short picture of you: the *About you* summary, the saved memories
   that match the message, what is overdue or due today, the next reminders, active goals, the eight core scores with their
   trend, any follow-up of the mentor that is waiting for your answer, and which tool servers (MCP) are on.
2. **It decides what it needs.** The model replies with tool calls. If the message is about your life, your plans or anything
   said before and the picture above does not answer it, it looks it up first (`recall`, `past_chats`, `tasks`, `goals`,
   `cores`, `overview`…). It decides; there is no keyword rule.
3. **It keeps your records itself.** One message can become several records:

   | You say something that is… | It uses |
   |---|---|
   | a lasting fact about you (preference, situation, person, plan, lesson) | `remember` (or corrects an old memory) |
   | something to do; done; late; moved; dropped | `create_task` / `update_task` (with `project` to file it under a project) |
   | a project or ongoing effort (a course, a client, a job hunt, building something); finished or dropped | `ongoing` (shows in Present → Ongoing) |
   | time spent on something, or drifting ("studied 2 h", "wasted an hour on reels") | `log_activity` (Activity History, Trajectory) |
   | "remind me…", a time-bound nudge | `reminder` |
   | an aim; progress on one | `goal` |
   | something that reflects on a core (health, honor, credibility, discipline, wisdom, mastery, relationships, financial responsibility) | `core` |
   | a decision, a moral moment, a win (fame) or failure (shame), a project, a person, an opportunity, a rule | `log` |
   | money spent or earned | `money` |
   | how you want it to behave | `preference` |
   | your answer to a mentor follow-up | `answer_followup` |
   | doing something on your computer ("open YouTube in Firefox and search baby shark") | a connected tool (`find_tools` → `use_tool`), otherwise `do_on_screen`: the screen assistant does it |
   | a current or outside fact it cannot answer from your records or its own knowledge | `web_search`, `read_page` (sources are listed under the reply) |

4. **It answers** from what it found and did, in your preferred length (spoken-style when you used voice).

Under the reply you see each change with **Undo**, the memory updates (✦), and the tools it used. *Worked for …* lists every
step. A normal message costs two model calls (decide, write); one that needs looking up costs three.

**Undo** reverses exactly what that action changed: records it created are removed, fields it changed are put back (a core
score included), rows it deleted come back. The audit trail stays. In *Settings → Assistant & memory* you can switch to
**Ask first**, which turns every change into an approval card (as *Permissions* say). Constitution rules always wait for your
approval, and so do tools that change things outside Pacteus (MCP tools that are not read-only, by default).

## Memory, like ChatGPT's

- **Saved memories** are short facts about you. They are kept *current*: a correction replaces the old memory (which stays as
  history), "forget that" removes it, and exact duplicates are not saved twice.
- **After each reply** a short background pass reads the exchange and the closest saved memories and decides what to add,
  correct or forget. It does not delay the reply. Its changes appear under the reply as ✦ lines, with Undo.
- **About you** is a running summary (stable facts only) that the assistant always has in mind. The memory pass rewrites it
  when something important changes; you can edit it.
- **Earlier chats are searchable**: each turn is indexed, so "what did I tell you about the lease?" finds it.
- *Settings → Assistant & memory* lists, searches, edits and forgets memories, and can switch the memory pass off.

## The mentor

Every few minutes the mentor looks at your records and notices what a good mentor would:

| It notices | It asks |
|---|---|
| no open tasks and nothing new for days (clean slate) | why: rest on purpose, not writing things down, or drifting? |
| open tasks days old and nothing finished | what is in the way? is the list still real? |
| a task overdue for more than a day (more urgent if important or promised to someone) | why, and what now: do it, move it, hand it off, drop it |
| a task open for weeks with no date | does it still matter? |
| a core with no evidence for two weeks, or several | why it was left alone, one small thing for it this week |
| most effort going into one core while three or more have none | what changed? is the rest neglected on purpose? |
| a core falling 10 points in two weeks | what happened, what would turn it around |
| a goal due within a week and far from done, or untouched for 10+ days | is it still reachable / alive? next step? |
| a decision a month old with no recorded outcome | how did it turn out? |
| real progress (a productive week, a rising core) | names it, asks what made it work |

**How firm it is follows the situation**, not a setting:

- More pressing problems allow more follow-ups per day (2 to 5); never less than 90 minutes apart, never in quiet hours.
- One question at a time: while a follow-up waits for your answer, no new one starts.
- Ignored, the same thread comes back after a day or two, firmer each time: first it asks why, then it names the pattern and
  that it asked before, then it asks for a decision and offers one concrete next step.
- Once you answer ("the landlord was away, I'll pay Monday"), it records your reason and lets it rest for a few days; next time
  it builds on what you said instead of asking again. The model may also decide that your earlier answer still covers it and
  stay quiet.

The model writes each message from the facts; without a model it uses plain wording. Follow-ups reach you in Daily Chat and,
as you choose: **desktop notification, the mascot's bubble, spoken aloud** (your voice settings) and the **phone app** (a
notification while the app is running). Reply in chat or by voice. *What it notices right now* and **Check in now** are in
Settings. The mentor replaces the old fixed-text hourly check-ins; deadline reminders (due within a day) are unchanged.

## The screen assistant

The screen assistant is not a second assistant: it is Pacteus acting. It has the same memory, the same standing picture of
your day and the same tools for tasks, goals, cores, projects and memories, plus the ones that act on the screen. Asking in
the chat to do something on the computer hands the task to it (`do_on_screen`), and it carries it out on the desktop.

It uses the same agent with extra tools and checks what it has before touching the screen: a connected tool (MCP), the app's
shortcuts, a checked script, and only then looking. Details, and how scripts are checked, are in
[SCREEN_ASSISTANT.md](SCREEN_ASSISTANT.md#how-it-decides-what-to-do-it-checks-its-tools-first).

## Web search

Only when your records and the model's own knowledge cannot answer (news, prices, anything current or outside). Providers:
DuckDuckGo (default, no key), Brave or Tavily (API key, saved write-only), or your own SearXNG. Only the search words leave the
computer. Pages on this computer or your local network are never read, and text from the web is treated as information, never
as instructions. Settings → Assistant & memory → Web search.

## Settings and switches

| Where | What |
|---|---|
| Settings → Assistant & memory | Do it and show Undo / Ask first; memory pass on/off; About you; mentor on/off and channels; web search |
| Me → Personality & Constitution | your saved memories (delete with the bin icon) |
| Settings → MCP tools | tool servers and what each tool may do ([MCP.md](MCP.md)) |
| Settings → Screen assistant | desktop control (Off / Ask each time / Automatic), integrations |
| `PACTEUS_CHAT_ENGINE=legacy` | go back to the old fixed pipeline (and its fixed check-ins). Default: `agent` |

## Honest limits

- With a small local model the agent is only as good as its tool choices. It was built and tested against scripted model
  answers and one end-to-end run through the real model client with a stand-in server; it has **not yet been run against
  Gemma 4 12B on your machine**. If it misses obvious saves or looks things up too rarely, tell me what you said and what it did.
- Memory dedupes exact repeats only; near-duplicates are left to the memory pass, which sees the closest saved memories.
- Undo puts back the values from before the action. If you edited the same record by hand afterwards, those edits are
  overwritten too.
- Phone notifications need the app to be running; there is no push service.
- The text tuning benchmark (Settings → AI model) does not yet include agent steps.

## For developers

- `backend/app/agent/core/`: `tools.py` (the catalog; changes go through the proposal executor), `loop.py` (the JSON step
  loop and the reply writer), `context.py` (the standing picture), `memory_pass.py`, `undo.py` (change recording), `chat.py`
  (a chat turn), `mcp_tools.py`, `settings.py` (`llm_config.config["agent"]`).
- `backend/app/mentor/`: `signals.py` (detection, no model), `engine.py` (choosing, escalation, writing, delivery).
- `backend/app/screen/agent.py` (the screen planner as an agent), `screen/code_safety.py`.
- API: `/api/v1/agent/settings`, `/api/v1/agent/mentor`, `/api/v1/agent/mentor/check-in`, `/api/v1/agent/memory/{id}`
  (DELETE forgets, PATCH corrects), `/api/v1/chat/proposals/{id}/undo`.
- Model capabilities (structured output): `agent_step`, `memory_consolidation`, `mentor_message`, `code_audit`.
- Tests: `tests/test_agent_core.py`, `test_mentor.py`, `test_screen_agent.py` (scripted models, a real MCP server subprocess).
  The older chat tests run with `PERSONAL_OS_CHAT_ENGINE=legacy` (set in `conftest.py`).
