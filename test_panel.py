"""Test mock/static Panel Kernel BARU. Semua dummy, tanpa network/live.
Jalankan: python3 test_panel.py
"""
import json
import os
import pathlib
import sys
import tempfile
import threading
import time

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
        "kernel_profile_id": "prof-dummy", "proxy_salt": 0, "ua": ""}
# Suite ini menguji perilaku cookie lama: ON eksplisit.
SETTING = dict(eng.DEFAULT_SETTINGS, kernel_api_key="key-dummy",
               pakai_cookie_ig=True)


# ---------- kernel: retry hanya sebelum klik ----------
def test_retry_sebelum_klik():
    panggilan = {"n": 0}
    tidur = []

    def attempt(api_key, account, settings, url, aksi, deps):
        panggilan["n"] += 1
        if panggilan["n"] < 3:
            raise sb.StageTimeout("goto", "TimeoutError")
        return {"status": "ok", "info": "klik follow", "clicked": True,
                "profile_id": "prof-dummy"}

    hasil = sb.do_action("k", dict(AKUN), dict(SETTING, retry_tugas=2), "follow", "target_contoh",
                         _deps={"attempt_once": attempt,
                                "sleep": tidur.append})
    cek("timeout goto di-retry sampai berhasil (3 percobaan)",
        hasil["status"] == "ok" and panggilan["n"] == 3
        and hasil["attempts"] == 3)
    cek("backoff antar retry pendek", tidur == [2, 5])


def test_timeout_habis():
    def attempt(*a):
        raise sb.StageTimeout("connect CDP", "TimeoutError")

    hasil = sb.do_action("k", dict(AKUN), dict(SETTING, retry_tugas=2), "follow", "target_contoh",
                         _deps={"attempt_once": attempt,
                                "sleep": lambda s: None})
    cek("timeout habis: status timeout, klik belum terjadi, tahap jelas",
        hasil["status"] == "timeout" and not hasil["clicked"]
        and not hasil["uncertain"] and hasil["attempts"] == 3
        and "connect CDP" in hasil["info"])


def test_tidak_retry_klik_uncertain():
    panggilan = {"n": 0}

    def attempt(*a):
        panggilan["n"] += 1
        raise sb.ClickUncertain("klik follow uncertain: TimeoutError")

    hasil = sb.do_action("k", dict(AKUN), SETTING, "follow", "target_contoh",
                         _deps={"attempt_once": attempt,
                                "sleep": lambda s: None})
    cek("klik uncertain TIDAK di-retry (1 percobaan saja)",
        panggilan["n"] == 1 and hasil["uncertain"] and hasil["clicked"])


# ---------- kernel: release selalu terpanggil ----------
class FakePage:
    url = "https://www.instagram.com/target_contoh/"

    def goto(self, url, **kw):
        raise TimeoutError("goto timeout dummy")

    def wait_for_timeout(self, ms):
        pass


class FakeContext:
    pages = [FakePage()]

    def add_cookies(self, cookies):
        self._cookies = cookies

    def clear_cookies(self, **kw):
        self._cookies = []

    def cookies(self, url=None):
        return getattr(self, "_cookies", [])

    def new_page(self):
        return FakePage()


class FakeBrowser:
    contexts = [FakeContext()]

    def close(self):
        pass


def test_release_selalu():
    dilepas = []

    def create(api_key, account, settings):
        return {"id": "sess-dummy", "websocketUrl": "ws://dummy",
                "profileId": "prof-dummy"}

    def release(api_key, sid):
        dilepas.append(sid)
        return 0.01

    # Gunakan akun khusus tes; jangan sentuh pool milik tes lain.
    akun = dict(AKUN, nama="test_release_selalu_dummy")
    try:
        hasil = sb.do_action(
            "k", dict(akun), dict(SETTING, retry_tugas=2), "follow", "target_contoh",
            _deps={"create_session": create, "release_session": release,
                   "connect": lambda s: FakeBrowser(),
                   "sleep": lambda s: None})
        cek("timeout goto TIDAK hapus session tetap (retry session sama)",
            dilepas == [] and hasil["status"] == "timeout"
            and hasil["sessions_created"] == 1)
    finally:
        sb.release_pooled(akun["nama"], paksa=True)

    # error create session: tidak ada session, release tidak dipanggil
    dilepas.clear()
    panggilan = []

    def create_gagal(api_key, account, settings):
        panggilan.append("create")
        raise sb.KernelError("Kernel buat session gagal: dummy")

    def connect_tak_diharapkan(session):
        panggilan.append("connect")
        raise AssertionError("create gagal tidak boleh mencapai connect")

    hasil = sb.do_action(
        "k", dict(akun), SETTING, "follow", "target_contoh",
        _deps={"create_session": create_gagal,
               "connect": connect_tak_diharapkan,
               "release_session": release, "sleep": lambda s: None})
    cek("create gagal: macet jelas, tanpa retry membabi buta",
        hasil["status"] == "macet" and hasil["attempts"] == 1
        and panggilan == ["create"]
        and hasil["info"] == "Kernel buat session gagal: dummy"
        and dilepas == [])


def test_klasifikasi():
    cek("challenge = suspend",
        eng.classify_page("", "https://www.instagram.com/challenge/") == "suspend")
    cek("action blocked = feedback",
        eng.classify_page("Action Blocked, try again later") == "feedback")
    cek("halaman kosong = blank", eng.classify_page("") == "blank")
    cek("login terdeteksi",
        eng.classify_page("", "https://www.instagram.com/accounts/login/")
        == "login")
    cek("proxy gagal terdeteksi",
        eng.classify_page("net::ERR_TUNNEL_CONNECTION_FAILED")
        == "proxy_failed")
    cek("halaman normal = ok",
        eng.classify_page("Follow 100 posts") == "ok")
    cek("private terdeteksi",
        eng.classify_page("This account is private") == "private"
        and eng.classify_page("Akun ini privat") == "private")
    cek("not found terdeteksi",
        eng.classify_page("Sorry, this page isn't available")
        == "not_found")
    rahasia = "123456789:AbCdEfGhIjKlMnOp:28:XyZ123456789abcd"
    bersih = eng.redact_secret(f"sessionid={rahasia} token=abc123")
    cek("log masker sessionid/token",
        rahasia not in bersih and "abc123" not in bersih
        and "•••" in bersih)


# ---------- engine: cap/gap/paralel ----------
def test_cap_gap():
    now = 1_000_000
    cek("cap jam penuh", eng.cap_wait([now - 60] * 10, now)[0] == "jam")
    cek("cap hari penuh",
        eng.cap_wait([now - 7200] * 240, now)[0] == "hari")
    cek("cap longgar ok", eng.cap_wait([now - 60] * 3, now)[0] == "ok")
    # cap BEBAS (keputusan Egi 27 Des): di atas 10/240 diterima,
    # 0 = tanpa cap, kosong/rusak = bawaan 10/240
    cek("cap 25/jam diterima (24 ok, 25 penuh)",
        eng.cap_wait([now - 60] * 24, now, 25, 999)[0] == "ok"
        and eng.cap_wait([now - 60] * 25, now, 25, 999)[0] == "jam")
    cek("cap hari 999 diterima",
        eng.cap_wait([now - 7200] * 500, now, 25, 999)[0] == "ok"
        and eng.cap_wait([now - 7200] * 999, now, 0, 999)[0] == "hari")
    cek("cap 0 = tanpa cap",
        eng.cap_wait([now - 60] * 500, now, 0, 0) == ("ok", 0))
    cek("cap kosong/rusak = bawaan, negatif = tanpa cap",
        eng.cap_wait([now - 60] * 10, now, None, "x")[0] == "jam"
        and eng.cap_wait([now - 60] * 500, now, -5, -1) == ("ok", 0))
    s25 = eng.clean_settings({"max_jam": 25, "max_hari": 999})
    s0 = eng.clean_settings({"max_jam": 0, "max_hari": 0})
    sneg = eng.clean_settings({"max_jam": -3, "max_hari": "rusak"})
    cek("clean_settings cap bebas 25/999, 0 tetap, negatif->0",
        (s25["max_jam"], s25["max_hari"]) == (25, 999)
        and (s0["max_jam"], s0["max_hari"]) == (0, 0)
        and sneg["max_jam"] == 0 and sneg["max_hari"] == 0)
    cek("clean_settings setting lama cap 25 tidak di-clamp",
        eng.clean_settings({}, {"max_jam": 25,
                                "max_hari": 999})["max_jam"] == 25)
    cek("jeda belum habis", eng.jeda_wait(now - 60, now, 6) > 0)
    cek("jeda habis", eng.jeda_wait(now - 400, now, 6) == 0)
    cek("paralel maks 50", eng.clamp_paralel(50) == 50 and eng.clamp_paralel(999) == 50)
    cek("paralel default 5 (plan Free Kernel)", eng.clamp_paralel(None) == 5
        and eng.clamp_paralel(0) == 1)


# ---------- engine: parkir feedback/suspend, recheck manual ----------
def buat_engine():
    tmp = tempfile.mkdtemp(prefix="panel-kernel-eng-")
    store = eng.Store(tmp)
    store.settings["kernel_api_key"] = "dummy"
    # Suite lama menguji perilaku cookie: ON eksplisit.
    store.settings["pakai_cookie_ig"] = True
    store.settings.update(proxy_on=True, proxy_host="proxy.contoh",
                          proxy_port=823, proxy_user="user__cr.id",
                          proxy_pass="dummy-pass")
    e = eng.Engine(store, wd_loop=False)
    # Test dummy: proxy dianggap sehat kecuali test proxy sendiri.
    e.cek_proxy_akun = lambda a, paksa=False: True
    return e, store


def tugas_api(tid=1, target="target_contoh", action="follow",
              reward=0.0019):
    return {"row": {"id": tid, "action": action, "target": target,
                    "reward": reward},
            "action": action}


def pasang_api(e, kandidat=None, hasil_ig=None, start_resp=None,
               check_resp=None, fetch_counter=None):
    """Mock jalur API pr.social + aksi IG Kernel (offline).

    fetch_tasks/start/api-check/cancel dicatat di calls["post"]
    (fetch di calls["fetch"]), klik IG Kernel di calls["ig"].
    Return (calls, do_action_asli) — pemanggil wajib mengembalikan
    sb.do_action sesudahnya."""
    eng.SUBMIT_GAP = 0
    e.store.settings["jeda_lapor_detik"] = 0
    calls = {"fetch": [], "post": [], "ig": []}
    def fetch(a, terlarang):
        calls["fetch"].append(a.get("nama"))
        if fetch_counter is not None:
            fetch_counter["n"] += 1
        if callable(kandidat):
            return kandidat(a, terlarang)
        return list(kandidat or [])
    def post(a, path, body=None, referer="/tasks"):
        calls["post"].append(path)
        if path.endswith("/start"):
            r = start_resp() if callable(start_resp) else start_resp
            return dict(r or {"ok": True, "submit_after_sec": 0})
        if path.endswith("/api-check"):
            r = check_resp() if callable(check_resp) else check_resp
            return dict(r or {"ok": True, "found": True})
        return {"ok": True}
    e.pr.fetch_tasks = fetch
    e.pr._post = post
    e.pr.fetch_wallet = lambda akun: {"balance": 0}
    asli_action = sb.do_action
    def fake_action(k, akun, settings, action, target, _deps=None):
        calls["ig"].append((action, target))
        h = hasil_ig() if callable(hasil_ig) else hasil_ig
        if isinstance(h, list):
            h = h.pop(0)
        return dict(h or {"status": "ok", "info": "klik IG Kernel",
                          "clicked": True, "uncertain": False,
                          "attempts": 1})
    sb.do_action = fake_action
    return calls, asli_action


