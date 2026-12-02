"""Armazenamento de anexos em disco local.

A chave (`storage_key`) é relativa, então trocar por um bucket S3/R2 depois
exige só outra implementação de `save`/`open_path`, sem migrar o banco.
"""

import logging
import uuid
from pathlib import Path

from fastapi import UploadFile
from starlette.concurrency import run_in_threadpool

from app.core.config import settings

log = logging.getLogger(__name__)

CHUNK = 1024 * 1024
# O nome do arquivo no disco ({uuid}_{nome}): o fim do nome original até 120 bytes em UTF-8. O
# sistema de arquivos conta bytes (255 no nome inteiro) e letra acentuada ocupa 2 ("ç").
SAFE_NAME_BYTES = 120


class UploadTooLarge(Exception):
    pass


def _root() -> Path:
    return Path(settings.MEDIA_ROOT).resolve()


def _safe_name(filename: str) -> str:
    """Só letras, números e "._-" (o resto vira "_"), o fim (com a extensão) até SAFE_NAME_BYTES
    bytes em UTF-8, sem cortar uma letra no meio."""
    name = Path(filename or "arquivo").name
    keep = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
    tail = keep.encode("utf-8")[-SAFE_NAME_BYTES:].decode("utf-8", errors="ignore")
    return tail or "arquivo"


def _discard(dest: Path) -> None:
    """Tira o arquivo pela metade depois de um erro, sem trocar o erro de verdade por outro: uma
    falha do disco aqui fica só no log."""
    try:
        dest.unlink(missing_ok=True)
    except OSError:
        log.warning("Arquivo pela metade não apagado do disco: %s", dest)


async def save_upload_in(
    folder: str, upload: UploadFile, *, max_mb: int | None = None
) -> tuple[str, int]:
    """Grava o arquivo em `folder` ({folder}/{uuid}_{nome}) e devolve (storage_key, tamanho em
    bytes). Limite: `max_mb` ou, sem ele, MAX_UPLOAD_MB."""
    limit_mb = settings.MAX_UPLOAD_MB if max_mb is None else max_mb
    key = f"{folder}/{uuid.uuid4().hex}_{_safe_name(upload.filename or '')}"
    dest = _root() / key
    await run_in_threadpool(dest.parent.mkdir, parents=True, exist_ok=True)
    limit = limit_mb * 1024 * 1024
    size = 0
    try:
        with dest.open("wb") as fh:
            while chunk := await upload.read(CHUNK):
                size += len(chunk)
                if size > limit:
                    raise UploadTooLarge(f"Arquivo maior que {limit_mb} MB")
                await run_in_threadpool(fh.write, chunk)
    except BaseException:
        # Grande demais, envio interrompido ou disco cheio: não sobra arquivo pela metade.
        _discard(dest)
        raise
    return key, size


async def save_upload(ticket_id: uuid.UUID, upload: UploadFile) -> tuple[str, int]:
    """Anexo da OS: grava em tickets/{id}/ e devolve (storage_key, tamanho em bytes)."""
    return await save_upload_in(f"tickets/{ticket_id}", upload)


def open_path(storage_key: str) -> Path:
    path = (_root() / storage_key).resolve()
    if _root() not in path.parents:
        raise FileNotFoundError(storage_key)
    return path


async def save_bytes(folder: str, extension: str, data: bytes) -> str:
    """Grava um arquivo já em memória (ex.: foto em base64) e devolve a storage_key."""
    key = f"{folder}/{uuid.uuid4().hex}.{extension}"
    dest = _root() / key
    await run_in_threadpool(dest.parent.mkdir, parents=True, exist_ok=True)
    await run_in_threadpool(dest.write_bytes, data)
    return key


def image_extension(data: bytes) -> str | None:
    """Tipo real da imagem pelo conteúdo (não pelo nome nem pelo que o navegador diz)."""
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


# Os primeiros bytes de cada tipo de foto que o navegador e o relatório mostram.
_PHOTO_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\xff\xd8", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def sniff_image(head: bytes) -> str | None:
    """Tipo (MIME) da foto pelo começo do arquivo (16 bytes bastam): JPEG, PNG, WebP ou GIF.
    Qualquer outra coisa (PDF, SVG, HTML, HEIC...) não é foto para a tela."""
    for prefix, mime in _PHOTO_SIGNATURES:
        if head.startswith(prefix):
            return mime
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


# Começos que não são XML de documento: página, imagem vetorial ou script (abririam no navegador).
_NOT_XML = (b"<!doctype html", b"<html", b"<svg", b"<script")


def sniff_document(head: bytes) -> str | None:
    """Tipo (MIME) de um documento pelo começo do arquivo (os primeiros 1024 bytes): a foto de
    sniff_image, PDF (a assinatura %PDF- em qualquer ponto do começo, como os leitores aceitam) ou
    XML (começa com "<" depois do BOM e dos espaços, sem ser HTML, SVG ou script). O resto: None."""
    image = sniff_image(head)
    if image is not None:
        return image
    if b"%PDF-" in head[:1024]:
        return "application/pdf"
    text = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    if text.startswith(b"<") and not text[:16].lower().startswith(_NOT_XML):
        return "application/xml"
    return None


class InvalidImage(ValueError):
    pass


def decode_image_data_url(data_url: str, max_bytes: int = 2 * 1024 * 1024) -> tuple[bytes, str]:
    """Imagem em data URL (foto ou assinatura desenhada) → (bytes, extensão real)."""
    import base64
    import binascii

    header, _, payload = data_url.partition(",")
    if not header.startswith("data:image/") or ";base64" not in header:
        raise InvalidImage("Imagem inválida: envie JPG, PNG ou WebP")
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise InvalidImage("Imagem inválida") from exc
    if len(raw) > max_bytes:
        raise InvalidImage(f"Imagem maior que {max_bytes // (1024 * 1024)} MB")
    ext = image_extension(raw)
    if ext is None:
        raise InvalidImage("Imagem inválida: envie JPG, PNG ou WebP")
    return raw, ext


def delete(storage_key: str) -> None:
    """Apaga o arquivo do disco (anexo excluído). Sem erro se já não existir.

    Roda depois do commit: uma falha do disco aqui não pode virar erro para quem excluiu (o
    registro já saiu); o arquivo que sobrar fica no log para limpar."""
    try:
        path = open_path(storage_key)
    except FileNotFoundError:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        log.warning("Arquivo excluído no sistema, mas não apagado do disco: %s", storage_key)
