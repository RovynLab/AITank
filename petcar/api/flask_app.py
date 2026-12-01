# -*- coding: utf-8 -*-
"""
api/flask_app.py — Flask Web API + 中控面板
============================================

面板页面:
  GET  / 或 /dashboard          → 中控面板 (静态页)

REST API:
  GET  /api/health              → 健康检查
  GET  /api/emotion?name=happy  → 设置表情
  GET  /api/emotions            → 可用表情列表
  GET  /api/chat?text=你好      → 大模型对话
  GET  /api/mood                → 查当前情感状态
  POST /api/base/move           → 底盘运动 {direction, duration}
  POST /api/base/speed          → 设置底盘速度 {speed: 0-255}
  POST /api/estop               → 急停 (底盘停 + 停止追踪)
  POST /api/ptz                 → 云台 {direction, delta}
  GET  /api/actions             → 宠物动作列表
  POST /api/action              → 播放宠物动作 {action}
  GET  /api/photo               → 拍照 (返回路径)
  GET  /api/photo/latest        → 最近一张照片 (图片)
  GET  /api/faces               → 查人脸
  GET  /api/video_feed          → MJPEG 实时视频流
  GET  /api/skills              → 技能列表 (name/desc/参数 schema)
  POST /api/skill/run           → 执行技能 {name, params}
  GET  /api/status              → 聚合状态 (心情/云台/底盘/系统/配置)
  GET  /api/config              → 面板配置项 (分组/当前值/是否需重启)
  POST /api/config              → 保存面板配置 {patch:{key:value}} 并热生效
  POST /api/config/reset        → 恢复 config.py / 环境变量默认值
  GET  /api/logs?n=50           → 最近事件日志
  POST /api/tts                 → TTS 试听 {text}
  POST /api/asr/once            → 启动一次 ASR 识别 (后台)
  GET  /api/asr/result          → 查 ASR 结果
"""

from __future__ import annotations

import sys
import os
import json
import time
import threading
from collections import deque
from typing import Any

# 三模式互斥管理器 (全局单例)
from petcar.core.mode import Mode, mode_mgr

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_START_TIME = time.time()


# ============================================================================
# 事件日志 (ring buffer)
# ============================================================================
class EventLog:
    """线程安全的最近事件记录，供面板日志控制台轮询"""

    def __init__(self, maxlen: int = 200):
        self._q: deque = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._seq = 0

    def add(self, kind: str, msg: str):
        with self._lock:
            self._seq += 1
            self._q.append({
                "id": self._seq,
                "ts": time.strftime("%H:%M:%S"),
                "kind": kind,
                "msg": str(msg)[:200],
            })

    def recent(self, n: int = 50) -> list:
        with self._lock:
            return list(self._q)[-n:]

    def clear(self):
        """清空日志 (面板点「清空」时调用)"""
        with self._lock:
            self._q.clear()
            self._seq = 0


# 模块级共享日志单例 —— VoiceIO / ChatAgent / ASR / TTS / LLM 全链路都往这里写
shared_log = EventLog()


# ============================================================================
# 系统状态小工具 (树莓派友好, 全部容错)
# ============================================================================
def _cpu_temp():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return round(int(f.read().strip()) / 1000.0, 1)
    except Exception:
        return None


def _sys_stats() -> dict:
    stats = {"cpu_percent": None, "mem_percent": None, "temp_c": _cpu_temp()}
    try:
        import psutil
        stats["cpu_percent"] = round(psutil.cpu_percent(interval=None), 1)
        stats["mem_percent"] = round(psutil.virtual_memory().percent, 1)
    except Exception:
        pass
    return stats


