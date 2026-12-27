"""Converts PlayStation 1 games to .PBP, the compressed format the Game Stick can run.

The stick's emulator opens neither .zip nor .cue. It opens .img (the whole disc, uncompressed)
and .PBP (the compressed disc). Here, .zip/.7z/.rar/.cue/.bin become a single .PBP.
"""
import os
import re
import shutil
import struct
import subprocess
import tempfile
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor

from common import NO_WINDOW, WINDOWS, AppError
from i18n import _

SECTOR = 2352
PBP_BLOCK = 16 * SECTOR  # 0x9300: fixed size of the compressed blocks
ARCHIVES = ('.zip', '.7z', '.rar')
DISC_EXTENSIONS = ('.bin', '.img')
TAR = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'tar.exe') if WINDOWS else 'bsdtar'


def needs_conversion(console, path):
    return console == 'PS' and os.path.splitext(path)[1].lower() in ARCHIVES + ('.cue', '.bin')


# ---------------------------------------------------------------- archives
def tar(*args):
    """Windows' tar opens zip, 7z and rar, even with the wrong extension."""
    try:
        return subprocess.run([TAR, *args], capture_output=True, stdin=subprocess.DEVNULL,
                              creationflags=NO_WINDOW if WINDOWS else 0)
    except OSError:
        raise AppError(_('ps1.tar_missing'))


def names_in_archive(path):
    r = tar('-tf', path)
    return r.stdout.decode('utf-8', 'replace').splitlines() if r.returncode == 0 else []


def is_disc(path):
    """A .bin may be a Mega Drive or a PS1 game. PS1 discs have this signature in sector 16."""
    try:
        with open(path, 'rb') as f:
            f.seek(16 * SECTOR)
            s = f.read(64)
    except OSError:
        return False
    return s[:12] == b'\x00' + b'\xff' * 10 + b'\x00' and s[25:30] == b'CD001'


def files_in(folder):
    return [os.path.join(d, f) for d, _, fs in os.walk(folder) for f in fs]


# ---------------------------------------------------------------- disc
def read_cue(cue):
    """[(file, [(number, audio, sector of INDEX 01, PREGAP sectors)])]"""
    with open(cue, 'rb') as f:
        text = f.read().decode('utf-8-sig', 'replace')
    files = []

    def sectors(msf):
        m, s, q = (int(x) for x in msf.split(':'))
        return (m * 60 + s) * 75 + q
    for line in text.splitlines():
        line = line.strip()
        p = line.split()
        if not p:
            continue
        keyword = p[0].upper()
        if keyword == 'FILE':
            name = line.split('"')[1] if line.count('"') >= 2 else line[5:].rsplit(' ', 1)[0].strip()
            files.append((os.path.basename(name.replace('\\', '/')), []))
        elif keyword == 'TRACK' and files:
            kind = p[2].upper()
            if kind not in ('AUDIO', 'MODE1/2352', 'MODE2/2352'):
                raise AppError(_('ps1.unknown_mode', mode=p[2]))
            files[-1][1].append([int(p[1]), kind == 'AUDIO', 0, 0])
        elif keyword == 'INDEX' and int(p[1]) == 1 and files and files[-1][1]:
            files[-1][1][-1][2] = sectors(p[2])
        elif keyword == 'PREGAP' and files and files[-1][1]:
            files[-1][1][-1][3] = sectors(p[1])
    files = [a for a in files if a[1]]
    if not files:
        raise AppError(_('ps1.empty_cue'))
    return files


def build_disc(cue=None, disc=None):
    """(parts, tracks, sectors). parts: (file or None for silence, bytes). tracks: (number, audio, sector)."""
    if not cue:
        return check_disc([(disc, os.path.getsize(disc))], [(1, False, 0)])
    folder = os.path.dirname(cue)
    entries = read_cue(cue)
    neighbors = {os.path.basename(a).lower(): a for a in (os.path.join(folder, n) for n in os.listdir(folder))}
    bins = [a for a in neighbors.values() if a.lower().endswith(DISC_EXTENSIONS)]
    parts, tracks, sector = [], [], 0
    for name, file_tracks in entries:
        path = neighbors.get(name.lower())
        if not path and len(entries) == 1 and len(bins) == 1:
            path = bins[0]  # .bin renamed later
        if not path:
            raise AppError(_('ps1.file_missing', file=name))
        size = os.path.getsize(path)
        for number, audio, index, gap in file_tracks:
            if gap and tracks:
                if number != file_tracks[0][0]:
                    raise AppError(_('ps1.pregap'))
                parts.append((None, gap * SECTOR))
                sector += gap
            tracks.append((number, audio, sector + index))
        parts.append((path, size))
        sector += size // SECTOR
    return check_disc(parts, tracks)


