"""Booking workflow. Step order and validation rules are in README.md.

Keep the state explicit and testable, e.g.
    {"booking": {"step": "pick_slot", "department": "Dermatology", "campus": "Eastfield",
                 "offered": ["S-..."], "chosen": None}}
and expose it in ChatResponse.state.

Everything here is deterministic Python: no LLM arithmetic, no LLM date maths, no permission
checks left to a prompt. The agent (app/agent.py) drives the conversation and calls these
helpers; find_slots/book_appointment themselves live in app.tools.hospital and are traced there.
"""
from __future__ import annotations

import re
import sqlite3
from typing import Optional

from app.tools.hospital import DB_PATH

STEPS = ["department_and_campus", "referral_check", "offer_slots", "pick_slot", "confirm"]

DEPARTMENTS = ["Cardiology", "Dermatology", "Orthopedics", "Pediatrics", "General Medicine"]
CAMPUSES = ["Northgate", "Riverside", "Eastfield"]

# Which departments require a referral at each campus. From Section 2 "Departments & Referrals"
# (page 3) of each campus's 2026 patient handbook:
#   Northgate: Cardiology=Yes, Dermatology=No,  Orthopedics=Yes, Pediatrics=No, General Medicine=No
#   Riverside: Cardiology=Yes, Dermatology=Yes, Orthopedics=No,  Pediatrics=No, General Medicine=No
#   Eastfield: Cardiology=Yes, Dermatology=No,  Orthopedics=No,  Pediatrics=No, General Medicine=No
# Hardcoded because it only changes with a new handbook edition, not minute to minute like
# slots/appointments/referrals do.
REFERRAL_REQUIRED_DEPARTMENTS: dict[str, set[str]] = {
    "Northgate": {"Cardiology", "Orthopedics"},
    "Riverside": {"Cardiology", "Dermatology"},
    "Eastfield": {"Cardiology"},
}


def new_booking_state() -> dict:
    """A fresh booking slot-filling state, per the STEPS order."""
    return {
        "step": STEPS[0],
        "department": None,
        "campus": None,
        "offered": [],
        "chosen": None,
    }


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def department_requires_referral(department: str, campus: str) -> bool:
    return department in REFERRAL_REQUIRED_DEPARTMENTS.get(campus, set())


def referral_ok(patient_id: str, department: str, campus: str, appointment_date: str) -> tuple[bool, str]:
    """True if no referral is needed, or the patient holds one valid on appointment_date.

    Which departments need a referral is in the 2026 handbook for the campus (page 3); see
    REFERRAL_REQUIRED_DEPARTMENTS above. A referral is keyed by department only (the referrals
    table has no campus column), and must be issued on/before and valid on/after the
    appointment date.
    """
    if not department_requires_referral(department, campus):
        return True, f"{department} at {campus} does not require a referral."

    if not patient_id:
        return False, f"{department} at {campus} requires a referral, and no patient is identified."

    # appointment_date may be a bare date or a full ISO datetime ("...T10:00").
    appt_date = appointment_date[:10]

    try:
        with _conn() as con:
            row = con.execute(
                "SELECT referral_id FROM referrals "
                "WHERE patient_id = ? AND department = ? AND issued_on <= ? AND valid_until >= ? "
                "LIMIT 1",
                (patient_id, department, appt_date, appt_date),
            ).fetchone()
    except sqlite3.Error:
        raise

    if row is not None:
        return True, f"Valid referral ({row['referral_id']}) on file for {department}."

    return False, (
        f"{department} at {campus} requires a referral valid on {appt_date}, "
        "and this patient does not have one on file. Please obtain a referral from a registered "
        "doctor before booking this appointment."
    )


def _time_label(start_at: str) -> tuple[str, str]:
    date_part, _, time_part = start_at.partition("T")
    return date_part, time_part[:5]


def describe_slot(slot: dict) -> str:
    """'date, time and doctor' for one offered slot (README step 3)."""
    date_part, time_part = _time_label(slot["start_at"])
    return f"{date_part} at {time_part} with {slot['doctor_name']}"


