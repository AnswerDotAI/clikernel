import asyncio, json, os, re, shutil, subprocess, sys, tempfile
from importlib.util import find_spec
from io import StringIO
from itertools import count
from pathlib import Path

import httpx, httpx2, pytest
from fastcore.utils import modified_env
from jupyasyncclient import start_gateway
from mcpmini.core import jreq, jtool

from clikernel.cli import _MARKER, _read_block, _response
from clikernel.core import DEFAULT_URL, Gateway, boot_calls, default_gateway, read_docs, resolve, session_defaults
from clikernel.mcp import HOSTED, MAXOUT, Router, _cap_images, _hook_response, _page, agent_input
from clikernel.rules import RULES, scan


def _fires(src, name): return any(r.name == name for r in scan(src))
def _txt(r): return ''.join(c.get('text', '') for c in r['content'] if c['type'] == 'text')


def test_rules():
    assert scan('def broken(') == []
    assert [r.name for r in RULES if r.block] == ['shell_escape', 'sys_path']

    hit_read = ("Path('core.py').read_text()", "open('notes.txt').read()", "(d/'core.py').read_text()",
        "print(Path('a.py').read_text())", "%nbrun ab12\nPath('f.py').read_text()")
    quiet_read = ('lnhashview_file(p)', 'p.read_text()', 'open(p).read()', "Path('trace.jsonl').read_text()",
        "open(d/'rows.csv').read()", "yaml.safe_load(Path('wf.yaml').read_text())", "src = Path('a.py').read_text()")
    assert all(_fires(s, 'read_file') for s in hit_read) and not any(_fires(s, 'read_file') for s in quiet_read)

    big = 'x = 1\n' * 9
    assert _fires(f'file_replace_lines(p, new_content={big!r})', 'big_replace')
    assert _fires(f'cell_replace_lines(cid, new_content={big!r})', 'big_replace')
    assert not _fires("file_replace_lines(p, new_content='x = 1')", 'big_replace')

    assert _fires("cell_str_replace('ab12', 'a', 'b', fname=p)", 'cell_str_replace')
    batch = ("cell_str_replace(['ab12','cd34'], 'a', 'b')", "cell_str_replace('all', 'a', 'b')", "cell_str_replace(cids, 'a', 'b')")
    assert not any(_fires(s, 'cell_str_replace') for s in batch)

    assert _fires('s = """a\\nb"""', 'rawstr')
    assert not _fires('s = r"""a\\nb"""', 'rawstr') and not _fires('s = """plain"""', 'rawstr')
    assert _fires('addr = lnhash(3, line)', 'hashcalc') and _fires('line_hash(s)', 'hashcalc')

    qualified = "('f:1|aa|', 'a', 'a longer replacement line here')"
    assert _fires(f'file_exhash({qualified})', 'tuple_payload')
    assert not _fires(f"file_exhash(('f:1|aa|', 'd'), {qualified})", 'tuple_payload')
    hit_tp = ("file_exhash(p, (a, 'c', 'a longer replacement line here'))", 'file_exhash(p, (a, "a", "it\'s"))',
        "cell_exhash(p, cid, (a, 'i', 'x = \\\\n'))", "exhash(t, [(a, 'c', 'a longer replacement line here')])")
    quiet_tp = ("file_exhash(p, (a, 'c', 'metric'))", "file_exhash(p, (a, 's', 'longer than twenty chars ok'))",
        "file_exhash(p, (a, 'c', body))", "file_exhash(p, (a, 'd'), (b, 'c', 'a longer replacement line here'))")
    assert all(_fires(s, 'tuple_payload') for s in hit_tp) and not any(_fires(s, 'tuple_payload') for s in quiet_tp)

    assert _fires(r"file_exhash(p, ('1|aa|', 's', 'x', r'a\nb'))", 's_newline')
    assert not _fires(r"file_exhash(p, ('1|aa|', 's', 'x', 'a\nb'))", 's_newline')
    assert not _fires(r"file_exhash(p, ('1|aa|', 's', r'x\n', 'y'))", 's_newline')
    assert _fires(f"file_exhash(p, ('1|aa|', 's', 'x', {'y'*121!r}))", 's_long')
    assert not _fires(f"file_exhash(p, ('1|aa|', 's', 'x', {'y'*120!r}))", 's_long')

    assert _fires("'\\n'.join(lnhashview_file(p))", 'postproc')
    assert _fires("rg('x', p).splitlines()[:5]", 'postproc')
    assert not _fires('lnhashview_file(p)', 'postproc')
    assert _fires("get_ipython().run_line_magic('nbrun', 'abc')", 'run_magic') and not _fires('%nbrun abc', 'run_magic')

    shells = ('import subprocess', "os.system('ls')", "os.popen('ls')", 'import subprocess.x', 'from subprocess.x import y')
    assert all(_fires(s, 'shell_escape') for s in shells)
    assert not _fires('!5', 'shell_escape') and not _fires("io.popen('ls')", 'shell_escape')
    assert _fires("sys.path.insert(0, 'x')", 'sys_path') and _fires("sys.path.append('x')", 'sys_path')


