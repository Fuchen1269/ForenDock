# 进度与复核记录

## G01 起点

`CaseWorkspace.register` 在指纹工作线程内逐件提交，之后 `AnalysisGraph` 配对，`ProcessingCore._parse` 分析后在另一事务内发布实体、移动记录与缓存。3.23 已增加警告分支的 `retire_source`。此分支要等解析返回，不能覆盖登记后取消。旧版 CURRENT 仅遍历已记录输入。答案快照在提交时固定运行和裁决版本，报告和案件包读取同一快照。先保留五组基线再验证登记窗口。

初始未跟踪文件为开发包、Qiko3 架构文档和 docs/audit 下的十份原文。起点的工作树和源码摘要保存在 `test-results/post-audit/baseline-status.txt` 和 `baseline.sha256`。

## G01 登记即撤销

在基线 31bf08b 以 S15 原样复做，原评分 30/30。扩大登记和实际解析之间的观察窗口后，完整 WAL 和 SQLite 实际写出的非空 journal 在登记后暂停、取消重开时都会保留旧消息和旧答，四次严格导出均成功。新增反例还覆盖迟到发布、重答、原件替换和提交边界。第一次扩展回归有 8 个失败子项。

现在登记和撤销共用事务，按物理兄弟文件或同一派生父项下的相对路径配对。撤销提升版本，清除当前资格，标记受影响的答题快照。重发需要同代和相同输入集合。历史与原因可从 mobile.inventory 的 runs、issues 和 mobile.history 的 run_id 复核。UI 在事件到达后清除旧消息及定位。正式报告与案件包发布前复核。重跑相同材料 30/30，四个窗口均撤销，独立对照保留。对照与回执位于 test-results/post-audit 下的 before 和 g01。

独立副本 check-g01 在 Apple Silicon 上通过静态检查、契约、TS、Rust、351 个 Python 测试、两种 UI 和打包自检。最后 git status 非空令 --clean 返回 1，详细记录见 check-g01.log。未清理、暂存或提交工作区。

## G03 原文、字段类型和分块复读

分析器版本 3.24。新增 S13 课堂材料、含坏字节的 SQLite 与 ABX、跨块中英文和 UTF-16 对照。原文块分阶段流式写入独立临时文件，发布时与实体同事务。每段保留源偏移、尾端、编码与 SHA-256。JSONL 文档单行失败保留邻行，非标准嵌套字段带 RFC 6901 路径。早期回归发现派生 JSONL 结构变化，已恢复原有两字段格式，将定位保存在实体中。4 项保真测试、15 项服务与数据库测试、25 项真实本地进程等回归、5 项 Rust 测试通过。

## G02 从完整登记清单核验分母

analysis.coverage、fdock analyze coverage 和桌面解析覆盖按十个层级查询。读过的行、投影行及原字段分列，表行以只读快照计数，未产生移动运行的节点也可见。记录和字段可指定来源、表及原始行。状态过滤保留全层计数。用 expected_version 拒绝跨版本拼页。5 项覆盖、18 项移动回归通过。性能夹具包含 5% 未知消息类型，原先将完整读取与语义未知混用导致一次断言失败。分开记录 partial 与 semantic_partial，覆盖页仍显示部分解析。

G03 完整回归初次运行有 1 个旧黑板断言失败。按取证文本保真要求保留换行和超过 640 字节的输入，以逐字读回及 3200 字节协议边界、非法标签、非法控制字符拒绝作回归。5 项复查通过。

## G04 来源和校验范围

单行文本引用第 99 行，修复前可提交并导出，修复后直接拒绝。纯格式核验的两个不同字符串均只标 FORMAT_ONLY。绑定行、单元格、实体路径或指定移动运行的字段会重新取值。新增 answer.evidence 分页回执、桌面选中行引用及严格报告重放。ProjectHub 使用案件 ID 作为案件目录末级名。X5 跨题回归验证了修改后恢复原字节仍须重新签署。

隔离副本 check-g04 完成 367 项 Python 测试、Rust 测试、离线构建、界面与 macOS 包自检。--clean 在最后的工作区洁净检查返回 1。保留原有未跟踪资料和本轮修改。

## G05 分开采集与盲评

公开清单指定导入根别名、平台和应用构建、每个相对路径的摘要、只读查询及字段路径。采集端不接收真值。评分端只读已封存 JSON。测试针对丢失、异常、未知、漏报、冲突、类型混淆、大字段分页及完整性。52 项相关测试通过。两次独立 CLI 调用的合成记录在 test-results/post-audit/g05，命中 2 项，确认不存在 1 项。没有独立实测集，G05 对应外部验收仍然阻塞。EX-14 标为合成演示。

## A 阶段验收与 B 起点

check-A 的覆盖页在事件重绘期间丢失未提交的筛选值。以当前查询范围作为表单保留键，并在界面回归主动重绘后逐值核对输入。check-A2 通过 372 项 Python、6 项 Rust、Chromium、WebKit 和 194 资源 macOS 应用自检。最终工作树末检非空，--clean 仍返回 1。开发包 S15 独立复验 30/30，五组六点详见 07。

S9 复现将同一微信库置于两份散件、ZIP、改名嵌套 ZIP、TAR、改名的 gzip TAR 和单库 GZIP，并加入截断与缺卷输入。处理成功，2 条警告，仅散件给出 2 条当前消息。见 g06-before.log。

## G06 容器成员成为有来源的可读文件

7 种同字节输入均命中作业完成和带前导零的 0007，截断和缺卷保留两条警告。覆盖行附 child_uri 和校验值，归档树累计预算，归档内数据库与日志同行登记后分层分派，过大或过深的已列成员可用 archive.extract 单独补提。原件变更会使多层派生件失去当前资格。

首轮全量回归揭示演示 APK 内原有 DEX 与 ELF 都是无效头，TAR、Office、APK 和 HAP 共增加了 22 个真实已索引成员，鸿蒙数据库事实需要携带派生来源。保留旧字节为畸形反例，正常合成包改用已有微型 DEX 与无执行节的 ARM64 ELF，精确核对各容器与 FAT 的成员数。check-g06b 通过 379 项 Python 与 Chromium。

## G07 清单的物理载荷与逻辑件

