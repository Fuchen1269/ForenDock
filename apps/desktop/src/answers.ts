
import {Inquiry} from "./inquiry.js"
import type {Desk,Panel,Ref,Values} from "./desk.js"
import type {Answer,Dict,Gate,Question} from "./api.js"
import {h,heading,button,ib,icon,empty,options,option,submit,field,trackName,modal,closeModal,
  pretty,fileOpts,stateBadge,badge,time,toast,object} from "./ui.js"
import {progress} from "./projects.js"

const calculations:Record<string,string>={
  text:"格式校验",beijing:"UTC → 北京时间",duration:"时间差 · 秒",ledger:"约定与流水核对",finance:"收支核算",money:"金额精度",
  sha256:"SHA-256",md5:"MD5",sha1:"SHA-1",sha512:"SHA-512",crc32:"CRC32",crc64:"CRC64"
}
const needsReview=(q:Question)=>q.state==="STALE"||!!q.stale_reason

function answerLocation(v:Values){
  const offset=v.offset?Number(v.offset):undefined
  const line=v.line?Number(v.line):undefined
  if(offset!==undefined&&(!Number.isSafeInteger(offset)||offset<0))throw new Error("请填写从 0 开始的整数字节偏移")
  if(line!==undefined&&(!Number.isSafeInteger(line)||line<1))throw new Error("请填写从 1 开始的整数行号")
  return {offset,line,table:v.table||undefined}
}

function openEvidence(app:Desk,uri:string,where:Dict){
  const kind=app.node(uri)?.kind
  if(where.table&&kind&&kind!=="sqlite")throw new Error("只有 SQLite 文件能指定数据表")
  const view=where.table||(kind==="sqlite"&&where.line)?"sqlite":
    where.line?"text":where.offset?"hex":undefined
  return app.jump({...where,uri,view})
}

