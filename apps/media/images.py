from io import BytesIO

from django.core.exceptions import ValidationError
from PIL import Image, ImageOps

MAX_UPLOAD_BYTES = 5 * 1024 * 1024


def normalize_image(upload, *, max_side):
    data = upload.read(MAX_UPLOAD_BYTES + 1)
    if not data or len(data) > MAX_UPLOAD_BYTES:
        raise ValidationError("图片大小不能超过 5 MB。")
    try:
        with Image.open(BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as image:
            if image.width * image.height > 12_000_000 or getattr(image, "is_animated", False):
                raise ValidationError("图片像素过大或包含动画。")
            image = ImageOps.exif_transpose(image).convert("RGBA")
            image.thumbnail((max_side, max_side))
            clean = Image.new("RGBA", image.size)
            clean.paste(image)
            output = BytesIO()
            clean.save(output, format="PNG")
            output.seek(0)
            return output, clean.width, clean.height
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ValidationError("请上传有效的 JPEG、PNG 或 WebP 图片。") from None
