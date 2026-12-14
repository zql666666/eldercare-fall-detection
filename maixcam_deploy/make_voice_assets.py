# -*- coding: utf-8 -*-
"""
make_voice_assets.py — 生成 MaixCAM-Pro 板端中文提示音（PC 端运行，零依赖）

输出：maixcam_deploy/voice_assets/*.wav
格式：48000 Hz / 单声道 / S16_LE  （MaixPy 官方只测过这套参数）
烧录：把整个 voice_assets 目录拷到板端 /root/voice/

    python make_voice_assets.py                 # 自动挑可用引擎
    python make_voice_assets.py --engine sapi  # 强制 Windows 系统语音
    python make_voice_assets.py --engine tone  # 只生成提示音（无中文 TTS 时验证播放链路）

引擎优先级：
  1. edge   —— 微软在线神经语音（zh-CN-XiaoxiaoNeural 晓晓），音质最好，需联网
                mp3 → ffmpeg 转 48k/mono/S16_LE wav（imageio-ffmpeg 自带 ffmpeg）
  2. sapi   —— Windows 内置语音合成（win32com，零安装；无 win32com 时走 PowerShell）
  3. tone   —— 纯合成提示音，不是人声，仅用于验证"能出声"
离线兜底：edge 需联网，失败自动退 sapi；sapi 无中文音色再退 tone，仍生成文件不中断。

依赖：pip install edge-tts imageio-ffmpeg

voice_ai_bridge.py 会 import 本文件的 synth_to_wav() 来给 AI 话术合成 WAV。
"""
import argparse
import array
import base64
import hashlib
import math
import os
import shutil
import subprocess
import sys
import tempfile
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "voice_assets")
RATE = 48000

# 板端 voice.py 的 CLIP_* 名称必须与此一一对应
CLIPS = {
    "fall":      "检测到跌倒，请先不要起身，已经通知护理人员。",
    "smoke":     "烟雾浓度异常，请尽快离开房间，已经通知护理人员。",
    "temp":      "室内温度异常，请注意防暑降温。",
    "lying":     "已进入休息状态，系统会持续监护。",
    "recovered": "状态已恢复正常，请放心。",
    "acked":     "已确认，报警解除。",
    "calling":   "正在呼叫家属，请稍候。",
    # C 方案语音问答：TTS 不可用 / 未听清时板端兜底提示
    "listening":      "请说出您的需求，我来帮您。",
    "thinking":       "正在为您处理，请稍候。",
    "not_understood": "没有听清，请再说一次。",
    # 开机 / AI 聊天开关反馈（用「智能聊天」，SAPI 中文音色把 AI 念成字母）
    "boot":      "系统已启动，开始监护。",
    "chat_on":   "智能聊天已开启，请说出您的需求。",
    "chat_off":  "智能聊天已关闭。",
}


# ---------------- WAV 工具 ----------------
def _resample(pcm, src_rate, dst_rate=RATE):
    """纯标准库线性插值重采样（Python 3.13 已移除 audioop）。"""
    if src_rate == dst_rate:
        return pcm
    a = array.array("h")
    a.frombytes(pcm)
    n = len(a)
    out_n = int(n * dst_rate / src_rate)
    out = array.array("h", [0]) * out_n
    for i in range(out_n):
        pos = i * src_rate / dst_rate
        i0 = int(pos)
        i1 = i0 + 1 if i0 + 1 < n else n - 1
        frac = pos - i0
        out[i] = int(a[i0] * (1.0 - frac) + a[i1] * frac)
    return out.tobytes()


def normalize_wav(src_path, dst_path):
    """任意 WAV -> 48000 Hz / mono / S16_LE。"""
    w = wave.open(src_path, "rb")
    nch, sw, fr = w.getnchannels(), w.getsampwidth(), w.getframerate()
    raw = w.readframes(w.getnframes())
    w.close()

    if sw == 1:                                   # 8bit unsigned -> 16bit signed
        b = array.array("B")
        b.frombytes(raw)
        a = array.array("h", [(x - 128) << 8 for x in b])
        raw = a.tobytes()
        sw = 2
    elif sw != 2:
        raise ValueError("unsupported sample width: %d" % sw)

    if nch > 1:                                   # 取第 0 声道
        a = array.array("h")
        a.frombytes(raw)
        a = array.array("h", a[0::nch])
        raw = a.tobytes()

    pcm = _resample(raw, fr, RATE)
    out = wave.open(dst_path, "wb")
    out.setnchannels(1)
    out.setsampwidth(2)
    out.setframerate(RATE)
    out.writeframes(pcm)
    out.close()
    return dst_path


