"""Offline browser observations from an approved SQLite snapshot or a registered static file."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from ..protocol import encode
from ..timeline import source_clock, time_fields
from . import kvstore
from .database import quote_name
from .members import verified_stream
from .nested import json_value

MIB = 1024**2
FILE_LIMIT = 8*MIB
TABLE_LIMIT = 4096
ID_LIMIT = 65_536
MAX_FACTS = 4096
MAX_OUTPUT = 8*MIB
CONTROLLERS = ("PreferencesController", "AccountsController", "NetworkController",
               "TransactionController", "KeyringController")
METAMASK = "nkbihfbeogaeaoehlefnkodbefgpgknn"
ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
SQL_NAMES = {"history", "places.sqlite", "login data", "login data for account"}


def _browser(relative):
    parts = set(PurePosixPath(relative.replace("\\", "/").lower()).parts)
    if parts & {"android", "com.android.chrome", "org.mozilla.firefox", "com.brave.browser", "com.microsoft.emmx"}:
        return None
    if parts & {"places.sqlite", "logins.json"}:
        return "Firefox"
    if parts & {"edge", "microsoft edge", "msedge", "edge beta", "edge dev"}:
        return "Edge"
    if parts & {"brave", "brave-browser", "bravesoftware"}:
        return "Brave"
    if parts & {"chrome", "google chrome"}:
        return "Chrome"
    return "Chromium"


def _pointer(key):
    return "/"+str(key).replace("~", "~0").replace("/", "~1")


class Limit(Exception):
    pass


class Observations:
    def __init__(self, ctx, browser):
        self.ctx, self.browser = ctx, browser
        self.rows, self.issues = [], []
        self.left = MAX_OUTPUT
        self.snapshot = getattr(ctx, "coverage", {}).get("snapshot")
        self.cutoff = None

    def issue(self, reason, **loc):
        if len(self.issues) < 24:
            self.issues.append(dict(reason=reason, **loc))

    def add(self, label, data, *, offset=0, line=None):
        self.ctx.check()
        record = dict(browser=self.browser, **data)
        if self.snapshot:
            record["wal_snapshot"] = self.snapshot
        if len(self.rows) >= MAX_FACTS or (cost := len(encode(record))) > self.left:
            self.cutoff = dict(kind=label, table=data.get("table"), offset=offset, line=line,
                               json_pointer=data.get("json_pointer"))
            raise Limit
        self.left -= cost
        self.rows.append((label, record, offset, line))

    def publish(self):
        for label, data, offset, line in self.rows:
            self.ctx.add("computer", label, data, offset=offset, line=line)
        if self.issues or self.cutoff:
            self.ctx.add("computer", "browser_partial",
                         dict(browser=self.browser, partial=True, issues=self.issues, next_record=self.cutoff))


def _columns(row):
    return {k.lower(): v for k, v in row.items()}


def _ident(value):
    return value if type(value) in (int, str) else None


def _rows(source, table, required, limit=TABLE_LIMIT):
    if table not in source.names:
        return
    if not required <= source.columns(table):
        source.issues.append(dict(table=source.names[table], reason="缺少必要列"))
        return
    for line, row in source.rows(table, limit, FILE_LIMIT):
        yield line, row, _columns(row)


def _unique_ids(source, table, keys):
    """A partial projection needs a complete, separately bounded ID pass before joining."""
    if not keys:
        return set()
    before = len(source.issues)
    counts = Counter()
    for _, row in source.rows(table, ID_LIMIT, 2*MIB, projection='"id" AS browser_join_id'):
        key = _ident(row["browser_join_id"])
        if key in keys:
            counts[key] += 1
    if len(source.issues) != before:
        return set()
    return {key for key, count in counts.items() if count == 1}


def _index(source, table, required, *, rows=None):
    """Only associate rows with a unique identifier in the entire snapshot."""
    results = {}
    before = len(source.issues)
    for line, original, row in _rows(source, table, required | {"id"}, TABLE_LIMIT):
        if rows is not None:
            rows.append((line, original))
        key = _ident(row.get("id"))
        if key is not None:
            results[key] = None if key in results else (line, row)
    if len(source.issues) != before:
        unique = _unique_ids(source, table, {key for key, value in results.items() if value is not None})
        return {key: results[key] for key in unique}
    return results


def _place(data, source, table, reference, places):
    data.update(url_id=reference, linked=False)
    if match := places.get(_ident(reference)):
        number, place = match
        data.update(url_table=source.names[table], url_line=number, linked=True, url=place["url"],
                    title=place.get("title"), visit_count=place.get("visit_count"))


def _history(out, source, firefox):
    place_table, table, ref, timestamp, basis = (
        ("moz_places", "moz_historyvisits", "place_id", "visit_date", "unix_us") if firefox else
        ("urls", "visits", "url", "visit_time", "webkit"))
    urls, referenced = [], set()
    places = _index(source, place_table, {"url"}, rows=urls)
    for line, row, fields in _rows(source, table, {ref, timestamp}, 2048):
        value = fields[timestamp]
        data = dict(table=source.names[table], row=row, visit_id=fields.get("id"),
                    from_visit=fields.get("from_visit"), visit_time=value,
                    **source_clock(value, basis, "visit_"))
        if firefox:
            data["visit_type"] = fields.get("visit_type")
        else:
            data["transition"] = fields.get("transition")
        _place(data, source, place_table, fields[ref], places)
        if data["linked"]:
            referenced.add(data["url_line"])
        else:
            out.issue("未唯一关联访问地址", table=table, line=line)
        out.add("browser_visit", data, line=line)
    if firefox:
        _annotations(out, source, places)
    else:
        _downloads(out, source)
    # A URL can exist without a corresponding visit (or with an ambiguous ID).
    # Preserve the address row without manufacturing a visit time.
    for line, row in urls:
        if line not in referenced:
            fields = _columns(row)
            out.add("browser_url", dict(table=source.names[place_table], row=row, url=fields["url"],
                                        title=fields.get("title"), visit_count=fields.get("visit_count"),
                                        url_id=fields["id"]), line=line)


def _downloads(out, source):
    chains = defaultdict(list)
    invalid = set()
    table = "downloads_url_chains"
    before = len(source.issues)
    for line, _, entry in _rows(source, table, {"id", "chain_index", "url"}):
        idx = entry["chain_index"]
        key = _ident(entry["id"])
        if key is not None:
            chains[key].append(dict(chain_index=idx, url=entry["url"], line=line))
        if key is None or type(idx) is not int or idx < 0 or not isinstance(entry["url"], str) or not entry["url"]:
            invalid.add(key)
            out.issue("下载链编号或地址无效", table=table, line=line)
    complete = len(source.issues) == before
    before = len(source.issues)
    downloads = list(_rows(source, "downloads", {"id", "start_time"}, 1536))
    ids = Counter(_ident(fields["id"]) for _, _, fields in downloads)
    unique = {key for key, count in ids.items() if key is not None and count == 1}
    if len(source.issues) != before:
        unique = _unique_ids(source, "downloads", unique)
    for line, row, fields in downloads:
        key = _ident(fields["id"])
        matches = chains.get(key, [])
        if key not in invalid:
            matches = sorted(matches, key=lambda x: x["chain_index"])
        indexes = [m["chain_index"] for m in matches]
        linked = complete and key in unique and key not in invalid and indexes == list(range(len(matches)))
        if not linked:
            out.issue("来源链有缺口、重复项或未读完", table="downloads", line=line)
        data = {k: fields.get(k) for k in ("id", "current_path", "target_path", "received_bytes",
                                           "total_bytes", "danger_type", "state", "start_time", "end_time")}
        data.update(table=source.names["downloads"], row=row, url_chain=[m["url"] for m in matches] if linked else [],
                    chain_table=source.names.get(table), chain_rows=matches, chain_complete=linked and bool(matches),
                    **source_clock(data["start_time"], "webkit", "start_"),
                    **source_clock(data["end_time"], "webkit", "end_"))
        if linked and matches:
            data["source_url"] = matches[0]["url"]
        elif "url" in fields:
            data["source_url"] = fields["url"]
        digest = fields.get("hash")
        if isinstance(digest, dict):
            digest = digest.get("blob_hex")
        if isinstance(digest, str) and re.fullmatch(r"[a-fA-F0-9]{64}", digest):
            data["sha256"] = digest
        out.add("browser_download", data, line=line)


def _annotations(out, source, places):
    attributes = _index(source, "moz_anno_attributes", {"name"})
    for line, row, fields in _rows(source, "moz_annos", {"place_id", "anno_attribute_id", "content"}, 1536):
        attr = attributes.get(_ident(fields["anno_attribute_id"]))
        if not attr:
            out.issue("找不到唯一的注解属性", table="moz_annos", line=line)
            continue
        name = attr[1]["name"]
        if not isinstance(name, str) or not name.lower().startswith("downloads/"):
            continue
        data = dict(table=source.names["moz_annos"], attribute=name, attribute_line=attr[0], row=row,
                    content=fields["content"], **source_clock(fields.get("dateadded"), "unix_us", "created_"))
        _place(data, source, "moz_places", fields["place_id"], places)
        if name.lower() == "downloads/destinationfileuri":
            data["destination_uri"] = fields["content"]
        elif name.lower() == "downloads/metadata" and isinstance(fields["content"], str):
            try:
                metadata = json_value(fields["content"].encode())
                if not isinstance(metadata, dict):
                    raise ValueError
            except (ValueError, RecursionError):
                out.issue("下载注解 JSON 无效", table="moz_annos", line=line)
            else:
                data.update(metadata=metadata, **source_clock(metadata.get("endTime"), "unix_ms", "end_"))
        out.add("browser_download_annotation", data, line=line)


def _login_metadata(out, source):
    """Ask SQLite only for format labels and byte counts for protected fields."""
    table = source.names.get("logins")
    if table is None:
        return
    cols = source.columns("logins")
    if not {"origin_url", "password_value"} <= cols:
        out.issue("登录表缺少必要列", table=table)
        return
    names = [k for k in ("id", "origin_url", "action_url", "username_value", "date_created",
                         "date_last_used", "times_used", "blacklisted_by_user") if k in cols]
    # All expressions and identifiers below are fixed by this reader.
    projection = f"""{','.join(map(quote_name, names))}, length(CAST(password_value AS BLOB)) AS byte_length,
        CASE WHEN password_value IS NULL THEN 'null'
             WHEN length(CAST(password_value AS BLOB))=0 THEN 'empty'
             WHEN substr(CAST(password_value AS BLOB),1,3)=X'763130' THEN 'v10'
             WHEN substr(CAST(password_value AS BLOB),1,3)=X'763131' THEN 'v11'
             WHEN substr(CAST(password_value AS BLOB),1,3)=X'763230' THEN 'v20'
             WHEN substr(CAST(password_value AS BLOB),1,20)=X'01000000d08c9ddf0115d1118c7a00c04fc297eb' THEN 'DPAPI'
             ELSE 'unknown' END AS format_label"""
    for line, row in source.rows("logins", TABLE_LIMIT, FILE_LIMIT, projection=projection):
        data = _columns(row)
        metadata = dict(byte_length=data.pop("byte_length"), format=data.pop("format_label"))
        data.update(table=table, password_value=metadata,
                    **source_clock(data.get("date_created"), "webkit", "created_"),
                    **source_clock(data.get("date_last_used"), "webkit", "last_used_"))
        out.add("browser_login", data, line=line)


def sqlite(ctx, source):
    """Called by sqlite_analysis on the verified final snapshot shared with the other operators."""
    name = ctx.node["name"].lower()
    browser = _browser(ctx.node["relative"])
    if not browser or name not in SQL_NAMES:
        return
    out = Observations(ctx, browser)
    try:
        if name in ("history", "places.sqlite"):
            _history(out, source, name == "places.sqlite")
        else:
            _login_metadata(out, source)
    except Limit:
        pass
    out.issues.extend(source.issues[:24])
    out.publish()


def _bookmarks(out, doc):
    roots = doc.get("roots") if isinstance(doc, dict) else None
    if not isinstance(roots, dict):
        out.issue("书签缺少 roots 对象")
        return

    def visit(item, path, folders):
        out.ctx.check()
        if not isinstance(item, dict):
            out.issue("书签节点无效", json_pointer=path)
            return
        name = item.get("name")
        if item.get("type") == "url" and isinstance(item.get("url"), str):
            data = dict(json_pointer=path, folder_path=folders, name=name, url=item["url"],
                        id=item.get("id"), date_added=item.get("date_added"),
                        **source_clock(item.get("date_added"), "webkit", "added_"))
            out.add("browser_bookmark", data)
        elif isinstance(item.get("children"), list):
            nested = folders+[name] if isinstance(name, str) else folders
            for i, child in enumerate(item["children"]):
                visit(child, path+f"/children/{i}", nested)
        else:
            out.issue("书签叶节点缺少 URL 或目录缺少 children", json_pointer=path)

    for key, root in roots.items():
        visit(root, "/roots"+_pointer(key), [])


def _shape(value):
    if type(value) is str:
        return {"type": "string", "byte_length": len(value.encode())}
    if isinstance(value, str):
        # nested.json_value preserves non-integral numeric lexemes in a str subclass.
        return {"type": "number"}
    if isinstance(value, (list, dict)):
        return {"type": "object" if isinstance(value, dict) else "array", "count": len(value)}
    return {"type": "null" if value is None else type(value).__name__}


def _firefox_logins(out, doc):
    rows = doc.get("logins") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        out.issue("Firefox 登录记录缺少 logins 数组")
        return
    for i, row in enumerate(rows):
        path = "/logins/"+str(i)
        if not isinstance(row, dict) or not isinstance(row.get("hostname"), str):
            out.issue("Firefox 登录记录格式无效", json_pointer=path)
            continue
        data = {k: row[k] for k in ("id", "hostname", "formSubmitURL", "encType", "timeCreated",
                                     "timeLastUsed", "timesUsed") if k in row}
        for field in ("encryptedUsername", "encryptedPassword"):
            if field in row:
                data[field] = _shape(row[field])
                if type(row[field]) is not str:
                    out.issue("Firefox 登录字段应为字符串", json_pointer=path+"/"+field)
        data.update(json_pointer=path, **source_clock(row.get("timeCreated"), "unix_ms", "created_"),
                    **source_clock(row.get("timeLastUsed"), "unix_ms", "last_used_"))
        out.add("browser_login", data)


def _children(value):
    if isinstance(value, dict):
        return value.items()
    return enumerate(value) if isinstance(value, list) else ()


def _address(value):
    return isinstance(value, str) and ADDRESS.fullmatch(value) is not None


def _rpc(value):
    if not isinstance(value, str) or len(value) > 4096 or any(c.isspace() for c in value):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ("https", "wss", "http", "ws") or not parsed.hostname or parsed.username is not None:
            return None
        if parsed.port == 0:
            return None
    except ValueError:
        return None
    # The origin identifies a network even when the URL carries access parameters.
    if parsed.query or parsed.fragment or re.search(r"/[0-9a-zA-Z_-]{24,}(?:/|$)", parsed.path):
        return dict(rpc_origin=parsed.scheme+"://"+parsed.netloc, has_parameters=True)
    return {"rpc_url": value}


def _amount(raw):
    if type(raw) is int or isinstance(raw, str):
        text = str(raw)
        if re.fullmatch(r"0x[0-9a-fA-F]{1,64}|[0-9]{1,78}", text):
            value = int(text, 16 if text.startswith("0x") else 10)
            if value < 1 << 256:
                return str(value)


class Wallet:
    """Interpret controller snapshots as physical observations. Never infer a live account state."""
    def __init__(self, out, extension):
        self.out = out
        self.extension = extension
        self.location = {}
        self.remaining = 16*MIB
        self.visits = 0
        self.controller = None

    def add(self, kind, path, **fields):
        data = dict(extension_id=self.extension, controller=self.controller, json_pointer=path,
                    current_state_known=False, **self.location, **fields)
        self.out.add(kind, data, offset=self.location.get("storage", {}).get("offset", 0))

    def accounts(self, value, path):
        selected = value.get("selectedAddress")
        if _address(selected):
            self.add("wallet_address", path+"/selectedAddress", address=selected, selected=True)
        for address, identity in _children(value.get("identities")):
            target = path+"/identities"+_pointer(address)
            if isinstance(identity, dict):
                address = identity.get("address", address)
            if _address(address):
                self.add("wallet_address", target, address=address,
                         name=identity.get("name") if isinstance(identity, dict) else None,
                         selected=address.lower() == selected.lower() if _address(selected) else None)
        internal = value.get("internalAccounts")
        if isinstance(internal, dict):
            accounts = internal.get("accounts", internal)
            selected_id = internal.get("selectedAccount")
            for key, item in _children(accounts):
                if isinstance(item, dict) and _address(item.get("address")):
                    target = path+"/internalAccounts"+("/accounts" if "accounts" in internal else "")+_pointer(key)
                    self.add("wallet_address", target, address=item["address"], account_id=key,
                             selected=key == selected_id if selected_id else None)

    def networks(self, value, path):
        def project(item, pointer, declared=None):
            if not isinstance(item, dict):
                return
            chain = item.get("chainId", declared)
            title = item.get("nickname", item.get("name"))
            urls = []
            for field in ("rpcUrl", "rpcTarget", "rpcURL", "url"):
                if field in item:
                    urls.append((item[field], pointer+_pointer(field)))
            for field in ("rpcEndpoints", "rpcUrls"):
                for i, endpoint in _children(item.get(field)):
                    target = pointer+_pointer(field)+_pointer(i)
                    if isinstance(endpoint, dict):
                        endpoint = endpoint.get("url")
                        target += "/url"
                    urls.append((endpoint, target))
            if not urls and chain is not None:
                self.add("wallet_network", pointer, chain_id=chain, name=title)
            for url, target in urls:
                if details := _rpc(url):
                    self.add("wallet_network", target, chain_id=chain, name=title, **details)
                else:
                    self.out.issue("RPC 地址格式无效", json_pointer=target)

        project(value, path)
        for field in ("providerConfig", "provider"):
            project(value.get(field), path+_pointer(field))
        for field in ("networkConfigurations", "networkConfigurationsByChainId", "networks"):
            for ident, entry in _children(value.get(field)):
                declared = ident if field == "networkConfigurationsByChainId" else None
                project(entry, path+_pointer(field)+_pointer(ident), declared)

    def transactions(self, value, path):
        for i, tx in _children(value.get("transactions")):
            target = path+"/transactions"+_pointer(i)
            if not isinstance(tx, dict):
                self.out.issue("交易条目格式无效", json_pointer=target)
                continue
            params = tx.get("txParams", tx.get("params", tx))
            if not isinstance(params, dict):
                self.out.issue("交易参数格式无效", json_pointer=target)
                continue
            raw = tx.get("time", tx.get("timestamp"))
            timing = source_clock(raw, "unix_ms") if "time" in tx else time_fields(raw, unix_unit="auto")
            amount = params.get("value")
            facts = {"hash": tx.get("hash", tx.get("txHash", tx.get("transactionHash"))),
                     "from": params.get("from"), "to": params.get("to"), "value": amount,
                     "value_wei": _amount(amount), "chain_id": tx.get("chainId", params.get("chainId")),
                     "transaction_id": tx.get("id"), "status": tx.get("status"), "time": raw}
            if not any(facts[k] for k in ("hash", "from", "to", "transaction_id")):
                self.out.issue("交易缺少标识与收发方", json_pointer=target)
                continue
            self.add("wallet_transaction", target, **facts, **timing)

    def vault_metadata(self, value, path):
        if "vault" not in value:
            return
        envelope = value["vault"]
        if isinstance(envelope, str):
            envelope = self.decode(envelope.encode(), path+"/vault")
        if not isinstance(envelope, dict):
            self.out.issue("金库封装无法确认", json_pointer=path+"/vault")
            return
        fields = {k: _shape(envelope[k]) for k in ("data", "cipher", "ciphertext", "iv", "salt", "keyMetadata")
                  if k in envelope}
        complete = all(type(envelope.get(k)) is str and envelope[k] for k in ("iv", "salt")) and any(
            type(envelope.get(k)) is str and envelope[k] for k in ("cipher", "ciphertext", "data"))
        self.add("wallet_vault_metadata", path+"/vault", encrypted_vault=complete, fields=fields)
        if not complete:
            self.out.issue("金库封装缺少有效结构字段", json_pointer=path+"/vault")

    def decode(self, raw, path):
        self.remaining -= len(raw)
        if self.remaining < 0 or len(raw) > FILE_LIMIT:
            raise Limit
        try:
            return json_value(raw)
        except (ValueError, RecursionError):
            self.out.issue("扩展存储 JSON 无效", json_pointer=path, **self.location)
            return None

    def visit(self, value, path="", controller=None, depth=0):
        self.visits += 1
        if self.visits % 128 == 0:
            self.out.ctx.check()
        if self.visits > 32768 or depth > 12:
            raise Limit
        if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
            value = self.decode(value.encode(), path)
        if controller:
            if not isinstance(value, dict):
                self.out.issue("控制器对象无效", controller=controller, json_pointer=path)
                return
            self.controller = controller
            if controller in ("PreferencesController", "AccountsController"):
                self.accounts(value, path)
            elif controller == "TransactionController":
                self.transactions(value, path)
            elif controller == "NetworkController":
                self.networks(value, path)
            elif controller == "KeyringController":
                self.vault_metadata(value, path)
            return
        for key, child in _children(value):
            if key in CONTROLLERS:
                self.visit(child, path+_pointer(key), key, depth+1)
            elif isinstance(child, (dict, list)) or key in ("data", "state", "value", "metamask"):
                if len(str(key)) > 512:
                    self.out.issue("扩展 JSON 路径分量超限", json_pointer=path)
                    continue
                self.visit(child, path+_pointer(key), depth=depth+1)

    def storage(self, stream, kind, size):
        check = self.out.ctx.check
        records = kvstore.log_records(stream, check) if kind == "log" else kvstore.table_records(stream, size, check)
        for index, record in enumerate(records):
            if index >= 32768:
                raise Limit
            loc = record["loc"]
            if "issue" in record:
                self.out.issue(record["issue"], offset=loc["offset"])
                continue
            fields = record["fields"]
            if fields.get("operation") != "put":
                continue
            if fields.get("batch_complete") is False:
                self.out.issue("写入批次不完整", offset=loc["offset"])
                continue
            raw = record.get("value", b"")
            if raw[:1] == b"\1":
                raw = raw[1:]
            if not raw.lstrip().startswith((b"{", b"[", b'"')):
                continue
            key = record["key"]
            controller = key.decode("ascii", "ignore") if len(key) <= 128 and key.isascii() else None
            self.location = dict(storage=loc, storage_format=kind, sequence=fields["sequence"],
                                 checksum=fields.get("checksum"), compression=fields.get("compression"))
            doc = self.decode(raw, "")
            if doc is not None:
                self.visit(doc, controller=controller if controller in CONTROLLERS else None)


def _extension(node):
    relative = node["relative"].replace("\\", "/").lower()
    # Only inspect the registered path string, including for a single-file import.
    path = relative if node["source"] else node["path"].replace("\\", "/").lower()
    match = re.search(r"(?:^|/)local extension settings/([a-p]{32})(?:/|$)", path)
    if match:
        return match[1]
    if METAMASK in path:
        return METAMASK


def analyze(ctx):
    node = ctx.node
    name = node["name"].lower()
    browser = _browser(node["relative"])
    if node["kind"] == "sqlite" or not browser:
        return
    extension = _extension(node)
    hinted = extension or "metamask" in node["relative"].lower() or "local extension settings/" in node["relative"].lower()
    storage = name.endswith((".log", ".ldb", ".sst")) and hinted
    exported = name.endswith(".json") and (hinted or any(key.encode() in ctx.head for key in CONTROLLERS))
    if name not in ("bookmarks", "logins.json") and not storage and not exported:
        return
    out = Observations(ctx, browser)
    wallet = Wallet(out, extension)
    if node["size"] > (32*MIB if storage else FILE_LIMIT):
        out.issue("浏览器文件超过解析预算", size=node["size"])
    else:
        with verified_stream(ctx.ws, node, ctx.check) as stream:
            try:
                if storage:
                    wallet.storage(stream, "log" if name.endswith(".log") else "sst", node["size"])
                else:
                    raw = stream.read(FILE_LIMIT)
                    try:
                        doc = json_value(raw)
                    except (ValueError, RecursionError):
                        out.issue("浏览器 JSON 无效、重复键或超出嵌套预算")
                    else:
                        if name == "bookmarks":
                            _bookmarks(out, doc)
                        elif name == "logins.json":
                            _firefox_logins(out, doc)
                        else:
                            wallet.visit(doc)
            except Limit:
                out.issue("浏览器记录、深度或展开字节超限")
    out.publish()
