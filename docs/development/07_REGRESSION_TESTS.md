# 回归索引

S 编号为[原始实验](../audit/06_PERFORMANCE_AND_TESTS.md)，关联工作单不代表已验证。V01–V13、FD-M07 入口在 tests/test_mobile_acceptance.py，EX-14 属于合成评分演示。

|场景|相关工作单|
|---|---|
|S1|G05、G08、G16、G17、G18、G20、G21、G23、G24|
|S2|G02、G13|
|S3|G02、G05、G10、G11|
|S4|G09、G12|
|S5|G15、G25|
|S6|G14、G29|
|S7|G04、G05、G26、G27|
|S8|G01、G03、G29|
|S9|G02、G06、G28|
|S10|G14、G15、G25、G29|
|S11|G11、G27、G30|
|S12|G02、G07、G08、G19|
|S13|G03|
|S14|G09、G12、G13|
|S15|G01、G04、G07、G12|
|S16|G02、G17、G22|
|S17|G16、G24|

| 编号 | 故意制造的条件 | 不能出现的结果 |
|---|---|---|
| X1 | S9＋S12＋S15，把 iOS 哈希名库放进可读归档，再补同逻辑根的日志 | 物理载荷重新登记，旧逻辑消息和答卷却继续有效 |
| X2 | S2＋S16，让超限部分含一条唯一命中，已读部分又含 TL 冲突 | 答“全库不存在”或把备用列命中当作 TL 正文 |
| X3 | S3＋S17，让草稿、现存副本和仅索引出现具有相同正文 | 合并为一条“已删除且发送过”的消息 |
| X4 | S10＋S5，同一报告转七种格式后确认、撤销映射，增加另一个设备的同文消息 | 七份相互佐证，或把第二个设备误并。提速后漏掉正确行 |
| X5 | S7＋S8＋S15，同一来源支撑三题，第四题来自独立来源，变件后再恢复原字节 | 原三题自动恢复签署，或第四题也被无差别作废 |
| X6 | S4＋S14，选第 65 次提交做题，打开放大视图与复算再撤回一条映射 | 用第 64 次或第 70 次的值替代第 65 次，或保留失效的推导结果 |

### S15 与 X5

使用开发包 S15/fixtures.py check samples 复核 11 个原样输入。仓库根设 PYTHONPATH=services/daemon:.，python3.12 -B -m tests.s15_cases <S15/samples> <新目录> 生成逐案回执与 actual.jsonl，再运行 python3.12 -B <S15/score.py> check <新目录>/actual.jsonl。记录由 ProjectHub 真实登记、分析、提交、报告和案件包读回。正式 unittest 入口 tests.test_s15 自建小库，覆盖到件次序、失败、重开和发布竞态。

### S13

tests.test_fidelity 对比 11 件自建输入、3 张普通表、非法 TEXT 与 BLOB、失配字节、错误行、跨块检索、黑板、源指纹与分段重组。tests.test_desktop_native 用临时案件将同一行的 60,000 字节 BLOB、无效文本、64 位整数与多段中文经过真实本机桌面读取端逐字节复核。

### S2、S9、S12 的分母

tests.test_coverage 包含文件未命中、失败无运行、未处理、目录、路径异常、改名库、空表、跨版本读取、未知对象和预算边界。核验真实 6 行、20 个字段、其中 3 行 15 列值被投影。大样本见 scripts/verify_single_db.py。

### S7、S8、X5

tests.test_field_proof 核对 UTF-16、混合行尾、越界、WITHOUT ROWID、多列主键、原始长整数、CLI 与 MCP、移动运行、篡改回执和恢复原字节后的跨题失效。单行实验见 test-results/post-audit/g04-before.log 和 g04-after.log。

### G05 独立收件

制样方交付 source 目录与目录外的 public.json。sample 含 corpus、version、split（synthetic、holdout、historical）、platform、app_build、device、root_alias、producer。files 按相对路径给出 SHA-256。probes 是查询数组，例如 `{"id":"q1","method":"mobile.messages","params":{"view":"raw_only","msg_id":"5"},"path":["body_text"]}`。标注方在运行前封存 truth.json 和其 SHA-256。真值文件含清单文件字节的 public_sha256、reviewer 与按题号记录的 labels。每项为 value、absent=true 或 unknown=true 之一。制样、运行与判分应物理分开，采集机只拿到清单及检材。

