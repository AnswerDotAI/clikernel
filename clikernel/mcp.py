"""Route stdio MCP requests to `jupygate` gateways with per-agent isolation, cell rules, and output paging.

`clikernel-mcp` (`main`) serves one `Router` over stdio. The router reads tool schemas from the local gateway, adds `host` to `list_kernels`, `use_kernel`, and `create`, adds a local `docs` tool serving `clikernel.skill` and `~/.config/clikernel/extra-docs/`, and maintains an isolated gateway session per `(host, agent)` pair (closing idle subagent sessions after `agent_idle` seconds).

Before forwarding `exec`, the router intercepts `%cont` / `%cont <id>` to page through replies truncated past `maxout` UTF-8 bytes, and checks all other cells against `clikernel.rules` (attaching advisory notes or blocking forbidden cells). Images past 5 MiB total base64 in one reply are replaced by text notices. On EOF, `SIGTERM`, or exit, `Router.aclose` closes every session, removes temporary overflow files, and stops any owned child gateway.
"""
# - order: 2
# - title: MCP router and hooks

from collections import defaultdict
from contextlib import asynccontextmanager, suppress
from pathlib import Path
import asyncio, httpx, json, re, secrets, signal, sys, tempfile, time

from fastcore.basics import first
from fastcore.script import call_parse, store_true
from mcpmini.core import MCPServer, jerr, jresp, serve_stdio
from .core import Gateway, default_gateway, read_docs, session_defaults, _identity
from .rules import scan

__all__ = ['Router', 'main', 'hook', 'agent_input', 'HOST_PARAM', 'HOSTED', 'MAXOUT', 'AGENT_IDLE', 'AGENT_KERNEL']

HOST_PARAM = {'type': 'string', 'description': 'Gateway to target: a gateways.toml name; omit or empty for the default local gateway'}
HOSTED = ('list_kernels', 'use_kernel', 'create')
_DOCS_TOOL = dict(name='docs', description='Return clikernel usage docs and all configured extra docs (call if not in full in context).', inputSchema=dict(type='object', properties={}))
_DOCS_HINT = 'If the full clikernel and extra docs are not in context, call the `docs` MCP tool or run `ck docs`.'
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


def _created(content, quiet, *, auto=False):
    if not quiet: content = [*content, dict(type='text', text=_DOCS_HINT)]
    if auto: return [dict(type='text', text=AGENT_KERNEL), *content]
    return content if quiet else _stack(content)


def _register(pages, key, path, offset):
    pages.setdefault('conts', {})[key] = [str(path), offset]
    pages['last'] = key

class Pager:
    "Cap one reply or advance a saved cursor. Enter the caller's page store only for the cursor operation."
    def __init__(self, pages, maxout, outdir, next_id=lambda: secrets.token_hex(4)):
        self.pages, self.maxout, self.outdir, self.next_id = pages, maxout, outdir, next_id

    async def cap(self, content, note=''):
        content = _cap_images(content)
        note_blk = [dict(type='text', text=note)] if note else []
        if not self.maxout: return note_blk + content
        data = ''.join(b.get('text', '') for b in content if b['type'] == 'text').encode()
        note_bytes = len(note.encode('utf-8')) + 1 if note else 0
        if len(data) + note_bytes <= self.maxout: return note_blk + content
        d, oid = Path(self.outdir()), self.next_id()
        d.mkdir(parents=True, exist_ok=True)
        path = d/f'out_{oid}.txt'
        path.write_bytes(data)
        mk_foot = lambda rem: f'\n[truncated: {rem:,} of {len(data):,} bytes left; full output: {path}; %cont or %cont {oid} for next]'
        chunk, offset = _page(data, 0, self.maxout - note_bytes, mk_foot)
        if offset < len(data):
            async with self.pages as pages: _register(pages, oid, path, offset)
        return note_blk + [dict(type='text', text=chunk)] + [b for b in content if b['type'] != 'text']

    async def advance(self, oid):
        async with self.pages as pages:
            conts = pages.get('conts', {})
            key = oid or pages.get('last')
            if key not in conts:
                msg = f'No pending output with id {oid}.' if oid else 'No pending output to continue.'
                return dict(isError=True, content=[dict(type='text', text=msg)])
            path, offset = conts.pop(key)
            if pages.get('last') == key: del pages['last']
            if not conts: pages.clear()
            path = Path(path)
            if not path.exists(): return dict(isError=True, content=[dict(type='text', text=f'Overflow file missing: {path}')])
            data = path.read_bytes()
            mk_foot = lambda rem: f'\n[{rem:,} of {len(data):,} bytes left; %cont or %cont {key} for next]'
            chunk, offset = _page(data, offset, self.maxout or len(data) + 16, mk_foot)
            if offset < len(data): _register(pages, key, path, offset)
            return dict(content=[dict(type='text', text=chunk)])


