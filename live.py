"""Correction en temps reel : suit la frappe (hook clavier), corrige le segment en cours a chaque pause
via LanguageTool local, remplace par Retour arriere + frappe unicode (pas de presse-papiers)."""
import ctypes
import ctypes.wintypes as wt
import json
import os
import threading
import time
import unicodedata
import urllib.parse
import urllib.request

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
WM_KEYDOWN, WM_SYSKEYDOWN = 0x100, 0x104
LLKHF_INJECTED = 0x10
MARK = 0x504C554D  # 'PLUM' : signe nos propres frappes pour les ignorer
LOG = os.path.join(os.environ.get("APPDATA", "."), "PlumeIA", "live.log")


def log(msg):
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > 200_000:
            os.replace(LOG, LOG + ".1")
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + msg + "\n")
    except Exception:
        pass
LRESULT = ctypes.c_ssize_t


class KBD(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
user32.SetWindowsHookExW.restype = wt.HHOOK
user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.ToUnicodeEx.argtypes = [wt.UINT, wt.UINT, ctypes.c_char_p, ctypes.c_wchar_p, ctypes.c_int, wt.UINT, wt.HKL]
user32.GetKeyboardLayout.restype = wt.HKL
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]

# ---------------- SendInput unicode
class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _I(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _I)]


def _send(events):
    arr = (INPUT * len(events))()
    for i, (vk, scan, flags) in enumerate(events):
        arr[i].type = 1
        arr[i].u.ki = KEYBDINPUT(vk, scan, flags, 0, MARK)
    user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))


def send_backspaces(n):
    ev = []
    for _ in range(n):
        ev += [(0x08, 0, 0), (0x08, 0, 2)]
    if ev:
        _send(ev)


def send_text(s):
    ev = []
    raw = s.replace("\r\n", "\n").encode("utf-16-le")
    for i in range(0, len(raw), 2):
        unit = int.from_bytes(raw[i:i + 2], "little")
        ev += [(0, unit, 4), (0, unit, 4 | 2)]  # KEYEVENTF_UNICODE
    if ev:
        _send(ev)

# ---------------- LanguageTool
LT_URL = "http://127.0.0.1:8081/v2/check"
KEEP_TYPES = {"misspelling", "grammar", "uncategorized", "typographical", "duplication", "inconsistency"}
SKIP_RULES = {"FRENCH_WHITESPACE", "WHITESPACE_RULE", "UPPERCASE_SENTENCE_START", "FR_SPELLING_RULE_CAPS",
              "APOS_TYP", "IL_FAUT", "POINT", "P_V_PAS", "BARBARISME_TU", "SUR_ACCENT", "VIRG_NON_TROUVEE", "FRENCH_WORD_REPEAT_RULE", "TIRET", "ESPACE_ENTRE_VIRGULE"}


FR_HINTS = set("le la les de des du un une et est je tu il elle nous vous ils on pas que qui pour dans sur avec ce ça ca mais ou où".split())
EN_HINTS = set("the a an and is are i you he she we they not that which for in on with this it but or to of have has".split())


def detect_lang(text):
    """Francais ou anglais, sur les mots courants (LanguageTool se trompe sur les textes courts)."""
    w = [x.strip(".,;:!?()\"'").lower() for x in text.split()]
    fr = sum(x in FR_HINTS for x in w) + sum(any(c in x for c in "éèêàçùâîôû") for x in w)
    en = sum(x in EN_HINTS for x in w)
    return "en-US" if en > fr else "fr"


def lt_check(text, lang="fr", timeout=8):
    if lang == "auto":
        lang = detect_lang(text)
    q = {"text": text, "language": lang, "level": "default"}
    data = urllib.parse.urlencode(q).encode()
    with urllib.request.urlopen(urllib.request.Request(LT_URL, data=data), timeout=timeout) as r:
        return json.loads(r.read())["matches"]


