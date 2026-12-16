# Dispatch #07 · ForenDock 3.41 · P1 Wave 3 验收回执

[已实测证实] 2026-12-15，`main` 基点 `31bf08b1fc65db3f03431bfa8bac6f723259d880` 加现有工作区，`analyzers/__init__.py::VERSION = "3.41"`。本轮三个新增测试文件共 57 项，覆盖 Windows 活动、服务器与容器、移动系统、卷影目录和仅预演的差分盘方案。证据限于本机生成的静态字节、受控案件和离线门禁。真实软件版本覆盖率、独立设备真值和竞赛整题通过率均未测量。

源码定位以 `services/daemon/forendock/` 为根。`scripts/`、`tests/`、`packages/`、`docs/` 从仓库根目录起算。实测日志及复核脚本位于 `test-results/dispatch-07-341/`，目录由 Git 忽略。

## 1. 如何复核一条记录

| 证据 | 入口与位置 | 可核对的语义 |
| --- | --- | --- |
| [已实测证实] ESE | `analysis.search(kind="ese_summary")`，`analysis.detail` 分页拼回目录和诊断 | 表根、对象号、原始列名、FID、列类型、列位置和预算。业务实体 `offset` 指向记录头，映射另带同文件记录偏移 |
| [已实测证实] JumpList 和 REGF | `jumplist_entry`、`amcache_file`、`amcache_program`、`typed_path`、`recent_doc`、`shellbag_entry` | 复合流的逻辑偏移与文件物理偏移分列。注册表区分 NK、VK 和值数据起点，键最后写入时间不能证明程序执行 |
| [已实测证实] 日志和配置 | `web_access_log`、`web_log_summary`、`docker_repository`、`docker_image`、`container_layer_whiteout`、`k8s_kubeconfig`、`k8s_resource`、`k8s_service_target` | Web 行号从 1 起，偏移为源字节。资源可按文档号、列表下标及实体 ID 回查。Service 的命中数、目标引用和截断状态在详情内 |
| [已实测证实] 移动端 | `activity.events`、`mobile.messages`、`analysis.search(kind="mobile_wifi_config")` | 按来源、表及键追溯主消息和辅助记录。Wi-Fi XML 使用 XPath、行号和字节偏移。配置字段存在性单独记录 |
| [已实测证实] 卷影 | `disk.scan` 完成后查 `disk.contents` 的 `volumes`、`history`、`issues` 和 `outputs` | 区分分区内偏移、逻辑镜像偏移与派生 JSONL 行偏移。`analysis.timeline` 可从 `vss_snapshot` 回链派生文件与出处 |
| [已实测证实] 仿真 | `vm.plan`、`vm.detail`、`vm.control` | 核查方案、VMX 和同目录的差分盘声明。没有启动虚拟机或执行磁盘转换 |

[已实测证实] `timeline.py` 的索引代次升至 8，磁盘扫描代次为 `disk/jobs.py::REVISION = "logical-volume-v4"`。旧案的时间索引可由已有事实重建。要补齐新实体需重新分析相应来源，镜像需重新扫描。长实体使用 `analysis.detail` 的 `cursor` 连续读取 `text`，按顺序拼接后解析 JSON。搜索卡片的 `detail_paged` 表示详情另有分页，业务完整性以详情中的 `partial`、诊断和原始位置为准。

## 2. Jet Blue 页、目录与 SRUM

[已实测证实] `native/headers.py::identify` 读取偏移 4 的 `ef cd ab 89`。`analyzers/computer.py::analyze` 在 `native/members.py::verified_stream` 内调用 `native/ese.py::parse`，前后核验登记 SHA-256，退出校验后发布。`scripts/fixture_ese.py` 独立构造主头、影子头、目录、分支、叶、长值和失效标签。页校验写入器逐个处理置位位，读取器按位折叠，另测重新封装校验的变异输入。

