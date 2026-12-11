"""How a card's text reads on the phone and in the cockpit (display only).

Records keep what their writer said. The snapshot shows a cleaned copy:

* a headline that is a whole sentence (the question, when there is one) instead of
  the first 200 characters cut with "…", and the full text below it;
* no machine residue: UUIDs, commit hashes, chat and tool ids, ISO timestamps,
  shell commands and "Rückweg: <commit>" lines;
* no stale pointers to Paperclip, which no longer takes the owner's work (Dec 2026)
  and whose UI only opens its setup screen; a task without a project shows as "Agenten".

Ids, revisions, choices and stored answers are never touched: answers resolve
against the record, not against this text.
"""
import re

HEADLINE_MAX = 140

UUID = re.compile(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', re.I)
# A git hash: 7-40 hex characters with at least one digit and one letter a-f, standing alone.
HASH = re.compile(r'(?<![\w#/.-])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}(?![\w/-])')
CHAT_ID = re.compile(r'\b(?:local|toolu|msg|chatcmpl)_[0-9A-Za-z_-]{6,}\b')
ISO_TIME = re.compile(r'\b(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)(?::\d\d(?:\.\d+)?)?Z?\b')
# Whole sentences that only matter to whoever runs the system.
NOISE_SENTENCE = re.compile(
    r'^\s*(?:Rückweg|Rollback|Way back|Rücksprung)\b'
    r'|^\s*(?:Paperclip )?(?:issue|interaction/decision|sourceKind)='
    r'|\b(?:echo|systemctl|kubectl|journalctl|git|curl|sudo|cat|rm)\s+[^\s]+.*[/<>|]'
    , re.I)
SENTENCE_END = re.compile(r'[.!?…]\s+(?=[A-ZÄÖÜ(„"\'])')
# A period after these does not end a sentence: "inkl. Musik", "ca. 1 h", "z. B. so", "8.12. 18:50".
ABBREVIATION = re.compile(r'(?:\b(?:inkl|ca|bzw|usw|vgl|ggf|evtl|z|B|u|a|d|h|Nr|Dr|Hr|Fr|Mo|Di|Mi|Do|Sa|So|St|Str|Abs|Art|max|min|vs|etc|e\.g|i\.e)|(?:^|[\s.])\d{1,2})\.$')

# Paperclip is no longer where the owner's work happens: old hints name it as the place to act.
PAPERCLIP_HINTS = (
    (re.compile(r'Nichts zu tun: Sellbird antwortet selbst \(mit Reviewer\), der Deal steht in Paperclip\.', re.I),
     'Nichts zu tun: Sellbird antwortet selbst (mit Reviewer).'),
    (re.compile(r'Entscheidung in Paperclip öffnen und dort beantworten\.?', re.I), 'Hier entscheiden.'),
    (re.compile(r'Option wählen oder Angaben eintragen und direkt an Paperclip senden\.?', re.I),
     'Option wählen oder Antwort schreiben.'),
    (re.compile(r'Oder einfach auf der Aufgabe kommentieren – ein Kommentar beantwortet diese Karte\.?', re.I), ''),
    # The reader (~/.local/share/cuntrol-paperclip) still writes these; the Paperclip UI only opens its setup screen.
    (re.compile(r'Aufgabe und aktuellen Stand in Paperclip öffnen\.?', re.I), ''),
    (re.compile(r'Entscheidung in Paperclip öffnen und dort eine Option wählen\.?', re.I), 'Hier eine Option wählen.'),
    (re.compile(r'ein Text dazu geht als Angabe an Paperclip\.', re.I), 'ein Text dazu geht als Angabe mit.'),
    (re.compile(r'^Deine Entscheidung (?:im nativen Paperclip-Dialog|in Paperclip)\.?$', re.I), 'Deine Entscheidung.'),
    (re.compile(r'^Paperclip-Aufgabenstand$'), 'Aufgabenstand'),
    (re.compile(r'^Paperclip$'), 'Agent'),
    (re.compile(r'\bPaperclip-Aufgabe (?=[A-Z]+-\d+)'), 'Aufgabe '),
    (re.compile(r'Nächste automatische Prüfung laut Paperclip:'), 'Nächste automatische Prüfung:'),
    (re.compile(r"\bPaperclips Prüftermin\b"), 'Der Prüftermin'),
    (re.compile(r'\bPaperclip meldet\b'), 'Der Agent meldet'),
)


def split_sentences(text):
    """Sentences and line breaks of a text, without splitting after an abbreviation."""
    out = []
    for line in re.split(r'\n+', text or ''):
        start = 0
        for match in SENTENCE_END.finditer(line):
            head = line[start:match.start() + 1]
            if ABBREVIATION.search(head):
                continue
            out.append(head.strip())
            start = match.end()
        out.append(line[start:].strip())
    return [s for s in out if s]


def _time(match):
    year, month, day, hour, minute = match.groups()
    return f'{int(day)}.{int(month)}.{year} {hour}:{minute}'


def clean(text):
    """The text without machine residue. Keeps order numbers, cases, amounts and dates."""
    if not isinstance(text, str) or not text:
        return text
    out = text
    for pattern, repl in PAPERCLIP_HINTS:
        out = pattern.sub(repl, out)
    out = ISO_TIME.sub(_time, out)
    kept = []
    for part in re.split(r'(\n+)', out):
        if part.startswith('\n'):
            kept.append(part)
            continue
        kept.append(' '.join(s for s in split_sentences(part) if not NOISE_SENTENCE.search(s)))
    out = ''.join(kept)
    out = UUID.sub('', out)
    out = CHAT_ID.sub('', out)
    out = re.sub(r'\b(?:chat|thread|session)=\s*(?=[;,]|$)', '', out)
    out = HASH.sub('', out)
    # What the removals leave behind: "()", "( )", "main ." , doubled separators.
    out = re.sub(r'\(\s*[,;:/]?\s*\)', '', out)
    out = re.sub(r'\b(?:main|staging|commit|Stand|Branch)\s+(?=[.,;)])', '', out)
    out = re.sub(r'[ \t]+([.,;:)])', r'\1', out)
    out = re.sub(r'[,;]\s*\)', ')', out)
    out = re.sub(r'/{2,}', '/', out)
    out = re.sub(r'([(])\s+', r'\1', out)
    out = re.sub(r'[ \t]{2,}', ' ', out)
    out = re.sub(r'(?:;\s*){2,}', '; ', out)
    out = re.sub(r'\n{3,}', '\n\n', out)
    return out.strip(' \t;,')


def sentences(text):
    return split_sentences(text)


def _short(text, limit=HEADLINE_MAX):
    if len(text) <= limit:
        return text
    cut = text[:limit - 1].rsplit(' ', 1)[0].rstrip(' ,;:-–(')
    return (cut or text[:limit - 1]) + '…'


def headline(full):
    """A headline from the card's full text: the question sentence when there is a short one,
    else the first sentence, else the first clause, never more than HEADLINE_MAX."""
    parts = [re.sub(r'^(?:Frage|Fragen|Question|Questions)\s*:\s*', '', s) for s in sentences(full)]
    if not parts:
        return full
    first = parts[0]
    questions = [s for s in parts if s.endswith('?') and len(s) <= HEADLINE_MAX]
    if questions:
        question = questions[0]
        # "Ok so?" or "Welches Modell war es?" alone say nothing: lead with the first sentence.
        if len(question) < 30 and question != first and len(first) + len(question) < HEADLINE_MAX:
            return f'{first} {question}'
        if len(question) >= 30 or question == first:
            return question
    if len(first) <= HEADLINE_MAX:
        return first
    clause = re.split(r'(?<=[:;])\s+', first)[0].rstrip(':;')
    return clause if 20 <= len(clause) <= HEADLINE_MAX else _short(first)


def _cut_title(title, outcome):
    """True when the title is only the start of the outcome, cut by the writer."""
    t = ' '.join((title or '').rstrip('…').split())
    return bool(t) and (title or '').endswith('…') and ' '.join((outcome or '').split()).startswith(t)


def _flattened_title(title, outcome):
    """True when the title is the outcome's several lines put on one (`cuntrol notify -p $'A\\n\\nB'`):
    shown as it is, the title would hide the text's line breaks."""
    return '\n' in outcome.strip() and bool(title.strip()) and ' '.join(title.split()) == ' '.join(outcome.split())


def present(card):
    """Clean a snapshot card in place for display."""
    title, outcome = card.get('title') or '', card.get('outcome') or ''
    if (_cut_title(title, outcome) or (len(title) > HEADLINE_MAX and title == outcome)
            or _flattened_title(title, outcome)):
        full = clean(outcome)
        card['title'] = headline(full)
        card['outcome'] = full
    else:
        card['title'] = clean(title)
        card['outcome'] = clean(outcome)
    for field in ('next', 'waiting_on'):
        if isinstance(card.get(field), str):
            card[field] = clean(card[field])
    if isinstance(card.get('evidence'), str):
        card['evidence'] = clean(card['evidence'])
    if card.get('project') == 'Paperclip' and str(card.get('id', '')).startswith('paperclip-'):
        card['project'] = 'Agenten'  # the reader's fallback when a task has no project
    return card


NOTIFY_CHAT = re.compile(r'\bchat=(local_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b')


def notify_chat(card):
    """The Claude Desktop chat a `cuntrol notify` card came from (its evidence), or None."""
    if not str(card.get('id', '')).startswith('notify-'):
        return None
    match = NOTIFY_CHAT.search(str(card.get('evidence') or ''))
    return match.group(1) if match else None
