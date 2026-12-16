import type {Desk,Values} from "./desk.js"
import type {DiskLocation,DiskRow,Job,Replies} from "./api.js"
import type {VfsNode} from "./protocol.js"
import {readPage,type Decoded} from "./mobile.js"
import {h,icon,button,ib,badge,empty,field,options,option,pretty,size,submit,stateBadge,time,message} from "./ui.js"

type Contents=Decoded<Replies["disk.contents"]>
type Plan=Decoded<Replies["disk.plan"]>
const sections:Values={entries:"目录",volumes:"卷",partitions:"分区",history:"结构记录",issues:"缺口",sources:"分段",outputs:"派生件"}
const states:Values={"":"全部状态",FILE:"现存文件",DIRECTORY:"目录",DELETED_ENTRY:"仅历史目录项",
  CANDIDATE:"恢复候选",FRAGMENT:"可读片段",UNREADABLE:"无法核实",SYMLINK:"符号链接",SPECIAL:"特殊文件"}
const stages:Values={verify:"核对各段",logical_hash:"计算逻辑摘要",directory:"读取目录",read:"提取字节",
  derive:"登记派生件",analyze:"下游解析",recheck:"再次核对来源",complete:"完成"}
const grades:Values={CURRENT_FILE:"现存文件",LOGICAL_RANGE:"逻辑范围",FILE_RANGE:"文件区间",
  VERIFIED_BYTES:"所选字节与给定摘要一致",UNVERIFIED_CONTENT:"候选内容尚未核验"}
const candidate=(row:DiskRow)=>row.state==="CANDIDATE"||row.state==="FRAGMENT"
const pending=(job?:Job)=>!!job&&["RUNNING","QUEUED"].includes(job.state)
const status=(s:string)=>badge(states[s]||s,s==="FILE"?"green":s==="DIRECTORY"?"blue":"amber")
const validInt=(raw:string|undefined,min=0)=>{
  if(!raw?.trim())return undefined
  const n=Number(raw)
  if(!/^\d+$/.test(raw.trim())||!Number.isSafeInteger(n)||n<min)throw new Error("请检查字节位置和长度")
  return n
}
const label=(r:DiskRow)=>r.path??r.reason??String(r.relative??r.format??r.state??r.type??r.index??"记录")
export const diskLike=(n:VfsNode)=>["raw","ewf","vhd","vhdx","qcow2","vmdk","dmg","android_sparse","unknown","binary"].includes(n.kind)
  ||/\.(?:[0-9]{3,8}|ex?\d\d|dd|img|ima|vmdk|vhdx?|qcow2?|dmg)$/i.test(n.name)

