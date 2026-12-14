# -*- coding: utf-8 -*-
"""
voice_ai_bridge.py — 8803 AI 语音桥接服务（B 方案的「脑子」）

完全独立于正在运行的 8800：不修改、不重启 community_server.py，只读它的 /api/events。

链路 A（B 方案 · 报警播报）
  8800 /api/events (只读轮询)
      → gemma-4 生成一句中文安抚话术（不通则降级本地 Ollama，再降级模板）
      → Windows SAPI 合成 48kHz/mono/S16_LE WAV
      → 8803 提供 /api/voice/pending 与 /voice/*.wav
      → MaixCAM voice.py 轮询 → 下载 WAV → 板载 1W 喇叭播报

链路 B（C 方案 · 语音问答「耳朵」）
  MaixCAM ear.py 板载麦克风录 16kHz WAV → POST /api/voice/ask
      → asr_engine (sherpa-onnx + SenseVoiceSmall int8) 识别中文
      → 规则层判意图(紧急/呼叫/闲聊) → gemma-4 生成一句应答
      → 同一套 SAPI 合成 WAV → 同一个 pending 队列 → 同一条板端轮询下行
  即"耳朵"完全复用"嗓子"的下行通道，板端不需要新增播放逻辑。

启动
  "D:/Miniconda/python.exe" D:/Yolo/server/voice_ai_bridge.py
  (或加 --port 8803 --poll 3 --once 做自检)

接口
  GET  /api/voice/pending?device_id=room1   取出并清空该设备待播报队列
  GET  /voice/<file>.wav                    下载 WAV
  GET  /api/voice/status                    服务状态（gemma / ASR / TTS / 队列）
  POST /api/voice/say       {"text":"...","device_id":"room1"}  手动播一句（不走 LLM）
  POST /api/voice/test      {"kind":"fall"}                    模拟一条报警走完整链路
  POST /api/voice/ask       raw WAV body / {"wav_b64":"..."}   语音提问（ASR→LLM→TTS）
  POST /api/voice/ask_text  {"text":"我摔倒了"}                文字提问，免麦克风演示
  GET  /api/voice/ask_text?text=我摔倒了                      同上，curl 一行可测
  GET  /api/voice/asr       识别引擎状态与自检

密钥：从 ~/.workbuddy/models.json 里 id=="gemma-4" 现读，不写死在代码里。
"""
import argparse
import base64
import concurrent.futures
import json
import os
import re
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Queue
from urllib.parse import urlparse, parse_qs, quote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "maixcam_deploy"))
import asr_engine  # noqa: E402
from make_voice_assets import synth_to_wav  # noqa: E402

PORT = 8803
EVENTS_URL = "http://127.0.0.1:8800/api/events?limit=60"
MODELS_JSON = os.path.expanduser("~/.workbuddy/models.json")
OLLAMA_URL = "http://127.0.0.1:11434/v1/chat/completions"
OUT_DIR = os.path.join(HERE, "voice_out")
LOG_DIR = os.path.join(HERE, "logs")
DIALOG_LOG = os.path.join(LOG_DIR, "voice_dialogs.jsonl")   # 对话记录持久化
POLL_SEC = 3
COOLDOWN_SEC = 30          # 与 8800 的 ALARM_REPEAT_SEC 对齐
MAX_QUEUE = 8
CHAT_ANSWER_MAX = 19      # 对话回复字数上限：用户要求"回复少于20字"
CHAT_QUEUE_MAX = 8        # 服务端待处理对话队列长度（超出直接拒收，避免无限堆积）

# ---- 提速配置 ----
LLM_MAX_TOKENS = 24        # 回复压到 15 字内，24 token 足够（原 80）
LLM_TIMEOUT = 12           # 单路 LLM 的 urllib 超时上限
RACE_TIMEOUT_SEC = 20      # 双模型竞速全局 deadline：20s 内谁先回用谁，都超时则离线模板兜底
ANSWER_CACHE_SEC = 300     # 相同问题的应答缓存 5 分钟（命中跳过 LLM + TTS 全链路）
ASYNC_TTS = True           # True=文字先返回给板端上屏，语音后台合成入队

KIND_CN = {
    "fall": "跌倒", "smoke": "烟雾浓度异常", "temp": "室内温度异常",
    "call": "呼叫", "lying": "卧床休息", "empty": "房间无人", "normal": "状态恢复",
}
CLIP_BY_KIND = {"fall": "fall", "smoke": "smoke", "temp": "temp", "call": "calling"}
TEMPLATE = {
    "fall": "检测到跌倒，已通知护理人员，请勿起身。",
    "smoke": "烟雾异常，已通知护理人员，请离开房间。",
    "temp": "室内温度异常，请注意防暑。",
    "call": "正在呼叫家属，请稍候。",
}
PROMPT = (
    "你是智慧养老监护系统的语音播报助手。请根据事件生成一句对老人说的中文话术。\n"
    "要求：不超过 15 个汉字（越短越好）；语气温和安抚，不制造恐慌；"
    "说清发生了什么、已经做了什么；只输出这一句话，不要解释、不要引号、不要换行。\n"
    "事件：{desc}；级别：{level}；房间：{unit}；数值：{value}；时间：{clock}。"
)