原 S12 三对照扩展为清单、物理载荷、逻辑文件和实际字段四层对照。区分未提供、重号、多载荷、域或文件名不符、属性格式、声明长度和内容摘要错误。取证路径为 Manifest.db → 按域恢复的逻辑件，另钉住物理载荷与清单快照。首次补件反例发现逻辑件答案会因无关清单行重发而被撤销。改为逐条绑定，单独加入另一文件的哈希名 WAL 时未影响微信题。未列入清单的同目录 40 位文件仍走独立解析，不会被当作已映射文件。

23 项关联测试通过。原有演示清单多一项逻辑件，项目及赛道测试按 Manifest.db 父件独立核对。原工作区已有旧生成 APK 不覆盖，在隔离验收中重新生成正常样本。

## G08 按表分派

G07 修正后的 check-g07b 通过 386 项 Python、Chromium 和 WebKit 并以 0 退出。G08 将微信、Telegram、WhatsApp、QQ、照片、清单、报告、缓存与鸿蒙的选择按表记录。每个解析器只可迭代已分给自己的表，空表不吞掉其他应用。报告与原生表共库时按观察分别选择来源。未知应用、兼容包与冲突路径的依据可在表覆盖和消息查看。初版将 chats(uid,title) 误选为报告，现优先考虑同库身份关联，后续 150 项测试通过。

## G16 微信记录分层

五组 S17 复测时 3.23 已排除 drafts 误识别，但没有草稿视图。原来五组都忽略服务端引用 9001，错误引用 1 全部连向本地键。现在索引只按同类型本地 ID 关联，引用只查同会话服务端 ID，缺失或重复保留状态。索引可经其单独的 indexes 边反查。普通同名表进候选。发送方向、冲突发送人、群成员、卡片和媒体都保留原始行。首次回归发现草稿排在消息前，已固定先处理主表，85 项回归通过。

## G17 单行字段和对象完整性

S16 复现了明文命中却仅显示 TL 正文。现在同时呈现实际命中路径、值、来源、SQL 列、TL 布局和半开字节区间。构造器统计区分顶层状态与所有已遇构造器。行内冲突与跨来源选择并存，确认某个来源不消除其内部不一致。已修复新增解析状态与用户 status 重名的问题。120 项回归及前端检查通过。

## G24 附件与身份关系

原库文件和归档成员以来源根、相对路径和声明的摘要、大小核对。mobile.links 列出两端、反证和已作裁决。文件名相似不自动给出内容匹配，同名联系人不合并。跨设备同原生键、同库群成员和外部通讯录可分开复核。mobile.decide 新增 accept_link、reject_link，沿用版本检查和 revert。回滚只影响读出视图。

## G23 未知应用映射（按阶段 B4 提前）

按实际存储类型给出列建议、时间单位、原生键和样本中的类型相同外键重合数。受控规则支持 plist_path 和 protobuf_path，保留原字节、编号、序号及半开区间。单值映射遇到重复字段或多父键均不默认取第一项。结构摘要可固定基表。未发布预览不会将候选写进消息索引。

## 阶段 B 验收

check-B 源码副本运行 ./scripts/verify.sh --clean。403 项 Python、离线 Rust、前端构建、Chromium、WebKit、macOS 应用包校验与隔离演练通过。末尾 Git 洁净检查按预期非零，保留初始未跟踪材料与本轮所有修改。此前 check-g24 常规验收返回 0。S4 对照已复现，移动消息可见当前和两个历史版本，而通用 SQL 三个入口均拒绝打开。

## G09、G10 统一快照和候选分类

S4 修复前应用能读到修改版，普通 schema、SQL 和复算拒绝有效 WAL。修复后以同一已核验提交为读视图，可选主库与 4 个提交，更新和消失事件分别定位先前单元。派生物按实际输入失效。桌面数据库列表独立按类型翻页，复测导入顺序靠后的库。check-g10 普通验收 413 项 Python 及 Rust、Chromium、WebKit 通过。

S3 在原始物理候选上追加现存行比对和位置标识，不撤下匹配项。按表、页宽和主键的统计见恢复质量。

## G11、G12 主动恢复和数据库诊断

桌面数据库面板、命令行和 MCP 可选整库、表、物理页、记录类型或相邻提交变更范围。每个提交边界、主库页或未验证帧记录一个可恢复分段。跳过位置、原因、未匹配计数、候选原始坐标和输入摘要分区保存。暂停、取消、重开后从完整段继续。检查主库的声明页数、形态与完整性，核对日志序列和 SHM 两份头。回滚日志未解决时不进行逻辑读取。

首次全套检查时 MCP 目录跨页导致旧测试仅在第一页查找 VM。保留原有断言，新增游标前进、工具去重与全集比对。隔离副本 check-g12 普通门禁全部通过。

## G13 单源分段和阶段 C 验收

分析器 3.27。应用表逐行读，按 512 个观察或约 4 MiB 组织暂存批次。单表 Telegram 有状态游标记录原始行号和 rowid。已落库的分段在最终来源核查和 mobile_runs 激活前不可搜索。多表需要重建关联状态时，重放先前分段并核对摘要。活动记录按版本失效。JSON 消息数组和行式导出分开处理，尾部损坏保留可确认前缀并登记出错坐标。控制面 analysis.progress 返回分段、断点和摘要。

check-C 隔离验收通过 Python 433 项、Rust、Chromium、WebKit 和 211 项资源的 .app 打包运行自检。--clean 在最后 Git 状态检查返回 1，保留原工作树和未跟踪文件。随后增加 X3、X6，主库临时快照按实际可用空间核对，check-g13b 132 项专项复测通过。

## D · G14 报告交接

清单适配、登记、历史、撤回与逐字段贡献增加 RPC、CLI、MCP 和桌面“报告交接”。输入目录任意层级，所有相对路径严格按同源已登记文件核对。保留产品构建、范围、字典、原始坐标、行数缺口、映射前字段、缺附件与未解码记录。同一交接全部来源在一个事务内切换。7 项直接测试与 112 项组合回归已过。真实商业工具适配及收益未知。

## D · G15 来源与分字段裁决

