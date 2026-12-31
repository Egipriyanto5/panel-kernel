# Panel Kernel BARU (minimal)

Panel tugas pr.social (follow + like) dengan aksi Instagram di
**Kernel cloud browser** (api.onkernel.com) — adaptasi Panel Steel
Egi sesudah akun Steel suspended 26 Des 2026. Perilaku panel sama
(cap bebas diatur di Setting, bawaan 25/jam, 0=tanpa cap;
 jeda 2 menit, pacing POST 4 detik, stagger
15 detik, tab Feedback/Suspend/STOP-LOGOUT, Auto WD >$0,10);
lapisan browser diganti Kernel:

- Plan Free: kredit $5/bulan, **5 browser bersamaan per API key**,
  headless ±$0,06/jam. Paralel bawaan 5.
- Browser dibuat per tugas lalu **dihapus** (standby Kernel tidak
  ditagih tapi tetap makan slot concurrency). Profil login per
  akun tersimpan di Kernel (`save_changes`), full cookie IG
  di-inject sekali per profile+key.
- API key diisi sendiri di Setting kotak
  `<<< ISI API KEY KERNEL DI SINI, 1 KEY PER BARIS >>>`.
  Rotate otomatis maks browser/key (Setting, bawaan 5): key
  penuh/kredit habis pindah key, tugas sama dilanjut.
- Proxy sendiri (custom) ditolak plan Free Kernel — bawaan mati,
  pakai proxy bawaan Kernel + challenge handling (bisa dimatikan
  di Setting jadi direct). Proxy custom http/https jalan di plan
  yang mengizinkan.
- Import backup Panel Steel lama bisa: akun+cookie masuk, API key
  & profile Steel dibuang, paralel diturunkan ke 5.
- Tab Biaya Kernel = estimasi durasi browser aktif x tarif
  headless docs; angka pasti di dashboard.onkernel.com.
- Belum live: tes 1 akun tumbal dulu dengan API key sendiri.

## Yang diperbaiki: timeout koneksi browser

Di `kernel_browser.py`:

- Timeout eksplisit per tahap: create session (30 dtk), connect
  CDP (30 dtk), goto halaman (45 dtk), tunggu tombol (15 dtk),
  klik (5 dtk).
- Retry maks **2x** dengan backoff 3 lalu 8 detik, **hanya** kalau
  timeout/error koneksi terjadi **sebelum klik** (create/connect/
  goto/tunggu tombol).
- Klik yang sudah dicoba tapi hasilnya tidak pasti (*uncertain*)
  **tidak pernah di-retry/diklik ulang**; tugasnya ditandai pending
  uncertain dan tidak diambil lagi.
- Session Kernel tetap standby antar tugas; tidak DELETE tiap percobaan.
- Info error jelas tahapnya, mis. `timeout di tahap goto — gagal
  sesudah 3 percobaan, klik belum terjadi`.
- Klasifikasi sederhana: blank / login / challenge (suspend) /
  feedback / proxy gagal / rate limit.
- Profile Kernel per akun dipakai ulang, proxy rotate
  kalau diisi, User-Agent per akun konsisten.

Timeout tidak bisa hilang 100% (jaringan/Kernel/IG di luar kendali
panel) — sekarang ditangani retry + log jelas, bukan macet diam.

## Aturan main

- pr.social lewat API HTTP cookie: ambil tugas `GET /api/cabinet/tasks/list?sort=reward&p=N&net=instagram`, `POST /api/tasks/{id}/start`, follow/like Instagram tetap browser Kernel session tetap per akun, lalu `POST /api/tasks/{id}/api-check` (cancel bila klik IG gagal sebelum klik). Start gagal = IG tidak diklik. Api-check found/approved/done/ok = sukses; queued/pending_review/wait = terkirim ditinjau (sukses terkirim). Jalur web pr.social (scrape/klik tombol) tidak dipakai.
- Pacing POST pr.social **4 detik antar start/api-check global**
  (migrasi sekali dari 1 detik; panel lama 11 akun jeda 6 menit
  tidak kena Too many requests, panel baru 22 akun jeda 2 menit
  pacing 1 detik terlalu rapat dari IP VPS yang sama). GET daftar
  tugas single-flight + cache 45 detik antar akun, wallet tidak
  di-fetch tiap tugas sukses (saldo <2 menit dipakai). Backoff
  Too many requests **per akun**: yang kena 429 cuma akun itu
  istirahat 60 detik (kena lagi sesudah habis naik 120/300/600,
  reset saat start akun itu sukses), akun lain jalan terus —
  bukan jeda global, bukan suspend. Tidak diperpanjang request
  in-flight akun yang sama. Circuit breaker error start juga
  per akun. Pacing POST global di atas tetap jalan. Stagger
  Jalankan Semua tetap 15 detik/akun.