# ---------------- C 方案：语音问答 ----------------
ASK_PROMPT = (
    "你是智慧养老监护系统里陪老人说话的语音助手，正在通过房间里的扬声器回答。\n"
    "规则：\n"
    "1. 用温和、尊敬的中文口语回答，**总字数必须少于 20 个字**（越短越好，一句话说完）；"
    "只输出回答本身，不要解释、不要引号、不要换行、不要复述问题；\n"
    "2. 跌倒/身体不适/求救：必须说「已经通知护理人员」并让老人保持不动、不要起身；"
    "绝对不要建议起身、走动或撤离（跌倒后移动可能造成二次伤害）；"
    "只有明确提到烟雾或火灾时才提示离开房间；\n"
    "3. 涉及呼叫家属/护工时，说「正在为您联系」；\n"
    "4. 闲聊、问时间、问天气时，用最短最亲切的一句回应；\n"
    "5. 听不清或无关内容时，说「没听清，请再说一次」。\n"
    "重要：语音识别可能有错字（例如「摔倒」被听成「火烧倒」），"
    "请以「系统判定意图」为准，不要被个别错字带偏而给出错误处置建议。\n"
    "系统判定意图：{intent_cn}\n"
    "最近对话：{history}\n"
    "老人说：{question}\n"
    "助手回答："
)
INTENT_CN = {
    "emergency": "疑似跌倒 / 身体不适 / 紧急求救（规则层已确认，按跌倒处置：保持不动）",
    "call": "呼叫家属或护工",
    "chat": "日常闲聊 / 普通询问",
    "unknown": "没有听清",
}
EMERGENCY_RE = re.compile(
    r"救命|救我|摔倒|跌倒|摔了|起不来|起不來|站不起来|疼|痛|难受|难受到|不舒服|"
    r"头晕|晕|着火|火灾|冒烟|烟味|煤气|喘|胸闷|心慌|吃药|120|110|急救|帮帮我|求助")
# ASR 抗噪：中文识别常把「我摔倒了，起不来」听成「火烧倒了，喜不来」，
# 精确词会漏。这里抽高信号碎片，命中 >=2 个不同碎片即判紧急（避免单字"倒"误伤"倒杯水"）。
EMERGENCY_HINT_RE = re.compile(
    r"倒|摔|跌|起不|不来|疼|痛|难受|不舒服|头晕|救|叫人|来人|快来|帮帮我|"
    r"扶|着火|火灾|冒烟|烟味|煤气|喘|胸闷|心慌|120|110|急救|求助")
CALL_RE = re.compile(
    r"呼叫|打电话|联系|家属|女儿|儿子|老伴|护士|护工|医生|找人|来人|有人吗|在吗")
ASK_TEMPLATE = {
    "emergency": "别担心，已通知护理人员，请保持不动。",
    "call": "正在为您联系家属，请稍等。",
    "chat": "我在呢，有事随时叫我。",
    "unknown": "没听清，请再说一次。",
}
CLIP_BY_INTENT = {
    "emergency": "fall", "call": "calling",
    "chat": "thinking", "unknown": "not_understood",
}

_state = {
    "started": time.time(), "gemma": False, "gemma_model": "",
    "ollama": False, "events_ok": False, "tts": "",
    "last_id": 0, "handled": 0, "last_text": "", "last_source": "",
    "last_error": "", "last_question": "", "last_answer": "",
    "last_intent": "", "emergency": False, "dialogs": 0, "asr_errors": 0,
}
_pending = {}               # device_id -> [item]
_cooldown = {}              # (device_id, kind) -> ts
_dialog = {}                # device_id -> [(q, a)]，保留最近 6 轮
_answer_cache = {}          # 归一化问题 -> (answer, intent, source, ts)
_lock = threading.Lock()
_seq = 0


# ---------------- 对话记录持久化 ----------------
def _append_dialog(device_id, question, answer, intent, source, asr_sec=0.0):
    """每次问答落一条 JSONL 到 logs/voice_dialogs.jsonl，重启不丢。"""
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        rec = {
            "ts": time.time(), "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "device_id": device_id, "question": question, "answer": answer,
            "intent": intent, "source": source, "asr_sec": asr_sec,
        }
        with open(DIALOG_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:
        print("[dialog] log fail:", str(e)[:100])


def load_dialogs(limit=100, device_id=None):
    """从 JSONL 读最近 N 条（新→旧），供 Dashboard 展示。"""
    out = []
    try:
        if not os.path.isfile(DIALOG_LOG):
            return out
        with open(DIALOG_LOG, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if device_id and rec.get("device_id") != device_id:
                    continue
                out.append(rec)
    except Exception:
        pass
    return out[-limit:][::-1]


def _norm_q(question):
    """问题归一化：去空白/标点，用于应答缓存键。"""
    return re.sub(r"[\s，。！？、,.!?~～]+", "", str(question or "")).lower()


# ---------------- 大模型 ----------------
def _gemma_config():
    try:
        with open(MODELS_JSON, encoding="utf-8") as f:
            arr = json.load(f)
        for m in arr:
            if m.get("id") == "gemma-4":
                return m["url"].rstrip("/"), m.get("apiKey", ""), "gemma-4"
    except Exception as e:
        _state["last_error"] = "models.json: %s" % e
    return None, None, None


def _chat(base, key, model, prompt, timeout):
    url = base.rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": LLM_MAX_TOKENS,
        "temperature": 0.3,
        "stream": False,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json",
        "Authorization": "Bearer " + key,
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]


def _ollama_chat(prompt, timeout, model="qwen3:14b"):
    """本地 Ollama 原生 /api/chat，显式关闭思考（think=false）。

    实测(2026-11-19)：OpenAI 兼容层 /v1/chat/completions 调 qwen3:14b 时，
    思考模式会把 max_tokens 全吃进 reasoning 字段，message.content 返回空串 →
    被判定为失败并降级 template。原生接口 + think:false 约 2 秒返回干净正文，
    reasoning 长度为 0。这是本地兜底能真正出水的关键。
    """
    url = "http://127.0.0.1:11434/api/chat"
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "think": False,
        "options": {"num_predict": 48, "temperature": 0.3},
    }).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    content = (data.get("message") or {}).get("content", "")
    return content


