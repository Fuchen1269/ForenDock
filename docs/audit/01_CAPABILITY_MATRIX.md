# 01　全量能力矩阵

> **使用口径**　十列主表和分组小计基于审计开始时的 `7e91e11`。对 13:53:49 的未提交工作区版，以相同 ID 覆盖两项评级，详见下方[工作区差异](#current)。两版均为 446 项，不相加。S 编号可直接跳到实测。

**2026-12-15 · main@7e91e11**　评级单位是一个限定输入、路径和输出的能力。先按 ID 找行，再结合源码入口、测试依据及限制判断。表内包括缺失项、同一引擎的不同可操作入口、相关工具和验证条件。级别分布不能折算为完成百分比。

| 同一组能力 | L0 | L1 | L2 | L3 | L4 | L5 | U | 合计 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 提交版 3.21 | 111 | 23 | 107 | 196 | 0 | 0 | 9 | **446** |
| 工作区版 3.22 | 111 | 23 | 105 | 198 | 0 | 0 | 9 | **446** |

<a id="current"></a>

## 工作区差异与评级调整

- **SQL32 可读列原样呈现，L2 → L3，Native。** 工作区版 `N/database.py:26–34,72–85,126–136` 的普通表和列投影在课堂样本上全部通过。由三张普通表、原列和原值到原生页，逐字段核验 3/3。限定为预算内正常文本列及可读标量。虚表、伴随日志、二进制占位和类型转换仍按 SQL05、SQL21–24、UI21 计。SQLite 与恢复组工作区版 L2 为 12、L3 为 17。
- **AG20 黑板任意文本保真，L2 → L3，Native。** 工作区版 `D/board.py:13–37` 对 5 个无认证含义的合成键值均可登记。保留首尾空格、接受 640 字节，拒绝 641 字节、空输入和控制字符。Agent 与协作组工作区版 L2 为 5、L3 为 14。只评普通备注存取。依据为 [S8 与 S13 的复测](05_DATA_MODEL.md#current)。
- **同级别下的变化。** AND04、SQL01、SQL23、UI21、UI24、FMT23、FMT25、DAT14–17、TRK02–03、TRK06–09、TRK14–15、TRK21 在工作区版按[字段复核](05_DATA_MODEL.md#current)和[变更定位](08_SOURCE_INDEX.md#current)解释。IN15 在原有人工入口之外出现黑板联动，仍按一种 ZIP 派生能力计。SYS01、QA01–02 以[工作区验证记录](06_PERFORMANCE_AND_TESTS.md#current)补充。表内其余限制以提交版源码为准。

## 判读规则

- **L0** 在本快照未找到完成所列目标的生产路径。源码列指核查过的最近入口或终止处。**L1** 只有设计、声明、注册、界面或无法经声明接口到达实现。**L2** 有部分逻辑，仍依赖特定样本、布局、手工条件或替身。**L3** 有一般逻辑且能接受该行约定范围的外部输入。单列签名识别、载荷读取和完整恢复各自评价。
- **L4** 要求独立真实材料、异常处理和结果核验。**L5** 还要跨版本、多案例、大规模和完整流程。没有足以支撑这两档的独立证据。**U** 指现有材料不能回答的兼容性、规模或外部验证问题。已确认缺失与未取得证据分计。
- Native 为项目自有逻辑（含标准库），Library 为直接依赖的库或 SQLite 引擎，CLI、GUI 指外部程序，Import 指其他工具或应用导出，Mock 指模拟输入或模拟执行，Manual 指人工判断或操作。只标对该项起决定作用的方式，通用运行时不重复列。**—** 表示无实现，不能给缺失功能虚设集成方式。
- **源码**　D = `services/daemon/forendock/`，A、M、N = 其 `analyzers/`、`mobile/`、`native/`，F = `apps/desktop/src/`，R = `apps/desktop/src-tauri/src/`，S = `scripts/`，T = `tests/`。默认补 .py，F 补 .ts，R 补 .rs。行号基于上述提交。详见 [08 源码索引](08_SOURCE_INDEX.md)。
- **测试**　如 mobile_apps:112 表示 `tests/test_mobile_apps.py` 第 112 行附近的场景，三个 mobile_*_cases 按原名加 .py。UI 表示桌面验收路径，未必逐一点击该行按钮。S1–S17、标准基准、20 GiB 见 [06](06_PERFORMANCE_AND_TESTS.md)。代码表示仅从源码判定，检表示检索生产目录、契约、分派与相关调用后未找到完整实现。Gap 是 `ForenDock-Mobile-Gap-Plan.md`，只用于确认对标对象。相邻测试仅证明列出的子路径或反例，不代替独立实案。
- **交叉项**　ABX 见 AND04，Binary Plist 与归档对象见 IOS07–08，Telegram 见 TG，BLOB 见 SQL22，特定规则见 UNK。报告格式见 FUS。检材的识别、内容、树、分区、随机读、提取、递归、规模、只读、完整性、错误与上限另见 [00 第五节](00_PROJECT_STATUS.md#input)。[02](02_MOBILE_FORENSICS.md) 展开应用的十九个核查维度。

## 模块分布

| 组 | ID 范围 | L0 | L1 | L2 | L3 | L4 | L5 | U | 合计 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| [系统与运行](#group-sys) | SYS01–SYS14 | 2 | 0 | 1 | 9 | 0 | 0 | 2 | 14 |
| [检材接收](#group-in) | IN01–IN38 | 11 | 0 | 3 | 23 | 0 | 0 | 1 | 38 |
| [Android](#group-and) | AND01–AND23 | 12 | 0 | 6 | 5 | 0 | 0 | 0 | 23 |
| [iOS](#group-ios) | IOS01–IOS17 | 6 | 0 | 4 | 7 | 0 | 0 | 0 | 17 |
| [HarmonyOS](#group-hos) | HOS01–HOS10 | 1 | 0 | 6 | 3 | 0 | 0 | 0 | 10 |
| [应用专项](#group-app) | APP01–APP24 | 13 | 0 | 6 | 4 | 0 | 0 | 1 | 24 |
| [Telegram](#group-tg) | TG01–TG11 | 2 | 0 | 2 | 7 | 0 | 0 | 0 | 11 |
| [SQLite 与恢复](#group-sql) | SQL01–SQL33 | 4 | 0 | 13 | 16 | 0 | 0 | 0 | 33 |
| [通用与私有结构](#group-fmt) | FMT01–FMT27 | 9 | 0 | 12 | 6 | 0 | 0 | 0 | 27 |
| [未知应用](#group-unk) | UNK01–UNK11 | 1 | 0 | 4 | 6 | 0 | 0 | 0 | 11 |
| [证据融合](#group-fus) | FUS01–FUS27 | 0 | 0 | 10 | 17 | 0 | 0 | 0 | 27 |
| [检索与呈现](#group-ui) | UI01–UI36 | 11 | 0 | 5 | 20 | 0 | 0 | 0 | 36 |
| [Agent 与协作](#group-ag) | AG01–AG23 | 2 | 1 | 6 | 13 | 0 | 0 | 1 | 23 |
| [题目、答案与报告](#group-ans) | ANS01–ANS11 | 2 | 0 | 0 | 9 | 0 | 0 | 0 | 11 |
| [工具与回流](#group-tool) | TOOL01–TOOL12 | 3 | 0 | 2 | 6 | 0 | 0 | 1 | 12 |
| [外部 CLI](#group-ext) | EXT01–EXT26 | 0 | 18 | 1 | 7 | 0 | 0 | 0 | 26 |
| [外部桌面](#group-gui) | GUI01–GUI13 | 0 | 2 | 11 | 0 | 0 | 0 | 0 | 13 |
| [Agent 宿主](#group-hst) | HST01–HST04 | 0 | 0 | 4 | 0 | 0 | 0 | 0 | 4 |
| [关联工具与库](#group-aux) | AUX01–AUX10 | 8 | 1 | 0 | 1 | 0 | 0 | 0 | 10 |
| [商业产品专项](#group-vnd) | VND01–VND12 | 12 | 0 | 0 | 0 | 0 | 0 | 0 | 12 |
| [数据模型与保真](#group-dat) | DAT01–DAT18 | 4 | 1 | 8 | 5 | 0 | 0 | 0 | 18 |
| [性能与调度](#group-per) | PER01–PER17 | 4 | 0 | 1 | 11 | 0 | 0 | 1 | 17 |
| [测试与交付](#group-qa) | QA01–QA05 | 0 | 0 | 1 | 2 | 0 | 0 | 2 | 5 |
| [其他赛道](#group-trk) | TRK01–TRK24 | 4 | 0 | 1 | 19 | 0 | 0 | 0 | 24 |
| **总计** |  | 111 | 23 | 107 | 196 | 0 | 0 | 9 | **446** |

<a id="group-sys"></a>

## SYS　系统与运行

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| SYS01 | 系统与运行 | 离线 macOS 原生应用 | L3 | Native | `apps/desktop/macos/window.m:21–64`、`S/bundle_session:14–63`、`S/package_desktop:57–75` | 本机 .app | 窗口及服务子进程 | 打包自检、UI | 绑定本机 Python 路径，未验证异机分发 |
| SYS02 | 系统与运行 | 可选 Tauri 2 宿主 | L2 | Native+Library | `apps/desktop/src-tauri/host/src/main.rs:6–53`、`S/start_dev:28–87` | 开发启动参数 | 五个桥方法 | host 配置检查，另行离线编译阻塞 | 本机离线索引缺 tauri，未运行 |
| SYS03 | 系统与运行 | 浏览器预览数据桥 | L3 | Native+Library | `R/preview:66–157`、`R/lib:51–199` | 本机页面请求 | RPC 及文件直读 | desktop_native:80–131、UI | 仅本机，预览连接数有界 |
| SYS04 | 系统与运行 | 无 UI 启动和 Unix IPC | L3 | Native | `D/server:14–54`、`D/ipc:65–230` | 工作区、契约调用 | 独占服务、四段结果 | service:179、demo:52 | 单连接单请求，帧有限 |
| SYS05 | 系统与运行 | 本机回环 IPC | L3 | Native | `D/ipc:65–230`、`R/lib:51–138` | 可选回环通道 | 受控本机通信 | service:201 | 未测 Windows |
| SYS06 | 系统与运行 | Windows 命名管道联调 | U | Native | `D/ipc:65–230`、`R/lib:51–138` | Python Windows 分支 | 服务端和 Python 传输代码 | 代码，本机非 Windows | Rust 本路径主要走回环 |
| SYS07 | 系统与运行 | 协议生成和控制面预算 | L3 | Native | `packages/protocol/contract.json`、`S/protocol`、`D/protocol:42–89` | 方法、参数、事件 | 校验和 TS 类型 | 协议门禁、[S7](04_AGENT_ARCHITECTURE.md#s07)、[S16](02_MOBILE_FORENSICS.md#s16) | 未覆盖每个适配层二次拼装 |
| SYS08 | 系统与运行 | 项目生命周期及隔离 | L3 | Native | `F/projects:79–126`、`D/project_hub:25–211` | 项目、案内引用 | 创建、切换、封存、回收 | projects:43–123、mobile_rpc:320 | 案件管理不在案件级会话权限中 |
| SYS09 | 系统与运行 | 全局与案件设置 | L3 | Native | `F/tools:353–405`、`D/settings:17–104` | 经校验的选项和绑定 | 本地覆盖、恢复 | projects:124、UI | 显示配置不保证第三方可用 |
| SYS10 | 系统与运行 | 运行日志、事件及异常汇报 | L3 | Native | `D/engine:528–558`、`D/ipc:20–55`、`D/workspace:249–318`、`F/desk:260–300` | 失败、进度、状态 | 日志、提示与轮询 | projects:251、[S2](06_PERFORMANCE_AND_TESTS.md#first)、[S8](05_DATA_MODEL.md#s08) | 错误摘要限长，前端只留部分事件 |
| SYS11 | 系统与运行 | 静态赛道算子分派 | L3 | Native | `A/__init__:9–90`、`D/engine:484–555` | 已登记材料及依赖 | 通用事实、移动运行、派生件 | tracks:14、[S11](08_SOURCE_INDEX.md#s11) | 新增原生算子须改代码 |
| SYS12 | 系统与运行 | 独立插件发现、隔离和热加载 | L0 | — | `A/__init__:9–90`、`D/builtins:18–74`、`M/custom_rules:24–42` | 第三方解析包 | 无通用插件入口 | 检 | 工具清单、技能说明、字段模板职能独立 |
| SYS13 | 系统与运行 | 可移植公证发行与多机安装 | U | Native | `S/package_desktop`、`S/bundle_session:14–63` | 发行产物 | 本机打包通过 | 本机 .app 自检 | 没有独立设备和公证发布验证 |
| SYS14 | 系统与运行 | 批量跨案件联合查询 | L0 | — | `D/project_hub:107–149`、`D/entities:132–150` | 两个案件 | 拒绝异案指针 | projects:43、mobile_rpc:320 | 符合隔离边界，不建议直接放宽 |

<a id="group-in"></a>

## IN　检材接收

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| IN01 | 检材接收 | E01 签名与段号 | L3 | Native | `N/headers:21–36,145–160` | EVF 文件头 | ewf、段号 | media:24、[S9](02_MOBILE_FORENSICS.md#s09) | 不解码区块，外部模板另计 |
| IN02 | 检材接收 | Ex01 签名与段号 | L3 | Native | `N/headers:21–36,145–160` | EVF2 文件头 | ewf、段号 | [S9](02_MOBILE_FORENSICS.md#s09) | 头字段不证明整卷兼容 |
| IN03 | 检材接收 | EWF 分段组装及逻辑读盘 | L0 | — | `A/__init__:9–49`、`N/headers:145–160` | E01/Ex01各段 | 无逻辑卷 | 检、[S6](03_TOOLCHAIN.md#s06)、[S9](02_MOBILE_FORENSICS.md#s09) | 无原生块映射和全段校验 |
| IN04 | 检材接收 | RAW 磁盘结构与 FAT | L3 | Native | `N/headers:145–191`、`N/fat:323–466` | RAW镜像 | 分区、目录及部分子件 | fat:53,121、20 GiB | 仅识别范围内卷 |
| IN05 | 检材接收 | DD 镜像接收 | L3 | Native | `N/headers:122–125`、`A/__init__:40–49` | .dd 或 FAT/MBR | 同 RAW | [S9](02_MOBILE_FORENSICS.md#s09)、fat:121 | 后缀回退不保证有效 |
| IN06 | 检材接收 | IMG 镜像接收 | L3 | Native | `N/headers:122–125`、`N/fat:410–466` | .img 或 FAT/MBR | 同 RAW | fat:121,129 | 非通用文件系统 |
| IN07 | 检材接收 | VMDK 头和容量 | L3 | Native | `N/headers:21–36,145–160` | KDMV、文本描述符 | 类型、二进制头容量 | [S9](02_MOBILE_FORENSICS.md#s09) | 描述符只识别，无 extent 解析 |
| IN08 | 检材接收 | VHD 头尾和容量 | L3 | Native | `N/headers:76–86,145–160` | conectix | 类型、尾中容量 | [S9](02_MOBILE_FORENSICS.md#s09) | 无动态块转换及页脚完整校验 |
| IN09 | 检材接收 | VHDX 签名 | L3 | Native | `N/headers:21–36,145–160` | vhdxfile | 类型与文件长度 | [S9](02_MOBILE_FORENSICS.md#s09) | 无容量与区域表 |
| IN10 | 检材接收 | QCOW2 头和容量 | L3 | Native | `N/headers:28–36,145–158` | QFI 签名 | 版本及虚拟容量 | [S9](02_MOBILE_FORENSICS.md#s09) | 无簇映射和后备链读盘 |
| IN11 | 检材接收 | 虚拟盘逻辑文件系统访问 | L0 | — | `A/__init__:40–49`、`D/simulation:39–100` | 四类虚拟盘 | 无原生树或逻辑扇区 | [S9](02_MOBILE_FORENSICS.md#s09)、检 | 只读容器字节或外部元数据 |
| IN12 | 检材接收 | DMG 解释 | L0 | — | `N/headers:21–126`、`A/__init__:9–49` | UDIF等 | 无专用类型 | 检、[S9](02_MOBILE_FORENSICS.md#s09) | 通用字节可看 |
| IN13 | 检材接收 | ZIP 普通目录与选读 | L3 | Native | `N/archives:134–172,243–341` | ZIP、有限 ZIP64 | 名称、配置、部分 APK | archives:89,112、[S9](02_MOBILE_FORENSICS.md#s09) | 4096项、8MiB目录、只列60名 |
| IN14 | 检材接收 | 普通 ZIP 全量或按成员派生 | L0 | — | `N/archives:174–236,243–341`、`D/engine:175–184` | 普通 ZIP | 无通用子件导出 | [S9](02_MOBILE_FORENSICS.md#s09)、代码 | 与选定加密 ZIP 流程分离 |
| IN15 | 检材接收 | 已知口令 ZIP 单包派生 | L3 | Native+Manual | `N/archives:174–228`、`D/engine:174–277` | 人工选择已登记 ZIP | 校验、派生和下游索引 | archive_ingest:43,71,106,166 | 要求合格加密成员，包 ≤64 MiB。工作区另有黑板联动 |
| IN16 | 检材接收 | RAR 识别 | L3 | Native | `N/headers:21–36,106–115` | RAR4/5 头 | 类型，部分前缀修复 | media:24、[S9](02_MOBILE_FORENSICS.md#s09) | 无原生成员读取 |
| IN17 | 检材接收 | 7Z 识别 | L3 | Native | `N/headers:21–36,106–115` | 7z 头 | 类型、部分损伤判定 | media:24、[S9](02_MOBILE_FORENSICS.md#s09) | 无原生解码 |
| IN18 | 检材接收 | RAR 和 7Z 原生提取 | L0 | — | `A/__init__:55–78`、`N/archives:298–341` | RAR、7Z | 无派生 | [S9](02_MOBILE_FORENSICS.md#s09)、检 | 外部 7zz 仅列表 |
| IN19 | 检材接收 | TAR 与 TGZ 目录及选读 | L3 | Native | `N/headers:76`、`N/archives:230–341`、`A/__init__:59–64` | ustar、.tar.gz/.tgz | 名称及特定成员摘要 | archives:89、[S9](02_MOBILE_FORENSICS.md#s09) | 无普通整包展开 |
| IN20 | 检材接收 | 分卷压缩包拼接 | L0 | — | `N/archives:134–150` | 带分卷标志的 ZIP 等 | 预检拒收或单段签名 | [S9](02_MOBILE_FORENSICS.md#s09) | 需其他途径给完整容器 |
| IN21 | 检材接收 | 嵌套归档识别 | L2 | Native | `N/archives:243–341` | ZIP、APK、TAR内嵌 | 一层再扫，最多8个 | archives:89、[S9](02_MOBILE_FORENSICS.md#s09) | 无任意层派生树 |
| IN22 | 检材接收 | Android 已展开文件系统 | L3 | Native | `M/context:25–113`、`A/mobile:221–271` | 目录、可读配置与库 | 包和消息等子集 | mobile_apps:305、[S1](06_PERFORMANCE_AND_TESTS.md#first)、[S9](02_MOBILE_FORENSICS.md#s09) | 依赖相对根和具体布局 |
| IN23 | 检材接收 | Android 压缩提取包内全树处理 | L0 | — | `N/archives:243–341`、`A/mobile:221–271` | 普通手机 ZIP/TAR | 未派生库及包清单 | [S9](02_MOBILE_FORENSICS.md#s09) | 已展开后可走 IN22 |
| IN24 | 检材接收 | Android 备份容器 | L0 | — | `N/headers:21–126`、`M/apps:17–36` | AB等备份 | 无专用清单和恢复 | [S9](02_MOBILE_FORENSICS.md#s09)、检 | 可见内嵌签名非解包 |
| IN25 | 检材接收 | iTunes / Finder 备份目录 | L3 | Native | `M/ios_harmony:19–68`、`D/dependencies:128–149` | 已展开未锁定备份 | Manifest和负载映射 | mobile_apps:253、dependencies:61、[S12](02_MOBILE_FORENSICS.md#s12) | 无全量路径重建和基于逻辑名的重分派 |
| IN26 | 检材接收 | iOS 文件系统提取目录 | L2 | Native | `M/context:38–80`、`M/apps:17–135` | 已展开文件树 | Plist、照片、部分应用库 | mobile_apps:208、[S1](06_PERFORMANCE_AND_TESTS.md#first)、[S12](02_MOBILE_FORENSICS.md#s12) | 未知容器归属和短信等缺失 |
| IN27 | 检材接收 | 鸿蒙系统备份与包 | L2 | Native | `A/mobile:55–109`、`M/apps:17–55` | 已展开备份、HAP/APP | 元数据和选择性数据库 | mobile_acceptance:335、mobile_apps:282 | 非系统备份整体还原 |
| IN28 | 检材接收 | 商业软件输出通用导入 | L3 | Native+Import | `M/context:114–131`、`M/exports:97–256` | 兼容表格、网页、JSON、库 | 带坐标的报告观察 | [S10](02_MOBILE_FORENSICS.md#s10)、mobile_apps:139 | 原厂工程和专用语义未证 |
| IN29 | 检材接收 | BCP 交换语义 | L0 | — | `M/context:114–131`、`M/exports:97–256` | BCP、索引和表 | 无专用映射 | [S9](02_MOBILE_FORENSICS.md#s09)、检 | ZIP外壳或改名表格另计 |
| IN30 | 检材接收 | SQLite 及其伴随文件接收 | L3 | Native+Library | `D/dependencies:22–65`、`A/mobile:175–229` | 主库、WAL、SHM、Journal | 按组归属、历史或警告 | mobile_wal:260,294、[S4](06_PERFORMANCE_AND_TESTS.md#first)、[S13](05_DATA_MODEL.md#s13) | SHM 非回放，非空回滚日志拒绝 |
| IN31 | 检材接收 | 普通文件夹递归登记 | L3 | Native | `D/engine:68–80,584–656`、`D/workspace:320–403` | 用户所选目录 | 文件相对路径和 VFS | [S1](06_PERFORMANCE_AND_TESTS.md#first)、[S9](02_MOBILE_FORENSICS.md#s09)、projects:148 | 不登记空目录，先积累路径 |
| IN32 | 检材接收 | MBR、GPT、EBR 分区 | L3 | Native | `N/headers:160–191`、`N/fat:323–415` | RAW族布局 | 边界、逻辑卷与偏移 | fat:121,175,193、media:62 | GPT表受头窗口及CRC限制 |
| IN33 | 检材接收 | FAT12/16/32 目录和提取 | L3 | Native | `N/fat:95–319,409–466`、`D/engine:184–277` | 可读 FAT，已索引偏移 | 路径、簇链及原子派生 | fat:53,97,121,129,273 | 单件自动4MiB、按需32MiB |
| IN34 | 检材接收 | NTFS、exFAT、APFS、ext 原生树 | L0 | — | `N/headers:45–62`、`A/__init__:40–49` | 非 FAT 卷 | 无通用目录读取 | 检 | TSK模板另计 |
| IN35 | 检材接收 | 常见文件头修复 | L3 | Native | `N/headers:64–142`、`A/__init__:24–43` | 具独立结构证据的损坏前缀 | 派生修复件 | media:24,45 | 只更换有限前缀 |
| IN36 | 检材接收 | 原生大文件物理字节窗口 | L3 | Native | `R/lib:160–210`、`F/viewer:30–40,160–181` | URI及偏移 | Hex或文本窗口 | desktop_native:107、UI、verify_large | 虚拟盘仍是容器物理位置 |
| IN37 | 检材接收 | 压缩包多层全量恢复 | L0 | — | `N/archives:243–341`、`D/engine:175–277` | 多层容器 | 无通用递归物化 | [S9](02_MOBILE_FORENSICS.md#s09) | 有限识别见 IN21 |
| IN38 | 检材接收 | 真实多段大镜像兼容性 | U | Manual | `A/__init__:9–49`、`N/headers:145–191` | 独立镜像集 | 兼容率未知 | [S6](03_TOOLCHAIN.md#s06)、[S9](02_MOBILE_FORENSICS.md#s09) | 仅负例、头部或合成 FAT |

<a id="group-and"></a>

## AND　Android

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| AND01 | Android | 系统版本和设备 | L3 | Native | `A/mobile:229–235` | build.prop | 产品、版本、指纹、时区 | mobile:23、[S1](06_PERFORMANCE_AND_TESTS.md#first) | 仅首64KiB及选定前缀 |
| AND02 | Android | packages.xml 明文 | L3 | Native | `A/mobile:236–241` | 普通XML | 包、路径、时间和UID | mobile:23、[S1](06_PERFORMANCE_AND_TESTS.md#first) | 1MiB，前500个直接子项 |
| AND03 | Android | packages.list | L0 | — | `A/mobile:221–271` | 包清单 | 无专项记录 | [S1](06_PERFORMANCE_AND_TESTS.md#first)、检 | 仅普通文件 |
| AND04 | Android | ABX 属性转译 | L3 | Native | `N/media:43–187` | ABX v0 | XML派生、统计 | media:79–111、[S13](05_DATA_MODEL.md#s13) | 提交版替换部分值，工作区复测为 0 次，仍有转译边界 |
| AND05 | Android | 安装、更新时点 | L2 | Native | `A/mobile:236–241` | 包属性 | it/ft/ut原值 | [S1](06_PERFORMANCE_AND_TESTS.md#first) | 未建完整事件链及时间解释 |
| AND06 | Android | 用户和多用户空间 | L2 | Native | `M/context:25–35` | user及user_de目录 | 空间提示 | mobile_wal:553 | 非系统用户表实证 |
| AND07 | Android | 应用分身 | L2 | Native | `M/context:20–35` | 路径标签 | 主、非零、分身区分 | mobile_acceptance:599 | 无厂商验证 |
| AND08 | Android | 应用目录归属 | L3 | Native | `M/context:38–110` | 已登记相对路径 | 包、族、账号提示 | mobile_wal:553、[S1](06_PERFORMANCE_AND_TESTS.md#first) | 依赖导入根和包名 |
| AND09 | Android | SharedPreferences 专项 | L0 | — | `M/apps:17–58` | shared_prefs XML | 无Android偏好投影 | [S1](06_PERFORMANCE_AND_TESTS.md#first) | ABX可另转，preferences走鸿蒙 |
| AND10 | Android | 应用 SQLite | L3 | Native | `M/apps:70–138` | 可读DB | 观察或候选目录 | mobile_apps:305、[S1](06_PERFORMANCE_AND_TESTS.md#first) | 分派顺序、行预算 |
| AND11 | Android | 文件和媒体缓存 | L2 | Native | `M/ios_harmony:171–182` | 缓存路径、表、JSON | partial线索 | mobile_apps:253 | 无专有缓存重建 |
| AND12 | Android | 系统联系人 | L0 | — | `M/apps:70–138` | 联系人库 | 无专项 | 检 | 应用联系人另计 |
| AND13 | Android | 通话记录 | L0 | — | `M/apps:70–138` | 通话库 | 无专项 | 检 | 仅通用表 |
| AND14 | Android | 系统短信 | L0 | — | `M/apps:70–138` | 通信库 | 无专项 | 检 | 未见短信字段组合 |
| AND15 | Android | 通知与推送 | L2 | Native | `M/ios_harmony:171–182` | 路径、表名、消息列 | notification_only | mobile_apps:253 | 不证明读写行为 |
| AND16 | Android | 应用使用记录 | L0 | — | `A/mobile:221–271` | UsageStats | 无专项 | 检 | 启动标记不能代替 |
| AND17 | Android | 浏览器历史 | L0 | — | `M/apps:70–138` | 历史库 | 无专项 | 检 | 可手查 |
| AND18 | Android | 系统下载记录 | L0 | — | `M/apps:70–138` | 下载库 | 无专项 | 检 | 与鸿蒙键值事件不同 |
| AND19 | Android | Wi-Fi 历史 | L0 | — | `A/mobile:221–271` | 网络配置 | 无专项 | 检 | ABX文本不构成连接史 |
| AND20 | Android | 设备位置记录 | L0 | — | `M/apps:70–138` | 定位记录 | 无专项 | 检 | 图像GPS另计 |
| AND21 | Android | 相册和媒体数据库 | L0 | — | `M/apps:70–138` | MediaStore | 无专项 | 检 | 媒体文件可查 |
| AND22 | Android | 系统启动时间线 | L2 | Native | `A/mobile:242–243` | dropbox文件名 | 开机、重启时间 | mobile:23 | 仅两种前缀和13位毫秒 |
| AND23 | Android | 卸载与重装轨迹 | L0 | — | `A/mobile:229–243` | 包变更记录 | 无事件重建 | 检 | 无历史清单对比 |

<a id="group-ios"></a>

## IOS　iOS

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| IOS01 | iOS | Manifest.db | L3 | Native | `M/ios_harmony:45–68` | Files表 | 域、属性、映射 | mobile_apps:253、[S12](02_MOBILE_FORENSICS.md#s12) | 需可读SQLite |
| IOS02 | iOS | Manifest.plist | L3 | Native | `A/mobile:264–271` | Plist | 版本、加密标志等 | mobile:23 | 不处理密封载荷 |
| IOS03 | iOS | Info.plist | L3 | Native | `A/mobile:264–271` | Plist | 设备和产品摘要 | mobile:23 | 仅选定字段及通用树 |
| IOS04 | iOS | Status.plist | L2 | Native | `M/context:62–83`、`M/ios_harmony:19–27` | Plist | 带类型的节点 | [S1](06_PERFORMANCE_AND_TESTS.md#first) | 无状态专项判断 |
| IOS05 | iOS | 文件路径还原 | L3 | Native | `M/ios_harmony:45–68`、`D/dependencies:128–149` | 域、相对路径和fileID | SHA-1核对与URI | dependencies:61、[S12](02_MOBILE_FORENSICS.md#s12) | 未重建目录，验证标志和映射独立 |
| IOS06 | iOS | 应用及共享容器 | L2 | Native | `M/context:38–48` | AppDomain及Group | 包名线索 | 代码、[S12](02_MOBILE_FORENSICS.md#s12) | 无UUID全映射 |
| IOS07 | iOS | Binary Plist | L3 | Native | `M/formats:753–845` | bplist00 | 类型、键路径 | mobile_formats_cases:205、[S1](06_PERFORMANCE_AND_TESTS.md#first)、[S12](02_MOBILE_FORENSICS.md#s12) | 8MiB，默认4096节点 |
| IOS08 | iOS | NSKeyedArchiver | L2 | Native | `M/ios_harmony:30–42` | Manifest属性BLOB | 根引用或对象1 | mobile_apps:253 | 无全引用图 |
| IOS09 | iOS | Photos.sqlite | L3 | Native | `M/ios_harmony:99–168` | ZASSET等三表 | 文件、属性、时间、媒体状态 | mobile_apps:208、mobile_acceptance:279 | 路径命中非像素核验 |
| IOS10 | iOS | Safari | L0 | — | `M/apps:70–138` | 历史库 | 无专项 | 检 | 时间工具可复用 |
| IOS11 | iOS | 短信/iMessage | L0 | — | `M/context:68–70`、`M/apps:70–138` | sms.db | 仅平台提示 | [S1](06_PERFORMANCE_AND_TESTS.md#first)、[S12](02_MOBILE_FORENSICS.md#s12) | 无短信会话 |
| IOS12 | iOS | 通讯录 | L0 | — | `M/apps:70–138` | AddressBook | 无专项 | 检 | 可手查 |
| IOS13 | iOS | 通话 | L0 | — | `M/apps:70–138` | 通话库 | 无专项 | 检 | 可手查 |
| IOS14 | iOS | 备忘录 | L0 | — | `M/apps:70–138` | Notes库 | 无专项 | 检 | 鸿蒙规则不适用 |
| IOS15 | iOS | 应用使用痕迹 | L0 | — | `M/apps:70–138` | 使用日志 | 无专门活动轴 | 检 | 缓存仅线索 |
| IOS16 | iOS | 已删除照片与历史元数据 | L2 | Native+Manual | `M/ios_harmony:119–168`、`M/history:142–263` | 资产表、可用WAL | 原列、版本候选 | mobile_acceptance:279、代码 | 无废纸篓语义，真实删图U |
| IOS17 | iOS | Cocoa 时间 | L3 | Native | `M/ios_harmony:83–96` | 资产秒值 | Unix及差值 | mobile_acceptance:279 | 20秒为专门统计边界 |

<a id="group-hos"></a>

## HOS　HarmonyOS

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| HOS01 | HarmonyOS | 备份识别 | L2 | Native | `M/apps:23–24`、`M/ios_harmony:265–276` | backup_info JSON | 原字段和指针 | mobile_acceptance:335 | 不恢复整套备份 |
| HOS02 | HarmonyOS | 系统版本分析 | L0 | — | `M/ios_harmony:240–276` | 描述文件 | 无系统版本判定 | mobile_acceptance:335、检 | 备份版本仅原值 |
| HOS03 | HarmonyOS | HAP及APP包结构 | L2 | Native | `A/mobile:55–109` | ZIP形态包 | 模块、偏好、数据库 | mobile:23 | 前256项，无通用多模块穿透 |
| HOS04 | HarmonyOS | module.json5 | L3 | Native | `A/mobile:28–52,86–95` | 受限JSON5 | 名称、类型、设备等 | mobile:79 | 仅子集 |
| HOS05 | HarmonyOS | Preferences | L3 | Native | `M/ios_harmony:185–219` | XML | 键路径、叶值、类型 | mobile_apps:282 | 基于目录，独立文件1MiB |
| HOS06 | HarmonyOS | RDB | L3 | Native | `A/mobile:96–103`、`M/apps:86–90` | SQLite形态 | 表行、包内派生 | mobile_acceptance:335 | 不覆盖其他存储引擎 |
| HOS07 | HarmonyOS | KVStore | L2 | Native+Import | `M/ios_harmony:222–276` | JSON、SQLite键值 | 嵌入对象、事件 | mobile_apps:282 | 未解析原生分布式KV页 |
| HOS08 | HarmonyOS | 应用数据目录 | L2 | Native | `M/context:70–76` | el1/el2等 | 平台提示 | mobile_acceptance:335 | 无完整用户与包清单 |
| HOS09 | HarmonyOS | 系统应用数据 | L2 | Native | `M/ios_harmony:240–263` | note或notes表 | 标题、数据和定位 | mobile_acceptance:335 | 仅表名启发式 |
| HOS10 | HarmonyOS | 第三方数据 | L2 | Native | `M/ios_harmony:222–276` | 可读键值 | 读、下载、预载提示 | mobile_acceptance:243 | 事件名匹配，排序在测试端 |

<a id="group-app"></a>

## APP　应用专项

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| APP01 | 应用专项 | 微信普通数据库 | L3 | Native | `M/chats:107–174` | 可读消息、联系人、FTS | 群作者、卡片、原行 | mobile_apps:155、[S1](06_PERFORMANCE_AND_TESTS.md#first)、[S12](02_MOBILE_FORENSICS.md#s12)、[S17](02_MOBILE_FORENSICS.md#s17) | 未验证移动/PC实际版本和密封库。多族表可能被提前分派 |
| APP02 | 应用专项 | QQ | L3 | Native | `M/chats:177–249` | msg、mr_*、MultiMsg | 消息及转发子项 | mobile_apps:181 | 仅可读对象，非完整私有格式 |
| APP03 | 应用专项 | WhatsApp | L3 | Native | `M/chats:265–295` | jid/chat/message等 | 会话、作者和消息 | mobile_apps:194 | 同库关联，未覆盖密封数据库 |
| APP04 | 应用专项 | WhatsApp 分类对账 | L2 | Native | `M/chats:252–295` | 状态和主键 | 用户、系统、撤回、删除 | mobile_acceptance:661–704 | 硬编码有限枚举，总数不定位行 |
| APP05 | 应用专项 | Signal | L0 | — | `M/apps:70–138` | 应用库 | 无专项 | 检 | 通用路径另计 |
| APP06 | 应用专项 | 钉钉 | L0 | — | `M/apps:70–138` | 应用库 | 无专项 | 检 | V04为手配示例 |
| APP07 | 应用专项 | 飞书/Lark | L0 | — | `M/apps:70–138` | 应用库 | 无专项 | 检 | 未见专属结构 |
| APP08 | 应用专项 | 企业微信 | L0 | — | `M/context:11–18`、`M/apps:70–138` | 企业库 | 无专项 | 检 | 微信不可外推 |
| APP09 | 应用专项 | 支付宝 | L0 | — | `M/apps:70–138` | 应用库 | 无专项 | 检 | 账目核算不负责提取 |
| APP10 | 应用专项 | Mattermost | L2 | Native+Manual | `M/context:17`、`M/custom_rules:423–484` | File/Post/User等 | 模板还原发帖与附件 | mobile_acceptance:128 | 模板仅见于测试 |
| APP11 | 应用专项 | 小众IM人工适配 | L2 | Native+Manual | `M/custom_rules:247–292` | 可读表和规则 | 条件式消息 | mobile_acceptance:103,177,212 | 需人工辨识 |
| APP12 | 应用专项 | 浏览器专项 | L0 | — | `M/apps:70–138` | 历史库 | 无专项 | 检 | 时间工具另计 |
| APP13 | 应用专项 | 邮件应用 | L0 | — | `M/apps:70–138` | 邮箱、邮件库 | 无专项 | 检 | 网络协议解析不代表邮件支持 |
| APP14 | 应用专项 | 网盘 | L0 | — | `M/apps:70–138` | 客户端记录 | 无专项 | 检 | URL不能证明访问 |
| APP15 | 应用专项 | 地图 | L0 | — | `M/apps:70–138` | 用户行程 | 无专项 | 检 | 单图GPS另计 |
| APP16 | 应用专项 | 短视频 | L0 | — | `M/apps:70–138` | 应用数据 | 无专项 | 检 | 通用媒体不代表观看 |
| APP17 | 应用专项 | 电商 | L0 | — | `M/apps:70–138` | 订单库 | 无专项 | 检 | 无物流、状态模型 |
| APP18 | 应用专项 | 笔记应用 | L2 | Native | `M/ios_harmony:240–263` | 鸿蒙笔记表 | 字段和嵌套内容 | mobile_acceptance:335 | 无通用笔记模型 |
| APP19 | 应用专项 | 办公应用行为库 | L0 | — | `M/apps:70–138`、`A/computer:258` | 客户端数据库 | 无专项 | 检 | 相邻OOXML文件能力另计 |
| APP20 | 应用专项 | 其他国内外IM自动专项 | L0 | — | `M/chats:13–295`、`M/apps:70–138` | 未列名客户端 | 无其他预置解析器 | 检 | 不含通用报告和用户模板 |
| APP21 | 应用专项 | 微信XML卡片与引用 | L3 | Native | `M/chats:84–100,128–158`、`M/reconcile:24–27,702–752` | appmsg | 标题、链接、引用和付款提示 | mobile_acceptance:599、[S17](02_MOBILE_FORENSICS.md#s17) | 1 MiB，不确认到账。引用键未必能连上本地消息键 |
| APP22 | 应用专项 | 微信FTS补充 | L2 | Native | `M/app_tables:37–67,83–108`、`M/chats:159–174`、`M/reconcile:24–27,702–752` | FTS内容表 | 同批匹配及计数 | mobile_apps:155、[S17](02_MOBILE_FORENSICS.md#s17) | 普通 drafts 可误归 FTS。文本和整数键可改变摘要去重数，不能据此判删除 |
| APP23 | 应用专项 | 微信删除状态 | L2 | Native+Manual | `M/chats:142–153` | 显式删除标志 | 状态、原值 | mobile_acceptance:705、[S17](02_MOBILE_FORENSICS.md#s17) | 日期筛选在测试端，未恢复图片 |
| APP24 | 应用专项 | 应用发布版本兼容 | U | Manual | `M/apps:70–138`、`M/telegram_tl:21–29` | 版本化真实样本 | 无确认范围 | 无独立真机样本 | 表布局及TL层不等于版本 |

<a id="group-tg"></a>

## TG　Telegram

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| TG01 | Telegram | Desktop JSON | L3 | Native+Import | `M/exports:24–95` | 单/多会话JSON | 富文本、时间、回复、附件 | mobile_apps:112、[S1](06_PERFORMANCE_AND_TESTS.md#first)、[S17](02_MOBILE_FORENSICS.md#s17) | 非桌面本地存储，名称触发有误归 |
| TG02 | Telegram | Android 可读库 | L3 | Native | `M/chats:13–81` | messages_v2等六表 | 正文、身份、媒体、状态 | mobile_apps:77、[S1](06_PERFORMANCE_AND_TESTS.md#first)、[S13](05_DATA_MODEL.md#s13)、[S12](02_MOBILE_FORENSICS.md#s12)、[S16](02_MOBILE_FORENSICS.md#s16) | 同名表可误入。正文、发送者和发送时间优先 TL，同列异值未全标冲突 |
| TG03 | Telegram | iOS Postbox | L0 | — | `M/apps:70–138` | Postbox | 无专项 | 检 | 无键空间或对象适配 |
| TG04 | Telegram | TL 二进制对象 | L3 | Native | `M/telegram_tl:17–581` | SQLite BLOB | 多布局消息、身份、媒体、动作 | mobile_tl_cases:78–296、[S16](02_MOBILE_FORENSICS.md#s16) | 24+5消息构造器，未知字段中止 |
| TG05 | Telegram | 第三方客户端 | L2 | Native | `M/context:11–18`、`M/apps:106–108` | 包名及兼容表 | 同族观察 | [S1](06_PERFORMANCE_AND_TESTS.md#first) | 未验证实际第三方布局 |
| TG06 | Telegram | 题方取证报告 | L3 | Native+Import | `M/exports:98–256` | ChatLog等 | 转述消息、嵌套卡片 | mobile_acceptance:485–552 | 需核对来源和账号 |
| TG07 | Telegram | Telegram Desktop 原生存储 | L0 | — | `M/apps:17–58` | 桌面本地数据 | 无解析 | 检 | 仅JSON导出 |
| TG08 | Telegram | 群成员历史 | L2 | Native+Manual | `M/telegram_tl:366–385,491–542` | 动作与身份 | 部分成员ID、人数 | mobile_tl_cases:230,244、[S16](02_MOBILE_FORENSICS.md#s16) | 未计算任意时点成员全集 |
| TG09 | Telegram | 编辑、回复和转发 | L3 | Native | `M/telegram_tl:205–232,403–467` | 支持的TL布局 | 引用、转发头、编辑时间 | mobile_tl_cases:129–192、[S16](02_MOBILE_FORENSICS.md#s16) | 多版本原文取决于历史 |
| TG10 | Telegram | 媒体、网页与服务消息 | L3 | Native | `M/telegram_tl:234–385` | 支持的TL子对象 | 文件信息、卡片、动作 | mobile_tl_cases:171–243、[S16](02_MOBILE_FORENSICS.md#s16) | 无媒体字节恢复或网络补抓 |
| TG11 | Telegram | 局部解码与未识别队列 | L3 | Native | `M/telegram_tl:545–581`、`M/chats:45–75` | 截断、布局差异 | 偏移及未读量 | mobile_tl_cases:260–296、[S16](02_MOBILE_FORENSICS.md#s16) | 偏移相对 BLOB，来源 partial 与单条异常分列 |

<a id="group-sql"></a>

## SQL　SQLite 与恢复

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| SQL01 | SQLite 与恢复 | 表结构、字段类型 | L3 | Native | `M/history:39–101`、`N/database:219–239` | SQLite | 表、类型、主键、根页 | mobile_wal:317 | 内部字段比RPC丰富，入口过滤有差异 |
| SQL02 | SQLite 与恢复 | 自动数据库发现 | L3 | Native | `N/headers:62–87`、`A/__init__:53–58` | 任意后缀 | SQLite节点及摘要 | [S1](06_PERFORMANCE_AND_TESTS.md#first) | 可读文件头前提 |
| SQL03 | SQLite 与恢复 | 头与局部完整性校验 | L2 | Native | `M/sqlite_wal:37–48`、`M/pages:395–457` | 主库页头 | 页面尺寸与边界 | mobile_wal:161,423 | 无全库结论 |
| SQL04 | SQLite 与恢复 | 整库 integrity_check | L0 | — | `N/database:88–150`、`M/sqlite_wal:183–201` | 全部页和索引 | 无全库报告 | 检 | 未见quick_check或完整外键检查 |
| SQL05 | SQLite 与恢复 | 主库和WAL一致视图 | L3 | Native | `A/mobile:189–218`、`M/sqlite_wal:212–262` | 登记库和同源日志 | 临时快照 | mobile_wal:88、[S4](06_PERFORMANCE_AND_TESTS.md#first)、[S14](02_MOBILE_FORENSICS.md#s14) | 主库1GiB，通用SQL不能直接接用 |
| SQL06 | SQLite 与恢复 | WAL文件结构 | L3 | Native | `M/sqlite_wal:51–128` | 静态WAL | 帧表与提交边界 | mobile_wal:75、[S14](02_MOBILE_FORENSICS.md#s14) | 128MiB/32768帧 |
| SQL07 | SQLite 与恢复 | 帧校验 | L3 | Native | `M/sqlite_wal:23–30,65–127` | 头、盐、页 | 滚动校验和、降级 | mobile_wal:75,121,179、[S14](02_MOBILE_FORENSICS.md#s14) | 首次错误后不继续确认 |
| SQL08 | SQLite 与恢复 | 历史提交重放 | L3 | Native | `M/sqlite_wal:235–322` | 有效提交 | 有界快照、起点 | mobile_wal:88,241、[S4](06_PERFORMANCE_AND_TESTS.md#first)、[S14](02_MOBILE_FORENSICS.md#s14) | 默认比较到第64次提交，检查点可收紧可比起点 |
| SQL09 | SQLite 与恢复 | 历史记录差异 | L3 | Native | `M/history:155–263` | 相邻快照 | 增改、消失、重现 | mobile_wal:317–409、[S4](06_PERFORMANCE_AND_TESTS.md#first)、[S14](02_MOBILE_FORENSICS.md#s14) | 同键同结构，截断限制缺失推断 |
| SQL10 | SQLite 与恢复 | SHM伴随处理 | L2 | Native | `D/dependencies:13,130–155` | 同源-shm | 角色、依赖失效 | mobile_wal:260、[S15](05_DATA_MODEL.md#s15) | 不解码wal-index |
| SQL11 | SQLite 与恢复 | Rollback Journal检测 | L2 | Native | `D/dependencies:62–66`、`N/database:65–69` | 非空物理日志 | 阻断读取 | database:59、代码 | 容器逻辑路径需另核验 |
| SQL12 | SQLite 与恢复 | 回滚日志回放 | L0 | — | `M/sqlite_wal:164–178` | journal | 无版本重放 | 检、[S15](05_DATA_MODEL.md#s15) | 仅检测 |
| SQL13 | SQLite 与恢复 | Freelist Trunk | L3 | Native | `M/pages:434–457` | 空闲链 | 叶页索引 | mobile_wal:423、[S3](02_MOBILE_FORENSICS.md#s03) | 不直接从trunk取整行 |
| SQL14 | SQLite 与恢复 | Freelist Leaf | L3 | Native | `M/pages:315–346,475–505` | 空闲0x0D叶 | 结构化单元 | mobile_wal:423、[S3](02_MOBILE_FORENSICS.md#s03) | 非唯一归属，可能仍在库中 |
| SQL15 | SQLite 与恢复 | B-Tree 表页遍历 | L3 | Native | `M/pages:17–38,383–393,463–505` | 普通rowid表 | 根、内页、叶页候选 | [S3](02_MOBILE_FORENSICS.md#s03) | 不含通用索引树和所有页 |
| SQL16 | SQLite 与恢复 | Freeblock候选 | L2 | Native | `M/pages:184–190,288–380` | 活动表叶空闲块 | 完整前缀单元 | mobile_wal:474,493、[S3](02_MOBILE_FORENSICS.md#s03) | 需可读文本，不能重建被覆盖头 |
| SQL17 | SQLite 与恢复 | 页内未分配空间 | L3 | Native | `M/pages:203–277,353–380` | 间隙 | 分编码文本、半开区间 | mobile_wal:507 | 片段不能当消息 |
| SQL18 | SQLite 与恢复 | Overflow溢出链 | L2 | Native | `M/pages:125–183,458–461` | 剩余完整自由页 | 区段、溢出页号与值 | mobile_wal:423 | 仅已登记自由叶，1MiB |
| SQL19 | SQLite 与恢复 | 已删除候选识别 | L2 | Native+Manual | `M/pages:152–200` | 可解物理单元 | 候选、类型和兼容表 | [S3](02_MOBILE_FORENSICS.md#s03) | 4KiB组103个中30个匹配现存行 |
| SQL20 | SQLite 与恢复 | 残缺记录分析 | L2 | Native | `M/pages:248–277` | 缺头残片 | 文本提示 | mobile_wal:507 | 不能补齐字段或推断主键 |
| SQL21 | SQLite 与恢复 | FTS检材索引分析 | L2 | Native | `M/app_tables:37–67,97–108` | FTS5内部内容 | 内容列还原 | mobile_rules_cases:77、[S17](02_MOBILE_FORENSICS.md#s17) | 非通用词典、倒排页恢复 |
| SQL22 | SQLite 与恢复 | SQLite BLOB | L3 | Native | `M/history:24–36`、`R/sqlite:120–143` | BLOB | 观察hex及长度 | mobile_wal:529、mobile_apps:77、[S16](02_MOBILE_FORENSICS.md#s16) | Rust仅长度，专用解码有限 |
| SQL23 | SQLite 与恢复 | 多库联合聚合 | L3 | Native+Manual | `N/database:89–139,240–267` | 同案主库及附库 | 短聚合凭证 | mobile:68 | 最多3附库，受列授权 |
| SQL24 | SQLite 与恢复 | 手工SQL | L3 | Native+Manual | `N/database:173–195`、`F/database:67–78` | SELECT/WITH | 汇总和proof | database:45–93 | 须含获准聚合，最多12行12列 |
| SQL25 | SQLite 与恢复 | 恢复误报控制 | L2 | Native+Manual | `M/pages:139–200`、`M/history:201–235` | 候选及快照 | 置信层、兼容表 | mobile_wal:373,493、[S3](02_MOBILE_FORENSICS.md#s03) | 未对全部候选排除现存副本 |
| SQL26 | SQLite 与恢复 | 页号字节定位 | L3 | Native | `M/pages:134–136,175–199`、`F/mobile:79–97` | 页单元/帧 | 页内偏移及多区段 | mobile_wal:423,507 | 提交末帧不能定位每一行 |
| SQL27 | SQLite 与恢复 | 提交内消失记录 | L3 | Native | `M/history:216–263`、`M/reconcile:79–124` | 可比历史行 | 旧值、首次缺失、末态 | mobile_wal:88、[S4](06_PERFORMANCE_AND_TESTS.md#first) | 不能判定操作者和实际动作时间 |
| SQL28 | SQLite 与恢复 | 完整删除文件恢复 | L0 | — | `M/pages:395–505`、`N/fat:229–306` | 残片/已删除目录项 | 无通用原文件重建 | 检 | 可达文件提取另计 |
| SQL29 | SQLite 与恢复 | 独立WAL未验证记录 | L2 | Native | `M/sqlite_wal:325–357` | 特定路径孤立WAL | 帧和候选 | mobile:49 | 最多2048帧100条，无提交断言 |
| SQL30 | SQLite 与恢复 | 自动残留扫描范围 | L2 | Native | `A/mobile:163–172,189–228` | 无WAL主库 | 按名称路径选择扫描 | [S3](02_MOBILE_FORENSICS.md#s03) | 相同字节改名导致触发差异 |
| SQL31 | SQLite 与恢复 | 覆盖标志一致性 | L2 | Native | `A/mobile:163–172`、`M/service:68–85` | 页结果与来源汇总 | 两级partial | [S3](02_MOBILE_FORENSICS.md#s03)、[S14](02_MOBILE_FORENSICS.md#s14) | 页已截断时来源仍可能为false |
| SQL32 | SQLite 与恢复 | 可读列原样呈现 | L2 | Native | `N/database:19–34,72–85,126–136`、`M/history:87–138` | 原表和字段 | 按入口有差别 | database:77,94、mobile_apps:77、[S13](05_DATA_MODEL.md#s13) | 提交版通用 SQL 有名称过滤。工作区版 L3，见工作区差异 |
| SQL33 | SQLite 与恢复 | 历史快照通用分页 | L0 | — | `R/lib:176–199`、`N/database:65–69` | 含WAL的登记库 | 无历史表格入口 | [S4](06_PERFORMANCE_AND_TESTS.md#first) | 可查移动历史或跳末帧 |

<a id="group-fmt"></a>

## FMT　通用与私有结构

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| FMT01 | 通用与私有结构 | JSON/JSONL | L3 | Native | `M/formats:147–253` | 文本 | 对象、行和Pointer | mobile_formats_cases:80,94 | 整份有界载入 |
| FMT02 | 通用与私有结构 | XML | L3 | Native | `M/formats:256–287` | 受支持XML | 元素树 | mobile_formats_cases:137 | 非任意文件结构视图 |
| FMT03 | 通用与私有结构 | Binary XML / AXML | L2 | Native | `N/archives:54–131` | AndroidManifest | 包和权限 | archives:120 | 独立文件仅魔数 |
| FMT04 | 通用与私有结构 | Plist XML | L3 | Native | `M/formats:722–845` | XML Plist | 带类型节点 | mobile_formats_cases:205 | 节点、深度与声明限制 |
| FMT05 | 通用与私有结构 | Protobuf wire | L3 | Native | `M/formats:637–719` | 字节 | 字段号、区间和嵌套候选 | mobile_formats_cases:181,196 | 独立Python函数，无schema语义 |
| FMT06 | 通用与私有结构 | Protobuf接入工作台 | L0 | — | `M/apps:17–145`、`D/service:36–107` | 应用BLOB | 无自动调度 | 检 | 函数存在仍需接入 |
| FMT07 | 通用与私有结构 | MessagePack | L0 | — | `M/formats:27–845` | 对象 | 无专用解析 | 检 | 可Hex查看 |
| FMT08 | 通用与私有结构 | CBOR | L2 | Native | `N/provenance:16–55,120–123` | C2PA盒 | 有限对象 | ai_media:58、代码 | 限溯源分支，非全特性 |
| FMT09 | 通用与私有结构 | BSON | L0 | — | `M/formats:27–845` | 对象 | 无专用解析 | 检 | 仅通用字节 |
| FMT10 | 通用与私有结构 | LevelDB | L0 | — | `M/apps:17–145` | 目录和表文件 | 无引擎 | 检 | KV JSON不代表支持 |
| FMT11 | 通用与私有结构 | RocksDB | L0 | — | `M/apps:17–145` | 数据库目录 | 无引擎 | 检 | 无SST解析 |
| FMT12 | 通用与私有结构 | IndexedDB | L0 | — | `M/apps:17–145` | 存储目录 | 无语义 | 检 | 无浏览器适配 |
| FMT13 | 通用与私有结构 | Realm | L0 | — | `M/apps:17–145` | Realm文件 | 无引擎 | 检 | 仅通用字节 |
| FMT14 | 通用与私有结构 | Core Data | L2 | Native | `M/ios_harmony:119–168` | 特定Z表 | 相册投影 | mobile_apps:208 | 无通用模型还原 |
| FMT15 | 通用与私有结构 | Java Serialization | L0 | — | `M/formats:27–845` | 序列化流 | 无专用解码 | 检 | 无通用对象还原 |
| FMT16 | 通用与私有结构 | 自定义二进制结构 | L2 | Native | `M/telegram_tl:66–157`、`N/media:43–171` | 已知布局 | 专项对象 | mobile_tl_cases:78、media:79 | 无用户定义二进制布局 |
| FMT17 | 通用与私有结构 | 常用压缩 | L2 | Native | `N/archives:134–341` | ZIP/TAR/GZip变体 | 有界成员或扫描 | archives、archive_ingest | 不能覆盖RAR/7z等内容 |
| FMT18 | 通用与私有结构 | 字符编码识别 | L2 | Native | `M/formats:57–69`、`M/pages:248–277` | 文本/页 | 显式编码、有限回退 | mobile_formats_cases:54、mobile_wal:507 | 非通用检测器 |
| FMT19 | 通用与私有结构 | 时间戳类型识别 | L2 | Native+Manual | `M/custom_rules:86–93`、`D/timeline:37–47` | 数值、ISO | 单位候选和精确时间 | database:146、mobile_rules_cases:58 | 部分时基需人工指定 |
| FMT20 | 通用与私有结构 | 通用结构查看器 | L2 | Native | `F/mobile:68–97`、`F/database:20–64` | 观察、表、原文 | 详情和定位 | UI | 无任意对象递归树 |
| FMT21 | 通用与私有结构 | 自动格式探测 | L3 | Native | `N/headers:21–128` | 头尾与后缀 | 格式和依据 | media:24 | 签名不能证明完整有效 |
| FMT22 | 通用与私有结构 | 递归解码 | L2 | Native | `M/exports:13–21,144–160`、`M/formats:680–719` | 嵌入JSON、wire | 嵌套候选 | mobile_apps:112、mobile_formats_cases:181 | 限定对象和深度 |
| FMT23 | 通用与私有结构 | 未知字段保留 | L2 | Native | `M/observations:93–149`、`N/media:116–155` | 已投影源行 | 原字段、队列 | mobile_apps:77 | 未匹配文件、重写值和预算例外 |
| FMT24 | 通用与私有结构 | 通用二进制模板 | L0 | — | `M/custom_rules:238–292` | 自定义结构 | 无布局语言 | 检 | 仅SQLite映射 |
| FMT25 | 通用与私有结构 | 解析器版本管理 | L2 | Native | `A/__init__:9–11`、`M/store:135–178` | 版本和输入 | 运行身份 | mobile_wal:617 | 提交版共用 3.21，工作区 3.22，未独立管理各解析器版本 |
| FMT26 | 通用与私有结构 | 错误样本收集 | L2 | Native | `M/observations:126–128`、`D/engine:502–555` | 异常和局部未知 | 警告、坐标及队列 | mobile_apps:77 | 无自动归档的独立失败样本库 |
| FMT27 | 通用与私有结构 | 解析失败重试 | L3 | Native+Manual | `D/engine:286–315` | 可重试任务 | 新的任务记录 | projects、代码 | 非自动换解析器，警告成功需复核 |

<a id="group-unk"></a>

## UNK　未知应用

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| UNK01 | 未知应用 | 枚举应用目录 | L2 | Native | `M/context:38–110`、`D/engine:67–80` | 登记树 | 路径提示 | mobile_wal:553、[S1](06_PERFORMANCE_AND_TESTS.md#first) | 缺少完整包清单 |
| UNK02 | 未知应用 | 自动发现未知库 | L3 | Native | `N/headers:62–87`、`M/apps:126–137` | 新SQLite | 表清单和条件候选 | [S1](06_PERFORMANCE_AND_TESTS.md#first) | 无已知魔数时不推断 |
| UNK03 | 未知应用 | 数据库间关系发现 | L0 | — | `M/custom_rules:105–131` | 多数据库 | 无跨库推理 | 检 | 只统计同库声明外键 |
| UNK04 | 未知应用 | 候选聊天表识别 | L2 | Native | `M/custom_rules:133–174` | 各表样本 | 唯一率、长文本、时间等 | mobile_rules_cases:58 | 无语义分类保证 |
| UNK05 | 未知应用 | 作者/时间/正文/附件字段推荐 | L2 | Native+Manual | `M/custom_rules:141–174`、`M/exports:98–119` | 列名和样本 | ID列、时间比例、报告别名 | [S1](06_PERFORMANCE_AND_TESTS.md#first) | 无完整逐列自动推荐 |
| UNK06 | 未知应用 | 展示候选结构 | L3 | Native | `M/service:232–248`、`F/mobile:440` | 已登记SQLite | 候选表列、诊断 | mobile_rpc:170、[S1](06_PERFORMANCE_AND_TESTS.md#first) | 每表抽128行 |
| UNK07 | 未知应用 | 手工字段映射 | L3 | Native+Manual | `M/custom_rules:176–393` | 受限JSON规则 | 投影及列来源 | mobile_rules_cases:104,133 | 最多3联表，嵌入64KiB |
| UNK08 | 未知应用 | 保存可复用模板 | L3 | Native+Manual | `M/custom_rules:504–517`、`M/store:26–29` | 模板和状态版本 | 案内修订 | mobile_rpc:170、[S1](06_PERFORMANCE_AND_TESTS.md#first) | 无全局模板目录 |
| UNK09 | 未知应用 | 定向重解析与回滚 | L3 | Native+Manual | `M/service:249–278`、`M/custom_rules:520–551` | 已登记源和规则 | 替换活动运行 | mobile_rules_cases:198、[S1](06_PERFORMANCE_AND_TESTS.md#first) | 需显式动作，单源一活动版 |
| UNK10 | 未知应用 | 未知对象与未解析字段 | L2 | Native | `M/observations:112–138`、`M/reconcile:423–448` | 已识别源 | raw_fields及错误 | mobile_apps:77 | 全未匹配者可能无队列 |
| UNK11 | 未知应用 | 模板预览与误连接控制 | L3 | Native | `M/custom_rules:394–484` | 主表和外键 | 孤儿、膨胀、缺列 | mobile_rules_cases:198 | 仅20行预览，完整检查仍受预算 |

<a id="group-fus"></a>

## FUS　证据融合

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| FUS01 | 证据融合 | 多手机同案 | L3 | Native+Manual | `M/context:51–110`、`M/reconcile:152–174` | 多设备树 | 隔离观察、可人工映射 | mobile_reconcile:100 | 依赖设备路径和身份 |
| FUS02 | 证据融合 | 手机与计算机联合 | L2 | Native+Import | `M/reconcile:291–334`、`D/timeline:13–30` | 手机、Desktop、电脑实体 | 同案视图及部分对账 | mobile_acceptance:375、timeline | 没有通用跨设备身份图 |
| FUS03 | 证据融合 | 原库与报告 | L3 | Native+Import | `M/reconcile:539–672` | 两侧来源 | 逐键逐字段差异、融合 | mobile_acceptance:485、[S10](02_MOBILE_FORENSICS.md#s10) | 经常需先确认命名空间 |
| FUS04 | 证据融合 | 多个工具导出导入 | L2 | Import+Manual | `M/exports:98–256` | 兼容导出文件 | 独立来源行 | mobile_reconcile:358、[S10](02_MOBILE_FORENSICS.md#s10) | 无多厂商真包证据 |
| FUS05 | 证据融合 | CSV/TSV回流 | L3 | Native+Import | `M/formats:80–145`、`M/exports:210–219` | 文本表 | 原行、列及额外值 | mobile_formats_cases:54、[S10](02_MOBILE_FORENSICS.md#s10) | 别名有限，需符合报告路径 |
| FUS06 | 证据融合 | Excel回流 | L3 | Native+Import | `M/formats:288–475`、`M/exports:185–205` | XLSX | 工作表、坐标、精度提示 | mobile_formats_cases:102、mobile_apps:139、[S10](02_MOBILE_FORENSICS.md#s10) | 不算公式，未见XLS |
| FUS07 | 证据融合 | 静态HTML回流 | L3 | Native+Import | `M/formats:485–635`、`M/exports:222–237` | HTML表及块 | 单元格、链接、行 | mobile_formats_cases:144、mobile_apps:139、[S10](02_MOBILE_FORENSICS.md#s10) | 不执行动态脚本 |
| FUS08 | 证据融合 | JSON/JSONL回流 | L3 | Native+Import | `M/exports:238–256` | 文档、行或容器 | 消息、原字段、指针 | mobile_apps:139、[S1](06_PERFORMANCE_AND_TESTS.md#first)、[S10](02_MOBILE_FORENSICS.md#s10) | 符合Desktop形态可能优先分派 |
| FUS09 | 证据融合 | SQLite报告 | L3 | Native+Import | `M/apps:97–105`、`M/exports:121–182` | 报告表及嵌入卡片 | 内容、标题等 | mobile_apps:112、[S10](02_MOBILE_FORENSICS.md#s10) | 列特征和日志过滤 |
| FUS10 | 证据融合 | 多源字段映射 | L3 | Native+Manual | `M/exports:98–143`、`M/custom_rules:337–393` | 别名或模板 | 规范值与源定位 | mobile_rules_cases:104 | 模板只适用SQLite |
| FUS11 | 证据融合 | 记录去重 | L3 | Native | `M/reconcile:61–76,383–422` | 来源、键、版本 | 合并组及独立来源数 | mobile_reconcile:57,135、[S10](02_MOBILE_FORENSICS.md#s10)、[S17](02_MOBILE_FORENSICS.md#s17) | 未登记的共同上游不可见。微信局部键与融合键类型口径不同 |
| FUS12 | 证据融合 | 消息版本识别 | L3 | Native | `M/reconcile:79–124,399–414` | 已提交历史和编辑时间 | commit或编辑分组 | mobile_reconcile:73、[S4](06_PERFORMANCE_AND_TESTS.md#first) | 无历史时不能还原全部改稿 |
| FUS13 | 证据融合 | 同名联系人消歧 | L2 | Native+Manual | `M/reconcile:152–174`、`M/chats:110–131` | 标识及作用域 | 隔离同名 | mobile_acceptance:510,599 | 无自动实体解析 |
| FUS14 | 证据融合 | 账号跨设备关联 | L2 | Native+Manual | `M/service:174–211`、`M/reconcile:152–205` | 身份确认 | 规范命名空间 | mobile_reconcile:100,119、[S10](02_MOBILE_FORENSICS.md#s10) | 不凭同名自动连接 |
| FUS15 | 证据融合 | 群成员与消息 | L2 | Native+Manual | `M/chats:107–153`、`M/custom_rules:401–484` | 群作者或显式外键 | 作者、关联行 | mobile_acceptance:128,599、[S17](02_MOBILE_FORENSICS.md#s17) | 不生成历史全体成员 |
| FUS16 | 证据融合 | 消息和附件 | L3 | Native | `M/observations:132–138`、`D/dependencies:160–220`、`D/dependencies:22–43,160–191` | 登记附件与引用 | 路径、URI、摘要 | mobile_reconcile:182、[S1](06_PERFORMANCE_AND_TESTS.md#first)、[S17](02_MOBILE_FORENSICS.md#s17) | 微信普通库可只有路径。合格报告指向同一文件可以另建关联 |
| FUS17 | 证据融合 | 原图与缩略图 | L2 | Native | `M/ios_harmony:99–116` | ZASSET和媒体 | 优先级媒体状态 | mobile_apps:208 | 路径与非空判断，无像素比对 |
| FUS18 | 证据融合 | 聊天与资金流水 | L2 | Native+Manual | `M/ledger:75–185`、`M/service:280–302` | 人工整理的账目 | 项目币种核算及凭证 | mobile_acceptance:628 | 需可靠交易键，非自动抽取 |
| FUS19 | 证据融合 | 系统与应用痕迹 | L2 | Native+Manual | `D/timeline:13–30`、`M/ios_harmony:171–182` | 启动、缓存、消息 | 旁证可分查 | mobile_acceptance:317 | 无自动因果链 |
| FUS20 | 证据融合 | 多源时间线 | L3 | Native | `D/timeline:51–145` | 预定时基实体 | 按秒纳秒稳定排序 | timeline、mobile_reconcile:587 | 不含所有mobile_observations |
| FUS21 | 证据融合 | 冲突检测 | L3 | Native | `M/reconcile:450–537` | 多侧候选 | 冲突和排除原因 | mobile_reconcile:152,219、[S16](02_MOBILE_FORENSICS.md#s16) | 受键和口径影响。单行内原列与对象差异未必进入跨来源冲突 |
| FUS22 | 证据融合 | 不同解析结果比较 | L3 | Native+Import | `M/reconcile:539–625` | 两个可比活动来源 | 差异摘要和详情 | mobile_reconcile:57 | 非同一源多版本引擎并排 |
| FUS23 | 证据融合 | 字段级来源 | L3 | Native | `M/reconcile:766–830` | 观察、字段、附件 | occurrences等八类 | mobile_acceptance:516、[S16](02_MOBILE_FORENSICS.md#s16) | 计算字段不一定有字节位置 |
| FUS24 | 证据融合 | 人工纠正及撤销 | L3 | Native+Manual | `M/service:174–211`、`M/store:288–341` | 目标ID和期望版 | 裁决、关联答案失效 | mobile_reconcile:627 | 需有效来源，非任意改写 |
| FUS25 | 证据融合 | 导出范围缺失诊断 | L2 | Native+Manual | `M/reconcile:48–58,423–448` | 范围元数据 | 缺失原因 | mobile_reconcile:73,135 | 测试直接供给范围，生产默认未知 |
| FUS26 | 证据融合 | 五路基准核算 | L3 | Native+Manual | `M/benchmark:1–150`、`M/service:304–320` | 人工真值和候选集 | 归因和差异 | mobile_reconcile:507–563 | 不能自行生成外部真值 |
| FUS27 | 证据融合 | EX-14默认数据 | L2 | Native+Mock | `M/benchmark:134–150`、`F/mobile:659–665` | 内置数据 | 演示分数 | mobile_rpc:210、UI | 不能作为商业产品实测 |

<a id="group-ui"></a>

## UI　检索与呈现

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| UI01 | 检索与呈现 | 全局快捷关键词查询 | L2 | Native | `F/desk:344–360`、`D/workspace:404–419`、`D/board:37–39` | 字面串 | 文件、带定位线索、题目 | UI、[S9](02_MOBILE_FORENSICS.md#s09) | 最多显示 16/8/12，未查全案正文 |
| UI02 | 检索与呈现 | 移动中文全文检索 | L3 | Native+Library | `F/mobile:232–245`、`M/service:83–130`、`M/lookup:11–102`、`M/store:203–276`、`M/store:99–114` | 单字、双字、长词 | 观察和融合命中 | [S5](06_PERFORMANCE_AND_TESTS.md#s05)、[S9](02_MOBILE_FORENSICS.md#s09)、mobile_rpc:94、[S16](02_MOBILE_FORENSICS.md#s16)、[S17](02_MOBILE_FORENSICS.md#s17) | 可命中未在摘要显示的原列。索引和裁决影响速度，无全案分词引擎 |
| UI03 | 检索与呈现 | 正则内容检索 | L0 | — | `F/analysis:169–185`、`D/entities:132–150`、`D/gate:29–42` | 正则表达式 | 无全局匹配 | 检 | 题目格式正则不能用于全文搜索 |
| UI04 | 检索与呈现 | 模糊检索 | L0 | — | `D/entities:132–150`、`M/service:83–130` | 拼写、相似串 | 无距离排序 | 检 | 子串和大小写处理不等于模糊 |
| UI05 | 检索与呈现 | 多条件组合 | L3 | Native | `F/mobile:232–245`、`M/service:83–130`、`F/analysis:169–185` | 会话、用户空间、发送者、正文、附件等 | 分页命中 | mobile_rpc:94、[S10](02_MOBILE_FORENSICS.md#s10) | 精确消息 ID 和部分条件需走 API |
| UI06 | 检索与呈现 | 时间范围 | L3 | Native | `F/timeline:23–98`、`D/timeline:95–145`、`M/service:83–130` | 起止时间和赛道 | 含端点的时间项或消息 | timeline:37–94 | 移动搜索表单没有同等起止输入 |
| UI07 | 检索与呈现 | 单文件哈希计算和附件按值查 | L3 | Native | `F/micro:59–82`、`D/engine:316–355`、`M/service:94–120` | URI、算法或附件 SHA-256 | 摘要、消息匹配 | microtools:16、mobile_rpc:94、[S17](02_MOBILE_FORENSICS.md#s17) | 限选定文件或附件关系 |
| UI08 | 检索与呈现 | 全案按哈希反查文件 | L0 | — | `F/desk:344–360`、`D/workspace:404–419` | 完整 SHA-256 | 没有专用反查 | [S9](02_MOBILE_FORENSICS.md#s09) | 普通搜索未命中两份同摘要文件 |
| UI09 | 检索与呈现 | 重复文件分组分析 | L0 | — | `D/workspace:326–419`、`M/reconcile:450–672` | 同案多个文件 | 无重复簇视图 | [S9](02_MOBILE_FORENSICS.md#s09) | 消息合并、缓存不等于文件去重 |
| UI10 | 检索与呈现 | 按会话还原聊天 | L3 | Native+Import | `F/mobile:175–190,232–275`、`M/service:83–130`、`M/reconcile:450–672` | 适配的来源与会话 | 消息、发送者、正文来源、冲突 | mobile_rpc:94、[S10](02_MOBILE_FORENSICS.md#s10)、[S16](02_MOBILE_FORENSICS.md#s16)、[S17](02_MOBILE_FORENSICS.md#s17) | 可含身份行、草稿或部分记录。未必按时序完整还原对话 |
| UI11 | 检索与呈现 | 人物线索和身份标签 | L2 | Native+Manual | `M/chats:13–85,107–155`、`F/mobile:250–275` | 联系人及身份观察 | 部分昵称、ID 和候选 | mobile_apps:87、[S11](08_SOURCE_INDEX.md#s11) | 无统一人物档案视图 |
| UI12 | 检索与呈现 | 社交关系图 | L0 | — | `M/observations:74–150`、`F/mobile:250–320` | 联系与群关系 | 无图形或网络分析 | 检 | 底层有局部关系 |
| UI13 | 检索与呈现 | 多源时间线视图 | L3 | Native | `F/timeline:23–98`、`D/timeline:12–145` | 有时钟映射的通用事实 | 时间排序、过滤与复算 | timeline:37–94、UI | 未统一纳入每条移动消息 |
| UI14 | 检索与呈现 | 地理位置地图 | L0 | — | `N/media:225–278`、`F/analysis:141–185` | 经纬度 | 可见部分元信息，无地图 | media:112、检 | 无轨迹聚合与离线瓦片 |
| UI15 | 检索与呈现 | 资金流水核算 | L3 | Native+Manual | `F/database:76–133`、`N/database:153–267`、`F/mobile:646–659`、`M/ledger:1–185` | 整数分、十进制、手填清单 | 合计及分项 | database:29–45,122、[S7](04_AGENT_ARCHITECTURE.md#s07) | SQL 可入门禁，移动账本未直接接通 |
| UI16 | 检索与呈现 | 图片搜索（名称、类型、人工） | L3 | Native+Manual | `F/workbench:325–348`、`D/workspace:404–419` | 文件名或图像类型 | 可选图片和预览 | UI、desktop_native:107 | 协查只收受支持小图 |
| UI17 | 检索与呈现 | 图片内容与相似图搜索 | L0 | — | `F/workbench:325–348`、`N/raster:1–215` | 参考图或语义 | 无内容相似结果 | 检 | 网格只做单图分析 |
| UI18 | 检索与呈现 | OCR | L0 | — | `D/tool_hub:19–45`、`D/collaboration:67–118` | 图像 | 无自动文字识别 | 检、[S6](03_TOOLCHAIN.md#s06) | 人工看图可用 |
| UI19 | 检索与呈现 | 音频转文字 | L0 | — | `F/spectrogram:15–140`、`A/ai_forensics:284–337` | 音频 | 无转写 | 检 | 波形、能量、频谱是独立功能 |
| UI20 | 检索与呈现 | 附件预览 | L2 | Native+Manual | `F/mobile:250–318,599–618`、`F/workbench:69–95`、`F/viewer:141–175` | 已映射附件 URI | 可经文件视图查阅 | desktop_native:107、UI | 消息页主要显示附件描述，缺通用播放和一键内联预览 |
| UI21 | 检索与呈现 | SQLite 表查看器 | L3 | Native+Library | `F/database:20–70`、`N/database:72–119`、`R/sqlite:125–239` | 合格库、表、行偏移 | 每页至多 40 行 | desktop_native:107、database:77–94、[S13](05_DATA_MODEL.md#s13) | 伴随文件、列授权、BLOB 占位 |
| UI22 | 检索与呈现 | Hex 与文本窗口 | L3 | Native | `F/viewer:28–64,141–175`、`R/lib:145–199,323–341` | 偏移或行号 | 字节窗口、解码、跳转 | viewer:8、desktop_native:97 | 行定位限前 64 MiB，文件窗口 4–64 KiB |
| UI23 | 检索与呈现 | 原始证据定位 | L2 | Native+Manual | `F/answers:8–28`、`F/mobile:599–618`、`D/evidence:1–99`、`R/lib:145–199` | URI 和位置 | 文件、表行、Hex 或赛道 | [S7](04_AGENT_ARCHITECTURE.md#s07)、desktop_native:97 | 不保证核对行存在、主键、WAL 版本或字段 |
| UI24 | 检索与呈现 | 证据标记 | L3 | Native+Manual | `F/desk:339–343,432–441`、`D/board:28–45` | 引用、标签、题号 | 线索与定位 | service:102、UI | 限定长度和内容，非不可变证据版本 |
| UI25 | 检索与呈现 | 人工备注与复核 | L3 | Native+Manual | `F/workbench:375–388`、`D/board:46–80` | 复核状态、说明 | 持久队列与事件 | service:109、[S8](05_DATA_MODEL.md#s08) | 有字段限制 |
| UI26 | 检索与呈现 | 案件报告与历史 | L3 | Native | `F/answers:209–293`、`F/desk:366–369`、`D/reports:16–183` | 当前答案、位置、格式 | 预览、导出、提交版本 | projects:148–226、[S7](04_AGENT_ARCHITECTURE.md#s07)、[S8](05_DATA_MODEL.md#s08) | 以题目为中心，非全量取证报告 |
| UI27 | 检索与呈现 | 多题证据复用 | L3 | Native+Manual | `F/desk:422–441`、`F/answers:150–194`、`D/questions:128–210` | 已有线索、来源或证明 | 多题各自绑定 | UI、[S8](05_DATA_MODEL.md#s08) | 需手工指派，来源变更需复核 |
| UI28 | 检索与呈现 | 赛道实体检索与详情 | L3 | Native | `F/analysis:169–185,334–369`、`D/entities:132–166` | 赛道、类型、URI、字面串 | 摘要和分段 JSON | entity_detail:45,84、[S11](08_SOURCE_INDEX.md#s11) | 匹配实体 JSON 和路径，手机完整观察另查 |
| UI29 | 检索与呈现 | 删除残留按钮 | L2 | Native | `F/database:101–105`、`A/mobile:163–172`、`F/mobile:188–195` | 当前数据库 URI | 已索引 residual 摘要 | [S3](02_MOBILE_FORENSICS.md#s03)、[S11](08_SOURCE_INDEX.md#s11) | 跳转过滤，最多 3 条样例，不能启动恢复 |
| UI30 | 检索与呈现 | WAV 频谱和本地只读窗口 | L3 | Native | `F/viewer:95–109`、`F/spectrogram:15–340`、`R/lib:145–199` | 支持的 WAV | 频谱、选区与字节联动 | spectrogram:16,26,34、UI | 受编码、采样及窗口限制 |
| UI31 | 检索与呈现 | 常用文本编码与时钟转换 | L3 | Native | `F/micro:5–15,59–82`、`D/microtools:107–162` | 短文本、显式时基和时区 | 编码或时间值 | microtools:24–34 | 非批量自动识别 |
| UI32 | 检索与呈现 | 嵌套签名与手选范围导出 | L3 | Native+Manual | `F/micro:25–50`、`D/microtools:162–210` | 已登记文件、偏移长度 | 候选与派生件 | microtools:61 | 扫描 64 MiB，64 命中，切片至多 256 MiB |
| UI33 | 检索与呈现 | 短向量本地核验 | L3 | Native+Manual | `F/micro:5–15`、`D/microtools:215–251`、`N/vectors:1–177` | 人工给出的测试向量 | 一次性计算值 | microtools:42 | 仅短测试，未连接检材处理 |
| UI34 | 检索与呈现 | 图像缩放与预览 | L3 | Native+Library | `F/viewer:141–175,250–299`、`R/lib:145–199` | JPEG、PNG、GIF、BMP | 本机原图显示 | desktop_native:107、UI | 整图读取，≤32 MiB |
| UI35 | 检索与呈现 | 统一人物画像 | L0 | — | `M/reconcile:152–205`、`F/mobile:232–275` | 多源联系人或账号 | 无主体档案与画像页 | 检 | 单条身份标签与会话筛选见 UI11 |
| UI36 | 检索与呈现 | 全案正文联合检索 | L0 | — | `F/desk:344–360`、`D/entities:132–150`、`M/service:83–130` | 跨原文件、实体、观察、报告的关键词 | 无统一结果面 | [S9](02_MOBILE_FORENSICS.md#s09)、检 | 不同入口索引和匹配范围不同 |

<a id="group-ag"></a>

## AG　Agent 与协作

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| AG01 | Agent 与协作 | 外部宿主会话配置 | L3 | Native+Manual | `D/agents:51–134`、`F/terminal:7–19` | 宿主名及案件 | 配置、引导和本案命令 | agents:90 | 四类命令能跑，未启模型 |
| AG02 | Agent 与协作 | 本地竞赛技能读取 | L3 | Native | `D/agents:51–91` | 技能 ID | 说明分页和副本 | skills:21 | 9 份技能说明，无插件执行入口 |
| AG03 | Agent 与协作 | CLI 全量参数路由 | L3 | Native | `D/cli:22–137`、`D/commands:9–93` | 组、动词、选项 | 四段结果 | agents:22、[S7](04_AGENT_ARCHITECTURE.md#s07) | 78 项语法覆盖，受连接授权约束 |
| AG04 | Agent 与协作 | MCP 发现与调用 | L3 | Native | `D/mcp:15–195` | stdio JSON-RPC | 23 或 22 个 Schema | agents:66、[S7](04_AGENT_ARCHITECTURE.md#s07) | 63 或 58 动作，见 AG05 |
| AG05 | Agent 与协作 | MCP 仿真控制 | L1 | Native | `D/mcp:24–37,99–110` | fdock_vm control | 参数错误 | [S7](04_AGENT_ARCHITECTURE.md#s07) | action 冲突，未到处理函数 |
| AG06 | Agent 与协作 | 本案桌面终端 | L3 | Native | `F/terminal:21–165`、`D/agents:136–188` | 带引号命令、当前文件 | 校验后 RPC、下一页 | terminal:29、UI | 62 种方法，历史 40 条 |
| AG07 | Agent 与协作 | 自主检材发现与选源 | L2 | Native+Manual | `D/service:69–79,93–96`、`D/engine:680–715` | 案件已登记节点或回流箱 | 清单、状态、自动回流 | demo:52、projects:293 | 需调用方判断选源，无自治搜集器 |
| AG08 | Agent 与协作 | 读取分析结果和时间线 | L3 | Native | `D/service:76–88`、`D/entities:132–217` | 检索条件及游标 | 索引、移动观察、详情 | demo:52、mobile_rpc:94 | 长项分页，受索引覆盖影响 |
| AG09 | Agent 与协作 | Agent 查询数据库 | L3 | Native+Library | `D/service:89–91`、`N/database:173–267` | URI、表或受限 SQL | 结构、受限结果、金额 | database:45,94,122、demo:52 | 伴随文件与投影受限，无任意页通道 |
| AG10 | Agent 与协作 | Agent 定位原证据 | L3 | Native | `D/collaboration:14–47` | URI、偏移、行、表 | FOCUS_ARTIFACT | questions:176、agents:66 | 桌面跟随可关闭 |
| AG11 | Agent 与协作 | 识别失败与覆盖不全 | L2 | Native+Manual | `D/service:70–82`、`M/service:66–129` | 任务、警告和来源 | 状态、partial、复核队列 | [S2](06_PERFORMANCE_AND_TESTS.md#first)、[S3](02_MOBILE_FORENSICS.md#s03)、[S14](02_MOBILE_FORENSICS.md#s14)、[S16](02_MOBILE_FORENSICS.md#s16) | 成功态和来源 partial 不能替代逐行未知队列及明细 |
| AG12 | Agent 与协作 | 多任务领取与状态流转 | L3 | Native+Manual | `D/agents:190–214` | 宿主、题号、来源 | 持久任务与事件 | agents:140、questions:210 | 需要外部消费者 |
| AG13 | Agent 与协作 | 自治计划和任务分配 | L0 | — | `D/agents:90–134,190–214` | 题集 | 无自主执行器 | 代码 | 未见守护进程调用模型 |
| AG14 | Agent 与协作 | Agent 失联续接和租约 | L0 | — | `D/agents:201–214` | 中断会话 | 无自动接管 | 代码 | 普通作业重试见 PER07 |
| AG15 | Agent 与协作 | 切换解析器 | L2 | Native+Manual | `M/service:221–279`、`A/__init__:9–90` | 表模板和预期版本 | 应用或回滚 | mobile_rpc:170 | 没有任意解析器选择器 |
| AG16 | Agent 与协作 | 比较工具和来源 | L2 | Native+Import | `M/service:1–320` | 已导出来源或人工五路数据 | 差异与基准 | mobile_rpc:94,210 | 不能从 MCP 启动外部软件 |
| AG17 | Agent 与协作 | 人工识图协查 | L3 | Native+Manual | `D/collaboration:49–117`、`D/commands:63–88` | 问题及1至4图 | 待办、回复和主图线索 | agents:53、questions:150,188 | 单题一次，非通用无图协查 |
| AG18 | Agent 与协作 | 接收更正与撤销 | L3 | Native+Manual | `M/service:174–211`、`D/board:46–80` | 目标、原因、状态版 | 裁决、复核及事件 | mobile_rpc:94 | 写操作本身不证明真人核对 |
| AG19 | Agent 与协作 | 共享线索及未解决项 | L3 | Native+Manual | `D/board:25–80`、`D/agents:190–214` | 文本、URI、题号 | 黑板、复核、任务 | demo:52、questions:210 | 可删除，手动跟踪 |
| AG20 | Agent 与协作 | 黑板任意文本保真 | L2 | Native | `D/board:9–36` | 合成键值文本 | 部分拒绝 | 代码、[S8](05_DATA_MODEL.md#s08) | 提交版有模式限制。工作区版 L3，见工作区差异 |
| AG21 | Agent 与协作 | MCP 等待取消和超时 | L3 | Native | `D/mcp:120–195`、`D/commands:63–88` | 请求 ID、超时 | 停止等待或后续查询 | agents:53,66、代码 | 最多6项，会保留底层待办 |
| AG22 | Agent 与协作 | 跨轮模型记忆与上下文容量 | U | Manual | `D/agents:90–134`、`D/protocol:23–88` | 外部模型会话 | 协议只限本地帧 | 代码 | 未运行宿主推理，窗口由宿主决定 |
| AG23 | Agent 与协作 | 完整案件自动解题 | L2 | Mock+Manual | `T/test_demo:52–189`、`D/questions:14–22` | 演示题、预置操作路径 | 八题与报告 | demo:52 | 脚本替代策略，人工识图由期望值代入 |

<a id="group-ans"></a>

## ANS　题目、答案与报告

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| ANS01 | 题目、答案与报告 | 题单导入和赛道判断 | L3 | Native | `D/questions:14–129` | 分行文本、可选标签 | 题号、约束、状态 | questions:28 | 关键词或人工，单批64题且限字节 |
| ANS02 | 题目、答案与报告 | 题干约束提取 | L3 | Native | `D/questions:32–79` | 指定格式、哈希、时间、金额 | 不可覆盖规则 | questions:129,247 | 仅匹配既定句式 |
| ANS03 | 题目、答案与报告 | 切片与精确复算 | L3 | Native | `D/gate:44–116` | 摘要类型、位置、时间、金额 | 精确值或后台任务 | demo:52、digest_jobs:50 | 输入与单位须先核对 |
| ANS04 | 题目、答案与报告 | 格式与数值门禁 | L3 | Native | `D/gate:29–42,117–181`、`D/questions:131–164` | 规则、候选值和凭证 | accepted、问题、期望 | questions:228,247 | 有约束部分才可复算 |
| ANS05 | 题目、答案与报告 | 自由文本事实正确性 | L0 | — | `D/gate:117–181`、`D/evidence:6–23` | 无约束文本和行号 | 仅形式通过 | [S7](04_AGENT_ARCHITECTURE.md#s07) | 互斥答案均通过，行号可越过行数 |
| ANS06 | 题目、答案与报告 | 移动账本直接绑定资金题 | L0 | — | `M/service:280–302`、`D/gate:152–165` | 移动凭证 | 查询失败 | [S7](04_AGENT_ARCHITECTURE.md#s07) | 凭证域与核算语义不同 |
| ANS07 | 题目、答案与报告 | 证据快照和答案版本 | L3 | Native | `D/questions:165–210`、`D/evidence:24–99` | URI、实体、位置、方法 | 当前指针和历史 | questions:41,53,84,101 | 方法不重放，辅助输入依白名单 |
| ANS08 | 题目、答案与报告 | 移动题定向过期 | L3 | Native | `M/invalidation:11–137` | 绑定来源、裁决和模板变更 | STALE 与重新提交 | mobile_reconcile:593,627、mobile_acceptance:583、[S15](05_DATA_MODEL.md#s15) | 依赖实际引用范围。重算失败且旧输入未替换的例外见 DAT18 |
| ANS09 | 题目、答案与报告 | 解题报告和机评导出 | L3 | Native | `D/reports:43–182` | 当前提交 | MD、CSV、TXT、JSON | demo:52、questions:270、[S7](04_AGENT_ARCHITECTURE.md#s07) | 未答可空，CSV 部分转义 |
| ANS10 | 题目、答案与报告 | 案件摘要归档 | L3 | Native | `D/case_package:39–97` | 指定案件 | 索引 ZIP、审计和校验清单 | projects:148,179,216,226 | 非完备可恢复案件，过期时可只留历史 |
| ANS11 | 题目、答案与报告 | 跨题证据复用 | L3 | Native+Manual | `D/evidence:80–99`、`D/questions:165–210` | 同案 URI、实体、题号 | 多题分开引用 | demo:52、questions:210 | 没有题间自动依赖推导 |

<a id="group-tool"></a>

## TOOL　工具与回流

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| TOOL01 | 工具与回流 | 内置入口和外部工具盘点 | L3 | Native | `D/builtins:18–74`、`D/tool_hub:19–60` | 分类 | 24内置及43外部项 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:38、[S11](08_SOURCE_INDEX.md#s11) | 导航条数不等于解析器数量 |
| TOOL02 | 工具与回流 | 本案与全局绑定及探测 | L3 | Native+CLI | `D/tool_hub:67–212` | 可执行项 | 路径与状态 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:392 | 版本首行和同路径缓存 |
| TOOL03 | 工具与回流 | 受控元数据执行和溯源 | L3 | Native+CLI | `D/tool_hub:214–316` | 已登记单件 | 派生JSON | [S6](03_TOOLCHAIN.md#s06)、tool_hub:350 | 只限八个模板，未配伴随文件 |
| TOOL04 | 工具与回流 | GUI独立副本和交接单 | L3 | Native+Manual | `D/tool_hub:318–358` | 登记文件 | 副本和清单 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:50 | 准备无需可用软件，不注册为通用节点 |
| TOOL05 | 工具与回流 | 已绑定GUI唤起与回执 | L2 | Native+GUI+Manual | `D/tools:85–104`、`D/tool_hub:359–372` | 程序与副本 | 启动状态 | tool_hub:83,103 | 仅替身验证，不能证明会话结论 |
| TOOL06 | 工具与回流 | 回流箱检测和纳管 | L3 | Native+Import | `D/engine:680–715` | 稳定文件 | 新来源和任务 | projects:275–330 | 仅约定目录，部分临时文件跳过 |
| TOOL07 | 工具与回流 | 外部产物自动绑定上游与版本 | L0 | — | `D/engine:680–715`、`M/context:98–110` | 交接单与导出物 | 无自动配对 | [S6](03_TOOLCHAIN.md#s06)、代码 | 需手工补来源 |
| TOOL08 | 工具与回流 | 模板结果自动语义解析 | L0 | — | `D/tool_hub:310–316` | 模板JSON | 仅登记 | [S6](03_TOOLCHAIN.md#s06) | 7份结果均无对应分析文档 |
| TOOL09 | 工具与回流 | 差分与VMX计划 | L3 | Native | `D/simulation:30–119` | 五类磁盘 | JSON和VMX | tool_hub:280,327 | 只生成计划 |
| TOOL10 | 工具与回流 | 仿真状态、锁和预演快照 | L2 | Native+Mock | `D/simulation:124–161` | 控制动作 | 元数据 | tool_hub:280 | 12个预演快照，不操作虚拟机 |
| TOOL11 | 工具与回流 | 实际创建差分盘并启动系统 | L0 | — | `D/simulation:51–101,124–161` | 磁盘 | 未见 | 代码 | 仅预演 |
| TOOL12 | 工具与回流 | 已注册项的真实跨平台联调 | U | Manual | `D/tool_hub:84–141` | Intel Mac与跨平台软件 | 未验证 | [S6](03_TOOLCHAIN.md#s06)仅ARM | 本机切片未验证跨机兼容 |

<a id="group-ext"></a>

## EXT　外部 CLI

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| EXT01 | 外部 CLI | The Sleuth Kit · tsk 分区 | L3 | CLI | `D/tools:16–22,48` | RAW、EWF 副本 | mmls 分区与字节长度 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:226 | 仅 mmls 有模板，未测 EWF |
| EXT02 | 外部 CLI | TSK · tsk-fls 文件目录 | L3 | CLI | `D/tool_hub:267–291`、`D/tools:49` | RAW 已验分区 | fls 逐分区活动目录清单 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:183 | 前16卷，每卷64 KiB，未接通文件提取 |
| EXT03 | 外部 CLI | libewf · ewfmount 注册项 | L2 | CLI | `D/tools:16–18,45` | 单个 EWF 副本 | ewfinfo 媒体元数据 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:226 | 非挂载，未联动其余分段，正例 U |
| EXT04 | 外部 CLI | QEMU · qemu-img | L3 | CLI | `D/tools:19,46` | RAW/QCOW2/VHD/VHDX/VMDK | info 的 JSON 文本行 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:226 | 仅实测 RAW，无逻辑块映射 |
| EXT05 | 外部 CLI | 7-Zip · 7zz/7z | L3 | CLI | `D/tools:21,50` | ZIP/APK/TAR/RAR/7z/gzip | 技术目录列表 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:38 | 外部模板只列目录 |
| EXT06 | 外部 CLI | capinfos | L3 | CLI | `D/tools:20,65` | PCAP/PCAPNG | 包数与持续时间 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:175 | 仅两个统计指标 |
| EXT07 | 外部 CLI | TShark | L3 | CLI | `D/tools:20,66–67` | PCAP/PCAPNG | 离线协议层级统计 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:38 | 没有任意过滤语法或全包导出 |
| EXT08 | 外部 CLI | ExifTool | L3 | CLI | `D/tools:22,56–57` | JPEG/PNG/TIFF/GIF/BMP/PDF | 限定型号、原始日期、GPS 的 JSON 文本行 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:38 | 原件有值才出现，未取全标签 |
| EXT09 | 外部 CLI | qemu-nbd 块设备适配 | L1 | CLI | `D/tools:47` | 仅版本 | 状态 | [S6](03_TOOLCHAIN.md#s06)、service:118 | 无映射动作 |
| EXT10 | 外部 CLI | MemProcFS 内存分析 | L1 | CLI | `D/tools:51` | 仅探测 | 状态 | service:118 | 未见内存挂载或专用回流 |
| EXT11 | 外部 CLI | Volatility 3 内存分析 | L1 | CLI | `D/tools:52` | 仅探测 | 状态 | service:118 | 无取证插件执行器 |
| EXT12 | 外部 CLI | YARA 规则扫描 | L1 | CLI | `D/tools:53` | 仅探测 | 状态 | service:118 | 无规则运行入口 |
| EXT13 | 外部 CLI | binwalk 嵌套分析 | L1 | CLI | `D/tool_hub:20–30` | 仅探测 | 状态 | tool_hub:38 | 外部程序未接入分析 |
| EXT14 | 外部 CLI | ADB 设备桥 | L1 | CLI | `D/tools:58` | 仅版本 | 状态 | [S6](03_TOOLCHAIN.md#s06)、service:118 | 未接设备采集 |
| EXT15 | 外部 CLI | JADX 命令行 | L1 | CLI | `D/tools:54` | 仅版本 | 状态 | [S6](03_TOOLCHAIN.md#s06)、service:118 | 无自动反编译 |
| EXT16 | 外部 CLI | Apktool | L1 | CLI | `D/tools:55` | 仅探测 | 状态 | service:118 | 无解包命令模板 |
| EXT17 | 外部 CLI | SQLCipher | L1 | CLI | `D/tools:59` | 仅探测 | 状态 | service:118 | 无数据库解析接线 |
| EXT18 | 外部 CLI | Dislocker | L1 | CLI | `D/tools:60` | 仅探测 | 状态 | service:118 | 无介质处理模板 |
| EXT19 | 外部 CLI | VeraCrypt 命令行 | L1 | CLI | `D/tools:61` | 仅探测 | 状态 | service:118 | 无容器打开模板 |
| EXT20 | 外部 CLI | Hashcat 状态登记 | L1 | CLI | `D/tools:62` | 仅清单 | 状态 | service:118 | 无取证运行模板 |
| EXT21 | 外部 CLI | John 状态登记 | L1 | CLI | `D/tools:63` | 仅清单 | 状态 | service:118 | 无取证运行模板 |
| EXT22 | 外部 CLI | DuckDB | L1 | CLI | `D/tools:64` | 仅探测 | 状态 | service:118 | 无 DuckDB 数据接线 |
| EXT23 | 外部 CLI | Zeek | L1 | CLI | `D/tools:68` | 仅探测 | 状态 | service:118 | 无自动生成或读取其专属日志 |
| EXT24 | 外部 CLI | qemu-system-x86_64 | L1 | CLI | `D/tools:69`、`D/simulation:51–66` | 版本与计划引用 | 状态和计划路径 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:280 | 不执行虚拟机 |
| EXT25 | 外部 CLI | tmux | L1 | CLI | `D/tools:70` | 仅版本 | 状态 | [S6](03_TOOLCHAIN.md#s06)、service:118 | 未接管终端会话 |
| EXT26 | 外部 CLI | 容器引擎 Docker / Lima / OrbStack | L1 | CLI | `D/tools:71` | 仅版本 | 首个匹配状态 | [S6](03_TOOLCHAIN.md#s06)、service:118 | 未运行容器，未测守护端 |

<a id="group-gui"></a>

## GUI　外部桌面

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| GUI01 | 外部桌面 | WinHex / X-Ways Forensics | L2 | GUI+Manual | `D/tool_hub:32,318–372` | 登记文件 | 副本与交接单 | tool_hub:50,83 | 共用 winhex，含 WinHex64 |
| GUI02 | 外部桌面 | R-Studio 数据恢复 | L2 | GUI+Manual | `D/tool_hub:33,318–372` | 登记文件 | 副本与交接单 | tool_hub:50,83 | 名称含 RStudio64/RStudio，未验证产品身份和恢复结果 |
| GUI03 | 外部桌面 | LibreOffice / Microsoft Word / Excel | L2 | GUI+Manual | `D/tool_hub:34,318–372` | 登记文档等 | 副本与交接单 | tool_hub:83,103 | soffice 名称不足以证明办公套件可启动 |
| GUI04 | 外部桌面 | 夜神 Nox / 雷电 LDPlayer | L2 | GUI+Manual | `D/tool_hub:35,58,318–372` | APK | 副本与交接单 | tool_hub:83,103 | 含 NoxAppPlayer、dnplayer，未实机运行 |
| GUI05 | 外部桌面 | Navicat / SQLite Expert / DB Browser for SQLite | L2 | GUI+Manual | `D/tool_hub:36,59,318–372` | SQLite | 单文件副本与交接单 | tool_hub:83,103 | 无随行 WAL 和专项回传 |
| GUI06 | 外部桌面 | FQLite | L2 | GUI+Manual | `D/tool_hub:37,59,318–372` | SQLite | 单文件副本与交接单 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:83 | 未比对 WAL 或恢复候选 |
| GUI07 | 外部桌面 | DBeaver | L2 | GUI+Manual | `D/tool_hub:38,59,318–372` | SQLite | 单文件副本与交接单 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:103 | 无驱动兼容性证据 |
| GUI08 | 外部桌面 | IDA Pro / x64dbg / CFF Explorer | L2 | GUI+Manual | `D/tool_hub:39,84–96,318–372` | 登记文件 | 副本与交接单 | tool_hub:83,103 | 无分析工程回读 |
| GUI09 | 外部桌面 | JADX GUI | L2 | GUI+Manual | `D/tool_hub:40,60,84–96` | APK/DEX | 副本与交接单 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:83 | PATH 入口经解析与原路径不相等，自动探测未接受 |
| GUI10 | 外部桌面 | VeraCrypt / Passware Kit | L1 | GUI+Manual | `D/tool_hub:41,169,326–327` | 复核请求 | 仅复核提示 | tool_hub:38、代码 | review 分支直接返回 |
| GUI11 | 外部桌面 | Wireshark GUI | L2 | GUI+Manual | `D/tool_hub:42,58,318–372` | PCAP/PCAPNG | 副本与交接单 | [S6](03_TOOLCHAIN.md#s06)、tool_hub:50 | 与 TShark 版本不同，未核交互结果 |
| GUI12 | 外部桌面 | Audacity / Sonic Visualiser / SavvyCAN | L2 | GUI+Manual | `D/tool_hub:43,318–372` | 登记文件 | 副本与交接单 | tool_hub:83,103 | 无音频或 CAN 结果协议 |
| GUI13 | 外部桌面 | VMware Fusion / Workstation | L1 | GUI+Manual | `D/tool_hub:44,322–323`、`D/simulation:30–102` | 磁盘与预演配置 | 跳转仿真预演 | tool_hub:121,280 | 不实际启动或创建快照 |

<a id="group-hst"></a>

## HST　Agent 宿主

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| HST01 | Agent 宿主 | Codex 案件桥 | L2 | CLI+Manual | `D/tools:72`、`D/agents:64–134` | 案件配置 | 包装器与 MCP 配置 | agents:91、[S6](03_TOOLCHAIN.md#s06) | 未用真实模型执行 |
| HST02 | Agent 宿主 | Claude Code 案件桥 | L2 | CLI+Manual | `D/tools:73`、`D/agents:64–134` | 案件配置 | 包装器与 MCP 配置 | agents:91、[S6](03_TOOLCHAIN.md#s06) | 未用真实模型执行 |
| HST03 | Agent 宿主 | OpenCode 案件桥 | L2 | CLI+Manual | `D/tools:74`、`D/agents:64–134` | 案件配置 | 包装器与 MCP 配置 | agents:91 | 未见宿主 |
| HST04 | Agent 宿主 | Pi 案件桥 | L2 | CLI+Manual | `D/tools:75`、`D/agents:64–134` | 案件配置 | 包装器与 MCP 配置 | agents:91 | 未见宿主 |

<a id="group-aux"></a>

## AUX　关联工具与库

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| AUX01 | 关联工具与库 | libarchive / bsdtar 接入 | L0 | — | `A/__init__:61–70`、`N/archives:303–341` | 常见归档 | 无该库接口 | [S6](03_TOOLCHAIN.md#s06)、代码 | 仓内直接用标准库 |
| AUX02 | 关联工具与库 | SQLite 运行库 | L3 | Library | `N/database:88–144`、`R/sqlite:18–19` | 已登记 SQLite | 表格和聚合 | [S6](03_TOOLCHAIN.md#s06)、database:17、Rust | Python 与系统版本不同 |
| AUX03 | 关联工具与库 | sqlite3 独立命令 | L0 | — | `D/tools:44–76`、`R/sqlite:18–19` | 命令行数据库 | 无产品模板 | [S6](03_TOOLCHAIN.md#s06)、代码 | 使用库与 FFI |
| AUX04 | 关联工具与库 | sqlite4n6 | L0 | — | `D/tool_hub:19–45`、`M/pages:395` | 数据库恢复复核 | 无专用适配 | [S6](03_TOOLCHAIN.md#s06)、代码 | 无专属回流 |
| AUX05 | 关联工具与库 | ALEAPP | L0 | — | `D/tool_hub:19–45`、`M/apps:17–60` | Android 交叉核验 | 无专用适配 | [S6](03_TOOLCHAIN.md#s06)、代码 | 仅计划候选 |
| AUX06 | 关联工具与库 | iLEAPP | L0 | — | `D/tool_hub:19–45`、`M/apps:17–60` | iOS 交叉核验 | 无专用适配 | [S6](03_TOOLCHAIN.md#s06)、代码 | 仅计划候选 |
| AUX07 | 关联工具与库 | FFmpeg / ffprobe | L0 | — | `D/tools:44–76`、`A/ai_forensics:332–336` | 音视频转码或探测 | 无模板 | [S6](03_TOOLCHAIN.md#s06)、代码 | 本机存在，应用未调用 |
| AUX08 | 关联工具与库 | Tesseract | L0 | — | `D/tools:44–76`、`D/collaboration:67–88` | 图像 OCR | 无自动结果 | [S6](03_TOOLCHAIN.md#s06)、代码 | 无语言包及识别试验 |
| AUX09 | 关联工具与库 | macOS Vision | L0 | — | `S/build_native:68–72`、`D/collaboration:67–88` | 图像识别 | 无接线 | [S6](03_TOOLCHAIN.md#s06)、代码 | 仅查框架清单 |
| AUX10 | 关联工具与库 | Ollama / vLLM 模型端点调用 | L1 | Manual | `D/settings:10–43`、`F/tools:260–295` | 端点、模型名 | 持久设置 | projects:124、代码 | 未见调用推理服务 |

<a id="group-vnd"></a>

## VND　商业产品专项

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| VND01 | 商业产品专项 | 弘连火眼 MT410 / MT410D | L0 | — | `D/tool_hub:19–45`、`M/exports:98–256` | 手机报告、会话与图像 | 无厂商专属适配 | 代码、Gap:35 | 无产品构建及原包核验 |
| VND02 | 商业产品专项 | 弘连云跃 YY920 / YY920M | L0 | — | `D/tool_hub:19–45`、`M/exports:98–256` | 联合分析、时间及资金 | 无厂商专属适配 | 代码、Gap:36 | 无产品构建及原包核验 |
| VND03 | 商业产品专项 | 手机大师 | L0 | — | `D/tool_hub:19–45`、`M/exports:98–256` | 应用与恢复结果 | 无厂商专属适配 | 代码、Gap:37 | 无产品构建及原包核验 |
| VND04 | 商业产品专项 | 手机神探 | L0 | — | `D/tool_hub:19–45`、`M/exports:98–256` | 备份与小众应用 | 无厂商专属适配 | 代码、Gap:37 | 无产品构建及原包核验 |
| VND05 | 商业产品专项 | 取证大师 | L0 | — | `D/tool_hub:19–45`、`M/exports:98–256` | 产品报告 | 无厂商专属适配 | 代码、Gap:412 | 无产品构建及原包核验 |
| VND06 | 商业产品专项 | 超级取证大师 | L0 | — | `D/tool_hub:19–45`、`M/exports:98–256` | 混合材料与嵌套报告 | 无厂商专属适配 | 代码、Gap:38 | 无产品构建及原包核验 |
| VND07 | 商业产品专项 | 盘古石手机取证 | L0 | — | `D/tool_hub:19–45`、`M/exports:98–256` | 系统与应用痕迹 | 无厂商专属适配 | 代码、Gap:39 | 无产品构建及原包核验 |
| VND08 | 商业产品专项 | AFA9500 / 极光 | L0 | — | `D/tool_hub:19–45`、`M/exports:98–256` | 恢复与媒体报告 | 无厂商专属适配 | 代码、Gap:40 | 无产品构建及原包核验 |
| VND09 | 商业产品专项 | SPF Pro | L0 | — | `D/tool_hub:19–45`、`M/exports:98–256` | 聊天与媒体导出 | 无厂商专属适配 | 代码、Gap:41 | 无产品构建及原包核验 |
| VND10 | 商业产品专项 | Magnet AXIOM / Examine | L0 | — | `D/tool_hub:19–45`、`M/exports:98–256` | 手机报告及字段映射 | 无厂商专属适配 | 代码、Gap:42 | 无产品构建及原包核验 |
| VND11 | 商业产品专项 | Magnet Dynamic App Finder / Custom Artifact Generator | L0 | — | `D/tool_hub:19–45`、`M/exports:98–256` | 候选库与模板 | 无厂商专属适配 | 代码、Gap:420–421 | 无产品构建及原包核验 |
| VND12 | 商业产品专项 | Cellebrite | L0 | — | `D/tool_hub:19–45`、`M/exports:98–256` | 移动报告与索引 | 无厂商专属适配 | 代码、Gap:43 | 无产品构建及原包核验 |

<a id="group-dat"></a>

## DAT　数据模型与保真

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| DAT01 | 数据模型与保真 | 案件节点及代际撤换 | L3 | Native | `D/workspace:320–403` | 路径、大小、SHA、stamp | 当前与历史节点 | [S8](05_DATA_MODEL.md#s08)、service:74 | 旧节点不保存原有字节 |
| DAT02 | 数据模型与保真 | 事务派生及单据 | L3 | Native | `D/workspace:153–195,420–482` | 源节点与写入函数 | 产物、父子链及旁证 | archive_ingest:119,142,166 | 未做掉电与跨文件系统实测 |
| DAT03 | 数据模型与保真 | 实体和时间项原子替换 | L3 | Native+Library | `D/entities:71–132`、`D/timeline:75–93` | 源和事实集 | 当前索引、时间项 | entity_detail:45,73、timeline:37,80 | 同URI不保留全部旧实体 |
| DAT04 | 数据模型与保真 | 版本化移动观察与明细 | L3 | Native+Library | `M/store:14–201`、`M/observations:74–146` | 来源、观察、字段、关系 | 运行及索引 | mobile_wal:577,617、[S8](05_DATA_MODEL.md#s08)、[S15](05_DATA_MODEL.md#s15) | active 还要联查输入当前性 |
| DAT05 | 数据模型与保真 | 审计摘要链及事件轮询 | L3 | Native | `D/workspace:249–318` | 业务事件 | 哈希链、gap及分页 | projects:216、[S8](05_DATA_MODEL.md#s08) | 只保留最近约万条事件载荷 |
| DAT06 | 数据模型与保真 | 所有操作与操作者完整重放 | L0 | — | `D/workspace:249–318`、`M/store:282–355` | 全部查询和修改 | 无完整操作日志 | 检、[S8](05_DATA_MODEL.md#s08) | 多类动作不发事件 |
| DAT07 | 数据模型与保真 | 每条读路径均前后重算SHA | L2 | Native | `D/workspace:60–94,391–403`、`N/members:22–40` | 已登记原件 | 指纹检查和部分双读复核 | [S6](03_TOOLCHAIN.md#s06)、[S9](02_MOBILE_FORENSICS.md#s09)、代码 | resolve、普通窗口等未逐次全量重算 |
| DAT08 | 数据模型与保真 | 完整案件迁移导入 | L0 | — | `D/case_package:39–97`、`D/project_hub:43–46` | 案件索引 ZIP | 无原案复原功能 | [S8](05_DATA_MODEL.md#s08)、检 | 不含完整移动表和字节 |
| DAT09 | 数据模型与保真 | 同源多格式独立性判别 | L2 | Native+Manual | `M/reconcile:60–76,152–172` | 同一上游多种导出 | 独立来源组数 | [S10](02_MOBILE_FORENSICS.md#s10) | 同源生成的七份文件被计为七源 |
| DAT10 | 数据模型与保真 | 移动观察字段直接绑定答案 | L2 | Native+Manual | `D/questions:165–210`、`M/invalidation:11–137` | 观察及字段位置 | 文件、实体及运行快照 | [S8](05_DATA_MODEL.md#s08)、代码 | 没有结构化obs_id与字段坐标入参 |
| DAT11 | 数据模型与保真 | PIPELINE_PROGRESS 事件生产 | L1 | Native | `packages/protocol/contract.json`、`D/engine:132–139` | 导入进度 | 仅有声明 | 检、[S8](05_DATA_MODEL.md#s08) | 使用JOB_PROGRESS代替 |
| DAT12 | 数据模型与保真 | 同库多族与多规则自动覆盖 | L0 | — | `M/apps:70–136`、`A/mobile:112–130` | 同时匹配多个应用的表 | 首个规则可提前终止 | [S12](02_MOBILE_FORENSICS.md#s12) | 空同名表会影响整库分派，未见完整未处理表清单 |
| DAT13 | 数据模型与保真 | 按清单路径将 iOS 载荷再分派 | L0 | — | `M/ios_harmony:44–69`、`D/dependencies:128–149`、`M/context:51–107` | 已映射 fileID | 关系可查，未按逻辑名再次解析 | [S12](02_MOBILE_FORENSICS.md#s12) | 个别库仍可经自描述结构命中 |
| DAT14 | 数据模型与保真 | 系统配置和命令按原值呈现 | L2 | Native | `N/configs:29–48,152–284`、`A/computer:135–180` | 环境、历史、计划、站点、连接配置 | 白名单字段、行号、复核信息 | [S13](05_DATA_MODEL.md#s13)、server_analysis:141 | 工作区环境和命令保留改善。站点和连接字段仍有限 |
| DAT15 | 数据模型与保真 | 文档和提示词保真 | L2 | Native | `A/server:212–240,340–348` | 随附文档、提示词 | 选择性正文和排除量 | [S13](05_DATA_MODEL.md#s13)、server_analysis:97 | 两版均有未识别字段无排除计数的情形。工作区支持更多正文 |
| DAT16 | 数据模型与保真 | 网络文本保真 | L2 | Native | `N/pcap:38–54`、`A/network_pcap:232–246` | 注释、路由、可读负载 | 摘要或合格对象 | pcap、network_analysis:14 | 路径改写、正文与对象条件限制 |
| DAT17 | 数据模型与保真 | 图片元数据原文保真 | L2 | Native | `A/ai_forensics:89–111,220–226`、`N/media:225–278` | XMP、PNG、TIFF 元数据 | 标签或复核标记 | ai_media:19–58、media:112 | 取值与键名有筛选，非全标签 |
| DAT18 | 数据模型与保真 | 晚到伴随件重解析失败时的旧结果失效 | L2 | Native | `D/engine:502–555,649–660`、`M/store:32–38,135–194`、`M/invalidation:33–98` | 已提交主库后新增伴随件 | 部分重算和旧题失效 | [S15](05_DATA_MODEL.md#s15) | 非空 Journal 触发警告后旧运行仍可检索、导出 |

<a id="group-per"></a>

## PER　性能与调度

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| PER01 | 性能与调度 | 文件流式登记和大偏移 | L3 | Native | `D/engine:484–500`、`R/lib:319–339` | 本地文件 | 摘要和窗口 | verify_large 20 GiB | 稀疏盘，非密集盘吞吐 |
| PER02 | 性能与调度 | 巨量文件夹恒定内存导入 | L0 | — | `D/engine:580–632` | 多层目录 | 未见 | 代码 | 先存 paths、sizes、nodes 和图 |
| PER03 | 性能与调度 | 有界整批解析 | L3 | Native | `M/formats:27–55`、`M/observations:89–105` | 报告与表 | 观察批 | [S2](06_PERFORMANCE_AND_TESTS.md#first)、mobile_formats_cases:53 | 额度触发拒收或截断 |
| PER04 | 性能与调度 | 同案文件并行和依赖调度 | L3 | Native | `D/engine:82–112,602–647`、`D/settings:10–27` | workers 1–16 | 分层解析 | dependencies:12、标准基准 | 每案单调度线程，上限128个标志 |
| PER05 | 性能与调度 | 按题设任务优先级和抢占 | L0 | — | `D/engine:100–174` | 优先级 | 未见 | 代码 | 排队无权重 |
| PER06 | 性能与调度 | 协作取消与回滚 | L3 | Native | `D/engine:286–292,649–676`、`M/store:102–184` | 任务ID | 取消态 | 标准基准、digest_jobs:90 | 已发布的其他源可留存 |
| PER07 | 性能与调度 | 进程中断后重试 | L3 | Native+Manual | `D/engine:108–118,293–310` | 历史任务 | 重建任务 | projects:251、digest_jobs:81 | 交互类须重确认 |
| PER08 | 性能与调度 | 字节或记录断点续跑 | L0 | — | `D/engine:293–310,560–624` | 中断位置 | 未见 | 代码 | 从任务起点重试 |
| PER09 | 性能与调度 | 晚到依赖与增量刷新 | L3 | Native | `D/dependencies:69–233`、`D/engine:501–553` | WAL等依赖 | 相关文件重算 | dependencies:12、标准基准、[S15](05_DATA_MODEL.md#s15) | 内置依赖类型。重算有警告时旧发布的有效性见 DAT18 |
| PER10 | 性能与调度 | 文件哈希复用与后台复算 | L3 | Native | `D/engine:311–386` | URI与算法 | 摘要或任务 | digest_jobs:56、verify_large | 非所有读取逐次全哈希 |
| PER11 | 性能与调度 | 相同URI分析缓存 | L3 | Native | `D/engine:501–523` | 内容和依赖指纹 | 缓存命中 | 标准基准、fat:82 | 仍重新遍历和哈希，retry强制刷新 |
| PER12 | 性能与调度 | 版本变化失效 | L3 | Native | `A/__init__:9–11`、`D/engine:503–523` | 全局版本 | 缓存键变化 | 代码、mobile_wal:677 | 需显式改版，未独立实测滚动升级 |
| PER13 | 性能与调度 | 跨URI内容级解析复用 | L0 | — | `D/engine:503–508` | 同内容异URI | 仍分开解析 | 代码 | 确保各自溯源，增加IO |
| PER14 | 性能与调度 | 提前显示局部结果 | L3 | Native | `D/engine:538–554`、`M/service:66–129` | 并发来源 | incomplete_index | 标准基准 | 小来源先完，非单库即时发布 |
| PER15 | 性能与调度 | 结果分页和长项拆分 | L3 | Native | `D/protocol:78–88`、`M/service:18–44` | 游标 | items和next | mobile_reconcile:250 | 部分查询先全量计算，长项要拼接 |
| PER16 | 性能与调度 | 大库低延迟融合查询 | L2 | Native | `M/lookup:81–122`、`M/reconcile:291–334` | ID、时间、字词 | 候选与融合结果 | 标准基准、[S5](06_PERFORMANCE_AND_TESTS.md#s05) | 已裁决、撤回、长词等可走全批 |
| PER17 | 性能与调度 | 大规模真实检材性能 | U | Manual | `S/verify_large:56–98`、`S/verify_mobile_perf:334–388` | 真实磁盘和多案 | 未计量 | 仅稀疏与合成 | 无独立输入及受控环境 |

<a id="group-qa"></a>

## QA　测试与交付

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| QA01 | 测试与交付 | 离线合成回归 | L3 | Native+Mock | `S/verify.sh:11–39`、`S/gen_fixtures:339–379` | 仓库快照 | 门禁 | 338 Python、5 Rust | 39项直接替换，非真实验收 |
| QA02 | 测试与交付 | 桌面交互与打包自检 | L3 | Native | `S/ui_test`、`S/package_desktop:104–164` | 演示案件 | 三路通过 | --clean | Mac ARM，局部断言 |
| QA03 | 测试与交付 | 固定示例成绩与题单 | L2 | Native+Mock | `D/questions:14–21`、`M/benchmark:134` | 合成题与预置数据 | 8题和五路评测 | demo:52、mobile_reconcile:507 | 不能等同历史赛事 |
| QA04 | 测试与交付 | 独立手机多版本验证 | U | Manual | `T/test_mobile_acceptance:91–767` | 真机和独立标注 | 无可核验记录 | 0份可核验 | 同仓构造V01–V13 |
| QA05 | 测试与交付 | 历史赛事原题整包验收 | U | Manual | `T/test_demo:17`、`T/test_tracks:13` | 实案与真值 | 无可核验记录 | 0套可核验 | 不读取外部私有材料 |

<a id="group-trk"></a>

## TRK　其他赛道

| 能力ID | 模块 | 具体功能 | 成熟度 | 实现方式 | 源码位置 | 输入 | 输出 | 测试依据 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|
| TRK01 | 其他赛道 | 计算机系统与启动痕迹 | L3 | Native | `A/computer:123–134,381–409` | Linux 发行文件及指定日志 | 发行版、启动命中 | computer:13、[S11](08_SOURCE_INDEX.md#s11) | 文件名和头部采样，启动只看约定模式 |
| TRK02 | 其他赛道 | Windows 注册表与事件 | L3 | Native | `A/computer:88–122`、`N/hive:1–286`、`N/evtx:1–236` | REG、regf、EVTX | 键和值子集、时间、记录 ID | windows:57–282、[S11](08_SOURCE_INDEX.md#s11) | 无日志全量重放，事件模板有限 |
| TRK03 | 其他赛道 | 快捷方式和运维连接 | L3 | Native+Import | `A/computer:54–87,135–180` | LNK、XSH、NCX、JSON | 部分时间、目标、会话拓扑 | computer:13、[S13](05_DATA_MODEL.md#s13) | 格式和属性投影受限 |
| TRK04 | 其他赛道 | 办公文档元数据 | L3 | Native | `A/computer:258–390` | OOXML、OLE、PDF | 属性、批注、目录、嵌入媒体 | computer:13、[S11](08_SOURCE_INDEX.md#s11) | 不还原正文版式，PDF 主要头尾字段 |
| TRK05 | 其他赛道 | 本地模型与配套痕迹 | L3 | Native | `A/computer:182–257,409–429` | GGUF、Safetensors、模型清单和聊天库 | 头、参数、层和行数 | computer:13–50、[S11](08_SOURCE_INDEX.md#s11) | 不运行模型，特定聊天表仅计数 |
| TRK06 | 其他赛道 | 服务器配置和站点 | L3 | Native | `N/configs:50–284`、`A/__init__:70–81`、`A/server:313–377` | 配置、历史、计划、面板文件 | 目录、端口、站点、代理和行号 | server_analysis:49–141、[S13](05_DATA_MODEL.md#s13) | 静态子集，行和字段有限 |
| TRK07 | 其他赛道 | 容器和服务依赖 | L3 | Native | `N/configs:108–151`、`A/server:69–186,324–339` | Docker JSON、Compose、环境 | 挂载、映射、依赖与环 | server_analysis:12–49、[S11](08_SOURCE_INDEX.md#s11) | 仅文件内子集，不解析一般 YAML 语义 |
| TRK08 | 其他赛道 | 数据库实例及转储结构 | L3 | Native | `A/server:20–45,313–323,355–360` | 达梦、金仓等配置、SQL | 选定配置、表名、语句计数 | server_analysis:49、[S11](08_SOURCE_INDEX.md#s11) | 依赖固定名称和头采样，无全库还原 |
| TRK09 | 其他赛道 | 向量库随附文档和 Prompt | L3 | Native+Import | `A/server:187–253,340–372` | 配套 SQLite、JSON、JSONL、FAISS 头 | 文档派生与索引参数 | server_analysis:97、[S13](05_DATA_MODEL.md#s13) | 只取明示文本，无向量反推，存在排除 |
| TRK10 | 其他赛道 | 账目自动摘要 | L3 | Native | `A/server:256–321` | transfers 表、固定金额列 CSV | 行数、时点、CSV 收支 | tracks:14、[S11](08_SOURCE_INDEX.md#s11) | 数据库摘要不等于已做净额核算 |
| TRK11 | 其他赛道 | PE、ELF 静态结构 | L3 | Native | `A/binary_program:28–190,206–220` | 可读文件头和主体采样 | 节、导入与依赖摘要 | program:14–40、[S11](08_SOURCE_INDEX.md#s11) | 8 MiB 采样，不执行检材 |
| TRK12 | 其他赛道 | APK、AXML 和 DEX 结构 | L3 | Native | `N/archives:54–131`、`A/binary_program:191–220` | 包与单独 DEX | 清单、权限或类型数量校验 | program:28–40、[S11](08_SOURCE_INDEX.md#s11) | 无通用字节码语义或用户数据 |
| TRK13 | 其他赛道 | 程序动态行为或完整功能还原 | L0 | — | `A/binary_program:206–220`、`D/simulation:1–161` | 待检查程序 | 仅静态事实和仿真计划 | 检 | 本轮仅离线静态范围 |
| TRK14 | 其他赛道 | PCAP、PCAPNG 概览与有界 TCP 序列 | L3 | Native | `N/pcap:56–403`、`A/network_pcap:248–360` | 已登记抓包 | 统计、时序、方向、注释 | pcap、network_analysis:59、[S11](08_SOURCE_INDEX.md#s11) | 不保证每个流无缺口 |
| TRK15 | 其他赛道 | 离线 DNS、TLS 主机提示和 HTTP 对象 | L3 | Native | `A/network_pcap:24–246,287–360` | 可读数据包及受支持 HTTP | 协议项、对象派生与偏移 | network_analysis:14–59、[S11](08_SOURCE_INDEX.md#s11) | 最多 24 个合格对象，类型与解码预算有限 |
| TRK16 | 其他赛道 | 完整会话文本浏览 | L0 | — | `F/workbench:69–95`、`A/network_pcap:287–360` | 会话 | 仅实体和有限对象 | 检、[S11](08_SOURCE_INDEX.md#s11) | PCAP 跳转到分析页，未见逐流原文查看 |
| TRK17 | 其他赛道 | 无人机飞行记录专项 | L0 | — | `A/__init__:7–23`、`D/entities:1–20` | 航迹、遥测、厂商日志 | 无独立算子或赛道 | 检、[S11](08_SOURCE_INDEX.md#s11) | 通用图片 GPS 可复用 |
| TRK18 | 其他赛道 | 照片 EXIF 设备与经纬度 | L3 | Native | `N/media:189–278`、`A/__init__:49–52` | TIFF、JPEG | 方向、坐标及基础标签 | media:112、[S11](08_SOURCE_INDEX.md#s11) | 不能据此推断飞行轨迹 |
| TRK19 | 其他赛道 | 车联网 DBC、CAN 和 BLF | L3 | Native | `A/iov_can:44–200,242–386`、`N/blf:1–208` | DBC、ASC、CSV、candump、BLF | 信号、时间项、派生 JSONL | iov:24–74、blf:32–298 | 缺少唯一矩阵可待处理，子格式和规模有界 |
| TRK20 | 其他赛道 | 碰撞窗口与 T-Box 静态项 | L2 | Native | `A/iov_can:24–43,201–240,344–386` | 约定触发信号、车辆 JSON | 前后 5 秒样本、VIN 校验和摘要 | iov:14–74、blf:151、[S11](08_SOURCE_INDEX.md#s11) | 固定信号名及抽样规则，非通用厂商 EDR |
| TRK21 | 其他赛道 | 图像元数据和生成痕迹 | L3 | Native | `A/ai_forensics:28–283`、`N/raster:1–215` | PNG、JPEG、BMP、XMP | 元数据、生成标志、分块网格 | ai_media:19–80、[S11](08_SOURCE_INDEX.md#s11) | 启发式线索，非真实性结论 |
| TRK22 | 其他赛道 | C2PA 结构 | L3 | Native | `A/ai_forensics:244–265`、`N/provenance:99–131` | 部分 JUMBF / CBOR | 声明字段与结构警告 | ai_media:58、[S11](08_SOURCE_INDEX.md#s11) | signature 明示未验证 |
| TRK23 | 其他赛道 | C2PA 信任与自动真伪判定 | L0 | — | `N/provenance:99–131`、`A/ai_forensics:255–283` | 来源声明和媒体 | 无证书信任或真伪证明 | ai_media:58、检 | 元数据可缺失或相互冲突 |
| TRK24 | 其他赛道 | 音频结构 | L3 | Native | `A/ai_forensics:284–337` | RIFF/WAV、部分 ID3 头 | 块、时长、能量或标签长 | ai_media:80、[S11](08_SOURCE_INDEX.md#s11) | 只取前段 RMS，ID3 不等于整音频解析 |
