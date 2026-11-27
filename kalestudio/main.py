# SPDX-License-Identifier: MIT
"""KaleStudio — Sovereign Zero-Weakness Broadcast Studio Entry Point."""
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import obs_pro_engine

    obs_pro_engine.enable_per_monitor_dpi_v2()
    import kalenet_bridge  # noqa: F401
    from streamer import _bind_input_desktop

    _bind_input_desktop()
    from gui import StudioApp

    if __name__ == "__main__":
        StudioApp().mainloop()
except Exception as e:
    tb = traceback.format_exc()
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "KaleStudio Başlatma Hatası",
            f"Uygulama başlatılırken beklenmeyen bir hata oluştu:\n\n{e}\n\nDetay:\n{tb[:1000]}",
        )
    except Exception:
        pass
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "crash.log"), "w", encoding="utf-8") as f:
            f.write(tb)
    except Exception:
        pass
    sys.exit(1)
