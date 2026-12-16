import type { Params, Method, Result, Page, VfsNode, ControlEvent, HumanCard, Track } from "./protocol.js"

export type Dict = Record<string, unknown>
export interface Project { id:string, name:string, folder:string, created:string, description:string, archived:boolean, demo?:boolean }
export interface Job {
  engine?:string,captions?:number,batch?:string,scan_id?:string,format?:string,evidence_state?:string,
  run_id?:string,version?:number,qid?:string,task_id?:string,answer_id?:string,review_id?:string,review_issue?:string,distinct_values?:number,
  hits?:number, id:string, name:string, state:string, origin:string, stage:string, progress:number, files:number, done:number,
  units?:number, candidates?:number, inspected?:number, skipped?:number, filtered?:number, verified?:boolean,
  partial?:boolean, counts?:Record<string,number>, distinct_cells?:number,
  related?:number, dependencies?:number, layers?:number,
  message?:string, order?:string, output_uri?:string, bytes?:number, processed_bytes?:number, interactive?:boolean, operation?:string,
  value?:string, uri?:string,
  cached:number, warnings:number, stages:Record<string,number>, error?:string, elapsed_ms?:number, created:string
}
export interface MediaProfile extends Dict {
  format:string,bytes:number,category:string,display_width?:number,display_height?:number,orientation?:number,
  name:string,tags:number,issues:number,error?:string,frames?:number,channels?:number,bits?:number,codec?:number,
  sample_rate?:number,alignment?:number,data_offset?:number,duration_ms?:number,sha256:string
}
export interface MediaLocation {
  rect_ppm?:number[],pixels?:number[],first_frame?:number,end_frame?:number,start_ms?:number,end_ms?:number,
  offset?:number,bytes?:number
}
export interface MediaRow extends Dict {
  id?:string,origin?:string,engine?:string,state?:string,type?:string,decision?:string,version?:number,
  group?:string,key?:string,text?:string,issue?:string,reason?:string,operator?:string,correction?:string,
  relative?:string,uri?:string,source?:string,output_uri?:string,sha256?:string,ordinal?:number,bytes?:number,
  offset?:number,location?:MediaLocation,review?:{correction?:string,operator:string,reason:string},
  run_id?:string,obs_id?:string,path?:string,mapped_uri?:string,field?:string,kind?:string,
  reference?:boolean,distance?:number,rendition?:string,captions?:number,issues?:number,
  tokens?:{text:string,location?:MediaLocation}[]
}
export interface MediaEngine {engine:string,name:string,languages?:string[],state:string,reason?:string}
export interface GeoPoint {
  uri:string,relative:string,kind:string,ref:string,latitude?:string,longitude?:string,coordinate_system?:string,
  offset?:number,issue?:string,device?:string,user_space?:string,raw_time?:unknown,field?:string,
  local?:string,utc?:string,run_id?:string,obs_id?:string,mapped_uri?:string,source_kind?:string,state?:string
}
export type MediaPage=MobilePage<MediaRow> & {
  references?:number,paths?:number,exact_paths?:number,distinct_digests?:number,compared?:number,
  matches?:number,perceptual?:boolean,observations?:number
}
export interface DiskSource {index:number,uri:string,relative:string,size:number,sha256:string,kind:string}
export interface DiskLocation extends Dict {
  uri?:string,segment?:number,physical?:number|null,length:number,codec:string,logical?:number|null,file_offset?:number
}
export interface DiskRow extends Dict {
  partition?:number,entry?:number,state?:string,path?:string,bytes?:number,available_bytes?:number,
  locator?:DiskLocation,offset?:number,sha256?:string,uri?:string,reason?:string,format?:string,
  index?:number,directory?:boolean,partial?:boolean
}
export interface DiskStatistics {
  states:Record<string,number>,visible_entries:number,volumes:number,distinct_file_hashes:number,issues:number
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
  verification?:{level:string,label:string,sha256:string,commit?:number,media?:{id:string,version:number}},
  related?:{uri:string,sha256:string,role:string}[],
  uri:string, sha256:string, source:string, source_sha256:string, location:Dict, accepted:boolean
}
export interface Gate { verification?:string, accepted:boolean, issues:string[], expected:string|null, kind:string, job?:string }
export interface Builtin {
  id:string, category:string, name:string, description:string, view:string, track:Track|"", kind:string
}
export interface Tool {
  id:string, status:string, names?:string[], tier:number, mode:string, path:string|null, version:string|null,
  category:string, fallback:string, binding:string,origin:string,policy?:string,kinds?:string[],template?:string[]
}
export interface Task extends EvidenceLink { investigation?:string,id:string, state:string, text:string, host:string, ts:string }
export interface Skill { id:string, title:string, description:string }
export interface TextPage { text:string, next:number|null }
export interface VM {
  node:string, uri:string, network:string, format:string, vmx:string, plan:string, overlay:string, mode:string,
  linked?:boolean, plan_sha256?:string, vmx_sha256?:string,
  preflight?:{scheme:string,arch:string,arch_basis:string,arch_source?:string|null,accelerator:string,
    recommended_storage:string,boot_blockers:string[],partial:boolean,arch_conflict?:boolean,
    storage_hint?:string,unlock_required?:string,fstab_hint?:string,fstab_devices?:string[]},
  owner:string, state:string, detected:boolean, revision:number, sha256:string,
  snapshots:{name:string,ts:string,revision:number}[]
}
export interface TablePage {
  columns:string[], rows:(string|null)[][], next:number|null, types:string[][],
  fields:{row:number,column:number,size:number}[]
}
export type CellWindow = {requires_extraction:true,type:string}|{requires_extraction?:false,encoding?:string|null,size:number,start:number,hex:string,text:string|null,next:number|null,type:string}
export interface SqlSnapshot {
  source_uri:string,data_uri:string,sha256:string,current:boolean,commit_index:number,verified_commits:number,
  partial:boolean,wal_status:string,wal_uri?:string,commit_frame?:number,commit_page?:number
}
export interface SqlPosition {
  page:number,kind:string,uri:string,frame?:number,byte_range:[number,number]
}
export interface Finance {
  snapshot?:Pick<SqlSnapshot,"commit_index"|"current"|"sha256"|"data_uri">,
  table:string, column:string, unit:string, proof:string, net:string, income:string, expense:string,
  count:number, field:string, currency:string,currency_column?:string, net_cents:string, sql:string, params:string[], status:string|null
}
export interface AgentConfig {
  host:string, available:boolean, command:string, config:string, guide:string, skills:string[], cwd:string
}
export interface MobilePiece {row_index:number, part:number, json:string, last:boolean}
export interface MobileMetadata {section:"metadata", value:Dict}
export type MobilePage<T> = Page<T|MobilePiece|MobileMetadata> & {paged_metadata?:boolean,state_version?:number}
export interface MobileSource {
  identity_mapping?:{reason:string,value:unknown,version:number}
  verified_commits?:number,replayed_commits?:number,unreplayed?:number,segments?:number,resumed_segments?:number
  semantic_partial?:boolean, telegram?:{objects:number,unread_bytes:number,input_form:string,conflicting_rows:number},
  source_uri:string, relative:string, app_family:string, platform:string, user_space:string, source_role:string,
  state?:string, reason?:string, counts:Record<string,number>, queues:Record<string,number>, families:Record<string,number>, partial:boolean
}
export interface Attribution {parser:string|null,state:string,basis:string[]}
export interface CoverageRow extends MobileRef {
  segments?:number, staged_observations?:number
  routing?:Attribution,
  logical_uri?:string, mapped_uri?:string, child_uri?:string, child_kind?:string, entry?:number, extractable?:boolean, offset?:number,
  relative:string, state:string, reason:string, kind?:string, table?:string, column?:string, path?:string,
  total?:number|null, projected?:number, total_cells?:number|null, projected_cells?:number,
  read?:number|boolean, line?:number, app_family?:string, evidence_uri?:string, snapshot?:MobileRef["wal_snapshot"]
}
export function fileField(loc?:Dict):loc is Dict & {offset:number}{
  return !!loc&&["json_value","delimited_value","html_cell","html_text","html_attribute"].includes(String(loc.coordinates))
    &&Number.isSafeInteger(loc.offset)
}

