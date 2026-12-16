# 证枢 ForenDock 现有能力与使用边界

2026-12-15 · macOS 本地工作树 · 基线 `main@31bf08b` · 分析器 `3.41`

**[已实测证实] 证枢可以把一批已取得的静态检材处理成可回查来源、可复算、可导出的竞赛答卷。** 最有用的组合是用原库和导出报告对照同一条消息，用 WAL 核对历史版本，再把附件、活动时间和资金凭证绑定到题目。镜像、系统日志、网络、车辆和媒体都可以放进同一个案件。下文按当前工作树评估，包含未提交和未跟踪的源码。

## 先确认在用哪个版本

| 检查对象 | 分析器版本 | RPC 方法 / 事件 | 能力范围 |
|---|---|---|---|
| [已实测证实] 当前工作树 | 3.41 | 132 / 24 | 本文所述功能。取自 [分析器入口](../services/daemon/forendock/analyzers/__init__.py) 和 [协议契约](../packages/protocol/contract.json) |
| [已实测证实] 最近一次提交 `31bf08b` | 3.23 | 78 / 22 | 用 `git show HEAD:<路径>` 读取同一对文件。只检出该提交会缺少下述新增实现 |
| [已实测证实] 更新后的 `apps/desktop/out/ForenDock.app` | 3.41 | 132 / 24 | 重新构建后核对 `Contents/Resources/runtime/`。包内协议和当前工作树逐字节一致，187 个守护进程 Python 文件均已入包并通过摘要核对 |

[已实测证实] 按方法名做集合差，更新后的应用比旧包新增 **54 个方法**，包括逻辑镜像扫描 `disk.scan`、主动恢复 `sql.recover`、提交快照 `sql.snapshot`、全案检索 `analysis.find`、媒体识别 `media.process` 和交付核验 `project.verify`。两套协议的 `version` 均为 2，单看这个值无法判断功能是否齐全。

[已实测证实] [打包脚本](../scripts/package_desktop.py) 将桌面外壳版本固定为 `2.0.0 (2)`，Finder 仍会显示这个版本。打包前 [前端检查脚本](../scripts/check_dist.py) 的 37 个构建输入中有 15 项与旧产物不同。重新构建后全部匹配，35 个前端资源通过校验。

### Python 在项目中的分工

[已实测证实] 按 `git ls-files --cached --others --exclude-standard` 枚举各目录，以扩展名统计文件，包含未跟踪源码，排除被忽略的生成物。文件数包含包初始化文件，不能换算为解析器个数或运行时开销占比。

| 目录 | 文件分布 | 职责 |
|---|---|---|
| `scripts/` | 36 个 Python、5 个 JavaScript、3 个 Shell、1 个 Swift | 构建、生成合成样本、基准和验收。Python 占 80% |
| `services/daemon/forendock/` | 187 个 Python、1 个 Rust | 案件调度、七赛道解析、镜像与文件系统、移动应用、恢复、对账、报告。Rust 用于 CRC64 加速 |
| `apps/desktop/src/` | 31 个 TypeScript | 界面、交互、任务与证据定位 |
| `apps/desktop/src-tauri/src/`、`apps/desktop/macos/` | Rust、Objective-C、Swift | 本地数据窗口与 SQLite 分页、原生窗口、系统 OCR 和语音转写 |

## 从题目找到入口

[已实测证实] 桌面主页面见 [desk.ts](../apps/desktop/src/desk.ts)，勘验工作台的标签见 [workbench.ts](../apps/desktop/src/workbench.ts)。下表给出最短操作路径，右列对应守护进程方法，完整路由见 [service.py](../services/daemon/forendock/service.py) 和 [project_hub.py](../services/daemon/forendock/project_hub.py)。

