# 取证工具链与大赛参考工具适配总清单 (TOOLCHAIN.md)

> **总体原则**：严格对齐电子数据取证大赛参考工具清单（**已按要求忽略无人机赛道及相关硬件/地图项**），同时严格遵守当前开发阶段 **“不在宿主机操作系统安装任何外部软件或驱动”** 的红线。
> 代码层面必须完整实现 **三层工具适配核心（`ToolHub`）**：
> 1. **Tier 0 · 内置原生解析与微工具引擎（纯代码完整实现，开箱即用）**；
> 2. **Tier 1A · 外部命令行引擎受控适配器（CLI Adapter：路径探测、受控参数模板、输出落盘与 Mock 测试桩）**；
> 3. **Tier 1B · 外部桌面 GUI 工具联动启动器与回流箱（GUI Launcher & `imports/` Dropzone：在设置中心绑定路径，一键以只读/派生副本唤起外部桌面软件，并自动监听回流产物入库）**。

## 一、大赛参考工具映射与八大分类适配矩阵（剔除无人机项）

### 1. 计算机取证、数据恢复与二进制查看类 (`category: computer_binary`)
*对应大赛清单：2-计算机取证工具、7-Office办公软件、11-二进制查看工具(WinHex/binwalk)、15-哈希校验工具、16-数据恢复工具(R-Studio)、18-常用编码工具*

| 工具标识 (`tool_id`) | 适配形态 | 对应软件 / 内置引擎 | 核心能力与适配方式 |
| :--- | :--- | :--- | :--- |
| `builtin-hex-magic` | **Tier 0 内置** | 证枢扇区查看器 & 魔数修复引擎 | 64KB 窗口零拷贝 Hex 检视、文件真实格式 vs 扩展名伪装校验、损坏文件头派生修复 |
| `builtin-binwalk-lite` | **Tier 0 内置** | 内置嵌套签名与隐写扫描器 | 扫描文件内部嵌套归档/图片偏移并提取派生件、PNG/BMP 尾部附加数据与 LSB 异常预筛 |
| `builtin-codec-hash` | **Tier 0 内置** | 内置哈希与编码瑞士军刀 | MD5/SHA1/SHA256/SHA512、**CRC32/CRC64**、Base16/32/58/64/85、Hex/URL/时间戳互转 |
| `builtin-office-meta` | **Tier 0 内置** | OOXML / PDF / OLE 元数据解析器 | 提取 Word/Excel/PPT/PDF 作者、修订时间、隐藏批注与内嵌媒体文件；国产 OS (UOS/Kylin) 痕迹解析 |
| `builtin-ai-model-inspector` | **Tier 0 内置** | 本地 AI 模型检材解析器 | 解析 `GGUF` / `Safetensors` 模型头元数据、Ollama `Modelfile`/Manifest 及本地 AI 客户端对话库 |
| `tsk` / `ewfmount` | Tier 1A CLI | Sleuth Kit / `libewf` | `.E01` 挂载、MBR/GPT 分区解析、删除目录项枚举 |
| `binwalk` | Tier 1A CLI | Binwalk CLI | 固件与复杂复合文件深度解包 |
| `winhex` / `rstudio` | Tier 1B GUI | WinHex / R-Studio / X-Ways | 设置页绑定路径；一键打开派生副本，支持从案件 `imports/` 目录自动导入 R-Studio 恢复出的文件集 |

### 2. 手机取证与跨端应用分析类 (`category: mobile_forensics`)
*对应大赛清单：1-手机取证工具、5-安卓模拟器(夜神/雷电)*

| 工具标识 (`tool_id`) | 适配形态 | 对应软件 / 内置引擎 | 核心能力与适配方式 |
| :--- | :--- | :--- | :--- |
| `builtin-android-parser` | **Tier 0 内置** | Android 镜像与 `ABX` 原生解析器 | `build.prop`、`packages.xml`、`dropbox` 开机时间、**Android 12+ `ABX` 二进制 XML 无遮盖全量转明文** |
| `builtin-ios-backup` | **Tier 0 内置** | iOS 备份还原引擎 | 解析 `Info.plist`/`Manifest.plist` 与 **`Manifest.db` 哈希文件名到真实应用域路径的映射还原** |
| `builtin-harmony-parser` | **Tier 0 内置** | **鸿蒙 HarmonyOS 检材解析器** | 解析 `.hap`/`.app` 包内 `module.json5`/`pack.info`、鸿蒙应用沙箱 `el1`/`el2` 首选项与 ArkData RDB 库 |
| `adb` | Tier 1A CLI | Android Platform Tools | 模拟器联动与备份包提取（只读导出模式） |
| `android-emulator` | Tier 1B GUI | 夜神模拟器 / 雷电模拟器 | 一键导出涉案派生 APK 投递清单，监听模拟器导出的应用数据目录回流解析 |

