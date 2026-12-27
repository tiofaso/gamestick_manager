"""Interface languages, following the GNU gettext standard.

Messages live in locale/<language>/LC_MESSAGES/gamestick.po, one file per language.
The code only holds the message code:

    _('button.add')
    _('ps1.file_missing', file='x.bin')     # in the .po: %(file)s
    plural('status.added', 3)               # in the .po: msgstr[0], msgstr[1] and %(n)d

To add a language, copy the en_US folder, rename it (es_ES, for example), change Language
and X-Language-Name in the header and translate the msgstr lines. It shows up in the
settings tab by itself. Poedit can open these files.

gettext reads .mo files, the compiled form of a .po. Here it is built in memory, so editing
the .po and restarting the program is enough.
"""
import ast
import gettext
import io
import locale
import os
import struct
import sys

DOMAIN = 'gamestick'
FALLBACK = 'en_US'  # used when a message is missing in the chosen language
LOCALE_DIR = os.path.join(getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__))), 'locale')

current = FALLBACK
_catalog = gettext.NullTranslations()


def read_po(path):
    """{msgid: text}. Plural messages follow the .mo layout: 'id\\0id_plural' -> 'one\\0many'."""
    messages, entry, field = {}, {}, None

    def store():
        if 'msgid' in entry and not entry.get('fuzzy'):
            forms = [entry[c] for c in sorted(c for c in entry if c.startswith('msgstr'))]
            if forms and all(forms):
                key = entry['msgid'] + ('\0' + entry['msgid_plural'] if 'msgid_plural' in entry else '')
                messages[key] = '\0'.join(forms)
        entry.clear()

    with open(path, encoding='utf-8-sig') as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith('#'):
                if field and field.startswith('msgstr'):
                    store()
                    field = None
                if line.startswith('#,') and 'fuzzy' in line:
                    entry['fuzzy'] = True  # translation marked as doubtful: gettext ignores it
                continue
            try:
                if not line.startswith('"'):
                    new_field, line = line.split(None, 1)
                    if new_field == 'msgid' and field and field.startswith('msgstr'):
                        store()
                    field = new_field
                    entry[field] = ''
                entry[field] += ast.literal_eval(line)
            except (ValueError, SyntaxError, KeyError):
                raise ValueError('%s, line %d' % (path, n))
    store()
    return messages


def compile_catalog(messages):
    """The contents of a .mo file."""
    pairs = sorted((k.encode('utf-8'), v.encode('utf-8')) for k, v in messages.items())
    n = len(pairs)
    pos = 28 + 16 * n
    tables, data = [], b''
    for side in (0, 1):
        for pair in pairs:
            tables.append(struct.pack('<II', len(pair[side]), pos + len(data)))
            data += pair[side] + b'\0'
    return struct.pack('<7I', 0x950412de, 0, n, 28, 28 + 8 * n, 0, 28 + 16 * n) + b''.join(tables) + data


def catalog_path(language):
    return os.path.join(LOCALE_DIR, language, 'LC_MESSAGES', DOMAIN + '.po')


def load_catalog(language):
    return gettext.GNUTranslations(io.BytesIO(compile_catalog(read_po(catalog_path(language)))))


def available():
    """{'pt_BR': 'Português (Brasil)', ...}, based on the folders inside locale."""
    output = {}
    for language in sorted(os.listdir(LOCALE_DIR)) if os.path.isdir(LOCALE_DIR) else []:
        if os.path.isfile(catalog_path(language)):
            try:
                output[language] = load_catalog(language).info().get('x-language-name', language)
            except (OSError, ValueError):
                pass  # a broken .po is left out of the list
    return output


def system_language():
    """The Windows language, if there is a translation for it. Otherwise, English."""
    try:
        import ctypes
        name = locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), '')
    except (ImportError, AttributeError, OSError):
        name = os.environ.get('LC_ALL') or os.environ.get('LANG') or ''
    known = available()
    name = name.split('.')[0]
    if name in known:
        return name
    similar = [i for i in known if name and i.split('_')[0] == name.split('_')[0]]
    return similar[0] if similar else FALLBACK


def use_language(language=None):
    """Switch the language. With none, or an unknown one, use the system language."""
    global current, _catalog
    if language not in available():
        language = system_language()
    new_catalog = load_catalog(language)
    if language != FALLBACK:
        try:
            new_catalog.add_fallback(load_catalog(FALLBACK))
        except (OSError, ValueError):
            pass
    current, _catalog = language, new_catalog


def _(code, **values):
    text = _catalog.gettext(code)
    return text % values if values else text


def plural(code, n, **values):
    return _catalog.ngettext(code, code, n) % dict(values, n=n)
