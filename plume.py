"""Plume IA - correcteur / reformulateur en temps reel pour tout Windows.
Fenetre principale (pywebview) + icone de notification + correction en direct (live.py)."""
import ctypes
import ctypes.wintypes as wt
import glob
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

import live

VERSION = "4.0.0"
REPO = "bsk-jpg/plume-ia"
APP = "Plume IA"
LOCAL = os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))
CFG_DIR = os.path.join(os.environ.get("APPDATA", LOCAL), "PlumeIA")
CFG_PATH = os.path.join(CFG_DIR, "config.json")
MOTEURS = os.path.join(LOCAL, "PlumeIA", "moteurs")
NOWIN = 0x08000000

DEFAULT_CFG = {
    "provider": "local",          # local | groq | gemini  (correction intelligente du sens)
    "api_key": "",
    "ollama_model": "qwen2.5:3b",
    "live": True,
    "live_delay": 0.7,
    "langue": "fr",
    "mots_ignores": [],
    "apps_exclues": ["keepass.exe", "1password.exe", "bitwarden.exe", "windowsterminal.exe", "cmd.exe", "powershell.exe"],
    "hotkey_correct": "ctrl+alt+K",
    "hotkey_rephrase": "ctrl+alt+J",
    "hotkey_toggle": "ctrl+alt+L",
    "hotkey_settings": "ctrl+alt+P",
    "hotkey_undo": "ctrl+alt+Z",
    "ai_delay": 1.2,
    "ton": ("Professionnel mais direct et chaleureux, phrases courtes, vouvoiement avec les clients, "
            "tutoiement si le texte d'origine tutoie. Pas de formules pompeuses."),
    "exemples": "",
    "autostart": True,
    "check_updates": True,
    "cfg_version": 3,
}


def load_cfg():
    cfg = dict(DEFAULT_CFG)
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    if cfg.get("cfg_version", 0) < 3:
        cfg.update(provider="local", live=True, live_delay=0.7, cfg_version=3)
    return cfg


