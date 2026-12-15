# AGENTS.md — 证枢 (ForenDock) 工程开发规范

本文档定义 `ForenDock` 仓库的架构边界、取证数据保真标准、代码质量要求与 Git 协作规范。所有参与本项目的 AI Coding Agent 与开发者在编写、重构和提交代码时均须严格遵循本规范。

## 1. 工程定位与沙箱安全边界

1. **离线只读取证工作台定位**
   - 本项目是面向电子数据取证竞赛与教学研判的**纯本地离线检材分析客户端**，所有解析与检索仅针对用户显式导入至案件沙箱（`CaseWorkspace`）内的静态检材文件及仓库合成测试样本（`tests/fixtures/`）。
   - 严禁编写任何扫描或读取宿主机真实用户敏感目录（如宿主机真实 `~/.ssh`、系统真实 `/etc/shadow`、浏览器真实个人配置目录）的逻辑，也不包含任何对外网络探测或攻击载荷生成逻辑。
2. **宿主机环境零污染规范**
   - 开发与测试期间**严禁向当前宿主操作系统安装任何外部取证软件、系统级包或内核驱动**（禁止执行 `brew install`、`apt`、`sudo`、全局包安装或联网下载第三方二进制）。
   - 外部工具一律通过 `ToolHub` 注册表、本机只读路径探测（Probe）、受控参数模板、工作副本交接以及单元测试中的 Mock 执行器进行适配与验证。

## 2. 取证检材忠实还原规范（Artifact Fidelity）

电子数据取证的核心要求是**客观、完整、无篡改地呈现检材原始面貌**，以便准确核验案件事实与竞赛客观题答案：

1. **严禁遮盖、过滤或静默丢弃检材原始字段**
   - 对案件沙箱内已登记的检材文件，所有解析器、只读数据库授权器、线索黑板与前端检视器**必须 100% 原样保留并展示原始表名、列名、配置键名、属性值与文本记录**。
   - **禁止在检材解析与只读查询链路中引入基于关键词名称（如 `password`、`token`、`secret`、`hash`、`auth`、`key`、`session` 等）的列拦截、记录丢弃或 `[已隐去]` 脱敏替换**。此规则适用于但不限于：
     - SQLite 只读表枚举、列投影授权与自由页/WAL 残留记录恢复；
     - Android `ABX` / AXML 二进制配置转译；
     - 服务器 `.env`、Docker `config.v2.json` 环境变量、`.bash_history` 完整命令行记录、计划任务与站点配置；
     - 运维与数据库客户端（如 `.xsh`、`.ncx`、`data-sources.json`）连接配置属性；
     - 向量数据库文档、Prompt 文本、PCAP 重组文本流及媒体元数据标签。
2. **案件线索黑板与已知口令归档派生规范**
   - 线索黑板（`Blackboard`）允许记录分析人员或 Agent 从检材中提取的任意文本线索（包括检材内部的归档口令、配置项、地址与校验值），仅对输入长度与控制字符做基础校验。
   - 对于案件内已登记的加密归档（如加密 ZIP），支持使用线索黑板或人工显式提供的已知口令执行只读解压检验；验证成功后须将明文成员通过 `CaseWorkspace.derive` 原子写入 `derived/`、记录完整溯源链并自动纳入处理核心做下游解析。
3. **外部桌面工具安全唤起规范**
   - 所有在设置中心已绑定有效本机路径的外部桌面 GUI 工具，在完成 `derived/` 独立工作副本复制与 `SHA-256` 一致性校验后，均应支持按用户显式确认唤起打开该派生副本（除虚拟机 `.vmx` 走仿真中心专用流程外，不对常规桌面分析工具设硬编码只预览阻断）。

## 3. Git 版本控制与分支规范

1. **单主干线性演进（Single `main` Branch）**
   - 仓库**仅允许保留 `main` 作为唯一长期分支**，禁止创建或保留 `dev`、`develop`、`release/*` 或多个并行的 `feature/*` 分支。
   - 常规模块化开发直接在 `main` 上小步验证后原子提交；确需隔离实验的复杂改动，仅允许创建**单个短期临时分支 `tmp/<short-slug>`**，且在验证通过后**必须立即合并回 `main` 并删除该临时分支**（任务或阶段收尾时 `git branch` 输出只能有 `main`）。
2. **提交粒度与洁净度要求**
   - Commit Message 采用清晰的 Conventional Commits 格式：`feat(<scope>): ...`、`fix(<scope>): ...`、`refactor(<scope>): ...`、`test(<scope>): ...`、`docs(<scope>): ...`。
   - 严禁向 Git 提交运行期工作区数据（`workspace/`）、临时测试截图输出目录（`test-results/`）、编译缓存或大于 2 MB 的单文件。
   - 每次提交前必须执行 `./scripts/verify.sh` 确保静态门禁、协议一致性与测试全绿。

## 4. 双进程架构与控制面 / 数据面规范

