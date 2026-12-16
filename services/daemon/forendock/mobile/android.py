"""Recognizable Android provider layouts. Keep one physical observation per table row."""
from __future__ import annotations

import re
from pathlib import PurePosixPath

from .activity import artifact,point
from .observations import pick


def scope(user):
    if user is None or not re.fullmatch("[0-9]{1,8}",str(user)):
        return None
    return "primary" if int(user)==0 else "user/"+str(int(user))


def path_scope(path):
    # Keep a named dual-app container separate even when it holds its own user/0 directory.
    match = re.search(r"(?:^|/)(?:users|user_de|user|system_ce|system_de|usagestats|emulated)/([0-9]+)(?:/|$)",path)
    return scope(match[1]) if match else None


LOCATION = {"locations", "location", "location_history", "fixes", "position", "gps", "gps_locations",
            "gps_location", "gps_history", "gps_fixes", "gpslocation", "zrtcllocationmo", "zlocation"}
CELL = {"cell", "cells", "cell_info", "cell_location", "cell_history", "cell_towers", "cell_records",
        "celllocation", "celllocationharvest", "ltecelllocation", "base_station", "cellular"}
CLIPBOARD = {"clipboard", "clipboard_history", "clipboard_items", "clips", "pasteboard", "pasteboard_items",
             "zpasteboarditem", "zclipboarditem"}
NOTIFICATIONS = {"notifications", "notification", "notification_history", "notification_log", "bulletins",
                 "bulletin", "znotification", "notification_cache"}


def system_route(table, c):
    if table in CELL | LOCATION and (c & {"cid", "cell_id", "cellid", "ci", "zcid"} and
            c & {"lac", "tac", "zlac", "ztac"} and c & {"mcc", "zmcc"} and c & {"mnc", "zmnc"}):
        return "cell"
    if table in LOCATION and c & {"lat", "latitude", "zlatitude"} and c & {"lng", "lon", "longitude", "zlongitude"}:
        return "location"
    if table in CLIPBOARD and c & {"text", "content", "value", "clip", "clip_text", "ztext", "zvalue", "data"}:
        return "clipboard"
    if table in NOTIFICATIONS and c & {"title", "text", "body", "message", "ztitle", "zbody", "summary",
                                        "post_time", "posted_time_ms"}:
        return "notification"


def route(table,c,context,path):
    android = context["platform"]=="android" or "com.android." in path
    if context["platform"] in {"ios","report","harmony"}:
        return None
    if table=="sms" and "address" in c and c & {"body","date","thread_id","type"}:
        return "android_sms"
    if table=="calls" and "number" in c and c & {"duration","date","type","phone_account_id"}:
        return "android_call"
    if table=="raw_contacts" and "contact_id" in c and c & {"display_name","account_id","deleted","_id"}:
        return "android_raw_contact"
    if table=="data" and "raw_contact_id" in c and c & {"mimetype_id","data1","mimetype"}:
        return "android_contact_data"
    if table=="contacts" and (android or "name_raw_contact_id" in c) and c & {
            "display_name","display_name_alt","name_raw_contact_id","photo_id","has_phone_number"}:
        return "android_contact"
    if not android:
        return None
    if role := system_route(table, c):
        return "android_"+role
    if table in {"usage_events","usagestats","usage_stats","events"} and (
            c & {"package_name","pkg","package"} and c & {"event_type","last_time_active","total_time_in_foreground"}):
        return "android_usage"
    if table in {"package_events","package_history","install_sessions","uninstalled_packages"} and (
            c & {"package_name","package","pkg"}):
        return "android_package_event"
    if table=="urls" and "url" in c and c & {"last_visit_time","visit_count","typed_count"}:
        return "android_browser_url"
    if table=="visits" and {"url","visit_time"}<=c:
        return "android_browser_visit"
    if table=="downloads" and c & {"uri","url","target_path","current_path"} and c & {
            "start_time","lastmod","total_bytes","status","local_filename","_data"}:
        return "android_download"
    if table in {"files","images","video","audio"} and c & {"_data","_display_name","relative_path"} and (
            c & {"date_added","datetaken","media_type","bucket_id","is_trashed"}):
        return "android_media"
    if table in {"wifi_history","wifi_events","wifi_connections"} and "ssid" in c and (
            c & {"event","state","connection_time","last_connected","timestamp"}):
        return "android_wifi"
    if table in {"pdu","part","addr","canonical_addresses","threads"} and (
            "telephony" in path or "mmssms" in path or "mms" in path):
        return "android_"+table
    if table in {"phone_lookup","mimetypes","groups","accounts"} and (
            "contacts" in path or "contact_id" in c or "raw_contact_id" in c and "data_id" in c):
        return "android_"+table
    return None


