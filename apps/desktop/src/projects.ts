import {Delivery} from "./delivery.js"
import type {Desk,Panel,Values} from "./desk.js"
import {changeCase,trackButtons} from "./desk.js"
import type {Job,Project} from "./api.js"
import {h,heading,button,ib,submit,empty,icon,badge,stateBadge,time,field,toast,modal,closeModal,popup,short,size} from "./ui.js"

export class Hub implements Panel {
  app:Desk
  projects:Project[]=[]
  archive=false
  filter=""
  readonly delivery:Delivery
  constructor(app:Desk){this.app=app;this.delivery=new Delivery(app)}
  async refresh(){
    this.projects=(await this.app.api.page("project.list",{},1000)).items
  }
  render(){
    const d=this.app
    const all=this.projects.filter(p=>p.archived===this.archive)
    const shown=all.filter(p=>(p.name+p.description).toLowerCase().includes(this.filter.toLowerCase()))
    const demo=this.projects.find(p=>p.demo&&!p.archived)
    const job=d.jobs.find(j=>j.origin!=="human")
    const root=d.prefs.case_root
    return h`<div class="wrap">
      ${heading("项目中心","按案件隔离检材、解析结果与协作记录。",button("project-new","新建项目","plus","","primary"))}
      <div class="banner">
        <div class="banner-art"></div>
        <div class="banner-body">
          <span class="eyebrow"><i></i> FORENDOCK LAB <b>/</b> 合成检材</span>
          <h2>数证杯 · 七赛道演示案件</h2>
          <p>从一份磁盘镜像到 CAN 碰撞记录，用微缩案件走完勘验、协查和答题流程。</p>
          <div class="row"><button class="btn mint" data-act="demo">${icon("play")}${demo?"打开演示工作台":"加载演示案件"}</button>
          <span class="hero-note">本地解析 · 无需外部工具</span></div>
        </div>
      </div>
      <div class="hub-grid">
        <div class="stack">
        <div class="panel list-panel">
          <header class="section-head"><div class="tabs">
            ${[false,true].map(a=>h`<button data-act="project-filter" data-id="${a?"archived":"current"}" class="${this.archive===a?"active":""}">${a?"已封存":"我的项目"} <small>${this.projects.filter(p=>p.archived===a).length}</small></button>`)}
          </div><div class="searchbox">${icon("search")}<input type="search" id="filter-project" data-input="project-search" placeholder="查找项目" value="${this.filter}"></div></header>
          ${shown.length?h`<div class="project-list">${shown.map(p=>this.row(p))}</div>`:empty(this.filter?"无匹配项目":this.archive?"暂无封存项目":"暂无项目","","archive")}
          <div class="panel-foot">${icon("shield")} 原件只读登记，派生文件仅写入本案目录</div>
        </div>
        ${shown.length<=2&&h`<section class="panel quick-links">
          <header><h2>常用操作</h2><small>当前案件</small></header>
          <div>${[["import","folder","导入检材","文件或目录"],["open-micro","tools","微工具","哈希、编码与时间"],["open-skills","book","竞赛技能库","按赛道查阅流程"]].map(([action,symbol,title,desc])=>h`
            <button data-act="${action}">${icon(symbol,20)}<strong>${title}</strong><small>${desc}</small>${icon("go",14)}</button>`)}
          </div>
        </section>`}
        </div>
        <div class="stack">
          <div class="panel case-snapshot">
            <header><h2>当前案件</h2>${badge("独立工作区","green")}</header>
            <h3>${d.status.name}</h3>
            <div class="counters">${[["原始检材",d.stats.files.raw_evidence||0],["派生文件",d.stats.files.derived||0],["证据实体",d.stats.total]].map(([k,n])=>h`<div><strong>${n}</strong><span>${k}</span></div>`)}</div>
            <div class="row pathline"><span title="${root}"><bdi dir="ltr">${root}</bdi></span>${ib("copy","复制案件目录","copy",root)}</div>
            ${button("nav","进入勘验工作台","bench","bench","outline full")}
          </div>
          <div class="panel dropbox">
            <header><h2>外部工具回流</h2>${badge(d.prefs.values.watch_imports?"监听中":"已暂停",d.prefs.values.watch_imports?"green":"")}</header>
            <p>将工具导出的文件放入本案 imports 目录，文件稳定后自动进入处理队列。</p>
            <div class="row">${button("copy","复制目录","copy",root+"/imports","small")}${button("project-scan","立即扫描","refresh","","small")}</div>
          </div>
        </div>
      </div>
      ${job&&h`<div class="panel mini-job"><div class="row"><h2>最近处理</h2>${stateBadge(job.state)}<span class="muted clip">${job.name}</span><span class="spacer"></span>${button("nav","处理核心","process","process","subtle small")}</div>${progress(job.progress)}</div>`}
    </div>`
  }
  row(p:Project){
    const current=p.id===this.app.api.project
    return h`<article class="project-row ${current?"current":""}">
      <span class="folder-icon ${p.demo?"demos":""}">${icon(p.archived?"archive":p.demo?"lab":"folder",23)}</span>
      <div class="grow"><div class="row compact"><h3 class="clip">${p.name}</h3>${current&&badge("当前","green")}</div>
        <p class="clip" title="${p.description}">${p.description||("创建于 "+time(p.created))}</p></div>
      ${p.archived?button("project-restore","解除封存","refresh",p.id,"small"):
        button("project-open",current?"进入":"打开",current?"arrow":"open",p.id,"small subtle")}
      ${ib("project-menu","更多项目操作","more",p.id)}
    </article>`
  }
  async act(action:string,id:string,v:Values,el:HTMLElement){
    if(action.startsWith("project-delivery"))return this.delivery.act(action,id,v)
    const d=this.app,api=d.api
    const item=this.projects.find(p=>p.id===id)
    switch(action){
      case "project-search": this.filter=id;d.paint();return
      case "project-filter": this.archive=id==="archived";this.filter="";d.paint();return
      case "demo": {
        await changeCase(d,async admin=>(await admin.get("project.demo",{})).project,"bench")
        return
      }
      case "project-open":
        if(id===api.project) {await d.go("bench");return}
        await changeCase(d,async admin=>(await admin.get("project.open",{id})).id);return
      case "project-menu": {
        if(!item)return
        const r=el.getBoundingClientRect()
        popup(h`<strong>${item.name}</strong>${button("project-edit","编辑信息","edit",id)}
          ${item.archived?button("project-remove","移入回收目录","trash",id,"danger"):
            h`${button("project-export","导出案件索引包","export",id)}${button("project-delivery","交付与核验","shield",id)}${id!==api.project&&button("project-archive","封存案件","archive",id)}`}`,
          r.left,r.bottom+5)
        return
      }
      case "project-remove":
        if(item)modal("移入回收目录",h`<form class="stack" data-form="project-delete" data-id="${id}">
          <p>此操作会把已封存案件移出项目列表，外部检材保留在原位。输入「${item.name}」确认。</p>
          ${field("项目名","confirm","","",h`required autofocus`)}<footer>${submit("移入回收目录","trash","danger")}</footer></form>`)
        return
      case "project-delete":
        await api.get("project.delete",{id,confirm:v.confirm});closeModal();toast("已移入回收目录");break
      case "project-export": {
        const out=await api.call("project.export",{id})
        await d.showOutput("已导出案件索引包",out.hints.join("\n"),out.artifact_path);return
      }
      case "project-archive": case "project-restore":
        toast((await api.call("project.archive",{id,restore:action==="project-restore"})).summary);break
      case "project-edit":case "project-new":
        modal(item?"编辑项目信息":"新建独立项目",h`<form data-form="project-save" data-id="${id}" class="stack">
          ${field("项目名称","name",item?.name,"例如  决赛 / 服务器检材",h`required autofocus maxlength="40"`)}
          <label>案件说明<textarea name="description" placeholder="选填，记录比赛场次和分析目标" rows="4" maxlength="160">${item?.description}</textarea></label>
          ${!item&&h`<p class="notice">${icon("locked")} 将创建独立索引、派生目录及 Agent 会话。</p>`}
          <footer>${button("close-modal","取消")}${submit(item?"保存修改":"新建并打开")}</footer></form>`)
        return
      case "project-save":
        if(item){ await api.get("project.edit",{id,name:v.name,description:v.description});closeModal();toast("项目信息已更新") }
        else {await changeCase(d,async admin=>(await admin.get("project.create",{name:v.name,description:v.description})).id);return}
        break
      case "project-scan":{
        const result=await api.get("imports.scan",{})
        toast("本次新增 "+(result.queued as string[]).length+" 个回流任务")
        break
      }
    }
    await d.reload()
  }
}