同一上游七格式逐项追溯。原始微信库与报告可显式按服务端号对齐，撤销后本地号恢复为用于分组的键。采纳字段核对所选来源是否有该值，选项不兼容或不在导出范围时不允许用来支撑显示值。桌面“差异对账”可登记和撤回映射。8 项交接专项全过，check-g15 的 443 个 Python 测试和 Chromium 实操通过。

## D · G25 全案检索与三态性能

新增 analysis.find / analysis.found，按文件保存检索进度和命中坐标。可核对各来源读到的范围、遗漏理由与查询条件，点击命中可回到数据库行。移动检索覆盖当前映射后的消息号、原生替代编号与同组记录，过密候选仍回退完整路径。S5 初始、映射、撤销三态核对结果和分页。2 万、10 万、20 万和 100 万条逐行实测见 [性能](06_PERFORMANCE.md)。check-g25 的 450 项 Python 和 Rust 测试通过。首次 Chromium 在检索范围页失败。修复切换后重绘、刷新保持版本号和映射表单，改为跨过 206 份先导入文本文件逐页定位目标，复跑 Chromium 和 WebKit 通过，记录见 ui-g25-fix2.log 和 ui-g25-webkit.log。

## D · G26 按题型分开核算

ledger.certify 从已登记的静态 JSON、JSONL、已发布报告原始记录或指定 SQLite 快照的普通表逐行重算。ledger.inspect 可查看凭证、逐笔输入、计入、排除、待核原因及原始位置。收支与结算两条路径均在答题和严格导出复算。合成 S7、V02、X5 和桌面关联题目操作通过。check-g26 正常门禁全部通过，457 项 Python、6 项 Rust、Chromium、原生 WebKit。

## D · G27 可复核的题目调查

investigation.start 先存题干、约束、来源清单及分析版本。按来源执行检索或复算后，get 可分页回看计划、步骤、缺口、命中、候选、对照、人工复核与签署。区分撤销协作任务、停止等待协查、暂停或取消作业，跨进程恢复只续做未完成来源。存在不同值时申请文字协查，调查结果只到 REVIEW。人工必须回读原始字段或凭证再签署，签署随候选对照范围、版本及来源变化失效。桌面可从题目发起调查、查看协查并回到对应候选。

首轮 466 项 Python 通过，桌面发现签署行标题仅显示答案值。修复后 Chromium 核验复核人、答案和理由。增加 12 来源签署后复查，check-g27b 正常验收通过 467 项 Python、6 项 Rust 和两个桌面环境。后补两种范围的等待取消与授权测试，g27-cancel 11 项通过。

## D · G29 工单与案件交付

tools.orders / order / finish 跟踪程序、版本、只读模板、原始输入、独立副本、结束、诊断和产物。GUI 由人确认结束，可登记同一上游摘要的报告清单。handoff.apply 接受可选工单，在发布前再次核对产品、构建、来源与输出。只有映射出可对齐字段的已生效批次进入可比对状态。撤回、版本失效、未提供输出分别呈现。

项目中心提供默认索引包及显式勾选的本地完整证据包。project.packages / verify 依次核对本案登记的整包摘要、各成员与审计链，按提交版本重新生成 JSON、TXT 和 CSV，并与原案当前来源逐个核对。交付不含运行数据库，不宣称一键复原。

阶段 D 独立 check-D 通过 Python 478、Rust 6、Chromium 和 WebKit。ForenDock.app 的 226 个资源、自检与退出验证通过。--clean 只在最后 Git 非空处退出 1，保留用户文件与未提交开发工作。覆盖 112 个 CLI 方法，MCP 工作区 95、案件 88 个动作。S6 矩阵加测后 g29-final 35 项通过。

## E · G18 Android 设备与应用活动

新增 activity.groups / events / get。桌面从移动检视器选择系统活动，按设备、用户空间、包和事件定位，查看原字段、解析值、外键及同一时窗的物理消息。保留案内时区、UTC 和原时间精度，不把相邻视为同一事件。check-g18 484 项 Python、Chromium、WebKit 通过。再补测 1 ns 闭区间、改名清单和侧文件入场失效，Android 6 项通过。

## E · G19 iOS 系统应用和照片版本

新增通信、Safari、两代备忘录、应用使用痕迹、阅读记录以及 UID 跳转。对照相册当前行、WAL 提交和已登记媒体。保留历史资产原值，文件名使用单独的活动预览，未污染多应用混合库的聊天正文。扩展按内容识别 plist 时，修复了清单到场前误归属和独立文件缓存重用问题。check-g19b 494 项 Python、Rust 6、Chromium、原生 WebKit 全通过。

## E · G20 鸿蒙与 G22 键值文件

统一经已校验的成员图分派 HAP、APP 和更名嵌套模块，避免第二次读取前 256 个目录项。按位置分开安装包默认值、备份描述、展开备份、应用目录与未明确布局。集中检验同步标志和缓存冲突。键值文件的完整写入批次、分片、表块、版本描述和历史标记单独登记。check-g20 506 项 Python、6 项 Rust、Chromium 与 WebKit 通过。

## E · G22 二进制对象

analysis.structure 从文件选区、指定 SQLite 快照的原 BLOB 或活动观察原字节重读。展示树节点、类型、范围、推定与异常。桌面在 Hex、库表和活动详情打开，支持继续解读子区间。check-g22 515 项 Python、6 项 Rust、Chromium、WebKit 通过。另补带签名或扩展名线索文件的自动分派及未知队列，10 项结构专项、TypeScript 通过。分析版本 3.31。

## E · G21 即时通讯

扩展 QQ、WhatsApp 物理表，预置 Mattermost 兼容布局。新增 activity.roster、按账号回查成员声明和发言来源、当前同目录联系人匹配、视频到发帖人逐跳定位。改名 Mattermost 库漏绑附件已修复。对账页只临时保留当前案件与版本的一次完整比较，翻页按位置读取，切换口径或研判版本后重算。

check-g21 在分析版本 3.33 的独立副本通过 Python 541 项、Rust 6 项、Chromium、原生 WebKit，其中包括其他工作区同时落地的 plist 与 MMKV 回归。随后补测即时通讯、跨库身份及 KV 22 项通过。单独在原工作区运行依靠生成样本的早期用例曾遇旧 DEX 头异常，改在独立副本从正式脚本生成样本解决，原测试材料保留。

