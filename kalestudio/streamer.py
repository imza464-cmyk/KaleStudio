"""KaleStudio Desktop Streamer: ekran + ses + yayıncı kamerası (PiP) yakalama ve WebSocket yayını.

Görüntü modları (layout_mode):
  - "dual"          : ana kanal -> 720x1280 mobil kesintisiz tuval, `{id}_pc` kanalı -> 1280x720 PC tam ekran
  - "pc_fullscreen" : ana kanal (+ `{id}_pc`) -> 1280x720 PC tam ekran (16:9, kırpmasız)
  - "mobile_fit"    : ana kanal -> 720x1280 mobil kesintisiz tuval (masaüstü 720x405, hiç kesilmeden)
  - "mobile_crop"   : ana kanal -> 720x1280 klasik merkez şerit kırpma
"""
import asyncio
import base64
import collections
import ctypes
from ctypes import wintypes
import io
import json
import math
import os
import queue
import random
import socket
import sys
import threading
import time
import uuid
from urllib.parse import quote
import urllib.request

try:
    import kalenet_bridge as nostr_bridge
except ImportError:
    from kalestudio import kalenet_bridge as nostr_bridge

try:
    import obs_pro_engine
except ImportError:
    from kalestudio import obs_pro_engine

obs_pro_engine.enable_per_monitor_dpi_v2()

# KURAL #11 / YASAK #3: numpy / cv2 içe aktarılmadan ÖNCE zorunlu (CommitCharge şişmesini önler).
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import websockets
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

_DELTA_LUT = [0 if i <= 11 else 255 for i in range(256)]

_desktop_lock = threading.Lock()
_shared_hdesk = None


def _bind_input_desktop():
    """Yalnızca gerektiğinde salt-okunur (DESKTOP_READOBJECTS=0x0001) masaüstü bağlamı kurar."""
    global _shared_hdesk
    if sys.platform != "win32":
        return
    try:
        u32 = ctypes.windll.user32
        with _desktop_lock:
            if _shared_hdesk is None:
                u32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
                u32.OpenInputDesktop.restype = wintypes.HANDLE
                u32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
                u32.SetThreadDesktop.restype = wintypes.BOOL
                _shared_hdesk = u32.OpenInputDesktop(0, False, 0x0001)
        if _shared_hdesk:
            u32.SetThreadDesktop(_shared_hdesk)
    except Exception:
        pass


_bind_input_desktop()

try:
    import mss
except Exception:  # pragma: no cover
    mss = None
try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None
try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None
except Exception:  # pragma: no cover
    cv2 = None
try:
    import sounddevice as sd
except Exception:  # pragma: no cover
    sd = None

OUT_PC_W, OUT_PC_H = 1280, 720      # 16:9 bilgisayar tam ekran
OUT_MOB_W, OUT_MOB_H = 720, 1280    # 9:16 mobil dikey tuval
OUT_W, OUT_H = OUT_MOB_W, OUT_MOB_H  # geriye dönük uyumluluk
JPEG_QUALITY = 58
SAMPLE_RATE = 44100
AUDIO_CHUNK = 2048
AUDIO_FRAME_BYTES = 1764            # 20ms mono PCM16 @ 44.1 kHz (882 örnek * 2 bayt - pürüzsüz mobil aktarım)
MIC_PRIME_BYTES = 1764 * 2 * 4      # ~80ms float32 mono ön-tampon (kesintisiz mikser başlangıcı)

CAM_W, CAM_H = 640, 480
CAM_FPS = 25
SYN_W, SYN_H = 320, 240

LAYOUT_MODES = ("dual", "pc_fullscreen", "mobile_fit", "mobile_crop")
CAPTURE_MODES = ("monitor", "game_auto", "window", "region", "camera_only", "image")
SCENE_MODES = ("live", "chatting", "starting", "brb", "privacy", "ending")
COLOR_PRESETS = ("Normal", "Canlı (Vibrant)", "Siberpunk Neon", "Sinematik", "Siyah-Beyaz")
AUDIO_MODES = ("mix", "loopback", "mic", "off")
PIP_POSITIONS = (
    "Alt-Merkez", "Alt-Sol", "Alt-Sağ",
    "Üst-Merkez", "Üst-Sol", "Üst-Sağ",
    "İç Sağ-Alt", "İç Sol-Alt", "İç Sağ-Üst", "İç Sol-Üst",
    "Serbest (Sürükle)",
    "Mobil-Üst-Dock", "Sağ-Alt", "Sol-Alt", "Sağ-Üst", "Sol-Üst",
)
WIN_POSITIONS = (
    "Otomatik (Merkez)", "Üst-Merkez", "Merkez", "Alt-Merkez",
    "Üst-Sol", "Üst-Sağ", "Alt-Sol", "Alt-Sağ", "Serbest (Sürükle)",
)
PIP_SHAPES = ("Kutu (4:3)", "Daire", "Kare (1:1)")
PIP_SIZES = {"Küçük": 0.16, "Orta": 0.22, "Büyük": 0.29}
DOCK_SIZES = {"Küçük": (152, 114), "Orta": (196, 147), "Büyük": (244, 183)}

C_CYAN = (0, 245, 212)
C_CYAN_DIM = (0, 110, 96)
C_GOLD = (255, 215, 0)
C_RED = (255, 60, 90)
C_BG = (13, 14, 21)
C_FG = (232, 234, 242)
C_MUTED = (150, 155, 180)

_FONT_CACHE = {}


def _font(size, bold=True):
    key = (size, bold)
    f = _FONT_CACHE.get(key)
    if f is not None:
        return f
    names = (("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf") if bold
             else ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"))
    for n in names:
        try:
            f = ImageFont.truetype(n, size)
            break
        except Exception:
            f = None
    if f is None:
        try:
            f = ImageFont.load_default(size)
        except Exception:
            f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def _text_w(draw, text, font):
    try:
        b = draw.textbbox((0, 0), text, font=font)
        return b[2] - b[0]
    except Exception:
        return len(text) * 7


def _noop(*_a, **_k):
    pass


def _norm_choice(value, choices, default):
    """'Orta (%24)' -> 'Orta' gibi GUI etiketlerini kanonik anahtara indirger."""
    if value is None:
        return default
    v = str(value).strip()
    for c in choices:
        if v == c or v.startswith(c):
            return c
    return default


def _resample_stateful(mono, src_sr: int, dst_sr: int, phase: float = 1.0, prev_sample=None):
    """Paket sınırında fazı koruyan sürekli doğrusal yeniden örnekleme + hafif anti-aliasing."""
    if np is None:
        return mono, 1.0, prev_sample
    src = np.asarray(mono, dtype=np.float32)
    n = int(len(src))
    if n == 0:
        return np.zeros(0, dtype=np.float32), float(phase), prev_sample
    if src_sr <= 0 or dst_sr <= 0 or src_sr == dst_sr:
        return src.astype(np.float32, copy=False), 1.0, float(src[-1])
    raw_prev = float(src[0]) if prev_sample is None else float(prev_sample)
    if src_sr > dst_sr and n >= 2:
        padded = np.empty(n + 2, dtype=np.float32)
        padded[0] = raw_prev
        padded[1:-1] = src
        padded[-1] = src[-1]
        filt = (0.15 * padded[:-2]) + (0.70 * padded[1:-1]) + (0.15 * padded[2:])
    else:
        filt = src
    ext = np.empty(n + 1, dtype=np.float64)
    ext[0] = raw_prev if prev_sample is not None else float(filt[0])
    ext[1:] = filt
    step = float(src_sr) / float(dst_sr)
    pos = float(phase)
    if pos <= float(n) + 1e-12:
        n_out = int(math.floor((float(n) - pos) / step)) + 1
        if n_out > 0:
            x_new = np.clip(pos + np.arange(n_out, dtype=np.float64) * step, 0.0, float(n))
            out = np.interp(x_new, np.arange(n + 1, dtype=np.float64), ext).astype(np.float32)
            next_phase = float(pos + n_out * step - float(n))
        else:
            out = np.zeros(0, dtype=np.float32)
            next_phase = pos - float(n)
    else:
        out = np.zeros(0, dtype=np.float32)
        next_phase = pos - float(n)
    return out, next_phase, float(filt[-1])


def list_audio_devices():
    """(index, ad) listesi: loopback/stereo-mix ve mikrofonlar."""
    out = []
    if sd is None:
        return out
    try:
        for i, d in enumerate(sd.query_devices()):
            if d.get("max_input_channels", 0) > 0:
                out.append((i, d["name"]))
    except Exception:
        pass
    return out


_GDI_LOCK = threading.Lock()
_GDI_HANDLES = None
_SRCCOPY = 0x00CC0020  # KURAL #11: CAPTUREBLT (0x40000000) KESİNLİKLE YASAK, saf SRCCOPY.
_PW_RENDERFULLCONTENT = 0x00000002
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_GA_ROOT = 2
_WDA_NONE = 0x00000000
_WDA_EXCLUDEFROMCAPTURE = 0x00000011
_SKIP_WIN_CLASSES = frozenset({
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow", "ApplicationFrameWindow",
})


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


def _init_win32_gdi():
    """64-bit wintypes imzalarıyla Win32 User32 / GDI32 / DwmApi bağlamını tek seferde başlatır."""
    global _GDI_HANDLES
    if sys.platform != "win32":
        return None
    if _GDI_HANDLES is not None:
        return _GDI_HANDLES
    with _GDI_LOCK:
        if _GDI_HANDLES is not None:
            return _GDI_HANDLES
        u32 = ctypes.windll.user32
        g32 = ctypes.windll.gdi32
        try:
            if hasattr(u32, "SetProcessDpiAwarenessContext"):
                u32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
                u32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
                u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            elif hasattr(u32, "SetProcessDPIAware"):
                u32.SetProcessDPIAware.argtypes = []
                u32.SetProcessDPIAware.restype = wintypes.BOOL
                u32.SetProcessDPIAware()
        except Exception:
            pass

        wndenumproc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u32.EnumWindows.argtypes = [wndenumproc, wintypes.LPARAM]
        u32.EnumWindows.restype = wintypes.BOOL
        u32.IsWindow.argtypes = [wintypes.HWND]
        u32.IsWindow.restype = wintypes.BOOL
        u32.IsWindowVisible.argtypes = [wintypes.HWND]
        u32.IsWindowVisible.restype = wintypes.BOOL
        u32.IsIconic.argtypes = [wintypes.HWND]
        u32.IsIconic.restype = wintypes.BOOL
        u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int
        u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetClassNameW.restype = ctypes.c_int
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u32.GetWindowThreadProcessId.restype = wintypes.DWORD
        u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u32.GetWindowRect.restype = wintypes.BOOL
        u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowLongW.restype = wintypes.LONG
        u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        u32.GetAncestor.restype = wintypes.HWND
        u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u32.GetCursorPos.restype = wintypes.BOOL
        u32.WindowFromPoint.argtypes = [wintypes.POINT]
        u32.WindowFromPoint.restype = wintypes.HWND
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.restype = wintypes.BOOL
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindow.restype = wintypes.BOOL
        if hasattr(u32, "SetWindowDisplayAffinity"):
            u32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
            u32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        u32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        u32.PrintWindow.restype = wintypes.BOOL
        u32.GetDC.argtypes = [wintypes.HWND]
        u32.GetDC.restype = wintypes.HDC
        u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u32.ReleaseDC.restype = ctypes.c_int

        g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g32.CreateCompatibleDC.restype = wintypes.HDC
        g32.DeleteDC.argtypes = [wintypes.HDC]
        g32.DeleteDC.restype = wintypes.BOOL
        g32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        g32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g32.SelectObject.restype = wintypes.HGDIOBJ
        g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g32.DeleteObject.restype = wintypes.BOOL
        g32.BitBlt.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
        ]
        g32.BitBlt.restype = wintypes.BOOL
        g32.GetDIBits.argtypes = [
            wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
        ]
        g32.GetDIBits.restype = ctypes.c_int

        dwm = None
        try:
            dwm = ctypes.windll.dwmapi
            dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
            dwm.DwmGetWindowAttribute.restype = ctypes.c_long
        except Exception:
            dwm = None

        _GDI_HANDLES = (u32, g32, dwm, wndenumproc)
        return _GDI_HANDLES


def _read_window_info(hwnd: int) -> dict | None:
    handles = _init_win32_gdi()
    if handles is None or not hwnd:
        return None
    u32, _g32, dwm, _ = handles
    if not u32.IsWindow(hwnd) or not u32.IsWindowVisible(hwnd):
        return None
    if dwm is not None:
        cloaked = wintypes.DWORD(0)
        if dwm.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0:
            if cloaked.value != 0:
                return None
    tlen = u32.GetWindowTextLengthW(hwnd)
    if tlen <= 0:
        return None
    buf = ctypes.create_unicode_buffer(tlen + 2)
    u32.GetWindowTextW(hwnd, buf, tlen + 1)
    title = buf.value.strip()
    if not title:
        return None
    cls_buf = ctypes.create_unicode_buffer(128)
    u32.GetClassNameW(hwnd, cls_buf, 128)
    if cls_buf.value in _SKIP_WIN_CLASSES:
        return None
    minimized = bool(u32.IsIconic(hwnd))
    ex_style = u32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
    rect_s = wintypes.RECT()
    if not u32.GetWindowRect(hwnd, ctypes.byref(rect_s)):
        return None
    if dwm is not None and not minimized:
        ext = wintypes.RECT()
        if dwm.DwmGetWindowAttribute(hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(ext), ctypes.sizeof(ext)) == 0:
            if (ext.right - ext.left) > 0 and (ext.bottom - ext.top) > 0:
                rect_s = ext
    w = int(rect_s.right - rect_s.left)
    h = int(rect_s.bottom - rect_s.top)
    if not minimized:
        if w < 80 or h < 60:
            return None
        if (ex_style & _WS_EX_TOOLWINDOW) and (w < 240 or h < 160):
            return None
    pid = wintypes.DWORD(0)
    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return {
        "hwnd": int(hwnd),
        "title": title,
        "pid": int(pid.value),
        "rect": (int(rect_s.left), int(rect_s.top), int(rect_s.right), int(rect_s.bottom)),
        "minimized": minimized,
    }


def list_capturable_windows(include_self: bool = False) -> list[dict]:
    """Masaüstündeki görünür uygulama/oyun pencerelerini listeler."""
    handles = _init_win32_gdi()
    if handles is None:
        return []
    u32, _g32, _dwm, wndenumproc = handles
    self_pid = os.getpid()
    found = []

    def _cb(hwnd, _lparam):
        try:
            info = _read_window_info(int(hwnd))
            if info is not None and (include_self or info["pid"] != self_pid):
                found.append(info)
        except Exception:
            pass
        return True

    cb_ref = wndenumproc(_cb)
    u32.EnumWindows(cb_ref, 0)
    return found


def list_monitors() -> list[dict]:
    """Bağlı monitörleri (0=Birleşik Tüm Ekranlar, 1..N=Fiziksel Monitörler) listeler."""
    if mss is None:
        return [{"index": 1, "label": "Birincil Monitör", "left": 0, "top": 0, "width": 1920, "height": 1080}]
    sct = None
    try:
        mss_cls = getattr(mss, "MSS", mss.mss)
        sct = mss_cls()
        out = []
        for idx, m in enumerate(sct.monitors):
            w, h = int(m["width"]), int(m["height"])
            lbl = f"Tüm Ekranlar (Birleşik {w}x{h})" if idx == 0 else f"Monitör {idx} ({w}x{h})"
            out.append({
                "index": idx,
                "label": lbl,
                "left": int(m["left"]),
                "top": int(m["top"]),
                "width": w,
                "height": h,
            })
        return out
    except Exception:
        return [{"index": 1, "label": "Birincil Monitör", "left": 0, "top": 0, "width": 1920, "height": 1080}]
    finally:
        if sct is not None:
            try:
                sct.close()
            except Exception:
                pass


def get_window_under_cursor() -> dict | None:
    """Fare imlecinin altındaki kök uygulama penceresini döndürür."""
    handles = _init_win32_gdi()
    if handles is None:
        return None
    u32 = handles[0]
    pt = wintypes.POINT()
    if not u32.GetCursorPos(ctypes.byref(pt)):
        return None
    hwnd = u32.WindowFromPoint(pt)
    if not hwnd:
        return None
    root = u32.GetAncestor(hwnd, _GA_ROOT) or hwnd
    return _read_window_info(int(root))


def bring_window_to_front(hwnd: int) -> bool:
    """Seçili pencereyi simgeden çıkarıp ön plana getirir."""
    handles = _init_win32_gdi()
    if handles is None or not hwnd:
        return False
    u32 = handles[0]
    if not u32.IsWindow(hwnd):
        return False
    try:
        if u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd, 9)  # SW_RESTORE
        return bool(u32.SetForegroundWindow(hwnd))
    except Exception:
        return False


def set_window_exclude_from_capture(hwnd: int, exclude: bool) -> bool:
    """Windows 10/11 Display Affinity ile stüdyo penceresini ekran yakalamadan gizler."""
    handles = _init_win32_gdi()
    if handles is None or not hwnd:
        return False
    u32 = handles[0]
    if not hasattr(u32, "SetWindowDisplayAffinity"):
        return False
    try:
        root = u32.GetAncestor(hwnd, _GA_ROOT) or hwnd
        flag = _WDA_EXCLUDEFROMCAPTURE if exclude else _WDA_NONE
        ok = bool(u32.SetWindowDisplayAffinity(root, flag))
        if not ok and exclude:
            ok = bool(u32.SetWindowDisplayAffinity(root, 0x00000001))
        return ok
    except Exception:
        return False


