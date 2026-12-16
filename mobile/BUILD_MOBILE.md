# Turning ScoreSnap Studio Into a Phone App

ScoreSnap Studio is already architected for mobile:
- Mobile bottom navigation bar + safe-area notch insets + native Share Sheet (`MP3`/`WAV`)
- Installable **Progressive Web App (PWA)** (`manifest.json`, `sw.js`, PNG app icons)
- Configurable **Backend Server URL** (`⚙ Server` inside the app) so a packaged phone app can connect to either your home PC or a cloud-hosted Docker backend
- Automatic **Capacitor Native Camera** bridge built into `static/app.js`

---

## Option 1: Install on Your Phone Today (PWA — Zero Native Build Needed)

### On Home Wi-Fi (using your PC):
1. Run `.\start.ps1` on your Windows PC.
2. Open `http://localhost:8000` and click **📱 Phone** in the top right to display the QR code.
3. Scan the QR code with your phone's camera (on the same Wi-Fi).
4. Tap **Add to Home Screen** (Safari Share menu on iOS, Chrome `⋮` menu on Android).

### Anywhere (Over Cellular / HTTPS):
Deploy the included `Dockerfile` to a cloud host with automatic HTTPS (Railway, Render, Fly.io, or Google Cloud Run). Once accessed over HTTPS:
- Live in-browser camera viewfinder (`getUserMedia`) works natively on iOS & Android
- One-tap **Install App** banner appears automatically on Android Chrome

---

## Option 2: Build a Native Android APK / iOS App (Capacitor)

Because deep-learning OMR models (`homr` ONNX + Python) run on the backend server, the native phone app wraps `../static` with Capacitor and talks to your hosted (or LAN) backend URL via the in-app **⚙ Server** settings screen.

### Prerequisites
- **Node.js 20+** (`https://nodejs.org`)
- **Android**: Android Studio + Android SDK
- **iOS**: macOS + Xcode

### Build Steps
```bash
cd mobile
npm install

# Android
npx cap add android
npx cap sync android
npx cap open android    # Build APK / App Bundle in Android Studio

# iOS (macOS only)
npx cap add ios
npx cap sync ios
npx cap open ios        # Build & archive in Xcode
```

### Android Permissions (automatically added by `@capacitor/camera`)
When you run `npx cap sync android`, Capacitor adds `CAMERA` permission. If you want to test against a local HTTP PC server (`http://192.168.x.x:8000`), `cleartext: true` is already enabled in `capacitor.config.json`.

### Connecting the Native App to Your Backend
1. Launch the app on your phone.
2. Tap **⚙ Server** in the bottom navigation bar.
3. Enter your backend URL (e.g. `https://your-scoresnap-server.onrender.com` or `http://192.168.1.50:8000`) and tap **Test & Save**.
