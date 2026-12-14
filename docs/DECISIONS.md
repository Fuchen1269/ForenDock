# 证枢工程决策

## M0 · 运行与验收

- macOS arm64 提供 Python 3.12.13，默认 python3 为 3.10。启动器与自检优先选择 python3.12，也允许用 PYTHON 指定 3.12+。后端只用标准库。Node 26.4.0、npm 11.17.0、Rust/Cargo 1.97.1 均已存在。依赖限仓库本地，不触碰系统软件或驱动。
- 从同一份 JSON 生成桌面类型并校验服务端参数。每帧最多 12 KiB，data 最多 4,000 UTF-8 字节，以字节上限保守控制分词开销。图像、Hex 与数据库页只在客户端本机读取。列表根据编码体积分页。详见 [协议](../packages/protocol/README.md)。
- 验收默认允许当前阶段代码未提交，强制 main 单分支、无冲突、无空白错误。提交后使用 ./scripts/verify.sh --clean 再检查工作树。合成检材以临时文件原子替换，只在内容变化时更新。
- 生成器覆盖可解码 JPEG 照片编号、破损 PNG、ABX、SQLite、固定密封 ZIP、服务端归档、分段 HTTP 双格式抓包、APK 结构样本与 MBR。APK 仅模拟静态分析结构。格式参考 [Android BinaryXmlSerializer](https://android.googlesource.com/platform/frameworks/libs/modules-utils/+/refs/heads/main/java/com/android/modules/utils/BinaryXmlSerializer.java) 和 [pcapng 块定义](https://www.ietf.org/archive/id/draft-ietf-opsawg-pcapng-05.html)。
- 密封归档进入人工核查队列。仅记录信封元数据、线索和已获授权的独立明文来源。无口令尝试、凭据采集、认证绕过或重置路径。敏感项仅统计存在性。原计划中涉及这些操作的条目保留未完成标记，并另列可验收范围。

## M1 · 案件与控制通道

- 每个工作区一个守护进程。工作区内的 SQLite 保存控制状态，事务提交后唤醒事件订阅者。事件保留最近约一万条，游标缺口用 gap 标识，客户端应重新拉取现状。黑板、密封项复核状态与事件在同一事务内更新。
- Unix 使用短路径私有临时目录和 0600 套接字。Windows 使用 AF_PIPE 原始消息，禁止反序列化 Python 对象。调试模式仅监听 IPv4 回环地址上的临时端口。控制端描述文件仅供本案本机客户端读取，每次启动随机生成 auth，请勿分享。32 个并发槽，单次长轮询上限 20 秒。
- raw_evidence 允许直接登记外部文件，无需复制。VFS 只按数据库精确匹配，拒绝符号链接、原件与可写目录重叠、文件身份变化。派生件在独立子目录原子发布，旁存源路径、源摘要及产物摘要。真实案件应放在只读介质，工作区应由当前用户独占。
- 六类 24 个工具和四个宿主共用声明式 Adapter，列出状态仅查 PATH，显式探测使用固定参数和超时。自定义路径只接受匹配的本机可执行文件。仅为只读元数据读取提供受限命令，其余以清单、版本和原生降级说明为主。禁止导入的检材本身充当自定义工具。
- 本机覆盖 Unix 与回环真实 IPC。命名管道仅能在 Windows 上动态验证。沙箱默认禁止 bind，实际 IPC 测试用授权的本地自检执行。

## M2 · 文件识别与媒体

- 魔数覆盖图片、归档、数据库、可执行文件、抓包与镜像。只按可复核的剩余字段修复确定长度的前缀，例如 PNG 还需验证 IHDR CRC。原件以流式读入，修复结果单独登记，不承诺恢复缺失正文。MBR / GPT 默认只扫描前 64 KiB，超窗或分区表 CRC 错误时显式提示。
- ABX 支持类型属性、字符串池、修改版 UTF-8、XML 转义与敏感项遮盖。遇到 DTD、处理指令、注释时省略，输出限 32 MiB。EXIF 支持双端序 IFD 和有理数坐标，未带偏移量的本地时间不自动当作 UTC。

## M2 · 抓包

- PCAP 与 PCAPNG 从本地顺序读取，按最早、最晚时间计算耗时。纳秒整数避开浮点差，记录接口分辨率截断与无时间戳包。保留操作系统与注释的限长摘要。
- 每个文件最多保留 128 个单向 TCP 流、每流前 8 KiB 和 128 段，按序号处理乱序、重复与环绕。仅输出 HTTP 方法、去参数路由、主机、状态码与有限协议动词，保留首包及偏移。存在缺口时停止拼接并标注，未重组 IP 分片或解码 TLS。

## M2 · 归档与服务器

- 归档只读目录与选定成员，绝不将成员路径拼到宿主目录。限制总成员、ZIP 中央目录、解压比、递归深度、配置大小、TAR 扩展头和采样总量。密封项仅统计并进入复核，坏成员不阻断其他样本。
- 服务器字段采用允许列表，保留时区、站点、端口、调度时间、历史命令类别与容器网络。环境变量只计数。APK 从文本或二进制清单读取包名，DEX 和原生库只统计主机与 IP，签名文件登记容器摘要。

## M2 · 金额与门禁

- 依据 [SQLite URI 文档](https://www.sqlite.org/uri.html) 以 mode=ro、immutable=1 打开一致快照。检测到非空 WAL 或回滚日志时拒绝核算，以免漏记交易。仅对静态只读介质使用此模式。
- 只读连接同时启用 query_only、禁用可信模式、限制 SQL 长度与计算时间，以 authorizer 限定读表和函数。控制面只接收小型聚合摘要。金额按分或十进制元文本逐笔解析，拒绝 REAL、空值和多余小数，不自动四舍五入。资金证明保存参数化 SQL、过滤条件、金额口径及源摘要。
- AnswerGate 使用零基切片、明确的时区偏移和十进制时间差。Unix 整数 13、16、19 位分别按毫秒、微秒、纳秒解释，无偏移的 ISO 输入视为 UTC。正则在当前 Python 的隔离子进程中做整串匹配，限时 750 ms，避免异常模式拖住守护进程。

## Phase 1 · v2 多案件、设置与处理核心

- v2 规划在 M2 期间更新，基准见 40c5e58。复用 M0 的协议生成与验收、M1 的独立控制通道、M2 的基础解析、SQL 与 AnswerGate。后续以 Phase 1–6 为验收顺序。普通记录保留可复核的原值与本机原件指针。不会把密钥、密码哈希或认证材料汇入黑板、会话或查询接口。
- ProjectHub 管理注册表与案件服务。每案独立标识、目录、索引库和随机控制凭据，URI 摘要包含案件标识。案内会话不能发起跨项目管理。桌面请求附当前案件编号以拒绝切换期间的过期写入。封存停用服务与句柄，删除移动至回收目录。导出包包含索引和审核记录，不包含原始字节、控制凭据和模型端点。审计摘要链可校验内部连接，未使用外部时间戳或签名。
- 工作区由启动参数指定。全局设置中的项目目录为工作区下的单层子目录，仅作用于新案。案件配置继承全局默认值，重置时仅清除相应层级的覆盖项。端点只保存配置，不主动向模型发请求。
- 每案单一调度器按发现、哈希登记、解析、发布组织依赖。中间两层在有界线程池并行，2N 个在途任务。SHA-256、来源、分析版本与文件身份参与缓存，重新运行前检查派生件。取消保留已经核验的成果，异常中断可重试。自动回流要求连续两轮指纹稳定，排除符号链接与临时扩展名。导入批次结束后流式发布原子清单，实体索引逐件可检索。

## Phase 2 · 工具与仿真

- ToolHub 将原工具清单映射到 v2 的八大领域，宿主单列。工具版本探测只接受固定参数，GUI 在 macOS 上读取包信息。外部程序仅对显式操作生效。GUI 预演不创建副本，交付时校验独立工作副本及原件摘要，回流结果另行登记。可执行样本、办公文档和模拟器只生成隔离投递预览。
- 仿真依据 [QEMU 镜像工具文档](https://www.qemu.org/docs/master/tools/qemu-img.html) 使用明确 backing format 和 qcow2 覆盖盘，启动参数只引用覆盖盘。VMX 使用独立保护副本与非持久写入模式，实际启动前需要转换派生盘。预演锁、快照与回滚只改变控制状态。未安装或启动虚拟机，不触碰系统认证文件。

- 微工具对文件流计算摘要，CRC64 使用 ECMA-182 非反射参数，标准输入 123456789 对应 6c40df5f0b497347。嵌套候选按跨块窗口扫描，派生切片须显式指定偏移与长度。FILETIME、WebKit、Cocoa 与 Unix 时钟采用十进制换算。
- 独立测试向量只接受显式输入的单组短数据和已知参数，不关联原件、黑板、口令、会话或凭据存储，不保存参数。验证依据 [FIPS 197](https://nvlpubs.nist.gov/nistpubs/FIPS/NIST.FIPS.197-upd1.pdf)、[SP 800-38A](https://csrc.nist.gov/pubs/sp/800/38/a/final)、[RFC 6229](https://www.rfc-editor.org/rfc/rfc6229)。实现仅适于还原已知样例，不用于新数据的保密。

## Phase 3 · 赛道原生算子

- 计算机赛道按 [Shell Link 结构](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-shllink/16cb4ca1-9339-4d0c-a68d-bf1d6cc0f943) 处理路径与 FILETIME。文档解析禁用 DTD，仅读取限定大小的元数据和内嵌媒体。GGUF 与 Safetensors 参考 [GGUF 规范](https://github.com/ggml-org/ggml/blob/master/docs/gguf.md) 和 [Safetensors 格式说明](https://github.com/huggingface/safetensors)，只读模型头。Windows 注册表支持导出文本和 hive 基本头，未实现通用 hive 子键遍历。

- 手机赛道支持 Android 版本、包、开机事件、iOS 备份元数据与 SHA-1 文件名映射、鸿蒙包内 JSON5 常用子集及 RDB 派生件。SQLite 页结构按 [SQLite 数据库格式](https://www.sqlite.org/fileformat2.html) 解码。自由页记录、未分配碎片与 WAL 历史帧只作候选，记录来源页与字节偏移，不断言其已删除或已提交。每个样本最多检查 2,048 页与 100 条残留。关联查询允许在 authorizer 启用前由服务端预挂同案最多三个只读 URI，SQL 文本仍禁止自行 ATTACH。

- 服务器赛道的部署配置为静态分析，Compose 支持常见缩进的 services、ports、depends_on、networks 子集，不运行或插值任何配置。[Chroma 文档](https://cookbook.chromadb.dev/core/storage-layout/)对应的 SQLite 文档值可直接提取。FAISS 提供索引头与随附 docstore，Qdrant / Milvus 处理文档导出，未加载 pickle、原生引擎或尝试从向量推断原文。原文 JSONL 的来源通过派生单与行号关联。

- 程序赛道只解析文件结构，参考 [PE 文件格式](https://learn.microsoft.com/en-us/windows/win32/debug/pe-format)。合成 PE 无入口和可执行节，只保留导入名称与测试数据。高熵只是压缩或打包线索，导入类别不能证明运行时行为。大文件按 8 MiB 前缀采样并标记 partial，ELF 解析符号和依赖，DEX 比对校验字段。

- 流量赛道按 [DNS](https://www.rfc-editor.org/rfc/rfc1035.html)、[TLS SNI](https://www.rfc-editor.org/rfc/rfc6066.html) 和 [HTTP/1.1](https://www.rfc-editor.org/rfc/rfc9112.html) 的消息结构做被动离线分析。对象恢复预算每方向 1 MiB、总共 16 MiB，每方向只处理首个边界明确的 HTTP 对象。仅读取支持的图片、PDF 和短文本，不采用远端文件名。重组文件记录首包与文件偏移。多端口活动、重复失败、交互式输出或不透明请求只是复核信号。

- 车联网仅处理已有离线文本。VIN 按 [49 CFR 565.15](https://www.law.cornell.edu/cfr/text/49/565.15) 的校验位规则检查，不能据此认定车辆身份。按 DBC 定义的符号、位序、比例和偏移解析物理量，支持简单多路复用。若有显式碰撞标志，则按日志时间生成前后五秒的抽样状态，完整解码时间线另存 JSONL，溯源单同时记录日志与 DBC 摘要。无对应矩阵时不猜测信号，频率变化等仅作为复核线索。

- AI 鉴伪按 [PNG 规范](https://www.w3.org/TR/png-3/) 读取文本、校验块与压缩上限，按 [C2PA 2.2](https://spec.c2pa.org/specifications/specifications/2.2/specs/C2PA_Specification.html) 读取 JUMBF 层次、CBOR 声明及动作。未验证签名、证书或内容绑定。PNG、BMP 的局部差分与基线 JPEG 的 AC 系数网格仅用于预筛。EXIF 无偏移时单列设备本地时间，不直接认定时间被篡改。
- 七赛道联合回归在一案中核验每条实体的可达性、分页去重、原件摘要与文件身份、派生来源记录及二次导入缓存。样本使用保留地址、无执行入口的二进制结构和静态捕获字节，不包含可用凭据或可执行攻击载荷。

## Phase 4 · 协同与答案

- 每行一道题，可显式给定 Q 编号和赛道标签。哈希位次按中文题干的一基闭区间转换为从 0 起算的偏移，秒差和金额采用 Decimal 四舍五入。导入的格式、算法、时区和精度不能由提交者覆盖。正文不足以确定原始时间时须补充计算参数。无计算规则的题只检查格式，由选手判断语义。
- 每次提交新增不可复写的版本，保留证据摘要、源摘要、工具或步骤、位置、规则和计算凭据。可绑定同源实体。导出前再检查完整派生链文件身份。CSV 转义潜在的表格公式，JSON 与制表符分隔的 TXT 保留答案值。Markdown 按题汇聚协查记录和只读核算参数。
- 协查用持久记录和条件变量，等待均有上限，CLI 可连续短轮询。图片始终传 URI，原件读取留在本机数据面。WAITING_HUMAN 同步至题卡和任务栏，人工确认只生效一次，取消后可重新发起。

- [MCP 生命周期](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle) 与[工具协议](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) 采用 stdio 逐行 JSON-RPC，支持从 2024-11-05 至 2025-11-25 的四个握手版本。命令参数来自同一契约。工具返回四段式文本与结构化结果，等待型请求支持并发与取消。项目管理通过工作区级 CLI，桌面生成的宿主配置绑定本案控制端，不能切案或替人答复。
- 宿主配置参照 [Codex](https://developers.openai.com/codex/mcp/)、[Claude Code](https://code.claude.com/docs/en/mcp)、[OpenCode](https://opencode.ai/docs/mcp-servers/) 和 [Pi](https://github.com/badlogic/pi-mono/blob/main/packages/coding-agent/docs/mcp.md)。仅在案件专属目录生成文件和技能副本，老版本不识别配置时仍可直接使用同案 CLI。启动命令按参数数组传递，未隐式启动模型。案件控制权限不等于宿主进程的操作系统沙箱。
- 先取得项目中心独占锁，再恢复上轮任务及启动回流监听。结束时在服务和在途请求退出后才释放锁，避免第二个进程误改第一进程的任务。

## Phase 5 · 本机桌面

- 当前机器已有 Node、TypeScript、Rust、本机 SQLite、Apple SDK 与 WebKit，缺少 Tauri 2 的本地依赖。独立的 `src-tauri` Rust crate 同时供离线预览和 `src-tauri/host` 内的 Tauri 2 宿主使用。常规验收离线编译并测试共享命令和 macOS 窗口，检查 Tauri 清单、格式与配置。未声称本机已链接 Tauri。宿主采用 [Tauri 命令的二进制响应](https://v2.tauri.app/develop/calling-rust/)，不把大文件序列化为 JSON。
- 工作台通过受控本机地址加载构建产物。仅绑定 127.0.0.1，限定 Host 与 Origin，每次启动使用独立随机令牌，禁用跨域共享、第三方脚本、框架嵌入和缓存。守护进程的授权句柄不进入 WebView。原生窗口使用非持久数据存储，文件选择器仅返回选择路径。浏览器预览地址含会话片段，需按本地权限信息保管。
- 守护进程只核准本案指针、文件身份和数据库投影。桌面进程直接打开文件，按可见窗口只读 seek，读取前后复核身份。只读分页采用 [sqlite3_open_v2](https://www.sqlite.org/c3ref/open.html) 和 [immutable 文件 URI](https://www.sqlite.org/uri.html)，跳过存在活动日志的库。整数字符串化避免 JS 精度损失，长单元格截取 2 KiB，BLOB 只报长度。预览命令传递本地窗口或栅格图的二进制响应，有必要的界面缓冲，不通过守护进程搬运检材。
- 前端是严格 TypeScript 和本地 ES 模块，构建器优先使用显式 TSC、已有的本地 TypeScript 5.9.3 或兼容编译器，不联网解析依赖。构建进入新临时目录，检查本地引用后按文件替换。每次启动复核 dist 文件集合及摘要，可发现中断或混用版本，摘要只用于一致性检查。
- 七页共用每案独立的会话。切案先取消旧请求、轮询和待刷新计时器，再向项目中心切换。赛题草稿按项目与题号分开缓存，关闭跟随后只保留定位提示。右栏 fdock 终端将输入解析为契约校验后的操作，不执行 shell。Agent 配置、协查队列和预演状态独立保存。
- 文件树与全局搜索在首页以外按需查询完整文件索引。文本行定位在 Rust 中分块扫描，支持 UTF-8 与带 BOM 的 UTF-16、LF 和 CRLF，最多扫描 64 MiB，之后使用字节位置。文本右键引用会保留该行实际偏移。未知编码可切换 Hex 核对。
- 启动器管理所启动的子进程，关闭窗口时清理本次会话。离线验收在两个独立的临时工作区中运行已有 Chromium 与原生 WebKit。后者不激活前台窗口，实际连接守护进程、载入演示并检查七个解析入口。前者还覆盖跨案切换、206 文件分页检索、界面缩放、协查及四格式导出。没有对应图形环境时明确报告跳过。
