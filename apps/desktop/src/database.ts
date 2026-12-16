import type {VfsNode} from "./protocol.js"
import type {Desk,Values} from "./desk.js"
import type {TablePage,CellWindow,SqlPosition,SqlSnapshot,Replies} from "./api.js"
import {h,button,ib,empty,option,options,fileOpts,submit,rows,icon,field,message,toast,object} from "./ui.js"

import {readPage,type Decoded} from "./mobile.js"
import {RecoveryPanel} from "./recovery.js"

export class DatabasePane {
  app:Desk
  uri=""
  table=""
  line=0
  offset=0
  tables:string[]=[]
  view="page"
  page?:TablePage
  private recovery:RecoveryPanel
  private inspection?:Decoded<Replies["sql.integrity"]>
  private sourceRequest?:AbortController
  private databases?:VfsNode[]
  private moreDatabases:number|null=null
  private snapshot?:SqlSnapshot
  private boundary?:Replies["sql.commits"]
  private position?:SqlPosition
  private get dataUri(){return this.snapshot?.data_uri??this.uri}
  private get commit(){return this.snapshot?.commit_index}
  invalidate(){
    this.cancel()
    this.inspection=undefined
    this.snapshot=this.page=this.result=this.boundary=undefined
    this.tables=[]
    this.table=""
    this.error="来源已变化，请重新打开数据库"
  }
  result?:{columns:string[],rows:(string|number|null)[][],proof:string}
  error=""
  private revision=0
  private previous:number[]=[]
  private field?:CellWindow & {row:number,column:number,previous:number[]}
  private reading?:AbortController
  private loading?:AbortController
  get busy(){return !!this.loading}
  cancel(){
    this.recovery.cancel()
    this.sourceRequest?.abort()
    this.closeField()
    this.loading?.abort()
    this.loading=undefined
    this.revision++
  }
  closeField(){
    this.reading?.abort()
    this.field=this.position=undefined
  }
  private async readField(row:number,column:number,start:number){
    this.reading?.abort()
    const controller=this.reading=new AbortController()
    const slot=this.field
    const previous=slot&&!slot.requires_extraction&&slot.row===row&&slot.column===column&&start!==0?
      (start>slot.start?[...slot.previous,slot.start]:slot.previous.slice(0,-1)):[]
    this.position=undefined
    const table_index=this.tables.indexOf(this.table)
    const bytes=await this.app.api.cell(this.dataUri,table_index,row,column,start,controller.signal)
    if(!controller.signal.aborted){
      this.field={...bytes,row,column,previous}
      const first=(await this.app.api.get("sql.locate",{uri:this.uri,table_index,line:row+1,commit:this.commit},controller.signal)).items[0]
      if(!controller.signal.aborted&&first&&"kind" in first)this.position=first
    }
  }
  private fieldView(){
    const w=this.field
    if(!w)return ""
    if(w.requires_extraction)return h`<article class="finding db-cell">
      <header><h3>${this.page?.columns[w.column]}</h3>${ib("db-field-close","关闭字段","close")}</header>
      <p>第 ${w.row+1} 行 · ${w.type} · 该列无法直接打开字节窗口，可按原始存储顺序派生后查看。</p>
      ${button("db-extract","派生原始字节","copy","","small")}</article>`
    const end=w.start+w.hex.length/2
    return h`<article class="finding db-cell">
      <header><h3>${this.page?.columns[w.column]}</h3>${ib("db-field-close","关闭字段","close")}</header>
      <div class="row"><code>第 ${w.row+1} 行 · ${w.type} · [${w.start}, ${end}) / ${w.size} B</code>
      <span class="spacer"></span>
      ${w.previous.length>0&&ib("db-field","上一段","back",[w.row,w.column,w.previous.at(-1)].join(","))}
      ${w.next!==null&&ib("db-field","下一段","arrow",[w.row,w.column,w.next].join(","))}</div>
      ${this.position&&h`<div class="row wrap-row db-position">
        <small>记录所在页 ${this.position.page} · ${this.position.frame?"WAL 帧 "+this.position.frame:"主库"}
          · 字节 [${this.position.byte_range.join(", ")})</small>${button("db-physical","定位记录字节","target","","small")}</div>`}
      <div class="row wrap-row">${button("db-cite","引用此字段","evidence","","small tinted")}
      ${button("db-extract","派生原始字节","copy","","small")}
      ${w.type==="BLOB"&&button("db-structure","解读二进制结构","layers","","small")}</div>
      ${w.text!==null&&h`<pre class="readout">${w.text}</pre>`}
      <details ${w.text===null?h`open`:""}><summary>字段字节 · ${w.type==="TEXT"?w.encoding?"原存储 "+w.encoding:"SQLite UTF-8 接口":"原始 BLOB"}</summary>
        <pre class="readout">${w.hex.match(/.{1,32}/g)?.join("\n")}</pre></details>
    </article>`
  }
  constructor(app:Desk){this.app=app;this.recovery=new RecoveryPanel(app)}
  async showRecovery(id?:string){
    this.closeField()
    this.view="restore"
    await this.recovery.open(this.uri,id)
  }
  async syncScan(){
    if(this.view==="restore")await this.recovery.update()
  }
  get sources(){
    const list=this.databases?.slice()??this.app.files.filter(n=>n.kind==="sqlite")
    const current=this.app.node(this.uri)
    if(current?.kind==="sqlite")this.app.addFiles(list,[current])
    return list
  }
  async listDatabases(append=false){
    this.sourceRequest?.abort()
    const request=this.sourceRequest=new AbortController()
    const page=await this.app.api.page("vfs.list",{kinds:["sqlite"],cursor:append?this.moreDatabases??0:0},100,request.signal)
    if(request.signal.aborted)return
    if(!this.databases||!append)this.databases=[]
    this.app.addFiles(this.databases,page.items)
    this.moreDatabases=page.next
  }
  async open(uri:string,table?:string,line?:number,commit?:number){
    this.cancel()
    const request=this.loading=new AbortController(),signal=request.signal
    const r=this.revision
    try{
      // A reopen can target the same URI. Retire the old table controls before
      // yielding, or a selection from the stale page can cancel the new schema.
      this.inspection=this.snapshot=this.page=this.result=this.boundary=undefined
      this.table=""
      this.tables=[]
      this.uri=uri
      this.view="page"
      this.error=""
      this.app.paint()
      const node=await this.app.file(uri,signal)
      signal.throwIfAborted()
      const boundary=await this.app.api.get("sql.commits",{uri},signal)
      signal.throwIfAborted()
      this.view="page"
      this.uri=boundary.source_uri
      this.boundary=boundary
      this.snapshot=this.page=this.result=undefined
      this.table=""
      this.tables=[]
      if(commit===undefined&&boundary.partial&&uri===boundary.source_uri){
        this.error="无法确认当前版本。请从已验证的提交中选择。"
        return
      }
      const selected=await this.app.api.get("sql.snapshot",{uri:node.uri,commit},signal)
      const schema=await readPage(signal,cursor=>this.app.api.get("sql.schema",
        {uri:selected.data_uri,cursor},signal),undefined,Number.MAX_SAFE_INTEGER)
      const names=schema.items
      if(schema.total!==names.length||schema.data_uri!==selected.data_uri)throw new Error("表清单与所选快照不一致")
      if(r!==this.revision||signal.aborted)return
      if(table!==undefined&&!names.includes(table)) throw new Error("表名不在本案只读清单内")
      this.snapshot=selected
      this.uri=selected.source_uri
      this.tables=names
      this.table=table??(names.includes("transfers")?"transfers":names[0])??""
      this.view="page"
      this.line=line||0
      this.result=undefined
      this.previous=[]
      await this.load(Math.max(0,this.line-1))
    }catch(e){
      if(!signal.aborted){
        this.error=message(e)
        if(!this.snapshot&&this.uri===uri)await this.inspect(false)
        else throw e
      }
    }
    finally{if(this.loading===request)this.loading=undefined}
  }
  async load(offset=0) {
    this.closeField()
    const rev=++this.revision
    this.offset=offset
    this.page=undefined
    this.error=""
    if(!this.tables.includes(this.table))return
    this.loading?.abort()
    const request=this.loading=new AbortController()
    try{
      const page=await this.app.api.table(this.dataUri,this.tables.indexOf(this.table),offset,40,request.signal)
      if(rev===this.revision)this.page=page
    }catch(e){if(rev===this.revision)this.error=message(e)}
    finally{if(this.loading===request)this.loading=undefined}
  }
  render(){
    if(!this.sources.length)return empty("尚未登记 SQLite 数据库","导入数据库或选择从鸿蒙包中解析出的 RDB 文件。","db")
    const controls=this.tables.map(t=>option(t,t===""?'""（空表名）':t,this.table))
    return h`<div class="bench-section">
      <div class="bench-filters stack-sm">
        <div class="row"><select data-change="db-open" aria-label="数据库">${fileOpts(this.sources,this.uri)}</select>
          ${this.moreDatabases!=null&&button("db-more-sources","更多数据库","down","","small")}
          <select class="table-name" data-change="db-table" aria-label="数据表">${controls}</select>
          ${ib("db-hex","打开文件字节","hash",this.uri)}</div>
        ${this.boundary&&(this.boundary.verified_commits>0||this.boundary.partial)&&h`<form class="row wrap-row db-version" data-form="db-version" data-keep="commit-${this.uri}-${this.commit}">
          <strong>${this.snapshot?.current?"当前提交":this.snapshot?"历史提交":"当前版本未确认"} ${this.commit!=null?"#"+this.commit:""}</strong>
          <small>${this.boundary.wal_status} · 可选 #${this.boundary.first_comparable_commit}–${this.boundary.verified_commits}
          ${this.snapshot?.commit_frame&&h` · 结束帧 #${this.snapshot.commit_frame}（页 ${this.snapshot.commit_page}）`}</small>
          <input type="number" name="commit" required aria-label="提交编号" min="${this.boundary.first_comparable_commit}"
            max="${this.boundary.verified_commits}" value="${this.commit??this.boundary.verified_commits}">
          ${submit("打开提交","db","small")}${this.boundary.current_commit!=null&&!this.snapshot?.current&&button("db-current","回到当前","refresh","","small")}
        </form>`}
        <div class="row wrap-row">${Object.entries({page:"数据分页",query:"只读 SQL",money:"资金核算",restore:"主动恢复",integrity:"完整性检查"}).map(([k,t])=>button("db-mode",t,"",k,"small "+(this.view===k?"tinted":"subtle")))}
        </div>
      </div>
      <div class="bench-scroll" data-scroll="sql-${this.uri}-${this.table}-${this.view}-${this.offset}">
        ${this.view==="integrity"?this.integrityView():this.view==="restore"?this.recovery.render(this.uri,this.tables):this.view==="query"?this.sql():this.view==="money"?this.money():this.page?
          h`<div class="notice">${icon("locked")} 只读连接 · 第 ${this.page.rows.length?this.offset+1:0}–${this.offset+this.page.rows.length} 行 · 右键引用</div>
            ${this.line>0&&h`<p>定位至第 ${this.line} 行</p>`}
            ${this.fieldView()}
            ${rows(["行",...this.page.columns],this.page.rows.map((r,i)=>[this.offset+i+1===this.line?h`<mark>${this.line}</mark>`:this.offset+i+1,
              ...r.map((value,j)=>{
                const kind=this.page?.types[i][j]
                if(kind==="BLOB"||kind?.startsWith("TEXT"))return h`<button class="subtle" data-act="db-field"
                  data-id="${[this.offset+i,j,0].join(",")}" title="${kind} · 查看字段字节">${value===""?"‹空文本›":value}</button>`
                return value===null?null:h`<span title="${kind}">${value}</span>`
              })]),"sql",this.offset+1)}`:
          empty(this.error||"暂无可展示的数据表","","db")}
      </div>
      ${this.page&&this.view==="page"&&h`<div class="row file-paging">${this.offset>0&&button("db-page","上一页","back",String(this.previous.at(-1)??Math.max(0,this.offset-40)),"small")}<span class="muted">每页最多 40 行</span><span class="spacer"></span>${this.page.next!==null&&button("db-page","下一页","arrow",String(this.page.next),"small")}</div>`}
    </div>`
  }
  private async inspect(full:boolean,more=false){
    this.recovery.cancel()
    this.loading?.abort()
    const request=this.loading=new AbortController()
    const signal=request.signal
    this.view="integrity"
    if(!more)this.inspection=undefined
    try{
      const data=await readPage(signal,cursor=>this.app.api.get("sql.integrity",
        {uri:this.uri,commit:this.commit,full,cursor},signal),this.inspection,12)
      if(!signal.aborted)this.inspection=data
    }catch(e){if(!signal.aborted)this.error=message(e)}
    finally{if(this.loading===request)this.loading=undefined}
  }
  private integrityView(){
    const d=this.inspection
    const states:Values={checked:"已检查当前快照",historical:"历史提交",damaged:"结构损坏",
      missing_pages:"主库缺页",partial_page:"主库末页不完整",verified_prefix_only:"仅验证日志前缀",
      rollback_unresolved:"存在非空回滚日志",unregistered_companions:"存在未登记伴随件",
      review_shm:"共享内存索引需复核",main_only:"WAL 模式，仅提供了主库",testing_incomplete:"检查未完成",
      checkpoint_overlap:"回写覆盖历史版本",review_header:"主库页头需复核",invalid_page_size:"主库页宽异常"}
    return h`<article class="finding db-integrity"><header><h3>${d?states[d.status]??d.status:this.error||"正在检查"}</h3>
      ${button("db-inspect","完整检查","check","full","small tinted")}</header>
      ${d&&h`<p>${d.check} · ${d.structural}　外键 · ${d.foreign_keys}
        ${d.commit_index!=null&&h` · 提交 #${d.commit_index}`}</p>
        <small>仅覆盖已登记检材。结构通过无法证明采集齐全。</small>
        ${d.unregistered.length>0&&h`<p>未登记伴随件 ${d.unregistered.join("、")}</p>`}
        ${d.items.map(row=>h`<details class="mobile-detail"><summary>${row.section} · ${row.role??row.state??row.reason??row.table??"异常"}</summary>
          <pre class="readout">${JSON.stringify(row,null,2)}</pre></details>`)}
        ${d.next!==null&&button("db-inspect-more","更多检查项","down","","small")}`}
    </article>`
  }
  sql(){
    const defaults=this.table==="transfers"?
      ["SELECT count(*) AS n, fd_money(amount) AS net\nFROM transfers WHERE status = ?",'["posted"]']:
      ["SELECT count(*) AS n FROM "+'"'+this.table.replaceAll('"','""')+'"',"[]"]
    return h`<form class="stack" data-form="db-query" data-keep="sql-${this.uri}-${this.table}">
      <label>只读聚合查询<textarea id="sql-query" spellcheck="false" name="sql" rows="5" class="mono" required>${defaults[0]}</textarea></label>
      ${field("绑定参数 · JSON 数组","params",defaults[1])}
      <label>关联其他同案数据库 · JSON 别名映射<textarea name="attachments" id="sql-attachments" rows="2" class="mono" placeholder='{"aux":"vfs://…"}'>{}</textarea></label>
      <p class="note">可通过 aux.表名 连接同案其他库，最多三个别名。仅返回短聚合结果，金额列可用 fd_money 精确求和。</p>
      <div class="row">${ib("copy","复制当前 URI","copy",this.uri)}${submit("执行只读查询","play")}</div>
    </form>
    ${this.result&&h`<article class="finding"><header><h3>核算结果</h3><code>${this.result.proof}</code></header>${rows(this.result.columns,this.result.rows)}</article>`}`
  }
  money(){
    const calc=this.app.calculation
    const result=calc?.uri===this.uri && calc.result.table===this.table&&calc.result.snapshot?.commit_index===this.commit ? calc.result : undefined
    return h`<form data-form="db-money" class="stack" data-keep="money-${this.uri}-${this.table}">
      <div class="form-grid">
      ${field("金额列","column",this.table==="transfers"?"amount_cents":"", "整数分或十进制文本列",h`required`)}
      <label>原始单位<select name="unit">${options({cents:"分 · 整数",yuan:"元 · 十进制文本"})}</select></label>
      ${field("status 筛选值","status",this.table==="transfers"?"posted":"","留空则包含全部状态")}
      ${field("币种","currency",String(this.app.question?.rule.currency??"CNY"),"CNY",h`required`)}
      ${field("币种列","currency_column","","自动识别 currency")}
      <label>凭证题型<select name="field">${options({net:"收支净额（元）",net_cents:"收支净额（分）",income:"总收入",expense:"总支出",count:"笔数"},
        this.app.question?.rule.kind==="finance"?String(this.app.question.rule.field):"net")}</select></label>
      </div>
      <div class="row">${submit("精确核算","db")}<small>按分累计，避免浮点误差</small></div>
    </form>
    ${result&&h`<div class="finding"><header><h3>资金核算凭证</h3><code>${result.proof}</code></header>
      <div class="counters">${[["收入",result.income],["支出",result.expense],["净额",result.net]].map(([k,v])=>h`<div><strong>${v}</strong><span>${k} / 元</span></div>`)}</div>
      <p>共 ${result.count} 条记录 · ${result.currency} ${result.currency_column?"按 "+result.currency_column+" 筛选":"（人工指定单币种）"} · ${result.status||"全部状态"}</p><pre class="readout">${result.sql}</pre>
      ${button("db-bind","关联凭证并答题","evidence","","primary")}</div>`}`
  }
  async act(action:string,id:string,v:Values) {
    if(action.startsWith("db-scan")){
      await this.recovery.act(action,id,v)
      this.app.paint()
      return
    }
    switch(action) {
      case "db-inspect":await this.inspect(id==="full");break
      case "db-inspect-more":await this.inspect(this.inspection?.check==="integrity_check",true);break
      case "db-more-sources":await this.listDatabases(true);break
      case "db-version":await this.open(this.uri,undefined,undefined,Number(v.commit));break
      case "db-current":await this.open(this.uri);break
      case "db-physical":
        if(this.position)await this.app.jump({uri:this.position.uri,offset:this.position.byte_range[0],view:"hex"})
        return
      case "db-extract":{
        const w=this.field
        if(!w||!this.page)return
        this.reading?.abort()
        const controller=this.reading=new AbortController()
        const result=await this.app.api.get("sql.extract",{uri:this.uri,table_index:this.tables.indexOf(this.table),
          column_index:w.column,line:w.row+1,commit:this.commit},controller.signal)
        if(controller.signal.aborted||w!==this.field)return
        await this.app.jump({uri:result.uri,offset:0,view:"hex"})
        return
      }
      case "db-structure":{
        const w=this.field
        if(w&&!w.requires_extraction&&this.page&&w.type==="BLOB"){
          this.app.work.structure.open({uri:this.uri,table:this.table,line:w.row+1,column:this.page.columns[w.column],
            commit:this.commit,offset:w.start},offset=>this.readField(w.row,w.column,offset))
        }
        return
      }
      case "db-cite":{
        const w=this.field
        if(!w||w.requires_extraction||!this.page)return
        const column=this.page.columns[w.column]
        const conversion=w.type==="BLOB"||w.text===null?"hex":"verbatim"
        const value=conversion==="hex"?w.hex:w.text!
        await this.app.bind({uri:this.uri,table:this.table,line:w.row+1,text:"SQLite · "+this.table+" · "+column,
          evidence:{kind:"cell",column,conversion,...(this.boundary?.verified_commits?{commit:this.commit}:{})},candidate:w.start===0&&w.next===null&&value.length<=256?value:undefined})
        return
      }
      case "db-field-close":this.closeField();break
      case "db-field":{
        const [row,column,start]=id.split(",").map(Number)
        await this.readField(row,column,start)
        break
      }
      case "db-open":this.app.work.tab="sql";await this.open(id);break
      case "db-table":this.table=id;this.line=0;this.result=undefined;this.previous=[];await this.load();break
      case "db-mode":
        this.closeField()
        if(id==="restore")await this.showRecovery()
        else if(id==="integrity")await this.inspect(false)
        else {this.recovery.cancel();this.view=id}
        break
      case "db-hex":await this.app.jump({uri:id,view:"hex"});return
      case "db-page":
        if(Number(id)>this.offset)this.previous.push(this.offset)
        else this.previous.pop()
        await this.load(Math.max(0,Number(id)))
        break
      case "db-query":{
        const params=JSON.parse(v.params||"[]")
        if(!Array.isArray(params)) throw new Error("绑定参数应为 JSON 数组")
        const request=this.loading=new AbortController()
        try{
          const output=await this.app.api.get("sql.query",{uri:this.uri,commit:this.commit,sql:v.sql,params,attachments:object(v.attachments)},request.signal)
          if(!request.signal.aborted)this.result=output
        }finally{if(this.loading===request)this.loading=undefined}
        break
      }
      case "db-money":{
        const uri=this.uri
        const request=this.loading=new AbortController()
        try{
          const result=await this.app.api.get("sql.finance",{uri,commit:this.commit,table:this.table,column:v.column,status:v.status||undefined,unit:v.unit,
            currency:v.currency,currency_column:v.currency_column||undefined,field:v.field},request.signal)
          if(!request.signal.aborted){
            this.app.calculation={uri,result}
            toast("资金核算完成 · "+result.count+" 条记录")
          }
        }finally{if(this.loading===request)this.loading=undefined}
        break
      }
      case "db-bind":{
        const field=this.app.calculation?.result.field
        const q=this.app.question?.rule.kind==="finance"&&this.app.question.rule.field===field?
          this.app.question:this.app.questions.find(q=>q.rule.kind==="finance"&&q.rule.field===field)
        if(q)this.app.qid=q.qid
        this.app.questionsPage.filter=""
        await this.app.bind({uri:this.uri,table:this.table,text:"sql.finance · "+this.table})
        return
      }
    }
    this.app.paint()
  }
}
