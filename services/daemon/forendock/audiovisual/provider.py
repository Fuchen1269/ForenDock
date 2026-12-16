"""Local media tools. All analysis uses one verified copy, a fixed template and a sealed work order."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .. import tool_order
from ..protocol import Fault
from ..workspace import digest,fingerprint,private_dir

NATIVE = Path(__file__).resolve().parents[1]/"native/target/forendock-media"
IMAGE = {"png","jpeg","bmp","tiff","gif"}
AV = {"mov":"mov","wav":"wav","flac":"flac","ogg":"ogg","id3":"mp3"}
APPLE = ("vision","speech")
NAMES = {"vision":"Apple Vision","speech":"Apple SpeechTranscriber","tesseract":"Tesseract","ffprobe":"ffprobe"}


def validate(info,engine,language):
    kind=info["format"]
    if engine not in NAMES:
        raise Fault("未知媒体引擎")
    if engine=="ffprobe":
        if kind not in AV or language is not None:
            raise Fault("ffprobe 仅可读取支持的影音容器，不接受语言参数")
        return
    if info.get("error"):
        raise Fault(info["error"])
    if engine=="speech":
        if kind!="wav" or not info.get("frames"):
            raise Fault("语音转写需要可定位的 WAV 录音")
    elif kind not in IMAGE:
        raise Fault("OCR 需要有尺寸信息的图片")
    elif info["width"]*info["height"]>128*1024**2:
        raise Fault("原始图像超出本机单次识别的像素预算")
    if engine=="tesseract" and info.get("orientation",1)!=1:
        raise Fault("旋转图片请选支持显示方向的本地系统引擎")
    if not language or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*(?:\+[A-Za-z0-9][A-Za-z0-9_-]*)*",language):
        raise Fault("请指定一个有效的本地语言标识")


def template(engine,language,kind):
    if engine in APPLE:
        return [engine,language,"@copy"]
    if engine=="tesseract":
        return ["@copy","stdout","-l",language,"tsv"]
    # No manifests or playlists. The demuxer is determined by bytes before invoking the probe.
    args=["-v","error","-protocol_whitelist","file","-f",AV[kind],"-format_whitelist",AV[kind]]
    if kind=="mov":
        args+=["-enable_drefs","0","-use_absolute_path","0"]
    return args+["-show_format","-show_streams","-show_chapters","-show_program_version","-of","json","-i","@copy"]


class MediaTools:
    def __init__(self,hub):
        self.hub=hub
        self.ws=hub.ws

    def binary(self,engine):
        if engine in APPLE:
            if (sys.platform!="darwin" or not NATIVE.is_file() or NATIVE.resolve()!=NATIVE
                    or not os.access(NATIVE,os.X_OK) or not self.hub._trusted(NATIVE)):
                return
            return str(NATIVE)
        return self.hub.adapter(engine).path

    def apple_status(self):
        path=self.binary("vision")
        if not path:
            raise Fault("无本机识别程序，请检查 macOS 构建")
        with tempfile.TemporaryDirectory(dir=self.ws.root) as temp, tempfile.TemporaryFile(dir=temp) as out, \
                tempfile.TemporaryFile(dir=temp) as errors:
            try:
                code=self.hub.runner.media([path,"status"],timeout=12,out=out,errors=errors,
                                           cwd=Path(temp),check=lambda:None)
                out.seek(0)
                body=json.loads(out.read(65537))
                if code or not isinstance(body,dict) or body.get("protocol")!=1 or any(
                        not isinstance(body.get(k),list) or not all(isinstance(v,str) for v in body[k]) for k in APPLE):
                    raise Fault("无法读取本机已安装的识别语言")
                return body
            except (OSError,ValueError,subprocess.SubprocessError,RecursionError) as exc:
                raise Fault("系统媒体引擎没有返回有效的语言清单") from exc

    def status(self):
        reason=None
        try:
            details=self.apple_status()
        except Fault as exc:
            details,reason={},str(exc)
        for engine in APPLE:
            languages=details.get(engine,[])
            if engine=="speech" and not details.get("speech_available"):
                missing="本机不支持 SpeechTranscriber，需兼容的 macOS 26 或更新系统"
            else:
                missing="当前进程未检出已安装的语言模型"
            yield dict(engine=engine,name=NAMES[engine],languages=languages,system=details.get("system"),
                       state="READY" if languages else "MISSING",reason=None if languages else reason or missing)
        for engine in ("tesseract","ffprobe"):
            found=bool(self.binary(engine))
            yield dict(engine=engine,name=NAMES[engine],state="DETECTED" if found else "MISSING",
                       reason="已找到路径，未验证运行和语言包" if found else "未绑定或未检测到本机可执行文件")

    def identity(self,engine):
        path=self.binary(engine)
        if not path:
            raise Fault("本机媒体引擎未安装或未绑定")
        if engine in APPLE:
            product=dict(name=NAMES[engine],origin="bundle",entry_sha256=digest(Path(path)),
                         entry_stamp=fingerprint(Path(path).lstat()))
        else:
            product=self.hub.product(engine,path)
        return dict(path=path,product=product)

    @contextmanager
    def invoke(self,spec,info,job,check,update):
        engine,language=spec["engine"],spec["language"]
        program=spec["program"]
        node=spec["target"]
        product=program["product"].copy()
        validate(info,engine,language)
        def confirm():
            check()
            if self.identity(engine)!=program:
                raise Fault("识别程序或绑定已变化，请重新确认")
        confirm()
        if engine in APPLE:
            status=self.apple_status()
            if language not in status[engine]:
                raise Fault("所选语言未安装，未下载模型或发送录音")
            product["build"]=status["system"]
        args=template(engine,language,info["format"])
        last_stage=None
        def step(stage,progress):
            nonlocal last_stage
            check()
            if stage!=last_stage:
                last_stage=stage
                update(stage=stage,progress=progress)
        def progress(stage,n):
            step(stage,{"copy":5,"verify":18,"recheck":65}[stage])
        with self.hub.work_order(node,engine,"media",product,job) as order, \
                tempfile.TemporaryDirectory(dir=private_dir(self.ws.derived),prefix="media-") as temp, \
                tempfile.TemporaryFile(dir=temp) as out, tempfile.TemporaryFile(dir=temp) as err:
            cwd=Path(temp)
            copy=cwd/("media."+info["format"])
            self.hub._working_copy(node,copy,progress)
            stamp=fingerprint(copy.lstat())
            step("invoke",27)
            confirm()
            tool_order.transition(self.ws,order,"INVOKING",copy=dict(name=copy.name,stamp=stamp,
                                  sha256=node["sha256"],disposable=True),template=args)
            argv=[program["path"],*(str(copy) if s=="@copy" else s for s in args)]
            try:
                timeout=180+info.get("duration_ms",0)//1000*2
                code=self.hub.runner.media(argv,timeout=timeout,out=out,errors=err,cwd=cwd,check=check)
            finally:
                self.hub._recheck(node,copy,stamp,progress)
                confirm()
            out.seek(0)
            err.seek(0)
            step("derive",75)
            outputs=[]
            for role,stream in (("raw",out),("diagnostic",err)):
                if role=="diagnostic" and not os.fstat(err.fileno()).st_size:
                    continue
                ext="log" if role=="diagnostic" else {"tesseract":"tsv","ffprobe":"json"}.get(engine,"jsonl")
                path=self.ws.derive(node["uri"],f"media-{order['id']}-{role}.{ext}",
                        lambda dest:shutil.copyfileobj(stream,dest,1024*1024),ext,metadata=dict(
                        operation="media-"+role,engine=engine,language=language,returncode=code,
                        template=args,product=product,order=order["id"]))
                outputs.append(tool_order.reference(path,role))
            tool_order.transition(self.ws,order,"CAPTURED",outputs=outputs,returncode=code)
            if code:
                raise Fault(f"{NAMES[engine]} 未成功，保留了工单 {order['id']} 和原始诊断")
            yield outputs[0],order
