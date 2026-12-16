# 02　手机取证与恢复能力审计

> **版本范围**　主体依据分析器 3.21。13:53:49 工作区快照的分析器为 3.22。S13 的可见范围已经变化，见[双版本逐字段对照](05_DATA_MODEL.md#current)。两版重跑 S3、S4、S9–S12、S14–S17，关键观察一致。

**基线**　2026-12-15 · `main@7e91e11`。本篇把能否进入处理链、能提取什么、能否解释含义、能否回到原件分开判断。评级、独立样本口径和逐项 ID 见 [01 能力矩阵](01_CAPABILITY_MATRIX.md)，计量与补充试验见 [06](06_PERFORMANCE_AND_TESTS.md)。下文 `D/` 指 `services/daemon/forendock/`，`M/` 指其 `mobile/`，`N/` 指其 `native/`，`A/` 指其 `analyzers/`，`T/` 指 `tests/`，`F/` 指 `apps/desktop/src/`，行号基于上述提交。

**本篇导航**　[结论](#key) · [分派](#routing) · [三平台](#platforms) · [应用](#apps) · [Telegram](#telegram) · [格式和未知应用](#formats) · [SQLite恢复](#sqlite) · [多源](#fusion) · [混合库与备份](#s12) · [保真](#fidelity)

**试验定位**　[微信 FTS](#s17) · [Telegram TL](#s16) · [自然删除](#s03) · [历史上限](#s14) · [容器](#s09) · [多格式回流](#s10)

<a id="key"></a>

## 一、对下一阶段架构最重要的判断

1. **已经有真实解析代码的链条**包括未加密 SQLite 及已登记 WAL 的一致快照、若干聊天表的投影、部分 Telegram TL 对象、桌面导出与表格报告、重复观察对账、字段追溯和裁决后答案失效。可复用这些模块。没有独立真机、版本矩阵或历史赛事原包验收，最高按 L3。
2. **优先核对这批数据是否仍然有效。** [S15](05_DATA_MODEL.md#s15) 在非空回滚日志后到、重解析出现警告时，发现先前的消息和已提交题仍可用，严格报告也能导出。其次再看范围和归属。 文件入库、解析成功、当前消息齐全是三个独立判断。合成试验 S1 在没有包名的普通库仅用 `messages_v2` 即被归为 Telegram。无平台信息的 `result.json` 仅有消息数组也进入该族。S2 观察到同一成功任务中一个来源有截断标志，另一个来源无移动运行。只看主任务绿色状态会漏判。
3. **手机系统痕迹明显弱于聊天和报告。** 有路径归属和部分系统配置，有 iOS 文件映射与相册，有鸿蒙 KV 事件投影。尚无完整 Android 用户生命周期、系统通信三件套、iOS 全套系统库或鸿蒙设备备份恢复。应用包内数据与离线用户数据必须分开计算。
4. **“恢复”要先定证据等级。** 明示删除字段、两次提交间消失、页内可识别单元、孤立可读字串、完整原文件各有不同证明力。现有实现跨到了结构化单元和提交历史。不能从本次证据推导完整删除消息恢复率，更不能从文字线索认定用户操作或找回原图。
5. **一条观察的原字段保留不等于整库、整文件或所有查看入口都无损。** `N/database.py:19–34,72–85,126–136` 在提交版有表列过滤，`N/media.py:116–155` 在提交版有 ABX 值替换，移动表读取是另一条路径。报告不复述任何真实字段值或认证材料。

<a id="routing"></a>

## 二、实际入口与覆盖判读

`case.import → D/service.py:69 → D/engine.py:153,484–555,560 → AnalysisGraph → A/__init__.py:22–90 → A/mobile.py:221–271`。普通文件以魔数和相对路径分派。可识别、无需头修复的 SQLite 先经 `_database`，再把只读快照交给 `M/apps.read_database` 和其余赛道分析器。修复头的 SQLite 在总分派中先走单独结构检查，不应推断与普通库拥有相同覆盖。报告、Plist、HAP、配置经各自分支。`D/dependencies.py:69–233` 用已登记同目录、同容器逻辑路径或指定的媒体根建立依赖。导入单文件会失去相对路径前缀，导入同一层级文件夹更利于保持上下文。

`Batch.add → _publish → ctx.on_publish → MobileStore.publish_run → MobileService.inventory/messages/history/diff/trace`。`M/observations.py:74–150` 为每一行保留 `raw_fields`、计算字段、定位符与关系。每源最多 20,000 观察，内容和细项共享 64 MiB、200,000 项，表扫另有 24 MiB 配额。实体卡片只显示摘要，iOS 映射和页候选各取前三项。现行源见 `mobile.inventory`，无观察、无历史、无摘要的文件可完全不出现。文件总数以 `vfs.list` / `manifest.get` 为准。检查队列、`partial`、`incomplete_index` 和 `warning` 后才能解释“没有找到”。

### 2.1 归属是提示，解析器有优先级

- `M/context.py:11–110` 识别 11 个包标识，分为 Telegram、微信、QQ、WhatsApp、Mattermost 五族。用目录中 device/phone 前缀、数字 account、user/user_de、primary、分身、clone/dual/parallel 及 AppDomain(-Group) 推断。未知值保持 unknown 或空串。目录标识未经系统账户表验证，工具名、版本默认空，导出范围默认 unknown。
- `M/apps.py:70–138` 先看 Manifest.db + Files，再看 ZASSET、鸿蒙、通知或缓存路径、报告表，然后依次为 Telegram、WhatsApp、微信、QQ，最后按表名找线索、报告或给出候选表。多个分支会直接 return，混合库可以被前一类型截获。`cache4.db` 与目录片段 `cache` 的意义不同。路径标签、包名、版本三者不要混用。
- `M/observations.py:60–88,132–138` 仅用已提供的同源、无歧义相对路径解析附件。`D/dependencies.py:22–43,160–220` 自动媒体依赖主要覆盖 Photos.sqlite 及符合条件的文本/表格报告。普通聊天库中的路径并不保证能得到同目录实际文件。S1 在同一批导入里，微信路径有附件条目但未映射，Desktop 路径映射出 URI 和摘要。不能仅检查“有 attachment 字段”。
- `M/service.py:18–44,53–85,131–172` 分页返回摘要，单逻辑行过长时按 JSON 片段拆分。先按 row_index、part 和 last 复原再统计，不能把片段、卡片、观察和实际消息混为一谈。

<a id="platforms"></a>

## 三、三平台系统级能力

### 3.1 Android

| 需求与矩阵 ID | 证据及可使用范围 | 不能据此认定 |
|---|---|---|
| AND01–05 系统与包 | `A/mobile.py:229–243` 从首 65,536 字节取 build.prop 的 ro.product、ro.build.version、fingerprint、时区前缀，值至多 200 字符。普通 packages.xml 安全 XML，最多前 500 个直接 package 子元素，仅 name/version/codePath/ft/it/ut/userId。S1 确认实际产生两类实体。 | 未见 packages.list 语义、卸载史、完整安装和更新事件链。原值时间需核对编码，userId 也不能直接当设备所有者。 |
| AND04、FMT03 配置与 APK | `N/media.py:43–187` 解 ABX 字符串池、数值、属性与元素，派生 decoded.xml，计重写次数。`N/archives.py:54–131,243 起` 从安装包 AndroidManifest.xml 或 AXML 取包和权限。`A/binary_program.py:191–220` 读 DEX 统计。 | ABX 版 packages.xml 不走普通包记录分支。ABX 32 MiB 上限、层深 256、每标签 256 属性、百万事件，忽略若干标记。提交版替换部分值，工作区版 S13 未替换。独立 AXML 识别不代表通用资源解析。 |
| AND06–09 多用户、分身、应用归属、偏好 | 目录匹配可保留主空间与非零用户。`T/test_mobile_acceptance.py:599–626` 同昵称、两个空间、长文本型 ID。可读 ABX 或另行查看 XML。 | 没有用户清单关联、分身厂商配置验证。`M/apps.py:25,50–56` 的 preferences XML 路径会将平台设为 harmony，常见 shared_prefs 目录未专门分派。S1 实测无该偏好实体。 |
| AND10–15 DB、缓存、通信、通知 | 可读主库走下文 SQLite 链。`M/ios_harmony.py:171–182` 依据路径/表名标为 notification_only 或 cache_only，提取若干正文字段，状态 partial。Plist 另按类型建行。 | 缓存、推送不能充当发送、接收、撤回的证明。未见 Android 通讯录、通话、短信系统库专项解析。 |
| AND16–22 使用、历史、下载、Wi-Fi、位置、媒体、时间线 | `A/mobile.py:242–243` 识别 dropbox 下 system_boot/restart 与 13 位毫秒。通用图像 EXIF、文件元数据和跨赛道时间线可复用。 | 未见 UsageStats、浏览器历史、DownloadProvider、Wi-Fi、持续定位、MediaStore 专用表或全系统日志整合。GPS 单点不等于设备轨迹。 |

### 3.2 iOS / Finder

| 入口 | 实际实现与核验 | 缺口 |
|---|---|---|
| IOS01–06 备份 | `M/ios_harmony.py:30–69` 查 Manifest.db.Files 的 fileID/domain/relativePath/flags/file。校验 SHA-1(domain + 连字符 + 路径)，从已登记 40 位文件名匹配根或两位分片。仅一个候选才赋 mapped_uri。`T/test_dependencies.py:63 起` 检查晚到和替换。 | name_verified 与 mapped_uri 独立，匹配成功须另看校验结果。未见按整个备份重建目录、将哈希负载统一重命名后重新分发，或加密备份恢复。AppDomain 与 AppDomainGroup 只提供域提示，未见容器 UUID 全量映射。 |
| IOS02–04、07–08 | Info、Manifest.plist 选取设备、产品、版本、加密标记、备份日期等，Status.plist 只走通用类型树。`M/formats.py:722–845` 预检 XML/bplist00，plistlib 读取、按键路径统计类型。`_file_metadata` 认 $objects 和 $top.root UID，回退索引 1。 | 根对象展开未提供通用 NSKeyedArchiver 的类型和引用图还原。Plist 上限 8 MiB，默认 4,096 节点、路径深度小于 64。S1 的 Status 字典只得到类型节点。 |
| IOS09、16–17 相册 | `M/ios_harmony.py:83–168` 读取 ZASSET、ZADDITIONALASSETATTRIBUTES、ZGENERICALBUM。依 Z_PK、ZASSET 和属性外键核对，冲突进队，未配对属性另存。保留不同来源文件名、大小、UUID、日期。用 Decimal 加 978307200，另判 0 ≤ 加入减创建 < 20 秒。 | 全文件/仅缩略图/仅元数据是已登记路径和非空检查，未核对像素身份，未还原相册完整成员图。无专门最近删除、云端或历史资产模型。普通 WAL 行历史可以另查。 |
| IOS10–15 通信和使用 | sms.db 名称影响平台分类。S1 在其 message 表写入一条合成记录，移动消息搜索零命中，通用 SQL 路径仍在。`T/test_mobile_acceptance.py:317–334` 仅证明缓存不会误升格。 | 未找到 Safari、短信、AddressBook、通话、Notes、系统使用痕迹专项规则。普通 SQLite 或人工模板属于另一项能力。 |

### 3.3 HarmonyOS

| 材料层次 | 可复核行为 | 限制 |
|---|---|---|
| HOS01–02、08 备份和路径 | backup_info 前缀按 JSON 记录存储，el1/el2、kvstore、扩展名等为线索。`T/test_mobile_acceptance.py:335–372` 检查备份字段与指针。 | backupVersion 是描述字段，不能作为已验证系统版本。未见成套备份恢复、用户与 bundle 安装域清单。 |
| HOS03–04 **安装包** | `A/mobile.py:28–109` 对 ZIP 形态 HAP/APP 预检，读前 256 项，单项 4 MiB、总 16 MiB、200 倍。module.json5、module.json、pack.info 取 name/type/bundleName/deviceTypes/mainElement。支持注释、单引号、未引号键、尾逗号等有限变体。 | 仅覆盖 JSON5 子集。此分支没有任意 APP 内 HAP 的多模块遍历。随包数据库和偏好只证明包内存在，不能认定用户行为。 |
| HOS05–07 **用户文件** | `M/ios_harmony.py:185–276` 递归 XML 叶、类型、索引与键路径。SQLite 头的 RDB 按普通表读，包内库派生为 arkdata-序号.rdb。JSON / SQLite 键值允许内嵌 JSON，UTF-8 BLOB 可试读。 | 没有原生分布式 KVStore 页引擎，实际支持限于可读导出及 SQLite。独立 preferences XML 1 MiB，8,192 节点。 |
| HOS09–10 系统与三方 | note/notes 标为笔记，按 event/action/type/status 或键名区分阅读、下载、缓存、预载。`T/test_mobile_acceptance.py:243–277` 获取字段后在测试端排序。 | verified_read_event 是代码枚举名。其依据可能只有 open/read 文本，未自动验证操作主体、前台使用及排序逻辑。 |

<a id="apps"></a>

## 四、应用专项解析全表

第 4.1–4.3 节的三个表按入口联读，覆盖平台、输入、版本、表字段、二进制、联系人/群/方向、消息、附件、未识别数据、定位和样本。**所有入口的应用版本范围和独立真机验证均为 U。** 已知包、构造器或表名不能替代应用发布版本。合成验证见对应测试文件、S1、S12、S16、S17。无专项的应用仍可导入文件，通用报告和映射模板不计作原应用专项。

### 4.1 入口、表和字段

| 入口 / 评级 | 平台、触发与表 | 实际列和投影 | 二进制与出处 |
|---|---|---|---|
| APP01 微信 L3 | Android 路径、iOS 兼容表、PC/Windows 路径提示。可读 SQLite，名称含 MicroMsg、微信包、talker 类列或 FTS 标志等。rcontact/contact/chatroom，message/messages/msg/chatmsg/Chat_*、含 fts 的表和部分虚表。 | username/chatroomname/wxid→昵称和备注。msgId/msg_id/localId/mesLocalId/entity_id/docid/id/msgSvrId，talker/strTalker/chat_id/username/aux_index，content/strContent/message/body/text/content_text，sender/fromuser、createTime、type、删除标志、imgPath 等。 | `M/apps.py:114–120`、`M/chats.py:84–174`。XML appmsg，未见专有二进制消息、密封数据库或语音格式解码。 |
| APP02 QQ L3 | QQ 家族或匹配 msg 特征、troop、MultiMsg、mr_*，再读 msg/messages、群表及上述变体。 | frienduin/troopuin/peeruid、troopname，msgid/msguid/msgseq 等，senderuin/senderuid、msg/msgdata、time，父转发人、目标会话、子作者及 child_index。 | `M/chats.py:177–249`。UTF-8 BLOB、JSON 或 XML 子项，最多 4 层找列表、2,048 子项。未见完整 QQ 私有二进制解码。 |
| WhatsApp，APP03 消息 L3、APP04 分类对账 L2 | msgstore.db、wa.db、wa_contacts、特征列或包名。jid/chat/wa_contacts 和 message/messages/deleted_messages。 | raw_string/jid、jid_row_id、chat_row_id、key_remote_jid、sender_jid_row_id、remote_resource、participant、key_id、timestamp、text_data/data/body、主键与状态分类。 | `M/chats.py:252–295`。同库字典关联。单独 wa.db 未自动与 msgstore 跨库拼联系人。无专用密封库或私有对象还原。 |
| TG01–06 Telegram | 见下一节各独立入口。 | 需区分导出明文字段、SQLite 列、TL 内部字段、第三方转述。 | `M/chats.py:13–81`、`M/exports.py:46–95`、`M/telegram_tl.py`。 |
| APP10 Mattermost L2 | Android 包名可识别，测试手工选 ChannelMember、Post、User、File 四表，两次预览再用 File→Post→User。 | ChannelId/UserId、Id/Name、Message、Path、PostId。当前群成员集合和历史发帖人由测试端分开计算。 | `M/context.py:17`、`T/test_mobile_acceptance.py:128–175`。未发现同名自动解析器或内置模板，离线可读 SQLite 条件下手配。 |
| APP11 小众应用 L2 | 已知和未知 Android 文件夹，或同结构 SQLite。示例 Delivery、动态账号表、媒体事件。 | 模板显式映射收件人、会话、正文、时间、附件及扩展字段。 | `T/test_mobile_acceptance.py:103–126,177–238`。这些包名和模板由测试端提供，产品没有附带相应的第三方应用插件。 |

### 4.2 消息语义和定位

| 入口 | 联系人、群成员、收发 | 普通消息与图 / 视频 / 语音 / 文件 | 引用、回复、转发、卡片、系统 | 编辑、删除、未识别与定位 |
|---|---|---|---|---|
| 微信 | 同库联系人和群名可配，群正文的“标识 + 冒号换行”可取作者。未还原完整成员表，未统一解释 isSend 或接收方。 | 正文可用，imgPath/attachment_path/filepath 为路径引用。未见图像内容、视频、语音或文件的微信专用重组。 | appmsg 读 title/url/des/type、refermsg 和 wcpayinfo，svrid 建引用，10000/10002 标为系统。无通用转发树。 | deleted/is_deleted/isDeleted 显式标志才升格，坏卡片进 layout_queue。没有专用改稿链。按表、键、行、原列核验。 |
| QQ | 群标识和名称、顶层发送人和子项作者，未建完整群员或双向关系。 | 明文和文件路径，未对图片、视频、音频重解码。 | MultiMsg 可展开并连父子。无通用卡片、引用与系统消息规范化。 | 不可读合并转发进队，普通未知字段留行中。未见编辑与删除史。子项可回到父行和索引。 |
| WhatsApp | 同库 JID 和会话、参与人，缺联系人跨库、完整群员及方向。 | 取常用正文列，无 message_media 等专项附件链。 | 系统状态枚举，未见专门引用、转发、网页卡片解码。 | 支持系统、用户、撤回占位、显式删除四类及各自主键。未知类型可能落入用户类，无改稿链。源表、键和行可查。 |
| Mattermost | 人工联表可配联系人、发帖者及分开查当前群员，不能据昵称推人。 | 按模板取正文，视频样例仅文件摘要映射，其他媒体同路径能力。 | 无预置引用、转发、卡片、系统解释。 | 无内置编辑删除模型。孤儿 FK 留 partial 和 unknown，联表字段可追至各自表键列。 |
| 小众 SQLite | 人工指定关系和方向。 | 需提供映射，附件按相对路径。 | 仅可配 JSON/XML 子路径及 extra。 | 无专项历史。表键、列和子路径保留，错误、缺列和孤儿另记。 |

**微信的计数边界。** `M/app_tables.py:37–67,83–108` 只将可验证的内部 FTS5 _content 存储映回列，外部内容等标记不可用。`M/chats.py:159–174` 使用同一解析批中的会话与消息键计去重摘要，只有唯一主记录时才建 indexes 边。保留物理观察，缺键保持独立，主表同键多行可能只贡献一个摘要键。跨文件自动匹配、删除或撤回不能由一个 FTS 命中推出。`T/test_mobile_apps.py:155–180` 和 `T/test_mobile_acceptance.py:599–626,705–735` 覆盖双空间、群作者、金额卡片、明示删除日和无图片正文的记录。支付卡固定 settlement_confirmed=false，到账需要流水。V13 中的删除日期与类型来自现成列和测试端日期筛选，未从缺失字节重建。

**QQ 与 WhatsApp 的分母。** QQ 顶层与展开条数分别统计，群表本身不能计为对话。WhatsApp 分类优先级为删除、撤回、系统、普通，按来源主键比对。`T/test_mobile_apps.py:181–207`、`T/test_mobile_acceptance.py:661–704` 检查父子和分类。只有报告总数时无法推出缺哪一条。

### 4.3 无专项或仅有邻近能力的应用

下表的 **无专项** 有统一含义。已沿 `A/__init__.py`、`M/context.PACKAGES`、`M/apps.read_database`、`M/chats.py`、`M/exports.py`、`M/reconcile.py:105–115`、`A/computer.py`、`D/builtins.py` 和 RPC 注册反向检索。没有找到适用平台/版本、专属表字段和对象解码，也没有该应用的联系人、群员、收发、普通会话、图/视频/语音/文件、引用/回复/转发、网页卡片、系统消息、编辑/删除、附件联接或专属记录定位。未匹配材料保留文件节点，可借用通用入口，不能保证转成观察或自动入未知队列。独立样本一律未验证。

| ID | 应用 | 专项结论 | 可另行使用的入口及边界 |
|---|---|---|---|
| APP05 | Signal | L0 无专项 | 只计已可读表或外部导出字段。 |
| APP06 | 钉钉 | L0 无专项 | V04 中自定义包名、Delivery 表和手工收件人不证明钉钉适配。 |
| APP07 | 飞书 / Lark | L0 无专项 | 可尝试显式模板，未见文档与消息关系。 |
| APP08 | 企业微信 | L0 无专项 | 普通微信分支没有企业身份、组织或特有库语义。 |
| APP09 | 支付宝 | L0 无专项 | 报告和凭证可送账目核算，未见支付宝库提取。 |
| APP12 | 浏览器 | L0 无专项 | 可读 SQLite 可查，时间转换器不解析浏览历史表。 |
| APP13 | 邮件 | L0 无专项 | 网络模块使用 email 包解析协议内容，未见邮箱、邮件库和会话线程解析。 |
| APP14 | 网盘 | L0 无专项 | 卡片 URL 和标题不能证明用户实际访问或保存文件。 |
| APP15 | 地图 | L0 无专项 | 图像 GPS 不构成收藏、搜索和路线历史。 |
| APP16 | 短视频 | L0 无专项 | 媒体相对路径不代表已还原观看、发布和评论。 |
| APP17 | 电商 | L0 无专项 | 账目核算不处理订单状态或物流链。 |
| APP18 | 笔记 | L2 条件式 | 鸿蒙 note/notes 的 title/content/data。SQLite 键列和嵌套 JSON。无跨端笔记模型、附件版本树或专有解码。 |
| APP19 | 办公应用 | L0 应用库专项 | `A/computer.py:258–297` 可查 OOXML 文件属性、批注与嵌入媒体。列为文件能力，未见应用账号活动库。 |
| APP20 | 其他国内外 IM | L0 未见其他开箱专项 | 仅就本提交的自动分派计。SQLite 人工适配单列 APP11，不外推未出现的客户端。 |

<a id="s17"></a>

### 4.4 S17　微信引用、草稿、FTS 与附件的五组对照

五个独立的临时案件使用同一结构的 `MicroMsg.db`，每库三条联系人或群名、七条主消息，表内同时有 msgId 和 msgSvrId。除对照项外，路径、群、主体、消息文本和发送时间一致。通过 case.import 走正常处理，分别比对批次摘要、物理观察、关系、移动列表和 trace。五次都成功，任务警告 0，输入前后指纹及 SHA-256 一致。

| 唯一变化 | 主行 / FTS 行 / 补充键 / 摘要去重数 | 实际影响 |
|---|---|---|
| 内置内容 FTS5，重复键与主表同为整数 | 7 / 2 / 1 / 8 | 一条 indexes 关系，另有一个仅索引键。可定位到虚表和对应 _content 表 |
| 同一 FTS5 的重复键改为等值十进制文本 | 7 / 2 / 2 / 9 | 没有 indexes 关系。两组在默认消息视图均为 11 项，其中含三条 rcontact。去掉三条身份观察后均为 8 项 |
| 外部内容 FTS5，内容表为 message，已构建索引 | 7 / 0 / 0 / 7 | 来源 partial，内部摘要标记 fts_content_unavailable。不能由零条推断没有索引 |
| 增加普通表 `drafts`，列为 msgId、talker、content | 7 / 1 / 1 / 8 | 普通行被赋为 fts_index，未定位到 _content。草稿专有词命中一条 user_message，状态 present |
| 上一组普通表仅改名为 notes | 7 / 0 / 0 / 7 | 同一关键词零命中，未产生该行移动观察 |

**计数与来源。** `M/chats.py:119–174` 的判断包括表名含 `fts`，恰好也匹配 `drafts`。该普通表没有 SQLite FTS 结构。主表和索引的局部键用带类型的序列化值，`M/reconcile.py:24–27,383–422` 的融合 ID 则将整数与相同十进制文本归到同一个字符串。报告数量时必须注明计算的是物理行、局部去重键、移动列表还是可确认发送的消息。此对照只证明给定结构存在误归类条件，不能推定真实微信必有该表。

**引用和身份。** 主行同时有本地键与不同的服务端键。两个 XML 卡片分别在 refermsg.svrid 填服务端键和本地键。两条都记 quote_reply，指向服务端键的 trace 没找到目标，填本地键的找到主行。内置 FTS 两组还找到对应索引行。`M/chats.py:122–155` 优先选 msgId，`M/reconcile.py:702–752` 依归一化键遍历关系。创建关系与找到被引用对象并不等价。另有一条群消息，前缀作者与 sender 原列不同，投影取前缀，原列仍在。同昵称仍对应两名不同联系人。错误 XML 记 partial，付款卡 settlement_confirmed 为假，显式删除和系统类型各一条。

**同图对照。** 取仓内生成器的合成 JPEG 放在数据库同目录，message 的 imgPath 指向它。附件行有路径，无映射 URI 和摘要。再放入同目录的 Desktop `result.json`，同一文件名作为 photo，重导后按摘要只命中 Telegram。`D/dependencies.py:22–43,160–191,207–219` 对报告类和 Photos.sqlite 建媒体依赖，普通数据库没有同样的附件输入集。`M/observations.py:60–72,129–139` 只在传入的已登记候选中匹配。文件确实存在与某条消息能按附件摘要找回是两个判断。

<a id="telegram"></a>

## 五、Telegram 五类来源和独立 TL 组件

### 5.1 每个入口能独立回答什么

| ID、输入与成熟度 | 可独立提取 | 不能独立保证 | 实证 |
|---|---|---|---|
| TG01 Desktop JSON · Import + Native · L3 | `M/exports.py:24–95` 接收单会话 messages 或 chats.list，保留会话 metadata。chat id/name/type、消息 id、from_id/actor_id、from/actor、发送/编辑 Unix 时间、text/text_entities 中富文本与链接、reply_to_message_id、service/action、file/photo/thumbnail 名称及指针。可映射已登记媒体。 | 未从桌面本地存储读取。没有完整联系人册、群员历史、收件人表、自动转发树、每次编辑原文、删除史或媒体内容重建。链接显示文字不自动成为网页标题。 | `T/test_mobile_apps.py:112–138`、S1。未知 type 分流 version_queue，保留原对象，JSON Pointer 定位。 |
| TG02 Android 可读 SQLite · Native · L3 | `M/apps.py:106–108` 认 messages_v2、cache4.db 或已知族 + messages。`M/chats.py:13–81` 查 users/chats/dialogs 的 uid/did/id、名称及部分身份 BLOB，查 messages_v2/messages/media_v2 的 mid/id、uid/did/dialog_id、data、sender_id/from_id、date、message/text/body。 | 只见可访问的库时才能执行。缺 BLOB 可回退明文。负 uid 单独只作 dialog，不能区分群和频道。未见完整成员表、专用附件缓存目录复原。选中不等于识别版本。 | `T/test_mobile_apps.py:77–111,350–372`、`T/test_mobile_acceptance.py:375–483`、S1。表、键、rowid、行、列和 WAL 坐标。 |
| TG03 iOS Postbox · L0 | 可识别备份文件、查看可读 SQLite/Plist。 | 未找到 Postbox 键空间、消息对象、索引及媒体关系解码。TL 模块没有与 iOS 消息存储衔接。 | `M/apps.py:70–138` 路由与源码检索，独立样本 U。 |
| TG04 TL 对象 · Native · L3 | Android data BLOB 的消息、动作、身份、文档、图片、网页、引用、转发及富文本子集，详见下表。 | 依赖预设 TL 布局。无单独通用 RPC 供任意 BLOB 调度。构造器号属于布局证据。 | `T/mobile_tl_cases.py:78–296`。 |
| TG05 第三方客户端 · L2 | `M/context.py:11–18` 将 org.telegram.messenger、其 web 变体、org.thunderdog.challegram、ph.telegra.telegraph 归为一族。兼容表会复用聊天分支。 | 无专门的第三方存储或版本适配。S1 的相同结构测试仅说明路由匹配。不能据此声称 Telegram X 或其他变体全量可读。 | S1 换文件名、负 uid、兼容 messages 表，可返回明文和 dialog 提示。 |
| TG06 题方报告 · Import + Native · L3 | `M/exports.py:98–256` CSV/TSV、XLSX、静态 HTML、JSON/JSONL、SQLite ChatLog 类表按中英文别名取会话、消息、发送者、正文、时间、标题、URL、附件路径。payload 等列可读最多四层嵌入对象。 | 仅能证明报告提供的字段。无原库字节、原始删除动作、缺失范围、厂商解析准确率的独立证明。通常需人工确认账号和群。 | `T/test_mobile_apps.py:112–154`、`T/test_mobile_acceptance.py:485–552`。原列、嵌套路径、单元格、逻辑行、DOM 表行或 JSON Pointer。 |

### 5.2 TL 的实现深度

| 段落 | 真实处理 | 限定 |
|---|---|---|
| `M/telegram_tl.py:17–157` | 小端游标、长度形式、填充、严格 UTF-8、向量数量、flags 掩码。消息构造器 24 个、服务构造器 5 个。普通消息布局从 68 到 237 之间离散取值，含同层不同号。 | 上限 2 MiB、共享 4,096 向量项、4 MiB 实体跨度。遇未知构造器、额外位、截断不会跳到尾部猜 ID。 |
| `M/telegram_tl.py:160–232,403–467` | 32/64 位 peer，user/chat/channel 命名空间，from_id、out、peer、日期、edit_date、转发来源、原 ID、回复和引文，UTF-16 位置复原实体文字、链接或提及。 | out 在 TL 内，统一消息摘要不提供通用 recipient 字段。reply_markup、reactions、factcheck、部分 rich/flags 等有显式未支持分支。编辑时间早于发送进 clock_anomaly。 |
| `M/telegram_tl.py:234–365` | photo、尺寸、缩略图信息、document、文件名、MIME、尺寸、视频时长和音频属性、网页 url/display_url/site/title/description、部分嵌套媒体。 | 音视频属性不等于音频解码、语音转写或文件恢复。文档名唯一才投影。附件建行还要求可用路径。网页扩展和缓存页未完全展开。 |
| `M/telegram_tl.py:366–402,469–542` | pin、清历史、建群、改名、加退人、邀请等有限动作以及 User/Chat/Channel 身份前缀。可以有参与人数和动作中的用户 ID。 | 不累积为完整的时点成员表。身份扩展、权限和迁移字段可能中止。 |
| `M/telegram_tl.py:545–581` | 返回对象摘要、构造器、已消耗/未读长度、局部错误偏移。原 BLOB 由观察层保留。`M/chats.py:45–75` 对行 ID/peer 冲突另记。 | 解析可能只产出前缀。version_queue、layout_queue、coverage_queue 和 clock_anomaly 需分开核对。偏移相对 BLOB，不能直接用作库文件字节偏移。 |

### 5.3 用代码审查 FD-M07 / V05 的证明力

`T/test_mobile_acceptance.py:375–596` 在构造库中写入、改稿、删除并保留 WAL。另造 Desktop、相对附件以及两个来源的 ChatLog 报告。仅 Android 的分支得到六条当前观察（含未解对象）、一条已删除的旧记录、一条编辑前版本。测试明确断言原库没有某条消息的标题和回复。完整分支**先**人工等效确认各来源规范命名空间，另确认一条未知 peer，才比较原库与导出。差异为八个键、仅左一个、仅右两个。指定消息的正文和编辑时间可取自原库、回复和文件取自 Desktop、标题取自同链报告。异 URL、跨群、同名不同账号有反例。

`T/test_mobile_acceptance.py:555–585` 的答案取值、命令文字和定位由测试调用者组织。撤销报告映射后仅关联问题变为 STALE，重新导出遭拒且保留已有文件。`blind=True` 更换 ID、文件名、链接、标题，仍用同一生成器、表形和动作脚本，能反驳“只能匹配固定答案”，不足以证明多真实版本。`mobile.benchmark` 的三个评价字段、真值和来源均由调用方供给，不能延伸成商业产品实测结论。

<a id="s16"></a>

### 5.4 S16　Telegram 单库中的对象、备选列和检索命中

**复核问题**　只给一份可读 Android 数据库，能否连通二进制对象、错误定位、检索和原列回查？在独立的临时案件内手工构造 `org.telegram.messenger/files/cache4.db`，单表 `messages_v2(mid,uid,date,sender_id,data,body)`。按源码声明的第 237 层布局用小端整数、定长 peer、带填充的 UTF-8 和向量组装 14 个 BLOB，另有 2 条无 BLOB 的对照。没有调用仓内 TL 样本生成器，布局依据仍来自项目，未验证真实客户端版本。

| 条件（共 16 行） | 实测结果 | 如何解读 |
|---|---|---|
| 2 行实体跨度 | 正文开头为一个占两个 UTF-16 码元的字符，随后两个汉字。偏移 2、长度 2 正确得到两字。改偏移为 1，正文仍在，局部异常 entity_range 位于 BLOB 偏移 64 | 可检查码元边界。正文可读时，嵌套格式也可能不完整 |
| 2 行不支持的尾部 | 一条带未支持的 reply_markup，一条在完整对象后再附 4 字节。均保留文字，分别在偏移 60、56 记布局问题 | 可利用前缀，但不能声称完全解码 |
| 1 行编辑时间早于发送 | 时间仍保留，标记 clock_anomaly 和局部异常 | 仅记录矛盾，时钟解释待查 |
| 3 行对象内容不足 | 未知顶层构造器两条，分别有、无明文备用列。前者回退正文，后者为 unparsed_message。另一条在文字处截短 7 字节，回退明文并记 truncated | 命中明文不能证明 TL 对象已解释 |
| 3 行同一记录内字段不符 | 主键与对象 ID、负会话号与群 peer 不符分别有布局标记。另一行同时让正文、发送者和发送时间不同，时间相差 5 秒。摘要取 TL 三项，状态 present，conflicts 为空，原列仍在 | 跨来源合并与单行内字段选择的逻辑不同。不能凭无冲突标记确认同一行的两个值相同 |
| 2 行关系与动作 | 加群服务消息读出 2 个用户 ID，归 system_event。普通消息同时保留转发来源和回复目标。双向 trace 都找到原行与引用行，关系表共 1 条 | 动作中的成员与某一时刻的完整成员集合需分开 |
| 1 行长正文 | 1,062 个汉字，messages 的该行跨 2 个物理片段，trace 的出现记录跨 7 片。重组后字串及 BLOB 十六进制与输入一致，追溯最大 data 为 3,900 B | 客户端须按行号、分片序号和 last 拼接，物理片数不能当作消息数 |
| 2 行无 BLOB | 明文一条 present，另一条没有文字，进 coverage_queue 并标 unparsed_message | 空正文和未解析必须区分 |

**三层状态。** 导入成功，任务警告 0。来源 `partial=false`，16 行里 6 条 present、10 条 partial。队列分别为 layout_queue 6、clock_anomaly 1、version_queue 2、coverage_queue 1。14 个原 BLOB 逐条比对相等，8 条另抽取分页 trace 核对原始数据。原文件前后指纹和内容摘要一致。`M/observations.py:109–148` 汇总未知项和数量，`M/service.py:68–85` 单独读取来源 partial。`F/mobile.ts:214–226,251–274` 分别显示未知数和来源部分标记，消息卡片显示弱原因与冲突，没有单列 record_status。

**关键词命中范围。** 用上述单行差异中的明文列特有双字、整串、TL 正文分别检索，都只返回同一条记录，摘要正文始终为 TL 值。`M/store.py:99–114` 索引序列化观察，含 raw_fields，`M/service.py:97–129` 匹配观察及融合字段。`F/mobile.ts:33–64` 在客户端重组分片。应通过 trace 复核匹配发生在哪个原列或子对象。S16 的分片实测由审计端调用 Service 完成，页面行为为源码核查。

<a id="formats"></a>

## 六、通用格式、未知应用及人工投入

| 类型 | 实现深度与证据 | 未覆盖 |
|---|---|---|
| 文本、JSON、XML | `M/formats.py:40–145,147–287` 分块读到有界缓冲，UTF-8/BOM 优先，再 GB18030。JSON 整数保留、浮点词元按字符串、重复键及异常数字有校验，行式含行号、键路径。XML 限深、节点和声明。 | 名为 stream 仍构造完整文档和指针。未见任意字符集概率识别或所有文件自动结构树。 |
| XLSX、HTML、报告包 | `M/formats.py:288–635` 查工作簿关系、稀疏单元格、共享字符串、合并区和精度损失。HTML 静态表、消息块、相对链接。`M/exports.py:121–182` 对声明报告、卡片列或 ChatLog 结构匹配并排除部分日志表。 | 不计算 Excel 公式，不执行页面脚本，未见旧 XLS、依赖脚本的动态报告、厂商全套项目或 BCP 包级适配。 |
| Protobuf | `M/formats.py:637–719` 独立 wire 工具读 0/1/2/5，保留绝对区间，长度型保留 hex、UTF-8 预览与嵌套候选。默认深 16、字段 2,048、输入 8 MiB。`T/mobile_formats_cases.py:181–204` 有正反例。 | 未检出生产分派调用或 .proto 语义绑定。底层函数与可直接使用的手机解析分别评级。 |
| CBOR、Core Data、NSKeyedArchiver | `N/provenance.py:16–55,120–123` 为 C2PA 读部分 CBOR。相册按已知 Z 表。Manifest 只取归档根对象。 | 无任意 CBOR 应用调度、通用 Core Data 模型、完整反归档。MessagePack、BSON、LevelDB、RocksDB、IndexedDB、Realm、Java Serialization 未见专门处理。 |
| 自定义规则 | `M/custom_rules.py:141–292,293–393,423–551` 描述受限表名模式、一个动态匹配段、可选列、至多三次同库联表、JSON/XML 路径、时间单位。`mobile.template` 支持 discover、preview、save、apply、rollback。 | 没有加载任意新二进制解析器。模板名和修订保存在本案，未见公共模板市场。保存不触发全案重算。 |

**未知库的实际工作量。** 导入合格数据库后，自动候选或手动 discover 每普通表最多抽 128 行，计算主键/常见 ID 唯一率、含 32 字符以上文本的行比例、2000–2100 范围时间比例和已声明外键样本命中。log/audit/metric 标为可疑候选。没有对各列自动给出发送人、正文和附件的成套映射。分析员至少要选源、辨认基表和业务含义、指定单位及关联、核对反例、保存并显式应用。预览仅 20 行，仍检查有界结果基数。孤儿外键留 partial，一对多膨胀阻断正式发布，缺必选列不能应用。`M/service.py:213–278` 按状态版本核对，回滚新增修订，可定向或重算关联源。

S1 对一个改名为 .bin 的三列 SQLite，导入时识别结构、给出候选，消息检索无结果。人工用已知列做预览、保存、应用后得到一条可复查消息，输入摘要和指纹不变。一个来源只激活一次运行，切换模板后先区分运行版本再与旧结果比较。`T/mobile_rules_cases.py` 覆盖动态账号、缺列、孤儿、膨胀、回滚以及 WAL。未知格式或未命中路径的文件可能只有签名。逐行未知队列只覆盖已进入相应分支的对象，没有全覆盖自动失败样本库。

<a id="sqlite"></a>

## 七、SQLite 与数据恢复的实质

### 7.1 三条入口的边界

| 入口 | 实际调用链 | 使用限制 |
|---|---|---|
| 通用只读 SQL | `D/service.py:89–91 → N/database.py:65–154,173–267`。普通表枚举、SELECT/WITH 短聚合、主库加最多三关联库、精确整数分逐行核算、凭证入 docs。 | 非空 WAL 或 Journal 被拒。受提交版的表名/列名过滤、函数清单及结果大小限制。sql.schema 指定表只返回 stamp、列数和表名，未返回完整字段类型树。无任意明细 SQL 返回接口。 |
| 桌面明细 | `apps/desktop/src/database.ts:20–44 → src-tauri/src/lib.rs:176–199 → sqlite.rs:120–239`。先 sql.schema 授权，再经只读 immutable 连接、NOT INDEXED 和 LIMIT/OFFSET，UI 每次 40 行，原生最多 100。 | BLOB 显示长度，其他非空标量以文本返回。原生使用 4 秒进度截止，约 512 KiB 为下一行前的软阈值。非空原始日志不能直接分页。数据库页“删除残留”按钮切到已有 residual 实体，没有触发一次扫描。 |
| 自动移动分析 | `A/mobile.py:189–218 → M/sqlite_wal.py:141–262 → M/history.py:39–138 → M/apps.py:70–138`。文件登记和读取前后摘要复核，复制到临时普通库，逐次回放后用只读连接检查普通表和应用行。 | 每主库 1 GiB，WAL 128 MiB / 32,768 帧。临时快照只在上下文中存在，用户不能在通用 SQL 入口直接切换到某次提交。PRAGMA table_list/table_xinfo 获取字段与声明类型。未找到面向检材的全库 integrity_check/quick_check 或完整外键一致性检查。 |

独立试验 S4 用同一注册库和四次真实 SQLite 引擎提交，得到 verified、两次插入、一次修改、一次后续消失。当前视图一条，含历史三条。`sql.schema` 在同一文件上拒绝打开，符合上述分流。`apps/desktop/src/mobile.ts:79–97` 对 WAL 行可跳至末提交帧字节。该帧定位快照，**不保证包含目标记录所在 cell**。

### 7.2 WAL 结构与逻辑版本的证据

1. **分组。** `D/dependencies.py:50–66,143–155,196–214` 要求已登记、原目录或同派生父源、主文件名精确附加后缀。SHM 加入来源角色和缓存依赖。未解析 wal-index，未用来独立证实提交。回滚日志非空时阻断相应物理路径的一致性读取，没有 Rollback Journal 还原。压缩成员的逻辑配对与物理伴随文件路径检查不同，不能外推所有容器组合。
2. **结构和校验。** `M/sqlite_wal.py:23–128` 校验数据库页宽、32 字节 WAL 头、魔数、版本、盐值、校验字序、24 字节帧头、页内数据的滚动双和及提交后页数增长。提交标记使一批待定帧一起有效。首个校验问题后不重新接受后续帧。未提交尾、坏盐、截断、孤立 WAL、页宽不符、预算截断各有降级逻辑。状态字符串可与 partial 同时出现，应同时核对。
3. **回放。** `_Group.advance` 以页号覆盖单一工作副本并按提交后的页数截断。`_baseline` 检查主库页是否已包含较新版本，收紧可比较起点。`replay` 默认最多走到第 64 次提交，有限历史不必然妨碍完整有效 WAL 前进到当前快照。若帧级 info.partial 为真，`A/mobile.py:202–216` 不发布当前聊天。孤立日志的物理候选不能作为已提交历史。
4. **行差。** `M/history.py:87–138,155–263` 按主键（含复合键）或可用 rowid 别名标识。空键退回 rowid，普通表可包含 WITHOUT ROWID。比较根页、列、类型、键、rowid 别名等，模式改变停止跨段比较。保留两次有界行集及快照元数据。缺口、列变化和采样不完整会限制增删结论，更新逐字段留 before/after。删除事件保存此前行、可见区间、首次缺失和末次仍缺失的三值判断。
5. **应用级历史。** `M/reconcile.py:79–124` 只将已验证修改前值或后来删除的完整行回送 Telegram、微信、QQ、WhatsApp 投影，附 commit 标签。并未将所有表变化翻译成应用行为。提交序号不能直接换算真实删除时刻，无法据此推出谁操作。
6. **预算。** `M/history.py:10–17` 256 普通表、4,096 模式对象、每快照 50,000 行和 8 MiB。默认每表 5,000 行，累计模式元数据 2 MiB，变化事件 10,000 条或 8 MiB。`M/app_tables.py:14–26,83–108` 当前应用表共享 20,000 行和 24 MiB。两套预算都可能比全库小很多。历史 partial 与物理残留扫描 partial 还要分开看。

另见 [S15 晚到日志对照](05_DATA_MODEL.md#s15)。非空 Journal 在首次与后续导入均可阻断重算。若主库先前已发布，本组旧观察仍可见、旧题仍可导出。不能按初次导入的拒收行为推定增量状态。

### 7.3 自由页与残缺记录是否真正结构化

| 层 | 实现及输出 | 误报控制与未做事项 |
|---|---|---|
| Freelist Trunk | `M/pages.py:395–461` 读库头空闲链指针、声明页数、trunk 的下一页和 leaf 数组。 | 校验页号、总数、循环、重复、已知根页。trunk 用于定位，不按完整记录区复原。 |
| Freelist Leaf | `M/pages.py:41–122,152–200,315–346` 检查 0x0D 表叶页、指针顺序和边界，解 payload 长度、带符号 rowid、记录头 varint、serial types、整数、浮点表示、BLOB 和文本。 | 必须恰好耗尽 payload，排除保留序列类型、非规范编码。自由页失去原归属，列数/类型兼容性只是候选。只有唯一兼容时给表名建议。 |
| B-Tree | `M/pages.py:17–38,383–393,463–505` 从普通 rowid 表根沿 0x05 内页找子页，再看表叶与其他有界页面。 | 不覆盖全部索引 B-Tree、WITHOUT ROWID 物理页或虚表专用结构。逻辑行支持和物理页支持范围不同。 |
| Freeblock | `M/pages.py:184–192,288–312,348–380` 校验现用单元与空闲区不重叠。跳过被覆盖的 4 字节块头，尝试寻找整段带前缀的单元。 | 至少有一个去空白后 ≥3 字符的可读文本字段。不能补回已被覆写的原单元头，也会漏掉纯数字/纯二进制记录。 |
| 未分配和残缺 | `M/pages.py:203–277,353–380` 扫指针数组末端至内容区和 freeblock 剩余间隙。按数据库编码优先和 UTF-8、UTF-16 双端双对齐，留字节位置、文本及 fragment_only。 | 最少 4 个非空白长度并有回退文字约束。会遇到非消息字符串，未按字段修复半条消息。 |
| Overflow | `M/pages.py:125–182,458–461` 计算表叶本地长度，按受限页链连接，逐段保留 byte_ranges 及 overflow_pages。 | 仅已列入空闲叶集的后续页可读。循环、过长、终止不符或页不全会拒绝。普通 freeblock 和单独 WAL 物理候选没有任意溢出拼接。单 payload 1 MiB、256 列。 |
| WAL 未校验页 | `M/sqlite_wal.py:325–382` 可解析部分现存表叶结构，返回 frame、页号、偏移及未验证标志。 | 阅读时优先用 verified_commit、region、confidence 一起判断。不能把 tier 中的记录类名称当已提交状态。 |

**实际触发范围。** 无配对 WAL 时，`A/mobile.py:221–228` 仅在文件名含 chat/message、相对路径含 mobile/ 或后缀 .rdb，且非 Manifest.db 时自动扫页。普通 EnMicroMsg.db、cache4.db 在不含这些线索的目录可能成功读到当前消息却没有自动查残留。配对 WAL 经另一条 `_wal_history`，独立 WAL 也受名称条件影响。物理主库默认最多查 2,048 页、读取次数不超过页预算两倍，单走 residuals 默认 100 个候选，scan_group 默认 200 个混合候选。单独 WAL 最多 2,048 帧、100 候选。单独 `mobile.history` 读已发布历史，没有即席全盘重扫接口。

<a id="s03"></a>

### 7.4 自然删除对照实验 S3

为排除固定字符串和预设答案，使用 Python 3.12.13 所带 SQLite 3.50.4 在临时目录创建全新三列表，插入 160 行，按键删前 130 行，不在页中手填残留字节。改变页宽与 secure_delete，记录登记前后指纹和摘要。下表使用库内 `scan_sqlite_residuals` 的 200 候选入口。按 rowid、随页宽和键变化的文本内容和整数校对，完整匹配被删键再去重。物理候选总数包含重复。详见 [06](06_PERFORMANCE_AND_TESTS.md)。

| 页宽 | 清除 | 结构化候选 | 匹配已删行的出现数 | 去重后准确命中已删键 / 130 | 同时匹配现存行的出现数 | 仅片段 |
|---:|---|---:|---:|---:|---:|---:|
| 1,024 | 关 | 125 | 119 | 118 / 130 | 6 | 1 |
| 4,096 | 关 | 103 | 73 | 73 / 130 | 30 | 8 |
| 8,192 | 关 | 122 | 92 | 92 / 130 | 30 | 12 |
| 1,024 | 开 | 0 | 0 | 0 / 130 | 0 | 0 |
| 4,096 | 开 | 0 | 0 | 0 / 130 | 0 | 0 |
| 8,192 | 开 | 0 | 0 | 0 / 130 | 0 | 4 |

**结论。** 有真实结构解码，也有仍然存活的行在空闲页留下完整副本。4 KiB 一组的 103 个结构化候选中 30 个与当前行完全相同，不能将 103 当成删除量。清除开启时本组没有结构化命中。不能将这六次结果推广为真机恢复率。`T/test_mobile_wal.py:423–473` 用数据库自然释放溢出页，`T/test_mobile_wal.py:474–492` 在合并 freeblock 中手工放置完整单元，`T/test_mobile_wal.py:493–536` 有随机/非法编码负例和精确区间核验。这些测试针对不同命题。

再把成对的相同字节以 `unknown.db` 和 `chat.db` 普通导入，仅后者生成 sqlite_pages。三组关闭清除的自动路径都只发布 100 个候选。`analysis.search` 的 sqlite_pages 显示 `partial=true`，同来源 `mobile.inventory` 却为 `partial=false`。可从 `A/mobile.py:163–172,199–201` 与 `M/service.py:73–85` 看到两处各自取值。**覆盖判读不能只看 inventory。**

### 7.5 取证陈述应区分五类结果

| 可陈述的事实 | 证据锚点 | 不应外推 |
|---|---|---|
| 当前快照存在某行 | URI、运行、表、主键或 rowid、列 | 不能说明从未修改 |
| 两次可比较提交间有改动或消失 | 主库和 WAL 摘要、提交边界、键、前后值 | 不自动等同撤回、删除人或墙钟时刻 |
| 空闲页/块有兼容记录 | 页号、页内位置、源文件半开区间、序列类型和溢出区段 | 不证明已删或唯一所属表 |
| 某字节区间出现可读文字 | 编码、region、起止偏移 | 不证明完整记录或会话对象 |
| 文件内容仍可提取 | 已登记文件、可达 FAT 链或受支持归档成员、摘要和派生单 | 未发现从 SQLite 碎片自动恢复整文件的系统，也未见通用已删除文件重建 |


<a id="s14"></a>

### 7.6 S14 用真实 SQLite 写入复核历史上界

独立写库端预建 messages_v2，关闭自动检查点。第一次写入一行，随后对同一主键逐次更新为可辨的顺序标签，每次独立提交。在 63、64、65、70 次提交时将静止的主库和 WAL 复制至四个独立目录。另取 70 次副本去掉末 3 字节作为不完整尾帧。在五个新案件里导入，按已发布运行和当前消息检索逐一与生成端的只读查询核对。所有输入登记前后 SHA-256 和指纹一致，每组任务成功且 0 警告。

| 生成提交数 | 校验通过的提交数 | 默认历史事件数 | 来源 partial | 当前观察 | 独立调用库函数上限改 80 的事件数 |
|---:|---:|---:|---|---|---:|
| 63 | 63 | 63 | 假 | 第 63 版 | 63 |
| 64 | 64 | 64 | 假 | 第 64 版 | 64 |
| 65 | 65 | 64 | 真 | 第 65 版 | 65 |
| 70 | 70 | 64 | 真 | 第 70 版 | 70 |
| 70，尾帧截短 | 69 | 64 | 真 | 无当前消息 | 69 |

本组一个提交对应一次变化。默认比较到**第 64 次**，截掉后段历史。完整日志仍可单独推进到末提交，尾帧截短时 wal_status 为 partial_tail_truncated，即使前 69 次可验证也不会把前缀称为当前消息。右栏只改变独立库函数调用的可选参数，未改源码和线上配置。产品没有为 mobile.history 暴露同样的回放深度参数。关联 SQL05–09、SQL31、AG11。

<a id="fusion"></a>

## 八、多源合并、纠正与可追溯性

`M/reconcile.py:16–76,152–205,291–448` 先分 raw_only、report_only 和 fused。默认保留设备、空间、应用、账号及来源命名空间，记录键再含会话、消息和版本。账号别名要明确确认，不能仅凭相同昵称或同一正文合并。消息/会话键缺失、ID 冲突、页残留、人工拒并会形成弱候选。多编辑时间拆版本。相同字节或共同父源通过连通分组计独立来源。未登记的共同上游无法靠摘要自动推知，独立来源数不能视为独立事实数量。

`M/reconcile.py:450–672` 补充网页卡片要与消息唯一 URL 相符，存在双方时间时还要一致。差异可以是相同、仅左、仅右、冲突、版本差、未解析及范围外，缺失原因依赖实际提供的 export_scope。没有明确范围时，不宜把 not_present 写成“确未发生”。不同来源同义字段有唯一值才直接提升，冲突值要有仍受证据支持的选择。`M/service.py:174–211` 记录确认、采纳、拒并与撤回，检查 expected_version 和有效来源，原始观察不就地改写。

`M/reconcile.py:702–830` 跟随回复等双向关系，到访集合防环。按附件摘要区分出现次数和唯一内容。无摘要的路径仍可作为一次出现。`mobile.trace` 提供 occurrences、history、relations、related、attachments、unknowns、excluded、missing。定位可达原表列/键、JSON Pointer、工作表坐标、逻辑行、部分二进制区间。部分计算字段缺少精确到字节的反向映射。普通聚合、部分实体摘要、上游报告和题目最终文字仍需引用者维护证据链，详见 [05](05_DATA_MODEL.md)。

`M/ledger.py:15–185` 对人工整理的 agreement、payment、refund、reversal、voucher 按项目币种分组，以渠道、账户、交易 ID 去重。账单和聊天凭证分开，未证明的支付进排除或待复核，支持分、元、万元精确换算。`M/service.py:280–302` 检查显式来源 URI 并把首屏凭证写入案件。`T/test_mobile_acceptance.py:628–660` 由调用方把报告行组装到账目。没有自动从任意聊天理解约定并连接银行流水的通用引擎。

**审计边界。** 本次证据支持离线静态文件读取和人工协作核验。没有执行真机采集、读取真实用户目录、真实应用登录、商业软件实案比测或修改任何业务逻辑。下一阶段优先项及矩阵引用见 [07](07_GAPS_AND_TECH_DEBT.md)。

<a id="s09"></a>

### 8.1　交叉试验 S9，同库换容器

用 SQLite 新建一表一行、无伴随文件的可读微信结构。完整路径有 user/17 和包名。同字节另存一个无上下文 BIN，分别把原库和单份包清单置于普通 ZIP、TAR、TGZ、改名 BCP 的 ZIP，并加两种 ZIP 嵌套。直接导入整组后，只有散落的主库及其改名副本产生移动运行。前者带 Android、user/17，后者保留微信识别但设备平台和空间为 unknown。两个库正文可从 `mobile.messages` 找到，`analysis.search` 对同一正文 0 命中。四种容器均显示两个名称，未发布这些成员为 VFS 子件。ZIP 里再一层 ZIP 能显示内层两个名称，套两层时只显示两个包名。

这解释了三类常见观感差异。选对导入根影响归属，普通归档内存在数据库不能保证消息可检索，通用赛道页也没有覆盖移动观察全文。`N/archives.py:243–341` 和 `A/mobile.py:55–109,221–271` 对普通包、HAP/APP 和已登记散文件走不同路径。不能把 ZIP 已知口令专用流程、FAT 派生或 HAP 的限定读取推到普通手机提取包。完整格式分级见 [00](00_PROJECT_STATUS.md)。

<a id="s10"></a>

### 8.2　交叉试验 S10，同一事实的七种回流

在临时目录生成相同一行数据，包含前导零的 22 位消息编号、会话、发送者、中文正文、秒时间及未知扩展列。路径给出设备、主空间、微信和账号提示。下表比较当前入口，不含商业产品自有报告、证书或运行环境。

| 入口 | 规范化结果 | 物理或逻辑坐标 |
|---|---|---|
| GB18030 CSV、带 BOM 的 TSV | 五个已知中文别名均匹配，前导零、扩展列保留 | logical_row、start_line、end_line |
| JSON 的 records 数组、JSONL 两行 | 目标行五字段全等，第二行是对照记录 | json_pointer、可用行号 |
| XLSX 内联文本 | 五字段全等。仅证明以文本存放的编号可保持 | sheet、row，字段另带单元格 |
| 静态 HTML 表 | 五字段全等，扩展列可见 | table_index、row_index |
| SQLite 普通表 MatchItems | 处于报告角色且列组合命中，五字段全等 | table、key、rowid、line |

- 系统按列别名和路径筛选。把其中四个列名替换为未收录的近义词后，仅时间映射成功，保留原行，事件为 report_record。相同的 GB18030 CSV 移到无提示根目录不再进入移动观察，普通 TSV 仍进入但族为 report。带 BOM 的 UTF-16 对照在报告目录报警，根目录未入移动投影。旧式 XLS 用的是不完整 OLE 头，只测拒收路径，未验证真实 XLS 文件。
- 以同一会话、长消息号、双字正文筛选。raw_only 0 项，初始 report_only 和 fused 各 8 项，含根目录额外 TSV。给报告目录下七个匹配来源逐一执行 confirm_mapping 后，fused 剩两项，微信项合并为一条、无字段冲突，另有未映射 TSV。一条微信项的 independent_source_count 实得 **7**。七份输入由审计端同一行生成，已知只代表一个事实来源。因未登记共同父件且摘要不同，当前算法无法自行推断血缘。此值宜理解为**已登记信息能区分的来源组数**，不能用作七份相互独立的佐证。
- `M/context.py:114–131`、`M/exports.py:97–256`、`M/reconcile.py:60–76,152–172,291–365` 与实测相符。`M/service.py:280–302` 的移动账本可以对整理后的精确账目分别核算，但其 proof 在财务题门禁中不通用，见 [04 的 S7](04_AGENT_ARCHITECTURE.md)。报告回流的语义关联与金额是否足以提交需逐层核对。

<a id="s12"></a>

## 九、S12 同库分派和备份路径对照

本组使用全新合成文件。四个 Android 目录都落在 `com.tencent.mm/MicroMsg.db`，都有同一条带主键、talker、时间和正文的 message。三个 iOS 目标文件同时以展开相对路径和按域名、连字符、路径计算的 40 位 fileID 存放，三对逐字节相同，另有一个 Files 清单库。共 11 件。一次 case.import 成功，0 警告，前后 SHA-256 和指纹一致。按每件的实体、运行及未融合观察计数，以免同一行的合并掩盖丢失。

| 变体 | 实际观测 | 影响 |
|---|---|---|
| 只有微信 message 表 | 微信普通消息 1 | 该输入可以直接解析 |
| 同库加空 messages_v2 表 | 仅签名和数据库结构，无移动运行 | Telegram 分派先返回，空表也可截住后续分支 |
| 同库加含一行的 messages_v2 | Telegram 普通消息 1，微信 0 | 目录族不能保证每个合格表都会处理 |
| 同库加空 ZASSET | 有照片摘要，微信 0 | 照片分派也可提前返回 |
| AppDomain 下只有 Chat_ 前缀表的 MM.sqlite | 展开路径 1 条微信消息，fileID 文件有数据库结构但无微信消息 | 后者没有继承清单域提供的族和路径提示 |
| 同域二进制偏好 Plist | 展开路径 5 个类型观察，fileID 文件仅签名 | 丢失 .plist 后缀可改变分派 |
| HomeDomain 短信库 | 两份均有结构，无专项短信观察 | 不能把看到 sms.db 等同于短信还原 |

`M/apps.py:17–34,70–136` 按来源选择单个分支。`M/ios_harmony.py:44–69` 成功核对且唯一映射了 3/3 个 fileID，`D/dependencies.py:128–149` 让清单引用对应载荷。映射关系本身没有把 3 份无后缀载荷统一按清单逻辑名重新送入 `M/context.py:51–107` 与专项分派。完全靠表名和列名即可识别的库可能仍能解析。上述为可复现的边界对照，不能据此推导真实设备的发生比例。关联 IOS05、IOS06、IOS11、APP01、TG02、IN25、DAT12、DAT13。

<a id="fidelity"></a>

## 十、原字段与页面能见度

提交版 S13 在无真实敏感值的合成输入中观察到，SQLite 入库结构、表清单、整表投影授权可见的普通表数依次为 3、2、1。某条移动原始观察保留全部六列，普通页授权仍被拒。仅改变 ABX 属性名也可使转译替换计数由 0 变 1。分层方法、案例边界和其他格式见 [05 第七节](05_DATA_MODEL.md#s13)。

**工作区版变化。** 3.22 用同样的输入得到 3、3、3，原生表格逐列比对也从 1 张通过变为 3 张。ABX 两例均记录 0 次替换。移动库与普通 SQLite 仍有不同的伴随件处理、BLOB 展示和预算上限。S16 与 S17 中的差异仍然存在，与普通 SQL 的名称过滤属于不同环节。详见 [05](05_DATA_MODEL.md#current)。
