# 证枢 ForenDock

> 面向电子数据取证竞赛（数证杯 / 美亚杯 / 盘古石杯等）与实战研判的**纯本地、零拷贝、人机协同全赛道数字取证桌面客户端**。

**证枢（ForenDock）** 采用 **“多案件强隔离沙箱 + 异步 DAG 处理核心 + 七大赛道深度解析引擎 + 三模态工具适配层 + 一级侧边栏多视图工作台 + CLI Agent 旁路协同”** 的双进程解耦架构。系统在不上传任何检材字节的前提下，用纯代码极速完成固定取证流水线，用 `fdock` CLI / MCP 无缝桥接 **Codex CLI、Claude Code、OpenCode、Pi** 四大 Agent 宿主，并让选手在同一本地工作区内实时共览检材、调用外部桌面工具回流产物、核验复杂多模态图像。

## 一、六大客户端核心子系统

1. **项目与案件隔离机制（Project & Case Isolation）**
   - 顶层项目中心统一管理多场竞赛或多个独立案件；每个案件拥有物理隔离的独立沙箱（`raw_evidence/` 只读原件登记、`derived/` 派生明文与修复件、`overlays/` 无损仿真差分配置、`imports/` 外部软件产物回流箱、`agent_sessions/`、`logs/` 与独立 `case.db`），跨项目寻址硬阻断。
2. **异步处理核心（Processing Core & DAG Engine）**
   - 内置后台任务池与有向无环图（DAG）流水线调度器：检材导入即按真实魔数自动分流并发解析，支持流式进度上报、取消/重试、SHA-256 幂等缓存以及线索黑板已知口令触发加密归档自动解锁重解析。
3. **七大赛道数据解析核心（Unified Data Analyzers，忽略无人机赛道）**
   - **计算机取证**：Windows 与**国产操作系统（统信 UOS / 银河麒麟 Kylin）**痕迹、注册表/LNK/日志、运维工具（Xshell/FinalShell/Navicat/DBeaver）连接配置、Office 元数据、隐写与嵌套文件扫描、**本地 AI 模型检材（GGUF / Safetensors / Ollama / 本地对话库）**解析。
   - **手机取证**：**Android（含 `ABX` 二进制 XML 明文还原）+ iOS（`Manifest.db` 备份路径映射还原）+ 鸿蒙 HarmonyOS（`.hap` / `module.json5` / ArkData RDB）** 三端解析、小众 IM 跨表关联查询、**SQLite Freelist/未分配页删除记录恢复**。
   - **服务器取证**：启动持久化排查、宝塔面板/Nginx/Docker 集群与网站路由重构、**大语言模型服务（Ollama / vLLM / Dify / FastGPT）部署与 Prompt 重构**、**向量数据库（ChromaDB / FAISS / Qdrant）文档原文提取**、关系型与**国产数据库（达梦 DM / 人大金仓 Kingbase）**配置及涉案资金精确 SQL 核算。
   - **程序功能分析**：Windows PE（CFF Explorer 级头部/节表 **Shannon 熵加壳检测**/IAT 敏感 API 行为分类/资源信息）、Linux ELF、Android APK/DEX 静态功能画像，以及内置编码/哈希（含 CRC32/CRC64）/已知密钥加解密配方沙箱。
   - **网络流量分析**：PCAP/PCAPNG 协议分层统计、DNS/HTTP/TLS SNI 解析、**HTTP 传输文件自动重组落盘**、端口扫描/目录爆破命中点/反弹 Shell 命令流/加密 Webshell 异常识别。
   - **车联网取证**：车辆 VIN 校验、车机与 **T-BOX 配置及远程代理提取**、**`.dbc` 信号矩阵解析与 `.asc`/`candump` CAN 总线报文物理量解码**、**EDR 碰撞前后车辆状态还原**、**异常 CAN 报文注入判定**。
   - **AI 鉴伪**：魔数 vs 扩展名伪装校验、EXIF/XMP/IPTC 提取、**C2PA (`c2pa` JUMBF) 创作溯源链还原**、SD/ComfyUI/Midjourney/AIGC 显隐式生成参数识别、局部重压缩统计异常网格预筛、多源时间戳矛盾溯源。
4. **三模态工具适配层（ToolHub — 对齐大赛 30 类参考工具）**
   - 整合 **Tier 0 内置微工具台**、**Tier 1A 受控 CLI 适配器**（Volatility 3、MemProcFS、Sleuth Kit、JADX、tshark、SQLCipher、DuckDB、QEMU 等）与 **Tier 1B 外部桌面 GUI 工具联动器**（一键生成派生副本/链接克隆 `.vmx` 唤起本机 VMware、夜神/雷电模拟器、Navicat/Fqlite、WinHex、IDA/x64dbg、VeraCrypt/Passware、Wireshark、R-Studio、CFF Explorer，并自动监听 `imports/` 回流产物入库）。
5. **功能展示层（一级侧边栏 + 七大视图桌面工作台）**
   - 纯本地双进程零传输压力架构（`apps/desktop` Tauri 2 Rust + TypeScript 工作台 ⇄ 本地 IPC 路径指针通信 ⇄ `services/daemon` Python 3.12 守护进程），涵盖**项目中心、处理核心监控、三栏勘验工作台、仿真与外部工具中心、赛题看板与答案门禁、证据链与 WP 导出、设置中心**。
6. **全局与案件设置模块（Settings Center）**
   - 统一配置项目隔离存储路径、并发线程、竞赛时区基准（`UTC+08:00`）、四大 CLI Agent 宿主与本地/云端模型端点、30 类外部 CLI/GUI 工具自定义路径与一键探测。

## 二、核心文档与快速验证

- [`PLAN.md`](./PLAN.md)：`Phase 1 ~ Phase 6` 完整架构升级与七大赛道实施路线图。
- [`AGENTS.md`](./AGENTS.md)：无人值守自驱开发宪章、取证证据零遮盖准则、宿主机零安装红线与 Git 单主干规范。
- [`docs/TOOLCHAIN.md`](./docs/TOOLCHAIN.md)：大赛 30 类参考工具（剔除无人机）三模态适配映射总清单。
- [`docs/DECISIONS.md`](./docs/DECISIONS.md)：架构与工程实现决策台账。

```bash
# 运行全栈自动化验收门禁（协议检查 + 七大赛道微缩检材生成 + 单元/集成测试 + 桌面端编译检查）
./scripts/verify.sh

# 一键启动本地守护进程与可视化桌面工作台（Phase 5 交付后可用）
./scripts/start_dev.sh
```
