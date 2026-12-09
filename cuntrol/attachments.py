"""Bounded result data and source-confined, authenticated raster attachments."""
import hashlib
import math
import os
import stat
import struct
import zlib
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit


MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_VIDEO_BYTES = 64 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024
# Files a card offers to open (PDFs, other pictures, sound, office files). No HTML or SVG:
# they would run in Cuntrol's origin.
FILE_TYPES = {
    '.pdf': 'application/pdf', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
    '.webp': 'image/webp', '.gif': 'image/gif', '.heic': 'image/heic',
    '.mp4': 'video/mp4', '.mov': 'video/quicktime', '.webm': 'video/webm',
    '.mp3': 'audio/mpeg', '.m4a': 'audio/mp4', '.wav': 'audio/wav', '.ogg': 'audio/ogg',
    '.txt': 'text/plain; charset=utf-8', '.md': 'text/plain; charset=utf-8', '.csv': 'text/csv; charset=utf-8',
    '.zip': 'application/zip',
    '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    '.pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
}


def text(value, limit, required=False):
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError('Ein Ergebnisanhang enthält ungültigen oder zu langen Text.')
    return value


def scalar(value, limit=500):
    if value is None:
        return ''
    if not isinstance(value, (str, int, float, bool)) or isinstance(value, float) and not math.isfinite(value):
        raise ValueError('Ein Ergebnisanhang enthält keinen einfachen Wert.')
    return text(str(value), limit)


def source_links(raw):
    if not isinstance(raw, list) or len(raw) > 8:
        raise ValueError('Ein Ergebnisanhang darf höchstens acht Quellen verlinken.')
    links = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError('Ein Quellenlink ist ungültig.')
        label, url = text(item.get('label'), 120, required=True), text(item.get('url'), 2000, required=True)
        parts = urlsplit(url)
        if (parts.scheme not in ('https', 'http') or not parts.hostname or parts.username is not None
                or parts.password is not None or any(ord(c) <= 32 or ord(c) == 127 for c in url)
                or '\\' in url or parts.port is not None and not 0 < parts.port < 65536):
            raise ValueError('Quellenlinks benötigen eine HTTP-Adresse ohne Zugangsdaten.')
        links.append({'label': label, 'url': url})
    return links


def local_image_path(value):
    if not isinstance(value, str) or not value or len(value) > 300 or '\\' in value or '\x00' in value:
        raise ValueError('Ein Bildanhang hat keinen gültigen lokalen Pfad.')
    parts = value.split('/')
    if len(parts) < 2 or parts[0] != 'assets' or any(p in ('', '.', '..') for p in parts):
        raise ValueError('Bildanhänge müssen im assets-Verzeichnis ihrer Quelle liegen.')
    if PurePosixPath(value).suffix.lower() not in ('.png', '.jpg', '.jpeg'):
        raise ValueError('Bildanhänge unterstützen nur PNG und JPEG.')
    return value


def local_video_path(value):
    if not isinstance(value, str) or not value or len(value) > 300 or '\\' in value or '\x00' in value:
        raise ValueError('Ein Videoanhang hat keinen gültigen lokalen Pfad.')
    parts = value.split('/')
    if len(parts) < 2 or parts[0] != 'assets' or any(part in ('', '.', '..') for part in parts):
        raise ValueError('Videoanhänge müssen im assets-Verzeichnis ihrer Quelle liegen.')
    if PurePosixPath(value).suffix.lower() != '.mp4':
        raise ValueError('Videoanhänge unterstützen nur MP4.')
    return value


def local_file_path(value):
    if not isinstance(value, str) or not value or len(value) > 300 or '\\' in value or '\x00' in value:
        raise ValueError('Ein Dateianhang hat keinen gültigen lokalen Pfad.')
    parts = value.split('/')
    if len(parts) < 2 or parts[0] != 'assets' or any(part in ('', '.', '..') for part in parts):
        raise ValueError('Dateianhänge müssen im assets-Verzeichnis ihrer Quelle liegen.')
    if PurePosixPath(value).suffix.lower() not in FILE_TYPES:
        raise ValueError('Dieser Dateityp kann nicht angehängt werden.')
    return value