CLOCKS = {
    "android_call":(("date","unix_ms"),),
    "android_sms":(("date","unix_ms"),("date_sent","unix_ms")),
    "android_pdu":(("date","unix_s"),),
    "android_threads":(("date","unix_ms"),),
    "android_contact":(("contact_last_updated_timestamp","unix_ms"),),
    "android_notification":(("post_time","unix_ms"),("posted_time_ms","unix_ms"),("timestamp_ms","unix_ms")),
    "android_clipboard":(("timestamp_ms","unix_ms"),("created_ms","unix_ms"),("copied_at_ms","unix_ms")),
    "android_cell":(("timestamp_ms","unix_ms"),("time_ms","unix_ms"),("utc_seconds","unix_s")),
    "android_usage":(("timestamp_ms","unix_ms"),("event_time","unix_ms"),("last_time_active","unix_ms")),
    "android_package_event":(("timestamp_ms","unix_ms"),("created_millis","unix_ms"),("event_time","unix_ms")),
    "android_browser_url":(("last_visit_time","webkit_us"),),
    "android_browser_visit":(("visit_time","webkit_us"),),
    "android_download":(("lastmod","unix_ms"),("start_time","webkit_us")),
    "android_media":(("datetaken","unix_ms"),("date_added","unix_s")),
    "android_wifi":(("connection_time","unix_ms"),("last_connected","unix_ms"),("timestamp_ms","unix_ms")),
    "android_location":(("timestamp_ms","unix_ms"),("time_ms","unix_ms"),("utc_seconds","unix_s")),
}
TITLES = {
    "android_contact":("display_name","display_name_alt","lookup"),
    "android_raw_contact":("display_name","display_name_alt","sourceid"),
    "android_contact_data":("data1","data2"),"android_sms":("body",),"android_call":("number",),
    "android_download":("title","uri","target_path"),"android_media":("_display_name","_data"),
    "android_browser_url":("title","url"),"android_notification":("text","title","body"),
    "android_part":("text","name"),"android_wifi":("ssid",)
}
LINKS = {
    "android_raw_contact":(("contact_id","contacts","_id"),("account_id","accounts","_id")),
    "android_contact_data":(("raw_contact_id","raw_contacts","_id"),("mimetype_id","mimetypes","_id")),
    "android_phone_lookup":(("data_id","data","_id"),("raw_contact_id","raw_contacts","_id")),
    "android_sms":(("thread_id","threads","_id"),),
    "android_pdu":(("thread_id","threads","_id"),),
    "android_part":(("mid","pdu","_id"),),
    "android_addr":(("msg_id","pdu","_id"),),
    "android_browser_visit":(("url","urls","id"),("from_visit","visits","id")),
}
REQUIRED = {"android_sms":("body","date","type"),"android_call":("date","duration","type"),
            "android_location":(),"android_contact_data":("raw_contact_id","data1")}
USAGE = {"1":"foreground_or_resumed","2":"background_or_paused","5":"configuration_change",
         "7":"user_interaction","11":"standby_bucket_changed","12":"notification_interruption",
         "15":"screen_interactive","16":"screen_non_interactive","23":"activity_stopped",
         "26":"shutdown","27":"startup"}
CHANGES = {"install":"installed","installed":"installed","add":"installed","update":"updated",
           "updated":"updated","replace":"updated","reinstall":"reinstalled","reinstalled":"reinstalled",
           "uninstall":"removed","uninstalled":"removed","remove":"removed","removed":"removed"}


def _geo(row):
    from decimal import Decimal,InvalidOperation
    lat,lon = pick(row,"latitude","lat","zlatitude"),pick(row,"longitude","lng","lon","zlongitude")
    try:
        if any(type(x) not in (int,float,str) or len(str(x))>64 for x in (lat,lon)):
            return None
        a,b = Decimal(str(lat)),Decimal(str(lon))
        if not (a.is_finite() and b.is_finite() and -90<=a<=90 and -180<=b<=180):
            return None
        return dict(latitude=str(a),longitude=str(b),coordinate_system=pick(row,"crs","coordinate_system"),
                    accuracy=pick(row,"accuracy","horizontal_accuracy","horizontalaccuracy","zhorizontalaccuracy"))
    except InvalidOperation:
        return None


def position_fields(row, table, role, fields, issues):
    """Tower identifiers are identifiers even when a cache also has tower reference coordinates."""
    provider = pick(row, "provider", "source", "location_provider")
    fields["provider"] = provider
    if role == "cell":
        cell = dict(mcc=pick(row, "mcc", "zmcc"), mnc=pick(row, "mnc", "zmnc"),
                    lac=pick(row, "lac", "zlac"), tac=pick(row, "tac", "ztac"),
                    cid=pick(row, "cid", "cell_id", "cellid", "ci", "zcid"))
        # A mixed location history may contain GPS rows with all radio columns NULL.
        if table in CELL or any(v is not None for v in cell.values()):
            fields.update(location_source="cell", **cell)
            if (any(cell[k] is None for k in ("mcc", "mnc", "cid"))
                    or cell["lac"] is None and cell["tac"] is None):
                issues.append("蜂窝小区标识不完整")
            return "cell"
    if coords := _geo(row):
        gps = str(provider).lower() in ("gps", "gnss") or provider is None and table.startswith("gps")
        fields.update(coordinates=coords, location_source="gps" if gps else "coordinates", **coords)
    else:
        issues.append("坐标不完整或超出范围")
    return "location"


