# PLAN.md — 证枢 (ForenDock) 无人值守长任务实施计划

> **执行定位**：本计划专为 Coding Agent（Codex）**无人值守连续长任务开发**设计。
> **最高原则**：
> 1. **全程自主决策**：开发过程中遇到任何未尽细节或技术权衡，**无需停下询问人工**，一律按推荐最佳实践直接拍板实施，并将关键设计补充记录到 `docs/DECISIONS.md`。
> 2. **宿主机零安装红线**：**严禁在当前操作系统安装任何外部取证工具、系统软件或驱动**（暂缓一切系统安装，外部工具仅做分类注册表、状态探测、Adapter 封装与 Mock 测试桩；代码编写本身不受任何限制，鼓励大力编写纯代码原生解析器）。
> 3. **Git 单主干纪律**：保持 `main` 分支干净线性演进；若使用 `tmp/<slug>` 临时分支做隔离实验，验证通过后必须立即合并回 `main` 并删除临时分支，严禁残留多分支。

## 一、核心架构蓝图（给 Codex 的全局边界与发挥空间）

### 1. 不可动摇的四个架构边界
- **双进程分离 + 零传输压力**：
  - `apps/desktop`（Tauri 2 Rust + React 19 + TypeScript + Dockview 工作台，最左侧带一级页面导航侧边栏）；
  - `services/daemon`（Python 3.12 独立后台守护进程，暴露本地 IPC 服务 + `fdock` CLI 命令 + `fdock mcp` 标准 MCP 接口）；
  - 本地 IPC（Unix Domain Socket / Windows Named Pipe）**只传 KB 级 JSON-RPC 控制消息与 `vfs://` 路径指针**；重数据查看（大文件 Hex、百万行 SQLite、本地原图）由桌面端本地文件/分页接口直读。
- **借壳现成 CLI Agent（不重复造 LLM 循环轮子）**：
  - 右栏通过内嵌终端/会话桥接器兼容 **Pi、Claude Code、Codex CLI、OpenCode**；
  - 外部 Agent 调用 `fdock` CLI 或 MCP 时，`fdock` 通过本地 IPC 与 `forendock-daemon` 交互，驱动工作台自动跳转视图、更新线索黑板或弹出**人工多模态识图卡片（`ask-human` 阻塞挂起 → 人类在 UI 提交 → 唤醒返回 `stdout`）**。
- **0-LLM 极速确定性预处理流水线（Fast Pipelines）**：
  - 导入检材即由纯代码 DAG 并发完成固定套路处理，产出结构化《案件全景清单 (`case_manifest.json`)》，绝不浪费大模型轮次去跑固定初始化流程。
- **取证只读与仿真差分保护**：
  - 原始检材 100% 只读；所有修复文件、解密库输出到 `workspace/derived/`；虚拟机仿真配置生成器强制采用 `qcow2` COW 差分盘并在重置密码前先备份原 `/etc/shadow`。

### 2. 留给 Codex 自由发挥与重点补强的空间
以下模块鼓励 Codex 结合“数证杯”实战需求自主设计、扩充细节与优化体验：
- **Tier 0 纯代码免依赖取证引擎扩充**：既然当前暂不在系统安装重型外部软件，鼓励充分用纯 Python / Rust 原生代码实现高频内置解析器——例如：**魔改/损坏文件头自动识别与派生修复**、**Android 12+ `ABX\x00` 二进制 XML 纯代码转明文**、**JPEG EXIF GPS 经纬度纯代码提取**、**PCAP/PCAPNG 纯代码包头耗时与 HTTP/TCP 明文流提取**、**Linux 宝塔面板/Nginx/Docker `config.v2.json` 离线配置提密**、**ZIP/归档线索黑板密码池自动撞库**、**SQLite 只读 SQL 资金流水核算沙箱**等，让系统在零外部依赖下就具备强大的真实解题能力！
- **工作台人机协同交互细节**：自由设计更顺手的快捷键、深链接协议（`vfs://`、`db://`、`pcap://`、`vm://`）、赛题看板过滤、证据链快照绑定及竞赛 Writeup 自动导出模板。
- **竞赛 `SKILL.md` 技能流丰富度**：在 `skills/` 下自主规划并编写结构严谨、针对数证杯高频题型的 SOP 技能包。
- **本地环境自适应构建与验证**：检查当前机器已有的工具链（如 `python3`、`node`/`npm`、`rustc`/`cargo` 版本），灵活组织脚本与依赖，确保 `./scripts/verify.sh` 能在当前机器无阻塞跑通。

## 二、分阶段里程碑与验收清单（Codex 按序推进并实时勾选）

