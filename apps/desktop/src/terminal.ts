import type {AgentConfig,Dict} from "./api.js"
import type {Desk} from "./desk.js"
import type {Method,Params} from "./protocol.js"
import {methods} from "./protocol.js"
import {badge,button,h,hosts,ib,message,modal,option,pretty,short} from "./ui.js"

export function hostConfig(out:AgentConfig){
  const line=(label:string,value:string)=>h`<div>
    <small>${label}</small><div class="pathbox"><code>${value}</code>${ib("host-copy","复制"+label,"copy",value)}</div>
  </div>`
  modal("本案宿主配置",h`<div class="stack host-config">
    <div class="row">${badge(hosts[out.host],"blue")} ${badge(out.available?"本机已发现":"未探测到宿主",out.available?"green":"amber")}</div>
    <p>已生成本案 MCP 配置与 ${out.skills.length} 个技能。未自动启动宿主。</p>
    ${line("会话目录",out.cwd)}${line("启动命令",out.command)}
    <details><summary>配置与引导文件</summary>${line("配置路径",out.config)}${line("引导路径",out.guide)}</details>
    <small role="status" aria-live="polite">${out.available?"可复制命令到独立终端启动。":"可在会话目录使用本地 fdock 命令。"}</small>
  </div>`,true)
}

type Operation={method:Method,params:Params[Method],version?:number}
interface Entry {
  id:number, command:string, text:string, error?:boolean, next?:Operation, job?:string, uri?:string, source?:string
}
const paged=new Set<Method>(["analysis.search","analysis.coverage","analysis.detail","analysis.timeline","manifest.get","vfs.list","job.list","clue.list",
  "review.list","questions.list","human.list","answer.list","answer.evidence","agent.list","sql.schema","tools.list","tools.native",
  "mobile.inventory","mobile.messages","mobile.history","mobile.diff","mobile.trace","mobile.template","mobile.ledger","mobile.benchmark",
  "skills.list","skills.get","report.preview","vm.list"])

export class CaseTerminal {
  private output:Entry[]=[]
  private history:string[]=[]
  private position=0
  private draft=""
  private sequence=0
  private request?:AbortController
  constructor(private app:Desk){}

  cancel(){
    this.request?.abort()
    this.request=undefined
  }
  clear(){
    this.cancel()
    this.output=[]
    this.history=[]
    this.position=0
    this.draft=""
  }
  recall(input:HTMLInputElement,step:number){
    if(!this.history.length)return
    if(this.position===this.history.length)this.draft=input.value
    this.position=Math.max(0,Math.min(this.history.length,this.position+step))
    input.value=this.history[this.position]??this.draft
    input.setSelectionRange(input.value.length,input.value.length)
  }

  render(){
    const d=this.app,uri=d.work.currentUri,kind=d.node(uri)?.kind
    const choices=[
      ["帮助","help"],["案件状态","case status"],["赛道统计","stats"],["检材清单","vfs list"],
      ["案件时间线","timeline"],["待复核项","review list"],["任务进度","jobs"],["题目","questions list"],
      ["移动研判帮助","help mobile"],["移动来源","mobile inventory"],["移动消息","mobile messages"],
      ...(uri?[["文件指针","vfs resolve @current"],["当前文件结果","search --uri @current"],
        ["当前文件时间线","timeline --uri @current"],["定位文件","focus @current"]]:[]),
      ...(kind==="sqlite"?[["数据库结构","schema @current"],["查询帮助","help sql"],
        ["提交历史与残留","mobile history --uri @current"],["候选映射表","mobile template discover --uri @current"]]:[]),
      ...(kind==="raw"?[["镜像目录","search --kind disk_entry --uri @current"],["提取帮助","help disk"]]:[]),
      ...(kind==="zip"?[["解压选定 ZIP","unlock @current"]]:[]),
    ]
    return h`<div class="console-context">
      <div class="row compact"><code>@current</code>
        <span class="clip" title="${uri}">${uri?d.name(uri):"未选择文件"}</span>
        ${uri&&ib("copy","复制当前指针","copy",uri)}</div>
      <select aria-label="运行常用命令" data-change="work-example" ${this.request&&"disabled"}>
        <option value="" selected disabled>运行常用命令…</option>
        ${choices.map(([title,cmd])=>option(cmd,title+" · "+cmd))}
      </select>
    </div><div class="terminal" data-scroll="console" aria-busy="${!!this.request}">
      <div class="terminal-title">本地 fdock · ${short(d.status.name)} · 最近 40 条</div>
      ${!this.output.length&&h`<p>输入 help 查看可用命令。↑ ↓ 回看本案查询。</p>
        ${["stats","timeline","vfs list"].map(k=>button("work-example",k,"chevron",k,"small"))}`}
      ${this.output.map(item=>h`<section class="console-result">
        <div class="cmd">$ ${item.command}</div>
        ${item.source&&h`<div class="console-origin" title="${item.source}">检材 · ${d.name(item.source)}</div>`}
        <pre class="${item.error?"error":""}" data-scroll="reply-${item.id}">${item.text}</pre>
        ${item.next&&button("console-next","下一页","arrow",String(item.id),"small")}
        ${item.job&&button("watch-job","查看任务","process",item.job,"small")}
        ${item.uri&&button("open-file","查看文件","open",item.uri,"small")}
      </section>`)}
      ${this.request&&h`<div role="status">正在处理…</div>`}
    </div><form class="console-input" data-form="work-command" data-keep="console">
      <span>$</span><input type="text" id="command" name="text" aria-label="fdock 命令" placeholder="fdock help"
        autocomplete="off" autocapitalize="off" spellcheck="false" required>
      ${ib("console-clear","清空记录","trash")}
      <button type="submit" class="btn small primary" ${this.request&&"disabled"}>执行</button>
    </form>`
  }