```sh
python3.12 -B scripts/blind_collect.py --public public.json --input source --receipt out.json
python3.12 -B scripts/blind_score.py --receipt out.json --receipt-sha256 "$RECEIPT" --truth truth.json --truth-sha256 "$KEY" --report score.json
```

RECEIPT 来自采集机输出，KEY 取标注方事先封存值。评分端按 JSON 类型对照，保留重复位置、冲突值、缺失字段、错误和未知真值。未覆盖输入不能据此确认全库无记录。所有输出采用新文件名，排名需独立人工核对。测试样例与完整键名见 tests/test_blind.py。

### A 阶段原包复核明细

以下列出实际读到的当前正文。完整值及逐案报告回执查 test-results/post-audit/stage-A/actual.jsonl 的 evidence_ref。30 个观察点的独立对照均保持 SUBMITTED，输入指纹与摘要均不变。late、repeat 和 reopen 的旧答均为 STALE，严格导出均为 BLOCKED，均无旧正式输出。

|组|before|late|repeat|reopen|batch|side-first|
|---|---|---|---|---|---|---|
|01-wal|第一版-v1|第二版-v2|第二版-v2|第二版-v2|第二版-v2|第二版-v2|
|02-wal-cut|第一版-v1|无|无|无|无|无|
|03-shm|第一版-v1|第一版-v1|第一版-v1|第一版-v1|第一版-v1|第一版-v1|
|04-journal-marker|第一版-v1|无|无|无|无|无|
|05-journal-sqlite|第一版-v1|无|无|无|无|无|

### S9 归档

tests.test_expansion 检查散件、改名、嵌套、GZIP、TAR、重名、坏 CRC、链接、路径穿越、目录截断、分卷标记、预算与按需补提、取消回滚、原件变更、畸形程序头及正反序 WAL。两次实际查询见 test-results/post-audit/g06-before.log 和 g06-after.log。

### S12、X1

tests.test_backup_dispatch 以相同字节的三个散件对照分片载荷。X1 先导入含清单与主库的 ZIP 并提交具体字段，再以同路径更新 ZIP 并增加真实 SQLite WAL。另测单独补入缺少清单项的对应日志，应拒绝显示旧正文，另一稳定来源的签署保留。重名载荷、缺日志、清单属性错误和无关同名库均有反例。

S1、S12 见 tests.test_routing。六种数据布局同时非空，带未命中统计表。另测空照片表和空 Telegram 表、同名不同列、同列不同包、导出字段和聊天表共库、命中数、二次缓存与原件不变。

S17 见 tests.test_wechat_layers，日志 g16-before-queries.log 和 g16-after-queries.log。另覆盖非虚表同名候选、重复服务端号、同名成员、错误卡片、明示删除、媒体类型与群前缀矛盾。

S16 见 tests.test_telegram_fields。g17-before.log 和 g17-after.log 对照相同合成输入。第 11 行发送时间差 5 秒、发送人 29 与 user:26、原列与对象正文不同。验证 8 条 trace 回读及 1062 字长正文。

tests.test_mobile_links 验证六个消息引用、四种身份情况、迟来文件重新发布以及压缩包内部根隔离。定向回归 12 项通过。G17 桌面初测分歧详情超过首屏，已补 UI 用例逐页点击核对。

tests.test_mapping_inference 通过四种时间单位，未知表主外键、二进制 plist、嵌套 Protobuf、重复字段、截断、控制面预览、结构漂移与不扩行反例。保存、复算、撤销沿用 tests.mobile_rules_cases 的原子性检查。

阶段 B 日志见 test-results/post-audit/check-B.log、check-g24.log 和各自 sha256 输入清单。放行到 C 限于实际通过的功能与打包检查，不将 Git 洁净度记为通过。

S4 由 tests.test_sql_snapshots 逐提交核对主库、真实 WAL 和派生库。S3 由 tests.test_recovery_quality 和 scripts/verify_recovery.py 分别核对结构、真值及现存副本。

tests.test_active_scan、tests.test_sql_integrity 和 tests.test_sql_snapshots 合计 16 项通过。UI 在 quarter.sqlite 上实际发起第 2 次变更扫描，核对旧值、新值和提交边界，执行快速和完整检查。

