import type { Params, Method, Result, Page, VfsNode, ControlEvent, HumanCard, Track } from "./protocol.js"

export type Dict = Record<string, unknown>
export interface Project { id:string, name:string, folder:string, created:string, description:string, archived:boolean, demo?:boolean }
export interface Job {
  id:string, name:string, state:string, origin:string, stage:string, progress:number, files:number, done:number,
  related?:number, dependencies?:number, layers?:number,
  message?:string, output_uri?:string, bytes?:number, processed_bytes?:number, interactive?:boolean, operation?:string,
  value?:string, uri?:string,
  cached:number, warnings:number, stages:Record<string,number>, error?:string, elapsed_ms?:number, created:string
}
export interface Entity {
  id:string, name:string, relative?:string, uri:string, track:Track, type:string, offset:number, line?:number, data:Dict
}
export interface Settings {
  agent:string, endpoint:string, model:string, watch_imports:boolean, follow_agent:boolean,
  timezone:string, workers:number, export_format:string, projects_dir:string
}
export interface Preferences { values:Settings, overrides:string[], root:string, case_root:string, scope:string }
export interface Stats { tracks:Record<Track,number>, total:number, files:Record<string,number> }
export interface Status { project:string, name:string, counts:Record<string,number>, pending:number, seq:number }
export interface EvidenceLink {
  uri?:string, sha256?:string, qid?:string, entity?:string,
  location?:{table?:string,line?:number,offset?:number}
}
export interface Clue extends EvidenceLink { id:string, text:string, ts:string, tag:string }
export interface Review { id:string, uri:string, reason:string, status:string, note?:string }
export interface Question { qid:string, text:string, state:string, rule:Dict, track:Track, value?:string, answer_id?:string }
export interface Answer {
  id:string, qid:string, value:string, ts:string, command:string, rule:Dict, entity?:string,
  related?:{uri:string,sha256:string,role:string}[],
  uri:string, sha256:string, source:string, source_sha256:string, location:Dict, accepted:boolean
}
export interface Gate { accepted:boolean, issues:string[], expected:string|null, kind:string, job?:string }
export interface Builtin {
  id:string, category:string, name:string, description:string, view:string, track:Track|"", kind:string
}
export interface Tool {
  id:string, status:string, names?:string[], tier:number, mode:string, path:string|null, version:string|null,
  category:string, fallback:string, binding:string,origin:string,policy?:string,kinds?:string[],template?:string[]
}
export interface Task extends EvidenceLink { id:string, state:string, text:string, host:string, ts:string }
export interface Skill { id:string, title:string, description:string }
export interface TextPage { text:string, next:number|null }
export interface VM {
  node:string, uri:string, network:string, format:string, vmx:string, plan:string, overlay:string, mode:string,
  linked?:boolean, plan_sha256?:string, vmx_sha256?:string,
  owner:string, state:string, detected:boolean, revision:number, sha256:string,
  snapshots:{name:string,ts:string,revision:number}[]
}
export interface TablePage { columns:string[], rows:(string|null)[][], next:number|null }
export interface Finance {
  table:string, column:string, unit:string, proof:string, net:string, income:string, expense:string,
  count:number, net_cents:string, sql:string, params:string[], status:string|null
}
export interface AgentConfig {
  host:string, available:boolean, command:string, config:string, guide:string, skills:string[], cwd:string
}
interface Replies {
  "case.status": Status
  "case.import": Job
  "archive.unlock": Job
  "disk.extract": Job
  "project.list": Page<Project> & {active:string}
  "project.create": Project
  "project.edit": Project
  "project.open": Project
  "project.demo": {project:string,job:Job}
  "settings.get": Preferences
  "settings.update": Preferences
  "settings.reset": Preferences
  "job.get": Job
  "job.list": Page<Job>
  "job.retry": Job
  "analysis.stats": Stats
  "analysis.search": Page<Entity>
  "analysis.detail": TextPage & {id:string,total:number}
  "analysis.timeline": Page<Entity>
  "manifest.get": Page<Dict>
  "vfs.list": Page<VfsNode>
  "vfs.resolve": VfsNode & {stamp:string}
  "events.poll": {items:ControlEvent[],after:number,gap:boolean}
  "clue.add": Clue
  "clue.list": Page<Clue>
  "review.list": Page<Review>
  "review.update": Review
  "human.list": Page<HumanCard>
  "human.ask": HumanCard
  "human.get": HumanCard
  "human.respond": HumanCard
  "questions.list": Page<Question>
  "answer.list": Page<Answer>
  "answer.verify": Gate
  "answer.submit": Gate|Answer
  "gate.compute": {kind:string,value?:string,queued?:boolean,job?:string}
  "agent.setup": AgentConfig
  "agent.list": Page<Task>
  "agent.task": Task
  "tools.native": Page<Builtin> & {total:number}
  "tools.list": Page<Tool> & {total:number,native:Record<string,string>}
  "tools.probe": Tool
  "tools.set_path": Tool
  "sql.schema": Page<string>
  "sql.finance": Finance
  "sql.query": {proof:string, columns:string[],rows:(string|number|null)[][]}
  "report.preview": TextPage & {total:number,completed:number}
  "skills.list": Page<Skill>
  "skills.get": TextPage
  "vm.list": Page<VM>
  "vm.plan": VM
  "vm.control": VM
}
type Data<K extends Method> = K extends keyof Replies ? Replies[K] : Dict
type Paged = {[K in keyof Replies]: Replies[K] extends Page<unknown> ? K : never}[keyof Replies]
type Row<K extends Paged> = Replies[K] extends Page<infer T> ? T : never

