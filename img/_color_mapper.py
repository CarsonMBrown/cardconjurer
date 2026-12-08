#!/usr/bin/env python3
"""
Color Map Transfer
==================
1. Load Image 1 (the image you want to recolor) and build a palette from it.
2. Load Image 2 (the color source). Each palette color is linked to an (x, y)
   location in Image 2, either auto-matched or picked by clicking.
3. Save the map as JSON if you like.
4. Load one or more Image 3 templates (same layout as Image 2). For each one,
   the colors at the same relative (x, y) spots are sampled and used to
   repaint Image 1, producing one result image per template. Image 1's
   transparency (alpha channel) is carried over to every result.

Requires:  pip install pillow numpy
Run:       python color_mapper.py
"""

import json
import os
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import numpy as np
from PIL import Image, ImageTk


# --------------------------------------------------------------------------
# Image / color helpers
# --------------------------------------------------------------------------
def kmeans_palette(arr, k, iters=20, seed=0, max_samples=60000):
    """Simple k-means (k-means++ init) on an HxWx3 array. Returns kx3 uint8."""
    rng = np.random.default_rng(seed)
    pts = arr.reshape(-1, 3).astype(np.float32)
    if len(pts) > max_samples:
        pts = pts[rng.choice(len(pts), max_samples, replace=False)]

    # k-means++ initialisation
    centers = [pts[rng.integers(len(pts))]]
    for _ in range(1, k):
        c = np.array(centers)
        d = np.min(((pts[:, None, :] - c[None]) ** 2).sum(2), axis=1)
        total = d.sum()
        p = d / total if total > 0 else None
        centers.append(pts[rng.choice(len(pts), p=p)])
    centers = np.array(centers, dtype=np.float32)

    for _ in range(iters):
        d = ((pts[:, None, :] - centers[None]) ** 2).sum(2)
        lab = d.argmin(1)
        new = centers.copy()
        for i in range(k):
            m = lab == i
            if m.any():
                new[i] = pts[m].mean(0)
        if np.allclose(new, centers, atol=0.5):
            centers = new
            break
        centers = new

    # sort dark -> light so the list is stable and readable
    lum = centers @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    centers = centers[np.argsort(lum)]
    return np.clip(np.round(centers), 0, 255).astype(np.uint8)


def assign_labels(arr, palette, chunk=250_000):
    """Index of the nearest palette color for every pixel. Returns HxW int."""
    h, w, _ = arr.shape
    flat = arr.reshape(-1, 3).astype(np.float32)
    pal = palette.astype(np.float32)
    pal_sq = (pal ** 2).sum(1)
    out = np.empty(len(flat), dtype=np.int32)
    for s in range(0, len(flat), chunk):
        x = flat[s:s + chunk]
        d = (x ** 2).sum(1)[:, None] - 2 * x @ pal.T + pal_sq[None]
        out[s:s + chunk] = d.argmin(1)
    return out.reshape(h, w)


def auto_match(img2, palette, max_dim=300):
    """For each palette color, find the closest-colored pixel in img2.
    Returns list of (rel_x, rel_y)."""
    small = img2.copy()
    small.thumbnail((max_dim, max_dim), Image.LANCZOS)
    a = np.asarray(small, dtype=np.float32)
    h, w, _ = a.shape
    flat = a.reshape(-1, 3)
    coords = []
    for col in palette.astype(np.float32):
        idx = int(((flat - col) ** 2).sum(1).argmin())
        y, x = divmod(idx, w)
        coords.append(((x + 0.5) / w, (y + 0.5) / h))
    return coords


def sample_color(img, rx, ry, radius):
    """Average color in a (2r+1)^2 neighbourhood around relative (rx, ry)."""
    w, h = img.size
    x = min(max(int(rx * w), 0), w - 1)
    y = min(max(int(ry * h), 0), h - 1)
    box = (max(x - radius, 0), max(y - radius, 0),
           min(x + radius + 1, w), min(y + radius + 1, h))
    region = np.asarray(img.crop(box), dtype=np.float32)
    return region.reshape(-1, 3).mean(0)


def hex_of(rgb):
    r, g, b = [int(v) for v in rgb]
    return f"#{r:02x}{g:02x}{b:02x}"


def text_color_for(rgb):
    r, g, b = rgb
    return "#000000" if (0.299 * r + 0.587 * g + 0.114 * b) > 140 else "#ffffff"


def save_image(img, path):
    """Save, flattening onto white if the format (JPEG/BMP) has no alpha."""
    if img.mode == "RGBA" and path.lower().endswith((".jpg", ".jpeg", ".bmp")):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.getchannel("A"))
        img = bg
    img.save(path)


