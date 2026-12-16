# 工作单与审计能力

原始等级以[审计矩阵](../audit/01_CAPABILITY_MATRIX.md)为准。下表列出验收范围，状态和实测见 [tasks.json](tasks.json)。

|工作单|阶段|范围|能力编号|
|---|---|---|---|
|G01|A|新依赖造成重算失败时，统一旧观察、旧答案和报告状态|DAT18、PER09、ANS08|
|G02|A|建立文件、表、记录、字段四层覆盖说明|AG11、PER03、SQL31、DAT12|
|G03|A|对齐各入口的原始字段保真与展示|SQL32、AND04、DAT14、DAT15、DAT16、DAT17、AG20|
|G04|A|可重放的单项证据绑定与答案校验|ANS04、ANS05、ANS07、DAT10、UI23|
|G05|A|独立盲测集与发布验收口径|QA01、QA03、QA04、QA05、APP24、IN38|
|G06|B|常规归档的成员目录、按需提取与递归入案|IN13、IN14、IN18、IN19、IN20、IN21、IN22、IN23、IN37|
|G07|B|手机备份根识别与逻辑路径重分派|IN22、IN23、IN24、IN25、IN26、IN27、IOS05、IOS06、DAT13|
|G08|B|按表和对象调度多种应用规则|AND08、APP01、APP02、APP03、TG02、DAT12、UNK04|
|G09|C|贯通 WAL 一致快照、明细浏览和历史提交选择|SQL05、SQL06、SQL07、SQL08、SQL09、SQL33、UI21、UI22、UI23|
|G10|C|记录恢复的误报基线及多档证据标识|SQL13、SQL14、SQL15、SQL16、SQL17、SQL18、SQL19、SQL20、SQL25、SQL26、SQL27、UI29|
|G11|C|主动覆盖未命名库并可选恢复范围|SQL29、SQL30、SQL31、UI29、PER14|
|G12|C|数据库完整性和伴随件一致性评估|SQL03、SQL04、SQL07、SQL10、SQL11、SQL12、DAT18|
|G13|C|长历史及大库分批处理和恢复进度|SQL08、SQL09、PER02、PER03、PER04、PER06、PER07、PER08、PER14|
|G14|D|商业报告与 BCP 原始导出范围|IN28、IN29、VND01、VND02、VND03、VND04、VND05、VND06、VND07、VND08、VND09、VND10、VND11、VND12、FUS04、FUS05、FUS06、FUS07、FUS08、FUS09、FUS10、FUS25|
|G15|D|上游来源血缘和冲突证明|DAT09、FUS11、FUS12、FUS13、FUS14、FUS21、FUS22、FUS23、FUS24、TOOL07|
|G16|B|微信多布局、收发方向、引用与附件闭环|APP01、APP21、APP22、APP23、APP24、FUS15、FUS16、FUS17|
|G17|B|Telegram 分平台适配与未知对象回归|TG01、TG02、TG03、TG04、TG05、TG06、TG07、TG08、TG09、TG10、TG11、APP24、FMT26|
|G18|E|Android 系统基础库和设备空间|AND01、AND02、AND03、AND04、AND05、AND06、AND07、AND08、AND09、AND10、AND12、AND13、AND14、AND15、AND16、AND17、AND18、AND19、AND20、AND21、AND22、AND23|
|G19|E|iOS 系统应用与相册来源|IOS01、IOS02、IOS03、IOS04、IOS05、IOS06、IOS07、IOS08、IOS09、IOS10、IOS11、IOS12、IOS13、IOS14、IOS15、IOS16、IOS17、FMT14、FUS17|
|G20|E|鸿蒙实际用户数据和分布式存储|HOS01、HOS02、HOS03、HOS04、HOS05、HOS06、HOS07、HOS08、HOS09、HOS10、IN27|
|G21|E|QQ、WhatsApp 和其他高频应用的结构覆盖|APP02、APP03、APP04、APP05、APP06、APP07、APP08、APP09、APP10、APP11、APP12、APP13、APP14、APP15、APP16、APP17、APP18、APP19、APP20、APP24、FUS13、FUS14、FUS15、FUS16|
|G22|E|私有对象与非 SQLite 存储检查|FMT03、FMT05、FMT06、FMT07、FMT08、FMT09、FMT10、FMT11、FMT12、FMT13、FMT14、FMT15、FMT16、FMT20、FMT21、FMT22、FMT23、FMT24、SQL22|
|G23|D|未知应用候选推荐与受控模板生命周期|UNK01、UNK02、UNK03、UNK04、UNK05、UNK06、UNK07、UNK08、UNK09、UNK10、UNK11、FMT25、FMT26、FMT27、SYS12|
|G24|B|原库附件、媒体与跨设备身份统一核对|FUS01、FUS02、FUS03、FUS13、FUS14、FUS15、FUS16、FUS17、FUS18、FUS19、UI11、UI12、UI13、UI14、UI20、UI35|
|G25|D|全案搜索与低延迟融合|UI01、UI02、UI03、UI04、UI05、UI06、UI07、UI08、UI09、UI10、UI28、UI36、PER15、PER16|
|G26|D|资金语义、来源与计算凭证一致|ANS03、ANS06、FUS18、UI15|
|G27|D|Agent 工具可调用性、任务中断与人工协作|AG01、AG02、AG03、AG04、AG05、AG06、AG11、AG12、AG13、AG14、AG15、AG16、AG17、AG18、AG21、AG22、AG23、HST01、HST02、HST03、HST04、DAT11|
|G28|E|多分段镜像和文件系统逻辑读取|IN01、IN02、IN03、IN04、IN05、IN06、IN07、IN08、IN09、IN10、IN11、IN12、IN32、IN33、IN34、IN38、SQL28、EXT01、EXT02、EXT03、EXT04|
|G29|D|工具副本、执行、结果回流和案件交付|TOOL02、TOOL03、TOOL04、TOOL05、TOOL06、TOOL07、TOOL08、TOOL12、GUI01、GUI02、GUI03、GUI04、GUI05、GUI06、GUI07、GUI08、GUI09、GUI10、GUI11、GUI12、GUI13、DAT06、DAT07、DAT08、ANS10|
|G30|E|媒体内容辅助与统一时间定位|UI13、UI14、UI15、UI16、UI17、UI18、UI19、UI20、UI30、TRK18、TRK21、TRK22、TRK23、TRK24、AUX07、AUX08、AUX09|

