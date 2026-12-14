# -*- coding: utf-8 -*-
"""
voice.py — MaixCAM-Pro 语音播报（B 方案：离线预置语音 + 服务端 AI 话术）

烧录位置 : /root/app/voice.py
语音素材 : /root/voice/*.wav   必须 48000 Hz / 单声道 / S16_LE（MaixPy 只测过这套参数）
AI 服务  : http://<PC_IP>:8803  → server/voice_ai_bridge.py（独立进程，不碰 8800）

设计要点
  1. 播报全部丢进后台线程串行执行，绝不阻塞 main.py 的双 YOLO 主循环；
     （MaixPy 的 audio.Player.play() 默认会阻塞到写完音频数据）
  2. 主路径 audio.Player(wav_path) 自动识别采样率/格式；若板端支持 block=False，
     退路是官方 StreamPlayer 思路的 PCM 分片写入 + get_remaining_frames() 检查；
     任何一步异常都降级成"只打日志"，保证没有喇叭/驱动时检测链路照常跑；
  3. 与迪文屏 0x1006 静音 / 0x1100 消音 / 0x1101 确认 / 0x1102 呼叫 联动；
  4. 同类播报 30 秒冷却，与服务端 ALARM_REPEAT_SEC = 30 对齐；
  5. AI 轮询是独立线程：GET /api/voice/pending → 下载 WAV → 播放。
     AI 服务不在线时完全静默，离线预置播报不受影响（断网也能演示）。

PC 上可直接 `python voice.py` 跑自检（无 maix 模块时走模拟模式）。
"""
import os
import time
import threading

try:
    from queue import Queue, Empty
except ImportError:                      # 个别精简运行时
    from Queue import Queue, Empty

try:
    from maix import audio, app
    _HAS_MAIX = True
except Exception:
    _HAS_MAIX = False

try:
    import urequests as _http           # MaixPy 常见
except ImportError:
    try:
        import requests as _http
    except ImportError:
        _http = None


# ---------------- 配置 ----------------
VOICE_DIR = "/root/voice"

# 状态 / 报警类型 -> 预置音频（文件名不含扩展名）
CLIP_FALL = "fall"          # "检测到跌倒，请先不要起身，已通知护理人员"
CLIP_SMOKE = "smoke"        # "烟雾浓度异常，请注意安全"
CLIP_TEMP = "temp"          # "室内温度异常，请注意"
CLIP_LYING = "lying"        # "已进入休息状态"（默认不播，避免打扰睡眠）
CLIP_RECOVERED = "recovered"  # "状态已恢复正常"
CLIP_ACKED = "acked"        # "已确认，报警解除"
CLIP_CALLING = "calling"    # "正在呼叫家属"
CLIP_LISTENING = "listening"          # C 方案：请说出您的需求
CLIP_THINKING = "thinking"            # C 方案：正在为您处理
CLIP_NOT_UNDERSTOOD = "not_understood"  # C 方案：没有听清，请再说一次
# 开机 / AI 聊天开关反馈（文案用「智能聊天」避免 SAPI 把 AI 念成字母）
CLIP_BOOT = "boot"                    # 系统已启动，开始监护
CLIP_CHAT_ON = "chat_on"              # 智能聊天已开启
CLIP_CHAT_OFF = "chat_off"            # 智能聊天已关闭

VOICE_REPEAT_SEC = 30       # 同类播报冷却，与 community_server.ALARM_REPEAT_SEC 对齐
AI_POLL_SEC = 3             # AI 话术轮询间隔
AI_WAV = VOICE_DIR + "/ai_last.wav"

STATUS_NORMAL = 0
STATUS_LYING = 1
STATUS_ALARM = 2
STATUS_EMPTY = 3

ALERT_NONE = 0
ALERT_FALL = 1
ALERT_SMOKE = 2
ALERT_TEMP = 3

_CLIP_BY_ALERT = {ALERT_FALL: CLIP_FALL, ALERT_SMOKE: CLIP_SMOKE, ALERT_TEMP: CLIP_TEMP}


