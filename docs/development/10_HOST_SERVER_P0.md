# Dispatch #03 · 主机、服务器与本地 AI 独立验收回执

**[已实测证实] 四项实现均已接入案件导入、检索与时间线，工单指定五模块共 47/47 通过，其中新增 32 项。** 2026-12-15 在 `main` 的 `31bf08b` 加并行工作区现状上验证。仅使用合成检材。指定模块使用现行生成器在独立目录生成的样本，原工作树旧样本复跑差异单列。两次跨版本运行不重复计数。

## 实施范围

| 文件 | 本轮改动 |
| --- | --- |
| `services/daemon/forendock/native/evtx.py` | `BinXML` 解析、`_Record.project` 载荷投影、事件分类及有界降级 |
| `services/daemon/forendock/native/remote_control.py` | 新增配置、会话与传输解析，保持物理行定位 |
| `services/daemon/forendock/analyzers/computer.py` | 接入远控，新增 `local_chats`、`_ChatIndex` 与长消息派生 |
| `services/daemon/forendock/analyzers/server.py` | `sqlite_analysis` 复用只读连接，新增 `_Tables`、`_panels` 与 AI 会话分派 |
| `services/daemon/forendock/timeline.py` | `time_fields`、`time_columns`、`FIELDS`、远控双重时间校验和既有实体回填，保留并行媒体改动 |
| `tests/test_host_server_p0.py` | 新增独立字节构造器、合成库、日志及端到端正反例 |
| `docs/development/10_HOST_SERVER_P0.md` | 独立验收记录 |

本轮只写入上列 7 个文件。既有四个回归模块的断言保持原样。未修改 G28、桌面、协议、调度入口、共享样本生成器或并账文件，未提交。共享目录原有差异和并行改动未归入本工单。

## A · Windows 事件

**[已实测证实]** `native/evtx.py::parse / records` 先校验文件头、块头和记录区 CRC32，再核对记录签名、对齐、长度与尾部副本。混合好坏块只发布已通过的块，全部损坏时返回 `Fault`。`windows_event` 沿用 `event_id`、`record_id`、`timestamp_utc`、`epoch`、`filetime`、`size`、`event_id_offset`。实体 `offset` 和 `event_id_offset` 为文件绝对偏移，`chunk_offset` 为块内偏移。事件号只取 `Event/System/EventID`。`clock_source` 把 UTC 结果与头内 FILETIME 原件范围 `[offset+16, offset+24)` 成对给出，便于桌面卡片显示与字节复核。仍仅按 `epoch` 索引一次。

- `BinXML` 支持直接流、`0x0c` 模板实例、块内复用、依赖槽和独立子模板。按 [MS-EVEN6 的 BinXML 定义](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-even6/c73573ae-1c90-43a2-a65f-ad7501155956) 区分可选替换标记 `0x0e`、嵌套值 `0x21` 与二进制值 `0x0e`。二进制仅在有片段特征且通过子流边界校验时展开，普通字节保留 hex。
- 输出 `provider`、`channel`、`computer`、`security_sid`、`qualifiers`。`event_data` 同名项聚合为有序数组，`event_data_items` 保存跨键原始次序、属性与单值位置，`event_data_unnamed` 保存无名序列，`event_data_extra` 保存非 Data 子项。`user_data` 保留层级、重复元素、`@属性` 与 `#text`。
- UTF-16LE、ANSI、8/16/32/64 位有符号和无符号整数、HexInt32/64、布尔、有限浮点、GUID、FILETIME、SYSTEMTIME、SID、二进制及常用数组均有解码分支。ANSI 缺少来源代码页时按 CP1252 解读。未知类型、非法宽度或解码失败保留 `type_code / chunk_offset / raw_hex`。`unknown_values`、`payload_status`、`id_status` 及摘要中的 `invalid_chunks / unresolved / incomplete_payloads / partial / next_offset` 区分未解析、坏块和预算停止。
- 单文件最多 4096 块、4096 条记录、16 MiB 序列化行。每个实例最多 1024 槽，每条记录共享 8192 次解析计费、512 KiB 展开计费、32 层元素与 8 层嵌套片段。`4104` 按原记录保留完整分片及分片号，未跨记录猜测拼接。

