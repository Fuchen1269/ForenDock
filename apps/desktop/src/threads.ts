import {ActivityPane} from "./activity.js"
import type {Replies,ThreadItem} from "./api.js"
import type {Desk,Values} from "./desk.js"
import type {Params} from "./protocol.js"
import {readPage,type Decoded} from "./mobile.js"
import {badge,button,empty,h,ib,icon,options,pretty,submit,searchLiteral,literalToggle,queryText,needsEscapes,evidenceText} from "./ui.js"

const layers:Values={ "":"全部记录",primary:"主表",system:"系统通信",template:"自定义映射",export:"客户端导出",
  report:"报告",draft:"草稿",index:"索引",index_candidate:"索引候选",media_index:"媒体索引",
  media:"媒体",embedded:"转发子项",quoted:"引文",notification:"通知",cache:"缓存"}
const directions:Values={SENT:"已发送",RECEIVED:"已接收",UNKNOWN:"方向未明"}
const states:Values={partial:"部分解析",unknown:"待核对",unparsed:"未解析",deleted_row:"删除标记",conflict:"有冲突",historical:"历史版本"}
const changes:Values={inserted:"新增",updated:"更新",deleted_in_later_commit:"后续消失"}
type ParamsOf=Params["mobile.threads"]
type Result=Decoded<Replies["mobile.threads"]>
const toText=(s:unknown)=>typeof s==="string"?evidenceText(s):pretty(s)
const scoped=(row:ThreadItem)=>({app_family:row.app_family,user_space:row.user_space,run_id:row.run_id})
const title=(row:ThreadItem)=>row.identity==="conflict"?"会话编号冲突":row.identity==="unknown"?"会话待定":
  row.chat_name||String(row.chat_id)
const header=(row:ThreadItem)=>[row.device,row.user_space,row.account_id].filter(Boolean).join(" · ")
const stamp=(sec:number|null|undefined,nano:number|null|undefined,zone:string)=>{
  if(sec==null)return "无时间"
  const mins=(zone[3]==="-"?-1:1)*(Number(zone.slice(4,6))*60+Number(zone.slice(7,9)))
  const date=new Date((sec+mins*60)*1000).toISOString().split(".")[0].replace("T"," ")
  return date+(nano?"."+String(nano).padStart(9,"0"):"")
}

export class ThreadPane {
  readonly inspector:ActivityPane
  private sources?:Result
  private rooms?:Result
  private stream?:Result
  private versions?:Result
  private scope?:ThreadItem
  private room?:ThreadItem
  private selection?:ThreadItem
  private query=""
  private filters:ParamsOf={}
  private revision=0
  private listOnly=false
  constructor(private app:Desk){this.inspector=new ActivityPane(app)}
  get assist(){return this.inspector.assist}
  private get zone(){return this.app.prefs.values.timezone}
  invalidate(){
    this.sources=this.rooms=this.stream=this.versions=undefined
    this.scope=this.room=this.selection=undefined
    this.inspector.invalidate()
    this.filters={}
    this.revision++
  }

