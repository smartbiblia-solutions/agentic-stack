# Sudoc SRU MCP Server

An [MCP](https://modelcontextprotocol.io) server that gives AI agents access to
the **[Sudoc](https://www.sudoc.abes.fr)** — the union catalogue of French higher
education and research libraries, maintained by [ABES](https://www.abes.fr).
It uses the public [SRU service](https://www.sudoc.abes.fr/cbs/sru/).
**No API key required.**

The catalogue covers books, theses, serials, manuscripts, maps, and electronic
resources, with holdings from all French universities.

## Tools

| Tool | Purpose |
|---|---|
| `search_sudoc` | Index-based search (title, abstract, RAMEAU subject, author, thesis note, identifiers…) with filters on document type, language, country and publication years. Sort by relevance, date, title or author; optional grouping of the editions of one work. Pages of up to 50 compact records; `next_start` gives the next page. |
| `lookup_by_ppn` | Full record(s) by PPN (Pica Production Number — the Sudoc record identifier), up to 50 PPNs per call: whole abstract, notes, physical description. |
| `lookup_by_isbn` | Records for an ISBN, searched under both its ISBN-10 and ISBN-13 forms (hyphens optional). |
| `count_records` | Count results for a query, with the same filters as `search_sudoc` — to size a corpus or calibrate a query before reading it. |
| `get_holdings` | Libraries holding a document (short name and RCR), by PPN, through the Abes `multiwhere` service. |
| `scan_index` | Browse an index alphabetically from a given term, with record counts — to find the exact form a phrase index (`per`, `org`, `vma`…) requires. |

Each record is compact — empty fields are omitted — and carries: `ppn`, `url`,
`doc_type` (thèse, livre, livre électronique, périodique, article…), `title`,
`other_titles` (parallel or translated titles), `authors`, `contributors` (with
their role, e.g. *directeur de thèse*) and `organizations` (e.g. *établissement de
soutenance*), each with its IdRef PPN (`idref`); `year`, `publisher`, `place`,
`language`, `isbn`, `issn`, `doi`; for a thesis `nnt`, `theses_fr_url` and `thesis`
(type, discipline, institution, year); `abstract` (cut at 600 characters in a
search, whole in `lookup_by_ppn`), `subjects` (RAMEAU headings), `keywords`,
`classification` (Dewey…), `urls`.

A malformed query is reported in `error` with the SRU diagnostic, not passed off
as an empty result; a query that finds nothing comes back with `error: null` and a
`hint` listing concrete ways to widen it.

The server is a single self-contained file, `mcp_server.py`, with inline
[PEP 723](https://peps.python.org/pep-0723/) dependencies (`fastmcp`, `httpx`)
that [`uv`](https://docs.astral.sh/uv/) installs automatically on first run.

> **SRU encoding note.** The Sudoc SRU protocol requires `=` inside a query
> to be encoded as `%3D`. This server handles that automatically — write queries
> in natural syntax (`mti=jardins`); the whole query is percent-encoded before it
> is sent. A query without any index key is searched in all words (`tou=`).
>
> **Coverage note.** The Sudoc holds books, theses, serials and electronic
> resources, but very few articles: pair it with an article database in a
> literature review.

---

## Example prompts

Once the server is connected, these are the kinds of request it answers:

- *"Find Sudoc records whose title is about jardins médiévaux, in French, published after 2010."* → `search_sudoc`
- *"What does the Sudoc hold under the RAMEAU subject 'Bibliothèques numériques'?"* → `search_sudoc` on the subject index
- *"Show me the full record for PPN 052401367."* → `lookup_by_ppn`
- *"Is there a Sudoc record for ISBN 978-2-07-036822-8?"* → `lookup_by_isbn`
- *"How many theses match this query? Don't fetch them, I only need the size of the corpus."* → `count_records`
- *"I'm not sure how this author's name is normalised — browse the author index around 'Peroni'."* → `scan_index`, then `search_sudoc` with the exact heading
- *"List the theses defended on this subject since 2015, with their advisors."* → `search_sudoc` with `doc_type="these"` and `year_from=2015`
- *"Check these 12 PPNs from my bibliography."* → `lookup_by_ppn` with a list
- *"The most recent books on open science, one line per work rather than per edition."* → `search_sudoc` with `sort="date_desc"` and `group_editions=true`
- *"Which university libraries hold this book?"* → `get_holdings`

---

## Prerequisites

**`uv`** only — no API key, no registration:

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

---

## Option 1 — Local install

### 1. Clone and run

```bash
git clone --filter=blob:none --sparse https://github.com/smartbiblia-solutions/agentic-stack.git mcp
cd mcp
git sparse-checkout set mcp/sudoc-sru
```

Start the server with the transport of your choice:

```bash
# stdio — the client launches and manages the process
uv run mcp/sudoc-sru/mcp_server.py --transport stdio

# sse — persistent server, SSE endpoint
uv run mcp/sudoc-sru/mcp_server.py \
  --host 0.0.0.0 --port 8012 --transport sse
# → endpoint: http://localhost:8012/sse

# http — persistent server, HTTP endpoint (recommended for HTTP mode)
uv run mcp/sudoc-sru/mcp_server.py \
  --host 0.0.0.0 --port 8012 --transport http
# → endpoint: http://localhost:8012/mcp

# Add --stateless to serve HTTP without sessions: a new transport per
# request, so nothing is pinned to a replica. Needed behind a load
# balancer or with several uvicorn workers; rejected with --transport sse.
```

### 1.1 Claude Code

```bash
# stdio (no persistent server needed — Claude Code manages the process)
claude mcp add sudoc -- \
  uv run /ABS/PATH/mcp/sudoc-sru/mcp_server.py --transport stdio

# sse (start the server first with --transport sse)
claude mcp add --transport sse sudoc http://localhost:8012/sse

# streamable-http (start the server first with --transport http)
claude mcp add --transport http sudoc http://localhost:8012/mcp
```

Check status: `claude mcp list` or `/mcp` inside a session.

### 1.2 Claude Desktop

Edit `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS)
or `%AppData%\Claude\claude_desktop_config.json` (Windows).

**stdio** (Claude Desktop launches the process — no server to start):

```jsonc
{
  "mcpServers": {
    "sudoc": {
      "command": "uv",
      "args": [
        "run",
        "/ABS/PATH/mcp/sudoc-sru/mcp_server.py",
        "--transport", "stdio"
      ]
    }
  }
}
```

**http** (start the server first, then point Claude Desktop at it):

```jsonc
{
  "mcpServers": {
    "sudoc": {
      "url": "http://localhost:8012/mcp"
    }
  }
}
```

On Windows, use escaped backslashes in the path:
`"C:\\ABS\\PATH\\mcp\\sudoc-sru\\mcp_server.py"`.
Restart Claude Desktop after saving; tools appear under the plug icon.

### 1.3 Cursor / VS Code / other `mcp.json` clients

**stdio** (Cursor: `~/.cursor/mcp.json` — VS Code: `.vscode/mcp.json`):

```jsonc
{
  "mcpServers": {
    "sudoc": {
      "command": "uv",
      "args": [
        "run", "/ABS/PATH/mcp/sudoc-sru/mcp_server.py",
        "--transport", "stdio"
      ]
    }
  }
}
```

**http** (start the server first):

```jsonc
{
  "mcpServers": {
    "sudoc": {
      "url": "http://localhost:8012/mcp"
    }
  }
}
```

### 1.4 Docker

```bash
docker build -t mcp-sudoc-sru ./mcp/sudoc-sru
docker run -p 8012:8012 mcp-sudoc-sru

# Or start every MCP server at once
cp mcp/.env.example mcp/.env
docker compose -f mcp/compose.yml up --build
```

#### Public deployment (VPS, reverse proxy)

An HTTP endpoint published on the Internet is open to anyone unless you protect
it. Set a key and keep the port off the public interface:

```bash
# one random key, kept in mcp/.env (MCP_API_KEY=...) and in your MCP clients
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

With Traefik, drop `ports:` (Traefik reaches the container over its Docker
network) and add labels to the `mcp-sudoc-sru` service:

```yaml
    environment:
      MCP_API_KEY: ${MCP_API_KEY}
    networks: [traefik]            # the network your Traefik container is on
    labels:
      - traefik.enable=true
      - traefik.http.routers.mcp-sudoc.rule=Host(`sudoc.example.org`)
      - traefik.http.routers.mcp-sudoc.entrypoints=websecure
      - traefik.http.routers.mcp-sudoc.tls.certresolver=le
      - traefik.http.services.mcp-sudoc.loadbalancer.server.port=8012
```

Clients then use `https://sudoc.example.org/mcp` with the key as a header, e.g.
`claude mcp add --transport http sudoc-sru https://sudoc.example.org/mcp --header "Authorization: Bearer <key>"`,
or `"headers": {"Authorization": "Bearer <key>"}` next to `"url"` in an `mcp.json`.

---

## Option 2 — Zero-install (stdio only)

`uv` can run a script directly from a URL — no clone, no local files.
This works as a true single-step zero-install **only with `stdio`**: the client
config embeds the `uv run <url>` command and the client manages the process itself.

For `sse` or `http`, `uv run <url>` still starts a local server on
localhost — you would then need to register the endpoint separately, which is
equivalent to Option 1 HTTP mode (just without cloning first).

### 2.1 Claude Code

```bash
claude mcp add sudoc -- \
  uv run https://raw.githubusercontent.com/smartbiblia-solutions/agentic-stack/main/mcp/sudoc-sru/mcp_server.py \
  --transport stdio
```

Check status: `claude mcp list` or `/mcp` inside a session.

### 2.2 Claude Desktop

```jsonc
{
  "mcpServers": {
    "sudoc": {
      "command": "uv",
      "args": [
        "run",
        "https://raw.githubusercontent.com/smartbiblia-solutions/agentic-stack/main/mcp/sudoc-sru/mcp_server.py",
        "--transport", "stdio"
      ]
    }
  }
}
```

Restart Claude Desktop after saving; tools appear under the plug icon.

### 2.3 Cursor / VS Code / other `mcp.json` clients

(Cursor: `~/.cursor/mcp.json` — VS Code: `.vscode/mcp.json`)

```jsonc
{
  "mcpServers": {
    "sudoc": {
      "command": "uv",
      "args": [
        "run",
        "https://raw.githubusercontent.com/smartbiblia-solutions/agentic-stack/main/mcp/sudoc-sru/mcp_server.py",
        "--transport", "stdio"
      ]
    }
  }
}
```

---

## Configuration

| Flag | Default | Notes |
|---|---|---|
| `--host` | `0.0.0.0` | Bind host (HTTP/SSE modes). |
| `--port` | `8012` | Bind port (HTTP/SSE modes). |
| `--transport` | `http` | `stdio` \| `http` \| `sse`. `streamable-http` is accepted as an alias of `http`. Also reads `MCP_TRANSPORT`. |
| `--stateless` | off | Stateless HTTP: a new transport per request, so no session is pinned to a replica — required behind a load balancer or with several uvicorn workers. Rejected with `sse`. Also reads `MCP_STATELESS`. |
| `--http-timeout` | `30.0` | Request timeout in seconds. The Sudoc SRU can be slow on complex queries. |
| `--max-retries` | `3` | Retry attempts on transient errors (429, 5xx, timeout). |
| `--backoff-base` | `1.0` | Exponential backoff base in seconds. |
| `--backoff-factor` | `2.0` | Backoff multiplier. |
| `--jitter-max` | `0.25` | Max random jitter per retry in seconds. |
| `--trace` | off | Include an HTTP trace log in every tool response. |
| `MCP_API_KEY` (env) | — | When set, every HTTP request must carry `Authorization: Bearer <key>` (or `X-API-Key: <key>`); others get a 401. No effect on stdio. |

See full reference: `uv run mcp_server.py --help`.

---

## Verify

```bash
# HTTP/SSE mode: check the endpoint is live (a 307/406 is normal without a handshake)
curl -i http://localhost:8012/mcp    # http
curl -i http://localhost:8012/sse    # sse

# stdio mode: check via the client's MCP panel
# In Claude Code: /mcp
```

---

## Troubleshooting

- **Zero results despite a valid query** — read the `hint` field. Common
  causes: accents (`mti=memoires` matches both `mémoires` and `memoires`, the
  accented form only itself), a phrase index (`per`, `org`, `vma`, `tco`) given
  an approximate form (truncate it or check it with `scan_index`), too many
  ANDed words.
- **`error` names an SRU diagnostic** — the Sudoc rejected the query syntax
  (unbalanced parenthesis or quote, unknown index). Unknown index keys are
  caught before the request, with the list of valid keys.
- **Slow responses** — the Sudoc SRU can be sluggish during peak hours.
  Increase `--http-timeout` if you hit timeouts regularly. Each tool call makes
  a single SRU request; page through long result lists with `start`.
- **`scan_index` returns no terms** — the index key is checked against the
  list of Sudoc indexes; an unknown key is reported in `error`.
- **Every call fails with a connection error or timeout from a hosted
  deployment** (Hugging Face Space, Modal, a cloud container) while the same SRU
  URL opens in a browser — the Abes servers do not answer that host's network.
  Run the server from a network that reaches them (a workstation, an
  institutional server), or route it through a relay: `httpx` honours
  `HTTPS_PROXY` / `HTTP_PROXY`, so setting that variable (a Space secret, a
  Modal secret) is enough. The server sends its own `User-Agent`
  (`sudoc-sru-mcp/1.0`), not the default one of the HTTP library.
- **Windows `cmd`: "Le fichier spécifié est introuvable"** — in `cmd.exe`,
  single quotes do not quote, so `<` and `>` in `'fastmcp>=3.4,<4'` become
  redirections. Use double quotes, as in the commands of this README.
- **First run is slow** — `uv` is resolving and caching dependencies; subsequent
  runs start in under a second.

---

## Browser demo / Hugging Face Space

[`demo/`](demo/) holds a Gradio app, deployable as a Hugging Face Space, that
serves the same six tools: it imports `demo/sudoc_core.py`, generated from
`mcp_server.py`, and only adds the browser UI and tighter caps (10 results, 10
PPNs). The Modal copy is generated the same way.

## Development

```bash
# after any change to mcp_server.py: regenerate demo/sudoc_core.py and the Modal copy
python3 mcp/sudoc-sru/scripts/sync_copies.py

# offline tests — SRU responses replayed from tests/fixtures/
uv run --with "fastmcp>=3.4,<4" --with httpx --with pytest pytest mcp/sudoc-sru/tests -q

# live checks against www.sudoc.abes.fr and www.sudoc.fr (UNIMARC zones, sort keys,
# diagnostics, encoding, holdings)
uv run --with "fastmcp>=3.4,<4" --with httpx python mcp/sudoc-sru/scripts/live_check.py
```

---

## See also

- Companion skill: [`skills/search-records-sudoc`](../../skills/search-records-sudoc/SKILL.md)
- Sudoc SRU documentation: <https://documentation.abes.fr/sudoc/manuels/administration/aidewebservices/index.html#SRU>
- Abes user guide of the Sudoc SRU service (July 2023): <https://abes.fr/wp-content/uploads/2023/05/guide-utilisation-service-sru-catalogue-sudoc.pdf>
- MCP protocol: <https://modelcontextprotocol.io>
