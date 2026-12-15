import {mobileJSON} from "./api.js"
import type {Dict,MobileCandidate,MobileDiff,MobileField,MobileHistory,MobileMessage,MobileMetadata,
  MobilePage,MobilePiece,MobilePreview,MobileRef,MobileTotal,Replies} from "./api.js"
import type {Desk,Ref,Values} from "./desk.js"
import type {Params,VfsNode} from "./protocol.js"
import {badge,button,closeModal,empty,field,fileOpts,h,ib,icon,message,modal,object,option,options,
  pretty,put,rows,submit} from "./ui.js"

const views={messages:"消息与来源",diff:"差异对账",history:"历史与残留",template:"未知库映射",ledger:"资金与评测"}
const modes={fused:"多源融合",raw_only:"仅原件",report_only:"仅报告"}
const states:Values={agreed:"一致",conflict:"冲突",only_left:"仅左侧",only_right:"仅右侧",version_diff:"版本不同",
  unparsed:"未解码",out_of_scope:"超出范围",weak_candidate:"弱候选"}
const tiers:Values={committed_wal_history:"已提交 WAL 历史",freelist_record:"空闲页记录",
  live_freeblock_record:"活动页空闲块",unallocated_fragment:"未分配区碎片"}
const reasons:Values={...states,missing_native_id:"缺少原生标识",identity_mismatch:"标识不符",reject_merge:"已驳回合并",
  unmapped_namespace:"来源身份待确认",unmapped_chat:"会话待确认",missing_column:"缺列",filtered:"已过滤",
  not_collected:"未采集",not_present:"未出现",incompatible_semantics:"字段语义不一致"}
const sections:Values={missing:"缺失依据",occurrences:"来源记录",history:"历史版本",relations:"关联",
  related:"关联记录",attachments:"附件",unknowns:"待解析",excluded:"已排除",included:"已计入",pending_review:"待复核"}
const sampleRule={name:"chat",version:1,table_pattern:"messages",
  columns:{msg_id:"id",sender_name:"sender",body_text:"message",sent_ts:"sent"}}
const example=`[
  {"kind":"agreement","amount":"50","unit":"wan"},
  {"kind":"payment","amount":"5","unit":"wan","channel":"bank","account":"A","tx_id":"01","status":"confirmed"},
  {"kind":"payment","amount":"10","unit":"wan","channel":"bank","account":"A","tx_id":"02","status":"confirmed"}
]`
type View=keyof typeof views
type Decoded<T extends MobilePage<unknown>>=Omit<T,"items">&{
  items:Exclude<T["items"][number],MobilePiece|MobileMetadata>[]
}
type Loaded<K extends keyof Replies>=Replies[K] extends MobilePage<unknown>?Decoded<Replies[K]>:never

// The server cursor counts physical pieces. Only return at a complete JSON row boundary.
async function readPage<T extends MobilePage<unknown>>(signal:AbortSignal,fetchPage:(cursor:number)=>Promise<T>,
  previous?:Decoded<T>,limit=8):Promise<Decoded<T>>{
  let cursor=previous?.next??0,version=previous?.state_version,index=-1
  const items:unknown[]=[],parts:string[]=[]
  let meta:Dict={}
  for(;;){
    signal.throwIfAborted()
    const page=await fetchPage(cursor)
    signal.throwIfAborted()
    if(version!==undefined&&version!==page.state_version)throw new Error("移动来源版本已变化，请刷新后重试")
    version=page.state_version
    if(page.next!==null&&page.next<=cursor)throw new Error("移动分页位置没有前进")
    for(const entry of page.items){
      let row=entry
      if(entry&&typeof entry==="object"&&"part" in entry&&"json" in entry){
        const part=entry as MobilePiece
        if(!parts.length)index=part.row_index
        if(index!==part.row_index||part.part!==parts.length)throw new Error("移动记录分段顺序异常")
        parts.push(part.json)
        if(!part.last)continue
        row=mobileJSON(parts.join(""))
        parts.length=0
      }else if(parts.length)throw new Error("移动记录分段不完整")
      if(page.paged_metadata&&(row as MobileMetadata).section==="metadata")meta=(row as MobileMetadata).value
      else items.push(row)
    }
    if(page.next===null&&parts.length)throw new Error("移动记录缺少末段")
    if(page.next===null||(!parts.length&&items.length>=limit)){
      return {...previous,...page,...meta,items:[...previous?.items??[],...items]} as Decoded<T>
    }
    cursor=page.next
  }
}

const raw=(value:unknown)=>h`<pre class="readout">${pretty(value)}</pre>`
const detail=(value:unknown,label="原始字段")=>h`<details class="mobile-detail"><summary>${label}</summary>${raw(value)}</details>`
const more=(next:number|null|undefined,action="mobile-more",text="加载更多")=>
  next!=null&&button(action,text,"down","","small full")
