"""Non-RAG live-DB agent: "my appointments" / "my balance".

Every number, date and name in the reply comes straight from the tool result via string
formatting -- never from LLM generation. Ownership is enforced by get_appointments/get_balance
themselves (SQL filtered by context.patient_id), not by anything said here.
"""
from __future__ import annotations

from app.tools.hospital import get_appointments, get_balance

_UPCOMING_WORDS = ("next", "upcoming", "soonest")


def _format_appointment(a: dict) -> str:
    date_part, _, time_part = a["start_at"].partition("T")
    return f"{date_part} at {time_part[:5]} -- {a['department']} with {a['doctor_name']} at {a['campus']} ({a['status']})"


def handle_appointments(rewritten_query: str, context: dict) -> dict:
    patient_id = context.get("patient_id")
    if not patient_id:
        return {"route": "clarify", "reply": "I'll need you to be logged in to look up your appointments.",
                "citations": []}

    upcoming_only = any(w in rewritten_query.lower() for w in _UPCOMING_WORDS)
    result = get_appointments(patient_id, upcoming_only=upcoming_only, now=context.get("now"))
    appointments = result["appointments"]

    if not appointments:
        reply = "You have no upcoming appointments." if upcoming_only else "You have no appointments on file."
        return {"route": "tool", "reply": reply, "citations": []}

    if upcoming_only:
        reply = "Your next appointment is: " + _format_appointment(appointments[0])
    else:
        lines = [f"- {_format_appointment(a)}" for a in appointments]
        reply = "Your appointments:\n" + "\n".join(lines)

    return {"route": "tool", "reply": reply, "citations": []}


def handle_balance(context: dict) -> dict:
    patient_id = context.get("patient_id")
    if not patient_id:
        return {"route": "clarify", "reply": "I'll need you to be logged in to check your balance.",
                "citations": []}

    result = get_balance(patient_id)
    balance_due = result["balance_due"]
    invoices = result["invoices"]

    if balance_due <= 0:
        reply = "You have no outstanding balance."
    else:
        lines = [f"- {inv['description']}: ${inv['amount']:.2f}" for inv in invoices]
        reply = f"You owe ${balance_due:.2f} total:\n" + "\n".join(lines)

    return {"route": "tool", "reply": reply, "citations": []}
