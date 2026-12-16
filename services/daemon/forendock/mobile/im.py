"""Physical IM roles, type-sensitive foreign keys and layout evidence. Keys never use display labels."""
from __future__ import annotations

import json
import sqlite3

from ..protocol import encode
from .observations import pick


def key(value):
    return encode(value).decode() if type(value) in (int,str) and str(value).strip() else None


def column(row,*names):
    for name in names:
        for col,value in row.items():
            if col.lower()==name.lower() and value is not None:
                return col
    return None


def position(item,field):
    return dict(item["locator"],column=field)


def flag(value):
    v = str(value).strip().lower()
    if v in ("true","1","yes"):
        return True
    if v in ("false","0","no"):
        return False


def membership(row):
    statuses = []
    for field in ("deleteat","delete_at","left_at","removed_at","leave_time"):
        v = pick(row,field)
        if v is not None:
            statuses.append(str(v)!="0" if str(v).isdecimal() else None)
    for field in ("left","is_left","is_deleted","removed","deleted"):
        v = pick(row,field)
        if v is not None:
            statuses.append(flag(v))
    if pick(row,"active","is_active") is not None:
        active = flag(pick(row,"active","is_active"))
        statuses.append(None if active is None else not active)
    if None in statuses or len(set(statuses))>1:
        return "uncertain"
    return "former" if any(statuses) else "member"


class Keys:
    """Disk-backed snapshot keys. Never overwrite duplicate or unresolved references."""
    def __init__(self):
        self.db = sqlite3.connect("")
        self.db.execute("CREATE TABLE refs(kind TEXT, k TEXT, ref TEXT)")
        self.db.execute("CREATE INDEX refs_lookup ON refs(kind,k)")

    def close(self):
        self.db.close()

    @staticmethod
    def _lookup(value, im_scope):
        k = key(value)
        return encode([im_scope, value]).decode() if k and im_scope is not None else k

    def register(self,kind,value,item,*,im_scope=None,**fields):
        if k:=self._lookup(value,im_scope):
            ref = dict(obs_id=item["obs_id"],locator=item["locator"],**fields)
            self.db.execute("INSERT INTO refs VALUES(?,?,?)",(kind,k,encode(ref).decode()))

    def resolve(self,kind,value,edges,issues,source,*,optional=False,im_scope=None):
        if value is None and optional:
            return
        edge = dict(relation="im_key",field=source,target_kind=kind,value=value,scope="same_snapshot")
        if im_scope is not None:
            edge["im_scope"] = im_scope
        edges.append(edge)
        rows = self.db.execute("SELECT ref FROM refs WHERE kind=? AND k=? LIMIT 2",
                               (kind,self._lookup(value,im_scope))).fetchall()
        if len(rows)==1:
            ref = json.loads(rows[0][0])
            edge.update(status="MATCHED",target_obs_id=ref["obs_id"],target_locator=ref["locator"])
            return ref
        status = "AMBIGUOUS" if rows else "UNRESOLVED"
        edge.update(status=status)
        issues.append(dict(error="ambiguous_fk" if rows else "missing_fk",field=source,target_kind=kind,value=value))