const mark=(state:string)=>badge(states[state]??state,state==="agreed"?"green":state==="conflict"?"red":"amber")
const reason=(key:string)=>reasons[key]??key
const display=(value:unknown)=>typeof value==="string"?value:JSON.stringify(value)
const submitAs=(action:string,label:string,primary=false)=>h`<button type="submit" class="btn small ${primary?"primary":""}" data-submit="${action}">${label}</button>`
const historyToggle=(checked?:boolean)=>h`<label class="check"><input type="checkbox" name="include_history" ${checked&&"checked"}>含 WAL 历史</label>`
const values=(v:Values)=>Object.fromEntries(Object.entries(v).filter(([,value])=>value!==""))

function position(row:MobileRef){
  const loc=row.locator??{}
  const uri=loc.wal_uri||loc.derived||row.source_uri
  const offset=loc.offset??loc.byte_range?.[0]
  if(offset!==undefined||loc.wal_uri)return {uri,offset:offset??0}
  // The raw database viewer rejects live logs. The snapshot's verified frame remains directly readable.
  if(loc.table&&row.wal_snapshot)return {uri:row.wal_snapshot.wal_uri,offset:row.wal_snapshot.offset}
  return {uri,table:loc.table,line:loc.line??loc.start_line}
}
function locationLabel(row:MobileRef){
  const loc=row.locator??{},pos=position(row)
  if(loc.table&&row.wal_snapshot&&!loc.wal_uri&&loc.offset==null){
    return loc.table+(loc.line?" · 第 "+loc.line+" 行":"")+" · 快照末帧 #"+row.wal_snapshot.commit_frame
  }
  if(pos.offset!==undefined)return "0x"+pos.offset.toString(16).toUpperCase()
  if(pos.table)return pos.table+(pos.line?" · 第 "+pos.line+" 行":"")
  if(pos.line)return "第 "+pos.line+" 行"
  return loc.json_pointer||loc.key_path?.join("/")||(loc.sheet?loc.sheet+" · "+loc.row:"")
}

export class MobilePane {
  private view:View="messages"
  private request?:AbortController
  private traceRequest?:AbortController
  private dialog?:HTMLDialogElement
  private inventory?:Loaded<"mobile.inventory">
  private messages?:Loaded<"mobile.messages">
  private diff?:Loaded<"mobile.diff">
  private history?:Loaded<"mobile.history">
  private ledger?:Loaded<"mobile.ledger">
  private benchmark?:Loaded<"mobile.benchmark">
  private tables?:Decoded<MobilePreview>
  private preview?:Decoded<MobilePreview>
  private previewed?:{uri:string,rule:string,version:number}
  private sqlite:VfsNode[]=[]
  private sqliteAfter:number|null=null
  private filters:Params["mobile.messages"]={view:"fused"}
  private compare:Params["mobile.diff"]={}
  private historyFilter:Params["mobile.history"]={}
  private template={uri:"",rule:pretty(sampleRule),rollback_version:""}
  private entries=example
  private unit="wan"
  private info=""
  private error=""
  dirty=true
  constructor(private app:Desk){}

  cancel(){
    this.request?.abort()
    this.request=undefined
    this.traceRequest?.abort()
    this.traceRequest=undefined
    if(this.dialog?.open&&this.dialog.querySelector("[data-mobile-dialog]"))closeModal()
    this.dialog=undefined
  }
  private async run(task:(signal:AbortSignal)=>Promise<void>){
    this.request?.abort()
    const request=this.request=new AbortController()
    this.error=this.info=""
    this.app.paint()
    try{
      await task(request.signal)
    }catch(e){
      if(!request.signal.aborted)this.error=message(e)
    }finally{
      if(this.request===request){
        this.request=undefined
        this.app.paint()
      }
    }
  }
  async refresh(reason:string){
    if(reason==="events"&&(!this.dirty&&!this.messages?.incomplete_index||this.request))return
    if(this.request&&reason!=="tab"&&reason!=="nav")return
    await this.run(signal=>this.load(signal))
  }
  private async sources(signal:AbortSignal,append=false){
    const data=await readPage(signal,cursor=>this.app.api.get("mobile.inventory",{cursor},signal),
      append?this.inventory:undefined)
    signal.throwIfAborted()
    this.inventory=data
  }
  private async databases(signal:AbortSignal,append=false){
    const page=await this.app.api.page("vfs.list",{kinds:["sqlite"],cursor:append?this.sqliteAfter??0:0},60,signal)
    signal.throwIfAborted()
    if(!append)this.sqlite=[]
    this.app.addFiles(this.sqlite,page.items)
    this.sqliteAfter=page.next
    if(!this.template.uri)this.template.uri=(this.sqlite.find(n=>n.name==="chat.sqlite")??this.sqlite[0])?.uri??""
  }
  private async load(signal:AbortSignal,append=false){
    const api=this.app.api
    this.dirty=false
    if(!append&&this.view!=="ledger")await this.sources(signal)
    signal.throwIfAborted()
    switch(this.view){
      case "messages":{
        const data=await readPage(signal,cursor=>api.get("mobile.messages",{...this.filters,cursor},signal),
          append?this.messages:undefined)
        signal.throwIfAborted()
        this.messages=data
        break
      }
      case "diff":{
        const data=await readPage(signal,cursor=>api.get("mobile.diff",{...this.compare,cursor},signal),
          append?this.diff:undefined,12)
        signal.throwIfAborted()
        this.diff=data
        break
      }
      case "history":{
        const data=await readPage(signal,cursor=>api.get("mobile.history",{...this.historyFilter,cursor},signal),
          append?this.history:undefined)
        signal.throwIfAborted()
        this.history=data
        break
      }
      case "template":await this.databases(signal);break
    }
  }