def test_framing_paging_and_hooks():
    assert _read_block(StringIO('x = 21\nx*2\n--demo\nnext\n'), '--demo') == ('x = 21\nx*2\n', None)
    src, err = _read_block(StringIO('x = 21\n'), '--demo')
    assert src == '' and 'missing block terminator' in err
    assert _response('21*2', StringIO(), '--demo', lambda c: str(eval(c))) == ('42', True)
    body, ok = _response('%%time', StringIO(), '--demo', eval)
    assert not ok and 'a %% cell magic needs a multiline request' in body

    imgs = [dict(type='image', mimeType='image/png', data='x'*n) for n in (3, 2, 1)]
    assert [b['type'] for b in _cap_images(imgs, budget=4)] == ['image', 'text', 'image']

    sample = ('start\n𝍁' + 'café line\n'*12 + '𝍁\nend').encode()
    chunks, off = [], 0
    while off < len(sample):
        ch, off = _page(sample, off, 70, lambda rem: f'\n[{rem} left]')
        assert len(ch.encode()) <= 70 and ch.count('𝍁')==2
        chunks.append(ch)
    assert len(chunks)>2 and chunks[0].startswith('start\n𝍁') and chunks[-1].endswith('𝍁\nend')
    assert all(c.endswith(' left]𝍁') for c in chunks[:-1]) and all(c.startswith('𝍁') for c in chunks[1:])
    joined = ''.join(re.sub(r'\n\[\d+ left\]𝍁$', '', c if i==0 else c[1:]) for i,c in enumerate(chunks))
    assert joined == sample.decode()

    ev = dict(hook_event_name='PreToolUse', tool_name='mcp__clikernel__exec', tool_input=dict(code='6*7'))
    assert agent_input(ev) is None and _hook_response(ev) is None
    assert agent_input(ev | dict(agent_id='sub1')) == dict(code='6*7', agent='sub1')
    assert _hook_response(ev | dict(agent_id='sub1'))['hookSpecificOutput']['updatedInput'] == dict(code='6*7', agent='sub1')
    agy = dict(conversationId='conv1', toolCall=dict(name='call_mcp_tool',
        args=dict(ServerName='aai-coding_clikernel', ToolName='exec', Arguments=dict(code='6*7'))))
    assert _hook_response(agy) == dict(decision='allow', overwrite=dict(Arguments=dict(code='6*7', agent='conv1')))
    assert _hook_response(agy | dict(cwd='/proj', workspacePaths=['/other'])) == dict(
        decision='allow', overwrite=dict(Arguments=dict(code='6*7', agent='conv1', cwd='/proj')))
    assert _hook_response(agy | dict(cwd='', workspacePaths=['/ws'])) == dict(
        decision='allow', overwrite=dict(Arguments=dict(code='6*7', agent='conv1', cwd='/ws')))
    other = dict(conversationId='conv1', cwd='/proj', toolCall=dict(name='call_mcp_tool',
        args=dict(ServerName='other_mcp', ToolName='ping', Arguments={})))
    assert _hook_response(other) == dict(decision='ask')