def _race_answer(prompt, clip_fn, timeout=RACE_TIMEOUT_SEC, dialog=True):
    """双模型竞速：gemma-4(外网) 与 本地 Ollama 同时开跑，谁先返回有效答案用谁。

    dialog=True 时 source 带 (dialog) 后缀（对话场景），False 则不带（告警场景）。
    返回 (text, source)。规则：
      · 两路同时提交到线程池，用 FIRST_COMPLETED 等第一个完成者；
      · 该完成者必须有非空正文才算赢；空正文/异常视为这一路失败，继续等另一路；
      · 全局 deadline = timeout 秒（用户要求 20 秒）；超时仍未有有效答案 → ('', '')，
        由调用方降级到离线 template；
      · 落败的那路线程不 join 等待（daemon 线程池，随其自然结束），不阻塞主流程。
    """
    gemma_tag = "gemma-4(dialog)" if dialog else "gemma-4"
    ollama_tag = "qwen3:14b(local,dialog)" if dialog else "qwen3:14b(local)"
    base, key, model = _gemma_config()
    # 不用 with：with 退出会 join 所有线程（含卡满 20s 的败者），破坏竞速意义。
    # 这里手动管理，赢家一出立刻 shutdown(wait=False) 让败者自生自灭。
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=2)
    try:
        futures = {}
        if base and key:
            futures[ex.submit(_chat, base, key, model, prompt, timeout)] = gemma_tag
        futures[ex.submit(_ollama_chat, prompt, timeout)] = ollama_tag
        deadline = time.time() + timeout
        pending = set(futures)
        while pending and time.time() < deadline:
            remaining = max(0.1, deadline - time.time())
            done, pending = concurrent.futures.wait(
                pending, timeout=remaining,
                return_when=concurrent.futures.FIRST_COMPLETED)
            for fut in done:
                src = futures[fut]
                try:
                    raw = fut.result()
                    txt = clip_fn(raw)
                except Exception as e:
                    _state["last_error"] = "%s: %s" % (src, str(e)[:100])
                    continue
                if txt:  # 有效答案：立刻采用，不等另一路
                    _state["gemma"] = src.startswith("gemma")
                    if src.startswith("gemma"):
                        _state["gemma_model"] = model
                    else:
                        _state["ollama"] = True
                    _state["last_source"] = src
                    return txt, src
        return "", ""
    finally:
        ex.shutdown(wait=False)


def _clean(text, limit=40):
    text = re.sub(r"[\r\n\s]+", "", str(text or ""))
    text = text.strip("「」『』\"'“”‘’。.,，、！!？?")
    return text[:limit]


def _clip_short(text, limit=CHAT_ANSWER_MAX):
    """把回答压到 limit 字以内（用户要求"回复少于20字"）。

    先按标点边界断句，避免出现半截句子；实在断不出再硬截。
    """
    t = _clean(text, limit=200)
    if len(t) <= limit:
        return t
    head = t[:limit]
    # 在允许的窗口内找最后一个句读，优先句号/问号/感叹号，其次逗号
    for i in range(len(head) - 1, max(0, limit - 8) - 1, -1):
        if head[i] in "。！？!?":
            return head[:i + 1]
    for i in range(len(head) - 1, max(0, limit - 8) - 1, -1):
        if head[i] in "，,、；;：" :
            return head[:i]
    return head


def generate_text(event):
    """gemma-4 → 本地 Ollama → 固定模板，三级降级，永不空手而归。"""
    kind = event.get("kind") or "fall"
    desc = KIND_CN.get(kind, kind)
    prompt = PROMPT.format(
        desc=desc,
        level=event.get("level") or "critical",
        unit=event.get("unit") or "房间",
        value=event.get("value") if event.get("value") is not None else "-",
        clock=time.strftime("%H:%M"),
    )
    txt, src = _race_answer(prompt, lambda s: _clean(s, limit=22), dialog=False)
    if txt:
        print("[voice] race winner: %s -> %s" % (src, txt))
        return txt
    _state["last_source"] = "template"
    _state["last_error"] = "race timeout/no-valid (>%ss)" % RACE_TIMEOUT_SEC
    return TEMPLATE.get(kind, "检测到异常情况，已经通知护理人员，请放心。")