  private jumpLink(ref:MobileRef,label?:string){
    const pos=position(ref)
    return h`<button type="button" class="source" data-act="mobile-jump" data-id="${JSON.stringify(pos)}" title="${pos.uri}">
      ${icon("target",13)} ${label??[this.app.name(pos.uri),locationLabel(ref)].filter(Boolean).join(" · ")}
    </button>`
  }
  private sourceInput(name:string,label:string,value=""){
    return h`<input name="${name}" id="mobile-${name}" list="mobile-sources" aria-label="${label}" placeholder="${label}" value="${value}">`
  }
  private sourceOptions(){
    return h`<datalist id="mobile-sources">${this.inventory?.items.map(s=>option(s.source_uri,s.relative))}</datalist>
      ${more(this.inventory?.next,"mobile-sources","加载更多来源")}`
  }
  private strip(){
    const data=this.inventory
    return h`<section class="mobile-inventory">
      <header><h3>${icon("layers")} 来源覆盖</h3><small>已列 ${data?.items.length??0} 个来源 · 版本 ${data?.state_version??"—"}</small></header>
      <div class="mobile-strip" data-scroll="mobile-strip">${data?.items.map(s=>{
        const unknown=s.counts.unknowns
        const family=Object.keys(s.families).join(" / ")||s.app_family
        return h`<article title="${s.relative}">
          <div class="row compact"><strong class="clip">${family}</strong>${badge(s.user_space,"blue")}</div>
          <small class="clip">${s.platform} · ${this.app.name(s.source_uri)}</small>
          <div class="row compact"><small>${s.counts.observations} 条</small>${badge("未知 "+unknown,unknown?"amber":"")}
            ${s.partial&&badge("部分","amber")}</div>
        </article>`
      })}
      ${data&&!data.items.length&&h`<small>未登记移动来源，请导入手机备份或导出报告。</small>`}
      ${data?.next!=null&&button("mobile-sources","更多来源","arrow","","small")}</div>
    </section>`
  }
  private messageView(){
    const q=this.filters,data=this.messages
    return h`${this.strip()}
      <form class="mobile-search" data-form="mobile-search" data-keep="mobile-search">
        <div class="row wrap-row">
          <select class="fit" name="view" data-change="mobile-filter" aria-label="消息视图">${options(modes,q.view)}</select>
          ${historyToggle(q.include_history)}<span class="spacer"></span>${submit("检索消息","search","small primary")}
        </div>
        <div class="mobile-grid">
          ${[["app_family","应用"],["user_space","用户空间"],["chat_id","会话 ID"],["sender","发送者"],["text","关键词 · 支持单字"],
            ["attachment_sha256","附件 SHA-256"]].map(([k,label])=>h`<input id="mobile-${k}" type="search" name="${k}" placeholder="${label}" aria-label="${label}" value="${q[k as keyof typeof q]}">`)}
        </div>
      </form>
      ${data?.incomplete_index&&h`<p class="notice warn">${icon("clock")} 正在建立索引，当前命中可能不完整。处理结束后请刷新核对。</p>`}
      ${data&&h`<header class="mobile-caption"><strong>${modes[data.view as keyof typeof modes]}</strong>
        <small>已显示 ${data.items.length} 条 · 版本 ${data.state_version}</small></header>
        ${data.items.map((row,i)=>this.messageRow(row,String(i)))}
        ${!data.items.length&&empty("没有匹配的消息","可切换来源范围，或检查会话与用户空间。","search")}
        ${more(data.next)}`}`
  }
  private messageRow(row:MobileMessage,id:string){
    const sender=row.sender_name??row.sender_id
    const origin=row.body_source??row
    return h`<article class="finding mobile-message">
      <header class="row wrap-row">${badge(row.app_family,"green")}${badge(row.user_space)}
        <strong>${sender??row.event_type}</strong><span class="spacer"></span>
        <small>${row.independent_source_count} 条独立来源链</small></header>
      <div class="row wrap-row mobile-meta">
        ${row.chat_id!=null&&h`<span>会话 ${row.chat_id}</span>`}${row.msg_id!=null&&h`<span>消息 ${row.msg_id}</span>`}
        ${row.sent_ts!=null&&h`<code>${row.sent_ts}${row.sent_ns?"."+String(row.sent_ns).padStart(9,"0"):""}</code>`}
        ${row.version_tag!=="current"&&badge(row.version_tag,"blue")}
        ${row.weak_reason&&badge(reason(row.weak_reason),"amber")}
      </div>
      ${row.body_text!=null&&h`<p class="mobile-body">${display(row.body_text)}</p>`}
      ${row.card_title&&h`<p>${row.card_title}</p>`}${row.url&&h`<code>${row.url}</code>`}
      ${row.attachment!=null&&detail(row.attachment,"附件")}
      ${!!row.conflicts.length&&h`<p class="notice warn">存在冲突 · ${row.conflicts.join("、")}</p>`}
      <p class="mobile-path">${this.app.name(origin.source_uri)} · ${origin.source_role} ${locationLabel(origin)}</p>
      <footer class="wrap-row">${this.jumpLink(origin,"定位来源")}
        ${button("mobile-trace","溯源/缺列","layers",id,"small subtle")}
        <span class="spacer"></span>${button("mobile-pin","钉入黑板","pin",id,"small")}
        ${button("mobile-bind","绑定到赛题","questions",id,"small")}</footer>
    </article>`
  }
  private trace(row:MobileRef & {obs_id:string}){
    this.traceRequest?.abort()
    const request=this.traceRequest=new AbortController()
    modal("溯源/缺列",h`<div class="stack-sm" data-mobile-dialog>
      <code>${row.obs_id}</code>
      <form class="row"><input name="field" placeholder="指定字段检查缺列，如 body_text 或 card_title" aria-label="待核字段">
        ${submit("核对字段","search","small primary")}</form>
      <div class="mobile-trace"></div>
    </div>`,true)
    const dialog=this.dialog=document.querySelector<HTMLDialogElement>("#modal")!
    const panel=dialog.querySelector<HTMLElement>(".mobile-trace")!
    const form=dialog.querySelector("form")!
    dialog.addEventListener("close",()=>request.abort(),{once:true,signal:request.signal})
    let active:AbortController|undefined
    const query=async(field:string,previous?:Loaded<"mobile.trace">)=>{
      active?.abort()
      active=new AbortController()
      const signal=AbortSignal.any([active.signal,request.signal])
      panel.setAttribute("aria-busy","true")
      try{
        const data=await readPage(signal,cursor=>this.app.api.get("mobile.trace",{
          obs_id:row.obs_id,field:field||undefined,cursor},signal),previous,16)
        if(signal.aborted||!panel.isConnected||!dialog.open)return
        put(panel,h`<p>${field||"全部原始记录"} · ${data.independent_source_count} 条独立来源链 · 附件出现 ${data.occurrence_count} 次，去重后 ${data.unique_content_count} 个</p>
          ${data.items.map(({section,value})=>h`<article>
            <div class="row wrap-row">${badge(sections[section]??section,section==="missing"?"amber":"green")}
            ${value.source_uri&&this.jumpLink(value as unknown as MobileRef)}
            ${value.reason&&h`<strong>${reason(String(value.reason))}</strong>`}</div>
            ${section==="missing"?h`<small>${value.source_uri} · ${value.field??"记录"}</small>`:raw(value)}
          </article>`)}
          ${!data.items.length&&empty("没有可用来源")}
          ${data.next!==null&&h`<button type="button" class="btn small full">更多来源与关联</button>`}`)
        const next=panel.querySelector<HTMLButtonElement>("button.full")
        if(next)next.onclick=()=>void query(field,data)
      }catch(e){if(!signal.aborted)panel.textContent=message(e)}
      finally{if(!signal.aborted)panel.removeAttribute("aria-busy")}
    }
    form.onsubmit=e=>{e.preventDefault();void query(String(new FormData(form).get("field")??""))}
    void query("")
  }
  private historyView(){
    const q=this.historyFilter,data=this.history
    return h`<form class="mobile-search" data-form="mobile-history" data-keep="mobile-history">
        <div class="row">${this.sourceInput("uri","全部数据库 · 输入或选择 URI",q.uri)}
        <select class="fit" aria-label="历史层级" name="tier" data-change="mobile-filter">
          ${option("","全部层级") }${options(tiers,q.tier)}</select></div>
        <div class="row"><input name="table" aria-label="数据表" id="mobile-table" placeholder="数据表" value="${q.table}">
        ${submit("筛选历史","search","small primary")}</div>
      </form>${this.sourceOptions()}
      ${data&&h`<header class="mobile-caption"><strong>已显示 ${data.items.length} 条</strong><small>字节区间左闭右开</small></header>
      ${data.items.map(row=>this.historyRow(row))}
      ${!data.items.length&&empty("暂无匹配的历史与残留","请核对来源、表名与恢复层级。","clock")}
      ${more(data.next)}`}`
  }
  private historyRow(r:MobileHistory){
    const loc=r.locator??{},first=loc.first_frame??r.first_frame,offset=loc.offset??r.offset
    const range=r.commit_byte_range??r.byte_range
    const ranges=r.byte_ranges??(range?[range]:[])
    return h`<article class="finding mobile-history">
      <header class="row wrap-row">${badge(tiers[r.tier??""]??r.tier??r.version_tag,r.verified_commit?"green":"amber")}
        <strong>${r.table??r.table_candidate}</strong><small>${r.event}</small><span class="spacer"></span>
        ${this.jumpLink(r)}</header>
      ${r.verified_commit&&h`<p>提交 #${r.commit_index} · 帧 ${first!=null?first+"–":""}${r.commit_frame}
        ${r.last_seen_commit!=null&&h` · 最后可见 #${r.last_seen_commit} · 首次缺失 #${r.first_missing_commit}`}</p>`}
      <div class="row wrap-row">${r.page!=null&&badge("页 "+r.page)}
        ${r.commit_page!=null&&badge("末帧页 "+r.commit_page)}
        ${offset!=null&&h`<code>偏移 ${offset}</code>`}
        ${ranges.map(([from,to])=>h`<code>[${from}, ${to})</code>`)}</div>
      ${r.diff&&rows(["列","变更前","变更后"],Object.entries(r.diff).map(([k,v])=>[k,pretty(v.before),pretty(v.after)]))}
      ${r.values&&h`<p class="mobile-body">${JSON.stringify(r.values)}</p>`}
      ${detail(r,"完整记录与定位依据")}
    </article>`
  }