def test_parkir():
    e, store = buat_engine()
    a = e.add_account("akun_contoh", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    e._parkir(a, "feedback", "action blocked dummy")
    cek("feedback parkir + tab feedback",
        a["feedback_until"] > time.time()
        and eng.account_tab(a) == "feedback")
    cek("akun feedback tidak bisa start sebelum cooldown",
        "parkir Feedback" in e.start("akun_contoh"))
    e._parkir(a, "suspend", "challenge dummy")
    cek("suspend parkir total + tab suspend",
        a["suspend_parked"] and eng.account_tab(a) == "suspend")
    cek("akun suspend tidak auto-jalan, harus recheck manual",
        "recheck manual" in e.start("akun_contoh"))
    cek("reset parkir manual membersihkan",
        "dibersihkan" in e.reset_parkir("akun_contoh")
        and not a["suspend_parked"] and eng.account_tab(a) == "akun")


def test_pending_uncertain_tidak_diklik_ulang():
    e, store = buat_engine()
    a = e.add_account("akun_contoh", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    a["pending"] = {"task_id": 999, "action": "follow",
                    "target": "target_contoh", "clicked": True,
                    "uncertain": True, "time": time.time()}
    a["claimed"] = [999]
    cek("tugas pending uncertain masuk daftar terlarang",
        999 in e._terlarang(a))


# ---------- store atomik + backup ----------
def test_store_atomik():
    tmp = tempfile.mkdtemp(prefix="panel-kernel-store-")
    store = eng.Store(tmp)
    store.accounts.append(eng.new_account("akun_contoh"))
    store.save()
    store.accounts[0]["balance"] = 1.23
    store.save()
    cek("state.json + .bak ada",
        os.path.exists(store.path) and os.path.exists(store.path + ".bak"))
    with open(store.path + ".bak", encoding="utf-8") as f:
        bak = json.load(f)
    cek(".bak berisi versi sebelumnya",
        bak["accounts"][0]["balance"] == -1)
    store2 = eng.Store(tmp)
    cek("load ulang membaca state terbaru",
        store2.accounts[0]["balance"] == 1.23)
    # state rusak -> fallback .bak
    with open(store.path, "w") as f:
        f.write("{rusak")
    store3 = eng.Store(tmp)
    cek("state rusak fallback ke .bak",
        len(store3.accounts) == 1
        and store3.accounts[0]["nama"] == "akun_contoh")


def test_saldo_dan_auto_wd():
    from unittest.mock import Mock, patch
    import dashboard as dash
    import json
    with tempfile.TemporaryDirectory() as tmp:
        s = eng.Store(tmp)
        app = eng.Engine(s, wd_loop=False)
        a = eng.new_account("Demo")
        s.accounts = [a]
        a["balance"] = 0.45
        app.pr._post = Mock(side_effect=AssertionError("POST tak diharapkan"))
        app.pr._get = Mock(return_value={"ok": True, "withdraw": {
            "last": {"usdt_bep20": "0x" + "a" * 40}}})
        cek("Auto WD instal baru OFF", s.settings["wd_auto"] is False)
        cek("teks dan angka tidak mengaktifkan WD", all(
            eng.clean_settings({"wd_auto": v})["wd_auto"] is False
            for v in ["false", "0", "true", 1, None]))
        with patch.object(dash, "ENGINE", app):
            app.maybe_auto_wd(a)
            cek("OFF tidak memanggil wallet", not app.pr._get.called)
            dash.apply_setting({"wd_auto": True, "wd_confirm": True})
            cek("ON eksplisit bertahan sesudah restart",
                eng.Store(tmp).settings["wd_auto"] is True)
            app.maybe_auto_wd(a)
            cek("ON tanpa saldo baru tidak memakai saldo lawas",
                app.pr._get.called and not app.pr._post.called)
            a.update(wd_intent={"amount": 0.65, "logged": True}, wd_armed=False)
            app.pr._get.return_value["balance"] = 0.21
            app.maybe_auto_wd(a)
            cek("saldo turun bukan konfirmasi WD",
                a["wd_intent"] and not app.pr._post.called)
            dash.apply_setting({"wd_auto": False})
            try:
                dash.apply_setting({"wd_auto": True})
            except ValueError:
                pass
            cek("tanpa konfirmasi tetap OFF", s.settings["wd_auto"] is False)
            cek("OFF tersimpan", eng.Store(tmp).settings["wd_auto"] is False)
            app.import_data(json.dumps({"accounts": [{"nama": "Demo2", "balance": "0.27"}],
                                        "settings": {"wd_auto": True}}))
            cek("impor tidak mengaktifkan WD", s.settings["wd_auto"] is False)
            cek("saldo impor berupa teks dinormalisasi",
                s.find("Demo2")["balance"] == 0.27 and app.public_status()["stats"]["saldo"] == 0.48)
            dash.apply_setting({"wd_auto": True, "wd_confirm": True})
            app.reset_settings()
            cek("reset mematikan WD", eng.Store(tmp).settings["wd_auto"] is False)
        s.settings["wd_auto"] = True
        a.update(wd_intent=None, wd_armed=True, balance=0.35)
        info = dict(app.pr._get.return_value, balance=0.35)
        app.pr._get = Mock(side_effect=[info, dict(info, balance=0)])
        app.pr._post = Mock(return_value={"ok": True})
        result = app.maybe_auto_wd(a)
        cek("ON satu POST tiruan, baca ulang tanpa cache hingga nol",
            result["status"] == "ok" and app.pr._post.call_count == 1
            and app.pr._get.call_count == 2 and a["balance"] == 0)
        def matikan(*args, **kwargs):
            s.settings["wd_auto"] = False
            return info
        app.pr._get = Mock(side_effect=matikan)
        a["balance"] = 0.35
        cek("OFF saat baca wallet mencegah POST berikutnya",
            app.maybe_auto_wd(a)["status"] == "skip" and app.pr._post.call_count == 1)
        s.settings["wd_auto"] = True
        s.save()
        s.save()
        pathlib.Path(s.path).write_text("bad")
        cek("pemulihan dari bak OFF", eng.Store(tmp).settings["wd_auto"] is False)
        pathlib.Path(s.path).write_text(json.dumps({"settings": {"wd_auto": True}}))
        cek("upgrade pertama OFF", eng.Store(tmp).settings["wd_auto"] is False)


def test_wd_amount():
    cek("WD di bawah minimum tidak jalan", eng.wd_amount(0.10) is None)
    cek("WD floor ke sen", eng.wd_amount(0.239) == 0.23)


def test_payload_profile_proxy():
    akun = dict(AKUN)
    body = eng.kernel_payload(akun, SETTING)
    cek("profile per akun dipakai ulang (save_changes)",
        body["profile"]["name"] == eng.kernel_profile_name(akun)
        and body["profile"]["save_changes"] is True
        and body["headless"] is True)
    s = dict(SETTING, proxy_on=True, proxy_host="proxy.contoh",
             proxy_port=823, proxy_user="user__cr.id",
             proxy_pass="dummy-pass")
    url = eng.proxy_url(s, "akun_contoh", 0)
    cek("proxy rotate tanpa sessid/sessttl",
        url == "http://user__cr.id:dummy-pass@proxy.contoh:823"
        and "sessid" not in url and "sessttl" not in url)
    s_sticky_lama = dict(s, proxy_user="user__cr.id;sessid.abc;sessttl.3600")
    cek("parameter sticky lama di setting dibuang",
        eng.proxy_url(s_sticky_lama, "akun_contoh", 0) == url)
    cek("proxy mati = opsional, proxy bawaan Kernel, tidak kurang",
        eng.kernel_payload(akun, SETTING)["proxy"] == {"mode": "auto"}
        and eng.proxy_missing(SETTING) == []
        and eng.DEFAULT_SETTINGS["proxy_on"] is False)
    cek("proxy nyala tapi kosong = kurang, harus lengkap/matikan",
        eng.proxy_missing(dict(SETTING, proxy_on=True)))
    body2 = eng.kernel_payload(akun, s, "key-dummy", proxy_id="px1")
    kue = {c["name"]: c for c in eng.ig_cookies(akun)}
    cek("cookie IG inject Playwright domain/path/secure + ds",
        kue["sessionid"]["domain"] == ".instagram.com"
        and kue["sessionid"]["path"] == "/"
        and kue["sessionid"]["secure"] is True
        and kue["ds_user_id"]["value"] == "123")
    cek("payload Kernel: headless+profile+timeout+proxy id saja",
        set(body2) == {"headless", "timeout_seconds",
                       "standby_idle_timeout_seconds", "profile",
                       "proxy"}
        and body2["timeout_seconds"] == 259200
        and body2["standby_idle_timeout_seconds"] == 120
        and body2["proxy"] == {"id": "px1"})
    cek("normalize sessionid label/kutip/cookie lain",
        eng.normalize_sessionid(' sessionid="123%3Aabc"; csrftoken=x ')
        == "123%3Aabc")
    # create session TANPA proxy boleh (proxy opsional default mati)
    bodies_np = []
    class RespNP:
        status_code = 200
        def json(self): return {"session_id": "s1",
                                "cdp_ws_url": "wss://x"}
    asli_post_np = sb.requests.post
    sb._PROFILE_OK.clear()
    sb.requests.post = lambda url, headers=None, json=None, timeout=None: (
        bodies_np.append((url, headers, json)) or RespNP())
    try:
        sess_np = sb.create_session("k", akun, SETTING)
    finally:
        sb.requests.post = asli_post_np
    cek("create browser: profile dulu lalu /browsers Bearer+CDP",
        sess_np["id"] == "s1" and sess_np["websocketUrl"] == "wss://x"
        and bodies_np[0][0].endswith("/profiles")
        and bodies_np[1][0].endswith("/browsers")
        and bodies_np[1][1]["Authorization"] == "Bearer k"
        and bodies_np[1][2]["proxy"] == {"mode": "auto"})
    try:
        sb.create_session("k", akun, dict(SETTING, proxy_on=True))
        cek("proxy nyala tapi kosong ditolak", False)
    except sb.KernelError as e:
        cek("proxy nyala tapi kosong ditolak",
            "belum lengkap" in str(e))
    # injeksi: cookie lama dibersihkan, bukti tanpa secret
    ctx = FakeContext()
    ctx._cookies = [{"name": "sessionid", "value": "lama"}]
    bukti = sb._inject_cookies(ctx, akun)
    teks_bukti = sb._bukti_login(bukti, s, "prof-dummy")
    cek("inject bersih + bukti nama cookie/ds/proxy tanpa secret",
        bukti["sessionid_ada"] and bukti["ds_match"]
        and "sessionid,ds_user_id" in teks_bukti.replace(" ", "")
        or ("ds_user_id" in teks_bukti and "sessionid" in teks_bukti))
    cek("bukti login tidak memuat nilai sessionid",
        "123%3Adummy" not in teks_bukti
        and "dummy-pass" not in teks_bukti)
    # cookie pr.social token/kd: parse + header tidak tertukar
    c = eng.parse_pr_cookie('[{"name":"kd","value":"KD1"},'
                            '{"name":"token","value":"TK1"},'
                            '{"name":"door","value":"new"}]')
    hdr = eng.PrClient(SETTING)._headers(
        {"cookie_door": c["cookie_door"],
         "cookie_token": c["cookie_token"],
         "cookie_kd": c["cookie_kd"]})
    cek("cookie pr.social token/kd tidak tertukar di header",
        hdr["cookie"] == "door=new; token=TK1; kd=KD1")


# ---------- v2: setting Render ----------
def test_clean_settings():
    s = eng.clean_settings({
        "mode_akun": "bergantian", "jenis_tugas": "like",
        "pr_login_timeout_ms": 999999, "tunggu_follow_ms": 5,
        "retry_tugas": 99, "paralel": 50, "pr_base_url": "http://jahat",
        "kuota_refill_per_jam": 25, "batas_log": 10,
        "kernel_api_key": "tidak-boleh-lewat-sini"})
    cek("mode/jenis valid diterima",
        s["mode_akun"] == "bergantian" and s["jenis_tugas"] == "like")
    cek("timing di-clamp rentang aman",
        s["pr_login_timeout_ms"] == 300000
        and s["tunggu_follow_ms"] == 1000 and s["retry_tugas"] == 5)
    cek("paralel 50 diterima", s["paralel"] == 50)
    cek("URL pr.social non-https ditolak, tetap bawaan",
        s["pr_base_url"] == "https://pr.social")
    cek("batas log minimum 100", s["batas_log"] == 100)
    cek("secret tidak lewat clean_settings",
        s["kernel_api_key"] == "")
    cek("paralel efektif mode bergantian = 1",
        eng.paralel_efektif(s) == 1)
    cek("paralel efektif bersamaan = setting",
        eng.paralel_efektif(dict(s, mode_akun="bersamaan")) == 50)


def test_retry_dari_setting():
    panggilan = {"n": 0}
    def attempt(*a):
        panggilan["n"] += 1
        raise sb.StageTimeout("goto", "TimeoutError")
    hasil = sb.do_action("k", dict(AKUN), dict(SETTING, retry_tugas=1),
                         "follow", "target_contoh",
                         _deps={"attempt_once": attempt,
                                "sleep": lambda x: None})
    cek("retry_tugas=1 -> total 2 percobaan",
        panggilan["n"] == 2 and hasil["attempts"] == 2)
    panggilan["n"] = 0
    hasil = sb.do_action("k", dict(AKUN), dict(SETTING, retry_tugas=0),
                         "like", "https://www.instagram.com/p/ABC123/",
                         _deps={"attempt_once": attempt,
                                "sleep": lambda x: None})
    cek("retry_tugas=0 -> 1 percobaan", panggilan["n"] == 1)


def test_pr_client_setting():
    pr = eng.PrClient(dict(eng.DEFAULT_SETTINGS,
                           pr_login_timeout_ms=90000, pr_ua="UA-Dummy"))
    cek("timeout pr.social dari setting (90 detik)",
        pr.timeout == (10, 90.0))
    cek("UA pr.social dari setting",
        pr._headers(AKUN)["user-agent"] == "UA-Dummy")
    pr2 = eng.PrClient(dict(eng.DEFAULT_SETTINGS, pr_ua=""))
    cek("UA kosong = bawaan",
        pr2._headers(AKUN)["user-agent"] == eng.UA_DEFAULT)
    cek("base pr.social dari setting", pr.base == "https://pr.social")


def test_kuota():
    s = dict(eng.DEFAULT_SETTINGS, kuota_aktif=True, kuota_maks=3,
             kuota_refill_per_jam=10, kuota_follow=1, kuota_like=0.5,
             kuota_min_like=2)
    a = eng.new_account("akun_contoh")
    now = 2_000_000
    cek("kuota awal penuh", eng.kuota_sekarang(a, s, now) == 3)
    eng.kuota_pakai(a, s, "follow", now)
    cek("kuota follow berkurang 1", eng.kuota_sekarang(a, s, now) == 2)
    cek("like boleh saat kuota = min 2",
        eng.kuota_cukup(a, s, "like", now)[0])
    eng.kuota_pakai(a, s, "like", now)
    cukup, tunggu = eng.kuota_cukup(a, s, "like", now)
    cek("like ditahan di bawah min, ada estimasi tunggu",
        not cukup and tunggu > 0)
    cek("kuota refill sesudah 1 jam",
        eng.kuota_sekarang(a, s, now + 3600) == 3)
    cek("kuota mati = selalu cukup",
        eng.kuota_cukup(a, dict(s, kuota_aktif=False), "follow", now)[0])


def test_istirahat_dan_earn():
    cek("istirahat action block dari setting",
        eng.feedback_cooldown(1, 24) == 86400
        and eng.feedback_cooldown(2, 24) == 172800)
    a = eng.new_account("akun_contoh")
    a["balance"] = 0.05
    now = 1767225600  # 2026-01-01 UTC
    eng.catat_saldo(a, 0.09, eng.DEFAULT_SETTINGS, now)
    cek("penghasilan hari ini dari kenaikan saldo",
        abs(a["earn_today"] - 0.04) < 1e-9)
    eng.catat_saldo(a, 0.01, eng.DEFAULT_SETTINGS, now)
    cek("saldo turun (WD) tidak mengurangi penghasilan",
        abs(a["earn_today"] - 0.04) < 1e-9)


def test_batas_log_dan_mode_satu():
    e, store = buat_engine()
    store.settings["batas_log"] = 100
    for i in range(150):
        store.log(f"log dummy {i}")
    cek("log dipotong sesuai batas_log", len(store.events) == 100)
    a = e.add_account("akun_satu", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    e.add_account("akun_dua", '[{"name":"token","value":"t"},'
                  '{"name":"kd","value":"k"}]', "456%3Adummy")
    store.settings["mode_akun"] = "satu"
    # simulasikan akun_satu jalan tanpa thread asli
    e.running["akun_satu"] = threading.Event()
    hasil = e.start("akun_dua")
    cek("mode satu menolak akun kedua saat satu jalan",
        "mode Satu akun" in hasil)
    e.running.clear()
    e.desired.clear()


def test_batal_macet_dan_reset_setting():
    e, store = buat_engine()
    a = e.add_account("akun_contoh", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    a["pending"] = {"task_id": 111, "action": "follow",
                    "target": "x", "clicked": False,
                    "uncertain": False, "time": time.time() - 9999}
    a["claimed"] = [111]
    store.settings["kernel_api_key"] = "dummy"
    # Suite lama menguji perilaku cookie: ON eksplisit.
    store.settings["pakai_cookie_ig"] = True
    store.settings.update(proxy_on=True, proxy_host="proxy.contoh",
                          proxy_port=823, proxy_user="user__cr.id",
                          proxy_pass="dummy-pass")
    # start akan spawn worker; tahan dengan cap penuh? cukup cek
    # pembatalan terjadi sebelum worker jalan jauh, lalu stop.
    _calls, _asli_action = pasang_api(e, kandidat=[])
    pesan = e.start("akun_contoh")
    e.stop("akun_contoh")
    sb.do_action = _asli_action
    cek("tugas macet non-uncertain dibatalkan lokal saat mulai",
        a["pending"] is None and 111 in a["claimed"])
    store.settings["max_jam"] = 99
    e.reset_settings()
    cek("reset setting ke bawaan, API key tetap",
        store.settings["max_jam"] == 25
        and store.settings["paralel"] == 5
        and store.settings["stagger_detik"] == 15
        and store.settings["proxy_on"] is False
        and store.settings["kernel_api_key"] == "dummy")


def test_public_status_kartu():
    e, store = buat_engine()
    a = e.add_account("akun_contoh", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    now = time.time()
    a["history_aksi"] = [{"t": now, "action": "follow", "target": "x"},
                         {"t": now, "action": "like", "target": "y"}]
    a["balance"] = 0.25
    a["rest_until"] = now + 3600
    st = e.public_status()
    akun = st["accounts"][0]
    cek("kartu follow/like hari ini",
        akun["follow_hari_ini"] == 1 and akun["like_hari_ini"] == 1)
    cek("kartu sisa istirahat", 3500 < akun["rest_sisa_detik"] <= 3600)
    cek("dompet total di stats", st["stats"]["saldo"] == 0.25)
    cek("setting publik tanpa secret",
        "kernel_api_key" not in st["settings"]
        and st["settings"]["tunggu_follow_ms"] == 20000)


def test_adaptasi_50_akun():
    import base64 as _b64, io as _io, json as _json, zipfile as _zip
    cek("username rotate bersih dari sessid/sessttl",
        eng.proxy_user_bersih("user__cr.it;sessid.x;sessttl.3600")
        == "user__cr.it")
    keys = eng.kernel_keys({"kernel_api_keys": "k1\nk2\nk3\nk4\nk5",
                           "kernel_api_key": "k1"})
    cek("stok 5 key unik", keys == ["k1", "k2", "k3", "k4", "k5"])
    pub = eng.public_settings(dict(eng.DEFAULT_SETTINGS, paralel=25,
                                   kernel_api_keys=keys))
    cek("public count/needed 5/5, secret tidak bocor",
        pub["kernel_api_key_count"] == 5
        and pub["kernel_api_key_needed"] == 5
        and "kernel_api_keys" not in pub and "kernel_api_key" not in pub)
    store = eng.Store(tempfile.mkdtemp())
    store.settings["kernel_api_keys"] = keys
    e = eng.Engine(store, wd_loop=False)
    for i in range(25):
        a25 = eng.new_account(f"akun25_{i}")
        store.accounts.append(a25)
    terikat, belum = e.ikat_semua_akun()
    from collections import Counter
    ikatan = Counter(a["kernel_key_id"] for a in store.accounts)
    cek("25 akun terikat tetap maks 5/key, tanpa rotate",
        (terikat, belum) == (25, 0)
        and sorted(ikatan.values()) == [5, 5, 5, 5, 5]
        and e.acquire_key() == "")
    store.accounts.clear()
    # import backup panel lama: username + camelCase + password
    lama = _json.dumps([{"username": "akunlama", "cookieToken": "t",
                         "cookieKd": "kd", "sessionid": "123:abc"}])
    baru, ganti = e.import_data(lama, password="pwbackup")
    a = store.find("akunlama")
    cek("import panel lama username/camelCase",
        (baru, ganti) == (1, 0) and a["cookie_token"] == "t"
        and a["cookie_kd"] == "kd")
    # ZIP berpassword (ZipCrypto via zipfile tidak bisa nulis enkripsi;
    # pakai zip polos + password salah path diuji terpisah di bawah)
    buf = _io.BytesIO()
    with _zip.ZipFile(buf, "w") as z:
        z.writestr("backup.json", _json.dumps(
            {"accounts": [{"nama": "akunzip", "sessionid": "9:x"}]}))
    baru, _ = e.import_data(
        data_b64=_b64.b64encode(buf.getvalue()).decode(),
        filename="backup.zip", password="apaaja")
    cek("import ZIP berisi JSON", baru == 1 and store.find("akunzip"))
    try:
        e.import_data("{rusak", password="x")
        cek("JSON rusak ditolak jelas", False)
    except ValueError as ex:
        cek("JSON rusak ditolak jelas", "password backup" in str(ex))
    dash = (pathlib.Path(__file__).parent / "dashboard.py").read_text()
    cek("dashboard tanpa re-auth export/import",
        "Password dashboard salah" not in dash
        and "ISI PASSWORD BACKUP PANEL LAMA" in dash
        and "1 KEY PER BARIS" in dash)
    cek("polling melindungi fokus dan draf tanpa membekukan saldo",
        "function inputSedangDipakai()" in dash
        and '["INPUT","TEXTAREA","SELECT"].includes(aktif.tagName)' in dash
        and 'Object.keys(dirtyInputs).some(id=>$(id)!==null)' in dash
        and 'if(!paksa&&inputSedangDipakai()&&$("isi").innerHTML.trim()){' in dash
        and 'data-saldo-akun' in dash and 'const total=data.stats.saldo;' in dash
        and 'id="status_wd"' in dash
        and 'oninput="cari=this.value" onchange="gambar(true)"' in dash)
    cek("polling tidak menghapus input Setting dirty",
        "dirtyInputs" in dash
        and 'addEventListener("input",catatDirty)' in dash
        and 'addEventListener("change",catatDirty)' in dash
        and "pulihkanDirty(fokus)" in dash
        and 'hapusDirty("s_")' in dash
        and "el.setSelectionRange(fokus.awal,fokus.akhir)" in dash)



class FakeLoc:
    def __init__(self, items):
        self.items = items
    @property
    def first(self):
        return self.items[0] if self.items else FakeBtn("", False)
    def count(self):
        return len(self.items)
    def nth(self, i):
        return self.items[i]
    def filter(self, has_text=None):
        if has_text is None:
            return self
        return FakeLoc([b for b in self.items
                        if has_text.search(b.text or "")])


class FakeBtn:
    def __init__(self, text="", visible=True, on_click=None):
        self.text = text
        self.visible = visible
        self.on_click = on_click
        self.clicked = 0
    def is_visible(self):
        return self.visible
    def inner_text(self):
        return self.text
    def click(self, timeout=None):
        self.clicked += 1
        if self.on_click:
            self.on_click()


class FakeIGPage:
    """Halaman IG dummy: role exact meleset, teks tombol nested."""
    def __init__(self, teks_halaman="", tombol=None, ikon=None):
        self.url = "https://www.instagram.com/target/"
        self.teks = teks_halaman
        self.tombol = tombol or []
        self.ikon = ikon or []
    def get_by_role(self, role, name=None, exact=False):
        return FakeLoc([])  # exact role sengaja gagal
    def locator(self, selector):
        if "aria-label" in selector or "title=" in selector:
            return FakeLoc([b for b in self.ikon
                            if f'"{b.text}"' in selector])
        return FakeLoc(self.tombol)
    def evaluate(self, js):
        return self.teks
    def wait_for_timeout(self, ms):
        pass


def test_tombol_follow_like_private_blank():
    # Follow private: tombol teks nested tetap ketemu + diklik
    state = {"following": False}
    btn_follow = FakeBtn(" Follow ")
    btn_following = FakeBtn("Following", visible=False)
    def sesudah_follow():
        btn_follow.visible = False
        btn_following.visible = True
    btn_follow.on_click = sesudah_follow
    page = FakeIGPage("This account is private",
                      tombol=[btn_follow, btn_following])
    hasil = sb._klik_follow(page, tunggu_ms=1000)
    cek("follow private: tombol ketemu walau role exact meleset",
        btn_follow.clicked == 1 and "berhasil" in hasil)
    # Like: ikon aria-label ketemu, sesudah klik Unlike
    ikon_like = FakeBtn("Like")
    ikon_unlike = FakeBtn("Unlike", visible=False)
    def sesudah_like():
        ikon_like.visible = False
        ikon_unlike.visible = True
    ikon_like.on_click = sesudah_like
    page = FakeIGPage("postingan", ikon=[ikon_like, ikon_unlike])
    hasil = sb._klik_like(page, tunggu_ms=1000)
    cek("like: ikon ketemu + verifikasi Unlike",
        ikon_like.clicked == 1 and "berhasil" in hasil)
    # Like private: jelas, tanpa klik
    page = FakeIGPage("This account is private")
    try:
        sb._klik_like(page, tunggu_ms=1000)
        cek("like private ditolak jelas", False)
    except sb.TargetUnavailable as e:
        cek("like private ditolak jelas",
            e.status == "private" and "klik belum terjadi" in str(e))
    # Blank: jelas, tanpa klik
    page = FakeIGPage("")
    try:
        sb._klik_follow(page, tunggu_ms=10)
        cek("follow blank ditolak jelas", False)
    except sb.TargetUnavailable as e:
        cek("follow blank ditolak jelas",
            e.status == "blank" and "klik belum terjadi" in str(e))
    dash = (pathlib.Path(__file__).parent / "dashboard.py").read_text()
    cek("sessionid + cookie dimasker type=password",
        'id="f_sess" type="password"' in dash
        and 'id="f_cookie" type="password"' in dash
        and '<textarea id="f_sess"' not in dash)



def test_filter_tugas_follow_like_saja():
    follow = [
        {"id": 1, "action": "follow", "target": "a", "left": 999, "reward": 1},
        {"id": 2, "action": "comment", "target": "b", "left": 999},
        {"id": 3, "type": "share", "target": "c", "left": 999},
        {"id": 4, "action": "like", "target": "d", "left": 999},
        {"id": 5, "target": "e", "left": 999, "reward": 2},
        {"id": 6, "action": "Follow_User", "target": "f", "left": 999},
        {"id": 7, "action": "follow", "net": "tiktok", "target": "g"},
        "bukan-dict",
    ]
    like = [
        {"id": 11, "action": "LIKE", "left": 999},
        {"id": 12, "task_type": "view", "left": 999},
        {"id": 13, "action": "follow", "left": 999},
        {"id": 14, "action": "like_post", "left": 999},
        {"id": 1, "action": "like", "left": 999},
    ]
    hasil = eng.merge_tasks(follow, like)
    ids = [(t["row"]["id"], t["action"]) for t in hasil]
    cek("filter tugas: hanya follow/like valid, lain+mismatch skip",
        ids == [(5, "follow"), (1, "follow"), (6, "follow"),
                (11, "like"), (14, "like")])
    cek("task_action jenis lain ditolak",
        eng.task_action({"action": "subscribe"}, "follow") is None
        and eng.task_action({"kind": "comment"}, "like") is None
        and eng.task_action({}, "follow") == "follow")


def test_pending_penuh_cap_lanjut():
    e, store = buat_engine()
    a = e.add_account("akun_contoh", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    a["account_id"] = 1
    # Akun sudah terikat permanen key "dummy" saat ditambah:
    # stok tidak diganti key lain (key hilang = akun menunggu).
    store.settings.update(tahan_tugas_detik=0, max_jam=25, max_hari=999, kernel_api_keys=["dummy"], proxy_on=False)
    store.settings = eng.clean_settings(store.settings)
    store.settings.update(kernel_api_keys=["dummy"], proxy_on=False)
    cek("cap setting bebas 25/jam 999/hari diterima",
        store.settings["max_jam"] == 25
        and store.settings["max_hari"] == 999)
    now = time.time()
    cek("cap tunggu benar walau history lewat cap",
        eng.cap_wait([now - 3500] * 12, now, 10, 240)[1] <= 100)
    cek("history ms/masa depan dibersihkan",
        eng.clean_history([now * 1000, now + 99999, "x"], now)
        == [now])
    # pending uncertain lama: dibersihkan, tugas diblokir, tidak parkir
    a["pending"] = {"task_id": 999, "action": "follow", "target": "x",
                    "clicked": True, "uncertain": True, "time": now - 9999}
    a["claimed"] = [888]
    eng.normalize_account(a, now)
    cek("pending lama clear + uncertain diblokir, claimed tidak "
        "diblokir ulang tiap restart",
        a["pending"] is None and a["claimed"] == []
        and 999 in e._terlarang(a) and 888 not in e._terlarang(a))
    # Jalur API: gagal IG sebelum klik tidak kena cap, pending
    # clear, claim dibatalkan, target diblokir akun ini; sukses
    # berikutnya jalan; uncertain cap dicatat + target diblokir.
    hasil_ig = [
        {"status": "blank", "info": "blank", "clicked": False,
         "uncertain": False, "attempts": 1},
        {"status": "ok", "info": "klik IG Kernel", "clicked": True,
         "uncertain": False, "attempts": 1},
        {"status": "macet", "info": "klik uncertain",
         "clicked": True, "uncertain": True, "attempts": 1},
    ]
    daftar_tugas = [[tugas_api(101, "blank")],
                    [tugas_api(102, "bagus")],
                    [tugas_api(103, "ragu")]]
    calls, asli_action = pasang_api(
        e, kandidat=lambda a_, t_: daftar_tugas.pop(0),
        hasil_ig=hasil_ig)
    try:
        stop = threading.Event()
        cek("API gagal IG sebelum klik: return True",
            e._satu_tugas(a, stop) is True)
        cek("gagal sebelum klik: cap/jeda tidak dicatat, pending "
            "clear, claim API dibatalkan",
            a["history"] == [] and a["last_action"] == 0
            and a["pending"] is None
            and "target:blank" in eng.blocked_ids(a)
            and calls["post"] == ["/api/tasks/101/start",
                                  "/api/tasks/101/cancel"])
        cek("tugas API berikutnya jalan sesudah gagal",
            e._satu_tugas(a, stop) is True
            and len(a["history"]) == 1 and a["pending"] is None
            and "target:bagus" in eng.blocked_ids(a)
            and calls["post"][-2:] == ["/api/tasks/102/start",
                                       "/api/tasks/102/api-check"])
        cek("klik uncertain: pending clear, cap dicatat, diblokir",
            e._satu_tugas(a, stop) is True and a["pending"] is None
            and len(a["history"]) == 2
            and "target:ragu" in eng.blocked_ids(a))
    finally:
        sb.do_action = asli_action


def test_log_profile_backoff_gone_bukti():
    # profile expired/org lain -> recreate tanpa profileId sekali
    bodies = []
    class Resp:
        def __init__(self, code, data): self.status_code, self._d = code, data
        def json(self): return self._d
    asli_post = sb.requests.post
    sb._PROFILE_OK.clear()
    def post(url, headers=None, json=None, timeout=None):
        bodies.append((url, json))
        if url.endswith("/profiles"):
            return Resp(201, {"name": json["name"]})
        if len([b for b in bodies if b[0].endswith("/browsers")]) == 1:
            return Resp(404, {"code": "not_found", "message":
                              "profile not found"})
        return Resp(200, {"session_id": "sess-baru",
                          "cdp_ws_url": "wss://x"})
    sb.requests.post = post
    try:
        sess = sb.create_session("k", AKUN, SETTING)
    finally:
        sb.requests.post = asli_post
    cek("profile belum ada di org: buat profile + retry sekali",
        sess["id"] == "sess-baru" and sess["_profile_recreated"]
        and sess["profileId"] == eng.kernel_profile_name(AKUN))
    e, store = buat_engine()
    a = e.add_account("akun_log", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    store.settings.update(kernel_api_keys=["k"], proxy_on=False)
    _calls, asli_action = pasang_api(e, kandidat=[])
    try:
        cek("API nunggu: tidak ada tugas, return False, tidak parkir",
            e._satu_tugas(a, threading.Event()) is False
            and not a.get("suspend_parked")
            and "nunggu" in e.status["akun_log"]["status"]
            and "0 tugas" in e.status["akun_log"]["info"])
    finally:
        sb.do_action = asli_action
    e.stop_all()


def test_fix_egi_proxy_dan_pacing():
    d = eng.DEFAULT_SETTINGS
    cek("default paralel5 Kernel Free stagger15 proxy mati cap10 jeda2 reuse720 pacing4",
        d["paralel"] == 5 and d["kernel_per_key"] == 5 and d["stagger_detik"] == 15
        and d["proxy_on"] is False
        and d["pacing_global_detik"] == 4
        and d["max_jam"] == 25 and d["max_hari"] == 0
        and d["jeda_menit"] == 2
        and d["reuse_session_detik"] == 259200
        and d["idle_session_detik"] == 120
        and d["tunggu_follow_ms"] == 20000
        and d["tunggu_like_ms"] == 20000
        and d["retry_tugas"] == 1 and d["hemat_media"] is True
        and d["kuota_refill_per_jam"] == 25
        and d["kuota_maks"] == 3 and d["kuota_follow"] == 1
        and d["kuota_like"] == 0.5 and d["kuota_min_like"] == 2
        and d["tahan_tugas_detik"] == 60
        and d["jeda_aman_detik"] == 10
        and d["jeda_lapor_detik"] == 3
        and d["batas_cek_status"] == 3
        and d["jeda_lanjut_detik"] == 15
        and d["istirahat_action_block_jam"] == 24
        and d["tahan_tugas_detik"] == 60
        and d["jeda_cek_kosong_detik"] == 60
        and d["klik_timeout_ms"] == 15000
        and d["auto_start"] is False and d["kuota_aktif"] is True
        and "unfollow_aktif" not in d
        and d["surfing_aktif"] is False)
    # setting live lama proxy nyala/stagger2: migrasi sekali ke
    # proxy mati + stagger15 (keputusan Egi), paralel50 tetap
    tmp = tempfile.mkdtemp()
    st0 = eng.Store(tmp)
    st0.settings.update(paralel=50, stagger_detik=2, proxy_on=True,
                        jeda_menit=6, reuse_session_detik=0,
                        pacing_global_detik=1, max_jam=25, max_hari=999)
    # file live lama: belum ada flag migrasi
    st0.settings.pop("migrasi_proxy_opsional", None)
    st0.settings.pop("migrasi_session_reuse", None)
    st0.settings.pop("migrasi_pacing_pr", None)
    st0.settings.pop("migrasi_kernel_tetap", None)
    st0.save()
    st1 = eng.Store(tmp)
    cek("migrasi lama: proxy mati stagger15 jeda2 session tetap cap screenshot",
        st1.settings["paralel"] == 50
        and st1.settings["stagger_detik"] == 15
        and st1.settings["jeda_menit"] == 2
        and st1.settings["reuse_session_detik"] == 259200
        and st1.settings["idle_session_detik"] == 120
        and st1.settings["max_jam"] == 25
        and st1.settings["max_hari"] == 0
        and st1.settings["kuota_aktif"] is True
        and st1.settings["kuota_refill_per_jam"] == 25
        and st1.settings["proxy_on"] is False
        and st1.settings["pacing_global_detik"] == 4
        and not any("di-clamp" in e["text"] for e in st1.events))
    # sesudah migrasi, pilihan Egi dihormati (nyalakan lagi boleh)
    st1.settings.update(proxy_on=True, stagger_detik=2, jeda_menit=6,
                        pacing_global_detik=1)
    st1.save()
    st2 = eng.Store(tmp)
    cek("sesudah migrasi pilihan proxy/stagger Egi tetap",
        st2.settings["proxy_on"] is True
        and st2.settings["stagger_detik"] == 2
        and st2.settings["jeda_menit"] == 6
        and st2.settings["pacing_global_detik"] == 1)
    # start_all stagger: delay i*15, bukan serentak
    e_st, store_st = buat_engine()
    store_st.settings.update(proxy_on=False, stagger_detik=15)
    delays = []
    e_st.start = lambda nama, delay=0: delays.append(delay) or "ok"
    for nm in ("st_a", "st_b", "st_c"):
        e_st.add_account(nm, '[{"name":"token","value":"t"},'
                         '{"name":"kd","value":"k"}]', "123%3Adummy")
    e_st.start_all()
    cek("Jalankan Semua stagger 0/15/30 detik, tidak serentak",
        delays == [0, 15, 30])
    # proxy mati: cek_proxy tidak memarkir, _proxy_sehat True
    e_np, store_np = buat_engine()
    e_np.cek_proxy_akun = lambda a, paksa=False: eng.Engine.cek_proxy_akun(e_np, a, paksa)
    store_np.settings["proxy_on"] = False
    a_np = e_np.add_account("akun_np", '[{"name":"token","value":"t"},'
                            '{"name":"kd","value":"k"}]', "123%3Adummy")
    a_np["proxy_until"] = time.time() + 9999
    a_np["proxy_cek_ok"] = False
    a_np["rest_info"] = "proxy gagal lama"
    a_np["rest_until"] = time.time() + 9999
    cek("proxy mati sehat + sisa jeda proxy lama dibersihkan",
        e_np._proxy_sehat(a_np) is True
        and a_np["proxy_until"] == 0 and a_np["rest_until"] == 0
        and "MATI" in e_np.cek_proxy("akun_np"))
    # pacing global: slot kedua menunggu gap
    e, store = buat_engine()
    store.settings["pacing_global_detik"] = 1
    t0 = time.time()
    e._pace_global({"nama": "a"})
    e._pace_global({"nama": "b"})
    cek("pacing global antar akun", time.time() - t0 >= 0.9)
    # semaphore sebelum claim: fetch tidak jalan saat slot penuh
    e2, store2 = buat_engine()
    store2.settings["paralel"] = 1
    e2.refresh_semaphore()
    a2 = e2.add_account("akun_sem", '[{"name":"token","value":"t"},'
                        '{"name":"kd","value":"k"}]', "123%3Adummy")
    a2["account_id"] = 1
    fetch = {"n": 0}
    store2.settings.update(kernel_api_keys=["k"], proxy_on=False)
    _calls, asli_action2 = pasang_api(
        e2, kandidat=[], fetch_counter=fetch)
    e2.semaphore.acquire()
    th = threading.Thread(target=e2._satu_tugas,
                          args=(a2, threading.Event()), daemon=True)
    th.start()
    time.sleep(0.3)
    cek("semaphore sebelum fetch/claim", fetch["n"] == 0)
    e2.semaphore.release()
    th.join(5)
    cek("fetch jalan sesudah slot bebas", fetch["n"] == 1)
    sb.do_action = asli_action2
    # backoff 429 PER AKUN (Egi 27 Des): yang kena cuma akun itu
    # istirahat, akun lain jalan terus, bukan jeda global
    tunggu_a = e._catat_start_rate_limit("a")
    sampai_a = e._backoff_until["a"]
    cek("429: akun kena istirahat 60 detik",
        tunggu_a == 60 and sampai_a > time.time() + 50)
    cek("429: akun lain tidak ikut istirahat",
        "b" not in e._backoff_until
        and e._start_backoff_wait("b", threading.Event()) is True)
    e._catat_start_rate_limit("a")
    cek("backoff akun sama tidak diperpanjang in-flight bersamaan",
        e._backoff_until["a"] == sampai_a)
    tunggu_b = e._catat_start_rate_limit("b")
    cek("akun lain kena 429 mulai levelnya sendiri 60, bukan 120",
        tunggu_b == 60 and e._backoff_until["a"] == sampai_a)
    e._backoff_until["a"] = time.time() - 1
    tunggu_a2 = e._catat_start_rate_limit("a")
    cek("akun sama kena lagi sesudah habis naik level 120",
        tunggu_a2 == 120
        and e._backoff_until["a"] > time.time() + 100
        and e._backoff_until["b"] < time.time() + 100)
    e._catat_start_sukses("a")
    e._backoff_until["a"] = time.time() - 1
    cek("start sukses reset level akun itu saja",
        e._catat_start_rate_limit("a") == 60
        and e._backoff_level["b"] == 1)
    cek("log 429 bunyi akun ini saja, bukan global/suspend",
        any("akun ini saja istirahat" in ev["text"]
            and "bukan suspend" in ev["text"]
            for ev in store.events)
        and not any("backoff global" in ev["text"]
                    or "semua akun" in ev["text"]
                    for ev in store.events))
    # circuit breaker juga per akun
    for _ in range(eng.CIRCUIT_BATAS):
        e._catat_start_error("a", "dummy")
    cek("circuit breaker jeda akun itu saja, akun lain bebas",
        e._circuit_until["a"] > time.time() + 60
        and "b" not in e._circuit_until
        and e._start_backoff_wait("c", threading.Event()) is True)
    cek("tidak ada jeda global di stats dashboard",
        "circuit_until" not in e.public_status()["stats"])
    # gerbang request: akun istirahat tertahan, akun lain lolos
    stop_cek = threading.Event()
    stop_cek.set()
    e._pace_stop[threading.get_ident()] = stop_cek
    try:
        lolos_b = e._pace_global({"nama": "c"}, kind="get") is True
        try:
            e._pace_global({"nama": "a"}, kind="get")
            tertahan_a = False
        except Exception:
            tertahan_a = True
    finally:
        e._pace_stop.pop(threading.get_ident(), None)
    cek("request akun lain lolos saat satu akun backoff 429",
        lolos_b and tertahan_a)
    n0 = len(store.events)
    for _ in range(3):
        store.log("error sama dummy", "error", "a")
    cek("log error berulang digrup hitungan",
        len(store.events) == n0 + 1
        and store.events[-1]["count"] == 3)
    # blacklist persisten lintas restart + dedupe lintas akun
    e.gone_until["999"] = time.time() + 3600
    e.gone_until["targetgone"] = time.time() + 3600
    store.save()
    st2 = eng.Store(store.dir)
    cek("blacklist IG_ACCOUNT_GONE persisten",
        "999" in st2.gone_until and "targetgone" in st2.gone_until)
    # parsing proxy format umum + error tanpa password
    for teks, scheme in [
            ("user:pass@proxy.contoh:8080", "http"),
            ("http://user:pass@proxy.contoh:8080", "http"),
            ("socks5://user:pass@proxy.contoh:1080", "socks5"),
            ("proxy.contoh:8080:user:pass", "http"),
            ("proxy.contoh:8080", "http")]:
        hasil = eng.parse_proxy(teks)
        cek(f"parse proxy {scheme} {teks.split('@')[-1]}",
            hasil["proxy_scheme"] == scheme
            and hasil["proxy_host"] == "proxy.contoh")
    try:
        eng.parse_proxy("user:rahasia@proxy.contoh:bukanport")
        cek("parse proxy rusak ditolak", False)
    except ValueError as ex:
        cek("parse proxy rusak jelas tanpa password",
            "rahasia" not in str(ex) and "port" in str(ex))
    # auth diteruskan ke Kernel proxyUrl, scheme + encoding
    sp = dict(SETTING, proxy_on=True, proxy_scheme="socks5",
              proxy_host="proxy.contoh", proxy_port=1080,
              proxy_user="user__cr.id", proxy_pass="p@ss:word")
    body = eng.kernel_payload(dict(AKUN), sp, "k", proxy_id="px9")
    cek("proxy custom Kernel diteruskan sebagai proxy id",
        body["proxy"] == {"id": "px9"})
    # tidak ada fallback tanpa proxy: format kotor -> session ditolak
    panggilan = {"n": 0}
    asli_post = sb.requests.post
    sb.requests.post = lambda *a, **k: panggilan.__setitem__(
        "n", panggilan["n"] + 1)
    try:
        try:
            sb.create_session("k", dict(AKUN), dict(
                sp, proxy_host="http://proxy.contoh:1080"))
            cek("proxy format kotor ditolak", False)
        except sb.KernelError as ex:
            cek("tidak ada fallback tanpa proxy",
                panggilan["n"] == 0 and "proxy" in str(ex).lower())
    finally:
        sb.requests.post = asli_post
    # klasifikasi error proxy
    cek("error proxy terklasifikasi",
        "auth" in eng.classify_proxy_error("407", 407)
        and "TUNNEL" in eng.classify_proxy_error(
            "ERR_TUNNEL_CONNECTION_FAILED")
        and "CLOSED" in eng.classify_proxy_error(
            "ERR_CONNECTION_CLOSED")
        and "timeout" in eng.classify_proxy_error("timed out"))
    # cek proxy gagal = jeda + tidak claim; ok = exit IP
    e3, store3 = buat_engine()
    e3.cek_proxy_akun = eng.Engine.cek_proxy_akun.__get__(e3)
    a3 = e3.add_account("akun_proxy", '[{"name":"token","value":"t"},'
                        '{"name":"kd","value":"k"}]', "123%3Adummy")
    a3["account_id"] = 1
    asli_get = eng.requests.get
    def get_gagal(*a, **k):
        raise eng.requests.ConnectionError(
            "ERR_TUNNEL_CONNECTION_FAILED dummy-pass")
    eng.requests.get = get_gagal
    try:
        pesan = e3.cek_proxy("akun_proxy")
    finally:
        eng.requests.get = asli_get
    cek("cek proxy gagal: jeda + error ringkas tanpa password",
        "PROXY GAGAL" in pesan and "TUNNEL" in pesan
        and a3["rest_until"] > time.time()
        and "dummy-pass" not in pesan
        and all("dummy-pass" not in ev["text"]
                for ev in store3.events))
    fetch3 = {"n": 0}
    _calls, asli_w = pasang_api(e3, kandidat=[],
                                fetch_counter=fetch3)
    eng.requests.get = get_gagal
    try:
        a3["proxy_cek_time"] = 0
        e3._satu_tugas(a3, threading.Event())
    finally:
        eng.requests.get = asli_get
    cek("proxy gagal: tugas tidak di-claim/fetch", fetch3["n"] == 0)
    sb.do_action = asli_w
    class RespIP:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"ip": "203.0.113.7"}
    eng.requests.get = lambda *a, **k: RespIP()
    try:
        pesan = e3.cek_proxy("akun_proxy")
    finally:
        eng.requests.get = asli_get
    cek("cek proxy ok tampil exit IP + jeda bersih",
        "PROXY OK" in pesan and "203.0.113.7" in pesan
        and a3["proxy_cek_ok"] and a3["rest_until"] == 0)
    # profile recover tanpa profileId di respons create
    bodies = []
    class Resp:
        def __init__(self, code, data):
            self.status_code, self._d = code, data
        def json(self): return self._d
    sb._PROFILE_OK.clear(); sb._PROXY_OK.clear()
    def post2(url, headers=None, json=None, timeout=None):
        bodies.append((url, json))
        if url.endswith("/proxies"):
            return Resp(403, {"code": "insufficient_plan",
                              "message": "custom proxy not on plan"})
        return Resp(200, {})
    asli_get_sb = sb.requests.get
    sb.requests.post = post2
    sb.requests.get = lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("GET session/profiles tidak boleh dipanggil"))
    try:
        sb.create_session("k", dict(AKUN), sp)
        cek("proxy socks5/custom plan Free ditolak jelas", False)
    except sb.KernelError as ex:
        cek("proxy socks5/custom plan Free ditolak jelas",
            "hanya http/https" in str(ex) or "plan" in str(ex))
    finally:
        sb.requests.post = asli_post
        sb.requests.get = asli_get_sb
    a3["kernel_profiles"] = {}
    e3._catat_kernel(a3, {"profile_id": "", "profile_recreated": True,
                         "session_id": "sess-x", "attempts": 1}, "key1")
    cek("profile recover tanpa ID: marker pending per key tersimpan",
        a3["kernel_profiles"][eng.kernel_key_id("key1")]
        == "pending:sess-x"
        and eng.kernel_payload(a3, sp, "key1")["profile"]["name"]
        == eng.kernel_profile_name(a3))
    # tombol hilang klasifikasi + klik timeout terverifikasi
    page = FakeIGPage("Log in to Instagram")
    try:
        sb._klik_follow(page, tunggu_ms=10)
        cek("tombol hilang login terklasifikasi", False)
    except sb.TargetUnavailable as ex:
        cek("tombol hilang login terklasifikasi", ex.status == "login")
    state = {"following": False}
    btn = FakeBtn("Follow")
    btn_fol = FakeBtn("Following", visible=False)
    def klik_timeout():
        btn.visible = False
        btn_fol.visible = True
        raise TimeoutError("klik timeout dummy")
    btn.on_click = klik_timeout
    page = FakeIGPage("profil", tombol=[btn, btn_fol])
    hasil = sb._klik_follow(page, tunggu_ms=1000, klik_ms=15000)
    cek("klik timeout diverifikasi sebelum uncertain",
        "terverifikasi" in hasil)
    cek("klik timeout dari setting 15 detik",
        sb._klik_ms({"klik_timeout_ms": 15000}) == 15000
        and sb._klik_ms({}) == 15000)
    # pacing 0 = mati, tidak menunggu
    e.store.settings["pacing_global_detik"] = 0
    e._pace_next = time.time() + 30
    t0 = time.time()
    e._pace_global({"nama": "a"})
    cek("pacing 0 mati tidak menunggu", time.time() - t0 < 0.5)
    e.store.settings["pacing_global_detik"] = 1
    # cek proxy semua: 12 akun bersamaan, semua ok
    e4, store4 = buat_engine()
    for i in range(12):
        a4 = e4.add_account(f"akun_cp{i}", '[{"name":"token","value":"t"},'
                            '{"name":"kd","value":"k"}]', "123%3Adummy")
        a4["account_id"] = i + 1
    e4.cek_proxy_akun = lambda a, paksa=False: True
    cek("cek proxy semua 12 akun ok",
        "12 OK, 0 GAGAL" in e4.cek_proxy())
    # bind publik default
    dash = (pathlib.Path(__file__).parent / "dashboard.py").read_text()
    inst = (pathlib.Path(__file__).parent / "install.sh").read_text()
    cek("bind dashboard publik default + cek proxy di UI",
        'DASHBOARD_BIND", "0.0.0.0"' in dash
        and "DASHBOARD_BIND=0.0.0.0" in inst
        and "CEK PROXY" in dash and "PROXY GAGAL" in dash
        and "dummy-pass" not in dash)


def test_pacing_pr_anti_too_many():
    # GET daftar tugas single-flight PER AKUN: daftar pr.social
    # beda per akun, cache bersama bikin tugas akun lain yang
    # sudah dikerjakan akun ini tampil terlarang semua.
    pr = eng.PrClient({})
    hit = {"n": 0}
    def fake_get(a, path, referer="/tasks"):
        hit["n"] += 1
        time.sleep(0.05)
        return {"list": {"rows": [{"id": 1}]}}
    pr._get = fake_get
    ths = [threading.Thread(target=pr._task_rows,
                            args=({"nama": "a0"}, 1))
           for i in range(10)]
    [t.start() for t in ths]; [t.join() for t in ths]
    cek("GET tugas single-flight akun sama 1 fetch", hit["n"] == 1)
    # Wallet tidak fetch tiap sukses: saldo segar <2mnt dilewati,
    # paksa tetap fetch.
    pr2 = eng.PrClient({})
    hit2 = {"n": 0}
    pr2._get = lambda a, path, referer="/wallet": hit2.__setitem__(
        "n", hit2["n"] + 1) or {"ok": True, "balance": 0.05}
    akun = {"nama": "w", "balance": 0.05, "balance_time": time.time()}
    pr2.fetch_wallet(akun)
    cek("wallet segar tidak fetch ulang", hit2["n"] == 0)
    pr2.fetch_wallet(akun, paksa=True)
    cek("wallet paksa tetap fetch", hit2["n"] == 1)
    # Rotate key maks 10/key: 25 reservasi akun tersebar 10/10/5,
    # akun ke-26 menunggu (tidak ada key ke-4) bukan tembus 11.
    e, store = buat_engine()
    store.settings["kernel_api_key"] = ""
    store.settings["kernel_api_keys"] = ["k1", "k2", "k3"]
    for i in range(16):
        store.accounts.append(eng.new_account(f"akun{i}"))
    keys = [e.acquire_key_akun(f"akun{i}") for i in range(15)]
    from collections import Counter
    cek("ikatan tetap maks 5 akun/key (15 akun 3 key), ke-16 minta key baru",
        sorted(Counter(keys).values()) == [5, 5, 5]
        and e.acquire_key_akun("akun15") == ""
        and e.acquire_key_akun("akun0") == keys[0])


def test_stagger_countdown_wake():
    e, store = buat_engine()
    a = e.add_account("akun_stagger", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    a["account_id"] = 1
    # Worker stagger 2 detik: wake_at terisi, lalu bangun & ambil tugas
    ambil = {"n": 0}
    store.settings.update(kernel_api_keys=["k"], proxy_on=False)
    _calls, asli_action3 = pasang_api(e, kandidat=[],
                                      fetch_counter=ambil)
    store.settings["jeda_cek_kosong_detik"] = 60
    t0 = time.time()
    e.start("akun_stagger", delay=2)
    time.sleep(0.3)
    st = e.public_status()["accounts"][0]
    cek("stagger countdown wake_at live, bukan teks statis",
        st["status"] == "stagger" and st["wake_at"] > time.time()
        and 0 < st["wake_sisa_detik"] <= 2
        and "mulai dalam" not in st["info"])
    batas = time.time() + 5
    while ambil["n"] == 0 and time.time() < batas:
        time.sleep(0.1)
    cek("worker bangun sesudah stagger 2 detik, ambil tugas",
        ambil["n"] >= 1 and time.time() - t0 < 5)
    st = e.public_status()["accounts"][0]
    cek("status stagger basi dibersihkan sesudah bangun",
        st["status"] != "stagger")
    e.stop("akun_stagger")
    sb.do_action = asli_action3
    # GET daftar tugas bebas antre pacing, POST tetap kena gap
    e2, store2 = buat_engine()
    store2.settings["pacing_global_detik"] = 5
    e2._pace_next = time.time() + 30
    t0 = time.time()
    e2._pace_global({"nama": "a"}, kind="get")
    cek("GET tugas tidak antre pacing menit-menitan",
        time.time() - t0 < 0.5)
    # Antre pacing tanpa reservasi hantu: 5 penunggu POST bersamaan
    # tidak memesan slot 5x gap ke masa depan.
    e3, store3 = buat_engine()
    store3.settings["pacing_global_detik"] = 1
    e3._pace_global({"nama": "pertama"})
    hasil = []
    def antre(nama):
        e3._pace_global({"nama": nama})
        hasil.append(nama)
    ths = [threading.Thread(target=antre, args=(f"akun{i}",),
                            daemon=True) for i in range(5)]
    for th in ths:
        th.start()
    time.sleep(0.3)
    cek("pacing tanpa reservasi slot hantu jauh",
        e3._pace_next - time.time() <= 1.1)
    for th in ths:
        th.join(10)
    cek("semua antre pacing akhirnya bangun", len(hasil) == 5)
    # Dashboard countdown tick 1 detik tanpa rerender
    dash = (pathlib.Path(__file__).parent / "dashboard.py").read_text()
    cek("dashboard countdown live data-wake",
        "data-wake" in dash and "sisaDetik" in dash
        and "bangun, lanjut" in dash)



def test_splash_proxy_lambat_retry_ip_baru():
    # Timeout goto/splash: retry session TETAP sama (salt/IP tidak
    # diganti, tidak bikin session baru).
    akun = dict(AKUN, proxy_salt=0)
    salt_terlihat = []
    def attempt_timeout(api_key, account, settings, url, aksi, deps):
        salt_terlihat.append(account.get("proxy_salt"))
        if len(salt_terlihat) < 3:
            raise sb.StageTimeout("IG splash/blank", "15 detik")
        return {"status": "ok", "info": "klik follow", "clicked": True,
                "profile_id": "prof-dummy"}
    hasil = sb.do_action("k", akun, dict(SETTING, retry_tugas=2),
                         "follow", "target_contoh",
                         _deps={"attempt_once": attempt_timeout,
                                "sleep": lambda x: None})
    cek("splash timeout retry session tetap sama, salt tidak naik",
        hasil["status"] == "ok" and salt_terlihat == [0, 0, 0]
        and hasil["proxy_salt"] == 0 and akun["proxy_salt"] == 0)
    # proxy_failed sebelum klik ikut retry IP baru, bukan langsung jeda
    akun = dict(AKUN, proxy_salt=5)
    salt_terlihat.clear()
    def attempt_proxy(api_key, account, settings, url, aksi, deps):
        salt_terlihat.append(account.get("proxy_salt"))
        if len(salt_terlihat) < 3:
            return {"status": "proxy_failed", "info": "tunnel gagal",
                    "clicked": False, "profile_id": "prof-dummy"}
        return {"status": "ok", "info": "klik follow", "clicked": True,
                "profile_id": "prof-dummy"}
    hasil = sb.do_action("k", akun, dict(SETTING, retry_tugas=2),
                         "follow", "target_contoh",
                         _deps={"attempt_once": attempt_proxy,
                                "sleep": lambda x: None})
    cek("proxy_failed retry session tetap sama sebelum jeda",
        hasil["status"] == "ok" and salt_terlihat == [5, 5, 5])
    # goto wait_until=commit timeout pendek; splash dipotong
    # T_SPLASH_MS, tidak nunggu full load/domcontentloaded.
    class LocKosong:
        def count(self):
            return 0
        @property
        def first(self):
            return self
        def filter(self, **kw):
            return self
        def nth(self, i):
            return self
        def is_visible(self):
            return False
    class PageSplash:
        url = "https://www.instagram.com/target_contoh/"
        goto_kw = None
        def goto(self, url, **kw):
            PageSplash.goto_kw = kw
        def evaluate(self, js):
            return ""
        def get_by_role(self, *a, **kw):
            return LocKosong()
        def locator(self, selector):
            return LocKosong()
        def wait_for_timeout(self, ms):
            time.sleep(0.01)
    class CtxSplash(FakeContext):
        pages = [PageSplash()]
    class BrowserSplash:
        contexts = [CtxSplash()]
        def close(self):
            pass
    splash_asli = sb.T_SPLASH_MS
    sb.T_SPLASH_MS = 200
    try:
        hasil = sb.do_action(
            "k", dict(AKUN), dict(SETTING, retry_tugas=0),
            "follow", "target_contoh",
            _deps={"create_session": lambda *a: {
                       "id": "sess-dummy", "websocketUrl": "ws://dummy",
                       "profileId": "prof-dummy"},
                   "release_session": lambda *a: 0.0,
                   "connect": lambda s: BrowserSplash(),
                   "sleep": lambda x: None})
    finally:
        sb.T_SPLASH_MS = splash_asli
    cek("goto commit timeout 20 detik, splash dipotong jadi timeout",
        PageSplash.goto_kw == {"wait_until": "commit",
                               "timeout": sb.T_GOTO_MS}
        and sb.T_GOTO_MS == 20_000 and sb.T_SPLASH_MS == 15_000
        and hasil["status"] == "timeout" and not hasil["clicked"]
        and "splash" in hasil["info"])
    # Tombol muncul walau teks body kosong: langsung siap, tidak
    # nunggu full load.
    page = FakeIGPage("", tombol=[FakeBtn("Follow")])
    cek("tombol follow terlihat = siap walau splash teks kosong",
        sb._tunggu_siap(page, "follow") == "ok")


def test_sisa_istirahat_proxy_lama_bangun():
    # Load state lama proxy MATI: sisa PROXY GAGAL clear sejak load,
    # jeda non-proxy (429) tetap dihormati.
    tmp = tempfile.mkdtemp()
    st0 = eng.Store(tmp)
    st0.settings.update(proxy_on=False, migrasi_proxy_opsional=True)
    a0 = eng.new_account("akun_proxy_lama")
    a0.update(proxy_until=time.time() + 9999, proxy_info="tunnel",
              proxy_cek_ok=False, proxy_cek_time=int(time.time()),
              proxy_cek_error="tunnel proxy gagal", proxy_ip="1.2.3.4",
              rest_until=time.time() + 9999,
              rest_info="proxy gagal sesudah retry ganti IP, jeda 20 menit")
    b0 = eng.new_account("akun_429")
    b0.update(rest_until=time.time() + 9999,
              rest_info="429 Too Many Requests (bukan suspend)")
    c0 = eng.new_account("akun_tanpa_proxy")
    c0.update(rest_until=time.time() + 9999,
              rest_info="koneksi IG gagal tanpa proxy, jeda 10 menit")
    st0.accounts = [a0, b0, c0]
    st0.save()
    st1 = eng.Store(tmp)
    a1, b1, c1 = st1.accounts
    cek("load proxy mati: sisa istirahat PROXY GAGAL lama clear",
        a1["rest_until"] == 0 and a1["rest_info"] == ""
        and a1["proxy_until"] == 0 and a1["proxy_cek_ok"] is None
        and a1["proxy_cek_error"] == "" and a1["proxy_ip"] == "")
    cek("load proxy mati: jeda 429 + koneksi tanpa proxy tetap",
        b1["rest_until"] > time.time()
        and c1["rest_until"] > time.time())
    # Worker sedang tidur istirahat proxy, proxy dimatikan di tengah:
    # bangun <5 detik dan ambil tugas, tidak menunggu sisa jeda.
    e, store = buat_engine()
    a = e.add_account("akun_bangun", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    a["account_id"] = 1
    a.update(proxy_until=time.time() + 9999, proxy_cek_ok=False,
             proxy_cek_error="tunnel proxy gagal",
             rest_until=time.time() + 9999,
             rest_info="proxy gagal sesudah retry ganti IP, jeda 20 menit")
    ambil = {"n": 0}
    store.settings["kernel_api_keys"] = ["k"]
    _calls, asli_w = pasang_api(e, kandidat=[],
                                fetch_counter=ambil)
    store.settings["jeda_cek_kosong_detik"] = 60
    e.start("akun_bangun")
    time.sleep(0.4)
    cek("worker tidur istirahat proxy saat proxy masih nyala",
        ambil["n"] == 0
        and e.public_status()["accounts"][0]["proxy_gagal"] is True)
    store.settings["proxy_on"] = False
    n = e.bersihkan_sisa_proxy_semua()
    batas = time.time() + 5
    while ambil["n"] == 0 and time.time() < batas:
        time.sleep(0.1)
    st = e.public_status()["accounts"][0]
    cek("proxy dimatikan: worker bangun + ambil tugas tanpa proxy",
        n == 1 and ambil["n"] >= 1 and a["rest_until"] == 0)
    cek("proxy mati: kartu tidak PROXY GAGAL, sisa istirahat 0",
        st["proxy_gagal"] is False and st["rest_sisa_detik"] == 0
        and st["proxy_cek_error"] == "" and st["proxy_on"] is False)
    e.stop("akun_bangun")
    # Start langsung saat proxy mati juga clear (tidak tidur dulu)
    e2, store2 = buat_engine()
    store2.settings["proxy_on"] = False
    a2 = e2.add_account("akun_start", '[{"name":"token","value":"t"},'
                        '{"name":"kd","value":"k"}]', "123%3Adummy")
    a2["account_id"] = 1
    a2.update(rest_until=time.time() + 9999,
              rest_info="proxy wajib NYALA (Setting > Proxy rotate)")
    ambil2 = {"n": 0}
    store2.settings["kernel_api_keys"] = ["k"]
    pasang_api(e2, kandidat=[], fetch_counter=ambil2)
    store2.settings["jeda_cek_kosong_detik"] = 60
    e2.start("akun_start")
    batas = time.time() + 5
    while ambil2["n"] == 0 and time.time() < batas:
        time.sleep(0.1)
    cek("start proxy mati: sisa proxy wajib lama clear, langsung jalan",
        ambil2["n"] >= 1 and a2["rest_until"] == 0)
    e2.stop("akun_start")
    sb.do_action = asli_w
    dash = (pathlib.Path(__file__).parent / "dashboard.py").read_text()
    cek("dashboard simpan proxy mati ikut clear sisa proxy",
        "bersihkan_sisa_proxy_semua" in dash)



def test_session_reuse_idle_dan_suspend_stop_total():
    # --- session Kernel dipakai ulang idle antar tugas maks 12 menit ---
    sb.release_all_pooled()
    buat = {"n": 0}
    lepas = []

    class PageReuse(FakeIGPage):
        def goto(self, url, **kw):
            self.url = url
            # target baru: tombol Follow tampil lagi
            for b in self.tombol:
                b.visible = b.text.strip() == "Follow"

    btn_follow = FakeBtn("Follow")
    btn_following = FakeBtn("Following", visible=False)
    btn_follow.on_click = lambda: (
        setattr(btn_follow, "visible", False),
        setattr(btn_following, "visible", True))
    page = PageReuse("profil target", tombol=[btn_follow, btn_following])

    class CtxReuse(FakeContext):
        pages = [page]

    class BrowserReuse:
        contexts = [CtxReuse()]

        def close(self):
            pass

    def create(api_key, account, settings):
        buat["n"] += 1
        return {"id": f"sess-reuse-{buat['n']}",
                "websocketUrl": "ws://dummy", "profileId": "prof-dummy"}

    def release(api_key, sid):
        lepas.append(sid)
        return 0.01

    deps = {"create_session": create, "release_session": release,
            "connect": lambda s: BrowserReuse(),
            "sleep": lambda x: None}
    akun = dict(AKUN, nama="akun_reuse")
    setting = dict(SETTING, proxy_on=False, jeda_menit=2,
                   reuse_session_detik=720, retry_tugas=0)
    h1 = sb.do_action("k", akun, setting, "follow", "target_satu",
                      _deps=deps)
    h2 = sb.do_action("k", akun, setting, "follow", "target_dua",
                      _deps=deps)
    cek("Kernel: session tetap sama antar tugas, standby tidak dihapus",
        h1["status"] == h2["status"] == "ok"
        and buat["n"] == 1 and lepas == []
        and h1["session_alive"] and h2["session_alive"]
        and h2["session_reused"] and h2["sessions_created"] == 0
        and sb.pooled_info("akun_reuse")["session_id"] == "sess-reuse-1"
        and sb.pooled_info("akun_reuse")["standby"] is True)
    btn_follow.visible = True; btn_following.visible = False
    h3 = sb.do_action("k", akun, setting, "follow", "target_tiga",
                      _deps=deps)
    cek("tugas berikutnya session sama, tidak bikin baru",
        h3["status"] == "ok" and buat["n"] == 1 and lepas == []
        and h3["session_reused"])
    sb.disconnect_pooled("akun_reuse")
    cek("STOP: session tetap standby, tidak dihapus",
        sb.pooled_info("akun_reuse") is not None and lepas == [])
    # SUSPEND: session tidak dipakai ulang, langsung dilepas.
    page.teks = "We suspended your account"
    h4 = sb.do_action("k", akun, setting, "follow", "target_empat",
                      _deps=deps)
    cek("suspend: akun berhenti, session tetap standby tidak dihapus",
        h4["status"] == "suspend" and h4["session_alive"]
        and buat["n"] == 1 and lepas == []
        and sb.pooled_info("akun_reuse") is not None)
    sb.release_pooled("akun_reuse", paksa=True)
    page.teks = "profil target"

    # --- engine: SUSPEND langsung tab Suspend + STOP total ---
    e, store = buat_engine()
    store.settings.update(proxy_on=False, jeda_menit=2,
                          reuse_session_detik=720, stagger_detik=15,
                          tahan_tugas_detik=0, pacing_global_detik=0)
    a = e.add_account("akun_suspend", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    a["account_id"] = 1
    ambil = {"n": 0}
    store.settings["kernel_api_keys"] = ["k"]
    def ig_suspend():
        ambil["n"] += 1
        return {"status": "suspend",
                "info": "challenge_required dummy",
                "clicked": False, "attempts": 1,
                "sessions_created": 1, "session_alive": False,
                "profile_id": "prof-dummy",
                "session_id": "sess-suspend"}
    _calls, asli_action = pasang_api(
        e, kandidat=[tugas_api(777, "target_suspend")],
        hasil_ig=ig_suspend)
    try:
        e.start("akun_suspend")
        batas = time.time() + 5
        while "akun_suspend" in e.running and time.time() < batas:
            time.sleep(0.05)
        time.sleep(0.3)
    finally:
        sb.do_action = asli_action
    st = e.public_status()
    kartu = [x for x in st["accounts"] if x["nama"] == "akun_suspend"][0]
    cek("SUSPEND langsung tab Suspend + STOP total, tidak jalan lagi",
        a["suspend_parked"] and kartu["tab"] == "suspend"
        and kartu["status"] == "SUSPEND" and not kartu["running"]
        and "akun_suspend" not in e.running
        and "akun_suspend" not in e.desired
        and ambil["n"] == 1 and st["stats"]["suspend"] == 1)
    cek("SUSPEND tidak ikut Jalankan Semua / start ditolak",
        "recheck manual" in e.start("akun_suspend"))
    e.stop_all()


def test_login_stop_logout_stop_total():
    # Klasifikasi halaman login dari log live: tombol Open
    # Instagram / Log in / Sign up = LOGOUT, bukan MACET.
    cek("tombol open instagram+log in+sign up = login",
        eng.classify_page("open instagram,log in,sign up") == "login"
        and eng.classify_page("Log in Sign up") == "login"
        and eng.classify_page("Masuk Daftar") == "login")
    cek("profil normal tidak salah login",
        eng.classify_page("Follow 100 posts Following") == "ok"
        and eng.classify_page("Follow Log in") == "ok")

    e, store = buat_engine()
    store.settings.update(proxy_on=False, stagger_detik=0)
    a = e.add_account("akun_logout", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    a["pending"] = {"task_id": 99, "uncertain": False}
    ev = threading.Event()
    e.running["akun_logout"] = ev
    e.desired.add("akun_logout")
    e._parkir(a, "login", "tombol follow tidak ketemu, halaman login")
    st = e.public_status()
    kartu = [x for x in st["accounts"] if x["nama"] == "akun_logout"][0]
    cek("LOGIN langsung tab STOP/LOGOUT + STOP total",
        a["logout_parked"] and a["sesi_mati"] and a["pending"] is None
        and kartu["tab"] == "logout" and kartu["status"] == "LOGOUT"
        and kartu["state"] == "LOGOUT" and not kartu["running"]
        and "akun_logout" not in e.running
        and "akun_logout" not in e.desired and ev.is_set()
        and st["stats"]["logout"] == 1)
    cek("LOGOUT start ditolak, arahkan perbaiki sessionid",
        "STOP/LOGOUT" in e.start("akun_logout"))
    cek("LOGOUT tidak ikut Jalankan Semua",
        "Tidak ada akun" in e.start_all()
        and "akun_logout" not in e.running)
    # State lama sesi_mati (sebelum tab ini ada) ikut tab logout.
    lama = eng.new_account("akun_lama")
    lama.update(sessionid="123%3Adummy", cookie_token="t",
                cookie_kd="k", sesi_mati=True)
    cek("state lama sesi_mati masuk tab STOP/LOGOUT",
        eng.account_tab(lama) == "logout"
        and eng.account_state(lama) == "LOGOUT")
    # Perbaiki sessionid: parkir bersih, balik tab Akun.
    e.add_account("akun_logout", "", "456%3Adummybaru")
    cek("sessionid baru membersihkan LOGOUT, balik tab Akun",
        not a["logout_parked"] and not a["sesi_mati"]
        and eng.account_tab(a) == "akun"
        and eng.account_state(a, SETTING) == "LENGKAP")
    # Dashboard: tab + tombol perbaiki sessionid ada.
    dash = pathlib.Path(__file__).with_name("dashboard.py").read_text()
    cek("dashboard tab STOP/LOGOUT + PERBAIKI SESSIONID",
        '"logout","STOP/LOGOUT"' in dash
        and "PERBAIKI SESSIONID" in dash
        and "perbaikiSessionid" in dash)
    e.stop_all()


def test_key_tetap_tidak_rotate():
    import kernel_browser as sb
    cek("pesan kredit habis terdeteksi",
        sb._key_habis_pesan("Insufficient credits", 402) == "kredit"
        and sb._key_habis_pesan("quota exceeded") == "kredit")
    cek("pesan penuh 10 browser terdeteksi",
        sb._key_habis_pesan("concurrency limit reached") == "penuh"
        and sb._key_habis_pesan("Too many requests", 429) == "penuh"
        and sb._key_habis_pesan("profile not found") == "")
    e, store = buat_engine()
    store.settings["kernel_api_key"] = ""
    store.settings["kernel_api_keys"] = ["k1", "k2", "k3"]
    store.settings["kernel_api_key"] = "k1"
    a = e.add_account("akun_rotate", '[ {"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    a["pending"] = {"task_id": 7, "action": "follow",
                    "target": "target_sama", "clicked": False}
    panggilan = []
    def fn(api_key):
        panggilan.append(api_key)
        if api_key == "k1":
            return {"status": "key_habis", "key_habis": "kredit",
                    "info": "kredit habis", "clicked": False,
                    "attempts": 1, "sessions_created": 0,
                    "session_alive": False}
        if api_key == "k2":
            return {"status": "key_habis", "key_habis": "penuh",
                    "info": "penuh 10 browser", "clicked": False,
                    "attempts": 1, "sessions_created": 0,
                    "session_alive": False}
        return {"status": "ok", "info": "klik berhasil",
                "clicked": True, "attempts": 1,
                "sessions_created": 1, "session_alive": False}
    hasil, dipakai = e._kernel_rotate("akun_rotate", a, fn)
    cek("key tetap kredit habis: TIDAK rotate, pending tetap",
        panggilan == ["k1"] and dipakai == "k1"
        and hasil["status"] == "key_habis"
        and a["pending"]["task_id"] == 7)
    cek("key kredit habis ditandai, akun tidak pindah key",
        eng.kernel_key_id("k1") in e._key_habis
        and e.acquire_key_akun("akun_rotate") == ""
        and a["kernel_key_id"] == eng.kernel_key_id("k1"))
    # Semua key habis: hasil key_habis, pending tidak dibuang.
    e2, store2 = buat_engine()
    store2.settings["kernel_api_keys"] = ["only"]
    store2.settings["kernel_api_key"] = "only"
    a2 = e2.add_account("akun_habis", '[ {"name":"token","value":"t"},'
                        '{"name":"kd","value":"k"}]', "123%3Adummy")
    a2["pending"] = {"task_id": 8, "clicked": False}
    hasil2, _ = e2._kernel_rotate(
        "akun_habis", a2, lambda k: {
            "status": "key_habis", "key_habis": "kredit",
            "info": "kredit habis", "clicked": False, "attempts": 1,
            "sessions_created": 0, "session_alive": False})
    cek("semua key habis: tidak skip, pending tetap",
        hasil2["status"] == "key_habis"
        and a2["pending"]["task_id"] == 8)
    # 10 browser di k1 penuh -> acquire berikutnya rotate k2.
    e3, store3 = buat_engine()
    store3.settings["kernel_api_keys"] = ["ka", "kb"]
    store3.settings["kernel_api_key"] = "ka"
    for i in range(10):
        store3.accounts.append(eng.new_account(f"akun3_{i}"))
    diambil = [e3.acquire_key_akun(f"akun3_{i}") for i in range(10)]
    from collections import Counter as _C
    cek("10 akun terikat tetap 2 key maks 5/key",
        _C(diambil) == _C({"ka": 5, "kb": 5}))
    dash = pathlib.Path(__file__).with_name("dashboard.py").read_text()
    cek("dashboard teks ikatan tetap maks 5 akun/key, tanpa unfollow",
        "maks 5 akun" in dash and "tidak rotate" in dash
        and "unfollow" not in dash.lower())
    # Suspend/logout: akun berhenti, session tetap standby.
    import kernel_browser as _sb
    for status, nama_akun in (("suspend", "akun_susp_slot"),
                              ("login", "akun_log_slot")):
        e4, store4 = buat_engine()
        store4.settings["kernel_api_keys"] = ["ks"]
        store4.settings["kernel_api_key"] = "ks"
        a4 = e4.add_account(nama_akun, '[ {"name":"token","value":"t"},'
                            '{"name":"kd","value":"k"}]', "123%3Adummy")
        key4 = e4.acquire_key_akun(nama_akun)
        dilepas = []
        _sb._POOL[nama_akun] = {
            "nama": nama_akun, "lock": threading.Lock(),
            "browser": None, "api_key": key4,
            "session": {"id": "sess-slot"}, "sudah_lepas": False,
            "release_fn": lambda k, sid: dilepas.append(sid) or 0.0,
            "on_release": lambda n=nama_akun: e4._lepas_reservasi(n)}
        e4._parkir(a4, status, "dummy")
        cek(f"{status}: session tetap standby, slot key tetap terpegang",
            nama_akun in _sb._POOL and dilepas == []
            and nama_akun in e4._key_reservasi)
        _sb._POOL.pop(nama_akun, None)
        e4.stop_all()
    e.stop_all(); e2.stop_all(); e3.stop_all()



def test_playwright_satu_thread_force_release():
    # Bug live 26 Des: "Playwright Sync API inside the asyncio
    # loop" — session idle dibuat worker satu, dipakai worker lain,
    # force release suspend/logout menutup browser dari thread lain.
    # Semua sentuhan Playwright satu session wajib thread khusus.
    sb.release_all_pooled()
    sentuh = []  # (aksi, thread_id)
    lepas = []

    class PageThread(FakeIGPage):
        def goto(self, url, **kw):
            sentuh.append(("goto", threading.get_ident()))
            self.url = url
            for b in self.tombol:
                b.visible = b.text.strip() == "Follow"

    btn_follow = FakeBtn("Follow")
    btn_following = FakeBtn("Following", visible=False)
    btn_follow.on_click = lambda: (
        sentuh.append(("klik", threading.get_ident())),
        setattr(btn_follow, "visible", False),
        setattr(btn_following, "visible", True))
    page = PageThread("profil target",
                      tombol=[btn_follow, btn_following])

    class CtxThread(FakeContext):
        pages = [page]

    class BrowserThread:
        contexts = [CtxThread()]

        def close(self):
            sentuh.append(("close", threading.get_ident()))

    def connect(session):
        sentuh.append(("connect", threading.get_ident()))
        return BrowserThread()

    deps = {"create_session": lambda k, a, st: {
                "id": "sess-thread", "websocketUrl": "ws://dummy",
                "profileId": "prof-dummy"},
            "release_session": lambda k, sid: lepas.append(sid) or 0.01,
            "connect": connect, "sleep": lambda x: None}
    akun = dict(AKUN, nama="akun_thread")
    setting = dict(SETTING, proxy_on=False, jeda_menit=2,
                   reuse_session_detik=720, retry_tugas=0)
    hasil = {}

    def kerja(nama, target):
        hasil[nama] = sb.do_action("k", akun, setting, "follow",
                                   target, _deps=deps)

    # Tugas 1 worker A, tugas 2 (reuse idle) worker B.
    t_a = threading.Thread(target=kerja, args=("a", "target_satu"))
    t_a.start(); t_a.join()
    t_b = threading.Thread(target=kerja, args=("b", "target_dua"))
    t_b.start(); t_b.join()
    # Force release suspend/logout dari thread C.
    t_c = threading.Thread(
        target=lambda: sb.release_pooled("akun_thread", paksa=True))
    t_c.start(); t_c.join()
    thread_sentuh = {tid for _, tid in sentuh}
    cek("playwright thread khusus: session tetap, CDP putus, DELETE hanya force",
        hasil["a"]["status"] == hasil["b"]["status"] == "ok"
        and hasil["b"]["session_reused"]
        and [a for a, _ in sentuh].count("close") >= 2
        and len(thread_sentuh) == 1
        and lepas == ["sess-thread"]
        and sb.pooled_info("akun_thread") is None)



def test_full_cookie_ig_profile_tetap_tanpa_reinject():
    # Export cookie-editor: semua cookie IG dipertahankan,
    # domain lain dibuang, kedaluwarsa dibuang, sameSite dinormalkan.
    penuh_json = json.dumps([
        {"name": "sessionid", "value": "123%3Adummy",
         "domain": ".instagram.com", "path": "/", "secure": True,
         "httpOnly": True, "sameSite": "no_restriction",
         "expirationDate": 4102444800},
        {"name": "ds_user_id", "value": "123",
         "domain": ".instagram.com", "path": "/", "secure": True},
        {"name": "csrftoken", "value": "csrf-dummy",
         "domain": ".instagram.com", "path": "/", "secure": True},
        {"name": "mid", "value": "mid-dummy",
         "domain": ".instagram.com", "path": "/", "secure": True},
        {"name": "ig_did", "value": "did-dummy",
         "domain": "www.instagram.com", "path": "/", "secure": True},
        {"name": "datr", "value": "datr-dummy",
         "domain": ".instagram.com", "path": "/", "secure": True},
        {"name": "jahat", "value": "x", "domain": ".contoh.com",
         "path": "/"},
        {"name": "kedaluwarsa", "value": "x",
         "domain": ".instagram.com", "path": "/",
         "expirationDate": 1000000000},
    ])
    e, store = buat_engine()
    a = e.add_account(
        "akun_full", '[{"name":"token","value":"t"},'
        '{"name":"kd","value":"k"}]', "",
        kernel_profile_id="prof-tetap", ig_cookie_text=penuh_json)
    nama_cookie = eng.ig_cookie_names(a)
    cek("full cookie IG JSON: semua cookie tersimpan, sessionid ikut",
        a["sessionid"] == "123%3Adummy"
        and {"sessionid", "ds_user_id", "csrftoken", "mid",
             "ig_did", "datr"} <= set(nama_cookie)
        and "jahat" not in nama_cookie
        and "kedaluwarsa" not in nama_cookie
        and eng.account_state(a, SETTING) == "LENGKAP")
    kue = {c["name"]: c for c in eng.ig_cookies(a)}
    cek("full cookie format Playwright domain/sameSite/expires",
        kue["ig_did"]["domain"] == ".instagram.com"
        and kue["sessionid"]["sameSite"] == "None"
        and kue["sessionid"]["secure"] is True
        and kue["sessionid"]["expires"] == 4102444800)
    # Sesi 1 profile kosong: inject SEMUA sekali + marker tersimpan.
    ctx = FakeContext()
    ctx._cookies = []
    tambah = []
    asli_add = ctx.add_cookies
    ctx.add_cookies = lambda cs: (tambah.append(list(cs)),
                                  asli_add(cs))[1]
    bukti1 = sb._inject_cookies(ctx, a, profile_id="prof-tetap",
                                api_key="key1")
    cek("profile baru/kosong: full cookie di-inject semua sekali",
        bukti1["injected"] and len(tambah) == 1
        and {c["name"] for c in tambah[0]} >= {
            "sessionid", "csrftoken", "mid", "ig_did", "datr"}
        and bukti1["sessionid_ada"] and bukti1["ds_match"]
        and a["ig_cookie_profiles"][bukti1["marker"]["profile"]]
        == eng.ig_cookie_fingerprint(a))
    # Sesi 2+ profile tetap yang sama: cookie profile dipakai,
    # TIDAK reinject sessionid/full cookie lagi.
    bukti2 = sb._inject_cookies(ctx, a, profile_id="prof-tetap",
                                api_key="key1")
    bukti3 = sb._inject_cookies(ctx, a, profile_id="prof-tetap",
                                api_key="key1")
    cek("sesi berikutnya profile tetap: tanpa reinject",
        not bukti2["injected"] and not bukti3["injected"]
        and len(tambah) == 1 and bukti2["sessionid_ada"])
    teks = sb._bukti_login(bukti2, SETTING, "prof-tetap")
    cek("bukti tanpa reinject + tanpa nilai cookie",
        "tanpa reinject" in teks and "csrf-dummy" not in teks
        and "123%3Adummy" not in teks)
    # Cookie berubah: inject sekali lagi ke profile yang sama.
    a["ig_cookies"] = eng.parse_ig_cookies(
        penuh_json.replace("csrf-dummy", "csrf-baru"))
    bukti4 = sb._inject_cookies(ctx, a, profile_id="prof-tetap",
                                api_key="key1")
    cek("full cookie berubah: inject ulang sekali",
        bukti4["injected"] and len(tambah) == 2)
    # Profile dibuat ulang (expired/org lain): inject ke profile baru.
    ctx2 = FakeContext()
    ctx2._cookies = []
    bukti5 = sb._inject_cookies(ctx2, a, profile_id="prof-baru",
                                api_key="key1",
                                profile_recreated=True)
    cek("profile baru hasil recreate: full cookie di-inject",
        bukti5["injected"] and bukti5["sessionid_ada"])
    # Marker hasil aksi dipersist engine (profile tetap berikutnya).
    e._catat_kernel(a, {"profile_id": "prof-tetap",
                       "ig_cookie_marker": bukti2["marker"],
                       "sessions_created": 0})
    cek("marker inject tersimpan per profile",
        a["ig_cookie_profiles"][bukti2["marker"]["profile"]]
        == bukti2["marker"]["fingerprint"])
    # Status publik: jumlah/nama saja, nilai cookie tidak bocor.
    kartu = [x for x in e.public_status()["accounts"]
             if x["nama"] == "akun_full"][0]
    cek("kartu full cookie tanpa nilai secret",
        kartu["ig_full_cookie"] and kartu["ig_cookie_count"] >= 6
        and "csrftoken" in kartu["ig_cookie_names"]
        and "csrf-baru" not in str(kartu))
    # Full cookie tanpa sessionid ditolak jelas.
    try:
        e.add_account("akun_rusak", "", "",
                      ig_cookie_text='[{"name":"mid","value":"x",'
                      '"domain":".instagram.com"}]')
        cek("full cookie tanpa sessionid ditolak", False)
    except ValueError as err:
        cek("full cookie tanpa sessionid ditolak",
            "tidak ada sessionid" in str(err))
    # Dashboard: kotak full cookie dimasker + dikirim ke API.
    dash = pathlib.Path(__file__).with_name("dashboard.py").read_text()
    cek("dashboard full cookie IG dimasker + terkirim",
        'id="f_ig_cookie" type="password"' in dash
        and "ig_cookie:$" in dash
        and "tanpa reinject" in dash
        or "tidak di-reinject" in dash)
    e.stop_all()

def test_stuck_cek_tugas_blokir_akun_lain():
    # Regresi 26 Des: union blocked_tasks semua akun menghabiskan
    # daftar tugas, akun lama stuck "cek tugas lagi" >30 menit.
    e, store = buat_engine()
    store.settings.update(proxy_on=False)
    a = e.add_account("akun_lama", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    b = e.add_account("akun_lain", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "456%3Adummy")
    eng.block_task(b, 111, eng.BLOCK_UNCERTAIN_DETIK)   # sukses akun lain
    eng.block_task(b, 222, eng.BLOCK_CLAIMED_DETIK)
    eng.block_task(a, 333, eng.BLOCK_GAGAL_DETIK)       # blokir sendiri
    b["pending"] = {"task_id": 444, "action": "follow",
                    "target": "x", "time": time.time()}
    larang = e._terlarang(a)
    cek("blokir tugas akun lain tidak melarang akun ini",
        111 not in larang and 222 not in larang)
    e.running["akun_lain"] = threading.Event()
    larang = e._terlarang(a)
    cek("blokir sendiri + pending aktif akun lain tetap dilarang",
        333 in larang and 444 in larang)
    # Cek tugas kosong: slot key tidak ditahan, alasan tampil.
    a["account_id"] = 1
    store.settings.update(kernel_api_keys=["k"], proxy_on=False)
    _calls, asli_w = pasang_api(e, kandidat=[])
    stop = threading.Event()
    try:
        cek("tugas kosong return False, ikatan key tetap terpegang",
            e._satu_tugas(a, stop) is False
            and "akun_lama" in e._key_reservasi
            and "0 tugas" in e.status["akun_lama"]["info"])
    finally:
        sb.do_action = asli_w
    e.stop_all()


def test_antrean_q_basi_dan_cari_tugas_dalam():
    # Regresi 26 Des: Q 16-18 tapi follow 0. Q basi harus
    # kedaluwarsa, claimed/queue lama tidak diblokir ulang tiap
    # restart, dan fetch cari >9 halaman kalau halaman awal habis
    # oleh tugas terlarang (filter left>500 sudah dihapus 27 Des).
    now = time.time()
    a = eng.new_account("akun_q")
    a["queue"] = [1, 2, 3]
    a["queue_ts"] = {"1": now - 3 * 3600, "2": now - 60}
    eng.normalize_account(a, now)
    cek("Q review >2 jam dibuang, yang segar tetap",
        a["queue"] == [2, 3])
    eng.normalize_account(a, now + 3 * 3600)
    cek("Q legacy tanpa ts ikut kedaluwarsa, tidak hidup selamanya",
        a["queue"] == [])
    a["claimed"] = [777]
    a["queue"] = [778]
    a["queue_ts"] = {"778": now}
    eng.normalize_account(a, now)
    cek("restart tidak memperpanjang blokir claimed/queue",
        777 not in eng.blocked_ids(a, now)
        and 778 not in eng.blocked_ids(a, now))
    # Halaman 1-8 semua terlarang, halaman 9 (terakhir menurut
    # list.pages) bersih left kecil: semua halaman diambil.
    pr = eng.PrClient(dict(eng.DEFAULT_SETTINGS, jenis_tugas="follow"))
    panggilan = []
    def fake_get(akun, path, referer="/tasks"):
        panggilan.append(path)
        page = int(path.split("p=")[1].split("&")[0])
        if page < 9:
            rows = [{"id": page * 10 + i, "platform": "instagram",
                     "action": "follow", "target": f"@t{page}_{i}",
                     "left": 100, "reward": 1} for i in range(3)]
        elif page == 9:
            rows = [{"id": 9999, "platform": "instagram",
                     "action": "follow", "target": "@target_bersih",
                     "left": 3, "reward": 1}]
        else:
            rows = []
        return {"ok": True, "list": {"net": "instagram",
                "action": "", "sort": "reward", "page": page,
                "pages": 9, "per": 10, "rows": rows}}
    pr._get = fake_get
    terlarang = {page * 10 + i for page in range(1, 9)
                 for i in range(3)}
    hasil = pr.fetch_tasks({"nama": "akun_q"}, terlarang)
    cek("fetch ambil semua halaman list.pages, bersih di akhir ketemu",
        [t["row"]["id"] for t in hasil] == [9999]
        and pr.last_fetch_info["halaman"] == 9
        and len(panggilan) == 9
        and all("action=" not in p for p in panggilan))
    n = len(panggilan)
    hasil2 = pr.fetch_tasks({"nama": "akun_q"}, terlarang)
    cek("halaman tugas di-cache per akun, tidak fetch ulang",
        [t["row"]["id"] for t in hasil2] == [9999]
        and len(panggilan) == n)
    # Halaman mengulang id sama: berhenti, tidak muter 25 halaman.
    pr2 = eng.PrClient(dict(eng.DEFAULT_SETTINGS, jenis_tugas="follow"))
    hitung = {"n": 0}
    def fake_get_ulang(akun, path, referer="/tasks"):
        hitung["n"] += 1
        return {"list": {"rows": [
            {"id": 5, "target": "sama", "left": 100, "reward": 1}]}}
    pr2._get = fake_get_ulang
    cek("halaman mengulang berhenti, tugas terlarang tidak diambil",
        pr2.fetch_tasks({"nama": "x"}, {5}) == []
        and hitung["n"] == 2
        and pr2.last_fetch_info["terlarang"] == 1)



def test_stok_key_tambah_bukan_ganti():
    # Bug Egi 27 Des: stok 2 + tambah 4 harus jadi 6, bukan 4.
    import dashboard as dash
    cek("tambah key 2+4=6 urutan lama dulu",
        dash.gabung_stok_key(["k1", "k2"], "k3\nk4\nk5\nk6")
        == ["k1", "k2", "k3", "k4", "k5", "k6"])
    cek("tambah key dedupe lawan stok lama + duplikat sendiri",
        dash.gabung_stok_key(["k1", "k2"], "k2\nk3\nk3\n k1 ")
        == ["k1", "k2", "k3"])
    cek("kotak key kosong = stok lama tetap",
        dash.gabung_stok_key(["k1", "k2"], "")
        == ["k1", "k2"]
        and dash.gabung_stok_key(["k1", "k2"], "  \n ")
        == ["k1", "k2"])
    cek("ganti total menggantikan stok lama",
        dash.gabung_stok_key(["k1", "k2"], "k9\nk8",
                             ganti_total=True) == ["k9", "k8"])
    cek("ganti total + kosong = semua key dihapus",
        dash.gabung_stok_key(["k1", "k2"], "", ganti_total=True)
        == [])
    # apply_setting end-to-end (ENGINE dashboard, data temp).
    dash.ENGINE.store.settings["kernel_api_keys"] = ["k1", "k2"]
    dash.ENGINE.store.settings["kernel_api_key"] = "k1"
    pesan = dash.apply_setting(
        {"kernel_api_key": "k3\nk4\nk5\nk6"})
    cek("simpan setting tambah 4 ke stok 2 jadi 6",
        dash.ENGINE.store.settings["kernel_api_keys"]
        == ["k1", "k2", "k3", "k4", "k5", "k6"]
        and "Stok API key Kernel: 6" in pesan)
    dash.apply_setting({"kernel_api_key": ""})
    cek("simpan setting kotak kosong stok tetap 6",
        len(dash.ENGINE.store.settings["kernel_api_keys"]) == 6)
    dash.apply_setting({"kernel_api_key": "kx",
                        "kernel_key_ganti_total": True})
    cek("simpan setting ganti total stok jadi isi kotak",
        dash.ENGINE.store.settings["kernel_api_keys"] == ["kx"]
        and dash.ENGINE.store.settings["kernel_api_key"] == "kx")
    dash_text = pathlib.Path(__file__).with_name(
        "dashboard.py").read_text()
    cek("UI label tambah key + checkbox ganti total",
        "TAMBAH API KEY KERNEL BARU" in dash_text
        and "key lama tetap tersimpan" in dash_text
        and "Ganti total stok key (hapus key lama)" in dash_text
        and "kernel_key_ganti_total" in dash_text)


def test_slot_key_tidak_bocor_dan_semaphore_tetap():
    # 27 Des: 14 akun jalan, 4 key, paralel 5, log "key penuh".
    e, store = buat_engine()
    store.settings["paralel"] = 2
    e.refresh_semaphore()
    sem = e.semaphore
    cek("refresh semaphore tidak ganti objek",
        e.refresh_semaphore() is None and e.semaphore is sem)
    cek("paralel 2: dua slot terambil",
        sem.acquire(timeout=1) and sem.acquire(timeout=1))
    e.refresh_semaphore()   # simpan Setting lagi, batas sama
    cek("simpan Setting berulang tidak melipatgandakan paralel",
        sem.acquire(timeout=0.2) is False)
    store.settings["paralel"] = 3
    e.refresh_semaphore()
    cek("naikkan paralel di Setting membuka slot baru",
        sem.acquire(timeout=1) is True)
    sem.release(); sem.release(); sem.release()
    # Reservasi slot key dilepas di jalur pulang True juga
    # (proxy gagal/backoff/cooldown/parkir), bukan cuma False.
    a = e.add_account("akun_bocor", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    key = e.acquire_key_akun("akun_bocor")
    cek("reservasi slot key terambil", bool(key)
        and sum(e.key_load.values()) == 1)
    e._satu_tugas_isi = lambda akun, stop: True
    cek("jalur True tetap pulang True",
        e._satu_tugas(a, threading.Event()) is True)
    cek("reservasi slot tetap 1 untuk session standby (tidak bocor naik)",
        e._key_reservasi.get("akun_bocor") == key
        and sum(e.key_load.values()) == 1
        and e.acquire_key_akun("akun_bocor") == key
        and sum(e.key_load.values()) == 1)


def test_tanpa_filter_left_sisa_target_reset_riwayat():
    # Permintaan Egi 27 Des 14:09: (1) filter left>500 dihapus,
    # (2) sisa target akun baru mulai tidak reset 0,
    # (3) log Riwayat bisa di-reset.
    # (1) left kecil/0/tidak ada tetap diambil; non-IG/comment/
    # share/view/subscribe tetap skip; terlarang tetap skip.
    pr = eng.PrClient(dict(eng.DEFAULT_SETTINGS, jenis_tugas="semua"))
    rows_semua = [
        {"id": 1, "platform": "instagram", "action": "follow",
         "target": "@left_kecil", "left": 3, "reward": 1},
        {"id": 2, "platform": "instagram", "action": "follow",
         "target": "@left_nol", "left": 0, "reward": 1},
        {"id": 3, "platform": "instagram", "action": "follow",
         "target": "@left_tidak_ada", "reward": 1},
        {"id": 4, "platform": "instagram", "target": "komentar",
         "left": 999, "action": "comment", "reward": 1},
        {"id": 5, "target": "bukan_ig", "left": 999,
         "platform": "tiktok", "action": "follow", "reward": 1},
        {"id": 6, "platform": "instagram", "action": "follow",
         "target": "@terlarang", "left": 999, "reward": 1},
        {"id": 7, "platform": "instagram", "target": "subscribe_x",
         "left": 999, "type": "subscribe", "reward": 1},
        {"id": 8, "platform": "instagram", "action": "like",
         "target": "https://www.instagram.com/p/ABC/",
         "left": 1, "reward": 1},
    ]
    jalur = []
    def fake_get_semua(akun, path, referer="/tasks"):
        jalur.append(path)
        return {"ok": True, "list": {"net": "instagram",
                "action": "", "sort": "reward", "page": 1,
                "pages": 1, "per": 10, "rows": rows_semua}}
    pr._get = fake_get_semua
    hasil = pr.fetch_tasks({"nama": "akun_baru"}, {6})
    cek("left kecil/0/tidak ada tetap diambil, non-IG/comment/"
        "subscribe/terlarang tetap skip",
        [t["row"]["id"] for t in hasil] == [1, 2, 3, 8]
        and jalur == ["/api/cabinet/tasks/list?sort=reward&p=1"
                      "&net=instagram"])
    cek("tidak ada lagi hitungan left_kecil di info fetch",
        "left_kecil" not in pr.last_fetch_info)
    # (2) sisa target = cap 24 jam - tugas 24 jam.
    cek("akun baru mulai sisa target = cap penuh, bukan 0",
        eng.sisa_target(500, 0) == 500
        and eng.sisa_target(240, 0) == 240)
    cek("sisa target cap - tugas 24 jam",
        eng.sisa_target(500, 12) == 488
        and eng.sisa_target(500, 500) == 0
        and eng.sisa_target(500, 999) == 0)
    cek("cap 0 = tanpa cap (sisa None/tampil tak hingga)",
        eng.sisa_target(0, 5) is None
        and eng.sisa_target(None, 0) == 240)
    e, store = buat_engine()
    store.settings["max_hari"] = 500
    a = e.add_account("akun_baru_mulai",
                      '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    kartu = e.public_status()["accounts"][0]
    cek("kartu akun baru: hari_ini 0, sisa_target cap penuh 500",
        kartu["hari_ini"] == 0 and kartu["sisa_target"] == 500)
    a["history"] = [time.time() - 60] * 12
    kartu = e.public_status()["accounts"][0]
    cek("kartu sesudah 12 tugas: sisa_target 488",
        kartu["hari_ini"] == 12 and kartu["sisa_target"] == 488)
    # (3) reset riwayat: events saja yang hilang.
    a["balance"] = 1.2345
    store.wd_log = [{"time": 1, "amount": 0.11, "akun": "x"}]
    store.log("baris riwayat satu", "sukses", "akun_baru_mulai")
    store.log("baris riwayat dua", "error", "akun_baru_mulai")
    store.save()
    n_event = len(store.events)
    pesan = e.reset_riwayat()
    cek("reset riwayat mengosongkan events + pesan jumlah",
        store.events == [] and f"{n_event} baris" in pesan)
    cek("reset riwayat tidak menghapus akun/saldo/setting/WD log",
        len(store.accounts) == 1
        and store.accounts[0]["balance"] == 1.2345
        and store.settings["max_hari"] == 500
        and len(store.wd_log) == 1)
    st2 = eng.Store(store.dir)
    cek("reset riwayat persisten sesudah reload, WD log tetap",
        st2.events == [] and len(st2.wd_log) == 1
        and len(st2.accounts) == 1)
    # UI: tombol + konfirmasi + aksi terdaftar, label lama hilang.
    dash_src = pathlib.Path(__file__).with_name(
        "dashboard.py").read_text()
    eng_src = pathlib.Path(__file__).with_name(
        "engine.py").read_text()
    cek("tombol RESET RIWAYAT + konfirmasi + aksi di dashboard",
        "RESET RIWAYAT" in dash_src
        and "confirm('Reset semua log Riwayat?" in dash_src
        and '"reset_riwayat": ENGINE.reset_riwayat' in dash_src)
    cek("label tidak ada tugas >500 sudah hilang",
        "tidak ada tugas tersisa >500" not in eng_src
        and "left<=500" not in eng_src)
    e.stop_all()


def test_fetch_tugas_kosong_tidak_menular_antar_akun():
    # Bug Egi 27 Des 14:46: manual pr.social 53 tugas Follow IG,
    # panel "cek 1 halaman, 0 hasil". Halaman kosong/error satu
    # akun dulu di-cache 45 dtk buat SEMUA akun.
    pr = eng.PrClient(dict(eng.DEFAULT_SETTINGS, jenis_tugas="follow"))
    panggilan = []
    def fake_get(akun, path, referer="/tasks"):
        panggilan.append((akun["nama"], path))
        page = int(path.split("p=")[1].split("&")[0])
        if akun["nama"] == "akun_kosong":
            return {"ok": True, "list": {"net": "instagram",
                    "action": "", "sort": "reward", "total": 0,
                    "shown": 0, "types": {}, "page": 1, "pages": 1,
                    "per": 10, "rows": []}}
        # Fixture shape capture 27 Des 15:01 (tanpa token):
        # Follow IG bayaran tertinggi, target @username.
        rows = {
            1: [
                {"id": 101, "platform": "instagram",
                 "action": "follow", "label": "Follow on Instagram",
                 "target": "@prsocial.app", "reward": 0.0043,
                 "left": 387274, "level": None},
                {"id": 102, "platform": "instagram",
                 "action": "follow", "label": "Follow on Instagram",
                 "target": "@aistudione", "reward": 0.0024,
                 "left": 53736, "level": None},
            ],
            2: [
                {"id": 103, "platform": "instagram",
                 "action": "follow", "label": "Follow on Instagram",
                 "target": "@lovelyskyee__", "reward": 0.0021,
                 "left": 7656, "level": None},
                {"id": 104, "platform": "tiktok",
                 "action": "follow", "target": "@bukan_ig",
                 "reward": 0.0099, "left": 100, "level": None},
                {"id": 105, "platform": "instagram",
                 "action": "comment", "target": "@komentar",
                 "reward": 0.0098, "left": 100, "level": None},
            ],
        }[page]
        return {"ok": True, "list": {"net": "instagram",
                "action": "", "sort": "reward", "total": 3,
                "shown": 3, "types": {"follow": 3}, "page": page,
                "pages": 2, "per": 10, "rows": rows}}
    pr._get = fake_get
    cek("akun kosong memang 0 tugas",
        pr.fetch_tasks({"nama": "akun_kosong"}, set()) == [])
    hasil = pr.fetch_tasks({"nama": "tentangdina_f"}, set())
    cek("kosong akun lain tidak menular: semua halaman ketemu",
        [t["row"]["id"] for t in hasil] == [101, 102, 103]
        and eng.follow_target(hasil[0]["row"]) == "prsocial.app"
        and eng.follow_target(hasil[1]["row"]) == "aistudione"
        and eng.follow_target(hasil[2]["row"]) == "lovelyskyee__"
        and pr.last_fetch_info["halaman"] == 2
        and pr.last_fetch_info["pages"] == 2)
    cek("fetch tanpa action= di query",
        all("action=" not in path for _n, path in panggilan))
    n = len(panggilan)
    cek("cache halaman per akun: akun sama tanpa fetch ulang",
        pr.fetch_tasks({"nama": "tentangdina_f"}, set()) != []
        and len(panggilan) == n)
    cek("akun lain fetch daftarnya sendiri (tidak pakai cache akun ini)",
        pr.fetch_tasks({"nama": "akun_lain"}, set()) != []
        and len(panggilan) > n)
    # Response error: isi error ASLI tampil (bukan cuma nama
    # kunci), tidak jadi "tidak ada tugas", tidak di-cache.
    pr2 = eng.PrClient(dict(eng.DEFAULT_SETTINGS,
                            jenis_tugas="follow"))
    urutan = [{"error": "invalid action parameter"},
              {"data": {"rows": [{"id": 201, "platform": "instagram",
                                  "action": "follow",
                                  "target": "@x_ig",
                                  "reward": 1}]}}]
    pr2._get = lambda akun, path, referer="/tasks": urutan.pop(0)
    try:
        pr2.fetch_tasks({"nama": "a"}, set())
        cek("response error raise isi aslinya, bukan kosong", False)
    except Exception as e:
        cek("response error raise isi aslinya, bukan kosong",
            "invalid action parameter" in str(e)
            and "kunci response" not in str(e))
    cek("shape data.rows diterima sesudah error (tidak ke-cache)",
        [t["row"]["id"] for t in
         pr2.fetch_tasks({"nama": "a"}, set())] == [201])
    try:
        eng.PrClient._parse_task_rows(
            {"ok": False, "error": "token expired", "code": "AUTH"})
        cek("ok=false tampilkan field error duluan", False)
    except Exception as e:
        cek("ok=false tampilkan field error duluan",
            "token expired" in str(e))
    for shape in ({"rows": [{"id": 1}]}, {"tasks": [{"id": 1}]},
                  {"list": [{"id": 1}]}, {"data": [{"id": 1}]}):
        cek(f"shape {list(shape)} diterima",
            eng.PrClient._parse_task_rows(shape)[0]["id"] == 1)
    try:
        eng.PrClient._parse_task_rows({"ok": True, "foo": 1})
        cek("shape asing raise jelas", False)
    except Exception as e:
        cek("shape asing raise jelas", "rows tidak ketemu" in str(e))


def test_fetch_tugas_capture_semua_halaman():
    # Capture Egi 27 Des 15:01 (token TIDAK dipakai/disimpan):
    # GET tasks/list?sort=reward&p=1&net=instagram tanpa action=
    # -> ok:true, list total=37 shown=37 types follow=37,
    # pages=4 per=10, rows platform/action/target @username.
    pr = eng.PrClient(dict(eng.DEFAULT_SETTINGS, jenis_tugas="semua"))
    jalur = []
    def fake_get(akun, path, referer="/tasks"):
        jalur.append(path)
        page = int(path.split("p=")[1].split("&")[0])
        awal = (page - 1) * 10
        n = 7 if page == 4 else 10
        rows = [{"id": 4758457 + awal + i, "platform": "instagram",
                 "action": "follow", "label": "Follow on Instagram",
                 "target": f"@target_{awal + i}",
                 "reward": 0.0043 - (awal + i) * 0.0001,
                 "left": 387274 - awal - i, "level": None}
                for i in range(n)]
        return {"ok": True, "state": "ok",
                "list": {"net": "instagram", "action": "",
                         "sort": "reward", "total": 37, "shown": 37,
                         "types": {"follow": 37}, "hp": 0,
                         "page": page, "pages": 4, "per": 10,
                         "rows": rows}}
    pr._get = fake_get
    hasil = pr.fetch_tasks({"nama": "akun_capture"}, set())
    cek("capture: 37 tugas dari 4 halaman semua diambil",
        len(hasil) == 37
        and hasil[0]["row"]["id"] == 4758457
        and eng.follow_target(hasil[0]["row"]) == "target_0"
        and pr.last_fetch_info["halaman"] == 4
        and pr.last_fetch_info["pages"] == 4
        and pr.last_fetch_info["total"] == 37
        and pr.last_fetch_info["baris_mentah"] == 37)
    cek("capture: query persis tanpa action, p=1..4",
        jalur == [f"/api/cabinet/tasks/list?sort=reward&p={p}"
                  "&net=instagram" for p in range(1, 5)])
    cek("capture: cache per akun, akun sama tanpa fetch ulang",
        len(pr.fetch_tasks({"nama": "akun_capture"}, set())) == 37
        and len(jalur) == 4)
    cek("capture: akun lain fetch sendiri",
        len(pr.fetch_tasks({"nama": "akun_lain"}, set())) == 37
        and len(jalur) == 8)
    # list.pages raksasa dibatasi maks 10 halaman.
    pr2 = eng.PrClient(dict(eng.DEFAULT_SETTINGS,
                            jenis_tugas="follow"))
    hitung = {"n": 0}
    def fake_get_banyak(akun, path, referer="/tasks"):
        hitung["n"] += 1
        page = int(path.split("p=")[1].split("&")[0])
        return {"ok": True, "list": {"net": "instagram",
                "action": "", "sort": "reward", "total": 990,
                "shown": 990, "types": {"follow": 990},
                "page": page, "pages": 99, "per": 10,
                "rows": [{"id": page, "platform": "instagram",
                          "action": "follow",
                          "target": f"@t{page}", "reward": 1,
                          "left": 10, "level": None}]}}
    pr2._get = fake_get_banyak
    hasil2 = pr2.fetch_tasks({"nama": "akun_banyak"}, set())
    cek("list.pages dibatasi maks 10 halaman",
        hitung["n"] == 10 and len(hasil2) == 10
        and pr2.last_fetch_info["pages"] == 99)

def test_api_pr_dan_anti_rebutan():
    # Klasifikasi respons API pr.social (bot sendiri): start
    # error ditolak, api-check found/approved/done/ok sukses,
    # queued/pending_review/wait terkirim ditinjau.
    cek("respons start error dikenali, sukses kosong",
        eng.pr_response_error({"ok": True}) == ""
        and eng.pr_response_error({"error": "slots_taken"})
        == "slots_taken"
        and eng.pr_response_error({"ok": False, "code": "x"}) == "x"
        and eng.pr_response_error("bukan objek") != "")
    cek("api-check found/approved/done/ok = sukses",
        all(eng.pr_check_status(r)[0] == "ok" for r in (
            {"found": True}, {"status": "approved"},
            {"status": "done"}, {"status": "ok"})))
    cek("api-check queued/pending_review/wait = ditinjau",
        all(eng.pr_check_status(r)[0] == "ditinjau" for r in (
            {"code": "queued"}, {"status": "pending_review"},
            {"status": "queued"}, {"wait": 30},
            {"wait_min": 5})))
    cek("api-check belum terdeteksi = tunggu, error = gagal",
        eng.pr_check_status({"found": False})[0] == "tunggu"
        and eng.pr_check_status({"error": "task closed"})[0]
        == "gagal")
    # Jalur web pr.social sudah dihapus, engine tidak memanggilnya.
    sumber_engine = pathlib.Path(eng.__file__).read_text()
    cek("jalur web pr.social tidak dipakai lagi",
        not hasattr(sb, "do_pr_task_web")
        and not hasattr(sb, "_pr_web_pakai")
        and "do_pr_task_web" not in sumber_engine
        and "_pr_web_pakai" not in sumber_engine)
    # 32 tugas riwayat akun LAIN tidak memblokir akun ini;
    # inflight akun lain tetap tidak direbut; full global lama
    # tidak memblokir; pending akun tidak jalan/basi tidak blokir.
    e, store = buat_engine()
    a = e.add_account("charlotte", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    b = e.add_account("akun_lain2", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "456%3Adummy")
    for i in range(32):
        eng.block_task(b, 1000 + i, eng.BLOCK_UNCERTAIN_DETIK)
        e.full_until[str(1000 + i)] = time.time() + 600
    b["pending"] = {"task_id": 2000, "action": "follow",
                    "target": "x", "time": time.time() - 9999}
    larang = e._terlarang(a)
    cek("32 tugas riwayat akun lain + full lama tidak memblokir",
        all((1000 + i) not in larang for i in range(32))
        and 2000 not in larang)
    e.inflight[3000] = "akun_lain2"
    e.running["akun_lain2"] = threading.Event()
    b["pending"] = {"task_id": 2001, "action": "follow",
                    "target": "y", "time": time.time()}
    larang = e._terlarang(a)
    cek("inflight + pending aktif akun lain tetap tidak direbut",
        3000 in larang and 2001 in larang)
    e.stop_all()
    # Alur API penuh: fetch -> start -> follow IG Kernel ->
    # api-check queued = sukses terkirim ditinjau.
    e, store = buat_engine()
    store.settings.update(kernel_api_keys=["k"], proxy_on=False)
    a = e.add_account("akun_api", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    calls, asli_action = pasang_api(
        e, kandidat=[tugas_api(9001, "bagus")],
        check_resp={"code": "queued"})
    try:
        cek("API follow + api-check queued = sukses ditinjau",
            e._satu_tugas(a, threading.Event()) is True
            and calls["fetch"] == ["akun_api"]
            and calls["post"] == ["/api/tasks/9001/start",
                                  "/api/tasks/9001/api-check"]
            and calls["ig"] == [("follow", "bagus")]
            and a["pending"] is None and a["queue"] == [9001]
            and len(a["history"]) == 1
            and any("api-check terkirim ditinjau" in ev["text"]
                    for ev in store.events))
    finally:
        sb.do_action = asli_action
    e.stop_all()
    # Start gagal: IG TIDAK diklik, tidak ada api-check.
    e, store = buat_engine()
    store.settings.update(kernel_api_keys=["k"], proxy_on=False)
    a = e.add_account("akun_api2", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    calls, asli_action = pasang_api(
        e, kandidat=[tugas_api(9002, "penuh")],
        start_resp={"error": "slots_taken"})
    try:
        cek("start API gagal: IG tidak diklik, return False",
            e._satu_tugas(a, threading.Event()) is False
            and calls["post"] == ["/api/tasks/9002/start"]
            and calls["ig"] == []
            and a["pending"] is None and a["history"] == []
            and 9002 in eng.blocked_ids(a))
    finally:
        sb.do_action = asli_action
    e.stop_all()
    # Like lewat Kernel: target URL postingan, api-check
    # pending_review = sukses terkirim.
    e, store = buat_engine()
    store.settings.update(kernel_api_keys=["k"], proxy_on=False)
    a = e.add_account("akun_api3", '[{"name":"token","value":"t"},'
                      '{"name":"kd","value":"k"}]', "123%3Adummy")
    url_like = "https://www.instagram.com/p/ABC123xyz/"
    calls, asli_action = pasang_api(
        e, kandidat=[tugas_api(9003, url_like, action="like")],
        check_resp={"status": "pending_review"})
    try:
        cek("API like Kernel + pending_review = sukses terkirim",
            e._satu_tugas(a, threading.Event()) is True
            and calls["ig"] == [("like", url_like)]
            and calls["post"] == ["/api/tasks/9003/start",
                                  "/api/tasks/9003/api-check"]
            and a["queue"] == [9003] and a["pending"] is None)
    finally:
        sb.do_action = asli_action
    e.stop_all()


def test_ikatan_key_dan_profile_saat_tambah():
    e, store = buat_engine()
    store.settings["kernel_api_key"] = ""
    store.settings["kernel_api_keys"] = ["k1", "k2"]
    dibuat = []
    asli = sb.ensure_profile
    sb.ensure_profile = lambda k, a: dibuat.append((k, a["nama"])) or "prof"
    try:
        for i in range(11):
            try:
                e.add_account(f"ikat{i}", '[{"name":"token","value":"t"},'
                              '{"name":"kd","value":"k"}]', "123%3Adummy",
                              wajib_kernel=True, ensure_kernel=True)
            except ValueError as err:
                cek("akun ke-11 ditolak: semua key penuh 5, minta key baru",
                    i == 10 and "tambah API key baru" in str(err))
    finally:
        sb.ensure_profile = asli
    from collections import Counter
    hitung = Counter(a["kernel_key_id"] for a in store.accounts)
    cek("tambah akun langsung profile Kernel + ikatan maks 5/key",
        len(store.accounts) == 10 and len(dibuat) == 10
        and sorted(hitung.values()) == [5, 5]
        and all(a["kernel_profile_ready"] for a in store.accounts))
    cek("tanpa unfollow di engine/browser/dashboard",
        "unfollow" not in pathlib.Path(__file__).with_name(
            "dashboard.py").read_text().lower()
        and not hasattr(eng, "pilih_unfollow")
        and not hasattr(sb, "_klik_unfollow"))


def test_session_mati_baru_buat_ulang_dan_retrieve():
    sb.release_all_pooled()
    buat = {"n": 0}
    lepas = []
    btn = FakeBtn("Follow")
    btn_ing = FakeBtn("Following", visible=False)
    btn.on_click = lambda: (setattr(btn, "visible", False),
                            setattr(btn_ing, "visible", True))
    class PageR(FakeIGPage):
        def goto(self, url, **kw):
            self.url = url
    page = PageR("profil target", tombol=[btn, btn_ing])

    class Ctx(FakeContext):
        pages = [page]

    class Browser:
        contexts = [Ctx()]
        def close(self):
            pass

    def create(k, a, s):
        buat["n"] += 1
        return {"id": f"sess-baru-{buat['n']}", "websocketUrl": "ws://x",
                "profileId": "prof", "_created": True}

    def retrieve(k, sid, a=None):
        return {"id": sid, "websocketUrl": "ws://x",
                "profileId": "prof", "_created": False}

    deps = {"create_session": create, "retrieve_session": retrieve,
            "release_session": lambda k, sid: lepas.append(sid) or 0,
            "connect": lambda s: Browser(), "sleep": lambda x: None}
    akun = dict(AKUN, nama="akun_retrieve",
                kernel_session_id="sess-standby-lama")
    h = sb.do_action("k", akun, dict(SETTING, retry_tugas=0),
                     "follow", "target_x", _deps=deps)
    cek("restart panel: reconnect session standby lama, tidak bikin baru",
        h["status"] == "ok" and buat["n"] == 0
        and h["sessions_created"] == 0 and h["session_reused"]
        and sb.pooled_info("akun_retrieve")["session_id"]
        == "sess-standby-lama")
    # Session terbukti mati saat reconnect -> satu pengganti.
    asli_connect = sb._connect_entry
    hit = {"n": 0}
    def connect_mati(entry, session, account, d, settings=None):
        hit["n"] += 1
        if hit["n"] == 1:
            raise Exception("Target page, context or browser has been closed")
        return asli_connect(entry, session, account, d, settings)
    sb._connect_entry = connect_mati
    try:
        btn.visible = True; btn_ing.visible = False
        h2 = sb.do_action("k", akun, dict(SETTING, retry_tugas=0),
                          "follow", "target_y", _deps=deps)
    finally:
        sb._connect_entry = asli_connect
    cek("session mati terbukti: hapus lama, buat satu pengganti",
        h2["status"] == "ok" and buat["n"] == 1
        and lepas == ["sess-standby-lama"]
        and h2["sessions_created"] == 1)
    sb.release_pooled("akun_retrieve", paksa=True)

if __name__ == "__main__":
    test_retry_sebelum_klik()
    test_timeout_habis()
    test_tidak_retry_klik_uncertain()
    test_release_selalu()
    test_klasifikasi()
    test_cap_gap()
    test_parkir()
    test_pending_uncertain_tidak_diklik_ulang()
    test_store_atomik()
    test_wd_amount()
    test_saldo_dan_auto_wd()
    test_payload_profile_proxy()
    test_clean_settings()
    test_retry_dari_setting()
    test_pr_client_setting()
    test_kuota()
    test_istirahat_dan_earn()
    test_batas_log_dan_mode_satu()
    test_batal_macet_dan_reset_setting()
    test_public_status_kartu()
    test_adaptasi_50_akun()
    test_tombol_follow_like_private_blank()
    test_filter_tugas_follow_like_saja()
    test_pending_penuh_cap_lanjut()
    test_log_profile_backoff_gone_bukti()
    test_fix_egi_proxy_dan_pacing()
    test_pacing_pr_anti_too_many()
    test_stagger_countdown_wake()
    test_splash_proxy_lambat_retry_ip_baru()
    test_sisa_istirahat_proxy_lama_bangun()
    test_session_reuse_idle_dan_suspend_stop_total()
    test_login_stop_logout_stop_total()
    test_key_tetap_tidak_rotate()
    test_playwright_satu_thread_force_release()
    test_full_cookie_ig_profile_tetap_tanpa_reinject()
    test_stuck_cek_tugas_blokir_akun_lain()
    test_antrean_q_basi_dan_cari_tugas_dalam()
    test_stok_key_tambah_bukan_ganti()
    test_ikatan_key_dan_profile_saat_tambah()
    test_session_mati_baru_buat_ulang_dan_retrieve()
    test_slot_key_tidak_bocor_dan_semaphore_tetap()
    test_tanpa_filter_left_sisa_target_reset_riwayat()
    test_fetch_tugas_kosong_tidak_menular_antar_akun()
    test_fetch_tugas_capture_semua_halaman()
    test_api_pr_dan_anti_rebutan()
    print(f"\n{LULUS} test lulus, 0 gagal.")
