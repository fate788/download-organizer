"""Generate small, valid file samples without touching the selected user folder."""

from io import BytesIO
from pathlib import Path
from struct import pack
from tempfile import mkdtemp
from zipfile import ZIP_DEFLATED, ZipFile
import zlib


def _pdf(title):
    stream = f"BT /F1 18 Tf 50 720 Td ({title}) Tj ET".encode("ascii")
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    )
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{index} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        pdf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    pdf.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(pdf)


def _chunk(kind, data):
    return pack(">I", len(data)) + kind + data + pack(">I", zlib.crc32(kind + data))


def _png():
    width, height = 60, 36
    colors = [(26, 41, 53), (56, 84, 100), (244, 179, 100)]
    lines = []
    for y in range(height):
        pixels = [colors[1 if y > height / 2 else 0] for _ in range(width)]
        if 8 <= y <= 16:
            for x in range(43, 51):
                pixels[x] = colors[2]
        lines.append(b"\0" + bytes(component for pixel in pixels for component in pixel))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(b"".join(lines)))
        + _chunk(b"IEND", b"")
    )


def make_demo_folder(parent: Path | None = None) -> Path:
    if parent is not None:
        parent = Path(parent)
        parent.mkdir(parents=True, exist_ok=True)
    folder = Path(mkdtemp(prefix="下载整理示例-", dir=parent))
    (folder / "文档").mkdir()
    (folder / "报名须知.pdf").write_bytes(_pdf("New workshop notes"))
    (folder / "文档" / "报名须知.pdf").write_bytes(_pdf("Existing workshop notes"))
    (folder / "资料清单.txt").write_text("活动资料\n场地地图\n人员名单\n", encoding="utf-8")
    (folder / "活动预算.csv").write_text("项目,预算\n物料,120\n打印,30\n", encoding="utf-8-sig")
    (folder / "校园夜景.png").write_bytes(_png())
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("参考资料.txt", "本目录用来体验文件整理。\n")
    (folder / "参考资料.zip").write_bytes(buffer.getvalue())
    (folder / "正在下载.crdownload").write_bytes(b"download in progress")
    return folder
