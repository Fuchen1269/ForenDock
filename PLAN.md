# PLAN.md — 证枢 (ForenDock) 全量核心架构与七大赛道无人值守实施计划 (v2)

## 本轮交付状态

六个核心子系统、七赛道演示和九套技能已接到同一条本地工作流。运行 `./scripts/start_dev.sh` 或打开本机构建的 `apps/desktop/out/ForenDock.app`。使用方法见 [README](README.md)，适配策略见 [工具清单](docs/TOOLCHAIN.md)，解析限制与技术决策见 [决策记录](docs/DECISIONS.md)。

- `./scripts/verify.sh --clean` 通过 125 项 Python 测试、5 项 Rust 测试、桌面编译与三种本地启动检查。覆盖 67 个合成样本、8 道演示题、66 个控制方法的注册和技能中的 71 条命令。额外用 20 GiB 和 100 GiB 的稀疏 RAW 核对全长 SHA-256、CRC64 与大偏移读取。
- 当前 macOS 交付为 AppKit/WebKit 窗口与 Rust 数据层。可选 Tauri 2 宿主只完成离线工程校验。未实机验证 Windows 或外部取证软件。虚拟机功能为配置和状态预演。
- Phase 1–3 仍有四个未勾选条目，涉及可复用凭据采集、系统认证文件和口令自动尝试。本地验收覆盖普通字段转译、密封项复核及独立明文回流，不将未实现的功能计入验收。

## v2 制订时的基线与目标

下方基线与需求描述对应 `40c5e58`，实际实现状态以分阶段清单为准。

> **当前仓库基线说明**：仓库已完成 `M0`、`M1` 基础 IPC/单工作区骨架及 `M2` 早期文件头/ABX/EXIF 初步读取，但**距离比赛实战完整度差距极大**——尚缺：**多项目/多案件严格隔离中心、异步 DAG 处理核心、完整工具适配与外部 GUI 联动回流、7 大竞赛考核方向深度数据解析引擎（特别是车联网 CAN/DBC/EDR、AI 鉴伪 C2PA/XMP、服务器 LLM/向量库重构、国产 OS/国产数据库/鸿蒙、PE/APK 程序功能画像、流量文件重组）、全局设置模块，以及真正可编译可交互的完整桌面客户端功能展示 UI**。
>
> **最高执行铁律**：
> 1. **全程无人值守连续开发**：遇到任何技术选型或细节空白，**绝不停下询问人工**，一律按推荐最佳实践直接实现并记录至 `docs/DECISIONS.md`，直至下方 `Phase 1 ~ Phase 6` 全部勾选完成并验收全绿！
> 2. **电子数据取证证据原样呈现（严禁自我阉割或遮盖检材字段！）**：本项目是**合法的数字取证竞赛检材离线分析平台**。解析检材内部的配置文件（如 Android `ABX`、宝塔配置、`.env`、运维工具配置、数据库表）时，**必须 100% 原样完整提取所有 IP、账号、密钥、哈希与字段值，严禁对检材证据做“敏感项遮盖/脱敏”**（修正早期 `media.py` 中的遮盖逻辑）！同时必须完整实现**基于案件线索黑板已知口令的加密 ZIP 归档解锁检验**与已知密钥参数化数据解密（AES/XOR/RC4/Base 全系），所有明文产物输出至 `derived/`。
> 3. **宿主机零安装红线**：**严禁向当前宿主机操作系统安装任何外部软件或驱动**（禁止 `brew`、`sudo`、全局安装或联网下载外部取证二进制）。代码编写无任何限制——外部工具做完整注册表、探测、受控 CLI Adapter、外部 GUI 派生副本唤起与 `imports/` 回流监听；核心解析全部用纯 Python / Rust / TypeScript 原生代码（Tier 0）扎实写透！
> 4. **Git 单主干纪律**：唯一长期分支为 `main`；若建 `tmp/<slug>` 临时分支必须验证后立即合并回 `main` 并删除，任何阶段收尾 `git branch` 只允许存在 `main`。

## 一、必须建全的六大客户端核心子系统

