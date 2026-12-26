Perubahan dari `app.py` ke arsitektur `docs.md` butuh pindah dari model *stateless per-request* ke *single-worker stateful Playwright*.

### Saran Arsitektur (Minimal, Tetap Stdlib)

1. **Playwright Worker Thread (`queue.Queue`)**
   - Sekarang `handle_scrape` dan `handle_linkedin_apply` panggil `sync_playwright()` di thread `ThreadingHTTPServer`. Ini akan crash atau putus saat sesi interaktif lintas request.
   - Jalankan **1 daemon worker thread** yang pegang 1 instance `sync_playwright()` + `browser`.
   - Semua handler HTTP (`scrape`, `linkedin-apply`, `sessions/*`) kirim task ke `queue.Queue` dan tunggu hasil lewat `queue.Queue(maxsize=1)` per request.

2. **Session Store In-Memory (Hanya di Worker Thread)**
   - Simpan `sessions: dict[str, Session]` di dalam worker thread (tidak perlu lock tambahan karena akses tunggal dari worker).
   - Tiap sesi pegang: `context`, `page`, `target_cookies`, `last_active`.
   - Tambah **TTL cleanup** (misal 5–10 menit idle) di loop worker agar `context` tidak bocor di Cloud Run jika user tutup web perantara sebelum selesai.

3. **Kontrak Endpoint Baru & Penyesuaian**
   - `POST /sessions/start`:
     - Input: `url`, `target_cookies`, opsional `cookies` (untuk Fase 3 re-auth), `viewport`/`timeout_ms`.
     - Jika `cookies` dikirim, inject ke `context` sebelum `page.goto(url)`.
     - Ambil screenshot (`jpeg` quality ~75 agar payload ringan di Telegram/web) → return `{ok, session_id, done: false, screenshot_b64, final_url}` (atau langsung `done: true` jika `target_cookies` sudah ada).
   - `POST /sessions/{id}/action`:
     - Replay aksi di `page`: `type` (click/focus + fill/keyboard), `click` (x, y), `pointer_trace` (`mouse.move` → `mouse.down` → iterasi koordinat → `mouse.up` untuk slider CAPTCHA).
     - Cek `context.cookies()`. Jika semua `target_cookies` ada → return `{ok: true, done: true, cookies: {...}}`, lalu tutup `context` dan hapus sesi. Jika belum → screenshot baru + `done: false`.
   - `POST /scrape`:
     - Tambah `scroll_steps` (loop `window.scrollBy` + jeda singkat) untuk Shopee Stage 1.
     - Normalisasi `cookies`: dukung `dict` `{name: value}` (hasil Fase 1) maupun `list[dict]` (format Playwright).
     - Pastikan `final_url` selalu akurat (opsional tambah `needs_verification: bool` jika ada `"verify"` / `"checkpoint"`).
   - **Keamanan:** `Handler.log_message` sudah aman; pastikan `except` block tidak mencetak payload `/sessions/{id}/action` maupun `cookies`.

---

### Tahap Kerja & Uji Bertahap

Setiap tahap diuji lokal pakai `unittest` + HTML server lokal (`http.server` / `data:` URL) supaya deterministik tanpa kena blokir jaringan/anti-bot.

- **Tahap 1: Worker Queue & Refactor Eksisting**
  - Pindahkan `sync_playwright()` ke 1 worker thread dengan `queue.Queue`.
  - Arahkan `handle_scrape` dan `handle_linkedin_apply` lewat queue.
  - **Uji:** `/health`, `/scrape` ke halaman lokal, dan 2–3 request paralel untuk pastikan tidak ada error thread Playwright.

- **Tahap 2: Screenshot Relay (`/sessions/start` & `/sessions/{id}/action`)**
  - Implementasi lifecycle sesi, replay `click`/`type`/`pointer_trace`, ekstraksi `target_cookies`, dan TTL cleanup.
  - **Uji:**
    1. Halaman login lokal yang set cookie via JS/form submit → tes `start` → `type` → `click` → verifikasi `done: true` + `cookies` kembali + sesi terhapus.
    2. Halaman slider lokal → tes `pointer_trace` ubah posisi elemen.
    3. Tes TTL expired → request ke `session_id` lama return `404`.

- **Tahap 3: Penyesuaian Fase 2 & Fase 3 (`/scrape`)**
  - Tambah `scroll_steps` dan normalisasi format `cookies` (`dict` vs `list`).
  - **Uji:** Halaman lokal tinggi untuk verifikasi posisi scroll bertambah sesuai `scroll_steps`; inject cookie format `dict` terbaca di server lokal; simulasi redirect `/checkpoint` → lanjut `/sessions/start` dengan `cookies` lama.

- **Tahap 4: Hardening & Verifikasi Akhir**
  - Validasi error handling (timeout, invalid `session_id`, invalid action type) dan pastikan tidak ada secret leak di stdout.
  - **Uji:** Jalankan server dan test end-to-end dengan script Python / `curl` pada seluruh flow Fase 1 → 2 → 3.

---

### Arsitektur File (Minimal Modular)
browser-runner/
├── app.py          # Entry point HTTP server & routing
├── worker.py       # Playwright worker thread, queue, & session store
├── tasks.py        # Logika scrape, linkedin_apply, & session relay
├── test_app.py     # Unit + integration test lokal (unittest)
└── Dockerfile      # Update COPY jika dipecah jadi multi-file