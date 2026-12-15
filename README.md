# 证枢 ForenDock

证枢是面向电子数据取证竞赛的本地桌面工作台。用同一份检材做赛道分析、按时间和来源核对发现、把证据绑定到赛题，再导出机评答案和解题记录。演示案件内置 78 个合成文件和 8 道题，无需外部取证程序或在线模型。

## 启动桌面

在仓库根目录运行

```sh
./scripts/start_dev.sh
```

首次启动会离线编译 TypeScript、Rust 数据层和本机窗口，生成演示检材并启动守护进程。macOS 默认使用 AppKit 和 WebKit，其他平台可用本机浏览器。关闭原生窗口，或在启动终端按 `Ctrl+C` 结束会话。重复启动沿用已有案件。

**macOS 可双击启动**。在 Finder 中打开 `apps/desktop/out/ForenDock.app`。从源码重新生成可运行 `./scripts/package_desktop.sh --test`。这是使用本机现有 Python 3.12 的本地构建，使用临时签名，未经公证。桌面包和开发脚本共用本仓库的 `workspace/`，同一工作区同时只启动一个守护进程。移动仓库或更换解释器后请重新打包。

1. 在**项目中心**点**加载演示案件**。进入工作台后可切到**处理核心**查看任务进度、依赖批次、异常和复用结果。
2. 在**勘验工作台 → 车联网**选择 `drive.asc` 的 `Speed`。点击观察点回到原日志，核对单位、帧号和 DBC。右键可将这一行钉到黑板或发到 Agent 队列。
3. 选中 Q3，在 **SQLite** 页查看 `ledger.sqlite` 的 `transfers` 表。按 `posted` 状态对 `amount_cents` 核算，3 笔净额应为 `101.25`。把计算凭证带入答题卡，再提交答案。
4. 选中 Q5，绑定 `trace.pcap` 的抓包摘要，复算首末包相差 `2.75` 秒。进入**证据链**核对原件摘要和提交版本，导出 CSV、JSON、TXT 或 Markdown。
5. 在**仿真与工具**查看差分方案或准备工作副本。要打开外部查看器，先在**设置中心**绑定本机可执行文件，再对选定检材确认启动。工作台会核对原件和独立副本的 SHA-256。

用 `⌘ K` 或 `Ctrl K` 搜索文件、线索和题目。`Alt 1` 至 `Alt 7` 切换页面。关闭**视角跟随**后，外部定位只提示，不切走当前视图。

![演示案件工作台中的 CAN 车速曲线、异常帧、原件目录与协作栏](docs/workbench.png)

### 启动选项与本机要求

| 选项 | 用途 |
| --- | --- |
| `--workspace /绝对路径` | 在指定目录保存工作区。默认是仓库下的 `workspace/`，也可设置 `FDOCK_WORKSPACE` |
| `--browser` 或 `--no-open` | 打开默认浏览器，或仅输出本机会话地址。地址带临时授权，请勿分享 |
| `--reuse` | 连接该工作区已经运行的守护进程，退出桌面时保留它 |
| `--no-build` | 复用现有本机构建和检材。前端源码或清单校验不符时请重新构建 |
| `--tauri` | 可选 Tauri 2 宿主，需要本机已有对应依赖缓存与平台 SDK |

- 使用 Python 3.12+、Node.js、npm、TypeScript、支持 2024 edition 的 Rust/Cargo 和系统 SQLite。macOS 窗口需要 Clang 与 Cocoa/WebKit SDK。脚本不安装软件、不下载依赖。
- 本次验证环境为 macOS arm64、Python 3.12.13、Node 26.4.0、npm 11.17、TypeScript 5.9.3、Rust 1.97.1。`PYTHON` 和 `TSC` 可分别指向已有解释器和编译器。默认先找 `python3.12`，TypeScript 从本地包、已有 npm 缓存或 PATH 解析。Rust 依赖见 [Cargo.lock](apps/desktop/src-tauri/Cargo.lock)，需已在本地缓存。
- [Rust 桥接层](apps/desktop/src-tauri/src/lib.rs)和默认原生窗口均已编译运行。当前机器缺少 Tauri 2 宿主依赖，已检查其代码格式、工程元数据与配置，未完成该可选宿主的链接和启动。Windows 命名管道也需在对应系统复验。

## 案件如何流转