1. **项目与案件隔离机制（`ProjectManager` + 沙箱边界）**
   - 建立顶层项目注册中心（管理多个独立比赛项目/案件：创建、打开切换、重命名、归档封存、删除、导出案件包）。
   - 每个项目拥有物理隔离的独立沙箱目录（`raw_evidence/` 只读登记、`derived/` 派生明文、`overlays/` 仿真差分配置、`imports/` 外部桌面工具产物回流箱、`agent_sessions/` 独立 Agent 上下文、`logs/` 操作审计链、`case.db` 独立状态库 + 独立鉴权句柄），**严禁跨项目 VFS URI 越权访问或线索串扰**。
2. **异步处理核心（`ProcessingCore` / DAG 任务调度引擎）**
   - 建立统一的后台异步作业调度内核：支持任务队列、并发工作池、任务状态机（`QUEUED` / `RUNNING` / `WAITING_HUMAN` / `SUCCEEDED` / `FAILED` / `CANCELLED`）、百分比进度与阶段耗时流式事件（`JOB_PROGRESS`）、任务取消与失败重试、基于文件 SHA-256 的幂等解析缓存。
   - **自动分流总控（Auto-Ingest Pipeline）**：导入文件或目录后，处理核心自动识别检材类别并并发调度对应赛道的解析算子，自动生成并实时刷新《案件全景清单 (`case_manifest.json`)》与统一实体检索库。
3. **七大赛道数据解析核心（`Analyzers` — 忽略无人机，其余七大方向全覆盖）**
   - 在 `services/daemon/forendock/analyzers/` 下按 **计算机取证、手机取证、服务器取证、程序功能分析、网络流量分析、车联网取证、AI 鉴伪** 七大模块构建深度原生解析器（具体考点明细见第二部分 Phase 3），所有提取结果统一沉淀为可检索、可关联、可绑定赛题的结构化证据实体（时间线、配置凭据、数据库表、二进制画像、网络流与提取文件、CAN 物理信号与异常帧、AI 鉴伪溯源结论）。
4. **三模态工具适配核心（`ToolHub` — 覆盖大赛 30 类参考工具）**
   - **内置微工具台（Tier 0）**：哈希（MD5/SHA1/SHA256/SHA512/CRC32/CRC64）、编码互转（Base16/32/58/64/85、Hex、URL、Unicode）、已知密钥加解密（XOR/RC4/ROT/AES/DES 检验）、时间戳全格式互转（Unix/FILETIME/WebKit/Cocoa）、嵌套文件签名扫描提取（`binwalk-lite`）。
   - **受控 CLI 工具适配器（Tier 1A）**：支持参数模板化调用与 Mock 回放测试桩。
   - **外部桌面 GUI 工具联动器与回流箱（Tier 1B）**：面向 VMware、夜神/雷电模拟器、Navicat/SQLite Expert/Fqlite、WinHex、IDA/x64dbg/JADX、VeraCrypt/Passware、Wireshark、R-Studio、CFF Explorer 等桌面软件，生成安全的派生副本打开指令/工程配置（如 `.vmx`），并实时扫描案件 `imports/` 回流目录自动纳管外部工具导出的恢复文件或脱壳样本。
5. **全局与案件设置模块（`SettingsCenter`）**
   - 前后端打通的持久化配置中心：管理默认项目工作区根路径、处理核心并发度、默认竞赛时区（`UTC+08:00`）与答案导出格式、AI Agent 宿主（Codex / Claude Code / OpenCode / Pi）与本地/云端模型端点（Ollama / vLLM URL & Model）、以及八大类 30+ 外部 CLI/GUI 工具自定义路径绑定与一键可用性探测。
6. **完整可运行的功能展示层（`apps/desktop` 完整前端 + `src-tauri` 原生桥接 + 本地一键预览）**
   - **严禁只留空壳类型文件！** 利用本机已有的 Node / TypeScript / Rust / Python 环境（不依赖联网装包也能 100% 构建通过），实现完整的桌面客户端界面体系与 `src-tauri` 原生零拷贝命令层，并提供 `./scripts/start_dev.sh` 一键拉起守护进程与本地桌面工作台界面，支持一键加载“七大赛道全真微缩演示案件”完整交互体验所有功能！

## 二、分阶段实施里程碑（Codex 按序连续攻克并实时勾选 `[x]`）

