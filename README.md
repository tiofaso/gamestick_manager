# GameStick Manager

A Windows desktop app to view, add and remove games on a **CubeGM Game Stick**, the HDMI retro console that keeps its games on a microSD card.

Copying a ROM to the card is not enough: the game also has to be added to the stick's own lists before it appears in the menu. GameStick Manager updates the files, lists and cover images together. You edit a copy of the card on your PC, then write the changes back when you are ready.

> This is an unofficial project, not affiliated with the maker of the Game Stick. No games are included. Use only games you have the right to use.

## Features

- **Browse** all games by system, with search, sorting, file size and cover preview.
- **Add games**, several at a time. The system is detected from the file, and the app asks when it cannot tell.
- **Zip ROMs automatically** for the systems whose factory games are zipped.
- **Convert PlayStation 1 games** to PBP, a compressed format the stick supports.
- **Find thumbnails online**, six options at a time, or use an image from your PC. They are converted to the stick's format.
- **Remove games** along with their covers and their entries in the game, favorites and recent lists.
- **Read and write the card** with a progress bar and time left. Only the blocks that changed are written, and they are read back to check them.
- **English and Brazilian Portuguese** interface. More languages can be added without changing the code.

### Supported systems

The app lists the systems it finds on your card. It recognizes these:

| System | Folder on the card | File types detected | When added |
|---|---|---|---|
| NES / Famicom | `FC` | `.nes` `.fds` `.unf` | Zipped |
| Super Nintendo | `SFC` | `.sfc` `.smc` `.fig` `.swc` | Zipped |
| Genesis / Mega Drive | `MD` | `.md` `.gen` `.smd` | Zipped |
| Game Boy | `GB` | `.gb` | Zipped |
| Game Boy Color | `GBC` | `.gbc` | Zipped |
| Game Boy Advance | `GBA` | `.gba` | Zipped |
| Atari 2600 / 7800 | `ATARI` | `.a26` `.a78` | Copied as is |
| Arcade | `ARCADE` | `.zip` (you choose the system) | Copied as is |
| PlayStation 1 | `PS` | `.cue` `.bin` `.pbp` `.img` `.iso` `.chd`, or a disc inside `.zip` `.7z` `.rar` | See [PlayStation 1 games](#playstation-1-games) |

A `.zip` containing a single recognized type of ROM is also detected, and is copied as is.

## Requirements

- Windows 10 or 11
- [WSL 2](https://learn.microsoft.com/windows/wsl/install) with **Ubuntu**
- [Python 3](https://www.python.org/downloads/) with Tkinter, which the standard Windows installer includes (developed with Python 3.14)
- [Pillow](https://pypi.org/project/pillow/)
- A microSD card reader
- About **18 GB of free disk space** for an 8 GB card: one untouched backup and one working copy. Reading the card again temporarily needs about 9 GB more.
- An internet connection, only to search for thumbnails

To install WSL with Ubuntu, run this in PowerShell as administrator, then restart the PC:

```powershell
wsl --install -d Ubuntu
```

## Running

In the project folder:

```powershell
python -m pip install -r requirements.txt
python main.py
```

Do not run the app as administrator. It asks for permission only when it needs to access the card.

## How to use

### First time

1. Insert the microSD into the reader. **If Windows asks to format it, click Cancel.**
2. Click **Read card**, choose the drive letter and accept the Windows permission request.
3. Wait for the copy to finish. The game list then appears.

The first read creates `gamestick.img`, your backup, which the app never changes. It then creates `gamestick_work.img`, the working copy where all edits happen. Keep the backup somewhere safe.

### Editing

- **Add games:** choose the files, confirm the list, then pick a thumbnail for each game. If there is a `.png` with the same name next to the ROM, it is used automatically.
- **Remove:** select one or more games and click the button or press `Delete`.
- **Change cover:** select one game and pick a new image.

Shortcuts: `Ctrl+F` goes to the search box and `Ctrl+A` selects every game in the list.

Edits are saved to the working copy right away, so you can close the app and write them to the card later.

### Writing to the card

1. Click **Write to card**, choose the drive letter and accept the permission request.
2. Do not remove the card until the app says it is done.
3. Eject the card and put it back in the Game Stick.

> **Warning:** writing makes the card identical to the working copy. If you have played since the card was last read, your new saves will be lost. To keep them, click **Read card** *before* you start editing. Reading replaces the working copy, so any edits not yet written are discarded.

### PlayStation 1 games

The stick's emulator does not open `.zip` or `.cue` files, so the app converts `.cue`, `.bin`, `.zip`, `.7z` and `.rar` into a single `.PBP`. The result is decompressed and compared with the original disc before it is added.

- If you have a `.cue` and its `.bin` files, select the `.cue`.
- Archives must hold **one disc**. Extract games with several discs and add them one at a time.
- Conversion needs about 3 GB free on the PC and can take a few minutes.
- `.pbp`, `.img`, `.iso` and `.chd` files are copied without conversion. The stick is known to run `.pbp` and `.img`; the other two may not work.
- If a zipped copy of the same game is already in the list, the converted one replaces it and keeps its name, position and cover.

## Building the .exe

```powershell
.\build.bat
```

This installs PyInstaller and creates `dist\GameStickManager.exe`. The PC running it does not need Python, but still needs WSL 2 with Ubuntu.

## Where files are stored

| File | Location |
|---|---|
| `gamestick.img` | Original backup, in the image folder |
| `gamestick_work.img` | Working copy, in the image folder |
| `gamestick_work.pending` | Marker that exists while there are changes not written to the card |
| Settings | `%APPDATA%\GameStickManager\settings.json` |
| Thumbnail index cache | `%LOCALAPPDATA%\GameStickManager\indices` (refreshed after 30 days) |

The image folder is the first of these that already contains an image: the program's folder, its parent folder, or `gamestick` inside your user folder. If there is no image yet, the app uses the `gamestick` folder if it exists, or the program's folder otherwise.

## How it works

```text
 Main window (Windows, Tkinter)
   |
   |-- wsl_bridge.py  <-- JSON lines -->  wsl_agent.py (Ubuntu, root)
   |                                        mounts gamestick_work.img and
   |                                        edits games, covers and lists
   |
   '-- card.py        <-- status file -->  administrator process
                                            reads or writes the microSD
```

- **Editing the image.** Windows cannot easily mount the FAT32 partition inside a raw card image, but Linux can. The app sends `wsl_agent.py` to Ubuntu's Python, which mounts the partition (at offset 4 MiB) in a private mount namespace. Other Ubuntu processes never see the mount, so they cannot keep the image in use.
- **Accessing the card.** Raw access requires administrator rights, so a separate copy of the program does only that job and reports progress through a small file. The window itself never runs elevated.
- **Writing safely.** Before writing, the app checks that the card is the one the image came from. It then locks the volume, compares the card with the image in 4 MiB blocks, writes the ones that differ and verifies them.
- **Thumbnails.** Images come from the [libretro thumbnail library](https://thumbnails.libretro.com), with GitHub as a fallback. Results are ranked by name similarity and converted to 568x284 PNG with 256 colors.

### Files the app changes on the card

| Path | Contents |
|---|---|
| `<SYSTEM>/` | The games of one system |
| `<SYSTEM>/filelist.csv` | The list of games of that system |
| `<SYSTEM>/images/` | Covers, as `.png` files |
| `cubegm/allfiles.lst` | The list of all games |
| `cubegm/favorites.lst`, `cubegm/recent.lst` | Favorites and recently played games |

### Source files

| File | Purpose |
|---|---|
| `main.py` | Entry point |
| `main_window.py` | Main window: list, buttons, settings and background tasks |
| `cover_window.py` | Window to choose a thumbnail |
| `progress_window.py` | Progress of long tasks |
| `ps1_games.py` | PlayStation 1 to PBP conversion |
| `thumbnails.py` | Thumbnail search and image conversion |
| `wsl_bridge.py` | Windows side of the connection to WSL |
| `wsl_agent.py` | Runs inside WSL and edits the image |
| `card.py` | Raw reading and writing of the microSD |
| `common.py` | Shared constants and functions |
| `i18n.py` | Loads the translations |
| `settings.py` | Stores user preferences |
| `locale/` | One gettext `.po` file per language |
| `build.bat` | Builds the `.exe` |

## Adding a language

Translations use standard [GNU gettext](https://www.gnu.org/software/gettext/) `.po` files, which you can edit with [Poedit](https://poedit.net) or any text editor.

1. Copy `locale/en_US` to a folder named after the new language, such as `locale/es_ES`.
2. In `LC_MESSAGES/gamestick.po`, update `Language`, `X-Language-Name` and, if needed, `Plural-Forms` in the header.
3. Translate the `msgstr` lines. Leave `msgid` and placeholders such as `%(game)s` unchanged.
4. Restart the app and choose the language in the **Settings** tab.

There is no need to compile `.mo` files. Messages without a translation appear in English.

## Troubleshooting

| Problem | What to do |
|---|---|
| Windows asks to format the card | Click **Cancel**. Formatting erases the card. |
| "Ubuntu was not found in WSL" | Run `wsl --install -d Ubuntu`, open Ubuntu once to finish the setup and try again. |
| "Ubuntu is still holding the image" | Close the app, run `wsl --shutdown` in PowerShell (this closes your Ubuntu terminals) and open the app again. |
| "The card is being used by another program" | Close any windows open on the card, wait a few minutes and try again. |
| "This is not the card the image came from" | Insert the original card. The app does not clone an image to a different card. |
| A game is shown in red as "file missing" | It is in the list, but its file is not on the card. Remove it, then add it again if you have the file. |
| An Arcade game stopped working after a removal | Some Arcade games use files from another game. Add the removed game again. |

## Limitations

- Works only with cards that have the CubeGM layout. Other Game Stick models may be organized differently.
- Card access works only on Windows.
- Adding a game does not guarantee that it will run: that depends on the stick's emulators and on the ROM.

## License

GameStick Manager is free software, licensed under the [GNU General Public License v3.0](LICENSE). You may use, study, share and modify it. If you distribute it, modified or not, you must make the source code available under the same license.

It comes with no warranty. See the [LICENSE](LICENSE) file for details.
