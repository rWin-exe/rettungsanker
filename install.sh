#!/bin/sh
# Richtet Rettungsanker für den aktuellen Benutzer ein: Menüeintrag, Symbol und Befehl "rettungsanker".
# Administratorrechte sind nicht nötig. Rückgängig machen: ./install.sh --entfernen
# Nur nachsehen, was dem System noch fehlt: --pruefen. Es gleich über die Paketverwaltung holen: --holen
# Sets up Rettungsanker for the current user, without administrator rights. To undo this: ./install.sh --uninstall
# Only check what the system lacks: --check. Get it with the package manager: --get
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

was=einrichten
case ${1:-} in
--entfernen | --uninstall)
    if [ -L "$befehl" ] && [ "$(readlink -f "$befehl")" = "$ordner/rettungsanker" ]; then rm -f "$befehl"; fi
    rm -f "$menue" "$symbol"
    auffrischen
    sage "Menüeintrag, Symbol und Befehl sind entfernt. Der Programmordner und deine Rettungen bleiben erhalten." \
        "Menu entry, icon and command have been removed. The program folder and your recoveries are kept."
    exit 0 ;;
--pruefen | --check) was=pruefen ;;
--holen | --get) was=holen ;;
"") ;;
*)
    sage "Aufruf: ./install.sh [--pruefen|--holen|--entfernen]" "Usage: ./install.sh [--check|--get|--uninstall]"
    exit 2 ;;
esac

# Wie die Pakete heißen. Viele Namen sind überall gleich.
fenster="gtk4 libadwaita" symbole=adwaita-icon-theme compiler=gcc rechte=polkit laufwerke=util-linux sqlite='' vorher='' quelle=''
if command -v apt; then
    holen="apt install" still="apt-get install -y" vorher="apt-get update -q"
    python=python3 numpy=python3-numpy pillow=python3-pil fenster="python3-gi gir1.2-gtk-4.0 gir1.2-adw-1" compiler="gcc libc6-dev" rechte=pkexec
elif command -v zypper; then
    holen="zypper install" still="zypper --non-interactive install"
    python=python3 numpy=python3-numpy pillow=python3-Pillow fenster="python3-gobject typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1" rechte=pkexec
elif command -v dnf; then
    holen="dnf install" still="dnf install -y" python=python3 numpy=python3-numpy pillow=python3-pillow fenster="python3-gobject $fenster"
    # Red Hat und seine Verwandten haben Pillow nur in der Zusatzquelle EPEL. Unter Fedora bleibt %rhel stehen.
    case $(rpm -E %rhel 2>/dev/null) in [0-9]*)
        rpm -q epel-release || quelle="https://dl.fedoraproject.org/pub/epel/epel-release-latest-$(rpm -E %rhel).noarch.rpm" ;;
    esac
elif command -v eopkg; then
    holen="eopkg install" still="eopkg install -y" python=python3 numpy=numpy pillow=python-pillow fenster="python-gobject gobject-introspection libgtk-4 libadwaita"
    compiler="gcc binutils glibc-devel linux-headers"
elif command -v pisi; then
    holen="pisi install" still="pisi install -y" python=python3 numpy=python3-numpy pillow=python3-pillow fenster="python3-pygobject3 $fenster"
    symbole=icon-theme-adwaita compiler="gcc binutils glibc-devel linux-headers"
elif command -v xbps-install; then
    holen="xbps-install -S" still="xbps-install -Sy" python=python3 numpy=python3-numpy pillow=python3-Pillow fenster="python3-gobject $fenster"
elif command -v apk; then
    holen="apk add" still="apk add" python=python3 numpy=py3-numpy pillow=py3-pillow fenster="py3-gobject3 gtk4.0 libadwaita" compiler="gcc musl-dev" laufwerke=lsblk
elif command -v emerge; then
    holen="emerge --noreplace" still="emerge --noreplace --quiet" python=dev-lang/python numpy=dev-python/numpy pillow=dev-python/pillow
    fenster="dev-python/pygobject gui-libs/gtk gui-libs/libadwaita" symbole=x11-themes/adwaita-icon-theme compiler=sys-devel/gcc rechte=sys-auth/polkit laufwerke=sys-apps/util-linux
