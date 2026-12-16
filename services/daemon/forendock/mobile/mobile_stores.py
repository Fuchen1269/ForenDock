"""Read registered Realm/IndexedDB structures and package-scoped activity, never IM messages."""
from __future__ import annotations

import codecs
import io
import struct
from pathlib import PurePosixPath

from ..native import kvstore
from ..native.members import verified_stream
from .activity import artifact, point
from .context import SUPERAPP_PACKAGES

READ_LIMIT = 8 * 1024**2
NODE_LIMIT = 2048
ENTRY_LIMIT = 256
SAMPLE_LIMIT = 32


def _structure(batch, event, loc, raw, fields, state, preview, *, status="present"):
    context = batch.context
    family = context["app_family"]
    return artifact(batch, context["platform"], event, loc, raw, fields=fields, source="structure",
                    family=event.split("_")[0] if family == "unknown" else family,
                    activity_preview=preview, evidence_state=state, record_status=status)


def _source(node):
    return dict(uri=node["uri"], sha256=node["sha256"], source_bytes=node["size"])


class _RealmError(ValueError):
    """Malformed storage, distinct from cancellation or a workspace verification failure."""


def _realm_node(data, offset, seen):
    # Realm Core NodeHeader: the mnemonic is a marker, not an integrity checksum.
    if len(seen) >= NODE_LIMIT or offset < 24 or offset % 8 or offset + 8 > len(data):
        raise _RealmError("Realm 节点未对齐、超出读取窗口或访问预算")
    if data[offset:offset+4] not in (b"AAAA", b"BBBB"):
        raise _RealmError("Realm 节点缺少 AAAA/BBBB 块头")
    flags = data[offset + 4]
    count = int.from_bytes(data[offset+5:offset+8], "big")
    mode, width = (flags >> 3) & 3, (1 << (flags & 7)) >> 1
    if mode == 3:
        raise _RealmError("Realm 未知元素宽度类型")
    size = ((width * count + 7) // 8, width * count, count)[mode]
    start, end = offset + 8, offset + 8 + ((size + 7) & ~7)
    if end > len(data) or any(offset < b and a < end for a, b in seen):
        raise _RealmError("Realm 节点截断、重叠或引用成环")
    seen.append([offset, end])
    return flags, mode, width, count, start


def _realm_group(data, fields, check):
    refs = list(struct.unpack_from("<QQ", data))
    slot = data[23] & 1
    top = refs[slot]
    fields.update(active_slot=slot, top_refs=refs, top_ref=top, format_version=data[20+slot],
                  format_versions=list(data[20:22]), flags=data[23])
    if top == 0:
        return
    if slot == 0 and top == (1 << 64) - 1:
        # A streaming file stores the real root at EOF. Never seek outside the selected window.
        if len(data) != fields["source_bytes"] or len(data) < 40:
            raise _RealmError("Realm 流式文件尾不在读取窗口内")
        top, cookie = struct.unpack_from("<QQ", data, len(data) - 16)
        if cookie != 0x3034125237E526C8:
            raise _RealmError("Realm 流式文件尾标志无效")
        fields.update(streaming=True, top_ref=top)
        data = memoryview(data)[:-16]

    seen = fields["node_ranges"]
    flags, mode, width, count, start = _realm_node(data, top, seen)
    if (flags & 0xc0) != 0x40 or mode != 0 or width < 8 or not count:
        raise _RealmError("Realm Group 缺少顶层引用数组")
    # Group[0] alone identifies table names. Bytes in other tables or stale roots are not names.
    names = int.from_bytes(data[start:start+width//8], "little")
    fields["table_names_ref"] = names
    flags, mode, width, count, start = _realm_node(data, names, seen)
    if flags & 0xc0 or mode != 1 or (count and not width):
        raise _RealmError("Realm 表名节点不是定宽字符串数组")
    fields.update(slot_count=count, slot_width=width)
    bad_slots = []
    for index in range(min(count, NODE_LIMIT)):
        check()
        offset = start + index * width
        # ArrayStringShort stores the unused length in the final byte of each slot.
        length = width - 1 - data[offset+width-1]
        if length in (-1, 0):  # Null or released table slot.
            continue
        try:
            if length < 0 or data[offset+length] != 0:
                raise ValueError
            name = bytes(data[offset:offset+length]).decode("utf-8")
            if "\x00" in name:
                raise ValueError
        except ValueError:
            # A bad slot has no effect on the address of the following fixed-width slot.
            bad_slots.append(index)
            continue
        fields["table_names"].append(name)
        if len(fields["string_slots"]) < SAMPLE_LIMIT:
            fields["string_slots"].append(dict(index=index, name=name, byte_range=[offset, offset+length]))
    if bad_slots:
        fields.update(invalid_slots=bad_slots[:SAMPLE_LIMIT], invalid_slot_count=len(bad_slots))
        raise _RealmError("Realm 表名槽长度、终止字节或 UTF-8 编码无效")
    if count > NODE_LIMIT:
        raise _RealmError("Realm 表名槽数量超过读取预算")


def _realm(ctx, batch, stream):
    header = stream.read(24)
    size = ctx.node["size"]
    fields = dict(source_bytes=size, semantic_mapping=False, table_names=[], string_slots=[], node_ranges=[])
    opaque = header[16:20] != b"T-DB"
    state = "ENCRYPTED_OR_OPAQUE_REALM" if opaque else "STRUCTURE_ONLY"
    problem = None
    data = header
    if opaque:
        problem = "未见 T-DB 明文头，无法区分加密、截断或其他格式"
    elif len(header) != 24:
        problem = "Realm 文件头被截断"
    else:
        data += stream.read(READ_LIMIT - 24)
        try:
            _realm_group(data, fields, ctx.check)
        except _RealmError as exc:
            problem = str(exc)
    fields.update(nodes_visited=len(fields["node_ranges"]), table_count=len(fields["table_names"]),
                  table_names_complete=not problem,
                  read_range=[0, len(data)], evidence_state=state)
    if len(data) < size:
        fields["outside_selection"] = [len(data), size]
    if problem:
        fields.update(partial=True, reason=problem)
        batch.summary["partial"] = True
    batch.summary["realm_database"] = fields
    ctx.add("mobile", "realm_database", fields)
    item = _structure(batch, "realm_database", dict(offset=0, byte_range=fields["read_range"]),
                      _source(ctx.node), fields, state, problem or f"Realm · 表名 {fields['table_count']}",
                      status="unparsed" if opaque else "partial" if problem else "present")
    if problem:
        batch.unknown(item, queue="layout_queue", error=state if opaque else "realm_layout", reason=problem)


def is_indexeddb(ctx):
    """Require a registered IDB directory and a physical LevelDB signature before diverting generic KV."""
    node = ctx.node
    path = PurePosixPath(node["relative"].replace("\\", "/").lower())
    if not path.parent.parts and node.get("area") == "raw_evidence" and not node.get("source") and node.get("path"):
        path = PurePosixPath(str(node["path"]).replace("\\", "/").lower())
    if path.suffix not in (".log", ".ldb", ".sst"):
        return False
    if not (any(d.endswith(".indexeddb.leveldb") for d in path.parent.parts)
            or "/app_webview/default/indexeddb/" in "/" + str(path)):
        return False
    if path.suffix != ".log":
        return ctx.tail.endswith(kvstore.LEVEL_MAGIC)
    if len(ctx.head) < 7:
        return False
    # log_records verifies each CRC32C before yielding a value. A damaged first
    # record must not hide an independently verifiable later record in the log.
    length, tag = struct.unpack_from("<HB", ctx.head, 4)
    return tag in (1, 2) and 0 < length <= kvstore.BLOCK-7 and length+7 <= len(ctx.head)


def _idb_prefix(key):
    # Chromium KeyPrefix encodes three *widths* in byte zero, then LE integers.
    # Keep the three-VarInt compatibility layout explicitly distinguishable in evidence.
    if len(key) < 3:
        raise ValueError("IndexedDB 键前缀截断")
    layout = key[0]
    candidates = []
    for codec in ("chromium_key_prefix", "varint"):
        pos = 1 if codec == "chromium_key_prefix" else 0
        ids = []
        for bits, width in ((64, 1+(layout >> 5)), (64, 1+((layout >> 2) & 7)), (32, 1+(layout & 3))):
            if codec == "chromium_key_prefix":
                if pos+width > len(key) or width > 1 and key[pos+width-1] == 0:
                    break
                n = int.from_bytes(key[pos:pos+width], "little")
                pos += width
            else:
                start = pos
                try:
                    n, pos = kvstore.varint(key, pos, len(key), bits)
                except kvstore.Problem:
                    break
                if pos-start > 1 and key[pos-1] == 0:
                    break
            if n >= 1 << (bits-1):
                break
            ids.append(n)
        if len(ids) != 3:
            continue
        db, store, index = ids
        if not store:
            if index or pos >= len(key) or key[pos] <= 5 and pos + 1 != len(key):
                continue
        elif not db or (codec == "chromium_key_prefix" and index not in (1, 2, 3) and index < 30):
            continue
        elif index >= 30 and (pos == len(key) or key[pos] not in (1, 2, 3, 4, 6)):
            # A printable text key alone is not evidence of three one-byte VarInts.
            if codec == "chromium_key_prefix" or all(32 <= b < 127 for b in key[:3]):
                continue
        candidates.append(dict(database_id=db, object_store_id=store, index_id=index,
                               prefix_bytes=pos, key_codec=codec))
    if not candidates:
        raise ValueError("IndexedDB 键宽度、ID 或元数据前缀无效")
    if len(candidates) > 1:
        candidates[0]["alternate_prefix"] = candidates[1]
    return candidates[0]


def _utf16(raw, *, final=True, field=None, metadata=None):
    if len(raw) > 8192 or len(raw) % 2:
        raise ValueError("IndexedDB UTF-16 元数据长度无效或超出预算")
    # Standard IDB strings are big endian. Respect an explicit BOM or a clear LE ASCII pattern.
    codec, basis = "utf-16-be", "idb_cmp1"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        codec, basis = ("utf-16-le" if raw.startswith(b"\xff\xfe") else "utf-16-be"), "bom"
        raw = raw[2:]
    else:
        odd_zeros, even_zeros = raw[1::2].count(0), raw[::2].count(0)
        if odd_zeros >= 2 and odd_zeros > even_zeros and odd_zeros * 4 >= len(raw):
            codec, basis = "utf-16-le", "ascii_pattern_unverified"
    value = codecs.getincrementaldecoder(codec)().decode(raw, final=final)
    if metadata is not None:
        info = dict(encoding=codec, basis=basis)
        # CJK-only metadata can be decodable in both byte orders. Retain the
        # alternate reading without replacing the comparator's specified BE value.
        if basis == "idb_cmp1" and raw and b"\0" not in raw:
            try:
                alternate = raw.decode("utf-16-le")
            except UnicodeDecodeError:
                pass
            else:
                if alternate != value and alternate.isprintable():
                    info["utf16le_candidate"] = alternate
        metadata.setdefault("string_encodings", {})[field] = info
    return value


def _name(key, pos, fields, field):
    units, pos = kvstore.varint(key, pos, len(key))
    end = pos + units * 2
    if end > len(key) or units > 4096:
        raise ValueError("IndexedDB 元数据名截断或超出预算")
    return _utf16(key[pos:end], field=field, metadata=fields), end


def _metadata(fields, key, value):
    pos = fields["prefix_bytes"]
    if fields["object_store_id"] or pos == len(key):
        return
    kind = fields["metadata_type"] = key[pos]
    pos += 1
    if fields["database_id"] == 0 and kind == 201:
        origin, pos = _name(key, pos, fields, "origin")
        name, pos = _name(key, pos, fields, "database_name")
        if pos != len(key):
            raise ValueError("IndexedDB 数据库名键含未知尾部")
        fields.update(origin=origin, database_name=name)
        if value and len(value) <= 8:
            fields["named_database_id"] = int.from_bytes(value, "little")
    elif fields["database_id"] and kind == 200:
        name, pos = _name(key, pos, fields, "object_store_name")
        if pos != len(key):
            raise ValueError("IndexedDB 对象仓库名键含未知尾部")
        fields["object_store_name"] = name
        if value and len(value) <= 8:
            fields["named_object_store_id"] = int.from_bytes(value, "little")
    elif fields["database_id"] and kind == 50:
        store_id, pos = kvstore.varint(key, pos, len(key), 64)
        if not 0 < store_id < 1 << 63 or pos+1 != len(key):
            raise ValueError("IndexedDB 对象仓库元数据键无效")
        fields["named_object_store_id"] = store_id
        if key[pos] == 0 and value is not None:
            fields["object_store_name"] = fields["value_preview"] = _utf16(
                value, field="object_store_name", metadata=fields)
    elif fields["database_id"] and kind in (0, 1) and pos == len(key) and value is not None:
        name = "database_name" if kind else "origin"
        fields[name] = fields["value_preview"] = _utf16(value, field=name, metadata=fields)


def _preview(value):
    if not value:
        return
    sample = value[:1024]
    final = len(sample) == len(value)
    try:
        if b"\0" in sample or sample.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = _utf16(sample, final=final)
        else:
            text = codecs.getincrementaldecoder("utf-8")().decode(sample, final=final)
    except ValueError:
        return
    if all(c.isprintable() or c in "\t\n\r" for c in text):
        return text[:256]


def _problem(summary, loc, reason):
    summary["partial"] = True
    summary["issue_count"] += 1
    if len(summary["issues"]) < SAMPLE_LIMIT:
        summary["issues"].append(dict(locator=loc, reason=reason))


def _table_rows(stream, size, check, summary):
    # Use the same footer, block handles, restart validation and prefix expansion as generic KV.
    # Inspect the trailer first: this projection only assigns physical offsets to uncompressed data.
    budget = READ_LIMIT

    def block(handle, end):
        nonlocal budget
        start, length = handle
        if not length or start + length + 5 > end or length + 5 > budget:
            raise kvstore.Problem("IndexedDB 表块越界或超过读取预算", start)
        budget -= length + 5
        stream.seek(start)
        raw = stream.read(length + 5)
        if len(raw) != length + 5 or kvstore.masked(raw[:-4]) != int.from_bytes(raw[-4:], "little"):
            raise kvstore.Problem("IndexedDB 表块截断或 CRC32C 校验失败", start)
        if raw[-5] == 1:
            summary["compressed_blocks"] += 1
            summary["compressed_offsets"].append(start)
            raise kvstore.Problem("Snappy 压缩块仅登记物理位置", start)
        if raw[-5] != 0:
            raise kvstore.Problem(f"IndexedDB 未知块压缩类型 {raw[-5]}", start)
        return raw[:-5]

    error_loc = dict(offset=max(0, size-48), byte_range=[max(0, size-48), size])
    try:
        _, _, bound, meta, index, _ = kvstore._footer(stream, size)
        error_loc = dict(offset=index[0], byte_range=[index[0], sum(index)+5], role="index")
        index_data = block(index, bound)
        try:
            block(meta, bound)
        except kvstore.Problem as exc:
            _problem(summary, dict(offset=meta[0], byte_range=[meta[0], sum(meta)+5], role="meta"), str(exc))
        data_end = min(meta[0], index[0])
        previous = 0
        for _, descriptor, position in kvstore._items(index_data, check):
            if position["index"] >= NODE_LIMIT:
                raise kvstore.Problem("IndexedDB 索引项超过读取预算")
            handle, pos = kvstore._handle(descriptor, 0, len(descriptor))
            start, length = handle
            stop = start + length + 5
            if pos != len(descriptor) or start < previous or stop > data_end:
                raise kvstore.Problem("IndexedDB 索引描述符无效、重叠或越界")
            previous = stop
            base = dict(block_range=[start, stop], index_entry=position["index"])
            try:
                payload = block(handle, data_end)
                for internal, value, where in kvstore._items(payload, check):
                    offsets = [start + x for x in where["entry_range"]]
                    loc = dict(base, offset=offsets[0], byte_range=offsets, coordinates="decoded_block",
                               value_ranges=[[start + x for x in where["value_range"]]], **where)
                    if len(internal) < 8 or internal[-8] not in (0, 1) or internal[-8] == 0 and value:
                        yield dict(issue="IndexedDB 内部键标志或删除记录无效", loc=loc)
                        continue
                    sequence = int.from_bytes(internal[-7:], "little")
                    put = internal[-8] == 1
                    yield dict(loc=loc, key=internal[:-8], value=value if put else None,
                               fields=dict(sequence=sequence, operation="put" if put else "delete",
                                           compression="none", checksum="CRC32C"))
            except kvstore.Problem as exc:
                _problem(summary, dict(base, offset=start, byte_range=[start, stop]), str(exc))
    except kvstore.Problem as exc:
        _problem(summary, error_loc, str(exc))


def _indexeddb(ctx, batch, stream):
    size = ctx.node["size"]
    log = ctx.node["name"].lower().endswith(".log")
    summary = dict(format="write_batch" if log else "block_table", layout="idb_cmp1", source_bytes=size,
                   entry_count=0, scanned_entries=0, compressed_blocks=0, compressed_offsets=[],
                   key_codecs={}, metadata_names=[],
                   current_state_known=False, semantic_mapping=False, issues=[], issue_count=0, partial=False)
    if log:
        raw = stream.read(READ_LIMIT)
        rows = kvstore.log_records(io.BytesIO(raw), ctx.check)
        if len(raw) < size:
            _problem(summary, dict(offset=len(raw), byte_range=[len(raw), size]), "日志超出读取窗口")
    else:
        rows = _table_rows(stream, size, ctx.check, summary)
    remaining = READ_LIMIT
    for index, row in enumerate(rows):
        ctx.check()
        loc = row["loc"]
        if index >= 4 * NODE_LIMIT:
            _problem(summary, loc, "已达到 IndexedDB 物理记录扫描上限")
            break
        if "issue" in row:
            _problem(summary, loc, row["issue"])
            continue
        if "key" not in row:
            continue
        summary["scanned_entries"] += 1
        if summary["entry_count"] >= ENTRY_LIMIT:
            if "truncated" not in summary:
                summary["truncated"] = True
                _problem(summary, loc, "仅投影前 256 条 IndexedDB 记录")
            continue
        key, value = row["key"], row["value"]
        try:
            fields = _idb_prefix(key)
        except ValueError as exc:
            _problem(summary, loc, str(exc))
            continue
        remaining -= len(key) + len(value or b"")
        if remaining < 0:
            _problem(summary, loc, "IndexedDB 键值展开超过投影预算")
            break
        fields.update(row["fields"], layout="idb_cmp1", current_state_known=False, semantic_mapping=False)
        issue = None
        try:
            _metadata(fields, key, value)
        except (kvstore.Problem, ValueError) as exc:
            issue = str(exc)
        if fields.get("batch_complete") is False:
            issue = "日志批次未完整验证"
        if "value_preview" not in fields and (preview := _preview(value)):
            fields["value_preview"] = preview
        if "value_preview" in fields:
            fields["value_preview"] = fields["value_preview"][:256]
        if "alternate_prefix" in fields:
            issue = issue or "存在两种可读键前缀，保留候选以供核对"
        if issue:
            _problem(summary, loc, issue)
        codec = fields["key_codec"]
        counts = summary["key_codecs"]
        counts[codec] = counts.get(codec, 0) + 1
        if (len(summary["metadata_names"]) < SAMPLE_LIMIT
                and ("database_name" in fields or "object_store_name" in fields)):
            summary["metadata_names"].append(dict(offset=loc["offset"], **{
                k: fields[k] for k in ("database_id", "named_database_id", "named_object_store_id",
                                       "database_name", "object_store_name", "operation", "sequence") if k in fields
            }))
        preview = fields.get("object_store_name") or fields.get("database_name") or fields.get("value_preview")
        _structure(batch, "indexeddb_entry", loc, dict(key=key, value=value), fields, "CACHE_OR_STORAGE",
                   preview, status="partial" if issue else "present")
        summary["entry_count"] += 1
    summary["evidence_state"] = "CACHE_OR_STORAGE"
    batch.summary["indexeddb_summary"] = summary
    ctx.add("mobile", "indexeddb_summary", summary)
    item = _structure(batch, "indexeddb_summary", dict(offset=0, byte_range=[0, size]), _source(ctx.node),
                      summary, "CACHE_OR_STORAGE", f"IndexedDB · 条目 {summary['entry_count']}",
                      status="partial" if summary["partial"] else "present")
    if summary["partial"]:
        batch.summary["partial"] = True
        for issue in summary["issues"]:
            batch.unknown(item, queue="layout_queue", error="indexeddb_layout", **issue)


def inspect_file(ctx, batch):
    if is_indexeddb(ctx):
        inspect = _indexeddb
    elif ctx.node["name"].lower().endswith(".realm") or ctx.head[16:20] == b"T-DB":
        inspect = _realm
    else:
        return False
    with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
        inspect(ctx, batch, stream)
    return True


# Match whole normalized table names. A filename or a word such as "history" alone is insufficient.
ACTIVITY_LAYOUT = "Superapp activity / 1"
_TABLES = {
    "search_history": {"search", "searches", "searchhistory", "searchhistories", "historysearch",
                       "recentsearch", "recentsearches", "searchrecord", "searchrecords", "searchlog",
                       "searchwordhistory", "keywordhistory", "queryhistory", "searchkeywords"},
    "download_history": {"download", "downloads", "downloadhistory", "downloadlist", "downloadrecord",
                         "downloadrecords", "downloadtask", "downloadtasks", "localdownload", "localdownloads",
                         "transfer", "transfers", "transferlist", "transferhistory", "transferrecord",
                         "transferrecords", "transfertask", "transfertasks", "filetransfer", "filetransfers",
                         "cloudtransfer", "cloudtransfers", "netdisktransfer", "cloudtransferlist",
                         "localdownloadhistory", "filedownload", "filedownloads", "filedownloadhistory"},
    "poi_history": {"poi", "pois", "poihistory", "poifavorite", "poifavorites", "favoritepoi", "favoritepois",
                    "poicollection", "poirecords", "navigation", "navigationhistory", "navhistory",
                    "navihistory", "routehistory", "destinationhistory", "maphistory", "mapfavorites",
                    "mappoi", "mappoihistory", "poicollect", "favoritepoihistory", "poifavoritehistory"},
    "transaction_clue": {"bill", "bills", "billcache", "billingcache", "billhistory", "billlist",
                         "trade", "trades", "tradecache", "traderecords", "tradehistory",
                         "transaction", "transactions", "transactioncache", "transactionhistory",
                         "transactionrecords", "paymentcache", "paymenthistory", "ordercache", "billrecords",
                         "tradebill", "tradebillcache", "billinghistory"},
}
_COLUMNS = {
    "search_history": {"keyword": ("keyword", "query", "searchword")},
    "download_history": {"file_name": ("filename",), "local_path": ("localpath",),
                         "server_path": ("serverpath",), "file_size": ("filesize",)},
    "poi_history": {"poi_name": ("poiname",), "address": ("address",), "lat": ("lat", "latitude"),
                    "lon": ("lon", "lng", "longitude"),
                    "declared_datum": ("coorddatum", "coordsystem", "coordinatesystem", "coordtype", "crs")},
    "transaction_clue": {"transaction_id": ("transactionid", "txid", "tradeid", "tradeno", "billid", "billno",
                                           "orderid", "orderno", "transactionno", "paymentid"),
                         "amount": ("amount", "amountcents", "money", "totalamount", "payamount", "tradeamount")},
}
# Only an event's own timestamps or common record clocks qualify. A search with
# both a search time and a later row update must retain the former on the timeline.
_TIMES = {
    "search_history": ("searchtime", "searchat", "searchts"),
    "download_history": ("downloadtime", "downloadat", "downloadts", "transfertime",
                         "starttime", "endtime", "finishtime"),
    "poi_history": ("visittime", "lastvisittime", "favoritetime", "collecttime", "navigationtime"),
    "transaction_clue": ("tradetime", "transactiontime", "paytime"),
}
_COMMON_TIMES = ("eventtime", "timestamp", "time", "ts", "addtime", "createtime", "createdat", "created",
                 "updatetime", "updatedat", "updated", "date", "ctime", "mtime")
_UNITS = {"ms": "unix_ms", "us": "unix_us", "ns": "unix_ns", "_s": "unix_s", "": None}
_CLOCKS = {event: {base + suffix: unit for base in times + _COMMON_TIMES for suffix, unit in _UNITS.items()}
           for event, times in _TIMES.items()}


def _normalized(name):
    name = name.lower()
    # The count "search_times" should not turn into a seconds timestamp "search_time_s".
    if name.endswith("_s"):
        return name[:-2].replace("_", "") + "_s"
    return name.replace("_", "")


def activity_route(table, columns, context):
    package = context.get("app_package", "").lower()
    family = SUPERAPP_PACKAGES.get(package)
    if not family or family != context.get("app_family") or context.get("platform") not in ("ios", "android"):
        return
    if context.get("source_role") in ("package", "vendor_report", "desktop_export"):
        return
    name = table.lower()
    for prefix in ("tb_", "tbl_", "t_"):
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    name = _normalized(name)
    event = next((event for event, names in _TABLES.items() if name in names), None)
    if family == "navigation_map" and name in ("favorite", "favorites", "locationhistory", "navigationfavorites"):
        event = "poi_history"
    if not event:
        return
    cols = {_normalized(col) for col in columns}
    if event != "transaction_clue" and not cols.intersection(_CLOCKS[event]):
        return
    found = {key for key, aliases in _COLUMNS[event].items() if cols.intersection(aliases)}
    if event == "poi_history":
        if not (found & {"poi_name", "address"} or {"lat", "lon"} <= found):
            return
    elif not (found - {"file_size"}):
        return
    return event


def _column(row, candidates, issues):
    """A normalized spelling may refer to more than one physical SQLite column."""
    for columns in candidates:
        present = [c for c in columns if row[c] is not None]
        if not present:
            continue
        if any(row[c] != row[present[0]] for c in present[1:]):
            issues.append("同名候选列内容冲突，保留原列待核对 · " + " / ".join(present))
            return
        return present[0]


def _activity_time(row, clocks, units, issues):
    column = _column(row, clocks, issues)
    if column is not None:
        raw = row[column]
        unit = units[_normalized(column)]
        if unit:
            return dict(point(raw, unit, column), basis="column_unit")
        # Never coerce a short counter, formatted date or ambiguous epoch to UTC silently.
        digits = str(raw).lstrip("-") if type(raw) in (str, int) else ""
        if digits.isascii() and digits.isdigit():
            unit = {10: "unix_s", 13: "unix_ms", 16: "unix_us", 19: "unix_ns"}.get(len(digits))
        if unit:
            return dict(point(raw, unit, column), basis="digit_count_unverified")
        return dict(raw=raw, field=column, unit="unknown", issue="活动时间单位不明，保留原列待核对")


def parse_activity(batch, tables):
    context = batch.context
    for table in tables.names:
        columns = tables.columns(table)
        event = activity_route(table, columns, context)
        if not event or table in tables.fts:
            continue
        source = {}
        for name in columns:
            source.setdefault(_normalized(name), []).append(name)
        clocks = [source[key] for key in _CLOCKS[event] if key in source]
        candidates = {field: [source[k] for k in aliases if k in source]
                      for field, aliases in _COLUMNS[event].items()}
        for loc, row in tables.rows(table):
            fields, locations, issues = {}, {}, []
            for field, choices in candidates.items():
                column = _column(row, choices, issues)
                if column is not None:
                    fields[field] = row[column]
                    locations["fields", field] = dict(column=column)
            text = next((v for v in fields.values() if isinstance(v, str)), None)
            if not issues and not (fields.keys() - {"declared_datum", "file_size"}):
                issues.append("本行活动标识或内容为空")
            when = _activity_time(row, clocks, _CLOCKS[event], issues)
            if when:
                locations["fields", "time"] = dict(column=when["field"])
            elif event != "transaction_clue" and all(row[c] is None for cols in clocks for c in cols):
                issues.append("本行活动时间为空")
            state = "CACHE_OR_STORAGE"
            if event == "poi_history":
                fields["coord_datum"] = "source_declared_unverified"
            elif event == "transaction_clue":
                fields.update(settlement_verified=False, ledger_included=False, requires_ledger_review=True)
                state = "TRANSACTION_CLUE"
            artifact(batch, context["platform"], event, loc, row, family=context["app_family"],
                     source="system_record", activity_event=event, fields=fields, locations=locations,
                     layout=ACTIVITY_LAYOUT, when=when, body=text, evidence_state=state, issues=issues)
