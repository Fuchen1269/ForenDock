# 证枢工程决策

## M0 · 运行与验收

- macOS arm64 提供 Python 3.12.13，默认 python3 为 3.10。启动器与自检优先选择 python3.12，也允许用 PYTHON 指定 3.12+。后端只用标准库。Node 26.4.0、npm 11.17.0、Rust/Cargo 1.97.1 均已存在。依赖限仓库本地，不触碰系统软件或驱动。
- 从同一份 JSON 生成桌面类型并校验服务端参数。每帧最多 12 KiB，data 最多 4,000 UTF-8 字节，以字节上限保守控制分词开销。图像、Hex 与数据库页只在客户端本机读取。列表根据编码体积分页。详见 [协议](../packages/protocol/README.md)。
- 验收默认允许当前阶段代码未提交，强制 main 单分支、无冲突、无空白错误。提交后使用 ./scripts/verify.sh --clean 再检查工作树。合成检材以临时文件原子替换，只在内容变化时更新。
- 生成器覆盖可解码 JPEG 照片编号、破损 PNG、ABX、SQLite、固定密封 ZIP、服务端归档、分段 HTTP 双格式抓包、APK 结构样本与 MBR。APK 仅模拟静态分析结构。格式参考 [Android BinaryXmlSerializer](https://android.googlesource.com/platform/frameworks/libs/modules-utils/+/refs/heads/main/java/com/android/modules/utils/BinaryXmlSerializer.java) 和 [pcapng 块定义](https://www.ietf.org/archive/id/draft-ietf-opsawg-pcapng-05.html)。
- 密封归档进入人工核查队列。仅记录信封元数据、线索和已获授权的独立明文来源。无口令尝试、凭据采集、认证绕过或重置路径。敏感项仅统计存在性。原计划中涉及这些操作的条目保留未完成标记，并另列可验收范围。
