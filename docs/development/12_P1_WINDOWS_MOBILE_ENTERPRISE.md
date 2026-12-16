# Dispatch #06 · ForenDock 3.40 Windows 工件与移动备份、企业 IM

[已实测证实] 2026-12-15，`main` 基点 `31bf08b1fc65db3f03431bfa8bac6f723259d880` 加当时工作区。五套 P1 合成测试通过 98 项。`services/daemon/forendock/analyzers/__init__.py::VERSION` 从 `3.39` 变为 `3.40`。以下源码路径以 `services/daemon/forendock/` 为根，`scripts/`、`tests/`、`docs/`、`packages/`、`test-results/` 相对仓库根目录。结论只覆盖生成的静态样本，未使用真实个人资料、设备或云端服务。

## 一、#05 复核和交付边界

[已实测证实] [#05 回执](11_P1_DB_BROWSER_WXAPKG.md)保留历史口径。3.40 重跑 `test_p1_offline_db` 28 项、`test_p1_browser_wallet` 22 项、`test_p1_wxapkg` 15 项，合计 65 项。

| 入口 | 3.40 可复核的行为 |
| --- | --- |
| `native/offline_db.py` | Redis RDB、AOF 与过期时间，MySQL Binlog、SDI、索引页，PostgreSQL 堆页及控制文件的受支持结构 |
| `native/desktop_browser.py` | Chromium 与 Firefox 的访问、下载、书签，扩展存储结构与公开交易线索。`_firefox_logins` 给非字符串字段添加带 JSON 指针的诊断。数值的原始词法文本不能充当有效的字符串金库字段 |
| `native/wxapkg.py::literals` | `wxapkg_assignment` 命中后继续分别检查 `ENV`、`APP_ID`、`ENDPOINT`。`test_assignment_does_not_shadow_public_references` 覆盖同一赋值中的公开端点、AppID 和多字节坐标。明文包保留成员摘要和配置派生，受保护包给诊断 |

[本地未见实现] 本次未交付定向导出登录凭据密文、钱包保护材料或硬编码密钥右值的功能。`browser_login` 和 `wallet_vault_metadata` 仍提供结构及格式信息，`wxapkg_assignment` 保留候选变量和已有定位信息。没有将原值导出列为通过项。

## 二、执行、删除与快捷方式

[已实测证实] `native/windows_artifacts.py` 接入 `analyzers/computer.py`，由 `verified_stream` 复核登记对象。`scripts/fixture_windows_artifacts.py` 构造字节样本，`tests/test_p1_windows_artifacts.py` 覆盖 Prefetch 4 项、回收站 6 项、LNK 3 项。

### Prefetch

[已实测证实] `prefetch` 检查偏移 4 的 `SCCA`、文件长度及有序分区。偏移均从解压后的文件头算起，单位为字节。`executable_name` 取偏移 16 开始的 UTF-16LE 零终止串，`prefetch_hash` 为偏移 76 处小端整数的 8 位十六进制。只有名称以 `-XXXXXXXX.pf` 结尾且 X 均为十六进制时才报告 `filename_hash_match`，这里比较的是名称和头字段。

| `format_version` | 首个 FILETIME 偏移 | 时间槽数 | `run_count` 偏移 | 每卷记录大小 |
| --- | ---: | ---: | ---: | ---: |
| 17 | 120 | 1 | 144 | 40 |
| 23 | 128 | 1 | 152 | 104 |
| 26 | 128 | 8 | 208 | 104 |
| 30 | 128 | 8 | 208，文件度量区从 296 开始时取 200 | 96 |

[已实测证实] `_mam / _xpress / _Bits` 实现 `MAM 04` 的 8 B 头及 `MAM 84` 的 12 B 头。后者将头内 CRC 字段置零，连同压缩载荷校验 CRC32。压缩输入最多 16 MiB，输出最多 8 MiB，声明放大比不超过 512。按 64 KiB 块读取 256 B 码长表，从小端 16 位字的高位开始消费。检查码表、回溯、重叠复制、扩展长度、终止和截断，异常产生告警。测试含多块、CRC 错误和损坏流。布局核对参考 [MS-XCA §2.2.4](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-xca/26db8e62-bbd8-472c-a09e-623f6de10f0b) 与 [libscca 格式描述](https://github.com/libyal/libscca/blob/main/documentation/Windows%20Prefetch%20File%20%28PF%29%20format.asciidoc)。

[已实测证实] `prefetch_entry` 保留 `compressed`、`last_run_utc`、后续非零槽 `previous_runs_utc`、卷路径、卷序列号、卷创建时间和文件、目录计数。最多 128 卷，文件和目录列表各不超过 65,536 条。`_bounded` 对卷、文件、目录分别取最多 16 项，初始编码预算 900、1,250、650 B。截断时保留计数、`*_truncated` 与 `derived`，在派生 JSON 和 `.provenance.json` 中复核全量及来源。实测恢复 1,300 条引用并逐条比对。

### 回收站和时间线

[已实测证实] `is_recycle` 将 `$I` 文件名和 64 位版本头组合判断置于扩展名分流前。v1 严格 544 B，v2 严格 `28 + 2 × path_chars` B，最多 32,768 个 UTF-16 码元。`recycle_bin_entry` 保留含扩展名的 `recycle_id`、`original_path`、`original_size`、`deleted_utc`。同一登记来源、同父目录、同后缀的唯一 `$R` 才可写入 `payload_present=true`、`payload_uri`、`payload_sha256` 和 `payload_size_match`。孤立项为 false，重名冲突报告 `payload_ambiguous`。归档内按来源和相对父目录分隔。`dependencies.py::_recycle_pairs` 使后到及替换的载荷触发重算，`evidence.py::companions` 关联佐证。已测试误标媒体扩展名的 SQLite 载荷不会形成反向依赖环。

[已实测证实] `timeline.py::FIELDS` 注册 `prefetch_entry.last_run_utc` 和 `recycle_bin_entry.deleted_utc`。前者只把首槽入线，其余非零槽按原次序留在实体。实测 `1704067200.1234567` 显示为 `2024-01-01T08:00:00.1234567+08:00`。时间线索引从 6 升至 7 会根据已存实体重建。旧案件缺少的新实体仍需重新分析原始来源。

### Shell Link

[已实测证实] `analyzers/computer.py::link_data` 沿用原目标时间与 StringData 投影。`link_info` 提取 `drive_type`、`drive_type_code`、`drive_serial_hex`、`volume_label`、`network_share_name`、`device_name`。新增文本优先用 Unicode 偏移，ANSI 尝试 GBK 后回退 cp1252，旧 `local_path` 的 ANSI 路径沿用 cp1252。文件最多 2 MiB，`link_extra` 最多遍历 1,024 个块，块长小于 4 时停止。

[已实测证实] `0xA0000003` 读取 `machine_id` 及当前、出生两组卷和文件 UUID。依据 [MS-SHLLINK §2.5.10](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-shllink/df8e3748-fba5-4524-968a-f72be06d71fc)，内部 `Length` 为 `0x58`，包含块长及签名后至少需要 `0x60` B。只有 RFC 4122 v1 文件 UUID 才取末 6 B 为 `tracker_mac`，先当前后出生。节点值本身不足以证明真实物理网卡身份。`0xA0000001` 输出 `environment_target`，保留原路径变量，不使用分析机环境展开。

## 三、移动备份

[已实测证实] `native/headers.py::BACKUP_MAGIC` 识别强魔数，`mobile/vendor_backups.py::analyze` 按登记成员和相对路径分发。`mobile_backup_container` 按 `status` 区分 `expanded`、`protected`、`manifest` 和 `invalid`。`tests/test_p1_mobile_enterprise.py::VendorBackupTests` 共 9 项。

| `vendor` | 识别条件与输出 |
| --- | --- |
| `android_adb` | `ANDROID BACKUP` 加换行，版本 1 至 5，压缩标志 0 或 1，`none` 或 `AES-256`。保护头验证五行，记录 `user_salt`、`master_key_checksum_salt`、`pbkdf2_rounds`、`user_iv`、`master_key_blob_bytes`。最后一项只记校验后的字节数。保护态停止展开 |
| `xiaomi_miui` | `MIUI BACKUP` 短头或附数字 feature 的头，记录包名、版本和保护标志。可读尾部支持 ADB、TAR、ZIP 的存储或 Deflate 成员。第一标志为 1 而下一行仍像标志时，记录 `ambiguous_miui_header`，保持保护态。`descript.xml` 走清单 |
| `huawei_hisuite` | `backupinfo.ini` 或带厂商、备份上下文的 `info.xml`，同名普通 XML 不单凭文件名认定 |
| `oppo_coloros` | `backupManifest.xml` 或 `OPPOENCRYPT!`，后者的 `encryption_state` 为 `oppo_ozip_encrypted` |
| `vivo_easyshare` | `vivo_backup`、`EasyShare` 目录或特征文件名的 XML、JSON 清单 |

[已实测证实] 清单最大 2 MiB，包名最多 8,192 个，按首次出现去重。`package_count` 保留总数，首批 `packages` 和后续 `mobile_backup_packages` 按约 1,000 B 分页。`backup_time_raw` 保留时间原串，不代填本机时区。`encryption_declared=false` 时 `encryption_state=none` 只表示没有看到标志。头部比对参考 [AOSP PerformAdbBackupTask](https://android.googlesource.com/platform/frameworks/base/+/fae78ad75ae4e72133d44ae821399ef9a8236321/services/backup/java/com/android/server/backup/fullbackup/PerformAdbBackupTask.java) 和 [MIUI 公开样例](https://github.com/pgw00k/MIUIBakupExtract)，未把样例外推到各厂商全部版本。

[已实测证实] `_Payload` 用 `zlib.decompressobj` 按块解压，`tarfile` 以 `r|` 流式读。最多 2,048 项，单项 64 MiB，累计 256 MiB，TAR 展开预算包含头、扩展记录和填充。zlib 按已消费输入的 200 倍或 64 KiB 中较大者限流，ZIP 按成员限制 200 倍。只允许普通文件、目录和单层不超过 16 KiB 的 PAX 或 GNU 长名称扩展。目录穿越、重名、链接、稀疏项、损坏校验、额外压缩尾流与截断触发拒绝。`verified_stream`、`CaseWorkspace.transaction` 和 `Expansion.extract` 将校验、`CaseWorkspace.derive` 与尾部复核置于同一事务，失败回滚已展开成员。共享嵌套预算，`native/expansion.py::MAX_DEPTH=6`。TAR 定位基于解压后的字节流，ZIP 基于容器。

[已实测证实] 保留 `apps/<package>/...` 相对路径。`mobile/android_files.py` 接收 `sp/` 和 `d_sp/` 下的 SharedPreferences，SQLite、MMKV 走原分发链。验证包含无压缩和 zlib 两类 ADB、派生来源摘要、企业库重启后重新分页、加密包无派生、后段校验失败无残留。

## 四、可读企业 IM

[已实测证实] `mobile/context.py::ENTERPRISE_PACKAGES` 配合 `mobile/routing.py`、`mobile/im.py` 与 `mobile/apps.py::IM_HANDLERS`。钉钉识别 `com.alibaba.android.rimet`、`com.laiwang.dingtalk`，飞书或 Lark 识别 `com.ss.android.lark`、`com.larksuite.lark`，企业微信识别 `com.tencent.wework`。桌面和 iOS 目录名提供候选上下文，仍要求表与列共同命中。`mobile/enterprise_im.py::route` 的 17 个表名按下表分工。

| 角色 | 表名 | 主要投影 |
| --- | --- | --- |
| 组织 | `org`、`corp`、`tenant` | 组织标识、名称 |
| 成员和部门 | `user`、`contact`、`employee`、`department` | 成员、姓名、部门、上级部门 |
| 会话 | `conversation`、`chat`、`session` | 会话标识、标题、类型 |
| 消息 | `message`、`messages`、`tbmsg`、`chat_msg` | 消息、会话、发送者、正文、类型、可判定的时间、原始坐标 |
| 附件引用 | `attachment`、`file`、`space_file` | 文件、消息、路径、名称、URL、大小和关系边 |

[已实测证实] `_scope` 保留 `org_id`、`corp_id`、`tenant_id` 及无下划线别名的原列与类型，写入 `fields`、`extra_fields` 和原行。所有存在的维度共同计算 `im_scope`，整数和数字文本不同。缺列只在同来源同表内建立作用域，空或异常租户键按行隔离。业务键为空不回退物理行号，重名或多命中不强配。人工映射仍保留租户与键类型。`mobile/reconcile.py` 历史快照复用布局分发，WAL 前像按租户复核。附件关联核对会话。`mobile/lookup.py::candidates` 纳入人工确认过的附件摘要候选，按运行及观察坐标交给已有关系规则复核，撤销后不继续命中。

[已实测证实] `EnterpriseIMTests` 11 项覆盖同号跨租户、复合类型、空键、人工映射、WAL、宽字段、附件、原行回读与查询帧。包名路径下 `.db`、`.sqlite`、`.sqlite3` 缺明文 SQLite 头时输出 `enterprise_database_issue.code=ENCRYPTED_DATABASE`。该诊断也可能来自损坏或误标，不能单凭文件头认定 SQLCipher 或 WCDB。未尝试还原密钥、解密数据库或访问在线附件。

## 五、回归回执及复核方式

[已实测证实] 下列日志均在 `test-results/dispatch-06-340/`。同一套测试的多环境、重试和不同快照分开统计。`scripts/gen_fixtures.py::dispatch06_samples`、`adb_backup`、`enterprise_sqlite` 和 `scripts/fixture_windows_artifacts.py` 只在测试中构造新样本，不改变原有示例目录清单。

| 日志 | 范围 | 实测 |
| --- | --- | --- |
| `rpc-live.log` | `rpc_budget.py` 对五套 P1 的 `Service.call` 成功回包逐次编码 | Python 3.12.13，98/98，317 次成功调用。最大 `data` 为 3,927 B，JSON-RPC 帧 4,055 B，MCP 帧 8,741 B |
| `windows-prefixes.log` | `windows-prefixes.py` 逐字节截断四版 SCCA、两类 MAM、两版回收站和一个 LNK | 6,399 个非完整前缀，6,395 个显式 `Fault`。LNK 在 267、275、371、1,159 B 正好结束完整区段，兼容读取其已有字段 |
| `related-final.log`、`related-final-314.log` | 联合回归，28 个测试目标，首轮并行工作合入后 | 344/344，分别为 24.116 s 和 25.705 s |
| `related-live.log`、`related-live-314.log` | 移动分页和检索随后变化，含新增的 1 项检索测试 | Python 3.12.13 配 UTC 为 345/345，用时 26.652 s。Python 3.14.6 配 America/Los_Angeles 为 345/345，用时 25.610 s |
| `verify-fixed.log` | 修复首轮问题后独立复跑，`verify-fixed-source.sha256` 列出 398 个代码和测试文件 | Python 882/882，124.282 s。离线 Rust 1 + 5、Chromium 两套、原生 WebKit 通过，退出 0 |
| `verify-3.log` | 包含当时并行改动的完整隔离副本，`verify-3-source.sha256` 列出 400 个代码和测试文件 | Python 887/887，128.362 s。离线 Rust 1 + 5、Chromium 两套、原生 WebKit 通过，退出 0 |

[已实测证实] `packages/protocol/contract.json` 仍为 v2，SHA-256 为 `4ac17a132ae6e704d35f60fb780321147e5bb1e085afb612904d02c7c5391569`。预算脚本使用 `protocol.encode` 编码原 `data`，直接回包使用 `response(1, result)`，MCP 使用 `response(1, content(result))`，帧均再加换行 1 B。按每次实际结果检查 4,000 B 和 12,288 B 两道上限。计数只覆盖本次测到的成功回包，两种帧采用固定请求 ID 复编码。

[已实测证实] 原版 `./scripts/verify.sh` 只在 `/private/tmp/forendock-d06.0TH8ybFp/` 下的独立副本运行。副本纳入 Git 登记和未忽略的开发代码，独立复制 Git 元数据，不纳入根目录调研报告、覆盖指令、审计压缩包和原有生成物。每份副本生成 78 个示例，核对 35 个桌面静态资源，执行 TypeScript 检查和构建、离线 Rust、原生窗口与媒体组件、Python、Chromium 和 WebKit。日志均有实际 UI 成功行，没有用可选跳过代替通过。未运行 `--clean` 或打包验收。`verify-3-source.sha256` 清单本身的 SHA-256 为 `4d474f23a13fcf792eb6af6e2d3a161dd04fc5dddd9b9e447e1f1011b6fcd66f`。

### 首轮失败与修复依据

1. [已实测证实] `first-pass.log` 首轮关联测试 135 项有 1 个失败。`fixture-check.log` 对照旧示例和隔离生成结果，仅 `mobile.apk` 不同，旧件 592 B，现生成 623 B。`fresh-fixture.log` 确认重生成示例可通过原断言。`related-final.py` 在导入测试模块前将生成目标指向 `/tmp` 临时目录。`original-fixtures.sha256` 覆盖原目录 80 个文件，含说明和清单。
2. [已实测证实] `attachment-before.log` 复现人工确认的附件未进入摘要检索候选，`attachment-after.log` 与关联回归核对修复。`tests/test_p1_windows_artifacts.py::test_misnamed_database_payload_cannot_link_metadata_as_media` 补查回收站索引和载荷反向依赖。
3. [已实测证实] `verify-1.log` 的 Python 881 项出现 1 个失败和 3 个子测试错误，均关联 `tests/test_action_matrix.py::CommandMatrix`。CLI 往返样本缺少既有 `literal` 参数。补齐 `analysis.find`、`mobile.threads`、`mobile.messages` 普通及 JSON 参数覆盖，保留独立的参数副本。`matrix-final.log` 及两份全量复跑通过，未修改协议。
4. [已实测证实] 并行变动期间 `bridge.log` 出现报告识别失败，`bridge-retry.log` 重测 49/49。`verify-3.log` 记录的是第 3 份源码快照。此后又有分页、检索及 HTML 处理变动，不能直接把 887 项外推到后来的文件集合。
5. [已实测证实] 新增测试 `tests/test_html_stream.py` 时，`html-live.log` 记录 2 个失败和 3 个错误。并行补齐 HTML 坐标、长表分段和证据复读后，`html-final.log` 将它与检索、报告识别、本轮 Windows 和移动测试共同复核，54/54 通过。第 4 份源码快照只作预检。第 5 份在此基础上重新取样，保留了完整 HTML 测试。

### 工作区复核命令

[已实测证实] 从仓库根目录执行以下命令可复查本轮关联结果。`related-final.py`、`windows-prefixes.py` 与 `rpc_budget.py` 随本地实测日志保留。全量脚本需要另建隔离副本，不能在原目录生成示例。

```sh
export PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 PYTHONPATH="$PWD/services/daemon:$PWD"
python3 scripts/check.py
python3 scripts/protocol.py --check
TZ=UTC python3.12 test-results/dispatch-06-340/related-final.py
TZ=America/Los_Angeles python3.14 test-results/dispatch-06-340/related-final.py
TZ=UTC python3.12 test-results/dispatch-06-340/rpc_budget.py
TZ=UTC python3.12 test-results/dispatch-06-340/windows-prefixes.py
shasum -a 256 -c test-results/dispatch-06-340/original-fixtures.sha256
```

## 六、并行变动后的终验

[已实测证实] `snapshot-5.log` 和 `verify-5-source.sha256` 登记第 5 份快照，447 个副本文件中，`services/`、`apps/`、`scripts/`、`tests/`、`packages/` 下共 403 个文件。该清单的 SHA-256 为 `7e51f6a5b57718a84c968659e24edbe1790c1b063d1a7b8d11cd6dd389975a50`。`dispatch-source.sha256` 从中选出 27 个本轮实现、依赖、回归与协议文件，便于单独比对。`static-312.log` 记录 Python 3.12.13 的静态检查、协议检查和 27 项摘要比对。`imports.log` 用 Python AST 对照 `sys.stdlib_module_names`，三个新增解析模块和两个 #05 复核模块的绝对导入均来自标准库。

[已实测证实] `sample-repeat.log` 记录同一解释器下两次构造 `dispatch06_samples()` 的 5 个样本逐字节相同。`related-5.log` 和 `related-5-314.log` 的工作区联合测试均通过 345 项，分别用时 24.499 s、21.806 s。`rpc-5.log` 再次通过 98 项，317 次成功调用的三个最大编码长度与前次一致。

**[已实测证实] 最终 `verify.log` 末行是 `ForenDock checks passed`，退出码 0。** 第 5 份快照的 Python 全量 893/893，113.065 s。Rust 离线两组分别为 1/1 和 5/5。Chromium 全流程和项目演示共两套、原生 WebKit 桌面流程均通过。原版脚本的静态检查、协议检查、桌面构建、35 个资源校验和 macOS 原生构建均通过。`static.log` 记录原工作区的 `python3 scripts/check.py`、`python3 scripts/protocol.py --check`、工作区与暂存区差异检查、契约摘要及原目录 80 项复核。已有 Git 差异保留，本轮未提交。

[已实测证实] `drift.log` 对比取样后工作区。27 项本轮文件没有差异，完整清单中另有 11 个文件变化，涉及桌面界面、UI 脚本、HTML、工作表、报告探测和关联测试。`post-snapshot.log` 复测 HTML、工作表、报告识别、交接、检索、Windows 与移动端，81/81，用时 20.084 s。`post-snapshot-typescript.log` 记录 TypeScript 5.9.3 的 `npm run check` 和 `node --check scripts/ui_actions.mjs` 通过。双浏览器实测只对应第 5 份快照。
