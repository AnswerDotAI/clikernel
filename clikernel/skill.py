r"""Use `clikernel` MCP as the default persistent Python workspace for file/notebook reads and edits, exploration, library checks, data reshaping and debugging. Read before writing, running or debugging Python with `clikernel` connected.

- prefer: clikernel over `python -c`/heredocs; pyskills (rgapi `rg` `fd` `ls`; ghapi: GitHub, git) over shell; shell: project tests, builds, non-Python tools
- `docs()`: returns `𝍁`-wrapped `clikernel` plus `~/.config/clikernel/extra-docs/` locally from router (no remote install)
- outlive conversation: `create(kernel="py", autoclose=false)`, tell user id; if reply shows conversation-started gateway, say so    /needs a lasting gateway
- existing or user's solveit kernel: `list_kernels` → `use_kernel(id)`
- `restart`: reruns startup, redo interactive setup; `interrupt` keeps state
- subagents: own kernel (auto-created on first `exec`, startup run, no parent vars, isolated create/restart/switch, culled after 30m idle)
- `host=`: `~/.config/clikernel/gateways.toml` names; later `exec` stays on that host
- `--maxout`: `len(v)` first; overflow returns first chunk + temp file; `%cont` or `%cont <id>` in `exec` for next chunk; huge: `rg`/`open_doc` on temp file

### Python

- magics work, `%%bash` too; `%cd` (expands `~`), not `os.chdir`
- startup: `ast_node_interactivity='all'` (top-level expressions display bare, loops/blocks silent in `ipymini`, startup can override; not `print()` or separator headers), `init_journal()`, installed standard toolkit, then optional `~/.config/clikernel/startup.py`
- DataFrame: displays as CSV
- state: imports, helpers, root/path vars persist; paths relative to cwd, `~`, or saved vars (no repeated full paths); `NameError` for own name: restarted or attached, redo setup
- after `ship-export` or module edit: `importlib.reload`, re-import held names (`from x import y` keeps old object); `@patch` refreshes; restart only if held instance's class changed
- loaded behavior: call it, never `inspect.getsource`    /reads disk
- try plain import or call before env changes, monkeypatching, or extra setup
"""