# ---------------- 入队 ----------------
def _push(item):
    with _lock:
        q = _pending.setdefault(item["device_id"], [])
        q.append(item)
        while len(q) > MAX_QUEUE:
            q.pop(0)


def pop_voice(device_id):
    with _lock:
        return _pending.pop(device_id, [])


def _next_wav_name():
    global _seq
    _seq += 1
    return "ai_%d_%d.wav" % (int(time.time()), _seq)


def push_speech(text, device_id="room1", kind="fall", level="critical",
                source="manual", clip=None, question="", intent="",
                emergency=False):
    """合成 WAV 并放入待播报队列；TTS 不可用时退回板端预置 clip。"""
    os.makedirs(OUT_DIR, exist_ok=True)
    name = _next_wav_name()
    path = os.path.join(OUT_DIR, name)
    ok, engine = synth_to_wav(text, path)
    _state["tts"] = engine
    _state["last_text"] = text
    _state["last_source"] = source
    _state["handled"] += 1
    item = {
        "id": _seq, "text": text, "source": source, "kind": kind,
        "level": level, "device_id": device_id, "ts": time.time(),
        "clip": clip or CLIP_BY_KIND.get(kind, "fall"),
    }
    if question:
        item["question"] = question
    if intent:
        item["intent"] = intent
    if emergency:
        item["emergency"] = True
    if ok:
        item["url"] = "/voice/" + name
    _push(item)
    print("[voice] queued: source=%s tts=%s text=%s" % (source, engine, text))
    return item


_CAM_BY_ROOM = {}          # unit -> (cam_device_id, ts)，房间 → 语音终端映射缓存


def _cam_for_room(room, ttl=30.0):
    """查某个房间的语音终端(CAM)设备 id。

    ★ 为什么需要: smoke/temp 告警来自云平台传感器(设备 id 形如 1_161910_xxx),
      而房间里的语音终端是 MaixCAM(设备 id 形如 cam-zql)。播报队列是按 device_id 存的,
      不做映射的话任务进了传感器的队列, 板端永远取不到 → 大屏显示了告警但屋里没声音。
      这里向 8800 查该房间下的 CAM 设备, 命中就把播报改投给它。
    """
    room = str(room or "").strip()
    if not room:
        return ""
    now = time.time()
    hit = _CAM_BY_ROOM.get(room)
    if hit and now - hit[1] < ttl:
        return hit[0]
    try:
        url = "http://127.0.0.1:8800/api/user?unit=" + quote(room)
        with urllib.request.urlopen(url, timeout=3) as r:
            d = json.loads(r.read().decode("utf-8"))
        devs = d.get("devices") or []
        cands = [x for x in devs
                 if x.get("kind") == "cam" and x.get("device_id")]
        if not cands:
            cands = [x for x in devs
                     if str(x.get("device_id") or "").startswith("cam")]
        # 优先在线的设备（板端程序在跑的那个），其次按 device_id 像板端命名(cam-xxx)
        pick = [x for x in cands if x.get("online")] or cands
        named = [x for x in pick
                 if str(x.get("device_id") or "").lower().startswith("cam")]
        final = named or pick
        if final:
            _CAM_BY_ROOM[room] = (final[0]["device_id"], now)
            return final[0]["device_id"]
    except Exception:
        pass
    return ""


def handle_event(event):
    kind = event.get("kind") or "fall"
    dev = event.get("device_id") or "room1"
    room = str(event.get("unit") or "").strip()
    # ★ 演示/调试按钮事件：前端注入的 device_id 带 "demo-" 前缀。
    #   演示需要「连点连播」，不受 5 分钟防骚扰冷却限制（真实传感器仍受冷却保护）。
    is_demo = str(dev).startswith("demo-")
    # 传感器类告警(smoke/temp)改投给该房间的 CAM 语音终端(见 _cam_for_room 说明)
    if kind in ("smoke", "temp") and room:
        cam = _cam_for_room(room)
        if cam:
            dev = cam
    key = (dev, kind)
    now = time.time()
    # 冷却按告警类型区分：
    #   跌倒/呼叫 = 紧急，30 秒可重复提醒（老人可能需要反复确认已通知到人）；
    #   烟雾/高温 = 传感器持续踩线时服务端每 30 秒就有一条新事件，若同样 30 秒冷却，
    #              屋里会被播报吵到。改成 5 分钟重申一次，首次仍立即播报。
    #   演示事件(is_demo) cd=0 → 绕过冷却，连点连播。
    cd = 0 if is_demo else (COOLDOWN_SEC if kind in ("fall", "call") else COOLDOWN_SEC * 10)
    with _lock:
        if cd and now - _cooldown.get(key, 0) < cd:
            return None
        _cooldown[key] = now
    text = generate_text(event)
    return push_speech(text, dev, kind, event.get("level") or "critical",
                       _state["last_source"])


