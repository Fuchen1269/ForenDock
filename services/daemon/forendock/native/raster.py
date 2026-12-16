"""Local block statistics. A screening visualization, never a forgery classifier."""
from __future__ import annotations

import math
import statistics
import struct
import zlib

from ..protocol import Fault

GRID = 8
MAX_PIXELS = 4_194_304


def inflate(body, limit):
    decoder = zlib.decompressobj()
    data = decoder.decompress(body, limit+1)
    if len(data) > limit or decoder.unconsumed_tail or not decoder.eof:
        raise Fault("压缩段截断或超过展开上限")
    return data


class Luma:
    """Compare horizontal brightness in 9 × 8 cells. Sixteen fixed samples per cell."""
    def __init__(self,width,height,scale=1):
        self.sums=[0]*72
        self.counts=[0]*72
        def points(extent,n):
            out={}
            for i in range(n*4):
                pos=(2*i+1)*extent//(8*n)//scale
                out.setdefault(pos,[]).append(i//4)
            return out
        self.columns=points(width,9)
        self.lines=points(height,8)

    def add(self,x,y,luma):
        for row in self.lines.get(y,()):
            for col in self.columns.get(x,()):
                cell=row*9+col
                self.sums[cell]+=luma
                self.counts[cell]+=1

    def result(self):
        if min(self.counts)!=16:
            return {}
        values=[(n+8)//16 for n in self.sums]
        word=0
        for i,value in enumerate(values):
            if i%9!=8:
                word=(word<<1) | int(value>values[i+1])
        return dict(dhash=f"{word:016x}",brightness=(sum(values)+36)//72,
                    contrast=max(values)-min(values),method="dhash-9x8-v1")


class Grid:
    def __init__(self, width, height):
        self.width, self.height = width, height
        self.sums, self.counts = [0]*64, [0]*64

    def observe(self, x, y, score):
        idx = min(7, y*8//self.height)*8 + min(7, x*8//self.width)
        self.sums[idx] += score
        self.counts[idx] += 1

    def result(self, method):
        means = [round(total/n, 3) if n else None for total, n in zip(self.sums, self.counts)]
        values = [v for v in means if v is not None]
        center = statistics.median(values) if values else 0
        scale = statistics.median(abs(x-center) for x in values) if values else 0
        high = [i for i, v in enumerate(means) if v is not None and v > center+max(1.0, 4.5*scale)]
        return {"cols": 8, "rows": 8, "scores": means, "review_cells": high,
                "method": method, "conclusive": False}


def paeth(a, b, c):
    p = a+b-c
    diffs = abs(p-a), abs(p-b), abs(p-c)
    return (a, b, c)[diffs.index(min(diffs))]


def pixels(rows, width, height, step, *, bgr=False):
    grid = Grid(width, height)
    signature=Luma(width,height)
    even, samples, previous = 0, 0, None
    for y, row in enumerate(rows):
        if y in signature.lines:
            for x in signature.columns:
                i=x*step
                if step<=2:
                    luma=row[i]
                else:
                    a,g,b=row[i:i+3]
                    if bgr:
                        a,b=b,a
                    luma=(299*a+587*g+114*b+500)//1000
                if step in (2,4) and not bgr:
                    alpha=row[i+step-1]
                    luma=(alpha*luma+(255-alpha)*255+127)//255
                signature.add(x,y,luma)
        for x in range(width):
            i = x*step
            v = row[i]
            even += 1 - (v & 1)
            samples += 1
            if x and y:
                score = abs(v-row[i-step]) + abs(v-previous[i])
                grid.observe(x, y, score)
        previous = row
    return dict(grid.result("channel_gradient"), signature=signature.result(), even_lsb_ratio=round(even/max(samples, 1), 5))


def png_grid(ihdr, data):
    if len(ihdr) < 13:
        raise Fault("PNG IHDR 不完整")
    w, h, depth, color, comp, filt, interlace = struct.unpack(">IIBBBBB", ihdr[:13])
    step = {0: 1, 2: 3, 4: 2, 6: 4}.get(color)
    if not (step and depth == 8 and not interlace and not comp and not filt and 0 < w*h <= MAX_PIXELS):
        return None
    stride = w*step
    raw = inflate(data, (stride+1)*h)
    if len(raw) != (stride+1)*h:
        raise Fault("PNG 扫描行长度不匹配")

    def rows():
        prev = bytes(stride)
        for p in range(0, len(raw), stride+1):
            mode = raw[p]
            row = bytearray(raw[p+1:p+stride+1])
            if mode > 4:
                raise Fault("不支持的 PNG 过滤器")
            if mode:
                for i in range(stride):
                    a = row[i-step] if i >= step else 0
                    b = prev[i]
                    if mode == 1:
                        predict = a
                    elif mode == 2:
                        predict = b
                    elif mode == 3:
                        predict = (a+b)//2
                    else:
                        predict = paeth(a, b, prev[i-step] if i >= step else 0)
                    row[i] = (row[i]+predict) & 255
            yield row
            prev = row
    return pixels(rows(), w, h, step)


def bmp_grid(data):
    if len(data) < 54:
        raise Fault("BMP 头截断")
    offset = int.from_bytes(data[10:14], "little")
    w, h, _, bits, compression = struct.unpack_from("<iiHHI", data, 18)
    if compression or bits not in (24, 32) or not 0 < w*abs(h) <= MAX_PIXELS:
        return None
    step = bits//8
    stride = (w*step+3) & ~3
    if offset+stride*abs(h) > len(data):
        return None
    order = range(h-1, -1, -1) if h > 0 else range(-h)
    return pixels((data[offset+i*stride:offset+(i+1)*stride] for i in order), w, abs(h), step, bgr=True)


def decode_table(raw):
    codes, p = {}, 16
    n = 0
    for bits, amount in enumerate(raw[:16], 1):
        for _ in range(amount):
            if p >= len(raw) or n >= 1 << bits:
                raise Fault("JPEG Huffman 表损坏")
            codes[bits, n] = raw[p]
            p += 1
            n += 1
        n <<= 1
    return codes, p


class Bits:
    def __init__(self, buf):
        self.data = buf.replace(b"\xff\0", b"\xff")
        self.pos = 0

    def symbol(self, table):
        code = 0
        for n in range(1, 17):
            if self.pos//8 >= len(self.data):
                raise Fault("JPEG 扫描数据截断")
            code = code*2 + ((self.data[self.pos//8] >> (7-self.pos%8)) & 1)
            self.pos += 1
            if (n, code) in table:
                return table[n, code]
        raise Fault("JPEG Huffman 编码无效")

    def block(self, dc, ac):
        width = self.symbol(dc)
        if width > 11:
            raise Fault("JPEG DC 分量无效")
        if self.pos+width>8*len(self.data):
            raise Fault("JPEG DC 分量截断")
        value=0
        for _ in range(width):
            value=(value<<1) | ((self.data[self.pos//8]>>(7-self.pos%8))&1)
            self.pos+=1
        self.delta=value if not width or value>=1<<(width-1) else value+1-(1<<width)
        pos, frequency = 1, 0
        while pos < 64:
            value = self.symbol(ac)
            if value == 0:
                break
            run, width = value >> 4, value & 15
            if width == 0 and run != 15:
                raise Fault("JPEG AC 分量无效")
            pos += run
            if pos >= 64:
                raise Fault("JPEG 游程越界")
            frequency += width * (1 + pos//16)
            self.pos += width
            pos += 1
        if self.pos > len(self.data)*8:
            raise Fault("JPEG 扫描数据不完整")
        return frequency


def jpeg_grid(segments, compressed):
    """Use baseline JPEG AC magnitude classes, without decompressing image pixels."""
    tables, sampling, selectors = {}, {}, {}
    quantizer,dc_scale={},{}
    baseline=False
    w = h = 0
    for tag, body in segments:
        if tag == 0xc0 and len(body) >= 9:
            h, w = struct.unpack_from(">HH", body, 1)
            count = body[5]
            baseline = body[0]==8
            if count not in (1, 3, 4) or len(body) < 6+3*count:
                return None
            for i in range(count):
                ident, mode = body[6+3*i:8+3*i]
                sampling[ident] = (mode >> 4, mode & 15)
                quantizer[ident] = body[8+3*i]
        elif tag==0xdb:
            pos=0
            while pos<len(body):
                width=1+(body[pos]>>4)
                if width>2 or pos+1+64*width>len(body):
                    raise Fault("JPEG 量化表越界")
                dc_scale[body[pos]&15]=int.from_bytes(body[pos+1:pos+1+width],"big")
                pos+=1+64*width
        elif tag in (0xc2, 0xdd):
            return None
        elif tag == 0xc4:
            pos = 0
            while pos+17 <= len(body):
                codes, n = decode_table(body[pos+1:])
                tables[body[pos]] = codes
                pos += n+1
        elif tag == 0xda and body:
            if len(body) < 1+2*body[0]:
                return None
            for i in range(body[0]):
                ident, index = body[1+2*i:3+2*i]
                selectors[ident] = (index >> 4, 16+(index & 15))
    if (not sampling or not 0 < w*h <= MAX_PIXELS or sampling.keys() != selectors.keys()
            or any(not 1 <= n <= 4 for pair in sampling.values() for n in pair)
            or any(k not in tables for pair in selectors.values() for k in pair)):
        return None
    mw, mh = [max(values) for values in zip(*sampling.values())]
    grid = Grid(w, h)
    bits = Bits(compressed)
    signature = Luma(w,h,8)
    first=next(iter(selectors))
    scale=dc_scale.get(quantizer[first])
    use_dc=(baseline and bool(scale) and first==next(iter(sampling)) and len(sampling) in (1,3)
            and sampling[first]==(mw,mh))
    level=0
    for y in range(math.ceil(h/(mh*8))):
        for x in range(math.ceil(w/(mw*8))):
            for idx, (ident, (dc, ac)) in enumerate(selectors.items()):
                hor, ver = sampling[ident]
                for j in range(ver):
                    for i in range(hor):
                        score = bits.block(tables[dc], tables[ac])
                        px, py = (x*hor+i)*8, (y*ver+j)*8
                        if idx == 0 and px < w and py < h:
                            grid.observe(px, py, score)
                        if idx==0 and use_dc:
                            level+=bits.delta
                            signature.add(px//8,py//8,min(255,max(0,128+(level*scale+4)//8)))
    result=grid.result("jpeg_ac_magnitude")
    if use_dc:
        result["signature"]=signature.result()
    return result
