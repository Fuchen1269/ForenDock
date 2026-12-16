import type {Job,Replies} from "./api.js"
import type {Desk,Values} from "./desk.js"
import {readPage,type Decoded} from "./mobile.js"
import {h,button,option,options,pretty,stateBadge,submit,message} from "./ui.js"

const sections={candidates:"候选与历史",coverage:"页与帧覆盖",boundaries:"提交边界",scope:"扫描输入"}
const tiers={"":"全部类型",freelist_record:"空闲页记录",live_freeblock_record:"空闲块记录",unallocated_fragment:"未分配片段",
  wal_frame_unverified:"未验证 WAL 帧",committed_wal_history:"已验证历史"}
const active=(job?:Job)=>!!job&&["RUNNING","QUEUED"].includes(job.state)
const number=(v:string)=>v?Number(v):undefined
const range=(label:string,name:string)=>h`<label>${label}<input name="${name}" type="number" min="1" placeholder="不限"></label>`

export class RecoveryPanel {
  private uri=""
  private job?:Job
  private request?:AbortController
  private section="candidates"
  private page?:Decoded<Replies["sql.recovered"]>
  private positions:number[]=[0]
  private error=""
  constructor(private app:Desk){}
  cancel(){this.request?.abort();this.request=undefined}
  private async run(task:(signal:AbortSignal)=>Promise<void>){
    this.cancel()
    const req=this.request=new AbortController()
    try{await task(req.signal)}
    catch(e){if(!req.signal.aborted){this.error=message(e);this.page=undefined}}
    finally{if(this.request===req)this.request=undefined}
  }
  async open(uri:string,id?:string){
    this.cancel()
    const latest=this.app.jobs.find(j=>j.origin==="recovery"&&j.uri===uri)
    this.uri=uri
    this.reset()
    this.job=undefined
    const target=id??latest?.id
    if(target)await this.run(async signal=>{
      const job=await this.app.api.get("job.get",{id:target},signal)
      signal.throwIfAborted()
      if(job.uri!==uri||job.origin!=="recovery")throw new Error("扫描与当前数据库不符")
      this.job=job
      await this.load(signal)
    })
  }
  private reset(section="candidates"){
    this.section=section
    this.positions=[0]
    this.page=undefined
    this.error=""
  }
  private async load(signal:AbortSignal){
    if(!this.job)return
    const id=this.job.id
    const status=await this.app.api.get("job.get",{id},signal)
    signal.throwIfAborted()
    this.job=status
    const page=await readPage(signal,cursor=>this.app.api.get("sql.recovered",{id,section:this.section,cursor},signal),
      undefined,5,this.positions.at(-1))
    signal.throwIfAborted()
    this.error=""
    this.page=page
  }
  async update(){
    if(!this.request&&active(this.job))await this.run(signal=>this.load(signal))
  }
  async act(action:string,id:string,v:Values){
    if(action==="db-scan-select")return this.open(this.uri,id)
    await this.run(async signal=>{
      const api=this.app.api
      if(action==="db-scan"){
        const job=await api.get("sql.recover",{uri:this.uri,table:v.table||undefined,first_page:number(v.first_page),
          last_page:number(v.last_page),from_commit:number(v.from_commit),to_commit:number(v.to_commit),
          tiers:v.tier?[v.tier]:undefined,force:true},signal)
        signal.throwIfAborted()
        this.reset()
        this.job=job
      }else if(this.job){
        const args={id:this.job.id}
        if(action==="db-scan-pause")await api.get("job.pause",args,signal)
        if(action==="db-scan-resume")await api.get("job.resume",args,signal)
        if(action==="db-scan-cancel")await api.get("job.cancel",args,signal)
        if(action==="db-scan-section")this.reset(id)
        if(action==="db-scan-forward"&&this.page?.next!=null)this.positions.push(this.page.next)
        if(action==="db-scan-back"&&this.positions.length>1)this.positions.pop()
      }
      signal.throwIfAborted()
      await this.load(signal)
    })
  }
  render(uri:string,tables:string[]){
    const j=this.job,p=this.page
    const previous=this.app.jobs.filter(job=>job.origin==="recovery"&&job.uri===uri)
    if(j&&!previous.some(job=>job.id===j.id))previous.unshift(j)
    return h`<form data-form="db-scan" class="stack-sm" data-keep="scan-${uri}">
      <div class="form-grid"><label>扫描范围<select name="table">${option("","整库")}${tables.map(t=>option(t,t))}</select></label>
        <label>记录类型<select name="tier">${options(tiers)}</select></label>
        ${range("起始页","first_page")}${range("结束页","last_page")}
        ${range("首次变更编号","from_commit")}${range("末次变更编号","to_commit")}
      </div>
      <p class="note">页码与提交编号包含两端。填写提交区间时只比较相邻提交。空闲页按布局匹配，归属仍需核对。</p>
      <div class="row wrap-row">${submit("开始扫描","play")}
        ${previous.length>0&&h`<select class="fit" data-change="db-scan-select" aria-label="已保存扫描">
          ${previous.map(i=>option(i.id,i.created+" · "+i.id,i.id===j?.id?i.id:""))}</select>`}
      </div>
    </form>
    ${this.error&&h`<p class="notice">${this.error}</p>`}
    ${j&&h`<article class="finding db-scan-results">
      <header><h3>扫描进度 · ${j.progress}%</h3>${stateBadge(j.state)}</header>
      <div class="row wrap-row"><progress max="100" value="${j.progress}"></progress>
        <small>${j.done} / ${j.units??"待核对"} 段 · ${j.candidates} 条结果 · ${j.distinct_cells} 个去重单元</small>
        ${active(j)&&button("db-scan-pause","暂停","","","small")}
        ${(active(j)||j.state==="PAUSED")&&button("db-scan-cancel","取消","stop","","small")}
        ${["PAUSED","CANCELLED","FAILED"].includes(j.state)&&button("db-scan-resume","继续","play","","small")}
        ${button("db-scan-refresh","刷新","refresh","","small")}
      </div>
      <p>${j.error||(!j.verified?"已保存完整分段，尚未完成原件复核":j.partial?"部分可读，请核对页与提交边界":"输入已复核")}
        · 跳过 ${j.skipped} 段 · 范围外 ${j.filtered} 条</p>
      <div class="row wrap-row">${Object.entries(sections).map(([k,t])=>button("db-scan-section",t,"",k,"small "+(k===this.section?"tinted":"subtle")))}</div>
      ${p&&h`<div class="row"><small>本页 ${p.items.length} 条 · 已保存 ${p.total} 条${p.total_known?"":" · 总量未确认"}</small>
        ${this.positions.length>1&&button("db-scan-back","上一页","back","","small")}
        ${p.next!==null&&button("db-scan-forward","下一页","arrow","","small")}</div>
        ${p.items.map(item=>h`<details class="mobile-detail"><summary>${item.evidence_state??item.reason??item.wal_status??item.version??"扫描明细"}
          ${item.table??item.tree_table??""} ${item.page?"页 "+item.page:item.to_commit?"提交 #"+item.to_commit:""}
        </summary><pre class="readout">${pretty(item)}</pre></details>`)}`}
    </article>`}`
  }
}
