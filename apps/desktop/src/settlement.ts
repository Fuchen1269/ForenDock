import type {Dict,Replies} from "./api.js"
import type {Desk,Values} from "./desk.js"
import {readPage,type Decoded} from "./mobile.js"
import {badge,button,field,h,ib,icon,object,options,pretty,submit} from "./ui.js"

const titles:Values={outstanding:"尚欠",agreed:"约定",paid:"确认付款",refund:"退款",reversal:"未重复计入的冲正",net_paid:"实付净额"}
const units:Values={cents:"分",yuan:"元",wan:"万元"}
const groups:Values={rows:"逐笔核对",included:"已计入",excluded:"已排除",pending_review:"待复核",receipt:"凭证与规则"}
const defaults={field:"outstanding",unit:"yuan",currency:"CNY"}

export class SettlementPane {
  private values:Values=defaults
  private revision=0
  private section="rows"
  private proof?:Replies["ledger.certify"]
  private page?:Decoded<Replies["ledger.inspect"]>
  private starts=[0]
  constructor(private app:Desk){}

  prepare(uri:string){
    const rule=this.app.question?.rule??{}
    this.values={...defaults,uri}
    for(const k of ["field","unit","currency","project","account","table"]){
      if(typeof rule[k]==="string")this.values[k]=rule[k]
    }
    this.revision++
    this.proof=this.page=undefined
  }

  render(){
    const v=this.values,d=this.proof,p=this.page
    const questions=this.app.questions.filter(q=>q.rule.kind==="ledger"&&q.rule.field===d?.field)
    return h`<section class="stack-sm settlement">
      <form class="stack-sm mobile-mapping" data-form="mobile-settle-run" data-keep="settlement-${this.revision}">
        <h3>${icon("evidence")} 来源账本</h3>
        <small>从付款方核对约定、付款与退回流水。凭证绑定选取的全部来源。带正负号的收支净额可在 SQLite 面板核算。</small>
        <label>主要来源<input id="settlement-uri" name="uri" value="${v.uri}" list="settlement-files" placeholder="选择或粘贴已登记的 vfs:// 指针" required></label>
        <datalist id="settlement-files">${this.app.files.map(f=>h`<option value="${f.uri}">${f.relative}</option>`)}</datalist>
        <div class="form-grid">
          <label>所问金额<select name="field">${options(titles,v.field)}</select></label>
          <label>输出单位<select name="unit">${options(units,v.unit)}</select></label>
          ${field("币种","currency",v.currency,"CNY",h`required`)}
          ${field("项目","project",v.project??"","多项目时指定")}
        </div>
        <details class="fold" data-state="settlement-filter"><summary>补充来源、账号、表和列映射</summary>
          <label>其他来源 · 每行一个 vfs:// 指针<textarea name="more" rows="2">${v.more}</textarea></label>
          <div class="form-grid">
            ${field("付款账号","account",v.account??"","留空涵盖所有账号")}
            ${field("SQLite 普通表","table",v.table??"","静态报告可留空")}
          </div>
          <label>字段对应的原始列名 · JSON 对象<textarea name="mapping" rows="2" placeholder='{"amount":"金额","kind":"交易类型"}'>${v.mapping}</textarea></label>
          <small>kind 选取 agreement、payment、refund、reversal 或 voucher。提供 project、currency、unit、amount。流水需有 channel、account、tx_id、status、direction、source_kind。截图不能独立证明付款。</small>
        </details>
        <label>范围与核算依据<input id="settlement-reason" name="reason" required value="${v.reason}" placeholder="记录如何核对账本、币种和交易方向"></label>
        <div class="row">${submit("按原始行复算","db","small primary")}</div>
      </form>
      ${d&&h`<article class="finding settlement-proof">
        <header>${badge(d.status==="computed"?"已复算":"待补证",d.status==="computed"?"green":"amber")}
        <strong>${titles[d.field]} ${d.amount??"—"} ${units[d.unit??v.unit]} · ${d.currency??v.currency}</strong>
        ${ib("copy","复制核算凭证编号","copy",d.proof)}</header>
        <p>${d.project} · 已计入 ${d.counts.included} · 已排除 ${d.counts.excluded} · 待复核 ${d.counts.pending_review} · 问题 ${d.issues}</p>
        <small>${d.version} · ${d.proof}</small>
        ${d.status==="computed"&&h`<div class="row wrap-row">
          ${questions.map(q=>button("mobile-settle-bind","关联 "+q.qid+" 并复核","evidence",q.qid,"small tinted"))}
          ${!questions.length&&h`<small>当前没有同题型的赛题。</small>`}</div>`}
        <div class="row wrap-row">${Object.entries(groups).map(([k,title])=>button("mobile-settle-section",title,"",k,"small "+(this.section===k?"tinted":"subtle")))}</div>
        ${p?.items.map((row,i)=>this.row(row,i))}
        <div class="row">
          ${this.starts.length>1&&button("mobile-settle-prev","上一页","back","","small")}
          ${p?.next!=null&&button("mobile-settle-next","下一页","arrow","","small")}</div>
      </article>`}
    </section>`
  }

