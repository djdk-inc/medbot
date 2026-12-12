import io
import zlib

from PIL import Image, ImageDraw, ImageFont


def pdf_object(number: int, body: bytes) -> bytes:
    return f"{number} 0 obj\n".encode() + body + b"\nendobj\n"


def assemble_pdf(objects: list[bytes]) -> bytes:
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += pdf_object(number, body)
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{offset:010d} 00000 n \n" for offset in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def text_pdf(lines: list[str]) -> bytes:
    commands = ["BT", "/F1 12 Tf", "14 TL", "72 720 Td"]
    commands += [f"({escape(line)}) Tj T*" for line in lines]
    commands.append("ET")
    stream = "\n".join(commands).encode()
    return assemble_pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> "
            b"/Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream",
        ]
    )


def scan_image(lines: list[str], tilt: float = 0.6) -> Image.Image:
    image = Image.new("L", (1400, 120 + 80 * len(lines)), 255)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=36)
    for index, line in enumerate(lines):
        draw.text((40, 40 + index * 80), line, fill=0, font=font)
    return image.rotate(tilt, fillcolor=255)


def png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def scanned_pdf(lines: list[str]) -> bytes:
    buffer = io.BytesIO()
    scan_image(lines).save(buffer, format="PDF", resolution=150)
    return buffer.getvalue()


def scanned_png(lines: list[str]) -> bytes:
    return png(scan_image(lines))


def blank_png() -> bytes:
    return png(Image.new("L", (800, 600), 255))


def truncated_pdf(lines: list[str]) -> bytes:
    return text_pdf(lines)[:120]


def garbage_pdf() -> bytes:
    return b"%PDF-1.4\n" + zlib.compress(b"not a document") * 4
