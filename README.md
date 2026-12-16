---
title: ScoreSnap Studio
emoji: 🎼
colorFrom: yellow
colorTo: gray
sdk: gradio
sdk_version: 6.33.0
python_version: "3.12"
app_file: server.py
pinned: false
---

# ScoreSnap Studio

Turn a photo or PDF of sheet music into accurate **MP3**, **WAV**, **MIDI**, and **MusicXML** audio files — running with deep-learning Optical Music Recognition.

## Key Features
- **Camera & Upload Capture**: Live browser viewfinder with framing guides, native mobile camera capture, drag-and-drop JPG/PNG/WEBP, and multi-page PDF support.
- **Automatic Photo Preprocessing**: EXIF rotation fix, conservative 4-point perspective dewarping, staff-line angle deskewing, and uneven shadow normalization.
- **Local Neural OMR (`homr`)**: Uses SegNet + Polyphonic TrOMR Vision Transformer ONNX models offline — no API keys required.
- **Smart Key & Fingering Cleanup**: Automatically fixes mid-piece clef-octave flips (from measure numbers under clefs) and filters accidental hallucinations caused by guitar/piano fingering numbers (`0`–`4`), with live Studio controls for **Accidental Filter** (`Smart`, `Strict Key`, `Raw OMR`) and **Key Signature Override**.
- **Interactive Studio & 7 Instruments**: Side-by-side photo/score view (OpenSheetMusicDisplay), interactive Piano Roll note editor, Tempo & Transpose sliders, Concert Hall Reverb, and 7 built-in studio instruments (*Concert Grand Piano, Rhodes Electric Piano, Warm Strings, Acoustic Nylon Guitar, Concert Flute, Cathedral Pipe Organ, Baroque Harpsichord*).
- **Mobile-Ready PWA + Phone App Scaffold**: Installable PWA (`manifest.json`, `sw.js`), mobile bottom navigation, Scan History Library, Web Share Sheet, QR code phone connect, Docker deployment, and Capacitor iOS/Android scaffold (`mobile/`).

## Quick Start (Local)

### Prerequisites
- Python **3.11 – 3.13**
- `ffmpeg` (optional, enables MP3 export alongside lossless WAV)

### Setup & Run
```bash
# 1. Clone the repository
git clone https://github.com/tomchan516/scoresnap-studio.git
cd scoresnap-studio

# 2. Create and activate a virtual environment
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

# 3. Install dependencies & download the local ONNX OMR models once
pip install -r requirements.txt
homr --init --no-title

# 4. Start the web app
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

On Windows, after initial setup you can also just run:
```powershell
.\start.ps1
```

Open **http://localhost:8000** on your PC, or click **📱 Phone** in the top bar to scan the QR code and use it on your phone over Wi-Fi.

## Run with Docker
```bash
docker compose up --build
```
The `Dockerfile` installs `ffmpeg` and pre-downloads the `homr` ONNX checkpoints during the image build.

## Turn Into a Native Phone App (Android / iOS)
See [`mobile/BUILD_MOBILE.md`](mobile/BUILD_MOBILE.md) for instructions on installing as a PWA or packaging into an Android APK / iOS app with Capacitor.
