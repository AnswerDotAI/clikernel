r"""Use `clikernel` MCP as the default persistent Python workspace for file/notebook reads and edits, exploration, library checks, data reshaping and debugging. Imports and variables carry across calls. Read before writing, running or debugging Python with `clikernel` connected.

- prefer: clikernel over one-off scripts (`python -c`, heredocs); pyskills over shell (rgapi `rg` `fd` `ls`; ghapi: GitHub, git); shell: project tests, builds, non-Python tools
- outlive conversation: `create(kernel="py", autoclose=false)`, tell user its id; reply shows gateway started by this conversation: say so    /kernel needs a lasting gateway
- earlier or user's solveit kernel: `list_kernels` → `use_kernel(id)`
- `restart`: reruns that kernel's startup; redo interactive setup; `interrupt` keeps state
- `host=` names: `~/.config/clikernel/gateways.toml`; later `exec` stays on that host
- replies >`--maxout` bytes: first chunk inline + full-output temp file; `%cont` or `%cont <id>` in `exec` for next chunk; huge: `rg`/`open_doc` on temp file

### Python

- magics work, `%%bash` too; `%cd` (expands `~`), not `os.chdir`
- display: every top-level expression displays bare (blocks don't; `clikernel` default, startup can override), not `print()` or separator headers
- state: imports, helpers, root/path vars persist across calls; paths: relative to cwd, `~`, or saved vars (no repeated full paths); `NameError` for your name: restarted or attached: redo setup
- outputs up to `--maxout`: `len(v)` first
- after `nbdev-export` or module edit: `importlib.reload`, re-import held names (`from x import y` keeps old object); `@patch` refreshes; restart only if a held instance's class changed
- loaded behavior: call it, never `inspect.getsource`    /reads disk
- before env changes, monkeypatching, extra setup: try the plain import or call
"""
