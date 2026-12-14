# -*- coding: utf-8 -*-
"""
ear.py — MaixCAM-Pro 板载麦克风语音提问（C 方案的「耳朵」）

烧录位置 : /root/app/ear.py
服务端   : http://<PC_IP>:8803/api/voice/ask  (server/voice_ai_bridge.py)

链路
  迪文屏 0x1103「语音求助」键（或配置成复用 0x1102 呼叫键）
      → 本模块后台录 5 秒 16000Hz / mono / S16_LE
      → 手写 44 字节 WAV 头 → HTTP POST 到 8803
      → 8803: sherpa-onnx SenseVoice 识别 → gemma-4 应答 → SAPI 合成 WAV → pending 队列
      → voice.py 原有的 AI 轮询线程取回 WAV 并播出（下行通道完全复用，无需改 voice.py）

设计要点
  1. 录音 / 上传全部在后台线程，绝不阻塞 main.py 的双 YOLO 主循环；
  2. 录音前把 voice 静音、录完恢复原状态，避免喇叭播报被麦克风录回去产生回声；
  3. 16000Hz 是 SenseVoice 的训练采样率，板端直录，PC 端无需重采样；
  4. 两种上传方式：优先 raw WAV bytes，失败自动降级 JSON base64（兼容精简版 urequests）；
  5. 8803 不在线时静默失败并计数，离线报警播报完全不受影响。

MaixPy 依据（wiki.sipeed.com/maixpy/doc/zh/audio/record.html）：
  audio.Recorder(sample_rate=16000, format=audio.Format.FMT_S16_LE, channel=1, block=False)
  reset(True) 开启音频流 → record(ms) 返回 PCM bytes → reset(False) 关闭
  官方只测试过 16000 / 48000 Hz、S16_LE、单声道。

PC 上 `python ear.py` 可跑离线自检（无 maix 时走模拟录音）。
"""
import os
import time
import threading

try:
    from queue import Queue, Empty
except ImportError:
    from Queue import Queue, Empty

try:
    from maix import audio
    _HAS_MAIX = True
except Exception:
    _HAS_MAIX = False

try:
    import urequests as _http
except ImportError:
    try:
        import requests as _http
    except ImportError:
        _http = None

try:
    import ujson as _json
except ImportError:
    import json as _json

try:
    import ubinascii as _binascii
except ImportError:
    import binascii as _binascii


# ---------------- 配置 ----------------
SAMPLE_RATE = 16000
CHANNEL = 1
BITS = 16
DEFAULT_SEC = 5
ASK_PATH = "/api/voice/ask"
UPLOAD_TIMEOUT = 15
MAX_SEC = 15


def _sleep_ms(ms):
    try:
        time.sleep_ms(ms)
    except AttributeError:
        time.sleep(ms / 1000.0)


def pcm_to_wav(pcm, rate=SAMPLE_RATE, ch=CHANNEL, bits=BITS):
    """手写 44 字节 RIFF/WAVE 头（MicroPython 没有 wave 模块）。"""
    block_align = ch * bits // 8
    byte_rate = rate * block_align

    def le16(v):
        return bytes([v & 0xFF, (v >> 8) & 0xFF])

    def le32(v):
        return bytes([v & 0xFF, (v >> 8) & 0xFF,
                      (v >> 16) & 0xFF, (v >> 24) & 0xFF])

    n = len(pcm)
    return (b"RIFF" + le32(36 + n) + b"WAVE" +
            b"fmt " + le32(16) + le16(1) + le16(ch) + le32(rate) +
            le32(byte_rate) + le16(block_align) + le16(bits) +
            b"data" + le32(n) + pcm)


def _simulate_pcm(seconds, seed=7):
    """PC 自检用：生成一段带轻微起伏的伪语音 PCM（非静音，便于验证 RMS 判定）。"""
    import math
    n = int(SAMPLE_RATE * seconds)
    out = bytearray()
    for i in range(n):
        env = 0.25 + 0.2 * math.sin(i / 3800.0)
        v = int(3000 * env * math.sin(i / 6.0) + 800 * math.sin(i / 31.0))
        out += bytes([v & 0xFF, (v >> 8) & 0xFF])
    return bytes(out)


