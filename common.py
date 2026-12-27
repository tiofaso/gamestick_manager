"""Constants and small functions shared by several files."""
import os
import sys
import time
import zipfile

from i18n import _

OFFSET = 4194304  # where the FAT32 partition starts on the card
BLOCK_SIZE = 4 * 1024 * 1024
WINDOWS = os.name == 'nt'
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: run commands without opening a terminal


class AppError(Exception):
    """Error whose message is ready to be shown on screen."""


def program_folder():
    """Folder of the .py or the .exe."""
    return os.path.dirname(os.path.abspath(sys.executable if getattr(sys, 'frozen', False) else __file__))


def resource(name):
    """File shipped with the program (inside the .exe it lives in a temporary folder)."""
    return os.path.join(getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__))), name)


def replace_file(source, destination):
    for t in range(20):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if t == 19:
                raise
            time.sleep(0.5)


CONSOLES = {'FC', 'SFC', 'MD', 'GB', 'GBC', 'GBA', 'PS', 'ARCADE', 'ATARI'}  # the ones named in the language files
EXTENSIONS = {'.nes': 'FC', '.fds': 'FC', '.unf': 'FC', '.sfc': 'SFC', '.smc': 'SFC', '.fig': 'SFC', '.swc': 'SFC',
              '.md': 'MD', '.gen': 'MD', '.smd': 'MD', '.gb': 'GB', '.gbc': 'GBC', '.gba': 'GBA', '.a26': 'ATARI',
              '.a78': 'ATARI', '.cue': 'PS', '.pbp': 'PS', '.chd': 'PS', '.img': 'PS', '.iso': 'PS'}

# Consoles whose factory games are .zip files holding one ROM. Atari and PS1 games are not zipped on the card,
# and an Arcade .zip is a set of files that comes ready-made.
ZIPPED_CONSOLES = {'FC', 'SFC', 'MD', 'GB', 'GBC', 'GBA'}
NEVER_ZIP = {'.zip', '.7z', '.rar', '.gz', '.cue', '.iso', '.img', '.chd', '.pbp'}


def needs_zip(console, path):
    return console in ZIPPED_CONSOLES and os.path.splitext(path)[1].lower() not in NEVER_ZIP


def detect(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == '.zip':
        try:
            with zipfile.ZipFile(path) as z:
                found = {EXTENSIONS.get(os.path.splitext(n)[1].lower()) for n in z.namelist()} - {None}
            return found.pop() if len(found) == 1 else None
        except (OSError, zipfile.BadZipFile):
            return None
    return EXTENSIONS.get(ext)


def console_name(c):
    return _('console.' + c) if c in CONSOLES else c


def console_label(c):
    return '%s (%s)' % (console_name(c), c) if c in CONSOLES else c


def readable_size(n):
    if n < 0:
        return '-'
    return '%.1f MB' % (n / 2**20) if n >= 2**20 else '%d KB' % max(1, n // 1024)
