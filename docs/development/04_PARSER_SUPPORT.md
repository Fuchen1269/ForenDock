# 解析器支持范围

基线详见[手机能力审计](../audit/02_MOBILE_FORENSICS.md)。当前对照输入来自合成夹具。应用发布版本未知。

| 来源 | 验收对象 | 独立验证缺口 |
|---|---|---|
| Android Telegram | 可读 SQLite 与部分 TL 构造器 | 真实客户端层版本 |
| Telegram Desktop | 静态 JSON 导出 | 原生存储另计 |
| iOS Telegram | 无 Postbox 独立样本 | 无法推定支持 |
| 微信 | 可读主表、FTS、嵌套 XML、拍一拍、资金卡片、朋友圈和收藏 | 多版本及跨库样本、独立结算凭据 |
| QQ 与 NTQQ | 传统 msg / mr、NTQQ / 1、显式身份映射、内部 FTS 内容和合并转发 | 客户端发行版本及未解释的载荷 |
| 鸿蒙 NEXT | 24 个包名线索、设备与实例作用域、展开备份描述 | 独立设备与各应用实际业务布局 |
| 报告 | 结构化表格、文本和 SQLite | VND01–12 原包、产品构建与导出选项 |

## 3.25 普通容器

ZIP、APK 读取常规存储与 Deflate 成员并核对 CRC-32。TAR 只展开常规成员。GZIP 解出单条连续流后按签名继续派发，包含无扩展名的 TAR。按父件、目录序号与完整相对路径区分同名记录，保留成员头或数据偏移。恶意路径、链接、无法支持的算法、加密项和膨胀异常保留目录及原因。未获得完整目录时分母未知。

自动展开树上限为 6 层、4096 个实际展开项、可用空间扣留 128 MiB 后的一半且最多 2 GiB。复制使用 256 KiB 块，单个压缩成员超过 64 KiB 且大于 200 倍时不自动解压。ZIP 目录预检最多 4096 项、8 MiB。fdock archive extract <uri> --entry <从 1 开始的序号> --wait 使用新一轮空间预算补提已列的 extractable 项，核对同组日志。界面在解析覆盖的归档成员页提供入口。MCP 只开放明文成员。

## iOS 可读备份映射

支持同根平铺和前两位分片的 40 位文件名。校验 Files 的域、相对路径、fileID、重复项、载荷唯一性及可选 Size、Digest、Domain 和 RelativePath。Digest 支持 20 或 32 字节数据。实际派生均复核 SHA-256。按逻辑路径重新分派，可从 analysis.coverage 的 logical_path 分别打开物理载荷和逻辑件。可读表或清单映射成功不能推出已有短信专项。未提供的声明属性不计独立验证。

## 表路由与应用归属

analysis.coverage 的 table 行携带 routing，消息带 attribution。应用名表示兼容的解析布局。PACKAGE 表示已识别包路径，PATH 仅有目录提示，CANDIDATE 为未归属结构，COMPATIBLE 为其他包下的兼容数据，CONFLICT 为包与表结构矛盾，UNMATCHED 保留表结构、字段和未读数。均不证明用户身份。

## 微信可读 SQLite

已测 Android 主用户与分身、iOS Chat_* 可读布局、真实 SQLite FTS5 合成索引及无独立正文的外部内容表。mobile.messages 可用 layer 分看 primary、identity、member、draft、index、index_candidate、cache、social_feed、social_comment、favorite_item、history、residual，历史和残留还需 include_history。群名片和个人别名仅供显示。取出群前缀时记录列及移除的字符数。支付卡片仅表明存在该原文，不能据此认定实际结算。

## Telegram 的独立入口

| 入口 | 已实际验证 | 仍未知 |
|---|---|---|
| Android 可读 SQLite | messages_v2、messages、users、chats、dialogs、media_v2 的若干列组合。按 input_form、层号和构造器统计。SQL 与 TL 并留 | 真实发布版本、未支持对象及后缀 |
| Desktop JSON | 单聊和整套导出结构，嵌套链接、回复和附件指针，保留原消息 | 未覆盖的版本与导出选项 |
| Desktop 原始存储 | 无专项验证 | 原生解析未实现 |
| iOS Postbox | 无专项验证 | 原生解析未实现 |
| 兼容布局 | 可识别的第三方 SQLite 独立标识 compatible_sqlite，包名冲突另列 | 客户端与协议适用范围均不能由路径推定 |
| 报告 | 仅按已映射导出列给出原行位置，input_form 为 report | 缺列和上游版本另需凭据 |

TL 的 wire_ranges 与 unread_range 均为相对于原 BLOB 的零基半开区间。构造器头已经读取仍可属于不认识的对象。错误 offset 和 unread 起点含义不同。未读为零也可能有时间异常或未知构造器。

## 可复核模板

候选不是事实。mobile.template discover 输出 declared、storage、非空数、去重数、疑似类型、单位、建议及依据。结构摘要基于列名、声明、主键序和 WITHOUT ROWID。可选 schema_sha256 放在模板顶层。protobuf_path 用 /3/1[0]/utf8 表示第 3 字段内的第 1 字段首次出现，尾段支持 value、hex、utf8。序号从 0 起，重复时必填。plist_path 和 json_path 允许根起始指针，xml_path 仅直接子元素和末尾属性。错误与缺列保留在预览或模板异常队列，关联反例不扩行。

## 离线报告交接 v1

先将清单及其下级目录一并导入。桌面从移动工作台的“报告交接”选择清单，或用 `fdock handoff inspect <uri>` 核对并取得版本，再以 `fdock handoff apply <uri> <版本> <复核说明> --align` 登记。省略对齐选项时各文件独立命名。可用 `handoff list`、`handoff contribution <消息号>` 和 `handoff revert` 审核、撤回。具体参数见 `fdock help handoff`。

结构取开发包 commercial-handoff.blank.json，schema 为 `ForenDock proposed tool handoff v1`。可运行样例由 tests/test_handoff.py 的 manifest 与 reports 构建。

