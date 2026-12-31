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
    cek("manual tanpa cookie: headful viewport mobile tanpa start_url",
        sess["id"] == "sess-manual" and body["headless"] is False
        and "start_url" not in body
        and body["viewport"] == {"width": 390, "height": 844,
                                 "refresh_rate": 60}
        and body["profile"]["save_changes"] is True)
    # 3. Akun sudah login manual: tugas berikutnya tanpa cookie,
    #    session baru headless dari profil.
    panggilan.clear()
    kb.create_session("key-dummy",
                      dict(TANPA_COOKIE, ig_login_manual=True), SETTING)
    body = [j for u, j in panggilan if u.endswith("/browsers")][0]
    cek("sesudah login manual tugas tanpa cookie headless",
        body["headless"] is True and "start_url" not in body
        and "viewport" not in body)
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
    dict(TANPA_COOKIE, kernel_session_id="sess-ada",
         kernel_manual_session_id="sess-ada",
         kernel_manual_jalur="koneksi direct"), SETTING,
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
    and hasil["session_id"] == "sess-ada"
    and hasil["jalur"] == "koneksi direct"
    and "Jalur: koneksi direct." in hasil["info"])

# 7b. Payload jalur: manual headful direct tanpa challenge walau
# proxy bawaan nyala; manual + proxy custom = proxy id; tugas
# otomatis tetap auto+challenge / direct sesuai Setting.
b = eng.kernel_payload(TANPA_COOKIE, SETTING, headful=True)
cek("payload manual headful direct tanpa challenge_handling",
    b["proxy"] == {"mode": "direct"}
    and "challenge_handling" not in b and b["headless"] is False)
b = eng.kernel_payload(TANPA_COOKIE,
                       dict(SETTING, proxy_on=True),
                       proxy_id="px-manual", headful=True)
cek("payload manual proxy custom pakai proxy id",
    b["proxy"] == {"id": "px-manual"}
    and "challenge_handling" not in b)
b = eng.kernel_payload(TANPA_COOKIE, SETTING)
cek("payload tugas otomatis tetap auto + challenge",
    b["proxy"] == {"mode": "auto"}
    and b["challenge_handling"] == {"enabled": True})
b = eng.kernel_payload(TANPA_COOKIE,
                       dict(SETTING, kernel_proxy_bawaan=False))
cek("payload tugas proxy bawaan mati = direct",
    b["proxy"] == {"mode": "direct"}
    and "challenge_handling" not in b)
cek("jalur manual: custom nyala vs direct",
    eng.jalur_login_manual(dict(SETTING, proxy_on=True))
    == "proxy custom"
    and eng.jalur_login_manual(SETTING) == "koneksi direct")

# 7c. Session warisan tanpa penanda jalur (proxy bawaan auto)
# tidak dipakai ulang: dihapus, session direct baru dibuat.
dilepas = []
hasil = kb.manual_login_session(
    "key-dummy",
    dict(TANPA_COOKIE, kernel_session_id="sess-auto"), SETTING,
    _deps={
        "retrieve_session": lambda k, s, a=None: {
            "id": s, "websocketUrl": "wss://x",
            "live_view_url": "https://live.contoh/auto"},
        "buat_live_view_control": lambda k, s:
            "https://live.contoh/control-" + s,
        "release_session": lambda k, s: dilepas.append(s) or 0,
        "create_session": lambda k, a, s, manual_login=False: {
            "id": "sess-direct", "_created": True,
            "live_view_url": "https://live.contoh/asal-direct"},
        "navigasi_login": lambda s: True,
    })
cek("session warisan auto diganti session direct baru",
    dilepas == ["sess-auto"] and not hasil["reused"]
    and hasil["session_id"] == "sess-direct"
    and hasil["jalur"] == "koneksi direct")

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

# 13. Redirect loop consent: cookie IG lama dibersihkan SEBELUM
#     goto login, cookie situs lain tidak ikut terhapus.
urutan = []