def open_local_file(root, relative):
    """Open a source-confined file without following links or accepting hard links."""
    parts = local_file_path(relative).split('/')
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    directory = os.open('/', directory_flags)
    try:
        for part in (*Path(root).parts[1:], *parts[:-1]):
            child = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
    finally:
        os.close(directory)
    file = os.fdopen(descriptor, 'rb')
    info = os.fstat(file.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= MAX_FILE_BYTES:
        file.close()
        raise ValueError('Ein Dateianhang ist keine einzelne, ausreichend kleine Datei.')
    return file, info


def file_fingerprint(info):
    return {'device': info.st_dev, 'inode': info.st_ino, 'size': info.st_size, 'mtime_ns': info.st_mtime_ns}


def read_image(root, relative):
    """Open every component without following links, then read only a bounded regular file."""
    parts = local_image_path(relative).split('/')
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    directory = os.open('/', directory_flags)
    try:
        for part in (*Path(root).parts[1:], *parts[:-1]):
            child = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
        with os.fdopen(descriptor, 'rb') as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= MAX_IMAGE_BYTES:
                raise ValueError('Ein Bildanhang ist keine einzelne, ausreichend kleine Bilddatei.')
            data = file.read(MAX_IMAGE_BYTES + 1)
            if len(data) > MAX_IMAGE_BYTES:
                raise ValueError('Ein Bildanhang ist zu groß.')
    finally:
        os.close(directory)
    mime, width, height = image_info(data, PurePosixPath(relative).suffix.lower())
    return data, mime, width, height


def open_local_video(root, relative):
    """Open a source-confined MP4 without following links or accepting hard links."""
    parts = local_video_path(relative).split('/')
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    directory = os.open('/', directory_flags)
    try:
        for part in (*Path(root).parts[1:], *parts[:-1]):
            child = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
    finally:
        os.close(directory)
    file = os.fdopen(descriptor, 'rb')
    info = os.fstat(file.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= MAX_VIDEO_BYTES:
        file.close()
        raise ValueError('Ein Videoanhang ist keine einzelne, ausreichend kleine Videodatei.')
    return file, info


def mp4_info(file, size):
    """Accept a bounded, ordinary MP4 container without decoding video frames."""
    position, first, boxes = 0, True, set()
    while position < size:
        file.seek(position)
        header = file.read(8)
        if len(header) != 8:
            raise ValueError('Ein Videoanhang enthält einen unvollständigen MP4-Block.')
        length, kind = int.from_bytes(header[:4], 'big'), header[4:]
        header_size = 8
        if length == 1:
            extended = file.read(8)
            if len(extended) != 8:
                raise ValueError('Ein Videoanhang enthält einen unvollständigen MP4-Block.')
            length, header_size = int.from_bytes(extended, 'big'), 16
        if length == 0 or length < header_size or position + length > size:
            raise ValueError('Ein Videoanhang enthält einen ungültigen MP4-Block.')
        if any(byte < 32 or byte > 126 for byte in kind):
            raise ValueError('Ein Videoanhang enthält einen ungültigen MP4-Block.')
        if first and kind != b'ftyp':
            raise ValueError('Ein Videoanhang benötigt einen MP4-Kopf.')
        first = False
        boxes.add(kind)
        position += length
    if position != size or not {b'ftyp', b'moov', b'mdat'} <= boxes:
        raise ValueError('Ein Videoanhang enthält keinen vollständigen MP4-Container.')


def read_video(root, relative):
    file, info = open_local_video(root, relative)
    try:
        mp4_info(file, info.st_size)
        return {'device': info.st_dev, 'inode': info.st_ino, 'size': info.st_size, 'mtime_ns': info.st_mtime_ns}
    finally:
        file.close()


def image_info(data, suffix):
    if suffix == '.png':
        return png_info(data)
    if suffix in ('.jpg', '.jpeg'):
        return jpeg_info(data)
    raise ValueError('Ein Bildanhang enthält kein unterstütztes Rasterbild.')


def dimensions(width, height):
    if not 0 < width <= 8192 or not 0 < height <= 8192 or width * height > 16_000_000:
        raise ValueError('Ein Bildanhang hat ungültige oder zu große Abmessungen.')


def png_info(data):
    if len(data) < 45 or data[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('Ein PNG-Anhang ist ungültig.')
    position, header, palette, image_data, ended = 8, None, False, [], False
    while position + 12 <= len(data):
        length = int.from_bytes(data[position:position + 4], 'big')
        kind, end = data[position + 4:position + 8], position + 12 + length
        if end > len(data) or zlib.crc32(data[position + 4:end - 4]) != int.from_bytes(data[end - 4:end], 'big'):
            raise ValueError('Ein PNG-Anhang enthält einen beschädigten Datenblock.')
        payload = data[position + 8:end - 4]
        if header is None:
            if kind != b'IHDR' or length != 13:
                raise ValueError('Ein PNG-Anhang hat keinen gültigen Kopf.')
            header = struct.unpack('>IIBBBBB', payload)
            dimensions(*header[:2])
        elif kind == b'IHDR':
            raise ValueError('Ein PNG-Anhang enthält mehrere Köpfe.')
        elif kind == b'PLTE':
            if image_data or palette or not 0 < length <= 768 or length % 3:
                raise ValueError('Ein PNG-Anhang hat keine gültige Farbpalette.')
            palette = True
        elif kind == b'IDAT':
            image_data.append(payload)
        elif kind == b'IEND':
            if length or end != len(data):
                raise ValueError('Ein PNG-Anhang hat kein gültiges Ende.')
            ended = True
            break
        elif kind[0] & 32 == 0:
            raise ValueError('Ein PNG-Anhang verwendet einen unbekannten Bildblock.')
        position = end
    if not header or not ended or not image_data:
        raise ValueError('Ein PNG-Anhang enthält keine vollständigen Bilddaten.')
    width, height, depth, color, compression, filtering, interlace = header
    depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
    if depth not in depths.get(color, ()) or compression or filtering or interlace not in (0, 1) or color == 3 and not palette:
        raise ValueError('Ein PNG-Anhang verwendet kein unterstütztes Pixelformat.')
    bits = depth * {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    passes = ((0, 0, 1, 1),) if not interlace else ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
    row_sizes = []
    for x, y, dx, dy in passes:
        columns, rows = max(0, (width - x + dx - 1) // dx), max(0, (height - y + dy - 1) // dy)
        if columns:
            row_sizes.extend([1 + (columns * bits + 7) // 8] * rows)
    expected, total, row, within_row = sum(row_sizes), 0, 0, 0
    decoder, compressed = zlib.decompressobj(), b''.join(image_data)
    try:
        while True:
            chunk = decoder.decompress(compressed, 65536)
            compressed = decoder.unconsumed_tail
            if not chunk:
                break
            total += len(chunk)
            if total > expected:
                raise ValueError('Ein PNG-Anhang enthält zu viele Pixeldaten.')
            position = 0
            while position < len(chunk):
                if within_row == 0 and chunk[position] > 4:
                    raise ValueError('Ein PNG-Anhang enthält einen ungültigen Zeilenfilter.')
                consumed = min(len(chunk) - position, row_sizes[row] - within_row)
                position += consumed
                within_row += consumed
                if within_row == row_sizes[row]:
                    row += 1
                    within_row = 0
    except zlib.error as exc:
        raise ValueError('Ein PNG-Anhang enthält beschädigte Pixeldaten.') from exc
    if total != expected or not decoder.eof or decoder.unused_data:
        raise ValueError('Ein PNG-Anhang enthält keine vollständigen Pixeldaten.')
    return 'image/png', width, height


def jpeg_info(data):
    if not data.startswith(b'\xff\xd8') or not data.endswith(b'\xff\xd9'):
        raise ValueError('Ein JPEG-Anhang ist ungültig.')
    position, width, height, scans = 2, 0, 0, 0
    while position + 2 <= len(data):
        if data[position] != 0xff:
            break
        while position < len(data) and data[position] == 0xff:
            position += 1
        if position >= len(data):
            break
        marker = data[position]
        position += 1
        if marker == 0xd9:
            if not scans or position != len(data):
                break
            dimensions(width, height)
            return 'image/jpeg', width, height
        if position + 2 > len(data):
            break
        length = int.from_bytes(data[position:position + 2], 'big')
        if length < 2 or position + length > len(data):
            break
        if marker in (0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf):
            if length < 8 or length != 8 + 3 * data[position + 7]:
                break
            height, width = struct.unpack('>HH', data[position + 3:position + 7])
            dimensions(width, height)
        if marker != 0xda:
            position += length
            continue
        if not width or length < 6 or length != 6 + 2 * data[position + 2]:
            break
        position += length
        start = position
        while position + 1 < len(data):
            if data[position] != 0xff:
                position += 1
            elif data[position + 1] == 0x00 or 0xd0 <= data[position + 1] <= 0xd7:
                position += 2
            else:
                break
        if position == start:
            break
        scans += 1
    raise ValueError('Ein JPEG-Anhang enthält keine vollständigen Bilddaten.')


def normalize_attachments(raw, source_path, card_id, visibility, registry):
    if not isinstance(raw, list) or len(raw) > 8:
        raise ValueError('Eine Karte darf höchstens acht Ergebnisanhänge enthalten.')
    normalized = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict) or item.get('type') not in ('table', 'metrics', 'image', 'video', 'file'):
            raise ValueError('Ein Ergebnisanhang hat einen unbekannten Typ.')
        kind = item['type']
        attachment = {'type': kind, 'title': text(item.get('title', ''), 120)}
        if 'caption' in item:
            attachment['caption'] = text(item['caption'], 1000)
        if 'sources' in item:
            attachment['sources'] = source_links(item['sources'])
        if kind == 'table':
            columns, rows = item.get('columns'), item.get('rows')
            if not isinstance(columns, list) or not 1 <= len(columns) <= 10 or not isinstance(rows, list) or not 1 <= len(rows) <= 50:
                raise ValueError('Eine Ergebnistabelle darf 1–10 Spalten und 1–50 Zeilen enthalten.')
            attachment['columns'] = [text(column, 80, required=True) for column in columns]
            if any(not isinstance(row, list) or len(row) != len(columns) for row in rows):
                raise ValueError('Die Zeilen einer Ergebnistabelle passen nicht zu ihren Spalten.')
            attachment['rows'] = [[scalar(value) for value in row] for row in rows]
        elif kind == 'metrics':
            items = item.get('items')
            if not isinstance(items, list) or not 1 <= len(items) <= 12:
                raise ValueError('Ein Kennzahlenanhang darf 1–12 Werte enthalten.')
            attachment['items'] = []
            for metric in items:
                if not isinstance(metric, dict) or 'value' not in metric:
                    raise ValueError('Ein Kennzahlenanhang enthält keinen gültigen Wert.')
                result = {'label': text(metric.get('label'), 80, required=True), 'value': scalar(metric['value'], 120)}
                if 'detail' in metric:
                    result['detail'] = text(metric['detail'], 300)
                attachment['items'].append(result)
        elif kind == 'image':
            relative = local_image_path(item.get('path'))
            root = os.path.abspath(source_path)
            data, mime, width, height = read_image(root, relative)
            digest = hashlib.sha256(data).hexdigest()
            identity = '\0'.join((root, str(card_id), visibility, str(index), relative, digest))
            key = hashlib.sha256(identity.encode()).hexdigest()
            attachment.update(alt=text(item.get('alt', ''), 300, required=True), width=width, height=height,
                              url=f'/api/attachments/{key}?scope={visibility}')
            if registry is not None:
                registry[key] = dict(type='image', root=root, path=relative, digest=digest, mime=mime, card_id=card_id, visibility=visibility)
        elif kind == 'file':
            relative = local_file_path(item.get('path'))
            root = os.path.abspath(source_path)
            file, info = open_local_file(root, relative)
            file.close()
            fingerprint = file_fingerprint(info)
            identity = '\0'.join((root, str(card_id), visibility, str(index), relative,
                                  *(str(fingerprint[k]) for k in ('device', 'inode', 'size', 'mtime_ns'))))
            key = hashlib.sha256(identity.encode()).hexdigest()
            name = text(item.get('name') or PurePosixPath(relative).name, 160, required=True)
            mime = FILE_TYPES[PurePosixPath(relative).suffix.lower()]
            attachment.update(name=name, size=info.st_size, mime=mime.split(';')[0],
                              url=f'/api/attachments/{key}?scope={visibility}')
            if registry is not None:
                registry[key] = dict(type='file', root=root, path=relative, mime=mime, name=name,
                                     fingerprint=fingerprint, card_id=card_id, visibility=visibility)
        else:
            relative = local_video_path(item.get('path'))
            root = os.path.abspath(source_path)
            fingerprint = read_video(root, relative)
            identity = '\0'.join((root, str(card_id), visibility, str(index), relative,
                                  str(fingerprint['device']), str(fingerprint['inode']),
                                  str(fingerprint['size']), str(fingerprint['mtime_ns'])))
            key = hashlib.sha256(identity.encode()).hexdigest()
            attachment.update(alt=text(item.get('alt', ''), 300, required=True),
                              url=f'/api/attachments/{key}?scope={visibility}')
            if registry is not None:
                registry[key] = dict(type='video', root=root, path=relative, mime='video/mp4',
                                     fingerprint=fingerprint, card_id=card_id, visibility=visibility)
        normalized.append(attachment)
    return normalized


def attachment_bytes(asset):
    if asset.get('type') == 'file':
        file, info = open_local_file(asset['root'], asset['path'])
        try:
            if file_fingerprint(info) != asset['fingerprint']:
                raise ValueError('Der Dateianhang hat sich geändert. Bitte den aktuellen Kartenstand laden.')
            data = file.read(MAX_FILE_BYTES + 1)
            if len(data) != info.st_size:
                raise ValueError('Der Dateianhang konnte nicht vollständig gelesen werden.')
            return data, asset['mime']
        finally:
            file.close()
    if asset.get('type') == 'video':
        file, info = open_local_video(asset['root'], asset['path'])
        try:
            fingerprint = {'device': info.st_dev, 'inode': info.st_ino, 'size': info.st_size, 'mtime_ns': info.st_mtime_ns}
            if fingerprint != asset['fingerprint']:
                raise ValueError('Der Videoanhang hat sich geändert. Bitte den aktuellen Kartenstand laden.')
            mp4_info(file, info.st_size)
            file.seek(0)
            data = file.read(MAX_VIDEO_BYTES + 1)
            if len(data) != info.st_size:
                raise ValueError('Der Videoanhang konnte nicht vollständig gelesen werden.')
            return data, asset['mime']
        finally:
            file.close()
    data, mime, _, _ = read_image(asset['root'], asset['path'])
    if hashlib.sha256(data).hexdigest() != asset['digest'] or mime != asset['mime']:
        raise ValueError('Der Bildanhang hat sich geändert. Bitte den aktuellen Kartenstand laden.')
    return data, mime
