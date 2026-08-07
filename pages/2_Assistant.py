import streamlit as st

from lib import assistant, context

st.set_page_config(page_title="Analyst Assistant", layout="wide")
st.title("Page 2 — Analyst Assistant")

st.caption("The assistant sees the schema catalog and generates T-SQL for you. It never touches the DB. Copy the SQL and run it yourself.")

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

for msg in st.session_state["chat"]:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])

q = st.chat_input("Ask an analyst question...")
if q:
    st.session_state["chat"].append({"role": "user", "content": q})
    with st.chat_message("user"):
        st.markdown(q)

    with st.chat_message("assistant"):
        with st.spinner("Thinking..."):
            try:
                answer = assistant.ask(q, st.session_state["catalog"], st.session_state["chat"][:-1])
            except Exception as e:
                answer = f"**Error:** {e}"
            st.markdown(answer)
    st.session_state["chat"].append({"role": "assistant", "content": answer})