### G28 · IN01–12、IN32–34、IN38、SQL28、EXT01–04

`disk.plan` 确认登记输入的顺序，`disk.scan` 生成独立可复核的逻辑盘，`disk.contents` 分页回读分区、卷、文件、块和异常，`disk.materialize` 提取指定区间、文件或经确认的残留。桌面在文件工具条进入“逻辑镜像”，右栏核对逻辑 SHA-256、目录记录和物理来源。协议、CLI 与 MCP 使用同一实现。格式和版本细分见 04，恢复强度见 05。

### G30 · UI13–20、UI30、TRK18、TRK21–24、AUX07–09

从文件的“媒体核查”进入标注、字幕、离线识别、复核、批次、标签、图像比对、活动引用和原始字节。`media.status`、`media.process`、`media.attach`、`media.record`、`media.review`、`media.inspect`、`media.search`、`media.similar`、`media.places` 对应同一数据模型。人工更正与确认不能由 MCP 或协作终端代签。`analysis.find` 可按 media 层核对识读及复核文字。`analysis.timeline` 增加 all、mobile 和 media，原查询默认 facts。

## 3.39 · Dispatch #03 与 #04

[已实测证实] 以下按可复核产物计，复用 G28 的镜像链、G30 的统一时钟与现有检索协议。`tasks.json` 未新增任务。各项只经合成检材验证，[#03 独立回执](10_HOST_SERVER_P0.md)与[联合回归入口](07_REGRESSION_TESTS.md)分别保留。

| 范围 | 案件入口与产物 | 复核依据 |
|---|---|---|
| Windows 事件 | `analysis.search(kind="windows_event")` | `native/evtx.py` 的 BinXML、30 个分类事件号、原始载荷顺序、头时钟与坏块隔离 |
| 远控 | `remote_config`、`remote_session`、`remote_transfer` | `native/remote_control.py` 的实际行号、对端冲突、方向、起止时间及时区依据 |
| 宝塔与 1Panel | `panel_*`、`panel_partial`、`sql.locate` | `analyzers/server.py` 的表列匹配、原行、提交版本、单元与溢出页 |
| 本地 AI | `local_chat`、`ai_chat_message`、`ai_tool_call`、`ai_chat_partial` | `analyzers/computer.py` 的来源行、JSON 指针、调用关联与长消息派生 |
| NTFS 变更 | 独立 `$J`、`$UsnJrnl` 或 `disk.scan` → `disk.contents` 的 `history`、`issues`、`outputs` | `native/usnjrnl.py`、`disk/ntfs.py`、`disk/jobs.py` 保留 V2/V3 引用、记录与页内异常、运行表和可回跳的 `USN_INDEX` |
| 注册表 | `usbstor`、`mounted_device`、`userassist`、`bam`、`dam`、`shimcache` | `native/hive.py` 的 NK/VK、数据和时间偏移。`analysis.timeline` 区分键写入、执行记录与文件修改，`analysis.detail` 回读实体 |
| Android Sparse | `disk.plan` → `disk.scan` → `disk.contents` → `disk.materialize` | `disk/sparse.py` 的四类块、逻辑 SHA-256 与 CRC32，已测 ext4、GPT/FAT16 和单件溯源 |
| 离线仿真 | `vm.plan`、`vm.detail`、`vm.list`、`vm.control` 和桌面“只读引导预检” | `disk/preflight.py`、`simulation.py` 给出分区、引导文件、架构依据、驱动、阻断原因、断网配置与只读父盘。只验证预演 |
