# 微缩检材

运行 `python3.12 scripts/gen_fixtures.py` 向 `sample/` 生成七赛道样本，并写入同级 `expected.json`。清单记录每个文件的 SHA-256，以及 A17、101.25、2.75 等预期结果。生成物不入库，所有地址、人物、金额、设备与地点均为测试数据。

重复生成保留未改变文件的时间和身份，遇到手动修改或链接会报错并保留现场。演示按钮按清单核验并导入，清单外的文件不会随演示入库。完整验收还会直接对样本目录做普通目录导入，请勿在此存放其他文件或真实检材。

## 新增核对点

当前清单包含 78 个文件。以下数据均可离线重建，测试只在临时案件中登记与派生。

| 合成样本 | 确定性断言 |
| --- | --- |
| `metrics.sqlite`、`settings.abx` | 普通字段名、引号、中文长文本、换行及原值。`session_stats.token_count` 为 900。 |
| `server.tar` 与配置样本 | 站点与命令行号、重复设置、环境变量占位符、Docker 映射。路径和指令按字符串处理。 |
| `sealed.zip` | 生成器内的 `DEMO_ZIP_PASSWORD` 仅用于该合成样本。导入时只登记待复核项。手动输入后核对 `ledger.csv`、原始摘要、派生摘要与 101.25 的净额。 |
| `computer/volumes/campus.raw` | 跨两个不相邻区段的中文长文件名 CSV，24 条记录合计 3000 分。另在临时目录构造 FAT12 跨读取边界的簇号、GPT、扩展分区和损坏簇链。 |
| `computer/Windows/` | 主机名 `FD-LAB-17`、时区 Bias 为 -480 分钟、版本 23H2、RID 1001，EVTX 中 6005 和 6006 的记录号为 11、12，相差一个 FILETIME 刻度。 |
| `vehicle/zvector/trace.blf` | 混合普通与 zlib 容器。碰撞触发在 6.123456789 秒，13 帧中有 11 帧在闭区间内。 |
| `media/bands.wav` | 8000 Hz 双声道，4 秒，数据起点 4150。前后两段各 2 秒，左右声道依次为 1000/500 Hz 和 2000/1500 Hz。 |

样本入口见 [gen_fixtures.py](../../scripts/gen_fixtures.py)。完整验收包含 Chromium 工作台交互和 macOS 打包启动核对，操作步骤见 [README](../../README.md#用演示案件核验解析结果)。
