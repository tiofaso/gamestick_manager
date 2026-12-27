"""Window that shows the progress of reading or writing the card."""
import time
import tkinter as tk
from tkinter import ttk

from common import readable_size
from i18n import _, plural


def readable_time(s):
    if s < 60:
        return _('progress.under_a_minute')
    return plural('progress.minutes', round(s / 60))


class ProgressWindow(tk.Toplevel):
    def __init__(self, parent, title, text, notice):
        super().__init__(parent)
        self.title(title)
        self.transient(parent)
        self.resizable(False, False)
        self.protocol('WM_DELETE_WINDOW', lambda: None)  # closes by itself when the task ends
        scale = self.winfo_fpixels('1i') / 96
        width = int(440 * scale)
        f = ttk.Frame(self, padding=int(18 * scale))
        f.pack()
        self.stage = tk.StringVar(value=text)
        self.percent = tk.StringVar()
        self.details = tk.StringVar()
        ttk.Label(f, textvariable=self.stage, wraplength=width).pack(anchor='w')
        ttk.Label(f, textvariable=self.percent, font=('Segoe UI', 22)).pack(pady=(int(8 * scale), 0))
        self.progress_bar = ttk.Progressbar(f, length=width, mode='indeterminate')
        self.progress_bar.pack(pady=int(8 * scale))
        self.progress_bar.start(15)
        ttk.Label(f, textvariable=self.details).pack(anchor='w')
        ttk.Label(f, text=notice, foreground='#a14a00').pack(
            anchor='w', pady=(int(10 * scale), 0))
        self.phase, self.last_done, self.started_at = None, 0, 0
        self.update_idletasks()
        self.geometry('+%d+%d' % (parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2,
                                  parent.winfo_rooty() + (parent.winfo_height() - self.winfo_reqheight()) // 3))
        self.grab_set()

    def set_progress(self, done, total, text):
        """total 0 = not measurable yet: the bar just keeps moving."""
        self.stage.set(text)
        if not total:
            if str(self.progress_bar['mode']) != 'indeterminate':
                self.progress_bar.configure(mode='indeterminate')
                self.progress_bar.start(15)
            self.percent.set('')
            self.details.set('')
            self.phase = None
            return
        if total != self.phase or done < self.last_done:  # another stage started
            self.phase, self.started_at, self.origin = total, time.time(), done
            self.progress_bar.stop()
            self.progress_bar.configure(mode='determinate')
        self.last_done = done
        self.progress_bar['value'] = 100 * done / total
        self.percent.set('%d%%' % (100 * done // total))
        line = _('progress.amount', done=readable_size(done), total=readable_size(total))
        elapsed, advanced = time.time() - self.started_at, done - self.origin
        if elapsed > 5 and advanced > 0 and done < total:
            line += '   |   ' + _('progress.remaining', remaining=readable_time(elapsed * (total - done) / advanced))
        self.details.set(line)