| 要查的问题 | 桌面入口与操作 | 核对依据 |
|---|---|---|
| 哪些材料没读到？ | 项目中心导入 → 处理核心查看告警 → 移动研判 → 解析覆盖 | `manifest.get`、`analysis.coverage`、`analysis.progress`。区分未解析、部分、失败和待复核 |
| 镜像里的某个文件在哪里？ | 选中文件 → 逻辑镜像 → 分区、目录、区间 → 按需提取 | `disk.plan` → `disk.scan` → `disk.contents` → `disk.materialize`。核对逻辑范围、物理分段及派生摘要 |
| 谁在群里发了哪版文件？ | 移动研判 → 会话 → 差异对账 → 历史与残留 / 附件与身份 | `mobile.threads`、`mobile.diff`、`mobile.trace`、`mobile.links`。核对发送者、会话、消息 ID、版本、附件路径及 SHA-256 |
| 一条记录曾经是什么值？ | SQLite → 选提交 → 定位单元格 → 恢复扫描 | `sql.commits`、`sql.snapshot`、`sql.locate`、`sql.recover`。已提交版本与未验证残留分别查看 |
| 同一时间发生了什么？ | 全案检索 → 时间线 → 原始行、字节、消息或媒体位置 | `analysis.find`、`analysis.found`、`analysis.timeline`、`activity.events`。区分绝对时刻、推定单位、碰撞相对秒 |
| 到底支付了多少钱？ | SQLite 核算单表，移动研判核对跨来源结算 | `sql.finance`、`ledger.certify`、`ledger.inspect`。核对状态、币种、重复、退款、冲正和每笔来源 |
| 答案能否重算并交付？ | 赛题看板 → 调查与复核 → 证据链 → 项目中心的交付与核验 | `investigation.verify`、`answer.evidence`、`report.export`、`project.verify`。检查校验级别、来源变化和导出回执 |

## 七条赛道

[已实测证实] 以下各行均在源码中找到处理入口，列出的格式限于代码已处理的布局。末列为本次把新生成的 78 件演示原件导入空案件后，按 `analysis.search` 逐页统计的实体数。实体包含文件签名、摘要和业务记录。数量取决于样本构成，不能当作解析器数量、准确率或赛道排名。

| 赛道 | 当前可以取到的内容 | 判读限制 | 演示实体 |
|---|---|---|---:|
| [计算机](../services/daemon/forendock/analyzers/computer.py) | Windows 注册表、EVTX、程序活动、文件访问、浏览器、远控、USN、SRUM，UOS / 麒麟系统信息，Office 与 PDF 元数据，本地模型与对话 | 注册表键写入、文件修改和程序运行分别判断 | 153 |
| [手机](../services/daemon/forendock/analyzers/mobile.py) | Android、iOS、鸿蒙的部分备份、系统库、聊天、附件、数据库历史、多份报告对照和资金核算 | 需要已取得、可读且布局匹配的材料。原始观察和融合结果分开查询 | 35 |
| [服务器](../services/daemon/forendock/analyzers/server.py) | 面板、站点、访问日志、计划任务、部署变量、容器与编排、数据库文件、模型服务和向量库随附文档 | 静态配置只能证明配置声明。数据库文件解析有版本、结构和预算限制 | 126 |
| [程序分析](../services/daemon/forendock/analyzers/binary_program.py) | PE 架构、节、熵、导入类别和版本，ELF 节、符号和依赖，APK 清单、权限、DEX 结构，明文 [wxapkg](../services/daemon/forendock/native/wxapkg.py) 目录、路由和配置 | PE / ELF / DEX 分析取前 8 MiB 样本。只做静态检查，不运行程序 | 23 |
| [网络流量](../services/daemon/forendock/analyzers/network_pcap.py) | PCAP / PCAPNG 时间、协议、TCP 流、DNS 查询名、TLS ClientHello 主机名、HTTP/1.x 对象重组与派生 | TCP 单流预算 1 MiB、累计 16 MiB。缺段或冲突需要复核，TLS 主机名不能说明加密正文 | 43 |
| [车联网](../services/daemon/forendock/analyzers/iov_can.py) | VIN 校验、T-BOX JSON、DBC 信号、ASC / candump / 指定 CSV / BLF、异常帧、碰撞前后各 5 秒的信号变化 | 只分析已有日志。缺少匹配 DBC 时不能把原始帧解释成具体物理量 | 56 |
| [AI 鉴伪与媒体](../services/daemon/forendock/analyzers/ai_forensics.py) | 实际格式、EXIF GPS、XMP、IPTC、PNG 文本、SD / ComfyUI 参数、C2PA JUMBF 声明、局部图像统计、音频结构 | 生成参数、相似图和异常网格用于筛查。[C2PA 读取器](../services/daemon/forendock/native/provenance.py) 未验证签名和信任链 | 37 |

