import type {Desk,Values} from "./desk.js"
import type {Dict,OrderInfo,Replies} from "./api.js"
import {readPage,type Decoded} from "./mobile.js"
import {h,badge,button,empty,field,ib,message,pretty,submit,time,toast} from "./ui.js"

const states:Values={PREPARING:"正在准备",PREPARED:"仅准备",INVOKING:"正在执行",STARTED:"收到启动回执",
  ENDED:"已确认结束",REJECTED:"未采纳",MANAGED:"产物已纳管",COMPARABLE:"字段可比对",REVERTED:"已撤回",STALE:"来源已变化"}
const sections:Values={copies:"工作副本与清单",outputs:"输出",history:"进度",issues:"待核对",reports:"已关联报告"}
const roles:Values={raw:"原始输出",summary:"摘要",report:"报告",manifest:"清单",media:"附件",diagnostic:"诊断信息",companion:"伴随文件"}

export class OrderPanel {
  private request?:AbortController
  private id=""
  private after:number|null=null
  private items:OrderInfo[]=[]
  private page?:Decoded<Replies["tools.order"]>
  private error=""
  constructor(private app:Desk){}
  cancel(){this.request?.abort();this.request=undefined}
  select(id:string){this.cancel();this.id=id;this.page=undefined;this.error=""}
  private async run(handler:(signal:AbortSignal)=>Promise<void>){
    this.cancel()
    const job=this.request=new AbortController()
    try{
      this.error=""
      await handler(job.signal)
    }catch(e){if(!job.signal.aborted)this.error=message(e)}
    finally{
      if(this.request===job){
        this.request=undefined
        this.app.paint()
      }
    }
  }
  private async load(signal:AbortSignal,more=false,append=false){
    const api=this.app.api
    if(!append){
      const list=await api.get("tools.orders",{cursor:more?this.after??0:0},signal)
      signal.throwIfAborted()
      this.after=list.next
      this.items=more?[...this.items,...list.items]:list.items
      this.id||=this.items[0]?.id??""
    }
    if(!this.id)return
    const seal=this.page?.order.seal
    const page=await readPage(signal,cursor=>api.get("tools.order",{id:this.id,cursor},signal),
      append?this.page:undefined,12)
    signal.throwIfAborted()
    if(append&&seal!==page.order.seal)throw new Error("工单已更新，请重新核对")
    this.page=page
  }
  async refresh(){
    if(this.request)return
    await this.run(signal=>this.load(signal))
  }
  async act(a:string,id:string,v:Values){
    if(a==="lab-order-select")this.select(id)
    await this.run(async signal=>{
      if(a==="lab-order-end"){
        if(id!==this.id)throw new Error("请重新选择工单")
        await this.app.api.get("tools.finish",{id,reviewer:v.reviewer,reason:v.reason,product:v.product,
          build:v.build,outputs:v.outputs?.split("\n").map(x=>x.trim()).filter(Boolean),manifest:v.manifest?.trim()||undefined},signal)
        signal.throwIfAborted()
        toast("已记录人工结束说明")
      }
      await this.load(signal,a==="lab-order-more",a==="lab-order-next")
    })
  }
  render(){
    const page=this.page,doc=page?.order
    const details=page?.items.find(row=>row.section==="details")?.value as Dict|undefined
    const program=details?.product as Dict|undefined,source=details?.source as Dict|undefined
    const canFinish=doc&&doc.mode==="gui"&&["PREPARED","STARTED"].includes(doc.state)
    return h`<div class="lab-grid">
      <aside class="panel padded">
        <header><h2>投递记录</h2>${button("lab-order-reload","刷新","refresh","","small")}</header>
        <div class="node-list tool-pick" data-scroll="tool-orders">
          ${this.items.map(item=>h`<button class="${item.id===this.id?"on":""}" data-act="lab-order-select" data-id="${item.id}">
            <span class="grow">${item.tool}<br><small>${time(item.created)}</small></span>${badge(states[item.state]??item.state)}</button>`)}
        </div>
        ${this.after!=null&&button("lab-order-more","更多工单","down","","small")}
      </aside>
      <article class="panel padded stack-sm order-detail">
        ${this.error&&h`<p class="notice warn" role="alert">${this.error}</p>`}
        ${doc&&page?h`<header><h2>${program?.name||doc.tool}</h2>
          ${badge(states[doc.state]??doc.state,doc.partial?"amber":"blue")}</header>
          <div class="pathbox"><code>${doc.id}</code>${ib("copy","复制工单编号","copy",doc.id)}</div>
          <div class="row wrap-row">
            ${source?.uri&&button("open-file","投递原件","file",String(source.uri),"small")}
            <small>${doc.outputs} 份输出 · ${doc.issues} 项待核对</small>
          </div>
          ${doc.reason&&h`<p class="notice warn">${doc.reason}</p>`}
          ${canFinish&&h`<details class="mobile-detail" data-state="end-${doc.id}"><summary>登记分析结束与产物</summary>
            <form class="stack" data-form="lab-order-end" data-id="${doc.id}" data-keep="end-${doc.id}">
              <small>${doc.state==="PREPARED"?"本地仅准备了副本。请在外部工作结束后如实填写实际产品。":"本机启动回执无法证明分析已经结束。请核对产品和输出。"}
                先将回流文件登记至本案。交接清单应注明原件 SHA-256，在报告交接页用此工单号登记字段。</small>
              <div class="form-grid">${field("产品名","product",program?.name||"","实际产品",h`required`)}
              ${field("构建版本","build",program?.build||"","实际构建号",h`required`)}
              ${field("复核人","reviewer","","署名",h`required`)}${field("复核依据","reason","","确认结果或缺失原因",h`required`)}</div>
              ${field("报告交接清单 URI","manifest","","选填，自动核对清单中的成员")}
              <label>其他输出 URI<textarea rows="2" name="outputs" placeholder="一行一个，未提供时注明原因"></textarea></label>
              <div>${submit("确认结束并核对","check","small primary")}</div>
            </form></details>`}
          ${details&&h`<details class="mobile-detail"><summary>程序身份、输入与确认记录</summary><pre class="readout">${pretty(details)}</pre></details>`}
          ${page.items.filter(r=>r.section!=="details").map(r=>{
            const val=r.value as Dict,data=typeof val==="string"?val:val.relative||roles[String(val.role)]||states[String(val.state)]||val.uri
            return h`<details class="mobile-detail"><summary>${sections[r.section]} · ${data||r.section}</summary>
              ${val.uri&&button("open-file","定位文件","target",String(val.uri),"small")}
              <pre class="readout">${pretty(r.value)}</pre></details>`
          })}
          ${page.next!=null&&button("lab-order-next","更多记录","down","","small")}`:
          empty("暂无执行记录","生成独立副本或执行模板后，可在此核对工单。")}
      </article></div>`
  }
}
