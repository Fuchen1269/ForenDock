"""Mattermost-compatible SQLite tables. Distinguish roster rows, posted activity and actual file links."""
from __future__ import annotations

from contextlib import closing

from .im import Keys,add,attachments,column,key,member,membership,position
from .observations import pick

FAMILY = "mattermost"
LAYOUT = "Mattermost SQLite / 1"
TABLES = {"user":"user","users":"user","channel":"channel","channels":"channel",
          "channelmember":"member","channelmembers":"member","channel_members":"member",
          "post":"post","posts":"post","file":"file","files":"file","fileinfo":"file","fileinfos":"file"}


def route(table,c,context,columns):
    def compatible(name,cols):
        role = TABLES.get(name)
        if role=="member":
            return cols & {"channelid","channel_id"} and cols & {"userid","user_id"}
        if role=="file":
            return "id" in cols and cols & {"postid","post_id"} and cols & {"path","name","local_path"}
        if role=="user":
            return "id" in cols and cols & {"username","name","nickname","first_name"}
        if role=="channel":
            return "id" in cols and cols & {"displayname","display_name","name","teamid"}
        if role=="post":
            return ("id" in cols and cols & {"channelid","channel_id"} and cols & {"userid","user_id"}
                    and cols & {"message","createat","create_at","rootid","root_id"})
    if not compatible(table,c):
        return False
    if context.get("app_family")==FAMILY:
        return True
    layouts = {TABLES[t] for t in TABLES if t in columns and compatible(t,columns[t])}
    return "post" in layouts and bool(layouts & {"member","file"}) and "user" in layouts


def _rows(tables,role):
    for table in TABLES:
        if TABLES[table]==role:
            yield from tables.rows(table)


def parse(batch,tables):
    with closing(Keys()) as index:
        for loc,row in _rows(tables,"user"):
            user = pick(row,"id")
            name = column(row,"username","name","nickname","first_name")
            label = row.get(name)
            item = add(batch,FAMILY,LAYOUT,"contact",loc,row,sender_id=user,sender_name=label,
                       source_kind="identity_table",event_type="user",fields=dict(user_id=user),
                       activity_preview=label,issues=[] if key(user) else [dict(error="no_user_id")])
            index.register("user",user,item,display=label,display_field=name,id_field=column(row,"id"))
        for loc,row in _rows(tables,"channel"):
            chat = pick(row,"id")
            label = pick(row,"displayname","display_name","name")
            item = add(batch,FAMILY,LAYOUT,"dialog",loc,row,chat_id=chat,chat_name=label,
                       source_kind="identity_table",event_type="channel",fields=dict(channel_id=chat),
                       activity_preview=label,issues=[] if key(chat) else [dict(error="no_channel_id")])
            index.register("channel",chat,item)
        for loc,row in _rows(tables,"member"):
            member(batch,FAMILY,LAYOUT,loc,row,pick(row,"channelid","channel_id"),pick(row,"userid","user_id"))
        for loc,row in _rows(tables,"post"):
            edges,issues = [],[]
            user_field = column(row,"userid","user_id")
            chat_field = column(row,"channelid","channel_id")
            post,user,chat = pick(row,"id"),row.get(user_field),row.get(chat_field)
            author = index.resolve("user",user,edges,issues,user_field) or {}
            if not key(post) or not key(chat):
                issues.append(dict(error="missing_post_key"))
            typ = pick(row,"type")
            state = membership(row)
            role,event = "post","user_message"
            if state=="former":
                role,event = "removed","deleted_row"
            elif state=="uncertain":
                role,event = "unknown","unclassified"
                issues.append(dict(error="unknown_delete_state"))
            elif isinstance(typ,str) and typ.startswith("system_"):
                role,event = "system","system_event"
            fields = dict(thread_root=pick(row,"rootid","root_id"),kind=typ,
                          edited_at=pick(row,"editat","edit_at"),updated_at=pick(row,"updateat","update_at"),
                          deleted_at=pick(row,"deleteat","delete_at"),file_ids=pick(row,"fileids","file_ids"))
            locations = {}
            if author.get("display_field"):
                fields["author_label"]=author["display"]
                locations["fields","author_label"]=position(author,author["display_field"])
            item = add(batch,FAMILY,LAYOUT,role,loc,row,chat_id=chat,msg_id=post,sender_id=user,
                       sender_name=author.get("display"),body_text=pick(row,"message"),fields=fields,event_type=event,
                       reply_to_msg_id=pick(row,"parentid","parent_id"),edges=edges,issues=issues,locations=locations,
                       record_status="deleted_row" if role=="removed" else "present",
                       time=(column(row,"createat","create_at"),"unix_ms"))
            index.register("post",post,item,user=user,chat=chat,chat_field=chat_field,user_field=user_field)
        for loc,row in _rows(tables,"file"):
            edges,issues,locations = [],[],{}
            post_field = column(row,"postid","post_id")
            post = row.get(post_field)
            ref = index.resolve("post",post,edges,issues,post_field) or {}
            sender = None
            user = {}
            fields = dict(path=pick(row,"path","local_path"),file_id=pick(row,"id"),post_id=post,
                          name=pick(row,"name"),mime=pick(row,"mimetype","mime_type"),size=pick(row,"size"))
            if ref:
                fields["post_user_id"]=ref["user"]
                locations["fields","post_user_id"]=position(ref,ref["user_field"])
                user = index.resolve("user",ref["user"],edges,issues,ref["user_field"]) or {}
                edges[-1]["via"] = ref["obs_id"]
                if user:
                    sender = fields["linked_user_id"] = ref["user"]
                    locations["fields","linked_user_id"]=position(user,user["id_field"])
            claimed = pick(row,"creatorid","creator_id","userid","user_id")
            if claimed is not None and sender is not None and key(claimed)!=key(sender):
                issues.append(dict(error="different_creator_and_post_author",creator=claimed,author=sender))
            if fields["path"] is None:
                issues.append(dict(error="no_local_path"))
            item = add(batch,FAMILY,LAYOUT,"file",loc,row,chat_id=ref.get("chat"),parent_msg_id=post if ref else None,
                       sender_id=sender,sender_name=user.get("display"),source_kind="media_record",event_type="file",
                       fields=fields,locations=locations,activity_preview=fields["path"] or fields["name"],
                       edges=edges,issues=issues,time=(column(row,"createat","create_at"),"unix_ms"))
            attachments(batch,item,row,"post_file")
