"""Tests du moteur 'en direct' sans toucher l'ecran : un faux champ texte recoit les Retour arriere / frappes
de Plume, et on verifie ce qui serait affiche. Usage : python tests/test_live.py"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import live  # noqa: E402

SCREEN = []


def fake_bs(n):
    for _ in range(n):
        if SCREEN:
            SCREEN.pop()


def fake_txt(s):
    SCREEN.extend(s)


live.send_backspaces, live.send_text = fake_bs, fake_txt
VK = {" ": 0x20, "'": 0xDE}


ALL = []


def make(cfg, ai=None):
    for old in ALL:
        old.enabled = False  # un seul correcteur actif a la fois (faux ecran partage)
    c = live.LiveCorrector(lambda: cfg, lambda a, b: None, ai)
    c.ai_ready = (lambda _c: ai is not None)
    c._excluded = lambda _c: False
    c._context = lambda: ("test.exe", "test")
    c.hwnd = live.user32.GetForegroundWindow()
    ALL.append(c)
    return c


def type_(c, text):
    for ch in text:
        SCREEN.append(ch)  # ce que l'appli affiche
        with c.lock:  # equivalent de _apply_key sans dependre du clavier physique
            c.gen += 1
            c.last_key = time.time()
            c.buf += ch


def wait(c, s):
    time.sleep(s)


FAILS = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if not cond else ""))
    if not cond:
        FAILS.append(name)


cfg = {"live": True, "live_delay": 0.4, "ai_delay": 0.8, "langue": "fr"}

# 1. faute simple corrigee a la pause
SCREEN.clear(); c = make(cfg)
type_(c, "fait le traiteement "); wait(c, 1.0)
check("faute simple corrigee", "".join(SCREEN) == "fait le traitement ", "".join(SCREEN))

# 2. pas de correction tant qu'on tape (pas de pause)
SCREEN.clear(); c = make(cfg)
for w in "je vous envoie les document que vous ".split(" "):
    type_(c, w + " "); time.sleep(0.15)
check("rien pendant la frappe", "".join(SCREEN).startswith("je vous envoie les document"), "".join(SCREEN))
wait(c, 1.0)
check("corrige apres la pause", "les documents" in "".join(SCREEN), "".join(SCREEN))

# 3. l'utilisateur retape pendant la correction -> abandon, pas de texte abime
SCREEN.clear()
slow = lambda t, a, ti: (time.sleep(0.6), t.replace("met", "mais"))[1]
c = make(cfg, slow)
type_(c, "ça marche met ")
time.sleep(1.0)  # niveau 1 passe, l'IA demarre a 0,8 s
type_(c, "comme ")  # frappe pendant l'appel IA
time.sleep(0.7)
check("abandon si frappe pendant l'IA", "".join(SCREEN) == "ça marche met comme ", "".join(SCREEN))

# 4. niveau IA applique apres le niveau local
SCREEN.clear()
c = make(cfg, lambda t, a, ti: t.replace("met", "mais"))
type_(c, "ça marche met comme tu vois "); wait(c, 1.6)
check("IA corrige le sens (met -> mais)", "".join(SCREEN) == "ça marche mais comme tu vois ", "".join(SCREEN))

# 5. annuler la derniere correction
ok = c.undo()
check("Ctrl+Alt+Z annule", ok and "".join(SCREEN) == "ça marche met comme tu vois ", "".join(SCREEN))

# 6. texte juste : jamais touche
SCREEN.clear(); c = make(cfg)
type_(c, "je t'envoie ça ce soir "); wait(c, 1.0)
check("texte juste intact", "".join(SCREEN) == "je t'envoie ça ce soir ", "".join(SCREEN))

# 7. anglais en mode automatique
SCREEN.clear(); c = make(dict(cfg, langue="auto"))
type_(c, "I has send you the file "); wait(c, 1.0)
check("anglais auto", "".join(SCREEN) == "I have sent you the file ", "".join(SCREEN))

# 8. hook non bloquant : verrou pris -> la touche n'attend pas
c = make(cfg)
c.lock.acquire(); t = time.time(); c._handle(ord("A"), 0); dt = time.time() - t; c.lock.release()
check("hook jamais bloque (>50 ms interdit)", dt < 0.05, f"{dt*1000:.0f} ms")

print(f"\n{8 - len(FAILS)}/8 tests OK")
sys.exit(1 if FAILS else 0)
