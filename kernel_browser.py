"""Aksi IG lewat Kernel cloud browser (api.onkernel.com).

Adaptasi dari Panel Kernel-baseline (dulu Steel), perilaku tugas
sama, lapisan provider diganti sesuai docs kernel.sh:
- POST /profiles {name} (409 = sudah ada) lalu POST /browsers
  {headless, profile:{name, save_changes:true}, timeout_seconds,
  proxy} -> {session_id, cdp_ws_url, browser_live_view_url};
  Playwright connect_over_cdp ke cdp_ws_url.
- Session browser TETAP per akun (keputusan Egi 28 Des):
  dibuat sekali, antar tugas CDP diputus -> standby tidak
  ditagih, tugas berikut reconnect session_id yang sama.
  DELETE hanya kalau session terbukti mati, cookie/proxy/key
  berubah, ganti IP, atau akun dihapus. Maks 5 akun terikat
  per API key = maks 5 session standby per key.
- Cookie IG default MATI (Egi 31 Des 2026): tugas hanya jalan
  dari profil hasil LOGIN IG MANUAL, cookie tersimpan tidak
  di-inject. Setting Pakai cookie IG ON = perilaku lama, full
  cookie di-inject SEKALI per profile+key.
- Proxy custom Egi: POST /proxies type=custom lalu proxy:{id}
  (plan Free tidak mengizinkan configurable/BYO proxy — error
  plan dilaporkan jelas, tidak fallback diam-diam). Proxy mati =
  proxy bawaan Kernel (mode auto) atau direct, sesuai Setting.
- Retry maks 2x HANYA timeout/error sebelum klik; klik uncertain
  tidak pernah di-retry. Goto wait_until=commit + poll tombol.
- Estimasi kredit tab Biaya Kernel: durasi browser aktif x tarif
  headless docs ($0,0000166667/detik); standby tidak ditagih.
"""
import concurrent.futures
import hashlib
import random
import re
import threading
import time

import requests

from engine import DATA_DIR, KERNEL_BASE, KERNEL_HEADLESS_PER_DETIK, \
    classify_page, classify_proxy_error, ds_user_id_from_sessionid, \
    ig_cookies, ig_cookie_fingerprint, kernel_payload, \
    kernel_profile_name, proxy_missing, redact_secret, kernel_key_id, \
    pakai_cookie_ig, jalur_login_manual

# timeout per tahap (detik, kecuali klik/tunggu dalam ms untuk Playwright)
T_CREATE = (10, 30)      # requests (connect, read)
T_RELEASE = (5, 15)
T_CDP_MS = 30_000        # connect_over_cdp
T_GOTO_MS = 20_000       # page.goto wait_until=commit (BUKAN full load)
T_SPLASH_MS = 15_000     # splash/blank IG sesudah commit -> retry IP baru
T_TUNGGU_MS = 15_000     # tunggu tombol Follow/Like muncul
T_KLIK_MS = 15_000       # klik tombol (setting klik_timeout_ms)
RETRY_MAKS = 2           # retry sesudah percobaan pertama
BACKOFF = (2, 5)         # detik antar retry session tetap
REUSE_MAKS_DETIK = 259200    # umur standby maks session tetap (72 jam)
REUSE_IDLE_DETIK = 259200    # standby tidak dilepas karena idle
# Status hasil TIDAK menghapus session tetap; CDP diputus ke
# standby. Hapus hanya session terbukti mati/berubah konfigurasi.
_STATUS_LEPAS = set()


class KernelError(Exception):
    """Error Kernel yang bukan timeout koneksi (mis. API key salah)."""


class StageTimeout(Exception):
    """Timeout/error koneksi SEBELUM klik — aman di-retry."""
    def __init__(self, stage, detail=""):
        super().__init__(f"timeout di tahap {stage}"
                         + (f": {detail}" if detail else ""))
        self.stage = stage


class ClickUncertain(Exception):
    """Klik sudah dicoba, hasil tidak pasti — JANGAN retry."""


class TargetUnavailable(Exception):
    """Target private/tidak ditemukan; klik belum terjadi."""
    def __init__(self, status, info):
        super().__init__(info)
        self.status = status


def _is_timeout_error(e):
    nama = type(e).__name__.lower()
    teks = str(e).lower()
    return ("timeout" in nama or "timed out" in teks
            or "timeout" in teks or "connection" in nama
            or "econnreset" in teks or "socket" in teks)


def _profile_expired(pesan):
    t = str(pesan or "").lower()
    return ("profile" in t and ("not found" in t or "expired" in t
            or "different organization" in t or "does not exist" in t))


def _key_habis_pesan(pesan, status_code=0):
    """kredit|penuh|ditolak403|'' — key tidak bisa bikin browser."""
    t = str(pesan or "").lower()
    if "insufficient_plan" in t or "plan" in t and status_code == 403:
        return ""   # batas plan, bukan kredit habis/penuh
    if status_code == 402 or any(x in t for x in (
            "insufficient credit", "out of credit", "no credit",
            "spending cap", "spend cap", "balance", "billing",
            "payment required", "quota exceeded")):
        return "kredit"
    if status_code == 429 or any(x in t for x in (
            "concurren", "too many browser", "browser limit",
            "maximum browser", "too many request", "rate limit")):
        return "penuh"
    if status_code == 403:
        # Cap tercapai = session baru 403 (docs spending caps).
        # Bukan bukti trial habis: panel tandai cek cap/saldo.
        return "ditolak403"
    return ""


def _headers(api_key):
    return {"Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"}


def _pesan_error(data, status_code):
    if isinstance(data, dict):
        code = str(data.get("code") or "")
        pesan = str(data.get("message") or data.get("error") or "")
        return (f"{code}: {pesan}" if code and pesan
                else code or pesan or str(status_code))[:220]
    return str(status_code)


_PROFILE_OK = set()   # (key_id, nama profile) sudah dipastikan ada
_PROXY_OK = {}        # (key_id, sidik config) -> proxy id
_CACHE_LOCK = threading.Lock()


def _pastikan_profile(api_key, nama_profile):
    kid = kernel_key_id(api_key)
    with _CACHE_LOCK:
        if (kid, nama_profile) in _PROFILE_OK:
            return
    try:
        r = requests.post(KERNEL_BASE + "/profiles",
                          headers=_headers(api_key),
                          json={"name": nama_profile}, timeout=T_CREATE)
    except requests.RequestException as e:
        raise StageTimeout("create profile", type(e).__name__)
    if r.status_code in (200, 201, 409):
        with _CACHE_LOCK:
            _PROFILE_OK.add((kid, nama_profile))
        return
    try:
        data = r.json()
    except Exception:
        data = {}
    pesan = _pesan_error(data, r.status_code)
    kind = _key_habis_pesan(pesan, r.status_code)
    if kind:
        err = KernelError(f"Kernel key {kind}: {pesan}")
        err.key_habis = kind
        raise err
    if r.status_code in (408, 502, 503, 504):
        raise StageTimeout("create profile", f"HTTP {r.status_code}")
    raise KernelError(f"Kernel buat profile gagal: {pesan}")


def org_usage(api_key):
    """GET /org/usage: usage ORGANISASI key ini (bukan per key;
    docs tidak menyediakan saldo/pemakaian per API key).
    Return dict status organisasi, key asli tidak pernah keluar:
    {status: ok|kredit_habis|cap|tidak_tersedia|error, info,
     credit_balance, net_spend, cap_reached, as_of}."""
    out = {"status": "error", "info": "", "credit_balance": None,
           "net_spend": None, "cap_reached": False, "as_of": ""}
    if not api_key:
        out["info"] = "API key belum diisi"
        return out
    try:
        r = requests.get(KERNEL_BASE + "/org/usage",
                         headers=_headers(api_key), timeout=T_CREATE)
    except requests.RequestException as e:
        out["info"] = "usage organisasi tidak terjangkau: " + type(e).__name__
        return out
    try:
        data = r.json()
    except Exception:
        data = {}
    if r.status_code == 503 or (isinstance(data, dict)
                                and data.get("code") == "billing_unavailable"):
        out["status"] = "tidak_tersedia"
        out["info"] = "usage sementara tidak tersedia (503 billing_unavailable), bukan saldo nol"
        return out
    if r.status_code >= 400 or not isinstance(data, dict):
        out["info"] = ("usage organisasi ditolak HTTP "
                       f"{r.status_code}: {_pesan_error(data, r.status_code)}")
        return out
    def _angka(*nama):
        for n in nama:
            v = data.get(n)
            if v is not None:
                try:
                    return float(v)
                except (TypeError, ValueError):
                    pass
        return None
    out["credit_balance"] = _angka("credit_balance_usd", "credit_balance",
                                   "credits_balance_usd", "balance_usd")
    out["net_spend"] = _angka("net_spend_usd", "net_spend")
    cap = data.get("spending_cap") or {}
    out["cap_reached"] = bool(isinstance(cap, dict) and cap.get("reached"))
    out["as_of"] = str(data.get("as_of") or "")[:40]
    if out["cap_reached"]:
        out["status"] = "cap"
        out["info"] = "Cap organisasi tercapai — session baru ditolak 403"
    elif (out["credit_balance"] is not None
          and out["credit_balance"] <= 0
          and (out["net_spend"] or 0) > 0):
        out["status"] = "kredit_habis"
        out["info"] = "Kredit organisasi habis (trial/kredit $5 habis)"
    else:
        out["status"] = "ok"
        out["info"] = "Kredit organisasi masih ada"
    return out


def ensure_profile(api_key, account):
    """Buat/impor profile Kernel akun ini di org API key tetapnya."""
    if not api_key:
        raise KernelError("API key Kernel belum terikat ke akun ini")
    _pastikan_profile(api_key, kernel_profile_name(account))
    return kernel_profile_name(account)