# ---------------- 语音问答（C 方案的「耳朵」） ----------------
def classify_intent(text):
    """规则层先判意图，再喂给 LLM：紧急/呼叫要保证措辞可控，不能被模型自由发挥。

    三级：精确关键词 → ASR 错字容错（碎片投票）→ 呼叫词 → 闲聊。
    碎片投票是实测加的：SenseVoice 把「我摔倒了起不来」识别成「火烧倒了喜不来」，
    精确词全漏，但「倒 / 不来 / 叫人 / 来人」四个碎片同时命中，仍应判紧急。
    """
    if not text:
        return "unknown"
    if EMERGENCY_RE.search(text):
        return "emergency"
    if len(set(EMERGENCY_HINT_RE.findall(text))) >= 2:
        return "emergency"
    if CALL_RE.search(text):
        return "call"
    return "chat"


def _history(device_id):
    with _lock:
        h = list(_dialog.get(device_id, []))
    if not h:
        return "（暂无）"
    return "；".join("老人：%s / 助手：%s" % (q, a) for q, a in h[-4:])


def _remember(device_id, q, a):
    with _lock:
        h = _dialog.setdefault(device_id, [])
        h.append((q, a))
        while len(h) > 6:
            h.pop(0)


def generate_answer(question, device_id, intent):
    """双模型竞速：gemma-4(外网) 与 本地 Ollama 同时开跑，谁先回用谁；
    20 秒都无有效结果则降级意图模板。回复一律 <20 字。"""
    prompt = ASK_PROMPT.format(intent_cn=INTENT_CN.get(intent, "普通询问"),
                               history=_history(device_id), question=question)
    txt, src = _race_answer(prompt, _clip_short)
    if txt:
        print("[voice] race winner: %s -> %s" % (src, txt))
        return txt
    _state["last_source"] = "template(dialog)"
    _state["last_error"] = "race timeout/no-valid (>%ss)" % RACE_TIMEOUT_SEC
    return _clip_short(ASK_TEMPLATE.get(intent, ASK_TEMPLATE["chat"]))


def handle_question(question, device_id="room1", source="asr", async_tts=True):
    """把一句（识别出来的或直接给的）问题变成一条可播报的应答。

    提速三段式：
      1. 应答缓存：相同问题 5 分钟内直接复用 answer，跳过 LLM；
      2. 文字先行：answer 一算出来立刻写入 _state（板端随 HTTP 响应拿去上屏），
        不等 TTS；TTS 合成放后台线程，做完再入 pending 队列播报；
      3. 对话记录：每条问答落盘 JSONL，重启不丢。
    """
    question = _clean(question, limit=80)
    intent = classify_intent(question)
    cache_hit = False
    if not question:
        _state["asr_errors"] += 1
        text = ASK_TEMPLATE["unknown"]
        _state["last_source"] = "template(not_understood)"
    else:
        key = _norm_q(question)
        with _lock:
            hit = _answer_cache.get(key)
            if hit and (time.time() - hit[2]) < ANSWER_CACHE_SEC:
                text, cached_source = hit[0], hit[1]
                cache_hit = True
        if cache_hit:
            _state["last_source"] = cached_source + "+cache"
        else:
            text = generate_answer(question, device_id, intent)
            with _lock:
                _answer_cache[key] = (text, _state["last_source"], time.time())
            _remember(device_id, question, text)
    _state["last_question"] = question
    _state["last_answer"] = text
    _state["last_intent"] = intent
    _state["emergency"] = (intent == "emergency")
    _state["dialogs"] += 1
    asr_sec = (_state.get("last_asr") or {}).get("sec", 0.0) if source == "asr" else 0.0
    _append_dialog(device_id, question, text, intent, _state["last_source"], asr_sec)

    kind = "call" if intent in ("emergency", "call") else "dialog"
    level = "critical" if intent == "emergency" else "info"
    clip = CLIP_BY_INTENT.get(intent, "thinking")

    if async_tts and ASYNC_TTS:
        # 文字已就位，立即返回给板端上屏；语音后台合成后入队
        def _bg_tts():
            try:
                push_speech(text, device_id, kind, level, _state["last_source"],
                            clip=clip, question=question, intent=intent,
                            emergency=(intent == "emergency"))
            except Exception as e:
                _state["last_error"] = "async tts: %s" % str(e)[:100]
        threading.Thread(target=_bg_tts, daemon=True).start()
        item = {"async": True, "text": text, "clip": clip, "device_id": device_id}
    else:
        item = push_speech(text, device_id, kind, level, _state["last_source"],
                           clip=clip, question=question, intent=intent,
                           emergency=(intent == "emergency"))
    if _state["emergency"]:
        print("[voice] EMERGENCY intent detected:", question)
    return {"ok": True, "question": question, "answer": text,
            "intent": intent, "emergency": _state["emergency"],
            "source": _state["last_source"], "cache_hit": cache_hit,
            "item": item}


def ask_wav(wav_bytes, device_id="room1"):
    """板端上传的 WAV → ASR → 应答入队。ASR 不可用也给出「没听清」反馈。"""
    r = asr_engine.recognize(wav_bytes)
    _state["last_asr"] = r
    if not r.get("ok"):
        _state["asr_errors"] += 1
        _state["last_error"] = "asr: %s" % r.get("error", "")
    result = handle_question(r.get("text") or "", device_id, "asr")
    result["asr"] = r
    return result


