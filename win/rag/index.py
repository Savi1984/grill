#!/usr/bin/env python3
"""Local RAG indexer for the Local-RAG-Win vault.

Chunks every markdown note by heading, embeds each chunk with Ollama's
embedding model, and stores vectors in a local persistent Chroma collection.
Incremental: a note is re-embedded only when its content hash changes.

Usage:
    python index.py                 # incremental (re)index of the whole vault
    python index.py --rebuild       # wipe the collection and index from scratch
    python index.py --query "..."   # ad-hoc semantic search from the terminal
    python index.py --file PATH     # (re)index a single note (used by watcher)
    python index.py --stats         # show collection stats
"""
import argparse, hashlib, sys, time
import multiprocessing as mp
import config as C
# NOTE: chromadb is imported lazily inside _client() so that `spawn` worker
# processes (which re-import this module) load ONLY fastembed, not chromadb.
# Importing chromadb in every worker previously ballooned RAM into swap.


def _client():
    import chromadb
    from chromadb.config import Settings
    return chromadb.PersistentClient(
        path=str(C.CHROMA_DIR), settings=Settings(anonymized_telemetry=False)
    )

def get_collection(client=None):
    client = client or _client()
    return client.get_or_create_collection(
        name=C.COLLECTION, metadata={"hnsw:space": "cosine"}
    )

_embedder = None

def _get_embedder():
    """Lazily load the local fastembed (ONNX, CPU) model. Downloaded once to
    ~/.cache/fastembed on first use; no server process, no API keys."""
    global _embedder
    if _embedder is None:
        from fastembed import TextEmbedding
        _embedder = TextEmbedding(model_name=C.EMBED_MODEL)
    return _embedder

def embed(texts):
    """Embed a list of strings locally; returns a list of float vectors."""
    texts = list(texts)
    if not texts:
        return []
    return [v.tolist() for v in _get_embedder().embed(texts)]

def _file_hash(text):
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()


# --- parallel embedding workers -------------------------------------------
# Transformer inference barely parallelizes within one batch, so throughput
# comes from running several single-thread embedder processes at once.
_W_EMB = None

def _worker_init(model_name):
    global _W_EMB
    from fastembed import TextEmbedding as _TE
    _W_EMB = _TE(model_name=model_name, threads=1)
    list(_W_EMB.embed(["warmup"]))

def _worker_embed(texts):
    # Small batch keeps per-worker activation memory low (long chunks otherwise
    # balloon RAM into swap); throughput stays high across multiple workers.
    return [v.tolist() for v in _W_EMB.embed(list(texts), batch_size=16)]


def _worker_file(item):
    """Embed one whole file in a worker. Returns everything needed for a durable
    Chroma write in the main process: (rel, ids, docs, metas, embeddings)."""
    from pathlib import Path
    rel, path_str, fhash = item
    text = Path(path_str).read_text(encoding="utf-8", errors="replace")
    chunks = C.chunk_by_heading(text)
    ids, docs, metas = [], [], []
    for i, (head, body) in enumerate(chunks):
        ids.append(C.chunk_id(rel, i))
        docs.append(f"{head}\n\n{body}" if head else body)
        metas.append({"path": rel, "heading": head, "chunk": i,
                      "fhash": fhash, "name": Path(path_str).name})
    embs = [v.tolist() for v in _W_EMB.embed(docs, batch_size=16)] if docs else []
    return rel, ids, docs, metas, embs


def index_file(coll, path, force=False):
    """(Re)index one note. Returns number of chunks written, or -1 if skipped."""
    rel = str(path.relative_to(C.VAULT)).replace("\\", "/")
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        print(f"  !! read fail {rel}: {e}"); return -1
    fhash = _file_hash(text)

    existing = coll.get(where={"path": rel}, include=["metadatas"])
    if existing["ids"]:
        if not force and existing["metadatas"] and existing["metadatas"][0].get("fhash") == fhash:
            return -1  # unchanged
        coll.delete(where={"path": rel})  # stale -> remove before re-add

    chunks = C.chunk_by_heading(text)
    if not chunks:
        return 0
    ids, docs, metas = [], [], []
    for i, (head, body) in enumerate(chunks):
        ids.append(C.chunk_id(rel, i))
        docs.append(f"{head}\n\n{body}" if head else body)
        metas.append({"path": rel, "heading": head, "chunk": i,
                      "fhash": fhash, "name": path.name})
    coll.add(ids=ids, documents=docs, embeddings=embed(docs), metadatas=metas)
    return len(chunks)


