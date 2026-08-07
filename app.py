import streamlit as st

st.set_page_config(page_title="JSON Evaluator", layout="wide")

st.title("JSON Evaluator")
st.write(
    """
Two pages in the sidebar:

**1. Ingestion** — upload JSON files. Each file is parsed and its tabular arrays are loaded into MSSQL as real tables.

**2. Assistant** — ask analyst questions in natural language. The assistant reads the schema catalog and generates T-SQL for you to run yourself.
"""
)

with st.expander("Connection sanity check"):
    if st.button("Ping DB"):
        try:
            from lib import db
            st.success(db.ping()[:200])
        except Exception as e:
            st.error(f"DB error: {e}")
