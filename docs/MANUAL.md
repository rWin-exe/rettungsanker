# Manual

<p><a href="HANDBUCH.md"><img src="bilder/sprache-en.svg" height="36" alt="Language: English – auf Deutsch umschalten"></a></p>

## The most important things first

- **Do not let anything repair, format or check the drive** before the files are recovered – not even Windows.
- **If a hard drive clicks or grinds**, switch it off at once. Only a lab can help then.
- **If the data is irreplaceable**, ask a lab first. Every hour of operation can damage a failing drive further.
- You need a **second drive** with about twice as much free space as the size of the files, preferably formatted with exFAT, NTFS or ext4 (FAT32 stops at 4 GB). It should not be in the same USB dock: if the failing drive hangs, the whole dock often resets.

It is best to go through the exercise once (“Practise first”). Nothing can go wrong there.

**Do not install anything on the drive you want to recover.** If files were deleted on it, even that could overwrite them. If it is the drive with your system, start a live system from a USB stick and use the archive there (`Rettungsanker-Portable-…`).

## Recovering files

1. **Select the drive.** Failing drives sometimes only appear after a minute.
2. **Choose the target.** The program creates a new folder `Recovery …` there. If a target is unsuitable, the reason is given.
3. **Wait for the diagnosis.** You are asked for a password once, because reading a drive directly needs administrator rights.
4. **Choose how to proceed.** The recommendation depends on the condition:
   - *Choose files and folders* if the damage is scattered: better a few important files than everything.
   - *Save the whole drive* as long as it can still be read well. After that you no longer need the old drive. Empty areas take no space on the target.
   - *Search for deleted or lost files* if files were deleted, after formatting, or if there is no readable directory. This also finds earlier file systems.
5. **Select and start.** “Suggest personal files” ticks desktop, documents, pictures and so on. Several partitions, such as C: and D:, are recovered one after the other: you can change the partition at the top left, and from the second one on, each gets its own folder in the results, for example `Partition 4 (Data)`. With the keyboard: the space bar ticks, the right and left arrows expand and collapse, and letters jump to the next matching name.
6. **Let it run.** The computer does not go to sleep in the meantime. You can stop at any time. The old drive is write-protected until it is next plugged in. If it drops out, the program waits up to 15 minutes for it to come back. You do not have to sit and watch: the desktop tells you when the recovery is done or the drive needs help. Finished files are in place after a few seconds, and “View report” shows how things stand along the way.

At the end, the recovery folder contains:

| Folder | Content |
|---|---|
| `1_Complete` | files that match the original byte for byte |
| `2_Repaired` | usable versions; part of them is calculated or filled in from copies |
| `3_Damaged` | raw versions with gaps (zeros), and finds whose content is provably no longer right. Please keep them in case more can be read later |
| `REPORT.html` | all files with their state, searchable |

With deleted files, finds of the search and earlier file systems, the space may have been used for something else in the meantime. The program therefore checks their content. The same applies when only an older record remains of where a file is stored. Whatever can be neither confirmed nor ruled out is called “uncertain” in the report and lies with the complete files: please take a look at it. If a folder listing is unreadable on ext2, ext3 or ext4, its files go to the folder “Name unreadable”, with their former names where possible.

**Then copy the important files to a second drive.** You may move the whole recovery folder; it can be resumed in its new place, too. If you recovered from an image file next to it, it is best to move that along.

## Recovering more

- **Deleted files:** When choosing files, under “Deleted files…”, with their names and folders, even if the whole folder was deleted. On NTFS, FAT and exFAT they are still in the directory; on ext3 and ext4 they are in the journal, which only knows the latest changes: every hour counts there. ext2 has none. The report says if their space has already been reused, which means the content has probably been overwritten.
- **Searching for lost files:** This covers everything that does not belong to an existing file, including deleted and unreadable partitions. The search recognises more than 100 file types by their structure and puts fragmented files back together if whatever lies in between belongs to other finds. The results are in `Without directory`, sorted by type and year; the time a picture was taken and titles from the content become the name. On the command line, `--everywhere` adds the existing files and `--partition` narrows the search.
- **After formatting:** Quick formatting leaves almost everything of NTFS, FAT, exFAT and ext in place until new files get there. The search collects these remains. If it finds an earlier file system, that then appears among the partitions (“Look at earlier file systems”, `files` on the command line), and its files can be chosen with their names and folders like any others. If the main folder has been overwritten, the topmost folders are named after a number; everything below is right. If ext was formatted with ext again, the names are usually gone, because the new one puts its administrative data exactly on top of the old; then only what the search recognises by its content helps. Deleted partitions usually appear there at once, without any search.
- **Dead areas:** A broken read head or a scratch often makes many gigabytes in a row unreadable. The program therefore reads everything else first, then the edges of such areas, and only goes inside if samples find something readable there. Whatever was left out is listed in the report. “Read left-out error zones anyway” or `--thorough` makes up for it; this can take days and strains the drive.
- **Trying the bad spots again:** On SSDs that have been without power for a long time, some spots only come back after several attempts. If the drive has 512-byte sectors, they are also tried one by one in failed 4 KB blocks; only the truly unreadable ones remain gaps.
- **Comparing with an old backup:** Finds copies of the same files, even under a different name, and uses them to fill gaps. Places where the copy contains only zeros do not count as proof: they might be missing there as well. What has been filled in once is kept, even if the backup is no longer connected later.
- **Using an existing ddrescue image:** An image made by `ddrescue` can be opened with its mapfile (`--map /path/image.mapfile`). Only areas marked `+` in the mapfile count as read; gaps are never treated as zeros, not even when resuming later. If a mapfile lies next to the image, the program points it out; in the window it asks whether to use it, and `Open image with mapfile…` lets you pick one explicitly. Conversely, `image --file` writes a mapfile next to the image that ddrescue can read as well. Until the image is complete, its name ends in `.part`.
- **Repairing individual files:** On the start page. The original stays unchanged, the repaired version is placed next to it.

