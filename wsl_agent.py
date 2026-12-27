"""Agent that runs INSIDE WSL, as root. Do not import or run it directly.

wsl_bridge.py sends this file to Ubuntu's Python. It mounts the FAT32 partition of the
image and changes the games, covers and lists. Both sides exchange JSON over
stdin/stdout, one message per line.
"""
import sys, os, json, shutil, subprocess, base64, fcntl, time, zipfile, ctypes
MOUNT_POINT = '/mnt/gs_editor'
SPARE_SPACE = 5 * 1024 * 1024
output = os.fdopen(os.dup(1), 'w', encoding='ascii')

def send(**m):
    output.write(json.dumps(m) + '\n'); output.flush()

class AgentError(Exception):
    """Carries the message code. The text lives in the language files, on the Windows side."""
    def __init__(self, code, **values):
        super().__init__(code)
        self.code, self.values = code, values

def describe(e):
    return [e.code, e.values] if isinstance(e, AgentError) else str(e) or type(e).__name__

def read_text(c):
    with open(c, 'rb') as f:
        return f.read().decode('utf-8', 'surrogateescape')

def write_text(c, text):
    tmp = c + '.tmp'
    with open(tmp, 'wb') as f:
        f.write(text.encode('utf-8', 'surrogateescape')); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, c)

def newline_of(text):
    return '\r\n' if '\r\n' in text else '\n'

def lines_of(text):
    return [l.rstrip('\r') for l in text.split('\n') if l.strip('\r\ufeff ')]

def drop_lines(text, removed):
    """Remove the lines for which removed(line) is true. The rest stays identical, byte for byte."""
    bom = '\ufeff' if text.startswith('\ufeff') else ''
    lines = text[len(bom):].split('\n')
    return bom + '\n'.join(l for l in lines if not (l.strip() and removed(l.rstrip('\r'))))

def clean_name(name):
    return ' '.join(name.replace(',', ' ').replace('|', ' ').split())

def printable(s):
    return s.encode('utf-8', 'surrogateescape').decode('utf-8', 'replace')

def linux_path(p):
    if p.startswith('/'):
        return p
    r = subprocess.run(['wslpath', '-u', p], capture_output=True, text=True)
    if r.returncode:
        raise AgentError('wsl.path', path=p)
    return r.stdout.rstrip('\n')

def isolate():
    """Mount the image in a namespace that only this process can see.

    Otherwise, an Ubuntu service that restarts while the program is open inherits a copy of
    the mount and keeps holding the image after it is closed. With MS_SLAVE, new Windows
    drives still show up here, but what we mount does not leak out.
    """
    CLONE_NEWNS, MS_REC, MS_SLAVE = 0x20000, 0x4000, 0x80000
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.unshare(CLONE_NEWNS) or libc.mount(b'none', b'/', None, ctypes.c_ulong(MS_REC | MS_SLAVE), None):
        raise AgentError('wsl.isolate', error=os.strerror(ctypes.get_errno()))

opened_image = None  # path of the mounted image

def ensure_released(img):
    """Fail if something in Ubuntu still holds the image: touching it then could corrupt it."""
    for _ in range(10):
        r = subprocess.run(['losetup', '-j', img], capture_output=True, text=True)
        if r.returncode:
            raise AgentError('wsl.release_check', error=r.stderr.strip())
        if not r.stdout.strip():
            return
        time.sleep(0.3)
    raise AgentError('wsl.image_held')

def is_mounted():
    return os.path.ismount(MOUNT_POINT)

def unmount():
    os.sync()
    for _ in range(20):
        if not is_mounted():
            return
        r = subprocess.run(['umount', MOUNT_POINT], capture_output=True, text=True)
        if r.returncode == 0:
            if opened_image:
                ensure_released(opened_image)
            return
        time.sleep(0.5)
    raise AgentError('wsl.close_image', error=r.stderr.strip())