S2、X2 用 scripts/verify_single_sources.py 同批验证 TL 冲突与末段唯一命中，检查原始 SQL 备用列。tests.test_large_sources 复核取消后行号、已保存 512 行、后段故障仍存 1024 行、查询不可见和热重入。tests.test_combined_sources 覆盖 X3 与 X6。tests.test_stream_json 验证跨块转义、后置元数据、GB18030、长整数、浮点数字面量、非法行、重复键和前缀边界。

S10、X4 使用 `python3.12 -m unittest tests.test_handoff`。七种合成报告换名后仍定位至原文件、行、列/单元格/指针，22 位带前导零编号、扩展列及 SHA-256 完整。另测 BCP、缺列、重复列、未登记路径与登记后的变化。

### S5 与跨层检索

test_search_index 在关闭 lookup.candidates 和 lookup.prefix 后重复取整页，比较每条字段、次序、分片、游标。包含原文、替代编号、附件摘要、编辑、冲突、弱候选和裁决撤回。test_case_search 走真实案件对象，覆盖跨块文本、WAL 当前值、手机记录、数据库、历史和中断重开。检索匹配保留字段路径，命中次数并非独立消息数。桌面以 206 份无关先导入件核验跨页和跳转。

### S7、V02、X5

test_ledger_proof 覆盖同为 348 分的尚欠、已付和净额不能互换，CNY / USD 分列，50 − 5 − 10 = 35、退回 2 后为 37 万元。缺失方向、来源类型、项目、币种、交易号等均保留待核原因。超长备注、改名 JSONL、截断尾部、改列名、整数超出 JS 安全范围、冲正和改写回执有独立断言。共用第二来源的三题失效，恢复原字节不恢复签署，第四题保持有效。

### G27 · S7 / S11

test_action_matrix 从运行中目录读取 CLI 和两种 MCP 权限范围，逐项传参校验实际业务回执、帧长及 Schema。vm.control 中分组选择使用 action，实际动作使用 operation。只在预演环境测控制请求，未启动虚拟机。校验 7 条赛道的原生导航和结果。test_investigation 以来源冲突、待核、计算、选定来源、未知问题、恢复和签署篡改回放覆盖调查路径。签署前取消、独立取消等待、手工回复、回执导出与切案权限分开断言。

### G29 · S6、S8、S10

以模拟执行器检验 mmls、fls、7zz、ewfinfo、qemu-img、capinfos、tshark、exiftool 共八套参数，七套模拟成功和一次诊断拒收。三种 GUI 只准备，另用 Mock 验证启动和变更拒收。传入超 64 KiB 且含非法 UTF-8 的合成输出，末字节与原始摘要保留。S8 首次计数包含项目创建事件，调整为事件序号终止于 10,240 后，事件载荷保留 10,000 条，审计保留全部。A/B/A、重开与签署、内容去重、旁证、历史包机评重建、67 个核验事项跨页、篡改和跨案拒收均有断言。S10 回流时校验工作副本和共同上游，撤回后旧工单不再显示为可比较。

### G18 · S1、V01

合成展开树验证 513 个安装事件、超过 64 KiB 后属性、非法 UTF-8、重复键、ABX、非零用户与主空间、同名联系人、类型不符和重复外键、通知及离线位置。畸形和 DTD 文档逐项记错，保留已完成项。微信主空间与 user/10 同文同秒，选择设备、包和 user/10 只显示本空间的消息、活动与通知。新增 WAL 使旧详情不可作为当前记录复核，独立属性保持。

### G19 · S12、V03、V07、V09

合成短信有显式与隐式 ROWID、跳号、同名 handle、类型不符连接、空值、缺失键、27 ns、零时标、未支持单位，以及不同设备同名附件。哈希载荷与展开件逐值比较。迟到且大小不符的清单撤回旧归属，未列入的文件仍可按内容解析。V03 额外验证读、下载、预加载、缓存、未知的时间排序和 UID 循环、越界、布尔/数字/字符串。V09 缓存中的 open 保留原字段，不作为阅读证明。V07 核验 19.999999999、20、负值与零，另用真实 sqlite3 合成三次提交，区分历史资产、标记废纸篓、从表中消失、同名新文件。每次校验原件身份、摘要及 4000 字节分页。

