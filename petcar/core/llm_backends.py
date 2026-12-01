# -*- coding: utf-8 -*-
"""
core/llm_backends.py — LLM 后端抽象
=====================================
两个实现: Ollama (本地), Doubao (火山引擎)
"""

from __future__ import annotations

import sys
import os
import json
import time
import threading
from abc import ABC, abstractmethod
from typing import List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from petcar import config

# 延迟导入: 等 flask_app 被 import 后再获取 shared_log, 避免初始化顺序问题
def _log(kind: str, msg: str):
    try:
        from petcar.api.flask_app import shared_log
        shared_log.add(kind, msg)
    except Exception:
        print(f"[{kind}] {msg}")


class LLMBackend(ABC):
    """LLM 后端抽象基类"""

    def ensure_ready(self, progress_cb=None, timeout: float = 30.0) -> bool:
        """
        确保后端可用 (默认 no-op)。
        Ollama 需要启动进程 + 预加载模型; Doubao 等云端后端天然可用。
        progress_cb(kind, msg) 可用于外层显示 loading 动画。
        """
        return True

    @abstractmethod
    def chat(self, messages: List[dict], tools: List[dict]) -> dict:
        """
        返回:
        {
            "content": str,
            "tool_calls": [{"name": str, "arguments": dict}],
            "usage": {...}  (可选)
        }
        """
        ...


# ============================================================================
# Ollama (本地)
# ============================================================================