declare global {
  interface Window {
    __TAURI__?: { core:{invoke:<T>(method:string, args:{request:unknown})=>Promise<T>} }
    webkit?: {messageHandlers?:{chooseEvidence?:{postMessage:(arg:string)=>Promise<string>}}}
  }
}
const fragment = location.hash.slice(1)
if (/^[0-9a-f]{64}$/.test(fragment)) {
  sessionStorage.setItem("fd.session", fragment)
  history.replaceState(null, "", location.pathname)
}
const token = sessionStorage.getItem("fd.session") ?? ""
export const chooseEvidence = window.webkit?.messageHandlers?.chooseEvidence
export const desktopMode = window.__TAURI__ ? "Tauri" : chooseEvidence ? "WebKit" : "本机预览"

async function bridge<T>(signal:AbortSignal, endpoint:string, request:unknown, binary=false):Promise<T> {
  signal.throwIfAborted()
  if (window.__TAURI__) {
    const result=await window.__TAURI__.core.invoke<T>(endpoint, {request})
    signal.throwIfAborted()
    return result
  }
  if (!token) throw new Error("此会话缺少访问凭据，请打开启动脚本输出的完整地址")
  const reply = await fetch("/"+endpoint, {
    signal, method:"POST", headers:{"Content-Type":"application/json","X-ForenDock":token},
    cache:"no-store", credentials:"omit", redirect:"error", body:JSON.stringify(request),
  })
  if (!reply.ok) throw new Error((await reply.json()).message || "本机服务连接异常")
  return binary ? await reply.arrayBuffer() as T : await reply.json() as T
}

export class Client {
  readonly project:string | null
  private session=new AbortController()
  close(){this.session.abort()}
  resume(){if(this.session.signal.aborted)this.session=new AbortController()}
  constructor(project:string|null=null) { this.project = project }
  private scoped(signal?:AbortSignal){
    return signal?AbortSignal.any([this.session.signal,signal]):this.session.signal
  }
  call<K extends Method>(method:K, params:Params[K],signal?:AbortSignal):Promise<Result<Data<K>>> {
    return bridge(this.scoped(signal),"rpc", {method, params, project:this.project})
  }
  async get<K extends Method>(method:K, params:Params[K],signal?:AbortSignal):Promise<Data<K>> {
    return (await this.call(method,params,signal)).data
  }
  async page<K extends Paged>(method:K, params:Params[K], cap=200,signal?:AbortSignal):Promise<Page<Row<K>>> {
    const scope=this.scoped(signal)
    const items:Row<K>[]=[]
    let cursor = "cursor" in params && typeof params.cursor==="number" ? params.cursor : 0
    while (true) {
      const page:Page<unknown> = await this.get(method, {...params,cursor},scope)
      scope.throwIfAborted()
      if(!Array.isArray(page.items)) throw new Error("返回的分页记录无效")
      items.push(...page.items as Row<K>[])
      if (page.next===null || items.length>=cap) return {items,next:page.next}
      if (page.next<=cursor) throw new Error("分页位置没有前进")
      cursor=page.next
    }
  }
  table(uri:string,table:string,offset=0,limit=50):Promise<TablePage> {
    return bridge(this.session.signal,"table",{uri,table,offset,limit,project:this.project})
  }
  locate(uri:string,line:number,signal?:AbortSignal):Promise<{offset:number,encoding:string}> {
    return bridge(this.scoped(signal),"locate",{uri,line,project:this.project})
  }
  async window(uri:string,offset=0,length=4096,signal?:AbortSignal):Promise<Uint8Array> {
    return new Uint8Array(await bridge<ArrayBuffer>(this.scoped(signal),"window",{uri,offset,length,project:this.project},true))
  }
  async image(uri:string,kind:string,signal?:AbortSignal):Promise<string> {
    const scope=this.scoped(signal)
    const bytes = await bridge<ArrayBuffer>(scope,"image",{uri,project:this.project},true)
    scope.throwIfAborted()
    return URL.createObjectURL(new Blob([bytes],{type:"image/"+kind}))
  }
}