### G20、G22 · S1、S16、V11

tests.test_harmony 复核改名安装包、后段模块、展开备份、不同用户、RDB、同步标志、多种动作、损坏数据和 20003 项单映射。tests.test_kv_storage 以独立字节构造器对照 CRC、序号、分片和块位置。tests.test_objects 复核签名与后缀冲突、未知标签、截断前缀、过深、超大区间、长字符串、重复键、实际 SQLite WAL 提交及迟到失效。校验原件指纹、选区 SHA-256、301 项分页和 4000 字节预算。scripts/ui_actions.mjs 从 Hex 选 8 字节应用声明布局并回到原位置，另测窄窗口。

### Dispatch #02 · G20、G21 × G22 · 3.35

[已实测证实] 以 `unittest` 独立测试方法计数，子测试、参数、单行断言均不另计。四个核心模块由 19 项增至 47 项，关联套件的 241 项已包含这 47 项。

| 模块 | 通过 / 新增 | 合成正反例 |
|---|---:|---|
| `tests.test_ntqq` | 10 / 10 | 同库同号 QQ 与 NTQQ、同键异型、同 UID 多个 UIN、无映射和迟到映射、命名与数值列冲突、引用和附件区间、未知 wire 字段、混合 FTS、父 1 子 3、损坏与超限后继续解析 |
| `tests.test_wechat_layers` | 13 / 9 | 重复节点、属性、尾文、转义和 CDATA、多条拍一拍、外层引用与内嵌引用、超深和超限、七种资金卡输入、朋友圈评论及收藏与同名索引分层 |
| `tests.test_harmony` | 12 / 5 | NEXT 24 包及共享媒体域、兼容分支、同库三实例、备份描述三类同名文件、70,000 字节前导空白与尾接文档、重复键、普通设备型号和 API 级别、HAP 默认配置 |
| `tests.test_im` | 12 / 4 | V06、V08、独立 SQLite FTS3/4/5 影子表、五种消息 BLOB、迟到 WAL 撤销、无法识别和多义字节、1,800 节点分页与超预算摘要 |

[已实测证实] `scripts/gen_fixtures.py::g21_payload` 生成 60 字节，SHA-256 为 `8d19eba82f8181055b307343c2aaa778507ee2b35a3d465d99ed88433e4c7ecc`。`IMStructureTests._replay` 按 QQ `MsgData`、NTQQ `elements`、WhatsApp `raw_data`、微信 `BytesExtra`、Mattermost `Props` 分别比较 SQLite 快照、`activity.events`、`activity.get`、`mobile.trace`、按观察和按单元格调用的 `analysis.structure`。每列 10 个节点，1 个未知项。键路径 `["proof","args",1]` 命中“复核”，`mobile.messages` 指回载体 `[4,53)`，坏兄弟节点保留 `{bad}`。逐页核算 `data` ≤ 4,000 UTF-8 字节、响应帧 ≤ 12 KiB。迟到 WAL 导入后旧运行引用失效，提交 1 命中新值，提交 0 仍可独立查证原值。

[已实测证实] V06 左右 109 / 111，交集 108，并集 112，单侧差 1 / 3。V08 目标频道 4 名成员、3 名发言者，名单外发言 2 名，未发言成员 3 名。同名、缺键、重复目标和视频孤件均不补认作者。微信账本测试将卡片的 `ledger_voucher` 补入同一账号后调用 `mobile.ledger`。仅发起和确认两张卡时确认付款 0 分，加入同交易号的已入账独立流水后仅计 1,201 分，约定 5,000 分，尚欠 3,799 分。

在独立源码副本根目录重建演示检材后执行关联套件。保留原目录旧 APK 与并行开发文件。

```sh
export PYTHONPATH="$PWD/services/daemon:$PWD" PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
python3.12 scripts/gen_fixtures.py
python3.12 -m unittest -v \
  tests.test_im tests.test_ntqq tests.test_wechat_layers \
  tests.test_harmony tests.test_routing tests.test_mobile \
  tests.test_mobile_apps tests.test_mobile_acceptance tests.test_mobile_links \
  tests.test_mobile_rpc tests.test_mobile_wal tests.test_objects \
  tests.test_keyed_archive tests.test_kv_storage tests.test_mmkv \
  tests.test_sql_snapshots tests.test_s15 tests.test_coverage \
  tests.test_fidelity tests.test_ledger_proof tests.test_search_index
./scripts/verify.sh
```

