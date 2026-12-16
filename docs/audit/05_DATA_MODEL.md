# 05　案件数据模型与证据生命周期

> **版本范围**　下面的表结构在两版均已核对。默认行号与 S8、S13 数值指提交版。工作区版的字段读取、原生页和线索写入结果见[版本对照](#current)。S15 在两版均可复现。

2026-12-15 · `main@7e91e11`。D 为 `services/daemon/forendock/`，M 为其 `mobile/`，N 为 `native/`。本篇区分工作台自身可写的案件索引、被审计的只读 SQLite 检材和临时解析视图。所有结构及计数来自源码和 S8 新建的临时案例，无真实案件记录。

**关键判断**　数据库能表达同一路径的多次登记、派生父子、各源观察、人工裁决、答案版本和过期状态。跨源合并主要在读取时计算。没有一个覆盖所有原始字段、跨库聚合、人工结论和最终文字的统一关系表。案件导出是选择性的可复核索引包，不能用来重建完整工作区。

相关能力为 [01](01_CAPABILITY_MATRIX.md) 的 DAT01–18、ANS04–11、FUS11–24 和 PER09–12。字段投影与单行内多份值的差别另见 [02 的 S16、S17](02_MOBILE_FORENSICS.md)。

**本篇导航**　[作用域](#scope) · [表与索引](#ddl) · [关系和写入](#relations) · [文档主题](#docs) · [换件与历史](#s08) · [导出](#export) · [字段保真](#s13) · [晚到日志](#s15)

<a id="scope"></a>

## 1　物理布局和作用域

| 层次或位置 | 内容及生命周期 | 实现 |
|---|---|---|
| 工作区根 | projects.json 的 active、records，项目字段 id、folder、name、description、created、archived 及可选 demo。settings.json 的 values 和 paths。另有单实例锁及临时控制描述，本文不列任何授权值 | `D/project_hub.py:25–98,151–234`、`D/settings.py:11–104`、`D/ipc.py:109–224` |
| `<projects_dir>/<id>/` | 默认 projects，16 位十六进制 ID。一个 Service、一份 case.db、独立身份和锁。目录下有 raw_evidence、derived、imports、logs、overlays、agent_sessions | `D/workspace.py:20–35,95–148`、`D/service.py:20–35` |
| 登记原件 | 普通导入保留已选路径的只读引用。raw_evidence 是原件 VFS 分区，也有同名物理目录。外部选择的源文件不会因此自动复制进去。imports 中的独立回流同样可为无父节点的原件 | `D/workspace.py:320–403`、`D/engine.py:584–637,680–717` |
| 派生产物 | derived 下按源标识分目录，可有 32 位十六进制子目录，产物及同名 .provenance.json。GUI 交接副本及单据另走 ToolHub，仿真计划在 overlays | `D/workspace.py:420–482`、`D/tool_hub.py:318–372`、`D/simulation.py:39–100` |
| 索引和结果 | case.db 及 SQLite 自管 WAL、SHM，case_manifest.json 物化当前通用实体。logs 下有异常及按需生成的 audit.jsonl。writeup.md 和 answers 三种值文件按导出格式生成 | `D/entities.py:179–217`、`D/engine.py:557–558`、`D/reports.py:146–183` |
| 项目处置 | 切案保留已实例化服务。封存要求非当前、释放资源。已封存且名称确认后移至 trash 并从注册表移除。导出写工作区 exports 新 ZIP | `D/project_hub.py:70–105,151–210`、`D/case_package.py:83–97` |

<a id="ddl"></a>

## 2　S8 实测 SQLite 结构

在临时 ProjectHub 初始化完整 Service 后，对其 `case.db` 执行 table_list、table_xinfo、index_list、index_xinfo、foreign_key_list 和设置查询。SQLite 3.50.4，页长 4,096 B、journal_mode=wal、synchronous=2、trusted_schema=0、foreign_keys=0、user_version=0。**17 张业务表 79 列、20 个显式索引、10 条 PK/UNIQUE 自动索引记录**。另 1 张 FTS5 虚表、4 张影子表、1 张 sqlite_sequence。无声明外键。索引数按 index_list 返回项，WITHOUT ROWID 的主键条目不意味额外复制整表。空库初始 docs 有 case.identity、schema.timeline、schema.mobile_lookup。

下表 `!` 表示 xinfo 报告 notnull，PK 后数字为主键顺序，DEFAULT 为默认值，∅ 为无显式类型，「隐」是隐藏列，U 表唯一索引。未列每张普通表隐式 rowid。docs/events 的 seq 带 AUTOINCREMENT。mobile_pairs 为 WITHOUT ROWID。源 DDL 见 `D/workspace.py:117–148`、`D/entities.py:71–79`、`D/timeline.py:72–88`、`M/store.py:14–65`、`M/lookup.py:15–27`。

| 类别 | 表 | 字段及声明 | 索引和条件 |
|---|---|---|---|
|表|`audit`|`seq INTEGER PK1`、`ts TEXT`、`kind TEXT`、`payload_sha256 TEXT`、`previous TEXT`、`checksum TEXT`|—|
|表|`clock_events`|`entity TEXT PK1`、`uri TEXT`、`track TEXT`、`field TEXT PK2`、`label TEXT`、`raw TEXT`、`sec INTEGER!`、`nano INTEGER!`|`clock_track(track,sec,nano,entity,field)` <br> `clock_source(uri)` <br> `clock_order(sec,nano,entity,field)` <br> `U sqlite_autoindex_clock_events_1(entity,field)`|
|表|`docs`|`seq INTEGER PK1`、`topic TEXT`、`id TEXT`、`body TEXT`|`topic_seq(topic,seq)` <br> `U sqlite_autoindex_docs_1(topic,id)`|
|表|`entities`|`id TEXT PK1`、`uri TEXT!`、`track TEXT`、`kind TEXT`、`body TEXT`|`entity_track(track)` <br> `entity_uri(uri)` <br> `U sqlite_autoindex_entities_1(id)`|
|表|`events`|`seq INTEGER PK1`、`ts TEXT`、`kind TEXT`、`body TEXT`|—|
|表|`mobile_attachments`|`run_id TEXT!`、`obs_id TEXT`、`body TEXT!`|`mobile_attachments_obs(run_id,obs_id)`|
|表|`mobile_decisions`|`version INTEGER PK1`、`target_id TEXT!`、`source_uri TEXT`、`body TEXT!`|—|
|表|`mobile_field_values`|`run_id TEXT!`、`obs_id TEXT`、`body TEXT!`|`mobile_field_values_obs(run_id,obs_id)`|
|表|`mobile_lookup`|`seq INTEGER PK1`、`run_id TEXT`、`mid TEXT`、`sec INTEGER`、`namespace TEXT`、`linked INTEGER`|`mobile_linked(run_id) WHERE linked=1` <br> `mobile_namespace(namespace,run_id)` <br> `mobile_sec(sec)` <br> `mobile_mid(mid)`|
|表|`mobile_observations`|`run_id TEXT!`、`obs_id TEXT!`、`ordinal INTEGER!`、`body TEXT!`、`search TEXT!`|`mobile_obs_id(obs_id)` <br> `U sqlite_autoindex_mobile_observations_2(run_id,ordinal)` <br> `U sqlite_autoindex_mobile_observations_1(run_id,obs_id)`|
|表|`mobile_pairs`|`pair TEXT! PK1`、`seq INTEGER! PK2`|`U sqlite_autoindex_mobile_pairs_1(pair,seq)`|
|表|`mobile_relations`|`run_id TEXT!`、`obs_id TEXT`、`body TEXT!`|`mobile_relations_obs(run_id,obs_id)`|
|表|`mobile_runs`|`run_id TEXT PK1`、`source_uri TEXT!`、`inputs_sha256 TEXT!`、`parser_version TEXT!`、`active INTEGER!`、`body TEXT!`、`summary TEXT!`|`U mobile_active(source_uri) WHERE active=1` <br> `U sqlite_autoindex_mobile_runs_2(source_uri,inputs_sha256,parser_version)` <br> `U sqlite_autoindex_mobile_runs_1(run_id)`|
|表|`mobile_sources`|`source_uri TEXT PK1`、`body TEXT!`|`U sqlite_autoindex_mobile_sources_1(source_uri)`|
|表|`mobile_templates`|`version INTEGER PK1`、`name TEXT!`、`body TEXT!`|—|
|表|`mobile_unknowns`|`run_id TEXT!`、`obs_id TEXT`、`body TEXT!`|`mobile_global_errors(obs_id) WHERE obs_id IS NULL` <br> `mobile_unknowns_obs(run_id,obs_id)`|
|表|`nodes`|`uri TEXT PK1`、`name TEXT!`、`path TEXT!`、`area TEXT!`、`size INTEGER!`、`sha256 TEXT!`、`stamp TEXT!`、`kind TEXT!`、`source TEXT`、`relative TEXT!`、`is_current INTEGER! DEFAULT 1`|`node_source(source)` <br> `node_path(path)` <br> `node_area(area)` <br> `U sqlite_autoindex_nodes_1(uri)`|
|虚表|`mobile_obs_fts`|`search ∅`、`mobile_obs_fts ∅ 隐`、`rank ∅ 隐`|—|
|影子|`mobile_obs_fts_config`|`k ∅! PK1`、`v ∅`|`U sqlite_autoindex_mobile_obs_fts_config_1(k)`|
|影子|`mobile_obs_fts_data`|`id INTEGER PK1`、`block BLOB`|—|
|影子|`mobile_obs_fts_docsize`|`id INTEGER PK1`、`sz BLOB`|—|
|影子|`mobile_obs_fts_idx`|`segid ∅! PK1`、`term ∅! PK2`、`pgno ∅`|`U sqlite_autoindex_mobile_obs_fts_idx_1(segid,term)`|
|系统|`sqlite_sequence`|`name ∅`、`seq ∅`|—|

`mobile_obs_fts` 使用 external content 指向 mobile_observations，trigram 分词，存 search 的倒排。SQLite 运行库缺模块或分词器时，使用字面查询并写 reindex 标志，之后可重建。影子表是运行库细节。此 FTS 不负责还原检材自身 FTS 删除历史。

<a id="relations"></a>

## 3　主从关系和写入语义

以下连线表示逻辑引用，约束由代码和事务执行。移动明细可仅与运行关联。答案以 docs.topic 形式存在。

```mermaid
erDiagram
    NODES ||--o{ NODES : "source 派生"
    NODES ||--o{ ENTITIES : "uri"
    ENTITIES ||--o{ CLOCK_EVENTS : "entity + field"
    NODES ||--o| MOBILE_SOURCES : "source_uri"
    MOBILE_SOURCES ||--o{ MOBILE_RUNS : "同一来源多运行"
    MOBILE_RUNS ||--o{ MOBILE_OBSERVATIONS : "run_id"
    MOBILE_OBSERVATIONS ||--o{ MOBILE_FIELD_VALUES : "run_id + obs_id"
    MOBILE_OBSERVATIONS ||--o{ MOBILE_ATTACHMENTS : "run_id + obs_id"
    MOBILE_RUNS ||--o{ MOBILE_UNKNOWNS : "可选 obs_id"
    MOBILE_RUNS ||--o{ MOBILE_RELATIONS : "可选 obs_id"
    MOBILE_OBSERVATIONS ||--|| MOBILE_LOOKUP : "rowid 到 seq"
    MOBILE_LOOKUP ||--o{ MOBILE_PAIRS : "seq"
    NODES o|--o{ MOBILE_DECISIONS : "来源可选"
    QUESTION ||--o{ ANSWER : "qid 与当前 answer_id"
    NODES ||--o{ ANSWER : "uri 与 source"
    ENTITIES o|--o{ ANSWER : "可选 entity"
    CALCULATION o|--o{ ANSWER : "可选 rule.proof"
    AUDIT ||--o| EVENTS : "seq 短期保留载荷"
```

### 3.1　从文件到通用实体

- `D/workspace.py:60–94,320–419` 使用文件设备、inode、大小、纳秒修改与状态改变时间组成 stamp。以案件 identity、原生路径字节、分隔字节和 SHA-256 求摘要，截前 24 个十六进制字符，构成 `vfs://分区/标识/编码名`，过长尾部回退 file。相同字节不同路径、案件会有不同 URI。db、pcap 方案可规范化为同一 VFS。resolve 验当前性、路径与指纹，派生旁证有登记时也验指纹。resolve 本身没有每次重读全部字节重算 SHA-256。
- 同一路径出现新 URI 时递归撤下旧节点及后代，旧行保留。相同 URI 再登记可更新 stamp、kind、relative、is_current。原件恢复相同内容时可能复用旧标识。历史 URI 不等价于保存了一份历史文件。
- `D/workspace.py:153–195,420–482` 在锁下外层 BEGIN IMMEDIATE，嵌套共享事务。临时文件刷写、算摘要，校验源后通过硬链接无覆盖发布产物与旁证。旁证字段 source、path、source_sha256、sha256、file、details。复用需登记及内容一致。异常回滚按指纹回收本次新文件。该保证面向受控事务异常，未模拟掉电、跨卷和文件系统故障。
- `D/entities.py:20–132` 一般事实以 track、type、data、offset、可选 line 构成 body。id 为 URI、序号和事实的 JSON 摘要前 20 位。每次发布替换该 URI 的实体及时间项，更新 analysis，不保留该 URI 所有旧版实体。手工 FAT 导出会改写父清单、刷新实体与缓存。analysis.search 查当前节点和实体正文、相对路径，摘要可能缩短。detail 再校验祖先，可分段取单条完整 JSON。
- `D/timeline.py:12–69,90–145` 收录 15 类明确规定时基的实体及部分媒体声明，按 entity 和 field 区分，同秒按整数 nano、来源等排序。含原值、标签、UTC、指定固定偏移。无时区、不合规或未知字段可以不入轴。移动消息时间和各提交版本没有自动全部装入 clock_events。
- `D/entities.py:176–217` 以第二条只读连接在事务快照中逐行写 version=2、generated、items 和实体 body，原子替换文件。清单未单列每条实体 id，也不包含移动各明细表。分析中可先查已提交文件，磁盘清单稍后刷新。

### 3.2　从移动来源到字段和融合视图

| 对象 | 主体字段与引用 | 读写语义 |
|---|---|---|
| 来源 | `M/context.py:52–115` 的 platform、device、user_space、app_family、app_package、channel、account_id、source_role、tool_name、tool_version、export_scope、source_group，加 source_uri、relative、sha256、parent_uri | 文件路径、配套和上游给提示，默认可能为空或 unknown。source_group 结合父件、目录和去伴随尾缀的文件名，不能单独证明账号同一。 |
| 运行 | `M/store.py:137–201` 的 inputs 含 URI、摘要、role，inputs_sha256 默认由 inputs 与 context 求出，run_id 取来源、输入签名、解析版本摘要前 24 位。body 还含 context、counts、created，summary 单存 | 每个来源 URI 只激活一个 run，同输入可复用。变更主件后旧 URI 的 active 可能仍为 1，须与 nodes.is_current 及每个输入当前 URI、SHA 联查 CURRENT。历史上下文取运行体。 |
| 观察 | `M/observations.py:17–41,74–130` 的 namespace、app_family、user_space、chat_id/name、msg_id、parent_msg_id、version_tag、event_type、record_status、source_kind、sender_id/name、sent_ts、edit_ts、body_text、locator、fields、raw_fields 及分支扩展 | namespace 含应用、设备、用户、包、账号、来源组。obs_id 默认由 namespace、位置和本批序号摘要组成，只保证 run 内唯一。普通消息号可重复、可缺失，应用长 ID 应保留文本。BLOB 以长度及 hex、UID 和日期以带类型对象表达。 |
| 字段 | mobile_field_values 的 body 有 obs_id、field、path、value、locator。SQL 列、JSON Pointer、导出表行列、WAL/页或二进制偏移因解析器而异 | Batch.add 分别投影 raw_fields 和 fields，字段未进入这两个集合时不保证有独立坐标。保有原始行、规范字段和最终展示值是三件事。 |
| 附件与图关系 | mobile_attachments 存 role、path、mapped_uri、sha256 与可选媒体信息，mobile_relations 存 relation 和目标键。mobile_unknowns 含队列、位置及未解详情，可无 obs_id | 仅对已登记同源且无歧义的路径建立附件映射。目标常是逻辑键，关系没有声明外键。未匹配路径仍可记录一次出现。详见 [02](02_MOBILE_FORENSICS.md)。 |
| 查询索引 | `M/store.py:99–136,203–276` 的 search 是序列化观察的 casefold。`M/lookup.py:29–123` 按 rowid 建 mid、sec、namespace、linked 和汉字双字索引，超过 128 个不同词对置空标志，查时纳入复核 | 按消息号或秒粗筛后扩展相同 ID，再进行融合与纳秒校验。FTS 至少三字符且仍做字面比对。索引范围限于移动数据。历史上出现 confirm_mapping 可触发整批回退，实测见 [06](06_PERFORMANCE_AND_TESTS.md)。 |
| 裁决 | `M/service.py:174–211`、`M/store.py:282–355` 的 target_id、action、reason、source_uri/uris、value、note、version、created | 接口校验已登记目标和 expected_version，追加 accept、accept_value、reject_merge、confirm_mapping 或 revert。按当前来源和版本解释，不就地改原始观察。 |
| 模板 | name、rule、active、version、created。与裁决共享案件移动状态序列 | 追加后按 name 取最大版本。preview 不发布，应用或回滚可切换运行，涉及模板的结果应附运行版本。 |
| 融合 | `M/reconcile.py` 的 fused_view、compare_sources、trace_evidence，`M/service.py:54–173` 的 inventory、messages、history、diff、trace | 动态投影来源、候选、冲突、采纳、弱候选和缺失原因。没有持久统一人物、统一会话或余额事实表。include_history 及 history 主要是当前有效运行内的历史观察，不等同查询所有被替换的旧运行。 |

移动批次用 SAVEPOINT mobile_write，撤回时回滚明细与索引。先核验各输入，暂存观察及明细，发布前再次核验。切换 active、推进 state_version、关联题过期在事务内完成。一般回调挂在 `D/engine.py:526–555` 的无警告发布段。题目快照以绑定来源和其祖先、配套 WAL 对应主库、选中实体和关联文件为范围，记录 runs、decisions_version、state_version，并结合 mobile_revision 比较。未写入引用的来源不会仅因分析人员曾浏览而自动纳入快照。

<a id="docs"></a>

## 4　docs 的 26 个逻辑主题

按守护进程 Python AST 枚举 put 的常量 topic，逐条复核主要写入点。body 是 JSON，可为标量。`D/workspace.py:197–248` 以 (topic,id) upsert，原有 seq 可复用，不能把 seq 解释为修改顺序。普通更新不自动形成历史。下表列出标识、核心值和边界，选填项会依路径变化。

| topic | id | body 的主要字段或值 | 写入及更新 |
|---|---|---|---|
| case | identity | 独立随机案件身份 | D/workspace:148，参与 URI 计算 |
| schema | timeline、mobile_lookup | 2、1 | D/timeline:82–88、M/lookup:68–78，按版本补建 |
| settings | values | 当前案覆盖项 | D/settings:97。全局默认叠加，reset 可清空覆盖和绑定 |
| paths | 工具 ID | 案件绑定路径 | D/tool_hub:185，全局另存 |
| probes | 范围与工具 ID | 探测状态、路径、版本或空值 | D/tool_hub:186,204，另有 D/tools:219,236 的实现，作用域键不同 |
| demo | source | 演示目录 | D/project_hub:233，重开核对目录与清单 |
| proof_stamp | 派生 URI | 旁证文件指纹 | D/workspace:464，供 resolve 及复用 |
| analysis | URI | badges、name、kind、uri、sha256、size、facts 计数、flags、revision、tracks | D/entities:100，供 manifest 和缓存检查 |
| cache | 输入和版本摘要 | stamp、outputs | D/engine:554、D/entities:128，依赖和派生子孙参与有效性校验 |
| digest | 算法及 URI | stamp、sha256、value | D/engine:361，登记 SHA-256 另可直接复用 |
| drop | imports 相对名 | stamp、id | D/engine:706，避免同一回流反复提单 |
| job | 作业 ID | origin、name、state、stage、progress、files、done、bytes、processed_bytes、cached、warnings、stages、retry_of、时间、error 等 | D/engine:137、D/collaboration:57，导入、附件、外部、摘要、协查均可落入 |
| job_source | 作业 ID | 原登记路径 | D/engine:164，重试再校验 |
| tool_source | 作业 ID | operation、工具与来源等参数 | D/engine:429，重新打开查看器需再确认 |
| tool_artifact | 作业 ID | 结果 artifact_path | D/engine:468，与节点登记分开 |
| question | qid | track、text、rule、state、answer_id、value、stale_reason | D/questions:116,208、D/collaboration:64、M/invalidation:135 |
| answer | 提交 ID | qid、value、ts、command、rule、entity、uri、sha256、source、source_sha256、location、accepted、related、mobile_snapshot | D/questions:207，追加历史，当前版由 question 指向 |
| calculation | 核算 ID | uri、sha256、ts、method、args、result | N/database:245–260，关联库参数保留 URI，资金门禁另限 finance |
| mobile_ledger | 账本摘要 | totals、included、excluded、pending_review、digest 等 | M/service:280–302，首屏保存，未进入 calculation，见 S7 |
| mobile_meta | state_version、reindex | 全案版本计数及 FTS 补建标志 | M/store:65,89,115 |
| mobile_revision | 来源 URI | 最近涉及的状态版本 | M/invalidation:111，识别先换后还原 |
| agent | 任务 ID | host、text、ts、state、updated、可选 qid 和引用 | D/agents:195,212，状态覆盖 |
| clue | 线索 ID | text、tag、ts、可选 qid、uri、sha256、entity、location | D/board:33,42，可删除，受 clean_note 约束 |
| review | URI 中的节点标识 | uri、reason、status、ts、note、extracted | D/board:54,69,78，复核状态和人工说明 |
| human | 协查 ID | question、uris、qid、image_sha256、state、ts、text、clue、ended | D/collaboration:56，同 ID 作业，答复与题目联动 |
| vm | 节点名 | uri、sha256、format、network、plan、vmx、overlay、摘要、owner、snapshots、state、revision | D/simulation:99,159，保存预演状态 |

<a id="s08"></a>

## 5　事件、审计与证据是否可重建

`D/workspace.py:249–318` 将事件与审计在同一事务写入。事件体上限 3,200 B。审计 checksum 对序号、UTC 毫秒时间、类型、载荷摘要及上条 checksum 的编码求 SHA-256，创世前值为 64 个零。audit_snapshot 连续检查序号、上一记录和仍可用的载荷，生成摘要行。没有独立外部签名、全量操作人员身份或原始事件永久档案。

| 事件 | 代码生产者 |
|---|---|
| CASE_CHANGED、VFS_SYNC | D/project_hub:170、D/workspace:381 |
| JOB_PROGRESS、PIPELINE_DONE、IMPORT_DETECTED、INDEX_UPDATED | D/engine:138,277,395,482,678,707、D/collaboration:58、D/entities:217 |
| CLUE_ADDED、CLUE_DELETED、REVIEW_UPDATED | D/board:34,43,55,70,79 |
| FOCUS_ARTIFACT、ASK_HUMAN_VISION、HUMAN_RESOLVED | D/collaboration:46,59 |
| QUESTIONS_CHANGED、GATE_UPDATED、REPORT_EXPORTED | D/questions:119,209、D/collaboration:65、M/invalidation:136、D/reports:182 |
| SETTINGS_CHANGED、TOOLS_CHANGED、TOOL_LAUNCH | D/settings:100、D/tool_hub:187,205,356,371 |
| VM_UPDATED、VM_LOCK_CHANGED、AGENT_TASK | D/simulation:100,135,139,160、D/agents:196,213 |
| PIPELINE_PROGRESS | 契约与生成类型有声明。在本提交生产代码中未找到发出路径，实际进度看 JOB_PROGRESS。 |

**事件日志覆盖有限。** 普通查询、每个工具结果、模板保存、裁决、全部行级变化不都 emit。轮询 events.poll 按 after 和字节分页，超时上限 20 秒，缺口标 gap。每到 1,024 的倍数裁剪至最近 10,000 个载荷。S8 在独立临时库同一事务内写 10,240 个无内容的计数事件，剩 10,000 个事件，首序号 241。从 0 轮询 gap=true，首屏 43 项至 283。audit 和快照各 10,240 行。历史摘要能验证链连续，但不能还原已裁掉的载荷。

**S8 变更实测。** 独立生成只有一条消息的 result.json，登记、导入合成题、提交并打包。测试端在两次导入之间替换同路径的合成源，之后再恢复初始字节。每段处理前后摘要相等。每次导入成功且无警告，案件库 quick_check 正常。该检查只用于审计临时案件库，不能据此推定产品对每份检材执行快速或全库检查。

| 观察点 | 初始 A | 替换成 B | 恢复 A 并重开 |
|---|---|---|---|
| URI 和运行 | 当前 1 条运行 | URI 改变，旧节点 is_current=0。运行物理行 2，active 合计 2，移动清单只显示 1 | URI 可回到初始值 |
| 题与答 | 提交成功，项目包 reports=true | 题状态 STALE，旧答案仍有 1 条。严格 report.export 拒收 | 重开后仍 STALE、1 条历史，不自动重新认可 |
| 项目包 | 有机评输出 | reports=false，实得 12 个成员。校验所有列入 SHA256SUMS 的成员均一致 | 未再发布答案 |

提交版 S8 另向临时黑板提交五条不含实际认证信息的合成键值，三条接受、两条因键名模式拒绝。`D/board.py:9–24` 证实额外限制存在，无法按现行工程规范保证全部文本原样登记。该结果独立于一般数据库的列过滤和 ABX 转译。

<a id="export"></a>

## 6　导出和溯源边界

- **能保留**　`D/case_package.py:39–81` 在案件锁内流式保存 project.json、audit.jsonl、clue/review/question/answer/human/calculation 六类 JSON、evidence.jsonl、case_manifest.json、report_status.json 和 SHA256SUMS。若严格复核通过且有题，加 MD 与三种机评文件。evidence 选择 uri、name、size、kind、sha256、source、is_current。输入文件不随包。
- **需原案才能继续查**　没有 case.db、完整移动运行/观察/字段/关系/裁决/模板/账本、事件全载荷、缓存、外部工具环境、模型环境、全部派生字节及旁证。原案内的原始绝对路径、运行分组和手工推理也不能完全从导出的精简引用反推。没有项目 ZIP 还原为活动案件的管理 RPC。
- **可复核的最小路径**　从 question.answer_id 取提交，验证 uri、source、摘要和 lineage，核实实体及伴随件，再查关联运行、裁决版本、字段 locator，并回原表、导出行或页边界核对。对无法精确定位的人工结论、聚合值、无映射附件、工具二次导出，应分别列来源与不确定性。`answer.submit` 无独立的 obs_id、field_path、单元格或逻辑行主键参数。不能仅借默认 offset=0 证明某句话来自那个文件的首字节。

<a id="s13"></a>

## 7　S13 提交版逐层保真核对

工程规则要求对已登记静态材料保留原貌。这与报告不展示真实隐私是两个独立维度。以下只用新造的课堂笔记、语言学例句、虚构配置及仓库编码样本，共 11 个文件，不含实际认证信息。导入成功、0 警告，前后指纹与 SHA-256 一致。对照的是**各分析结果能否如实反映输入**，原件本身没有被重写。关联 SQL32、AND04、DAT14–17、AG20。

| 位置 | 可重复的观察 | 实际后果 |
|---|---|---|
| `M/history.py:67`、`N/database.py:18–34,72–85,126–138,226–240`、`R/lib.rs:176–199` | SQLite 三张普通表，入库 database 事实报 3，sql.schema 清单 2，逐表调用带 table 的授权仅 1 通过。课堂场次表名触发过滤。另一个 messages_v2 有词法 token 和计数等六列，移动原始观察保留六列和语义值，普通只读页被拒。两列允许的计数均为 1，词法列计数被拒。 | Rust 在取页前也要经过该授权，不能从「有表」「有移动观察」推导整表能打开。此组实测了与 Rust 相同的 Python 授权步骤和 Python 页函数，未逐次点桌面。 |
| `N/media.py:15–22,116–155` | 保持合成 ABX 内容只改一处属性名，对照和变体的替换计数为 0、1。`T/test_media.py:79–104` 也显式断言替换行为及例外。 | 派生 XML 的摘要验证只能确认落盘结果，不能证明每个原值都保留。 |
| `N/configs.py:29–48,108–118,152–226,229–284` | 普通 .env 与 Docker 中相同的三行均只保留 2 行，各记一行未索引，environment_partial 为假。命令历史 2 项，仅 1 份完整命令。站点指令 2 项，保留 1 条且 partial 为假。 | 行号、动词、白名单、review 与原文有不同信息量。计划任务也复用 command_entry。 |
| `A/computer.py:135–180` | 合成 XSH 自定义课程属性未进入连接实体，仅有主机、端口与协议键。NCX、JSON 也经相同输出字段选择。 | 固定字段投影不覆盖任意属性，部分语义原表可见而实体不可搜。 |
| `A/server.py:212–240,340–348` | 两个词法例句，一份 Prompt 有原文，另一份只有待复核提示。两条向量随附文档只派生 1 条，excluded=1，partial 为假。 | 「未部分读取」与「未排除任何字段或记录」不能互换。 |
| 尚未逐条造变体 | `N/pcap.py:38–54` 对文字和路由有限制，`A/network_pcap.py:232–246` 有文本条件，`A/ai_forensics.py:89–111,220–226` 可只标复核，`N/hive.py:196–207` 限制部分值，`D/board.py:9–24` 见 S8。 | 属于代码证据。没有将这些额外分支算入 11 个文件的观测比例。 |

因此，完整性、索引覆盖率、可见性、业务语义和独立证据数应分别判断。验收时逐层比较文件数、表数、列名、键名、记录数、可寻址的原值、排除与拒绝原因。不要仅用 job.state、partial 或一个导出的哈希作为验收结论。

<a id="s15"></a>

## 8　S15 相同文件、不同到达顺序的结果

**复核优先级高，DAT18、PER09、ANS08、SQL10–12。** 两个独立临时案件用字节相同的一组主库和非空回滚日志。先主库、后补日志时，旧移动运行仍对普通检索可见，已提交答案仍能严格导出。两件一起初次登记时，没有当前移动消息。差异可持续到案件重开。这里验证的是**读取路径之间对证据是否仍有效的判断不一致**。不能据此断言旧消息内容必定错误，也没有对日志内事务作提交认定。

### 8.1　合成条件

1. 对每组建立独立工作区。单表 messages_v2，单一显式整数主键和一行合成正文。写库端独立于待审副本。WAL 组做一次已提交更新，在关闭自动检查点状态下冻结主库与伴随件。生成回滚日志的组用 SQLite DELETE 模式，在一笔未提交更新静止时复制主库与 4,616 字节的 journal，随后在生成端回滚。没有用现场设备或用户数据库。
2. 第一案只导入主库，查得第一版，使用移动题、指向主库的 URI 和人工方法摘要提交这一版，核对导出。再单独导入新到的同名伴随件，确认 related=1。复查当前消息、清单版本、运行号、题目状态、严格 report.export(md) 和 sql.schema。整目录再次导入，关服务后原案件重开。每次导入前后输入指纹和 SHA-256 一致。
3. 第二案直接导入最终目录，比较当前消息。另有占位非空 Journal、SHM 和截短的 WAL 用于检查分流。这两类占位内容只验证依赖识别，不能证明其格式可解析。

| 后到件 | 警告数 | 增量后的当前消息与 state_version | 旧题和严格 MD | 普通 schema | 第二案一次导入 |
|---|---:|---|---|---|---|
| SQLite 生成的完整 WAL | 0 | 第二版，1→2 | STALE，拒收 | 拒绝 | 第二版 |
| 末尾截短 7 字节的 WAL | 0 | 无，1→2，partial | STALE，拒收 | 拒绝 | 无 |
| 非空 SHM 占位 | 0 | 第一版，1→2，新运行 | STALE，拒收 | 通过 | 第一版 |
| 非空 Journal 占位 | 1 | 第一版，仍为 1，旧运行 | SUBMITTED，通过 | 拒绝 | 无 |
| SQLite 生成的非空 Journal | 1 | 第一版，仍为 1，旧运行 | SUBMITTED，通过 | 拒绝 | 无 |

五组均完成任务。再次全目录导入和重开后，第一案各项可见状态与补入后相同。两个 Journal 组的旧运行仍报 partial 为假。初次登记两件的第二案各有一条警告，没有旧运行可留。

### 8.2　代码解释和使用边界

`D/dependencies.py:50–66,128–155` 将同路径日志纳入依赖。`A/mobile.py:189–218`、`N/database.py:65–69` 遇非空回滚日志阻断一致快照。`D/engine.py:502–555,649–660` 将单源错误写为警告且不执行新移动发布，随后仍调用题目失效检查。`M/store.py:32–38,135–194` 的 CURRENT 检查旧运行**已记在 inputs 中**的节点是否仍为当前。新出现的伴随件此前不在其中。`M/invalidation.py:33–98` 主要比较原引用上的活动运行和版本，旧主库本身未换代。因而「旧输入均在」和「本次全部输入可成功重建」会给出不同答案。

**现场判读。** 只要有新增伴随件且本次解析有警告，先核对被影响的库、当前输入组、上次成功时间和运行号。不要仅凭 SUBMITTED、可导出或清单无 partial 就确认旧结论。此建议只改变审计判读，本轮未改程序。

<a id="current"></a>

## 9　13:53:49 工作区版与提交版的同输入对照

第二次仅复制项目跟踪文件到新的临时目录。运行新的脚本和服务，以同样的构造器生成课堂语料。S8 的 PRAGMA 结构表和提交版逐字一致，题目换件、重开与严格导出结果相符。S13 的 11 个输入都无警告，内容摘要和指纹前后不变。另在两版各启用既有 DesktopNative 临时服务，将同一组三表真实送往 Rust 预览数据面，逐列核对表头和每个单元格的显示值。

| 范围与关联 ID | 提交版 3.21 | 工作区版 3.22 | 依据与剩余限制 |
|---|---|---|---|
| 3 张普通 SQLite 表，SQL01、SQL32、UI21 | 结构、列举、整表授权依次 3、2、1。原生页完整比对 1 张 | 三层均 3，原生页比对 3 张通过。先前被拒的课堂词法列可计数 | `N/database.py:26–34,72–85,126–136,226–241`、`R/sqlite.rs:125–148`。只对获准投影发起原生分页，两份库中都用可读 TEXT 和整数。原生层仍将数字转文本、BLOB 转长度提示 |
| ABX 属性，AND04 | 对照、改名组替换 0、1 | 两组均 0 | `N/media.py:21–22,116–155`。这个计数不能证明转译保留所有格式标记或实现往返还原 |
| 环境、历史、站点、连接，DAT14 | 两个环境源各 2/3，命令完整 1/2 | 各 3/3，命令 2/2 | `N/configs.py:29–48,155–167,256–282`、`A/computer.py:135–185`。站点两版均只选 1/2 指令，连接实体均不含自定义课程属性 |
| 文字与文档，DAT15 | 两份提示正文保留 1，2 条文档保留 1、排除 1 | 两份提示正文和两条文档均可见 | `A/server.py:187–239,340–344`。另造 3 行 JSONL，一行两种已知文本键、一行只有自定义键、一行单个已知键。两版均仅落 2 个文本，excluded=0 且 partial=false。选择字段时的遗漏未必进入后续计数 |
| 黑板，AG20 | 5 条普通标签的合成键值文本中 3 条通过 | 同一组全部通过 | `D/board.py:13–37`。另测首尾空格原样保留、640 字节通过，641 字节、换行及纯空白拒绝。两版边界一致。普通备注结果不代表其他交互没有副作用 |
| 相邻读路径，DAT16–17、TRK02–03、TRK14–15、TRK21 | 注释、路由、部分连接属性、注册表字符串和图像标签存在筛选 | 对应读路径放宽了部分取值限制，仍有长度、编码、已知属性和格式约束 | 工作区版 `N/pcap.py:38–48`、`A/network_pcap.py:232–246`、`N/hive.py:190–202`、`A/ai_forensics.py:89–110,202–224`。根据差异及原有合成测试判断，无独立产品数据验证 |

**判断。** 新版普通表读出与备注保真支持范围扩大。未知配置项、未识别文档键、入口间 BLOB 语义、成套备份路径和依赖有效性仍是单独问题。`D/board.py`、`D/service.py` 和 `D/engine.py` 还新增了黑板写入与归档处理的关联，普通备注测试仅评价文本存取。本报告未引用任何真实认证内容。
