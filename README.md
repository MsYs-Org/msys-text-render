# MSYS Xft batch text renderer

`org.msys.text-render` is an isolated fallback experiment for anti-aliased
UTF-8 text in minimal Tk applications. It is not wired into Settings or any
other UI and this repository does not authorize deployment.

The C helper reads one bounded binary batch from stdin, opens X11/Xft once,
caches the page's `(pixel-size, Regular/Bold)` faces, returns ordered P6 PPM
images plus width/height/advance metadata, and exits. It never becomes a
daemon. The Python standard-library client starts it with an argv list and
binary stdin (`shell=False`), validates the entire response, caches raw PPMs,
and can create/cache Tk `PhotoImage` objects.

## Protocol

Version `msys.text-render.batch.v1` uses big-endian frames:

- request header: `MTRQ0001` and `u32 count`;
- each request: `u16 pixels`, `u8 weight`, zero flags, two `u32 #RRGGBB`
  values, `u32 UTF-8 length`, then text bytes;
- response header: `MTRS0001` and the same count;
- each response: status/error length, width, height, signed advance, PPM
  length, reserved zero, then UTF-8 error and PPM bytes.

Limits are enforced in both implementations: 1–256 requests, 6–96 px,
4 KiB per string, 256 KiB total text, 4 MiB per image and 32 MiB image data per
batch. Text must be a printable single line of strict UTF-8. Font patterns are
constructed internally and colors are numeric, so untrusted text cannot become
a shell argument, Fontconfig pattern or command fragment.

## Widget boundary

The fallback cleanly covers static or explicitly custom-drawn text:

- labels, buttons, cards, Canvas content and notification text;
- Treeview-like rows only when the row/cell renderer is replaced by a custom
  Canvas/image presentation;
- IME candidate labels and committed text shown by a custom presentation.

It does **not** transparently fix native Tk `Entry`, `Text`, or `ttk.Treeview`
glyph drawing. Their caret, selection, scrolling, hit-testing and IME preedit
are owned inside Tk. Covering them requires a custom editable widget/overlay or
a true Tk/Xft runtime backend. This package deliberately does not patch those
business widgets.

## Build and test

No apt, pip, D-Bus or systemd operation is used. On the AArch64 target/build
image that already supplies GCC, Xlib and `libXft.so.2`:

```bash
./scripts/build_target.sh
```

Run host tests with the package client on `PYTHONPATH`:

```bash
PYTHONPATH=files/lib python3 -m unittest discover -v tests
```

The optional real-X11 test needs an already built helper and a display:

```bash
DISPLAY=:24 MSYS_TEXT_RENDER_HELPER="$PWD/files/bin/msys-xft-render-batch" \
  PYTHONPATH=files/lib python3 -m unittest -v tests.test_target_batch
```

The helper's stderr reports requests, unique faces, elapsed time, RSS, PSS and
private KiB so memory budgets can distinguish the temporary child from the Tk
parent's persistent PPM/PhotoImage cache.
