"""One-shot CLI (`ck`) over a resident `jupygate` gateway using `warmpy`.

`ck` runs persistent Python or other gateway kernels from a shell without MCP. Per-agent session IDs and `%cont` continuation state live in `$XDG_CACHE_HOME/clikernel/`, and `jupygate` culls idle `autoclose` kernels automatically.
"""
# - order: 6
# - title: One-shot CLI

from contextlib import asynccontextmanager, suppress
from enum import StrEnum
import base64, fcntl, hashlib, json, os, secrets, shutil, sys
from warmpy import warm_parse

__all__ = ['Cmd', 'KernelClient', 'main']

Cmd = StrEnum('Cmd', 'exec create docs list use restart interrupt delete close')
_TOOLS = dict(list='list_kernels', use='use_kernel', delete='delete_kernel')
_AGENT_VARS = ('CLIKERNEL_AGENT', 'ANTIGRAVITY_CONVERSATION_ID', 'CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID')
_IMG_EXT = {'jpeg': 'jpg', 'svg+xml': 'svg'}
_AGY_MAXOUT = 9_500


def _load(spath): return json.loads(spath.read_text()) if spath.exists() else {}


@asynccontextmanager
async def _locked_state(spath):
    from asyncio import to_thread
    from fastcore.xtras import atomic_save, mkdir_private
    mkdir_private(spath.parent)
    with open(spath.with_suffix('.lock'), 'a+') as f:
        await to_thread(fcntl.flock, f, fcntl.LOCK_EX)
        state = _load(spath)
        before = json.dumps(state)
        yield state
        cleaned = {k: v for k, v in state.items() if v}
        if (after := json.dumps(cleaned)) == before: return
        if cleaned:
            with atomic_save(spath, 'w', private=True) as out: out.write(after)
        else: spath.unlink(missing_ok=True)


def _emit(res, outdir):
    parts = []
    for b in res.get('content', []):
        if b['type'] == 'text': parts.append(b.get('text', ''))
        elif b['type'] == 'image':
            outdir.mkdir(parents=True, exist_ok=True)
            mime = b.get('mimeType', 'application/octet-stream')
            sub = mime.split('/')[-1].split(';')[0]
            path = outdir/f"img_{secrets.token_hex(4)}.{_IMG_EXT.get(sub, sub if sub.isalnum() else 'bin')}"
            path.write_bytes(base64.b64decode(b['data']))
            if parts and parts[-1] and not parts[-1].endswith('\n'): parts.append('\n')
            parts.append(f'[{mime} image saved: {path}]\n')
    if text := ''.join(parts): print(text, end='' if text.endswith('\n') else '\n', file=sys.stderr if res.get('isError') else sys.stdout)
    return 1 if res.get('isError') else 0


