# Contributing to KaleStudio

Thank you for testing and contributing to **KaleStudio**!

## Engineering Guardrails
1. **Windows GDI & Kernel Pool (`Gpbm`) Safety:**
   - Never use `PIL.ImageGrab.grab()` (leaks Win32 GDI handles on locked/UAC desktops).
   - Keep a single persistent `mss` instance with a `>= 5.0s` circuit-breaker backoff on grab errors.
   - Always set `os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")` prior to importing `numpy` or `cv2`.
2. **Zero External Bloat & Crash-Safe Containers:**
   - Recording and replay clips must output fragmented MP4 (`frag_keyframe+empty_moov+default_base_moof`, `flush_packets=1`) with live muxed audio so power loss never corrupts recordings.
3. **Privacy Hygiene:**
   - Never commit hardcoded IP addresses, stream keys, or personal paths. Run `pytest` before opening a Pull Request—the automated hygiene audit enforces zero IP/secret leaks.
