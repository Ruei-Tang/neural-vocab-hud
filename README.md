# NEURAL VOCAB HUD // CORE-60 Android APK 專案

本專案已將原本的桌面版 `vocab_quiz_trainer.py`（Tkinter + Pygame + Windows SAPI5）改寫為適用於 Android 手機的 **Flet 跨平台行動版**，並已內建您原本的 `vocab_60.db`（60 單元、1,193 個單字）。

## 改寫重點
- **介面重構**：使用 Flet 行動端直向響應式介面，保留原本的科幻戰術 HUD 深空青霓虹配色與四維選項卡片。
- **語音引擎**：改用 `edge-tts` 線上合成並快取 MP3 至 Android App 專屬快取目錄，透過 `flet-audio` 原生播放。
- **題庫持久化**：首次啟動自動將內建 `assets/vocab_60.db` 複製到手機持久化資料夾（`FLET_APP_STORAGE_DATA`），答錯加權與 2～4 題短期記憶重測機制完全保留。
- **TXT 匯入**：改用手機原生檔案選擇器，支援多選 `.txt` 檔案匯入/更新題庫。

---

## 如何產生 APK 安裝檔

### 方法一：使用 GitHub Actions 免費雲端打包（推薦，免安裝 Android SDK）
1. 在 GitHub 建立一個新的 Repository（公開或私人皆可）。
2. 將本資料夾內的所有檔案（包含隱藏資料夾 `.github`）上傳至該 Repository 的 `main` 分支。
3. 點擊 GitHub 頁面上的 **Actions** 分頁，等待 `Build Android APK` 執行完成（約 10～15 分鐘）。
4. 完成後在該次執行的最下方 **Artifacts** 區塊下載 `neural-vocab-hud-apk.zip`，解壓縮即可取得 `.apk`（一般手機請安裝 `app-arm64-v8a-release.apk`）傳到手機安裝。

### 方法二：在自己的電腦本機打包
若電腦已安裝 Python 3.11+、JDK 17、Flutter 與 Android SDK：
```bash
pip install "flet[all]>=1.0.0"
flet build apk --split-per-abi
```
編譯完成的 APK 會出現在 `build/apk/` 目錄下。

### 本機測試執行
```bash
pip install flet flet-audio edge-tts certifi
flet run
```
