# 08　源码、处理器与桌面调用索引

> **行号默认指提交版。** 对照 13:53:49 的工作区版请先看[文件和行号差异](#current)。同一个路径可能指向更新后的源码。移动专项 21 个模块和前端 17 个模块均未变。

**定位基线**　2026-12-15 · `7e91e112472284d65685f262f924a0c83a860b79`。行号从 1 开始。路径按仓库根目录计算。文内文件链接适用于本仓 `docs/audit/`，仅解压文档时可按缩写和行号查找同一提交。方法名后数字为定义起始行，调用关系给出主要实际链条，不包含所有可能的动态分支。

| 缩写 | 根目录 | 缩写 | 根目录 |
|---|---|---|---|
| D | `services/daemon/forendock/` | A | `D/analyzers/` |
| M | `D/mobile/` | N | `D/native/` |
| F | `apps/desktop/src/` | R | `apps/desktop/src-tauri/src/` |
| S | `scripts/` | T | `tests/` |

正文缩写默认后缀为 .py，F 为 .ts，R 为 .rs。`N/crc64.rs` 例外。报告 [04](04_AGENT_ARCHITECTURE.md) 按命令查参数和 Schema，本文第 4 节按 RPC 查实际处理器，第 5 节按工具卡片查过滤结果。

**本篇导航**　[常用入口](#questions) · [界面与原生](#ui) · [服务端](#python) · [78个RPC](#rpc) · [导航和筛选](#s11) · [测试构建](#build)

<a id="questions"></a>

## 1　高频问题从哪里读起

| 问题 | 入口 → 实现 → 出口 | 与其他层的分界 |
|---|---|---|
| 为什么登记了文件却没有消息 | F/projects、F/desk → D/engine.submit、_run、_parse → A/__init__.analyze → A/mobile._database、_publish → M/apps.read_database → M/store.publish_run | 先查任务 warnings、事实和文件类型，再验运行、来源 partial、未知对象及字段。S2、S12 有无运行和规则互斥反例 |
| 晚到的伴随件如何生效 | D/dependencies.AnalysisGraph → D/engine._parse → M/sqlite_wal.sqlite_group 或平台解析器 → M/invalidation | 以已登记和选定依赖为准。补导后重算失败要核对旧运行，见 [S15](05_DATA_MODEL.md#s15) |
| 同一库为何有两种表清单 | M/history.snapshot_schema → database 实体。另一路 F/database → N/database.DatabaseService.describe → R/lib.Bridge.table → R/sqlite.page | 一个是快照抽取，另一个要先通过普通只读授权。S4、提交版 S13 可复现 |
| 历史值如何入库 | A/mobile._wal_history → M/sqlite_wal._Group.replay → M/history.History → A/mobile._publish → M/store | 提交末帧、主库页和移动行由不同坐标标识。S14 显示历史与当前并行有不同上限 |
| 物理残留为何只有几行 | M/pages.residuals 或 M/sqlite_wal.scan_group → A/mobile._emit_pages → 通用实体或 M/store → M/service.history | 实体只发前三个样例。历史列表还受默认预算和触发条件制约 |
| 消息主体来自哪里 | M/context.classify_source → M/chats 或 M/exports → M/observations.Batch → M/reconcile.fused_view、trace_evidence → F/mobile | 正文、发送人、附件可能来自不同观察。[S10](02_MOBILE_FORENSICS.md#s10) 的独立数依赖上游链 |
| 手机结果为何与检索词或预期数量不符 | M/chats.telegram / wechat → M/observations.Batch → M/store._stage → M/service.messages → F/mobile.messageRow | [S16](02_MOBILE_FORENSICS.md#s16) 核对原列与 TL，[S17](02_MOBILE_FORENSICS.md#s17) 分开查表名、索引键、关系目标与附件 |
| 模板如何生效 | F/mobile.mapping → M/service.template → M/custom_rules 的发现、预览、保存和重算 → M/store → M/invalidation | 模板快照和默认分派条件不同。旧运行留存不代表能同时参与默认比对 |
| 证据坐标如何落题 | F/desk.bind、F/answers → D/questions.submit → D/gate 与 D/evidence → D/reports，另有 D/case_package | 位置和语义的核验能力不同。S7 形式可过而事实未核 |
| 外部结果如何进案 | F/tools → D/engine.external → D/tool_hub → D/tools.Runner。回流走 D/engine.scan → submit | 结果派生、工作副本、回流新原件分开。S6 中模板摘要未自动语义解析 |

<a id="ui"></a>

## 2　前端、宿主与大文件路径

### 2.1　用户动作到后端

| 位置 | 类、函数与动作 | 去向与结果 |
|---|---|---|
| `F/main.ts:5–87`、`F/ui.ts:3–19,84–126` | run、h、put、rows、modal、popup | DOM 事件委托、文本转义、渲染和弹窗，业务动作由 Desk 及各面板接收 |
| `F/desk.ts:74–116,173–207,237–316` | changeCase、connect、Desk.load / reload / events / jump | 案件状态、文件、任务、答案与看板列表。events.poll → D/workspace.poll，focus 或协查消息更新当前页面 |
| `F/desk.ts:339–360,370–450` | menu、searchResults、action | 快搜本地列表并按条件取 vfs.list、clue.list。右键定位、pin、绑定或复制 VFS。D/board 与 D/evidence 持久化线索 |
| `F/api.ts:194–266`、`F/protocol.ts` | mobileJSON、bridge、Client。生成的操作名、参数和事件类型 | rpc / window / locate / image / table → preview 或 Tauri。移动长行和整数在 HTTP 分支单独处理 |
| `F/projects.ts:6–136,148–213` | Hub.refresh / act，Processing.act | project.*、imports.scan → ProjectHub / ProcessingCore。任务详情、取消和重试对应 job.get / cancel / retry |
| `F/workbench.ts:58–119,183–224` | Workbench.open / setTrack / refresh / filterFiles | URI 解析后分流到表、文件或特定赛道。文件列表分组，有后续页时 vfs.list 远端过滤 |
| `F/workbench.ts:128–149,314–450` | photos、archivePrompt、ask、act | image，archive.unlock，clue.delete，review.update，human.ask/cancel/respond，agent.setup/task/update。黑板、协查、交接和任务另见 04 |
| `F/analysis.ts:141–185,281–289,334–387` | Analysis.select / load，实体与信号浏览 | analysis.search / detail → EntityIndex，disk.extract → ProcessingCore，信号窗口基于已加载实体。PCAP 跳转按赛道与 URI |
| `F/database.ts:5–48,97–136` | DatabasePane.open / load / act | sql.schema 后每次 40 行，经 Bridge.table。sql.query、sql.finance 走普通 RPC。restore 设 mobile + residual 及当前 URI，不重新扫描 |
| `F/viewer.ts:28–69,109–175,250–299` | textWindow、Viewer.open / load / act | 本地 window、image、locate 与通用 analysis.search。文本、Hex、图片和可见文件分页，关闭或离开时中止相关读取 |
| `F/spectrogram.ts:39–156,175–340` | waveHeader、transform、wavePage、draw、Spectrogram | Viewer 提供窗口读取回调，前端解析 RIFF、FFT、绘图，选区回 Hex。没有语音识别后端 |
| `F/timeline.ts:10–99` | Timeline 查询、选项和差值 | analysis.timeline → D/timeline.Timeline.search，gate.compute → AnswerGate，依据来源跳转 |
| `F/micro.ts:5–15,59–85` | Micro 模式、act | micro.run → D/microtools.Microtools.run，文件摘要可入后台 job，切片经 derive |
| `F/mobile.ts:34–97,134–200` | readPage、position、MobilePane.load | mobile.inventory / messages / diff / history 与 vfs.list。拼合分片并检查状态版本，按 locator、WAL 或表行定位 |
| `F/mobile.ts:232–318,428–507,597–678` | trace、decide、mapping、act | mobile.trace / decide / template / ledger / benchmark。消息引用默认取 body_source。账本输入手填，按钮把评测数据固定为 ex14 |
| `F/terminal.ts:7–19,29–165` | hostConfig、CaseTerminal.run / more | 展示复制命令，agent.command 分词后由桌面调目标方法或专属交互。未连接主机终端 |
| `F/tools.ts:30–96,180–214` | Lab.findSources / refresh / act | vm.plan / control / detail / list 预演。tools.run / launch → D/engine.external → ToolHub |
| `F/tools.ts:224–285,317–405` | SettingsPage.refresh / openNative / act | settings.*、工具绑定和探测、skills.list/get、tools.native，静态技能跳转。模型端点写设置，无自动推理 |
| `F/answers.ts:14–30,150–194,201–293` | QuestionsPage.act、Evidence.refresh / more / act、openEvidence | questions.import、answer.verify / submit / list、report.preview，导出由 F/desk.export 调 report.export。历史页 16 条，当前回答持续分页至末 |

### 2.2　宿主与桥

| 文件 | 关键点及调用关系 |
|---|---|
| `apps/desktop/macos/window.m:16–73,107–192` | DockWindow.startSession 拉起监督进程，WKWebView 本机导航与原生选择器。stopSession 在退出时回收 |
| `S/bundle_session.py:14–63`、`S/desktop_process.py:15–70`、`S/desktop_server.py:1–8` | 核对 runtime，启动和监督 daemon 与 preview，隔离 Python 入口 |
| `R/preview.rs:35–159,190–234` | main → 本机连接 → request / asset / respond → 受限操作与打包资源 |
| `R/lib.rs:51–199,201–341` | transport、Bridge.control / evidence / read_window / locate / image / table，line_position、Evidence.open / verify / window。先 resolve 授权，按范围和文件指纹核对 |
| `R/sqlite.rs:56–149,182–239` | handle 释放、check_logs、file_uri、progress、cell、page → libsqlite3 只读分页。行数、长度、时间与表列数复核 |
| `apps/desktop/src-tauri/host/src/main.rs:6–53` | blocking 包装与五个 command → 同一 Bridge。该独立宿主离线编译受阻，见 06 |
| `N/crc64.rs` | fd_crc64 → update → 预计算表。D/microtools._accelerator 通过 ctypes 使用，失败回退 Python |
| `packages/protocol/contract.json` | 契约 → S/protocol.render → F/protocol.ts，同时被 D/protocol 加载。04 按方法核对暴露范围 |

<a id="python"></a>

## 3　服务端文件、类与主要函数

以下逐一覆盖服务包 72 个 Python 文件。由跟踪文件与语法树对照，列出顶层入口、主要类成员和关键私有阶段。表格的职责说明依据实际分支和调用点。模块索引也列库内函数，能否由产品操作见 [01](01_CAPABILITY_MATRIX.md) 和本报告第 4 节。

### 控制面、工作区和工具

| 文件 | 主要定义与行号 | 职责与主调用链 |
|---|---|---|
| [D/__init__.py](../../services/daemon/forendock/__init__.py) | `__version__` 3 | daemon 包边界与服务版本。打包及导入时可核对 |
| [D/server.py](../../services/daemon/forendock/server.py) | `main` 14 | 独立入口和桌面启动器 → 锁定工作区，创建 ProjectHub 和 LocalServer |
| [D/ipc.py](../../services/daemon/forendock/ipc.py) | `dispatch` 20、`socket_line` 57、`call` 65、`acquire_workspace` 109、**LocalServer** 127（`start` 141、`serve` 177、`handle` 194、`stop` 215、`close` 224） | CLI 或 Bridge → 本机传输、分帧和调度 → ProjectHub.call |
| [D/protocol.py](../../services/daemon/forendock/protocol.py) | **Fault** 17、`encode` 23、`decode` 32、`validate` 41、`result` 66、`page` 78 | 契约读取 → 验参、序列化与分页 → 所有控制入口 |
| [D/project_hub.py](../../services/daemon/forendock/project_hub.py) | **ProjectHub** 25（`_bind` 66、`bind_channel` 71、`_service` 77、`close` 98、`call` 107、`list` 151、`create` 155、`open` 166、`edit` 173、`archive` 182、`delete` 192、`demo` 211） | 工作区和案件范围校验、项目元数据、代理连接与生命周期 → 本案 Service |
| [D/service.py](../../services/daemon/forendock/service.py) | **Service** 20（`call` 109、`close` 116） | ProjectHub 或测试 → 初始化案件对象图、70 项处理器与二次验参 |
| [D/settings.py](../../services/daemon/forendock/settings.py) | `validate` 17、**GlobalSettings** 47（`store` 58、`current` 65）、**SettingsCenter** 70（`current` 75、`get` 78、`update` 86、`reset` 103） | ProjectHub 共享值与本案覆盖 → 线程参数、时区、工具路径和展示 |
| [D/workspace.py](../../services/daemon/forendock/workspace.py) | `now` 21、`key` 25、`private_dir` 29、`staged_file` 39、`atomic_write` 56、`fingerprint` 62、`reader` 69、`digest` 81、`canonical` 86、**CaseWorkspace** 95（`close` 150、`transaction` 155、`_publish_new` 182、`get` 199、`require` 204、`put` 210、`delete` 216、`docs` 221、`listing` 246、`emit` 249、`audit_snapshot` 265、`poll` 295、`status` 310、`import_root` 319、`retire` 333、`outputs` 339、`register` 347、`node` 385、`resolve` 392、`resolve_rpc` 404、`nodes` 412、`derive` 426、`_reuse` 469） | Service → 只读登记、代际、文档事务、事件和旁证 → case.db 及 derived |
| [D/engine.py](../../services/daemon/forendock/engine.py) | **Cancelled** 36、`demo_catalog` 40、`walk` 67、`bounded_map` 81、**ProcessingCore** 98（`busy` 119、`close` 123、`get` 140、`list` 149、`submit` 153、`unlock` 174、`extract` 184、`_container` 198、`_open_container` 218、`_parse_members` 279、`cancel` 286、`retry` 294、`file_hash` 316、`_run_hash` 364、`external` 397、`_run_external` 434、`_fingerprint` 484、`_parse` 502、`_log` 557、`_run` 560、`scan` 680、`_watch` 711） | Service → 排队、指纹、依赖、分派、发布、缓存、回流与失败恢复 |
| [D/dependencies.py](../../services/daemon/forendock/dependencies.py) | `mobile_root` 22、`mobile_attachment` 30、`attachment_for` 35、`ios_root` 46、`wal_companion` 50、`check_rollback_journal` 62、**AnalysisGraph** 69（`members` 73、`_mobile` 160、`_members` 196、`_prepare` 221、`layers` 229） | ProcessingCore → 按已登记范围配对主从件和依赖图 → 同层有界并行 |
| [D/entities.py](../../services/daemon/forendock/entities.py) | **AnalysisContext** 20（`read` 27、`add` 32、`flag` 44）、`compact` 49、**EntityIndex** 69（`publish` 81、`link_member` 105、`search` 132、`detail` 151、`stats` 169、`manifest` 177、`write_manifest` 183、`refresh` 199） | 分析上下文 → 原子替换事实与时钟 → 检索、详情、统计与清单 |
| [D/timeline.py](../../services/daemon/forendock/timeline.py) | `instant` 37、`events` 51、**Timeline** 71（`replace` 90、`search` 95） | EntityIndex → 已知字段的秒和纳秒 → 时间范围查询与定位 |
| [D/evidence.py](../../services/daemon/forendock/evidence.py) | `location` 6、`lineage` 24、`entity_location` 36、`companions` 48、`reference` 83 | 黑板、答案、工具、报告 → 验证来源、位置与伴随引用 |
| [D/board.py](../../services/daemon/forendock/board.py) | `clean_note` 14、**Blackboard** 24（`add` 28、`list` 37、`delete` 40、`flag` 46、`reviews` 58、`extracted` 61、`update` 72） | 手动线索、识图回复和处理标志 → 本案 docs、事件和人工队列 |
| [D/collaboration.py](../../services/daemon/forendock/collaboration.py) | **Collaboration** 11（`focus` 15、`ask` 67、`list` 90、`get` 93、`respond` 103） | 协查与定位请求 → 验证指针和图片、等候、回写黑板及完成状态 |
| [D/agents.py](../../services/daemon/forendock/agents.py) | `terminal_allowed` 28、`terminal_help` 35、`local_skills` 51、`config` 64、`check_host` 74、**AgentBridge** 79（`skills` 83、`skill` 87、`setup` 93、`command` 135、`task` 190、`list` 199、`update` 204） | 技能、配置、终端、任务 → 受限会话脚本、说明、命令分词和任务文档 |
| [D/commands.py](../../services/daemon/forendock/commands.py) | `fields` 53、`execute` 63、`failure` 91 | CLI、MCP、终端共用动作映射 → ipc.call、协查轮询、失败结构 |
| [D/cli.py](../../services/daemon/forendock/cli.py) | **Parser** 14（`error` 18）、`usage` 22、`scalar` 35、`offset` 39、`parse` 44、`main` 110 | fdock 参数 → ACTIONS 和协议字段 → commands 或 mcp.serve |
| [D/mcp.py](../../services/daemon/forendock/mcp.py) | `catalogue` 16、`response` 49、`content` 56、**Session** 61（`control` 73、`tool` 114）、`serve` 122 | stdio → 目录、调用、分页、异步等待 → commands.execute |
| [D/questions.py](../../services/daemon/forendock/questions.py) | `constraints` 32、`parsed` 81、**Questions** 96（`ingest` 100、`list` 122、`answers` 127、`check` 131、`verify` 161、`submit` 165） | 题文和规则 → AnswerGate、来源快照、回答版本与过期 |
| [D/gate.py](../../services/daemon/forendock/gate.py) | `fullmatch` 29、`epoch` 44、`beijing` 66、`difference` 74、`checksum_slice` 79、**AnswerGate** 88（`compute` 92、`check` 117） | 题目约束 → 时间、切片、格式和资金凭证复算 → 检查结果 |
| [D/reports.py](../../services/daemon/forendock/reports.py) | `preview` 13、`inline` 23、`literal` 28、`safe_cell` 32、**Reports** 39（`snapshot` 43、`references` 78、`blf_position` 82、`markdown` 104、`preview` 145、`render` 150、`export` 175） | 当前回答和引用 → 预览、Markdown、机评文件和过期检查 |
| [D/case_package.py](../../services/daemon/forendock/case_package.py) | **Member** 13（`write` 18）、**CasePackage** 23（`member` 29、`add` 35、`snapshot` 39）、`export_case` 83 | project.export → 锁定选中案件 → 摘要 ZIP、可选机评和摘要清单 |
| [D/builtins.py](../../services/daemon/forendock/builtins.py) | **Builtin** 8、`catalog` 70 | tools.native → 静态导航项 → F/tools.openNative |
| [D/tools.py](../../services/daemon/forendock/tools.py) | **Tool** 27（`tier` 36）、`spec` 40、**Runner** 84（`open_viewer` 85）、**Adapter** 114（`template` 119、`probe` 125、`metadata` 150）、**ToolRegistry** 180（`adapter` 185、`valid_path` 197、`set_path` 206、`describe` 223、`probe` 233、`list` 240） | ToolHub → 受控探测与运行器、CLI 注册表和软件参数模板 |
| [D/tool_hub.py](../../services/daemon/forendock/tool_hub.py) | `suffix` 63、**ToolHub** 67（`binding` 68、`valid_gui` 84、`viewer_identity` 112、`gui_path` 121、`adapter` 132、`describe` 143、`set_path` 175、`list` 190、`probe` 197、`probe_all` 208、`run` 293、`launch` 318） | 设置或处理任务 → 候选路径、版本、复核副本和外部结果落盘 |
| [D/simulation.py](../../services/daemon/forendock/simulation.py) | `checked` 14、**Simulation** 26（`plan` 30、`detail` 104、`list` 121、`control` 124） | 仿真控制 → 计划文件、VMX 与预演文档。无真实虚拟机执行 |
| [D/microtools.py](../../services/daemon/forendock/microtools.py) | `_accelerator` 46、`crc64` 65、`checksum` 73、`base58` 92、`unbase58` 100、`codec` 107、`clock` 135、`scan` 162、`carve` 184、**Microtools** 211（`run` 215） | micro.run 和分析器 → 摘要、编解码、时钟、扫描、范围派生与向量 |

### 分析调度和七赛道

| 文件 | 主要定义与行号 | 职责与主调用链 |
|---|---|---|
| [A/__init__.py](../../services/daemon/forendock/analyzers/__init__.py) | `_snapshot_operators` 14、`analyze` 22 | ProcessingCore._parse → 头尾前置路径、固定 OPERATORS、SQLite 快照回调 |
| [A/mobile.py](../../services/daemon/forendock/analyzers/mobile.py) | `json5_object` 28、`harmony` 55、`_publish` 112、`_emit_pages` 163、`_wal_history` 175、`_database` 189、`analyze` 221 | 分派 → 平台特例、快照、历史和应用 → on_publish 时发布运行 |
| [A/computer.py](../../services/daemon/forendock/analyzers/computer.py) | `xml_root` 32、`local` 41、`windows_time` 45、`link_data` 54、`windows_registry` 88、`windows_binary` 102、`os_release` 123、`connections` 135、`gguf` 182、`safetensors` 228、`office` 258、`ole_summary` 300、`pdf_properties` 373、`analyze` 381 | 发行信息、快捷方式、Hive/EVTX、会话、办公文档及模型 → computer 实体 |
| [A/server.py](../../services/daemon/forendock/analyzers/server.py) | `assignments` 28、`db_config` 35、`host_value` 46、`service_env` 58、`compose` 69、`service_links` 152、`document_rows` 187、`documents` 212、`sqlite_analysis` 243、`csv_ledger` 272、`analyze` 313 | 站点、服务拓扑、报告、账目和随附文档 → server 实体与文档派生 |
| [A/binary_program.py](../../services/daemon/forendock/analyzers/binary_program.py) | `unpack` 28、`ascii_z` 34、`resource_versions` 42、`pe` 61、`elf` 138、`dex` 191、`analyze` 206 | 程序静态结构采样 → PE、ELF、DEX、节和依赖摘要 |
| [A/network_pcap.py](../../services/daemon/forendock/analyzers/network_pcap.py) | `dns_question` 24、`tls_name` 53、`chunked` 82、`dechunk` 113、`http_frame` 118、`decompress` 160、**DecodeBudget** 176、**Message** 181、`messages` 193、`http_body` 213、`objects` 217、`recoverable` 232、**Observer** 248（`packet` 255、`publish` 287）、`analyze` 347 | Capture 回调 → 有界离线协议分析、对象溯源和流量复核 |
| [A/iov_can.py](../../services/daemon/forendock/analyzers/iov_can.py) | `vin_info` 32、**Signal** 44（`raw` 57、`value` 73、`describe` 76）、**Message** 83（`decode` 90）、`load_dbc` 105、`frame` 142、`find_matrix` 166、`packets` 175、`event_window` 201、`decode_log` 242、`analyze` 364 | DBC、BLF 与静态日志 → 信号时间序列、窗口与事件 |
| [A/ai_forensics.py](../../services/daemon/forendock/analyzers/ai_forensics.py) | `png_parts` 28、`png_annotation` 48、`png_text` 84、`xmp` 89、`generation` 108、`jpeg_parts` 136、`times` 156、`inspect_image` 185、`audio` 284、`analyze` 323 | PNG、JPEG、BMP、XMP 与音频 → 文本、声明、网格、时序与标记 |

### 移动文件、历史和融合

| 文件 | 主要定义与行号 | 职责与主调用链 |
|---|---|---|
| [M/__init__.py](../../services/daemon/forendock/mobile/__init__.py) | 包声明 1 | 移动领域包边界，生产入口在 A/mobile 和 M/service |
| [M/context.py](../../services/daemon/forendock/mobile/context.py) | `_profile` 25、`_package` 38、`classify_source` 51、`report_path` 118 | Batch → 依相对路径和包名提示平台、空间、通道、报告和分组 |
| [M/observations.py](../../services/daemon/forendock/mobile/observations.py) | `portable` 17、`observation` 36、`pick` 45、`blob` 50、`pointer` 56、`relative_files` 60、**Batch** 74（`add` 100、`unknown` 126、`relation` 129、`attach` 132、`result` 140） | 各应用及模板 → 观察、字段、关系、附件、未知项与总预算 |
| [M/apps.py](../../services/daemon/forendock/mobile/apps.py) | `file_kind` 17、`read_file` 37、`parse_export` 61、`read_database` 70、`parse_sqlite` 140 | A/mobile → 文件种类与 SQLite 规则先后次序 → 专项或候选表 |
| [M/app_tables.py](../../services/daemon/forendock/mobile/app_tables.py) | **Tables** 14（`columns` 69、`rows` 83） | 各应用 → 复用历史读表器，约束本批行数、FTS5 影子表映射 |
| [M/chats.py](../../services/daemon/forendock/mobile/chats.py) | `telegram` 13、`_wechat_card` 84、`wechat` 107、`_children` 177、`qq` 197、`whatsapp` 265 | read_database → 四族可读表、身份及消息语义 → Batch |
| [M/telegram_tl.py](../../services/daemon/forendock/mobile/telegram_tl.py) | **_Invalid** 55、**TLReader** 66（`uint32` 86、`int32` 89、`int64` 92、`double` 95、`bytes` 101、`string` 117、`vector` 149）、**_Decoder** 160（`peer` 161、`legacy_user` 167、`entities` 170、`forward` 205、`reply` 220、`photo_size` 234、`video_size` 247、`photo` 255、`attribute` 269、`document` 288、`webpage` 306、`media` 335、`action` 366、`replies` 387、`restrictions` 397、`message` 403、`profile_photo` 469、`user_status` 480、`identity` 491）、`decode_message` 569、`decode_media` 574、`decode_identity` 579 | chats.telegram → 支持的消息、身份和媒体 BLOB → 部分字段及未知原因 |
| [M/exports.py](../../services/daemon/forendock/mobile/exports.py) | `embedded` 13、`desktop` 46、`mapping` 115、`report_table` 121、`report` 131、`export_file` 208 | 独立文件、报告表 → Desktop JSON 或通用字段与链接 → Batch |
| [M/formats.py](../../services/daemon/forendock/mobile/formats.py) | `parse_delimited` 109、**_UniqueDict** 147、`parse_json_stream` 205、**_Tree** 256（`doctype` 262、`start` 265、`end` 272）、`safe_xml` 277、`parse_xlsx` 460、**_StaticReport** 485（`handle_starttag` 500、`handle_data` 570、`handle_endtag` 581、`result` 605）、`parse_static_html` 627、**_WireError** 637、`decode_protobuf_wire` 680、`inspect_plist` 809 | 导出和模板 → 编码、表格、JSON、XML 与 Plist 工具。wire 函数未接分派 |
| [M/ios_harmony.py](../../services/daemon/forendock/mobile/ios_harmony.py) | `plist` 19、`_file_metadata` 30、`manifest` 45、`_photo_times` 83、`_media` 99、`photos` 119、`clue_kind` 171、`clue` 180、`preferences` 185、`harmony_row` 240、`harmony_json` 265 | 平台配置、Files、相册和旁证 → 映射、对象、媒体状态、键值观察 |
| [M/sqlite_wal.py](../../services/daemon/forendock/mobile/sqlite_wal.py) | `wal_checksum` 23、`_inputs` 165、`inspect_wal` 177、`_connection` 184、`_page` 204、**_Group** 212（`advance` 235、`connection` 251、`commit_location` 254、`_baseline` 265、`replay` 280）、`sqlite_group` 305、`materialize_wal_snapshot` 312、`replay_wal_history` 320、`_unverified` 325、`wal_records` 350、`scan_group` 360、`scan_sqlite_residuals` 385 | A/mobile._database → 校验、工作副本、按提交推进 → History 及物理页 |
| [M/history.py](../../services/daemon/forendock/mobile/history.py) | `_catalog` 39、`snapshot_schema` 67、**_Row** 73、**_Budget** 82、`_read_table` 87、**History** 141（`capture` 155、`finish` 248） | 快照和 Tables → 真实模式、存储顺序、行键和相邻状态差 |
| [M/pages.py](../../services/daemon/forendock/mobile/pages.py) | `page_schema` 17、`varint` 41、`record` 116、**_Budget** 281、`leaf_candidates` 315、`_children` 383、`residuals` 395 | 无 WAL 的指定来源或 scan_group → 自由页、空闲块、片段与字节坐标 |
| [M/store.py](../../services/daemon/forendock/mobile/store.py) | **MobileStore** 40（`_write` 68、`version` 83、`_stage` 99、`publish_run` 135、`_rows` 196、`sources` 267、`runs` 270、`observations` 273、`field_values` 276、`attachments` 279、`unknowns` 282、`relations` 285、`decide` 288、`decisions` 336、`save_template` 343、`templates` 350） | 发布回调 → 每来源运行、明细、索引和裁决持久化 → 读取当前观察 |
| [M/lookup.py](../../services/daemon/forendock/mobile/lookup.py) | `index_row` 29、`index_detail` 53、`initialize` 68、`candidates` 81、`standalone_trace` 105 | MobileStore 写入与服务查询 → 短词、时间、ID 候选和追溯捷径 |
| [M/reconcile.py](../../services/daemon/forendock/mobile/reconcile.py) | `timestamp` 33、`_chains` 61、**_HistoryTables** 79（`rows` 101）、`_historical` 105、`_fields` 127、`_namespace` 152、**_Record** 207（`uri` 221、`key` 225、`ref` 228、`candidate` 234、`comparable` 246、`problem` 254、`has` 270）、**_Evidence** 291（`reason` 423）、`_compare_field` 506、`compare_sources` 539、`_fuse` 627、`fused_view` 665、`decision_sources` 674、`_related` 702、`trace_evidence` 766 | MobileService 和裁决 → 多来源分组、字段候选、差异、融合及追溯 |
| [M/custom_rules.py](../../services/daemon/forendock/mobile/custom_rules.py) | `decoy_table` 133、`discover_candidate_tables` 141、`validate_template` 247、`_run` 423、`_evaluate` 487、`preview_template` 494、`apply_template` 499、`save_template` 504、`rollback_template` 511、`rerun_template` 520 | 模板请求 → 候选、类型约束、预览与同库联表 → 修订或重算 |
| [M/invalidation.py](../../services/daemon/forendock/mobile/invalidation.py) | `mobile_snapshot` 58、`stale_reason` 77、`invalidate_stale_questions` 101 | 回答与移动状态变更 → 记录来源版本和受影响题目失效 |
| [M/ledger.py](../../services/daemon/forendock/mobile/ledger.py) | `reconcile_ledger` 153 | mobile.ledger → 人工给定账目、交易与币种校验 → 计入和待核项 |
| [M/benchmark.py](../../services/daemon/forendock/mobile/benchmark.py) | `evaluate_five_way` 79、`ex14_dataset` 134 | mobile.benchmark → 五路集合核对，内置 EX-14 演示另列 |
| [M/service.py](../../services/daemon/forendock/mobile/service.py) | `_pieces` 18、`_page` 36、`_message` 53、**MobileService** 63（`inventory` 68、`messages` 87、`history` 131、`diff` 140、`trace` 165、`decide` 174、`_group` 213、`template` 232、`ledger` 280、`benchmark` 304） | Service 的九项移动请求 → 位置、分片、裁决、模板、核算与版本 |

### 独立格式与数据访问

| 文件 | 主要定义与行号 | 职责与主调用链 |
|---|---|---|
| [N/__init__.py](../../services/daemon/forendock/native/__init__.py) | 包声明 1 | 底层静态格式模块包边界，除 CRC64 外这里是 Python |
| [N/headers.py](../../services/daemon/forendock/native/headers.py) | **Identification** 39、`entropy` 45、`is_fat` 50、`identify` 62、`examine` 122、`repair` 131、`disk_summary` 145 | 指纹和赛道前置 → 签名、头部修复、分区和容量摘要 |
| [N/members.py](../../services/daemon/forendock/native/members.py) | **Member** 16、`verified_stream` 23、`publish` 42 | FAT、归档及流式解析 → 双向复核、选中成员原子发布与交接 |
| [N/fat.py](../../services/daemon/forendock/native/fat.py) | **ClusterLimit** 25、`read_at` 29、`long_name` 37、`short_name` 59、`name_details` 70、**Walk** 85（`defer` 96、`select` 105）、**Volume** 121（`read` 161、`next_cluster` 166、`cluster_offset` 179、`chain` 184、`file` 201、`dir_blocks` 222、`walk` 229）、`logical_partitions` 320、`partitions` 370、`fat_volumes` 415、`scan` 424、`analyze` 454 | 裸盘及 disk.extract → 分区、目录和簇链 → 选中成员 |
| [N/archives.py](../../services/daemon/forendock/native/archives.py) | `safe_path` 31、`network_literals` 38、`pool_strings` 54、`manifest` 94、`zip_preflight` 134、`zip_members` 177、**TarEntry** 235、**Archive** 243（`warn` 250、`member` 254、`record` 287、`inspect` 296、`scan` 303） | ZIP、APK、TAR 或交互 ZIP → 预检、选读和受约束成员清单 |
| [N/media.py](../../services/daemon/forendock/native/media.py) | `protected_name` 21、`exact` 29、`android_utf` 36、**Abx** 43（`number` 51、`blob` 55、`intern` 58、`name` 69、`value` 75、`translate` 93）、`translate_abx` 174、**Tiff** 189（`unpack` 196、`directory` 201、`metadata` 225）、`media_metadata` 251 | ABX 转译、EXIF 和名称规则 → XML 派生与媒体属性 |
| [N/database.py](../../services/daemon/forendock/native/database.py) | `private` 26、`quote_name` 30、`minor_units` 37、`money` 50、**ExactSum** 54（`step` 58、`finalize` 61）、`check_sidecars` 65、`ordinary_tables` 72、`database` 89、`schema` 154、`table_page` 159、`aggregate` 173、`finance` 195、**DatabaseService** 222（`describe` 226、`calculate` 242、`query` 263、`finance` 266） | 普通 SQL、分析回调和表格授权 → 只读表、聚合及整数金额 |
| [N/configs.py](../../services/daemon/forendock/native/configs.py) | `environment` 29、`config_type` 50、`safe_name` 71、`port` 75、`object_of` 79、`mount_rows` 83、`docker` 108、`command_entry` 152、`history` 168、`cron` 197、`config` 229 | 独立配置和归档成员 → 类型、环境、容器、历史、计划与站点字段 |
| [N/hive.py](../../services/daemon/forendock/native/hive.py) | `filetime_utc` 42、`route` 53、`decoded` 71、**Hive** 80（`read` 88、`index` 97、`cell` 127、`children` 137、`record` 153、`value` 159、`visit` 210、`parse` 259） | A/computer.windows_binary → 静态注册表结构和选中值位置 |
| [N/evtx.py](../../services/daemon/forendock/native/evtx.py) | `number` 20、**BinXML** 38（`take` 43、`read` 50、`name` 53、`fragment` 71、`selector` 75、`event_id` 124）、`records` 160、`parse` 200 | A/computer.windows_binary → 日志块验证、BinXML、记录时间与来源 |
| [N/pcap.py](../../services/daemon/forendock/native/pcap.py) | `seconds` 26、`iso` 30、`text` 38、`route` 43、**Flow** 58（`add` 75、`contiguous` 101、`source_at` 123、`summarize` 129）、**Capture** 159（`note` 173、`packet` 183、`protocol` 201、`summary` 258）、`classic` 279、`options` 298、`pcapng` 318、`analyze` 393 | A/network_pcap → 两类包格式迭代、统计、TCP 顺序和观察器回调 |
| [N/blf.py](../../services/daemon/forendock/native/blf.py) | **Record** 27、**Parser** 60（`_container` 76） | A/iov_can.packets → 限额解压、对象和帧位置信息 |
| [N/provenance.py](../../services/daemon/forendock/native/provenance.py) | **CborReader** 16（`read` 20）、`boxes` 56、`describe` 75、`jumbf` 99、`iptc` 134 | A/ai_forensics → JUMBF、CBOR 子集和 IPTC。只解释结构 |
| [N/raster.py](../../services/daemon/forendock/native/raster.py) | `inflate` 15、**Grid** 23（`observe` 28、`result` 33）、`paeth` 43、`pixels` 49、`png_grid` 65、`bmp_grid` 102、`decode_table` 117、**Bits** 131（`symbol` 136、`block` 147）、`jpeg_grid` 171 | A/ai_forensics → 有界图像解码与局部网格 |
| [N/vectors.py](../../services/daemon/forendock/native/vectors.py) | `xtime` 8、`mul` 12、`sbox` 21、`aes_schedule` 37、`xor` 56、`aes_inverse` 60、`rc4` 76、`perm` 113、`des_schedule` 120、`des_inverse` 132、`vector` 146 | Microtools → 短测试向量的本地确定性函数 |

<a id="rpc"></a>

## 4　从 RPC 到运行时处理函数

在空白临时 ProjectHub 上读取实际绑定的 management 和 handlers，与 contract.json 的方法集合核对，交集外差异为 0。下表是入口定位，不代表 78 种业务在所有权限下都成功。左侧是契约名，中间是绑定对象。末列为桌面非生成 TS 中首次直接调用该方法的位置，动态调用、外部宿主、Rust 代理和间接分派可能不出现。

| RPC | 运行时目标 | 文件和行号 | 直接桌面调用点 |
|---|---|---|---|
| `project.list` | `ProjectHub.list` | [D/project_hub:151](../../services/daemon/forendock/project_hub.py#L151) | `F/projects:13` |
| `project.create` | `ProjectHub.create` | [D/project_hub:155](../../services/daemon/forendock/project_hub.py#L155) | `F/projects:123` |
| `project.open` | `ProjectHub.open` | [D/project_hub:166](../../services/daemon/forendock/project_hub.py#L166) | `F/projects:91` |
| `project.edit` | `ProjectHub.edit` | [D/project_hub:173](../../services/daemon/forendock/project_hub.py#L173) | `F/projects:122` |
| `project.archive` | `ProjectHub.archive` | [D/project_hub:182](../../services/daemon/forendock/project_hub.py#L182) | `F/projects:113` |
| `project.delete` | `ProjectHub.delete` | [D/project_hub:192](../../services/daemon/forendock/project_hub.py#L192) | `F/projects:107` |
| `project.export` | `export_case` · 先固定案件 | [D/case_package:83](../../services/daemon/forendock/case_package.py#L83) | `F/projects:109` |
| `project.demo` | `ProjectHub.demo` | [D/project_hub:211](../../services/daemon/forendock/project_hub.py#L211) | `F/projects:86` |
| `settings.get` | `SettingsCenter.get` | [D/settings:78](../../services/daemon/forendock/settings.py#L78) | `F/desk:178`、`F/tools:239` |
| `settings.update` | `SettingsCenter.update` | [D/settings:86](../../services/daemon/forendock/settings.py#L86) | `F/tools:369`、`F/workbench:426` |
| `settings.reset` | `SettingsCenter.reset` | [D/settings:103](../../services/daemon/forendock/settings.py#L103) | `F/tools:375` |
| `job.list` | `ProcessingCore.list` | [D/engine:149](../../services/daemon/forendock/engine.py#L149) | `F/desk:179` |
| `job.cancel` | `ProcessingCore.cancel` | [D/engine:286](../../services/daemon/forendock/engine.py#L286) | `F/projects:208` |
| `job.retry` | `ProcessingCore.retry` | [D/engine:294](../../services/daemon/forendock/engine.py#L294) | `F/projects:209` |
| `imports.scan` | `ProcessingCore.scan` | [D/engine:680](../../services/daemon/forendock/engine.py#L680) | `F/projects:126` |
| `analysis.search` | `EntityIndex.search` | [D/entities:132](../../services/daemon/forendock/entities.py#L132) | `F/analysis:170`、`F/viewer:130` |
| `analysis.detail` | `EntityIndex.detail` | [D/entities:151](../../services/daemon/forendock/entities.py#L151) | `F/analysis:334` |
| `analysis.stats` | `EntityIndex.stats` | [D/entities:169](../../services/daemon/forendock/entities.py#L169) | `F/desk:178` |
| `analysis.timeline` | `Timeline.search` | [D/timeline:95](../../services/daemon/forendock/timeline.py#L95) | `F/timeline:23` |
| `mobile.inventory` | `MobileService.inventory` | [M/service:68](../../services/daemon/forendock/mobile/service.py#L68) | `F/mobile:156` |
| `mobile.messages` | `MobileService.messages` | [M/service:87](../../services/daemon/forendock/mobile/service.py#L87) | `F/mobile:176` |
| `mobile.history` | `MobileService.history` | [M/service:131](../../services/daemon/forendock/mobile/service.py#L131) | `F/mobile:190` |
| `mobile.diff` | `MobileService.diff` | [M/service:140](../../services/daemon/forendock/mobile/service.py#L140) | `F/mobile:183` |
| `mobile.trace` | `MobileService.trace` | [M/service:165](../../services/daemon/forendock/mobile/service.py#L165) | `F/mobile:295` |
| `mobile.decide` | `MobileService.decide` · registered_only | [M/service:174](../../services/daemon/forendock/mobile/service.py#L174) | `F/mobile:429` |
| `mobile.template` | `MobileService.template` | [M/service:232](../../services/daemon/forendock/mobile/service.py#L232) | `F/mobile:486` |
| `mobile.ledger` | `MobileService.ledger` | [M/service:280](../../services/daemon/forendock/mobile/service.py#L280) | `F/mobile:654` |
| `mobile.benchmark` | `MobileService.benchmark` | [M/service:304](../../services/daemon/forendock/mobile/service.py#L304) | `F/mobile:661` |
| `micro.run` | `Microtools.run` | [D/microtools:215](../../services/daemon/forendock/microtools.py#L215) | `F/micro:75` |
| `tools.native` | `catalog` | [D/builtins:70](../../services/daemon/forendock/builtins.py#L70) | `F/tools:245` |
| `tools.launch` | `ProcessingCore.external` · launch | [D/engine:397](../../services/daemon/forendock/engine.py#L397) | `F/tools:207` |
| `tools.run` | `ProcessingCore.external` · run | [D/engine:397](../../services/daemon/forendock/engine.py#L397) | `F/tools:208` |
| `tools.all` | `ToolHub.probe_all` | [D/tool_hub:208](../../services/daemon/forendock/tool_hub.py#L208) | `F/tools:393` |
| `report.preview` | `Reports.preview` | [D/reports:145](../../services/daemon/forendock/reports.py#L145) | `F/answers:212` |
| `case.status` | `CaseWorkspace.status` · 当前时区 | [D/workspace:310](../../services/daemon/forendock/workspace.py#L310) | `F/desk:97` |
| `case.import` | `ProcessingCore.submit` | [D/engine:153](../../services/daemon/forendock/engine.py#L153) | `F/desk:400` |
| `job.get` | `ProcessingCore.get` | [D/engine:140](../../services/daemon/forendock/engine.py#L140) | `F/projects:203` |
| `manifest.get` | `EntityIndex.manifest` | [D/entities:177](../../services/daemon/forendock/entities.py#L177) | — |
| `vfs.list` | `CaseWorkspace.nodes` | [D/workspace:412](../../services/daemon/forendock/workspace.py#L412) | `F/desk:179`、`F/mobile:162`、`F/tools:73`、`F/workbench:194` |
| `vfs.resolve` | `CaseWorkspace.resolve_rpc` | [D/workspace:404](../../services/daemon/forendock/workspace.py#L404) | `F/desk:205` |
| `events.poll` | `CaseWorkspace.poll` | [D/workspace:295](../../services/daemon/forendock/workspace.py#L295) | `F/desk:263` |
| `tools.list` | `ToolHub.list` | [D/tool_hub:190](../../services/daemon/forendock/tool_hub.py#L190) | `F/tools:92` |
| `tools.probe` | `ToolHub.probe` | [D/tool_hub:197](../../services/daemon/forendock/tool_hub.py#L197) | `F/tools:391` |
| `tools.set_path` | `ToolHub.set_path` | [D/tool_hub:175](../../services/daemon/forendock/tool_hub.py#L175) | `F/tools:389` |
| `clue.add` | `Blackboard.add` | [D/board:28](../../services/daemon/forendock/board.py#L28) | `F/desk:439` |
| `clue.list` | `Blackboard.list` | [D/board:37](../../services/daemon/forendock/board.py#L37) | `F/desk:180` |
| `clue.delete` | `Blackboard.delete` | [D/board:40](../../services/daemon/forendock/board.py#L40) | `F/workbench:379` |
| `review.list` | `Blackboard.reviews` | [D/board:58](../../services/daemon/forendock/board.py#L58) | `F/desk:180` |
| `review.update` | `Blackboard.update` | [D/board:72](../../services/daemon/forendock/board.py#L72) | `F/workbench:388` |
| `archive.unlock` | `ProcessingCore.unlock` | [D/engine:174](../../services/daemon/forendock/engine.py#L174) | `F/workbench:367` |
| `disk.extract` | `ProcessingCore.extract` | [D/engine:184](../../services/daemon/forendock/engine.py#L184) | `F/analysis:363` |
| `focus` | `Collaboration.focus` | [D/collaboration:15](../../services/daemon/forendock/collaboration.py#L15) | — |
| `human.ask` | `Collaboration.ask` | [D/collaboration:67](../../services/daemon/forendock/collaboration.py#L67) | `F/workbench:410` |
| `human.get` | `Collaboration.get` | [D/collaboration:93](../../services/daemon/forendock/collaboration.py#L93) | `F/desk:416` |
| `human.list` | `Collaboration.list` | [D/collaboration:90](../../services/daemon/forendock/collaboration.py#L90) | `F/desk:181` |
| `human.cancel` | `Collaboration.respond` · 无回复文本 | [D/collaboration:103](../../services/daemon/forendock/collaboration.py#L103) | `F/workbench:413` |
| `human.respond` | `Collaboration.respond` | [D/collaboration:103](../../services/daemon/forendock/collaboration.py#L103) | `F/workbench:415` |
| `questions.import` | `Questions.ingest` | [D/questions:100](../../services/daemon/forendock/questions.py#L100) | `F/answers:161` |
| `questions.list` | `Questions.list` | [D/questions:122](../../services/daemon/forendock/questions.py#L122) | `F/desk:181` |
| `gate.compute` | `AnswerGate.compute` | [D/gate:92](../../services/daemon/forendock/gate.py#L92) | `F/timeline:90` |
| `answer.verify` | `Questions.verify` | [D/questions:161](../../services/daemon/forendock/questions.py#L161) | `F/answers:185` |
| `answer.submit` | `Questions.submit` | [D/questions:165](../../services/daemon/forendock/questions.py#L165) | `F/answers:193` |
| `answer.list` | `Questions.answers` | [D/questions:127](../../services/daemon/forendock/questions.py#L127) | `F/answers:211` |
| `sql.schema` | `DatabaseService.describe` | [N/database:226](../../services/daemon/forendock/native/database.py#L226) | `F/database:23` |
| `sql.query` | `DatabaseService.query` | [N/database:263](../../services/daemon/forendock/native/database.py#L263) | `F/database:116` |
| `sql.finance` | `DatabaseService.finance` | [N/database:266](../../services/daemon/forendock/native/database.py#L266) | `F/database:121` |
| `vm.detail` | `Simulation.detail` | [D/simulation:104](../../services/daemon/forendock/simulation.py#L104) | `F/tools:194` |
| `vm.plan` | `Simulation.plan` | [D/simulation:30](../../services/daemon/forendock/simulation.py#L30) | `F/tools:189` |
| `vm.list` | `Simulation.list` | [D/simulation:121](../../services/daemon/forendock/simulation.py#L121) | `F/tools:92` |
| `vm.control` | `Simulation.control` | [D/simulation:124](../../services/daemon/forendock/simulation.py#L124) | `F/tools:198` |
| `skills.list` | `AgentBridge.skills` | [D/agents:83](../../services/daemon/forendock/agents.py#L83) | `F/tools:246` |
| `skills.get` | `AgentBridge.skill` | [D/agents:87](../../services/daemon/forendock/agents.py#L87) | `F/tools:403` |
| `agent.command` | `AgentBridge.command` | [D/agents:135](../../services/daemon/forendock/agents.py#L135) | `F/terminal:115` |
| `agent.setup` | `AgentBridge.setup` | [D/agents:93](../../services/daemon/forendock/agents.py#L93) | `F/tools:377`、`F/workbench:431` |
| `agent.task` | `AgentBridge.task` | [D/agents:190](../../services/daemon/forendock/agents.py#L190) | `F/workbench:440` |
| `agent.list` | `AgentBridge.list` | [D/agents:199](../../services/daemon/forendock/agents.py#L199) | `F/desk:181` |
| `agent.update` | `AgentBridge.update` | [D/agents:204](../../services/daemon/forendock/agents.py#L204) | `F/workbench:436` |
| `report.export` | `Reports.export` | [D/reports:175](../../services/daemon/forendock/reports.py#L175) | `F/desk:367` |

补充关注 `D/service.py:37–113` 中 tools.run / launch 和 case.status 使用闭包，mobile.decide 通过 `M/service.py:211` 的预绑定方法限制来源。human.cancel 与 human.respond 共用处理逻辑。`D/project_hub.py:107–149` 在调用服务前检查案件范围。vfs.resolve 和 sql.schema 在 Rust 的控制路径也有直接调用。

<a id="s11"></a>

## 5　内置导航和实际实体种类

`D/builtins.py:18–74` 定义 24 项。`F/tools.ts:317–330` 的 openNative 调用 `F/workbench.ts:99–105` 的 setTrack 或切到专门面板。设赛道项在 `F/analysis.ts:157–185` 新建过滤条件，再由 `D/entities.py:132–150` 查当前事实。**S11 的数字是后端按相同条件取至末页的实体数**，未计入按钮点击。全赛道入口含签名和摘要，不同卡片可命中同一实体。

| 内置 ID 和名称 | 实际过滤或面板 | S11 命中 | 生产位置 | 操作边界 |
|---|---|---:|---|---|
| `builtin-hex-magic` 扇区与文件头 | `ai_forensics.repair` | 1 | `A/__init__:26–42` | 只看鉴伪赛道的修复。全体签名、其他赛道的修复及 Hex 窗口另查 |
| `builtin-binwalk-lite` 嵌套结构与切分 | `scan` | — | `D/microtools:162–210` | Micro.scan 或 carve，手选文件后执行 |
| `builtin-codec-hash` 哈希与 CRC | `hash` | — | `D/microtools:73–90、D/engine:316–386` | 文本或本案文件，后台复算为 job |
| `builtin-codecs` 编码转换 | `codec` | — | `D/microtools:107–134` | Micro.codec，短文本 |
| `builtin-clocks` 时间基准 | `time` | — | `D/microtools:135–161` | Micro.time，显式时基 |
| `builtin-office-meta` 办公文档 | `computer.office` | 1 | `A/computer:258–297,385–391` | 只取 office，PDF 和 OLE 为其他种类 |
| `builtin-os` 操作系统 | `computer.os` | 2 | `A/computer:390–409` | 只取发行信息。Windows 事件、注册表及 boot_log 另查 |
| `builtin-ai-model-inspector` 本地 AI 模型 | `computer.model` | 2 | `A/computer:409–429` | GGUF 和 Safetensors。ollama、model_manifest 和 local_chat 另查 |
| `builtin-android-parser` Android ABX | `mobile.abx` | 1 | `A/__init__:47–48、A/mobile:229–246` | 仅 ABX 摘要。android_package / boot / build 须换筛选 |
| `builtin-ios-backup` iOS 备份还原 | `mobile.ios_file` | 1 | `A/mobile:131–136、M/ios_harmony:44–69` | 每个符合条件的批最多前三项。完整映射见移动观察 |
| `builtin-harmony-parser` 鸿蒙应用 | `mobile.harmony_module` | 2 | `A/mobile:55–109` | 只取模块。arkdata 与偏好为不同类型 |
| `builtin-sqlite-recovery` SQLite 删除残留 | `mobile.residual` | 3 | `A/mobile:163–172、M/service:131–139` | 每次 _emit_pages 最多三项。已保存的历史和其他候选在 mobile.history |
| `builtin-sqlite-workbench` SQLite 与资金核算 | `sql` | — | `F/database:20–44、N/database:226–267` | 数据库标签，授权后调原生分页 |
| `builtin-ops-topology` 站点与容器 | `server.web` | 3 | `N/configs:229–284、A/server:334–339` | 只看 web。Docker、服务依赖、代理另查 |
| `builtin-llm-vectordb` 模型服务与向量文档 | `server.document` | 5 | `A/server:212–252,324–348` | 只取 document。llm_service、vector_store、prompt 不在此过滤结果 |
| `builtin-rdbms-domestic` 数据库实例 | `server.rdbms` | 4 | `A/server:313–324,355–360` | 只取配置，sql_dump 为单独类型 |
| `builtin-pe-elf-cff` 程序静态画像 | `binary_program · 全类` | 18 | `A/binary_program:206–220、A/__init__:63–68` | 赛道全部实体，含签名、节与静态摘要 |
| `builtin-crypto-recipes` 已知参数校验 | `vector` | — | `D/microtools:215–251、N/vectors:1–177` | 仅人工给定短向量 |
| `builtin-volume-detector` 密封项复核 | `review` | — | `A/__init__:64–86、D/board:46–80` | 切左栏复核队列，不即时运行新的识别 |
| `builtin-pcap-engine` 离线流量 | `network_pcap · 全类` | 43 | `A/network_pcap:248–360` | 赛道全量分页，未呈现任意流正文 |
| `builtin-iov-can-edr` CAN 与 EDR | `iov_can · 全类` | 56 | `A/iov_can:242–386` | 包含矩阵、复核和已选事件窗口 |
| `builtin-ai-authenticity` AI 鉴伪与溯源 | `ai_forensics · 全类` | 35 | `A/ai_forensics:185–337` | 包含音频、基础签名和各类声明 |
| `builtin-audio-inspector` 音频结构 | `ai_forensics.audio` | 2 | `A/ai_forensics:284–337` | 音频实体。WAV 频谱要去文件查看器 |
| `builtin-sim-planner` 无损仿真方案 | `vm` | — | `F/tools:180–214、D/simulation:30–161` | 切换预演页，不启动真实系统 |

例如 S11 中有 2 条 os，还另有 4 条 registry、2 条 windows_event 和 1 条 boot_log。办公卡片返回 1 条 office，另有 1 条 pdf。站点卡片命中 3 条 web，另有 2 条 docker 和 2 条 service_link。卡片所描述的范围比直接筛选宽。若按卡片命中数量判定整案覆盖，会低估部分数据。

<a id="build"></a>

## 6　构建、测试、样本和配置

| 文件 | 入口与作用 |
|---|---|
| `fdock`、`S/fdock.py`、`forendock-daemon`、`services/daemon/pyproject.toml` | CLI 走隔离脚本到 D/cli.main，服务可独立从 D/server.main 启动 |
| `S/verify.sh`、`S/check.py`、`S/protocol.py` | 主门禁、静态和 Git 检查、契约类型生成检查。在临时副本验证，分母见 06 |
| `apps/desktop/package.json`、`tsconfig.json`、`build.mjs`、`static/`、`S/check_dist.py` | 桌面本地 TypeScript 编译和资源发布、校验。静态入口、CSS 与 SVG 在 apps/desktop/static 下 |
| `S/build_native.py`、`S/build_icons.mjs`、`apps/desktop/src-tauri/Cargo.toml` 及 `Cargo.lock` | rustc、Cargo、原生窗和图标检查。`host/Cargo.toml`、`host/build.rs`、`host/tauri.conf.json` 与 host/icons 属于可选工程 |
| `S/start_dev.sh`、`S/start_dev.py`、`S/desktop_process.py` | supervise、start_daemon、start_preview，选择桌面、调试浏览器或可选宿主 |
| `S/package_desktop.sh`、`S/package_desktop.py` | resources、make_app、publish_build、check_demo_index、smoke_test。本机 .app 分发与自检 |
| `S/gen_fixtures.py`、`S/fixture_tracks.py` | generate、publish、fixture_hash 和各赛道数据构造，确定性清单在测试副本生成 |
| `S/fixture_audio.py`、`S/fixture_blf.py`、`S/fixture_disks.py`、`S/fixture_windows.py` | 专项 WAV、BLF、FAT、Hive、EVTX 微型样本和可变构造器 |
| `S/ui_test.py`、`S/ui_test.mjs`、`S/ui_actions.mjs`、`S/ui_spectrum.mjs` | main → 隔离的 daemon/preview 和浏览器 → exercise / exerciseMobile / exerciseMobileConflict / exerciseSpectrum，另有 WebKit 宿主自检 |
| `S/verify_large.py`、`S/verify_mobile_perf.py` | SparseImage 与 run_benchmark，后者含 ingest、queries、incremental、cancel、measure_memory，规模与口径见 06 |
| `T/live_session.py`、`T/viewer.mjs`、`T/test_*.py`、`T/mobile_*_cases.py` | 跨进程命令、本地查看器及实际发现的用例，逐文件统计见 [06](06_PERFORMANCE_AND_TESTS.md) |
| `skills/*/SKILL.md`、`docs/DECISIONS.md`、`docs/TOOLCHAIN.md`、`ForenDock-Mobile-Gap-Plan.md` | 操作说明、决策和候选产品。只作定位线索，判断依赖可达代码和测试 |

**检索口径。** 逐一核对全部 205 个跟踪条目的角色，源码重点是 72 个服务 Python 模块、17 个 TS 文件、bridge、可选宿主、原生窗口、运行脚本及测试。二进制图标和界面示意只作资源清单项，不作为功能证据。76 个方法在非生成前端能找到直接方法名字面量。另两项 focus、manifest.get 可由终端或宿主间接调用，不能仅据字面量推断按钮或实际使用次数。

<a id="current"></a>

## 7　工作区版行号与行为变化

`7e91e11` 是唯一提交锚点。第二份快照另有 28 个跟踪文件的未暂存差异。下表行号只供这份 3.22 快照使用。用路径、类名与函数名联合定位，原位置继续编辑后应重新核查。

| 对应模块 | 3.22 快照定位 | 变化与解释 |
|---|---|---|
| SYS01、QA01–02 | `apps/desktop/build.mjs:10–61`、`scripts/verify.sh:8–21`、`scripts/start_dev.sh`、`scripts/package_desktop.sh`、PLAN.md | 运行时探测与已有前端产物识别。计划只作变更背景 |
| FMT25、PER12 | `A/__init__.py:10` | VERSION 3.22。现有缓存键含分析版本，不代表逐插件版本管理 |
| AG20、UI24、IN15 | `D/board.py:13–42`、`D/service.py:21–110`、`D/engine.py:174–218` | 备注验收范围扩大，并有新增的归档联动。Service 初始化中的新增行使 04 命令表里 service 注册行整体加 1，project_hub 行不变 |
| PER09、DAT18 | `D/engine.py` 的 retry 329、external 432、_parse 537、_run 595、scan 715 | 原 184 行以后的定义整体后移 35 行。S15 中的警告与发布路径对应 537–590、684–695。M/store 和 M/invalidation 未变 |
| SQL32、AND04 | `N/database.py:26–34,72–85,126–136`、`N/media.py:21–22,116–155` | 普通表投影与 ABX 改名组差异见 [05](05_DATA_MODEL.md#current) |
| DAT14–15、TRK02–03 | `N/configs.py:29–48,155–168,228–282`、`A/computer.py:135–185,385`、`N/hive.py:190–202`、`A/server.py:187–238,340–344` | 配置、命令、客户端字段、注册表文本、文档和提示词投影变化 |
| DAT16–17 | `N/pcap.py:38–48`、`A/network_pcap.py:232–246`、`A/ai_forensics.py:89–111,183–224` | 部分协议文本和图像标签处理改变，仍有编码和大小条件 |
| QA01 | `T/test_archive_ingest.py`、`T/test_archives.py`、`T/test_computer.py`、`T/test_database.py`、`T/test_media.py`、`T/test_network_analysis.py`、`T/test_pcap.py`、`T/test_server_analysis.py`、`T/test_service.py`、`T/test_windows.py` | 10 个测试文件改变，测试数量不变。两版的断言统计见 [06](06_PERFORMANCE_AND_TESTS.md#current) |