// XML cell and shared-text ranges belong to two different ZIP members.
export function memberPosition(point:unknown){
  const loc=point as Dict|undefined
  const uri=loc?.member_uri,range=loc?.member_range
  if(typeof uri==="string"&&Array.isArray(range)&&range.length===2&&range.every(Number.isSafeInteger)
      &&range[0]>=0&&range[1]>=range[0])return {uri,offset:Number(range[0])}
}

export interface MobileRef {
  source_uri:string, obs_id?:string, run_id?:string, source_role?:string,
  wal_snapshot?:{wal_uri:string,commit_frame:number,offset:number,commit_index?:number}
  locator?:Dict & {row_commit?:number,wal_uri?:string,derived?:string,table?:string,line?:number,start_line?:number,offset?:number,
    byte_range?:number[],json_pointer?:string,key_path?:string[],sheet?:string,row?:number,coordinate?:string,
    member_range?:number[],member_uri?:string,member_header?:number,shared?:Dict}
}
export interface LinkEnd extends MobileRef {
  value?:unknown, label?:string, device?:string, user_space?:string, account_id?:string, app_family?:string,
  path?:string, role?:string, sha256?:string, rendition?:string, size?:number
}
export interface MobileLink {
  target_id:string, kind:string, status:string, basis:string[], counterevidence:string[], decision_version?:number,
  reason?:string, left?:LinkEnd, right?:LinkEnd, history?:Dict[]
}
export interface Lineage {source_group_count:number,confirmed_independent_count:number,unknown_source_count:number}
export interface HandoffReceipt {
  id:string, uri:string, status:string, handoff_id:string, media_count:number, report_count:number,
  rows_seen:number, rows_mapped:number, rows_rejected:number, partial:boolean, version:number
}
export interface MobileMessage extends MobileRef,Lineage {
  evidence_state?:string,
  tl_status?:{status:string,layer?:number,constructor?:string,unread_range:number[]}, account_id?:string, app_package?:string,
  hits?:(MobileRef & {path:(string|number)[],match:string,value:unknown})[],
  row_conflicts?:(MobileRef & {field:string,candidates:{origin:string,value:unknown,column:string,path:(string|number)[],byte_range?:number[],layer?:number}[]})[],
  layer:string, source_kind?:string, local_msg_id?:string|number, server_msg_id?:string|number, chat_name?:string,
  sender_candidates?:unknown[], sender_conflict?:boolean, direction?:string, media_type?:string, record_status?:string,
  source_fields?:Dict, input_form?:string,
  attribution?:Attribution,
  obs_id:string, target_id:string, app_family:string, user_space:string, version_tag:string, event_type?:string,
  chat_id?:string|number, msg_id?:string|number, sender_name?:string, sender_id?:string|number,
  sent_ts?:string|number, sent_ns?:number, body_text?:unknown, card_title?:string, url?:string, attachment?:unknown,
  body_source?:MobileRef & {obs_id:string}, weak_reason?:string, conflicts:string[], independent_source_count:number
}
export interface MobileHistory extends MobileRef {
  section?:"snapshots"|"windows"|"boundaries", selectable?:boolean, run_status?:string,
  partial?:boolean, tables?:Dict, start?:number, end?:number, events?:number, incomplete?:number[],
  db_size_after_commit?:number, visible_commit_range?:[number,number], missing_in_final?:boolean|null,
  evidence_state?:string, matching_live_tables?:string[], duplicate_occurrence?:boolean,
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
  column_profiles?:{column:string, storage:Dict, time_units:Dict, formats:Dict,suggestions:Record<string,string[]>}[],
  schema_sha256?:string, join_candidates?:Dict[], join_search_partial?:boolean
}
export type MobilePreview = MobilePage<MobileTemplateRow> & {
  rule?:Dict,can_apply?:boolean, join_inflation?:boolean, counterexamples?:Dict[], orphan_fks?:Dict[],
  missing_columns?:Dict[], missing_tables?:string[], base_count?:number, joined_count?:number,
  projected_count?:number, schema_mismatches?:Dict[]
}
export interface MobileTotal {currency:string,project?:string,display_amount:string|null,calculation:string|null}
export interface MobileScore {
  unique_correct:number, missing:number, unique_wrong:number, conflict_with_truth:number,
  conflict_without_truth:number, extra_keys:number
}
export interface SearchHit {
  match_byte_range?:[number,number],match_line?:number,encoding?:string,run_id?:string,obs_id?:string,
  media_id?:string,version?:number,origin?:string,engine?:string,
  layer:string,uri:string,relative:string,locator?:MobileRef["locator"],path?:(number|string)[], value?:unknown,
  table_index?:number,column_index?:number,sqlite_ref?:{column:string,bytes:number,storage:string,encoding:string|null,sha256:string},field_byte_range?:[number,number],
  value_is_context?:boolean, match?:string, state?:string, line?:number, offset?:number, table?:string, commit?:number,
  hits?:number, issues?:Dict[],instants?:string[]
}
export interface OrderInfo {
  id:string,mode:string,state:string,tool:string,created:string,outputs:number,partial:boolean,issues:number,
  reason?:string,handoff?:string,seal:string
}
export interface DeliveryInfo {
  id:string,package:string,generated:string,current:number,objects:number,gaps:number,members:number,
  reports:boolean,include_evidence:boolean,size:number,sha256:string,case_restorable:boolean
}
export interface ObjectField extends Dict {
  id?:number,parent?:number,depth?:number,type?:string,index?:number,offset?:number,end?:number,size?:number,
  issue?:string,section?:string,key?:string,text?:string,field_number?:number,payload_range?:[number,number]
}
type RosterRow={actor:string|number,present:number,posts:number,former:number,uncertain:number,
  removed:number,revoked:number,refs:Record<string,{run_id:string,obs_id:string}>}
