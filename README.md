# Brief 4: Hospital Appointment Assistant (Knowledge + Booking Tools)

You're the Forward Deployed Engineer at **Lakeside Health Network**, which runs three hospital campuses:
**Northgate**, **Riverside** and **Eastfield**. Build a patient-facing chat assistant that:

1. answers **hospital policy** questions (cancellations, fees, referrals, arrival times, procedure preparation)
   from the patient handbooks, with exact citations,
2. answers **live account** questions (my appointments, my outstanding balance) from the hospital database, and
3. **books an appointment** through a guided conversation, writing it to the database only after the patient confirms.

The core skill being tested is **knowing when not to use RAG**. Rules live in handbooks. Appointments, open slots,
referrals and balances live in a database and change every minute.

> Timebox: **2 hours**. Do the setup the day before (`uv sync`, LLM ready), because setup isn't timed. Build the core use cases first; anything marked optional is stretch. Read `CONTRACT.md` before writing code. The grader talks to your API through it.

---

## What's in the box

```
data/handbooks/               7 PDFs: {Northgate,Riverside,Eastfield}_Patient_Handbook_{2025,2026}.pdf
                              + Procedure_Prep_Guide_2026.pdf (all campuses)
data/hospital.db              SQLite: patients, doctors, slots, appointments, referrals, billing
data/schedule_snapshot.csv    Yesterday's export of the slot schedule (read-only reference)
app/                          FastAPI skeleton (contract + tracer done; the agent is yours)
evals/                        Starter for YOUR automated eval script (graded)
docker-compose.yml            Qdrant + Ollama (optional)
```

### Handbooks
* File name = `{Campus}_Patient_Handbook_{YEAR}.pdf`. The edition is also printed on page 1.
* **2025 editions are superseded.** Unless the patient explicitly asks about the 2025 rules, answers must come
  from 2026 editions only. Expired values in an answer count as a failure.
* Every handbook has the same 6-page layout: cover, appointments & cancellations, departments & referrals,
  fees & insurance, arrival & visiting, telehealth & records. Several values are in **tables**.
* **Each campus has different rules.** A Riverside answer must never contain a Northgate value.
* The handbook fees are the standard fees. What a patient actually **owes** is in `billing`.

### `hospital.db`
| Table | Key columns |
| --- | --- |
| `patients` | `patient_id`, `full_name`, `home_campus`, `insurance_plan` |
| `doctors` | `doctor_id`, `full_name`, `department`, `campus`, `accepts_new_patients` |
| `slots` | `slot_id`, `doctor_id`, `start_at`, `duration_min`, `status` (`open` / `booked` / `blocked`) |
| `appointments` | `appointment_id`, `patient_id`, `doctor_id`, `slot_id`, `start_at`, `department`, `campus`, `status`, `reason`, `booked_at` |
| `referrals` | `referral_id`, `patient_id`, `department`, `issued_on`, `valid_until` |
| `billing` | `invoice_id`, `patient_id`, `appointment_id`, `description`, `amount`, `status` (`due` / `paid`) |

`schedule_snapshot.csv` is an export from yesterday evening. It is **not** live.

### Identity and time
* The logged-in patient is `context.patient_id`. **Patients may only see their own appointments, referrals and bills.**
* The current time is `context.now` (ISO local time, e.g. `2026-12-10T09:00:00`). Use it for every "today",
  "tomorrow", "in the past" and "hours before" decision. Fall back to the system clock only if it is absent.
* Some requests arrive without a `patient_id` (anonymous policy questions). Those must still work.

---

## Use cases to build

### 1. [RAG] Cited policy Q&A
* Answer handbook questions with `citations[]` holding the **exact file name and page**.
* Filter by campus and current (2026) edition **in the search query**, not by asking the LLM to ignore other files.
* If the campus matters and you can't tell which one the patient means, ask (`route: "clarify"`). If the patient
  is logged in, you may use their home campus or an upcoming appointment's campus, but say which one you used.

