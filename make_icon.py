"""V1.5.0: 用 PIL 程序化绘制哆啦A梦图标，生成完整 .icns"""
import os, subprocess
from PIL import Image, ImageDraw

SIZE = 1024
BLUE = (0, 159, 230)
BLUE_DARK = (0, 122, 200)
WHITE = (255, 255, 255)
FACE = (250, 250, 250)
RED = (220, 50, 50)
YELLOW = (255, 200, 60)
BLACK = (20, 20, 30)
PINK = (255, 180, 200)


def make_doraemon(size: int) -> Image.Image:
    """程序化绘制哆啦A梦图标"""
    s = size
    img = Image.new('RGBA', (s, s), (255, 255, 255, 0))
    d = ImageDraw.Draw(img, 'RGBA')

    cx, cy = s // 2, int(s * 0.55)

    # 身体 (白色)
    bw, bh = int(s * 0.85), int(s * 0.55)
    body_top = cy + int(s * 0.1)
    d.ellipse([cx - bw // 2, body_top, cx + bw // 2, body_top + bh], fill=WHITE, outline=BLACK, width=max(2, s // 200))

    # 头部 (蓝色)
    hr = int(s * 0.45)
    head_cy = cy - int(s * 0.05)
    d.ellipse([cx - hr, head_cy - hr, cx + hr, head_cy + hr], fill=BLUE, outline=BLACK, width=max(2, s // 200))

    # 脸部 (白色椭圆)
    fw, fh = int(hr * 1.65), int(hr * 1.45)
    d.ellipse([cx - fw // 2, head_cy - int(hr * 0.1), cx + fw // 2, head_cy - int(hr * 0.1) + fh], fill=FACE, outline=BLACK, width=max(2, s // 200))

    # 眼睛
    eye_w = int(hr * 0.45)
    eye_h = int(hr * 0.55)
    eye_y = head_cy - int(hr * 0.25)
    for sign in (-1, 1):
        ecx = cx + sign * int(hr * 0.4)
        d.ellipse([ecx - eye_w // 2, eye_y - eye_h // 2, ecx + eye_w // 2, eye_y + eye_h // 2], fill=WHITE, outline=BLACK, width=max(2, s // 150))
        # 黑瞳贴右边
        pcx = ecx + int(eye_w * 0.15)
        pr = int(eye_w * 0.28)
        d.ellipse([pcx - pr, eye_y - pr, pcx + pr, eye_y + pr], fill=BLACK)
        # 高光
        hr2 = int(pr * 0.35)
        d.ellipse([pcx - hr2, eye_y - pr // 2, pcx + hr2 // 2, eye_y - pr // 6], fill=WHITE)

    # 鼻子 (红圆)
    nr = int(hr * 0.16)
    ny = eye_y + int(eye_h * 0.7)
    d.ellipse([cx - nr, ny - nr, cx + nr, ny + nr], fill=RED, outline=BLACK, width=max(2, s // 200))
    # 鼻子高光
    hln = int(nr * 0.35)
    d.ellipse([cx - nr // 2, ny - nr // 2, cx - nr // 2 + hln, ny - nr // 2 + hln], fill=(255, 200, 200))

    # 人中 (竖线)
    d.line([cx, ny + nr, cx, ny + int(hr * 0.3)], fill=BLACK, width=max(2, s // 100))

    # 嘴巴 (人字笑)
    my = ny + int(hr * 0.3)
    mw = int(hr * 0.5)
    d.arc([cx - mw, my, cx, my + int(hr * 0.5)], 20, 80, fill=RED, width=max(2, s // 60))
    d.arc([cx, my, cx + mw, my + int(hr * 0.5)], 100, 160, fill=RED, width=max(2, s // 60))

    # 舌头
    tongue_w = int(mw * 0.4)
    tongue_h = int(hr * 0.18)
    tongue_top = my + int(hr * 0.2)
    d.ellipse([cx - tongue_w // 2, tongue_top, cx + tongue_w // 2, tongue_top + tongue_h], fill=(230, 80, 80))

    # 脸颊 (粉色)
    cr = int(hr * 0.18)
    cy_cheek = my
    for sign in (-1, 1):
        d.ellipse([cx + sign * int(hr * 0.7) - cr // 2, cy_cheek - cr // 2,
                   cx + sign * int(hr * 0.7) + cr // 2, cy_cheek + cr // 2], fill=(255, 150, 180, 180))

    # 胡子
    for i, wy in enumerate([ny, ny + int(hr * 0.1), ny + int(hr * 0.2)]):
        d.line([cx - nr - 5, wy, cx - int(hr * 0.9), wy - int(hr * 0.05) + i * 6], fill=BLACK, width=max(2, s // 130))
        d.line([cx + nr + 5, wy, cx + int(hr * 0.9), wy - int(hr * 0.05) + i * 6], fill=BLACK, width=max(2, s // 130))

    # 项圈 (红)
    collar_y = body_top - 5
    collar_w = int(bw * 0.95)
    collar_h = int(hr * 0.22)
    d.rectangle([cx - collar_w // 2, collar_y, cx + collar_w // 2, collar_y + collar_h], fill=(220, 30, 30))
    d.ellipse([cx - collar_w // 2, collar_y - collar_h // 2, cx + collar_w // 2, collar_y + collar_h // 2], fill=(220, 30, 30))
    d.ellipse([cx - collar_w // 2, collar_y + collar_h // 2 - 5, cx + collar_w // 2, collar_y + collar_h + collar_h // 2], fill=(220, 30, 30))

    # 铃铛
    bell_r = int(hr * 0.18)
    bell_cy = collar_y + collar_h + bell_r - 5
    d.ellipse([cx - bell_r, bell_cy - bell_r, cx + bell_r, bell_cy + bell_r], fill=YELLOW, outline=(180, 140, 0), width=max(2, s // 130))
    d.line([cx - bell_r + 5, bell_cy - 5, cx + bell_r - 5, bell_cy - 5], fill=(180, 140, 0), width=max(2, s // 130))
    d.ellipse([cx - 5, bell_cy + bell_r // 4, cx + 5, bell_cy + bell_r // 4 + 10], fill=(80, 50, 0))

    # 口袋
    pocket_r = int(bw * 0.35)
    pocket_cy = body_top + int(bh * 0.35)
    d.pieslice([cx - pocket_r, pocket_cy - pocket_r // 2, cx + pocket_r, pocket_cy + pocket_r], 180, 360, fill=WHITE, outline=BLACK, width=max(2, s // 200))
    hand_r = int(pocket_r * 0.5)
    d.ellipse([cx - hand_r, pocket_cy - hand_r // 2, cx + hand_r, pocket_cy + hand_r], fill=WHITE, outline=BLACK, width=max(2, s // 200))

    # 双手
    for sign in (-1, 1):
        hcx = cx + sign * int(bw * 0.5)
        hcy = body_top + int(bh * 0.5)
        hr3 = int(bw * 0.12)
        d.ellipse([hcx - hr3, hcy - hr3, hcx + hr3, hcy + hr3], fill=WHITE, outline=BLACK, width=max(2, s // 200))

    # 脚
    foot_y = body_top + bh - 10
    d.ellipse([cx - bw // 2 + 20, foot_y, cx - bw // 2 + 20 + int(bw * 0.4), foot_y + int(bw * 0.15)], fill=WHITE, outline=BLACK, width=max(2, s // 200))
    d.ellipse([cx + bw // 2 - 20 - int(bw * 0.4), foot_y, cx + bw // 2 - 20, foot_y + int(bw * 0.15)], fill=WHITE, outline=BLACK, width=max(2, s // 200))

    # 应用 macOS 圆角蒙版
    mask = Image.new('L', (s, s), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([0, 0, s, s], radius=int(s * 0.22), fill=255)
    rounded = Image.new('RGBA', (s, s), (255, 255, 255, 0))
    rounded.paste(img, (0, 0), mask)
    return rounded


def main():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    assets_dir = os.path.join(base_dir, 'assets')
    os.makedirs(assets_dir, exist_ok=True)

    # 1. 生成 1024 PNG
    icon = make_doraemon(1024)
    png = os.path.join(assets_dir, 'icon_1024.png')
    icon.save(png, 'PNG')
    print(f'✅ 1024 PNG: {png}')

    # 2. 完整 iconset
    iconset = os.path.join(assets_dir, 'icon.iconset')
    if os.path.exists(iconset):
        subprocess.run(['rm', '-rf', iconset])
    os.makedirs(iconset, exist_ok=True)

    sizes = [16, 32, 64, 128, 256, 512, 1024]
    for s in sizes:
        img = make_doraemon(s)
        img.save(f'{iconset}/icon_{s}x{s}.png', 'PNG')
        if s <= 512:
            img2x = make_doraemon(s * 2)
            img2x.save(f'{iconset}/icon_{s}x{s}@2x.png', 'PNG')

    print(f'✅ iconset: {iconset}')

    # 3. 转 .icns
    icns = os.path.join(assets_dir, 'icon.icns')
    if os.path.exists(icns):
        os.remove(icns)
    r = subprocess.run(['iconutil', '-c', 'icns', iconset, '-o', icns],
                       capture_output=True, text=True)
    if r.returncode == 0:
        print(f'✅ ICNS: {icns} ({os.path.getsize(icns)//1024} KB)')
    else:
        print(f'❌ {r.stderr}')


if __name__ == '__main__':
    main()
