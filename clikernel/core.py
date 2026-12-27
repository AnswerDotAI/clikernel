"""Gateway naming, startup delivery, and MCP sessions on `jupygate` gateways.

[Jupygate](https://github.com/AnswerDotAI/jupygate) hosts kernels and serves MCP requests at `POST /mcp`. `clikernel` runs alongside it for the duration of a conversation, routing stdio MCP or stream-protocol requests to local or named remote gateways.

`gateways.toml`, `extra-docs/`, and optional `startup.py` under `$XDG_CONFIG_HOME/clikernel/` (`~/.config/clikernel/`) configure remote gateways, extra router-served docs, and additional kernel startup. `session_defaults` packages built-in Python startup defaults plus optional `startup.py` as source so startup runs remotely without sharing files; local sessions also forward `cwd` and `os.environ`.

`Gateway` owns one MCP session on one gateway. `default_gateway` connects to `CLIKERNEL_HOST` (local defaults for UDS, remote-safe otherwise), else tries `JUPYGATE_URL` or local `DEFAULT_URL`, else spawns a disposable child gateway (which the caller must stop). Ending a session stops its `autoclose` kernels while leaving attached or `autoclose=False` kernels running.

`resolve` raises `ValueError` for unknown gateway names or conflicting token settings, and `Gateway.rpc` / `Gateway.text` raise `RuntimeError` on protocol or tool errors.
"""
# - order: 1
# - title: Gateway sessions and configuration

from contextlib import suppress
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path
import ast, httpx, os, secrets

from fastcore.xdg import xdg_config_home
from fastcore.net import norm_uds_url, split_uds_url
from jupyasyncclient import start_gateway
from mcpmini.core import HTTPTransport, PROTO_VERSIONS, jreq
from . import skill

__all__ = ['Gateway', 'default_gateway', 'resolve', 'gateways', 'cfg_dir', 'read_docs', 'boot_calls', 'startup_src', 'session_defaults', 'is_uds', 'DEFAULT_URL']

DEFAULT_URL = 'http://127.0.0.1:8787'

def _identity(): return dict(name='clikernel', version=version('clikernel'))
def is_uds(url): return bool(split_uds_url(url)[1])
def _is_local(host, url): return not (host or os.environ.get('CLIKERNEL_HOST')) or is_uds(url)


class Gateway:
    "Open an MCP session on a `jupygate` gateway, invoke its tools, and terminate the session with HTTP DELETE."
    def __init__(
        self,
        url:str,          # Gateway base URL (e.g. `'http://127.0.0.1:8787'`)
        token:str=None,   # Optional bearer auth token
        verify:bool=True, # Verify TLS certificates
        sess:str=None,    # Optional existing `Mcp-Session-Id` to reattach to
        proto:str=None,   # Optional negotiated `MCP-Protocol-Version` for `sess`
    ):
        self.url, self.token, self.verify, self._id, self.local = url, token, verify, secrets.randbits(48) if sess else 0, False
        self.tr = HTTPTransport(f"{norm_uds_url(url).rstrip('/')}/mcp", token=token, verify=verify, timeout=httpx.Timeout(None, connect=10))
        if sess: self.tr.sess = sess
        if proto: self.tr.proto = proto

    async def attach(self) -> "Gateway":
        "Start the HTTP transport on an existing `Mcp-Session-Id` without re-initializing."
        await self.tr.start()
        return self

    async def cancel(self, req_id=None) -> None:
        "Send `notifications/cancelled` for `req_id` (default: latest request)."
        with suppress(Exception):
            await self.tr.send(jreq('notifications/cancelled', requestId=self._id if req_id is None else req_id, reason='client cancelled'))

    async def rpc(
        self,
        method:str, # JSON-RPC method name (e.g. `'tools/list'`, `'tools/call'`)
        **params,   # JSON-RPC params mapping
    ): # Result payload from the JSON-RPC response
        "Send a JSON-RPC request and return its `result`, raising `RuntimeError` on JSON-RPC errors."
        self._id += 1
        r = await self.tr.send(jreq(method, self._id, **params))
        if r is None: raise RuntimeError('gateway request cancelled')
        if 'error' in r: raise RuntimeError(f"{r['error']['code']}: {r['error']['message']}")
        return r['result']

    async def initialize(
        self,
        defaults:dict=None, # `jupygate` session defaults dict from `session_defaults`
    ) -> "Gateway":         # `self`, with `.info` populated and session initialized
        "Open the MCP session with `defaults` in the `jupygate` extension and send `notifications/initialized`."
        await self.tr.start()
        try:
            self.info = await self.rpc('initialize', protocolVersion=PROTO_VERSIONS[0], capabilities={},
                clientInfo=_identity(), jupygate=defaults or {})
            if defaults and not self.info.get('jupygate'):
                raise RuntimeError(f'gateway at {self.url} did not acknowledge jupygate session defaults; upgrade the gateway')
            self.tr.proto = self.info['protocolVersion']
            self.local = bool(defaults and 'cwd' in defaults)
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

    async def current_kernel(self):
        "Return the current kernel implementation, or None if no kernel is selected."
        return (await self.call('list_kernels'))['_meta']['current_kernel']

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

    @property
    def handle(self):
        "The URL, session ID and protocol version needed to resume this session, without credentials."
        return [self.url, self.tr.sess, self.tr.proto]

    @classmethod
    def for_host(cls, host='', cfgdir=None, handle=None):
        "Resolve the current credentials for a new or saved gateway. Call initialize or attach before use."
        url, token, verify = resolve(host, cfgdir)
        if handle and handle[0] != url: raise ValueError('gateway URL changed; restore the original settings and run ck close or use a different --agent')
        sess, proto = handle[1:] if handle else (None, None)
        gw = cls(url, token, verify, sess, proto)
        gw.local = _is_local(host, url)
        return gw

    async def detach(self):
        "Close the HTTP transport without ending the session."
        await self.tr.aclose()

    async def aclose(self) -> bool:
        "Close the transport and return whether the gateway session ended or was already missing."
        try:
            await self.tr.delete()
            return self.tr.sess is None
        finally: await self.detach()


