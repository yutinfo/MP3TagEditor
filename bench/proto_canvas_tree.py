"""Ceiling check for PERF-PLAN.md phase 4B: one tk.Canvas with pooled canvas items
instead of a pool of customtkinter row widgets.

    PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe bench/proto_canvas_tree.py

This is a throwaway measurement, not the implementation: colours are hardcoded here
only to keep it short. The real renderer must resolve the C_* tokens per appearance
mode and apply the customtkinter widget scaling factor.
"""
import time
import tkinter as tk
import tkinter.font as tkfont

import customtkinter as ctk

ROW_H, ROWS, WIDTH = 33, 20, 340

root = ctk.CTk()
root.geometry("400x700+20000+20000")
print("ctk widget scaling:", ctk.ScalingTracker.get_widget_scaling(root))

font = tkfont.Font(family="Leelawadee UI", size=-12)
bold = tkfont.Font(family="Leelawadee UI", size=-12, weight="bold")
canvas = tk.Canvas(root, width=WIDTH, height=ROWS * ROW_H, highlightthickness=0, bg="#161b22")
canvas.pack(fill="both", expand=True)

slots = []
for i in range(ROWS):
    y = i * ROW_H
    slots.append((
        canvas.create_rectangle(0, y, WIDTH, y + ROW_H, outline="", fill=""),        # row bg
        canvas.create_rectangle(14, y + 8, 30, y + 24, outline="#30363d", width=2),  # checkbox
        canvas.create_text(22, y + 16, text="", fill="white", font=bold),            # tick
        canvas.create_text(40, y + 16, text="", fill="#8b949e", font=bold),          # arrow
        canvas.create_text(52, y + 16, text="", anchor="w", fill="#e6edf3", font=font),
        canvas.create_text(WIDTH - 8, y + 16, text="", anchor="e", fill="#8b949e", font=bold),
    ))
root.update()
names = [f"{i:02d} - เพลงรักคิดถึงทะเลดาว {i}.mp3" for i in range(5000)]


def paint(first: int, active: int) -> None:
    configure, coords = canvas.itemconfigure, canvas.coords
    for i, (bg, box, tick, arrow, name, count) in enumerate(slots):
        index = first + i
        folder = index % 21 == 0
        x = 14 + (0 if folder else 40)
        coords(box, x, i * ROW_H + 8, x + 16, i * ROW_H + 24)
        coords(tick, x + 8, i * ROW_H + 16)
        coords(name, x + (38 if folder else 24), i * ROW_H + 16)
        configure(bg, fill="#1d3a6e" if index == active else "")
        configure(box, fill="#3b82f6" if index % 3 else "")
        configure(tick, text="✓" if index % 3 else "")
        configure(arrow, text="▾" if folder else "")
        configure(name, text=names[index], font=bold if folder else font,
                  fill="#93c5fd" if index == active else "#e6edf3")
        configure(count, text="20/20" if folder else "")


def bench(label, fn, runs=200):
    start = time.perf_counter()
    for k in range(runs):
        fn(k)
        root.update_idletasks()
    print(f"{label:<52} {(time.perf_counter() - start) / runs * 1000:8.3f} ms")


bench("full repaint of 20 rows (no diffing)", lambda k: paint(k * 3 % 4000, k * 3 % 4000 + 5))
bench("selection change only", lambda k: (
    canvas.itemconfigure(slots[k % ROWS][0], fill="#1d3a6e"),
    canvas.itemconfigure(slots[(k - 1) % ROWS][0], fill="")))
root.destroy()