def retrieve_session(api_key, session_id, account=None):
    """Ambil session lama yang masih standby (GET /browsers/{id}).

    Return dict session sama seperti create_session dengan
    _created=False, atau None kalau terbukti sudah tidak ada
    (404). Error sementara dilempar StageTimeout supaya panel
    TIDAK bikin session duplikat membabi buta."""
    if not api_key or not session_id:
        return None
    try:
        r = requests.get(f"{KERNEL_BASE}/browsers/{session_id}",
                         headers=_headers(api_key), timeout=T_CREATE)
    except requests.RequestException as e:
        raise StageTimeout("retrieve browser", type(e).__name__)
    if r.status_code == 404:
        return None
    try:
        data = r.json()
    except Exception:
        raise KernelError(f"Kernel HTTP {r.status_code} bukan JSON")
    if r.status_code < 400 and data.get("cdp_ws_url"):
        return {"id": data.get("session_id") or session_id,
                "websocketUrl": data["cdp_ws_url"],
                "profileId": kernel_profile_name(account or {}),
                "live_view_url": data.get("browser_live_view_url") or "",
                "_created": False, "_profile_recreated": False}
    pesan = _pesan_error(data, r.status_code)
    if r.status_code in (400, 404, 410) and any(
            x in pesan.lower() for x in
            ("not found", "does not exist", "expired", "deleted")):
        return None
    kind = _key_habis_pesan(pesan, r.status_code)
    if kind:
        err = KernelError(f"Kernel key {kind}: {pesan}")
        err.key_habis = kind
        raise err
    if r.status_code in (408, 502, 503, 504, 529):
        raise StageTimeout("retrieve browser", f"HTTP {r.status_code}")
    raise KernelError(f"Kernel ambil session lama gagal: {pesan}")


def _pastikan_proxy_custom(api_key, settings):
    """Proxy Egi sendiri -> proxy id Kernel (cache per key+config).
    Plan Free menolak configurable/BYO proxy: error jelas, tidak
    fallback ke proxy bawaan/direct diam-diam."""
    scheme = str(settings.get("proxy_scheme") or "http").lower()
    if scheme not in ("http", "https"):
        raise KernelError(
            "proxy custom Kernel hanya http/https — scheme "
            f"{scheme} tidak didukung, ganti di Setting atau matikan proxy")
    host = str(settings.get("proxy_host") or "").strip()
    user = str(settings.get("proxy_user") or "").strip()
    pw = str(settings.get("proxy_pass") or "")
    try:
        port = int(settings.get("proxy_port") or 0)
    except (TypeError, ValueError):
        port = 0
    sidik = hashlib.sha256(
        f"{scheme}|{host}|{port}|{user}|{pw}".encode()).hexdigest()[:16]
    kid = kernel_key_id(api_key)
    with _CACHE_LOCK:
        if (kid, sidik) in _PROXY_OK:
            return _PROXY_OK[(kid, sidik)]
    nama = f"panel-proxy-{sidik}"
    body = {"type": "custom", "name": nama, "protocol": scheme,
            "config": {"host": host, "port": port,
                       "username": user, "password": pw}}
    try:
        r = requests.post(KERNEL_BASE + "/proxies",
                          headers=_headers(api_key), json=body,
                          timeout=T_CREATE)
        if r.status_code == 409:
            # Sudah pernah dibuat: cari id-nya dari daftar proxy.
            r2 = requests.get(KERNEL_BASE + "/proxies",
                              headers=_headers(api_key), timeout=T_CREATE)
            data2 = r2.json() if r2.status_code < 400 else {}
            daftar = data2 if isinstance(data2, list) else (
                data2.get("data") or data2.get("proxies") or [])
            for item in daftar:
                if isinstance(item, dict) and item.get("name") == nama:
                    with _CACHE_LOCK:
                        _PROXY_OK[(kid, sidik)] = item.get("id") or ""
                    return item.get("id") or ""
            raise KernelError("proxy custom Kernel sudah ada tapi "
                              "id tidak ketemu di daftar proxy")
    except requests.RequestException as e:
        raise StageTimeout("create proxy", type(e).__name__)
    try:
        data = r.json()
    except Exception:
        data = {}
    if r.status_code < 400 and data.get("id"):
        with _CACHE_LOCK:
            _PROXY_OK[(kid, sidik)] = data["id"]
        return data["id"]
    pesan = _pesan_error(data, r.status_code)
    if r.status_code == 403 or "insufficient_plan" in pesan.lower():
        raise KernelError(
            "proxy custom ditolak plan Kernel ini (plan Free tidak "
            "mengizinkan proxy sendiri) — matikan proxy di Setting "
            f"untuk pakai proxy bawaan Kernel. Detail: {pesan}")
    kind = _key_habis_pesan(pesan, r.status_code)
    if kind:
        err = KernelError(f"Kernel key {kind}: {pesan}")
        err.key_habis = kind
        raise err
    raise KernelError(f"Kernel buat proxy custom gagal: {pesan}")


IG_LOGIN_URL = "https://www.instagram.com/accounts/login/"
# Jalur cadangan LOGIN IG MANUAL: consent flow Instagram bisa
# redirect loop di www walau data situs sudah dibersihkan total
# (terbukti di HP Egi 31 Des 2026), jadi coba beberapa alamat
# masuk berurutan sampai form/tombol login benar-benar tampil.
IG_LOGIN_CANDIDATES = (
    "https://www.instagram.com/accounts/login/",
    "https://m.instagram.com/accounts/login/",
    "https://www.instagram.com/accounts/login/?hl=en",
    "https://www.instagram.com/",
)


def buat_live_view_control(api_key, session_id, ttl_detik=3600):
    """URL Live View scope control + ttl terbatas (docs Kernel:
    POST /browsers/{id}/live_view). Return "" bila gagal —
    pemanggil fallback browser_live_view_url session. URL ini
    kredensial kendali: jangan pernah di-log."""
    if not api_key or not session_id:
        return ""
    try:
        r = requests.post(
            f"{KERNEL_BASE}/browsers/{session_id}/live_view",
            headers=_headers(api_key),
            json={"scope": "control",
                  "ttl_seconds": int(ttl_detik)},
            timeout=T_CREATE)
        data = r.json()
    except Exception:
        return ""
    if r.status_code < 400 and isinstance(data, dict) \
            and data.get("url"):
        return str(data["url"])
    return ""


def delete_session_terverifikasi(api_key, session_id):
    """DELETE browser, return True hanya bila Kernel mengonfirmasi
    (2xx) atau session sudah tidak ada (404). Profil
    save_changes tersimpan saat browser dihapus."""
    if not session_id:
        return True
    if not api_key:
        return False
    for _ in range(2):
        try:
            r = requests.delete(
                f"{KERNEL_BASE}/browsers/{session_id}",
                headers=_headers(api_key), timeout=T_RELEASE)
            if r.status_code < 400 or r.status_code == 404:
                return True
        except Exception:
            pass
    return False


def _domain_ig(domain):
    d = str(domain or "").strip().lower().lstrip(".")
    return d == "instagram.com" or d.endswith(".instagram.com")


def _hapus_cookie_ig(context, page):
    """Hapus HANYA cookie instagram.com + subdomain dari
    context akun ini (cookie lama bikin consent redirect loop
    ERR_TOO_MANY_REDIRECTS). Cookie situs lain tidak disentuh,
    profil Kernel tidak dihapus. Return jumlah terhapus;
    lempar exception bila gagal."""
    semua = context.cookies() or []
    target = [c for c in semua if _domain_ig(c.get("domain"))]
    if not target:
        return 0
    cdp = None
    try:
        cdp = context.new_cdp_session(page)
        for c in target:
            cdp.send("Network.deleteCookies", {
                "name": c["name"],
                "domain": c.get("domain") or ".instagram.com",
                "path": c.get("path") or "/"})
    except Exception:
        # Fallback Playwright clear_cookies per cookie IG saja.
        for c in target:
            context.clear_cookies(
                name=c["name"],
                domain=c.get("domain") or ".instagram.com",
                path=c.get("path") or "/")
    finally:
        if cdp is not None:
            try:
                cdp.detach()
            except Exception:
                pass
    return len(target)


IG_ORIGINS = ("https://www.instagram.com",
              "https://instagram.com")
# Skema CDP Storage.clearDataForOrigin: storageTypes daftar
# dipisah koma dari enum StorageType.
IG_STORAGE_TYPES = ("cookies,local_storage,session_storage,"
                    "cache_storage,indexeddb,service_workers")


def _jumlah_cookie_ig(context):
    """Hitung cookie IG saja (angka, tanpa nama/nilai)."""
    return sum(1 for c in (context.cookies() or [])
               if _domain_ig(c.get("domain")))