def save_cfg(cfg):
    os.makedirs(CFG_DIR, exist_ok=True)
    with open(CFG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

# ------------------------------------------------------------------ moteurs locaux


def install_lt():
    import zipfile
    os.makedirs(MOTEURS, exist_ok=True)
    for name, url in (("jre", "https://api.adoptium.net/v3/binary/latest/21/ga/windows/x64/jre/hotspot/normal/eclipse"),
                      ("lt", "https://languagetool.org/download/LanguageTool-stable.zip")):
        z = os.path.join(MOTEURS, name + ".zip")
        req = urllib.request.Request(url, headers={"User-Agent": "PlumeIA"})
        with urllib.request.urlopen(req, timeout=900) as r, open(z, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        with zipfile.ZipFile(z) as zf:
            zf.extractall(os.path.join(MOTEURS, name))
        os.remove(z)


def _up(url):
    try:
        urllib.request.urlopen(url, timeout=1)
        return True
    except Exception:
        return False


STATE = {"lt": "demarrage", "ia": "demarrage", "lt_ms": None}


def start_local_engines():
    try:
        if not _up("http://127.0.0.1:8081/v2/languages"):
            if not glob.glob(os.path.join(MOTEURS, "lt", "*", "languagetool-server.jar")):
                STATE["lt"] = "telechargement (300 Mo, une seule fois)"
                install_lt()
            java = (glob.glob(os.path.join(MOTEURS, "jre", "*", "bin", "javaw.exe")) or [None])[0]
            jar = (glob.glob(os.path.join(MOTEURS, "lt", "*", "languagetool-server.jar")) or [None])[0]
            props = os.path.join(MOTEURS, "lt.properties")
            with open(props, "w") as f:  # cache des pipelines : 1,5 s -> 0,06 s par verification
                f.write("pipelineCaching=true\nmaxPipelinePoolSize=20\npipelineExpireTimeInSeconds=36000\ncacheSize=1000\n")
            subprocess.Popen([java, "-Xmx1g", "-cp", jar, "org.languagetool.server.HTTPServer", "--port", "8081",
                              "--config", props], cwd=os.path.dirname(jar), creationflags=NOWIN)
            for _ in range(120):
                if _up("http://127.0.0.1:8081/v2/languages"):
                    break
                time.sleep(1)
        STATE["lt"] = "prechauffage"
        for _ in range(3):
            try:
                live.lt_check("Je vous envoie les document.", "fr", timeout=90)
                break
            except Exception:
                time.sleep(2)
        t = time.time()
        live.lt_check("tu a bien vus.", "fr")
        STATE["lt_ms"] = int((time.time() - t) * 1000)
        STATE["lt"] = "pret"
    except Exception as e:
        STATE["lt"] = "erreur : " + str(e)[:80]
    # Ollama (reformulation)
    try:
        if not _up("http://127.0.0.1:11434/api/tags"):
            exe = os.path.join(LOCAL, "Programs", "Ollama", "ollama.exe")
            if os.path.exists(exe):
                subprocess.Popen([exe, "serve"], creationflags=NOWIN)
                time.sleep(3)
        STATE["ia"] = "chargement"
        _post("http://127.0.0.1:11434/api/generate", {},
              {"model": load_cfg()["ollama_model"], "prompt": "ok", "stream": False, "keep_alive": "2h",
               "options": {"num_predict": 1}}, timeout=180)
        STATE["ia"] = "pret"
    except Exception:
        STATE["ia"] = "indisponible"

# ------------------------------------------------------------------ IA


def _post(url, headers, body, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "User-Agent": "PlumeIA/" + VERSION, **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Erreur {e.code} : {e.read().decode('utf-8', 'replace')[:200]}")


def rephrase_prompt(cfg):
    p = ("Tu reecris le texte de l'utilisateur. Reponds UNIQUEMENT avec le texte reecrit, sans guillemets ni commentaire. "
         "Garde la meme langue, le meme sens exact, a peu pres la meme longueur, les noms propres et chiffres. "
         "Corrige toutes les fautes. Ton a respecter : " + cfg.get("ton", ""))
    if cfg.get("exemples", "").strip():
        p += "\nExemples de messages de l'utilisateur (imite ce style) :\n" + cfg["exemples"].strip()
    return p


CORRECT_SYS = (
    "Tu es un correcteur integre au clavier. On te donne le texte que l'utilisateur est en train de taper et "
    "l'application ou il ecrit. Corrige TOUTES les fautes en comprenant le sens global : orthographe, accords, "
    "conjugaison, homophones (met/mais, et/est, a/a, ou/ou, ce/se, ces/ses, sa/ca, on/ont, son/sont, quel/qu'elle), "
    "ponctuation, majuscules, abreviations SMS (tjr->toujours, pk->pourquoi, stp->s'il te plait, qd->quand). "
    "NE reformule PAS, NE change PAS les mots justes, le style, le registre ni l'ordre. "
    "Le texte peut etre coupe au milieu d'une phrase : ne termine pas la phrase, n'ajoute rien a la fin. "
    "Garde exactement les retours a la ligne et la langue (francais ou anglais). "
    "Reponds UNIQUEMENT avec le texte corrige, sans guillemets ni commentaire.")


def ai_correct(text, app, title, cfg):
    """Correction du sens par une IA rapide (Groq / Gemini). Repli : correcteur local."""
    user = f"Application : {app} - {title[:80]}\nTexte :\n{text}"
    prov, key = cfg.get("provider"), cfg.get("api_key", "").strip()
    if prov == "groq" and key:
        d = _post("https://api.groq.com/openai/v1/chat/completions", {"Authorization": "Bearer " + key},
                  {"model": cfg.get("groq_model", "llama-3.3-70b-versatile"), "temperature": 0,
                   "messages": [{"role": "system", "content": CORRECT_SYS}, {"role": "user", "content": user}]},
                  timeout=8)
        out = d["choices"][0]["message"]["content"]
    elif prov == "gemini" and key:
        d = _post("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-lite:generateContent",
                  {"x-goog-api-key": key},
                  {"system_instruction": {"parts": [{"text": CORRECT_SYS}]},
                   "contents": [{"role": "user", "parts": [{"text": user}]}],
                   "generationConfig": {"temperature": 0}}, timeout=8)
        out = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"])
    else:
        return correct(text, cfg)
    out = out.strip().strip('"«»')
    if not out or len(out) > len(text) * 1.6 + 20:  # garde-fou : l'IA a invente
        return correct(text, cfg)
    return out + text[len(text.rstrip()):]


def correct(text, cfg):
    return live.lt_correct(text, cfg.get("langue", "fr"), {w.lower() for w in cfg.get("mots_ignores", [])})


def rephrase(text, cfg):
    system = rephrase_prompt(cfg)
    if cfg.get("provider") == "groq" and cfg.get("api_key"):
        d = _post("https://api.groq.com/openai/v1/chat/completions", {"Authorization": "Bearer " + cfg["api_key"]},
                  {"model": cfg.get("groq_model", "llama-3.3-70b-versatile"), "temperature": 0.5,
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}]})
        out = d["choices"][0]["message"]["content"]
    elif cfg.get("provider") == "gemini" and cfg.get("api_key"):
        d = _post("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-lite:generateContent",
                  {"x-goog-api-key": cfg["api_key"]},
                  {"system_instruction": {"parts": [{"text": system}]},
                   "contents": [{"role": "user", "parts": [{"text": text}]}],
                   "generationConfig": {"temperature": 0.5}})
        out = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"])
    else:
        d = _post("http://127.0.0.1:11434/api/chat", {},
                  {"model": cfg.get("ollama_model", "qwen2.5:3b"), "stream": False, "keep_alive": "2h",
                   "options": {"temperature": 0.4},
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}]}, timeout=120)
        out = d["message"]["content"]
    out = out.strip().strip('"«» ')
    try:
        out = correct(out, cfg)
    except Exception:
        pass
    return out + text[len(text.rstrip()):]