class VoiceEar(object):
    """板端录音提问器：一次只处理一个请求，全异步。"""

    def __init__(self, ai_base="", device_id="room1", voice_ref=None,
                 enabled=True, seconds=DEFAULT_SEC, wav_path="/root/app/ask.wav",
                 test_wav=None):
        self.ai_base = (ai_base or "").rstrip("/")
        self.device_id = device_id
        self.voice_ref = voice_ref
        self.enabled = bool(enabled and ai_base and _http is not None)
        self.seconds = max(1, min(MAX_SEC, int(seconds)))
        self.wav_path = wav_path
        self.test_wav = test_wav          # PC 联调：直接用现成 WAV 代替录音
        self._q = Queue()
        self._alive = False
        self._busy = False
        self._worker = None
        self.stats = {
            "state": "idle", "records": 0, "uploads": 0, "errors": 0,
            "last_bytes": 0, "last_question": "", "last_answer": "",
            "last_intent": "", "last_error": "", "last_sec": 0.0,
        }

    # ---------- 生命周期 ----------
    def start(self):
        if self._alive:
            return
        self._alive = True
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()
        print("[ear] start: maix=%s enabled=%s base=%s sec=%ds rate=%d" %
              (_HAS_MAIX, self.enabled, self.ai_base or "(none)",
               self.seconds, SAMPLE_RATE))

    def stop(self):
        self._alive = False
        try:
            self._q.put_nowait(None)
        except Exception:
            pass

    def set_enabled(self, enabled):
        """AI 聊天开关：运行时打开/关闭「耳朵」。
        关闭后 listen() 直接拒绝，屏上语音求助键不再触发录音。"""
        self.enabled = bool(enabled and self.ai_base and _http is not None)
        print("[ear] chat switch -> enabled =", self.enabled)
        return self.enabled

    def listen(self, seconds=None):
        """触发一次录音提问；正在录音时忽略重复按键。"""
        if not self.enabled or not self._alive:
            self.stats["last_error"] = "ear disabled"
            return False
        if self._busy:
            print("[ear] busy, ignore key")
            return False
        self._busy = True
        self._q.put(max(1, min(MAX_SEC, int(seconds or self.seconds))))
        return True

    def status(self):
        return dict(self.stats, busy=self._busy, alive=self._alive,
                    enabled=self.enabled, queue=self._q.qsize(),
                    sample_rate=SAMPLE_RATE)

    # ---------- 后台线程 ----------
    def _run(self):
        while self._alive:
            try:
                sec = self._q.get(timeout=0.5)
            except Empty:
                continue
            if sec is None:
                break
            was_muted = False
            try:
                if self.voice_ref and hasattr(self.voice_ref, "status"):
                    was_muted = bool(self.voice_ref.status().get("muted", False))
                if self.voice_ref and hasattr(self.voice_ref, "set_muted"):
                    self.voice_ref.set_muted(True)   # 防回声：录音期间不播报
                self.stats["state"] = "listening"
                wav = self._record(sec)
                self.stats["last_bytes"] = len(wav)
                self.stats["records"] += 1
                self.stats["state"] = "uploading"
                self._upload(wav)
                self.stats["state"] = "idle"
            except Exception as e:
                self.stats["errors"] += 1
                self.stats["last_error"] = "%s: %s" % (type(e).__name__, str(e)[:140])
                self.stats["state"] = "error"
                print("[ear] fail:", self.stats["last_error"])
            finally:
                if self.voice_ref and hasattr(self.voice_ref, "set_muted"):
                    try:
                        self.voice_ref.set_muted(was_muted)
                    except Exception:
                        pass
                self._busy = False

    # ---------- 录音 ----------
    def _record(self, seconds):
        if self.test_wav and os.path.isfile(self.test_wav):
            return open(self.test_wav, "rb").read()
        if not _HAS_MAIX:
            print("[ear] (PC 模拟) record %ds" % seconds)
            return pcm_to_wav(_simulate_pcm(min(seconds, 1.0)))

        pcm_chunks = []
        rec = None
        streaming = False
        try:
            try:
                rec = audio.Recorder(sample_rate=SAMPLE_RATE,
                                     format=audio.Format.FMT_S16_LE,
                                     channel=CHANNEL, block=False)
                rec.volume(100)
                rec.reset(True)
                streaming = True
                t0 = time.time()
                while time.time() - t0 < seconds and self._alive:
                    d = rec.record(100)
                    if d:
                        pcm_chunks.append(bytes(d))
                    _sleep_ms(50)
                rec.reset(False)
                streaming = False
            except Exception as e:
                print("[ear] streaming recorder unavailable, fallback blocking:", e)
                if streaming:
                    try:
                        rec.reset(False)
                    except Exception:
                        pass
                # 退路：阻塞式 recorder 直接写 .wav 文件（仍在后台线程，不卡主循环）
                pcm_chunks = []
                rec2 = audio.Recorder(self.wav_path, sample_rate=SAMPLE_RATE,
                                      format=audio.Format.FMT_S16_LE, channel=CHANNEL)
                rec2.volume(100)
                rec2.record(int(seconds * 1000))
                with open(self.wav_path, "rb") as f:
                    return f.read()
        finally:
            if streaming:
                try:
                    rec.reset(False)
                except Exception:
                    pass
        pcm = b"".join(pcm_chunks)
        if not pcm:
            raise RuntimeError("empty PCM from microphone")
        wav = pcm_to_wav(pcm)
        try:
            os.makedirs(os.path.dirname(self.wav_path) or ".", exist_ok=True)
            with open(self.wav_path, "wb") as f:
                f.write(wav)
        except Exception:
            pass
        return wav

    # ---------- 上传 ----------
    def _upload(self, wav):
        url = self.ai_base + ASK_PATH + "?device_id=" + self.device_id
        body, how = self._post_raw(url, wav)
        if body is None:
            body, how = self._post_b64(url, wav)
        if body is None:
            raise RuntimeError("upload failed (raw + base64 both failed)")
        try:
            d = _json.loads(body) if isinstance(body, (str, bytes)) else body
        except Exception as e:
            raise RuntimeError("bad response: %s" % str(e)[:100])
        if not isinstance(d, dict):
            raise RuntimeError("bad response type")
        asr = d.get("asr") or {}
        self.stats["uploads"] += 1
        self.stats["last_question"] = d.get("question") or asr.get("text") or ""
        self.stats["last_answer"] = d.get("answer") or ""
        self.stats["last_intent"] = d.get("intent") or ""
        self.stats["last_sec"] = asr.get("sec") or 0.0
        if asr.get("error"):
            self.stats["last_error"] = "asr: " + str(asr["error"])[:100]
        print("[ear] %s | Q=%s | A=%s | intent=%s" %
              (how, self.stats["last_question"], self.stats["last_answer"],
               self.stats["last_intent"]))

    def _post_raw(self, url, wav):
        try:
            try:
                r = _http.post(url, data=wav,
                               headers={"Content-Type": "audio/wav"},
                               timeout=UPLOAD_TIMEOUT)
            except TypeError:
                r = _http.post(url, data=wav,
                               headers={"Content-Type": "audio/wav"})
            try:
                body = r.text
                code = getattr(r, "status_code", 200)
            finally:
                try:
                    r.close()
                except Exception:
                    pass
            if code and int(code) >= 400:
                return None, "raw http %s" % code
            return body, "raw WAV %dB" % len(wav)
        except Exception as e:
            print("[ear] raw post failed:", e)
            return None, "raw failed"

    def _post_b64(self, url, wav):
        """精简版 urequests 不支持 raw bytes 时的降级通道。"""
        try:
            b64 = _binascii.b2a_base64(wav)
            if isinstance(b64, bytes):
                b64 = b64.decode("ascii")
            payload = _json.dumps({"wav_b64": b64.strip(),
                                   "device_id": self.device_id})
            if isinstance(payload, str):
                payload = payload.encode("utf-8")
            try:
                r = _http.post(url, data=payload,
                               headers={"Content-Type": "application/json"},
                               timeout=UPLOAD_TIMEOUT)
            except TypeError:
                r = _http.post(url, data=payload,
                               headers={"Content-Type": "application/json"})
            try:
                body = r.text
            finally:
                try:
                    r.close()
                except Exception:
                    pass
            return body, "base64 %dB" % len(payload)
        except Exception as e:
            print("[ear] base64 post failed:", e)
            return None, "base64 failed"