## E · Dispatch #01 · G22 收口与 G03 重复键反例 · 3.34

[已实测证实] 新增明文 MMKV 物理追加流和登记伴随件校验，按同源路径绑定运行。保留头部、填充、每次覆写、置空、坏字段和不可读区间。长中文文本、UTF-16、普通应用文本与弱文件头碰撞均有反例。完整字节串可从 `storage_put`、`storage_delete` 回读。主头与伴随长度冲突不扩大读取范围。详见[支持矩阵](04_PARSER_SUPPORT.md)。

[已实测证实] `scripts/gen_fixtures.py::g22_storage` 独立生成二进制归档 → Protobuf → XML plist → JSON 的合成样本。对照同一 SQLite BLOB 和 MMKV 原值的摘要、路径与节点，检查共享目标、循环、越界、未知类和版本、截断与预算。XSH 和 JSON 连接配置对同名键保留全部出现明细，已有 S13 无重复键投影沿用原结构。详见[保真说明](03_EVIDENCE_FIDELITY.md)。

|检查范围|本轮结果|
|---|---|
|核心 5 个测试模块|48/48，分别为 `test_mmkv` 5、`test_kv_storage` 12、`test_keyed_archive` 9、`test_objects` 15、`test_fidelity` 7。新增 29 个测试方法。嵌套前缀及单字节扰动 2,162 次按 1 个用例计|
|关联回归|包含核心模块，另加 `test_computer`、`test_ios_system`、`mobile_formats_cases`、`test_harmony`、`test_im`。原工作树与隔离副本各通过 88/88|
|静态与契约|`python3 scripts/check.py`、`python3 scripts/protocol.py`、`python3 scripts/protocol.py --check` 通过，沿用现有 `analysis.structure` 参数|
|独立副本 `./scripts/verify.sh`|退出 0。Python 553/553、Rust 6/6、TypeScript 离线检查与构建、29 项本地资源、Chromium 和原生 WebKit 通过。各套件包含重叠用例，不累加|

原目录旧演示 APK 的 DEX、ELF 告警曾使 `tests.test_mobile_apps.MobileAppsTests.test_sample_mobile_pagination_and_residual_storage` 失败。在副本中重新生成 78 个演示检材后，单项与整套复测均通过，保留原目录夹具。全量快照包含 G21 已完成的明文布局，未纳入之后并行新增的 G28 磁盘协议和实现。保留工作树和 Git 索引，未跑 `--clean`。G22 维持 `SYNTHETIC_VERIFIED`，下一步按工单指向 G21 联合复测。

## E · Dispatch #02 · G20、G21 × G22 · 3.35

[已实测证实] 四项交付完成合成验证。分析器从 3.34 升至 3.35，使旧缓存失效。保留现有 RPC 和协议生成物。G20、G21、G22 均为 `SYNTHETIC_VERIFIED`，接续 G28 多分段镜像、文件系统与仿真预检。来源和限制见[支持矩阵](04_PARSER_SUPPORT.md)，复现命令和断言见[回归索引](07_REGRESSION_TESTS.md)。

| 交付 | [已实测证实] 合成结论 | 复核入口 |
|---|---|---|
| NTQQ | 同号传统 QQ 隔离，UID/UIN 只有同快照唯一明示配对才建边。行内声明、冲突对端、后续提交的身份表均不能补证。FTS3/4/5 内部内容只读一次。合并转发父 1 子 3 | `tests/test_ntqq.py`、`tests/test_im.py` |
| 微信 | 嵌套 XML 和拍一拍保留重复节点路径。发起、确认、退回、过期与红包分态。仅有聊天凭据时确认付款 0 分，独立流水只计一次。朋友圈、评论和收藏不计聊天主表 | `tests/test_wechat_layers.py` |
| 鸿蒙 | 本地报告 §4.3 的 24 个包名与实现双向差集均为空。系统共享媒体库单列。通用备份名校验完整文档与平台字段。同一用户、账号、库名、摘要下 3 个显式实例隔离 | `tests/test_harmony.py` |
| G21 × G22 | 同一段 60 字节 BLOB 在五种布局逐项核对摘要、区间、键路径和未知项。V06 单侧差 1 / 3，V08 名单外发言 2、未发言成员 3。迟到 WAL 令旧引用失效，历史原值仍可复查 | `scripts/gen_fixtures.py::g21_payload`、`tests/test_im.py::IMStructureTests` |

[已实测证实] 核心 4 模块在原工作树通过 47/47，新增 28 个测试方法。关联命令指定 21 个入口，含引入的测试类共涉及 24 个定义模块，隔离副本通过 241/241。原目录保留旧演示 APK，副本重建 78 件合成检材。各套件相互包含，计数不累加。

[已实测证实] `python3 scripts/check.py`、`python3 scripts/protocol.py`、`python3 scripts/protocol.py --check` 和 `git diff --check` 通过。协议生成前后 `apps/desktop/src/protocol.ts` 的 SHA-256 一致。独立源码副本 `./scripts/verify.sh` 退出 0，Python 603/603、Rust 6/6、TypeScript 离线检查与构建、29 项资源校验、Chromium 和原生 WebKit 全通过。验收包含当时的 G28 至 ext 夹具，未纳入其后并行开发的虚拟盘改动。

复核记录保存在 `test-results/post-audit/dispatch02-WNYMi8/`。以 `accepted.log` 和 `accepted.sha256` 核对完整验收及源码快照，`scope.log` 核对 25 个源码、夹具生成器和测试文件与该快照逐字节一致，`dispatch.sha256` 包含收尾后的 6 份文档。前序运行遇到沙箱拒绝本地 IPC、联系人姓名冲突预期错误、Chromium 结算等待超时以及并行 ext 夹具更新。更正冲突断言、同步夹具后在允许本地 IPC 的环境复跑，未放宽超时或跳过测试。没有实机、加密库或独立商业对照。未暂存、未提交、未执行 `--clean`。

### 本轮文件清单

共 31 个文件。新增 `qq_nt.py`、`qq_nt_elements.py` 和 `test_ntqq.py`，其他为增量修改。列表只统计 Dispatch #02，不包含并行磁盘工作或验收输出。

