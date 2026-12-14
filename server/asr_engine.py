# -*- coding: utf-8 -*-
"""
asr_engine.py — 中文语音识别（PC 侧，8803 的「耳朵」）

引擎：sherpa-onnx 2.x + SenseVoiceSmall int8（中/英/日/韩/粤，中文效果最好）
模型：server/asr_model/model.int8.onnx (228MB) + tokens.txt
来源：hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17

为什么放在 PC 而不是板端：
  MaixCAM-Pro 是 256MB DDR3，官方 SenseVoice 板端模型明确要求 MaixCAM2(1GB)；
  所以音频由板载麦克风采集后经 HTTP 送到 8803 识别（Sipeed 官方也是这个思路）。

输入：任意 WAV bytes（8k/16k/44.1k/48k、mono/stereo、8/16/32bit）
      → 自动降为 16kHz / mono / float32（SenseVoice 的训练采样率）
输出：清洗后的中文文本 + 静音/过短判定

板端直接录 16000Hz 是最优路径，此时无需重采样，识别最准。

自检：python asr_engine.py   （会用 asr_model/zh.wav 跑一次识别）
"""
import io
import os
import re
import threading
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_DIR = os.path.join(HERE, "asr_model")
MODEL_PATH = os.path.join(MODEL_DIR, "model.int8.onnx")
TOKENS_PATH = os.path.join(MODEL_DIR, "tokens.txt")
TEST_WAV = os.path.join(MODEL_DIR, "zh.wav")
TARGET_RATE = 16000
SILENCE_RMS = 0.003          # 低于此值判定为静音，不送 ASR（防止空录音产生幻觉文本）
MIN_SEC = 0.20

_recognizer = None
_lock = threading.Lock()
_state = {
    "available": False,
    "engine": "",
    "model": "",
    "model_mb": 0,
    "calls": 0,
    "last_text": "",
    "last_sec": 0.0,
    "last_rms": 0.0,
    "last_error": "",
}


def _decode_wav(data):
    """任意 WAV -> 16kHz mono float32。纯 numpy，无需 ffmpeg / librosa。"""
    w = wave.open(io.BytesIO(data), "rb")
    nch, sw, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
    raw = w.readframes(w.getnframes())
    w.close()
    if sw == 2:
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 1:
        x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sw == 4:
        x = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError("unsupported sample width: %d" % sw)
    if nch > 1:
        x = x[:len(x) // nch * nch].reshape(-1, nch).mean(axis=1)
    if rate != TARGET_RATE and len(x) > 0:
        # 降采样前做一次轻量移动平均低通，抑制混叠（无需 scipy）
        k = max(1, int(round(rate / float(TARGET_RATE))) * 2 + 1)
        if k > 1:
            x = np.convolve(x, np.ones(k, dtype=np.float32) / k, mode="same")
        n_out = max(1, int(len(x) * TARGET_RATE / float(rate)))
        x = np.interp(
            np.linspace(0.0, len(x) - 1.0, n_out),
            np.arange(len(x)), x).astype(np.float32)
    return np.ascontiguousarray(x, dtype=np.float32), rate


def _clean(text):
    """去掉 SenseVoice 的 <|zh|> / <|NEUTRAL|> / <|woitn|> 等标签与空白。"""
    text = re.sub(r"<\|[^|]*\|>", "", str(text or ""))
    text = re.sub(r"[\s\u3000]+", "", text)
    return text.strip("，。,.!！?？、；;:：\"'“”‘’")


def load(force=False):
    """惰性加载；首次约 1~3 秒（228MB ONNX 进内存），建议在服务启动时 warmup()。"""
    global _recognizer
    with _lock:
        if _recognizer is not None and not force:
            return True
        if not os.path.isfile(MODEL_PATH) or not os.path.isfile(TOKENS_PATH):
            _state["last_error"] = "ASR 模型未就绪：缺少 %s / %s" % (
                os.path.basename(MODEL_PATH), os.path.basename(TOKENS_PATH))
            return False
        try:
            import sherpa_onnx
            # 不同 sherpa-onnx 版本签名略有差异，逐级降级
            try:
                rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                    model=MODEL_PATH, tokens=TOKENS_PATH, num_threads=2,
                    use_itn=True, language="zh", debug=False)
            except TypeError:
                try:
                    rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                        model=MODEL_PATH, tokens=TOKENS_PATH,
                        num_threads=2, use_itn=True)
                except TypeError:
                    rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                        model=MODEL_PATH, tokens=TOKENS_PATH, num_threads=2)
            _recognizer = rec
            _state["available"] = True
            _state["engine"] = "sherpa-onnx / SenseVoiceSmall int8"
            _state["model"] = os.path.basename(MODEL_PATH)
            _state["model_mb"] = round(os.path.getsize(MODEL_PATH) / 1048576.0, 1)
            _state["last_error"] = ""
            print("[asr] loaded:", _state["engine"], _state["model_mb"], "MB")
            return True
        except Exception as e:
            _state["available"] = False
            _state["last_error"] = "load: %s: %s" % (type(e).__name__, str(e)[:160])
            print("[asr] load failed:", _state["last_error"])
            return False


