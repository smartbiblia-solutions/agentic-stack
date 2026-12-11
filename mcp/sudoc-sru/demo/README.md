---
title: Sudoc MCP Demo
emoji: 📚
colorFrom: blue
colorTo: green
sdk: gradio
sdk_version: 6.22.0
app_file: app.py
pinned: false
short_description: Search the French union catalogue through the sudoc-sru MCP tools.
---

# Sudoc MCP demo

A Gradio demo of the
[`sudoc-sru`](https://github.com/smartbiblia-solutions/agentic-stack/tree/main/mcp/sudoc-sru)
MCP server: search the French union catalogue (Sudoc) over the Abes SRU service
— filters, sort, edition grouping, paging — fetch full records by PPN or ISBN,
count a corpus, list the libraries that hold a document, and browse an index for
the exact form of a name or subject heading.

The tools **are** the canonical server's: `sudoc_core.py` is generated from
`../mcp_server.py` by `../scripts/sync_copies.py` (this folder is pushed to the
Space alone, so the app cannot import the server) and `app.py` only adds the
Gradio layer. The canonical MCP endpoint remains `mcp_server.py`; the demo's
endpoint at `/gradio_api/mcp/` is demo-grade. Set `GRADIO_MCP_SERVER=false`
wherever the real server is reachable, so clients cannot bind to the wrong one.

| Tool | What it does |
|---|---|
| `search_sudoc` | `index=term` query with document type, language, country and year filters, sort (relevance, date…), edition grouping, paging with `start` |
| `lookup_by_ppn` | Full records by PPN: whole abstract, roles and IdRef PPNs, thesis note, notes |
| `lookup_by_isbn` | The records of an ISBN, searched as ISBN-10 and ISBN-13 |
| `count_records` | How many records a query matches, with the same filters |
| `get_holdings` | The libraries (name, RCR) holding a document |
| `scan_index` | Alphabetical browse of an index, with per-term counts |

## Deliberate narrowings

- `max_results` is capped at 10, and `lookup_by_ppn` / `get_holdings` take at
  most 10 PPNs — the tool descriptions say so.
- `ppn` is a plain string (one PPN, or several separated by commas) rather than
  `str | list[str]`, which Gradio's MCP schema renders poorly.
- Gradio's MCP endpoint has no server-level `instructions`; the workflow hints
  of the canonical server live in each tool description instead.

## Change it

Tool behaviour belongs to `../mcp_server.py`. Change it there, then:

```bash
python3 mcp/sudoc-sru/scripts/sync_copies.py   # rewrites demo/sudoc_core.py and modal/
```

Never edit `sudoc_core.py` by hand. `app.py` holds only the wrappers, the
Markdown renderers and the UI.

## Run it

```bash
uv run --with "gradio[mcp]>=6,<7" --with httpx app.py
# http://localhost:7860
```

What it exposes over MCP:

```bash
curl -s localhost:7860/gradio_api/mcp/schema | python3 -m json.tool
```

## Configuration

| Variable | Effect |
|---|---|
| `GRADIO_SERVER_NAME` / `GRADIO_SERVER_PORT` | Bind address and port (default `0.0.0.0:7860`) |
| `GRADIO_MCP_SERVER` | `false` disables the demo MCP endpoint (default `true`) |

The Abes SRU service needs no credential, but it is a shared public endpoint:
every visitor's click is attributed to whoever deployed this Space.

If every search fails on the Space while the SRU URLs open in a browser, the
Abes servers are not answering Hugging Face's network: add an `HTTPS_PROXY`
secret pointing at a relay that reaches them (httpx reads it), or run the app
elsewhere.

## Deploy

```bash
git remote add space https://huggingface.co/spaces/<owner>/<space-name>
git subtree push --prefix=mcp/sudoc-sru/demo space main
```

## Add this MCP to clients that support Streamable HTTP

Add the following configuration to your MCP config

```
{
  "mcpServers": {
    "sudoc-sru": {
      "url": "http://localhost:7860/gradio_api/mcp/"
    }
  }
}
```

## Gradio live MCP demo

[https://huggingface.co/spaces/Geraldine/sudoc-sru-mcp](https://huggingface.co/spaces/Geraldine/sudoc-sru-mcp)

```
{
  "mcpServers": {
    "sudoc-sru": {
      "url": "https://geraldine-sudoc-sru-mcp.hf.space/gradio_api/mcp/"
    }
  }
}
```
