"""Structural and relational checks on a single explicitly identified offline source group."""
from __future__ import annotations

import hashlib
import sqlite3
import struct
import tempfile
from contextlib import ExitStack
from pathlib import Path

from .dependencies import check_sqlite_inputs, sqlite_companions, sqlite_owners
from .mobile.service import _page
from .mobile.sqlite_wal import _Group, _connection, _input, _wal, _width, wal_checksum
from .protocol import Fault, encode

MAGIC = b"SQLite format 3\0"
JOURNAL = bytes.fromhex("d9d505f920a163d7")


def _header(stream, size):
    head = stream.read(100)
    if len(head) < 100 or head[:16] != MAGIC:
        return dict(section="header", state="invalid_header", size=size, signature=head[:16].hex())
    width = int.from_bytes(head[16:18], "big")
    width = 65536 if width == 1 else width
    if not _width(width) or width-head[20] < 480:
        return dict(section="header", state="invalid_page_size", size=size, page_size=width)
    version, declared, first_free, free = struct.unpack_from(">4I", head, 24)
    valid_for, revision = struct.unpack_from(">II", head, 92)
    physical, tail = divmod(size, width)
    reliable = bool(declared and version == valid_for)
    missing = max(0, declared-physical) if reliable else None
    state = ("partial_page" if tail else "missing_pages" if missing
             else "extra_pages" if reliable and declared < physical else "ok")
    return dict(section="header", state=state, size=size, page_size=width, physical_pages=physical,
                declared_pages=declared, count_reliable=reliable, missing_pages=missing, tail_bytes=tail,
                missing_range=[physical+1, declared] if missing else None, version_valid_for=valid_for,
                change_counter=version, last_writer=revision, first_free=first_free, free_pages=free,
                write_format=head[18], read_format=head[19], wal_mode=head[18:20] == b"\x02\x02",
                schema_cookie=int.from_bytes(head[40:44], "big"), reserved_bytes=head[20])


def _journal(stream, size):
    head = stream.read(28)
    if not size:
        return dict(section="journal", state="empty", size=0)
    row = dict(section="journal", state="nonempty", size=size, signature=head[:8].hex(),
               rollback_applied=False, readable_header=len(head) == 28 and head[:8] == JOURNAL)
    if row["readable_header"]:
        count, nonce, pages, sector, width = struct.unpack_from(">5I", head, 8)
        row.update(record_count=count, nonce=nonce, initial_pages=pages, sector_size=sector, page_size=width,
                   plausible_geometry=_width(width) and _width(sector) and sector <= size)
    return row


def _shm(stream, info, wal):
    data = stream.read(96)
    row = dict(section="shm", copies_equal=len(data) == 96 and data[:48] == data[48:96],
               authoritative=False)
    if len(data) != 96:
        return dict(row, state="truncated")
    endian = next((e for e in ("<", ">") if struct.unpack_from(e+"I",data)[0] == 3007000), None)
    if endian is None:
        return dict(row, state="unknown_header")
    version, _, change, init, big, width, mx, pages, a, b = struct.unpack_from(endian+"IIIBBHIIII", data)
    width = 65536 if width == 1 else width
    valid = wal_checksum(data[:40], endian == ">") == struct.unpack_from(endian+"II",data,40)
    row.update(mx_frame=mx, pages=pages, page_size=width, header_checksum_valid=valid, initialized=init,
               version=version, change_counter=change, big_endian_checksum=big, salts=data[32:40].hex())
    if not (valid and init == 1 and row["copies_equal"] and _width(width)):
        return dict(row, state="invalid_index")
    if not wal or not info.get("commits"):
        return dict(row, state="no_verified_log")
    commit = info["commits"][-1]
    wal.seek(info["frames"][commit["commit_frame"]-1]["offset"]-8)
    matched = (mx == commit["commit_frame"] and pages == commit["db_size_after_commit"] and
               width == info["page_size"] and big == info["big_endian"] and
               data[32:40] == struct.pack(">II", info["salt1"], info["salt2"]) and
               wal.read(8) == struct.pack(">II", a, b))
    return dict(row, state="consistent_header" if matched else "mismatch")


def _checks(db, full, details):
    test = "integrity_check" if full else "quick_check"
    statuses = {}
    for name in (test, "foreign_key_check"):
        sql = "PRAGMA main."+name+("(101)" if name == test else "")
        size, count, ok = 0, 0, False
        try:
            for raw in db.execute(sql):
                if name == test and raw == ("ok",):
                    ok = True
                    continue
                item = (dict(section=name, issue=raw[0]) if name == test else
                        dict(section=name, table=raw[0], rowid=raw[1], parent=raw[2], foreign_key=raw[3]))
                size += len(encode(item))
                if size > 1024**2 or count >= 100:
                    statuses[name] = "incomplete"
                    details.append(dict(section=name, reason="detail_budget", reported=count, more=True))
                    break
                details.append(item)
                count += 1
            else:
                statuses[name] = "failed" if count else "ok" if ok or name != test else "unknown"
        except (sqlite3.Error, UnicodeError, MemoryError) as error:
            code = getattr(error, "sqlite_errorname", type(error).__name__)
            statuses[name] = "failed" if code in ("SQLITE_CORRUPT", "SQLITE_NOTADB") else "incomplete"
            details.append(dict(section=name, reason=code, message=str(error), reported=count))
    return statuses


