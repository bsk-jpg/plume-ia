"""Banc d'essai qualite : phrases reelles avec fautes -> correction attendue.
Mesure : exactes, partielles, et surtout DEGATS (Plume a introduit une erreur dans un mot juste).
Usage : python tests/eval_corpus.py [local|ai]"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CORPUS = [
    # (texte tape, attendu)
    ("je vous envoie les document que vous m avez demander hier", "je vous envoie les documents que vous m'avez demandé hier"),
    ("fait le traiteement de ce dossier", "fais le traitement de ce dossier"),
    ("il corrige pas corectement", "il corrige pas correctement"),
    ("je lence une manipulation de connection à distence", "je lance une manipulation de connexion à distance"),
    ("tu a raison", "tu as raison"),
    ("tu a résons", "tu as raison"),
    ("regarde les phrase comment ils sont remplis de faute", "regarde les phrases comment elles sont remplies de fautes"),
    ("tu a bien vus qu'il marche pas tres bien", "tu as bien vu qu'il marche pas très bien"),
    ("ça marche met comme tu peux le voir le mot et faux", "ça marche mais comme tu peux le voir le mot est faux"),
    ("il faut qu'il soit apres sans claude", "il faut qu'il soit après sans claude"),
    ("sinon ca va couter cher", "sinon ça va coûter cher"),
    ("faut faire quelque choses pour remedier a ca", "faut faire quelque chose pour remédier à ça"),
    ("je ne sais ou sait pas comment faire", "je ne sais pas comment faire"),
    ("pk tu la appeler plume", "pourquoi tu l'as appelée plume"),
    ("je la vois pas sur mon bureau", "je la vois pas sur mon bureau"),
    ("il se trompe tjr", "il se trompe toujours"),
    ("ou est l'app", "où est l'app"),
    ("je veux qu'elle soit rapide", "je veux qu'elle soit rapide"),
    ("merci de me transmettre les relevés bancaire du mois de octobre", "merci de me transmettre les relevés bancaires du mois d'octobre"),
    ("la declaration de TVA a été déposer hier", "la déclaration de TVA a été déposée hier"),
    ("nous avons bien reçu vos facture", "nous avons bien reçu vos factures"),
    ("pouvez vous me confirmer le montant", "pouvez-vous me confirmer le montant"),
    ("je reviens vers vous des que possible", "je reviens vers vous dès que possible"),
    ("ces un bon resultat pour la société", "c'est un bon résultat pour la société"),
    ("on a envoyer le bilan au client", "on a envoyé le bilan au client"),
    ("les piece justificative sont manquante", "les pièces justificatives sont manquantes"),
    ("j'ai besoin de sa pour demain", "j'ai besoin de ça pour demain"),
    ("il on oublié de payer la facture", "ils ont oublié de payer la facture"),
    ("je suis aller a la banque", "je suis allé à la banque"),
    ("Pennylane et Exaco sont a jour", "Pennylane et Exaco sont à jour"),
    ("I has send you the documents yesterday", "I have sent you the documents yesterday"),
    ("plese check the invoice and let me now", "please check the invoice and let me know"),
    ("their is a mistake in the balance sheet", "there is a mistake in the balance sheet"),
    ("Bonjour Zakaria, le dossier est pret", "Bonjour Zakaria, le dossier est prêt"),
    ("je t'envoie ça ce soir", "je t'envoie ça ce soir"),
]


def norm(s):
    return " ".join(s.replace("’", "'").split()).strip(" .!?").lower()


def words(s):
    return norm(s).split()


def run(mode):
    import plume
    cfg = plume.load_cfg()
    if mode == "local":
        cfg = dict(cfg, provider="local")
    exact = dmg = 0
    rows = []
    t0 = time.time()
    for src, want in CORPUS:
        try:
            got = plume.ai_correct(src, "test", "eval", cfg)
        except Exception as e:
            got = f"<erreur {e}>"
        ok = norm(got) == norm(want)
        # degat = un mot qui etait juste dans la source ET dans l'attendu a ete change
        sw, ww, gw = set(words(src)), set(words(want)), set(words(got))
        damaged = sorted((sw & ww) - gw)
        exact += ok
        dmg += bool(damaged)
        rows.append((ok, src, got, damaged))
    dt = (time.time() - t0) / len(CORPUS)
    for ok, src, got, damaged in rows:
        print(("OK  " if ok else "--  ") + src + "\n      -> " + got + (f"   DEGAT {damaged}" if damaged else ""))
    print(f"\n[{mode}] exactes {exact}/{len(CORPUS)} | phrases abimees {dmg} | {dt*1000:.0f} ms/phrase")
    return exact, dmg


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "local")