def _bersih_data_ig_menyeluruh(context, page):
    """Bersihkan data situs Instagram MENYELURUH di session
    manual akun ini sebelum goto login.

    Clear per cookie yang terlihat context.cookies() terbukti
    tidak cukup di profil nyata (31 Des 2026: tetap
    ERR_TOO_MANY_REDIRECTS sesudah clear), jadi sekarang:
    Storage.clearDataForOrigin kedua origin IG (cookies,
    local/session storage, cache storage, IndexedDB, service
    workers) + Network.clearBrowserCookies/Cache + hapus
    per cookie sisa. Profil Kernel per akun ini khusus akun
    IG itu dan ini hanya session manualnya, jadi membersihkan
    seluruh cookie browser manual ini dapat diterima.
    Return {terhapus, tersisa, gagal} — angka saja, nama/nilai
    cookie tidak pernah dicatat."""
    sebelum = _jumlah_cookie_ig(context)
    gagal = []
    cdp = None
    try:
        cdp = context.new_cdp_session(page)
    except Exception:
        gagal.append("cdp")
    if cdp is not None:
        try:
            for origin in IG_ORIGINS:
                try:
                    cdp.send("Storage.clearDataForOrigin", {
                        "origin": origin,
                        "storageTypes": IG_STORAGE_TYPES})
                except Exception:
                    gagal.append("storage")
            for metode in ("Network.clearBrowserCookies",
                           "Network.clearBrowserCache"):
                try:
                    cdp.send(metode, {})
                except Exception:
                    gagal.append(metode)
        finally:
            try:
                cdp.detach()
            except Exception:
                pass
    # Sisa yang masih terlihat: hapus per cookie seperti lama.
    try:
        _hapus_cookie_ig(context, page)
    except Exception:
        gagal.append("per-cookie")
    try:
        tersisa = _jumlah_cookie_ig(context)
    except Exception:
        tersisa = -1
        gagal.append("verifikasi")
    return {"terhapus": max(0, sebelum - max(tersisa, 0)),
            "tersisa": tersisa, "gagal": gagal}


def _status_halaman_login(page):
    """(siap, loop): siap = form login (input username/password)
    atau tombol Log in benar-benar tampil di DOM; loop = consent
    / error redirect Chrome. Hanya membaca DOM: tidak mengklik,
    tidak mengisi form apa pun."""
    url = str(getattr(page, "url", "") or "")
    if "/consent/" in url or "user_cookie_choice" in url:
        return "", True
    try:
        isi = str(page.content() or "")
    except Exception:
        isi = ""
    if "ERR_TOO_MANY_REDIRECTS" in isi \
            or "redirected you too many times" in isi:
        return "", True
    # Deteksi DOM sungguhan lewat evaluate bila tersedia.
    try:
        hasil = page.evaluate(
            "() => {"
            " const vis = e => !!e && e.offsetParent !== null;"
            " const pw = document.querySelector("
            "   'input[type=password]');"
            " const un = document.querySelector("
            "   'input[name=username],input[autocomplete=username]');"
            " if (vis(pw) || vis(un)) return 'form';"
            " const els = document.querySelectorAll("
            "   'button,a,[role=button]');"
            " for (const e of els) {"
            "   const t = (e.innerText || e.textContent || '')"
            "     .trim().toLowerCase();"
            "   if (vis(e) && (t === 'log in' || t === 'login'"
            "       || t === 'masuk')) return 'tombol'; }"
            " return ''; }")
        if hasil in ("form", "tombol"):
            return hasil, False
        if hasil == "":
            # DOM terbaca dan tidak ada form/tombol: jangan
            # menebak dari HTML mentah.
            return "", False
    except Exception:
        pass
    # Fallback HTML mentah (evaluate tidak tersedia).
    rendah = isi.lower()
    if 'type="password"' in rendah or "type='password'" in rendah \
            or 'name="username"' in rendah \
            or "name='username'" in rendah:
        return "form", False
    if ">log in<" in rendah or ">login<" in rendah \
            or ">masuk<" in rendah:
        return "tombol", False
    return "", False


def _goto_login(page, url=IG_LOGIN_URL):
    """Goto satu alamat masuk IG, tunggu stabil, deteksi form.

    Return (siap, loop). Tidak mengklik tombol login/signup dan
    tidak mengisi form: Egi login sendiri di Live View."""
    page.goto(url, wait_until="commit", timeout=T_GOTO_MS)
    # Tunggu halaman stabil sebentar (redirect consent / render
    # form butuh waktu); gagal tunggu bukan kegagalan fatal.
    try:
        page.wait_for_load_state("domcontentloaded",
                                 timeout=5000)
    except Exception:
        pass
    try:
        page.wait_for_timeout(1500)
    except Exception:
        pass
    return _status_halaman_login(page)


def _alamat_ringkas(url):
    """Hostname+path saja untuk info panel (tanpa query)."""
    try:
        from urllib.parse import urlparse
        u = urlparse(str(url or ""))
        return (u.hostname or "") + (u.path or "/")
    except Exception:
        return "instagram.com/accounts/login/"


def _navigasi_login(session):
    """Arahkan browser manual ke form login IG, anti consent loop.

    Return {ok, info}. Urutan: about:blank, bersih-bersih total
    data IG, lalu coba IG_LOGIN_CANDIDATES berurutan sampai form
    login / tombol Log in benar-benar tampil. Clear total hanya
    percobaan pertama dan sesudah alamat yang kena loop. Info
    menyebut alamat yang berhasil (hostname+path) atau semua
    gagal + angka cookie terhapus/tersisa. Tidak auto-isi form,
    tidak auto-klik Log in/Sign up."""
    info = []
    try:
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        try:
            browser = pw.chromium.connect_over_cdp(
                session["websocketUrl"], timeout=T_CDP_MS)
            try:
                context = (browser.contexts[0] if browser.contexts
                           else browser.new_context())
                page = (context.pages[0] if context.pages
                        else context.new_page())
                bersih = {"terhapus": 0, "tersisa": -1,
                          "gagal": []}
                perlu_bersih = True
                for url in IG_LOGIN_CANDIDATES:
                    if perlu_bersih:
                        try:
                            page.goto("about:blank",
                                      wait_until="commit",
                                      timeout=T_GOTO_MS)
                        except Exception:
                            pass
                        try:
                            bersih = _bersih_data_ig_menyeluruh(
                                context, page)
                        except Exception:
                            bersih = {"terhapus": 0,
                                      "tersisa": -1,
                                      "gagal": ["total"]}
                        perlu_bersih = False
                    siap, loop = "", False
                    try:
                        siap, loop = _goto_login(page, url)
                    except Exception:
                        # Goto gagal (timeout/redirect error):
                        # perlakukan seperti loop, coba alamat
                        # berikutnya sesudah bersih-bersih.
                        loop = True
                    if siap:
                        info.append(
                            "Form login Instagram tampil di "
                            f"{_alamat_ringkas(url)}"
                            + (" (tap tombol Log in di Live "
                               "View)." if siap == "tombol"
                               else "."))
                        info.append(
                            "Data Instagram lama dibersihkan: "
                            f"{bersih['terhapus']} cookie IG "
                            f"terhapus, {bersih['tersisa']} "
                            "tersisa.")
                        if bersih["gagal"]:
                            info.append(
                                "Sebagian bersih-bersih gagal "
                                f"({', '.join(bersih['gagal'])}).")
                        return {"ok": True,
                                "info": " ".join(info)}
                    if loop:
                        # Alamat ini muter: bersih total lagi
                        # sebelum alamat cadangan berikutnya.
                        perlu_bersih = True
                info.append(
                    "Semua alamat masuk Instagram gagal "
                    "menampilkan form login (kemungkinan "
                    "consent redirect loop di browser Kernel) "
                    f"sesudah data dibersihkan menyeluruh "
                    f"({bersih['terhapus']} cookie IG terhapus, "
                    f"{bersih['tersisa']} tersisa). Live View "
                    "tetap dibuka: tap address bar di Live View "
                    "lalu ketik m.instagram.com/accounts/login/ "
                    "manual, atau SELESAI LOGIN & TUTUP BROWSER "
                    "lalu coba LOGIN IG MANUAL lagi nanti.")
                return {"ok": False, "info": " ".join(info)}
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
        finally:
            try:
                pw.stop()
            except Exception:
                pass
    except Exception:
        info.append(
            "Browser belum diarahkan otomatis ke halaman login; "
            "tap address bar di Live View lalu ketik "
            "m.instagram.com/accounts/login/ manual.")
        return {"ok": False, "info": " ".join(info)}


def _hasil_navigasi(hasil):
    """Normalisasi hasil navigasi_login (dict baru / bool lama)."""
    if isinstance(hasil, dict):
        return bool(hasil.get("ok")), str(hasil.get("info") or "")
    if hasil:
        return True, ""
    return False, ("Browser belum diarahkan otomatis ke "
                   "halaman login; buka "
                   "instagram.com/accounts/login di tab "
                   "Live View.")


