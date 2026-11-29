"""Gateway naming, startup delivery, and MCP sessions on `jupygate` gateways.

[Jupygate](https://github.com/AnswerDotAI/jupygate) hosts kernels and serves MCP requests at `POST /mcp`. `clikernel` runs alongside it for the duration of a conversation, routing stdio MCP or stream-protocol requests to local or named remote gateways.

`gateways.toml` under `$XDG_CONFIG_HOME/clikernel/` (`~/.config/clikernel/`) maps host names to gateway URLs and auth credentials (`token`, `token_env`, or `token_file`). `session_defaults` packages Python display defaults plus optional `startup.py` as source so startup runs remotely without sharing files; local sessions also forward `cwd` and `os.environ`.

`Gateway` owns one MCP session on one gateway. `default_gateway` connects to `CLIKERNEL_HOST` (remote-safe defaults), else tries the local `DEFAULT_URL`, else spawns a disposable child gateway (which the caller must stop). Ending a session stops its `autoclose` kernels while leaving attached or `autoclose=False` kernels running.

`resolve` raises `ValueError` for unknown gateway names or conflicting token settings, and `Gateway.rpc` / `Gateway.text` raise `RuntimeError` on protocol or tool errors.
"""
# - order: 1
# - title: Gateway sessions and configuration

from contextlib import suppress
from pathlib import Path
import httpx, inspect, os

from fastcore.xdg import xdg_config_home
from jupyasyncclient import start_gateway
from mcpmini.core import HTTPTransport, jreq
from . import __version__

__all__ = ['Gateway', 'default_gateway', 'resolve', 'gateways', 'cfg_dir', 'startup_src', 'session_defaults', 'DEFAULT_URL']

DEFAULT_URL = 'http://127.0.0.1:8787'


class Gateway:
    "Open an MCP session on a `jupygate` gateway, invoke its tools, and terminate the session with HTTP DELETE."
    def __init__(
        self,
        url:str,          # Gateway base URL (e.g. `'http://127.0.0.1:8787'`)
        token:str=None,   # Optional bearer auth token
        verify:bool=True, # Verify TLS certificates
    ):
        client = httpx.AsyncClient(verify=verify, timeout=httpx.Timeout(None, connect=10))
        self.url, self._id = url, 0
        self.tr = HTTPTransport(f"{url.rstrip('/')}/mcp", token=token, http_client=client)

    async def rpc(
        self,
        method:str, # JSON-RPC method name (e.g. `'tools/list'`, `'tools/call'`)
        **params,   # JSON-RPC params mapping
    ): # Result payload from the JSON-RPC response
        "Send a JSON-RPC request and return its `result`, raising `RuntimeError` on JSON-RPC errors."
        self._id += 1
        r = await self.tr.send(jreq(method, self._id, **params))
        if 'error' in r: raise RuntimeError(f"{r['error']['code']}: {r['error']['message']}")
        return r['result']

    async def initialize(
        self,
        defaults:dict=None, # `jupygate` session defaults dict from `session_defaults`
    ) -> "Gateway":         # `self`, with `.info` populated and session initialized
        "Open the MCP session with `defaults` in the `jupygate` extension and send `notifications/initialized`."
        await self.tr.start()
        try:
            self.info = await self.rpc('initialize', protocolVersion='2025-11-25', capabilities={},
                clientInfo=dict(name='clikernel', version=__version__), jupygate=defaults or {})
            if defaults and not self.info.get('jupygate'):
                raise RuntimeError(f'gateway at {self.url} did not acknowledge jupygate session defaults; upgrade the gateway')
            self.tr.proto = self.info['protocolVersion']
            await self.tr.send(jreq('notifications/initialized'))
            return self
        except BaseException:
            with suppress(Exception): await self.aclose()
            raise

    async def tools(self) -> list[dict]:
        "Return the gateway's MCP tool definitions (`tools/list`)."
        return (await self.rpc('tools/list'))['tools']

    async def call(
        self,
        name:str, # MCP tool name (e.g. `'create'`, `'exec'`, `'list_kernels'`)
        **args,   # Tool arguments
    ) -> dict:    # Complete MCP tool result dict (`content`, optional `isError`)
        "Call MCP tool `name` and return its complete result dict, including non-text blocks."
        return await self.rpc('tools/call', name=name, arguments=args)

    async def text(
        self,
        name:str, # MCP tool name
        **args,   # Tool arguments
    ) -> str:     # Concatenated text content blocks
        "Call MCP tool `name` and join its text blocks, raising `RuntimeError` on `isError` replies."
        r = await self.call(name, **args)
        t = ''.join(c.get('text', '') for c in r['content'] if c['type'] == 'text')
        if r.get('isError'): raise RuntimeError(t)
        return t

    async def aclose(self) -> None:
        "Send HTTP DELETE to terminate the gateway session and close the HTTP transport."
        try: await self.tr.delete()
        finally: await self.tr.aclose()


