<p align="center"><img src="daten/de.rettungsanker.Rettungsanker.svg" width="132" alt=""></p>

<h1 align="center">Rettungsanker</h1>

<p align="center"><b>Recovers files from failing hard drives, SSDs, USB sticks and memory cards<br>and repairs damaged files. For Linux and FreeBSD.</b></p>

<p align="center"><a href="README.md"><img src="docs/bilder/sprache-en.svg" height="36" alt="Language: English – auf Deutsch umschalten"></a></p>

<p align="center">
  <img src="docs/bilder/start-en.png" width="49%" alt="Start page with the four tasks: recover, resume, repair and practise">
  <img src="docs/bilder/auswahl-en.png" width="49%" alt="Choosing the files and folders to recover">
</p>

**The old drive is only read and never changed**, and nothing on the target is overwritten. A wizard guides you through the recovery step by step, and everything also works from the command line.

> **Important:** If a hard drive clicks or grinds, switch it off at once. If the data is irreplaceable, ask a data recovery lab first.

## Features

- **Recover:** Choose files and folders, smallest first. Stop at any time and carry on where you left off, even if the drive drops out in between. Dead areas come last, so that a failing drive first gives up everything that is easy to read.
- **Image:** Save a drive that is still readable as a whole. Empty areas take no space on the target. ddrescue mapfiles can be written and read.
- **Diagnose:** The drive's own health data and a read test lead to a clear recommendation.
- **File systems:** NTFS, FAT12/16/32, exFAT and ext2/3/4, even with damaged directories or a destroyed partition table.
- **Deleted or formatted:** Deleted files with their names and folders, deleted partitions, and the file system from before formatting. Without any directory, the search recognises more than 100 file types by their structure, including fragmented files.
- **Repair:** JPEG, PNG, Photoshop, PDF, Word, Excel, PowerPoint, OpenDocument, ZIP, 7z, RAR, WAV, MP4/M4A and text.
- **Use copies:** Fill gaps from identical copies or an old backup.
- **Honest report:** For every file, it says whether it is original, filled in from a copy, repaired or damaged. You can look at it while the recovery is still running.
- **Notifications:** The desktop tells you when a recovery is done or the drive drops out.
- **English, German and 27 more languages,** among them Spanish, French, Italian, Polish, Turkish, Ukrainian, Arabic, Chinese and Japanese. The language follows your system and can be switched on the start page.

## Installation

Download the file for your system from the [page of the latest version](https://github.com/rWin-exe/rettungsanker/releases/latest) and run the command in the folder with your downloads. The package brings in everything the program needs.

| System | File | Install |
|---|---|---|
| Debian 13, Ubuntu 24.04 or later, Linux Mint 22 | `.deb` | `sudo apt install ./rettungsanker_*.deb` |
| Fedora | `.rpm` | `sudo dnf install ./rettungsanker-*.rpm` |
| Red Hat 10, AlmaLinux 10, Rocky Linux 10 | `.rpm` | like Fedora, after enabling the [package source EPEL](https://docs.fedoraproject.org/en-US/epel/getting-started/) |
| openSUSE | `.rpm` | `sudo zypper install --allow-unsigned-rpm ./rettungsanker-*.rpm` |
| Arch Linux, Manjaro | `.pkg.tar.zst` | `sudo pacman -U rettungsanker-*.pkg.tar.zst` |
| Void Linux | `.xbps` | `xbps-rindex -a rettungsanker-*.xbps`, then `sudo xbps-install -R . rettungsanker` |
| Solus | `.eopkg` | `sudo eopkg install rettungsanker-*.eopkg` |
| PisiLinux | `.pisi` | `sudo pisi install rettungsanker-*.pisi` |
| Gentoo | `.gpkg.tar` | [three commands](docs/MANUAL.md#gentoo) |
| Slackware-current | `.txz` | as `root`: `upgradepkg --install-new rettungsanker-*.txz` |
| Alpine Linux | `.apk` | `sudo apk add --allow-untrusted ./rettungsanker-*.apk` |
| FreeBSD 14 and 15 | `.pkg` | as `root`: `pkg install ./rettungsanker-*.pkg` |
| any other, even without administrator rights | `Setup … .run` | make it executable and open it: a [wizard](https://github.com/rWin-exe/installwerk) guides you through the installation |
| live system, or just to try it | `Portable … .tar.gz` | unpack it and start `./rettungsanker` |

You can try everything safely with the exercise on the start page or with `rettungsanker practice`.

<details>
<summary>From the source code, and what the program needs</summary>

```sh
git clone https://github.com/rWin-exe/rettungsanker.git
cd rettungsanker
./install.sh
```

`install.sh` sets up the menu entry and the command for your user. If something is missing, it names the right command for your package manager; with `--get` it runs it as well. `./install.sh --uninstall` removes everything again. Without installation, `./rettungsanker` starts the program.

It needs Python 3.11 or later with numpy 1.26 and Pillow 10 or later, polkit and, for the source code, a C compiler. The window also needs PyGObject, GTK 4.14 and libadwaita 1.5 or later; on older systems the command line works. smartmontools is recommended for the drives' own health data.

Two safeguards are missing on FreeBSD: the additional write protection at device level, which the system does not offer, and the warning if source and target share a USB dock.
</details>

## Command line

```sh
rettungsanker drives
rettungsanker diagnose /dev/sdc --target /run/media/me/Disk
rettungsanker recover "/run/media/me/Disk/Recovery …" --path "Users/*/Documents" --path "**/*.jpg"
rettungsanker repair photo.jpg letter.docx --to repaired
```

`rettungsanker --help` shows all commands.

## Documentation

- [Manual](docs/MANUAL.md): guide, commands, limits and troubleshooting
- [Blueprint](docs/BAUPLAN.md): structure, rules and state of development (in German)
- [Changes](CHANGELOG.md) (in German)

Run the tests with `python3 -m unittest discover -s tests`.

## Licence

[MIT-0](LICENSE): You may use, change and share the program freely, even without attribution. There is no warranty, not for recovered or lost data either.