  private row(row:Dict,index:number){
    const receipt=this.section==="receipt"
    return h`<details class="mobile-detail settlement-row" data-state="settlement-${this.proof?.proof}-${row.index??"receipt"}">
      <summary>${receipt?"输入、去重键和公式":String(Number(row.index)+1)+" · "+groups[String(row.section)]+" · "+(row.kind??"类型未明")}
      ${row.exclusion_reason&&badge(String(row.exclusion_reason),"amber")}</summary>
      ${!receipt&&button("mobile-settle-jump","原始位置","target",String(index),"small")}
      <pre class="readout">${pretty(row)}</pre></details>`
  }

  async act(action:string,id:string,v:Values,signal:AbortSignal){
    const api=this.app.api
    if(action==="run"){
      this.values=v
      this.proof=this.page=undefined
      const uris=[v.uri,...(v.more||"").split("\n")].map(x=>x.trim()).filter(Boolean)
      const proof=await api.get("ledger.certify",{uris,field:v.field,unit:v.unit,project:v.project||undefined,
        currency:v.currency,account:v.account||undefined,reason:v.reason,table:v.table||undefined,
        mapping:v.mapping?.trim()?object(v.mapping):undefined},signal)
      signal.throwIfAborted()
      this.proof={...proof,uri:proof.uri??uris[0]}
      this.section=proof.status==="computed"?"rows":"receipt"
      this.starts=[0]
    }
    const d=this.proof
    if(!d)return
    if(action==="bind"&&d.amount!=null&&d.uri){
      await this.app.file(d.uri,signal)
      const checked=await api.get("answer.verify",{qid:id,uri:d.uri,rule:{proof:d.proof},value:d.amount},signal)
      signal.throwIfAborted()
      if(checked.expected==null)throw new Error(checked.issues.join(" · "))
      this.app.qid=id
      return this.app.bind({uri:d.uri,text:"ledger.certify · "+titles[d.field],proof:d.proof,candidate:checked.expected})
    }
    if(action==="jump"){
      const row=this.page?.items[Number(id)]
      if(!row)return
      const outer=row.location as Dict,loc=(outer.locator??outer) as Dict
      const table=loc.table as string|undefined
      return this.app.jump({uri:String(row.uri),table,line:(loc.line??loc.start_line) as number|undefined,
        commit:loc.commit as number|undefined,offset:loc.offset as number|undefined,
        view:table?"sqlite":loc.offset!=null?"hex":"text"})
    }
    if(action==="section"){this.section=id;this.starts=[0]}
    if(action==="next"&&this.page?.next!=null)this.starts.push(this.page.next)
    if(action==="prev"&&this.starts.length>1)this.starts.pop()
    this.page=undefined
    const page=await readPage(signal,cursor=>api.get("ledger.inspect",{proof:d.proof,section:this.section,cursor},signal),
      undefined,10,this.starts.at(-1))
    signal.throwIfAborted()
    this.page=page
  }
}
