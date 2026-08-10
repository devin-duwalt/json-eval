import logging
import os

import streamlit as st

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
    force=True,
)

st.set_page_config(page_title="JSON Evaluator", layout="wide")

st.title("JSON Evaluator")
st.write(
    """
Two pages in the sidebar:

**1. Ingestion** — upload JSON files. Each file is parsed and its tabular arrays are loaded into a local DuckDB file as real tables.

**2. Assistant** — ask analyst questions in natural language. The assistant reads the schema catalog and generates DuckDB SQL for you to run yourself.
"""
)

with st.expander("Connection sanity check"):
    if st.button("Ping DB"):
        try:
            from lib import db
            st.success(db.ping()[:200])
        except Exception as e:
            st.error(f"DB error: {e}")
