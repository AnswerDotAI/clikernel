# Changelog

<!-- do not remove -->

## 0.2.35

### New Features

- Use saved kernel sessions from Python and ck ([#89](https://github.com/AnswerDotAI/clikernel/pull/89)), thanks to [@jph00](https://github.com/jph00)


## 0.2.34

### Breaking Changes

- Stop ck from replaying cells after losing a session or kernel ([#88](https://github.com/AnswerDotAI/clikernel/pull/88)), thanks to [@jph00](https://github.com/jph00)


## 0.2.33

### Bug Fixes

- Recover expired gateway sessions and protect saved sessions on close ([#87](https://github.com/AnswerDotAI/clikernel/pull/87)), thanks to [@jph00](https://github.com/jph00)


## 0.2.32

### New Features

- Add one-shot ck CLI over resident jupygate gateways ([#86](https://github.com/AnswerDotAI/clikernel/pull/86)), thanks to [@jph00](https://github.com/jph00)


## 0.2.31

### New Features

- Display pandas DataFrames as compact CSV in Python kernels ([#85](https://github.com/AnswerDotAI/clikernel/pull/85)), thanks to [@jph00](https://github.com/jph00)


## 0.2.30

### Bug Fixes

- Prevent subagent errors from rerunning code and negotiate supported MCP versions ([#84](https://github.com/AnswerDotAI/clikernel/pull/84)), thanks to [@jph00](https://github.com/jph00)


## 0.2.29

### New Features

- Use gateway metadata to select subagent kernels ([#83](https://github.com/AnswerDotAI/clikernel/pull/83)), thanks to [@jph00](https://github.com/jph00)


## 0.2.28

### Bug Fixes

- Check the selected kernel before starting a fork ([#82](https://github.com/AnswerDotAI/clikernel/pull/82)), thanks to [@jph00](https://github.com/jph00)


## 0.2.27

### New Features

- Use ipycore.transform.transform_cell and bump ipycore/ipymini floors ([#81](https://github.com/AnswerDotAI/clikernel/pull/81)), thanks to [@jph00](https://github.com/jph00)
- Require ipymini>=0.1.33 ([#80](https://github.com/AnswerDotAI/clikernel/pull/80)), thanks to [@jph00](https://github.com/jph00)
- Switch rules cell transformation from execnb to ipycore ([#79](https://github.com/AnswerDotAI/clikernel/pull/79)), thanks to [@jph00](https://github.com/jph00)


## 0.2.26

### Bug Fixes

- Treat UDS gateways as local and check JUPYGATE_URL by default ([#76](https://github.com/AnswerDotAI/clikernel/pull/76)), thanks to [@jph00](https://github.com/jph00)


## 0.2.25

### New Features

- Add Unix domain socket gateway support and require jupygate>=0.1.14 ([#75](https://github.com/AnswerDotAI/clikernel/pull/75)), thanks to [@jph00](https://github.com/jph00)


## 0.2.24

### New Features

- Catch ImportError in kernel startup fallback ([#73](https://github.com/AnswerDotAI/clikernel/pull/73)), thanks to [@kafkasl](https://github.com/kafkasl)

### Bug Fixes

- Preserve protected output spans across paging and kernel startup ([#74](https://github.com/AnswerDotAI/clikernel/pull/74)), thanks to [@jph00](https://github.com/jph00)


## 0.2.23

### New Features

- Move standard kernel startup into clikernel and add local docs() MCP tool ([#72](https://github.com/AnswerDotAI/clikernel/pull/72)), thanks to [@jph00](https://github.com/jph00)
- Default omitted host to local gateway for HOSTED tools and update current gateway on create/use_kernel ([#71](https://github.com/AnswerDotAI/clikernel/issues/71))


## 0.2.22

### New Features

- Replace ipython with execnb.minipy in rules and migrate docs to fastship ([#70](https://github.com/AnswerDotAI/clikernel/pull/70)), thanks to [@jph00](https://github.com/jph00)
- Cache main kernel name per gateway in MCP Router ([#69](https://github.com/AnswerDotAI/clikernel/pull/69)), thanks to [@jph00](https://github.com/jph00)


## 0.2.21

### New Features

- Route subagents to per-(host, agent) gateway sessions with lazy kernel creation and idle session reaping ([#68](https://github.com/AnswerDotAI/clikernel/issues/68))
- Switch from rustygate to jupygate, remove stream module, and harden `CLIKERNEL_HOST` and remote host routing ([#66](https://github.com/AnswerDotAI/clikernel/issues/66))
- Add --maxout UTF-8 reply capping in Router with temp-file overflow and %cont paging ([#65](https://github.com/AnswerDotAI/clikernel/issues/65))
- Add Antigravity support to clikernel-hook, injecting per-conversation agent and cwd, and drop cwd when forwarding to remote hosts ([#64](https://github.com/AnswerDotAI/clikernel/issues/64))


## 0.2.20

### New Features

- Add solveit-login command for browser sign-in and `token_file` gateway credential source, rejecting configs with multiple token sources ([#63](https://github.com/AnswerDotAI/clikernel/issues/63))


## 0.2.19

### New Features

- Use ipymini generic display defaults via module import in Python kernels instead of `enable_full_metadata` ([#62](https://github.com/AnswerDotAI/clikernel/issues/62))
- Handle SIGTERM in clikernel-mcp by cancelling the serve task so gateway sessions close and autoclose kernels are stopped ([#61](https://github.com/AnswerDotAI/clikernel/issues/61))


## 0.2.18

### New Features

- Track current gateway per subagent, route cancellations to the handling gateway, and send Claude Code session id to named hosts ([#60](https://github.com/AnswerDotAI/clikernel/issues/60))


## 0.2.17

### New Features

- Preserve obj.full in Python output metadata via ipymini display hook; rename `_top_level_display` to `_python_display`; bump rustygate, ipymini ([#58](https://github.com/AnswerDotAI/clikernel/issues/58))


## 0.2.16

### New Features

- Add clikernel-hook PreToolUse hook giving Claude Code subagents their own kernels ([#57](https://github.com/AnswerDotAI/clikernel/issues/57))
- Display only top-level expression results in Python kernels and cap total image data per tool result at 5 MB to avoid stdio disconnects ([#56](https://github.com/AnswerDotAI/clikernel/issues/56))
- Switch to BPL ([#55](https://github.com/AnswerDotAI/clikernel/issues/55))


## 0.2.15

### New Features

- Replace kernel-side inspectors with built-in router cell rules checking each exec cell, adding notes or blocking subprocess and sys.path ([#54](https://github.com/AnswerDotAI/clikernel/issues/54))


## 0.2.14

### Bugs Squashed

- Open a new gateway session after rustygate restarts ([#53](https://github.com/AnswerDotAI/clikernel/pull/53)), thanks to [@jph00](https://github.com/jph00)


## 0.2.13

### New Features

- Switch ipymini to py ([#52](https://github.com/AnswerDotAI/clikernel/issues/52))


## 0.2.12

### New Features

- Replace py/lua tools with explicit create(kernel=...) and exec(code=...); default Python `ast_node_interactivity` to all ([#51](https://github.com/AnswerDotAI/clikernel/issues/51))
- Add --cfgdir flag to clikernel-mcp ([#50](https://github.com/AnswerDotAI/clikernel/pull/50)), thanks to [@ncoop57](https://github.com/ncoop57)


## 0.2.11

### New Features

- Rewrite module and API docs for clarity, harden session cleanup with try/finally and grouped errors, negotiate MCP protocol version ([#49](https://github.com/AnswerDotAI/clikernel/issues/49))


## 0.2.10

### New Features

- Add Luau kernel support: lua tool and create(language=...), Python-only startup/inspectors ([#48](https://github.com/AnswerDotAI/clikernel/issues/48))


## 0.2.9

### Breaking Changes

- Replace the Jupyter-protocol client with a stdio MCP router over rustygate ([#47](https://github.com/AnswerDotAI/clikernel/pull/47)), thanks to [@jph00](https://github.com/jph00)


## 0.2.8

### New Features

- Stream worker iterates run() directly ([#46](https://github.com/AnswerDotAI/clikernel/pull/46)), thanks to [@jph00](https://github.com/jph00)


## 0.2.7

### New Features

- Add stdin support via MCP elicitation, kernel env propagation, and Client async context manager for scoped kernel lifecycle ([#45](https://github.com/AnswerDotAI/clikernel/issues/45))
- Simplify MCP tool docstrings by using literal docstrings with conditional suffixes for non-quiet mode instead of f-string assignment ([#44](https://github.com/AnswerDotAI/clikernel/issues/44))
- Add --quiet option to suppress kernel startup output from connect, restart, and auto-connect execute replies ([#43](https://github.com/AnswerDotAI/clikernel/issues/43))


## 0.2.6

### New Features

- Replace httpx2 exception handling with fastspec APIError in kernel restart error paths ([#42](https://github.com/AnswerDotAI/clikernel/issues/42))
- Stop closing kernel managers on disconnect or kernel switch ([#40](https://github.com/AnswerDotAI/clikernel/issues/40))
- Rename httpx import to httpx2 ([#39](https://github.com/AnswerDotAI/clikernel/issues/39))
- restart now recovers when the kernel is gone by creating a fresh kernel on the same gateway, with startup files reapplied ([#38](https://github.com/AnswerDotAI/clikernel/issues/38))


## 0.2.5

### New Features

- restart now re-runs startup.py and reinstalls inspectors on client-created kernels; attached kernels still restart bare ([#37](https://github.com/AnswerDotAI/clikernel/issues/37))


## 0.2.4

### New Features

- Swap jupygate for rustygate; add optional verify flag for self-signed TLS gateways ([#36](https://github.com/AnswerDotAI/clikernel/issues/36))


## 0.2.3

### New Features

- Auto-create a conversation-scoped kernel on execute when none is connected, stopped at exit or on the next connect ([#35](https://github.com/AnswerDotAI/clikernel/issues/35))
- Add MAXLEN constant (180) for traceback line truncation, replacing hardcoded 120 ([#34](https://github.com/AnswerDotAI/clikernel/issues/34))
- require shell tool over subprocess/os.system for shell commands ([#33](https://github.com/AnswerDotAI/clikernel/pull/33)), thanks to [@ncoop57](https://github.com/ncoop57)
- document %cd ~ expansion as the idiomatic way to change kernel directory ([#30](https://github.com/AnswerDotAI/clikernel/pull/30)), thanks to [@ncoop57](https://github.com/ncoop57)


## 0.2.2

### New Features

- skip AST inspectors on nested `run_cell` so tool-replayed cells (e.g. %nbrun) are not treated as user-typed input ([#32](https://github.com/AnswerDotAI/clikernel/issues/32))


## 0.2.1

### New Features

- Delegate traceback truncation and ANSI stripping to fastcore `render_text`(`tb_maxlen`=120); drop `render_outs` ([#31](https://github.com/AnswerDotAI/clikernel/issues/31))


## 0.2.0

### New Features

- Rewire stream worker onto jupygate kernels via jupyasyncclient, drop in-process shell and Client.`_run`, add stream REPL example ([#29](https://github.com/AnswerDotAI/clikernel/issues/29))
- Return kernel image outputs as MCP image blocks via aidialog `output_parts`/`merge_media` ([#28](https://github.com/AnswerDotAI/clikernel/issues/28))
- Rewrite clikernel as jupygate kernel client: nbdev port, MCP connect/execute/lifecycle tools, persistent kernels, stream CLI retained ([#27](https://github.com/AnswerDotAI/clikernel/issues/27))
- Support top-level await in %nbrun cells under async magics ([#26](https://github.com/AnswerDotAI/clikernel/issues/26))
- Add streamable-http transport with required bearer-token auth ([#25](https://github.com/AnswerDotAI/clikernel/pull/25)), thanks to [@erikgaas](https://github.com/erikgaas)
- Support mcp SDK 2.0, which renamed FastMCP to MCPServer ([#23](https://github.com/AnswerDotAI/clikernel/pull/23)), thanks to [@erikgaas](https://github.com/erikgaas)
- Forward rich image display outputs as MCP ImageContent blocks ([#16](https://github.com/AnswerDotAI/clikernel/pull/16)), thanks to [@ncoop57](https://github.com/ncoop57)


## 0.1.7

### New Features

- Clarify %nbrun stop-on-error semantics, make broken inspectors fatal, and expand nbdev/inspect-runtime guidance ([#20](https://github.com/AnswerDotAI/clikernel/issues/20))
- Replace %nbopen with pyskills notebook integration, add RuleBlock fail-open inspectors, new s-command rules, dojo completion API and refusal messages, and host-based doced state ([#18](https://github.com/AnswerDotAI/clikernel/issues/18))
- Run startup.py via `%run -i` so `__file__` is set ([#17](https://github.com/AnswerDotAI/clikernel/issues/17))
- Improve orient kata feedback to name only missing cell ids and clarify import-cell ruling ([#15](https://github.com/AnswerDotAI/clikernel/issues/15))
- Add stream-protocol banner, read-only kata support, paused-ledger dojo flow, `dojo_resume`, fastcore doc exemption, and displayed-read-only context rule ([#14](https://github.com/AnswerDotAI/clikernel/issues/14))


## 0.1.6

### New Features

- Add dojo completion tracking with skip-on-replay, kata tag scoping, data-file read exemption, tuple-payload rule, and warn-tagged nodoc findings ([#13](https://github.com/AnswerDotAI/clikernel/issues/13))
- Add dojo practice system and live best-practice rules; extract kernel-agnostic core into base.py ([#12](https://github.com/AnswerDotAI/clikernel/issues/12))


## 0.1.5

### New Features

- Enable IPython profile loading by default, matching ipykernel behavior ([#11](https://github.com/AnswerDotAI/clikernel/issues/11))
- Add startup.py support and forward INSTRUCTIONS + startup output as MCP instructions ([#10](https://github.com/AnswerDotAI/clikernel/issues/10))


## 0.1.4

### New Features

- Add cell inspectors, consolidate terminal handling, and harden MCP supervisor with signal guards and error recovery ([#9](https://github.com/AnswerDotAI/clikernel/issues/9))
- Switch MCP server from in-process shell to supervised subprocess worker, add interrupt tool and idle-SIGINT handling ([#8](https://github.com/AnswerDotAI/clikernel/issues/8))


## 0.1.3

### New Features

- Add `exit` MCP tool for hard process reset, and add pyskill ([#7](https://github.com/AnswerDotAI/clikernel/issues/7))
- Add asyncio lock and async wrappers to MCP tools to allow top-level await ([#6](https://github.com/AnswerDotAI/clikernel/issues/6))
- Add %nbopen/%nbrun line magics for running notebook cells by id prefix ([#5](https://github.com/AnswerDotAI/clikernel/issues/5))
- Add MCP server exposing persistent IPython session; suppress duplicate tracebacks and defer init to main() ([#3](https://github.com/AnswerDotAI/clikernel/issues/3))

### Bugs Squashed

- Set `structured_output`=False on MCP tool decorators ([#4](https://github.com/AnswerDotAI/clikernel/issues/4))


## 0.1.2

### New Features

- Add ONLCR terminal flag control ([#2](https://github.com/AnswerDotAI/clikernel/issues/2))


## 0.1.1

### New Features

- Use a fixed per-session delimiter and emit `.` ack before each response ([#1](https://github.com/AnswerDotAI/clikernel/issues/1))


## 0.1.0

- Initial release
