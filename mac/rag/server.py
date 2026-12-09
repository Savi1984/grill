#!/usr/bin/env python3
"""local-rag-win MCP server (FastMCP / stdio).

Exposes semantic search over the Local-RAG-Win vault to Claude Code.

Tools:
  search_vault(query, k=5, path_prefix=None) -> ranked note chunks + sources
  vault_stats()                               -> index size / vault info
"""
from mcp.server.mcpserver import MCPServer
import index as IDX
import config as C

mcp = MCPServer(C.MCP_NAME)


@mcp.tool()
def search_vault(query: str, k: int = 5, path_prefix: str = "") -> str:
    """Semantic search over the user's local 'Second Brain' vault (Obsidian/PARA
    notes plus imported Claude chat & Claude Code session exports). Returns the
    most relevant note chunks with their source file paths and headings. Use it
    to recall the user's past work, decisions, projects, and notes.

    Args:
        query: Natural-language search query.
        k: Number of chunks to return (1-20).
        path_prefix: Optional vault subfolder filter, e.g. 'Projects' or 'Imports/Chats'.
    """
    k = max(1, min(int(k), 20))
    coll = IDX.get_collection()
    emb = IDX.embed([query])
    n = k * 4 if path_prefix else k
    res = coll.query(query_embeddings=emb, n_results=n,
                     include=["documents", "metadatas", "distances"])
    rows = list(zip(res["documents"][0], res["metadatas"][0], res["distances"][0]))
    if path_prefix:
        pfx = path_prefix.strip("/").lower()
        rows = [r for r in rows if r[1]["path"].lower().startswith(pfx)][:k]
    if not rows:
        return "No matching notes found."
    out = []
    for doc, meta, dist in rows:
        head = meta.get("heading") or "intro"
        out.append(f"## {meta['path']}  —  {head}  (score {1-dist:.3f})\n{doc.strip()}")
    return "\n\n---\n\n".join(out)


@mcp.tool()
def vault_stats() -> str:
    """Return stats about the local vault index (chunk count, vault path, model)."""
    coll = IDX.get_collection()
    return (f"vault: {C.VAULT}\nindexed chunks: {coll.count()}\n"
            f"embed model: {C.EMBED_MODEL}")


if __name__ == "__main__":
    mcp.run()
