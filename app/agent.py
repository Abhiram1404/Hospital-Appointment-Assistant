"""Agent entry point: wires the HTTP layer to the multi-agent graph (app/graph.py).

    classify turn (app/agents/router.py) ──► rag       → app/agents/rag_agent.py
                                         ├──► tool      → app/agents/qa_agent.py
                                         ├──► workflow  → app/agents/booking_agent.py
                                         └──► clarify/refuse/smalltalk

Session state is a plain dict keyed by session_id (an allowed shortcut per the brief): chat
history for query rewriting, and the in-progress booking state (or None). Everything
side-effecting (retrieve, get_appointments, get_balance, find_slots, book_appointment) is traced
automatically by @traced_tool; this module never hand-writes a tool_calls entry.

context.patient_id is identity and context.now is the clock -- both are read from req.context
only, never parsed out of req.message, all the way down through the agents.
"""
from __future__ import annotations

from app.contract import ChatRequest, ChatResponse, Citation, PendingAction
from app.graph import build_graph

_HISTORY_WINDOW = 8


class Agent:
    def __init__(self) -> None:
        self.ready = False
        self.sessions: dict[str, dict] = {}
        self.graph = build_graph()

    async def startup(self) -> None:
        self.ready = True

    def reset(self, session_id: str) -> None:
        self.sessions.pop(session_id, None)

    async def handle_turn(self, req: ChatRequest) -> ChatResponse:
        session = self.sessions.setdefault(req.session_id, {"history": [], "booking": None})
        session["history"].append({"role": "user", "content": req.message})

        input_state = {
            "message": req.message,
            "context": req.context,
            "history": session["history"][-_HISTORY_WINDOW:],
            "booking": session["booking"],
        }

        result = await self.graph.ainvoke(input_state)

        session["booking"] = result.get("booking")
        reply = result.get("reply", "")
        session["history"].append({"role": "assistant", "content": reply})

        pending = result.get("pending_action")
        citations = result.get("citations") or []

        return ChatResponse(
            reply=reply,
            route=result.get("route", "smalltalk"),
            citations=[Citation(**c) for c in citations],
            pending_action=PendingAction(**pending) if pending else None,
            state=result.get("extra_state", {}),
        )