每完成一个里程碑，请直接在本文档将对应 `[ ]` 更新为 `[x]`，运行 `./scripts/verify.sh` 通过后在 `main` 提交清晰的阶段 Commit，并**不间断自动进入下一阶段**。

### Milestone 0：工程底座、IPC 协议契约与微缩全真测试检材 (`M0`)
- [x] 初始化仓库基础结构（`apps/desktop`、`services/daemon`、`packages/protocol`、`skills`、`docs`、`scripts`、`tests/fixtures`）与 `.gitignore`（忽略派生工作区、构建产物与虚拟环境）。
- [x] 在 `packages/protocol/` 定义前后端共享的本地 IPC JSON-RPC 2.0 协议规范与模型（涵盖案件管理、VFS 节点同步、线索黑板增删、工作台视图聚焦 `FOCUS_ARTIFACT`、人工多模态协查挂起/回传 `ASK_HUMAN_VISION`、仿真操作锁切换、赛题与机评格式门禁状态）。
- [x] 编写 **`scripts/gen_fixtures.py` 微缩合成检材生成器**：用纯 Python 标准库在 `tests/fixtures/` 动态生成一套体积小但结构真实的综合测试检材包（包含：魔改文件头的图片、Android `ABX\x00` 二进制 XML 配置文件、含聊天与涉案流水的 SQLite 库、受密码保护的加密 ZIP 账单、模拟宝塔与 Docker `config.v2.json` 的服务器目录归档、含 HTTP 请求与时间元数据的微型 `.pcap` / `.pcapng`）。
- [x] 建立一键自动化验收脚本 `./scripts/verify.sh`（自动校验分支整洁度、协议一致性、Python 测试与前端/桌面代码静态检查）。

### Milestone 1：Python 独立守护进程、工具注册表与全局线索黑板 (`M1`)
- [x] 实现 `services/daemon` 核心守护进程与跨平台本地 IPC 服务端（Unix Domain Socket / Named Pipe，加上面向本地调试的轻量回环传输抽象，确保零大文件字节传输）。
- [x] 按照 `docs/TOOLCHAIN.md` 实现**六大类外部工具注册表与能力探测器（`ToolRegistry`）**：输出结构化工具分类清单、安装状态、版本探测接口与 Mock 执行器桩（绝不实际执行任何系统安装命令）。
- [x] 实现**案件工作区管理器（`CaseWorkspace`）**与**只读 VFS 路径映射器**：强制区分 `raw_evidence`（只读）、`derived`（派生明文/修复件）与 `overlays`（差分盘配置）。
- [x] 共享黑板增删、检索、持久化事件与幂等人工复核队列。密封归档只记录状态。
- [ ] 原目标保留，未实现密码尝试。实现**全局共享线索黑板（`Blackboard`）与后台自动密码撞库监听器**：每当人或 Agent 向黑板写入新疑似密码/密钥，自动触发待解密队列（如合成检材中的加密 ZIP）异步尝试解锁，解锁成功后自动挂载入 VFS 并向 IPC 广播事件。

### Milestone 2：极速确定性流水线（0-LLM Fast Pipelines）与 Tier 0 原生解析引擎 (`M2`)
- [ ] 实现检材导入后的并发 DAG 极速预处理引擎（不调大模型，秒级生成 `case_manifest.json` 全景索引）：
  - `Pipe-Disk & Server`：归档/目录树扫描、高熵加密文件识别入队、Linux 时区/历史命令/宝塔面板配置/Docker 离线容器拓扑快提。
  - `Pipe-Mobile & FileFix`：魔改文件头检测与派生修复、Android `ABX\x00` 二进制 XML 自动转明文索引、JPEG EXIF GPS 经纬度解析、APK 清单与 `classes.dex`/`.so` 硬编码 URL/IP/密钥快扫（`jadx` 未安装时自动走内置字节提取器）。
  - `Pipe-Pcap`：纯代码解析 `.pcap`/`.pcapng` 抓包耗时秒数、OS 注释、协议统计与 HTTP/TCP 关键会话提取（兼容未来平滑切换至 `capinfos`/`tshark` Adapter）。
  - `Pipe-DB & Gate`：只读 SQLite 分页查询与涉案资金精确 SQL 核算沙箱，以及**机评答案格式门禁（`AnswerGate`）**（支持 `UTC → UTC+8` 时区对齐校验、Python SHA-256/MD5 精确切片校验、题干答案格式正则匹配）。
  - `Pipe-VM-Plan`：生成无损 QEMU COW 差分盘启动方案、原 `/etc/shadow` 自动备份逻辑与虚拟网桥配置单（当宿主机未安装 QEMU 时支持 Dry-Run 方案预演与状态展示）。
