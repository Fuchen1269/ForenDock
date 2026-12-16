# 03　工具链、macOS 环境与结果回流

> **版本范围**　外部工具及版本在提交版隔离环境中核查。工作区版没有修改 ToolHub 与工具注册表，未重复启动外部模板。启动和构建脚本的变化见文末。

**判读**　2026-12-15 · `main@7e91e11` · 空白临时案件默认设置。核查 24 个内置导航入口，外部 43 个注册项。26 个取证 CLI 中 8 个有元数据运行模板、18 个仅清单。13 个 GUI 中 11 个有通用查看器交接流程、2 个转专门流程。另有 4 个 Agent 宿主桥。**按注册项计，默认路径命中 26/43**，分别为 8/8、12/18、4/13、2/4。不同名称可能指向同一软件，一个 ID 也可能容纳多款软件。S6 在本机通过 7 个真实模板的正例，收到 1 个残缺 EWF 的预期拒收。未启动第三方 GUI、设备、容器、虚拟机或模型任务。

下文 `D/` 为 `services/daemon/forendock/`，`M/`、`N/`、`A/` 为其 mobile、native、analyzers 子目录，`F/` 为 `apps/desktop/src/`，`R/` 为 `apps/desktop/src-tauri/src/`，`S/` 为 scripts，`T/` 为 tests。表内省略 .py、.ts、.rs 后缀。详见 [08](08_SOURCE_INDEX.md)。