1. **前后端进程解耦与单一协议契约**
   - `services/daemon`（Python 3.12 独立守护进程）与 `apps/desktop`（原生窗口 + Rust 数据层 + TypeScript 前端）保持严格解耦，守护进程在无 UI 环境下必须可独立启动与完整测试。
   - `packages/protocol/contract.json` 是控制面 RPC 方法、参数与事件的**唯一事实源**。新增或变更接口时，必须先更新 `contract.json`，再运行 `scripts/protocol.py` 同步生成前端类型定义并通过契约一致性校验。
2. **控制面轻量化与数据面零拷贝**
   - 控制面（Unix Domain Socket / Windows Named Pipe / 受控本机回环 RPC）单帧上限 12 KiB，返回 `data` 字段上限 4,000 UTF-8 字节；列表与长文本一律分页返回，只传结构化摘要与 `vfs://` 指针。
   - 大文件 Hex 扇区读取、SQLite 数据页浏览、本地原图与频谱渲染一律走桌面本地数据面按可见窗口只读 `seek` / 分页直读，严禁通过守护进程 JSON 搬运原始大文件字节流。
   - CLI 与 MCP 工具（`fdock` / `fdock mcp`）统一返回四段式结构：`{ summary, data, artifact_path, hints }`。

## 5. 原件只读保护与子进程安全规范（Forensic Soundness）

1. **原件零修改与身份复核**
   - 所有登记在 `raw_evidence` 的检材必须以只读标志（`O_RDONLY`、`O_NOFOLLOW`、SQLite `mode=ro&immutable=1`）打开，拒绝一切符号链接与目录穿越。
   - 读取流式数据及调用外部只读模板前后，必须核对文件 `fingerprint`（`dev/ino/size/mtime_ns/ctime_ns`）与 `SHA-256`；一旦原件或临时工作副本被外部程序改动，立即拒收结果并报错。
2. **原子派生与溯源单**
   - 所有文件头修复、二进制配置转明文、归档解压、镜像内文件提取、HTTP 对象重组均须经 `CaseWorkspace.derive` 原子落盘至本案 `derived/`，并自动旁存 `.provenance.json`（记录源 `uri`、源 `sha256`、产物 `sha256` 与操作元数据）。
   - 多案件通过 `ProjectHub` 严格物理隔离，任何跨案件 `vfs://` 指针访问或切案后的过期写入请求必须立即拒绝。
3. **子进程安全红线**
   - 严禁使用 `os.system`、`os.popen`、`subprocess.getoutput` 或 `shell=True`。
   - 所有 `subprocess` 调用必须显式传入参数数组、`shell=False`、受控工作目录与明确 `timeout`（对于长耗时托管进程须具备显式超时或取消终止回收机制）。

## 6. 多语言编码与计算精度规范

1. **Python (`services/daemon` & `scripts`)**
   - 兼容 Python 3.12+，守护进程核心仅依赖标准库，确保离线环境开箱即跑。
   - 解析不可信检材格式（ZIP/TAR、PE/ELF、PCAP/PCAPNG、`regf` Hive、`.evtx`、`.blf`、SQLite 页、C2PA/EXIF）时必须强制做偏移边界、解压膨胀比、递归深度与单次内存采样预算校验，绝不因畸形检材导致守护进程崩溃或内存耗尽。
   - 严禁依赖大模型或浮点数心算确定性结果：金额统一以整数分或 `Decimal` 精确运算，时间戳统一以整数秒 + 纳秒及显式时区偏移（竞赛默认核对 `UTC → UTC+08:00`）复算，哈希切片统一由 `AnswerGate` 按题干闭区间规则确定性截取。
2. **TypeScript (`apps/desktop/src`)**
   - 开启 `strict: true`，使用本地 ES Modules 与离线确定性构建（不引入阻塞离线构建的外部网络拉包流程）。
   - 所有异步请求、事件轮询、定时器与图片 `ObjectURL` 必须绑定当前活跃案件会话，切换案件或关闭面板时立即取消并释放资源。
3. **Rust (`apps/desktop/src-tauri`)**
   - 遵循 `cargo fmt` 规范并通过离线 `--locked` 单元测试；FFI 封装须写明 `// SAFETY:` 不变量注释，严格校验切片长度、只读连接状态与查询超时。
   - macOS 动态库与打包资源必须保持构建摘要确定性（固定 `@rpath` install_name，不混入随机临时构建路径）。

## 7. 测试门禁与无人值守执行规范

1. **测试驱动与合成样本覆盖**
   - 每新增一类格式解析器、修补一处提取逻辑或增加一个 RPC 接口，必须在 `scripts/gen_fixtures.py`（或单元测试构造器）中补充对应的确定性微型样本，并在 `tests/test_*.py` 中验证端到端解析值、溯源链与边界异常。
   - 涉及前端交互与原生宿主的改动，须同步维护 `scripts/ui_test.*` 与打包自检，保证 `./scripts/verify.sh --clean` 一次性全绿（含桌面编译与 `ForenDock.app` 离线打包验证）。
2. **无人值守连续交付**
   - Agent 在执行长任务时应自主排障、自主拍板工程细节并将重要设计取舍追加记录至 `docs/DECISIONS.md`，不因非阻断性细节停顿等待人工输入，直至目标清单全部闭环并通过 `--clean` 验收。
