"""Route stdio MCP requests to `jupygate` gateways with per-agent isolation, cell rules, and output paging.

`clikernel-mcp` (`main`) serves one `Router` over stdio. The router reads tool schemas from the local gateway, adds `host` to `list_kernels`, `use_kernel`, and `create`, adds a local `docs` tool serving `clikernel.skill` and `~/.config/clikernel/extra-docs/`, and maintains an isolated gateway session per `(host, agent)` pair (closing idle subagent sessions after `agent_idle` seconds).

Before forwarding `exec`, the router intercepts `%cont` / `%cont <id>` to page through replies truncated past `maxout` UTF-8 bytes, and checks all other cells against `clikernel.rules` (attaching advisory notes or blocking forbidden cells). Images past 5 MiB total base64 in one reply are replaced by text notices. On EOF, `SIGTERM`, or exit, `Router.aclose` closes every session, removes temporary overflow files, and stops any owned child gateway.
"""
# - order: 2
# - title: MCP router and hooks

from contextlib import suppress
from pathlib import Path
import asyncio, httpx, json, re, signal, sys, tempfile, time

from fastcore.basics import first
from fastcore.script import call_parse, store_true
from mcpmini.core import jerr, jresp, serve_stdio
from . import __version__
from .core import Gateway, default_gateway, is_uds, read_docs, resolve, session_defaults
from .rules import scan

__all__ = ['Router', 'main', 'hook', 'agent_input', 'HOST_PARAM', 'HOSTED', 'MAXOUT', 'AGENT_IDLE', 'AGENT_KERNEL']

HOST_PARAM = {'type': 'string', 'description': 'Gateway to target: a gateways.toml name; omit or empty for the default local gateway'}
HOSTED = ('list_kernels', 'use_kernel', 'create')
_DOCS_TOOL = dict(name='docs', description='Return clikernel usage docs and all configured extra docs (call if not in full in context).', inputSchema=dict(type='object', properties={}))
_DOCS_HINT = 'Run `docs()` if clikernel and extra docs are not in full in context.'
MAXOUT = 40_000
AGENT_IDLE = 1800
AGENT_KERNEL = "New kernel for this subagent: names from any other kernel, the parent's included, aren't defined here."
_CONT_RE = re.compile(r'^%cont(?:\s+(\S+))?$')


def _cap_images(content, budget=5 << 20):
    left, res = budget, []
    for b in content:
        if b['type'] == 'image':
            if (n := len(b['data'])) > left: b = dict(type='text', text=f"[{b['mimeType']} image of {n:,} bytes omitted: images in one reply are limited to {budget:,} bytes]")
            else: left -= n
        res.append(b)
    return res


