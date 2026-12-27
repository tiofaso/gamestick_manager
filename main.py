#!/usr/bin/env python3
"""GameStick Manager: view, add and remove games on a CubeGM Game Stick.

Run this file. The others:
  main_window.py      main window
  cover_window.py     window to choose the thumbnail
  progress_window.py  progress of reading and writing the card
  ps1_games.py        converts PlayStation 1 games to .PBP
  thumbnails.py       finds thumbnails online and converts them to the stick's format
  wsl_bridge.py       talks to WSL
  wsl_agent.py        runs inside WSL and changes the games and the lists
  card.py             reads and writes the microSD
  common.py           shared constants and functions
  i18n.py             loads the messages from locale/<language>/LC_MESSAGES/gamestick.po
  settings.py         stores the preferences from the settings tab

  gamestick.img      = original backup, never changed
  gamestick_work.img = working image, where the changes happen

To build the .exe, run build.bat.
"""
import sys


def main():
    import i18n
    if len(sys.argv) == 7 and sys.argv[1] == '--card':
        from card import card_process  # administrator process, no window
        i18n.use_language(sys.argv[6])
        card_process(*sys.argv[2:6])
        return
    if sys.platform == 'win32':
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on scaled displays
        except (AttributeError, OSError):
            pass
    import settings
    i18n.use_language(settings.load()['language'])
    from main_window import App
    App().mainloop()


if __name__ == '__main__':
    main()
