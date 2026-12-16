import type {Job,MediaEngine,MediaLocation,MediaPage,MediaProfile,MediaRow} from "./api.js"
import type {Desk,Values} from "./desk.js"
import type {VfsNode} from "./protocol.js"
import {readPage,type Decoded} from "./mobile.js"
import {Clip} from "./mediaAudio.js"
import {badge,button,empty,field,h,ib,message,option,options,pretty,size,stateBadge,submit} from "./ui.js"

const origins:Values={"":"全部来源",ORIGINAL:"原始字段",MACHINE:"机器识别",IMPORTED:"外部导入",MANUAL:"人工识读"}
const conclusions:Values={CONFIRMED:"确认文字",CORRECTED:"更正文字",DISMISSED:"不采纳"}
const states:Values={UNREVIEWED:"待复核",CONFIRMED:"已确认",CORRECTED:"已更正",DISMISSED:"未采纳"}
const groups:Values={records:"文字与字段",tags:"标签与区间",similar:"图片比对",events:"附件引用",reviews:"复核历史",
                     batches:"识别批次",details:"引擎明细",issues:"未解析项"}
const names:Values={caption:"识别文字",exif:"EXIF 拍摄信息",png_text:"PNG 文字",audio:"音频结构",
                    media_times:"时间声明",xmp:"XMP 记录",c2pa:"内容声明",iptc:"IPTC 属性"}
const ongoing=(j?:Job)=>j&&["RUNNING","QUEUED"].includes(j.state)
const approved=(row:MediaRow)=>row.state==="CONFIRMED"||row.state==="CORRECTED"
export const mediaFile=(node:VfsNode)=>["jpeg","png","gif","bmp","tiff","wav","mov","id3","ogg","flac"].includes(node.kind)
const known=(row:MediaRow)=>row.review?.correction??row.text??""
const number=(text:string)=>{
  const n=Number(text)
  if(!text.trim()||!Number.isSafeInteger(n))throw new Error("请填写整数坐标或起止时间")
  return n
}
const range=(loc:MediaLocation)=>loc.pixels?"像素 "+loc.pixels.join(" · "):
  "音频 "+loc.start_ms+" – "+loc.end_ms+" ms"
function audioRange(v:Values,p:MediaProfile){
  const start=number(v.start),end=number(v.end),rate=p.sample_rate!,frames=p.frames!
  if(start<0||end<=start||end>p.duration_ms!)throw new Error("起止范围不在录音时长内")
  // The UI shows covering milliseconds. A fractional last millisecond ends at the exact EOF.
  const last=end===p.duration_ms
  const time=last?[start,1000,frames,rate]:[start,1000,end,1000]
  const first_frame=Math.floor(start*rate/1000),end_frame=last?frames:Math.ceil(end*rate/1000)
  return {time,first_frame,end_frame,start_ms:start,end_ms:end,offset:p.data_offset!+first_frame*p.alignment!}
}
const string=(s:unknown)=>typeof s==="string"?s:pretty(s)

