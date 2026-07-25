# MCP client setup

Servers speak the MCP protocol over stdio (default) or streamable HTTP. Four processes, one capability each — mount only what a given client is entitled to.

## Prerequisites

```bash
pip install -e .
copilot ingest
copilot status
```

Resolve the absolute path to this repository; clients do not inherit your shell's cwd reliably. Set it as `COPILOT_HOME`.

## Cursor

Merge [`config/mcp.cursor.json`](../config/mcp.cursor.json) into `.cursor/mcp.json` (project) or into your user MCP config. Replace `COPILOT_HOME` with the absolute path.

Restart Cursor. The tools appear under the MCP panel; resources under the resources list; prompts as slash-commands depending on client version.

## Claude Desktop

Merge [`config/mcp.claude-desktop.json`](../config/mcp.claude-desktop.json) into the Claude Desktop config file:

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

Restart Claude Desktop.

## Smoke test without a client

```bash
# Lists tools/resources/prompts and exits. Useful in CI.
python -c "from copilot.mcp_servers.knowledge import build; s=build(); print('ok', s.name)"

# Manual tool call through the CLI agent path (same policy engine the MCP server uses):
copilot triage "payments-api CrashLoopBackOff OOMKilled"
```

## Enabling mutations (staging only)

```bash
export COPILOT_MODE=guarded
export COPILOT_APPROVAL_TOKEN='a-long-random-value'
# Still simulated until you also set COPILOT_SIMULATE=0 and provide kubeconfig / GITHUB_TOKEN.
```

A mutating tool call must then include:

- `approval_token` matching the env var,
- `reason` containing an `INC-` / `CHG-` id and at least 12 characters,
- `confirm=true` to leave dry-run.

Without those, the tool returns `ok: false` with the denying rule id — visible to the model so it can ask the operator rather than retry blindly.

## Streamable HTTP (optional)

```bash
copilot serve knowledge --transport streamable-http
# listens on 127.0.0.1:8000/mcp by default (FastMCP)
```

Bind to localhost only. These servers authorise by local policy, not by network identity; putting them on a LAN without an authenticating proxy is a misconfiguration.
