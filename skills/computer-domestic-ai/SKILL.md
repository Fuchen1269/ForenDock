---
name: computer-domestic-ai
description: 用于计算机检材中的 Windows、统信 UOS、麒麟、办公文档和本地模型问题。核对开机事件、运维连接、模型清单、原件签名与尾部数据。
---
# 系统痕迹与本地模型

先在本案里定位操作系统、模型和磁盘，按同一来源归组。CLI 与 `fdock_analyze` 的 `search` 操作使用相同的 track、kind、uri 参数。

```sh
./fdock analyze search --track computer --kind os
./fdock analyze search --track computer --kind boot_log
./fdock analyze search --track computer --kind connection
./fdock analyze search --track computer --kind model
./fdock analyze search --track computer --kind model_manifest
./fdock analyze search --track computer --kind disk
```

- UOS 与麒麟先看 `family` 和 `properties`，再用开机日志划定时间段。Windows 的 `shortcut`、`registry` 与文件属性分列。链接指向的目标、快捷方式自身和访问时间要区分。连接配置给出端点，实际使用需另有日志支持。
- GGUF 与 Safetensors 只读头部，记录格式、版本、张量数、架构和 `partial`。比对 Ollama 的 `model_manifest.layers` 与 `ollama.base`。`local_chat` 是对话表统计，模型存在不代表被调用。不要执行 Modelfile 或加载权重。
- 处理文档题时查 `office`、`pdf` 的作者、批注和内嵌文件，再用原件与派生件摘要区分来源。`embedded_signature` 提供候选位置，需核对结构和边界。发现签名损坏时沿 `repair.derived` 查看修复副本。

针对哈希题，把 `DISK_URI` 替换为已核对的检材 URI。下面按题干“前 8 位”演示，其他范围重新计算。

```sh
./fdock gate sha256 --uri "$DISK_URI" --start 0 --length 8
./fdock focus "$DISK_URI" --offset 0
```

答题记录保留题号、原件 SHA-256、取值来源、切片范围及大小写要求。遇到多份同名文件，用完整相对路径和 URI 消歧。
