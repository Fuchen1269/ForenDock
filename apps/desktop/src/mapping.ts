import type {MobileTemplateRow} from "./api.js"
import type {Values} from "./desk.js"
import {h,option,options,pretty} from "./ui.js"

const roles={msg_id:"消息编号",chat_id:"会话编号",sender_id:"用户编号",sender_name:"用户名称",
  body_text:"消息正文",sent_ts:"时间戳",attachment_path:"附件路径"}
const scales={s:"秒",ms:"毫秒",us:"微秒",ns:"纳秒"}

function suggested(table:MobileTemplateRow,role:string){
  const profiles=table.column_profiles??[]
  const hits=profiles.filter(p=>Object.hasOwn(p.suggestions,role))
  const exact=hits.filter(p=>p.suggestions[role].includes("column_name"))
  return exact.length===1?exact[0]:hits.length===1?hits[0]:undefined
}

export function editor(table:MobileTemplateRow){
  const stamp=suggested(table,"sent_ts")
  const units=Object.keys(stamp?.time_units??{})
  const defaultName=Array.from(("映射 "+table.table).replace(/[\u0000-\u001f]/g," ")).slice(0,64).join("")
  return h`<fieldset class="mapping-draft">
    <legend>从候选表起草</legend>
    <code>${table.table}</code>
    <small>已按样本预选单一候选。请检查每一列，未选的字段仍保留原值。</small>
    <label>模板名称<input name="draftName" value="${defaultName}" maxlength="80" autocomplete="off"></label>
    <div class="mapping-fields">${Object.entries(roles).map(([role,label])=>{
      const column=suggested(table,role)?.column
      const index=table.columns?.findIndex(c=>c===column)
      return h`<label>${label}<select name="draft_${role}">
        ${option("","暂不映射")}
        ${table.columns?.map((c,i)=>option(String(i),c||"（空列名）",String(index)))}</select></label>`
    })}
    <label>时间单位<select name="draftUnit">${option("","请选择")}
      ${options(scales,units.length===1?units[0]:undefined)}</select></label></div>
    <div class="row wrap-row"><button type="submit" formnovalidate class="btn small" data-submit="mobile-draft">生成可编辑模板</button>
      <small>绑定表结构摘要。生成后仍需预览。</small></div>
    </fieldset>`
}

export function draft(table:MobileTemplateRow,v:Values){
  const name=v.draftName.trim()
  if(!name)throw new Error("请填写模板名称")
  const columns:Record<string,{column:string}>={}
  for(const role of Object.keys(roles)){
    const val=v["draft_"+role]
    if(!val)continue
    const column=table.columns?.[Number(val)]
    if(column===undefined)throw new Error("表结构已更新，请重新选择列")
    columns[role]={column}
  }
  if(!Object.keys(columns).length)throw new Error("请至少选择一个需要映射的字段")
  if(columns.sent_ts&&!v.draftUnit)throw new Error("请指定所选时间戳的单位")
  return pretty({name,version:1,table_name:table.table,schema_sha256:table.schema_sha256,
    time_scale:columns.sent_ts?v.draftUnit:undefined,columns})
}
