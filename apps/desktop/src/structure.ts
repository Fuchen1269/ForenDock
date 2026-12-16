import type {Desk,Values} from "./desk.js"
import type {Params} from "./protocol.js"
import type {Dict,ObjectField,Replies} from "./api.js"
import {readPage,type Decoded} from "./mobile.js"
import {h,button,ib,badge,field,options,submit,pretty,message,short} from "./ui.js"

type Inspection=Params["analysis.structure"]
const formats:Values={auto:"自动辨识",protobuf:"Protobuf wire",msgpack:"MessagePack",cbor:"CBOR",bson:"BSON",
  java:"Java 序列化",axml:"Android 二进制 XML",plist:"Apple plist / NSKeyedArchiver",json:"JSON",layout:"自定义布局"}
const status:Values={PARSED:"已读完整区间",PARTIAL:"部分解释",UNPARSED:"未能解释",REVIEW:"请选择解释方式"}
const example=pretty({version:1,order:"little",fields:[{name:"标识",type:"utf8",length:8}]})
function integer(raw:string){
  const n=Number(raw)
  if(!raw.trim()||!Number.isSafeInteger(n)||n<0)throw new Error("偏移和长度须为非负整数")
  return n
}

export class StructurePane {
  private request?:AbortController
  private query?:Inspection
  private result?:Decoded<Replies["analysis.structure"]>
  private error=""
  private serial=0
  private seek?:(position:number)=>Promise<void>
  constructor(private app:Desk){}
  get active(){return !!this.query}
  close(){
    this.request?.abort()
    this.request=this.result=this.query=this.seek=undefined
    this.error=""
  }
  open(query:Inspection,seek?:(position:number)=>Promise<void>){
    this.close()
    this.query={codec:"auto",offset:0,...query}
    this.seek=seek
    this.serial++
    this.app.paint()
  }
  private async read(append:boolean){
    const params=this.query
    if(!params)return
    this.request?.abort()
    const controller=this.request=new AbortController()
    const signal=controller.signal
    if(!append)this.result=undefined
    this.app.paint()
    try{
      const rows=await readPage(signal,cursor=>this.app.api.get("analysis.structure",{...params,cursor},signal),
        append?this.result:undefined,32)
      signal.throwIfAborted()
      if(append&&this.result?.selection_sha256!==rows.selection_sha256)throw new Error("输入区间已改变，请重新解读")
      this.result=rows
    }catch(error){
      if(!signal.aborted)this.error=message(error)
    }finally{
      if(this.request===controller){this.request=undefined;this.app.paint()}
    }
  }
  private node(item:ObjectField,i:number){
    const key=item.key??(item.field_number!=null?"#"+item.field_number:item.index!=null?"["+item.index+"]":"")
    const value=item.text??item.value??item.hex
    return h`<details class="object-item" data-state="structure-${this.serial}-${i}"
      style="--depth:${Math.min(6,item.depth??0)}">
      <summary><span>${key} ${item.type}</span>${item.issue&&badge("待核","amber")}
        <code>${item.coordinates==="container"?"载体 ":""}[${item.offset}, ${item.end})</code>
        ${value!=null&&h`<small>${short(String(value),65)}</small>`}
      </summary>
      <pre class="readout">${pretty(item)}</pre>
      ${item.size&&button("structure-locate","查看字节","target",String(i),"small tinted")}
      ${item.payload_range&&item.payload_range[1]>item.payload_range[0]&&
        button("structure-sub","解读载荷","layers",String(i),"small")}
    </details>`
  }
  render(){
    const q=this.query!,result=this.result,source=result?.items[0]
    const name=this.app.name(q.uri)
    return h`<aside class="bench-right structure-pane">
      <div class="activity-head">
        <header><h3>结构解读</h3>${ib("structure-close","关闭结构解读","close")}</header>
        <strong>${name}</strong>
        ${q.column!=null&&h`<small>${q.table||"移动观察"} · ${q.column} ${q.line&&" · 第 "+q.line+" 行"}
          ${q.commit!=null&&" · 提交 #"+q.commit}</small>`}
      </div>
      <div class="activity-fields" data-scroll="structure-${this.serial}">
        <form class="stack-sm" data-form="structure-read" data-keep="struct-${this.serial}">
          <label>格式<select name="codec">${options(formats,q.codec)}</select></label>
          <div class="object-range">
            ${field(q.column==null?"文件偏移":"字段内偏移","offset",q.offset??0)}
            ${field("长度（字节）","length",q.length??"","最多 8 MiB")}
          </div>
          <details data-state="layout-${this.serial}"><summary>自定义布局</summary>
            <textarea aria-label="自定义布局" name="layout" rows="7" spellcheck="false">${q.layout?pretty(q.layout):example}</textarea>
            <small>u8 至 u64、i8 至 i64、f32、f64、bytes、utf8。可用 length_from 引用先前的整数字段。</small>
          </details>
          <div class="row">${submit("解读选区","layers","small primary")}
            ${button("structure-reset","回到开头","","","small subtle")}</div>
        </form>
        ${this.error&&h`<p class="notice warn" role="alert">${this.error}</p>`}
        ${this.request&&h`<p role="status">正在核对来源…</p>`}
        ${result&&h`<div class="object-summary">
          <strong>${formats[result.codec]}</strong> ${badge(status[result.state],result.state==="PARSED"?"green":"amber")}
          <small>${result.node_count} 个节点 · 区间 [${result.range.join(", ")}) / ${result.source_bytes} B</small>
          ${!result.whole_source&&h`<small>只解读所选区间</small>`}
          ${result.issue&&h`<p class="notice warn">${result.issue.reason} · 偏移 ${result.issue.offset}</p>`}
          ${result.candidates&&result.candidates.length>1&&result.candidates.map(k=>button("structure-choose",formats[k],"",k,"small"))}
          <details><summary>来源、摘要与版本</summary><pre class="readout">${pretty(source)}</pre></details>
        </div>
        ${result.items.map((item,i)=>item.section!=="source"&&this.node(item,i))}
        ${result.next!=null&&button("structure-more","更多字段","down","","small full")}`}
      </div>
    </aside>`
  }
  private async locate(offset:number){
    const q=this.query!
    if(this.seek)return this.seek(offset)
    if(q.run_id){
      const proof=this.result!.items[0].proof as Dict
      const loc=proof.locator as Dict
      if(loc.table)return this.app.jump({uri:q.uri,view:"sqlite",line:Number(loc.line),table:String(loc.table),
        commit:loc.row_commit as number|undefined})
      const ranges=loc[q.column==="key"?"key_ranges":"value_ranges"] as number[][]|undefined
      if(ranges){
        for(const [start,end] of ranges){
          if(offset<end-start)return this.app.jump({uri:q.uri,view:"hex",offset:start+offset})
          offset-=end-start
        }
      }
      return this.app.jump({uri:q.uri,view:"hex",offset:Number(loc.offset??0)})
    }
    const viewer=this.app.work.viewer
    if(viewer.uri!==q.uri)return this.app.jump({uri:q.uri,view:"hex",offset})
    viewer.mode="hex"
    await viewer.load(offset)
  }
  async act(action:string,id:string,v:Values){
    const q=this.query
    if(!q)return
    this.error=""
    try{
      if(action==="structure-close"){this.close();return}
      if(action==="structure-more")return await this.read(true)
      if(action==="structure-reset"){this.open({...q,offset:0,length:undefined},this.seek);return}
      if(action==="structure-locate"){
        const e=this.result!.items[Number(id)]
        return await this.locate(e.offset!)
      }
      if(action==="structure-sub"){
        const [start,end]=this.result!.items[Number(id)].payload_range!
        this.query={...q,offset:start,length:end-start,codec:"auto",layout:undefined}
      }else if(action==="structure-choose"){
        this.query={...q,codec:id,layout:undefined}
      }else if(action==="structure-read"){
        this.query={...q,codec:v.codec,offset:integer(v.offset),length:v.length.trim()?integer(v.length):undefined,
          layout:v.codec==="layout"?JSON.parse(v.layout):undefined}
      }else return
      this.serial++
      await this.read(false)
    }catch(error){if(this.active)this.error=message(error)}
    finally{this.app.paint()}
  }
}
