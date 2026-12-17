"""Generate SnapCut's flat app icon (assets/snapcut.png + assets/snapcut.ico).

Design: a blue gradient squircle with a white play triangle inside four
crop-corner brackets — "cut it down, press play".
Run:  python tools/make_icon.py
"""
from __future__ import annotations

import os
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "assets")
S = 1024  # working resolution (supersampled, then downscaled)


def lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def make_icon() -> Image.Image:
    # diagonal gradient squircle
    top = (37, 99, 235)      # #2563eb
    bottom = (56, 189, 248)  # #38bdf8
    grad = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    px = grad.load()
    for y in range(S):
        for x in range(S):
            t = (x * 0.35 + y * 0.65) / S
            px[x, y] = lerp(top, bottom, t) + (255,)

    mask = Image.new("L", (S, S), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle((40, 40, S - 40, S - 40), radius=220, fill=255)
    # subtle inner highlight ring
    icon = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    icon.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(icon, "RGBA")

    # soft top gloss
    gloss = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(gloss)
    gd.ellipse((-260, -640, S + 260, S * 0.52), fill=(255, 255, 255, 26))
    gl_mask = Image.composite(gloss.split()[3], Image.new("L", (S, S), 0), mask)
    icon = Image.alpha_composite(icon, Image.merge("RGBA", (*[gloss.split()[0]] * 3, gl_mask)))
    d = ImageDraw.Draw(icon, "RGBA")

    # crop-corner brackets
    inset = 214
    arm = 118
    width = 44
    white = (255, 255, 255, 235)
    r = 30
    corners = [
        ((inset, inset + arm), (inset + arm, inset), (inset, inset)),
        ((S - inset, inset + arm), (S - inset - arm, inset), (S - inset, inset)),
        ((inset, S - inset - arm), (inset + arm, S - inset), (inset, S - inset)),
        ((S - inset, S - inset - arm), (S - inset - arm, S - inset), (S - inset, S - inset)),
    ]
    for p1, p2, corner in corners:
        d.line([p1, corner], fill=white, width=width)
        d.line([corner, p2], fill=white, width=width)
        # round joints at the ends
        for p in (p1, p2, corner):
            d.ellipse((p[0] - width / 2, p[1] - width / 2, p[0] + width / 2, p[1] + width / 2), fill=white)

    # rounded play triangle
    cx, cy = S * 0.525, S * 0.5
    h = 196
    w = 172
    tri = Image.new("L", (S, S), 0)
    td = ImageDraw.Draw(tri)
    td.polygon([(cx - w * 0.55, cy - h), (cx - w * 0.55, cy + h), (cx + w, cy)], fill=255)
    # round the corners by dilating then eroding via blur+threshold
    from PIL import ImageFilter
    tri_soft = tri.filter(ImageFilter.GaussianBlur(34))
    tri_round = tri_soft.point(lambda v: 255 if v > 128 else 0)
    # keep size stable: scale around centroid
    tri_layer = Image.new("RGBA", (S, S), (255, 255, 255, 0))
    tri_layer.putalpha(tri_round)
    # slight drop shadow under the triangle for depth
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    shadow.putalpha(tri_round.point(lambda v: int(v * 0.22)))
    shadow = shadow.transform(shadow.size, Image.AFFINE, (1, 0, 0, 0, 1, -14))
    icon = Image.alpha_composite(icon, shadow)
    icon = Image.alpha_composite(icon, tri_layer)
    return icon


def main() -> None:
    os.makedirs(ASSETS, exist_ok=True)
    icon = make_icon()
    png512 = icon.resize((512, 512), Image.LANCZOS)
    png512.save(os.path.join(ASSETS, "snapcut.png"))
    png256 = icon.resize((256, 256), Image.LANCZOS)
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    frames = [icon.resize((s, s), Image.LANCZOS) for s in sizes]
    frames[-1].save(os.path.join(ASSETS, "snapcut.ico"), format="ICO",
                    sizes=[(s, s) for s in sizes], append_images=frames[:-1])
    print("Wrote assets/snapcut.png and assets/snapcut.ico")


if __name__ == "__main__":
    main()
