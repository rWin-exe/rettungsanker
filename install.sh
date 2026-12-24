#!/bin/sh
# Richtet Rettungsanker für den aktuellen Benutzer ein: Menüeintrag, Symbol und Befehl "rettungsanker".
# Administratorrechte sind nicht nötig. Rückgängig machen: ./install.sh --entfernen
set -eu
ordner=$(dirname "$(readlink -f "$0")")
kennung=de.rettungsanker.Rettungsanker
daten=${XDG_DATA_HOME:-$HOME/.local/share}
befehl=$HOME/.local/bin/rettungsanker
menue=$daten/applications/$kennung.desktop
symbol=$daten/icons/hicolor/scalable/apps/$kennung.svg

if [ "${1:-}" = "--entfernen" ]; then
    rm -f "$befehl" "$menue" "$symbol"
    echo "Menüeintrag, Symbol und Befehl sind entfernt. Der Programmordner und deine Rettungen bleiben erhalten."
    exit 0
fi

fehlt=
python3 -c 'import numpy' 2>/dev/null || fehlt="$fehlt python-numpy"
python3 -c 'import PIL' 2>/dev/null || fehlt="$fehlt python-pillow"
python3 -c 'import gi; gi.require_version("Gtk", "3.0")' 2>/dev/null || fehlt="$fehlt python-gobject gtk3"
command -v cc >/dev/null || command -v gcc >/dev/null || fehlt="$fehlt gcc"
command -v lsblk >/dev/null || fehlt="$fehlt util-linux"
command -v pkexec >/dev/null || fehlt="$fehlt polkit"
command -v smartctl >/dev/null || echo "Hinweis: Ohne smartmontools fehlen die Eigenangaben der Laufwerke (sudo pacman -S smartmontools)."
if [ -n "$fehlt" ]; then
    echo "Es fehlen Programme. Bitte zuerst ausführen: sudo pacman -S$fehlt"
    exit 1
fi

if [ -e "$befehl" ] && [ "$(readlink -f "$befehl")" != "$ordner/rettungsanker" ]; then
    echo "$befehl gehört zu etwas anderem und wird nicht überschrieben."
    exit 1
fi
"$ordner/rettungsanker" --version >/dev/null
PYTHONPATH="$ordner/src" python3 -c 'from rettungsanker import native; native.lib()'
mkdir -p "$HOME/.local/bin" "$(dirname "$menue")" "$(dirname "$symbol")"
ln -sfn "$ordner/rettungsanker" "$befehl"
cp "$ordner/daten/$kennung.svg" "$symbol"
cat > "$menue" <<ENDE
[Desktop Entry]
Type=Application
Name=Rettungsanker
GenericName=Datenrettung
Comment=Dateien von defekten Laufwerken retten und beschädigte Dateien reparieren
Exec="$ordner/rettungsanker"
Icon=$kennung
Categories=System;Utility;
Keywords=Datenrettung;Wiederherstellen;Festplatte;SSD;USB;gelöscht;reparieren;
StartupNotify=true
StartupWMClass=$kennung
ENDE
echo "Fertig. Rettungsanker steht im Anwendungsmenü unter System."
