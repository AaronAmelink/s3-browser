import codecs
import mimetypes
from pathlib import PurePosixPath

TEXT_PREVIEW_BYTES = 256 * 1024
HEX_PREVIEW_BYTES = 1024
HEX_BYTES_PER_LINE = 16

GENERIC_TYPES = {"", "application/octet-stream", "binary/octet-stream"}
IMAGE_TYPES = {
    "image/avif",
    "image/bmp",
    "image/gif",
    "image/jpeg",
    "image/png",
    "image/svg+xml",
    "image/webp",
    "image/x-icon",
    "image/vnd.microsoft.icon",
}
TEXT_TYPES = {
    "application/javascript",
    "application/json",
    "application/sql",
    "application/toml",
    "application/x-ndjson",
    "application/x-sh",
    "application/x-yaml",
    "application/xml",
    "application/yaml",
}
TEXT_SUFFIXES = {
    ".cfg", ".conf", ".env", ".ini", ".jsonl", ".log", ".md", ".ndjson",
    ".sql", ".toml", ".ts", ".yaml", ".yml",
}  # fmt: skip
COMPRESSED_ENCODINGS = {"br", "deflate", "gzip", "zstd"}


def effective_content_type(key: str, stored_type: str) -> str:
    """Return the bare media type, guessed from the key when the stored one is generic."""
    media_type = stored_type.partition(";")[0].strip().lower()
    if media_type not in GENERIC_TYPES:
        return media_type
    if PurePosixPath(key).suffix.lower() in TEXT_SUFFIXES:
        return "text/plain"
    guessed_type, compression = mimetypes.guess_type(key)
    if guessed_type and not compression:
        return guessed_type
    return "application/octet-stream"


def preview_kind(content_type: str, content_encoding: str) -> str:
    if content_type in IMAGE_TYPES:
        return "image"
    if content_encoding in COMPRESSED_ENCODINGS:
        return "hex"
    is_text = (
        content_type.startswith("text/")
        or content_type in TEXT_TYPES
        or content_type.endswith(("+json", "+xml"))
    )
    return "text" if is_text else "hex"


def decode_text(content: bytes, truncated: bool) -> str:
    # A non-final decode drops a character cut in half by the size limit.
    decoder = codecs.getincrementaldecoder("utf-8-sig")(errors="replace")
    return decoder.decode(content, final=not truncated)


def hex_dump(content: bytes) -> str:
    lines = []
    for offset in range(0, len(content), HEX_BYTES_PER_LINE):
        line = content[offset : offset + HEX_BYTES_PER_LINE]
        hex_column = line.hex(" ").ljust(HEX_BYTES_PER_LINE * 3 - 1)
        ascii_column = "".join(chr(byte) if 32 <= byte < 127 else "." for byte in line)
        lines.append(f"{offset:08x}  {hex_column}  {ascii_column}")
    return "\n".join(lines)