export class QuestionsPage implements Panel {
  app:Desk
  filter=""
  drafts=new Map<string,Values>()
  checks=new Map<string,Gate>()
  readonly inquiry:Inquiry
  constructor(app:Desk){this.app=app;this.inquiry=new Inquiry(app)}
  async refresh(reason:string){await this.inquiry.refresh(reason)}
  current(q:Question):Values {
    if(this.drafts.has(q.qid))return this.drafts.get(q.qid)!
    const n=this.app.files.find(n=>q.text.includes(n.name))
    const calc=this.app.calculation
    const kind=String(q.rule.kind||"text")
    return {uri:n?.uri||"",value:q.value||"",command:kind!=="text"?calculations[kind]:"",offset:"",line:"",table:"",
      proof:kind==="finance"&&calc?.uri===n?.uri?calc?.result.proof||"":"",input:String(q.rule.input??""),
      end:String(q.rule.end??""),rule:"{}",entity:"",evidence:""}
  }
  capture(form:HTMLFormElement) {
    const qid=form.dataset.id!
    const values=Object.fromEntries(new FormData(form).entries()) as Values
    const current=this.app.question
    const prev=current?.qid===qid?this.current(current):this.drafts.get(qid)
    if(prev?.uri && values.uri!==prev.uri) {
      for(const field of ["entity","table","line","offset","proof","evidence"]){
        const input=form.elements.namedItem(field)
        if(input instanceof HTMLInputElement||input instanceof HTMLTextAreaElement)values[field]=input.value=""
      }
    }
    this.drafts.set(qid,values)
    this.checks.delete(qid)
    form.querySelector(".gate-state")?.remove()
  }
  bind(ref:Ref,value?:string){
    this.filter=""
    const d=this.app
    const q=d.question
    if(!q)return
    const prior=this.current(q)
    const receipt=d.calculation?.uri===ref.uri ? d.calculation.result : undefined
    const money=q.rule.kind==="finance"&&receipt
    const next:Values={...prior,uri:ref.uri,command:ref.text,entity:ref.entity||"",offset:String(ref.offset??""),
      evidence:ref.evidence?JSON.stringify(ref.evidence):"",line:String(ref.line??""),table:ref.table||"",value:value??prior.value,proof:prior.uri===ref.uri?prior.proof:""}
    if(money) {
      next.proof=money.proof
      next.value=String(money[q.rule.field as "net"|"income"|"expense"||"net"])
    }
    if(q.rule.kind==="ledger")next.proof=ref.proof??""
    if(ref.clock&&q.rule.packet_time){
      next.input=String(q.rule.input??ref.clock.first)
      if(q.rule.packet_time==="bounds")next.end=String(q.rule.end??ref.clock.last)
    }
    this.drafts.set(q.qid,next)
    this.checks.delete(q.qid)
  }
  render(){
    const d=this.app
    const q=d.question
    const list=d.questions.filter(item=>!this.filter||item.track===this.filter)
    return h`<div class="wrap">
      ${heading("赛题看板","逐题绑定检材和方法，提交前按题干规则复核。",h`${button("question-import","导入赛题","plus")}${button("export","导出答案","export","","primary")}`)}
      <div class="answer-grid">
        <div class="panel question-list">
          <div class="padded stack-sm"><header><h2>答题进度</h2><b>${d.submitted} / ${d.questions.length}</b></header>
          ${progress(100*d.submitted/Math.max(1,d.questions.length))}
          <select aria-label="筛选赛道" data-change="question-filter">${option("","全部赛道",this.filter)}${options(trackName,this.filter)}</select></div>
          <div class="question-items" data-scroll="q-list">
          ${list.length?list.map(t=>h`<button data-act="q-select" data-id="${t.qid}" class="q-row ${d.qid===t.qid?"on":""}">
            <div class="row"><strong>${t.qid}</strong><span>${trackName[t.track]}</span><span class="spacer"></span>${stateBadge(t.state)}</div>
            <p>${t.text}</p>
          </button>`):empty("暂无赛题",button("question-import","导入赛题","plus","","small"),"questions")}
          </div>
        </div>
        <div class="panel answer-detail padded">${q&&list.includes(q)?this.card(q):empty("选择一道赛题","可一次导入多道题，或从项目中心加载演示案件。","questions")}</div>
      </div></div>`
  }
  card(q:Question){
    const d=this.app, draft=this.current(q)
    const kind=String(q.rule.kind||"text")
    const gate=this.checks.get(q.qid)
    const stale=needsReview(q)
    return h`<header><div class="row">${badge(q.qid,"blue")}${badge(trackName[q.track])}${stateBadge(q.state)}</div>
      ${button("track","查看专项证据","go",q.track,"small subtle")}</header>
      <h2 class="question-text">${q.text}</h2>
      <div class="row wrap-row">${badge(calculations[kind]??kind,"green")}
        ${q.rule.precision!==undefined&&badge("小数 "+q.rule.precision+" 位","blue")}
        ${q.rule.length!==undefined&&badge("偏移 "+q.rule.start+" · 长度 "+q.rule.length)}
        ${q.rule.table&&badge(q.rule.table+(q.rule.status?" · "+q.rule.status:""),"blue")}
        ${q.rule.packet_time&&badge(q.rule.packet_time==="first"?"首包时钟":"按包序计算","blue")}
        ${q.rule.pattern&&h`<code>${q.rule.pattern}</code>`}</div>
      ${q.state==="WAITING_HUMAN"&&h`<p class="notice warn">本题正在等待人工协查。${button("human-inbox","前往协查","eye","","small")}</p>`}
      ${stale&&h`<p class="notice warn" role="status">${icon("warn")}${q.stale_reason||"上游证据或移动裁决已变更"}，历史提交已保留，请复核后重新提交。</p>`}
      ${this.inquiry.render(q,draft)}
      <form class="stack" data-form="answer-submit" data-draft="true" data-id="${q.qid}">
        <input type="hidden" name="entity" value="${draft.entity}">
        <label>证据文件<div class="row"><select name="uri" id="answer-source">${option("","选择本案检材或派生件",draft.uri)}${fileOpts(d.files,draft.uri)}</select>
          <button type="submit" data-submit="q-open" class="ib" title="打开所选证据">${icon("open")}</button></div></label>
        <div class="form-grid three">
          ${field("字节偏移","offset",draft.offset,"从 0 开始",h`type="number" min="0"`)}
          ${field("行号","line",draft.line,"从 1 开始",h`type="number" min="1"`)}
          ${field("数据表","table",draft.table,"选填")}
        </div>
        ${field("解析器或复核方法","command",draft.command,"例如  EXIF · GPSInfo / 原图人工识读")}
        ${["beijing","duration"].includes(kind)&&h`<div class="form-grid">
          ${field(kind==="beijing"?"原始时间 · UTC":"起始时间","input",draft.input,"ISO 或 Unix 秒",h`${q.rule.input!==undefined&&"readonly"}`)}
          ${kind==="duration"&&field("结束时间","end",draft.end,"ISO 或 Unix 秒",h`${q.rule.end!==undefined&&"readonly"}`)}
        </div>`}
        ${kind==="ledger"&&h`<div class="row end">
          <label class="grow">结算凭证编号<input name="proof" value="${draft.proof}" placeholder="从来源账本关联"></label>
          <button type="submit" data-submit="q-settle" class="btn">${icon("db")}前往账本</button></div>`}
        ${kind==="finance"&&h`<div class="row end"><label class="grow">资金凭证编号<input name="proof" value="${draft.proof}" placeholder="从资金核算面板关联"></label>
          <button type="submit" data-submit="q-money" class="btn">${icon("db")}前往核算</button></div>`}
        <details class="fold" data-state="q-proof-${q.qid}" ${draft.evidence&&h`open`}>
          <summary>${draft.evidence?"已绑定来源字段 · 提交时逐值核对":"按字段核对答案"}</summary>
          <label>引用坐标<textarea class="mono" name="evidence" rows="2"
            placeholder='{"kind":"cell","column":"body"}'>${draft.evidence}</textarea></label>
          <small>可引用文本行、表格列、实体属性、移动观察或已复核的媒体文字。留空时，手工结论只核对文件和位置。</small>
        </details>
        <details class="fold" data-state="q-advanced-${q.qid}"><summary>补充门禁规则</summary>
          <label>JSON 参数，已锁定的题干要求不能被改写<textarea class="mono" name="rule" rows="2">${draft.rule||"{}"}</textarea></label></details>
        <label>机评答案<input id="answer-value" autocomplete="off" name="value" value="${draft.value}" placeholder="原样提交，注意大小写和小数位"></label>
        ${gate&&h`<div class="gate-state notice ${gate.accepted&&!stale?"":"warn"}">${icon(gate.accepted&&!stale?"check":"warn")}
          ${gate.accepted?(stale?"格式检查通过，证据变更仍需复核。":gate.verification==="SOURCE_MATCH"?"门禁通过，与引用字段相符，请复核题意。":
            gate.verification==="REVIEW_MATCH"?"与该版本的人工复核文字相符，请核对原图或录音。":
            gate.verification==="FORMAT_ONLY"?"门禁通过，仅完成格式检查。":"门禁通过，仍需确认题意与证据对应。"):gate.issues.join(" · ")}
          ${gate.job&&button("watch-job","查看进度","process",gate.job,"small")}
          ${!gate.accepted&&gate.expected!==null&&h`<b>复算值 ${gate.expected}</b>`}</div>`}
        <div class="row wrap-row">
          ${kind!=="text"&&h`<button type="submit" class="btn" data-submit="q-fill">${icon("refresh")}复算并填入</button>`}
          ${kind==="text"&&button("q-vision","图片协查","eye","","small")}
          <span class="spacer"></span>
          <button type="submit" class="btn" data-submit="q-verify">${icon("shield")}检查格式</button>
          ${submit(q.answer_id?"提交新版本":"校验并提交","check")}
        </div>
      </form>`
  }
  async act(action:string,id:string,v:Values){
    const d=this.app
    if(action.startsWith("inquiry-"))return this.inquiry.act(action,id,v)
    if(action==="question-import"){
      modal("导入赛题",h`<form data-form="q-import" class="stack">
        <label>默认赛道<select name="track">${option("","根据题干判断")}${options(trackName)}</select></label>
        <label>每行一道题<textarea name="text" rows="8" required autofocus placeholder="Q9 [computer] disk.raw 的 SHA-256 后 8 位，小写&#10;Q10 [手机] 应用版本号，正则=[0-9.]+"></textarea></label>
        <p class="note">每批最多 64 道题。未指定编号会自动分配。支持正则、哈希范围、秒差、金额精度与北京时间。</p>
        <footer>${submit("确认导入","plus")}</footer></form>`)
      return
    }
    if(action==="q-import"){
      const reply=await d.api.call("questions.import",{text:v.text,track:v.track||undefined})
      const added=reply.data.added as string[]
      if(added?.length)d.qid=added[0]
      this.filter="";closeModal();toast(reply.summary);await d.reload();return
    }
    if(action==="question-filter"){this.filter=id;d.qid=d.questions.find(q=>!id||q.track===id)?.qid||"";d.paint();return}
    if(action==="q-select"){this.inquiry.select(id);d.qid=id;d.paint();return}
    if(action==="q-vision"){d.work.tab="human";await d.go("bench");await d.work.ask(d.qid);return}
    if(action==="q-settle"){
      d.work.mobile.prepareSettlement(v.uri)
      d.work.tab="mobile"
      await d.go("bench")
      return
    }
    if(action==="q-open"||action==="q-money"){
      if(!v.uri)throw new Error("请先选择证据文件")
      if(action==="q-open"){
        const proof=v.evidence?object(v.evidence):{}
        if(proof.kind==="media"&&typeof proof.id==="string")return d.jump({uri:v.uri,view:"media",mediaId:proof.id,mediaVersion:Number(proof.version)})
        return openEvidence(d,v.uri,{...answerLocation(v),commit:proof.commit})
      }
      if(d.node(v.uri)?.kind!=="sqlite") throw new Error("请选择流水数据库")
      await d.jump({uri:v.uri,view:"sqlite",table:v.table||undefined})
      if(d.page!=="bench"||d.work.tab!=="sql"||d.work.db.uri!==v.uri)return
      d.work.db.view="money";d.paint()
      return
    }
    const q=d.questions.find(q=>q.qid===id)
    if(!q)return
    this.drafts.set(id,v)
    const rule:Dict=object(v.rule)
    for(const key of ["input","end","proof"])if(v[key])rule[key]=v[key]
    const value=v.value,uri=v.uri
    const evidence=v.evidence?.trim()?object(v.evidence):undefined
    const binding={entity:v.entity||undefined,evidence,...answerLocation(v)}
    if(action==="q-fill"||action==="q-verify"){
      const gate=await d.api.get("answer.verify",{qid:id,value,rule:{...rule,uri:uri||undefined},...binding})
      if(action==="q-fill"&&gate.expected!==null){
        v.value=gate.expected
        this.checks.set(id,await d.api.get("answer.verify",{qid:id,value:v.value,rule:{...rule,uri:uri||undefined},...binding}))
      }else this.checks.set(id,gate)
      d.paint();return
    }
    if(!uri||!v.command.trim())throw new Error("提交前请选择证据并填写复核方法")
    const out=await d.api.get("answer.submit",{qid:id,value,uri,rule,command:v.command,...binding})
    if("issues" in out){this.checks.set(id,out);d.paint();return}
    this.checks.set(id,{accepted:true,issues:[],expected:value,kind:String(q.rule.kind||"text"),verification:out.verification?.level})
    toast(id+" 已记录，证据链已更新");await d.reload()
  }
}

