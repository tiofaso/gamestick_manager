"""Finds thumbnails on the internet and converts them to the Game Stick format.

Source: RetroArch's thumbnail library (libretro-thumbnails).
  1. https://thumbnails.libretro.com
  2. GitHub, if the first one fails

The stick uses title screens as 568x284 PNGs with 256 colors, so every image goes
through convert() before reaching the card.
"""
import hashlib
import html
import io
import json
import os
import re
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from common import AppError
from i18n import _

try:
    from PIL import Image, ImageEnhance, ImageFilter
except ImportError:
    Image = None

WIDTH, HEIGHT = 568, 284
SERVER = 'https://thumbnails.libretro.com'
API_URL = 'https://api.github.com/repos/libretro-thumbnails/%s/git/trees/master?recursive=1'
RAW_URL = 'https://raw.githubusercontent.com/libretro-thumbnails/%s/master/%s'
INDEX_LIFETIME = 30 * 24 * 3600  # a downloaded index is valid for 30 days

SYSTEMS = {
    'FC': ['Nintendo - Nintendo Entertainment System', 'Nintendo - Family Computer Disk System'],
    'SFC': ['Nintendo - Super Nintendo Entertainment System'],
    'MD': ['Sega - Mega Drive - Genesis'],
    'GB': ['Nintendo - Game Boy'],
    'GBC': ['Nintendo - Game Boy Color'],
    'GBA': ['Nintendo - Game Boy Advance'],
    'PS': ['Sony - PlayStation'],
    'ATARI': ['Atari - 2600', 'Atari - 7800'],
    'ARCADE': ['FBNeo - Arcade Games', 'MAME'],
}
# library folder -> ranking bonus. The factory covers are title screens.
IMAGE_TYPES = {'Named_Titles': 0.03, 'Named_Snaps': 0.02, 'Named_Boxarts': 0.01}

ROMAN_NUMERALS = {'ii': '2', 'iii': '3', 'iv': '4', 'v': '5', 'vi': '6', 'vii': '7', 'viii': '8', 'ix': '9'}
ABBREVIATIONS = {'kof': 'king of fighters', 'smb': 'super mario bros', 'sf': 'street fighter', 'mk': 'mortal kombat',
                 'tmnt': 'teenage mutant ninja turtles', 'dkc': 'donkey kong country',
                 'mslug': 'metal slug', 'ssf': 'super street fighter', 'sfa': 'street fighter alpha', 'umk': 'ultimate mortal kombat',
                 'ffight': 'final fight', 'ddragon': 'double dragon', 'samsho': 'samurai shodown', 'dino': 'cadillacs dinosaurs'}


# ---------------------------------------------------------------- comparing names
def words(name):
    """'MetalSlug2 (USA)' and 'Metal Slug II [b]' become the same words."""
    n = re.sub(r'\([^)]*\)|\[[^\]]*\]', ' ', name) or name
    n = unicodedata.normalize('NFKD', n).encode('ascii', 'ignore').decode()
    n = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", ' ', n)
    n = n.lower().replace("'", '')
    output = []
    for p in re.findall(r'[a-z0-9]+', n):
        p = ROMAN_NUMERALS.get(p, p)
        output += [x for x in ABBREVIATIONS.get(p, p).split() if x not in ('the', 'of', 'and', 'a')]
    return output


def name_key(name):
    """(words, letter pairs, joined text), ready to compare."""
    tokens = words(name)
    joined = ''.join(tokens)
    return frozenset(tokens), frozenset(joined[i:i + 2] for i in range(len(joined) - 1)) or frozenset([joined]), joined


def similarity(a, b):
    """0 to 1. Different numbers (Mario 2 x Mario 3) lower the score."""
    if not a[2] or not b[2]:
        return 0.0
    if a[2] == b[2]:
        return 1.0
    letter_score = 2 * len(a[1] & b[1]) / (len(a[1]) + len(b[1]))
    shared = len(a[0] & b[0])
    score = 0.6 * letter_score + 0.25 * shared / len(a[0]) + 0.15 * shared / max(len(a[0] | b[0]), 1)
    if {p for p in a[0] if p.isdigit()} != {p for p in b[0] if p.isdigit()}:
        score -= 0.12
    return min(score, 0.99)


