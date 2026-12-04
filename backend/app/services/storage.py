import hashlib
import io
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from PIL import Image, ImageOps
from app.core.config import get_settings


class StorageAdapter(ABC):
    """存储抽象层：Day 1 使用本地磁盘，Day 2 无缝切换 GCS (gs://) 或 Cloudflare R2。"""

    @abstractmethod
    def save_bytes(self, category: str, subdir: str, filename: str, data: bytes) -> tuple[str, str | None]:
        """返回 (local_relative_path, cloud_uri)。"""

    @abstractmethod
    def resolve_local_path(self, relative_path: str) -> Path:
        """解析本地绝对路径。"""

    @abstractmethod
    def to_media_url(self, relative_path: str | None) -> str | None:
        """转换为前端可访问的静态资源 URL。"""


class LocalStorageAdapter(StorageAdapter):
    def __init__(self, root_dir: Path | None = None) -> None:
        self.root_dir = (root_dir or get_settings().storage_root).resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def save_bytes(self, category: str, subdir: str, filename: str, data: bytes) -> tuple[str, str | None]:
        safe_name = Path(filename).name.replace(" ", "_")
        target_dir = self.root_dir / category / subdir
        target_dir.mkdir(parents=True, exist_ok=True)
        target_file = target_dir / safe_name
        target_file.write_bytes(data)
        rel = target_file.relative_to(self.root_dir).as_posix()
        return rel, None

    def allocate_path(self, category: str, subdir: str, filename: str) -> tuple[Path, str]:
        safe_name = Path(filename).name.replace(" ", "_")
        target_dir = self.root_dir / category / subdir
        target_dir.mkdir(parents=True, exist_ok=True)
        target_file = target_dir / safe_name
        rel = target_file.relative_to(self.root_dir).as_posix()
        return target_file, rel

    def resolve_local_path(self, relative_path: str) -> Path:
        p = Path(relative_path)
        if p.is_absolute():
            return p
        return (self.root_dir / relative_path).resolve()

    def to_media_url(self, relative_path: str | None) -> str | None:
        if not relative_path:
            return None
        return f"/media/{relative_path.lstrip('/')}"


def normalize_uploaded_image(raw_bytes: bytes, max_side: int = 2048) -> tuple[bytes, str, int, int, str]:
    """
    压缩并规范化电商上传商品图：
    - 修正手机拍摄 EXIF 旋转
    - 统一转为 RGB JPEG（保留高画质 92），长边不超过 2048px 以节省多模态输入 Token 费用
    - 返回 (jpeg_bytes, md5_hex, width, height, ext)
    """
    with Image.open(io.BytesIO(raw_bytes)) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[-1])
            img = bg
        elif img.mode != "RGB":
            img = img.convert("RGB")

        w, h = img.size
        if max(w, h) > max_side:
            img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            w, h = img.size

        out = io.BytesIO()
        img.save(out, format="JPEG", quality=92, optimize=True)
        out_bytes = out.getvalue()

    md5_hex = hashlib.md5(out_bytes).hexdigest()
    return out_bytes, md5_hex, w, h, ".jpg"


def get_storage() -> LocalStorageAdapter:
    return LocalStorageAdapter()


def unique_filename(prefix: str, ext: str) -> str:
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    return f"{prefix}_{uuid.uuid4().hex[:10]}{clean_ext}"
