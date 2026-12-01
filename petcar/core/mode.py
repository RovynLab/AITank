"""
三模式互斥管理器
==============
PetCar 任何时刻只工作在一个模式:
  - PANEL  面板: Flask 路由全开, VoiceIO 停, BlockRuntime 不跑
  - BLOCK  编程: BlockRuntime 跑, VoiceIO 停, Flask 写操作路由拒绝
  - VOICE  语音: VoiceIO 跑, BlockRuntime 停, Flask 写操作路由拒绝

只有生产端做了互斥, 共享资源 (mecanum, ptz, tts, asr, chat, skills) 本身不需要
知道模式的存在 —— ModeManager 在"谁能调这些资源"的层面直接管控。
"""

from __future__ import annotations

import threading
from enum import Enum
from typing import Optional


class Mode(str, Enum):
    PANEL = "panel"
    BLOCK = "block"
    VOICE = "voice"

    @classmethod
    def from_string(cls, s: str) -> "Mode":
        try:
            return cls(s.lower())
        except ValueError:
            raise ValueError(f"未知模式: {s!r}, 必须是 panel/block/voice 之一")


# 模块级单例, 所有通过 create_app 或 voice_io 都能拿到
class _ModeManager:
    def __init__(self):
        self._mode: Mode = Mode.PANEL
        self._lock = threading.Lock()
        # 下面这些在 main.py / create_app 时注入
        self.voice = None
        self.block_service = None
        self.shared_log_add = None   # shared_log.add, 延迟注入避免初始化顺序问题

    def inject(self, voice=None, block_service=None, shared_log_add=None):
        if voice is not None:
            self.voice = voice
        if block_service is not None:
            self.block_service = block_service
        if shared_log_add is not None:
            self.shared_log_add = shared_log_add

    @property
    def mode(self) -> Mode:
        return self._mode

    def switch(self, new_mode: Mode) -> Mode:
        """原子化切换。返回切换前的旧模式。"""
        with self._lock:
            old = self._mode
            if new_mode == old:
                return old

            self._log(f"切换模式: {old.value} → {new_mode.value}")

            # 停掉不属于新模式的生产者
            if new_mode != Mode.VOICE and self.voice is not None:
                self._log("  → stop VoiceIO")
                try:
                    self.voice.stop()
                except Exception as e:
                    print(f"[ModeManager] voice.stop() 异常: {e}")

            if new_mode != Mode.BLOCK and self.block_service is not None:
                self._log("  → shutdown BlockRuntime")
                try:
                    self.block_service.shutdown()
                except Exception as e:
                    print(f"[ModeManager] block_service.shutdown() 异常: {e}")

            # 起新的生产者
            if new_mode == Mode.VOICE and self.voice is not None:
                self._log("  → start VoiceIO (含 LLM ensure_ready)")
                try:
                    ok = self.voice.start()
                    if not ok:
                        self._log("  → VoiceIO.start() 返回 False (LLM 未就绪?), 回退到 PANEL")
                        # start 失败说明 LLM 加载挂了, 不让进 VOICE 模式
                        self._mode = Mode.PANEL
                        return Mode.PANEL
                except Exception as e:
                    print(f"[ModeManager] voice.start() 异常: {e}")
                    self._log(f"  → VoiceIO.start() 异常: {e}, 回退到 PANEL")
                    self._mode = Mode.PANEL
                    return Mode.PANEL

            # BLOCK 模式下, Flask 路由里的 action/start 会按需 start BlockRuntime
            # 这里只要确保它是 shutdown 状态就行
            if new_mode == Mode.BLOCK and self.block_service is not None:
                self._log("  → BlockRuntime 就绪 (等待积木 start 指令)")

            self._mode = new_mode
            return old

    def _log(self, msg: str):
        print(f"[ModeManager] {msg}")
        if self.shared_log_add is not None:
            try:
                self.shared_log_add("mode", msg)
            except Exception:
                pass


# 全局单例, import petcar.core.mode → mode_mgr
mode_mgr = _ModeManager()