* 必填 handoff_id、product.name/build、mapping.adapter_id/version、scope、upstream 和 export.relative_manifest 数组。产品名与构建号是导出方声明，系统不会据此认定厂商验证。scope 记录 device_alias、user_space、app_id、account_alias、filters、time_window、时区、删除数据与媒体范围。不明确推断的条件保留原文。filters.chats/categories 与时间起止 since、until 用于逐行核对。
* 单项使用 path、sha256、format，可定 size、declared_row_count、encoding、field_dictionary。字典将规范字段映射至原列，单文件覆盖全局。默认 required_fields 为 chat_id、msg_id、body_text。未满足的行仍保留，计入待核对。附件使用 role 为 media。存在但摘要不符时阻止发布，未收集的附件不丢弃报告行。
* csv、tsv 流式保留物理行和重复列，支持 UTF-8、带 BOM UTF-16、GB18030 与显式 GBK。bcp 为带 columns 有序列、默认无表头、不解释引号的分隔文本，默认 TAB。JSON/JSONL 保留指针和可用行号，XLSX 保留表与单元格，静态 HTML 支持 th 或显式 header=true 的首行和表索引，sqlite 逐件指定一个精确表名 table，按统一快照取数。header、columns 和 delimiter 按实际布局填写。XLSX、HTML 仍有结构预算，旧 XLS、专有二进制 BCP、动态网页及任意厂商插件未经验证。
* 清单元数据预算 4 MiB。登记结果可见原声明、实际、缺列和解析警告。撤回前复核当前版本、上一个运行的完整输入以及 SQLite 伴随件。报告较大时使用流式分段，最终切换前暂存数据对查询不可见。

### Android 系统布局 v1 · G18

适用已展开目录或按登记路径展开的成员。版本指能复验的布局与文件自报版本，未以厂商或系统版本作推定。

|输入|解释字段与证据|边界|
|---|---|---|
|build.prop、packages.list、packages.xml、用户 XML、package-restrictions、包变更表与 XML|产品属性、UID、用户号、包、安装/更新时刻、profile、状态及事件|十六进制毫秒和十进制分列，快照不可推出卸载历史。命名分身和非零用户不互相等价|
|SharedPreferences XML、ABX v0 转译件、Settings|重复键、类型、值、顺序、XPath、偏移、ABX 转译派生件和事件索引|逐块读 XML，不展开 DTD。超长节点、损坏尾部进入待核，已完成项保留|
|SQLite contacts/raw_contacts/data、calls、sms/threads、MMS 子表|联系人键、地址、方向、草稿、时长、订阅、会话和内容|同快照同类型外键，可缺失或多义。未做运营商判定|
|UsageStats XML v1、usage_events、通知和 DropBox 文件名|相对毫秒与基准、包、活动类型、通知正文和启动标识|通知只证实通知记录。无基准不生成绝对时间，启动标识只采信文件名|
|SQLite urls/visits、downloads、files、位置和 Wi-Fi 事件|访问、下载状态、大小、媒体路径、坐标系声明、SSID 和连接事件|WebKit 微秒与 Unix 时标分开。配置不能推定已连接，坐标未做地图匹配|

### iOS 系统数据与资产 · G19 · 3.29

支持已登记的展开目录及有效 Manifest.db 映射后的逻辑件。以下版本是文件结构版本或生产解码规则版本，不推定 iOS 产品版本。每条记录带来源、表、键、行或键路径。读入原值的同时保留单位、转换依据、未解释项。桌面活动页按事件选择“最新在前”对照。

|布局|可复核内容|限制|
|---|---|---|
|SMS message/handle v1，chat、attachment 与三类 join 表|原始 GUID、本地键、方向、服务、正文、已读声明、收发时刻和文件映射|按数量级提示 Cocoa 秒或纳秒。中间单位待核，未解 attributedBody 保留二进制。ROWID 使用物理键或显式列|
|AddressBook ABPerson/ABMultiValue v1，CallHistory ZCALLRECORD 与旧 call|姓名各部分、公司、标签和联系方式、通话地址、时长、方向、应答|不会凭同名或同手机号跨库补键。旧 call 使用 Unix 秒，CoreData 使用 Cocoa 秒|
|Safari History v1、bookmarks，Knowledge ZOBJECT v1|实际访问行、标题、URL、跳转键、装载结果、流名称与起止时间|汇总次数与访问行数分开。活动流不能证明屏幕阅读|
|Notes legacy ZNOTE/ZNOTEBODY、NoteStore ZICCLOUDSYNCINGOBJECT/ZICNOTEDATA v1|标题、摘要、原文、文件夹、对象、保护和删除声明、外键|同表其他对象只标角色线索。未解释的富文本和二进制进队列|
|Apple XML plist 及 bplist00、NSKeyedArchiver，示例阅读事件表 v1|保留布尔、整数、字符串等类型，按键路径跟踪 UID 引用。分列阅读、预加载、缓存与下载时间|树预算 8 MiB 与 4096 节点。UID 仅在同一文档内解析，越界、回边及超预算记录见 G22。阅读表需同时具备资源列和事件或业务时间|
|Photos ZASSET/ZADDITIONALASSETATTRIBUTES/ZGENERICALBUM v1、WAL 已提交版本|UUID、文件名、来源列、大小、创建、入桶、废纸篓、隐藏与已登记媒体。0 ≤ 入桶时间 − 创建时间 < 20 秒按十进制比较|同路径冲突不择一。属性反向键冲突不合并。文件状态仅说明元数据、缩略图或登记路径存在，尺寸冲突另报。历史行不绑定当前同名文件|

### 鸿蒙和物理键值存储 · G20、G22 · 3.30

适用已登记的静态文件。布局版本指本项目的读取规则，发行版信息只引用样本中明确声明。保留目录、用户空间、包、来源类型和原始列。

|输入与布局|字段和定位|证据边界|
|---|---|---|
|HAP、APP 的 ZIP 成员图与 module.json(5)、pack.info，规则 v1|包、模块、应用描述、版本和每个成员的独立 URI 与摘要|嵌套包的默认值不作用户行为。资料不一致时保留冲突|
|backup_info、已展开备份、el1 至 el5、应用目录与偏好 XML，规则 v1|原始键路径、描述内的系统与备份版本、用户空间、包及嵌套值、偏好类型|目录归属是布局证据。描述存在不能证明所列应用数据完整|
|JSON、JSONL、键值映射、SQLite 兼容 RDB、sync_data / local_data / meta_data，规则 v1|重复键、行键、原始字节、明文 JSON、便签、资源标识、动作、同步标志和业务时刻|物理记录、不同资源键、缓存、预载、下载、实际声明阅读各自计量。冲突标志与缺字段待核|
|LevelDB 物理日志、WriteBatch、旧版 MANIFEST VersionEdit、SST 与 RocksDB 块表 v1/v2 子集|按 CRC32C、分片区间、序号、版本描述、索引与块、内部键、put/delete、原值读取。支持无压缩与 Snappy 子集|块内展开坐标和文件坐标分开。校验失败、未知压缩、标签与版本进队列。未执行数据库或合并恢复，不据单条记录证明当前值|

### 结构视图 · G22 · 3.31