def _log_summary(info, wal_size):
    commits, frames = info["commits"], info["frames"]
    last = commits[-1]["commit_frame"] if commits else 0
    tail = frames[last] if last < len(frames) else None
    return dict(section="wal", state=info["wal_status"], size=wal_size, partial=info["partial"],
                page_size=info["page_size"], verified_commits=len(commits), frames=len(frames), last_verified_frame=last,
                unverified_frames=len(frames)-last, first_unverified_frame=tail["frame"] if tail else None,
                first_unverified_offset=tail["offset"]-24 if tail else None,
                tail_bytes=info.get("tail_bytes",0), limit_reached=bool(info.get("limit_reached")),
                unexamined_bytes=max(0,wal_size-(frames[-1]["offset"]+info["page_size"] if frames else 32)))


def _inputs(ws, uri):
    source = ws.node(uri)
    if source["kind"] != "sqlite":
        owners = sqlite_owners(ws, source)
        if len(owners) == 1:
            source = owners[0]
        elif owners:
            raise Fault("同一伴随件存在多个可能主库")
        else:
            return {"standalone": source}, []
    members = {"main": source}
    for side in sqlite_companions(ws, source):
        members[(side["relative"] if side["source"] else side["path"]).rsplit("-",1)[1]] = side
    check_sqlite_inputs(ws, source, list(members.values()), require_snapshot=False)
    unregistered = []
    if source["source"] is None:
        path = ws.resolve(source["uri"])
        for role in ("wal","journal","shm"):
            side = path.with_name(path.name+"-"+role)
            if role not in members and (side.is_symlink() or side.exists() and side.stat().st_size):
                unregistered.append(role)
    return members, unregistered


def _evaluate(streams, members, unregistered, commit, full):
    rows = []
    meta = dict(check="integrity_check" if full else "quick_check", structural="not_run",
                foreign_keys="not_run", current_confirmed=False, commit_index=None,
                status="unreadable", unregistered=unregistered)
    if "standalone" in streams:
        stream = streams["standalone"]
        head = stream.read(4)
        stream.seek(0)
        if head in (b"7\x7f\x06\x82", b"7\x7f\x06\x83") or members["standalone"]["name"].endswith("-wal"):
            info = _wal(stream,None,0,lambda: None)
            rows.append(_log_summary(info,members["standalone"]["size"]))
            meta["status"] = "orphan_wal"
        else:
            rows.append(_header(stream, members["standalone"]["size"]))
        return meta, rows
    main, wal = streams["main"], streams.get("wal")
    size = members["main"]["size"]
    header = _header(main, size)
    rows.append(header)
    valid = header["state"] in ("ok","extra_pages")
    info = _wal(wal, header.get("page_size") if valid else None, size, lambda: None)
    log = _log_summary(info,members.get("wal",{}).get("size",0))
    rows.append(log)
    if not wal:
        log.update(state="absent", wal_mode=header.get("wal_mode"))
    if "journal" in streams:
        rows.append(_journal(streams["journal"], members["journal"]["size"]))
    shm = _shm(streams["shm"],info,wal) if "shm" in streams else None
    if shm:
        rows.append(shm)
    if members.get("journal",{}).get("size"):
        return dict(meta, status="rollback_unresolved"), rows
    if unregistered:
        return dict(meta, status="unregistered_companions"), rows
    if not valid:
        return dict(meta, status=header["state"]), rows
    total = len(info["commits"])
    index = total if commit is None else commit
    if not 0 <= index <= total:
        raise Fault("指定提交不在已验证区间")
    baseline = _Group.baseline(main,wal,info,size,lambda:None)
    meta.update(first_comparable_commit=baseline, verified_commits=total)
    if index < baseline:
        return dict(meta, status="checkpoint_overlap"), rows
    with ExitStack() as stack:
        if index:
            tmp = stack.enter_context(tempfile.TemporaryDirectory())
            group = _Group(main,wal,info,size,Path(tmp).resolve()/"probe.db",lambda:None)
            group.advance(index)
            path = group.path
        else:
            path = Path(members["main"]["path"])
        try:
            with _connection(path) as db:
                status = _checks(db,full,rows)
        except sqlite3.Error as exc:
            rows.append(dict(section="open", reason=getattr(exc,"sqlite_errorname",type(exc).__name__),message=str(exc)))
            return dict(meta, status="unreadable"), rows
    meta.update(commit_index=index, structural=status[meta["check"]], foreign_keys=status["foreign_key_check"])
    state = ("damaged" if meta["structural"] == "failed" else
             "testing_incomplete" if meta["structural"] != "ok" else
             "verified_prefix_only" if info["partial"] else
             "historical" if index != total else
             "review_shm" if shm and shm["state"] != "consistent_header" else
             "main_only" if header["wal_mode"] and not log["size"] else
             "review_header" if header["state"] != "ok" else "checked")
    meta.update(status=state, current_confirmed=state=="checked")
    return meta, rows


def inspect(ws, uri, commit=None, full=False, cursor=0):
    members, unregistered = _inputs(ws,uri)
    refs = [dict(section="input",role=k,uri=n["uri"],sha256=n["sha256"],size=n["size"],stamp=n["stamp"])
            for k,n in sorted(members.items())]
    for n in members.values():
        ws.resolve(n["uri"])
    signature = hashlib.sha256(encode([2,sqlite3.sqlite_version,refs,unregistered,commit,full])).hexdigest()
    saved = ws.get("integrity", signature)
    if not saved:
        with ExitStack() as stack:
            streams = {role:stack.enter_context(_input(ws.resolve(n["uri"]),n["sha256"],lambda:None))[0]
                       for role,n in members.items()}
            meta,rows = _evaluate(streams,members,unregistered,commit,full)
        saved = dict(meta=meta,rows=refs+rows)
        with ws.transaction():
            if _inputs(ws, uri) != (members,unregistered):
                raise Fault("核查期间数据库来源发生变化")
            for n in members.values():
                ws.resolve(n["uri"])
            ws.put("integrity",signature,saved)
    return _page("数据库一致性分层检查",saved["rows"],cursor,**saved["meta"],signature=signature)
