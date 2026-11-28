# Susmus

[![OS](https://img.shields.io/badge/OS-Arch%20Linux-1793d1)](https://archlinux.org/)
[![Desktop](https://img.shields.io/badge/Desktop-KDE%20Plasma%206%20Wayland-1d99f3)](https://kde.org/plasma-desktop/)
[![UI](https://img.shields.io/badge/GUI-Qt6%20Widgets%20%2B%20AppImage-41cd52)](https://www.qt.io/)
[![License](https://img.shields.io/badge/Lisans-AGPL--3.0--only-blue.svg)](LICENSE)

*[English](README.md)*

**Arch Linux + KDE Plasma 6 (Wayland)** için yerel, GPU hızlandırmalı sesle yazma aracı. Kısayola basın, konuşun; konuşmanız bilgisayarınızda `whisper.cpp` ile yazıya çevrilir, `llama.cpp` (`Qwen3-1.7B`) ile noktalama/yazım açısından düzenlenir ve odaktaki pencereye yapıştırılır. Ses ve metin bilgisayarınızdan çıkmaz.

---

## Doğrulanmış Özellikler

| Özellik | Açıklama |
|---|---|
| **Tamamen Yerel Çıkarım** | `whisper-server` (`ggml-large-v3-turbo-q5_0.bin`) ve `llama-server` (`Qwen3-1.7B-Q4_K_M.gguf`) yerel GPU üzerinde sıcak tutulur; gerekirse CLI yedek yolu devreye girer. |
| **GPU Odaklı Kurulum** | NVIDIA CUDA (`nvidia-smi`), Vulkan (`vulkaninfo`) ve DRM GPU'ları algılar; uyumlu GPU bulunamazsa kurulumu durdurup uyarı verir. |
| **Minimalist Qt6 GUI ve AppImage** | Canlı indirme ilerlemesi (`MB` + `%`), sistem entegrasyonu (`~/.local/share/susmus/Susmus.AppImage`) ve yeni sürüm güncelleme algılaması sunar. |
| **Yerel KDE Plasma Kısayolları** | **Sistem Ayarları → Klavye → Kısayollar → Susmus** altında `Meta+Space` (başlat/bitir, öntanımlı), `Meta+Shift+Space` (iptal, öntanımlı) ve isteğe bağlı `Bas-konuş` (öntanımlı yok) eylemlerini kaydeder. |
| **Özelleştirilebilir Düzenleyici Prompt** | Metin temizleme sistem prompt'unu GUI üzerinden veya `~/.config/susmus/config.json` (`editor_prompt`) dosyasından düzenleyebilirsiniz. |
| **Ses OSD Gizleme** | Bluetooth HFP/A2DP geçişlerinde Plasma ses göstergelerini `susmus-quiet-osd.service` ile geçici olarak gizler ve önceki ayarları birebir geri yükler. |
| **Gizlilik ve İzolasyon** | Çalışma zamanında root/sudo, `evdev` dinleyici, bulut erişimi, telemetri veya kalıcı ses/metin kaydı yoktur; servis `ProtectHome=tmpfs` ve `PrivateNetwork=yes` ile sınırlandırılmıştır. |

---

## Hızlı Başlangıç (AppImage)

1. Arch Linux + KDE Plasma 6 Wayland sisteminizde gerekli paketlerin kurulu olduğundan emin olun:
   ```sh
   sudo pacman -S --needed pipewire whisper-cpp llama-cpp ggml-vulkan wl-clipboard libnotify
   ```
2. `Susmus-0.2.0-x86_64.AppImage` dosyasını çalıştırılabilir yapıp açın:
   ```sh
   chmod +x Susmus-0.2.0-x86_64.AppImage
   ./Susmus-0.2.0-x86_64.AppImage
   ```
3. **Kur ve Başlat** düğmesine tıklayın. İlk kurulumda modeller (~1,7 GB, SHA-256 doğrulamalı) indirilir; güncellemelerde korunur.

### Kaynaktan Derleme

```sh
# Qt6 GUI + AppImage derleme (cmake, qt6-base, g++, python3 gerekir)
python3 -B tools/build_appimage.py

# Tek dosyalık Python CLI paketi (dist/susmus.py)
python3 -B tools/build_standalone.py

# Birim testlerini çalıştırma
python3 -B -m unittest discover -s tests
```

---

## Bilinen Sınırlar

- **GPU Gereksinimi:** CPU-only sistemler için optimize edilmemiştir; uyumlu CUDA/Vulkan GPU tespit edilmezse kurulum engellenir.
- **Hedef Masaüstü:** Yalnızca **Arch Linux + KDE Plasma 6 (Wayland)** desteklenir.
- **Bluetooth HFP:** Bazı Bluetooth kulaklıklarda PipeWire/BlueZ katmanında aralıklı sessiz PCM akışı görülebilir; Susmus uydurma metin yazmak yerine *"Ses algılanamadı"* uyarısı verir ve sistem varsayılan mikrofonunuzu değiştirmez.
- **Pano Üzerinden Yapıştırma:** KWin sanal klavye protokolünü sunmadığı için metin `wl-copy` + geçici `/dev/uinput` `Shift+Insert` ile yapıştırılır; son metin panoda kalır.

---

## Sorumluluk Reddi ve Lisans

- **Bağımsız Yazılım:** Susmus bağımsız bir açık kaynak projesidir; KDE, PipeWire, Whisper veya Qwen projeleriyle resmi bir bağı veya sponsorluğu yoktur.
- **Garanti Yok ("OLDUĞU GİBİ"):** Proje **GNU AGPL-3.0-only** (`LICENSE`) lisanslıdır ve **"OLDUĞU GİBİ" (AS-IS)** sunulur; kullanımdan doğan tüm sorumluluk kullanıcıya aittir.
- **Güvenlik Sınırı:** Çalışma zamanında yükseltilmiş yetki kullanmaz, geçici ses yalnızca `$XDG_RUNTIME_DIR` altında tutulup işlem/iptal/kapanışta silinir ve sistem-kritik dosyalara dokunmaz.

### İlham Alınan Projeler

Harici sesle yazma projelerinden doğrudan kaynak kodu kopyalanmamıştır; ancak Susmus'un mimarisi ve Türkçe dikte akışı şu açık kaynak projelerin incelenmesinden ilham almıştır:

- **[Dikte](https://github.com/yusufipk/dikte)** — Yusuf İpek (GPL-3.0): yerel `whisper.cpp`/`llama.cpp` sunucu yaklaşımı, SHA-256 doğrulamalı indirme, sessizlik reddi ve düzenleme başarısızlığında ham metne geri dönme kalıbı.
- **[whisrs](https://github.com/y0sif/whisrs)** (MIT): hafif Unix soket IPC ve sade `systemd --user` servis tasarımı.
- **[VocaLinux](https://github.com/VocaHQ/vocalinux)** (AGPL-3.0-only) ve **[OpenWhispr](https://github.com/OpenWhispr/openwhispr)** (MIT): Linux masaüstü paketleme ve açık dil seçimi yaklaşımları.