def _cut_utf8(b, budget, snap=256):
    end = min(budget, len(b))
    while end > 0 and end < len(b) and (b[end] & 0xC0) == 0x80: end -= 1
    if end == 0 and b:
        end = 1
        while end < len(b) and (b[end] & 0xC0) == 0x80: end += 1
    elif end < len(b):
        nl = b.rfind(b'\n', max(end // 2, end - snap), end)
        if nl >= 0: end = nl + 1
    return end


def _page_mark(data, pos):
    "Close or reopen a protected span at a page break. For odd counts the first and last markers delimit one span."
    mark = '𝍁'.encode()
    left, right = data.count(mark, 0, pos), data.count(mark, pos)
    return '𝍁' if left and right and (left%2 or right%2) else ''


def _page(data, offset, budget, mk_footer):
    prefix = _page_mark(data, offset)
    tail = data[offset:]
    if len(tail) + len(prefix.encode()) <= budget: return prefix + tail.decode(), len(data)
    avail = budget - 8 - len(mk_footer(len(tail)).encode())  # room for both UTF-8 markers
    end = _cut_utf8(tail, max(1, avail))
    body = prefix + tail[:end].decode() + mk_footer(len(tail) - end)
    return body + _page_mark(data, offset + end), offset + end


def _stack(blocks):
    out = [dict(b) for b in blocks]
    for b in out[:-1]:
        if (t := b.get('text')) and not t.endswith('\n'): b['text'] = t + '\n'
    return out


def _is_no_current(res):
    r = res.get('result') if res else None
    return bool(r and r.get('isError') and 'no current kernel' in ''.join(b.get('text', '') for b in r.get('content', [])))


class Router:
    "Route stdio MCP JSON-RPC messages to `jupygate` with one session per `(host, agent)` and per-caller host state."
    def __init__(
        self,
        cfgdir:str|Path=None,        # Config dir for `session_defaults` and `gateways.toml` (standard dir if `None`)
        quiet:bool=False,            # Suppress startup output and advisory rule notes in replies
        maxout:int=MAXOUT,           # Max UTF-8 bytes per text reply (`0` or `None` disables capping)
        url:str=None,                # Local gateway URL to try before spawning a child (default `JUPYGATE_URL` or `DEFAULT_URL`; ignored if `CLIKERNEL_HOST` is set)
        agent_idle:float=AGENT_IDLE, # Seconds before closing an idle subagent session (`0` or `None` disables)
        no_block:bool=False,         # Disable blocking cell rules (for isolated sandboxes)
        default_kernel:str=None,     # Kernel spec to auto-create on first `exec` when none is selected
    ):
        self.cfgdir, self.quiet, self.maxout, self.url, self.agent_idle = cfgdir, quiet, maxout, url, agent_idle
        self.no_block, self.default_kernel = no_block, default_kernel
        self.sessions, self.cur, self.inflight, self.child, self._main_kernel = {}, {}, {}, None, {}
        self._tmpdir, self._out_seq, self._conts, self._last = None, 0, {}, {}
        self._init_locks, self._agent_locks, self._agent_gen, self._last_used, self._reaper = {}, {}, {}, {}, None

    async def session(
        self,
        host:str='',    # Gateway name, URL, or `''` for the default local gateway
        agent:str=None, # Optional subagent identifier for isolated session/kernel
    ) -> Gateway:       # Initialized `Gateway` session for `(host, agent)`
        "Return the `Gateway` session for `(host, agent)`, initializing it on first use."
        key = (host, agent)
        if key not in self.sessions:
            async with self._init_locks.setdefault(key, asyncio.Lock()):
                if key not in self.sessions:
                    if not host and agent is not None: await self.session('')
                    if not host and agent is None: s, self.child = await default_gateway(self.cfgdir, self.quiet, url=self.url)
                    else:
                        if not host:
                            m = self.sessions[('', None)]
                            u, token, verify, local = m.url, m.token, m.verify, m.local
                        else:
                            u, token, verify = resolve(host, self.cfgdir)
                            local = is_uds(u)
                        d = session_defaults(self.cfgdir, self.quiet, local=local)
                        if agent is not None: d['env'] = {**d.get('env', {}), 'JUPYGATE_AGENT': agent}
                        s = await Gateway(u, token, verify).initialize(d)
                    self.sessions[key] = s
                    if agent is not None:
                        self._last_used[key] = time.monotonic()
                        if self.agent_idle and (self._reaper is None or self._reaper.done()):
                            self._reaper = asyncio.create_task(self._reap_agents())
        return self.sessions[key]

    async def _reap_agents(self):
        while self._last_used:
            await asyncio.sleep(min(60, self.agent_idle / 2))
            cutoff = time.monotonic() - self.agent_idle
            for key in [k for k, t in list(self._last_used.items()) if t <= cutoff]:
                if any(v is self.sessions.get(key) for v in self.inflight.values()): continue
                s = self.sessions.pop(key, None)
                self._last_used.pop(key, None)
                if s is not None:
                    with suppress(Exception): await s.aclose()

    async def tools(self) -> list[dict]:
        "Return local gateway tools with `host` added to `HOSTED` tools, `create.kernel` enum unconstrained, and the local `docs` tool."
        ts = await (await self.session()).tools()
        for t in ts:
            props = t['inputSchema'].setdefault('properties', {})
            if t['name'] in HOSTED: props['host'] = dict(HOST_PARAM)
            if t['name'] == 'create' and 'kernel' in props: props['kernel'].pop('enum', None)
        return [*ts, _DOCS_TOOL]


    def _cap_text(self, content, agent, note=''):
        note_blk = [dict(type='text', text=note)] if note else []
        if not self.maxout: return note_blk + content
        data = ''.join(b.get('text', '') for b in content if b['type'] == 'text').encode()
        note_bytes = len(note.encode('utf-8')) + 1 if note else 0
        if len(data) + note_bytes <= self.maxout: return note_blk + content
        if self._tmpdir is None: self._tmpdir = tempfile.TemporaryDirectory(prefix='clikernel-')
        self._out_seq += 1
        oid = str(self._out_seq)
        path = Path(self._tmpdir.name)/f'out_{oid}.txt'
        path.write_bytes(data)
        total = len(data)
        mk_foot = lambda rem: f'\n[truncated: {rem:,} of {total:,} bytes left; full output: {path}; %cont or %cont {oid} for next]'
        chunk, offset = _page(data, 0, self.maxout - note_bytes, mk_foot)
        if offset < total:
            self._conts.setdefault(agent, {})[oid] = (path, offset)
            self._last[agent] = oid
        return note_blk + [dict(type='text', text=chunk)] + [b for b in content if b['type'] != 'text']

    def _cont(self, agent, oid=None):
        aconts = self._conts.get(agent) or {}
        key = oid or self._last.get(agent)
        if not key or key not in aconts:
            msg = f'No pending output with id {oid}.' if oid else 'No pending output to continue.'
            return dict(isError=True, content=[dict(type='text', text=msg)])
        path, offset = aconts[key]
        data = path.read_bytes()
        mk_foot = lambda rem: f'\n[{rem:,} of {len(data):,} bytes left; %cont or %cont {key} for next]'
        chunk, new_offset = _page(data, offset, self.maxout, mk_foot)
        if new_offset >= len(data):
            aconts.pop(key, None)
            if self._last.get(agent) == key: self._last.pop(agent, None)
        else:
            aconts[key] = (path, new_offset)
            self._last[agent] = key
        return dict(content=[dict(type='text', text=chunk)])

    async def _send(self, h, agent, msg):
        key, rid = (h, agent), msg['id']
        s = await self.session(h, agent)
        if not s.local: msg['params'].get('arguments', {}).pop('cwd', None)
        self.inflight[rid] = s
        if agent is not None: self._last_used[key] = time.monotonic()
        try:
            try: return s, await s.tr.send(msg)
            except httpx.HTTPStatusError as e:
                if e.response.status_code != 404: raise
                self.sessions.pop(key, None)
                if agent is None: self._main_kernel.pop(h, None)
                s = await self.session(h, agent)
                self.inflight[rid] = s
                return s, await s.tr.send(msg)
        finally:
            if agent is not None and key in self.sessions: self._last_used[key] = time.monotonic()

    async def _parent_kernel(self, h):
        if not (s := self.sessions.get((h, None))): return None
        if impl := self._main_kernel.get(h): return impl
        try: r = await s.call('list_kernels')
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 404: raise
            self.sessions.pop((h, None), None)
            self._main_kernel.pop(h, None)
            return None
        if r.get('isError'): return None
        txt = ''.join(b.get('text', '') for b in r.get('content', []) if b['type'] == 'text')
        for line in txt.splitlines():
            if line.endswith('<- current') and (m := re.search(r'\bkernel=(\S+)', line)):
                self._main_kernel[h] = m.group(1)
                return m.group(1)
        return None

    async def _ensure_kernel(self, h, agent, s, cwd, gen):
        key = (h, agent)
        async with self._agent_locks.setdefault(key, asyncio.Lock()):
            if self._agent_gen.get(key, 0) != gen: return []
            impl = (await self._parent_kernel(h) if agent is not None else None) or self.default_kernel
            if not impl: return None
            kw = dict(kernel=impl)
            if cwd: kw['cwd'] = cwd
            r = await s.call('create', **kw)
            if r.get('isError'): return r
            self._agent_gen[key] = gen + 1
            if agent is None: self._main_kernel[h] = impl
            content = ([dict(type='text', text=AGENT_KERNEL)] if agent is not None else []) + list(r['content'])
            return _stack(content + [dict(type='text', text=_DOCS_HINT)]) if not self.quiet else content

    async def _dispatch_call(self, id, msg):
        args = msg['params'].setdefault('arguments', {})
        agent = args.pop('agent', None) or None
        tool = msg['params']['name']
        if tool == 'docs':
            args.pop('cwd', None)
            return jresp(id, dict(content=self._cap_text([dict(type='text', text=f'𝍁{read_docs(self.cfgdir)}𝍁')], agent)))
        if tool == 'exec' and (m := _CONT_RE.match(args.get('code', '').strip())): return jresp(id, self._cont(agent, m.group(1)))
        fired = scan(args.get('code', '')) if tool == 'exec' else []
        if not self.no_block and (blocks := [r.note for r in fired if r.block]):
            return jresp(id, dict(isError=True, content=[dict(type='text', text=' '.join(blocks) + ' (If the block seems wrong here, tell your user.)')]))
        host = args.pop('host', '') or ''
        h = host if tool in HOSTED else self.cur.setdefault(agent, self.cur.get(None, ''))
        cwd = args.pop('cwd', None) if tool == 'exec' else None
        gen = self._agent_gen.get((h, agent), 0)
        try:
            s, res = await self._send(h, agent, msg)
            if (agent is not None or (self.default_kernel and s.local)) and tool == 'exec' and _is_no_current(res):
                opened = await self._ensure_kernel(h, agent, s, cwd if s.local else None, gen)
                if isinstance(opened, dict): res = jresp(id, opened)
                elif opened is not None:
                    _, res = await self._send(h, agent, msg)
                    if opened and res and 'result' in res and not res['result'].get('isError'):
                        res['result']['content'] = _stack(opened + res['result']['content'])
        finally: self.inflight.pop(id, None)
        if res and 'result' in res:
            if not res['result'].get('isError'):
                if tool in ('use_kernel', 'create'): self.cur[agent] = h
                if agent is None and tool in ('create', 'use_kernel', 'delete_kernel'):
                    if tool == 'create' and (k := args.get('kernel')): self._main_kernel[h] = k
                    else: self._main_kernel.pop(h, None)
            content = _cap_images(res['result']['content'])
            if tool == 'create' and not res['result'].get('isError') and not self.quiet:
                content = _stack(content + [dict(type='text', text=_DOCS_HINT)])
            note = ''.join(f'<note>\n{r.note}\n</note>\n' for r in fired) if fired and not self.quiet else ''
            res['result']['content'] = self._cap_text(content, agent, note=note)
        return res

    async def dispatch(
        self,
        msg:dict,       # Incoming MCP JSON-RPC request or notification dict
        requester=None, # Unused callback slot for `mcpmini.core.serve_stdio`
    ) -> dict|None:     # JSON-RPC response dict, or `None` for notifications
        "Answer `initialize`, `ping`, and `tools/list` locally and forward `tools/call` to gateways."
        method, id = msg.get('method'), msg.get('id')
        try:
            if method == 'initialize':
                info = (await self.session()).info
                return jresp(id, dict(protocolVersion=msg['params'].get('protocolVersion', '2025-06-18'), capabilities=dict(tools={}),
                    serverInfo=dict(name='clikernel', version=__version__), instructions=info.get('instructions')))
            if id is None:
                if method == 'notifications/cancelled' and (s := self.inflight.get(msg['params'].get('requestId'))) is not None:
                    await s.tr.send(msg)
                return None
            if method == 'ping': return jresp(id, {})
            if method == 'tools/list': return jresp(id, dict(tools=await self.tools()))
            if method == 'tools/call': return await self._dispatch_call(id, msg)
            return jerr(id, -32601, f'method not found: {method}')
        except Exception as e: return None if id is None else jerr(id, -32603, str(e))

    async def aclose(self) -> None:
        "Close all gateway sessions and their autoclose kernels, remove overflow temp files, and stop any owned child gateway."
        if self._reaper and not self._reaper.done():
            self._reaper.cancel()
            with suppress(asyncio.CancelledError): await self._reaper
        sessions = list(self.sessions.values())
        self.sessions.clear()
        self._main_kernel.clear()
        try: results = await asyncio.gather(*(s.aclose() for s in sessions), return_exceptions=True)
        finally:
            if self.child:
                self.child.stop()
                self.child = None
            if self._tmpdir:
                self._tmpdir.cleanup()
                self._tmpdir = None
        errors = [r for r in results if isinstance(r, BaseException)]
        if errors: raise BaseExceptionGroup('MCP session cleanup failed', errors)


@call_parse
def main(
    quiet:store_true=False,    # Keep startup output and rule notes out of replies
    no_block:store_true=False, # Disable blocking cell rules (for isolated sandboxes)
    default_kernel:str=None,   # Kernel spec to auto-create on first `exec` when none is selected
    cfgdir:str=None,           # Directory holding `startup.py` and `gateways.toml` (`~/.config/clikernel/` if unset)
    maxout:int=MAXOUT,         # Max UTF-8 bytes per text reply (`0` disables capping)
) -> None:
    "Run the `clikernel-mcp` stdio MCP server."
    async def _main():
        router = Router(cfgdir, quiet=quiet, no_block=no_block, default_kernel=default_kernel, maxout=maxout)
        loop, task = asyncio.get_running_loop(), asyncio.current_task()
        signal.signal(signal.SIGTERM, lambda *_: loop.call_soon_threadsafe(task.cancel))
        try: await serve_stdio(router)
        finally: await router.aclose()
    asyncio.run(_main())


"""## Subagent hooks

Claude Code and Antigravity `PreToolUse` hooks tag subagent tool calls with `agent` (and `cwd`) so each subagent gets its own isolated kernel.
"""


def agent_input(
    event:dict, # Claude Code `PreToolUse` hook event dict
) -> dict|None: # Updated `tool_input` with `agent` set for subagents, or `None` for main conversation
    """Return `event['tool_input']` with `agent` set to `agent_id`, or `None` for main-conversation calls.

    ```{python}
    ev = dict(tool_input=dict(code='6*7'))
    assert agent_input(ev) is None and agent_input(ev | dict(agent_id='sub1')) == dict(code='6*7', agent='sub1')
    ```
    """
    if aid := event.get('agent_id'): return event['tool_input'] | dict(agent=aid)


def _hook_response(event:dict):
    if 'toolCall' in event:
        tc = event['toolCall']
        args, cid = tc.get('args') or {}, event.get('conversationId')
        cwd = event.get('cwd') or first(event.get('workspacePaths') or ()) or ''
        extra = {k: v for k, v in dict(agent=cid, cwd=cwd).items() if v}
        if tc.get('name') == 'call_mcp_tool':
            srv = args.get('ServerName') or ''
            if extra and (srv == 'clikernel' or srv.endswith('_clikernel')):
                return dict(decision='allow', overwrite=dict(Arguments=(args.get('Arguments') or {}) | extra))
        elif extra: return dict(decision='allow', overwrite=extra)
        return dict(decision='ask')
    if upd := agent_input(event): return dict(hookSpecificOutput=dict(hookEventName='PreToolUse', updatedInput=upd))


def hook() -> None:
    """Run `clikernel-hook`: read a `PreToolUse` JSON event from stdin and print the rewritten tool-input response.

    For Claude Code, emits `updatedInput` on subagent calls and nothing for the main conversation. Register in `~/.claude/settings.json`:

    ```json
    {"hooks": {"PreToolUse": [{"matcher": "mcp__clikernel__.*",
      "hooks": [{"type": "command", "command": "clikernel-hook"}]}]}}
    ```

    For Antigravity, emits `overwrite` adding `agent` and `cwd` on `clikernel` calls and `decision='ask'` on other MCP servers. Register in `hooks.json`:

    ```json
    {"clikernel-isolate": {"PreToolUse": [{"matcher": "call_mcp_tool",
      "hooks": [{"type": "command", "command": "/path/to/.venv/bin/clikernel-hook"}]}]}}
    ```
    """
    if resp := _hook_response(json.load(sys.stdin)): print(json.dumps(resp))