def manual_login_session(api_key, account, settings, _deps=None):
    """Session headful untuk LOGIN IG MANUAL (Live View kendali).

    Tanpa syarat cookie IG. Session lama dipakai ulang HANYA
    bila URL Live View control bisa dibuat untuknya (session
    tugas lama headless tidak punya Live View -> dihapus,
    profil tersimpan, lalu session headful baru dibuat dari
    profil yang sama dengan start_url halaman login IG).
    Return {session_id, live_view_url, info, reused, jalur,
    sessions_created}. URL tidak pernah di-log di sini. Jalur
    manual: proxy custom Egi bila dinyalakan, selain itu
    koneksi direct tanpa proxy bawaan/challenge handling.
    Session lama hanya dipakai ulang bila penanda jalurnya sama
    (session warisan proxy bawaan auto diganti baru)."""
    deps = dict(_deps or {})
    create = deps.get("create_session", create_session)
    retrieve = deps.get("retrieve_session", retrieve_session)
    release = deps.get("release_session", release_session)
    buat_url = deps.get("buat_live_view_control",
                        buat_live_view_control)
    navigasi = deps.get("navigasi_login", _navigasi_login)
    nama = account.get("nama") or ""
    jalur = jalur_login_manual(settings)
    with _POOL_LOCK:
        entry = _POOL.get(nama)
    if entry is not None and not entry.get("sudah_lepas"):
        if not entry["lock"].acquire(blocking=False):
            raise KernelError(
                "tugas akun ini sedang jalan di browser — tunggu "
                "selesai, lalu tap LOGIN IG MANUAL lagi")
        entry["lock"].release()
    sid_lama = str(account.get("kernel_session_id")
                   or account.get("kernel_last_session_id") or "")
    if sid_lama:
        session = retrieve(api_key, sid_lama, account)
        if session is not None:
            cocok = (account.get("kernel_manual_session_id") == sid_lama
                     and account.get("kernel_manual_jalur") == jalur)
            url = buat_url(api_key, session.get("id") or sid_lama) \
                if cocok else ""
            if url:
                try:
                    ok, info = _hasil_navigasi(navigasi(session))
                except Exception:
                    ok, info = _hasil_navigasi(False)
                return {"session_id": session.get("id") or sid_lama,
                        "live_view_url": url, "reused": True,
                        "sessions_created": 0, "jalur": jalur,
                        "info": (info + " " if info else "")
                        + f"Jalur: {jalur}."}
            # Live View control tidak bisa dibuat (session lama
            # headless) atau jalur session lama tidak cocok
            # (warisan proxy bawaan auto): hapus session itu,
            # profil tetap, buat session headful baru di bawah.
            if entry is not None:
                release_pooled(nama, paksa=True)
            else:
                release(api_key, sid_lama)
    if entry is not None and not entry.get("sudah_lepas"):
        release_pooled(nama, paksa=True)
    session = create(api_key, account, settings, manual_login=True)
    url = buat_url(api_key, session.get("id") or "") \
        or session.get("live_view_url") or ""
    if not url:
        raise KernelError(
            "Kernel tidak memberi URL Live View untuk session "
            "manual ini — coba lagi")
    # Clear cookie IG lama + goto login sesudah session dibuat
    # (bukan start_url: cookie profil harus bersih dulu).
    try:
        ok, info = _hasil_navigasi(navigasi(session))
    except Exception:
        ok, info = _hasil_navigasi(False)
    return {"session_id": session.get("id") or "",
            "live_view_url": url, "reused": False, "jalur": jalur,
            "sessions_created": 1 if session.get("_created", True)
            else 0,
            "info": (info + " " if info else "") + f"Jalur: {jalur}."}


def create_session(api_key, account, settings, manual_login=False):
    if not api_key:
        raise KernelError("API key Kernel belum diisi di Setting "
                          "(kotak <<< ISI API KEY KERNEL DI SINI >>>)")
    kurang = proxy_missing(settings)
    if kurang:
        raise KernelError("proxy nyala tapi belum lengkap: "
                         + ", ".join(kurang)
                         + " — lengkapi atau matikan proxy di Setting")
    if not manual_login and not pakai_cookie_ig(settings) \
            and not account.get("ig_login_manual"):
        raise KernelError("Belum login manual — tap LOGIN IG MANUAL")
    if not ig_cookies(account) and not manual_login \
            and not account.get("ig_login_manual"):
        raise KernelError("sessionid/full cookie IG kosong — cookie "
                         "IG tidak bisa di-inject, browser tidak dibuat. "
                         "Pakai LOGIN IG MANUAL di kartu akun.")
    nama_profile = kernel_profile_name(account)
    proxy_id = (_pastikan_proxy_custom(api_key, settings)
                if settings.get("proxy_on") else "")
    _pastikan_profile(api_key, nama_profile)
    for percobaan in range(2):
        body = kernel_payload(
            account, settings, api_key, proxy_id=proxy_id,
            headful=manual_login,
            # Manual: tanpa start_url, cookie IG dibersihkan
            # dulu via CDP baru goto login (anti redirect loop).
            # Viewport preset Mobile docs Kernel 390x844@60
            # supaya enak dikendalikan dari HP.
            viewport=({"width": 390, "height": 844,
                       "refresh_rate": 60}
                      if manual_login else None))
        if settings.get("proxy_on") and not body.get("proxy", {}).get("id"):
            raise KernelError(
                "proxy nyala tapi proxy custom Kernel kosong — "
                "lengkapi atau matikan proxy di Setting")
        try:
            r = requests.post(KERNEL_BASE + "/browsers",
                              headers=_headers(api_key), json=body,
                              timeout=T_CREATE)
        except requests.RequestException as e:
            raise StageTimeout("create browser", type(e).__name__)
        try:
            data = r.json()
        except Exception:
            raise KernelError(f"Kernel HTTP {r.status_code} bukan JSON")
        if r.status_code < 400 and data.get("cdp_ws_url"):
            return {"id": data.get("session_id") or "",
                    "websocketUrl": data["cdp_ws_url"],
                    "profileId": nama_profile,
                    "live_view_url": data.get("browser_live_view_url")
                    or "", "_created": True,
                    "_profile_recreated": bool(percobaan)}
        pesan = _pesan_error(data, r.status_code)
        # Profile belum ada di org key ini (cache basi / baru
        # rotate key): buat profile lalu coba sekali lagi, cookie
        # di-inject ulang ke profile baru itu.
        if percobaan == 0 and r.status_code in (400, 404) \
                and "profile" in pesan.lower():
            with _CACHE_LOCK:
                _PROFILE_OK.discard((kernel_key_id(api_key),
                                     nama_profile))
            _pastikan_profile(api_key, nama_profile)
            continue
        kind = _key_habis_pesan(pesan, r.status_code)
        if kind:
            err = KernelError(
                "Ditolak Kernel 403 — cek cap/saldo organisasi: " + pesan
                if kind == "ditolak403" else
                f"Kernel key {'kredit habis' if kind == 'kredit' else 'penuh (browser bersamaan)'}: {pesan}")
            err.key_habis = kind
            raise err
        if r.status_code in (408, 502, 503, 504, 529):
            raise StageTimeout("create browser", f"HTTP {r.status_code}")
        if r.status_code == 403:
            raise KernelError(
                f"Kernel menolak (403, cek plan/API key): {pesan}")
        err = KernelError(f"Kernel buat browser gagal: {pesan}")
        err.profile_expired = _profile_expired(pesan)
        raise err


def release_session(api_key, session_id):
    """DELETE browser: bebaskan slot + simpan profile
    (save_changes). Return 0 — estimasi kredit dihitung dari
    durasi aktif di _lepas_entry. Timeout inaktivitas 300 detik
    jadi pengaman terakhir kalau DELETE gagal."""
    if not session_id:
        return 0.0
    # DELETE yang gagal diam-diam = browser standby tetap makan
    # slot concurrency sampai timeout 300 detik. Coba 2x; 404 =
    # sudah terhapus, selesai. Status lain dicoba sekali lagi.
    for _ in range(2):
        try:
            r = requests.delete(
                f"{KERNEL_BASE}/browsers/{session_id}",
                headers=_headers(api_key), timeout=T_RELEASE)
            if r.status_code < 400 or r.status_code == 404:
                break
        except Exception:
            pass
    return 0.0


# ---------- pool session idle per akun (maks 12 menit) ----------
_POOL = {}
_POOL_LOCK = threading.Lock()
_REAPER_JALAN = False


def reuse_detik(settings):
    """Umur standby maks session tetap (detik, maks 72 jam)."""
    try:
        v = int((settings or {}).get("reuse_session_detik")
                or REUSE_MAKS_DETIK)
    except (TypeError, ValueError):
        v = REUSE_MAKS_DETIK
    return max(0, min(REUSE_MAKS_DETIK, v))


def _proxy_fingerprint(account, settings):
    bahan = "|".join(str(x) for x in (
        bool(settings.get("proxy_on")), settings.get("proxy_scheme"),
        settings.get("proxy_host"), settings.get("proxy_port"),
        settings.get("proxy_user"), account.get("proxy_salt") or 0,
        bool(settings.get("kernel_proxy_bawaan", True))))
    return hashlib.sha256(bahan.encode()).hexdigest()[:16]


def _sid_fingerprint(account, settings=None):
    # Cookie IG mati: sidik jari tidak tergantung cookie
    # tersimpan (tidak dipakai), profil login manual yang dipakai.
    if settings is not None and not pakai_cookie_ig(settings):
        return "login-manual"
    # Set cookie IG utuh: full cookie berubah = session idle lama
    # tidak valid, buat session baru + inject sekali ke profile.
    return ig_cookie_fingerprint(account)


def _entry_valid(entry, api_key, account, settings, now=None):
    now = time.time() if now is None else now
    batas = reuse_detik(settings)
    return bool(
        batas and entry and not entry.get("mau_lepas")
        and not entry.get("sudah_lepas")
        and entry.get("api_key") == api_key
        and entry.get("sid_fp") == _sid_fingerprint(account, settings)
        and bool(entry.get("pakai_cookie_ig")) == pakai_cookie_ig(settings)
        and entry.get("proxy_fp") == _proxy_fingerprint(account, settings)
        and bool(entry.get("hemat_media")) == bool(
            settings.get("hemat_media"))
        and now - entry["dibuat"] < batas)


def _di_thread_entry(entry, fn, tunggu_detik=None):
    """Jalankan fn di thread khusus entry ini.

    Playwright Sync API terikat thread pembuatnya: memakai/menutup
    browser dari thread lain = "Sync API inside the asyncio loop"
    (bug live 26 Des sesudah force release suspend/logout + session
    idle dipakai worker lain). Semua aksi Playwright satu session
    (connect, goto, klik, close, pw.stop) wajib satu thread ini."""
    ex = entry.get("executor")
    if ex is None or threading.get_ident() == entry.get("thread_id"):
        return fn()

    def jalan():
        entry["thread_id"] = threading.get_ident()
        return fn()

    fut = ex.submit(jalan)
    if tunggu_detik is None:
        return fut.result()
    try:
        return fut.result(timeout=tunggu_detik)
    except concurrent.futures.TimeoutError:
        return None  # antre di belakang aksi jalan; tetap dieksekusi


def _tutup_browser(entry):
    browser = entry.get("browser")
    entry["browser"] = None
    if browser is not None:
        try:
            browser.close()
        except Exception:
            pass
        pw = getattr(browser, "_pw", None)
        if pw is not None:
            try:
                pw.stop()
            except Exception:
                pass


