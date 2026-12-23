# JARVIS — Mark LVI (Mark-LVI)

> A voice-first desktop assistant with an ultra-realistic 3D holographic HUD,
> face/gesture/voice control, webcam & LAN security cameras, 149 drop-in plugins, local/remote LLM
> providers, unrestricted autonomous execution, and a fixed GitHub Actions CI.

![Python](https://img.shields.io/badge/python-3.11-blue)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)
![License](https://img.shields.io/badge/license-MIT-green)

---

## ✨ What it can do

### 🎙️ Voice & conversation
- **Gemini Live** speech-to-speech by default (no separate STT/TTS needed).
- **Pipeline mode**: plug your own STT (Whisper), LLM (Ollama/LM Studio/vLLM/OpenAI-compatible) and TTS (Piper/system voices).
- Wake word ("Hey Jarvis"), push-to-talk, multi-language voice following.
- Reasoning models (`<think>` blocks) are filtered out of speech.

### 🖥️ Ultra-realistic 3D Holographic HUD
- **Three centrepiece styles**, switchable with one click:
  animated face → **ultra 3D quantum core** → reactor core.
- `core/holo3d.py`: software 3D with perspective camera, depth ordering,
  key/fill/rim lighting, Blinn-Phong specular, Fresnel edges, volumetric bloom,
  gyroscopic rings and a parallax particle field — **no GPU/OpenGL required**.
- Permission, confirmation and content banners on screen.
- Audio device picker, settings panels, plugin manager.

### 👁️ Face, hands, voice & webcam (100% local)
- **`face_auth`**: enroll faces from the webcam (offline OpenCV LBPH), identify
  who is present, set a local identity PIN, and lock the workstation on request.
  **Does not unlock Windows** (LBPH has no liveness protection; use Windows
  Hello / a Credential Provider for real session unlock).
- **`hand_gesture_control`**: MediaPipe Hands (with OpenCV motion fallback) —
  open palm, fist, point, pinch-click, peace screenshot, thumbs up/down, OK,
  wave, swipes and hands-free cursor movement. Events are debounced.
- **`voice_dictation`**: write into any focused app by voice using local
  `faster-whisper`, with spoken punctuation in Portuguese, English and Spanish.
- **`webcam_vision`**: snapshots, AI scene description, face/motion counting and
  presence/intruder watching (lock when you walk away).

### ⚡ Supreme Executor (no fixed tool limit)
- **`supreme_executor`**: arbitrary shell/Python execution, elevation via UAC,
  and an autonomous multi-step planner driven by the LLM.
- Destructive actions require on-screen confirmation unless **unrestricted mode**
  is explicitly enabled. See [docs/SUPREME_FEATURES.md](docs/SUPREME_FEATURES.md).

### 📷 Visão e Segurança Residencial (LAN)
- Cadastro de câmeras Wi-Fi/IP por IP, RTSP ou descoberta ONVIF; painel
  **📷 HOME SECURITY** (`Ctrl+Shift+C`) com teste, prévia ao vivo, snapshots e
  eventos de movimento/pessoas em CPU leve.
- Opt-in, somente rede local, senhas cifradas em repouso e nunca expostas em
  logs/UI/modelo. Guia: [docs/RESIDENTIAL_VISION.md](docs/RESIDENTIAL_VISION.md).

### 📁 Files & desktop
- List, read, write, create, move, copy, rename, delete (to Recycle Bin), search, organize desktop.
- Disk usage, file info, largest files.
- Protected folders guarded by default; unlocked mode removes guards.

### 🌐 Web, media & vision
- Web search, URL fetch, browser control, YouTube playback on HUD.
- Screenshot / camera capture sent to the model.
- Image/video/audio processing, OCR, transcription, media creation.

### 🖥️ System & processes
- System status, CPU/RAM/GPU meters, volume, brightness, Wi-Fi.
- Process listing and controlled termination (protected OS processes guarded).
- Shutdown/restart with on-screen confirmation.

### 🐳 Docker & DevOps
- Docker status, start Docker Desktop, pull/run/stop/remove containers.
- Git clone + `docker compose up`.
- Docker Compose management (up/down/ps/logs/build/restart).
- Terraform, AWS/Azure/GCP CLIs, Jenkins triggers, GitLab/Bitbucket openers.

### 💬 Communication & productivity
- Slack, Discord, Reddit, Twitter/X, LinkedIn, Instagram, Twitch notifications.
- Email (Gmail/Outlook), Teams, Zoom, Webex, Google Meet.
- Calendar, contacts, notes (Obsidian, OneNote, Apple Notes, Notion), Todoist.
- Trello, Asana, Monday, Airtable, Jira, Confluence.
- Salesforce, HubSpot, Mailchimp, Stripe, PayPal.
- Password manager, TOTP, QR/barcode, unit converter, calculator, finances, habits, health, recipes, travel, weather, news.

### 🔐 Security & permissions
- Permission denials detected from tool results (text + real exceptions).
- Elevation via Windows UAC (ShellExecuteW `runas`) with return-code handling.
- Rate-limited banners, confirmation gate for irreversible actions.
- **Unrestricted mode** (opt-in) disables safe-path/process/confirmation guards.

### 📱 Remote dashboard
- FastAPI dashboard reachable from phone (firewall auto-config via UAC).
- TLS, QR pairing, remote keys.

### 🔌 Plugin system
- 149 active drop-in plugins in `plugins/` (all load cleanly), including
  `multi_agent` (9 specialist roles with controlled context and history),
  `object_detection` (lightweight vision) and `residential_vision` (LAN IP/RTSP/ONVIF).
- Each plugin declares `PLUGIN` and `run()`; settings via `PLUGIN_SETTINGS`.
- Generic `PluginSettingsOverlay` renders forms automatically.

---

## 🚀 Installation

> Guia completo em português (instalação limpa, configuração cifrada, provedores,
> câmeras IP e solução de problemas):
> **[docs/CONFIGURACAO_PTBR.md](docs/CONFIGURACAO_PTBR.md)**.

```bash
git clone https://github.com/lucbruna/Jarvis-Mark-LVI-Atualizado.git
cd Jarvis-Mark-LVI-Atualizado
python -m pip install -r requirements.txt
python -m pip install -r requirements-optional.txt   # heavy extras
python -m playwright install chromium
python main.py
```

### Optional dependencies
Heavy extras (Whisper, Piper, MediaPipe, pandas, pydub) are listed in
`requirements-optional.txt` and install with one click from the app.

### Windows-only
`comtypes`, `pycaw`, `pywin32`, `wmi`, `pywinauto` are installed automatically on Windows.

---

## ◈ JARVIS ULTRA — Cinematic Gesture Command Center

The optional full-screen command centre is opened with **Ctrl+Shift+J**.
It adds an animated reactor HUD, live system-style panels, a command input
connected to the existing assistant conversation, and optional webcam hand
tracking. The camera is **not** opened until the user presses
**ENABLE HAND TRACKING** inside the overlay.

### Hand controls

- **Open palm** — resume hand tracking and move the holographic cursor.
- **Pinch** — select the HUD tiles (system status / browser).
- **Peace sign** — request a read-only system status report.
- **Closed fist** — pause gesture input; open palm resumes it.
- **Esc** — close the overlay; closing also stops the camera worker.

Gestures are intentionally scoped to the overlay and safe, predefined
commands. They do not run arbitrary shell commands, delete files, or bypass
the existing permission/confirmation gates. Voice remains on the existing
Gemini Live or configured STT/LLM/TTS pipeline; say **Hey Jarvis** when
wake-word mode is enabled, or use the existing push-to-talk controls.

### Requirements and performance

- Python 3.11, PyQt6, OpenCV and MediaPipe (MediaPipe is already listed in
  requirements-optional.txt; OpenCV is in the core requirements).
- Install optional dependencies with the app's optional-dependency installer
  or `python -m pip install -r requirements-optional.txt`.
- Hand tracking runs in a worker thread at a modest 640×480 camera resolution;
  the main assistant UI stays responsive. No CUDA or dedicated GPU is required.
- If MediaPipe or camera access is unavailable, the HUD and typed command
  bridge still work and the status line explains the issue.

`core/ultra_hud.py` contains the isolated overlay and camera worker;
`ui.py` exposes it through the keyboard shortcut without replacing the
existing assistant window or voice session.
## ⚙️ Configuration

- `config/api_keys.json` — Gemini key, assistant name, voice, provider settings, plugin credentials.
- `memory/config_manager.py` — typed getters/setters for all settings.
- Unrestricted mode:
  ```json
  { "unrestricted_mode": true }
  ```
  or env `MARKLVI_UNRESTRICTED=1`, or via the **Customise Assistant** panel toggle.

### Plugin credentials
Stored under `plugin_config[<namespace>]` in `api_keys.json`. Configure via the
**Plugin Settings** overlay or programmatically:
```python
from memory.config_manager import save_plugin_config
save_plugin_config("slack_notify", {"webhook_url": "https://hooks.slack.com/..."})
```

---

## 🏗️ Architecture

```
core/        # permissions, confirm, sandbox, holo3d, face_engine,
             # gesture_engine, dictation, gemini, llm clients, updater, ...
actions/     # built-in tools (file_controller, desktop, computer_control, ...)
plugins/     # drop-in plugins (149 active)
providers/   # STT/LLM/TTS providers + audio + schema
memory/      # config_manager, memory_manager, cache
dashboard/   # FastAPI remote dashboard
docs/        # CONFIGURACAO_PTBR.md, RESIDENTIAL_VISION.md, SUPREME_FEATURES.md, API guides
ui.py        # PyQt6 HUD (3 centrepiece styles)
main.py      # orchestration, tool dispatch, permission gating
```

- Tool results flow through `permission_gate.note()` for denial detection.
- Irreversible actions go through `core.confirm.request()` (human gate).
- Untrusted content is wrapped with `core.outcome.untrusted()`.

---

## 🧪 Tests

```bash
python -m providers._tests          # provider self-tests
python -m pytest tests/ -q          # unit tests
python -m compileall -q .           # compile check
```

---

## 🐳 Docker

```bash
# Status
docker_control(action="status")
# Pull & run
docker_control(action="pull", image="nginx")
docker_control(action="run", image="nginx", ports="8080:80", name="web")
# Clone repo + compose
docker_control(action="clone", repo="https://github.com/user/repo.git", dest="./repo")
```

---

## 🔄 Auto-update from GitHub

To keep your fork in sync:

```bash
git remote add origin https://github.com/lucbruna/Jarvis-Mark-LVI-Atualizado.git
git branch -M main
git push -u origin main
```

The app includes `core/updater.py` for update checks; configure it to pull from
your fork's `main` branch.

---

## 📄 License

MIT — see [LICENSE](LICENSE).

---

## 🙏 Credits

Based on [Mark-LVI](https://github.com/FatihMakes/Mark-LVI) / Mark-LVIII by
FatihMakes, extended with an ultra-realistic 3D HUD, offline face access,
hand-gesture and voice dictation control, webcam vision, Supreme Executor,
unrestricted mode, 149 working plugins, and a repaired GitHub Actions pipeline.
