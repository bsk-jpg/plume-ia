#!/bin/bash
# Usage : ./publier.sh 1.0.1 "description"   (apres avoir mis VERSION = "1.0.1" dans plume.py)
set -e
V=$1; P=/c/Users/USER/AppData/Local/Programs/Python/Python312/python.exe; GH="/c/Program Files/GitHub CLI/gh.exe"
grep -q "VERSION = \"$V\"" plume.py || { echo "Mettre VERSION = \"$V\" dans plume.py"; exit 1; }
$P -m PyInstaller --onefile --noconsole --name PlumeIA --icon plume.ico --add-data "ui.html;." plume.py >/dev/null 2>&1
git add -A && git commit -qm "v$V ${2:-}" || true
git push -q origin main
"$GH" release create "v$V" dist/PlumeIA.exe --title "v$V" --notes "${2:-Mise a jour}"
