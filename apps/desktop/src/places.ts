import type {GeoPoint} from "./api.js"
import type {Values} from "./desk.js"
import {badge,button,empty,h,ib,pretty} from "./ui.js"

const kinds:Values={android_location:"Android 定位",android_media:"Android 媒体",photo_asset:"相册资产",
  photo_history:"相册历史",exif:"EXIF 拍摄地点"}
const label=(g:GeoPoint)=>kinds[g.kind]??g.kind
const coordinate=(g:GeoPoint)=>g.issue??(g.latitude+"°, "+g.longitude+"°")
const stamp=(g:GeoPoint)=>g.local?.replace("T"," ")??g.utc??"时间未对齐"
const valid=(g:GeoPoint)=>!g.issue&&g.latitude!=null&&g.longitude!=null
// A missing datum cannot be compared to another source, even if the two pairs look identical.
const frame=(g:GeoPoint)=>g.coordinate_system?["datum",g.coordinate_system]:["unknown",g.uri,g.device,g.user_space,g.kind]
const key=(g:GeoPoint)=>JSON.stringify(frame(g))

export function plot(items:GeoPoint[],selected:number){
  const current=items[selected]
  if(!current||!valid(current))return h``
  const pts=items.flatMap((p,index)=>valid(p)&&key(p)===key(current)?
    [{index,p,x:Number(p.longitude),y:Number(p.latitude)}]:[])
  const domain=(axis:"x"|"y")=>{
    let low=Infinity,high=-Infinity
    for(const pt of pts){low=Math.min(low,pt[axis]);high=Math.max(high,pt[axis])}
    return {middle:(high+low)/2,range:high-low}
  }
  const x=domain("x"),y=domain("y")
  const scale=Math.min(414/Math.max(x.range,0.002),136/Math.max(y.range,0.001))
  const point=(i:typeof pts[number])=>h`<g class="geo-dot ${i.index===selected?"selected":""}"
      data-act="time-point" data-id="${i.index}" transform="translate(${266+(i.x-x.middle)*scale} ${94-(i.y-y.middle)*scale})">
    <title>${stamp(i.p)} · ${coordinate(i.p)}</title><circle r="9"/><circle r="4"/>
    ${i.index===selected&&h`<circle class="ring" r="8"/>`}
  </g>`
  return h`<div class="geo-plot">
    <div class="row wrap-row">
      ${badge(current.coordinate_system||"坐标系未声明",current.coordinate_system?"blue":"amber")}
      <small>${current.coordinate_system?"同坐标系":"限本来源同类"} · 已加载 ${pts.length} 条</small>
      <span class="spacer"></span><small>原始经纬度 · 无底图</small>
    </div>
    <svg viewBox="0 0 516 194" role="img" aria-label="经度向右，纬度向上。散点可能重叠，请逐行核对。">
      ${[-2,-1,0,1,2].map(i=>h`<path d="M${266+103*i} 9 V167"/>
        <text x="${266+103*i}" y="185" text-anchor="middle">${(x.middle+103*i/scale).toFixed(5)}°</text>`)}
      ${[-1,0,1].map(i=>h`<path d="M50 ${94-66*i} H501"/>
        <text x="3" y="${98-66*i}">${(y.middle+66*i/scale).toFixed(5)}°</text>`)}
      ${pts.filter(i=>i.index!==selected).map(point)}${pts.filter(i=>i.index===selected).map(point)}
    </svg></div>`
}

export function locations(items:GeoPoint[],selected:number,more:boolean,state:string){
  return h`${plot(items,selected)}
    <div class="geo-list" data-scroll="places-${state}">
      ${!items.length&&empty("未发现位置记录","可按文件路径或来源类型查找。限定时间范围后，无时区记录不参与筛选。","target")}
      ${items.map((p,i)=>h`<button type="button" data-act="time-point" data-id="${i}" aria-pressed="${i===selected}">
        <span><b>${stamp(p)}</b><small>${p.device||label(p)}</small></span>
        <span><code>${coordinate(p)}</code><small>${p.relative}</small></span>
      </button>`)}
      ${more&&button("time-more","继续加载","down")}
    </div>`
}

export function placeDetail(g?:GeoPoint){
  return h`<aside class="bench-right media-side">
    <header class="row"><h3>地点与来源</h3><span class="spacer"></span>${ib("time-list","返回时间线","clock")}</header>
    <div class="activity-fields stack-sm" data-scroll="geo-${g?.ref}">
      ${g?h`<div><h4>${label(g)} · ${g.device||g.coordinate_system||"坐标系待核"}</h4>
          <strong>${coordinate(g)}</strong><p>${stamp(g)}</p></div>
        <div class="row wrap-row">${button("time-origin",g.run_id?"查看活动记录":"核对媒体标签","target","","small primary")}
          ${g.mapped_uri&&button("time-photo","查看关联文件","image","","small")}
          ${g.offset!=null&&button("time-hex","原始字节","hash","","small")}</div>
        <p>${g.relative}</p>
        <small>时间字段 · ${g.field||"无时间声明"}</small><code>${pretty(g.raw_time)}</code>
        <p class="notice">散点仅表示声明坐标，未做坐标系转换。相邻点不能证明人员行程，重叠点可逐行选择。</p>
        <details open><summary>完整原值与定位</summary><pre class="readout">${pretty(g)}</pre></details>`:
        h`<p>选择一条记录核对坐标原值、时区和来源。</p>`}
    </div>
  </aside>`
}