### 3. 服务器取证、大模型服务重构与多源数据库类 (`category: server_database`)
*对应大赛清单：6-数据库管理软件(Navicat/MySQL/SQLServer/SQLite Expert/Fqlite)、8-终端软件(Xshell/putty/FinalShell)、24-服务器取证工具、27-数据库工具*

| 工具标识 (`tool_id`) | 适配形态 | 对应软件 / 内置引擎 | 核心能力与适配方式 |
| :--- | :--- | :--- | :--- |
| `builtin-sqlite-workbench` | **Tier 0 内置** | 只读 SQLite 跨库关联查询与删除恢复 | 支持跨表/ATTACH 跨库 SQL 关联查询、资金流水精确聚合、**Freelist 自由页与 WAL 未分配区删除记录恢复 (Fqlite 风格)** |
| `builtin-ops-credentials` | **Tier 0 内置** | 运维客户端与宝塔/容器配置解析器 | 解析 Xshell `.xsh`、FinalShell、Navicat `.ncx`、DBeaver、宝塔 `default.db`、Docker `config.v2.json`、Nginx 站点重构 |
| `builtin-llm-vectordb` | **Tier 0 内置** | **LLM 服务重构与向量数据库解析器** | 还原 Ollama/vLLM/Dify/FastGPT/OpenWebUI 服务拓扑与 Prompt；直接提取 **ChromaDB (`chroma.sqlite3`) / FAISS / Qdrant / Milvus** 本地持久化文档原文与元数据 |
| `builtin-rdbms-domestic` | **Tier 0 内置** | 关系型与**国产数据库**检材识别器 | 解析 MySQL/PostgreSQL/SQLServer 转储及 **达梦 (DM `dm.ini`/bak)、人大金仓 (KingbaseES)、OceanBase** 配置、端口、账号与 SQL 脚本 |
| `duckdb` | Tier 1A CLI | DuckDB CLI | 超大规模 CSV/Parquet/SQLite 涉案账单秒级分析 |
| `db-gui` / `fqlite` | Tier 1B GUI | Navicat / SQLite Expert / Fqlite | 一键以只读副本方式唤起外部数据库 GUI 查看器 |

### 4. 程序功能分析与逆向工程类 (`category: reverse_program`)
*对应大赛清单：9-逆向工具(JADX/IDA/x64dbg/Apktool/frida-dexdump)、17-PE资源工具(CFF Explorer)、19-编程工具、23-Python脚本、25-常用逆向脚本*

| 工具标识 (`tool_id`) | 适配形态 | 对应软件 / 内置引擎 | 核心能力与适配方式 |
| :--- | :--- | :--- | :--- |
| `builtin-pe-elf-cff` | **Tier 0 内置** | **PE / ELF / DEX 静态功能画像引擎** | CFF Explorer 级解析：PE 头、编译时间、节表与 **Shannon 熵加壳检测**、导入表 IAT 敏感 API 行为分类、资源版本；ELF 符号与依赖；APK `classes.dex`/`.so` URL/IP/密钥常量提取 |
| `builtin-crypto-recipes` | **Tier 0 内置** | 代码解密与已知密钥还原沙箱 | 内置 XOR、RC4、ROT、自定义码表 Base64 及基于检材已知 Key/IV 的 AES/DES 参数化数据解密校验 |
| `jadx` / `apktool` | Tier 1A CLI | JADX CLI / Apktool | 后台静默反编译 APK 到 `derived/jadx_src/` 并建立全文代码/密钥搜索索引 |
| `ida-x64dbg-cff` | Tier 1B GUI | IDA Pro / x64dbg / CFF Explorer | 一键在外部逆向工具中打开派生样本，并支持将 IDA 导出的伪代码/脱壳 DEX（如 `frida-dexdump` 产物）回流至案件库供 Agent 分析功能逻辑 |

### 5. 密码检验、归档解锁与加密容器类 (`category: crypto_container`)
*对应大赛清单：10-解密工具(Passware Kit/ARCHPR)、14-加密容器工具(VeraCrypt/TrueCrypt)、28-常用密码工具*

| 工具标识 (`tool_id`) | 适配形态 | 对应软件 / 内置引擎 | 核心能力与适配方式 |
| :--- | :--- | :--- | :--- |
| `builtin-knownkey-unlock` | **Tier 0 内置** | 案件线索黑板已知口令自动验证器 | 当黑板新增从检材中提取的口令/密钥时，自动对案件内的加密 ZIP 归档等执行合法检验解压并将明文登记入 `derived/` |
| `builtin-volume-detector` | **Tier 0 内置** | 加密卷与加密库特征识别器 | 识别 BitLocker (`-FVE-FS-`)、VeraCrypt/LUKS 候选卷、SQLCipher 高熵数据库与 Office 加密文档结构 |
| `7zz` / `sqlcipher` / `dislocker` | Tier 1A CLI | 7-Zip / SQLCipher / Dislocker | 使用检材中提取的已知密钥解锁 7z/RAR、解密微信/IM 数据库或挂载 BitLocker 派生镜像 |
| `veracrypt-passware` | Tier 1B GUI | VeraCrypt / Passware Kit / ARCHPR | 生成待解锁检材与候选密码字典导出单，监听挂载后导出的明文目录自动回流入库 |

