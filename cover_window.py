"""Window that shows 6 thumbnails from the internet for the user to choose one."""
import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import thumbnails
from common import AppError, console_label
from i18n import _

COLUMNS, ROWS = 3, 2
PER_PAGE = COLUMNS * ROWS
finder = thumbnails.ThumbnailFinder()  # one for the whole program, so the indexes are reused


class CoverWindow(tk.Toplevel):
    """After it closes: .cover holds the PNG (or None) and .result tells what the user did."""

    def __init__(self, parent, console, name, counter=None):
        super().__init__(parent)
        self.parent, self.console = parent, console
        self.cover = None
        self.result = 'cancel'
        self.adding = counter is not None
        self.request_id = 0
        self.results, self.next_position, self.seen = [], 0, set()
        self.pngs, self.photos = {}, {}
        self.chosen = None
        self.title(_('cover.title_counter', current=counter[0], total=counter[1]) if counter and counter[1] > 1
                   else _('cover.title'))
        self.transient(parent)
        self.resizable(False, False)
        self.thumb_width = int(230 * self.winfo_fpixels('1i') / 96)
        self.build(name, counter)
        self.bind('<Escape>', lambda e: self.destroy())
        self.grab_set()
        self.search()

    def build(self, name, counter):
        f = ttk.Frame(self, padding=14)
        f.pack()
        ttk.Label(f, text=console_label(self.console)).pack(anchor='w')
        row = ttk.Frame(f)
        row.pack(fill='x', pady=(4, 10))
        self.query = tk.StringVar(value=name)
        entry = ttk.Entry(row, textvariable=self.query)
        entry.pack(side='left', fill='x', expand=True)
        entry.bind('<Return>', lambda e: self.search())
        ttk.Button(row, text=_('cover.search'), command=self.search).pack(side='left', padx=(6, 0))

        grid_frame = ttk.Frame(f)
        grid_frame.pack()
        self.blank_image = tk.PhotoImage(width=self.thumb_width, height=self.thumb_width // 2)
        self.cells = []
        for i in range(PER_PAGE):
            q = tk.Frame(grid_frame, borderwidth=0, highlightthickness=3)
            q.grid(row=i // COLUMNS, column=i % COLUMNS, padx=4, pady=4)
            label = tk.Label(q, image=self.blank_image, compound='center', background='#222222', foreground='#cccccc',
                             cursor='hand2')
            label.pack()
            caption = ttk.Label(q, width=1, anchor='center')
            caption.pack(fill='x')
            for w in (label, caption):
                w.bind('<Button-1>', lambda e, n=i: self.pick(n))
                w.bind('<Double-Button-1>', lambda e, n=i: self.confirm(n))
            self.cells.append((q, label, caption))
        self.normal_color = self.cells[0][0].cget('background')

        self.notice = tk.StringVar()
        ttk.Label(f, textvariable=self.notice, wraplength=self.thumb_width * 3, justify='left').pack(anchor='w', pady=(8, 8))
        footer = ttk.Frame(f)
        footer.pack(fill='x')
        self.more_button = ttk.Button(footer, text=_('cover.more'), command=self.show_more)
        self.more_button.pack(side='left')
        ttk.Button(footer, text=_('cover.from_computer'), command=self.from_computer).pack(side='left', padx=6)
        self.use_button = ttk.Button(footer, text=_('cover.use'), command=lambda: self.confirm(self.chosen))
        self.use_button.pack(side='right')
        if self.adding:
            ttk.Button(footer, text=_('cover.none'), command=lambda: self.finish('skip')).pack(side='right', padx=6)
            if counter[1] > counter[0]:
                ttk.Button(footer, text=_('cover.skip_all'), command=lambda: self.finish('skip_all')).pack(side='right')
        else:
            ttk.Button(footer, text=_('button.cancel'), command=self.destroy).pack(side='right', padx=6)
        self.clear('')

    # ---- search ----
    def clear(self, text):
        self.pngs, self.photos, self.chosen = {}, {}, None
        for q, label, caption in self.cells:
            q.configure(highlightbackground=self.normal_color)
            label.configure(image=self.blank_image, text=text)
            caption.configure(text='')
        self.use_button.state(['disabled'])
        self.more_button.state(['disabled'])

    def in_window(self, request_id, f):
        """Run f in the window thread, if the window still exists and the search has not changed."""
        def guarded():
            if self.winfo_exists() and request_id == self.request_id:
                f()
        self.parent.pending_calls.put(guarded)

    def search(self):
        self.request_id += 1
        n, query = self.request_id, self.query.get()
        self.clear('')
        self.notice.set(_('cover.searching'))

        def t():
            try:
                found, error = finder.search(self.console, query), None
            except Exception as e:
                found, error = [], str(e) if isinstance(e, AppError) else _('cover.failed', error=e)
            self.in_window(n, lambda: self.results_arrived(found, error))
        threading.Thread(target=t, daemon=True).start()

    def results_arrived(self, found, error):
        self.results, self.next_position, self.seen = found, 0, set()
        if error or not found:
            self.notice.set(error or _('cover.nothing_found'))
            return
        self.show_page()

    def show_more(self):
        if self.next_position >= len(self.results):  # no more results: back to the start
            self.next_position, self.seen = 0, set()
        self.show_page()

    def show_page(self):
        self.request_id += 1
        n = self.request_id
        results, start, seen = self.results, self.next_position, self.seen
        self.clear(_('cover.loading'))
        self.notice.set(_('cover.hint'))

        def t():
            next_position = finder.download_many(results, start, PER_PAGE, seen, lambda i, item, png: self.in_window(
                n, lambda: self.image_arrived(i, item, png)))
            self.in_window(n, lambda: self.page_finished(start, next_position))
        threading.Thread(target=t, daemon=True).start()

    def page_finished(self, start, next_position):
        self.next_position = next_position
        if not self.pngs:
            self.notice.set(_('cover.no_internet'))
        elif start > 0 or next_position < len(self.results):
            self.more_button.state(['!disabled'])

    def image_arrived(self, i, item, png):
        label, caption = self.cells[i][1:]
        if not png:
            label.configure(text='')
            return
        caption.configure(text='%s: %s' % (_('cover.type.' + item['type']), item['name']))
        self.pngs[i] = png
        self.photos[i] = tk.PhotoImage(data=thumbnails.shrink(png, self.thumb_width))
        label.configure(image=self.photos[i], text='')

    # ---- choice ----
    def pick(self, i):
        if i not in self.pngs:
            return
        self.chosen = i
        for n, (q, *rest) in enumerate(self.cells):
            q.configure(highlightbackground='#0078d4' if n == i else self.normal_color)
        self.use_button.state(['!disabled'])

    def confirm(self, i):
        if i in self.pngs:
            self.cover = self.pngs[i]
            self.finish('ok')

    def from_computer(self):
        a = filedialog.askopenfilename(parent=self, title=_('cover.choose_image'), filetypes=[
            (_('cover.images_type'), '*.png *.jpg *.jpeg *.webp *.bmp *.gif'), (_('add.all_files'), '*.*')])
        if not a:
            return
        try:
            with open(os.path.normpath(a), 'rb') as f:
                self.cover = thumbnails.convert(f.read())
        except (AppError, OSError) as e:
            messagebox.showerror(_('cover.error'), str(e), parent=self)
            return
        self.finish('ok')

    def finish(self, result):
        self.result = result
        self.destroy()