def residual_fields(row, role, fields, values):
    notification = role == "notification"
    layer = "notification_summary" if notification else "clipboard_residual"
    fields.update(evidence_layer=layer, read_confirmed=False, sent_confirmed=False, title=pick(row, "title", "ztitle"))
    values.update(evidence_state="NOTIFICATION_ONLY" if notification else "CLIPBOARD_RESIDUAL",
                  evidence_layer=layer)
    body = pick(row, "text", "body", "content", "clip_text", "message", "value", "clip", "ztext", "zbody",
                "zvalue", "summary", "data", "title", "ztitle")
    return "notification_only" if notification else layer, body


def table_records(batch,tables,event):
    for table in tables.names:
        for loc,row in tables.rows(table):
            g = lambda *keys:pick(row,*keys)
            missing = [k for k in REQUIRED.get(event,()) if g(k) is None]
            issues = ["缺少字段 "+k for k in missing]
            values,fields = {},{}
            package = g("pkg","package","package_name","owner_package_name")
            body = g(*TITLES.get(event,("name","number","address","package_name","package","pkg")))
            source = "system_record"
            clock = None
            for column,unit in CLOCKS.get(event,()):
                raw = g(column)
                if raw is not None:
                    if raw in (0,"0") and column in {"date_sent","last_visit_time","datetaken","last_time_active"}:
                        fields.setdefault("unset_clocks",[]).append(column)
                        continue
                    clock = point(raw,unit,column)
                    break
            if event=="android_sms":
                values.update(chat_id=g("thread_id"),msg_id=g("_id"),sender_id=g("address") if g("type") in (1,"1") else None,
                              direction={"1":"RECEIVED","2":"SENT"}.get(str(g("type")),"UNKNOWN"))
                fields.update(address=g("address"),read=g("read"),subscription=g("sub_id"),
                              sms_type={"1":"inbox","2":"sent","3":"draft","4":"outbox",
                                        "5":"failed","6":"queued"}.get(str(g("type")),"unknown"))
                if g("type") in ("3",3):
                    source = "draft"
            elif event=="android_call":
                fields.update(call_type={"1":"incoming","2":"outgoing","3":"missed","4":"voicemail",
                              "5":"rejected","6":"blocked","7":"answered_externally"}.get(str(g("type")),"unknown"),
                              number=g("number"),duration_seconds=g("duration"))
            elif event in {"android_notification", "android_clipboard"}:
                source, body = residual_fields(row, event[8:], fields, values)
            elif event=="android_usage":
                fields["usage_type"] = USAGE.get(str(g("event_type")),"unknown_or_aggregate")
            elif event=="android_package_event":
                action = g("action","event","event_type","operation")
                fields["change"] = CHANGES.get(str(action).casefold(),"removed" if table=="uninstalled_packages" else None)
                if not fields["change"]:
                    issues.append("没有明确的安装、更新、重装或卸载事件")
            elif event=="android_download":
                fields.update(download_status=g("status","state"),declared_bytes=g("total_bytes"),
                              received_bytes=g("current_bytes","received_bytes"))
            elif event=="android_media":
                fields.update(path=g("_data"),trashed=g("is_trashed"),pending=g("is_pending"),media_type=g("media_type"))
                if name:=g("_display_name"):
                    body = name
            elif event=="android_wifi":
                fields.update(network=g("ssid"),event=g("event","state"))
            label = event
            if event in {"android_location", "android_cell"}:
                label = "android_"+position_fields(row, table, event[8:], fields, issues)
            elif event=="android_media" and g("lat","latitude","longitude","lon","lng") is not None:
                if coords:=_geo(row):
                    fields["coordinates"] = coords
                else:
                    issues.append("坐标不完整或超出范围")
            if event in {"android_location","android_cell","android_wifi","android_usage"} and not clock:
                issues.append("没有单位明确的时间字段")
            if g("deleted") in (1,"1"):
                values.update(evidence_state="EXPLICITLY_DELETED",record_status="deleted_row")
            item = artifact(batch,"android",label,loc,row,fields=fields,when=clock,
                            package=package if isinstance(package,str) else None,body=body,source=source,
                            layout="Android provider · "+loc["table"]+" / 1",issues=issues,**values)
            for field,target,column in LINKS.get(event,()):
                if g(field) is not None:
                    batch.relation(item,"foreign_key",field=field,target_table=target,target_field=column,
                                   value=g(field),scope="same_snapshot")
            if event=="android_media" and isinstance(body,str):
                path = g("_data") or str(PurePosixPath(str(g("relative_path") or ""))/body)
                batch.attach(item,path,role="media_index",declared_size=g("_size"))