## 案件、检索和原件复核

下文短路径以 [services/daemon/forendock/](../services/daemon/forendock/) 为根。同一个单元格内省去的模块目录沿用前一项。

- [已实测证实] **案件隔离与只读登记**。`ProjectHub` 管理新建、切换、改名、封存、恢复和移入回收目录。每案独立 `case.db`、会话与 VFS。原件可引用已登记的外部路径。`workspace.py::CaseWorkspace` 保存指纹和 SHA-256，`derive` 将派生件写入 `derived/` 并生成 `.provenance.json`。工具回流箱 `imports/` 在文件稳定后登记新来源。
- [已实测证实] **处理任务**。`engine.py::ProcessingCore` 按发现、指纹、分析、发布推进，`dependencies.py::AnalysisGraph` 控制配套文件的先后顺序。支持进度、阶段耗时、告警、缓存、取消和重试。检索、逻辑镜像、主动恢复、调查等接入可恢复队列，普通导入支持取消和重试，不提供相同的暂停续跑机制。
- [已实测证实] **覆盖与检索**。`mobile/coverage.py::LEVELS` 按检材、文件、归档成员、逻辑路径、应用实例、数据库、表、记录、字段、结果这 10 层解释覆盖。`search_match.py` 的 9 种匹配方式为文本包含、精确、文件名、路径、电话、用户 ID、消息 ID、哈希和金额。可限制时间、表、字段及来源层。历史与残留检索只覆盖已经产生的记录。
- [已实测证实] **证据定位**。`case_search.py`、`text_evidence.py`、`timeline.py` 支持从命中项回到来源。保留行号、字节区间、表列、提交、JSON 路径或表格坐标。原件、配套件或裁决版本变化后，旧结果需要重新核对。参见 [定位测试](../tests/test_search_coordinates.py) 和 [保真测试](../tests/test_fidelity.py)。
- [已实测证实] **桌面数据面**。AppKit / WebKit 宿主、TypeScript 前端和 [Rust 桥接层](../apps/desktop/src-tauri/src/lib.rs) 读取 4–64 KiB 的 Hex 窗口、原图及只读 SQLite 分页。长文本和 BLOB 可分段核对。Python 控制面单帧上限 12 KiB，`data` 最多 4,000 个 UTF-8 字节，长结果分页或返回文件引用。
- [已实测证实] **结构与微工具**。`structure.py::Inspection` 可以解析登记文件片段、SQLite BLOB 或移动原始观察，单次不超过 8 MiB。`native/objects.py::CODECS` 包含 Protobuf、MessagePack、CBOR、BSON、AXML、Java 序列化、Plist、JSON 和声明式布局。另有明文 MMKV、LevelDB 日志和 SST、部分 RocksDB 表块读取。语法匹配仍需确认字段业务含义。`microtools.py` 提供哈希、CRC、编码、时钟转换、已知参数短向量校验、嵌套签名扫描和按范围派生。

## 镜像、文件系统与容器

[已实测证实] 普通导入先做格式识别，完整逻辑镜像扫描另有入口。实现见 [disk/source.py](../services/daemon/forendock/disk/source.py)、[disk/volumes.py](../services/daemon/forendock/disk/volumes.py)、[disk/jobs.py](../services/daemon/forendock/disk/jobs.py) 和 [disk/extract.py](../services/daemon/forendock/disk/extract.py)。

| 对象 | 实现范围 | 必须留意 |
|---|---|---|
| RAW、物理 E01 / Ex01 | 按已登记分段排序，检查缺段与重复，读取逻辑流，按段和逻辑盘核对摘要 | 编号 RAW 如无外部总长或摘要，不能只凭段号连续证明末段齐全 |
| 虚拟盘、DMG、Android Sparse | 独立 VHD、VHDX、VMDK、QCOW2 的支持布局，UDIF v4 DMG，Sparse 的 RAW、FILL、DONT_CARE、CRC32 | 不沿未知父盘链读取。Sparse 空洞的逻辑零不能证明此前内容 |
| 分区与目录 | 裸卷、MBR / EBR、GPT，FAT12/16/32、exFAT、NTFS、ext2/3/4，未加密 APFS v2 活动文件树 | NTFS 支持部分驻留、非驻留、稀疏和命名流。未覆盖所有压缩流、加密卷和日志回放 |
| 文件恢复 | FAT、exFAT、NTFS、ext 可按分配状态区分目录残迹、候选内容、可读前缀。候选提取需确认 | APFS 当前树不承担删除恢复。VSS 可查目录和存储元数据，不能重建卷影文件树 |
| 归档 | ZIP、APK、TAR、GZIP 目录、有限递归、按成员序号提取和派生后再分析。同组数据库与日志一并处理 | `native/expansion.py` 的自动展开预算上限为 2 GiB，深度参数为 6。已知口令 ZIP 限传统 ZipCrypto、Stored / Deflate。归档不超过 64 MiB、目录不超过 128 项，单成员上限 4 MiB，文件成员压缩总量和展开总量各不超过 32 MiB |