```text
apps/desktop/src/mobile.ts
scripts/gen_fixtures.py
services/daemon/forendock/analyzers/__init__.py
services/daemon/forendock/mobile/app_tables.py
services/daemon/forendock/mobile/apps.py
services/daemon/forendock/mobile/context.py
services/daemon/forendock/mobile/harmony.py
services/daemon/forendock/mobile/im.py
services/daemon/forendock/mobile/links.py
services/daemon/forendock/mobile/lookup.py
services/daemon/forendock/mobile/matches.py
services/daemon/forendock/mobile/observations.py
services/daemon/forendock/mobile/qq.py
services/daemon/forendock/mobile/qq_nt.py
services/daemon/forendock/mobile/qq_nt_elements.py
services/daemon/forendock/mobile/reconcile.py
services/daemon/forendock/mobile/roster.py
services/daemon/forendock/mobile/routing.py
services/daemon/forendock/mobile/service.py
services/daemon/forendock/mobile/structures.py
services/daemon/forendock/mobile/wechat.py
tests/test_harmony.py
tests/test_im.py
tests/test_ntqq.py
tests/test_wechat_layers.py
docs/DECISIONS.md
docs/development/01_PROGRESS.md
docs/development/04_PARSER_SUPPORT.md
docs/development/07_REGRESSION_TESTS.md
docs/development/09_NEXT_TASK.md
docs/development/tasks.json
```

## E · G28 分段、逻辑摘要和 FAT

按登记来源和同级目录组装编号段，改名可传入完整有序 URI。disk.plan 只预览。disk.scan 对各段先后校验，分区可暂停和跨进程续读，整个扫描通过复核才允许 disk.contents 查询。disk.materialize 支持完整文件或逻辑范围，通过派生 API 登记、绑定全部分段。当前完整库同步交接同路径 WAL、SHM、journal。预读与正式扫描的伴随件按逻辑根隔离，重验相同文件不重复挂接。

images-6 的 13 项测试通过，包括索引末端 2300 个额外目录项、32 MiB + 4 字节 FAT32 文件、跨段读取、镜像 CRC / 整体摘要错误、交叉簇、分配表分歧和迟到段撤销。尚未用独立采集器实物验证。

### G28 · 逻辑镜像桌面与原生窗口

阶段 E 镜像在上列文件系统和容器子集通过合成验证，未提升为独立实样验收。check-g28 普通全套 610/610，Rust 6 项及 Chromium、WebKit 通过。随后单测检查包内扫描时发现资源清单缺少磁盘模块、筛选重绘后窗口点到旧元素和最新作业没有阶段计时。修正后按真实单调时钟记录每次执行的核验、逻辑哈希、读目录、复核或提取各阶段。disk-timing 10/10，pack-g28d 自签名本地包核对 269 个文件资源及两条独立读盘路径得到的报表摘要，WebKit 目录层级、内容范围、EX-14 和 7 赛道均通过。

## E · G30 媒体定位、识别、复核

用真实 Apple 接口读取完全合成的图片与录音。进程沙箱中的语言枚举与本机实际运行结果不同。独立副本的 real-native-media2 原生两项均通过，无跳过。分别识别“FD CASE 2468”及中文录音中的“北京欢迎你”。这仅验证集成，不代表真实录音、照片准确率。av-units 的 10 项核对受控模板、字节位置、异常记录、人工修订、证据撤回和重启。av-records2 的 34 项包括原有工单与字段回放。

### G30 · 统一时间、位置、识读与答题

[已实测证实] 分析器 3.37，协议仍为 2。时间线支持按源排查移动观察、赛道实体及媒体声明，同秒按纳秒对齐。位置视图只画坐标系兼容的点，不作轨迹判断。图片比较区分内容摘要、缩略图与感知相似。音频从本地窗口取样，区间先核对波形再提交。图片在显示坐标中拖框，记录原始框、换算像素及方向。移动记录与时间线可跳回来源，当前已复核的媒体文字可绑定赛题。

首次 check-av-full 的 656 项中 3 处失败。同步 31 个外部命令注册项与工具说明。鸿蒙 20,003 条键值文件处理超过同步 RPC 的 20 秒返回点，任务继续运行。测试改为轮询同一任务直至终态，仍严格核验记录、缓存和重开。在暂存段内复用刚插入行的 rowid，段外仍按运行查询。独立用例的两次墙钟时间为 14.188 和 11.815 秒，未做统计推断。另修正 Windows 事件增加字段后卡片只列前八项和略去 VFS 值的问题，保留原纳秒断言。

check-av-2 的完整功能链在独立副本通过，Python 658 项，Rust 6 项，前端构建清单 33 项，Chromium、WebKit 自测和 282 项资源打包验证。`--clean` 最末 Git 状态检查退出 1，原仓库未暂存或清理。随后新增全案查找、版本复核和人工签署的严格导出。首次导出未重建识读关联文件，改成提交和导出复用关联来源解析，av-search3 的 33 项通过。

### 阶段 E 联合回归

check-e3 使用源码独立副本执行常规 verify，退出 0。Python 660/660、Rust 6/6、离线构建和协议一致性通过。Chromium 实际选择波形时间区间、提交人工记录、从全案命中回到复核，WebKit 通过原生窗口片段、频谱、逻辑镜像、EX-14、DAG 与 7 赛道。G30 在本次支持范围内为合成验证，未取得独立真实真值。验收日志 test-results/post-audit/check-e3.log。

复查 C4 发现旧式 WAL 前缀扫描仍受 32,768 帧和 128 MiB 约束，自动历史和主动扫描分别仍有 5,000 行和 50,000 行的比较窗口。单次提交变化数量多时会注明不完整但无法继续比较其余行。接续 G09/G11/G13 扩大验证。

### C4 增补 · WAL 帧与提交日志

long-wal-repro.log 复现 SQLite 512 字节页的 33,410 帧在第 32,768 帧中断，首次大事务没有提交。改用临时页号与事务索引，增长只核对本事务实际写入的不同页数。单元定位按页查历史，不再为每个结果重新复制全部帧目录。末帧损坏保留 1 个已确认提交，健康版为 2 个，输入不变。long-wal-2.log 回归 47/47。大事务事件行与主动扫描结果另验，不能由帧数推断。

