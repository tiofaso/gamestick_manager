"""Direct reading and writing of the microSD.

Raw access needs administrator rights, so it runs in a separate process
(card_process) that reports its progress through a status file.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

import i18n
from common import BLOCK_SIZE, OFFSET, WINDOWS, AppError, replace_file, resource
from i18n import _

SHELL_VERB = 'runas'  # asks for administrator permission


def read_exact(f, pos, n):
    f.seek(pos)
    parts = []
    while n:
        b = f.read(n)
        if not b:
            break
        parts.append(b)
        n -= len(b)
    return b''.join(parts)


def card_identity(f):
    """Start of the card + FAT32 boot sector, without the byte that changes on every use."""
    boot = bytearray(read_exact(f, OFFSET, 512))
    if len(boot) != 512 or boot[82:90] != b'FAT32   ' or boot[510:512] != b'\x55\xaa':
        return None
    boot[65] = 0
    return read_exact(f, 0, 512) + bytes(boot)


def read_card(card, size, destination, progress):
    if card_identity(card) is None:
        raise AppError(_('card.not_gamestick'))
    partial_path = destination + '.partial'
    try:
        with open(partial_path, 'wb') as s:
            pos = 0
            while pos < size:
                n = min(BLOCK_SIZE, size - pos)
                b = read_exact(card, pos, n)
                if len(b) != n:
                    raise AppError(_('card.read_stopped'))
                s.write(b)
                pos += n
                progress(pos, size, _('card.reading'))
            s.flush()
            os.fsync(s.fileno())
        replace_file(partial_path, destination)
    finally:
        if os.path.exists(partial_path):
            os.remove(partial_path)


def check_target(card, size, image):
    with open(image, 'rb') as im:
        a, b = card_identity(im), card_identity(card)
    if a is None or a != b:
        raise AppError(_('card.different'))
    if size < os.path.getsize(image):
        raise AppError(_('card.too_small'))


def write_card(card, size, image, progress):
    """Compare everything and write only the blocks that differ. Then verify what was written."""
    check_target(card, size, image)
    total = os.path.getsize(image)
    changed = []
    with open(image, 'rb') as im:
        pos = 0
        while pos < total:
            n = min(BLOCK_SIZE, total - pos)
            new_data = read_exact(im, pos, n)
            if len(new_data) != n:
                raise AppError(_('card.unreadable_image'))
            if new_data != read_exact(card, pos, n):
                card.seek(pos)
                v = memoryview(new_data)
                while v:
                    v = v[card.write(v):]
                changed.append((pos, n))
            pos += n
            progress(pos, total, _('card.writing', mb=len(changed) * BLOCK_SIZE // 2**20))
        try:
            os.fsync(card.fileno())
        except OSError:
            pass
        verified = 0
        for pos, n in changed:
            if read_exact(im, pos, n) != read_exact(card, pos, n):
                raise AppError(_('card.verification_failed'))
            verified += n
            progress(verified, sum(t for _, t in changed), _('card.verifying'))
    return len(changed)


def device_control(f, code, output_size=0):
    """DeviceIoControl on the open volume. Returns the output bytes, or None on failure."""
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                  wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    k.DeviceIoControl.restype = wintypes.BOOL
    buf = ctypes.create_string_buffer(output_size or 1)
    n = wintypes.DWORD()
    ok = k.DeviceIoControl(msvcrt.get_osfhandle(f.fileno()), code, None, 0,
                           buf if output_size else None, output_size, ctypes.byref(n), None)
    return buf.raw[:output_size] if ok else None


def card_process(action, letter, image, status_file):
    """Entry point of the process that runs as administrator."""
    last = [0.0]

    def status(final=False, **d):
        if not final and time.time() - last[0] < 0.3:
            return
        last[0] = time.time()
        for _ in range(40 if final else 1):
            try:
                with open(status_file + '.tmp', 'w', encoding='utf-8') as f:
                    json.dump(d, f)
                os.replace(status_file + '.tmp', status_file)
                return
            except OSError:
                time.sleep(0.05)

    def progress(done, total, text):
        status(done=done, total=total, text=text)

    try:
        with open('\\\\.\\%s:' % letter, 'r+b' if action == 'write' else 'rb', buffering=0) as c:
            raw = device_control(c, 0x7405C, 8)  # IOCTL_DISK_GET_LENGTH_INFO
            if not raw:
                raise AppError(_('card.unknown_size'))
            size = int.from_bytes(raw, 'little')
            if action == 'read':
                read_card(c, size, image, progress)
                status(final=True, finished=True, ok=True, blocks=0)
                return
            check_target(c, size, image)
            for attempt in range(20):
                if device_control(c, 0x90018) is not None:  # FSCTL_LOCK_VOLUME
                    break
                time.sleep(0.5)
            else:
                raise AppError(_('card.in_use_by_windows'))
            device_control(c, 0x90020)  # FSCTL_DISMOUNT_VOLUME
            try:
                n = write_card(c, size, image, progress)
            finally:
                device_control(c, 0x9001C)  # FSCTL_UNLOCK_VOLUME
        status(final=True, finished=True, ok=True, blocks=n)
    except PermissionError:
        status(final=True, finished=True, ok=False, error=_('card.in_use'))
    except Exception as e:
        status(final=True, finished=True, ok=False, error=str(e) or type(e).__name__)


def removable_drives():
    if not WINDOWS:
        return []
    import ctypes
    k = ctypes.windll.kernel32
    drive_mask = k.GetLogicalDrives()
    return [chr(65 + i) for i in range(26) if drive_mask >> i & 1 and k.GetDriveTypeW(chr(65 + i) + ':\\') == 2]


def start_as_admin(args):
    """Start this program as administrator. Returns a function that tells whether it is still running."""
    import ctypes
    from ctypes import wintypes

    class Info(ctypes.Structure):  # SHELLEXECUTEINFOW
        _fields_ = [('cbSize', wintypes.DWORD), ('fMask', wintypes.ULONG), ('hwnd', wintypes.HWND),
                    ('lpVerb', wintypes.LPCWSTR), ('lpFile', wintypes.LPCWSTR), ('lpParameters', wintypes.LPCWSTR),
                    ('lpDirectory', wintypes.LPCWSTR), ('nShow', ctypes.c_int), ('hInstApp', wintypes.HINSTANCE),
                    ('lpIDList', wintypes.LPVOID), ('lpClass', wintypes.LPCWSTR), ('hkeyClass', wintypes.HKEY),
                    ('dwHotKey', wintypes.DWORD), ('hIcon', wintypes.HANDLE), ('hProcess', wintypes.HANDLE)]

    info = Info(cbSize=ctypes.sizeof(Info), fMask=0x140, lpVerb=SHELL_VERB, lpFile=sys.executable,
                lpParameters=subprocess.list2cmdline(args), nShow=0)  # 0x140: NOCLOSEPROCESS | NOASYNC
    if not ctypes.WinDLL('shell32').ShellExecuteExW(ctypes.byref(info)) or not info.hProcess:
        raise AppError(_('card.no_permission'))
    k = ctypes.WinDLL('kernel32')
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    finished = []

    def is_running():
        if not finished and k.WaitForSingleObject(info.hProcess, 0) == 0:
            k.CloseHandle(info.hProcess)
            finished.append(True)
        return not finished
    return is_running


def run_on_card(action, letter, image, progress):
    """Start the administrator process and follow it through the status file.

    Returns only when the process ends: until then the card and the image are still in use.
    """
    # Do not use tempfile.mkdtemp: it restricts the folder, and this window, not being an
    # administrator, could not read what the administrator process creates in it.
    folder = os.path.join(tempfile.gettempdir(), 'gamestick_status_' + uuid.uuid4().hex)
    os.mkdir(folder)
    st = os.path.join(folder, 'status.json')

    def read_status():
        try:
            with open(st, encoding='utf-8') as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    args = [] if getattr(sys, 'frozen', False) else [resource('main.py')]
    try:
        is_running = start_as_admin(args + ['--card', action, letter, image, st, i18n.current])
        progress(0, 0, _('card.checking'))
        previous, last_seen = None, time.time()
        while True:
            time.sleep(0.3)
            alive = is_running()  # checked before reading, so the last update is not missed
            d = read_status()
            if d and d.get('finished') and not alive:
                if not d['ok']:
                    raise AppError(d['error'])
                return d['blocks']
            if not alive:
                raise AppError(_('card.interrupted'))
            if d and d != previous and not d.get('finished'):
                previous, last_seen = d, time.time()
                progress(d['done'], d['total'], d['text'])
            elif time.time() - last_seen > 60:
                progress(0, 0, _('card.slow'))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
