import {memberPosition} from "./api.js"
import type {Job,Replies,SearchHit} from "./api.js"
import type {Desk,Values} from "./desk.js"
import {readPage,type Decoded} from "./mobile.js"
import {h,button,options,pretty,stateBadge,submit,badge,message,searchLiteral,literalToggle,evidenceText,queryText,needsEscapes} from "./ui.js"

const modes={literal:"包含文字",exact:"字段全等",filename:"文件名",path:"路径",phone:"电话号码",
  user_id:"用户 ID",msg_id:"消息 ID",hash:"摘要片段",amount:"金额（元）"}
const layers:Values={all:"全部来源",files:"登记文件",text:"原文",entities:"赛道实体",database:"数据库",
  media:"媒体识读",messages:"消息与记录",attachments:"附件",history:"历史版本",residual:"残留候选"}
const sections:Values={hits:"命中项",coverage:"检索范围",query:"查询条件"}
const active=(job?:Job)=>job&&["QUEUED","RUNNING"].includes(job.state)
const labels:Values={field:"限定字段",table:"原表名",uri:"限定来源 vfs://…",time_field:"时间字段",
  since:"起始时间（Unix 或含时区）",until:"截止时间（含端点）"}

export class SearchPane {
  private form:Values={mode:"literal",scope:"all",query:""}
  private current?:Job
  private section="hits"
  private error=""
  private request?:AbortController
  private page?:Decoded<Replies["analysis.found"]>
  private position=[0]
  private revision=0
  private dirty=false
  invalidate(){this.dirty=true}
  constructor(private app:Desk){}
  cancel(){this.request?.abort();this.request=undefined}
  preset(text:string){
    this.cancel()
    this.form={mode:"literal",scope:"all",query:queryText(text)??"",escaped:needsEscapes(text)?"on":""}
    this.current=undefined
    this.reset()
    this.revision++
  }
  private reset(section="hits"){
    this.page=undefined
    this.error=""
    this.position=[0]
    this.section=section
  }
  private async run(task:(s:AbortSignal)=>Promise<void>){
    this.cancel()
    const request=this.request=new AbortController()
    try{await task(request.signal)}
    catch(e){
      if(!request.signal.aborted){
        this.error=message(e)
        this.page=undefined
      }
    }finally{if(this.request===request)this.request=undefined}
  }
  private async load(signal:AbortSignal){
    if(!this.current)return
    const id=this.current.id,api=this.app.api
    const job=await api.get("job.get",{id},signal)
    signal.throwIfAborted()
    this.current=job
    const page=await readPage(signal,async cursor=>{
      const part=await api.get("analysis.found",{id,section:this.section,cursor,report_stale:true},signal)
      signal.throwIfAborted()
      if(part.stale){
        this.reset()
        this.current=undefined
        throw new Error("检材、索引或复核记录已变化。旧结果已失效，请重新检索。")
      }
      return part
    },undefined,10,this.position.at(-1))
    signal.throwIfAborted()
    this.error=""
    this.dirty=false
    this.page=page
  }
  async refresh(reason:string){
    if(!this.request&&this.current&&(reason!=="events"||this.dirty||active(this.current)||this.page?.partial&&!this.page.verified)){
      await this.run(signal=>this.load(signal))
    }
  }
  async act(action:string,id:string,v:Values){
    if(action==="work-find-extract"){
      const r=this.page?.items[Number(id)]
      if(!r?.sqlite_ref||r.table===undefined||!r.line)return
      const field=r.sqlite_ref
      await this.run(async signal=>{
        const coordinates=r.table_index!=null&&r.column_index!=null?
          {table_index:r.table_index,column_index:r.column_index}:{table:r.table,column:field.column}
        const result=await this.app.api.get("sql.extract",{uri:r.uri,line:r.line!,commit:r.commit,...coordinates},signal)
        signal.throwIfAborted()
        if(result.sha256!==field.sha256||result.size!==field.bytes)throw new Error("字段字节与检索时不符，请重新检索")
        // The new derived node changes the set covered by the last search.
        this.current=undefined
        this.reset()
        this.error="字段已派生，案件文件清单已更新。可用原条件重新检索。"
        await this.app.jump({uri:result.uri,offset:r.field_byte_range?.[0]??0,view:"hex"})
      })
      this.app.paint()
      return
    }
    if(action==="work-find-inspect"){
      const r=this.page?.items[Number(id)]
      if(r?.run_id&&r.obs_id)return this.app.work.locateActivity(r.run_id,r.obs_id)
      return
    }
    if(action==="work-find-jump"||action==="work-find-bytes"||action==="work-find-shared"){
      const r=this.page?.items[Number(id)]
      if(!r?.uri)return
      if(action==="work-find-bytes"&&r.match_byte_range)
        return this.app.jump({uri:r.uri,view:"hex",offset:r.match_byte_range[0]})
      if(r.layer==="media"&&r.media_id)return this.app.jump({uri:r.uri,view:"media",mediaId:r.media_id,mediaVersion:r.version})
      const loc=r.locator
      const member=memberPosition(action==="work-find-shared"?loc?.shared:loc)
      if(member)return this.app.jump({...member,view:"hex"})
      if(action==="work-find-shared")return
      const sql=r.layer==="database"||r.layer==="messages"&&!!loc?.table
      const uri=sql?r.uri:loc?.wal_uri??r.uri
      const text=r.layer==="text"&&!r.encoding?.startsWith("utf-32")
      await this.app.jump({uri,view:sql?"sqlite":text?"text":"hex",
        table:sql?r.table:undefined,commit:r.commit,line:sql?r.line??loc?.line:undefined,
        offset:sql?undefined:r.match_byte_range?.[0]??r.offset??loc?.offset??loc?.byte_range?.[0]??loc?.member_header??0})
      return
    }
    await this.run(async signal=>{
      const api=this.app.api
      if(action==="work-find"){
        this.form=v
        this.reset()
        this.current=undefined
        const job=await api.get("analysis.find",{query:searchLiteral(v.query,v.escaped),mode:v.mode,scope:v.scope,table:v.table||undefined,
          field:v.field||undefined,uri:v.uri||undefined,since:v.since||undefined,until:v.until||undefined,
          time_field:v.time_field||undefined,unit:v.unit||undefined,force:!!v.force},signal)
        signal.throwIfAborted()
        this.current=job
      }else if(action==="work-find-select"){
        const job=await api.get("job.get",{id},signal)
        signal.throwIfAborted()
        if(job.origin!=="search")throw new Error("请选择检索任务")
        this.reset()
        this.current=job
      }else if(this.current){
        const args={id:this.current.id}
        if(action==="work-find-section")this.reset(id)
        if(action==="work-find-prev"&&this.position.length>1)this.position.pop()
        if(action==="work-find-next"&&this.page?.next!=null)this.position.push(this.page.next)
        if(action==="work-find-pause")await api.get("job.pause",args,signal)
        if(action==="work-find-cancel")await api.get("job.cancel",args,signal)
        if(action==="work-find-resume")await api.get("job.resume",args,signal)
      }
      signal.throwIfAborted()
      await this.load(signal)
    })
    this.app.paint()
  }
  private item(r:SearchHit,i:number){
    if(this.section!=="hits")return h`<details class="mobile-detail"><summary>${r.relative??"检索条件与来源版本"}
      ${r.hits!=null&&h` · ${r.hits} 项`} ${r.issues?.length?badge("有缺口","amber"):null}</summary>
      <pre class="readout">${pretty(r)}</pre></details>`
    const loc=r.locator
    const line=r.match_line??r.line??loc?.line??loc?.start_line
    const member=memberPosition(loc)
    const json=loc?.json_pointer!=null&&loc.byte_range
    const markup=loc&&String(loc.coordinates).startsWith("html_")&&loc.byte_range
    const cell=loc&&(loc.coordinates==="delimited_value"||loc.coordinates==="delimited_key")&&loc.byte_range
    return h`<article class="finding case-search-hit">
      <header>${badge(layers[r.layer]??r.layer)}<strong>${r.relative}</strong>
        <span class="row wrap-row">
          ${r.run_id&&r.obs_id&&button("work-find-inspect","查看记录","layers",String(i),"small subtle")}
          ${button("work-find-jump",member?(loc?.coordinate?"单元格 XML":"工作表 XML"):loc?.member_header!=null?"ZIP 条目头":
            json||cell||markup?"原始字节":"定位","target",String(i),"small subtle")}
          ${memberPosition(loc?.shared)&&button("work-find-shared","共享字符串","target",String(i),"small subtle")}
        </span></header>
      <small>${r.table} ${line!=null?"行 "+line:""} ${r.path?.join(" › ")} ${r.state??""}</small>
      ${json&&h`<div><code>${loc.json_pointer||"/"}</code>
        <small>${loc.coordinates==="json_key"?"键名":loc.coordinates==="json_value"?"字段值":"所在记录"} · 字节 [${json.join(", ")})</small></div>`}
      ${cell&&h`<div><code>第 ${loc.logical_row} 条 · 第 ${loc.column_index} 列</code>
        <small>${loc.coordinates==="delimited_key"?"表头":"字段值"} · ${loc.encoding} · 字节 [${cell.join(", ")})</small></div>`}
      ${markup&&h`<div><code>${loc.table_index!=null?"表 "+loc.table_index+" · 行 "+loc.row_index+
        (loc.cell_index?" · 格 "+loc.cell_index:""):loc.block_index?"HTML 块 "+loc.block_index:"HTML 标签"}</code>
        <small>${loc.coordinates==="html_key"?"表头":loc.attribute} · ${loc.encoding} · 字节 [${markup.join(", ")})</small></div>`}
      ${loc?.sheet&&loc.member_range&&h`<div><code>${loc.coordinate??loc.sheet+" · 行 "+loc.row}</code>
        <small>${loc.member} · 解压后字节 [${loc.member_range.join(", ")})</small></div>`}
      ${r.match_byte_range&&h`<div class="row wrap-row">
        <small>${r.encoding} · 首次命中字节 [${r.match_byte_range.join(", ")})</small>
        ${button("work-find-bytes","原始字节","target",String(i),"small")}</div>`}
      ${r.sqlite_ref&&h`<div class="row wrap-row">
        <small>${r.sqlite_ref.encoding??"BLOB"} · ${r.sqlite_ref.bytes} B
          ${r.field_byte_range&&" · 命中字节 ["+r.field_byte_range.join(", ")+")"}</small>
        ${button("work-find-extract","派生并定位字节","target",String(i),"small")}</div>`}
      ${r.value_is_context&&badge(r.match==="field_digest"?"字段摘要":"命中上下文","blue")}
      <pre class="readout">${r.match==="time"?r.instants?.join(" · ")+" ns":typeof r.value==="string"?evidenceText(r.value):pretty(r.value)}</pre>
      <details class="mobile-detail"><summary>字段路径与原始坐标</summary><pre class="readout">${pretty(r)}</pre></details>
    </article>`
  }
  render(){
    const form=this.form,j=this.current,p=this.page
    const previous=this.app.jobs.filter(x=>x.origin==="search"&&x.id!==j?.id)
    return h`<section class="bench-section case-search">
      <div class="bench-scroll" data-scroll="case-search-${this.section}-${this.position.length}">
      <form data-form="work-find" data-keep="search-${this.revision}" class="stack-sm">
        <div class="row wrap-row">
          <select aria-label="检索模式" name="mode">${options(modes,form.mode)}</select>
          <input type="search" name="query" value="${form.query}" aria-label="检索词" placeholder="检索词、号码、金额或摘要">
          <select aria-label="检索范围" name="scope">${options(layers,form.scope)}</select>
          ${submit("检索","search","small primary")}
        </div>
        <details class="fold" data-state="case-search-conditions"><summary>字段、时间和来源</summary><div class="form-grid">
          ${Object.entries(labels).map(([k,label])=>h`<label>${label}<input name="${k}" value="${form[k]??""}"></label>`)}
          <label>原始金额单位<select name="unit">${options({yuan:"元",cents:"分",wan:"万元"},form.unit||"yuan")}</select></label>
          ${literalToggle(!!form.escaped)}
          <label class="check"><input type="checkbox" name="force">重新执行</label>
        </div></details>
      </form>
      <p class="note">按原始字段列出命中项，同一条记录可出现多次。历史与残留仅覆盖已生成的候选。金额查询以元输入，时间范围包含两个端点。</p>
      ${this.error&&h`<p class="notice warn" role="alert">${this.error}</p>`}
      ${j&&h`<div class="row wrap-row case-search-status">${stateBadge(j.state)}
        <strong>${j.done} / ${j.files} 份 · ${p?.hits??j.hits??0} 项</strong>
        ${p?.partial&&badge(p.verified?"存在覆盖缺口":"尚未完成","amber")}
        ${active(j)&&h`${button("work-find-pause","暂停","pause","","small")}${button("work-find-cancel","取消","close","","small")}`}
        ${["PAUSED","CANCELLED","FAILED"].includes(j.state)&&button("work-find-resume","继续","play","","small")}
      </div>${j.error&&h`<p class="notice warn">${j.error}</p>`}
      <div class="row wrap-row">${Object.entries(sections).map(([k,label])=>button("work-find-section",label,"",k,"small "+(k===this.section?"tinted":"subtle")))}
        <span class="spacer"></span>
        ${p&&h`<span class="case-search-page" data-section="${this.section}" data-page="${this.position.length}">第 ${this.position.length} 页</span>`}
        ${this.position.length>1&&button("work-find-prev","上一页","back","","small")}
        ${p?.next!=null&&button("work-find-next","下一页","arrow","","small")}</div>
      ${p?.items.map((r,i)=>this.item(r,i))}
      ${p?.verified&&!p.items.length&&h`<p>当前检索范围没有匹配项，可查看检索范围与缺口。</p>`}`}
      ${previous.length>0&&h`<details class="fold" data-state="case-search-jobs"><summary>近期检索</summary>${previous.map(x=>
        button("work-find-select",x.created+" · "+x.name,"search",x.id,"small full"))}</details>`}
      </div></section>`
  }
}