| 层 | 本次验证的结构和拒绝条件 |
| --- | --- |
| [已实测证实] 文件头 | 偏移 `0x34` 的状态、`0xe8` 的修订号、`0xec` 的 `cbPageSize`。仅接收 4096、8192、16384、32768 字节。物理起点为 `(pgno+1) × cbPageSize`。脏关闭状态 2 标 `dirty_shutdown`，摘要明确 `log_replayed=false` |
| [已实测证实] 页 | `Reader.page` 校验对象号、根/叶、树类型和边界。小页头 40 字节，大页头 80 字节。页尾每个标签按小端长度、偏移读取，低 12 位标签数与高位保留标签数分开。小页的高位标志来自偏移，大页来自记录首字。旧式 XOR 和带页号的 ECC/XOR 分开校验，16/32 KiB 页各校验四块。坏校验拒收该页，缺校验、未提交空间分别诊断 |
| [已实测证实] 树 | `Reader.walk` 从 `MSysObjects` 第 4 页、对象 2 起步，按对象号、树类别和页号防环。全文件最多 4096 次页读取且不超过 64 MiB 页内容，深度 16、分支 16384、目录 8192 条。分支越界、异属页和环路只影响相应路径。跳过失效标签，拒绝未初始化页和待删除树 |
| [已实测证实] 模式 | `_catalog` 读取 `ObjidTable`、`Type`、`Id`、`ColtypOrPgnoFDP`、`SpaceUsage`、`RecordOffset` 和 `Name`。仅投影三个目标表，单表最多 128 列。`Record` 校验固定列尾部空值位图、变长列累计终点和空值位、标记列目录及扩展标志。映射表最多 3072 行，两张用量表各 2400 行，实体编码总量上限 16 MiB |
| [已实测证实] 长值 | `_long_values` 只读取该表目录中唯一的长值树，重建公共键前缀，反转 32/64 位 LID 并按大端字节偏移拼接连续段。最多 8192 个节点、分段合计 8 MiB、单值 64 KiB。缺段、重叠、尺寸异常、压缩标记或多值标记保留诊断，不拼成伪明文 |

