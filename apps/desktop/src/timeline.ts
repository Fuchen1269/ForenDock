import type {Entity} from "./api.js"
import type {Desk,Values} from "./desk.js"
import type {Track} from "./protocol.js"
import {badge,button,empty,h,ib,icon,option,options,submit,trackName} from "./ui.js"

const initial={track:"",filter:"",since:"",until:""}
const stamp=(date:unknown)=>date?String(date).slice(0,-6).replace("T"," "):"超出日历范围"
const key=(row:Entity)=>row.id+"-"+row.data.field

export class Timeline {
  items:Entity[]=[]
  dirty=true
  private query=initial
  private next:number|null=null
  private revision=0
  private start?:Entity
  private end?:Entity
  private seconds=""
  constructor(private app:Desk) {}
  get zone(){return this.app.prefs.values.timezone}
  async load(query=this.query, append=false) {
    const version=++this.revision
    const page=await this.app.api.page("analysis.timeline",{
      ...query, track:query.track as Track||undefined, cursor:append?(this.next??0):0
    },append||query!==this.query?36:Math.max(this.items.length,36))
    if(version!==this.revision)return
    this.items=append?[...this.items,...page.items]:page.items
    this.next=page.next
    this.query=query
    this.dirty=false
  }
  invalidate(){
    this.revision++
    this.dirty=true
    this.resetInterval()
  }
  private resetInterval(){this.start=undefined; this.end=undefined; this.seconds=""}
  private summary() {
    const describe=(item:Entity)=>h`<span>${item.name} · ${item.data.label} <code>${stamp(item.data.utc)} UTC</code></span>`
    return h`<div class="interval">
      ${icon("clock",15)}<div>${this.start?h`${describe(this.start)}
        ${this.end?describe(this.end):h`<span>再选一个事件作为终点</span>`}`:h`<span>仅显示时间基准明确的事件。选取两条记录可计算秒差。</span>`}</div>
      ${this.end&&badge(this.seconds+" 秒","green")}${this.start&&ib("time-clear","清除已选时间","close")}
    </div>`
  }
  private row(item:Entity,index:number) {
    const data=item.data
    const id=key(item)
    const selected=(this.start&&key(this.start)===id)||(this.end&&key(this.end)===id)
    return h`<article class="time-item ${selected&&"chosen"}" data-row="timeline" data-index="${index}">
      <button type="button" data-act="time-pick" data-id="${id}" title="选取时间计算秒差" aria-pressed="${String(!!selected)}">
        <b>${stamp(data.local)}</b><small>${stamp(data.utc)} UTC</small></button>
      <div><strong>${data.label}</strong>${badge(trackName[item.track],"blue")}
        <p>${item.relative||item.name}</p><code>${data.field} = ${data.raw}</code></div>
      <aside>${ib("time-source","定位来源","target",id)}${ib("time-bind","绑定到赛题","evidence",id)}</aside>
    </article>`
  }
  render(){
    const {track,filter,since,until}=this.query
    const state=JSON.stringify(this.query)
    return h`<section class="bench-section">
      <form data-form="time-find" data-keep="time-${state}" class="bench-filters time-filters">
        <div><select name="track" aria-label="事件赛道">${option("","全部赛道",track)}${options(trackName,track)}</select>
          <input name="filter" aria-label="搜索时间事件" value="${filter}" placeholder="文件名、事件、原始时间">
          ${submit("筛选","search")}${ib("time-reset","重置筛选","refresh")}</div>
        <div><input name="since" aria-label="起始时间" value="${since}" placeholder="从 · Unix 或含时区的 ISO 时间">
          <input name="until" aria-label="截止时间" value="${until}" placeholder="至 · 包含端点"></div>
      </form>
      ${this.summary()}
      <div class="time-list" data-scroll="time-${state}">
        <header><span>案件时间 · ${this.zone}</span><span>事件 / 来源 / 原始字段</span><span>${this.items.length}${this.next!==null?"+":""} 条</span></header>
        ${this.items.length?this.items.map((e,i)=>this.row(e,i)):empty("未找到可对齐的时间","可放宽时间范围，或在赛道解析中核对无时区的记录。","clock")}
        ${this.next!==null&&button("time-more","继续加载","down")}
      </div>
    </section>`
  }
  async act(a:string,id:string,v:Values){
    if(a==="time-reset"){this.resetInterval();await this.load(initial)}
    if(a==="time-find")await this.load({filter:v.filter.trim(),track:v.track,since:v.since.trim(),until:v.until.trim()})
    if(a==="time-more"&&this.next!==null)await this.load(this.query,true)
    if(a==="time-clear")this.resetInterval()
    const item=this.items.find(row=>key(row)===id)
    if(item){
      if(a==="time-source")return this.app.jump(this.app.ref(item))
      if(a==="time-bind")return this.app.bind(this.app.ref(item))
      if(a==="time-pick"){
        if(!this.start||this.end){this.resetInterval();this.start=item}
        else {
          const first=this.start
          const delta=await this.app.api.get("gate.compute",{kind:"duration",value:String(first.data.utc),end:String(item.data.utc)})
          if(this.start!==first)return
          this.seconds=delta.value??""
          this.end=item
        }
      }
    }
    this.app.paint()
  }
}
