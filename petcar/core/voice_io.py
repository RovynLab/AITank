# -*- coding: utf-8 -*-
"""
core/voice_io.py — 语音交互主循环
=================================
把 ASR → ChatAgent → TTS + EmotionEngine 串起来。
全链路日志通过 shared_log 写入 EventLog, 面板实时可见。
"""

from __future__ import annotations

import sys
import os
import time
import threading
from typing import Optional, Callable

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from petcar.drivers.asr import ASRDriver
from petcar.drivers.tts import TTSDriver
from petcar.core.chat_agent import ChatAgent
from petcar.core.emotion_engine import EmotionEngine

# 延迟导入: 等 flask_app 被 import 后 (Flask create_app 或任何模块触发)
# 再获取 shared_log, 避免模块初始化顺序问题 (main.py 先创建各模块再 import flask_app)
def _log(kind: str, msg: str):
    """统一日志出口: 有 shared_log 就写 EventLog, 否则 fallback 到 print"""
    try:
        from petcar.api.flask_app import shared_log
        shared_log.add(kind, msg)
    except Exception:
        print(f"[{kind}] {msg}")


class VoiceIO:
    """语音交互主循环"""

    def __init__(self,
                 asr: Optional[ASRDriver] = None,
                 tts: Optional[TTSDriver] = None,
                 chat: Optional[ChatAgent] = None,
                 emotion: Optional[EmotionEngine] = None):
        from petcar.drivers.asr import ASRDriver
        from petcar.drivers.tts import TTSDriver

        self.asr = asr or ASRDriver()
        self.tts = tts or TTSDriver()
        self.chat = chat
        self.emotion = emotion

        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._last_spoken = ""

    def start(self) -> bool:
        """
        启动语音交互循环。
        如果配置的是本地 Ollama 且进程/模型还没就绪, 这里会先加载 (带 loading 动画)。
        返回 True=成功启动, False=LLM 未就绪导致启动失败。
        """
        if self._running:
            return True

        # --- LLM 懒加载: 切 VOICE 模式时才 ensure_ready ---
        # 注意: 本地指令 (摇头/点头/拍照等) 不依赖 LLM, 但既然用户显式切了对话模式,
        # 默认就是想跟 LLM 聊天, 这里统一加载一次。
        if self.chat and getattr(self.chat, 'backend', None):
            backend_name = type(self.chat.backend).__name__
            _log("voice", f"🎙 正在启动语音模式, 后端={backend_name}")

            # 只有 Ollama 需要等待 (Doubao 云端 API 立即返回 True)
            if backend_name == "OllamaBackend":
                _log("voice", "⏳ 本地 LLM 懒加载中...")
                print("[VoiceIO] 本地 Ollama 未就绪, 正在加载...")

                # --- loading 动画 ---
                if self.emotion:
                    self.emotion.set_emotion("thinking")
                    self.emotion.start_think(duration=30.0)
                    self.emotion.text_bubble("Loading LLM...", duration=30.0)

                def _progress(kind: str, msg: str):
                    """把 ensure_ready 的进度转发到 OLED + 日志"""
                    labels = {
                        "alive":  "Ollama OK",
                        "start":  "Start Ollama...",
                        "wait":   "Wait HTTP...",
                        "model":  "Load model...",
                        "done":   "LLM Ready!",
                        "error":  "LLM Error!",
                    }
                    label = labels.get(kind, msg[:20])
                    if self.emotion:
                        self.emotion.text_bubble(label, duration=5.0)
                    _log("llm", f"⏳ {label} ({msg})")
                    print(f"[Ollama] {label}: {msg}")

                ready = self.chat.ensure_backend_ready(progress_cb=_progress)

                if not ready:
                    _log("voice", "❌ LLM 加载失败, 语音模式无法启动")
                    print("[VoiceIO] ❌ LLM 加载失败, 语音模式无法启动")
                    if self.emotion:
                        self.emotion.set_emotion("sad")
                        self.emotion.text_bubble("LLM failed", duration=3.0)
                    time.sleep(1)
                    self._running = False
                    return False

                # 加载完清掉 loading
                if self.emotion:
                    self.emotion.clear_text()
                    self.emotion.set_emotion("happy")
                    self.emotion.text_bubble("LLM OK!", duration=1.5)
                _log("voice", "✅ LLM 已就绪, 语音模式启动")
            else:
                # Doubao 或其他云端后端: ensure_ready 立即返回, 不用等
                _log("voice", f"LLM 后端 {backend_name}, 无本地加载, 直接启动")

        # --- 正式启动语音循环线程 ---
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        print("[VoiceIO] 已启动")
        _log("voice", "语音主循环已启动")
        return True

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=2)
        _log("voice", "语音主循环已停止")

    def _loop(self):
        """阻塞式主循环"""
        print("\n========== PetCar 语音交互 ==========")
        print(f"直接说话即可 (ASR={self.asr.mode}), 输入 'quit' 退出")
        print("======================================\n")

        _log("voice", "🎙 语音主循环就绪, 等你说话...")

        _paused_since = 0.0   # 记录 asr.paused 什么时候开始的, 超时自动恢复
        _consecutive_fail = 0  # 连续识别失败计数 (whisper 超时 / 没听清)

        while self._running:
            # TTS 还在播 / 面板正在做对话测试时不要收音
            stuck_start = None   # 记录卡在 tts_speaking 的起点时间
            while self._running:
                if self.tts.is_speaking():
                    if stuck_start is None:
                        stuck_start = time.monotonic()
                    elapsed = time.monotonic() - stuck_start
                    if elapsed > 8.0:
                        # speak 线程可能卡死了 (ALSA 阻塞), 强制清理让 VoiceIO 能继续
                        print(f"[VoiceIO] ⚠️ tts 卡了 {elapsed:.1f}s, 强制 clear _speaking 自愈")
                        self.tts.stop()
                        try:
                            self.tts._speaking.clear()
                        except Exception:
                            pass
                        stuck_start = None
                        _paused_since = 0.0
                        break
                    time.sleep(0.2)
                    continue
                if self.asr.paused:
                    if _paused_since == 0.0:
                        _paused_since = time.time()
                    elapsed = time.time() - _paused_since
                    # 面板用完麦克风后应恢复 paused=False, 但如果面板线程异常
                    # 退出没走到 finally, paused 会一直卡住 → 等 20 秒后自动恢复
                    if elapsed > 20.0:
                        _log("voice", "asr.paused 超时, 自动恢复收音")
                        self.asr.release()
                        _paused_since = 0.0
                    else:
                        time.sleep(0.2)
                        continue
                _paused_since = 0.0
                break

            # 1. 等待表情 (在 VAD 静音期间显示, 让用户知道小车在听)
            if self.emotion:
                self.emotion.set_emotion("neutral")
                self.emotion.start_think(duration=12.0)
                self.emotion.text_bubble("我在听...", duration=6.0)

            # 2. 监听用户 (ASR)
            _log("asr", "🎤 开始聆听...")
            asr_started = time.monotonic()
            text = self.asr.listen(timeout=15.0)
            asr_ms = int((time.monotonic() - asr_started) * 1000)

            if text is None:
                # 可能的原因:
                #   a) 面板点了麦克风 → abort_listen → listen 被打断 → 返回 None
                #   b) whisper 服务超时 / VAD 等了 15s 没听到人声 → 真没听清
                # 区分方法: 用 asr._last_aborted 标志 (在 asr.listen() 内部被 abort 时设 True)
                if getattr(self.asr, '_last_aborted', False):
                    _consecutive_fail = 0
                    _log("asr", f"🔇 被面板打断, 让出麦克风 ({asr_ms}ms)")
                    # 给 Flask 的 asr_once 一点时间完全跑完 release()
                    # 让 paused 检查有机会拦住下一轮
                    time.sleep(0.5)
                    continue

                _consecutive_fail += 1
                # 根据耗时判断是 whisper 超时还是 VAD 没检测到人声
                # whisper HTTP 超时 30s + VAD 录音 ≤ 15s → 总耗时通常 > 30s
                is_whisper_timeout = asr_ms > 25000
                if is_whisper_timeout:
                    _log("asr", f"⚠️ 识别服务响应慢 ({asr_ms}ms), 服务可能过载")
                elif _consecutive_fail >= 2:
                    # 连续多次真没听清才打印, 避免刷屏
                    _log("asr", f"没听清 ({asr_ms}ms), 请再说一次")

                # 连续 3 次失败 → 暂停一会再试, 避免死循环
                if _consecutive_fail >= 3:
                    _log("asr", "👂 连续没听清, 休息 3 秒再听...")
                    time.sleep(3.0)
                    _consecutive_fail = 0
                continue
            text = text.strip()
            if not text:
                _log("asr", f"空结果 ({asr_ms}ms)")
                continue
            if text.lower() in ("quit", "exit", "退出"):
                _log("voice", "收到退出指令")
                print("[VoiceIO] 退出")
                break

            print(f"\n[你] {text}")
            _log("asr", f"识别: {text} ({asr_ms}ms)")

            # 回声保护: 识别结果跟自己刚说的话高度重合就丢掉
            if self._last_spoken and (text in self._last_spoken
                                      or text[:6] in self._last_spoken):
                print("[VoiceIO] 忽略回声")
                _log("asr", f"⏭ 忽略回声")
                continue

            # 3. 调 LLM — 期间一直显示 "思考中..."
            llm_started = time.monotonic()
            if self.emotion:
                self.emotion.start_think(duration=60.0)   # 足够覆盖 LLM 最长延迟
                self.emotion.text_bubble("思考中...", duration=60.0)

            if self.chat:
                _log("llm", f"💬 调用 LLM: '{text[:30]}...'")
                resp = self.chat.chat(text, before_action=self._speak_before_action)
                llm_ms = int((time.monotonic() - llm_started) * 1000)
                _log("llm", f"LLM 回复: '{resp.reply[:40]}' tools={resp.tools_called} ({llm_ms}ms)")
            else:
                llm_ms = 0
                resp = type("Resp", (), {
                    "reply": f"(ChatAgent 未配置) 你说的是「{text}」呀",
                    "emotion": "neutral",
                    "tools_called": [],
                })()
            print(f"[Latency] 对话/指令处理耗时 "
                  f"{time.monotonic() - llm_started:.2f}s")

            # 4. LLM 返回后, 清掉 "思考中", 切换到对应情绪
            if self.emotion:
                self.emotion.clear_text()
                self.emotion.set_emotion(resp.emotion, duration=2.0)

            # 5. 播放语音 + 嘴巴动画
            reply_text = resp.reply or ""
            if reply_text and not getattr(resp, "reply_spoken", False):
                if self.emotion:
                    self.emotion.start_speak(duration=max(2, len(reply_text) * 0.15))
                print(f"[{resp.emotion}] {reply_text}")
                tts_started = time.monotonic()
                _log("tts", f"🔊 播报: '{reply_text[:40]}...'")
                self.tts.speak(reply_text, emotion=resp.emotion)
                tts_ms = int((time.monotonic() - tts_started) * 1000)
                _log("tts", f"播报完成 ({tts_ms}ms)")
                print(f"[Latency] 回复播放耗时 {time.monotonic() - tts_started:.2f}s")
                self._last_spoken = reply_text
                # 等扬声器余音消散, 免得下一轮把自己的声音当成用户说话
                # 也避免喇叭回声抬高 VAD baseline
                time.sleep(1.0)
            elif reply_text:
                self._last_spoken = reply_text
                time.sleep(0.5)

        self._running = False

    def _speak_before_action(self, text, emotion):
        """LLM 决定先播报「好的」之类的确认, 再执行动作 —— 也要记日志"""
        if self.emotion:
            self.emotion.set_emotion(emotion)
            self.emotion.start_speak(duration=max(2, len(text) * 0.15))
        started = time.monotonic()
        _log("tts", f"🔊 动作前播报: '{text}'")
        self.tts.speak(text, emotion)
        _log("tts", f"动作前播报完成 ({int((time.monotonic() - started) * 1000)}ms)")
        print(f"[Latency] 动作前播报耗时 {time.monotonic() - started:.2f}s")