[已实测证实] `disk/preflight.py` 可核对 EFI 加载器、活动分区、架构、Windows 存储驱动、Linux `fstab` 与阻断原因。`simulation.py::Simulation.plan` 生成断网 QEMU / VMware 差分方案与 VMX。**[本地未见实现]** `vm.control` 的启动、快照和回滚只更新预演记录，没有真正引导来宾系统。参见 [虚拟盘测试](../tests/test_virtual.py)、[引导预检测试](../tests/test_vm_preflight.py) 和 [卷影测试](../tests/test_p1_mobile_vss_sim.py)。

## 移动研判与多来源对账

[已实测证实] 导入时先识别路径、用户空间、应用家族与表结构。桌面 [移动研判](../apps/desktop/src/mobile.ts) 支持仅原件、仅报告和多源融合三种视角。原始会话、系统活动、融合结论均可单独核查。

| 输入 | 可查字段和关系 | 实现位置 |
|---|---|---|
| Android | 明文 ADB、部分 MIUI 备份展开，ABX、安装与使用、联系人、通话、短信及彩信关联、浏览与下载、媒体、Wi-Fi、定位与基站、通知和剪贴板 | `mobile/vendor_backups.py`、`android.py`、`android_files.py` |
| iOS | 按 `Manifest.db` 的域、相对路径和 fileID 校验物理文件并重建逻辑路径。支持 Plist、短信与会话、附件、通讯录、通话、Safari、备忘录、使用记录和相册版本 | `mobile/ios_backup.py`、`ios_system.py`、`keyed_archive.py` |
| 鸿蒙 | HAP 模块、已展开备份、用户目录、Preferences、SQLite 兼容 RDB、KV 与部分分布式表。区分包内默认值、缓存、预载、下载与明确阅读记录 | `mobile/harmony.py`、`ios_harmony.py`、`kv.py` |
| 微信 | 主消息、FTS、草稿、群成员、收发、引用、合并转发、拍一拍、卡片、附件、朋友圈和收藏。保留 XML 路径、重复项与原列 | `mobile/wechat.py`、`chats.py`、[分层测试](../tests/test_wechat_layers.py) |
| QQ / NTQQ | 好友、群、成员、消息 ID、会话、发送者、序列、转发父子作者、附件和部分索引。传统 QQ 与 NTQQ 分域核对 | `mobile/qq.py`、`qq_nt.py`、`qq_nt_elements.py` |
| Telegram | Android 可读表与部分 TL 对象、Desktop JSON，消息、发送者、时间、正文、链接、附件和原字段位置。未识别对象保留诊断 | `mobile/telegram_tl.py`、`telegram_fields.py`、`desktop_json.py` |
| WhatsApp、Mattermost | WhatsApp 的部分 Android / iOS 消息、JID、媒体、编辑、通话与名片。Mattermost 的频道、成员、用户和发帖关系 | `mobile/whatsapp.py`、`mattermost.py`、`roster.py` |
| 钉钉、飞书 / Lark、企业微信 | 可读 SQLite 匹配布局下的租户、组织、部门、联系人、会话、消息和文件。租户缺失时限制跨表关联 | `mobile/enterprise_im.py`、[企业与备份测试](../tests/test_p1_mobile_enterprise.py) |

[已实测证实] 按 `mobile/apps.py::IM_HANDLERS` 的键去重为 **8 个即时通讯家族**。QQ 和 NTQQ 合计一个，飞书与 Lark 合计一个。HiSuite、OPPO ColorOS、vivo EasyShare 主要识别清单和保护状态。包名、目录、用户号只能提供归属线索。不能据此保证真实发行版可读，不能据通知证明已发送，也不能由群发言人列表推出当时群人数。

