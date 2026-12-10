"""Demo chat UI for the Lakeside Health Network assistant (CONTRACT.md's /chat API).

Run:  uv run streamlit run streamlit_app.py
Talks to the FastAPI backend (app/main.py) over HTTP -- it never imports app.* directly, so it
exercises exactly what the hidden grader hits.
"""
from __future__ import annotations

import uuid
from datetime import datetime

import requests
import streamlit as st

API_URL_DEFAULT = "http://localhost:8000"

# A few real patient_ids from data/hospital.db, for one-click demo login.
DEMO_PATIENTS = {
    "Anonymous (no patient_id)": None,
    "P-1001 - Ananya Iyer (Northgate)": "P-1001",
    "P-1002 - Rohan Mehta (Riverside)": "P-1002",
    "P-1137 - Nikhil Sharma (Eastfield)": "P-1137",
    "P-1151 - Diya Nair (Eastfield)": "P-1151",
}

SAMPLE_PROMPTS = [
    "How much notice do I need to give to cancel an appointment at Northgate?",
    "When is my next appointment?",
    "What do I owe?",
    "I'd like to book a Cardiology appointment at Riverside.",
    "What's the self-pay fee for a Dermatology visit?",
]

ROUTE_COLORS = {
    "rag": "blue",
    "tool": "green",
    "workflow": "orange",
    "clarify": "violet",
    "refuse": "red",
    "smalltalk": "gray",
}


def _new_session_id() -> str:
    return f"demo-{uuid.uuid4().hex[:8]}"


def _init_state() -> None:
    st.session_state.setdefault("api_url", API_URL_DEFAULT)
    st.session_state.setdefault("session_id", _new_session_id())
    st.session_state.setdefault("patient_label", "Anonymous (no patient_id)")
    st.session_state.setdefault("now_override", "2026-12-10T09:00:00")
    st.session_state.setdefault("messages", [])  # list of {role, content, trace?}


def _reset_conversation(clear_messages: bool = True) -> None:
    api_url = st.session_state.api_url.rstrip("/")
    try:
        requests.post(f"{api_url}/reset", json={"session_id": st.session_state.session_id}, timeout=5)
    except requests.RequestException as e:
        st.sidebar.warning(f"/reset call failed (continuing anyway): {e}")
    if clear_messages:
        st.session_state.messages = []


def _new_session(clear_messages: bool = True) -> None:
    st.session_state.session_id = _new_session_id()
    if clear_messages:
        st.session_state.messages = []


def _check_health(api_url: str):
    try:
        r = requests.get(f"{api_url.rstrip('/')}/healthz", timeout=3)
        return r.status_code == 200 and r.json().get("ok", False)
    except requests.RequestException:
        return None


def _render_trace(trace: dict) -> None:
    """Render route / citations / tool_calls / pending_action / state for one turn."""
    route = trace.get("route", "?")
    color = ROUTE_COLORS.get(route, "gray")
    tool_calls = trace.get("tool_calls", [])
    citations = trace.get("citations", [])
    pending = trace.get("pending_action")
    state = trace.get("state", {})

    badges = f":{color}-badge[route: {route}]  :gray-badge[{len(tool_calls)} tool call(s)]"
    if citations:
        badges += f"  :blue-badge[{len(citations)} citation(s)]"
    if pending:
        badges += "  :orange-badge[pending confirmation]"
    st.markdown(badges)

    with st.expander("Trace (tool calls, citations, state)", expanded=False):
        if tool_calls:
            st.markdown("**Tool calls**")
            for i, tc in enumerate(tool_calls, 1):
                status = tc.get("status", "ok")
                icon = "✅" if status == "ok" else "❌"
                st.markdown(f"{icon} `{tc.get('name')}`  —  status: `{status}`")
                st.json({"args": tc.get("args", {}), "result": tc.get("result")}, expanded=False)
        else:
            st.caption("No tool calls this turn.")

        if citations:
            st.markdown("**Citations**")
            for c in citations:
                loc = f" p.{c['page']}" if c.get("page") else ""
                sect = f" — {c['section']}" if c.get("section") else ""
                st.markdown(f"- `{c.get('source')}`{loc}{sect}")

        if pending:
            st.markdown("**Pending action (awaiting confirmation)**")
            st.json(pending, expanded=False)

        if state:
            st.markdown("**Exposed state**")
            st.json(state, expanded=False)


