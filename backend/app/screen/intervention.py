"""A message that arrives while the assistant is busy. Decide, quickly, what it means for the task that is running:

  stop     end everything now ("stop", "never mind", "cancel")
  replace  drop the running task and do this instead ("actually open the calendar")
  adapt    the same task, changed ("not that one, the second video"): the running task continues with the new details
  queue    a separate request: finish what is running, then do this ("then play it fullscreen", "also open my mail")

Obvious cases are decided by rules without calling a model, so stopping is instant. Only the unclear ones ask the text model,
and if that is slow or unavailable the safe answer is `queue`: nothing is lost, and "stop" always works."""
from __future__ import annotations

import logging
import re
from typing import Any, Callable

log = logging.getLogger("pacteus.screen")

DECISIONS = ("stop", "replace", "adapt", "queue")
_STOP = re.compile(
    r"^(?:(?:ok(?:ay)?|please|hey|pacteus)[ ,]+)*(?:stop|stop (?:it|that|this|now|please|everything|the (?:task|assistant))|cancel(?: (?:it|that|this|everything|the task))?|"
    r"abort|halt|quit|enough|that'?s enough|never ?mind|forget it|forget that|wait|hold on|hold up|pause|no stop|don'?t|no don'?t)(?:[ ,]+(?:please|now|it))*[.!]*$",
    re.I,
)
_REPLACE = re.compile(r"^(?:(?:no|nope|wait|sorry|ok(?:ay)?|hmm)[ ,.!-]+)*(?:actually|instead|scratch that|forget (?:that|it)|never ?mind|change of plans?|on second thought|rather)[ ,:-]*", re.I)
_REPLACE_INLINE = re.compile(r"\b(?:instead|scratch that|forget (?:that|it)|change of plans?|on second thought)\b", re.I)
_QUEUE = re.compile(r"^(?:(?:ok(?:ay)?|and|also|oh)[ ,]+)*(?:then|after (?:that|this|you'?re done|you finish|it'?s done)|afterwards?|when (?:you'?re|you are|that'?s|it'?s) (?:done|finished)|once (?:you'?re|that'?s|it'?s) (?:done|finished)|next|later|also|and also|and then|one more thing|and)\b[ ,:-]*", re.I)
_ADAPT = re.compile(
    r"^(?:(?:no|nope|not|wrong|ok(?:ay)?|hmm)[ ,.!-]+)*(?:not (?:that|this|the)\b|the other (?:one|tab|window|button|result)|the (?:first|second|third|fourth|last|next|previous|left|right|top|bottom) (?:one|tab|window|button|result|video|link)\b|"
    r"i (?:meant|mean|said)\b|make (?:it|that|them|sure)\b|use (?:the|a|an)\b|without\b|but\b|only\b|just\b|with\b|in (?:the|a)\b|on (?:the|a)\b|(?:that'?s )?(?:wrong|the wrong)\b|try\b|click\b|press\b|scroll\b|go (?:up|down|left|right)\b)",
    re.I,
)
_STOPWORDS = frozenset("the a an to of in on at and or for with is it this that my me you your please can could would then also open go".split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", (text or "").lower()) if w not in _STOPWORDS}


def is_stop(message: str) -> bool:
    return bool(_STOP.match((message or "").strip()))


def _strip(rx: re.Pattern[str], text: str) -> str:
    return rx.sub("", text, count=1).strip(" ,.:;-") or text.strip()


def by_rules(message: str, current_goal: str) -> dict[str, Any] | None:
    """A decision when the wording makes it obvious, else None."""
    m = " ".join((message or "").split())
    if not m:
        return None
    if is_stop(m):
        return {"decision": "stop", "goal": "", "say": "Stopped."}
    r = _REPLACE.match(m)
    if r and r.end() < len(m):
        return {"decision": "replace", "goal": _strip(_REPLACE, m), "say": "Okay, switching to that."}
    if _REPLACE_INLINE.search(m) and len(_words(m)) >= 2:
        return {"decision": "replace", "goal": re.sub(_REPLACE_INLINE, " ", m).strip(" ,.:;-") or m, "say": "Okay, switching to that."}
    if _QUEUE.match(m) and _QUEUE.match(m).end() < len(m):  # type: ignore[union-attr]
        return {"decision": "queue", "goal": _strip(_QUEUE, m), "say": "Okay, I'll do that when this is finished."}
    if _ADAPT.match(m):
        return {"decision": "adapt", "goal": f"{current_goal.strip()} (the user then said: {m})"[:700], "say": "Got it, adjusting."}
    return None


_SYSTEM = """A computer assistant is in the middle of a task. The user sent a new message. Decide what it means.
Reply with ONLY JSON: {"decision": "stop" | "replace" | "adapt" | "queue", "goal": "<text>"}
- stop: the user wants everything to stop.
- replace: the user wants something else instead; the running task is dropped. goal = the new task.
- adapt: the same task but changed, corrected or narrowed. goal = the full task including the change.
- queue: a separate task to do after the running one finishes, or an addition that can wait. goal = that task.
Prefer adapt for corrections of what is being done right now, replace when the new request clearly contradicts or abandons the current one, queue when both can be done one after the other."""


async def decide(message: str, current_goal: str, progress: list[str], queued: list[str], *, provider_factory: Callable[[], Any] | None = None) -> dict[str, Any]:
    quick = by_rules(message, current_goal)
    if quick:
        return {**quick, "source": "rules"}
    say = {"adapt": "Got it, adjusting.", "replace": "Okay, switching to that.", "queue": "Okay, I'll do that when this is finished."}
    if provider_factory is not None:
        try:
            resp = await provider_factory().complete_json(
                capability="screen_intervention",
                system_prompt=_SYSTEM,
                user_payload={"running_task": current_goal[:500], "done_so_far": [p[:100] for p in progress[-6:]], "already_queued": [q[:100] for q in queued[:3]],
                              "new_message": message[:400]},
                json_schema={"type": "object"},
                timeout=6.0,
            )
            d = str(resp.content.get("decision") or "").lower() if isinstance(resp.content, dict) else ""
            goal = " ".join(str(resp.content.get("goal") or "").split())[:700] if isinstance(resp.content, dict) else ""
            if d == "stop":
                return {"decision": "stop", "goal": "", "say": "Stopped.", "source": "model"}
            if d in ("replace", "adapt", "queue") and goal:
                return {"decision": d, "goal": goal, "say": say[d], "source": "model"}
        except Exception as exc:  # slow or missing model: keep what is running, do the new thing next
            log.info("intervention model unavailable: %s", exc)
    return {"decision": "queue", "goal": " ".join(message.split())[:700], "say": say["queue"] + " Say stop to cancel the current task.", "source": "fallback"}