### 6. 网络流量与协议分析类 (`category: network_pcap`)
*对应大赛清单：13-流量分析工具(Wireshark)*

| 工具标识 (`tool_id`) | 适配形态 | 对应软件 / 内置引擎 | 核心能力与适配方式 |
| :--- | :--- | :--- | :--- |
| `builtin-pcap-engine` | **Tier 0 内置** | 纯代码 PCAP / PCAPNG 深度解析器 | 提取抓包时长秒数、OS 信息、协议分布、DNS/HTTP/TLS SNI、**HTTP 传输文件自动重组提取**、端口扫描/目录爆破命中点/反弹 Shell 流与常见加密 Webshell 特征识别 |
| `capinfos` / `tshark` | Tier 1A CLI | Wireshark CLI (`capinfos` / `tshark`) | 复杂协议深度解码与受控过滤器查询 |
| `wireshark-gui` | Tier 1B GUI | Wireshark Desktop | 一键唤起 Wireshark 并定位到指定数据包文件副本 |

### 7. 车联网取证与多媒体/AI 鉴伪类 (`category: iov_aigc`)
*对应大赛清单：20-音频查看分析工具、22-车联网取证软件、29-元数据查看与AI鉴伪专用工具（注：21/30/31 无人机相关已按要求忽略）*

| 工具标识 (`tool_id`) | 适配形态 | 对应软件 / 内置引擎 | 核心能力与适配方式 |
| :--- | :--- | :--- | :--- |
| `builtin-iov-can-edr` | **Tier 0 内置** | **车联网 T-BOX / CAN+DBC / EDR 解析核心** | VIN 校验、T-BOX 远程代理配置解析、**`.dbc` 信号矩阵解析与 `.asc`/`candump`/`.csv` 总线报文物理量解码**、EDR 碰撞前后状态还原、**CAN 异常报文注入（频率突变/未知ID/跳变）检测** |
| `builtin-ai-authenticity` | **Tier 0 内置** | **AI 鉴伪与 C2PA / XMP 溯源引擎** | 扩展名伪装校验、EXIF/XMP/IPTC 全提取、**C2PA (`c2pa` JUMBF) 创作链还原**、SD/ComfyUI/Midjourney/AIGC 显隐式生成参数识别、局部重压缩统计网格异常预筛、多源时间戳矛盾溯源 |
| `builtin-audio-inspector` | **Tier 0 内置** | WAV/MP3 音频结构与频谱特征提取器 | 解析 RIFF/WAV 块结构、隐写附加块、时长采样率与能量包络摘要 |
| `exiftool` | Tier 1A CLI | ExifTool CLI | 冷门媒体容器全量元数据补充提取 |
| `external-iov-audio-gui` | Tier 1B GUI | 外部车联网分析软件 / Audacity / Sonic Visualiser | 派生副本唤起与外部报告回流接入 |

### 8. 系统与服务器仿真类 (`category: simulation`)
*对应大赛清单：3-系统仿真工具、4-虚拟机(VMware Workstation 16+)、26-服务器仿真工具*

| 工具标识 (`tool_id`) | 适配形态 | 对应软件 / 内置引擎 | 核心能力与适配方式 |
| :--- | :--- | :--- | :--- |
| `builtin-sim-planner` | **Tier 0 内置** | 无损差分仿真编排器 | 自动识别镜像内 OS/网卡静态网段/启动方式，生成 QEMU `qcow2` COW 差分盘方案与 **VMware `.vmx` 链接克隆/快照保护工程文件**（重置仿真登录前强制备份原始 `/etc/shadow` 到 `derived/`） |
| `qemu-system-x86_64` | Tier 1A CLI | QEMU / KVM | 无损差分盘启动与共享终端接管 |
| `vmware-workstation` | Tier 1B GUI | VMware Workstation / Fusion | 一键生成保护原盘的派生 `.vmx` 配置并唤起本机 VMware 打开 |

## 二、CLI Agent 推理宿主适配清单 (`category: agent_host`)

客户端右栏与 `fdock` CLI / `fdock mcp` 原生适配 **`codex`（Codex CLI）**、**`claude-code`（Claude Code）**、**`opencode`（OpenCode）** 与 **`pi`（Pi Agent）**，支持在 **设置中心（Settings）** 一键切换默认宿主、配置本地模型端点（如 Ollama / vLLM）并自动生成工作区级 MCP 与 `SKILL.md` 挂载配置。