**[已实测证实]** `CATEGORIES` 计 30 个唯一事件号，`PayloadTests.test_classification_covers_all_requested_ids` 逐号核对。`category` 与 `highlights` 是按事件号生成的检索线索，需要结合实际 `provider` 和 `channel` 判断语义。原始载荷独立保留。

| 事件号 | 可检索线索 |
| --- | --- |
| 4624、4625、4634、4647、4648 | 登录类型、目标账户与域、源地址与端口、工作站、状态与子状态 |
| 1149、21、22、24、25、4778、4779 | RDP 账号、会话、客户端、`Param1/2/3` 或 `User/Address` |
| 4672、4720、4722、4724、4726、4728、4732、4756 | 主体与目标、成员 SID、特权列表 |
| 4688、4698、4699、4702、7045、106、200 | 新进程与父进程、命令行、任务正文与动作、服务名与映像路径 |
| 4104、1102、104 | 脚本块正文与标识、序号和总数、路径、清日志主体与通道 |

## B · 远控与时间基准

**[已实测证实]** `native/remote_control.py::analyze` 只读登记节点。先约束文件名、产品路径或配置指纹，再检查字段与行结构。处理 UTF-8（含 BOM）、带 BOM 的 UTF-16 和 GB18030。按文件解析，不枚举邻近文件，也不把某项配置解释为已经连接。

- `remote_config` 对 ToDesk、SunLogin、AnyDesk 的配置保留 `entries` 中的节名、键名、值和行号。`properties` 保留重复项与等号后的空白。`local_id / version / account / phone / email / alias / hostname` 为归一化字段，冲突单列 `conflicts`。`password_configured` 只表示相应值是否非空。合成样本中的原值原样可核。
- `remote_session` 与 `remote_transfer` 保留 `raw / line / product / action / direction`，有依据时给出 `peer_id / peer_ip / peer_port / hostname / session_id / path`。ToDesk 和向日葵日志区分请求、失败、连接和断开。AnyDesk 识别 `ad.trace / ad_svc.trace`。TeamViewer 依据 `Connections_incoming.txt / Connections.txt` 分别标注 `incoming / outgoing`，同时要求数字 ID、名称和两段日期。名称来自日志原字段，无法据此独立确认真实主机身份。
- 方向不明或冲突保留 `unknown`。对端冲突保留 `peer_conflicts`。跨行仅在同文件出现唯一、相容的会话标识时以 `start_line / end_line` 配对。起止分别保留时间证据，不按相邻行推测。配置采样 1 MiB、8192 项、条目展开 4 MiB。日志输入、输出各 8 MiB，最多 50000 行、单行 16384 字符、2048 条观察，采样尾部只处理完整行。

**[已实测证实]** `timeline.py::time_fields / time_columns / events` 只接纳带明确时区的日期或有明确单位依据的 Unix 时间。显式 `epoch`、毫秒列支持零值和负值。通用时间列自动识别 9–10 位秒与 12–13 位毫秒，超出精度或日历范围时不推定时区。原始时间和原列名分别保留为 `timestamp_raw` 与 `time_column`。无时区日志仅有 `local_time_raw` 和 `timezone_explicit=False`，入索引和重建均复查标记。同行结束时刻独立检查 `end_timezone_explicit`。`clock_events` 以整数秒和纳秒排序，检索两端均包含。混合案件实测四类记录在同一毫秒内排序正确，重建后实体 ID、详情、偏移或行号一致。

## C · 宝塔与 1Panel