  private async request(signal:AbortSignal,args:ParamsOf,previous?:Result,count=15){
    const expected_version=this.sources?.state_version
    const data=await readPage(signal,cursor=>this.app.api.get("mobile.threads",
      {...args,expected_version,cursor},signal),previous,count)
    signal.throwIfAborted()
    return data
  }
  async load(signal:AbortSignal){
    const selected=this.selection,room=this.room,scope=this.scope,filters=this.filters
    const old=this.sources?.state_version
    this.invalidate()
    this.sources=await this.request(signal,{section:"sources"},undefined,20)
    if(this.sources.state_version===old){
      this.scope=scope
      this.rooms=await this.request(signal,{section:"rooms",...scope?scoped(scope):{},text:this.query})
      if(room){
        this.room=room
        this.filters=filters
        return this.read(signal,false,selected?.obs_id)
      }
    }else await this.directory(signal)
  }
  private async directory(signal:AbortSignal,more=false){
    if(!more){
      this.rooms=this.stream=this.versions=this.selection=this.room=undefined
      this.inspector.invalidate()
      this.listOnly=true
    }
    this.rooms=await this.request(signal,{section:"rooms",...this.scope?scoped(this.scope):{},text:this.query},
      more?this.rooms:undefined)
    if(!more&&this.rooms.items[0])await this.open(this.rooms.items[0],signal,true)
  }
  private async open(row:ThreadItem,signal:AbortSignal,listOnly=false){
    this.room=row
    this.filters={}
    this.listOnly=listOnly
    this.revision++
    await this.read(signal)
  }
  private async read(signal:AbortSignal,more=false,restore?:string){
    if(!this.room)return
    if(!more){
      this.stream=this.versions=this.selection=undefined
      this.inspector.invalidate()
    }
    this.stream=await this.request(signal,{section:"messages",thread_id:this.room.thread_id,...this.filters},
      more?this.stream:undefined,18)
    if(!more){
      const id=this.filters.anchor??restore
      const row=this.stream.items.find(r=>r.obs_id===id)??this.stream.items[0]
      if(row)await this.select(row,signal)
    }
  }
  private async select(row:ThreadItem,signal:AbortSignal){
    this.selection=row
    this.versions=undefined
    this.inspector.useVersion(this.sources!.state_version)
    await this.inspector.open(row,signal)
  }
  private async history(signal:AbortSignal,more=false){
    if(!this.selection)return
    this.versions=await this.request(signal,{section:"versions",thread_id:this.selection.thread_id,
      obs_id:this.selection.obs_id},more?this.versions:undefined,6)
  }

  left(){
    return h`<div class="activity-head">
      <header><h3>设备与来源</h3>${ib("mobile-thread-reset","全部来源","refresh")}</header>
      <small>原始会话 · 版本 ${this.sources?.state_version??"—"}</small></div>
      <div class="activity-scopes thread-sources" data-scroll="thread-sources">
      <button data-act="mobile-thread-reset" aria-pressed="${String(!this.scope)}">
        <span>${icon("layers")} 全部来源</span></button>
      ${this.sources?.items.map((row,i)=>h`<button data-act="mobile-thread-scope" data-id="${i}"
        aria-pressed="${String(this.scope?.run_id===row.run_id&&this.scope.app_family===row.app_family&&this.scope.user_space===row.user_space)}">
        <span><strong>${row.app_family}</strong> · ${row.platform}
          <small>${header(row)}</small>
          <span class="thread-file" title="${row.relative}">${this.app.name(row.source_uri)}</span>
          <small>${row.threads} 组 · ${row.records} 条${Number(row.conflicts)>0&&h` · ${row.conflicts} 冲突`}</small>
        </span></button>`)}
      ${this.sources?.next!=null&&button("mobile-thread-sources","更多来源","down","","small")}</div>
      <div class="thread-foot"><small>按原始来源分组，保留同名、不同 ID 类型和账号。记录数含草稿与索引。</small>
        <div class="row wrap-row">${button("mobile-view","未解析项","layers","coverage","small subtle")}
          ${button("mobile-view","恢复结果","clock","history","small subtle")}</div>
      </div>`
  }

