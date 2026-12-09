"""Vault search helper, run by rag_search.py inside WSL with the vault's own Python (its .venv has chromadb).

argv[1] = the vault's scripts folder: either the shared pipeline (index.py: embed(list), get_collection(); notes'
metadata "path" / "heading") or a .rag vault (common.py: embed(text), get_collection(); "source" / "heading_path").
Extra vaults find their settings through RAG_VAULT_CONFIG (set by the caller), as their MCP server does.
Reads one JSON request per line on stdin: {"q": "...", "k": 20}; writes one JSON line back. Kept running between
searches so the embedding model loads only once; exits when stdin closes. Read-only: it only queries the index.
"""
import json
import os
import sys

scripts = sys.argv[1]
sys.path.insert(0, scripts)
os.chdir(scripts)
out = sys.stdout
sys.stdout = sys.stderr  # library chatter must not mix with the JSON replies

try:
    if os.path.isfile(os.path.join(scripts, "common.py")):
        from common import embed as _embed1, get_collection  # noqa: E402

        def vector(q):
            return [_embed1(q)]
    else:
        from index import embed as _embedn, get_collection  # noqa: E402

        def vector(q):
            return _embedn([q])
    collection = get_collection()
    ready = {"ok": True, "count": collection.count()}
except Exception as e:  # report and exit: gRill shows the message
    out.write(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}) + "\n")
    out.flush()
    sys.exit(1)

out.write(json.dumps(ready) + "\n")
out.flush()

for line in sys.stdin:
    try:
        req = json.loads(line)
        q = str(req.get("q") or "").strip()[:2000]
        k = max(1, min(50, int(req.get("k") or 20)))
        res = collection.query(query_embeddings=vector(q), n_results=k,
                               include=["documents", "metadatas", "distances"])
        hits = []
        for doc, meta, dist in zip(res.get("documents", [[]])[0], res.get("metadatas", [[]])[0],
                                   res.get("distances", [[]])[0]):
            meta = meta or {}
            hits.append({"source": meta.get("source") or meta.get("path") or "",
                         "heading": meta.get("heading_path") or meta.get("heading") or "",
                         "score": round(1 - float(dist), 4), "text": doc or ""})
        reply = {"ok": True, "hits": hits}
    except Exception as e:
        reply = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    out.write(json.dumps(reply) + "\n")
    out.flush()