class KernelClient:
    "One agent's saved sessions on resident gateways. Each call opens and releases its own HTTP connection."
    def __init__(self, agent=None, host='', cfgdir=None, quiet=False, maxout=None, cull_idle=None):
        from fastcore.xdg import xdg_cache_home
        from .mcp import AGENT_IDLE, MAXOUT
        self.agent = agent or next((v for k in _AGENT_VARS if (v := os.environ.get(k))), 'default')
        self.host, self.cfgdir = host, cfgdir or os.environ.get('CLIKERNEL_CFGDIR') or None
        self.quiet = quiet or os.environ.get('CLIKERNEL_QUIET', '').lower() in ('1', 'true', 'yes')
        if maxout is None:
            maxout = int(v) if (v := os.environ.get('CLIKERNEL_MAXOUT')) else (_AGY_MAXOUT if os.environ.get('ANTIGRAVITY_CONVERSATION_ID') else MAXOUT)
        self.maxout, self.cull_idle = maxout, AGENT_IDLE if cull_idle is None else cull_idle
        base, aid = xdg_cache_home()/'clikernel', hashlib.sha256(self.agent.encode()).hexdigest()[:16]
        self.spath, self.outdir = base/f'{aid}.json', base/'out'/aid

    async def close(self):
        "Terminate matching sessions. Return the number closed and any failure reasons by host."
        import httpx
        from .core import Gateway
        closed, skipped = {}, {}
        for h, handle in _load(self.spath).get('sessions', {}).items():
            if self.host and h != self.host: continue
            try:
                gw = await Gateway.for_host(h, self.cfgdir, handle).attach()
                if await gw.aclose(): closed[h] = handle
                else: skipped[h] = 'gateway refused session termination'
            except (ValueError, OSError, httpx.HTTPError) as e: skipped[h] = str(e)
        async with _locked_state(self.spath) as state:
            sessions = state.get('sessions', {})
            for h, handle in closed.items():
                if sessions.get(h) == handle: del sessions[h]
            if not sessions:
                state.clear()
                shutil.rmtree(self.outdir, ignore_errors=True)
            elif state.get('host') not in sessions: state.pop('host', None)
        return len(closed), skipped

    @asynccontextmanager
    async def _pages(self, tool):
        async with _locked_state(self.spath) as state:
            # A concurrent close may have removed the session. Only docs and list can overflow without one.
            yield state.setdefault('pages', {}) if state or tool in ('docs', 'list_kernels') else {}

    async def call(self, tool, **kwargs):
        "Call a tool, starting Python on the first exec of a new session."
        from .mcp import Pager, local_call
        pager = Pager(self._pages(tool), self.maxout, lambda: self.outdir)
        local, note = await local_call(tool, kwargs, self.cfgdir, self.quiet, pager)
        if local is not None: return local
        res = await self._remote(tool, kwargs)
        res['content'] = await pager.cap(res['content'], note)
        return res

    async def _remote(self, tool, args):
        import asyncio, httpx
        from .core import Gateway, session_defaults
        from .mcp import HOSTED, _created, _stack

        gw, handle, opened = None, None, []
        try:
            async with _locked_state(self.spath) as state:
                host = self.host or ('' if tool in HOSTED else state.get('host', ''))
                handle = state.get('sessions', {}).get(host)
                gw = Gateway.for_host(host, self.cfgdir, handle)
                if handle: await gw.attach()
                else:
                    await gw.initialize(session_defaults(self.cfgdir, self.quiet, local=gw.local, agent=self.agent, cull_idle=self.cull_idle))
                    if tool == 'exec':
                        r = await gw.call('create', kernel='py')
                        if r.get('isError'): return r
                        opened = _created(r['content'], self.quiet)
                    if tool != 'list_kernels': state.setdefault('sessions', {})[host] = handle = gw.handle
            if tool == 'create' and gw.local: args['cwd'] = os.getcwd()
            res = await gw.call(tool, **args)
            if res.get('isError'): return res
            if opened: res['content'] = _stack(opened + res['content'])
            if tool in ('create', 'use_kernel'):
                async with _locked_state(self.spath) as state:
                    if state.get('sessions', {}).get(host) == handle: state['host'] = host
                if tool == 'create': res['content'] = _created(res['content'], self.quiet)
            return res
        except (KeyboardInterrupt, asyncio.CancelledError):
            if handle: await gw.cancel()
            raise
        except httpx.ConnectError:
            msg = (f'no resident jupygate gateway found at {gw.url}; start one with `jupygate` or `jupygate service install`'
                if gw.local and not host else f'could not connect to gateway {host or gw.url} at {gw.url}')
            raise RuntimeError(msg) from None
        except httpx.HTTPError as e:
            if not handle or not isinstance(e, httpx.HTTPStatusError) or e.response.status_code != 404:
                raise RuntimeError(str(e)) from None
            async with _locked_state(self.spath) as state:
                sessions = state.get('sessions', {})
                if sessions.get(host) == handle: del sessions[host]
            raise RuntimeError(f'gateway session lost at {gw.url}; use ck create or ck use to select a kernel') from None
        finally:
            if gw is not None:
                with suppress(Exception): await (gw.detach() if handle else gw.aclose())


@warm_parse(pos=['cmd', 'arg'])
def main(
    cmd:Cmd=Cmd.exec,      # Command: exec, create, docs, list, use, restart, interrupt, delete, close
    arg:str=None,          # Code for exec (reads stdin if omitted or '-'), or kernel spec/id
    host:str='',           # Gateway name or URL
    agent:str=None,        # Agent session ID (default: env or 'default')
    Quiet:bool=False,      # Suppress startup output and rule notes
    maxout:int=None,       # Max UTF-8 bytes per reply (0 disables; default 40000, 9500 in Antigravity)
    cfgdir:str=None,       # Config directory for startup.py, gateways.toml, and extra-docs/
    autoclose:bool=True,   # Stop new kernel on idle/close (`--no-autoclose` keeps it)
    cull_idle:float=None,  # Idle timeout for autoclose kernels, set when opening a session (seconds, default 1800; 0 for no override)
):
    "Run a one-shot command against a persistent kernel on a resident `jupygate` gateway."
    import asyncio
    from fastcore.script import CliError

    if cmd in ('docs', 'list', 'close') and arg is not None: raise CliError(f'{cmd} takes no positional argument')
    client = KernelClient(agent, host, cfgdir, Quiet, maxout, cull_idle)
    if cmd == 'close':
        count, skipped = asyncio.run(client.close())
        for h, reason in skipped.items(): print(f"Skipped {h or 'default'}: {reason}", file=sys.stderr)
        print(f'closed {count} session(s)')
        return 0
    if cmd == 'exec':
        if arg is None and sys.stdin.isatty(): raise CliError('no code provided: pass CODE or pipe stdin')
        kw = dict(code=sys.stdin.read() if arg in (None, '-') else arg)
    elif cmd == 'create': kw = dict(kernel=arg or 'py', autoclose=autoclose)
    elif cmd == 'use' and not arg: raise CliError('use requires a kernel ID or prefix')
    else: kw = dict(kernel=arg) if arg else {}
    try: res = asyncio.run(client.call(_TOOLS.get(cmd, str(cmd)), **kw))
    except (ValueError, RuntimeError) as e: raise CliError(str(e)) from None
    return _emit(res, client.outdir)
