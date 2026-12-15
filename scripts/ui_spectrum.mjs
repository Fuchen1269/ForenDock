import assert from "node:assert/strict"

export async function exerciseSpectrum({page,el,act,file,text,select,input,submit,shot,narrow}){
  const peak=hz=>text(".wave-plot output","峰值 ·").then(()=>text(".wave-plot output",`${hz} Hz  ·  -6.0 dBFS`))
  await file("bands.wav")
  await act("viewer-mode","spectrum")
  await peak(1000)
  const canvas=el(".wave-plot canvas:visible")
  const pixels=await canvas.evaluate(c=>{
    const {data}=c.getContext("2d").getImageData(0,0,c.width,c.height)
    const maxAt=[]
    const colors=new Set()
    for(let x=0;x<c.width;x++){
      let peak=0,max=-1
      for(let y=0;y<c.height;y++){
        const i=4*(y*c.width+x)
        const intensity=data[i+1]
        colors.add(intensity)
        if(intensity>max){max=intensity;peak=y}
      }
      maxAt.push(peak/c.height)
    }
    return {colors:colors.size,match:maxAt.filter(y=>Math.abs(y-0.75)<0.02).length/maxAt.length}
  })
  assert.ok(pixels.colors>20&&pixels.match>0.95,JSON.stringify(pixels))
  await shot("24-spectrogram")
  await narrow("25-spectrogram-small")
  await select("viewer-wave-channel","1")
  await peak(500)
  await act("viewer-wave-page","1")
  await peak(1500)
  await select("viewer-wave-fft","1024")
  await text(".wave-settings","7.813 Hz")
  await select("viewer-wave-span","1")
  await text(".wave-plot footer","2–3 s")
  await select("viewer-wave-range","-120")
  await text(".wave-scale","-120")
  await input("#wave-time","2.5")
  await submit("viewer-wave-time")
  await text(".wave-plot footer","2.5–3.5 s")
  await act("work-tab","analysis")
  await el(".wave-plot").waitFor({state:"detached"})
  await act("work-tab","file")
  await peak(1500)
  const offset=Number(await el('[data-act="viewer-wave-hex"]:visible').getAttribute("data-id"))
  assert.ok(offset>=4150+20000*4&&offset<4150+28000*4)
  assert.equal((offset-4150)%4,2)
  await act("viewer-wave-hex")
  await page.waitForFunction(value=>document.getElementById("seek")?.value===value,String(offset))
  await el(".hex-line.mark b:visible").waitFor()
  await act("viewer-mode","spectrum")
  await peak(1000)
  await act("viewer-wave-page","1")
  await peak(2000)
  await canvas.click()
  await el(".hex-line.mark b:visible").waitFor()
  const clicked=Number(await el("#seek").inputValue())
  assert.ok(clicked>=4150+23900*4&&clicked<=4150+24100*4)
  assert.equal((clicked-4150)%4,0)
}

