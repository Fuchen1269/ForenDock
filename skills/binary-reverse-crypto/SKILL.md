---
name: binary-reverse-crypto
description: 用于离线 PE、ELF、APK 和 DEX 静态结构题，以及公开样例的编码或校验和复算。定位机器类型、导入分组、节表熵和资源版本。
---
# 静态程序画像与复算

只分析已登记文件结构。不开启调试会话、不执行未知样本。以本案的二进制赛道索引或 `fdock_analyze` 查询为起点。

```sh
./fdock analyze search --track binary_program --kind pe
./fdock analyze search --track binary_program --kind section
./fdock analyze search --track binary_program --kind imports
./fdock analyze search --track binary_program --kind elf
./fdock analyze search --track binary_program --kind apk
./fdock analyze search --track binary_program --kind dex
```

1. 按 URI 分组。PE 机器类型取 `architecture`，位宽取 `bits`。区分链接器时间、文件修改时间和实际运行时间。核对版本资源，记录节名、偏移、长度和熵。
2. 把 `imports` 的库与符号同 `api_groups` 交叉核对。高熵、压缩或打包候选均需其他证据佐证。导入某 API 不能证明运行时已调用。
3. ELF 对照机器号、字节序、符号和依赖。APK 先列清单、内嵌文件与签名条目，DEX 再查版本、长度、SHA-1 与 Adler-32 一致性。`partial` 表示仅有局部结果，不能由缺项推出样本不存在相应结构。

校验算法前可用公开输入做自检。CRC64 采用 ECMA-182，以下首条应得 `6c40df5f0b497347`。编码结果应能往返。独立的已知参数校验题优先使用题目给出的短测试向量，记录模式、填充与输入编码，避免将材料写入命令历史。

```sh
./fdock micro crc64 --value 123456789
./fdock micro base64 --value ForenDock
./fdock micro base64 --value Rm9yZW5Eb2Nr --options '{"decode":true}'
```

引用静态实体 ID 和对应文件偏移，结论分开写明可直接读取的字段与需要复核的推断。
