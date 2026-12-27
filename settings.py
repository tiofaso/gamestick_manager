"""User preferences, stored in %APPDATA%\\GameStickManager\\settings.json."""
import json
import os

DEFAULTS = {'language': None}  # None = follow the Windows language


def settings_path():
    base = os.environ.get('APPDATA') or os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
    return os.path.join(base, 'GameStickManager', 'settings.json')


def load():
    try:
        with open(settings_path(), encoding='utf-8') as f:
            data = json.load(f)
        return {**DEFAULTS, **data} if isinstance(data, dict) else dict(DEFAULTS)
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save(**changes):
    data = {**load(), **changes}
    path = settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(path + '.tmp', path)
