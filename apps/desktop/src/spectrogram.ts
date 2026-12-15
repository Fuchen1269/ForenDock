import {h,button,ib,empty,option,submit,message} from "./ui.js"

type Read=(offset:number,length:number,signal:AbortSignal)=>Promise<Uint8Array>
interface Format {
  channels:number, rate:number, stride:number, bits:number, float:boolean
}
interface Wave extends Format {
  start:number, frames:number
}
interface Plot {
  wave:Wave, first:number, count:number, span:number, fft:number, columns:number,
  levels:Float32Array, peak:number, channel:number
}

const block=65536
const sizes=[256,512,1024,2048]
const spans=[0.25,0.5,1,2,4]
const fourCC=(v:DataView,i:number)=>String.fromCharCode(...new Uint8Array(v.buffer,v.byteOffset+i,4))

function format(v:DataView,length:number):Format {
  let type=v.getUint16(0,true)
  const channels=v.getUint16(2,true),rate=v.getUint32(4,true),bytes=v.getUint32(8,true)
  const stride=v.getUint16(12,true),bits=v.getUint16(14,true)
  if(type===0xfffe){
    const suffix=[0,0,16,0,128,0,0,170,0,56,155,113]
    if(length<40||v.getUint16(16,true)<22||v.getUint16(16,true)>length-18||
       v.getUint16(18,true)>bits||suffix.some((b,i)=>v.getUint8(28+i)!==b))
      throw new Error("WAVE 扩展格式标识无效")
    type=v.getUint32(24,true)
  }
  if(!(type===1&&[8,16,24,32].includes(bits))&&!(type===3&&[32,64].includes(bits)))
    throw new Error("仅支持 PCM 8、16、24、32 位和 IEEE 浮点 32、64 位 WAV")
  if(!channels||channels>32||!rate||rate>768000||stride!==channels*bits/8||bytes!==rate*stride)
    throw new Error("采样率、声道数或采样帧长度无效")
  return {channels,rate,stride,bits,float:type===3}
}

// Read chunk headers with a single 4 KiB cache. Skip payloads, including large LIST/JUNK chunks.
export async function waveHeader(read:Read,size:number,signal:AbortSignal):Promise<Wave>{
  let cache:Uint8Array=new Uint8Array(),base=0
  async function at(offset:number,need:number){
    signal.throwIfAborted()
    if(offset+need>size)throw new Error("WAV 文件头截断")
    if(offset<base||offset+need>base+cache.length){
      cache=await read(offset,4096,signal)
      signal.throwIfAborted()
      base=offset
    }
    if(cache.length<need)throw new Error("WAV 文件头读取不完整")
    return new DataView(cache.buffer,cache.byteOffset+offset-base,need)
  }
  const riff=await at(0,12),end=8+riff.getUint32(4,true)
  if(fourCC(riff,0)!=="RIFF"||fourCC(riff,8)!=="WAVE")throw new Error("文件签名不符合 RIFF/WAVE")
  if(end<12||end>size)throw new Error("RIFF 声明长度越界")
  let fmt:Format|undefined,start=0,bytes=0,parts=0
  for(let pos=12;pos<end;){
    if(++parts>128||pos+8>end)throw new Error("RIFF 分块过多或块头不完整")
    const header=await at(pos,8),kind=fourCC(header,0),length=header.getUint32(4,true)
    pos+=8
    if(pos+length>end)throw new Error("RIFF 分块越界")
    if(kind==="fmt "){
      if(fmt||length<16)throw new Error("WAV 格式块重复或过短")
      fmt=format(await at(pos,Math.min(40,length)),length)
    }else if(kind==="data"){
      if(start)throw new Error("当前视图仅支持单个 data 块")
      start=pos
      bytes=length
    }
    pos+=length
    if(pos<end)pos+=length%2
  }
  if(!fmt||!bytes||bytes%fmt.stride)throw new Error("缺少 WAV 格式或完整音频采样帧")
  return {...fmt,start,frames:bytes/fmt.stride}
}

function amplitude(f:Format,view:DataView,i:number){
  if(f.float){
    const value=f.bits===32?view.getFloat32(i,true):view.getFloat64(i,true)
    if(!Number.isFinite(value))throw new Error("WAV 含非有限浮点采样值")
    return value
  }
  if(f.bits===8)return (view.getUint8(i)-128)/128
  if(f.bits===16)return view.getInt16(i,true)/32768
  if(f.bits===24)return ((view.getInt8(i+2)<<16)|view.getUint16(i,true))/8388608
  return view.getInt32(i,true)/2147483648
}

