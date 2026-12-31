"""Write a word across the foot of an icon, so the trial version can't be mistaken for the everyday app.
label_icon.py <icon.png> <word>"""
import sys

from PIL import Image, ImageDraw, ImageFont

path, word = sys.argv[1:3]
im = Image.open(path).convert("RGBA")
w, h = im.size
band = Image.new("RGBA", im.size, (0, 0, 0, 0))
d = ImageDraw.Draw(band)
d.rectangle([0, int(h * .64), w, int(h * .84)], fill=(31, 111, 64, 255))
d.text((w / 2, h * .74), word, font=ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", int(h * .15), index=1),
       fill="white", anchor="mm")
im.paste(band, (0, 0), Image.composite(band.getchannel("A"), Image.new("L", im.size, 0), im.getchannel("A")))
im.save(path)