### Phase 1：项目隔离机制、全局设置模块与异步处理核心 (`P1`)
- [ ] 凭据明文采集。未实现，ABX 普通字段按原值转译，敏感项保留复核提示。
- [x] 扩展 `packages/protocol/contract.json` 并同步生成 `protocol.ts`，完整覆盖多项目管理、设置中心、异步任务流、7 大赛道分析查询、内置微工具、外部工具唤起与 `imports/` 回流、赛题门禁与 `fdock` 协同接口。
- [x] **实现多项目/案件严格隔离中心（`project_hub.py`）**：支持多案件创建、切换、元数据编辑、归档、删除及跨项目 URI 隔离校验；每个案件标配 `raw_evidence/`、`derived/`、`overlays/`、`imports/`、`agent_sessions/`、`logs/` 与独立 `case.db`。
- [x] **实现全局与案件设置中心（`settings.py`）**：持久化管理工作区根目录、并发策略、竞赛时区基准、CLI Agent 宿主与模型端点配置、外部 CLI/GUI 工具路径映射，并通过 RPC 暴露读取/更新/重置接口。
- [x] **实现异步处理核心（`engine.py`）**：构建 DAG 流水线与后台任务池，支持进度流式推送、取消/重试、SHA-256 幂等缓存以及 `imports/` 外部工具回流目录增量扫描入库。

### Phase 2：三模态工具适配层与内置取证微工具台 (`P2`)
- [x] 按最新 `docs/TOOLCHAIN.md` 升级 `ToolHub`（覆盖八大类 30+ 参考工具映射，剔除无人机项）：支持 CLI 受控模板执行、外部桌面 GUI 工具**派生副本安全唤起命令生成**（含 VMware 无损链接克隆 `.vmx` 与 QEMU `qcow2` COW 差分盘方案生成，不执行密码重置）及 Mock 测试桩。
- [x] 实现**内置编码、哈希与已知密钥解密微工具集（`microtools.py`）**：支持 MD5/SHA1/SHA256/SHA512/CRC32/CRC64、Base16/32/58/64/85、Hex/URL/时间戳全格式转换、XOR/RC4/AES-CBC/AES-ECB（纯标准库/纯 Python 实现已知 Key/IV 解密校验）、嵌套文件签名偏移扫描与派生切分提取。
- [x] 密封项复核、黑板事件、独立明文回流与自动解析。
- [ ] 系统认证文件采集或重置。未实现。
- [ ] 实现**线索黑板密码池自动解锁闭环**：当黑板录入新口令或从检材提取到口令时，处理核心自动对待解锁加密 ZIP 归档执行合法口令检验，解锁出的明文文件自动写入 `derived/`、登记入 VFS 并继续触发下游数据解析流水线！

### Phase 3：七大赛道深度数据解析引擎与全真微缩检材升级 (`P3`)
- [x] 升级 `scripts/gen_fixtures.py`，生成覆盖**全部七大考核方向（不含无人机）**的全真微缩竞赛检材包：
  1. **计算机取证检材**：国产系统（UOS / Kylin）版本与日志痕迹、Windows LNK/注册表片段、Xshell/FinalShell/Navicat 连接配置、本地 `GGUF` AI 模型头部文件与本地 AI 对话 SQLite 库、尾部附加隐写与破损头 PNG、受口令保护的加密 ZIP；
  2. **手机取证检材**：Android `ABX` 小众 IM 配置（含示例地址及普通配置字段）、iOS 备份 `Manifest.db` + 哈希文件样本、**鸿蒙 HarmonyOS `.hap`（含 `module.json5` 与 RDB 库）**、含已删除聊天记录残留（Freelist/未分配区）的 SQLite 数据库；
  3. **服务器取证检材**：宝塔 `default.db`/配置 + Nginx 站点 + Docker `config.v2.json`、**Dify/Ollama 大模型服务编排 `.env` 与 Prompt 配置**、**ChromaDB (`chroma.sqlite3`) 本地向量数据库样本**、**国产数据库（达梦 `dm.ini` / 人大金仓 `kingbase.conf`）配置与涉案资金流水库**；
  4. **程序功能分析检材**：构造无执行入口的迷你 **Windows PE (`.exe`) 样本**（含高熵加密节、敏感导入表 API 如 `VirtualAllocEx`/`CreateRemoteThread`/网络 API、资源版本信息）与 Linux ELF / Android DEX 特征样本；
  5. **网络流量分析检材**：含端口扫描、HTTP 目录爆破、**HTTP 文件上传传输（可自动重组还原出载荷文件）**、惰性交互回显与不透明请求特征的 `.pcapng`；
  6. **车联网取证检材**：T-BOX 远程代理配置（含 VIN 码与 TSP 地址）、标准 **`.dbc` 车辆信号矩阵文件** + **`.asc` / `candump` CAN 总线日志**（含碰撞前 5 秒车速/制动/转向 EDR 状态序列，以及高频异常仲裁 ID 注入帧）；
  7. **AI 鉴伪检材**：扩展名伪装图像、内嵌 **C2PA (`c2pa` JUMBF) 创作溯源清单 + ComfyUI/SD 生成参数块 (`tEXt`/`iTXt`) + XMP `AIGC` 标签** 且存在 EXIF 与文件系统时间戳矛盾的合成图像样本。
