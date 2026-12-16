# Dispatch #05 · 离线数据库、桌面浏览器与小程序包独立验收回执

**[已实测证实] 三套新增测试 62/62，指定既有回归 53/53，共 115/115。** 2026-12-15 在 `main` 的 `31bf08b1fc65db3f03431bfa8bac6f723259d880` 加共享工作区现状上验证。Python 3.12.13 配 `TZ=UTC` 和 Python 3.14.6 配 `TZ=America/Los_Angeles` 分别通过，重复运行没有累加。两份隔离副本的原版 `./scripts/verify.sh` 均退出 0，Python 分别为 819/819、828/828。全部检材为测试生成的静态样本。

**3.40 复核**　[已实测证实] `native/wxapkg.py::literals` 已修复赋值候选遮蔽公开 URL、AppID 的问题。Firefox 非字符串字段按 JSON 指针报告，数值字面量不再误判为金库字符串。登录与金库仍保留格式、长度和结构摘要，赋值候选保留变量名、成员与偏移。[本地未见实现] 未增加登录凭据密文、钱包保护材料或硬编码密钥右值的定向导出，原值导出缺口仍在。以下计数和文件摘要均为 #05 历史快照，3.40 的实测范围见 [#06 回执](12_P1_WINDOWS_MOBILE_ENTERPRISE.md)。

## 文件和入口

| 相对路径 | 本轮职责 |
| --- | --- |
| `services/daemon/forendock/native/offline_db.py` | 新增 `identify / parse / analyze`、Redis 持久化、MySQL 事件与页链、PostgreSQL 物理页及控制文件读取 |
| `services/daemon/forendock/native/desktop_browser.py` | 新增浏览器表投影、书签树、Firefox 注解、扩展存储物理观察与公开交易信息 |
| `services/daemon/forendock/native/wxapkg.py` | 新增整包目录预检、逐成员散列、静态字面量、配置派生、加密和损坏诊断 |
| `services/daemon/forendock/analyzers/server.py` | `analyze` 在 SQLite 分支之后识别离线数据库，`sqlite_analysis` 复用现有快照连接，`_Tables.rows` 支持读取器给定的固定列投影 |
| `services/daemon/forendock/analyzers/computer.py` | 处理非 SQLite 桌面浏览器构件，命中小程序包时交给二进制程序算子 |
| `services/daemon/forendock/analyzers/binary_program.py` | `analyze` 根据扩展名或双态头调用 `wxapkg.analyze`，每个包只发布一次 |
| `services/daemon/forendock/timeline.py` | `source_clock / FIELDS`、整数时间换算、索引版本 5 → 6 与旧实体回填 |
| `tests/test_p1_offline_db.py` | 独立 RDB、RESP、Binlog、InnoDB 和 Heap 字节构造器及反例 |
| `tests/test_p1_browser_wallet.py` | 合成 Chromium、Firefox、WAL、JSON 与 LevelDB 日志和表块 |
| `tests/test_p1_wxapkg.py` | 独立包构造器、路径和范围拒绝、派生、溯源、检索与重新导入 |
| `docs/development/11_P1_DB_BROWSER_WXAPKG.md` | 本回执 |

[已实测证实] 仅在上述 11 个文件内实施。保留既有并行改动，未更新 `mobile/**`、`disk/**`、桌面、共享工单进度、样本生成器、协议或调度入口，未暂存、提交或清理工作树。新增合成数据直接在三份测试内构造，沿用 `tests/test_host_server_p0.py::CaseTests` 和 `tests/kv_cases.py`。工单冻结 `analyzers/__init__.py`，未变更 `analyzers.VERSION`。旧案件只会回填已有实体的时间线，新类型需通过原导入任务的 `job.retry` 刷新解析结果。

## A · 服务器

### Redis

[已实测证实] `native/offline_db.py::Rdb / _rdb / _rdb_tail` 识别 `REDIS` 与四位十进制版号，接受 0005 至 0012 的已知格式子集。合成样本直接覆盖 0009 和 0011。`REDIS_HOST` 开头的环境文件继续走配置解析，SQLite 格式的鸿蒙 `.rdb` 优先进入既有 SQLite 路径。既有移动端还可能把同后缀的 Redis 文件列入鸿蒙未知项队列，服务器判断使用文件头和内部编码。