def check_disc(parts, tracks):
    if any(t % SECTOR for _, t in parts) or not is_disc(parts[0][0]):
        raise AppError(_('ps1.incomplete'))
    if [f[0] for f in tracks] != list(range(1, len(tracks) + 1)):
        raise AppError(_('ps1.track_order'))
    return parts, tracks, sum(t for _, t in parts) // SECTOR


def blocks(parts):
    """Read the parts in sequence, in PBP_BLOCK chunks. The last one is padded with zeros."""
    rest = b''
    for path, size in parts:
        f = open(path, 'rb') if path else None
        try:
            while size:
                n = min(size, PBP_BLOCK - len(rest))
                d = f.read(n) if f else bytes(n)
                if len(d) != n:
                    raise AppError(_('ps1.read_failed'))
                size -= n
                rest += d
                if len(rest) == PBP_BLOCK:
                    yield rest
                    rest = b''
        finally:
            if f:
                f.close()
    if rest:
        yield rest.ljust(PBP_BLOCK, b'\0')


# ---------------------------------------------------------------- PBP
def bcd(n):
    return n // 10 << 4 | n % 10


def msf(sector):
    return bytes((bcd(sector // 4500), bcd(sector // 75 % 60), bcd(sector % 75)))


def game_code(path):
    """'SLUS01488', read from SYSTEM.CNF inside the disc."""
    with open(path, 'rb') as f:
        m = re.search(rb'cdrom:[\\/]*([A-Z]{4})[_-](\d{3})\.(\d{2})', f.read(8 * 2**20), re.I)
    return b''.join(m.groups()).decode().upper() if m else 'SLUS00000'


def sfo(code, title):
    """PARAM.SFO: game information, with the same fields as the factory PBPs."""
    fields = [('BOOTABLE', 1, 4), ('CATEGORY', 'ME', 4), ('DISC_ID', code, 16), ('DISC_VERSION', '1.00', 8),
              ('LICENSE', '', 512), ('PARENTAL_LEVEL', 3, 4), ('PSP_SYSTEM_VER', '3.01', 8), ('REGION', 32768, 4),
              ('TITLE', title, 128)]
    keys = values = index = b''
    for name, value, space in fields:
        number = isinstance(value, int)
        v = struct.pack('<I', value) if number else value.encode('utf-8')[:space - 1].decode('utf-8', 'ignore').encode() + b'\0'
        index += struct.pack('<HHIII', len(keys), 0x0404 if number else 0x0204, len(v), space, len(values))
        keys += name.encode() + b'\0'
        values += v.ljust(space, b'\0')
    keys += bytes(-len(keys) % 4)
    start = 20 + len(index)
    return struct.pack('<4s4I', b'\0PSF', 0x101, start, start + len(keys), len(fields)) + index + keys + values


def write_pbp(parts, tracks, sectors, destination, title, progress):
    code = game_code(parts[0][0])
    game_info = sfo(code, title)
    end = 0x28 + len(game_info)
    psar = 0x10000
    total = -(-sectors * SECTOR // PBP_BLOCK)
    if total > (0x100000 - 0x4000) // 32:
        raise AppError(_('ps1.too_large'))

    def compress(b):
        c = zlib.compressobj(9, zlib.DEFLATED, -15)
        d = c.compress(b) + c.flush()
        return d if len(d) < PBP_BLOCK else b  # a block that does not shrink is stored uncompressed

    index, pos = bytearray(), 0
    with open(destination, 'wb') as s, ThreadPoolExecutor(max(2, (os.cpu_count() or 4) - 2)) as ex:
        s.write(struct.pack('<4s9I', b'\0PBP', 0x10000, 0x28, *[end] * 6, psar))
        s.write(game_info)
        s.seek(psar + 0x100000)
        source, done_blocks = blocks(parts), 0
        while True:
            batch = [b for _, b in zip(range(256), source)]
            if not batch:
                break
            for d in ex.map(compress, batch):
                s.write(d)
                index += struct.pack('<II24x', pos, len(d))
                pos += len(d)
            done_blocks += len(batch)
            progress(done_blocks * PBP_BLOCK, total * PBP_BLOCK)
        header = bytearray(0x4000)
        header[0:12] = b'PSISOIMG0000'
        struct.pack_into('<I', header, 12, 0x100000 + pos)
        disc_id = ('_%s_%s' % (code[:4], code[4:])).encode()
        header[0x400:0x400 + len(disc_id)] = disc_id
        # disc table: first track, last track, end, then each track
        toc = b'\x41\0\xa0\0\0\0\0\x01\x20\0' + b'\x01\0\xa1\0\0\0\0' + bytes((bcd(len(tracks)), 0, 0))
        toc += b'\x01\0\xa2\0\0\0\0' + msf(sectors + 150)
        for number, audio, sector in tracks:
            toc += bytes((0x01 if audio else 0x41, 0, bcd(number))) + msf(sector) + b'\0' + msf(sector + 150)
        header[0x800:0x800 + len(toc)] = toc
        t = title.encode('ascii', 'ignore')[:127]
        header[0x122c:0x122c + len(t)] = t
        s.seek(psar)
        s.write(header)
        s.write(index)


def verify_pbp(pbp, parts, progress):
    """Decompress everything and compare it with the original disc."""
    with open(pbp, 'rb') as f:
        psar = struct.unpack('<I', f.read(40)[36:])[0]
        f.seek(psar + 0x4000)
        index = f.read(0x100000 - 0x4000)
        done, total = 0, sum(t for _, t in parts)
        for i, b in enumerate(blocks(parts)):
            pos, size = struct.unpack_from('<II', index, i * 32)
            f.seek(psar + 0x100000 + pos)
            d = f.read(size)
            if (d if size == PBP_BLOCK else zlib.decompress(d, -15)) != b:
                raise AppError(_('ps1.damaged'))
            done += PBP_BLOCK
            if i % 256 == 0:
                progress(min(done, total), total)


# ---------------------------------------------------------------- entry point
class Conversion:
    """with Conversion(path, progress) as pbp: ...   (the temporary folder is removed at the end)"""

    def __init__(self, path, progress):
        self.path, self.progress = path, progress
        self.name = os.path.splitext(os.path.basename(path))[0]
        self.folder = os.path.join(tempfile.gettempdir(), 'gamestick_ps1_' + uuid.uuid4().hex)

    def __enter__(self):
        os.mkdir(self.folder)
        try:
            return self.convert()
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *_):
        shutil.rmtree(self.folder, ignore_errors=True)

    def convert(self):
        if shutil.disk_usage(self.folder).free < 3 * 2**30:
            raise AppError(_('ps1.pc_space'))
        cue, disc, ext = None, None, os.path.splitext(self.path)[1].lower()
        destination = os.path.join(self.folder, self.name + '.PBP')
        if ext == '.cue':
            cue = self.path
        elif ext in ARCHIVES:
            self.progress(0, 0, _('ps1.extracting', game=self.name))
            inside = os.path.join(self.folder, 'disc')
            os.mkdir(inside)
            r = tar('-xf', self.path, '-C', inside)
            if r.returncode:
                raise AppError(_('ps1.extract_failed'))
            files = files_in(inside)
            cues = [a for a in files if a.lower().endswith('.cue')]
            pbp_files = [a for a in files if a.lower().endswith('.pbp')]
            discs = [a for a in files if a.lower().endswith(DISC_EXTENSIONS)]
            if len(cues) > 1 or len(pbp_files) > 1:
                raise AppError(_('ps1.multiple_discs'))
            if cues:
                cue = cues[0]
            elif pbp_files:
                os.replace(pbp_files[0], destination)
                return destination
            elif len(discs) == 1:
                disc = discs[0]
            else:
                raise AppError(_('ps1.no_disc'))
        else:
            neighbor = os.path.splitext(self.path)[0] + '.cue'
            cue, disc = (neighbor, None) if os.path.isfile(neighbor) else (None, self.path)
        parts, tracks, sectors = build_disc(cue, disc)
        write_pbp(parts, tracks, sectors, destination, self.name,
                  lambda a, b: self.progress(a, b, _('ps1.converting', game=self.name)))
        verify_pbp(destination, parts, lambda a, b: self.progress(a, b, _('ps1.verifying', game=self.name)))
        return destination