- [x] 实现 `services/daemon/forendock/analyzers/` 下的 7 大赛道解析器，格式边界见 `docs/DECISIONS.md`。
  - `computer.py`（Windows/国产 OS UOS&Kylin 痕迹、运维工具配置、Office 元数据、隐写/嵌套扫描、GGUF/Safetensors/Ollama 本地 AI 模型检材解析）；
  - `mobile.py`（Android ABX/packages、iOS `Manifest.db` 路径还原、鸿蒙 `.hap`/`module.json5`、SQLite 跨表关联查询与 **Freelist/页内未分配区删除记录恢复**）；
  - `server.py`（启动项排查、宝塔/Docker/Web 站点路由重构、**LLM 服务拓扑重构**、**ChromaDB 原文、FAISS 随附文档和 Qdrant/Milvus 文档导出解析**、MySQL 与 **达梦/金仓国产数据库**配置与流水核算）；
  - `binary_program.py`（**PE / ELF / APK 静态结构与节表熵值加壳判定**、IAT 静态 API 画像、地址和普通字符串常量提取）；
  - `network_pcap.py`（协议统计、DNS/HTTP/TLS SNI 解析、**HTTP 传输文件自动重组落盘**、扫描/重复失败/交互回显/不透明请求线索识别）；
  - `iov_can.py`（**VIN 校验、T-BOX 解析、`.dbc` 解析 + CAN 日志物理信号解码、EDR 碰撞前后车辆状态表还原、异常 CAN 报文注入检测**）；
  - `ai_forensics.py`（魔数伪装校验、EXIF/XMP/IPTC 提取、**C2PA JUMBF 溯源链解析**、SD/ComfyUI/AIGC 生成指纹提取、图像块统计局部异常网格预筛、多源时间戳矛盾溯源）。

- [ ] 批量采集可复用认证材料的样本与算子。未实现。

### Phase 4：`fdock` CLI / MCP 双模入口、赛题门禁与 Writeup 引擎 (`P4`)
- [x] 实现完整的 `fdock` CLI 命令行工具与 `fdock mcp`（标准 stdio JSON-RPC MCP Server），暴露项目切换、极速流水线触发、7 大赛道专项检索、SQL 只读查询、微工具编解码、`focus` 工作台同屏跳转、`clue` 黑板联动、`ask-human` 多模态人工协查阻塞/唤醒、`answer` 赛题提交校验等高内聚工具（严格遵守四段式返回与 ≤4,000 UTF-8 字节预算）。
- [x] 实现**赛题管理与机评格式门禁（`questions.py`）**：支持按 7 大考核方向管理赛题、解析题干格式约束、强制校验 `UTC → UTC+8` 时区换算与 Python 确定性哈希/数值精度、绑定证据链快照（源 SHA-256 + 工具/解析器 + 偏移/行号），并支持一键导出标准提交答案与完整 Markdown 竞赛 Writeup。
- [x] 自动为 `Codex CLI`、`Claude Code`、`OpenCode`、`Pi` 生成当前案件沙箱隔离的 MCP 配置文件与上下文引导说明。