# Regles de grammaire francaises fiables en automatique ; les autres (devinettes) sont laissees a l'IA.
SAFE_FR_GRAMMAR = {"D_N", "AUX_AVOIR_VCONJ", "ACCORD_R_PERS_VERBE", "AUX_AVOIR", "A_A_ACCENT2", "A_A_ACCENT",
                   "APOS_M", "APOS_QU", "APOS_L", "APOS_D", "APOS_N", "APOS_S", "APOS_J", "APOS_C", "ON_ONT",
                   "AGREEMENT_POSTPONED_ADJ", "ACCORD_NOMBRE", "PAS_DE_TRAIT_UNION", "TRAIT_UNION_INVERSION",
                   "DES_DES", "OU_OU", "ETRE_VPPA_OU_ADJ", "AUX_ETRE_VCONJ", "PLURIEL_AL2"}
PREFIX_RULES = {"D_N", "AGREEMENT_SENT_START", "ACCORD_NOMBRE"}


def best_replacement(bad, cands, rule=""):
    """Suggestion qui garde le plus du debut tape (ex. 'les document' -> 'les documents', pas 'le document')."""
    if bad.islower():
        cands = [c for c in cands if not c.isupper()] or cands
    # refuser les suggestions qui inventent une apostrophe / un tiret / un mot (l'encre, distend-ce)
    seps = lambda s: sum(s.count(ch) for ch in "'’- ")
    letters = lambda s: sum(ch.isalpha() for ch in s)
    sure = [c for c in cands if seps(c) <= seps(bad) and letters(c) >= letters(bad) - 1]
    if not sure:
        return None
    cands = sure
    bw = bad.lower().split()

    def pref(c):
        n = 0
        for a, b in zip(c.lower().split(), bw):
            if a != b:
                break
            n += 1
        return n
    if rule not in PREFIX_RULES:
        return cands[0]
    return max(cands, key=lambda c: (pref(c), -cands.index(c)))


def lt_correct(text, lang="fr", ignore=()):
    """Applique la 1re suggestion de chaque faute sure. Renvoie le texte corrige."""
    out, last = [], 0
    for m in sorted(lt_check(text, lang), key=lambda m: m["offset"]):
        rule = m["rule"]["id"]
        itype = m["rule"].get("issueType")
        if rule in SKIP_RULES or itype not in KEEP_TYPES or not m["replacements"]:
            continue
        if (m.get("_lang", lang) or "fr").startswith("fr") and itype == "uncategorized" \
                and rule not in SAFE_FR_GRAMMAR and not rule.startswith("FR_SIMPLE_REPLACE"):
            continue
        o, l = m["offset"], m["length"]
        if o < last:
            continue
        bad = text[o:o + l]
        if bad.lower() in ignore:
            continue
        if m["rule"].get("issueType") == "misspelling" and bad[:1].isupper() and o > 0 and text[o - 2:o - 1] not in ".!?":
            continue  # nom propre probable
        out.append(text[last:o])
        rep = best_replacement(bad, [r["value"] for r in m["replacements"][:4]], rule)
        if rep is None:
            continue
        out.append(rep)
        last = o + l
    out.append(text[last:])
    return "".join(out)

# ---------------- suivi de frappe
DEAD = {"^": "\u0302", "¨": "\u0308", "`": "\u0300", "´": "\u0301", "~": "\u0303"}
RESET_VK = {0x0D, 0x09, 0x1B, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2E}  # Entree Tab Esc pages fleches Suppr
WORD_END = set(" .,;:!?)\n")