# --------------------------------------------------------------------------
# Image preview widget
# --------------------------------------------------------------------------
class ImagePanel(ttk.LabelFrame):
    def __init__(self, master, title, on_click=None):
        super().__init__(master, text=title)
        self.canvas = tk.Canvas(self, bg="#222222", width=340, height=300,
                                highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.img = None
        self.tkimg = None
        self.markers = []  # (index, rel_x, rel_y, hex)
        self.on_click = on_click
        self.ox = self.oy = 0
        self.dw = self.dh = 1
        self.canvas.bind("<Configure>", lambda e: self.redraw())
        self.canvas.bind("<Button-1>", self._click)

    def set_image(self, img):
        self.img = img
        self.redraw()

    def set_markers(self, markers):
        self.markers = markers
        self.redraw()

    def redraw(self):
        c = self.canvas
        c.delete("all")
        cw, ch = c.winfo_width(), c.winfo_height()
        if self.img is None:
            c.create_text(cw // 2, ch // 2, text="(no image)", fill="#888888")
            return
        iw, ih = self.img.size
        s = min(cw / iw, ch / ih)
        self.dw, self.dh = max(1, int(iw * s)), max(1, int(ih * s))
        self.ox, self.oy = (cw - self.dw) // 2, (ch - self.dh) // 2
        self.tkimg = ImageTk.PhotoImage(
            self.img.resize((self.dw, self.dh), Image.LANCZOS))
        c.create_image(self.ox, self.oy, anchor="nw", image=self.tkimg)
        for i, rx, ry, hx in self.markers:
            x, y = self.ox + rx * self.dw, self.oy + ry * self.dh
            c.create_oval(x - 7, y - 7, x + 7, y + 7, outline="black", width=3)
            c.create_oval(x - 7, y - 7, x + 7, y + 7, outline="white", width=1)
            c.create_text(x + 12, y - 10, text=str(i + 1), fill="white",
                          font=("TkDefaultFont", 9, "bold"))

    def _click(self, e):
        if self.img is None or self.on_click is None:
            return
        rx = (e.x - self.ox) / self.dw
        ry = (e.y - self.oy) / self.dh
        if 0 <= rx <= 1 and 0 <= ry <= 1:
            self.on_click(rx, ry)


# --------------------------------------------------------------------------
# Main application
# --------------------------------------------------------------------------
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Color Map Transfer")
        self.geometry("1280x760")

        self.img1 = self.img2 = None
        self.alpha1 = None           # Image 1's alpha channel (PIL 'L'), if it has one
        self.templates = []          # list of (filename, PIL image)
        self.results = []            # parallel to templates: PIL image or None
        self.result = None           # currently displayed result
        self.palette = None          # kx3 uint8 (colors found in image 1)
        self.coords = []             # list of (rel_x, rel_y) or None

        self.n_colors = tk.IntVar(value=8)
        self.radius = tk.IntVar(value=2)
        self.keep_detail = tk.BooleanVar(value=False)
        self.keep_alpha = tk.BooleanVar(value=True)

        self._build_ui()

    # ------------------------------------------------------------- UI build
    def _build_ui(self):
        top = ttk.Frame(self, padding=6)
        top.pack(fill="x")
        ttk.Button(top, text="1. Load Image 1 (target)",
                   command=lambda: self.load_image(1)).pack(side="left", padx=2)
        ttk.Button(top, text="2. Load Image 2 (color source)",
                   command=lambda: self.load_image(2)).pack(side="left", padx=2)
        ttk.Button(top, text="3. Add Image 3 template(s)\u2026",
                   command=self.load_templates).pack(side="left", padx=2)

        opts = ttk.Frame(self, padding=(6, 0))
        opts.pack(fill="x")
        ttk.Label(opts, text="Colors:").pack(side="left")
        ttk.Spinbox(opts, from_=2, to=32, width=4,
                    textvariable=self.n_colors).pack(side="left", padx=(2, 8))
        ttk.Button(opts, text="Build palette from Image 1",
                   command=self.build_palette).pack(side="left", padx=2)
        ttk.Button(opts, text="Auto-match to Image 2",
                   command=self.do_auto_match).pack(side="left", padx=2)
        ttk.Separator(opts, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Label(opts, text="Sample radius (px):").pack(side="left")
        ttk.Spinbox(opts, from_=0, to=50, width=4,
                    textvariable=self.radius).pack(side="left", padx=(2, 8))
        ttk.Checkbutton(opts, text="Keep original shading/detail",
                        variable=self.keep_detail).pack(side="left", padx=4)
        ttk.Checkbutton(opts, text="Use Image 1 transparency",
                        variable=self.keep_alpha).pack(side="left", padx=4)

        act = ttk.Frame(self, padding=6)
        act.pack(fill="x")
        ttk.Button(act, text="Save map (JSON)",
                   command=self.save_map).pack(side="left", padx=2)
        ttk.Button(act, text="Load map (JSON)",
                   command=self.load_map).pack(side="left", padx=2)
        ttk.Separator(act, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(act, text="Apply to all Image 3s \u2192 recolor Image 1",
                   command=self.apply).pack(side="left", padx=2)
        ttk.Button(act, text="Save selected result",
                   command=self.save_result).pack(side="left", padx=2)
        ttk.Button(act, text="Save all results\u2026",
                   command=self.save_all).pack(side="left", padx=2)

        body = ttk.Frame(self, padding=6)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        body.columnconfigure(2, weight=0)
        body.rowconfigure(0, weight=1)
        body.rowconfigure(1, weight=1)

        self.p1 = ImagePanel(body, "Image 1 (target)")
        self.p2 = ImagePanel(body, "Image 2 (click to set the selected color's location)",
                             on_click=self.on_click_img2)
        self.p3 = ImagePanel(body, "Image 3 (new template)")
        self.pr = ImagePanel(body, "Result")
        self.p1.grid(row=0, column=0, sticky="nsew", padx=3, pady=3)
        self.p2.grid(row=0, column=1, sticky="nsew", padx=3, pady=3)
        self.p3.grid(row=1, column=1, sticky="nsew", padx=3, pady=3)
        self.pr.grid(row=1, column=0, sticky="nsew", padx=3, pady=3)

        right = ttk.Frame(body)
        right.grid(row=0, column=2, rowspan=2, sticky="ns", padx=3, pady=3)
        side = ttk.LabelFrame(right, text="Palette \u2192 Image 2 location")
        side.pack(fill="both", expand=True)
        self.listbox = tk.Listbox(side, width=34, exportselection=False,
                                  font=("Courier", 10), activestyle="none",
                                  selectbackground="#0078d7",
                                  selectforeground="#ffffff")
        self.listbox.pack(fill="y", expand=True, padx=4, pady=4)
        ttk.Label(side, text="Select a row, then click\nImage 2 to set its location.",
                  justify="left").pack(padx=4, pady=(0, 6))

        tf = ttk.LabelFrame(right, text="Image 3 templates (\u2713 = result ready)")
        tf.pack(fill="x", pady=(6, 0))
        self.tlist = tk.Listbox(tf, width=34, height=8, exportselection=False,
                                activestyle="none")
        self.tlist.pack(fill="x", padx=4, pady=4)
        self.tlist.bind("<<ListboxSelect>>", lambda e: self.on_template_select())
        trow = ttk.Frame(tf)
        trow.pack(fill="x", padx=4, pady=(0, 4))
        ttk.Button(trow, text="Remove selected",
                   command=self.remove_template).pack(side="left", padx=2)
        ttk.Button(trow, text="Clear all",
                   command=self.clear_templates).pack(side="left", padx=2)

        self.status = tk.StringVar(value="Load Image 1 and Image 2 to begin.")
        ttk.Label(self, textvariable=self.status, relief="sunken",
                  anchor="w", padding=4).pack(fill="x", side="bottom")

    # ------------------------------------------------------------- actions
    def set_status(self, msg):
        self.status.set(msg)
        self.update_idletasks()

    def load_image(self, which):
        path = filedialog.askopenfilename(
            title=f"Select Image {which}",
            filetypes=[("Images", "*.png *.jpg *.jpeg *.bmp *.gif *.webp *.tif *.tiff"),
                       ("All files", "*.*")])
        if not path:
            return
        try:
            raw = Image.open(path).convert("RGBA")
            img = raw.convert("RGB")
        except Exception as e:
            messagebox.showerror("Error", f"Could not open image:\n{e}")
            return
        note = ""
        if which == 1:
            alpha = raw.getchannel("A")
            self.alpha1 = alpha if alpha.getextrema()[0] < 255 else None
            if self.alpha1 is not None:
                note = " (transparency detected)"
            self.img1 = img
            self.p1.set_image(raw)
            self.palette = None
            self.coords = []
            self.refresh_list()
        elif which == 2:
            self.img2 = img
            self.p2.set_image(img)
        self.set_status(f"Loaded Image {which}: {img.size[0]}\u00d7{img.size[1]}{note}")

    def build_palette(self):
        if self.img1 is None:
            messagebox.showinfo("Image 1 needed", "Load Image 1 first.")
            return
        k = max(2, min(32, self.n_colors.get()))
        self.set_status(f"Clustering Image 1 into {k} colors\u2026")
        arr = np.asarray(self.img1)
        if self.alpha1 is not None:
            visible = np.asarray(self.alpha1) > 0
            if not visible.any():
                messagebox.showinfo("Empty image", "Image 1 is fully transparent.")
                return
            arr = arr[visible]          # ignore invisible pixels when clustering
        self.palette = kmeans_palette(arr, k)
        self.coords = [None] * len(self.palette)
        self.refresh_list()
        self.set_status(f"Built palette of {len(self.palette)} colors. "
                        "Now auto-match, or select rows and click Image 2.")

    def do_auto_match(self):
        if self.palette is None:
            messagebox.showinfo("Palette needed", "Build the palette from Image 1 first.")
            return
        if self.img2 is None:
            messagebox.showinfo("Image 2 needed", "Load Image 2 first.")
            return
        self.coords = auto_match(self.img2, self.palette)
        self.refresh_list()
        self.set_status("Auto-matched each color to the closest pixel in Image 2. "
                        "Click Image 2 to override any entry.")

    def on_click_img2(self, rx, ry):
        if self.palette is None:
            self.set_status("Build a palette first.")
            return
        sel = self.listbox.curselection()
        if not sel:
            self.set_status("Select a palette row first, then click Image 2.")
            return
        i = sel[0]
        self.coords[i] = (rx, ry)
        self.refresh_list()
        nxt = min(i + 1, len(self.palette) - 1)
        self.listbox.selection_set(nxt)
        self.listbox.see(nxt)
        self.set_status(f"Color {i + 1} \u2192 ({rx:.3f}, {ry:.3f})")

    def refresh_list(self):
        sel = self.listbox.curselection()
        self.listbox.delete(0, "end")
        markers = []
        if self.palette is not None:
            for i, col in enumerate(self.palette):
                c = self.coords[i] if i < len(self.coords) else None
                loc = f"({c[0]:.3f}, {c[1]:.3f})" if c else "(unset)"
                self.listbox.insert("end", f"{i + 1:>2}  {hex_of(col)}  \u2192 {loc}")
                self.listbox.itemconfig(i, bg=hex_of(col), fg=text_color_for(col))
                if c:
                    markers.append((i, c[0], c[1], hex_of(col)))
            if sel:
                self.listbox.selection_set(sel[0])
            elif len(self.palette):
                self.listbox.selection_set(0)
        self.p2.set_markers(markers)

    # ------------------------------------------------------------- save/load
    def save_map(self):
        if self.palette is None or not self.coords or any(c is None for c in self.coords):
            messagebox.showinfo("Incomplete map",
                                "Every palette color needs a location in Image 2.")
            return
        path = filedialog.asksaveasfilename(defaultextension=".json",
                                            filetypes=[("JSON", "*.json")])
        if not path:
            return
        data = {
            "version": 1,
            "sample_radius": self.radius.get(),
            "keep_detail": bool(self.keep_detail.get()),
            "entries": [
                {"source_color": [int(v) for v in col],
                 "rel_x": c[0], "rel_y": c[1]}
                for col, c in zip(self.palette, self.coords)
            ],
        }
        with open(path, "w") as f:
            json.dump(data, f, indent=2)
        self.set_status(f"Saved map to {path}")

    def load_map(self):
        path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if not path:
            return
        try:
            with open(path) as f:
                data = json.load(f)
            entries = data["entries"]
            self.palette = np.array([e["source_color"] for e in entries], dtype=np.uint8)
            self.coords = [(e["rel_x"], e["rel_y"]) for e in entries]
            self.radius.set(data.get("sample_radius", 2))
            self.keep_detail.set(data.get("keep_detail", False))
            self.n_colors.set(len(entries))
        except Exception as e:
            messagebox.showerror("Error", f"Could not read map:\n{e}")
            return
        self.refresh_list()
        self.set_status(f"Loaded map with {len(self.palette)} colors. "
                        "Load Image 1 and Image 3, then Apply.")

    # ------------------------------------------------------------- templates
    def load_templates(self):
        paths = filedialog.askopenfilenames(
            title="Select Image 3 template(s)",
            filetypes=[("Images", "*.png *.jpg *.jpeg *.bmp *.gif *.webp *.tif *.tiff"),
                       ("All files", "*.*")])
        if not paths:
            return
        first_new = len(self.templates)
        for path in paths:
            try:
                img = Image.open(path).convert("RGB")
            except Exception as e:
                messagebox.showwarning("Skipped", f"{os.path.basename(path)}:\n{e}")
                continue
            self.templates.append((os.path.basename(path), img))
            self.results.append(None)
        if len(self.templates) > first_new:
            self.refresh_templates(select=first_new)
            self.on_template_select()
        self.set_status(f"{len(self.templates)} template(s) loaded.")

    def remove_template(self):
        sel = self.tlist.curselection()
        if not sel:
            return
        i = sel[0]
        del self.templates[i]
        del self.results[i]
        self.refresh_templates(select=min(i, len(self.templates) - 1))
        self.on_template_select()

    def clear_templates(self):
        self.templates.clear()
        self.results.clear()
        self.refresh_templates()
        self.on_template_select()

    def refresh_templates(self, select=None):
        if select is None:
            sel = self.tlist.curselection()
            select = sel[0] if sel else None
        self.tlist.delete(0, "end")
        for (name, _), res in zip(self.templates, self.results):
            self.tlist.insert("end", ("\u2713 " if res is not None else "   ") + name)
        if select is not None and 0 <= select < len(self.templates):
            self.tlist.selection_set(select)
            self.tlist.see(select)

    def on_template_select(self):
        sel = self.tlist.curselection()
        if not sel:
            self.p3.set_image(None)
            self.pr.set_image(None)
            self.result = None
            return
        i = sel[0]
        self.p3.set_image(self.templates[i][1])
        self.result = self.results[i]
        self.pr.set_image(self.result)

    # ------------------------------------------------------------- apply
    def apply(self):
        if self.img1 is None:
            messagebox.showinfo("Image 1 needed", "Load Image 1 first.")
            return
        if not self.templates:
            messagebox.showinfo("Image 3 needed", "Add at least one Image 3 template.")
            return
        if self.palette is None or not self.coords or any(c is None for c in self.coords):
            messagebox.showinfo("Incomplete map",
                                "Every palette color needs a location in Image 2.")
            return

        self.set_status("Segmenting Image 1\u2026")
        arr1 = np.asarray(self.img1, dtype=np.float32)
        labels = assign_labels(arr1, self.palette)      # computed once, reused
        detail = None
        if self.keep_detail.get():
            detail = arr1 - self.palette.astype(np.float32)[labels]
        r = max(0, self.radius.get())

        n = len(self.templates)
        for i, (name, img3) in enumerate(self.templates):
            self.set_status(f"Recoloring {i + 1}/{n}: {name}")
            new_cols = np.array([sample_color(img3, rx, ry, r)
                                 for rx, ry in self.coords], dtype=np.float32)
            out = new_cols[labels]
            if detail is not None:
                out = out + detail
            out = np.clip(np.round(out), 0, 255).astype(np.uint8)
            res = Image.fromarray(out, "RGB")
            if self.keep_alpha.get() and self.alpha1 is not None:
                res.putalpha(self.alpha1)
            self.results[i] = res

        sel = self.tlist.curselection()
        self.refresh_templates(select=sel[0] if sel else 0)
        self.on_template_select()
        self.set_status(f"Done: {n} result(s) generated. Click a template to preview it; "
                        "use 'Save all results\u2026' to export.")

    # ------------------------------------------------------------- saving
    def save_result(self):
        sel = self.tlist.curselection()
        if not sel or self.results[sel[0]] is None:
            messagebox.showinfo("Nothing to save",
                                "Select a template that has a result (\u2713) first.")
            return
        stem = os.path.splitext(self.templates[sel[0]][0])[0]
        path = filedialog.asksaveasfilename(initialfile=f"{stem}_recolored.png",
                                            defaultextension=".png",
                                            filetypes=[("PNG", "*.png"),
                                                       ("JPEG", "*.jpg")])
        if path:
            save_image(self.results[sel[0]], path)
            self.set_status(f"Saved result to {path}")

    def save_all(self):
        ready = [(t[0], r) for t, r in zip(self.templates, self.results) if r is not None]
        if not ready:
            messagebox.showinfo("Nothing to save", "Apply the templates first.")
            return
        folder = filedialog.askdirectory(title="Choose output folder")
        if not folder:
            return
        used = set()
        for name, res in ready:
            stem = os.path.splitext(name)[0]
            out, k = f"{stem}_recolored.png", 2
            while out in used or os.path.exists(os.path.join(folder, out)):
                out = f"{stem}_recolored_{k}.png"
                k += 1
            used.add(out)
            save_image(res, os.path.join(folder, out))
        self.set_status(f"Saved {len(ready)} image(s) to {folder}")


if __name__ == "__main__":
    App().mainloop()
