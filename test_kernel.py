"""Test lapisan Kernel (mock HTTP, tanpa network/live).

Jalankan: python3 test_kernel.py
Endpoint sesuai docs kernel.sh: POST /profiles, POST /browsers,
DELETE /browsers/{id}, POST /proxies, Authorization: Bearer.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["PANEL_DATA_DIR"] = tempfile.mkdtemp(prefix="panel-kernel-test-")

import engine as eng
import kernel_browser as sb

LULUS = 0


def cek(nama, kondisi):
    global LULUS
    assert kondisi, f"GAGAL: {nama}"
    LULUS += 1
    print(f"ok - {nama}")


AKUN = {"nama": "akun_contoh", "sessionid": "123%3Adummy",
        "proxy_salt": 0}
# Suite ini menguji perilaku cookie lama: ON eksplisit.
SETTING = dict(eng.DEFAULT_SETTINGS, pakai_cookie_ig=True)


class Resp:
    def __init__(self, code, data):
        self.status_code, self._d = code, data

    def json(self):
        return self._d


def pasang(handler):
    """handler(method,url,json)->Resp; catat panggilan."""
    panggilan = []
    asli = (sb.requests.post, sb.requests.get, sb.requests.delete)
    sb._PROFILE_OK.clear()
    sb._PROXY_OK.clear()

    def buat(method):
        def f(url, headers=None, json=None, timeout=None):
            panggilan.append((method, url, headers, json))
            return handler(method, url, json)
        return f
    sb.requests.post = buat("POST")
    sb.requests.get = buat("GET")
    sb.requests.delete = buat("DELETE")
    return panggilan, asli


def lepas(asli):
    sb.requests.post, sb.requests.get, sb.requests.delete = asli


def test_create_profile_browser_cdp():
    def handler(method, url, json):
        if url.endswith("/profiles"):
            return Resp(409, {"code": "conflict", "message": "exists"})
        return Resp(200, {"session_id": "sess1",
                          "cdp_ws_url": "wss://cdp.contoh/x",
                          "browser_live_view_url": "https://live/x"})
    panggilan, asli = pasang(handler)
    try:
        sess = sb.create_session("key-dummy", AKUN, SETTING)
        # panggilan kedua: profile dari cache, tidak POST /profiles lagi
        sb.create_session("key-dummy", AKUN, SETTING)
    finally:
        lepas(asli)
    urls = [u for _, u, _, _ in panggilan]
    body = panggilan[1][3]
    cek("create: /profiles lalu /browsers, Bearer, CDP url dipetakan",
        urls[0].endswith("/profiles") and urls[1].endswith("/browsers")
        and panggilan[1][2]["Authorization"] == "Bearer key-dummy"
        and sess["id"] == "sess1"
        and sess["websocketUrl"] == "wss://cdp.contoh/x"
        and sess["profileId"] == eng.kernel_profile_name(AKUN))
    cek("payload headless+profile save_changes+proxy bawaan auto",
        body["headless"] is True
        and body["profile"] == {"name": eng.kernel_profile_name(AKUN),
                                "save_changes": True}
        and body["proxy"] == {"mode": "auto"}
        and body["challenge_handling"] == {"enabled": True}
        and body["timeout_seconds"] == 259200
        and body["standby_idle_timeout_seconds"] == 120)
    cek("profile di-cache per key (POST /profiles sekali)",
        sum(u.endswith("/profiles") for u in urls) == 1
        and sum(u.endswith("/browsers") for u in urls) == 2)


def test_proxy_direct_dan_custom():
    body = eng.kernel_payload(AKUN, dict(SETTING,
                                         kernel_proxy_bawaan=False))
    cek("proxy bawaan mati = mode direct",
        body["proxy"] == {"mode": "direct"}
        and "challenge_handling" not in body)

    def handler(method, url, json):
        if url.endswith("/proxies"):
            return Resp(201, {"id": "px-1", "name": json["name"]})
        if url.endswith("/profiles"):
            return Resp(201, {"name": json["name"]})
        return Resp(200, {"session_id": "s", "cdp_ws_url": "wss://x"})
    panggilan, asli = pasang(handler)
    s = dict(SETTING, proxy_on=True, proxy_host="proxy.contoh",
             proxy_port=823, proxy_user="u", proxy_pass="p-dummy")
    try:
        sb.create_session("k", AKUN, s)
    finally:
        lepas(asli)
    proxy_body = [j for _, u, _, j in panggilan
                  if u.endswith("/proxies")][0]
    browser_body = [j for _, u, _, j in panggilan
                    if u.endswith("/browsers")][0]
    cek("proxy custom: POST /proxies lalu proxy:{id}",
        proxy_body["type"] == "custom"
        and proxy_body["config"]["host"] == "proxy.contoh"
        and browser_body["proxy"] == {"id": "px-1"})

    def handler_plan(method, url, json):
        return Resp(403, {"code": "insufficient_plan",
                          "message": "custom proxies need a plan"})
    panggilan, asli = pasang(handler_plan)
    try:
        sb.create_session("k", AKUN, s)
        cek("proxy custom plan Free ditolak jelas", False)
    except sb.KernelError as e:
        cek("proxy custom plan Free ditolak jelas, tanpa fallback",
            "plan Free" in str(e) and not getattr(e, "key_habis", ""))
    finally:
        lepas(asli)


def test_error_kredit_penuh_plan():
    kasus = [
        (402, {"code": "insufficient_credit", "message": "no credit"},
         "kredit"),
        (429, {"code": "concurrency_limit",
               "message": "too many browsers"}, "penuh"),
        (403, {"code": "insufficient_plan", "message": "upgrade"},
         ""),
    ]
    for code, data, kind in kasus:
        def handler(method, url, json, code=code, data=data):
            if url.endswith("/profiles"):
                return Resp(201, {})
            return Resp(code, data)
        panggilan, asli = pasang(handler)
        try:
            sb.create_session("k", AKUN, SETTING)
            cek(f"error {code} terklasifikasi {kind or 'plan'}", False)
        except sb.KernelError as e:
            cek(f"error {code} terklasifikasi {kind or 'plan'}",
                getattr(e, "key_habis", "") == kind)
        finally:
            lepas(asli)


def test_delete_dan_estimasi():
    panggilan, asli = pasang(lambda m, u, j: Resp(200, {}))
    try:
        sb.release_session("k", "sess1")
    finally:
        lepas(asli)
    cek("release = DELETE /browsers/{id} Bearer",
        panggilan[0][0] == "DELETE"
        and panggilan[0][1].endswith("/browsers/sess1")
        and panggilan[0][2]["Authorization"] == "Bearer k")
    cek("session tetap standby maks 72 jam",
        sb.reuse_detik(SETTING) == 259200
        and sb.reuse_detik(dict(SETTING, reuse_session_detik=999999))
        == 259200)
    cek("tarif headless docs $0,06/jam",
        abs(eng.KERNEL_HEADLESS_PER_DETIK * 3600 - 0.06) < 0.001)
    # DELETE gagal (500) dicoba sekali lagi, bukan diam-diam
    # meninggalkan browser standby makan slot 300 detik.
    hitung = {"n": 0}

    def handler_gagal(m, u, j):
        hitung["n"] += 1
        return Resp(500 if hitung["n"] == 1 else 200, {})
    panggilan, asli = pasang(handler_gagal)
    try:
        sb.release_session("k", "sess2")
    finally:
        lepas(asli)
    cek("DELETE browser gagal dicoba lagi sampai berhasil",
        hitung["n"] == 2)


def test_import_backup_steel_lama():
    import json as _json
    store = eng.Store(tempfile.mkdtemp())
    e = eng.Engine(store, wd_loop=False)
    backup = _json.dumps({
        "settings": {"paralel": 50, "steel_api_keys": ["key-steel"],
                     "proxy_on": False},
        "accounts": [{"nama": "akunlama", "cookieToken": "t",
                      "cookieKd": "kd", "sessionid": "123:abc",
                      "steel_profile_id": "prof-steel"}]})
    baru, ganti = e.import_data(backup)
    a = store.find("akunlama")
    cek("import backup Steel: akun masuk, key/profile Steel dibuang",
        baru == 1 and a is not None
        and not eng.kernel_keys(store.settings)
        and not a.get("kernel_profile_id")
        and store.settings["paralel"] == 5)


if __name__ == "__main__":
    test_create_profile_browser_cdp()
    test_proxy_direct_dan_custom()
    test_error_kredit_penuh_plan()
    test_delete_dan_estimasi()
    test_import_backup_steel_lama()
    print(f"\n{LULUS} test Kernel lulus")