- **项目中心**为每个案件分配独立目录、`case.db` 和本地会话。默认位置是 `workspace/projects/<id>/`。全局的 `projects_dir` 只影响后续项目。封存前先切换案件，移除已封存案件会将其目录移到工作区 `trash/`。项目导出包包含索引、审计记录、题答历史和逐文件 `SHA256SUMS`，不打包原件或会话授权。有题目且证据复核通过时，按当前版本生成四种答题文件。检查 `report_status.json` 可了解未打包原因。
- **处理核心**依次发现文件、分块计算摘要、分派分析器、发布索引与 `case_manifest.json`。相关文件按依赖先后分析。用任务 ID 查询进度和阶段耗时，失败或取消后可重试。缓存考虑源文件与配套文件的变化。
- **只读数据面**按登记路径访问原件。`raw_evidence/` 对应原件区域，允许引用工作区外的只读路径。修复、转译和重组写入 `derived/`，仿真方案放入 `overlays/`。本机 Rust 层读取 4–64 KiB 窗口、分页 SQLite 和受控图片。原始扇区、整库和图片不经过 Python 控制通道。
- **工具与回流**只把校验过的独立工作副本交给受支持的外部查看器。将完成的外部产物放入当前案件的 `imports/`，文件稳定后后台自动登记。大文件可先写 `.part`，写完再改名。原始检材请放在只读介质上，实际工作区由当前用户独占。
- **提交与复核**保留源文件、派生证据、配套文件的 URI 和 SHA-256 快照，以及方法、行号或字节偏移。改答案保留历史。导出遇到证据身份变化会提示复核。资金按整数分计算，北京时间使用 `UTC+08:00`。跨赛道时间线保留原始时间，碰撞相对秒单独显示。

## 用演示案件核验解析结果

| 选择的文件 | 操作与核对值 |
| --- | --- |
| `metrics.sqlite` | 浏览 `session_stats`，核对 `file_hash`、`token_count` 的值及长中文单元格末尾的「末尾校验 🧭」。 |
| `mobile/android/chat.sqlite` | 在**移动研判**查看历史与残留，回到原库核对 `messages` 表。用右栏终端的 `mobile template discover --uri @current` 查看候选列。 |
| `sealed.zip` | 选**解压 ZIP**，在弹窗输入合成样本口令 `FD-Lab-17`。在任务中打开派生的 `ledger.csv`，服务器赛道应有 3 笔已入账流水，净额 `101.25`。 |
| `campus.raw` | 选**镜像目录**，打开 FAT16 的 `西区 2024 年度报表.csv`。该文件分布在两段簇中，24 笔合计 `30.00`。超过自动提取预算的可用条目可按需提取。 |
| `computer/Windows/` | 计算机赛道查看 SYSTEM 的 `FD-LAB-17`、SOFTWARE 的构建号 `22631`、SAM 的 RID `1001`。在时间线中核对 `System.evtx` 事件 6005、6006，相差 100 纳秒。 |
| `trace.blf` | 车联网赛道选择此日志，核对 13 帧中落入碰撞前后各 5 秒的 11 帧。点曲线上的观测点回到原始对象或压缩容器，帧号和解压偏移见记录详情。 |
| `bands.wav` | 打开**语谱图**，前两秒左右声道峰值为 1000 Hz 和 500 Hz，后两秒为 2000 Hz 和 1500 Hz。点击图中位置可回到相应采样的 Hex 窗口。 |

磁盘和归档的派生成员均在本案 `derived/` 内登记，旁存 `.provenance.json`。支持未加密 FAT12/16/32、传统 ZipCrypto 的存储或 Deflate 成员。解析范围、单次上限及未解析项的含义见[决策记录](docs/DECISIONS.md)。

## 七大赛道

| 赛道与检索名 | 在演示案中核对 |
| --- | --- |
| 计算机 `computer` | FAT 镜像、统信 UOS、麒麟与 Windows Hive、EVTX、文档元数据、文件头和尾部附加数据、GGUF、Safetensors、Ollama 清单及对话库 |
| 手机 `mobile` | Android ABX 转译、iOS Manifest.db 路径映射与 Plist 类型、鸿蒙 HAP 清单与首选项、RDB、SQLite 自由页和未分配区候选残留 |
| 服务器 `server` | 宝塔、站点指令、历史与调度记录、部署变量、容器挂载与 Compose 依赖、模型服务、ChromaDB 文档、其他向量库随附导出、达梦和金仓配置、流水核算 |
| 程序分析 `binary_program` | PE 节表、熵、导入类别和资源，ELF 依赖，APK/DEX 结构与普通常量。全程静态读取 |
| 网络流量 `network_pcap` | PCAP/PCAPNG 时间与协议统计、DNS、TLS 主机名、HTTP 多对象重组和异常会话线索 |
| 车联网 `iov_can` | VIN、T-BOX、DBC 信号矩阵、ASC、candump 与 BLF 解码、碰撞前后状态和异常帧 |
| AI 鉴伪 `ai_forensics` | 伪装扩展名、EXIF GPS、XMP、IPTC、C2PA JUMBF 声明、SD/ComfyUI 参数、图像局部统计网格、时间矛盾与 WAV 语谱图 |