所有平台均可使用 analysis.structure。文件、已定位 BLOB、活动记录字节以各自起点为零，区间为左闭右开。返回当前选区与来源摘要、原始行列、节点父子编号、值类型、范围及未读原因。单次 8 MiB，最多 32768 节点、32 层。更大的输入按选区检查，文本预览另有字符数和完整标志。签名优先于后缀。无固定头的格式只给结构候选，自动模式有歧义时要求选择。桌面可在字节视图打开，按字段跳转或解读子载荷。

|布局|实测范围|
|---|---|
|Protobuf wire|0、1、2、5 类型，字段编号与载荷区间，完整嵌套候选。未知编号不命名，非法尾保留前缀|
|MessagePack、CBOR、BSON|整数、浮点、字符串、二进制、数组、对象及部分扩展类型。键重复按出现次序保留。未知类型与不支持的长度编码标出位置|
|Android AXML|字符串池、命名空间、元素、属性、资源编号、文本和未知块。原始引用与字符串对应节点同时保留|
|Java Object Serialization v5|静态解析描述符、对象、数组、句柄、引用、重置与块数据子集。无类加载或实例化|
|声明式布局 v1|顺序字段，大小端，8/16/32/64 位整数、32/64 位浮点、UTF-8 和原字节。长度为常数或先前整数，规则本身随证据返回|

### 即时通讯布局与对照 · G21

以下仅支持已登记的可读 SQLite。版本是本项目的布局规则版本，未核实客户端发行版。应用路径、内容匹配、同库外键、跨库线索四种依据独立记录。桌面在“系统与活动”下选中对应会话，点击“成员与发言”，可按名单、名单外发言、未见发言、离开记录、冲突、删除或撤回分别回查代表行。

|平台与规则|表、列与输出|限制|
|---|---|---|
|QQ 可读 msg / mr v2，Android 目录或兼容库|Friends、troop、troopmemberinfo、mr_*、msg、messages 与 MultiMsg。群、用户、备注、方向、序列、消息 ID、发言人、引用、附件、父转发人与子作者。JSON 指针或 XML 序号回父列|秒和 13 位毫秒按布局解释，原值保留。私有载荷、未知类型与坏转发入队。转发子项不列为本群发言|
|WhatsApp Android messages v1 与 msgstore v2|jid、chat、wa_contacts、message(s)、deleted_messages、group_participants、group_participant_user、message_media、message_quoted 与 messages_quotes。原 JID、键、收发方向、时间、系统、撤回、删除、引文与媒体|本地主键与原生消息键分开。多标记保留所有依据。无类型且仅有正文按推定标出。重名、孤立、重复目标不自动补人|
|WhatsApp iOS ZWA v1|ZWAMESSAGE、ZWACHATSESSION、ZWAGROUPMEMBER、ZWAMEDIAITEM。Z_PK、会话、发言人、方向、ZSTANZAID、Cocoa 时间、文件路径和大小|按布局区分 Android 类型。仅按直接外键，不推测本机账号，不支持密封数据库|
|Mattermost 兼容 SQLite v1，Android 或独立库|单复数 User、Channel、ChannelMember、Post、File。支持带下划线键，按频道、作者、线程、创建与删除声明、文件外键各取独立行|名单、发过言者与系统事件分开。File 只有经过唯一 Post 和唯一 User 才关联作者。文件创建者与发帖人矛盾另列。模板结果按独立运行保存|

跨库联系只在当前有效、同源父目录、同平台、同设备、同空间、同包、同账号及同类型键内核对。归属缺失只给候选，目标重复给歧义。联系人字段留在目标库，迟到 sidecar 立即使原链接失效。活动比较的成员与消息表读取覆盖随结果返回，表缺失不能以名单为零作结论。

### NTQQ、微信、鸿蒙与 IM 原值互查 · G20 / G21 / G22 · 3.35

[已实测证实] 下表仅描述 `services/daemon/forendock/mobile/` 中的可读布局和合成反例。布局号由本项目定义，没有采集真机或核定客户端发行版本。

| 来源与实现 | 可回查的字段和证据 | 不能据此推断的内容 |
|---|---|---|
| NTQQ / 1 · `qq_nt.py`、`routing.py` | `c2c_msg_table`、`group_msg_table`、`buddy_msg`、`group_msg`。按列名或 `40001/40002/40003` 取消息 ID、随机数、序列，`40010/40020/40021` 取会话类型、发送者 UID、对端 UID，`40033` 留作行内 UIN 声明，`40050` 为秒，`40093` 为昵称，另取 `reply_msg_id` | 同名数值列与命名列冲突时记录 `conflicting_columns`。只有 `uid` 时不能确定发件人。传统 QQ 和 NTQQ 分属不同的消息、联系人及成员作用域 |
| 身份和索引 · `qq_nt.py`、`app_tables.py` | `profile_info`、`buddy_list`、`group_member`、`uid_mapping`、`uid_uin_map`、`nt_uid_mapping_table`。同快照明确且唯一的配对生成 `uid_uin` 边，依据保留行定位、观察编号和两列名。普通 FTS 表和 SQLite FTS3/4/5 的内部内容行归 `fts_index/indexed`，按类型一致的消息键和会话建立 `indexes` | 不跨提交补人。缺对端时要求消息键唯一，对端冲突不能降级为只看消息键。词典和段表只进 `analysis.coverage.index_storage`，不累计发送量。没有内部内容表时不重建外部内容 |
| `elements` / `40800` · `qq_nt_elements.py` | JSON 元素、显式合并转发与 wire 段。段内 `45101` 取 UTF-8 文本，`45402/45403/45405/45406` 取文件名、路径、字节数及 16 字节 MD5。保存节点、字段和载荷区间。转发父行与子项分列 | `47401/47402` 只列引用候选。重复值保序，未知字段和错误线型入队。自动解释限 1 MiB，节点、元素和转发子项各限 4,096。一个父行含三个子项只计一次发送 |
| 微信 XML · `wechat.py::_project` | 直接子节点按原名投影，同名项保序，`xml_nodes` 按文档顺序记录 `xml_path`、属性、正文和尾文，重复下标从 0 开始。保留 `recorditem/recordinfo/datalist/dataitem`、嵌套 `refermsg`、转义和 CDATA 内的记录。拍一拍保留会话与每条 `record` 的 `fromUser/pattedUser/template/createTime/svrId` | 输入 1 MiB、深度 32、节点 4,096、节点描述 2 MiB。超限保留原列并告警。只有外层唯一引用可按同会话服务端 ID 连边，嵌套引文不触发二次匹配 |
| 微信资金 · `wechat.py::_payment` | `wcpayinfo` 保留 `paysubtype/feedesc/transferid/sendid/invalidtime/begintransfertime/pay_memo`。转账子型 1、3、4 分别标为 `initiated`、`receipt_confirmed`、`returned`，明确过期状态单列 `expired`。红包类型 2001 或无类型且子型 10001 标为 `red_packet` | 重复或未知子型不选末值。没有用本机时钟、备注或到期时间推定到账。卡片始终 `settlement_confirmed=False`，`ledger_voucher` 仅是凭据，独立已入账流水按交易键复算 |
| 微信非聊天记录 · `wechat.py::_social` | `SnsInfo/SnsComment/FavItemInfo` 对应 `social_feed/social_comment/favorite_item`，按列提取动态、评论、收藏和本地 ID，作者、来源、创建和更新时间、正文、URL、附件 MD5，并保留原列定位。移动端查询和桌面筛选可独立查看 | 不把社交 ID 当作聊天消息 ID，不增加 `primary_count`。表名相同且列布局不符不接管，同名虚拟表仅为索引 |
| NEXT · `context.py`、`harmony.py`、`apps.py` | `HARMONY_PACKAGES` 的 24 个包名与本地 `MYOS_02_Mobile_Report.md` §4.3 清单逐项比对。微信、QQ 和企微分别为 `com.tencent.wechat`、`com.tencent.mqq`、`com.tencent.wework.hmos`。9 个 QQ 和 27 个 Telegram 变体只给 `COMPATIBLE` 归属，冲突单列 | 包名仅为来源线索，未据此宣称 24 个专用解码器。系统共享库 `com.ohos.medialibrary.medialibrarydata` 归 `shared_media_domain`，与 `com.alicloud.hmdatabox` 分开 |

