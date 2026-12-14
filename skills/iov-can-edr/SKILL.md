---
name: iov-can-edr
description: 用于已有车辆检材中的 VIN 与 T-BOX、DBC 信号、ASC 或 candump 日志、EDR 碰撞前后状态和异常帧复核。仅处理离线记录。
---
# 车辆信号与碰撞时间线

将同一车辆的 DBC 与日志在一次导入中登记。分案或不同车型的矩阵不要混用。先核对信号定义，再读物理值。

```sh
./fdock analyze search --track iov_can --kind tbox
./fdock analyze search --track iov_can --kind dbc
./fdock analyze search --track iov_can --kind can_summary
./fdock analyze search --track iov_can --kind edr
./fdock analyze search --track iov_can --kind can_review
```

- T-BOX 核对 VIN 长度、校验位、WMI 以及配置中的服务地址。校验位通过只支持字符串内部一致性，年款代码存在周期性。
- 以 `can_summary.matrix` 确认采用的矩阵。按日志、通道、帧 ID 和时间区间分组，比对 DBC 位序、符号、比例、偏移、单位与复用分支。矩阵缺失或 ID 冲突时只报告原始观察。
- 碰撞题先查 `trigger`。按 `relative_seconds` 排序，零点对齐首次触发帧。逐秒核对车速、制动、转向，缺测留空。对比 `window_frames` 和 `displayed_frames`。前后各五秒内超出 120 帧时，索引保留按时间抽样的观察，更细粒度见 `derived` 指向的 JSONL。
- 对 `can_review.reasons` 逐项与相邻时间、总线负载、帧有效性和采样频率比对。未知 ID、频率突变或跳变只能作为复核信号，不单独推断人为注入。

下面的 `CAN_URI` 和 `CAN_LINE` 来自同一 EDR 实体，行号从 1 开始。

```sh
./fdock focus "$CAN_URI" --line "$CAN_LINE"
```

答题引文保留日志与 DBC 两个来源的摘要、通道、帧 ID、行号、时间基准和物理量单位。