export class DiskPane {
  private uri=""
  private request?:AbortController
  private plan?:Plan
  private job?:Job
  private output?:Job
  private summary?:Contents
  private page?:Contents
  private selected?:DiskRow
  private extents?:Contents
  private section="entries"
  private state=""
  private path=""
  private parent?:string
  private positions=[0]
  private error=""
  private stale=false
  private order=""
  constructor(private app:Desk){}
  get active(){return !!this.uri}
  close(){
    this.request?.abort()
    this.request=undefined
    this.uri=this.order=this.error=""
    this.plan=this.job=this.output=this.summary=undefined
    this.reset()
  }
  invalidate(){this.stale=true}
  private reset(section="entries"){
    this.section=section
    this.positions=[0]
    this.parent=this.page=this.selected=this.extents=undefined
    this.path=this.state=""
  }
  private async run(work:(signal:AbortSignal)=>Promise<void>){
    this.request?.abort()
    const req=this.request=new AbortController()
    this.error=""
    this.app.paint()
    try{await work(req.signal)}
    catch(e){
      if(!req.signal.aborted){
        this.error=message(e)
        if(this.stale)this.clearResults()
      }
    }finally{
      if(this.request===req){this.request=undefined;this.app.paint()}
    }
  }
  private clearResults(){
    this.summary=this.selected=this.extents=this.page=undefined
  }
  async open(uri:string,id?:string){
    this.close()
    this.uri=uri
    await this.run(async signal=>{
      if(id)return this.previous(id,signal)
      await this.preview(signal)
    })
  }
  private async previous(id:string,signal:AbortSignal){
    const job=await this.app.api.get("job.get",{id},signal)
    if(job.origin!=="logical_disk")throw new Error("请选择镜像作业")
    const scan=job.scan_id?await this.app.api.get("job.get",{id:job.scan_id},signal):job
    signal.throwIfAborted()
    if(scan.uri!==this.uri)throw new Error("扫描与当前镜像不同")
    this.reset()
    this.summary=undefined
    this.job=scan
    this.output=job.scan_id?job:undefined
    await this.refresh(signal)
  }
  private segments(){
    return this.order.trim()?this.order.split(/\r?\n/).map(s=>s.trim()).filter(Boolean):undefined
  }
  private async preview(signal:AbortSignal,append=false){
    const args={uri:this.uri,segments:this.segments()}
    const plan=await readPage(signal,cursor=>this.app.api.get("disk.plan",{...args,cursor},signal),append?this.plan:undefined)
    signal.throwIfAborted()
    this.plan=plan
  }
  private async read(signal:AbortSignal){
    const id=this.job?.id
    if(!id)return
    const args={id,section:this.section,state:this.state||undefined,path:this.path||undefined,parent:this.parent}
    const page=await readPage(signal,cursor=>this.app.api.get("disk.contents",{...args,cursor},signal),
      undefined,20,this.positions.at(-1))
    signal.throwIfAborted()
    this.page=page
  }
  private async mapping(signal:AbortSignal,more=false){
    const id=this.job?.id,row=this.selected
    if(!id||!row?.entry||!row.sha256||this.section!=="entries")return
    const data=await readPage(signal,cursor=>this.app.api.get("disk.contents",{id,section:"extents",entry:row.entry,cursor},signal),
      more?this.extents:undefined,6)
    signal.throwIfAborted()
    this.extents=data
  }
  private async refresh(signal:AbortSignal){
    if(!this.job)return
    const id=this.job.id
    const job=await this.app.api.get("job.get",{id},signal)
    const output=this.output?await this.app.api.get("job.get",{id:this.output.id},signal):undefined
    signal.throwIfAborted()
    this.job=job
    this.output=output
    if(job.state!=="SUCCEEDED"||!job.verified){this.clearResults();return}
    if(!this.summary||this.stale){
      const info=await readPage(signal,cursor=>this.app.api.get("disk.contents",{id,section:"summary",cursor},signal),undefined,1)
      signal.throwIfAborted()
      this.summary=info
    }
    if(!this.page||this.stale||this.section==="outputs")await this.read(signal)
    this.stale=false
  }
  async update(){
    if(!this.active||this.request||!this.job)return
    if(this.stale||pending(this.job)||pending(this.output))await this.run(signal=>this.refresh(signal))
  }
  async act(action:string,id:string,v:Values){
    if(action==="disk-close"){this.close();return}
    if(!this.uri)return
    if(action==="disk-physical"){
      const loc=id==="record"?this.selected?.locator:this.extents?.items[Number(id)]
      if(loc?.uri&&typeof loc.physical==="number")return this.app.jump({uri:loc.uri,offset:loc.physical,view:"hex"})
      throw new Error("该逻辑区间无可定位的物理字节")
    }
    await this.run(async signal=>{
      const api=this.app.api
      if(action==="disk-previous"&&id)return this.previous(id,signal)
      if(action==="disk-plan-more")return this.preview(signal,true)
      if(action==="disk-order"||action==="disk-restart"){
        this.order=v.segments||""
        this.reset()
        this.plan=this.summary=this.job=this.output=undefined
        return this.preview(signal)
      }
      if(action==="disk-scan"){
        const job=await api.get("disk.scan",{uri:this.uri,segments:this.segments(),
          expected_bytes:validInt(v.bytes,1),expected_sha256:v.digest?.trim()||undefined},signal)
        signal.throwIfAborted()
        this.reset()
        this.summary=this.output=undefined
        this.job=job
        return this.refresh(signal)
      }
      if(!this.job)return
      if(["disk-pause","disk-continue","disk-cancel"].includes(action)){
        const method=action==="disk-pause"?"job.pause":action==="disk-continue"?"job.resume":"job.cancel"
        await api.get(method,{id},signal)
        signal.throwIfAborted()
        return this.refresh(signal)
      }
      if(action==="disk-refresh"){
        this.stale=true
        return this.refresh(signal)
      }
      if(action==="disk-inspect"){
        this.selected=this.page?.items[Number(id)]
        this.extents=undefined
        return this.mapping(signal)
      }
      if(action==="disk-run-more")return this.mapping(signal,true)
      if(action==="disk-materialize"||action==="disk-range"){
        const row=action==="disk-materialize"?this.selected:undefined
        if(action==="disk-materialize"&&!row?.entry)throw new Error("请先选择文件")
        const out=await api.get("disk.materialize",{id:this.job.id,entry:row?.entry,
          offset:validInt(v.offset),length:validInt(v.length,1),expected_sha256:v.digest?.trim()||undefined,
          accept_candidate:v.accept==="on"},signal)
        signal.throwIfAborted()
        this.output=out
        return this.refresh(signal)
      }
      if(action==="disk-folder"){this.reset();this.parent=id||undefined}
      if(action==="disk-filter"){this.reset();this.state=v.state;this.path=v.path}
      if(action==="disk-section")this.reset(id)
      if(action==="disk-next"&&this.page?.next!=null)this.positions.push(this.page.next)
      if(action==="disk-back"&&this.positions.length>1)this.positions.pop()
      this.selected=this.page=this.extents=undefined
      await this.read(signal)
    })
  }