def _tone_wav(path, text, seconds=0.7):
    """无 TTS 时的占位提示音：两声 880Hz 短鸣，不是人声。"""
    n = int(RATE * seconds)
    buf = array.array("h", [0]) * n
    for i in range(n):
        env = min(1.0, i / 2000.0, (n - i) / 6000.0)
        gate = 1.0 if (i // int(RATE * 0.3)) % 2 == 0 else 0.0
        buf[i] = int(9000 * env * gate * math.sin(2 * math.pi * 880 * i / RATE))
    w = wave.open(path, "wb")
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
    w.writeframes(buf.tobytes()); w.close()
    return path


# ---------------- TTS 引擎 ----------------
EDGE_VOICE = "zh-CN-XiaoxiaoNeural"   # 晓晓：自然女声，也可换 zh-CN-YunxiNeural 男声


def _edge_tts(text, tmp_path):
    """微软在线神经语音 -> mp3 -> 48k/mono/S16_LE wav。需联网，失败抛异常由上层降级。"""
    import asyncio
    import edge_tts
    import imageio_ffmpeg

    mp3 = os.path.join(tempfile.gettempdir(), "_maix_edge_%d.mp3" % os.getpid())

    async def _synth():
        c = edge_tts.Communicate(text, EDGE_VOICE)
        await c.save(mp3)

    asyncio.run(_synth())
    if not os.path.exists(mp3) or os.path.getsize(mp3) < 100:
        raise RuntimeError("edge-tts produced empty mp3")
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    subprocess.run(
        [ff, "-y", "-loglevel", "error", "-i", mp3,
         "-ar", str(RATE), "-ac", "1", "-c:a", "pcm_s16le", tmp_path],
        check=True, timeout=60,
    )
    try:
        os.remove(mp3)
    except OSError:
        pass
    return True


def _sapi_com(text, tmp_path):
    import win32com.client
    v = win32com.client.Dispatch("SAPI.SpVoice")
    try:
        picked = None
        for voice in v.GetVoices():
            desc = voice.GetDescription()
            if any(k in desc for k in ("Chinese", "zh", "中文", "Huihui",
                                       "Yaoyao", "Kangkang", "Simplified")):
                picked = voice
                break
        if picked is not None:
            v.Voice = picked
    except Exception:
        pass
    st = win32com.client.Dispatch("SAPI.SpFileStream")
    st.Open(tmp_path, 3)                 # SSFMCreateForWrite
    v.AudioOutputStream = st
    v.Speak(text)
    st.Close()
    return True


def _sapi_ps(text, tmp_path):
    """备用通道：PowerShell -EncodedCommand（UTF-16LE，中文不乱码）。"""
    ps = (
        "Add-Type -AssemblyName System.Speech\n"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
        "foreach ($v in $s.GetInstalledVoices()) { "
        "if ($v.VoiceInfo.Culture.Name -like 'zh*') { $s.SelectVoice($v.VoiceInfo.Name); break } }\n"
        "$s.SetOutputToWaveFile('" + tmp_path.replace("'", "''") + "')\n"
        "$s.Speak('" + text.replace("'", "''") + "')\n"
        "$s.Dispose()\n"
    )
    enc = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive",
                    "-EncodedCommand", enc], check=True, timeout=60)
    return True


CACHE_DIR = os.path.join(HERE, "tts_cache")


def _cache_path(text, engine="auto"):
    """同一句话的 TTS 结果按文本 hash 缓存，命中即秒级返回，不再联网。"""
    key = hashlib.md5((engine + "|" + text).encode("utf-8")).hexdigest()
    return os.path.join(CACHE_DIR, key + ".wav")


def synth_to_wav(text, out_path, engine="auto"):
    """给 voice_ai_bridge 复用：一句中文 -> 48k/mono/S16_LE WAV。
    返回 (ok, engine_used)。任何失败都用 tone 兜底，保证文件一定存在。

    提速：先查磁盘缓存（相同文本直接复制），未命中才走联网合成并回填缓存。
    """
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    cp = _cache_path(text, engine)
    try:
        if os.path.isfile(cp) and os.path.getsize(cp) > 44:
            shutil.copyfile(cp, out_path)
            return True, "cache"
    except Exception:
        pass
    tmp = os.path.join(tempfile.gettempdir(), "_maix_tts_%d.wav" % os.getpid())
    for name, fn in (("edge", _edge_tts), ("sapi", _sapi_com), ("sapi_ps", _sapi_ps)):
        if engine not in ("auto", "edge", "sapi", name):
            continue
        try:
            fn(text, tmp)
            if os.path.exists(tmp) and os.path.getsize(tmp) > 44:
                normalize_wav(tmp, out_path)
                # 回填缓存，供下次命中
                try:
                    os.makedirs(CACHE_DIR, exist_ok=True)
                    shutil.copyfile(out_path, cp)
                except Exception:
                    pass
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                return True, name
        except Exception as e:
            print("[tts] %s unavailable: %s" % (name, str(e)[:100]))
    _tone_wav(out_path, text)
    return False, "tone"


def list_voices():
    try:
        import win32com.client
        v = win32com.client.Dispatch("SAPI.SpVoice")
        return [x.GetDescription() for x in v.GetVoices()]
    except Exception as e:
        return ["(无法列出: %s)" % e]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default="auto", choices=["auto", "edge", "sapi", "tone"])
    ap.add_argument("--out", default=OUT_DIR)
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    print("输出目录:", args.out)
    print("系统音色:", " | ".join(list_voices()))

    ok = 0
    for name, text in CLIPS.items():
        dst = os.path.join(args.out, name + ".wav")
        if args.engine == "tone":
            _tone_wav(dst, text)
            used = "tone"
        else:
            good, used = synth_to_wav(text, dst, engine=args.engine)
            ok += 1 if good else 0
        print("  %-12s %6.1f KB  [%s]  %s" %
              (name + ".wav", os.path.getsize(dst) / 1024.0, used, text))

    print("\n生成完毕：%d 条真人语音 / %d 条占位提示音" % (ok, len(CLIPS) - ok))
    print("烧录到板端：")
    print("  scp -r %s/* root@<CAM_IP>:/root/voice/   (或 MaixVision 文件管理直接拖)" % args.out)
    print("  板端目录应为 /root/voice/*.wav（共 %d 条：含开机播报 + 报警提示 + 语音问答 + 聊天开关反馈）" % len(CLIPS))
    if ok == 0:
        print("  [提示] 系统没有可用中文 TTS，当前是提示音；可 pip install edge-tts 后换在线神经语音。")


if __name__ == "__main__":
    main()
