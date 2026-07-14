"""Historical Xft-to-Tk image bridge and 320x480 visual prototype.

This is a diagnostic integration prototype, not a production Settings patch.
It loads the target's existing X11/Xft ABI through Python stdlib ``ctypes``,
renders UTF-8 into a temporary server Pixmap, reads the pixels once, and hands
the result to Tk as an in-process PhotoImage.  No helper process remains.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class XftBridgeError(RuntimeError):
    pass


class Visual(ctypes.Structure):
    _fields_ = [
        ("ext_data", ctypes.c_void_p),
        ("visualid", ctypes.c_ulong),
        ("class_", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
        ("bits_per_rgb", ctypes.c_int),
        ("map_entries", ctypes.c_int),
    ]


class XRenderColor(ctypes.Structure):
    _fields_ = [
        ("red", ctypes.c_ushort),
        ("green", ctypes.c_ushort),
        ("blue", ctypes.c_ushort),
        ("alpha", ctypes.c_ushort),
    ]


class XftColor(ctypes.Structure):
    _fields_ = [("pixel", ctypes.c_ulong), ("color", XRenderColor)]


class XGlyphInfo(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_ushort),
        ("height", ctypes.c_ushort),
        ("x", ctypes.c_short),
        ("y", ctypes.c_short),
        ("x_off", ctypes.c_short),
        ("y_off", ctypes.c_short),
    ]


class XColor(ctypes.Structure):
    _fields_ = [
        ("pixel", ctypes.c_ulong),
        ("red", ctypes.c_ushort),
        ("green", ctypes.c_ushort),
        ("blue", ctypes.c_ushort),
        ("flags", ctypes.c_char),
        ("pad", ctypes.c_char),
    ]


class XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.c_void_p),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
        ("obdata", ctypes.c_void_p),
        ("funcs", ctypes.c_void_p * 6),
    ]


class XftFont(ctypes.Structure):
    _fields_ = [
        ("ascent", ctypes.c_int),
        ("descent", ctypes.c_int),
        ("height", ctypes.c_int),
        ("max_advance_width", ctypes.c_int),
        ("charset", ctypes.c_void_p),
        ("pattern", ctypes.c_void_p),
    ]


@dataclass(frozen=True)
class RenderedText:
    image: Any
    width: int
    height: int
    advance: int
    family_pattern: str


class XftTkBridge:
    ZPIXMAP = 2
    ALL_PLANES = ctypes.c_ulong(-1).value

    def __init__(self, root: Any, display_name: str | None = None) -> None:
        from tkinter import PhotoImage

        self._photo_type = PhotoImage
        self._root = root
        self._x11 = ctypes.CDLL("libX11.so.6")
        self._xft = ctypes.CDLL("libXft.so.2")
        self._declare_abi()
        requested = display_name or os.environ.get("DISPLAY", "")
        self._display = self._x11.XOpenDisplay(requested.encode() if requested else None)
        if not self._display:
            raise XftBridgeError(f"cannot open X11 display {requested or '<default>'}")
        self._screen = int(self._x11.XDefaultScreen(self._display))
        self._visual = self._x11.XDefaultVisual(self._display, self._screen)
        self._colormap = int(self._x11.XDefaultColormap(self._display, self._screen))
        self._root_window = int(self._x11.XRootWindow(self._display, self._screen))
        self._depth = int(self._x11.XDefaultDepth(self._display, self._screen))
        self._fonts: dict[tuple[int, bool], tuple[Any, str]] = {}
        self._images: dict[tuple[str, int, bool, str, str, int], RenderedText] = {}

    def _declare_abi(self) -> None:
        x11 = self._x11
        xft = self._xft
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x11.XDefaultScreen.argtypes = [ctypes.c_void_p]
        x11.XDefaultScreen.restype = ctypes.c_int
        x11.XDefaultVisual.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XDefaultVisual.restype = ctypes.POINTER(Visual)
        x11.XDefaultColormap.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XDefaultColormap.restype = ctypes.c_ulong
        x11.XRootWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XRootWindow.restype = ctypes.c_ulong
        x11.XDefaultDepth.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XDefaultDepth.restype = ctypes.c_int
        x11.XCreatePixmap.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_uint,
        ]
        x11.XCreatePixmap.restype = ctypes.c_ulong
        x11.XFreePixmap.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XCreateGC.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
        x11.XCreateGC.restype = ctypes.c_void_p
        x11.XFreeGC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        x11.XSetForeground.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
        x11.XFillRectangle.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_uint,
        ]
        x11.XAllocNamedColor.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_char_p,
            ctypes.POINTER(XColor),
            ctypes.POINTER(XColor),
        ]
        x11.XAllocNamedColor.restype = ctypes.c_int
        x11.XGetImage.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_ulong,
            ctypes.c_int,
        ]
        x11.XGetImage.restype = ctypes.POINTER(XImage)
        x11.XDestroyImage.argtypes = [ctypes.POINTER(XImage)]
        x11.XDestroyImage.restype = ctypes.c_int
        x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]

        xft.XftFontOpenName.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p]
        xft.XftFontOpenName.restype = ctypes.POINTER(XftFont)
        xft.XftFontClose.argtypes = [ctypes.c_void_p, ctypes.POINTER(XftFont)]
        xft.XftTextExtentsUtf8.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(XftFont),
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.POINTER(XGlyphInfo),
        ]
        xft.XftDrawCreate.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.POINTER(Visual),
            ctypes.c_ulong,
        ]
        xft.XftDrawCreate.restype = ctypes.c_void_p
        xft.XftDrawDestroy.argtypes = [ctypes.c_void_p]
        xft.XftColorAllocName.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(Visual),
            ctypes.c_ulong,
            ctypes.c_char_p,
            ctypes.POINTER(XftColor),
        ]
        xft.XftColorAllocName.restype = ctypes.c_int
        xft.XftColorFree.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(Visual),
            ctypes.c_ulong,
            ctypes.POINTER(XftColor),
        ]
        xft.XftDrawStringUtf8.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(XftColor),
            ctypes.POINTER(XftFont),
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
        ]

    def _font(self, pixels: int, bold: bool) -> tuple[Any, str]:
        key = (int(pixels), bool(bold))
        cached = self._fonts.get(key)
        if cached is not None:
            return cached
        style = "Bold" if bold else "Regular"
        patterns = (
            f"Noto Sans CJK SC:style={style}:lang=zh-cn:pixelsize={pixels}:antialias=true:hinting=true",
            f"Noto Sans CJK:style={style}:lang=zh-cn:pixelsize={pixels}:antialias=true:hinting=true",
            f"Sans:style={style}:lang=zh-cn:pixelsize={pixels}:antialias=true:hinting=true",
        )
        for pattern in patterns:
            font = self._xft.XftFontOpenName(
                self._display, self._screen, pattern.encode("utf-8")
            )
            if font:
                value = (font, pattern)
                self._fonts[key] = value
                return value
        raise XftBridgeError(f"Xft cannot open a {pixels}px {style} CJK font")

    def _named_pixel(self, color: str) -> int:
        exact = XColor()
        screen = XColor()
        if not self._x11.XAllocNamedColor(
            self._display,
            self._colormap,
            color.encode("ascii"),
            ctypes.byref(screen),
            ctypes.byref(exact),
        ):
            raise XftBridgeError(f"X11 cannot allocate color {color}")
        return int(screen.pixel)

    @staticmethod
    def _component(pixel: int, mask: int) -> int:
        if mask == 0:
            return 0
        shift = (mask & -mask).bit_length() - 1
        maximum = mask >> shift
        value = (pixel & mask) >> shift
        return (value * 255 + maximum // 2) // maximum

    def _ppm_from_image(self, image: ctypes.POINTER(XImage)) -> bytes:
        value = image.contents
        if value.bits_per_pixel not in (16, 24, 32):
            raise XftBridgeError(f"unsupported XImage bpp={value.bits_per_pixel}")
        raw = ctypes.string_at(value.data, value.bytes_per_line * value.height)
        byte_count = value.bits_per_pixel // 8
        byte_order = "little" if value.byte_order == 0 else "big"
        red_mask = int(value.red_mask) or int(self._visual.contents.red_mask)
        green_mask = int(value.green_mask) or int(self._visual.contents.green_mask)
        blue_mask = int(value.blue_mask) or int(self._visual.contents.blue_mask)
        if not (red_mask and green_mask and blue_mask):
            raise XftBridgeError("XImage/Visual has no TrueColor channel masks")
        rgb = bytearray(value.width * value.height * 3)
        target = 0
        for y in range(value.height):
            row = y * value.bytes_per_line
            for x in range(value.width):
                start = row + x * byte_count
                pixel = int.from_bytes(raw[start : start + byte_count], byte_order)
                rgb[target] = self._component(pixel, red_mask)
                rgb[target + 1] = self._component(pixel, green_mask)
                rgb[target + 2] = self._component(pixel, blue_mask)
                target += 3
        return f"P6\n{value.width} {value.height}\n255\n".encode("ascii") + rgb

    def render(
        self,
        text: str,
        *,
        pixels: int,
        bold: bool = False,
        foreground: str = "#111827",
        background: str = "#FFFFFF",
        padding: int = 1,
    ) -> RenderedText:
        key = (text, int(pixels), bool(bold), foreground, background, int(padding))
        cached = self._images.get(key)
        if cached is not None:
            return cached
        encoded = text.encode("utf-8")
        font, pattern = self._font(pixels, bold)
        extents = XGlyphInfo()
        self._xft.XftTextExtentsUtf8(
            self._display, font, encoded, len(encoded), ctypes.byref(extents)
        )
        ascent = int(font.contents.ascent)
        descent = int(font.contents.descent)
        width = max(1, int(extents.width), int(extents.x_off)) + padding * 2
        height = max(1, ascent + descent) + padding * 2
        pixmap = int(
            self._x11.XCreatePixmap(
                self._display, self._root_window, width, height, self._depth
            )
        )
        if not pixmap:
            raise XftBridgeError("XCreatePixmap failed")
        gc = self._x11.XCreateGC(self._display, pixmap, 0, None)
        draw = None
        color = XftColor()
        color_allocated = False
        image = None
        try:
            self._x11.XSetForeground(
                self._display, gc, self._named_pixel(background)
            )
            self._x11.XFillRectangle(
                self._display, pixmap, gc, 0, 0, width, height
            )
            draw = self._xft.XftDrawCreate(
                self._display, pixmap, self._visual, self._colormap
            )
            if not draw:
                raise XftBridgeError("XftDrawCreate failed")
            color_allocated = bool(
                self._xft.XftColorAllocName(
                    self._display,
                    self._visual,
                    self._colormap,
                    foreground.encode("ascii"),
                    ctypes.byref(color),
                )
            )
            if not color_allocated:
                raise XftBridgeError(f"Xft cannot allocate color {foreground}")
            self._xft.XftDrawStringUtf8(
                draw,
                ctypes.byref(color),
                font,
                padding - int(extents.x),
                padding + ascent,
                encoded,
                len(encoded),
            )
            self._x11.XSync(self._display, 0)
            image = self._x11.XGetImage(
                self._display,
                pixmap,
                0,
                0,
                width,
                height,
                self.ALL_PLANES,
                self.ZPIXMAP,
            )
            if not image:
                raise XftBridgeError("XGetImage failed")
            ppm = self._ppm_from_image(image)
            photo = self._photo_type(master=self._root, data=ppm, format="PPM")
            rendered = RenderedText(photo, width, height, int(extents.x_off), pattern)
            self._images[key] = rendered
            return rendered
        finally:
            if image:
                self._x11.XDestroyImage(image)
            if color_allocated:
                self._xft.XftColorFree(
                    self._display,
                    self._visual,
                    self._colormap,
                    ctypes.byref(color),
                )
            if draw:
                self._xft.XftDrawDestroy(draw)
            if gc:
                self._x11.XFreeGC(self._display, gc)
            self._x11.XFreePixmap(self._display, pixmap)

    @property
    def cache_bytes_estimate(self) -> int:
        return sum(item.width * item.height * 4 for item in self._images.values())

    def release_fonts(self) -> None:
        """Release Xft faces after rasterizing a stable screen.

        PhotoImages remain valid. Dynamic text can transparently reopen a face
        on the next cache miss, so an idle Settings page need not retain every
        requested size and weight in Xft.
        """

        for font, _pattern in self._fonts.values():
            self._xft.XftFontClose(self._display, font)
        self._fonts.clear()

    def close(self) -> None:
        if not self._display:
            return
        self.release_fonts()
        self._images.clear()
        self._x11.XCloseDisplay(self._display)
        self._display = None

    @property
    def helper_stats(self) -> str:
        return "backend=ctypes"


class XftHelperTkBridge:
    """Rasterize cache misses in a short-lived C process.

    The helper exits after each miss, so Fontconfig/FreeType's large CJK table
    cache never becomes private idle memory in the Tk application. A future
    batch protocol can amortize launches without changing the widget API.
    """

    def __init__(self, root: Any, display_name: str, helper: str) -> None:
        from tkinter import PhotoImage

        self._photo_type = PhotoImage
        self._root = root
        self._display_name = display_name
        self._helper = helper
        if not os.access(helper, os.X_OK):
            raise XftBridgeError(f"Xft renderer helper is not executable: {helper}")
        self._images: dict[
            tuple[str, int, bool, str, str, int], RenderedText
        ] = {}
        self._calls = 0
        self._helper_peak_rss_kib = 0
        self._helper_time_ms = 0.0

    def render(
        self,
        text: str,
        *,
        pixels: int,
        bold: bool = False,
        foreground: str = "#111827",
        background: str = "#FFFFFF",
        padding: int = 1,
    ) -> RenderedText:
        key = (text, int(pixels), bool(bold), foreground, background, int(padding))
        cached = self._images.get(key)
        if cached is not None:
            return cached
        style = "Bold" if bold else "Regular"
        pattern = (
            f"Noto Sans CJK SC:style={style}:lang=zh-cn:pixelsize={pixels}:"
            "antialias=true:hinting=true"
        )
        started = time.monotonic()
        completed = subprocess.run(
            [
                self._helper,
                self._display_name,
                pattern,
                foreground,
                background,
                text,
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
        )
        self._helper_time_ms += (time.monotonic() - started) * 1000
        self._calls += 1
        diagnostics = completed.stderr.decode("utf-8", "replace")
        match = re.search(r"peak_rss_kib=([0-9]+)", diagnostics)
        if match:
            self._helper_peak_rss_kib = max(
                self._helper_peak_rss_kib, int(match.group(1))
            )
        lines = completed.stdout.split(b"\n", 3)
        if len(lines) != 4 or lines[0] != b"P6" or lines[2] != b"255":
            raise XftBridgeError("renderer helper returned an invalid PPM")
        try:
            width, height = (int(item) for item in lines[1].split())
        except (TypeError, ValueError) as exc:
            raise XftBridgeError("renderer helper returned invalid geometry") from exc
        if len(lines[3]) != width * height * 3:
            raise XftBridgeError("renderer helper returned truncated pixels")
        photo = self._photo_type(
            master=self._root, data=completed.stdout, format="PPM"
        )
        rendered = RenderedText(photo, width, height, max(0, width - 2), pattern)
        self._images[key] = rendered
        return rendered

    @property
    def cache_bytes_estimate(self) -> int:
        return sum(item.width * item.height * 4 for item in self._images.values())

    @property
    def helper_stats(self) -> str:
        return (
            f"backend=helper calls={self._calls} "
            f"helper_peak_rss_kib={self._helper_peak_rss_kib} "
            f"helper_time_ms={self._helper_time_ms:.1f}"
        )

    def release_fonts(self) -> None:
        return

    def close(self) -> None:
        self._images.clear()


def _rss_kib() -> int:
    for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1])
    return 0


def _memory_rollup() -> dict[str, int]:
    wanted = {
        "Rss",
        "Pss",
        "Shared_Clean",
        "Shared_Dirty",
        "Private_Clean",
        "Private_Dirty",
    }
    result = {name: 0 for name in wanted}
    for line in Path("/proc/self/smaps_rollup").read_text(
        encoding="ascii"
    ).splitlines():
        name, separator, remainder = line.partition(":")
        if separator and name in result:
            result[name] = int(remainder.split()[0])
    result["Private"] = result["Private_Clean"] + result["Private_Dirty"]
    result["Shared"] = result["Shared_Clean"] + result["Shared_Dirty"]
    return result


def _memory_text(values: dict[str, int]) -> str:
    return (
        f"rss={values['Rss']} pss={values['Pss']} "
        f"private={values['Private']} shared={values['Shared']}"
    )


def build_demo(root: Any, bridge: XftTkBridge) -> None:
    import tkinter as tk

    canvas = tk.Canvas(root, width=320, height=480, bg="#F7F7FA", highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    images: list[Any] = []
    canvas._xft_images = images  # type: ignore[attr-defined]

    def text(
        x: int,
        y: int,
        value: str,
        pixels: int,
        *,
        bold: bool = False,
        fg: str = "#111827",
        bg: str = "#F7F7FA",
        anchor: str = "nw",
    ) -> None:
        rendered = bridge.render(
            value,
            pixels=pixels,
            bold=bold,
            foreground=fg,
            background=bg,
        )
        images.append(rendered.image)
        canvas.create_image(x, y, image=rendered.image, anchor=anchor)

    canvas.create_rectangle(0, 0, 320, 38, fill="#FFFFFF", outline="")
    text(14, 8, "MSYS", 14, bold=True, bg="#FFFFFF")
    text(138, 8, time.strftime("%H:%M"), 14, bg="#FFFFFF")
    text(272, 8, "WiFi", 14, bg="#FFFFFF")

    text(16, 47, "\u8bbe\u7f6e", 20, bold=True)
    text(16, 75, "\u6309\u4f60\u7684\u65b9\u5f0f\u4f7f\u7528\u8bbe\u5907", 11, fg="#64748B")

    cards = (
        ("\u263c", "\u5c4f\u5e55\u548c\u663e\u793a", "\u4eae\u5ea6\u3001\u65b9\u5411\u4e0e\u5e03\u5c40"),
        ("\u25c6", "\u4e2a\u6027\u5316", "\u58c1\u7eb8\u3001\u989c\u8272\u548c\u56fe\u6807"),
        ("\u25a3", "\u5e94\u7528", "\u5df2\u5b89\u88c5\u7684\u8f6f\u4ef6\u5305"),
        ("\u2699", "\u7cfb\u7edf\u89d2\u8272", "\u53ef\u66ff\u6362\u7684\u7cfb\u7edf\u63d0\u4f9b\u8005"),
    )
    y = 111
    for icon, title, note in cards:
        canvas.create_rectangle(18, y, 302, y + 64, fill="#FFFFFF", outline="#D6DCE8")
        text(30, y + 18, icon, 15, bold=True, bg="#FFFFFF")
        text(60, y + 10, title, 14, bold=True, bg="#FFFFFF")
        text(60, y + 35, note, 10, fg="#64748B", bg="#FFFFFF")
        text(280, y + 21, "\u203a", 18, bg="#FFFFFF")
        y += 70

    canvas.create_rectangle(0, 438, 320, 480, fill="#111318", outline="")
    text(48, 447, "<", 18, fg="#F8FAFC", bg="#111318")
    text(153, 447, "○", 17, fg="#F8FAFC", bg="#111318")
    text(258, 447, "□", 17, fg="#F8FAFC", bg="#111318")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="prototype anti-aliased Xft text inside Tk")
    parser.add_argument("--display", default=os.environ.get("DISPLAY", ":77"))
    parser.add_argument("--screenshot")
    parser.add_argument("--hold", type=float, default=2.0)
    parser.add_argument("--backend", choices=("ctypes", "helper"), default="ctypes")
    parser.add_argument("--helper")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    os.environ["DISPLAY"] = args.display
    import tkinter as tk

    root = tk.Tk()
    root.geometry("320x480+0+0")
    root.title("MSYS Xft Tk bridge")
    started = time.monotonic()
    before = _rss_kib()
    before_memory = _memory_rollup()
    if args.backend == "helper":
        if not args.helper:
            raise XftBridgeError("--helper is required for helper backend")
        bridge = XftHelperTkBridge(root, args.display, args.helper)
    else:
        bridge = XftTkBridge(root, args.display)
    try:
        initialized_at = time.monotonic()
        initialized = _rss_kib()
        initialized_memory = _memory_rollup()
        build_demo(root, bridge)
        root.update_idletasks()
        root.update()
        rendered_at = time.monotonic()
        rendered = _rss_kib()
        rendered_memory = _memory_rollup()
        bridge.release_fonts()
        released = _rss_kib()
        released_memory = _memory_rollup()
        libc = ctypes.CDLL(None)
        trimmed = released
        if hasattr(libc, "malloc_trim"):
            libc.malloc_trim.argtypes = [ctypes.c_size_t]
            libc.malloc_trim.restype = ctypes.c_int
            libc.malloc_trim(0)
            trimmed = _rss_kib()
        print(
            f"xft-tk-bridge: rss_tk_kib={before} rss_initialized_kib={initialized} "
            f"rss_rendered_kib={rendered} rss_fonts_released_kib={released} "
            f"rss_malloc_trimmed_kib={trimmed} idle_delta_kib={trimmed - before} "
            f"cache_bytes={bridge.cache_bytes_estimate}",
            flush=True,
        )
        print(f"xft-tk-bridge-backend: {bridge.helper_stats}", flush=True)
        print(
            "xft-tk-bridge-memory-kib: "
            f"tk[{_memory_text(before_memory)}] "
            f"initialized[{_memory_text(initialized_memory)}] "
            f"rendered[{_memory_text(rendered_memory)}] "
            f"released[{_memory_text(released_memory)}]",
            flush=True,
        )
        print(
            "xft-tk-bridge-time-ms: "
            f"initialize={(initialized_at - started) * 1000:.1f} "
            f"render={(rendered_at - initialized_at) * 1000:.1f} "
            f"total={(rendered_at - started) * 1000:.1f}",
            flush=True,
        )
        if args.screenshot:
            output = Path(args.screenshot)
            if output.exists():
                raise XftBridgeError(f"refusing to overwrite screenshot {output}")
            subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
                    "-f", "x11grab", "-draw_mouse", "0",
                    "-video_size", "320x480",
                    "-i", f"{args.display}.0+0,0", "-frames:v", "1", str(output),
                ],
                check=True,
                timeout=15,
            )
            print(f"xft-tk-bridge: screenshot={output}", flush=True)
        deadline = time.monotonic() + max(0.0, args.hold)
        while time.monotonic() < deadline:
            root.update()
            time.sleep(0.02)
    finally:
        bridge.close()
        root.destroy()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