格式对照使用 Microsoft 的 [CPAGE 布局](https://github.com/microsoft/Extensible-Storage-Engine/blob/main/dev/ese/src/inc/cpage.hxx)、[页校验分块](https://github.com/microsoft/Extensible-Storage-Engine/blob/main/dev/ese/src/ese/_osu/checksumu.cxx)、[校验算法](https://github.com/microsoft/Extensible-Storage-Engine/blob/main/dev/ese/src/checksum/checksum_amd64.cxx) 和 [libesedb 记录与长值说明](https://github.com/libyal/libesedb/blob/main/documentation/Extensible%20Storage%20Engine%20%28ESE%29%20Database%20File%20%28EDB%29%20format.asciidoc)。这些材料只用于核对格式。

[已实测证实] `SruDbIdMapTable` 的 `IdIndex`、`IdType`、`IdBlob` 产出 `srum_id_map`。`_identity` 识别 UTF-16LE 路径、二进制 SID 及 ASCII 或 UTF-16LE 文本 SID。`_join` 的字典只存在于本次 `parse`。缺项、重复、类型不符分别记录 `missing`、`ambiguous`、`unresolved`，保留整数 `app_id`、`user_id`。同案四文件共用整数 7 与 8 的用例只允许各自的 `app_path`、`user_sid` 回填。字段语义另参考 [Dissect SRU 表读取](https://github.com/fox-it/dissect.esedb/blob/main/dissect/esedb/tools/sru.py)。

| 数据表与实体 | 合成断言 |
| --- | --- |
| [已实测证实] `{973F5D5C-1D90-4944-BE8E-24B94231A174}` → `srum_network_usage` | `interface_luid=9007199254741033`，同时保留 `integer_decimal` 供 JavaScript 无损回读。`connected_time=61`、`bytes_sent=999`、`bytes_recvd=123`。空值位设置后接收量留空 |
| [已实测证实] `{D10CA2FE-6FCF-4F6D-848E-B2E99266FA89}` → `srum_app_resource` | 前后台周期 `111` 与 `22`。优先使用 `BytesRead`、`BytesWritten`，缺直接总量时仅在两项齐备时求和并注明来源。样本 `bytes_read=50+9=59`、`bytes_written=4+8=12` |
| [已实测证实] `_timestamp` 和 `timeline.py::FIELDS` | OLE DATE `45292.5` 对应 `2024-01-01T12:00:00Z`。从二进制浮点的精确分数计算至纳秒，保留原始十六进制。FILETIME `133485408001234567` 对应 `2024-01-01T00:00:00.123456700Z`，另留十进制刻度。无效值不入线 |

[本地未见实现] 本轮没有 ESE 日志回放、纠错写回、任意历史模式或压缩长值解码。`ese_summary.issue_counts` 是分类计数，`issues` 只展示前 64 条定位。脏关闭库只记录可验证的静态页面，事务一致性仍待独立核实。


## 3. JumpLists、Amcache 与用户活动

[已实测证实] `native/cfbf.py::Compound` 处理 `d0 cf 11 e0 a1 b1 1a e1` 的 MS-CFB 根目录流。v3 使用 512 B 扇区，v4 使用 4096 B 扇区，迷你扇区 64 B。限制文件 64 MiB、目录 2 MiB、MiniFAT 4 MiB、FAT 2048 扇区、外部 DIFAT 32 扇区。拒绝重复目录项、越界、分配环、跨流扇区复用和声明长度不符，所有链累计最多 2097152 步。根迷你流先映射到普通扇区再计算原文件物理地址。布局对照 [Microsoft MS-CFB](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-cfb/53989ce4-7b05-4f8d-829b-d08d6148375b)。

[已实测证实] `native/windows_artifacts.py::jumplist` 按 `.automaticDestinations-ms` 路由。`app_id_hex` 取文件名前缀，`DestList` 从 32 B 流头之后扫描，最多 4096 条、流 8 MiB、单 LNK 2 MiB、累计实体 16 MiB。单条路径长度上限 32768 个 UTF-16 代码单元。下表偏移相对条目起点。

| 版本 | 实测字段 |
| --- | --- |
| [已实测证实] 1、3、4 | `+8/+24` 为卷、文件 Droid，`+40/+56` 为出生 Droid，`+72` 为最长 16 B 的主机名，`+88` 为 `entry_number`，`+100` 为最后修改 FILETIME，`+108` 的 `0xffffffff` 表示未固定。原始计数和固定状态同时保留 |
| [已实测证实] 1 | 头 114 B，按 `+96` 的 float32 读取 `access_count`，检查有限性和符号，`+112` 取路径字符数 |
| [已实测证实] 3、4 | 头 130 B，按 `+116` 的 uint32 读取 `access_count`，`+128` 取路径字符数，核查路径后的附加长度与范围 |
| [已实测证实] 同文档 LNK | 编号 1 和 10 在该文件根目录查 `1` 与 `a`，交给 `analyzers/computer.py::link_data`。文件内 `offset`、`destlist_offset`、`lnk_offset` 分别对应物理条目、流内条目、物理快捷方式。流丢失或损坏时保留 `target_path`，附 `lnk_warning`、摘要及 `review` |

[已实测证实] 本次断言核对的是源字段解释和原始位值。`access_count` 不宜直接作为用户打开文件的确切次数。偏移参考 [Jump Lists 格式](https://github.com/libyal/dtformats/blob/main/documentation/Jump%20lists%20format.asciidoc) 与 [Windows 7 Jump Lists 分析](https://www.forensicfocus.com/articles/forensic-analysis-of-windows-7-jump-lists/)。

[已实测证实] `native/hive.py::Hive.visit` 沿 REGF 的有效键索引访问，复核反向父键、值偏移和键名。`Hive.activity` 以同一 NK 内的值集合重建记录，原有启动项、SAM、USB、BAM 和 Shimcache 路由由 `test_windows`、`test_registry_deep` 回归。

| 注册表位置 | 本轮实体及语义 |
| --- | --- |
| [已实测证实] `Root\InventoryApplicationFile`、`Root\File` | `amcache_file` 保留 `raw_values` 和 `value_offsets`。`FileId` 或旧值 `101` 保留在 `raw_file_id`。只对完整匹配 `0000[0-9a-fA-F]{40}` 的值追加小写 `sha1`。路径、名称、发布者、版本、二进制类型、文件大小和链接日期分别投影。旧值 `15`、`0`、`1`、`6`、`f` 按布局读取 |
| [已实测证实] `Root\InventoryApplication` | `amcache_program` 保留名称、版本、发布者、程序 ID、安装日期、根目录、来源和卸载字符串。两种清单的 `key_modified_utc` 均标注 `registry_key_last_write` 与 `execution_proven=false` |
| [已实测证实] `Software\Microsoft\Windows\CurrentVersion\Explorer\TypedPaths` | `typed_path` 按 `urlN` 数值序排列。合成顺序为 1、2、10。`target_path` 使用 UTF-16LE |
| [已实测证实] `Explorer\RecentDocs` 与扩展名子键 | `recent_doc` 对每个键按小端 32 位 `MRUListEx` 至 `0xffffffff` 读取序号，二进制值仅读取开头的 UTF-16LE 名称。无可靠排名时保留值并标 `order_verified=false` |
| [已实测证实] `Shell\BagMRU` | `shellbag_entry` 按数字 VK 与同名 NK 递归。支持 `0x2f` 驱动器、`0x31/0x32` 文件系统项。`0xbeef0004` 扩展版本 3、7、8、9 的最小名称位置依次为 20、38、42、46。无绝对根时保留路径分量并标 `path_complete=false`。无效项进入 `registry_activity_issue` |

[已实测证实] 同组活动值读取预算为 16 MiB，单个值上限 16344 B，深层痕迹结果最多 4096 项及 4 MiB。BagMRU 的键路径深度检查为 48，最多检查 32 个扩展块。布局参考 [Shell Item 说明](https://github.com/libyal/libfwsi/blob/main/documentation/Windows%20Shell%20Item%20format.asciidoc) 及 [Amcache 结构说明](https://www.windowsforensics.app/en/artifacts/amcache)。

[本地未见实现] 未加入 Custom Destinations、任意复合子存储枚举、所有 Shell 命名空间、注册表事务重放或程序执行判定。清单中的 SHA-1 来源于注册表字段，未据此断言与某个已登记文件的全量 SHA-1 相同。

## 4. 访问日志与容器拓扑

[已实测证实] `analyzers/__init__.py` 和 `analyzers/server.py` 将文件交给 `native/containers_weblogs.py`。既有 `configs.config_type` 优先识别 Nginx/Apache 配置、Shell 历史和容器运行配置。`test_common_combined_signed_zone_and_legacy_routes` 同案验证访问日志、`web_directive`、`proxy` 和 `history_entry`。原件再次校验完成后才发布 Web 行，模拟末次摘要失败时未发布记录。

| 来源 | 字段、定位和验收边界 |
| --- | --- |
| [已实测证实] IIS W3C | `#Software: Microsoft Internet Information Services` 或 `#Fields:` 触发。逐行重绑 `#Fields:` 和 `#Date:`，显式 `date` 优先，缺日期列时可取当前指令日期。日期与时刻按 W3C UTC 组合。保留客户端/服务端地址、用户名、端口、方法、URI 路径和查询、状态/子状态、Win32 状态、双向字节、耗时、User-Agent 和 Referer。BOM、CRLF、空行、无末尾换行的样本命中第 4 与 8 行 |
| [已实测证实] Nginx / Apache | Common、Combined 支持请求方法、目标、HTTP 版本、认证用户、客户端、状态、响应字节、Referer 和 User-Agent。`+0800`、`-0800` 转 UTC。无时区值留在 `local_time_raw`，非法日历时间不入线 |
| [已实测证实] 流式预算 | `_web` 最多 8 MiB、6000 个物理行、每行 65536 B。`web_log_summary` 含首末行、已扫字节、状态码分布、格式分布和错行数。超限时 `partial=true`，不计入读到一半的行。分别验证行数、行宽和总字节限制 |
| [已实测证实] Docker | `repositories.json` 的仓库、tag 或 digest 引用、镜像 ID 产出 `docker_repository`。`docker_image` 留存配置原件哈希、`rootfs.diff_ids`、`config.Env`、`Cmd`、`Entrypoint`、`ExposedPorts`、`history` 与 `created`。保留重复环境条目及次序。带时区的创建声明按纳秒入线 |
| [已实测证实] Overlay2 | `.wh..wh..opq` 标记父目录不透明，`.wh.<name>` 标记对同目录目标的遮蔽。记录标记路径、父目录、目标、`opaque/delete`，可辨认 `overlay2/<id>/diff` 时另列层 ID、层根和层内相对路径。已验证登记文件、展开 TAR 成员和跳过的链接 |

[已实测证实] `native/manifest_yaml.py` 使用纯数据语法。接受 JSON、缩进映射与序列、同缩进序列、内联集合、引号及 `---` 多文档。拒绝重复键、合并、锚、别名、标签构造、指令、跨行流式集合和块字符串，不运行插件或命令。单文件 4 MiB，最多 2048 文档与 2048 资源，单文档层级 32、节点上限 65536。重复引用的挂载路径和主机名按文件共用 8 MiB 预算。非法文档或单个清单项写 `k8s_diagnostic`，后续可读项继续处理。

- [已实测证实] `kind: Config` 投影集群名、去除用户信息/查询/片段的 HTTP(S) 端点、当前上下文、Context 到 cluster/user/namespace 的绑定与用户名。证书、私钥、令牌、密码、`exec` 和 `auth-provider` 只投影字段存在性。`text_evidence.py::staged_blocks` 对此类配置不另建 `source_text`，受控标记未进入实体。普通可读资源清单仍可按原文检索。
- [已实测证实] Pod 读取本身，Deployment、StatefulSet、DaemonSet、Job 读取 `spec.template`，CronJob 先定位 `spec.jobTemplate.spec`。保留模板标签、节点、常规/初始化/临时容器、镜像、卷名、卷源、挂载点、只读声明、`hostPath` 和 `privileged`。Service 读取类型、selector 和端口映射，Ingress 读取主机、路径、后端服务及默认后端。
- [已实测证实] `entities.py::EntityIndex.refresh` 先调用 `reconcile_services`。仅当前案件、当前来源版本、同命名空间的 Pod 或工作负载模板参与。缺命名空间填 `default` 并标 `namespace_defaulted=true`。候选必须包含 selector 的全部键值，区分 `no_selector`、`invalid_selector`、`no_match`、`unique`、`multiple`、`partial`。来源替换后旧边失效。100 个命中均能从同一服务关联的分页详情回读。
- [已实测证实] 关联预算为 16384 个带标签候选、200000 个标签、4000000 次候选键比较估算。最多列出每个服务 1024 个目标，全案 65536 个引用。计算不足时 `match_count=null`，已算出总数但引用采样时保留总数并标 `partial`。

[本地未见实现] 无集群查询、运行态路由验证、完整 YAML 解析、镜像拉取或合并文件系统回放。命中表达声明的选择关系。Whiteout 不能单独证明底层数据已物理删除。


## 5. 移动端证据分层

[已实测证实] `mobile/whatsapp.py::EXTRA`、`route`、`_supplement` 复用可读 SQLite 快照与 `Keys`。链接只使用同一快照中类型和值都对应的键。`scripts/gen_fixtures.py::whatsapp_extra` 以 `message._id=17`、文本键 `"17"` 和重复 JID 检查错配风险。辅助记录不增加主表的 `category_counts`。

| 来源 | 还原和断言 |
| --- | --- |
| [已实测证实] `message_location` | `message_row_id` 关联主消息。保留地点名、地址、URL 和合规坐标。纬度 95 的记录标异常，原始行仍可回查，文本外键未关联整数 17 |
| [已实测证实] `message_vcard` | 解析前 16384 字符，`FN`、`N`、`TEL`、`EMAIL`、`ORG` 各最多 3 项，每项 192 字符。超限标记 `partial`。用 20003 字符名片复核摘要限幅和原字段完整性 |
| [已实测证实] `message_edit_info` | 保留 `edit_timestamp`、`edit_version`、`original_text`、`edited_text` 及 `parent_msg_id`。原消息 `before` 与两条编辑 `after`、`again` 独立存在，毫秒拆为整数秒和纳秒 |
| [已实测证实] `call_log` | `jid_row_id` 查同库 JID，保留通话时间、时长、方向、`video_call`、结果和通话标识。歧义的 JID 保留 ID 并留空文本，对冲突标志记录问题。合成两次通话后主消息仍为 1 条 |

[已实测证实] `mobile/android_files.py::_xml` 采用 Expat 流式解析，拒绝 DTD 和外部实体。`_wifi_entry` 和 `_wifi` 每个 Network 投影一个 `mobile_wifi_config`，最多 2048 个网络。支持 SSID、ConfigKey 及其安全类型、随机 MAC 策略和地址、静态 IP、前缀长度、网关、DNS 列表。认证项只报存在性、节点类型和空值状态，未导出预共享密钥。多时钟记录保留各自字段，连接、更新的明确时间分别入线，未带时区的创建文本只留作复核。合成 `1704067200123` 毫秒对应北京时间 `2024-01-01T08:00:00.123+08:00`。

[已实测证实] `mobile/android.py::system_route`、`position_fields` 和 `mobile/ios_system.py::table_records` 共用分源规则。GPS 或 GNSS 提供者和 GPS 位置表可认定 `gps`，无提供者依据的普通坐标标 `coordinates`。检查有限值、纬度 ±90 和经度 ±180，保留 `accuracy`。`cell` 单列 MCC、MNC、LAC/TAC、CID，保留前导零。专用蜂窝表与含小区标识的行不产生坐标。混合位置表的蜂窝列全空时再判坐标，未做基站到地理位置的换算。

[已实测证实] `mobile/android.py::residual_fields`、`mobile/android_files.py`、`mobile/ios_system.py` 和 `mobile/ios_harmony.py` 给剪贴板、通知分别附 `clipboard_residual`、`notification_summary`。可读缓存保留来源和时间字段，`read_confirmed=false`、`sent_confirmed=false`。只导入这些痕迹时 `mobile.messages(layer="primary")` 为空。

[本地未见实现] 不从保护态消息库解密、恢复设备秘密、提取 Wi-Fi 预共享密钥或执行 kubeconfig 用户插件。配置级拓扑投影不改变已登记原件。通知缓存、名片和消息位置记录不能单独证明已读、已发送或设备到访。

## 6. NTFS 卷影与仿真差分父链

[已实测证实] `disk/volumes.py::scan` 在 NTFS 分支调用 `disk/vss.py::scan`。由 `parse(read, base, size, check)` 对当前分区进行相对寻址。`scripts/gen_fixtures.py::vss_catalog` 与 `tests/test_p1_mobile_vss_sim.py::shadow_disk` 在合成 NTFS 中预留目录与存储头区域。未读区域没有删除语义。结构对照 [libvshadow 卷影格式](https://github.com/libyal/libvshadow/blob/main/documentation/Volume%20Shadow%20Snapshot%20%28VSS%29%20format.asciidoc)。

| 位置 | 实测行为 |
| --- | --- |
| [已实测证实] 卷内 `0x1e00` | 接收工单给出的 `3808876bc176484eb7ae04046e6cc752` 和另一种卷头字节序 `6b87083876c1484eb7ae04046e6cc752`。后续块须与该卷签名一致。卷头 `+48` 指向目录 |
| [已实测证实] Catalog | 每块 16 KiB，检查 512 B 对齐、版本、块类型、自身偏移、分区末端和防环集合。最多 256 块、4096 个有效条目。`+40` 指向下一块，从 `+128` 起每 128 B 解析一项 |
| [已实测证实] 类型 2 与 3 | 按 `+16` 的 `store_guid` 跨块唯一配对。类型 2 读取卷大小、序号、标志和 `+48` 创建 FILETIME。类型 3 保留块表、`+32` 存储头、区段、位图、前一位图、NTFS 文件引用和分配长度。存储头块类型 4 的 `+144/+160` 分别为 `shadow_copy_guid` 和 `shadow_copy_set_guid`，另取上下文和属性标志 |
| [已实测证实] 异常与溯源 | 环路、越界、截断、配对不唯一或无效时间进入 `issues`，按出错块位置去重计 `unverified_blocks`。存储头不可读时保留可核对的类型 2 记录，卷影 GUID 留空。图像终检后 `disk/jobs.py::_publish_journals` 通过 `CaseWorkspace.derive` 生成 `vss-records.jsonl` 和溯源记录，`operation=ntfs-vss-index`。核验逻辑 SHA-256、源 URI、记录数、行号和时间线 |

[已实测证实] `simulation.py::boot_args` 的参数顺序为 `-nodefaults -no-user-config -nic none`。`verify_parents` 在 `detail` 和 `control` 路径核验 `overlays/<node>/`，使用固定目录文件描述符、`O_NOFOLLOW`、普通文件和 `st_nlink == 1` 条件，前后比对设备、inode、大小和纳秒时间指纹。只打开固定文件名，来宾声明的引用仅作字节比较。

- [已实测证实] `session.qcow2` 只接受有效 v2/v3 头、簇位数 9–21，父名长度 1–1023 B，名称须落在文件和首簇边界之内。`protected.vmdk` 与 `source-copy.vmdk` 支持文本和 KDMV 内嵌描述符，最多 1 MiB。显式区段须为本文件的 SPARSE 区段。
- [已实测证实] 有父盘引用时，只允许本目录的 `source-copy.vmdk`、`./source-copy.vmdk` 或精确的同目录绝对路径，且目标必须存在。该副本不得再带父引用。缺失、重复、跨目录、指向原件、二层引用、软链接、硬链接和截断均抛出 `Fault`，失败不改变 VM 状态。
- [已实测证实] 保留仅修改方案或 VMX 后人工释放锁的原行为，释放前仍核验差分父链。`tests/test_tool_hub.py` 保持原字节，`test_vm` 与 `test_vm_preview_detects_modified_configuration_and_preserves_existing_files` 均通过。`tests/test_vm_preflight.py` 既有参数前缀断言同步为五个元素。

[本地未见实现] 卷影只解析元数据与目录。未回放差分块、挂载快照、还原任意历史文件或把空白范围认定为删除。仿真验证只检查方案和本地差分头，未验证第三方虚拟化程序实际启动。

## 7. 可复跑的验收记录

[已实测证实] 所有新增样本由标准库生成。`scripts/gen_fixtures.py::dispatch07_samples` 生成独立的 15 件内存样本，包括 Docker 镜像与匹配的仓库摘要。联合导入重复两次，14 类实体的 ID 列表一致。该样本集不进入默认演示目录。原工作区的 `tests/fixtures/sample/mobile.apk` 为 592 B，同版生成器输出为 623 B。首次直接使用原目录的关联回归发现此既有差异，随后把生成目标指向 `/private/tmp` 的独立临时目录。原目录未重新生成。

[已实测证实] `mobile-related.log` 中 `test_sample_mobile_pagination_and_residual_storage` 首次直跑未通过，断言要求任务告警为 0。`demo-diff.log` 比对原目录与独立生成目录的 78 个演示文件，只有 `mobile.apk` 的 SHA-256 不同。原包的 `classes.dex` 为 144 B，`lib/arm64-v8a/libdemo.so` 为 49 B，导入后任务报告 1 个告警，产生“DEX 头格式错误”和“二进制表越界”两条事实。当前生成包对应 149 B 和 75 B，独立案件告警为 0。原样本哈希复核通过，未修改解析器的告警规则。

| 本地日志 | 实测口径 |
| --- | --- |
| [已实测证实] `workspace-direct.log` | 直接在工作区运行 84/84。三套新增用例 57 项、原 `test_tool_hub.py` 16 项与 `test_vm_preflight.py` 11 项，无夹具路径重定向 |
| [已实测证实] `new-release.log` | 新增 57/57。`test_p1_srum_activity.py` 21 项，`test_p1_containers_weblogs.py` 19 项，`test_p1_mobile_vss_sim.py` 17 项 |
| [已实测证实] `related-release-312.log` | 工作区源代码，Python 3.12.13，`TZ=UTC`，43 个显式入口，含导入用例共 46 个定义模块，505/505，22.469 s |
| [已实测证实] `related-release-314.log` | 相同模块，Python 3.14.6，`TZ=America/Los_Angeles`，505/505，25.938 s |
| [已实测证实] `rpc-release.log` | Python 3.12.13，`TZ=Asia/Shanghai`，8 套 P1 加 ToolHub 与 VM 预检共 182/182，744 次成功调用。`data` 最大 3931 B，JSON-RPC 最大 4059 B，MCP 最大 8771 B，三项峰值均见 `activity.get` |
| [已实测证实] `boundaries.log` | 固定种子 34107，14354 个输入。ESE 单位翻转 320、前缀 1140、重算校验后变异 2000。JumpList 翻转 1536、前缀 3843。REGF 翻转 1536、前缀 1332。VSS 翻转 768、前缀 1879。返回值能序列化或抛出受控 `Fault`，未捕获异常 0 |

[已实测证实] `cross-checks.log` 的 5 项独立复核均已并入上述 57 项，未重复累计。SRUM 直接总数字段优先，读写实测为 50 B、4 B。6001 行 Common 日志止于第 6000 行，304 状态计数 6000，`partial=True`。同一 Service 命中 1100 个对象，保留 1024 个引用并标记截断，另一案件单独导入 Service 后命中 0 个。双 NTFS 分区使用相同 VSS 存储标识时分别生成两个独立 URI 和两条时间线记录。分段 EWF 的派生溯源按顺序保留两个输入 URI。

[已实测证实] `rpc_budget.py` 对 24 个方法的成功 `Service.call` 结果检查四字段，使用 `protocol.encode` 计量 UTF-8。JSON-RPC 用 `mcp.response(1, result)`，MCP 用 `mcp.response(1, mcp.content(result))`，两个控制帧均加 1 B 换行。此数为这些测试的观测峰值。`packages/protocol/contract.json` 的 SHA-256 与开工基线一致，为 `4ac17a132ae6e704d35f60fb780321147e5bb1e085afb612904d02c7c5391569`，协议 v2、`data ≤ 4000 B`、单帧 `≤ 12288 B`。

[已实测证实] 工作区复核命令使用本机日志目录内的脚本。`suites.sh` 由 Bash 或 Zsh 加载，三个套件清单均为数组。`check_related.py` 先重定向生成目录再导入测试。`snapshot.py` 只复制开发输入和静态检查必需的独立 Git 元数据。隔离副本的 `tests/fixtures/` 起初仅有 `README.md`。

```bash
source test-results/dispatch-07-341/suites.sh
python3 scripts/check.py
python3 scripts/protocol.py --check
TZ=Asia/Shanghai python3.12 -B -m unittest -v tests.test_p1_srum_activity tests.test_p1_containers_weblogs tests.test_p1_mobile_vss_sim tests.test_tool_hub tests.test_vm_preflight
python3.12 -B "$D/demo_diff.py"
TZ=Asia/Shanghai python3.12 -B "$D/check_related.py" "${NEW_SUITES[@]}"
TZ=UTC python3.12 -B "$D/check_related.py" "${RELATED_SUITES[@]}"
TZ=America/Los_Angeles python3.14 -B "$D/check_related.py" "${RELATED_SUITES[@]}"
TZ=Asia/Shanghai python3.12 -B "$D/rpc_budget.py" "${AUDIT_SUITES[@]}"
TZ=UTC python3.12 -B "$D/boundaries.py"
shasum -a 256 -c "$D/original-fixtures.sha256"
```

## 8. 隔离全量验收与原工作区复核

[已实测证实] `snapshot-v3.log` 记录最终副本 `/private/tmp/d07.bfAFHSXX/v3`。复制 460 个开发输入，样本目录初始只有 `README.md`。在副本根目录实际执行 `./scripts/verify.sh`，由脚本在副本生成 78 个演示样本。标准输出和错误流合并写入原工作区 `test-results/dispatch-07-341/verify.log`。未在原工作区执行全量生成，未执行 `--clean`、打包、暂存或提交。

[已实测证实] `v3.sha256` 是生成演示数据前的输入清单，其 SHA-256 为 `3dc30a7aba5ae26639a1f63dc6362711650d5fe6dd62b00389f7aa6f0ca67d7f`。`apps/`、`packages/`、`scripts/`、`services/`、`tests/` 下 415 个输入在原目录、副本和清单中逐个一致，`code.sha256` 的 SHA-256 为 `c4548d3aa726506b323806b5ab8045a36f0953e1b3d2ddf27ac78ce8c8fbed61`。快照建立后只补充验收文档。变更的 22 个核心 Python 模块按 AST 复核，绝对导入均属于 Python 3.12 标准库。

| 门禁 | 实测结果 |
| --- | --- |
| [已实测证实] 早期副本 | `verify-v1.log`、`verify-v2.log` 的 Python 通过数分别为 942 和 952。均保留末行 `ForenDock checks passed`。下列结果只计入最终副本，不合并历史运行次数 |
| [已实测证实] 桌面与离线构建 | TypeScript 5.9.3 检查、前端构建和 35 项本地资源 SHA-256 校验通过。Tauri 配置、Rust 格式、macOS WebKit 原生窗口与离线媒体程序构建通过 |
| [已实测证实] Rust | `scripts/build_native.py --check` 内 CRC64 原生测试 1 项、`cargo test --offline --locked` 桥接库 5 项通过。预览二进制和文档测试各 0 项，失败和忽略均为 0 |
| [已实测证实] Python | `unittest discover -s tests -p 'test_*.py'` 共 957/957，96.568 s，含新增的 57 项 |
| [已实测证实] Chromium | 两组均实际执行并返回 `OK`。第一组覆盖各赛道、移动对账、原生读取、工作流、门禁、答题文稿、仿真、设置与隔离。第二组覆盖项目演示和七个页面 |
| [已实测证实] 原生 WebKit | 原生窗口、本地连接、媒体片段、WAV 频谱、逻辑镜像、模板任务、会话、移动 EX-14、DAG 和七条赛道返回 `OK` |

[已实测证实] 全量脚本退出码 0，日志末行为 `ForenDock checks passed`。检查到两条 Chromium、一条 WebKit 成功记录，没有 `not run.` 或单测跳过。`verify.log` 的 SHA-256 为 `936a4fd333493fe89d3ade594825710c2aeab52885bbf59eb56f4489e178b4ee`。

[已实测证实] 原工作区 `python3 scripts/check.py`、`python3 scripts/protocol.py --check` 和 Python 3.12 的同项检查通过。`static.log` 同时记录 Git 空白检查和原目录校验。`integrity.log` 逐项比对 `tests/fixtures/` 的 80 个文件名与哈希、协议、`tests/test_tool_hub.py`、开发输入及各套件成功行。`dispatch-source.sha256` 列出相对开工现场变化的 37 个开发文件，其中核心模块 22 个、脚本 4 个、测试 4 个、文档 7 个。

本机保留隔离副本期间，可在仓库根目录复核如下。

```bash
source test-results/dispatch-07-341/suites.sh
python3.12 -B "$D/integrity.py" v3 --full
shasum -a 256 -c "$D/code.sha256"
shasum -a 256 -c "$D/dispatch-source.sha256"
```
