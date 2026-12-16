# 04　Agent、命令接口与证据流转

> **工作区复核**　3.22 版重跑 S7，命令和两套 MCP 目录、参数校验数量、接口冲突及自由文本题结论与提交版一致。黑板的文本行为有变化，见 [05](05_DATA_MODEL.md#current)。第 5 节的注册行指提交版。

2026-12-15 · `main@7e91e11`。本篇 D 指 `services/daemon/forendock/`，M 指其 `mobile/`，F 指 `apps/desktop/src/`，T 指 `tests/`。[01 矩阵](01_CAPABILITY_MATRIX.md) 的 AG01–23、ANS01–11 覆盖 Agent 与答题，HST01–04、SYS07–08 覆盖宿主与控制面。第 5 节为所有 CLI 参数和调用面，第 6 节为完整 MCP Schema。

**结论**　能把外部宿主接到本案的本地操作接口，读结构化结果、提请人工、做有约束的数值复算、登记证据并导出。有队列和技能说明，但领取、选工具、推进多步调查、判断含义、撰写方法摘要仍靠宿主或人。全流程演示由测试脚本驱动。没有本机自治解题器、持续运行的模型调度器或真实赛事正确率证据。

**本篇导航**　[接入边界](#scope) · [解题链条](#chain) · [协作中断](#tasks) · [实测](#s07) · [完整CLI](#cli) · [全部MCP工具](#mcp)

<a id="scope"></a>

## 1　接入点与操作边界

| 面 | 机制与入口 | 实际覆盖和边界 |
|---|---|---|
| 进程间 RPC | `packages/protocol/contract.json` → `D/protocol.py:8–88` → `D/ipc.py:20–107` → `D/project_hub.py:107–149` → `D/service.py:37–116` | 78 个方法，8 项项目管理、70 项案件服务，22 类事件。每连接一请求，本机 JSON-RPC 2.0。客户端核对请求号，服务检查本地授权、项目与方法、参数类型、长度和数据归属。 |
| 工作区 CLI | `fdock` → `scripts/fdock.py` → `D/cli.py:22–137` → `D/commands.py:53–93` | 24 组 78 种动作，外加帮助与 mcp 子进程。部分操作还要求人工确认、互动终端或专用数据环境。CLI 不自动拉起 daemon。 |
| 案件 CLI | `D/agents.py:90–134` 生成会话目录、绑定本案的启动脚本和说明 | 按方法统计可进 59 项。拒绝全部 project.* 和 11 个管理动作。vm.control 限 agent 角色。导入限本案原件区和回流区，重试不许触发外部工具或案外路径。已有其他路径的已登记节点仍可按本案指针查询。 |
| MCP | `D/mcp.py:15–115,122–195` 从同一 ACTIONS 分组，排除 15 项 | 工作区 23 个工具、63 动作，案件 22 个工具、58 动作。实测通过路由与类型校验分别为 62、57。接口可发现性、参数有效、案件允许和取证操作成功需分别判断。 |
| 桌面命令框 | `F/terminal.ts:21–165` → `agent.command` → `D/agents.py:136–188` → 桌面再次 dispatch | 按规则排除项目管理及 8 动作，可解析 62 项。shlex 仅分词，未交给 shell。只在 URI 形参和列表中替换 `@current`。协查去掉等待选项，归档转独立对话框，命令及输出各保留最多 40 条，失败不回显原命令。切案/关闭中止界面请求，已入库任务另行取消。 |
| 桌面侧栏及面板 | 通用 API → 本地 RPC。图、声、Hex 和数据库行另走桌面数据面 | `focus` 发事件，工作台跟随开关决定跳转。MCP 没有与本地查看器等价的任意字节、无损大图及 SQLite 任意页传输工具。 |

**两种绑定。** `--workspace` 选择工作区或案件目录，默认取 FDOCK_WORKSPACE 或相对目录 workspace。`--project` 供服务器比对当前案件，切案时拒绝旧项目请求，本身不打开案件。以该选项启动 MCP 会收窄目录。实际案件权限取决于连接所用的工作区或案件描述文件以及后端校验。案件桥使用案件目录。工作区 MCP 仍允许列、建、开、改及创建演示项目，归档、删除和打包须从桌面或工作区 CLI 进行。案件入口无项目切换。可写动作还包括备注、任务、题目、移动裁决和模板、报告等，授权只读检材不代表只读案件状态。

### 1.1　宿主和技能

`D/agents.py:16–24,51–134` 的 setup 在本案 `agent_sessions/<host>/` 写本地配置、POSIX 包装器、技能副本及引导文件。返回可复制命令，`F/terminal.ts:7–19` 仅展示。`T/test_agents.py:90–129` 实际解析四种配置，跑生成的命令访问本案，切案后仍绑定原案。没有启动四种宿主去加载配置或执行模型。路径命中与版本见 [03](03_TOOLCHAIN.md)。

| 宿主 | 配置 | 技能目录 | 引导 |
|---|---|---|---|
| codex | `.codex/config.toml`，tool_timeout_sec=300 | `.agents/skills` | AGENTS.md |
| claude-code | `.mcp.json` | `.claude/skills` | CLAUDE.md |
| opencode | `opencode.json` | `.opencode/skills` | AGENTS.md |
| pi | `.pi/mcp.json` | `.pi/skills` | AGENTS.md |

`skills.list/get` 枚举 `skills/*/SKILL.md`，限制真实路径、小写 ID 和每份 65,536 B。九份为 case-bootstrap、mobile-tri-os、computer-domestic-ai、server-llm-vectordb、binary-reverse-crypto、network-pcap-ir、iov-can-edr、ai-forgery-c2pa、multimodal-answer-gate。它们提供文本说明、操作约定和示例，不注册新解析器。`T/test_skills.py:21` 运行示例。未见守护进程向模型端点请求推理、任务自动发往宿主、远程会话同步或全案向量记忆。

<a id="chain"></a>

## 2　收到一道题后，谁执行哪一步

下图中「决策者」可以是获授权的外部宿主，也可以是人或测试脚本。跨步骤控制流归这个调用方。以现成文件的金额题为例，`T/test_demo.py:52–189` 真实跨进程完成了从演示项目、等任务、查数据、人工分支、提交、四格式导出至重新切案核对的八题闭环。该测试直接调用命令和 MCP，未调用模型。`T/test_questions.py:129–284` 验证门禁和来源拒收路径。

```mermaid
sequenceDiagram
    participant H as 人或项目工作台
    participant A as 决策者
    participant C as fdock CLI 或 MCP
    participant D as Hub 与 Service
    participant W as 案件索引及只读证据
    H->>D: 登记案件、导入检材、questions.import
    opt 通过外部宿主协作
        H->>D: agent.setup 与 agent.task
        H->>A: 启动宿主并授权本案
        A->>C: agent.list 与 agent.update RUNNING
    end
    A->>C: questions.list、case.status、job.get
    C->>D: 验证方法、参数与案件权限
    D->>W: 读取题干、规则与处理进度
    W-->>A: 摘要、下一页或证据指针
    A->>C: vfs.list、analysis.search、sql.schema
    C->>D: sql.finance 及状态过滤
    D->>W: 汇总整数分并保存 calculation
    W-->>A: 交易数、净额与 proof
    opt 需要人工看图
        A->>D: human.ask 绑定题号与图片 URI
        D-->>H: 协查事件和待办
        H->>D: human.respond 或 cancel
        D-->>A: human.get 及共享线索
    end
    A->>C: answer.verify 传入规则和 proof
    A->>C: answer.submit 传证据、方法、位置与规则
    C->>D: 重查规则、摘要与提交版本
    D->>W: 追加答案并更新当前题号指针
    A->>D: report.preview 或 report.export
    opt 已领取宿主任务
        A->>D: agent.update 结束状态
    end
```

1. **题意与定位**　`D/questions.py:14–129` 读每行一题，每批 1–64，单题最多 900 B，外层字符串 3,200 B。编号缺省自增，重复同题跳过，异题同号整批回滚。七赛道标签、中文别名或关键词路由，缺省 computer。以模式识别明确规则。题意歧义、选择检材、上下文充分性由人或模型判断。
2. **查证**　先查看导入状态、清单覆盖和警告，再取 vfs、实体详情、时间线或移动来源。查库可用 sql.schema、sql.query、sql.finance。sql.query 是受限的只读查询，不能代替原生分页器。移动带 WAL 数据另走 inventory/messages/history/diff/trace。跨源取舍、译读未知字段和选择有效表、筛选状态、时间单位由调用者负责。没有根据题目主动遍历主机或自动选择最佳解析器的循环。
3. **复算**　`D/gate.py:29–181` 对 MD5、SHA-1/256/512、CRC32/64 等执行摘要和切片，中文第 m 至 n 位换算为从 0 开始、长 n−m+1。大摘要返回作业时须轮询后再算。十进制秒差、UTC+08:00、金额与精度 ROUND_HALF_UP 单独处理。与捕获包绑定时查 capture 的 first_epoch/last_epoch。IPv4 校验独立于正则，完整匹配限制模式 400 B、答案 256 字符、子进程 0.75 秒。字符串金额格式检查无法替代财务凭证。
4. **校验与提交**　verify 仅有 qid、value、rule，需引用文件时 URI 放 rule 内。submit 需顶层 uri、command，重新验证规则，不能覆盖题干约束。`D/questions.py:131–210`、`D/evidence.py:6–99` 核对派生祖先至多 32 节、实体属于该文件、偏移/行一致，以及明确绑定的资金表。command 是调用者填写的摘要，最多 360 B，不会重放。默认定位 offset 0，单独 line 仅验证为正数，table 仅检验类型和名称。实体绑定能增强核验。附属件覆盖 iOS 映射、若干派生对象与 DBC 等特定分支。
5. **版本与交付**　答案摘要 ≤3,550 B，事务比对题目当前答案及过期标记，追加版本，人工待办未结束时禁交。`M/invalidation.py:11–137` 根据实际相关来源、配套文件、运行与裁决版本触发 STALE，旧版本保留。遇新伴随件阻断重算时仍须比对有效输入，见 [S15](05_DATA_MODEL.md#s15)。`D/reports.py:43–182` 预览允许查看历史，导出严格复核索引、来源、特定旁证与已完成协查，但未答题可保留空值。MD 有链路和核算信息，JSON/TXT/CSV 是机评值，CSV 会保护公式前缀。`D/case_package.py:39–97` 另打包案件摘要和历史，复核失败可只保留历史，详见 [05](05_DATA_MODEL.md)。

<a id="tasks"></a>

## 3　协作、调度及中断

| 问题 | 观察到的路径 | 边界 |
|---|---|---|
| 如何发现失败 | `job.list/get`、事件、manifest、warning、inventory 覆盖状态、历史置信层、review.list | job 成功仍可能截断，未知来源也可能未发布移动运行。S2、S3 已实测。没有自动解释所有失败并补跑的策略。 |
| 能否并行安排 | `D/agents.py:190–214` 的 agent.task 按宿主入队，携带题号、URI、位置、实体。QUEUED → RUNNING 或 CANCELLED。RUNNING → SUCCEEDED、FAILED 或 CANCELLED。FAILED 可回 QUEUED | 事务防止重复状态转移。独立于 Engine 的导入任务，未见租约、心跳、按优先级分配、失联自动接管、模型中间推理落盘。任务文本 900 B。 |
| 如何恢复 | engine 已登记非终态任务在重开时按类型处理，job.retry 利用缓存重走，人工协查记录可继续取回 | 停止 CLI 等待、取消 MCP 请求、结束 Agent 任务与取消 engine 作业四者互不等价。没有字节级续跑。 |
| 切换或对比解析 | mobile.template 预览、保存、应用、回滚，mobile.diff/trace，mobile.benchmark 可比较调用者给出的五路集合 | 标准解析器由文件和表规则分派。无任选底层解析器运行同一物件的工具。活动运行切换与任意历史并列比较不同。外部工具的执行、设置和启动不在 MCP 内。 |
| 如何请求人工 | `D/collaboration.py:49–117` 绑定 1–4 张不同、已登记的 JPEG/PNG/BMP/GIF，每张 ≤32 MiB，记录 ≤2,200 B。生成同 ID 的 human 和 job，题目转 WAITING_HUMAN | 问题 640 B，同题同一时刻只容一项，破损头需可预览派生件。桌面或工作区 CLI 的人工答复 ≤480 B，写入首图线索。取消或答复后恢复 OPEN、SUBMITTED 或 STALE。通用文本疑难可用线索、复核及队列，不能无图直接 human.ask。 |
| 如何接收纠正 | 读取 human.get、clue.list、review.list、移动裁决和事件，mobile.decide 显式写版本、原因、目标，支持撤销 | 裁决可由有权 MCP 调用者写入，不能据此推断一定经过真人确认。普通线索只允许增、删、查。 |
| 跨题与待办 | `D/board.py:9–80`、`D/evidence.py:80–99` 的本案共享黑板、复核 pending/reviewed/deferred、agent.list、answer.list | 可重复引用同一节点或实体，每条记录只有单个 qid。需主动搜索，无自动问题依赖图。线索 640 B、标签 48 B，提交版另有模式拒绝，工作区版 5 条合成文本均保留。新增黑板联动使部分写入可能触发后续处理，见 [05 的复测](05_DATA_MODEL.md#current) 与 [02](02_MOBILE_FORENSICS.md)。 |

<a id="s07"></a>

## 4　协议与可重复的边界检查 S7

- `D/mcp.py:10–13,60–115` 声明 2025-11-25、2025-06-18、2025-03-26、2024-11-05，未知版本协商到首项。初始化响应版本 2.0.0。支持 ping、initialize、tools/list、tools/call 和取消通知。未见 resources、prompts 或 sampling 服务。目录按字符串游标分页，描述缺失或不能解析时保守选案件目录。
- `D/protocol.py:23–88` 限帧 12,288 B，序列化参数及返回 data 各 4,000 B，四段结果合计 ≤11,776 B。顶层字符串 ≤3,200 B、字符串数组 ≤8、整数 0 至 2⁵³−1。一般列表最多 50 条，按字节提前分页，长单项需专用切片。移动长项需要拼接并复核状态版本。CLI 返回 `summary / data / artifact_path / hints`，MCP 同时放文本和 structuredContent，外层会重复占用上下文。未见发送函数再对重复后的外层响应作等长检查。模型窗口、费用、截断策略由外部宿主决定，未验证。
- `D/commands.py:63–88` 普通工具 RPC 时限 90 秒，底层 call 默认 30 秒。协查默认等待 240 秒，可设 0–86,400 秒，内部每次 human.get 最多请求 2 秒，服务端单次最多 20 秒。超时保留待办。MCP 对 human.ask/get 和 events.poll 最多并发 6 个等待，其他工具同步执行。取消通知设置等待标记，可能仅抑制返回，未统一取消后台作业。
- **S7 目录与路由。** 临时空项目，核对 handler、契约和 ACTIONS 方法集合相等。逐方法生成相应类型参数，全部可选项和必填项一起交给 cli.parse，78/78 与输入字典一致。用只标明范围的合成描述分别初始化两类 Session。实取 tools/list 均一页，JSON-RPC 回包按 id=1 分别 11,238 和 10,785 B。逐动作用类型相符的必填值做 Session.control 与 validate，未批量执行写入。业务语义和外部运行另看测试。
- **※ 一处已复现的接口冲突。** `D/mcp.py:24–37,99–110` 的动作选择器 action 与 vm.control 的业务 action 同名。生成时枚举被 string 覆盖，调用时选择器被取走。独立 stdio 子进程再次验证，返回 isError 和「请检查参数 action (string)」，未到仿真后端。mobile.decide 与 template 有专用 operation 映射，VM 没有。CLI 可解析这两个不同位置的值。`T/test_agents.py:66–129` 验证真实 stdio 及授权，`T/test_mobile_rpc.py:188–218,237–319` 部分以替身代传输，原套件未发现此冲突。
- **S7 证据语义。** 对无格式规则的合成题，两个互斥候选均获得 accepted。对仅一行的文本，填写不同于内容的答案和第 99 行，可提交并经严格 MD 导出。这说明自由文本核验只检查形式、来源和有限定位，无法保证内容正确。该组总题数 2，另 1 题未交，输出 pending=1。未使用真实题目。
- **S7 两条资金链。** 临时构造约定 696 分、已确认付款 348 分。mobile.ledger 算出应付余额 348 分、状态 computed。把其 proof 用在净额题 answer.verify 得到「记录不存在」。`M/service.py:280–302` 写 mobile_ledger，`D/gate.py:152–165` 查 calculation 中的 finance 凭证，后者另校验表、筛选、来源和伴随库。两种金额含义和凭证域不同，不能据一条链的成功宣称另一条已闭环。

<a id="cli"></a>

## 5　CLI 命令、全部参数、RPC 和调用范围

`fdock [--workspace 目录] [--project 编号] 组 动作 [参数]`。help、-h、--help 查看组或总帮助。`fdock mcp` 进入 stdio。表中 `?` 表可省，`=类型` 是类型注释，实际用 `--名称 值`，bool 用 `--名称` 或 `--no-名称`。字段下划线保留。必填项可按顺序传位置值。offset 兼容十进制及 0x，obj、arr、str[] 用 JSON，ask-human 还可重复传 `--uri`。archive.unlock 另需互动输入已知口令。退出状态 0 正常、1 门禁不通过、2 参数或执行错误、130 中止等待。

别名 analysis→analyze、question→questions、unlock→archive unlock、import/status/manifest/scan/events→case 同名动作。gate、micro、focus、ask-human 可省动作。clue 带参数默认 add，analyze 无参数 stats、带参数 search。有 list 的其他组空参通常取 list。桌面另有 stats、search、timeline、schema、jobs。表内 MCP 组动词取 CLI 第二词，单动作 SIMPLE 四组不传选择器。案件 MCP 一列与工作区同名，破折号为无该入口，※ 见 S7。表内「是」只表示在方法名级允许，其他限制仍有效。

| CLI 组和动词 | CLI 参数 | RPC | D/注册行 | 工作区 MCP 名 | 案件 MCP | 案件 CLI | 桌面终端 |
|---|---|---|---|---|---|---|---|
|`project list`|`--cursor?=int --archived?=bool`|`project.list`|`project_hub:43`|`fdock_project`|—|—|—|
|`project create`|`--name=str --description?=str`|`project.create`|`project_hub:43`|`fdock_project`|—|—|—|
|`project open`|`--id=str`|`project.open`|`project_hub:44`|`fdock_project`|—|—|—|
|`project edit`|`--id=str --name=str --description?=str`|`project.edit`|`project_hub:44`|`fdock_project`|—|—|—|
|`project archive`|`--id=str --restore?=bool`|`project.archive`|`project_hub:45`|`—`|—|—|—|
|`project delete`|`--id=str --confirm=str`|`project.delete`|`project_hub:45`|`—`|—|—|—|
|`project export`|`--id=str`|`project.export`|`project_hub:46`|`—`|—|—|—|
|`project demo`|`—`|`project.demo`|`project_hub:46`|`fdock_project`|—|—|—|
|`case scan`|`—`|`imports.scan`|`service:74`|`fdock_case`|是|是|是|
|`case status`|`—`|`case.status`|`service:93`|`fdock_case`|是|是|是|
|`case import`|`--path=str --wait?=bool`|`case.import`|`service:69`|`fdock_case`|是|是|是|
|`case manifest`|`--uri?=str --cursor?=int`|`manifest.get`|`service:75`|`fdock_case`|是|是|是|
|`case events`|`--after?=int --timeout?=int`|`events.poll`|`service:96`|`fdock_case`|是|是|是|
|`job list`|`--cursor?=int --state?=str`|`job.list`|`service:71`|`fdock_job`|是|是|是|
|`job cancel`|`--id=str`|`job.cancel`|`service:72`|`fdock_job`|是|是|是|
|`job retry`|`--id=str`|`job.retry`|`service:73`|`fdock_job`|是|是|是|
|`job get`|`--id=str`|`job.get`|`service:70`|`fdock_job`|是|是|是|
|`analyze search`|`--track?=str --kind?=str --filter?=str --uri?=str --cursor?=int`|`analysis.search`|`service:77`|`fdock_analyze`|是|是|是|
|`analyze detail`|`--id=str --cursor?=int`|`analysis.detail`|`service:78`|`fdock_analyze`|是|是|是|
|`analyze stats`|`—`|`analysis.stats`|`service:76`|`fdock_analyze`|是|是|是|
|`analyze timeline`|`--track?=str --uri?=str --filter?=str --since?=str --until?=str --cursor?=int`|`analysis.timeline`|`service:79`|`fdock_analyze`|是|是|是|
|`vfs list`|`--cursor?=int --filter?=str --area?=str --kinds?=str[]`|`vfs.list`|`service:94`|`fdock_vfs`|是|是|是|
|`vfs resolve`|`--uri=str`|`vfs.resolve`|`service:95`|`fdock_vfs`|是|是|是|
|`tools native`|`--cursor?=int --category?=str`|`tools.native`|`service:62`|`fdock_tools`|是|是|是|
|`tools launch`|`--id=str --uri=str --execute?=bool --prepare?=bool --background?=bool`|`tools.launch`|`service:65`|`—`|—|—|—|
|`tools run`|`--id=str --uri=str --background?=bool`|`tools.run`|`service:64`|`—`|—|—|—|
|`tools all`|`--scope?=str`|`tools.all`|`service:63`|`—`|—|—|是|
|`tools list`|`--cursor?=int --category?=str --scope?=str`|`tools.list`|`service:97`|`fdock_tools`|是|是|是|
|`tools probe`|`--id=str --scope?=str`|`tools.probe`|`service:98`|`—`|—|—|是|
|`tools set_path`|`--id=str --path=str --scope?=str`|`tools.set_path`|`service:99`|`—`|—|—|—|
|`settings get`|`--scope?=str`|`settings.get`|`service:66`|`fdock_settings`|是|是|是|
|`settings update`|`--patch=obj --scope?=str`|`settings.update`|`service:67`|`—`|—|—|—|
|`settings reset`|`--scope?=str`|`settings.reset`|`service:68`|`—`|—|—|—|
|`micro run`|`--op=str --value?=str --uri?=str --options?=obj --background?=bool`|`micro.run`|`service:57`|`fdock_micro`|是|是|是|
|`sql schema`|`--uri=str --table?=str --cursor?=int`|`sql.schema`|`service:89`|`fdock_sql`|是|是|是|
|`sql query`|`--uri=str --sql=str --params?=arr --attachments?=obj`|`sql.query`|`service:90`|`fdock_sql`|是|是|是|
|`sql finance`|`--uri=str --table=str --column=str --status?=str --unit?=str`|`sql.finance`|`service:91`|`fdock_sql`|是|是|是|
|`focus open`|`--uri=str --offset?=int --line?=int --table?=str`|`focus`|`service:56`|`fdock_focus`|是|是|是|
|`clue add`|`--text=str --uri?=str --tag?=str --qid?=str --offset?=int --line?=int --table?=str --entity?=str`|`clue.add`|`service:100`|`fdock_clue`|是|是|是|
|`clue list`|`--cursor?=int --filter?=str --qid?=str`|`clue.list`|`service:101`|`fdock_clue`|是|是|是|
|`clue delete`|`--id=str`|`clue.delete`|`service:102`|`fdock_clue`|是|是|是|
|`review list`|`--cursor?=int`|`review.list`|`service:103`|`fdock_review`|是|是|是|
|`review update`|`--id=str --status=str --note?=str`|`review.update`|`service:106`|`fdock_review`|是|是|是|
|`archive unlock`|`--uri=str --wait?=bool`|`archive.unlock`|`service:104`|`—`|—|—|是|
|`disk extract`|`--uri=str --offset=int --wait?=bool`|`disk.extract`|`service:105`|`fdock_disk`|是|是|是|
|`ask-human ask`|`--question=str --uris=str[] --qid?=str --wait?=bool --timeout?=int`|`human.ask`|`service:51`|`fdock_ask_human`|是|是|是|
|`human get`|`--id=str --timeout?=int`|`human.get`|`service:52`|`fdock_human`|是|是|是|
|`human list`|`--cursor?=int --state?=str`|`human.list`|`service:53`|`fdock_human`|是|是|是|
|`human cancel`|`--id=str`|`human.cancel`|`service:55`|`—`|—|—|—|
|`human respond`|`--id=str --text=str`|`human.respond`|`service:54`|`—`|—|—|—|
|`mobile inventory`|`--cursor?=int --platform?=str --app_family?=str --user_space?=str`|`mobile.inventory`|`service:80`|`fdock_mobile`|是|是|是|
|`mobile messages`|`--app_family?=str --user_space?=str --chat_id?=str --msg_id?=str --sender?=str --text?=str --source_role?=str --view?=str --include_history?=bool --attachment_sha256?=str --since?=str --until?=str --cursor?=int`|`mobile.messages`|`service:81`|`fdock_mobile`|是|是|是|
|`mobile history`|`--uri?=str --table?=str --tier?=str --cursor?=int`|`mobile.history`|`service:82`|`fdock_mobile`|是|是|是|
|`mobile diff`|`--left_uri?=str --right_uri?=str --app_family?=str --user_space?=str --chat_id?=str --status?=str --include_history?=bool --cursor?=int`|`mobile.diff`|`service:83`|`fdock_mobile`|是|是|是|
|`mobile trace`|`--obs_id?=str --field?=str --attachment_sha256?=str --chat_id?=str --msg_id?=str --cursor?=int`|`mobile.trace`|`service:84`|`fdock_mobile`|是|是|是|
|`mobile decide`|`--target_id=str --action=str --reason=str --expected_version=int --source_uri?=str --value?=str --mapping?=obj --note?=str`|`mobile.decide`|`service:85`|`fdock_mobile`|是|是|是|
|`mobile template`|`--action=str --uri?=str --name?=str --rule?=obj --rollback_version?=int --expected_version?=int --cursor?=int`|`mobile.template`|`service:86`|`fdock_mobile`|是|是|是|
|`mobile ledger`|`--entries=arr --unit?=str --project?=str --cursor?=int`|`mobile.ledger`|`service:87`|`fdock_mobile`|是|是|是|
|`mobile benchmark`|`--dataset?=str --truth?=obj --tool_a?=obj --tool_b?=obj --native_n?=obj --fused_f?=obj --provenance?=obj --disputed_keys?=arr --recovery?=obj --gap_counts?=obj --cursor?=int`|`mobile.benchmark`|`service:88`|`fdock_mobile`|是|是|是|
|`questions import`|`--text=str --track?=str`|`questions.import`|`service:45`|`fdock_questions`|是|是|是|
|`questions list`|`--cursor?=int --state?=str --track?=str`|`questions.list`|`service:44`|`fdock_questions`|是|是|是|
|`gate compute`|`--kind=str --uri?=str --value?=str --end?=str --start?=int --length?=int --uppercase?=bool`|`gate.compute`|`service:92`|`fdock_gate`|是|是|是|
|`answer verify`|`--qid=str --value=str --rule?=obj`|`answer.verify`|`service:46`|`fdock_answer`|是|是|是|
|`answer submit`|`--qid=str --value=str --uri=str --command=str --offset?=int --line?=int --rule?=obj --table?=str --entity?=str`|`answer.submit`|`service:47`|`fdock_answer`|是|是|是|
|`answer list`|`--cursor?=int --qid?=str --current?=bool`|`answer.list`|`service:48`|`fdock_answer`|是|是|是|
|`agent command`|`--text=str --current?=str`|`agent.command`|`service:39`|`—`|—|是|—|
|`agent setup`|`--host=str`|`agent.setup`|`service:40`|`—`|—|—|是|
|`agent task`|`--host=str --text=str --uri?=str --qid?=str --offset?=int --line?=int --table?=str --entity?=str`|`agent.task`|`service:41`|`fdock_agent`|是|是|是|
|`agent list`|`--cursor?=int --host?=str --qid?=str`|`agent.list`|`service:42`|`fdock_agent`|是|是|是|
|`agent update`|`--id=str --state=str`|`agent.update`|`service:43`|`fdock_agent`|是|是|是|
|`skills list`|`--cursor?=int`|`skills.list`|`service:37`|`fdock_skills`|是|是|是|
|`skills get`|`--id=str --cursor?=int`|`skills.get`|`service:38`|`fdock_skills`|是|是|是|
|`vm detail`|`--node=str`|`vm.detail`|`service:58`|`fdock_vm`|是|是|是|
|`vm plan`|`--uri=str --node=str --network?=str`|`vm.plan`|`service:59`|`fdock_vm`|是|是|是|
|`vm list`|`--cursor?=int`|`vm.list`|`service:60`|`fdock_vm`|是|是|是|
|`vm control`|`--node=str --action=str --actor=str --name?=str`|`vm.control`|`service:61`|`fdock_vm ※`|※|是|是|
|`report preview`|`--cursor?=int`|`report.preview`|`service:49`|`fdock_report`|是|是|是|
|`report export`|`--format=str`|`report.export`|`service:50`|`fdock_report`|是|是|是|

<a id="mcp"></a>

## 6　MCP 全部 Tool Schema

以下 JSON 按 S7 对工作区 tools/list 的真实结果输出，保留描述、required、enum、properties 等全部属性。案件范围逐项比较与删除首个 fdock_project 后的数组完全相同。多动作合并 Schema 的 required 不能精确表达分支必填及互斥项，方法级参数见第 5 节和契约。mobile 组中 CLI 业务参数 action 对应 MCP 的 operation。
```json
[
  {"name":"fdock_project","description":"项目管理，案件会话不可切换项目 · create(name) · open(id) · edit(id,name)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["list","create","open","edit","demo"]},"cursor":{"type":"integer","minimum":0},"archived":{"type":"boolean"},"name":{"type":"string"},"description":{"type":"string"},"id":{"type":"string"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_case","description":"案件状态、检材导入、清单、回流及事件轮询 · import(path)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["scan","status","import","manifest","events"]},"path":{"type":"string"},"wait":{"type":"boolean"},"uri":{"type":"string"},"cursor":{"type":"integer","minimum":0},"after":{"type":"integer","minimum":0},"timeout":{"type":"integer","minimum":0}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_job","description":"查看导入进度、取消或重试 · cancel(id) · retry(id) · get(id)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["list","cancel","retry","get"]},"cursor":{"type":"integer","minimum":0},"state":{"type":"string"},"id":{"type":"string"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_analyze","description":"赛道统计、实体检索和时间线。timeline 的 since 和 until 均含端点，使用 Unix 或带时区的 ISO 时间 · detail(id)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["search","detail","stats","timeline"]},"track":{"type":"string"},"kind":{"type":"string"},"filter":{"type":"string"},"uri":{"type":"string"},"cursor":{"type":"integer","minimum":0},"id":{"type":"string"},"since":{"type":"string"},"until":{"type":"string"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_vfs","description":"只读文件索引及本案指针 · resolve(uri)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["list","resolve"]},"cursor":{"type":"integer","minimum":0},"filter":{"type":"string"},"area":{"type":"string"},"kinds":{"type":"array","items":{"type":"string"}},"uri":{"type":"string"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_tools","description":"工具目录及可用性","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["native","list"]},"cursor":{"type":"integer","minimum":0},"category":{"type":"string"},"scope":{"type":"string"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_settings","description":"全局与本案设置","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["get"]},"scope":{"type":"string"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_micro","description":"编码、时钟、摘要与嵌套结构。background 强制后台复算文件摘要，返回 job 时用 job.get 查看 · run(op)","inputSchema":{"type":"object","properties":{"op":{"type":"string"},"value":{"type":"string"},"uri":{"type":"string"},"options":{"type":"object"},"background":{"type":"boolean"}},"additionalProperties":false,"required":["op"]}},
  {"name":"fdock_sql","description":"同案只读 SELECT 汇总或按整数分核算资金 · schema(uri) · query(uri,sql) · finance(uri,table,column)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["schema","query","finance"]},"uri":{"type":"string"},"table":{"type":"string"},"cursor":{"type":"integer","minimum":0},"sql":{"type":"string"},"params":{"type":"array"},"attachments":{"type":"object"},"column":{"type":"string"},"status":{"type":"string"},"unit":{"type":"string"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_focus","description":"向桌面发送文件定位，offset 从 0 开始，line 从 1 开始 · open(uri)","inputSchema":{"type":"object","properties":{"uri":{"type":"string"},"offset":{"type":"integer","minimum":0},"line":{"type":"integer","minimum":0},"table":{"type":"string"}},"additionalProperties":false,"required":["uri"]}},
  {"name":"fdock_clue","description":"钉入、检索普通线索及其来源 · add(text) · delete(id)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["add","list","delete"]},"text":{"type":"string"},"uri":{"type":"string"},"tag":{"type":"string"},"qid":{"type":"string"},"offset":{"type":"integer","minimum":0},"line":{"type":"integer","minimum":0},"table":{"type":"string"},"entity":{"type":"string"},"cursor":{"type":"integer","minimum":0},"filter":{"type":"string"},"id":{"type":"string"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_review","description":"查看或标记人工复核项 · update(id,status)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["list","update"]},"cursor":{"type":"integer","minimum":0},"id":{"type":"string"},"status":{"type":"string"},"note":{"type":"string"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_disk","description":"按本案 FAT 目录项的字节偏移提取成员并索引 · extract(uri,offset)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["extract"]},"uri":{"type":"string"},"offset":{"type":"integer","minimum":0},"wait":{"type":"boolean"}},"additionalProperties":false,"required":["action","uri","offset"]}},
  {"name":"fdock_ask_human","description":"以本案图片 URI 发起人工协查，wait 默认真，timeout 单位秒 · ask(question,uris)","inputSchema":{"type":"object","properties":{"question":{"type":"string"},"uris":{"type":"array","items":{"type":"string"}},"qid":{"type":"string"},"wait":{"type":"boolean"},"timeout":{"type":"integer","minimum":0}},"additionalProperties":false,"required":["question","uris"]}},
  {"name":"fdock_human","description":"查看人工协查及结果 · get(id)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["get","list"]},"id":{"type":"string"},"timeout":{"type":"integer","minimum":0},"cursor":{"type":"integer","minimum":0},"state":{"type":"string"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_mobile","description":"移动来源覆盖、消息检索、WAL 历史、多源对账、溯源、裁决、模板、资金精算与五路评测 · decide(target_id,reason,expected_version,operation) · template(operation) · ledger(entries) · template 的 save、apply、rollback 操作须带 expected_version","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["inventory","messages","history","diff","trace","decide","template","ledger","benchmark"]},"cursor":{"type":"integer","minimum":0},"platform":{"type":"string"},"app_family":{"type":"string"},"user_space":{"type":"string"},"chat_id":{"type":"string"},"msg_id":{"type":"string"},"sender":{"type":"string"},"text":{"type":"string"},"source_role":{"type":"string"},"view":{"type":"string"},"include_history":{"type":"boolean"},"attachment_sha256":{"type":"string"},"since":{"type":"string"},"until":{"type":"string"},"uri":{"type":"string"},"table":{"type":"string"},"tier":{"type":"string"},"left_uri":{"type":"string"},"right_uri":{"type":"string"},"status":{"type":"string"},"obs_id":{"type":"string"},"field":{"type":"string"},"target_id":{"type":"string"},"reason":{"type":"string"},"expected_version":{"type":"integer","minimum":0},"source_uri":{"type":"string"},"value":{"type":"string"},"mapping":{"type":"object"},"note":{"type":"string"},"operation":{"type":"string"},"name":{"type":"string"},"rule":{"type":"object"},"rollback_version":{"type":"integer","minimum":0},"entries":{"type":"array"},"unit":{"type":"string"},"project":{"type":"string"},"dataset":{"type":"string"},"truth":{"type":"object"},"tool_a":{"type":"object"},"tool_b":{"type":"object"},"native_n":{"type":"object"},"fused_f":{"type":"object"},"provenance":{"type":"object"},"disputed_keys":{"type":"array"},"recovery":{"type":"object"},"gap_counts":{"type":"object"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_questions","description":"导入或按赛道筛选赛题，每行一题 · import(text)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["import","list"]},"text":{"type":"string"},"track":{"type":"string"},"cursor":{"type":"integer","minimum":0},"state":{"type":"string"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_gate","description":"复算哈希、北京时间、秒差与金额 · compute(kind)","inputSchema":{"type":"object","properties":{"kind":{"type":"string"},"uri":{"type":"string"},"value":{"type":"string"},"end":{"type":"string"},"start":{"type":"integer","minimum":0},"length":{"type":"integer","minimum":0},"uppercase":{"type":"boolean"}},"additionalProperties":false,"required":["kind"]}},
  {"name":"fdock_answer","description":"验证或提交答案，规则来自题干，提交时提供来源与方法 · verify(qid,value) · submit(qid,value,uri,command)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["verify","submit","list"]},"qid":{"type":"string"},"value":{"type":"string"},"rule":{"type":"object"},"uri":{"type":"string"},"command":{"type":"string"},"offset":{"type":"integer","minimum":0},"line":{"type":"integer","minimum":0},"table":{"type":"string"},"entity":{"type":"string"},"cursor":{"type":"integer","minimum":0},"current":{"type":"boolean"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_agent","description":"按宿主读取协同队列、领取或完成任务 · task(host,text) · update(id,state)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["task","list","update"]},"host":{"type":"string"},"text":{"type":"string"},"uri":{"type":"string"},"qid":{"type":"string"},"offset":{"type":"integer","minimum":0},"line":{"type":"integer","minimum":0},"table":{"type":"string"},"entity":{"type":"string"},"cursor":{"type":"integer","minimum":0},"id":{"type":"string"},"state":{"type":"string"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_skills","description":"浏览本地竞赛技能 · get(id)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["list","get"]},"cursor":{"type":"integer","minimum":0},"id":{"type":"string"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_vm","description":"差分仿真预演与互斥控制 · detail(node) · plan(uri,node) · control(node,action,actor)","inputSchema":{"type":"object","properties":{"action":{"type":"string"},"node":{"type":"string"},"uri":{"type":"string"},"network":{"type":"string"},"cursor":{"type":"integer","minimum":0},"actor":{"type":"string"},"name":{"type":"string"}},"additionalProperties":false,"required":["action"]}},
  {"name":"fdock_report","description":"分页查看解题记录，导出 md、csv、txt 或 json · export(format)","inputSchema":{"type":"object","properties":{"action":{"type":"string","enum":["preview","export"]},"cursor":{"type":"integer","minimum":0},"format":{"type":"string"}},"additionalProperties":false,"required":["action"]}}
]
```
