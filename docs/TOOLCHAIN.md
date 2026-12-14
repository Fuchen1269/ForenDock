# 取证工具链与外部依赖分类清单 (TOOLCHAIN.md)

> **当前阶段策略说明**：当前开发周期内**暂缓在宿主机操作系统安装任何外部取证软件或系统驱动**。本文档作为全量工具分类清单与适配器（Adapter）契约标准；代码层面对以下外部工具统一实现 **注册表配置 + 本机可执行路径探测（Probe）+ 未安装优雅降级 + Mock/合成检材测试桩**，同时优先使用纯 Python / Rust 原生代码实现免外部依赖的高频解析能力。

## 一、工具接入分级策略

为了兼顾“零外部安装即可跑通核心开发与自测”和“比赛环境装齐工具即可满血运行”，所有取证能力按依赖形态分为三级：

1. **Tier 0 · 原生内置能力（零外部安装，代码直接实现）**
   - 文件魔数签名识别与损坏文件头派生修复（PNG/JPEG/GIF/ZIP/RAR/7Z/PDF/SQLite/PE/ELF/PCAP/PCAPNG/EWF）。
   - Android 12+ 二进制 XML（`ABX\x00`）纯代码明文转译器。
   - PCAP / PCAPNG 基础文件头、抓包起止时间、耗时秒数与 OS Build 注释提取器。
   - Linux 服务器静态配置解析器（宝塔面板配置、Nginx/Apache 站点、Docker `config.v2.json` 离线容器拓扑、crontab/history/shadow 哈希备份）。
   - SQLite 只读分页查询、涉案资金流水聚合核算与机评答案格式/时区（`UTC → UTC+8`）校验门禁。
2. **Tier 1 · 外部 CLI / 引擎二进制（受管路径探测 + Adapter 封装，当前暂不安装）**
   - 由 `forendock-daemon` 的 `ToolRegistry` 统一管理路径、版本探测命令、超时策略与未就绪提示，并在客户端 **“工具链与 Skill”** 页面可视化展示就绪状态。
3. **Tier 2 · 外部推理大脑（BYO-Agent CLI 宿主，按需接入）**
   - 客户端右栏 PTY 终端或 RPC 桥接器直接调用用户本机已有的 CLI Coding Agent，不绑定单一模型或厂商。

## 二、六大取证工具域分类清单（Tier 1 外部工具注册表标准）

### 1. 磁盘镜像与文件系统取证类 (`category: disk_fs`)

| 工具标识 (`tool_id`) | 对应软件 / 二进制 | 核心竞赛用途 | 探测命令示例 | 未安装时的降级 / 替代方案 |
| :--- | :--- | :--- | :--- | :--- |
| `ewfmount` | `libewf` (`ewfmount` / `ewfinfo`) | 挂载 `.E01` 专家证人格式磁盘镜像并读取元数据 | `ewfmount -V` | Tier 0 读取 EWF 头部信息；提示挂载需启用 `libewf` 或容器引擎 |
| `qemu-img` / `qemu-nbd` | QEMU Disk Utilities | `.vmdk` / `.vhd` / `.vhdx` / `.qcow2` 信息读取、只读块设备映射与 COW 差分盘创建 | `qemu-img --version` | Tier 0 识别虚拟磁盘格式头与容量；标记仿真与块挂载待就绪 |
| `tsk` | The Sleuth Kit (`mmls`, `fls`, `icat`, `fsstat`) | 分区表解析、NTFS/EXT4/FAT 目录树免挂载遍历、已删除文件恢复 | `mmls -V` | 对已挂载目录或 `.tar`/`.zip` 归档走原生文件系统只读遍历 |
| `7zz` | 7-Zip CLI (`7zz` / `7z`) | 通用归档提取、嵌套压缩包遍历及加密归档口令校验 | `7zz --help` | Tier 0 使用 Python `zipfile` / `tarfile` 处理标准归档与 ZIP 撞库 |

### 2. 内存取证与易失数据类 (`category: memory`)

| 工具标识 (`tool_id`) | 对应软件 / 二进制 | 核心竞赛用途 | 探测命令示例 | 未安装时的降级 / 替代方案 |
| :--- | :--- | :--- | :--- | :--- |
| `memprocfs` | MemProcFS (`memprocfs`) | 将 Windows 内存镜像秒级挂载为虚拟文件系统（进程、网络、注册表、内存文件 CSV） | `memprocfs -version` | 退回离线 CSV 导入分析或提示配置 MemProcFS 路径 |
| `volatility3` | Volatility 3 (`vol`) | Windows/Linux 内存深度插件分析（`cmdline`、`envars`、`filescan`、`bitlocker` 密钥提取） | `vol -h` | Tier 0 提供高性能可打印字符串/IOC/正则特征流式扫描器 |
| `yara` | YARA CLI (`yara`) | 内存转储与可疑样本特征规则批量扫描 | `yara --version` | Tier 0 使用内置字节特征与正则表达式引擎执行快速匹配 |

### 3. 移动设备与 APK 逆向类 (`category: mobile_reverse`)

| 工具标识 (`tool_id`) | 对应软件 / 二进制 | 核心竞赛用途 | 探测命令示例 | 未安装时的降级 / 替代方案 |
| :--- | :--- | :--- | :--- | :--- |
| `jadx` | JADX CLI (`jadx`) | 静默反编译涉诈/小众 Android APK，建立 Java 源码与硬编码 IP/AES 密钥检索索引 | `jadx --version` | Tier 0 直接解压 APK 提取 `AndroidManifest.xml`、证书信息、`classes.dex` 与 `.so` 常量字符串 |
| `apktool` | Apktool (`apktool`) | 资源文件、`res/xml` 与 Smali 级还原 | `apktool -version` | Tier 0 内置二进制 AXML / `ABX` 解析与资源表字符串提取 |
| `exiftool` | ExifTool (`exiftool`) | 批量提取手机相册照片/视频 EXIF 拍摄时间、设备型号与 GPS 经纬度 | `exiftool -ver` | Tier 0 内置 JPEG/TIFF EXIF IFD 与 GPS 坐标纯代码解析器 |
| `adb` | Android Platform Tools (`adb`) | 物理机/模拟器在线提权取证或动态验证（仅在允许动态验证场景使用） | `adb version` | 竞赛默认走离线 `.tar` / `.bin` 镜像静态解析流水线 |