## What “repaired” means

Nobody can bring back what is lost. The program saves everything readable after a gap and estimates the rest so that the file can be used again. The report states the estimated share. For contracts and certificates, get a new copy if in doubt.

| File type | What happens |
|---|---|
| JPEG | Parts of the picture after the gap are moved to the right place, the brightness is matched and the rest is blended over. Intact parts stay unchanged. If the header is missing, the header of a similar photo from the same folder often helps. |
| PNG | Rows of the picture are calculated as far as possible. Colours may be off after the gap. |
| Photoshop | Layers, masks and the merged picture are filled in row by row from neighbouring rows and the other colour channels. |
| PDF | Rebuilt structure; texts and pictures before and after the gap are kept. Damaged fonts are replaced by a standard font. |
| Word, Excel, OpenDocument | Text up to the gap; whatever is readable after it is appended. Missing parts are marked with […]. |
| ZIP | All intact files in it; damaged ones are repaired individually. |
| 7z, RAR | All files whose checksum matches are saved as a ZIP (needs the program 7z). |
| WAV | Dropouts are bridged so that they are hard to hear. |
| MP4, M4A | A destroyed start of the file is replaced, broken pieces of audio become silence. |
| Text, source code | Missing parts are marked. |

## Command line

SOURCE is a drive, an image file or an existing recovery folder.

```sh
rettungsanker drives
rettungsanker diagnose /dev/sdc --target /run/media/me/Disk
rettungsanker files    "…/Recovery …" "Users/me"
rettungsanker recover  "…/Recovery …" --path "Users/*/Documents" --path "**/*.jpg"
rettungsanker resume   "…/Recovery …"
rettungsanker reread   "…/Recovery …" --path "Users/me/Documents/letter.docx" --minutes 60
rettungsanker image    /dev/sdc --target /run/media/me/Disk --file /run/media/me/Disk/drive.img
rettungsanker recover  /run/media/me/Disk/drive.img --target /run/media/me/Target --map /run/media/me/Disk/drive.mapfile
rettungsanker search   /dev/sdc --target /run/media/me/Disk --type jpg,png,pdf
rettungsanker deleted  "…/Recovery …" --path "*.docx"
rettungsanker finish   "…/Recovery …" --copies /run/media/me/OldBackup
rettungsanker report   "…/Recovery …" --json
rettungsanker repair   photo.jpg letter.docx --to repaired
rettungsanker check    *.png *.zip
```

`Ctrl+C` stops and saves your progress; `resume` also continues a search or an image, including the image file given with `--file`. `report` also works while a recovery is running and changes nothing. When a longer task ends or the drive drops out, the desktop tells you, except with `--no-notifications`. `--map` applies to an image file and takes over the states from a ddrescue mapfile. `report --json` or `--csv` prints the file list in machine-readable form, with a SHA-256 for every result file that exists. `**` stands for any number of folders. `rettungsanker COMMAND --help` explains all options.

## Language

The program follows your system. You can switch at the bottom left of the start page: to German, to English or, with the language symbol next to them, to one of 27 other languages. This then also applies to the command line and the next time you start the program. `--language fr` changes a single call only, and `--help` lists all codes. If your system's language is not available here, the program speaks English.

Commands and options have a German and an English name, for example `retten --ziel` and `recover --target`. Both always work, so scripts run everywhere. A recovery folder keeps the names of the language it was created in, even if you resume it in another one later. In the other languages, commands and folders have the same names as in English. Notes on individual files that are already in the report stay in the earlier language as well.

German and English are the main languages. The others are machine-translated and have not yet been checked by native speakers. Improvements are welcome: each language is one file in `src/rettungsanker/languages`, with the German text on the left and the translation on the right.

## Limits