[已实测证实] **原件与外部报告如何互相补证**

1. `mobile/report_manifest.py::FORMATS` 接受 CSV、TSV、JSON、JSONL、XLSX、静态 HTML、SQLite 和附列定义的 BCP。交接清单记录产品、构建、文件摘要、字段映射与导出范围。支持核对、应用、撤销和查询字段贡献。XLSX 不计算公式，HTML 不运行脚本。
2. `mobile/reconcile.py::STATES` 区分一致、仅左、仅右、冲突、版本不同、未解析、超出范围。按发送者、时间、正文、引用、URL、卡片标题和附件比较，识别共同上游，避免把同源多份报告重复计为独立佐证。
3. `mobile/links.py`、`mobile/threads.py`、`mobile/activity.py` 可反查附件、消息上下文和活动记录。`mobile.decide` 保留人工裁决依据。未知库可发现候选表、预览列映射、保存和回滚模板。参见 [报告交接测试](../tests/test_handoff.py) 与 [模板测试](../tests/test_template_stream.py)。

## SQLite、WAL 与删除恢复

- [已实测证实] **只读查询**。`native/database.py::aggregate` 支持带聚合的 SELECT / WITH，主库外最多关联 3 个只读库，控制面汇总最多 12 行 × 12 列。普通表明细走桌面分页，`sql.locate` 和 `sql.extract` 用于定位行、物理单元、溢出页或提取原值。见 [SQLite 单元测试](../tests/test_sql_index_cells.py)。
- [已实测证实] **历史复核**。`sqlite_integrity.py`、`sqlite_view.py`、`mobile/sqlite_wal.py` 核对主库、WAL、SHM 和回滚日志状态，检查完整性、外键、提交边界与可比区间。可选择已验证提交浏览或生成一致快照。孤立 WAL 不作已确认提交，SHM 用于交叉核对。
- [已实测证实] **主动扫描**。`mobile/page_scan.py::TIERS` 覆盖空闲页、活动页空闲块、页内未分配片段、未验证 WAL 帧和已提交 WAL 历史。可限定表、页和提交区间，查看覆盖与恢复进度。按 `mobile/recovery.py::STATES` 区分历史行、后续消失、明确删除标志、现存副本、候选与片段。**记录后续消失不能单独证明某人执行了删除。**

[已实测证实] 本次运行 [verify_recovery.py](../scripts/verify_recovery.py) 的 `matrix()`，SQLite 3.50.4。每组生成 160 行，删除其中 130 行，按主键、完整正文、数值同时相符的已删除行去重，复核前后指纹和 SHA-256。结果只描述该合成表。

| 页大小 | 关闭 `secure_delete` 后命中 | 开启 `secure_delete` 后命中 |
|---:|---:|---:|
| 1 KiB | 118 / 130 | 0 / 130 |
| 4 KiB | 73 / 130 | 0 / 130 |
| 8 KiB | 92 / 130 | 0 / 130 |

## 主机、服务器与媒体的细分能力

