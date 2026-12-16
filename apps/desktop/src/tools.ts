import {OrderPanel} from "./orders.js"
import {hostConfig} from "./terminal.js"

import type {Desk,Panel,Values} from "./desk.js"
import type {Builtin,Dict,Tool,VM,Preferences,Skill,TextPage} from "./api.js"
import {h,heading,button,ib,icon,empty,options,option,submit,field,modal,closeModal,
  pretty,fileOpts,stateBadge,badge,hosts,toast,short} from "./ui.js"
import {keyValues} from "./analysis.js"
import {tracks} from "./protocol.js"
import type {VfsNode} from "./protocol.js"
import {modes} from "./micro.js"

const categories:Record<string,string>={
  computer_binary:"计算机与数据恢复",mobile_forensics:"手机取证",server_database:"服务器与数据库",
  reverse_program:"程序分析",crypto_container:"加密容器复核",network_pcap:"网络流量",
  iov_aigc:"车联网与多媒体",simulation:"仿真环境",agent_host:"CLI Agent 宿主"
}
const toolNames:Record<string,string>={
  "winhex":"WinHex / X-Ways",rstudio:"R-Studio","office-gui":"Office / LibreOffice",tsk:"TSK / mmls","tsk-fls":"TSK / fls",ewfmount:"libewf / ewfinfo",
  "android-emulator":"安卓模拟器","db-gui":"Navicat / SQLite Expert",fqlite:"FQLite",dbeaver:"DBeaver",
  "ida-x64dbg-cff":"IDA / x64dbg / CFF Explorer","jadx-gui":"JADX GUI","veracrypt-passware":"VeraCrypt / Passware",
  "wireshark-gui":"Wireshark","external-iov-audio-gui":"SavvyCAN / Audacity","vmware-workstation":"VMware",
  ...hosts
}
const policies:Record<string,string>={vm:"仿真方案",review:"人工复核",viewer:"打开副本"}
const origins:Record<string,string>={auto:"自动发现",global:"全局路径",case:"案件路径"}
const toolModes:Record<string,string>={gui:"GUI",bridge:"宿主",inventory:"清单",metadata:"CLI"}
const title=(t:Tool)=>toolNames[t.id]||t.id
const diskKinds=["raw","qcow2","vmdk","vhd","vhdx","ewf","dmg","android_sparse"]

