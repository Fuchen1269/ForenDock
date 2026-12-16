# 工具链与大赛参考工具映射

设置中心列出八类取证工具和一组 Agent 宿主。当前有 **24 个内置入口、29 个外部 CLI、13 个 GUI 适配项和 4 个宿主**。外部 CLI 取 `tool_hub.CLI` 去掉 `DOMAINS["agent_host"]` 的数量。下表保留仓库所附参考清单的原编号。一种软件可能服务多项考核，一行也可能适配多个同类产品。无人机相关编号 21、30、31 不在范围内。

以 [内置目录](../services/daemon/forendock/builtins.py)、[外部注册表](../services/daemon/forendock/tool_hub.py) 和 [CLI 模板](../services/daemon/forendock/tools.py) 为准。无需任何外部工具即可完成演示。列表中的软件名表示可识别的接口，安装状态以本机探测为准。

## 八类参考工具

| 分类 | 参考项 | Tier 0 本机能力与入口 |
| --- | --- | --- |
| 计算机与恢复 `computer_binary` | 2 计算机、7 Office、11 二进制、15 哈希、16 数据恢复、18 编码 | `builtin-hex-magic` 只读窗口和派生修复，`builtin-binwalk-lite` 嵌套偏移与切分，`builtin-codec-hash` 哈希与校验，`builtin-codecs` 编码，`builtin-clocks` 时间换算，`builtin-office-meta` 文档属性与媒体，`builtin-os` 系统痕迹，同赛道支持 FAT 镜像、Windows Hive 与 EVTX，`builtin-ai-model-inspector` 模型头与清单 |
| 手机 `mobile_forensics` | 1 手机、5 模拟器 | `builtin-android-parser` ABX 与应用包，`builtin-ios-backup` 路径映射，`builtin-harmony-parser` HAP 和 RDB，`builtin-sqlite-recovery` 残留候选。在[移动研判](../skills/mobile-tri-os/SKILL.md)核对多源消息、WAL 提交历史、附件与账本 |
| 服务器与数据库 `server_database` | 6 数据库管理、8 终端、24 服务器、27 数据库工具 | `builtin-sqlite-workbench` 同案只读关联与资金核算，`builtin-ops-topology` 运维配置与站点，`builtin-llm-vectordb` 模型服务与向量库文档，`builtin-rdbms-domestic` 达梦、人大金仓等配置与 SQL 转储结构 |
| 程序分析 `reverse_program` | 9 逆向、17 PE 资源、19 编程、23 Python、25 脚本 | `builtin-pe-elf-cff` PE/ELF/DEX/APK 静态结构、节熵和导入分类，`builtin-crypto-recipes` 短输入已知参数校验 |
| 加密容器 `crypto_container` | 10 解密、14 容器、28 密码工具 | `builtin-volume-detector` ZIP 加密标记、BitLocker、LUKS 与高熵候选，支持登记复核结论、选定 ZIP 交互解压和独立明文回流 |
| 网络流量 `network_pcap` | 13 流量分析 | `builtin-pcap-engine` 协议统计、DNS、TLS SNI、HTTP 对象重组与会话复核 |
| 车联网与媒体 `iov_aigc` | 20 音频、22 车联网、29 元数据与 AI 鉴伪 | `builtin-iov-can-edr` VIN、ASC/candump/BLF 矩阵解码与碰撞状态，`builtin-ai-authenticity` 来源声明、生成指纹和统计网格，`builtin-audio-inspector` WAV 结构与能量摘要，文件查看器提供 Canvas 语谱图 |
| 仿真 `simulation` | 3 系统仿真、4 虚拟机、26 服务器仿真 | `builtin-sim-planner` 生成 QEMU COW 和 VMware 受保护磁盘预演配置 |

