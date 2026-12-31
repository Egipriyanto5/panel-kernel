#!/usr/bin/env python3
"""Tes ikatan API key permanen + deteksi kredit organisasi.

Disalin dari panel-kernel-baru, disesuaikan panel Altare:
login IG manual tetap ada (guard PINDAH saat mode manual,
login manual reset sesudah pindah org), org_usage di-stub
supaya tes tidak menembak network."""
import pathlib, sys, tempfile, time
import engine as eng
import kernel_browser as kb

LULUS = 0
def cek(nama, ok):
    global LULUS
    assert ok, nama
    LULUS += 1
    print("OK", nama)

store = eng.Store(tempfile.mkdtemp())
store.settings["kernel_api_keys"] = ["key-satu", "key-dua"]
e = eng.Engine(store, wd_loop=False)
for i in range(11):
    store.accounts.append(eng.new_account(f"akun{i}"))
terikat, belum = e.ikat_semua_akun()
cek("10 terikat maks 5/key, 1 belum (semua penuh)",
    (terikat, belum) == (10, 1))
cek("akun belum terikat tidak jalan ambil jatah",
    e.acquire_key_akun("akun10") == "")
kid0 = store.find("akun0")["kernel_key_id"]
# key hilang dari stok: menunggu, tidak pindah
store.settings["kernel_api_keys"] = ["key-dua", "key-tiga"]
e.refresh_semaphore()
cek("key hilang: ikatan tidak berubah",
    store.find("akun0")["kernel_key_id"] == kid0)
cek("key hilang: acquire kosong (menunggu)",
    e.acquire_key_akun("akun0") == "")
hasil, _ = e._kernel_rotate("akun0", store.find("akun0"),
                            lambda k: {"status": "ok"})
cek("key hilang: status jelas menunggu",
    "hilang dari stok" in hasil["info"])
# update cookie tidak memindah
store.settings["kernel_api_keys"] = ["key-satu", "key-dua"]
e.add_account("akun0", "", "999:baru")
cek("update cookie tidak memindah key",
    store.find("akun0")["kernel_key_id"] == kid0)
# pindah manual: tujuan penuh ditolak, tujuan longgar bisa
cek("pindah manual ke key penuh ditolak",
    "penuh" in e.pindah_key_manual("akun10", 1))
store.accounts.remove(store.find("akun9"))
msg = e.pindah_key_manual("akun10", 2)
cek("pindah manual bisa + tercatat",
    "API key #2" in msg
    and store.find("akun10")["kernel_key_id"] == eng.kernel_key_id("key-dua"))
# org usage parsing
class Resp:
    def __init__(s, code, data): s.status_code, s._d = code, data
    def json(s): return s._d
orig = kb.requests.get
try:
    kb.requests.get = lambda *a, **k: Resp(200, {
        "credit_balance_usd": "0", "net_spend_usd": "1.25",
        "spending_cap": {"reached": False}, "as_of": "2026-12-29"})
    cek("credit 0 + net>0 = kredit_habis",
        kb.org_usage("dummy")["status"] == "kredit_habis")
    kb.requests.get = lambda *a, **k: Resp(200, {
        "credit_balance_usd": "3.5", "net_spend_usd": "0",
        "spending_cap": {"reached": True}})
    cek("cap reached = cap", kb.org_usage("dummy")["status"] == "cap")
    kb.requests.get = lambda *a, **k: Resp(
        503, {"code": "billing_unavailable"})
    cek("503 = tidak_tersedia bukan nol",
        kb.org_usage("dummy")["status"] == "tidak_tersedia")
finally:
    kb.requests.get = orig
cek("403 generik = ditolak403",
    kb._key_habis_pesan("forbidden", 403) == "ditolak403")
cek("insufficient_plan tetap bukan kredit",
    kb._key_habis_pesan("insufficient_plan upgrade", 403) == "")
# org_usage 403 (key project-scoped) = error scope, bukan kredit habis
try:
    kb.requests.get = lambda *a, **k: Resp(
        403, {"code": "forbidden", "message": "org scope required"})
    h403 = kb.org_usage("dummy")
    cek("org usage 403 = error, bukan kredit_habis",
        h403["status"] == "error" and "403" in h403["info"])
finally:
    kb.requests.get = orig
# public_status: stub org_usage, jangan tembak network dari tes
orig_org = kb.org_usage
kb.org_usage = lambda k: {"status": "ok",
                          "info": "Kredit organisasi masih ada",
                          "credit_balance": 3.5, "net_spend": 0,
                          "cap_reached": False, "as_of": "tes"}
try:
    e._org_usage_cache = {}
    pub = e.public_status()
    batas = time.time() + 5
    while (pub["kernel_key_slots"][0]["org_info"]
           .startswith("memeriksa") and time.time() < batas):
        time.sleep(0.05)
        pub = e.public_status()
finally:
    kb.org_usage = orig_org
cek("public slot tanpa key asli",
    pub["kernel_key_slots"][0]["slot"] == 1
    and "key-satu" not in str(pub) and "key-dua" not in str(pub))