# ================= 对话队列（串行处理，一问一答） =================
# ★ 为什么需要队列:
#   老人可能连续说好几句话。如果每次都同步等 LLM 返回, 第二次提问会撞上第一次,
#   出现"后一个回答串到前一个对话历史"甚至直接丢掉。
#   这里把「LLM 生成 + TTS 合成」放进单工作线程的 FIFO 队列, 保证:
#     ① 严格一问一答, 顺序不乱;
#     ② HTTP 立即返回(带 ASR 文本), 板端马上显示"我说的: xxx"+"AI思考中";
#     ③ 思考/合成的真实耗时由板端轮询拿到, 屏幕动画才有意义。
_CHAT_Q = Queue()            # 待处理对话任务
_CHAT_STATE = {}             # task_id -> {q, a, state, ts, device_id}
_chat_seq = 0
_chat_worker_started = False


def _chat_submit(question, device_id, source="asr"):
    """把一句问题入队, 返回 task_id。立即返回, 不等 LLM。"""
    global _chat_seq
    question = _clean(question, limit=80)
    if _CHAT_Q.qsize() >= CHAT_QUEUE_MAX:
        return None, {"error": "chat queue full", "queued": _CHAT_Q.qsize()}
    with _lock:
        _chat_seq += 1
        tid = _chat_seq
        _CHAT_STATE[tid] = {"id": tid, "question": question, "answer": "",
                            "state": "queued", "ts": time.time(),
                            "device_id": device_id, "source": source,
                            "intent": "", "error": ""}
    _CHAT_Q.put_nowait(tid)
    return tid, {"id": tid, "question": question, "state": "queued"}


def _chat_worker():
    """单工作线程：串行处理队列里的每个问题 → LLM → TTS → 板端播报。"""
    while True:
        try:
            tid = _CHAT_Q.get(timeout=1.0)
        except Exception:
            continue
        if tid is None:
            break
        try:
            with _lock:
                task = dict(_CHAT_STATE.get(tid) or {})
            if not task:
                continue
            q = task.get("question") or ""
            dev = task.get("device_id") or "room1"
            with _lock:
                _CHAT_STATE[tid]["state"] = "thinking"
            if not q:
                text = _clip_short(ASK_TEMPLATE["unknown"])
                intent = "unknown"
                src = "template(not_understood)"
            else:
                intent = classify_intent(q)
                text = generate_answer(q, dev, intent)
                src = _state["last_source"]
            with _lock:
                _CHAT_STATE[tid].update({"state": "answering", "intent": intent,
                                          "answer": text})
            # 合成语音并入板端待播队列（板端轮询 /api/voice/pending 取走）
            clip = CLIP_BY_INTENT.get(intent, "thinking")
            kind = "call" if intent in ("emergency", "call") else "dialog"
            level = "critical" if intent == "emergency" else "info"
            try:
                push_speech(text, dev, kind, level, src, clip=clip,
                            question=q, intent=intent,
                            emergency=(intent == "emergency"))
            except Exception as e:
                _state["last_error"] = "chat tts: %s" % str(e)[:100]
            with _lock:
                _CHAT_STATE[tid].update({"state": "done", "done_ts": time.time()})
            _remember(dev, q, text)
            _append_dialog(dev, q, text, intent, src)
            _state["dialogs"] += 1
            print("[voice] chat #%d done | Q=%s | A=%s" % (tid, q, text))
        except Exception as e:
            with _lock:
                _CHAT_STATE[tid].update({"state": "error",
                                          "error": str(e)[:140]})
            _state["last_error"] = "chat worker: %s" % str(e)[:120]
            print("[voice] chat worker fail:", e)
        finally:
            try:
                _CHAT_Q.task_done()
            except Exception:
                pass


def chat_status(device_id="", task_id=0):
    """给板端轮询：当前对话任务状态（供屏幕显示"AI思考中"与最终答案）。"""
    with _lock:
        items = sorted(_CHAT_STATE.values(), key=lambda x: x.get("id", 0))
    if task_id:
        for it in items:
            if int(it.get("id", 0)) == int(task_id):
                return {"ok": True, "task": it, "queued": _CHAT_Q.qsize()}
        return {"ok": False, "task": None, "queued": _CHAT_Q.qsize()}
    # 取该设备最新的一条
    mine = [it for it in items if not device_id or it.get("device_id") == device_id]
    latest = mine[-1] if mine else (items[-1] if items else None)
    return {"ok": True, "task": latest, "queued": _CHAT_Q.qsize()}


def chat_start_worker():
    """启动对话工作线程（幂等）。"""
    global _chat_worker_started
    if _chat_worker_started:
        return
    _chat_worker_started = True
    threading.Thread(target=_chat_worker, daemon=True).start()
    print("[voice] chat worker started (serial FIFO)")


