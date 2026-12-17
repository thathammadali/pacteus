"""Registry-driven system prompt generator for Stage 1 Domain Router."""
from __future__ import annotations

from collections import defaultdict

from app.semantic.registry.definitions import CAPABILITY_REGISTRY
from app.semantic.registry.models import RoutingGroup

_GROUP_GUIDANCE: dict[RoutingGroup, str] = {
    RoutingGroup.SELF: "User bio/occupation/education/values, or persistent multi-year personality/work preferences (NOT assistant formatting)",
    RoutingGroup.AGENT: "Instructions on how the AI assistant should respond/behave (length, citations, tone, proactivity, clarification rules, stop recommending X)",
    RoutingGroup.PRESENT: "Tasks, reminders, promises/commitments to others, Eisenhower matrix moves, ongoing work/items, active/client/FYP/startup projects, courses, focus timer, updates/cancellations to P1/T1",
    RoutingGroup.PAST: "Hall of Fame/Shame achievements/regrets, Decision Journal entries or outcomes, explicit moral events",
    RoutingGroup.FUTURE: "Multi-week/month goals, aspirations, goal updates/pauses, or milestones (NOT immediate tonight/tomorrow tasks)",
    RoutingGroup.FINANCE: "Money spent/earned (`record`) or savings/revenue target goals (`create`), plus clarifying ambiguous transfers/amounts",
    RoutingGroup.RELATIONSHIPS: "Named other people (advisors, friends, colleagues — never 'User') and organizations/societies with user roles",
    RoutingGroup.CORES: "Concrete conduct/health/study/work events affecting Personal Cores OR explicit numeric Core score calibration",
    RoutingGroup.RULES: "Personal Constitution prohibitions, time limits, URL/app blockers, or personal behavioral principles",
    RoutingGroup.OPPORTUNITIES: "Saving or deciding (`pursue`/`dismiss`) on external roles, scholarships, fellowships, internships, or invites",
    RoutingGroup.SYSTEM: "Direct commands to close/quit an application (e.g. close Firefox, Close it)",
    RoutingGroup.KNOWLEDGE_QUERY: "Read-only questions asking what Pacteus knows, spending totals, quadrant contents, core scores, or what to do next",
}


def build_router_system_prompt() -> str:
    """Dynamically construct concise Domain Router instructions directly from CAPABILITY_REGISTRY."""
    cap_names_by_group: dict[RoutingGroup, list[str]] = defaultdict(list)
    for cap in CAPABILITY_REGISTRY.values():
        if cap.chat_support and cap.routing_group is not None:
            cap_names_by_group[cap.routing_group].append(cap.capability_id)

    group_lines: list[str] = []
    for grp in RoutingGroup:
        caps = ", ".join(cap_names_by_group.get(grp, [])) or "general"
        group_lines.append(f"- {grp.value} ({caps}): {_GROUP_GUIDANCE[grp]}")

    return (
        "Classify `input.message` into `turn_kind` and 0+ relevant `routing_groups`. NEVER generate entity payloads here.\n\n"
        "turn_kind definitions:\n"
        "- 'conversation': greetings, small talk, casual lifestyle updates ('eating more fruits lately'), quoted speech from others, hypotheticals ('what if...'), or explicit negations ('don't create / didn't buy'). Always set routing_groups=[].\n"
        "- 'read_only_query': user asks what Pacteus knows or asks for advice/priorities/totals without creating/modifying records. Set routing_groups=['KNOWLEDGE_QUERY'].\n"
        "- 'state_change': user states or requests creating, updating, completing, cancelling, calibrating, or saving one or more Pacteus items across relevant groups.\n"
        "- 'control': direct command to close an app -> ['SYSTEM'].\n"
        "- 'mixed': combines read-only query or control with state changes (e.g. ['KNOWLEDGE_QUERY', 'FINANCE'] or ['SYSTEM', 'RULES']).\n\n"
        "Routing groups:\n"
        + "\n".join(group_lines)
        + "\n\nKey routing distinctions:\n"
        "1. Set explicit_memory_request=true WHENEVER the user explicitly asks to remember, note down, keep in mind, or store a fact ('Remember ...', 'Note down ...', 'Store in memory ...', 'Update what you remember ...') — AND also include any matching structured groups (SELF/PRESENT/FINANCE/RELATIONSHIPS/AGENT/RULES/OPPORTUNITIES).\n"
        "2. Set pending_question_answered=true when context.pending_assistant_question is set and the user answers it.\n"
        "3. User's own study/work/sleep/quiet-workspace style ('I prefer working at night in silence', 'I work best with zero audio') -> turn_kind='state_change', routing_groups=['SELF']. Assistant reply length/tone/citation/assumption rules ('Keep your replies short', 'Never assume') -> ['AGENT'].\n"
        "4. Concrete immediate task ('practice tonight', 'remind me tomorrow') -> PRESENT; long-term multi-month target -> FUTURE.\n"
        "5. Statements quoting another person/article ('My friend texted: \"...\"', 'He wrote: \"...\"', 'In that podcast ... joked \"...\"') -> turn_kind='conversation', routing_groups=[].\n"
        "6. Do NOT route broad self-labels ('I am undisciplined', 'All my cores need attention') to CORES as actions; use conversation or needs_clarification=true.\n"
        "7. Multi-section bios/updates that include active projects, FYP, client work, or 'Ongoing Work' MUST include PRESENT alongside SELF/RELATIONSHIPS.\n"
        "8. When context.pending_assistant_question asks for details of a pending item (e.g. ongoing project name, task deadline, reminder time), ALWAYS include that item's routing group (e.g. PRESENT).\n\n"
        "Mini examples:\n"
        "- 'Good morning' -> turn_kind='conversation', routing_groups=[]\n"
        "- 'What do you know about me?' -> turn_kind='read_only_query', routing_groups=['KNOWLEDGE_QUERY']\n"
        "- 'Paid 1,500 PKR for coffee and promised Ali to send slides tomorrow' -> turn_kind='state_change', routing_groups=['FINANCE','PRESENT','RELATIONSHIPS']\n"
        "- 'Keep your replies short and cite Core tags' -> turn_kind='state_change', routing_groups=['AGENT']\n"
        "- 'Move P1 deadline to Sunday' (with pending P1) -> turn_kind='state_change', routing_groups=['PRESENT']"
    )
