"""Delimiter-framed stream-protocol frontend on stdin/stdout for token-reading CLI clients.

The `clikernel` command connects a text-stream client to one `jupygate` kernel using a per-process random delimiter. Input is not echoed; a `.` line acknowledges each accepted request before its result arrives, followed by the delimiter line. Multiline cells (including `%%` cell magics) start with a bare `--` line and end with the session delimiter.

Running without `--kernel` creates a Python kernel and stops it on `exit`/`quit` or EOF; passing `--kernel` attaches to an existing kernel (by ID or unique prefix) and leaves it running on exit. Ctrl-C during execution interrupts the kernel without ending the CLI process.
"""
# - order: 3
# - title: Stream protocol CLI

import asyncio, secrets, signal, string, sys, termios, threading, traceback, tty

from fastcore.script import call_parse
from .core import Gateway, default_gateway, is_uds, resolve, session_defaults

__all__ = ['main', 'serve_stream']

_ALPHANUM = string.ascii_letters + string.digits
_MULTILINE = "--"
_MARKER = "loading complete. session delimiter:"
_EXITS = ('exit', 'exit()', 'quit', 'quit()')
_PROTOCOL = """<stream-protocol>
One-line request: send the line. Each response is an acknowledgement line '.' (request accepted, not complete), the rendered output, then the session delimiter line.
Multiline request (any multi-line cell, including %% cell magics), shown indented -- send it flush-left:
    --
    <complete cell>
    {delim}
No IPython prompt, no %cpaste, no invented terminators. A blank line is an empty request, so it doubles as an idle poll. Send 'exit' to end; a fresh process is the restart.
</stream-protocol>"""


def _new_delim(): return "--" + ''.join(secrets.choice(_ALPHANUM) for _ in range(5))


def _read_block(stdin, delim):
    lines = []
    for line in stdin:
        if line.rstrip("\n") == delim: return "".join(lines), None
        lines.append(line)
    return "", f"missing block terminator: {delim}"


def _fmt_error(tag, text):
    nl = '' if text.endswith('\n') else '\n'
    return f"<{tag}>\n{text}{nl}</{tag}>"


def _response(line, stdin, delim, execute):
    line = line.rstrip("\n")
    if line == delim: return _fmt_error("protocol-error", "no multiline request is open: start one with a bare `--` line"), False
    if line == _MULTILINE:
        code, err = _read_block(stdin, delim)
        if err: return _fmt_error("protocol-error", err), False
    elif line.startswith('%%'):
        return _fmt_error("protocol-error",
            f"a %% cell magic needs a multiline request; send it as (flush-left):\n    --\n    {line}\n    <rest of cell>\n    {delim}"), False
    else: code = line
    print(".", flush=True)
    try: return execute(code), True
    except BaseException: return _fmt_error("internal-error", traceback.format_exc()), True


def _write_response(delim, body=None):
    if body: print(body, end='' if body.endswith('\n') else '\n', flush=True)
    print(delim, flush=True)


def _next_line(stdin):
    while True:
        try: return stdin.readline()
        except KeyboardInterrupt:
            if stdin.isatty(): raise


def _tty_clear(stream, idx, mask, cc=None):
    if not stream.isatty(): return None
    fd = stream.fileno()
    attrs = termios.tcgetattr(fd)
    new_attrs = attrs[:]
    new_attrs[idx] &= ~mask
    if cc:
        new_attrs[6] = attrs[6][:]
        for k, v in cc.items(): new_attrs[6][k] = v
    termios.tcsetattr(fd, termios.TCSADRAIN, new_attrs)
    return fd, attrs


def _restore_termios(state):
    if state: termios.tcsetattr(state[0], termios.TCSADRAIN, state[1])


@call_parse
def main(
    host:str='',   # Gateway: empty for local default, a `gateways.toml` name, or a URL
    kernel:str='', # Kernel ID or unique prefix to attach to (empty creates a temporary Python kernel)
) -> None:
    "Run the `clikernel` console script serving the stream protocol over one gateway kernel."
    signal.signal(signal.SIGINT, signal.default_int_handler)
    print("please wait, loading...", flush=True)
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    def run(coro): return asyncio.run_coroutine_threadsafe(coro, loop).result()
    async def _open():
        if not host: return await default_gateway()
        url, token, verify = resolve(host)
        return await Gateway(url, token, verify).initialize(session_defaults(local=is_uds(url))), None
    g, child = run(_open())
    info = run(g.text('use_kernel', kernel=kernel) if kernel else g.text('create', kernel='py'))
    stop = False
    def execute(code):
        nonlocal stop
        if code.strip() in _EXITS:
            stop = True
            return ''
        fut = asyncio.run_coroutine_threadsafe(g.text('exec', code=code), loop)
        while True:
            try: return fut.result()
            except KeyboardInterrupt: asyncio.run_coroutine_threadsafe(g.call('interrupt'), loop)
    try: serve_stream(execute, info=info, should_exit=lambda: stop)
    finally:
        try: run(g.aclose())
        finally:
            try:
                if child: child.stop()
            finally: loop.call_soon_threadsafe(loop.stop)


def serve_stream(
    execute,          # Callable `code -> str` returning the rendered response body
    info:str="",      # Server banner printed before the protocol instructions
    should_exit=None, # Optional zero-arg callable checked after each accepted request; truthy stops the loop
) -> None:
    "Serve delimiter-framed requests on stdin/stdout, disabling TTY echo and canonical line buffering while active."
    output_state = _tty_clear(sys.__stdout__, tty.OFLAG, termios.ONLCR)
    echo_state = _tty_clear(sys.stdin, tty.LFLAG, termios.ECHO | termios.ICANON, {termios.VMIN: 1, termios.VTIME: 0})
    delim = _new_delim()
    print(info, flush=True)
    print(_PROTOCOL.format(delim=delim), flush=True)
    print(_MARKER, flush=True)
    _write_response(delim)
    try:
        while True:
            line = _next_line(sys.stdin)
            if not line: break
            body, accepted = _response(line, sys.stdin, delim, execute)
            _write_response(delim, body)
            if accepted and should_exit and should_exit(): break
    finally:
        _restore_termios(echo_state)
        _restore_termios(output_state)