def region_bonus(name):
    """Tie-breaker between versions of the same game."""
    n = name.lower()
    score = 0.0
    if re.search(r'\((usa|us|world|u)\b', n) or 'usa' in n:
        score += 0.006
    elif 'europe' in n or '(eu)' in n:
        score += 0.003
    if re.search(r'\[[a-z]|beta|proto|demo|hack|pirate', n):
        score -= 0.03
    return score


# ---------------------------------------------------------------- internet
def download(url, timeout_seconds=60):
    request = urllib.request.Request(url, headers={'User-Agent': 'GameStickManager/1.0'})
    with urllib.request.urlopen(request, timeout=timeout_seconds) as r:
        return r.read()


def cache_folder():
    base = os.environ.get('LOCALAPPDATA') or tempfile.gettempdir()
    p = os.path.join(base, 'GameStickManager', 'indices')
    os.makedirs(p, exist_ok=True)
    return p


def repository(system):
    return system.replace(' ', '_')


def server_index(system, kind):
    page = download('%s/%s/%s/' % (SERVER, urllib.parse.quote(system), kind)).decode('utf-8', 'replace')
    names = []
    for h in re.findall(r'href="([^"]+\.png)"', page, re.I):
        names.append(urllib.parse.unquote(html.unescape(h)).rsplit('/', 1)[-1][:-4])
    return names


def github_index(system):
    data = json.loads(download(API_URL % urllib.parse.quote(repository(system))))
    output = {t: [] for t in IMAGE_TYPES}
    for item in data.get('tree', []):
        kind, slash, file_name = item['path'].partition('/')
        if kind in output and file_name.lower().endswith('.png'):
            output[kind].append(file_name[:-4])
    return output


class ThumbnailFinder:
    """Keeps the indexes in memory and on disk, so the second search is instant."""

    def __init__(self):
        self.lock = threading.Lock()
        self.indexes = {}

    def index(self, system):
        """{kind: [(name, name_key), ...]}"""
        with self.lock:
            if system not in self.indexes:
                raw = self._load(system)
                self.indexes[system] = {t: [(n, name_key(n)) for n in names] for t, names in raw.items()}
            return self.indexes[system]

    def _load(self, system):
        file_name = os.path.join(cache_folder(), repository(system) + '.json')
        old_index = None
        try:
            with open(file_name, encoding='utf-8') as f:
                old_index = json.load(f)
            if time.time() - os.path.getmtime(file_name) < INDEX_LIFETIME:
                return old_index
        except (OSError, ValueError):
            pass
        try:
            new_index, complete = self._download_index(system)
        except (OSError, ValueError):
            if old_index:
                return old_index
            raise
        if not complete:
            return new_index  # a part is missing: do not cache it, try again next time
        try:
            with open(file_name + '.tmp', 'w', encoding='utf-8') as f:
                json.dump(new_index, f)
            os.replace(file_name + '.tmp', file_name)
        except OSError:
            pass  # works without a cache too
        return new_index

    @staticmethod
    def _download_index(system):
        def one(kind):
            try:
                return server_index(system, kind)
            except OSError:
                return None
        with ThreadPoolExecutor(3) as ex:
            found = dict(zip(IMAGE_TYPES, ex.map(one, IMAGE_TYPES)))
        if all(found.values()):
            return found, True
        try:
            backup = github_index(system)
        except (OSError, ValueError):
            if not any(found.values()):
                raise
            backup = {}
        return {t: found[t] or backup.get(t, []) for t in IMAGE_TYPES}, bool(backup)

    def search(self, console, text, count=36):
        """List of {'system', 'type', 'name'}, from the most to the least similar."""
        target = name_key(text)
        if not target[2]:
            raise AppError(_('cover.type_name'))
        candidates, failures = [], []
        systems = SYSTEMS.get(console, [])
        for system in systems:
            try:
                index = self.index(system)
            except (OSError, ValueError) as e:
                failures.append(e)
                continue
            for kind, names in index.items():
                for name, candidate_key in names:
                    s = similarity(target, candidate_key)
                    if s >= 0.45:
                        candidates.append([s + IMAGE_TYPES[kind] + region_bonus(name), system, kind, name, candidate_key[2]])
        if failures and len(failures) == len(systems):
            raise AppError(_('cover.library_unreachable'))
        candidates.sort(key=lambda c: -c[0])
        return self._diversify(candidates[:400], count)

    @staticmethod
    def _diversify(candidates, count):
        """Pick one at a time, avoiding six nearly identical images of the same game."""
        chosen, per_game, per_type = [], {}, {}
        remaining = list(candidates)
        while remaining and len(chosen) < count:
            best = max(remaining, key=lambda c: c[0] - 0.05 * per_game.get(c[4], 0) - 0.2 * per_type.get((c[4], c[2]), 0))
            remaining.remove(best)
            per_game[best[4]] = per_game.get(best[4], 0) + 1
            per_type[best[4], best[2]] = per_type.get((best[4], best[2]), 0) + 1
            chosen.append({'system': best[1], 'type': best[2], 'name': best[3]})
        return chosen

    @staticmethod
    def fetch_image(item):
        """Download one result and return it already converted, or None if that fails."""
        name = item['name'] + '.png'
        q = urllib.parse.quote
        sources = ['%s/%s/%s/%s' % (SERVER, q(item['system']), item['type'], q(name)),
                   RAW_URL % (q(repository(item['system'])), item['type'] + '/' + q(name))]
        for url in sources:
            try:
                data = download(url, 30)
                if len(data) < 400 and data.strip().lower().endswith(b'.png'):
                    # on GitHub, alternative names are links: the content is the name of the real file
                    real_name = data.decode('utf-8').strip().rsplit('/', 1)[-1]
                    data = download(url.rsplit('/', 1)[0] + '/' + q(real_name), 30)
                return convert(data, is_box=item['type'] == 'Named_Boxarts')
            except (OSError, ValueError, AppError):
                continue
        return None

    def download_many(self, results, start, count, seen, on_arrival):
        """Fill `count` slots starting at results[start]. Returns the position of the next unused result.

        If an image fails or repeats another one, the slot tries the next result.
        Calls on_arrival(slot, item, png), with None in the last two when results run out.
        `seen` holds the images already shown, so pages do not repeat them.
        """
        lock = threading.Lock()
        next_item = min(start + count, len(results))

        def fill_slot(slot):
            nonlocal next_item
            i = start + slot
            while i < len(results):
                png = self.fetch_image(results[i])
                digest = hashlib.sha1(png).digest() if png else None
                with lock:
                    if png and digest not in seen:
                        seen.add(digest)
                        break
                    i = next_item
                    next_item = min(next_item + 1, len(results))
            else:
                on_arrival(slot, None, None)
                return
            on_arrival(slot, results[i], png)
        with ThreadPoolExecutor(count) as ex:
            list(ex.map(fill_slot, range(count)))
        return next_item


