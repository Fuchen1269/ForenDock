import type {Desk,Values} from "./desk.js"
import type {DeliveryInfo,Replies} from "./api.js"
import {readPage,type Decoded} from "./mobile.js"
import {h,button,ib,badge,modal,pretty,size,submit,time} from "./ui.js"

export class Delivery {
  private request?:AbortController
  private id=""
  private list:DeliveryInfo[]=[]
  private page?:Decoded<Replies["project.verify"]>
  private after:number|null=null
  private path=""
  constructor(private app:Desk){}
  cancel(){this.request?.abort();this.request=undefined}
  async act(action:string,id:string,v:Values){
    this.cancel()
    const req=this.request=new AbortController(),api=this.app.api
    const dialog=document.querySelector<HTMLDialogElement>("#modal")!
    const abort=()=>req.abort()
    const signal=req.signal
    if(action==="project-delivery"){
      this.id=id;this.path="";this.page=undefined;this.list=[]
      modal("交付与核验",h`<p>正在读取本案交付记录…</p>`)
    }
    dialog.addEventListener("close",abort,{once:true})
    try{
      if(action==="project-delivery-verify"||action==="project-delivery-next"){
        const prev=action==="project-delivery-next"?this.page:undefined
        let check=prev?.check
        this.page=await readPage(signal,async cursor=>{
          const report=await api.get("project.verify",{id:this.id,package:id,cursor,check},signal)
          check=report.check
          return report
        },prev,6)
      }else{
        if(action==="project-delivery-export"){
          if(id!==this.id)throw new Error("请重新选择交付项目")
          const reply=await api.call("project.export",{id,include_evidence:!!v.include},signal)
          signal.throwIfAborted()
          this.path=reply.artifact_path??""
          this.page=undefined
        }
        const append=action==="project-delivery-more"
        const data=await api.get("project.packages",{id:this.id,cursor:append?this.after??0:0},signal)
        signal.throwIfAborted()
        this.list=append?[...this.list,...data.items]:data.items
        this.after=data.next
      }
      signal.throwIfAborted()
      this.render()
    }finally{
      dialog.removeEventListener("close",abort)
      if(this.request===req)this.request=undefined
    }
  }
  private render(){
    const p=this.page,name=this.app.hub.projects.find(item=>item.id===this.id)?.name??"本案"
    modal("交付与核验 · "+name,h`<div class="stack delivery">
      <form data-form="project-delivery-export" data-id="${this.id}" class="stack-sm">
        <p>索引包含提交历史、字段引用、运行和裁决版本、交接工单、缺失清单与审计摘要。仅在严格复核通过后附机评文件。</p>
        <label class="check"><input name="include" type="checkbox">一并封装当前检材和派生件的完整字节，含原始字段</label>
        <small>仅写入本地。完整证据包可能很大。已退役文件、工具临时副本和运行数据库不在包内。</small>
        <div>${submit("生成交付包","export","primary")}</div>
      </form>
      ${this.path&&h`<div class="pathbox"><code>${this.path}</code>${ib("copy","复制文件路径","copy",this.path)}</div>`}
      ${p&&h`<article class="finding delivery-verified">
        <header><strong>${p.package}</strong>${badge("整包与 "+p.members+" 个成员核验通过","green")}</header>
        <p>审计链 ${p.audit_rows} 条 · 已封装 ${p.contained} / ${p.current} 个文件</p>
        <p>${p.answers_rebuilt?"已从随包提交记录重建 JSON、TXT、CSV 并逐字节核对":"本包不含机评文件"}</p>
        <p class="notice ${p.unavailable?"warn":""}">${p.unavailable?"原案有 "+p.unavailable+" 个文件无法按原版本复查":"原案引用核验通过"}。交付包不能直接还原运行中的案件。</p>
        <small>核验于 ${time(p.ts)} · ${p.issues} 项范围说明或缺失</small>
        ${p.items.map(row=>h`<details class="mobile-detail"><summary>${row.stage==="export"?"打包时":"核验时"} · ${typeof row.issue.reason==="string"?row.issue.reason:"待核事项"}</summary>
          <pre class="readout">${pretty(row.issue)}</pre></details>`)}
        ${p.next!=null&&button("project-delivery-next","更多核验记录","down",p.package,"small")}
      </article>`}
      <h3>本案交付记录</h3>
      ${this.list.map(row=>h`<article class="finding">
        <header><strong>${row.include_evidence?"完整证据包":"索引包"} · ${time(row.generated)}</strong>
          ${button("project-delivery-verify","核验","shield",row.package,"small tinted")}</header>
        <small>${row.package} · ${size(row.size)} · ${row.reports?"含机评文件":"无机评文件"} · ${row.gaps} 项说明</small>
        <div class="pathbox"><code>${row.sha256}</code>${ib("copy","复制摘要","copy",row.sha256)}</div>
      </article>`)}
      ${!this.list.length&&h`<small>还没有生成交付包</small>`}
      ${this.after!=null&&button("project-delivery-more","更多交付记录","down",this.id,"small")}
    </div>`,true)
  }
}