| 方向 | 能核对的事实 | 代码与测试 |
|---|---|---|
| [已实测证实] Windows 系统 | REGF / REG 中的 USB、挂载、UserAssist、BAM / DAM、ShimCache、Amcache、RecentDocs、ShellBags。EVTX / BinXML 的登录、RDP、进程、服务、任务及 PowerShell 事件 | `native/hive.py`、`native/evtx.py`、[主机测试](../tests/test_host_server_p0.py) |
| [已实测证实] 文件与资源活动 | Prefetch、LNK、JumpList、回收站配对、USN V2 / V3，ESE / SRUM 的应用资源与网络用量，保留映射来源与读写、收发计数 | `native/windows_artifacts.py`、`usnjrnl.py`、`ese.py`、[活动测试](../tests/test_p1_srum_activity.py) |
| [已实测证实] 桌面应用 | Chrome、Edge、Brave、Firefox 的部分访问、下载与书签记录。MetaMask 公开地址、网络与交易记录。ToDesk、向日葵、AnyDesk、TeamViewer 的配置、会话及传输线索 | `native/desktop_browser.py`、`native/remote_control.py`、[浏览器测试](../tests/test_p1_browser_wallet.py) |
| [已实测证实] 站点与容器 | 宝塔、1Panel 的站点、域名、代理和操作记录。Nginx / Apache Common、Combined 与 IIS W3C 日志。Shell 历史、cron、systemd、Docker 镜像层与挂载、Compose 依赖、Kubernetes 同命名空间 Service 与工作负载的标签匹配 | `analyzers/server.py`、`native/configs.py`、`native/containers_weblogs.py`、[容器测试](../tests/test_p1_containers_weblogs.py) |
| [已实测证实] 离线数据库 | Redis RDB / AOF 的部分键值和命令，MySQL binlog 事件与表映射、InnoDB 页与 SDI，PostgreSQL 控制文件、堆页与元组头，达梦、金仓配置和 SQL 转储结构。未实现通用数据库启动或完整事务重放 | `native/offline_db.py`、[数据库测试](../tests/test_p1_offline_db.py) |
| [已实测证实] 本地 AI 材料 | GGUF、Safetensors 头，Ollama 清单，部分对话库及工具调用。Chroma 文档、FAISS 头和随附材料、Qdrant / Milvus 文档导出。仅有向量不能据此还原原文 | `analyzers/computer.py`、`analyzers/server.py`、[服务器测试](../tests/test_server_analysis.py) |
| [已实测证实] 媒体复核 | 文件摘要与相似图、时间地点、附件反查、WAV 频谱与采样位置、SRT / VTT 字幕与 TSV 识读表、区域和时段标注、版本化人工更正 | [audiovisual/](../services/daemon/forendock/audiovisual/)、[频谱界面](../apps/desktop/src/spectrogram.ts)、[关联测试](../tests/test_media_correlations.py) |

[已实测证实] 本次 [原生媒体用例](../tests/test_media_native.py) 覆盖 Apple Vision 英文字卡识别及本机中文合成 WAV 转写。更换机器后须以 `media.status` 返回的引擎和本地语言资源为准。SpeechTranscriber 需要兼容的 macOS 26 或更新版本及可定位 WAV。Tesseract 和 ffprobe 另有专用适配器，未核验外部程序实装。

## 竞赛答题、协作与交付

- [已实测证实] **资金**。`sql.finance` 从表内按状态、单位和币种核算收支。`mobile/ledger_proof.py::POLICY` 按渠道、账号、交易号核验重复与冲突，用整数分计算净付和未付。净付为确认支付减退款和未计入的冲正，未付为约定额减净付。截图、通知、聊天卡片和手填试算不能单独确认到账。见 [逐笔凭证测试](../tests/test_ledger_proof.py)。
- [已实测证实] **题目与证据**。`questions.py`、`investigation.py`、`gate.py` 支持题目导入、格式约束、按题检索、候选验证、协查、人工签署、历史版本和哈希切片、北京时间、时差、金额复算。调查依赖确定性规则与明确条件，不能自动回答任意题目。
- [已实测证实] **校验强度**。`field_proof.py::LABELS` 分为仅格式 `FORMAT_ONLY`、仅位置 `LOCATION_ONLY`、原字段一致 `SOURCE_MATCH`、人工复核文字一致 `REVIEW_MATCH` 和确定性复算 `CALCULATED`。提交成功并不保证题意判断正确。来源或裁决变化可使旧答转为 `STALE`，导出前重放原证据。
- [已实测证实] **导出**。`reports.py` 生成 `answers.csv`、`answers.json`、`answers.txt`、`writeup.md`。默认索引包不含原件字节。可选完整证据包按 SHA-256 去重，附当前原件、派生件和溯源记录。`delivery.py::verify` 根据本案回执核验包和成员摘要、审计、答卷重建及当前证据状态。交付包不能恢复整个运行工作区，见 [交付测试](../tests/test_delivery.py)。
- [已实测证实] **自动化**。按 `commands.py::ACTIONS` 去重，CLI 共 29 组、132 个方法。`mcp.py::catalogue(False)` 返回 29 组、112 个动作，案件会话 `catalogue(True)` 返回 28 组、105 个动作。MCP 不开放人工签署、外部启动和人工复核代答。`agents.py::HOSTS` 适配 Codex、Claude Code、OpenCode、Pi 的本地会话配置，提供任务队列、线索黑板、协查和 [9 套竞赛技能](../skills/README.md)。配置生成不会启动模型。见 [动作矩阵](../tests/test_action_matrix.py)。
- [已实测证实] **工具管理**。`builtins.py::CATALOG` 共 24 个内置入口，含页面跳转。外部程序可按策略使用独立工作副本，记录工单和产物回流。`tools.py::CLI_FORMATS` 有 8 个通用只读模板，对应 mmls、fls、ewfinfo、qemu-img、capinfos、tshark、7zz、exiftool。
- [配置/界面声明可见] **外部工具目录**。`tool_hub.py::CATEGORIES` 共有 46 个标识，其中 33 个 CLI 标识含 4 个 Agent 宿主，另有 13 个 GUI 标识。部分只支持探测、人工交接或预演。该数字不能代表已安装、已联调或内置解析器的数量。

