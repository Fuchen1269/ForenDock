---
name: network-pcap-ir
description: 用于已有 PCAP 或 PCAPNG 的离线协议统计、首末包耗时、DNS 与 TLS 主机名、HTTP 对象复核及异常流量时间线题。
---
# 流量与对象复核

按捕获文件 URI 限定范围，避免同名前缀把 `.pcap` 与 `.pcapng` 混用。通过 `fdock_analyze` 的 `search` 操作或本案 CLI 分页检索。

```sh
./fdock analyze search --track network_pcap --kind capture
./fdock analyze search --track network_pcap --kind tcp
./fdock analyze search --track network_pcap --kind dns
./fdock analyze search --track network_pcap --kind tls_sni
./fdock analyze search --track network_pcap --kind http_file
./fdock analyze search --track network_pcap --kind traffic_review
```

1. 记录包数、协议分布、无时间包、异常包和分析上限。捕获跨度与单会话耗时分开计算。对照原始 epoch 与 UTC，保持十进制字符串，最后一步按题目精度取整。
2. 将会话方向、首包号、DNS 名称、TLS SNI 和 HTTP 状态按时间对照。核对重复序列和乱序片段，遇到字节冲突或缺口时保留 `incomplete` 标记。多端口活动、重复失败或异常请求只作为需要复核的被动观察，不据此认定行为人或执行结果。
3. 从 `http_file` 记录包号、偏移、方向、MIME、恢复长度、派生 URI 与 SHA-256。重组对象按不可信文件处理，不运行、不外传。未恢复对象时检查是否截断、超出预算或类型不支持。

示例变量 `FIRST_EPOCH` 和 `LAST_EPOCH` 来自同一条 `capture` 的 `first_epoch` 与 `last_epoch`，`CAPTURE_URI` 为对应原件。若题干问捕获跨度，改用 `start_epoch` 与 `end_epoch`。两者在乱序文件中可能不同。遇到无时间戳的首末包，记录缺失情况。

```sh
./fdock gate duration --value "$FIRST_EPOCH" --end "$LAST_EPOCH"
./fdock gate beijing --value "$FIRST_EPOCH"
./fdock focus "$CAPTURE_URI"
```

秒差题的补充规则填入 `input` 与 `end`，转换时区前核对原值是否已包含 UTC 偏移。写明时间精度、所选捕获文件和重组限制。
