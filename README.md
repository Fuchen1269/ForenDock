# 证枢 ForenDock

> 面向“数证杯”等电子数据取证竞赛与实战研判的**纯本地、零拷贝、人机协同数字取证桌面客户端**。

**证枢（ForenDock）** 采用 **“一级侧边栏多页工具台 + 0-LLM 极速确定性预处理流水线 + 现成 CLI Agent 旁路联动 + 全局共享线索黑板”** 架构。系统不重复造大模型循环轮子，而是通过统一的 `fdock` CLI / MCP 双模接口原生兼容 **Pi、Claude Code、Codex CLI、OpenCode**；让确定性代码在秒级跑完固定取证套路，让 AI 专注跨检材关联与写 SQL 算账，让选手在同一本地工作区内零延迟翻阅磁盘、接管仿真并协查复杂多模态图片。

## 一、核心架构亮点

1. **纯本地双进程解耦 · 零传输压力**
   - **UI 客户端进程（`apps/desktop`）** 与 **取证守护进程（`services/daemon`）** 完全分离。
   - 本地 IPC 管道（Unix Domain Socket / Windows Named Pipe）**仅传 KB 级 JSON 事件与 `vfs://` 路径指针**；几十 GB 的磁盘 Hex 扇区、百万行 SQLite 记录与本地相册原图全部由桌面端在本地磁盘只读零拷贝直读，0 网络上传、0 序列化卡顿。
2. **借壳主流 CLI Agent · 旁路实现人机同屏协同**
   - 右栏直接兼容运行 `Codex CLI`、`Claude Code`、`OpenCode` 或 `Pi`（自由对接云端大模型或本地 Ollama/vLLM 上的开源模型）。
   - Agent 调用本地 `fdock` 命令或 MCP 工具时，自动通过 IPC 旁路驱动工作台跳转文件视图、同步**全局线索黑板**（新密码入库自动后台撞库解锁加密包），或触发 **`fdock ask-human` 异步人工识图卡片**（弥补本地小模型多模态短板）。
3. **0-LLM 极速确定性流水线（Fast Pipelines）**
   - 检材导入瞬间由纯代码 DAG 并发完成固定取证流程（分区/归档扫描、Android `ABX` 二进制 XML 批量转明文、魔改文件头识别修复、宝塔/Docker 离线提密、PCAP 秒级画像、EXIF GPS 提取），10 秒 ~ 2 分钟直出《案件全景索引 (`case_manifest.json`)》，不浪费一个 LLM Token。
4. **分级工具链与免安装原生引擎（详见 [`docs/TOOLCHAIN.md`](./docs/TOOLCHAIN.md)）**
   - **Tier 0 内置纯代码引擎**：零外部软件安装即可运行文件头修复、ABX 解码、EXIF 解析、PCAP 明文流提取、离线服务器配置提密、只读 SQLite 资金核算与 `UTC → UTC+8` 机评答案格式门禁。
   - **Tier 1 受管外部引擎（按需配置接入）**：统一封装磁盘挂载、内存取证（MemProcFS / Volatility 3）、移动逆向（`jadx`）、密码解密（SQLCipher / Dislocker）、流量分析（`tshark`）与无损差分盘仿真（QEMU COW Overlay）六大分类注册表与 Adapter。

## 二、UI 架构（最左侧一级侧边栏 + 五大功能页面）

```mermaid
flowchart LR
  subgraph Client["证枢 ForenDock 桌面客户端 (Tauri 2 + React)"]
    Sidebar["最左侧一级侧边栏 (Activity Bar)"]
    subgraph Pages["五大顶层页面"]
      P1["1. 勘验工作台 (VFS树 + 线索黑板 + Dockview工具台 + 内嵌Agent面板)"]
      P2["2. 赛题与答题卡 (题号矩阵 · 格式与UTC+8时区门禁 · 待人工协查队列)"]
      P3["3. 仿真集群中心 (多节点网段 · COW差分盘快照回滚 · 人工键鼠互斥锁)"]
      P4["4. 工具链与 Skill 库 (六大类工具状态清单 · SKILL.md 竞赛SOP管理)"]
      P5["5. 证据链与 WP 导出 (SHA256+偏移量可复核快照 · 一键导出 Writeup)"]
    end
    Sidebar --> Pages
  end

  subgraph Bridge["双模旁路工具层"]
    FDock["fdock CLI & fdock-mcp"]
  end

  subgraph Daemon["独立后端守护进程 (Python forendock-daemon)"]
    Engine["0-LLM 极速流水线 + Tier0/Tier1 工具路由 + 密码撞库监听 + AnswerGate"]
  end

  Client <-->|"本地 IPC (仅传 JSON 事件与 vfs:// 路径指针)"| Daemon
  P1 -->|"内嵌终端调用"| FDock
  FDock <-->|"本地 IPC 请求 / ask-human 阻塞唤醒"| Daemon
```

## 三、仓库目录与核心文档导航

- [`PLAN.md`](./PLAN.md)：`M0 ~ M5` 分阶段无人值守开发实施路线图与验收清单。
- [`AGENTS.md`](./AGENTS.md)：AI Agent 无人值守研发宪章、宿主机零安装红线、零拷贝 IPC 边界与 Git 单主干（`main` + 临时分支即用即合）规范。
- [`docs/TOOLCHAIN.md`](./docs/TOOLCHAIN.md)：六大类外部取证工具链与 CLI Agent 宿主分类清单、探测标准及降级矩阵。

```text
ForenDock/
├── apps/desktop/          # Tauri 2 (Rust) + React 19 + TypeScript 桌面工作台客户端
├── services/daemon/       # Python 3.12 独立守护进程、0-LLM 流水线、Tier0 引擎与 fdock CLI/MCP
├── packages/protocol/     # 前后端共享 IPC JSON-RPC 2.0 协议与数据结构契约
├── skills/                # 面向数证杯高频题型的中文 SKILL.md 技能包
├── scripts/               # gen_fixtures.py 微缩合成检材生成器 & verify.sh 自动化验收门禁
├── tests/fixtures/        # 自动生成的 MB 级全真微缩测试检材集
├── docs/                  # TOOLCHAIN.md 工具分类清单 & DECISIONS.md 自主架构决策记录
├── PLAN.md
├── AGENTS.md
└── README.md
```
