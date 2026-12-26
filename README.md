# MiniLyric

**MiniLyric** adalah ekstensi Firefox (Manifest V3) yang menampilkan overlay lirik melayang (*floating lyrics*) secara *real-time* di **YouTube** dan **YouTube Music**.

## Fitur Utama

- **Deteksi Lagu Otomatis & Dukungan SPA**: Mendeteksi judul dan artis dari YouTube maupun YouTube Music secara otomatis, termasuk saat berpindah video/lagu tanpa *reload* halaman (*Single Page Application*).
- **Lirik Tersinkronisasi (`.lrc`) via LRCLIB**: Mengambil lirik *synced* maupun *plain* secara gratis dari [LRCLIB](https://lrclib.net/) tanpa memerlukan API key.
- **Fallback Lirik YouTube Music**: Jika lirik tidak ditemukan di LRCLIB, ekstensi dapat membaca tab *Lyrics* bawaan YouTube Music sebagai cadangan.
- **Pencarian Manual & Load/Paste `.lrc`**: Cari lirik secara manual berdasarkan kata kunci, unggah file `.lrc`/`.txt`, atau tempel (*paste*) teks lirik langsung dari panel overlay.
- **Overlay Draggable & Resizable**: Posisi jendela overlay dapat digeser melalui *header* dan ukurannya dapat diubah melalui sudut kanan bawah (terisolasi dengan Shadow DOM agar tampilan tidak bentrok dengan CSS situs).
- **Kontrol Sinkronisasi & Tampilan**: Penyesuaian *time offset* (`-0.5s`, `-0.1s`, `+0.1s`, `+0.5s`, dan reset `0s`), pengaturan transparansi (*opacity* 35%–100%), ukuran huruf (*font size* 12px–26px), serta klik baris lirik untuk melompat ke waktu tersebut.
- **Toolbar Popup**: Menampilkan status platform aktif, judul & artis lagu, sumber lirik, tombol tampilkan/sembunyikan overlay (*Show/Hide Overlay*), serta reset posisi & ukuran.

## Instalasi di Firefox

Ekstensi ini ditujukan untuk Firefox (minimal versi `109.0`). Untuk memuatnya secara sementara:

1. Buka Firefox dan kunjungi `about:debugging#/runtime/this-firefox`.
2. Klik menu **This Firefox** di sisi kiri.
3. Klik tombol **Load Temporary Add-on...**.
4. Pilih file `manifest.json` di dalam folder proyek `MiniLyric`.

## Cara Penggunaan

### Kontrol di Overlay
- **Geser & Ubah Ukuran**: Seret bagian *header* overlay untuk memindahkan posisi, dan seret sudut kanan bawah untuk mengubah ukuran.
- **🔍 (Search Lyrics)**: Membuka panel pencarian manual ke LRCLIB.
- **📄 (Load / Paste .lrc)**: Membuka panel untuk mengunggah file `.lrc`/`.txt`, menempel lirik manual, atau mengembalikan ke lirik bawaan (*Reset Track*).
- **⚙ (Settings)**: Mengatur *Opacity*, *Font Size*, dan mereset posisi & ukuran overlay (*Reset Position & Size*).
- **— (Minimize)** & **✕ (Hide Overlay)**: Mengecilkan overlay menjadi bar ringkas atau menyembunyikannya.
- **Time Offset (`-0.5`, `-0.1`, `+0.1`, `+0.5`, `0s`)**: Menyesuaikan sinkronisasi waktu lirik di bagian bawah overlay.

### Popup Toolbar
Klik ikon **MiniLyric** di toolbar Firefox saat membuka tab YouTube atau YouTube Music untuk melihat info lagu yang sedang diputar, sumber lirik, menampilkan/menyembunyikan overlay, atau mereset posisi & ukuran overlay.

## Struktur File

```text
MiniLyric/
├── manifest.json       # Konfigurasi ekstensi Firefox Manifest V3 & izin host
├── background.js       # Service/background script untuk fetch API LRCLIB & cache
├── content.js          # Deteksi lagu, sinkronisasi playback, & UI overlay (Shadow DOM)
├── overlay.css         # Gaya tampilan overlay lirik
├── lrc-parser.js       # Parser format .lrc & pencarian baris aktif (binary search)
├── lrc-parser.test.js  # Unit test untuk lrc-parser.js
├── popup.html          # Antarmuka popup toolbar
├── popup.js            # Logika komunikasi popup dengan tab aktif
└── icons/              # Ikon ekstensi (48px & 96px)
```

## Menjalankan Unit Test

Pastikan Node.js terpasang, lalu jalankan perintah berikut di direktori proyek:

```bash
node --test lrc-parser.test.js
```

---

## MiniLyric Desktop (Linux)

**MiniLyric Desktop** adalah aplikasi desktop *native* Linux berbasis **Python 3**, **GTK 3**, dan **MPRIS2 D-Bus** yang menampilkan overlay lirik melayang (*frameless*), *always-on-top* di atas semua aplikasi, serta otomatis menjadi transparan saat *idle* (tidak sedang di-*hover*).

### Cara Menjalankan

Pastikan dependensi Python/GTK (`PyGObject` / `gi`, `dbus-python`, `requests`, `pycairo`) sudah terpasang, lalu jalankan dari direktori proyek:

```bash
./desktop/run.sh
```

Atau langsung menggunakan Python 3:

```bash
python3 desktop/main.py
```

### Fitur Utama & Kontrol

- **Deteksi Lagu Otomatis via MPRIS2**: Membaca metadata dan posisi pemutaran lagu secara otomatis dari pemutar media yang mendukung MPRIS2 D-Bus (seperti Firefox, Chrome, Spotify, VLC, dan lainnya).
- **Mode Transparan saat Idle**: Latar dan kontrol jendela otomatis menghilang (transparan) saat kursor tidak berada di atas overlay, sehingga hanya teks lirik yang terlihat.
- **Geser & Ubah Ukuran (*Drag & Resize*)**: Seret area *header* (`⋮⋮`) untuk memindahkan posisi jendela, dan seret sudut kanan bawah (`◢`) untuk mengubah ukuran.
- **Kontrol Sinkronisasi & Seek**:
  - Atur *time offset* langsung di *footer* (`-0.5s`, `-0.1s`, `+0.1s`, `+0.5s`, serta klik nilai offset untuk reset ke `0s`).
  - Klik baris lirik tersinkronisasi untuk melompat (*seek*) ke waktu tersebut (jika pemutar media mendukung seek via MPRIS2).
- **Pencarian Manual & Load/Paste `.lrc`**:
  - **🔍 (Search Manual)**: Cari lirik secara manual dari LRCLIB.
  - **📄 (Load / Paste `.lrc`)**: Muat file `.lrc`/`.txt` atau tempel teks lirik secara langsung.
- **⚙ (Settings)**: Atur **Opacity**, **Font Size**, dan status **Always on Top**.
- **Lokasi Config & Cache**:
  - Konfigurasi: `~/.config/minilyric-desktop/config.json` (mengikuti `$XDG_CONFIG_HOME` jika disetel).
  - Cache lirik: `~/.cache/minilyric-desktop/` (mengikuti `$XDG_CACHE_HOME` jika disetel).

### Menjalankan Unit Test Desktop

```bash
python3 -m unittest discover -s desktop -p "test_*.py" -v
```
