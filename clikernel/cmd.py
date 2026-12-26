"""One-shot CLI (`ck`) over a resident `jupygate` gateway using `warmpy`.

`ck` runs persistent Python or other gateway kernels from a shell without MCP. Per-agent session IDs and `%cont` continuation state live in `$XDG_CACHE_HOME/clikernel/`, and `jupygate` culls idle `autoclose` kernels automatically.
"""
# - order: 6
# - title: One-shot CLI

from contextlib import contextmanager, suppress
from enum import StrEnum
import base64, fcntl, hashlib, json, os, secrets, shutil, sys
from warmpy import warm_parse

__all__ = ['Cmd', 'main']

Cmd = StrEnum('Cmd', 'exec create docs list use restart interrupt delete close')
_TOOLS = dict(list='list_kernels', use='use_kernel', delete='delete_kernel')
_AGENT_VARS = ('CLIKERNEL_AGENT', 'ANTIGRAVITY_CONVERSATION_ID', 'CLAUDE_CODE_SESSION_ID', 'CODEX_THREAD_ID')
_IMG_EXT = {'jpeg': 'jpg', 'svg+xml': 'svg'}
_AGY_MAXOUT = 9_500


def _load(spath): return json.loads(spath.read_text()) if spath.exists() else {}


@contextmanager
def _locked_state(spath):
    from fastcore.xtras import atomic_save, mkdir_private
    mkdir_private(spath.parent)
    with open(spath.with_suffix('.lock'), 'a+') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            state = _load(spath)
            before = json.dumps(state, sort_keys=True)
            yield state
            if not state.get('pages', {}).get('conts'): state.pop('pages', None)
            cleaned = {k: v for k, v in state.items() if v}
            if json.dumps(cleaned, sort_keys=True) == before: return
            if cleaned:
                with atomic_save(spath, 'w', private=True) as out: json.dump(cleaned, out)
            else: spath.unlink(missing_ok=True)
        finally: fcntl.flock(f, fcntl.LOCK_UN)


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


async def _close(host, cfgdir, spath, outdir):
    import httpx
    from .core import Gateway, resolve
    with _locked_state(spath) as state:
        sessions = state.get('sessions') or {}
        targets = [(h, sessions.pop(h)) for h in ([host] if host else list(sessions)) if h in sessions]
        if not sessions:
            state.clear()
            shutil.rmtree(outdir, ignore_errors=True)
        elif state.get('host') not in sessions: state.pop('host', None)
    closed = 0
    for h, (url, sess, proto) in targets:
        try: _, token, verify = resolve(h, cfgdir)
        except (ValueError, OSError): token, verify = None, True
        gw = Gateway(url, token, verify, sess=sess, proto=proto)
        with suppress(httpx.HTTPError):
            await gw.attach()
            await gw.aclose()
            closed += 1
    print(f'closed {closed} session(s)')
    return 0


async def _open_gw(spath, host, conn, init_gw, saved, stale):
    from .core import Gateway
    url, token, verify = conn
    sv = None if stale else saved
    if not (sv and sv[0] == url):
        with _locked_state(spath) as state:
            sv = state.get('sessions', {}).get(host)
            if not (sv and sv[0] == url and sv[1] != stale):
                gw = await init_gw()
                state.setdefault('sessions', {})[host] = [url, gw.tr.sess, gw.tr.proto]
                return gw
    return await Gateway(url, token, verify, sess=sv[1], proto=sv[2]).attach()


async def _auto_create(gw, spath, local, quiet):
    from .mcp import AGENT_KERNEL, _DOCS_HINT
    with _locked_state(spath):
        if (await gw.call('list_kernels')).get('_meta', {}).get('current_kernel'): return [], None
        r = await gw.call('create', kernel='py', **({} if not local else dict(cwd=os.getcwd())))
        if r.get('isError'): return [], r
        return [dict(type='text', text=AGENT_KERNEL), *r['content']] + ([] if quiet else [dict(type='text', text=_DOCS_HINT)]), None


