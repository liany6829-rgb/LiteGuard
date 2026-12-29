"""生成轻盾管家 (LiteGuard) 专属高精多分辨率桌面图标 (.ico + .png)"""
import math
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
ASSETS_DIR.mkdir(parents=True, exist_ok=True)


def _lerp_color(c1, c2, t: float):
    return tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(len(c1)))


def generate_icon() -> Path:
    # 512x512 超采样绘制，再平滑缩放到 ICO 多尺寸，保证边缘丝滑锐利
    S = 512
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # 1. 圆角深海科技底板 (Squircle / Rounded Rect) + 径向微光
    bg = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    px = bg.load()
    for y in range(S):
        ty = y / (S - 1)
        for x in range(S):
            tx = x / (S - 1)
            # 深蓝到深青黑对角渐变
            base = _lerp_color((14, 28, 54, 255), (8, 17, 32, 255), (tx * 0.45 + ty * 0.55))
            # 右上角微弱极光青绿高光
            dx = (tx - 0.72)
            dy = (ty - 0.22)
            dist = math.sqrt(dx * dx + dy * dy)
            glow = max(0.0, 1.0 - dist / 0.65) ** 2.2
            r = min(255, int(base[0] + 18 * glow))
            g = min(255, int(base[1] + 92 * glow))
            b = min(255, int(base[2] + 95 * glow))
            px[x, y] = (r, g, b, 255)

    # 圆角遮罩
    mask = Image.new("L", (S, S), 0)
    md = ImageDraw.Draw(mask)
    pad = 24
    radius = 112
    md.rounded_rectangle([pad, pad, S - pad, S - pad], radius=radius, fill=255)

    # 柔和外投影
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle([pad, pad + 8, S - pad, S - pad + 8], radius=radius, fill=(2, 8, 23, 145))
    shadow = shadow.filter(ImageFilter.GaussianBlur(14))
    img = Image.alpha_composite(img, shadow)

    card = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    card.paste(bg, (0, 0), mask)
    img = Image.alpha_composite(img, card)

    # 细腻玻璃内描边
    border = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    bd = ImageDraw.Draw(border)
    bd.rounded_rectangle(
        [pad + 2, pad + 2, S - pad - 2, S - pad - 2],
        radius=radius - 2,
        outline=(56, 189, 248, 85),
        width=4,
    )
    img = Image.alpha_composite(img, border)

    # 2. 盾牌外发光层
    shield_pts = [
        (256, 84),
        (394, 136),
        (386, 266),
        (376, 326),
        (348, 376),
        (306, 412),
        (256, 438),
        (206, 412),
        (164, 376),
        (136, 326),
        (126, 266),
        (118, 136),
    ]
    glow_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow_layer)
    gd.polygon(shield_pts, fill=(16, 185, 129, 115))
    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(24))
    img = Image.alpha_composite(img, glow_layer)

    # 3. 主盾牌（翡翠绿 -> 赛博青 渐变）
    shield_grad = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    spx = shield_grad.load()
    for y in range(80, 445):
        t = (y - 80) / 365.0
        for x in range(110, 405):
            tx = (x - 110) / 295.0
            c = _lerp_color((52, 211, 153, 255), (6, 182, 212, 255), min(1.0, max(0.0, t * 0.72 + tx * 0.28)))
            spx[x, y] = c

    shield_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(shield_mask).polygon(shield_pts, fill=255)
    shield_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    shield_layer.paste(shield_grad, (0, 0), shield_mask)
    img = Image.alpha_composite(img, shield_layer)

    # 盾牌左半高光立体切面
    facet = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    fd = ImageDraw.Draw(facet)
    left_half = [
        (256, 84),
        (256, 438),
        (206, 412),
        (164, 376),
        (136, 326),
        (126, 266),
        (118, 136),
    ]
    fd.polygon(left_half, fill=(255, 255, 255, 34))
    img = Image.alpha_composite(img, facet)

    # 盾牌内凹深色核心区
    inner_pts = [
        (256, 116),
        (364, 157),
        (357, 262),
        (348, 312),
        (324, 354),
        (292, 382),
        (256, 404),
        (220, 382),
        (188, 354),
        (164, 312),
        (155, 262),
        (148, 157),
    ]
    inner_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    idraw = ImageDraw.Draw(inner_layer)
    idraw.polygon(inner_pts, fill=(10, 24, 42, 225))
    img = Image.alpha_composite(img, inner_layer)

    # 4. 中心发光闪电（代表一键加速与极致响应）
    bolt_pts = [
        (274, 152),
        (194, 268),
        (252, 268),
        (234, 366),
        (322, 244),
        (264, 244),
    ]
    bolt_glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(bolt_glow).polygon(bolt_pts, fill=(52, 211, 153, 170))
    bolt_glow = bolt_glow.filter(ImageFilter.GaussianBlur(10))
    img = Image.alpha_composite(img, bolt_glow)

    bolt_solid = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(bolt_solid).polygon(bolt_pts, fill=(236, 253, 245, 255))
    img = Image.alpha_composite(img, bolt_solid)

    # 盾牌外轮廓精修亮边
    rim = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(rim).line(shield_pts + [shield_pts[0]], fill=(167, 243, 208, 185), width=5, joint="curve")
    img = Image.alpha_composite(img, rim)

    # 导出高清 PNG 与多尺寸 Windows ICO
    png_path = ASSETS_DIR / "liteguard_icon.png"
    ico_path = ASSETS_DIR / "liteguard.ico"
    img.save(png_path, format="PNG")
    img.save(
        ico_path,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    print(f"ICON_GENERATED: {ico_path}")
    return ico_path


if __name__ == "__main__":
    generate_icon()