def warmup():
    """后台线程调用，避免第一个 HTTP 请求卡在模型加载上。"""
    try:
        load()
    except Exception as e:
        _state["last_error"] = "warmup: %s" % str(e)[:160]


def status():
    d = dict(_state)
    d["model_ready"] = os.path.isfile(MODEL_PATH) and os.path.isfile(TOKENS_PATH)
    return d


def recognize(wav_bytes):
    """识别一段 WAV，返回 dict：ok / text / sec / rms / engine / error。"""
    if not wav_bytes:
        return {"ok": False, "text": "", "error": "空音频"}
    if not load():
        return {"ok": False, "text": "", "error": _state["last_error"] or "ASR 不可用"}
    try:
        x, src_rate = _decode_wav(wav_bytes)
    except Exception as e:
        _state["last_error"] = "decode: %s" % str(e)[:160]
        return {"ok": False, "text": "", "error": _state["last_error"]}
    sec = len(x) / float(TARGET_RATE)
    rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
    _state["last_sec"] = round(sec, 2)
    _state["last_rms"] = round(rms, 5)
    if sec < MIN_SEC:
        return {"ok": False, "text": "", "sec": sec, "rms": rms,
                "error": "音频过短(%.2fs)" % sec}
    if rms < SILENCE_RMS:
        return {"ok": False, "text": "", "sec": sec, "rms": rms,
                "error": "未检测到语音（静音）"}
    try:
        with _lock:
            stream = _recognizer.create_stream()
        stream.accept_waveform(TARGET_RATE, x)
        try:
            _recognizer.decode_stream(stream)
        except AttributeError:
            _recognizer.decode_streams([stream])
        text = _clean(stream.result.text)
        _state["calls"] += 1
        _state["last_text"] = text
        _state["last_error"] = ""
        return {"ok": bool(text), "text": text, "sec": round(sec, 2),
                "rms": round(rms, 5), "src_rate": src_rate,
                "engine": _state["engine"],
                "error": "" if text else "识别结果为空"}
    except Exception as e:
        _state["last_error"] = "infer: %s: %s" % (type(e).__name__, str(e)[:160])
        return {"ok": False, "text": "", "sec": sec, "rms": rms,
                "error": _state["last_error"]}


def selftest():
    print("== asr_engine 自检 ==")
    print("  模型目录:", MODEL_DIR)
    print("  model.int8.onnx:", os.path.isfile(MODEL_PATH),
          os.path.getsize(MODEL_PATH) if os.path.isfile(MODEL_PATH) else 0)
    print("  tokens.txt     :", os.path.isfile(TOKENS_PATH))
    if not os.path.isfile(TEST_WAV):
        print("  测试音频缺失（zh.wav），只验证加载")
        print("  load():", load())
        print(json_like(status()))
        return _state["available"]
    data = open(TEST_WAV, "rb").read()
    r = recognize(data)
    print("  识别结果:", r)
    print("  状态     :", json_like(status()))
    return bool(r.get("ok") and r.get("text"))


def json_like(d):
    import json
    return json.dumps(d, ensure_ascii=False)


if __name__ == "__main__":
    ok = selftest()
    print("== %s ==" % ("通过" if ok else "未通过（检查模型是否已下载完成）"))
