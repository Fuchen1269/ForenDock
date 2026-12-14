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
