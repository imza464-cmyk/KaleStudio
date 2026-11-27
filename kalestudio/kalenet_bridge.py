# SPDX-License-Identifier: MIT
# KaleStudio — KaleNet Zero-Server Nostr BIP-340 Multi-Relay Interaction Bridge (Pure Python Stdlib)

from __future__ import annotations

import array
import base64
import collections
import hashlib
import hmac
import json
import os
import re
import struct
import threading
import time
import uuid

PUBLIC_RELAYS = (
    "wss://nostr.oxtr.dev",
    "wss://relay.snort.social",
    "wss://nostr.mom",
    "wss://offchain.pub",
    "wss://relay.primal.net",
    "wss://nos.lol",
)

PUBLIC_GAME_BROKERS = (
    "wss://broker.hivemq.com:8884/mqtt",
    "wss://test.mosquitto.org:8081/mqtt",
    "wss://broker.emqx.io:8084/mqtt",
)

DIRECTORY_TAG = "kalenet_directory_v1"

# secp256k1 domain parameters
_P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_GX = 0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798
_GY = 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8


def _point_add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2:
        if y1 != y2:
            return None
        lam = (3 * x1 * x1 * pow(2 * y1, _P - 2, _P)) % _P
    else:
        lam = ((y2 - y1) * pow((x2 - x1) % _P, _P - 2, _P)) % _P
    x3 = (lam * lam - x1 - x2) % _P
    y3 = (lam * (x1 - x3) - y1) % _P
    return (x3, y3)


def _point_mul(point, scalar: int):
    result = None
    addend = point
    k = scalar
    while k:
        if k & 1:
            result = _point_add(result, addend)
        addend = _point_add(addend, addend)
        k >>= 1
    return result


def _build_nibble_table(point):
    table = []
    base = point
    for _ in range(64):
        row = [None] * 16
        acc = None
        for v in range(1, 16):
            acc = _point_add(acc, base)
            row[v] = acc
        table.append(row)
        for _ in range(4):
            base = _point_add(base, base)
    return table


def _mul_table(table, scalar: int):
    k = scalar % _N
    res = None
    idx = 0
    while k and idx < 64:
        nib = k & 0xF
        if nib:
            res = _point_add(res, table[idx][nib])
        k >>= 4
        idx += 1
    return res


_G_NIBBLE_TABLE = _build_nibble_table((_GX, _GY))
_CRYPTO_CACHE_LOCK = threading.Lock()
_KEYPAIR_CACHE: dict[bytes, tuple[int, bytes]] = {}
_PUBKEY_NEG_TABLE_CACHE: collections.OrderedDict[bytes, list] = collections.OrderedDict()


def _mul_g(scalar: int):
    return _mul_table(_G_NIBBLE_TABLE, scalar)


def _get_neg_pubkey_table(pk_bytes: bytes, pt: tuple[int, int]):
    with _CRYPTO_CACHE_LOCK:
        cached = _PUBKEY_NEG_TABLE_CACHE.get(pk_bytes)
        if cached is not None:
            _PUBKEY_NEG_TABLE_CACHE.move_to_end(pk_bytes)
            return cached
    neg_pt = (pt[0], (_P - pt[1]) % _P)
    table = _build_nibble_table(neg_pt)
    with _CRYPTO_CACHE_LOCK:
        if len(_PUBKEY_NEG_TABLE_CACHE) >= 6:
            _PUBKEY_NEG_TABLE_CACHE.popitem(last=False)
        _PUBKEY_NEG_TABLE_CACHE[pk_bytes] = table
    return table


def _tagged_hash(tag: str, msg: bytes) -> bytes:
    tag_hash = hashlib.sha256(tag.encode("utf-8")).digest()
    return hashlib.sha256(tag_hash + tag_hash + msg).digest()