  private diffView(){
    const data=this.diff,q=this.compare
    // A large comparison arrives as a key summary followed by separate field rows.
    const details=new Map<string,MobileField>()
    for(const item of data?.items??[])if("detail" in item)details.set(item.detail.target_id,item.detail)
    const counters:Values={total_keys:"总键数",agreed:"一致",conflicts:"冲突",only_left:"仅左侧",only_right:"仅右侧",
      version_diff:"版本差异",unparsed:"未解码",out_of_scope:"超出范围",weak_candidates:"弱候选"}
    return h`<form class="mobile-search" data-form="mobile-diff" data-keep="mobile-diff">
        <div class="form-grid">${this.sourceInput("left_uri","左侧 · 默认原件",q.left_uri)}
          ${this.sourceInput("right_uri","右侧 · 默认报告",q.right_uri)}</div>
        <div class="row wrap-row">
          <select class="fit" name="status" data-change="mobile-filter" aria-label="对账状态">
            ${option("","全部状态")}${options(states,q.status)}</select>
          ${historyToggle(q.include_history)}<span class="spacer"></span>
          ${submit("对账","refresh","small primary")}
        </div>
      </form>${this.sourceOptions()}
      ${data&&h`<header class="mobile-caption"><strong>全量统计</strong><small>版本 ${data.state_version}</small></header>
        <div class="mobile-summary">${Object.entries(counters).map(([key,label])=>h`<div>
          <b>${data.summary[key]??0}</b><small>${label}</small>
        </div>`)}</div>
        ${data.items.map(row=>"detail" in row?null:this.diffRow(row,details))}
        ${!data.items.length&&empty("没有匹配的差异记录","检查两侧来源和状态范围。","layers")}
        ${more(data.next,"mobile-more","继续加载字段与记录")}`}`
  }
  private diffRow(row:Exclude<MobileDiff,{detail:MobileField}>,details:Map<string,MobileField>){
    if("observation" in row){
      const ref=row.observation
      return h`<article class="finding mobile-weak">
        <header class="row wrap-row">${mark(row.status)}<strong>${reason(row.reason)}</strong>
          <small>${row.side==="left"?"左侧":"右侧"}</small><span class="spacer"></span>${this.jumpLink(ref)}</header>
        <p class="mobile-body">${display(ref.body_text??ref.raw_fields)}</p>${detail(ref,"观察与归属")}
        ${row.reason==="reject_merge"&&row.target_id&&button("mobile-revert","撤销","back",row.target_id,"small")}
      </article>`
    }
    const fields=Object.entries(row.fields).map(([key,value])=>({
      key,status:typeof value==="string"?value:value.status,
      field:typeof value==="string"?details.get(row.target_id+":"+key):value,
    })).sort((a,b)=>Number(b.status==="conflict")-Number(a.status==="conflict"))
    return h`<article class="finding mobile-key">
      <header class="row wrap-row">${mark(row.status)}<strong>会话 ${row.chat_id} · 消息 ${row.msg_id}</strong>
        <small>${row.version_tag}</small><span class="spacer"></span>
        ${row.sources.length>1&&button("mobile-reject","驳回合并","close",row.target_id,"small danger")}</header>
      <div class="row wrap-row">${row.sources.map(ref=>this.jumpLink(ref))}</div>
      <div class="mobile-pair"><small>左侧原值</small><small>右侧原值</small></div>
      ${fields.map(({key,status,field})=>h`<section class="mobile-field ${status==="conflict"?"mobile-conflict":""}">
        <header><code>${key}</code>${mark(status)}</header>
        ${field?h`<div class="mobile-pair">${this.side(field,field.left)}${this.side(field,field.right)}</div>
          ${field.adjudication&&h`<div class="notice mobile-adjudication">
            已采纳 ${this.app.name(field.adjudication.source_uri)} · ${field.adjudication.reason}
            ${button("mobile-revert","撤销","back",field.target_id,"small")}</div>`}
          ${(field.excluded?.length||field.missing_reason)?detail(field,"排除项与缺失依据"):null}`:
          h`<small>原值在下一页 · ${button("mobile-more","继续加载","down","","small subtle")}</small>`}
      </section>`)}
    </article>`
  }
  private side(field:MobileField,entries:MobileCandidate[]){
    return h`<div>${entries.length?entries.map(ref=>h`<div>
      <pre>${pretty("raw_value" in ref?ref.raw_value:ref.value)}</pre>
      <div class="row wrap-row">${this.jumpLink(ref)}
        ${field.status==="conflict"&&button("mobile-accept","裁决","check",
          JSON.stringify({target:field.target_id,uri:ref.source_uri}),"small tinted")}</div>
    </div>`):h`<small>${reason(field.missing_reason??"not_present")}</small>`}</div>`
  }
  private decision(action:string,id:string){
    if(!this.diff)return
    const accept=action==="accept"
    const {target,uri}=accept?JSON.parse(id):{target:id}
    const label=accept?"采纳来源":action==="reject_merge"?"驳回合并":"撤销裁决"
    modal(label,h`<form data-form="mobile-decide" class="stack" data-mobile-dialog>
      <div class="notice warn">确认后将保留本次操作与依据，关联赛题需要复核。</div>
      <code>${target}</code>${uri&&h`<p>采纳 ${uri}</p>`}
      <input type="hidden" name="target" value="${target}"><input type="hidden" name="source" value="${uri}">
      <input type="hidden" name="action" value="${action}"><input type="hidden" name="version" value="${this.diff.state_version}">
      <label>复核依据<textarea required autofocus name="reason" rows="3"></textarea></label>
      <footer>${button("close-modal","取消")}${submit(label,"check")}</footer>
    </form>`)
    this.dialog=document.querySelector<HTMLDialogElement>("#modal")!
  }
  private async decide(v:Values,signal:AbortSignal){
    const data=await this.app.api.get("mobile.decide",{target_id:v.target,action:v.action,source_uri:v.source||undefined,
      reason:v.reason,expected_version:Number(v.version)},signal)
    signal.throwIfAborted()
    this.info="已记录复核依据 · 版本 "+data.state_version
    await this.load(signal)
  }

