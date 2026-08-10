import streamlit as st

from lib import assistant, blurbs

st.set_page_config(page_title="Analyst Assistant", layout="wide")
st.title("Page 2 — Analyst Assistant")

st.caption(
    "Ask a question. The assistant rewrites it into search terms, runs Mongo Atlas Search "
    "over the raw JSON records, and writes a plain-English answer."
)

with st.expander("File blurbs (router context)", expanded=False):
    entries = blurbs.load()
    if not entries:
        st.info("No file blurbs — ingest first.")
    else:
        for e in entries:
            st.markdown(f"**{e['file']}**")
            st.write(e["blurb"])

st.divider()

if "chat" not in st.session_state:
    st.session_state["chat"] = []


def _render_result(result: dict) -> None:
    st.markdown(result.get("answer", "(no answer)"))
    if result.get("terms"):
        with st.expander("Rewritten search", expanded=False):
            st.write(f"**Terms:** `{result['terms']}`")
            if result.get("files"):
                st.write(f"**Files scope:** {', '.join(result['files'])}")
            if result.get("notes"):
                st.write(f"**Notes:** {result['notes']}")
    if result.get("docs") is not None:
        docs = result["docs"]
        with st.expander(f"Matched records ({len(docs)})", expanded=False):
            if docs:
                st.dataframe(docs, use_container_width=True)
            else:
                st.info("(no matches)")
    if result.get("exec_error"):
        st.error(f"Search error: {result['exec_error']}")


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
        with st.spinner("Rewriting, searching, summarizing..."):
            try:
                result = assistant.ask_and_run(q)
            except Exception as e:
                result = {"answer": f"**Error:** {e}"}
            _render_result(result)
    st.session_state["chat"].append({
        "role": "assistant",
        "content": result.get("answer", ""),
        "result": result,
    })