def _lepas_entry(entry, release_fn=None):
    """Tutup browser + release session + callback reservasi key.
    Idempoten; return creditsUsed. Tutup browser SELALU di thread
    khusus entry (force release suspend/logout dari thread lain
    tidak lagi menyentuh Playwright langsung); release HTTP +
    callback slot jalan sekarang juga, slot bebas saat itu juga."""
    if not entry or entry.get("sudah_lepas"):
        return 0.0
    entry["sudah_lepas"] = True
    with _POOL_LOCK:
        if _POOL.get(entry["nama"]) is entry:
            del _POOL[entry["nama"]]
    _di_thread_entry(entry, lambda: _tutup_browser(entry),
                     tunggu_detik=10)
    ex = entry.get("executor")
    if ex is not None:
        ex.shutdown(wait=False)
    credits = 0.0
    try:
        credits = (release_fn or release_session)(
            entry["api_key"], entry["session"].get("id")) or 0.0
    except Exception:
        credits = 0.0
    if not credits and entry.get("aktif_mulai"):
        # Estimasi hanya durasi tugas aktif terakhir; standby
        # antar tugas tidak ditagih.
        credits = max(0.0, time.time() - entry["aktif_mulai"]) \
            * KERNEL_HEADLESS_PER_DETIK
    entry["credits"] = float(credits or 0)
    cb = entry.get("on_release")
    if cb:
        try:
            cb()
        except Exception:
            pass
    return entry["credits"]


def release_pooled(nama, paksa=False):
    """STOP akun: hapus session browser sekarang, slot bebas.
    paksa=True (suspend/logout): tutup walau lock lagi dipegang.
    Tanpa paksa, kalau lagi aksi tandai mau_lepas saja."""
    with _POOL_LOCK:
        entry = _POOL.get(nama)
    if not entry:
        return False
    if paksa:
        _lepas_entry(entry, entry.get("release_fn"))
        return True
    if entry["lock"].acquire(blocking=False):
        try:
            _lepas_entry(entry, entry.get("release_fn"))
        finally:
            entry["lock"].release()
    else:
        entry["mau_lepas"] = True
    return True


def disconnect_pooled(nama):
    """Putus CDP saja -> browser standby, session tetap sama.

    Tidak DELETE, tidak bebaskan slot key. Return True kalau ada
    session tetap akun ini."""
    with _POOL_LOCK:
        entry = _POOL.get(nama)
    if not entry or entry.get("sudah_lepas"):
        return False
    if entry["lock"].acquire(blocking=False):
        try:
            _di_thread_entry(entry, lambda: _tutup_browser(entry),
                             tunggu_detik=10)
            entry["context"] = entry["page"] = None
            entry["terakhir"] = time.time()
        finally:
            entry["lock"].release()
    return True


def lupakan_pooled(nama):
    """Buang entry pool akun ini TANPA DELETE session (session
    sudah dihapus terverifikasi oleh pemanggil). CDP ditutup."""
    with _POOL_LOCK:
        entry = _POOL.pop(nama, None)
    if not entry:
        return False
    entry["sudah_lepas"] = True
    _di_thread_entry(entry, lambda: _tutup_browser(entry),
                     tunggu_detik=10)
    ex = entry.get("executor")
    if ex is not None:
        ex.shutdown(wait=False)
    return True


def release_all_pooled():
    with _POOL_LOCK:
        nama_list = list(_POOL)
    for nama in nama_list:
        release_pooled(nama)


def pooled_info(nama):
    """Info session idle tanpa secret untuk status/log."""
    with _POOL_LOCK:
        entry = _POOL.get(nama)
    if not entry or entry.get("sudah_lepas"):
        return None
    now = time.time()
    return {"session_id": entry["session"].get("id") or "",
            "umur_detik": int(now - entry["dibuat"]),
            "idle_detik": int(now - entry["terakhir"]),
            "standby": entry.get("browser") is None,
            "sisa_detik": max(0, int(entry["batas"] - (now - entry["dibuat"])))}


def _reaper_loop():
    while True:
        time.sleep(30)
        now = time.time()
        with _POOL_LOCK:
            entries = list(_POOL.values())
        for entry in entries:
            if now - entry["dibuat"] >= entry["batas"]:
                if entry["lock"].acquire(blocking=False):
                    try:
                        _lepas_entry(entry, entry.get("release_fn"))
                    finally:
                        entry["lock"].release()


def _pastikan_reaper():
    global _REAPER_JALAN
    with _POOL_LOCK:
        if _REAPER_JALAN:
            return
        _REAPER_JALAN = True
    threading.Thread(target=_reaper_loop, daemon=True).start()


def _inject_cookies(context, account, profile_id="", api_key="",
                    profile_recreated=False, settings=None):
    """Inject cookie IG ke profile Kernel TETAP — sekali saja.

    Full cookie JSON = SEMUA cookie di-inject (sessionid,
    ds_user_id, csrftoken, mid, ig_did, datr, dst), bukan
    sessionid doang. Sesi berikutnya dengan profile yang sama:
    cookie yang sudah ada di profile dipakai apa adanya, TIDAK
    add_cookies/reinject lagi (itu yang bikin IG menghitung sesi
    baru terus). Inject lagi hanya kalau profile baru/dibuat
    ulang, cookie di profile kosong/hilang, atau set cookie
    berubah (fingerprint beda dari marker profile ini).
    TANPA clear_cookies (menghapus cookie profile = IG login).
    Return bukti tanpa secret: nama cookie + injected/tidak.
    Cookie IG MATI di Setting: TIDAK inject apa pun walau akun
    punya cookie tersimpan; hanya baca cookie profil hasil login
    manual sebagai bukti sessionid ada."""
    if settings is not None and not pakai_cookie_ig(settings):
        terbaca = []
        try:
            terbaca = context.cookies(
                "https://www.instagram.com/") or []
        except Exception:
            terbaca = []
        ada = {c.get("name"): str(c.get("value"))
               for c in terbaca if c.get("name")}
        ds = ds_user_id_from_sessionid(ada.get("sessionid") or "")
        return {"cookie_names": sorted(ada),
                "ds_match": bool(ds) and ada.get("ds_user_id") == ds,
                "sessionid_ada": "sessionid" in ada,
                "injected": False, "cookie_count": 0,
                "full_cookie": False, "marker": None,
                "cookie_ig_mati": True}
    cookies = ig_cookies(account)
    fp = ig_cookie_fingerprint(account)
    # Marker per key+profile: nama profile sama di org key lain
    # adalah profile berbeda, inject sekali di masing-masing.
    marker_key = (kernel_key_id(api_key) + ":" + str(profile_id).strip()
                  if api_key and str(profile_id or "").strip()
                  else str(profile_id or "").strip())
    markers = account.get("ig_cookie_profiles")
    if not isinstance(markers, dict):
        markers = {}
        account["ig_cookie_profiles"] = markers
    terbaca, baca_gagal = [], False
    try:
        terbaca = context.cookies("https://www.instagram.com/") or []
    except Exception:
        baca_gagal = True
    ada = {c.get("name"): str(c.get("value"))
           for c in terbaca if c.get("name")}
    # Semua cookie yang mau dipakai sudah persis ada di profile?
    lengkap = bool(cookies) and all(
        ada.get(c["name"]) == str(c["value"]) for c in cookies)
    marker_cocok = bool(marker_key and fp
                        and markers.get(marker_key) == fp)
    perlu_inject = bool(cookies) and (
        profile_recreated or not lengkap)
    if baca_gagal and marker_cocok and not profile_recreated:
        # Cookie profile tidak bisa dibaca tapi marker bilang set
        # ini sudah pernah di-inject ke profile tetap ini: percaya
        # profile, jangan reinject.
        perlu_inject = False
        lengkap = True
    injected = False
    if perlu_inject:
        context.add_cookies(cookies)
        injected = True
        try:
            terbaca = context.cookies(
                "https://www.instagram.com/") or terbaca
            ada = {c.get("name"): str(c.get("value"))
                   for c in terbaca if c.get("name")}
        except Exception:
            ada = {c["name"]: str(c["value"]) for c in cookies}
    if marker_key and fp and (injected or lengkap):
        markers[marker_key] = fp
    nama = sorted(ada) or [c["name"] for c in cookies]
    ds = ds_user_id_from_sessionid(
        next((c["value"] for c in cookies
              if c["name"] == "sessionid"), ""))
    return {"cookie_names": nama,
            "ds_match": bool(ds) and ada.get("ds_user_id") == ds,
            "sessionid_ada": "sessionid" in ada or lengkap,
            "injected": injected,
            "cookie_count": len(cookies),
            "full_cookie": len(account.get("ig_cookies") or []) > 2,
            "marker": ({"profile": marker_key, "fingerprint": fp}
                       if marker_key and fp and (injected or lengkap)
                       else None)}


def _bukti_login(bukti, settings, profile_id, page=None):
    """String bukti login tanpa secret untuk log/status."""
    bagian = ["cookie IG: " + (",".join(bukti.get("cookie_names") or [])
                               or "tidak terbaca"),
              "ds_user_id cocok" if bukti.get("ds_match")
              else "ds_user_id TIDAK cocok",
              "proxy rotate NYALA" if settings.get("proxy_on")
              else "proxy MATI",
              "profile Kernel tersimpan" if profile_id
              else "profile Kernel baru",
              ("cookie IG mati, login manual profil Kernel"
               if bukti.get("cookie_ig_mati")
               else f"full cookie {bukti.get('cookie_count')} di-inject sekali"
               if bukti.get("injected")
               else "cookie profile dipakai, tanpa reinject")]
    if page is not None:
        try:
            from urllib.parse import urlparse
            u = urlparse(page.url or "")
            bagian.append(f"halaman {u.netloc}{u.path}"[:90])
        except Exception:
            pass
    return "bukti: " + "; ".join(bagian)