  private directoryView(){
    return h`<aside class="thread-rooms" aria-label="会话列表">
      <form data-form="mobile-thread-find" class="row" data-keep="thread-room-${this.query}">
        <input type="search" aria-label="搜索会话与来源" id="thread-room-input" name="text" placeholder="会话、账号或来源" value="${this.query}">
        <button type="submit" class="ib" aria-label="查找会话">${icon("search")}</button></form>
      <div data-scroll="rooms-${this.scope?.run_id}-${this.query}" class="thread-room-list">
        ${this.rooms?.items.map((row,i)=>h`<button type="button" data-act="mobile-thread-room" data-id="${i}"
          aria-pressed="${String(row.thread_id===this.room?.thread_id)}">
          <span class="row"><b>${title(row)}</b>${badge(row.records)}</span>
          <small>${row.app_family} · ${this.app.name(row.source_uri)}</small>
          ${row.identity==="native"&&row.chat_name&&h`<small>${pretty(row.chat_id)}</small>`}
          ${row.identity!=="native"&&badge("待核实","amber")}
          ${row.title_changed&&badge("名称有变化","amber")}
          <small>${stamp(row.last_sec,row.last_nano,this.zone).split(".")[0]}</small>
        </button>`)}
        ${this.rooms&&!this.rooms.items.length&&empty("未见匹配会话")}
        ${this.rooms?.next!=null&&button("mobile-thread-rooms","更多会话","down","","small full")}
      </div>
    </aside>`
  }
  private bubble(row:ThreadItem,i:number){
    const sent=row.direction==="SENT"
    const body=row.body_preview??row.body_text
    const conflict=Array.isArray(row.conflicts)&&row.conflicts.length>0||row.sender_conflict
    return h`<article class="thread-note ${sent?"sent":""} ${this.selection?.obs_id===row.obs_id?"selected":""}">
      <button data-act="mobile-thread-message" data-id="${i}" aria-pressed="${String(this.selection?.obs_id===row.obs_id)}">
        <span class="row wrap-row thread-from">
          <strong>${row.sender_name??row.sender_id??(sent?"本方":"发送者待核")}</strong>
          ${row.sender_name!=null&&row.sender_id!=null&&h`<small>${row.sender_id}</small>`}
          <time>${stamp(row.sec,row.nano,this.zone)}</time>
        </span>
        <span class="thread-text ${row.body_preview!=null?"thread-preview":""}">${body!=null?toText(body):h`<em>${row.media_type??row.event_type??"未提取正文"}</em>`}</span>
        ${row.body_preview!=null&&h`<small>正文共 ${row.body_characters} 字符 · 完整内容见右侧原始记录</small>`}
        ${row.hits?.map(hit=>h`<span class="thread-hit"><small>命中${hit.match==="key"?"字段名":"值"} · ${hit.path.join(".")}</small>${toText(hit.value)}</span>`)}
        <span class="thread-labels">
          ${badge(layers[row.layer]??row.layer,row.layer==="draft"?"amber":"")}
          ${row.direction&&h`<small>${directions[row.direction]??row.direction}</small>`}
          ${row.msg_id!=null&&h`<small>消息 ${row.msg_id}</small>`}
          ${row.reply_to_msg_id!=null&&h`<small>回复 ${row.reply_to_msg_id}</small>`}
          ${row.record_status&&row.record_status!=="present"&&!(conflict&&row.record_status==="conflict")&&badge(states[row.record_status]??row.record_status,"amber")}
          ${conflict&&badge("字段冲突","amber")}</span>
      </button>
    </article>`
  }