### G21 · V06、V08、S1

tests.test_im 使用独立 sqlite3 合成两库计数、改名库、类型不同的同形键、重复键、联系人来源替换、设备与账号干扰、错误的引文或媒体键、Cocoa 纳秒、退出与冲突行、同名用户、孤儿文件、未知对象、2053 条合并转发及名单分页。测试对账翻页只执行一次比较，改判后强制重算。109 与 111 条各自可见的消息键有 112 个并集，不能凭总数差倒推遗漏。无键只有总数的反例保留在 tests.test_mobile_acceptance。人工模板与预置路径各测。Chromium 测试从名单切选名单外发言者，窄屏回读发言与原字段。

* image-matrix 为 45 项镜像与媒体回归，disk-actions 为 14 项真实本地 CLI、MCP 及终端路由。virtual-1 的四组断言覆盖九个布局、显式组合、23 个异常及双头损坏分支。

### G28 · 逻辑读盘与桌面

`python3.12 -B -m unittest tests.test_disk_stream tests.test_disk_jobs tests.test_virtual tests.test_ext tests.test_exfat tests.test_ntfs tests.test_apfs` 在 logical-1 通过 29 项。APFS 两项比较已知克隆内容、检查点、压缩区间和七种负例。Chromium 在 1000 × 710 下进入 CASE、选择报表、复查区间并用新任务提取，打开副本核对首行，再核验原有 FAT 快速入口。

### G30 · S11 / V12 / G27

`python3.12 -B -m unittest tests.test_media_records tests.test_media_providers tests.test_media_correlations tests.test_case_search tests.test_investigation tests.test_field_proof` 核对识别输出、人工修订、案件任务、暂停与恢复、错目标、严格导出、原件不变、无时区、定位越界、亚秒、重复事件及相似图。`tests.test_media_native` 需要本机离线构建的 Swift 程序和已装识别语言。WebKit 自检明确等待非按钮的波形路径。Chromium 通过真实图片拖动、纠错、赛题重开、标签/相似图、经纬度核查和采样回跳，两种宽度检查。全案检索按识读版本回跳另测。

V12 分别复算三条同摘要引用、两个物理路径、一份文件内容和独立缩略图。另有 80 条同一时间的移动记录与一条 EXIF 事件跨页混排，再替换移动来源确认只余原照片声明。20,003 条字幕回放使用 `scripts/verify_media.py`，无外部文件参数。

* C4 的大事务边界运行 `python3.12 -B -m unittest tests.test_long_wal`，含两次提交的定位、原件复核与末帧损坏。另以 `python3.12 -B scripts/verify_wal.py` 交叉验证 128 MiB 以上单次事务。

* tests.test_history_stream 覆盖真实大表后部的变更与复现、超过 10,000 次变化的单笔入库、同笔内暂停与恢复、目录分页、旧运行、缓存命中、自动导入跨重启和被改动的断点。核验此前跨越窗口的记录可见区间、末次是否重现及原件摘要。长历史另运行 scripts/verify_wal_history.py。

* tests.test_sql_shape、tests.test_sql_values 与 tests.test_desktop_native 将列宽、原始表名、长字段、同一行其他字段、WAL 版本、UTF-16 大小端、整数字符串、损坏内容、摘要失效、搜索坐标和真实桌面窗口纳入常规门禁。tests.test_media_records 对受限和不受限检索分别核对更正记录的原始字段。

## 3.39 · Dispatch #03 与 #04

[已实测证实] `unittest.defaultTestLoader` 分模块计数，循环和 `subTest` 不重复计数。#04 新增 45 项，连同 #03 专项共 77 项。共享树 Python 3.14、`TZ=America/Los_Angeles` 通过 77/77。以下五项均计入后面的 UTC 回归与隔离全量，不能累加。