def _page_text(page):
    try:
        return page.evaluate(
            "() => document.body ? document.body.innerText : ''") or ""
    except Exception:
        return ""


def _dismiss_dialogs(page):
    for teks in ("Not Now", "Nanti Saja", "Allow all cookies",
                 "Allow essential and optional cookies",
                 "Decline optional cookies"):
        try:
            btn = page.get_by_role("button", name=teks, exact=True)
            if btn.count() and btn.first.is_visible():
                btn.first.click(timeout=2000)
                page.wait_for_timeout(800)
        except Exception:
            pass


def _norm(teks):
    return " ".join(str(teks or "").strip().lower().split())


def _visible(loc):
    try:
        return bool(loc.count() and loc.first.is_visible())
    except Exception:
        return False


def _first_visible(loc):
    try:
        for i in range(min(loc.count(), 12)):
            item = loc.nth(i)
            if item.is_visible():
                return item
    except Exception:
        pass
    return None


def _tombol_ada(page, teks_list):
    """Cari tombol Follow/Like robust: role exact -> role contains ->
    button/a/[role=button] teks -> aria-label/title. Label IG sering
    berubah bahasa/format, exact saja gampang meleset."""
    wanted = [_norm(t) for t in teks_list]
    for teks in teks_list:
        try:
            btn = _first_visible(page.get_by_role(
                "button", name=teks, exact=True))
            if btn:
                return btn
        except Exception:
            pass
    pola = re.compile(r"^\s*(?:" + "|".join(
        re.escape(t) for t in teks_list) + r")\s*$", re.I)
    for selector in ("button", "a[role='button']", "[role='button']"):
        try:
            btn = _first_visible(page.locator(selector).filter(
                has_text=pola))
            if btn:
                return btn
        except Exception:
            pass
    for attr in ("aria-label", "title"):
        for teks in teks_list:
            try:
                btn = _first_visible(page.locator(
                    f'button[{attr}="{teks}"], '
                    f'a[{attr}="{teks}"], '
                    f'[role="button"][{attr}="{teks}"]'))
                if btn:
                    return btn
            except Exception:
                pass
    # terakhir: scan teks tombol yang terlihat (nested span dll)
    try:
        loc = page.locator("button, a[role='button'], [role='button']")
        for i in range(min(loc.count(), 80)):
            item = loc.nth(i)
            try:
                if item.is_visible() and _norm(item.inner_text()) in wanted:
                    return item
            except Exception:
                continue
    except Exception:
        pass
    return None


def _ikon_ada(page, label_list):
    for label in label_list:
        for selector in (
                f'svg[aria-label="{label}"]',
                f'button[aria-label="{label}"]',
                f'[role="button"][aria-label="{label}"]',
                f'[aria-label="{label}"]'):
            try:
                item = _first_visible(page.locator(selector))
                if item:
                    return item
            except Exception:
                pass
    return None


def _tunggu_tombol(page, cari, tunggu_ms, aksi):
    """Poll sampai tombol muncul; bedakan blank/private/not_found."""
    batas = time.time() + max(1, int(tunggu_ms or T_TUNGGU_MS)) / 1000
    while True:
        btn = cari()
        if btn:
            return btn
        status = classify_page(_page_text(page), getattr(page, "url", ""))
        if status == "not_found":
            raise TargetUnavailable(
                "not_found",
                f"target {aksi} tidak ditemukan / halaman tidak tersedia; "
                "tombol tidak ada, klik belum terjadi")
        if status == "private" and aksi == "like":
            raise TargetUnavailable(
                "private",
                "target Like private; postingan tidak bisa dibuka, "
                "klik belum terjadi")
        if time.time() >= batas:
            return None
        _dismiss_dialogs(page)
        try:
            page.wait_for_timeout(700)
        except Exception:
            time.sleep(0.7)



def _tunggu_siap(page, aksi):
    """Sesudah goto commit: poll tombol/status, jangan tunggu full load.

    Return status classify_page begitu halaman bermakna (ok/private/
    login/feedback/dst) atau tombol aksi sudah terlihat. Splash IG
    (logo saja, teks kosong) > T_SPLASH_MS -> StageTimeout supaya
    retry session tetap sama, bukan nunggu >1 menit."""
    batas = time.time() + T_SPLASH_MS / 1000
    dismiss_terakhir = 0.0
    while True:
        status = classify_page(_page_text(page), getattr(page, "url", ""))
        if status != "blank":
            return status
        # Tombol bisa muncul walau teks body belum terbaca.
        if aksi == "follow" and _tombol_ada(
                page, ("Follow", "Follow Back", "Ikuti", "Ikuti Balik",
                       "Following", "Requested", "Mengikuti", "Diminta")):
            return "ok"
        if aksi == "like" and _ikon_ada(
                page, ("Like", "Suka", "Unlike", "Batal Suka")):
            return "ok"
        if time.time() >= batas:
            raise StageTimeout(
                "IG splash/blank",
                f"halaman tidak kebuka {T_SPLASH_MS // 1000} detik "
                "sesudah goto (proxy lambat), klik belum terjadi")
        if time.time() - dismiss_terakhir > 3:
            dismiss_terakhir = time.time()
            _dismiss_dialogs(page)
        try:
            page.wait_for_timeout(500)
        except Exception:
            time.sleep(0.5)

def _label_tombol(page):
    label = []
    try:
        loc = page.locator("button, a[role='button'], [role='button']")
        for i in range(min(loc.count(), 40)):
            item = loc.nth(i)
            try:
                if not item.is_visible():
                    continue
                teks = _norm(item.inner_text())[:40]
                if teks and teks not in label:
                    label.append(teks)
                if len(label) >= 8:
                    break
            except Exception:
                continue
    except Exception:
        pass
    return ",".join(label) or "tidak ada tombol terlihat"


def _klik_ms(settings):
    try:
        return max(3000, min(30000, int(
            (settings or {}).get("klik_timeout_ms") or T_KLIK_MS)))
    except (TypeError, ValueError):
        return T_KLIK_MS


def _klasifikasi_tombol_hilang(page, aksi):
    """Tombol tidak ketemu: bedakan masalah akun vs tugas.

    Return (status, info) atau None kalau halaman ok tapi tombol
    memang tidak ada (skip+blacklist tugas, bukan parkir akun)."""
    status = classify_page(_page_text(page), getattr(page, "url", ""))
    if status == "ok":
        # Teks body terbaca tapi tombol aksi tidak ada: cek label
        # tombol yang terlihat — "open instagram,log in,sign up"
        # adalah halaman login (LOGOUT), bukan MACET.
        if classify_page(_label_tombol(page),
                         getattr(page, "url", "")) == "login":
            status = "login"
    if status in ("login", "suspend", "feedback", "rate_limit",
                  "please_wait", "proxy_failed"):
        return status, (f"tombol {aksi} tidak ketemu, halaman "
                        f"{status}; klik belum terjadi")
    if status == "private":
        return "private", (f"target {aksi} private dan tombol "
                           "tidak ketemu; klik belum terjadi")
    if status == "blank":
        return "blank", (f"halaman IG blank, tombol {aksi} tidak "
                         "muncul; klik belum terjadi")
    if status == "not_found":
        return "not_found", (f"target {aksi} tidak ditemukan; "
                             "klik belum terjadi")
    return None


def _klik_follow(page, tunggu_ms=T_TUNGGU_MS, klik_ms=T_KLIK_MS):
    """Return info jelas. Private tetap dicoba kalau tombol Follow ada."""
    sudah = ("Following", "Requested", "Mengikuti", "Diminta")
    if _tombol_ada(page, sudah):
        return "sudah follow (tombol Following/Requested terlihat)"
    btn = _tunggu_tombol(
        page,
        lambda: _tombol_ada(page, ("Follow", "Follow Back",
                                   "Ikuti", "Ikuti Balik")),
        tunggu_ms, "follow")
    if btn is None:
        if _tombol_ada(page, sudah):
            return "sudah follow (tombol Following/Requested terlihat)"
        kelas = _klasifikasi_tombol_hilang(page, "follow")
        if kelas:
            raise TargetUnavailable(kelas[0], kelas[1])
        return None
    try:
        btn.click(timeout=klik_ms)
    except Exception as e:
        # Klik timeout: verifikasi status dulu sebelum uncertain.
        try:
            page.wait_for_timeout(1500)
        except Exception:
            pass
        if _tombol_ada(page, sudah):
            return ("klik follow berhasil (terverifikasi sesudah "
                    "klik timeout)")
        raise ClickUncertain(f"klik follow uncertain: "
                             f"{type(e).__name__}")
    for _ in range(3):
        page.wait_for_timeout(1200)
        if _tombol_ada(page, sudah):
            return "klik follow berhasil (status Following/Requested)"
    return "klik follow terkirim (status sesudah klik belum terbaca)"


def _klik_like(page, tunggu_ms=T_TUNGGU_MS, klik_ms=T_KLIK_MS):
    if _ikon_ada(page, ("Unlike", "Batal Suka")):
        return "sudah like (ikon Unlike terlihat)"
    ikon = _tunggu_tombol(
        page, lambda: _ikon_ada(page, ("Like", "Suka")),
        tunggu_ms, "like")
    if ikon is None:
        if _ikon_ada(page, ("Unlike", "Batal Suka")):
            return "sudah like (ikon Unlike terlihat)"
        kelas = _klasifikasi_tombol_hilang(page, "like")
        if kelas:
            raise TargetUnavailable(kelas[0], kelas[1])
        return None
    try:
        ikon.click(timeout=klik_ms)
    except Exception as e:
        try:
            page.wait_for_timeout(1500)
        except Exception:
            pass
        if _ikon_ada(page, ("Unlike", "Batal Suka")):
            return ("klik like berhasil (terverifikasi sesudah "
                    "klik timeout)")
        raise ClickUncertain(f"klik like uncertain: {type(e).__name__}")
    for _ in range(3):
        page.wait_for_timeout(1000)
        if _ikon_ada(page, ("Unlike", "Batal Suka")):
            return "klik like berhasil (ikon Unlike terlihat)"
    return "klik like terkirim (status sesudah klik belum terbaca)"