### Phase 5：完整桌面客户端功能展示 UI 与 Tauri 原生数据层 (`P5`)
- [x] 完善 `apps/desktop/src-tauri`（Rust 原生宿主配置与本地零拷贝只读文件扇区读取、只读 SQLite 分页及守护进程桥接命令，确保结构完整并通过静态/离线校验）以及 `apps/desktop` 完整可编译、可直接在本地运行交互的现代桌面工作台前端（零外部联网阻塞，利用本机 Node/TypeScript 构建打包，并支持直接连接 `forendock-daemon` 本地回环 RPC 实时操作真实案件数据！）。
- [x] 完整实现并打通以下 **7 大顶层视图与设置中心**（由最左侧一级导航侧边栏切换）：
  1. **项目中心与隔离沙箱栏（Project Hub）**：新建/切换/归档隔离案件、一键加载“数证杯七大赛道微缩演示案件”、导入本地检材与 `imports/` 外部工具回流监控。
  2. **处理核心监控台（Processing Core）**：DAG 流水线算子拓扑、实时任务进度条、重跑/取消控制与解析产出统计卡片。
  3. **勘验工作台（Workbench 核心三栏）**：
     - 左栏：只读 VFS 检材与派生文件树（带类型/伪装告警角标）+ 全局共享线索黑板（密封 ZIP 复核与独立明文回流刷新，自动试密见 P2 未实施项）；
     - 中栏多标签专业视图：**扇区 Hex 与文件头修复视图**、**SQLite 跨表查询与删除恢复视图**、**七大赛道专项解析面板（计算机&本地AI模型 / 手机三端&鸿蒙 / 服务器&LLM重构&向量库 / PE&APK程序行为画像 / 流量会话&提取文件 / 车联网 CAN+DBC 物理信号图表&EDR状态表 / AI 鉴伪 C2PA&AIGC指纹&局部异常网格图）**、**内置编码/哈希/密码学瑞士军刀**、**人工多模态识图协查面板**；支持行级/文件级 **`@发给Agent`** 与 **`钉入黑板`**；
     - 右栏：多题协同状态流、视角跟随开关（`followAgent`）、Agent 宿主命令生成器、任务队列与 fdock 交互终端面板。
  4. **仿真与外部工具中心（Simulation & Tool Launcher）**：VMware `.vmx` / QEMU COW 差分盘无损方案预览与快照控制、安卓模拟器投递预览、参考工具链联动，适配的查看器一键打开派生副本，执行型工具限预览。
  5. **赛题看板与答案门禁（Questions & Answer Gate）**：7 大赛道过滤、格式正则与 `UTC+8` 校验状态、一键导出机评答案。
  6. **证据链与 WP 导出（Evidence & Writeup）**：可视化审阅每题证据溯源链并实时预览/导出竞赛 Writeup。
  7. **设置中心（Settings Module）**：工作区隔离路径、并发度、时区、四大 CLI Agent 与模型 Endpoint 设置、八大类外部工具路径配置与一键探测。
- [x] 提供 `./scripts/start_dev.sh` 一键本地启动脚本（自动拉起 `forendock-daemon` 与桌面工作台本地访问入口，开箱即看全部真实功能）。

### Phase 6：竞赛 `SKILL.md` 技能库体系与全栈端到端验收 (`P6`)
- [x] 在 `skills/` 下补齐面向 **七大考核方向 + 人工多模态协查 + 机评答案门禁** 的 9 套中文竞赛 SOP `SKILL.md` 技能包（`case-bootstrap`、`computer-domestic-ai`、`mobile-tri-os`、`server-llm-vectordb`、`binary-reverse-crypto`、`network-pcap-ir`、`iov-can-edr`、`ai-forgery-c2pa`、`multimodal-answer-gate`）。
- [x] 扩充 `tests/` 自动化测试套件与 `./scripts/verify.sh`（覆盖多项目强隔离防越权测试、异步处理核心 DAG 测试、7 大赛道解析器精确断言、密封 ZIP 复核与独立明文回流闭环测试（自动试密见 P2 未实施项）、`fdock` CLI/MCP stdio 协议往返测试、设置持久化测试、前端 TypeScript 严格检查与构建产物完整性校验）。
- [x] 核对跨赛道时间线、EDR 触发窗口及配套 DBC、关联文件摘要和答题版本。验证导出时重建机评文件、核对审计链和案件包成员 SHA-256。
- [x] 在本机 Chromium、原生 WebKit 和独立打包的 macOS 应用上联调，验证大目录末页检材投递、切案和退出清理。
- [x] 更新 `README.md` 与 `docs/DECISIONS.md`，运行 `./scripts/verify.sh --clean` 确保全部测试 100% 通过且 Git 仅保留干净的 `main` 分支。