def add(batch,family,layout,role,loc,row,*,fields=None,issues=(),edges=(),time=None,locations=None,**attrs):
    from . import qq_nt
    fields = dict(fields or {},layout=layout)
    if layout==qq_nt.LAYOUT:
        attrs["im_scope"] = "qq_nt"
    issues = list(issues)
    if time and time[0] is not None:
        from .activity import point
        name,unit = time
        when = fields["time"] = point(row[name],unit,name)
        if "sec" in when:
            attrs.update(sent_ts=when["sec"],sent_ns=when["nano"])
        elif "issue" in when:
            issues.append(dict(error="unknown_time",field=name,reason=when["issue"]))
    for field in ("sender_id","chat_id","msg_id","parent_msg_id","reply_to_msg_id"):
        if attrs.get(field) is not None and key(attrs[field]) is None:
            issues.append(dict(error="invalid_key",field=field))
            attrs[field] = None
    if attrs.get("body_text") is not None and not isinstance(attrs["body_text"],str):
        issues.append(dict(error="non_text_payload"))
        attrs["body_text"] = None
    for field in ("sender_name","chat_name","activity_preview"):
        if attrs.get(field) is not None and not isinstance(attrs[field],str):
            issues.append(dict(error="non_text_label",field=field))
            attrs[field] = None
    if issues and attrs.get("record_status","present")=="present":
        attrs["record_status"] = "partial"
    context = batch.context
    attrs.update(im_role=role,activity_event=family+"_"+attrs.get("event_type","user_message"),
                 device=context["device"],app_package=context.get("app_package",""),account_id=context["account_id"])
    item = batch.add(family,loc,row,fields=fields,locations=locations,**attrs)
    item["platform"] = context["platform"]
    for issue in issues:
        batch.unknown(item,queue="layout_queue",**issue)
    for edge in edges:
        batch.relation(item,**edge)
    return item


def attachments(batch,item,row,role="file"):
    path = pick(row,"file_path","filepath","local_path","file","path","media_path")
    if path is not None and not isinstance(path,str):
        batch.unknown(item,queue="layout_queue",error="non_text_path")
        return
    batch.attach(item,path,role,declared_size=pick(row,"file_size","size","filesize"),
                 declared_sha256=pick(row,"sha256","file_sha256"))


def member(batch,family,layout,loc,row,chat,user,*,edges=(),issues=()):
    role = membership(row)
    issues = list(issues)
    if key(chat) is None or key(user) is None:
        issues.append(dict(error="missing_membership_key"))
    if role=="uncertain":
        issues.append(dict(error="unknown_membership_state"))
    return add(batch,family,layout,role,loc,row,chat_id=chat,sender_id=user,
               sender_name=pick(row,"display_name","nickname","troopnick","friendnick","name"),
               activity_preview=str(user) if key(user) is not None else None,fields=dict(member_id=user,membership=role),
               source_kind="group_member",event_type="membership",issues=issues,edges=edges)


def describe(batch,coverage):
    """Describe matched tables, even with no rows. Scope is limited to this physical snapshot."""
    from . import enterprise_im,mattermost,qq,qq_nt
    summary = {}
    for table in coverage["tables"]:
        family = table.get("routing",{}).get("parser")
        name = table["table"].lower()
        role = None
        if family in enterprise_im.FAMILIES:
            # Physical table totals are a family-wide denominator, not a tenant roster.
            role = enterprise_im.TABLES.get(name)
        elif family=="mattermost":
            role = {"member":"membership","post":"messages"}.get(mattermost.TABLES.get(name))
        elif family=="whatsapp":
            if name in ("group_participants","group_participant_user") or (
                    name=="zwagroupmember" and any(c.lower()=="zchatsession" for c in table.get("columns") or ())):
                role = "membership"
            elif name in ("message","messages","deleted_messages","zwamessage"):
                role = "messages"
        elif family=="qq":
            if table["routing"].get("layout")==qq_nt.LAYOUT:
                family = "qq_nt"
                if "storage_table" not in table:
                    if name=="group_member":
                        role = "membership"
                    elif name in qq_nt.MESSAGES:
                        role = "messages"
            elif name in qq.MEMBERS:
                role = "membership"
            elif name not in qq.CONTACTS|{"troop"}:
                role = "messages"
        if role:
            complete = table.get("visited") and not table.get("issue") and table.get("read")==table.get("rows")
            stats = summary.setdefault(family,dict(catalog_complete=bool(coverage.get("catalog_complete"))))
            metric = stats.setdefault(role,dict(tables=0,rows_read=0,complete=True))
            metric["tables"]+=1
            metric["rows_read"]+=table["read"]
            metric["complete"] &= bool(complete)
    if summary:
        batch.context["im_coverage"]=summary
