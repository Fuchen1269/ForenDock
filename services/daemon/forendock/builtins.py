"""Local competition tools. Destinations select existing UI operations, never command lines."""
from dataclasses import asdict, dataclass

from .protocol import Fault, page, result


@dataclass(frozen=True)
class Builtin:
    id: str
    category: str
    name: str
    description: str
    view: str
    track: str = ""
    kind: str = ""


CATALOG = (
    Builtin("builtin-hex-magic", "computer_binary", "扇区与文件头",
            "4–64 KiB 原件窗口、魔数比对与派生修复", "analysis", "ai_forensics", "repair"),
    Builtin("builtin-binwalk-lite", "computer_binary", "嵌套结构与切分",
            "签名扫描、字节偏移与有界切分", "scan"),
    Builtin("builtin-codec-hash", "computer_binary", "哈希与 CRC",
            "MD5、SHA-1/256/512、CRC32 与 CRC64-ECMA", "hash"),
    Builtin("builtin-codecs", "computer_binary", "编码转换",
            "Base16/32/58/64/85、Hex、URL、Unicode、ROT13", "codec"),
    Builtin("builtin-clocks", "computer_binary", "时间基准",
            "Unix、FILETIME、WebKit、Cocoa 与 ISO 8601", "time"),
    Builtin("builtin-office-meta", "computer_binary", "办公文档",
            "OOXML 元数据、批注与嵌入媒体，PDF 属性", "analysis", "computer", "office"),
    Builtin("builtin-os", "computer_binary", "操作系统",
            "统信 UOS、麒麟、Windows 痕迹与启动事件", "analysis", "computer", "os"),
    Builtin("builtin-ai-model-inspector", "computer_binary", "本地 AI 模型",
            "GGUF、Safetensors 头和 Ollama 清单", "analysis", "computer", "model"),
    Builtin("builtin-android-parser", "mobile_forensics", "Android ABX",
            "ABX 二进制 XML 转译、应用包与启动时间", "analysis", "mobile", "abx"),
    Builtin("builtin-ios-backup", "mobile_forensics", "iOS 备份还原",
            "Manifest.db 应用域、路径与文件 ID 核对", "analysis", "mobile", "ios_file"),
    Builtin("builtin-harmony-parser", "mobile_forensics", "鸿蒙应用",
            "HAP 模块清单与 ArkData RDB 派生", "analysis", "mobile", "harmony_module"),
    Builtin("builtin-sqlite-recovery", "mobile_forensics", "SQLite 删除残留",
            "自由页和页内未分配区的候选片段", "analysis", "mobile", "residual"),
    Builtin("builtin-sqlite-workbench", "server_database", "SQLite 与资金核算",
            "只读表格、跨库关联汇总与整数分核算", "sql"),
    Builtin("builtin-ops-topology", "server_database", "站点与容器",
            "站点、代理、Docker 端口与服务依赖", "analysis", "server", "web"),
    Builtin("builtin-llm-vectordb", "server_database", "模型服务与向量文档",
            "本地模型服务重构与可核验的随附文档", "analysis", "server", "document"),
    Builtin("builtin-rdbms-domestic", "server_database", "数据库实例",
            "达梦、金仓等配置与 SQL 转储结构", "analysis", "server", "rdbms"),
    Builtin("builtin-pe-elf-cff", "reverse_program", "程序静态画像",
            "PE 节表、导入类别、ELF 依赖及 APK / DEX 结构", "analysis", "binary_program"),
    Builtin("builtin-crypto-recipes", "reverse_program", "已知参数校验",
            "短输入向量，支持 XOR、RC4、AES 与 DES", "vector"),
    Builtin("builtin-volume-detector", "crypto_container", "密封项复核",
            "归档加密标记、LUKS 与 BitLocker 标志或高熵候选", "review"),
    Builtin("builtin-pcap-engine", "network_pcap", "离线流量",
            "时长、协议统计、DNS、TLS 主机名和 HTTP 对象", "analysis", "network_pcap"),
    Builtin("builtin-iov-can-edr", "iov_aigc", "CAN 与 EDR",
            "DBC 解码、VIN 校验、碰撞事件时间线和异常帧复核", "analysis", "iov_can"),
    Builtin("builtin-ai-authenticity", "iov_aigc", "AI 鉴伪与溯源",
            "图像元数据、C2PA 声明、生成指纹与局部网格", "analysis", "ai_forensics"),
    Builtin("builtin-audio-inspector", "iov_aigc", "音频结构",
            "WAV 采样率、时长、能量摘要与附加数据", "analysis", "ai_forensics", "audio"),
    Builtin("builtin-sim-planner", "simulation", "无损仿真方案",
            "QEMU 差分盘与 VMware 独立磁盘的离线预演", "vm"),
)


def catalog(cursor=0, category=None):
    if category and category not in {item.category for item in CATALOG}:
        raise Fault("未知内置工具分类")
    entries = [row for row in CATALOG if category is None or row.category == category]
    return result("内置工具目录", dict(page((asdict(r) for r in entries[cursor:]), cursor), total=len(entries)))