# ------------------------------------------------------------------ Windows : presse-papiers / clavier
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.GetClipboardData.restype = wt.HANDLE
user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
user32.SetClipboardData.restype = wt.HANDLE
kernel32.GlobalAlloc.restype = wt.HGLOBAL
kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
CF_UNICODETEXT = 13
MOD = {"alt": 0x1, "ctrl": 0x2, "shift": 0x4, "win": 0x8}


def _open_clip():
    for _ in range(20):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.03)
    return False


def clip_get():
    if not _open_clip():
        return None
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = kernel32.GlobalLock(h)
        try:
            return ctypes.wstring_at(p)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def clip_set(text):
    if not _open_clip():
        return
    try:
        user32.EmptyClipboard()
        data = ctypes.create_unicode_buffer(text)
        size = ctypes.sizeof(data)
        h = kernel32.GlobalAlloc(0x0002, size)
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, size)
        kernel32.GlobalUnlock(h)
        user32.SetClipboardData(CF_UNICODETEXT, h)
    finally:
        user32.CloseClipboard()


def key(vk, up=False):
    user32.keybd_event(vk, 0, 2 if up else 0, 0)


def combo(*vks):
    for v in vks:
        key(v)
    time.sleep(0.02)
    for v in reversed(vks):
        key(v, True)


def wait_modifiers_released():
    t = time.time()
    while time.time() - t < 2:
        if not any(user32.GetAsyncKeyState(v) & 0x8000 for v in (0x10, 0x11, 0x12, 0x5B, 0x5C)):
            return
        time.sleep(0.02)


def copy_selection():
    seq = user32.GetClipboardSequenceNumber()
    combo(0x11, ord("C"))
    for _ in range(25):
        time.sleep(0.02)
        if user32.GetClipboardSequenceNumber() != seq:
            return clip_get()
    return None


def parse_hotkey(s):
    mods, vk = 0, 0
    for part in s.lower().split("+"):
        part = part.strip()
        if part in MOD:
            mods |= MOD[part]
        elif len(part) == 1:
            vk = ord(part.upper())
        elif part.startswith("f") and part[1:].isdigit():
            vk = 0x6F + int(part[1:])
    return mods | 0x4000, vk


class Hotkeys(threading.Thread):
    """Raccourcis globaux + hook clavier/souris du mode direct (meme thread = boucle de messages)."""

    def __init__(self, bindings, on_fire, live_obj):
        super().__init__(daemon=True)
        self.bindings, self.on_fire, self.live, self.tid, self.failed = bindings, on_fire, live_obj, None, []

    def run(self):
        self.tid = kernel32.GetCurrentThreadId()
        self.live.install()
        names = list(self.bindings)
        for i, n in enumerate(names, 1):
            mods, vk = parse_hotkey(self.bindings[n])
            if not vk or not user32.RegisterHotKey(None, i, mods, vk):
                self.failed.append(self.bindings[n])
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312:
                self.on_fire(names[msg.wParam - 1])
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

# ------------------------------------------------------------------ demarrage auto / mises a jour


def exe_path():
    return sys.executable if getattr(sys, "frozen", False) else None


def set_autostart(on):
    import winreg
    k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE)
    try:
        if on and exe_path():
            winreg.SetValueEx(k, "PlumeIA", 0, winreg.REG_SZ, f'"{exe_path()}" --tray')
        elif not on:
            try:
                winreg.DeleteValue(k, "PlumeIA")
            except FileNotFoundError:
                pass
    finally:
        winreg.CloseKey(k)