# ---------------- 事件轮询（只读 8800） ----------------
def poll_loop(once=False):
    first = True
    while True:
        try:
            with urllib.request.urlopen(EVENTS_URL, timeout=3) as r:
                data = json.loads(r.read().decode("utf-8"))
            events = data.get("events", [])
            _state["events_ok"] = True
            max_id = _state["last_id"]
            for e in reversed(events):          # 旧 → 新
                try:
                    eid = int(e.get("id") or 0)
                except (TypeError, ValueError):
                    continue
                if eid > max_id:
                    max_id = eid
                if first or eid <= _state["last_id"]:
                    continue
                if e.get("level") not in ("warn", "critical"):
                    continue
                if e.get("acked"):
                    continue
                handle_event(e)
            _state["last_id"] = max(_state["last_id"], max_id)
            first = False
        except Exception as ex:
            _state["events_ok"] = False
            _state["last_error"] = "events: %s" % str(ex)[:120]
        if once:
            return
        time.sleep(POLL_SEC)


# ---------------- HTTP ----------------
class Handler(BaseHTTPRequestHandler):
    server_version = "VoiceAIBridge/1.0"

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/api/voice/pending":
            dev = (q.get("device_id", ["room1"])[0] or "room1").strip()
            self._json({"items": pop_voice(dev), "ts": time.time(),
                        "device_id": dev})
        elif u.path == "/api/voice/status":
            with _lock:
                pending = {k: len(v) for k, v in _pending.items()}
            with _lock:
                cache_n = len(_answer_cache)
            self._json(dict(_state, pending=pending, port=PORT,
                            events_url=EVENTS_URL, cooldown_sec=COOLDOWN_SEC,
                            answer_cache=cache_n, async_tts=ASYNC_TTS,
                            llm_timeout=LLM_TIMEOUT, max_tokens=LLM_MAX_TOKENS,
                            asr=asr_engine.status()))
        elif u.path == "/api/voice/asr":
            self._json({"ok": asr_engine.status()["available"],
                        "state": asr_engine.status(),
                        "model_dir": asr_engine.MODEL_DIR,
                        "target_rate": asr_engine.TARGET_RATE})
        elif u.path == "/api/voice/dialogs":
            # 对话记录（新→旧），供 Dashboard 展示；?limit=50&device_id=room1
            try:
                limit = max(1, min(500, int(q.get("limit", ["100"])[0])))
            except (ValueError, TypeError):
                limit = 100
            dev = (q.get("device_id", [""])[0] or "").strip() or None
            records = load_dialogs(limit=limit, device_id=dev)
            self._json({"ok": True, "count": len(records), "dialogs": records,
                        "file": DIALOG_LOG})
        elif u.path == "/api/voice/ask_text":
            text = (q.get("text", [""])[0] or "").strip()
            dev = (q.get("device_id", ["room1"])[0] or "room1").strip()
            if not text:
                self._json({"error": "text required",
                            "example": "/api/voice/ask_text?text=我摔倒了"}, 400)
                return
            self._json(handle_question(text, dev, "text"))
        elif u.path == "/api/voice/chat/status":
            # ★ 板端轮询这个接口拿对话进度：
            #   state=queued/thinking → 屏幕显示"AI思考中..."
            #   state=done → 显示最终回答；语音已由 /api/voice/pending 下行
            dev = (q.get("device_id", [""])[0] or "").strip()
            try:
                tid = int(q.get("task_id", ["0"])[0] or 0)
            except (ValueError, TypeError):
                tid = 0
            self._json(chat_status(dev, tid))
        elif u.path.startswith("/voice/"):
            name = os.path.basename(u.path)
            path = os.path.join(OUT_DIR, name)
            if not os.path.isfile(path):
                self._json({"error": "not found"}, 404)
                return
            body = open(path, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(body)))
            self._cors()
            self.end_headers()
            self.wfile.write(body)
        elif u.path == "/":
            self._json({"service": "voice_ai_bridge", "version": "2.0",
                        "endpoints": {
                            "B 报警播报": ["POST /api/voice/test",
                                          "POST /api/voice/say",
                                          "GET /api/voice/pending?device_id=room1"],
                            "C 语音问答": ["POST /api/voice/ask (raw WAV / wav_b64)",
                                          "POST /api/voice/ask_text {\"text\":\"...\"}",
                                          "GET /api/voice/ask_text?text=我摔倒了",
                                          "POST /api/voice/chat (异步:ASR秒回+串行队列)",
                                          "GET /api/voice/chat/status?task_id=N",
                                          "GET /api/voice/asr",
                                          "GET /api/voice/dialogs?limit=50"],
                            "公共": ["GET /api/voice/status", "GET /voice/<file>.wav"]}})
        else:
            self._json({"error": "unknown path"}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 16 * 1024 * 1024:
            self._json({"error": "payload too large (>16MB)"}, 413)
            return
        raw = self.rfile.read(n) if n else b""
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}

        if u.path == "/api/voice/ask":
            # 三种入口：raw WAV body / {"wav_b64": "..."} / {"text": "..."}
            dev = str((q.get("device_id") or [data.get("device_id") or "room1"])[0])
            wav = b""
            if raw[:4] == b"RIFF":
                wav = raw
            elif data.get("wav_b64"):
                try:
                    wav = base64.b64decode(str(data["wav_b64"]))
                except Exception as e:
                    self._json({"error": "bad wav_b64: %s" % e}, 400)
                    return
            elif data.get("text"):
                self._json(handle_question(str(data["text"]), dev, "text"))
                return
            if not wav:
                self._json({"error": "need raw WAV body, wav_b64 or text",
                            "hint": "curl -X POST --data-binary @ask.wav "
                                    "http://127.0.0.1:8803/api/voice/ask"}, 400)
                return
            self._json(ask_wav(wav, dev))
        elif u.path == "/api/voice/chat":
            # ★ 异步对话入口：ASR 同步返回(带识别文本)，LLM+TTS 丢进串行队列。
            #   板端拿到 ASR 文本就能立刻显示"我说的: xxx"，同时显示"AI思考中"。
            dev = str((q.get("device_id") or [data.get("device_id") or "room1"])[0])
            wav = b""
            if raw[:4] == b"RIFF":
                wav = raw
            elif data.get("wav_b64"):
                try:
                    wav = base64.b64decode(str(data["wav_b64"]))
                except Exception as e:
                    self._json({"error": "bad wav_b64: %s" % e}, 400)
                    return
            elif data.get("text"):
                wav = None
                text = str(data["text"])
            else:
                self._json({"error": "need raw WAV body, wav_b64 or text"}, 400)
                return
            if wav is not None:
                r = asr_engine.recognize(wav)
                _state["last_asr"] = r
                if not r.get("ok"):
                    _state["asr_errors"] += 1
                    _state["last_error"] = "asr: %s" % r.get("error", "")
                text = r.get("text") or ""
            tid, info = _chat_submit(text, dev, "asr")
            if tid is None:
                self._json({"ok": False, **info}, 429)
                return
            self._json({"ok": True, "task_id": tid, "question": info["question"],
                        "state": "thinking", "queued": _CHAT_Q.qsize(),
                        "asr": (r if wav is not None else {})})
        elif u.path == "/api/voice/chat_text":
            # 文字版异步对话（免麦克风演示/自测用）
            text = str(data.get("text") or "").strip()
            dev = str(data.get("device_id") or "room1")
            if not text:
                self._json({"error": "text required"}, 400)
                return
            tid, info = _chat_submit(text, dev, "text")
            if tid is None:
                self._json({"ok": False, **info}, 429)
                return
            self._json({"ok": True, "task_id": tid, "question": info["question"],
                        "state": "thinking", "queued": _CHAT_Q.qsize()})
        elif u.path == "/api/voice/ask_text":
            text = str(data.get("text") or "").strip()
            if not text:
                self._json({"error": "text required"}, 400)
                return
            self._json(handle_question(text, str(data.get("device_id") or "room1"),
                                       "text"))
        elif u.path == "/api/voice/say":
            text = str(data.get("text") or "").strip()
            if not text:
                self._json({"error": "text required"}, 400)
                return
            dev = str(data.get("device_id") or "room1")
            item = push_speech(text, dev, str(data.get("kind") or "fall"),
                               str(data.get("level") or "critical"), "manual")
            self._json({"ok": True, "item": item})
        elif u.path == "/api/voice/test":
            kind = str(data.get("kind") or "fall")
            ev = {"kind": kind, "level": "critical",
                  "device_id": str(data.get("device_id") or "room1"),
                  "unit": str(data.get("unit") or "322室"),
                  "value": 0.92}
            with _lock:
                _cooldown.pop((ev["device_id"], kind), None)
            item = handle_event(ev)
            self._json({"ok": True, "item": item, "state": dict(_state)})
        else:
            self._json({"error": "unknown path"}, 404)

    def log_message(self, fmt, *args):
        if "--quiet" not in sys.argv:
            print("[http] " + (fmt % args))


