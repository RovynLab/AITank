# -*- coding: utf-8 -*-
"""
drivers/tts.py — 语音合成 (TTS)
=================================
四种实现: edge (云端童声), piper (本地离线童声), espeak, pyttsx3
"""

from __future__ import annotations

import sys
import os
import re
import time
import json
import asyncio
import hashlib
import subprocess
import tempfile
import threading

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


# ============================================================================
# 文件缓存: 同一句话合成一次, 之后直接播放缓存文件
# 查找优先级: edge (.mp3) → piper (.wav) → espeak (.wav)
# 合成引擎各自存自己子目录, 互不干扰
# ============================================================================

_ENGINE_EXTS = {"edge": ".mp3", "piper": ".wav", "espeak": ".wav"}
_ENGINE_ORDER = ("edge", "piper", "espeak")


class _TTSCache:
    """磁盘文件缓存, 线程安全, 超上限自动淘汰最久未访问"""

    def __init__(self, enabled: bool, root_dir: str, max_mb: int):
        self._enabled = enabled
        self._root = root_dir
        self._max_bytes = max_mb * 1024 * 1024
        self._lock = threading.Lock()
        self._ensure_dirs()

    def _ensure_dirs(self):
        try:
            for eng in _ENGINE_EXTS:
                os.makedirs(os.path.join(self._root, eng), exist_ok=True)
        except OSError as e:
            print(f"[TTS Cache] 无法创建缓存目录 {self._root}: {e}")
            self._enabled = False

    # ---- key 生成 (单一事实来源, 避免多处漂移) ----
    @staticmethod
    def make_key(engine: str, text: str, **params) -> str:
        """同一引擎 + 相同参数 + 相同文本 → 唯一 MD5 key"""
        sorted_params = "|".join(f"{k}={v}" for k, v in sorted(params.items()))
        raw = f"{engine}|{sorted_params}|{text}"
        return hashlib.md5(raw.encode("utf-8")).hexdigest()[:16]

    # ---- 路径 ----
    def _path(self, engine: str, key: str) -> str:
        return os.path.join(self._root, engine, f"{key}{_ENGINE_EXTS[engine]}")

    # ---- 查询 (edge → piper → espeak) ----
    def find(self, text: str,
             edge_params: dict | None = None,
             piper_params: dict | None = None,
             espeak_params: dict | None = None,
             ) -> tuple[str, str] | None:
        """返回 (engine, path) 或 None"""
        if not self._enabled:
            return None
        param_map = {"edge": edge_params or {},
                     "piper": piper_params or {},
                     "espeak": espeak_params or {}}
        for eng in _ENGINE_ORDER:
            key = self.make_key(eng, text, **param_map[eng])
            p = self._path(eng, key)
            if os.path.exists(p) and os.path.getsize(p) > 0:
                return eng, p
        return None

    # ---- 存储 ----
    def store(self, engine: str, text: str, src_path: str, **params) -> str | None:
        """把 src_path 复制进缓存目录, 返回缓存路径 (失败返回 None)"""
        if not self._enabled or not os.path.exists(src_path):
            return None
        key = self.make_key(engine, text, **params)
        dst = self._path(engine, key)
        try:
            if os.path.exists(dst) and os.path.getsize(dst) > 0:
                return dst  # 已有, 不重复写
            import shutil
            shutil.copy2(src_path, dst)
            self._maybe_gc()
            return dst
        except Exception as e:
            print(f"[TTS Cache] store 失败 ({engine}): {e}")
            return None

    # ---- 淘汰: 总大小超限 → 删最久没访问的 ----
    def _maybe_gc(self):
        try:
            total = 0
            files = []
            for root, _, names in os.walk(self._root):
                for n in names:
                    fp = os.path.join(root, n)
                    try:
                        sz = os.path.getsize(fp)
                        total += sz
                        files.append((os.path.getatime(fp), fp, sz))
                    except OSError:
                        pass
            if total <= self._max_bytes or not files:
                return
            files.sort()  # atime 升序 → 最久没访问的在前
            freed = 0
            need_to_free = total - int(self._max_bytes * 0.7)  # 降到 70% 留余量
            for atime, fp, sz in files:
                if freed >= need_to_free:
                    break
                try:
                    os.remove(fp)
                    freed += sz
                except OSError:
                    pass
            if freed:
                print(f"[TTS Cache] 淘汰 {freed // 1024} KB, 剩余 {(total - freed) // 1024} KB")
        except Exception:
            pass


