import {Client, chooseEvidence, desktopMode} from "./api.js"
import type {Clue, Entity, Finance, Job, Preferences, Question, Review, Stats, Status, Task} from "./api.js"
import type {ControlEvent, HumanCard, Track, VfsNode} from "./protocol.js"
import {tracks} from "./protocol.js"
import {h, $, put, icon, button, ib, toast, closeModal, modal, field, submit, copy, popup, message, hidePopup, trackName, pretty,option} from "./ui.js"
import type {Markup} from "./ui.js"
import {Hub, Processing} from "./projects.js"
import {Workbench} from "./workbench.js"
import {Lab, SettingsPage} from "./tools.js"
import {QuestionsPage, Evidence} from "./answers.js"

export const pages={projects:"项目中心",process:"处理核心",bench:"勘验工作台",lab:"仿真与工具",questions:"赛题看板",evidence:"证据链",settings:"设置中心"}
export type Route=keyof typeof pages
export type Values=Record<string,string>
export interface Panel {
  render():Markup
  refresh?(reason:string):Promise<void>
  act?(action:string,id:string,values:Values,el:HTMLElement):Promise<void>
}
export interface Ref {
  uri:string,text:string,track?:Track,entity?:string,offset?:number,line?:number,table?:string,
  clock?:{first:string,last:string},evidence?:Record<string,unknown>,candidate?:string,proof?:string
}
export interface Calculation {uri:string, result:Finance}
export interface Jump {uri:string,mediaId?:string,mediaVersion?:number,mediaJob?:string,commit?:number,view?:string,offset?:number,line?:number,table?:string,node?:string}

const sessions=new Map<string,Desk>()
export let active:Desk|null=null
let serial=0

function mount(el:HTMLElement, markup:Markup) {
  const pos=new Map<string,[number,number]>()
  const fields=new Map<string,Map<string,string>>()
  const details=new Map<string,boolean>()
  for (const n of el.querySelectorAll<HTMLElement>("[data-scroll]")) pos.set(n.dataset.scroll!,[n.scrollTop,n.scrollLeft])
  for (const form of el.querySelectorAll<HTMLFormElement>("form[data-keep]")) {
    const values=new Map<string,string>()
    for(const [key,v] of new FormData(form).entries()) if(typeof v==="string") values.set(key,v)
    fields.set(form.dataset.keep!,values)
  }
  for(const d of el.querySelectorAll<HTMLDetailsElement>("details[data-state]")) details.set(d.dataset.state!,d.open)
  const focused=document.activeElement as HTMLInputElement|null
  const focusId=focused&&el.contains(focused)?focused.id:""
  const range=focusId && focused?.selectionStart!==null ? [focused?.selectionStart,focused?.selectionEnd]:null
  put(el,markup)
  for (const form of el.querySelectorAll<HTMLFormElement>("form[data-keep]")) {
    const saved=fields.get(form.dataset.keep!)
    if(!saved) continue
    for (const input of form.querySelectorAll<HTMLInputElement|HTMLTextAreaElement|HTMLSelectElement>("[name]")) {
      const val=saved.get(input.name)
      if(input instanceof HTMLInputElement&&input.type==="checkbox"&&!input.hasAttribute("data-live")){
        input.checked=val===input.value
        continue
      }
      if(val!==undefined && !input.hasAttribute("data-live") && input.type!=="checkbox" &&
        (!(input instanceof HTMLSelectElement) || Array.from(input.options).some(o=>o.value===val))) input.value=val
    }
  }
  for(const d of el.querySelectorAll<HTMLDetailsElement>("details[data-state]")) {
    if(details.has(d.dataset.state!)) d.open=details.get(d.dataset.state!)!
  }
  for(const n of el.querySelectorAll<HTMLElement>("[data-scroll]")) {
    const saved=pos.get(n.dataset.scroll!)
    if(saved) { n.scrollTop=saved[0]; n.scrollLeft=saved[1] }
  }
  if(focusId) {
    const input=document.getElementById(focusId) as HTMLInputElement|null
    input?.focus({preventScroll:true})
    if(input && range && input.setSelectionRange) input.setSelectionRange(range[0]??0,range[1]??0)
  }
}

// Cut off the previous case's polling, pager and data reads before the daemon changes case.
export async function changeCase(d:Desk, change:(admin:Client)=>Promise<string>, page?:Route) {
  if(active!==d)return
  ++serial
  active=null
  d.disconnect()
  try {
    const id=await change(new Client(d.api.project))
    await connect(id,page)
  } catch (e) {
    await connect()
    toast(message(e),true)
  }
}

