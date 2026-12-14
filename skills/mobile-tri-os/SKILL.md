---
name: mobile-tri-os
description: 用于 Android ABX、iOS 备份映射、鸿蒙 HAP 与 ArkData 或 SQLite 删除残留题。还原应用路径并区分在用记录与候选片段。
---
# 三端应用证据

在当前案件执行专项查询，按 `data.next` 继续翻页。遇到多个同名库，先把应用域和原始目录对齐。

```sh
./fdock analyze search --track mobile --kind abx
./fdock analyze search --track mobile --kind ios_file
./fdock analyze search --track mobile --kind harmony_module
./fdock analyze search --track mobile --kind arkdata
./fdock analyze search --track mobile --kind sqlite_pages
./fdock analyze search --track mobile --kind residual
```

1. Android 读 `android_build`、`android_boot` 和 `android_package`。ABX 按 `data.derived` 打开转译后的 XML，核对节点名、类型、转义和原始 ABX 摘要。网络地址可用 `addresses` 定位，须回到对应元素确认语义。遇到受保护字段，仅记录来源位置。
2. iOS 用 `domain` 和 `path` 还原逻辑路径，区分清单记录、`name_verified` 校验结果与 `mapped_uri` 所指的实际文件。未找到哈希文件时说明缺件，不能仅凭清单认定内容。
3. 鸿蒙先从 `harmony_module` 确认模块，再按 `arkdata.member` 与 `derived` 进入 RDB。查应用沙箱的 `harmony_preferences` 与表结构。HAP 与其内嵌数据库分别保留来源。
4. 自由页与页内未分配区只给出删除候选。对照页号、区域、物理偏移、rowid 和字段序列，结合其他表或时间线复核。采样不完整、碎片复用或有活动 WAL 时说明局限，必要时使用独立一致性快照。

以下变量分别指本案 XML 派生 URI 和已登记 SQLite 文件 URI。先确认可用表再做只读汇总。

```sh
./fdock focus "$XML_URI" --line 2
./fdock sql schema "$CHAT_URI"
```

提交时用源实体或派生文件行号定位，避免把转译后的行号误填成 ABX 二进制偏移。