const stages:Record<string,string>={discover:"检材发现",fingerprint:"哈希登记",analyze:"分流解析",publish:"发布索引"}
const allStages:Record<string,string>={...stages,profile:"核对媒体",locate:"定位文字",logical_hash:"逻辑摘要",directory:"目录核对",read:"读取区间",complete:"完成",search:"全案检索",investigation:"赛题调查",review:"文字复核",vision:"图像协查",recovery:"主动恢复",digest:"复算文件摘要",copy:"复制检材",verify:"校验输入",derive:"登记派生件",handoff:"交接清单",invoke:"调用工具",recheck:"复核输入"}
const mappingStages:Record<string,string>={snapshot:"核对快照",sample:"按表取样",profile:"分析候选",index:"联表索引",
  map:"映射记录",preview:"预览记录",verify:"核对覆盖",review:"保存核对结果",published:"发布映射"}
const stageName=(job:Job,key:string)=>(job.origin==="mapping"?mappingStages[key]:allStages[key])??key
const origins:Record<string,string>={mapping:"未知库映射",media:"媒体识别",logical_disk:"逻辑镜像",search:"全案检索",investigation:"赛题调查",recovery:"主动恢复",human:"人工协查",tool:"工具联动",imports:"外部回流",digest:"文件复算",demo:"演示案件",archive:"归档解压",disk:"镜像提取"}
function sequence(j?:Job) {
  if(j?.origin==="mapping")return Object.keys(mappingStages).filter(k=>j.stages[k]!==undefined||j.stage===k)
  if(j&&["search","investigation","human"].includes(j.origin))return [j.stage]
  if(j?.origin==="media")return ["profile",...(j.engine&&["vision","speech","tesseract","ffprobe"].includes(j.engine)?["invoke"]:[]),"locate","publish"]
  if(j?.origin==="logical_disk")return j.operation==="scan"?["verify","logical_hash","directory","recheck","complete"]:["verify","read","derive","analyze","complete"]
  if(j?.origin==="recovery")return ["recovery"]
  if(j?.origin==="digest")return ["digest"]
  if(j?.origin==="archive"||j?.origin==="disk")return ["verify","derive","analyze","publish"]
  if(j?.origin!=="tool")return Object.keys(stages)
  if(j.operation==="run")return ["copy","verify","invoke","recheck"]
  return ["copy","verify","handoff",...j.interactive?["invoke","recheck"]:[]]
}
export const progress=(n:number)=>h`<div class="progress" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${n}"><i style="width:${Math.max(0,Math.min(n,100))}%"></i></div>`
function duration(ms?:number){return ms===undefined?"—":ms<1000?ms.toFixed(1)+" ms":(ms/1000).toFixed(2)+" s"}