**[已实测证实]** `analyzers/server.py::_Tables / _panel_schema / _panel_record` 在现有已验证 SQLite 快照内使用 `native.database.database` 的 `mode=ro&immutable=1`、普通表授权、标识符引用与 `NOT INDEXED` 扫描。保留实际表名 `table`、原始列名和完整 `row`、存在时的 `id` 与 WAL 提交位置，以及从 1 开始的实体 `line`。BLOB 用 `blob_hex`，非法 UTF-8 TEXT 用 `text_hex` 和 `encoding`。缺表、缺列、视图、超限和读取失败分别处理。未调用脚本、命令或外部连接。

| 库与映射 | 表名和兼容性 |
| --- | --- |
| 宝塔 `default.db / system.db / backup.db` | 合成样本覆盖 `users`、`config`、`sites`、`domain`、`binding`、`databases`、`ftps`、`firewall`、`crontab`、`logs`、`backup`、`tasks`、`database_servers`、`task_list`、`connections`、`clients` 共 16 类。另映射 `database_server`、`tasklist`、`connect`、`client` 和 `login_logs` |
| `1Panel.db / core.db` | `settings / panel_configs / configs / config / users`，`websites / website_domains / website_proxies / website_proxy_configs / proxies / reverse_proxies`，`databases / database_mysqls / database_postgresqls`，`cronjobs / firewalls / firewall_rules`，`hosts / host_connections / containers / container_repositories / container_connections / docker_daemons`，`operation_logs / login_logs`，`app_installs / backup_accounts / backup_records / commands / ftps`。通用 `core.db` 必须命中特征表和对应列，单独的用户表加设置表不足以识别 |

`len(BT_TABLES)` 为 21，`len(ONE_TABLES)` 为 30，分别按 `len(set(mapping.values()))` 统计各自对应 17 种实体后缀。映射数量表示代码支持的表名，未将别名或跨产品同名项记为实测软件版本数量。`panel_site.domain/root` 保持兼容。`panel_log`、`panel_login` 和 `panel_crontab` 仅收录对应操作、登录或创建时刻，任务周期和更新时间不作为创建时间。每表最多 200 行，面板每库最多 3072 条业务记录、8 MiB，受上游 SQLite 单值或行长度限制。`panel_partial.issues` 指明受限表与位置。`PanelTests.test_without_rowid_timeline_to_original_cell_and_overflow` 从时间线回到 `sql.locate`，按单元和溢出页范围复原并核对长脚本原字节。

## D · 本地 AI 会话

