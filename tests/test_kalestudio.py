# SPDX-License-Identifier: MIT
"""9-Gate Automated Verification & Zero-Leak Privacy Hygiene Suite for KaleStudio."""

import io
import math
import os
import pathlib
import re
import shutil
import sys
import tempfile
import time

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

ROOT = pathlib.Path(__file__).resolve().parent.parent
PKG = ROOT / "kalestudio"
sys.path.insert(0, str(PKG))
sys.path.insert(0, str(ROOT))

import av
import numpy as np
from PIL import Image, ImageChops

import kalenet_bridge
import obs_pro_engine
from streamer import DesktopStreamer


def test_gate0_zero_ip_zero_nano_zero_personal_leaks():
    """Gate 0: Verifies NO personal IPs, NO Nano/XNO references, and NO personal identifiers exist anywhere."""
    ip_re = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
    forbidden_re = re.compile(
        r"(?i)(?:\bnano\b|nanolive|\bxno\b|mekserina|karaosman|serit|workers\.dev|r2\.dev|drive'ım|c:\\users)"
    )

    scanned = 0
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT).as_posix()
        if any(rel.startswith(p) for p in (".git/", "build/", "dist/", "__pycache__/", ".pytest_cache/")):
            continue
        if path.suffix.lower() in (".pyc", ".exe", ".mp4", ".avi", ".flv"):
            continue
        if rel == "tests/test_kalestudio.py":
            continue
        txt = path.read_text(encoding="utf-8", errors="ignore")
        ips = ip_re.findall(txt)
        # Allow only MQTT spec version "3.1.1" if matched? Note: 3.1.1 has 3 groups, IPv4 has 4 groups!
        assert not ips, f"IPv4 address leak in {rel}: {ips}"
        leaks = forbidden_re.findall(txt)
        assert not leaks, f"Forbidden identifier/brand leak in {rel}: {leaks}"
        scanned += 1
    assert scanned >= 10


def test_gate1_kale_network_crypto_and_e2ee():
    """Gate 1: KaleNet BIP-340 Schnorr signing & KNB1 binary E2EE media framing work intact."""
    import json

    sk, pk = kalenet_bridge.derive_blind_session_keypair("unit_test_seed")
    assert len(pk) == 64
    ev_id, wire, _ = kalenet_bridge.build_publish_frame(sk, "kalestudio_live", {"type": "chat", "text": "selam"})
    relay_delivery = json.dumps(["EVENT", "sub_test", json.loads(wire)[1]])
    unwrapped = kalenet_bridge.unwrap_event_content(relay_delivery, set(), stream_id="kalestudio_live")
    assert unwrapped is not None and unwrapped["text"] == "selam"

    pkt = kalenet_bridge.build_binary_media_packet(sk, "kalestudio_live", b"FAKEJPEG", seq=7, aud_bytes=b"\x11\x22")
    dec = kalenet_bridge.unwrap_binary_media_packet(pkt, "kalestudio_live")
    assert dec is not None and dec["vid_bytes"] == b"FAKEJPEG" and dec["aud_bytes"] == b"\x11\x22"