def _derive_adjusted_keypair(seckey32: bytes) -> tuple[int, bytes]:
    with _CRYPTO_CACHE_LOCK:
        cached = _KEYPAIR_CACHE.get(seckey32)
        if cached is not None:
            return cached
    d0 = int.from_bytes(seckey32, "big") % _N
    if d0 == 0:
        d0 = 1
    pt = _mul_g(d0)
    d = d0 if (pt[1] % 2 == 0) else (_N - d0)
    res = (d, pt[0].to_bytes(32, "big"))
    with _CRYPTO_CACHE_LOCK:
        if len(_KEYPAIR_CACHE) >= 64:
            _KEYPAIR_CACHE.clear()
        _KEYPAIR_CACHE[seckey32] = res
    return res


def _schnorr_sign_with_adjusted(msg32: bytes, d: int, pk_bytes: bytes) -> bytes:
    aux_hash = _tagged_hash("BIP0340/aux", b"\x00" * 32)
    d_bytes = d.to_bytes(32, "big")
    t = bytes(a ^ b for a, b in zip(d_bytes, aux_hash))
    rand = _tagged_hash("BIP0340/nonce", t + pk_bytes + msg32)
    k0 = int.from_bytes(rand, "big") % _N
    if k0 == 0:
        k0 = 1
    r_pt = _mul_g(k0)
    k = k0 if (r_pt[1] % 2 == 0) else (_N - k0)
    rx = r_pt[0].to_bytes(32, "big")
    e = int.from_bytes(_tagged_hash("BIP0340/challenge", rx + pk_bytes + msg32), "big") % _N
    s = (k + e * d) % _N
    return rx + s.to_bytes(32, "big")


def derive_broadcaster_seckey(secret_str: str) -> tuple[bytes, str]:
    """Derive deterministic 32-byte secp256k1 private key and BIP-340 x-only hex pubkey."""
    seckey32 = hmac.new(b"kalenet_broadcaster_nostr_v1", str(secret_str).encode("utf-8"), hashlib.sha256).digest()
    _, pk_bytes = _derive_adjusted_keypair(seckey32)
    return seckey32, pk_bytes.hex()


def derive_blind_session_keypair(secret_str: str = "") -> tuple[bytes, str]:
    """Derive an unlinkable one-time BIP-340 session keypair (no device/account tracking across streams)."""
    entropy = os.urandom(32) + str(secret_str or "").encode("utf-8")
    seckey32 = hmac.new(b"kalenet_blind_session_v2", entropy, hashlib.sha256).digest()
    _, pk_bytes = _derive_adjusted_keypair(seckey32)
    return seckey32, pk_bytes.hex()