def main():
    global PORT, EVENTS_URL, POLL_SEC
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--events", default=EVENTS_URL)
    ap.add_argument("--poll", type=float, default=POLL_SEC)
    ap.add_argument("--once", action="store_true", help="只拉一次事件做自检后退出")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    PORT, EVENTS_URL, POLL_SEC = a.port, a.events, a.poll
    os.makedirs(OUT_DIR, exist_ok=True)

    base, key, model = _gemma_config()
    print("=" * 62)
    print(" AI 语音桥接  http://0.0.0.0:%d" % PORT)
    print(" 事件源   : %s (只读)" % EVENTS_URL)
    print(" 大模型   : %s  model=%s  key=%s" %
          (base or "未配置", model or "-", "已读" if key else "缺失"))
    print(" 降级链   : gemma-4 → qwen3:14b(Ollama) → 固定模板")
    print(" 语音识别 : %s" % ("模型已就绪（SenseVoice int8）"
                          if asr_engine.status()["model_ready"] else
                          "模型缺失，仅文字问答通道可用"))
    print(" 耳朵链路 : POST /api/voice/ask → ASR → gemma → TTS → pending")
    print(" 语音素材 : %s" % OUT_DIR)
    print("=" * 62)

    if a.once:
        poll_loop(once=True)
        print(json.dumps(_state, ensure_ascii=False, indent=2))
        return

    threading.Thread(target=asr_engine.warmup, daemon=True).start()
    chat_start_worker()
    t = threading.Thread(target=poll_loop, daemon=True)
    t.start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