## 本次核验记录

[已实测证实] 根目录直接运行 `python3.12 -B scripts/check.py` 和 `python3.12 -B scripts/protocol.py --check` 均通过。将当前工程文件覆盖到本地临时副本，排除现有案件、生成物、竞品报告和临时资料。以 `git ls-files --cached --others --exclude-standard` 枚举 `apps`、`packages`、`services`、`scripts`、`skills`、`tests`、`fdock`、`forendock-daemon` 共 427 个输入。按相对路径排序，串接路径 UTF-8、零字节与文件 SHA-256 原始字节再做 SHA-256，验收副本与原目录一致。

`2acf7e33bd0e8316a133716b4a90b085ebf3efcd1244a90b22bcd5ad37d0154c`

| 核验项 | 本次实测 |
|---|---|
| [已实测证实] [常规验收](../scripts/verify.sh) | 首轮沙箱阻止本地套接字绑定，Vision 测试失败，语音用例跳过。获准后用相同源码重新完整运行，退出码 0。Python 957 项、Rust 1 + 5 项、TypeScript 检查与构建、Chromium 两组及原生 WebKit 通过。未运行 `--clean` |
| [已实测证实] macOS 应用更新 | 随后在原仓库执行 `./scripts/package_desktop.sh --test`，319 项资源和临时工作区启动自测通过。覆盖 WebKit、七赛道、8 道题、逻辑镜像、FAT 溯源、Hive / EVTX、BLF、媒体片段、WAV 和退出清理。替换后再次通过 `codesign --verify --strict` 和包内清单校验 |
| [已实测证实] [合成案件](../tests/test_tracks.py) | 另用 `scripts.gen_fixtures.generate` 在临时目录生成原件，调用 `case.import` 与 `analysis.stats`，78 件原件、40 件派生文件、473 条索引实体、0 告警。复导 78 件均命中缓存，统计不变，78 件 SHA-256 全部一致。现有工作树的演示清单仅 `mobile.apk` 摘要与新生成版本不同，未覆盖旧样本 |
| [已实测证实] [八题演示](../tests/test_demo.py) | 验收覆盖演示案、CLI / MCP、协查、8 题提交、四种导出与切换案件。独立复算 Q3 已入账 3 笔净额 101.25 元，Q5 首末包相差 2.75 秒，Q8 首包北京时间为 2024-01-01 08:00:00 |
| [已实测证实] 评测工具 | `mobile/benchmark.py::evaluate_five_way` 可对照真值、两路工具结果、原生结果与融合结果。[离线采集](../scripts/blind_collect.py) 和 [独立评分](../scripts/blind_score.py) 已分开。此次没有真实设备、厂商原包或独立留出集，不能给出真机覆盖率和历届竞赛得分 |

[本地未见实现] 在当前协议、`mobile/vendor_backups.py`、`disk/`、`simulation.py`、`native/provenance.py` 和工具适配层中，未见通用真机采集、通用受保护备份解密、完整卷影文件恢复、实际虚拟机引导或 C2PA 信任链验证。

[已实测证实] [本机构建脚本](../scripts/build_native.py) 对可选 Tauri 2 宿主仅检查工程元数据、配置和格式，本次未验证其链接启动或 Windows 运行。参阅 [解析器细表](development/04_PARSER_SUPPORT.md)、[恢复口径](development/05_RECOVERY_QUALITY.md) 和 [已知限制](development/08_KNOWN_LIMITATIONS.md)。