def remove_file(coll, path):
    rel = str(path.relative_to(C.VAULT)).replace("\\", "/")
    coll.delete(where={"path": rel})


def reindex_all(rebuild=False, workers=None):
    """Index the vault with file-level parallelism and DURABLE per-file writes.

    Each worker embeds one whole file; the main process writes that file's
    chunks to Chroma the moment they come back. So progress is visible, the work
    is durable (a kill loses at most the files in flight), and a re-run resumes
    by skipping files whose content hash is unchanged. Search works on whatever
    is already indexed while the rest fills in.
    """
    client = _client()
    if rebuild:
        try:
            client.delete_collection(C.COLLECTION); print("collection wiped", flush=True)
        except Exception:
            pass
    coll = get_collection(client)
    t0 = time.time()
    files = sorted(C.iter_markdown())

    # On an incremental run, prefetch every indexed chunk's path->fhash in ONE
    # query (far faster than a per-file get over hundreds of files), so a
    # no-change run finishes in a few seconds — important for the session-end hook.
    known = {}
    if not rebuild:
        allmeta = coll.get(include=["metadatas"])
        for m in allmeta.get("metadatas") or []:
            known.setdefault(m.get("path"), m.get("fhash"))

    # Decide which files need (re)indexing (skip unchanged on incremental runs).
    work, skipped, stale = [], 0, []
    for p in files:
        rel = str(p.relative_to(C.VAULT)).replace("\\", "/")
        try:
            fhash = _file_hash(p.read_text(encoding="utf-8", errors="replace"))
        except Exception as e:
            print(f"  !! read fail {rel}: {e}"); continue
        if not rebuild:
            if known.get(rel) == fhash:
                skipped += 1; continue
            if rel in known:
                stale.append(rel)  # changed -> remove old chunks (batched below)
        work.append((rel, str(p), fhash))
    for rel in stale:
        coll.delete(where={"path": rel})

    if not work:
        print(f"nothing to index (skipped={skipped}, total_chunks={coll.count()})"); return

    workers = workers or min(4, mp.cpu_count() or 4)
    print(f"indexing {len(work)} files via {workers} workers "
          f"(skipping {skipped} unchanged)...", flush=True)
    # 'spawn' (not fork): onnxruntime thread pools don't survive fork -> deadlock.
    ctx = mp.get_context("spawn")
    nfiles = written = 0
    with ctx.Pool(workers, initializer=_worker_init, initargs=(C.EMBED_MODEL,)) as pool:
        for rel, ids, docs, metas, embs in pool.imap_unordered(_worker_file, work):
            if docs:
                coll.add(ids=ids, documents=docs, embeddings=embs, metadatas=metas)
                written += len(docs)
            nfiles += 1
            if nfiles % 10 == 0 or nfiles == len(work):
                print(f"  [{nfiles}/{len(work)} files] chunks={written} "
                      f"({100*nfiles//len(work)}%)  {time.time()-t0:.0f}s", flush=True)
    print(f"done in {time.time()-t0:.1f}s | files_indexed={nfiles} "
          f"skipped(unchanged)={skipped} chunks_written={written} "
          f"total_chunks={coll.count()}", flush=True)


def query(text, k=5):
    coll = get_collection()
    res = coll.query(query_embeddings=embed([text]), n_results=k,
                     include=["documents", "metadatas", "distances"])
    for doc, meta, dist in zip(res["documents"][0], res["metadatas"][0], res["distances"][0]):
        print(f"\n### {meta['path']}  ({meta['heading'] or 'intro'})  score={1-dist:.3f}")
        print(doc[:600] + ("…" if len(doc) > 600 else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--query")
    ap.add_argument("--file")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--workers", type=int, default=None,
                    help="parallel embedding processes (default: min(8, CPUs))")
    ap.add_argument("-k", type=int, default=5)
    a = ap.parse_args()
    if a.stats:
        print(f"collection '{C.COLLECTION}' chunks = {get_collection().count()}"); return
    if a.query:
        query(a.query, a.k); return
    if a.file:
        from pathlib import Path
        coll = get_collection()
        n = index_file(coll, Path(a.file).resolve(), force=True)
        print(f"indexed {a.file}: {n} chunks"); return
    reindex_all(rebuild=a.rebuild, workers=a.workers)


if __name__ == "__main__":
    main()