残留片段、程序熵值、流量异常和图像统计结果需要结合原件复核。读取 C2PA 声明不代表签名或信任链通过验证。微工具可校验短输入的已知算法参数。部署配置与命令历史只索引支持的普通字段，遇到未收录项按来源复核。平台不批量采集可复用凭据，不将黑板线索用作归档口令。密封归档默认进入复核队列，解压需要逐件选定并输入已知口令。另行取得的明文可经回流箱独立登记。

## CLI 与 MCP

保持工作台运行，在仓库根目录的另一个终端使用 `./fdock`。也可先运行 `./forendock-daemon --workspace /绝对路径`，在每条命令的子命令之前指定相同的 `--workspace`。在已生成检材的环境可用 `./fdock project demo` 打开演示案件，然后用 `./fdock job list` 确认任务成功。

```sh
./fdock case status
./fdock job list
./fdock analyze stats
./fdock analyze search --track iov_can --kind edr
./fdock analyze timeline --track mobile
./fdock micro crc64 --value 123456789
./fdock questions list
./fdock answer list --current
./fdock report preview
./fdock skills list
./fdock help sql
./fdock help mobile
```

CLI 与 MCP 共用 [协议契约](packages/protocol/README.md)，返回 `summary`、`data`、`artifact_path`、`hints`。单次 `data` 最多 4,000 个 UTF-8 字节，按 `next` 继续传 `--cursor`。用 `./fdock agent setup codex` 在本案 `agent_sessions/` 下生成宿主配置、引导和技能副本。另支持 `claude-code`、`opencode` 和 `pi`。`./fdock mcp` 通过标准输入输出服务。配置生成不会自动启动模型或传出检材。

**常用操作**

- 在**勘验工作台 → 移动研判**核对应用与分身、消息差异、WAL 提交历史、附件和账本。用 `./fdock mobile inventory` 列出来源，再按[三端应用证据](skills/mobile-tri-os/SKILL.md)追溯字段。来源或裁决变更后，标为「已过期 · 待复核」的赛题需复核并重新提交才能导出。
- 在右栏终端输入 `search --uri @current`、`timeline --uri @current` 或 `schema @current`。`@current` 指向当时选中的本案文件，只用于工作台的 URI 参数。翻页沿用原查询，方向键可回看当前会话最近 40 条成功命令。宿主设置可分别复制会话目录和启动命令。
- 在系统终端执行 `./fdock analyze detail <实体ID>`，后续页传 `--cursor <next>`。拼接各页 `data.text` 可还原已索引的单条 JSON。工作台可直接点**分页查看索引全文**。
- 用 `./fdock disk extract <镜像URI> <目录项偏移> --wait` 提取镜像内选定文件。偏移取自 `disk_entry`，接受十进制或 `0x` 十六进制字节数。
- 用 `./fdock archive unlock <归档URI> --wait` 在交互终端按提示输入已知口令，或在工作台输入 `unlock @current` 打开专用弹窗。口令不放进命令行、任务、日志或溯源单。此操作不向 MCP 开放。

## 验收与源码

```sh
./scripts/verify.sh
./scripts/verify.sh --clean
```

常规验收检查主分支、协议生成、合成检材、TypeScript 严格编译与产物完整性、Rust 格式与测试、Python 单元与集成测试，并在可用时运行界面联调。`--clean` 强制运行真实 Chromium 流程，macOS 上还会验证原生 WebKit、打包并启动 `.app`。最后检查工作树无改动且只有本地 `main`。可用 `FDOCK_PLAYWRIGHT` 和 `FDOCK_CHROMIUM` 指向现有的 playwright-core 模块和 Chromium 可执行文件。

[移动专项验收](tests/test_mobile_acceptance.py)使用合成检材复算 FD-M07、去报告对照、随机盲案和 V01–V13 正反例。单测包含 2,000 条记录的快速基准。可用以下命令单独运行验收或生成 20,000 条记录的 [Mac 性能报告](scripts/verify_mobile_perf.py)。测试在临时目录建案，结束时自动清理。

```sh
PYTHONPATH=services/daemon:. python3.12 -m unittest tests/test_mobile_acceptance.py -v
python3.12 scripts/verify_mobile_perf.py --scale standard --json
```

大文件专项可用 `FDOCK_LARGE_GIB=20 ./scripts/verify.sh`，支持 1 至 100 GiB。脚本在临时目录创建稀疏 RAW，校验全长摘要、进度与首中尾窗口。需要支持稀疏文件的文件系统，不用于衡量物理磁盘速度。

[验收计划](PLAN.md) · [架构决策与格式边界](docs/DECISIONS.md) · [工具清单](docs/TOOLCHAIN.md) · [九套竞赛技能](skills/README.md) · [合成检材](tests/fixtures/README.md) · [开发规范](AGENTS.md)