export class MediaPane {
  private uri=""
  private profile?:MediaProfile
  private engines:MediaEngine[]=[]
  private list?:Decoded<MediaPage>
  private selected?:MediaRow
  private region?:MediaLocation
  private job?:Job
  private clip:Clip
  private request?:AbortController
  private option="records"
  private origin=""
  private query=""
  private across=false
  private threshold=8
  private note=""
  private error=""
  private focusId?:string
  private owned=false
  private image=""
  private previewIssue=""
  private stale=false
  private candidates:VfsNode[]=[]
  private after?:number|null
  private lookup=""
  private draft=0
  private mark?:number[]
  private action="source"
  constructor(private app:Desk){this.clip=new Clip(app)}
  get active(){return !!this.uri}
  get isImage(){return this.profile?.category==="image"}
  get isWave(){return !!this.profile?.frames&&this.profile?.category==="audio"}
  close(){
    this.request?.abort()
    this.request=undefined
    this.releaseImage()
    this.focusId=undefined
    this.clip.clear()
    this.uri=this.image=this.error=this.previewIssue=this.note=this.origin=this.lookup=this.query=""
    this.option="records"
    this.action="source"
    this.list=this.profile=this.selected=this.region=this.mark=this.after=this.job=undefined
    this.engines=[]
    this.candidates=[]
    this.across=this.stale=false
    this.draft++
  }
  private releaseImage(){
    if(this.owned&&this.image)URL.revokeObjectURL(this.image)
    this.owned=false
    this.image=""
  }
  invalidate(){if(this.active)this.stale=true}
  private async run(fn:(s:AbortSignal)=>Promise<void>){
    this.request?.abort()
    const req=this.request=new AbortController()
    this.error=""
    this.app.paint()
    try{await fn(req.signal)}
    catch(e){if(!req.signal.aborted)this.error=message(e)}
    finally{if(req===this.request){this.request=undefined;this.app.paint()}}
  }
  async open(uri:string,record?:string,jobId?:string,version?:number){
    this.close()
    this.uri=uri
    await this.run(async s=>{
      const api=this.app.api
      const page=await readPage(s,cursor=>api.get("media.inspect",{uri,cursor},s),undefined,1)
      s.throwIfAborted()
      this.profile=page.items[0] as unknown as MediaProfile
      if(!this.profile)throw new Error("无法核对媒体来源")
      if(this.isImage&&this.profile.format!=="tiff"){
        try{
          const current=this.app.work.viewer
          if(current.uri===uri&&current.image)this.image=current.image
          else {
            const url=await api.image(uri,this.profile.format,s)
            if(s.aborted)URL.revokeObjectURL(url)
            else {this.image=url;this.owned=true}
          }
        }catch(e){s.throwIfAborted();this.previewIssue=message(e)}
      }else if(this.profile.format==="tiff")this.previewIssue="可核对 TIFF 标签和原始字节，本地预览未解码 TIFF"
      s.throwIfAborted()
      if(jobId){
        const job=await api.get("job.get",{id:jobId},s)
        s.throwIfAborted()
        if(job.uri!==uri||job.origin!=="media")throw new Error("任务与所选媒体不符")
        this.job=job
      }
      await this.listPage(s,false,record)
      if(record){
        const match=this.list?.items.find(r=>r.id===record)
        if(!match)throw new Error("所选记录已经失效，请重新核对")
        await this.pick(match,s)
        s.throwIfAborted()
        if(version!=null&&match.version!==version)this.note="引用的是第 "+version+" 版，当前已更新。请在复核历史中核对。"
      }else if(this.isWave)await this.clip.select(uri,this.profile,undefined,s)
    })
  }
  private async listPage(s:AbortSignal,more=false,id?:string){
    const api=this.app.api,uri=this.uri,section=this.option
    if(id)this.focusId=id
    const prior=more?this.list:undefined
    const selected=more?undefined:this.selected?.id
    const page=await readPage<MediaPage>(s,cursor=>{
      if(section==="records")return api.get("media.search",{uri:this.across?undefined:uri,filter:this.query,
        origin:this.origin||undefined,id:this.focusId,cursor},s)
      if(section==="similar")return api.get("media.similar",{uri,distance:this.threshold,cursor},s)
      return api.get("media.inspect",{uri,section,cursor},s)
    },prior,12)
    s.throwIfAborted()
    this.list=page
    this.stale=false
    if(!more){
      this.selected=selected?page.items.find(r=>r.id===selected):undefined
      if(!this.selected)this.region=undefined
    }
  }
  private async files(s:AbortSignal,more=false){
    const page=await this.app.api.page("vfs.list",{filter:this.lookup,cursor:more?this.after??0:0},24,s)
    s.throwIfAborted()
    this.candidates=[...(more?this.candidates:[]),...page.items.filter(n=>n.uri!==this.uri)]
    this.after=page.next
  }
  private async pick(row:MediaRow,s:AbortSignal){
    this.selected=row
    this.mark=undefined
    this.region=row.location
    this.action="source"
    if(this.isWave&&this.profile){
      if(row.location)await this.clip.select(this.uri,this.profile,row.location,s)
      else this.clip.clear()
    }
  }
  private reset(){
    this.focusId=undefined
    this.list=this.selected=this.region=this.mark=undefined
    this.action="source"
    this.note=""
    this.clip.stop()
  }
  async update(){
    if(!this.active||this.request||(!ongoing(this.job)&&!this.stale))return
    await this.run(async s=>{
      const before=this.job
      if(before&&ongoing(before)){
        const job=await this.app.api.get("job.get",{id:before.id},s)
        s.throwIfAborted()
        this.job=job
        if(job.state==="SUCCEEDED")this.stale=true
      }
      if(this.stale){
        try{
          await this.app.api.get("media.inspect",{uri:this.uri},s)
          s.throwIfAborted()
          await this.listPage(s)
        }catch(e){
          s.throwIfAborted()
          this.clip.clear()
          this.releaseImage()
          this.list=this.selected=this.profile=undefined
          this.stale=false
          throw e
        }
      }
    })
  }
  private async changeView(section:string,s:AbortSignal){
    this.option=section
    this.reset()
    await this.listPage(s)
  }
  async act(action:string,id:string,v:Values){
    if(!this.uri)return
    const row=this.selected,p=this.profile
    if(action==="media-close"){this.close();this.app.paint();return}
    if(action==="media-play")return this.clip.play()
    if(action==="media-hex"){
      const source=(id==="source"&&row?.source)||this.uri
      const offset=id==="source"?row?.offset:this.region?.offset??row?.offset
      return this.app.jump({uri:source,offset:offset??0,view:"hex"})
    }
    if(action==="media-pick"){
      const r=this.list?.items[Number(id)]
      if(!r)return
      if(this.option==="records"&&r.uri&&r.uri!==this.uri)
        return this.app.jump({uri:r.uri,view:"media",mediaId:r.id,mediaVersion:r.version})
      return this.run(s=>this.pick(r,s))
    }
    if(action==="media-bind"&&row?.id&&row.version&&approved(row)){
      return this.app.bind({uri:this.uri,track:"ai_forensics",offset:row.location?.offset??0,text:"媒体复核 · "+range(row.location!),
        candidate:known(row),evidence:{kind:"media",id:row.id,version:row.version}})
    }
    if(action==="media-related"&&row?.uri)return this.app.jump({uri:row.uri,view:"media"})
    if(action==="media-observation"&&row?.run_id&&row.obs_id)
      return this.app.work.locateActivity(row.run_id,row.obs_id)
    if(action==="media-map")return this.app.work.showPlaces()
    if(!p)return
    await this.run(async s=>{
      const api=this.app.api,uri=this.uri
      if(action==="media-section")return this.changeView(id,s)
      if(action==="media-more")return this.listPage(s,true)
      if(action==="media-refresh")return this.changeView("records",s)
      if(action==="media-distance"){this.threshold=number(v.distance);return this.changeView("similar",s)}
      if(action==="media-filter"){
        this.origin=v.origin
        this.across=v.scope==="case"
        this.query=v.query
        return this.changeView("records",s)
      }
      if(action==="media-mode"){
        this.note=""
        this.action=id
        this.mark=undefined
        if(id==="manual"){this.draft++;this.region=undefined;this.mark=[0,0,1000000,1000000]}
        if(id==="source")this.region=this.selected?.location
        if(id==="tools"){
          this.engines=(await readPage(s,cursor=>api.get("media.status",{cursor},s))).items
        }
        if(id==="import")await this.files(s)
        return
      }
      if(action==="media-file-find"){this.lookup=v.name;return this.files(s)}
      if(action==="media-files-more")return this.files(s,true)
      if(action==="media-clip-select"&&this.isWave){
        const location=audioRange(v,p)
        await this.clip.select(uri,p,location,s)
        s.throwIfAborted()
        this.region=location
        return
      }
      if(action==="media-token"){
        const part=row?.tokens?.[Number(id)]?.location
        if(part){this.region=part;await this.clip.select(uri,p,part,s)}
        return
      }
      if(action==="media-prev-clip"||action==="media-next-clip")
        return this.clip.select(uri,p,this.region,s,action==="media-prev-clip"?-1:1)
      if(action==="media-process"||action==="media-attach"){
        const job=action==="media-process"?
          await api.get("media.process",{uri,engine:v.engine,language:v.language||undefined},s):
          await api.get("media.attach",{uri,source:v.source,format:v.format},s)
        s.throwIfAborted()
        this.job=job
        this.origin=this.query=""
        this.across=false
        return this.changeView(job.engine==="ffprobe"?"details":"records",s)
      }
      if(["media-pause","media-resume","media-cancel"].includes(action)&&this.job){
        const jid=this.job.id
        await api.get(action==="media-pause"?"job.pause":action==="media-resume"?"job.resume":"job.cancel",{id:jid},s)
        const status=await api.get("job.get",{id:jid},s)
        s.throwIfAborted()
        this.job=status
        this.stale=true
        return
      }
      if(action==="media-record"||action==="media-review"){
        let chosen=row?.id
        if(action==="media-record"){
          const location=this.isImage?{rect_ppm:["left","top","right","bottom"].map(k=>number(v[k]))}:
            {time:audioRange(v,p).time}
          const entry=await api.get("media.record",{uri,location,text:v.text,operator:v.operator},s)
          chosen=entry.id
        }else if(row?.id&&row.version!==undefined){
          await api.get("media.review",{id:row.id,version:row.version,operator:v.operator,
            decision:v.decision,reason:v.reason,correction:v.decision==="CORRECTED"?v.correction:undefined},s)
        }
        s.throwIfAborted()
        this.origin=this.query=""
        this.across=false
        this.option="records"
        this.reset()
        await this.listPage(s,false,chosen)
        const selected=this.list?.items[0]
        if(selected)await this.pick(selected,s)
        this.note=action==="media-review"?"复核记录已追加":"人工识读已保存，请核对原始位置"
      }
    })
  }
  // DOM is rebuilt on status changes. Bind the pointer solely to this pane's current image.
  sync(){
    const target=document.querySelector<HTMLElement>(".media-shot.drawing")
    const form=document.querySelector<HTMLFormElement>('[data-form="media-record"]')
    const selection=target?.querySelector<SVGRectElement>("rect")
    if(!target||!selection||!form)return
    const apply=(r:number[])=>{
      for(const [i,k] of ["left","top","right","bottom"].entries()){
        const input=form.elements.namedItem(k) as HTMLInputElement
        input.value=String(r[i])
      }
      selection.setAttribute("x",String(r[0]))
      selection.setAttribute("y",String(r[1]))
      selection.setAttribute("width",String(Math.max(0,r[2]-r[0])))
      selection.setAttribute("height",String(Math.max(0,r[3]-r[1])))
      this.mark=r
    }
    const xy=(e:PointerEvent)=>{
      const box=target.getBoundingClientRect()
      const unit=(n:number)=>Math.max(0,Math.min(1000000,Math.round(n*1000000)))
      return [unit((e.clientX-box.left)/box.width),unit((e.clientY-box.top)/box.height)]
    }
    let anchor:number[]|undefined
    target.onpointerdown=e=>{
      if(!e.isPrimary||e.button!==0)return
      e.preventDefault()
      target.setPointerCapture(e.pointerId)
      anchor=xy(e)
    }
    target.onpointermove=e=>{
      if(!anchor||!target.hasPointerCapture(e.pointerId))return
      const [x,y]=xy(e),[i,j]=anchor
      apply([Math.min(i,x),Math.min(j,y),Math.max(i,x),Math.max(j,y)])
    }
    target.onpointerup=target.onpointercancel=()=>{anchor=undefined}
    form.oninput=()=>{
      const r=["left","top","right","bottom"].map(k=>Number((form.elements.namedItem(k) as HTMLInputElement).value))
      if(r.every(n=>Number.isSafeInteger(n)&&n>=0&&n<=1000000)){
        this.mark=r
        for(const [k,v] of Object.entries({x:r[0],y:r[1],width:Math.max(0,r[2]-r[0]),height:Math.max(0,r[3]-r[1])}))
          selection.setAttribute(k,String(v))
      }
    }
  }
  private picture(){
    const rect=this.action==="manual"?this.mark:this.region?.rect_ppm
    const [l,t,r,b]=rect??[0,0,0,0]
    return h`<div class="media-board">
        <div class="media-shot ${this.action==="manual"?"drawing":""}">
          <img src="${this.image}" alt="${this.app.name(this.uri)}" draggable="false">
          <svg viewBox="0 0 1000000 1000000" aria-label="所选文字区域" preserveAspectRatio="none">
            <rect x="${l}" y="${t}" width="${r-l}" height="${b-t}" vector-effect="non-scaling-stroke"/>
          </svg>
        </div></div>`
  }
  private item(r:MediaRow,index:number){
    const key=String(r.type??"")
    const title=r.issue??r.key??r.path??r.decision??(this.option==="similar"?r.relative:undefined)
        ??(names[key]??(r.field||r.engine||key))
    const tags=r.origin?origins[r.origin]:(r.group??"")
    const extra=r.location?range(r.location):r.offset!==undefined?("字节 "+r.offset):""
    const similar=this.option==="similar"
    return h`<button type="button" class="media-unit ${r===this.selected?"picked":""}" data-act="media-pick"
        data-id="${index}" aria-pressed="${r===this.selected}">
      <span class="row wrap-row">${tags&&badge(tags,r.origin==="MACHINE"?"blue":"")}
        ${r.state&&states[r.state]&&badge(states[r.state],approved(r)?"green":"amber")}
        ${similar&&badge(r.reference?"当前图片":r.state==="IDENTICAL"?"摘要一致":"相似候选",r.state==="IDENTICAL"?"green":"amber")}
        ${similar&&r.rendition==="thumbnail_path"&&badge("缩略图路径")}
        <small>${similar?"差异 "+r.distance+" 位":extra}</small></span>
      <strong>${r.key&&known(r)?r.key+" · ":""}${known(r)||string(title)}</strong>
      ${r.origin&&this.across&&h`<small>${r.relative}</small>`}
      ${r.review?.correction&&h`<small>初次文字 · ${r.text}</small>`}
      ${r.issue&&r.type!=="issue"&&h`<small>${r.issue}</small>`}
    </button>`
  }
  private tools(){
    const p=this.profile!
    const engines=this.engines.filter(t=>this.isImage?["vision","tesseract"].includes(t.engine):
      this.isWave?["speech","ffprobe"].includes(t.engine):t.engine==="ffprobe")
    return h`<section class="media-tool">
      <p>本机引擎只读取已校验的工作副本。结果需逐条复核。</p>
      ${engines.map(t=>h`<form data-form="media-process" data-keep="engine-${p.sha256}-${t.engine}" class="stack-sm">
         <div class="row"><b>${t.name}</b>${badge(t.state==="MISSING"?"不可用":t.state==="READY"?"已就绪":"待实测",
               t.state==="READY"?"green":"")}</div>
         <input type="hidden" name="engine" value="${t.engine}">
         ${t.reason&&h`<small>${t.reason}</small>`}
         ${t.state!=="MISSING"&&h`<div class="row wrap-row">
            ${t.engine==="tesseract"?field("语言包","language","chi_sim+eng"):
            t.languages?.length?h`<select class="grow" aria-label="识别语言" name="language">
              ${t.languages.map(lang=>option(lang,lang,t.engine==="speech"?"zh_CN":"zh-Hans"))}</select>`:""}
            ${!ongoing(this.job)&&submit(t.engine==="ffprobe"?"读取影音信息":t.engine==="speech"?"转写录音":"识别图片","play","primary small")}
          </div>`}
      </form>`)}
    </section>`
  }
  private attachment(){
    return h`<div class="stack-sm">
      <p>选择已登记的 ${this.isImage?"Tesseract TSV":"SRT 或 WebVTT"}。只核对定位范围，仍需人工确认内容对应。</p>
      <form class="row" data-form="media-file-find" data-keep="file-query-${this.uri}">
        <input name="name" type="search" aria-label="搜索字幕或文字文件" value="${this.lookup}" placeholder="检材文件名">
        ${submit("查找","","small")}</form>
      <form class="stack-sm" data-form="media-attach" data-keep="media-attach-${this.lookup}-${this.uri}">
        <select name="source" aria-label="文字文件" required>${option("","请选择文字文件")}
          ${this.candidates.map(n=>option(n.uri,n.relative||n.name))}</select>
        <select name="format" aria-label="文字文件格式">${option("auto","自动识别")}
          ${this.isImage?option("tsv","Tesseract TSV"):options({srt:"SubRip",vtt:"WebVTT"})}</select>
        <div class="row">${this.after!=null&&button("media-files-more","更多文件","down","","small")}
          <span class="spacer"></span>${!ongoing(this.job)&&submit("关联并核对","evidence","primary small")}</div>
      </form></div>`
  }
  private manual(){
    const r=this.mark??[0,0,1000000,1000000]
    const input=(s:string,k:string,v:number)=>field(s,k,v,"",h`type="number" min="0" step="1" required`)
    return h`<form class="stack-sm" data-form="media-record" data-keep="media-note-${this.uri}-${this.draft}">
      <p>${this.isImage?"在图中拖选或填写左上原点的百万分比范围。":"以录音开头为 0 毫秒，结束点不包含在选区内。"}</p>
      <div class="form-grid">
      ${this.isImage?h`${input("左","left",r[0])}${input("上","top",r[1])}${input("右","right",r[2])}${input("下","bottom",r[3])}`:
        h`${input("起始毫秒","start",0)}${input("结束毫秒","end",Math.min(1000,this.profile!.duration_ms!))}`}
      </div>
      ${this.isWave&&h`<small>末端不足一毫秒时，${this.profile!.duration_ms} ms 对应最后一帧之后。</small>
        <button type="submit" data-submit="media-clip-select" class="btn small tinted" formnovalidate>载入选段波形</button>`}
      ${field("记录人","operator","","姓名或代号",h`required`)}
      <label>人工识读<textarea name="text" rows="4" required></textarea></label>
      ${submit("保存识读记录","evidence")}
    </form>`
  }
  private detail(row:MediaRow){
    const loc=this.region??row.location
    const caption=this.option==="records"&&row.type==="caption"
    const same=this.option==="similar"
    return h`<article class="media-choice stack-sm">
      ${caption&&h`<div class="row wrap-row">${badge(origins[row.origin!],"blue")}${badge(states[row.state!])}
          <small>第 ${row.version} 版</small></div>
        <strong>${known(row)}</strong>
        ${row.review&&h`<div class="media-review"><p>${row.review.operator} · ${row.review.reason}</p>
          ${row.review.correction!=null&&h`<small>初次文字</small><p>${row.text}</p>`}</div>`}
        ${loc&&h`<code>${range(loc)}</code>`}
        ${row.tokens?.length&&h`<div class="row wrap-row">${row.tokens.map((t,i)=>t.location?
           button("media-token",t.text,"",String(i),"small subtle"):h`<span>${t.text}</span>`)}</div>`}
        <div class="row wrap-row">
          ${approved(row)&&button("media-bind","引用到赛题","evidence","","small primary")}
          ${loc?.offset!==undefined&&button("media-hex","音频字节","hash","","small")}
          ${row.source&&button("media-hex","文字原始区间","file","source","small")}
        </div>
        <form class="stack-sm media-review-form" data-form="media-review" data-keep="review-${row.id}-${row.version}">
          <label>核对结论<select name="decision" required>${option("","选择结论")}${options(conclusions)}</select></label>
          ${field("复核人","operator","","姓名或代号",h`required`)}
          <label>更正文字<textarea name="correction" placeholder="更正时填写，初次识读仍保留" rows="2"></textarea></label>
          ${field("复核依据","reason","","核对了什么位置",h`required`)}
          ${submit("追加复核","shield","primary small")}
        </form>`}
      ${same&&row.uri!==this.uri&&button("media-related","查看这张图片","image","","small")}
      ${row.run_id&&row.obs_id&&button("media-observation","查看来源记录","mobile","","small")}
      ${!caption&&row.offset!=null&&button("media-hex","定位原始字节","hash",row.source?"source":"","small")}
      ${!caption&&row.output_uri&&button("open-file","查看派生明细","file",row.output_uri,"small")}
      <details data-state="media-item-${row.id??row.ordinal??row.offset}" ${!caption?h`open`:""}>
        <summary>来源与完整字段</summary><pre class="readout">${pretty(row)}</pre>
      </details>
    </article>`
  }
  private progress(j:Job){
    return h`<div class="media-job stack-sm">
      <div class="row wrap-row">${stateBadge(j.state)}<small>${j.name} · ${j.progress}%</small>
        ${ongoing(j)&&button("media-pause","暂停","","","small")}
        ${["PAUSED","FAILED","CANCELLED"].includes(j.state)&&button("media-resume","继续","play","","small")}
        ${ongoing(j)&&button("media-cancel","取消","","","small")}</div>
      ${j.error&&h`<p>${j.error}</p>`}
      ${j.captions!==undefined&&h`<small>${j.captions} 条文字 · ${j.warnings} 项待核</small>`}
    </div>`
  }
  right(){
    const p=this.profile
    return h`<aside class="bench-right media-side">
      <header class="row"><h3>${this.action==="source"?"位置与复核":this.action==="manual"?"人工识读":this.action==="import"?"关联文字文件":"本机引擎"}</h3>
        <span class="spacer"></span>${this.request&&badge("读取中","blue")}
        ${this.action!=="source"&&ib("media-mode","返回记录","back","source")}
        ${ib("media-close","返回原文件","close")}</header>
      <div class="activity-fields" data-scroll="media-side-${this.option}-${this.action}-${this.selected?.id??this.selected?.offset??this.selected?.uri??""}">
        ${this.job&&this.progress(this.job)}
        ${this.note&&h`<p class="notice">${this.note}</p>`}
        ${p&&h`${this.action==="manual"?this.manual():this.action==="tools"?this.tools():
          this.action==="import"?this.attachment():this.selected?this.detail(this.selected):
            h`<p>从中间选取一项，核对原始位置、关联文件或复核依据。</p>`}
          <details data-state="media-info-${this.uri}" ${!this.selected&&this.action==="source"?h`open`:""}>
            <summary>原件结构与摘要</summary><pre class="readout">${pretty(p)}</pre></details>`}
      </div></aside>`
  }
  render(){
    const p=this.profile,list=this.list,records=this.option==="records"
    const sections={...groups}
    if(!this.isImage)delete sections.similar
    return h`<section class="bench-section media-pane">
      <header class="disk-top media-header">
        <div class="row"><h3 class="clip" title="${this.app.name(this.uri)}">${this.app.name(this.uri)}</h3>
          ${p&&badge(p.format.toUpperCase(),"blue")}${p&&h`<small>${size(p.bytes)}</small>`}
          <span class="spacer"></span>
          ${ib("media-map","全案位置","target")}${ib("media-close","返回原文件","back")}</div>
        ${p&&h`<div class="row wrap-row media-actions">
          ${!p.error&&(this.isImage||this.isWave)&&button("media-mode","人工识读","eye","manual","small")}
          ${button("media-mode","本机识别","tools","tools","small")}
          ${!p.error&&(this.isImage||this.isWave)&&button("media-mode","关联文字","file","import","small")}
          <span class="spacer"></span>
          <select aria-label="媒体分区" data-change="media-section">${options(sections,this.option)}</select></div>`}
      </header>
      ${(this.error||p?.error||this.previewIssue)&&h`<div class="notice warn">${this.error||p?.error||this.previewIssue}</div>`}
      ${this.image&&this.picture()}
      ${this.isWave&&this.clip.render()}
      ${p&&records&&h`<form class="row media-query" data-form="media-filter"
        data-keep="media-query-${this.uri}-${this.query}-${this.origin}-${this.across}">
        <select aria-label="检索范围" name="scope">${options({one:"本文件",case:"全案"},this.across?"case":"one")}</select>
        <select aria-label="识读来源" name="origin">${options(origins,this.origin)}</select>
        <input name="query" type="search" aria-label="检索文字" value="${this.query}" placeholder="文字、标签、复核依据">
        ${submit("查找","search","small")}</form>`}
      ${this.focusId&&records&&h`<div class="media-count row">仅显示定位记录 ${button("media-refresh","返回全部记录","back","","small subtle")}</div>`}
      ${list&&this.option==="similar"&&h`<form class="media-query row" data-form="media-distance">
        <label>最大差异位<input type="number" min="0" max="64" name="distance" value="${this.threshold}"></label>
        ${submit("比较","search","small")}<small>${list.paths} 个路径 · ${list.distinct_digests} 份内容 · ${list.exact_paths} 个同摘要
          ${list.perceptual?" · "+list.matches+" 条命中":" · 无可区分的图像特征，仅按摘要"}</small></form>`}
      ${list&&this.option==="events"&&h`<p class="media-count">同摘要的 ${list.references} 条引用 · ${list.observations} 条来源记录 · ${list.paths} 个路径 · ${list.distinct_digests} 份内容</p>`}
      <div class="media-list" data-scroll="media-list-${this.uri}-${this.option}-${this.query}">
        ${list?.items.map((r,i)=>this.item(r,i))}
        ${!list?.items.length&&!this.request&&empty("没有对应记录",records?"可检索全案，或在上方识读、关联文字。":"可切换分区核对原始文件。","file")}
        ${list?.next!=null&&button("media-more","继续加载","down","","small")}
      </div>
    </section>`
  }
}