class CdpPalsu:
    def __init__(self, konteks):
        self.konteks = konteks

    def send(self, metode, params):
        params = params or {}
        urutan.append(("cdp", metode,
                       params.get("origin") or params.get("name"),
                       params.get("domain") or
                       params.get("storageTypes")))
        if self.konteks.gagal:
            raise RuntimeError("cdp gagal")
        if metode == "Network.deleteCookies":
            self.konteks._cookies = [
                c for c in self.konteks._cookies
                if not (c["name"] == params["name"]
                        and c.get("domain") == params["domain"])]
        elif metode == "Network.clearBrowserCookies":
            self.konteks._cookies = []

    def detach(self):
        pass


class HalamanPalsu:
    url = "about:blank"

    def goto(self, url, wait_until=None, timeout=None):
        urutan.append(("goto", url))
        self.url = url

    def content(self):
        return ('<html><input name="username">'
                '<input type="password">'
                '<button>Log in</button></html>')

    def click(self, *a, **k):
        urutan.append(("klik", a))

    def fill(self, *a, **k):
        urutan.append(("isi", a))


class KonteksPalsu:
    def __init__(self, cookies, gagal=False):
        self._cookies, self.gagal = cookies, gagal
        self.pages = [HalamanPalsu()]

    def cookies(self):
        return list(self._cookies)

    def new_cdp_session(self, page):
        if self.gagal:
            raise RuntimeError("cdp gagal")
        return CdpPalsu(self)

    def clear_cookies(self, name=None, domain=None, path=None):
        if self.gagal:
            raise RuntimeError("clear gagal")
        urutan.append(("hapus", "clear_cookies", name, domain))
        self._cookies = [
            c for c in self._cookies
            if not (c["name"] == name
                    and c.get("domain") == domain)]


ctx = KonteksPalsu([
    {"name": "sessionid", "domain": ".instagram.com", "path": "/"},
    {"name": "ig_did", "domain": "www.instagram.com", "path": "/"},
    {"name": "lain", "domain": ".pr.social", "path": "/"},
    {"name": "mirip", "domain": ".bukaninstagram.com",
     "path": "/"}])
n = kb._hapus_cookie_ig(ctx, ctx.pages[0])
cek("clear hanya cookie instagram.com + subdomain",
    n == 2 and [u[2] for u in urutan] == ["sessionid", "ig_did"]
    and all(u[1] == "Network.deleteCookies" for u in urutan)
    and kb._jumlah_cookie_ig(ctx) == 0
    and len(ctx.cookies()) == 2)

# Bersih menyeluruh: clearDataForOrigin kedua origin +
# clearBrowserCookies/Cache, verifikasi sisa IG = 0.
urutan.clear()
ctx3 = KonteksPalsu([
    {"name": "sessionid", "domain": ".instagram.com",
     "path": "/"},
    {"name": "lain", "domain": ".pr.social", "path": "/"}])
bersih = kb._bersih_data_ig_menyeluruh(ctx3, ctx3.pages[0])
metode = [u[1] for u in urutan if u[0] == "cdp"]
origin = [u[2] for u in urutan
          if u[1] == "Storage.clearDataForOrigin"]
cek("bersih menyeluruh: kedua origin + clearBrowser + sisa 0",
    origin == ["https://www.instagram.com",
               "https://instagram.com"]
    and "Network.clearBrowserCookies" in metode
    and "Network.clearBrowserCache" in metode
    and bersih["tersisa"] == 0 and bersih["terhapus"] == 1
    and not bersih["gagal"]
    and all("cookies" in u[3] and "service_workers" in u[3]
            for u in urutan
            if u[1] == "Storage.clearDataForOrigin"))

# _navigasi_login utuh dengan Playwright palsu: urutan
# hapus cookie dulu, baru goto login.
import types
urutan.clear()
ctx2 = KonteksPalsu([
    {"name": "sessionid", "domain": ".instagram.com",
     "path": "/"}])


class BrowserPalsu:
    contexts = [ctx2]

    def close(self):
        pass


class PwPalsu:
    chromium = types.SimpleNamespace(
        connect_over_cdp=lambda url, timeout=None: BrowserPalsu())

    def stop(self):
        pass


modul_palsu = types.ModuleType("playwright.sync_api")
modul_palsu.sync_playwright = lambda: types.SimpleNamespace(
    start=lambda: PwPalsu())