elif command -v slackpkg; then
    holen="slackpkg install" still="slackpkg -batch=on -default_answer=y install" python=python3 numpy=python-numpy pillow=python-pillow fenster="pygobject3 $fenster"
elif command -v pacman; then                                # zuletzt, denn unter Debian heißt auch ein Spiel so
    holen="pacman -S --needed" still="pacman -S --needed --noconfirm" python=python numpy=python-numpy pillow=python-pillow fenster="python-gobject $fenster"
elif command -v pkg; then
    py=py$(python3 -c 'import sys; print("%d%d" % sys.version_info[:2])' 2>/dev/null || echo 312)
    holen="pkg install" still="pkg install -y" python=python3 sqlite=$py-sqlite3 numpy=$py-numpy pillow=$py-pillow fenster="$py-pygobject $fenster" compiler=llvm
else
    holen='' still='' python=python3 numpy=numpy pillow=Pillow fenster="PyGObject $fenster"
fi >/dev/null

fehlt=
braucht() { case "$fehlt " in *" $1 "*) ;; *) fehlt="$fehlt $1" ;; esac; }
gibt_es() { python3 -P -c "$@" 2>/dev/null; }
daten_mit() (                                               # daten_mit PFAD: Gibt es ihn in einem der Datenordner des Systems?
    IFS=:
    for x in ${XDG_DATA_DIRS:-/usr/local/share:/usr/share}; do if [ -e "$x/$1" ]; then exit 0; fi; done
    exit 1
)
if ! command -v python3 >/dev/null; then braucht "$python"
elif ! gibt_es 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    sage "Rettungsanker braucht Python 3.11 oder neuer, installiert ist $(python3 -V)." "Rettungsanker needs Python 3.11 or later, but $(python3 -V) is installed."
    exit 1
fi
gibt_es 'import sqlite3' || braucht "${sqlite:-$python}"
gibt_es 'import numpy' || braucht "$numpy"
gibt_es 'import PIL' || braucht "$pillow"
gibt_es 'import gi; gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1"); from gi.repository import Adw, Gtk' || braucht "$fenster"
daten_mit icons/Adwaita || braucht "$symbole"                 # sonst fehlen im Fenster Symbole
# Probeweise übersetzen, denn manche Systeme liefern gcc ohne Header-Dateien oder ohne Linker aus
gibt_es 'import ctypes, sys; ctypes.CDLL(sys.argv[1])' "$ordner/src/rettungsanker/native/_rettung.so" ||
    echo '#include <stdlib.h>' | "$(command -v cc || command -v gcc || command -v clang || echo false)" -shared -fPIC -o /dev/null -x c - 2>/dev/null ||
    braucht "$compiler"
command -v pkexec >/dev/null || braucht "$rechte"
[ "$(uname)" != Linux ] || command -v lsblk >/dev/null || braucht "$laufwerke"
if [ -n "$fehlt" ] && [ $was = holen ]; then
    befehl="${vorher:+$vorher && }${quelle:+$still $quelle && }$still$fehlt"
    if [ -z "$still" ]; then exit 1
    elif [ "$(id -u)" = 0 ]; then sh -c "$befehl"
    else pkexec sh -c "$befehl"; fi
    exec "$0" --pruefen
elif [ -n "$fehlt" ]; then
    sage "Es fehlen noch Programme. Bitte zuerst ausführen:" "Some programs are missing. Please run this first:"
    if [ -z "$holen" ]; then sage "  Mit der Paketverwaltung installieren:$fehlt" "  Install with the package manager:$fehlt"
    elif [ "$(uname)" = Linux ]; then
        if [ -n "$quelle" ]; then echo "  sudo $holen $quelle"; fi
        echo "  sudo $holen$fehlt"
    else echo "  $holen$fehlt"; fi
    exit 1
fi
[ $was = einrichten ] || exit 0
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
PYTHONPATH="$ordner/src" python3 -P -c 'from rettungsanker import native; native.lib()'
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