async def default_gateway(
    cfgdir:str|Path=None, # Config directory for `session_defaults` and `gateways.toml` (default `cfg_dir()`)
    quiet:bool=False,     # Suppress startup output in replies
    url:str=DEFAULT_URL,  # Local gateway URL to try before spawning a child (ignored when `CLIKERNEL_HOST` is set)
) -> tuple[Gateway, object]: # `(gateway, child)` where `child` is `None` if an existing gateway was reused
    "Return an initialized `Gateway` and any newly spawned child process (which the caller must stop)."
    if host := os.environ.get('CLIKERNEL_HOST'):
        u, token, verify = resolve(host, cfgdir)
        return await Gateway(u, token, verify).initialize(session_defaults(cfgdir, quiet, local=False)), None
    d = session_defaults(cfgdir, quiet, local=True)
    try: return await Gateway(url, os.environ.get('CLIKERNEL_TOKEN'), True).initialize(d), None
    except httpx.ConnectError:
        child = start_gateway()
        try: return await Gateway(child.url).initialize(d), child
        except BaseException:
            child.stop()
            raise


"""## Configuration and startup

Read optional `gateways.toml` and `startup.py` from `$XDG_CONFIG_HOME/clikernel/` and build `jupygate` session initialization defaults.
"""


def cfg_dir() -> Path:
    "Return the `clikernel` configuration directory (`$XDG_CONFIG_HOME/clikernel`)."
    return xdg_config_home()/'clikernel'


def gateways(
    cfgdir:str|Path=None, # Config directory containing `gateways.toml` (default `cfg_dir()`)
) -> dict:                # `{name: {url, token|token_env|token_file, verify}}` table (empty if file absent)
    "Read named gateway entries from `gateways.toml`."
    p = (Path(cfgdir) if cfgdir else cfg_dir())/'gateways.toml'
    return p.read_toml().get('gateways', {}) if p.exists() else {}


def resolve(
    host:str='',          # Empty string (default local), full URL, or `gateways.toml` name (falls back to `CLIKERNEL_HOST`)
    cfgdir:str|Path=None, # Config directory for `gateways.toml` lookup (default `cfg_dir()`)
) -> tuple[str, str|None, bool]: # `(url, token, verify)`
    "Resolve an empty host, URL, or configured gateway name to `(url, token, verify)`."
    host = host or os.environ.get('CLIKERNEL_HOST') or ''
    if not host: return DEFAULT_URL, os.environ.get('CLIKERNEL_TOKEN'), True
    if '://' in host: return host, os.environ.get('CLIKERNEL_TOKEN'), True
    cfgdir = Path(cfgdir) if cfgdir else cfg_dir()
    g = gateways(cfgdir).get(host)
    if g is None: raise ValueError(f"unknown gateway {host!r}: not a URL, and not in {cfgdir/'gateways.toml'}")
    if sum(k in g for k in ('token', 'token_env', 'token_file')) > 1:
        raise ValueError(f"gateway {host!r}: choose one of token, token_env or token_file")
    token = g.get('token') or os.environ.get(g.get('token_env', ''))
    if 'token_file' in g: token = Path(g['token_file']).expanduser().read_text().strip()
    return g['url'], token or None, g.get('verify', True)


def _with_file(src, path): return f"__file__ = {str(path)!r}\ntry: exec(compile({src!r}, __file__, 'exec'))\nfinally: del __file__"


def _python_display(shell):
    import ast
    import ipymini.term.display  # chkstyle: ignore
    run = shell.run_ast_nodes
    async def run_ast_nodes(nodelist, cell_name, interactivity='last_expr', **kwargs):
        if interactivity != 'all': return await run(nodelist, cell_name, interactivity, **kwargs)
        for n in nodelist:
            if await run([n], cell_name, 'last' if isinstance(n, ast.Expr) else 'none', **kwargs): return True
        return False
    shell.run_ast_nodes = run_ast_nodes
    shell.ast_node_interactivity = 'all'

_PYTHON_DISPLAY_SRC = inspect.getsource(_python_display)


def startup_src(
    cfgdir:str|Path=None, # Config directory checked for optional `startup.py` (default `cfg_dir()`)
) -> str:                 # Combined Python startup source sent to `jupygate`
    "Build Python display defaults followed by user `startup.py` source if present."
    d = Path(cfgdir) if cfgdir else cfg_dir()
    parts = [_PYTHON_DISPLAY_SRC + '_python_display(get_ipython())\ndel _python_display']
    if (p := d/'startup.py').exists(): parts.append(_with_file(p.read_text(), p))
    return '\n'.join(parts)


def session_defaults(
    cfgdir:str|Path=None, # Config directory for `startup_src` (default `cfg_dir()`)
    quiet:bool=False,     # Suppress startup output in gateway replies
    local:bool=True,      # Include local `cwd` and `os.environ` (set `False` for remote gateways)
) -> dict:                # `jupygate` initialization defaults dict
    "Build `jupygate` session defaults: `startup`, `quiet`, plus `cwd`/`env` when `local=True` or `CLAUDE_CODE_SESSION_ID` when remote."
    d = dict(startup=startup_src(cfgdir), quiet=quiet)
    if local: d.update(cwd=os.getcwd(), env=dict(os.environ))
    elif sid := os.environ.get('CLAUDE_CODE_SESSION_ID'): d['env'] = dict(CLAUDE_CODE_SESSION_ID=sid)
    return d
