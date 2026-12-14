---
name: multimodal-answer-gate
description: 需要人工识读本案图片、验证题干格式与时间金额、绑定证据、复核提交或导出答案和 Writeup 时使用。
---
# 人工协查与机评提交

先读题号、赛道、当前状态和已锁定规则。查询已有协查，避免重复占用同一道题。

```sh
./fdock questions list
./fdock human list --state WAITING_HUMAN
./fdock answer list
```

需要人工判断时，使用 `fdock_ask_human`，参数为 `qid`、具体问题 `question`、本案图片 URI 数组 `uris`。每次 1 至 4 张。等价的单图命令如下，示例变量使用本案题号与原图 URI。

```sh
./fdock ask-human "请识读标签，保留大小写" --qid "$VISION_QID" --uri "$IMAGE_URI" --no-wait
```

保存返回的协查 ID。省略 `--no-wait` 可阻塞等待，超时后用 `human get` 查询原 ID。协查处于 `WAITING_HUMAN` 时处理其他题。由人在工作台回复，只有 `RESOLVED` 的实际答复可引用。取消与超时都不能当作识读结果。图像不经 MCP 传输。

1. 读 `rule`。正则对整行匹配，核对大小写、前导零、小数位和空格。题干已锁定的规则不得覆盖。北京时间按输入时区统一复算。哈希位次以题干为准，门禁起点从 0 开始。金额使用同一 URI 的 `sql finance` 凭证。
2. 用 `fdock_answer` 的 `verify` 操作提交 `qid`、`value` 与必要的补充规则。哈希检查提供 `rule.uri`，时差提供 `input` 与 `end`，流水提供 `proof`。`accepted` 只表示满足已声明的门禁，仍要检查题意。
3. 获准交卷时用 `submit` 传入相同题号、答案、证据 URI 和可复算方法 `command`。按实际情况补充原始偏移、行号、表或同源实体 ID。新版本保留旧版。核对已提交题数、所用证据及仍未完成题目。

```sh
./fdock report preview
```

预览按 `next` 翻页。需要交付时按指定格式导出，`json` 用于核对原样值，`csv` 对表格公式做转义，`txt` 为题号与值制表符分隔，`md` 保留解题过程和证据链。把输出路径交给案件负责人。