async def _call_gateway(tool, kw, host, cfgdir, quiet, agent, cull_idle, spath):
    import asyncio, httpx
    from .core import Gateway, is_uds, resolve, session_defaults
    from .mcp import HOSTED, _DOCS_HINT, _stack

    state0 = _load(spath)
    if not host and tool not in HOSTED: host = state0.get('host', '')
    conn = url, token, verify = resolve(host, cfgdir)
    local = is_uds(url) or (not host and not os.environ.get('CLIKERNEL_HOST'))
    if tool == 'create' and local: kw = kw | dict(cwd=os.getcwd())
    saved = state0.get('sessions', {}).get(host)

    async def init_gw():
        return await Gateway(url, token, verify).initialize(session_defaults(cfgdir, quiet, local=local, agent=agent, cull_idle=cull_idle))

    gw = None
    try:
        if tool == 'list_kernels' and not saved:
            gw = await init_gw()
            try: return await gw.call(tool)
            finally:
                with suppress(Exception): await gw.aclose()
                gw = None
        stale = None
        for retry in (False, True):
            gw = await _open_gw(spath, host, conn, init_gw, saved, stale)
            try:
                res = await gw.call(tool, **kw)
                break
            except httpx.HTTPStatusError as e:
                if e.response.status_code != 404 or retry: raise
                stale = gw.tr.sess
                with suppress(Exception): await gw.tr.aclose()
                gw = None
        opened = []
        if tool == 'exec' and res.get('_meta', {}).get('no_current_kernel'):
            opened, err = await _auto_create(gw, spath, local, quiet)
            if err: return err
            res = await gw.call(tool, **kw)
        if opened and not res.get('isError'): res['content'] = _stack(opened + res['content'])
        if not res.get('isError') and tool in ('create', 'use_kernel'):
            with _locked_state(spath) as state:
                if host in (state.get('sessions') or {}): state['host'] = host
            if tool == 'create' and not quiet: res['content'] = _stack(res['content'] + [dict(type='text', text=_DOCS_HINT)])
        return res
    except (KeyboardInterrupt, asyncio.CancelledError):
        if gw is not None: await gw.cancel()
        raise
    except httpx.ConnectError:
        msg = (f'no resident jupygate gateway found at {url}; start one with `jupygate` or `jupygate service install`'
            if local and not host else f'could not connect to gateway {host or url} at {url}')
        raise RuntimeError(msg) from None
    except httpx.HTTPError as e: raise RuntimeError(str(e)) from None
    finally:
        if gw is not None:
            with suppress(Exception): await gw.tr.aclose()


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
    cull_idle:float=None,  # Idle seconds before gateway culls autoclose kernels (default 1800; 0 disables)
):
    "Run a one-shot command against a persistent kernel on a resident `jupygate` gateway."
    import asyncio
    from fastcore.script import CliError
    from fastcore.xdg import xdg_cache_home
    from .core import read_docs
    from .mcp import AGENT_IDLE, MAXOUT, _CONT_RE, _cap_images, _cap_text, _check_cell, _cont_page

    agent = agent or next((v for k in _AGENT_VARS if (v := os.environ.get(k))), 'default')
    quiet = Quiet or os.environ.get('CLIKERNEL_QUIET', '').lower() in ('1', 'true', 'yes')
    if maxout is None:
        maxout = int(v) if (v := os.environ.get('CLIKERNEL_MAXOUT')) else (_AGY_MAXOUT if os.environ.get('ANTIGRAVITY_CONVERSATION_ID') else MAXOUT)
    cfgdir = cfgdir or os.environ.get('CLIKERNEL_CFGDIR') or None
    cull_idle = AGENT_IDLE if cull_idle is None else cull_idle
    base, aid = xdg_cache_home()/'clikernel', hashlib.sha256(agent.encode()).hexdigest()[:16]
    spath, outdir = base/f'{aid}.json', base/'out'/aid

    def cap_and_emit(res, note='', create_ok=False):
        delta = {}
        res['content'] = _cap_text(_cap_images(res['content']), delta, outdir, maxout, note)
        if delta.get('conts'):
            with _locked_state(spath) as state:
                if create_ok or spath.exists():
                    p = state.setdefault('pages', {})
                    p.setdefault('conts', {}).update(delta['conts'])
                    p['last'] = delta['last']
        return _emit(res, outdir)

    if cmd in ('docs', 'list', 'close') and arg is not None: raise CliError(f'{cmd} takes no positional argument')
    if cmd == 'close': return asyncio.run(_close(host, cfgdir, spath, outdir))
    if cmd == 'docs': return cap_and_emit(dict(content=[dict(type='text', text=f'𝍁{read_docs(cfgdir)}𝍁')]), create_ok=True)

    note = ''
    if cmd == 'exec':
        if arg is None and sys.stdin.isatty(): raise CliError('no code provided: pass CODE or pipe stdin')
        code = sys.stdin.read() if arg in (None, '-') else arg
        if m := _CONT_RE.match(code.strip()):
            with _locked_state(spath) as state: res = _cont_page(state.setdefault('pages', {}), maxout, m[1])
            return _emit(res, outdir)
        err, note = _check_cell(code, quiet)
        if err: return _emit(dict(isError=True, content=[dict(type='text', text=err)]), outdir)
        kw = dict(code=code)
    elif cmd == 'create': kw = dict(kernel=arg or 'py', **({} if autoclose else dict(autoclose=False)))
    elif cmd == 'use':
        if not arg: raise CliError('use requires a kernel ID or prefix')
        kw = dict(kernel=arg)
    else: kw = dict(kernel=arg) if arg else {}

    try: res = asyncio.run(_call_gateway(_TOOLS.get(cmd, str(cmd)), kw, host, cfgdir, quiet, agent, cull_idle, spath))
    except (ValueError, RuntimeError) as e: raise CliError(str(e)) from None
    return cap_and_emit(res, note, create_ok=(cmd == 'list'))