def open_image(img, offset, options):
    global opened_image
    if is_mounted():
        unmount()
    img = linux_path(img)
    ensure_released(img)
    opened_image = img
    os.makedirs(MOUNT_POINT, exist_ok=True)
    r = subprocess.run(['mount', '-o', 'rw,loop,offset=%d%s' % (offset, options), img, MOUNT_POINT],
                       capture_output=True, text=True)
    if r.returncode:
        raise AgentError('wsl.mount', error=r.stderr.strip())
    if not os.path.isfile(MOUNT_POINT + '/cubegm/allfiles.lst'):
        unmount()
        raise AgentError('wsl.not_gamestick')
    return list_games()

def consoles():
    return sorted(d for d in os.listdir(MOUNT_POINT) if os.path.isfile(os.path.join(MOUNT_POINT, d, 'filelist.csv')))

def folder(console):
    if console not in consoles():
        raise AgentError('wsl.console', console=str(console))
    return os.path.join(MOUNT_POINT, console)

def parts(line):
    p = line.lstrip('\ufeff').split(',')
    return p[0], (p[1] if len(p) > 1 and p[1] else os.path.splitext(p[0])[0])

def cover_of(images, file_name, name):
    # images: {lowercase name: real name}
    base = os.path.splitext(os.path.basename(file_name.replace('\\', '/')))[0]
    for c in (base, name):
        if (c + '.png').lower() in images:
            return images[(c + '.png').lower()]
    return None

def images_of(p):
    d = os.path.join(p, 'images')
    return {a.lower(): a for a in os.listdir(d)} if os.path.isdir(d) else {}

def list_games():
    games = []
    found_consoles = consoles()
    for c in found_consoles:
        p = os.path.join(MOUNT_POINT, c)
        size = {e.name.lower(): e.stat().st_size for e in os.scandir(p) if e.is_file()}
        images = images_of(p)
        seen = set()
        for l in lines_of(read_text(p + '/filelist.csv')):
            file_name, name = parts(l)
            if file_name.lower() in seen:
                continue
            seen.add(file_name.lower())
            t = size.get(file_name.lower())
            if t is None:
                r = os.path.join(p, file_name.replace('\\', '/'))
                t = os.path.getsize(r) if os.path.isfile(r) else -1
            games.append([c, printable(file_name), printable(name), t, bool(cover_of(images, file_name, name))])
    u = shutil.disk_usage(MOUNT_POINT)
    return {'games': games, 'consoles': found_consoles, 'free': u.free, 'total': u.total}

def cue_files(cue):
    """Files listed inside a .cue (PS1 games)."""
    found = []
    for l in read_text(cue).splitlines():
        l = l.strip()
        if l.upper().startswith('FILE '):
            n = l[5:].strip()
            n = n.split('"')[1] if n.count('"') >= 2 else n.rsplit(' ', 1)[0]
            n = os.path.basename(n.replace('\\', '/'))
            if n and n not in found:
                found.append(n)
    return found