**[已实测证实]** `analyzers/computer.py::local_chats` 优先保留 `local_chat(table, rows)` 的独立计数，旧样本首行仍为 2。识别可读 SQLite 的会话表、消息表及调用表，或会话列中的 JSON 映射与数组。用 [Ollama 存储定义](https://github.com/ollama/ollama/blob/main/app/store/database.go) 和 [Open WebUI 会话模型](https://github.com/open-webui/open-webui/blob/main/backend/open_webui/models/chats.py) 核对结构，以合成库验证提取链路。Cherry Studio、Chatbox 同样按实际表列匹配，未验证各品牌所有版本、加密库或其他存储引擎。

- `ai_chat_message` 保留 `conversation_id / title / message_id / role / model / text / row`。嵌入式记录另带 `column / json_pointer`，可回到原 JSON。遍历 `history.messages` 的全部分支，只折叠同一对象两个视图中 ID 与内容都相同的镜像。重复键、过深、损坏 JSON 留下 `ai_chat_partial`，后续有效记录继续处理。
- `tool_calls` 支持内联、`function` 子对象和独立调用表。保留名称、调用 ID、原始参数文本、结果和可用的 `tool_calls_raw` 或来源行。无效调用文本单列 `tool_calls_unparsed`。跨会话重号、孤立调用或不完整样本不能证明唯一关联时，产出 `ai_tool_call(linked=False)`，不强行连接。
- 每表最多读取 2048 行、8 MiB，消息索引最多 2048 条，消息和调用共享 8 MiB 展开计费。超过 2100 个序列化字节的消息额外通过 `CaseWorkspace.derive` 写入 `ai-chat-long.jsonl`，以 `derived / derived_line` 回跳。`analysis.search` 提供有界预览，`analysis.detail` 按页取回全文。`.provenance.json` 记录主库、伴随输入和提交信息。实测只替换已登记 WAL 即使主库字节未变，旧派生指针也会失效，重新导入后检索和时间线只指向新提交。
- 所有新实体复用现有分析协议。`CaseTests.call` 按 `encode` 验证每次被测 RPC 的 `data` 不超过 4000 UTF-8 字节、返回帧不超过 12 KiB。`CaseTests.ingest` 对比导入前后的原件指纹与 SHA-256。时间线回填只重建已存在的实体，旧版缓存中缺失的载荷需要重新解析原检材。工单隔离范围未改 `analyzers.VERSION`。

## 验收与复现

**[已实测证实]** 测试计数取 `unittest.defaultTestLoader` 发现的用例与实际 `unittest` 运行结果，循环、子断言和重复运行不另计。

| 模块 | 通过数 | 核验重点 |
| --- | ---: | --- |
| `tests.test_computer` | 2/2 | 既有主机导入和 `local_chat` 首行 |
| `tests.test_server_analysis` | 5/5 | 既有面板与服务器实体 |
| `tests.test_host_server_p0` | 32/32 | `PayloadTests` 9、`RemoteTests` 6、`PanelTests` 5、`ChatTests` 8、`EvidenceClockTests` 4 |
| `tests.test_tracks` | 1/1 | 现行合成样本的全赛道导入、来源、分页及缓存 |
| `tests.test_fidelity` | 7/7 | 原字段和值保真 |
| 指定模块合计 | **47/47** | Python 3.12.13 配 `TZ=UTC`、Python 3.14.6 配 `TZ=America/Los_Angeles` 分别通过 |
| 附加回归 | **42/42** | `tests.test_windows` 13、`tests.test_timeline` 4、`tests.test_mobile_wal` 25 |

`PayloadTests.test_checked_single_byte_variants_do_not_consume_neighbour` 在首条嵌套记录的载荷与对齐区逐字节取 5 个候选值，重算记录区、块头 CRC 后解析。364 个位置共 1820 组（含与原字节相同的值），每组均保留两条记录，后一条事件号均为 104。这是一个用例内的边界检查。

**共享样本差异。** [已实测证实] 修改前直接运行 `tests.test_tracks` 已在 `tests/test_tracks.py:24` 得到 `warnings=1`，旧 `mobile.apk` 中 `libdemo.so` 和 `classes.dex` 解析存在异常。逐文件比较两套 `sample/`，均为 78 件，仅 `mobile.apk` 的 SHA-256 不同。旧值 `2e1712185a08aa59ad624da3d5e3050457567ae3efb1148452ed64d5c7e42910`，现行生成值 `4c6b1764a19ee53a074bbd7f1a4b53bb033657fb0702dd42e3531f596aeb70e1`。为避免改写共享样本，使用未改动的生成脚本副本，原测试、原服务代码从工作树导入。

在仓库根目录可执行以下命令复现。临时目录只提供 `scripts.gen_fixtures.OUTPUT` 及其生成依赖，`PYTHONSAFEPATH` 防止当前目录的旧样本优先。

```sh
export PATH="/opt/homebrew/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
python3 scripts/check.py
python3 scripts/protocol.py --check
fx="$(mktemp -d)"
mkdir -p "$fx/scripts" "$fx/tests/fixtures"
cp scripts/*.py "$fx/scripts/"
export PYTHONSAFEPATH=1 PYTHONPATH="$PWD/services/daemon:$fx:$PWD"
python3.12 -m scripts.gen_fixtures
TZ=UTC python3.12 -m unittest tests.test_computer tests.test_server_analysis \
  tests.test_host_server_p0 tests.test_tracks tests.test_fidelity
TZ=America/Los_Angeles python3 -m unittest tests.test_computer tests.test_server_analysis \
  tests.test_host_server_p0 tests.test_tracks tests.test_fidelity
python3.12 -m unittest tests.test_windows tests.test_timeline tests.test_mobile_wal
```

**[已实测证实] 实际上限复测。** 另用 `CaseTests` 在同一合成案件创建 `Ollama/db.sqlite` 的 2049 条消息、`ToDesk/service.log` 的 2049 条会话和 `default.db` 的 201 条操作日志。未调低任何上限。收录数量分别为 2048、2048、200，`clock_events` 按赛道分组为 `computer=4096`、`server=200`。`local_chat.rows` 仍为 2049，`ai_chat_partial` 与 `panel_partial` 的首个未收录行分别为 2049 和 201，远控生成一条 `review`。这次独立复测未计入 47 个单元测试。

**[已实测证实] 单文件隔离与旧案件重解析。** 只导入 `ToDesk/config.ini` 时仅登记一个文件，产出一条配置。同目录未导入的 `service.log` 没有产生会话或时间线记录。对另一个含四类检材的普通导入任务，首次导入、相同目录复导和 `job.retry` 的 `cached` 实测依次为 0、4、0。重试状态为 `SUCCEEDED`，警告为 0，四条时间线及回跳 ID 一致。需要补充旧版缓存缺失的载荷时，可对原导入任务执行 `job.retry`。这些补充核验不另计单元测试数。

## 验收版本

**[已实测证实] 独立源码副本的 `./scripts/verify.sh` 最终退出码为 0，末行 `ForenDock checks passed`。** Python 全量 658/658，已包含指定模块和附加回归。TypeScript 严格检查与离线构建通过，校验 33 个本地资源。Rust CRC 1/1、桥接层 5/5，原生宿主与离线媒体组件构建通过。Chromium 全流程、项目演示和七个页面、macOS WebKit 原生窗口自检均通过。并行工作树有既存未提交内容，本次未运行 `--clean`。

**[已实测证实] 复测过程。** 初次补跑 Chromium 时，新增元数据把 `timestamp_utc` 推出默认卡片前 8 项。补充记录头时钟来源与对应回归后，保留了原时间字段，卡片检索和原件定位均通过。最终副本首轮曾在 `scripts/ui_spectrum.mjs:10` 读取零宽画布时触发 `IndexSizeError`。同一副本单独自检通过，未改动频谱脚本或桌面代码，完整脚本原样重跑通过。此前并行代码中的类型检查、媒体关联、工具清单文档和数量断言失败均未在最终全量运行中重现。

**[已实测证实]** 共享工作区的 `python3 scripts/check.py`、`python3 scripts/protocol.py --check`、`git diff --check` 均通过。`./scripts/verify.sh` 会重建共享样本和桌面产物。本轮将当时的源文件连同未提交实现复制到独立临时目录，使用索引副本，跳过外部调研报告和归档，未改校验脚本与测试断言。以下为验收副本与工作区逐字节比对一致的文件，摘要覆盖当时的整份文件，含既存改动。

```text
ab6e5d81edca53b30907595721c203e1aa63f6c2a78ffa160dab5c266aba4840  services/daemon/forendock/native/evtx.py
90e51902e804ce32aa7ae054ceb1c4bbc1be528affdb00555362386198609de6  services/daemon/forendock/native/remote_control.py
bf49f8a609205415e82db0d2807cb93c4ff104165f5ad756afb611b0fcd79eb7  services/daemon/forendock/analyzers/computer.py
aad4815389fb2ecfa78e2c2665979c76937b7da14a69d178f4f1f29c2c80759d  services/daemon/forendock/analyzers/server.py
aca51855ba698a2543f84c3224d1c2e348d69609548d32625fde819ff42e7884  services/daemon/forendock/timeline.py
536c3d69e1569aabc567d98168fb0964d08b4f50c0bea2d58bfea1c68d5d6241  tests/test_host_server_p0.py
```