def _screenshot(page, account):
    try:
        import os
        folder = os.path.join(DATA_DIR, "screenshots")
        os.makedirs(folder, exist_ok=True)
        nama = "".join(c for c in str(account.get("nama") or "akun")
                       if c.isalnum() or c in "._-")
        page.screenshot(path=os.path.join(
            folder, f"{nama}-{int(time.time())}.png"))
    except Exception:
        pass


def _buat_entry(api_key, account, settings, deps):
    """Reconnect session tetap lama kalau masih standby; buat baru
    HANYA kalau belum ada / terbukti sudah tidak ada (404)."""
    create = deps.get("create_session", create_session)
    retrieve = deps.get("retrieve_session", retrieve_session)
    session = None
    sid_lama = str(account.get("kernel_session_id")
                   or account.get("kernel_last_session_id") or "")
    if sid_lama:
        session = retrieve(api_key, sid_lama, account)
    if session is None:
        session = create(api_key, account, settings)
    dibuat_baru = bool(session.pop("_created", True))
    profile_recreated = bool(session.pop("_profile_recreated", False))
    profile_id = session.get("profileId") or (
        "" if profile_recreated
        else account.get("kernel_profile_id") or "")
    entry = {
        "nama": account.get("nama") or "",
        "api_key": api_key, "session": session,
        "profile_id": profile_id,
        "profile_recreated": profile_recreated,
        "dibuat": time.time(), "terakhir": time.time(),
        "aktif_mulai": time.time(), "dibuat_baru": dibuat_baru,
        "batas": reuse_detik(settings) or REUSE_MAKS_DETIK,
        "sid_fp": _sid_fingerprint(account, settings),
        "pakai_cookie_ig": pakai_cookie_ig(settings),
        "proxy_fp": _proxy_fingerprint(account, settings),
        "proxy_on": bool(settings.get("proxy_on")),
        "hemat_media": bool(settings.get("hemat_media")),
        "lock": threading.Lock(), "mau_lepas": False,
        "sudah_lepas": False, "credits": 0.0,
        "release_fn": deps.get("release_session", release_session),
        "on_release": deps.get("on_session_release"),
        "browser": None, "context": None, "page": None, "bukti": None,
        "executor": concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="kernel-session"),
        "thread_id": None, "deps": deps,
    }
    try:
        _di_thread_entry(entry, lambda: _connect_entry(
            entry, session, account, deps, settings))
    except BaseException:
        if dibuat_baru:
            _lepas_entry(entry, entry["release_fn"])
        else:
            # Reconnect gagal sesaat: jangan DELETE session lama.
            _tutup_browser(entry)
            try:
                entry["executor"].shutdown(wait=False)
            except Exception:
                pass
        raise
    return entry


def _connect_entry(entry, session, account, deps, settings=None):
    """Connect CDP + inject cookie (hanya bila Pakai cookie IG
    ON) — jalan di thread entry."""
    try:
        if deps.get("connect"):
            browser = deps["connect"](session)
        else:
            from playwright.sync_api import sync_playwright
            pw = sync_playwright().start()
            try:
                browser = pw.chromium.connect_over_cdp(
                    session["websocketUrl"], timeout=T_CDP_MS)
            except Exception as e:
                try:
                    pw.stop()
                except Exception:
                    pass
                if _is_timeout_error(e):
                    raise StageTimeout("connect CDP", type(e).__name__)
                raise
            browser._pw = pw  # ditutup saat session dilepas
        entry["browser"] = browser
        context = (browser.contexts[0] if browser.contexts
                   else browser.new_context())
        entry["context"] = context
        if entry.get("hemat_media"):
            try:
                context.route(
                    "**/*",
                    lambda route: route.abort()
                    if route.request.resource_type in ("image", "media")
                    else route.continue_())
            except Exception:
                pass
        try:
            pr_cookies = [{"name": n, "value": str(account.get(k) or ""),
                           "domain": ".pr.social", "path": "/",
                           "secure": True, "httpOnly": True}
                          for n, k in (("door", "cookie_door"),
                                       ("token", "cookie_token"),
                                       ("kd", "cookie_kd"))
                          if account.get(k)]
            if pr_cookies:
                context.add_cookies(pr_cookies)
        except Exception:
            pass
        entry["bukti"] = _inject_cookies(
            context, account, profile_id=entry.get("profile_id") or "",
            api_key=entry.get("api_key") or "",
            profile_recreated=bool(entry.get("profile_recreated")),
            settings=settings)
        entry["page"] = (context.pages[0] if context.pages
                         else context.new_page())
    except BaseException:
        _tutup_browser(entry)
        raise


def _session_mati(e):
    teks = f"{type(e).__name__}: {e}".lower()
    return any(x in teks for x in (
        "target page, context or browser has been closed",
        "browser has been closed", "target closed",
        "session not found", "browser not found", "404"))


def _attempt_once(api_key, account, settings, url, aksi, deps):
    """Satu percobaan dengan session TETAP akun ini.

    Session sama dipakai ulang antar tugas (CDP diputus ->
    standby). DELETE hanya kalau session terbukti mati saat
    reconnect atau konfigurasi cookie/proxy/key berubah;
    sesudah itu SATU session pengganti. Timeout/blank/proxy
    gagal sebelum klik TIDAK bikin session baru."""
    nama = account.get("nama") or ""
    batas = reuse_detik(settings)
    simpan = bool(batas and deps.get("simpan_session", True))
    entry = None
    dipakai_ulang = False
    sessions_created = 0
    credits = 0.0
    with _POOL_LOCK:
        lama = _POOL.get(nama)
    if lama is not None:
        lama["lock"].acquire()
        if _entry_valid(lama, api_key, account, settings) and simpan:
            entry = lama
            dipakai_ulang = True
            if deps.get("on_session_release"):
                entry["on_release"] = deps["on_session_release"]
            entry["release_fn"] = deps.get(
                "release_session", release_session)
            entry["deps"] = deps
            entry["aktif_mulai"] = time.time()
            try:
                _di_thread_entry(entry, lambda: _connect_entry(
                    entry, entry["session"], account, deps, settings))
            except Exception as e:
                if not _session_mati(e):
                    lama["lock"].release()
                    raise
                credits += _lepas_entry(entry, entry["release_fn"])
                lama["lock"].release()
                entry = None
                dipakai_ulang = False
                account["kernel_session_id"] = ""
                account["kernel_last_session_id"] = ""
        else:
            credits += _lepas_entry(lama, lama.get("release_fn"))
            lama["lock"].release()
            account["kernel_session_id"] = ""
            account["kernel_last_session_id"] = ""
    if entry is None:
        entry = _buat_entry(api_key, account, settings, deps)
        sessions_created = 1 if entry.get("dibuat_baru") else 0
        dipakai_ulang = not entry.get("dibuat_baru")
        entry["lock"].acquire()
        if simpan:
            with _POOL_LOCK:
                _POOL[nama] = entry
            _pastikan_reaper()
    try:
        hasil = _di_thread_entry(
            entry, lambda: _attempt_pakai(
                entry, account, settings, url, aksi))
        hasil["session_reused"] = dipakai_ulang
        hasil["sessions_created"] = sessions_created
        hasil["session_age_detik"] = int(time.time() - entry["dibuat"])
        hasil["session_id"] = entry["session"].get("id") or ""
        boleh_simpan = bool(
            simpan and not entry.get("mau_lepas")
            and time.time() - entry["dibuat"] < batas)
        hasil["session_alive"] = boleh_simpan
        hasil["session_deleted"] = not boleh_simpan
        if boleh_simpan:
            entry["terakhir"] = time.time()
            _di_thread_entry(entry, lambda: _tutup_browser(entry))
            entry["context"] = entry["page"] = None
            hasil["info"] = (hasil.get("info") or "") + (
                "; session Kernel tetap standby"
                if dipakai_ulang else
                "; session Kernel tetap dibuat sekali, standby")
        else:
            credits += _lepas_entry(entry, entry["release_fn"])
        return hasil
    except BaseException:
        try:
            _di_thread_entry(entry, lambda: _tutup_browser(entry),
                             tunggu_detik=10)
            entry["context"] = entry["page"] = None
            entry["terakhir"] = time.time()
        except Exception:
            pass
        raise
    finally:
        entry["lock"].release()
        box = deps.get("_credits_box")
        if box is not None:
            box["value"] = credits
        sbox = deps.get("_sessions_box")
        if sbox is not None:
            sbox["value"] = sessions_created


