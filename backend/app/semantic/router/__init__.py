"""Stage 1 Lightweight Domain Router."""
from app.semantic.router.prompts import build_router_system_prompt
from app.semantic.router.schemas import DomainRouterOutput, RoutingGroupLiteral, TurnKind
from app.semantic.router.service import route_message

__all__ = [
    "DomainRouterOutput",
    "RoutingGroupLiteral",
    "TurnKind",
    "build_router_system_prompt",
    "route_message",
]