- `redis_aux / redis_select / redis_resize / redis_key` 保留库号、键、原始类型码、值或有序条目、条数及字节位置。字符串支持有符号 8/16/32 位整数和 LZF 重叠回引。无效 UTF-8 字节用 `hex` 表达。集合覆盖 List、Set、Hash、文本分数和二进制分数 ZSet，并识别 ziplist、intset、listpack、quicklist 和 quicklist2。未知模块或流编码停在当前记录，前缀明确标记 `unverified_prefix`，已读键保留物理坐标和原过期值，未确认的过期时间不进入时间线。
- `0xFC / 0xFD` 分别按毫秒、秒换算，`expires_offset` 指向原始时间值，`expires_epoch` 是声明过期时间，不推断删除执行时间。`0xFF` 后核对 8 字节长度并保留 `crc64_hex`。非零校验值按 Redis 的反射 CRC64 核验，零值记 `disabled`。坏长度或校验失败时保留诊断和隔离键数，不发布对应键或过期事件。
- `_resp / _command / _aof` 按声明长度解析二进制安全参数，保留 `argv / argument_ranges / end_offset`、实体起点与从 1 开始的物理行号。识别 `#TS` 注解及 RDB 前缀的混合 AOF。统计命令分布，标记配置改动、复制关系变化、模块装载、授权文件或计划任务路径特征，并以 `prior_config_offsets` 指回先前配置命令。标记只表达审计线索，不执行命令、不宣称已入侵。损坏帧停在首个未确认边界。