  private conversation(){
    const r=this.room,f=this.filters,s=this.stream
    if(!r)return empty("选择会话查看来源记录","可在消息与来源中核对所有观察。")
    const filtered=!!(f.text||f.layer||f.sender||f.since||f.until)
    return h`<section class="thread-reader" aria-label="聊天记录">
      <div class="thread-heading">
        <div class="row wrap-row">${ib("mobile-thread-list","会话列表","back","","thread-toggle")}
          <h3>${title(r)}</h3>
          ${r.identity==="native"&&r.chat_name&&h`<small>${pretty(r.chat_id)}</small>`}
          <span class="spacer"></span>${ib("mobile-thread-assist",this.assist?"证据详情":"Agent 协作",this.assist?"evidence":"terminal")}</div>
        <small>${r.records} 条记录 · 主表 ${r.primary_rows} · 无时间 ${r.undated} · ${this.zone}</small>
        ${r.identity!=="native"&&h`<p class="notice warn">缺少唯一会话标识，以下仅为同来源的待核记录。</p>`}
        <details data-state="thread-info-${r.thread_id}" class="mobile-detail"><summary>${r.app_family} · ${this.app.name(r.source_uri)}</summary>
          <pre class="readout">${pretty(r)}</pre></details>
      </div>
      <form data-form="mobile-thread-filter" class="thread-tools" data-keep="thread-${this.revision}">
        <div class="row"><input type="search" name="text" id="thread-keyword" value="${queryText(f.text)}" aria-label="检索会话原文" placeholder="搜索本会话的原始记录">
          ${submit("搜索","search","small tinted")}</div>
        <details data-state="thread-filter-${this.revision}"><summary>${filtered?"已筛选 · ":""}${layers[f.layer??""]} · ${f.descending?"从晚到早":"从早到晚"}</summary>
          <div class="form-grid">
            <label>记录层<select name="layer">${options(layers,f.layer??"")}</select></label>
            <label>时间排序<select name="order">${options({asc:"从早到晚",desc:"从晚到早"},f.descending?"desc":"asc")}</select></label>
            <label>发送者<input name="sender" value="${f.sender}"></label>
            <label>起点<input name="since" value="${f.since}" placeholder="带时区或 Unix 时间"></label>
            <label>终点<input name="until" value="${f.until}" placeholder="带时区或 Unix 时间"></label>
            ${literalToggle(needsEscapes(f.text))}
          </div>${submit("应用范围","check","small")}</details>
        ${(filtered||f.anchor)&&h`<div class="row wrap-row">
          ${filtered&&this.selection&&button("mobile-thread-near","所选记录前后文","clock","","small")}
          ${f.anchor&&h`<small>上下文 · 从第 ${(s?.start??0)+1} 条开始</small>`}
          ${button("mobile-thread-clear","清除条件","close","","small subtle")}</div>`}
      </form>
      <div class="thread-messages" tabindex="0" aria-label="会话记录区" data-scroll="thread-page-${this.revision}">
        ${s?.items.map((row,i)=>this.bubble(row,i))}
        ${s&&!s.items.length&&empty("此范围内没有记录")}
        ${s?.next!=null&&button("mobile-thread-more","继续读取","down","","small full")}
      </div></section>`
  }
  center(){
    return h`<div class="thread-layout ${this.listOnly||!this.room?"list-only":"reading"}">
      ${this.directoryView()}${this.conversation()}</div>`
  }
  right(){
    const row=this.selection,v=this.versions
    return this.inspector.right(row?h`<section class="thread-versions">
      ${this.inspector.current!==row.obs_id&&button("mobile-thread-current","返回所选消息","back","","small tinted")}
      ${!v?button("mobile-thread-versions","核对同表键历史","clock","","small"):
        h`<h4>同一物理键的已验证提交</h4>
          ${!v.items.length&&h`<small>${v.has_key?"未见已归档的提交变化":"此记录没有可比较的表键"}</small>`}
          ${v.items.length>0&&h`<small>键可能被复用，请核对原行。</small>`}
          ${v.items.map((e,i)=>h`<div class="thread-change">
            ${button("mobile-thread-version","#"+e.commit_index+" · "+(changes[e.event!]??e.event),"clock",String(i),"small subtle")}
            ${e.diff&&h`<details><summary>字段变化</summary><pre class="readout">${pretty(e.diff)}</pre></details>`}</div>`)}
          ${v.next!=null&&button("mobile-thread-versions-more","更多提交","down","","small")}`}
    </section>`:undefined)
  }
  async act(action:string,id:string,v:Values,signal:AbortSignal){
    if(action==="assist")this.inspector.assist=!this.inspector.assist
    if(action==="list")this.listOnly=true
    if(action==="sources"){
      this.sources=await this.request(signal,{section:"sources"},this.sources,20)
      return
    }
    if(action==="rooms")return this.directory(signal,true)
    if(action==="room")return this.open(this.rooms!.items[Number(id)],signal)
    if(action==="scope"||action==="reset"||action==="find"){
      if(action!=="find")this.scope=action==="scope"?this.sources!.items[Number(id)]:undefined
      this.query=action==="find"?v.text:""
      return this.directory(signal)
    }
    if(action==="message")return this.select(this.stream!.items[Number(id)],signal)
    if(action==="more")return this.read(signal,true)
    if(action==="versions"||action==="versions-more")return this.history(signal,action==="versions-more")
    if(action==="version")return this.inspector.open(this.versions!.items[Number(id)],signal)
    if(action==="current"&&this.selection)return this.inspector.open(this.selection,signal)
    if(action==="filter"||action==="near"||action==="clear"){
      if(action==="clear")this.filters={}
      else if(action==="near")this.filters={anchor:this.selection?.obs_id,descending:this.filters.descending}
      else this.filters={text:searchLiteral(v.text,v.escaped)||undefined,sender:v.sender||undefined,layer:v.layer||undefined,
                         since:v.since||undefined,until:v.until||undefined,descending:v.order==="desc"}
      this.revision++
      await this.read(signal)
    }
  }
}