  private progress(job:Job){
    return h`<article class="disk-progress">
      <div class="row wrap-row"><strong>${job.name}</strong>${stateBadge(job.state)}<span class="spacer"></span>
      ${pending(job)?h`${button("disk-pause","暂停","",job.id,"small")}${button("disk-cancel","取消","",job.id,"small")}`:
        ["PAUSED","CANCELLED","FAILED"].includes(job.state)&&button("disk-continue","继续","play",job.id,"small")}</div>
      <div class="row"><small>${stages[job.stage]||job.stage} · ${job.done}/${job.units??job.files}</small>
        <progress max="100" value="${job.progress}"></progress> <b>${job.progress}%</b></div>
      ${job.error&&h`<div class="notice warn">${job.error}</div>`}
      ${job.output_uri&&job.verified&&h`<p>${grades[job.evidence_state||""]||"已派生"} · ${size(job.bytes||0)}</p>
        <code>${job.value}</code>
        ${button("open-file","打开派生件","open",job.output_uri,"small tinted")}
        ${job.warnings>0&&badge("下游告警 "+job.warnings,"amber")}`}
    </article>`
  }

  private inputs(){
    const plan=this.plan
    return h`<section class="disk-input">
      <header class="row"><h3>已登记分段</h3>${plan&&badge(plan.mode.toUpperCase(),"blue")}</header>
      ${plan&&h`<p>${plan.segments} 段 · ${size(plan.physical_bytes)} ·
        ${plan.order==="provided"?"指定顺序":plan.order==="single"?"单文件":"同目录编号顺序"}</p>
        <ol>${plan.items.map(p=>h`<li><div class="row"><b>${p.index}</b><span>${p.relative}</span><small>${size(p.size)}</small></div>
          <code>${p.sha256}</code></li>`)}</ol>
        ${plan.next!=null&&button("disk-plan-more","更多分段","down","","small")}`}
      <details data-state="disk-order-${this.uri}"><summary>手动指定分段顺序</summary>
        <form data-keep="disk-order-${this.uri}" data-form="disk-order" class="stack-sm">
        <label>每行一个本案 URI，须含当前文件。留空恢复自动识别。
          <textarea name="segments" rows="4" spellcheck="false" placeholder="vfs://…">${this.order}</textarea></label>
        ${submit("预览顺序","list","small")}</form></details>
    </section>`
  }