内置微工具支持 MD5、SHA-1/256/512、CRC32、CRC64-ECMA、Base16/32/58/64/85、Hex、URL、Unicode、ROT13、Unix、FILETIME、WebKit、Cocoa 与 ISO 8601。XOR、RC4、AES 和 DES 用于独立短输入校验，不能使用线索池或批量导入检材。已登记的标准加密 ZIP 可通过桌面或交互终端对单个归档输入已知口令。不会使用线索池试密、收集系统认证文件或重置登录信息。

## Tier 1A · CLI

在设置中心绑定**已有**程序的绝对路径，或通过本机 PATH 发现。优先使用案件覆盖值，再用全局值，最后自动查找。清空绑定可恢复继承。单击探测或全部探测，CLI 用固定版本参数和 3 秒超时，记录可用性与版本首行。缺失、超时和版本无法确认会给出状态与内置建议。工具路径不能指向当前工作区或本案检材。

| 分类 | 可执行的元数据模板 | 仅登记路径、探测版本与提供降级建议 |
| --- | --- | --- |
| 计算机与恢复 | `tsk` 用 mmls 读分区，`tsk-fls` 对 RAW 工作副本按已校验的分区起点枚举已分配目录项（最多 16 个分区，每个分区 64 KiB 输出），`ewfmount` 用 ewfinfo 读单个 EWF 文件信息，`7zz` 列归档目录 | `volatility3`、`memprocfs`、`yara`、`binwalk` |
| 手机 | — | `adb` |
| 服务器与数据库 | — | `duckdb`、`container-engine` |
| 程序分析 | — | `jadx`、`apktool` |
| 加密容器 | — | `sqlcipher`、`dislocker`、`veracrypt`、`hashcat`、`john` |
| 网络流量 | `capinfos` 读包数与时长，`tshark` 读协议层级统计 | `zeek` |
| 车联网与媒体 | `exiftool` 读机型、拍摄时间和 GPS。`tesseract` 与 `ffprobe` 由媒体面板单独执行 | — |
| 仿真 | `qemu-img` 读取镜像格式与容量信息 | `qemu-nbd`、`qemu-system-x86_64`、`qemu-system-aarch64`（ARM64 引导预检）、`tmux` |

`tools run` 只接受已登记 URI。模板校验格式，创建并核验临时副本，按固定参数和 15 秒超时运行，再检查副本身份。普通模板保留前 64 KiB 输出，`tsk-fls` 按分区分别限 64 KiB，派生报告带工具、来源和截断标记。没有对应模板的同族程序只显示状态。这里不挂载文件系统、不执行样本或任意命令行。

媒体检视器的本机识别在工作副本上运行。Tesseract 读取未旋转单页图像，按 TSV 词框回跳。ffprobe 固定使用本地文件协议，输出容器标签、流和章节 JSON。两者均保留程序摘要、完整原始输出、定位明细和异常项。可用语言取决于本机已有组件。macOS 还可使用 Vision 和已安装语言的离线 SpeechTranscriber。机器识读和导入字幕都要人工核对后才能作为复核文字引用。

## Tier 1B · 桌面工具与回流

| 策略 | 注册项与对应程序 |
| --- | --- |
| 可打开工作副本 | `winhex` WinHex / X-Ways、`rstudio` R-Studio、`db-gui` Navicat / SQLite Expert / DB Browser、`fqlite` FQLite、`dbeaver` DBeaver、`jadx-gui` JADX、`wireshark-gui` Wireshark、`external-iov-audio-gui` Audacity / Sonic Visualiser / SavvyCAN |
| 可打开工作副本 | `android-emulator` 夜神 / 雷电、`ida-x64dbg-cff` IDA / x64dbg / CFF Explorer、`office-gui` Office / LibreOffice |
| 仅登记人工复核 | `veracrypt-passware` VeraCrypt / Passware Kit |
| 仅生成仿真方案 | `vmware-workstation` VMware Workstation / Fusion |