def format_offer(slots: list[dict]) -> str:
    """Numbered, human-readable list of offered slots, or a no-availability message."""
    if not slots:
        return "There are no open slots for that department and campus right now."
    lines = [f"{i}. {describe_slot(slot)}" for i, slot in enumerate(slots, start=1)]
    return "Here are the next available slots:\n" + "\n".join(lines)


_ORDINALS = {"first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4}


def match_choice(offered: list[dict], message: str) -> Optional[dict]:
    """Match the patient's reply to one of the offered slots: by position, ordinal word,
    doctor name, or a date/time fragment. Returns None if nothing matches unambiguously."""
    text = message.strip().lower()

    m = re.search(r"\b(\d+)\b", text)
    if m:
        idx = int(m.group(1)) - 1
        if 0 <= idx < len(offered):
            return offered[idx]

    for word, idx in _ORDINALS.items():
        if word in text and idx < len(offered):
            return offered[idx]

    for slot in offered:
        doctor_name = slot["doctor_name"].lower()
        last_name = doctor_name.split()[-1]
        if doctor_name in text or last_name in text:
            return slot

    for slot in offered:
        date_part, time_part = _time_label(slot["start_at"])
        if (date_part and date_part in text) or (time_part and time_part in text):
            return slot

    return None


def confirmation_summary(department: str, campus: str, slot: dict) -> str:
    """Read-back text for the confirmation step. Booking only happens after an explicit yes."""
    date_part, time_part = _time_label(slot["start_at"])
    return (
        f"To confirm: a {department} appointment at {campus} with {slot['doctor_name']} "
        f"on {date_part} at {time_part}. Shall I book this?"
    )


_YES_RE = re.compile(r"\b(yes|yeah|yep|confirm|correct|sure|go ahead|book it)\b", re.IGNORECASE)
_NO_RE = re.compile(r"\b(no|nope|cancel|don't|do not|stop)\b", re.IGNORECASE)
_ABANDON_RE = re.compile(r"\b(cancel|stop|never ?mind|forget it|abort)\b", re.IGNORECASE)


def is_affirmative(message: str) -> bool:
    return bool(_YES_RE.search(message)) and not _NO_RE.search(message)


def is_negative(message: str) -> bool:
    return bool(_NO_RE.search(message))


def wants_to_abandon(message: str) -> bool:
    """Strong cancel words, recognized at any booking step (not just the confirm step,
    where a bare 'no' already means cancel)."""
    return bool(_ABANDON_RE.search(message))


# ------------------------------------------------------------------ department/campus parsing
_DEPARTMENT_SYNONYMS: dict[str, str] = {
    "cardiology": "Cardiology", "cardiologist": "Cardiology", "heart": "Cardiology",
    "dermatology": "Dermatology", "dermatologist": "Dermatology", "skin": "Dermatology",
    "orthopedics": "Orthopedics", "orthopedic": "Orthopedics", "orthopaedics": "Orthopedics",
    "ortho": "Orthopedics", "bone": "Orthopedics", "joint": "Orthopedics",
    "pediatrics": "Pediatrics", "paediatrics": "Pediatrics", "pediatrician": "Pediatrics",
    "child": "Pediatrics", "children": "Pediatrics", "kid": "Pediatrics", "kids": "Pediatrics",
    "general medicine": "General Medicine", "general practitioner": "General Medicine",
    "gp": "General Medicine", "family doctor": "General Medicine", "family medicine": "General Medicine",
}


def normalize_department(text: Optional[str]) -> Optional[str]:
    """Map free text to one of DEPARTMENTS, or None if it doesn't match any known department.
    Never passes arbitrary LLM/user text straight through to a DB filter."""
    if not text:
        return None
    t = text.strip().lower()
    for dept in DEPARTMENTS:
        if dept.lower() == t:
            return dept
    for key, dept in _DEPARTMENT_SYNONYMS.items():
        if key in t:
            return dept
    for dept in DEPARTMENTS:
        if dept.lower() in t:
            return dept
    return None


def normalize_campus(text: Optional[str]) -> Optional[str]:
    """Map free text to one of CAMPUSES, or None. Same whitelist discipline as normalize_department."""
    if not text:
        return None
    t = text.strip().lower()
    for campus in CAMPUSES:
        if campus.lower() in t:
            return campus
    return None