asli_modul = sys.modules.get("playwright.sync_api")
sys.modules["playwright.sync_api"] = modul_palsu
try:
    hasil_nav = kb._navigasi_login({"websocketUrl": "wss://x"})
    cek("navigasi manual: about:blank, bersih, verifikasi 0, "
        "baru goto login",
        hasil_nav["ok"]
        and urutan[0] == ("goto", "about:blank")
        and urutan[-1] == ("goto", kb.IG_LOGIN_URL)
        and "1 cookie IG terhapus, 0 tersisa"
        in hasil_nav["info"]
        and "www.instagram.com/accounts/login/"
        in hasil_nav["info"]
        and not [u for u in urutan if u[0] in ("klik", "isi")]
        and kb._jumlah_cookie_ig(ctx2) == 0)
    # Clear gagal total: tetap goto, info jujur, tidak loop.
    urutan.clear()
    ctx2._cookies = [{"name": "sessionid",
                      "domain": ".instagram.com", "path": "/"}]
    ctx2.gagal = True
    hasil_nav = kb._navigasi_login({"websocketUrl": "wss://x"})
    cek("clear gagal: tetap goto login + pesan jujur + angka",
        hasil_nav["ok"]
        and "bersih-bersih gagal" in hasil_nav["info"]
        and "1 tersisa" in hasil_nav["info"]
        and ("goto", kb.IG_LOGIN_URL) in urutan)
    # Consent loop terus: clear+goto maks 2x, lalu berhenti.
    urutan.clear()
    ctx2.gagal = False
    ctx2.pages[0].goto = lambda url, wait_until=None, timeout=None: (
        urutan.append(("goto", url)),
        setattr(ctx2.pages[0], "url",
                "https://www.instagram.com/consent/"
                "?flow=user_cookie_choice_v2"))
    hasil_nav = kb._navigasi_login({"websocketUrl": "wss://x"})
    cek("semua alamat loop: dicoba berurutan, pesan jujur + "
        "saran m.instagram manual + angka",
        not hasil_nav["ok"]
        and [u[1] for u in urutan if u[0] == "goto"
             and u[1] != "about:blank"]
        == list(kb.IG_LOGIN_CANDIDATES)
        and "Semua alamat masuk Instagram gagal"
        in hasil_nav["info"]
        and "m.instagram.com/accounts/login/ manual"
        in hasil_nav["info"]
        and "tersisa" in hasil_nav["info"]
        and not [u for u in urutan if u[0] in ("klik", "isi")])
    # Alamat pertama loop, kedua (m.instagram) form tampil:
    # berhenti di kedua, tidak lanjut ke alamat berikutnya.
    urutan.clear()
    halaman = ctx2.pages[0]
    def goto_cadangan(url, wait_until=None, timeout=None):
        urutan.append(("goto", url))
        halaman.url = ("https://www.instagram.com/consent/"
                       "?flow=user_cookie_choice_v2"
                       if "www.instagram.com" in url else url)
    halaman.goto = goto_cadangan
    hasil_nav = kb._navigasi_login({"websocketUrl": "wss://x"})
    cek("www loop lalu m.instagram berhasil: berhenti di kedua",
        hasil_nav["ok"]
        and [u[1] for u in urutan if u[0] == "goto"
             and u[1] != "about:blank"]
        == list(kb.IG_LOGIN_CANDIDATES[:2])
        and "m.instagram.com/accounts/login/"
        in hasil_nav["info"]
        and not [u for u in urutan if u[0] in ("klik", "isi")])
    # Deteksi form dari DOM: password/username = form,
    # tombol Log in saja = tombol, error redirect = loop.
    class HalamanDom:
        def __init__(self, isi, url="https://www.instagram.com/"):
            self._isi, self.url = isi, url
        def content(self):
            return self._isi
    cek("deteksi form/tombol/loop dari halaman",
        kb._status_halaman_login(HalamanDom(
            '<input type="password">')) == ("form", False)
        and kb._status_halaman_login(HalamanDom(
            '<button>Log in</button>')) == ("tombol", False)
        and kb._status_halaman_login(HalamanDom(
            'ERR_TOO_MANY_REDIRECTS')) == ("", True)
        and kb._status_halaman_login(HalamanDom(
            '<html>kosong</html>')) == ("", False))
