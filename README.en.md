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

- **Recover:** Choose files and folders, smallest first. Stop at any time and carry on where you left off, even if the drive drops out in between. If the drive has 512-byte sectors, they are tried one by one in unreadable 4 KB blocks.
- **Image:** Save a drive that is still readable as a whole. Empty areas take no space on the target. ddrescue mapfiles can be written and read.
- **Diagnose:** The drive's own health data and a read test lead to a clear recommendation.
- **File systems:** NTFS, FAT12/16/32, exFAT and ext2/3/4, even with damaged directories or a destroyed partition table.
- **Deleted files:** With their names and folders on NTFS, FAT and exFAT. Without any directory, the search recognises 13 file types by their structure, even in deleted partitions.
- **Repair:** JPEG, PNG, Photoshop, PDF, Word, Excel, PowerPoint, OpenDocument, ZIP, 7z, RAR, WAV, MP4/M4A and text.
- **Use copies:** Fill gaps from identical copies or an old backup.
- **Honest report:** For every file, it says whether it is original, filled in from a copy, repaired or damaged.
- **English and German:** The language follows your system and can be switched on the start page.

## Installation

```sh
git clone https://github.com/rWin-exe/rettungsanker.git
cd rettungsanker
./install.sh
```

`install.sh` sets up the menu entry and the command for your user. If something is missing, it names the right command for Arch, Debian, Ubuntu, Fedora, openSUSE, Solus, Void Linux or FreeBSD. `./install.sh --uninstall` removes everything again.

It also works without installation:

```sh
./rettungsanker             # open the window
./rettungsanker practice    # practise safely on an artificially damaged drive
```

<details>
<summary>Requirements</summary>

Python 3.11 or later with numpy 1.26 and Pillow 10 or later, a C compiler and polkit. The window also needs PyGObject, GTK 4.14 and libadwaita 1.5 or later, as included in Ubuntu 24.04, Debian 13 and Fedora 40; on older systems the command line works. smartmontools is recommended for the drives' own health data. Everything comes from the package manager.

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
