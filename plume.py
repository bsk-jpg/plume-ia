"""Plume IA - corrige / reformule le texte selectionne dans n'importe quelle appli Windows.

Raccourcis (par defaut) :
  Ctrl+Alt+K  -> corriger (orthographe, grammaire, ponctuation) sans changer le style
  Ctrl+Alt+J  -> reformuler avec ton ton
  Ctrl+Alt+P  -> ouvrir les parametres
Si rien n'est selectionne, tout le champ courant est pris (Ctrl+A).
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.request
import urllib.error
import webbrowser
from tkinter import ttk, messagebox

import live

MOTEURS = os.path.join(os.environ.get("LOCALAPPDATA", ""), "PlumeIA", "moteurs")


def install_lt():
    """1er lancement : telecharge Java portable + LanguageTool (~300 Mo) dans %LOCALAPPDATA%\\PlumeIA\\moteurs."""
    import zipfile
    os.makedirs(MOTEURS, exist_ok=True)
    for name, url in (("jre", "https://api.adoptium.net/v3/binary/latest/21/ga/windows/x64/jre/hotspot/normal/eclipse"),
                      ("lt", "https://languagetool.org/download/LanguageTool-stable.zip")):
        z = os.path.join(MOTEURS, name + ".zip")
        req = urllib.request.Request(url, headers={"User-Agent": "PlumeIA"})
        with urllib.request.urlopen(req, timeout=600) as r, open(z, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        with zipfile.ZipFile(z) as zf:
            zf.extractall(os.path.join(MOTEURS, name))
        os.remove(z)


def start_local_engines():
    """Lance LanguageTool (correction) et Ollama (reformulation) en local, invisibles."""
    import glob
    try:
        urllib.request.urlopen("http://127.0.0.1:8081/v2/languages", timeout=1)
    except Exception:
        if not glob.glob(os.path.join(MOTEURS, "lt", "*", "languagetool-server.jar")):
            install_lt()
        java = (glob.glob(os.path.join(MOTEURS, "jre", "*", "bin", "javaw.exe")) or [None])[0]
        jar = (glob.glob(os.path.join(MOTEURS, "lt", "*", "languagetool-server.jar")) or [None])[0]
        if java and jar:
            subprocess.Popen([java, "-Xmx700m", "-cp", jar, "org.languagetool.server.HTTPServer",
                              "--port", "8081"], cwd=os.path.dirname(jar), creationflags=0x08000000)
    try:
        urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=1)
    except Exception:
        exe = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe")
        if os.path.exists(exe):
            subprocess.Popen([exe, "serve"], creationflags=0x08000000)

VERSION = "2.0.1"
REPO = "bsk-jpg/plume-ia"
APP = "Plume IA"
CFG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "PlumeIA")
CFG_PATH = os.path.join(CFG_DIR, "config.json")

DEFAULT_CFG = {
    "provider": "local",            # local (gratuit, sur le PC) | claude_compte | gemini | anthropic | openai
    "live": True,                   # correction en direct pendant la frappe
    "live_delay": 0.9,
    "langue": "fr",
    "mots_ignores": [],
    "apps_exclues": ["keepass.exe", "1password.exe", "bitwarden.exe", "windowsterminal.exe", "cmd.exe", "powershell.exe"],
    "ollama_model": "qwen2.5:3b",
    "api_key": "",
    "model": "",                    # vide = modele par defaut du fournisseur
    "hotkey_correct": "ctrl+alt+K",
    "hotkey_rephrase": "ctrl+alt+J",
    "hotkey_settings": "ctrl+alt+P",
    "ton": ("Professionnel mais direct et chaleureux, phrases courtes, vouvoiement avec les clients, "
            "tutoiement si le texte d'origine tutoie. Pas de formules pompeuses ni de style 'IA'."),
    "exemples": "",
    "autostart": True,
    "check_updates": True,
}

DEFAULT_MODELS = {
    "local": "",
    "claude_compte": "haiku",
    "gemini": "gemini-2.5-flash",
    "anthropic": "claude-haiku-4-5",
    "openai": "gpt-4o-mini",
}

# ---------------------------------------------------------------- config

def load_cfg():
    cfg = dict(DEFAULT_CFG)
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    if cfg.get("cfg_version", 0) < 2:  # v2 : moteur local gratuit par defaut
        cfg["provider"], cfg["cfg_version"], cfg["live"] = "local", 2, True
    return cfg


def save_cfg(cfg):
    os.makedirs(CFG_DIR, exist_ok=True)
    with open(CFG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

# ---------------------------------------------------------------- prompts

def build_prompt(mode, text, cfg):
    common = ("Tu es un outil d'ecriture integre au clavier. Reponds UNIQUEMENT avec le texte final, "
              "sans guillemets, sans commentaire, sans introduction. Garde la meme langue que le texte, "
              "les retours a la ligne, les noms propres, chiffres, liens et emojis.")
    if mode == "correct":
        task = ("Corrige l'orthographe, la grammaire, les accords, la conjugaison, la ponctuation et la typographie. "
                "Ne change NI le style, NI le vocabulaire, NI l'ordre des idees. Si le texte est deja correct, renvoie-le tel quel.")
    else:
        task = ("Reformule ce texte pour qu'il soit clair, fluide et bien ecrit, en corrigeant toutes les fautes, "
                "en gardant exactement le sens et a peu pres la meme longueur. Ton a respecter : " + cfg.get("ton", ""))
        if cfg.get("exemples", "").strip():
            task += "\n\nExemples de messages ecrits par l'utilisateur (imite ce style) :\n" + cfg["exemples"].strip()
    return common + "\n\n" + task, text

# ---------------------------------------------------------------- IA
NOWIN = 0x08000000


def claude_exe():
    import shutil
    for c in (shutil.which("claude"), os.path.expanduser(r"~\.local\bin\claude.exe")):
        if c and os.path.exists(c):
            return c
    return None


def claude_status():
    exe = claude_exe()
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "auth", "status"], capture_output=True, text=True, timeout=20,
                             creationflags=NOWIN, encoding="utf-8").stdout
        return json.loads(out)
    except Exception:
        return {}


def claude_login():
    exe = claude_exe()
    if not exe:
        webbrowser.open("https://claude.com/download")
        return
    subprocess.Popen(["cmd", "/k", exe, "auth", "login"], creationflags=0x00000010)  # nouvelle console


def ask_claude_account(system, user, model):
    exe = claude_exe()
    if not exe:
        raise RuntimeError("Claude Code n'est pas installe sur ce PC.")
    r = subprocess.run([exe, "-p", "--model", model, "--system-prompt", system, "--output-format", "text"],
                       input=user, capture_output=True, text=True, encoding="utf-8", timeout=120,
                       creationflags=NOWIN, cwd=CFG_DIR)
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out or "authenticate" in out.lower() or "/login" in out:
        raise RuntimeError("Compte Claude non connecte : Parametres > Se connecter. " + (out or r.stderr)[:120])
    return out


def _post(url, headers, body, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"Erreur API {e.code} : {detail}")


def ask_ai(mode, text, cfg):
    system, user = build_prompt(mode, text, cfg)
    prov = cfg.get("provider", "gemini")
    key = cfg.get("api_key", "").strip()
    model = cfg.get("model", "").strip() or DEFAULT_MODELS[prov]
    if prov == "local":
        if mode == "correct":
            return live.lt_correct(text, cfg.get("langue", "fr"), {w.lower() for w in cfg.get("mots_ignores", [])})
        d = _post("http://127.0.0.1:11434/api/chat", {},
                  {"model": cfg.get("ollama_model", "qwen2.5:3b"), "stream": False,
                   "options": {"temperature": 0.4},
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}, timeout=120)
        out = d["message"]["content"].strip()
        try:
            out = live.lt_correct(out, cfg.get("langue", "fr"))  # filet : l'IA locale laisse passer des fautes
        except Exception:
            pass
        return out + text[len(text.rstrip()):]
    if prov == "claude_compte":
        os.makedirs(CFG_DIR, exist_ok=True)
        return ask_claude_account(system, user, model) + text[len(text.rstrip()):]
    if not key:
        raise RuntimeError("Aucune cle API : ouvre les parametres (Ctrl+Alt+P).")
    if prov == "gemini":
        d = _post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                  {"x-goog-api-key": key},
                  {"system_instruction": {"parts": [{"text": system}]},
                   "contents": [{"role": "user", "parts": [{"text": user}]}],
                   "generationConfig": {"temperature": 0.2 if mode == "correct" else 0.6,
                                        "thinkingConfig": {"thinkingBudget": 0}}})
        out = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"])
    elif prov == "anthropic":
        d = _post("https://api.anthropic.com/v1/messages",
                  {"x-api-key": key, "anthropic-version": "2023-06-01"},
                  {"model": model, "max_tokens": 4000, "system": system,
                   "messages": [{"role": "user", "content": user}]})
        out = "".join(b.get("text", "") for b in d["content"])
    else:
        d = _post("https://api.openai.com/v1/chat/completions",
                  {"Authorization": "Bearer " + key},
                  {"model": model, "messages": [{"role": "system", "content": system},
                                                {"role": "user", "content": user}]})
        out = d["choices"][0]["message"]["content"]
    out = out.strip()
    # conserver espace/retour final d'origine
    trail = text[len(text.rstrip()):]
    return out + trail

# ---------------------------------------------------------------- Windows : clavier / presse-papiers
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
VK_CONTROL, VK_MENU, VK_SHIFT, VK_LWIN, VK_RWIN = 0x11, 0x12, 0x10, 0x5B, 0x5C
KEYEVENTF_KEYUP = 0x2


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
        return False
    try:
        user32.EmptyClipboard()
        if text is None:
            return True
        data = ctypes.create_unicode_buffer(text)
        size = ctypes.sizeof(data)
        h = kernel32.GlobalAlloc(0x0002, size)
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, size)
        kernel32.GlobalUnlock(h)
        user32.SetClipboardData(CF_UNICODETEXT, h)
        return True
    finally:
        user32.CloseClipboard()


def clip_seq():
    return user32.GetClipboardSequenceNumber()


def key(vk, up=False):
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP if up else 0, 0)


def combo(*vks):
    for v in vks:
        key(v)
    time.sleep(0.02)
    for v in reversed(vks):
        key(v, True)


def wait_modifiers_released(timeout=2.0):
    t = time.time()
    while time.time() - t < timeout:
        if not any(user32.GetAsyncKeyState(v) & 0x8000 for v in (VK_CONTROL, VK_MENU, VK_SHIFT, VK_LWIN, VK_RWIN)):
            return
        time.sleep(0.02)
    for v in (VK_CONTROL, VK_MENU, VK_SHIFT):
        key(v, True)


def copy_selection():
    seq = clip_seq()
    combo(VK_CONTROL, ord("C"))
    for _ in range(25):
        time.sleep(0.02)
        if clip_seq() != seq:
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
        elif part == "space":
            vk = 0x20
    return mods | 0x4000, vk  # MOD_NOREPEAT

# ---------------------------------------------------------------- traitement

class Engine:
    def __init__(self, app):
        self.app = app
        self.busy = False

    def run(self, mode):
        if self.busy:
            return
        self.busy = True
        threading.Thread(target=self._run, args=(mode,), daemon=True).start()

    def _run(self, mode):
        try:
            wait_modifiers_released()
            old = clip_get()
            text = copy_selection()
            if not text or not text.strip():
                combo(VK_CONTROL, ord("A"))
                time.sleep(0.05)
                text = copy_selection()
            if not text or not text.strip():
                self.app.toast("Rien a traiter : selectionne du texte.", error=True)
                return
            self.app.toast("Correction..." if mode == "correct" else "Reformulation...", sticky=True)
            result = ask_ai(mode, text, self.app.cfg)
            if result.strip() == text.strip():
                self.app.toast("Deja correct ✔")
            else:
                clip_set(result)
                time.sleep(0.05)
                combo(VK_CONTROL, ord("V"))
                time.sleep(0.25)
                self.app.toast("Corrige ✔" if mode == "correct" else "Reformule ✔  (Ctrl+Z pour annuler)")
            if old is not None:
                time.sleep(0.2)
                clip_set(old)
        except Exception as e:
            self.app.toast(str(e)[:180], error=True)
        finally:
            self.busy = False

# ---------------------------------------------------------------- hotkeys (thread dedie)

class Hotkeys(threading.Thread):
    def __init__(self, bindings, on_fire, live_obj=None):
        super().__init__(daemon=True)
        self.live = live_obj
        self.bindings, self.on_fire, self.tid, self.failed = bindings, on_fire, None, []

    def run(self):
        self.tid = kernel32.GetCurrentThreadId()
        if self.live:
            self.live.install()
        names = list(self.bindings)
        for i, name in enumerate(names, 1):
            mods, vk = parse_hotkey(self.bindings[name])
            if not vk or not user32.RegisterHotKey(None, i, mods, vk):
                self.failed.append(self.bindings[name])
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312:  # WM_HOTKEY
                self.on_fire(names[msg.wParam - 1])
        for i in range(1, len(names) + 1):
            user32.UnregisterHotKey(None, i)

    def stop(self):
        if self.tid:
            user32.PostThreadMessageW(self.tid, 0x0012, 0, 0)  # WM_QUIT

# ---------------------------------------------------------------- demarrage auto / mise a jour

def exe_path():
    return sys.executable if getattr(sys, "frozen", False) else None


def set_autostart(on):
    import winreg
    k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE)
    try:
        if on and exe_path():
            winreg.SetValueEx(k, "PlumeIA", 0, winreg.REG_SZ, f'"{exe_path()}"')
        elif not on:
            try:
                winreg.DeleteValue(k, "PlumeIA")
            except FileNotFoundError:
                pass
    finally:
        winreg.CloseKey(k)


def vtuple(v):
    return tuple(int(x) for x in v.lstrip("v").split(".") if x.isdigit())


def check_update(app, manual=False):
    try:
        req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest",
                                     headers={"User-Agent": "PlumeIA"})
        with urllib.request.urlopen(req, timeout=15) as r:
            rel = json.loads(r.read())
        latest = rel["tag_name"]
        if vtuple(latest) <= vtuple(VERSION):
            if manual:
                app.toast(f"Plume IA est a jour (v{VERSION})")
            return
        asset = next((a for a in rel.get("assets", []) if a["name"].lower().endswith(".exe")), None)
        if not asset or not exe_path():
            app.toast(f"Nouvelle version {latest} disponible sur GitHub")
            return
        app.root.after(0, lambda: app.ask_install(latest, asset["browser_download_url"]))
    except Exception as e:
        if manual:
            app.toast("Verification impossible : " + str(e)[:120], error=True)


def install_update(url):
    cur = exe_path()
    new = cur + ".new"
    req = urllib.request.Request(url, headers={"User-Agent": "PlumeIA"})
    with urllib.request.urlopen(req, timeout=120) as r, open(new, "wb") as f:
        f.write(r.read())
    bat = os.path.join(CFG_DIR, "maj.cmd")
    with open(bat, "w", encoding="utf-8") as f:
        f.write(f'@echo off\r\nping 127.0.0.1 -n 3 >nul\r\nmove /y "{new}" "{cur}" >nul\r\nstart "" "{cur}"\r\ndel "%~f0"\r\n')
    subprocess.Popen(["cmd", "/c", bat], creationflags=0x08000000)
    os._exit(0)

# ---------------------------------------------------------------- interface

class App:
    def __init__(self):
        self.cfg = load_cfg()
        self.root = tk.Tk()
        self.root.withdraw()
        self.q = queue.Queue()
        self.engine = Engine(self)
        threading.Thread(target=start_local_engines, daemon=True).start()
        self.live = live.LiveCorrector(lambda: self.cfg, lambda m: self.toast(m))
        self.hk = None
        self.toast_win = None
        self.start_hotkeys()
        self.tray = None
        self.start_tray()
        if self.cfg.get("autostart"):
            try:
                set_autostart(True)
            except Exception:
                pass
        self.root.after(100, self.poll)
        if self.cfg.get("provider") not in ("local", "claude_compte") and not self.cfg.get("api_key"):
            self.root.after(300, self.open_settings)
        else:
            self.toast("Plume IA actif — correction en direct pendant la frappe (Ctrl+Alt+L pause), Ctrl+Alt+J reformuler")
        if self.cfg.get("check_updates"):
            threading.Thread(target=check_update, args=(self,), daemon=True).start()

    # -- hotkeys
    def start_hotkeys(self):
        if self.hk:
            self.hk.stop()
            time.sleep(0.1)
        b = {"correct": self.cfg["hotkey_correct"], "rephrase": self.cfg["hotkey_rephrase"],
             "settings": self.cfg["hotkey_settings"], "toggle": self.cfg.get("hotkey_toggle", "ctrl+alt+L")}
        self.hk = Hotkeys(b, lambda n: self.q.put(("hk", n)), self.live)
        self.hk.start()
        time.sleep(0.15)
        if self.hk.failed:
            self.toast("Raccourci deja pris par une autre appli : " + ", ".join(self.hk.failed), error=True)

    def poll(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "hk":
                    if val == "settings":
                        self.open_settings()
                    elif val == "toggle":
                        self.toggle_live()
                    else:
                        self.engine.run(val)
                elif kind == "toast":
                    self._show_toast(*val)
                elif kind == "call":
                    val()
        except queue.Empty:
            pass
        self.root.after(50, self.poll)

    def toggle_live(self):
        self.live.enabled = not self.live.enabled
        self.toast("Correction en direct : " + ("ACTIVEE" if self.live.enabled else "en pause"))

    # -- toast
    def toast(self, msg, error=False, sticky=False):
        self.q.put(("toast", (msg, error, sticky)))

    def _show_toast(self, msg, error, sticky):
        if self.toast_win:
            try:
                self.toast_win.destroy()
            except Exception:
                pass
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.attributes("-alpha", 0.95)
        bg = "#7f1d1d" if error else "#111827"
        tk.Label(w, text=msg, bg=bg, fg="white", font=("Segoe UI", 10), padx=14, pady=8,
                 wraplength=420, justify="left").pack()
        w.update_idletasks()
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        x = min(pt.x + 16, self.root.winfo_screenwidth() - w.winfo_width() - 10)
        y = min(pt.y + 20, self.root.winfo_screenheight() - w.winfo_height() - 50)
        w.geometry(f"+{x}+{y}")
        self.toast_win = w
        if not sticky:
            w.after(4500 if error else 1800, lambda: w.destroy() if w.winfo_exists() else None)

    # -- tray
    def start_tray(self):
        try:
            import pystray
            from PIL import Image, ImageDraw
        except ImportError:
            return
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((2, 2, 62, 62), 14, fill=(17, 24, 39))
        d.polygon([(44, 10), (54, 20), (26, 48), (14, 52), (18, 40)], fill=(255, 255, 255))
        d.line([(14, 52), (24, 42)], fill=(17, 24, 39), width=3)
        call = lambda f: (lambda *a: self.q.put(("call", f)))
        menu = pystray.Menu(
            pystray.MenuItem(f"{APP} v{VERSION}", None, enabled=False),
            pystray.MenuItem("Correction en direct (Ctrl+Alt+L)", call(self.toggle_live),
                             checked=lambda i: self.live.enabled),
            pystray.MenuItem("Parametres", call(self.open_settings), default=True),
            pystray.MenuItem("Verifier les mises a jour",
                             lambda *a: threading.Thread(target=check_update, args=(self, True), daemon=True).start()),
            pystray.MenuItem("Page GitHub", lambda *a: webbrowser.open(f"https://github.com/{REPO}")),
            pystray.MenuItem("Quitter", call(self.quit)),
        )
        self.tray = pystray.Icon("PlumeIA", img, APP, menu)
        self.tray.run_detached()

    def quit(self):
        if self.tray:
            self.tray.stop()
        if self.hk:
            self.hk.stop()
        self.root.destroy()
        os._exit(0)

    def ask_install(self, latest, url):
        if messagebox.askyesno(APP, f"Nouvelle version {latest} disponible (actuelle v{VERSION}).\nInstaller maintenant ?"):
            threading.Thread(target=install_update, args=(url,), daemon=True).start()

    # -- parametres
    def open_settings(self):
        if getattr(self, "sw", None) and self.sw.winfo_exists():
            self.sw.lift()
            return
        c = self.cfg
        w = self.sw = tk.Toplevel(self.root)
        w.title(f"{APP} — Parametres (v{VERSION})")
        w.attributes("-topmost", True)
        f = ttk.Frame(w, padding=14)
        f.pack(fill="both", expand=True)
        r = 0

        def row(label, widget):
            nonlocal r
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="nw", pady=4, padx=(0, 10))
            widget.grid(row=r, column=1, sticky="we", pady=4)
            r += 1

        prov = tk.StringVar(value=c["provider"])
        row("Fournisseur IA", ttk.Combobox(f, textvariable=prov, values=["local", "claude_compte", "gemini", "anthropic", "openai"], state="readonly"))
        st = ttk.Label(f, text="Compte Claude : verification...")
        def refresh():
            s = claude_status()
            txt = ("Claude Code absent" if s is None else
                   f"Connecte ({s.get('email') or s.get('authMethod')})" if s.get("loggedIn") else "Non connecte")
            self.q.put(("call", lambda: st.winfo_exists() and st.config(text="Compte Claude : " + txt)))
        threading.Thread(target=refresh, daemon=True).start()
        bx = ttk.Frame(f)
        st.pack(in_=bx, side="left")
        ttk.Button(bx, text="Se connecter", command=claude_login).pack(in_=bx, side="left", padx=8)
        ttk.Button(bx, text="Actualiser", command=lambda: threading.Thread(target=refresh, daemon=True).start()).pack(in_=bx, side="left")
        row("", bx)
        keyv = tk.StringVar(value=c["api_key"])
        row("Cle API (autres fournisseurs)", ttk.Entry(f, textvariable=keyv, show="•", width=60))
        lk = ttk.Label(f, text="Obtenir une cle Gemini gratuite : aistudio.google.com/apikey", foreground="#2563eb", cursor="hand2")
        lk.bind("<Button-1>", lambda e: webbrowser.open("https://aistudio.google.com/apikey"))
        row("", lk)
        model = tk.StringVar(value=c["model"])
        row("Modele (vide = defaut)", ttk.Entry(f, textvariable=model))
        hc, hr, hs = (tk.StringVar(value=c[k]) for k in ("hotkey_correct", "hotkey_rephrase", "hotkey_settings"))
        row("Raccourci corriger", ttk.Entry(f, textvariable=hc))
        row("Raccourci reformuler", ttk.Entry(f, textvariable=hr))
        row("Raccourci parametres", ttk.Entry(f, textvariable=hs))
        ton = tk.Text(f, height=4, width=60, wrap="word", font=("Segoe UI", 9))
        ton.insert("1.0", c["ton"])
        row("Mon ton", ton)
        ex = tk.Text(f, height=7, width=60, wrap="word", font=("Segoe UI", 9))
        ex.insert("1.0", c["exemples"])
        row("Exemples de mes messages\n(colle 3-5 messages\nque tu as ecrits)", ex)
        auto = tk.BooleanVar(value=c["autostart"])
        row("", ttk.Checkbutton(f, text="Lancer au demarrage de Windows", variable=auto))
        upd = tk.BooleanVar(value=c["check_updates"])
        row("", ttk.Checkbutton(f, text="Verifier les mises a jour au demarrage", variable=upd))
        f.columnconfigure(1, weight=1)

        def save():
            c.update(provider=prov.get(), api_key=keyv.get().strip(), model=model.get().strip(),
                     hotkey_correct=hc.get().strip(), hotkey_rephrase=hr.get().strip(),
                     hotkey_settings=hs.get().strip(), ton=ton.get("1.0", "end").strip(),
                     exemples=ex.get("1.0", "end").strip(), autostart=auto.get(), check_updates=upd.get())
            save_cfg(c)
            try:
                set_autostart(c["autostart"])
            except Exception:
                pass
            self.start_hotkeys()
            w.destroy()
            self.toast("Parametres enregistres ✔")

        def test():
            try:
                c2 = dict(c, provider=prov.get(), api_key=keyv.get().strip(), model=model.get().strip())
                out = ask_ai("correct", "bonjour, je vous envoie les document que vous m'avez demander hier", c2)
                messagebox.showinfo(APP, "Connexion OK.\n\nTest : " + out, parent=w)
            except Exception as e:
                messagebox.showerror(APP, str(e), parent=w)

        b = ttk.Frame(f)
        b.grid(row=r, column=1, sticky="e", pady=(10, 0))
        ttk.Button(b, text="Tester la cle", command=test).pack(side="left", padx=4)
        ttk.Button(b, text="Enregistrer", command=save).pack(side="left", padx=4)

    def mainloop(self):
        self.root.mainloop()


def single_instance():
    kernel32.CreateMutexW(None, False, "PlumeIA_single_instance")
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


if __name__ == "__main__":
    if "--version" in sys.argv:
        print(VERSION)
        sys.exit(0)
    if not single_instance():
        sys.exit(0)
    App().mainloop()
