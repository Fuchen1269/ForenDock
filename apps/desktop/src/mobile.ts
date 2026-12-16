import {draft,editor} from "./mapping.js"
import {ThreadPane} from "./threads.js"
import {ActivityPane} from "./activity.js"
import {SettlementPane} from "./settlement.js"
import {fileField,memberPosition,mobileJSON} from "./api.js"
import type {Dict,Job,LinkEnd,MobileCandidate,MobileDiff,MobileField,MobileHistory,MobileMessage,MobileMetadata,
  MobilePage,MobilePiece,MobilePreview,MobileRef,MobileTotal,Replies} from "./api.js"
import type {Desk,Jump,Ref,Values} from "./desk.js"
import type {Params,VfsNode} from "./protocol.js"
import {badge,button,closeModal,empty,field,fileOpts,h,ib,icon,message,modal,object,option,options,
  pretty,put,rows,stateBadge,submit,searchLiteral,literalToggle,queryText,needsEscapes,evidenceText} from "./ui.js"

const levels:Values={evidence:"原始检材",file:"文件",archive_member:"归档成员",logical_path:"逻辑路径",
  app_instance:"应用实例",database:"数据库",table:"数据表",record:"记录",field:"字段",result:"解析结果"}
const coverageStates:Values={DISCOVERED:"已发现",IDENTIFIED:"已识别",PARSED:"已解析",PARTIAL:"部分解析",
  UNPARSED:"未解析",FAILED:"解析失败",PENDING:"等待处理",REVIEW:"待人工确认"}
const origins:Values={CANDIDATE:"归属待核对",COMPATIBLE:"兼容布局",CONFLICT:"包名与布局不符",
  PACKAGE:"包路径匹配",PATH:"目录提示",STRUCTURE:"结构匹配",UNMATCHED:"未匹配",FAILED:"结构读取失败"}
const views={messages:"消息与来源",threads:"会话",activity:"系统与活动",coverage:"解析覆盖",links:"附件与身份",diff:"差异对账",handoff:"报告交接",history:"历史与残留",template:"未知库映射",ledger:"资金与评测"}
const layers:Values={"":"全部证据层",system:"系统记录",primary:"主表记录",index:"索引记录",index_candidate:"索引候选",draft:"草稿",
  member:"群成员",identity:"身份记录",backup:"备份清单",residual:"残留候选",history:"历史版本",export:"客户端导出",
  social_feed:"朋友圈动态",social_comment:"朋友圈评论",favorite_item:"收藏条目",
  report:"报告记录",cache:"缓存线索",notification:"通知线索",media_index:"媒体索引",embedded:"内嵌转发",other:"其他"}
const directions:Values={SENT:"已发送",RECEIVED:"已接收",UNKNOWN:"方向未明"}
const linkTypes:Values={"":"全部关系",identity:"身份关联",attachment:"附件引用",orphan:"孤立附件"}
const linkStates:Values={"":"全部状态",SUPPORTED:"同域标识相符",CANDIDATE:"待确认",MATCHED:"路径匹配",MISSING:"附件缺失",
  OUT_OF_SCOPE:"路径超出范围",CONFLICT:"证据矛盾",AMBIGUOUS:"多项候选",ORPHAN:"未找到引用",ACCEPTED:"已确认",REJECTED:"已驳回"}
const linkEvidence:Values={app_family:"应用布局",typed_id:"原生键及类型",source_root:"来源目录",device:"设备",app_package:"应用包",
  user_space:"用户空间",account_id:"账号",label:"显示名不同",nickname:"同名",basename:"文件同名",relative_path:"相对路径",
  non_unique:"路径不唯一",registered_input:"已登记文件",sha256:"SHA-256",size:"文件大小",path:"路径不同",thumbnail_path:"缩略图路径",
  reported_path:"原始路径",no_reference:"无引用",no_registered_file:"未登记对应文件",unsafe_path:"不允许的路径"}
const modes={fused:"多源融合",raw_only:"仅原件",report_only:"仅报告"}
const states:Values={agreed:"一致",conflict:"冲突",only_left:"仅左侧",only_right:"仅右侧",version_diff:"版本不同",
  unparsed:"未解码",out_of_scope:"超出范围",weak_candidate:"弱候选"}
const recoveryStates:Values={CURRENT:"当前记录",HISTORICAL:"历史版本",DISAPPEARED:"后续提交不再出现",
  EXPLICITLY_DELETED:"原列标记删除",RESIDUAL_CANDIDATE:"结构化残留候选",LIVE_DUPLICATE:"现存行副本",FRAGMENT:"文本片段",UNKNOWN:"无法判定"}
const historySections={events:"历史与残留",boundaries:"提交边界",snapshots:"逐版表覆盖",windows:"比较区间"}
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
export type Decoded<T extends MobilePage<unknown>>=Omit<T,"items">&{
  items:Exclude<T["items"][number],MobilePiece|MobileMetadata>[]
}
type Loaded<K extends keyof Replies>=Replies[K] extends MobilePage<unknown>?Decoded<Replies[K]>:never