### C4 增补 · 大表差异和中途续读

3.38 在临时 SQLite 中按原主键或物理 rowid 比较相邻版本，变化事件与结构目录按需取出。row-stream-repro.log 的 4,993/10,031 条自动历史现在得到全部 10,031 条。另一合成库主体 50,003 行，末尾更新、缺失和重新出现 7 条变化均正确。旧运行仍可按编号读，新版本不可接用旧断点。主动扫描已测同笔内暂停、重开、继续，自动导入已测 #31 取消、#32 接续及摘要失配隔离。详细对照见 05–07。

check-c4r 针对目录和初版分段扫描，666 项 Python、6 项 Rust、Chromium 提交目录回跳和原生 WebKit 常规全套通过。后加的快照恢复、损坏断点重建、目录缓存及状态提示分别通过定向测试，需再做整体验收。

### G02、G03、G09、G13、G25 补验 · 宽表与超大单值

3.40 在 SQLite 本机列数上限、超长及空标识符、原件与 WAL 派生、超过单值预算时恢复其余行等合成测试通过。真实桌面桥接 10 项通过（inc-native-1）。数据库全文检索在 values-search-before 仍把内部读取器名当正文并漏掉延迟字段，values-search-1 的 9 项已通过。独立 Chromium 运行 wide-ui 通过表序号、末列、定位和原始字节派生。检索跳转及最新工作树仍需再验。

check-wide3 中媒体检索对短词 B43 偶发多命中，已复现审核摘要本身包含该串。测试对照实际审核字段并单独验证更正字段，连续 32 次通过，未在产品屏蔽其他命中。check-wide4 共 695 项，1 项目录缺失，本地补充 ARM64 仿真预检工具说明后两项文档测试通过。

## 2026-12-15 · Dispatch #03 与 #04 并入分析器 3.39

[已实测证实] 本工单的版本以 `services/daemon/forendock/analyzers/__init__.py::VERSION = "3.39"` 为准。上文 3.40 是并行 SQLite 工作的记录，保留其实现。本轮 `timeline.py` 将时间线索引升至 5，`disk/jobs.py` 采用 `logical-volume-v3`。旧案补充新实体须重试原导入任务或复导，卷内日志须重跑 `disk.scan`。`tasks.json` 按 `tasks[].status` 统计为 29 张 `SYNTHETIC_VERIFIED` 和 1 张 `BLOCKED`（G05 缺外部独立样本），本轮不变更工单结论。

| 范围 | 实装与核验 |
| --- | --- |
| #03 主机与服务器 | [已实测证实] EVTX 模板和载荷、远控配置及带时间依据的会话、宝塔和 1Panel 表列与行定位、本地 AI 消息和工具调用。保留[独立验收原文](10_HOST_SERVER_P0.md)，本轮重跑 `tests.test_host_server_p0` |
| #04 A | [已实测证实] 独立 `$J` 及 NTFS `$Extend/$UsnJrnl:$J` 共用 V2/V3 解析。跳过空洞，分离损坏页和未读范围。卷内索引经复核后发布，可回跳原始位置。USBSTOR 与 MountedDevices 记录所属键写入，UserAssist、BAM、DAM 记录有效执行时刻，ShimCache 记录文件修改时刻 |
| #04 B | [已实测证实] Android Sparse v1 的 RAW、FILL、DONT_CARE、CRC32 通过 `disk.source` 接入计划、逻辑校验、目录和单件原子派生。空洞按窗口合成，核对每个 CRC 前缀和非零头校验值 |
| #04 C | [已实测证实] `vm.plan/detail` 给出分区和引导器、PE/ELF 架构依据、ARM 与 x86 路由、Windows 当前控制集、Linux 固定设备提示、加密阻断。父盘只读、独立差分层、断网和禁共享均有预演断言。未执行虚拟机或外部转换 |
| #04 D | [已实测证实] [能力矩阵](02_CAPABILITY_MATRIX.md)、[字段与回跳](04_PARSER_SUPPORT.md)、[回归入口](07_REGRESSION_TESTS.md)、[证据边界](08_KNOWN_LIMITATIONS.md)和[接续条件](09_NEXT_TASK.md)与本页同步。共享树专项 #04 为 45/45，含 #03 为 77/77，含关联模块为 191/191，各口径重叠 |

### 本工单文件清单

按本轮实际编辑路径去重，共 33 个文件，含 7 个新文件。已有文件可能同时含并行修改。下列花括号按文件名展开。

```text
apps/desktop/src/{api,database,disks,tools}.ts
scripts/{gen_fixtures.py,ui_actions.mjs}
services/daemon/forendock/analyzers/{__init__,computer}.py
services/daemon/forendock/disk/{catalog,jobs,ntfs,preflight,source,sparse,volumes}.py
services/daemon/forendock/native/{headers,hive,usnjrnl}.py
services/daemon/forendock/{simulation,timeline,tool_hub}.py
tests/test_{android_sparse,registry_deep,usnjrnl,vm_preflight}.py
docs/{DECISIONS,TOOLCHAIN}.md
docs/development/{01_PROGRESS,02_CAPABILITY_MATRIX,04_PARSER_SUPPORT,07_REGRESSION_TESTS,08_KNOWN_LIMITATIONS,09_NEXT_TASK}.md
```

### 3.39 合并后 · SQLite 读取器 sqlite-storage-3

[已实测证实] 保留并行工单全局 3.39。engine._parse 对 SQLite 单独附加 `sqlite_values.STORAGE_VERSION`，交付收据记录 `sqlite_reader`，全案检索轮次为 case-find-4。原 3.40 指前一份隔离测试快照。仅切换存储版本时再导两件，命中缓存从 2/2 变为 1/2，随后回到 2/2。

idx-before 在索引表大字段与后续行报错。idx-2 通过 28 项，idx-native-1 通过 20 项真实 IPC 与存储测试，idx-3 通过 16 项，含三个 rowid 别名均占用时的完整检索与物理复核。check-inc2 通过 Python 726 项后，Chromium 发现新派生使旧搜索失效却仍被请求。已在生成字段文件后清空旧页、保留查询、提示重查，inc-ui2 复验通过。

