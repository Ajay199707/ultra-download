# UltraGet Android (Kotlin + Jetpack Compose)

Native Android version of **UltraGet** featuring:
- **8-Connection Segmented Downloader** (`OkHttp` + `HTTP 206` byte ranges, automatic single-stream fallback)
- **Foreground Service** (`DownloadService`) with live notification progress so downloads stay active in the background
- **Scoped Storage (`MediaStore`)** — intermediate `.part.<N>` files stay inside app-private storage, and finished files publish cleanly to public **Downloads**
- **Share Target (`ACTION_SEND` / `ACTION_VIEW`)** — tap **Share → UltraGet** from Chrome or any mobile browser
- **Kaggle Dataset Support**, **SHA-256 Verification**, **Update Expired URL**, and **Batch URLs**

## How to Build the APK
1. Open the `android/` folder in **Android Studio** (Jellyfish / Ladybug or newer).
2. Let Gradle sync, then click **Build → Build Bundle(s) / APK(s) → Build APK(s)**.
3. Or build from command line (with Android SDK + Gradle installed):
   ```powershell
   cd android
   gradle assembleDebug
   ```
   Output APK: `android/app/build/outputs/apk/debug/app-debug.apk`.
