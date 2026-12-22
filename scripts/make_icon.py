import os

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "assets", "app.ico")

S = 1024
BG = (22, 26, 32, 255)
FG = (106, 176, 243, 255)

img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle([0, 0, S - 1, S - 1], radius=S * 7 // 32, fill=BG)

cx = cy = S // 2
ring_r = S * 6 // 32
ring_w = int(S * 2.4 / 32)
d.ellipse([cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r],
          outline=FG, width=ring_w)

orbit = Image.new("RGBA", (S, S), (0, 0, 0, 0))
od = ImageDraw.Draw(orbit)
rx = S * 12 // 32
ry = S * 5 // 32
ow = int(S * 1.6 / 32)
od.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], outline=FG, width=ow)
orbit = orbit.rotate(24, resample=Image.BICUBIC)
img = Image.alpha_composite(img, orbit)

d = ImageDraw.Draw(img)
dot_r = int(S * 1.8 / 32)
d.ellipse([cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r], fill=FG)

img = img.resize((256, 256), Image.LANCZOS)
os.makedirs(os.path.dirname(OUT), exist_ok=True)
img.save(OUT, sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
print(OUT, os.path.getsize(OUT))
