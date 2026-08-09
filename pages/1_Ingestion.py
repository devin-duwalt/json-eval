import streamlit as st

from lib import context, ingest

st.set_page_config(page_title="Ingestion", layout="wide")
st.title("Page 1 — Ingestion")

st.write("Upload one or more JSON files. Each file's tabular arrays become MSSQL tables. Re-uploading a file **drops and recreates** its tables.")

files = st.file_uploader("JSON files", type=["json"], accept_multiple_files=True)

st.caption(f"Semantic context is persisted to: `{context.context_dir()}` (one JSON file per table).")

if files and st.button("Ingest"):
    context.ensure_meta_table()
    all_results = []
    for f in files:
        with st.status(f"Ingesting {f.name}...", expanded=True) as status:
            try:
                results = ingest.ingest_file(f.name, f.getvalue())
                for tname, n in results:
                    st.write(f"- `dbo.[{tname}]`: {n} rows")
                    path = context.upsert_context(tname)
                    st.write(f"  ↳ context → `{path.name}`")
                all_results.extend(results)
                status.update(label=f"{f.name}: {len(results)} table(s) loaded", state="complete")
            except Exception as e:
                status.update(label=f"{f.name}: FAILED", state="error")
                st.exception(e)
    if all_results:
        st.success(f"Done. {len(all_results)} table(s) total; semantic context files written.")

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