def _attempt_pakai(entry, account, settings, url, aksi):
    """Aksi di session yang sudah connect. Return dict hasil."""
    page = entry["page"]
    bukti = entry["bukti"]
    profile_id = entry["profile_id"]
    session_id = entry["session"].get("id") or ""
    profile_recreated = entry["profile_recreated"]

    def hasil(status, info, clicked=False):
        return {"status": status, "info": info, "clicked": clicked,
                "profile_id": profile_id, "session_id": session_id,
                "profile_recreated": profile_recreated,
                "ig_cookie_injected": bool(bukti.get("injected")),
                "ig_cookie_marker": bukti.get("marker")}

    if not bukti.get("sessionid_ada"):
        return hasil("login",
                     ("profil belum login IG — LOGIN IG MANUAL lagi; "
                      if bukti.get("cookie_ig_mati") else
                      "cookie sessionid tidak terbaca di profile; ")
                     + _bukti_login(bukti, settings, profile_id))
    try:
        # commit = respons pertama diterima. JANGAN
        # domcontentloaded/load: lewat proxy lambat IG nyangkut
        # splash >1 menit. Tombol/status di-poll di _tunggu_siap.
        page.goto(url, wait_until="commit", timeout=T_GOTO_MS)
    except Exception as e:
        teks = str(e)
        if classify_page(teks, url) == "proxy_failed":
            return hasil("proxy_failed",
                         "proxy gagal di tahap goto: "
                         + classify_proxy_error(teks))
        if _is_timeout_error(e):
            raise StageTimeout("goto", type(e).__name__)
        raise
    # Poll tombol/status maks T_SPLASH_MS; splash/blank lebih lama
    # -> StageTimeout -> retry session tetap sama.
    status = _tunggu_siap(page, aksi)
    _dismiss_dialogs(page)
    status = classify_page(_page_text(page), page.url)
    if status == "blank":
        status = "ok"  # tombol terlihat walau teks kosong
    if status == "not_found":
        return hasil("not_found",
                     "target tidak ditemukan / halaman tidak tersedia; "
                     "klik belum terjadi; " + _bukti_login(
                         bukti, settings, profile_id, page))
    if status == "private" and aksi != "follow":
        return hasil("private",
                     "target private; konten tidak bisa dibuka, klik "
                     "belum terjadi; " + _bukti_login(
                         bukti, settings, profile_id, page))
    if status not in ("ok", "private"):
        return hasil(status, f"halaman IG: {status}; " + _bukti_login(
            bukti, settings, profile_id, page))
    if aksi is None:
        return hasil("ok", "login IG terbukti, halaman bersih; "
                     + _bukti_login(bukti, settings, profile_id, page))
    if aksi == "follow" and settings.get("screenshot_sebelum_follow"):
        _screenshot(page, account)
    try:
        if aksi == "follow":
            teks = _klik_follow(
                page, int(settings.get("tunggu_follow_ms") or T_TUNGGU_MS),
                _klik_ms(settings))
        else:
            teks = _klik_like(
                page, int(settings.get("tunggu_like_ms") or T_TUNGGU_MS),
                _klik_ms(settings))
    except TargetUnavailable as e:
        return hasil(e.status,
                     str(e) + "; tombol terlihat: " + _label_tombol(page)
                     + "; " + _bukti_login(bukti, settings, profile_id,
                                           page))
    if not teks:
        status = classify_page(_page_text(page), page.url)
        if status == "ok" and classify_page(
                _label_tombol(page), page.url) == "login":
            status = "login"
        if status != "ok":
            return hasil(status,
                         f"sesudah buka target: {status}; tombol "
                         "terlihat: " + _label_tombol(page) + "; "
                         + _bukti_login(bukti, settings, profile_id, page))
        if not account.get("_debug_screenshot"):
            account["_debug_screenshot"] = True
            _screenshot(page, account)
        return hasil("macet",
                     f"tombol {aksi} tidak ketemu sesudah tunggu penuh; "
                     "halaman terbaca tapi tombol tidak ada, klik belum "
                     "terjadi; tombol terlihat: " + _label_tombol(page)
                     + "; " + _bukti_login(bukti, settings, profile_id,
                                           page))
    page.wait_for_timeout(random.randint(2500, 4000))
    _dismiss_dialogs(page)
    status = classify_page(_page_text(page), page.url)
    if status != "ok":
        return hasil(status, f"sesudah {teks}: {status}", clicked=True)
    return hasil("ok", teks + ("; profile Kernel expired/org lain, "
                               "profile baru dibuat" if profile_recreated
                               else "") + "; " + _bukti_login(
                                   bukti, settings, profile_id, page),
                 clicked=True)


def _jalankan(api_key, account, settings, url, aksi=None, _deps=None):
    deps = dict(_deps or {})
    _sbox = {"value": 0}
    deps["_sessions_box"] = _sbox
    sleep = deps.get("sleep", time.sleep)
    attempt_fn = deps.get("attempt_once", _attempt_once)
    total_credits = 0.0
    total_sessions = 0
    profile_id = account.get("kernel_profile_id") or ""
    try:
        retry_maks = max(0, min(5, int(settings.get("retry_tugas",
                                                     RETRY_MAKS))))
    except (TypeError, ValueError):
        retry_maks = RETRY_MAKS
    for percobaan in range(1, retry_maks + 2):
        try:
            # release credits: _attempt_once mengembalikan lewat
            # kunci _credits kalau deps menyediakannya; jalur asli
            # memakai wrapper _attempt_dengan_credits di bawah.
            _sbox["value"] = 0
            hasil = attempt_fn(api_key, account, settings, url, aksi,
                               deps)
            total_credits += float(hasil.pop("_credits", 0) or 0)
            total_sessions += int(hasil.get("sessions_created", 1) or 0)
            if (hasil.get("status") in ("proxy_failed", "blank")
                    and not hasil.get("clicked")
                    and percobaan <= retry_maks):
                # Proxy gagal / IG blank sebelum klik: jangan jeda
                # 20 menit dulu — coba lagi session tetap sama.
                sleep(BACKOFF[min(percobaan - 1, len(BACKOFF) - 1)])
                continue
            hasil.setdefault("clicked", False)
            hasil.setdefault("uncertain", False)
            hasil["attempts"] = percobaan
            hasil["sessions_created"] = total_sessions
            hasil.setdefault("session_alive", False)
            hasil.setdefault("session_reused", False)
            hasil["credits_used"] = total_credits
            hasil["info"] = redact_secret(hasil.get("info") or "")
            hasil.setdefault("profile_id", profile_id)
            hasil.setdefault("session_id", "")
            hasil.setdefault("profile_recreated", False)
            hasil["proxy_salt"] = account.get("proxy_salt") or 0
            if percobaan > 1:
                hasil["info"] = (f"{hasil.get('info', '')} "
                                 f"(berhasil percobaan {percobaan})").strip()
            return hasil
        except ClickUncertain as e:
            total_sessions += int(_sbox.get("value") or 0)
            return {"status": "macet", "info": str(e),
                    "profile_id": profile_id, "clicked": True,
                    "uncertain": True, "attempts": percobaan, "sessions_created": total_sessions, "session_alive": bool(pooled_info(account.get("nama") or "")), "session_deleted": False,
                    "credits_used": total_credits}
        except StageTimeout as e:
            total_sessions += int(_sbox.get("value") or 0)
            # Timeout sebelum klik: retry session TETAP sama,
            # tidak bikin session/IP baru.
            if percobaan <= retry_maks:
                sleep(BACKOFF[min(percobaan - 1, len(BACKOFF) - 1)])
                continue
            return {"status": "timeout",
                    "info": f"{e} — gagal sesudah {percobaan} percobaan "
                            "(session tetap sama), "
                            "klik belum terjadi",
                    "profile_id": profile_id, "clicked": False,
                    "uncertain": False, "attempts": percobaan, "sessions_created": total_sessions, "session_alive": bool(pooled_info(account.get("nama") or "")), "session_deleted": False,
                    "proxy_salt": account.get("proxy_salt") or 0,
                    "credits_used": total_credits}
        except KernelError as e:
            total_sessions += int(_sbox.get("value") or 0)
            if getattr(e, "key_habis", ""):
                return {"status": "key_habis", "key_habis": e.key_habis,
                        "info": str(e), "profile_id": profile_id,
                        "session_id": "", "profile_recreated": False,
                        "clicked": False, "uncertain": False,
                        "attempts": percobaan,
                        "sessions_created": percobaan,
                        "session_alive": False,
                        "credits_used": total_credits}
            return {"status": "macet", "info": str(e),
                    "profile_id": "" if getattr(e, "profile_expired", False)
                    else profile_id, "session_id": "",
                    "profile_recreated": False, "clicked": False,
                    "uncertain": False, "attempts": percobaan, "sessions_created": total_sessions, "session_alive": bool(pooled_info(account.get("nama") or "")), "session_deleted": False,
                    "credits_used": total_credits}
        except Exception as e:
            teks = f"{type(e).__name__}: {e}"
            status = classify_page(teks)
            if status == "ok":
                status = "macet"
            return {"status": status, "info": teks[:200],
                    "profile_id": profile_id, "clicked": False,
                    "uncertain": False, "attempts": percobaan,
                    "credits_used": total_credits}


# Jalur asli: tempel credits release ke hasil percobaan.
_orig_attempt_once = _attempt_once


def _attempt_dengan_credits(api_key, account, settings, url, aksi, deps):
    box = {"value": 0.0}
    deps = dict(deps, _credits_box=box)
    hasil = _orig_attempt_once(api_key, account, settings, url, aksi, deps)
    hasil["_credits"] = box["value"]
    return hasil


def do_action(api_key, account, settings, action, target, _deps=None):
    url = target if action == "like" else \
        f"https://www.instagram.com/{target}/"
    deps = dict(_deps or {})
    deps.setdefault("attempt_once", _attempt_dengan_credits)
    return _jalankan(api_key, account, settings, url, aksi=action,
                     _deps=deps)


def health_check(api_key, account, settings, _deps=None):
    deps = dict(_deps or {})
    deps.setdefault("attempt_once", _attempt_dengan_credits)
    # Recheck manual: jangan tahan browser idle sesudahnya.
    deps.setdefault("simpan_session", False)
    return _jalankan(api_key, account, settings,
                     f"https://www.instagram.com/{account['nama']}/",
                     aksi=None, _deps=deps)
