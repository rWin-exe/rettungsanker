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

auffrischen() {                                             # manche Oberflächen lesen Menü und Symbole sonst erst nach dem nächsten Anmelden
    if command -v update-desktop-database >/dev/null; then update-desktop-database -q "$daten/applications" || true; fi
    if command -v gtk-update-icon-cache >/dev/null; then gtk-update-icon-cache -qtf "$daten/icons/hicolor" || true; fi
}

case ${1:-} in
--entfernen)
    if [ -L "$befehl" ] && [ "$(readlink -f "$befehl")" = "$ordner/rettungsanker" ]; then rm -f "$befehl"; fi
    rm -f "$menue" "$symbol"
    auffrischen
    echo "Menüeintrag, Symbol und Befehl sind entfernt. Der Programmordner und deine Rettungen bleiben erhalten."
    exit 0 ;;
"") ;;
*)
    echo "Aufruf: ./install.sh [--entfernen]"
    exit 2 ;;
esac

# Paketnamen: Arch, Debian/Ubuntu, Fedora, openSUSE, FreeBSD
if command -v pacman >/dev/null; then system=1 holen="sudo pacman -S --needed"
elif command -v apt >/dev/null; then system=2 holen="sudo apt install"
elif command -v dnf >/dev/null; then system=3 holen="sudo dnf install"
elif command -v zypper >/dev/null; then system=4 holen="sudo zypper install"
elif command -v pkg >/dev/null; then system=5 holen="pkg install"
else system=1 holen=
fi
fehlt=
braucht() {
    shift $((system - 1))
    fehlt="$fehlt $1"
}
if ! command -v python3 >/dev/null; then
    braucht python python3 python3 python3 python3
elif ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    echo "Rettungsanker braucht Python 3.11 oder neuer, installiert ist $(python3 -V)."
    exit 1
fi
py=py$(python3 -c 'import sys; print("%d%d" % sys.version_info[:2])' 2>/dev/null || echo 312)
python3 -c 'import sqlite3' 2>/dev/null || braucht python python3 python3 python3 "$py-sqlite3"
python3 -c 'import numpy' 2>/dev/null || braucht python-numpy python3-numpy python3-numpy python3-numpy "$py-numpy"
python3 -c 'import PIL' 2>/dev/null || braucht python-pillow python3-pil python3-pillow python3-Pillow "$py-pillow"
python3 -c 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk' 2>/dev/null ||
    braucht "python-gobject gtk3" "python3-gi gir1.2-gtk-3.0" "python3-gobject gtk3" "python3-gobject typelib-1_0-Gtk-3_0" "$py-pygobject gtk3"
command -v cc >/dev/null || command -v gcc >/dev/null || command -v clang >/dev/null || braucht gcc "gcc libc6-dev" gcc gcc llvm
command -v pkexec >/dev/null || braucht polkit pkexec polkit polkit polkit
[ "$(uname)" != Linux ] || command -v lsblk >/dev/null || braucht util-linux util-linux util-linux util-linux
if [ -n "$fehlt" ]; then
    echo "Es fehlen noch Programme. Bitte zuerst ausführen:"
    echo "  ${holen:-Mit der Paketverwaltung installieren:}$fehlt"
    exit 1
fi
command -v smartctl >/dev/null || [ -x /usr/sbin/smartctl ] || echo "Hinweis: Ohne das Paket smartmontools fehlen die Eigenangaben der Laufwerke."

case $ordner in *[\"\`\$\\%]*)
    echo "Der Pfad dieses Ordners enthält eines der Zeichen \" \` \$ \\ %. Menüeinträge vertragen das nicht, bitte umbenennen."
    exit 1 ;;
esac
if [ -e "$befehl" ] && [ "$(readlink -f "$befehl")" != "$ordner/rettungsanker" ]; then
    echo "$befehl gehört zu etwas anderem und wird nicht überschrieben."
    exit 1
fi
PYTHONPATH="$ordner/src" python3 -c 'from rettungsanker import native; native.lib()'
mkdir -p "$HOME/.local/bin" "$(dirname "$menue")" "$(dirname "$symbol")"
ln -sfn "$ordner/rettungsanker" "$befehl"
cp "$ordner/daten/$kennung.svg" "$symbol"
awk -v pfad="$ordner/rettungsanker" '/^Exec=/ { print "Exec=\"" pfad "\" oberflaeche"; next } { print }' "$ordner/daten/$kennung.desktop" > "$menue"
auffrischen
echo "Fertig. Rettungsanker steht im Anwendungsmenü unter System."
case ":$PATH:" in
*":$HOME/.local/bin:"*) ;;
*) echo "Damit der Befehl 'rettungsanker' im Terminal funktioniert, muss $HOME/.local/bin im Suchpfad (PATH) stehen." ;;
esac