// Radix-2 short-time FFT. A periodic Hann window sums to n/2. The one-sided
// amplitude spectrum doubles only positive frequencies strictly below Nyquist.
function transform(samples:Float64Array,offset:number,count:number,n:number,signal:AbortSignal){
  const real=new Float64Array(n),imag=new Float64Array(n),reversed=new Uint16Array(n)
  const cos=new Float64Array(n),sin=new Float64Array(n),hann=new Float64Array(n)
  for(let i=0;i<n;i++){
    const phase=-2*Math.PI*i/n
    cos[i]=Math.cos(phase)
    sin[i]=Math.sin(phase)
    hann[i]=(1-cos[i])/2
    reversed[i]=(reversed[i>>1]>>1)|((i&1)*(n>>1))
  }
  const columns=Math.min(768,Math.ceil(count/(n/8))),rows=n/2+1
  const levels=new Float32Array(columns*rows)
  let peak=0
  for(let x=0;x<columns;x++){
    signal.throwIfAborted()
    const begin=offset+Math.floor((x+0.5)*count/columns)-n/2
    for(let i=0;i<n;i++){
      real[reversed[i]]=(samples[begin+i]??0)*hann[i]
    }
    imag.fill(0)
    for(let len=2;len<=n;len*=2){
      for(let base=0;base<n;base+=len){
        for(let j=0;j<len/2;j++){
          const a=base+j,b=a+len/2,k=j*n/len
          const r=real[b]*cos[k]-imag[b]*sin[k],s=real[b]*sin[k]+imag[b]*cos[k]
          real[b]=real[a]-r
          imag[b]=imag[a]-s
          real[a]+=r
          imag[a]+=s
        }
      }
    }
    for(let k=0;k<rows;k++){
      const i=x*rows+k,value=Math.hypot(real[k],imag[k])*(k===0||k===n/2?2:4)/n
      if(!Number.isFinite(value))throw new Error("WAV 采样值超出可计算范围")
      levels[i]=20*Math.log10(value)
      if(levels[i]>levels[peak])peak=i
    }
  }
  return {columns,levels,peak}
}

export async function wavePage(read:Read,wave:Wave,first:number,channel:number,seconds:number,fft:number,
                               signal:AbortSignal):Promise<Plot>{
  const {stride,frames,rate,start,bits}=wave
  if(!Number.isSafeInteger(first)||first<0||first>=frames||!Number.isInteger(channel)||
     channel<0||channel>=wave.channels||!sizes.includes(fft)||!spans.includes(seconds))
    throw new Error("语谱图时间、声道或窗口参数越界")
  // Cap reads and FFT hop independently. Include half a window on either side so
  // page boundaries never introduce artificial silences into the spectrum.
  const span=Math.min(Math.max(1,Math.floor(seconds*rate)),Math.floor(2**21/stride)-fft,768*fft/2)
  const count=Math.min(span,frames-first)
  const from=Math.max(0,first-fft/2),until=Math.min(frames,first+count+fft/2)
  const samples=new Float64Array(until-from)
  const step=Math.floor(block/stride)
  for(let frame=from;frame<until;frame+=step){
    signal.throwIfAborted()
    const n=Math.min(step,until-frame)
    const data=await read(start+frame*stride,Math.max(4096,n*stride),signal)
    signal.throwIfAborted()
    if(data.length<n*stride)throw new Error("采样窗口读取不完整")
    const view=new DataView(data.buffer,data.byteOffset,data.byteLength)
    for(let i=0;i<n;i++)samples[frame-from+i]=amplitude(wave,view,i*stride+channel*bits/8)
  }
  return {wave,first,count,span,fft,channel,...transform(samples,first-from,count,fft,signal)}
}

const number=(n:number,places=2)=>Number(n.toFixed(places)).toString()
const time=(frame:number,rate:number)=>number(frame/rate,6)
const colorStops=[[9,23,45],[38,59,117],[10,145,160],[85,211,169],[255,228,119]]
const palette=Array.from({length:256},(_,i)=>{
  const pos=i/255*4,index=Math.min(3,Math.floor(pos))
  return colorStops[index].map((c,k)=>c+(colorStops[index+1][k]-c)*(pos-index))
})

