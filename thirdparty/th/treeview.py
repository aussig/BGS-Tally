import tkinter as tk
from tkinter import ttk
from typing import Any, Callable
from theme import theme  # type: ignore
from config import config  # type: ignore

class _ThemeHook(tk.Frame):
    """ Unmapped frame that calls back whenever EDMC's theme recolours it """
    def __init__(self, master:tk.Misc, cb:Callable) -> None:
        tk.Frame.__init__(self, master)
        self._cb:Callable = cb
        theme.register(self)
        if getattr(theme, 'current', None): cb()

    def configure(self, cnf=None, **kw) -> Any:
        result = super().configure(cnf, **kw)
        if 'background' in kw or (isinstance(cnf, dict) and 'background' in cnf): self._cb()
        return result

class Treeview(ttk.Treeview):
    """ A treeview that switches to a dark style in EDMC's dark themes """
    def __init__(self, master:tk.Misc, **kw) -> None:
        ttk.Treeview.__init__(self, master, **kw)
        self._base:str = kw.get('style') or 'Treeview'
        _ThemeHook(self, self._restyle)

    def _restyle(self) -> None:
        c:dict = getattr(theme, 'current', None) or {}
        if not c or config.get_int('theme') == 0:
            self.configure(style=self._base)
            return

        dark:str = f"thDark.{self._base}"
        s:ttk.Style = ttk.Style()
        s.configure(dark, background=c['background'], fieldbackground=c['background'], foreground=c['foreground'])
        s.map(dark, background=[('selected', c['activebackground'])], foreground=[('selected', c['activeforeground'])])
        # Native heading cells ignore background, so borrow clam's
        try: s.element_create("thDark.Treeheading.cell", "from", "clam", "Treeheading.cell")
        except tk.TclError: pass # already made by this or another plugin's copy

        head:str = f"{dark}.Heading"
        s.layout(head, [("thDark.Treeheading.cell", {'sticky': 'nswe'}),
                        ("Treeheading.border", {'sticky': 'nswe', 'children': [("Treeheading.padding", {'sticky': 'nswe', 'children': [
                            ("Treeheading.image", {'side': 'right', 'sticky': ''}), ("Treeheading.text", {'sticky': 'we'})]})]})])
        s.configure(head, background=c['background'], foreground=c['foreground'], lightcolor=c['background'], darkcolor=c['background'],
                    bordercolor=c.get('disabledforeground', c['foreground']))
        s.map(head, background=[('active', c['activebackground'])], foreground=[('active', c['activeforeground'])])
        self.configure(style=dark)
