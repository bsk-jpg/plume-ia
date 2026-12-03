# Plume IA

Corrige ou reformule **avec ton ton** le texte selectionne, dans n'importe quelle appli Windows (Opera, Chrome, Outlook, Teams, WhatsApp, Word...).

| Raccourci | Action |
|---|---|
| `Ctrl+Alt+K` | Corriger (orthographe, grammaire, ponctuation) sans toucher au style |
| `Ctrl+Alt+J` | Reformuler avec ton ton |
| `Ctrl+Alt+P` | Parametres |

Rien de selectionne = tout le champ est pris. `Ctrl+Z` annule.

## Installation
1. Telecharger `PlumeIA.exe` dans [Releases](../../releases/latest) et le placer par ex. dans `%LOCALAPPDATA%\PlumeIA\`.
2. Le lancer : les parametres s'ouvrent, coller une cle API (Gemini gratuite : https://aistudio.google.com/apikey, ou Anthropic / OpenAI), cliquer *Tester la cle* puis *Enregistrer*.
3. Remplir *Mon ton* et coller 3-5 de tes messages en exemples.

Config : `%APPDATA%\PlumeIA\config.json` (la cle reste sur le PC).

## Mises a jour
Au demarrage, l'appli verifie la derniere release GitHub et propose de s'installer.
Publier une version : changer `VERSION` dans `plume.py`, puis `git tag vX.Y.Z && git push --tags` -> GitHub Actions compile l'exe et cree la release.