- Rotate API key Kernel otomatis maks browser/key sesuai
  Setting (maks 5 akun/key); key penuh/kredit habis berhenti di key tetap itu, tidak rotate ke key
  berikutnya, tugas yang sama dilanjut tidak di-skip.
- Cap **bebas diatur pengguna** (bawaan **10/jam + 240/24 jam**,
  0 = tanpa cap, tidak dikunci maks), jeda **2 menit** (Setting;
  25 follow/jam dari kuota screenshot). **Session Kernel tetap standby antar tugas** (tidak makan
  slot), profil login tersimpan untuk tugas berikutnya.
- Paralel bawaan **5** akun (plan Free, 1 API key cukup), stagger **15 detik**
  antar akun saat Jalankan Semua, jangan serentak (keputusan Egi).
  **Proxy opsional, bawaan MATI** — coba tanpa proxy dulu
  (keputusan Egi 26 Des, sticky/rotate bermasalah terus); kalau
  dinyalakan di Setting, cek proxy sebelum claim (gagal = akun
  dijeda, tugas tidak di-claim, tombol CEK PROXY per akun/semua).
  Pacing global
  fetch+start pr.social default 1 detik antar request (0=mati),
  semaphore sebelum claim, blacklist tugas persisten, profile
  Kernel recover per API key, log error berulang digrup.
- **Feedback**: parkir, berhenti total sampai cooldown habis,
  lalu **COBA LAGI manual** (1x recheck). Tidak ada auto-recheck.
- **Suspend/challenge**: langsung pindah tab **Suspend** + **STOP
  total** (worker berhenti, tidak auto-restart, tidak ikut
  Jalankan Semua), recheck manual saja.
  429 bukan suspend (istirahat 6 jam).
- Semua tugas follow+like IG valid boleh diambil berapa pun sisa (`left`)-nya (filter left>500 dihapus 27 Des); cari s.d. 25 halaman (cache 45 dtk antar akun) kalau halaman awal habis oleh tugas yang sudah dikerjakan/diblokir. Kartu **Q review** = submitted nunggu review (kedaluwarsa 2 jam), bukan antrean belum dikerjakan.
- **Auto WD** OFF saat instalasi, upgrade dari versi lama, pemulihan dari `.bak`,
  reset dan impor yang menyertakan pengaturan. Simpan pilihan via Setting →
  Dompet & Biaya Kernel → Auto WD → SIMPAN SETTING. Konfirmasi untuk ON.
  Pilihan tersimpan bertahan saat restart normal. Header menunjukkan status
  tersimpan, bukan draf. OFF tidak membatalkan permintaan yang sudah diproses
  dan tidak memblokir tombol manual Tarik Saldo.
- Saat ON, saldo > $0.10 dapat ditarik otomatis ke wallet USDT BEP20 terdaftar
  meski sistem berhenti. Saldo terbaru wajib valid. Jika hasil WD tidak jelas,
  periksa riwayat di layanan sebelum tindakan lanjutan. Penurunan saldo tidak
  membebaskan status unknown secara otomatis.
- Status panel dimuat tiap 5 detik saat tab terlihat. Ini bukan permintaan saldo
  langsung ke layanan. Untuk itu gunakan PERBARUI SEMUA SALDO saat Auto WD OFF.
  Sebelum upgrade, hentikan versi lama dan cadangkan seluruh folder data terpisah.
- State `data/state.json` tulis atomik (tmp+rename) + backup `.bak`.

## Cara pasang

```bash
unzip panel-kernel.zip && cd panel-kernel
bash install.sh
```

Installer minta buat password dashboard (min 12 karakter), lalu
jalan via Docker kalau ada, selain itu venv + systemd/manual.
Update: jalankan `bash install.sh` lagi — `.env` dan `data/`
tidak ditimpa.

Dashboard bind **0.0.0.0:18084** publik (keputusan Egi): buka
http://IP-VPS:18084, login password dashboard. Jangan sebar
IP+password.

## Isi API key Kernel (wajib, sekali)

1. Ambil API key di dashboard **kernel.dev → API Keys**.
2. Panel Kernel → **Setting** → kotak
   `<<< ISI API KEY KERNEL DI SINI >>>` → **SIMPAN SETTING**.
3. Kotak kosong lagi sesudah tersimpan itu normal; key tidak
   pernah ditampilkan ulang. Jangan kirim key lewat chat.

## Tambah akun

