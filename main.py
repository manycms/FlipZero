"""Entrypoint for the Windows source installation and packaged .exe."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox

from cleaner.ui import CleanerUI
from cleaner.windows import SingleInstance


def main() -> None:
    try:
        singleton = SingleInstance()
    except RuntimeError as exc:
        root = tk.Tk()
        root.withdraw()
        messagebox.showwarning("FlipZero", str(exc))
        root.destroy()
        return
    root = tk.Tk()
    try:
        CleanerUI(root)
        root.mainloop()
    except Exception as exc:
        messagebox.showerror("FlipZero", f"Не удалось запустить интерфейс: {type(exc).__name__}")
        raise
    finally:
        singleton.close()


if __name__ == "__main__":
    main()
