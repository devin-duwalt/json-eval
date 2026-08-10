import streamlit as st

from lib import assistant, context

st.set_page_config(page_title="Analyst Assistant", layout="wide")
st.title("Page 2 — Analyst Assistant")

st.caption("Ask a question. The assistant drafts DuckDB SQL, runs it read-only against the DB, and writes a plain-English answer. The generated SQL and raw rows are shown in expanders.")

if "catalog" not in st.session_state:
    st.session_state["catalog"] = context.load_all_contexts()

with st.expander("Loaded schema catalog", expanded=False):
    st.code(st.session_state["catalog"] or "(empty — ingest some JSON files first)")

if st.button("Reload catalog"):
    st.session_state["catalog"] = context.load_all_contexts()
    st.rerun()

st.divider()

if "chat" not in st.session_state:
    st.session_state["chat"] = []


def _render_result(result: dict) -> None:
    st.markdown(result.get("answer", "(no answer)"))
    if result.get("sql"):
        with st.expander("Generated SQL", expanded=False):
            st.code(result["sql"], language="sql")
    if result.get("rows") is not None:
        with st.expander(f"Raw rows ({len(result['rows'])})", expanded=False):
            if result["rows"]:
                st.dataframe(result["rows"], use_container_width=True)
            else:
                st.info("(no rows)")
    if result.get("safety_error"):
        st.error(f"Safety block: {result['safety_error']}")
    if result.get("exec_error"):
        st.error(f"Execution error: {result['exec_error']}")


for msg in st.session_state["chat"]:
    with st.chat_message(msg["role"]):
        if msg["role"] == "assistant" and isinstance(msg.get("result"), dict):
            _render_result(msg["result"])
        else:
            st.markdown(msg["content"])

q = st.chat_input("Ask an analyst question...")
if q:
    st.session_state["chat"].append({"role": "user", "content": q})
    with st.chat_message("user"):
        st.markdown(q)

    with st.chat_message("assistant"):
        with st.spinner("Drafting SQL, running query, summarizing..."):
            try:
                # Pass only prior text messages as history — result dicts aren't for the LLM.
                history = [
                    {"role": m["role"], "content": m["content"]}
                    for m in st.session_state["chat"][:-1]
                    if "content" in m and m.get("content")
                ]
                result = assistant.ask_and_run(q, st.session_state["catalog"], history)
            except Exception as e:
                result = {"answer": f"**Error:** {e}"}
            _render_result(result)
    st.session_state["chat"].append({
        "role": "assistant",
        "content": result.get("answer", ""),
        "result": result,
    })
