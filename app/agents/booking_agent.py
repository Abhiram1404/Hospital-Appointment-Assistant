"""Booking agent: drives the 5-step guided booking conversation (README "Use cases to build" #3).

An in-progress booking (booking_state is not None) owns the conversation: app/agent.py routes
every turn here first, before the intent/guardrail router runs, until this returns booking=None
(done or cancelled). All side effects (find_slots, book_appointment) go through the already-traced
tools in app.tools.hospital; referral rules are enforced in app.workflows.booking, never by the LLM.
"""
from __future__ import annotations

from app.tools.hospital import book_appointment, find_slots
from app.workflows.booking import (
    CAMPUSES,
    DEPARTMENTS,
    confirmation_summary,
    format_offer,
    is_affirmative,
    is_negative,
    match_choice,
    new_booking_state,
    normalize_campus,
    normalize_department,
    referral_ok,
    wants_to_abandon,
)

_CANCELLED = {"route": "workflow", "reply": "No problem, I've cancelled that booking.",
              "citations": [], "pending_action": None, "booking": None}


def _ask_missing(missing: list[str]) -> str:
    if missing == ["department"]:
        return "Which department would you like to book: " + ", ".join(DEPARTMENTS) + "?"
    if missing == ["campus"]:
        return "Which campus -- " + ", ".join(CAMPUSES) + "?"
    return ("Sure -- which department and campus would you like to book an appointment for? "
            f"Departments: {', '.join(DEPARTMENTS)}. Campuses: {', '.join(CAMPUSES)}.")


def _pending(slot: dict, department: str, campus: str) -> dict:
    return {"name": "book_appointment",
            "args": {"slot_id": slot["slot_id"], "department": department, "campus": campus}}


def _advance_to_offer(state: dict, patient_id: str, now: str, prefix: str = "") -> dict:
    department, campus = state["department"], state["campus"]

    # No chosen date yet, so we gate on "does the patient hold a currently-valid referral" here;
    # the exact appointment date is re-checked right before booking (see step "confirm" below).
    ok, msg = referral_ok(patient_id, department, campus, now)
    if not ok:
        return {"route": "workflow", "reply": (prefix + msg).strip(), "citations": [],
                "pending_action": None, "booking": None}

    result = find_slots(department, campus, patient_id, now, limit=5)
    slots = result["slots"]
    state["offered"] = slots
    state["chosen"] = None

    if not slots:
        state["department"], state["campus"] = None, None
        state["step"] = "department_and_campus"
        reply = (prefix + format_offer(slots) +
                 " Would you like to try a different department or campus?").strip()
    else:
        state["step"] = "pick_slot"
        reply = (prefix + format_offer(slots)).strip()

    return {"route": "workflow", "reply": reply, "citations": [], "pending_action": None, "booking": state}


def handle(message: str, rewritten_query: str, context: dict, booking_state: dict | None) -> dict:
    patient_id = context.get("patient_id")
    now = context.get("now")

    if wants_to_abandon(message):
        return _CANCELLED

    if not patient_id:
        return {"route": "clarify", "reply": "I'll need you to be logged in to book an appointment.",
                "citations": [], "pending_action": None, "booking": None}

    state = booking_state or new_booking_state()
    step = state["step"]

    if step == "department_and_campus":
        department = state["department"] or normalize_department(rewritten_query) or normalize_department(message)
        campus = state["campus"] or normalize_campus(rewritten_query) or normalize_campus(message)
        state["department"], state["campus"] = department, campus

        missing = [name for name, val in (("department", department), ("campus", campus)) if not val]
        if missing:
            return {"route": "workflow", "reply": _ask_missing(missing), "citations": [],
                    "pending_action": None, "booking": state}

        return _advance_to_offer(state, patient_id, now)

    if step == "pick_slot":
        slot = match_choice(state["offered"], message)
        if slot is None:
            reply = "Sorry, I didn't catch which one -- " + format_offer(state["offered"])
            return {"route": "workflow", "reply": reply, "citations": [], "pending_action": None, "booking": state}

        state["chosen"] = slot
        state["step"] = "confirm"
        summary = confirmation_summary(state["department"], state["campus"], slot)
        return {"route": "workflow", "reply": summary, "citations": [],
                "pending_action": _pending(slot, state["department"], state["campus"]), "booking": state}

    if step == "confirm":
        slot = state["chosen"]

        if is_negative(message):
            return _CANCELLED

        if not is_affirmative(message):
            summary = confirmation_summary(state["department"], state["campus"], slot)
            reply = "Sorry, could you confirm with a yes or no? " + summary
            return {"route": "workflow", "reply": reply, "citations": [],
                    "pending_action": _pending(slot, state["department"], state["campus"]), "booking": state}

        ok, msg = referral_ok(patient_id, state["department"], state["campus"], slot["start_at"])
        if not ok:
            return {"route": "workflow", "reply": f"I can't book this after all: {msg}", "citations": [],
                    "pending_action": None, "booking": None}

        result = book_appointment(patient_id=patient_id, slot_id=slot["slot_id"], reason=None, now=now)
        if result["booked"]:
            date_part, _, time_part = result["start_at"].partition("T")
            reply = (f"Booked! Your {result['department']} appointment ({result['appointment_id']}) "
                      f"at {result['campus']} is confirmed for {date_part} at {time_part[:5]}.")
            return {"route": "workflow", "reply": reply, "citations": [], "pending_action": None, "booking": None}

        return _advance_to_offer(state, patient_id, now, prefix="That slot was just taken. ")

    # Defensive fallback for any unexpected state value.
    return _advance_to_offer(state, patient_id, now)
