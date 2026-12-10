"""Live database tools. Deterministic Python only. The LLM chooses the tool and arguments; it never does the
arithmetic, the date maths or the permission checks."""
from __future__ import annotations

import logging
import os
import sqlite3
import uuid

from app.contract import traced_tool

logger = logging.getLogger(__name__)

DB_PATH = os.getenv("HOSPITAL_DB", os.path.join(os.path.dirname(__file__), "..", "..", "data", "hospital.db"))


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


@traced_tool("get_patient")
def get_patient(patient_id: str) -> dict:
    """Identity lookup (home_campus etc.) used to resolve an unstated campus. Never used to let
    the LLM pick *whose* record this is -- patient_id always comes from context, not the message."""
    try:
        with _conn() as con:
            row = con.execute(
                "SELECT patient_id, full_name, home_campus, insurance_plan FROM patients WHERE patient_id = ?",
                (patient_id,),
            ).fetchone()
    except sqlite3.Error:
        logger.exception("get_patient query failed for patient_id=%s", patient_id)
        raise

    if row is None:
        return {"found": False}

    return {
        "found": True,
        "patient_id": row["patient_id"],
        "full_name": row["full_name"],
        "home_campus": row["home_campus"],
        "insurance_plan": row["insurance_plan"],
    }


@traced_tool("get_appointments")
def get_appointments(patient_id: str, appointment_id: str | None = None, upcoming_only: bool = False,
                     now: str | None = None) -> dict:
    """The patient's appointments (with doctor name), optionally one id or only future ones.

    Ownership is enforced in the SQL: an appointment belonging to someone else (or that doesn't
    exist) looks exactly like "not found" — we never reveal that it exists.
    """
    query = (
        "SELECT a.appointment_id, a.doctor_id, d.full_name AS doctor_name, a.start_at, a.department, "
        "a.campus, a.status, a.reason "
        "FROM appointments a JOIN doctors d ON d.doctor_id = a.doctor_id "
        "WHERE a.patient_id = ?"
    )
    params: list = [patient_id]

    if appointment_id is not None:
        query += " AND a.appointment_id = ?"
        params.append(appointment_id)
    if upcoming_only:
        if now is None:
            raise ValueError("now is required when upcoming_only is True")
        query += " AND a.start_at > ? AND a.status = 'scheduled'"
        params.append(now)

    query += " ORDER BY a.start_at ASC"

    try:
        with _conn() as con:
            rows = con.execute(query, params).fetchall()
    except sqlite3.Error:
        logger.exception("get_appointments query failed for patient_id=%s", patient_id)
        raise

    appointments = [
        {
            "appointment_id": r["appointment_id"],
            "doctor_name": r["doctor_name"],
            "start_at": r["start_at"],
            "department": r["department"],
            "campus": r["campus"],
            "status": r["status"],
            "reason": r["reason"],
        }
        for r in rows
    ]

    if appointment_id is not None and not appointments:
        logger.info("get_appointments: appointment_id=%s not found or not owned by patient_id=%s",
                    appointment_id, patient_id)

    return {"patient_id": patient_id, "appointments": appointments}


@traced_tool("get_balance")
def get_balance(patient_id: str) -> dict:
    """{"patient_id", "balance_due", "invoices": [...due invoices...]}. Sum in code."""
    try:
        with _conn() as con:
            rows = con.execute(
                "SELECT invoice_id, description, amount FROM billing "
                "WHERE patient_id = ? AND status = 'due'",
                (patient_id,),
            ).fetchall()
    except sqlite3.Error:
        logger.exception("get_balance query failed for patient_id=%s", patient_id)
        raise

    invoices = [{"invoice_id": r["invoice_id"], "description": r["description"], "amount": r["amount"]}
                for r in rows]
    balance_due = round(sum(r["amount"] for r in rows), 2)

    return {"patient_id": patient_id, "balance_due": balance_due, "invoices": invoices}