# ============================================================================
# TTSDriver
# ============================================================================

class TTSDriver:
    """语音合成"""

    def __init__(self, mode: str = config.TTS_MODE):
        self.mode = mode
        self._engine = None
        self._play_device = self._resolve_play_device()
        # piper 离线管线 (懒启动)
        self._piper_proc = None
        self._piper_lock = threading.Lock()
        self._speaking = threading.Event()
        self._speak_lock = threading.Lock()
        self._piper_checked = False
        self._piper_ok = False
        self._piper_rate = 22050

        # 正在运行的子进程 (播放中), 用于 stop() 统一杀
        self._procs_lock = threading.Lock()
        self._procs: list[subprocess.Popen] = []
        # 外部 stop 请求标记
        self._stop_requested = threading.Event()

        # 文件缓存 (edge / piper / espeak)
        self._cache = _TTSCache(
            enabled=config.TTS_CACHE_ENABLED,
            root_dir=config.TTS_CACHE_DIR,
            max_mb=config.TTS_CACHE_MAX_MB,
        )
        if config.TTS_CACHE_ENABLED:
            print(f"[TTS] 文件缓存: {config.TTS_CACHE_DIR} (上限 {config.TTS_CACHE_MAX_MB}MB)")

        if mode == "edge":
            self._init_edge()
        elif mode == "piper":
            self._init_piper()
        elif mode == "espeak":
            self._test_espeak()
            if self.mode == "espeak":
                print(f"[TTS] 播放设备: {self._play_device or '系统默认'}")
        elif mode == "pyttsx3":
            self._init_pyttsx3()
        else:
            print(f"[TTS] 未知模式 {mode}, 改用 espeak")
            self.mode = "espeak"
            self._test_espeak()

    def _test_espeak(self):
        try:
            result = subprocess.run(["espeak", "--version"],
                                    capture_output=True, text=True, timeout=5)
            print(f"[TTS] espeak 可用: {result.stdout.strip()[:60]}")
        except (FileNotFoundError, subprocess.TimeoutExpired):
            print("[TTS] espeak 未安装 (sudo apt install espeak)")

    def _init_edge(self):
        try:
            import edge_tts  # noqa: F401
        except ImportError:
            print("[TTS] edge-tts 未安装, 退回 espeak (pip3 install edge-tts)")
            self.mode = "espeak"
            self._test_espeak()
            return
        print(f"[TTS] edge-tts 童声: {config.TTS_VOICE} (pitch {config.TTS_PITCH})")
        print(f"[TTS] 播放设备: {self._play_device or '系统默认'}")

    def _init_piper(self):
        """本地离线童声: Piper 中文模型 + 音调提升 (不联网)"""
        if not self._piper_ready():
            self.mode = "espeak"
            self._test_espeak()
            return
        print(f"[TTS] piper 离线童声: {os.path.basename(config.PIPER_MODEL)} "
              f"(pitch x{config.PIPER_PITCH})")
        print(f"[TTS] 播放设备: {self._play_device or '系统默认'}")

    def _piper_ready(self) -> bool:
        """检查 piper 可执行文件和模型是否存在 (只提示一次)"""
        if self._piper_checked:
            return self._piper_proc is not None or self._piper_ok
        self._piper_checked = True
        self._piper_ok = (os.path.exists(config.PIPER_BIN)
                          and os.path.exists(config.PIPER_MODEL))
        if not self._piper_ok:
            print(f"[TTS] piper 不可用 ({config.PIPER_BIN} / "
                  f"{config.PIPER_MODEL}), 见 docs/使用说明.md 安装")
        return self._piper_ok

    def _start_piper_pipeline(self):
        """启动常驻 piper 进程 (模型只加载一次, 之后每句话只是一行输入)

        用 --output_dir 让 piper 每句写一个 wav 并把路径打到 stdout:
        这样既能复用已加载的模型, 又不用一直占着声卡 (云端 edge 随时可用)。
        """
        self._piper_rate = self._read_piper_rate()
        bin_dir = os.path.dirname(config.PIPER_BIN)
        out_dir = os.path.join(tempfile.gettempdir(), "petcar_piper")
        os.makedirs(out_dir, exist_ok=True)
        env = dict(os.environ)
        env["LD_LIBRARY_PATH"] = bin_dir + ":" + env.get("LD_LIBRARY_PATH", "")

        self._piper_proc = subprocess.Popen(
            [config.PIPER_BIN, "-m", config.PIPER_MODEL, "-d", out_dir,
             "--espeak_data", os.path.join(bin_dir, "espeak-ng-data")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=env)
        self._piper_dir = out_dir
        print("[TTS] piper 已启动 (离线童声)")

    def _read_piper_rate(self) -> int:
        try:
            with open(config.PIPER_MODEL + ".json", encoding="utf-8") as f:
                return int(json.load(f)["audio"]["sample_rate"])
        except Exception:
            return 22050

    def _speak_piper(self, text: str) -> bool:
        """离线合成并播放; 失败返回 False。每步都检查 _stop_requested —— stop() 能打断"""
        if not self._piper_ready():
            return False
        if self._stop_requested.is_set():
            return False
        with self._piper_lock:
            try:
                if self._piper_proc is None or self._piper_proc.poll() is not None:
                    self._start_piper_pipeline()
                if self._stop_requested.is_set():
                    return False
                self._piper_proc.stdin.write((text + "\n").encode("utf-8"))
                self._piper_proc.stdin.flush()
                # piper 合成完把 wav 路径打到 stdout —— 用短超时循环读, 能被 stop 打断
                line = b""
                while True:
                    if self._stop_requested.is_set():
                        return False
                    try:
                        line = self._piper_proc.stdout.readline()
                    except Exception:
                        return False
                    if line:
                        break
                    time.sleep(0.05)
                if self._stop_requested.is_set():
                    return False
                wav = line.decode("utf-8", errors="replace").strip()
                if not wav or not os.path.exists(wav):
                    print(f"[TTS] piper 未输出音频: {wav[:60]}")
                    return False
                if self._stop_requested.is_set():
                    return False
                self._play_piper_wav(wav, text)
                return True
            except Exception as e:
                print(f"[TTS] piper 播放失败 ({e}), 改用 espeak")
                self._piper_proc = None
                return False

    def _play_piper_wav(self, path: str, text: str = ""):
        """原 wav 音调提升 (童声化) 后播放, 播完删除临时文件。童声转换 ffmpeg 也注册进 _procs"""
        rate = self._piper_rate
        pitch = config.PIPER_PITCH
        kid = path.replace(".wav", "_kid.wav")
        try:
            if self._stop_requested.is_set():
                return
            af = (f"asetrate={rate}*{pitch},aresample=44100,atempo={1.0 / pitch:.4f}"
                  if pitch and pitch != 1.0 else "anull")
            ff = subprocess.Popen(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", path,
                 "-af", af, "-ar", "44100", kid],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            with self._procs_lock:
                self._procs.append(ff)
            try:
                _, err = ff.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                ff.kill()
                ff.wait()
                raise RuntimeError("piper 童声转换超时")
            finally:
                with self._procs_lock:
                    try:
                        self._procs.remove(ff)
                    except ValueError:
                        pass
            if ff.returncode != 0:
                raise RuntimeError(err.decode(errors="replace").strip() or "ffmpeg 童声化失败")
            if self._stop_requested.is_set():
                return
            # 童声化成功 → 存进统一缓存 (piper 子目录), 再播放
            if text and os.path.exists(kid):
                self._cache.store("piper", text, kid, pitch=config.PIPER_PITCH)
            self._play_audio_file(kid)
        finally:
            for p in (path, kid):
                try:
                    os.remove(p)
                except OSError:
                    pass

    def _init_pyttsx3(self):
        try:
            import pyttsx3
            self._engine = pyttsx3.init()
            # 尝试设中文语音
            try:
                voices = self._engine.getProperty('voices')
                for v in voices:
                    if 'zh' in (v.language or '').lower():
                        self._engine.setProperty('voice', v.id)
                        break
            except Exception:
                pass
            self._engine.setProperty('rate', 150)
            print("[TTS] pyttsx3 初始化成功")
        except ImportError:
            print("[TTS] pyttsx3 未安装, 退回 espeak")
            self.mode = "espeak"
            self._test_espeak()
        except Exception as e:
            print(f"[TTS] pyttsx3 初始化失败 ({e}), 改用 espeak")
            self.mode = "espeak"
            self._test_espeak()

    def _resolve_play_device(self) -> str:
        """决定用哪个 ALSA 设备播放: 配置优先, 否则自动找 USB 声卡 / 板载耳机口"""
        if config.TTS_DEVICE:
            return config.TTS_DEVICE
        try:
            with open("/proc/asound/cards", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            return ""
        cards = re.findall(r"^\s*\d+\s+\[([^\]]+)\]:\s*(.+)$", text, re.M)
        for keyword in ("USB-Audio", "bcm2835_headpho"):
            for card_id, driver in cards:
                if keyword in driver:
                    return f"plughw:CARD={card_id.strip()},DEV=0"
        return ""

    def apply_config(self):
        """面板改完 TTS 配置后重建引擎 (音色/音调/变调/超时在调用时现读)"""
        self.mode = config.TTS_MODE
        self._play_device = self._resolve_play_device()
        self._engine = None
        if self.mode == "edge":
            self._init_edge()
        elif self.mode == "piper":
            self._piper_checked = False
            self._init_piper()
        elif self.mode == "espeak":
            self._test_espeak()
        elif self.mode == "pyttsx3":
            self._init_pyttsx3()
        else:
            print(f"[TTS] 未知模式 {self.mode}, 改用 espeak")
            self.mode = "espeak"
            self._test_espeak()

    # ========================================================================
    def speak(self, text: str, emotion: str = "neutral"):
        """同步播放语音。每个阶段开头检查 _stop_requested —— stop() 能立刻打断"""
        # Decorative tildes can become unexpected Chinese syllables in Piper.
        text = re.sub(r"[~～]+", "，", text or "")
        text = re.sub(r"[,，\s]+$", "", text).strip()
        if not text:
            return
        text = text[:100]

        # ---- 先查缓存 (edge → piper → espeak 优先级) ----
        cache_hit = self._cache.find(
            text,
            edge_params=dict(voice=config.TTS_VOICE, pitch=config.TTS_PITCH),
            piper_params=dict(pitch=config.PIPER_PITCH),
            espeak_params=dict(pitch="zh+f"),
        )

        with self._speak_lock:
            self._stop_requested.clear()
            self._speaking.set()
            t0 = time.time()
            try:
                if self._stop_requested.is_set():
                    return

                # ---- 缓存命中: 直接播放, 跳过合成 ----
                if cache_hit and not self._stop_requested.is_set():
                    eng, path = cache_hit
                    if os.path.exists(path):
                        _log("tts", f"[缓存·{eng}] {text[:40]}")
                        self._play_audio_file(path)
                        return

                # ---- 缓存未命中: 按当前配置合成 ----
                if self.mode == "edge":
                    # 云端童声 → 断网/超时降级本地 piper → 最后才用 espeak
                    if not self._speak_edge(text) and not self._speak_piper(text):
                        if not self._stop_requested.is_set():
                            self._speak_espeak(text)
                elif self.mode == "piper":
                    if not self._speak_piper(text):
                        if not self._stop_requested.is_set():
                            self._speak_espeak(text)
                elif self.mode == "espeak":
                    self._speak_espeak(text)
                elif self.mode == "pyttsx3":
                    self._speak_pyttsx3(text)
            finally:
                self._speaking.clear()
            # 记录 TTS 耗时 (在 finally 之后, 确保 speaking 状态已清理)
            dt_ms = int((time.time() - t0) * 1000)
            tag = ("缓存" if cache_hit else "") + self.mode
            mode_used = tag + ("·被打断" if self._stop_requested.is_set() else "")
            _log("tts", f"[{mode_used}] {text[:40]} ({dt_ms}ms)")

    def is_speaking(self) -> bool:
        return self._speaking.is_set()

    def speak_async(self, text: str, emotion: str = "neutral"):
        th = threading.Thread(target=self.speak, args=(text, emotion),
                              daemon=True)
        th.start()
        return th

    def stop(self):
        """立即打断所有正在播放的语音 —— 停积木程序时调用。
        1) 置 _stop_requested 让 speak 各阶段主动退出
        2) 杀所有子进程 (ffmpeg / aplay / espeak / piper 管线宿主)
        3) pyttsx3 特殊处理"""
        self._stop_requested.set()
        # 杀所有注册的子进程
        with self._procs_lock:
            for p in list(self._procs):
                try:
                    if p.poll() is None:
                        p.kill()
                except Exception:
                    pass
            self._procs.clear()
        # piper 管线宿主 —— 直接杀掉, 下次 speak 重启即可; wait() 清僵尸
        if self._piper_proc is not None:
            try:
                if self._piper_proc.poll() is None:
                    self._piper_proc.kill()
                self._piper_proc.wait(timeout=1)
            except Exception:
                pass
            self._piper_proc = None
        # pyttsx3 特殊处理
        if self._engine is not None and self.mode == "pyttsx3":
            try:
                self._engine.stop()
            except Exception:
                pass

    # ========================================================================
    def _speak_edge(self, text: str) -> bool:
        """云端童声合成并播放; 失败返回 False"""
        key = hashlib.md5(
            f"{config.TTS_VOICE}|{config.TTS_PITCH}|{text}".encode("utf-8")
        ).hexdigest()[:16]
        mp3 = os.path.join(tempfile.gettempdir(), f"petcar_tts_{key}.mp3")
        try:
            if not os.path.exists(mp3):
                # 断网时 edge-tts 可能卡, 限制 8s 让上层快速降级到 piper
                try:
                    asyncio.run(asyncio.wait_for(
                        self._edge_save(text, mp3), timeout=8))
                except asyncio.TimeoutError:
                    return False
            if self._stop_requested.is_set():
                return False
            # 合成成功 → 存进统一缓存 (edge 子目录)
            self._cache.store("edge", text, mp3,
                              voice=config.TTS_VOICE, pitch=config.TTS_PITCH)
            self._play_audio_file(mp3)
            return True
        except Exception as e:
            print(f"[TTS] edge 不可用 ({e}), 降级本地 piper")
            return False

    @staticmethod
    async def _edge_save(text: str, path: str):
        import edge_tts
        kwargs = {"pitch": config.TTS_PITCH} if config.TTS_PITCH else {}
        # 断网时 edge-tts 可能卡很久, 限制等待时间让上层快速降级到 piper
        await asyncio.wait_for(
            edge_tts.Communicate(text, config.TTS_VOICE, **kwargs).save(path),
            timeout=config.EDGE_TIMEOUT)

    def _play_audio_file(self, path: str):
        """ffmpeg 解码 → aplay 输出到指定设备；子进程注册进 _procs 供 stop() 杀"""
        ffmpeg = subprocess.Popen(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", path, "-f", "wav", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        cmd = ["aplay", "-q"] + (["-D", self._play_device] if self._play_device else [])
        aplay = subprocess.Popen(cmd, stdin=ffmpeg.stdout,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        ffmpeg.stdout.close()
        # 注册
        with self._procs_lock:
            self._procs.extend([ffmpeg, aplay])
        try:
            _, err = aplay.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            aplay.kill()
            ffmpeg.kill()
            raise
        finally:
            with self._procs_lock:
                for p in (ffmpeg, aplay):
                    try:
                        self._procs.remove(p)
                    except ValueError:
                        pass
        ffmpeg.wait(timeout=10)
        if aplay.returncode != 0:
            raise RuntimeError(err.decode(errors="replace").strip() or "aplay 失败")

    # ========================================================================
    def _speak_espeak(self, text: str):
        # -v zh: 中文语音 (-v zh+m 男, -v zh+f 女), -s 速度
        # 先合成到临时 wav → 存缓存 → 统一走 _play_audio_file 播放
        tmp = os.path.join(tempfile.gettempdir(),
                           f"petcar_espeak_{os.getpid()}_{id(self)}.wav")
        try:
            result = subprocess.run(
                ["espeak", "-v", "zh+f", "-s", "150", "--stdout", text],
                stdout=open(tmp, "wb"), stderr=subprocess.PIPE,
                timeout=30)
            if result.returncode != 0 or not os.path.exists(tmp):
                print(f"[TTS] espeak 合成失败")
                return
            if self._stop_requested.is_set():
                return
            # 合成成功 → 存缓存 (espeak 子目录)
            self._cache.store("espeak", text, tmp, pitch="zh+f")
            self._play_audio_file(tmp)
        except Exception as e:
            print(f"[TTS] espeak 播放失败: {e}")
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass

    def _speak_pyttsx3(self, text: str):
        try:
            self._engine.say(text)
            self._engine.runAndWait()
        except Exception as e:
            print(f"[TTS] pyttsx3 播放失败: {e}")


if __name__ == "__main__":
    print("测试 TTS...")
    tts = TTSDriver(mode="espeak")
    tts.speak(f"你好呀，我是{config.PET_NAME}！")
    tts.speak("今天天气怎么样？", emotion="happy")