Tab **Akun → Tambah / Perbaiki Akun**: username IG, cookie
pr.social (export cookie-editor JSON, harus ada `token` + `kd`),
lalu **FULL COOKIE IG JSON** (disarankan): export cookie-editor
dari `instagram.com` saat sudah login, tempel **semua** cookie-nya
(`sessionid`, `ds_user_id`, `csrftoken`, `mid`, `ig_did`, `datr`,
dst) di kotak `<<< TEMPEL FULL COOKIE IG JSON DI SINI >>>`.
Semua cookie itu di-inject **sekali** ke profile Kernel tetap per
akun; sesi berikutnya profile yang sama dipakai dan cookie di
profile dipakai apa adanya — **sessionid tidak di-reinject tiap
sesi** (inject lagi hanya kalau profile baru/kosong atau cookie
diganti). Sessionid saja tetap diterima sebagai fallback.
Simpan, lalu **JALANKAN** per akun / **JALANKAN SEMUA**.
STOP per akun / semua (dengan konfirmasi) juga ada.
Import backup dari panel lama: Setting → Backup → IMPORT
(file export lama format `accounts` diterima; API key Kernel &
password proxy lama tidak ikut dan harus diisi ulang di Setting).

## Tab dashboard

- **Akun / Feedback / Suspend** — card akun, Jalankan/Stop,
  COBA LAGI (recheck manual), Ganti IP, Reset Parkir, Hapus.
- **Log WD** — catatan withdraw otomatis.
- **Riwayat** — filter Semua/Sukses/Error/Feedback/Suspend/WD/Sistem; tombol **RESET RIWAYAT** menghapus log riwayat saja (akun/setting/saldo/Log WD tetap). Sisa target kartu = cap 24 jam − tugas 24 jam (akun baru mulai = cap penuh).
- **Biaya Kernel** — sesi + `creditsUsed` tercatat per akun dan
  sisa perkiraan dari saldo Wallet yang diisi manual. Saldo total
  Kernel hanya ada di dashboard kernel.dev (Wallet); API tidak bisa
  baca saldo total, jadi angka sisa adalah perkiraan, bukan pasti.
- **Setting** — API key, paralel/cap/jeda, Auto WD, proxy rotate,
  saldo Wallet manual, backup export/import.

## Keamanan singkat

- `data/` berisi cookie pr.social, full cookie IG/sessionid, API key Kernel,
  password proxy. **Jangan kirim folder `data/` atau `.env`.**
  Zip rilis tidak mengandung keduanya.
- Jangan jalankan akun yang sama bersamaan di panel lain
  (dobel follow, cap jebol).
- File export backup = akses login akun; simpan aman.

## File

| File | Isi |
|---|---|
| `engine.py` | Worker, cap/jeda, parkir, Auto WD, store |
| `kernel_browser.py` | Session Kernel + timeout/retry + klik |
| `dashboard.py` | Dashboard web (stdlib saja) |
| `test_panel.py` | Test mock: `python3 test_panel.py` |
| `install.sh` | Installer sederhana |

Catatan: Playwright hanya `connect_over_cdp` ke browser Kernel,
tidak perlu download Chromium lokal.

## v2: setting dari PR Automation Render

Ditambah setting timing pr.social/IG (timeout login/request,
tunggu tombol Follow/Like terpisah, jeda lapor, batas cek status,
retry sebelum klik), jenis tugas Follow/Like, mode akun
Satu/Bergantian/Bersamaan (paralel maks 50), kuota
token-bucket opsional (bawaan mati, refill aman 10/jam), tahan
tugas + jeda aman, istirahat Action Block + lanjut otomatis,
hemat media, auto-start/auto-restart, batas log, reset setting,
tab Dompet, kartu penghasilan/follow/like hari ini (tanpa unfollow)
terjadwal + whitelist (bawaan MATI, belum terbukti live; hanya
follow hasil panel ini umur >24 jam). Surfing hanya setting,
belum aktif live. Abaikan pembatasan IG, Upstash, dan Kernel
sengaja tidak diterapkan. Detail + tabel perbandingan ada di
LAPORAN-panel-kernel-v2.md.

## Ikatan API key permanen

Akun diikat sekali ke 1 API key Kernel, maks 5 akun/key termasuk
berhenti/feedback/suspend/logout. Re-run, Jalan Ulang, restart
panel, simpan Setting, dan update cookie tidak memindah key.
Tidak ada rotate/fallback: key cap/error/hilang dari stok =
akun menunggu dengan status jelas, tidak ambil jatah key lain.
Semua key penuh 5 akun = akun baru belum terikat dan tidak jalan.
Tambah key baru di Setting (kotak tambah, key lama tetap; ganti
total hanya bila dicentang) lalu akun belum terikat otomatis
terikat ke key longgar. Pindah key hanya manual per akun
(tombol **PINDAH API KEY**, isi nomor tujuan, slot tujuan dicek
<5, session lama dilepas, tercatat di Riwayat). Sesudah pindah,
profil di org key baru kosong: akun login-manual harus
**LOGIN IG MANUAL** lagi sebelum jalan.

