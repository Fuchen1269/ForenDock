# 本地控制协议 v2

以 [JSON-RPC 2.0](https://www.jsonrpc.org/specification) 为基础的单请求子集。Unix socket 与回环调试端每帧为一行 UTF-8 JSON，Windows 管道用相同 JSON 和管道消息边界。一次连接一个请求，有 id 时回一个响应。调用者用整数或短字符串 id，对象参数按 `contract.json` 校验，尾缀 `?` 代表可选。应用失败返回 JSON-RPC error，CLI 与 MCP 将其转为四段式错误。

```json
{"jsonrpc":"2.0","id":1,"method":"focus","params":{"uri":"vfs://raw_evidence/a15/ledger.sqlite","offset":4096}}
```

`result` 有 `summary`、`data`、`artifact_path`、`hints` 四个字段。帧最多 12 KiB，data 紧凑 JSON 最多 4,000 UTF-8 字节。列表按 `{items,next}` 分页，next 为空表示结束。禁传扇区、数据库转储、原始图像或文件编码。仅 `vfs.resolve` 将已登记的指针解析为本机只读路径，桌面数据面自行分页。路径按段编码，偏移为零基字节，行号从 1 开始。

事件通过 `events.poll(after,timeout)` 以递增 seq 重放，一个消费者读取不影响其他消费者。事件使用 `{seq,kind,ts,payload}`，时间统一为 UTC ISO 8601。人工识图发出 `ASK_HUMAN_VISION` 后由客户端长轮询 `human.get`，回传一次后进入 RESOLVED。客户端自行决定是否跟随 FOCUS_ARTIFACT。

编辑契约后运行 `python3.12 scripts/protocol.py` 生成 TypeScript。Python 运行时使用相同契约，校验脚本检查漂移。

v2 由项目中心路由。请求顶层 auth 来自本地描述文件，桌面并发请求可另带 project 校验当前案件，切换后过期请求会失败。项目级凭据只允许操作绑定案件，不能切案、代答人工问题、修改全局配置或启动外部工具。案件目录与项目根目录的描述文件生命周期不同。上例仅示意方法字段，实际由客户端自动封装鉴权。

处理任务按 discover → fingerprint → analyze → publish 推进。JOB_PROGRESS 含任务 id、状态、阶段、百分比与计数，job.get 提供阶段耗时。长任务通过 job.list 和 job.get 查询，case.import 的 wait 最多等待 20 秒。`analysis.search` 返回可定位的赛道实体。`partial` 可表示采样、格式解析或响应大小受限。若 `data.detail_paged=true`，使用 `analysis.detail(id,cursor)` 读取完整的索引记录。游标从 0 开始，`total` 与 `next` 按 Unicode 字符计数。按页拼接 `text` 后再解析 JSON。每页都要复核本案来源，切案或来源过期后丢弃未拼完的结果。

`disk.extract(uri,offset,wait)` 的 `offset` 是当前镜像内已索引的 FAT 文件目录项字节偏移，来自 `disk_entry` 实体。服务重新遍历并校验相应条目，拒绝目录和未登记的偏移。`archive.unlock` 限本地交互客户端选定一个 ZIP 并提供一次已知口令，MCP 与案件级 Agent 不可调用。两种任务成功后返回成员与分析进度，可按任务 ID 查询。口令不随任务保存，解压任务无法直接重试。

右栏 `agent.command` 解析 `text`，可携带 `current` 供 URI 参数 `@current` 使用。返回的类型化操作由当前桌面会话发起。解压命令会单独提示输入。命令文本不交给系统 shell。

vfs.list 可选 kinds 数组至多八个格式标识，检索只返回当前版本。JOB_PROGRESS 的 stages 为已完成阶段的毫秒数，dependencies 记录关联文件数，related 记录补查文件数，layers 为并行批次。普通 human.list 先列待办，再列历史，human.ask 传 1 至 4 个不同的本案图片 URI，第一个是主图，image_sha256 按相同顺序给出摘要。

tools.run 与 tools.launch 可选 background。对大文件自动返回 {queued,job}，预览仍直接返回。轮询 job.get，完成后 artifact_path 指向已生成的交接文件或派生报告，output_uri 可用于定位报告。`tools.launch` 默认预览，`prepare=true` 生成独立工作副本和交接清单，`execute=true` 需要显式绑定可用路径，受[工具策略](../../docs/TOOLCHAIN.md)限制。

clue.add 与 agent.task 支持可选 qid、uri、offset、line、table、entity。除题号外的位置参数需要 URI，实体须与原件、偏移及行号匹配。非空位置返回在 location 对象内，证据摘要单列 sha256。clue.list 和 agent.list 可用 qid 筛选。

`analysis.timeline` 支持 `track`、`filter`、`uri`、`since`、`until` 和 `cursor`。范围包含端点，接受带时区的 ISO 8601 或 Unix 时间戳。按 `(秒, 纳秒, id, data.field)` 排序，`id` 为原始解析实体标识，`data.raw`、`utc`、`local`、`zone`、`epoch` 分别给出原字段值、UTC、案件时间、当前显示时区和 Unix 秒。一个实体可以包含多个事件。

`micro.run` 在使用文件哈希时支持 `background=true` 强制后台复算。无缓存的大文件摘要由 `micro.run` 和 `gate.compute` 自动排队，返回 `queued=true`、`job` 和来源。`job.get` 用 `processed_bytes/bytes` 表示读取进度，成功时的 `value` 为完整小写摘要。需要大小写或切片时按相同参数再次调用 `gate.compute`。尚无复算结果时 `answer.verify` 和 `answer.submit` 返回 `accepted=false` 及 `job`，不会提交草稿。

`answer.submit` 在关联特定解析实体时可返回 `related`，元素包含 `role`、`uri` 和 `sha256`。对应的 DBC 矩阵、iOS 映射文件或派生对象也参与导出复核。

`answer.list` 默认保留完整版本历史，`current=true` 按各题当前提交 ID 过滤后再分页，可与 `qid` 同时使用。证据链视图使用当前提交，历次提交按时间倒序独立翻页。

`project.export` 返回 `id`、`generated` 和 `reports`。若 `reports=true`，索引包按当前提交生成 `answers.csv`、`answers.txt`、`answers.json` 和 `writeup.md`，`total`、`pending` 分别为总题数和未答数。若为假，`reason` 和包内 `report_status.json` 说明无赛题或需复核。`answer.json` 始终代表版本历史。`SHA256SUMS` 覆盖除自身外的全部文件。
