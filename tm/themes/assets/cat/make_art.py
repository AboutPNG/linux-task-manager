#!/usr/bin/env python3
"""Generates the Cat theme's art (all original, hand-written SVG rendered with QtSvg + Pillow).

Run from anywhere:  QT_QPA_PLATFORM=offscreen python3 make_art.py
Writes into this folder:
  cat_sleep.gif / cat_sleep@2x.gif   nav footer: orange tabby asleep on a cushion (breathing,
                                     swishing tail, floating z's)
  cat_peek.gif  / cat_peek@2x.gif    top bar: grey kitten peeking over the edge (blinks, ear twitch)
  paw_tile.png  / paw_tile@2x.png    faint paw-print pattern for the navigation column
  paw.png       / paw@2x.png         small paw print (selected navigation item)
  check_on/off.png, radio_on/off.png (+ @2x)  menu check boxes in the theme's colors
"""
import math
import os
import sys

from PIL import Image
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

HERE = os.path.dirname(os.path.abspath(__file__))

# colors (keep in sync with cat.py)
NAV_BG = (0xF3, 0xE5, 0xD1)     # navigation column background (matte for the sleeping cat)
TOP_BG = (0xF8, 0xE6, 0xD0)     # top bar background (matte for the peeking cat)
LINE = "#6E3F24"                # outline brown
ORANGE = "#F4A857"
ORANGE_D = "#DC8338"            # tabby stripes
CREAM = "#FFEBCF"
PINK = "#F29C94"
PINK_L = "#F8BDB2"


# --------------------------------------------------------------------------- rendering helpers