  private templateView(){
    const t=this.template,p=this.preview
    return h`<form class="mobile-mapping stack-sm" data-form="mobile-preview" data-keep="mobile-template">
      <label>本案 SQLite 数据库
        <select name="uri" required data-live data-change="mobile-db">${option("","选择数据库",t.uri)}${fileOpts(this.sqlite,t.uri)}</select>
      </label>
      <div class="row wrap-row">${submitAs("mobile-discover","发现候选表")}
        ${this.sqliteAfter!==null&&button("mobile-databases","更多数据库","down","","small")}
        <small>移动版本 ${this.inventory?.state_version??"—"}</small>
      </div>
      ${this.tables&&h`<section>
        ${this.tables.items.map(row=>h`<article class="mobile-table">
          <div class="row wrap-row"><strong>${row.table}</strong>
            ${row.tag==="decoy_log_or_metric"?badge("日志 / 指标表 · 谨防误判","amber"):badge("候选表","green")}
            <small>采样 ${row.sample_count} 行 ${row.partial&&"· 部分覆盖"}</small></div>
          <code>${row.columns?.join(" · ")}</code>${detail(row,"采样统计")}
        </article>`)}
        ${!this.tables.items.length&&empty("没有可用普通表")}
        ${more(this.tables.next,"mobile-tables","更多候选表")}</section>`}
      <label>JSON 模板 · 按实际表名与列名调整
        <textarea class="mono" name="rule" required rows="8" spellcheck="false" id="mobile-rule">${t.rule}</textarea>
      </label>
      <div class="row wrap-row">${submitAs("mobile-preview","预览 20 行与反例",true)}
        ${submitAs("mobile-save","保存并重算")}</div>
      <div class="row end">${field("回滚至已保存的修订号","rollback_version",t.rollback_version,"留空回到上一版",h`type="number" min="1"`)}
        ${submitAs("mobile-rollback","回滚模板")}</div>
      <small>保存后会重算所选来源并更新关联赛题。回滚使用模板名称和保存时的修订号。</small>
    </form>
    ${p&&h`<article class="finding mobile-preview">
      <header class="row wrap-row"><h3>映射预览 · ${p.items.length} 行</h3>
        ${badge(p.can_apply?"可应用":"请修正",p.can_apply?"green":"amber")}</header>
      <p>基表 ${p.base_count} 行 · 关联后 ${p.joined_count} 行</p>
      ${p.join_inflation&&h`<p class="notice warn">${icon("warn")} 1:N 联表膨胀，无法发布。请逐项检查反例。</p>`}
      ${p.counterexamples?.map(item=>raw(item))}
      ${p.missing_tables?.length?h`<p>缺表 · ${p.missing_tables.join("、")}</p>`:null}
      ${p.missing_columns?.length?detail(p.missing_columns,"缺列 "+p.missing_columns.length):null}
      ${p.orphan_fks?.length?detail(p.orphan_fks,"未匹配的外键"):null}
      ${p.items.map((item,i)=>h`<div class="mobile-table"><code>${i+1} · ${JSON.stringify(item.fields)}</code>${detail(item)}</div>`)}
    </article>`}`
  }
  private async mapping(action:string,v:Values,signal:AbortSignal){
    const append=action==="mobile-tables"
    if(!append){
      if(this.template.uri!==v.uri)this.selectDatabase(v.uri)
      this.template={uri:v.uri,rule:v.rule,rollback_version:v.rollback_version}
    }
    const {uri,rule:input,rollback_version}=this.template
    const version=this.inventory?.state_version
    if(version===undefined||!uri)throw new Error("请先选择本案 SQLite 来源")
    const call=async(params:Params["mobile.template"])=>{
      const data=await this.app.api.get("mobile.template",params,signal)
      signal.throwIfAborted()
      return data
    }
    const query=async(params:Params["mobile.template"])=>{
      const data=await call(params)
      if(!("items" in data))throw new Error("映射预览缺少数据")
      return data
    }
    if(append||action==="mobile-discover"){
      const page=await readPage(signal,cursor=>query({action:"discover",uri,cursor}),append?this.tables:undefined)
      signal.throwIfAborted()
      this.tables=page
      return
    }
    const rule=object(input)
    if(action==="mobile-preview"){
      this.preview=undefined
      this.previewed=undefined
      const preview=await readPage(signal,cursor=>query({action:"preview",uri,rule,cursor}),undefined,20)
      signal.throwIfAborted()
      this.preview=preview
      this.previewed={uri,rule:input,version}
      return
    }
    const name=rule.name
    if(typeof name!=="string"||!name)throw new Error("模板中应包含名称 name")
    let saved:number|undefined
    if(action==="mobile-save"){
      if(!this.preview?.can_apply||this.previewed?.uri!==uri||this.previewed.rule!==input||this.previewed.version!==version)
        throw new Error("请先确认当前数据库和模板的预览通过，版本变化后需重新预览")
      const receipt=await call({action:"save",uri,rule,expected_version:version})
      signal.throwIfAborted()
      if(!("version" in receipt))throw new Error("未取得模板修订号")
      saved=receipt.version
      this.info="已保存模板修订 "+saved+"，等待重算"
    }
    const result=await call(saved!==undefined?{action:"apply",uri,name,expected_version:saved}:
      {action:"rollback",uri,name,expected_version:version,rollback_version:rollback_version?Number(rollback_version):undefined})
    signal.throwIfAborted()
    if(!("version" in result))throw new Error("未取得重算版本")
    this.previewed=undefined
    this.preview=undefined
    this.info=(saved!==undefined?"已保存修订 "+saved:"已回滚模板")+" · 已重算 "+result.counts?.observations+" 条 · 版本 "+result.version
    await this.sources(signal)
  }
  private selectDatabase(uri:string){
    this.template.uri=uri
    this.tables=this.preview=this.previewed=undefined
  }