# ---------------------------------------------------------------- converting
def convert(data, is_box=False):
    """Any image -> 568x284 PNG with 256 colors, like the factory covers."""
    if Image is None:
        raise AppError(_('cover.pillow_missing'))
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception:
        raise AppError(_('cover.invalid_image'))
    image = image.convert('RGBA')
    backdrop = Image.new('RGBA', image.size, (0, 0, 0, 255))
    image = Image.alpha_composite(backdrop, image).convert('RGB')
    aspect = image.width / image.height
    if not is_box and 1.2 <= aspect <= 2.3:
        final = image.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)  # game screen: stretch it, like the originals
    else:
        # tall or square box: show it whole, over a blurred copy of itself
        final = image.resize((WIDTH, max(HEIGHT, round(WIDTH / aspect))))
        top = (final.height - HEIGHT) // 2
        final = final.crop((0, top, WIDTH, top + HEIGHT)).filter(ImageFilter.GaussianBlur(18))
        final = ImageEnhance.Brightness(final).enhance(0.45)
        ratio = min(WIDTH / image.width, HEIGHT / image.height)
        front = image.resize((max(1, round(image.width * ratio)), max(1, round(image.height * ratio))),
                             Image.Resampling.LANCZOS)
        final.paste(front, ((WIDTH - front.width) // 2, (HEIGHT - front.height) // 2))
    s = io.BytesIO()
    final.quantize(256).save(s, 'PNG', optimize=True)
    return s.getvalue()


def shrink(png, width):
    """Smaller PNG, only for display."""
    image = Image.open(io.BytesIO(png)).convert('RGB')
    s = io.BytesIO()
    image.resize((width, width * image.height // image.width), Image.Resampling.LANCZOS).save(s, 'PNG')
    return s.getvalue()
