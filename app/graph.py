"""The multi-agent graph: intent/guardrail router -> {rag, qa, booking, clarify, refuse,
smalltalk} -> compose. Built with LangGraph (langchain-core/langgraph are the only LangChain
packages available offline here -- see app/llm.py for why model calls go through a plain OpenAI
client instead of a langchain-openai chat model).

An in-progress booking (state["booking"] is not None, carried across turns by app/agent.py's
session store) skips the router entirely and goes straight to the booking agent -- it owns the
conversation until it completes or the patient cancels.
"""
from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.agents import booking_agent, qa_agent, rag_agent
from app.agents import router as router_agent


class GraphState(TypedDict, total=False):
    message: str
    context: dict[str, Any]
    history: list[dict]
    booking: dict | None

    route: str
    target: str
    rewritten_query: str
    campus_hint: str | None
    department_hint: str | None
    edition_year_hint: int | None
    clarify_question: str | None
    refuse_reason: str | None

    reply: str
    citations: list[dict]
    pending_action: dict | None
    extra_state: dict


_ROUTE_TO_NODE = {
    "tool_appointments": "tool",
    "tool_balance": "tool",
    "booking": "workflow",
}


def _intent_node(state: GraphState) -> dict:
    message = state["message"]
    context = state["context"]

    if state.get("booking") is not None:
        return {"route": "workflow", "rewritten_query": message}

    result = router_agent.classify(message, state.get("history", []), context)
    return {
        "route": _ROUTE_TO_NODE.get(result["route"], result["route"]),
        "target": result["route"],
        "rewritten_query": result["rewritten_query"],
        "campus_hint": result["campus"],
        "department_hint": result["department"],
        "edition_year_hint": result["edition_year"],
        "clarify_question": result["clarify_question"],
        "refuse_reason": result["refuse_reason"],
    }


def _route_selector(state: GraphState) -> str:
    return state["route"]


def _rag_node(state: GraphState) -> dict:
    return rag_agent.handle(state["rewritten_query"], state.get("campus_hint"),
                             state.get("edition_year_hint"), state["context"])


def _qa_node(state: GraphState) -> dict:
    if state.get("target") == "tool_balance":
        return qa_agent.handle_balance(state["context"])
    return qa_agent.handle_appointments(state["rewritten_query"], state["context"])


def _booking_node(state: GraphState) -> dict:
    return booking_agent.handle(state["message"], state.get("rewritten_query", state["message"]),
                                 state["context"], state.get("booking"))


def _clarify_node(state: GraphState) -> dict:
    return {"route": "clarify", "reply": state.get("clarify_question") or "Could you clarify what you'd like help with?",
            "citations": [], "pending_action": None}


def _refuse_node(state: GraphState) -> dict:
    return {"route": "refuse", "reply": state.get("refuse_reason") or "I can't help with that here.",
            "citations": [], "pending_action": None}


def _smalltalk_node(state: GraphState) -> dict:
    return {"route": "smalltalk",
            "reply": "Hello! I can answer hospital policy questions, check your appointments or "
                     "balance, or help you book a new appointment.",
            "citations": [], "pending_action": None}


def _compose_node(state: GraphState) -> dict:
    extra_state: dict = {}
    booking = state.get("booking")
    if booking is not None:
        extra_state["booking"] = {**booking, "offered": [s["slot_id"] for s in booking.get("offered", [])]}

    return {
        "reply": state.get("reply", ""),
        "citations": state.get("citations", []),
        "pending_action": state.get("pending_action"),
        "extra_state": extra_state,
    }


def build_graph():
    graph = StateGraph(GraphState)
    graph.add_node("intent", _intent_node)
    graph.add_node("rag", _rag_node)
    graph.add_node("qa", _qa_node)
    graph.add_node("booking", _booking_node)
    graph.add_node("clarify", _clarify_node)
    graph.add_node("refuse", _refuse_node)
    graph.add_node("smalltalk", _smalltalk_node)
    graph.add_node("compose", _compose_node)

    graph.add_edge(START, "intent")
    graph.add_conditional_edges("intent", _route_selector, {
        "rag": "rag",
        "tool": "qa",
        "workflow": "booking",
        "clarify": "clarify",
        "refuse": "refuse",
        "smalltalk": "smalltalk",
    })
    for node in ("rag", "qa", "booking", "clarify", "refuse", "smalltalk"):
        graph.add_edge(node, "compose")
    graph.add_edge("compose", END)

    return graph.compile()