async def default_gateway(
    cfgdir:str|Path=None, # Config directory for `session_defaults` and `gateways.toml` (default `cfg_dir()`)
    quiet:bool=False,     # Suppress startup output in replies
    url:str=None,         # Local gateway URL to try before spawning a child (default `JUPYGATE_URL` or `DEFAULT_URL`; ignored when `CLIKERNEL_HOST` is set)
) -> tuple[Gateway, object]: # `(gateway, child)` where `child` is `None` if an existing gateway was reused
    "Return an initialized `Gateway` and any newly spawned child process (which the caller must stop)."
    u, token, verify = resolve('', cfgdir)
    d = session_defaults(cfgdir, quiet, local=_is_local('', u))
    if os.environ.get('CLIKERNEL_HOST'):
        return await Gateway(u, token, verify).initialize(d), None
    try: return await Gateway(url or u, token, verify).initialize(d), None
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
    if not host: return os.environ.get('JUPYGATE_URL') or DEFAULT_URL, os.environ.get('CLIKERNEL_TOKEN'), True
    if '://' in host or host.lower().startswith('unix:'): return host, os.environ.get('CLIKERNEL_TOKEN'), True
    cfgdir = Path(cfgdir) if cfgdir else cfg_dir()
    g = gateways(cfgdir).get(host)
    if g is None: raise ValueError(f"unknown gateway {host!r}: not a URL, and not in {cfgdir/'gateways.toml'}")
    if sum(k in g for k in ('token', 'token_env', 'token_file')) > 1:
        raise ValueError(f"gateway {host!r}: choose one of token, token_env or token_file")
    token = g.get('token') or os.environ.get(g.get('token_env', ''))
    if 'token_file' in g: token = Path(g['token_file']).expanduser().read_text().strip()
    return g['url'], token or None, g.get('verify', True)


def _with_file(src, path): return f"__file__ = {str(path)!r}\ntry: exec(compile({src!r}, __file__, 'exec'))\nfinally: del __file__"


_DOC_EXTS = {'.md', '.txt', '.py'}

def read_docs(
    cfgdir:str|Path=None, # Config directory for `extra-docs/` lookup (default `cfg_dir()`)
) -> str:                 # Combined `clikernel` and `extra-docs/` text with `# <name>` headers
    "Read the built-in `clikernel` usage doc followed by every configured file in `extra-docs/`."
    sections = [f"# clikernel\n\n{(skill.__doc__ or '').strip()}"]
    ed = (Path(cfgdir) if cfgdir else cfg_dir())/'extra-docs'
    if ed.is_dir():
        for p in sorted(ed.iterdir()):
            if not (p.is_file() and p.suffix in _DOC_EXTS): continue
            txt = p.read_text()
            body = (ast.get_docstring(ast.parse(txt)) or '').strip() if p.suffix == '.py' else txt.strip()
            if body: sections.append(f'# {p.name}\n\n{body}')
    return '\n\n'.join(sections)


def boot_calls() -> tuple[str, ...]: # Kernel `doc(...)` and `list_pyskills()` bootstrap calls
    "Return the standard kernel bootstrap calls; the `docs` MCP tool is separate."
    return ('doc(pysk)', 'doc(edsk)', 'doc(dsk)', 'doc(exh)', 'doc(rgsk)', 'list_pyskills()')


def startup_src(
    cfgdir:str|Path=None, # Config directory checked for optional `startup.py` (default `cfg_dir()`)
) -> str:                 # Combined Python startup source sent to `jupygate`
    "Build standard Python startup defaults followed by optional user `startup.py` source."
    d = Path(cfgdir) if cfgdir else cfg_dir()
    parts = [files('clikernel').joinpath('startup.py').read_text()]
    if (p := d/'startup.py').exists(): parts.append(_with_file(p.read_text(), p))
    return '\n'.join(parts)


def session_defaults(
    cfgdir:str|Path=None, # Config directory for `startup_src` (default `cfg_dir()`)
    quiet:bool=False,     # Suppress startup output in gateway replies
    local:bool=True,      # Include local `cwd` and `os.environ` (set `False` for remote gateways)
    agent:str=None,       # Optional subagent/CLI identifier passed as `JUPYGATE_AGENT`
    cull_idle:float=None, # Optional idle seconds before gateway culls `autoclose` kernels
) -> dict:                # `jupygate` initialization defaults dict
    "Build `jupygate` session defaults: `startup`, `quiet`, optional `cull_idle`, plus `cwd`/`env` when `local=True` or harness session ids when remote."
    d = dict(startup=startup_src(cfgdir), quiet=quiet)
    if cull_idle: d['cull_idle'] = cull_idle
    if local: d.update(cwd=os.getcwd(), env=dict(os.environ))
    elif env := {k: v for k in ('CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID') if (v := os.environ.get(k))}: d['env'] = env
    if agent is not None: d.setdefault('env', {})['JUPYGATE_AGENT'] = agent
    return d
