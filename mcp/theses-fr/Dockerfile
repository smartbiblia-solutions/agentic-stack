FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=8000 \
    MCP_TRANSPORT=http \
    MCP_STATELESS=false

# Dependencies are installed into the image, and the server is started with
# plain `python`: `uv run` would read the script's inline metadata and fetch
# them again from PyPI into a fresh environment at every container start.
# Keep the pins in step with the `# /// script` header of mcp_server.py.
RUN pip install --no-cache-dir "fastmcp>=3.4,<4" "httpx"

RUN useradd --create-home --uid 10001 mcp
WORKDIR /app
COPY mcp_server.py etablissements.json /app/
USER mcp

EXPOSE 8000

# Optional: set MCP_API_KEY to require `Authorization: Bearer <key>` on every request.
ENTRYPOINT ["python", "/app/mcp_server.py"]