[已实测证实] `harmony.backup_document` 对最多 4 MiB、深度最多 64 的单个完整 JSON 对象核验字段。对于 `backup.json` 和 `backupinfo.json`，要求标量 `backupVersion`，还须有含合法包名的 `bundleInfos`、`ohosVersion`、鸿蒙系统标识或已登记 NEXT 包名与模块名组合之一。`backup_info*.json` 兼容带设备型号的旧布局，无扩展名 `backup_info` 保留设备与版本组合。排除安装包默认材料、显式 Android/iOS 系统版本、重复键、截断和尾接文档。EL1–EL5 明示的用户与路径中的实例、模块分别存证。三个同库实例通过 `ohos/100/instance/1`、`/2`、`/3` 隔离，描述文件的 `appIndex` 不直接绑定同名库。

[已实测证实] `structures.py::project_blobs` 给物理行的原始 BLOB 列附加 `fields.blob_structures[原列名]`，与 `analysis.structure` 共用自动解码。列长超过 1 MiB 时只给摘要、未读范围与复查入口。每行内联节点预算 256 KiB，超过预算按运行、观察和列名回读。告警保留总数和前 64 个异常节点号。字节区间左闭右开，相对当前 BLOB。嵌套文本的逻辑键路径只关联外层载体区间。

