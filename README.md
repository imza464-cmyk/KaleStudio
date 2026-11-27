# 🎬 KaleStudio — Next-Gen Broadcast Studio Without Classic OBS Weaknesses

[![License: MIT](https://img.shields.io/badge/License-MIT-00F5D4.svg)](#lisans--license)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-FFD700.svg)](#hızlı-başlangıç--quick-start)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%2F11-1F6FEB.svg)](#tek-dosya-exe-derleme--building-standalone-exe)
[![Network: KaleNet P2P + RTMP](https://img.shields.io/badge/Transport-KaleNet%20E2EE%20%2B%20RTMP%20Simulcast-FF4D6D.svg)](#mimari--architecture)

**KaleStudio**, klasik yayın yazılımlarının (OBS vb.) **30 dakikalık karmaşık kodlayıcı ayarı**, **elektrik kesilince çöp olan `.mp4` kayıtları**, **harici eklenti bağımlılığı** ve **merkezi sunucu çökmesi** gibi kronik zayıflıklarını ortadan kaldıran; aynı anda **9:16 Dikey Mobil + 16:9 Yatay PC** tuvali üreten, **GPU donanım kodlamalı (`NVENC / QSV / AMF`)** ve **sunucusuz KaleNet (Nostr + MQTT-WSS)** destekli yeni nesil yayın stüdyosudur.

> **🇬🇧 English Summary:** **KaleStudio** delivers full broadcast studio capabilities—simultaneous **9:16 Vertical + 16:9 Landscape** compositing, **GPU hardware encoding (`NVENC/QSV/AMF`)**, **Twitch / YouTube / Kick RTMP Simulcast with live mixed audio**, **blackout-safe single-container `fMP4` recording**, **30-second RAM Instant Replay clips**, **person-tracking bokeh blur & RGBA Chroma Key**, **real-time Audio DSP (Noise Gate + Compressor + Auto-Ducking)**, and **serverless E2EE KaleNet streaming**—in a zero-plugin portable package.

---

## ⚡ Neden KaleStudio? (Klasik OBS ile Karşılaştırma)

| Yetenek | Klasik OBS Studio | 🚀 KaleStudio (v2.5) |
|---|---|---|
| **Kurulum & Kodlayıcı Ayarı** | Bitrate, Keyframe, CBR/CQP, renk uzayı manuel ayar ister | **🤖 Otonom Tek-Tık Akıllı Mod:** GPU'yu (`NVENC/QSV/AMF`) açılışta duman testiyle seçer, ağ gecikmesine göre otomatik kalibre eder (+ isteğe bağlı *Uzman Çekmecesi*) |
| **9:16 Mobil + 16:9 PC Çift Yayın** | Harici eklenti (*Aitum Vertical*) gerektirir | **Yerleşik Çift Tuval (`dual`):** Tek kaynaktan aynı anda `720x1280` (Mobil) ve `1280x720` (PC) üretir |
| **Elektrik Kesintisinde Kayıt Güvenliği** | Standart `.mp4` çökmede `moov` atomu yazılmadığı için bozulur | **⚡ Fiş-Çekme Korumalı Sesli `fMP4`:** `400ms` parçalı `flush_packets=1` akışıyla görüntü (`H.264`) ve ses (`44.1 kHz AAC`) anında diske mühürlenir |
| **Çoklu Platform Yayını (Simulcast)** | Çoklu RTMP eklentisi veya ücretli röle ister | **📡 Hibrit Simulcast:** Düşük gecikmeli yerel/KaleNet akışıyla aynı anda **Twitch, YouTube, Kick ve Özel RTMP** hedeflerine canlı sesli GPU yayını basar |
| **Merkezi Sunucu Bağımlılığı** | Sunucu çökerse yayın ve sohbet tamamen kopar | **🌐 KaleNet Sunucusuz Köprü:** BIP-340 Schnorr imzalı Nostr röleleri + uçtan uca şifreli (`KNB1` HMAC-SHA256) MQTT-WSS üzerinden sunucusuz yayın ve etkileşim |
| **Yeşil Perde, Bulanıklık & Ses DSP** | Harici VST ve kamera yazılımları gerektirir | **Sıfır Eklenti:** `RGBA` Yeşil/Mavi Perde (*Chroma Key*), **Yüz/Omuz Takipli Dinamik Bulanıklık**, **Gürültü Kapısı**, **Kompresör/Limiter** ve **Auto-Ducking** yerleşiktir |
| **Oyun İçi Kısayollar & Gizlilik** | Düşük seviyeli klavye kancaları anti-cheat ile çakışabilir | Resmi Win32 `RegisterHotKey` API (**%100 Anti-Cheat uyumlu**) + Windows DWM `WDA_EXCLUDEFROMCAPTURE` pencere gizleme kalkanı |

---

## 🏗️ Mimari / Architecture

```mermaid
flowchart LR
    subgraph Capture["🎯 Akıllı Yakalama & Giriş"]
        MON["Ekran / Pencere / Bölge\n(Kalıcı MSS + Güvenli GDI)"]
        CAM["Kamera / Siber-Avatar\n(RGBA Chroma Key & Yüz Takipli Blur)"]
        AUD["WASAPI Dijital Masaüstü + Mikrofon\n(Noise Gate • Compressor • Auto-Ducking)"]
    end

    subgraph Engine["⚙️ KaleStudio Çekirdek Kompozitör"]
        LAY["Çok Katmanlı Sahne Ağacı\n(Logo • MP4/GIF • Metin • Şerit)"]
        STD["Çift Tamponlu Stüdyo Modu\n(Preview != Program + 350ms Crossfade)"]
        DUAL["Eşzamanlı Çift Tuval\n9:16 Mobil (720x1280) + 16:9 PC (1280x720)"]
    end

    subgraph Outputs["📡 Çökmez Kayıt & Çoklu Çıkış"]
        FMP4["⏺ Tek-Kapsayıcı Çökmez fMP4\n(GPU H.264 + 44.1kHz AAC)"]
        CLIP["⏪ 30sn RAM Halka Tamponu\n(Tek Tıkla Anlık MP4 Klip)"]
        RTMP["📡 Canlı Sesli RTMP Simulcast\n(Twitch • YouTube • Kick)"]
        KNET["🌐 KaleNet Sunucusuz Ağ\n(BIP-340 Nostr + E2EE MQTT-WSS)"]
    end

    MON --> LAY
    CAM --> LAY
    LAY --> STD --> DUAL
    DUAL --> FMP4
    DUAL --> CLIP
    DUAL --> RTMP
    DUAL --> KNET
    AUD --> FMP4
    AUD --> CLIP
    AUD --> RTMP
    AUD --> KNET
```

---

## 🎮 Oyun İçi Küresel Kısayollar (In-Game Hotkeys)

Tam ekran oyundayken `Alt+Tab` yapmadan doğrudan kullanabilirsiniz (`RegisterHotKey` tabanlıdır, anti-cheat sistemleriyle çakışmaz):

| Kısayol | İşlev |
|---|---|
| `Ctrl + Shift + M` | 🎙️ Mikrofonu Anında Sustur / Aç |
| `Ctrl + Shift + S` | ⏪ Son 30 Saniyeyi Sesli `.mp4` Klip Olarak Kaydet |
| `Ctrl + Shift + P` | 🔒 Gizlilik Kalkanı (Ekranı Anında Buzla / Canlıya Dön) |
| `Ctrl + Shift + R` | ⏺ Çökmez `fMP4` Kaydı Başlat / Durdur |
| `Ctrl + Shift + T` | ⚡ Stüdyo Ön-İzlemedeki Sahneyi Canlı Yayına Geçir (`350ms Fade`) |

---

## 🚀 Hızlı Başlangıç / Quick Start

### 1. Kaynak Koddan Çalıştırma
```bash
git clone https://github.com/imza464-cmyk/KaleStudio.git
cd KaleStudio
pip install -r requirements.txt
python -m kalestudio.main
```

### 2. Tek Dosya Taşınabilir `.exe` Derleme / Building Standalone `.exe`
Harici `ffmpeg.exe` kurulumuna bile ihtiyaç duymayan (gömülü `PyAV` donanım kodlayıcılı) tek dosya `dist/KaleStudio.exe` üretmek için:
```bash
pip install -r requirements.txt pyinstaller
python scripts/build_exe.py
```

### 3. Otomatik Doğrulama & Gizlilik Testlerini Koşturma
```bash
pytest -q
```

---

## 🛡️ Gizlilik ve Güvenlik Tasarımı / Security & Privacy

- **Sıfır Telemetri & Sıfır Merkezi İzleme:** Uygulama hiçbir özel bulut sunucusuna IP adresi, cihaz kimliği veya kullanım verisi göndermez.
- **Tek Kullanımlık Kör Oturum Anahtarları:** KaleNet üzerinde her yayında kriptografik olarak ilişkilendirilemez (`unlinkable`) BIP-340 Schnorr oturum anahtarı türetilir.
- **Yerel Profil İzolasyonu:** Sahne katmanları ve RTMP yayın anahtarlarınız yalnızca kendi bilgisayarınızda `~/.kalestudio/studio_profile.json` altında tutulur; Git deposuna asla yazılmaz.
- **Çekirdek Bellek Kalkanı:** Windows DWM/GDI çekirdek havuzu (`Gpbm`) sızıntılarını önleyen kalıcı yakalama mimarisi ve 5 saniyelik devre kesici koruması içerir.

---

## 📄 Lisans / License

Bu proje [MIT Lisansı](LICENSE) ile lisanslanmıştır.