  private ledgerView(){
    const data=this.ledger,b=this.benchmark
    const totals=data?.totals??data?.items.filter(s=>s.section==="totals").map(s=>s.value as unknown as MobileTotal)
    return h`<form class="stack-sm mobile-mapping" data-form="mobile-ledger" data-keep="mobile-ledger">
        <h3>${icon("db")} 资金精算</h3>
        <label>逐笔账目 · JSON 数组
          <textarea name="entries" class="mono" id="mobile-entries" spellcheck="false" rows="7" required>${this.entries}</textarea>
        </label>
        <small>示例可替换。金额用十进制文本，每笔单独指定单位。付款和退款须提供交易号、渠道、账号与状态。</small>
        <div class="row"><select class="fit" name="unit" aria-label="显示单位">${options({yuan:"元",wan:"万元"},this.unit)}</select>
          ${submit("精确核算","db","small primary")}</div>
      </form>
      ${data&&h`<article class="finding mobile-proof">
        <header><h3>逐笔凭证</h3>${ib("copy","复制凭证摘要","copy",data.proof)}</header>
        <p>尚欠 = 约定 − 已确认支付 + 已确认退款 + 未计入净额的冲正</p>
        <code>${data.formula}</code>
        ${totals?.map(t=>h`<div class="mobile-total">
          <strong>${t.project} ${t.currency} · ${t.display_amount==null?"待补证":"尚欠 "+t.display_amount+(data.display_unit==="wan"?" 万元":" 元")}</strong>
          ${t.calculation&&h`<code>${t.calculation} 分</code>`}
        </div>`)}
        ${["included","excluded","pending_review"].map(k=>h`<details class="mobile-detail" data-state="ledger-${k}" open>
          <summary>${sections[k]} · ${data.counts[k]}</summary>
          ${data.items.filter(s=>s.section===k).map(({value})=>h`<div>
            <code>#${value.index} · ${JSON.stringify(value.raw)}</code>
            ${value.exclusion_reason&&badge(value.exclusion_reason,"amber")}</div>`)}
        </details>`)}
        ${detail(data,"完整凭证与摘要")}
      </article>`}
      <article class="finding"><header class="row wrap-row"><h3>五路评测</h3><span class="spacer"></span>
        ${button("mobile-benchmark","运行 EX-14 五路评测","play","","small tinted")}</header>
        ${b?h`<section class="mobile-benchmark">
          <div class="row wrap-row">${badge(b.needs_fix?"待修正 · needs_fix":"通过",b.needs_fix?"amber":"green")}
            <strong>相对并集净增 ${signed(b.vs_union.net_delta)}</strong>
            <small>相对 ${b.best_tool} 净增 ${signed(b.vs_best.net_delta)} · 回退 ${b.vs_union.regressions}</small>
          </div>
          ${rows(["路径","唯一正确","缺失","唯一错误","冲突含真值","冲突无真值","额外键"],
            ["A","B","U","N","F"].map(k=>{
              const s=b.scores[k]
              return [k,s.unique_correct,s.missing,s.unique_wrong,s.conflict_with_truth,s.conflict_without_truth,s.extra_keys]
            }))}
          <small>合成真值 ${b.truth_count} 个字段 · A / B 工具结果，U 并集，N 原生，F 融合</small>
          ${detail(b.items,"逐字段评测记录")}
        </section>`:h`<small>用合成样本核对两路报告、并集、原生解析和融合结果。</small>`}
      </article>`
  }
  render(){
    return h`<section class="bench-section mobile-pane" aria-busy="${String(!!this.request)}">
      <div class="mobile-nav">${(Object.keys(views) as View[]).map(k=>h`<button data-act="mobile-view" data-id="${k}"
        aria-pressed="${String(k===this.view)}">${views[k]}</button>`)}
        ${ib("mobile-refresh","刷新移动来源","refresh")}</div>
      <div class="bench-scroll" data-scroll="mobile-${this.view}">
        ${this.error&&h`<p class="notice warn" role="alert">${icon("warn")}${this.error}</p>`}
        ${this.info&&h`<p class="notice" role="status">${this.info}</p>`}
        ${this.request&&h`<small role="status">正在读取本案数据…</small>`}
        ${this.view==="messages"?this.messageView():this.view==="diff"?this.diffView():this.view==="history"?
          this.historyView():this.view==="template"?this.templateView():this.ledgerView()}
      </div>
    </section>`
  }