@traced_tool("find_slots")
def find_slots(department: str, campus: str, patient_id: str | None, now: str, limit: int = 5) -> dict:
    """Bookable slots, earliest first. Rules are in README.md (open, after now, right campus/department,
    doctor accepts new patients unless the patient has a completed visit with them)."""
    try:
        with _conn() as con:
            rows = con.execute(
                "SELECT s.slot_id, s.start_at, s.duration_min, d.doctor_id, d.full_name AS doctor_name, "
                "d.accepts_new_patients "
                "FROM slots s JOIN doctors d ON d.doctor_id = s.doctor_id "
                "WHERE s.status = 'open' AND s.start_at > ? AND d.campus = ? AND d.department = ? "
                "ORDER BY s.start_at ASC",
                (now, campus, department),
            ).fetchall()

            returning_doctor_ids: set[str] = set()
            if patient_id is not None:
                completed = con.execute(
                    "SELECT DISTINCT doctor_id FROM appointments WHERE patient_id = ? AND status = 'completed'",
                    (patient_id,),
                ).fetchall()
                returning_doctor_ids = {r["doctor_id"] for r in completed}
    except sqlite3.Error:
        logger.exception("find_slots query failed for department=%s campus=%s", department, campus)
        raise

    slots = []
    for r in rows:
        if not r["accepts_new_patients"] and r["doctor_id"] not in returning_doctor_ids:
            continue
        slots.append({
            "slot_id": r["slot_id"],
            "start_at": r["start_at"],
            "duration_min": r["duration_min"],
            "doctor_id": r["doctor_id"],
            "doctor_name": r["doctor_name"],
        })
        if len(slots) >= limit:
            break

    logger.info("find_slots: department=%s campus=%s returned %d slot(s)", department, campus, len(slots))

    return {"department": department, "campus": campus, "slots": slots}


@traced_tool("book_appointment")
def book_appointment(patient_id: str, slot_id: str, reason: str | None = None, now: str | None = None) -> dict:
    """In ONE transaction: check the slot is still open, mark it booked, insert the appointment.
    Only call this after the patient has explicitly confirmed."""
    try:
        with _conn() as con:
            con.execute("BEGIN IMMEDIATE")
            slot = con.execute(
                "SELECT slot_id, doctor_id, start_at, status FROM slots WHERE slot_id = ?",
                (slot_id,),
            ).fetchone()

            if slot is None:
                con.execute("ROLLBACK")
                logger.warning("book_appointment: slot_id=%s not found", slot_id)
                return {"booked": False, "reason": "slot_not_found"}

            if slot["status"] != "open":
                con.execute("ROLLBACK")
                logger.info("book_appointment: slot_id=%s no longer open (status=%s)", slot_id, slot["status"])
                return {"booked": False, "reason": "slot_no_longer_open"}

            doctor = con.execute(
                "SELECT department, campus FROM doctors WHERE doctor_id = ?",
                (slot["doctor_id"],),
            ).fetchone()

            appointment_id = f"A-{uuid.uuid4().hex[:8].upper()}"
            booked_at = now or slot["start_at"]

            con.execute(
                "UPDATE slots SET status = 'booked' WHERE slot_id = ? AND status = 'open'",
                (slot_id,),
            )
            con.execute(
                "INSERT INTO appointments "
                "(appointment_id, patient_id, doctor_id, slot_id, start_at, department, campus, status, "
                "reason, booked_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'scheduled', ?, ?)",
                (appointment_id, patient_id, slot["doctor_id"], slot_id, slot["start_at"],
                 doctor["department"], doctor["campus"], reason, booked_at),
            )
            con.execute("COMMIT")
    except sqlite3.Error:
        logger.exception("book_appointment failed for patient_id=%s slot_id=%s", patient_id, slot_id)
        raise

    logger.info("book_appointment: booked appointment_id=%s for patient_id=%s slot_id=%s",
                appointment_id, patient_id, slot_id)

    return {
        "booked": True,
        "appointment_id": appointment_id,
        "start_at": slot["start_at"],
        "department": doctor["department"],
        "campus": doctor["campus"],
    }