### 4. 密码恢复、解密与结构化数据类 (`category: crypto_db`)

| 工具标识 (`tool_id`) | 对应软件 / 二进制 | 核心竞赛用途 | 探测命令示例 | 未安装时的降级 / 替代方案 |
| :--- | :--- | :--- | :--- | :--- |
| `sqlcipher` | SQLCipher CLI (`sqlcipher`) | 解密微信（EnMicroMsg / MicroMsg）、小众 IM 等加密 SQLite 数据库 | `sqlcipher -version` | 标记高熵 SQLite 文件并入队线索黑板，待密钥与工具就绪后派生明文库 |
| `dislocker` / `veracrypt` | Dislocker / VeraCrypt CLI | 使用恢复密钥、FVEK 或线索黑板密码挂载 BitLocker / VeraCrypt 加密卷 | `dislocker -h` | 自动关联内存提取的密钥与密码池，在黑板生成一键解锁待办项 |
| `hashcat` / `john` | Hashcat / John the Ripper | 离线爆破 `/etc/shadow`、NTLM、Office/PDF/RAR/ZIP 密码哈希 | `hashcat --version` | Tier 0 内置基于“案件线索黑板密码池 + 常见弱口令变形”的轻量字典撞库器 |
| `duckdb` | DuckDB CLI / Engine | 百万级涉赌、传销层级、资金流水 CSV/SQLite 跨表高速只读 SQL 核算 | `duckdb --version` | Tier 0 使用 Python 内置 `sqlite3`（只读 URI 模式）执行精确 SQL 聚合 |

### 5. 网络流量与协议还原类 (`category: network_pcap`)

| 工具标识 (`tool_id`) | 对应软件 / 二进制 | 核心竞赛用途 | 探测命令示例 | 未安装时的降级 / 替代方案 |
| :--- | :--- | :--- | :--- | :--- |
| `capinfos` | Wireshark CLI (`capinfos`) | 秒提抓包总时长（秒）、包数量、起止时间戳及抓包主机 OS Build 信息 | `capinfos -v` | Tier 0 纯代码解析 `.pcap` / `.pcapng` Section Header 与首尾包时间戳 |
| `tshark` | Wireshark CLI (`tshark`) | 只读参数白名单过滤、HTTP 爆破与状态码统计、TCP/HTTP 流重组、文件对象导出 | `tshark -v` | Tier 0 纯代码解析 IPv4/TCP/UDP/HTTP 明文流与常见 Webshell/反弹特征扫描 |
| `zeek` | Zeek Network Monitor | 大体积流量包连接日志（`conn.log` / `dns.log` / `http.log`）结构化降级分析 | `zeek --version` | 由 `tshark` 或内置轻量流重组器兜底 |

### 6. 虚拟机与容器仿真类 (`category: simulation`)

| 工具标识 (`tool_id`) | 对应软件 / 二进制 | 核心竞赛用途 | 探测命令示例 | 未安装时的降级 / 替代方案 |
| :--- | :--- | :--- | :--- | :--- |
| `qemu-system-x86_64` | QEMU System Emulator | 基于 `qcow2` COW 差分盘无损拉起涉案服务器或 PC 镜像，提供本地 SPICE/VNC 与串口 | `qemu-system-x86_64 --version` | 走 `Pipe-Disk` 离线静态解析宝塔、Docker 与数据库原始表文件 |
| `tmux` | Terminal Multiplexer | 建立 Agent 与选手共享的仿真主机终端会话（配合人工键鼠互斥锁） | `tmux -V` | 使用 `forendock-daemon` 内置异步 PTY 多路广播桥接器 |
| `container-engine` | OrbStack / Docker / Lima (macOS 辅助) | 在 macOS 开发机上按需提供 Linux EXT4/LVM 只读挂载环境（本地目录 Bind-Mount 零拷贝） | `docker --version` | 宿主机原生支持时直调，未安装时走纯用户态解析器 |

## 三、外部 CLI Agent 宿主兼容清单（Tier 2 推理大脑）

`ForenDock` 不绑定特定大模型客户端，右栏 Agent 宿主面板统一通过 **`PTY 终端托管 + fdock CLI / MCP 旁路钩子`** 兼容以下工具：

| Agent 标识 | 可执行命令 | 接入方式 | 备注 |
| :--- | :--- | :--- | :--- |
| `codex` | `codex` | 右栏 PTY 交互 / `codex exec` + `fdock` CLI & `SKILL.md` | 擅长长链条命令编排与脚本算账 |
| `claude-code` | `claude` | 右栏 PTY 交互 / MCP 注册 `fdock mcp` + `SKILL.md` | 支持多 Subagent 并行跑不同赛题 |
| `opencode` | `opencode` | 右栏 PTY 交互 / 本地 OpenAI 兼容模型（Ollama / vLLM）+ MCP | 适合离线比赛环境接入本地 Qwen4-35B 等开源模型 |
| `pi` | `pi` | 右栏 PTY 交互或 `--mode rpc` JSONL 模式 + `SKILL.md` | 极简轻量，易于深度定制面板状态同步 |