class LiveCorrector:
    def __init__(self, get_cfg, notify, corrector=None):
        self.get_cfg, self.notify = get_cfg, notify
        self.corrector = corrector  # f(texte, appli, titre_fenetre) -> texte corrige (IA)
        self.ai_ready = None        # f(cfg) -> True si une IA en ligne est configuree
        self.buf = ""
        self.gen = 0
        self.last_key = 0.0
        self.dead = None
        self.enabled = True
        self.lock = threading.Lock()
        self.hwnd = None
        self._kb = HOOKPROC(self._on_key)
        self._ms = HOOKPROC(self._on_mouse)
        threading.Thread(target=self._worker, daemon=True).start()

    def install(self):  # a appeler depuis un thread avec boucle de messages
        kernel32.GetModuleHandleW.restype = wt.HMODULE
        mod = kernel32.GetModuleHandleW(None)
        self.hk = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb, mod, 0)
        self.hm = user32.SetWindowsHookExW(WH_MOUSE_LL, self._ms, mod, 0)
        log(f"hooks installes clavier={bool(self.hk)} souris={bool(self.hm)} err={ctypes.get_last_error()}")
        self.keys_seen = 0

    def reset(self):
        with self.lock:
            self.buf, self.dead = "", None
            self.gen += 1

    def _on_mouse(self, code, wp, lp):
        if code == 0 and wp in (0x201, 0x204, 0x207):  # clics
            self.reset()
        return user32.CallNextHookEx(None, code, wp, lp)

    def _char(self, vk, scan):
        state = (ctypes.c_ubyte * 256)()
        for k in (0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5):
            if user32.GetAsyncKeyState(k) & 0x8000:
                state[k] = 0x80
        if user32.GetKeyState(0x14) & 1:
            state[0x14] = 1
        fg = user32.GetForegroundWindow()
        hkl = user32.GetKeyboardLayout(user32.GetWindowThreadProcessId(fg, None))
        b = ctypes.create_unicode_buffer(8)
        n = user32.ToUnicodeEx(vk, scan, ctypes.cast(state, ctypes.c_char_p), b, 8, 4, hkl)
        return n, b.value[:abs(n)] if n else ""

    def _on_key(self, code, wp, lp):
        try:
            if code == 0 and wp in (WM_KEYDOWN, WM_SYSKEYDOWN):
                k = ctypes.cast(lp, ctypes.POINTER(KBD)).contents
                if k.dwExtraInfo != MARK:
                    self._handle(k.vkCode, k.scanCode)
        except Exception:
            pass
        return user32.CallNextHookEx(None, code, wp, lp)

    def _handle(self, vk, scan):
        self.keys_seen = getattr(self, "keys_seen", 0) + 1
        fg = user32.GetForegroundWindow()
        if fg != self.hwnd:
            self.hwnd = fg
            self.reset()
        ctrl = user32.GetAsyncKeyState(0x11) & 0x8000
        alt = user32.GetAsyncKeyState(0x12) & 0x8000
        if vk in (0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x14, 0x5B, 0x5C):
            return
        if not self.lock.acquire(timeout=0.03):
            # ne jamais bloquer le hook (Windows le supprimerait) : on invalide le suivi
            self.gen += 1
            self.stale = True
            return
        try:
            self._apply_key(vk, scan, ctrl, alt)
        finally:
            self.lock.release()

    def _apply_key(self, vk, scan, ctrl, alt):
        if True:
            self.gen += 1
            self.last_key = time.time()
            if getattr(self, "stale", False):
                self.buf, self.dead, self.stale = "", None, False
            if vk == 0x08:
                self.buf = self.buf[:-1] if not ctrl else ""
                self.dead = None
                return
            if vk in RESET_VK or (ctrl and not alt):
                self.buf, self.dead = "", None
                return
            n, s = self._char(vk, scan)
            if n < 0:
                self.dead = s or None
                return
            if not s or not s.isprintable():
                return
            if self.dead:
                comb = DEAD.get(self.dead)
                s = unicodedata.normalize("NFC", s + comb) if comb and s.strip() else self.dead + s
                self.dead = None
            self.buf = (self.buf + s)[-600:]

    def _worker(self):
        last_hb, last_seen = 0, -1
        done = {}  # gen -> niveau deja passe (1 = local, 2 = IA)
        while True:
            time.sleep(0.1)
            if time.time() - last_hb > 20 and getattr(self, "keys_seen", 0) != last_seen:
                last_hb, last_seen = time.time(), getattr(self, "keys_seen", 0)
                log(f"touches recues={last_seen} buf={len(self.buf)} actif={self.enabled}")
            cfg = self.get_cfg()
            if not (self.enabled and cfg.get("live", True)):
                continue
            with self.lock:
                buf, gen, idle = self.buf, self.gen, time.time() - self.last_key
            if len(buf.strip()) < 3 or buf[-1] not in WORD_END:
                continue
            level = done.get(gen, 0)
            ai_on = self.ai_ready(cfg) if self.ai_ready else False
            if level == 0 and idle >= cfg.get("live_delay", 0.7):
                tier = 1
            elif level == 1 and ai_on and idle >= cfg.get("ai_delay", 1.2):
                tier = 2
            else:
                continue
            done = {gen: tier}
            try:
                app, title = self._context()
                if self._excluded(cfg):
                    continue
                if tier == 1:
                    fixed = lt_correct(buf, cfg.get("langue", "fr"), {w.lower() for w in cfg.get("mots_ignores", [])})
                else:
                    fixed = self.corrector(buf, app, title)
                log(f"niveau {tier} app={app} len={len(buf)} -> {'identique' if fixed == buf else 'corrige'}")
            except Exception as e:
                log(f"  erreur niveau {tier} : {e}")
                continue
            if fixed == buf:
                continue
            if self.replace(buf, fixed, gen):
                done = {self.gen: tier}
                self.notify(buf, fixed)

    def replace(self, buf, fixed, gen):
        """Remplace a l'ecran buf par fixed (seulement la partie qui change). False si l'utilisateur a retape."""
        with self.lock:
            if self.gen != gen or self.buf != buf:
                log("  abandon : frappe pendant la correction")
                return False
            i = 0
            while i < min(len(buf), len(fixed)) and buf[i] == fixed[i]:
                i += 1
            send_backspaces(len(buf) - i)
            send_text(fixed[i:])
            self.buf = fixed
            self.gen += 1
            self.last_fix = (buf, fixed, self.gen)
            return True

    def undo(self):
        """Annule la derniere correction de Plume (si rien n'a ete tape depuis)."""
        lf = getattr(self, "last_fix", None)
        if not lf:
            return False
        before, after, gen = lf
        with self.lock:
            ok = self.gen == gen and self.buf == after
        if ok and self.replace(after, before, gen):
            self.last_fix = None
            self.last_key = time.time() + 3600  # ne pas recorriger tout de suite
            return True
        return False

    def _context(self):
        fg = user32.GetForegroundWindow()
        b = ctypes.create_unicode_buffer(300)
        user32.GetWindowTextW(fg, b, 300)
        return self._procname(), b.value

    def _procname(self):
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)
        name = ""
        if h:
            b = ctypes.create_unicode_buffer(260)
            sz = wt.DWORD(260)
            if kernel32.QueryFullProcessImageNameW(h, 0, b, ctypes.byref(sz)):
                name = os.path.basename(b.value).lower()
            kernel32.CloseHandle(h)
        return name

    def _excluded(self, cfg):
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)
        name = ""
        if h:
            b = ctypes.create_unicode_buffer(260)
            sz = wt.DWORD(260)
            if kernel32.QueryFullProcessImageNameW(h, 0, b, ctypes.byref(sz)):
                name = os.path.basename(b.value).lower()
            kernel32.CloseHandle(h)
        return name in {p.lower() for p in cfg.get("apps_exclues", [])} or name == "plumeia.exe"


def _diff(a, b):
    wa, wb = a.split(), b.split()
    pairs = [f"{x} → {y}" for x, y in zip(wa, wb) if x != y]
    return "Corrigé : " + ", ".join(pairs[:4]) if pairs and len(wa) == len(wb) else "Corrigé ✔"