export async function connect(project?:string, page?:Route) {
  const generation=++serial
  active?.disconnect()
  active=null
  closeModal()
  hidePopup()
  $("#toast").replaceChildren()
  put($("#root"),h`<div class="boot"><img src="./brand.svg" alt="">正在打开案件…</div>`)
  try {
    const id=project || (await new Client().get("case.status",{})).project
    const app=sessions.get(id)??new Desk(id)
    if(generation!==serial) return
    sessions.set(id,app)
    app.api.resume()
    if(page) app.page=page
    await app.load()
    if(generation!==serial) return
    active=app
    app.mount()
    await app.go(app.page)
    void app.events(generation)
  } catch(e) {
    if(generation!==serial) return
    active=null
    put($("#root"),h`<div class="boot"><img src="./brand.svg" alt="">${message(e)}${button("reconnect","重新连接","refresh")}</div>`)
  }
}

export class Desk {
  readonly api:Client
  readonly hub:Hub
  readonly work:Workbench
  readonly questionsPage:QuestionsPage
  readonly lab:Lab
  readonly settings:SettingsPage
  readonly panels:Record<Route,Panel>
  readonly processing:Processing
  page:Route="projects"
  status!:Status
  prefs!:Preferences
  stats!:Stats
  files:VfsNode[]=[]
  moreFiles:number|null=null
  private readonly pinned=new Map<string,VfsNode>()
  private quickRevision=0
  private quickClues:Clue[]=[]
  jobs:Job[]=[]
  clues:Clue[]=[]
  reviews:Review[]=[]
  questions:Question[]=[]
  humans:HumanCard[]=[]
  tasks:Task[]=[]
  recent:ControlEvent[]=[]
  qid=""
  reference?:Ref
  calculation?:Calculation
  seq=0
  online=true
  pendingJump?:Jump
  private revision=0
  private scheduled?:number

  constructor(id:string) {
    this.api=new Client(id)
    this.hub=new Hub(this)
    this.work=new Workbench(this)
    this.questionsPage=new QuestionsPage(this)
    this.lab=new Lab(this)
    this.settings=new SettingsPage(this)
    this.processing=new Processing(this)
    this.panels={projects:this.hub,process:this.processing,bench:this.work,lab:this.lab,
      questions:this.questionsPage,evidence:new Evidence(this),settings:this.settings}
  }

  disconnect() {
    this.questionsPage.inquiry.cancel()
    this.lab.orders.cancel()
    this.hub.delivery.cancel()
    this.api.close()
    this.work.terminal.clear()
    this.work.leave()
    if(this.scheduled!==undefined)window.clearTimeout(this.scheduled)
    this.scheduled=undefined
    this.revision++
    this.seq=0
    this.online=true
    this.pendingJump=undefined
  }
  async load() {
    const revision=++this.revision
    const api=this.api
    const status=await api.get("case.status",{})
    const [prefs,stats,files,jobs,clues,reviews,questions,humans,tasks]=await Promise.all([
      api.get("settings.get",{}),api.get("analysis.stats",{}),
      api.page("vfs.list",{},Math.max(180,this.moreFiles??this.files.length)),api.page("job.list",{},80),
      api.page("clue.list",{},60),api.page("review.list",{},60),
      api.page("questions.list",{},Infinity),api.page("human.list",{},Math.max(status.pending+20,60)),api.page("agent.list",{},60)])
    if(revision!==this.revision) return
    if(files.next!==null) this.addFiles(files.items,[...this.pinned.values()])
    Object.assign(this,{status,prefs,stats,files:files.items,moreFiles:files.next,jobs:jobs.items,
      clues:clues.items,reviews:reviews.items,questions:questions.items,humans:humans.items,tasks:tasks.items})
    if(!this.seq) this.seq=status.seq
    if(!this.questions.find(q=>q.qid===this.qid)) this.qid=this.questions[0]?.qid||""
  }

