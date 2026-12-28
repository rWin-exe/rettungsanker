#!/bin/sh
# Richtet Rettungsanker für den aktuellen Benutzer ein: Menüeintrag, Symbol und Befehl "rettungsanker".
# Administratorrechte sind nicht nötig. Rückgängig machen: ./install.sh --entfernen
# Sets up Rettungsanker for the current user, without administrator rights. To undo this: ./install.sh --uninstall
set -eu
ordner=$(dirname "$(readlink -f "$0")")
kennung=de.rettungsanker.Rettungsanker
daten=${XDG_DATA_HOME:-$HOME/.local/share}
befehl=$HOME/.local/bin/rettungsanker
menue=$daten/applications/$kennung.desktop
symbol=$daten/icons/hicolor/scalable/apps/$kennung.svg

# Sprache wie im Programm: Deutsch auf deutschen Systemen, sonst Englisch
sprache=en
for x in $(printf '%s' "${LANGUAGE:-}" | tr : ' ') "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}"; do
    case $x in
    de | de[_.@]*) sprache=de && break ;;
    en | en[_.@]*) break ;;
    esac
done
sage() {                                                    # sage "deutsch" "englisch"
    if [ $sprache = de ]; then printf '%s\n' "$1"; else printf '%s\n' "$2"; fi
}

auffrischen() {                                             # manche Oberflächen lesen Menü und Symbole sonst erst nach dem nächsten Anmelden
    if command -v update-desktop-database >/dev/null; then update-desktop-database -q "$daten/applications" || true; fi
    if command -v gtk-update-icon-cache >/dev/null; then gtk-update-icon-cache -qtf "$daten/icons/hicolor" || true; fi
}

case ${1:-} in
--entfernen | --uninstall)
    if [ -L "$befehl" ] && [ "$(readlink -f "$befehl")" = "$ordner/rettungsanker" ]; then rm -f "$befehl"; fi
    rm -f "$menue" "$symbol"
    auffrischen
    sage "Menüeintrag, Symbol und Befehl sind entfernt. Der Programmordner und deine Rettungen bleiben erhalten." \
        "Menu entry, icon and command have been removed. The program folder and your recoveries are kept."
    exit 0 ;;
"") ;;
*)
    sage "Aufruf: ./install.sh [--entfernen]" "Usage: ./install.sh [--uninstall]"
    exit 2 ;;
esac

# Paketnamen: Arch, Debian/Ubuntu, Fedora, openSUSE, Solus, Void Linux, FreeBSD
if command -v pacman >/dev/null; then system=1 holen="sudo pacman -S --needed"
elif command -v apt >/dev/null; then system=2 holen="sudo apt install"
elif command -v dnf >/dev/null; then system=3 holen="sudo dnf install"
elif command -v zypper >/dev/null; then system=4 holen="sudo zypper install"
elif command -v eopkg >/dev/null; then system=5 holen="sudo eopkg install"
elif command -v xbps-install >/dev/null; then system=6 holen="sudo xbps-install -S"
elif command -v pkg >/dev/null; then system=7 holen="pkg install"
else system=1 holen=
fi
fehlt=
braucht() {
    shift $((system - 1))
    case "$fehlt " in *" $1 "*) ;; *) fehlt="$fehlt $1" ;; esac
}
daten_mit() (                                               # daten_mit PFAD: Gibt es ihn in einem der Datenordner des Systems?
    IFS=:
    for x in ${XDG_DATA_DIRS:-/usr/local/share:/usr/share}; do if [ -e "$x/$1" ]; then exit 0; fi; done
    exit 1
)
if ! command -v python3 >/dev/null; then
    braucht python python3 python3 python3 python3 python3 python3
elif ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    sage "Rettungsanker braucht Python 3.11 oder neuer, installiert ist $(python3 -V)." "Rettungsanker needs Python 3.11 or later, but $(python3 -V) is installed."
    exit 1
