# 本地控制协议 v1

以 [JSON-RPC 2.0](https://www.jsonrpc.org/specification) 为基础的单请求子集。Unix socket 与回环调试端每帧为一行 UTF-8 JSON，Windows 管道用相同 JSON 和管道消息边界。一次连接一个请求，有 id 时回一个响应。调用者用整数或短字符串 id，对象参数按 `contract.json` 校验，尾缀 `?` 代表可选。应用失败返回 JSON-RPC error，CLI 与 MCP 将其转为四段式错误。

```json
{"jsonrpc":"2.0","id":1,"method":"focus","params":{"uri":"vfs://raw_evidence/a15/ledger.sqlite","offset":4096}}
```

`result` 有 `summary`、`data`、`artifact_path`、`hints` 四个字段。帧最多 12 KiB，data 紧凑 JSON 最多 4,000 UTF-8 字节。列表按 `{items,next}` 分页，next 为空表示结束。禁传扇区、数据库转储、原始图像或文件编码。仅 `vfs.resolve` 将已登记的指针解析为本机只读路径，桌面数据面自行分页。路径按段编码，偏移为零基字节，行号从 1 开始。

事件通过 `events.poll(after,timeout)` 以递增 seq 重放，一个消费者读取不影响其他消费者。事件使用 `{seq,kind,ts,payload}`，时间统一为 UTC ISO 8601。人工识图发出 `ASK_HUMAN_VISION` 后由客户端长轮询 `human.get`，回传一次后进入 RESOLVED。客户端自行决定是否跟随 FOCUS_ARTIFACT。

编辑契约后运行 `python3.12 scripts/protocol.py` 生成 TypeScript。Python 运行时使用相同契约，校验脚本检查漂移。