def zip_rom(source, destination, name):
    """Create a .zip holding only the ROM, like the factory ones, and check that it opens."""
    with zipfile.ZipFile(destination, 'w', zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
        z.write(source, name)
    with zipfile.ZipFile(destination) as z:
        if z.testzip():
            raise AgentError('wsl.damaged_zip')

def copy_file(source, destination, name_in_zip=None):
    """With name_in_zip, store the source zipped, under that name inside the .zip."""
    tmp = destination + '.tmp'
    try:
        if name_in_zip:
            zip_rom(source, tmp, name_in_zip)
        else:
            shutil.copyfile(source, tmp)
        os.replace(tmp, destination)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise

def add(items):
    added, failures = [], []
    for i, (console, win, cover, compress_rom) in enumerate(items):
        send(type='progress', done=i, total=len(items),
             text=['wsl.adding', {'game': os.path.basename(win.replace('\\', '/'))}])
        try:
            added.append(add_one(console, linux_path(win), linux_path(cover) if cover else None,
                                 compress_rom))
        except (AgentError, OSError) as e:
            failures.append([os.path.basename(win.replace('\\', '/')), describe(e)])
    os.sync()
    return dict(list_games(), added=added, failures=failures)

def add_one(console, source, cover=None, compress_rom=False):
    p = folder(console)
    base, ext = os.path.splitext(os.path.basename(source))
    name = clean_name(base)
    final_name = name + ('.zip' if compress_rom else ext)
    csv_path = p + '/filelist.csv'
    text = read_text(csv_path)
    if {final_name.lower(), (name + ext).lower()} & {parts(l)[0].lower() for l in lines_of(text)}:
        raise AgentError('wsl.already_listed', console=console)

    copies = []
    existing = {a.lower() for a in os.listdir(p)}
    if final_name.lower() not in existing:
        copies.append((source, os.path.join(p, final_name), name + ext if compress_rom else None))
    if ext.lower() == '.cue':
        for f in cue_files(source):
            o = os.path.join(os.path.dirname(source), f)
            if not os.path.isfile(o):
                raise AgentError('wsl.file_missing', file=f)
            if f.lower() in existing:
                raise AgentError('wsl.already_on_card', file=f)
            copies.append((o, os.path.join(p, f), None))
    if cover:
        os.makedirs(p + '/images', exist_ok=True)
        copies.append((cover, os.path.join(p, 'images', name + '.png'), None))
    if shutil.disk_usage(MOUNT_POINT).free < sum(os.path.getsize(o) for o, _, _ in copies) + SPARE_SPACE:
        raise AgentError('wsl.no_space')
    created = []
    try:
        for o, d, name_in_zip in copies:
            is_new = not os.path.exists(d)
            copy_file(o, d, name_in_zip)
            if is_new:
                created.append(d)
    except (AgentError, OSError):
        for d in created:
            os.remove(d)
        raise

    f = newline_of(text)
    if text and not text.endswith('\n'):
        text += f
    write_text(csv_path, text + final_name + ',' + name + ',' + name + f)

    list_path = MOUNT_POINT + '/cubegm/allfiles.lst'
    game_list = read_text(list_path)
    f = newline_of(game_list)
    lines = lines_of(game_list)
    entry_key = (console + '/' + final_name).lower()
    lines = [l for l in lines if l.lstrip('\ufeff').split('|')[0].replace('\\', '/').lower() != entry_key]
    pos = max([i for i, l in enumerate(lines) if l.lstrip('\ufeff').startswith(console + '/')], default=len(lines) - 1)
    search_key = ''.join(c for c in name.upper() if c.isascii() and c.isalnum())
    lines.insert(pos + 1, '|'.join([console + '/' + final_name, name, name.upper(), name, search_key]))
    write_text(list_path, f.join(lines) + f)
    return console + '/' + final_name

def replace(console, old_name, win):
    """Replace the file of a game already in the list. Name, position, cover and favorites stay."""
    p = folder(console)
    source = linux_path(win)
    new_name = os.path.splitext(old_name)[0] + os.path.splitext(source)[1]
    csv_path = p + '/filelist.csv'
    text = read_text(csv_path)
    in_list = {parts(l)[0].lower() for l in lines_of(text)}
    if old_name.lower() not in in_list:
        raise AgentError('wsl.not_listed', file=old_name)
    if new_name.lower() in in_list or os.path.exists(os.path.join(p, new_name)):
        raise AgentError('wsl.already_on_card', file=new_name)
    old_path = os.path.join(p, old_name)
    if not os.path.realpath(old_path).startswith(os.path.realpath(p) + '/'):
        raise AgentError('wsl.invalid_name')
    old_size = os.path.getsize(old_path) if os.path.isfile(old_path) else 0
    free, needed = shutil.disk_usage(MOUNT_POINT).free, os.path.getsize(source) + SPARE_SPACE
    if free + old_size < needed:
        raise AgentError('wsl.no_space')
    if old_size and free < needed:
        os.remove(old_path)  # only fits if the old one is removed first
    copy_file(source, os.path.join(p, new_name))

    def swap(t, sep, before, after):
        bom = '\ufeff' if t.startswith('\ufeff') else ''
        lines = t[len(bom):].split('\n')
        for i, l in enumerate(lines):
            first, s, rest = l.partition(sep)
            if first.replace('\\', '/').lower() == before.lower():
                lines[i] = after + s + rest
        return bom + '\n'.join(lines)
    write_text(csv_path, swap(text, ',', old_name, new_name))
    for list_name in ('allfiles.lst', 'favorites.lst', 'recent.lst'):
        list_path = MOUNT_POINT + '/cubegm/' + list_name
        if os.path.isfile(list_path):
            t = read_text(list_path)
            n = swap(t, '|', console + '/' + old_name, console + '/' + new_name)
            if n != t:
                write_text(list_path, n)
    if os.path.isfile(old_path):
        os.remove(old_path)
    os.sync()
    return list_games()

def remove(items):
    by_console = {}
    for c, a in items:
        by_console.setdefault(c, set()).add(a.lower())
    n = 0
    for c, targets in by_console.items():
        p = folder(c)
        csv_path = p + '/filelist.csv'
        text = read_text(csv_path)
        kept, removed = [], []
        for l in lines_of(text):
            file_name, name = parts(l)
            (removed if printable(file_name).lower() in targets else kept).append((l.lstrip('\ufeff'), file_name, name))
        # lists first, then files: if something fails halfway, the menu never points to a missing game
        write_text(csv_path, drop_lines(text, lambda l: printable(parts(l)[0]).lower() in targets))
        keys = {(c + '/' + file_name).replace('\\', '/').lower() for _, file_name, _ in removed}
        for list_name in ('allfiles.lst', 'favorites.lst', 'recent.lst'):
            list_path = MOUNT_POINT + '/cubegm/' + list_name
            if os.path.isfile(list_path):
                t = read_text(list_path)
                new_text = drop_lines(t, lambda l: l.split('|')[0].replace('\\', '/').lower() in keys)
                if new_text != t:
                    write_text(list_path, new_text)
        images = images_of(p)
        used = {cover_of(images, a, nm) for _, a, nm in kept}
        root = os.path.realpath(p) + '/'
        unique = {file_name.lower(): (file_name, name) for _, file_name, name in reversed(removed)}  # the factory list repeats games
        for file_name, name in unique.values():
            rom = os.path.join(p, file_name.replace('\\', '/'))
            to_delete = [rom]
            if file_name.lower().endswith('.cue') and os.path.isfile(rom):
                to_delete += [os.path.join(p, x) for x in cue_files(rom)]
            cover = cover_of(images, file_name, name)
            if cover and cover not in used:
                to_delete.append(os.path.join(p, 'images', cover))
            for x in to_delete:
                if os.path.realpath(x).startswith(root) and os.path.isfile(x):
                    os.remove(x)
            n += 1
            send(type='progress', done=n, total=len(items),
                 text=['wsl.removing', {'game': printable(name)}])
    os.sync()
    return dict(list_games(), removed=n)

def read_cover(console, file_name, name):
    p = folder(console)
    c = cover_of(images_of(p), file_name, name)
    if not c:
        return None
    with open(os.path.join(p, 'images', c), 'rb') as f:
        return base64.b64encode(f.read()).decode()

def change_cover(console, file_name, name, win):
    p = folder(console)
    source = linux_path(win)
    if shutil.disk_usage(MOUNT_POINT).free < os.path.getsize(source) + SPARE_SPACE:
        raise AgentError('wsl.no_space')
    os.makedirs(p + '/images', exist_ok=True)
    base = os.path.splitext(os.path.basename(file_name.replace('\\', '/')))[0]
    copy_file(source, os.path.join(p, 'images', cover_of(images_of(p), file_name, name) or base + '.png'))
    os.sync()
    return list_games()

OPS = dict(open_image=open_image, list_games=list_games, add=add, remove=remove, cover=read_cover,
           change_cover=change_cover, replace=replace, close=unmount)
lock_file = open('/run/gs_editor.lock', 'w')
try:
    fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    send(type='ready', ok=False, error=['wsl.already_open', {}])
    sys.exit(1)
try:
    isolate()
except AgentError as e:
    send(type='ready', ok=False, error=describe(e))
    sys.exit(1)
send(type='ready', ok=True)
try:
    for line in sys.stdin:
        try:
            m = json.loads(line)
            send(type='finished', ok=True, data=OPS[m['op']](*m.get('args', [])))
        except Exception as e:
            send(type='finished', ok=False, error=describe(e))
finally:
    if is_mounted():
        unmount()
