import {fileField,memberPosition} from "./api.js"
import type {ActivityRow,Dict,Replies} from "./api.js"
import type {Markup} from "./ui.js"
import type {Desk,Values} from "./desk.js"
import type {Params} from "./protocol.js"
import {readPage,type Decoded} from "./mobile.js"
import {h,ib,button,submit,badge,field,pretty,empty,options,short} from "./ui.js"

const labels:Values={
  qq_user_message:"QQ 消息",qq_contact:"QQ 好友",qq_troop:"QQ群",qq_membership:"QQ群成员",
  qq_merged_forward:"QQ 合并转发",qq_forward_child:"QQ 转发子项",qq_system_event:"QQ 系统事件",qq_unclassified:"QQ 类型待核",
  qq_deleted_row:"QQ 删除标记",qq_revoked_placeholder:"QQ 撤回占位",qq_unparsed_message:"QQ 未解释对象",
  mattermost_user:"Mattermost 用户",mattermost_channel:"Mattermost 频道",mattermost_membership:"频道成员",
  mattermost_file:"频道文件",mattermost_user_message:"频道发言",mattermost_deleted_row:"频道删除标记",mattermost_system_event:"频道事件",
  whatsapp_user_message:"WhatsApp 消息",whatsapp_system_event:"WhatsApp 系统事件",whatsapp_revoked_placeholder:"WhatsApp 撤回占位",
  whatsapp_deleted_row:"WhatsApp 删除标记",whatsapp_unclassified:"WhatsApp 类型待核",whatsapp_chat:"WhatsApp 会话",
  whatsapp_membership:"WhatsApp 群成员",whatsapp_wa_contacts:"WhatsApp 联系人",whatsapp_jid:"WhatsApp 标识",
  whatsapp_message_media:"WhatsApp 媒体",whatsapp_message_quoted:"WhatsApp 引文",whatsapp_messages_quotes:"WhatsApp 旧版引文",
  whatsapp_zwachatsession:"iOS WhatsApp 会话",whatsapp_zwagroupmember:"iOS WhatsApp 群信息",whatsapp_zwamediaitem:"iOS WhatsApp 媒体",
  binary_structure:"二进制结构",storage_put:"物理写入",storage_delete:"键删除标记",storage_table_footer:"块表页脚",storage_meta_index:"元数据索引",
  storage_unparsed:"未解释存储区间",storage_empty_batch:"空批次",storage_version_edit:"版本描述",
  storage_file_added:"加入表清单",storage_file_removed:"移出表清单",storage_uninterpreted:"未知内部键",
  storage_metadata:"存储元数据",storage_flagged:"同步状态待核",module:"安装包描述",package_default:"包内默认记录",package_preference:"包内偏好",harmony_unparsed:"未解释项",
  note:"便签",backup_info:"备份描述",kv_record:"键值记录",
  ios_sms:"短信与 iMessage",ios_handle:"通信地址",ios_chat:"短信会话",ios_attachment:"短信附件",
  ios_chat_message_join:"会话与短信",ios_chat_handle_join:"会话与地址",ios_message_attachment_join:"短信与附件",
  ios_contact:"通讯录",ios_contact_value:"通讯录字段",ios_abmultivaluelabel:"通讯录标签",ios_call:"通话记录",
  ios_legacy_call:"早期通话记录",ios_safari_item:"Safari 地址",ios_safari_visit:"Safari 访问",ios_bookmark:"书签",
  ios_note_object:"备忘录对象",ios_note_data:"备忘录载荷",ios_note:"备忘录",ios_note_body:"备忘录正文",
  ios_usage:"应用活动流",ios_user_activity:"用户活动记录",photo_asset:"相册资产",photo_history:"历史资产记录",
  album:"相簿",asset_attributes:"资产属性",unmatched_attributes:"待关联属性",preference:"带类型的偏好",
  verified_read_event:"明确阅读记录",download_event:"下载事件",preload_cache:"预加载",cache_only:"缓存线索",
  reading_unclassified:"待核阅读记录",
  android_boot:"启动标记",android_property:"设备属性",android_unparsed:"未解释片段",android_package:"包清单",
  android_package_list:"包与 UID",android_installed:"安装时间",android_updated:"更新时间",android_package_file_time:"包文件时间",
  android_user:"系统用户",android_package_state:"用户安装状态",android_package_event:"安装变更",android_usage:"应用使用",
  android_preference:"应用偏好",android_setting:"系统设置",android_contact:"联系人",android_raw_contact:"来源联系人",
  android_contact_data:"联系人字段",android_call:"通话",android_sms:"短信",android_notification:"通知",android_media:"媒体索引",
  android_browser_visit:"网页访问",android_browser_url:"浏览地址",android_wifi:"网络历史",android_location:"位置",
  android_download:"下载",android_threads:"短信会话",android_part:"彩信内容",android_pdu:"彩信",user_message:"消息"
}
const title=(key:string)=>labels[key]??key
const origins:Values={"":"全部来源类型",package:"安装包",expanded_layout:"展开目录",
  expanded_backup:"展开备份",backup_descriptor:"备份描述",app_directory:"应用目录"}
