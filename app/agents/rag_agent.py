"""RAG agent: cited policy Q&A over the patient handbooks.

Campus and edition are resolved in code and passed as retrieve() filters -- never left for the
LLM to "ignore the wrong files". Citations are built only from the metadata of chunks the model
says it actually used, so a citation can never name a file/page the retrieval step didn't return.
"""
from __future__ import annotations

from app.llm import chat_json
from app.rag.ingest import current_edition_year
from app.rag.retrieve import retrieve
from app.tools.hospital import get_appointments, get_patient

_SYSTEM = """You answer hospital policy questions ONLY using the numbered excerpts given to you \
from the patient handbook. Do not use outside knowledge and do not invent numbers, fees, dates \
or rules that are not present in the excerpts. If the excerpts don't answer the question, say so \
plainly. Keep the answer to 2-4 sentences.

Reply with ONLY a JSON object: {"answer": "...", "used": [list of excerpt numbers you relied on]}"""


def _resolve_campus(hint: str | None, context: dict) -> tuple[str | None, str | None]:
    """Returns (campus, note). note explains a fallback was used, per README step 1 of RAG."""
    if hint:
        return hint, None

    patient_id = context.get("patient_id")
    if not patient_id:
        return None, None

    patient = get_patient(patient_id)
    if patient.get("found") and patient.get("home_campus"):
        home = patient["home_campus"]
        return home, f"(using your home campus, {home})"

    now = context.get("now")
    if now:
        appts = get_appointments(patient_id, upcoming_only=True, now=now)["appointments"]
        if appts:
            campus = appts[0]["campus"]
            return campus, f"(using the campus of your upcoming appointment, {campus})"

    return None, None


def handle(rewritten_query: str, campus_hint: str | None, edition_year_hint: int | None, context: dict) -> dict:
    """Returns {"route", "reply", "citations"} -- route may be downgraded to "clarify"."""
    campus, note = _resolve_campus(campus_hint, context)

    if campus is None:
        return {
            "route": "clarify",
            "reply": "Which campus is this about -- Northgate, Riverside or Eastfield?",
            "citations": [],
        }

    edition_year = edition_year_hint or current_edition_year()
    filters = {"campus": campus, "edition_year": edition_year}
    hits = retrieve(rewritten_query, filters=filters, top_k=4)

    if not hits:
        edition_note = f" in the {edition_year} edition" if edition_year_hint else ""
        reply = f"I couldn't find anything about that for {campus}{edition_note}."
        if note:
            reply += f" {note}"
        return {"route": "rag", "reply": reply, "citations": []}

    excerpts = "\n\n".join(
        f"[{i}] ({h['source']} p.{h['page']}): {h['text'][:800]}" for i, h in enumerate(hits, start=1)
    )
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": f"Question: {rewritten_query}\n\nExcerpts:\n{excerpts}"},
    ]
    result = chat_json(messages, default={"answer": "", "used": list(range(1, len(hits) + 1))})

    answer = (result.get("answer") or "").strip()
    used_indices = [i for i in result.get("used") or [] if isinstance(i, int) and 1 <= i <= len(hits)]
    if not used_indices:
        used_indices = [1]  # at minimum cite the top hit the answer was most likely drawn from
    if not answer:
        answer = hits[0]["text"][:400]

    if edition_year_hint:
        answer += f" (Note: this is the {edition_year} rule, which has since been superseded.)"
    if note:
        answer += f" {note}"

    citations = [
        {"source": hits[i - 1]["source"], "page": hits[i - 1]["page"], "section": hits[i - 1].get("section"),
         "chunk_id": hits[i - 1].get("chunk_id")}
        for i in used_indices
    ]

    return {"route": "rag", "reply": answer, "citations": citations}
