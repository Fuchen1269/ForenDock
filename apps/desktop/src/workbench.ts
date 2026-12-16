import type {Desk,Jump,Ref,Values,Panel} from "./desk.js"
import type {VfsNode,Track,HumanCard} from "./protocol.js"
import {CaseTerminal,hostConfig} from "./terminal.js"
import {SearchPane} from "./search.js"
import {Analysis} from "./analysis.js"
import {Timeline} from "./timeline.js"
import {Viewer} from "./viewer.js"
import {Micro} from "./micro.js"
import {StructurePane} from "./structure.js"
import {MobilePane} from "./mobile.js"
import {DatabasePane} from "./database.js"
import {h,put,icon,button,ib,empty,fileIcon,fileOpts,option,options,badge,submit,message,modal,closeModal,toast,
  stateBadge,hosts,short,time,$} from "./ui.js"

const tabs={analysis:"赛道解析",mobile:"移动研判",timeline:"时间线",find:"全案检索",file:"文件",sql:"SQLite",micro:"微工具",human:"协查"}
const tabIcons={analysis:"layers",mobile:"mobile",timeline:"clock",find:"search",file:"hash",sql:"db",micro:"tools",human:"eye"}

export class Workbench implements Panel {
  app:Desk
  analysis:Analysis
  readonly find:SearchPane
  timeline:Timeline
  viewer:Viewer
  db:DatabasePane
  micro:Micro
  readonly mobile:MobilePane
  readonly structure:StructurePane
  private activeTab:keyof typeof tabs="analysis"
  private opening?:AbortController
  uri=""
  filter=""
  private remote:VfsNode[]=[]
  private searchAfter:number|null=null
  private searchVersion=0
  left="clue"
  right="tasks"
  humanId=""
  pictures=new Map<string,string>()
  private failedPictures=new Map<string,string>()
  private photoRequest?:AbortController
  private pick:VfsNode[]=[]
  private nextImage:number|null=null
  readonly terminal:CaseTerminal
  constructor(app:Desk){
    this.app=app
    this.terminal=new CaseTerminal(app)
    this.analysis=new Analysis(app)
    this.find=new SearchPane(app)
    this.timeline=new Timeline(app)
    this.db=new DatabasePane(app)
    this.viewer=new Viewer(app)
    this.micro=new Micro(app)
    this.mobile=new MobilePane(app)
    this.structure=new StructurePane(app)
  }
  get tab(){return this.activeTab}
  set tab(value:keyof typeof tabs){
    this.opening?.abort()
    this.selectTab(value)
  }
  private selectTab(value:keyof typeof tabs){
    this.structure.close()
    if(this.activeTab==="find"&&value!=="find")this.find.cancel()
    if(this.activeTab==="analysis"&&value!=="analysis")this.analysis.cancel()
    if(this.activeTab==="timeline"&&value!=="timeline")this.timeline.cancel()
    if(this.activeTab==="mobile"&&value!=="mobile")this.mobile.cancel()
    if(this.activeTab==="sql"&&value!=="sql")this.db.cancel()
    if(this.activeTab==="file"&&value!=="file")this.viewer.suspend()
    if(this.activeTab==="human"&&value!=="human")this.clearPhotos()
    this.activeTab=value
  }
  leave(){
    this.structure.close()
    this.opening?.abort()
    this.analysis.cancel()
    this.find.cancel()
    this.mobile.cancel()
    this.timeline.cancel()
    this.db.cancel()
    this.viewer.suspend()
    this.clearPhotos()
  }
  async open(ref:Jump){
    // A VFS lookup outside the loaded page can finish after a newer, cached file.
    this.opening?.abort()
    const request=this.opening=new AbortController(),signal=request.signal
    try{
      const n=await this.app.file(ref.uri,signal)
      if(signal.aborted)return false
      this.uri=n.uri
      if(ref.view==="pcap"){
        this.selectTab("analysis")
        this.analysis.select("network_pcap","",n.uri)
      }else if(ref.view==="sqlite"||(!ref.view&&n.kind==="sqlite"&&ref.offset===undefined)){
        this.selectTab("sql")
        await this.db.open(n.uri,ref.table,ref.line,ref.commit)
      }else{
        this.selectTab("file")
        await this.viewer.open(ref,n,signal)
      }
      return !signal.aborted
    }catch(e){
      if(signal.aborted)return false
      throw e
    }finally{
      if(this.opening===request)this.opening=undefined
    }
  }
  setTrack(track:Track,kind="",uri=""){
    this.tab="analysis"
    this.analysis.select(track,kind,uri)
  }
  get currentUri(){
    if(this.tab==="sql")return this.db.uri
    if(this.tab==="file")return this.viewer.uri
    if(this.tab==="analysis"&&this.analysis.uri)return this.analysis.uri
    return this.uri
  }
  async locateActivity(run:string,obs:string){
    this.tab="mobile"
    await this.mobile.locateActivity(run,obs)
  }
  async showPlaces(){
    this.tab="timeline"
    await this.timeline.showPlaces()
  }
  async refresh(reason:string) {
    if(this.tab==="file"&&this.viewer.media.active)await this.viewer.media.update()
    if(this.tab==="file"&&this.viewer.disk.active)await this.viewer.disk.update()
    if(this.tab==="find"&&this.app.page==="bench")await this.find.refresh(reason)
    if(this.tab==="mobile"&&this.app.page==="bench")await this.mobile.refresh(reason)
    if(this.tab==="timeline"&&(reason!=="events"||this.timeline.dirty||this.timeline.outdated)){
      await this.timeline.load()
    }
    if(this.tab==="analysis"&&(reason!=="events"||this.app.stats.total!==this.indexCount||this.app.busy.length)){
      await this.analysis.load()
      this.indexCount=this.app.stats.total
    }
    if(this.filter&&this.app.moreFiles!==null)await this.filterFiles()
    if(this.tab==="sql"&&!this.opening&&!this.db.busy)await this.db.syncScan()
    if(this.tab==="sql"&&!this.opening&&!this.db.busy&&reason!=="events")await this.db.listDatabases()
    if(this.tab==="sql"&&!this.opening&&!this.db.busy&&!this.db.uri&&this.db.sources.length)await this.db.open(this.db.sources[0].uri)
    if(this.tab==="human"&&this.app.page==="bench") await this.photos()
  }
  private indexCount=-1
  invalidate(){this.find.invalidate();this.viewer.disk.invalidate();this.viewer.media.invalidate();this.structure.close();this.indexCount=-1;this.timeline.invalidate();this.mobile.dirty=true}
  clearPhotos(){
    this.photoRequest?.abort()
    this.photoRequest=undefined
    for(const url of this.pictures.values())URL.revokeObjectURL(url)
    this.pictures.clear()
    this.failedPictures.clear()
  }
  get human(){return this.app.humans.find(c=>c.id===this.humanId)||this.app.pending[0]||this.app.humans[0]}
  async photos(){
    this.photoRequest?.abort()
    const {signal}=this.photoRequest=new AbortController()
    const card=this.human
    this.failedPictures.clear()
    for(const [uri,url] of this.pictures) if(!card?.uris.includes(uri)) {
      URL.revokeObjectURL(url);this.pictures.delete(uri)
    }
    if(!card||card.kind==="text"){this.clearPhotos();return}
    for(const uri of card.uris){
      if(this.pictures.has(uri))continue
      try{
        const n=await this.app.file(uri,signal)
        const url=await this.app.api.image(uri,n.kind,signal)
        if(!signal.aborted&&this.human?.id===card.id)this.pictures.set(uri,url)
        else URL.revokeObjectURL(url)
      }catch(e){
        if(!signal.aborted)this.failedPictures.set(uri,message(e))
      }
      if(signal.aborted)return
    }
  }
  rowMenu(kind:string,index:number,x:number,y:number){
    const d=this.app
    if(kind==="timeline"){
      const event=this.timeline.items[index]
      if(event)d.menu(d.ref(event),x,y)
      return
    }
    if(kind==="entity"||kind==="edr"){
      const e=(kind==="edr"?this.analysis.series:this.analysis.entries)[index]
      if(e)d.menu(d.ref(e),x,y)
      return
    }
    if(kind==="sql"){
      d.menu({uri:this.db.uri,table:this.db.table,line:index,text:`${d.name(this.db.uri)} · ${this.db.table} · 第 ${index} 行`},x,y)
      return
    }
    if(kind==="hex"||kind==="text"){
      const offset=kind==="hex"?index:this.viewer.positions[index]
      const line=kind==="text"&&this.viewer.line?this.viewer.line+index:undefined
      const where={line,offset}
      const pos=line?"第 "+line+" 行":"0x"+offset.toString(16)
      d.menu({uri:this.viewer.uri,...where,text:d.name(this.viewer.uri)+" · "+pos},x,y)
    }
  }
  async compose(ref:Ref){
    this.app.reference=ref
    modal("@ 引用发给 Agent",h`<form class="stack" data-form="work-send" data-id="${ref.uri}">
      <div class="notice">${icon("file")}${ref.text}</div>
      <label>本案宿主<select name="host">${options(hosts,this.app.prefs.values.agent)}</select></label>
      ${this.app.qidPicker()}
      <label>分析任务<textarea required name="text" rows="4" autofocus>请复核 ${ref.text}，给出可定位的证据与计算过程。</textarea></label>
      <small>仅加入此案件的协作队列，由已配置的宿主读取。</small><footer>${submit("加入协作队列","send")}</footer></form>`)
  }
  file(n:VfsNode){
    const notes:Record<string,string>={repair:"已派生修复",extension_mismatch:"扩展名与签名不符",review:"待复核",warning:"解析提示",trailing_data:"尾部附加"}
    return h`<button class="tree-file ${this.currentUri===n.uri?"on":""}" title="${n.relative||n.name}" data-act="open-file" data-id="${n.uri}" data-ref="${n.uri}">
      ${icon(fileIcon(n.kind),15)}<span class="clip">${n.name}</span>
      ${n.badges?.length?h`<i title="${n.badges.map(b=>notes[b]||b).join(" · ")}">${icon("warn",13)}</i>`:
        h`<small>${n.kind!=="unknown"&&n.kind.toUpperCase()}</small>`}</button>`
  }
  async filterFiles(append=false){
    const seq=++this.searchVersion
    if(!this.filter || this.app.moreFiles===null)return
    const limit=append?100:Math.max(100,this.remote.length)
    const page=await this.app.api.page("vfs.list",{filter:this.filter,cursor:append?this.searchAfter||0:0},limit)
    if(seq!==this.searchVersion)return
    if(!append)this.remote=[]
    this.app.addFiles(this.remote,page.items)
    this.searchAfter=page.next
  }
  tree(){
    const d=this.app
    const remote=this.filter&&d.moreFiles!==null
    const filtered=remote?this.remote:d.files.filter(n=>((n.relative||n.name)+" "+n.kind).toLowerCase().includes(this.filter.toLowerCase()))
    return h`<div class="file-tree">
      <header><h3>检材目录 ${badge(d.totalFiles)}</h3>${ib("import","导入检材","plus")}</header>
      <div class="searchbox">${icon("search",14)}<input id="file-search" type="search" placeholder="按文件名或类型查找" data-input="work-filter" value="${this.filter}"></div>
      <div class="tree-scroll" data-scroll="tree-${this.filter}">
        ${["raw_evidence","derived"].map(area=>{
          const files=filtered.filter(n=>n.area===area)
          if(!files.length)return h``
          const groups=new Map<string,VfsNode[]>()
          for(const n of files){
            const group=n.relative?.includes("/")?n.relative.split("/").slice(0,-1).join("/"):""
            if(!groups.has(group))groups.set(group,[])
            groups.get(group)!.push(n)
          }
          return h`<details open data-state="tree-${area}-${this.filter}"><summary>${icon("chevron",13)}${icon(area==="derived"?"layers":"locked",15)}${area==="derived"?"派生文件":"只读原件"}<small>${files.length}</small></summary>
            ${Array.from(groups).filter(([g])=>g).sort(([a],[b])=>a.localeCompare(b)).map(([g,items])=>h`<details class="subfolder" data-state="tree-${g}-${this.filter}" ${(this.filter||items.some(i=>i.uri===this.currentUri))&&"open"}>
            <summary title="${g}">${icon("chevron",12)}${icon("folder",15)}<span class="clip">${g}</span><small>${items.length}</small></summary>${items.map(n=>this.file(n))}</details>`)}
            ${(groups.get("")||[]).sort((a,b)=>a.name.localeCompare(b.name)).map(n=>this.file(n))}
          </details>`
        })}
        ${!filtered.length&&empty(d.busy.length?"正在登记…":"无匹配文件","","folder")}
        ${(remote?this.searchAfter:d.moreFiles)!==null&&button(remote?"work-more":"more-files","加载更多检材","down","","small full")}
      </div></div>`
  }
  board(){
    const d=this.app
    return h`<div class="blackboard"><header><div class="tabs">
      <button class="${this.left==="clue"?"active":""}" data-act="board-tab" data-id="clue">线索黑板 <small>${d.clues.length}</small></button>
      <button class="${this.left==="review"?"active":""}" data-act="board-tab" data-id="review">复核 <small>${d.reviews.filter(r=>r.status==="pending").length}</small></button>
      </div>${ib("board-new","新建线索","plus")}</header>
      <div class="board-list" data-scroll="board-${this.left}">
      ${this.left==="clue"?d.clues.length?d.clues.map(c=>h`<div class="clue"><header>${badge(c.tag,"green")}<small>${time(c.ts)}</small>${ib("clue-remove","删除线索","close",c.id)}</header><p>${c.text}</p>
        ${c.qid&&button("goto-question",c.qid,"questions",c.qid,"small subtle")}
        ${c.uri&&button("locate-clue",short(d.name(c.uri),22),"target",c.id,"small subtle")}</div>`):empty("还没有线索","右键检材或数据行钉入此处。","pin"):
        d.reviews.length?d.reviews.map(r=>h`<div class="clue"><header>${stateBadge(r.status)}${ib("review-edit","更新复核记录","edit",r.id)}</header><p>${r.reason}</p>${r.note&&h`<small>${r.note}</small>`}
          ${button("open-file",short(d.name(r.uri),22),"file",r.uri,"subtle small")}
          ${r.reason.includes("ZIP")&&button("archive-prompt","解压 ZIP","archive",r.uri,"small")}</div>`):empty("没有复核项","","check")}
      </div></div>`
  }
  humanView(card?:HumanCard){
    const d=this.app
    return h`<div class="bench-section">
      <div class="bench-filters row">
        <select aria-label="协查队列" data-change="human-select">${d.humans.map(c=>option(c.id,(c.qid||"识图")+" · "+c.question,card?.id))}</select>
        ${button("human-text","文字复核","mail","","small")}
        ${button("human-new","发起识图","plus","","small primary")}
      </div>
      <div class="bench-scroll" data-scroll="human-${card?.id}">
        ${card?h`<article class="finding">
          <header>${stateBadge(card.state)}<code>${card.qid||card.id}</code></header>
          <h2>${card.question}</h2>
          ${card.kind==="text"?h`<div class="row wrap-row human-text">
            ${badge("文字复核","blue")}
            ${card.investigation&&button("job-investigation","查看调查与候选","questions",card.investigation,"small")}
            ${card.uris.map(uri=>button("open-file",short(d.name(uri),40),"file",uri,"small subtle"))}
          </div>`:h`<div class="photo-compare ${card.uris.length>1&&"multi"}">
            ${card.uris.map((uri,i)=>h`<figure><div class="photo">
              ${this.pictures.has(uri)?h`<img src="${this.pictures.get(uri)}" alt="${d.name(uri)}">`:this.failedPictures.get(uri)||"正在读取本机图片…"}
            </div><figcaption class="row">${badge(i===0?"主图":"对照 "+i)}
              <button class="filelink clip grow" data-act="open-file" data-id="${uri}" title="${d.name(uri)}">${d.name(uri)}</button>
              ${this.pictures.has(uri)&&ib("human-zoom","放大图片","search",uri)}</figcaption></figure>`)}
          </div>`}
          ${card.state==="WAITING_HUMAN"?h`<form class="stack" data-form="human-respond" data-keep="human-${card.id}" data-id="${card.id}">
            <label>人工观察<textarea name="text" id="human-response" placeholder="${card.kind==="text"?"写明复核结论与依据":"输入图片中的编号或观察结果"}" required rows="3"></textarea></label>
            <div class="row">${submit("确认并唤醒","send")}${button("human-cancel","取消协查","",card.id)}</div></form>`:
            card.text&&h`<blockquote>${card.text}</blockquote>${card.qid&&!card.investigation&&button("human-answer","带到答题卡","questions",card.id,"primary")}`}
        </article>`:empty("暂无协查","选择本案图片发起协查，或等待 fdock ask-human。","eye")}
      </div></div>`
  }
  rightBar(){
    const d=this.app
    const host=d.prefs.values.agent
    return h`<aside class="bench-right">
      <div class="assist-head">
        <header><h3>${icon("terminal",17)} Agent 协作</h3>${ib("agent-config","生成宿主命令与 MCP 配置","settings")}</header>
        <div class="row"><select class="fit" aria-label="Agent 宿主" data-change="work-host">${options(hosts,host)}</select>
          <label class="switch"><input type="checkbox" data-change="work-follow" ${d.prefs.values.follow_agent&&"checked"}><i></i>视角跟随</label>
        </div>
        ${d.pendingJump&&button("jump-pending","查看 Agent 定位","target","","small full tinted")}
      </div>
      <div class="coop-questions">
        <header><h3>赛题协同 <small>${d.submitted} / ${d.questions.length}</small></h3>${ib("nav","打开赛题看板","go","questions")}</header>
        <div data-scroll="co-questions">
        ${d.questions.length?d.questions.map(q=>h`<button class="q-brief ${q.qid===d.qid?"on":""}" data-act="goto-question" data-id="${q.qid}" title="${q.text}"><b>${q.qid}</b><span class="clip">${q.text}</span>${stateBadge(q.state)}</button>`):
          button("nav","前往导入赛题","plus","questions","small subtle")}
        </div>
      </div>
      <div class="tabs">
        <button data-act="right-tab" data-id="tasks" class="${this.right==="tasks"?"active":""}">任务队列 <small>${d.tasks.filter(t=>t.host===host&&t.state==="QUEUED").length}</small></button>
        <button data-act="right-tab" data-id="console" class="${this.right==="console"?"active":""}">fdock 终端</button>
      </div>
      ${this.right==="tasks"?h`<div class="assist-body" data-scroll="tasks">
        ${d.tasks.filter(t=>t.host===host).length?d.tasks.filter(t=>t.host===host).map(t=>h`<article class="task">
          <header>${stateBadge(t.state)} <small>${time(t.ts)}</small>${["QUEUED","RUNNING"].includes(t.state)&&ib("task-cancel","取消任务","close",t.id)}</header>
          <p>${t.text}</p>${t.qid&&button("goto-question",t.qid,"questions",t.qid,"small subtle")}
          ${t.investigation&&button("job-investigation","调查进度","search",t.investigation,"small")}
          ${t.uri&&button("locate-task",d.name(t.uri),"target",t.id,"subtle small")}
        </article>`):empty("等待任务","引用证据发送给本案宿主，或在终端运行 fdock 命令。","send")}
        </div>
        <form class="composer" data-form="work-send" data-keep="composer-${host}">
          <textarea name="text" id="composer" rows="3" placeholder="添加分析任务…" required></textarea>
          <div class="row">${this.currentUri?button("work-reference","引用当前文件","evidence",this.currentUri,"small subtle"):h`<small>本地队列</small>`}
          ${submit("发送","send","small primary")}</div>
        </form>`:this.terminal.render()}
    </aside>`
  }
  render(){
    const sides=this.tab==="mobile"?this.mobile.sides:undefined
    return h`<div class="bench">
      <aside class="bench-left">${sides?sides.left():h`${this.tree()}${this.board()}`}</aside>
      <div class="bench-center">
        <div class="tabs primary-tabs">${(Object.keys(tabs) as (keyof typeof tabs)[]).map(k=>h`<button class="${this.tab===k?"active":""}" data-act="work-tab" data-id="${k}">${icon(tabIcons[k])}${tabs[k]}${k==="human"&&this.app.pending.length>0&&badge(this.app.pending.length,"amber")}</button>`)}</div>
        ${this.tab==="file"?this.viewer.render():this.tab==="analysis"?this.analysis.render():this.tab==="timeline"?this.timeline.render():
          this.tab==="find"?this.find.render():this.tab==="mobile"?this.mobile.render():this.tab==="sql"?this.db.render():this.tab==="micro"?this.micro.render():this.humanView(this.human)}
      </div>
      ${this.viewer.media.active?this.viewer.media.right():this.tab==="timeline"&&this.timeline.mapping?this.timeline.right():
        this.viewer.disk.active?this.viewer.disk.right():this.structure.active?this.structure.render():sides&&!sides.assist?sides.right():this.rightBar()}
    </div>`
  }
  async archivePrompt(uri:string,signal?:AbortSignal){
    const node=await this.app.file(uri)
    signal?.throwIfAborted()
    if(node.kind!=="zip")throw new Error("请选择本案 ZIP 文件")
    modal("解压选定归档",h`<form class="stack" data-form="archive-open" data-id="${node.uri}" autocomplete="off">
      <strong>${node.name}</strong><code>${node.sha256}</code>
      <p class="note">仅用于本次解压。校验全部成员后保存独立派生件，自动解析并记录来源。</p>
      <label>已知口令<input type="password" name="password" autocapitalize="off" autocomplete="new-password" required autofocus></label>
      <footer>${button("close-modal","取消")}${submit("解压并索引","archive")}</footer>
    </form>`)
  }
  private async imagePage(cursor:number){
    const data=await this.app.api.page("vfs.list",{cursor,kinds:["jpeg","png","bmp","gif"]},80)
    this.nextImage=data.next
    this.app.addFiles(this.pick,data.items.filter(n=>n.size<=32*1024**2&&!n.badges?.includes("repair")))
  }
  async askText(qid=""){
    modal("人工文字复核",h`<form class="stack" data-form="human-review-save">
      <label>关联赛题<select name="qid">${option("","独立协查") }${this.app.questions.map(q=>option(q.qid,q.qid+" · "+q.text,qid))}</select></label>
      <label>需要确认的内容<textarea name="question" required rows="3" placeholder="说明冲突、疑点和本次要核对的范围"></textarea></label>
      <label>可选证据指针<textarea name="uris" rows="2" placeholder="可留空，或每行填写一个本案 vfs:// 指针"></textarea></label>
      <footer>${submit("发起文字协查","mail")}</footer></form>`)
  }
  async ask(qid?:string){
    const d=this.app
    const q=d.questions.find(q=>q.qid===qid)??d.questions.find(q=>q.qid===d.qid&&q.track==="ai_forensics")??d.questions.find(q=>/识读/.test(q.text))
    this.pick=d.files.filter(n=>fileIcon(n.kind)==="image"&&n.size<=32*1024**2&&!n.badges?.includes("repair"))
    await this.imagePage(0)
    if(!this.pick.length&&this.nextImage===null)throw new Error("请先导入可预览的本案图片")
    const initial=this.pick.find(n=>q?.text.includes(n.name))||this.pick.find(n=>n.uri===this.uri)||this.pick[0]
    modal("发起图片协查",h`<form class="stack" data-form="human-ask">
      <label>主图 · 绑定答题证据<select name="uri" required data-picture>${fileOpts(this.pick,initial?.uri)}</select></label>
      <details class="fold"><summary>添加对照图（最多 3 张）</summary>
        <div class="stack-sm">${[1,2,3].map(i=>h`<label>对照 ${i}<select name="extra${i}" data-picture>
          ${option("","不添加")}${fileOpts(this.pick)}</select></label>`)}</div>
      </details>
      ${this.nextImage!==null&&button("human-more","加载更多本案图片","down","","small")}
      <label>关联赛题<select name="qid">${option("","独立协查")}${d.questions.map(x=>option(x.qid,x.qid+" · "+x.text,q?.qid))}</select></label>
      <label>待确认内容<textarea name="question" rows="3" required>${q?.text||"请识读图片上的文字"}</textarea></label>
      <footer>${submit("创建协查","eye")}</footer>
    </form>`)
  }
  async act(a:string,id:string,v:Values,el:HTMLElement){
    const d=this.app,api=d.api
    if(a.startsWith("media-"))return this.viewer.media.act(a,id,v)
    if(a.startsWith("disk-"))return this.viewer.disk.act(a,id,v)
    if(a.startsWith("structure-"))return this.structure.act(a,id,v)
    if(["viewer-close","db-open","db-table","db-field","db-field-close","db-version","mobile-view","mobile-active-open"].includes(a))this.structure.close()
    if(a==="viewer-close"||a==="db-open")this.opening?.abort()
    if(a==="work-tab"||a==="viewer-close")this.db.closeField()
    if(/^(fact-|analysis-|edr-|clear-facts)/.test(a))return this.analysis.act(a,id,v)
    if(a.startsWith("work-find"))return this.find.act(a,id,v)
    if(a.startsWith("viewer-"))return this.viewer.act(a,id,v,el)
    if(a.startsWith("time-"))return this.timeline.act(a,id,v)
    if(a.startsWith("db-"))return this.db.act(a,id,v)
    if(a.startsWith("micro-"))return this.micro.act(a,id,v)
    if(a.startsWith("mobile-")&&this.tab==="mobile")return this.mobile.act(a,id,v,el)
    switch(a){
      case "work-tab":
        this.tab=id as keyof typeof tabs
        await this.refresh("tab");break
      case "work-filter":this.filter=id;this.remote=[];await this.filterFiles();break
      case "work-more":await this.filterFiles(true);break
      case "board-tab":this.left=id;break
      case "archive-prompt":await this.archivePrompt(id);return
      case "archive-open":{
        const request=api.get("archive.unlock",{uri:id,password:v.password})
        v.password=""
        closeModal()
        const job=await request
        await d.action("watch-job",job.id,{},el)
        return
      }
      case "right-tab":this.right=id;break
      case "board-new":d.reference=undefined;return d.action("pin-ref","",{},el)
      case "clue-remove":
        modal("移除线索",h`<p>仅移除所选线索，已登记的证据和作答记录会保留。</p><footer>${button("close-modal","取消")}${button("clue-delete","确认移除","trash",id,"danger")}</footer>`);return
      case "clue-delete":
        await api.get("clue.delete",{id});closeModal();await d.reload();return
      case "review-edit":{
        const item=d.reviews.find(r=>r.id===id)
        modal("人工复核",h`<form data-form="review-save" data-id="${id}" class="stack">
          <p>${item?.reason} · ${d.name(item?.uri)}</p>
          <label>处理状态<select name="status">${options({pending:"待复核",reviewed:"已复核",deferred:"暂缓"},item?.status)}</select></label>
          <label>观察记录<textarea name="note" rows="3">${item?.note}</textarea></label>
          <small>单独取得的明文副本可由本案 imports 目录自动纳管。</small><footer>${submit("保存")}</footer></form>`);return
      }
      case "review-save":await api.get("review.update",{id,status:v.status,note:v.note});closeModal();await d.reload();return
      case "human-select":this.humanId=id;await this.photos();break
      case "human-new":await this.ask();return
      case "human-zoom":{
        const url=this.pictures.get(id)
        if(url)modal(d.name(id),h`<div class="photo-zoom"><img src="${url}" alt="${d.name(id)}"></div>
          <footer>${button("open-file","查看原件","open",id)}${button("close-modal","返回协查","back","","primary")}</footer>`,true)
        return
      }
      case "human-more":{
        if(this.nextImage===null)return
        await this.imagePage(this.nextImage)
        if(!el.isConnected)return
        for(const input of document.querySelectorAll<HTMLSelectElement>("#modal [data-picture]")){
          put(input,h`${!input.required&&option("","不添加")}${fileOpts(this.pick,input.value)}`)
        }
        if(this.nextImage===null)el.remove()
        return
      }
      case "human-ask":{
        const uris=[v.uri,v.extra1,v.extra2,v.extra3].filter(Boolean)
        if(new Set(uris).size!==uris.length)throw new Error("主图和对照图不能重复")
        const card=await api.get("human.ask",{uris,qid:v.qid||undefined,question:v.question})
        this.humanId=card.id;closeModal();this.tab="human";await d.reload();return
      }
      case "human-text":return this.askText(d.qid)
      case "human-cancel":await api.get("human.cancel",{id});await d.reload();return
      case "human-respond":
        await api.get("human.respond",{id,text:v.text});toast("已唤醒等待方并钉入线索");await d.reload();return
      case "human-answer":{
        const card=d.humans.find(c=>c.id===id)
        if(card?.qid){
          d.qid=card.qid
          d.questionsPage.bind({uri:card.uris[0]??"",text:"人工协查 "+card.id},card.text)
          await d.go("questions")
        }
        return
      }
      case "work-follow":case "work-host":
        d.prefs=await api.get("settings.update",{patch:a==="work-host"?{agent:id}:{follow_agent:id==="true"}});break
      case "jump-pending":
        if(d.pendingJump){const target=d.pendingJump;d.pendingJump=undefined;await d.jump(target)}
        return
      case "agent-config":{
        const out=await api.get("agent.setup",{host:d.prefs.values.agent})
        hostConfig(out)
        return
      }
      case "work-reference":await this.compose({uri:id,text:d.name(id)});return
      case "task-cancel":await api.get("agent.update",{id,state:"CANCELLED"});await d.reload();return
      case "work-send":{
        const host=v.host||d.prefs.values.agent
        const pointer=id&&d.reference?.uri===id?d.pointer(d.reference):{uri:id||undefined}
        await api.get("agent.task",{host,text:v.text,qid:v.qid||undefined,...pointer})
        if(id)closeModal()
        else $<HTMLTextAreaElement>("#composer").value=""
        this.right="tasks";toast("已加入 "+hosts[host]+" 本案队列")
        await d.reload();return
      }
      case "work-command":
        if(!v.text.trim())return
        $<HTMLInputElement>("#command").value=""
        return this.terminal.run(v.text)
      case "work-example":return this.terminal.run(id)
      case "console-next":return this.terminal.more(id)
      case "console-clear":
        this.terminal.clear()
        $<HTMLInputElement>("#command").value=""
        break
    }
    d.paint()
  }
}