def vtuple(v):
    return tuple(int(x) for x in v.lstrip("v").split(".") if x.isdigit())


def latest_release():
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest", headers={"User-Agent": "PlumeIA"})
    with urllib.request.urlopen(req, timeout=15) as r:
        rel = json.loads(r.read())
    asset = next((a for a in rel.get("assets", []) if a["name"].lower().endswith(".exe")), None)
    return rel["tag_name"], asset["browser_download_url"] if asset else None


def install_update(url):
    cur = exe_path()
    new = cur + ".new"
    req = urllib.request.Request(url, headers={"User-Agent": "PlumeIA"})
    with urllib.request.urlopen(req, timeout=300) as r, open(new, "wb") as f:
        f.write(r.read())
    bat = os.path.join(CFG_DIR, "maj.cmd")
    with open(bat, "w", encoding="utf-8") as f:
        f.write(f'@echo off\r\nping 127.0.0.1 -n 3 >nul\r\nmove /y "{new}" "{cur}" >nul\r\nstart "" "{cur}"\r\ndel "%~f0"\r\n')
    subprocess.Popen(["cmd", "/c", bat], creationflags=NOWIN)
    os._exit(0)

# ------------------------------------------------------------------ application


class Api:
    """Fonctions appelees depuis la fenetre (JavaScript -> Python)."""

    def __init__(self, app):
        self._app = app

    def state(self):
        a = self._app
        return {"version": VERSION, "provider": a.cfg.get("provider"), "live": a.live.enabled, "langue": a.cfg.get("langue", "fr"), "lt": STATE["lt"], "lt_ms": STATE["lt_ms"],
                "ia": STATE["ia"], "history": a.history[-30:][::-1], "count": a.count, "update": a.update_available,
                "busy": a.busy_msg}

    def get_cfg(self):
        c = dict(self._app.cfg)
        c["api_key"] = "••••" if c.get("api_key") else ""
        return c

    def save_cfg(self, new):
        c = self._app.cfg
        if new.get("api_key") == "••••":
            new.pop("api_key")
        if "live_delay" in new:
            new["live_delay"] = float(new["live_delay"])
        c.update(new)
        save_cfg(c)
        try:
            set_autostart(c.get("autostart", True))
        except Exception:
            pass
        return True

    def set_lang(self, lang):
        self._app.cfg["langue"] = lang
        save_cfg(self._app.cfg)
        return lang

    def toggle_live(self):
        self._app.toggle_live()
        return self._app.live.enabled

    def correct(self, text):
        t = time.time()
        try:
            return {"text": ai_correct(text, "Plume", "zone d'ecriture", self._app.cfg), "ms": int((time.time() - t) * 1000)}
        except Exception as e:
            return {"error": str(e)[:200]}

    def rephrase(self, text):
        t = time.time()
        try:
            return {"text": rephrase(text, self._app.cfg), "ms": int((time.time() - t) * 1000)}
        except Exception as e:
            return {"error": str(e)[:200]}

    def copy(self, text):
        clip_set(text)
        return True

    def install_update(self):
        _, url = latest_release()
        if url and exe_path():
            threading.Thread(target=install_update, args=(url,), daemon=True).start()
            return True
        webbrowser.open(f"https://github.com/{REPO}/releases/latest")
        return False

    def open_github(self):
        webbrowser.open(f"https://github.com/{REPO}")

    def quit(self):
        self._app.quit()


