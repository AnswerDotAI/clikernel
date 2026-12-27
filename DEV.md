# clikernel development notes

The README documents what clikernel does; this file records the architecture, the contracts, and why.

## Architecture

Two processes, one hosting and one routing:

- **A gateway hosts the kernels and the MCP tool surface** ([jupygate](https://github.com/AnswerDotAI/jupygate); the `jupygate` binary; default `127.0.0.1:8787`). Kernels live in the gateway and persist as long as it does. Run one resident (launchd/systemd) when kernels should outlive conversations; nothing requires it.
- **clikernel is a stdio MCP router** that an MCP host launches per conversation. `Router` forwards the harness's MCP to gateways over Streamable HTTP: one `Gateway` session per `(host, agent)`, and a current host for each caller. `tools/list` comes from the local gateway, with a `host` parameter (a `gateways.toml` name) patched onto `list_kernels`, `use_kernel`, and `create`, plus one local `docs()` tool returning `clikernel.skill` and `~/.config/clikernel/extra-docs/` with `# <name>` headers wrapped in `𝍁...𝍁` without contacting a gateway. `tools/call` forwards other tools with `host` and `agent` stripped and JSON-RPC ids intact so cancellation notifications map through to the caller's session. The router adds four behaviors around forwarding. An `exec` cell containing `%cont` (or `%cont <id>`) returns the next chunk of an overflowed reply locally without contacting a gateway. All other `exec` cells must first pass the cell rules. Every tool result has its images limited (`_cap_images`) and its text capped to `--maxout` UTF-8 bytes. `list_kernels`, `use_kernel`, and `create` target the default local gateway when `host` is omitted; `use_kernel` and `create` move the caller's current gateway to that target, and that caller's other calls follow it, with each cancellation going to the session handling its request.

What the router supplies per session, as the `jupygate` extension of MCP `initialize`:

- **Session defaults** (`session_defaults`): the conversation's cwd and environment for the local gateway (`JUPYGATE_URL` or default `127.0.0.1:8787`, plus any Unix socket gateway; `jupygate` merges caller exports and non-env `PATH` while preserving the gateway's Python, venv/Conda selection, and installer constraints). Remote named hosts and non-UDS `CLIKERNEL_HOST` get neither — local paths and env vars make no sense on another machine.
- **Startup delivery**: Built-in Python defaults (`ast_node_interactivity = 'all'`, pandas `DataFrame` display as CSV, `fastcore.tools.init_journal()`, and optional standard toolkit imports `fastcore`, `pyskills`, `aidialog`, `exhash`, `rgapi`) followed by optional user `startup.py` composed into one program the gateway runs in each Python kernel the session creates, before any user code. In `ipymini`, `'all'` displays top-level expressions only while keeping loops and blocks silent. User startup runs afterwards and can override the defaults. Output returns in the creating reply; an error stops the fresh kernel and fails the call. The gateway's MCP session keeps it and re-runs it on MCP `restart` of Python kernels that session created. It never runs this program in non-Python kernels.

Claude Code and Antigravity subagents share the conversation's stdio connection. `clikernel-hook` adds the caller's id as `agent`. The router strips `agent` and opens a separate gateway MCP session per `(host, agent)` with `JUPYGATE_AGENT` in its `initialize` defaults. It closes idle subagent sessions with `DELETE /mcp` after 30 minutes.

For a subagent, `exec` can trigger kernel creation only when Jupygate reports `_meta.no_current_kernel`. The gateway sets this flag before execution. Under the session lock, the router checks whether another request already created the kernel. If not, it creates one using the parent session's current kernel implementation. An ordinary execution error never triggers this retry.

Lifecycle is the gateway's rule, applied at session end. Clikernel sends HTTP DELETE on EOF, SIGTERM, or a Python exception. SIGKILL cannot run that cleanup. The gateway stops kernels this session created with autoclose, enabled by default. It does not stop kernels merely selected or created with `autoclose=false`. A gateway started with `--cull-idle SECONDS` also stops kernels left idle that long, whenever that happens. `default_gateway` makes the local gateway exist: probe the default URL, else start an owned child on a free port, stopped again at close with everything in it. A conversation that wants a persistent kernel needs a gateway that persists (`autoclose=false` on a resident or named gateway).

## Decisions and why

- **Kernel selection and execution are separate.** Jupygate defines `create(kernel, autoclose?)` and `exec(code)`. The router forwards them unchanged. A new kernel requires an explicit implementation (any installed kernelspec). Creation and selection return usage guidance. Execution requires a selected kernel and never creates or switches kernels (except subagent sessions, which auto-create a kernel of the parent session's implementation on first `exec`). Named hosts use the same rules. The CLI creates `py` explicitly unless `--kernel` selects an existing kernel. Its stream protocol is unchanged.

- **Kernel state, execution, rendering, and lifecycle live gateway-side.** One implementation serves MCP hosts, notebooks, and the CLI; clikernel holds nothing worth preserving, so its lifecycle (and upgrades) never cost anyone their session. The router adds only what a fixed endpoint cannot: naming, startup delivery, conversation scope.
- **One tool wording.** Descriptions come from the gateway's `tools/list`, so a gateway upgrade changes what every harness sees with no clikernel release, and the two surfaces cannot drift.
- **Ownership decides gateway fate.** A found gateway is somebody's: never stopped, kernels as found. An owned child is conversation-scoped: always stopped. No conditional cleanup, no port sharing (the child takes a free port, invisible to other conversations).
- **"kernel", not "session".** "Session" already means two things in Jupyter (the REST doc↔kernel binding, and the wire-protocol client id that reply routing uses). Models also have exactly the right priors about "kernel".
- **No stdin over MCP.** Jupygate executes with `allow_stdin=false`; code that prompts gets a kernel error rather than a hung call. The elicitation machinery this replaced (v2.0) is gone.
- **Secrets stay out of tool arguments.** `gateways.toml` maps gateway names to `url` plus `token`, `token_env` or `token_file`; the default local gateway needs neither.
- **Per-conversation process = conversation scoping for free.** The stdio exit is the end-of-conversation signal HTTP lacks: it triggers the DELETEs and the child stop.

## Startup source

`startup.py` is sent as source (kernel-agnostic, works remotely), wrapped so `__file__` is bound to its local path during the run and removed after — matching v1's `%run -i` behavior.

## Cell rules

`clikernel.rules` checks each `exec` cell in the router, before forwarding it. A note goes in a text block before the gateway's reply, and `--quiet` drops the notes. A blocking rule returns an error result, and the cell never reaches a gateway. Because the rules run in the router, nothing is installed in kernels, remote gateways get the same checks, and there is no plugin interface. They replaced v2's inspectors, which ran a user `inspectors.py` inside every Python kernel.

The rules exist because we measured the difference against prose instructions. Standing instructions such as "always read docs first" hold for a few turns, then lose to task focus. A note that arrives in the tool result, at the moment of the mistake, gets acted on essentially every time, including mid-task where prompt text is weakest. Prohibitions with bright-line triggers bind well in prose. Anything stateful or conditional has to live in the harness, because models don't reliably track state across a long context.

The router can't see which kernel will run a cell. So a rule may only match Python forms that no other kernel language produces. IPython's `!` escape fails that test: BPL's `!5` (factorial) transforms into the same `get_ipython().system(...)` call. That is why `!` lines aren't blocked, and neither is Lua's `io.popen`. For the same reason, rules read only the cell's text. A rule that consulted installed packages would check the router's environment, not the kernel's.

The stream CLI talks to gateways directly, so its cells get no rule checks.

## One-shot CLI (`ck`)

`warmpy.warm_parse` keeps imports warm across invocations of `ck`. Different workers can serve the same agent. For remote calls, `KernelClient` opens or resumes a `Gateway` session and releases the HTTP connection afterwards. It shares `local_call` (docs, cell rules and `%cont`) and `Pager` with the long-lived stdio `Router`.

Each agent has one JSON file under `$XDG_CACHE_HOME/clikernel/` for gateway handles, the selected host and continuation cursors. `_locked_state` waits for the agent's `fcntl.flock` in a worker thread. A second caller on the same event loop must let the first finish kernel startup and release the lock. The lock covers session lookup, first-use Python startup and state updates via `atomic_save(private=True)`. Cell execution and writes to uniquely named output files (`out_<hex>.txt`, `img_<hex>.*`) run outside the lock.

`jupygate` culls abandoned autoclose kernels after the `cull_idle` interval in `params.jupygate`. `ck close` sends `DELETE /mcp` to matching gateways and removes a handle only after confirmed deletion or a missing session. Cached output remains until the last session closes. If the gateway cancels an in-flight request, `Gateway.rpc` reports cancellation without retrying it.

## Output capping

MCP hosts enforce different response limits. Antigravity spills MCP replies above 10,240 UTF-8 bytes to disk with no inline preview, and its tool wrapper truncates replies when text plus its 78-byte timestamp header exceeds 10,240 bytes. Capping text in `Router` lets each host pass a matching `--maxout` byte budget (default 40,000; `0` disables capping) without changing jupygate or adding an MCP tool.

`Pager.cap` counts any cell-rule note against the budget. On overflow it saves the original text and returns the first chunk with a footer giving the path, total and remaining sizes, and continuation command. `_cut_utf8` prefers a nearby newline and otherwise stops at a UTF-8 character boundary. The MCP router creates its temporary directory on first overflow and removes it in `Router.aclose()`.

`local_call` handles `%cont` and `%cont <id>` before applying cell rules or contacting a gateway. It leaves `%%cont` alone. `Pager.advance` reads the next chunk and updates the cursor. The router numbers files sequentially and stores each agent's cursors in memory. `KernelClient` uses random IDs and takes the agent's lock for cursor updates.

Jupygate encloses each protected output (such as `doc()`) in `𝍁…𝍁`. The router preserves the original text in the overflow file. When a page break falls inside a protected span, `_page` closes it after the footer and reopens it at the start of the next page. It reserves eight UTF-8 bytes for these markers. An even number of markers delimits pairs. For an odd count, protection runs from the first to the last marker. A lone marker protects nothing.

## Testing

Tests live in `tests/` and runnable module docstrings (`pytest -q` / `ship-test`); live tests spawn a jupygate on its own port via `jupyasyncclient.start_gateway`. `jupygate`, `jupyasyncclient`, and `mcpmini` are runtime dependencies — the router spawns `jupygate` via `jupyasyncclient.start_gateway`.

## Next steps (deliberately not built)

- **launchd/systemd install helper** for the resident gateway.
- **Age and idle time in `list_kernels`**, for each kernel.
- **v1 leftovers**: the former iversonnb kernels migrated: jnb's J kernel now rides kernmini, and aplnb's APL kernel will follow.
- **2026-07-28 MCP era**: direct remote MCP, MRTR for server-initiated interaction, and tasks for long cells. The upgrade checklist lives in mcpmini's `DEV.md`.

## Ship

The 2.0 release order (jupygate, then mcpmini, then clikernel) shipped 2026-08. Ship steps are `ship-gh`, `ship-pypi`, `ship-bump`.
