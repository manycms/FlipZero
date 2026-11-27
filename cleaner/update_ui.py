"""Small modal explaining a signed release in everyday language."""
from __future__ import annotations
import tkinter as tk


def update_dialog(root, palette: dict, current: str, manifest: dict, *, text_ru: bool = True) -> str:
    """Return 'install', 'later', or 'skip'. Does not update automatically."""
    is_ru = text_ru
    win = tk.Toplevel(root)
    win.title("Обновление FlipZero" if is_ru else "FlipZero update")
    win.transient(root)
    win.resizable(False, False)
    win.configure(bg=palette["surface"])
    win.grab_set()
    win.protocol("WM_DELETE_WINDOW", lambda: set_result("later"))
    result = tk.StringVar(master=win, value="later")

    box = tk.Frame(win, bg=palette["surface"], padx=26, pady=26)
    box.pack(fill="both", expand=True)
    tk.Label(box, text=("Доступна новая версия" if is_ru else "A new version is available"),
             bg=palette["surface"], fg=palette["text"], font=("Segoe UI Semibold", 17)).pack(anchor="w")
    tk.Label(box, text=f'FlipZero {current}  →  {manifest["version"]}',
             bg=palette["surface"], fg=palette["muted"], font=("Segoe UI", 10)).pack(anchor="w", pady=(6, 16))
    notes = manifest.get("notes", [])[:5]
    for note in notes:
        tk.Label(box, text="•  " + note, bg=palette["surface"], fg=palette["text"],
                 font=("Segoe UI", 10), anchor="w", justify="left", wraplength=390).pack(anchor="w", pady=(0, 7))

    buttons = tk.Frame(box, bg=palette["surface"])
    buttons.pack(fill="x", pady=(16, 0))

    def set_result(value):
        result.set(value)
        win.destroy()

    tk.Button(buttons, text=("Обновить" if is_ru else "Update"), command=lambda: set_result("install"),
              bg=palette["primary"], fg="#FFFFFF", font=("Segoe UI Semibold", 10),
              activebackground=palette["primary"], activeforeground="#FFFFFF", bd=0,
              padx=19, pady=10, highlightthickness=0).pack(side="left")
    tk.Button(buttons, text=("Позже" if is_ru else "Later"), command=lambda: set_result("later"),
              bg=palette["elevated"], fg=palette["text"], bd=0,
              padx=16, pady=10, highlightthickness=0).pack(side="left", padx=(8, 0))
    tk.Button(box, text=("Пропустить эту версию" if is_ru else "Skip this version"),
              command=lambda: set_result("skip"), bg=palette["surface"], fg=palette["muted"],
              bd=0, font=("Segoe UI", 9), anchor="w", padx=0, pady=4,
              highlightthickness=0).pack(anchor="w", pady=(12, 0))
    win.update_idletasks()
    width, height = max(460, win.winfo_reqwidth()), win.winfo_reqheight()
    x = root.winfo_rootx() + (root.winfo_width() - width) // 2
    y = root.winfo_rooty() + (root.winfo_height() - height) // 2
    win.geometry(f"{width}x{height}+{max(0,x)}+{max(0,y)}")
    win.wait_window()
    return result.get()