def test_config_and_gateway():
    async def _run():
        with tempfile.TemporaryDirectory() as td, start_gateway() as g:
            cfgd = Path(td)
            (cfgd/'session').write_text('T\n')
            (cfgd/'gateways.toml').write_text(f'[gateways.solveit]\nurl = "https://s.example.com/rusty"\ntoken_file = "{cfgd/"session"}"\nverify = false\n[gateways.bad]\nurl = "https://x"\ntoken = "a"\ntoken_env = "B"\n')
            (cfgd/'startup.py').write_text('base = 42\nprint("ready, file", __file__.rsplit("/", 1)[-1])\n')

            (cfgd/'extra-docs').mkdir()
            (cfgd/'extra-docs'/'note.md').write_text('hello\n')
            (cfgd/'extra-docs'/'guide.py').write_text('"""Guide body."""\nx = 1\n')
            docs_txt = read_docs(cfgd)
            assert docs_txt.startswith('# clikernel\n\n') and '# guide.py\n\nGuide body.' in docs_txt and '# note.md\n\nhello' in docs_txt
            assert boot_calls()[:2] == ('docs()', 'doc(pysk)')

            with modified_env('CLIKERNEL_HOST', 'JUPYGATE_URL'): assert resolve() == (DEFAULT_URL, os.environ.get('CLIKERNEL_TOKEN'), True)
            assert resolve('http://h:1/p') == ('http://h:1/p', os.environ.get('CLIKERNEL_TOKEN'), True)
            assert resolve('solveit', cfgd) == ('https://s.example.com/rusty', 'T', False)
            with pytest.raises(ValueError, match='gateways.toml'): resolve('nope', cfgd)
            with pytest.raises(ValueError, match='choose one of'): resolve('bad', cfgd)

            d = session_defaults(cfgd)
            assert 'ready, file' in d['startup'] and 'cwd' in d and 'env' in d
            with modified_env(CLAUDE_CODE_SESSION_ID='s1', CODEX_THREAD_ID='t1'): remote = session_defaults(cfgd, local=False)
            assert remote['env'] == {'CLAUDE_CODE_SESSION_ID': 's1', 'CODEX_THREAD_ID': 't1'} and 'cwd' not in remote

            gw2 = None
            try:
                with modified_env(CLIK_DEMO='via-defaults'):
                    gw = await Gateway(g.url).initialize(session_defaults(cfgd))
                    assert 'protocolVersion' in gw.info and gw.info.get('jupygate')
                    banner = await gw.text('create', kernel='py')
                    kid = re.search(r'created kernel (\w+)', banner).group(1)
                    assert 'ready, file startup.py' in banner and 'doc(pysk)' in banner
                    assert await gw.text('exec', code="import os; bool(os.environ.get('EDIT_JOURNAL'))") == 'True'
                    out = await gw.text('exec', code='base\nfor i in range(3): i*10\nbase+1')
                    assert re.findall(r'\d+', out) == ['42', '43']
                    assert await gw.text('exec', code="import os; os.environ['CLIK_DEMO']") == 'via-defaults'
                    assert await gw.text('exec', code='%%bash\necho hi') == 'hi\n'
                    if find_spec('pandas'):
                        out = await gw.text('exec', code="import pandas as pd\npd.DataFrame(dict(a=range(1000), b='x'*60))")
                        assert out.startswith(f"a,b\n0,{'x'*50}…\n") and '\n…990 rows elided…\n995,' in out
                        out = await gw.text('exec', code="pd.DataFrame([['', None]*11])")
                        assert out.startswith('…2 columns elided after the first 10…\n') and '\n,NaN,' in out
                        out = await gw.text('exec', code="df = pd.DataFrame(dict(a=[3,4,5]))\ndf.rename_axis('row')")
                        assert out.startswith('row,a\n0,3\n')
                        out = await gw.text('exec', code="pd.options.display.max_rows = pd.options.display.max_columns = 1\ndf.index = range(7,10)\ndf.assign(b=0)")
                        assert ',a\n7,3\n' in out and '2 rows elided' in out and '8,4' not in out
                    doc_out = await gw.text('exec', code='from pyskills.core import doc\ndoc(doc)')
                    assert doc_out.startswith('𝍁') and doc_out.endswith('𝍁')
                    assert not (await gw.text('exec', code="print('plain')")).startswith('𝍁')

                    ephem = re.search(r'kernel (\w+)', await gw.text('create', kernel='py')).group(1)
                    kept = re.search(r'kernel (\w+)', await gw.text('create', kernel='py', autoclose=False)).group(1)
                    gw2 = await Gateway(g.url).initialize(session_defaults(cfgd))
                    assert kid[:8] in await gw2.text('use_kernel', kernel=kid[:8])
                    assert await gw2.text('exec', code='base') == '42'
                    await gw.aclose()
                    listing = await gw2.text('list_kernels')
                    assert kid not in listing and ephem not in listing and kept in listing

                    assert 'created kernel' in await gw2.text('create', kernel='py')
                    await gw2.text('exec', code='y = 5')
                    res = await gw2.text('restart')
                    assert res.startswith('restarted kernel ') and 'ready' in res
                    assert await gw2.text('exec', code='base') == '42' and 'NameError' in await gw2.text('exec', code='y')

                    gwq = await Gateway(g.url).initialize(session_defaults(cfgd, quiet=True))
                    try:
                        qb = await gwq.text('create', kernel='py')
                        assert 'created kernel' in qb and 'ready' not in qb and await gwq.text('exec', code='base') == '42'
                    finally: await gwq.aclose()

                    with modified_env(CLIKERNEL_HOST=g.url):
                        gf, child = await default_gateway(cfgd)
                        try:
                            assert child is None and gf.url == g.url
                            await gf.text('create', kernel='py')
                            assert await gf.text('exec', code="import os; os.environ.get('CLIK_DEMO', 'absent')") == 'absent'
                        finally: await gf.aclose()
                    with modified_env(CLIKERNEL_HOST='http://127.0.0.1:1'):
                        with pytest.raises(httpx.ConnectError): await default_gateway(cfgd)
                    with modified_env('CLIKERNEL_HOST'):
                        router = Router(cfgd, url='http://127.0.0.1:1')
                        go = await router.session()
                        try:
                            assert router.child is not None and go.url == router.child.url
                            assert 'ready' in await go.text('create', kernel='py')
                            assert await go.text('exec', code="import os; os.environ['CLIK_DEMO']") == 'via-defaults'
                            httpx.delete(f'{go.url}/mcp', headers={'Mcp-Session-Id': go.tr.sess}).raise_for_status()
                            assert 'result' in await router.dispatch(jreq('tools/list', 1))
                            assert (await router.session()).url == go.url
                        finally: await router.aclose()
            finally:
                if gw2: await gw2.aclose()
    asyncio.run(_run())