### Dispatch #04 · 3.39 隔离总验回执

[已实测证实] `main` 的独立源码副本执行原版 `./scripts/verify.sh`，退出码 0，末行 `ForenDock checks passed`。共核对 407 个源码与项目文件，生成 78 件合成样本。未执行 `--clean`、提交或清理共享树。

| 验收层 | 实测结果 |
| --- | --- |
| Python 3.12 | 98 个测试模块，735 个不同用例 ID，735/735，91.718 秒。统计取 `unittest discover` 及同一快照的发现清单 |
| Rust | CRC 桥 1/1，桌面桥 5/5。Cargo 使用 `--offline --locked`，预览目标与文档测试各 0 项 |
| 桌面 | TypeScript 5.9.3 检查和离线构建通过，本地资源 33/33，原生窗口及离线媒体助手构建成功 |
| 实际运行 | Chromium 七页、赛道、仿真及隔离流程通过。原生 WebKit 本地连接、媒体、逻辑镜像、移动、DAG 及七赛道自检通过 |

[已实测证实] 前五次隔离运行依次遇到 SQLite 原生大字段、检索派生后旧页、生成列、同库重开时序和移动模板循环导入问题。保留并行修正，本轮修复旧表控件时序并保留重开断言。最终完整门禁和独立 Chromium 均通过。运行后共享树继续加入移动模板协议、实现与测试，未计入上述 735 项。对共享树另核 `scripts/check.py`、`scripts/protocol.py --check`、`git diff --check`、`npm run check` 和 `node --check scripts/ui_actions.mjs`。

本机未入库验收目录为 `test-results/dispatch-04-339/`。`verify.log` 为完整成功日志，`attempt-01.log` 至 `attempt-05.log` 留存先前失败。`release.sha256` 对应隔离快照，`tests-discovered.txt` 列出测试 ID，`files.sha256` 为收尾时 33 个编辑文件的整件摘要，`after-snapshot.txt` 列明快照中与共享树收尾时不同的文件。两个清单均含各自时点已有的并行工作。

### 未知库重算与覆盖复核

[已实测证实] map-before 在跨 50,000 行与 8 MiB 的模板输入上分别失败。修复后，check-mapping1 的常规验收通过 Python 738 项、离线 Rust 检查、桌面 Chromium 和原生 WebKit。预览、应用和回滚可经案件任务队列执行，预览按页返回，暂停后仍可看到已发布的旧版本。map-cov-before 另复现两个问题，直接应用时数据库仍为 PENDING，未映射的延迟字段被视为 present。custom-4 使用本次扫描时同一快照的分母，按基表和联表各自的实际位置计数，map-cov1 通过 21 项。

### G23 · 候选发现与起草

[已实测证实] map-discover-before 新增的两组测试先失败，分别出现非法名称和后两表采样为零。独立采样与精确原名引用经 map-discover1 的 27 项和 map-jobs2 的 28 项核对。check-mapping2 通过 743 项、桌面构建、Chromium 和 WebKit。并行截图首次在账本来源未填入时停止，补齐表单焦点与来源检查后 map-screens2 成功，人工检查发现 302 列的列单挤占起草表单，改为可展开完整列单。

### 会话目录和上下文

[已实测证实] threads-inspect1 通过 13 项。新增 mobile.threads 与 activity.get 的 inspect、item 投影，按运行及原生身份隔离。按发送者筛选保留草稿，主表需另选证据层。直接读原列文字能查看实际命中路径及值。不同提交的同表键变化可以分别核对。加入窄索引和不可跨版本复用的翻页位置后，threads-20003b 与旧方法结果摘要相同。

### G04 / G17 / G24 / G25 · 会话阅读与 JSON 导出取证

[已实测证实] 先前上传递的 JSON 位置缺文件字节，见 json-coord-before.log 三项失败。json-coord-version-before.log 复现相同文本命中记录首字节、换版分段重导遇到完整性约束。已将专属读取器修订同时写入文件缓存和运行身份。四件重导分别换 JSON 和 SQLite 版时，命中 2/4 和 3/4，旧答案仅在相关来源换版后过期，重复导入回到 4/4。json-refine2.log 通过 53 项，json-ui1.log 通过 Chromium 双流程。2,000 行快速核对摘要与 S5 生成结果一致，缓存 2/2，原件变化 0。初版 check-thread1 完成 Python 771 项后遇到两个提交按钮，已明确选取“搜索”。

### JSON 断点与处理任务回跳

[已实测证实] json-cont-before 四项失败。json-source-2 支持在已确认边界内回读同级字段，保留异常字段原始区间，未知类型或重复键的数组项单列，原序号不重排。json-cont3 通过 29 项，json-cov 通过 14 项，其中包含重复测试。

check-json1 达到 809 项 Python 和 Chromium 通过，WebKit 最初未能找到会话。演示库的 messages 尚待映射。补入实际模板预览、保存、重算并核查消息后，wk-thread-map1 又发现默认的处理任务缺少阶段信息。修复模板阶段计时、队列标签、查看结果跳转后，map-dag-2 通过 8 项，wk-thread-map2 和 map-dag-ui2 分别通过 WebKit、Chromium。

### 全案检索与原始位置

[已实测证实] search-coords2.log 通过 19 项。search-coord-dense-before.log 记录同一 GB18030 父字段的 771 个命中发起了 771 次读取。改为按源顺序遍历，search-coord-dense-after.log 的 13 项全绿，合成 257 组的全部 771 处命中逐个核对了字段路径、键名、行与原始字节，只读取一次父字段。整份原件前后的完整性复核独立执行。第一次桌面回归发现重新打开活动页时跳到首条，已保留相同来源版本和筛选条件下的选中项，search-coord-ui2.log 通过。

### G13 / G25 · 物理字节规模复验

[已实测证实] 2,000 行慢路径 30 组对照通过。单库与大 JSON 两个来源共 40,002 行通过，另测分片 2 万、10 万、20 万、100 万，逐行摘要均与此前一致，原件变化 0。分档计时、查询分位数与计时变量修正见 06。

### G03 / G04 / G14 · 分隔表与交接撤回