格式核对依据为 [Redis RDB 常量](https://github.com/redis/redis/blob/7.2/src/rdb.h)、[RDB 校验读取逻辑](https://github.com/redis/redis/blob/7.2/src/rdb.c) 和 [RESP 规范](https://redis.io/docs/latest/develop/reference/protocol-spec/)。

### MySQL

[已实测证实] `_binlog / _format_event / _table_map / _row_event` 检查 `fe 62 69 6e` 标志、v4 的 19 字节事件头、长度与声明下一位置。`mysql_format` 保留版本、服务器字符串和校验算法，处理 FDE 的使用中标志与 CRC32。`mysql_query` 保留库名、原 SQL、语句位置、耗时和事件时钟。`mysql_table_map` 提供 6 字节表号、库表名、列类型和空值位图。`mysql_rows` 按 v1/v2 区分写入、更新与删除，保留表映射位置、列位图、行映像起点和长度。`mysql_xid` 用十进制文本保留 64 位事务号。语句结束、提交、轮转或损坏映射会清除旧关联。统计单位是行事件，未推算影响行数或恢复每个列值。

[已实测证实] `InnoDB.scan / _record_chains / InnoDB.dictionary` 在 FSP_HDR 内按页宽标志确定扫描步长，无声明时使用 16 KiB。页型字段位于页内 `+24`。`17853` 的 SDI 记录按记录原点 `+25 / +29 / +33` 核对解压长度、压缩长度和数据区。支持页内流及未压缩表空间的 `FIL_PAGE_SDI_BLOB` 外部链，校验页号、空间、范围和循环。`innodb_sdi` 保留表名、原列对象、索引定义和压缩字节范围。缺少可验证记录链的 zlib 字典标明 `candidate=True` 与 `source=residual`。

[已实测证实] `17855` 的索引叶页从系统记录遍历，核对堆顶、记录数、链环与空闲链重叠。`innodb_index_page.delete_offsets` 指向记录原点，`delete_mark_offsets` 指向标记字节，`free_offsets` 是空闲链候选。物理记录计数可能包含二级索引项，不能折算为唯一业务行数。内部页及压缩页不计入活跃行，未验证 InnoDB 整页校验和、加密表空间或事务可见性。

格式核对依据为 [MySQL 事件定义](https://github.com/mysql/mysql-server/blob/8.0/libbinlogevents/include/binlog_event.h)、[行事件布局](https://github.com/mysql/mysql-server/blob/8.0/libbinlogevents/src/rows_event.cpp)、[InnoDB 页头](https://github.com/mysql/mysql-server/blob/8.0/storage/innobase/include/page0types.h) 和 [官方 SDI 读取器](https://github.com/mysql/mysql-server/blob/8.0/utilities/ibd2sdi.cc)。

### PostgreSQL

[已实测证实] `_heap_page / _pg_tuple` 处理小端、8 KiB、版本 4 的普通 Heap 页。按 `pd_lower / pd_upper / pd_special` 限定目录和元组区，逐项区分未用、正常、重定向和死指针。`postgres_tuple` 提供文件内页序号、从 1 开始的行槽、指针与元组绝对偏移、`t_xmin / t_xmax / t_ctid / t_infomask / t_hoff` 以及带字节范围的可读文本候选。非零 `xmax` 要排除仅加锁与无效标志，`deleted_or_old_candidate` 不代表已提交删除。未读取提交日志、TOAST 外部值或系统目录来推测列类型。

[已实测证实] `_pg_control` 独立检查 8192 字节控制文件、64 位小端布局、CRC32C、平台和页宽声明。合成覆盖控制格式号 1300、1700、1800，输出系统编号、目录版本、状态、检查点 LSN 和更新时间。校验失败不产生更新时间事件。参考 [PostgreSQL 物理页](https://www.postgresql.org/docs/current/storage-page-layout.html)、[Heap 标记](https://github.com/postgres/postgres/blob/REL_16_STABLE/src/include/access/htup_details.h)、[控制文件定义](https://github.com/postgres/postgres/blob/REL_18_STABLE/src/include/catalog/pg_control.h)。

## B · 桌面浏览器与扩展

[已实测证实] `analyzers/server.py::sqlite_analysis` 将现有校验后的只读快照交给 `native/desktop_browser.py::sqlite`。使用已有 SQLite 授权器和表枚举，不执行检材中的视图或任意 SQL。`analyzers/computer.py` 接入 `Bookmarks`、`logins.json`、扩展 LevelDB 和导出 JSON。平台标签取自登记路径，裸文件用 Chromium 或 Firefox 家族名，排除已知 Android 应用路径。未访问宿主机个人配置目录。

| 产出 | 判据和回跳位置 |
| --- | --- |
| `browser_visit / browser_url` | Chromium 系列按 `visits.url → urls.id`，Firefox 按 `moz_historyvisits.place_id → moz_places.id`。保留访问表原行、从 1 开始的结果行号、来源访问、跳转类型或访问类型、地址表行号、URL、标题和访问次数。完整行超限后可单独遍历 ID。重复 ID 或 ID 遍历未完成时不关联，未关联地址保留独立实体。行号不当成 SQLite 物理页偏移。 |
| `browser_download` | `downloads` 结合 `downloads_url_chains`，按 `chain_index` 升序排列。保留原下载行、链条行号、目标和当前路径、接收量和总量、状态、危险分类、起止时刻和符合 32 字节摘要格式的 SHA-256。来源链有断点、重复、负序号、空地址或未完整读取时不凭部分链推定起点。异常链仍保留原行号与值。 |
| `browser_download_annotation` | `moz_annos` 关联 `moz_anno_attributes` 和 `moz_places`，保留 `downloads/destinationFileURI` 与 `downloads/metaData` 内容、来源行、创建时间和有效的 `endTime`。坏 JSON 单独诊断。 |
| `browser_bookmark` | 从 `roots` 遍历 `children`，保存目录名称列表、名称、地址、原始 `date_added` 和采用 `~0 / ~1` 转义的 JSON Pointer。 |
| `browser_login` | Chromium 保留站点、动作地址、用户名、可用的创建和最后使用时刻。SQLite 固定表达式仅返回 `password_value` 的字节长度和 `v10 / v11 / v20 / DPAPI / empty / null / unknown` 分类。Firefox 保留 `hostname`、`encType`、时间和 JSON Pointer，`encryptedUsername / encryptedPassword` 只返回类型与长度信息。 |
| `browser_partial` | 对超限、结构不完整、关联歧义、坏校验、缺少列和无效 JSON 记录原因。能确定首个未输出记录时附 `next_record`。 |

[已实测证实] `test_wal_only_change_replaces_visit_and_invalidates_old_id` 只改变 WAL 后复验时间线和旧实体失效。快照坐标与 JSON 路径分别保留，未将 WAL 的逻辑视图伪装成原库字节地址。时间和表布局核对了 [Chromium 时间定义](https://github.com/chromium/chromium/blob/main/base/time/time.h)、[下载来源链](https://github.com/chromium/chromium/blob/main/components/history/core/browser/download_database.cc)、[Firefox 历史时钟](https://github.com/mozilla-firefox/firefox/blob/main/toolkit/components/places/History.sys.mjs) 和 [下载注解](https://github.com/mozilla-firefox/firefox/blob/main/toolkit/components/downloads/DownloadHistory.sys.mjs)。

### 扩展存储

[已实测证实] `Wallet.storage / Wallet.visit` 识别登记路径的 `Local Extension Settings`、MetaMask 扩展标识或导出文件的控制器线索。`.log` 复用 `native/kvstore.py::log_records`，`.sst / .ldb` 复用 `table_records`。仅解释校验成功、批次完整的写入。产出保留序号、物理日志分片范围或表块坐标、压缩方式与 JSON Pointer。Snappy 解压后的块内坐标不换算为文件绝对偏移。同键多版本分别记录，删除操作不触发旧值复活，`current_state_known=False`，不据此认定当前账户、最终余额或链上交易已确认。

- `PreferencesController / AccountsController` 的 `identities / selectedAddress / internalAccounts` 产生 `wallet_address`。地址只作十六进制长度和字符检查。
- `NetworkController` 产生 `wallet_network`。保留链号、名称和普通 RPC URL，带查询串、片段或长访问参数路径时只记录 `rpc_origin` 和参数存在标志。没有发起 RPC。
- `TransactionController` 产生 `wallet_transaction`。保留交易标识、哈希、收发方、原值、状态和时间。非负且在 256 位范围内的十进制或十六进制金额投影成十进制文本 `value_wei`，不经过浮点数。
- `KeyringController` 产生 `wallet_vault_metadata`。结构齐全才标记 `encrypted_vault=True`，保留字段形态及存在性。未采集金库内容或可复用的密钥材料，未验密或解密。

## C · 微信小程序包

[已实测证实] `native/wxapkg.py::matches / analyze` 对扩展名或文件头命中者做一次解析。`V1MMWX` 只产生 `wxapkg_encrypted`，记录版本 `V1`、六字节标记长度、文件总长、登记路径的 `wx` 加 16 位十六进制 AppID 候选和 `requires_decrypted_derivative=True`。仅凭这六字节不能确定原文长度，`declared_length=None`，不解释后续密文。

[已实测证实] 明文头采用大端 `>BIIIB`，`+0` 与 `+13` 分别为 `0xBE / 0xED`，`+1 / +5 / +9` 为版本、目录长度和数据长度。`directory` 先验证 `14 + info_list_length + data_length <= size`，再核验完整目录、数量、UTF-8 文件名、绝对偏移、累计长度与区间重叠。允许一个包内根斜线，保留原 `name`，去除根标记后的 `path` 必须通过 `safe_path` 和规范化唯一性检查。拒绝穿越、重复、越界与截断包，`wxapkg_invalid` 记录位置和原因，未通过预检时不会派生首个成员。

- `wxapkg / wxapkg_member` 保留声明区、空隙量、尾随字节数、成员顺序、目录偏移、数据偏移、长度和 SHA-256。按块读取全成员，静态引用达到上限后仍计算后续成员摘要。
- `wxapkg_config` 覆盖 `app-config.json / app.json / project.config.json` 中存在的 `pages / entryPagePath / subPackages / subpackages / tabBar / permission / networkTimeout / appid / projectname / miniprogramRoot`，另按分包根拼接 `routes`。通过 `CaseWorkspace.derive` 原样写入合法配置，以成员路径区分同名文件，记录父 URI、原名、序号、位置、长度和版本。测试核对了 `.provenance.json`、原文字节、检索、同名隔离、重复导入、篡改拒绝及外层归档约束。
- `literals / _tokens` 对 JS、MJS、HTML、HTM、WXS 和 `workers` 成员做静态词法检查，跳过注释。`wxapkg_endpoint` 复用 `network_literals` 并补充 WSS，记录协议、域名和路径，排除用户信息，不输出查询参数或片段。`wxapkg_cloud_env / wxapkg_appid / wxapkg_assignment` 保留环境候选、AppID 引用或疑似赋值变量名。位置为原始 UTF-8 成员字节偏移和包内绝对字节偏移。未执行 JavaScript 或 HTML，未请求端点，不推测动态拼接结果。

## 时间、容量与可追溯性

[已实测证实] `timeline.py::FIELDS` 为本轮 11 种实体登记 14 个时间字段。`source_clock` 使用整数换算，WebKit 微秒扣除 11,644,473,600 秒的纪元差，零值不生成事件。Firefox 访问按 Unix 微秒，登录及下载元数据按毫秒。交易 `time` 按毫秒，`timestamp` 走既有明确时区或可辨单位规则。超出 JavaScript 安全整数区间的时钟另存十进制 `ticks` 文本。索引按整数秒与纳秒排序，保留原字段，按展示时区换算，可用 `analysis.timeline → analysis.detail` 回跳。

| 预算作用域 | 实施限制与到限行为 |
| --- | --- |
| 服务器单文件 | 流扫描 32 MiB，页扫描最多 4,096 页，4,096 条实体或 12 MiB 编码投影。摘要另记 `partial / issues / issue_count` 及可确定的后续位置。 |
| Redis | 单串 1 MiB，累计展开 8 MiB，LZF 最大 100 倍，集合最多 16,384 项。RESP 最多 1,024 参数，单参数 1 MiB，单命令 2 MiB。 |
| MySQL | 最多检查 16,384 个事件头，单事件 4 MiB，列数最多 4,096。SDI 单次展开 2 MiB、200 倍，累计 8 MiB，外部页链读取预算 16 MiB。 |
| 浏览器与扩展 | 单来源 4,096 条或 8 MiB 编码投影。完整行每表最多 4,096 行或 8 MiB，访问表 2,048 行，下载和注解表各 1,536 行。超限时的 ID 核验另限每表 65,536 个或 2 MiB。JSON 文件 8 MiB，LevelDB 文件 32 MiB。扩展记录和封装遍历各最多 32,768 项，封装深度 12，累计解码 16 MiB。 |
| 小程序包 | 目录 4 MiB，成员 4,096 个，声明数据区 128 MiB。配置单件 2 MiB、累计 8 MiB、最多 64 件，每份路由最多 4,096 条。脚本单件 2 MiB、累计 16 MiB、引用最多 2,048 条。配置和静态引用共用 8 MiB 投影预算，同时服从外层归档预算。 |

[已实测证实] 上表的文件扫描量和实体存储量与控制面响应预算分开计算。原件通过 `verified_stream` 或现有只读 SQLite 快照访问。仅对显式导入的静态检材执行解析，合成案件检查解析前后的指纹和 SHA-256。长记录通过既有分页与 `vfs://` 引用回读，没有新增 RPC 或启动 Redis、MySQL、PostgreSQL 服务。

## 独立验收

### 指定套件和反例

[已实测证实] 用 `unittest.defaultTestLoader.loadTestsFromName(...).countTestCases()` 逐模块计数，按 `unittest` 实际执行结果核对。子测试、循环中的替换位置、集成运行中重复使用的样本和两套解释器不重复加总。

| 模块 | 通过数 | 核对项 |
| --- | ---: | --- |
| `tests.test_p1_offline_db` | 28/28 | RDB 整数和 LZF、紧凑集合、过期时钟、坏尾隔离、未校验前缀、混合 AOF、记录内换行与行号、CRC、事件表映射失效、行事件版本、页链回绕与循环、外部 SDI、Heap 重叠与重定向、控制文件、取消传播 |
| `tests.test_p1_browser_wallet` | 20/20 | 访问和下载、ID 复核及复核超限、异常链不污染邻项、WAL 换版、登录格式和空值、Firefox 注解、书签长文本、无效 JSON、LevelDB 断片、坏校验、Snappy 坐标、交易金额边界、金库结构及无原值输出 |
| `tests.test_p1_wxapkg` | 14/14 | 答题字段复核与派生失效、双态识别、改名触发、目录与数据边界、逐长度截断、非规范路径和别名、重叠、脚本插值和注释、后续成员散列、外层归档、配置原字节及溯源 |
| `tests.test_computer` | 2/2 | 计算机原算子 |
| `tests.test_server_analysis` | 5/5 | 服务器原算子 |
| `tests.test_host_server_p0` | 32/32 | 主机和服务器上一轮回归 |
| `tests.test_fidelity` | 7/7 | 既有原文保真 |
| `tests.test_timeline` | 4/4 | 统一时间线 |
| `tests.test_program` | 3/3 | PE、ELF、DEX、目录分派 |
| **合计** | **115/115** | **新增 62 项，原有 53 项** |

[已实测证实] 两个逐字节测试覆盖 12,846 次替换尝试。RDB、AOF、Binlog、InnoDB、Heap、wxapkg 分别选取 74、65、292、1,230、366、114 个字节位置，每个位置写入 `0 / 1 / 127 / 128 / 254 / 255`，包含与原字节相等的情形。页文件仅选定头部与记录所在区间。断言涵盖可序列化、坐标有界、结构失败可诊断，未把每次替换视为单独的坏文件或成功恢复。

[已实测证实] 追加四项先失败后通过的反例。`test_unverified_prefix_is_locatable_but_not_on_the_timeline` 阻止未验前缀过期事件，`test_narrow_id_pass_recovers_only_proven_unique_prefix_links` 只恢复已证唯一关联，`test_malformed_chain_element_disqualifies_just_its_download` 隔离坏链，`test_incomplete_dynamic_url_never_becomes_a_static_endpoint` 排除半截 URL 并覆盖回车换行注释。`test_truncated_identifier_pass_cannot_claim_uniqueness` 另核对 ID 二次扫描超限时停止关联。

### 控制面实测

[已实测证实] 在新增套件的 51 次 `CaseTests.ingest` 后逐来源、逐类型分页执行 `analysis.search`，把全部命中经 `analysis.detail` 拼回的实体与该次落盘清单逐项按编码多重集核对。43 种 P1 实体、292 条实例全部一致。计数包含重导时再次核验的实例。下表统计带常规断言的整次运行，`data` 按 `protocol.encode(reply["data"])` 计算。帧按 `protocol.encode({"jsonrpc":"2.0","id":1,"result":reply})` 再加一个换行字节计，未将此测量外推为任意调用 ID 的固定开销。

同批响应再经 `forendock.mcp.response(1, content(reply))` 构造同时包含文本和结构化内容的 MCP 帧。以下均计换行字节，没有触发 MCP 文本回退。

| 方法 | 成功响应次数 | 最大 data 字节 | 最大直接响应帧字节 | 最大 MCP 封装帧字节 |
| --- | ---: | ---: | ---: | ---: |
| `analysis.search` | 187 | 3,813 | 4,010 | 8,571 |
| `analysis.detail` | 335 | 3,451 | 3,749 | 7,855 |
| `analysis.timeline` | 74 | 3,644 | 3,860 | 8,317 |
| `answer.evidence` | 3 | 948 | 1,055 | 2,365 |
| `answer.submit` | 2 | 722 | 862 | 1,855 |
| `questions.import` | 1 | 21 | 128 | 313 |
| `vfs.list` | 4 | 24 | 131 | 317 |
| **本次测量** | **606** | **3,813 / 4,000** | **4,010 / 12,288** | **8,571 / 12,288** |

[已实测证实] 另做未调低上限的整案压力验证。4,100 条 AOF 命令和 4,100 条书签各收录 4,096 条，首个未发布项分别定位至 `key-4096` 和 JSON 路径末尾 `/4096`。4,096 个小程序成员均保留摘要，2,050 次脚本引用按预算收录 2,048 次。此次任务 `SUCCEEDED`，警告数 0，触顶状态记录在对应实体中。四类检索和时间线共抽查 20 次分页，最大 `data` 为 3,882 字节，最大封装帧 4,079 字节。再导入缓存命中 3/3。

[已实测证实] 另用四件合成检材模拟同版本缓存升级。首次导入时仅在测试进程内停用新读取器，恢复后普通重导命中 4/4，未新增时间线。对原导入任务调用 `job.retry` 后命中 0/4，警告数 0，新增 `redis_key / browser_visit / browser_bookmark / wxapkg_config` 各一条和时间事件三条。再次重导命中 4/4。本项、压力验证和控制面计量均不增加上表单测数。

### 复验命令

以下命令在仓库根目录执行。Python 解释器来自本机原有环境。

```sh
export PATH="/opt/homebrew/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 PYTHONPATH="$PWD/services/daemon:$PWD"
python3 scripts/check.py
python3 scripts/protocol.py --check
git diff --check
git diff --cached --check
TZ=UTC python3.12 -m unittest \
  tests.test_p1_offline_db tests.test_p1_browser_wallet tests.test_p1_wxapkg \
  tests.test_computer tests.test_server_analysis tests.test_host_server_p0 \
  tests.test_fidelity tests.test_timeline tests.test_program
TZ=America/Los_Angeles python3 -m unittest \
  tests.test_p1_offline_db tests.test_p1_browser_wallet tests.test_p1_wxapkg \
  tests.test_computer tests.test_server_analysis tests.test_host_server_p0 \
  tests.test_fidelity tests.test_timeline tests.test_program
```

<details>
<summary>控制面逐条复验脚本，沿用上述环境变量</summary>

```sh
TZ=UTC python3.12 - <<'PY'
import unittest
from unittest.mock import patch
from collections import defaultdict
from forendock.service import Service
from forendock.mcp import response, content
from forendock.protocol import encode,BUDGET,FRAME
standard=Service.call
records=defaultdict(list)
def measured(self,method,params,*args,**kwargs):
    reply=standard(self,method,params,*args,**kwargs)
    n=len(encode(reply["data"]))
    m=len(encode({"jsonrpc":"2.0","id":1,"result":reply}))+1
    k=len(encode(response(1,content(reply))))+1
    assert n<=BUDGET and max(m,k)<=FRAME, (method,n,m,k)
    records[method].append((n,m,k))
    return reply
modules="tests.test_p1_offline_db tests.test_p1_browser_wallet tests.test_p1_wxapkg".split()
from tests.test_host_server_p0 import CaseTests
from collections import Counter
kinds=Counter()
batches=0
ingest=CaseTests.ingest
def check_results(self):
    global batches
    summary=ingest(self)
    batches += 1
    for item in self.items:
        per_type=defaultdict(list)
        for fact in item['entities']:
            if fact['type'].startswith(('redis_', 'innodb_', 'mysql_', 'postgres_', 'browser_', 'wallet_', 'wxapkg')):
                per_type[fact['type']].append(fact)
        for name, facts in per_type.items():
            hits=self.pages("analysis.search",uri=item['uri'],kind=name)
            details=[self.detail(hit["id"]) for hit in hits]
            self.assertEqual(Counter(map(encode,details)), Counter(map(encode,facts)), name)
            kinds[name] += len(facts)
    self.pages("analysis.timeline")
    return summary
with patch.object(Service,"call",measured), patch.object(CaseTests,"ingest",check_results):
    s=unittest.defaultTestLoader.loadTestsFromNames(modules)
    result=unittest.TextTestRunner().run(s)
    assert result.wasSuccessful()
for label,values in sorted(records.items()):
    print(label,len(values),list(map(max,zip(*values))))
print("total",sum(map(len,records.values())))
print('batches',batches,'kinds',len(kinds),'instances',sum(kinds.values()))
print(sorted(kinds.items()))
PY
```

</details>

### 额外边界核验

[已实测证实] `tests/live_session.py::LiveSession` 拉起隔离的本地守护进程，使用 `fdock case import --wait` 导入合成 RDB、AOF、书签和小程序包。CLI 与 stdio MCP 的五种实体检索和时间线共六次结果相等。通过 `fdock_analyze` 分十一页取回含中文、反斜线和双引号的 AOF 长记录，与输入值逐字相等。十七个实际 MCP 工具响应逐个用 `protocol.encode` 重编码并计入换行，最大 `structuredContent.data` 为 3,300 字节，最大 MCP 帧 8,043 字节，四件原文件 SHA-256 均未变化。此项含 MCP 的文本与结构化双份内容，和上方直接服务响应分开计量。

[已实测证实] `tests/test_p1_wxapkg.py::test_answer_gate_replays_parent_route_and_derived_text_independently` 以两种方式独立绑定。原包绑定 `wxapkg_config` 的 `entryPagePath`，错值被拒，正确值的样本坐标为包内偏移 46。派生 JSON 绑定 `source_text` 的 `text` 字段，答案同时保存原包和派生件 SHA-256。两次均得 `SOURCE_MATCH` 和 `CURRENT`。随后只修改临时测试案件内的派生副本，原文答案变为 `STALE`，导出被拒。`evidence.py::companions` 现有白名单不包括 `wxapkg_config`，只选父实体不会自动把派生件列入 `related`。需要复核派生原文时应直接绑定 `derived` URI 上的实体。

[已实测证实] 两份合成 `History` 分别含 4,100 和 65,537 行地址，最后一行重复编号 2，访问记录引用编号 1、2 和 4,097。未调整任何上限。第一份在完整的 ID 遍历后仅关联编号 1，第二份在 ID 遍历第 65,537 行触顶，三条访问均保留但不自动关联。两个来源均报告第 4,097 行完整地址未读取。两份检材在同一案件导入成功，警告数 0。

[已实测证实] 用回执内的控制面脚本再次复验，43 种实体清单如下。共 292 条实例，各类型分组仅表示来源。

| 来源 | 实际回读类型 |
| --- | --- |
| Redis | `redis_rdb`、`redis_aof`、`redis_annotation`、`redis_aux`、`redis_command`、`redis_key`、`redis_resize`、`redis_select` |
| MySQL | `mysql_binlog`、`mysql_format`、`mysql_query`、`mysql_rows`、`mysql_table_map`、`mysql_xid`、`innodb_tablespace`、`innodb_index_page`、`innodb_sdi`、`innodb_sdi_page` |
| PostgreSQL | `postgres_control`、`postgres_heap`、`postgres_heap_page`、`postgres_pointer`、`postgres_tuple` |
| 浏览器和扩展 | `browser_bookmark`、`browser_download`、`browser_download_annotation`、`browser_login`、`browser_partial`、`browser_url`、`browser_visit`、`wallet_address`、`wallet_network`、`wallet_transaction`、`wallet_vault_metadata` |
| 小程序包 | `wxapkg`、`wxapkg_appid`、`wxapkg_assignment`、`wxapkg_cloud_env`、`wxapkg_config`、`wxapkg_encrypted`、`wxapkg_endpoint`、`wxapkg_invalid`、`wxapkg_member` |

### 文件摘要

[已实测证实] 下列 SHA-256 按最终源码和测试文件的完整字节计算。四个既有文件的摘要包含进入本轮前已有的并行修改。回执本身不参与自引用散列。可在仓库根目录直接执行下列命令核对。

```sh
shasum -a 256 -c - <<'SHA256'
700284d2cc0a18af26bed0a6433fdd753cec7efd94c26500d80259f28560eb24  services/daemon/forendock/native/offline_db.py
a706235e21cc8bfbc9fe4148778ff3175dd8c870c74eb0c9d4fd67464aad29e1  services/daemon/forendock/native/desktop_browser.py
79b1627cdb233f41124b2fe77293a1bdc9bacbba593948a17aec48d1d17ff440  services/daemon/forendock/native/wxapkg.py
9a28006bca01b7c23eeada71ca83927d08f417ada60b3549449d4d925abbc4b5  services/daemon/forendock/analyzers/server.py
9d95cf9d574f631b614e78fa74e09d1be12b6db73caddb4365200c58809ce824  services/daemon/forendock/analyzers/computer.py
1167834b83e5144dbb592a9463ef940ac498acf96826071f11b1f8734062ec15  services/daemon/forendock/analyzers/binary_program.py
c99d3ad3c6676927cf3f171d3859e46b5578bdeeab1b4230026f394d1c32ccde  services/daemon/forendock/timeline.py
b5b961a68a8b6eee15e37f4b996bf2c5e513d59b33e92187f5db21ffb65d9aa4  tests/test_p1_offline_db.py
4e10131df7f88435daf0615319617dca6e930157fc7447cf6a40f521d922c5b8  tests/test_p1_browser_wallet.py
8c489a44a5e42b92fcb6a8b5d2f2360b8639ef7846016698c1d4eb1c38be3558  tests/test_p1_wxapkg.py
SHA256
```

## 仓库门禁与并发隔离

[已实测证实] 原工作区实跑 `python3 scripts/check.py`、`python3 scripts/protocol.py --check`、`git diff --check` 和 `git diff --cached --check`，均退出 0。三份新增模块、三份新增测试、四个既有代码文件与本回执构成工单规定的 11 个落点。上方摘要已用 `shasum -a 256 -c -` 复验。工作区同时存在其他任务的修改，本回执不把全仓差异归入本轮。

[已实测证实] `./scripts/verify.sh` 会生成演示检材和桌面构建产物。为隔离这些写入，使用 `git ls-files --cached --others --exclude-standard` 选取仓库源码、脚本、测试和所需文档，在 `/private/tmp` 建立独立副本，使用复制的索引和 `GIT_OPTIONAL_LOCKS=0`，以 `PYTHON=python3.12` 运行原版脚本。副本内生成 78 件合成样本。脚本和上方 10 个代码与测试文件均与工作区逐字节核对。未使用 `--clean`，未调整 UI 断言、禁用浏览器、改动共享样本或处理其他任务的未跟踪文件。

[已实测证实] 早期副本曾在并发更新期间出现 `tests.test_json_coordinates` 接口未配齐、WebKit 等待 `.thread-room-list`、WebKit 等待 `#page-process .stage.done` 三类失败。首次会话问题另经 `project.demo` 复验，演示库 88 条观察中当时符合 `mobile/thread_index.py::_record` 的为 0 条，隔离三个新读取器后相同。另导入 `scripts/ui_test.py::mobile_pair` 的合成材料可见 3 组 6 条。后续副本纳入并行更新的 JSON 读取器和桌面自检流程，先发布模板映射，再验证会话和任务选择。较早通过的副本执行 Python 818 项，其后新增了答题绑定反例。各轮独立计数，未叠加。

[已实测证实] 加入答题反例后的一个并行副本通过 822 项 Python 测试，随后 Chromium 停在移动端活动页与消息页的切换。再取的另一个副本中，828 项 Python 有 `tests.test_delimited_coordinates` 的一项断言失败和一项定位错误。第三次取样前，在并行任务已更新字段复核、分隔文件和视图切换的工作区执行 `tests.test_delimited_coordinates tests.test_json_coordinates tests.test_search_coordinates tests.test_conversations`，19/19 通过，在新副本复验亦为 19/19。以上问题未通过修改工单外文件处理。

[已实测证实] 为区分这些变化，复验时保留两个版本的其他工程文件。一个采用已完成 818 项 Python 测试的并行基线，在新的临时副本中仅纳入本轮后加的 `tests/test_p1_wxapkg.py` 答题测试和回执。另一个取自后续的共享源码。两份均保留同一组最终的 10 个代码和测试文件，未筛选 `unittest discover` 的测试项。

| 复验输入 | 代码及文档清单数 | 排除工单 11 项后的文件数 | 排除工单后文件清单的 SHA-256 |
| --- | ---: | ---: | --- |
| 固定并行基线 | 427 | 416 | `c57480927a1ed496b4515eb67410b0d936206276edb8b56731d9f2027ffc2566` |
| 更新后的并行基线 | 430 | 419 | `3dc2c7477a9f2352fc84ba3609c784ec6fc1068c2f391964aba03678f9e1f1a7` |

清单摘要口径为对副本中 `git ls-files -z --cached --others --exclude-standard` 可见的常规文件按相对路径排序，排除本单 11 项，逐行写入小写 SHA-256、两个空格、路径和换行，以 UTF-8 编码后再计算 SHA-256。两个副本中 `scripts/verify.sh` 的完整摘要均为 `ce83d34d3045b8ededd011482cab03427f846a98af1293728aee4c48aee2849e`。

[已实测证实] 固定并行基线执行 `./scripts/verify.sh` 退出 0，Python **819/819**，Rust **6/6**，TypeScript 5.9.3 检查及离线构建、35 项资源验证、Chromium 两组自检和原生 WebKit 均通过。WebKit 覆盖本地连接、媒体、频谱、逻辑镜像、模板任务、会话、移动 EX-14、任务图和七赛道。该副本与 818 项通过的副本在全清单中的差异只有 `tests/test_p1_wxapkg.py` 和本回执。

**[已实测证实] 更新后的并行基线执行 `./scripts/verify.sh` 退出 0，打印 `ForenDock checks passed`。** Python **828/828**，Rust **6/6**，TypeScript 检查和构建、35 项本地资源、原生构建、Chromium 两组自检、WebKit 全部通过。最终两次全量验收包含全部 115 项定向测试。结论限于上述副本与合成样本，未将之后其他并行任务的修改、真实检材覆盖率或工单 B 的受保护原值导出计入通过范围。
