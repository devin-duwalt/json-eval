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

**1. Ingestion** — upload JSON files. Each file's array-of-object nodes are stored
verbatim as documents in MongoDB (`rows` collection), tagged with `_file` and `_path`.
An Atlas Search wildcard index makes every string field searchable, and a long
semantic blurb is generated per file to help the assistant scope queries.

**2. Assistant** — ask analyst questions in natural language. The assistant rewrites
your question into Atlas Search terms, runs the search, and answers from the matched
records.
"""
)

with st.expander("Connection sanity check"):
    if st.button("Ping Mongo"):
        try:
            from lib import mongo
            st.success(mongo.ping())
        except Exception as e:
            st.error(f"Mongo error: {e}")