_ALT_AUTH = {'Authorization': 'Bearer test'}
def test_router_and_stream_cli():
    async def _run():
        with tempfile.TemporaryDirectory() as td, start_gateway() as g, start_gateway(token='test') as g2:
            cfgd = Path(td)
            (cfgd/'startup.py').write_text('base = 42; print("ready")\n')
            (cfgd/'extra-docs').mkdir()
            (cfgd/'extra-docs'/'guide.py').write_text('"""Extra guide."""\nx = 1\n')
            (cfgd/'gateways.toml').write_text(f'[gateways.alt]\ntoken = "test"\nurl = "{g2.url}"\n')
            router = Router(cfgd, url=g.url)
            ids = count(2)
            async def call(name, **args): return (await router.dispatch(jtool(name, next(ids), **args)))['result']
            async def text(name, **args):
                r = await call(name, **args)
                assert not r.get('isError'), _txt(r)
                return _txt(r)
            try:
                byname = {t['name']: t for t in await router.tools()}
                assert all('host' in byname[n]['inputSchema']['properties'] for n in HOSTED)
                assert 'host' not in byname['exec']['inputSchema']['properties']
                assert 'enum' not in byname['create']['inputSchema']['properties']['kernel']
                assert byname['docs']['inputSchema']['properties'] == {}
                cdoc = await text('docs', agent='sub1', cwd='/tmp')
                assert cdoc.startswith('𝍁# clikernel\n\n') and cdoc.endswith('𝍁') and '# guide.py\n\nExtra guide.' in cdoc

                init = await router.dispatch(jreq('initialize', 1, protocolVersion='2025-11-25', capabilities={}, clientInfo=dict(name='t', version='0')))
                assert init['result']['serverInfo']['name'] == 'clikernel' and init['result']['protocolVersion'] == '2025-11-25'
                old = await router.dispatch(jreq('initialize', 'old', protocolVersion='2024-11-05'))
                assert old['result']['protocolVersion'] == init['result']['protocolVersion']

                created = await text('create', kernel='py')
                assert 'ready' in created and 'docs()' in created
                assert await text('exec', code='base') == '42'

                assert 'ready' in await text('create', kernel='py', host='alt')
                await text('exec', code='marker = 7')
                assert await text('exec', code='marker') == '7'
                cwd_dir = (cfgd/'proj').resolve()
                cwd_dir.mkdir()
                await text('create', kernel='py', agent='cwd-test', cwd=str(cwd_dir))
                assert await text('exec', code='import os; os.getcwd()', agent='cwd-test') == str(cwd_dir)
                await text('create', kernel='py', host='alt', agent='cwd-test', cwd='/nonexistent/local/path')
                assert await text('exec', code='import os; os.getcwd()', agent='cwd-test') != '/nonexistent/local/path'
                await text('delete_kernel', agent='cwd-test')
                await text('create', kernel='py', agent='cwd-test', cwd=str(cwd_dir))
                assert await text('exec', code='import os; os.getcwd()', agent='cwd-test') == str(cwd_dir)

                kid = re.search(r'^(\S+) .*<- current$', await text('list_kernels'), re.M).group(1)
                assert (await call('use_kernel', kernel='nonexistent')).get('isError')
                assert await text('exec', code='marker') == '7'
                await text('use_kernel', kernel=kid)
                assert 'NameError' in await text('exec', code='marker') and await text('exec', code='base') == '42'

                img_r = await call('exec', code='from PIL import Image\nImage.new("RGB", (60, 40), "red")')
                assert [b['type'] for b in img_r['content']] == ['text', 'image'] and img_r['content'][1]['mimeType'] == 'image/jpeg'

                strcell = 's = """a\\nb"""\nlen(s)'
                noted = await text('exec', code=strcell)
                assert noted.startswith('<note>') and noted.endswith('3')
                assert (await call('exec', code='import subprocess'))['isError']
                assert await text('exec', code="'subprocess' in dir()") == 'False'
                router.quiet = True
                assert await text('exec', code=strcell) == '3'
                assert (await call('exec', code='import subprocess'))['isError']
                router.quiet = False

                mixed = await text('exec', code="""from pyskills.core import doc
from re import findall
doc(doc)
findall('file[0-9]+', 'file1 and file2')
raise ValueError('stop here')""")
                _, docs, rest = mixed.split('𝍁')
                assert 'def doc(' in docs and "['file1', 'file2']" in rest and 'ValueError' in rest
                router.maxout = 350
                expected = ''.join(f'row {i:02d} café\n' for i in range(40))
                first_ch = await text('exec', code="print(''.join(f'row {i:02d} café\\n' for i in range(40)), end='')")
                assert len(first_ch.encode('utf-8')) <= 350
                m = re.search(r'full output: (\S+); %cont or %cont (\d+)', first_ch)
                saved, oid1 = Path(m.group(1)), m.group(2)
                assert saved.read_text() == expected
                doc_ch = await text('exec', code='from pyskills.core import doc; doc(doc)')
                assert len(doc_ch.encode('utf-8')) <= 350 and doc_ch.startswith('𝍁') and doc_ch.endswith(']𝍁')
                other = await call('exec', code='%cont', agent='sub-other')
                assert other.get('isError') and 'No pending output' in _txt(other)
                parts, p = [re.sub(r'\n\[truncated: .*\]$', '', first_ch)], await text('exec', code=f'%cont {oid1}')
                while re.search(r'\n\[[\d,]+ of [\d,]+ bytes left;', p):
                    assert len(p.encode('utf-8')) <= 350
                    parts.append(re.sub(r'\n\[[\d,]+ of [\d,]+ bytes left;.*\]$', '', p))
                    p = await text('exec', code='%cont')
                assert ''.join(parts + [p]) == expected
                assert 'UsageError' in _txt(await call('exec', code='%%cont\npass'))
                tmpdir, router.maxout = Path(router._tmpdir.name), MAXOUT

                await text('exec', code='x = 1')
                r1, r2 = await asyncio.gather(text('exec', code='x = 2; base + x', agent='sub1'),
                    text('exec', code='import os; print(os.environ["JUPYGATE_AGENT"], end="")', agent='sub1'))
                assert sum('New kernel for this subagent' in r and 'created kernel ' in r for r in (r1, r2)) == 1
                assert r1.endswith('44') and r2.endswith('sub1') and await text('exec', code='x') == '1'
                assert (await text('restart', agent='sub1')).startswith('restarted kernel ')
                assert await text('exec', code='import os; print(os.environ["JUPYGATE_AGENT"], end="")', agent='sub1') == 'sub1'
                await text('delete_kernel', agent='sub1')
                recreated = await text('exec', code='from pyskills.core import doc; doc(doc)', agent='sub1')
                assert recreated.startswith('New kernel for this subagent') and '𝍁' in recreated and recreated.endswith('𝍁')
                await text('delete_kernel', kernel=kid, agent='cwd-test')
                missing = await call('exec', code='1', agent='orphan')
                assert missing.get('isError') and 'no current kernel' in _txt(missing)

                idle_r = Router(cfgd, url=g.url, agent_idle=0.15)
                try:
                    await idle_r.dispatch(jtool('create', 1, kernel='py'))
                    out = _txt((await idle_r.dispatch(jtool('exec', 2, code='1 + 1', agent='ephem')))['result'])
                    ekid = re.search(r'created kernel (\w+)', out).group(1)
                    for _ in range(30):
                        if ('', 'ephem') not in idle_r.sessions: break
                        await asyncio.sleep(0.05)
                    assert ('', 'ephem') not in idle_r.sessions and ekid not in [k['id'] for k in httpx.get(f'{g.url}/api/kernels').json()]
                finally: await idle_r.aclose()

                await router.aclose()
                assert router.child is None and not tmpdir.exists()
                assert httpx.get(f'{g.url}/api/kernels').json() == [] and httpx.get(f'{g2.url}/api/kernels', headers=_ALT_AUTH).json() == []
                await _stream_cli(g, cfgd)
                _ck_cli(g, g2, cfgd)
            finally:
                await router.aclose()
    asyncio.run(_run())