def _sleep_ms(ms):
    try:
        time.sleep_ms(ms)               # MaixPy
    except AttributeError:
        time.sleep(ms / 1000.0)


def _wav_pcm(data):
    """极简 WAV 解析：返回 (pcm_bytes, sample_rate, channels, bits)。
    MicroPython 没有 wave 模块，这里手写 chunk 扫描。"""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return data, 48000, 1, 16
    rate, ch, bits = 48000, 1, 16
    pos = 12
    while pos + 8 <= len(data):
        cid = data[pos:pos + 4]
        try:
            size = int.from_bytes(data[pos + 4:pos + 8], "little")
        except Exception:
            break
        body = pos + 8
        if cid == b"fmt " and size >= 16:
            ch = int.from_bytes(data[body + 2:body + 4], "little") or 1
            rate = int.from_bytes(data[body + 4:body + 8], "little") or 48000
            bits = int.from_bytes(data[body + 14:body + 16], "little") or 16
        elif cid == b"data":
            return data[body:body + size], rate, ch, bits
        pos = body + size + (size & 1)
    return b"", rate, ch, bits


class VoiceAnnouncer(object):
    """板端播报器：后台串行播放 + 静音 + 冷却 + AI 轮询。"""

    def __init__(self, voice_dir=VOICE_DIR, ai_base="", device_id="room1",
                 enabled=True, ai_enabled=False, volume=80,
                 repeat_sec=VOICE_REPEAT_SEC, on_lying=False,
                 ai_wav_path=AI_WAV):
        self.dir = voice_dir
        self.ai_base = (ai_base or "").rstrip("/")
        self.device_id = device_id
        self.ai_wav = ai_wav_path or AI_WAV
        self.enabled = bool(enabled)
        self.ai_enabled = bool(ai_enabled and ai_base and _http is not None)
        self.volume = volume
        self.repeat_sec = repeat_sec
        self.on_lying = on_lying

        self._q = Queue()
        self._alive = False
        self._muted = False
        self._last = {}                 # key -> ts，冷却表
        self._lock = threading.Lock()
        self._last_state = STATUS_NORMAL
        self._worker = None
        self._poller = None
        self.stats = {"played": 0, "skipped": 0, "ai_items": 0, "errors": 0,
                      "last_clip": "", "last_text": ""}

    # ---------- 生命周期 ----------
    def start(self):
        if self._alive:
            return
        self._alive = True
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()
        if self.ai_enabled:
            self._poller = threading.Thread(target=self._ai_loop, daemon=True)
            self._poller.start()
        print("[voice] start: maix=%s ai=%s dir=%s" %
              (_HAS_MAIX, self.ai_enabled, self.dir))

    def stop(self):
        self._alive = False
        try:
            self._q.put_nowait(None)
        except Exception:
            pass

    # ---------- 对外触发 ----------
    def set_muted(self, muted):
        """挂 0x1100 消音键；ACK(0x1101) 时解除。"""
        self._muted = bool(muted)
        print("[voice] muted =", self._muted)

    def say(self, clip, key=None, text="", wav_path=None):
        """请求播报；key 相同且在冷却期内直接丢弃。"""
        if not self.enabled or self._muted or not self._alive:
            self.stats["skipped"] += 1
            return False
        key = key or clip
        now = time.time()
        with self._lock:
            last = self._last.get(key, 0)
            if now - last < self.repeat_sec:
                self.stats["skipped"] += 1
                return False
            self._last[key] = now
        self._q.put({"clip": clip, "text": text, "path": wav_path})
        return True

    def on_state(self, state, alert_type=ALERT_NONE, conf=0.0):
        """状态机切换时调用（main.py 的 if changed: 分支）。"""
        if state == STATUS_ALARM:
            clip = _CLIP_BY_ALERT.get(alert_type, CLIP_FALL)
            self.say(clip, key="alarm_%d" % alert_type)
        elif state == STATUS_LYING:
            if self.on_lying:
                self.say(CLIP_LYING, key="lying")
        elif state == STATUS_NORMAL and self._last_state == STATUS_ALARM:
            self.say(CLIP_RECOVERED, key="recovered")
        self._last_state = state

    def on_ack(self):
        self.set_muted(False)
        self.say(CLIP_ACKED, key="acked")

    def on_call(self):
        self.say(CLIP_CALLING, key="calling")

    def _say_now(self, clip, text=""):
        """即时反馈播报：绕过冷却（开关反馈必须立即响），但仍尊重静音/总开关。
        只用于开机与 AI 聊天开关这类一次性反馈，报警播报仍走 say() 的冷却。"""
        if not self.enabled or self._muted or not self._alive:
            self.stats["skipped"] += 1
            return False
        self._q.put({"clip": clip, "text": text, "path": None})
        return True

    def on_boot(self):
        """开机播报：系统已启动，开始监护。"""
        return self._say_now(CLIP_BOOT, text="系统已启动，开始监护")

    def on_chat_switch(self, enabled):
        """AI 聊天开关反馈：开启播「智能聊天已开启」，关闭播「智能聊天已关闭」。"""
        clip = CLIP_CHAT_ON if enabled else CLIP_CHAT_OFF
        text = "智能聊天已开启，请说出您的需求" if enabled else "智能聊天已关闭"
        return self._say_now(clip, text=text)

    def status(self):
        return dict(self.stats, muted=self._muted, alive=self._alive,
                    ai_enabled=self.ai_enabled, queue=self._q.qsize())

    # ---------- 播放线程 ----------
    def _run(self):
        while self._alive:
            try:
                item = self._q.get(timeout=0.5)
            except Empty:
                continue
            if item is None:
                break
            try:
                self._play_one(item)
                self.stats["played"] += 1
                self.stats["last_clip"] = item.get("clip") or ""
                self.stats["last_text"] = item.get("text") or ""
            except Exception as e:
                self.stats["errors"] += 1
                print("[voice] play fail:", e)

    def _play_one(self, item):
        path = item.get("path") or (self.dir + "/" + item.get("clip", "") + ".wav")
        label = item.get("text") or item.get("clip") or path
        if not _HAS_MAIX:
            print("[voice] (PC 模拟) would play:", path, "|", label)
            _sleep_ms(200)
            return
        if not os.path.exists(path):
            # 抛异常让 _run 计入 errors 并醒目打印，避免"统计显示已播、实际没出声"的假象
            raise IOError("wav missing (烧录 /root/voice/*.wav 13 条?): %s | %s" %
                          (path, label))

        # 主路径：Player 直接吃 WAV 文件，自动识别采样率/格式；
        # 因为整段在后台线程里，play() 的阻塞不会拖慢主循环。
        try:
            p = audio.Player(path)
            p.volume(self.volume)
            p.play()
            self._wait_done(p, os.path.getsize(path))
            print("[voice] played:", label)
            return
        except Exception as e:
            print("[voice] Player(file) unavailable, fallback PCM:", e)

        # 退路：block=False 非阻塞流式写 PCM（官方 StreamPlayer 思路）
        try:
            with open(path, "rb") as f:
                pcm, rate, ch, bits = _wav_pcm(f.read())
            p = audio.Player(sample_rate=rate, format=audio.Format.FMT_S16_LE,
                             channel=ch, block=False)
            p.volume(self.volume)
            try:
                period = p.frame_size() * p.period_size()
            except Exception:
                period = 4096
            off = 0
            while off < len(pcm) and self._alive:
                chunk = pcm[off:off + period]
                self._wait_idle(p, len(chunk))
                p.play(chunk)
                off += len(chunk)
            print("[voice] played(stream):", label)
        except Exception as e:
            self.stats["errors"] += 1
            print("[voice] stream fallback fail:", e)

    def _wait_done(self, p, file_size):
        """play() 只保证数据写完，不保证播完；等缓冲区排空或按文件长度兜底。"""
        try:
            total = p.period_count() * p.period_size()
            for _ in range(600):        # 最多等 ~6s
                if p.get_remaining_frames() >= total:
                    return
                _sleep_ms(10)
            return
        except Exception:
            _sleep_ms(min(6000, int(file_size / 96.0)))   # 48k*2B = 96000 B/s

    def _wait_idle(self, p, nbytes):
        try:
            need = nbytes / p.frame_size()
            for _ in range(300):
                if p.get_remaining_frames() >= need:
                    return
                _sleep_ms(10)
        except Exception:
            _sleep_ms(10)

    # ---------- AI 话术轮询 ----------
    def _ai_loop(self):
        url = self.ai_base + "/api/voice/pending?device_id=" + self.device_id
        print("[voice] ai poll:", url)
        fails = 0
        while self._alive:
            try:
                items = self._http_json(url)
                fails = 0
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    self.stats["ai_items"] += 1
                    text = str(it.get("text") or "")
                    wav_url = it.get("url") or ""
                    local = self._download(wav_url, self.ai_wav) if wav_url else None
                    # 有 WAV 播 AI 原声；TTS 不可用时退回对应预置音频
                    clip = it.get("clip") or ""
                    self._q.put({"clip": clip, "text": text, "path": local})
                    print("[voice] AI:", text)
            except Exception as e:
                # 8803 不在线是常态（离线档照样能演示），退避并不刷屏
                fails += 1
                if fails == 1 or fails % 10 == 0:
                    print("[voice] ai offline(%d): %s" % (fails, e))
            wait_sec = AI_POLL_SEC if fails == 0 else min(15, AI_POLL_SEC + fails)
            for _ in range(int(wait_sec * 10)):
                if not self._alive:
                    break
                _sleep_ms(100)

    def _http_json(self, url):
        try:
            r = _http.get(url, timeout=3)
        except TypeError:
            r = _http.get(url)                   # urequests 不支持 timeout
        try:
            data = r.json()
        finally:
            try:
                r.close()
            except Exception:
                pass
        if isinstance(data, dict):
            return data.get("items") or data.get("commands") or []
        return data or []

    def _download(self, url, save_path):
        full = url if url.startswith("http") else (self.ai_base + url)
        try:
            r = _http.get(full, timeout=8)
        except TypeError:
            r = _http.get(full)
        try:
            body = r.content
        finally:
            try:
                r.close()
            except Exception:
                pass
        if not body or body[:4] != b"RIFF":
            return None
        try:
            os.makedirs(os.path.dirname(save_path) or self.dir, exist_ok=True)
        except Exception:
            pass
        with open(save_path, "wb") as f:
            f.write(body)
        return save_path


# ======================= PC 自检 =======================
def run_selftest():
    print("== voice 播报自检（PC 模拟，无 maix） ==")
    v = VoiceAnnouncer(voice_dir="./voice_assets", enabled=True, ai_enabled=False,
                       repeat_sec=2)
    v.start()
    v.on_state(STATUS_ALARM, ALERT_FALL)      # 跌倒 -> fall.wav
    v.on_state(STATUS_ALARM, ALERT_FALL)      # 冷却内 -> 跳过
    v.on_state(STATUS_NORMAL)                 # 恢复 -> recovered.wav
    v.say("custom", text="这是一句 AI 生成的话术")
    v.on_boot()                               # 开机播报
    v.on_chat_switch(True)                    # 聊天开
    v.on_chat_switch(False)                   # 聊天关
    time.sleep(1.6)
    print("stats:", v.status())
    v.stop()
    ok = (v.stats["played"] >= 5 and v.stats["skipped"] >= 1
          and v.stats["last_clip"] == CLIP_CHAT_OFF)
    print("== %s ==" % ("全部通过" if ok else "存在失败"))
    return ok


if __name__ == "__main__":
    run_selftest()
