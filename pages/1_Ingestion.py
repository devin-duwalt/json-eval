import logging
import queue
import threading
import time
from datetime import datetime

import streamlit as st

from lib import blurbs, mongo

log = logging.getLogger("ingest.page")

st.set_page_config(page_title="Ingestion", layout="wide")
st.title("Page 1 — Ingestion")

st.write(
    "Upload JSON files. Each file's array-of-object nodes are inserted as raw documents "
    "into MongoDB (collection `rows`), tagged with `_file` and `_path`. Re-uploading a "
    "file **replaces** its documents. After ingest, a long semantic blurb is generated "
    "per file and saved locally under `context_store/_files.json`."
)

files = st.file_uploader("JSON files", type=["json"], accept_multiple_files=True)


def _stamp(msg: str) -> str:
    return f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"


def _start_ingest(payloads: list[tuple[str, bytes]]) -> None:
    log_q: queue.Queue[str] = queue.Queue()
    results: list[tuple[str, int]] = []

    def emit(msg: str, level: int = logging.INFO) -> None:
        log.log(level, msg)
        log_q.put(_stamp(msg))

    def worker():
        emit(f"starting: {len(payloads)} file(s)")
        for name, data in payloads:
            emit(f"── {name} ──")
            try:
                n = mongo.ingest_file(name, data, log=emit)
                results.append((name, n))
            except Exception as e:
                emit(f"ERROR in {name}: {e!r}", logging.ERROR)
        try:
            emit("ensuring Atlas Search text index...")
            emit(f"  {mongo.ensure_search_index()}")
            emit("ensuring Atlas Search vector index...")
            emit(f"  {mongo.ensure_vector_index()}")
        except Exception as e:
            emit(f"index setup FAILED: {e!r}", logging.ERROR)
        try:
            emit("generating per-file semantic blurbs...")
            blurbs.regenerate_all(log=lambda m: emit(f"  {m}"))
        except Exception as e:
            emit(f"blurb generation FAILED: {e!r}", logging.ERROR)
        log_q.put("__DONE__")

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    st.session_state.ingest_state = {
        "thread": t,
        "queue": log_q,
        "logs": [],
        "results": results,
        "done": False,
    }


state = st.session_state.get("ingest_state")
running = bool(state and not state["done"])

if st.button("Ingest", disabled=running or not files):
    payloads = [(f.name, f.getvalue()) for f in files]
    _start_ingest(payloads)
    st.rerun()

if state:
    while True:
        try:
            item = state["queue"].get_nowait()
        except queue.Empty:
            break
        if item == "__DONE__":
            state["done"] = True
        else:
            state["logs"].append(item)

    with st.container(border=True):
        header = "Ingesting..." if not state["done"] else "Done"
        st.markdown(f"**{header}**  —  {len(state['results'])} file(s) loaded")
        st.code("\n".join(state["logs"]) or "(waiting for first log line...)", language="log")

    if state["done"]:
        st.success(f"Done. {len(state['results'])} file(s) ingested.")
    else:
        time.sleep(0.4)
        st.rerun()

st.divider()
st.subheader("Mongo status")

col1, col2, col3 = st.columns(3)
with col1:
    if st.button("List files in Mongo"):
        try:
            st.session_state["file_list"] = mongo.list_files()
        except Exception as e:
            st.error(f"Mongo error: {e}")
with col2:
    if st.button("Regenerate blurbs"):
        try:
            with st.spinner("Calling LLM per file..."):
                blurbs.regenerate_all()
            st.success("Blurbs regenerated.")
        except Exception as e:
            st.error(f"Blurb error: {e}")
with col3:
    if st.button("Clear collection", type="secondary"):
        try:
            n = mongo.clear_all()
            st.warning(f"Dropped {n} document(s).")
        except Exception as e:
            st.error(f"Clear error: {e}")

if "file_list" in st.session_state:
    fl = st.session_state["file_list"]
    if fl:
        st.write(f"**{len(fl)} file(s) in collection `{mongo.COLLECTION}`:**")
        st.dataframe(fl, use_container_width=True)
    else:
        st.info("Collection is empty.")

st.divider()
st.subheader("Per-file blurbs")

entries = blurbs.load()
if not entries:
    st.info("No blurbs yet. Ingest, or click **Regenerate blurbs** above.")
else:
    for e in entries:
        with st.expander(e["file"]):
            st.write(e["blurb"])
