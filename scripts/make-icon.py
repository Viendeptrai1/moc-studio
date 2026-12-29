from PIL import Image, ImageDraw, ImageFont
from pathlib import Path
root=Path(__file__).resolve().parent.parent
im=Image.new('RGBA',(1024,1024),(0,0,0,0));d=ImageDraw.Draw(im)
d.rounded_rectangle((32,32,992,992),radius=218,fill='#e9eddf')
d.ellipse((181,181,843,843),outline='#b8c4a8',width=3)
d.ellipse((221,221,803,803),outline='#c6cfba',width=3)
font=ImageFont.truetype('/System/Library/Fonts/Supplemental/Georgia.ttf',350)
d.text((512,472),'m',anchor='mm',font=font,fill='#61744e')
d.ellipse((685,650,727,692),fill='#7e916b')
im.save(root/'src-tauri/icons/icon.png')