  get question(){return this.questions.find(q=>q.qid===this.qid)}
  get busy(){return this.jobs.filter(j=>["QUEUED","RUNNING"].includes(j.state))}
  get pending(){return this.humans.filter(c=>c.state==="WAITING_HUMAN")}
  get submitted(){return this.questions.filter(q=>q.state==="SUBMITTED").length}
  get totalFiles(){return Object.values(this.stats.files).reduce((a,b)=>a+b,0)}
  node(uri?:string) {return this.files.find(n=>n.uri===uri)}
  name(uri?:string){return this.node(uri)?.name||uri?.split("/").at(-1)||"未选择"}
  addFiles(to:VfsNode[],nodes:VfsNode[]){
    const current=new Set(to.map(n=>n.uri))
    for(const node of nodes) if(!current.has(node.uri)) { to.push(node);current.add(node.uri) }
  }
  async file(uri:string,signal?:AbortSignal) {
    signal?.throwIfAborted()
    let item=this.node(uri)
    if(!item) {
      item=await this.api.get("vfs.resolve",{uri},signal)
      signal?.throwIfAborted()
      this.addFiles(this.files,[item])
      this.pinned.set(item.uri,item)
    }
    return item
  }
  mount() {
    put($("#root"),h`<nav id="rail" aria-label="一级导航"></nav><div class="shell"><header id="top"></header><main id="main">${Object.keys(pages).map(k=>h`<section id="page-${k}" class="page" data-scroll="${k}" hidden></section>`)}</main></div>`)
  }
  header() {
    if(active!==this) return
    put($("#rail"),h`<button class="brand" data-act="nav" data-id="projects" aria-label="证枢"><img src="./brand.svg" alt=""></button>
    ${(Object.entries(pages) as [Route,string][]).map(([key,label],i)=>h`<button type="button" title="${label} · Alt ${i+1}" data-act="nav" data-id="${key}" class="rail-btn ${this.page===key?"selected":""}" aria-current="${this.page===key?"page":"false"}">${icon(key,21)}<span>${label}</span>
      ${((key==="process"&&this.busy.length>0)||(key==="bench"&&this.pending.length>0))&&h`<i></i>`}</button>`)}
      <span class="rail-foot" title="本机只读连接">${icon("shield",18)}</span>`)
    put($("#top"),h`<div class="wordmark">证枢 <span>ForenDock</span></div><div class="divider"></div>
      <button class="case-select" data-act="case-switch">${icon("projects",17)}<strong>${this.status.name}</strong>${icon("down",13)}</button>
      <span class="spacer"></span><button class="quick" data-act="search">${icon("search")}<span>搜索检材、线索与赛题</span><kbd>⌘ K</kbd></button>
      <span class="connection ${this.online?"":"offline"}" title="${desktopMode}"><i></i>${this.online?"本地已连接":"连接中断"}</span>
      <button class="inbox ib" data-act="human-inbox" title="人工协查" aria-label="人工协查">${icon("mail",19)}${this.pending.length>0&&h`<b>${this.pending.length}</b>`}</button>
      ${button("import","导入检材","upload","","primary")}`)
  }
  paint() {
    if(active!==this) return
    this.header()
    const panel=this.panels[this.page]
    const el=$("#page-"+this.page)
    mount(el,panel.render())
    if(this.page!=="bench"||this.work.right!=="console")this.work.terminal.cancel()
    if(this.page==="bench"&&this.work.tab==="file")this.work.viewer.sync()
  }
  async go(page:Route) {
    if(active!==this) return
    if(page!=="bench")this.work.leave()
    if(page!=="questions")this.questionsPage.inquiry.cancel()
    if(page!=="lab")this.lab.orders.cancel()
    if(page!=="projects")this.hub.delivery.cancel()
    this.page=page
    hidePopup()
    for(const panel of document.querySelectorAll<HTMLElement>(".page")) panel.hidden=panel.id!=="page-"+page
    this.paint()
    await this.panels[page].refresh?.("nav")
    if(this.page===page) this.paint()
  }
  async reload(reason="edit") {
    await this.load()
    if(active!==this) return
    await this.panels[this.page].refresh?.(reason)
    this.paint()
  }
  schedule(reason:string) {
    if(this.scheduled!==undefined) return
    this.scheduled=window.setTimeout(()=>{
      this.scheduled=undefined
      if(active===this) void this.reload(reason).catch(e=>{if(active===this) toast(message(e),true)})
    },250)
  }
  async events(generation:number) {
    while(active===this && generation===serial) {
      try {
        const data=await this.api.get("events.poll",{after:this.seq,timeout:2})
        if(active!==this || generation!==serial) break
        if(!this.online){this.online=true;this.header()}
        this.seq=data.after
        if(!data.items.length) continue
        this.recent=[...data.items.reverse(),...this.recent].slice(0,120)
        for(const e of data.items) {
          if(e.kind==="REVIEW_UPDATED"&&e.payload.media){
            this.work.viewer.media.invalidate()
            this.work.find.invalidate()
          }
          if(e.kind==="INDEX_UPDATED"){
            this.work.invalidate()
            if(e.payload.withdrawn){
              this.work.mobile.invalidate()
              if(e.payload.withdrawn===this.work.db.uri)this.work.db.invalidate()
              this.paint()
            }
          }
          if(e.kind==="VFS_SYNC"&&typeof e.payload.superseded==="string"){
            this.pinned.delete(e.payload.superseded)
            this.work.clearPhotos()
          }
        }
        const jump=data.items.find(e=>e.kind==="FOCUS_ARTIFACT")
        if(jump){
          this.pendingJump=jump.payload as unknown as Jump
          if(this.prefs.values.follow_agent) {
            const target=this.pendingJump
            this.pendingJump=undefined
            void this.jump(target).catch(e=>{if(active===this)toast(message(e),true)})
          }else toast("Agent 发来了定位，已保留当前视图")
        }
        this.schedule("events")
      } catch {
        if(active!==this||generation!==serial) break
        this.online=false; this.header()
        try {
          const status=await new Client().get("case.status",{})
          if(active!==this||generation!==serial)return
          if(status.project!==this.api.project||status.seq<this.seq) {
            this.seq=0
            await connect(status.project)
            return
          }
        } catch { /* retain the current view during a short daemon restart */ }
        await new Promise(r=>setTimeout(r,1200))
      }
    }
  }
  async jump(ref:Jump){
    if(active!==this) return
    if(ref.view==="vm"){
      this.lab.mode="vm"
      this.lab.selected=ref.node||""
      await this.go("lab")
      return
    }
    if(await this.work.open(ref)&&active===this)await this.go("bench")
  }
  async track(track:Track) {
    this.work.setTrack(track)
    await this.go("bench")
  }
  async bind(ref:Ref) {
    this.reference=ref
    if(ref.track && ref.track!==this.question?.track) {
      const match=this.questions.find(q=>q.track===ref.track && q.state==="OPEN")
      if(match) this.qid=match.qid
    }
    this.questionsPage.bind(ref,ref.candidate)
    await this.go("questions")
  }
  ref(entity:Entity):Ref {
    const data=entity.data
    if(entity.type==="timeline"&&data.origin==="mobile"){
      const loc=data.locator as Record<string,unknown>
      const table=loc.table as string|undefined
      const line=loc.line as number|undefined
      return {uri:entity.uri,track:entity.track,table,line,offset:table?undefined:entity.offset,
        text:entity.name+" · "+data.label+" · "+data.raw,
        candidate:data.path?String(data.raw):undefined,
        evidence:data.path?{kind:"mobile",run_id:data.run_id,obs_id:data.obs_id,path:data.path}:undefined}
    }
    return {uri:entity.uri,track:entity.track,entity:entity.id,offset:entity.offset,line:entity.line,
      clock:entity.type==="capture"?{first:String(entity.data.first_epoch??""),last:String(entity.data.last_epoch??"")}:undefined,
      text:entity.type==="timeline"?`${entity.relative||entity.name} · ${entity.data.label} · ${entity.data.raw}`:
        `${entity.relative||entity.name} · ${entity.type} @ ${entity.line?("L"+entity.line):entity.offset}`}
  }
  pointer(ref?:Ref){
    if(!ref)return {}
    return {uri:ref.uri,offset:ref.offset,line:ref.line,table:ref.table,entity:ref.entity}
  }
  qidPicker(){
    return h`<label>关联赛题<select name="qid">${option("","独立记录")}
      ${this.questions.map(q=>option(q.qid,q.qid+" · "+q.text))}</select></label>`
  }
  menu(ref:Ref,x:number,y:number) {
    this.reference=ref
    popup(h`<strong>${ref.text}</strong>${button("agent-ref","@ 发给 Agent","send")}
      ${button("pin-ref","钉入黑板","pin")}${button("bind-ref","绑定到赛题","evidence")}${button("copy","复制 VFS 指针","copy",ref.uri)}`,x,y)
  }
  async searchResults(keyword:string) {
    const rev=++this.quickRevision
    const term=keyword.trim().toLowerCase()
    const matches=(text:string)=>text.toLowerCase().includes(term)
    let items=this.files.filter(n=>matches(n.relative||n.name))
    let clues=this.clues
    if(term && (this.moreFiles!==null || this.clues.length>=60)) {
      const result=await Promise.all([this.api.page("vfs.list",{filter:term},16),this.api.page("clue.list",{filter:term},8)])
      if(rev!==this.quickRevision || active!==this || !document.querySelector("#modal[open] #search-results"))return
      items=result[0].items
      clues=result[1].items
    }
    this.quickClues=clues
    const hits=[...items.slice(0,16).map(n=>button("open-file",n.relative||n.name,"file",n.uri)),
      ...clues.filter(c=>c.uri&&matches(c.text)).slice(0,8).map(c=>button("locate-clue",c.text,"pin",c.id)),
      ...this.questions.filter(q=>matches(q.qid+q.text)).slice(0,12).map(q=>button("goto-question",q.qid+"  "+q.text,"questions",q.qid))]
    put($("#search-results"),h`${hits.length?hits:"未找到匹配项"}`)
  }
  async showOutput(title:string,value:unknown,path?:string|null){
    modal(title,h`<pre class="readout">${typeof value==="string"?value:pretty(value)}</pre>
    ${path&&h`<div class="pathbox"><code>${path}</code>${ib("copy","复制文件路径","copy",path)}</div>`}`,true)
  }
  async export(format:string) {
    const result=await this.api.call("report.export",{format})
    await this.showOutput("导出完成",["已写入 "+result.data.file,...result.hints].join("\n"),result.artifact_path)
  }
  async action(action:string,id:string,v:Values,el:HTMLElement) {
    switch(action) {
      case "nav": await this.go(id as Route);return
      case "open-tools": case "open-skills":
        this.settings.tab=action==="open-tools"?"tools":"skills";await this.go("settings");return
      case "open-review": this.work.left="review";await this.go("bench");return
      case "open-micro": this.work.tab="micro";await this.go("bench");return
      case "close-modal": closeModal();return
      case "copy": await copy(id);return
      case "host-copy":{
        const status=el.closest(".host-config")?.querySelector('[role="status"]')
        await copy(id)
        if(status&&active===this)status.textContent="已复制"+el.title.replace(/^复制/,"")
        return
      }
      case "export": await this.export(id||this.prefs.values.export_format);return
      case "import": {
        modal("导入本地检材",h`<form data-form="do-import" class="stack">
          <p class="notice">${icon("shield")} 只读登记原始路径。修复、解析产物写入当前案件的 derived 目录。</p>
          <label>文件或目录的绝对路径<div class="row"><input id="import-path" name="path" placeholder="/Users/…/evidence" required autofocus>${chooseEvidence&&button("choose-path","浏览","folder")}</div></label>
          <div class="pathbox">外部工具回流目录<code>${this.prefs.case_root}/imports</code>${ib("copy","复制","copy",this.prefs.case_root+"/imports")}</div>
          <footer>${button("close-modal","取消")}${submit("开始只读导入","upload")}</footer></form>`);return
      }
      case "choose-path": {
        const path=await chooseEvidence?.postMessage("open")
        if(path) $<HTMLInputElement>("#import-path").value=path
        return
      }
      case "do-import": {
        if(!/^(?:\/|[a-zA-Z]:[\\/])/.test(v.path)) throw new Error("请使用本机绝对路径")
        const job=await this.api.get("case.import",{path:v.path})
        closeModal();toast("已加入处理队列 · "+job.name)
        await this.load();await this.go("process");return
      }
      case "case-switch": {
        await this.hub.refresh()
        const rect=el.getBoundingClientRect()
        popup(h`<strong>切换工作区</strong>${this.hub.projects.filter(p=>!p.archived).map(p=>button("project-open",p.name,p.id===this.api.project?"check":"folder",p.id))}
          <hr>${button("nav","管理全部项目","projects","projects")}`,rect.x,rect.bottom+6)
        return
      }
      case "search":
        modal("快速定位",h`<input id="quick-search" data-input="quick" placeholder="检材名、已挂接线索、题号或题干" autocomplete="off" autofocus>${button("find-all","在全案字段中查找","search","","small")}<div id="search-results"></div>`)
        await this.searchResults("");return
      case "find-all":{
        const term=document.querySelector<HTMLInputElement>("#quick-search")?.value??""
        closeModal()
        this.work.find.preset(term)
        this.work.tab="find"
        await this.go("bench")
        return
      }
      case "quick": await this.searchResults(id);return
      case "human-review-save":{
        const result=await this.api.get("human.review",{question:v.question,qid:v.qid||undefined,
          uris:v.uris?.split("\n").map(x=>x.trim()).filter(Boolean)})
        closeModal()
        this.work.humanId=result.id
        this.work.tab="human"
        await this.load()
        await this.go("bench")
        return
      }
      case "job-media":{
        const job=await this.api.get("job.get",{id})
        if(job.origin!=="media"||!job.uri)throw new Error("请选择媒体识别任务")
        return this.jump({uri:job.uri,view:"media",mediaJob:id})
      }
      case "job-logical":{
        const job=await this.api.get("job.get",{id})
        if(job.origin!=="logical_disk"||!job.uri)throw new Error("请选择逻辑镜像作业")
        await this.jump({uri:job.uri,view:"hex"})
        if(active===this&&this.page==="bench"&&this.work.tab==="file"&&this.work.viewer.uri===job.uri)
          await this.work.viewer.disk.open(job.uri,id)
        return
      }
      case "job-investigation":{
        const job=await this.api.get("job.get",{id})
        if(job.origin!=="investigation"||!job.qid)throw new Error("请选择调查作业")
        this.qid=job.qid
        this.questionsPage.filter=""
        this.questionsPage.inquiry.select(job.qid,id)
        await this.go("questions")
        return
      }
      case "human-inbox":
        if(id&&!this.humans.some(c=>c.id===id))this.humans.push(await this.api.get("human.get",{id}))
        this.work.humanId=id||this.pending.find(c=>c.qid===this.qid)?.id||this.pending[0]?.id||""
        this.work.tab="human";await this.go("bench");return
      case "goto-question":
        closeModal();this.qid=id;this.questionsPage.filter="";await this.go("questions");return
      case "open-file": closeModal();await this.jump({uri:id});return
      case "locate-clue":case "locate-task":{
        const items=action==="locate-clue"?[...this.clues,...this.quickClues]:this.tasks
        const ref=items.find(row=>row.id===id)
        if(!ref?.uri)throw new Error("引用不存在")
        closeModal()
        if(ref.qid)this.qid=ref.qid
        await this.jump({uri:ref.uri,...ref.location})
        return
      }
      case "track": await this.track(id as Track);return
      case "pin-ref":
        modal("钉入线索黑板",h`<form class="stack" data-form="save-clue">
          ${this.reference&&h`<div class="notice">${icon("evidence")}${this.name(this.reference.uri)}</div>`}
          <label>线索内容<textarea required name="text" autofocus rows="4" placeholder="记录观察、证据位置或归档口令">${this.reference?.text||""}</textarea></label>
          ${this.qidPicker()}
          ${field("分类","tag","观察")}
          <small>分类填“密码”或“口令”时，会自动尝试只读解锁待复核加密 ZIP 并派生入库。</small>
          <footer>${submit("钉入本案黑板","pin")}</footer></form>`);return
      case "save-clue": {
        const saved=await this.api.get("clue.add",{text:v.text,tag:v.tag||"观察",qid:v.qid||undefined,...this.pointer(this.reference)})
        const count=saved.unlocked_jobs?.length||0
        if(count)this.work.invalidate()
        closeModal()
        toast(count?`已钉入黑板并自动解锁 ${count} 个加密归档`:"已钉入本案黑板")
        await this.reload();return
      }
      case "bind-ref": if(this.reference) await this.bind(this.reference);return
      case "agent-ref": if(this.reference) await this.work.compose(this.reference);return
      case "refresh": await this.reload();toast("已刷新当前案件");return
      case "watch-job":
        this.processing.selected=id
        this.processing.filter=""
        await this.load()
        await this.go("process")
        return
      case "more-files": {
        if(this.moreFiles!==null) {
          const data=await this.api.page("vfs.list",{cursor:this.moreFiles},160)
          this.addFiles(this.files,data.items);this.moreFiles=data.next;this.paint()
        }
        return
      }
    }
    if(action.startsWith("project-")||action==="demo") return this.hub.act(action,id,v,el)
    await this.panels[this.page].act?.(action,id,v,el)
  }
}

export const trackButtons=(stats:Stats,current?:Track,action="track")=>h`<div class="tracks">${tracks.map(track=>h`<button type="button" class="track ${track===current?"on":""}" data-act="${action}" data-id="${track}">
  ${icon(track,19)}<span>${trackName[track]}</span><b>${stats.tracks[track]}</b></button>`)}</div>`