**本篇导航**　[运行环境](#env) · [65项工具及产品](#tools) · [实调与回流](#s06)

<a id="env"></a>

## 1　测量范围和运行依赖

| 环节 | 本机已有组件与检查 | 运行依赖及不确定性 |
|---|---|---|
| 系统 | macOS 27.2.1，26B131，Apple M5 Pro，18 逻辑核，64 GiB | Apple Silicon 已运行。无 Intel Mac、Rosetta 兼容性或其他操作系统实测。 |
| Python | 3.12.13，Python sqlite3 链接 SQLite 3.50.4，可建 FTS5。默认 python3 为 3.10 系列 | 服务基于标准库，3.12+。`S/verify.sh:8–13` 优先 3.12。`S/package_desktop.py` 将运行所需脚本和样本随包分发，仍依赖本机解释器。 |
| SQLite 两个引擎 | 本机 sqlite3 和系统 libsqlite3 返回 3.54.0，otool 显示 Rust 预览链接系统库 | `R/sqlite.rs:18–19` 经 C FFI。Python 先授权，Rust 重新只读打开。不能假定解析版本、扩展和运行限制完全相同。 |
| Web 前端 | Node 26.4.0，npm 11.17.0，TypeScript 5.9.3，Playwright Core 1.60.0，Chrome Headless Shell 159.0.8154.59 | `apps/desktop/build.mjs:10–28` 在本地或现有缓存寻找编译器，PATH 无全局 tsc。本机离线通过，空缓存环境未测。 |
| Rust | cargo、rustc 均为 1.97.1，clippy 已有。bridge 直接依赖 httparse 1.10.1、serde_json 1.0.154、Unix libc 0.2.189 | `apps/desktop/src-tauri/Cargo.toml` 与 Cargo.lock。CRC64 独立 rustc 编译。Tauri 2 的 host/Cargo.toml 另列 tauri、tauri-build，主门禁只做项目检查。额外离线检查未能解析 tauri 依赖，未进入宿主编译。 |
| 原生窗口 | Apple clang 21.0.0，Cocoa 与 WebKit，系统 WebKit 包短版本 22625 | `S/build_native.py:68–72`、`apps/desktop/macos/window.m`。本机可编译、启动与打包自检，未验证他机迁移和发行签名。 |

**探测方法。** S6 通过新建临时 Service 的 ToolHub.describe 逐项取候选。读取 PATH 精确命令名、`/Applications` 约定包的 Info.plist、可执行文件架构、已存在软件包版本标记。另查用户点名的库和框架、计划内工具的明确名称。对适合离线检查的程序只用版本参数，隔离个人配置和临时输出。未枚举真实用户个人目录、现有案件或其已绑定路径，未访问网络或安装内容。**未见**指这一查找范围未命中，其他安装位置、别名、未暴露插件包和许可证状态均为 U。表列版本是本机观测值，不对照网上最新版。

- **苹果芯片**栏的“通”为该机真实跑过表中动作，“版”为仅运行版本或版本与负例，“有片”为二进制有对应切片，“脚本”为只确认入口类型。Intel 栏的“无片”只说明本机这份文件未见 x86_64 切片，“有片”也未在 Intel Mac 跑过。脚本需另核运行时与依赖。同一行多款产品的架构观察仅指实际命中的那款，其他产品均 U。
- **实际调用**的 Mock 指仓内通用交接代码用替身验证，未逐款实机执行。“无”指未实际执行该工具的分析工作。CLI 版本查询不能证明插件、GUI、许可证或处理链可用。仅清单的 L1 指其取证动作，独立版本探测本身有实现。
- **回流**栏的 J 是自动派生 JSON 清单，不自动发布语义实体。箱是用户另行将输出保存到本案 imports 后可自动纳管。桥是宿主可通过案件协议交互。内是本地库直接返回。通用是只对兼容的导出字段有效。无为未见对应的自动回流。缺失降级仅指仍可另行使用的窄功能，不保证同等处理。
- 商业表只列仓库 `ForenDock-Mobile-Gap-Plan.md:29–46,405–424` 对照对象和专属集成状态，不对厂商软件本身下结论。AUX 中 ALEAPP、iLEAPP 与 FQLite 的候选身份来自该文件 210、456–458 行。没有把规划清单计入注册或已安装数。

<a id="tools"></a>

## 2　逐项盘点

### 外部 CLI（EXT）

| ID · 用途 | 本机可见及版本 | 苹果芯片 | Intel | 接入 | 模板输入 → 输出 | 实际调用 | 回流 | 降级 | 边界及证据 |
|---|---|---|---|---|---|---|---|---|---|
|EXT01 The Sleuth Kit · tsk 分区|mmls 4.15.0，fls/icat/fsstat 同包可见|通|无片|L3 CLI|RAW、EWF 副本 → mmls 分区与字节长度|RAW 8 行，分区起点相符|J|MBR/GPT/FAT|仅 mmls 有模板，未测 EWF。`D/tools:16–22,48`|
|EXT02 TSK · tsk-fls 文件目录|fls 4.15.0|通|无片|L3 CLI|RAW 已验分区 → fls 逐分区活动目录清单|FAT 5 行，命中预期中文名|J|FAT 目录|前16卷，每卷64 KiB，未接通文件提取。`D/tool_hub:267–291、D/tools:49`|
|EXT03 libewf · ewfmount 注册项|ewfinfo 20140817，同包 ewfmount 可见|版|无片|L2 CLI|单个 EWF 副本 → ewfinfo 媒体元数据|残缺头 available=false|J|EWF 头与段号|非挂载，未联动其余分段，正例 U。`D/tools:16–18,45`|
|EXT04 QEMU · qemu-img|11.1.3|通|无片|L3 CLI|RAW/QCOW2/VHD/VHDX/VMDK → info 的 JSON 文本行|26 行，格式和容量正确|J|签名与部分容量|仅实测 RAW，无逻辑块映射。`D/tools:19,46`|
|EXT05 7-Zip · 7zz/7z|7zz 26.03，7z 未命中|通|无片|L3 CLI|ZIP/APK/TAR/RAR/7z/gzip → 技术目录列表|APK 69 行，找到清单|J|内置 ZIP/TAR 部分读取|外部模板只列目录。`D/tools:21,50`|
|EXT06 capinfos|4.6.9|通|无片|L3 CLI|PCAP/PCAPNG → 包数与持续时间|PCAP 3 行，3 包 2.75 秒|J|原生抓包统计|仅两个统计指标。`D/tools:20,65`|
|EXT07 TShark|4.6.9|通|无片|L3 CLI|PCAP/PCAPNG → 离线协议层级统计|PCAP 11 行，含 IP/TCP/HTTP|J|原生协议摘要|没有任意过滤语法或全包导出。`D/tools:20,66–67`|
|EXT08 ExifTool|13.55|通|U|L3 CLI|JPEG/PNG/TIFF/GIF/BMP/PDF → 限定型号、原始日期、GPS 的 JSON 文本行|JPEG 6 行，型号及两坐标字段存在|J|JPEG/TIFF 部分 EXIF|原件有值才出现，未取全标签。`D/tools:22,56–57`|
|EXT09 qemu-nbd 块设备适配|11.1.3|版|无片|L1 CLI|仅版本 → 状态|版本|无|本地文件|无映射动作。`D/tools:47`|
|EXT10 MemProcFS 内存分析|未见|U|U|L1 CLI|仅探测 → 状态|无|无|另行导入已导出文件|未见内存挂载或专用回流。`D/tools:51`|
|EXT11 Volatility 3 内存分析|vol 包元数据 2.28.2|脚本|U|L1 CLI|仅探测 → 状态|无|无|文件头|无取证插件执行器。`D/tools:52`|
|EXT12 YARA 规则扫描|未见|U|U|L1 CLI|仅探测 → 状态|无|无|魔数|无规则运行入口。`D/tools:53`|
|EXT13 binwalk 嵌套分析|包元数据 2.1.0|脚本|U|L1 CLI|仅探测 → 状态|无|无|内置签名扫描|外部程序未接入分析。`D/tool_hub:20–30`|
|EXT14 ADB 设备桥|1.0.41|版|有片|L1 CLI|仅版本 → 状态|版本|无|离线包|未接设备采集。`D/tools:58`|
|EXT15 JADX 命令行|1.5.5|版|U|L1 CLI|仅版本 → 状态|版本|无|APK/DEX 摘要|无自动反编译。`D/tools:54`|
|EXT16 Apktool|未见|U|U|L1 CLI|仅探测 → 状态|无|无|清单与 ABX|无解包命令模板。`D/tools:55`|
|EXT17 SQLCipher|包元数据 4.19.0|有片|无片|L1 CLI|仅探测 → 状态|无|无|普通 SQLite 或复核|无数据库解析接线。`D/tools:59`|
|EXT18 Dislocker|未见|U|U|L1 CLI|仅探测 → 状态|无|无|卷标记复核|无介质处理模板。`D/tools:60`|
|EXT19 VeraCrypt 命令行|同一应用包 1.26.31|有片|有片|L1 CLI|仅探测 → 状态|无|无|卷标记复核|无容器打开模板。`D/tools:61`|
|EXT20 Hashcat 状态登记|包元数据 7.1.2|脚本|U|L1 CLI|仅清单 → 状态|无|无|人工复核|无取证运行模板。`D/tools:62`|
|EXT21 John 状态登记|包元数据 1.9.0_1|有片|无片|L1 CLI|仅清单 → 状态|无|无|人工复核|无取证运行模板。`D/tools:63`|
|EXT22 DuckDB|未见|U|U|L1 CLI|仅探测 → 状态|无|无|SQLite 精算|无 DuckDB 数据接线。`D/tools:64`|
|EXT23 Zeek|未见|U|U|L1 CLI|仅探测 → 状态|无|无|原生 PCAP|无自动生成或读取其专属日志。`D/tools:68`|
|EXT24 qemu-system-x86_64|11.1.3|版|无片|L1 CLI|版本与计划引用 → 状态和计划路径|版本|无|静态索引与预演|不执行虚拟机。`D/tools:69、D/simulation:51–66`|
|EXT25 tmux|3.8|版|无片|L1 CLI|仅版本 → 状态|版本|无|任务记录|未接管终端会话。`D/tools:70`|
|EXT26 容器引擎 Docker / Lima / OrbStack|Docker 29.8.2，OrbStack 2.2.5，limactl 未见|版|无片|L1 CLI|仅版本 → 首个匹配状态|Docker 版本，orb 仅路径|无|配置与归档|未运行容器，未测守护端。`D/tools:71`|

### Agent 宿主（HST）

| ID · 用途 | 本机可见及版本 | 苹果芯片 | Intel | 接入 | 模板输入 → 输出 | 实际调用 | 回流 | 降级 | 边界及证据 |
|---|---|---|---|---|---|---|---|---|---|
|HST01 Codex 案件桥|0.177.4|版|无片|L2 CLI+Manual|案件配置 → 包装器与 MCP 配置|版本，配置经自有进程验证|桥|fdock|未用真实模型执行。`D/tools:72、D/agents:64–134`|
|HST02 Claude Code 案件桥|2.1.277|版|无片|L2 CLI+Manual|案件配置 → 包装器与 MCP 配置|版本，配置经自有进程验证|桥|fdock|未用真实模型执行。`D/tools:73、D/agents:64–134`|
|HST03 OpenCode 案件桥|未见|U|U|L2 CLI+Manual|案件配置 → 包装器与 MCP 配置|仅配置试验|桥|fdock|未见宿主。`D/tools:74、D/agents:64–134`|
|HST04 Pi 案件桥|未见|U|U|L2 CLI+Manual|案件配置 → 包装器与 MCP 配置|仅配置试验|桥|fdock|未见宿主。`D/tools:75、D/agents:64–134`|

### 外部桌面（GUI）

| ID · 用途 | 本机可见及版本 | 苹果芯片 | Intel | 接入 | 模板输入 → 输出 | 实际调用 | 回流 | 降级 | 边界及证据 |
|---|---|---|---|---|---|---|---|---|---|
|GUI01 WinHex / X-Ways Forensics|均未见|U|U|L2 GUI+Manual|登记文件 → 副本与交接单|Mock|箱|Hex|共用 winhex，含 WinHex64。`D/tool_hub:32,318–372`|
|GUI02 R-Studio 数据恢复|未见|U|U|L2 GUI+Manual|登记文件 → 副本与交接单|Mock|箱|原始字节与 FAT|名称含 RStudio64/RStudio，未验证产品身份和恢复结果。`D/tool_hub:33,318–372`|
|GUI03 LibreOffice / Microsoft Word / Excel|仅 soffice 脚本，版本 U，其余未见|脚本|U|L2 GUI+Manual|登记文档等 → 副本与交接单|Mock|箱|Office 元数据|soffice 名称不足以证明办公套件可启动。`D/tool_hub:34,318–372`|
|GUI04 夜神 Nox / 雷电 LDPlayer|均未见|U|U|L2 GUI+Manual|APK → 副本与交接单|Mock|箱|APK 静态|含 NoxAppPlayer、dnplayer，未实机运行。`D/tool_hub:35,58,318–372`|
|GUI05 Navicat / SQLite Expert / DB Browser for SQLite|均未见|U|U|L2 GUI+Manual|SQLite → 单文件副本与交接单|Mock|箱|SQLite 分页|无随行 WAL 和专项回传。`D/tool_hub:36,59,318–372`|
|GUI06 FQLite|未见|U|U|L2 GUI+Manual|SQLite → 单文件副本与交接单|准备通过，未打开|箱|内置页候选|未比对 WAL 或恢复候选。`D/tool_hub:37,59,318–372`|
|GUI07 DBeaver|26.1.1|有片|无片|L2 GUI+Manual|SQLite → 单文件副本与交接单|准备通过，未打开|箱|SQLite 分页|无驱动兼容性证据。`D/tool_hub:38,59,318–372`|
|GUI08 IDA Pro / x64dbg / CFF Explorer|按固定名均未见|U|U|L2 GUI+Manual|登记文件 → 副本与交接单|Mock|箱|程序静态画像|无分析工程回读。`D/tool_hub:39,84–96,318–372`|
|GUI09 JADX GUI|同包 1.5.5 路径可见，Hub 未命中|脚本|U|L2 GUI+Manual|APK/DEX → 副本与交接单|Mock|箱|APK/DEX 摘要|PATH 入口经解析与原路径不相等，自动探测未接受。`D/tool_hub:40,60,84–96`|
|GUI10 VeraCrypt / Passware Kit|VeraCrypt 1.26.31，Passware 未见|有片|有片|L1 GUI+Manual|复核请求 → 仅复核提示|无|无|人工复核|review 分支直接返回。`D/tool_hub:41,169,326–327`|
|GUI11 Wireshark GUI|4.6.6|有片|有片|L2 GUI+Manual|PCAP/PCAPNG → 副本与交接单|准备通过，未打开|箱|原生 PCAP|与 TShark 版本不同，未核交互结果。`D/tool_hub:42,58,318–372`|
|GUI12 Audacity / Sonic Visualiser / SavvyCAN|均未见|U|U|L2 GUI+Manual|登记文件 → 副本与交接单|Mock|箱|WAV 频谱、CAN|无音频或 CAN 结果协议。`D/tool_hub:43,318–372`|
|GUI13 VMware Fusion / Workstation|固定名与 vmware/vmware-vmx 未见|U|U|L1 GUI+Manual|磁盘与预演配置 → 跳转仿真预演|仅预演|无|VMX 方案|不实际启动或创建快照。`D/tool_hub:44,322–323、D/simulation:30–102`|

### 关联工具与库（AUX）

| ID · 用途 | 本机可见及版本 | 苹果芯片 | Intel | 接入 | 模板输入 → 输出 | 实际调用 | 回流 | 降级 | 边界及证据 |
|---|---|---|---|---|---|---|---|---|---|
|AUX01 libarchive / bsdtar 接入|系统库 3.7.4，bsdtar 3.5.3|版|有片|L0 —|常见归档 → 无该库接口|仅版本|无|原生 ZIP/TAR|仓内直接用标准库。`A/__init__:61–70、N/archives:303–341`|
|AUX02 SQLite 运行库|Python 3.50.4，系统 3.54.0|通|U|L3 Library|已登记 SQLite → 表格和聚合|引擎实测|内|无同等替代|Python 与系统版本不同。`N/database:88–144、R/sqlite:18–19`|
|AUX03 sqlite3 独立命令|3.54.0|版|有片|L0 —|命令行数据库 → 无产品模板|版本|无|SQLite 库|使用库与 FFI。`D/tools:44–76、R/sqlite:18–19`|
|AUX04 sqlite4n6|未见|U|U|L0 —|数据库恢复复核 → 无专用适配|无|无|内置 WAL 和页扫描|无专属回流。`D/tool_hub:19–45、M/pages:395`|
|AUX05 ALEAPP|未见|U|U|L0 —|Android 交叉核验 → 无专用适配|无|无|可读文件和通用报告|仅计划候选。`D/tool_hub:19–45、M/apps:17–60`|
|AUX06 iLEAPP|未见|U|U|L0 —|iOS 交叉核验 → 无专用适配|无|无|可读文件和通用报告|仅计划候选。`D/tool_hub:19–45、M/apps:17–60`|
|AUX07 FFmpeg / ffprobe|均为 9.1|版|无片|L0 —|音视频转码或探测 → 无模板|版本|无|WAV 局部支持|本机存在，应用未调用。`D/tools:44–76、A/ai_forensics:332–336`|
|AUX08 Tesseract|5.5.2|版|无片|L0 —|图像 OCR → 无自动结果|版本|无|人工协查|无语言包及识别试验。`D/tools:44–76、D/collaboration:67–88`|
|AUX09 macOS Vision|框架 10.1.7|U|U|L0 —|图像识别 → 无接线|无|无|人工协查|仅查框架清单。`S/build_native:68–72、D/collaboration:67–88`|
|AUX10 Ollama / vLLM 模型端点调用|两个命令均未命中|U|U|L1 Manual|端点、模型名 → 持久设置|无|无|外部 Agent 桥|未见调用推理服务。`D/settings:10–43、F/tools:260–295`|

### 商业产品专项（VND）

| ID · 用途 | 本机可见及版本 | 苹果芯片 | Intel | 接入 | 模板输入 → 输出 | 实际调用 | 回流 | 降级 | 边界及证据 |
|---|---|---|---|---|---|---|---|---|---|
|VND01 弘连火眼 MT410 / MT410D|U|U|U|L0 —|手机报告、会话与图像 → 无厂商专属适配|无|通用|兼容表格或人工复核|无产品构建及原包核验。`D/tool_hub:19–45、M/exports:98–256`|
|VND02 弘连云跃 YY920 / YY920M|U|U|U|L0 —|联合分析、时间及资金 → 无厂商专属适配|无|通用|兼容表格或人工复核|无产品构建及原包核验。`D/tool_hub:19–45、M/exports:98–256`|
|VND03 手机大师|U|U|U|L0 —|应用与恢复结果 → 无厂商专属适配|无|通用|兼容表格或人工复核|无产品构建及原包核验。`D/tool_hub:19–45、M/exports:98–256`|
|VND04 手机神探|U|U|U|L0 —|备份与小众应用 → 无厂商专属适配|无|通用|兼容表格或人工复核|无产品构建及原包核验。`D/tool_hub:19–45、M/exports:98–256`|
|VND05 取证大师|U|U|U|L0 —|产品报告 → 无厂商专属适配|无|通用|兼容表格或人工复核|无产品构建及原包核验。`D/tool_hub:19–45、M/exports:98–256`|
|VND06 超级取证大师|U|U|U|L0 —|混合材料与嵌套报告 → 无厂商专属适配|无|通用|兼容表格或人工复核|无产品构建及原包核验。`D/tool_hub:19–45、M/exports:98–256`|
|VND07 盘古石手机取证|U|U|U|L0 —|系统与应用痕迹 → 无厂商专属适配|无|通用|兼容表格或人工复核|无产品构建及原包核验。`D/tool_hub:19–45、M/exports:98–256`|
|VND08 AFA9500 / 极光|U|U|U|L0 —|恢复与媒体报告 → 无厂商专属适配|无|通用|兼容表格或人工复核|无产品构建及原包核验。`D/tool_hub:19–45、M/exports:98–256`|
|VND09 SPF Pro|U|U|U|L0 —|聊天与媒体导出 → 无厂商专属适配|无|通用|兼容表格或人工复核|无产品构建及原包核验。`D/tool_hub:19–45、M/exports:98–256`|
|VND10 Magnet AXIOM / Examine|U|U|U|L0 —|手机报告及字段映射 → 无厂商专属适配|无|通用|兼容表格或人工复核|无产品构建及原包核验。`D/tool_hub:19–45、M/exports:98–256`|
|VND11 Magnet Dynamic App Finder / Custom Artifact Generator|U|U|U|L0 —|候选库与模板 → 无厂商专属适配|无|通用|兼容表格或人工复核|无产品构建及原包核验。`D/tool_hub:19–45、M/exports:98–256`|
|VND12 Cellebrite|U|U|U|L0 —|移动报告与索引 → 无厂商专属适配|无|通用|兼容表格或人工复核|无产品构建及原包核验。`D/tool_hub:19–45、M/exports:98–256`|

<a id="s06"></a>

## 3　S6 的完整操作与边界

### 3.1　从界面到模板

1. `F/tools.ts:92–100,145–214,242–246,381–393` 分开调用 tools.list / native、set_path、probe / all。启动器仅展示 metadata 和 gui。`D/service.py:21–69` 实例化 ToolHub，run / launch 经 ProcessingCore.external。`D/tool_hub.py:19–60` 扩展旧 ToolRegistry，旧目录本身少了 binwalk、全部 GUI 和新的分类。
2. `D/tool_hub.py:67–173,175–212` 按案件、全局、自动查找。自定义路径限 640 字节，GUI 核对允许名称和实际可执行文件，Mac 包读取至多 1 MiB Info.plist。路径自动命中 detected。CLI 探测使用 3 秒固定参数，首个非空行最多 140 字符，返回 ready、unverified、timeout 等。ready 不等于版本字符串必然可靠。全量探测最多 6 线程。探测缓存按作用域、工具 ID 和路径复用，就地升级后需刷新。
3. `D/engine.py:386–484` 小于 64 MiB 可同步，有请求或达到阈值进入单案队列。`D/tool_hub.py:214–266,293–316` 为模板制作临时独立副本，保留 128 MiB 空闲量，1 MiB 块复制、fsync、比对 SHA-256，启动后复核副本指纹、摘要和原件。退出码成功才经 derive 写入 cli-metadata 报告及旁证。`D/tools.py:105–177` 固定参数、工作目录、无 shell，元数据调用限 15 秒，合并进程输出至临时文件，最多读 65,537 B、正文保留前 65,536 B。临时输出文件的磁盘增长不等于这个读回上限。
4. **实际覆盖。** 对 S6 的 7 项正例，逐项检查派生报告、父 URI、源摘要、产物摘要、旁证、原输入前后指纹及内容摘要。没有一项带 partial。mmls 与 fls 共用同一合成 FAT16 源，qemu-img 同源校对实际容量。7zz 核对内含清单，capinfos 核对计数与持续时间，TShark 核对协议层级，ExifTool 核对字段存在。源均在临时副本中，输入由 `S/gen_fixtures.py`、`S/fixture_disks.py` 创建。没有记录任何个人内容。7 份派生 JSON 此刻均无 analysis 文档，`ToolHub.run` 未调用处理核心重新解析自身输出。
5. EWF 使用 `T/test_tool_hub.py:226–248` 同型的残缺文件，真实 ewfinfo 拒收。该测试的成功分支是替身。没有有效独立 E01、Ex01 分段包，不能断言真实介质元数据可用。TSK 的 icat、fsstat 等同族二进制即使在 PATH 中也没有专属执行模板。`D/tools.py:16–22,118–123` 只有指定二进制名匹配才有对应模板。fls 由内置已核验分区计算偏移，最多 16 卷，可部分成功。不同证据段、依赖盘、旁路文件不会自动随单文件工作副本交接。

### 3.2　GUI、仿真与回流

- `D/tool_hub.py:318–372` 的预览只给计划。prepare 另建 gui-* 目录、单文件副本、provenance 与 handoff.json，并发出事件。**该副本没有通过 derive 注册成一般 VFS 子件。** S6 对 FQLite、DBeaver 和 Wireshark 分别执行 prepare，校对原件与副本 digest、单据和未启动标志。缺失 FQLite 同样准备成功。execute 还要求用户显式绑定路径，复核程序指纹、文件身份和交接状态。`D/tools.py:85–104` Mac open 限 15 秒，其他启动器等至多 0.45 秒后可转后台回收。启动回执无法证明交互结束后的副本状态、实际格式支持或取证结论。
- VMware 和任意 VMX 走仿真流程，VeraCrypt / Passware 共用 GUI 固定返回复核提示。`D/simulation.py:30–161` 写入计划 JSON、受保护的 VMX 文本与摘要，未执行创建、转换、启动操作。控制、锁、快照与回滚只更新案件状态，最多 12 个预演快照。没有实际磁盘差分和客体系统操作的验收。
- `D/engine.py:680–715` 的 imports.scan / 监听将放入文件夹的稳定输出当作**新导入来源**。GUI 接收单未与每个导入文件自动配对，也不会自动填写商业软件版本、导出选项或上游。`M/context.py:98–131` 默认 tool_name、tool_version 为空，export_scope 为 unknown。按名、路径、表列特征分派后，`M/exports.py:98–256` 可读兼容 CSV/TSV、XLSX、静态 HTML、JSON/JSONL、SQLite，保留行列等定位。特殊目录、二进制报告、旧 XLS、BCP 和厂商版本签名没有相同保障。见 [02](02_MOBILE_FORENSICS.md)。
- **内置 24 项**在 `D/builtins.py:18–74`。按组有计算机 8、手机 4、服务器数据库 4、程序 2、容器复核 1、流量 1、车联网与鉴伪 3、仿真 1。是固定导航集合。跳到 analysis 的项多数是赛道或实体类型过滤，工具台、SQL、时间、编码与预演才分别调用对应操作。每项的目标见 [08](08_SOURCE_INDEX.md)。

**验证未覆盖**　外部 GUI 未实际打开，厂商软件没有可核对的产品构建、授权导出样本及同源答案。没有用真实账号、模型或网络服务验证各 Agent 宿主。未实测 Intel Mac、Windows、其他软件版本以及未命中的可选工具。版本探测与模板实测各自独立，不由清单或计划推导支持。

## 4　工作区版的构建差异

未提交快照的 `scripts/verify.sh:8–21`、`scripts/start_dev.sh` 和 `scripts/package_desktop.sh` 增加已有运行目录查找与 Python 版本选择。`apps/desktop/build.mjs:10–61` 扩展可见编译器范围，缺编译器时会比对现有输入清单和预构建文件摘要。两份临时目录都只带跟踪文件，没有复制已有 dist，实际均找到 TypeScript 5.9.3，生成 21 个资源且打包自检通过。未另行模拟无编译器且已有缓存的环境，不由这次结果推定该分支一定能用。