class App:
    def __init__(self, start_hidden):
        self.cfg = load_cfg()
        save_cfg(self.cfg)
        self.history, self.count = [], 0
        self.update_available = None
        self.busy_msg = ""
        self.busy = False
        self.live = live.LiveCorrector(lambda: self.cfg, self.on_live_fix,
                                       lambda t, a, ti: ai_correct(t, a, ti, self.cfg))
        self.live.ai_ready = lambda c: c.get("provider") in ("groq", "gemini") and bool(c.get("api_key"))
        self.live.enabled = self.cfg.get("live", True)
        threading.Thread(target=start_local_engines, daemon=True).start()
        b = {"correct": self.cfg["hotkey_correct"], "rephrase": self.cfg["hotkey_rephrase"],
             "toggle": self.cfg["hotkey_toggle"], "settings": self.cfg["hotkey_settings"],
             "undo": self.cfg.get("hotkey_undo", "ctrl+alt+Z")}
        self.hk = Hotkeys(b, self.on_hotkey, self.live)
        self.hk.start()
        if self.cfg.get("autostart", True):
            try:
                set_autostart(True)
            except Exception:
                pass
        if self.cfg.get("check_updates", True):
            threading.Thread(target=self.check_update, daemon=True).start()
        self.start_tray()
        import webview
        self.webview = webview
        html = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "ui.html")
        self.win = webview.create_window(APP, html, js_api=Api(self), width=1040, height=720, min_size=(860, 600),
                                         hidden=start_hidden, background_color="#FFFFFF")
        self.win.events.closing += self.on_closing

    def check_update(self):
        try:
            tag, url = latest_release()
            if vtuple(tag) > vtuple(VERSION):
                self.update_available = tag
        except Exception:
            pass

    def on_closing(self):
        # fermer la fenetre = la cacher ; Plume continue de corriger en arriere-plan
        if getattr(self, "_quitting", False):
            return True
        self.win.hide()
        return False

    def show(self):
        self.win.show()
        self.win.restore()

    def quit(self):
        self._quitting = True
        try:
            self.tray.stop()
        except Exception:
            pass
        os._exit(0)

    def toggle_live(self):
        self.live.enabled = not self.live.enabled
        self.cfg["live"] = self.live.enabled
        save_cfg(self.cfg)

    def on_live_fix(self, before, after):
        self.count += 1
        self.history.append({"t": time.strftime("%H:%M"), "avant": before[-160:], "apres": after[-160:], "mode": "direct"})

    def on_hotkey(self, name):
        if name == "toggle":
            self.toggle_live()
        elif name == "undo":
            threading.Thread(target=lambda: (wait_modifiers_released(), self.live.undo()), daemon=True).start()
        elif name == "settings":
            self.show()
        elif not self.busy:
            threading.Thread(target=self.run_selection, args=(name,), daemon=True).start()

    def run_selection(self, mode):
        self.busy = True
        try:
            wait_modifiers_released()
            old = clip_get()
            text = copy_selection()
            if not text or not text.strip():
                combo(0x11, ord("A"))
                time.sleep(0.05)
                text = copy_selection()
            if not text or not text.strip():
                return
            self.busy_msg = "Reformulation..." if mode == "rephrase" else "Correction..."
            out = rephrase(text, self.cfg) if mode == "rephrase" else ai_correct(text, *self.live._context(), self.cfg)
            if out.strip() != text.strip():
                clip_set(out)
                time.sleep(0.05)
                combo(0x11, ord("V"))
                time.sleep(0.25)
                self.count += 1
                self.history.append({"t": time.strftime("%H:%M"), "avant": text[-160:], "apres": out[-160:],
                                     "mode": "reformulation" if mode == "rephrase" else "selection"})
            if old is not None:
                time.sleep(0.2)
                clip_set(old)
        except Exception as e:
            self.history.append({"t": time.strftime("%H:%M"), "avant": "", "apres": "Erreur : " + str(e)[:120], "mode": "erreur"})
        finally:
            self.busy, self.busy_msg = False, ""

    def start_tray(self):
        import pystray
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((2, 2, 62, 62), 14, fill=(24, 24, 27))
        d.polygon([(44, 10), (54, 20), (26, 48), (14, 52), (18, 40)], fill=(255, 255, 255))
        menu = pystray.Menu(
            pystray.MenuItem("Ouvrir Plume IA", lambda *a: self.show(), default=True),
            pystray.MenuItem("Correction en direct", lambda *a: self.toggle_live(), checked=lambda i: self.live.enabled),
            pystray.MenuItem("Quitter", lambda *a: self.quit()),
        )
        self.tray = pystray.Icon("PlumeIA", img, APP, menu)
        self.tray.run_detached()

    def run(self):
        self.webview.start(gui="edgechromium", private_mode=False,
                           storage_path=os.path.join(CFG_DIR, "webview"))


def bring_existing_to_front():
    h = user32.FindWindowW(None, APP)
    if h:
        user32.ShowWindow(h, 9)
        user32.SetForegroundWindow(h)


if __name__ == "__main__":
    if "--version" in sys.argv:
        print(VERSION)
        sys.exit(0)
    kernel32.CreateMutexW(None, False, "PlumeIA_single_instance")
    if ctypes.get_last_error() == 183:
        bring_existing_to_front()
        sys.exit(0)
    App(start_hidden="--tray" in sys.argv).run()