cek("public slot n/5 + daftar akun + status organisasi",
    pub["kernel_key_slots"][0]["terisi"] == 5
    and pub["kernel_key_slots"][0]["maks"] == 5
    and len(pub["kernel_key_slots"][0]["akun"]) == 5
    and pub["kernel_key_slots"][0]["org_status"] == "ok")

# --- adaptasi Altare: pindah vs login manual, paksa diabaikan ---
store2 = eng.Store(tempfile.mkdtemp())
store2.settings["kernel_api_keys"] = ["key-A", "key-B"]
e2 = eng.Engine(store2, wd_loop=False)
for i in range(6):
    store2.accounts.append(eng.new_account(f"b{i}"))
e2.ikat_semua_akun()
b0, b1 = store2.find("b0"), store2.find("b1")
kid_b1 = b1["kernel_key_id"]
cek("paksa_baru diabaikan, ikatan tidak pindah",
    e2.ikat_akun_key(b1, paksa_baru=True)
    and b1["kernel_key_id"] == kid_b1)
e2.ikat_semua_akun(); e2.refresh_semaphore()
cek("re-run + simpan Setting (refresh) tidak memindah",
    b1["kernel_key_id"] == kid_b1)
b0["ig_login_manual"] = True
b0["kernel_session_id"] = "sess-lama"
msg = e2.pindah_key_manual("b0", 2)
cek("pindah: session lama dilepas + login manual reset + pesan",
    "API key #2" in msg and "LOGIN IG MANUAL lagi" in msg
    and b0["kernel_session_id"] == ""
    and b0["ig_login_manual"] is False
    and b0["kernel_profile_ready"] is False)
cek("pindah tercatat di riwayat",
    any("dipindah manual #1 -> #2" in ev["text"]
        for ev in store2.events))
e2.manual_mode.add("b1")
msg = e2.pindah_key_manual("b1", 2)
e2.manual_mode.discard("b1")
cek("mode manual: PINDAH ditolak, ikatan tetap",
    "SELESAI LOGIN" in msg and b1["kernel_key_id"] == kid_b1)
cek("pindah ke slot tidak ada ditolak",
    "tidak ada" in e2.pindah_key_manual("b1", 9))
# key b1 (key-B) hilang: menunggu + flag publik, key balik = jalan
store2.settings["kernel_api_keys"] = ["key-A", "key-C"]
e2.refresh_semaphore()
kb.org_usage = lambda k: {"status": "ok", "info": "tes",
                          "credit_balance": 1, "net_spend": 0,
                          "cap_reached": False, "as_of": "tes"}
try:
    pub2 = {a["nama"]: a for a in e2.public_status()["accounts"]}
    time.sleep(0.2)  # thread latar stub selesai, tidak balapan
finally:
    kb.org_usage = orig_org
cek("key hilang: flag kernel_key_hilang, tidak ambil jatah lain",
    pub2["b1"]["kernel_key_hilang"] is True
    and pub2["b1"]["kernel_key_slot"] == 0
    and e2.acquire_key_akun("b1") == ""
    and b1["kernel_key_id"] == kid_b1)
store2.settings["kernel_api_keys"] = ["key-A", "key-B"]
e2.refresh_semaphore()
cek("key terikat balik ke stok: akun jalan di ikatan yang sama",
    e2.acquire_key_akun("b1") == "key-B")
# status_org_key: cache 5 menit, ambil di thread latar
hitung_org = {"n": 0}
def org_stub(k):
    hitung_org["n"] += 1
    return {"status": "ok", "info": "Kredit organisasi masih ada",
            "credit_balance": 1, "net_spend": 0,
            "cap_reached": False, "as_of": "tes"}
kb.org_usage = org_stub
try:
    e2._org_usage_cache = {}
    awal = e2.status_org_key("key-A")
    batas = time.time() + 5
    hasil = awal
    while hasil["status"] == "memeriksa" and time.time() < batas:
        time.sleep(0.05)
        hasil = e2.status_org_key("key-A")
    lagi = e2.status_org_key("key-A")
finally:
    kb.org_usage = orig_org
cek("org usage thread latar + cache (1x ambil)",
    awal["status"] in ("memeriksa", "ok") and hasil["status"] == "ok"
    and lagi["status"] == "ok" and hitung_org["n"] == 1)
# dashboard: fitur baru ada, login manual lama utuh
dash = pathlib.Path(__file__).with_name("dashboard.py").read_text()
cek("dashboard PINDAH + label permanen + tabel slot Biaya",
    "PINDAH API KEY" in dash and "terikat permanen" in dash
    and "Slot ikatan API key (maks 5 akun/key)" in dash
    and "API key terikat" in dash
    and "tidak rotate/fallback" in dash
    and "hilang dari stok" in dash)
cek("dashboard login manual utuh (Live View 2 tap)",
    "LOGIN IG MANUAL" in dash and "BUKA LIVE VIEW" in dash
    and "SELESAI LOGIN &amp; TUTUP BROWSER" in dash
    and "Pakai cookie IG" in dash)
print(f"\n{LULUS} test ikatan permanen lulus, 0 gagal.")