class OllamaBackend(LLMBackend):
    """调用本地 Ollama HTTP API

    懒加载设计:
      - __init__ 不启动任何东西, 只存 host/model
      - ensure_ready() 按需启动 ollama 进程 + 预加载模型到内存
      - chat() 会自动 ensure_ready(), 但建议外层显式调一次以便显示 loading 动画
    """

    def __init__(self, host: Optional[str] = None,
                 model: Optional[str] = None):
        # 默认值在运行时读取, 面板改完配置重建后端即可生效
        host = config.OLLAMA_HOST if host is None else host
        model = config.OLLAMA_MODEL if model is None else model
        self.host = host
        self.model = model
        self._lock = threading.Lock()
        self._model_loaded = False       # 模型是否已加载到内存 (仅标记, 不代表 ollama 进程在跑)
        self._ensuring = False           # ensure_ready 是否正在执行
        print(f"[Ollama] 目标: {host} / {model} (lazy 模式, 切对话时加载)")

    # ------------------------------------------------------------------
    # ensure_ready: 确保 ollama 进程 + 模型都 ready
    # ------------------------------------------------------------------
    def ensure_ready(self, progress_cb=None, timeout: float = 30.0) -> bool:
        """
        确保 Ollama HTTP 服务可达 + 模型已预加载到内存。
        面板/积木模式下不调用, 省内存省启动时间。
        切 VOICE 模式时调用, 期间可通过 progress_cb 显示 loading 动画。

        progress_cb(kind, msg) 可选:
          - kind="alive"  → 进程已在跑
          - kind="start"  → 正在启动 ollama 进程
          - kind="wait"   → 等待 HTTP 就绪
          - kind="model"  → 正在预加载模型
          - kind="done"   → 全部就绪
          - kind="error"  → 失败

        返回 True=就绪, False=失败。
        """
        import requests as _req

        # 并发保护: 如果已经在执行 ensure_ready, 等它完
        with self._lock:
            # 双重检查: 已经 ready 了直接返回
            alive = self._check_alive()
            if alive and self._model_loaded:
                if progress_cb: progress_cb("done", "Ollama already ready")
                return True

            # 标记正在加载 (防止 chat() 又进来重复调用)
            self._ensuring = True

        try:
            # Step 1: HTTP 可达?
            if alive:
                if progress_cb: progress_cb("alive", "Ollama 已在运行")
            else:
                if progress_cb: progress_cb("start", "正在启动 Ollama 服务...")
                self._try_start_ollama()

                if progress_cb: progress_cb("wait", "等待 Ollama HTTP 就绪...")
                t0 = time.time()
                ready = False
                while time.time() - t0 < timeout:
                    if self._check_alive():
                        ready = True
                        break
                    time.sleep(1.0)
                if not ready:
                    if progress_cb: progress_cb("error", f"Ollama 启动超时 ({timeout}s)")
                    _log("llm", "❌ Ollama 进程启动超时")
                    return False

            # Step 2: 模型预加载 (warmup — 第一次 /api/chat 会触发 ollama 把模型加载到内存)
            if not self._model_loaded:
                if progress_cb: progress_cb("model", f"正在预加载模型 {self.model}...")
                warmup_timeout = 120.0  # 树莓派 0.5B 模型 ≈ 5-10s, 给够余量
                try:
                    # 用最小 payload 触发加载: 1 个 token 的 prompt, num_predict=1
                    _req.post(
                        f"{self.host}/api/chat",
                        json={
                            "model": self.model,
                            "messages": [{"role": "user", "content": "hi"}],
                            "stream": False,
                            "options": {"num_predict": 1},
                        },
                        timeout=warmup_timeout,
                    )
                    self._model_loaded = True
                    print(f"[Ollama] 模型 {self.model} 已加载到内存")
                    _log("llm", f"✅ Ollama 模型 {self.model} 加载完成")
                except Exception as e:
                    if progress_cb: progress_cb("error", f"模型加载失败: {e}")
                    print(f"[Ollama] 模型加载失败: {e}")
                    _log("llm", f"❌ Ollama 模型加载失败: {e}")
                    return False

            if progress_cb: progress_cb("done", "Ollama 就绪!")
            return True

        finally:
            with self._lock:
                self._ensuring = False

    # ------------------------------------------------------------------
    # 内部辅助
    # ------------------------------------------------------------------
    def _check_alive(self) -> bool:
        """GET /api/tags 看 ollama HTTP 是否可达"""
        import requests as _req
        try:
            r = _req.get(f"{self.host}/api/tags", timeout=2)
            return r.status_code == 200
        except Exception:
            return False

    def _try_start_ollama(self):
        """尝试通过 systemctl start ollama 拉起进程 (树莓派场景)"""
        import subprocess as _sp
        try:
            # 先看 systemd 服务是否存在
            rc = _sp.run(["systemctl", "start", "ollama"], capture_output=True, timeout=10)
            if rc.returncode == 0:
                print("[Ollama] systemctl start ollama 成功")
                return
            # 可能没 systemd 或服务名不同, 试试直接跑 binary
            print(f"[Ollama] systemctl start 失败 ({rc.stderr.decode(errors='replace').strip()}), 尝试直接启动")
        except FileNotFoundError:
            print("[Ollama] 无 systemctl, 尝试直接启动 ollama serve")
        except Exception as e:
            print(f"[Ollama] systemctl 异常: {e}")

        # 兜底: 直接 ollama serve (后台)
        try:
            _sp.Popen(
                ["ollama", "serve"],
                stdout=_sp.DEVNULL, stderr=_sp.DEVNULL,
                start_new_session=True,
            )
            print("[Ollama] ollama serve 后台已启动")
        except Exception as e:
            print(f"[Ollama] 直接启动也失败: {e}")

    # ------------------------------------------------------------------
    def chat(self, messages: List[dict], tools: List[dict]) -> dict:
        import requests
        url = f"{self.host}/api/chat"
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            # 树莓派上 0.5B 速度约 7 token/s, 限制长度避免对话超时 (面板可调)
            "options": {"num_predict": config.LLM_NUM_PREDICT,
                        "temperature": config.LLM_TEMPERATURE,
                        "num_ctx": 2048, "num_batch": 128},
        }
        if tools:
            payload["tools"] = tools

        with self._lock:
            t0 = time.time()
            try:
                resp = requests.post(url, json=payload, timeout=config.LLM_TIMEOUT)
                resp.raise_for_status()
                data = resp.json()
            except Exception as e:
                print(f"[Ollama] 调用失败: {e}")
                _log("llm", f"❌ Ollama 调用失败: {e}")
                raise
        dt = int((time.time() - t0) * 1000)

        msg = data.get("message", {})
        content = msg.get("content", "")
        # Ollama tool_calls 格式跟 OpenAI 类似
        raw_calls = msg.get("tool_calls") or []
        tool_calls = []
        for tc in raw_calls:
            func = tc.get("function", {})
            args_str = func.get("arguments", "{}")
            try:
                args = json.loads(args_str)
            except Exception:
                args = {}
            tool_calls.append({
                "name": func.get("name", ""),
                "arguments": args,
            })

        print(f"[Ollama] ← {len(content)} chars, {len(tool_calls)} tool_calls, {dt}ms")
        return {"content": content, "tool_calls": tool_calls}