finally:
    if asli_modul is None:
        sys.modules.pop("playwright.sync_api", None)
    else:
        sys.modules["playwright.sync_api"] = asli_modul

# Info navigasi (mis. clear gagal) sampai ke hasil session
# manual baru, Live View tetap dikembalikan.
hasil = kb.manual_login_session(
    "key-dummy", dict(TANPA_COOKIE), SETTING,
    _deps={
        "create_session": lambda k, a, s, manual_login=False: {
            "id": "sess-baru2", "_created": True,
            "live_view_url": "https://live.contoh/asal2"},
        "buat_live_view_control": lambda k, s:
            "https://live.contoh/control2",
        "navigasi_login": lambda s: {
            "ok": True,
            "info": "Cookie Instagram lama gagal dibersihkan."},
    })
cek("info clear gagal sampai panel, Live View tetap dibuka",
    hasil["live_view_url"].endswith("control2")
    and "gagal dibersihkan" in hasil["info"])


# 14. Pakai cookie IG default OFF (perintah Egi 31 Des 2026):
#     login manual saja, cookie tersimpan tidak dipakai.
cek("default Pakai cookie IG OFF + data lama tanpa setting OFF",
    eng.DEFAULT_SETTINGS["pakai_cookie_ig"] is False
    and eng.clean_settings({})["pakai_cookie_ig"] is False
    and eng.clean_settings({"max_jam": 9})["pakai_cookie_ig"] is False
    and eng.pakai_cookie_ig({}) is False
    and eng.pakai_cookie_ig({"pakai_cookie_ig": True}) is True)


class KonteksInject:
    def __init__(self):
        self.ditambah = []

    def cookies(self, url=None):
        return [{"name": "sessionid", "value": "999%3Amanual",
                 "domain": ".instagram.com", "path": "/"},
                {"name": "ds_user_id", "value": "999",
                 "domain": ".instagram.com", "path": "/"}]

    def add_cookies(self, cookies):
        self.ditambah.extend(cookies)


akun_cookie = {"nama": "cookie1", "sessionid": "123%3Adummy",
               "ig_cookies": [{"name": "sessionid",
                               "value": "123%3Adummy",
                               "domain": ".instagram.com",
                               "path": "/"}],
               "ig_cookie_profiles": {}, "proxy_salt": 0}
ctx_off = KonteksInject()
bukti_off = kb._inject_cookies(
    ctx_off, dict(akun_cookie, ig_cookie_profiles={}),
    profile_id="prof", api_key="k", settings=dict(SETTING))
cek("OFF tidak inject cookie walau cookie tersimpan ada",
    ctx_off.ditambah == [] and bukti_off["injected"] is False
    and bukti_off["cookie_ig_mati"] is True
    and bukti_off["sessionid_ada"] is True
    and bukti_off["cookie_count"] == 0)
ctx_on = KonteksInject()
bukti_on = kb._inject_cookies(
    ctx_on, dict(akun_cookie, ig_cookie_profiles={}),
    profile_id="prof", api_key="k",
    settings=dict(SETTING, pakai_cookie_ig=True))
cek("ON perilaku lama: cookie di-inject",
    len(ctx_on.ditambah) >= 1 and bukti_on["injected"] is True)

# OFF + punya cookie tapi belum login manual: session tugas
# ditolak sebelum HTTP apa pun.
panggilan.clear()
kb.requests.post = fake_post
try:
    try:
        kb.create_session("key-dummy", dict(akun_cookie), SETTING)
        cek("OFF belum login manual: session tugas ditolak", False)
    except kb.KernelError as ex:
        cek("OFF belum login manual: session tugas ditolak",
            "Belum login manual" in str(ex) and panggilan == [])
    # OFF + sudah login manual + cookie ada: jalan, cookie
    # tersimpan tidak menghalangi.
    sess = kb.create_session(
        "key-dummy", dict(akun_cookie, ig_login_manual=True),
        SETTING)
    cek("OFF login manual jalan tanpa inject cookie",
        sess["id"] == "sess-manual")
