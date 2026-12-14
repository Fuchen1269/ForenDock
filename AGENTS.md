# AGENTS.md — 证枢 (ForenDock) 开发规范与无人值守工程宪章

本文档为所有参与 `ForenDock` 仓库研发的 AI Coding Agent（如 Codex）提供最高优先级的架构红线、环境纪律与自主推进准则。

## 1. 无人值守自驱准则与宿主机环境红线（最高优先级）

1. **全程无人值守自主决策（Zero-Prompt Autonomous Execution）**
   - 开发过程中**不要停下来向用户提问或等待人工确认**。遇到任何架构细化、边缘情况、依赖取舍或 UI 交互补充，一律遵循“取证只读安全、本地零拷贝、最小外部耦合、竞赛解题效率优先”的原则，**直接采用最稳健的推荐方案落地**。
   - 重要的自主架构决策、协议扩展或环境适配方案，请简明扼要地追加记录到 `docs/DECISIONS.md`。
2. **宿主机零安装红线（暂缓系统工具安装，代码编写不限）**
   - **严禁向当前宿主操作系统安装任何外部取证工具、系统包或内核驱动**（严禁执行 `brew install`、`apt`、`port`、`sudo`、全局包安装，也不要联网下载重型第三方取证二进制程序）。
   - **代码编写本身不做任何限制**：
     - 对于 `docs/TOOLCHAIN.md` 中列出的外部二进制工具（如 QEMU、Volatility 3、MemProcFS、`jadx`、`tshark`、`ewfmount` 等），统一在代码中编写完整的**六大类工具注册表、路径/版本探测接口（Probe）、Adapter 封装层、UI 清单管理页面以及 Mock/Fake 测试桩**；未检测到外部二进制时必须优雅降级并清晰提示，绝不崩溃。
     - **大力编写 Tier 0 纯代码原生取证引擎**：充分利用纯 Python / Rust 代码直接实现免外部依赖的高频取证解析器（如魔改文件头识别与派生修复、Android `ABX\x00` 二进制 XML 转明文、EXIF GPS 提取、PCAP/PCAPNG 包头与明文流解析、宝塔/Docker 离线配置提密、SQLite 只读资金流水核算、线索黑板 ZIP 撞库、机评格式与时区校验门禁）。
3. **Git 单主干铁律（禁止堆积分支）**
   - 仓库**只允许保留 `main` 作为唯一长期分支**，严禁创建 `dev`、`develop` 或遗留多个 `feature/*` 分支。
   - 小步原子功能直接在 `main` 验证后提交；若某项复杂改动确需短期隔离，仅允许创建单个临时分支 `tmp/<short-slug>`，且在验证通过后**必须立即合并回 `main` 并删除该临时分支**（`git checkout main && git merge tmp/<short-slug> && git branch -d tmp/<short-slug>`）。
   - 每个里程碑收尾前必须检查 `git branch`，确保只剩 `main` 一个分支。

## 2. 前后端解耦与“零传输压力”架构红线

本项目是面向 20 GB ~ 100 GB 级检材的**纯本地原生桌面客户端**，严格实行 **UI 进程（`apps/desktop`）** 与 **Python 守护进程（`services/daemon`）** 双进程分离：

1. **严禁跨进程搬运检材字节流**
   - 本地 IPC 通道（Unix Domain Socket / Windows Named Pipe，JSON-RPC 2.0）仅作为**控制面（Control Plane）**，只传输状态事件、结构化摘要（≤ 4,000 tokens）以及 `vfs://` 或本地文件路径指针 + 偏移量/行号。
   - 绝对禁止在 IPC 消息中传输原始镜像扇区块、大文件内容、全量数据库导出或原图 Base64。
2. **重数据走桌面端本地零拷贝数据面（Data Plane）**
   - Hex 扇区查看器通过本地文件随机 `seek` / `mmap` 按可视窗口（4 KB ~ 64 KB）只读分页读取；
   - SQLite 表格查看器以只读模式（`SQLITE_OPEN_READ_ONLY` / `?mode=ro`）直连本地挂载路径执行分页查询；
   - 本地相册图片通过桌面端受控本地文件协议直接渲染。
3. **借壳现成 CLI Agent（不重复造 LLM 循环轮子）**
   - 不自研复杂的 LLM 对话循环与上下文压缩器；通过 `fdock` CLI + `fdock mcp` 双模暴露取证能力，配合右栏内嵌终端/桥接器直接兼容 **Pi、Claude Code、Codex CLI、OpenCode**。
   - 当外部 Agent 调用 `fdock focus`、`fdock clue` 或 `fdock ask-human` 时，经本地 IPC 旁路联动 `forendock-daemon` 与桌面工作台，实现视图同屏跳转与人工多模态识图阻塞/唤醒闭环。

## 3. 电子数据取证完整性红线（Forensic Soundness）

1. **原始检材 100% 只读**：任何代码严禁以写模式打开原始检材文件；文件头修复、ABX 转译、解密数据库与提取产物一律输出至案件工作区的 `workspace/derived/` 目录，并记录源路径与 SHA-256。
2. **无损差分仿真与原密备份**：QEMU 仿真命令生成器必须强制基于 `qcow2` COW 差分盘（`workspace/overlays/`）；凡涉及在差分盘绕过或重置系统密码（如 `/etc/shadow`），**必须先将原密码哈希文件完整备份至 `workspace/derived/`**，防止破坏赛题原始答案。
3. **零心算确定性门禁**：哈希切片、时间差计算、时区换算（默认核查 `UTC → UTC+8` 北京时间）及涉案资金聚合统计，必须由 Python / SQL 确定性代码计算并经过 `AnswerGate` 校验。

## 4. UI 架构与工具返回规范

- **一级侧边栏 + 五大页面**：最左侧固定一级导航侧边栏（Activity Bar），切换 **`勘验工作台`**、**`赛题与答题卡`**、**`仿真集群中心`**、**`工具链与 Skill 库`**、**`证据链与 WP 导出`** 五大页面，切页不丢失后台会话状态。
- **工作台同屏协同**：必须支持 `followAgent` 视角跟随开关（关闭时不抢占用户焦点）、`vfs://` 深链接跳转、数据行右键 `@引用发给 Agent` / `钉入线索黑板` 以及仿真终端“人工键鼠互斥锁”。
- **统一四段式工具输出**：`fdock` 所有子命令与 MCP 工具统一输出 `{ summary, data, artifact_path, hints }`，单次 `data` 控制在 4,000 tokens 以内；所有外部子进程调用强制 `shell=False` 并设置明确 `timeout`。

## 5. 自驱验证闭环

- 按照 `PLAN.md` 中的 `M0 → M5` 顺序逐阶段实施，依托 `scripts/gen_fixtures.py` 生成的微缩全真检材编写自动化测试。
- 每完成一个模块或里程碑，立即运行 `./scripts/verify.sh` 自检、更新 `PLAN.md` 复选框、提交干净的 `main` 分支 Commit，直至全部里程碑交付完毕。