// Reuse the compiled implementation with synthetic byte windows; no browser or RPC needed.
export async function testWaveWindows(bytes){
  const {waveHeader,wavePage}=await import("../apps/desktop/dist/spectrogram.js")
  const signal=new AbortController().signal
  const reader=buffer=>async (offset,length,cancel)=>{
    cancel.throwIfAborted()
    assert.ok(offset>=0&&offset<buffer.length&&length>=4096&&length<=65536)
    return buffer.subarray(offset,offset+length)
  }
  const read=reader(bytes)
  const wave=await waveHeader(read,bytes.length,signal)
  assert.deepEqual(wave,{channels:2,rate:8000,stride:4,bits:16,float:false,start:4150,frames:32000})
  for(const [frame,channel,hz] of [[0,0,1000],[0,1,500],[16000,0,2000],[16000,1,1500]]){
    const plot=await wavePage(read,wave,frame,channel,2,512,signal)
    assert.equal(plot.peak%257*wave.rate/512,hz)
    assert.ok(Math.abs(plot.levels[plot.peak]+6.02)<0.01)
    assert.equal(plot.count,16000)
  }
  const readCounts=[]
  const last=await wavePage(async (...args)=>{
    readCounts.push(args.slice(0,2))
    return read(...args)
  },wave,31999,1,2,512,signal)
  assert.equal(last.count,1)
  assert.deepEqual(readCounts,[[4150+(31999-256)*4,4096]])
  for(const [frame,ch,span,n] of [[32000,0,1,512],[-1,1,1,512],[0,2,1,512],[0,1,0,512],[0,0,1,500]])
    await assert.rejects(wavePage(read,wave,frame,ch,span,n,signal),/越界/)
  const stopped=new AbortController()
  let requests=0
  await assert.rejects(wavePage(async (...args)=>{
    requests++
    const data=await read(...args)
    stopped.abort()
    return data
  },wave,0,0,4,1024,stopped.signal),{name:"AbortError"})
  assert.equal(requests,1)
  await assert.rejects(wavePage(async ()=>bytes.subarray(0,100),wave,0,0,2,512,signal),/不完整/)
  await assert.rejects(waveHeader(read,bytes.length-1,signal),/越界/)
  for(const [offset,value] of [[0,0],[16,0xffffffff],[4122,14],[4126,7],[4128,0],[4130,0],
                              [4134,10],[4138,0],[4140,0],[4146,127999]]){
    const corrupt=Buffer.from(bytes)
    corrupt.writeUInt32LE(value,offset)
    await assert.rejects(waveHeader(reader(corrupt),corrupt.length,signal))
  }
  const extensible=Buffer.concat([bytes.subarray(0,4142),Buffer.alloc(24),bytes.subarray(4142)])
  extensible.writeUInt32LE(extensible.length-8,4)
  extensible.writeUInt32LE(40,4122)
  extensible.writeUInt16LE(0xfffe,4126)
  extensible.writeUInt16LE(22,4142)
  extensible.writeUInt16LE(16,4144)
  extensible.writeUInt32LE(3,4146)
  extensible.write("0100000000001000800000aa00389b71",4150,"hex")
  assert.deepEqual(await waveHeader(reader(extensible),extensible.length,signal),{...wave,start:4174})
  extensible[4165]=0
  await assert.rejects(waveHeader(reader(extensible),extensible.length,signal),/扩展格式/)
  const crowded=Buffer.concat([bytes.subarray(0,12),Buffer.alloc(128*8),bytes.subarray(4118)])
  crowded.writeUInt32LE(crowded.length-8,4)
  await assert.rejects(waveHeader(reader(crowded),crowded.length,signal),/分块过多/)
  const repeated=Buffer.concat([bytes,bytes.subarray(4142)])
  repeated.writeUInt32LE(repeated.length-8,4)
  await assert.rejects(waveHeader(reader(repeated),repeated.length,signal),/单个 data/)
  for(const [type,bits] of [[1,8],[1,16],[1,24],[1,32],[3,32],[3,64]]){
    const stride=bits/8
    const b=Buffer.alloc(44+stride*1024)
    b.write("RIFF")
    b.writeUInt32LE(b.length-8,4)
    b.write("WAVEfmt ",8)
    b.writeUInt32LE(16,16)
    b.writeUInt16LE(type,20)
    b.writeUInt16LE(1,22)
    b.writeUInt32LE(8000,24)
    b.writeUInt32LE(8000*stride,28)
    b.writeUInt16LE(stride,32)
    b.writeUInt16LE(bits,34)
    b.write("data",36)
    b.writeUInt32LE(stride*1024,40)
    for(let i=0;i<1024;i++){
      const amplitude=[0,0.5,0,-0.5][i%4],offset=44+i*stride
      if(type===3)b[bits===32?"writeFloatLE":"writeDoubleLE"](amplitude,offset)
      else if(bits===8)b[offset]=128+amplitude*128
      else b.writeIntLE(amplitude*2**(bits-1),offset,stride)
    }
    const format=await waveHeader(reader(b),b.length,signal)
    const p=await wavePage(reader(b),format,0,0,1,256,signal)
    assert.equal(p.peak%129,64)
    assert.ok(Math.abs(p.levels[p.peak]+6.0206)<0.001)
    if(type===3){
      b[bits===32?"writeFloatLE":"writeDoubleLE"](NaN,44)
      await assert.rejects(wavePage(reader(b),format,0,0,1,256,signal),/非有限/)
    }
  }
}