function point(plot:Plot,index:number){
  const {fft,columns,wave,first,count,levels,channel}=plot,rows=fft/2+1
  const hz=index%rows*wave.rate/fft
  const frame=first+Math.floor((Math.floor(index/rows)+0.5)*count/columns)
  const offset=wave.start+frame*wave.stride+channel*wave.bits/8
  const level=levels[index]===-Infinity?"静音":levels[index].toFixed(1)+" dBFS"
  return {offset,text:`${time(frame,wave.rate)} s  ·  ${number(hz)} Hz  ·  ${level}`}
}

// Retain the strongest measured bin in each pixel when the plot is reduced.
function draw(canvas:HTMLCanvasElement,p:Plot,floor:number,seek:(pos:number)=>void){
  const context=canvas.getContext("2d")
  if(!context)throw new Error("当前窗口不支持 Canvas 2D")
  const {columns,fft,levels}=p,rows=fft/2+1
  const w=canvas.width=Math.max(1,Math.min(columns,canvas.clientWidth))
  const h=canvas.height=Math.max(1,Math.min(rows,canvas.clientHeight))
  const strongest=new Int32Array(w*h).fill(-1)
  for(let x=0;x<columns;x++)for(let y=0;y<rows;y++){
    const pixel=Math.floor(x*w/columns)+(h-1-Math.floor(y*h/rows))*w
    const index=x*rows+y
    if(strongest[pixel]<0||levels[index]>levels[strongest[pixel]])strongest[pixel]=index
  }
  const image=context.createImageData(w,h)
  strongest.forEach((index,i)=>{
    const color=palette[Math.min(255,Math.max(0,Math.round(255*(1-levels[index]/floor))))]
    image.data[4*i]=color[0]
    image.data[4*i+1]=color[1]
    image.data[4*i+2]=color[2]
    image.data[4*i+3]=255
  })
  context.putImageData(image,0,0)
  const value=(ev:MouseEvent)=>{
    const bounds=canvas.getBoundingClientRect()
    const x=Math.max(0,Math.min(w-1,Math.floor((ev.clientX-bounds.left)/bounds.width*w)))
    const y=Math.max(0,Math.min(h-1,Math.floor((ev.clientY-bounds.top)/bounds.height*h)))
    return point(p,strongest[x+y*w])
  }
  const readout=canvas.closest("figure")!.querySelector("output")!
  const title="峰值 · "+point(p,p.peak).text
  canvas.onpointermove=e=>{readout.textContent=value(e).text}
  canvas.onpointerleave=()=>{readout.textContent=title}
  canvas.onclick=e=>seek(value(e).offset)
}

export class Spectrogram {
  private request?:AbortController
  private canvas?:HTMLCanvasElement
  private resize?:ResizeObserver
  private error=""
  private plot?:Plot
  private first=0
  private seconds=2
  private fft=512
  private channel=0
  private floor=-96

