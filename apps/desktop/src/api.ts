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
export interface Clue extends EvidenceLink { id:string, text:string, ts:string, tag:string, unlocked_jobs?:string[] }
export interface Review { id:string, uri:string, reason:string, status:string, note?:string }
export interface Question { qid:string, text:string, state:string, rule:Dict, track:Track, value?:string, answer_id?:string, stale_reason?:string }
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
export interface MobilePiece {row_index:number, part:number, json:string, last:boolean}
export interface MobileMetadata {section:"metadata", value:Dict}
export type MobilePage<T> = Page<T|MobilePiece|MobileMetadata> & {paged_metadata?:boolean,state_version?:number}
export interface MobileSource {
  source_uri:string, relative:string, app_family:string, platform:string, user_space:string, source_role:string,
  counts:Record<string,number>, queues:Record<string,number>, families:Record<string,number>, partial:boolean
}
export interface MobileRef {
  source_uri:string, obs_id?:string, source_role?:string,
  wal_snapshot?:{wal_uri:string,commit_frame:number,offset:number}
  locator?:Dict & {wal_uri?:string,derived?:string,table?:string,line?:number,start_line?:number,offset?:number,
    byte_range?:number[],json_pointer?:string,key_path?:string[],sheet?:string,row?:number}
}
export interface MobileMessage extends MobileRef {
  obs_id:string, target_id:string, app_family:string, user_space:string, version_tag:string, event_type?:string,
  chat_id?:string|number, msg_id?:string|number, sender_name?:string, sender_id?:string|number,
  sent_ts?:string|number, sent_ns?:number, body_text?:unknown, card_title?:string, url?:string, attachment?:unknown,
  body_source?:MobileRef & {obs_id:string}, weak_reason?:string, conflicts:string[], independent_source_count:number
}
export interface MobileHistory extends MobileRef {
  tier?:string, table?:string, table_candidate?:string, event?:string, version_tag:string, verified_commit?:boolean,
  commit_index?:number, commit_frame?:number, first_frame?:number, last_seen_commit?:number, first_missing_commit?:number,
  diff?:Record<string,{before:unknown,after:unknown}>, page?:number, offset?:number, byte_range?:number[],
  byte_ranges?:number[][], commit_page?:number, commit_byte_range?:number[], values?:unknown[], row?:Dict
}
export type MobileCandidate = MobileRef & {value:unknown,raw_value?:unknown}
export interface MobileField {
  status:string, target_id:string, left:MobileCandidate[], right:MobileCandidate[], missing_reason?:string,
  adjudication?:{source_uri:string,reason:string}, excluded?:MobileCandidate[]
}
export type MobileDiff =
  | {status:string, target_id:string, chat_id?:string|number, msg_id?:string|number, version_tag:string,
     sources:MobileRef[], fields:Record<string,MobileField|string>, paged_fields?:boolean}
  | {target_id:string, field:string, detail:MobileField}
  | {status:"weak_candidate", side:string, reason:string, observation:MobileRef & Dict, target_id?:string}
export interface MobileTemplateRow extends Dict {
  table?:string, columns?:string[], tag?:string, sample_count?:number, partial?:boolean, fields?:Dict
}
export type MobilePreview = MobilePage<MobileTemplateRow> & {
  can_apply?:boolean, join_inflation?:boolean, counterexamples?:Dict[], orphan_fks?:Dict[],
  missing_columns?:Dict[], missing_tables?:string[], base_count?:number, joined_count?:number
}
export interface MobileTotal {currency:string,project?:string,display_amount:string|null,calculation:string|null}
export interface MobileScore {
  unique_correct:number, missing:number, unique_wrong:number, conflict_with_truth:number,
  conflict_without_truth:number, extra_keys:number
}
export interface Replies {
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
  "mobile.inventory": MobilePage<MobileSource> & {state_version:number}
  "mobile.messages": MobilePage<MobileMessage> & {state_version:number,view:string,incomplete_index:boolean}
  "mobile.history": MobilePage<MobileHistory>
  "mobile.diff": MobilePage<MobileDiff> & {state_version:number,summary:Record<string,number>}
  "mobile.trace": MobilePage<{section:string,value:Dict}> & {independent_source_count:number,occurrence_count:number,unique_content_count:number}
  "mobile.decide": {version:number,state_version:number,action:string,target_id?:string}
  "mobile.template": MobilePreview | {version:number,name?:string,run_id?:string,counts?:Record<string,number>}
  "mobile.ledger": MobilePage<{section:string,value:Dict}> & {
    totals?:MobileTotal[],formula:string,proof:string,counts:Record<string,number>,display_unit:string
  }
  "mobile.benchmark": MobilePage<{key:string,states:Record<string,string>}> & {
    truth_count:number,scores:Record<string,MobileScore>,vs_union:{net_delta:number,regressions:number},
    vs_best:{net_delta:number},best_tool:string,needs_fix:boolean
  }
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

// Preserve native 64-bit IDs and integer amounts through both ordinary and split JSON rows.
export function mobileJSON(text:string,ledger=false) {
  return JSON.parse(text.replace(/"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[Ee][+-]?\d+)?/g, token=>{
    if(token.startsWith('"'))return token
    // A decimal amount must reach Decimal without a floating point conversion.
    if(ledger&&/[.Ee]/.test(token))return JSON.stringify(token)
    return /^-?\d{16,}$/.test(token)&&!Number.isSafeInteger(Number(token))?JSON.stringify(token):token
  }))
}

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
  if(endpoint==="rpc" && (request as {method:string}).method.startsWith("mobile.")){
    return mobileJSON(await reply.text()) as T
  }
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