type IMTable={tables:number,rows_read:number,complete:boolean}
export interface ActivityGroup {
  platform:string,device:string,user_space:string,package:string,event:string,records:number,files:number,timed:number,origin:string,resources:number,keyed:number
}
export interface ActivityRow extends Omit<ActivityGroup,"records"|"timed"|"files"|"resources"|"keyed"> {
  uri:string,relative:string,kind:string,family:string,obs_id:string,run_id:string,preview?:string,characters?:number,
  sec:number|null,nano:number|null,utc?:string,local?:string,zone?:string,clock?:Dict,locator:Dict,layout?:string,
  status:string,msg_id?:number|string,evidence_state?:string
}
export interface ThreadItem {
  thread_id:string,run_id:string,source_uri:string,relative:string,app_family:string,user_space:string,
  account_id?:string,app_package?:string,platform?:string,device?:string,source_role?:string,
  threads?:number,records:number,primary_rows:number,undated:number,conflicts:number|string[],
  identity?:string,chat_id?:string|number|null,chat_name?:string|null,title_changed?:boolean,
  last_sec?:number|null,last_nano?:number|null,obs_id:string,msg_id?:number|string,
  source_kind?:string,sender_id?:number|string,sender_name?:string,layer:string,
  event_type?:string,direction?:string,record_status?:string,version_tag?:string,media_type?:string,
  sender_conflict?:boolean,body_text?:unknown,body_preview?:string,body_characters?:number,
  sec?:number|null,nano?:number|null,hits?:MobileMessage["hits"],parent_msg_id?:string|number,
  reply_to_msg_id?:string|number,event?:string,commit_index?:number,diff?:Dict,locator?:Dict
}
export interface Replies {
  "analysis.structure": MobilePage<ObjectField> & {codec:string,state:string,unknown:number,source_bytes:number,
    node_count:number,selection_sha256:string,whole_source:boolean,range:[number,number],candidates?:string[],
    issue?:{reason:string,offset:number,unread_range:[number,number]}}
  "activity.groups": MobilePage<ActivityGroup> & {zone:string}
  "activity.events": MobilePage<ActivityRow> & {zone:string}
  "activity.roster": MobilePage<RosterRow> & {summary:Record<string,number>,mode:string,
    coverage:{catalog_complete?:boolean,messages?:IMTable,membership?:IMTable},run_id:string,obs_id:string,uri:string,family:string}
  "activity.get": MobilePage<{section:string,value:Dict,deferred?:{entry:number,bytes:number}}> & {uri:string,run_id:string,obs_id:string}
  "tools.orders": Page<OrderInfo>
  "tools.order": MobilePage<{section:string,value:unknown}> & {order:OrderInfo}
  "tools.finish": OrderInfo
  "project.export": DeliveryInfo
  "project.packages": Page<DeliveryInfo>
  "project.verify": MobilePage<{stage:string,issue:Dict}> & {
    check:string,verified:boolean,ts:string,issues:number,package:string,sha256:string,members:number,
    include_evidence:boolean,case_restorable:boolean,current:number,contained:number,unavailable:number,
    answers_rebuilt:boolean,audit_rows:number
  }
  "analysis.find": Job
  "analysis.found": MobilePage<SearchHit> & {job_state:string,stale?:boolean,verified:boolean,hits:number,partial:boolean,
    files:number,done:number,warnings:number}
  "case.status": Status
  "case.import": Job
  "archive.extract": Job
  "archive.unlock": Job
  "media.status": MobilePage<MediaEngine>
  "media.inspect": MediaPage
  "media.process": Job
  "media.attach": Job
  "media.record": {id:string,version:number,output_uri:string}
  "media.review": {id:string,version:number,state:string}
  "media.search": MediaPage
  "media.similar": MediaPage
  "media.places": MobilePage<GeoPoint> & {zone:string}
  "disk.plan": MobilePage<DiskSource> & {mode:string,segments:number,order:string,physical_bytes:number}
  "disk.scan": Job
  "disk.contents": MobilePage<DiskRow> & {
    id:string,section:string,logical_sha256:string,statistics?:DiskStatistics,partial:boolean,verified:boolean
  }
  "disk.materialize": Job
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
  "job.resume": Job
  "analysis.stats": Stats
  "analysis.search": Page<Entity>
  "analysis.progress": MobilePage<Dict> & {status:string,segments:number,observations?:number,resumed?:number,updated?:string,
    wal_through?:number,wal_first?:number,wal_total?:number,wal_events?:number,wal_windows?:number,wal_resumed?:number}
  "analysis.coverage": MobilePage<CoverageRow> & {state_version:number,total:number|null,unknown_sources:number,
      discovered?:number,known_sqlite?:number,states?:Record<string,number>}
  "analysis.detail": TextPage & {id:string,total:number}
  "analysis.timeline": MobilePage<Entity>
  "handoff.list": MobilePage<HandoffReceipt & {section?:string,value?:Dict}> & {state_version:number}
  "handoff.inspect": MobilePage<{section:string,value:unknown}> & {ready:boolean,can_align:boolean,
    reports:number, media:number, issues:number, state_version:number, sha256:string}
  "handoff.apply": HandoffReceipt & {state_version:number}
  "handoff.revert": {id:string,state_version:number}
  "handoff.contribution": MobilePage<Lineage & {section:string,target_id:string,field?:string,
    candidate?:MobileCandidate,tool?:string,build?:string,supports_display?:boolean,conflict?:boolean}> & {state_version:number}
  "mobile.threads": MobilePage<ThreadItem> & {section:string,state_version:number,
    records?:number,anchor_index?:number|null,start?:number,has_key?:boolean}
  "mobile.inventory": MobilePage<MobileSource> & {state_version:number,issue_count?:number}
  "mobile.messages": MobilePage<MobileMessage> & {state_version:number,view:string,incomplete_index:boolean}
  "mobile.links": MobilePage<MobileLink> & {state_version:number}
  "mobile.history": MobilePage<MobileHistory>
  "mobile.diff": MobilePage<MobileDiff> & {state_version:number,summary:Record<string,number>}
  "mobile.trace": MobilePage<{section:string,value:Dict}> & Lineage & {independent_source_count:number,occurrence_count:number,unique_content_count:number}
  "mobile.decide": {version:number,state_version:number,action:string,target_id?:string}
  "mobile.template": MobilePreview | Job | {version:number,name?:string,run_id?:string,counts?:Record<string,number>}
  "ledger.certify": {status:string,field:string,amount:string|null,cents:string|null,proof:string,uri?:string,
    version:string,issues:number,project?:string,unit?:string,currency?:string,counts:Record<string,number>}
  "ledger.inspect": MobilePage<Dict> & {status:string,proof:string}
  "mobile.ledger": MobilePage<{section:string,value:Dict}> & {
    totals?:MobileTotal[],formula:string,proof:string,counts:Record<string,number>,display_unit:string
  }
  "mobile.benchmark": MobilePage<{key:string,states:Record<string,string>}> & {
    dataset_class:"DEMONSTRATION"|"CALLER_SUPPLIED",ranking_eligible:boolean,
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
  "investigation.start": Job
  "investigation.list": Page<Job>
  "investigation.get": MobilePage<Dict> & {job:Job,task_state:string,stale:boolean,stale_reason?:string,
    review_state?:string,notes:string[],verified:boolean}
  "investigation.verify": Gate & {candidate:number,digest:string,signable:boolean}
  "investigation.review": HumanCard
  "investigation.sign": {id:string,qid:string,answer_id:string,verification:Dict,signature:Dict}
  "human.review": HumanCard
  "human.ask": HumanCard
  "human.get": HumanCard
  "human.respond": HumanCard
  "questions.list": Page<Question>
  "answer.list": Page<Answer>
  "answer.verify": Gate
  "answer.submit": Gate|Answer
  "answer.evidence": TextPage & {id:string,total:number,reason:string,state:string}
  "gate.compute": {kind:string,value?:string,queued?:boolean,job?:string}
  "agent.setup": AgentConfig
  "agent.list": Page<Task>
  "agent.task": Task
  "tools.native": Page<Builtin> & {total:number}
  "tools.list": Page<Tool> & {total:number,native:Record<string,string>}
  "tools.probe": Tool
  "tools.set_path": Tool
  "sql.integrity": MobilePage<Dict> & {check:string,structural:string,foreign_keys:string,current_confirmed:boolean,
    status:string,commit_index:number|null,signature:string,unregistered:string[]}
  "sql.recover": Job
  "sql.recovered": MobilePage<Dict> & {job_state:string,verified:boolean,total:number,total_known:boolean,partial:boolean}
  "sql.commits": Page<{commit_index:number,selectable:boolean,current:boolean}> & {
    source_uri:string,verified_commits:number,wal_status:string,first_comparable_commit:number,partial:boolean,current_commit:number|null}
  "sql.snapshot": SqlSnapshot
  "sql.extract": {uri:string,source_uri:string,sha256:string,size:number,storage:"text"|"blob",encoding:string|null,commit_index:number}
  "sql.locate": MobilePage<SqlPosition> & {physical_status:string,rowid?:number,key?:Dict}
  "sql.schema": MobilePage<string> & {total:number,data_uri:string}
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
  if(endpoint==="rpc"){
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
  table(uri:string,table:string|number,offset=0,limit=50,signal?:AbortSignal):Promise<TablePage> {
    return bridge(this.scoped(signal),"table",{uri,...typeof table==="string"?{table}:{table_index:table},offset,limit,project:this.project})
  }
  cell(uri:string,table:string|number,offset:number,column:number,start:number,signal?:AbortSignal):Promise<CellWindow>{
    return bridge(this.scoped(signal),"table",{uri,...typeof table==="string"?{table}:{table_index:table},offset,column,start,limit:1,project:this.project})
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
