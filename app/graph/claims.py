"""Claims graph (LangGraph): collect -> classify -> open/escalate.

Ported design from the previous prototype, not its code. The graph
runs one turn per inbound message; durable state lives in the
``claims`` row (stage + collected_info), so the graph itself is
stateless between turns and every transition is unit-testable.

Nodes: ``collect_info`` (multi-turn FNOL answers), ``classify``
(simple vs severe; deterministic rules, LLM only as an injected
override in the service layer), ``open_claim``, ``relay``,
``escalate``, ``close``. Severe always escalates to a human.
"""

import re
import unicodedata
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.prompts import claims as prompts

REQUIRED_FIELDS = ("description", "occurred_at", "location", "plate")

_SEVERE_KEYWORDS = (
    "vitima",
    "ferido",
    "feridos",
    "morte",
    "morreu",
    "hospital",
    "incendio",
    "pegou fogo",
    "roubaram o carro",
    "roubaram meu carro",
    "furto total",
    "roubo total",
    "terceiro",
    "terceiros",
    "capotou",
    "perda total",
)

_TYPE_KEYWORDS = (
    ("tow", ("guincho", "rebocar", "nao liga", "pane")),
    ("glass", ("vidro", "parabrisa", "para-brisa")),
    ("theft", ("roubo", "roubaram", "furto", "furtaram")),
    ("fire", ("incendio", "fogo")),
    ("collision", ("batida", "colisao", "acidente", "bateram", "capotou")),
    ("residential", ("residencial", "casa", "apartamento", "vazamento")),
)


class ClaimState(TypedDict, total=False):
    stage: str
    collected: dict[str, str]
    awaiting: str | None
    latest_message: str
    action: str | None  # relay | close | None (admin-driven turns)
    relay_message: str | None
    severity: str | None
    claim_type: str | None
    protocol: str | None
    reply: str | None
    summary: str | None
    escalate: bool


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def classify_severity(collected: dict[str, str]) -> tuple[str, str]:
    """Deterministic (severity, claim_type) from collected answers."""
    text = _normalize(" ".join(collected.values()))
    claim_type = "other"
    for candidate, keywords in _TYPE_KEYWORDS:
        if any(keyword in text for keyword in keywords):
            claim_type = candidate
            break
    severity = "severe" if any(keyword in text for keyword in _SEVERE_KEYWORDS) else "simple"
    return severity, claim_type


def _missing(collected: dict[str, str]) -> list[str]:
    return [field for field in REQUIRED_FIELDS if not collected.get(field)]


def collect_info(state: ClaimState) -> ClaimState:
    collected = dict(state.get("collected") or {})
    awaiting = state.get("awaiting")
    message = (state.get("latest_message") or "").strip()
    if message:
        if awaiting and awaiting in REQUIRED_FIELDS and not collected.get(awaiting):
            collected[awaiting] = message
        elif not collected.get("description"):
            collected["description"] = message
    missing = _missing(collected)
    if missing:
        next_field = missing[0]
        return {
            "stage": "collecting",
            "collected": collected,
            "awaiting": next_field,
            "reply": prompts.COLLECT_QUESTIONS[next_field],
            "escalate": False,
        }
    return {
        "stage": "classified",
        "collected": collected,
        "awaiting": None,
        "reply": None,
        "escalate": False,
    }


def classify(state: ClaimState) -> ClaimState:
    severity, claim_type = classify_severity(state.get("collected") or {})
    return {"severity": severity, "claim_type": claim_type}


def open_claim(state: ClaimState) -> ClaimState:
    protocol = state.get("protocol") or "pending"
    return {
        "stage": "open",
        "reply": prompts.OPEN_REPLY.format(protocol=protocol),
        "escalate": False,
    }


def escalate(state: ClaimState) -> ClaimState:
    collected = state.get("collected") or {}
    summary = (
        "SEVERE CLAIM ESCALATION\n"
        f"type: {state.get('claim_type') or 'other'}\n"
        f"description: {collected.get('description', '-')}\n"
        f"occurred_at: {collected.get('occurred_at', '-')}\n"
        f"location: {collected.get('location', '-')}\n"
        f"plate: {collected.get('plate', '-')}"
    )
    return {
        "stage": "escalated",
        "reply": prompts.ESCALATE_REPLY,
        "summary": summary,
        "escalate": True,
    }


def relay(state: ClaimState) -> ClaimState:
    protocol = state.get("protocol") or "pending"
    message = state.get("relay_message") or ""
    return {
        "reply": prompts.RELAY_PREFIX.format(protocol=protocol, message=message),
        "escalate": False,
    }


def close(state: ClaimState) -> ClaimState:
    protocol = state.get("protocol") or "pending"
    return {
        "stage": "closed",
        "reply": prompts.CLOSE_REPLY.format(protocol=protocol),
        "escalate": False,
    }


def _entry(state: ClaimState) -> str:
    if state.get("action") == "relay":
        return "relay"
    if state.get("action") == "close":
        return "close"
    return "collect_info"


def _after_collect(state: ClaimState) -> str:
    return "classify" if state.get("stage") == "classified" else "end"


def _after_classify(state: ClaimState) -> str:
    return "escalate" if state.get("severity") == "severe" else "open_claim"


def build_claims_graph() -> Any:
    graph = StateGraph(ClaimState)
    graph.add_node("collect_info", collect_info)
    graph.add_node("classify", classify)
    graph.add_node("open_claim", open_claim)
    graph.add_node("relay", relay)
    graph.add_node("escalate", escalate)
    graph.add_node("close", close)
    graph.add_conditional_edges(
        START,
        _entry,
        {"collect_info": "collect_info", "relay": "relay", "close": "close"},
    )
    graph.add_conditional_edges(
        "collect_info", _after_collect, {"classify": "classify", "end": END}
    )
    graph.add_conditional_edges(
        "classify",
        _after_classify,
        {"open_claim": "open_claim", "escalate": "escalate"},
    )
    for node in ("open_claim", "relay", "escalate", "close"):
        graph.add_edge(node, END)
    return graph.compile()


_GRAPH = build_claims_graph()


def run_claim_turn(state: ClaimState) -> ClaimState:
    """Run one graph turn and return the merged state."""
    result: ClaimState = _GRAPH.invoke(state)
    return {**state, **result}


_PLATE = re.compile(r"^[A-Za-z]{3}-?\d[A-Za-z0-9]\d{2}$")


def looks_like_plate(value: str) -> bool:
    return bool(_PLATE.match(value.strip()))