// The server cursor counts physical pieces. Only return at a complete JSON row boundary.
export async function readPage<T extends MobilePage<unknown>>(signal:AbortSignal,fetchPage:(cursor:number)=>Promise<T>,
  previous?:Decoded<T>,limit=8,begin=0):Promise<Decoded<T>>{
  let cursor=previous?.next??begin,version=previous?.state_version,index=-1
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
const display=(value:unknown)=>typeof value==="string"?evidenceText(value):JSON.stringify(value)
const submitAs=(action:string,label:string,primary=false)=>h`<button type="submit" class="btn small ${primary?"primary":""}" data-submit="${action}">${label}</button>`
const historyToggle=(checked?:boolean)=>h`<label class="check"><input type="checkbox" name="include_history" ${checked&&"checked"}>含 WAL 历史</label>`
const values=(v:Values)=>Object.fromEntries(Object.entries(v).filter(([,value])=>value!==""))

function position(row:MobileRef):Jump{
  const loc=row.locator??{}
  const member=memberPosition(loc)
  if(member)return member
  if(loc.table&&!loc.storage_table&&(loc.row_commit!=null||row.wal_snapshot?.commit_index!=null)){
    return {uri:row.source_uri,table:loc.table,line:loc.line,commit:loc.row_commit??row.wal_snapshot?.commit_index}
  }
  // A TL byte range is relative to a BLOB, not to the beginning of its database.
  if(loc.table&&!loc.wal_uri&&!row.wal_snapshot&&!loc.storage_table)
    return {uri:row.source_uri,table:loc.table,line:loc.line}
  const uri=loc.wal_uri||loc.derived||row.source_uri
  const offset=loc.offset??loc.byte_range?.[0]
  if(offset!==undefined||loc.wal_uri)return {uri,offset:offset??0}
  // Old runs without a recorded commit index retain their frame pointer.
  if(loc.table&&row.wal_snapshot)return {uri:row.wal_snapshot.wal_uri,offset:row.wal_snapshot.offset}
  return {uri,table:loc.table,line:loc.line??loc.start_line}
}
function locationLabel(row:MobileRef){
  const loc=row.locator??{},pos=position(row)
  if(String(loc.coordinates).startsWith("html_")&&pos.offset!=null){
    const point=loc.table_index!=null?["表 "+loc.table_index,"行 "+loc.row_index,loc.cell_index?"格 "+loc.cell_index:""]:
      [loc.block_index?"块 "+loc.block_index:"",loc.attribute]
    return [...point,"0x"+pos.offset.toString(16).toUpperCase()].filter(Boolean).join(" · ")
  }
  if(loc.sheet&&loc.member_range)return (loc.coordinate??loc.sheet+" · 行 "+loc.row)
    +(memberPosition(loc)?" · XML 0x"+loc.member_range[0].toString(16).toUpperCase():" · 压缩包成员")
  if(pos.commit!=null)return pos.table+" · 提交 #"+pos.commit+(pos.line?" · 第 "+pos.line+" 行":"")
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
  private manifest=""
  private manifestFilter="handoff"
  private manifestFiles:VfsNode[]=[]
  private manifestAfter:number|null=null
  private inspected?:Loaded<"handoff.inspect">
  private receipts?:Loaded<"handoff.list">
  private opened=""
  private receipt?:Loaded<"handoff.list">
  private contributors?:Loaded<"handoff.contribution">
  private contributionFilter:Params["handoff.contribution"]={msg_id:""}
  private coverage?:Loaded<"analysis.coverage">
  private segmented?:Loaded<"analysis.progress">
  private progressUri=""
  private scope:Params["analysis.coverage"]={level:"file"}
  private inventory?:Loaded<"mobile.inventory">
  private issues?:Loaded<"mobile.inventory">
  private messages?:Loaded<"mobile.messages">
  private links?:Loaded<"mobile.links">
  private linkFilter:Params["mobile.links"]={}
  private diff?:Loaded<"mobile.diff">
  private history?:Loaded<"mobile.history">
  private ledger?:Loaded<"mobile.ledger">
  private benchmark?:Loaded<"mobile.benchmark">
  private tables?:Decoded<MobilePreview>
  private preview?:Decoded<MobilePreview>
  private mappingJob?:Job
  private mappingSelection?:string
  private mappingInput?:string
  private discovery?:string
  private draftTable?:number
  private previousRule?:string
  private mappingForm=0
  private get mappingRunning(){
    return !!this.mappingJob&&["QUEUED","RUNNING"].includes(this.mappingJob.state)
  }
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
  private settlement:SettlementPane
  readonly activity:ActivityPane
  readonly threads:ThreadPane
  get inActivity(){return this.view==="activity"}
  get inThreads(){return this.view==="threads"}
  get sides(){return this.inActivity?this.activity:this.inThreads?this.threads:undefined}
  constructor(private app:Desk){
    this.settlement=new SettlementPane(app)
    this.activity=new ActivityPane(app)
    this.threads=new ThreadPane(app)
  }
  prepareMapping(id:string){
    this.cancel()
    this.view="template"
    this.mappingSelection=id
  }
  prepareSettlement(uri:string){
    this.cancel()
    this.view="ledger"
    this.settlement.prepare(uri)
  }

  invalidate(){
    this.cancel()
    this.dirty=true
    this.activity.invalidate()
    this.threads.invalidate()
    this.segmented=this.coverage=undefined
    this.inspected=this.receipts=this.receipt=this.contributors=undefined
    this.inventory=this.links=this.issues=this.messages=this.history=this.diff=undefined
    this.preview=this.previewed=this.tables=undefined
    this.discovery=this.draftTable=this.previousRule=undefined
    this.mappingJob=this.mappingInput=undefined
    this.info="来源已变化，正在重新核对当前记录"
  }
  cancel(){
    this.mappingSelection=undefined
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
  async locateActivity(run_id:string,obs_id:string){
    this.cancel()
    this.view="activity"
    await this.run(async signal=>{
      await this.activity.load(signal,false,{run_id,obs_id})
      this.dirty=false
    })
  }
  async refresh(reason:string){
    if(reason==="events"&&this.view==="template"&&this.mappingRunning&&!this.request){
      await this.run(signal=>this.mappingStatus(signal))
      return
    }
    if(reason==="events"&&(!this.dirty&&!this.messages?.incomplete_index||this.request))return
    if(this.request&&reason!=="tab"&&reason!=="nav")return
    await this.run(signal=>this.load(signal))
  }
  private async sources(signal:AbortSignal,append=false){
    const data=await readPage(signal,cursor=>this.app.api.get("mobile.inventory",{cursor},signal),
      append?this.inventory:undefined)
    signal.throwIfAborted()
    this.inventory=data
    if(!append){
      this.issues=undefined
      if(data.issue_count)await this.loadIssues(signal)
    }
  }
  private async loadIssues(signal:AbortSignal){
    const data=await readPage(signal,cursor=>this.app.api.get("mobile.inventory",{scope:"issues",cursor},signal),this.issues)
    signal.throwIfAborted()
    if(data.state_version!==this.inventory?.state_version)throw new Error("解析状态已更新，请刷新")
    this.issues=data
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
    if(this.inActivity)return this.activity.load(signal)
    if(this.inThreads)return this.threads.load(signal)
    if(!append&&this.view!=="ledger"&&this.view!=="coverage"&&this.view!=="handoff")await this.sources(signal)
    signal.throwIfAborted()
    switch(this.view){
      case "handoff":{
        if(!append){
          this.inspected=this.receipt=this.contributors=undefined
          await this.manifests(signal,false)
        }
        const data=await readPage(signal,cursor=>api.get("handoff.list",{cursor},signal),append?this.receipts:undefined)
        signal.throwIfAborted()
        this.receipts=data
        break
      }
      case "coverage":{
        const previous=append?this.coverage:undefined
        const data=await readPage(signal,cursor=>api.get("analysis.coverage",
          {...this.scope,cursor,expected_version:previous?.state_version},signal),previous,15)
        signal.throwIfAborted()
        this.coverage=data
        break
      }
      case "messages":{
        const previous=append?this.messages:undefined
        const data=await readPage(signal,cursor=>api.get("mobile.messages",
          {...this.filters,cursor,expected_version:previous?.state_version},signal),previous)
        signal.throwIfAborted()
        this.messages=data
        break
      }
      case "links":{
        const previous=append?this.links:undefined
        const data=await readPage(signal,cursor=>api.get("mobile.links",
          {...this.linkFilter,cursor,expected_version:previous?.state_version},signal),previous)
        signal.throwIfAborted()
        this.links=data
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
      case "template":
        await this.databases(signal)
        if(this.mappingSelection){
          const id=this.mappingSelection
          this.mappingSelection=undefined
          await this.mappingStatus(signal,id)
        }else if(this.mappingRunning)await this.mappingStatus(signal)
        break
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
  private coverageView(){
    const data=this.coverage
    const level=this.scope.level??"file"
    return h`<form class="row wrap-row mobile-coverage-form" data-form="mobile-coverage"
        data-keep="mobile-coverage-${JSON.stringify(this.scope)}">
        <label>统计层级<select aria-label="统计层级" name="level">${options(levels,level)}</select></label>
        <label>处理状态<select aria-label="处理状态" name="state">${options({"":"全部状态",...coverageStates},this.scope.state)}</select></label>
        <label>来源<input id="mobile-coverage-uri" name="uri" value="${this.scope.uri??""}" placeholder="全案或 vfs://…"></label>
        <label>表名<input id="mobile-coverage-table" name="table" value="${this.scope.table??""}" placeholder="原始表名"></label>
        ${submit("核对覆盖","search","small primary")}
        ${button("mobile-scope-all","全案","","","small subtle")}
        ${this.scope.uri&&button("mobile-segments","解析断点","list",this.scope.uri,"small")}
      </form>
      ${this.segmented&&h`<article class="finding mobile-segments">
        <header><strong>${this.app.name(this.progressUri)} · ${({STAGED:"暂存中，尚未发布",STALE:"来源已失效",PUBLISHED:"已发布",NO_SEGMENTS:"无分段记录"} as Values)[this.segmented.status]}</strong>
          <small>共 ${this.segmented.segments} 段 · ${this.segmented.observations??0} 条 · 续用 ${this.segmented.resumed??0} 段</small></header>
        ${this.segmented.wal_through!=null&&h`<p>WAL 已比较 #${this.segmented.wal_first}–${this.segmented.wal_through}
          · 共 ${this.segmented.wal_total} 次提交 · ${this.segmented.wal_windows} 个区间 · ${this.segmented.wal_events} 条变化
          ${this.segmented.wal_resumed!=null&&h` · 续用至 #${this.segmented.wal_resumed}`}</p>`}
        ${this.segmented.items.map(r=>detail(r,"分段 "+r.number+" · ["+r.start+", "+r.through+")"))}
        ${more(this.segmented.next,"mobile-segments-more","后续分段")}
      </article>`}
      ${data&&h`<div class="mobile-caption">
        <strong>已列 ${data.items.length} · 总量 ${data.total??"未知"}</strong>
        ${data.unknown_sources>0&&h`<span>${data.unknown_sources} 处缺少分母</span>`}
        ${data.known_sqlite!==undefined&&h`<span>SQLite 已知 ${data.known_sqlite}</span>`}
        ${Object.entries(data.states??{}).map(([state,n])=>badge(coverageStates[state]+" "+n,state==="PARSED"?"green":""))}
      </div>
      <p class="note">按已登记来源统计。表内投影计入原始行和字段，未解码内容单独标记。点击来源定位原件。</p>
      ${data.items.map((row,index)=>{
        const next=row.table?(row.line?"field":"record"):row.kind==="sqlite"?"table":["zip","apk","tar","gzip"].includes(row.kind??"")?"archive_member":"result"
        const scope=["table","database","file","record","evidence"].includes(level)
        return h`<article class="finding coverage-row">
          <header>${this.jumpLink({...row,wal_snapshot:row.snapshot},row.path??row.relative)}
            ${badge(coverageStates[row.state]||row.state,row.state==="PARSED"?"green":row.state==="FAILED"?"red":"amber")}</header>
          <div class="row wrap-row">
            ${row.table&&h`<code>${row.table}${row.line?" · #"+row.line:""}${row.column?" · "+row.column:""}</code>`}
            ${row.app_family&&row.app_family!=="unknown"&&badge(row.app_family)}
            ${row.routing&&h`<small>${row.routing.parser??""} · ${origins[row.routing.state]} · ${row.routing.basis.join(" / ")}</small>`}
            ${typeof row.read==="number"&&h`<span>读取 ${row.read}</span>`}
            ${typeof row.projected==="number"&&h`<span>投影 ${row.projected} / ${row.total??"未知"}</span>`}
            ${row.projected_cells!==undefined&&h`<span>字段 ${row.projected_cells} / ${row.total_cells??"未知"}</span>`}
            <small>${row.reason}</small><span class="spacer"></span>
            ${row.segments&&button("mobile-segments","核对 "+row.segments+" 段","list",row.source_uri,"small")}
            ${row.mapped_uri&&this.jumpLink({source_uri:row.mapped_uri},"查看物理载荷")}
            ${row.logical_uri&&this.jumpLink({source_uri:row.logical_uri},"查看逻辑文件")}
            ${row.child_uri&&this.jumpLink({source_uri:row.child_uri},"查看派生件")}
            ${row.child_uri&&button("mobile-scope","查看成员覆盖","",index+",file","small tinted")}
            ${row.extractable&&!row.child_uri&&button("mobile-extract","继续提取","play",String(index),"small tinted")}
            ${scope&&button("mobile-scope","查看"+levels[next],"",index+","+next,"small tinted")}
          </div>
          ${detail(row,"来源、处理状态与坐标")}
        </article>`
      })}
      ${!data.items.length&&empty("没有符合条件的记录","可调整层级、状态或来源范围。","search")}
      ${more(data.next)}`}`
  }
  private strip(){
    const data=this.inventory
    return h`<section class="mobile-inventory">
      <header><h3>${icon("layers")} 来源覆盖</h3><small>已列 ${data?.items.length??0} 个来源 · 版本 ${data?.state_version??"—"}</small></header>
      ${this.issues?.items.map(s=>h`<p class="notice warn mobile-issue">${this.jumpLink(s,s.relative)} · ${s.state} · ${s.reason}</p>`)}
      ${more(this.issues?.next,"mobile-issues","更多待复核来源")}
      <div class="mobile-strip" data-scroll="mobile-strip">${data?.items.map(s=>{
        const unknown=s.counts.unknowns
        const family=Object.keys(s.families).join(" / ")||s.app_family
        return h`<article title="${s.relative}">
          <div class="row compact"><strong class="clip">${family}</strong>${badge(s.user_space,"blue")}</div>
          <small class="clip">${s.platform} · ${this.app.name(s.source_uri)}</small>
          <div class="row compact"><small>${s.counts.observations} 条</small>${badge("未知 "+unknown,unknown?"amber":"")}
            ${s.partial&&badge("部分","amber")}${s.semantic_partial&&badge("待复核","amber")}</div>
          ${s.verified_commits!=null&&h`<small>WAL 已回放 ${s.replayed_commits} / ${s.verified_commits} · 未回放 ${s.unreplayed}</small>`}
          ${s.segments!=null&&s.segments>0&&h`<small>共 ${s.segments} 段 · 续用 ${s.resumed_segments} 段</small>`}
          ${s.telegram&&detail(s.telegram,`TL 对象 ${s.telegram.objects} · 行内冲突 ${s.telegram.conflicting_rows}`)}
        </article>`
      })}
      ${data&&!data.items.length&&!data.issue_count&&h`<small>未登记移动来源，请导入手机备份或导出报告。</small>`}
      ${data?.next!=null&&button("mobile-sources","更多来源","arrow","","small")}</div>
    </section>`
  }
  private linkEnd(end:LinkEnd){
    return h`<div class="mobile-link-end">${this.jumpLink(end)}
      ${end.value!=null&&h`<strong>${display(end.value)} ${end.label}</strong>`}
      <small>${[end.device,end.user_space,end.app_family,end.account_id].filter(Boolean).join(" · ")}</small>
      ${end.path&&h`<code>${end.path}</code>`}${end.rendition==="thumbnail"&&badge("缩略图","amber")}
      ${end.sha256&&h`<small>${end.size} B · SHA-256</small><code>${end.sha256}</code>`}
      ${detail(end,"端点原始信息")}</div>`
  }
  private linkView(){
    const q=this.linkFilter,d=this.links
    const explain=(keys:string[])=>keys.map(k=>linkEvidence[k]??k).join("、")
    return h`<form data-form="mobile-links" class="mobile-search" data-keep="mobile-links">
      <div class="row wrap-row">
        <select class="fit" name="kind" aria-label="关系类型">${options(linkTypes,q.kind??"")}</select>
        <select class="fit" name="status" aria-label="关系状态">${options(linkStates,q.status??"")}</select>
        <span class="spacer"></span>${submit("核对关系","search","small primary")}</div>
      ${this.sourceInput("uri","来源文件 · 默认全案",q.uri)}${this.sourceOptions()}
      <input name="obs_id" placeholder="观察编号" aria-label="观察编号" value="${q.obs_id}">
    </form>
    <small>身份关系用于复核，确认后仍保留各自的来源和消息。</small>
    ${d&&h`<header class="mobile-caption"><strong>已列 ${d.items.length} 条关系</strong><small>版本 ${d.state_version}</small></header>
      ${d.items.map(row=>h`<article class="finding mobile-link">
        <header class="row wrap-row"><strong>${linkTypes[row.kind]}</strong>
          ${badge(linkStates[row.status]??row.status,["ACCEPTED","MATCHED","SUPPORTED"].includes(row.status)?"blue":"amber")}</header>
        <div class="mobile-link-pair">${row.left&&this.linkEnd(row.left)}${row.right&&this.linkEnd(row.right)}</div>
        <p>依据 · ${explain(row.basis)}</p>
        ${row.counterevidence.length>0&&h`<p class="notice warn">反证或缺口 · ${explain(row.counterevidence)}</p>`}
        ${row.reason&&h`<p>复核依据 · ${row.reason}</p>`}${row.history&&detail(row.history,"历次裁决")}
        ${row.left&&row.right&&h`<footer class="wrap-row">
          ${row.decision_version?button("mobile-revert","撤销裁决","back",row.target_id,"small"):
            h`${row.status!=="CONFLICT"&&button("mobile-link-confirm","确认关系","check",row.target_id,"small tinted")}
              ${button("mobile-link-reject","驳回","close",row.target_id,"small subtle")}`}</footer>`}
      </article>`)}
      ${!d.items.length&&empty("没有符合条件的关系","可检查来源范围，或查看孤立附件。","search")}${more(d.next)}`}`
  }
  private messageView(){
    const q=this.filters,data=this.messages
    return h`${this.strip()}
      <form class="mobile-search" data-form="mobile-search" data-keep="mobile-search">
        <div class="row wrap-row">
          <select class="fit" name="view" data-change="mobile-filter" aria-label="消息视图">${options(modes,q.view)}</select>
          <select class="fit" name="layer" aria-label="证据层">${options(layers,q.layer??"")}</select>
          ${historyToggle(q.include_history)}${literalToggle(needsEscapes(q.text))}<span class="spacer"></span>${submit("检索消息","search","small primary")}
        </div>
        <div class="mobile-grid">
          ${[["app_family","应用"],["user_space","用户空间"],["chat_id","会话 ID"],["sender","发送者"],["text","关键词 · 支持单字"],
            ["attachment_sha256","附件 SHA-256"]].map(([k,label])=>h`<input id="mobile-${k}" type="search" name="${k}" placeholder="${label}" aria-label="${label}" value="${k==="text"?queryText(q.text):q[k as keyof typeof q]}">`)}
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
      <header class="row wrap-row">${badge(row.app_family)}${badge(row.user_space)}
        ${badge(layers[row.layer]??row.layer,row.layer==="primary"?"":"blue")}
        ${row.evidence_state&&row.evidence_state!=="CURRENT"&&badge(recoveryStates[row.evidence_state],"amber")}
        ${row.layer==="primary"&&row.direction&&badge(directions[row.direction]??row.direction)}
        ${row.record_status&&row.record_status!=="present"&&badge(row.record_status,"amber")}
        ${row.attribution&&h`<span title="${row.attribution.basis.join(" / ")}">${badge(origins[row.attribution.state]??row.attribution.state,
          ["CONFLICT","CANDIDATE","COMPATIBLE"].includes(row.attribution.state)?"amber":"")}</span>`}
        <strong>${sender??row.event_type}</strong><span class="spacer"></span>
        <small>${row.source_group_count} 个登记来源组 · 已确认独立 ${row.confirmed_independent_count} · 独立性未知 ${row.unknown_source_count}</small></header>
      <div class="row wrap-row mobile-meta">
        ${row.chat_id!=null&&h`<span>会话 ${row.chat_id}</span>`}${row.msg_id!=null&&h`<span>消息 ${row.msg_id}</span>`}
        ${row.server_msg_id!=null&&h`<span>服务端 ID ${row.server_msg_id}</span>`}
        ${row.chat_name!=null&&h`<span>${row.chat_name}</span>`}
        ${row.media_type&&badge(row.media_type)}
        ${row.sent_ts!=null&&h`<code>${row.sent_ts}${row.sent_ns?"."+String(row.sent_ns).padStart(9,"0"):""}</code>`}
        ${row.version_tag!=="current"&&badge(row.version_tag,"blue")}
        ${row.weak_reason&&badge(reason(row.weak_reason),"amber")}
      </div>
      ${row.tl_status&&h`<small>TL ${row.tl_status.constructor??"缺头"} · ${row.tl_status.status}
        ${row.tl_status.layer&&h` · 布局 ${row.tl_status.layer}`}
        ${row.tl_status.unread_range[1]>row.tl_status.unread_range[0]&&h` · 未读字节 [${row.tl_status.unread_range.join(", ")})`}</small>`}
      ${row.hits?.map(hit=>h`<div class="mobile-hit"><small>命中${hit.match==="key"?"字段名":"值"} · ${hit.path.join(".")} ·
        ${this.app.name(hit.source_uri)} ${locationLabel(hit)}</small><p class="mobile-body">${display(hit.value)}</p>
        ${this.jumpLink(hit,hit.locator?.coordinates==="json_container"?"定位所在对象":"定位命中字段")}</div>`)}
      ${row.row_conflicts?.map(diff=>h`<div class="mobile-row-conflict">
        <strong>行内冲突 · ${diff.field}</strong><small>${this.app.name(diff.source_uri)} ${locationLabel(diff)}</small>
        ${diff.candidates.map(c=>h`<div><small>${c.origin} · ${c.column} · ${c.path.join(".")}
          ${c.byte_range&&h` · 布局 ${c.layer} · 字节 [${c.byte_range.join(", ")})`}</small>${raw(c.value)}</div>`)}
      </div>`)}
      ${row.sender_conflict&&h`<p class="notice warn">发送人不一致 · ${display(row.sender_candidates)}</p>`}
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
        put(panel,h`<p>${field||"全部原始记录"} · ${data.source_group_count} 个登记来源组 · 已确认独立 ${data.confirmed_independent_count} · 独立性未知 ${data.unknown_source_count} · 附件出现 ${data.occurrence_count} 次，去重后 ${data.unique_content_count} 个</p>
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
        <select class="fit" aria-label="历史分区" name="section">${options(historySections,q.section)}</select></div>
        <div class="row wrap-row"><select class="fit" aria-label="历史层级" name="tier" data-change="mobile-filter">
          ${option("","全部层级") }${options(tiers,q.tier)}</select>
        <select class="fit" name="state" aria-label="恢复状态">${option("","全部状态")}${options(recoveryStates,q.state)}</select>
          <input name="table" aria-label="数据表" id="mobile-table" placeholder="数据表" value="${q.table}">
        ${submit("筛选历史","search","small primary")}</div>
      </form>${this.sourceOptions()}
      ${data&&h`<header class="mobile-caption"><strong>已显示 ${data.items.length} 条</strong><small>字节区间左闭右开</small></header>
      ${data.items.map(row=>this.historyRow(row))}
      ${!data.items.length&&empty("暂无匹配的历史与残留","请核对来源、表名与恢复层级。","clock")}
      ${more(data.next)}`}`
  }
  private historyRow(r:MobileHistory){
    if(r.section){
      const index=r.commit_index??r.end
      const partial=r.partial||r.incomplete?.length
      return h`<article class="finding mobile-history history-catalog">
        <header class="row wrap-row">
          ${badge(historySections[r.section],partial?"amber":"blue")}
          <strong>${r.section==="windows"?`提交 #${r.start}–${r.end}`:`提交 #${index}`}</strong>
          ${partial?badge("部分可比","amber"):null}<span class="spacer"></span>
          ${r.selectable&&index!=null?h`<button type="button" class="source" data-act="mobile-jump"
            data-id="${JSON.stringify({uri:r.source_uri,commit:index})}">查看提交 #${index}</button>`:badge("仅供复核","amber")}
        </header>
        ${r.tables&&h`<p>${Object.keys(r.tables).length} 张表 · ${Object.keys(r.tables).join("、")}</p>`}
        ${r.commit_frame!=null&&h`<p>帧 ${r.first_frame}–${r.commit_frame} · 提交后 ${r.db_size_after_commit} 页</p>`}
        ${r.events!=null&&h`<p>${r.events} 条变化 · ${r.incomplete?.length?"不完整提交 #"+r.incomplete.join("、#"):"区间内无已知缺口"}</p>`}
        ${detail(r,"完整比较依据")}
      </article>`
    }
    const loc=r.locator??{},first=loc.first_frame??r.first_frame,offset=loc.offset??r.offset
    const range=r.commit_byte_range??r.byte_range
    const ranges=r.byte_ranges??(range?[range]:[])
    return h`<article class="finding mobile-history">
      <header class="row wrap-row">${badge(tiers[r.tier??""]??r.tier??r.version_tag,r.verified_commit?"green":"amber")}
        ${r.evidence_state&&badge(recoveryStates[r.evidence_state]??r.evidence_state,r.evidence_state==="LIVE_DUPLICATE"?"blue":"amber")}
        <strong>${r.table??r.table_candidate}</strong><small>${r.event}</small><span class="spacer"></span>
        ${this.jumpLink(r)}</header>
      ${r.matching_live_tables?.length?h`<p>与现存行逐值相符 · ${r.matching_live_tables.join("、")}</p>`:null}
      ${r.duplicate_occurrence&&badge("同一内容的另一物理位置","amber")}
      ${r.verified_commit&&loc.wal_uri&&offset!=null&&this.jumpLink({source_uri:loc.wal_uri,locator:{offset}},"查看提交结束帧")}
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
      <details class="mobile-detail mobile-map" data-state="source-association"><summary>核对两个来源的账号与消息编号</summary>
        <p class="note">分别为已核对的来源填写同一个账号标识。采用同一标识后，按应用、会话、消息编号和版本比对。选用指定编号时，缺少该编号的记录保留为弱候选。</p>
        <form data-form="mobile-associate" class="mobile-search" data-keep="associate-${this.inventory?.state_version}">
          <div class="form-grid"><select name="uri" aria-label="要对齐的来源" required>
            ${this.inventory?.items.map(r=>option(r.source_uri,r.relative))}</select>
            <input name="alias" placeholder="规范账号标识" required aria-label="规范账号标识">
            <select name="identity" aria-label="消息编号">
              ${options({"":"按原消息号",server_msg_id:"服务器消息号",local_msg_id:"本地消息号"})}</select>
            <input name="reason" aria-label="身份核对依据" placeholder="核对依据" required></div>
          ${submit("确认账号映射","check","small primary")}</form>
        ${this.inventory?.items.filter(r=>r.identity_mapping).map(r=>h`<article class="finding mobile-associated">
          ${this.jumpLink(r,r.relative)} ${raw(r.identity_mapping?.value)}
          <p>${r.identity_mapping?.reason}</p>
          <form data-form="mobile-disassociate" class="row wrap-row" data-keep="undo-${r.identity_mapping?.version}">
            <input type="hidden" name="uri" value="${r.source_uri}">
            <input name="reason" required placeholder="撤销依据" aria-label="撤销映射依据">
            ${submit("撤销映射","back","small")}</form></article>`)}
      </details>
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
    const scope=this.view==="links"?this.links:this.diff
    if(!scope)return
    const accept=action==="accept"
    const {target,uri}=accept?JSON.parse(id):{target:id}
    const label=action==="accept_link"?"确认关系":action==="reject_link"?"驳回关系":
      accept?"采纳来源":action==="reject_merge"?"驳回合并":"撤销裁决"
    modal(label,h`<form data-form="mobile-decide" class="stack" data-mobile-dialog>
      <div class="notice warn">确认后将保留本次操作与依据，关联赛题需要复核。</div>
      <code>${target}</code>${uri&&h`<p>采纳 ${uri}</p>`}
      <input type="hidden" name="target" value="${target}"><input type="hidden" name="source" value="${uri}">
      <input type="hidden" name="action" value="${action}"><input type="hidden" name="version" value="${scope.state_version}">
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
    const t=this.template,p=this.preview,j=this.mappingJob
    const chosen=this.draftTable===undefined?undefined:this.tables?.items[this.draftTable]
    const older=this.app.jobs.filter(job=>job.origin==="mapping"&&job.id!==j?.id)
    return h`<form class="mobile-mapping stack-sm" data-form="mobile-preview" data-keep="mobile-template-${this.mappingForm}">
      <label>本案 SQLite 数据库
        <select name="uri" required data-live data-change="mobile-db">${option("","选择数据库",t.uri)}${fileOpts(this.sqlite,t.uri)}</select>
      </label>
      <div class="row wrap-row">${submitAs("mobile-discover","发现候选表")}
        ${this.sqliteAfter!==null&&button("mobile-databases","更多数据库","down","","small")}
        <small>移动版本 ${this.inventory?.state_version??"—"}</small>
      </div>
      ${this.tables&&h`<section>
        ${this.tables.items.map((row,i)=>h`<article class="mobile-table">
          <div class="row wrap-row">${(row.table?.length??0)>90?
            h`<details class="mobile-detail mapping-long"><summary>${row.table?.slice(0,36)}… · 完整表名</summary><code>${row.table}</code></details>`:
            h`<strong>${row.table}</strong>`}
            ${row.tag==="decoy_log_or_metric"?badge("日志 / 指标表 · 谨防误判","amber"):badge("候选表","green")}
            <small>采样 ${row.sample_count} 行 ${row.partial&&"· 部分覆盖"}</small>
            ${button("mobile-pick-table",row===chosen?"正在起草":"用此表起草","db",String(i),"small")}</div>
          ${(row.columns?.length??0)>12||(row.columns?.join("").length??0)>160?
            h`<details class="mobile-detail"><summary>查看 ${row.columns?.length} 个原始列名</summary>
              ${row.columns?.map((c,i)=>h`<div><small>${i+1}</small> <code>${c}</code></div>`)}</details>`:
            h`<code>${row.columns?.join(" · ")}</code>`}
          ${row.column_profiles&&h`<details class="mobile-detail"><summary>候选字段与依据 · 需人工核对</summary>
            ${row.column_profiles.map(c=>h`<div class="mobile-table"><strong>${c.column}</strong>
              <small>${Object.keys(c.storage).join(" / ")} · ${Object.keys(c.formats).join(" / ")}</small>
              ${Object.entries(c.suggestions).map(([name,basis])=>h`<p>${badge(name,"blue")} ${basis.join(" · ")}</p>`)}
              ${Object.keys(c.time_units).length>0&&detail(c.time_units,"时间单位与样本数")}</div>`)}
            <small>基表结构 SHA-256</small><code>${row.schema_sha256}</code></details>`}
          ${row.join_candidates?.length?detail(row.join_candidates,"关联键候选 "+row.join_candidates.length):null}
          ${row.join_search_partial&&badge("关联键搜索未完","amber")}
          ${detail(row,"采样统计")}
        </article>`)}
        ${!this.tables.items.length&&empty("没有可用普通表")}
        ${more(this.tables.next,"mobile-tables","更多候选表")}</section>`}
      ${chosen&&editor(chosen)}
      <details class="mobile-detail"><summary>嵌套字段与版本核对</summary>
        <p>table_name 严格匹配原名，table_pattern 支持受限匹配，二者选一。有句点等字符时，字段用 {"column":"列.名"} 或 {"table":"表.名","column":"列.名"}。</p>
        <p>映射对象以 column 指定原列，再选择 json_path、xml_path、plist_path 或 protobuf_path 之一。</p>
        <p>Protobuf 路径 /3/1[0]/utf8 表示字段 3 内的第一项字段 1。末段可用 hex 或 value。字段号的含义须另行核对。</p>
        <p>可在模板顶层设置 schema_sha256 绑定基表结构，避免表或键变更后直接复用旧映射。</p></details>
      <label>JSON 模板 · 按实际表名与列名调整
        <textarea class="mono" name="rule" required rows="8" spellcheck="false" id="mobile-rule">${t.rule}</textarea>
      </label>
      <div class="row wrap-row">${submitAs("mobile-preview","预览 20 行与反例",true)}
        ${submitAs("mobile-save","保存并重算")}
        ${this.previousRule!==undefined&&button("mobile-draft-undo","还原起草前的模板","refresh","","small")}</div>
      <div class="row end">${field("回滚至已保存的修订号","rollback_version",t.rollback_version,"留空回到上一版",h`type="number" min="1"`)}
        ${submitAs("mobile-rollback","回滚模板")}</div>
      <small>保存后会重算所选来源并更新关联赛题。回滚使用模板名称和保存时的修订号。</small>
    </form>
    ${j&&h`<article class="finding mobile-map-job">
      <header class="row wrap-row"><h3>${j.name}</h3>${stateBadge(j.state)}</header>
      <p>已核对 ${j.inspected??0}${j.units!=null?" / "+j.units:""} ${j.operation==="discover"?"张表":"行"} · ${j.progress}%
        ${j.run_id&&h` · 发布 ${j.counts?.observations??0} 条 · 版本 ${j.version}`}
        ${!!j.cached&&h` · 复用 ${j.cached} 段`}</p>
      ${j.error&&h`<p class="notice warn">${j.error}</p>`}
      <div class="row wrap-row">${this.mappingRunning&&button("mobile-map-pause","暂停","pause","","small")}
        ${(this.mappingRunning||j.state==="PAUSED")&&button("mobile-map-cancel","取消","stop","","small")}
        ${["PAUSED","CANCELLED","FAILED"].includes(j.state)&&button("mobile-map-resume","继续","play","","small")}
        ${button("mobile-map-update","刷新","refresh","","small")}</div>
    </article>`}
    ${older.length>0&&h`<details class="fold"><summary>近期模板任务</summary>${older.map(job=>
      button("mobile-map-open",job.created+" · "+job.name,"db",job.id,"small full"))}</details>`}
    ${p&&h`<article class="finding mobile-preview">
      <header class="row wrap-row"><h3>映射预览 · ${p.items.length} 行</h3>
        ${badge(p.can_apply?"可应用":"请修正",p.can_apply?"green":"amber")}</header>
      <p>基表 ${p.base_count} 行 · 关联候选 ${p.joined_count} 行 · 保留 ${p.projected_count} 行</p>
      ${p.schema_mismatches?.length?detail(p.schema_mismatches,"基表结构不符，无法应用"):null}
      ${p.join_inflation&&h`<p class="notice warn">${icon("warn")} 1:N 联表膨胀，无法发布。请逐项检查反例。</p>`}
      ${p.counterexamples?.map(item=>raw(item))}
      ${p.missing_tables?.length?h`<p>缺表 · ${p.missing_tables.join("、")}</p>`:null}
      ${p.missing_columns?.length?detail(p.missing_columns,"缺列 "+p.missing_columns.length):null}
      ${p.orphan_fks?.length?detail(p.orphan_fks,"未匹配的外键"):null}
      ${p.items.map((item,i)=>h`<div class="mobile-table"><code>${i+1} · ${JSON.stringify(item.fields)}</code>${detail(item)}</div>`)}
    </article>`}`
  }
  private async discovered(signal:AbortSignal,append=false){
    const id=this.discovery
    if(!id)throw new Error("请先发现候选表")
    const page=await readPage(signal,async cursor=>{
      const result=await this.app.api.get("mobile.template",{action:"result",job_id:id,cursor},signal)
      if(!("items" in result))throw new Error("未取得候选表")
      return result
    },append?this.tables:undefined)
    signal.throwIfAborted()
    this.tables=page
  }

  private async mappingStatus(signal:AbortSignal,selected?:string){
    const id=selected??this.mappingJob?.id
    if(!id)return
    const job=await this.app.api.get("job.get",{id},signal)
    signal.throwIfAborted()
    if(job.origin!=="mapping"||!job.uri)throw new Error("请选择模板任务")
    if(selected){
      const node=await this.app.file(job.uri,signal)
      signal.throwIfAborted()
      this.app.addFiles(this.sqlite,[node])
      this.selectDatabase(job.uri)
      this.mappingForm++
    }
    this.mappingJob=job
    if(job.state!=="SUCCEEDED")return
    if(job.operation==="discover"){
      this.discovery=id
      return this.discovered(signal)
    }
    if(job.operation==="preview"){
      if(job.version!==this.inventory?.state_version)await this.sources(signal)
      if(job.version!==this.inventory?.state_version)throw new Error("研判版本已更新，请重新预览")
      const page=await readPage(signal,async cursor=>{
        const d=await this.app.api.get("mobile.template",{action:"result",job_id:id,cursor},signal)
        if(!("items" in d))throw new Error("未取得映射预览")
        return d
      },undefined,20)
      signal.throwIfAborted()
      this.preview=page
      if(!this.mappingInput&&page.rule){
        this.mappingInput=pretty(page.rule)
        this.template.rule=this.mappingInput
        this.mappingForm++
      }
      if(this.mappingInput&&job.version!==undefined)this.previewed={uri:job.uri,rule:this.mappingInput,version:job.version}
    }else{
      this.previewed=this.preview=undefined
      await this.sources(signal)
      this.info=(job.operation==="rollback"?"已回滚模板":"已重算映射模板")+" · "+job.counts?.observations+" 条 · 版本 "+job.version
    }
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
    if(append)return this.discovered(signal,true)
    let scheduled:Replies["mobile.template"]
    if(this.mappingRunning)throw new Error("当前映射任务仍在处理，可先暂停或取消")
    if(action==="mobile-discover"){
      this.tables=this.discovery=this.draftTable=undefined
      scheduled=await call({action:"discover",uri,background:true,expected_version:version})
    }else if(action==="mobile-preview"){
      const rule=object(input)
      this.preview=this.previewed=undefined
      this.mappingInput=input
      scheduled=await call({action:"preview",uri,rule,expected_version:version,background:true})
    }else{
      const rule=object(input)
      const name=rule.name
      if(typeof name!=="string"||!name)throw new Error("模板中应包含名称 name")
      if(action==="mobile-save"){
        if(!this.preview?.can_apply||this.previewed?.uri!==uri||this.previewed.rule!==input||this.previewed.version!==version)
          throw new Error("请先确认当前数据库和模板的预览通过，版本变化后需重新预览")
        const receipt=await call({action:"save",uri,rule,expected_version:version})
        if(!("version" in receipt)||receipt.version==null)throw new Error("未取得模板修订号")
        this.info="已保存模板修订 "+receipt.version+"，等待重算"
        scheduled=await call({action:"apply",uri,name,expected_version:receipt.version,background:true})
      }else{
        scheduled=await call({action:"rollback",uri,name,expected_version:version,background:true,
          rollback_version:rollback_version?Number(rollback_version):undefined})
      }
      this.preview=this.previewed=this.mappingInput=undefined
      this.tables=this.discovery=this.draftTable=undefined
    }
    if(!("origin" in scheduled)||scheduled.origin!=="mapping")throw new Error("未取得模板任务")
    this.mappingJob=scheduled
    await this.mappingStatus(signal)
  }
  private selectDatabase(uri:string){
    this.template.uri=uri
    this.mappingJob=this.mappingInput=undefined
    this.discovery=this.draftTable=this.previousRule=undefined
    this.tables=this.preview=this.previewed=undefined
  }

  private ledgerView(){
    const data=this.ledger,b=this.benchmark
    const totals=data?.totals??data?.items.filter(s=>s.section==="totals").map(s=>s.value as unknown as MobileTotal)
    return h`${this.settlement.render()}<form class="stack-sm mobile-mapping" data-form="mobile-ledger" data-keep="mobile-ledger">
        <h3>${icon("db")} 手填试算 · 不用于答题</h3>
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
        ${button("mobile-benchmark","运行 EX-14 合成演示","play","","small tinted")}</header>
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
          <small>演示数据，不参与实测排名 · 合成真值 ${b.truth_count} 个字段 · A / B 工具结果，U 并集，N 原生，F 融合</small>
          ${detail(b.items,"逐字段评测记录")}
        </section>`:h`<small>用合成样本核对两路报告、并集、原生解析和融合结果。</small>`}
      </article>`
  }
  private async manifests(signal:AbortSignal,append:boolean){
    const files=await this.app.api.page("vfs.list",{filter:this.manifestFilter,cursor:append?this.manifestAfter??0:0},60,signal)
    signal.throwIfAborted()
    if(!append)this.manifestFiles=[]
    this.app.addFiles(this.manifestFiles,files.items)
    this.manifestAfter=files.next
    if(!this.manifestFiles.some(n=>n.uri===this.manifest))this.manifest=this.manifestFiles[0]?.uri??""
  }
  private handoffView(){
    const p=this.inspected,c=this.contributors
    const labels:Values={ACTIVE:"有效",STALE:"已变化",REVERTED:"已撤回",product:"产品及构建",member:"导出成员",
      mapping:"字段映射",scope:"导出范围",upstream:"上游与复核依据",export:"声明范围",execution:"执行记录"}
    return h`<section class="handoff">
      <h3>核对离线导出</h3>
      <p class="note">先导入清单和同目录下的报告、附件。按文件名或路径查找交接清单，可留空列出全部文件。</p>
      <form data-form="mobile-handoff-find" class="row wrap-row" data-keep="manifest-filter">
        <input name="filter" value="${this.manifestFilter}" aria-label="查找交接清单">${submit("查找清单","search","small")}</form>
      <form data-form="mobile-handoff-inspect" class="row wrap-row">
        <select name="uri" aria-label="交接清单" required>${fileOpts(this.manifestFiles,this.manifest)}</select>
        ${submit("核对清单","list","small primary")}
      </form>${more(this.manifestAfter,"mobile-handoff-files","更多文件")}
      ${p&&h`<article class="finding handoff-inspection">
        <header><strong>${p.reports} 份报告 · ${p.media} 个附件</strong>${badge(p.ready?"可登记":"请核对成员",p.ready?"green":"amber")}</header>
        ${p.issues>0&&h`<p class="notice warn">${p.issues} 个成员需要复核</p>`}
        ${this.jumpLink({source_uri:this.manifest})}
        ${p.items.map(r=>detail(r.value,labels[r.section]??r.section))}
        ${more(p.next,"mobile-handoff-inspect-more","查看后续成员")}
        ${p.ready&&h`<form data-form="mobile-handoff-apply" data-keep="apply-${p.sha256}" class="row wrap-row">
          ${p.can_align?h`<label class="check"><input name="align" type="checkbox">已核对设备及账号，按共同上游对齐</label>`:
             h`<small>身份信息或上游复核依据不全，保持来源分离。</small>`}
          <input name="order" placeholder="关联工单号（选填）" aria-label="关联工单号">
          <input name="reason" required placeholder="登记依据" aria-label="登记依据">
          ${submit("登记报告","check","small primary")}</form>`}
      </article>`}
      <h3>来源贡献</h3>
      <form data-form="mobile-handoff-fields" class="row wrap-row" data-keep="handoff-fields">
        <input name="msg_id" required value="${this.contributionFilter.msg_id}" placeholder="消息 ID" aria-label="消息 ID">
        <input name="chat_id" value="${this.contributionFilter.chat_id??""}" placeholder="会话 ID（可选）" aria-label="会话 ID">
        ${submit("逐字段比对","search","small")}</form>
      ${c&&!c.items.length&&empty("没有对应消息","核对消息号、会话及登记状态。","search")}
      ${c?.items.map(r=>r.candidate?h`<article class="finding handoff-field"><header>
        <strong>${r.field}</strong>${r.conflict&&badge("冲突","amber")}${badge(r.supports_display?"支持显示值":"备查",r.supports_display?"green":"")}</header>
        <small>${r.tool} ${r.build}</small> ${this.jumpLink(r.candidate)}
        ${raw(r.candidate.value)}${detail(r,"原始坐标、上游与裁决")}</article>`:
        h`<h4>${r.source_group_count} 个来源组 · 已确认独立 ${r.confirmed_independent_count} · 独立性未知 ${r.unknown_source_count}</h4>${detail(r,"来源记录")}`)}
      ${more(c?.next,"mobile-handoff-fields-more","后续字段")}
      <h3>交接记录</h3>
      ${this.receipts?.items.map(row=>h`<article class="finding handoff-receipt"><header><strong>${row.handoff_id}</strong>
        ${badge(labels[row.status],row.status==="ACTIVE"?"green":"")}${row.partial&&badge("部分解析","amber")}</header>
        <p>${row.report_count} 份报告 · 读取 ${row.rows_seen} 行 · 映射 ${row.rows_mapped} 行 · 待复核 ${row.rows_rejected} 行</p>
        ${button("mobile-handoff-show","核对回执","list",row.id,"small")}
        ${this.opened===row.id&&this.receipt&&h`${this.receipt.items.map(item=>detail(item.value,item.section))}
          ${more(this.receipt.next,"mobile-handoff-show-more","后续明细")}
          ${row.status==="ACTIVE"&&h`<form data-form="mobile-handoff-revert" class="row wrap-row" data-keep="revert-${row.id}">
            <input name="reason" required placeholder="撤回依据" aria-label="撤回依据">${submit("撤回交接","undo","small")}</form>`}`}
      </article>`)}
      ${more(this.receipts?.next)}</section>`
  }
  private async handoff(action:string,id:string,v:Values,signal:AbortSignal){
    const api=this.app.api
    if(action==="find"||action==="files"){
      if(action==="find"){this.manifestFilter=v.filter;this.inspected=undefined}
      await this.manifests(signal,action==="files")
    }else if(action.startsWith("inspect")){
      const uri=action==="inspect"?v.uri:this.manifest
      const p=await readPage(signal,cursor=>api.get("handoff.inspect",{uri,cursor},signal),action==="inspect"?undefined:this.inspected,16)
      signal.throwIfAborted()
      this.manifest=uri
      this.inspected=p
    }else if(action.startsWith("fields")){
      if(action==="fields")this.contributionFilter={msg_id:v.msg_id,chat_id:v.chat_id||undefined}
      const c=await readPage(signal,cursor=>api.get("handoff.contribution",{...this.contributionFilter,cursor},signal),
        action==="fields"?undefined:this.contributors,12)
      signal.throwIfAborted()
      this.contributors=c
    }else if(action.startsWith("show")){
      const selected=id||this.opened
      const page=await readPage(signal,cursor=>api.get("handoff.list",{id:selected,cursor},signal),id?undefined:this.receipt)
      signal.throwIfAborted()
      this.opened=selected
      this.receipt=page
    }else if(action==="apply"||action==="revert"){
      if(!v.reason.trim())throw new Error("请填写复核依据")
      if(action==="apply"&&this.inspected?.ready){
        await api.get("handoff.apply",{uri:this.manifest,expected_version:this.inspected.state_version,
          reason:v.reason,align:!!v.align,order:v.order?.trim()||undefined},signal)
      }else if(action==="revert"&&this.opened&&this.receipt){
        await api.get("handoff.revert",{id:this.opened,expected_version:this.receipt.state_version,reason:v.reason},signal)
      }else throw new Error("请重新核对交接版本")
      signal.throwIfAborted()
      await this.load(signal)
    }
  }
  render(){
    return h`<section class="bench-section mobile-pane" aria-busy="${String(!!this.request)}">
      <div class="mobile-nav">${(Object.keys(views) as View[]).map(k=>h`<button data-act="mobile-view" data-id="${k}"
        aria-pressed="${String(k===this.view)}">${views[k]}</button>`)}
        ${ib("mobile-refresh","刷新移动来源","refresh")}</div>
      <div class="bench-scroll ${this.inThreads?"thread-scroll":""}" data-scroll="mobile-${this.view}">
        ${this.error&&h`<p class="notice warn" role="alert">${icon("warn")}${this.error}</p>`}
        ${this.info&&h`<p class="notice" role="status">${this.info}</p>`}
        ${this.request&&h`<small role="status">正在读取本案数据…</small>`}
        ${this.sides?this.sides.center():this.view==="handoff"?this.handoffView():this.view==="coverage"?this.coverageView():this.view==="links"?this.linkView():this.view==="messages"?this.messageView():this.view==="diff"?this.diffView():this.view==="history"?
          this.historyView():this.view==="template"?this.templateView():this.ledgerView()}
      </div>
    </section>`
  }

  async act(a:string,id:string,v:Values,el:HTMLElement){
    if(a.startsWith("mobile-active-"))return this.run(signal=>
      (this.inThreads?this.threads.inspector:this.activity).act(a.slice(14),id,v,signal))
    if(a.startsWith("mobile-thread-")){
      await this.run(signal=>this.threads.act(a.slice(14),id,v,signal))
      if(this.inThreads&&this.app.page==="bench"&&this.app.work.tab==="mobile"&&!this.request){
        if(a==="mobile-thread-near")document.querySelector(".thread-note.selected")?.scrollIntoView({block:"center"})
        else if(a==="mobile-thread-list")document.querySelector<HTMLButtonElement>(".thread-room-list [aria-pressed=true]")?.focus()
        else if(a==="mobile-thread-room")document.querySelector<HTMLInputElement>("#thread-keyword")?.focus({preventScroll:true})
      }
      return
    }
    if(a.startsWith("mobile-settle-"))return this.run(signal=>this.settlement.act(a.slice(14),id,v,signal))
    if(a.startsWith("mobile-handoff-"))return this.run(signal=>this.handoff(a.slice(15),id,v,signal))
    if(a==="mobile-filter"){
      const form=el.closest("form")!
      a=form.dataset.form!
      v=Object.fromEntries(new FormData(form)) as Values
    }
    if(a==="mobile-jump"){
      const target=JSON.parse(id)
      closeModal()
      await this.app.jump({...target,view:target.table||target.commit!=null?"sqlite":target.line?"text":target.offset!=null?"hex":undefined})
      return
    }
    if(a==="mobile-trace"||a==="mobile-pin"||a==="mobile-bind"){
      const row=this.messages?.items[Number(id)]
      if(!row)return
      const origin=row.body_source??row
      if(a==="mobile-trace"){this.trace(origin);return}
      const ref:Ref={...position(origin),track:"mobile",text:"mobile.trace --obs_id "+origin.obs_id}
      if(a==="mobile-bind"&&origin.run_id&&typeof row.body_text==="string"&&row.version_tag==="current"){
        ref.uri=origin.source_uri
        ref.table=origin.locator?.table
        const physical=fileField(origin.locator)
        ref.line=physical?undefined:origin.locator?.line??origin.locator?.start_line
        ref.offset=physical?origin.locator?.offset:undefined
        ref.evidence={kind:"mobile",run_id:origin.run_id,obs_id:origin.obs_id,path:["body_text"]}
        if(row.body_text.length<=256&&!/[\r\n]/.test(row.body_text))ref.candidate=row.body_text
      }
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
    if(a==="mobile-link-confirm"||a==="mobile-link-reject"){
      this.decision(a==="mobile-link-confirm"?"accept_link":"reject_link",id)
      return
    }
    if(a==="mobile-accept"||a==="mobile-reject"||a==="mobile-revert"){
      this.decision(a==="mobile-accept"?"accept":a==="mobile-reject"?"reject_merge":"revert",id)
      return
    }
    if(a==="mobile-associate"||a==="mobile-disassociate"){
      const version=this.inventory?.state_version
      if(version===undefined||!v.reason.trim())throw new Error("请核对当前来源和操作依据")
      const mapping=a==="mobile-associate"?{canonical_namespace:v.alias.trim(),identity_field:v.identity||undefined}:undefined
      return this.run(async signal=>{
        await this.app.api.get("mobile.decide",{target_id:v.uri,reason:v.reason,expected_version:version,
          action:mapping?"confirm_mapping":"revert",mapping},signal)
        signal.throwIfAborted()
        await this.load(signal)
      })
    }
    if(a==="mobile-decide"){
      if(!v.reason.trim())throw new Error("请填写复核依据")
      closeModal()
      return this.run(signal=>this.decide(v,signal))
    }
    if(a.startsWith("mobile-map-"))return this.run(async signal=>{
      if(a==="mobile-map-open")return this.mappingStatus(signal,id)
      const job=this.mappingJob
      if(!job)return
      if(a!=="mobile-map-update"){
        const method=a==="mobile-map-pause"?"job.pause":a==="mobile-map-cancel"?"job.cancel":"job.resume"
        await this.app.api.get(method,{id:job.id},signal)
        signal.throwIfAborted()
      }
      await this.mappingStatus(signal)
    })
    if(a==="mobile-pick-table"||a==="mobile-draft"||a==="mobile-draft-undo"){
      if(this.mappingRunning)throw new Error("请先等本次模板任务结束")
      const form=el.closest("form")!
      v=Object.fromEntries(new FormData(form)) as Values
      if(a==="mobile-pick-table"){
        this.draftTable=Number(id)
        this.template.rule=v.rule
      }else{
        const table=this.draftTable===undefined?undefined:this.tables?.items[this.draftTable]
        if(a==="mobile-draft-undo"){
          this.template.rule=this.previousRule??v.rule
          this.previousRule=undefined
        }else{
          if(!table)throw new Error("请选择候选表")
          this.template.rule=draft(table,v)
          this.previousRule=v.rule
        }
        this.preview=this.previewed=this.mappingInput=undefined
        this.mappingJob=undefined
        this.draftTable=undefined
      }
      this.template.rollback_version=v.rollback_version
      this.mappingForm++
      this.error=this.info=""
      this.app.paint()
      document.querySelector<HTMLElement>(a==="mobile-pick-table"?".mapping-draft":"#mobile-rule")?.scrollIntoView({block:"nearest"})
      return
    }
    if(a==="mobile-db"){
      this.cancel()
      this.selectDatabase(id)
      this.error=this.info=""
      this.app.paint()
      return
    }
    if(a==="mobile-databases")return this.run(signal=>this.databases(signal,true))
    if(a==="mobile-issues")return this.run(signal=>this.loadIssues(signal))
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
    if(a==="mobile-segments"||a==="mobile-segments-more")return this.run(async signal=>{
      const uri=id||this.progressUri
      const data=await readPage(signal,cursor=>this.app.api.get("analysis.progress",{uri,cursor},signal),
        a==="mobile-segments-more"?this.segmented:undefined)
      signal.throwIfAborted()
      this.segmented=data
      this.progressUri=uri
    })
    if(a==="mobile-coverage"){this.scope=values(v);this.segmented=undefined}
    if(a==="mobile-scope-all"){this.segmented=undefined;this.scope={level:"file"}}
    if(a==="mobile-extract"){
      const row=this.coverage?.items[Number(id)]
      if(!row?.entry||!row.extractable)return
      await this.run(async signal=>{
        const job=await this.app.api.get("archive.extract",{uri:row.source_uri,entry:row.entry!},signal)
        signal.throwIfAborted()
        this.info="成员提取任务 "+job.id+" 已进入队列"
        this.dirty=true
      })
      return
    }
    if(a==="mobile-scope"){
      const [index,level]=id.split(",")
      const row=this.coverage?.items[Number(index)]
      if(!row)return
      this.scope={level,uri:row.child_uri??row.source_uri,table:row.table,line:row.line}
    }
    if(a!=="mobile-more")this.coverage=undefined
    if(a==="mobile-links")this.linkFilter=values(v)
    if(a==="mobile-search"){
      const {escaped,text,...rest}=v
      this.filters={...values({...rest,text:searchLiteral(text,escaped)}),include_history:!!v.include_history}
    }
    if(a==="mobile-diff")this.compare={...values(v),include_history:!!v.include_history}
    if(a==="mobile-history"){
      if(v.section&&v.section!=="events"&&!v.uri)throw new Error("请先选择要查看的数据库来源")
      this.historyFilter=v.section&&v.section!=="events"?{section:v.section,uri:v.uri}:values(v)
    }
    if(a!=="mobile-more")this.messages=this.links=this.history=this.diff=undefined
    await this.run(signal=>this.load(signal,a==="mobile-more"))
  }
}

function signed(n:number){return n>0?"+"+n:String(n)}