def test_gate2_to_8_broadcast_recording_dsp_vfx_and_studio():
    """Gates 2–8: GPU encoder, Audio DSP, Chroma/Tracking Blur, Blackout fMP4, Live-Audio RTMP, Studio Mode & Profile."""
    info = obs_pro_engine.SmartEncoderProbe.detect()
    assert info["best_encoder"] in ("h264_nvenc", "h264_qsv", "h264_amf", "libx264")

    # Audio DSP
    dsp = obs_pro_engine.StudioAudioDSP()
    hum = np.full(1024, 0.003, dtype=np.float32)
    for _ in range(6):
        gated = dsp.process_mic(hum)
    assert float(np.max(np.abs(gated))) < 0.001

    # Camera VFX (Chroma Key + Person-Tracking Blur)
    vfx = obs_pro_engine.CameraVfxProcessor()
    vfx.configure(mode="Yeşil Perde (Chroma Key)", similarity=0.40)
    green = Image.new("RGB", (160, 120), (10, 235, 20))
    keyed = vfx.process_pil(green)
    assert keyed.mode == "RGBA" and keyed.getpixel((4, 4))[3] == 0

    vfx.configure(mode="Arka Plan Bulanıklaştır", blur_strength=15)
    arr_l = np.full((240, 320, 3), (25, 40, 80), dtype=np.uint8)
    arr_l[60:140, 20:70] = [215, 162, 132]
    for _ in range(6):
        vfx.process_pil(Image.fromarray(arr_l))
    assert vfx._subj_cx < 0.40

    td = tempfile.mkdtemp(prefix="ks_ci_")
    try:
        s = DesktopStreamer(fps=20, layout_mode="dual", pip_enabled=True, cam_index=-1)
        tone = (
            np.sin(np.linspace(0, 2 * math.pi * 440 * 1.2, int(44100 * 1.2), dtype=np.float32)) * 16000
        ).astype("<i2").tobytes()

        # Blackout-safe single-container fMP4 with live audio
        rec_path = s.start_recording(out_dir=td)
        s._ingest_pcm16_44k(tone)
        for _ in range(25):
            s._encode()
            time.sleep(0.04)
        time.sleep(0.25)
        snap_mp4 = os.path.join(td, "mid_crash.mp4")
        shutil.copyfile(rec_path, snap_mp4)
        with av.open(snap_mp4) as mc:
            codecs = [st.codec_context.name for st in mc.streams]
            assert "h264" in codecs and "aac" in codecs
        s.stop_recording()

        # Live-audio RTMP FLV Simulcast
        flv_path = os.path.join(td, "rtmp_test.flv")
        s.simulcast.set_targets(True, [{"name": "TestFLV", "url": flv_path, "key": ""}])
        assert s.simulcast.start((1280, 720), 20)
        s._ingest_pcm16_44k(tone)
        for _ in range(12):
            s._encode()
            time.sleep(0.03)
        time.sleep(0.2)
        s.simulcast.stop()
        with av.open(flv_path) as fc:
            peak = max((float(np.max(np.abs(fr.to_ndarray()))) for fr in fc.decode(audio=0)), default=0.0)
            assert peak > 0.08

        # Dual-buffer Studio Mode (Preview != Program)
        prev_box = {}
        s.on_preview = lambda p, l: prev_box.update(p=p, l=l)
        s.transitions.studio_mode = True
        s.set_scene("live", force_live=True)
        s.set_scene("privacy")
        s._last_preview_ts = 0.0
        main_jpg, _, _, _ = s._encode()
        live_im = Image.open(io.BytesIO(main_jpg)).resize((288, 512))
        assert ImageChops.difference(live_im, prev_box["p"]).getbbox() is not None

        clip = s.save_instant_clip(out_dir=td)
        assert clip and os.path.isfile(clip)
        s.wgc_engine.stop()
        s.scene_graph.close_all()
    finally:
        shutil.rmtree(td, ignore_errors=True)


def test_gate9_direct3d11_wgc_and_black_border_guard():
    """Gate 9: Verifies Direct3D11 WGC capture, interior black-frame rejection, and Auto-Game mode."""
    from streamer import list_capturable_windows

    # 1. Fake 1-pixel white border around 100% black client area MUST be rejected!
    fake_dx = Image.new("RGB", (640, 480), (0, 0, 0))
    for x in range(640):
        fake_dx.putpixel((x, 0), (255, 255, 255))
    assert not DesktopStreamer._has_real_interior_pixels(fake_dx)

    real_im = Image.new("RGB", (640, 480), (0, 0, 0))
    for x in range(200, 260):
        for y in range(200, 260):
            real_im.putpixel((x, y), (40, 120, 220))
    assert DesktopStreamer._has_real_interior_pixels(real_im)

    # 2. Live Direct3D11 WGC Monitor + Window + Auto-Game verification on Windows
    s = DesktopStreamer(fps=20, cam_index=-1)
    try:
        mon_frame = s._grab_screen()
        assert mon_frame is not None and mon_frame.size[0] >= 320
        wins = list_capturable_windows()
        if wins:
            win_frame = s._grab_window(wins[0]["hwnd"])
            assert win_frame is not None and win_frame.size[0] >= 80
        s.set_capture_source(capture_mode="game_auto")
        auto_frame = s._acquire_source_frame()
        assert auto_frame is not None and auto_frame.size[0] >= 320
    finally:
        s.wgc_engine.stop()
        s._close_sct()
        s._close_win_gdi()