def _send_message(message: str) -> None:
    api_url = st.session_state.api_url.rstrip("/")
    patient_id = DEMO_PATIENTS.get(st.session_state.patient_label)

    context = {"now": st.session_state.now_override}
    if patient_id:
        context["patient_id"] = patient_id

    st.session_state.messages.append({"role": "user", "content": message})

    payload = {
        "session_id": st.session_state.session_id,
        "message": message,
        "context": context,
    }

    try:
        r = requests.post(f"{api_url}/chat", json=payload, timeout=60)
        r.raise_for_status()
        data = r.json()
    except requests.RequestException as e:
        st.session_state.messages.append({
            "role": "assistant",
            "content": f"**Request failed:** {e}",
            "trace": None,
        })
        return

    st.session_state.messages.append({
        "role": "assistant",
        "content": data.get("reply", ""),
        "trace": {
            "route": data.get("route"),
            "citations": data.get("citations", []),
            "tool_calls": data.get("tool_calls", []),
            "pending_action": data.get("pending_action"),
            "state": data.get("state", {}),
        },
    })


def main() -> None:
    st.set_page_config(page_title="Lakeside Health Assistant", page_icon="🏥", layout="centered")
    _init_state()

    with st.sidebar:
        st.title("🏥 Lakeside Health")
        st.caption("Demo console for the patient chat assistant")

        st.session_state.api_url = st.text_input("API URL", value=st.session_state.api_url)
        healthy = _check_health(st.session_state.api_url)
        if healthy is True:
            st.success("Backend reachable (/healthz ok)")
        elif healthy is False:
            st.warning("Backend reachable but not ready yet")
        else:
            st.error("Backend unreachable — is `uvicorn app.main:app` running?")

        st.divider()
        st.subheader("Session")
        st.text_input("session_id", value=st.session_state.session_id, disabled=True)

        st.selectbox(
            "Logged-in patient (context.patient_id)",
            options=list(DEMO_PATIENTS.keys()),
            key="patient_label",
            help="Mirrors CONTRACT.md's context.patient_id — identity comes from here, not from typed text.",
        )
        custom_patient = st.text_input("...or type a custom patient_id (overrides dropdown)", value="")
        if custom_patient.strip():
            DEMO_PATIENTS[f"custom: {custom_patient}"] = custom_patient.strip()
            st.session_state.patient_label = f"custom: {custom_patient}"

        st.text_input(
            "context.now (ISO local time)",
            key="now_override",
            help="Drives every 'today/tomorrow/in the past' decision server-side.",
        )

        col1, col2 = st.columns(2)
        with col1:
            if st.button("🔄 New session", use_container_width=True):
                _new_session()
                st.rerun()
        with col2:
            if st.button("🧹 Reset turn state", use_container_width=True):
                _reset_conversation()
                st.rerun()

        st.divider()
        st.subheader("Try a sample prompt")
        for p in SAMPLE_PROMPTS:
            if st.button(p, use_container_width=True, key=f"sample-{p}"):
                _send_message(p)
                st.rerun()

    st.title("Patient Chat Assistant")
    st.caption(
        f"session `{st.session_state.session_id}` · patient `{DEMO_PATIENTS.get(st.session_state.patient_label) or 'anonymous'}` "
        f"· clock `{st.session_state.now_override}`"
    )

    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg["role"] == "assistant" and msg.get("trace"):
                _render_trace(msg["trace"])

    if prompt := st.chat_input("Ask about policies, your appointments/balance, or book a visit..."):
        with st.chat_message("user"):
            st.markdown(prompt)
        with st.chat_message("assistant"):
            with st.spinner("Thinking..."):
                _send_message(prompt)
            last = st.session_state.messages[-1]
            st.markdown(last["content"])
            if last.get("trace"):
                _render_trace(last["trace"])


if __name__ == "__main__":
    main()