fi
py=py$(python3 -c 'import sys; print("%d%d" % sys.version_info[:2])' 2>/dev/null || echo 312)
python3 -c 'import sqlite3' 2>/dev/null || braucht python python3 python3 python3 python3 python3 "$py-sqlite3"
python3 -c 'import numpy' 2>/dev/null || braucht python-numpy python3-numpy python3-numpy python3-numpy numpy python3-numpy "$py-numpy"
python3 -c 'import PIL' 2>/dev/null || braucht python-pillow python3-pil python3-pillow python3-Pillow python-pillow python3-Pillow "$py-pillow"
python3 -c 'import gi; gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1"); from gi.repository import Adw, Gtk' 2>/dev/null ||
    braucht "python-gobject gtk4 libadwaita" "python3-gi gir1.2-gtk-4.0 gir1.2-adw-1" "python3-gobject gtk4 libadwaita" \
        "python3-gobject typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1" "python-gobject libgtk-4 libadwaita" "python3-gobject gtk4 libadwaita" \
        "$py-pygobject gtk4 libadwaita"
daten_mit icons/Adwaita ||                                  # sonst fehlen im Fenster Symbole
    braucht adwaita-icon-theme adwaita-icon-theme adwaita-icon-theme adwaita-icon-theme adwaita-icon-theme adwaita-icon-theme adwaita-icon-theme
# Probeweise übersetzen, denn manche Systeme liefern gcc ohne Header-Dateien oder ohne Linker aus
echo '#include <stdlib.h>' | "$(command -v cc || command -v gcc || command -v clang || echo false)" -shared -fPIC -o /dev/null -x c - 2>/dev/null ||
    braucht gcc "gcc libc6-dev" gcc gcc "gcc binutils glibc-devel linux-headers" gcc llvm
command -v pkexec >/dev/null || braucht polkit pkexec polkit polkit polkit polkit polkit
[ "$(uname)" != Linux ] || command -v lsblk >/dev/null || braucht util-linux util-linux util-linux util-linux util-linux util-linux
if [ -n "$fehlt" ]; then
    sage "Es fehlen noch Programme. Bitte zuerst ausführen:" "Some programs are missing. Please run this first:"
    echo "  ${holen:-$(sage "Mit der Paketverwaltung installieren:" "Install with the package manager:")}$fehlt"
    exit 1
fi
command -v smartctl >/dev/null || [ -x /usr/sbin/smartctl ] ||
    sage "Hinweis: Ohne das Paket smartmontools fehlen die Eigenangaben der Laufwerke." "Note: Without the package smartmontools, the drives' own health data is missing."

case $ordner in *[\"\`\$\\%]*)
    sage "Der Pfad dieses Ordners enthält eines der Zeichen \" \` \$ \\ %. Menüeinträge vertragen das nicht, bitte umbenennen." \
        "The path of this folder contains one of the characters \" \` \$ \\ %. Menu entries cannot cope with that, please rename it."
    exit 1 ;;
esac
if [ -e "$befehl" ] && [ "$(readlink -f "$befehl")" != "$ordner/rettungsanker" ]; then
    sage "$befehl gehört zu etwas anderem und wird nicht überschrieben." "$befehl belongs to something else and will not be overwritten."
    exit 1
fi
PYTHONPATH="$ordner/src" python3 -c 'from rettungsanker import native; native.lib()'
mkdir -p "$HOME/.local/bin" "$(dirname "$menue")" "$(dirname "$symbol")"
ln -sfn "$ordner/rettungsanker" "$befehl"
cp "$ordner/daten/$kennung.svg" "$symbol"
awk -v pfad="$ordner/rettungsanker" '/^Exec=/ { print "Exec=\"" pfad "\" oberflaeche"; next } { print }' "$ordner/daten/$kennung.desktop" > "$menue"
auffrischen
sage "Fertig. Rettungsanker steht im Anwendungsmenü unter System." "Done. You will find Rettungsanker in the application menu under System."
case ":$PATH:" in
*":$HOME/.local/bin:"*) ;;
*) sage "Damit der Befehl 'rettungsanker' im Terminal funktioniert, muss $HOME/.local/bin im Suchpfad (PATH) stehen." \
    "For the command 'rettungsanker' to work in a terminal, $HOME/.local/bin has to be in the search path (PATH)." ;;
esac
