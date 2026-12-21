# 檔案職人工具箱（FilesTools）

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](LICENSE)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6.svg)](#系統需求)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](#系統需求)

專為日常使用設計的繁體中文 **本機檔案處理工具箱**，整合 **PDF 編輯工具**、**Filee 萬用轉檔引擎** 與 **YouTube 下載器**。所有本機檔案皆於電腦直接處理，絕不上傳任何外部雲端伺服器。

---

## 功能一覽

### 通用工具
- **🔄 萬用檔案轉檔（由 [Filee](https://github.com/KnifeLemon/Filee) 驅動）**
  - 支援 **250+ 種格式** 轉換（如 `MOV → MP4`、`HEIC → JPG`、Office 文件、音訊、圖片、電子書等）。
  - 支援大檔案串流暫存與即時 SSE 進度條，避免撐爆記憶體。
  - 支援兩種輸出模式：
    - **瀏覽器下載**：單檔直接下載、多檔自動打包 ZIP。
    - **直接存到本機資料夾**：免打包 ZIP、同名自動加 `_1`/`_2` 編號不覆蓋，完成後可一鍵開啟資料夾。
  - 首次使用若尚未安裝 Filee，網頁介面提供 **一鍵下載官方 Portable 版**，也可自行透過 `winget install KnifeLemon.Filee` 安裝。
- **▶️ YouTube 下載（由 [yt-dlp](https://github.com/yt-dlp/yt-dlp) + 內建 FFmpeg 驅動）**
  - 支援 **最高畫質 MP4**、**1080p MP4** 與 **純音訊 MP3（192k）**。
  - 自動偵測播放清單連結（`list=`），可自由勾選下載整個清單或僅下載單支影片。
  - 支援即時進度條、速度／剩餘時間顯示、中途取消與網頁端一鍵更新 `yt-dlp`。
  - 預設下載至使用者 `Downloads` 資料夾，可自訂輸出路徑；若於專案根目錄放置 `cookie.txt` 將自動啟用。

### PDF 工具
- **📑 合併 PDF**：拖曳加入多份 PDF，支援首頁縮圖預覽與拖曳調整順序，一鍵合併。
- **✂️ 拆分 / 擷取頁面**：自動產生逐頁縮圖，支援直接點選（含 `Shift` 連續選取）、奇偶頁快選，並與頁碼範圍（如 `1-3, 5, 8-10`）即時雙向同步；可輸出單一 PDF 或每頁獨立檔案打包成 ZIP。
- **🔓 解除密碼**：自動偵測加密類型——權限鎖定（禁止列印／複製）免密碼即可一鍵解除；開啟密碼輸入後即可永久移除。
- **🗜️ 壓縮 PDF**：提供「輕度（高畫質）／平衡（推薦）／極致（最小體積）」三檔智慧壓縮，保留文字清晰度並即時顯示壓縮前後大小與節省比例。
- **🖼️ 照片轉 PDF**：支援 JPG / PNG / WEBP / BMP / TIFF，自動修正手機 EXIF 方向，支援拖曳排序、單張 90° 旋轉，以及 A4 / 自動符合 / Letter 排版與邊距設定。

---

## 系統需求

- **作業系統**：Windows 10 / 11（目前版本使用 Windows 原生資料夾選擇視窗、File Explorer 開啟與 Filee Windows Portable 版）
- **Python**：Python 3.10 或以上版本（安裝時請勾選 `Add Python to PATH`）

---

## 快速安裝與啟動

### 方式一：一鍵啟動（推薦）

1. 下載或 Clone 本專案：
   ```powershell
   git clone https://github.com/<your-username>/FilesTools.git
   cd FilesTools
   ```
2. 雙擊資料夾內的 **`start.bat`**。
   - 首次執行會自動建立 `.venv` 虛擬環境並安裝 `requirements.txt` 套件。
   - 啟動完成後會自動開啟瀏覽器（預設 `http://127.0.0.1:8765`）。
3. （選用）雙擊 **`create_shortcut.bat`** 可在桌面建立「檔案職人工具箱」捷徑與圖示。

### 方式二：手動於終端機啟動

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

---

## 環境變數設定（選用）

| 變數名稱 | 預設值 | 說明 |
| --- | --- | --- |
| `FILETOOLS_PORT` | `8765` | 指定本機服務埠號（若被占用會自動往後遞增尋找可用埠號；相容舊名 `PDFTOOLS_PORT`） |
| `FILETOOLS_NO_BROWSER` | `0` | 設為 `1` 時啟動不自動開啟瀏覽器（相容舊名 `PDFTOOLS_NO_BROWSER`） |

---

## 安全性與隱私說明

- 本機服務僅監聽 `127.0.0.1`，不對外網開放。
- 內建本機 `Host` 與跨站 `Origin` / `Referer` 檢查，防範 DNS Rebinding 與跨站請求攻擊。
- 轉檔暫存檔於每項檔案處理完成後即時釋放，且關閉服務時會自動中止背景轉檔子行程並清理暫存目錄。

---

## 執行測試

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## 專案結構

```text
FilesTools/
├── app.py                  # FastAPI 後端與 PDF / 轉檔 / YouTube API 路由
├── convert_jobs.py         # 萬用轉檔非同步任務管理、SSE 推播與暫存清理
├── filee_service.py        # Filee CLI 偵測、Portable 一鍵下載與轉檔呼叫
├── yt_service.py           # yt-dlp / imageio-ffmpeg 下載封裝與更新
├── yt_jobs.py              # YouTube 下載非同步任務管理、SSE 推播與取消
├── local_fs.py             # Windows 本機資料夾驗證、選取視窗與 Explorer 開啟
├── create_shortcut.py      # 產生 app.ico 與 Windows 桌面捷徑
├── start.bat               # Windows 一鍵初始化並啟動工具箱
├── create_shortcut.bat     # Windows 建立桌面捷徑腳本
├── static/                 # 前端介面（HTML / CSS / Vanilla JS）
│   ├── index.html
│   ├── style.css
│   ├── utils.js
│   ├── app.js
│   ├── convert.js
│   └── yt.js
├── tests/                  # 單元與整合測試
├── requirements.txt
├── LICENSE
└── README.md
```

---

## 致謝與第三方授權

本專案整合以下優秀的開源工具與套件：
- [Filee](https://github.com/KnifeLemon/Filee)（MIT License）— 萬用檔案轉檔引擎
- [yt-dlp](https://github.com/yt-dlp/yt-dlp)（Unlicense）— YouTube 影音下載核心
- [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg)（BSD-2-Clause）— 內建 FFmpeg 執行檔包裝
- [PyMuPDF](https://github.com/pymupdf/PyMuPDF)（AGPL-3.0）— PDF 解析、合併、拆分與壓縮
- [pikepdf](https://github.com/pikepdf/pikepdf)（MPL-2.0）— PDF 加密偵測與解密
- [FastAPI](https://github.com/fastapi/fastapi) / [Uvicorn](https://github.com/encode/uvicorn) / [Pillow](https://python-pillow.org/)

## 授權條款

本專案採用 **[GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE)** 授權發布。
