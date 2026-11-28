# Susmus

[![OS](https://img.shields.io/badge/OS-Arch%20Linux-1793d1)](https://archlinux.org/)
[![Desktop](https://img.shields.io/badge/Desktop-KDE%20Plasma%206%20Wayland-1d99f3)](https://kde.org/plasma-desktop/)
[![UI](https://img.shields.io/badge/GUI-Qt6%20Widgets%20%2B%20AppImage-41cd52)](https://www.qt.io/)
[![License](https://img.shields.io/badge/License-AGPL--3.0--only-blue.svg)](LICENSE)

*[Türkçe](README.tr.md)*

A local, GPU-accelerated voice keyboard for **Arch Linux + KDE Plasma 6 (Wayland)**. Press a shortcut, speak, and Susmus transcribes your speech locally with `whisper.cpp`, cleans up punctuation and casing with `llama.cpp` (`Qwen3-1.7B`), and pastes the text into the focused window. No audio or transcript ever leaves your machine.

---

## Verified Features

| Feature | Details |
|---|---|
| **100% Local Inference** | Runs `whisper-server` (`ggml-large-v3-turbo-q5_0.bin`) and `llama-server` (`Qwen3-1.7B-Q4_K_M.gguf`) warm on local GPU; falls back to CLI if needed. |
| **GPU-Targeted Setup** | Detects NVIDIA CUDA (`nvidia-smi`), Vulkan (`vulkaninfo`), and DRM GPUs, and warns when no hardware GPU is found. |
| **Minimalist Qt6 GUI & AppImage** | Fast Qt6 Widgets installer/configurator with live download progress (`MB` + `%`), system integration (`~/.local/share/susmus/Susmus.AppImage`), and update detection. |
| **Native KDE Plasma Shortcuts** | Registers a single `Susmus` group in **System Settings → Keyboard → Shortcuts**: `Meta+Space` (toggle, default), `Meta+Shift+Space` (abort, default), and optional `Push-to-talk` (no default). |
| **Customizable Editor Prompt** | Edit the cleanup system prompt directly in the GUI or `~/.config/susmus/config.json` (`editor_prompt`), while preserving meaning-safety guards. |
| **Audio OSD Suppression** | Temporarily hides Plasma's device/volume OSDs during Bluetooth HFP/A2DP switches via `susmus-quiet-osd.service`, then restores original user settings. |
| **Privacy & Containment** | No root/sudo at runtime, no `evdev`/input-group listener, no cloud calls, no telemetry, no persistent audio or transcript logs; systemd unit hardened with `ProtectHome=tmpfs` and `PrivateNetwork=yes`. |

---

## Quick Start (AppImage)

1. Ensure your Arch Linux + KDE Plasma 6 Wayland session has a supported GPU and base dependencies:
   ```sh
   sudo pacman -S --needed pipewire whisper-cpp llama-cpp ggml-vulkan wl-clipboard libnotify
   ```
2. Build or download `Susmus-<version>-x86_64.AppImage`, make it executable, and launch it:
   ```sh
   chmod +x Susmus-0.2.0-x86_64.AppImage
   ./Susmus-0.2.0-x86_64.AppImage
   ```
3. Click **Kur ve Başlat** (Install & Start). Models (~1.7 GB total, SHA-256 verified) are downloaded on first setup and preserved across updates.

### Building from Source

```sh
# Build Qt6 GUI + AppImage (requires cmake, qt6-base, g++, python3)
python3 -B tools/build_appimage.py

# Build single-file Python CLI bundle (dist/susmus.py)
python3 -B tools/build_standalone.py

# Run unit test suite
python3 -B -m unittest discover -s tests
```

---

## Configuration

- **Shortcuts:** **System Settings → Keyboard → Shortcuts → Susmus** (enable/disable defaults with checkboxes or add your own toggle/push-to-talk keys).
- **App Settings (`~/.config/susmus/config.json`):** `language` (default `"tr"`, supports `tr`, `en`, `de`, `es`, `it`, `pt`, `nl`, `pl`, `ru`, `ar`, `ja`, `ko`, `zh`), `quiet_osd` (`"kde"` / `"off"`), `editor_prompt`, `speech_model`, `editor_model`.

---

## Known Limitations

- **GPU-Focused:** Susmus is not fine-tuned or intended for CPU-only systems; setup blocks installation when no compatible CUDA/Vulkan GPU is detected.
- **Target Platform:** Only **Arch Linux + KDE Plasma 6 (Wayland)** is supported.
- **Bluetooth HFP Reliability:** Some Bluetooth headsets intermittently deliver silent/zero PCM frames in Handsfree (HFP) mode under PipeWire/BlueZ; Susmus detects silence (`Ses algılanamadı`) rather than typing hallucinated text, and never overrides your system default microphone or audio profile.
- **Clipboard Pasting:** Because KWin does not expose the Wayland virtual-keyboard protocol to regular clients, text is pasted via `wl-copy` + temporary `/dev/uinput` `Shift+Insert`; the last dictated text remains on the clipboard.

---

## Disclaimer & License

- **Independent Software:** Susmus is an independent open-source project and is not affiliated with, endorsed by, or sponsored by KDE, PipeWire, OpenAI/Whisper, or Qwen. All trademarks belong to their respective owners and are used solely to identify compatible components.
- **No Warranty ("AS-IS"):** Licensed under **GNU AGPL-3.0-only** (`LICENSE`). Provided **"AS-IS"** without warranty of any kind; you assume all risk when using this software.
- **Safety Boundary:** Susmus runs entirely unprivileged at runtime, stores temporary audio only under `$XDG_RUNTIME_DIR` (deleted immediately after transcription/cancel/exit), and never modifies system-critical files or firmware.

### Third-Party Attributions

- **whisper.cpp** — MIT License (Speech model `ggml-large-v3-turbo-q5_0.bin`, MIT)
- **llama.cpp** — MIT License
- **Qwen3-1.7B-GGUF** — Apache-2.0 License
- **Qt6 Widgets** — LGPL-3.0 / GPL-3.0

### Acknowledgments & Inspiration

No source code was copied from external voice-typing projects; however, Susmus's architecture and Turkish dictation workflow were informed by studying these open-source projects:

- **[Dikte](https://github.com/yusufipk/dikte)** by Yusuf İpek (GPL-3.0) — inspiration for local `whisper.cpp`/`llama.cpp` server usage, SHA-256 verified downloads, silence rejection, and raw-text fallback on cleanup failure.
- **[whisrs](https://github.com/y0sif/whisrs)** (MIT) — inspiration for lightweight Unix-socket IPC and simple `systemd --user` daemon design.
- **[VocaLinux](https://github.com/VocaHQ/vocalinux)** (AGPL-3.0-only) & **[OpenWhispr](https://github.com/OpenWhispr/openwhispr)** (MIT) — engineering references for Linux desktop packaging and explicit language selection.