  private list(){
    const p=this.page,all=this.section==="entries",dir=this.parent
    const folders=dir?.split("/")??[]
    return h`<div class="disk-sections" role="group" aria-label="镜像内容">${Object.entries(sections).map(([id,text])=>
      button("disk-section",text+(id==="issues"?" "+(this.summary?.statistics?.issues??0):""),"",id,
             "small "+(this.section===id?"tinted":"subtle")))}</div>
      ${all&&h`<form class="row disk-search" data-form="disk-filter" data-keep="disk-filter-${this.job?.id}-${dir??""}">
        <select name="state" aria-label="证据状态">${options(states,this.state)}</select>
        <input name="path" aria-label="镜像内路径" value="${this.path}" placeholder="搜索卷内路径或文件名">
        ${submit("查找","search","small")}</form>
        ${dir&&h`<nav class="disk-route">${button("disk-folder","全部路径","folder","","small subtle")}
          ${folders.map((name,i)=>button("disk-folder",name,"chevron",folders.slice(0,i+1).join("/"),"small subtle"))}</nav>`}`}
      <div class="disk-list" data-scroll="logical-${this.job?.id}-${this.section}-${dir??""}-${this.positions.length}">
        ${!p?empty("正在读取"):!p.items.length?empty("此范围暂无记录","可切换目录或检查解析缺口。","folder"):
          p.items.map((row,i)=>h`<div class="disk-row ${row===this.selected?"picked":""}">
            <button data-act="disk-inspect" data-id="${i}" aria-pressed="${row===this.selected}">
              ${icon(row.directory?"folder":candidate(row)?"eye":"file",16)}
              <span><strong>${label(row)}</strong>
              <small>${row.entry?"#"+row.entry+" · ":""}${row.format} ${row.offset!=null?" @ "+row.offset:""}
              ${row.bytes!=null?" · "+size(row.bytes):""}${row.sha256&&" · "+row.sha256.slice(0,16)+"…"}</small></span>
              ${row.state&&status(row.state)}</button>
            ${all&&row.state==="DIRECTORY"&&row.path&&ib("disk-folder","进入目录","chevron",row.path)}
            ${this.section==="volumes"&&row.partition!=null&&ib("disk-folder","打开卷根目录","folder","p"+row.partition)}
            ${row.uri&&ib("open-file","打开文件","open",row.uri)}
          </div>`)}
      </div>
      <div class="file-paging row"><small>第 ${this.positions.length} 页 · 本页 ${p?.items.length||0} 条</small><span class="spacer"></span>
        ${this.positions.length>1&&button("disk-back","上一页","back","","small")}
        ${p?.next!=null&&button("disk-next","下一页","arrow","","small")}</div>`
  }

  render(){
    const s=this.summary?.statistics,j=this.job
    const prior=this.app.jobs.filter(job=>job.origin==="logical_disk"&&job.operation==="scan"&&job.uri===this.uri)
    return h`<section class="bench-section disk-view">
      <header class="disk-top"><div class="row wrap-row"><h3>逻辑镜像</h3>
        ${s&&badge(j?.format||"已扫描","blue")}${s&&badge(s.issues?"有缺口":"逻辑摘要已核对",s.issues?"amber":"green")}
        <span class="spacer"></span>
        ${prior.length>0&&h`<select aria-label="已保存的镜像扫描" data-change="disk-previous" class="fit">
          ${option("","打开扫描…",j?.id)}${prior.map(item=>option(item.id,time(item.created)+" · "+item.id.slice(-6),j?.id))}</select>`}
        ${j&&ib("disk-refresh","刷新当前扫描","refresh")}${j&&button("disk-restart","分段设置","","","small")}
        ${ib("disk-close","关闭逻辑镜像","close")}</div>
        <p>${this.app.name(this.uri)}${j?.bytes!=null&&" · "+size(j.bytes)}</p>
        ${s&&h`<div class="disk-counts">${[[s.volumes,"卷"],[s.visible_entries,"目录项"],
          [s.states.FILE||0,"现存文件"],[s.distinct_file_hashes,"不同内容"],
          [(s.states.CANDIDATE||0)+(s.states.FRAGMENT||0),"待核内容"]].map(([n,label])=>h`<span><b>${n}</b>${label}</span>`)}</div>`}
        ${this.error&&h`<p class="notice warn" role="alert">${this.error}</p>`}
      </header>
      ${s?this.list():h`<div class="bench-scroll disk-plan">${j?this.progress(j):this.inputs()}
        ${pending(j)&&h`<p>按完整卷保存断点。离开页面后，仍可在处理中心查看进度。</p>`}
      </div>`}
    </section>`
  }