export class Lab implements Panel {
  app:Desk
  selected=""
  machines:VM[]=[]
  tools:Tool[]=[]
  mode="vm"
  launchId="wireshark-gui"
  launchUri=""
  filter=""
  matches:VfsNode[]=[]
  cursor:number|null=null
  sourceRevision=0
  sourceKey=""
  private requested=80
  readonly orders:OrderPanel
  constructor(app:Desk){this.app=app;this.orders=new OrderPanel(app)}
  get kinds(){
    return this.mode==="vm"?diskKinds:this.tools.find(t=>t.id===this.launchId)?.kinds||[]
  }
  get key(){return JSON.stringify([this.mode,this.launchId,this.filter,this.kinds])}
  get choices(){
    const accepts=(n:VfsNode)=>!this.kinds.length||this.kinds.includes(n.kind)
    if(this.app.moreFiles===null&&!this.filter) return this.app.files.filter(accepts)
    if(this.sourceKey!==this.key) return []
    const files=[...this.matches]
    const current=this.app.node(this.app.work.uri)
    if(!this.filter&&current&&accepts(current)) this.app.addFiles(files,[current])
    return files
  }
  async findSources(append=false){
    const revision=++this.sourceRevision, key=this.key
    if(this.app.moreFiles===null&&!this.filter) {
      this.sourceKey="";this.matches=[];this.cursor=null;return
    }
    const same=this.sourceKey===key
    if(!same) {
      this.cursor=null
      this.requested=80
      this.app.paint()
    }
    // An event refresh can supersede an in-flight append. Record the user's target
    // before starting I/O so that its replacement fetches the entire requested range.
    if(append&&same&&this.cursor!==null)this.requested=this.cursor+80
    const cursor=append&&same?this.cursor||0:0
    const page=await this.app.api.page("vfs.list",{filter:this.filter,cursor,
      ...(this.kinds.length?{kinds:this.kinds}:{})},Math.max(80,this.requested-cursor))
    if(revision!==this.sourceRevision||this.key!==key)return
    this.sourceKey=key
    if(cursor===0)this.matches=[]
    this.app.addFiles(this.matches,page.items)
    this.requested=Math.max(this.requested,this.matches.length)
    this.cursor=page.next
  }
  sourceSearch(){
    if(this.app.moreFiles===null&&!this.filter)return h``
    return h`<form class="row" data-form="lab-search" data-keep="lab-filter-${this.key}">
      <input id="lab-filter" name="filter" value="${this.filter}" aria-label="按相对路径查找检材" placeholder="在本案可用文件中检索" maxlength="180">
      ${submit("查找","search","small")}
      ${this.filter&&button("lab-reset","清除","","","small")}
      ${this.cursor!==null&&button("lab-more","更多","down","","small")}
    </form>`
  }
  async refresh(){
    if(this.mode==="orders")return this.orders.refresh()
    const [vms,tools]=await Promise.all([this.app.api.page("vm.list",{}),this.app.api.page("tools.list",{})])
    this.machines=vms.items
    this.tools=tools.items.filter(t=>t.mode==="gui"||t.mode==="metadata")
    if(!this.selected&&this.machines[0])this.selected=this.machines[0].node
    await this.findSources()
  }
  render(){
    const d=this.app
    const disks=this.choices
    const selected=this.machines.find(m=>m.node===this.selected)
    return h`<div class="wrap">${heading("仿真与外部工具","使用独立差分方案或工作副本，保留检材原始状态。",button("open-tools","管理工具路径","settings"))}
      <div class="tabs panel switch-tabs">
        ${[["vm","隔离仿真预演","lab"],["external","外部工具联动","tools"],["orders","执行工单","evidence"]].map(([id,text,symbol])=>h`<button class="${id===this.mode?"active":""}" data-act="lab-mode" data-id="${id}">${icon(symbol)}${text}</button>`)}
      </div>
      ${this.mode==="vm"?h`<div class="lab-grid">
        <aside class="stack">
          <div class="panel padded"><header><h2>创建无损方案</h2>${badge("离线","green")}</header>
          ${this.sourceSearch()}
          ${disks.length?h`<form data-form="vm-create" class="stack" data-keep="create-vm-${this.machines.length}">
            <label>只读磁盘<select name="uri">${fileOpts(disks,d.work.uri)}</select></label>
            ${field("仿真节点名","node","node-"+(this.machines.length+1),"仅使用英文、数字、短横线",h`required`)}
            ${field("隔离网段","network","192.168.56.0/24")}
            ${submit("生成 QEMU 与 VMX 方案","plus")}
          </form>`:this.filter?empty("没有匹配的磁盘","可缩短路径关键词再查找","lab"):
          empty("没有可用的磁盘检材",button("import","导入磁盘","upload","","small"),"lab")}</div>
          <div class="panel padded"><h2>节点列表</h2><div class="node-list">${this.machines.length?this.machines.map(m=>h`<button data-act="vm-select" data-id="${m.node}" class="${this.selected===m.node?"on":""}">${icon("lab")}<b>${m.node}</b>${stateBadge(m.state)}</button>`):h`<p class="note">创建方案后会显示节点。</p>`}</div></div>
        </aside>
        <article class="panel padded">${selected?this.machine(selected):h`<header><h2>磁盘与差分拓扑</h2></header>${this.topology(disks[0]?.name||"原始磁盘")}
          <p class="notice">${icon("shield")} 方案文件保存到 overlays。本页预演锁、快照与回滚的状态变化，不启动虚拟机。</p>`}</article>
      </div>`:this.mode==="orders"?this.orders.render():this.launcher()}
    </div>`
  }
  topology(name:string,linked=true){
    return h`<div class="topology"><div class="source-disk">${icon("locked",22)}<strong>${short(name,28)}</strong><small>只读原件</small></div>
      <span>${icon("arrow",26)}</span><div class="fork"><div>${icon("layers",20)}<strong>QEMU</strong><small>qcow2 写时复制</small></div>
      <div>${icon("lab",20)}<strong>VMware</strong><small>${linked?"派生父盘 → 链接子盘":"独立派生盘"}</small></div></div></div>`
  }
  machine(m:VM){
    const own=m.owner==="human"
    const p=m.preflight
    const warnings:Record<string,string>={
      BitLocker:"BitLocker",LUKS:"LUKS",virtio_driver_not_boot_enabled:"virtio 驱动未启用开机启动",
      multiple_windows_systems:"发现多个 Windows 系统",no_known_boot_storage_driver:"未确认可引导的存储驱动",
      verified_logical_copy_required:"需先取得经核验的逻辑盘副本"
    }
    return h`<header><h2>${m.node}</h2>${badge(m.state==="preview"?"预演中":"方案就绪","green")}</header>
      ${this.topology(this.app.name(m.uri),!!m.linked)}
      <div class="notice">${icon("locked")} ${m.linked?"仅预演，网卡断开。VMX 仅指向非持久写入的链接子盘。":"旧节点未记录配置摘要，请使用新节点生成方案。"}</div>
      ${p&&h`<h3>只读引导预检</h3>
        ${keyValues({"分区布局":p.scheme,"来宾架构":p.arch,"判断依据":p.arch_basis==="fallback_default"?"未确认，使用默认架构":p.arch_source||p.arch_basis,
          "加速候选":p.accelerator,"存储控制器":p.recommended_storage==="unresolved"?"待核对":p.recommended_storage})}
        ${(p.partial||p.boot_blockers.length>0||p.fstab_hint)&&h`<p class="notice">${[
          p.partial&&"部分内容未能确认",p.arch_conflict&&"架构证据冲突",...p.boot_blockers.map(k=>warnings[k]||k),
          p.unlock_required,p.storage_hint,p.fstab_devices?.join("、"),p.fstab_hint].filter(Boolean).join(" · ")}</p>`}`}
      ${keyValues({network:m.network,format:m.format,vmx:m.vmx,overlay:m.overlay,sha256:m.sha256})}
      <div class="row wrap-row">
        ${button("vm-detail","查看启动参数","terminal",m.node,"small")}
        ${button("vm-act",own?"释放人工锁":"人工接管","locked",own?"release":"take","small tinted")}
        ${own&&button("vm-act",m.state==="preview"?"停止预演":"开始预演",m.state==="preview"?"stop":"play",m.state==="preview"?"stop":"start","small")}
      </div>
      <hr><header><h3>快照记录</h3>${badge(own?"人工锁定":"Agent 可操作",own?"amber":"blue")}</header>
      ${own&&h`<form class="row" data-form="vm-snapshot"><input name="name" required value="snap-${m.snapshots.length+1}" aria-label="快照名">${submit("记录预演快照","plus","small")}</form>`}
      ${m.snapshots.map(s=>h`<div class="row snap"><strong>${s.name}</strong><small>${s.ts}</small>${own&&button("vm-restore","回滚预演","refresh",s.name,"small")}</div>`)}`
  }
  launcher(){
    const d=this.app, selected=this.tools.find(t=>t.id===this.launchId)
    const choices=this.choices
    const defaultFile=choices.find(n=>n.uri===this.launchUri)?.uri||choices.find(n=>n.uri===d.work.uri)?.uri||
      choices.find(n=>n.kind==="pcapng")?.uri||choices[0]?.uri
    return h`<div class="lab-grid">
      <section class="panel padded">
        <header><h2>选择联动工具</h2>${badge(this.tools.length)}</header>
        <div class="node-list tool-pick" data-scroll="tool-launcher">
          ${this.tools.map(t=>h`<button class="${this.launchId===t.id?"on":""}" data-act="lab-tool" data-id="${t.id}">${badge(toolModes[t.mode])}
            <span class="grow">${title(t)}</span>${stateBadge(t.status)}</button>`)}
        </div>
      </section>
      <section class="panel padded">
        ${selected?h`<header><h2>${title(selected)}</h2>${stateBadge(selected.status)}</header>
          ${selected.policy!=="vm"&&selected.policy!=="review"&&this.sourceSearch()}
          <form data-form="lab-preview" data-id="${this.launchId}" class="stack" data-keep="launch-${this.key}-${!!choices.length}">
          ${selected.policy==="vm"?button("lab-mode","前往仿真方案","lab","vm"):
          selected.policy==="review"?button("open-review","查看密封项","eye"):
          h`<label>检材或派生文件<select name="uri" required>${!choices.length&&option("","没有匹配的文件")}${fileOpts(choices,defaultFile)}</select></label>
          <label class="check"><input name="background" type="checkbox">后台处理 · 64 MiB 及以上自动排队</label>
          ${selected.mode==="gui"?h`<p class="notice">${icon("shield")} 工作副本仅写入本案派生目录。${selected.path&&selected.origin!=="auto"?
            "打开副本会启动下方绑定的程序，请先确认文件适合交给该程序。":"绑定本机工具后可打开副本，生成清单不会启动程序。"}</p>
          <div class="row wrap-row">${submit("预览打开指令","eye","")}
            <button type="submit" data-submit="lab-prepare" class="btn">${icon("export")}生成副本与清单</button>
            ${selected.policy==="viewer"&&selected.path&&selected.origin!=="auto"&&h`<button type="submit" data-submit="lab-open" class="btn primary">${icon("open")}打开派生副本</button>`}</div>`:
          h`<p class="notice">仅传入经校验的临时副本。完整输出和 JSON 摘要分别登记在执行工单。</p>
          <code class="readout">${selected.template?.join(" ")}</code>${submit("运行只读模板","play")}`}`}
          </form>
          <hr><h3>本机适配</h3><p class="note">${selected.path||"未配置，使用内置功能"} · ${selected.fallback}</p>
          <h3>外部结果回流</h3><p class="note">导出文件放在当前案件的回流箱内，监听器会在两次检查中确认文件已稳定。</p>
          <div class="pathbox"><code>${d.prefs.case_root}/imports</code>${ib("copy","复制回流路径","copy",d.prefs.case_root+"/imports")}</div>
          ${button("project-scan","立即扫描回流箱","refresh","","small")}`:empty("正在读取工具清单")}
      </section>
    </div>`
  }
  async act(a:string,id:string,v:Values){
    const d=this.app
    if(a.startsWith("lab-order-"))return this.orders.act(a,id,v)
    switch(a){
      case "lab-mode":
        this.orders.cancel()
        this.mode=id;this.filter=""
        if(id==="orders")await this.orders.refresh()
        else await this.refresh()
        break
      case "lab-tool":this.launchId=id;this.filter="";await this.findSources();break
      case "lab-search":this.filter=v.filter.trim();await this.findSources();break
      case "lab-reset":this.filter="";await this.findSources();break
      case "lab-more":await this.findSources(true);break
      case "vm-create":{
        const reply=await d.api.call("vm.plan",{node:v.node,uri:v.uri,network:v.network})
        this.selected=reply.data.node;toast(reply.summary);await this.refresh();break
      }
      case "vm-select":this.selected=id;break
      case "vm-detail":{
        const reply=await d.api.call("vm.detail",{node:id})
        await d.showOutput("差分盘与 VMX 参数 · 仅预览",reply.data,reply.artifact_path);return
      }
      case "vm-act":case "vm-snapshot":case "vm-restore":
        await d.api.get("vm.control",{node:this.selected,actor:"human",action:a==="vm-act"?id:a==="vm-snapshot"?"snapshot":"rollback",name:v.name||(a==="vm-restore"?id:undefined)})
        await this.refresh();break
      case "lab-open":case "lab-prepare":case "lab-preview":{
        if(id!==this.launchId||!this.choices.some(item=>item.uri===v.uri))
          throw new Error("文件选择已更新，请核对工具和来源")
        this.launchUri=v.uri
        const tool=this.tools.find(t=>t.id===this.launchId)
        if(!tool)return
        const args={uri:v.uri,id:tool.id,background:!!v.background}
        const reply=tool.mode==="gui"?await d.api.call("tools.launch",{...args,execute:a==="lab-open",prepare:a==="lab-prepare"}):
          await d.api.call("tools.run",args)
        if(typeof reply.data.order==="string")this.orders.select(reply.data.order)
        if(reply.data.queued&&typeof reply.data.job==="string"){
          d.processing.selected=reply.data.job
          d.processing.filter=""
          toast(reply.summary)
          await d.load()
          await d.go("process")
          return
        }
        await d.showOutput(reply.summary,[...reply.hints,pretty(reply.data)].join("\n"),reply.artifact_path);return
      }
    }
    d.paint()
  }
}

