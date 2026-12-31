"""Tes LOGIN IG MANUAL (Live View Kernel) panel Altare.

Jalankan: python3 test_login_manual.py
Mock HTTP/deps, tanpa network/live, tanpa secret asli.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["PANEL_DATA_DIR"] = tempfile.mkdtemp(prefix="panel-manual-")

import engine as eng
import kernel_browser as kb

LULUS = 0


def cek(nama, kondisi):
    global LULUS
    assert kondisi, f"GAGAL: {nama}"
    LULUS += 1
    print(f"ok - {nama}")


class Resp:
    def __init__(self, code, data):
        self.status_code, self._d = code, data

    def json(self):
        return self._d


SETTING = dict(eng.DEFAULT_SETTINGS)
TANPA_COOKIE = {"nama": "manual1", "sessionid": "", "ig_cookies": [],
                "proxy_salt": 0}

# 1. Jalur tugas lama tetap menolak cookie kosong.
try:
    kb.create_session("key-dummy", dict(TANPA_COOKIE), SETTING)
    cek("tugas tanpa cookie ditolak", False)
except kb.KernelError as e:
    cek("tugas tanpa cookie ditolak", "LOGIN IG MANUAL" in str(e))

# 2. Manual tanpa cookie: headful + start_url login.
panggilan = []
asli = (kb.requests.post, kb.requests.get, kb.requests.delete)
kb._PROFILE_OK.clear()


def fake_post(url, headers=None, json=None, timeout=None):
    panggilan.append((url, json))
    if url.endswith("/profiles"):
        return Resp(409, {"code": "conflict"})
    if url.endswith("/live_view"):
        return Resp(200, {"url": "https://live.contoh/control?jwt=x",
                          "scope": "control"})
    return Resp(200, {"session_id": "sess-manual",
                      "cdp_ws_url": "wss://cdp.contoh/x",
                      "browser_live_view_url": "https://live.contoh/asal"})


kb.requests.post = fake_post
try:
    sess = kb.create_session("key-dummy", dict(TANPA_COOKIE), SETTING,
                             manual_login=True)
    body = [j for u, j in panggilan if u.endswith("/browsers")][0]
    cek("manual tanpa cookie membuat session headful start login",
        sess["id"] == "sess-manual" and body["headless"] is False
        and body["start_url"] == kb.IG_LOGIN_URL
        and body["profile"]["save_changes"] is True)
    # 3. Akun sudah login manual: tugas berikutnya tanpa cookie,
    #    session baru headless dari profil.
    panggilan.clear()
    kb.create_session("key-dummy",
                      dict(TANPA_COOKIE, ig_login_manual=True), SETTING)
    body = [j for u, j in panggilan if u.endswith("/browsers")][0]
    cek("sesudah login manual tugas tanpa cookie headless",
        body["headless"] is True and "start_url" not in body)
    # 4. URL live view scoped control + ttl.
    panggilan.clear()
    url = kb.buat_live_view_control("key-dummy", "sess-manual")
    cek("live view control ttl 3600 endpoint benar",
        url.startswith("https://live.contoh/control")
        and panggilan[0][0].endswith("/browsers/sess-manual/live_view")
        and panggilan[0][1] == {"scope": "control",
                                "ttl_seconds": 3600})
    # 5. Delete terverifikasi: 500 terus = False, 404 = True.
    kb.requests.delete = lambda *a, **k: Resp(500, {})
    cek("delete gagal tidak diklaim tertutup",
        kb.delete_session_terverifikasi("k", "s") is False)
    kb.requests.delete = lambda *a, **k: Resp(404, {})
    cek("delete 404 = sudah tertutup",
        kb.delete_session_terverifikasi("k", "s") is True)
finally:
    kb.requests.post, kb.requests.get, kb.requests.delete = asli

# 6. manual_login_session: session lama headless (scoped gagal)
#    dihapus, session headful baru dibuat.
dilepas = []
hasil = kb.manual_login_session(
    "key-dummy",
    dict(TANPA_COOKIE, kernel_session_id="sess-lama"), SETTING,
    _deps={
        "retrieve_session": lambda k, s, a=None: {
            "id": s, "websocketUrl": "wss://x",
            "live_view_url": "https://live.contoh/lama"},
        "buat_live_view_control": lambda k, s: (
            "" if s == "sess-lama"
            else "https://live.contoh/control-baru"),
        "release_session": lambda k, s: dilepas.append(s) or 0,
        "create_session": lambda k, a, s, manual_login=False: {
            "id": "sess-baru", "_created": True,
            "live_view_url": "https://live.contoh/asal-baru"},
        "navigasi_login": lambda s: True,
    })
cek("session lama headless diganti headful baru",
    dilepas == ["sess-lama"] and hasil["session_id"] == "sess-baru"
    and hasil["live_view_url"].endswith("control-baru")
    and hasil["sessions_created"] == 1)

# 7. Session lama bisa Live View: dipakai ulang + navigasi login.
hasil = kb.manual_login_session(
    "key-dummy",
    dict(TANPA_COOKIE, kernel_session_id="sess-ada"), SETTING,
    _deps={
        "retrieve_session": lambda k, s, a=None: {
            "id": s, "websocketUrl": "wss://x",
            "live_view_url": "https://live.contoh/ada"},
        "buat_live_view_control": lambda k, s:
            "https://live.contoh/control-ada",
        "navigasi_login": lambda s: True,
    })
cek("session lama dipakai ulang, tidak buat baru",
    hasil["reused"] and hasil["sessions_created"] == 0
    and hasil["session_id"] == "sess-ada")

# 8. Engine: belum terikat key = pesan jelas, session tidak dibuat.
store = eng.Store(tempfile.mkdtemp())
store.settings["kernel_api_keys"] = ["key-satu"]
e = eng.Engine(store, wd_loop=False)
a = eng.new_account("manual1")
a.update(cookie_token="t", cookie_kd="k")
store.accounts.append(a)
# Engine init mengikat akun yang ada saat itu; akun ini ditambah
# sesudahnya dan belum terikat.
dipanggil = []
r = e.login_ig_manual("manual1", _deps={})
cek("belum terikat key: tidak buat session, pesan jelas",
    r["live_view_url"] == "" and "belum terikat" in r["pesan"]
    and "manual1" not in e.manual_mode)

# Ikat manual seperti panel lama (maks 5/key), lalu login manual.
a["kernel_key_id"] = eng.kernel_key_id("key-satu")
kid_sebelum = a["kernel_key_id"]
asli_manual = kb.manual_login_session
kb.manual_login_session = lambda k, akun, s, _deps=None: {
    "session_id": "sess-manual", "sessions_created": 1,
    "live_view_url": "https://live.contoh/rahasia-kendali",
    "info": ""}
try:
    r = e.login_ig_manual("manual1")
finally:
    kb.manual_login_session = asli_manual
cek("login manual membuka live view + pause worker akun itu",
    r["live_view_url"].endswith("rahasia-kendali")
    and "manual1" in e.manual_mode
    and a["kernel_key_id"] == kid_sebelum
    and a["kernel_session_id"] == "sess-manual")
cek("start diblokir selama mode manual",
    "Mode manual" in e.start("manual1")
    and "manual1" not in e.running)
pub = e.public_status()
cek("status publik: manual tampil, URL kendali tidak bocor",
    pub["accounts"][0]["manual_mode"] is True
    and "rahasia-kendali" not in str(pub)
    and "rahasia-kendali" not in str(store.events)
    and "key-satu" not in str(pub))

# 9. Selesai login: delete dipanggil, session_id bersih, tanda
#    login manual persisten, pause lepas.
dihapus = []
msg = e.selesai_login_ig(
    "manual1",
    _deps={"delete_session": lambda k, s: dihapus.append(s) or True})
cek("selesai login menghapus session + session_id dibersihkan",
    dihapus == ["sess-manual"] and a["kernel_session_id"] == ""
    and a["kernel_last_session_id"] == "")
cek("tanda login manual persisten + pause lepas + state lengkap",
    a["ig_login_manual"] is True and "manual1" not in e.manual_mode
    and eng.account_state(a) == "LENGKAP"
    and "browser ditutup" in msg)
store2 = eng.Store(store.dir)
cek("tanda login manual bertahan sesudah reload state",
    store2.find("manual1")["ig_login_manual"] is True)

# 10. Delete gagal: tidak klaim tertutup, mode manual tetap;
#     paksa keluar melepas dengan peringatan.
e.manual_mode.add("manual1")
a["kernel_session_id"] = "sess-nyangkut"
msg = e.selesai_login_ig(
    "manual1", _deps={"delete_session": lambda k, s: False})
cek("delete gagal: belum tertutup, mode manual tetap",
    "BELUM tertutup" in msg and "manual1" in e.manual_mode
    and a["kernel_session_id"] == "sess-nyangkut")
msg = e.selesai_login_ig(
    "manual1", paksa=True,
    _deps={"delete_session": lambda k, s: False})
cek("paksa keluar: lepas + peringatan biaya + session_id bersih",
    "manual1" not in e.manual_mode
    and "masih terbuka dan makan biaya" in msg
    and a["kernel_session_id"] == "" and a["ig_login_manual"] is True)

# 11. Bug about:blank: JS tidak membuka tab kosong lebih dulu;
#     alur 2 tap — tombol proses nonaktif, lalu link besar
#     BUKA LIVE VIEW dari live_view_url, error tampil persis.
dash = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "dashboard.py"), encoding="utf-8").read()
cek("JS tidak lagi window.open about:blank",
    'window.open("about:blank"' not in dash
    and "about:blank" not in dash)
cek("link BUKA LIVE VIEW dirender dari live_view_url",
    'liveViewSiap[nama]=j.live_view_url' in dash
    and 'href="${esc(liveViewSiap[a.nama])}"' in dash
    and 'target="_blank" rel="noopener">BUKA LIVE VIEW</a>' in dash)
cek("tombol Membuat browser nonaktif selama proses",
    dash.count('"Membuat browser..."') >= 2
    and 'liveViewProses[a.nama]?"disabled":""' in dash)
cek("error server ditampilkan persis di kartu",
    "liveViewError[nama]=j.pesan" in dash
    and "${esc(liveViewError[a.nama])}" in dash)

# 12. Server: hasil tanpa live_view_url BUKAN sukses — pesan
#     error jelas, mode manual tetap (BUKA LAGI / SELESAI bisa
#     ditekan), session tersimpan supaya bisa ditutup.
kb.manual_login_session = lambda k, akun, s, _deps=None: {
    "session_id": "sess-tanpa-url", "sessions_created": 1,
    "live_view_url": "", "info": ""}
try:
    r = e.login_ig_manual("manual1")
finally:
    kb.manual_login_session = asli_manual
cek("tanpa URL: bukan sukses, pesan jelas, mode manual tetap",
    r["live_view_url"] == ""
    and "tidak memberi URL" in r["pesan"]
    and "BUKA LAGI LIVE VIEW" in r["pesan"]
    and "manual1" in e.manual_mode
    and a["kernel_session_id"] == "sess-tanpa-url")
e.manual_mode.discard("manual1")
e.manual_sejak.pop("manual1", None)
a["kernel_session_id"] = ""

print(f"\n{LULUS} test login manual lulus, 0 gagal.")