- [ ] 使用 `M0` 的微缩合成检材跑通全套流水线端到端自动化测试。

### Milestone 3：`fdock` CLI / MCP 双模工具入口与人机协查挂起闭环 (`M3`)
- [ ] 实现统一的 `fdock` 命令行工具（以及同源的 `fdock mcp` 标准 stdio MCP Server 模式），控制在 20 个以内高内聚命令/工具，全部遵循**四段式返回结构**（`summary`、`data` ≤ 4,000 tokens、`artifact_path`、`hints`）。
- [ ] 打通旁路人机协同核心命令：
  - `fdock focus <vfs_uri>`：通知 UI 工具台同步打开并高亮目标文件/表行/偏移量；
  - `fdock clue add/list`：读写共享线索黑板并触发撞库；
  - `fdock ask-human`：提交筛缩后的候选图片路径与问题至 Daemon，挂起等待 IPC 人工回传结果（支持非阻塞题号协程并发与测试模式模拟人工响应）；
  - `fdock answer submit/verify`：过机评格式与时区门禁并绑定证据链快照（原始文件 SHA-256 + 命令 + 偏移/行号）。
- [ ] 实现外部 CLI Agent 宿主适配器配置生成（为 `Codex CLI`、`Claude Code`、`OpenCode`、`Pi` 自动生成案件工作区下的 MCP 配置与上下文引导文件）。

### Milestone 4：桌面客户端 UI 架构落地（一级侧边栏 + 多区协同工作台） (`M4`)
- [ ] 搭建 `apps/desktop`（Tauri 2 + React + TypeScript）完整前端与本地高速只读数据桥接层（若本机具备 Rust/Tauri 工具链则连同 `src-tauri` 零拷贝 Hex/SQLite 命令一并实现并编译检查；若环境受限也需完整编写 `src-tauri` Rust 源码与前端优雅本地 IPC/Mock 桥接，确保架构 100% 完整无阉割）。
- [ ] 完整实现**最左侧一级页面导航侧边栏（Activity Bar）**与五大核心页面：
  1. **勘验工作台（Workbench）**：顶部全局状态栏（时区基准、`跟随 Agent 视角` 开关、Daemon 连接指示）+ 左栏（只读 VFS 检材树 + 实时线索黑板录入/撞库反馈）+ 中栏多标签工作台（**多模态人工协查卡片面板**、**SQLite 只读分页表格与右键 `@发给Agent`**、**Hex 与 ABX 明文双栏对比视图**、**仿真同屏与键鼠互斥锁面板**）+ 右栏（内嵌 CLI Agent 终端/任务流面板，支持一键选择 Pi / OpenCode / Claude Code / Codex CLI 及任务状态追踪）。
  2. **赛题与答题卡（Questions & Gate）**：赛题导入、题干格式正则自动提取、各题进度与 `WAITING_HUMAN` 角标提醒、标准机评答案导出。
  3. **仿真集群中心（VM Hub）**：多节点网段拓扑、COW 差分盘保护状态、快照回滚与同屏接管控制。
  4. **工具链与 Skill 库（Toolchain & Skills）**：按 `docs/TOOLCHAIN.md` 六大分类可视化展示 Tier 0 内置引擎与 Tier 1 外部工具探测清单、自定义路径配置及已加载的 `SKILL.md` 详情。
  5. **证据链与 WP 导出（Report & Writeup）**：按题号审阅证据链快照并一键导出结构化 Markdown 竞赛 Writeup。

### Milestone 5：竞赛 `SKILL.md` 技能库体系、全链路联调与文档收口 (`M5`)
- [ ] 在 `skills/` 下编写不少于 6 套高质量中文竞赛取证 `SKILL.md` 技能包（`case-bootstrap`、`crypto-cracker`、`mobile-app-triage`、`server-finance-audit`、`pcap-attack-chain`、`multimodal-handoff`、`answer-gate`），明确触发条件、`fdock` 调用序列、反取证降级策略与时区/格式核查清单。
- [ ] 跑通“导入微缩综合检材 → 0-LLM 极速流水线自动建档 → 人工识图卡片回传密码 → 黑板自动撞库解锁加密 ZIP → SQL 核算流水 → `AnswerGate` 校验导出答案与 Writeup”全链路端到端集成测试。
- [ ] 完善 `docs/DECISIONS.md`（汇总自主设计决策）与启动说明，执行最终 `./scripts/verify.sh` 与 Git 分支清理检查，确保仓库只保留干净可运行的 `main` 分支。