列码选择参考 [NTQQ 群消息表](https://raw.githubusercontent.com/QQBackup/nt_msg_db_util/master/db_docs/group_msg_table/summary.md) 与 [40800 结构](https://raw.githubusercontent.com/QQBackup/nt_msg_db_util/master/db_docs/c2c_msg_table/40800.md)。卡片样式参考[转账字段示例](https://github.com/wechatmu/wechatmu)和[红包 XML 示例](https://github.com/lefex/iWeChat/blob/master/MESSAGE.md)。公开样例只用于选择合成布局，验收依据见[回归索引](07_REGRESSION_TESTS.md)。

### 明文 MMKV 与嵌套载体 · G22 · 3.34

[已实测证实] `mobile/kv.py` 在已登记输入中识别 `mmkv/`、`.mmkv` 或同目录精确配对的 `<name>.crc`。原始路径与归档内逻辑位置隔离。普通文本、SQLite、ABX 和可校验的 LevelDB 不由目录名改派。检视入口为 `activity.get` 和 `analysis.structure`，可回读同一物理写入或指定 SQLite 快照、表、行、列。

|载体|实测范围与边界|
|---|---|
|MMKV 主件|小端 uint32 有效长度。记录声明区、实有区和填充区。兼容直接键流及 MiniPBCoder map 占位，判据保存在 `map_size_holder.basis`。键和值各用 varint 长度定位。累计解读 8 MiB、最多 131,072 条，校验仍覆盖实有有效区。截断、超限、高熵不可解释尾部按半开区间进队列。|
|伴随件|读取前 32 字节内的 CRC32、版本、序列与适用的长度字段。版本 0–4，v1 起有序列，v3 起才核对偏移 28 的长度。状态包括 `verified`、`crc_mismatch`、`size_mismatch`、`no_crc_sidecar`、`truncated_sidecar`、`unsupported_version`。长度冲突不扩读填充。无校验或不一致仍保留可定位写入。|
|KV 值与私有载体|保留原字节。仅附加严格文本、JSON、wire、二进制或 XML plist 结构候选。单个 KV 值自动检视上限 1 MiB，树超过 256 KiB 时留摘要和重读入口。结构视图新增 `plist` 和 `json`，跨载体最多 8 层、累计展开预算 16 MiB，仍受选区节点与深度限制。经解码的内层字节不作为原件偏移。|
|NSKeyedArchiver|识别版本 100000，保留 `$top`、`$objects`、`$class`、`$classname`、`NS.keys`、`NS.objects`、`NS.bytes`、`NS.string` 和 `NS.time`。支持二进制 UID 和 XML 单键 CF$UID。图遍历默认深度 32、节点数 4096，独立于物理 plist 索引。未知版本、类、循环、悬空引用和预算中断保留具体键路径与原因。|

格式依据见上游 [MMKVMetaInfo.hpp](https://raw.githubusercontent.com/Tencent/MMKV/master/Core/MMKVMetaInfo.hpp) 和 [MiniPBCoder.cpp](https://raw.githubusercontent.com/Tencent/MMKV/master/Core/MiniPBCoder.cpp)。合成写入器为 `scripts/gen_fixtures.py::g22_storage`。未核对真实客户端发行版。占位识别存在格式歧义，CRC 一致只证实字节校验关系。未做密文解读、当前状态重建、外部类执行或应用语义推断。

### G28 · 逻辑流

参考 libyal 的 [EWF](https://github.com/libyal/libewf/blob/main/documentation/Expert%20Witness%20Compression%20Format%20%28EWF%29.asciidoc) 和 [EWF2](https://github.com/libyal/libewf/blob/main/documentation/Expert%20Witness%20Compression%20Format%202%20%28EWF2%29.asciidoc) 说明。合成验证 EVF 原始及 zlib 块、EVF2 2.1 原始、zlib、bzip2 和重复模式，校验段顺序、表和声明摘要。不据此推定 LVF、变体、坏扇区填充值、加密容器的真实支持率。无整体长度或摘要的编号 RAW 无法确认最后一段，标记部分。FAT12/16/32 保留长名槽位置、短名字节、GBK 备选、DOS 原时间和文件逻辑到物理段的映射。

### exFAT 1.00

依据 [Microsoft exFAT 规范](https://learn.microsoft.com/en-us/windows/win32/fileio/exfat-specification) 读取主备引导区、活动 FAT、位图、大写表与目录集。记录原始槽、时间增量及 UTC 偏移字节、校验与分配状态。有效长度以外的逻辑字节按规范为零，另记 UNINITIALIZED 物理位置。清除 InUse 后只有重置标志可通过校验、原连续性和空闲状态均可核的范围才列为候选或片段。缺活动位图、损坏主引导或不支持的关键扩展明确报缺口。没有实现 TexFAT 事务回放。

### NTFS

[Microsoft 文件记录](https://learn.microsoft.com/en-us/windows/win32/devnotes/file-record-segment-header)、[NTFS 结构](https://github.com/libyal/libfsntfs/blob/main/documentation/New%20Technologies%20File%20System%20%28NTFS%29.asciidoc)。支持 3.x 布局子集。检查文件记录与 INDX 扇区尾替换值、MFT 记录位图、簇位图、目录父引用序列号和 $I30。保留文件名和标准信息的 FILETIME 数字串、命名流、硬链接、驻留和非驻留位置。驻留读到的替换字节可定位到修复数组。稀疏和未初始化尾按逻辑零读取。未使用记录和所指簇的空闲状态分开核验。没有回放日志、合并属性扩展记录、跟随重解析点、解释压缩和加密流，也未用镜像替代损坏的主 MFT。

### ext2 / ext3 / ext4

对照 [Linux 块映射](https://www.kernel.org/doc/html/latest/filesystems/ext4/ifork.html)、[目录](https://www.kernel.org/doc/html/latest/filesystems/ext4/directory.html) 和 [元数据校验](https://www.kernel.org/doc/html/latest/filesystems/ext4/checksums.html)。读取普通块组、直接及多级间接块、extent 树、位图、文件名原始字节、时间和扩展时标。符号链接仅保留记录，不跟随目标。脏卷按未回放盘面标注部分。没有支持 bigalloc、META_BG、内联文件、加密、压缩与 verity。

### 虚拟盘独立读盘范围

* [VHD](https://github.com/libyal/libvhdi/blob/main/documentation/Virtual%20Hard%20Disk%20%28VHD%29%20image%20format.asciidoc) 支持 v1 固定盘、动态 BAT 叶块和扇区位图。核对头尾及校验和。
* [VHDX 文件头](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-vhdx/39d641c2-093c-4d4a-8c9d-bd4b9fc2ff31) 与 [块状态](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-vhdx/01da203b-b3d7-487d-928b-22a460bbe177) 采用版本 1 的双头、区域、元数据和 BAT。仅处理无需日志回放的独立盘。未分配按零读并记录范围假设，未定义、部分分配、解映射与父盘依赖拒收。
* [QCOW2](https://www.qemu.org/docs/master/interop/qcow2.html) 可读 v2 / v3 活动表，含引用计数、零块、压缩和扩展子簇。拒绝需外部数据、后备盘、脏标志、加密或未知不兼容特性。内部快照未展开。
* [VMDK](https://github.com/libyal/libvmdk/blob/main/documentation/VMWare%20Virtual%20Disk%20Format%20%28VMDK%29.asciidoc) 可读 KDMV 1–3 稀疏区段、zlib 压缩、冗余表、流式页脚及明示的同目录 FLAT / SPARSE / ZERO 描述符。描述符置于有序 URI 第一位，不按内部路径探测磁盘。差分链不支持。

虚拟盘均以完整逻辑内容摘要和逐成员字节比对，不用签名识别替代。验证样本由独立写入器合成，未用商业产品或实物交叉验证。

### DMG

[UDIF v4](https://github.com/libyal/libmodi/blob/main/documentation/Mac%20OS%20disk%20image%20types.asciidoc) 解析 koly、XML 资源列表、mish、原始、稀疏、zlib、bzip2 和 xz 区段，核对数据区、逻辑分区及 [主 CRC32](https://pkg.go.dev/github.com/jetbrains/go-dmg-writer/internal/udif#MasterChecksum)。不处理加密、分段、非 XML 资源、ADC 和 LZFSE。保留区段编号、压缩位置与块内偏移。

### G28 · APFS 卷

依据 [Apple 文件系统参考](https://developer.apple.com/support/downloads/Apple-File-System-Reference.pdf) 与 [libfsapfs 校验和说明](https://github.com/libyal/libfsapfs/blob/main/documentation/Apple%20File%20System%20%28APFS%29.asciidoc) 验证对象头、Fletcher 校验、检查点、对象映射、B 树和目录记录。读取未加密 v2 活动卷上的普通文件数据流，保留 XID、卷、文件 ID、目录记录物理位置、纳秒时间戳与内容区间。相同内容可以有多个目录记录。测试仅覆盖合成容器和嵌入 UDIF 的同一布局。

不解释加密卷、密封卷、Fusion、压缩资源分叉、快照文件树、空间管理器或历史删除。不把当前树的文件区间当作空闲块分配证明。异常对象、未知特性和无法确认的空洞分别列在扫描问题中。

### G30 · 文字与原始位置

| 输入 | 支持与约束 |
| --- | --- |
| 图片 | 读取经典 TIFF 的两种字节序、JPEG 标记和 EXIF、PNG 的 eXIf / 文字、BMP 和 GIF 尺寸。大值按偏移引用。首帧按显示方向，百万分比半开矩形附像素位置。 |
| 录音与容器 | [RIFF](https://learn.microsoft.com/en-us/windows/win32/xaudio2/resource-interchange-file-format--riff-) 的单个 data 块，PCM、浮点和受支持的扩展格式，样本对齐后计算物理范围。[ID3v2](https://id3.org/id3v2.4.0-structure) 2.2–2.4 文字帧与其他帧位置，整段去同步与压缩有明确错误。 |
| 文件关联 | 已登记的 UTF-8 [SubRip](https://loc.gov/preservation/digital/formats/fdd/fdd000569.shtml)、[WebVTT](https://www.w3.org/TR/webvtt1/) 和 [TSV](https://tesseract-ocr.github.io/tessdoc/Command-Line-Usage.html)。保留空白、标记、来源 URI、单元字节位置与异常；时间和页面越界不发布文字。仅凭关联不能证明字幕属于该媒体。 |
| macOS 原生 | [Vision](https://developer.apple.com/documentation/vision/vnrecognizetextrequest) 首帧最长边 4096，关闭语言校正。macOS 26+ [SpeechAnalyzer](https://developer.apple.com/documentation/speech/speechanalyzer)、[SpeechTranscriber](https://developer.apple.com/documentation/speech/speechtranscriber) 仅允许已安装语言，从 WAV 文件读入。保留有理数起止时刻和可用的词级范围。 |
| 工具中心 | Tesseract 仅收可确认未旋转的首张图片，保留 TSV。通过固定的 [ffprobe 模板](https://ffmpeg.org/ffprobe.html) 读取 WAV、FLAC、Ogg、ID3/MP3 与 ftyp 容器的标签、节目版本、章节和音视频流；仅文件协议。两种第三方模板均只做模拟运行器验收。 |

### 定位和相似图

EXIF 有理数、方向、经纬度、定位时分秒、日期、拍摄时区与亚秒分别保留。无时区记录可核对位置，未补系统时区。移动 Android 位置和媒体、iOS Photos 位置可按来源回读。`scope=all` 合并时间索引，包含 UTC 和本地表示，原字段可直接定位。桌面位置视图不加载网络地图，不换算坐标系。未声明坐标系时只和同一文件、设备、用户空间及同类来源作图。

PNG、BMP 和已支持的基线 JPEG 使用 9×8 水平亮度梯度，给出 64 位汉明距离，纯色或无法计算时按 SHA-256。零距离不等于同一文件。媒体结构探查对 IFD 重复引用累计转译至多所属 TIFF 段字节数的四倍，之后仍保留物理区间。重叠目录、RIFF 多个数据块和越界时间显式报错，分数秒末尾按实际采样帧定位。

## 3.39 · 主机、服务器与本地 AI

[已实测证实] `analyzers.VERSION` 参与 `engine.ProcessingCore._parse` 的缓存键。下列 #03 实现保留[独立验收的事件号、表名清单和反例](10_HOST_SERVER_P0.md)。时间索引按秒和纳秒排序，`analysis.timeline` 允许起止端点相同，记录可按 ID 回到 `analysis.detail`。

| 证据源 | 解析范围与位置 | 有界行为 |
|---|---|---|
| `native/evtx.py` | 文件、块头与记录区 CRC，记录长度和尾本。直接流、模板复用、嵌套替换，`Event/System/EventID`、`provider`、`channel`、`computer`、SID、保序的 `event_data_items` 和分层 `user_data`。`offset` 指向记录，头部 `+16` 为 FILETIME | 4096 块、4096 条、序列化行 16 MiB。坏块与未知类型分开报告，4104 分片保持原样 |
| `native/remote_control.py` | ToDesk、向日葵、AnyDesk 配置与日志，TeamViewer 双向连接表。原节名、重复项、行号、动作、对端、传输路径和唯一会话配对。`timeline.time_fields` 单独核对起止时区 | 配置采样 1 MiB、8192 项。日志输入、输出各 8 MiB，50000 行、单行 16384 字符、2048 条观察。无时区保留原文 |
| `analyzers/server.py::_Tables` | 宝塔 `default.db/system.db/backup.db` 与 `1Panel.db/core.db`。`BT_TABLES` 21 个表名，`ONE_TABLES` 30 个，各映射 17 种后缀。通用库需表列共同印证。保留表名、列名、原行、可用的主键和提交位置 | 每表 200 行，每库 3072 条、8 MiB，`panel_partial.issues` 指明缺口。时间线只收有对应语义的操作、登录与任务创建时刻 |
| `analyzers/computer.py::local_chats` | Ollama、Open WebUI、Cherry Studio、Chatbox 的可读 SQLite 布局。保留会话、标题、消息 ID、角色、模型、正文、原始调用、来源行、列和 `json_pointer`。跨会话重号保留未关联调用 | 每表 2048 行、8 MiB，消息索引 2048 条，消息和调用展开共 8 MiB。序列化超过 2100 字节的消息另经 `derive` 写入 `ai-chat-long.jsonl` |

### NTFS 日志与时间线

[已实测证实] `analyzers/computer.py` 仅按独立文件名 `$J`、`$UsnJrnl`、`$UsnJrnl:$J`、`$UsnJrnl:$J:$DATA` 分派。`disk/ntfs.py` 对卷内 `$Extend/$UsnJrnl` 的 `$DATA:$J` 核对活动 MFT、父序号、目录索引、位图与分配冲突。以 [USN_RECORD_V2](https://learn.microsoft.com/en-us/windows/win32/api/winioctl/ns-winioctl-usn_record_v2) 和 [USN_RECORD_V3](https://learn.microsoft.com/en-us/windows/win32/api/winioctl/ns-winioctl-usn_record_v3) 为布局依据。

- `native/usnjrnl.py` 按 4096 字节逻辑页读取，允许跨物理片段。记录起点与长度按 8 字节对齐，头部至少 60/76 字节，文件名偏移按 2 字节对齐且位于头后，长度 2–510 字节且为偶数。只解码记录范围内的 UTF-16LE。
- `usn_record` 的 `file_ref/parent_ref` 保存低 48 位记录号、接续 16 位序号和原始 `raw_hex`，V3 保留完整 128 位。`usn` 与 `logical_offset` 分开。`reason_mask/reasons` 包含创建、删除、新旧名、数据覆盖、扩展、截断、属性、安全变更与关闭标志。原始掩码保留未知位。`file_attributes`、`filename`、`filetime`、`timestamp_utc` 与 `epoch` 可逐条核对，时间线只索引一次 `epoch`。
- 流内 `logical_offset`、逻辑盘 `image_offset`、分段 `physical_offset` 与 `spans` 分层保存。编码块需结合 `codec`、块内位置和来源段复核。`history` 的 `USN_SUMMARY/USN_RECORD` 与 `issues` 可按 `entry` 查询。累计空洞超过 1 MiB 时保留 `USN_STREAM/USN_RUN`，不计算整条稀疏流的文件哈希。`disk/jobs.py::_publish_journals` 在分段复核后发布 `USN_INDEX`，JSONL 的实体 `offset/line` 指向派生索引，原盘字节位置留在行内。日志为空或最终分配有争议时不发布该索引。

### 注册表

[已实测证实] `native/hive.py::Hive` 在原 `regf/hbin` 校验和键路由上增加下表分支。每 Hive 的 4096 条、4 MiB 输出预算优先保留原有身份、启动和 SAM 行，深层痕迹达到上限时 `trace_partial` 指向首条未收录位置。时钟字段通过 `timeline.FIELDS` 注册。

| 目标 | 数据与时钟 |
|---|---|
| `ControlSet*\Enum\USBSTOR\<class>\<instance>`、`MountedDevices` | 设备类、实例、序列号、厂商、产品、版本和 `FriendlyName`；挂载点、原始字节、MBR 磁盘签名及分区偏移、DMIO 分区 GUID 或可辨的设备路径。`last_write` 仅指所属键最后写入 |
| `Software\Microsoft\Windows\CurrentVersion\Explorer\UserAssist\{GUID}\Count` | 原值名与 ROT13 结果、运行计数原值。16/72 字节布局分别在 +8/+60 读取最后执行 FILETIME，计数在 +4。参照 [UserAssist 布局](https://github.com/fox-it/dissect.target/blob/main/dissect/target/plugins/os/windows/regf/userassist.py) |
| `ControlSet*\Services\bam` 与 `dam` | `State\UserSettings\<SID>` 或 `UserSettings\<SID>` 下的可执行路径及起始 8 字节 FILETIME。与 UserAssist 共用 `last_execution_utc`，零值或越界值不入线 |
| `ControlSet*\Control\Session Manager\AppCompatCache` | Win10/11 `10ts`，记录从 0、0x30 或 0x34 开始。核对长度、非零 CRC32、UTF-16LE 路径与 `modified_utc`。每值最大 1 MiB，每 Hive 累计缓存输入 4 MiB。REGF 1.5+ 的 `db` 段按 16344 字节映射，跨段用 `record_ranges/filetime_ranges`。参照 [ShimCache](https://github.com/fox-it/dissect.target/blob/main/dissect/target/plugins/os/windows/regf/shimcache.py) 与 [REGF 数据分段](https://github.com/libyal/libregf/blob/main/documentation/Windows%20NT%20Registry%20File%20%28REGF%29%20format.asciidoc) |

### Android Sparse

[已实测证实] `native/headers.py` 优先识别 `3A FF 26 ED`，`disk/sparse.py::AndroidSparse` 通过 `virtual.Mapped` 复用 `source.Image`。文件头主版本 1，文件头 ≥28 字节，块头 ≥12 字节，块长为 4096 的正倍数且 ≤1 MiB。最多 1000000 个块头、4096 个校验点。总块数、物理尾部和每块的总长度必须吻合。布局参照 [AOSP sparse_format.h](https://android.googlesource.com/platform/system/core/+/refs/heads/main/libsparse/sparse_format.h) 与[读取器](https://android.googlesource.com/platform/system/core/+/refs/heads/main/libsparse/sparse_read.cpp)。

- `0xCAC1 RAW` 直读物理字节，`0xCAC2 FILL` 按起点模 4 旋转填充值，`0xCAC3 DONT_CARE` 只在读取窗口中返回零。`0xCAC4 CRC32` 不占逻辑块，逐点核对包括零区的累计逻辑前缀，文件头非零 `image_checksum` 另核全盘。
- `disk.scan` 以同一逻辑流核对 CRC32 与 SHA-256。`disk.contents` 的 `summary` 记录 `chunk_counts/crc32_chunks/logical_crc32/verified_crc32_chunks`，`extents` 记录块物理位置。`disk.materialize` 在核对指纹、分段和输出摘要后通过 `CaseWorkspace.derive` 登记单件。

### macOS 离线仿真

[已实测证实] `simulation.py` 调用 `disk.source.open_image` 逐段核对前后指纹和 SHA-256。`disk/preflight.py` 在临时目录索引中复用 `volumes.layout/scan`，只查目标成员，不自动提取文件或写入扫描作业。支持 RAW、编号段、EWF、QCOW2、VMDK、VHD、VHDX、DMG 与 Android Sparse。VMDK 外部分段取已成功扫描的显式顺序。`vm.detail` 再核输入集合与 JSON、VMX 摘要。

- GPT、MBR、superfloppy 分开报告。记录 ESP、MBR 主分区活动标志与 `bootmgfw.efi`、`BOOTX64.EFI`、`BOOTAA64.EFI`、`BOOTIA32.EFI`、`grub*.efi`。Windows 内核/EFI 的 PE Machine 识别 `0x8664/0xAA64/0x014c`；Linux 的 `/sbin/init`、`/bin/sh`、`/usr/lib/systemd/systemd` 根据 ELF 编码、位宽与 `e_machine` 识别 62、183、3。优先系统二进制，其次 ESP 引导文件。同级不能唯一判断时用 `fallback_default`，多架构同时标 `arch_conflict`。
- `aarch64` → `qemu-system-aarch64`，Apple Silicon 上标注 `hvf` 候选，其余用 `tcg`。x86 及保守回退走 `qemu-system-x86_64`。`hive.storage_drivers` 从 `Select\Current` 选定唯一控制集，读取 `viostor/vioscsi/stornvme/storahci/iaStorV/LSI_SAS/pciide/intelide` 的 DWORD `Start`。`viostor` 不为 0 或缺失时提示 `virtio_driver_not_boot_enabled`，依已启用驱动推荐 SCSI、NVMe、AHCI 或 IDE，无法确认时不拼接磁盘设备。`fstab` 只采集来源列固定盘符。BitLocker/LUKS 明示需解锁。
- `vm.plan`、`vm.detail` 返回 `preflight`，`vm.list` 和 `vm.control` 保留分页与互斥锁语义。`plan.json` 严格小于 4000 UTF-8 字节。QEMU 的 [blockdev](https://www.qemu.org/docs/master/system/invocation.html) 在父盘与底层文件节点都设 `read-only=true`，保留 `-nodefaults -nic none`。VMX 禁用网卡和共享目录，使用独立非持久链接子盘。

### 自定义 SQLite 模板

[已实测证实] 案件内按类型编码键在私有临时表建立只读来源的关联索引，保留计数和两个反例。只在目标唯一时输出关联。模板应用按 512 条或累计 4 MiB 分段。单基表重建索引后从上次确认的位置继续，多基表重放并验证已有分段摘要。独立内存辅助函数仍有 50,000 行上限。模板预览只展示前 20 个基表观察，计数、关联和膨胀检查遍历所有命中行。后台回执分开报告本次复用和原发布摘要，预览不替代正式观察。

### 未知库 · 原名匹配和发现

候选表各自最多采 128 行，字节预算为 8 MiB 和 128 MiB 除以表数两者的较小值。仅候选分析取样。私有 SQLite 临时索引保留同类型原值的重合统计，join_search_partial 和 partial 分别说明候选范围和采样范围。后台 discover 用已绑定输入的任务编号分页，跨研判版本需重新发现。桌面选择候选表可按列起草、撤销或编辑。table_name 与 table_pattern 二选一。名称含特殊字符时用 {"table":"名.单","column":"字段.1"}，基表列可以省略 table。嵌套提取时允许 {"column":{"column":"字段.1"},"json_path":"/x"}。普通字符串短写仍只接受原有标识符语法。

### 通用分隔表 · delimited-source-1 / handoff-3

[已实测证实] 平台无关。CSV、TSV，及交接清单中列序已明确的文本 BCP。UTF-8、UTF-16 LE/BE 和 GB18030 已覆盖，编码和分隔符可随交接声明。BCP 引号按普通字符保留。CSV 逗号、分号及制表符支持自动判别，竖线与 SOH 需声明。BCP 不含定长二进制布局。表头需能解码，逻辑行最多 16,384 列，字段投影共用 4 MiB 预算。文件末尾引号未闭合时，剩余字节归入损坏字段，不擅自拆出看似正确的后续行。没有据此认定任何厂商版本通过。

### 报告 · XLSX

在案件导入和清单交接中，按 workbook.xml、workbook.xml.rels 定位关系，XML 逐项读，临时 SQLite 按序存放共享字符串。支持多表、稀疏列、省略地址、共享及内联文本、UTF-8/16、合并范围和精度风险标识。校验成员 CRC 及完整长度后，若后续结构损坏，先保留已闭合的项并登记缺口。重复或空标题的额外值按列字母保留。异常引用不作为正文。`parse_xlsx` 仍是一次性小文档接口，资源超界报错。

### 内容分派

原生文件类型不动。工作表须检查真实 ZIP 中央目录的工作簿、关系目录，再交正式读取器。可识别未命名 Telegram Desktop 会话、消息字段齐备的 JSON/JSONL、含消息列和等宽数据行的 CSV/TSV。解析运行摘要保存 `format_hint.format/basis/version`，原路径、所在归档和派生坐标独立保留。当前试探预算为前 64 KiB。列不完整、表头过长或无标题不能据此自动定性，可用显式交接清单。无厂商版本结论。

### 3.40 · Dispatch #05 / #06 合成支持矩阵

[已实测证实] 以下为每组已验证的子集。详见 [#05](11_P1_DB_BROWSER_WXAPKG.md) 和 [#06](12_P1_WINDOWS_MOBILE_ENTERPRISE.md)，源码根目录 `services/daemon/forendock/`。

| 入口 | 结构与输出 |
| --- | --- |
| `native/offline_db.py` | Redis RDB/AOF、MySQL Binlog/SDI/索引页、PostgreSQL 堆页和控制文件 |
| `native/desktop_browser.py`、`native/wxapkg.py` | 浏览器访问、书签、下载、扩展结构、公开交易、微信小程序成员和配置。修正非字符串类型诊断及同一赋值内的 URL、AppID 识别 |
| `native/windows_artifacts.py`、`analyzers/computer.py` | SCCA 17/23/26/30 和 MAM 两种头，`prefetch_entry` 引用与时间槽，`recycle_bin_entry` v1/v2 载荷配对，`shortcut` 卷、UNC、Tracker 与环境目标 |
| `mobile/vendor_backups.py` | ADB 1 至 5、MIUI 短头与 feature 头，可读 TAR、zlib TAR、MIUI ZIP 的成员派生。小米、华为、OPPO、vivo 清单和 OPPO 保护头。`mobile_backup_container` 与 `mobile_backup_packages` 分页 |
| `mobile/enterprise_im.py` | 钉钉、飞书或 Lark、企业微信的 17 个候选表名。按列证据识别组织、成员、部门、会话、消息和附件。`im_scope` 约束跨表与 WAL 关联，缺明文头时报告 `ENCRYPTED_DATABASE` |

### HTML 静态导出

可读静态表格、message 和 card 块、带 data-message-id 属性的行块、href/src/poster 及相对附件。支持 UTF-8、UTF-16 BOM、GB18030 和显式报告编码。覆盖重复及空标题、无标题但由清单声明列的表、隐式闭合和嵌套块。遇到脚本、样式、标签属性、解码或边界异常保留已闭合记录，登记缺口。无客户端脚本执行、样式还原或外部链接加载。交接版本 handoff-5。


### 3.41 · Dispatch #07 静态解析范围

| 来源 | 已覆盖的结构与回查方式 |
| --- | --- |
| [已实测证实] `native/ese.py` | 4/8/16/32 KiB 页、MSysObjects、固定/变长/标记列和未压缩分段长值。`srum_id_map` 仅在当前文件内关联 `srum_network_usage`、`srum_app_resource`。OLE DATE 与 FILETIME 分列记录来源 |
| [已实测证实] `native/cfbf.py`、`native/windows_artifacts.py` | MS-CFB v3/v4，DestList 1/3/4，十六进制流关联同文件 LNK，缺损时保留条目和告警 |
| [已实测证实] `native/hive.py` | 新旧 Amcache 文件清单、程序清单、TypedPaths 数序、RecentDocs 子键 MRUListEx、BagMRU 驱动器和短/长名。时间语义为所属键写入 |
| [已实测证实] `native/containers_weblogs.py` | IIS W3C 动态列/日期、Common/Combined 显式偏移、物理行和状态分布。Docker 仓库、镜像配置、目录不透明和目标遮蔽标记 |
| [已实测证实] `native/manifest_yaml.py`、`entities.py` | 安全 YAML/JSON 子集、kubeconfig、Pod、Deployment、StatefulSet、DaemonSet、Job、CronJob、Service、Ingress。关联可区分无选择器、无结果、唯一、多结果和覆盖不足 |
| [已实测证实] `mobile/whatsapp.py`、`mobile/android_files.py`、`mobile/android.py`、`mobile/ios_system.py` | 地点、名片、编辑和通话独立记录，Wi-Fi 网络和认证项存在性，GPS 与蜂窝分源，剪贴板与通知不计入已发送消息 |
| [已实测证实] `disk/vss.py`、`disk/jobs.py`、`simulation.py` | 卷头、类型 2/3 目录项、类型 4 存储头，派生 `vss-records.jsonl`。QCOW2 v2/v3 和文本/内嵌 VMDK 描述符的本地单层父链预检 |

[已实测证实] [字段、限额与负例](13_P1_SRUM_CONTAINERS_MOBILE_VSS.md) 按样本和入口分项给出。长记录通过 `analysis.detail` 回读，卷影同时保留分区坐标和逻辑镜像坐标。
