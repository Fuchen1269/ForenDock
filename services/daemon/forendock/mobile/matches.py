"""Return the exact source path and value for a literal hit, including non-selected candidates."""
from __future__ import annotations

import json

from ..protocol import encode
from .observations import pointer


def _walk(value, path, needle):
    if isinstance(value, dict):
        for key, item in value.items():
            child = [*path, key]
            if needle in key.casefold():
                yield child, key, "key"
            yield from _walk(item, child, needle)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from _walk(item, [*path, i], needle)
    elif needle in (value if isinstance(value, str) else encode(value).decode()).casefold():
        yield path, value, "value"


def where(row, path, positions, kind):
    locator = dict(row.get("locator") or {})
    if path[0] == "raw_fields" and len(path) > 1:
        if row.get("source_kind")=="custom_template" and len(path)>=3:
            from .observations import projections
            for pos,_ in projections(row):
                if pos["table"]==path[1]:
                    locator=dict(pos,column=path[2])
                    break
        elif "table" in locator:
            locator["column"] = path[1]
        if locator.get("coordinates")=="xlsx_row":
            part = positions.get(tuple(path[:2]))
            if part:
                if kind=="key" and len(path)==2 and part.get("header"):
                    locator.update(part["header"],coordinates="xlsx_header")
                elif kind!="key":
                    locator.update(part)
        if locator.get("coordinates") in ("html_row","html_block","html_attribute"):
            part = positions.get(tuple(path[:2]))
            if part and kind=="key" and len(path)==2:
                if "key_range" in part:
                    locator.update(part)
                    locator.update(offset=part["key_range"][0],byte_range=part["key_range"],
                                   line=part["key_line"],coordinates="html_key")
                elif "attribute" in part:
                    locator.update(part)
            elif part:
                locator.update(part)
        if "logical_row" in locator:
            part = positions.get(tuple(path[:2]))
            if part and kind=="key" and len(path)==2:
                if "key_range" in part:
                    locator.update(part)
                    locator.update(offset=part["key_range"][0],byte_range=part["key_range"],
                                   line=part["key_line"],coordinates="delimited_key")
                else:
                    locator.update(coordinates="delimited_schema",column=path[1],
                                   column_index=part.get("column_index"))
            elif part:
                locator.update(part)
        if "json_pointer" in locator:
            part = positions.get(tuple(path[:2]))
            if part:
                locator.update(part)
                if len(path) == 2 and kind == "key" and "key_range" in part:
                    locator.update(offset=part["key_range"][0], byte_range=part["key_range"],
                                   line=part["key_line"], coordinates="json_key")
                elif len(path) > 2:
                    locator.update(coordinates="json_container", container_pointer=part["json_pointer"])
                    locator["json_pointer"] += "".join("/"+pointer(k) for k in path[2:])
            else:
                locator["json_pointer"] += "".join("/"+pointer(k) for k in path[1:])
                if "byte_range" in locator:
                    locator["coordinates"] = "json_container"
    elif locator.get("coordinates")=="xlsx_row" and path[0]=="fields" and len(path)>=3 and path[1] in ("cells","extra_fields"):
        cells = row["fields"]["cells"]
        cell = cells[path[2]] if path[1]=="cells" else next((c for c in cells if c["column"]==path[2]),None)
        if cell:
            locator.update(cell["position"])
    elif ("logical_row" in locator or "table_index" in locator) and len(path)>=3 and path[0]=="fields" and path[1] in ("values","extra_fields"):
        if kind=="value":
            number = str(path[2]+1) if path[1]=="values" else path[2]
            point = row["fields"].get("extra_positions",{}).get(number) or positions.get(tuple(path[:3]))
            if point:
                locator.update(point)
    elif len(path) >= 2 and tuple(path[:2]) in positions:
        locator.update(positions[tuple(path[:2])])
        if len(path)>2:
            locator["coordinates"] = "json_container"
    elif path[:2] == ["fields", "blob_structures"] and len(path) >= 3:
        locator["column"] = path[2]
        if len(path) >= 5 and path[3] == "nodes":
            node = row["fields"]["blob_structures"][path[2]]["nodes"][path[4]]
            locator.update(node_id=node["id"], byte_range=[node["offset"], node["end"]])
            for key in ("key_path", "coordinates", "decoded_range", "payload_range"):
                if key in node:
                    locator[key] = node[key]
    elif path[:2] == ["fields", "tl"]:
        locator["column"] = next((c for c in row["raw_fields"] if c.casefold() == "data"), "data")
        if len(path) > 2 and (span := row["fields"]["tl"].get("wire_ranges", {}).get(path[2])):
            locator["byte_range"] = span
    elif path[0] in row.get("source_fields", {}):
        locator.update(row["source_fields"][path[0]])
    return locator


def field_positions(db, run, obs, wanted=None):
    positions = {}
    for (data,) in db.execute("SELECT body FROM mobile_field_values WHERE run_id=? AND obs_id=?", (run, obs)):
        detail = json.loads(data)
        path = tuple(detail.get("path") or ())
        part = detail.get("locator") or {}
        if part.get("coordinates")=="html_cell" and path[:1]==("raw_fields",):
            if wanted is None or ("fields","values") in wanted:
                positions["fields","values",part["cell_index"]-1] = part
        if part.get("coordinates")=="delimited_value" and path[:1]==("raw_fields",):
            if wanted is None or ("fields","values") in wanted:
                positions["fields","values",part["column_index"]-1] = part
        if (wanted is None or path in wanted) and part.get("coordinates") in (
                "json_value","delimited_value","xlsx_cell","html_attribute","html_text","html_cell"):
            positions[path] = part
    return positions


def find(row, query, db=None):
    needle = query.casefold()
    roots = ("raw_fields", "fields", "extra_fields")
    matches = [(p, v, k) for key in roots if key in row for p, v, k in _walk(row[key], [key], needle)]
    if not matches:
        # Derived text (for example, a joined Telegram rich-text array) can span multiple source leaves.
        matches = list(_walk({k: v for k, v in row.items() if k not in roots}, [], needle))
    positions = {}
    if db is not None and matches and ({"json_pointer","logical_row","sheet","table_index","block_index","attribute"} & (row.get("locator") or {}).keys()):
        wanted = {tuple(path[:2]) for path, _, _ in matches}
        positions = field_positions(db, row["run_id"], row["obs_id"], wanted)
    return [dict(obs_id=row["obs_id"], run_id=row["run_id"], source_uri=row["source_uri"], path=path,
                 locator=where(row, path, positions, kind), value=value, match=kind) for path, value, kind in matches]


def grouped(item, hits, query):
    result = [hit for s in item["sources"] for hit in hits.get((s["run_id"], s["obs_id"]), ())]
    if not result:
        for name, candidates in item["candidates"].items():
            for c in candidates:
                for path, value, kind in _walk({name: c["value"]}, [], query.casefold()):
                    result.append({**{k: c.get(k) for k in ("obs_id", "run_id", "source_uri", "locator")},
                                   "path": [*c.get("path", ["fields", name]), *path[1:]],
                                   "value": value, "match": kind})
    return result