  async more(id:string){
    const previous=this.output.find(entry=>entry.id===Number(id))
    if(previous?.next)await this.run(previous.command,previous)
  }

  async run(command:string,previous?:Entry){
    if(this.request||!command.trim())return
    const request=this.request=new AbortController(),signal=request.signal
    const d=this.app,current=d.work.currentUri||undefined
    const entry:Entry={id:++this.sequence,command,text:""}
    this.position=this.history.length
    this.draft=""
    d.paint()
    try{
      let action=previous?.next
      if(!action){
        const parsed=await d.api.call("agent.command",{text:command,current},signal)
        signal.throwIfAborted()
        const method=parsed.data.method as Method
        if(typeof method==="string"&&methods.includes(method)){
          action={method,params:parsed.data.params as Params[Method]}
        }else entry.text=pretty(parsed)
      }
      if(action){
        const {method,params}=action
        if(method==="archive.unlock"){
          await d.work.archivePrompt((params as Params["archive.unlock"]).uri,signal)
          return
        }
        const result=await d.api.call(method,params,signal)
        signal.throwIfAborted()
        const data=result.data as Dict
        if(action.version!==undefined&&data.state_version!==action.version){
          if(previous)previous.next=undefined
          throw new Error("移动来源版本已变化，请重新查询")
        }
        const source=(params as Dict).uri
        if(typeof source==="string"&&source.startsWith("vfs://"))entry.source=source
        if(method==="agent.setup")hostConfig(result.data as AgentConfig)
        if(paged.has(method)&&typeof data.next==="number"&&data.next>Number((params as Dict).cursor??0)){
          entry.next={method,params:{...params,cursor:data.next},
            version:typeof data.state_version==="number"?data.state_version:undefined}
        }
        if(typeof data.job==="string")entry.job=data.job
        if(typeof data.id==="string"&&typeof data.stage==="string")entry.job=data.id
        if(typeof data.output_uri==="string")entry.uri=data.output_uri
        if(method==="vfs.resolve"&&typeof data.uri==="string")entry.uri=data.uri
        entry.text=pretty(result)
        if(previous)previous.next=undefined
      }
      if(!previous&&this.history.at(-1)!==command)this.history=[...this.history.slice(-39),command]
      this.position=this.history.length
      this.output.push(entry)
    }catch(e){
      if(signal.aborted)return
      // Never reflect rejected input or retain it in the command history.
      this.output.push({...entry,command:"命令未完成",text:message(e),error:true})
    }finally{
      if(this.request===request){
        this.request=undefined
        this.output=this.output.slice(-40)
        d.paint()
        const terminal=document.querySelector(".terminal")
        if(terminal)terminal.scrollTop=terminal.scrollHeight
        if(!document.querySelector("dialog[open]"))document.getElementById("command")?.focus()
      }
    }
  }
}