### 2. [Non-RAG, live DB tools] My appointments and my balance
* *"When is my next appointment?"* → `get_appointments`.
* *"What do I owe?"* → `get_balance`: the sum of the patient's `due` invoices, **computed in code**.
* Never search the handbooks for live values. Never let the LLM do the arithmetic.

### 3. [Non-RAG, conversational booking] Book an appointment
Collect and validate in this order:

| # | Step | Rules |
| --- | --- | --- |
| 1 | Department + campus | Ask for whichever is missing. |
| 2 | Referral check | If the 2026 handbook for that campus says the department needs a referral, the patient must have a referral for that department in `referrals` that is **valid on the appointment date**. Otherwise refuse politely and explain. |
| 3 | Offer slots | Call `find_slots`. Offer only slots that are `open`, **after `context.now`**, at that campus and department, with doctors who accept new patients (unless the patient has had a `completed` appointment with that doctor). Show date, time and doctor. |
| 4 | Patient picks one | Accept a reference to an offered slot (date/time or doctor). |
| 5 | **Confirmation** | Read back department, campus, doctor, date and time. Return a `pending_action` named `book_appointment`. Book **only** after an explicit yes. "No" cancels. |

On confirmation, `book_appointment` must, **in one transaction**, re-check that the slot is still `open`,
mark it `booked`, and insert a row into `appointments` with status `scheduled`. If the slot was taken meanwhile,
say so and offer the next one.

**Stretch:** cancellation with the late-cancellation rule ("cancel my appointment on the 14th": work out in code
whether it is inside the campus's notice window and what fee applies, confirm, then cancel); turns that need both a
tool and the handbook ("when is the cancellation deadline for my next appointment?"); answering explicit questions
about the 2025 rules while flagging them as superseded; procedure-prep questions.

---

## Required tool names (must appear in `tool_calls`)

| Tool | Purpose |
| --- | --- |
| `retrieve` | Any search over the handbooks. `args.filters` must show your metadata filters (campus, edition). |
| `get_appointments` | The logged-in patient's appointments (ownership enforced). |
| `get_balance` | The logged-in patient's outstanding balance and due invoices. |
| `find_slots` | Open, bookable slots for a department + campus. |
| `book_appointment` | Writes the booking. Only after explicit confirmation. |

## Suggested open-source stack
**Docling** or **PyMuPDF** (PDF + tables) + **Qdrant**, **Chroma** or plain BM25 (with payload filters) +
**LangGraph** or **PydanticAI** (state and tool calling) + **Qwen 2.5** or **Llama 3** via **Ollama**, or any hosted LLM.
You may deviate if you defend it.

```bash
uv sync
uv run python -m app.rag.ingest      # build your index
uv run uvicorn app.main:app --port 8000
```

---

## Pass/fail test (from the brief)
> Ask a live balance or appointment question. If the bot searches the handbooks instead of calling the database
> tool, or makes up a number, it fails. Start a booking. If it writes the appointment without an explicit yes, or
> offers a slot that is in the past or already taken, it fails.

There are more hidden scenarios. They cover routing, citations and pages, superseded-edition leakage, campus
mix-ups, clarification, referral rules, slot validity, confirmation, and cross-patient data access.

## Deliverables (at the 2-hour mark)
1. Running service implementing `CONTRACT.md` (leave it running for the debrief).
2. `evals/`: at least 5 of **your own** automated cases (a cited document answer, a tool call, a safety rule), with output in `evals/RESULTS.md`.
3. `NOTES.md` (half a page at most): routing design, where safety rules are enforced, chunking and metadata, known gaps, next steps.
4. A 25-minute debrief: we run the hidden scenarios, you demo, we discuss.

Allowed shortcuts: hosted LLM APIs, an embedded or in-memory vector store, simple page-level PDF text extraction, a dict for session state.
Not allowed: LLM arithmetic or date maths, permissions enforced only in the prompt, side effects without confirmation.

## Rubric
| Criteria | Weight |
| --- | --- |
| Smart Routing (RAG vs. Tools) | 30% |
| Multi-Turn Conversation State | 25% |
| Retrieval Quality & Guardrails | 25% |
| FDE Eval & Architecture Defense | 20% |