# ============================================================================
def create_app(chat=None, emotion=None, mecanum=None, ptz=None, camera=None,
               mood_engine=None, tts=None, asr=None, skill_manager=None,
               block_service=None, action_player=None, pid_tracker=None,
               voice=None,
               init_status_ref: dict | None = None,
               loading_html: str | None = None):
    """
    创建 Flask app。所有模块参数可选 (不传则对应 API 返回 503)。

    新增参数:
      init_status_ref  外部 init 状态 dict 的引用, 用于 /api/init 路由
                       和首页 ready gate (未 ready 时返回 loading 页)
      loading_html     未 ready 时首页返回的 HTML 字符串
    """
    try:
        from flask import Flask, request, jsonify, Response, send_file
    except ImportError:
        print("[Flask] Flask 未安装, API 不可用")
        return None

    from petcar import config
    from petcar.core import runtime_config

    # 独立启动 (非 petcar.main) 时也能加载面板保存的配置; 已加载则跳过
    runtime_config.load()

    app = Flask(__name__, static_folder=os.path.join(_HERE, "static"))
    app.secret_key = "petcar-panel-lock-v1"  # 固定签名 key, 重启后 token 全部失效→自然释放
    app.config["init_status"] = init_status_ref or {}
    app.config["modules"] = {
        "chat": chat, "emotion": emotion, "mecanum": mecanum, "ptz": ptz,
        "camera": camera, "mood_engine": mood_engine,
        "tts": tts, "asr": asr, "skill_manager": skill_manager,
        "block_service": block_service, "action_player": action_player,
        "voice": voice,
    }
    # 使用模块级共享日志单例
    shared_log.add("sys", "Flask 已启动")

    # ================================================================
    # 单控制者锁: 整个控制面板 + 积木只允许一个浏览器独占写操作
    # 只读接口 (status/logs/video_feed/faces/config GET) 放行
    # ================================================================
    import secrets as _secrets
    from flask import session as _flask_session

    _OWNER_LOCK = threading.Lock()
    _OWNER = {"token": None, "last_ts": 0.0, "evt": threading.Event()}
    _OWNER_HEARTBEAT_S = 30      # 心跳间隔
    _OWNER_TIMEOUT_S = 75        # 超过这个时间没心跳 → 自动释放 (前端发 claim 时也能抢占)

    # 写操作白名单 (POST 全部 + 以下 GET):
    # photo 会触发硬件拍照, track 是 PID 推送, color_cfg 是配置写入, detect 是写 annotator
    _OWNER_WRITE_METHODS = {"POST", "PUT", "DELETE", "PATCH"}
    _OWNER_WRITE_GET_PATHS = {
        "/api/photo",
        "/api/track", "/api/color_cfg", "/api/detect",
        "/api/emotion", "/api/chat",
    }
    # 这些端点永远放行 (claim/heartbeat 本身需要匿名访问; blocks/view 是只读查询)
    _OWNER_BYPASS_PATHS = {
        "/api/claim", "/api/heartbeat",
        "/api/health", "/api/init",
        "/api/status", "/api/logs",
        "/api/emotions", "/api/mood",
        "/api/faces", "/api/photo/latest",
        "/api/config", "/api/skills",
        "/api/video_feed",
        "/api/blocks/view",        # GET 只读查询, POST 时是写操作 (已被 _OWNER_WRITE_METHODS 覆盖)
        "/", "/dashboard", "/blocks", "/blocks/",
    }

    def _is_write_path(path, method):
        """判断当前请求是否是会动硬件/改状态的写操作"""
        # bypass 只对 GET 方法生效; 但 claim/heartbeat/takeover/mode 切换必须匿名可访问
        if path in ("/api/claim", "/api/heartbeat", "/api/mode"):
            return False  # POST 也放行, 否则鸡生蛋死循环
        if path in _OWNER_BYPASS_PATHS and method == "GET":
            return False
        if method in _OWNER_WRITE_METHODS:
            return True
        if path in _OWNER_WRITE_GET_PATHS and method == "GET":
            return True
        return False

    def _ensure_owner():
        """如果当前请求不是 owner, 返回 stolen 错误 dict; 否则 None"""
        # 先处理心跳超时释放
        if _OWNER["token"] and (time.time() - _OWNER["last_ts"]) > _OWNER_TIMEOUT_S:
            with _OWNER_LOCK:
                if _OWNER["token"] and (time.time() - _OWNER["last_ts"]) > _OWNER_TIMEOUT_S:
                    _OWNER["token"] = None
                    _OWNER["evt"].set()
                    _OWNER["evt"] = threading.Event()

        my_token = _flask_session.get("panel_token")
        if not my_token:
            return {"error": "no_session", "msg": "未建立会话, 请先访问 / 页面"}
        if not _OWNER["token"]:
            return {"error": "not_claimed", "msg": "尚未被任何浏览器接管"}
        if my_token != _OWNER["token"]:
            return {
                "error": "controller_stolen",
                "msg": "此面板已被其他浏览器接管, 当前浏览器为只读模式",
            }
        return None

    @app.before_request
    def _owner_gate():
        import flask
        path = flask.request.path.rstrip("/") or "/"
        method = flask.request.method
        if not _is_write_path(path, method):
            return None  # 放行
        err = _ensure_owner()
        if err is not None:
            # controller_stolen → 403; 其他 → 401
            status = 403 if err.get("error") == "controller_stolen" else 401
            return jsonify(err), status
        return None

    # 三模式互斥拦截: 把不属于当前模式的写操作路由拒掉
    # 注意: 只拦写操作 (POST/PUT/DELETE), GET 全部放行 —— 这样日志/状态/配置查看不受模式限制
    _MODE_BLOCKED_PREFIXES = {
        Mode.PANEL: (),  # panel 下所有写操作放行
        Mode.BLOCK: ("/api/base/", "/api/emotion", "/api/skill/run", "/api/estop",
                     "/api/ptz", "/api/action", "/api/voice_test", "/api/asr/once"),
        Mode.VOICE: ("/api/base/", "/api/emotion", "/api/skill/run", "/api/ptz",
                     "/api/action", "/api/blocks/"),
    }

    @app.before_request
    def _mode_gate():
        import flask
        if flask.request.method == "GET":
            return None  # GET 全放行
        path = flask.request.path.rstrip("/") or "/"
        cur_mode = mode_mgr.mode
        blocked = _MODE_BLOCKED_PREFIXES.get(cur_mode, ())
        for prefix in blocked:
            if path.startswith(prefix.rstrip("/")):
                return jsonify({
                    "ok": False,
                    "error": "mode_restricted",
                    "mode": cur_mode.value,
                    "note": f"当前是 {cur_mode.value} 模式, 该接口在本模式下不可用, 请先切换到对应模式",
                }), 403
        return None

    @app.route("/api/claim")
    def claim_api():
        """当前浏览器抢占为控制者。重复调用只更新心跳, 不踢自己。"""
        my_token = _flask_session.get("panel_token")
        if not my_token:
            my_token = _secrets.token_hex(16)
            _flask_session["panel_token"] = my_token
        stolen = False
        prev_owner = None
        with _OWNER_LOCK:
            if _OWNER["token"] and _OWNER["token"] != my_token:
                prev_owner = _OWNER["token"]
                stolen = True
            _OWNER["token"] = my_token
            _OWNER["last_ts"] = time.time()
            _OWNER["evt"].set()        # 唤醒等待被踢的旧 owner
            _OWNER["evt"] = threading.Event()
        if stolen:
            shared_log.add("sys", "控制面板已被新浏览器接管")
        return jsonify({
            "ok": True,
            "token": my_token,
            "is_owner": True,
            "stolen": stolen,  # True 表示刚才踢掉了别人
        })

    @app.route("/api/heartbeat")
    def heartbeat_api():
        """控制者心跳, 续租 owner 身份。"""
        my_token = _flask_session.get("panel_token")
        if not my_token:
            return jsonify({"ok": False, "error": "no_session"}), 401
        with _OWNER_LOCK:
            if _OWNER["token"] != my_token:
                return jsonify({"ok": False, "error": "controller_stolen"}), 403
            _OWNER["last_ts"] = time.time()
        return jsonify({"ok": True})

    # 从 app.config 热取模块（支持 lazy 启动后注入）
    def _mod(name):
        """每次调用都从 app.config 取，所以外部 app.config["modules"]=new_m 后立即生效"""
        return app.config.get("modules", {}).get(name)

    # ---- /api/init ----
    if init_status_ref is not None:
        @app.route("/api/init")
        def init_api():
            return jsonify(dict(init_status_ref))  # 拷贝返回, 防止外部修改

    # 前端视图锁: 积木页视频活跃时告诉中控面板暂停自己的视频 (省带宽/CPU)
    # 积木页进入 → POST /api/blocks/view/enter; 离开 → /exit
    app.config["blocks_video_active"] = False

    def _blocks_busy():
        """积木程序运行时, 手动运动控制让位, 只保留急停和只读接口"""
        return bool(_mod("block_service") and _mod("block_service").is_running())

    def _cancel_action():
        """手动控制前先中断正在播放的宠物动作, 避免两条指令抢底盘"""
        ap = _mod("action_player")
        if ap is not None and ap.is_busy():
            try:
                ap.stop()
            except Exception:
                pass

    # 面板配置 → 运行中模块的热应用 (需重启项不在内)
    _LLM_KEYS = {"llm_backend", "ollama_host", "ollama_model", "doubao_api_key",
                 "doubao_model", "llm_temperature", "llm_num_predict", "llm_timeout"}
    _TTS_KEYS = {"tts_mode", "tts_voice", "tts_pitch", "tts_device",
                 "piper_pitch", "edge_timeout"}

    def _apply_runtime(changed):
        hot = set(changed or [])
        _chat, _tts, _asr = _mod("chat"), _mod("tts"), _mod("asr")
        if _chat is not None and (hot & (_LLM_KEYS | {"pet_name", "personality"})):
            _chat.apply_config(rebuild_backend=bool(hot & _LLM_KEYS))
        if _tts is not None and (hot & _TTS_KEYS):
            _tts.apply_config()
        if _asr is not None and "asr_device" in hot:
            _asr.apply_config()

    # ASR 一次性识别任务状态
    asr_job = {"running": False, "result": None, "done": False}
    voice_job = {"running": False, "done": False, "stage": "idle"}

    # 检测标注注册表: 每个检测器独立开关 (复选), 视频流只画已开启的框。
    # detect 返回 [(x, y, w, h, score[, text]), ...] 原图坐标,
    # 第 6 项可选, 用于覆盖框上的文字 (手势识别等需要动态标签)
    annotators = {}
    try:
        from ..drivers.detectors import (get_detector, detect_tennis_ball,
                                         detect_motion, detect_color)
        from ..drivers.gesture import GestureDetector
        from ..core import color_cfg as cc
        _motion_state = {}
        _gesture = GestureDetector(log=lambda msg: shared_log.add("sys", msg))
        # Keep the frame itself alive: NumPy/Python can recycle id(frame).
        # A new frame always receives fresh coordinates; annotators sharing
        # the same frame reuse a single inference. Serialize the TFLite engine.
        _dnn_cache = {"m": "uninit", "frame": None, "raw": []}
        _dnn_lock = threading.Lock()

        def _dnn_all(frame):
            with _dnn_lock:
                c = _dnn_cache
                if c["m"] == "uninit":
                    try:
                        c["m"] = get_detector(log=lambda msg: shared_log.add("sys", msg))
                    except Exception as e:
                        c["m"] = None
                        shared_log.add("sys", f"检测器不可用: {e}")
                if c["m"] is None:
                    return []
                if frame is c["frame"]:
                    return c["raw"]
                try:
                    raw = c["m"].detect(frame)
                except Exception:
                    raw = []
                c["frame"], c["raw"] = frame, raw
                return raw

        def _dnn(classes):
            def fn(frame):
                return [(x, y, w, h, s) for x, y, w, h, s, cid in
                        _dnn_all(frame) if cid in classes]
            return fn

        _generic_ball = _dnn({32})

        def _tennis_with_fallback(frame):
            # The tennis option should use the dedicated detector first.
            balls = detect_tennis_ball(frame)
            if balls:
                return [tuple(ball[:5]) for ball in balls]
            return _generic_ball(frame)

        annotators.update({
            # COCO: 0=person 14=bird 15=cat 16=dog 32=sports ball 39=bottle 41=cup 62=tv
            "person": {"label": "人", "tag": "person", "color": (0, 200, 255),
                       "enabled": False, "detect": _dnn({0})},
            "pet":    {"label": "宠物", "tag": "pet", "color": (255, 120, 0),
                       "enabled": False, "detect": _dnn({14, 15, 16})},
            "cup":    {"label": "水杯", "tag": "cup", "color": (0, 120, 255),
                       "enabled": False, "detect": _dnn({39, 41})},
            "ball":   {"label": "网球", "tag": "ball", "color": (0, 255, 255),
                       "enabled": False, "detect": _tennis_with_fallback},
            "tv":     {"label": "屏幕", "tag": "tv", "color": (200, 0, 255),
                       "enabled": False, "detect": _dnn({62, 63, 67})},
            # 传统视觉 (无模型, 秒开)
            "tennis": {"label": "网球·色", "tag": "tennis", "color": (60, 220, 60),
                       "enabled": False, "detect": lambda f: [(x, y, w, h, s) for x, y, w, h, s, _ in detect_tennis_ball(f)]},
            "motion": {"label": "运动", "tag": "motion", "color": (255, 255, 0),
                       "enabled": False, "detect": lambda f: [(x, y, w, h, s) for x, y, w, h, s, _ in detect_motion(f, _motion_state)]},
            # P1 颜色识别 (HSV 可调), 也是 P2 颜色追踪的目标源
            "color": {"label": "颜色", "tag": "color", "color": (0, 220, 220),
                      "enabled": False,
                      "detect": lambda f: [(x, y, w, h, s) for x, y, w, h, s, _ in detect_color(f, cc.get_custom())]},
            # 手势识别 (点击即开始), 框上叠加手势结果
            "gesture": {"label": "手势识别", "tag": "gesture",
                        "color": (255, 0, 200), "enabled": False,
                        "detect": _gesture.detect},
        })
    except Exception as e:
        shared_log.add("sys", f"检测器注册失败: {e}")

    # P2 PID 追踪器 (人脸 / 颜色积木) — 用 main.py 注入的唯一实例
    if pid_tracker is None and camera and ptz:
        try:
            from ..core.pid_tracker import PIDTracker
            pid_tracker = PIDTracker(camera, ptz)
        except Exception as e:
            shared_log.add("sys", f"PID 追踪器初始化失败: {e}")

    # ========== /api/track (PID 追踪) ==========
    @app.route("/api/track", methods=["GET", "POST"])
    def track_api():
        if pid_tracker is None:
            return jsonify({"ok": False, "note": "追踪器不可用"}), 503
        if request.method == "POST":
            d = request.get_json(silent=True) or {}
            action = d.get("action")
            if action == "start":
                if _blocks_busy():
                    return jsonify({"ok": False, "error": "程序正在运行, 请先停止"}), 409
                if d.get("target") == "color":
                    pid_tracker.set_target_color(d.get("color_key") or "custom")
                pid_tracker.set_params(kp=d.get("kp"), ki=d.get("ki"),
                                       kd=d.get("kd"), target=d.get("target"))
                pid_tracker.start()
            elif action == "stop":
                pid_tracker.stop()
            elif action == "params":
                if d.get("target") == "color" and d.get("color_key"):
                    pid_tracker.set_target_color(d.get("color_key"))
                pid_tracker.set_params(kp=d.get("kp"), ki=d.get("ki"),
                                       kd=d.get("kd"), target=d.get("target"))
        return jsonify({"ok": True, **pid_tracker.status()})

    # ========== /api/color_cfg (颜色识别 HSV 唯一数据源) ==========
    @app.route("/api/color_cfg", methods=["GET", "POST"])
    def color_cfg_api():
        try:
            from ..core import color_cfg as cc
        except Exception:
            cc = None
        if request.method == "POST" and cc:
            d = request.get_json(silent=True) or {}
            updates = {k: d[k] for k in ("h_min", "h_max", "s_min", "s_max",
                                          "v_min", "v_max") if k in d}
            if updates:
                cc.set_custom(updates)
                shared_log.add("sys", "颜色识别参数已更新")
        if cc:
            return jsonify({
                "custom": cc.get_custom(),
                "presets": {k: {"label": v["label"],
                                "h_min": v["h_min"], "h_max": v["h_max"],
                                "s_min": v["s_min"], "s_max": v["s_max"],
                                "v_min": v["v_min"], "v_max": v["v_max"]}
                            for k, v in cc.COLOR_PRESETS.items()},
            })
        return jsonify({
            "custom": {"h_min": 25, "h_max": 45, "s_min": 90, "s_max": 255,
                       "v_min": 90, "v_max": 255},
            "presets": {},
        })
    if camera:
        annotators["face"] = {
            "label": "人脸",
            "tag": "face",
            "color": (0, 255, 140),
            "enabled": False,
            "detect": lambda frame: [
                (int(cx - w / 2), int(cy - h / 2), int(w), int(h), float(score))
                for cx, cy, w, h, score in camera.detect_faces(frame)
            ],
        }
        annotators["tennis"] = {
            "label": "网球",
            "tag": "tennis",
            "color": (0, 220, 255),
            "enabled": False,
            "detect": lambda frame: [
                (int(b[0]), int(b[1]), int(b[2]), int(b[3]), 1.0)
                for b in (_detect_tennis(frame) if _detect_tennis else [])
            ],
        }
        annotators["color"] = {
            "label": "颜色",
            "tag": "color",
            "color": (0, 220, 220),
            "enabled": False,
            # detect 返回 [(x,y,w,h,score,label)] — label 是具体颜色名
            "detect": lambda frame: _detect_color_with_label(frame),
        }
        # 颜色 key → 中文名映射
        _color_label_map = {
            "red": "红色", "orange": "橙色", "yellow": "黄色",
            "green": "绿色", "cyan": "青色", "blue": "蓝色",
            "purple": "紫色", "custom": "自定义",
        }

        def _detect_color_with_label(frame):
            """颜色 annotator: 返回带 label 的检测结果。
            积木运行时 → 只检测积木指定颜色, 每个框带颜色名;
            面板手动开启时 → 检测面板 custom 颜色, 标签为 "自定义"。"""
            # 1) 积木运行中 → 按 needed_colors 过滤
            needed = set()
            if block_service is not None and block_service.is_running():
                runner = getattr(block_service, '_runner', None)
                if runner is not None:
                    needed = set((runner.ir or {}).get("used_colors") or [])

            if needed:
                # 分别检测每个需要的颜色 key
                from ..drivers.detectors import detect_color
                import cv2
                hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
                results = []
                for key in needed:
                    cfg = cc.get_cfg(key)
                    boxes = detect_color(frame, cfg, hsv=hsv)
                    for x, y, w, h, s, _ in boxes:
                        label = _color_label_map.get(key, key)
                        results.append((int(x), int(y), int(w), int(h), float(s), label))
                return results

            # 2) 面板模式 → 用 PerceptionCache (已过滤 needed_colors = {custom})
            boxes = _recent_color_boxes()
            if boxes:
                return [(int(b["box"][0]), int(b["box"][1]),
                         int(b["box"][2]), int(b["box"][3]), float(b["area"]),
                         b.get("label", "自定义"))
                        for b in boxes]
            # 3) 兜底 → 面板 custom HSV 实时检测
            try:
                from ..drivers.detectors import detect_color
                return [(int(x), int(y), int(w), int(h), float(s), "自定义")
                        for x, y, w, h, s, _ in detect_color(frame, cc.get_custom())]
            except Exception:
                return []

        def _recent_color_boxes():
            """从 PerceptionCache 拿最近颜色块位置 + 颜色 label。
            积木运行时 needed_colors 里的颜色; 否则所有可见颜色。"""
            try:
                if block_service is None: return []
                cache = getattr(block_service, 'runtime', None)
                cache = getattr(cache, 'perception', None)
                if cache is None: return []
                snap = cache.snapshot()
                out = []
                colors = snap.get('colors', {}) if snap else {}
                for key, info in colors.items():
                    if info.get('visible') and info.get('box'):
                        out.append({
                            'box': info['box'],
                            'area': info.get('area', 0),
                            'label': _color_label_map.get(key, key),
                        })
                return out
            except Exception:
                return []
        def _detect_tennis(frame):
            try:
                from ..drivers.detectors import detect_tennis_ball
                return detect_tennis_ball(frame) or []
            except Exception:
                return []

    # ========== /api/detect ==========
    @app.route("/api/detect", methods=["GET", "POST"])
    def detect_api():
        if request.method == "POST":
            data = request.get_json(silent=True) or {}
            name = data.get("name", "")
            if name in annotators:
                a = annotators[name]
                enabled = data.get("enabled")
                a["enabled"] = (not a["enabled"]) if enabled is None else bool(enabled)
                shared_log.add("sys", f"标注[{a['label']}] {'开' if a['enabled'] else '关'}")
        def css(c):
            b, g, r = c
            return f"#{r:02x}{g:02x}{b:02x}"
        return jsonify({"detectors": [
            {"name": k, "label": v["label"], "enabled": v["enabled"],
             "color": css(v["color"])}
            for k, v in annotators.items()
        ]})

    # ========== /api/health ==========
    @app.route("/api/health")
    def health():
        return jsonify({"ok": True, "time": time.time()})

    # ========== /api/debug/perception (临时诊断, 不做 owner 检查) ==========
    @app.route("/api/debug/perception")
    def debug_perception():
        snap = {}
        needed = []
        running = False
        if block_service is not None:
            bs = block_service
            running = bs.is_running()
            if running:
                snap = bs.runtime.perception.snapshot()
                needed = list(bs.runtime.perception.needed_colors())
        return jsonify({
            "block_service_running": running,
            "needed_colors": needed,
            "snapshot": snap,
        })

    # ========== /api/blocks/view (前端视图锁) ==========
    # 积木页视频活跃 → 中控面板自动关闭自己的视频, 省带宽/CPU
    @app.route("/api/blocks/view", methods=["GET", "POST"])
    def blocks_view_api():
        if request.method == "POST":
            data = request.get_json(silent=True) or {}
            action = data.get("action", "enter")
            if action == "enter":
                app.config["blocks_video_active"] = True
            elif action == "exit":
                app.config["blocks_video_active"] = False
        return jsonify({"blocks_video_active": app.config.get("blocks_video_active", False)})

    # ========== /api/emotion ==========
    @app.route("/api/emotion", methods=["GET", "POST"])
    def set_emotion():
        if request.method == "POST":
            data = request.get_json(silent=True) or {}
            name = data.get("name", "neutral")
            duration = float(data.get("duration", 0))
        else:
            name = request.args.get("name", "neutral")
            duration = float(request.args.get("duration", 0))
        if emotion:
            emotion.set_emotion(name, duration=duration)
        shared_log.add("emotion", f"设置表情 {name}")
        return jsonify({"emotion": name, "duration": duration})

    # ========== /api/emotions ==========
    @app.route("/api/emotions")
    def list_emotions():
        try:
            from petcar.drivers.oled import ALL_EMOTIONS
            return jsonify({"emotions": ALL_EMOTIONS})
        except Exception:
            return jsonify({"emotions": ["neutral", "happy", "sad", "angry",
                                         "surprised", "sleepy", "thinking"]})

    def _speak_before_action(text, mood):
        if emotion:
            emotion.set_emotion(mood)
            emotion.start_speak(duration=max(2, len(text) * 0.15))
        tts.speak(text, mood)

    # ========== /api/chat ==========
    @app.route("/api/chat")
    def chat_api():
        text = request.args.get("text", "").strip()
        speak_flag = request.args.get("speak", "1") in ("1", "true", "yes")
        if not text:
            return jsonify({"error": "text 必填"}), 400
        if chat:
            resp = chat.chat(text, before_action=_speak_before_action if tts and speak_flag else None)
            # 同步表情 + 异步 TTS 出声
            if emotion and resp.emotion:
                emotion.set_emotion(resp.emotion)
                if resp.reply and speak_flag and not resp.reply_spoken:
                    emotion.start_speak(duration=max(2, len(resp.reply) * 0.15))
            if tts and resp.reply and speak_flag and not resp.reply_spoken:
                threading.Thread(
                    target=tts.speak,
                    args=(resp.reply, resp.emotion),
                    daemon=True,
                ).start()
            shared_log.add("chat", f"Q: {text[:30]} → {resp.reply[:30]}")
            return jsonify({
                "reply": resp.reply,
                "emotion": resp.emotion,
                "tools_called": resp.tools_called,
                "spoke": bool(tts and speak_flag),
            })
        return jsonify({
            "reply": f"(ChatAgent 未配置) {text}",
            "emotion": "neutral",
            "tools_called": [],
            "spoke": False,
        })

    # ========== /api/mood ==========
    @app.route("/api/mood")
    def mood_api():
        if mood_engine:
            s = mood_engine.get_state()
            return jsonify({
                "valence": round(s.valence, 3),
                "arousal": round(s.arousal, 3),
                "intensity": round(s.intensity, 3),
                "emotion": s.to_emotion(),
            })
        return jsonify({"emotion": "neutral", "note": "mood_engine 未连接"})

    # ========== /api/base/move ==========
    @app.route("/api/base/move", methods=["POST", "GET"])
    def base_move():
        if _blocks_busy():
            return jsonify({"ok": False, "error": "程序正在运行, 请先停止"}), 409
        _cancel_action()
        if request.method == "GET":
            direction = request.args.get("direction", "forward")
            duration = float(request.args.get("duration", 2))
        else:
            data = request.get_json(silent=True) or {}
            direction = data.get("direction", "forward")
            duration = float(data.get("duration", 2))

        if mecanum:
            mecanum.move_for_duration(direction, duration)
        shared_log.add("move", f"{direction} {duration}s")
        return jsonify({"direction": direction, "duration": duration})

    # ========== /api/base/speed ==========
    @app.route("/api/base/speed", methods=["POST"])
    def base_speed():
        if _blocks_busy():
            return jsonify({"ok": False, "error": "程序正在运行, 请先停止"}), 409
        data = request.get_json(silent=True) or {}
        speed = int(data.get("speed", config.MOTOR_NORMAL_SPEED))
        if mecanum:
            mecanum.set_speed(speed)
            speed = mecanum.normal_speed
        shared_log.add("move", f"速度设为 {speed}")
        return jsonify({"speed": speed})

    # ========== /api/estop ==========
    @app.route("/api/estop", methods=["POST", "GET"])
    def estop():
        if block_service is not None:
            try:
                block_service.stop(estop=True)
            except Exception:
                pass
        _cancel_action()
        if mecanum:
            mecanum.stop()
        if camera:
            try:
                camera.stop_face_tracking()
            except Exception:
                pass
        shared_log.add("sys", "急停!")
        return jsonify({"ok": True, "stopped": True})

    # ========== /api/ptz ==========
    @app.route("/api/ptz", methods=["POST", "GET"])
    def ptz_api():
        if _blocks_busy():
            return jsonify({"ok": False, "error": "程序正在运行, 请先停止"}), 409
        _cancel_action()
        if request.method == "GET":
            direction = request.args.get("direction", "center")
            delta = float(request.args.get("delta", 10))
        else:
            data = request.get_json(silent=True) or {}
            direction = data.get("direction", "center")
            delta = float(data.get("delta", 10))

        if ptz:
            if direction == "up": ptz.look_up(delta)
            elif direction == "down": ptz.look_down(delta)
            elif direction == "left": ptz.look_left(delta)
            elif direction == "right": ptz.look_right(delta)
            else: ptz.look_center()
            shared_log.add("ptz", f"{direction} Δ{delta} → H{ptz.h_cur:.0f} V{ptz.v_cur:.0f}")
            return jsonify({"direction": direction, "delta": delta,
                            "h": ptz.h_cur, "v": ptz.v_cur})
        return jsonify({"direction": direction, "delta": delta})

    # ========== /api/actions ==========
    @app.route("/api/actions")
    def actions_list():
        from ..skills.express import list_actions
        return jsonify({
            "actions": list_actions(),
            "busy": bool(action_player and action_player.is_busy()),
            "current": action_player.current if action_player else None,
        })

    # ========== /api/action ==========
    @app.route("/api/action", methods=["POST", "GET"])
    def action_api():
        if _blocks_busy():
            return jsonify({"ok": False, "error": "程序正在运行, 请先停止"}), 409
        if action_player is None:
            return jsonify({"ok": False, "error": "动作播放器未连接"}), 503

        if request.method == "GET":
            name = request.args.get("action") or request.args.get("name") or "nod"
        else:
            data = request.get_json(silent=True) or {}
            name = data.get("action") or data.get("name") or "nod"
        name = str(name).strip().lower()

        from ..skills.express import ACTIONS, action_duration
        if name == "stop":
            action_player.stop()
            shared_log.add("action", "停止动作")
            return jsonify({"ok": True, "action": "stop"})

        meta = ACTIONS.get(name)
        if meta is None:
            return jsonify({
                "ok": False,
                "error": f"未知动作: {name}",
                "actions": list(ACTIONS),
            }), 400

        action_player.play(name)
        shared_log.add("action", f"{meta['label']} ({name})")
        return jsonify({
            "ok": True,
            "action": name,
            "label": meta["label"],
            "emotion": meta["emotion"],
            "duration": action_duration(meta["steps"]),
        })

    # ========== /api/photo ==========
    @app.route("/api/photo")
    def photo_api():
        if camera:
            path = camera.take_photo()
            shared_log.add("photo", f"拍照 → {os.path.basename(path) if path else '失败'}")
            return jsonify({"path": path})
        return jsonify({"path": None, "note": "camera 未连接"})

    # ========== /api/photo/latest ==========
    @app.route("/api/photo/latest")
    def photo_latest():
        try:
            files = [os.path.join(config.PHOTO_DIR, f)
                     for f in os.listdir(config.PHOTO_DIR)
                     if f.lower().endswith((".jpg", ".jpeg", ".png"))]
            if not files:
                return jsonify({"error": "还没有照片"}), 404
            return send_file(max(files, key=os.path.getmtime))
        except Exception as e:
            return jsonify({"error": str(e)}), 404

    # ========== /api/faces ==========
    @app.route("/api/faces")
    def faces_api():
        if camera:
            faces = camera.detect_faces()
            simple = [{"cx": f[0], "cy": f[1], "w": f[2], "h": f[3], "score": round(f[4], 2)} for f in faces]
            return jsonify({"count": len(faces), "faces": simple})
        return jsonify({"count": 0})

    # ========== /api/video_feed (MJPEG) ==========
    # 多路并发策略: 主面板 + Voice 遮罩层各自独立请求, 互不影响.
    # CameraDriver.latest_frame() 线程安全, 多路消费者只读副本, 无锁竞争.
    # camera.close() 时通过全局 _camera_closed_event 让所有活跃流立即退出.
    _camera_closed_event = threading.Event()  # camera.close() 时 set, 让所有 gen() 退出
    _feed_timeout_logged = False              # 摄像头关闭期间是否已打过超时日志

    @app.route("/api/video_feed")
    def video_feed():
        nonlocal _feed_timeout_logged
        if camera is None:
            return jsonify({"error": "camera 未连接"}), 503

        # 每次新请求都清掉全局关闭信号 (意味着用户又打开/重连摄像头了)
        _camera_closed_event.clear()

        def gen():
            import cv2
            nonlocal _feed_timeout_logged
            # 摄像头是懒打开的: 视频流请求时确保已打开
            if not getattr(camera, "is_open", camera.cap is not None):
                try:
                    camera.open()
                except Exception as e:
                    shared_log.add("sys", f"摄像头打开失败: {e}")
            _feed_timeout_logged = False
            last_frame_at = time.time()
            try:
                while True:
                    # camera.close() 被调 → 全局事件 set → 所有流立即退出
                    if _camera_closed_event.is_set():
                        return
                    frame = camera.latest_frame() if hasattr(camera, "latest_frame") else None
                    if frame is None:
                        # 长时间无帧 (摄像头被关/采集线程异常): 断开让前端重连
                        if time.time() - last_frame_at > 15:
                            if not _feed_timeout_logged:
                                shared_log.add("sys", "视频流无帧超时, 断开等待前端重连")
                                _feed_timeout_logged = True
                            return
                        time.sleep(0.2)
                        continue
                    # 有帧 → 重置超时日志标记
                    if _feed_timeout_logged:
                        _feed_timeout_logged = False
                    last_frame_at = time.time()
                    # 画框: 已开启的检测标注 + 积木运行自动启用 + PID 追踪目标
                    try:
                        # 积木跑起来自动启用对应 annotator（程序用到 face/tennis/color）
                        program_auto = set()
                        if block_service is not None and block_service.is_running():
                            program_auto.update(block_service.program_annotator_keys())
                        track_box = (pid_tracker.last_box if pid_tracker
                                     and pid_tracker.running else None)
                        active = []
                        for a in annotators.values():
                            if a["enabled"]:
                                active.append(a)
                            elif a.get("tag") in program_auto:
                                active.append(a)
                        if active or track_box:
                            frame = frame.copy()
                            # Run all detectors before drawing, so later models
                            # cannot see boxes painted by earlier annotators.
                            detected = [(a, list(a["detect"](frame))) for a in active]
                            for a, boxes in detected:
                                for det in boxes:
                                    x, y, w, h, score = det[:5]
                                    text = (det[5] if len(det) > 5 and det[5]
                                            else a["tag"])
                                    cv2.rectangle(frame, (x, y), (x + w, y + h), a["color"], 2)
                                    cv2.putText(frame, f"{text} {score:.2f}",
                                                (x, max(12, y - 6)),
                                                cv2.FONT_HERSHEY_SIMPLEX, 0.45, a["color"], 1)
                            if track_box:
                                x, y, w, h = track_box
                                c_red = (60, 60, 255)
                                cv2.rectangle(frame, (x - 3, y - 3), (x + w + 3, y + h + 3), c_red, 3)
                                cv2.circle(frame, (x + w // 2, y + h // 2), 5, c_red, -1)
                                cv2.putText(frame, "TRACK", (x, max(14, y - 10)),
                                            cv2.FONT_HERSHEY_SIMPLEX, 0.6, c_red, 2)
                    except Exception as e:
                        import traceback
                        shared_log.add("sys", f"视频流 annotator 异常: {e}")
                        shared_log.add("sys", traceback.format_exc()[:300])
                    try:
                        ok, jpg = cv2.imencode(".jpg", frame,
                                               [cv2.IMWRITE_JPEG_QUALITY, 70])
                    except Exception:
                        continue
                    if not ok:
                        continue
                    yield (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                           + jpg.tobytes() + b"\r\n")
                    time.sleep(1.0 / 15)   # 上限 15fps, 省 CPU
            except GeneratorExit:
                # 客户端断开连接 (浏览器关闭 img / 页面切换) — 正常退出, 不用打日志
                return

        return Response(gen(),
                        mimetype="multipart/x-mixed-replace; boundary=frame")

    # ========== /api/camera/open /close ==========
    @app.route("/api/camera/open", methods=["POST"])
    def camera_open():
        if camera is None:
            return jsonify({"ok": False, "open": False, "note": "camera 未连接"}), 503
        _camera_closed_event.clear()   # 打开摄像头 → 清掉关闭信号 (活跃流可以继续)
        if not camera.is_open:
            ok = camera.open()
            shared_log.add("sys", "摄像头打开" if ok else "摄像头打开失败")
        return jsonify({"ok": camera.is_open, "open": camera.is_open})

    @app.route("/api/camera/close", methods=["POST"])
    def camera_close():
        nonlocal _feed_timeout_logged
        if camera is None:
            return jsonify({"ok": True, "open": False})
        # 关闭摄像头 → 让所有活跃视频流立即退出
        _camera_closed_event.set()
        camera.close()
        _feed_timeout_logged = False   # 下次重开摄像头重置
        shared_log.add("sys", "摄像头已关闭")
        return jsonify({"ok": True, "open": False})

    # ========== /api/skills ==========
    @app.route("/api/skills")
    def skills_list():
        if not skill_manager:
            return jsonify({"skills": []})
        skills = []
        for spec in skill_manager.list_tool_specs():
            fn = spec.get("function", {})
            skills.append({
                "name": fn.get("name"),
                "description": fn.get("description", ""),
                "parameters": fn.get("parameters", {}),
            })
        return jsonify({"skills": skills})

    # ========== /api/skill/run ==========
    @app.route("/api/skill/run", methods=["POST"])
    def skill_run():
        if not skill_manager:
            return jsonify({"ok": False, "result": "SkillManager 未连接"}), 503
        data = request.get_json(silent=True) or {}
        name = data.get("name", "")
        params = data.get("params", {}) or {}
        if not isinstance(params, dict):
            return jsonify({"ok": False, "result": "params 必须是对象"}), 400

        t0 = time.time()
        try:
            result = skill_manager.execute(name, **params)
            ok = not str(result).startswith(("执行出错", "参数不对", "抱歉"))
        except Exception as e:
            result, ok = f"执行异常: {e}", False
        dt = round((time.time() - t0) * 1000)
        shared_log.add("skill", f"{name}{params} → {str(result)[:40]} ({dt}ms)")
        return jsonify({"ok": ok, "result": str(result), "ms": dt})

    # ========== /api/status ==========
    @app.route("/api/status")
    def status():
        out: dict[str, Any] = {
            "ok": True,
            "uptime_s": round(time.time() - _START_TIME),
            "system": _sys_stats(),
        }
        # 心情
        if mood_engine:
            s = mood_engine.get_state()
            out["mood"] = {
                "valence": round(s.valence, 3),
                "arousal": round(s.arousal, 3),
                "intensity": round(s.intensity, 3),
                "emotion": s.to_emotion(),
            }
        # 表情 (实际显示中的)
        if emotion:
            try:
                out["emotion_display"] = emotion.get_emotion()
            except Exception:
                pass
        # 云台
        if ptz:
            out["ptz"] = {"h": round(ptz.h_cur, 1), "v": round(ptz.v_cur, 1)}
        # 底盘
        if mecanum:
            out["base"] = {
                "speed": mecanum.normal_speed,
                "command": getattr(mecanum, "current_command", None),
            }
        # 动作
        if action_player is not None:
            out["action"] = {
                "busy": action_player.is_busy(),
                "name": action_player.current,
            }
        # 摄像头
        if camera:
            out["camera"] = {
                "open": bool(getattr(camera, "is_open", camera.cap is not None)),
                "tracking": bool(getattr(camera, "tracking", False)),
                "width": camera.width, "height": camera.height,
            }
        # 配置
        llm_model_name = (
            config.DOUBAO_MODEL if config.LLM_BACKEND == "doubao"
            else config.OLLAMA_MODEL
        )
        out["config"] = {
            "llm_backend": config.LLM_BACKEND,
            "llm_model": llm_model_name,
            "doubao_key_set": bool(config.DOUBAO_API_KEY),
            "asr_mode": getattr(asr, "mode", "whisper"),
            "tts_mode": config.TTS_MODE,
            "pet_name": config.PET_NAME,
        }
        # 语音驱动实际模式 (与配置值可能不同)
        out["voice"] = {"asr": getattr(asr, "mode", None),
                        "tts": getattr(tts, "mode", None)}
        return jsonify(out)

    # ========== /api/logs ==========
    @app.route("/api/logs")
    def logs_api():
        n = int(request.args.get("n", 50))
        return jsonify({"logs": shared_log.recent(n)})

    # ========== /api/config ==========
    @app.route("/api/config", methods=["GET"])
    def config_get():
        return jsonify({"ok": True, **runtime_config.snapshot()})

    @app.route("/api/config", methods=["POST"])
    def config_post():
        data = request.get_json(silent=True) or {}
        patch = data.get("patch", data)
        try:
            result = runtime_config.update(patch)
        except Exception as e:
            return jsonify({"ok": False, "note": str(e)}), 400

        _apply_runtime(result["changed"])
        if result["changed"]:
            shared_log.add("sys", f"配置已更新: {', '.join(result['changed'])}")
        if result["restart"]:
            shared_log.add("sys", f"需重启生效: {', '.join(result['restart'])}")
        return jsonify({"ok": not result["errors"], **result,
                        "groups": runtime_config.GROUPS,
                        "fields": runtime_config.snapshot()["fields"]})

    @app.route("/api/config/reset", methods=["POST"])
    def config_reset():
        try:
            snap = runtime_config.reset()
        except Exception as e:
            return jsonify({"ok": False, "note": str(e)}), 500
        _apply_runtime([f["key"] for f in snap["fields"]])
        shared_log.add("sys", "配置已恢复默认值")
        return jsonify({"ok": True, **snap})

    # ========== /api/llm_status (轻量 LLM 状态) ==========
    @app.route("/api/llm_status", methods=["GET"])
    def llm_status():
        """返回 LLM 后端状态 (进程是否存活 / 模型是否已加载)"""
        info = {
            "backend": config.LLM_BACKEND,
            "type": None,
            "alive": None,
            "model_loaded": None,
            "host": config.OLLAMA_HOST,
            "model": config.OLLAMA_MODEL,
            "doubao_key_set": bool(config.DOUBAO_API_KEY),
        }
        if chat and chat.backend:
            info["type"] = type(chat.backend).__name__
            # Ollama: 检测 HTTP 可达 + 模型加载标记
            if info["type"] == "OllamaBackend":
                info["alive"] = chat.backend._check_alive()
                info["model_loaded"] = getattr(chat.backend, "_model_loaded", False)
            else:
                # Doubao 等云端: 不做连通性检测, 由 llm_test 完成
                info["alive"] = True
                info["model_loaded"] = True
        return jsonify(info)

    # ========== /api/llm_ensure (手动触发 LLM 加载) ==========
    @app.route("/api/llm_ensure", methods=["POST"])
    def llm_ensure():
        """
        手动触发 LLM ensure_ready (切 VOICE 模式前可预加载)。
        成功后 Ollama 进程和模型都常驻内存, 直到 petcar 进程退出。
        """
        if not chat or not chat.backend:
            return jsonify({"ok": False, "error": "ChatAgent 未初始化"}), 503
        if type(chat.backend).__name__ != "OllamaBackend":
            return jsonify({"ok": True, "info": f"后端 {type(chat.backend).__name__} 无需本地加载"})

        t0 = time.time()
        def _progress(kind, msg):
            shared_log.add("llm", f"⏳ [{kind}] {msg}")

        ok = chat.ensure_backend_ready(progress_cb=_progress)
        dt = int((time.time() - t0) * 1000)
        return jsonify({
            "ok": ok,
            "ms": dt,
            "alive": chat.backend._check_alive(),
            "model_loaded": getattr(chat.backend, "_model_loaded", False),
        })

    # ========== /api/llm_test (一键测豆包连通性) ==========
    @app.route("/api/llm_test", methods=["POST", "GET"])
    def llm_test():
        """快速验证当前 LLM 后端是否可用, 最长等 35s"""
        from petcar.core.llm_backends import create_llm_backend
        t0 = time.time()
        info = {
            "backend": config.LLM_BACKEND,
            "doubao_model": config.DOUBAO_MODEL,
            "doubao_key_set": bool(config.DOUBAO_API_KEY),
            "ollama_host": config.OLLAMA_HOST,
        }
        try:
            backend = create_llm_backend()
            t1 = time.time()
            result = backend.chat(
                messages=[{"role": "user", "content": "ping, 回复 OK"}],
                tools=[],
            )
            dt = round(time.time() - t0, 2)
            return jsonify({
                "ok": True,
                "reply": result.get("content", "")[:60],
                "ms": int(dt * 1000),
                "backend_type": type(backend).__name__,
                **info,
            })
        except Exception as e:
            dt = round(time.time() - t0, 2)
            return jsonify({
                "ok": False,
                "error": str(e)[:200],
                "ms": int(dt * 1000),
                **info,
            }), 200  # 200 方便前端统一处理

    # ========== /api/system_test (四链路连通性诊断) ==========
    @app.route("/api/system_test", methods=["POST", "GET"])
    def system_test():
        """依次测试: ASR → LLM → TTS → Skills, 每步结果写入 EventLog + 返回 JSON"""
        import requests as _req

        _step_log_kind = {1: "asr", 2: "chat", 3: "tts", 4: "skill"}
        results = []

        def _log_step(r):
            icon = "✅" if r["ok"] else "❌"
            tag = _step_log_kind.get(r["step"], "sys")
            shared_log.add(tag, f"[诊断 {r['step']}/4] {icon} {r['name']} ({r['ms']}ms) {r['detail']}")

        # ── 1. ASR: 测 whisper_service health ──────────────────
        t0 = time.time()
        try:
            asr_drv = _mod("asr")
            if asr_drv is None:
                r = {"step": 1, "name": "ASR 语音识别", "ok": False,
                     "detail": "asr 模块未加载",
                     "ms": int((time.time() - t0) * 1000)}
            else:
                url = config.WHISPER_SERVICE_URL.rstrip("/") + "/health"
                r_ = _req.get(url, timeout=5)
                d = r_.json()
                ok = bool(d.get("ok") and d.get("loaded"))
                r = {"step": 1, "name": "ASR 语音识别", "ok": ok,
                     "detail": (f"whisper_service 就绪 model={d.get('model')} "
                                f"uptime={d.get('uptime')}s") if ok
                     else f"service 未就绪: {d}",
                     "ms": int((time.time() - t0) * 1000)}
        except Exception as e:
            r = {"step": 1, "name": "ASR 语音识别", "ok": False,
                 "detail": f"whisper_service 不可达: {e}",
                 "ms": int((time.time() - t0) * 1000)}
        results.append(r); _log_step(r)

        # ── 2. LLM: 测大模型对话 ──────────────────────────
        t0 = time.time()
        _LLM_TEST_TIMEOUT = 30   # 诊断单独超时, 避免 Ollama 冷启动卡死 180s
        try:
            chat_agent = _mod("chat")
            if chat_agent is None:
                r = {"step": 2, "name": "LLM 大模型", "ok": False,
                     "detail": "chat 模块未加载",
                     "ms": int((time.time() - t0) * 1000)}
            else:
                from concurrent.futures import ThreadPoolExecutor, TimeoutError as _FTimeout
                backend = chat_agent.backend
                _exec = ThreadPoolExecutor(max_workers=1)
                _fut = _exec.submit(backend.chat,
                    messages=[{"role": "user", "content": "ping, 回复 OK"}],
                    tools=[])
                try:
                    resp = _fut.result(timeout=_LLM_TEST_TIMEOUT)
                except _FTimeout:
                    r = {"step": 2, "name": "LLM 大模型", "ok": False,
                         "detail": f"{type(backend).__name__} 响应超时 ({_LLM_TEST_TIMEOUT}s), 请确认模型已加载",
                         "ms": int((time.time() - t0) * 1000)}
                    results.append(r); _log_step(r)
                    _exec.shutdown(wait=False)
                    return jsonify({"ok": False, "summary": "LLM 超时", "results": results})
                _exec.shutdown(wait=False)
                content = resp.get("content", "") or ""
                ok = bool(content)
                r = {"step": 2, "name": "LLM 大模型", "ok": ok,
                     "detail": f"{type(backend).__name__} → {content[:60] or '(空回复)'}",
                     "ms": int((time.time() - t0) * 1000)}
        except Exception as e:
            r = {"step": 2, "name": "LLM 大模型", "ok": False,
                 "detail": str(e)[:200],
                 "ms": int((time.time() - t0) * 1000)}
        results.append(r); _log_step(r)

        # ── 3. TTS: 测文本转语音 ──────────────────────────
        t0 = time.time()
        try:
            tts_mod = _mod("tts")
            if tts_mod is None:
                r = {"step": 3, "name": "TTS 语音合成", "ok": False,
                     "detail": "tts 模块未加载",
                     "ms": int((time.time() - t0) * 1000)}
            else:
                tts_type = type(tts_mod).__name__
                has_speak = hasattr(tts_mod, "speak") or hasattr(tts_mod, "speak_async")
                ok = bool(has_speak)
                detail_parts = [f"module={tts_type}"]
                if hasattr(tts_mod, "mode"):
                    detail_parts.append(f"mode={tts_mod.mode}")
                if hasattr(tts_mod, "voice") and tts_mod.voice:
                    detail_parts.append(f"voice={tts_mod.voice}")
                r = {"step": 3, "name": "TTS 语音合成", "ok": ok,
                     "detail": " ".join(detail_parts),
                     "ms": int((time.time() - t0) * 1000)}
        except Exception as e:
            r = {"step": 3, "name": "TTS 语音合成", "ok": False,
                 "detail": str(e)[:200],
                 "ms": int((time.time() - t0) * 1000)}
        results.append(r); _log_step(r)

        # ── 4. Skills: 测本地技能注册 ──────────────────────────
        t0 = time.time()
        try:
            sm = _mod("skill_manager")
            if sm is None:
                r = {"step": 4, "name": "Skills 本地技能", "ok": False,
                     "detail": "skill_manager 未加载",
                     "ms": int((time.time() - t0) * 1000)}
            else:
                tools = sm.list()
                ok = len(tools) > 0
                r = {"step": 4, "name": "Skills 本地技能", "ok": ok,
                     "detail": f"已注册 {len(tools)} 个: {', '.join(tools) if tools else '(无)'}",
                     "ms": int((time.time() - t0) * 1000)}
        except Exception as e:
            r = {"step": 4, "name": "Skills 本地技能", "ok": False,
                 "detail": str(e)[:200],
                 "ms": int((time.time() - t0) * 1000)}
        results.append(r); _log_step(r)

        all_ok = all(r["ok"] for r in results)
        passed = sum(r["ok"] for r in results)
        shared_log.add("sys", f"🔍 系统诊断完成: {'✅ 全部通过' if all_ok else '⚠️ 有失败'} ({passed}/4) — 看上方逐条结果")
        return jsonify({"ok": all_ok, "results": results,
                        "summary": f"{passed}/4 通过"})

    # ========== /api/tts ==========
    @app.route("/api/tts", methods=["POST"])
    def tts_api():
        data = request.get_json(silent=True) or {}
        text = (data.get("text") or "").strip()
        if not text:
            return jsonify({"ok": False, "note": "text 必填"}), 400
        if tts:
            tts.speak_async(text)
            shared_log.add("tts", f"朗读: {text[:30]}")
            return jsonify({"ok": True})
        return jsonify({"ok": False, "note": "tts 未连接"}), 503

    # ========== /api/asr/once ==========
    @app.route("/api/asr/once", methods=["POST"])
    def asr_once():
        if asr is None:
            return jsonify({"ok": False, "note": "asr 未连接"}), 503
        if asr_job["running"]:
            return jsonify({"ok": False, "note": "上一次识别还没结束"}), 409

        def work():
            asr_job["running"] = True
            asr_job["done"] = False
            asr_job["result"] = None
            asr.paused = True          # 暂停后台语音主循环, 别抢麦克风
            asr.abort_listen()
            try:
                shared_log.add("asr", "开始识别 (面板触发, 自动收音, 最多 6s)")
                asr_job["result"] = asr.listen(timeout=6, auto=True, exclusive=True)
                shared_log.add("asr", f"识别结果: {asr_job['result'] or '(没听清)'}")
            except Exception as e:
                asr_job["result"] = f"识别异常: {e}"
            finally:
                asr.release()
                asr_job["running"] = False
                asr_job["done"] = True

        threading.Thread(target=work, daemon=True).start()
        return jsonify({"ok": True, "running": True})

    @app.route("/api/asr/result")
    def asr_result():
        return jsonify(asr_job)

    # ========== /api/voice_test ==========
    @app.route("/api/voice_test", methods=["POST"])
    def voice_test():
        """对话测试: 机器人先说一句 → 录音识别 → LLM 回复 → 播报, 全程记录拾音参数"""
        if asr is None or tts is None:
            return jsonify({"ok": False, "note": "asr / tts 未连接"}), 503
        if voice_job["running"]:
            return jsonify({"ok": False, "note": "上一次测试还没结束"}), 409

        prompt = f"我是{config.PET_NAME}，正在听你说话"
        voice_job.clear()
        voice_job.update({"running": True, "done": False, "stage": "speaking",
                          "prompt": prompt, "text": None, "reply": None,
                          "peak": None, "threshold": None, "ms": None,
                          "logprob": None, "error": None})

        def work():
            try:
                # 智能心跳守护: 轮询每个 stage, 给各自合理的超时预算
                # speaking→listening ≤ 15s (TTS speak 同步阻塞, 播完才返回)
                # listening→thinking ≤ 60s (12s 录音 + 30s whisper POST + 用户说话延迟)
                # thinking→speaking_reply ≤ 90s (豆包 60s / Ollama 冷启动 20s + 余量)
                # speaking_reply→done ≤ 15s (TTS 播报)
                _STAGE_BUDGET = {
                    "speaking": 20, "listening": 60,
                    "thinking": 90, "speaking_reply": 20,
                }

                def _guard_heartbeat():
                    _enter = {voice_job["stage"]: time.time()}
                    while voice_job["running"]:
                        time.sleep(2)
                        cur_stage = voice_job["stage"]
                        now = time.time()
                        # 新 stage 进入, 重置计时器
                        if cur_stage not in _enter:
                            _enter[cur_stage] = now
                        # 这个 stage 超预算了 → 强杀
                        budget = _STAGE_BUDGET.get(cur_stage, 30)
                        if now - _enter[cur_stage] > budget:
                            print(f"[voice_test] ⚠️ stage={cur_stage} 超时 "
                                  f"({now - _enter[cur_stage]:.1f}s > {budget}s), 强制释放锁")
                            voice_job["error"] = f"{cur_stage} 超时自动释放"
                            voice_job["running"] = False
                            voice_job["stage"] = "done"
                            voice_job["done"] = True
                            return

                threading.Thread(target=_guard_heartbeat, daemon=True).start()

                asr.paused = True          # 暂停后台语音主循环, 别抢麦克风
                asr.abort_listen()
                tts.speak(prompt)
                # 等喇叭余音消散, 避免 TTS 刚播完 VAD 就把喇叭尾音当人声
                time.sleep(1.0)
                voice_job["stage"] = "listening"
                text = asr.listen(timeout=15, auto=True, exclusive=True)
                voice_job.update({
                    "text": text,
                    "peak": asr.last_debug.get("peak"),
                    "threshold": asr.last_debug.get("threshold"),
                    "ms": asr.last_debug.get("ms"),
                    "logprob": asr.last_debug.get("logprob"),
                })
                if text and chat:
                    voice_job["stage"] = "thinking"
                    resp = chat.chat(text, before_action=_speak_before_action)
                    voice_job["reply"] = resp.reply
                    if emotion and resp.emotion:
                        emotion.set_emotion(resp.emotion)
                    voice_job["stage"] = "speaking_reply"
                    if not resp.reply_spoken:
                        tts.speak(resp.reply, resp.emotion)
                shared_log.add("voice_test",
                        f"识别: {text or '(没听清)'} | 峰值 {voice_job['peak']} "
                        f"阈值 {voice_job['threshold']}")
            except Exception as e:
                voice_job["error"] = str(e)
            finally:
                asr.release()
                voice_job["running"] = False
                voice_job["stage"] = "done"
                voice_job["done"] = True

        threading.Thread(target=work, daemon=True).start()
        return jsonify({"ok": True, "prompt": prompt})

    @app.route("/api/voice_test/result")
    def voice_test_result():
        return jsonify(voice_job)

    @app.route("/api/voice_test/reset", methods=["POST", "GET"])
    def voice_test_reset():
        """手动释放 voice_test 锁 (卡住时用)"""
        voice_job.update({"running": False, "done": True, "stage": "reset",
                         "error": voice_job.get("error") or "手动重置"})
        return jsonify({"ok": True, "note": "voice_test 锁已释放"})

    # ========== 中控面板 ==========
    @app.route("/")
    @app.route("/dashboard")
    def index():
        # 进入中控面板 → 自动切回面板模式 (停 VoiceIO / 停 BlockRuntime)
        try:
            mode_mgr.switch(Mode.PANEL)
        except Exception as e:
            print(f"[index] mode switch warn: {e}")
        # ready gate: 未 ready 时返回 loading 页
        st = app.config.get("init_status") or {}
        if st.get("ready") is not True and loading_html is not None:
            return Response(loading_html, mimetype="text/html")
        return send_file(os.path.join(app.static_folder, "dashboard.html"))

    # ========== 积木编程 ==========
    if block_service is not None:
        from .block_api import register_block_api
        # pid_tracker 注入供文件 API 里读取积木运行时状态
        app.config["modules"]["pid_tracker"] = pid_tracker
        register_block_api(app, block_service, pid_tracker=pid_tracker)

    # ========== 三模式互斥 ==========
    # 注入引用 + shared_log.add, 让 ModeManager 能切换生产者且写日志
    mode_mgr.inject(
        voice=app.config["modules"].get("voice"),
        block_service=block_service,
        shared_log_add=shared_log.add,
    )

    @app.route("/api/mode", methods=["GET"])
    def mode_get():
        """返回当前模式 + 生产者状态"""
        m = mode_mgr.mode.value
        voice_alive = bool(getattr(mode_mgr.voice, "_running", False))
        block_alive = bool(block_service) and block_service.is_running()
        return jsonify({
            "ok": True,
            "mode": m,
            "voice_running": voice_alive,
            "block_running": block_alive,
            "panels": {
                "panel": True,
                "block": not voice_alive,
                "voice": not block_alive,
            },
        })

    @app.route("/api/mode", methods=["POST"])
    def mode_post():
        """切换模式 { "mode": "panel|block|voice" }"""
        import flask as _flask
        data = _flask.request.get_json(force=True, silent=True) or {}
        target = data.get("mode")
        try:
            new_mode = Mode.from_string(target)
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        if mode_mgr.voice is None and new_mode == Mode.VOICE:
            return jsonify({"ok": False, "error": "voice_io 未初始化"}), 503
        if block_service is None and new_mode == Mode.BLOCK:
            return jsonify({"ok": False, "error": "block_service 未初始化"}), 503
        old = mode_mgr.switch(new_mode)
        # 如果 mode_mgr 因为 VoiceIO.start() 失败而回退到 PANEL, 返回错误
        if mode_mgr.mode != new_mode:
            return jsonify({
                "ok": False,
                "error": f"切换到 {new_mode.value} 失败 (LLM 加载未就绪?), 当前仍为 {mode_mgr.mode.value}",
                "mode": mode_mgr.mode.value,
                "previous": old.value,
            }), 503
        return jsonify({"ok": True, "mode": new_mode.value, "previous": old.value})

    return app
