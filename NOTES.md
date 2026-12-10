# NOTES

## Running it
Prerequisites: Python 3.12 + `uv`, an OpenRouter API key (chat + embedding model, set in `.env`
from `.env.example`), and a Qdrant instance (Docker, or the local binary via `start_qdrant.sh`).

```bash
uv sync                               # install deps into .venv
cp .env.example .env                  # fill in OPENROUTER_API_KEY
./start_qdrant.sh                     # or: docker compose up qdrant
uv run python -m app.rag.ingest       # build the handbook index (run once, or after editing PDFs)
./start_app.sh                        # or: uv run uvicorn app.main:app --port 8000
```
`GET /healthz` returns `{"ok": true}` once ready. Alternatively `docker compose up` runs both
Qdrant and the app. Evals: `uv run python evals/run_evals.py --url http://localhost:8000`.

## Routing design
A LangGraph graph (`app/graph.py`) runs an LLM intent/guardrail node (`app/agents/router.py`)
that classifies each turn into `rag | tool_appointments | tool_balance | booking | clarify |
refuse | smalltalk`, and also rewrites the turn into a standalone query and extracts
campus/department/edition-year *hints*. One exception bypasses the router: if a booking is
already in progress (`state["booking"] is not None`, kept in the in-memory session dict in
`app/agent.py`), the turn goes straight to the booking agent, which owns the conversation
until it completes or the patient cancels. The router's hints are never used as raw filter/DB
values — they're passed through `normalize_campus`/`normalize_department` (whitelist match
against `CAMPUSES`/`DEPARTMENTS`) before use, so the LLM can route and extract text but can't
inject an arbitrary filter value.

## Where safety rules are enforced
All in deterministic Python, never in a prompt:
- **Ownership** — `get_appointments`/`get_balance` filter by `context.patient_id` in SQL; a
  record belonging to someone else looks like "not found" (`app/tools/hospital.py`).
- **Campus/edition filtering** — resolved in code (`rag_agent._resolve_campus`, defaulting to
  current edition via `current_edition_year()`) and passed as `retrieve()` filters, not left to
  the LLM to "ignore the wrong file."
- **Referral gating** — `app/workflows/booking.py: referral_ok()` checks a real `referrals` row
  valid on the appointment date; checked once before offering slots and re-checked right before
  booking.
- **Slot validity/race** — `find_slots` only returns `open`, future, campus+department-matching
  slots from doctors accepting new patients (or a returning patient); `book_appointment` re-checks
  `status='open'` inside one `BEGIN IMMEDIATE` transaction before booking.
- **Confirmation** — booking only fires on an explicit affirmative (`is_affirmative` regex) after
  a read-back summary; a `pending_action` is surfaced every turn a booking is awaiting that yes.
- Arithmetic (balance sum) and date comparisons (`now` vs. `start_at`) are always computed in
  code, never asked of the LLM.

## Chunking and metadata
One handbook page = one chunk (the brief's fixed 6-page layout maps cleanly to topics), plus one
extra chunk per detected table (via PyMuPDF `find_tables`) so a specific fee/referral/prep row is
retrievable without being buried in page prose. Metadata per chunk: `source` (file name), `page`,
`section` (first non-blank line of the page), `campus` (or `"all"` for the prep guide),
`edition_year`, `doc_type`. Qdrant filters on `campus` (`MatchAny` with `"all"`) and `edition_year`
(exact match, default = current year) — enforced as a query filter, not a prompt instruction.
Citations are only built from the metadata of chunks the model says it used, so a citation can
never name a file/page retrieval didn't actually return.

## Known gaps
- Stretch items not implemented: cancellation with late-fee calculation, combined tool+handbook
  turns (e.g. "cancellation deadline for my next appointment"), and procedure-prep as a distinct
  flow (it currently falls through to generic RAG, untested against that specific PDF).
- `REFERRAL_REQUIRED_DEPARTMENTS` is hand-encoded from the 2026 handbooks rather than derived from
  retrieval — correct today, but silently stale if a handbook edition changes the rule.
- Session state is an in-memory dict (per the brief's allowed shortcuts) — lost on restart, not
  safe for multiple workers.
- No reranking/MMR on retrieval; relies on top-k cosine similarity, so a borderline question could
  still pull a less relevant page/table ahead of the right one.


## Next steps
1. Add cancellation + late-fee workflow and the combined tool+RAG scenario.
2. Run `evals/run_evals.py` against the expanded `evals/cases.json` and commit `evals/RESULTS.md`.
3. Add a small reranker or lexical fallback (BM25) alongside vector search for low-score hits.
4. Model router — route each turn to a cheaper/faster model vs. a stronger one based on
   task complexity, instead of a single fixed chat model for everything.
5. Document OCR for complex documents — handle scanned/image-based handbook pages or tables
   that PyMuPDF text extraction can't parse cleanly.
6. Cross-encoder reranking gated on query complexity — only pay the reranking cost on
   ambiguous/multi-hit queries, skip it for simple lookups.
7. Tracing and observability via LangSmith — trace the LangGraph graph end-to-end (router
   decisions, retrieval, tool calls, booking state transitions) for debugging and eval analysis.
8. Derive `REFERRAL_REQUIRED_DEPARTMENTS` from retrieval instead of hand-encoding it, so a
   handbook edition change updates the rule instead of silently going stale.
9. Move session state out of the in-memory dict into a DB or Redis so it survives restarts
   and works across multiple workers.