const platforms:Values={"":"所有系统",unknown:"未归属",android:"Android",ios:"iOS",harmony:"鸿蒙",report:"报告",desktop_export:"桌面导出"}
const sections:Values={record:"原始记录与解释",source:"来源与运行",unknowns:"待核事项",relations:"关联键",attachments:"附件",field_values:"字段"}
const filters:Values={all:"全部账号",members:"当前名单",posters:"发过言",only_posters:"发言但不在名单",
  silent:"名单内未见发言",former:"离开记录",markers:"删除或撤回",conflicts:"成员状态待核"}
const evidenceLabels:Values={current:"成员行",former:"离开记录",post:"发言",uncertain:"状态待核",removed:"删除行",revoked:"撤回行"}
type Query=Params["activity.events"]

function neighbor(sec:number,nano:number,delta:number){
  const raw=BigInt(sec+delta)*1000000000n+BigInt(nano)
  const magnitude=raw<0n?-raw:raw
  return (raw<0n?"-":"")+String(magnitude/1000000000n)+"."+String(magnitude%1000000000n).padStart(9,"0")
}

export class ActivityPane {
  private groups?:Decoded<Replies["activity.groups"]>
  private list?:Decoded<Replies["activity.events"]>
  private detail?:Decoded<Replies["activity.get"]>
  private roster?:Decoded<Replies["activity.roster"]>
  private query:Query={}
  private revision=0
  assist=false
  private ownerVersion?:number
  constructor(private app:Desk){}
  get current(){return this.detail?.obs_id}
  invalidate(){this.roster=this.ownerVersion=undefined;this.groups=this.list=this.detail=undefined}
  useVersion(version:number){
    this.invalidate()
    this.ownerVersion=version
  }
  async load(signal:AbortSignal,append=false,focus?:{run_id:string,obs_id:string}){
    const api=this.app.api
    const list=await readPage(signal,cursor=>api.get("activity.events",{...this.query,cursor},signal),append?this.list:undefined,16)
    signal.throwIfAborted()
    if(!this.groups||this.groups.state_version!==list.state_version)await this.groupPage(signal,false)
    if(this.groups?.state_version!==list.state_version)throw new Error("活动来源已更新，请刷新")
    if(focus||this.detail?.state_version!==list.state_version){
      this.detail=undefined
      this.roster=undefined
    }
    this.list=list
    if(focus)await this.open(focus,signal)
    else if(!this.detail&&list.items.length)await this.open(list.items[0],signal)
  }
  private async groupPage(signal:AbortSignal,append:boolean){
    this.groups=await readPage(signal,cursor=>this.app.api.get("activity.groups",{cursor},signal),append?this.groups:undefined,26)
  }
  async open(ref:{run_id:string,obs_id:string},signal:AbortSignal,append=false){
    this.assist=false
    const {run_id,obs_id}=ref
    const expected_version=this.ownerVersion??this.list?.state_version
    const view=this.ownerVersion===undefined?"full":"inspect"
    const doc=await readPage(signal,cursor=>this.app.api.get("activity.get",{run_id,obs_id,cursor,view,expected_version},signal),append?this.detail:undefined,14)
    if(doc.state_version!==expected_version)throw new Error("来源已更新，请重新选取记录")
    if(!append)this.roster=undefined
    this.detail=doc
  }
  private async compare(signal:AbortSignal,mode:string,more=false){
    const {run_id,obs_id}=this.detail!
    const page=await readPage(signal,cursor=>this.app.api.get("activity.roster",{run_id,obs_id,mode,cursor},signal),
      more?this.roster:undefined,14)
    if(page.state_version!==this.detail?.state_version)throw new Error("会话来源已变化，请刷新后再核对")
    this.roster=page
  }
  private participants(){
    const result=this.roster
    if(!result)return ""
    const s=result.summary,coverage=result.coverage
    return h`<section class="activity-roster">
      <header><h4>同一会话 · 账号去重</h4>${ib("mobile-active-hide","收起名单","close")}</header>
      <div class="row wrap-row">${badge("名单 "+s.members)}${badge("发言 "+s.posters)}
        ${badge("名单外发言 "+s.posters_without_membership)}</div>
      <small>仅统计此库内有账号的记录。转发子项、系统事件、删除和撤回标记不计入发言。</small>
      ${(!coverage.catalog_complete||!coverage.membership?.complete||!coverage.messages?.complete)&&
        h`<p class="notice warn">${!coverage.membership?"未识别成员表。":""}${!coverage.messages?"未识别消息表。":""}仅代表可见记录，不能推断完整人数。</p>`}
      ${s.without_actor>0&&h`<small>另有 ${s.without_actor} 条缺少账号</small>`}
      <form class="row" data-form="mobile-active-scope">
        <select name="mode" aria-label="成员范围">${options(filters,result.mode)}</select>${submit("核对","search","small")}
      </form>
      ${result.items.map((r,i)=>h`<div class="member-line">
        <strong>${pretty(r.actor)}</strong>
        <small>名单 ${r.present} · 发言 ${r.posts} · 离开 ${r.former} · 删除或撤回 ${r.removed+r.revoked}</small>
        <div class="row wrap-row">${Object.keys(r.refs).map(k=>button("mobile-active-basis",evidenceLabels[k],"target",i+"."+k,"small subtle"))}</div>
      </div>`)}
      ${!result.items.length&&empty("当前范围未见账号")}
      ${result.next!=null&&button("mobile-active-moremembers","更多账号","down","","small full")}
    </section>`
  }
  left(){
    let prior=""
    return h`<div class="activity-head">
      <header><h3>设备与应用</h3>${ib("mobile-active-reset","查看全部","refresh")}</header>
      <small>按来源分组 · 记录数包含无时间项</small>
    </div><div class="activity-scopes" data-scroll="activity-scopes">
      ${this.groups?.items.map((group,i)=>{
        const where=[platforms[group.platform]??group.platform,group.device,group.user_space,group.origin&&origins[group.origin]].filter(Boolean).join(" · ")
        const changed=where!==prior
        prior=where
        const on=group.event===this.query.event&&group.device===this.query.device&&group.user_space===this.query.user_space
          &&group.origin===this.query.origin&&group.package===this.query.package&&group.platform===this.query.platform
        return h`${changed&&h`<h4>${where}</h4>`}
          <button data-act="mobile-active-group" data-id="${i}" aria-pressed="${String(on)}">
          <span><strong>${title(group.event)}</strong><small>${group.package||"系统"} · ${group.files} 个来源</small>
            ${group.keyed>0&&h`<small>${group.keyed} 条含资源键 · ${group.resources} 个不同键</small>`}</span>
          ${badge(group.records)}</button>`
      })}
      ${this.groups?.next!=null&&button("mobile-active-moregroups","更多分组","down","","small")}
      ${this.groups&&!this.groups.items.length&&empty("暂无系统记录")}
    </div><div class="activity-head row wrap-row">${button("mobile-view","检材覆盖","file","coverage","small")}
      ${button("mobile-view","恢复结果","history","history","small")}</div>`
  }
  center(){
    const q=this.query
    return h`<div class="activity-stream">
      <form class="stack-sm" data-form="mobile-active-filter" data-keep="events-${this.revision}">
        <div class="row wrap-row">
          <select class="fit" name="platform" aria-label="系统">${options(platforms,q.platform||"")}</select>
          <input type="search" name="text" aria-label="查找系统记录" placeholder="搜索原始字段或记录" value="${q.text}">
          ${submit("筛选","search","small primary")}
        </div>
        <details class="fold" data-state="events-filter"><summary>设备、应用和时间范围</summary>
          <div class="form-grid">
            <label>来源类型<select name="origin">${options(origins,q.origin||"")}</select></label>
            ${field("设备","device",q.device,"导入目录中的设备标识")}
            ${field("用户空间","user_space",q.user_space,"primary 或 user/10")}
            ${field("应用包","package",q.package,"完整包名")}
            ${field("事件类型","event",q.event,"按左侧分组选取")}
            ${field("开始时间","since",q.since,"Unix 或含时区时间")}
            ${field("结束时间","until",q.until,"含端点")}
          </div>
        </details>
        <div class="row wrap-row">
          <label class="check"><input type="checkbox" name="with_messages" ${q.with_messages&&"checked"}>对照其他有时间的消息</label>
          <label class="check"><input type="checkbox" name="descending" ${q.descending&&"checked"}>最新在前</label>
          <span class="spacer"></span>${button("mobile-active-assist",this.assist?"证据详情":"协作队列","", "","small subtle")}
        </div>
      </form>
      <div class="row wrap-row activity-range">
        ${q.event&&badge(title(q.event))}
        <small>${this.list?.zone} · 同时出现不代表存在因果关系</small><span class="spacer"></span>
        ${Object.keys(q).length>0&&button("mobile-active-reset","清除筛选","","","small")}
      </div>
      ${this.list?.items.map((e,i)=>this.card(e,i))}
      ${this.list?.next!=null&&button("mobile-active-more","更多记录","down","","small full")}
      ${this.list&&!this.list.items.length&&empty("此范围内没有已定位的记录","检查用户空间、输入类型和未解释片段。")}
    </div>`
  }
  private card(e:ActivityRow,i:number){
    const on=e.obs_id===this.detail?.obs_id&&e.run_id===this.detail.run_id
    return h`<article class="finding activity-card ${on?"selected":""}">
      <button class="activity-row" data-act="mobile-active-open" data-id="${i}">
        <span class="row wrap-row"><strong>${title(e.event)}</strong><span class="spacer"></span>
          ${e.status==="partial"&&badge("待核","amber")}<small>${e.local?.replace("T"," ")||e.utc||"未定位时间"}</small></span>
        ${e.preview!=null&&h`<span class="activity-body">${e.preview}${(e.characters??0)>180&&"… 见原始记录"}</span>`}
        <small>${e.device} · ${e.user_space} · ${e.package||e.family}${e.origin&&" · "+origins[e.origin]}</small>
        <small>${e.relative} ${e.locator.table} ${e.locator.line!=null?" · 第 "+e.locator.line+" 行":""}</small>
      </button>
      ${e.sec!=null&&h`<div class="row wrap-row"><small>${e.clock?.field} ${e.clock?.raw}</small>
        <span class="spacer"></span>${button("mobile-active-near","前后 30 秒","",String(i),"small subtle")}</div>`}
    </article>`
  }
  right(extra?:Markup){
    const doc=this.detail
    const entry=doc?.items.find(r=>r.section==="record")?.value
    const related=(entry?.fields as Dict|undefined)?.mapped_uri
    const loc=entry?.locator as Dict|undefined
    const conflicts=entry?.row_conflicts as Dict[]|undefined
    return h`<aside class="bench-right activity-inspector">
      <div class="activity-head"><header><h3>证据详情</h3>${ib("mobile-active-assist","协作队列","terminal")}</header>
        ${doc&&h`<small>${this.app.name(doc.uri)}</small><div class="row wrap-row">
        ${button("mobile-active-jump","原始位置","target","","small tinted")}
        ${typeof related==="string"&&button("mobile-active-media","查看附件","image",related,"small")}
        ${entry?.im_role!=null&&entry.chat_id!=null&&!this.roster&&button("mobile-active-roster","成员与发言","", "","small")}
        ${entry?.source_kind==="structure"&&button("mobile-active-inspect","解读结构","layers","","small")}
        ${ib("copy","复制检材 URI","copy",doc.uri)}</div>`}
      </div>
      <div class="activity-fields" data-scroll="activity-${doc?.obs_id}">
        ${this.ownerVersion!==undefined&&loc&&h`<div class="thread-coord">
          <b>${loc.table??loc.json_pointer??loc.region??"记录位置"}</b>
          ${loc.line!=null&&h`<span> 第 ${loc.line} 行</span>`}
          ${loc.rowid!=null&&h`<span> · rowid ${loc.rowid}</span>`}
          ${loc.row_commit!=null&&h`<span> · 提交 #${loc.row_commit}</span>`}
          <details class="mobile-detail"><summary>完整定位</summary><pre class="readout">${pretty(loc)}</pre></details></div>`}
        ${extra}
        ${this.participants()}
        ${entry&&h`<h4>${title(String(entry.activity_event??entry.event_type))}</h4>
          <small>${[entry.evidence_state,entry.source_kind].filter(Boolean).join(" · ")}</small>
          ${this.ownerVersion!==undefined&&conflicts?.length?h`<details class="mobile-detail thread-conflicts" open>
            <summary>行内字段冲突 · ${conflicts.length}</summary><pre class="readout">${pretty(conflicts)}</pre></details>`:null}
          ${entry.fields&&h`<pre class="readout">${pretty(entry.fields)}</pre>`}`}
        ${doc?.items.map(({section,value,deferred},i)=>{
          const target=value.target as Dict|undefined
          const item=section==="field_values"
          const canUse=item&&["string","number","boolean"].includes(typeof value.value)
          const coord=value.locator as Dict|undefined
          const physical=item&&fileField(coord)
          const member=item&&memberPosition(coord)
          const shared=item&&memberPosition(coord?.shared)
          const label=item?(value.path as string[]|undefined)?.join(" / ")||String(value.field):sections[section]??section
          return h`<details class="mobile-detail" data-state="activity-${doc.obs_id}-${i}">
            <summary>${label} ${value.status}${deferred?h`<small>明细 ${deferred.bytes} 字节 · 按需复读</small>`:
              item&&h`<small>${short(pretty(value.value)??"",74)}</small>`}</summary>
            ${physical&&h`<div class="row wrap-row">
              ${button("mobile-active-lexeme","原始字节","target",String(i),"small tinted")}
              <code>0x${Number(coord.offset).toString(16).toUpperCase()}</code>
            </div>`}
            ${member&&h`<div class="row wrap-row">
              <code>${coord?.coordinate??coord?.sheet}</code>
              ${button("mobile-active-lexeme",coord?.coordinate?"单元格 XML":"工作表 XML","target",String(i),"small tinted")}
              <code>0x${member.offset.toString(16).toUpperCase()}</code>
              ${shared&&button("mobile-active-shared","共享字符串","target",String(i),"small")}
            </div>`}
            ${deferred&&button("mobile-active-expand","读取完整明细","down",String(i),"small")}
            ${section==="attachments"&&typeof value.mapped_uri==="string"&&button("mobile-active-media","预览附件","image",value.mapped_uri,"small tinted")}
            <pre class="readout">${pretty(value)}</pre>
            ${item&&(value.path as string[]|undefined)?.[0]==="raw_fields"&&
              typeof (value.value as Dict|null)?.blob_bytes==="number"&&button("mobile-active-bytes","解读结构","layers",String(i),"small")}
            ${canUse&&button("mobile-active-cite","引用到答题卡","questions",String(i),"small tinted")}
            ${target?.obs_id&&button("mobile-active-link","查看关联记录","arrow",String(i),"small")}
          </details>`
        })}
        ${doc?.next!=null&&button("mobile-active-fields","更多字段","down","","small")}
        ${!doc&&empty("选择记录查看原值")}
      </div></aside>`
  }
  async act(action:string,id:string,v:Values,signal:AbortSignal){
    const e=this.list?.items[Number(id)],doc=this.detail
    if(action==="expand"&&doc){
      const deferred=doc.items[Number(id)]?.deferred
      if(!deferred)return
      const page=await readPage(signal,cursor=>this.app.api.get("activity.get",{run_id:doc.run_id,obs_id:doc.obs_id,
        view:"item",entry:deferred.entry,cursor,expected_version:doc.state_version},signal),undefined,1)
      signal.throwIfAborted()
      if(!page.items[0]||page.state_version!==doc.state_version)throw new Error("字段已更新，请重新核对")
      doc.items[Number(id)]=page.items[0]
      return
    }
    if(action==="media"){
      const n=await this.app.file(id,signal)
      signal.throwIfAborted()
      return this.app.jump({uri:n.uri})
    }
    if(action==="hide"){this.roster=undefined;return}
    if(action==="roster"&&doc)return this.compare(signal,"all")
    if(action==="scope"&&doc)return this.compare(signal,v.mode)
    if(action==="moremembers"&&doc&&this.roster)return this.compare(signal,this.roster.mode,true)
    if(action==="basis"&&this.roster){
      const [i,key]=id.split(".")
      return this.open(this.roster.items[Number(i)].refs[key],signal)
    }
    if(action==="moregroups")return this.groupPage(signal,true)
    if(action==="more")return this.load(signal,true)
    if(action==="assist"){this.assist=!this.assist;return}
    if(action==="open"&&e)return this.open(e,signal)
    if(action==="fields"&&doc)return this.open(doc,signal,true)
    if(doc&&action==="inspect"){
      const entry=doc.items.find(r=>r.section==="record")?.value
      if(entry?.source_kind==="structure")this.app.work.structure.open({uri:doc.uri,codec:String((entry.fields as Dict).codec)})
      return
    }
    if(doc&&action==="bytes"){
      const slot=doc.items[Number(id)]?.value
      this.app.work.structure.open({uri:doc.uri,run_id:doc.run_id,obs_id:doc.obs_id,column:String(slot.field)})
      return
    }
    if(doc&&(action==="lexeme"||action==="shared")){
      const loc=doc.items[Number(id)]?.value.locator as Dict|undefined
      const target=memberPosition(action==="shared"?loc?.shared:loc)
      if(target)return this.app.jump({...target,view:"hex"})
      if(action==="lexeme"&&fileField(loc))
        return this.app.jump({uri:doc.uri,view:"hex",offset:loc.offset})
      return
    }
    if(doc&&["link","cite","jump"].includes(action)){
      const slot=doc.items[Number(id)]?.value
      if(action==="link")return this.open(slot.target as {run_id:string,obs_id:string},signal)
      const entry=doc.items.find(r=>r.section==="record")!.value
      const fieldLoc=slot?.locator as Dict|undefined
      const loc=action==="cite"&&fileField(fieldLoc)?fieldLoc:entry.locator as Dict
      const table=(loc.storage_table??loc.table) as string|undefined
      const line=(loc.line??loc.start_line) as number|undefined
      const offset=loc.offset as number|undefined
      if(action==="jump"){
        const member=memberPosition(loc)
        if(member)return this.app.jump({...member,view:"hex"})
        const xml=loc.xml_uri as string|undefined
        const ctx=doc.items.find(r=>r.section==="source")?.value.context as Dict|undefined
        const snapshot=ctx?.wal_snapshot as Dict|undefined
        const commit=table?(loc.row_commit??snapshot?.commit_index) as number|undefined:undefined
        if((loc.json_pointer!=null||String(loc.coordinates).startsWith("html_"))&&offset!=null)return this.app.jump({uri:doc.uri,offset,view:"hex"})
        return this.app.jump({uri:xml??doc.uri,table,commit,line:xml?loc.xml_line as number:line,offset:xml?undefined:offset,
          view:table?"sqlite":xml||line?"text":offset!=null?"hex":undefined})
      }
      await this.app.file(doc.uri,signal)
      signal.throwIfAborted()
      const candidate=String(slot.value)
      return this.app.bind({uri:doc.uri,track:"mobile",table,line:table?line:undefined,offset:table?undefined:offset,
        text:"activity.get · "+doc.obs_id+" · "+slot.field,
        candidate:candidate.length<=256&&!/[\r\n]/.test(candidate)?candidate:undefined,
        evidence:{kind:"mobile",obs_id:doc.obs_id,run_id:doc.run_id,path:slot.path}})
    }
    if(action==="group"){
      const g=this.groups!.items[Number(id)]
      this.query={device:g.device,origin:g.origin,platform:g.platform,user_space:g.user_space,event:g.event,package:g.package}
    }else if(action==="near"&&e?.sec!=null){
      this.query={device:e.device,user_space:e.user_space,with_messages:true,since:neighbor(e.sec,e.nano??0,-30),until:neighbor(e.sec,e.nano??0,30)}
    }else if(action==="filter"){
      this.query=Object.fromEntries(Object.entries(v).filter(([,value])=>value!=="")
        .map(([k,value])=>[k,k==="with_messages"||k==="descending"?true:value]))
    }else if(action==="reset")this.query={}
    else return
    this.revision++
    this.list=this.detail=undefined
    await this.load(signal)
  }
}
