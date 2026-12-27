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
    from .core import resolve
    saved, closed = _load(spath), {}
    for h, handle in saved.get('sessions', {}).items():
        if host and h != host: continue
        try:
            gw = _saved_gateway(saved, h, resolve(h, cfgdir))
            await gw.attach()
            await gw.aclose()
            if gw.tr.sess: raise ValueError('gateway refused session termination')
            closed[h] = handle
        except (ValueError, OSError, httpx.HTTPError) as e: print(f"Skipped {h or 'default'}: {e}", file=sys.stderr)
    with _locked_state(spath) as state:
        sessions = state.get('sessions', {})
        for h, handle in closed.items():
            if sessions.get(h) == handle: del sessions[h]
        if not sessions:
            state.clear()
            shutil.rmtree(outdir, ignore_errors=True)
        elif state.get('host') not in sessions: state.pop('host', None)
    print(f'closed {len(closed)} session(s)')
    return 0


def _saved_gateway(state, host, target):
    from .core import Gateway
    if sv := state.get('sessions', {}).get(host):
        if sv[0] != target[0]: raise ValueError('gateway URL changed; restore the original settings and run ck close or use a different --agent')
        return Gateway(*target, sess=sv[1], proto=sv[2])


async def _call_gateway(tool, kw, host, cfgdir, quiet, agent, cull_idle, spath):
    import asyncio, httpx
    from .core import Gateway, _is_local, resolve, session_defaults
    from .mcp import HOSTED, _created, _stack

    gw, opened, temporary = None, [], False
    try:
        with _locked_state(spath) as state:
            if not host and tool not in HOSTED: host = state.get('host', '')
            target = resolve(host, cfgdir)
            url = target[0]
            local = _is_local(host, url)
            if gw := _saved_gateway(state, host, target): await gw.attach()
            else:
                temporary = True
                gw = await Gateway(*target).initialize(session_defaults(cfgdir, quiet, local=local, agent=agent, cull_idle=cull_idle))
                if tool == 'exec':
                    r = await gw.call('create', kernel='py')
                    if r.get('isError'): return r
                    opened = _created(r['content'], quiet)
                if tool != 'list_kernels':
                    state.setdefault('sessions', {})[host] = [url, gw.tr.sess, gw.tr.proto]
                    temporary = False
        if tool == 'create' and local: kw = kw | dict(cwd=os.getcwd())
        res = await gw.call(tool, **kw)
        if opened and not res.get('isError'): res['content'] = _stack(opened + res['content'])
        if not res.get('isError') and tool in ('create', 'use_kernel'):
            with _locked_state(spath) as state:
                if host in (state.get('sessions') or {}): state['host'] = host
            if tool == 'create': res['content'] = _created(res['content'], quiet)
        return res
    except (KeyboardInterrupt, asyncio.CancelledError):
        if gw is not None and not temporary: await gw.cancel()
        raise
    except httpx.ConnectError:
        msg = (f'no resident jupygate gateway found at {url}; start one with `jupygate` or `jupygate service install`'
            if local and not host else f'could not connect to gateway {host or url} at {url}')
        raise RuntimeError(msg) from None
    except httpx.HTTPError as e:
        if gw is None or temporary or not isinstance(e, httpx.HTTPStatusError) or e.response.status_code != 404:
            raise RuntimeError(str(e)) from None
        with _locked_state(spath) as current:
            sessions = current.get('sessions', {})
            if sessions.get(host) == state['sessions'][host]: del sessions[host]
        raise RuntimeError(f'gateway session lost at {url}; use ck create or ck use to select a kernel') from None
    finally:
        if gw is not None:
            with suppress(Exception): await (gw if temporary else gw.tr).aclose()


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
    elif cmd == 'create': kw = dict(kernel=arg or 'py', autoclose=autoclose)
    elif cmd == 'use' and not arg: raise CliError('use requires a kernel ID or prefix')
    else: kw = dict(kernel=arg) if arg else {}

    try: res = asyncio.run(_call_gateway(_TOOLS.get(cmd, str(cmd)), kw, host, cfgdir, quiet, agent, cull_idle, spath))
    except (ValueError, RuntimeError) as e: raise CliError(str(e)) from None
    return cap_and_emit(res, note, create_ok=(cmd == 'list'))