async def _stream_cli(g, cfgd):
    cmd = shutil.which('clikernel')
    assert cmd
    env = os.environ | {'CLIKERNEL_HOST': g.url, 'XDG_CONFIG_HOME': str(cfgd)}
    async def read_until(stream, delim):
        end = (delim+'\n').encode()
        return (await asyncio.wait_for(stream.readuntil(end), 30)).removesuffix(end).removesuffix(b'\n').decode()
    async def ask(proc, delim, code):
        proc.stdin.write((code + '\n').encode())
        await proc.stdin.drain()
        assert (await proc.stdout.readline()).decode().rstrip('\n') == '.'
        return await read_until(proc.stdout, delim)
    async def open_cli(*args):
        p = await asyncio.create_subprocess_exec(cmd, *args, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        b = await read_until(p.stdout, _MARKER)
        return p, (await p.stdout.readline()).decode().rstrip('\n'), b
    proc, delim, banner = await open_cli()
    assert 'created kernel' in banner
    assert await ask(proc, delim, 'x = 21') == '' and await ask(proc, delim, 'x*2') == '42'
    assert 'CPU times' in await ask(proc, delim, f'--\n%%time\ny = x + 1\n{delim}')
    assert await ask(proc, delim, 'y') == '22'
    await ask(proc, delim, 'exit')
    await proc.wait()
    assert httpx2.get(f'{g.url}/api/kernels').json() == []

    ext = httpx2.post(f'{g.url}/api/kernels').json()['id']
    try:
        p2, d2, _ = await open_cli('--kernel', ext[:8])
        assert await ask(p2, d2, 'z = 99') == ''
        await ask(p2, d2, 'exit')
        await p2.wait()
        assert [k['id'] for k in httpx2.get(f'{g.url}/api/kernels').json()] == [ext]
    finally: httpx2.delete(f'{g.url}/api/kernels/{ext}')


def _ck_cli(g, g2, cfgd):
    from concurrent.futures import ThreadPoolExecutor
    def run(env, *args, stdin=None):
        cmd = [sys.executable, '-c', 'import sys; from clikernel.cmd import main; sys.exit(main())', *args]
        return subprocess.run(cmd, input=stdin, text=True, capture_output=True, env=env, timeout=30)
    with tempfile.TemporaryDirectory() as td:
        base = {k: v for k, v in os.environ.items() if not k.startswith('CLIKERNEL_') and k != 'WARMPY'}
        base |= dict(XDG_CACHE_HOME=td, XDG_RUNTIME_DIR=td, CLIKERNEL_CFGDIR=str(cfgd), JUPYGATE_URL=g.url, ANTIGRAVITY_CONVERSATION_ID='ck-a1')
        no_gw = run(base | dict(JUPYGATE_URL='http://127.0.0.1:1', WARMPY='0'), 'exec', '1')
        assert no_gw.returncode == 1 and 'no resident jupygate gateway' in no_gw.stderr
        bad_rem = run(base | dict(WARMPY='0'), 'list', '--host', 'http://127.0.0.1:1')
        assert bad_rem.returncode == 1 and 'could not connect to gateway' in bad_rem.stderr and 'service install' not in bad_rem.stderr
        try:
            r = run(base, 'docs')
            assert r.returncode == 0 and '𝍁# clikernel' in r.stdout and not list(Path(td, 'clikernel').glob('*.json'))
            assert run(base, 'list').returncode == 0 and not list(Path(td, 'clikernel').glob('*.json'))
            with ThreadPoolExecutor(2) as ex:
                p1, p2 = [f.result() for f in (ex.submit(run, base, 'exec', 'x = 21; x * 2'), ex.submit(run, base, 'exec', 'import os; os.environ["JUPYGATE_AGENT"]'))]
            assert p1.returncode == 0 and p2.returncode == 0 and len(httpx.get(f'{g.url}/api/kernels').json()) == 1
            assert sum('created kernel ' in p.stdout for p in (p1, p2)) == 1
            assert p1.stdout.rstrip().endswith('42') and p2.stdout.rstrip().endswith('ck-a1')
            r = run(base | dict(JUPYGATE_URL=g2.url, WARMPY='0'), 'close')
            assert r.returncode == 0 and 'closed 0 session(s)' in r.stdout and r.stderr
            moved = run(base | dict(JUPYGATE_URL=g2.url, CLIKERNEL_TOKEN='test', WARMPY='0'), 'exec', '6 * 7')
            assert moved.returncode == 1 and 'gateway URL changed' in moved.stderr
            assert run(base, stdin='x + 1\n').stdout.strip() == '22'
            with ThreadPoolExecutor(2) as ex:
                w1, w2 = [f.result() for f in (ex.submit(run, base, 'exec', 'import time; time.sleep(0.2); "w1"'), ex.submit(run, base, 'exec', 'import time; time.sleep(0.2); "w2"'))]
            assert w1.returncode == 0 and w2.returncode == 0 and w1.stdout.strip() == 'w1' and w2.stdout.strip() == 'w2'
            assert 'NameError' in run(base, 'exec', '--agent', 'ck-a2', 'x').stdout
            assert run(base, 'delete', '--agent', 'ck-a2').returncode == 0
            assert run(base, 'exec', '--agent', 'ck-a2', '9 * 9').returncode == 1
            assert 'closed 1 session(s)' in run(base, 'close', '--agent', 'ck-a2').stdout
            assert run(base, 'exec', 'import subprocess').returncode == 1
            assert run(base, 'exec', '-q', 's = """a\\nb"""\nlen(s)').stdout.strip() == '3'
            with ThreadPoolExecutor(2) as ex:
                b1, b2 = [f.result() for f in (ex.submit(run, base, 'exec', "print('a' * 11_000)"), ex.submit(run, base, 'exec', "print('b' * 11_000)"))]
            id1, id2 = [re.search(r'%cont (\w+) for next', b.stdout).group(1) for b in (b1, b2)]
            assert id1 != id2 and all(len(b.stdout.encode()) <= 9_500 for b in (b1, b2))
            assert 'a' * 100 in run(base, 'exec', f'%cont {id1}').stdout and 'b' * 100 in run(base, 'exec', f'%cont {id2}').stdout
            img = run(base, 'exec', 'from PIL import Image\nImage.new("RGB", (20, 20), "red")').stdout
            m = re.search(r'\[image/jpeg image saved: ([^\]]+)\]', img)
            assert m and Path(m.group(1)).is_file()
            kept = re.search(r'created kernel (\S+)', run(base, 'create', 'py', '--no-autoclose').stdout).group(1)
            assert run(base, 'create', 'py', '--host', 'alt').returncode == 0
            assert run(base, 'exec', 'alt_v = 7; alt_v').stdout.strip() == '7'
            Path(td, 'gateways.toml').write_text(f'[gateways.alt]\nurl = "{g2.url}"\n')
            denied = run(base, 'close', '--host', 'alt', '--cfgdir', td)
            assert run(base, 'exec', 'alt_v').stdout.strip() == '7' and denied.stderr
            spath = next(Path(td, 'clikernel').glob('*.json'))
            sid_alt = json.loads(spath.read_text())['sessions']['alt'][1]
            assert httpx.delete(f'{g2.url}/mcp', headers={**_ALT_AUTH, 'Mcp-Session-Id': sid_alt}).status_code == 204
            assert run(base, 'exec', '9 * 9').returncode == 1
            assert 'closed 1 session(s)' in run(base, 'close').stdout and not list(Path(td, 'clikernel').glob('*.json'))
            assert [k['id'] for k in httpx.get(f'{g.url}/api/kernels').json()] == [kept] and httpx.get(f'{g2.url}/api/kernels', headers=_ALT_AUTH).json() == []
            httpx.delete(f'{g.url}/api/kernels/{kept}')
        finally: run(base, '--warmpy-stop')
