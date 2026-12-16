import type {Dict,Job,Question,Replies} from "./api.js"
import type {Desk,Values} from "./desk.js"
import {readPage,type Decoded} from "./mobile.js"
import {badge,button,field,h,message,option,options,pretty,stateBadge,submit,toast} from "./ui.js"

const sections:Values={candidates:"候选",comparison:"值对照",hits:"命中",gaps:"缺口",sources:"清单",
  steps:"执行记录",plan:"读题与范围",reviews:"人工复核",signature:"签署"}
const scopes:Values={all:"全部证据",database:"数据库",messages:"当前消息",entities:"解析实体",text:"正文",
  media:"媒体识读",attachments:"附件",history:"历史版本",residual:"残留",files:"文件"}
const modes:Values={literal:"检索词",exact:"精确字段值",msg_id:"消息 ID",user_id:"用户 ID",amount:"金额（元）",phone:"电话",hash:"摘要"}
const active=(job?:Job)=>job&&["RUNNING","QUEUED"].includes(job.state)

export class Inquiry {
  private qid=""
  private id=""
  private error=""
  private expanded=false
  private section="candidates"
  private jobs:Job[]=[]
  private after:number|null=null
  private request?:AbortController
  private page?:Decoded<Replies["investigation.get"]>
  private check?:Replies["investigation.verify"]
  private starts=[0]
  constructor(private app:Desk){}
  cancel(){this.request?.abort();this.request=undefined}
  select(qid:string,id=""){
    this.cancel()
    this.qid=qid
    this.id=id
    this.jobs=[]
    this.expanded=!!id
    this.reset()
  }
  private reset(section="candidates"){
    this.page=undefined
    this.error=""
    this.check=undefined
    this.starts=[0]
    this.section=section
  }
  private async run(fn:(signal:AbortSignal)=>Promise<void>){
    this.cancel()
    const request=this.request=new AbortController()
    try{await fn(request.signal)}
    catch(e){if(!request.signal.aborted)this.error=message(e)}
    finally{
      if(this.request===request){
        this.request=undefined
        this.app.paint()
      }
    }
  }
  private async load(signal:AbortSignal,list=true,append=false){
    const api=this.app.api
    if(list){
      const found=await api.get("investigation.list",{qid:this.qid,cursor:append?this.after??0:0},signal)
      signal.throwIfAborted()
      this.jobs=append?[...this.jobs,...found.items]:found.items
      this.after=found.next
      this.id||=this.jobs[0]?.id??""
    }
    if(!this.id)return
    const data=await readPage(signal,cursor=>api.get("investigation.get",{id:this.id,cursor,section:this.section},signal),
      undefined,6,this.starts.at(-1))
    signal.throwIfAborted()
    if(data.stale)this.check=undefined
    this.page=data
    if(active(data.job))this.app.schedule("events")
  }
  async refresh(reason:string){
    if(this.qid!==this.app.qid)this.select(this.app.qid)
    if(!this.expanded||this.request||!this.qid)return
    if(reason==="events"&&this.page?.stale)return
    await this.run(signal=>this.load(signal,reason!=="events"||!this.id))
  }
  private row(r:Dict,index:number){
    const p=this.page,job=p?.job
    if(this.section!=="candidates"){
      const title=this.section==="signature"?"签署 · "+r.reviewer+" · "+r.value:
        r.relative??r.question??r.value??(r.source as Dict|undefined)?.relative??sections[this.section]
      return h`<details class="mobile-detail inquiry-detail" data-state="inq-${this.id}-${this.section}-${this.starts.at(-1)}-${index}">
        <summary>${String(title)} ${r.state&&stateBadge(String(r.state))} ${r.source_files&&badge(r.source_files+" 份文件")}</summary>
        ${r.suggestion&&h`<p>${r.suggestion}</p>`}
        ${r.uri&&button("inquiry-locate","查看来源","target",String(index),"small")}
        <pre class="readout">${pretty(r)}</pre></details>`
    }
    const check=this.check?.digest===r.digest?this.check:undefined
    const valid=p?.verified&&!p.stale&&p.task_state==="REVIEW"&&!job?.answer_id
    const reviewed=!job?.review_id||p?.review_state==="RESOLVED"
    return h`<article class="finding inquiry-candidate">
      <header><strong>${r.value}</strong>${badge(r.verification==="CALCULATED"?"已计算":"待回读")}</header>
      <p>${r.relative} ${r.table} ${r.line!=null?" · 第 "+r.line+" 行":""}</p>
      <div class="row wrap-row">
        ${button("inquiry-locate","原始位置","target",String(index),"small subtle")}
        ${valid&&button("inquiry-check","回读并复算","shield",String(index),"small tinted")}
      </div>
      <details class="mobile-detail" data-state="inq-ref-${r.digest}"><summary>证据引用与摘要</summary><pre class="readout">${pretty(r)}</pre></details>
      ${check&&h`<p class="notice ${check.signable?"":"warn"}">${check.signable?"复算与来源核验通过，请确认其符合题意。":check.issues.join(" · ")}</p>`}
      ${check?.signable&&valid&&reviewed&&h`<form class="stack-sm" data-form="inquiry-sign" data-id="${index}" data-keep="sign-${r.digest}">
        <div class="form-grid">
          ${field("复核人","reviewer","","姓名或署名",h`required`)}
          ${field("取舍理由","reason","","说明范围与冲突判断",h`required`)}
        </div>
        <div class="row">${submit("人工签署并提交","check","small primary")}<small>登记署名与证据摘要</small></div>
      </form>`}
    </article>`
  }
  render(q:Question,draft:Values){
    const show=this.expanded&&q.qid===this.qid
    const p=show?this.page:undefined,job=p?.job
    const recent=job??this.app.jobs.find(j=>j.origin==="investigation"&&j.qid===q.qid)
    return h`<section class="question-inquiry">
      <div class="row wrap-row">${button("inquiry-toggle",show?"收起调查":"调查与复核",show?"up":"search","","small tinted")}
        ${recent&&h`${stateBadge(recent.state)}<small>${recent.done} / ${recent.files} 份 · ${recent.candidates??0} 个候选</small>`}
        <span class="spacer"></span>${button("inquiry-text","文字协查","mail","","small subtle")}</div>
      ${show&&h`<div class="stack-sm">
        <form class="stack-sm" data-form="inquiry-start" data-keep="investigate-${q.qid}">
          <small>按题干选择本地查询和复算方法。可补充来源、字段或范围。所有候选留待人工核对。</small>
          <div class="row wrap-row">
            <select class="fit" aria-label="调查模式" name="mode">${options(modes,"literal")}</select>
            <input name="query" placeholder="原文、编号，或按题干识别" aria-label="调查条件">
            ${submit("开始调查","search","small primary")}</div>
          <details class="fold" data-state="inq-options-${q.qid}"><summary>限定来源与查询范围</summary>
            <div class="form-grid">
              ${field("检材 URI","uri",draft.uri??"","留空按题干筛选或查全案")}
              <label>证据层<select name="scope">${options(scopes,"all")}</select></label>
              ${field("原始字段名","field","","可按字段读取全部值")}
              ${field("数据库表名","table",draft.table??"","选填")}
              ${field("起始时间","since","","Unix 或含时区")}
              ${field("截止时间","until","","包含端点")}
              ${field("时间字段","time_field","","选填")}
              ${field("关联协作任务编号","task_id","","选填")}
              ${["ledger","finance"].includes(String(q.rule.kind))&&field("核算凭证","proof",draft.proof??"","从账本或收支面板取回")}
            </div></details>
        </form>
        ${this.error&&h`<p class="notice warn" role="alert">${this.error}</p>`}
        ${this.jobs.length>0&&h`<div class="row wrap-row"><select class="fit" name="job" aria-label="调查记录" data-change="inquiry-select">
          ${this.jobs.map(j=>option(j.id,j.created+" · "+j.id,this.id))}</select>
          ${this.after!=null&&button("inquiry-more","更多记录","down","","small")}
          ${button("inquiry-reload","刷新","refresh","","small")}</div>`}
        ${p&&job&&h`<div class="row wrap-row inquiry-status">
          ${stateBadge(p.task_state)}<small>${job.hits??0} 项命中 · ${job.warnings} 份有缺口</small>
          ${active(job)&&h`${button("inquiry-pause","暂停","pause","","small") }${button("inquiry-cancel","取消作业","stop","","small")}`}
          ${!p.stale&&["FAILED","PAUSED","CANCELLED"].includes(job.state)&&button("inquiry-resume","继续作业","play","","small")}
          ${job.review_id&&button("human-inbox",p.review_state==="RESOLVED"?"查看回复":"处理协查","mail",job.review_id,"small")}
          ${!p.stale&&job.verified&&!job.answer_id&&p.review_state!=="WAITING_HUMAN"&&button("inquiry-review","申请复核","eye","","small")}
        </div>
        ${p.stale&&h`<p class="notice warn">旧调查 · ${p.stale_reason}</p>`}
        ${(job.error||job.review_issue)&&h`<p class="notice warn">${job.error||job.review_issue}</p>`}
        ${p.notes.map(text=>h`<small>${text}</small>`)}
        <div class="row wrap-row">${Object.entries(sections).map(([k,title])=>button("inquiry-section",title,"",k,"small "+(k===this.section?"tinted":"subtle")))}</div>
        <div class="inquiry-results" data-scroll="iq-${job.id}-${this.section}-${this.starts.at(-1)}">
          ${p.items.map((r,i)=>this.row(r,i))}
          ${!p.items.length&&h`<p>${sections[this.section]} 暂无记录</p>`}
        </div>
        <div class="row">${this.starts.length>1&&button("inquiry-prev","上一页","back","","small")}
          ${p.next!=null&&button("inquiry-next","下一页","arrow","","small")}</div>`}
      </div>`}
    </section>`
  }
  async act(name:string,id:string,v:Values){
    const a=name.slice(8),app=this.app,api=app.api
    if(this.qid!==app.qid)this.select(app.qid)
    if(a==="toggle"){
      this.expanded=!this.expanded
      if(!this.expanded){this.cancel();app.paint();return}
    }
    if(a==="text"){await app.work.askText(this.qid);return}
    const row=this.page?.items[Number(id)]
    if(a==="locate"&&row?.uri){
      const ref=row.evidence as Dict|undefined
      if(ref?.kind==="media"||row.media_id)return app.jump({uri:String(row.uri),view:"media",mediaId:String(ref?.id??row.media_id),mediaVersion:Number(ref?.version??row.version)})
      const loc=(row.locator??{}) as Dict
      const table=(row.table??loc.table) as string|undefined
      return app.jump({uri:String(row.uri),table,commit:(ref?.commit??row.commit) as number|undefined,
        line:(row.line??loc.line) as number|undefined,offset:(row.offset??loc.offset) as number|undefined,
        view:table?"sqlite":row.offset!=null?"hex":undefined})
    }
    await this.run(async signal=>{
      this.error=""
      if(a==="start"){
        const options=Object.fromEntries(Object.entries(v).filter(([k,value])=>value&&!(k==="scope"&&value==="all")))
        const job=await api.get("investigation.start",{qid:this.qid,...options},signal)
        signal.throwIfAborted()
        this.id=job.id
        this.reset()
      }else if(a==="select"){this.id=id;this.reset()}
      else if(a==="section")this.reset(id)
      else if(a==="next"&&this.page?.next!=null)this.starts.push(this.page.next)
      else if(a==="prev"&&this.starts.length>1)this.starts.pop()
      else if(a==="check"||a==="sign"){
        const ref={id:this.id,candidate:Number(row?.index),digest:String(row?.digest)}
        if(a==="check"){
          const check=await api.get("investigation.verify",ref,signal)
          signal.throwIfAborted()
          this.check=check
          return
        }
        if(!this.check?.signable||ref.digest!==this.check.digest)throw new Error("请先回读所选候选")
        await api.get("investigation.sign",{...ref,reviewer:v.reviewer,reason:v.reason},signal)
        signal.throwIfAborted()
        this.reset("signature")
        app.questionsPage.drafts.delete(this.qid)
        app.questionsPage.checks.delete(this.qid)
        toast(this.qid+" 已签署")
        await app.load()
      }else if(a==="review"){
        const card=await api.get("investigation.review",{id:this.id},signal)
        signal.throwIfAborted()
        await app.load()
        signal.throwIfAborted()
        return app.action("human-inbox",card.id,{},document.body)
      }else if(a==="pause"||a==="cancel"||a==="resume"){
        await api.get(a==="pause"?"job.pause":a==="cancel"?"job.cancel":"job.resume",{id:this.id},signal)
      }
      signal.throwIfAborted()
      await this.load(signal,["start","toggle","more","reload"].includes(a),a==="more")
    })
  }
}
