"""Main window: game list, buttons and background tasks."""
import os
import queue
import shutil
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import i18n
import ps1_games
import settings
import thumbnails
from card import removable_drives, run_on_card
from common import (BLOCK_SIZE, OFFSET, WINDOWS, AppError, console_label, console_name, detect, needs_zip,
                    program_folder, readable_size, replace_file)
from cover_window import CoverWindow
from i18n import _, plural
from progress_window import ProgressWindow
from wsl_bridge import Agent

ORIGINAL_IMAGE = 'gamestick.img'
WORKING_IMAGE = 'gamestick_work.img'
PENDING_MARKER = 'gamestick_work.pending'  # exists while there are changes not written to the card
# names used by the first versions, still found in older installations
OLD_NAMES = {WORKING_IMAGE: 'gamestick_novo.img', PENDING_MARKER: 'gamestick_novo.pendente'}


class App(tk.Tk):
    def __init__(self, folder=None, mount_options=',iocharset=utf8'):
        super().__init__()
        self.mount_options = mount_options
        self.title('GameStick Manager')
        scale = self.winfo_fpixels('1i') / 96
        self.geometry('%dx%d' % (1060 * scale, 640 * scale))
        self.minsize(int(860 * scale), int(480 * scale))
        self.scale = scale
        self.agent = None
        self.data = None  # last list received from the agent
        self.games, self.consoles, self.visible_games = [], [], []
        self.pending_calls = queue.Queue()
        self.is_busy = False
        self.progress_window = None
        self.cover_request = 0
        self.sort_order = ('name', False)
        self.pending_search = None
        self.cover_image = None
        self.temporary_files = []
        self.folder = folder or self.find_folder()
        self.build_ui()
        self.protocol('WM_DELETE_WINDOW', self.on_close)
        self.after(60, self.run_pending_calls)
        self.after(120, self.open_working_image)

    # ---- files ----
    @staticmethod
    def find_folder():
        here = program_folder()
        home = os.path.join(os.path.expanduser('~'), 'gamestick')
        for p in (here, os.path.dirname(here), home):
            if any(os.path.isfile(os.path.join(p, n))
                   for n in (ORIGINAL_IMAGE, WORKING_IMAGE, OLD_NAMES[WORKING_IMAGE])):
                return p
        return home if os.path.isdir(home) else here

    def data_file(self, name):
        """Path of a data file. A file that still has its old name is renamed first."""
        path, old = os.path.join(self.folder, name), os.path.join(self.folder, OLD_NAMES[name])
        if os.path.isfile(old) and not os.path.isfile(path):
            try:
                os.replace(old, path)
            except OSError:
                return old  # in use: keep working with it as it is
        return path

    @property
    def original(self):
        return os.path.join(self.folder, ORIGINAL_IMAGE)

    @property
    def working_image(self):
        return self.data_file(WORKING_IMAGE)

    @property
    def pending_marker(self):
        return self.data_file(PENDING_MARKER)

    def pending(self, value=None):
        if value is True:
            open(self.pending_marker, 'w').close()
        elif value is False and os.path.exists(self.pending_marker):
            os.remove(self.pending_marker)
        pending = os.path.exists(self.pending_marker)
        self.notice.set(_('status.pending') if pending else '')
        return pending

    # ---- layout ----
    def build_ui(self):
        px = lambda n: int(n * self.scale)
        style = ttk.Style(self)
        style.configure('Treeview', rowheight=px(24))
        style.configure('Warning.TLabel', foreground='#a14a00')
        self.build_footer(px)
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill='both', expand=True, padx=px(8), pady=(px(8), px(4)))
        self.games_tab, self.settings_tab = ttk.Frame(self.tabs), ttk.Frame(self.tabs, padding=px(20))
        self.tabs.add(self.games_tab, text=_('tab.games'))
        self.tabs.add(self.settings_tab, text=_('tab.settings'))
        top = ttk.Frame(self.games_tab, padding=px(10))
        top.pack(fill='x')
        self.buttons = []

        def add_button(text, command, side='left'):
            b = ttk.Button(top, text=text, command=command)
            b.pack(side=side, padx=px(3), ipadx=px(4), ipady=px(2))
            self.buttons.append(b)
            return b
        add_button(_('button.add'), self.add_games)
        self.remove_button = add_button(_('button.remove'), self.remove_games)
        self.cover_button = add_button(_('button.change_cover'), self.change_cover)
        add_button(_('button.write'), self.write_card, 'right')
        add_button(_('button.read'), self.read_card, 'right')

        body = ttk.Frame(self.games_tab, padding=(px(10), 0, px(10), px(8)))
        body.pack(fill='both', expand=True)
        self.console_list = tk.Listbox(body, width=28, exportselection=False, activestyle='none',
                                       borderwidth=0, highlightthickness=1, font='TkDefaultFont')
        self.console_list.pack(side='left', fill='y')
        self.console_list.bind('<<ListboxSelect>>', lambda e: self.refresh_list())

        side = ttk.Frame(body, padding=(px(10), 0, 0, 0))
        side.pack(side='right', fill='y')
        self.cover_label = tk.Label(side, text=_('list.select'), compound='center', wraplength=px(200))
        blank = tk.PhotoImage(width=px(230), height=px(230))
        self.no_cover = blank
        self.cover_label.configure(image=blank)
        self.cover_label.pack()
        self.details = tk.StringVar()
        ttk.Label(side, textvariable=self.details, wraplength=px(230), justify='left').pack(anchor='w', pady=px(8))

        middle = ttk.Frame(body, padding=(px(10), 0, 0, 0))
        middle.pack(side='left', fill='both', expand=True)
        row = ttk.Frame(middle)
        row.pack(fill='x', pady=(0, px(6)))
        ttk.Label(row, text=_('list.search')).pack(side='left')
        self.search_text = tk.StringVar()
        self.search_text.trace_add('write', self.schedule_search)
        entry = ttk.Entry(row, textvariable=self.search_text)
        entry.pack(side='left', fill='x', expand=True, padx=px(6))
        self.bind('<Control-f>', lambda e: entry.focus_set())
        frame = ttk.Frame(middle)
        frame.pack(fill='both', expand=True)
        self.table = ttk.Treeview(frame, columns=('name', 'console', 'size', 'cover'), show='headings',
                                  selectmode='extended')
        for col, label, width, stretches, anchor_side in (('name', _('list.game'), 330, True, 'w'), ('console', _('list.console'), 80, False, 'w'),
                                                          ('size', _('list.size'), 85, False, 'e'), ('cover', _('list.cover'), 55, False, 'center')):
            self.table.heading(col, text=label, command=lambda c=col: self.sort_by(c))
            self.table.column(col, width=px(width), stretch=stretches, anchor=anchor_side)
        scrollbar = ttk.Scrollbar(frame, command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y')
        self.table.pack(side='left', fill='both', expand=True)
        self.table.tag_configure('missing', foreground='#b00020')
        self.table.bind('<<TreeviewSelect>>', lambda e: self.selection_changed())
        self.table.bind('<Delete>', lambda e: self.remove_games())
        self.table.bind('<Control-a>', lambda e: self.table.selection_set(self.table.get_children()))

        self.build_settings(px)

    def build_footer(self, px):
        footer = ttk.Frame(self, padding=(px(12), px(6)))
        footer.pack(side='bottom', fill='x')
        self.status = tk.StringVar(value=_('status.opening'))
        self.space = tk.StringVar()
        self.notice = tk.StringVar()
        ttk.Label(footer, textvariable=self.status).pack(side='left')
        ttk.Label(footer, textvariable=self.space).pack(side='right')
        ttk.Label(footer, textvariable=self.notice, style='Warning.TLabel').pack(side='right', padx=px(16))
        self.progress_bar = ttk.Progressbar(self, mode='determinate')
        self.progress_bar.pack(side='bottom', fill='x', padx=px(12))

    # ---- settings ----
    def build_settings(self, px):
        """One grid row per option."""
        f = self.settings_tab
        options = i18n.available()
        codes = list(options)
        ttk.Label(f, text=_('settings.language')).grid(row=0, column=0, sticky='w')
        self.language_combo = ttk.Combobox(f, values=list(options.values()), state='readonly', width=30)
        self.language_combo.current(codes.index(i18n.current))
        self.language_combo.grid(row=0, column=1, sticky='w', padx=px(10))
        self.language_combo.bind('<<ComboboxSelected>>', lambda e: self.change_language(codes[self.language_combo.current()]))
        ttk.Label(f, text=_('settings.language_help'), foreground='#666666').grid(
            row=1, column=1, sticky='w', padx=px(10), pady=(px(4), 0))
        self.buttons.append(self.language_combo)  # also disabled while a task runs

    def change_language(self, code):
        if self.is_busy or code == i18n.current:
            return
        error = None
        i18n.use_language(code)
        try:
            settings.save(language=code)
        except OSError as e:
            error = e
        # rebuild the screen with the new texts, keeping the current state
        search_text, console = self.search_text.get(), self.console_list.curselection()
        if self.pending_search:
            self.after_cancel(self.pending_search)
            self.pending_search = None
        self.cover_request += 1
        for w in self.winfo_children():
            w.destroy()
        self.build_ui()
        self.tabs.select(self.settings_tab)
        self.search_text.set(search_text)
        if self.data:
            self.receive_list(self.data, console)
            self.status.set(_('status.ready'))
        else:
            self.status.set(_('status.no_image'))
        if error:
            messagebox.showwarning('GameStick Manager', _('settings.save_error', error=error))

    # ---- background tasks ----
    def run_pending_calls(self):
        try:
            while True:
                self.pending_calls.get_nowait()()
        except queue.Empty:
            pass
        self.after(60, self.run_pending_calls)

    def progress(self, done, total, text):
        def f():
            self.progress_bar['value'] = 100 * done / max(total, 1)
            self.status.set('%s: %d%%' % (text, 100 * done // total) if total else text)
            if self.progress_window:
                self.progress_window.set_progress(done, total, text)
        self.pending_calls.put(f)

    def run_task(self, text, work, on_success, on_failure=None, window_title=None, notice=None):
        """With window_title, also show the progress window."""
        if self.is_busy:
            return
        self.is_busy = True
        self.status.set(text)
        for b in self.buttons:
            b.state(['disabled'])
        if window_title:
            self.progress_window = ProgressWindow(self, window_title, text, notice or _('card.do_not_remove'))

        def finish(ok, r):
            self.is_busy = False
            if self.progress_window:
                self.progress_window.destroy()
                self.progress_window = None
            self.progress_bar['value'] = 0
            for b in self.buttons:
                b.state(['!disabled'])
            if ok:
                self.status.set(_('status.ready'))
                on_success(r)
            else:
                self.status.set(_('status.error'))
                if on_failure:
                    on_failure()
                messagebox.showerror('GameStick Manager', str(r) or type(r).__name__)

        def run():
            try:
                r, ok = work(), True
            except Exception as e:
                r, ok = e, False
            self.pending_calls.put(lambda: finish(ok, r))
        threading.Thread(target=run, daemon=True).start()

    # ---- opening ----
    def open_in_agent(self):
        if self.agent is None or self.agent.p.poll() is not None:
            self.agent = Agent()
        return self.agent.request('open_image', self.working_image, OFFSET, self.mount_options)

    def open_working_image(self):
        if not os.path.isfile(self.working_image) and not os.path.isfile(self.original):
            self.status.set(_('status.no_image'))
            return

        def t():
            self.prepare_copy()
            return self.open_in_agent()
        self.run_task(_('status.opening_wsl'), t, self.receive_list)

    def prepare_copy(self):
        if os.path.isfile(self.working_image):
            return
        total = os.path.getsize(self.original)
        partial_path = self.working_image + '.partial'
        self.check_space(total)
        with open(self.original, 'rb') as a, open(partial_path, 'wb') as b:
            done = 0
            while True:
                d = a.read(BLOCK_SIZE)
                if not d:
                    break
                b.write(d)
                done += len(d)
                self.progress(done, total, _('status.creating_copy'))
        replace_file(partial_path, self.working_image)

    def check_space(self, n):
        if shutil.disk_usage(self.folder).free < n + 2**30:
            raise AppError(_('error.pc_space', gb=round(n / 2**30 + 1), folder=self.folder))

    def receive_list(self, d, selected=None):
        self.data = d
        self.games = [dict(zip(('console', 'file', 'name', 'size', 'cover'), j)) for j in d['games']]
        self.consoles = d['consoles']
        self.space.set(plural('list.space', len(self.games), free=readable_size(d['free']),
                              total='%.1f' % (d['total'] / 2**30)))
        selected = selected or self.console_list.curselection()
        self.console_list.delete(0, 'end')
        self.console_list.insert('end', ' %s  (%d)' % (_('list.all'), len(self.games)))
        for c in self.consoles:
            self.console_list.insert('end', ' %s  (%d)' % (
                console_name(c), sum(j['console'] == c for j in self.games)))
        self.console_list.selection_set(selected[0] if selected and selected[0] <= len(self.consoles) else 0)
        self.pending()
        self.refresh_list()

    # ---- list ----
    def current_console(self):
        s = self.console_list.curselection()
        return self.consoles[s[0] - 1] if s and s[0] > 0 else None

    def schedule_search(self, *_):
        if self.pending_search:
            self.after_cancel(self.pending_search)
        self.pending_search = self.after(200, self.refresh_list)

    def sort_by(self, col):
        self.sort_order = (col, not self.sort_order[1] if self.sort_order[0] == col else False)
        self.refresh_list()

    def refresh_list(self):
        c, terms = self.current_console(), self.search_text.get().lower().split()
        col, descending = self.sort_order
        self.visible_games = [j for j in self.games if (c is None or j['console'] == c)
                              and all(t in (j['name'] + ' ' + j['file']).lower() for t in terms)]
        self.visible_games.sort(key=lambda j: (j[col].lower() if isinstance(j[col], str) else j[col], j['name'].lower()),
                                reverse=descending)
        self.table.delete(*self.table.get_children())
        for i, j in enumerate(self.visible_games):
            missing = j['size'] < 0
            self.table.insert('', 'end', iid=str(i), tags=('missing',) if missing else (), values=(
                j['name'], j['console'], _('list.file_missing') if missing else readable_size(j['size']),
                _('list.yes') if j['cover'] else ''))
        self.selection_changed()

    def selected_games(self):
        return [self.visible_games[int(i)] for i in self.table.selection()]

    def clear_cover(self, text):
        self.cover_image = None
        self.cover_label.configure(image=self.no_cover, text=text)

    def selection_changed(self):
        s = self.selected_games()
        self.cover_request += 1
        if len(s) != 1:
            self.clear_cover(plural('list.selected', len(s)) if s else _('list.select'))
            self.details.set(_('list.total', size=readable_size(sum(max(j['size'], 0) for j in s))) if s else '')
            return
        j, n = s[0], self.cover_request
        self.details.set('%s\n%s\n%s' % (j['name'], console_label(j['console']), j['file']))
        self.clear_cover('' if j['cover'] else _('list.no_cover'))
        if not j['cover'] or self.is_busy:
            return

        def fetch():
            if n != self.cover_request:
                return
            try:
                b = self.agent.request('cover', j['console'], j['file'], j['name'])
            except Exception:
                b = None
            self.pending_calls.put(lambda: self.set_cover(n, b))
        threading.Thread(target=fetch, daemon=True).start()

    def set_cover(self, n, b):
        if n != self.cover_request:
            return
        try:
            img = tk.PhotoImage(data=b)
            side = self.no_cover.width()
            largest = max(img.width(), img.height())
            if largest > side:
                img = img.subsample(-(-largest // side))
            self.cover_image = img
            self.cover_label.configure(image=img, text='')
        except (tk.TclError, TypeError):
            self.clear_cover(_('list.unreadable_cover'))

    # ---- actions ----
    def ready_to_edit(self):
        if self.is_busy:
            return False
        if not self.consoles:
            messagebox.showinfo('GameStick Manager', _('add.open_first'))
            return False
        return True

    def add_games(self):
        if not self.ready_to_edit():
            return
        paths = filedialog.askopenfilenames(title=_('add.choose'), filetypes=[
            (_('add.games_type'), '*.zip *.nes *.fds *.unf *.sfc *.smc *.fig *.swc *.md *.gen *.smd *.bin *.gb *.gbc *.gba '
             '*.a26 *.a78 *.cue *.pbp *.chd *.iso *.img *.7z *.rar'), (_('add.all_files'), '*.*')])
        if not paths:
            return
        items = [[self.find_console(a), os.path.normpath(a)] for a in self.without_tracks(paths)]
        items = [[c if c in self.consoles else None, a] for c, a in items]
        if any(c is None for c, _ in items):
            default_console = self.current_console() or self.choose_console([a for c, a in items if c is None])
            if not default_console:
                return
            items = [[c or default_console, a] for c, a in items]
        replacements = {a: self.zipped_version(c, a) for c, a in items if ps1_games.needs_conversion(c, a)}
        summary = '\n'.join('%s  →  %s%s' % (os.path.basename(a), console_label(c), self.note(c, a, replacements))
                            for c, a in items[:12])
        if len(items) > 12:
            summary += '\n' + _('list.and_more', n=len(items) - 12)
        if not messagebox.askokcancel(_('button.add'), _('add.confirm', entries=summary)):
            return

        items = self.choose_covers(items, replacements)
        if items is None:
            return

        def finish(d):
            self.delete_temporary()
            self.receive_list(d)
            if d['added']:
                self.pending(True)
            self.status.set(plural('status.added', len(d['added'])))
            if d['failures']:
                messagebox.showwarning(_('add.failures'), '\n'.join(d['failures'][:15]))
        if replacements:
            self.run_task(_('status.preparing'), lambda: self.add_with_ps1(items, replacements), finish, self.delete_temporary,
                          window_title=_('button.add'), notice=_('add.ps1_notice'))
        else:
            self.run_task(_('status.adding'), lambda: self.agent.request('add', items, progress=self.progress), finish,
                          self.delete_temporary)

    @staticmethod
    def find_console(path):
        c = detect(path)
        ext = os.path.splitext(path)[1].lower()
        if c is None and ext in ps1_games.ARCHIVES:  # 7z and rar, even when named .zip
            if any(n.lower().endswith(('.cue', '.pbp')) for n in ps1_games.names_in_archive(path)):
                return 'PS'
        if c is None and ext == '.bin' and ps1_games.is_disc(path):
            return 'PS'
        return c

    @staticmethod
    def without_tracks(paths):
        """If both the .cue and its .bin files were selected, keep only the .cue."""
        listed = set()
        for a in paths:
            if a.lower().endswith('.cue'):
                try:
                    listed |= {os.path.normcase(os.path.join(os.path.dirname(a), n)) for n, _ in ps1_games.read_cue(a)}
                except (AppError, OSError, ValueError, IndexError):
                    pass
        return [a for a in paths if os.path.normcase(a) not in listed]

    def zipped_version(self, console, path):
        """Name of the .zip of this same PS1 game already in the list (it does not run on the stick), or None."""
        base = ' '.join(os.path.splitext(os.path.basename(path))[0].replace(',', ' ').replace('|', ' ').split())
        return next((j['file'] for j in self.games if j['console'] == console and
                     j['file'].lower() in [(base + e).lower() for e in ps1_games.ARCHIVES]), None)

    @staticmethod
    def note(console, path, replacements):
        if replacements.get(path):
            return '  ' + _('add.note_replace')
        if path in replacements:
            return '  ' + _('add.note_convert')
        return '  ' + _('add.note_zip') if needs_zip(console, path) else ''

    def add_with_ps1(self, items, replacements):
        """One game at a time, to avoid filling the PC with temporary files."""
        added, failures, d = [], [], None

        def copying(*progress_args):
            self.progress(0, 0, _('status.copying'))
        for console, path, cover, compress_rom in items:
            name = os.path.basename(path)
            try:
                if path not in replacements:
                    d = self.agent.request('add', [[console, path, cover, compress_rom]], progress=copying)
                else:
                    with ps1_games.Conversion(path, self.progress) as pbp:
                        copying()
                        if replacements[path]:
                            d = self.agent.request('replace', console, replacements[path], pbp)
                            d.update(added=[name], failures=[])
                        else:
                            d = self.agent.request('add', [[console, pbp, cover, False]], progress=copying)
                added += d['added']
                failures += d['failures']
            except (AppError, OSError, ValueError, IndexError) as e:
                failures.append('%s: %s' % (name, e))
        return dict(self.agent.request('list_games'), added=added, failures=failures)

    def choose_covers(self, items, replacements):
        """Return [console, game, cover, zip] for each item, or None if the user gives up."""
        ready, skip = [], False
        for i, (console, path) in enumerate(items):
            name = os.path.splitext(os.path.basename(path))[0]
            data, neighbor = None, os.path.splitext(path)[0] + '.png'
            if os.path.isfile(neighbor):
                try:
                    with open(neighbor, 'rb') as f:
                        data = thumbnails.convert(f.read())
                except (AppError, OSError):
                    data = None
            if data is None and not skip and not replacements.get(path):  # a replacement keeps the current cover
                j = CoverWindow(self, console, name, counter=(i + 1, len(items)))
                self.wait_window(j)
                if j.result == 'cancel':
                    self.delete_temporary()
                    return None
                skip = j.result == 'skip_all'
                data = j.cover
            ready.append([console, path, self.save_temporary(data) if data else None, needs_zip(console, path)])
        return ready

    def save_temporary(self, data):
        fd, path = tempfile.mkstemp(prefix='gamestick_cover_', suffix='.png')
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
        self.temporary_files.append(path)
        return path

    def delete_temporary(self):
        for t in self.temporary_files:
            try:
                os.remove(t)
            except OSError:
                pass
        self.temporary_files = []

    def choose_console(self, paths):
        return self.choose(_('add.which_console'), _('add.unknown_console', entries='\n'.join(
            os.path.basename(a) for a in paths[:8])), [(console_label(c), c) for c in self.consoles])

    def choose(self, title, text, options):
        j = tk.Toplevel(self)
        j.title(title)
        j.transient(self)
        j.resizable(False, False)
        f = ttk.Frame(j, padding=16)
        f.pack()
        ttk.Label(f, text=text, wraplength=420, justify='left').pack(anchor='w')
        combo = ttk.Combobox(f, values=[t for t, _ in options], state='readonly', width=36)
        combo.current(0)
        combo.pack(pady=12, anchor='w')
        r = []

        def ok():
            r.append(options[combo.current()][1])
            j.destroy()
        ttk.Button(f, text=_('button.cancel'), command=j.destroy).pack(side='right')
        ttk.Button(f, text=_('button.continue'), command=ok).pack(side='right', padx=6)
        j.grab_set()
        self.wait_window(j)
        return r[0] if r else None

    def remove_games(self):
        if not self.ready_to_edit():
            return
        s = self.selected_games()
        if not s:
            messagebox.showinfo(_('button.remove'), _('remove.select'))
            return
        text = '\n'.join(j['name'] for j in s[:12]) + ('\n' + _('list.and_more', n=len(s) - 12) if len(s) > 12 else '')
        text = plural('remove.confirm', len(s), entries=text)
        if any(j['console'] == 'ARCADE' for j in s):
            text += '\n\n' + _('remove.arcade')
        if not messagebox.askokcancel(_('button.remove'), text, icon='warning'):
            return
        items = [[j['console'], j['file']] for j in s]

        def finish(d):
            self.pending(True)
            self.receive_list(d)
            self.status.set(plural('status.removed', d['removed']))
        self.run_task(_('status.removing'), lambda: self.agent.request('remove', items, progress=self.progress), finish)

    def change_cover(self):
        if not self.ready_to_edit():
            return
        s = self.selected_games()
        if len(s) != 1:
            messagebox.showinfo(_('button.change_cover'), _('cover.select_one'))
            return
        game = s[0]
        # Arcade files are named with codes (kof97); the menu name gives better results
        j = CoverWindow(self, game['console'], game['name'])
        self.wait_window(j)
        if not j.cover:
            return
        path = self.save_temporary(j.cover)

        def finish(d):
            self.delete_temporary()
            self.pending(True)
            self.receive_list(d)
            self.status.set(_('status.cover_changed'))
        self.run_task(_('status.changing_cover'), lambda: self.agent.request(
            'change_cover', game['console'], game['file'], game['name'], path), finish, self.delete_temporary)

    # ---- card ----
    def ask_drive(self):
        if not WINDOWS:
            messagebox.showinfo(_('card.title'), _('card.windows_only'))
            return None
        drives = removable_drives()
        if not drives:
            messagebox.showinfo(_('card.title'), _('card.not_found'))
            return None
        return self.choose(_('card.which'), _('card.choose'), [(_('card.drive', letter=x), x) for x in drives])

    def close_in_agent(self):
        if self.agent and self.agent.p.poll() is None:
            self.agent.request('close')

    def read_card(self):
        if self.is_busy:
            return
        if self.pending() and not messagebox.askokcancel(
                _('button.read'), _('card.read_discards'), icon='warning'):
            return
        letter = self.ask_drive()
        if not letter:
            return
        destination = self.working_image if os.path.isfile(self.original) else self.original

        def t():
            self.check_space(os.path.getsize(self.original) if os.path.isfile(self.original) else 8 * 2**30)
            self.close_in_agent()
            run_on_card('read', letter, destination, self.progress)
            if destination == self.working_image and os.path.exists(self.pending_marker):
                os.remove(self.pending_marker)
            self.prepare_copy()
            self.progress(0, 0, _('status.opening_image'))
            return self.open_in_agent()
        self.run_task(_('status.permission'), t, self.receive_list, self.reopen,
                      window_title=_('button.read'))

    def write_card(self):
        if not self.ready_to_edit():
            return
        if not messagebox.askokcancel(
                _('button.write'), _('card.write_confirm'), icon='warning'):
            return
        letter = self.ask_drive()
        if not letter:
            return

        def t():
            self.close_in_agent()
            n = run_on_card('write', letter, self.working_image, self.progress)
            if os.path.exists(self.pending_marker):
                os.remove(self.pending_marker)
            self.progress(0, 0, _('status.opening_image'))
            return n, self.open_in_agent()

        def finish(r):
            self.receive_list(r[1])
            messagebox.showinfo(_('button.write'), _('card.written', mb=r[0] * BLOCK_SIZE // 2**20))
        self.run_task(_('status.permission'), t, finish, self.reopen,
                      window_title=_('button.write'))

    def reopen(self):
        """After a card failure, show the working image again."""
        if os.path.isfile(self.working_image):
            self.after(100, self.open_working_image)

    def on_close(self):
        if self.is_busy:
            messagebox.showinfo('GameStick Manager', _('close.wait'))
            return
        if self.pending() and not messagebox.askokcancel(
                _('close.title'), _('close.confirm')):
            return
        if self.agent:
            self.agent.shut_down()
        self.destroy()
