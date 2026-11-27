"""KaleStudio Yayıncı Stüdyosu arayüzü (OBS-benzeri çok kaynaklı, sahneli, mikserli koyu siberpunk stüdyo)."""
import os

# KURAL #11 / YASAK #3: numpy / cv2 (streamer üzerinden) içe aktarılmadan ÖNCE zorunlu.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import io
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

import obs_pro_engine
from streamer import (
    COLOR_PRESETS,
    WIN_POSITIONS,
    DesktopStreamer,
    RemoteController,
    bring_window_to_front,
    get_window_under_cursor,
    list_audio_devices,
    list_capturable_windows,
    list_monitors,
    set_window_exclude_from_capture,
)

BG, PANEL, CARD, CYAN, GOLD = "#0D0E15", "#141724", "#1A1F33", "#00F5D4", "#FFD700"
FG, MUTED, RED = "#E8EAF2", "#8A8FA8", "#FF4D6D"

LAYOUT_OPTIONS = (
    ("Çift Yayın: PC Tam Ekran (16:9) + Mobil Sığdır (9:16)", "dual"),
    ("Bilgisayar Tam Ekran (16:9 Kesintisiz - 1280x720)", "pc_fullscreen"),
    ("Mobil Tam Sığdır (9:16 Kesintisiz Tuval - 720x1280)", "mobile_fit"),
    ("Mobil Merkez Kırpma (9:16 Klasik)", "mobile_crop"),
)
CAPTURE_OPTIONS = (
    ("🖥️ Monitör", "monitor"),
    ("🎮 Oto Oyun", "game_auto"),
    ("🪟 Pencere", "window"),
    ("✂️ Bölge", "region"),
    ("🎥 Sadece Kamera", "camera_only"),
    ("🖼️ Görsel", "image"),
)
SCENE_BUTTONS = (
    ("🎮 Canlı", "live"),
    ("💬 Tam Cam", "chatting"),
    ("⏳ Başlıyor", "starting"),
    ("☕ Kısa Ara", "brb"),
    ("🔒 Gizlilik", "privacy"),
    ("🏁 Kapanış", "ending"),
)
CAM_OPTIONS = (
    ("Kamera 0 (Varsayılan)", 0),
    ("Kamera 1 (Harici USB)", 1),
    ("Siber-Avatar (Sanal Kamera)", -1),
)
PIP_POS_OPTIONS = (
    "Alt-Merkez", "Alt-Sol", "Alt-Sağ",
    "Üst-Merkez", "Üst-Sol", "Üst-Sağ",
    "İç Sağ-Alt", "İç Sol-Alt", "İç Sağ-Üst", "İç Sol-Üst",
    "Serbest (Sürükle)",
)
PIP_SHAPE_OPTIONS = ("Kutu (4:3)", "Daire", "Kare (1:1)")

PREV_PORT = (225, 400)
PREV_LAND = (256, 144)


class StudioApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("KaleStudio Yayıncı Stüdyosu • OBS Pro")
        self.configure(bg=BG)
        self.geometry("1380x880")
        self.minsize(1200, 820)
        self.events = queue.Queue()
        self.streamer = DesktopStreamer(
            fps=20,
            layout_mode="dual",
            pip_enabled=True,
            cam_index=0,
            pip_position="Alt-Merkez",
            pip_size="Orta",
        )
        s = self.streamer
        s.on_chat = lambda *a: self.events.put(("chat", a))
        s.on_tip = lambda *a: self.events.put(("tip", a))
        s.on_viewers = lambda n: self.events.put(("viewers", n))
        s.on_preview = lambda p, l: self.events.put(("preview", (p, l)))
        s.on_status = lambda t: self.events.put(("status", t))
        s.on_stats = lambda f, k: self.events.put(("stats", (f, k)))
        s.on_audio_level = lambda d, m: self.events.put(("audio_level", (d, m)))
        self.total_pts = 0.0
        self.live = False
        self._photo_port = None
        self._photo_land = None
        self._windows_list = []
        self._monitors_list = []
        self._scene_btns = {}
        self._pick_after_id = None
        self._save_prof_after_id = None
        self._profile_path = obs_pro_engine.StudioProfileManager.default_path()
        self._drag_state = {"mob": {"target": "window", "ox": 0, "oy": 0}, "pc": {"target": "window", "ox": 0, "oy": 0}}
        self._style()
        self._build()
        self.audio_devs = list_audio_devices()
        self.dev_box["values"] = ["(varsayılan mikrofon)"] + [f"{i}: {n}" for i, n in self.audio_devs]
        self.dev_box.current(0)
        self._refresh_monitors()
        self._refresh_windows()
        self._load_studio_profile()
        self._sync_scene_buttons()
        self.hotkeys = obs_pro_engine.GlobalHotkeyManager(lambda act: self.events.put(("hotkey", act)))
        self.hotkeys.start()
        self.after(40, self._pump)
        self.after(200, self._auto_start)
        self.protocol("WM_DELETE_WINDOW", self._close)

    def _auto_start(self):
        if not self.live:
            self._toggle()

    def _style(self):
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure("TCombobox", fieldbackground=BG, background=PANEL, foreground=FG,
                     arrowcolor=CYAN, bordercolor="#2A2F45", lightcolor=PANEL, darkcolor=PANEL)
        st.map("TCombobox", fieldbackground=[("readonly", BG)], foreground=[("readonly", FG)],
               selectbackground=[("readonly", BG)], selectforeground=[("readonly", CYAN)])
        st.configure("TNotebook", background=PANEL, borderwidth=0, tabmargins=(2, 2, 2, 0))
        st.configure("TNotebook.Tab", background=BG, foreground=MUTED, padding=(12, 6),
                     font=("Segoe UI", 9, "bold"), borderwidth=0)
        st.map("TNotebook.Tab", background=[("selected", CARD)], foreground=[("selected", CYAN)])
        self.option_add("*TCombobox*Listbox.background", BG)
        self.option_add("*TCombobox*Listbox.foreground", FG)
        self.option_add("*TCombobox*Listbox.selectBackground", CYAN)
        self.option_add("*TCombobox*Listbox.selectForeground", BG)

    def _lbl(self, parent, text, **kw):
        return tk.Label(parent, text=text, bg=kw.pop("bg", PANEL), fg=kw.pop("fg", FG), **kw)

    def _entry(self, parent, var):
        return tk.Entry(parent, textvariable=var, bg=BG, fg=FG, insertbackground=CYAN,
                        relief="flat", highlightthickness=1, highlightbackground="#2A2F45",
                        highlightcolor=CYAN)

    def _check(self, parent, text, var, command):
        return tk.Checkbutton(parent, text=text, variable=var, bg=PANEL, fg=FG, selectcolor=BG,
                              activebackground=PANEL, activeforeground=CYAN, command=command)

    def _combo(self, parent, values, default, command):
        cb = ttk.Combobox(parent, state="readonly", values=list(values))
        cb.set(default)
        cb.bind("<<ComboboxSelected>>", lambda _e: command())
        return cb

    def _build(self):
        left = tk.Frame(self, bg=PANEL, width=290)
        mid = tk.Frame(self, bg=PANEL)
        right = tk.Frame(self, bg=PANEL, width=350)
        left.pack(side="left", fill="y", padx=(10, 5), pady=10)
        right.pack(side="right", fill="both", padx=(5, 10), pady=10)
        right.pack_propagate(False)
        mid.pack(side="left", fill="both", expand=True, padx=5, pady=10)

        # --- SOL: Çift önizleme + Sürükleme Seçici + Sahne Geçişi + Kayıt/Snapshot
        self.port_title = self._lbl(left, "MOBİL ÖNİZLEME (9:16 • Sürükle/Tekerlek)", fg=CYAN, font=("Segoe UI", 9, "bold"))
        self.port_title.pack(pady=(6, 2))
        self.canvas = tk.Canvas(left, width=PREV_PORT[0], height=PREV_PORT[1], bg="#000",
                                highlightthickness=2, highlightbackground=CYAN, cursor="hand2")
        self.canvas.pack(padx=10)
        self.canvas.bind("<ButtonPress-1>", lambda e: self._canvas_press("mob", e))
        self.canvas.bind("<B1-Motion>", lambda e: self._canvas_drag("mob", e))
        self.canvas.bind("<ButtonPress-3>", lambda e: self._canvas_press("mob", e, force_target="window"))
        self.canvas.bind("<B3-Motion>", lambda e: self._canvas_drag("mob", e, force_target="window"))
        self.canvas.bind("<MouseWheel>", lambda e: self._canvas_wheel("mob", e))

        self.land_title = self._lbl(left, "PC ÖNİZLEME (16:9 • Sürükle/Tekerlek)", fg=GOLD, font=("Segoe UI", 9, "bold"))
        self.land_title.pack(pady=(6, 2))
        self.canvas_pc = tk.Canvas(left, width=PREV_LAND[0], height=PREV_LAND[1], bg="#000",
                                   highlightthickness=2, highlightbackground=GOLD, cursor="hand2")
        self.canvas_pc.pack(padx=10)
        self.canvas_pc.bind("<ButtonPress-1>", lambda e: self._canvas_press("pc", e))
        self.canvas_pc.bind("<B1-Motion>", lambda e: self._canvas_drag("pc", e))
        self.canvas_pc.bind("<ButtonPress-3>", lambda e: self._canvas_press("pc", e, force_target="window"))
        self.canvas_pc.bind("<B3-Motion>", lambda e: self._canvas_drag("pc", e, force_target="window"))
        self.canvas_pc.bind("<MouseWheel>", lambda e: self._canvas_wheel("pc", e))

        drag_bar = tk.Frame(left, bg=PANEL)
        drag_bar.pack(fill="x", padx=10, pady=(4, 0))
        self.drag_target_var = tk.StringVar(value="auto")
        for lbl_t, val_t in (("🎯 Oto", "auto"), ("📚 Katman", "layer"), ("🎥 Cam", "camera"), ("🪟 Ekran", "window")):
            tk.Radiobutton(
                drag_bar, text=lbl_t, value=val_t, variable=self.drag_target_var,
                bg=PANEL, fg=FG, selectcolor=BG, activebackground=PANEL, activeforeground=CYAN,
                font=("Segoe UI", 8, "bold"),
            ).pack(side="left", padx=1)

        tele = tk.Frame(left, bg=PANEL)
        tele.pack(fill="x", padx=10, pady=(4, 2))
        self.fps_lbl = self._lbl(tele, "FPS: 0", fg=GOLD, font=("Consolas", 9, "bold"))
        self.fps_lbl.pack(side="left")
        self.viewers_lbl = self._lbl(tele, "👁 0", fg=FG, font=("Segoe UI", 9, "bold"))
        self.viewers_lbl.pack(side="left", padx=10)
        self.uptime_lbl = self._lbl(tele, "⏱ 00:00:00", fg=CYAN, font=("Consolas", 9, "bold"))
        self.uptime_lbl.pack(side="right")

        sc_box = tk.LabelFrame(left, text=" 🎬 SAHNELER & STÜDYO GEÇİŞİ ", bg=PANEL, fg=CYAN,
                               font=("Segoe UI", 8, "bold"), bd=1, relief="solid")
        sc_box.pack(fill="x", padx=10, pady=(4, 4))
        for idx, (lbl, mode) in enumerate(SCENE_BUTTONS):
            btn = tk.Button(sc_box, text=lbl, bg=BG, fg=FG, activebackground=CYAN, activeforeground=BG,
                            relief="flat", font=("Segoe UI", 8, "bold"),
                            command=lambda m=mode: self._select_scene(m))
            btn.grid(row=idx // 3, column=idx % 3, sticky="ew", padx=2, pady=2, ipady=2)
            sc_box.columnconfigure(idx % 3, weight=1)
            self._scene_btns[mode] = btn

        st_bar = tk.Frame(sc_box, bg=PANEL)
        st_bar.grid(row=2, column=0, columnspan=3, sticky="ew", padx=2, pady=(2, 3))
        self.studio_mode_var = tk.BooleanVar(value=False)
        self._check(st_bar, "🎛️ Stüdyo Modu", self.studio_mode_var, self._toggle_studio_mode).pack(side="left")
        self.trans_btn = tk.Button(st_bar, text="⚡ Yayına Geçir", bg="#1E2438", fg=GOLD,
                                   activebackground=GOLD, activeforeground=BG, relief="flat",
                                   font=("Segoe UI", 8, "bold"), command=self._push_transition)
        self.trans_btn.pack(side="right", ipadx=6, ipady=1)

        rec_row = tk.Frame(left, bg=PANEL)
        rec_row.pack(fill="x", padx=10, pady=(2, 6))
        self.rec_btn = tk.Button(rec_row, text="⏺ fMP4 Kayıt", bg=CARD, fg=CYAN,
                                 activebackground=RED, activeforeground=BG, relief="flat",
                                 font=("Segoe UI", 8, "bold"), command=self._toggle_record)
        self.rec_btn.pack(side="left", fill="x", expand=True, padx=(0, 2), ipady=3)
        self.clip_btn = tk.Button(rec_row, text="⏪ 30sn Klip", bg=CARD, fg=GOLD,
                                  activebackground=GOLD, activeforeground=BG, relief="flat",
                                  font=("Segoe UI", 8, "bold"), command=self._save_instant_clip)
        self.clip_btn.pack(side="left", padx=2, ipady=3, ipadx=5)
        self.snap_btn = tk.Button(rec_row, text="📸", bg=CARD, fg=FG,
                                  activebackground=CYAN, activeforeground=BG, relief="flat",
                                  font=("Segoe UI", 8, "bold"), command=self._save_snapshot)
        self.snap_btn.pack(side="left", padx=(2, 0), ipady=3, ipadx=5)

        # --- ORTA: OBS Pro v2 Sekmeli Kokpit + Sabit Yayın Barı
        hw_info = obs_pro_engine.SmartEncoderProbe.detect()
        hw_badge = hw_info["best_encoder"].upper()
        self._lbl(mid, f"OBS PRO v2 KOKPİTİ • AKILLI GPU ({hw_badge}) • SIFIR ZAYIFLIK", fg=CYAN,
                  font=("Segoe UI", 10, "bold")).pack(pady=(6, 4))

        self.nb = ttk.Notebook(mid)
        self.nb.pack(fill="both", expand=True, padx=12, pady=(0, 6))

        tab_src = tk.Frame(self.nb, bg=PANEL)
        tab_layers = tk.Frame(self.nb, bg=PANEL)
        tab_cam = tk.Frame(self.nb, bg=PANEL)
        tab_aud = tk.Frame(self.nb, bg=PANEL)
        tab_sim = tk.Frame(self.nb, bg=PANEL)
        self.nb.add(tab_src, text="🖥️ Kaynak")
        self.nb.add(tab_layers, text="📚 Katmanlar")
        self.nb.add(tab_cam, text="🎥 Kamera & VFX")
        self.nb.add(tab_aud, text="🎚️ Ses DSP")
        self.nb.add(tab_sim, text="📡 Simulcast & GPU")

        self._build_tab_sources(tab_src)
        self._build_tab_layers(tab_layers)
        self._build_tab_camera(tab_cam)
        self._build_tab_audio_overlays(tab_aud)
        self._build_tab_simulcast_gpu(tab_sim)

        # Sabit Alt Yayın Kontrol Barı
        ctrl = tk.LabelFrame(mid, text=" 📡 YAYIN BAĞLANTISI & CANLI KONTROL ", bg=PANEL, fg=GOLD,
                             font=("Segoe UI", 8, "bold"), bd=1, relief="solid")
        ctrl.pack(fill="x", padx=12, pady=(0, 8))
        self.url_var = tk.StringVar(value="ws://localhost:8088")
        self.title_var = tk.StringVar(value="KaleStudio Masaüstü Oyun Yayını 🎮")
        self.id_var = tk.StringVar(value="kalestudio_live")

        fgrid = tk.Frame(ctrl, bg=PANEL)
        fgrid.pack(fill="x", padx=8, pady=4)
        self._lbl(fgrid, "Sunucu URL", fg=MUTED, anchor="w", font=("Segoe UI", 8)).grid(row=0, column=0, sticky="w", padx=3)
        self._lbl(fgrid, "Yayın ID", fg=MUTED, anchor="w", font=("Segoe UI", 8)).grid(row=0, column=1, sticky="w", padx=3)
        self._entry(fgrid, self.url_var).grid(row=1, column=0, sticky="ew", padx=3, ipady=2)
        self._entry(fgrid, self.id_var).grid(row=1, column=1, sticky="ew", padx=3, ipady=2)
        self._lbl(fgrid, "Yayın Başlığı", fg=MUTED, anchor="w", font=("Segoe UI", 8)).grid(row=2, column=0, columnspan=2, sticky="w", padx=3, pady=(3, 0))
        self._entry(fgrid, self.title_var).grid(row=3, column=0, columnspan=2, sticky="ew", padx=3, pady=(0, 3), ipady=2)
        fgrid.columnconfigure(0, weight=2)
        fgrid.columnconfigure(1, weight=1)

        brow = tk.Frame(ctrl, bg=PANEL)
        brow.pack(fill="x", padx=8, pady=(2, 4))
        self.btn = tk.Button(brow, text="YAYINI BAŞLAT", bg=CYAN, fg=BG, font=("Segoe UI", 12, "bold"),
                             relief="flat", activebackground=GOLD, command=self._toggle)
        self.btn.pack(side="left", fill="x", expand=True, ipady=5)
        self.bitrate_lbl = self._lbl(brow, "Bitrate: 0 kbps", fg=GOLD, font=("Consolas", 10, "bold"), width=18)
        self.bitrate_lbl.pack(side="right", padx=(8, 0))

        self.status_lbl = self._lbl(ctrl, "Hazır • " + obs_pro_engine.GlobalHotkeyManager.SUMMARY_TEXT,
                                    fg=MUTED, wraplength=540, justify="left", font=("Segoe UI", 8))
        self.status_lbl.pack(padx=8, pady=(0, 4), fill="x")

        # --- SAĞ: Canlı Sohbet + Bahşiş + Uzaktan Kumanda
        self._lbl(right, "CANLI SOHBET", fg=CYAN, font=("Segoe UI", 10, "bold")).pack(pady=(8, 4))
        self.tip_banner = tk.Label(right, text="", bg=PANEL, fg=BG, font=("Segoe UI", 11, "bold"),
                                   wraplength=330)
        self.tip_banner.pack(fill="x", padx=10)
        self.total_lbl = self._lbl(right, "Toplam kazanç: 0.000 Puan", fg=GOLD, font=("Segoe UI", 12, "bold"))
        self.total_lbl.pack(pady=4)
        box = tk.Frame(right, bg=PANEL)
        box.pack(fill="both", expand=True, padx=10)
        self.chat = tk.Text(box, bg=BG, fg=FG, relief="flat", wrap="word", state="disabled",
                            font=("Segoe UI", 10))
        sb = tk.Scrollbar(box, command=self.chat.yview)
        self.chat.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.chat.pack(side="left", fill="both", expand=True)
        self.chat.tag_config("name", foreground=CYAN, font=("Segoe UI", 10, "bold"))
        self.chat.tag_config("tip", foreground=GOLD, font=("Segoe UI", 10, "bold"))
        row = tk.Frame(right, bg=PANEL)
        row.pack(fill="x", padx=10, pady=(10, 4))
        self.msg_var = tk.StringVar()
        e = self._entry(row, self.msg_var)
        e.pack(side="left", fill="x", expand=True, ipady=5)
        e.bind("<Return>", lambda _e: self._send())
        tk.Button(row, text="Gönder", bg=GOLD, fg=BG, relief="flat", command=self._send
                  ).pack(side="left", padx=(6, 0), ipady=2)
        arow_social = tk.Frame(right, bg=PANEL)
        arow_social.pack(fill="x", padx=10, pady=(0, 6))
        tk.Button(arow_social, text="📌 Sabit Mesaj (Pin)", bg="#1E2438", fg=CYAN,
                  activebackground=CYAN, activeforeground=BG, relief="flat",
                  font=("Segoe UI", 9, "bold"), command=self._send_pin
                  ).pack(side="left", fill="x", expand=True, padx=(0, 4), ipady=3)
        tk.Button(arow_social, text="📊 Hızlı Anket", bg="#1E2438", fg=GOLD,
                  activebackground=GOLD, activeforeground=BG, relief="flat",
                  font=("Segoe UI", 9, "bold"), command=self._send_poll
                  ).pack(side="left", fill="x", expand=True, padx=(4, 0), ipady=3)

        tk.Button(right, text="📱 Mobil Yayın Uzaktan Kumanda", bg="#1E2438", fg=GOLD,
                  activebackground=GOLD, activeforeground=BG, relief="flat",
                  font=("Segoe UI", 9, "bold"), command=self._open_remote
                  ).pack(fill="x", padx=10, pady=(0, 10), ipady=3)

    def _build_tab_sources(self, parent):
        # 1. Yakalama Kaynağı Seçici
        src_lf = tk.LabelFrame(parent, text=" 🎯 YAYIN KAYNAĞI TÜRÜ (OBS SOURCES) ", bg=PANEL, fg=CYAN,
                               font=("Segoe UI", 9, "bold"), bd=1, relief="solid")
        src_lf.pack(fill="x", padx=10, pady=(8, 6))
        self.cap_mode_var = tk.StringVar(value="monitor")
        for idx, (lbl, val) in enumerate(CAPTURE_OPTIONS):
            rb = tk.Radiobutton(src_lf, text=lbl, value=val, variable=self.cap_mode_var,
                                bg=PANEL, fg=FG, selectcolor=BG, activebackground=PANEL,
                                activeforeground=CYAN, font=("Segoe UI", 9, "bold"),
                                command=self._apply_capture_mode)
            rb.grid(row=idx // 3, column=idx % 3, sticky="w", padx=8, pady=3)
            src_lf.columnconfigure(idx % 3, weight=1)

        # 2. Uygulama / Oyun Penceresi Seçimi
        win_lf = tk.LabelFrame(parent, text=" 🪟 UYGULAMA / OYUN PENCERESİ SEÇİMİ ", bg=PANEL, fg=GOLD,
                               font=("Segoe UI", 9, "bold"), bd=1, relief="solid")
        win_lf.pack(fill="x", padx=10, pady=4)
        self.win_box = ttk.Combobox(win_lf, state="readonly")
        self.win_box.pack(fill="x", padx=8, pady=(6, 4))
        self.win_box.bind("<<ComboboxSelected>>", lambda _e: self._on_window_selected())

        wbtns = tk.Frame(win_lf, bg=PANEL)
        wbtns.pack(fill="x", padx=8, pady=(0, 4))
        tk.Button(wbtns, text="🔄 Listeyi Yenile", bg=CARD, fg=CYAN, relief="flat",
                  activebackground=CYAN, activeforeground=BG, font=("Segoe UI", 8, "bold"),
                  command=self._refresh_windows).pack(side="left", fill="x", expand=True, padx=(0, 3), ipady=3)
        self.pick_btn = tk.Button(wbtns, text="🎯 İmleçle Pencere Seç (3sn)", bg=CARD, fg=GOLD, relief="flat",
                                  activebackground=GOLD, activeforeground=BG, font=("Segoe UI", 8, "bold"),
                                  command=self._pick_window_countdown)
        self.pick_btn.pack(side="left", fill="x", expand=True, padx=3, ipady=3)
        tk.Button(wbtns, text="📌 Öne Getir", bg=CARD, fg=FG, relief="flat",
                  activebackground=CYAN, activeforeground=BG, font=("Segoe UI", 8, "bold"),
                  command=self._bring_selected_window).pack(side="left", padx=(3, 0), ipady=3, ipadx=6)

        self.win_info_lbl = self._lbl(win_lf, "İpucu: Seçili pencere diğer pencerelerin altında kalsa bile yakalanır.",
                                      fg=MUTED, font=("Segoe UI", 8), anchor="w")
        self.win_info_lbl.pack(fill="x", padx=8, pady=(0, 5))

        # 3. Monitör, Özel Bölge & Görsel Kaynağı
        ex_lf = tk.LabelFrame(parent, text=" 🖥️ MONİTÖR, ÖZEL BÖLGE & GÖRSEL ", bg=PANEL, fg=CYAN,
                              font=("Segoe UI", 9, "bold"), bd=1, relief="solid")
        ex_lf.pack(fill="x", padx=10, pady=4)

        mrow = tk.Frame(ex_lf, bg=PANEL)
        mrow.pack(fill="x", padx=8, pady=(6, 3))
        self._lbl(mrow, "Monitör:", fg=MUTED, width=10, anchor="w").pack(side="left")
        self.mon_box = ttk.Combobox(mrow, state="readonly")
        self.mon_box.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.mon_box.bind("<<ComboboxSelected>>", lambda _e: self._on_monitor_selected())
        tk.Button(mrow, text="🔄", bg=CARD, fg=CYAN, relief="flat", font=("Segoe UI", 8, "bold"),
                  command=self._refresh_monitors).pack(side="left", ipadx=6, ipady=2)

        rrow = tk.Frame(ex_lf, bg=PANEL)
        rrow.pack(fill="x", padx=8, pady=3)
        tk.Button(rrow, text="📐 Ekrandan Bölge Çiz", bg=CARD, fg=GOLD, relief="flat",
                  activebackground=GOLD, activeforeground=BG, font=("Segoe UI", 8, "bold"),
                  command=self._select_screen_region).pack(side="left", ipady=3, ipadx=8)
        self.region_lbl = self._lbl(rrow, "Bölge: Tam ekran", fg=MUTED, font=("Consolas", 8), anchor="w")
        self.region_lbl.pack(side="left", padx=8)

        irow = tk.Frame(ex_lf, bg=PANEL)
        irow.pack(fill="x", padx=8, pady=(3, 6))
        tk.Button(irow, text="📁 Görsel Dosyası Seç...", bg=CARD, fg=CYAN, relief="flat",
                  activebackground=CYAN, activeforeground=BG, font=("Segoe UI", 8, "bold"),
                  command=self._choose_image_source).pack(side="left", ipady=3, ipadx=8)
        self.image_lbl = self._lbl(irow, "Görsel seçilmedi", fg=MUTED, font=("Segoe UI", 8), anchor="w")
        self.image_lbl.pack(side="left", padx=8)

        # 4. Çıktı Düzeni, Yayın Penceresi Konumu & Gizlilik Kalkanı
        out_lf = tk.LabelFrame(parent, text=" 📐 ÇIKTI DÜZENİ, YAYIN PENCERESİ & KALKAN ", bg=PANEL, fg=CYAN,
                               font=("Segoe UI", 9, "bold"), bd=1, relief="solid")
        out_lf.pack(fill="x", padx=10, pady=4)
        self._lbl(out_lf, "Yayın Görüntü Modu", fg=MUTED, anchor="w").pack(fill="x", padx=8, pady=(4, 0))
        self.layout_box = self._combo(out_lf, [t for t, _ in LAYOUT_OPTIONS], LAYOUT_OPTIONS[0][0],
                                      self._apply_layout)
        self.layout_box.pack(fill="x", padx=8, pady=(2, 4))

        wlay = tk.Frame(out_lf, bg=PANEL)
        wlay.pack(fill="x", padx=8, pady=(0, 3))
        self._lbl(wlay, "Pencere Konumu:", fg=MUTED, anchor="w", font=("Segoe UI", 8)).grid(row=0, column=0, sticky="w", padx=(0, 4), pady=2)
        self.win_pos_box = self._combo(wlay, WIN_POSITIONS, "Otomatik (Merkez)", self._apply_win_layout)
        self.win_pos_box.grid(row=0, column=1, columnspan=2, sticky="ew", padx=2, pady=2)
        tk.Button(wlay, text="↺ Sıfırla", bg=CARD, fg=GOLD, relief="flat", font=("Segoe UI", 8, "bold"),
                  command=self._reset_win_layout).grid(row=0, column=3, sticky="e", padx=(6, 0), pady=2, ipady=1, ipadx=6)

        self.win_scale_var = tk.IntVar(value=78)
        self.win_scale_pc_var = tk.IntVar(value=100)
        self._lbl(wlay, "Mobil (%):", fg=MUTED, anchor="w", font=("Segoe UI", 8)).grid(row=1, column=0, sticky="w", padx=(0, 4))
        tk.Scale(wlay, from_=35, to=100, orient="horizontal", variable=self.win_scale_var,
                 bg=PANEL, fg=CYAN, troughcolor=BG, highlightthickness=0, activebackground=GOLD,
                 showvalue=True, command=lambda _v: self._apply_win_layout()).grid(row=1, column=1, sticky="ew", padx=2)
        self._lbl(wlay, "PC (%):", fg=MUTED, anchor="w", font=("Segoe UI", 8)).grid(row=1, column=2, sticky="w", padx=(8, 4))
        tk.Scale(wlay, from_=35, to=100, orient="horizontal", variable=self.win_scale_pc_var,
                 bg=PANEL, fg=GOLD, troughcolor=BG, highlightthickness=0, activebackground=CYAN,
                 showvalue=True, command=lambda _v: self._apply_win_layout()).grid(row=1, column=3, sticky="ew", padx=2)
        wlay.columnconfigure(1, weight=1)
        wlay.columnconfigure(3, weight=1)

        self.screen_var = tk.BooleanVar(value=True)
        self._check(out_lf, "Ekran / Pencere yakalamayı açık tut", self.screen_var,
                    lambda: setattr(self.streamer, "capture_screen", self.screen_var.get())
                    ).pack(anchor="w", padx=6)
        self.exclude_var = tk.BooleanVar(value=False)
        self._check(out_lf, "🛡️ Stüdyo Penceresini Yayından Gizle (Tam Ekranda Sonsuz Döngüyü Önle)",
                    self.exclude_var, self._toggle_self_exclude).pack(anchor="w", padx=6, pady=(0, 4))

    def _build_tab_camera(self, parent):
        pip = tk.LabelFrame(parent, text=" 🎥 YAYINCI KAMERASI (PiP KUTU • SÜRÜKLE VEYA SEÇ) ", bg=PANEL, fg=CYAN,
                            font=("Segoe UI", 9, "bold"), bd=1, relief="solid")
        pip.pack(fill="x", padx=10, pady=(8, 6))

        top_c = tk.Frame(pip, bg=PANEL)
        top_c.grid(row=0, column=0, columnspan=2, sticky="ew", padx=6, pady=(4, 2))
        self.pip_var = tk.BooleanVar(value=True)
        self._check(top_c, "Kamerayı Yayına Ekle (PiP)", self.pip_var, self._apply_pip).pack(side="left")
        self.mirror_var = tk.BooleanVar(value=True)
        self._check(top_c, "🪞 Kamerayı Aynala", self.mirror_var, self._apply_filters).pack(side="right")

        self.cam_box = self._combo(pip, [t for t, _ in CAM_OPTIONS], CAM_OPTIONS[0][0], self._apply_pip)
        self.pos_box = self._combo(pip, PIP_POS_OPTIONS, "Alt-Merkez", self._apply_pip)
        self.shape_box = self._combo(pip, PIP_SHAPE_OPTIONS, "Kutu (4:3)", self._apply_pip)
        for r, (text, w) in enumerate((("Kamera Seçimi", self.cam_box), ("Telefon Konumu", self.pos_box),
                                       ("Kamera Şekli", self.shape_box)), start=1):
            self._lbl(pip, text, fg=MUTED, anchor="w").grid(row=r, column=0, sticky="w", padx=6, pady=2)
            w.grid(row=r, column=1, sticky="ew", padx=6, pady=2)

        self._lbl(pip, "Kutu Boyutu (%)", fg=MUTED, anchor="w").grid(row=4, column=0, sticky="w", padx=6, pady=2)
        self.scale_var = tk.IntVar(value=24)
        self.scale_slider = tk.Scale(pip, from_=12, to=45, orient="horizontal", variable=self.scale_var,
                                     bg=PANEL, fg=CYAN, troughcolor=BG, highlightthickness=0,
                                     activebackground=GOLD, showvalue=True, command=lambda _v: self._apply_pip())
        self.scale_slider.grid(row=4, column=1, sticky="ew", padx=6, pady=0)

        qframe = tk.Frame(pip, bg=PANEL)
        qframe.grid(row=5, column=0, columnspan=2, sticky="ew", padx=6, pady=(4, 2))
        quick_zones = (
            ("↖ Üst-Sol", "Üst-Sol"), ("↑ Üst-Orta", "Üst-Merkez"), ("↗ Üst-Sağ", "Üst-Sağ"),
            ("⬅ İç-Sol", "İç Sol-Alt"), ("✋ Sürükle", "Serbest (Sürükle)"), ("➡ İç-Sağ", "İç Sağ-Alt"),
            ("↙ Alt-Sol", "Alt-Sol"), ("↓ Alt-Orta", "Alt-Merkez"), ("↘ Alt-Sağ", "Alt-Sağ"),
        )
        for idx, (lbl_txt, pos_val) in enumerate(quick_zones):
            b = tk.Button(qframe, text=lbl_txt, bg=BG, fg=FG, activebackground=CYAN, activeforeground=BG,
                          relief="flat", font=("Segoe UI", 8, "bold"),
                          command=lambda pv=pos_val: self._quick_pos(pv))
            b.grid(row=idx // 3, column=idx % 3, sticky="ew", padx=2, pady=1, ipady=1)
            qframe.columnconfigure(idx % 3, weight=1)
        pip.columnconfigure(1, weight=1)
        self.cam_lbl = self._lbl(pip, "İpucu: Soldaki önizleme üzerinde fareyle kamerayı sürükleyin!",
                                 fg=GOLD, anchor="w", font=("Segoe UI", 8))
        self.cam_lbl.grid(row=6, column=0, columnspan=2, sticky="w", padx=6, pady=(2, 4))

        # Eklentisiz Yeşil Perde (Chroma Key) & Arka Plan Bulanıklaştırma
        vfx = tk.LabelFrame(parent, text=" 🟩 YEŞİL PERDE (CHROMA KEY) & ARKA PLAN VFX ", bg=PANEL, fg=CYAN,
                            font=("Segoe UI", 9, "bold"), bd=1, relief="solid")
        vfx.pack(fill="x", padx=10, pady=4)
        self._lbl(vfx, "Kamera VFX", fg=MUTED, anchor="w").grid(row=0, column=0, sticky="w", padx=6, pady=3)
        self.vfx_box = self._combo(vfx, obs_pro_engine.CameraVfxProcessor.MODES, "Yok (Normal)", self._apply_cam_vfx)
        self.vfx_box.grid(row=0, column=1, sticky="ew", padx=6, pady=3)
        self._lbl(vfx, "Kesim / Güç (%)", fg=MUTED, anchor="w").grid(row=1, column=0, sticky="w", padx=6)
        self.vfx_sim_var = tk.IntVar(value=38)
        tk.Scale(vfx, from_=12, to=80, orient="horizontal", variable=self.vfx_sim_var,
                 bg=PANEL, fg=CYAN, troughcolor=BG, highlightthickness=0, activebackground=GOLD,
                 command=lambda _v: self._apply_cam_vfx()).grid(row=1, column=1, sticky="ew", padx=6)
        vfx.columnconfigure(1, weight=1)

        # Renk Filtreleri & Kalite Ayarları
        flt = tk.LabelFrame(parent, text=" 🎨 RENK FİLTRELERİ & AKIŞ KALİTESİ ", bg=PANEL, fg=GOLD,
                            font=("Segoe UI", 9, "bold"), bd=1, relief="solid")
        flt.pack(fill="x", padx=10, pady=4)
        self._lbl(flt, "Renk Ön Ayarı", fg=MUTED, anchor="w").grid(row=0, column=0, sticky="w", padx=6, pady=3)
        self.filter_box = self._combo(flt, COLOR_PRESETS, "Normal", self._apply_filters)
        self.filter_box.grid(row=0, column=1, sticky="ew", padx=6, pady=3)

        self._lbl(flt, "Parlaklık", fg=MUTED, anchor="w").grid(row=1, column=0, sticky="w", padx=6)
        self.bright_var = tk.DoubleVar(value=1.0)
        tk.Scale(flt, from_=0.5, to=1.5, resolution=0.05, orient="horizontal", variable=self.bright_var,
                 bg=PANEL, fg=CYAN, troughcolor=BG, highlightthickness=0, activebackground=GOLD,
                 command=lambda _v: self._apply_filters()).grid(row=1, column=1, sticky="ew", padx=6)

        self._lbl(flt, "Kontrast", fg=MUTED, anchor="w").grid(row=2, column=0, sticky="w", padx=6)
        self.contrast_var = tk.DoubleVar(value=1.0)
        tk.Scale(flt, from_=0.5, to=1.5, resolution=0.05, orient="horizontal", variable=self.contrast_var,
                 bg=PANEL, fg=CYAN, troughcolor=BG, highlightthickness=0, activebackground=GOLD,
                 command=lambda _v: self._apply_filters()).grid(row=2, column=1, sticky="ew", padx=6)

        q_row = tk.Frame(flt, bg=PANEL)
        q_row.grid(row=3, column=0, columnspan=2, sticky="ew", padx=6, pady=(2, 6))
        self._lbl(q_row, "FPS:", fg=MUTED).pack(side="left")
        self.fps_box = self._combo(q_row, ("15", "20", "25", "30", "45", "60"), "25", self._apply_filters)
        self.fps_box.configure(width=5)
        self.fps_box.pack(side="left", padx=(4, 12))
        self._lbl(q_row, "JPEG Kalite:", fg=MUTED).pack(side="left")
        self.qual_var = tk.IntVar(value=58)
        tk.Scale(q_row, from_=40, to=95, orient="horizontal", variable=self.qual_var,
                 bg=PANEL, fg=GOLD, troughcolor=BG, highlightthickness=0,
                 command=lambda _v: self._apply_filters()).pack(side="left", fill="x", expand=True, padx=4)
        tk.Button(q_row, text="↺ Sıfırla", bg=CARD, fg=CYAN, relief="flat",
                  font=("Segoe UI", 8, "bold"), command=self._reset_filters).pack(side="right", ipady=2, ipadx=6)
        flt.columnconfigure(1, weight=1)

    def _build_tab_audio_overlays(self, parent):
        mix = tk.LabelFrame(parent, text=" 🎚️ ÇİFT KANALLI OBS SES MİKSERİ & VU METRE ", bg=PANEL, fg=CYAN,
                            font=("Segoe UI", 9, "bold"), bd=1, relief="solid")
        mix.pack(fill="x", padx=10, pady=(8, 6))

        self.audio_var = tk.StringVar(value="mix")
        arow = tk.Frame(mix, bg=PANEL)
        arow.pack(fill="x", padx=6, pady=(4, 4))
        for text, val in (("Mikser (Oyun+Mik)", "mix"), ("Masaüstü", "loopback"),
                          ("Mikrofon", "mic"), ("Sessiz", "off")):
            tk.Radiobutton(arow, text=text, value=val, variable=self.audio_var, bg=PANEL, fg=FG,
                           selectcolor=BG, activebackground=PANEL, activeforeground=CYAN,
                           font=("Segoe UI", 8, "bold"), command=self._apply_audio).pack(side="left", padx=(0, 6))

        # Kanal 1: Masaüstü Sesi
        drow = tk.Frame(mix, bg=PANEL)
        drow.pack(fill="x", padx=8, pady=2)
        self._lbl(drow, "🖥️ Masaüstü / Oyun", fg=FG, width=18, anchor="w", font=("Segoe UI", 8, "bold")).pack(side="left")
        self.d_muted = False
        self.d_mute_btn = tk.Button(drow, text="🔊", bg=CARD, fg=CYAN, relief="flat", width=3,
                                    command=self._toggle_desk_mute)
        self.d_mute_btn.pack(side="left", padx=4)
        self.d_vol_var = tk.IntVar(value=100)
        tk.Scale(drow, from_=0, to=150, orient="horizontal", variable=self.d_vol_var,
                 bg=PANEL, fg=CYAN, troughcolor=BG, highlightthickness=0, showvalue=True,
                 command=lambda _v: self._apply_audio()).pack(side="left", fill="x", expand=True)
        self.vu_desk = tk.Canvas(mix, height=10, bg=BG, highlightthickness=1, highlightbackground="#2A2F45")
        self.vu_desk.pack(fill="x", padx=10, pady=(0, 6))

        # Kanal 2: Mikrofon
        mrow = tk.Frame(mix, bg=PANEL)
        mrow.pack(fill="x", padx=8, pady=2)
        self._lbl(mrow, "🎙️ Mikrofon Girişi", fg=FG, width=18, anchor="w", font=("Segoe UI", 8, "bold")).pack(side="left")
        self.m_muted = False
        self.m_mute_btn = tk.Button(mrow, text="🎙️", bg=CARD, fg=GOLD, relief="flat", width=3,
                                    command=self._toggle_mic_mute)
        self.m_mute_btn.pack(side="left", padx=4)
        self.m_vol_var = tk.IntVar(value=100)
        tk.Scale(mrow, from_=0, to=150, orient="horizontal", variable=self.m_vol_var,
                 bg=PANEL, fg=GOLD, troughcolor=BG, highlightthickness=0, showvalue=True,
                 command=lambda _v: self._apply_audio()).pack(side="left", fill="x", expand=True)
        self.vu_mic = tk.Canvas(mix, height=10, bg=BG, highlightthickness=1, highlightbackground="#2A2F45")
        self.vu_mic.pack(fill="x", padx=10, pady=(0, 4))

        self.dev_box = ttk.Combobox(mix, state="readonly")
        self.dev_box.pack(fill="x", padx=8, pady=(2, 4))
        self.dev_box.bind("<<ComboboxSelected>>", lambda _e: self._apply_audio())

        dsp = tk.LabelFrame(parent, text=" 🎛️ STÜDYO SES DSP (GÜRÜLTÜ KAPISI • KOMPRESÖR • DUCKING) ", bg=PANEL, fg=CYAN,
                            font=("Segoe UI", 9, "bold"), bd=1, relief="solid")
        dsp.pack(fill="x", padx=10, pady=4)
        d_top = tk.Frame(dsp, bg=PANEL)
        d_top.pack(fill="x", padx=6, pady=(4, 2))
        self.ngate_var = tk.BooleanVar(value=True)
        self.comp_var = tk.BooleanVar(value=True)
        self.duck_var = tk.BooleanVar(value=True)
        self._check(d_top, "🔇 Gürültü Kesici (Fan/Klavye)", self.ngate_var, self._apply_dsp).pack(side="left")
        self._check(d_top, "📻 Ses Dengeleyici (Compressor)", self.comp_var, self._apply_dsp).pack(side="right")

        d_bot = tk.Frame(dsp, bg=PANEL)
        d_bot.pack(fill="x", padx=6, pady=(0, 5))
        self._check(d_bot, "🔉 Konuşunca Oyunu Kıs (%):", self.duck_var, self._apply_dsp).pack(side="left")
        self.duck_amt_var = tk.IntVar(value=62)
        tk.Scale(d_bot, from_=15, to=85, orient="horizontal", variable=self.duck_amt_var,
                 bg=PANEL, fg=GOLD, troughcolor=BG, highlightthickness=0, showvalue=True,
                 command=lambda _v: self._apply_dsp()).pack(side="left", fill="x", expand=True, padx=6)

        # OBS Katmanlar (HUD / Ticker / Goal / OSD Chat)
        ov = tk.LabelFrame(parent, text=" ✨ EKRAN KATMANLARI (OVERLAYS & HUD) ", bg=PANEL, fg=GOLD,
                           font=("Segoe UI", 9, "bold"), bd=1, relief="solid")
        ov.pack(fill="x", padx=10, pady=4)

        self.ticker_var = tk.BooleanVar(value=False)
        self._check(ov, "📰 Kayan Alt Bant (Duyuru Şeridi / Ticker)", self.ticker_var,
                    self._apply_overlays).pack(anchor="w", padx=6, pady=(4, 1))
        trow = tk.Frame(ov, bg=PANEL)
        trow.pack(fill="x", padx=10, pady=(0, 4))
        self.ticker_txt_var = tk.StringVar(value=self.streamer.ticker_text)
        te = self._entry(trow, self.ticker_txt_var)
        te.pack(side="left", fill="x", expand=True, ipady=2)
        te.bind("<Return>", lambda _e: self._apply_overlays())
        tk.Button(trow, text="Uygula", bg=CARD, fg=CYAN, relief="flat", font=("Segoe UI", 8, "bold"),
                  command=self._apply_overlays).pack(side="left", padx=(6, 0), ipady=2, ipadx=8)

        self.goal_var = tk.BooleanVar(value=False)
        self._check(ov, "🎯 Bağış / Kazanç Hedef Çubuğu (Support Goal Bar)", self.goal_var,
                    self._apply_overlays).pack(anchor="w", padx=6, pady=(2, 1))
        grow = tk.Frame(ov, bg=PANEL)
        grow.pack(fill="x", padx=10, pady=(0, 4))
        self.goal_title_var = tk.StringVar(value=self.streamer.goal_title)
        self.goal_target_var = tk.StringVar(value="10.0")
        self._entry(grow, self.goal_title_var).pack(side="left", fill="x", expand=True, ipady=2)
        self._lbl(grow, "Hedef Puan:", fg=MUTED, font=("Segoe UI", 8)).pack(side="left", padx=(6, 2))
        ge = self._entry(grow, self.goal_target_var)
        ge.configure(width=7)
        ge.pack(side="left", ipady=2)
        tk.Button(grow, text="Güncelle", bg=CARD, fg=GOLD, relief="flat", font=("Segoe UI", 8, "bold"),
                  command=self._apply_overlays).pack(side="left", padx=(6, 0), ipady=2, ipadx=6)

        self.osd_chat_var = tk.BooleanVar(value=False)
        self._check(ov, "💬 Ekran Üstü Canlı Sohbet Kutusu (OSD Chat Overlay)", self.osd_chat_var,
                    self._apply_overlays).pack(anchor="w", padx=6, pady=(2, 6))

    def _build_tab_layers(self, parent):
        top_lf = tk.LabelFrame(parent, text=" 📚 ÇOK KATMANLI OBS SAHNE AĞACI (ÜST ÜSTE DİZ & BOYUTLANDIR) ",
                               bg=PANEL, fg=CYAN, font=("Segoe UI", 9, "bold"), bd=1, relief="solid")
        top_lf.pack(fill="both", expand=True, padx=10, pady=(8, 6))

        add_bar = tk.Frame(top_lf, bg=PANEL)
        add_bar.pack(fill="x", padx=8, pady=(6, 4))
        for txt, fg_c, cmd in (
            ("🖼️ Görsel/Logo", CYAN, self._add_image_layer),
            ("🎞️ Video/MP4", GOLD, self._add_video_layer),
            ("🔤 Metin Ekle", CYAN, self._add_text_layer),
            ("🟦 Renk Şeridi", FG, self._add_box_layer),
        ):
            tk.Button(add_bar, text=txt, bg=CARD, fg=fg_c, relief="flat", font=("Segoe UI", 8, "bold"),
                      activebackground=CYAN, activeforeground=BG, command=cmd).pack(
                side="left", fill="x", expand=True, padx=2, ipady=3
            )

        self.layers_lb = tk.Listbox(top_lf, bg=BG, fg=FG, height=6, selectbackground=CYAN, selectforeground=BG,
                                    relief="flat", font=("Consolas", 9))
        self.layers_lb.pack(fill="both", expand=True, padx=8, pady=4)
        self.layers_lb.bind("<<ListboxSelect>>", lambda _e: self._on_layer_select())

        act_bar = tk.Frame(top_lf, bg=PANEL)
        act_bar.pack(fill="x", padx=8, pady=(0, 4))
        for txt, fg_c, cmd in (
            ("👁 Gizle/Göster", CYAN, self._toggle_layer_vis),
            ("▲ Üste Al", FG, lambda: self._move_layer(1)),
            ("▼ Alta Al", FG, lambda: self._move_layer(-1)),
            ("🗑️ Katmanı Sil", RED, self._delete_layer),
        ):
            tk.Button(act_bar, text=txt, bg="#1E2438", fg=fg_c, relief="flat", font=("Segoe UI", 8, "bold"),
                      command=cmd).pack(side="left", fill="x", expand=True, padx=2, ipady=2)

        prop = tk.LabelFrame(parent, text=" 📐 SEÇİLİ KATMAN KONUM, BOYUT & SAYDAMLIK ",
                             bg=PANEL, fg=GOLD, font=("Segoe UI", 9, "bold"), bd=1, relief="solid")
        prop.pack(fill="x", padx=10, pady=(0, 6))
        self.lyr_x_var = tk.IntVar(value=50)
        self.lyr_y_var = tk.IntVar(value=20)
        self.lyr_sc_var = tk.IntVar(value=26)
        self.lyr_op_var = tk.IntVar(value=100)
        for r, (lbl_t, var, lo, hi) in enumerate((
            ("Yatay X (%)", self.lyr_x_var, 0, 100),
            ("Dikey Y (%)", self.lyr_y_var, 0, 100),
            ("Boyut (%)", self.lyr_sc_var, 5, 100),
            ("Saydamlık (%)", self.lyr_op_var, 10, 100),
        )):
            self._lbl(prop, lbl_t, fg=MUTED, font=("Segoe UI", 8)).grid(row=r // 2, column=(r % 2) * 2, sticky="w", padx=6)
            tk.Scale(prop, from_=lo, to=hi, orient="horizontal", variable=var, bg=PANEL, fg=CYAN,
                     troughcolor=BG, highlightthickness=0, showvalue=True,
                     command=lambda _v: self._apply_selected_layer_props()).grid(
                row=r // 2, column=(r % 2) * 2 + 1, sticky="ew", padx=4
            )
        prop.columnconfigure(1, weight=1)
        prop.columnconfigure(3, weight=1)

        t_row = tk.Frame(prop, bg=PANEL)
        t_row.grid(row=2, column=0, columnspan=4, sticky="ew", padx=6, pady=(2, 5))
        self._lbl(t_row, "Metin:", fg=MUTED, font=("Segoe UI", 8)).pack(side="left")
        self.lyr_txt_var = tk.StringVar(value="🔥 CANLI YAYIN BAŞLADI!")
        self._entry(t_row, self.lyr_txt_var).pack(side="left", fill="x", expand=True, padx=4, ipady=2)
        tk.Button(t_row, text="Metni Güncelle", bg=CARD, fg=GOLD, relief="flat", font=("Segoe UI", 8, "bold"),
                  command=self._apply_selected_layer_props).pack(side="right", ipadx=6, ipady=2)

    def _build_tab_simulcast_gpu(self, parent):
        info = obs_pro_engine.SmartEncoderProbe.detect()
        gov = tk.LabelFrame(parent, text=" 🤖 OTONOM AKILLI MOD & SIFIR-ZAYIFLIK ZIRHI ",
                            bg=PANEL, fg=CYAN, font=("Segoe UI", 9, "bold"), bd=1, relief="solid")
        gov.pack(fill="x", padx=10, pady=(8, 6))
        hw_txt = (
            f"✅ Donanım Kodlayıcı: {info['best_encoder'].upper()} • "
            f"Çökmez fMP4 Kayıt • 30sn RAM Klip • 0 Siyah Ekran Kalkanı"
        )
        self._lbl(gov, hw_txt, fg=GOLD, font=("Segoe UI", 8, "bold"), anchor="w").pack(fill="x", padx=8, pady=(5, 2))

        mode_row = tk.Frame(gov, bg=PANEL)
        mode_row.pack(fill="x", padx=6, pady=(2, 5))
        self.auto_gov_var = tk.BooleanVar(value=True)
        self._check(
            mode_row,
            "🤖 Tam Otonom 'Tek-Tık Akıllı Mod' (GPU, Bitrate & Ağ Tıkanıklığını Otomatik Yönet)",
            self.auto_gov_var,
            self._toggle_autonomous_mode,
        ).pack(side="left")

        # İsteğe Bağlı Uzman Ayar Çekmecesi (Otonom Mod açıkken gizlenir — sıfır OBS karmaşası!)
        self.expert_frame = tk.LabelFrame(parent, text=" 🛠️ UZMAN KODLAYICI ÇEKMECESİ (MANUEL OVERRIDE) ",
                                          bg=PANEL, fg=GOLD, font=("Segoe UI", 8, "bold"), bd=1, relief="solid")
        enc_choices = ["auto"] + list(info.get("available_encoders") or ["libx264"])
        self._lbl(self.expert_frame, "Kodlayıcı:", fg=MUTED, font=("Segoe UI", 8)).grid(row=0, column=0, sticky="w", padx=6, pady=3)
        self.exp_enc_box = self._combo(self.expert_frame, enc_choices, "auto", self._apply_expert_settings)
        self.exp_enc_box.grid(row=0, column=1, sticky="ew", padx=4, pady=3)

        self._lbl(self.expert_frame, "Bitrate (kbps):", fg=MUTED, font=("Segoe UI", 8)).grid(row=0, column=2, sticky="w", padx=6)
        self.exp_br_var = tk.StringVar(value="4500")
        self._entry(self.expert_frame, self.exp_br_var).grid(row=0, column=3, sticky="ew", padx=4, ipady=2)

        self._lbl(self.expert_frame, "Sahne Geçişi:", fg=MUTED, font=("Segoe UI", 8)).grid(row=1, column=0, sticky="w", padx=6, pady=3)
        self.exp_trans_box = self._combo(self.expert_frame, ("fade (Yumuşak 350ms)", "cut (Anında Kes)"),
                                         "fade (Yumuşak 350ms)", self._apply_expert_settings)
        self.exp_trans_box.grid(row=1, column=1, columnspan=2, sticky="ew", padx=4, pady=3)
        tk.Button(self.expert_frame, text="Uygula", bg=CARD, fg=CYAN, relief="flat", font=("Segoe UI", 8, "bold"),
                  command=self._apply_expert_settings).grid(row=1, column=3, sticky="ew", padx=4, pady=3)
        self.expert_frame.columnconfigure(1, weight=1)
        self.expert_frame.columnconfigure(3, weight=1)

        # Hibrit Çoklu-Yayın (Simulcast: KaleStudio + Twitch / YouTube / Kick / Özel RTMP)
        sim = tk.LabelFrame(parent, text=" 📡 HİBRİT ÇOKLU-YAYIN (KALESTUDIO + TWITCH / YOUTUBE / KICK RTMP) ",
                            bg=PANEL, fg=GOLD, font=("Segoe UI", 9, "bold"), bd=1, relief="solid")
        sim.pack(fill="both", expand=True, padx=10, pady=4)

        self.sim_enable_var = tk.BooleanVar(value=False)
        self._check(
            sim,
            "🌐 KaleStudio (<100ms) ile Aynı Anda Dış RTMP Platformlarına da GPU Yayını Bas",
            self.sim_enable_var,
            self._apply_simulcast,
        ).pack(anchor="w", padx=6, pady=(4, 2))

        p_row = tk.Frame(sim, bg=PANEL)
        p_row.pack(fill="x", padx=8, pady=2)
        self._lbl(p_row, "Platform:", fg=MUTED, font=("Segoe UI", 8)).pack(side="left")
        self.sim_plat_box = self._combo(
            p_row, tuple(obs_pro_engine.SimulcastRtmpEngine.PLATFORM_URLS.keys()), "Twitch", self._on_sim_platform_change
        )
        self.sim_plat_box.configure(width=12)
        self.sim_plat_box.pack(side="left", padx=4)
        self.sim_url_var = tk.StringVar(value=obs_pro_engine.SimulcastRtmpEngine.PLATFORM_URLS["Twitch"])
        self._entry(p_row, self.sim_url_var).pack(side="left", fill="x", expand=True, padx=2, ipady=2)

        k_row = tk.Frame(sim, bg=PANEL)
        k_row.pack(fill="x", padx=8, pady=2)
        self._lbl(k_row, "Stream Key:", fg=MUTED, font=("Segoe UI", 8)).pack(side="left")
        self.sim_key_var = tk.StringVar(value="")
        self.sim_key_entry = self._entry(k_row, self.sim_key_var)
        self.sim_key_entry.configure(show="•")
        self.sim_key_entry.pack(side="left", fill="x", expand=True, padx=4, ipady=2)
        tk.Button(k_row, text="➕ Hedef Ekle", bg=CARD, fg=CYAN, relief="flat", font=("Segoe UI", 8, "bold"),
                  command=self._add_sim_target).pack(side="left", padx=2, ipadx=6, ipady=2)
        tk.Button(k_row, text="🗑️ Sil", bg=CARD, fg=RED, relief="flat", font=("Segoe UI", 8, "bold"),
                  command=self._remove_sim_target).pack(side="left", padx=2, ipadx=4, ipady=2)

        self._sim_targets: list[dict] = []
        self.sim_lb = tk.Listbox(sim, bg=BG, fg=FG, height=3, selectbackground=GOLD, selectforeground=BG,
                                 relief="flat", font=("Consolas", 8))
        self.sim_lb.pack(fill="both", expand=True, padx=8, pady=(2, 6))

    # ---- OBS Kaynak, Pencere, Bölge, Sahne & Kayıt eylemleri
    def _outer_hwnd(self) -> int:
        try:
            wm = self.wm_frame()
            if wm and str(wm).startswith("0x"):
                return int(wm, 16)
        except Exception:
            pass
        try:
            return int(self.winfo_id())
        except Exception:
            return 0

    def _toggle_self_exclude(self):
        hwnd = self._outer_hwnd()
        ok = set_window_exclude_from_capture(hwnd, self.exclude_var.get())
        if ok:
            state = "yayından gizlendi (OBS Kalkanı aktif)" if self.exclude_var.get() else "yayında tekrar görünür"
            self._status(f"🛡️ Stüdyo penceresi {state}")
        else:
            self._status("⚠️ Bu Windows sürümünde pencere gizleme desteklenmedi")

    def _refresh_monitors(self):
        self._monitors_list = list_monitors()
        labels = [m["label"] for m in self._monitors_list]
        self.mon_box["values"] = labels
        cur_idx = self.streamer.monitor
        sel_pos = next((i for i, m in enumerate(self._monitors_list) if m["index"] == cur_idx), 0)
        if not labels:
            return
        self.mon_box.current(sel_pos)

    def _on_monitor_selected(self):
        idx = self.mon_box.current()
        if 0 <= idx < len(self._monitors_list):
            mon = self._monitors_list[idx]
            self.cap_mode_var.set("monitor")
            self.streamer.set_capture_source(capture_mode="monitor", monitor=mon["index"])
            self._status(f"🖥️ Monitör kaynağı: {mon['label']}")

    def _refresh_windows(self):
        self._windows_list = list_capturable_windows(include_self=False)
        labels = []
        for w in self._windows_list:
            l, t, r, b = w["rect"]
            dim = "simge" if w["minimized"] else f"{max(0, r - l)}x{max(0, b - t)}"
            title = w["title"][:58]
            labels.append(f"{title}  [{dim} • PID {w['pid']}]")
        self.win_box["values"] = labels
        cur_hwnd = self.streamer.target_hwnd
        pos = next((i for i, w in enumerate(self._windows_list) if w["hwnd"] == cur_hwnd), -1)
        if pos >= 0:
            self.win_box.current(pos)
        elif labels:
            self.win_box.set("Bir uygulama veya oyun penceresi seçin...")
        else:
            self.win_box.set("Açık pencere bulunamadı")

    def _on_window_selected(self):
        idx = self.win_box.current()
        if 0 <= idx < len(self._windows_list):
            w = self._windows_list[idx]
            self.cap_mode_var.set("window")
            self.streamer.set_capture_source(
                capture_mode="window",
                target_hwnd=w["hwnd"],
                target_window_title=w["title"],
            )
            self.win_info_lbl.configure(text=f"🎯 Hedef Pencere: {w['title'][:52]} (HWND {w['hwnd']})", fg=CYAN)
            self._status(f"🪟 Pencere yakalama aktif: {w['title']}")

    def _pick_window_countdown(self, rem: int = 3):
        if self._pick_after_id is not None:
            try:
                self.after_cancel(self._pick_after_id)
            except Exception:
                pass
            self._pick_after_id = None
        if rem > 0:
            self.pick_btn.configure(text=f"⏳ Hedefin üzerine gelin ({rem}sn)...", bg=GOLD, fg=BG)
            self._status(f"🎯 Fareyi yakalamak istediğiniz pencerenin üzerine getirin ({rem}sn)...")
            self._pick_after_id = self.after(1000, lambda: self._pick_window_countdown(rem - 1))
            return
        self.pick_btn.configure(text="🎯 İmleçle Pencere Seç (3sn)", bg=CARD, fg=GOLD)
        info = get_window_under_cursor()
        if info is None or info["pid"] == os.getpid():
            self._status("⚠️ İmlecin altında harici bir uygulama penceresi bulunamadı")
            return
        self.cap_mode_var.set("window")
        self.streamer.set_capture_source(
            capture_mode="window",
            target_hwnd=info["hwnd"],
            target_window_title=info["title"],
        )
        self._refresh_windows()
        self.win_info_lbl.configure(text=f"🎯 İmleçle Seçildi: {info['title'][:52]}", fg=CYAN)
        self._status(f"🪟 İmleçle pencere seçildi: {info['title']}")

    def _bring_selected_window(self):
        idx = self.win_box.current()
        hwnd = self._windows_list[idx]["hwnd"] if 0 <= idx < len(self._windows_list) else self.streamer.target_hwnd
        if hwnd and bring_window_to_front(hwnd):
            self._status("📌 Seçili pencere öne getirildi")
        else:
            self._status("⚠️ Öne getirilecek geçerli bir pencere seçin")

    def _select_screen_region(self):
        mons = list_monitors()
        m0 = mons[0] if mons else {"left": 0, "top": 0, "width": self.winfo_screenwidth(), "height": self.winfo_screenheight()}
        vx, vy, vw, vh = m0["left"], m0["top"], m0["width"], m0["height"]

        ov = tk.Toplevel(self)
        ov.overrideredirect(True)
        ov.geometry(f"{vw}x{vh}+{vx}+{vy}")
        ov.attributes("-topmost", True)
        ov.attributes("-alpha", 0.34)
        ov.configure(bg="#05070D")

        cv = tk.Canvas(ov, width=vw, height=vh, bg="#05070D", highlightthickness=0, cursor="crosshair")
        cv.pack(fill="both", expand=True)
        cv.create_text(vw // 2, 48, text="✂️ Yakalanacak bölgeyi fareyle sürükleyip seçin • İptal: ESC",
                       fill=CYAN, font=("Segoe UI", 16, "bold"))
        state = {"x0": 0, "y0": 0, "rect": None, "lbl": None}

        def _phys_cursor():
            try:
                import ctypes
                from ctypes import wintypes

                pt = wintypes.POINT()
                if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                    return int(pt.x), int(pt.y)
            except Exception:
                pass
            return int(ev_last[0]), int(ev_last[1])

        ev_last = [0, 0]

        def on_down(ev):
            ev_last[0], ev_last[1] = ev.x_root, ev.y_root
            px0, py0 = _phys_cursor()
            state["x0"], state["y0"] = ev.x, ev.y
            state["px0"], state["py0"] = px0, py0
            if state["rect"]:
                cv.delete(state["rect"])
            if state["lbl"]:
                cv.delete(state["lbl"])
            state["rect"] = cv.create_rectangle(ev.x, ev.y, ev.x, ev.y, outline=CYAN, width=3)
            state["lbl"] = cv.create_text(ev.x, max(18, ev.y - 14), text="0 x 0", fill=GOLD,
                                          font=("Consolas", 12, "bold"))

        def on_move(ev):
            if not state["rect"]:
                return
            x0, y0 = state["x0"], state["y0"]
            cv.coords(state["rect"], x0, y0, ev.x, ev.y)
            cv.coords(state["lbl"], (x0 + ev.x) // 2, max(18, min(y0, ev.y) - 16))
            cv.itemconfigure(state["lbl"], text=f"{abs(ev.x - x0)} x {abs(ev.y - y0)}")

        def on_up(ev):
            ev_last[0], ev_last[1] = ev.x_root, ev.y_root
            px1, py1 = _phys_cursor()
            px0, py0 = state.get("px0", vx + state["x0"]), state.get("py0", vy + state["y0"])
            rx = min(px0, px1)
            ry = min(py0, py1)
            rw = abs(px1 - px0)
            rh = abs(py1 - py0)
            ov.destroy()
            if rw >= 32 and rh >= 32:
                self.cap_mode_var.set("region")
                self.streamer.set_capture_source(capture_mode="region", crop_rect=(rx, ry, rw, rh))
                self.region_lbl.configure(text=f"Bölge: ({rx}, {ry}) • {rw}x{rh}", fg=CYAN)
                self._status(f"✂️ Özel bölge yakalama aktif: {rw}x{rh}")
                self._schedule_profile_save()
            else:
                self._status("Bölge seçimi iptal edildi (çok küçük alan)")

        cv.bind("<Button-1>", on_down)
        cv.bind("<B1-Motion>", on_move)
        cv.bind("<ButtonRelease-1>", on_up)
        ov.bind("<Escape>", lambda _e: ov.destroy())
        ov.bind("<Button-3>", lambda _e: ov.destroy())
        ov.focus_force()

    def _choose_image_source(self):
        path = filedialog.askopenfilename(
            parent=self,
            title="Yayın Görseli / Kapak Seç",
            filetypes=[("Görseller", "*.png;*.jpg;*.jpeg;*.webp;*.bmp"), ("Tüm Dosyalar", "*.*")],
        )
        if path:
            self.cap_mode_var.set("image")
            self.streamer.set_capture_source(capture_mode="image", custom_image_path=path)
            self.image_lbl.configure(text=os.path.basename(path)[:36], fg=CYAN)
            self._status(f"🖼️ Görsel kaynağı aktif: {os.path.basename(path)}")

    def _apply_capture_mode(self):
        mode = self.cap_mode_var.get()
        if mode == "window" and not self.streamer.target_hwnd:
            self._refresh_windows()
            if self._windows_list:
                self.win_box.current(0)
                self._on_window_selected()
                return
        elif mode == "region" and self.streamer.crop_rect is None:
            self._select_screen_region()
            return
        elif mode == "image" and not self.streamer.custom_image_path:
            self._choose_image_source()
            return
        self.streamer.set_capture_source(capture_mode=mode)
        if mode == "game_auto":
            self._status("🎮 Otomatik Oyun Yakalama aktif (Direct3D11 WGC): Oyuna geçtiğiniz an otomatik kilitlenir!")
        else:
            self._status(f"🎯 Yayın kaynağı değiştirildi: {mode} ({self.streamer.wgc_engine.active_backend})")
        self._schedule_profile_save()

    def _select_scene(self, mode: str):
        self.streamer.set_scene(mode)
        self._sync_scene_buttons()
        labels = dict((v, k) for k, v in SCENE_BUTTONS)
        self._status(f"🎬 Sahne: {labels.get(mode, mode)}")

    def _sync_scene_buttons(self):
        cur = self.streamer.scene_mode
        staged = self.streamer.transitions.staged_scene if self.streamer.transitions.studio_mode else cur
        for mode, btn in self._scene_btns.items():
            if mode == cur:
                active_bg = RED if mode == "privacy" else CYAN
                btn.configure(bg=active_bg, fg=BG)
            elif self.streamer.transitions.studio_mode and mode == staged:
                btn.configure(bg=GOLD, fg=BG)
            else:
                btn.configure(bg=BG, fg=FG)

    def _toggle_record(self):
        if not self.streamer.recording:
            p = self.streamer.start_recording()
            if p:
                self.rec_btn.configure(text="⏹ Durdur", bg=RED, fg=BG)
        else:
            self.streamer.stop_recording()
            self.rec_btn.configure(text="⏺ fMP4 Kayıt", bg=CARD, fg=CYAN)

    def _save_instant_clip(self):
        threading.Thread(target=self.streamer.save_instant_clip, daemon=True).start()

    def _toggle_studio_mode(self):
        on = self.studio_mode_var.get()
        self.streamer.transitions.studio_mode = on
        self.streamer.transitions.staged_scene = self.streamer.scene_mode
        self._status("🎛️ Stüdyo Ön-İzleme Modu AÇIK: Sahne seçip '⚡ Yayına Geçir'e basın" if on else "🎛️ Doğrudan Canlı Geçiş Modu aktif")

    def _push_transition(self):
        self.streamer.push_studio_transition()
        self._sync_scene_buttons()

    def _apply_cam_vfx(self):
        mode = self.vfx_box.get()
        val = self.vfx_sim_var.get()
        blur_k = max(5, min(35, int(val * 0.45)))
        self.streamer.cam_vfx.configure(mode=mode, similarity=val / 100.0, blur_strength=blur_k)
        self._status(f"🟩 Kamera VFX: {mode} (Güç %{val})")

    def _apply_dsp(self):
        self.streamer.audio_dsp.configure(
            noise_gate_enabled=self.ngate_var.get(),
            compressor_enabled=self.comp_var.get(),
            ducking_enabled=self.duck_var.get(),
            ducking_amount=self.duck_amt_var.get() / 100.0,
        )
        self._status(
            f"🎛️ Ses DSP: Gate={'Açık' if self.ngate_var.get() else 'Kapalı'} • "
            f"Kompresör={'Açık' if self.comp_var.get() else 'Kapalı'} • "
            f"Ducking=%{self.duck_amt_var.get() if self.duck_var.get() else 0}"
        )

    # ---- 📚 Çok Katmanlı Sahne Ağacı Eylemleri
    def _refresh_layers_ui(self, select_id: str | None = None):
        snap = self.streamer.scene_graph.list_snapshot()
        self.layers_lb.delete(0, "end")
        sel_idx = -1
        for i, lyr in enumerate(snap):
            vis = "👁" if lyr.visible else "🚫"
            self.layers_lb.insert(
                "end",
                f"{vis} [{lyr.kind.upper():5s}] {lyr.name[:24]}  (X:{int(lyr.x_pct)}% Y:{int(lyr.y_pct)}% Boy:%{int(lyr.scale_pct)})",
            )
            if select_id and lyr.id == select_id:
                sel_idx = i
        if sel_idx >= 0:
            self.layers_lb.selection_set(sel_idx)
        if hasattr(self, "_save_prof_after_id"):
            self._schedule_profile_save()

    def _selected_layer(self):
        sel = self.layers_lb.curselection()
        snap = self.streamer.scene_graph.list_snapshot()
        if not sel or sel[0] >= len(snap):
            return None
        return snap[sel[0]]

    def _on_layer_select(self):
        lyr = self._selected_layer()
        if not lyr:
            return
        self.lyr_x_var.set(int(lyr.x_pct))
        self.lyr_y_var.set(int(lyr.y_pct))
        self.lyr_sc_var.set(int(lyr.scale_pct))
        self.lyr_op_var.set(int(lyr.opacity * 100))
        if lyr.kind == "text":
            self.lyr_txt_var.set(lyr.text)

    def _add_image_layer(self):
        p = filedialog.askopenfilename(
            parent=self, title="Katman Görseli / PNG Logo Seç",
            filetypes=[("Görseller", "*.png;*.webp;*.jpg;*.jpeg;*.bmp"), ("Tüm Dosyalar", "*.*")],
        )
        if p:
            lyr = self.streamer.scene_graph.add_layer("image", os.path.basename(p), path=p, x_pct=82, y_pct=14, scale_pct=20)
            self._refresh_layers_ui(lyr.id)
            self._status(f"🖼️ Görsel katmanı eklendi: {lyr.name}")

    def _add_video_layer(self):
        p = filedialog.askopenfilename(
            parent=self, title="Döngüsel Video / MP4 / GIF Katmanı Seç",
            filetypes=[("Videolar / GIF", "*.mp4;*.webm;*.avi;*.mov;*.gif"), ("Tüm Dosyalar", "*.*")],
        )
        if p:
            lyr = self.streamer.scene_graph.add_layer("video", os.path.basename(p), path=p, x_pct=50, y_pct=50, scale_pct=42)
            self._refresh_layers_ui(lyr.id)
            self._status(f"🎞️ Video döngü katmanı eklendi: {lyr.name}")

    def _add_text_layer(self):
        txt = self.lyr_txt_var.get().strip() or "🔥 CANLI YAYIN!"
        lyr = self.streamer.scene_graph.add_layer("text", txt[:22], text=txt, x_pct=50, y_pct=14, scale_pct=36)
        self._refresh_layers_ui(lyr.id)
        self._status(f"🔤 Metin katmanı eklendi: {txt[:28]}")

    def _add_box_layer(self):
        lyr = self.streamer.scene_graph.add_layer("box", "Neon Şerit Kutu", x_pct=50, y_pct=88, scale_pct=60, opacity=0.75)
        self._refresh_layers_ui(lyr.id)
        self._status("🟦 Şerit katmanı eklendi")

    def _toggle_layer_vis(self):
        lyr = self._selected_layer()
        if lyr:
            self.streamer.scene_graph.update_layer(lyr.id, visible=not lyr.visible)
            self._refresh_layers_ui(lyr.id)

    def _move_layer(self, delta: int):
        lyr = self._selected_layer()
        if lyr:
            self.streamer.scene_graph.move_layer(lyr.id, delta)
            self._refresh_layers_ui(lyr.id)

    def _delete_layer(self):
        lyr = self._selected_layer()
        if lyr:
            self.streamer.scene_graph.remove_layer(lyr.id)
            self._refresh_layers_ui()
            self._status(f"🗑️ Katman silindi: {lyr.name}")

    def _apply_selected_layer_props(self):
        lyr = self._selected_layer()
        if not lyr:
            return
        kw = dict(
            x_pct=float(self.lyr_x_var.get()),
            y_pct=float(self.lyr_y_var.get()),
            scale_pct=float(self.lyr_sc_var.get()),
            opacity=max(0.1, self.lyr_op_var.get() / 100.0),
        )
        if lyr.kind == "text":
            txt = self.lyr_txt_var.get().strip()
            if txt:
                kw["text"] = txt
                kw["name"] = txt[:22]
        self.streamer.scene_graph.update_layer(lyr.id, **kw)
        self._refresh_layers_ui(lyr.id)

    # ---- 🤖 Otonom Akıllı Mod & 📡 Hibrit Simulcast Eylemleri
    def _toggle_autonomous_mode(self):
        auto_on = self.auto_gov_var.get()
        self.streamer.governor.autonomous_mode = auto_on
        if auto_on:
            self.expert_frame.pack_forget()
            self._status("🤖 Tam Otonom Akıllı Mod aktif (GPU, Bitrate & Ağ Kalkanı otomatik)")
        else:
            self.expert_frame.pack(fill="x", padx=10, pady=(0, 6))
            self._apply_expert_settings()

    def _apply_expert_settings(self):
        self.streamer.governor.expert_encoder = self.exp_enc_box.get()
        try:
            self.streamer.governor.expert_bitrate_kbps = max(800, min(18000, int(self.exp_br_var.get().strip())))
        except Exception:
            self.streamer.governor.expert_bitrate_kbps = 4500
        self.streamer.transitions.transition_type = "fade" if self.exp_trans_box.get().startswith("fade") else "cut"
        self._status(
            f"🛠️ Uzman Modu: {self.streamer.governor.resolved_encoder().upper()} • "
            f"{self.streamer.governor.expert_bitrate_kbps} kbps • Geçiş={self.streamer.transitions.transition_type}"
        )

    def _on_sim_platform_change(self):
        plat = self.sim_plat_box.get()
        preset = obs_pro_engine.SimulcastRtmpEngine.PLATFORM_URLS.get(plat, "")
        if preset:
            self.sim_url_var.set(preset)

    def _add_sim_target(self):
        plat = self.sim_plat_box.get()
        url = self.sim_url_var.get().strip()
        key = self.sim_key_var.get().strip()
        if not url:
            self._status("⚠️ Geçerli bir RTMP sunucu adresi girin")
            return
        self._sim_targets.append({"name": plat, "url": url, "key": key})
        masked = (key[:4] + "••••") if len(key) > 4 else ("(anahtarsız)" if not key else "••••")
        self.sim_lb.insert("end", f"📡 {plat}: {url}  [{masked}]")
        self.sim_key_var.set("")
        self._apply_simulcast()

    def _remove_sim_target(self):
        sel = self.sim_lb.curselection()
        if not sel:
            return
        idx = sel[0]
        self.sim_lb.delete(idx)
        if 0 <= idx < len(self._sim_targets):
            self._sim_targets.pop(idx)
        self._apply_simulcast()

    def _apply_simulcast(self):
        en = self.sim_enable_var.get()
        self.streamer.simulcast.set_targets(en, self._sim_targets)
        if self.live:
            self.streamer.simulcast.stop()
            if en and self._sim_targets:
                self.streamer.simulcast.start((1280, 720), max(15, int(self.streamer.fps)))
        self._status(
            f"📡 Simulcast {'AKTİF' if (en and self._sim_targets) else 'HAZIR/KAPALI'} ({len(self._sim_targets)} RTMP hedefi)"
        )
        if hasattr(self, "_save_prof_after_id"):
            self._schedule_profile_save()

    def _save_snapshot(self):
        self.streamer.save_snapshot()

    def _apply_filters(self):
        try:
            fps_val = int(self.fps_box.get())
        except Exception:
            fps_val = 20
        self.streamer.set_visual_filters(
            color_preset=self.filter_box.get(),
            brightness=self.bright_var.get(),
            contrast=self.contrast_var.get(),
            cam_mirror=self.mirror_var.get(),
            fps=fps_val,
            jpeg_quality=self.qual_var.get(),
        )
        self._status(f"🎨 Filtre: {self.filter_box.get()} • {fps_val} FPS • Kalite %{self.qual_var.get()}")

    def _reset_filters(self):
        self.filter_box.set("Normal")
        self.bright_var.set(1.0)
        self.contrast_var.set(1.0)
        self.mirror_var.set(True)
        self.fps_box.set("20")
        self.qual_var.set(58)
        self._apply_filters()

    def _toggle_desk_mute(self):
        self.d_muted = not self.d_muted
        self.d_mute_btn.configure(text="🔇" if self.d_muted else "🔊", fg=RED if self.d_muted else CYAN)
        self._apply_audio()

    def _toggle_mic_mute(self):
        self.m_muted = not self.m_muted
        self.m_mute_btn.configure(text="🔇" if self.m_muted else "🎙️", fg=RED if self.m_muted else GOLD)
        self._apply_audio()

    def _selected_audio_dev(self):
        sel = self.dev_box.get()
        if ":" in sel:
            try:
                return int(sel.split(":", 1)[0])
            except Exception:
                return None
        return None

    def _apply_audio(self):
        self.streamer.set_audio_mixer(
            audio_mode=self.audio_var.get(),
            desktop_volume=self.d_vol_var.get() / 100.0,
            mic_volume=self.m_vol_var.get() / 100.0,
            desktop_muted=self.d_muted,
            mic_muted=self.m_muted,
            mic_device=self._selected_audio_dev(),
        )

    def _apply_overlays(self):
        try:
            tgt = float(self.goal_target_var.get().replace(",", "."))
        except Exception:
            tgt = 10.0
        self.streamer.set_overlays(
            ticker_enabled=self.ticker_var.get(),
            ticker_text=self.ticker_txt_var.get(),
            goal_enabled=self.goal_var.get(),
            goal_title=self.goal_title_var.get(),
            goal_target_pts=tgt,
            osd_chat_enabled=self.osd_chat_var.get(),
        )
        self._status("✨ Ekran katmanları güncellendi")

    @staticmethod
    def _draw_vu(canvas, level: float):
        w = max(80, canvas.winfo_width())
        h = max(8, canvas.winfo_height())
        canvas.delete("all")
        fill_w = int(max(0.0, min(1.0, level)) * w)
        if fill_w <= 1:
            return
        col = CYAN if level < 0.68 else (GOLD if level < 0.88 else RED)
        canvas.create_rectangle(0, 0, fill_w, h, fill=col, width=0)

    # ---- 📱 Mobil yayın uzaktan kumanda ve stüdyo monitörü
    def _open_remote(self):
        if getattr(self, "rc_win", None) and self.rc_win.winfo_exists():
            self.rc_win.lift()
            return
        self.rc_q = queue.Queue()
        self.rc_frame_q = queue.Queue(maxsize=2)
        self.rc_preview_stop = None
        self.rc = RemoteController(lambda *a: self.rc_q.put(a))
        w = self.rc_win = tk.Toplevel(self)
        w.title("📱 Mobil Yayın Uzaktan Kumanda & Stüdyo Monitörü")
        w.configure(bg=PANEL)
        w.geometry("820x740")
        w.protocol("WM_DELETE_WINDOW", self._close_remote)

        top_bar = tk.Frame(w, bg=PANEL)
        top_bar.pack(fill="x", padx=12, pady=(8, 4))
        self._lbl(top_bar, "📱 MOBİL YAYIN UZAKTAN KUMANDA & MONİTÖR", fg=CYAN, font=("Segoe UI", 11, "bold")).pack(side="left")

        main_frame = tk.Frame(w, bg=PANEL)
        main_frame.pack(fill="both", expand=True, padx=12, pady=4)

        col_left = tk.Frame(main_frame, bg=PANEL, width=300)
        col_left.pack(side="left", fill="both", expand=False, padx=(0, 8))

        self.rc_canvas = tk.Canvas(col_left, width=270, height=480, bg="#05060A", highlightthickness=1, highlightbackground="#1E2438")
        self.rc_canvas.pack(pady=(0, 4))
        self.rc_canvas.create_text(135, 240, text="📱 Canlı Video Bekleniyor...", fill=MUTED, font=("Segoe UI", 10))

        hud_f = tk.Frame(col_left, bg=PANEL)
        hud_f.pack(fill="x", pady=2)
        self.rc_lbl_viewers = self._lbl(hud_f, "👁️ 0 İzleyici", fg=CYAN, font=("Segoe UI", 9, "bold"))
        self.rc_lbl_viewers.pack(side="left", padx=4)
        self.rc_lbl_likes = self._lbl(hud_f, "❤️ 0 Beğeni", fg=RED, font=("Segoe UI", 9, "bold"))
        self.rc_lbl_likes.pack(side="left", padx=8)

        self._lbl(col_left, "💬 SOHBETE YAYINCI OLARAK YAZ (Enter):", fg=GOLD, font=("Segoe UI", 8, "bold")).pack(anchor="w", pady=(6, 2))
        chat_in_row = tk.Frame(col_left, bg=PANEL)
        chat_in_row.pack(fill="x", pady=2)
        self.rc_chat_input = tk.StringVar()
        ci_entry = self._entry(chat_in_row, self.rc_chat_input)
        ci_entry.pack(side="left", fill="x", expand=True)
        ci_entry.bind("<Return>", lambda e: self._rc_send_chat())
        self._rc_btn(chat_in_row, "📨 Gönder", self._rc_send_chat, side="right", padx=(4, 0))

        col_right = tk.Frame(main_frame, bg=PANEL)
        col_right.pack(side="right", fill="both", expand=True)

        self.rc_url = tk.StringVar(value=self.url_var.get())
        self._lbl(col_right, "🌐 Sunucu URL:", fg=MUTED, font=("Segoe UI", 8)).pack(anchor="w")
        self._entry(col_right, self.rc_url).pack(fill="x", ipady=3)

        self.rc_key = tk.StringVar(value="")
        self._lbl(col_right, "🔑 Yayıncı Anahtarı (Opsiyonel / Uzak Ağ):", fg=MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(3, 0))
        self._entry(col_right, self.rc_key).pack(fill="x", ipady=3)

        row = tk.Frame(col_right, bg=PANEL)
        row.pack(fill="x", pady=4)
        self.rc_box = ttk.Combobox(row, values=["kalestudio_mobile", "kalestudio_live"])
        self.rc_box.set("kalestudio_mobile")
        self.rc_box.pack(side="left", fill="x", expand=True)
        self._rc_btn(row, "🔄 Listele", self._rc_refresh, side="left")
        self._rc_btn(col_right, "🔌 Kontrole & Monitöre Bağlan", self._rc_connect, fill="x", pady=2, ipady=3)
        self.rc_status = self._lbl(col_right, "Bağlı değil", fg=MUTED, wraplength=440)
        self.rc_status.pack(pady=2)

        grid = tk.Frame(col_right, bg=PANEL)
        grid.pack(fill="x")
        for txt, cmd in (("🎤 Mikrofon Aç/Kapat", "toggle_mic"),
                         ("📷 Kamera Çevir", "switch_camera"),
                         ("🔦 Flaş Aç/Kapat", "toggle_torch"),
                         ("🔍 Yakınlaştır (+)", "zoom_in"),
                         ("🔍 Uzaklaştır (-)", "zoom_out")):
            self._rc_btn(grid, txt, lambda c=cmd: self._rc_cmd(c), side="top", fill="x", pady=2)

        self.rc_title = tk.StringVar()
        self._lbl(col_right, "Başlık / Sabit Mesaj / Anket (soru|seçenek1|seçenek2):", fg=MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(4, 1))
        self._entry(col_right, self.rc_title).pack(fill="x", ipady=3)
        self._rc_btn(col_right, "✏️ Yayın Başlığı Değiştir", self._rc_set_title, fill="x", pady=2)
        self._rc_btn(col_right, "📌 Sabit Mesaj", self._rc_pin, fill="x", pady=2)
        self._rc_btn(col_right, "📊 Anket Başlat", self._rc_poll, fill="x", pady=2)
        self._rc_btn(col_right, "⏹️ Mobil Yayını Durdur", self._rc_stop, fill="x", pady=(4, 2), fg=RED)

        self._lbl(col_right, "CANLI SOHBET & HEDİYELER (kullanıcı seçip modere edin):", fg=CYAN, font=("Segoe UI", 8, "bold")).pack(anchor="w", pady=(6, 2))
        self.rc_chat = tk.Listbox(col_right, bg=BG, fg=FG, height=7, selectbackground=CYAN, selectforeground=BG)
        self.rc_chat.pack(fill="both", expand=True)
        mrow = tk.Frame(col_right, bg=PANEL)
        mrow.pack(fill="x", pady=(4, 2))
        self._rc_btn(mrow, "🔇 Sustur", lambda: self._rc_moderate("mute_user"), side="left", fill="x", expand=True)
        self._rc_btn(mrow, "🚫 At", lambda: self._rc_moderate("kick_user"), side="left", fill="x", expand=True, fg=RED)

        self._rc_refresh()
        self.after(100, self._rc_pump)
        self.after(250, self._rc_connect)

    def _rc_btn(self, parent, text, cmd, fg=CYAN, **pk):
        b = tk.Button(parent, text=text, bg="#1E2438", fg=fg, relief="flat",
                      activebackground=CYAN, activeforeground=BG,
                      font=("Segoe UI", 9, "bold"), command=cmd)
        pk.setdefault("padx", 2)
        pk.setdefault("ipady", 3)
        b.pack(**pk)
        return b

    def _rc_send_chat(self):
        txt = self.rc_chat_input.get().strip()
        if txt and getattr(self, "rc", None) and self.rc.connected:
            self.rc.send({"type": "chat", "sender": "Yayıncı 👑", "text": txt})
            self.rc_chat.insert("end", f"Yayıncı 👑: {txt}")
            self.rc_chat.see("end")
            self.rc_chat_input.set("")

    def _rc_start_preview(self, sid):
        if getattr(self, "rc_preview_stop", None):
            self.rc_preview_stop.set()
        self.rc_preview_stop = threading.Event()
        stop_ev = self.rc_preview_stop
        base = RemoteController._ws_base(self.rc_url.get())
        http = ("https://" + base[6:]) if base.startswith("wss://") else ("http://" + base[5:])
        from urllib.parse import quote
        mjpg_url = f"{http}/api/stream/{quote(sid)}/live.mjpg"

        def loop():
            import urllib.request, re
            clen_re = re.compile(rb"Content-Length:\s*(\d+)", re.IGNORECASE)
            while not stop_ev.is_set():
                try:
                    req = urllib.request.Request(mjpg_url, headers={"User-Agent": "KaleStudio"})
                    with urllib.request.urlopen(req, timeout=4) as stream:
                        buf = b""
                        while not stop_ev.is_set():
                            chunk = stream.read(8192)
                            if not chunk:
                                break
                            buf += chunk
                            header_end = buf.find(b"\r\n\r\n")
                            if header_end != -1:
                                header_part = buf[:header_end]
                                m = clen_re.search(header_part)
                                if m:
                                    clen = int(m.group(1))
                                    body_start = header_end + 4
                                    if len(buf) >= body_start + clen:
                                        jpg = buf[body_start:body_start + clen]
                                        buf = buf[body_start + clen:]
                                        try:
                                            img = Image.open(io.BytesIO(jpg)).convert("RGB")
                                            img = img.resize((270, 480), Image.Resampling.BILINEAR)
                                            if self.rc_frame_q.full():
                                                try:
                                                    self.rc_frame_q.get_nowait()
                                                except Exception:
                                                    pass
                                            self.rc_frame_q.put_nowait(img)
                                        except Exception:
                                            pass
                                        continue
                            a = buf.find(b"\xff\xd8")
                            b_idx = buf.find(b"\xff\xd9", a + 2) if a != -1 else -1
                            if a != -1 and b_idx != -1 and b_idx > a:
                                jpg = buf[a:b_idx+2]
                                buf = buf[b_idx+2:]
                                try:
                                    img = Image.open(io.BytesIO(jpg)).convert("RGB")
                                    img = img.resize((270, 480), Image.Resampling.BILINEAR)
                                    if self.rc_frame_q.full():
                                        try:
                                            self.rc_frame_q.get_nowait()
                                        except Exception:
                                            pass
                                    self.rc_frame_q.put_nowait(img)
                                except Exception:
                                    pass
                            elif len(buf) > 1_000_000:
                                buf = buf[-16384:]
                except Exception:
                    time.sleep(1.0)

        t = threading.Thread(target=loop, daemon=True)
        t.start()

    def _rc_refresh(self):
        try:
            ids = RemoteController.fetch_streams(self.rc_url.get())
        except Exception as e:
            self.rc_status.configure(text=f"Liste alınamadı: {e}")
            return
        if ids:
            active_mob = [i for i in ids if "mobile" in i]
            best_id = active_mob[0] if active_mob else (self.rc_box.get() if self.rc_box.get() in ids else ids[0])
            self.rc_box["values"] = ids
            self.rc_box.set(best_id)
            self.rc_status.configure(text=f"✅ {len(ids)} aktif yayın bulundu (Seçilen: {best_id})")
        else:
            self.rc_box["values"] = ["kalestudio_mobile", "kalestudio_live"]
            if self.rc_box.get() not in self.rc_box["values"]:
                self.rc_box.set("kalestudio_mobile")
            self.rc_status.configure(text="Çevrimiçi yayın yok (Beklemede: kalestudio_mobile)")

    def _rc_connect(self):
        sid = self.rc_box.get().strip()
        key_val = self.rc_key.get().strip() if hasattr(self, "rc_key") else ""
        if sid:
            self.rc.connect(self.rc_url.get(), sid, key=key_val)
            self._rc_start_preview(sid)
            self.rc_status.configure(text=f"Bağlanılıyor: {sid}…")

    def _rc_cmd(self, cmd, **extra):
        if not self.rc.command(cmd, **extra):
            self.rc_status.configure(text="Önce 'Kontrole Bağlan'")
            return False
        self.rc_status.configure(text=f"Gönderildi: {cmd}")
        return True

    def _rc_set_title(self):
        t = self.rc_title.get().strip()
        if t:
            self._rc_cmd("set_title", value=t)

    def _rc_pin(self):
        if not self.rc.send({"type": "pin", "sender": "Studio_Kumanda", "text": self.rc_title.get().strip()}):
            self.rc_status.configure(text="Önce 'Kontrole Bağlan'")

    def _rc_poll(self):
        parts = [p.strip() for p in self.rc_title.get().split("|") if p.strip()]
        q, opts = (parts[0], parts[1:]) if len(parts) >= 3 else (
            (parts[0] if parts else "Yayın nasıl gidiyor?"), ["🔥 Evet", "⚡ Hayır"])
        if not self.rc.send({"type": "poll_start", "sender": "Studio_Kumanda", "question": q, "options": opts}):
            self.rc_status.configure(text="Önce 'Kontrole Bağlan'")

    def _rc_stop(self):
        if messagebox.askyesno("Onay", "Mobil yayın durdurulsun mu?", parent=self.rc_win):
            self._rc_cmd("stop_stream")

    def _rc_moderate(self, cmd):
        sel = self.rc_chat.curselection()
        if not sel:
            self.rc_status.configure(text="Sohbetten kullanıcı seçin")
            return
        user = self.rc_chat.get(sel[0]).split(":", 1)[0].strip()
        if cmd == "kick_user" and not messagebox.askyesno("Onay", f"{user} atılsın mı?", parent=self.rc_win):
            return
        self.rc.send({"type": cmd, "sender": "Studio_Kumanda", "username": user, "target": user})
        self.rc_status.configure(text=f"{cmd}: {user}")

    def _rc_pump(self):
        if not (getattr(self, "rc_win", None) and self.rc_win.winfo_exists()):
            return
        try:
            img = self.rc_frame_q.get_nowait()
            photo = ImageTk.PhotoImage(img)
            self.rc_canvas.image = photo
            self.rc_canvas.create_image(0, 0, anchor="nw", image=photo)
        except (queue.Empty, Exception):
            pass

        try:
            while True:
                ev = self.rc_q.get_nowait()
                kind = ev[0]
                if kind == "status":
                    self.rc_status.configure(text=ev[1])
                elif kind == "chat":
                    self.rc_chat.insert("end", f"{ev[1]}: {ev[2]}")
                    self.rc_chat.see("end")
                elif kind == "tip":
                    self.rc_chat.insert("end", f"🎁 [{ev[1]}] {ev[2]} ({ev[3]:.2f} Puan) {ev[4]}")
                    self.rc_chat.see("end")
                elif kind == "viewers":
                    if hasattr(self, "rc_lbl_viewers"):
                        self.rc_lbl_viewers.configure(text=f"👁️ {ev[1]} İzleyici")
                elif kind == "likes":
                    if hasattr(self, "rc_lbl_likes"):
                        self.rc_lbl_likes.configure(text=f"❤️ {ev[1]} Beğeni")
        except queue.Empty:
            pass
        self.after(60, self._rc_pump)

    def _close_remote(self):
        try:
            if getattr(self, "rc_preview_stop", None):
                self.rc_preview_stop.set()
            self.rc.disconnect()
        finally:
            self.rc_win.destroy()

    # ---- canlı ayarlar (yayın sürerken anında uygulanır)
    def _layout_value(self):
        sel = self.layout_box.get()
        return next((v for t, v in LAYOUT_OPTIONS if t == sel), "dual")

    def _cam_value(self):
        sel = self.cam_box.get()
        return next((v for t, v in CAM_OPTIONS if t == sel), 0)

    def _apply_layout(self):
        self.streamer.set_pip_config(layout_mode=self._layout_value())
        self._status(f"Görüntü modu: {self.layout_box.get()}")

    def _apply_win_layout(self):
        self.streamer.set_window_layout(
            win_position=self.win_pos_box.get(),
            win_scale_pct=self.win_scale_var.get(),
            win_scale_pc_pct=self.win_scale_pc_var.get(),
        )
        self._status(
            f"🪟 Yayın penceresi: {self.win_pos_box.get()} • Mobil %{self.win_scale_var.get()} • PC %{self.win_scale_pc_var.get()}"
        )

    def _reset_win_layout(self):
        self.win_pos_box.set("Otomatik (Merkez)")
        self.win_scale_var.set(78)
        self.win_scale_pc_var.set(100)
        self.streamer.set_window_layout(reset=True)
        self._status("↺ Yayın penceresi konumu ve boyutu varsayılana sıfırlandı")

    def _apply_pip(self):
        self.streamer.set_pip_config(
            pip_enabled=self.pip_var.get(),
            cam_index=self._cam_value(),
            pip_position=self.pos_box.get(),
            pip_shape=self.shape_box.get(),
            pip_scale_pct=self.scale_var.get(),
        )
        state = "açık" if self.pip_var.get() else "kapalı"
        self._status(f"PiP kamera {state} • {self.pos_box.get()} • {self.shape_box.get()} • %{self.scale_var.get()}")

    def _quick_pos(self, pos_val):
        self.pos_box.set(pos_val)
        self._apply_pip()

    @staticmethod
    def _canvas_coords(kind: str, event):
        if kind == "mob":
            cx = int(max(0, min(PREV_PORT[0], event.x)) * 720 / PREV_PORT[0])
            cy = int(max(0, min(PREV_PORT[1], event.y)) * 1280 / PREV_PORT[1])
            return cx, cy, 720, 1280
        cx = int(max(0, min(PREV_LAND[0], event.x)) * 1280 / PREV_LAND[0])
        cy = int(max(0, min(PREV_LAND[1], event.y)) * 720 / PREV_LAND[1])
        return cx, cy, 1280, 720

    @staticmethod
    def _point_in_rect(cx: int, cy: int, rect) -> bool:
        rx, ry, rw, rh = rect
        return rx <= cx <= (rx + rw) and ry <= cy <= (ry + rh)

    def _pick_canvas_target(self, kind: str, cx: int, cy: int, force_target=None) -> str:
        if force_target in ("camera", "window"):
            return force_target
        mode = self.drag_target_var.get() if hasattr(self, "drag_target_var") else "auto"
        if mode == "layer":
            hit = self.streamer.scene_graph.hit_test(kind, cx, cy)
            if hit is not None:
                return f"layer:{hit.id}"
            sel = self._selected_layer()
            if sel is not None and not sel.locked:
                return f"layer:{sel.id}"
        if mode in ("camera", "window"):
            return mode
        # Auto mode: top-most unlocked SceneLayer -> PiP camera -> Main Window
        hit = self.streamer.scene_graph.hit_test(kind, cx, cy)
        if hit is not None:
            return f"layer:{hit.id}"
        pip_rect = self.streamer.last_pip_rect_mob if kind == "mob" else self.streamer.last_pip_rect_pc
        if self.streamer.pip_enabled and self.streamer.capture_mode != "camera_only" and self._point_in_rect(cx, cy, pip_rect):
            return "camera"
        return "window"

    def _apply_canvas_drag(self, kind: str, target: str, nx: int, ny: int):
        max_w, max_h = (720, 1280) if kind == "mob" else (1280, 720)
        nx = max(0, min(max_w, int(nx)))
        ny = max(0, min(max_h, int(ny)))
        if target.startswith("layer:"):
            lid = target.split(":", 1)[1]
            xp = round(nx * 100.0 / max_w, 1)
            yp = round(ny * 100.0 / max_h, 1)
            self.streamer.scene_graph.update_layer(lid, x_pct=xp, y_pct=yp)
            self.lyr_x_var.set(int(round(xp)))
            self.lyr_y_var.set(int(round(yp)))
            self._refresh_layers_ui(lid)
            self._schedule_profile_save()
            self._status(f"📚 Katman taşındı: X=%{xp:.0f}, Y=%{yp:.0f}")
        elif target == "camera":
            self.pos_box.set("Serbest (Sürükle)")
            if kind == "mob":
                self.streamer.set_pip_config(custom_mob=(nx, ny))
                self._status(f"🎥 Mobil PiP kamera taşındı: ({nx}, {ny})")
            else:
                self.streamer.set_pip_config(custom_pc=(nx, ny))
                self._status(f"🎥 PC PiP kamera taşındı: ({nx}, {ny})")
            self._schedule_profile_save()
        else:
            self.win_pos_box.set("Serbest (Sürükle)")
            if kind == "mob":
                self.streamer.set_window_layout(custom_mob=(nx, ny))
                self._status(f"🪟 Mobil yayın penceresi taşındı: ({nx}, {ny})")
            else:
                self.streamer.set_window_layout(custom_pc=(nx, ny))
                self._status(f"🪟 PC yayın penceresi taşındı: ({nx}, {ny})")
            self._schedule_profile_save()

    def _canvas_press(self, kind: str, event, force_target=None):
        cx, cy, _, _ = self._canvas_coords(kind, event)
        target = self._pick_canvas_target(kind, cx, cy, force_target)
        if target.startswith("layer:"):
            lid = target.split(":", 1)[1]
            lyr = self.streamer.scene_graph.get_layer(lid)
            rect = (lyr.last_rect_mob if kind == "mob" else lyr.last_rect_pc) if lyr else (0, 0, 0, 0)
        elif target == "camera":
            rect = self.streamer.last_pip_rect_mob if kind == "mob" else self.streamer.last_pip_rect_pc
        else:
            rect = self.streamer.last_win_rect_mob if kind == "mob" else self.streamer.last_win_rect_pc
            if kind == "pc" and self.win_scale_pc_var.get() >= 99 and (
                force_target == "window" or self.drag_target_var.get() == "window"
            ):
                self.win_scale_pc_var.set(82)
                self.streamer.set_window_layout(win_scale_pc_pct=82)
        if self._point_in_rect(cx, cy, rect):
            rcx = rect[0] + rect[2] // 2
            rcy = rect[1] + rect[3] // 2
            ox, oy = cx - rcx, cy - rcy
        else:
            ox, oy = 0, 0
        self._drag_state[kind] = {"target": target, "ox": ox, "oy": oy}
        self._apply_canvas_drag(kind, target, cx - ox, cy - oy)

    def _canvas_drag(self, kind: str, event, force_target=None):
        st = self._drag_state[kind]
        target = force_target or st["target"]
        cx, cy, _, _ = self._canvas_coords(kind, event)
        self._apply_canvas_drag(kind, target, cx - st["ox"], cy - st["oy"])

    def _canvas_wheel(self, kind: str, event):
        cx, cy, _, _ = self._canvas_coords(kind, event)
        target = self._pick_canvas_target(kind, cx, cy)
        if target.startswith("layer:"):
            lid = target.split(":", 1)[1]
            lyr = self.streamer.scene_graph.get_layer(lid)
            if lyr is not None:
                delta = 3 if event.delta > 0 else -3
                ns = max(5.0, min(100.0, lyr.scale_pct + delta))
                self.streamer.scene_graph.update_layer(lid, scale_pct=ns)
                self.lyr_sc_var.set(int(round(ns)))
                self._refresh_layers_ui(lid)
                self._schedule_profile_save()
                self._status(f"📚 Katman boyutu: %{int(round(ns))}")
        elif target == "camera":
            delta = 2 if event.delta > 0 else -2
            new_val = max(12, min(45, self.scale_var.get() + delta))
            self.scale_var.set(new_val)
            self._apply_pip()
            self._schedule_profile_save()
        else:
            delta = 3 if event.delta > 0 else -3
            var = self.win_scale_var if kind == "mob" else self.win_scale_pc_var
            new_val = max(35, min(100, var.get() + delta))
            var.set(new_val)
            self._apply_win_layout()
            self._schedule_profile_save()

    # ---- actions
    def _toggle(self):
        s = self.streamer
        if not self.live:
            self._apply_audio()
            self._apply_filters()
            self._apply_overlays()
            s.capture_screen = self.screen_var.get()
            s.set_window_layout(
                win_position=self.win_pos_box.get(),
                win_scale_pct=self.win_scale_var.get(),
                win_scale_pc_pct=self.win_scale_pc_var.get(),
            )
            s.set_pip_config(
                layout_mode=self._layout_value(),
                pip_enabled=self.pip_var.get(),
                cam_index=self._cam_value(),
                pip_position=self.pos_box.get(),
                pip_shape=self.shape_box.get(),
                pip_scale_pct=self.scale_var.get(),
            )
            s.stop_streaming()
            s.start_streaming(self.url_var.get(), self.id_var.get().strip() or "default",
                              self.title_var.get())
            self.live = True
            self.btn.configure(text="YAYINI DURDUR", bg=RED)
        else:
            s.stop_streaming()
            s.start_preview()
            self.live = False
            self.btn.configure(text="YAYINI BAŞLAT", bg=CYAN)
            self.bitrate_lbl.configure(text="Bitrate: 0 kbps")
            self.uptime_lbl.configure(text="⏱ 00:00:00")

    def _send(self):
        t = self.msg_var.get().strip()
        if not t:
            return
        if self.streamer.send_chat(t):
            self.msg_var.set("")
        else:
            self._status("Mesaj için önce yayını başlatın")

    def _send_pin(self):
        t = self.msg_var.get().strip()
        if self.streamer.send_pin(t):
            self.msg_var.set("")
            self._status("📌 Mesaj yayına sabitlendi" if t else "📌 Sabit mesaj kaldırıldı")
        else:
            self._status("Pin için önce yayını başlatın")

    def _send_poll(self):
        t = self.msg_var.get().strip()
        parts = [p.strip() for p in t.split("|") if p.strip()]
        if len(parts) >= 3:
            q, opts = parts[0], parts[1:]
        elif len(parts) == 1:
            q, opts = parts[0], ["🔥 Evet", "⚡ Hayır"]
        else:
            q, opts = "Yayın nasıl gidiyor?", ["🔥 Efsane", "⚡ Süper", "🚀 Devam"]
        if self.streamer.send_poll(q, opts):
            self.msg_var.set("")
            self._status(f"📊 Canlı anket başlatıldı: {q}")
        else:
            self._status("Anket için önce yayını başlatın")

    def _status(self, t):
        self.status_lbl.configure(text=t)

    def _append(self, name, text, tag="name"):
        self.chat.configure(state="normal")
        self.chat.insert("end", name + ": ", tag)
        self.chat.insert("end", text + "\n", "tip" if tag == "tip" else "")
        self.chat.see("end")
        self.chat.configure(state="disabled")

    def _flash(self, n=0):
        self.tip_banner.configure(bg=GOLD if n % 2 == 0 else PANEL, fg=BG if n % 2 == 0 else GOLD)
        if n < 8:
            self.after(250, self._flash, n + 1)
        else:
            self.after(3000, lambda: self.tip_banner.configure(text="", bg=PANEL))

    # ---- önizleme
    def _draw_preview(self, canvas, img, size, attr, off_text):
        w, h = size
        canvas.delete("all")
        if img is None:
            setattr(self, attr, None)
            canvas.create_text(w // 2, h // 2, fill=MUTED, text=off_text, justify="center")
            return
        if img.size != (w, h):
            img = img.resize((w, h), Image.Resampling.BILINEAR)
        photo = ImageTk.PhotoImage(img)
        setattr(self, attr, photo)
        canvas.create_image(w // 2, h // 2, anchor="center", image=photo)
        if self.streamer.test_pattern_active:
            canvas.create_text(6, h - 6, anchor="sw", fill=GOLD, text="TEST PATTERN")

    # ---- event pump
    def _pump(self):
        preview = None
        audio_lvl = None
        try:
            for _ in range(250):
                kind, d = self.events.get_nowait()
                if kind == "preview":
                    preview = d
                elif kind == "audio_level":
                    audio_lvl = d
                elif kind == "chat":
                    sender, text, is_tip = d
                    self._append(sender, text, "tip" if is_tip else "name")
                elif kind == "tip":
                    sender, gift, emoji, cost, share = d
                    self.total_pts += share
                    self.total_lbl.configure(text=f"Toplam kazanç: {self.total_pts:.3f} Puan")
                    self.tip_banner.configure(text=f"{emoji} {sender} → {gift}! +{share:.3f} Puan")
                    self._flash()
                elif kind == "viewers":
                    self.viewers_lbl.configure(text=f"👁 {d}")
                elif kind == "status":
                    self._status(d)
                elif kind == "stats":
                    self.fps_lbl.configure(text=f"FPS: {d[0]:.1f}")
                    self.bitrate_lbl.configure(text=f"Bitrate: {d[1]:.0f} kbps")
                elif kind == "hotkey":
                    self._handle_hotkey(d)
        except queue.Empty:
            pass

        if audio_lvl is not None:
            try:
                self._draw_vu(self.vu_desk, audio_lvl[0])
                self._draw_vu(self.vu_mic, audio_lvl[1])
            except Exception:
                pass

        if self.live and self.streamer.stream_start_ts:
            dur = int(max(0, time.time() - self.streamer.stream_start_ts))
            mm, ss = divmod(dur, 60)
            hh, mm = divmod(mm, 60)
            self.uptime_lbl.configure(text=f"⏱ {hh:02d}:{mm:02d}:{ss:02d}")

        if self.streamer.recording and self.streamer.record_start_ts:
            rdur = int(max(0, time.time() - self.streamer.record_start_ts))
            rm, rs = divmod(rdur, 60)
            self.rec_btn.configure(text=f"⏹ Durdur ({rm:02d}:{rs:02d})")

        if preview is not None:
            try:
                port, land = preview
                s = self.streamer
                self.port_title.configure(text="MOBİL ÖNİZLEME (9:16)" + (" • ANA" if port is not None else ""))
                self.land_title.configure(text="PC ÖNİZLEME (16:9)" + (
                    " • ANA" if s.layout_mode == "pc_fullscreen" else (" • _pc" if land is not None else "")))
                self._draw_preview(self.canvas, port, PREV_PORT, "_photo_port",
                                   "Mobil 9:16 çıktı\nbu modda kapalı")
                self._draw_preview(self.canvas_pc, land, PREV_LAND, "_photo_land",
                                   "PC 16:9 çıktı bu modda kapalı")
                if not s.pip_enabled:
                    cam_txt, cam_fg = "Kamera: PiP kapalı", MUTED
                elif s.cam_real:
                    cam_txt, cam_fg = f"Kamera: ● gerçek kamera (#{s.cam_index}) yayında", CYAN
                else:
                    cam_txt, cam_fg = "Kamera: ◆ Siber-Avatar (sanal kamera) yayında", GOLD
                self.cam_lbl.configure(text=cam_txt, fg=cam_fg)
                if not self.live:
                    self.fps_lbl.configure(text=f"FPS: {s.fps} (önizleme)")
            except Exception:
                pass
        self.after(40, self._pump)

    def _handle_hotkey(self, act: str):
        if act == "toggle_mic":
            self._toggle_mic_mute()
            self._status(f"🎮 Kısayol: Mikrofon {'SUSTURULDU 🔇' if self.m_muted else 'AÇILDI 🎙️'}")
        elif act == "save_clip":
            self._save_instant_clip()
        elif act == "toggle_privacy":
            nxt = "live" if self.streamer.scene_mode == "privacy" else "privacy"
            self.streamer.set_scene(nxt, force_live=True)
            self._sync_scene_buttons()
            self._status("🔒 Oyun İçi Kısayol: Gizlilik Kalkanı AÇIK" if nxt == "privacy" else "🎮 Gizlilik Kalkanı kapatıldı (Canlı)")
        elif act == "toggle_record":
            self._toggle_record()
        elif act == "studio_transition":
            if self.studio_mode_var.get():
                self._push_transition()
            else:
                nxt = "brb" if self.streamer.scene_mode == "live" else "live"
                self.streamer.set_scene(nxt, force_live=True)
                self._sync_scene_buttons()

    def _schedule_profile_save(self):
        if self._save_prof_after_id is not None:
            try:
                self.after_cancel(self._save_prof_after_id)
            except Exception:
                pass
        self._save_prof_after_id = self.after(450, self._save_studio_profile)

    def _build_profile_dict(self) -> dict:
        s = self.streamer
        return {
            "server_url": self.url_var.get(),
            "stream_id": self.id_var.get(),
            "title": self.title_var.get(),
            "layout_label": self.layout_box.get(),
            "win_position": self.win_pos_box.get(),
            "win_scale_mob": self.win_scale_var.get(),
            "win_scale_pc": self.win_scale_pc_var.get(),
            "win_custom_mob": list(s.win_custom_mob),
            "win_custom_pc": list(s.win_custom_pc),
            "pip_enabled": self.pip_var.get(),
            "cam_label": self.cam_box.get(),
            "pip_position": self.pos_box.get(),
            "pip_shape": self.shape_box.get(),
            "pip_scale": self.scale_var.get(),
            "pip_custom_mob": list(s.pip_custom_mob),
            "pip_custom_pc": list(s.pip_custom_pc),
            "cam_mirror": self.mirror_var.get(),
            "vfx_mode": self.vfx_box.get(),
            "vfx_sim": self.vfx_sim_var.get(),
            "color_preset": self.filter_box.get(),
            "brightness": self.bright_var.get(),
            "contrast": self.contrast_var.get(),
            "fps": self.fps_box.get(),
            "jpeg_quality": self.qual_var.get(),
            "audio_mode": self.audio_var.get(),
            "desk_vol": self.d_vol_var.get(),
            "mic_vol": self.m_vol_var.get(),
            "noise_gate": self.ngate_var.get(),
            "compressor": self.comp_var.get(),
            "ducking": self.duck_var.get(),
            "duck_amt": self.duck_amt_var.get(),
            "ticker_enabled": self.ticker_var.get(),
            "ticker_text": self.ticker_txt_var.get(),
            "goal_enabled": self.goal_var.get(),
            "goal_title": self.goal_title_var.get(),
            "goal_target": self.goal_target_var.get(),
            "osd_chat": self.osd_chat_var.get(),
            "studio_mode": self.studio_mode_var.get(),
            "autonomous_mode": self.auto_gov_var.get(),
            "expert_encoder": self.exp_enc_box.get(),
            "expert_bitrate": self.exp_br_var.get(),
            "transition_label": self.exp_trans_box.get(),
            "simulcast_enabled": self.sim_enable_var.get(),
            "simulcast_targets": list(self._sim_targets),
            "layers": s.scene_graph.export_list(),
        }

    def _save_studio_profile(self, path: str | None = None) -> bool:
        self._save_prof_after_id = None
        return obs_pro_engine.StudioProfileManager.save(self._build_profile_dict(), path or self._profile_path)

    def _load_studio_profile(self, path: str | None = None):
        d = obs_pro_engine.StudioProfileManager.load(path or self._profile_path)
        if not d:
            return
        try:
            if d.get("server_url"):
                self.url_var.set(str(d["server_url"]))
            if d.get("stream_id"):
                self.id_var.set(str(d["stream_id"]))
            if d.get("title"):
                self.title_var.set(str(d["title"]))
            if d.get("layout_label"):
                self.layout_box.set(str(d["layout_label"]))
            if d.get("win_position"):
                self.win_pos_box.set(str(d["win_position"]))
            if "win_scale_mob" in d:
                self.win_scale_var.set(int(d["win_scale_mob"]))
            if "win_scale_pc" in d:
                self.win_scale_pc_var.set(int(d["win_scale_pc"]))
            if isinstance(d.get("win_custom_mob"), list) and len(d["win_custom_mob"]) == 2:
                self.streamer.win_custom_mob = (int(d["win_custom_mob"][0]), int(d["win_custom_mob"][1]))
            if isinstance(d.get("win_custom_pc"), list) and len(d["win_custom_pc"]) == 2:
                self.streamer.win_custom_pc = (int(d["win_custom_pc"][0]), int(d["win_custom_pc"][1]))
            if "pip_enabled" in d:
                self.pip_var.set(bool(d["pip_enabled"]))
            if d.get("cam_label"):
                self.cam_box.set(str(d["cam_label"]))
            if d.get("pip_position"):
                self.pos_box.set(str(d["pip_position"]))
            if d.get("pip_shape"):
                self.shape_box.set(str(d["pip_shape"]))
            if "pip_scale" in d:
                self.scale_var.set(int(d["pip_scale"]))
            if isinstance(d.get("pip_custom_mob"), list) and len(d["pip_custom_mob"]) == 2:
                self.streamer.pip_custom_mob = (int(d["pip_custom_mob"][0]), int(d["pip_custom_mob"][1]))
            if isinstance(d.get("pip_custom_pc"), list) and len(d["pip_custom_pc"]) == 2:
                self.streamer.pip_custom_pc = (int(d["pip_custom_pc"][0]), int(d["pip_custom_pc"][1]))
            if "cam_mirror" in d:
                self.mirror_var.set(bool(d["cam_mirror"]))
            if d.get("vfx_mode"):
                self.vfx_box.set(str(d["vfx_mode"]))
            if "vfx_sim" in d:
                self.vfx_sim_var.set(int(d["vfx_sim"]))
            if d.get("color_preset"):
                self.filter_box.set(str(d["color_preset"]))
            if "brightness" in d:
                self.bright_var.set(float(d["brightness"]))
            if "contrast" in d:
                self.contrast_var.set(float(d["contrast"]))
            if d.get("fps"):
                self.fps_box.set(str(d["fps"]))
            if "jpeg_quality" in d:
                self.qual_var.set(int(d["jpeg_quality"]))
            if d.get("audio_mode"):
                self.audio_var.set(str(d["audio_mode"]))
            if "desk_vol" in d:
                self.d_vol_var.set(int(d["desk_vol"]))
            if "mic_vol" in d:
                self.m_vol_var.set(int(d["mic_vol"]))
            if "noise_gate" in d:
                self.ngate_var.set(bool(d["noise_gate"]))
            if "compressor" in d:
                self.comp_var.set(bool(d["compressor"]))
            if "ducking" in d:
                self.duck_var.set(bool(d["ducking"]))
            if "duck_amt" in d:
                self.duck_amt_var.set(int(d["duck_amt"]))
            if "ticker_enabled" in d:
                self.ticker_var.set(bool(d["ticker_enabled"]))
            if "ticker_text" in d:
                self.ticker_txt_var.set(str(d["ticker_text"]))
            if "goal_enabled" in d:
                self.goal_var.set(bool(d["goal_enabled"]))
            if "goal_title" in d:
                self.goal_title_var.set(str(d["goal_title"]))
            if "goal_target" in d:
                self.goal_target_var.set(str(d["goal_target"]))
            if "osd_chat" in d:
                self.osd_chat_var.set(bool(d["osd_chat"]))
            if "studio_mode" in d:
                self.studio_mode_var.set(bool(d["studio_mode"]))
                self.streamer.transitions.studio_mode = bool(d["studio_mode"])
            if "autonomous_mode" in d:
                self.auto_gov_var.set(bool(d["autonomous_mode"]))
            if d.get("expert_encoder"):
                self.exp_enc_box.set(str(d["expert_encoder"]))
            if d.get("expert_bitrate"):
                self.exp_br_var.set(str(d["expert_bitrate"]))
            if d.get("transition_label"):
                self.exp_trans_box.set(str(d["transition_label"]))
            if isinstance(d.get("layers"), list):
                self.streamer.scene_graph.load_from_list(d["layers"])
                self._refresh_layers_ui()
            if isinstance(d.get("simulcast_targets"), list):
                self._sim_targets = []
                self.sim_lb.delete(0, "end")
                for t in d["simulcast_targets"]:
                    if isinstance(t, dict) and t.get("url"):
                        self._sim_targets.append(t)
                        k = str(t.get("key") or "")
                        masked = (k[:4] + "••••") if len(k) > 4 else ("(anahtarsız)" if not k else "••••")
                        self.sim_lb.insert("end", f"📡 {t.get('name', 'RTMP')}: {t['url']}  [{masked}]")
            if "simulcast_enabled" in d:
                self.sim_enable_var.set(bool(d["simulcast_enabled"]))

            self._apply_layout()
            self._apply_win_layout()
            self._apply_pip()
            self._apply_cam_vfx()
            self._apply_filters()
            self._apply_audio()
            self._apply_dsp()
            self._apply_overlays()
            self._toggle_autonomous_mode()
            self._apply_simulcast()
        except Exception:
            pass

    def _close(self):
        if self.live and not messagebox.askyesno(
            "Yayını Sonlandır?",
            "Canlı yayın şu an aktif. Stüdyoyu kapatıp yayını bitirmek istediğinize emin misiniz?",
            parent=self,
        ):
            return
        try:
            self._save_studio_profile()
            if hasattr(self, "hotkeys") and self.hotkeys is not None:
                self.hotkeys.stop()
            if self._pick_after_id is not None:
                try:
                    self.after_cancel(self._pick_after_id)
                except Exception:
                    pass
            if self._save_prof_after_id is not None:
                try:
                    self.after_cancel(self._save_prof_after_id)
                except Exception:
                    pass
            self.streamer.stop_recording()
            self.streamer.stop_streaming()
            self.streamer.scene_graph.close_all()
        finally:
            self.destroy()