# ============================================================================
# Doubao (火山引擎, 可选)
# ============================================================================

class DoubaoBackend(LLMBackend):
    """火山引擎 Doubao API"""

    # 云端 API 偶尔网络抖动, 给 60s 余量 (板子在国内, ark.cn-beijing 直连)
    DEFAULT_TIMEOUT = 60

    def __init__(self, api_key: Optional[str] = None,
                 model: Optional[str] = None):
        self.api_key = config.DOUBAO_API_KEY if api_key is None else api_key
        self.model = config.DOUBAO_MODEL if model is None else model
        print(f"[Doubao] 初始化, model={self.model}, key={'已配置' if self.api_key else '未配置'}")

    def chat(self, messages: List[dict], tools: List[dict]) -> dict:
        import requests
        import json as _json
        url = "https://ark.cn-beijing.volces.com/api/v3/chat/completions"
        # 云端 API 独立 timeout, 不受 config.LLM_TIMEOUT 影响 (那个是给 Ollama 本地推理长耗时用的)
        timeout = self.DEFAULT_TIMEOUT

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": config.LLM_TEMPERATURE,
            "max_tokens": config.LLM_NUM_PREDICT,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        print(f"[Doubao] 请求 {self.model}, messages={len(messages)}, timeout={timeout}s")
        t0 = time.time()
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
        except requests.exceptions.Timeout:
            msg = f"豆包请求超时 ({timeout}s), 检查板子网络是否连通 ark.cn-beijing.volces.com"
            _log("llm", f"❌ Doubao 超时: {msg}")
            raise RuntimeError(msg)
        except requests.exceptions.ConnectionError as e:
            msg = f"豆包连接失败: {e} (板子可能没联网或 DNS 解析不到火山引擎)"
            _log("llm", f"❌ Doubao 连接失败: {msg}")
            raise RuntimeError(msg)
        except Exception as e:
            msg = f"豆包请求异常: {e}"
            _log("llm", f"❌ Doubao 异常: {msg}")
            raise RuntimeError(msg)

        dt = round(time.time() - t0, 2)
        if resp.status_code != 200:
            raise RuntimeError(f"Doubao HTTP {resp.status_code}: {resp.text[:200]}")

        data = resp.json()
        choices = data.get("choices", [])
        if not choices:
            raise RuntimeError(f"Doubao 返回异常 (无 choices): {json.dumps(data, ensure_ascii=False)[:200]}")

        msg = choices[0].get("message", {})
        content = msg.get("content", "") or ""
        # 有些 thinking 模型会在 reasoning_content 里输出思维链, 用 content 就够了
        reasoning = msg.get("reasoning_content")
        if reasoning:
            print(f"[Doubao] reasoning_content 已忽略 ({len(reasoning)} chars)")

        raw_calls = msg.get("tool_calls") or []
        tool_calls = []
        for tc in raw_calls:
            func = tc.get("function", {})
            args_str = func.get("arguments", "{}")
            try:
                args = _json.loads(args_str)
            except Exception:
                args = {}
            tool_calls.append({"name": func.get("name", ""), "arguments": args})

        print(f"[Doubao] ← {len(content)} chars, {len(tool_calls)} tool_calls, {dt}s")
        return {"content": content, "tool_calls": tool_calls}


# ============================================================================
# 工厂
# ============================================================================

def create_llm_backend(backend: Optional[str] = None) -> LLMBackend:
    """根据配置创建后端"""
    backend = config.LLM_BACKEND if backend is None else backend
    if backend == "ollama":
        print(f"[LLM] Ollama, 模型: {config.OLLAMA_MODEL}")
        return OllamaBackend()

    if backend == "doubao":
        if not config.DOUBAO_API_KEY:
            print("[LLM] 警告: 未配置 DOUBAO_API_KEY, 对话会调用失败")
        return DoubaoBackend()

    raise ValueError(f"未知 LLM 后端: {backend}")