def _lift_x(x_int: int) -> tuple[int, int] | None:
    if x_int <= 0 or x_int >= _P:
        return None
    c = (pow(x_int, 3, _P) + 7) % _P
    y = pow(c, (_P + 1) // 4, _P)
    if (y * y) % _P != c:
        return None
    return (x_int, y if (y % 2 == 0) else (_P - y))


def verify_nostr_event(event_obj: dict) -> bool:
    """Verify NIP-01 canonical SHA-256 id and BIP-340 Schnorr signature."""
    if not isinstance(event_obj, dict):
        return False
    try:
        ev_id_hex = str(event_obj.get("id") or "").lower()
        pk_hex = str(event_obj.get("pubkey") or "").lower()
        sig_hex = str(event_obj.get("sig") or "").lower()
        if len(ev_id_hex) != 64 or len(pk_hex) != 64 or len(sig_hex) != 128:
            return False
        created_at = int(event_obj.get("created_at"))
        kind = int(event_obj.get("kind"))
        tags = event_obj.get("tags")
        content = event_obj.get("content")
        if not isinstance(tags, list) or not isinstance(content, str):
            return False

        canonical = json.dumps(
            [0, pk_hex, created_at, kind, tags, content],
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        msg32 = hashlib.sha256(canonical).digest()
        if msg32.hex() != ev_id_hex:
            return False

        pk_bytes = bytes.fromhex(pk_hex)
        sig_bytes = bytes.fromhex(sig_hex)
        P = _lift_x(int.from_bytes(pk_bytes, "big"))
        if P is None:
            return False
        r = int.from_bytes(sig_bytes[:32], "big")
        s = int.from_bytes(sig_bytes[32:], "big")
        if r >= _P or s >= _N:
            return False

        e = int.from_bytes(_tagged_hash("BIP0340/challenge", sig_bytes[:32] + pk_bytes + msg32), "big") % _N
        sg = _mul_g(s)
        neg_table = _get_neg_pubkey_table(pk_bytes, P)
        neg_ep = _mul_table(neg_table, e)
        R = _point_add(sg, neg_ep)
        return R is not None and (R[1] % 2 == 0) and R[0] == r
    except Exception:
        return False


def _room_key_slug(stream_id: str) -> str:
    base = re.sub(r"_pc$", "", (stream_id or "").strip().lower())
    cleaned = re.sub(r"[^a-z0-9_-]", "_", base)
    return cleaned or "default"


def _derive_room_keys(stream_id: str) -> tuple[bytes, bytes]:
    slug_bytes = _room_key_slug(stream_id).encode("utf-8")
    enc_key = hmac.new(b"kalenet_e2ee_enc_v1", slug_bytes, hashlib.sha256).digest()
    mac_key = hmac.new(b"kalenet_e2ee_mac_v1", slug_bytes, hashlib.sha256).digest()
    return enc_key, mac_key


def _xor_keystream(data: bytes, enc_key: bytes, nonce16: bytes) -> bytes:
    n = len(data)
    if n == 0:
        return b""
    blocks_needed = (n + 31) // 32
    keystream = b"".join(
        hashlib.sha256(enc_key + nonce16 + struct.pack(">I", i)).digest()
        for i in range(blocks_needed)
    )[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(keystream, "big")).to_bytes(n, "big")


def seal_room_payload(stream_id: str, plaintext_json: str) -> str:
    """Encrypt JSON payload into authenticated nl1: E2EE envelope."""
    enc_key, mac_key = _derive_room_keys(stream_id)
    nonce16 = os.urandom(16)
    pt_bytes = plaintext_json.encode("utf-8")
    ct = _xor_keystream(pt_bytes, enc_key, nonce16)
    tag16 = hmac.new(mac_key, b"NL1" + nonce16 + ct, hashlib.sha256).digest()[:16]
    return "nl1:" + base64.b64encode(nonce16 + tag16 + ct).decode("ascii")


def open_room_payload(stream_id: str, content_str: str) -> str | None:
    """Decrypt nl1: E2EE envelope (or accept legacy plaintext JSON if prefix is '{')."""
    if not isinstance(content_str, str):
        return None
    s = content_str.strip()
    if s.startswith("nl1:"):
        try:
            raw = base64.b64decode(s[4:], validate=True)
            if len(raw) < 32:
                return None
            nonce16 = raw[:16]
            tag16 = raw[16:32]
            ct = raw[32:]
            enc_key, mac_key = _derive_room_keys(stream_id)
            expected_tag = hmac.new(mac_key, b"NL1" + nonce16 + ct, hashlib.sha256).digest()[:16]
            if not hmac.compare_digest(expected_tag, tag16):
                return None
            pt = _xor_keystream(ct, enc_key, nonce16)
            return pt.decode("utf-8")
        except Exception:
            return None
    if s.startswith("{"):
        return s
    return None


def sign_control_auth(broadcaster_key: str, stream_id: str, msg_type: str, extra: str, ts_ms: int) -> str:
    msg = f"nl_auth_v1|{stream_id}|{msg_type}|{extra}|{int(ts_ms)}".encode("utf-8")
    return hmac.new(str(broadcaster_key).encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_control_auth(broadcaster_key: str, stream_id: str, msg_type: str, extra: str, ts_ms: int, auth_sig: str) -> bool:
    if not broadcaster_key or not auth_sig:
        return False
    expected = sign_control_auth(broadcaster_key, stream_id, msg_type, extra, ts_ms)
    return hmac.compare_digest(expected, str(auth_sig).strip().lower())


def room_tag_for(stream_id: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]", "_", (stream_id or "").strip().lower())
    return f"kalenet_room_{cleaned or 'default'}"


def build_subscribe_frame(sub_id: str, stream_id: str, limit: int = 25) -> str:
    return json.dumps(
        ["REQ", sub_id, {"kinds": [1], "#t": [room_tag_for(stream_id)], "limit": int(limit)}],
        separators=(",", ":"),
        ensure_ascii=False,
    )


def build_multi_subscribe_frame(sub_id: str, stream_ids, limit: int = 25) -> str:
    tags = [room_tag_for(sid) for sid in stream_ids]
    return json.dumps(
        ["REQ", sub_id, {"kinds": [1], "#t": tags, "limit": int(limit)}],
        separators=(",", ":"),
        ensure_ascii=False,
    )


def sign_nostr_event(
    seckey32: bytes,
    kind: int,
    tags: list,
    content: str,
    created_at: int | None = None,
) -> tuple[str, str]:
    ts = int(time.time()) if created_at is None else int(created_at)
    d, pk_bytes = _derive_adjusted_keypair(seckey32)
    pk_hex = pk_bytes.hex()

    canonical = json.dumps(
        [0, pk_hex, ts, int(kind), tags, content],
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    ev_id_bytes = hashlib.sha256(canonical).digest()
    ev_id_hex = ev_id_bytes.hex()
    sig_hex = _schnorr_sign_with_adjusted(ev_id_bytes, d, pk_bytes).hex()

    event = {
        "id": ev_id_hex,
        "pubkey": pk_hex,
        "created_at": ts,
        "kind": int(kind),
        "tags": tags,
        "content": content,
        "sig": sig_hex,
    }
    wire = json.dumps(["EVENT", event], separators=(",", ":"), ensure_ascii=False)
    return ev_id_hex, wire


def build_publish_frame(
    seckey32: bytes,
    stream_id: str,
    payload_dict: dict,
    default_sender: str = "Yayıncı",
) -> tuple[str, str, str]:
    payload = dict(payload_dict or {})
    if not str(payload.get("sender") or "").strip():
        payload["sender"] = default_sender
    if not str(payload.get("id") or "").strip():
        payload["id"] = str(uuid.uuid4())
    raw_payload = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    sealed_content = seal_room_payload(stream_id, raw_payload)
    tags = [["t", room_tag_for(stream_id)]]
    event_id, wire_json = sign_nostr_event(seckey32, 1, tags, sealed_content)
    return event_id, wire_json, raw_payload


def video_room_tag_for(stream_id: str) -> str:
    """Video frame room tag (strips _pc suffix so PC and mobile viewers share one serverless feed)."""
    return f"kalenet_video_{_room_key_slug(stream_id)}"


def _build_ulaw_tables():
    enc_lut = bytearray(65536)
    dec_lut = [0] * 256
    for idx in range(65536):
        s = idx - 65536 if idx >= 32768 else idx
        sign = 0x80 if s < 0 else 0
        pcm = min(32635, -s if s < 0 else s) + 0x84
        exp = 7
        mask = 0x4000
        while (pcm & mask) == 0 and exp > 0:
            exp -= 1
            mask >>= 1
        mantissa = (pcm >> (exp + 3)) & 0x0F
        enc_lut[idx] = (~(sign | (exp << 4) | mantissa)) & 0xFF
    for u in range(256):
        inv = (~u) & 0xFF
        sign = -1 if (inv & 0x80) else 1
        exp = (inv >> 4) & 0x07
        mantissa = inv & 0x0F
        sample = (((mantissa << 3) + 0x84) << exp) - 0x84
        dec_lut[u] = max(-32768, min(32767, sign * sample))
    return bytes(enc_lut), dec_lut


_PCM16_TO_ULAW_LUT, _ULAW_TO_PCM16 = _build_ulaw_tables()


def pcm16_44k_to_ulaw_11k(pcm_bytes: bytes) -> bytes:
    """Downsample 44.1 kHz int16 LE mono PCM by 4x (11.025 kHz) and encode as ITU-T G.711 u-law."""
    n_samples = len(pcm_bytes) // 2
    if n_samples < 4:
        return b""
    samples = array.array("h")
    usable = (n_samples // 4) * 4
    samples.frombytes(pcm_bytes[: usable * 2])
    if sys_is_big := (array.array("h", b"\x01\x00")[0] != 1):
        samples.byteswap()
    lut = _PCM16_TO_ULAW_LUT
    out = bytearray(usable // 4)
    j = 0
    for i in range(0, usable, 4):
        avg = (samples[i] + samples[i + 1] + samples[i + 2] + samples[i + 3]) >> 2
        out[j] = lut[avg & 0xFFFF]
        j += 1
    return bytes(out)


def ulaw_11k_to_pcm16_44k(ulaw_bytes: bytes) -> bytes:
    """Decode 11.025 kHz u-law and linearly interpolate 4x back to 44.1 kHz int16 LE mono PCM."""
    n = len(ulaw_bytes)
    if n == 0:
        return b""
    dec = _ULAW_TO_PCM16
    out = array.array("h", [0]) * (n * 4)
    prev = dec[ulaw_bytes[0]]
    for i in range(n):
        nxt = dec[ulaw_bytes[i + 1]] if (i + 1 < n) else prev
        s = dec[ulaw_bytes[i]]
        base = i * 4
        out[base] = s
        out[base + 1] = (3 * s + nxt) >> 2
        out[base + 2] = (s + nxt) >> 1
        out[base + 3] = (s + 3 * nxt) >> 2
        prev = s
    if array.array("h", b"\x01\x00")[0] != 1:
        out.byteswap()
    return out.tobytes()


def build_video_subscribe_frame(sub_id: str, stream_id: str, limit: int = 2) -> str:
    since_sec = max(0, int(time.time()) - 10)
    return json.dumps(
        [
            "REQ",
            sub_id,
            {"kinds": [1, 20001], "#t": [video_room_tag_for(stream_id)], "since": since_sec, "limit": int(limit)},
        ],
        separators=(",", ":"),
        ensure_ascii=False,
    )


def build_video_frame_event(
    seckey32: bytes,
    stream_id: str,
    jpeg_bytes: bytes,
    seq: int = 0,
    lan_ws: str = "",
    frame_meta: dict | None = None,
) -> tuple[str, str]:
    fmt = "webp" if jpeg_bytes[:4] == b"RIFF" else "jpeg"
    b64_str = base64.b64encode(jpeg_bytes).decode("ascii")
    payload = {
        "type": "video_frame",
        "sid": str(stream_id),
        "seq": int(seq),
        "ts": int(time.time() * 1000),
        "fmt": fmt,
        "b64": b64_str,
    }
    if frame_meta:
        for k in ("m", "kseq", "dx", "dy", "dw", "dh", "fw", "fh", "aud", "asr"):
            if k in frame_meta and frame_meta[k] is not None:
                payload[k] = frame_meta[k]
    raw_payload = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    sealed_content = seal_room_payload(stream_id, raw_payload)
    kind = 20001
    tags = [["t", video_room_tag_for(stream_id)]]
    return sign_nostr_event(seckey32, kind, tags, sealed_content)


def build_directory_subscribe_frame(sub_id: str, limit: int = 20) -> str:
    return json.dumps(
        ["REQ", sub_id, {"kinds": [1], "#t": [DIRECTORY_TAG], "limit": int(limit)}],
        separators=(",", ":"),
        ensure_ascii=False,
    )


def build_directory_announce_event(
    seckey32: bytes,
    stream_id: str,
    title: str,
    broadcaster: str,
    lan_ws: str = "",
) -> tuple[str, str]:
    _, pk_bytes = _derive_adjusted_keypair(seckey32)
    payload = {
        "type": "stream_announce",
        "stream_id": str(stream_id),
        "title": str(title or "KaleStudio Yayını")[:120],
        "broadcaster": str(broadcaster or "Yayıncı")[:64],
        "broadcaster_pubkey": pk_bytes.hex(),
        "ts": int(time.time() * 1000),
    }
    raw_payload = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    sealed_content = seal_room_payload("directory", raw_payload)
    tags = [["t", DIRECTORY_TAG]]
    return sign_nostr_event(seckey32, 1, tags, sealed_content)


def _mark_seen(seen_ids, key: str, max_items: int = 500) -> bool:
    if key in seen_ids:
        return False
    if isinstance(seen_ids, collections.OrderedDict):
        seen_ids[key] = True
        while len(seen_ids) > max_items:
            seen_ids.popitem(last=False)
    else:
        if len(seen_ids) >= max_items:
            try:
                seen_ids.pop()
            except KeyError:
                pass
        seen_ids.add(key)
    return True


def _infer_stream_id_from_tags(t_tags: list[str]) -> str | None:
    for t in t_tags:
        if t == DIRECTORY_TAG:
            return "directory"
        if t.startswith("kalenet_room_"):
            return t[len("kalenet_room_"):]
        if t.startswith("kalenet_video_"):
            return t[len("kalenet_video_"):]
    return None


def unwrap_event_with_tags(
    raw_frame: str,
    seen_event_ids,
    stream_id: str | None = None,
) -> tuple[dict, list[str]] | None:
    try:
        arr = json.loads(raw_frame)
    except Exception:
        return None
    if not isinstance(arr, list) or len(arr) < 3 or arr[0] != "EVENT":
        return None
    event_obj = arr[2]
    if not isinstance(event_obj, dict):
        return None
    event_id = str(event_obj.get("id") or "").strip().lower()
    if len(event_id) != 64:
        return None
    if seen_event_ids is not None and event_id in seen_event_ids:
        return None
    if not verify_nostr_event(event_obj):
        return None
    if seen_event_ids is not None and not _mark_seen(seen_event_ids, event_id, max_items=500):
        return None
    content = event_obj.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    t_tags = [
        str(tag[1])
        for tag in (event_obj.get("tags") or [])
        if isinstance(tag, list) and len(tag) >= 2 and tag[0] == "t"
    ]
    dec_stream = stream_id if stream_id is not None else _infer_stream_id_from_tags(t_tags)
    decrypted = open_room_payload(dec_stream or "default", content) if dec_stream else (content if content.strip().startswith("{") else None)
    if not decrypted:
        return None
    try:
        parsed = json.loads(decrypted)
    except Exception:
        return None
    if not isinstance(parsed, dict):
        return None
    parsed["_nostr_pubkey"] = str(event_obj.get("pubkey") or "").lower()
    return parsed, t_tags


def unwrap_event_content(
    raw_frame: str,
    seen_event_ids,
    stream_id: str | None = None,
) -> dict | None:
    res = unwrap_event_with_tags(raw_frame, seen_event_ids, stream_id=stream_id)
    return res[0] if res is not None else None


# ---------------------------------------------------------------------------
# KaleNet Binary E2EE (NLB1/NLM1) & MQTT v3.1.1 over WSS Game/Realtime Brokers
# ---------------------------------------------------------------------------

def mqtt_media_topic_for(stream_id: str) -> str:
    """Canonical MQTT topic shared between PC/mobile broadcasters and viewers."""
    return f"kalenet/v1/{video_room_tag_for(stream_id)}"


def seal_binary_payload(stream_id: str, plaintext_bytes: bytes) -> bytes:
    """Encrypt raw binary media frame into authenticated NLB1 envelope (0% Base64 bloat)."""
    enc_key, mac_key = _derive_room_keys(stream_id)
    nonce16 = os.urandom(16)
    ct = _xor_keystream(plaintext_bytes, enc_key, nonce16)
    tag16 = hmac.new(mac_key, b"NLB1" + nonce16 + ct, hashlib.sha256).digest()[:16]
    return b"NLB1" + nonce16 + tag16 + ct


def open_binary_payload(stream_id: str, raw_bytes: bytes) -> bytes | None:
    """Verify HMAC-SHA256 tag and decrypt NLB1 binary E2EE envelope."""
    if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        return None
    buf = bytes(raw_bytes)
    if len(buf) < 36 or buf[:4] != b"NLB1":
        return None
    nonce16 = buf[4:20]
    tag16 = buf[20:36]
    ct = buf[36:]
    enc_key, mac_key = _derive_room_keys(stream_id)
    expected = hmac.new(mac_key, b"NLB1" + nonce16 + ct, hashlib.sha256).digest()[:16]
    if not hmac.compare_digest(expected, tag16):
        return None
    return _xor_keystream(ct, enc_key, nonce16)


def build_binary_media_packet(
    seckey32: bytes,
    stream_id: str,
    frame_bytes: bytes,
    seq: int = 0,
    frame_meta: dict | None = None,
    aud_bytes: bytes | None = None,
) -> bytes:
    """Pack video frame + optional u-law audio into authenticated NLM1 + NLB1 binary packet."""
    meta = frame_meta or {}
    mode_str = str(meta.get("m") or "I")[:1] or "I"
    mode_byte = ord(mode_str) & 0xFF
    kseq = int(meta.get("kseq", seq)) & 0xFFFFFFFF
    fw = int(meta.get("fw", 0)) & 0xFFFF
    fh = int(meta.get("fh", 0)) & 0xFFFF
    asr = int(meta.get("asr", 11025)) & 0xFFFF
    if aud_bytes is None:
        aud_b64 = meta.get("aud")
        if isinstance(aud_b64, str) and aud_b64:
            try:
                aud_raw = base64.b64decode(aud_b64)
            except Exception:
                aud_raw = b""
        else:
            aud_raw = b""
    else:
        aud_raw = bytes(aud_bytes)
    vid_raw = bytes(frame_bytes or b"")
    ts_low = int(time.time() * 1000) & 0xFFFFFFFF

    _, pk_bytes = _derive_adjusted_keypair(seckey32)
    hdr_wo_mac = (
        b"NLM1"
        + bytes((mode_byte,))
        + struct.pack(
            ">IIHHHHII",
            int(seq) & 0xFFFFFFFF,
            kseq,
            fw,
            fh,
            asr,
            len(aud_raw) & 0xFFFF,
            len(vid_raw) & 0xFFFFFFFF,
            ts_low,
        )
    )
    auth_mac = hmac.new(pk_bytes, hdr_wo_mac + aud_raw + vid_raw, hashlib.sha256).digest()
    plain = hdr_wo_mac + pk_bytes + auth_mac + aud_raw + vid_raw
    return seal_binary_payload(stream_id, plain)


def unwrap_binary_media_packet(raw_packet: bytes, stream_id: str) -> dict | None:
    """Decrypt NLB1 envelope, verify NLM1 header & auth MAC, and extract audio/video slices."""
    plain = open_binary_payload(stream_id, raw_packet)
    if plain is None or len(plain) < 93 or plain[:4] != b"NLM1":
        return None
    mode = chr(plain[4])
    seq, kseq, fw, fh, asr, aud_len, vid_len, ts_low = struct.unpack(">IIHHHHII", plain[5:29])
    if 93 + aud_len + vid_len > len(plain):
        return None
    pk_bytes = plain[29:61]
    auth_mac = plain[61:93]
    aud_bytes = plain[93 : 93 + aud_len]
    vid_bytes = plain[93 + aud_len : 93 + aud_len + vid_len]
    expected_mac = hmac.new(pk_bytes, plain[:29] + aud_bytes + vid_bytes, hashlib.sha256).digest()
    if not hmac.compare_digest(expected_mac, auth_mac):
        return None
    return {
        "m": mode,
        "seq": seq,
        "kseq": kseq,
        "fw": fw,
        "fh": fh,
        "asr": asr,
        "ts_low": ts_low,
        "pubkey_hex": pk_bytes.hex(),
        "aud_bytes": aud_bytes,
        "vid_bytes": vid_bytes,
    }


def mqtt_encode_varint(n: int) -> bytes:
    out = bytearray()
    val = max(0, int(n))
    while True:
        b = val & 0x7F
        val >>= 7
        if val > 0:
            b |= 0x80
        out.append(b)
        if val == 0:
            break
    return bytes(out)


def mqtt_connect_packet(client_id: str, keepalive_sec: int = 60) -> bytes:
    cid = str(client_id or f"nl_{os.urandom(4).hex()}")[:23].encode("utf-8")
    vh = b"\x00\x04MQTT\x04\x02" + struct.pack(">H", max(10, int(keepalive_sec)))
    pl = struct.pack(">H", len(cid)) + cid
    return b"\x10" + mqtt_encode_varint(len(vh) + len(pl)) + vh + pl


def mqtt_subscribe_packet(packet_id: int, topic: str, qos: int = 0) -> bytes:
    t = topic.encode("utf-8")
    vh = struct.pack(">H", int(packet_id) & 0xFFFF)
    pl = struct.pack(">H", len(t)) + t + bytes((qos & 0x03,))
    return b"\x82" + mqtt_encode_varint(len(vh) + len(pl)) + vh + pl


def mqtt_publish_packet(topic: str, payload: bytes) -> bytes:
    """Build QoS 0 PUBLISH packet (0x30) for zero-DB RAM-only forwarding on brokers."""
    t = topic.encode("utf-8")
    vh = struct.pack(">H", len(t)) + t
    return b"\x30" + mqtt_encode_varint(len(vh) + len(payload)) + vh + payload


def mqtt_pingreq_packet() -> bytes:
    return b"\xc0\x00"


def mqtt_parse_packets(buf: bytes) -> tuple[list[tuple[int, str, bytes]], bytes]:
    """Parse one or more MQTT v3.1.1 packets from a WebSocket binary buffer.

    Returns `(packets, leftover)` where each packet is `(pkt_type, topic, payload)`.
    For non-PUBLISH control packets (e.g. CONNACK, SUBACK, PINGRESP), `topic` is `""`.
    """
    data = bytes(buf)
    packets: list[tuple[int, str, bytes]] = []
    pos = 0
    total = len(data)
    while pos + 2 <= total:
        pkt_start = pos
        header_b = data[pos]
        pkt_type = header_b & 0xF0
        pos += 1

        mult = 1
        rem_len = 0
        var_done = False
        for _ in range(4):
            if pos >= total:
                return packets, data[pkt_start:]
            enc_b = data[pos]
            pos += 1
            rem_len += (enc_b & 0x7F) * mult
            mult *= 128
            if (enc_b & 0x80) == 0:
                var_done = True
                break
        if not var_done or pos + rem_len > total:
            return packets, data[pkt_start:]

        pkt_end = pos + rem_len
        if pkt_type == 0x30:
            if pos + 2 <= pkt_end:
                t_len = (data[pos] << 8) | data[pos + 1]
                pos += 2
                if pos + t_len <= pkt_end:
                    topic = data[pos : pos + t_len].decode("utf-8", errors="ignore")
                    pos += t_len
                    qos = (header_b >> 1) & 0x03
                    if qos > 0:
                        pos += 2
                    if pos <= pkt_end:
                        packets.append((pkt_type, topic, data[pos:pkt_end]))
        else:
            packets.append((pkt_type, "", data[pos:pkt_end]))
        pos = pkt_end
    return packets, data[pos:]

