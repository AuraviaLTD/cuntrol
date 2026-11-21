"""Small, safe Telegram bold renderer for visible Codex text."""
import re

BOLD = re.compile(r'(\*\*|__)(.+?)\1', re.DOTALL)
MEMORY = re.compile(r'<oai-mem-citation>[\s\S]*?(?:</oai-mem-citation>|$)')
IMAGE = re.compile(r'!\[([^\]\n]*)\]\((/?[^)\n]+)\)')
LOCAL_LINK = re.compile(r'\[([^\]\n]+)\]\((?:</[^>]+>|/[^)\n]+)\)')


def image_references(raw):
    return [(match.group(2).strip('<>'), match.group(1)) for match in IMAGE.finditer(MEMORY.sub('', str(raw)))
            if match.group(2).startswith(('/', '</'))]


def clean_text(raw):
    raw = MEMORY.sub('', str(raw))
    raw = IMAGE.sub(lambda match: match.group(1) if match.group(2).startswith(('/', '</'))
                    else match.group(1) + ' ' + match.group(2), raw)
    return LOCAL_LINK.sub(lambda match: match.group(1) + ' (file in Codex)', raw).strip()


def _utf16(value):
    return len(value.encode('utf-16-le')) // 2


def formatted_chunks(raw, *, final=False, size=3200):
    """Return plain text plus Telegram UTF-16 bold entities, bounded by size."""
    raw = clean_text(raw)
    output, spans, pos, length = [], [], 0, 0
    for match in BOLD.finditer(raw):
        prefix = raw[pos:match.start()]
        output.append(prefix)
        length += len(prefix)
        start = length
        output.append(match.group(2))
        length += len(match.group(2))
        spans.append((start, length))
        pos = match.end()
    output.append(raw[pos:])
    plain = ''.join(output)
    if final:
        spans = [(0, len(plain))] if plain else []
    result = []
    for start in range(0, len(plain), size):
        end = min(len(plain), start + size)
        part = plain[start:end]
        entities = []
        for a, b in spans:
            a, b = max(a, start), min(b, end)
            if a < b:
                entities.append({'type': 'bold', 'offset': _utf16(plain[start:a]),
                                 'length': _utf16(plain[a:b])})
        result.append((part, entities))
    return result