export class Evidence implements Panel {
  app:Desk
  items:Answer[]=[]
  text=""
  next:number|null=null
  mode="preview"
  revision=0
  constructor(app:Desk){this.app=app}
  async refresh() {
    const rev=++this.revision
    const [answers,wp]=await Promise.all([this.app.api.page("answer.list",{current:true},Infinity),
      this.app.api.get("report.preview",{})])
    if(rev!==this.revision)return
    this.items=answers.items
    this.text=wp.text
    this.next=wp.next
    await this.more(24000)
  }
  async more(count:number){
    const end=this.text.length+count
    const rev=this.revision
    while(this.next!==null&&this.text.length<end){
      const cursor=this.next
      const wp=await this.app.api.get("report.preview",{cursor})
      if(rev!==this.revision||cursor!==this.next)return
      this.text+=wp.text
      this.next=wp.next
    }
  }
  render(){
    const d=this.app
    const latest=new Set(d.questions.map(q=>q.answer_id))
    const stale=new Set(d.questions.filter(needsReview).map(q=>q.answer_id))
    const entries=this.items.filter(a=>latest.has(a.id))
    return h`<div class="wrap">
      ${heading("证据链与解题记录","按答题版本追溯证据，导出前再次核验文件身份。",h`
        ${button("export","答案 CSV","export","csv")}${button("export","答案 JSON","","json")}${button("export","答案 TXT","","txt")}${button("export","导出 Markdown","export","md","primary")}`)}
      <div class="chain-grid">
        <div class="panel"><header class="section-head"><h2>证据关联</h2>${badge(d.submitted+" / "+d.questions.length+" 题","green")}</header>
        <div class="chain-list" data-scroll="chain">
          ${entries.length?entries.map(a=>h`<article class="chain"><header><h3>${a.qid} · ${a.value}</h3>${ib("goto-question","查看题目","go",a.qid)}</header>
            <small>${time(a.ts)} · ${a.command}</small>
            ${a.verification&&h`<small>${a.verification.label}</small>`}
            <div class="lineage">
              ${this.origin(a.source,a.source_sha256,"原始检材")}
              ${a.source!==a.uri&&this.origin(a.uri,a.sha256,"派生证据")}
              ${a.related?.map(link=>this.origin(link.uri,link.sha256,link.role))}
              <div>${stale.has(a.id)?stateBadge("STALE"):h`<b>机评门禁通过</b>`}<code>${Object.entries(a.location).map(([k,v])=>k+" "+v).join(" · ")}</code></div>
            </div>
            <div class="row">${button("chain-locate","查看位置","target",a.id,"subtle small")}${a.verification&&button("chain-proof","核验回执","evidence",a.id,"subtle small")}${button("chain-history","提交版本","clock",a.qid,"subtle small")}</div>
          </article>`):empty("等待首个提交",button("nav","前往答题","questions","questions","small"),"evidence")}
        </div></div>
        <div class="panel writeup">
          <header class="section-head"><div class="tabs">
          ${[["preview","WP 预览"],["source","Markdown 源文"]].map(([key,label])=>h`<button data-act="wp-mode" data-id="${key}" class="${key===this.mode?"active":""}">${label}</button>`)}
          </div>${ib("refresh","刷新预览","refresh")}</header>
          <article data-scroll="wp" class="paper">${this.mode==="source"?h`<pre>${this.text}</pre>`:this.text.split("\n").map(s=>
            s.startsWith("# ")?h`<h1>${s.slice(2)}</h1>`:
            s.startsWith("## ")?h`<h2>${s.slice(3)}</h2>`:
            s.startsWith("    ")?h`<pre>${s.slice(4)}</pre>`:
            s==="**门禁通过**"?badge("门禁通过","green"):
            s&&h`<p>${s.replace(/\\([\\*_\x60\[\]()#!<>|~&])/g,"$1")}</p>`)}
            ${this.next!==null&&button("wp-next","继续读取","down","","full")}
          </article>
        </div>
      </div></div>`
  }
  origin(uri:string,sha:string,label:string){
    return h`<div><small>${label}</small><button class="filelink" data-act="open-file" data-id="${uri}">${this.app.name(uri)}</button>
      <div class="pathline row"><code title="${sha}">${sha}</code>${ib("copy","复制 SHA-256","copy",sha)}</div></div>`
  }
  async act(a:string,id:string,_values:Values,el:HTMLElement){
    if(a==="chain-locate"){
      const item=this.items.find(x=>x.id===id)
      if(item?.verification?.media)return this.app.jump({uri:item.uri,view:"media",mediaId:item.verification.media.id,mediaVersion:item.verification.media.version})
      if(item)await openEvidence(this.app,item.uri,{...item.location,commit:item.verification?.commit})
      return
    }
    if(a==="chain-proof"){
      const cursor=Number(el.dataset.cursor||0)
      const data=await this.app.api.get("answer.evidence",{id,cursor})
      modal("来源核验回执",h`<div class="stack"><div class="row">
        ${badge(data.state,data.state==="CURRENT"?"green":"amber")}<span>${data.reason}</span>
        <span class="spacer"></span><small>${cursor+1}–${data.next??data.total} / ${data.total}</small>
        ${cursor>0&&button("chain-proof","回到开头","back",id,"small")}
        ${data.next!==null&&h`<button class="btn small" data-act="chain-proof" data-id="${id}" data-cursor="${data.next}">下一段</button>`}
      </div><pre class="readout">${data.text}</pre></div>`,true)
      return
    }
    if(a==="chain-history"){
      const cursor=Number(el.dataset.cursor||0)
      const data=await this.app.api.page("answer.list",{qid:id,cursor},16)
      modal(id+" · 历次提交",h`<div class="stack">
        <div class="row"><span>最近第 ${cursor+1} 至 ${cursor+data.items.length} 次提交</span>
          ${cursor>0&&button("chain-history","返回最新","refresh",id,"small")}
          ${data.next!==null&&h`<button class="btn small" data-act="chain-history" data-id="${id}" data-cursor="${data.next}">更早版本</button>`}
        </div>
        ${data.items.map(item=>h`<pre class="readout">${pretty(item)}</pre>`)}
      </div>`,true)
      return
    }
    if(a==="wp-mode")this.mode=id
    if(a==="wp-next")await this.more(24000)
    this.app.paint()
  }
}