  private unmount(){
    this.resize?.disconnect()
    this.resize=undefined
    if(this.canvas){
      this.canvas.onpointermove=this.canvas.onpointerleave=this.canvas.onclick=null
      this.canvas.width=this.canvas.height=0
      this.canvas=undefined
    }
  }
  clear(){
    this.request?.abort()
    this.request=undefined
    this.plot=undefined
    this.error=""
    this.unmount()
  }
  sync(read:Read,size:number,paint:()=>void,seek:(position:number)=>void){
    if(this.request||this.error)return
    if(this.plot){
      this.unmount()
      const canvas=document.querySelector<HTMLCanvasElement>(".wave-plot canvas")
      if(!canvas)return
      this.canvas=canvas
      let width=0,height=0
      const repaint=()=>{
        if(!this.plot||this.canvas!==canvas||width===canvas.clientWidth&&height===canvas.clientHeight)return
        width=canvas.clientWidth
        height=canvas.clientHeight
        try{draw(canvas,this.plot,this.floor,seek)}
        catch(e){
          this.clear()
          this.error=message(e)
          paint()
        }
      }
      this.resize=new ResizeObserver(repaint)
      this.resize.observe(canvas)
      repaint()
      return
    }
    const request=this.request=new AbortController()
    const signal=request.signal
    void waveHeader(read,size,signal)
      .then(wave=>wavePage(read,wave,this.first,this.channel,this.seconds,this.fft,signal))
      .then(result=>{if(!signal.aborted)this.plot=result})
      .catch(e=>{if(!signal.aborted)this.error=message(e)})
      .finally(()=>{
        if(signal.aborted)return
        this.request=undefined
        paint()
      })
  }
  change(action:string,id:string){
    const p=this.plot
    if(!p)return
    const {wave,span}=p
    switch(action){
      case "viewer-wave-page":this.first=Math.max(0,this.first+Number(id)*span);break
      case "viewer-wave-channel":this.channel=Number(id);break
      case "viewer-wave-fft":this.fft=Number(id);break
      case "viewer-wave-span":this.seconds=Number(id);break
      case "viewer-wave-range":this.floor=Number(id);return
      case "viewer-wave-time":{
        if(!/^\d{1,10}(\.\d{1,9})?$/.test(id))throw new Error("请输入秒数，最多保留 9 位小数")
        const [second,fraction=""]=id.split(".")
        const frame=Number(BigInt(second+fraction.padEnd(9,"0"))*BigInt(wave.rate)/1000000000n)
        if(frame>=wave.frames)throw new Error("定位时间超出音频范围")
        this.first=frame
        break
      }
    }
    this.clear()
  }
  get peak(){
    return this.plot&&point(this.plot,this.plot.peak)
  }
  render(){
    const p=this.plot
    if(this.error)return empty("无法绘制语谱图",this.error,"warn")
    if(!p)return empty("正在读取本机采样窗口…")
    const {wave,first,count,span,fft}=p,{rate,channels,frames}=wave
    const peak=this.peak!
    const labels=[0,1,2,3,4]
    const choice=(key:string,label:string,list:number[],active:number,unit:string)=>
      h`<select data-change="viewer-wave-${key}" class="fit" aria-label="${label}">
        ${list.map(n=>option(String(n),n+unit,String(active)))}</select>`
    return h`<figure class="wave-plot">
      <header class="wrap-row"><h3>语谱图</h3>
        <small>${wave.float?"IEEE 浮点":"PCM"} ${wave.bits} 位 · ${rate} Hz · ${channels} 声道 · ${time(frames,rate)} s</small>
      </header>
      <div class="row compact wrap-row wave-settings">
        ${channels>1&&h`<select class="fit" data-change="viewer-wave-channel" aria-label="分析声道">
          ${Array.from({length:channels},(_,i)=>option(String(i),channels===2?(i?"右声道":"左声道"):"声道 "+(i+1),String(this.channel)))}</select>`}
        ${choice("fft","FFT 窗长",sizes,fft," 点")}
        ${choice("span","每页时长",spans,this.seconds," s / 页")}
        ${choice("range","显示下限",[-72,-96,-120],this.floor," dB")}
        <span class="spacer"></span><small>Hann 窗 · ${number(rate/fft,3)} Hz / 格</small>
      </div>
      <div class="wave-grid">
        <div class="wave-frequency">${labels.map(i=>h`<span>${number((4-i)*rate/8,3)}${i===0?" Hz":""}</span>`)}</div>
        <canvas role="img" aria-label="语谱图，横轴时间，纵轴频率，峰值 ${peak.text}"></canvas>
        <div class="wave-time">${labels.map(i=>h`<span>${time(first+count*i/4,rate)}${i===4?" s":""}</span>`)}</div>
      </div>
      <div class="row compact wave-scale">${this.floor} <i></i> 0 dBFS</div>
      <figcaption class="row wrap-row"><output>峰值 · ${peak.text}</output>
        ${button("viewer-wave-hex","定位峰值","target",String(peak.offset),"small subtle")}</figcaption>
      <small>移动指针读取频率和幅度，点击图中位置查看对应采样的十六进制字节。</small>
      ${span<this.seconds*rate&&h`<small>当前参数下每页最多显示 ${time(span,rate)} s。</small>`}
      <footer class="wrap-row">
        <form class="row compact" data-form="viewer-wave-time" data-keep="wave-${first}">
          <input id="wave-time" inputmode="decimal" name="time" aria-label="起始秒数" placeholder="起始秒数" required>
          ${submit("定位","","small")}</form>
        <span class="spacer"></span>
        ${first>0&&ib("viewer-wave-page","上一时间段","back","-1")}
        <small>${time(first,rate)}–${time(first+count,rate)} s</small>
        ${first+count<frames&&ib("viewer-wave-page","下一时间段","arrow","1")}
      </footer>
    </figure>`
  }
}
