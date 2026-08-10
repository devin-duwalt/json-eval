import logging
import queue
import threading
import time
from datetime import datetime

import streamlit as st

from lib import context, ingest

log = logging.getLogger("ingest.page")

st.set_page_config(page_title="Ingestion", layout="wide")
st.title("Page 1 — Ingestion")

st.write("Upload one or more JSON files. Each file's tabular arrays become MSSQL tables. Re-uploading a file **drops and recreates** its tables.")

files = st.file_uploader("JSON files", type=["json"], accept_multiple_files=True)

st.caption(f"Semantic context is persisted to: `{context.context_dir()}` (one JSON file per table).")


def _stamp(msg: str) -> str:
    return f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"


def _start_ingest(payloads: list[tuple[str, bytes]]) -> None:
    cancel_evt = threading.Event()
    log_q: queue.Queue[str] = queue.Queue()
    results: list[tuple[str, int]] = []

    def emit(msg: str, level: int = logging.INFO) -> None:
        log.log(level, msg)
        log_q.put(_stamp(msg))

    def worker():
        context.ensure_meta_table()
        emit(f"starting: {len(payloads)} file(s)")
        for name, data in payloads:
            if cancel_evt.is_set():
                emit("ABORTED before " + name, logging.WARNING)
                break
            emit(f"── {name} ──")
            try:
                file_results = ingest.ingest_file(
                    name,
                    data,
                    log=lambda m, _n=name: emit(f"  {m}"),
                    cancel=cancel_evt.is_set,
                )
                for tname, n in file_results:
                    if cancel_evt.is_set():
                        emit(f"ABORTED before context {tname}", logging.WARNING)
                        break
                    emit(f"  context: dbo.[{tname}]")
                    path = context.upsert_context(
                        tname,
                        log=lambda m: emit(f"    {m}"),
                    )
                    emit(f"  ↳ {path.name}")
                    results.append((tname, n))
            except ingest.Aborted:
                emit(f"ABORTED during {name}", logging.WARNING)
                break
            except Exception as e:
                emit(f"ERROR in {name}: {e!r}", logging.ERROR)
        try:
            menu_path = context.write_menu()
            menu = context.load_menu() or {"tables": []}
            emit(f"menu → {menu_path.name} ({len(menu['tables'])} table(s))")
        except Exception as e:
            emit(f"menu write FAILED: {e!r}", logging.ERROR)
        log_q.put("__DONE__")

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    st.session_state.ingest_state = {
        "thread": t,
        "cancel": cancel_evt,
        "queue": log_q,
        "logs": [],
        "results": results,
        "done": False,
        "aborted": False,
    }


state = st.session_state.get("ingest_state")
running = bool(state and not state["done"])

col_a, col_b = st.columns([1, 1])
with col_a:
    ingest_clicked = st.button("Ingest", disabled=running or not files)
with col_b:
    if running:
        if st.button("Abort", type="primary"):
            state["cancel"].set()
            state["aborted"] = True
            st.rerun()

if ingest_clicked and files:
    payloads = [(f.name, f.getvalue()) for f in files]
    _start_ingest(payloads)
    st.rerun()

if state:
    # Drain queue into persistent log list.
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
        header = "Ingesting..." if not state["done"] else ("Aborted" if state["aborted"] else "Done")
        st.markdown(f"**{header}**  —  {len(state['results'])} table(s) loaded")
        st.code("\n".join(state["logs"]) or "(waiting for first log line...)", language="log")

    if state["done"]:
        if state["aborted"]:
            st.warning("Ingestion aborted. Tables already committed remain in the DB.")
        else:
            st.success(f"Done. {len(state['results'])} table(s) total; semantic context files written.")
    else:
        time.sleep(0.4)
        st.rerun()

st.divider()
st.subheader("Context store")

col1, col2 = st.columns([1, 1])
with col1:
    if st.button("Refresh catalog"):
        st.session_state["catalog_preview"] = context.load_all_contexts()
with col2:
    if st.button("Clear all context files", type="secondary"):
        removed = context.clear_all_contexts()
        st.session_state["catalog_preview"] = ""
        st.warning(f"Removed {removed} context file(s).")

files_on_disk = context.list_context_files()
if files_on_disk:
    st.write(f"**{len(files_on_disk)} file(s) in `{context.context_dir()}`:**")
    for p in files_on_disk:
        st.write(f"- `{p.name}`")
else:
    st.info("No context files yet.")

if "catalog_preview" in st.session_state:
    st.code(st.session_state["catalog_preview"] or "(empty)")