class DesktopStreamer:
    def __init__(self, fps=15, monitor=1, layout_mode: str = "dual", pip_enabled: bool = True,
                 cam_index: int = 0, pip_position: str = "Sağ-Alt", pip_size: str = "Orta"):
        self.fps = fps
        self.monitor = monitor
        self.audio_mode = "off"  # mix | loopback | mic | off
        self.audio_device = None
        self.mic_device = None
        self.desktop_volume = 1.0
        self.mic_volume = 1.0
        self.desktop_muted = False
        self.mic_muted = False
        self.audio_levels = (0.0, 0.0)
        self.on_audio_level = _noop  # (desktop_lvl, mic_lvl)
        self._last_level_ts = 0.0
        self._mic_buf = bytearray()
        self._mic_buf_lock = threading.Lock()
        self._mic_primed = False
        self._last_mic_sample = 0.0
        self._pcm_stage_buf = bytearray()
        self._pcm_stage_lock = threading.Lock()
        self.capture_screen = True
        # --- OBS Çoklu Kaynak / Pencere / Bölge / Sahne / Filtre / Katman ---
        self.capture_mode = "monitor"  # monitor | window | region | camera_only | image
        self.target_hwnd = 0
        self.target_window_title = ""
        self.crop_rect = None  # (x, y, w, h)
        self.custom_image_path = ""
        self._custom_bg_img = None
        self._last_window_img = None
        self._last_hwnd_search_ts = 0.0
        self._win_hdc_screen = None
        self._win_hdc_mem = None
        self._win_hbmp = None
        self._win_old_obj = None
        self._win_buf = None
        self._win_dims = None
        self._bg_cache_img = None
        self._bg_cache_seq = 0
        self._land_bg_cache_img = None
        self._land_bg_cache_seq = 0
        # --- Sürüklenebilir / Ölçeklenebilir Canlı Yayın Penceresi Konumu ---
        self.win_position = "Otomatik (Merkez)"
        self.win_scale_pct = 78
        self.win_scale_pc_pct = 100
        self.win_custom_mob = (360, 334)
        self.win_custom_pc = (OUT_PC_W // 2, OUT_PC_H // 2)
        self.last_win_rect_mob = (80, 176, 560, 315)
        self.last_win_rect_pc = (0, 0, OUT_PC_W, OUT_PC_H)
        self.last_pip_rect_mob = (274, 507, 172, 129)
        self.last_pip_rect_pc = (950, 480, 307, 230)
        self._last_preview_ts = 0.0
        self._latest_id = 0
        self._primary_ws_connected = False
        self.scene_mode = "live"  # live | chatting | starting | brb | privacy | ending
        self.color_preset = "Normal"
        self.brightness = 1.0
        self.contrast = 1.0
        self.cam_mirror = True
        self.jpeg_quality = JPEG_QUALITY
        self.ticker_enabled = False
        self.ticker_text = "KaleStudio Stüdyo Canlı Yayında • Hoş Geldiniz! 🎮🔥"
        self.goal_enabled = False
        self.goal_title = "Yayın Hedefi"
        self.goal_target_pts = 10.0
        self.goal_current_pts = 0.0
        self.osd_chat_enabled = False
        self._osd_messages = collections.deque(maxlen=5)
        self.session_viewers = 0
        self.stream_start_ts = 0.0
        # --- Yerel Video Kaydı, Anlık 30sn Klip & OBS Pro v2 Motorları ---
        self.recording = False
        self.record_path = ""
        self.record_start_ts = 0.0
        self._rec_lock = threading.Lock()
        self._rec_writer = None
        self._rec_size = None
        self._rec_next_t = 0.0
        self._last_pc_img = None
        self._last_port_img = None
        self.governor = obs_pro_engine.AutoAdaptiveGovernor()
        self.audio_dsp = obs_pro_engine.StudioAudioDSP()
        self.cam_vfx = obs_pro_engine.CameraVfxProcessor()
        self.scene_graph = obs_pro_engine.MultiLayerSceneGraph()
        self.transitions = obs_pro_engine.SceneTransitionMixer()
        self.fmp4_recorder = obs_pro_engine.CrashProofRecorder(self.governor, lambda t: self.on_status(t))
        self.replay_buffer = obs_pro_engine.InstantReplayBuffer(30, lambda t: self.on_status(t))
        self.simulcast = obs_pro_engine.SimulcastRtmpEngine(self.governor, lambda t: self.on_status(t))
        self.wgc_engine = obs_pro_engine.Direct3D11CaptureEngine()
        self._tls_sct = threading.local()
        self._grab_fail_streak = 0
        self.on_chat = _noop      # (sender, text, is_tip)
        self.on_tip = _noop       # (sender, gift_name, emoji, cost, streamer_share)
        self.on_viewers = _noop   # (count)
        self.on_frame = _noop     # (main_jpeg_bytes)
        self.on_preview = _noop   # (portrait_thumb: PIL|None, landscape_thumb: PIL|None)
        self.on_status = _noop    # (text)
        self.on_stats = _noop     # (fps, kbps)
        self.running = False
        self.test_pattern_active = False
        self._loop = None
        self._threads = []
        self._latest = None
        self._latest_pc = None
        self._latest_nostr = None
        self._latest_nostr_meta = None
        self._latest_nostr_id = 0
        self._last_nostr_encode_ts = 0.0
        self._nostr_keyframe_img = None
        self._nostr_keyframe_seq = 0
        self._nostr_encode_seq = 0
        self._nostr_audio_buf = bytearray()
        self._net_send_ewma_ms = 65.0
        self._lock = threading.Lock()
        self._audio_q = queue.Queue(maxsize=12)
        self._chat_q = None
        self._nostr_q = None
        self.current_stream_id = "kalestudio_live"
        self.current_title = "KaleStudio Yayını"
        self._nostr_seckey, self._nostr_pubkey = nostr_bridge.derive_blind_session_keypair("kalestudio_default_boot")
        self._seen_event_ids = collections.OrderedDict()
        self._seen_msg_ids = collections.OrderedDict()
        self._nostr_peers = set()
        self._bytes_sent = 0
        self._frames_sent = 0
        self.audio_note = ""
        self._sct = None
        self._grab_blocked_until = 0.0
        self._grab_err_logged = False
        # --- görüntü modu + yayıncı kamerası (PiP)
        self.layout_mode = "dual"
        self.pip_enabled = True
        self.cam_index = 0
        self.pip_position = "Alt-Merkez"
        self.pip_size = "Orta"
        self.pip_shape = "Kutu (4:3)"
        self.pip_scale_pct = 24          # %12 .. %45 arası kesintisiz boyut
        self.pip_custom_mob = (360, 580) # 720x1280 üzerinde merkez (cx, cy)
        self.pip_custom_pc = (1090, 570) # 1280x720 üzerinde merkez (cx, cy)
        self.set_pip_config(layout_mode=layout_mode, pip_enabled=pip_enabled, cam_index=cam_index,
                            pip_position=pip_position, pip_size=pip_size)
        self.cam_real = False
        self._cam_lock = threading.Lock()
        self._cam_io_lock = threading.Lock()
        self._latest_cam_img = None
        self._cam_gen = 0
        self._webcam_thread = None
        self._mask_cache = {}
        self._card_cache = {}
        self._syn_bg = None

    # ------------------------------------------------------------ live config
    def set_pip_config(self, layout_mode=None, pip_enabled=None, cam_index=None,
                       pip_position=None, pip_size=None, pip_shape=None,
                       pip_scale_pct=None, custom_mob=None, custom_pc=None):
        """Yayın sürerken bile anında uygulanır (capture döngüsü her karede okur)."""
        if layout_mode is not None:
            self.layout_mode = layout_mode if layout_mode in LAYOUT_MODES else "dual"
        if pip_enabled is not None:
            self.pip_enabled = bool(pip_enabled)
        if cam_index is not None:
            try:
                self.cam_index = int(cam_index)
            except (TypeError, ValueError):
                self.cam_index = 0
        if pip_position is not None:
            p = _norm_choice(pip_position, PIP_POSITIONS, "Alt-Merkez")
            if p == "Mobil-Üst-Dock":
                p = "Alt-Merkez"
            self.pip_position = p
        if pip_size is not None:
            s = _norm_choice(pip_size, tuple(PIP_SIZES), "Orta")
            self.pip_size = s
            if pip_scale_pct is None:
                self.pip_scale_pct = {"Küçük": 17, "Orta": 24, "Büyük": 32}.get(s, 24)
        if pip_shape is not None:
            self.pip_shape = _norm_choice(pip_shape, PIP_SHAPES, "Kutu (4:3)")
        if pip_scale_pct is not None:
            try:
                self.pip_scale_pct = max(12, min(45, int(float(pip_scale_pct))))
            except (TypeError, ValueError):
                pass
        if custom_mob is not None:
            self.pip_custom_mob = (int(custom_mob[0]), int(custom_mob[1]))
            self.pip_position = "Serbest (Sürükle)"
        if custom_pc is not None:
            self.pip_custom_pc = (int(custom_pc[0]), int(custom_pc[1]))

    def set_window_layout(self, win_position=None, win_scale_pct=None, win_scale_pc_pct=None,
                          custom_mob=None, custom_pc=None, reset=False):
        """Canlı yayın penceresinin / ekran kutusunun konumunu ve boyutunu günceller."""
        if reset:
            self.win_position = "Otomatik (Merkez)"
            self.win_scale_pct = 78
            self.win_scale_pc_pct = 100
            self.win_custom_mob = (360, 334)
            self.win_custom_pc = (OUT_PC_W // 2, OUT_PC_H // 2)
            return
        if win_position is not None:
            self.win_position = _norm_choice(win_position, WIN_POSITIONS, "Otomatik (Merkez)")
        if win_scale_pct is not None:
            try:
                self.win_scale_pct = max(35, min(100, int(float(win_scale_pct))))
            except (TypeError, ValueError):
                pass
        if win_scale_pc_pct is not None:
            try:
                self.win_scale_pc_pct = max(35, min(100, int(float(win_scale_pc_pct))))
            except (TypeError, ValueError):
                pass
        if custom_mob is not None:
            self.win_custom_mob = (int(custom_mob[0]), int(custom_mob[1]))
            self.win_position = "Serbest (Sürükle)"
        if custom_pc is not None:
            self.win_custom_pc = (int(custom_pc[0]), int(custom_pc[1]))
            self.win_position = "Serbest (Sürükle)"

    def _pc_wanted(self):
        return self.layout_mode in ("dual", "pc_fullscreen")

    def set_capture_source(self, capture_mode=None, monitor=None, target_hwnd=None,
                           target_window_title=None, crop_rect=None, custom_image_path=None):
        """OBS yayın kaynağını (monitör / pencere / bölge / sadece kamera / görsel) canlı değiştirir."""
        if capture_mode is not None:
            new_mode = capture_mode if capture_mode in CAPTURE_MODES else "monitor"
            if new_mode != self.capture_mode and new_mode in ("region", "camera_only", "image"):
                self.wgc_engine.stop()
            self.capture_mode = new_mode
        if monitor is not None:
            try:
                self.monitor = max(0, int(monitor))
            except (TypeError, ValueError):
                self.monitor = 1
        if target_hwnd is not None:
            try:
                new_hwnd = int(target_hwnd)
            except (TypeError, ValueError):
                new_hwnd = 0
            if new_hwnd != self.target_hwnd:
                self._last_window_img = None
            self.target_hwnd = new_hwnd
            if target_window_title is None and new_hwnd:
                info = _read_window_info(new_hwnd)
                if info:
                    self.target_window_title = info["title"]
        if target_window_title is not None:
            self.target_window_title = str(target_window_title).strip()
        if crop_rect is not None:
            try:
                x, y, w, h = [int(v) for v in crop_rect]
                if w >= 16 and h >= 16:
                    self.crop_rect = (x, y, w, h)
            except Exception:
                pass
        if custom_image_path is not None:
            p = str(custom_image_path).strip()
            self.custom_image_path = p
            if p and os.path.isfile(p):
                try:
                    with Image.open(p) as im:
                        self._custom_bg_img = im.convert("RGB")
                except Exception as e:
                    self._custom_bg_img = None
                    self.on_status(f"Görsel yüklenemedi: {e}")

    def set_scene(self, scene_mode: str, force_live: bool = False):
        """OBS sahnesini yumuşak geçişle (veya Stüdyo Ön-İzleme modunda beklemeye alarak) değiştirir."""
        target = scene_mode if scene_mode in SCENE_MODES else "live"
        if self.transitions.studio_mode and not force_live:
            self.transitions.staged_scene = target
            self.on_status(f"🎬 Stüdyo Ön-İzlemede Hazır: {target} ('Yayına Geçir' ile canlıya alın)")
            return
        if target != self.scene_mode:
            self.transitions.trigger_transition(self._last_port_img, self._last_pc_img)
        self.scene_mode = target
        self.transitions.staged_scene = target

    def push_studio_transition(self):
        """Stüdyo Ön-İzlemede hazırlanan sahneyi yumuşak geçişle canlı yayına aktarır."""
        target = self.transitions.staged_scene
        if target != self.scene_mode:
            self.transitions.trigger_transition(self._last_port_img, self._last_pc_img)
            self.scene_mode = target
        else:
            self.transitions.trigger_transition(self._last_port_img, self._last_pc_img)
        self.on_status(f"⚡ Canlı Yayına Geçirildi: {self.scene_mode}")

    def set_visual_filters(self, color_preset=None, brightness=None, contrast=None,
                           cam_mirror=None, fps=None, jpeg_quality=None):
        if color_preset is not None:
            self.color_preset = color_preset if color_preset in COLOR_PRESETS else "Normal"
        if brightness is not None:
            try:
                self.brightness = max(0.5, min(1.5, float(brightness)))
            except (TypeError, ValueError):
                pass
        if contrast is not None:
            try:
                self.contrast = max(0.5, min(1.5, float(contrast)))
            except (TypeError, ValueError):
                pass
        if cam_mirror is not None:
            self.cam_mirror = bool(cam_mirror)
        if fps is not None:
            try:
                self.fps = max(5, min(60, int(fps)))
            except (TypeError, ValueError):
                pass
        if jpeg_quality is not None:
            try:
                self.jpeg_quality = max(35, min(95, int(jpeg_quality)))
            except (TypeError, ValueError):
                pass

    def set_overlays(self, ticker_enabled=None, ticker_text=None, goal_enabled=None,
                     goal_title=None, goal_target_pts=None, goal_current_pts=None,
                     osd_chat_enabled=None):
        if ticker_enabled is not None:
            self.ticker_enabled = bool(ticker_enabled)
        if ticker_text is not None:
            self.ticker_text = str(ticker_text)
        if goal_enabled is not None:
            self.goal_enabled = bool(goal_enabled)
        if goal_title is not None:
            self.goal_title = str(goal_title).strip() or "Yayın Hedefi"
        if goal_target_pts is not None:
            try:
                self.goal_target_pts = max(0.1, float(goal_target_pts))
            except (TypeError, ValueError):
                pass
        if goal_current_pts is not None:
            try:
                self.goal_current_pts = max(0.0, float(goal_current_pts))
            except (TypeError, ValueError):
                pass
        if osd_chat_enabled is not None:
            self.osd_chat_enabled = bool(osd_chat_enabled)

    def set_audio_mixer(self, audio_mode=None, desktop_volume=None, mic_volume=None,
                        desktop_muted=None, mic_muted=None, mic_device=None):
        if audio_mode is not None and audio_mode in AUDIO_MODES:
            self.audio_mode = audio_mode
        if desktop_volume is not None:
            try:
                self.desktop_volume = max(0.0, min(1.5, float(desktop_volume)))
            except (TypeError, ValueError):
                pass
        if mic_volume is not None:
            try:
                self.mic_volume = max(0.0, min(1.5, float(mic_volume)))
            except (TypeError, ValueError):
                pass
        if desktop_muted is not None:
            self.desktop_muted = bool(desktop_muted)
        if mic_muted is not None:
            self.mic_muted = bool(mic_muted)
        if mic_device is not None:
            self.mic_device = mic_device
            self.audio_device = mic_device

    # ------------------------------------------------- yerel kayıt & snapshot
    @staticmethod
    def _default_recordings_dir() -> str:
        base = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "recordings"))
        os.makedirs(base, exist_ok=True)
        return base

    def start_recording(self, out_dir: str | None = None) -> str | None:
        target_dir = out_dir or self._default_recordings_dir()
        size = (OUT_PC_W, OUT_PC_H) if self._pc_wanted() else (OUT_MOB_W, OUT_MOB_H)
        fmp4_path = self.fmp4_recorder.start(target_dir, size, max(10, int(self.fps)))
        if fmp4_path:
            self.record_path = fmp4_path
            self.record_start_ts = self.fmp4_recorder.record_start_ts
            self.recording = True
            return fmp4_path
        if cv2 is None or np is None:
            self.on_status("Kayıt için FFmpeg, PyAV veya OpenCV (cv2) gerekli")
            return None
        with self._rec_lock:
            if self.recording and self._rec_writer is not None:
                return self.record_path
            os.makedirs(target_dir, exist_ok=True)
            ts = time.strftime("%Y%m%d_%H%M%S")
            path = os.path.join(target_dir, f"KaleStudio_{ts}.avi")
            fourcc = cv2.VideoWriter_fourcc(*"MJPG")
            writer = cv2.VideoWriter(path, fourcc, float(max(5, self.fps)), size)
            if writer is None or not writer.isOpened():
                self.on_status("Video kaydedici açılamadı")
                return None
            self._rec_writer = writer
            self._rec_size = size
            self._rec_next_t = 0.0
            self.record_path = path
            self.record_start_ts = time.time()
            self.recording = True
        self.on_status(f"⏺ Yerel kayıt başladı: {os.path.basename(path)}")
        return path

    def stop_recording(self) -> str:
        if self.fmp4_recorder.recording:
            saved_mp4 = self.fmp4_recorder.stop()
            self.recording = False
            self.record_start_ts = 0.0
            return saved_mp4
        saved = ""
        with self._rec_lock:
            writer = self._rec_writer
            self._rec_writer = None
            self._rec_size = None
            if self.recording:
                saved = self.record_path
            self.recording = False
            self.record_start_ts = 0.0
        if writer is not None:
            try:
                writer.release()
            except Exception:
                pass
        if saved:
            self.on_status(f"⏹ Kayıt kaydedildi: {saved}")
        return saved

    def save_instant_clip(self, out_dir: str | None = None) -> str | None:
        target_dir = out_dir or self._default_recordings_dir()
        return self.replay_buffer.save_clip(target_dir, self.governor)

    def _write_record_frame(self, port_img, land_img):
        if not self.recording:
            return
        img = land_img if (self._pc_wanted() and land_img is not None) else (port_img or land_img)
        if img is None:
            return
        if self.fmp4_recorder.recording:
            self.fmp4_recorder.push_video_pil(img)
            return
        if np is None or cv2 is None:
            return
        with self._rec_lock:
            writer = self._rec_writer
            size = self._rec_size
            if not self.recording or writer is None or size is None:
                return
            try:
                if img.size != size:
                    img = self._fit_box(img, size[0], size[1])
                bgr = cv2.cvtColor(np.asarray(img, dtype=np.uint8), cv2.COLOR_RGB2BGR)
                writer.write(bgr)
            except Exception:
                pass

    def save_snapshot(self, out_dir: str | None = None) -> str | None:
        img = self._last_pc_img if (self._pc_wanted() and self._last_pc_img is not None) else (
            self._last_port_img or self._last_pc_img
        )
        if img is None:
            self.on_status("Anlık kare için henüz görüntü yok")
            return None
        target_dir = out_dir or self._default_recordings_dir()
        os.makedirs(target_dir, exist_ok=True)
        path = os.path.join(target_dir, f"Snapshot_{time.strftime('%Y%m%d_%H%M%S')}.png")
        try:
            img.save(path, "PNG")
            self.on_status(f"📸 Ekran görüntüsü kaydedildi: {path}")
            return path
        except Exception as e:
            self.on_status(f"Ekran görüntüsü hatası: {e}")
            return None

    # ---------------------------------------------------------------- video
    def _close_sct(self):
        sct = getattr(self._tls_sct, "sct", None)
        self._tls_sct.sct = None
        if sct is not None:
            try:
                sct.close()
            except Exception:
                pass
        sct_legacy = self._sct
        self._sct = None
        if sct_legacy is not None:
            try:
                sct_legacy.close()
            except Exception:
                pass

    @staticmethod
    def _has_real_interior_pixels(img: Image.Image | None) -> bool:
        """Pencere kenarlığı 1px beyaz olup içi %100 siyah olan sahte DirectX/Chrome karelerini reddeder."""
        if img is None:
            return False
        w, h = img.size
        if w < 24 or h < 24:
            return img.getbbox() is not None
        inner = img.crop((w // 10, h // 8, max(w // 10 + 4, w * 9 // 10), max(h // 8 + 4, h * 7 // 8)))
        if inner.getbbox() is None:
            return False
        if np is not None:
            arr = np.asarray(inner, dtype=np.uint8)
            return int(arr.max()) > 5
        return True

    def _grab_screen(self, region=None, allow_wgc: bool = True):
        # Tier 1: Direct3D11 Windows.Graphics.Capture (Optimus dual-GPU, DX12/Vulkan, HDR, 0 GDI handle!)
        if allow_wgc and region is None and self.monitor >= 1 and self.wgc_engine.available:
            wgc_im = self.wgc_engine.grab_monitor(self.monitor)
            if wgc_im is not None:
                self._grab_fail_streak = 0
                self._grab_err_logged = False
                return wgc_im

        # Tier 2: Thread-Local Clamped MSS (5.0s circuit-breaker only after 3 consecutive failures)
        if mss is None:
            return None
        now = time.time()
        if now < self._grab_blocked_until:
            return None
        img = None
        try:
            sct = getattr(self._tls_sct, "sct", None)
            if sct is None:
                _bind_input_desktop()
                mss_cls = getattr(mss, "MSS", mss.mss)
                sct = mss_cls()
                self._tls_sct.sct = sct
            mons = sct.monitors
            if region is not None:
                rx, ry, rw, rh = [int(v) for v in region]
                vmon = mons[0]
                vx0, vy0 = int(vmon["left"]), int(vmon["top"])
                vx1, vy1 = vx0 + int(vmon["width"]), vy0 + int(vmon["height"])
                cl_x0 = max(vx0, min(rx, vx1 - 16))
                cl_y0 = max(vy0, min(ry, vy1 - 16))
                cl_x1 = max(cl_x0 + 16, min(rx + max(16, rw), vx1))
                cl_y1 = max(cl_y0 + 16, min(ry + max(16, rh), vy1))
                m = {"left": cl_x0, "top": cl_y0, "width": cl_x1 - cl_x0, "height": cl_y1 - cl_y0}
            else:
                idx = self.monitor if 0 <= self.monitor < len(mons) else (1 if len(mons) > 1 else 0)
                m = mons[idx]
            shot = sct.grab(m)
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            self._grab_fail_streak = 0
            self._grab_err_logged = False
        except Exception:
            self._close_sct()
            self._grab_fail_streak += 1
            if self._grab_fail_streak >= 3:
                self._grab_blocked_until = now + 5.0
                if not self._grab_err_logged:
                    self._grab_err_logged = True
                    try:
                        self.on_status("Ekran yakalama engellendi (kilitli ekran/UAC) — 5sn koruma devrede")
                    except Exception:
                        pass
            return None
        if img is not None and img.getbbox() is None:
            img = None
        return img

    def _window_status_card(self, title: str, subtitle: str):
        w, h = OUT_PC_W, OUT_PC_H
        img = Image.new("RGB", (w, h), C_BG)
        d = ImageDraw.Draw(img)
        for y in range(0, h, 48):
            d.line([(0, y), (w, y)], fill=(18, 22, 38))
        for x in range(0, w, 48):
            d.line([(x, 0), (x, h)], fill=(18, 22, 38))
        f1, f2 = _font(32), _font(20, bold=False)
        d.rounded_rectangle([140, 220, w - 140, h - 220], radius=22, fill=(18, 22, 36), outline=C_CYAN, width=2)
        d.text(((w - _text_w(d, title, f1)) // 2, 305), title, fill=C_CYAN, font=f1)
        d.text(((w - _text_w(d, subtitle, f2)) // 2, 365), subtitle, fill=C_MUTED, font=f2)
        return img

    def _close_win_gdi(self):
        handles = _init_win32_gdi()
        hdc_screen = self._win_hdc_screen
        hdc_mem = self._win_hdc_mem
        hbmp = self._win_hbmp
        old_obj = self._win_old_obj
        self._win_hdc_screen = None
        self._win_hdc_mem = None
        self._win_hbmp = None
        self._win_old_obj = None
        self._win_buf = None
        self._win_dims = None
        if handles is None:
            return
        u32, g32, _dwm, _ = handles
        if hdc_mem and old_obj:
            try:
                g32.SelectObject(hdc_mem, old_obj)
            except Exception:
                pass
        if hbmp:
            try:
                g32.DeleteObject(hbmp)
            except Exception:
                pass
        if hdc_mem:
            try:
                g32.DeleteDC(hdc_mem)
            except Exception:
                pass
        if hdc_screen:
            try:
                u32.ReleaseDC(0, hdc_screen)
            except Exception:
                pass

    def _grab_window(self, hwnd: int):
        """Seçili Win32 penceresini kalıcı GDI bağlamıyla (0 sızıntı) PrintWindow + saf SRCCOPY ile yakalar."""
        handles = _init_win32_gdi()
        if handles is None:
            return None
        u32, g32, dwm, _ = handles
        now = time.time()
        if not hwnd or not u32.IsWindow(hwnd):
            if self.target_window_title and (now - self._last_hwnd_search_ts) >= 1.5:
                self._last_hwnd_search_ts = now
                wanted = self.target_window_title.lower()
                for winfo in list_capturable_windows():
                    t = winfo["title"].lower()
                    if t == wanted or wanted in t:
                        self.target_hwnd = winfo["hwnd"]
                        hwnd = winfo["hwnd"]
                        break
            if not hwnd or not u32.IsWindow(hwnd):
                return self._window_status_card(
                    "PENCERE BEKLENİYOR",
                    f"Hedef pencere açık değil: {self.target_window_title or 'Seçilmedi'}",
                )

        if u32.IsIconic(hwnd):
            if self._last_window_img is not None:
                return self._last_window_img
            return self._window_status_card(
                "PENCERE SİMGE DURUMUNDA",
                f"{self.target_window_title or 'Seçili pencere'} küçültüldü",
            )

        # Tier 1: Direct3D11 Windows.Graphics.Capture by exact HWND (captures Chrome, Discord, DX11/DX12, Vulkan, Optimus!)
        if self.wgc_engine.available:
            wgc_win = self.wgc_engine.grab_window(hwnd)
            if self._has_real_interior_pixels(wgc_win):
                self._last_window_img = wgc_win
                self._grab_err_logged = False
                return wgc_win

        if now < self._grab_blocked_until:
            return self._last_window_img

        wr = wintypes.RECT()
        if not u32.GetWindowRect(hwnd, ctypes.byref(wr)):
            return self._last_window_img
        ww = int(wr.right - wr.left)
        wh = int(wr.bottom - wr.top)
        if ww <= 8 or wh <= 8 or ww > 8192 or wh > 8192:
            return self._last_window_img

        er = wintypes.RECT()
        has_ext = False
        if dwm is not None:
            if dwm.DwmGetWindowAttribute(hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(er), ctypes.sizeof(er)) == 0:
                if (er.right - er.left) > 8 and (er.bottom - er.top) > 8:
                    has_ext = True

        try:
            if self._win_dims != (ww, wh) or self._win_hdc_mem is None or self._win_hbmp is None:
                self._close_win_gdi()
                hdc_screen = u32.GetDC(0)
                if not hdc_screen:
                    return self._last_window_img
                self._win_hdc_screen = hdc_screen
                hdc_mem = g32.CreateCompatibleDC(hdc_screen)
                if not hdc_mem:
                    self._close_win_gdi()
                    return self._last_window_img
                self._win_hdc_mem = hdc_mem
                hbmp = g32.CreateCompatibleBitmap(hdc_screen, ww, wh)
                if not hbmp:
                    self._close_win_gdi()
                    return self._last_window_img
                self._win_hbmp = hbmp
                old_obj = g32.SelectObject(hdc_mem, hbmp)
                if not old_obj:
                    self._close_win_gdi()
                    return self._last_window_img
                self._win_old_obj = old_obj
                self._win_buf = ctypes.create_string_buffer(ww * wh * 4)
                self._win_dims = (ww, wh)

            hdc_screen = self._win_hdc_screen
            hdc_mem = self._win_hdc_mem
            hbmp = self._win_hbmp
            buf = self._win_buf

            bmi = _BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.biWidth = ww
            bmi.biHeight = -wh  # top-down DIB
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = 0  # BI_RGB

            img = None
            # Tier 2: PrintWindow + İç İstemci Alanı Siyah-Ekran Doğrulaması
            if u32.PrintWindow(hwnd, hdc_mem, _PW_RENDERFULLCONTENT):
                lines = g32.GetDIBits(hdc_mem, hbmp, 0, wh, buf, ctypes.byref(bmi), 0)
                if lines > 0:
                    cand = Image.frombytes("RGB", (ww, wh), buf.raw, "raw", "BGRX")
                    if self._has_real_interior_pixels(cand):
                        img = cand

            if img is None:
                # Tier 3: DWM Görünür Ekran Bölgesi Yakalama + saf SRCCOPY yedeği
                rx0 = int(er.left) if has_ext else int(wr.left)
                ry0 = int(er.top) if has_ext else int(wr.top)
                rw0 = int(er.right - er.left) if has_ext else ww
                rh0 = int(er.bottom - er.top) if has_ext else wh
                dwm_crop = self._grab_screen(region=(rx0, ry0, rw0, rh0), allow_wgc=False)
                if self._has_real_interior_pixels(dwm_crop):
                    self._last_window_img = dwm_crop
                    self._grab_err_logged = False
                    return dwm_crop
                if g32.BitBlt(hdc_mem, 0, 0, ww, wh, hdc_screen, int(wr.left), int(wr.top), _SRCCOPY):
                    lines = g32.GetDIBits(hdc_mem, hbmp, 0, wh, buf, ctypes.byref(bmi), 0)
                    if lines > 0:
                        cand = Image.frombytes("RGB", (ww, wh), buf.raw, "raw", "BGRX")
                        if self._has_real_interior_pixels(cand):
                            img = cand

            if img is None:
                return self._last_window_img

            if has_ext:
                cl = max(0, int(er.left - wr.left))
                ct = max(0, int(er.top - wr.top))
                cr = min(ww, int(er.right - wr.left))
                cb = min(wh, int(er.bottom - wr.top))
                if (cr - cl) >= 16 and (cb - ct) >= 16 and (cl > 0 or ct > 0 or cr < ww or cb < wh):
                    img = img.crop((cl, ct, cr, cb))

            self._last_window_img = img
            self._grab_err_logged = False
            return img
        except Exception:
            self._close_win_gdi()
            self._grab_blocked_until = now + 5.0
            if not self._grab_err_logged:
                self._grab_err_logged = True
                try:
                    self.on_status("Pencere yakalama geçici olarak engellendi — önbellek/test karesi")
                except Exception:
                    pass
            return self._last_window_img

    def _acquire_source_frame(self):
        """Seçili OBS capture_mode kaynağına göre ham RGB kaynağını döndürür."""
        mode = self.capture_mode
        if mode == "camera_only":
            self.test_pattern_active = False
            return self._get_pip_image(OUT_PC_W, OUT_PC_H)
        if mode == "image":
            self.test_pattern_active = False
            if self._custom_bg_img is not None:
                return self._custom_bg_img
            return self._window_status_card("GÖRSEL KAYNAĞI SEÇİLMEDİ", "Lütfen Kaynak sekmesinden bir görsel dosyası seçin")
        if not self.capture_screen:
            self.test_pattern_active = True
            return self._test_pattern()
        src = None
        if mode == "game_auto":
            fg_hwnd, fg_title = self.wgc_engine.detect_foreground_game_hwnd(os.getpid())
            if fg_hwnd:
                if fg_title and fg_title != self.target_window_title:
                    self.target_window_title = fg_title
                src = self._grab_window(fg_hwnd)
            if src is None:
                src = self._grab_screen()
        elif mode == "window":
            src = self._grab_window(self.target_hwnd)
        elif mode == "region" and self.crop_rect is not None:
            src = self._grab_screen(region=self.crop_rect, allow_wgc=False)
        else:
            src = self._grab_screen()
        self.test_pattern_active = src is None
        if src is None:
            src = self._test_pattern()
        return src

    def _test_pattern(self):
        """Ekran yakalanamadığında 16:9 sentetik 'masaüstü' (1280x720) üretir; mod hattından geçer."""
        t = time.time()
        w, h = OUT_PC_W, OUT_PC_H
        img = Image.new("RGB", (w, h), C_BG)
        d = ImageDraw.Draw(img)
        for y in range(0, h, 40):
            d.line([(0, y), (w, y)], fill=(20, 24, 40))
        for x in range(0, w, 40):
            d.line([(x, 0), (x, h)], fill=(18, 21, 34))
        cx, cy = w // 2, h // 2
        for k in range(5):
            r = 60 + k * 45 + int(18 * math.sin(t * 2 + k))
            d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=C_CYAN, width=3)
        a = t * 1.5
        d.line([(cx, cy), (cx + 260 * math.cos(a), cy + 260 * math.sin(a))], fill=C_GOLD, width=6)
        f1, f2 = _font(34), _font(22, bold=False)
        s1 = "KALESTUDIO  TEST PATTERN  •  16:9"
        d.text(((w - _text_w(d, s1, f1)) // 2, 40), s1, fill=C_CYAN, font=f1)
        s2 = time.strftime("%H:%M:%S")
        d.text(((w - _text_w(d, s2, f1)) // 2, 90), s2, fill=C_GOLD, font=f1)
        s3 = "Ekran yakalanamıyor — test görüntüsü"
        d.text(((w - _text_w(d, s3, f2)) // 2, h - 70), s3, fill=C_MUTED, font=f2)
        return img

    # ------------------------------------------------------- compose helpers
    @staticmethod
    def _fit_box(img, w, h, bg=(0, 0, 0)):
        """img'yi HİÇ KIRPMADAN w x h kutusuna sığdırır (en-boy korunur, gerekirse letterbox)."""
        iw, ih = img.size
        if (iw, ih) == (w, h):
            return img
        resamp = Image.BOX if (w <= iw and h <= ih) else Image.BILINEAR
        if abs(iw / ih - w / h) < 0.01:
            return img.resize((w, h), resamp)
        s = min(w / iw, h / ih)
        nw, nh = max(1, int(iw * s)), max(1, int(ih * s))
        out = Image.new("RGB", (w, h), bg)
        out.paste(img.resize((nw, nh), resamp), ((w - nw) // 2, (h - nh) // 2))
        return out

    def _round_mask(self, w, h, r):
        key = (w, h, r)
        m = self._mask_cache.get(key)
        if m is None:
            m = Image.new("L", (w, h), 0)
            d = ImageDraw.Draw(m)
            try:
                d.rounded_rectangle([0, 0, w - 1, h - 1], radius=r, fill=255)
            except Exception:
                d.rectangle([0, 0, w - 1, h - 1], fill=255)
            if len(self._mask_cache) > 32:
                self._mask_cache.clear()
            self._mask_cache[key] = m
        return m

    def _pill(self, canvas, xy, text, font, fg=C_FG, bg=(10, 12, 20, 170), dot=None, anchor_right=False):
        """Yarı saydam yuvarlatılmış rozet. xy = sol-üst (anchor_right ise sağ-üst)."""
        d = ImageDraw.Draw(canvas)
        tw = _text_w(d, text, font)
        fh = getattr(font, "size", 14)
        pad_x, pad_y = 12, 6
        dot_w = (fh // 2 + 8) if dot else 0
        w, h = tw + pad_x * 2 + dot_w, fh + pad_y * 2 + 2
        x, y = xy
        if anchor_right:
            x -= w
        key = (w, h, bg)
        pill = self._card_cache.get(key)
        if pill is None:
            pill = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            pd = ImageDraw.Draw(pill)
            try:
                pd.rounded_rectangle([0, 0, w - 1, h - 1], radius=h // 2, fill=bg,
                                     outline=(0, 245, 212, 200), width=1)
            except Exception:
                pd.rectangle([0, 0, w - 1, h - 1], fill=bg)
            if len(self._card_cache) > 64:
                self._card_cache.clear()
            self._card_cache[key] = pill
        canvas.paste(pill, (x, y), pill)
        tx = x + pad_x
        if dot:
            r = fh // 4 + 1
            cy = y + h // 2
            d.ellipse([tx, cy - r, tx + 2 * r, cy + r], fill=dot)
            tx += dot_w
        d.text((tx, y + pad_y - 1), text, fill=fg, font=font)
        return w, h

    def _get_pip_image(self, w, h):
        with self._cam_lock:
            cam = self._latest_cam_img
        if cam is None:
            cam = self._make_synthetic_cam_frame()
            with self._cam_lock:
                self._latest_cam_img = cam
        return ImageOps.fit(cam, (w, h), Image.BILINEAR)

    def _pip_dims(self, base_w):
        """pip_scale_pct ve pip_shape'e göre (w, h) hesaplar."""
        frac = max(0.12, min(0.45, self.pip_scale_pct / 100.0))
        w = max(72, int(base_w * frac))
        if self.pip_shape in ("Daire", "Kare (1:1)"):
            return w, w
        return w, int(w * 3 / 4)

    def _overlay_pip(self, canvas, x, y, w, h):
        """PiP kamerayı (Chroma Key RGBA saydamlığı, Arka Plan Bulanıklığı veya Kutu/Daire/Kare) yerleştirir."""
        cw, ch = canvas.size
        x = max(4, min(int(x), cw - w - 4))
        y = max(4, min(int(y), ch - h - 4))
        cam = self.cam_vfx.process_pil(self._get_pip_image(w, h))
        if cam.mode == "RGBA":
            # Yeşil/Mavi Perde (Chroma Key) aktif: kutu çerçevesiz gerçek alfa kompozitleme!
            r, g, b, a = cam.split()
            canvas.paste(Image.merge("RGB", (r, g, b)), (x, y), a)
            return x, y
        d = ImageDraw.Draw(canvas)
        if self.pip_shape == "Daire":
            r = min(w, h) // 2
            canvas.paste(cam, (x, y), self._round_mask(w, h, r))
            d.ellipse([x - 3, y - 3, x + w + 2, y + h + 2], outline=C_CYAN_DIM, width=2)
            d.ellipse([x - 1, y - 1, x + w, y + h], outline=C_CYAN, width=3)
        else:
            r = max(10, min(w, h) // 9)
            canvas.paste(cam, (x, y), self._round_mask(w, h, r))
            try:
                d.rounded_rectangle([x - 4, y - 4, x + w + 3, y + h + 3], radius=r + 4, outline=C_CYAN_DIM, width=2)
                d.rounded_rectangle([x - 1, y - 1, x + w, y + h], radius=r + 1, outline=C_CYAN, width=3)
            except Exception:
                d.rectangle([x - 1, y - 1, x + w, y + h], outline=C_CYAN, width=3)
        if self.cam_real and self.pip_shape != "Daire":
            self._pill(canvas, (x + 6, y + 6), "CAM", _font(10), dot=C_RED)
        return x, y

    @staticmethod
    def _corner_xy(pos, cw, ch, w, h, mx, my_top, my_bottom=None):
        my_bottom = my_top if my_bottom is None else my_bottom
        right = pos in ("Sağ-Alt", "Sağ-Üst", "Alt-Sağ", "Üst-Sağ", "İç Sağ-Alt", "İç Sağ-Üst")
        top = pos in ("Sağ-Üst", "Sol-Üst", "Üst-Merkez", "Üst-Sol", "Üst-Sağ", "İç Sağ-Üst", "İç Sol-Üst")
        if pos in ("Alt-Merkez", "Üst-Merkez", "Mobil-Üst-Dock"):
            x = (cw - w) // 2
        else:
            x = cw - w - mx if right else mx
        y = my_top if top else ch - h - my_bottom
        return x, y

    @staticmethod
    def _win_box_xy(pos: str, cw: int, ch: int, dw: int, dh: int, custom_xy, mx: int, my_top: int, my_bottom: int):
        if pos == "Serbest (Sürükle)":
            dx = max(4, min(int(custom_xy[0]) - dw // 2, cw - dw - 4))
            dy = max(4, min(int(custom_xy[1]) - dh // 2, ch - dh - 4))
            return dx, dy
        if pos == "Merkez":
            return (cw - dw) // 2, (ch - dh) // 2
        if pos == "Üst-Merkez":
            return (cw - dw) // 2, my_top
        if pos == "Alt-Merkez":
            return (cw - dw) // 2, ch - dh - my_bottom
        return DesktopStreamer._corner_xy(pos, cw, ch, dw, dh, mx, my_top, my_bottom)

    @staticmethod
    def _render_blurred_grid_bg(crop: Image.Image, small_size, out_size, brightness: float = 0.32):
        small = crop.resize(small_size, Image.BILINEAR).filter(ImageFilter.GaussianBlur(radius=6))
        small = ImageEnhance.Brightness(small).enhance(brightness)
        bg = small.resize(out_size, Image.BILINEAR)
        ow, oh = out_size
        d = ImageDraw.Draw(bg)
        for y in range(0, oh, 48):
            d.line([(0, y), (ow, y)], fill=(16, 30, 44))
        for x in range(0, ow, 48):
            d.line([(x, 0), (x, oh)], fill=(14, 24, 38))
        return bg

    # ------------------------------------------------------- layout renderers
    def _landscape_background(self, src):
        """Bulanık + %28 parlaklık + siberpunk ızgara 16:9 arka plan (8 karede bir güncellenir)."""
        seq = self._land_bg_cache_seq
        self._land_bg_cache_seq += 1
        if self._land_bg_cache_img is not None and (seq % 8 != 0):
            return self._land_bg_cache_img.copy()
        bg = self._render_blurred_grid_bg(src, (160, 90), (OUT_PC_W, OUT_PC_H), brightness=0.28)
        self._land_bg_cache_img = bg
        return bg.copy()

    def _to_landscape_pc(self, img: Image.Image) -> Image.Image:
        """Masaüstünü 1280x720 tuvaline tam ekran ya da sürüklenebilir/ölçeklenebilir kutu olarak çizer + PiP."""
        is_full_default = self.win_scale_pc_pct >= 100 and (
            self.win_position == "Otomatik (Merkez)"
            or (self.win_position == "Serbest (Sürükle)" and self.win_custom_pc == (OUT_PC_W // 2, OUT_PC_H // 2))
        )
        if is_full_default:
            out = self._fit_box(img, OUT_PC_W, OUT_PC_H)
            out = out.copy() if out is img else out
            self.last_win_rect_pc = (0, 0, OUT_PC_W, OUT_PC_H)
        else:
            out = self._landscape_background(img)
            dw = max(320, min(OUT_PC_W - 8, int(round(OUT_PC_W * (self.win_scale_pc_pct / 100.0)))))
            dh = max(180, min(OUT_PC_H - 8, int(round(dw * 9 / 16))))
            if self.win_position == "Otomatik (Merkez)":
                dx, dy = (OUT_PC_W - dw) // 2, (OUT_PC_H - dh) // 2
            else:
                dx, dy = self._win_box_xy(self.win_position, OUT_PC_W, OUT_PC_H, dw, dh, self.win_custom_pc, 20, 20, 20)
            desk = self._fit_box(img, dw, dh)
            out.paste(desk, (dx, dy), self._round_mask(dw, dh, 10))
            d = ImageDraw.Draw(out)
            try:
                d.rounded_rectangle([dx - 2, dy - 2, dx + dw + 1, dy + dh + 1], radius=12, outline=C_CYAN, width=2)
            except Exception:
                d.rectangle([dx - 2, dy - 2, dx + dw + 1, dy + dh + 1], outline=C_CYAN, width=2)
            self.last_win_rect_pc = (dx, dy, dw, dh)
        pos = self.pip_position
        if self.pip_enabled and self.capture_mode != "camera_only":
            w, h = self._pip_dims(OUT_PC_W)
            if pos == "Serbest (Sürükle)":
                cx, cy = self.pip_custom_pc
                x, y = cx - w // 2, cy - h // 2
            else:
                x, y = self._corner_xy(pos, OUT_PC_W, OUT_PC_H, w, h, 22, 22)
            px, py = self._overlay_pip(out, x, y, w, h)
            self.last_pip_rect_pc = (px, py, w, h)
        badge_right = self.pip_enabled and self.capture_mode != "camera_only" and pos in ("Sol-Üst", "Üst-Sol", "İç Sol-Üst")
        bx = OUT_PC_W - 16 if badge_right else 16
        badge_txt = "CANLI • 16:9 PENCERE" if self.capture_mode == "window" else (
            "CANLI • BÖLGE" if self.capture_mode == "region" else "CANLI • 16:9 TAM EKRAN"
        )
        self._pill(out, (bx, 14), badge_txt, _font(15), dot=C_RED, anchor_right=badge_right)
        return out

    def _portrait_background(self, src):
        """Bulanık + %32 parlaklık + siberpunk ızgara arka plan (8 karede bir güncellenir => sıfır CPU yükü)."""
        seq = self._bg_cache_seq
        self._bg_cache_seq += 1
        if self._bg_cache_img is not None and (seq % 8 != 0):
            return self._bg_cache_img.copy()
        w, h = src.size
        tw = int(h * 9 / 16)
        if tw <= w:
            x0 = (w - tw) // 2
            crop = src.crop((x0, 0, x0 + tw, h))
        else:
            crop = src
        bg = self._render_blurred_grid_bg(crop, (90, 160), (OUT_MOB_W, OUT_MOB_H), brightness=0.32)
        self._bg_cache_img = bg
        return bg.copy()

    def _portrait_header(self, out, title="KALE STUDIO"):
        self._pill(out, (24, 28), title, _font(18), fg=C_CYAN)
        self._pill(out, (OUT_MOB_W - 24, 28), "CANLI", _font(18), dot=C_RED, anchor_right=True)

    def _info_card(self, out, y):
        cw, chh = 640, 110
        x = (OUT_MOB_W - cw) // 2
        key = ("card", cw, chh)
        card = self._card_cache.get(key)
        if card is None:
            card = Image.new("RGBA", (cw, chh), (0, 0, 0, 0))
            cd = ImageDraw.Draw(card)
            try:
                cd.rounded_rectangle([0, 0, cw - 1, chh - 1], radius=18, fill=(10, 12, 22, 190),
                                     outline=(0, 245, 212, 220), width=2)
            except Exception:
                cd.rectangle([0, 0, cw - 1, chh - 1], fill=(10, 12, 22, 190))
            cd.line([(22, chh - 26), (cw - 22, chh - 26)], fill=(255, 215, 0, 120), width=1)
            self._card_cache[key] = card
        out.paste(card, (x, y), card)
        d = ImageDraw.Draw(out)
        f1, f2, f3 = _font(26), _font(30), _font(15, bold=False)
        d.text((x + 24, y + 16), "KALE STUDIO • TAM EKRAN MOBİL YAYIN", fill=C_CYAN, font=f1)
        clock = time.strftime("%H:%M:%S")
        d.text((x + cw - 24 - _text_w(d, clock, f2), y + 50), clock, fill=C_GOLD, font=f2)
        sub = "Kesintisiz 16:9 masaüstü • 9:16 tuval"
        if self.pip_enabled:
            sub += " • Yayıncı kamerası"
        d.text((x + 24, y + 58), sub, fill=C_MUTED, font=f3)

    def _to_portrait_fit(self, img: Image.Image) -> Image.Image:
        """Masaüstünü 9:16 tuvaline sürüklenebilir/ölçeklenebilir kutu olarak yerleştirir + esnek PiP."""
        out = self._portrait_background(img)
        dw = max(240, min(OUT_MOB_W - 8, int(round(OUT_MOB_W * (self.win_scale_pct / 100.0)))))
        dh = max(135, min(OUT_MOB_H - 120, int(round(dw * 9 / 16))))
        pos = self.pip_position
        w, h = self._pip_dims(780)
        top_outside = self.pip_enabled and self.capture_mode != "camera_only" and pos in ("Üst-Merkez", "Üst-Sol", "Üst-Sağ", "Sol-Üst", "Sağ-Üst")
        if self.win_position == "Otomatik (Merkez)":
            dx = (OUT_MOB_W - dw) // 2
            dy = min(340, 134 + h + 14) if top_outside else 176
        else:
            dx, dy = self._win_box_xy(self.win_position, OUT_MOB_W, OUT_MOB_H, dw, dh, self.win_custom_mob, 12, 84, 140)
        self.last_win_rect_mob = (dx, dy, dw, dh)
        desk = self._fit_box(img, dw, dh)
        out.paste(desk, (dx, dy), self._round_mask(dw, dh, 10))
        d = ImageDraw.Draw(out)
        try:
            d.rounded_rectangle([dx - 2, dy - 2, dx + dw + 1, dy + dh + 1], radius=12, outline=C_CYAN, width=2)
        except Exception:
            d.rectangle([dx - 2, dy - 2, dx + dw + 1, dy + dh + 1], outline=C_CYAN, width=2)
        if self.pip_enabled and self.capture_mode != "camera_only":
            if pos == "Serbest (Sürükle)":
                cx, cy = self.pip_custom_mob
                x = max(8, min(cx - w // 2, OUT_MOB_W - w - 8))
                y = max(16, min(cy - h // 2, OUT_MOB_H - h - 16))
            elif pos == "Üst-Merkez":
                x, y = (OUT_MOB_W - w) // 2, max(24, dy - h - 14) if dy > h + 38 else 132
            elif pos in ("Üst-Sol", "Sol-Üst"):
                x, y = max(12, dx + 4), max(24, dy - h - 14) if dy > h + 38 else 132
            elif pos in ("Üst-Sağ", "Sağ-Üst"):
                x, y = min(OUT_MOB_W - w - 12, dx + dw - w - 4), max(24, dy - h - 14) if dy > h + 38 else 132
            elif pos == "İç Sol-Üst":
                x, y = dx + 10, dy + 10
            elif pos == "İç Sağ-Üst":
                x, y = dx + dw - w - 10, dy + 10
            elif pos == "İç Sol-Alt":
                x, y = dx + 10, dy + dh - h - 10
            elif pos == "İç Sağ-Alt":
                x, y = dx + dw - w - 10, dy + dh - h - 10
            elif pos in ("Alt-Sol", "Sol-Alt"):
                x, y = max(12, dx + 4), min(OUT_MOB_H - h - 16, dy + dh + 16)
            elif pos in ("Alt-Sağ", "Sağ-Alt"):
                x, y = min(dx + dw - w - 4, OUT_MOB_W - w - 12), min(OUT_MOB_H - h - 16, dy + dh + 16)
            else:  # "Alt-Merkez" / "Mobil-Üst-Dock"
                x, y = (OUT_MOB_W - w) // 2, min(OUT_MOB_H - h - 16, dy + dh + 16)
            px, py = self._overlay_pip(out, x, y, w, h)
            self.last_pip_rect_mob = (px, py, w, h)
        return out

    @staticmethod
    def _to_portrait(img, x_ratio=0.5):
        """16:9 -> 9:16: dikey şerit kırpma (x_ratio ile yatay kaydırılabilir)."""
        w, h = img.size
        target = OUT_MOB_W / OUT_MOB_H
        cw = int(h * target)
        if cw <= w:
            xr = max(0.0, min(1.0, float(x_ratio)))
            x0 = int(round((w - cw) * xr))
            img = img.crop((x0, 0, x0 + cw, h))
        else:
            ch = int(w / target)
            y0 = (h - ch) // 2
            img = img.crop((0, y0, w, y0 + ch))
        return img.resize((OUT_MOB_W, OUT_MOB_H), Image.BILINEAR)

    def _to_portrait_crop(self, img: Image.Image) -> Image.Image:
        """Merkez şerit kırpma (mobile_crop) + sürüklenebilir pencere / ölçek + esnek PiP kamera."""
        xr = (self.win_custom_mob[0] / float(OUT_MOB_W)) if self.win_position == "Serbest (Sürükle)" else 0.5
        cropped = self._to_portrait(img, x_ratio=xr)
        if self.win_scale_pct < 100:
            out = self._portrait_background(img)
            dw = max(252, min(OUT_MOB_W - 8, int(round(OUT_MOB_W * (self.win_scale_pct / 100.0)))))
            dh = max(448, min(OUT_MOB_H - 16, int(round(dw * OUT_MOB_H / OUT_MOB_W))))
            dx, dy = (OUT_MOB_W - dw) // 2, (OUT_MOB_H - dh) // 2
            if self.win_position != "Otomatik (Merkez)":
                dx, dy = self._win_box_xy(self.win_position, OUT_MOB_W, OUT_MOB_H, dw, dh, self.win_custom_mob, 12, 48, 48)
            box = cropped.resize((dw, dh), Image.BILINEAR)
            out.paste(box, (dx, dy), self._round_mask(dw, dh, 10))
            d = ImageDraw.Draw(out)
            try:
                d.rounded_rectangle([dx - 2, dy - 2, dx + dw + 1, dy + dh + 1], radius=12, outline=C_CYAN, width=2)
            except Exception:
                d.rectangle([dx - 2, dy - 2, dx + dw + 1, dy + dh + 1], outline=C_CYAN, width=2)
            self.last_win_rect_mob = (dx, dy, dw, dh)
        else:
            out = cropped
            self.last_win_rect_mob = (0, 0, OUT_MOB_W, OUT_MOB_H)
        pos = self.pip_position
        if self.pip_enabled and self.capture_mode != "camera_only":
            w, h = self._pip_dims(780)
            if pos == "Serbest (Sürükle)":
                cx, cy = self.pip_custom_mob
                x = max(8, min(cx - w // 2, OUT_MOB_W - w - 8))
                y = max(16, min(cy - h // 2, OUT_MOB_H - h - 16))
            else:
                x, y = self._corner_xy(pos, OUT_MOB_W, OUT_MOB_H, w, h, 80, 132, 340)
            px, py = self._overlay_pip(out, x, y, w, h)
            self.last_pip_rect_mob = (px, py, w, h)
        return out

    # ----------------------------------------------------- yayıncı kamerası
    def _make_synthetic_cam_frame(self):
        """Kamera yoksa: hareketli 'YAYINCI KAMERASI (SİBER AVATAR / CANLI SİNYAL)' karesi (320x240)."""
        t = time.time()
        w, h = SYN_W, SYN_H
        if self._syn_bg is None:
            bg = Image.new("RGB", (w, h), C_BG)
            bd = ImageDraw.Draw(bg)
            for y in range(h):
                k = y / h
                bd.line([(0, y), (w, y)], fill=(int(10 + 22 * k), int(12 + 6 * k), int(26 + 30 * k)))
            self._syn_bg = bg
        img = self._syn_bg.copy()
        d = ImageDraw.Draw(img)
        off = int(t * 20) % 16
        for y in range(-16 + off, h, 16):
            d.line([(0, y), (w, y)], fill=(22, 30, 52))
        cx, cy = w // 2, 104
        r = 54 + int(4 * math.sin(t * 3))
        d.ellipse([cx - r - 6, cy - r - 6, cx + r + 6, cy + r + 6], outline=C_CYAN_DIM, width=2)
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(18, 22, 40), outline=C_CYAN, width=3)
        a0 = (t * 120) % 360
        d.arc([cx - r - 12, cy - r - 12, cx + r + 12, cy + r + 12], a0, a0 + 70, fill=C_GOLD, width=3)
        # stilize yayıncı silüeti
        d.chord([cx - 38, cy + 8, cx + 38, cy + 80], 180, 360, fill=(40, 52, 86), outline=C_CYAN)
        d.ellipse([cx - 20, cy - 34, cx + 20, cy + 6], fill=(46, 60, 98), outline=C_CYAN, width=2)
        d.rectangle([cx - r, cy + 44, cx + r, cy + r + 8], fill=(18, 22, 40))
        d.line([(cx - 14, cy - 16), (cx + 14, cy - 16)], fill=C_CYAN, width=3)  # vizör
        # ses dalgası
        n = 28
        bx0, bw = 22, (w - 44) / n
        base_y = 196
        for i in range(n):
            amp = abs(math.sin(t * 6 + i * 0.55)) * (0.45 + 0.55 * abs(math.sin(t * 1.7 + i * 0.3)))
            bh = 3 + int(16 * amp)
            x = int(bx0 + i * bw)
            d.rectangle([x, base_y - bh, x + int(bw) - 2, base_y + bh // 3], fill=C_CYAN if i % 3 else C_GOLD)
        fb, fs = _font(13), _font(11, bold=False)
        pulse = C_RED if int(t * 2) % 2 == 0 else (120, 30, 45)
        d.rounded_rectangle([6, 6, 128, 26], radius=10, fill=(10, 12, 20), outline=C_CYAN, width=1)
        d.rectangle([12, 11, 24, 21], outline=C_FG, width=1)          # kamera ikonu
        d.polygon([(24, 16), (30, 12), (30, 20)], fill=C_FG)
        d.ellipse([33, 12, 41, 20], fill=pulse)
        d.text((45, 8), "KAMERA AKTİF", fill=C_FG, font=fb)
        clock = time.strftime("%H:%M:%S")
        d.text((w - 8 - _text_w(d, clock, fb), 9), clock, fill=C_GOLD, font=fb)
        s1 = "YAYINCI KAMERASI"
        d.text(((w - _text_w(d, s1, fb)) // 2, 206), s1, fill=C_CYAN, font=fb)
        s2 = "SİBER AVATAR • CANLI SİNYAL"
        d.text(((w - _text_w(d, s2, fs)) // 2, 223), s2, fill=C_MUTED, font=fs)
        return img

    def _open_camera(self, idx):
        if cv2 is None or idx < 0:
            return None
        cap = None
        if sys.platform == "win32":
            backends = []
            if hasattr(cv2, "CAP_DSHOW"):
                backends.append((idx, cv2.CAP_DSHOW))
            if hasattr(cv2, "CAP_MSMF"):
                backends.append((idx, cv2.CAP_MSMF))
            backends.append((idx,))
        else:
            backends = [(idx,)]
        for args in backends:
            try:
                cap = cv2.VideoCapture(*args)
                if cap is not None and cap.isOpened():
                    try:
                        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                    except Exception:
                        pass
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, CAM_W)
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAM_H)
                    cap.set(cv2.CAP_PROP_FPS, CAM_FPS)
                    try:
                        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                    except Exception:
                        pass
                    ok, test_frame = cap.read()
                    if ok and test_frame is not None and test_frame.size > 0:
                        return cap
            except Exception:
                pass
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
                cap = None
        return None

    def _store_cam(self, img, real):
        with self._cam_lock:
            self._latest_cam_img = img
        self.cam_real = real

    def _webcam_loop(self):
        gen = self._cam_gen
        with self._cam_io_lock:
            self._webcam_loop_locked(gen)

    def _webcam_loop_locked(self, gen):
        cap = None
        opened_idx = None
        next_retry = 0.0
        announced = None
        try:
            while self.running and self._cam_gen == gen:
                need_cam = self.pip_enabled or self.capture_mode == "camera_only" or self.scene_mode == "chatting"
                if not need_cam:
                    if cap is not None:
                        cap.release()
                        cap, opened_idx = None, None
                    time.sleep(0.2)
                    continue
                idx = self.cam_index
                if cap is not None and idx != opened_idx:
                    cap.release()
                    cap, opened_idx, next_retry = None, None, 0.0
                if cap is None and idx >= 0 and cv2 is not None and time.time() >= next_retry:
                    cap = self._open_camera(idx)
                    if cap is None:
                        next_retry = time.time() + 3.0
                    else:
                        opened_idx = idx
                if cap is not None:
                    ret, frame = cap.read()
                    if ret and frame is not None:
                        if self.cam_mirror:
                            frame = cv2.flip(frame, 1)
                        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                        self._store_cam(Image.fromarray(rgb), True)
                        if announced != ("real", idx):
                            announced = ("real", idx)
                            self.on_status(f"Yayıncı kamerası aktif (Kamera {idx})")
                        continue
                    cap.release()
                    cap, opened_idx = None, None
                    next_retry = time.time() + 3.0
                if announced != "syn":
                    announced = "syn"
                    self.on_status("Yayıncı kamerası: Siber-Avatar (sanal kamera) aktif")
                self._store_cam(self._make_synthetic_cam_frame(), False)
                time.sleep(1.0 / 12)
        except Exception as e:
            try:
                self.on_status(f"Kamera döngüsü hatası: {e}")
            except Exception:
                pass
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass

    def _start_webcam(self):
        self._cam_gen += 1
        self._webcam_thread = threading.Thread(target=self._webcam_loop, daemon=True)
        return self._webcam_thread

    # ------------------------------------------------- filtre, sahne & katman
    def _apply_color_filter(self, img: Image.Image) -> Image.Image:
        preset = self.color_preset
        br = self.brightness
        ct = self.contrast
        if preset == "Normal" and abs(br - 1.0) < 0.02 and abs(ct - 1.0) < 0.02:
            return img
        out = img
        if abs(br - 1.0) >= 0.02:
            out = ImageEnhance.Brightness(out).enhance(br)
        if abs(ct - 1.0) >= 0.02:
            out = ImageEnhance.Contrast(out).enhance(ct)
        if preset == "Canlı (Vibrant)":
            out = ImageEnhance.Color(out).enhance(1.38)
            out = ImageEnhance.Contrast(out).enhance(1.08)
        elif preset == "Siberpunk Neon":
            out = ImageEnhance.Color(out).enhance(1.45)
            out = ImageEnhance.Contrast(out).enhance(1.16)
            if np is not None:
                arr = np.asarray(out, dtype=np.float32).copy()
                arr[:, :, 0] *= 0.90
                arr[:, :, 1] *= 1.04
                arr[:, :, 2] *= 1.15
                out = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
        elif preset == "Sinematik":
            out = ImageEnhance.Color(out).enhance(0.80)
            out = ImageEnhance.Contrast(out).enhance(1.18)
        elif preset == "Siyah-Beyaz":
            out = ImageOps.grayscale(out).convert("RGB")
        return out

    def _apply_overlays(self, canvas: Image.Image | None, is_portrait: bool = False) -> Image.Image | None:
        if canvas is None:
            return None
        if not (self.ticker_enabled or self.goal_enabled or self.osd_chat_enabled):
            return canvas
        cw, ch = canvas.size
        base_rgba = canvas.convert("RGBA")
        ov = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)

        bottom_margin = 44 if self.ticker_enabled else 12
        # 1) Destek Hedefi Çubuğu
        if self.goal_enabled:
            gw = min(cw - 48, 420 if not is_portrait else 560)
            gh = 36
            gx = (cw - gw) // 2
            gy = 14 if not is_portrait else 88
            d.rounded_rectangle([gx, gy, gx + gw, gy + gh], radius=12, fill=(10, 12, 22, 200),
                                outline=(0, 245, 212, 220), width=1)
            target = max(0.1, float(self.goal_target_pts))
            cur = max(0.0, float(self.goal_current_pts))
            ratio = min(1.0, cur / target)
            bar_x0, bar_y0, bar_w, bar_h = gx + 10, gy + 22, gw - 20, 8
            d.rounded_rectangle([bar_x0, bar_y0, bar_x0 + bar_w, bar_y0 + bar_h], radius=4, fill=(28, 34, 54, 255))
            if ratio > 0.01:
                fw = max(8, int(bar_w * ratio))
                d.rounded_rectangle([bar_x0, bar_y0, bar_x0 + fw, bar_y0 + bar_h], radius=4, fill=(0, 245, 212, 255))
            fg = _font(12)
            lbl_left = self.goal_title[:28]
            lbl_right = f"{cur:.2f} / {target:.2f} Puan ({int(ratio * 100)}%)"
            d.text((gx + 10, gy + 4), lbl_left, fill=C_FG, font=fg)
            d.text((gx + gw - 10 - _text_w(d, lbl_right, fg), gy + 4), lbl_right, fill=C_GOLD, font=fg)

        # 2) Ekran Üstü Son Sohbet / Hediye Kutusu (OSD Chat)
        if self.osd_chat_enabled and self._osd_messages:
            msgs = list(self._osd_messages)[-4:]
            box_w = 400 if not is_portrait else 560
            line_h = 22
            box_h = 16 + len(msgs) * line_h
            bx = 16 if not is_portrait else (cw - box_w) // 2
            by = ch - bottom_margin - box_h - 8
            d.rounded_rectangle([bx, by, bx + box_w, by + box_h], radius=12, fill=(10, 12, 22, 185),
                                outline=(0, 245, 212, 160), width=1)
            fc = _font(13, bold=False)
            for idx, (sender, text, is_tip) in enumerate(msgs):
                line = f"{sender}: {text}"[:56]
                col = C_GOLD if is_tip else C_FG
                d.text((bx + 12, by + 8 + idx * line_h), line, fill=col, font=fc)

        # 3) Kayan Alt Bant (Ticker)
        if self.ticker_enabled and self.ticker_text.strip():
            th = 34
            ty = ch - th
            d.rectangle([0, ty, cw, ch], fill=(10, 12, 22, 220))
            d.line([(0, ty), (cw, ty)], fill=(0, 245, 212, 230), width=2)
            ft = _font(16)
            msg = f"   ★   {self.ticker_text.strip()}   ★   "
            tw = max(80, _text_w(d, msg, ft))
            shift = int(time.time() * 95) % tw
            x_cur = -shift
            while x_cur < cw:
                d.text((x_cur, ty + 7), msg, fill=C_CYAN, font=ft)
                x_cur += tw

        return Image.alpha_composite(base_rgba, ov).convert("RGB")

    def _render_status_scene(self, scene: str, w: int, h: int) -> Image.Image:
        t = time.time()
        img = Image.new("RGB", (w, h), C_BG)
        d = ImageDraw.Draw(img)
        for y in range(0, h, 48):
            d.line([(0, y), (w, y)], fill=(18, 22, 38))
        for x in range(0, w, 48):
            d.line([(x, 0), (x, h)], fill=(16, 20, 34))
        cx, cy = w // 2, h // 2 - 20
        for k in range(3):
            r = 120 + k * 46 + int(10 * math.sin(t * 2.5 + k))
            d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=C_CYAN_DIM if k else C_CYAN, width=2)
        if scene == "starting":
            h_txt, s_txt, accent = "YAYIN BAŞLIYOR", "Hazırlıklar tamamlanıyor • Birazdan yayındayız!", C_CYAN
        elif scene == "brb":
            h_txt, s_txt, accent = "KISA BİR ARA", "Hemen döneceğim • Lütfen ayrılmayın!", C_GOLD
        else:
            dur = int(max(0, t - self.stream_start_ts)) if self.stream_start_ts else 0
            mm, ss = divmod(dur, 60)
            hh, mm = divmod(mm, 60)
            h_txt = "YAYIN SONA ERDİ"
            s_txt = f"İzlediğiniz için teşekkürler • Süre: {hh:02d}:{mm:02d}:{ss:02d} • İzleyici: {self.session_viewers}"
            accent = C_RED
        f1, f2, f3 = _font(36 if w >= 1000 else 30), _font(19, bold=False), _font(22)
        cw_card = min(w - 60, 740)
        d.rounded_rectangle([cx - cw_card // 2, cy - 95, cx + cw_card // 2, cy + 95],
                            radius=22, fill=(14, 17, 29), outline=accent, width=2)
        d.text(((w - _text_w(d, h_txt, f1)) // 2, cy - 68), h_txt, fill=accent, font=f1)
        d.text(((w - _text_w(d, self.current_title[:42], f3)) // 2, cy - 16), self.current_title[:42], fill=C_FG, font=f3)
        d.text(((w - _text_w(d, s_txt, f2)) // 2, cy + 28), s_txt, fill=C_MUTED, font=f2)
        clk = time.strftime("%H:%M:%S")
        d.text(((w - _text_w(d, clk, f3)) // 2, h - 72), clk, fill=C_GOLD, font=f3)
        return img

    def _render_privacy_scene(self, w: int, h: int, src: Image.Image | None) -> Image.Image:
        if src is not None:
            small = self._fit_box(src, 160, 90).filter(ImageFilter.GaussianBlur(radius=8))
            small = ImageEnhance.Brightness(small).enhance(0.28)
            img = small.resize((w, h), Image.BILINEAR)
        else:
            img = Image.new("RGB", (w, h), C_BG)
        d = ImageDraw.Draw(img)
        cx, cy = w // 2, h // 2
        cw_card = min(w - 48, 620)
        d.rounded_rectangle([cx - cw_card // 2, cy - 72, cx + cw_card // 2, cy + 72],
                            radius=20, fill=(14, 17, 29), outline=C_RED, width=3)
        f1, f2 = _font(28 if w >= 1000 else 24), _font(17, bold=False)
        t1 = "🔒 GİZLİLİK KALKANI AKTİF"
        t2 = "Ekran geçici olarak buzlandı • Yayın sesiniz devam ediyor"
        d.text(((w - _text_w(d, t1, f1)) // 2, cy - 38), t1, fill=C_RED, font=f1)
        d.text(((w - _text_w(d, t2, f2)) // 2, cy + 16), t2, fill=C_MUTED, font=f2)
        return img

    # --------------------------------------------------------------- capture
    def _compose(self, scene_override: str | None = None, apply_transition: bool = True):
        scene = scene_override if scene_override in SCENE_MODES else self.scene_mode
        mode = self.layout_mode
        want_land = mode in ("dual", "pc_fullscreen")
        want_port = mode in ("dual", "mobile_fit", "mobile_crop")
        port = land = None

        if scene in ("starting", "brb", "ending"):
            if scene_override is None:
                self.test_pattern_active = False
            if want_land:
                land = self._render_status_scene(scene, OUT_PC_W, OUT_PC_H)
            if want_port:
                port = self._render_status_scene(scene, OUT_MOB_W, OUT_MOB_H)
        elif scene == "privacy":
            if scene_override is None:
                self.test_pattern_active = False
            raw = self._acquire_source_frame()
            if want_land:
                land = self._render_privacy_scene(OUT_PC_W, OUT_PC_H, raw)
            if want_port:
                port = self._render_privacy_scene(OUT_MOB_W, OUT_MOB_H, raw)
        elif scene == "chatting":
            if scene_override is None:
                self.test_pattern_active = False
            if want_land:
                land = self._apply_color_filter(self._get_pip_image(OUT_PC_W, OUT_PC_H))
                self._pill(land, (16, 14), "SOHBET MODU • 16:9 KAMERA", _font(15), dot=C_RED)
            if want_port:
                port = self._apply_color_filter(self._get_pip_image(OUT_MOB_W, OUT_MOB_H))
                self._pill(port, (20, 24), "SOHBET MODU • CANLI", _font(16), dot=C_RED)
        else:
            src = self._acquire_source_frame()
            src = self._apply_color_filter(src)
            if mode in ("dual", "pc_fullscreen", "mobile_fit"):
                base = self._fit_box(src, OUT_PC_W, OUT_PC_H)
                if want_land:
                    land = self._to_landscape_pc(base)
                if mode in ("dual", "mobile_fit"):
                    port = self._to_portrait_fit(base)
            else:
                port = self._to_portrait_crop(src)

        land = self.scene_graph.composite_onto(land, _font, is_portrait=False)
        port = self.scene_graph.composite_onto(port, _font, is_portrait=True)
        land = self._apply_overlays(land, is_portrait=False)
        port = self._apply_overlays(port, is_portrait=True)
        if apply_transition:
            port, land = self.transitions.blend(port, land)
        return port, land

    @staticmethod
    def _jpeg(img, quality=JPEG_QUALITY):
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=quality, subsampling=2)
        return buf.getvalue()

    @staticmethod
    def _webp(img, quality=54):
        buf = io.BytesIO()
        try:
            img.save(buf, "WEBP", quality=quality, method=0)
            return buf.getvalue()
        except Exception:
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=max(30, quality - 8))
            return buf.getvalue()

    def _encode_nostr_compact(self, port, land):
        """NL-FullWebP: Sabit çözünürlükte 3-vitesli WebP kalite kodlama (glik/stride kayması önlenir)."""
        src_img = port if port is not None else land
        if src_img is None:
            return None, None
        target = (480, 854) if port is not None else (854, 480)
        ewma = float(getattr(self, "_net_send_ewma_ms", 65.0))
        if ewma < 90.0:
            q_primary, q_fallback, max_b = 70, 58, 18500
        elif ewma < 180.0:
            q_primary, q_fallback, max_b = 60, 48, 15500
        else:
            q_primary, q_fallback, max_b = 48, 38, 12000

        thumb = src_img.resize(target, Image.BILINEAR)
        seq = self._nostr_encode_seq
        self._nostr_encode_seq += 1

        kf = self._nostr_keyframe_img
        if kf is not None and kf.size == target and (seq % 5 != 0):
            diff = ImageChops.difference(thumb, kf).convert("L").point(_DELTA_LUT)
            if diff.getbbox() is None:
                return None, None

        raw = self._webp(thumb, quality=q_primary)
        used_img = thumb
        if len(raw) > max_b:
            raw = self._webp(thumb, quality=q_fallback)
        if len(raw) > max_b:
            raw = self._webp(thumb, quality=max(32, q_fallback - 10))
        self._nostr_keyframe_img = used_img.copy()
        self._nostr_keyframe_seq = seq
        cw, ch = self._nostr_keyframe_img.size
        meta = {
            "m": "I",
            "kseq": seq,
            "dx": 0,
            "dy": 0,
            "dw": cw,
            "dh": ch,
            "fw": cw,
            "fh": ch,
            "seq": seq,
        }
        return raw, meta

    def _encode(self):
        port, land = self._compose()
        self._last_port_img = port
        self._last_pc_img = land
        if self.recording:
            self._write_record_frame(port, land)
        if self.simulcast.active:
            self.simulcast.push_video_pil(land if land is not None else port)
        main_img = land if self.layout_mode == "pc_fullscreen" else port
        base_q = int(getattr(self, "jpeg_quality", JPEG_QUALITY))
        q = self.governor.adapt_ws_jpeg_quality(self._net_send_ewma_ms, base_q)
        main = self._jpeg(main_img, quality=q)
        if land is None:
            pc = None
        elif land is main_img:
            pc = main
        else:
            pc = self._jpeg(land, quality=q)
        clip_jpg = pc if (pc is not None and self._pc_wanted()) else main
        clip_sz = (OUT_PC_W, OUT_PC_H) if (pc is not None and self._pc_wanted()) else (
            main_img.size if main_img is not None else (OUT_MOB_W, OUT_MOB_H)
        )
        self.replay_buffer.push_jpeg_frame(clip_jpg, clip_sz)
        now_t = time.time()
        nostr_interval = 0.095
        if (now_t - self._last_nostr_encode_ts) >= nostr_interval:
            self._last_nostr_encode_ts = now_t
            nostr_bytes, nostr_meta = self._encode_nostr_compact(port, land)
        else:
            nostr_bytes, nostr_meta = None, None
        if self.on_preview is not _noop and (now_t - self._last_preview_ts) >= 0.10:
            self._last_preview_ts = now_t
            try:
                if self.transitions.studio_mode and self.transitions.staged_scene != self.scene_mode:
                    prev_p, prev_l = self._compose(scene_override=self.transitions.staged_scene, apply_transition=False)
                    if prev_p is not None:
                        self._pill(prev_p, (20, 74), f"ÖN-İZLEME: {self.transitions.staged_scene.upper()}", _font(16), fg=C_GOLD)
                    if prev_l is not None:
                        self._pill(prev_l, (16, 52), f"ÖN-İZLEME: {self.transitions.staged_scene.upper()}", _font(15), fg=C_GOLD)
                else:
                    prev_p, prev_l = port, land
                self.on_preview(prev_p.resize((288, 512), Image.NEAREST) if prev_p is not None else None,
                                prev_l.resize((288, 162), Image.NEAREST) if prev_l is not None else None)
            except Exception:
                pass
        return main, pc, nostr_bytes, nostr_meta

    def _capture_loop(self):
        try:
            while self.running:
                t0 = time.time()
                interval = 1.0 / max(1, int(self.fps))
                try:
                    data, pc, nostr_bytes, nostr_meta = self._encode()
                    with self._lock:
                        self._latest = data
                        self._latest_pc = pc
                        self._latest_id += 1
                        if nostr_bytes is not None:
                            self._latest_nostr = nostr_bytes
                            self._latest_nostr_meta = nostr_meta
                            self._latest_nostr_id += 1
                    try:
                        self.on_frame(data)
                    except Exception:
                        pass
                except Exception as e:
                    self.on_status(f"Yakalama hatası: {e}")
                target_interval = max(interval, 0.2) if self.test_pattern_active else interval
                time.sleep(max(0.0, target_interval - (time.time() - t0)))
        finally:
            self.wgc_engine.stop()
            self._close_sct()
            self._close_win_gdi()

    # ---------------------------------------------------------------- audio
    def _ingest_pcm16_44k(self, data: bytes, nostr_data: bytes | None = None):
        if not data:
            return
        if self.recording and self.fmp4_recorder.recording:
            self.fmp4_recorder.push_audio_pcm16(data)
        if self.simulcast.active:
            self.simulcast.push_audio_pcm16(data)
        self.replay_buffer.push_audio_pcm16(data)
        chunks_to_push = []
        with self._pcm_stage_lock:
            self._pcm_stage_buf.extend(data)
            max_stage = AUDIO_FRAME_BYTES * 8
            if len(self._pcm_stage_buf) > max_stage:
                drop = len(self._pcm_stage_buf) - max_stage
                drop -= (drop % 2)
                if drop > 0:
                    del self._pcm_stage_buf[:drop]
            while len(self._pcm_stage_buf) >= AUDIO_FRAME_BYTES:
                chunks_to_push.append(bytes(self._pcm_stage_buf[:AUDIO_FRAME_BYTES]))
                del self._pcm_stage_buf[:AUDIO_FRAME_BYTES]
        for chunk in chunks_to_push:
            try:
                self._audio_q.put_nowait(chunk)
            except queue.Full:
                try:
                    self._audio_q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._audio_q.put_nowait(chunk)
                except queue.Full:
                    pass
        ulaw = nostr_bridge.pcm16_44k_to_ulaw_11k(nostr_data if nostr_data is not None else data)
        if ulaw:
            with self._lock:
                self._nostr_audio_buf.extend(ulaw)
                excess = len(self._nostr_audio_buf) - 33075
                if excess > 0:
                    del self._nostr_audio_buf[:excess]

    def _emit_audio_levels(self, d_lvl: float, m_lvl: float):
        d_val = max(0.0, min(1.0, float(d_lvl)))
        m_val = max(0.0, min(1.0, float(m_lvl)))
        self.audio_levels = (d_val, m_val)
        now = time.time()
        if (now - self._last_level_ts) >= 0.055:
            self._last_level_ts = now
            try:
                self.on_audio_level(d_val, m_val)
            except Exception:
                pass

    @staticmethod
    def _calc_rms(arr) -> float:
        if np is None or len(arr) == 0:
            return 0.0
        return min(1.0, float(np.sqrt(np.mean(arr * arr))) * 3.8)

    def _mix_mic_cb(self, indata, frames, tm, status):
        if np is None or self.audio_mode != "mix":
            return
        try:
            a = np.asarray(indata, dtype=np.float32)
            if a.ndim > 1:
                a = a.mean(axis=1)
            raw = a.astype("<f4", copy=False).tobytes()
            max_bytes = SAMPLE_RATE * 2  # en fazla ~0.5s float32 mono gecikme sınırı
            with self._mic_buf_lock:
                self._mic_buf.extend(raw)
                excess = len(self._mic_buf) - max_bytes
                if excess > 0:
                    del self._mic_buf[:excess]
        except Exception:
            pass

    def _pop_mic_float32(self, n_samples: int):
        if np is None or n_samples <= 0:
            return None
        need_bytes = n_samples * 4
        with self._mic_buf_lock:
            avail = len(self._mic_buf)
            if not self._mic_primed:
                if avail < max(need_bytes, MIC_PRIME_BYTES):
                    return None
                self._mic_primed = True
            if avail == 0:
                self._mic_primed = False
                return None
            if avail < need_bytes:
                usable = avail - (avail % 4)
                chunk = bytes(self._mic_buf[:usable])
                del self._mic_buf[:usable]
                arr = np.frombuffer(chunk, dtype="<f4") if usable >= 4 else np.zeros(0, dtype=np.float32)
                if len(arr) > 0:
                    self._last_mic_sample = float(arr[-1])
                rem = n_samples - len(arr)
                decay = (self._last_mic_sample * (0.96 ** np.arange(1, rem + 1, dtype=np.float32))).astype(np.float32)
                self._last_mic_sample = float(decay[-1]) if len(decay) > 0 else self._last_mic_sample
                return np.concatenate((arr.astype(np.float32, copy=False), decay))
            # Saat kayması birikirse (3x ön-tampon üstü) kliksiz +2 örnek yutarak doğrusal senkronize et
            if avail > MIC_PRIME_BYTES * 3 and avail >= need_bytes + 8:
                chunk = bytes(self._mic_buf[:need_bytes + 8])
                del self._mic_buf[:need_bytes + 8]
                arr = np.frombuffer(chunk, dtype="<f4")
                x_old = np.arange(len(arr), dtype=np.float64)
                x_new = np.linspace(0.0, len(arr) - 1.0, n_samples, dtype=np.float64)
                out = np.interp(x_new, x_old, arr).astype(np.float32)
            else:
                chunk = bytes(self._mic_buf[:need_bytes])
                del self._mic_buf[:need_bytes]
                out = np.frombuffer(chunk, dtype="<f4").astype(np.float32, copy=False)
            if len(out) > 0:
                self._last_mic_sample = float(out[-1])
            return out

    def _audio_cb(self, indata, frames, tm, status):
        try:
            if np is not None:
                a = np.asarray(indata, dtype=np.float32)
                if a.ndim > 1:
                    a = a.mean(axis=1)
                if self.audio_mode == "loopback":
                    gain = 0.0 if self.desktop_muted else float(self.desktop_volume)
                    scaled = np.clip((a / 32768.0) * gain, -1.0, 1.0)
                    self._emit_audio_levels(self._calc_rms(scaled), 0.0)
                else:
                    gain = 0.0 if self.mic_muted else float(self.mic_volume)
                    scaled = np.clip((a / 32768.0) * gain, -1.0, 1.0)
                    scaled = self.audio_dsp.process_mic(scaled)
                    self._emit_audio_levels(0.0, self._calc_rms(scaled))
                data = (scaled * 32767.0).astype("<i2").tobytes()
            else:
                data = bytes(indata)
            self._ingest_pcm16_44k(data)
        except Exception:
            pass

    def _run_wasapi_loopback(self) -> bool:
        """Windows WASAPI shared-mode loopback ile PC hoparlör çıkışını sıfır cızırtıyla yakalar."""
        if np is None or os.name != "nt":
            return False

        class _WasapiGUID(ctypes.Structure):
            _fields_ = [
                ("Data1", ctypes.c_uint32),
                ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class _WAVEFORMATEX(ctypes.Structure):
            _fields_ = [
                ("wFormatTag", ctypes.c_uint16),
                ("nChannels", ctypes.c_uint16),
                ("nSamplesPerSec", ctypes.c_uint32),
                ("nAvgBytesPerSec", ctypes.c_uint32),
                ("nBlockAlign", ctypes.c_uint16),
                ("wBitsPerSample", ctypes.c_uint16),
                ("cbSize", ctypes.c_uint16),
            ]

        ole32 = ctypes.windll.ole32
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CLSIDFromString.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p]
        ole32.CLSIDFromString.restype = ctypes.c_long
        ole32.CoCreateInstance.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        ]
        ole32.CoCreateInstance.restype = ctypes.c_long
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        ole32.CoTaskMemFree.restype = None
        ole32.CoUninitialize.argtypes = []
        ole32.CoUninitialize.restype = None

        def _guid(s: str):
            g = _WasapiGUID()
            ole32.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
            return g

        def _vcall(obj, idx, restype, *argtypes):
            vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[idx])
            return lambda *args: fn(obj, *args)

        def _release(ptr):
            if ptr and getattr(ptr, "value", None):
                try:
                    _vcall(ptr, 2, ctypes.c_ulong)()
                except Exception:
                    pass

        hr_com = ole32.CoInitializeEx(None, 0)
        com_init = hr_com in (0, 1)
        enum_p = ctypes.c_void_p()
        dev_p = ctypes.c_void_p()
        ac_p = ctypes.c_void_p()
        cap_p = ctypes.c_void_p()
        wfx_p = ctypes.POINTER(_WAVEFORMATEX)()
        started = False
        try:
            clsid_enum = _guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
            iid_enum = _guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
            iid_ac = _guid("{1CB9AD4C-DBFA-4c32-B178-C2F568A703B2}")
            iid_cap = _guid("{C8ADBD64-E71E-48a0-A4DE-185C395CD317}")

            if ole32.CoCreateInstance(
                ctypes.byref(clsid_enum), None, 23, ctypes.byref(iid_enum), ctypes.byref(enum_p)
            ) != 0 or not enum_p.value:
                return False
            if _vcall(enum_p, 4, ctypes.c_long, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p))(
                0, 0, ctypes.byref(dev_p)
            ) != 0 or not dev_p.value:
                return False
            if _vcall(dev_p, 3, ctypes.c_long, ctypes.POINTER(_WasapiGUID), ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
                ctypes.byref(iid_ac), 23, None, ctypes.byref(ac_p)
            ) != 0 or not ac_p.value:
                return False
            if _vcall(ac_p, 8, ctypes.c_long, ctypes.POINTER(ctypes.POINTER(_WAVEFORMATEX)))(
                ctypes.byref(wfx_p)
            ) != 0 or not wfx_p:
                return False

            wfx = wfx_p.contents
            src_sr = max(8000, int(wfx.nSamplesPerSec))
            ch = max(1, int(wfx.nChannels))
            block_align = max(1, int(wfx.nBlockAlign))
            bits = int(wfx.wBitsPerSample)
            fmt_tag = int(wfx.wFormatTag)
            sub_tag = 0
            if fmt_tag == 0xFFFE and int(wfx.cbSize) >= 22:
                ext_bytes = ctypes.string_at(ctypes.addressof(wfx), 40)
                sub_tag = int.from_bytes(ext_bytes[24:28], "little")
            is_float = (fmt_tag == 3) or (fmt_tag == 0xFFFE and sub_tag == 3) or (fmt_tag == 0xFFFE and bits == 32 and sub_tag == 0)

            # AUDCLNT_SHAREMODE_SHARED = 0, AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
            if _vcall(ac_p, 3, ctypes.c_long, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int64, ctypes.c_int64, ctypes.POINTER(_WAVEFORMATEX), ctypes.c_void_p)(
                0, 0x00020000, 10_000_000, 0, wfx_p, None
            ) != 0:
                return False
            if _vcall(ac_p, 14, ctypes.c_long, ctypes.POINTER(_WasapiGUID), ctypes.POINTER(ctypes.c_void_p))(
                ctypes.byref(iid_cap), ctypes.byref(cap_p)
            ) != 0 or not cap_p.value:
                return False
            if _vcall(ac_p, 10, ctypes.c_long)() != 0:
                return False
            started = True

            get_next = _vcall(cap_p, 5, ctypes.c_long, ctypes.POINTER(ctypes.c_uint32))
            get_buf = _vcall(
                cap_p, 3, ctypes.c_long,
                ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_int64), ctypes.POINTER(ctypes.c_int64),
            )
            rel_buf = _vcall(cap_p, 4, ctypes.c_long, ctypes.c_uint32)

            self.audio_note = "WASAPI video sesi"
            self.on_status("Ses yakalama aktif (WASAPI Dijital Masaüstü/Video Sesi)")
            kernel = np.array([0.05, 0.09, 0.13, 0.16, 0.14, 0.16, 0.13, 0.09, 0.05], dtype=np.float32)
            nostr_rem = bytearray()
            mic_stream = None
            opened_mic_dev = object()
            resamp_phase = 1.0
            resamp_prev = None
            last_wasapi_pkt_ts = time.time()
            last_idle_emit_ts = last_wasapi_pkt_ts

            def _close_mic_stream():
                nonlocal mic_stream
                if mic_stream is not None:
                    try:
                        mic_stream.stop()
                        mic_stream.close()
                    except Exception:
                        pass
                    mic_stream = None

            def _sync_mic_stream():
                nonlocal mic_stream, opened_mic_dev
                want_mic = (self.audio_mode == "mix") and (sd is not None)
                cur_dev = self.mic_device if self.mic_device is not None else self.audio_device
                if not want_mic:
                    if mic_stream is not None:
                        _close_mic_stream()
                        with self._mic_buf_lock:
                            self._mic_buf.clear()
                            self._mic_primed = False
                    opened_mic_dev = object()
                    return
                if mic_stream is not None and cur_dev != opened_mic_dev:
                    _close_mic_stream()
                    with self._mic_buf_lock:
                        self._mic_buf.clear()
                        self._mic_primed = False
                if mic_stream is None:
                    opened_mic_dev = cur_dev
                    with self._mic_buf_lock:
                        self._mic_primed = False
                    try:
                        mic_stream = sd.InputStream(
                            samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                            blocksize=1024, device=cur_dev, callback=self._mix_mic_cb,
                        )
                        mic_stream.start()
                    except Exception:
                        mic_stream = None

            def _emit_mixed_audio(d_arr, m_arr):
                d_gain = 0.0 if self.desktop_muted else float(self.desktop_volume)
                m_gain = 0.0 if self.mic_muted else float(self.mic_volume)
                m_scaled = (m_arr * m_gain) if m_arr is not None else None
                if m_scaled is not None:
                    m_scaled = self.audio_dsp.process_mic(m_scaled)
                d_scaled = (d_arr * d_gain) if d_arr is not None else None
                if d_scaled is not None:
                    d_scaled = self.audio_dsp.apply_sidechain_ducking(d_scaled, m_scaled)
                d_lvl = self._calc_rms(d_scaled) if d_scaled is not None else 0.0
                m_lvl = self._calc_rms(m_scaled) if m_scaled is not None else 0.0
                self._emit_audio_levels(d_lvl, m_lvl)
                if d_scaled is not None and m_scaled is not None:
                    raw_mix = d_scaled + m_scaled
                    mix_arr = np.clip(raw_mix / np.sqrt(1.0 + 0.35 * raw_mix * raw_mix), -1.0, 1.0).astype(np.float32)
                elif d_scaled is not None:
                    mix_arr = np.clip(d_scaled, -1.0, 1.0)
                elif m_scaled is not None:
                    mix_arr = np.clip(m_scaled, -1.0, 1.0)
                else:
                    return
                raw_pcm16 = (mix_arr * 32767.0).astype("<i2").tobytes()
                padded = np.pad(mix_arr, (4, 4), mode="edge")
                filtered = np.convolve(padded, kernel, mode="valid")
                nostr_rem.extend((np.clip(filtered, -1.0, 1.0) * 32767.0).astype("<i2").tobytes())
                aligned = (len(nostr_rem) // 8) * 8
                if aligned > 0:
                    nostr_pcm16 = bytes(nostr_rem[:aligned])
                    del nostr_rem[:aligned]
                else:
                    nostr_pcm16 = b""
                self._ingest_pcm16_44k(raw_pcm16, nostr_pcm16)

            try:
                while self.running and self.audio_mode in ("loopback", "mix"):
                    _sync_mic_stream()
                    pkt = ctypes.c_uint32(0)
                    if get_next(ctypes.byref(pkt)) != 0:
                        break
                    if pkt.value == 0:
                        now_t = time.time()
                        if (now_t - last_wasapi_pkt_ts) < 0.045:
                            time.sleep(0.003)
                            continue
                        if self.audio_mode == "mix" and (now_t - last_idle_emit_ts) >= 0.020:
                            last_idle_emit_ts = now_t
                            m_only = self._pop_mic_float32(882)
                            if m_only is not None and len(m_only) > 0:
                                _emit_mixed_audio(None, m_only)
                                continue
                        resamp_phase = 1.0
                        resamp_prev = None
                        self._emit_audio_levels(0.0, 0.0)
                        time.sleep(0.005)
                        continue
                    while pkt.value > 0 and self.running and self.audio_mode in ("loopback", "mix"):
                        _sync_mic_stream()
                        data_p = ctypes.c_void_p()
                        nframes = ctypes.c_uint32(0)
                        flags = ctypes.c_uint32(0)
                        pos = ctypes.c_int64(0)
                        qpc = ctypes.c_int64(0)
                        hr_b = get_buf(
                            ctypes.byref(data_p), ctypes.byref(nframes),
                            ctypes.byref(flags), ctypes.byref(pos), ctypes.byref(qpc),
                        )
                        if hr_b != 0 or nframes.value == 0:
                            break
                        last_wasapi_pkt_ts = time.time()
                        last_idle_emit_ts = last_wasapi_pkt_ts
                        try:
                            if (flags.value & 0x2) == 0 and data_p.value:
                                raw = ctypes.string_at(data_p.value, nframes.value * block_align)
                                if is_float and bits == 32:
                                    mono = np.frombuffer(raw, dtype="<f4").reshape(-1, ch).mean(axis=1)
                                elif bits == 16:
                                    mono = (np.frombuffer(raw, dtype="<i2").reshape(-1, ch).mean(axis=1) / 32768.0).astype(np.float32)
                                elif bits == 32:
                                    mono = (np.frombuffer(raw, dtype="<i4").reshape(-1, ch).mean(axis=1) / 2147483648.0).astype(np.float32)
                                else:
                                    mono = np.zeros(0, dtype=np.float32)

                                if len(mono) > 0:
                                    if src_sr != SAMPLE_RATE:
                                        arr_44k, resamp_phase, resamp_prev = _resample_stateful(
                                            mono, src_sr, SAMPLE_RATE, resamp_phase, resamp_prev
                                        )
                                    else:
                                        arr_44k = mono.astype(np.float32, copy=False)
                                        resamp_prev = float(arr_44k[-1])
                                    if len(arr_44k) > 0:
                                        m_arr = self._pop_mic_float32(len(arr_44k)) if self.audio_mode == "mix" else None
                                        _emit_mixed_audio(arr_44k, m_arr)
                        finally:
                            rel_buf(nframes.value)
                        if get_next(ctypes.byref(pkt)) != 0:
                            break
                return True
            finally:
                _close_mic_stream()
                with self._mic_buf_lock:
                    self._mic_buf.clear()
                    self._mic_primed = False
        except Exception:
            return False
        finally:
            if started and ac_p.value:
                try:
                    _vcall(ac_p, 11, ctypes.c_long)()
                except Exception:
                    pass
            if wfx_p:
                try:
                    ole32.CoTaskMemFree(wfx_p)
                except Exception:
                    pass
            _release(cap_p)
            _release(ac_p)
            _release(dev_p)
            _release(enum_p)
            if com_init:
                try:
                    ole32.CoUninitialize()
                except Exception:
                    pass

    def _audio_loop(self):
        while self.running:
            mode = self.audio_mode
            if mode == "off":
                self._emit_audio_levels(0.0, 0.0)
                time.sleep(0.25)
                continue
            self.audio_note = ""
            if mode in ("loopback", "mix") and (mode == "mix" or self.audio_device is None):
                if self._run_wasapi_loopback():
                    continue
            if sd is None:
                self.on_status("Ses yakalama bulunamadı (sessiz video yayını)")
                while self.running and self.audio_mode == mode:
                    time.sleep(0.25)
                continue
            stream = None
            opened_dev = self.mic_device if self.mic_device is not None else self.audio_device
            attempts = []
            if mode == "loopback":
                try:  # Stereo Mix / loopback girişleri
                    for i, d in enumerate(sd.query_devices()):
                        n = d["name"].lower()
                        if d["max_input_channels"] > 0 and ("stereo mix" in n or "loopback" in n
                                                             or "what u hear" in n or "karışım" in n):
                            attempts.append(dict(device=i, channels=1))
                except Exception:
                    pass
            if opened_dev is not None:
                attempts.insert(0, dict(device=opened_dev, channels=1))
            if mode != "loopback":
                attempts.append(dict(device=None, channels=1))
            for kw in attempts:
                try:
                    stream = sd.InputStream(samplerate=SAMPLE_RATE, dtype="int16", blocksize=AUDIO_CHUNK,
                                            callback=self._audio_cb, **kw)
                    stream.start()
                    self.audio_note = "ses girişi"
                    break
                except Exception:
                    stream = None
            if stream is None:
                self.on_status("Ses girişi bulunamadı (sessiz video yayını)")
                while self.running and self.audio_mode == mode:
                    time.sleep(0.25)
                continue
            self.on_status(f"Ses yakalama aktif ({self.audio_note})")
            while self.running and self.audio_mode == mode:
                cur_dev = self.mic_device if self.mic_device is not None else self.audio_device
                if cur_dev != opened_dev:
                    break
                time.sleep(0.2)
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    # ------------------------------------------------------------- websockets
    @staticmethod
    def _backoff(attempt: int) -> float:
        """Üstel geri-çekilme + rastgele titreşim (thundering herd engeli)."""
        return min(1.5 * (2 ** min(attempt, 4)), 15.0) + random.uniform(0.0, 0.8)

    async def _video_task(self, url):
        """Ana kanal: dual/mobile_* -> 720x1280, pc_fullscreen -> 1280x720."""
        attempt = 0
        last_sent_id = -1
        while self.running:
            try:
                async with websockets.connect(url, max_size=None, ping_interval=20, compression=None) as ws:
                    attempt = 0
                    self._primary_ws_connected = True
                    self.on_status("Video bağlantısı kuruldu")
                    win_t, win_f, win_b = time.time(), 0, 0
                    while self.running:
                        with self._lock:
                            cur_id = self._latest_id
                            data = self._latest if cur_id != last_sent_id else None
                        if data:
                            last_sent_id = cur_id
                            await ws.send(data)
                            self._bytes_sent += len(data)
                            self._frames_sent += 1
                            win_f += 1
                            win_b += len(data)
                        else:
                            await asyncio.sleep(0.005)
                        now = time.time()
                        if now - win_t >= 1.0:
                            try:
                                self.on_stats(win_f / (now - win_t), win_b * 8 / 1000 / (now - win_t))
                            except Exception:
                                pass
                            win_t, win_f, win_b = now, 0, 0
            except Exception as e:
                self._primary_ws_connected = False
                if self.running:
                    wait_s = self._backoff(attempt)
                    attempt += 1
                    self.on_status(f"Video bağlantı hatası ({wait_s:.1f}s sonra yeniden): {e}")
                    await asyncio.sleep(wait_s)
            finally:
                self._primary_ws_connected = False

    async def _stream_pc_companion(self, url):
        """`{id}_pc` kanalı: 1280x720 PC tam ekran. Yalnızca dual/pc_fullscreen modunda bağlı kalır."""
        attempt = 0
        last_sent_pc_id = -1
        while self.running:
            if not self._pc_wanted():
                attempt = 0
                await asyncio.sleep(0.3)
                continue
            try:
                async with websockets.connect(url, max_size=None, ping_interval=20, compression=None) as ws:
                    attempt = 0
                    self.on_status("PC 16:9 tam ekran akışı bağlandı")
                    while self.running and self._pc_wanted():
                        with self._lock:
                            cur_id = self._latest_id
                            data = self._latest_pc if cur_id != last_sent_pc_id else None
                        if data:
                            last_sent_pc_id = cur_id
                            await ws.send(data)
                            self._bytes_sent += len(data)
                        else:
                            await asyncio.sleep(0.005)
            except Exception as e:
                if self.running and self._pc_wanted():
                    wait_s = self._backoff(attempt)
                    attempt += 1
                    self.on_status(f"PC akışı bağlantı hatası ({wait_s:.1f}s sonra): {e}")
                    await asyncio.sleep(wait_s)

    async def _audio_task(self, url):
        attempt = 0
        while self.running:
            if self.audio_mode == "off":
                await asyncio.sleep(0.35)
                continue
            try:
                async with websockets.connect(url, max_size=None, compression=None) as ws:
                    attempt = 0
                    while self.running and self.audio_mode != "off":
                        try:
                            data = self._audio_q.get_nowait()
                        except queue.Empty:
                            await asyncio.sleep(0.004)
                            continue
                        try:
                            extra = self._audio_q.get_nowait()
                            if extra:
                                data = data + extra
                        except queue.Empty:
                            pass
                        await ws.send(data)
            except Exception:
                if self.running and self.audio_mode != "off":
                    wait_s = self._backoff(attempt)
                    attempt += 1
                    await asyncio.sleep(wait_s)

    async def _channel_task(self, url):
        if self._chat_q is None:
            self._chat_q = asyncio.Queue()
        while self.running:
            try:
                async with websockets.connect(url, max_size=None, compression=None) as ws:
                    async def sender():
                        while True:
                            msg = await self._chat_q.get()
                            await ws.send(json.dumps(msg))
                    st = asyncio.ensure_future(sender())
                    try:
                        async for raw in ws:
                            self._handle_channel(raw, source="local")
                    finally:
                        st.cancel()
            except Exception:
                if self.running:
                    await asyncio.sleep(2)

    async def _nostr_channel_task(self, stream_id):
        if self._nostr_q is None:
            self._nostr_q = asyncio.Queue()
        sub_id = f"pc_{uuid.uuid4().hex[:10]}"
        relay_idx = 0
        while self.running:
            relay_url = nostr_bridge.PUBLIC_RELAYS[relay_idx % len(nostr_bridge.PUBLIC_RELAYS)]
            relay_idx += 1
            try:
                async with websockets.connect(relay_url, max_size=None, compression=None, open_timeout=4) as ws:
                    await ws.send(nostr_bridge.build_subscribe_frame(sub_id, stream_id))
                    join_id, join_wire, _ = nostr_bridge.build_publish_frame(
                        self._nostr_seckey,
                        stream_id,
                        {"type": "presence_join", "sender": "Yayinci", "id": f"join_pc_{int(time.time() * 1000)}"},
                        default_sender="Yayinci",
                    )
                    nostr_bridge._mark_seen(self._seen_event_ids, join_id)
                    await ws.send(join_wire)

                    async def sender():
                        while True:
                            msg = await self._nostr_q.get()
                            ev_id, wire_json, raw_payload = nostr_bridge.build_publish_frame(
                                self._nostr_seckey, stream_id, msg, default_sender="Yayıncı"
                            )
                            nostr_bridge._mark_seen(self._seen_event_ids, ev_id)
                            await ws.send(wire_json)
                            self._handle_channel(raw_payload, source="nostr")

                    st = asyncio.ensure_future(sender())
                    try:
                        async for raw in ws:
                            parsed = nostr_bridge.unwrap_event_content(raw, self._seen_event_ids, stream_id=stream_id)
                            if parsed is not None:
                                self._handle_channel(json.dumps(parsed, ensure_ascii=False), source="nostr")
                    finally:
                        st.cancel()
            except Exception:
                if self.running:
                    await asyncio.sleep(2)

    def _handle_channel(self, raw, source: str = "local"):
        try:
            m = json.loads(raw)
        except Exception:
            return
        if not isinstance(m, dict):
            return
        t = str(m.get("type") or "").strip().lower()
        snd = str(m.get("sender") or m.get("senderName") or m.get("username") or "?").strip() or "?"
        txt = str(m.get("text") or m.get("message") or "").strip()
        msg_id = str(m.get("id") or m.get("blockHash") or "").strip()
        if t in ("chat", "message", "tip", "gift", "like", "heart", "pin", "poll_update", "poll_start"):
            if not msg_id:
                msg_id = f"{t}_{snd}_{m.get('timestamp') or uuid.uuid4().hex[:10]}"
                m["id"] = msg_id
            if not nostr_bridge._mark_seen(self._seen_msg_ids, msg_id):
                return
        bridge_types = ("chat", "message", "tip", "gift", "like", "heart")
        if t in bridge_types:
            if source == "nostr" and self._chat_q is not None:
                try:
                    self._chat_q.put_nowait(m)
                except Exception:
                    pass
            elif source == "local" and self._nostr_q is not None:
                try:
                    self._nostr_q.put_nowait(m)
                except Exception:
                    pass
        try:
            if t == "init":
                self.session_viewers = int(m.get("viewers", 0))
                self.on_viewers(self.session_viewers)
                for h in m.get("history", [])[-30:]:
                    ht = str(h.get("type") or "").lower()
                    if ht in ("chat", "message"):
                        hid = str(h.get("id") or "").strip()
                        if hid and not nostr_bridge._mark_seen(self._seen_msg_ids, hid):
                            continue
                        hsnd = str(h.get("sender") or h.get("senderName") or "?").strip()
                        htxt = str(h.get("text") or h.get("message") or "").strip()
                        htip = bool(h.get("isTip"))
                        self._osd_messages.append((hsnd, htxt, htip))
                        self.on_chat(hsnd, htxt, htip)
                if m.get("pinned"):
                    self.on_chat("📌 SABİT", str(m.get("pinned")), False)
                if m.get("poll"):
                    p = m["poll"]
                    summary = " | ".join(f"{o}: {v}" for o, v in zip(p.get("options", []), p.get("votes", [])))
                    self.on_chat("📊 ANKET", f"{p.get('question', '')} → [{summary}]", False)
            elif t == "presence":
                self.session_viewers = int(m.get("viewers", 0))
                self.on_viewers(self.session_viewers)
            elif t == "presence_join":
                peer = snd
                if peer and peer != "?":
                    self._nostr_peers.add(peer)
                    self.session_viewers = len(self._nostr_peers)
                    self.on_viewers(self.session_viewers)
            elif t in ("chat", "message"):
                tip = bool(m.get("isTip"))
                if txt:
                    self._osd_messages.append((snd, txt, tip))
                    self.on_chat(snd, txt, tip)
            elif t in ("tip", "gift"):
                gname = str(m.get("giftName") or "Hediye")
                gemoji = str(m.get("giftEmoji") or "⚡")
                gcost = float(m.get("giftCost") or m.get("totalAmountPts") or m.get("amount") or 0)
                share = float(m.get("streamerShare") or round(gcost * 0.92, 6))
                self.goal_current_pts += share
                self._osd_messages.append((snd, f"{gemoji} {gname} (+{share:.2f} Puan)", True))
                self.on_tip(snd, gname, gemoji, gcost, share)
            elif t in ("like", "heart"):
                self._osd_messages.append(("❤️", f"{snd} kalp gönderdi", False))
                self.on_chat("❤️ KALP", f"{snd} kalp gönderdi ❤️", False)
            elif t == "follow":
                followers = int(m.get("followers", 0))
                self.on_status(f"🎉 @{snd} takip etti • Toplam takipçi: {followers}")
            elif t == "pin":
                if txt:
                    self.on_chat("📌 SABİT", txt, False)
                    self.on_status(f"📌 Sabit mesaj: {txt}")
                else:
                    self.on_status("📌 Sabit mesaj kaldırıldı")
            elif t in ("poll_update", "poll_start"):
                q = m.get("question", "")
                opts = m.get("options", [])
                votes = m.get("votes", [])
                total_v = sum(int(v) for v in votes) if votes else 0
                summary = " | ".join(f"{o}: {v}" for o, v in zip(opts, votes))
                self.on_chat("📊 ANKET", f"{q} → [{summary}] ({total_v} oy)", False)
                self.on_status(f"📊 Anket güncellendi: {q} ({total_v} oy)")
        except Exception:
            pass

    async def _embedded_media_hub_task(self, port: int = 8088):
        """Ana live_server.py açık değilken Studio içinde port 8088 yerel WebSocket medya hub'ı başlatır."""
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.settimeout(0.25)
        already_bound = False
        try:
            already_bound = (probe.connect_ex(("localhost", port)) == 0)
        except Exception:
            already_bound = False
        finally:
            try:
                probe.close()
            except Exception:
                pass
        if already_bound:
            return

        watch_clients = collections.defaultdict(set)
        latest_frames = {}
        audio_clients = collections.defaultdict(set)
        channel_clients = collections.defaultdict(set)
        stream_titles = {}

        async def broadcast(targets, payload):
            for peer in list(targets):
                try:
                    await peer.send(payload)
                except Exception:
                    targets.discard(peer)

        async def handler(ws):
            raw_path = getattr(getattr(ws, "request", None), "path", None) or getattr(ws, "path", "/")
            path_only = str(raw_path).split("?", 1)[0]
            parts = [p for p in path_only.strip("/").split("/") if p]
            if len(parts) < 3 or parts[0] != "ws":
                return
            action, sid = parts[1], parts[2]
            if action == "publish":
                stream_titles.setdefault(sid, "KaleStudio Yayını")
                try:
                    async for msg in ws:
                        if isinstance(msg, (bytes, bytearray)):
                            data = bytes(msg)
                            latest_frames[sid] = data
                            await broadcast(watch_clients[sid], data)
                except Exception:
                    pass
            elif action == "watch":
                watch_clients[sid].add(ws)
                try:
                    init_frame = latest_frames.get(sid)
                    if init_frame is None:
                        with self._lock:
                            init_frame = self._latest_pc if sid.endswith("_pc") else self._latest
                    if init_frame:
                        await ws.send(init_frame)
                    async for _ in ws:
                        pass
                except Exception:
                    pass
                finally:
                    watch_clients[sid].discard(ws)
            elif action == "audio_publish":
                try:
                    async for msg in ws:
                        if isinstance(msg, (bytes, bytearray)):
                            await broadcast(audio_clients[sid], bytes(msg))
                except Exception:
                    pass
            elif action == "audio_listen":
                audio_clients[sid].add(ws)
                try:
                    async for _ in ws:
                        pass
                except Exception:
                    pass
                finally:
                    audio_clients[sid].discard(ws)
            elif action == "channel":
                channel_clients[sid].add(ws)
                await broadcast(channel_clients[sid], json.dumps({"type": "presence", "viewers": len(channel_clients[sid])}))
                try:
                    async for msg in ws:
                        if isinstance(msg, str):
                            peers = [c for c in list(channel_clients[sid]) if c is not ws]
                            await broadcast(set(peers), msg)
                except Exception:
                    pass
                finally:
                    channel_clients[sid].discard(ws)
                    await broadcast(channel_clients[sid], json.dumps({"type": "presence", "viewers": len(channel_clients[sid])}))

        server = None
        try:
            server = await websockets.serve(handler, "localhost", port, max_size=None, compression=None)
            self.on_status(f"Yerel medya hub aktif (ws://localhost:{port})")
            while self.running:
                await asyncio.sleep(0.5)
        except Exception:
            pass
        finally:
            if server is not None:
                try:
                    server.close()
                    await server.wait_closed()
                except Exception:
                    pass

    async def _nostr_video_task(self, stream_id: str):
        """KaleNet En Hızlı-2 Oyun Sunucusu + En Hızlı-3 Nostr Port-443 Ephemeral (kind: 20001) Çift Yolu."""
        relays = list(nostr_bridge.PUBLIC_RELAYS)
        brokers = list(nostr_bridge.PUBLIC_GAME_BROKERS)
        mqtt_topic = nostr_bridge.mqtt_media_topic_for(stream_id)
        conns = {}
        broker_conns = {}
        broker_rtt = {}
        relay_rtt = {}
        last_connect_try = {}
        connecting_urls = set()
        drain_tasks = set()
        seq = 0
        announced = False
        stats_win_t = time.time()
        stats_f = 0
        stats_b = 0
        last_mqtt_ping = time.time()

        def _track_drain(ws, mapping, url_key):
            async def _drain():
                try:
                    async for _ in ws:
                        if not self.running or mapping.get(url_key) is not ws:
                            break
                except Exception:
                    pass
                finally:
                    if mapping.get(url_key) is ws:
                        mapping.pop(url_key, None)
                    try:
                        await ws.close()
                    except Exception:
                        pass
            t = asyncio.create_task(_drain())
            drain_tasks.add(t)
            t.add_done_callback(drain_tasks.discard)

        async def _connect_relay(r_url: str):
            try:
                t_conn0 = time.perf_counter()
                ws = await websockets.connect(
                    r_url, max_size=None, ping_interval=20, compression=None, open_timeout=4
                )
                if self.running:
                    relay_rtt[r_url] = time.perf_counter() - t_conn0
                    conns[r_url] = ws
                    _track_drain(ws, conns, r_url)
                else:
                    await ws.close()
            except Exception:
                conns.pop(r_url, None)
            finally:
                connecting_urls.discard(r_url)

        async def _connect_broker(b_url: str):
            ws = None
            try:
                t_conn0 = time.perf_counter()
                ws = await websockets.connect(
                    b_url, subprotocols=["mqtt"], max_size=None, ping_interval=20, compression=None, open_timeout=4
                )
                await ws.send(nostr_bridge.mqtt_connect_packet(f"nlp_{os.urandom(4).hex()}"))
                ack = await asyncio.wait_for(ws.recv(), timeout=3.0)
                pkts, _ = nostr_bridge.mqtt_parse_packets(ack)
                if not any(pt == 0x20 for pt, _, _ in pkts):
                    raise RuntimeError("MQTT CONNACK alinamadi")
                if self.running:
                    broker_rtt[b_url] = time.perf_counter() - t_conn0
                    broker_conns[b_url] = ws
                    _track_drain(ws, broker_conns, b_url)
                else:
                    await ws.close()
            except Exception:
                broker_conns.pop(b_url, None)
                if ws is not None:
                    try:
                        await ws.close()
                    except Exception:
                        pass
            finally:
                connecting_urls.discard(b_url)

        def schedule_connections():
            now = time.time()
            for r_url in relays:
                ws = conns.get(r_url)
                if ws is not None and getattr(ws, "closed", None) is False:
                    continue
                if ws is not None and getattr(getattr(ws, "state", None), "name", "") == "OPEN":
                    continue
                conns.pop(r_url, None)
                if r_url in connecting_urls or (now - last_connect_try.get(r_url, 0.0) < 4.0):
                    continue
                last_connect_try[r_url] = now
                connecting_urls.add(r_url)
                asyncio.create_task(_connect_relay(r_url))

            for b_url in brokers:
                ws = broker_conns.get(b_url)
                if ws is not None and getattr(ws, "closed", None) is False:
                    continue
                if ws is not None and getattr(getattr(ws, "state", None), "name", "") == "OPEN":
                    continue
                broker_conns.pop(b_url, None)
                if b_url in connecting_urls or (now - last_connect_try.get(b_url, 0.0) < 4.0):
                    continue
                last_connect_try[b_url] = now
                connecting_urls.add(b_url)
                asyncio.create_task(_connect_broker(b_url))

        async def _send_parallel(targets, payload):
            if not targets:
                return False
            mapping_by_task = {}
            send_t0 = time.perf_counter()
            for mapping, url_key, ws in targets:
                task = asyncio.create_task(ws.send(payload))
                mapping_by_task[task] = (mapping, url_key, ws)
            done, pending = await asyncio.wait(list(mapping_by_task.keys()), timeout=0.35)
            sent_any = False
            for t in done:
                mapping, url_key, ws = mapping_by_task[t]
                try:
                    t.result()
                    sent_any = True
                    if mapping is broker_conns:
                        dt_s = time.perf_counter() - send_t0
                        prev_rtt = broker_rtt.get(url_key, dt_s)
                        broker_rtt[url_key] = (0.75 * prev_rtt) + (0.25 * dt_s)
                    elif mapping is conns:
                        dt_s = time.perf_counter() - send_t0
                        prev_rtt = relay_rtt.get(url_key, dt_s)
                        relay_rtt[url_key] = (0.75 * prev_rtt) + (0.25 * dt_s)
                except Exception:
                    mapping.pop(url_key, None)
                    try:
                        await ws.close()
                    except Exception:
                        pass
            for t in pending:
                t.cancel()
                mapping, url_key, ws = mapping_by_task[t]
                mapping.pop(url_key, None)
                try:
                    await ws.close()
                except Exception:
                    pass
            return sent_any

        last_sent_nostr_id = 0
        try:
            while self.running:
                loop_t0 = time.time()
                schedule_connections()
                open_relays = list(conns.items())
                open_brokers = list(broker_conns.items())
                if not open_relays and not open_brokers:
                    await asyncio.sleep(0.25)
                    continue
                ewma_ms = self._net_send_ewma_ms
                # Yerel localhost:8088 gömülü hub bağlı olsa dahi mobil izleyiciler MQTT-WSS/Nostr
                # üzerinden dinlediği için 95ms kesintisiz görüntü ve ses akışı asla kısıtlanmaz.
                primary_ok = False
                audio_seq = None
                vip_audio_slot = False
                with self._lock:
                    cur_id = self._latest_nostr_id
                    if (not primary_ok) and ewma_ms >= 150.0 and (seq % 2 == 1) and len(self._nostr_audio_buf) >= 1320:
                        vip_audio_slot = True
                        frame_bytes = None
                        frame_meta = None
                    else:
                        frame_bytes = self._latest_nostr if cur_id != last_sent_nostr_id else None
                        frame_meta = dict(self._latest_nostr_meta) if self._latest_nostr_meta else None
                    kf_seq = self._nostr_keyframe_seq
                    kf_img = self._nostr_keyframe_img
                    aud_thresh = 1320 if (vip_audio_slot or ewma_ms >= 150.0) else 1650
                    min_aud_only = 900 if vip_audio_slot else 1100
                    if frame_bytes or ((not primary_ok) and len(self._nostr_audio_buf) >= aud_thresh):
                        aud_chunk = bytes(self._nostr_audio_buf[:4410])
                        if not frame_bytes and not primary_ok and len(aud_chunk) >= min_aud_only:
                            audio_seq = self._nostr_encode_seq
                            self._nostr_encode_seq += 1
                    else:
                        aud_chunk = b""
                if not frame_bytes and audio_seq is not None:
                    fw, fh = kf_img.size if kf_img is not None else (480, 854)
                    frame_bytes = b"\x00"
                    frame_meta = {
                        "m": "A",
                        "kseq": kf_seq,
                        "fw": fw,
                        "fh": fh,
                        "seq": audio_seq,
                    }
                if frame_bytes:
                    if not vip_audio_slot and cur_id != last_sent_nostr_id:
                        last_sent_nostr_id = cur_id
                    ev_seq = int(frame_meta["seq"]) if (frame_meta and "seq" in frame_meta) else seq
                    fast_brokers = (
                        sorted(open_brokers, key=lambda item: broker_rtt.get(item[0], 9.9))[:2]
                        if open_brokers else []
                    )
                    send_jobs = []
                    if fast_brokers:
                        bin_pkt = nostr_bridge.build_binary_media_packet(
                            self._nostr_seckey,
                            stream_id,
                            frame_bytes,
                            seq=ev_seq,
                            frame_meta=frame_meta,
                            aud_bytes=aud_chunk,
                        )
                        mqtt_pkt = nostr_bridge.mqtt_publish_packet(mqtt_topic, bin_pkt)
                        send_jobs.append(
                            _send_parallel([(broker_conns, u, ws) for u, ws in fast_brokers], mqtt_pkt)
                        )
                    fast_relays = (
                        sorted(open_relays, key=lambda item: relay_rtt.get(item[0], 9.9))[:3]
                        if open_relays else []
                    )
                    if fast_relays:
                        relay_meta = dict(frame_meta) if frame_meta else {}
                        if aud_chunk:
                            relay_meta["aud"] = base64.b64encode(aud_chunk).decode("ascii")
                            relay_meta["asr"] = 11025
                        _, wire_json = nostr_bridge.build_video_frame_event(
                            self._nostr_seckey,
                            stream_id,
                            frame_bytes,
                            seq=ev_seq,
                            frame_meta=relay_meta,
                        )
                        send_jobs.append(
                            _send_parallel([(conns, u, ws) for u, ws in fast_relays], wire_json)
                        )

                    send_batch_t0 = time.perf_counter()
                    results = await asyncio.gather(*send_jobs, return_exceptions=True)
                    batch_ms = (time.perf_counter() - send_batch_t0) * 1000.0
                    sent_any = any(r is True for r in results)
                    if sent_any:
                        if aud_chunk:
                            with self._lock:
                                del self._nostr_audio_buf[:len(aud_chunk)]
                        self._net_send_ewma_ms = (0.75 * self._net_send_ewma_ms) + (0.25 * batch_ms)
                        if seq % 45 == 0:
                            cur_title = getattr(self, "current_title", "KaleStudio Yayını")
                            if conns:
                                _, dir_wire = nostr_bridge.build_directory_announce_event(
                                    self._nostr_seckey,
                                    stream_id,
                                    cur_title,
                                    "Studio",
                                )
                                await _send_parallel([(conns, u, ws) for u, ws in list(conns.items())[:2]], dir_wire)
                            if broker_conns:
                                dir_json = json.dumps({
                                    "type": "stream_announce",
                                    "stream_id": stream_id,
                                    "title": cur_title,
                                    "broadcaster": "Studio",
                                }, ensure_ascii=False).encode("utf-8")
                                dir_mqtt = nostr_bridge.mqtt_publish_packet("kalenet_directory_v1", dir_json)
                                await _send_parallel([(broker_conns, u, ws) for u, ws in list(broker_conns.items())[:2]], dir_mqtt)
                        seq += 1
                        stats_f += 1
                        stats_b += len(frame_bytes) + len(aud_chunk)
                        if not announced:
                            announced = True
                            self.on_status("🌐 KaleNet En Hızlı-2 Oyun Sunucusu (%75 Upload Tasarrufu + VIP Ses) aktif")
                now = time.time()
                if open_brokers and (now - last_mqtt_ping) >= 20.0:
                    last_mqtt_ping = now
                    await _send_parallel(
                        [(broker_conns, u, ws) for u, ws in list(broker_conns.items())],
                        nostr_bridge.mqtt_pingreq_packet(),
                    )
                if now - stats_win_t >= 2.0 and stats_f > 0 and self._frames_sent == 0:
                    try:
                        self.on_stats(stats_f / (now - stats_win_t), stats_b * 8 / 1000 / (now - stats_win_t))
                    except Exception:
                        pass
                    stats_win_t, stats_f, stats_b = now, 0, 0
                elapsed = time.time() - loop_t0
                sleep_tgt = 0.085
                await asyncio.sleep(max(0.02, sleep_tgt - elapsed))
        finally:
            for t in list(drain_tasks):
                t.cancel()
            for ws in list(conns.values()) + list(broker_conns.values()):
                try:
                    await ws.close()
                except Exception:
                    pass

    def _run_loop(self, base, stream_id, title):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._chat_q = asyncio.Queue()
        self._nostr_q = asyncio.Queue()
        self._seen_event_ids.clear()
        self._seen_msg_ids.clear()
        self._nostr_peers.clear()
        q = quote(title)
        skey = quote(getattr(self, "stream_key", "") or "")
        key_param = f"&broadcaster_key={skey}" if skey else ""
        audio_url = f"{base}/ws/audio_publish/{stream_id}?broadcaster_key={skey}" if skey else f"{base}/ws/audio_publish/{stream_id}"
        tasks = [
            self._embedded_media_hub_task(8088),
            self._video_task(f"{base}/ws/publish/{stream_id}?title={q}&broadcaster=Studio{key_param}"),
            self._stream_pc_companion(f"{base}/ws/publish/{stream_id}_pc?title={q}&broadcaster=Studio&format=pc169{key_param}"),
            self._audio_task(audio_url),
            self._channel_task(f"{base}/ws/channel/{stream_id}?username=Yayinci"),
            self._nostr_channel_task(stream_id),
            self._nostr_video_task(stream_id),
        ]
        try:
            self._loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
        except Exception:
            pass
        finally:
            try:
                self._loop.close()
            except Exception:
                pass

    # ------------------------------------------------------------------- API
    def start_streaming(self, server_url, stream_id, title="KaleStudio Yayını", stream_key=""):
        if self.running:
            return
        self.stream_key = stream_key or os.environ.get("KALESTUDIO_STREAM_KEY") or uuid.uuid4().hex
        self.current_stream_id = stream_id
        self.current_title = title
        self._nostr_seckey, self._nostr_pubkey = nostr_bridge.derive_blind_session_keypair(
            f"{self.stream_key}:{stream_id}"
        )
        base = server_url.strip().rstrip("/")
        if base.startswith("https://"):
            base = "wss://" + base[8:]
        elif base.startswith("http://"):
            base = "ws://" + base[7:]
        elif not base.startswith(("ws://", "wss://")):
            base = "ws://" + base
        self.running = True
        self.stream_start_ts = time.time()
        self._bytes_sent = self._frames_sent = 0
        self._primary_ws_connected = False
        with self._mic_buf_lock:
            self._mic_buf.clear()
            self._mic_primed = False
        with self._pcm_stage_lock:
            self._pcm_stage_buf.clear()
        with self._lock:
            self._latest = None
            self._latest_pc = None
            self._latest_id = 0
            self._latest_nostr = None
            self._latest_nostr_meta = None
            self._latest_nostr_id = 0
            self._last_nostr_encode_ts = 0.0
            self._nostr_keyframe_img = None
            self._nostr_keyframe_seq = 0
            self._nostr_encode_seq = 0
            self._nostr_audio_buf.clear()
            self._net_send_ewma_ms = 65.0
        while not self._audio_q.empty():
            try:
                self._audio_q.get_nowait()
            except queue.Empty:
                break
        self._threads = [
            self._start_webcam(),
            threading.Thread(target=self._capture_loop, daemon=True),
            threading.Thread(target=self._audio_loop, daemon=True),
            threading.Thread(target=self._run_loop, args=(base, stream_id, title), daemon=True),
        ]
        for t in self._threads:
            t.start()
        if self.simulcast.enabled:
            self.simulcast.start((OUT_PC_W, OUT_PC_H), max(15, int(self.fps)))
        self.on_status("Yayın başlatıldı")

    def stop_streaming(self):
        self.running = False
        self.simulcast.stop()
        self._cam_gen += 1
        loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(lambda: [t.cancel() for t in asyncio.all_tasks(loop)])
            except Exception:
                pass
        for t in self._threads:
            if t is not threading.current_thread():
                t.join(timeout=3 if t is self._webcam_thread else 2)
        self._threads = []
        self._primary_ws_connected = False
        self._close_sct()
        self._close_win_gdi()
        self._emit_audio_levels(0.0, 0.0)
        self.on_status("Yayın durduruldu")

    def start_preview(self):
        """Yayın olmadan yalnızca yerel önizleme (PiP kamera dahil)."""
        if self.running:
            return
        self.running = True
        self._threads = [self._start_webcam(), threading.Thread(target=self._capture_loop, daemon=True)]
        for t in self._threads:
            t.start()

    def _enqueue_channel(self, payload: dict) -> bool:
        if self._loop is None or not self.running:
            return False
        msg = dict(payload)
        msg.setdefault("id", str(uuid.uuid4()))
        if self._chat_q is not None:
            self._loop.call_soon_threadsafe(self._chat_q.put_nowait, msg)
        if self._nostr_q is not None:
            self._loop.call_soon_threadsafe(self._nostr_q.put_nowait, msg)
        return self._chat_q is not None or self._nostr_q is not None

    def send_chat(self, text, sender="Yayıncı"):
        text = (text or "").strip()
        if not text:
            return False
        return self._enqueue_channel({"type": "chat", "sender": sender, "text": text})

    def send_pin(self, text: str) -> bool:
        text = (text or "").strip()
        ts_ms = int(time.time() * 1000)
        msg = {"type": "pin", "sender": "Yayıncı", "text": text, "ts": ts_ms}
        skey = getattr(self, "stream_key", "")
        if skey:
            msg["auth_sig"] = nostr_bridge.sign_control_auth(skey, self.current_stream_id, "pin", text, ts_ms)
        return self._enqueue_channel(msg)

    def send_poll(self, question: str, options: list[str]) -> bool:
        question = (question or "").strip()
        opts = [str(o).strip() for o in (options or []) if str(o).strip()][:4]
        if not question or len(opts) < 2:
            return False
        ts_ms = int(time.time() * 1000)
        msg = {"type": "poll_start", "sender": "Yayıncı", "question": question, "options": opts, "ts": ts_ms}
        skey = getattr(self, "stream_key", "")
        if skey:
            msg["auth_sig"] = nostr_bridge.sign_control_auth(skey, self.current_stream_id, "poll_start", question, ts_ms)
        return self._enqueue_channel(msg)


class RemoteController:
    """Mobil yayını /ws/channel/{id} üzerinden uzaktan kumanda eder (sunucu yoksa Nostr rölesiyle çalışır)."""

    def __init__(self, on_event=None):
        self.on_event = on_event or (lambda *_a: None)
        self._loop = None
        self._q = None
        self._thread = None
        self.connected = False
        self.key = ""
        self._stream_id = ""
        self._nostr_seckey = os.urandom(32)
        self._seen_event_ids = collections.OrderedDict()
        self._seen_msg_ids = collections.OrderedDict()
        self._nostr_peers = set()
        self._is_nostr_mode = False
        self._username = "Studio_Kumanda"

    @staticmethod
    def _ws_base(server_url):
        base = server_url.strip().rstrip("/")
        if base.startswith("https://"):
            return "wss://" + base[8:]
        if base.startswith("http://"):
            return "ws://" + base[7:]
        if not base.startswith(("ws://", "wss://")):
            return "ws://" + base
        return base

    @classmethod
    def fetch_streams(cls, server_url):
        """/api/status -> aktif yayın kimlikleri; sunucu kapalıysa KaleNet varsayılan odalarını döner."""
        import urllib.request
        try:
            base = cls._ws_base(server_url)
            http = ("https://" + base[6:]) if base.startswith("wss://") else ("http://" + base[5:])
            with urllib.request.urlopen(http + "/api/status", timeout=4) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
            ids = [str(s.get("stream_id")) for s in d.get("streams", []) if s.get("stream_id")]
            ids = [i for i in ids if not i.endswith("_pc")]
            ids.sort(key=lambda i: (not i.startswith("kalestudio_mobile"), i))
            if ids:
                return ids
        except Exception:
            pass
        return ["kalestudio_mobile", "kalestudio_live"]

    def connect(self, server_url, stream_id, username="Studio_Kumanda", key=""):
        self.disconnect()
        self.key = key or ""
        self._stream_id = stream_id
        self._username = username or "Studio_Kumanda"
        if self.key:
            self._nostr_seckey, _ = nostr_bridge.derive_blind_session_keypair(f"{self.key}:{stream_id}")
        else:
            self._nostr_seckey = os.urandom(32)
        self._seen_event_ids.clear()
        self._seen_msg_ids.clear()
        self._nostr_peers.clear()
        q_key = f"&broadcaster_key={quote(self.key)}" if self.key else ""
        url = f"{self._ws_base(server_url)}/ws/channel/{quote(stream_id)}?username={quote(username)}{q_key}"
        self._loop = asyncio.new_event_loop()
        loop = self._loop

        def run():
            asyncio.set_event_loop(loop)
            loop.run_until_complete(self._main(url, stream_id))

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()

    def _dispatch_remote_msg(self, m: dict):
        mtype = m.get("type")
        msg_id = str(m.get("id") or "").strip()
        if msg_id and mtype in ("chat", "tip", "pin", "poll_update", "poll_start"):
            if not nostr_bridge._mark_seen(self._seen_msg_ids, msg_id):
                return
        if mtype == "chat":
            self.on_event("chat", m.get("sender", "?"), m.get("text", ""))
        elif mtype in ("init", "presence"):
            self.on_event("viewers", int(m.get("viewers", 0)))
            if "likes" in m:
                self.on_event("likes", int(m.get("likes", 0)))
        elif mtype == "presence_join":
            peer = str(m.get("sender") or "").strip()
            if peer:
                self._nostr_peers.add(peer)
                self.on_event("viewers", len(self._nostr_peers))
        elif mtype == "tip":
            self.on_event("tip", m.get("sender", "anon"), m.get("giftName", "Hediye"), float(m.get("giftCost", 0.0)), m.get("giftEmoji", "🎁"))
        elif mtype == "like":
            self.on_event("likes", int(m.get("total", m.get("count", 1))))
        elif mtype == "pin":
            self.on_event("pin", m.get("text", ""))
        elif mtype in ("poll_update", "poll_start"):
            self.on_event("poll", m)
        elif mtype == "stream_status":
            self.on_event("stream_status", m.get("status", ""))
        elif mtype == "remote_control":
            self.on_event("status", f"✅ Mobil komut yürütüldü: {m.get('command', '')}")
        elif mtype == "error":
            self.on_event("status", f"❌ Yetki hatası: {m.get('code', 'forbidden')} ({m.get('for', '')})")

    async def _run_socket_session(self, ws, stream_id: str, nostr_mode: bool):
        self._is_nostr_mode = nostr_mode
        self.connected = True
        if nostr_mode:
            sub_id = f"rc_{uuid.uuid4().hex[:10]}"
            await ws.send(nostr_bridge.build_subscribe_frame(sub_id, stream_id))
            join_id, join_wire, _ = nostr_bridge.build_publish_frame(
                self._nostr_seckey,
                stream_id,
                {"type": "presence_join", "sender": self._username, "id": f"join_rc_{int(time.time() * 1000)}"},
                default_sender=self._username,
            )
            nostr_bridge._mark_seen(self._seen_event_ids, join_id)
            await ws.send(join_wire)
            self.on_event("status", f"🌐 {stream_id} KaleNet Nostr rölesine bağlandı (sunucusuz)")
        else:
            self.on_event("status", f"🔌 {stream_id} kontrolüne bağlandı")

        async def sender():
            while True:
                msg = await self._q.get()
                if nostr_mode:
                    ev_id, wire_json, raw_payload = nostr_bridge.build_publish_frame(
                        self._nostr_seckey, stream_id, msg, default_sender=self._username
                    )
                    nostr_bridge._mark_seen(self._seen_event_ids, ev_id)
                    await ws.send(wire_json)
                    try:
                        self._dispatch_remote_msg(json.loads(raw_payload))
                    except Exception:
                        pass
                else:
                    await ws.send(json.dumps(msg))

        st = asyncio.ensure_future(sender())
        try:
            async for raw in ws:
                if nostr_mode:
                    m = nostr_bridge.unwrap_event_content(raw, self._seen_event_ids, stream_id=stream_id)
                    if m is not None:
                        self._dispatch_remote_msg(m)
                else:
                    try:
                        m = json.loads(raw)
                    except Exception:
                        continue
                    if isinstance(m, dict):
                        self._dispatch_remote_msg(m)
        finally:
            st.cancel()

    async def _main(self, url, stream_id):
        self._q = asyncio.Queue()
        try:
            try:
                async with websockets.connect(url, max_size=None, compression=None, open_timeout=3) as ws:
                    await self._run_socket_session(ws, stream_id, nostr_mode=False)
                    return
            except Exception:
                pass

            last_err = None
            for relay_url in nostr_bridge.PUBLIC_RELAYS:
                try:
                    async with websockets.connect(relay_url, max_size=None, compression=None, open_timeout=5) as ws:
                        await self._run_socket_session(ws, stream_id, nostr_mode=True)
                        return
                except Exception as ex:
                    last_err = ex
                    continue

            if last_err is not None:
                self.on_event("status", f"Kumanda bağlantı hatası: {last_err}")
        except Exception as e:
            self.on_event("status", f"Kumanda bağlantı hatası: {e}")
        finally:
            self._is_nostr_mode = False
            self.connected = False
            self.on_event("status", "Kumanda bağlantısı kapandı")

    def send(self, msg):
        if not (self.connected and self._loop and self._q):
            return False
        self._loop.call_soon_threadsafe(self._q.put_nowait, msg)
        return True

    def command(self, command, **extra):
        ts_ms = int(time.time() * 1000)
        val_str = str(extra.get("value", "") or "")
        payload = {"type": "remote_control", "command": command, "ts": ts_ms, **extra}
        if getattr(self, "key", ""):
            payload["broadcaster_key"] = self.key
            payload["auth_sig"] = nostr_bridge.sign_control_auth(
                self.key, self._stream_id, "remote_control", f"{command}:{val_str}", ts_ms
            )
        return self.send(payload)

    def disconnect(self):
        loop = self._loop
        self._loop = None
        self.connected = False
        if loop:
            def stop():
                for t in asyncio.all_tasks(loop):
                    t.cancel()
            loop.call_soon_threadsafe(stop)