export class SettingsPage implements Panel {
  app:Desk
  tab="general"
  scope="case"
  category=""
  settings?:Preferences
  tools:Tool[]=[]
  skills:Skill[]=[]
  builtins:Builtin[]=[]
  keyword=""
  revision=0
  constructor(app:Desk){this.app=app}
  async refresh(){
    const api=this.app.api
    const scope=this.scope
    const prefs=await api.get("settings.get",{scope})
    if(scope===this.scope)this.settings=prefs
    if(this.tab==="tools") {
      const rows=await api.page("tools.list",{scope})
      if(scope===this.scope)this.tools=rows.items
    }
    if(this.tab==="builtin")this.builtins=(await api.page("tools.native",{})).items
    if(this.tab==="skills")this.skills=(await api.page("skills.list",{})).items
  }
  render(){
    const p=this.settings||this.app.prefs
    return h`<div class="wrap settings">
      ${heading("设置中心","案件值优先于全局默认值。配置保存在本机工作区。",h`<div class="segmented">${Object.entries({case:"当前案件",global:"全局默认"}).map(([k,v])=>h`<button data-act="pref-scope" data-id="${k}" class="${this.scope===k?"on":""}">${v}</button>`)}</div>`)}
      <div class="panel switch-tabs tabs">${Object.entries({general:"常规与处理",agent:"Agent 与模型",tools:"工具链管理",builtin:"内置工具",skills:"竞赛技能库"}).map(([k,v])=>h`<button data-act="pref-tab" data-id="${k}" class="${this.tab===k?"active":""}">${v}</button>`)}</div>
      ${this.tab==="builtin"?this.nativeList():this.tab==="tools"?this.toolList():this.tab==="skills"?this.skillList():this.form(p)}
    </div>`
  }
  form(p:Preferences){
    const s=p.values
    const global=this.scope==="global"
    return h`<div class="preferences">
      <form class="panel stack padded" data-form="pref-save" data-keep="prefs-${this.tab}-${this.scope}-${this.revision}">
        ${this.tab==="general"?h`<h2>案件存储与处理</h2>
          <label>工作区根路径<div class="row"><input readonly value="${p.root}">${ib("copy","复制路径","copy",p.root)}</div></label>
          ${global?field("新建项目的子目录","projects_dir",s.projects_dir,"projects",h`required`):
            h`<label>本案路径<div class="row"><input readonly value="${p.case_root}">${ib("copy","复制路径","copy",p.case_root)}</div></label>`}
          <div class="form-grid">${field("处理并发度 · 1 至 16","workers",s.workers,"",h`type="number" min="1" max="16" required`)}
            ${field("时间工具默认时区","timezone",s.timezone,"UTC+08:00",h`required`)}
            <label>答案导出格式<select name="export_format">${options({csv:"CSV",json:"JSON",txt:"TXT"},s.export_format)}</select></label>
            <label>回流箱监听<select name="watch_imports">${options({true:"自动纳管稳定文件",false:"仅手动扫描"},String(s.watch_imports))}</select></label>
          </div>
          <p class="note">根目录由启动参数 --workspace 指定。调整全局子目录不迁移已有案件。北京时间题仍按 UTC+08:00 复算。</p>`:
          h`<h2>协作宿主</h2>
          <div class="form-grid">
            <label>默认 CLI 宿主<select name="agent">${options(hosts,s.agent)}</select></label>
            <label>Agent 视角跟随<select name="follow_agent">${options({true:"收到定位时自动切换",false:"仅在工作台提示"},String(s.follow_agent))}</select></label>
          </div>
          ${field("模型端点 · Ollama / vLLM 或自定义服务","endpoint",s.endpoint,"http://127.0.0.1:11434",h`required type="url"`)}
          ${field("模型名称","model",s.model,"使用宿主默认模型")}
          <p class="note">端点作为配置保存，不主动调用模型。协作以当前案件的 MCP 指针和任务队列为界。</p>`}
        <footer>${button("pref-reset","重置此范围","refresh","","subtle")}${submit("保存设置","check")}</footer>
      </form>
      <aside class="stack">
        <article class="panel padded"><header><h2>${global?"全局默认":"案件隔离"}</h2>${icon("shield",20)}</header>
          <p>${global?"更改会作用于没有同名覆盖项的案件。":"本案有 "+p.overrides.length+" 个独立设置。其他字段继承全局配置。"}</p>
          ${keyValues({并发度:s.workers,时区:s.timezone,宿主:hosts[s.agent],模型:s.model||"默认",回流箱:s.watch_imports?"监听":"手动"})}
        </article>
        ${this.tab==="agent"&&h`<article class="panel padded"><h2>宿主会话</h2><p>每个宿主在本案目录有独立的配置和技能副本。</p>
          <div class="node-list">${Object.entries(hosts).map(([id,name])=>h`<button data-act="pref-setup" data-id="${id}">${icon("terminal")}${name}<span class="spacer"></span>生成配置 ${icon("go",14)}</button>`)}</div></article>`}
      </aside>
    </div>`
  }
  toolList(){
    const items=this.tools.filter(t=>(!this.category||t.category===this.category)&&this.matches([title(t),t.id,...t.names||[],t.fallback]))
    return h`<div class="panel"><header class="section-head"><div class="row"><h2>外部工具 · ${items.length}</h2>${this.search()}
      <select data-change="tool-filter" class="fit" aria-label="工具分类">${option("","全部分类",this.category)}${options(categories,this.category)}</select></div>
      ${button("probe-all","一键探测全部","refresh","","primary")}</header>
      <div class="notice">${icon("shield")} 探测只查询已配置或本机可发现的软件。未安装项不影响内置解析。</div>
      <div class="tool-table">${items.map(t=>h`<article><div><h3>${title(t)}</h3><small>${categories[t.category]} · ${t.policy?policies[t.policy]:toolModes[t.mode]||t.mode}</small></div>
        <div>${stateBadge(t.status)}<small>${t.version||""}</small></div>
        <div class="grow"><code title="${t.path}">${t.path||"未发现路径"}</code><small>${origins[t.origin]} · ${t.fallback}</small></div>
        <div class="row">${ib("tool-probe","探测 "+title(t),"refresh",t.id)}${button("tool-bind","绑定路径","",t.id,"small")}</div>
      </article>`)}${items.length===0&&empty("没有匹配的工具")}</div></div>`
  }
  matches(values:string[]){
    return values.join(" ").toLowerCase().includes(this.keyword.toLowerCase().trim())
  }
  search(){
    return h`<div class="searchbox">${icon("search")}<input id="tools-search" type="search" placeholder="查找名称或用途" data-input="tool-search" value="${this.keyword}"></div>`
  }
  nativeList(){
    const items=this.builtins.filter(t=>this.matches([t.id,t.name,t.description,categories[t.category]]))
    return h`<div class="panel"><header class="section-head"><h2>内置工具 · ${items.length}</h2>${this.search()}</header>
      <div class="native-tools">${items.map(t=>h`<button data-act="open-native" data-id="${t.id}">
        <div class="row">${icon(t.track||"tools",20)}<strong>${t.name}</strong><span class="spacer"></span>${icon("go")}</div>
        <p>${t.description}</p><small>${categories[t.category]}</small>
      </button>`)}${items.length===0&&empty("没有匹配的工具")}</div></div>`
  }
  async openNative(id:string){
    const item=this.builtins.find(b=>b.id===id)
    if(!item)return
    const d=this.app
    if(item.view==="vm"){d.lab.mode="vm";await d.go("lab");return}
    if(item.track)d.work.setTrack(item.track,item.kind)
    else if(item.view==="sql")d.work.tab="sql"
    else if(item.view==="review")d.work.left="review"
    else if(Object.hasOwn(modes,item.view)){
      d.work.tab="micro"
      await d.work.micro.act("micro-group",item.view,{})
    }
    await d.go("bench")
  }
  guide(id:string,text:string){
    let code=false
    const blocks=text.replace(/^---[\s\S]*?\n---\s*/,"").split("\n").map(line=>{
      if(line.startsWith("```")) { code=!code;return h`` }
      if(!line.trim()||line.startsWith("# "))return h``
      if(code){
        const match=/^\.\/fdock analyze search --track (\w+) --kind (\w+)$/.exec(line)
        return h`<div class="instruction"><code>${line}</code>
          ${match&&ib("skill-jump","查看本案结果","go",match[1]+"/"+match[2])}
          ${ib("copy","复制示例","copy",line)}</div>`
      }
      const parts=line.split("`").map((v,i)=>i%2?h`<code>${v}</code>`:v)
      return h`<p>${parts}</p>`
    })
    modal(this.skills.find(s=>s.id===id)?.title||id,h`<article class="skill-body"><small>${id}</small>
      ${blocks}<footer>${button("copy","复制完整技能","copy",text,"small")}</footer></article>`,true)
  }
  skillList(){
    return h`<div class="skill-list">${this.skills.map(s=>h`<button class="panel" data-act="skill-open" data-id="${s.id}">
      ${icon("book",22)}<h3>${s.title}</h3><p>${s.description}</p><b>阅读操作流程 ${icon("arrow")}</b>
    </button>`)}${!this.skills.length&&empty("暂无本地技能","","book")}</div>`
  }
  async act(a:string,id:string,v:Values){
    const d=this.app
    const api=d.api
    const p=this.settings||d.prefs
    switch(a) {
      case "pref-scope":this.scope=id;break
      case "pref-tab":this.tab=id;this.keyword="";break
      case "tool-search":this.keyword=id;d.paint();return
      case "open-native":await this.openNative(id);return
      case "pref-save":{
        const patch:Dict={}
        for(const [k,val] of Object.entries(v)){
          const field=k as keyof typeof p.values
          const value=k==="workers"?Number(val):["watch_imports","follow_agent"].includes(k)?val==="true":val
          if(value!==p.values[field])patch[k]=value
        }
        await api.get("settings.update",{scope:this.scope,patch})
        this.revision++;await d.load();toast("设置已保存");break
      }
      case "pref-reset":
        modal("重置设置",h`<p>将清除${this.scope==="case"?"当前案件":"全局"}的设置覆盖和工具路径绑定。检材与证据保留。</p>
          <footer>${button("close-modal","取消")}${button("pref-reset-confirm","确认重置","refresh",this.scope,"danger")}</footer>`);return
      case "pref-reset-confirm":await api.get("settings.reset",{scope:id});this.revision++;closeModal();await d.load();toast("已重置设置");break
      case "pref-setup":{
        hostConfig(await api.get("agent.setup",{host:id}))
        return
      }
      case "tool-filter":this.category=id;d.paint();return
      case "tool-bind":{
        const t=this.tools.find(x=>x.id===id)!
        modal("绑定工具路径 · "+title(t),h`<form data-form="tool-path" data-id="${id}" class="stack">
          ${field(this.scope==="case"?"案件工具路径":"全局工具路径","path",t.binding||"",t.path||"绝对路径或 macOS .app")}
          <p class="note">仅选择本机可信的受支持程序。清空可恢复继承或自动探测。</p>
          <footer>${button("close-modal","取消")}${submit("保存路径","check")}</footer>
        </form>`);return
      }
      case "tool-path":await api.call("tools.set_path",{id,path:v.path,scope:this.scope});closeModal();toast("路径设置已保存");break
      case "tool-probe":{
        const t=await api.call("tools.probe",{id,scope:this.scope});toast([t.summary,...t.hints].join(" · "));break
      }
      case "probe-all":await api.get("tools.all",{scope:this.scope});toast("本机工具探测完成");break
      case "skill-jump":{
        const [track,kind]=id.split("/")
        const target=tracks.find(t=>t===track)
        if(target&&kind){closeModal();d.work.setTrack(target,kind);await d.go("bench")}
        return
      }
      case "skill-open":{
        let cursor:number|null=0,text=""
        while(cursor!==null){
          const chunk:TextPage=await api.get("skills.get",{id,cursor})
          text+=chunk.text
          cursor=chunk.next
        }
        this.guide(id,text);return
      }
    }
    await this.refresh()
    d.paint()
  }
}