[已实测证实] delimited-before.log 的 5 项失败涉及长文、坐标和后续行。独立格式读取及案件报告现共用状态机，未改进程级 CSV 设置。损坏编码、未闭合引号和重复列旧路径分别见 delimited-error-before 与 delim-extra-before。check-delim1 隔离复测 143 项通过。delimited-ui1 发现已撤回交接仍请求原检索，协议先增 report_stale 参数，桌面在每一页验证。delimited-ui2 通过 Chromium 全流程，核对 BCP 物理字节、撤回后无旧命中且保留条件。

### G13、G14 · 工作表分段及原始 XML 定位

[已实测证实] 初始验证暴露行数、字节复读和回执缺失，见 sheet-before、sheet-reader。补充样本复现 XML 残行错指 EOF、重复标题下坏值仍标完整。check-xls4 的 94 项通过。sheet-ui-1 已走到共享串后遇到旧测试所期望的不同详情，按先工作表再 JSON 顺序重新验证两条链路，sheet-ui-2 通过 Chromium 两套流程。sheet-33001 逐行逐列验真，规模见 06。

### G08、G14 · 无扩展名和错误扩展名

[已实测证实] renamed-before 中 3 项未能分派，renamed-1 发现同目录有 3 份报告却只一份引用晚到图片。依赖图现核对已发布的相对路径，重开案件后只重算对应来源。renamed-2 四项通过。

## 2026-12-15 · Dispatch #05 和 #06 并入分析器 3.40

[已实测证实] 当前版本按 `services/daemon/forendock/analyzers/__init__.py::VERSION` 计为 3.40，协议 v2 不变。沿用 [#05](11_P1_DB_BROWSER_WXAPKG.md) 的离线数据库、桌面浏览器、扩展结构和小程序包能力。新增 Firefox 异常类型诊断及赋值与公开 URL、AppID 共存检查。此前关于 3.39 的段落为历史回执。

[已实测证实] [#06](12_P1_WINDOWS_MOBILE_ENTERPRISE.md) 接入 Prefetch、回收站配对、快捷方式深度字段和时间线。可读 ADB、MIUI 成员经派生链进入现有解析器，四厂商备份识别保护状态。钉钉、飞书、企业微信可读库按完整租户维度关联。P1 五套合计 98 项通过。`test-results/dispatch-06-340/verify-3.log` 对应快照全量 Python 887 项、Rust 6 项、Chromium 两套与原生 WebKit 通过。并行开发的后续改动单列在回执中。`tasks.json` 仍为 29 个 `SYNTHETIC_VERIFIED` 和 1 个 `BLOCKED`（G05）。

[已实测证实] 终验以 `test-results/dispatch-06-340/verify.log` 与 `verify-5-source.sha256` 为准。包含新增 HTML 回归的独立副本通过 Python 893/893、Rust 6/6、Chromium 两套和原生 WebKit。`drift.log` 的 27 项本轮清单均与快照一致。其余并行变化另做 81 项关联复测和前端静态检查。

[本地未见实现] #05 登录、钱包及硬编码密钥的定向原值导出未纳入交付。真实设备与独立真值验收未完成。

### G25、S5 · 紧凑索引、查询隔离与字面量

控制面新增 literal 文本类型，CLI 的 --text-json 和桌面显式 JSON 输入能检索原始换行、NUL 等值。literal-ui1 与 html-ui-2 核对消息、会话、全案搜索及条件面板重绘。S5 数字查询曾反复重建三元组候选和融合结果。s5-num-before、s5-jump-before2 和 s5-compare-before 分别记录重复计算、回跳重扫和全量对照污染查询计划。改为首次取窗时选索引，候选与分页位置按同一证据版本管理。s5-num-3 通过 135 项，s5-jump1 通过 66 项。独立副本 check-sheets5 在应用 HTML 变更之前通过 Python 887 项、Rust、Chromium 和 WebKit，普通验收退出 0。逐档结果见 06。

百万档新案件目录逻辑采样峰值 13,624,018,580 → 7,395,381,932 字节。另轮启用小结果集复用后 7,403,002,428 字节，输入变化 0，逐行结果 SHA-256 一致。没有将 2 万档逐页对照外推为百万档逐页通过。

### G14 · HTML 表格与卡片原字节

html-before 复现五项缺口。html-1 在单行答案门禁与字段复读处失败。保留多行原值并核验摘要，另验单行提交和错误偏移；重复表头按列序号核实。check-html5 隔离回归 187 项通过。html-ui-1 暴露重绘收起全案检索选项，修正面板状态后 html-ui-2 通过 Chromium，核对选项保留和 HTML 实体字节。xlsx-large-33001 暴露旧验收脚本假定单条必在单页，现检查顺序、版本和每页字节数，再拼合并查正文来源。两格式复验见 06。


## 2026-12-15 · Dispatch #07 · 3.41

[已实测证实] `services/daemon/forendock/analyzers/__init__.py::VERSION` 推进至 `3.41`，时间索引代次 8，镜像扫描代次 `logical-volume-v4`，协议 v2 未改。Windows 新增 ESE/SRUM、JumpList、Amcache、TypedPaths、RecentDocs 和 ShellBags。服务器增加带物理行号的 Web 日志、Docker、Overlay2 与同案同命名空间的 Kubernetes 关联。移动端补 WhatsApp 辅助表、Wi-Fi、定位分源与残留标识。NTFS 增加 VSS 元数据及派生出处，仿真预演核查同节点一层父链。

[已实测证实] [3.41 回执](13_P1_SRUM_CONTAINERS_MOBILE_VSS.md) 记录新增 57 项、两种 Python 与时区配置各 505 项关联回归、744 次成功 RPC 调用的编码上限及 14354 个字节变异和截断输入。原工作区保留原演示文件，独立用例和全量验收在临时目录生成样本。样本证据限于合成数据。

[已实测证实] 最终隔离副本运行 `./scripts/verify.sh`，Python 957/957、原生 CRC64 和 Rust 桥接库合计 6 项、两组 Chromium 及原生 WebKit 全部通过，退出码 0。工作区直接运行新增三套、ToolHub 和 VM 预检共 84/84。`test-results/dispatch-07-341/integrity.log` 复核 415 个开发输入与原目录 80 个夹具文件。