export class Processing implements Panel {
  app:Desk
  selected=""
  filter=""
  constructor(app:Desk){this.app=app}
  render(){
    const d=this.app
    const jobs=d.jobs.filter(j=>!this.filter||j.state===this.filter)
    const active=jobs.find(j=>j.id===this.selected)??jobs[0]
    const steps=sequence(active)
    return h`<div class="wrap">
      ${heading("处理核心","后台执行自动分流，已核验的文件可在任务结束前查看。",button("refresh","刷新","refresh"))}
      <div class="metrics">${[["process","后台任务",d.busy.length],["layers","登记文件",d.totalFiles],["evidence","证据实体",d.stats.total],["eye","等待协查",d.pending.length]].map(([i,l,n])=>h`<div class="panel metric"><span>${icon(String(i),21)}</span><div><b>${n}</b><p>${l}</p></div></div>`)}</div>
      <div class="panel padded"><header><h2>处理流水线</h2>${badge(d.prefs.values.workers+" 并发工作线程","blue")}</header>
      <div class="dag">${steps.map((k,i)=>{
        const name=active?stageName(active,k):allStages[k]
        const job=active?.origin==="human"?undefined:active
        const done=job?.stages[k]!==undefined
        const working=job?.state==="RUNNING"&&job.stage===k
        return h`<div class="stage ${done?"done":working?"working":""}"><i>${done?icon("check"):String(i+1).padStart(2,"0")}</i><div><strong>${name}</strong><small>${working?"正在运行":duration(job?.stages[k])}</small></div></div>${i<steps.length-1&&h`<span class="edge">${icon("arrow",16)}</span>`}`
      })}</div>
      ${active?.layers!==undefined&&active.layers>0&&h`<small class="muted">并行解析分 ${active.layers} 批 · 文件依赖 ${active.dependencies??0} 项 · 联动复核 ${active.related??0} 份已登记检材</small>`}
      ${active?.bytes!==undefined&&h`<div class="row wrap-row"><small>${active.origin==="tool"?"当前阶段":"已读取"} ${size(active.processed_bytes||0)} / ${size(active.bytes)}</small>
        ${active.origin==="digest"&&h`<strong>${active.name}</strong>
          ${active.value&&h`<code class="digest-value">${active.value}</code>${ib("copy","复制摘要","copy",active.value)}`}`}</div>`}
      ${active?.origin==="tool"&&h`<div class="row"><small>${active.name} · ${size(active.bytes||0)} · ${active.message||active.error||allStages[active.stage]}</small>
        ${active.state==="SUCCEEDED"&&button("job-output","查看交接结果","open",active.id,"small")}
        ${active.output_uri&&button("open-file","打开派生件","file",active.output_uri,"small")}</div>`}
      </div>
      <div class="panel padded"><header><h2>赛道产出</h2><span class="muted">选择赛道查看证据实体</span></header>${trackButtons(d.stats)}</div>
      <div class="panel">
        <header class="section-head"><h2>任务队列</h2><select data-change="job-filter" class="fit" aria-label="任务状态">
          ${Object.entries({"":"全部状态",RUNNING:"处理中",QUEUED:"队列中",PAUSED:"已暂停",SUCCEEDED:"已完成",WAITING_HUMAN:"待协查",CANCELLED:"已取消",FAILED:"失败"}).map(([k,v])=>h`<option value="${k}" ${this.filter===k&&"selected"}>${v}</option>`)}
        </select></header>${jobs.length?jobs.map(j=>this.row(j,j===active)):empty("没有匹配的任务",button("import","导入本地检材","upload","","small"),"process")}
      </div>
      ${active&&h`<div class="panel padded"><header><h2>阶段事件</h2><code>${active.id}</code></header><div class="event-list">
        ${d.recent.filter(e=>e.kind==="JOB_PROGRESS"&&e.payload.id===active.id).slice(0,12).map(e=>h`<div>${time(e.ts)} · ${stageName(active,String(e.payload.stage))} · ${e.payload.progress}%</div>`)}
        <div>${time(active.created)} · 已登记任务</div>
      </div></div>`}
    </div>`
  }
  row(j:Job,selected:boolean){
    return h`<div class="job ${selected?"picked":""}">
      <button class="align-left" data-act="job-select" data-id="${j.id}"><strong title="${j.name}">${short(j.name,28)}</strong><small>${time(j.created)} · ${origins[j.origin]||"本地导入"}</small></button>
      <div>${stateBadge(j.state)}</div>
      <div><div class="row"><small>${stageName(j,j.stage)} · ${j.origin==="mapping"?(j.inspected??0)+"/"+(j.units??"待计")+(j.operation==="discover"?" 表":" 行"):j.done+"/"+(j.units??j.files)}</small><b>${j.progress}%</b></div>${progress(j.progress)}</div>
      <div class="job-meta">${duration(j.elapsed_ms)}<small>${j.error||j.message||(j.origin==="tool"||j.origin==="digest"||j.stage==="fingerprint"?size(j.processed_bytes||0):"缓存 "+j.cached+" · 告警 "+j.warnings)}</small></div>
      ${j.origin==="mapping"?button("job-mapping","查看映射","db",j.id,"small"):j.origin==="media"?button("job-media","查看媒体","eye",j.id,"small"):j.origin==="logical_disk"?button("job-logical","查看镜像","folder",j.id,"small"):j.origin==="investigation"?button("job-investigation","查看调查","questions",j.id,"small"):j.origin==="recovery"?button("job-scan","查看扫描","db",j.id,"small"):j.origin==="human"?button("human-inbox","协查","eye",j.id,"small"):["RUNNING","QUEUED"].includes(j.state)?button("job-cancel","取消","stop",j.id,"small"):
        j.origin==="archive"?(j.output_uri?button("open-file","派生件","file",j.output_uri,"small"):button("open-review","复核","eye","","small")):
        j.origin==="disk"&&j.output_uri?button("open-file","派生件","file",j.output_uri,"small"):
        j.interactive?button("nav","工具","tools","lab","small"):button("job-retry","重跑","refresh",j.id,"small")}
    </div>`
  }
  async act(action:string,id:string) {
    if(action==="job-mapping"){
      this.app.work.tab="mobile"
      this.app.work.mobile.prepareMapping(id)
      return this.app.go("bench")
    }
    if(action==="job-scan"){
      const job=await this.app.api.get("job.get",{id})
      if(job.uri){
        await this.app.jump({uri:job.uri,view:"sqlite"})
        await this.app.work.db.showRecovery(id)
        this.app.paint()
      }
      return
    }
    if(action==="job-output"){
      const output=await this.app.api.call("job.get",{id})
      return this.app.showOutput(output.summary,output.data,output.artifact_path)
    }
    if(action==="job-filter")this.filter=id
    if(action==="job-select")this.selected=id
    if(action==="job-cancel") await this.app.api.get("job.cancel",{id})
    if(action==="job-retry"){const job=await this.app.api.get("job.retry",{id});this.selected=job.id;this.filter=""}
    if(action==="job-cancel"||action==="job-retry") await this.app.reload()
    else this.app.paint()
  }
}