| 专项入口 | 通过 | 正例与反例 |
| --- | ---: | --- |
| `tests.test_host_server_p0` | 32/32 | EVTX 载荷越界与相邻记录、远控时区和对端冲突、面板版本和单元定位、本地 AI 调用跨会话隔离、原件和时间线。分组与历史 47 项口径见 [#03](10_HOST_SERVER_P0.md) |
| `tests.test_usnjrnl` | 14/14 | V2/V3 创建、重命名、删除，1 TiB 空洞跳读、截断和坏页、分片与压缩容器定位、索引回跳、错误父引用、交叉分配、末次复核失败、取消恢复 |
| `tests.test_registry_deep` | 14/14 | USBSTOR、MountedDevices、UserAssist ROT13 和 BAM/DAM 时刻、ShimCache 头与 CRC、跨段 FILETIME、脏 Hive、冲突控制集、超预算、旧结果和时间线重建 |
| `tests.test_android_sparse` | 6/6 | 四种 Chunk 与扩展头、ext4 和 GPT/FAT16、单件派生、前缀及整盘校验失败、长度与块总数、超大零区末端抽读 |
| `tests.test_vm_preflight` | 11/11 | PE/ELF 与架构冲突、ESP 与活动分区、驱动回退、fstab、BitLocker 和 LUKS、分段绑定、损坏来源、重复父目录、复核失败、多字节路径和满快照历史下的 4000 字节与 12 KiB 上限 |

[已实测证实] 共享树 Python 3.12、`TZ=UTC` 的 23 个模块通过 191/191。保留 [#03 所记旧 APK](10_HOST_SERVER_P0.md) 与共享产物。下面的临时目录仅提供样本生成脚本与新生成的样本。`project.demo` 还从 `project_hub.ROOT` 定位样本，故在测试进程内把该常量指向同一个临时目录。产品代码和 `tests` 从共享树加载。隔离全量不做此重定向。

```sh
export PATH="/opt/homebrew/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
python3 scripts/check.py
python3 scripts/protocol.py --check
PYTHONPATH="$PWD/services/daemon:$PWD" TZ=America/Los_Angeles python3 -B -m unittest \
  tests.test_usnjrnl tests.test_registry_deep tests.test_android_sparse tests.test_vm_preflight \
  tests.test_host_server_p0
fx="$(mktemp -d)"
mkdir -p "$fx/scripts" "$fx/tests/fixtures"
cp scripts/*.py "$fx/scripts/"
export PYTHONSAFEPATH=1 PYTHONPATH="$PWD/services/daemon:$fx:$PWD"
python3.12 -B -m scripts.gen_fixtures
TZ=UTC python3.12 -B -c 'import unittest; from scripts.gen_fixtures import OUTPUT; from forendock import project_hub; project_hub.ROOT = OUTPUT.parents[1]; unittest.main(module=None)' \
  tests.test_usnjrnl tests.test_registry_deep tests.test_android_sparse tests.test_vm_preflight \
  tests.test_host_server_p0 tests.test_computer tests.test_server_analysis tests.test_windows \
  tests.test_timeline tests.test_fidelity tests.test_ntfs tests.test_disk_stream tests.test_disk_jobs \
  tests.test_ext tests.test_virtual tests.test_apfs tests.test_exfat tests.test_fat tests.test_media \
  tests.test_tool_hub tests.test_service tests.test_tracks tests.test_action_matrix
```

隔离验收需从新目录执行 `./scripts/verify.sh`。复制 `main` 的 Git 元数据、已跟踪源文件和未忽略的未跟踪实现，排除调研材料、根目录覆盖指令与外部归档。核对日志包含 Chromium 和原生 WebKit 成功行，单看 `--optional` 分支的退出码无法证明两端执行。`scripts/ui_actions.mjs` 同时核对预检面板、阻断列表和只读配置。全量结果见 [进度总账](01_PROGRESS.md)。

* tests.test_sql_index_cells、tests.test_sql_shape、tests.test_desktop_native 复查同表多索引反序、内部真实记录、溢出截断、同列存储类型、索引物理顺序、无可见键、生成列，以及本地窗口与派生的对应关系。变更 SQLite 缓存版本不失效相邻普通文本。

### 3.39 · 桌面重开与并行回归

[已实测证实] `scripts/ui_actions.mjs` 从长表名的末列派生 `field.txt`，返回 SQL 页后先确认仍选中 `long-name.sqlite`，再重开同一库并立即改选 `索引证据`。复现时旧表仍可点击，导致新清单请求被打断，诊断得到空表名和 0 条可见行。`apps/desktop/src/database.ts::open` 现于首次异步读取前撤下旧表控件并刷新。独立 Chromium 全流程已核对“末行”、`WITHOUT ROWID` 字段派生的 `field.bin` 和十六进制字节，未延长等待时间。另在共享树运行 `python3.12 -B -m unittest tests.test_sql_shape tests.test_sql_index_cells` 通过 10/10，含 SQLite 专属缓存键变更。

* tests.test_template_stream 核对第 50,009 行首次出现歧义、8 MiB 以上跨段、断点重开、预览版本过期、取消与回滚。联表多对一只占父表一行，空键、类型不同和未选表不计入投影。延迟字段需原始定位。scripts/verify_mapping.py 另测耗时及输出 SHA-256。

* G23 检查目录前三张表、重开后的 21 张候选表分页、带标点的原名和相似表名、无关日志耗尽采样、原件完整性。Chromium 从可读数据库生成模板、撤销、再以另一库人工选列及预览后发布。

### 原始会话与导出字段

1. scripts/ui_actions.mjs 在合成三来源案件切至会话，键盘进入手机库，取原列非选用值，核对命中、冲突、前后文和同表键历史。点击长消息复读末尾。
2. 切换至桌面导出，点击 raw_fields / text 的原始字节。验证十六进制 seek 等于独立读取源文件得出的偏移，并返回活动和群成员对照。
3. 1000 × 710 与 1440 × 920 宽窄界面已目视核对。合成截图见本机 test-results/post-audit/45-map-draft.png、46-threads.png、47-thread-narrow.png、48-json-field.png。已覆盖键盘进入会话，未做 VoiceOver 认证。tests.test_json_coordinates 补充转义同文、中文、跨块四字节、科学计数法、同名内容错位、旧观察与缓存版本回归。

- tests.test_json_continuation 以 4 MiB 以上字段、跨块标点、重复键、不可解码字节和截断容器核对真实消息数量、原序号、原字段范围和覆盖状态。tests.test_template_stream 对照短任务各阶段耗时。原生窗口自检先预览演示库、重算发布、进入会话，核对映射与演示各自阶段。

### 全案定位

运行 python3.12 -m unittest tests.test_search_coordinates tests.test_json_coordinates tests.test_json_continuation。Chromium 还核对检索列表 → 十六进制 → 记录详情 → 切换工作区 → 保留所选原文。出现新版本时原结果过期，不能跳到同名记录。

### 分隔表边界

tests.test_delimited_coordinates 中固定随机种子生成三种编码共 960 行，在 7 字节块上比对标准库输出和独立词法区间。另测两种 UTF-16 字节序、CR 或 CRLF、GB18030 尾字节等于分隔符、4,200,000 字节超限、损坏编码、未闭合引号、错列同文和四种位置引用。Chromium 验证合成交接 extra.bin → 核对表格 → 原始字节 → 撤回 → 全案检索失效。

### 工作表来源与边界

`tests.test_sheet_stream` 7 项覆盖 20,001 行、公式缓存、混合富文本、前导零、中文和增补字符、UTF-16、缺格、重复标题、DTD、无效及跨尾部共享引用、未闭合行、后续独立工作表、预算降级。DeviceCase 逐件检查指纹及 SHA-256。`scripts/verify_sheets.py` 用独立字节生成器比较所有行，`scripts/ui_actions.mjs` 对合成样本自行解压并检查实际跳转，截图 49-workbook.png。

### 改名与分批导入

`tests.test_report_detection` 对照真实案件导入结果。模板涵盖 GB18030 多行 CSV、UTF-16 TSV、带 CSV 后缀的工作簿、裸 JSON 与多行对象、压缩包内重名附件、仅在 ZIP 文本中出现工作表文件名和 JSON 值中出现列名的干扰。当前运行与新增图片之间必须存在实际相对路径引用。

### 3.40 · #05 与 #06 的联合回归

[已实测证实] `test-results/dispatch-06-340/` 中 `rpc-live.log` 按测试方法计数，`tests/test_p1_offline_db.py` 28 项、`test_p1_browser_wallet.py` 22 项、`test_p1_wxapkg.py` 15 项、`test_p1_windows_artifacts.py` 13 项、`test_p1_mobile_enterprise.py` 20 项。共 98 项，317 次成功调用的最大 `data`、JSON-RPC 帧、MCP 帧分别为 3,927、4,055、8,741 B。`windows-prefixes.log` 记录 6,399 个合成前缀，其中 6,395 个显式拒绝，4 个 LNK 前缀在完整分区边界可读。

[已实测证实] `related-live.log` 和 `related-live-314.log` 各通过 345 项，临时生成样本放在 `/tmp`。原版 `./scripts/verify.sh` 在隔离副本执行，`verify-fixed.log` 的 882 项和 `verify-3.log` 的 887 项均通过，Rust 分组 1 和 5 项、Chromium 两套及 WebKit 均实际运行。不同快照、时区及重复用例不相加。首轮红灯、修复、快照范围、并行增量和复核方法见 [#06 回执](12_P1_WINDOWS_MOBILE_ENTERPRISE.md)。

[已实测证实] 最终 `verify.log` 对应第 5 份源码快照。Python 893 项用时 113.065 s，Rust 6 项与双浏览器全部通过，退出 0。`related-5.log`、`related-5-314.log` 再次各通过 345 项，`rpc-5.log` 的 98 项和帧预算一致。取样后 `post-snapshot.log` 的 81 项、`post-snapshot-typescript.log` 的 TypeScript 和 UI 脚本检查通过。

### S5 · 完整参照与深页

`tests.test_search_index` 对照绕过候选选择和分页缓存的完整路径。对 ID 别名、时间、附件摘要、汉字双字、三元组碰撞、超长输入、Unicode 大小写、失效文件、映射撤回、旧索引、FTS 不可用、弱身份和多版本逐字段比较。验证冷页触发候选计算、热页不重算、参考真值不会填充索引缓存，以及主动释放所有结果正文后仍能按位置恢复。`scripts/verify_search.py`、`scripts/verify_scale.py` 的指标定义及实测表见 06。

### 静态 HTML 及分片复读

`tests.test_html_stream` 8 项，含 7 字节解码边界、缺省闭合、UTF-16 无扩展名、重复标签、坏编码、深度、尾部损坏、原始属性、孤立图片、干扰脚本、10,007 行及重复值。`scripts/verify_sheets.py --format html` 还独立核实带 b 标签与数字字符引用的第三列。控制页按状态版本和连续编号拼接，再检查声称的定位。


### 3.41 · Dispatch #07 合成回归

| 用例入口 | 通过数与覆盖面 |
| --- | --- |
| [已实测证实] `tests/test_p1_srum_activity.py` | 21 项。四种页大小、双时间基准、直接字节数优先、同文件映射、脏关闭、分支损坏、失效标签、长值分段、CFBF 防环、LNK 缺损与注册表活动排序 |
| [已实测证实] `tests/test_p1_containers_weblogs.py` | 19 项。IIS 指令重绑、6001 行日志截断和末次摘要失败、Docker 摘要、Whiteout 标记、清单拒绝与恢复、同命名空间精确选择、迟到替换、100 个目标分页及 1100 个目标跨案隔离 |
| [已实测证实] `tests/test_p1_mobile_vss_sim.py` | 17 项。四类辅助表、配置元数据、混合定位表、通知和剪贴板、跨块 VSS、同标识双卷隔离、分段 EWF 溯源、去重诊断、父链和链接拒绝 |

[已实测证实] `test-results/dispatch-07-341/` 中 `related-release-312.log` 与 `related-release-314.log` 分别通过 505 项。`rpc-release.log` 通过 182 项，包含未改动的 `tests/test_tool_hub.py` 两个指定 VM 用例。744 个成功返回的 `data`、JSON-RPC 和 MCP 最大值分别为 3931、4059、8771 B。`boundaries.log` 的 14354 个输入来自独立变异检查，不计入 unittest 通过数。套件清单、生成器差异与隔离验收见 [#07 回执](13_P1_SRUM_CONTAINERS_MOBILE_VSS.md)。

[已实测证实] `workspace-direct.log` 为原工作区未重定向的五套 84/84。`demo-diff.log` 记录原 `mobile.apk` 的两个成员差异与既有告警。最终 `verify.log` 在独立副本运行，Python 957/957，Rust 1+5，Chromium 两组、原生 WebKit 一组，未跳过。以上口径有重叠，不累计。
