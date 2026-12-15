import type {Desk,Jump,Ref,Values} from "./desk.js"
import type {Entity} from "./api.js"
import {Spectrogram} from "./spectrogram.js"
import {h,icon,button,ib,empty,fileIcon,size,option,badge,submit,message} from "./ui.js"

const hex=(n:number,width=2)=>n.toString(16).toUpperCase().padStart(width,"0")
const textFile=(name:string,kind:string)=>["xml","json","jsonl","text"].includes(kind)||
  /\.(?:txt|csv|asc|log|dbc|json5?|xml|ini|conf|reg|env|properties|ya?ml|service|sql|pl|candump)$/i.test(name)

export class Viewer {
  app:Desk
  uri=""
  openTabs:string[]=[]
  mode="hex"
  offset=0
  focusAt=0
  line=0
  encoding="utf-8"
  positions:number[]=[]
  chunk=4096
  data=new Uint8Array(0) as Uint8Array
  image=""
  zoom=100
  facts:Entity[]=[]
  loading=false
  error=""
  private generation=0
  private spectrum?:Spectrogram
  constructor(app:Desk){this.app=app}
  get item(){return this.app.node(this.uri)}
  release(){
    this.clearSpectrum()
    this.spectrum=undefined
    if(this.image) URL.revokeObjectURL(this.image)
    this.image=""
  }
  clearSpectrum(){this.spectrum?.clear()}
  syncSpectrum(){
    if(!this.spectrum)return
    const d=this.app,n=this.item
    if(d.page!=="bench"||d.work.tab!=="file"||this.mode!=="spectrum"||!n){
      this.clearSpectrum()
      return
    }
    this.spectrum.sync(
      (offset,length,signal)=>d.api.window(n.uri,offset,length,signal),n.size,
      ()=>d.paint(),offset=>{void this.waveHex(offset)})
  }
  private async waveHex(offset:number){
    this.mode="hex"
    await this.load(offset)
    this.app.paint()
  }
  async open(ref:Jump) {
    const id=++this.generation
    const item=await this.app.file(ref.uri)
    if(id!==this.generation)return
    this.release()
    this.uri=item.uri
    if(!this.openTabs.includes(this.uri))this.openTabs=[...this.openTabs.slice(-6),this.uri]
    this.mode=ref.view==="hex"?"hex":ref.view==="text"?"text":fileIcon(item.kind)==="image"&&!item.badges?.includes("repair")?"image":
      textFile(item.name,item.kind)?"text":"hex"
    this.offset=0;this.focusAt=0;this.line=0;this.encoding="utf-8"
    this.zoom=100;this.facts=[]
    const [facts]=await Promise.all([
      this.app.api.page("analysis.search",{uri:this.uri},32),
      this.load(ref.offset||0,ref.line),
    ])
    if(item.uri===this.uri)this.facts=facts.items
  }
  async load(start:number,line?:number) {
    const item=this.item
    if(!item)return
    if(!Number.isSafeInteger(start)||start<0||start>=Math.max(1,item.size)) throw new Error("文件偏移越界")
    const generation=++this.generation
    this.line=0
    this.focusAt=start
    this.offset=this.mode==="hex"?Math.floor(start/16)*16:start
    this.loading=true;this.error=""
    this.release()
    this.data=new Uint8Array()
    try {
      if(this.mode==="image"){
        const url=await this.app.api.image(item.uri,item.kind)
        if(generation===this.generation)this.image=url
        else URL.revokeObjectURL(url)
      }else{
        if(this.mode==="text" && (line || !start)) {
          const pos=await this.app.api.locate(item.uri,line||1)
          if(generation!==this.generation)return
          this.encoding=pos.encoding
          this.line=line||1
          this.offset=pos.offset
          this.focusAt=pos.offset
        }
        const data=await this.app.api.window(item.uri,this.offset,this.chunk)
        if(generation===this.generation)this.data=data
      }
    } catch(e) {
      if(generation===this.generation)this.error=message(e)
    } finally{
      if(generation===this.generation)this.loading=false
    }
  }
  get ref():Ref{
    const peak=this.spectrum?.peak
    const offset=peak?.offset??this.focusAt
    return {uri:this.uri,text:this.app.name(this.uri)+(peak?" · "+peak.text:"")+" · 0x"+hex(offset,8),offset}
  }
  render(){
    const n=this.item
    if(!n)return empty("尚未选择检材","从左侧文件树打开原始检材或派生件。","file")
    const repair=this.facts.find(f=>f.type==="repair")
    const children=this.app.files.filter(node=>node.source===this.uri)
    const isImage=fileIcon(n.kind)==="image"&&!repair
    const isWave=n.kind==="wav"||/\.wav$/i.test(n.name)||this.facts.some(f=>f.type==="audio"&&f.data.container==="wav")
    return h`<div class="bench-section">
      <div class="file-tabs">${this.openTabs.map(uri=>h`<span class="${uri===n.uri?"active":""}">
        <button data-act="open-file" data-id="${uri}">${this.app.name(uri)}</button>${ib("viewer-close","关闭标签","close",uri)}</span>`)}</div>
      <div class="file-summary">
        <div class="row"><h3 class="clip">${n.name}</h3>${badge(n.kind.toUpperCase(),"blue")}<small>${size(n.size)}</small><span class="spacer"></span>
          ${ib("viewer-menu","引用本文件","more")}${ib("viewer-facts","查看专项结果","layers")}</div>
        <div class="pathline row"><b>SHA-256</b><code title="${n.sha256}">${n.sha256}</code>${ib("copy","复制摘要","copy",n.sha256)}</div>
        ${repair&&h`<div class="notice warn">${icon("warn")} 签名前缀损坏 · ${repair.data.reason} · 已在派生件修复 ${repair.data.replaced} 字节</div>`}
        ${children.length>0&&n.kind!=="raw"&&h`<div class="row wrap-row">${children.map(c=>button("open-file",c.name,"evidence",c.uri,"small subtle"))}</div>`}
        ${n.source&&button("open-file","返回来源 · "+this.app.name(n.source),"back",n.source,"small subtle")}
      </div>
      <div class="row file-tools">
        ${button("viewer-mode","Hex","hash","hex","small "+(this.mode==="hex"?"tinted":""))}
        ${isImage&&button("viewer-mode","图片","image","image","small "+(this.mode==="image"?"tinted":""))}
        ${isWave&&button("viewer-mode","语谱图","","spectrum","small "+(this.mode==="spectrum"?"tinted":""))}
        ${textFile(n.name,n.kind)&&button("viewer-mode","文本","file","text","small "+(this.mode==="text"?"tinted":""))}
        ${n.kind==="sqlite"&&button("db-open","数据表","db",n.uri,"small")}
        ${n.kind==="raw"&&button("viewer-members","镜像目录","folder",n.uri,"small")}
        ${n.kind==="zip"&&this.facts.some(f=>f.type==="archive"&&Number(f.data.encrypted)>0)
          &&button("archive-prompt","解压 ZIP","archive",n.uri,"small")}
        <span class="spacer"></span>
        ${this.mode==="spectrum"?"":this.mode==="image"?h`<select data-change="viewer-zoom" aria-label="图片缩放" class="fit">${[50,100,150,200,300].map(z=>option(String(z),z+"%",String(this.zoom)))}</select>`:
          h`<form data-form="viewer-seek" class="row compact" data-keep="seek-${this.uri}-${this.focusAt}"><input id="seek" name="offset" aria-label="文件偏移" value="${this.focusAt}">${submit("定位","","small")}</form>`}
      </div>
      <div class="bench-scroll viewer-content" data-scroll="viewer-${this.uri}-${this.mode}-${this.offset}">
        ${this.spectrum?this.spectrum.render():this.error?empty("读取失败",this.error,"warn"):this.loading?empty("读取中"):this.mode==="image"?
          h`<div class="photo"><img src="${this.image}" alt="${n.name}" style="width:${this.zoom}%"></div>`:
          this.mode==="text"?this.text():this.hex()}
      </div>
      ${this.mode!=="image"&&!this.spectrum&&h`<div class="file-paging row">
        <select class="fit" data-change="viewer-size" aria-label="读取窗口">${[4,16,64].map(k=>option(String(k*1024),k+" KB",String(this.chunk)))}</select>
        <small>${this.offset}–${this.offset+this.data.length} / ${n.size} B</small><span class="spacer"></span>
        ${this.offset>0&&ib("viewer-page","上一页","back","-1")}${this.offset+this.data.length<n.size&&ib("viewer-page","下一页","arrow","1")}
      </div>`}
    </div>`
  }
  hex(){
    const lines=[]
    for(let i=0;i<this.data.length;i+=16){
      const slice=Array.from(this.data.subarray(i,i+16))
      const start=this.offset+i
      const index=this.focusAt-start
      lines.push(h`<div class="hex-line ${index>=0&&index<16?"mark":""}" data-row="hex" data-index="${start}"><span>${hex(start,8)}</span><code>${slice.map((b,j)=>j===index?h`<b>${hex(b)} </b>`:hex(b)+" ")}</code><i>${slice.map(n=>n>=32&&n<127?String.fromCharCode(n):"·").join("")}</i></div>`)
    }
    return h`<div class="hex"><div class="hex-line legend"><span>OFFSET</span><code>${Array.from({length:16},(_,n)=>hex(n)+" ")}</code><i>ASCII</i></div>${lines}</div>`
  }
  text(){
    const bytes=this.data
    const value=new TextDecoder(this.encoding).decode(bytes)
    const width=this.encoding==="utf-8"?1:2
    const endian=this.encoding==="utf-16be"?1:0
    this.positions=[this.offset]
    for(let i=0;i+width<bytes.length;i+=width) {
      if(bytes[i+endian]===10 && (width===1||bytes[i+1-endian]===0))this.positions.push(this.offset+i+width)
    }
    return h`<div class="text-lines">${value.split("\n").slice(0,this.positions.length).map((line,n)=>h`<div data-row="text" data-index="${n}" class="${this.line&&n===0?"mark":""}"><b>${this.line?this.line+n:"+"+(n+1)}</b><span>${line}</span></div>`)}</div>`
  }
  async act(action:string,id:string,v:Values,el:HTMLElement){
    const d=this.app
    if(action==="viewer-wave-hex")return this.waveHex(Number(id))
    if(action.startsWith("viewer-wave-")){
      this.spectrum?.change(action,v.time??id)
      d.paint()
      return
    }
    switch(action){
      case "viewer-page":await this.load(Math.max(0,this.offset+this.chunk*Number(id)));break
      case "viewer-mode":
        this.mode=id
        if(id==="spectrum"){
          this.generation++
          this.release()
          this.spectrum=new Spectrogram()
        }else await this.load(0)
        break
      case "viewer-size":this.chunk=Number(id);await this.load(this.focusAt,this.line);break
      case "viewer-zoom":this.zoom=Number(id);break
      case "viewer-seek":await this.load(Number(v.offset));break
      case "viewer-menu":{const r=el.getBoundingClientRect();d.menu(this.ref,r.left,r.bottom);return}
      case "viewer-members":
        d.work.setTrack("computer","disk_entry",this.uri)
        await d.work.refresh("nav")
        break
      case "viewer-facts":{
        const track=this.facts.find(e=>e.type!=="signature")?.track||this.facts[0]?.track||"computer"
        d.work.setTrack(track,"",this.uri)
        await d.work.refresh("nav");break
      }
      case "viewer-close":
        this.openTabs=this.openTabs.filter(u=>u!==id)
        if(this.uri===id){
          this.release()
          this.uri=""
          if(this.openTabs.length)await this.open({uri:this.openTabs.at(-1)!})
        }
        break
    }
    d.paint()
  }
}