- **Drives that are electronically or mechanically dead** cannot be read by any program.
- **Encrypted partitions** (BitLocker, LUKS) are recognised but not unlocked. Save the whole drive as an image and unlock the image read-only outside the program with `cryptsetup` or `dislocker`.
- **Partial damage:** The program reads in 4 KB blocks. If a block fails, the retry rounds also try its eight 512-byte sectors one by one. Only the truly unreadable sectors remain gaps, and small files lying only in the same block no longer count as damaged by mistake. This mainly helps with older drives: almost all hard drives since 2011 store data in 4096-byte sectors, so the whole block always fails. If the drive says so, or if it shows after a few attempts, this fine reading is skipped, because every failed attempt strains a failing drive. With `--retries 0` it is skipped entirely. When exporting a whole image, partially read blocks still count as gaps in the 4 KB grid; their readable sectors remain in the recovered files.
- **Files that only exist online** (OneDrive, iCloud, Dropbox): the drive merely holds placeholders for them. The report calls them “online only”; you get their content from the provider. Whatever Windows had downloaded is recovered as usual.
- **Not supported yet:** Btrfs, XFS, ZFS, UFS, APFS, HFS+, LVM, RAID, Windows Storage Spaces, system files compressed by Windows (CompactOS), shadow copies, Photoshop PSB, interlaced PNGs, encrypted PDFs. HEIC files cannot be repaired, and progressive JPEGs are only repaired in a simple way.
- **SQLite databases** (for example from browsers, messengers and photo managers) are not repaired. The program `sqlite3` from [sqlite.org](https://sqlite.org/download.html) usually gets everything readable out of the raw version in `3_Damaged`: `sqlite3 broken.sqlite .recover | sqlite3 new.sqlite`. Whatever cannot be assigned to a table ends up in `lost_and_found`. Some packages lack `.recover`, for example the one in Ubuntu 24.04.
- **On FreeBSD** there is no additional write protection at device level (please do not mount the drive during the recovery) and no warning about a shared USB dock.
- **The search without a directory** knows neither names nor folders, unless an earlier file system still has them. Fragmented files do not always work out: if a piece lies before the start, or if there is something in between that cannot be recognised, the rest is lost.
- **Deleted files on ext3 and ext4** only stay in the journal until newer changes overwrite them. After that, and on ext2, only the search helps.
- **Deleted files on SSDs** are usually gone for good within minutes (TRIM).

## If something goes wrong

| Message | Solution |
|---|---|
| The drive is missing from the list | Change the cable, port or USB adapter and wait a minute |
| “Source and target share the same USB dock” | Plug one of them into a different port |
| “The drive has stopped responding” | Unplug it, let it cool down and plug it back in. After more than 15 minutes, use “Resume a recovery” |
| “The drive is still mounted” | Unmount it. Many systems open connected drives by themselves and could then write to them |
| “The content of the connected drive differs from the one used in this session” | It is a different drive. Many USB adapters report the same name for every drive |
| “The target is full” | Free up some space and resume, or copy the recovery folder to a larger drive and resume there |
| “Stopped to be safe: new errors have occurred on the target drive …” | The target itself is failing. Copy the recovery folder to a different drive and resume there |
| “The graphical interface needs GTK 4 and libadwaita” | Run the command it names. With a package for your distribution this cannot happen |

What exactly happened is recorded in `recovery.log` in the recovery folder.

## Installing and updating

Which file belongs to which system is listed in the [overview](../README.en.md#installation). Install a new version over the old one in the same way; recoveries you have started continue with it. If you had set up the program with `install.sh` so far, run `./install.sh --uninstall` in its folder first, otherwise the old version keeps starting. There are separate files for ARM processors (`arm64` or `aarch64`, for Gentoo the ones ending in `-2`). `sha256sum -c SHA256SUMS --ignore-missing` shows whether a file has arrived intact.

The packages put the program into `/opt/rettungsanker` (FreeBSD: `/usr/local/lib/rettungsanker`). Only the administrator can change it there, including the small helper program that opens drives for reading after you enter your password. An installation in your own user folder lacks this protection.

### Gentoo

Portage only installs ready-made packages from its own folder:

```sh
sudo install -Dt /var/cache/binpkgs/app-misc/rettungsanker rettungsanker-*-1.gpkg.tar
sudo emaint binhost --fix
sudo emerge --usepkg app-misc/rettungsanker
```

After that, Portage mentions with every system update that it knows no build recipe for this package. That is only a note.

### Slackware

This means Slackware-current; the Python of Slackware 15.0 is too old. If something is missing, the package says so during installation. With a full installation, as Slackware recommends it, everything is there.

### Wizard

Linux does not simply run downloaded files, you have to allow it once:

```sh
chmod +x Rettungsanker-Setup-*.run
./Rettungsanker-Setup-*.run
```

The wizard speaks the same languages as the program and installs for you only or for everyone. If you like, it gets missing programs through the package manager. If that does not work, Rettungsanker names the missing command when it starts. You can remove it with a right click on its entry in the application menu or with `./Rettungsanker-Setup-….run --uninstall`.
