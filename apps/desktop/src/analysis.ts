import type {Entity,Dict} from "./api.js"
import type {Desk, Values} from "./desk.js"
import {trackButtons} from "./desk.js"
import {h,icon,ib,button,badge,empty,option,pretty,rows,trackName,modal,submit,put,message} from "./ui.js"
import type {Track} from "./protocol.js"

const labels:Record<string,string>={
  signature:"文件签名",repair:"文件头修复",warning:"解析提示",review:"复核提示",disk:"磁盘布局",archive:"归档结构",embedded_signature:"嵌套签名",
  filesystem:"文件系统",disk_entry:"镜像目录项",history_entry:"历史命令",cron_entry:"计划任务",
  os:"系统版本",boot_log:"开机事件",connection:"运维连接",model:"本地模型",model_manifest:"模型清单",local_chat:"本机对话库",ollama:"Ollama 模型",
  registry:"注册表",shortcut:"Windows 快捷方式",pdf:"PDF 元数据",office:"文档属性与批注",trailing_data:"尾部附加数据",
  registry_value:"注册表值",registry_run:"启动项",sam_rid:"本地用户 RID",evtx:"事件日志摘要",windows_event:"Windows 事件",
  abx:"Android ABX",android_boot:"启动时间",android_build:"系统属性",android_package:"应用包",ios_file:"iOS 路径还原",ios_backup:"iOS 备份",
  mobile_app_summary:"移动应用记录汇总",mobile_unknown_queue:"移动应用待解析队列",sqlite_wal_history:"SQLite WAL 提交历史",
  ios_photos_summary:"iOS 照片资产汇总",plist_typed_summary:"Plist 值类型统计",harmony_kv_summary:"鸿蒙键值与事件汇总",
  harmony_module:"鸿蒙模块",harmony_preferences:"鸿蒙首选项",arkdata:"鸿蒙 ArkData",sqlite_pages:"SQLite 页结构",residual:"删除残留候选",
  llm_service:"模型服务",compose_service:"服务编排",service_link:"服务依赖",prompt:"提示词配置",document:"向量库文档",vector_store:"向量存储",vector_index:"向量索引",
  rdbms:"数据库实例",database:"SQLite 表",sql_dump:"SQL 结构",ledger:"资金流水",startup:"启动项",web:"站点配置",proxy:"反向代理",panel:"宝塔面板",
  panel_site:"建站记录",docker:"Docker 容器",cron:"定时计划",timezone:"系统时区",history:"操作统计",
  source_text:"原文字节区间",environment:"部署环境",environment_entry:"环境变量",web_directive:"站点指令",
  pe:"PE 文件画像",imports:"导入表",section:"节表熵值",elf:"ELF 文件画像",apk:"APK 包结构",dex:"DEX 常量与校验",network_literals:"网络常量",
  capture:"流量概览",dns:"DNS 查询",tcp:"TCP 会话",tls_sni:"TLS 主机名",http_file:"重组 HTTP 文件",traffic_review:"流量复核信号",
  pcap_note:"PCAPNG 注释与系统信息",stream_limit:"流量读取限制",
  can_pending:"等待 DBC 矩阵",can_frame:"CAN 信号帧",can_summary:"CAN 信号汇总",can_review:"异常报文候选",dbc:"DBC 矩阵",edr:"碰撞状态",tbox:"T-BOX 车辆识别",
  blf_frame:"BLF 原始帧",
  c2pa:"C2PA 来源声明",media_times:"多源时间比对",generation:"生成指纹",block_grid:"局部异常网格",extension_mismatch:"扩展名伪装",
  exif:"EXIF 定位",xmp:"XMP 声明",iptc:"IPTC 作者",audio:"音频结构",png_text:"PNG 文本",media_limit:"媒体读取限制",
}
const kinds:Record<Track,string[]>={
  computer:["source_text","model","model_manifest","ollama","local_chat","os","boot_log","connection","shortcut","registry","registry_value",
    "registry_run","sam_rid","evtx","windows_event","office","pdf","disk","filesystem","disk_entry","embedded_signature","review"],
  mobile:["abx","mobile_app_summary","mobile_unknown_queue","sqlite_wal_history","ios_file","ios_backup","ios_photos_summary",
    "plist_typed_summary","harmony_module","harmony_preferences","harmony_kv_summary","arkdata","residual","sqlite_pages",
    "android_build","android_package","android_boot"],
  server:["source_text","service_link","llm_service","compose_service","prompt","document","vector_store","vector_index","rdbms","ledger","panel_site","panel","web","proxy","docker","startup","database","cron","cron_entry","history","history_entry","environment","environment_entry","web_directive"],
  binary_program:["pe","section","imports","elf","apk","dex","network_literals"],
  network_pcap:["capture","traffic_review","http_file","pcap_note","dns","tls_sni","tcp","stream_limit"],
  iov_can:["edr","can_summary","can_review","can_pending","can_frame","blf_frame","tbox","dbc"],
  ai_forensics:["c2pa","extension_mismatch","block_grid","generation","png_text","media_times","exif","xmp","iptc","audio","media_limit","repair","trailing_data"],
}
const fields:Record<string,string>={
  method:"算法",format:"格式",utc:"UTC",duration:"持续秒数",packets:"包数",protocols:"协议",flags:"标志位",
  applications:"应用层记录",packet:"消息首包",body_packet:"消息体首包",bytes:"字节数",coding:"内容编码",mime:"MIME",
  stream_offset:"方向内偏移",message:"消息序号",sport:"源端口",dport:"目的端口",direction:"流量方向",
  first_packet:"首包编号",payload_bytes:"载荷字节",duplicate_sequences:"重传序列",conflicting_overlap:"片段冲突",
  incomplete:"不完整",start_epoch:"最早时间戳",end_epoch:"最晚时间戳",
  address:"地址",addresses:"网络地址",redactions:"受保护字段",host:"主机",port:"端口",name:"名称",type:"类型",source:"源地址",destination:"目的地址",http:"HTTP",signals:"信号",
  model:"设备型号",gps:"纬度 / 经度",local_time:"设备本地时间",actual:"实际格式",extension:"扩展名",architecture:"架构",
  entropy:"熵值",table_count:"数据表数",tables:"数据表",text:"原文",engine:"引擎",family:"系统",offset:"字节偏移",
  metadata:"元数据",parameters:"参数",properties:"属性",tensors:"张量数",version:"版本",conclusive:"可单独定性",
  signature:"签名校验",samples:"采样点",later_than_file:"晚于文件时间",size:"字节数",reason:"依据",elements:"元素数",
  vin:"VIN",valid:"校验通过",field:"字段",markers:"标记",region:"页内区域",confidence:"置信类型",values:"候选值",
  first_epoch:"首包时间戳",last_epoch:"末包时间戳",start_utc:"最早时间",end_utc:"最晚时间",claims:"来源声明",resources:"资源",bits:"位数",linker_utc:"链接时间",
  relative_seconds:"相对秒数",network:"隔离网段",vmx:"VMware 方案",overlay:"差分盘",id:"标识",
  directory:"所属目录",configuration:"配置",created:"创建时间",database:"数据库",segments:"分段",provider:"提供方",
  sha256:"SHA-256",path:"逻辑路径",page:"页码",files:"文件数",candidates:"候选数",partial:"部分结果",
  db_sha256:"主库 SHA-256",wal_sha256:"WAL SHA-256",wal_status:"WAL 状态",verified_commit:"有已验证提交",
  commits:"提交数",first_comparable_commit:"首个可比提交序号",replayed_commits:"已回放提交数",unverified_frames:"未验证帧数",
  tier:"恢复层级",commit_index:"提交序号",commit_frame:"提交帧号",page_size:"页大小（字节）",pages:"总页数",free_pages:"自由页数",inspected:"已检查页数",
  primary_count:"主表记录数",fts_count:"全文索引记录数",fts_supplemental_count:"索引补充数",deduplicated_count:"去重记录数",
  top_level_count:"顶层消息数",expanded_child_count:"展开子消息数",category_counts:"分类统计",observation_count:"观察记录数",
  families:"各应用记录数",events:"事件分布",queues:"待解析项分类",fields:"字段名",file:"文件",counts:"类型分布",
  metadata_only:"仅有元数据",thumbnail_only:"仅有缩略图",full_media_file:"已找到原片",within_20s_strict:"创建后不足 20 秒入库",
  file_id:"备份文件标识",domain:"备份域",name_verified:"文件名校验通过",member:"归档成员",
  partition:"分区号",cluster:"起始簇",clusters:"簇数",cluster_size:"每簇字节数",data_offset:"数据起点",attributes:"属性位",
  short_name:"短文件名",deferred:"有未自动提取项",invalid_long_name:"长文件名校验失败",command:"命令行",schedule:"调度规则",
  short_name_hex:"短名原始字节",short_name_codepage:"短名码页",short_name_gbk:"GBK 候选",long_name_offsets:"长名目录项偏移",
  logical_partitions:"逻辑分区",limit_offset:"预算停止位置",scheme:"分区方案",sector_size:"扇区字节数",
  epoch:"Unix 时间戳",last_write:"最后写入 UTC",reg_type:"注册表类型",value:"值",value_bytes:"值字节数",signed_minutes:"有符号偏移（分）",
  username:"用户名",rid:"RID",rid_offset:"RID 偏移",key_offset:"键偏移",value_offset:"值偏移",synchronized:"序列号一致",
  bins:"数据块",keys_visited:"已遍历键",entries:"结果数",root_cell:"根单元",conflicting_fields:"冲突字段",
  event_id:"事件 ID",record_id:"记录号",timestamp_utc:"记录时间 UTC",filetime:"FILETIME",event_id_offset:"事件 ID 偏移",
  dirty:"标记未同步",chunks:"日志块数",checked:"已校验",invalid_chunks:"损坏块",errors:"异常",records:"记录数",
  id_status:"事件 ID 状态",unresolved:"未识别 ID",next_offset:"后续偏移",unused_bytes:"未用字节",
  packing_candidate:"疑似压缩或打包",api_groups:"API 分组",executable:"程序",review:"复核",count:"数量",income:"收入",
  dtypes:"数据类型",metadata_count:"元数据项",units:"单位",first_booked:"最早记录",last_booked:"最晚记录",
  frames:"有效帧",invalid:"无效帧",window_frames:"窗口内帧数",displayed_frames:"抽样帧数",trigger:"触发时刻",
  channel:"通道",reasons:"复核原因",matrix:"信号矩阵",mux:"多路复用",
  frame:"帧号",container_offset:"容器起点",end_container_offset:"末段容器起点",uncompressed_offset:"容器内偏移",
  compressed:"压缩容器",timestamp_ns:"相对纳秒",time_base_ns:"时间单位（纳秒）",object_type:"对象类型",payload_hex:"载荷",
  remote_frames:"远程帧",unsupported_objects:"未解码对象",split_objects:"跨容器对象",extended:"扩展 ID",time:"记录秒数",
  services:"服务组件",networks:"网络",depends_on:"声明依赖",ports:"端口映射",endpoints:"服务参数",
  conditions:"依赖条件",dependency_lines:"依赖声明行",image:"镜像",line:"定义行",hosts:"站点域名",
  roots:"文档根目录",route:"路由",upstream:"反向代理目标",documents:"文档数",
  chunk:"数据块",label:"标签",language:"语言",translated_label:"本地化标签",omitted:"未收录条数",
  interface:"接口序号",section:"段序号",omitted_annotations:"未收录注释数",
  environment:"部署变量",environment_count:"共计变量",unindexed:"未展开项",unindexed_lines:"待复核行或条目序号",
  environment_partial:"序号未全部列出",mounts:"挂载映射",mount_count:"挂载总数",mounts_partial:"部分挂载",directives:"站点指令",
  working_dir:"工作目录",hostname:"主机名",verb:"命令类型",commands:"按序记录",schedules:"调度时间",key:"键名",
  timestamp_line:"时间戳行",timestamp_text:"原始时间标记",duration_seconds:"命令耗时（秒）",source_line:"原始记录",
}
const flags:Record<string,string>={rate_change:"频率突变",jump:"信号跳变",range:"超出量程",unknown_id:"未知帧 ID",out_of_order:"时间倒序",short_payload:"载荷短于 DBC"}
const frameGroup=(e:Entity)=>JSON.stringify([e.uri,e.data.channel,e.data.id])
const signalMap=(e:Entity)=>e.data.signals as Dict|undefined??{}
const reasons=(e:Entity)=>Array.isArray(e.data.review)?e.data.review.map(x=>flags[x]||String(x)):[]
function display(value:unknown):string {
  if(value===null)return "—"
  if(typeof value==="boolean")return value?"是":"否"
  if(Array.isArray(value))return value.map(display).join(" · ")||"—"
  if(typeof value==="object")return Object.entries(value).map(([k,v])=>k+" "+display(v)).join("  /  ")||"—"
  return String(value)
}
export function keyValues(obj:Dict,names:Record<string,string>={}) {
  const title=(k:string)=>Object.hasOwn(names,k)?names[k]:Object.hasOwn(fields,k)?fields[k]:k
  return h`<dl class="facts">${Object.entries(obj).map(([k,v])=>h`<dt title="${k}">${title(k)}</dt><dd>${display(v)}</dd>`)}</dl>`
}
function grid(data:Dict) {
  const scores=Array.isArray(data.scores)?data.scores.map(Number):[]
  const max=Math.max(1,...scores)
  const review=Array.isArray(data.review_cells)?data.review_cells:[]
  return h`<div class="grid-chart">
    <div class="heatmap" style="grid-template-columns:repeat(${Number(data.cols)||8},1fr)">
    ${scores.map((s,i)=>h`<span class="${review.includes(i)?"flagged":""}" title="区域 ${i} · ${s}" style="--score:${(Math.max(0,s)/max).toFixed(3)}"></span>`)}</div>
    <div><strong>${review.length} 个区域建议复核</strong><p>${data.method==="jpeg_ac_magnitude"?"JPEG 交流系数幅度":"相邻像素通道差分"} · ${data.cols} × ${data.rows}</p>
    <small>颜色表示相对强度，橙色标出离群块。仅作预筛。</small></div></div>`
}
function details(fact:Entity) {
  const d=fact.data
  if(fact.type==="disk_entry"){
    const {directory,on_demand,offset,...rest}=d
    return h`<div class="row">${badge(directory?"目录":"文件",directory?"":"green")}${on_demand===true&&badge("可按需提取","amber")}</div>${keyValues(rest)}`
  }
  if(fact.type==="block_grid") return grid(d)
  if(fact.type==="sqlite_wal_history"||fact.type==="sqlite_pages")return keyValues(d,{frames:"WAL 帧数",events:"历史事件数"})
  if(fact.type==="mobile_app_summary")return keyValues(d)
  if(fact.type==="c2pa") return h`<div class="claim">${Array.isArray(d.actions)&&d.actions.map(a=>h`${badge(a,"green")}${icon("chevron",12)}`)}${badge("签名未验证","amber")}</div>${keyValues({claims:d.claims,sha256:d.sha256})}`
  if(fact.type==="section") return h`<div class="entropy"><b>${d.name}</b><div class="progress"><i style="width:${Number(d.entropy)*12.5}%"></i></div>${d.entropy} / 8</div>${keyValues({offset:d.offset,size:d.size})}`
  if(fact.type==="document"||fact.type==="prompt") return h`<blockquote>${d.review?"此记录需要人工复核":d.text}</blockquote>
    <small>${d.engine} ${d.id} ${d.derived_line&&"· 派生件第 "+d.derived_line+" 行"}</small>`
  if(fact.type==="capture")return keyValues({format:d.format,packets:d.packets,duration:d.duration,protocols:d.protocols,
    applications:d.applications,start_utc:d.start_utc,end_utc:d.end_utc,first_epoch:d.first_epoch,last_epoch:d.last_epoch})
  if(fact.type==="http_file"||fact.type==="tcp"){
    const direction=String(d.source)+" · "+d.sport+"  →  "+d.destination+" · "+d.dport
    if(fact.type==="http_file")return keyValues({direction,mime:d.mime,coding:d.coding,bytes:d.bytes,packet:d.packet,
      body_packet:d.body_packet,message:d.message,stream_offset:d.stream_offset,sha256:d.sha256})
    return keyValues({direction,duration:d.duration,packets:d.packets,payload_bytes:d.payload_bytes,
      http:d.http,duplicate_sequences:d.duplicate_sequences,incomplete:d.incomplete,conflicting_overlap:d.conflicting_overlap})
  }
  if(fact.type==="pe")return keyValues({architecture:d.architecture,bits:d.bits,packing_candidate:d.packing_candidate,api_groups:d.api_groups,resources:d.resources,linker_utc:d.linker_utc})
  return keyValues(d)
}
export class Analysis {
  app:Desk
  track:Track="computer"
  kind=""
  term=""
  uri=""
  entries:Entity[]=[]
  next:number|null=null
  matrixUri=""
  signal=""
  private request?:AbortController
  constructor(app:Desk) {this.app=app}
  cancel(){
    this.request?.abort()
    this.request=undefined
  }
  select(track:Track,kind="",uri="") {
    this.cancel()
    Object.assign(this,{track,kind,uri,term:"",next:null,entries:[],signal:"",matrixUri:""})
  }
  async load(append=false,reset=false) {
    this.cancel()
    const request=this.request=new AbortController(),{signal}=request
    if(reset){
      this.entries=[]
      this.next=null
      this.app.paint()
    }
    try{
      const page=await this.app.api.page("analysis.search",{track:this.track,kind:this.kind||undefined,
        filter:this.term,uri:this.uri||undefined,cursor:append?(this.next??0):0},
        append?64:Math.max(this.track==="iov_can"?200:80,this.entries.length),signal)
      if(signal.aborted)return
      this.entries=append?[...this.entries,...page.items]:page.items
      this.next=page.next
    }catch(error){
      if(!signal.aborted)throw error
    }finally{
      if(this.request===request)this.request=undefined
    }
  }
  private priority(e:Entity) {
    const rank=kinds[this.track].indexOf(e.type)
    return rank<0?e.type==="signature"?200:100:rank
  }
  get edr(){return this.entries.filter(e=>e.type==="edr")}
  get series() {
    const rows=this.edr
    const group=rows.some(e=>frameGroup(e)===this.matrixUri)?this.matrixUri:rows.length?frameGroup(rows[0]):""
    return rows.filter(e=>frameGroup(e)===group).sort((a,b)=>Number(a.data.relative_seconds)-Number(b.data.relative_seconds))
  }
  deployments(){
    const links=this.entries.filter(e=>e.type==="service_link")
    const byFile=new Map<string,Entity[]>()
    for(const e of links){
      if(!byFile.has(e.uri))byFile.set(e.uri,[])
      byFile.get(e.uri)!.push(e)
    }
    const states:Record<string,string>={unresolved:"本文件未定义",cycle:"循环依赖",ambiguous:"服务重名",declared:"已声明"}
    const conditions:Record<string,string>={service_started:"已启动",service_healthy:"健康检查通过",service_completed_successfully:"成功退出"}
    function endpoint(e:Entity,target=false){
      const data=e.data
      const name=target?data.dependency:data.service
      const image=target?data.dependency_image:data.image
      const line=target?data.dependency_line:data.service_line
      const node=h`${icon(target?"layers":"server",16)}<span><strong>${name}</strong><small>${image||"未指定镜像"}</small></span>
        ${line&&h`<code>L${line}</code>`}`
      return line?h`<button class="deploy-node" data-act="fact-${target?"target":"origin"}" data-id="${e.id}" title="定位服务定义">${node}</button>`:
        h`<div class="deploy-node missing">${node}</div>`
    }
    return Array.from(byFile.values()).map(group=>h`<article class="finding deploy">
      <header><h3>服务依赖</h3><small class="clip">${group[0].relative||group[0].name}</small><span class="spacer"></span>${badge(group.length+" 条声明","blue")}</header>
      ${group.map(e=>h`<section class="deploy-row" data-row="entity" data-index="${this.entries.indexOf(e)}">
        <div>${endpoint(e)}<span class="deploy-arrow">依赖${icon("arrow",19)}</span>${endpoint(e,true)}</div>
        <footer>${badge(states[String(e.data.state)]||"待核对",e.data.state==="declared"?"green":"amber")}
          <button class="source" data-act="fact-source" data-id="${e.id}">第 ${e.line} 行</button>
          ${Array.isArray(e.data.shared_networks)&&e.data.shared_networks.map(n=>badge(n,"blue"))}
          ${e.data.condition&&h`<small>条件 · ${conditions[String(e.data.condition)]}</small>`}
          <span class="spacer"></span>${ib("fact-pin","钉入黑板","pin",e.id)}${ib("fact-bind","绑定到赛题","evidence",e.id)}${ib("fact-view","查看依赖证据","more",e.id)}
        </footer></section>`)}
      <small>按单份 Compose 文件关联。点选节点查看定义，点行号查看依赖声明。实际运行状态待核对。</small>
    </article>`)
  }
  chart(){
    const points=this.series
    if(!points.length)return h``
    const logs=Array.from(new Map(this.edr.map(e=>[frameGroup(e),`${e.name} · ${e.data.channel} · ${e.data.id}`])))
    const names=Array.from(new Set(points.flatMap(p=>Object.keys(signalMap(p)))))
    const units:Dict=Object.assign({},...points.map(p=>p.data.units||{}))
    const key=names.includes(this.signal)?this.signal:names.find(n=>/speed/i.test(n))||names[0]
    const values=points.map((e,i)=>({e,i,x:Number(e.data.relative_seconds),y:Number(signalMap(e)[key])})).filter(p=>Number.isFinite(p.y)&&Number.isFinite(p.x))
    const reviewed=values.filter(p=>reasons(p.e).length)
    const windowFrames=Number(points[0].data.window_frames||0),shown=Number(points[0].data.displayed_frames||0)
    const selector=h`<select class="fit" data-change="edr-log" aria-label="车辆日志">${logs.map(([uri,name])=>option(uri,name,frameGroup(points[0])))}</select>`
    const paged=points.filter(e=>e.data.detail_paged===true)
    const more=paged.length>0&&h`<details class="fold">
      <summary>${paged.length} 帧有更多字段</summary>
      <div class="row wrap-row">${paged.map(e=>button("fact-view",e.line?"行 "+e.line:
        e.data.frame?"帧 "+e.data.frame:"位置 0x"+e.offset.toString(16),"more",e.id,"small subtle"))}</div>
    </details>`
    if(!values.length)return h`<article class="finding chart hint">
      <header><h3>碰撞前后状态</h3>${selector}</header>
      <small>当前摘要没有可绘制的信号。可查看帧详情或在 CAN 信号汇总中打开派生时间线。</small>${more}
    </article>`
    const ymin=Math.min(...values.map(p=>p.y),0),ymax=Math.max(...values.map(p=>p.y),1)
    const xmin=Math.min(...values.map(p=>p.x),-1),xmax=Math.max(...values.map(p=>p.x),1)
    const x=(n:number)=>42+420*(n-xmin)/(xmax-xmin)
    const y=(n:number)=>133-112*(n-ymin)/(ymax-ymin)
    const binary=/^(?:bool|boolean)$/i.test(String(units[key]))
    const curve=values.flatMap((p,i)=>[
      ...binary&&i>0?[x(p.x)+","+y(values[i-1].y)]:[],x(p.x)+","+y(p.y),
    ]).join(" ")
    return h`<article class="finding chart">
      <header><h3>碰撞前后状态</h3><div class="row">
        ${selector}
        <select class="fit" data-change="edr-signal" aria-label="物理信号">${names.map(n=>option(n,n,key))}</select>
      </div></header>
      <div class="edr-info">
        <strong>${key} ${units[key]?"· "+units[key]:""}</strong>
        <span>${values.length} 个观测点</span>
        ${windowFrames>shown&&badge(`全窗口 ${windowFrames} 帧 · 抽样 ${shown} 帧`,"blue")}
        ${reviewed.length>0&&badge(`${reviewed.length} 帧待复核`,"amber")}
      </div>
      <svg viewBox="0 0 490 166" class="edr" role="img" aria-label="${key} 物理量随相对时间变化">
        ${[0,.5,1].map(r=>h`<path d="M42 ${21+112*r}h420" stroke="#dbe5e6" stroke-dasharray="3 4"/><text x="2" y="${25+112*r}">${(ymax-(ymax-ymin)*r).toFixed(1)}</text>`)}
        <path d="M${x(0)} 13V137" stroke="#ca7325" stroke-dasharray="4 4"/><text x="${x(0)-24}" y="10">碰撞 0 s</text>
        <polyline points="${curve}" stroke="#0a8d79" stroke-width="2.5" fill="none"/>
        ${values.map(p=>h`<circle data-row="edr" data-index="${p.i}" data-act="fact-source" data-id="${p.e.id}"
          cx="${x(p.x)}" cy="${y(p.y)}" r="${reasons(p.e).length?4.5:3.4}" fill="${reasons(p.e).length?"#c86c1c":"#0a8d79"}" stroke="white">
          <title>${p.x} s · ${p.y} ${units[key]} · ${p.e.line?"行 "+p.e.line:"帧 "+p.e.data.frame+" · 0x"+p.e.offset.toString(16)} ${reasons(p.e).join("、")}</title></circle>`)}
        <text x="38" y="155">${xmin} s</text><text x="${x(0)-4}" y="155">0</text><text x="447" y="155">+${xmax} s</text>
      </svg>
      ${rows(["相对秒",...names.map(n=>n+(units[n]?" ("+units[n]+")":"")),"复核"],points.map(e=>[e.data.relative_seconds,
        ...names.map(k=>signalMap(e)[k]??"—"),reasons(e).map(label=>badge(label,"amber"))]),"edr")}
      <small>按首次显式碰撞标记对齐。橙色表示待核对的帧，点选图上数据点定位日志，右键可引用。${points.some(e=>e.data.compressed)?"压缩帧定位到原始容器起点，容器内偏移见派生时间线。":""}</small>
      ${more}
    </article>`
  }
  render() {
    const sorted=this.entries.filter(e=>e.type!=="edr"&&e.type!=="service_link").sort((a,b)=>this.priority(a)-this.priority(b))
    const types=Array.from(new Set([...kinds[this.track],...this.entries.map(e=>e.type),"signature","warning"]))
    return h`<div class="bench-section">
      <div class="bench-filters">
        ${trackButtons(this.app.stats,this.track,"analysis-track")}
        <form class="row" data-form="analysis-find" data-keep="analysis-${this.track}">
          <select class="fit" data-change="analysis-kind" aria-label="解析类型">
            ${option("","全部类型",this.kind)}${types.map(t=>option(t,labels[t]||t,this.kind))}
          </select>
          <div class="searchbox grow">${icon("search")}<input id="entity-find" name="term" type="search" value="${this.term}" placeholder="在${trackName[this.track]}赛道中检索"></div>
          ${submit("检索","","small")}${ib("clear-facts","清除筛选","refresh")}
        </form>
        ${this.uri&&button("clear-facts",this.app.name(this.uri),"close","","small subtle")}
      </div>
      <div class="bench-scroll" data-scroll="results-${this.track}-${this.kind}-${this.term}">
        ${this.chart()}${this.deployments()}${sorted.map(e=>this.card(e))}
        ${this.entries.length===0&&(this.request?empty("正在读取索引…"):
          empty(this.app.busy.length?"正在生成赛道索引":"此范围暂无解析结果",this.app.totalFiles?"选择其他类型或清除筛选":button("import","导入检材","upload"),"search"))}
        ${this.next!==null&&button("analysis-more","加载更多","down","","full")}
      </div>
    </div>`
  }
  card(e:Entity) {
    const derived=e.data.derived??e.data.mapped_uri
    const warn=["warning","media_limit","traffic_review","extension_mismatch","review","can_review","can_pending","mobile_unknown_queue"].includes(e.type)
      ||e.type==="sqlite_wal_history"&&e.data.partial===true
    return h`<article class="finding ${warn?"hint":""}" data-row="entity" data-index="${this.entries.indexOf(e)}">
      <header><div class="grow"><h3>${warn&&icon("warn",15)}${labels[e.type]||e.type}</h3>
        <button class="source" data-act="fact-source" data-id="${e.id}" title="${e.uri}">${e.relative||e.name} · ${e.line?"行 "+e.line:"0x"+e.offset.toString(16)}</button></div>
        ${ib("fact-pin","钉入黑板","pin",e.id)}${ib("fact-bind","绑定到赛题","evidence",e.id)}${ib("fact-view","查看索引详情","more",e.id)}</header>
      ${details(e)}
      ${typeof e.data.wal_uri==="string"&&button("open-file","查看关联 WAL","open",e.data.wal_uri,"small subtle")}
      ${typeof derived==="string"&&h`<div class="row">${e.type==="document"&&e.data.derived_line?
        button("fact-document","定位派生文档","open",e.id,"small subtle"):
        button("open-file",e.data.mapped_uri?"打开映射原件":"查看派生件","open",derived,"small subtle")}</div>`}
      ${e.type==="disk_entry"&&e.data.on_demand===true&&button("fact-extract","提取并解析","file",e.id,"small")}
      ${e.data.detail_paged===true?button("fact-view","分页查看索引全文","more",e.id,"small"):
        e.data.partial===true&&h`<small>仅解析部分内容，请结合原件复核。</small>`}
    </article>`
  }
  private showFact(e:Entity){
    const paged=e.data.detail_paged===true
    modal(labels[e.type]||e.type,h`<code>${e.relative||e.name} · ${e.id}</code>
      ${paged?h`<div class="index-pages" aria-live="polite"></div>`:h`<pre class="readout">${pretty(e)}</pre>`}
      <footer>${button("fact-agent","@ 发给 Agent","send",e.id)}${button("fact-bind","绑定到赛题","evidence",e.id,"primary")}</footer>`,true)
    if(!paged)return
    const dialog=document.querySelector<HTMLDialogElement>("dialog[open]")!
    const panel=dialog.querySelector<HTMLElement>(".index-pages")!
    const controller=new AbortController()
    const {signal}=controller,previous:number[]=[]
    dialog.addEventListener("close",()=>controller.abort(),{once:true})
    const load=async(cursor:number)=>{
      panel.textContent="正在读取索引…"
      try{
        const {data}=await this.app.api.call("analysis.detail",{id:e.id,cursor},signal)
        if(signal.aborted||!panel.isConnected||!dialog.open)return
        const end=data.next??data.total
        put(panel,h`<pre class="readout">${data.text}</pre><div class="row">
          <button type="button" class="btn small prev" ${!previous.length&&"disabled"}>上一段</button>
          <small>${cursor+1}–${end} / ${data.total} 字符</small>
          <button type="button" class="btn small next" ${data.next===null&&"disabled"}>下一段</button>
        </div>`)
        panel.querySelector<HTMLButtonElement>(".prev")!.onclick=()=>{if(previous.length)void load(previous.pop()!)}
        panel.querySelector<HTMLButtonElement>(".next")!.onclick=()=>{
          if(data.next!==null&&data.next>cursor){previous.push(cursor);void load(data.next)}
        }
      }catch(error){if(!signal.aborted)panel.textContent=message(error)}
    }
    void load(0)
  }
  async act(action:string,id:string,v:Values) {
    switch(action){
      case "analysis-track":this.select(id as Track);break
      case "analysis-kind":this.kind=id;this.matrixUri="";this.signal="";break
      case "analysis-find":this.term=v.term;break
      case "clear-facts":this.select(this.track);break
      case "edr-log":this.matrixUri=id;this.signal="";this.app.paint();return
      case "edr-signal":this.signal=id;this.app.paint();return
      default:{
        const e=this.entries.find(f=>f.id===id)
        if(e){
          const ref=this.app.ref(e)
          if(action==="fact-extract"&&e.type==="disk_entry"&&e.data.on_demand===true){
            const job=await this.app.api.get("disk.extract",{uri:e.uri,offset:e.offset})
            await this.app.action("watch-job",job.id,{},document.body)
            return
          }
          if(action==="fact-target"||action==="fact-origin"){
            const line=Number(action==="fact-target"?e.data.dependency_line:e.data.service_line)
            if(e.type==="service_link"&&line>0)await this.app.jump({uri:e.uri,view:"text",line})
            return
          }
          if(action==="fact-source")await this.app.jump(ref)
          if(action==="fact-view")this.showFact(e)
          if(action==="fact-document"&&typeof e.data.derived==="string"&&typeof e.data.derived_line==="number"){
            await this.app.jump({uri:e.data.derived,view:"text",line:e.data.derived_line})
          }
          if(action==="fact-bind"){document.querySelector<HTMLDialogElement>("dialog[open]")?.close();await this.app.bind(ref)}
          if(action==="fact-pin"){this.app.reference=ref;await this.app.action("pin-ref","",{},document.body)}
          if(action==="fact-agent")await this.app.work.compose(ref)
          return
        }
      }
    }
    try{await this.load(action==="analysis-more",action!=="analysis-more")}
    finally{this.app.paint()}
  }
}