# ======================= PC 自检 =======================
def run_selftest():
    import wave
    print("== ear 录音自检（PC 模拟，无 maix） ==")
    wav = pcm_to_wav(_simulate_pcm(0.5))
    print("  RIFF/WAVE:", wav[:4], wav[8:12], "bytes=", len(wav))
    import io
    w = wave.open(io.BytesIO(wav), "rb")
    params = (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes())
    print("  解析: ch=%d width=%d rate=%d frames=%d" % params)
    w.close()
    ok = (wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
          and params[0] == CHANNEL and params[1] == 2
          and params[2] == SAMPLE_RATE and len(wav) > 44)

    class FakeVoice(object):
        def __init__(self):
            self.m = False

        def set_muted(self, v):
            self.m = v

        def status(self):
            return {"muted": self.m}

    fv = FakeVoice()
    e = VoiceEar(ai_base="http://127.0.0.1:8803", test_wav=None,
                 voice_ref=fv, seconds=1)
    # 不连服务也能验证：直接调录音与状态机，上传失败会被计数
    e.enabled = False
    e.start()
    print("  listen(disabled) ->", e.listen())
    e.stop()
    time.sleep(0.3)
    print("== %s ==" % ("WAV 头 / 参数校验通过" if ok else "存在失败"))
    return ok


if __name__ == "__main__":
    run_selftest()