  private address(loc:DiskLocation,id:string){
    const offset=loc.physical
    return h`<div class="disk-loc">
      <div class="row wrap-row"><b>${loc.codec}</b>${loc.segment&&badge("第 "+loc.segment+" 段")}
        ${offset!=null&&loc.uri&&button("disk-physical","原始位置","target",id,"small tinted")}</div>
      ${loc.file_offset!=null&&h`<small>文件 ${loc.file_offset} · 逻辑 ${loc.logical??"填零"} · ${loc.length} B</small>`}
      ${offset!=null&&h`<small>物理 ${offset}${loc.inner!=null?" · 解码块内 "+loc.inner:""}</small>`}
      <details><summary>映射详情</summary><pre class="readout">${pretty(loc)}</pre></details></div>`
  }
  private extract(row?:DiskRow){
    const historical=row&&candidate(row)
    return h`<form class="stack-sm disk-extraction" data-form="${row?"disk-materialize":"disk-range"}"
       data-keep="logical-output-${this.job?.id}-${row?.entry??"range"}">
      <div class="form-grid">
        ${field(row?"文件起点":"逻辑起点","offset",row?"":"0","0",h`type="number" min="0"`)}
        ${field("长度（字节）","length","",row?"到文件末尾":"必填",h`type="number" min="1"`)}
      </div>
      ${field("核对选中内容的 SHA-256","digest","","可选，独立来源的完整摘要")}
      ${historical&&h`<label class="disk-accept"><input type="checkbox" name="accept" required>
        我理解这是待核内容，字节一致不能证明删除过程。</label>`}
      ${submit(historical?"提取候选副本":row?"提取文件":"提取逻辑区间","export","primary small")}
    </form>`
  }
  right(){
    const row=this.selected,s=this.summary,j=this.job
    return h`<aside class="bench-right disk-side">
      <header class="row"><h3>${row?"原始记录":s?"镜像依据":"扫描设置"}</h3><span class="spacer"></span>
        ${this.request&&badge("读取中","blue")}${ib("disk-close","返回文件","close")}</header>
      <div class="activity-fields" data-scroll="disk-inspector-${j?.id}-${this.section}-${row?.entry??row?.offset??0}">
        ${this.output&&this.progress(this.output)}
        ${!j?h`<form class="stack-sm" data-keep="disk-scan-${this.uri}" data-form="disk-scan">
            <p>将复核所有分段，按逻辑顺序计算摘要，再读取分区和目录。</p>
            ${field("逻辑总长度（字节）","bytes","","可选",h`type="number" min="1"`)}
            ${field("整盘 SHA-256","digest","","可选，核对采集记录")}
            ${this.plan?.mode==="raw"&&this.plan.order!=="single"&&h`<div class="notice warn">仅凭段号无法证明最后一段完整。可填写总长度或摘要。</div>`}
            ${this.plan&&submit("核验并扫描","play")}
          </form>`:s?h`
          ${row&&h`<article class="disk-choice">
            <h4>${label(row)}</h4>
            ${row.state&&status(row.state)}
            ${row.reason&&h`<p>${row.reason}</p>`}
            ${row.available_bytes!=null&&h`<p>可读 ${row.available_bytes} / ${row.bytes} B</p>`}
            ${row.sha256&&h`<code>${row.sha256}</code>`}
            ${this.section==="entries"&&row.entry&&row.sha256&&!pending(this.output)&&this.extract(row)}
            ${row.locator&&h`<h4>目录记录位置</h4>${this.address(row.locator,"record")}`}
            ${this.extents&&h`<h4>内容区间</h4>
              ${this.extents.items.map((v,i)=>this.address(v as DiskLocation,String(i)))}
              ${this.extents.next!=null&&button("disk-run-more","更多映射","down","","small")}`}
            <details data-state="disk-item-${row.entry}" ${!row.entry?h`open`:""}><summary>全部原始字段</summary>
              <pre class="readout">${pretty(row)}</pre></details></article>`}
          <details data-state="disk-range-${j.id}"><summary>按逻辑区间提取</summary>
            ${!pending(this.output)&&this.extract()}</details>
          <h4>整盘逻辑 SHA-256</h4><code>${s.logical_sha256}</code>
          ${s.partial&&button("disk-section","查看未解释范围","warn","issues","small")}
          <details data-state="disk-overview-${j.id}"><summary>扫描依据与覆盖</summary>
            <pre class="readout">${pretty({summary:s.items,statistics:s.statistics,job:j.id})}</pre></details>`:
            h`<p>完成所有分段复核后才能查看目录与文件范围。</p>`}
      </div>
    </aside>`
  }
}
