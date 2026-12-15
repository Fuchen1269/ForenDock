import type {Desk,Values} from "./desk.js"
import type {Dict} from "./api.js"
import {h,button,ib,submit,options,option,fileOpts,field,pretty,stateBadge,size} from "./ui.js"

export const modes={
  hash:["sha256","md5","sha1","sha512","crc32","crc64"],
  codec:["base64","base16","base32","base58","base85","hex","url","unicode","rot13"],
  time:["time"],scan:["scan","carve"],vector:["xor","rc4","aes-ecb","aes-cbc","des-ecb","des-cbc"]
}
const clocks={unix:"Unix 秒",unix_ms:"Unix 毫秒",unix_us:"Unix 微秒",unix_ns:"Unix 纳秒",filetime:"FILETIME",webkit:"WebKit",cocoa:"Cocoa",iso:"ISO 8601"}
const labels:Record<keyof typeof modes,string>={hash:"文件与文本校验",codec:"编码转换",time:"时间戳",scan:"嵌套提取",vector:"已知密钥解密"}

export class Micro {
  app:Desk
  group:keyof typeof modes="hash"
  op="sha256"
  output?:Dict
  constructor(app:Desk){this.app=app}
  render(){
    const name=this.group
    const results=this.output
    const job=typeof results?.job==="string"?this.app.jobs.find(j=>j.id===results.job):undefined
    const vectorOut=results&&typeof results.hex==="string"?(typeof results.text==="string"?`UTF-8: ${results.text}\nHEX:   ${results.hex}`:results.hex):undefined
    const value=results?.queued?job?.value||"":results?String(results.value??vectorOut??pretty(results)):""
    const copyValue=results&&typeof results.text==="string"?results.text:value
    const matches=results?.items as {offset:number,kind:string}[]|undefined
    return h`<div class="bench-scroll micro" data-scroll="micro-${name}">
      <h2>内置微工具</h2>
      <div class="row wrap-row">${(Object.keys(labels) as (keyof typeof modes)[]).map(k=>button("micro-group",labels[k],"",k,"small "+(k===name?"tinted":"subtle")))}</div>
      <form class="stack" data-form="micro-run" data-keep="micro-${name}">
        ${name!=="time"&&h`<label>操作<select data-change="micro-op">${modes[name].map(op=>option(op,op.toUpperCase(),this.op))}</select></label>`}
        ${(name==="hash"||name==="scan")&&h`<label>检材<select id="micro-source" name="uri" ${name==="scan"&&"required"}>${option("",name==="hash"?"使用下方文本":"请选择检材")}${fileOpts(this.app.files,this.app.work.uri)}</select></label>`}
        ${name==="time"&&h`<div class="form-grid"><label>来源<select name="source">${options(clocks)}</select></label><label>转换为<select name="target">${options(clocks,"iso")}</select></label></div>${field("时区","zone",this.app.prefs.values.timezone)}`}
        ${name==="scan"?this.op==="carve"?h`<div class="form-grid">${field("起始偏移","offset",0,"",h`type="number" min="0" required`)}${field("长度 · 字节","length",64,"",h`type="number" min="1" required`)}</div>`:
          h`<p class="note">扫描文件前 64 MiB 的常见嵌套签名，候选需要人工复核。</p>`:
          h`<label>${name==="vector"?"密文数据 · Hex":"输入"}<textarea name="value" id="micro-input" rows="4" placeholder="${name==="hash"?"选择文件时按文件计算":""}">${name==="time"?"1704067200":name==="vector"?"ff00":"ForenDock"}</textarea></label>`}
        ${name==="codec"&&this.op!=="rot13"&&h`<label>方向<select name="direction">${options({encode:"编码",decode:"解码"})}</select></label>${this.op==="base64"&&field("自定义 Base64 字母表","alphabet","","选填，默认标准字母表")}`}
        ${name==="vector"&&h`<p class="notice">对已知密钥/IV 的十六进制密文执行离线解密变换，可打印结果同时显示 UTF-8 明文与 Hex。</p>
          ${field("已知密钥 · Hex","key_hex","","",h`required`)}
          ${this.op.endsWith("cbc")&&field("IV · Hex","iv_hex","","",h`required`)}
          ${this.op.includes("-")&&h`<label class="check"><input type="checkbox" name="unpad"> 校验并移除 PKCS#7 填充</label>`}`}
        ${name==="hash"&&h`<small>文件摘要可复用登记结果。后台复算会重新读取所选文件，大文件可在处理核心取消。</small>`}
        <div class="row wrap-row">${submit("执行计算","play")}
          ${name==="hash"&&h`<button type="submit" data-submit="micro-recompute" class="btn">后台复算文件</button>`}
          ${button("micro-clear","清除结果")}</div>
      </form>
      ${results&&h`<div class="finding"><header><h3>本地计算结果</h3>${copyValue&&ib("copy","复制结果","copy",copyValue)}</header>
        ${name==="hash"&&typeof results.uri==="string"&&h`<p>${this.app.name(results.uri)} · ${String(results.op).toUpperCase()} ${results.cached===true&&"· 已核对登记状态"}</p>`}
        ${typeof results.job==="string"&&h`<div class="row wrap-row">${job&&stateBadge(job.state)}
          <small>${job?.error||size(job?.processed_bytes||0)+" / "+size(job?.bytes||0)}</small>
          ${button("watch-job","查看任务","process",results.job,"small")}</div>`}
        ${matches?matches.map(m=>button("micro-offset",m.kind.toUpperCase()+" · "+m.offset,"target",String(m.offset),"small")):value&&h`<pre class="readout">${value}</pre>`}
        ${matches&&!matches.length&&h`<p>未发现匹配签名</p>`}
        ${results.partial===true&&h`<small>达到扫描上限，仅显示部分候选。</small>`}
        ${typeof results.uri==="string"&&button("open-file",name==="hash"?"查看原件":"查看切分产物","open",results.uri,"small")}</div>`}
    </div>`
  }
  private lastSource=""
  async act(action:string,id:string,v:Values){
    if(action==="micro-group"){
      this.group=id as keyof typeof modes
      this.op=modes[this.group][0]
      this.output=undefined
    }
    if(action==="micro-clear"||action==="micro-op"){
      if(id)this.op=id
      this.output=undefined
    }
    if(action==="micro-offset"){await this.app.jump({uri:this.lastSource,offset:Number(id),view:"hex"});return}
    if(action==="micro-run"||action==="micro-recompute"){
      let opts:Dict={}
      if(this.group==="codec")opts={decode:v.direction==="decode",alphabet:v.alphabet||undefined}
      if(this.group==="time")opts={source:v.source,target:v.target,zone:v.zone}
      if(this.op==="carve")opts={offset:Number(v.offset),length:Number(v.length)}
      if(this.group==="vector")opts={key_hex:v.key_hex,iv_hex:v.iv_hex||"",unpad:!!v.unpad}
      this.lastSource=v.uri||""
      this.output=await this.app.api.get("micro.run",{op:this.op,value:v.uri?"":v.value||"",uri:v.uri||undefined,options:opts,
        background:action==="micro-recompute"})
      if(this.output.queued)await this.app.load()
    }
    this.app.paint()
  }
}
