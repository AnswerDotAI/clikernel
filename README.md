# clikernel

`clikernel` gives LLM agents persistent kernel sessions over MCP, a one-shot CLI (`ck`), or a plain stream protocol. Imports, variables, and results remain available between calls. Agents can create kernels or attach to existing ones, including a user’s live solveit kernel.

[jupygate](https://github.com/AnswerDotAI/jupygate) hosts the kernels. Clikernel routes requests to local or named remote gateways and supplies startup code to Python kernels.

New kernels close with their creating conversation by default. Attaching to an existing kernel does not claim ownership. Use `autoclose=false` on a persistent gateway to keep a new kernel for later conversations. See [core](https://AnswerDotAI.github.io/clikernel/docs/api/core.html) for configuration and lifecycle details.

## Install

``` sh
pip install clikernel
```

This installs jupygate and ipymini. No service setup is required for a conversation-local kernel: clikernel starts a private gateway if it cannot find one. To retain kernels across conversations, run a resident gateway, for example through launchd or systemd:

``` sh
jupygate --port 8787
```

## Use with an MCP host

Register the stdio server with your MCP host. For Claude Code:

``` sh
claude mcp add clikernel -- clikernel-mcp
```

Choose a kernel, then execute code:

``` python
create(kernel="py")
exec(code="6*7")
```

`create` accepts any kernelspec the gateway finds. In the main conversation, `exec` never creates or switches kernels. See [MCP](https://AnswerDotAI.github.io/clikernel/docs/api/mcp.html) for named gateways and other tools.

In Claude Code, subagents share the current kernel unless `clikernel-hook` is registered as a `PreToolUse` hook. With the hook, each subagent’s first `exec` creates a kernel of its own. See [Subagent kernels](https://AnswerDotAI.github.io/clikernel/docs/api/mcp.html#subagent-hooks) for the settings entry.

The router checks each `exec` cell against built-in rules for mistakes agents often make with this toolkit. Most rules add a note to the reply, and `--quiet` leaves the notes out. Two rules always block the cell: shell access through `subprocess`, [`os.system`](https://docs.python.org/3/library/os.html#os.system) or [`os.popen`](https://docs.python.org/3/library/os.html#os.popen), and changes to `sys.path`.

A pandas `DataFrame` displays as CSV instead of an HTML table. pandas' `max_rows`, `max_columns`, `max_colwidth` and `precision` display options control how it is shortened.

The router caps text replies to `--maxout` UTF-8 bytes (default 40,000; pass `0` to disable). When a reply exceeds that limit, the router saves the full output to a temporary file, returns the first chunk with the file path and remaining size, and serves subsequent chunks when you run `exec(code="%cont")` (or `exec(code="%cont <id>")` when several calls overflow in parallel).

In one execution, `doc()` can return documentation alongside ordinary search results. Each protected output has its own `𝍁…𝍁` markers. If a page break falls inside a protected span, the router closes and reopens it across the break.

## Configuration

Optional files under `$XDG_CONFIG_HOME/clikernel/` configure the router, usually under `~/.config/clikernel/`, or under the directory `clikernel-mcp --cfgdir` names:

- `extra-docs/` holds `.md`, `.txt`, or `.py` (module docstring) files returned alongside the built-in `clikernel` guide by the local `docs()` MCP tool, wrapped in `𝍁...𝍁`.
- `startup.py` runs in each Python kernel clikernel creates after the built-in standard toolkit startup, with `__file__` set to its path. Output appears in the reply announcing the kernel unless `--quiet` is set.
- `gateways.toml` names remote gateways and configures authentication without putting tokens in tool arguments:

``` toml
[gateways.solveit]
url = "https://<instance-host>/rusty"
token_file = "~/.config/solveit/session"
```

Run `solveit-login` to sign in through your browser and save that session file with mode `0600`. Restart the client after signing in again. Use the instance URL from your browser with `/rusty` appended. For other gateways, choose one of `token`, `token_env` or `token_file`; `verify = false` accepts a self-signed certificate. See [Solveit login](https://AnswerDotAI.github.io/clikernel/docs/api/login.html) for login options.

## One-shot CLI (`ck`)

`ck` runs commands against persistent kernels on a resident `jupygate` gateway without MCP. It uses [warmpy](https://github.com/AnswerDotAI/warmpy) to keep imports loaded across shell invocations and reuses the same cell rules, startup defaults, `docs`, and `%cont` paging as `clikernel-mcp`.

``` sh
ck create                    # create a Python kernel on the local gateway
ck exec "x = 21; x * 2"      # run code in the current kernel
ck <<'EOF'                   # bare `ck` defaults to `exec` reading stdin
x + 1
EOF
ck docs                      # print clikernel and extra-docs wrapped in 𝍁…𝍁
ck list                      # list gateway kernels (also: use, restart, interrupt, delete)
ck close                     # terminate this agent's gateway sessions and autoclose kernels
```

`ck exec` starts Python when it opens a session. If the gateway loses the session or its current kernel, `ck` reports the error without rerunning the cell. Use `ck create` or `ck use` to select a kernel. If the gateway URL changes, `ck` refuses to reuse the session name. Restore the original URL and run `ck close`, or use a different `--agent`.

`ck` requires a resident gateway (`jupygate` or `jupygate service install`) and exits with an error if none is listening. Per-agent session IDs and `%cont` continuation state are stored under `$XDG_CACHE_HOME/clikernel/`, keyed by `--agent` (defaulting to `CLIKERNEL_AGENT`, `ANTIGRAVITY_CONVERSATION_ID`, `CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID`, or `default`).

Set `--cull-idle` when opening a session (seconds, default `1800`, `0` for no session timeout). Later commands reuse that setting. Use `ck create --no-autoclose` to exempt a kernel from the session timeout and keep it after `ck close`.

Under Antigravity (`ANTIGRAVITY_CONVERSATION_ID` set), `--maxout` defaults to `9500` bytes unless `--maxout` or `CLIKERNEL_MAXOUT` is set. Image outputs are saved under the agent cache directory and printed as `[<mime> image saved: <path>]`. Pass `--warmpy-stop` to stop the background warmpy worker or `--warmpy-once` (`WARMPY=0`) to run in-process.

## The stream protocol

Run `clikernel` as a plain CLI process for clients that read a text stream rather than MCP messages. It uses a delimiter-framed stdin/stdout protocol:

- Input is not echoed.
- Each request gets a `.` acknowledgement.
- A per-process random delimiter marks the end of each response.
- Multiline cells are framed by `--` and the delimiter.

The startup banner supplies the protocol instructions and delimiter. Running `clikernel` without arguments creates a kernel and stops it on exit. `--kernel <id>` attaches to an existing kernel and leaves it running on exit.