finally:
    kb.requests.post = asli[0]

# Engine OFF: tambah akun tanpa cookie IG diterima, start dan
# recheck ditolak jelas, tugas pr.social tidak diambil.
tmp_off = tempfile.mkdtemp(prefix="panel-cookie-off-")
store_off = eng.Store(tmp_off)
store_off.settings["kernel_api_key"] = "dummy"
e_off = eng.Engine(store_off, wd_loop=False)
a_off = e_off.add_account(
    "tanpacookie", '[{"name":"token","value":"t"},'
    '{"name":"kd","value":"k"}]', "")
cek("OFF tambah akun tanpa cookie IG diterima",
    a_off["nama"] == "tanpacookie"
    and eng.account_state(a_off, store_off.settings)
    == "BELUM LOGIN MANUAL")
cek("OFF start ditolak status jelas",
    e_off.start("tanpacookie")
    == "[tanpacookie] Belum login manual — tap LOGIN IG MANUAL"
    and "tanpacookie" not in e_off.running)
kartu_off = [x for x in e_off.public_status()["accounts"]
             if x["nama"] == "tanpacookie"][0]
cek("OFF kartu akun status Belum login manual",
    kartu_off["status"]
    == "Belum login manual — tap LOGIN IG MANUAL")
fetch_off = []
e_off.pr.fetch_tasks = lambda akun, terlarang: fetch_off.append(1) or []
import threading as _th
cek("OFF worker tidak ambil tugas pr.social",
    e_off._satu_tugas_isi(a_off, _th.Event()) is True
    and fetch_off == [])
cek("OFF recheck ditolak sebelum buka browser",
    "Belum login manual" in e_off.recheck_manual("tanpacookie"))

# OFF sesudah login manual: akun boleh jalan tanpa cookie.
a_off["ig_login_manual"] = True
store_off.settings["jeda_cek_kosong_detik"] = 60
cek("OFF login manual state lengkap + start jalan",
    eng.account_state(a_off, store_off.settings) == "LENGKAP"
    and "JALAN" in e_off.start("tanpacookie"))
e_off.stop_all()

# Setting persisten: ON tersimpan dan bertahan reload; cookie
# akun tidak terhapus saat OFF.
store_off.settings["pakai_cookie_ig"] = True
a_off["ig_cookies"] = list(akun_cookie["ig_cookies"])
a_off["sessionid"] = "123%3Adummy"
store_off.save()
store_off2 = eng.Store(tmp_off)
cek("setting Pakai cookie IG persisten + cookie tidak terhapus",
    store_off2.settings["pakai_cookie_ig"] is True
    and store_off2.find("tanpacookie")["sessionid"]
    == "123%3Adummy"
    and len(store_off2.find("tanpacookie")["ig_cookies"]) == 1)

# Impor backup lama tanpa setting: OFF, cookie impor tersimpan.
tmp_imp = tempfile.mkdtemp(prefix="panel-cookie-imp-")
store_imp = eng.Store(tmp_imp)
store_imp.settings["pakai_cookie_ig"] = True
e_imp = eng.Engine(store_imp, wd_loop=False)
import json as _json
e_imp.import_data(_json.dumps({
    "settings": {"max_jam": 9},
    "accounts": [{"nama": "impor1", "token": "t", "kd": "k",
                  "sessionid": "123%3Adummy",
                  "ig_cookies": akun_cookie["ig_cookies"]}]}))
cek("impor lama tanpa setting jadi OFF, cookie tetap tersimpan",
    store_imp.settings["pakai_cookie_ig"] is False
    and store_imp.find("impor1")["sessionid"] == "123%3Adummy"
    and len(store_imp.find("impor1")["ig_cookies"]) == 1)

cek("dashboard checkbox Pakai cookie IG + simpan setting",
    'chk("s_cookie_ig","Pakai cookie IG' in dash
    and "pakai_cookie_ig:c(\"s_cookie_ig\")" in dash
    and "cookie IG lagi OFF" in dash)

print(f"\n{LULUS} test login manual lulus, 0 gagal.")
