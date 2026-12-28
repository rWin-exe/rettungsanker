#!/bin/sh
# Installiert ein Paket in einem frischen Container seiner Distribution, benutzt das Programm und entfernt es wieder.
# Aufruf: paket/pruefen.sh PAKET ABBILD, zum Beispiel paket/pruefen.sh out/rettungsanker_2.0.0_amd64.deb debian:stable-slim
set -eu
datei=$(basename "$1") ordner=$(realpath "$(dirname "$1")") abbild=$2 mehr=''

case $datei in
*.deb) holen="apt-get update -qq && apt-get install -qq -y ./$datei" weg="apt-get purge -qq -y rettungsanker" ;;
*.rpm)
    case $abbild in
    *suse*) holen="zypper -q --non-interactive install --allow-unsigned-rpm ./$datei" weg="zypper -q --non-interactive remove rettungsanker" ;;
    almalinux*) holen="dnf install -q -y epel-release && dnf install -q -y ./$datei" weg="dnf remove -q -y rettungsanker" ;;
    *) holen="dnf install -q -y ./$datei" weg="dnf remove -q -y rettungsanker" ;;
    esac ;;
*.pkg.tar.zst) holen="pacman -Syu --noconfirm && pacman -U --noconfirm $datei" weg="pacman -R --noconfirm rettungsanker" ;;
*.xbps)
    holen="mkdir /pakete && cp $datei /pakete && xbps-rindex -a /pakete/$datei && xbps-install -Syu xbps && xbps-install -Sy -R /pakete rettungsanker"
    weg="xbps-remove -y rettungsanker" ;;
*.eopkg) holen="eopkg update-repo && eopkg install -y $datei" weg="eopkg remove -y rettungsanker" ;;
*.pisi)
    # Skripte von Paketen führt ein Dienst aus, und den hat hier noch niemand gestartet. Dem Abbild fehlen Teile des
    # Grundsystems, und pisi holt sie von sich aus in einer Reihenfolge, die nicht aufgeht: Python muss zuerst kommen.
    holen="mkdir -p /run/dbus /run/lock/subsys /run/lock/files.ldb && dbus-uuidgen --ensure && dbus-daemon --system"
    holen="$holen && pisi add-repo -y pisi https://ftp.linux.org.tr/pisilinux/stable2/pisi-index.xml.xz"
    holen="$holen && pisi install -y --ignore-safety python3 && pisi upgrade -y --ignore-safety"
    holen="$holen && pisi install -y --ignore-safety $datei"
    weg="pisi remove -y rettungsanker" ;;
*.gpkg.tar)
    # Die Baupläne aller Pakete liegen in einem eigenen Abbild. Mit diesen Einstellungen gibt es alles fertig übersetzt.
    mehr="--volumes-from $(docker create gentoo/portage:latest)"
    holen="eselect profile set default/linux/amd64/23.0/desktop && getuto > /dev/null 2>&1"
    holen="$holen && printf 'sci-libs/openblas openmp\nx11-misc/xdg-utils gnome\n' > /etc/portage/package.use/pruefung"
    holen="$holen && install -Dt /var/cache/binpkgs/app-misc/rettungsanker $datei && emaint binhost --fix"
    holen="$holen && emerge --quiet --jobs=4 --getbinpkg --usepkg --binpkg-respect-use=y app-misc/rettungsanker"
    weg="CLEAN_DELAY=0 emerge --quiet --unmerge app-misc/rettungsanker" ;;
*.txz)
    # Slackware kennt keine Abhängigkeiten. Hier genügt, was die Befehlszeile braucht; das Paket muss den Rest nennen.
    still="slackpkg -batch=on -default_answer=y"
    holen="$still update gpg && $still update && $still install python3 python-numpy python-pillow aaa_libraries sqlite openssl"
    holen="$holen openblas gcc gcc-gfortran openjpeg libjpeg-turbo libtiff libwebp libdeflate lcms2 freetype harfbuzz graphite2"
    holen="$holen glib2 brotli icu4c libxcb libXau libXdmcp"
    holen="$holen && upgradepkg --install-new $datei | tee /tmp/meldung && grep 'not there.* gtk4 libadwaita' /tmp/meldung"
    weg="removepkg rettungsanker" ;;
*.apk) holen="apk add --allow-untrusted ./$datei" weg="apk del rettungsanker" ;;
*) echo "Zu $datei gibt es keine Paketverwaltung."; exit 1 ;;
esac

# Ohne Bildschirm kommt die Oberfläche genau bis zu dieser Meldung, wenn GTK und libadwaita da und neu genug sind.
fenster="LANGUAGE=de rettungsanker oberflaeche > /tmp/fenster 2>&1 || cat /tmp/fenster; grep -q 'kein Bildschirm' /tmp/fenster"
case $datei in *.txz) fenster=true ;; esac
programm=/opt/rettungsanker/src/rettungsanker
echo "$datei in $abbild"
# shellcheck disable=SC2086                               # mehr sind mehrere Wörter oder keines
docker run --rm -e LC_ALL=C.UTF-8 -v "$ordner:/dateien:ro" $mehr -w /dateien "$abbild" sh -ec "
    $holen
    rettungsanker --version
    rettungsanker --sprache fr --help | grep -q 'Récupérer des fichiers'
    $fenster
    mkdir /tmp/ziel
    rettungsanker ueben --ziel /tmp/ziel
    test \$(stat -c %U:%a $programm/helper.py) = root:755
    PYTHONPATH=/opt/rettungsanker/src python3 -Bc \"from rettungsanker.core.privileges import Access; print(Access().ask('hallo', ''))\"
    $weg
    test ! -e /opt/rettungsanker || { ls -lR /opt/rettungsanker; exit 1; }
    test -z \"\$(find /usr/bin /usr/share -iname '*rettungsanker*')\"
"