def render(svg, w, h, scale=1.0):
    """SVG text -> PIL RGBA image of size (w*scale, h*scale)."""
    W, H = int(round(w * scale)), int(round(h * scale))
    img = QImage(W, H, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    r = QSvgRenderer(QByteArray(svg.encode()))
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    r.render(p, QRectF(0, 0, W, H))
    p.end()
    img = img.convertToFormat(QImage.Format_RGBA8888)
    return Image.frombuffer("RGBA", (W, H), bytes(img.constBits()), "raw", "RGBA",
                            img.bytesPerLine(), 1).copy()


def save_gif(frames, path, matte, duration=100, alpha_cut=96):
    """Save RGBA frames as a looping GIF with one transparent palette index.

    Half-transparent edge pixels are blended onto `matte` (the color the GIF sits on) so the
    edges stay smooth; every frame fully replaces the previous one (disposal 2) so nothing trails.
    """
    w, h = frames[0].size
    comps, masks = [], []
    for f in frames:
        bg = Image.new("RGBA", f.size, matte + (255,))
        comps.append(Image.alpha_composite(bg, f).convert("RGB"))
        masks.append(f.getchannel("A").point(lambda a: 255 if a >= alpha_cut else 0))
    strip = Image.new("RGB", (w, h * len(frames)))
    for i, c in enumerate(comps):
        strip.paste(c, (0, h * i))
    pal_img = strip.quantize(colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    pal = pal_img.getpalette()[:255 * 3]
    pal += [0] * (255 * 3 - len(pal)) + list(matte)
    out = []
    for c, m in zip(comps, masks):
        q = c.quantize(palette=pal_img, dither=Image.Dither.NONE)
        q.putpalette(pal)
        q.paste(255, (0, 0, w, h), Image.eval(m, lambda a: 255 - a))
        q.info["transparency"] = 255
        out.append(q)
    out[0].save(path, save_all=True, append_images=out[1:], duration=duration, loop=0,
                transparency=255, disposal=2, optimize=False, background=255)
    return os.path.getsize(path)


# --------------------------------------------------------------------------- sleeping cat (200x120)

def z_path(x, y, s, opacity):
    """A little hand-drawn 'z' of size s at (x, y) (top-left).

    Fading is done by mixing toward the background color (the GIF has 1-bit transparency)."""
    z = (0xB0, 0x76, 0x4A)
    c = "#%02x%02x%02x" % tuple(int(b + (a - b) * opacity) for a, b in zip(z, NAV_BG))
    if opacity < 0.04:
        return ""
    return (f'<path d="M{x:.2f},{y:.2f} h{s:.2f} l{-s:.2f},{s * 1.05:.2f} h{s:.2f}" fill="none" '
            f'stroke="{c}" stroke-width="{max(1.4, s * 0.24):.2f}" stroke-linecap="round" '
            f'stroke-linejoin="round"/>')


def sleeping_cat_svg(t):
    """t in [0, 1): animation phase (one breath, one tail swish, z's drift up)."""
    breath = (1 - math.cos(2 * math.pi * t)) / 2          # 0 -> 1 -> 0
    swish = math.sin(2 * math.pi * t)                       # -1 .. 1
    ry = 25.0 + 1.6 * breath                                # body rises when breathing in
    body_cy = 99.0 - ry
    hy = -0.9 * breath                                      # head bobs a little
    # tail: wraps around the front, the tip lifts and settles
    tip_x = 92 + 3.0 * swish
    tip_y = 99 - 5.5 * (0.5 + 0.5 * swish)
    c2x, c2y = 112 + 2 * swish, 108 - 1.5 * swish
    # the tail starts just inside the body's lower right edge, heading straight out of it
    th = math.radians(38)
    nx, ny = math.cos(th) / 50, math.sin(th) / ry
    nl = math.hypot(nx, ny)
    nx, ny = nx / nl, ny / nl
    rx0, ry0 = 112 + 50 * math.cos(th) - 2.2 * nx, body_cy + ry * math.sin(th) - 2.2 * ny
    tail = (f"M{rx0:.2f},{ry0:.2f} C{rx0 + 9 * nx:.2f},{ry0 + 9 * ny:.2f} 146,{c2y + 1:.2f} "
            f"{c2x:.2f},{c2y:.2f} S{tip_x + 8:.2f},{tip_y + 6:.2f} {tip_x:.2f},{tip_y:.2f}")

    def top(x, inset=1.2):
        return body_cy - ry * math.sqrt(max(0.0, 1 - ((x - 112) / 50) ** 2)) + inset
    stripes = "".join(f'<path d="M{x:.2f},{top(x):.2f} q{dx},{h * 0.55:.2f} {dx * 0.3:.2f},{h:.2f}"/>'
                      for x, dx, h in ((110, 3, 14), (125, 3, 14), (140, 2.5, 12)))
    # z z z: three z's on a 1-loop cycle, each one third apart
    zs = []
    for k in range(3):
        u = (t + k / 3.0) % 1.0
        x = 86 + 18 * u + 2.5 * math.sin(u * 2 * math.pi)
        y = 52 - 40 * u
        s = 5 + 5 * u
        op = min(1.0, u / 0.15) * min(1.0, (1 - u) / 0.3)
        zs.append(z_path(x, y, s, op))
    sw = 1.9  # outline width
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 120" width="200" height="120">
  <!-- cushion -->
  <ellipse cx="100" cy="104" rx="88" ry="14" fill="#A9C48E" stroke="{LINE}" stroke-width="{sw}"/>
  <ellipse cx="100" cy="100.5" rx="80" ry="9.5" fill="#C3D9A9"/>
  <circle cx="30" cy="105" r="1.6" fill="#8DAE73"/><circle cx="170" cy="105" r="1.6" fill="#8DAE73"/>
  <!-- yarn ball -->
  <path d="M178,98 C186,92 192,102 196,96" fill="none" stroke="#5E9ACB" stroke-width="1.6" stroke-linecap="round"/>
  <circle cx="176" cy="95" r="10" fill="#8FC3EA" stroke="{LINE}" stroke-width="{sw}"/>
  <path d="M168,90 Q176,93 183,88 M167,97 Q176,100 185,94 M171,103 Q178,104 185,99 M171,87 Q173,95 170,104"
        fill="none" stroke="#5E9ACB" stroke-width="1.3" stroke-linecap="round"/>
  <!-- body -->
  <ellipse cx="112" cy="{body_cy:.2f}" rx="50" ry="{ry:.2f}" fill="{ORANGE}" stroke="{LINE}" stroke-width="{sw}"/>
  <g fill="none" stroke="{ORANGE_D}" stroke-width="3.4" stroke-linecap="round">{stripes}</g>
  <!-- tail (outline, fur, darker tip); it comes out from behind the body -->
  <path d="{tail}" fill="none" stroke="{LINE}" stroke-width="12.5" stroke-linecap="butt"/>
  <circle cx="{tip_x:.2f}" cy="{tip_y:.2f}" r="6.25" fill="{LINE}"/>
  <path d="{tail}" fill="none" stroke="{ORANGE}" stroke-width="8.6" stroke-linecap="butt"/>
  <circle cx="{tip_x:.2f}" cy="{tip_y:.2f}" r="4.3" fill="{ORANGE_D}"/>
  <!-- head -->
  <g transform="translate(0,{hy:.2f})">
    <path d="M40,74 L38.5,51 L58,63 Z" fill="{ORANGE}" stroke="{LINE}" stroke-width="{sw}" stroke-linejoin="round"/>
    <path d="M43,69 L42.5,57 L53,64 Z" fill="{PINK_L}"/>
    <path d="M67,62 L84,50 L85,73 Z" fill="{ORANGE}" stroke="{LINE}" stroke-width="{sw}" stroke-linejoin="round"/>
    <path d="M71,63 L81,56 L81.5,68 Z" fill="{PINK_L}"/>
    <ellipse cx="62" cy="80" rx="26" ry="21" fill="{ORANGE}" stroke="{LINE}" stroke-width="{sw}"/>
    <g fill="none" stroke="{ORANGE_D}" stroke-width="2.6" stroke-linecap="round">
      <path d="M55,61 l1,6"/><path d="M62,59.5 l0,7"/><path d="M69,61 l-1,6"/>
    </g>
    <ellipse cx="61.5" cy="91" rx="11" ry="7.5" fill="{CREAM}"/>
    <ellipse cx="46" cy="88" rx="4.6" ry="2.8" fill="{PINK}" opacity="0.55"/>
    <ellipse cx="77" cy="88" rx="4.6" ry="2.8" fill="{PINK}" opacity="0.55"/>
    <g fill="none" stroke="{LINE}" stroke-width="1.9" stroke-linecap="round">
      <path d="M47,81 Q52,85.5 57,81"/>
      <path d="M66,81 Q71,85.5 76,81"/>
      <path d="M61.5,89 q-1.2,3.2 -4.2,2.4 M61.5,89 q1.2,3.2 4.2,2.4" stroke-width="1.4"/>
    </g>
    <path d="M59,86.2 h5 l-2.5,2.9 Z" fill="{PINK}" stroke="{PINK}" stroke-width="1" stroke-linejoin="round"/>
  </g>
  <!-- front paws -->
  <ellipse cx="51" cy="100" rx="7.5" ry="4.6" fill="{CREAM}" stroke="{LINE}" stroke-width="{sw}"/>
  <ellipse cx="70" cy="101" rx="7.5" ry="4.6" fill="{CREAM}" stroke="{LINE}" stroke-width="{sw}"/>
  <g stroke="{LINE}" stroke-width="1" stroke-linecap="round">
    <path d="M49,98.5 v3 M53,98.5 v3 M68,99.5 v3 M72,99.5 v3"/>
  </g>
  {"".join(zs)}
</svg>'''


# --------------------------------------------------------------------------- peeking kitten (80x40)

GREY = "#A9B3C2"
GREY_D = "#7F8A9C"
WHITE = "#FBF7F2"


def peek_cat_svg(blink=0.0, ear=0.0, look=0.0):
    """blink 0 (open) .. 1 (closed); ear: right-ear twitch angle in degrees; look: eye shift."""
    sw = 1.7
    if blink < 0.5:
        ry = 3.6 * (1 - blink * 1.2)
        shine = blink == 0
        eyes = "".join(
            f'<ellipse cx="{x + look:.2f}" cy="{25 + (3.6 - ry) * 0.5:.2f}" rx="3.2" ry="{ry:.2f}" fill="#3A2A22"/>'
            + (f'<circle cx="{x + look + 1.1:.2f}" cy="{25 - ry * 0.45:.2f}" r="1.15" fill="#FFFFFF"/>'
               if shine else "")
            for x in (31.5, 48.5))
    else:
        eyes = "".join(f'<path d="M{x - 3.4:.2f},25 Q{x:.2f},28 {x + 3.4:.2f},25" fill="none" '
                       f'stroke="{LINE}" stroke-width="1.7" stroke-linecap="round"/>' for x in (31.5, 48.5))
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 40" width="80" height="40">
  <!-- ears -->
  <path d="M20,22 L19,3.5 L35,12 Z" fill="{GREY}" stroke="{LINE}" stroke-width="{sw}" stroke-linejoin="round"/>
  <path d="M22.5,17 L22,8 L30.5,12.5 Z" fill="{PINK_L}"/>
  <g transform="rotate({ear:.2f} 52 14)">
    <path d="M45,12 L61,3.5 L60,22 Z" fill="{GREY}" stroke="{LINE}" stroke-width="{sw}" stroke-linejoin="round"/>
    <path d="M49.5,12.5 L58,8 L57.5,17 Z" fill="{PINK_L}"/>
  </g>
  <!-- head (the bottom is hidden behind the edge) -->
  <ellipse cx="40" cy="30" rx="23" ry="20" fill="{GREY}" stroke="{LINE}" stroke-width="{sw}"/>
  <g fill="none" stroke="{GREY_D}" stroke-width="2.2" stroke-linecap="round">
    <path d="M34,11.5 l0.8,4.5"/><path d="M40,10.5 v5"/><path d="M46,11.5 l-0.8,4.5"/>
  </g>
  <ellipse cx="40" cy="33" rx="9.5" ry="6.5" fill="{WHITE}"/>
  <ellipse cx="25" cy="31" rx="3.8" ry="2.3" fill="{PINK}" opacity="0.6"/>
  <ellipse cx="55" cy="31" rx="3.8" ry="2.3" fill="{PINK}" opacity="0.6"/>
  {eyes}
  <path d="M38,29.6 h4 l-2,2.3 Z" fill="{PINK}" stroke="{PINK}" stroke-width="0.9" stroke-linejoin="round"/>
  <path d="M40,31.8 q-0.9,2.6 -3.4,1.9 M40,31.8 q0.9,2.6 3.4,1.9" fill="none" stroke="{LINE}"
        stroke-width="1.15" stroke-linecap="round"/>
  <!-- paws on the edge -->
  <g fill="{WHITE}" stroke="{LINE}" stroke-width="{sw}">
    <path d="M14,40.5 v-3.5 a6.5,5 0 0 1 13,0 v3.5"/>
    <path d="M53,40.5 v-3.5 a6.5,5 0 0 1 13,0 v3.5"/>
  </g>
  <g stroke="{LINE}" stroke-width="1" stroke-linecap="round">
    <path d="M18.5,34.5 v3 M22.5,34.5 v3 M57.5,34.5 v3 M61.5,34.5 v3"/>
  </g>
</svg>'''


def peek_frames():
    """40 frames @ 10 fps = 4 s: blink, look around, ear twitch, blink."""
    out = []
    for i in range(40):
        blink = {8: 0.45, 9: 1.0, 10: 1.0, 11: 0.45, 33: 0.45, 34: 1.0, 35: 0.45}.get(i, 0.0)
        ear = {22: -10, 23: -16, 24: -6, 25: -14, 26: -5}.get(i, 0)
        look = 0.0
        if 14 <= i <= 20:
            look = 1.2 * math.sin((i - 14) / 6 * math.pi)
        out.append((blink, ear, look))
    return out


# --------------------------------------------------------------------------- paws

def paw_svg(color, opacity=1.0, size=24):
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="{size}" height="{size}">
  <g fill="{color}" opacity="{opacity}">
    <ellipse cx="12" cy="16" rx="5.6" ry="4.6"/>
    <ellipse cx="5.2" cy="10.4" rx="2.3" ry="2.9" transform="rotate(-18 5.2 10.4)"/>
    <ellipse cx="9.6" cy="6.2" rx="2.3" ry="3" transform="rotate(-6 9.6 6.2)"/>
    <ellipse cx="14.4" cy="6.2" rx="2.3" ry="3" transform="rotate(6 14.4 6.2)"/>
    <ellipse cx="18.8" cy="10.4" rx="2.3" ry="2.9" transform="rotate(18 18.8 10.4)"/>
  </g>
</svg>'''


def paw_use(x, y, s, rot, color, opacity):
    k = s / 24.0
    return (f'<g transform="translate({x},{y}) rotate({rot}) scale({k:.4f}) translate(-12,-12)" '
            f'fill="{color}" opacity="{opacity}">'
            '<ellipse cx="12" cy="16" rx="5.6" ry="4.6"/>'
            '<ellipse cx="5.2" cy="10.4" rx="2.3" ry="2.9" transform="rotate(-18 5.2 10.4)"/>'
            '<ellipse cx="9.6" cy="6.2" rx="2.3" ry="3" transform="rotate(-6 9.6 6.2)"/>'
            '<ellipse cx="14.4" cy="6.2" rx="2.3" ry="3" transform="rotate(6 14.4 6.2)"/>'
            '<ellipse cx="18.8" cy="10.4" rx="2.3" ry="2.9" transform="rotate(18 18.8 10.4)"/></g>')


def paw_tile_svg():
    """120x120 tile: a little trail of faint paw prints (tiles seamlessly)."""
    c, o = "#B9824F", 0.10
    prints = [(22, 26, 14, -20), (42, 14, 14, -20), (82, 66, 13, 25), (98, 84, 13, 25),
              (30, 100, 11, 10)]
    body = "".join(paw_use(x, y, s, r, c, o) for x, y, s, r in prints)
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120" width="120" height="120">{body}</svg>'


# --------------------------------------------------------------------------- menu check boxes

def indicator_svg(kind):
    """16x16 check box / radio button for menus: kind in check_off, check_on, radio_off, radio_on."""
    if kind == "check_off":
        body = '<rect x="2" y="2" width="12" height="12" rx="3" fill="#FFFCF7" stroke="#C9A584" stroke-width="1.2"/>'
    elif kind == "check_on":
        body = ('<rect x="2" y="2" width="12" height="12" rx="3" fill="#F6B886" stroke="#C0763C" stroke-width="1.2"/>'
                '<path d="M4.8,8.2 L7,10.4 L11.3,5.6" fill="none" stroke="#3B2A20" stroke-width="1.7" '
                'stroke-linecap="round" stroke-linejoin="round"/>')
    elif kind == "radio_off":
        body = '<circle cx="8" cy="8" r="6" fill="#FFFCF7" stroke="#C9A584" stroke-width="1.2"/>'
    else:
        body = ('<circle cx="8" cy="8" r="6" fill="#FFFCF7" stroke="#C0763C" stroke-width="1.2"/>'
                '<circle cx="8" cy="8" r="3.2" fill="#D9772B"/>')
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" width="16" height="16">{body}</svg>'


# --------------------------------------------------------------------------- main

def main(out=HERE):
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)  # noqa: F841
    sizes = {}
    for scale, suffix in ((1, ""), (2, "@2x")):
        n = 24
        frames = [render(sleeping_cat_svg(i / n), 200, 120, scale) for i in range(n)]
        p = os.path.join(out, f"cat_sleep{suffix}.gif")
        sizes[p] = save_gif(frames, p, NAV_BG, duration=100)
        frames = [render(peek_cat_svg(*f), 80, 40, scale) for f in peek_frames()]
        p = os.path.join(out, f"cat_peek{suffix}.gif")
        sizes[p] = save_gif(frames, p, TOP_BG, duration=100)
        p = os.path.join(out, f"paw_tile{suffix}.png")
        render(paw_tile_svg(), 120, 120, scale).save(p, optimize=True)
        sizes[p] = os.path.getsize(p)
        p = os.path.join(out, f"paw{suffix}.png")
        render(paw_svg("#C46F35", 0.85), 24, 24, scale * 0.75).save(p, optimize=True)
        sizes[p] = os.path.getsize(p)
        for kind in ("check_off", "check_on", "radio_off", "radio_on"):
            p = os.path.join(out, f"{kind}{suffix}.png")
            render(indicator_svg(kind), 16, 16, scale).save(p, optimize=True)
            sizes[p] = os.path.getsize(p)
    for p, s in sizes.items():
        print(f"{os.path.basename(p):20s} {s / 1024:7.1f} KB")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else HERE)