Saldo/pemakaian per API key tidak ditampilkan karena Kernel tidak
menyediakannya. Tab Biaya Kernel menampilkan slot ikatan per key
(n/5 + daftar akun) + status kredit/cap organisasi dari
`GET /org/usage` (cache 5 menit, diambil di thread latar):
credit balance nol + net spend >0 = kredit organisasi habis,
spending cap reached / session baru 403 = cek cap/saldo,
503 billing_unavailable = sementara tidak tersedia, bukan nol.
Key asli tidak pernah tampil di dashboard/log/status; yang tampil
hanya nomor slot + status organisasi.

## Login IG manual (Live View Kernel)

Akun tanpa cookie/sessionid IG bisa login langsung di browser
Kernel: tekan **LOGIN IG MANUAL** di kartu akun, tab Live View
kendali terbuka ke halaman login Instagram, login di sana, lalu
balik ke panel dan tekan **SELESAI LOGIN & TUTUP BROWSER**.
Browser manual ditutup (session dihapus) supaya tidak makan
biaya/slot; login tersimpan di profil Kernel akun itu
(`save_changes`), jadi tugas berikutnya membuat session baru
dari profil yang sudah login tanpa cookie. Selama mode manual
worker akun itu pause. Kartu akun menampilkan berapa lama
browser manual sudah terbuka — tutup sesudah login. Menutup tab
Live View saja tidak mengakhiri mode manual. Bila profil/sesi IG
kedaluwarsa, login manual lagi.

Sebelum halaman login dibuka, data situs Instagram lama di
session manual akun itu dibersihkan menyeluruh (cookie, local/
session storage, cache, IndexedDB, service workers kedua origin
instagram.com, plus seluruh cookie/cache browser manual itu —
profil Kernel per akun ini memang khusus akun IG tersebut, jadi
pembersihan ini hanya menyentuh session manual akun itu, bukan
akun lain). Panel menampilkan berapa cookie IG terhapus/tersisa
(angka saja). Consent redirect loop
(`ERR_TOO_MANY_REDIRECTS`) ternyata tetap bisa terjadi di
www.instagram.com walau data sudah bersih (kemungkinan bentrok
IP/region browser Kernel), jadi navigasi login manual mencoba
beberapa alamat masuk berurutan — www, m.instagram.com, www
`?hl=en`, lalu beranda instagram.com — sampai form login atau
tombol Log in benar-benar tampil; panel menyebut alamat yang
berhasil. Panel tidak mengisi form dan tidak mengklik Log
in/Sign up; login tetap manual oleh pengguna. Bila semua alamat
gagal, Live View tetap dibuka dengan saran mengetik
m.instagram.com/accounts/login/ manual di address bar.

Session LOGIN IG MANUAL dibuat dengan **koneksi direct, tanpa
proxy bawaan Kernel dan tanpa challenge handling**, kecuali
proxy custom sendiri dinyalakan di Setting (maka proxy custom
itu yang dipakai). Alasannya: consent Instagram
(`user_cookie_choice`) muter `ERR_TOO_MANY_REDIRECTS` di
proxy bawaan/challenge handling — tetap loop sesudah data
situs dibersihkan total, empat alamat cadangan dicoba, dan API
key diganti baru, jadi bukan cookie lama dan bukan key. Panel
menyebut jalur yang dipakai ("koneksi direct" / "proxy
custom") di info LOGIN IG MANUAL. Session tugas otomatis tidak
berubah: tetap mengikuti Setting proxy bawaan/challenge
handling. Bukti akhir tetap tes di HP pengguna sesudah update:
halaman login Instagram tampil di Live View tanpa redirect
loop.

## Pakai cookie IG: default OFF (login manual saja)

Sejak 31 Des 2026 setting **Pakai cookie IG** di Setting →
Instagram / Kernel default **OFF**, termasuk migrasi data lama
yang belum punya setting ini. Saat OFF cookie/sessionid IG yang
tersimpan **tidak dihapus tapi tidak di-inject/dipakai**; akun
hanya jalan sesudah LOGIN IG MANUAL, akun yang belum login
manual berhenti dengan status "Belum login manual — tap LOGIN
IG MANUAL" dan tidak mengambil tugas. Tambah/impor akun tanpa
cookie IG diterima, cookie impor tersimpan. Centang **Pakai
cookie IG** lalu SIMPAN SETTING untuk menyalakan lagi perilaku
lama (inject full cookie sekali ke profil).