async def local_call(tool, args, cfgdir, quiet, pager):
    "Return a local tool result or a note for the forwarded reply."
    if tool == 'docs': return dict(content=await pager.cap([dict(type='text', text=f'𝍁{read_docs(cfgdir)}𝍁')])), ''
    if tool != 'exec': return None, ''
    code = args.get('code', '')
    if m := _CONT_RE.match(code.strip()): return await pager.advance(m[1]), ''
    fired = scan(code)
    if blocks := [r.note for r in fired if r.block]:
        msg = ' '.join(blocks) + ' (If the block seems wrong here, tell your user.)'
        return dict(isError=True, content=[dict(type='text', text=msg)]), ''
    return None, '' if quiet else ''.join(f'<note>\n{r.note}\n</note>\n' for r in fired)


class Router:
    "Route stdio MCP JSON-RPC messages to `jupygate` with one session per `(host, agent)` and per-caller host state."
    def __init__(
        self,
        cfgdir:str|Path=None,        # Config dir for `session_defaults` and `gateways.toml` (standard dir if `None`)
        quiet:bool=False,            # Suppress startup output and advisory rule notes in replies
        maxout:int=MAXOUT,           # Max UTF-8 bytes per text reply (`0` or `None` disables capping)
        url:str=None,                # Local gateway URL to try before spawning a child (default `JUPYGATE_URL` or `DEFAULT_URL`; ignored if `CLIKERNEL_HOST` is set)
        agent_idle:float=AGENT_IDLE, # Seconds before closing an idle subagent session (`0` or `None` disables)
    ):
        self.cfgdir, self.quiet, self.maxout, self.url, self.agent_idle = cfgdir, quiet, maxout, url, agent_idle
        self.sessions, self.cur, self.inflight, self.child = {}, {}, {}, None
        self._tmpdir, self._out_seq, self._pages = None, 0, defaultdict(dict)
        self._locks, self._reaper = defaultdict(asyncio.Lock), None
        self._local = MCPServer(**_identity())

    async def session(
        self,
        host:str='',    # Gateway name, URL, or `''` for the default local gateway
        agent:str=None, # Optional subagent identifier for isolated session/kernel
    ) -> Gateway:       # Initialized `Gateway` session for `(host, agent)`
        "Return the `Gateway` session for `(host, agent)`, initializing it on first use."
        key = host, agent
        async with self._locks[key]:
            if key in self.sessions: return self.sessions[key]
            if not host and agent is None:
                if self.child and self.child.proc.poll() is None:
                    s = await Gateway(self.child.url).initialize(session_defaults(self.cfgdir, self.quiet))
                else: s, self.child = await default_gateway(self.cfgdir, self.quiet, url=self.url)
            else:
                if host:
                    s = Gateway.for_host(host, self.cfgdir)
                    local = s.local
                else:
                    parent = await self.session()
                    s, local = Gateway(parent.url, parent.token, parent.verify), parent.local
                await s.initialize(session_defaults(self.cfgdir, self.quiet, local=local, agent=agent))
            self.sessions[key] = s
            if agent is not None:
                s.last_used = time.monotonic()
                if self.agent_idle and (self._reaper is None or self._reaper.done()):
                    self._reaper = asyncio.create_task(self._reap_agents())
            return s

    def _remove_session(self, key):
        del self.sessions[key]
        agent = key[1]
        if agent is not None and not any(a == agent for _,a in self.sessions): self._pages.pop(agent, None)

    @asynccontextmanager
    async def _agent_pages(self, agent):
        "Look up the current store when paging: a retry can replace the last session."
        yield self._pages[agent]

    async def _reap_agents(self):
        while agents := [key for key in self.sessions if key[1] is not None]:
            await asyncio.sleep(min(60, self.agent_idle / 2))
            cutoff = time.monotonic() - self.agent_idle
            for key in agents:
                s = self.sessions.get(key)
                if s is None or s.last_used > cutoff or s in self.inflight.values(): continue
                self._remove_session(key)
                with suppress(Exception): await s.aclose()

    async def tools(self) -> list[dict]:
        "Return local gateway tools with `host` added to `HOSTED` tools, `create.kernel` enum unconstrained, and the local `docs` tool."
        _, ts = await self._send(('', None))
        for t in ts:
            props = t['inputSchema'].setdefault('properties', {})
            if t['name'] in HOSTED: props['host'] = dict(HOST_PARAM)
            if t['name'] == 'create' and 'kernel' in props: props['kernel'].pop('enum', None)
        return [*ts, _DOCS_TOOL]


    def _outdir(self):
        if self._tmpdir is None: self._tmpdir = tempfile.TemporaryDirectory(prefix='clikernel-')
        return self._tmpdir.name

    def _next_oid(self):
        self._out_seq += 1
        return str(self._out_seq)

    async def _discard(self, key, s):
        if self.sessions.get(key) is s: self._remove_session(key)
        with suppress(Exception): await s.detach()

    async def _send(self, key, msg=None):
        for retry in (False, True):
            s = await self.session(*key)
            try:
                if msg is None: return s, await s.tools()
                self.inflight[msg['id']] = s
                if not s.local: msg['params']['arguments'].pop('cwd', None)
                return s, await s.tr.send(msg)
            except httpx.HTTPStatusError as e:
                if e.response.status_code != 404: raise
                await self._discard(key, s)
                if retry: raise
            finally:
                if key[1] is not None: s.last_used = time.monotonic()

    async def _current_kernel(self, key):
        if not (s := self.sessions.get(key)): return
        try: return await s.current_kernel()
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 404: raise
            await self._discard(key, s)

    async def _forward(self, key, msg, cwd):
        host, agent = key
        s, res = await self._send(key, msg)
        if agent is None or msg['params']['name'] != 'exec' or not res: return res
        if not res.get('result', {}).get('_meta', {}).get('no_current_kernel'): return res
        opened = []
        async with self._locks[key]:
            if not await self._current_kernel(key):
                impl = await self._current_kernel((host, None))
                if not impl or self.sessions.get(key) is not s: return res
                args = dict(cwd=cwd) if cwd and s.local else {}
                r = await s.call('create', kernel=impl, **args)
                if r.get('isError'): return jresp(msg['id'], r)
                opened = _created(r['content'], self.quiet, auto=True)
        _, res = await self._send(key, msg)
        if opened and res and (result := res.get('result')) and not result.get('isError'):
            result['content'] = _stack(opened + result['content'])
        return res

    async def _dispatch_call(self, msg):
        id, params = msg['id'], msg['params']
        tool, args = params['name'], params.setdefault('arguments', {})
        agent = args.pop('agent', None) or None
        pager = Pager(self._agent_pages(agent), self.maxout, self._outdir, self._next_oid)
        local, note = await local_call(tool, args, self.cfgdir, self.quiet, pager)
        if local is not None: return jresp(id, local)
        cwd = args.pop('cwd', None) if tool == 'exec' else None
        host = args.pop('host', '') or ''
        if tool not in HOSTED: host = self.cur.setdefault(agent, self.cur.get(None, ''))
        try: res = await self._forward((host, agent), msg, cwd)
        finally: self.inflight.pop(id, None)
        if not res or 'result' not in res: return res
        result = res['result']
        if not result.get('isError') and tool in ('use_kernel', 'create'):
            self.cur[agent] = host
            if tool == 'create': result['content'] = _created(result['content'], self.quiet)
        result['content'] = await pager.cap(result['content'], note)
        return res

    async def dispatch(
        self,
        msg:dict,       # Incoming MCP JSON-RPC request or notification dict
        requester=None, # Callback supplied by `mcpmini.core.serve_stdio`
    ) -> dict|None:     # JSON-RPC response dict, or `None` for notifications
        "Answer `initialize`, `ping`, and `tools/list` locally and forward `tools/call` to gateways."
        method, id = msg.get('method'), msg.get('id')
        try:
            if id is None:
                if method == 'notifications/cancelled' and (s := self.inflight.get(msg['params'].get('requestId'))) is not None:
                    await s.tr.send(msg)
                return None
            if method == 'tools/list': return jresp(id, dict(tools=await self.tools()))
            if method == 'tools/call': return await self._dispatch_call(msg)
            if method == 'initialize': self._local.instructions = (await self.session()).info.get('instructions')
            return await self._local.dispatch(msg, requester)
        except Exception as e: return None if id is None else jerr(id, -32603, str(e))

    async def aclose(self) -> None:
        "Close all gateway sessions and their autoclose kernels, remove overflow temp files, and stop any owned child gateway."
        if self._reaper and not self._reaper.done():
            self._reaper.cancel()
            with suppress(asyncio.CancelledError): await self._reaper
        sessions = list(self.sessions.values())
        self.sessions.clear()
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
    quiet:store_true=False, # Keep startup output and rule notes out of replies
    cfgdir:str=None,        # Directory holding `startup.py` and `gateways.toml` (`~/.config/clikernel/` if unset)
    maxout:int=MAXOUT,      # Max UTF-8 bytes per text reply (`0` disables capping)
) -> None:
    "Run the `clikernel-mcp` stdio MCP server."
    async def _main():
        router = Router(cfgdir, quiet=quiet, maxout=maxout)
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