  async act(a:string,id:string,v:Values,el:HTMLElement){
    if(a==="mobile-filter"){
      const form=el.closest("form")!
      a=form.dataset.form!
      v=Object.fromEntries(new FormData(form)) as Values
    }
    if(a==="mobile-jump"){
      const target=JSON.parse(id)
      closeModal()
      await this.app.jump({...target,view:target.table?"sqlite":target.line?"text":target.offset!=null?"hex":undefined})
      return
    }
    if(a==="mobile-trace"||a==="mobile-pin"||a==="mobile-bind"){
      const row=this.messages?.items[Number(id)]
      if(!row)return
      const origin=row.body_source??row
      if(a==="mobile-trace"){this.trace(origin);return}
      const ref:Ref={...position(origin),track:"mobile",text:"mobile.trace --obs_id "+origin.obs_id}
      if(a==="mobile-pin"){
        this.app.reference=ref
        await this.app.action("pin-ref","",{},el)
      }else{
        await this.run(async signal=>{
          await this.app.file(ref.uri,signal)
          signal.throwIfAborted()
          await this.app.bind(ref)
        })
      }
      return
    }
    if(a==="mobile-accept"||a==="mobile-reject"||a==="mobile-revert"){
      this.decision(a==="mobile-accept"?"accept":a==="mobile-reject"?"reject_merge":"revert",id)
      return
    }
    if(a==="mobile-decide"){
      if(!v.reason.trim())throw new Error("请填写复核依据")
      closeModal()
      return this.run(signal=>this.decide(v,signal))
    }
    if(a==="mobile-db"){
      this.cancel()
      this.selectDatabase(id)
      this.error=this.info=""
      this.app.paint()
      return
    }
    if(a==="mobile-databases")return this.run(signal=>this.databases(signal,true))
    if(a==="mobile-sources")return this.run(signal=>this.sources(signal,true))
    if(["mobile-discover","mobile-tables","mobile-preview","mobile-save","mobile-rollback"].includes(a))
      return this.run(signal=>this.mapping(a,v,signal))
    if(a==="mobile-ledger"){
      this.entries=v.entries
      this.unit=v.unit
      this.ledger=undefined
      return this.run(async signal=>{
        const entries=mobileJSON(v.entries,true)
        if(!Array.isArray(entries))throw new Error("请输入逐笔账目 JSON 数组")
        const data=await readPage(signal,cursor=>this.app.api.get("mobile.ledger",{entries,unit:v.unit,cursor},signal),undefined,Infinity)
        signal.throwIfAborted()
        this.ledger=data
      })
    }
    if(a==="mobile-benchmark"){
      return this.run(async signal=>{
        const data=await readPage(signal,cursor=>this.app.api.get("mobile.benchmark",{dataset:"ex14",cursor},signal),undefined,15)
        signal.throwIfAborted()
        this.benchmark=data
      })
    }
    if(a==="mobile-view"){
      this.cancel()
      this.view=id as View
    }
    if(a==="mobile-search")this.filters={...values(v),include_history:!!v.include_history}
    if(a==="mobile-diff")this.compare={...values(v),include_history:!!v.include_history}
    if(a==="mobile-history")this.historyFilter=values(v)
    if(a!=="mobile-more")this.messages=this.history=this.diff=undefined
    await this.run(signal=>this.load(signal,a==="mobile-more"))
  }
}

function signed(n:number){return n>0?"+"+n:String(n)}