1. GUI 探测检查路径、名称和可用性，macOS 应用包从 Info.plist 读取版本。不会为探测版本启动窗口。
2. `tools launch` 默认只预览。`--prepare` 在案件 `derived/` 生成工作副本、来源摘要和 `handoff.json`。`--execute` 仅对明确绑定路径的工具提交启动请求。自动探测的路径仍需先绑定。工作副本经 SHA-256 校验，程序入口与副本身份在投递前复核，启动回执后重新核对原件与副本。VMX 走仿真中心，口令恢复工具只登记复核。
3. 至少 64 MiB 的工作副本自动转为后台任务，也可传 `--background`。在处理核心查看复制、校验、调用与回执。GUI 启动回执只说明已投递，结果需另行回流。
4. 外部结果保存至本案 `imports/` 子目录。等待文件稳定，或在项目中心手动扫描。完成分析后即可在 VFS 和赛道检索中定位新来源。工作副本的修改不会同步到原件。

[仿真方案](../services/daemon/forendock/simulation.py)写入 `overlays/<节点>/`。在只读引导预检中核对分区、EFI、内核架构、加密阻断及存储控制器。先准备独立父盘 `source-copy.vmdk`，QEMU 的 `session.qcow2` 与 VMware 的 `protected.vmdk` 分别依赖该父盘。多段、EWF、DMG 和 Android Sparse 只给出取得已核验逻辑副本的前置条件。QEMU 以只读方式引用父盘，VMX 只引用非持久子盘。查看参数和操作预演前核对来源、分段与配置摘要。仅生成断网配置、互斥锁和快照记录，不转换磁盘、不启动虚拟机、不生成真实快照。

## 四个 CLI Agent 宿主

宿主组标识为 `agent_host`。`./fdock agent setup codex` 在本案的 `agent_sessions/codex/` 内生成独立配置与引导。替换末尾参数即可选择其他宿主。命令返回工作目录、配置和可供用户启动的命令。宿主能否加载 MCP 还取决于本机版本和项目信任设置。

| 宿主 ID | 程序 | 相对配置路径 | 技能目录 |
| --- | --- | --- | --- |
| `codex` | Codex CLI | `.codex/config.toml` | `.agents/skills/` |
| `claude-code` | Claude Code | `.mcp.json` | `.claude/skills/` |
| `opencode` | OpenCode | `opencode.json` | `.opencode/skills/` |
| `pi` | Pi | `.pi/mcp.json` | `.pi/skills/` |

案件级会话不能切换项目、启动外部程序、代答人工协查或修改全局设置。模型端点仅保存配置。实际使用外部宿主时需遵守案件的数据边界。

## 在本地检查

保持守护进程运行，以下只查询本机清单或帮助。

```sh
./fdock tools native
./fdock tools list --category server_database
./fdock tools list --category agent_host
./fdock help tools
./fdock help agent
```

命令按 [控制协议](../packages/protocol/README.md) 分页。验收通过 Fake 进程和临时目录校验参数、缺失降级、超时、来源摘要、副本隔离、回流、配置与桥接。未安装的第三方程序没有实机兼容性结论。

### 移动专项离线验收

- [竞赛用例](../tests/test_mobile_acceptance.py)通过案件服务导入合成样本，核对来源、原值、反例及严格导出。消息号按原文精确匹配，`mobile messages --msg_id 001` 保留前导零。结合会话和来源核对同号记录。用 `mobile trace` 回查原始字段。
- `./fdock mobile benchmark --dataset ex14` 校验五路字段评分。[性能脚本](../scripts/verify_mobile_perf.py)另行测量导入、查询、WAL 增量、取消与进程内存。它仅依赖 Python 3.12+ 标准库和仓内服务，无需先启动桌面或单独启动守护进程。
- 在仓库根目录运行 `python3.12 scripts/verify_mobile_perf.py --scale quick`。可选 `quick`、`standard`、`full` 分别生成 2,000、20,000、100,000 条记录，加 `--json` 输出完整结果。实测条件和统计口径见[架构决策](DECISIONS.md)。
