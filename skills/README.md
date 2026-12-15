# 本地竞赛技能库

从[开案与分流](case-bootstrap/SKILL.md)开始，在当前案件内选择专项流程，最后用[人工协查与机评提交](multimodal-answer-gate/SKILL.md)复核答案与证据。每份流程都给出检索命令、需要核对的字段和结果边界。

| 专项 | 建议核对的记录 |
| --- | --- |
| [系统痕迹与本地模型](computer-domestic-ai/SKILL.md) | 系统版本、模型头、文件摘要和时间 |
| [三端应用证据](mobile-tri-os/SKILL.md) | 多源消息对账、WAL 历史与残留、未知库映射、ABX、iOS 备份、鸿蒙 RDB、附件与账本 |
| [服务拓扑与资金口径](server-llm-vectordb/SKILL.md) | 端口、依赖、向量库文档与流水凭证 |
| [静态程序画像与复算](binary-reverse-crypto/SKILL.md) | PE 节表、ELF 依赖、APK 与编码校验 |
| [流量与对象复核](network-pcap-ir/SKILL.md) | 包时间、流向、重组对象与偏移 |
| [车辆信号与碰撞时间线](iov-can-edr/SKILL.md) | VIN、DBC 单位、触发点、异常帧与原日志行 |
| [媒体来源与鉴伪](ai-forgery-c2pa/SKILL.md) | C2PA 声明、图像元数据、局部网格和判读限制 |

从项目中心的**竞赛技能库**或**设置中心 → 竞赛技能库**查看技能。命令行用 `./fdock skills list` 查看目录，`./fdock skills get iov-can-edr` 读取正文。返回 `next` 时用相同命令加 `--cursor` 和该数值继续读取。示例中的 URI、题号和偏移取自实际案件查询结果。

在案件中生成宿主配置后，技能会随同案启动命令一起复制到 [Agent 工作目录](../docs/TOOLCHAIN.md)。使用前确认目标案件。执行实例见 [技能集成测试](../tests/test_skills.py)。
