# 00　证枢 ForenDock 项目技术审计

> **两个实测版本。** 开始时工作树干净，提交版 `7e91e11` 的分析器版本为 3.21。交付前出现 28 份未提交的跟踪文件修改，另见未跟踪目录，稍后又出现一份未跟踪文档。第二个快照取自 2026-12-15 13:53:49（上海时间）的 205 份跟踪文件，分析器为 3.22。下文默认描述提交版。工作区差异见[当前工作区对照](#current)和[两版复测](06_PERFORMANCE_AND_TESTS.md#current)。

**基线日期**　2026 年 12 月 15 日，上海时区。**范围**　本地 Git 快照、构建和已存在的工具环境、仓库生成器及独立构造的小型合成输入。只做审计，不改产品和历史，不安装依赖，不读已有案件。未把计划清单、工具名称、界面标题或竞赛题材等同于可用性证据。

> **当前最适合的用法**　把已经取得、已展开且可读的静态材料按案件登记。先查覆盖和异常，再借助移动观察、SQLite、文件窗口、时间轴和人工复核形成可回查的答案。最明显的断点在容器到文件树、系统与应用的版本适配、删除候选可靠性、跨来源独立性及自由文本答案语义。未取得可核验独立实案与多版本的验收证据。

**本篇导航**　[报告目录](#reports) · [基线](#snapshot) · [架构](#architecture) · [处理流程](#pipeline) · [检材格式](#input) · [检索范围](#search) · [其他赛道](#tracks) · [判读](#risks)

**本轮最重要的三项实测**　[补导回滚日志后旧答案仍可导出](05_DATA_MODEL.md#s15) · [自然删除候选混入在用记录](02_MOBILE_FORENSICS.md#s03) · [普通草稿表进入微信消息结果](02_MOBILE_FORENSICS.md#s17)。

<a id="reports"></a>

## 1　交付导航和完成度

| 需要的判断 | 报告 |
|---|---|
| 单项能做什么、怎么做、凭什么评级 | [01 全量能力矩阵](01_CAPABILITY_MATRIX.md) |
| 三平台、应用与 Telegram、私有格式、SQLite 恢复及融合 | [02 手机取证](02_MOBILE_FORENSICS.md) |
| 本机软件、版本与架构、真实调用和回流 | [03 工具链](03_TOOLCHAIN.md) |
| 模型与程序的边界、全部命令、参数和工具 Schema | [04 Agent 架构](04_AGENT_ARCHITECTURE.md) |
| 字段、索引、原件与派生关系、状态和历史 | [05 数据模型](05_DATA_MODEL.md) |
| 测试分母、性能、常量、固定样本、实测与推断 | [06 性能和测试](06_PERFORMANCE_AND_TESTS.md) |
| 缺口、技术债和 30 项顺序建议 | [07 差距与技术债](07_GAPS_AND_TECH_DEBT.md) |
| 源码清单、函数、调用者和界面到后端 | [08 源码索引](08_SOURCE_INDEX.md) |
| 给下一位架构师的独立交接 | [09 交接摘要](09_AUDIT_SUMMARY.md) |

| 同一组能力 | L0 | L1 | L2 | L3 | L4 | L5 | U | 合计 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 提交版 3.21 | 111 | 23 | 107 | 196 | 0 | 0 | 9 | **446** |
| 工作区版 3.22 | 111 | 23 | 105 | 198 | 0 | 0 | 9 | **446** |

分母是逐项定义的能力和入口，包括缺失项与外部适配项。相同引擎可被多个入口复用，不能按条目数量折算开发完成百分比或赛事得分。评级最高到 L3 的理由是当前一般实现可在约束下处理外部形态输入，本次实际样本仍全部是合成数据。实现程度和验证深度分别记录。两版正式计数用例各 **344/344 通过**，另有 Chromium、原生 WebKit、打包自检和标准移动基准，详见 06。通过用例覆盖的范围有限，另行设计的 S1–S17 仍发现了回归未覆盖的限制。

<a id="snapshot"></a>

## 2　版本、代码树和检查隔离

| 项目 | 审计起点 |
|---|---|
| 本地分支 | `main`，仅一个本地分支，未切换、未创建 |
| HEAD | `7e91e112472284d65685f262f924a0c83a860b79`，提交时间 2026-12-15 12:26:43 +08:00，HEAD 未指向版本标签 |
| 提交摘要 | `test(mobile): add FD-M07 and V01-V13 competition acceptance suite, lookup index and Mac perf benchmark` |
| 工作树 | 初始 `git status --porcelain --untracked-files=all` 空，205 个跟踪文件。原位置无 docs/audit 同名报告。忽略目录不作为审计输入 |
| 桌面及本地应用 | `apps/desktop/package.json`、`src-tauri/Cargo.toml`、`host/Cargo.toml`、`host/tauri.conf.json`、`scripts/package_desktop.py:57–75` 均为 2.0.0，CFBundleVersion 为 2 |
| 服务和协议 | `services/daemon/pyproject.toml` 与包 `__init__.py` 为 0.1.0。`D/mcp.py` 对外声明 2.0.0。`packages/protocol/contract.json` 版本 2，JSON-RPC 2.0。`A/__init__.py:9–11` 算子与缓存版本 3.21。清单结构另为 2 |
| 可复核性 | 版本号分属不同对象。建议定位结论时同时记录 Commit、解析版本及移动运行 ID。未执行部署、发布、Git 提交或修改旧文件 |

从 HEAD 导出到独立临时目录，逐一核对 205 份文件摘要，测试用独立索引和临时工作树，不把已有工作区、编译结果或用户目录带入测试。强制离线构建，测试中仅以本机进程通信运行桌面和守护服务。所有材料由仓库或审计端在临时位置生成。运行初次受本机监听限制及复测细节见 06。报告后续新增不属于上述原始快照。

<a id="current"></a>

### 当前工作区对照

**范围与时间。** 审计开始时创建提交版快照并记录 205 份 SHA-256，工作树状态为空。报告落盘前，原仓 HEAD 仍为同一提交，暂存区为空，28 个跟踪文件与起点不同。第二份快照中它们的修改时间为 13:34:48 至 13:47:34。按文件系统时间记录，无法判定编辑者。新增的 `tmp_unpack/` 仅记录 Git 目录状态，没有将其中的内容作为本项目实现、样本、依赖或可用第三方工具。两份快照都不包含该目录和后来新增的独立文档。没有回写、清理或暂存原工作区的这些变更。

| 变化组 | 逐项核对 | 对解读的影响 |
|---|---|---|
| 构建与规划 5 文件 | PLAN、桌面 build.mjs 和 3 个 shell 启动脚本 | 解释器、编译器查找与预构建资源校验有变化。实际仍用 TypeScript 5.9.3 重新编译。计划信息未作为评级依据 |
| 服务 13 文件 | 5 个赛道模块含版本、board、engine、service 和 5 个 native 模块 | 全局分析版本为 3.22。普通 SQLite 字段、黑板、ABX、服务器文本、图像元数据、网络摘要等有变化。黑板与归档处理新增联动，审计只记项目范围内的行为差异，不涉及真实材料 |
| 测试 10 文件 | 归档、计算机、数据库、媒体、网络、服务和 Windows 等测试调整 | 方法数不变，部分断言预期变了。两版分别独立运行，见 [06](06_PERFORMANCE_AND_TESTS.md#current) |
| 未变范围 | 协议、全部 21 个 mobile 模块、桌面 17 个 TS 模块、Rust 源码及默认窗口 | 不能仅凭文件不变断言集成效果相同。重跑 S15–S17 后三项关键问题均可复现。部分上游字段能见度已改善，见 [05](05_DATA_MODEL.md#current) |

**读表方法。** 下文行号和 [08](08_SOURCE_INDEX.md) 索引以可重建的提交版为准，工作区版附差异定位。矩阵 446 项中的 SQL32、AG20 在新快照从 L2 调到 L3。其他项沿用相同评价边界，部分能力的输出或限制已有变化。工作区结论仅适用于取样时点，未将这些变化归入已有提交。

### 2.1　跟踪目录与职责

```text
ForenDock/                                     205 个跟踪文件
├─ 根文件 7    .gitignore、AGENTS.md、README.md、PLAN.md、
│             ForenDock-Mobile-Gap-Plan.md、fdock、forendock-daemon
├─ apps/desktop/                               37
│  ├─ package.json、tsconfig.json、build.mjs     本地构建入口
│  ├─ src/                                    17 个 TS 模块，含生成的 protocol.ts
│  ├─ static/                                 HTML、CSS、两个 SVG
│  ├─ macos/window.m                          Cocoa 与 WKWebView
│  └─ src-tauri/                              bridge 的 Cargo.toml、Cargo.lock
│     ├─ src/                                 lib.rs、preview.rs、sqlite.rs
│     └─ host/                                独立 Tauri 工程、配置、src/main.rs、icons
├─ services/daemon/                           74
│  ├─ pyproject.toml
│  └─ forendock/                              顶层 28 个 Python 文件
│     ├─ analyzers/                           8 个调度和赛道文件
│     ├─ mobile/                              21 个模块
│     └─ native/                              16 个文件，含 Rust CRC64
├─ packages/protocol/                         2，contract.json 和说明
├─ scripts/                                   26，离线构建、协议、打包、样本、基准及 UI 检查
├─ skills/                                    10，总说明及 9 个 SKILL.md 目录
├─ tests/                                     46，测试、LiveSession、构造器和 fixtures/README.md
└─ docs/                                      3，DECISIONS、TOOLCHAIN 和界面示意
```

本文以下使用 D、A、M、N 对应 `services/daemon/forendock/` 及其 `analyzers/`、`mobile/`、`native/`。F 是 `apps/desktop/src/`，R 是 `apps/desktop/src-tauri/src/`，S 为 `scripts/`，T 为 `tests/`。生成的 dist、target、out、运行期 workspace 和合成检材不属于上列跟踪文件。

<a id="architecture"></a>

## 3　实际系统架构

```mermaid
flowchart TB
    subgraph Desktop["macOS 本地桌面"]
        Cocoa["Cocoa / WKWebView"] --> TS["TypeScript ES modules · Client"]
        Cocoa --> Sup["Python 启动监督进程"]
        Sup --> Preview["Rust forendock-preview"]
        TS -->|"本机 HTTP · 静态资源及 5 个操作"| Preview
        Preview --> Bridge["Rust Bridge"]
        Tauri["可选 Tauri 2 宿主"] -.-> Bridge
    end
    subgraph Local["本地控制面"]
        Sup --> Daemon["Python daemon / LocalServer"]
        Bridge -->|"JSON-RPC · 本机 IPC"| Daemon
        CLI["fdock"] --> Daemon
        Host["外部宿主或人工"] --> CLI
        Host --> MCP["fdock mcp · stdio"]
        MCP --> Daemon
        Daemon --> Hub["ProjectHub"]
        Hub --> Svc["每案 Service"]
        Svc --> Core["ProcessingCore"]
        Svc --> Apps["MobileService / Questions / Gate / Reports"]
        Svc --> Tool["ToolHub / Simulation"]
    end
    subgraph Data["本案持久化与只读数据面"]
        Core --> Ops["依赖图与静态算子"]
        Ops --> W["CaseWorkspace"]
        W --> DB[("case.db · WAL")]
        Apps --> DB
        W --> Der["derived / 旁证"]
        W -->|"只读登记"| Raw["用户显式选择的材料"]
        Bridge -->|"先解析指针，再按范围读取"| Raw
        Bridge --> Der
        Tool --> Copy["受控副本 / 交接 / 预演"]
    end
```

**逻辑上分桌面和服务两侧，打包运行涉及多个进程。** `apps/desktop/macos/window.m:21–64,112–157` 创建原生窗口和文件选择器。打包版经 NSTask 拉起 `S/bundle_session.py:14–63` 核对 runtime 清单，再由 `S/desktop_process.py:15–70` 启动独立 Python daemon 和 Rust preview，父进程退出会触发回收。窗口加载本机页面。开发版 `S/start_dev.py:28–87` 也可复用服务、使用浏览器或选择 Tauri。打包器写入本机解释器和默认工作区的绝对路径，使用临时签名，不能由本机通过推导独立发行可用性。

| 层 | 代码与技术 | 实际调用及边界 |
|---|---|---|
| 页面 | `F/main.ts:5–87`、`F/desk.ts:12–193,247–301`、`F/ui.ts` | strict TypeScript、ES2022、原生 DOM 事件委托和模板。项目中心、处理核心、勘验工作台、仿真与工具、赛题看板、证据链、设置中心。按案件保存 Desk，切案关闭 Client、清空终端、离开工作台、取消刷新，恢复时重载。 |
| 请求 | `F/api.ts:193–266`、`R/preview.rs:66–157,190–234` | 本地 HTTP 路由 rpc、window、locate、image、table。预览监听回环，按连接开线程并限制约 24 个并行连接。客户端绑 AbortController。HTTP 移动 JSON 另保留超安全整数，Tauri invoke 单走分支，未做相同精度联调。 |
| 原生层 | `R/lib.rs:51–199,258–341`、`R/sqlite.rs:85–239` | Rust 2024 + serde_json、httparse、Unix libc，系统 libsqlite3 FFI。先 vfs.resolve，Unix 只读防跟随、核路径和前后指纹。普通窗口 4–64 KiB，行定位、原图和 SQLite 页由 Rust 直读。读取图片会整图分配，表格重新编码行，不能称为全程零拷贝。 |
| Tauri 替代入口 | `apps/desktop/src-tauri/host/src/main.rs:6–53` | Tauri 2 用 spawn_blocking 复用 Bridge 的五个方法。独立 Cargo 清单，主门禁未完整构建该宿主。额外离线检查因缺少 tauri 依赖停止，见 06。 |
| 守护服务 | `D/server.py:14–54`、`D/ipc.py:65–230`、`D/project_hub.py:25–149` | Python 3.12+，标准库主体。独占工作区后建 Hub，按需加载 Service。32 个 IPC 工作槽，单连接单请求。POSIX 默认 Unix socket，Python 在 Windows 可用命名管道。桌面启动脚本在 Windows 选回环，Rust transport 只见 Unix 及回环。 |
| 计算 | `D/engine.py:80–139,484–717`、`D/dependencies.py:69 起` | 一个案件一个串行调度器，导入内按依赖拓扑分层、每层线程池默认 4，范围 1–16。回流观察线程 1.5 秒。取消标志和失败重试，待协查另行持久化。CRC64 经 ctypes 加载本地 Rust 实现，可回退 Python。 |
| 数据模型 | `D/workspace.py:95–196`、`D/entities.py:70–105`、`M/store.py:14–65` | 每案一条可跨线程的 SQLite 主连接，RLock + 显式事务，清单另开只读连接。通用实体与移动观察分别建索引，见 05。 |
| 契约与宿主 | `D/protocol.py`、`D/commands.py`、`D/mcp.py`、`D/agents.py` | 契约生成前端类型。12 KiB 单帧、4,000 B 参数和返回 data。78 个方法、22 个事件声明。CLI、MCP、桌面有不同范围。外部宿主独立运行，见 04。 |
| 算子、规则和工具 | `A/__init__.py:9–90`、`M/custom_rules.py`、`D/builtins.py`、`D/tool_hub.py` | 赛道和工具均采用代码注册。移动有受控字段映射模板。没有任意第三方解析器动态发现、依赖隔离及热装载 ABI。9 份技能为说明，24 个内置项为导航，43 个外部注册项中仅 8 个有分析命令模板。 |

<a id="pipeline"></a>

## 4　实际数据处理流程

```mermaid
flowchart TD
    Select["选择文件或文件夹"] --> Queue["case.import · 任务入队"]
    Drop["imports 稳定文件"] --> Queue
    Queue --> List["枚举路径及大小"]
    List --> Hash["指纹与 SHA-256 · 头尾识别"]
    Hash --> VFS["逐件登记 · 旧代退场"]
    VFS --> Graph["AnalysisGraph 聚合已登记依赖"]
    Graph --> Cache{"缓存有效且未强制刷新"}
    Cache -->|是| Saved["复用已发布结果"]
    Cache -->|否| Analyze["analyzers.analyze"]
    Analyze --> Mobile["SQLite 快照 / 移动应用 / 导出"]
    Analyze --> Facts["签名、七赛道事实和复核标志"]
    Analyze --> Child["限定派生 · derive + 旁证"]
    Child -->|"FAT 等明确触发下游的成员"| Graph
    Mobile --> Batch["批次、历史、字段、关系与未知项"]
    Batch --> Tx["按来源提交事务"]
    Facts --> Tx
    Analyze -->|"局部错误"| Warn["保留 warning 和已有通用事实"]
    Warn --> Tx
    Tx --> Index["实体和时钟更新，成功时发布移动运行及缓存"]
    Index --> Refresh["复核题目时效、刷新清单与事件"]
    Saved --> Refresh
    Refresh --> View["索引查询、直读查看、跨源比对和裁决"]
    View --> Gate["人工或宿主选证 · AnswerGate"]
    Gate --> Out["答案历史、严格报告与案件索引包"]
```

- **输入与分派**　`D/engine.py:153–174,484–555,584–678` 同步等候最多 20 秒，随后按任务 ID 取状态。识别读头 65,536 B、尾 65,557 B。磁盘、归档、ABX、SQLite、图像和流量有前置路径，再按固定 OPERATORS 分派。完好 SQLite 经 `A/mobile.py:188–229` 在一致快照上执行移动与传统算子，普通 sql.query 走独立只读授权路径。
- **依赖和缓存**　`D/dependencies.py` 只在相应已登记范围内找 SQLite 同名伴随文件、iOS 的 fileID、DBC、特定媒体和报告附件。旧案晚到相关材料可重算。缓存键包括全局解析版本、文件摘要、类型、相对路径、URI 及依赖指针和摘要，还查原件指纹、输出及 analysis.revision。重复导入仍需读和计算摘要。不同路径相同内容不统一复用。
- **派生和发布**　`D/workspace.py:420–482` 负责原子落盘和旁证，是否自动继续分析取决于调用方。FAT、已知口令 ZIP 的受支持成员进入子图。归档摘要、GUI 副本、工具报告、普通修复件不一概递归。清单是当前通用索引快照，不含整套移动明细。
- **隔离和失败**　`D/project_hub.py:107–149` 校验案件范围与预期项目，拒绝不属于本案的指针。单文件解析抛错可写 warning，保留已得事实并跳过正常缓存和移动发布。对整任务而言发现、登记等错误可终止并尝试刷新已完成部分。`D/engine.py:557–558` 限异常栈和日志长度。`D/ipc.py:20–55` 区分协议、参数、本地文件及内部错误。`D/workspace.py:249–318` 的事件和摘要链有独立保留期。详情见 05。
- **观察的含义**　任务 SUCCEEDED 只代表处理流程走完。原件清单、警告、缺席的移动运行、partial、未识别队列、各表实际行数、派生链和题目过期状态需要共同核对。S2、S3、S8、S9、S15 都可复现不同层状态不一致或覆盖有限。

<a id="input"></a>

## 5　检材接收的逐格式核对

四级描述对应 `识` 识别类型、`构` 读取部分结构或内容、`提` 能提取符合规则的特定数据、`无` 未找到语义入口。「提」不推定可完整展开整套检材。L3 可仅表示标头解析这项窄能力成熟，完整逻辑访问另列 L0。表按矩阵 ID 交叉定位，测试及源码见 01。每行末列的字母指下方限额表。

**共同能力及缩写**　普通文件即使类型 unknown 也能登记和直接看物理字节。树列「单」只在原件清单中看到自身。「组」指 `F/workbench.ts:183–224` 依原件/派生区和父目录相对字符串分组，支持继续加载，不表示可以挂载卷或保留空目录。「物」是桌面只读 seek 的物理字节，「逻」只限对应可读内层结构，「—」表示没有对应入口或不适用。大件「流」只保证按块登记，解析预算另列。只读「R」代表 O_RDONLY、适用时 O_NOFOLLOW 及指纹检查，「Q」另有 SQLite 只读/快照路径。完整性「H」是登记 SHA-256 与身份，「双」另有选定路径前后复算，「证」有派生件摘要和旁证。普通 preview 未每次全量重算。「单」「物」「流」「R」「H」合在一起也不证明格式被理解。

| 输入与 ID | 程度 | 识别 | 内容读取 | 树 | 分区 | 随机读 | 按需提取 | 递归 | 大件 | 只读 | 完整性 | 失败处理 | 上限 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| E01 IN01/03 | 构 | EVF、LVF | 段号 | 单 | — | 物 | — | — | 流 | R | H | 短头可只有类型，ewfinfo 另判 | A |
| Ex01 IN02/03 | 构 | EVF2 | 段号 | 单 | — | 物 | — | — | 流 | R | H | 不验证整段集 | A |
| RAW IN04 | 提 | BPB/MBR 或后缀 | 布局、FAT 文件 | 项+组 | MBR/GPT/EBR | 物+FAT 逻 | 已索引项 | 目录、派生 | 流 | R | H，选中卷双+证 | 越界、CRC、链错拒收或标局部 | A/B |
| DD IN05 | 提 | 同 RAW，.dd 回退 | 同 RAW | 项+组 | 同 RAW | 物+FAT 逻 | 已索引项 | 同 RAW | 流 | R | 同 RAW | 无布局可只有长度 | A/B |
| IMG IN06 | 提 | 同 RAW，.img 回退 | 同 RAW | 项+组 | 同 RAW | 物+FAT 逻 | 已索引项 | 同 RAW | 流 | R | 同 RAW | 未识别卷不建树 | A/B |
| VMDK IN07/11 | 构 | KDMV、描述符 | 二进制头容量 | 单 | — | 物 | — | — | 流 | R | H | 文本描述无 extent 还原 | A |
| VHD IN08/11 | 构 | conectix 头或尾 | 尾标称容量 | 单 | — | 物 | — | — | 流 | R | H | 无动态块及完整页脚校验 | A |
| VHDX IN09/11 | 识 | vhdxfile | 容器长度 | 单 | — | 物 | — | — | 流 | R | H | 不能从头判断卷有效 | A |
| QCOW2 IN10/11 | 构 | QFI 魔数 | 版本、标称容量 | 单 | — | 物 | — | — | 流 | R | H | 未读簇和后备盘 | A |
| DMG IN12 | 无 | 无专用 UDIF | 一般字节 | 单 | — | 物 | — | — | 流 | R | H | unknown 或其他签名 | A |
| 普通 ZIP IN13/14 | 构 | PK 及部分损伤 | 中央目录、选定配置与 APK 信息 | 名单 | — | 物，内部选读 | 无通用入口 | 再一层 | 流 | R | H，已完整读取成员可校验 CRC | 坏目录 warning，跳过不安全项 | C |
| 选定加密 ZIP IN15 | 提 | ZIP 加密位 | 支持时读取全部合格成员 | 派生组 | — | 物+子件 | 人工选整包 | 成员再入算子 | 限包 | R | H+双+CRC+证 | 校验或预算失败拒收 | D |
| RAR IN16/18 | 识 | RAR4/5 | 原生仅头 | 单 | — | 物 | — | — | 流 | R | H | 外部列表另判 | A |
| 7Z IN17/18 | 识 | 7z | 头、特定损伤特征 | 单 | — | 物 | — | — | 流 | R | H | 外部列表另判 | A |
| TAR/TGZ IN19 | 构 | ustar 或 gzip+名称 | 目录和选定成员 | 名单 | — | 物，内部顺序 | — | 再一层 | 流 | R | H | 过滤稀疏和异常条目 | C |
| 分卷包 IN20 | 无 | ZIP 分卷标记 | 不拼接 | 各文件 | — | 物 | — | — | 各段流 | R | 各段 H | 分卷 ZIP 预检报错 | A/C |
| 多层归档 IN21/37 | 构 | 首层成员名 | 有限内层清单 | 名单 | — | 物 | — | 仅再一层 | 流 | R | H | 深层可停于包名 | C |
| Android 展开树 IN22 | 提 | 目录、特定文件、表 | 系统和应用子集 | 组 | — | 各件物/表 | 文件已在，ABX 可派生 | 文件夹 | 流 | R/Q | H，分支双/证 | 缺路径可误判，异常记警告 | E/G/H |
| Android 普通提取包 IN23 | 构 | 容器签名 | 普通包规则 | 名单 | — | 物 | — | 有限 | 流 | R | H | 成员未进移动索引也可成功 | C |
| Android 备份 IN24 | 无 | 无 AB 专项 | 偶见内嵌特征 | 单 | — | 物 | — | — | 流 | R | H | 无专用备份错误状态 | A |
| iTunes/Finder 展开备份 IN25 | 提 | 名称、域、Files 表 | 清单、属性、文件指针 | 组+映射 | — | 各件物/表 | 已有 fileID 对应件 | 已登记树 | 流 | R/Q | H，另核文件 ID | 缺件保留映射状态，密封内容未处理 | E/G/H |
| iOS 文件系统提取 IN26 | 构 | 目录、表、plist | 部分照片、配置、兼容应用表 | 组 | — | 各件物/表 | 已有件 | 已登记树 | 流 | R/Q | H，分支双 | 无容器 UUID 全映射 | E/G/H |
| 鸿蒙备份 IN27 | 构 | backup_info、目录和扩展 | 键值、偏好、RDB 子集 | 组 | — | 各件物/表 | 部分包内 RDB | 已登记树 | 流 | R/Q | H，分支双/证 | 可能仅保留原键或 partial | E/G/H |
| HAP/APP HOS03 | 提 | ZIP + 指定后缀 | 模块、选中偏好、数据库 | 名单+部分派生 | — | 物+子表 | 自动选取 | 无任意多模块穿透 | 受包限 | R/Q | H+双+证 | 跳过项可写 partial | C/E |
| 商业报告 IN28 | 构 | 路径、格式、表列规则 | 兼容行和字段 | 组+逻辑坐标 | — | 物/表/结果页 | 非厂商工程导出 | 有限内嵌 | 受格式限 | R/Q | H，分支双 | 未命中、报警或仅普通记录 | F/G |
| BCP IN29 | 无 | 无交换规范解析 | 可单认 ZIP、数据库 | 外层或名单 | — | 物 | — | 同容器 | 流 | R | H | 不识别索引和语义 | A/C |
| SQLite IN30 | 提 | SQLite 头及有限修复 | schema、普通表、应用、候选 | 组+表 | — | 物/只读页 | 表分页与受限查询 | 关联及字段 | 流，快照有限 | R/Q | H，快照核验 | 限额、伴随或授权失败分流 | G |
| WAL/SHM/Journal IN30 | 构 | 已登记同名后缀和 WAL 内容 | WAL 结构及提交，其他主要识别 | 文件及历史 | — | 物和 WAL 帧 | 逻辑事件 | 随主库 | 流，帧有限 | R/Q | H，WAL 帧校验 | 部分 WAL 不发布当前聊天，非空 Journal 阻断 | G |
| 普通文件夹 IN31 | 提 | 显式目录 | 逐文件 | 父目录分组 | 逐件 | 逐件物 | 逐件查看 | 目录递归 | 文件流、路径常驻 | R | 逐件 H | 跳过链接等，不保留空目录 | H |

### 5.1　上限与证据

| 组 | 实际边界 | 入口 |
|---|---|---|
| A | 头 65,536 B、尾 65,557 B，分块登记，桌面物理窗口 4–64 KiB。未见通用总容量硬上限。20 GiB 稀疏 RAW 已测，不代表满盘、压缩镜像或坏介质吞吐 | `N/headers.py:64–191`、`D/engine.py:484–501`、`R/lib.rs:323–341` |
| B | GPT 表须在头采样窗口内，识别 512、4096 字节扇区。FAT12/16/32，最多 128 分区、目录深 16、目录 8 MiB、2,048 项、131,072 簇。自动单件 4 MiB、共 32 MiB/128 文件。按已索引非目录项物理偏移手选，单件 32 MiB。仅原件区 raw 进入 FAT 分支 | `N/fat.py:14–21,96–118,323–466`、`D/engine.py:184–197`、`T/test_fat.py:53–282` |
| C | ZIP 中央目录 ≤8 MiB、≤4,096 项，自动检查共享 32 MiB，单件通常 4 MiB，配置 512 KiB，名称只保留前 60 个、各 200 字符，嵌套 ZIP/APK/TAR 最多 8 包再入一层。普通 ZIP 跳过超过 max(64 KiB,200×压缩大小) 的成员。TGZ 展开成员终点 128 MiB。并不逐个验证未打开成员 | `N/archives.py:134–172,229–341`、`A/__init__.py:59–69`、S9 |
| D | 案内单个文件 ≤64 MiB，≤128 项，至少一个非空加密成员。支持标准 ZipCrypto、存储或 Deflate。单件 ≤4 MiB，压缩和展开总量各 ≤32 MiB、比例 ≤200。提交版按人工明确给出的已知信息处理。工作区版增加了黑板联动，见版本对照 | `D/engine.py:175–277`、`N/archives.py:174–228`、`T/test_archive_ingest.py:43–182` |
| E | ABX 32 MiB，packages.xml 前 1 MiB、500 个直接节点，Plist 8 MiB，独立鸿蒙偏好 1 MiB。HAP/APP 查前 256 项，单项 4 MiB、合计 16 MiB、200 倍。均非全平台采集器 | `A/mobile.py:55–109,221–271`、`M/apps.py:17–58` |
| F | CSV、JSON、XLSX 默认 32 MiB、20,000 记录量级，HTML 16 MiB、10,000 量级。移动观察通常每源 20,000，单批明细合计 200,000 项和 64 MiB。文本和工作簿各有附加预算 | `M/formats.py`、`M/observations.py:74–130`、S2、S10 |
| G | 移动快照主库 1 GiB，WAL 128 MiB、32,768 帧，历史默认比较到第 64 次提交，表扫描另受行、时间和长度限制。原生表格默认取 40 行，接口 1–100。带非空 WAL 或 Journal 的普通查看路径可能被拒。SHM 不提供独立事务恢复 | `M/sqlite_wal.py:18–45`、`N/database.py`、`F/database.ts:19–42`、S3/S4 |
| H | 先枚举路径再登记，单个通用来源 8,192 事实另留警告位。原始相对路径入库，vfs.list 暴露尾 300 字符，实体摘要尾 120。工作台按需追加。没有通用的无限深容器递归或整套检材完整提取保证 | `D/engine.py:68–80,584–656`、`D/entities.py:17–48,132–153`、`D/workspace.py:404–419` |

**S9 的识别证据。** 22 份合成文件含两份同字节不同文件名的可读微信库。原生响应识别 E01/Ex01 的段号 5、11，VMDK、VHD、QCOW2 给出构造的标称容量，VHDX 仅文件长度。无标志 .dd 也按 raw 返回。RAR、7Z 仅签名。构造的 DMG 尾标记和 BCP 文本均为 unknown。AB 头的合成无压缩备份只有签名及内嵌提示。上述头样本不能验证真实卷有效。ZIP 分卷标志及不完整目录各触发一个警告，整任务仍成功。普通 ZIP、TAR、TGZ、改名 BCP 的 ZIP 虽能列名，却没有任何移动子件。两份散库均成功，归属上下文不同。所有原文件处理前后指纹和 SHA-256 相同。

<a id="search"></a>

## 6　桌面上可以直接做哪些查询

矩阵 UI01–36 细分题目要求的 25 类功能及相邻入口。[08](08_SOURCE_INDEX.md) 按页面、按钮到后端函数列出路径。四个搜索范围互不相同。

| 入口与内部实现 | 能查到 | 看不到或易误读 |
|---|---|---|
| 快速查找 `F/desk.ts:344–360` | 本地小写包含匹配，必要时再调 vfs.list 和 clue.list，展示文件、带 URI 的线索、题目，分别最多 16、8、12 项 | 无 URI 的备注即使有关键词也不在此处出现。题目限已加载清单。没有统一检索文件内容、移动正文或全部实体 |
| 文件与赛道 `F/workbench.ts:190–224`、`F/analysis.ts:169–185` → `D/entities.py:132–166` | 相对路径、已识别类型，按赛道、事实种类、文件、事实 JSON 字面子串筛选。可逐段读一条详情 | 通用实体常保存摘要，长字符串和移动观察另取。无全案正则、相似度、重复簇或文件哈希反查 |
| 移动消息 `F/mobile.ts:175–190,232–275` → `M/service.py:83–130` | 按应用、空间、会话、发送人、关键词及完整附件 SHA-256 组合，支持历史开关。控制面另有 msg_id、source_role、起止时间 | 普通文件 SHA 不能充当附件关系。中文可做字面检索，查询成本受词长和历史裁决影响。聊天卡片可查来源，人物/群关系仍需手工判断 |
| 全案时间线 `F/timeline.ts:23–98` → `D/timeline.py:12–145` | 15 类通用事实的指定时钟，带端点范围、时区、纳秒与定位。移动消息时间另查 | 未把所有移动观察、图像拍摄信息和历史提交自动合成单一事件图。单图 EXIF 坐标可读，地图和轨迹无专用视图 |

S9 同一段合成正文的通用实体命中 0、移动消息命中 2。完整文件摘要作为文件与通用实体过滤条件，命中都是 0。S16 进一步证实移动搜索可以匹配摘要未展示的原列，S17 的普通草稿表会产生一条可检索的消息。见 [02 第四、五节](02_MOBILE_FORENSICS.md)。复核时必须先选**索引范围**，再看具体命中字段与原始表。0 命中不能证明文件中没有该内容。

**人工复核闭环。** 文件、十六进制窗口、明细表和实体可取位置或钉入黑板。移动卡片支持跟踪和裁决。文件端能看受限大小原图与 WAV 频谱，可将 1–4 张图交由人工协查。未见 OCR、音频转写、以图搜图、通用视频播放、自动画像或社交网络图。SQLite 资金核算可关联题目，移动账本另行用人工结构数据计算。赛题、证据链和历史版本支持跨题复用及导出。S7 显示一条无约束的答案即使越过实际行数也可通过形式门禁，不能将界面“通过”解释为答案事实正确。

<a id="tracks"></a>

## 7　手机以外各赛道与复用价值

S11 用固定清单从新案件跑完实际 project.demo，78 件原件、17 个派生节点、0 警告，查得 350 个当前通用实体。下列数字是观察到的通用实体数，含签名、统计和摘要，不代表独立证据或题目数。手机赛道 23 条另有移动观察表，见 [02](02_MOBILE_FORENSICS.md)。**无人机未见独立赛道**，仓库将手机列在七赛道内。

| 方向 / S11 | 已实现及成熟度 | 条件与局限 | 手机侧可复用 |
|---|---|---|---|
| 计算机 99 | TRK01–05 L3。UOS/麒麟等发行信息、LNK、部分启动日志、Windows Hive、EVTX、REG、客户端导出、OOXML、OLE、PDF、GGUF、Safetensors、模型清单 | 多靠名称、头采样、已知属性。Hive 事务日志未重放，事件模板和文档正文不全。未提供原生 Windows 全盘恢复 | 结构边界检查、时间基准、文档元数据、嵌入成员派生和依赖图 |
| 服务器 76 | TRK06–10 L3。站点、代理、容器、Compose 服务和依赖、部分历史与计划、达梦/金仓等实例配置、SQL 摘要、账表、Prompt、随附向量文档 | Compose 只支持子集。转储计数基于头部。FAISS 头只取结构，不能反推原文。S13 证实部分配置与文本投影受限 | 分行定位、服务依赖表达、十进制金额、文档记录和派生 JSONL |
| 程序功能 18 | TRK11–12 L3。PE、ELF、DEX、APK 静态头、节、导入和清单 | 前 8 MiB 采样，格式字段及校验依赖可读范围。动态功能还原 TRK13 L0 | APK/清单、结构体与二进制区间检查，可辅助区分安装包和数据 |
| 网络流量 43 | TRK14–15 L3。PCAP/PCAPNG、注释、有限 TCP 顺序、DNS、TLS 主机名、可读 HTTP 对象 | 有流、段、正文和对象预算，每次至多 24 个合格对象。无全流文本查看 TRK16 L0 | 有序数据片段、跨包坐标、对象和附件校验。时间和地址仍需独立关联 |
| 无人机 无 | TRK17 L0。TRK18 L3 属于通用 EXIF 地理坐标读取 | 无专属飞行记录、遥测或航线解析。照片坐标不代表飞行过程 | EXIF、时间、文件定位及未来跨源比较 |
| 车联网 56 | TRK19 L3，TRK20 L2。DBC、ASC、CSV、candump、BLF、VIN、T-Box、事件窗口 | 依赖唯一匹配矩阵和约定信号。碰撞前后各 5 秒，超过 120 行按 100 ms 桶及关键点取样，完整序列另为派生文件。无通用车厂 EDR 解释 | 晚到依赖重算、分块解压、相对/绝对时间分离、稠密数据采样和全量派生 |
| AI 鉴伪 35 | TRK21–22、24 L3。EXIF/IPTC/XMP、PNG 文本、JUMBF 中声明、标记和网格、WAV / ID3 | 图像深读 ≤16 MiB。C2PA 标明签名未验证，TRK23 L0。元数据、局部异常和生成指纹不能单独给真伪结论 | 原图来源和拍摄时间复核、媒体标签、波形、附加数据及视图 |

<a id="risks"></a>

## 8　如何使用这条基线

**先核对 [05 第八节](05_DATA_MODEL.md#s15) 的 S15。** 新增非空回滚日志导致重解析受阻时，先前的消息和已提交答案仍可能可见并能严格导出。相同文件在新案件一次导入没有当前消息。处理增量案件时，应逐库比对本次警告、依赖和活动运行。

再看 [02](02_MOBILE_FORENSICS.md) 的 S3、S12、S14、S16、S17 和 [05](05_DATA_MODEL.md) 的 S13，结合 [07](07_GAPS_AND_TECH_DEBT.md) 的验收建议。每次评估同类工具时，同时给出输入总量、可读件数、实际分派件数、投影条数、当前去重条数、误匹配、未决项及能定位回原件的比例。现有资料不能据此给出商业产品排名、历届赛事得分预估或多机发布承诺。
