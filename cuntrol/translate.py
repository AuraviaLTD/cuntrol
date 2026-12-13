"""German to English for the cockpit's English view (Luka reads English, Veit 12.12.2026).

A local OPUS-MT model (CTranslate2) translates: no text leaves this machine and nothing
is paid per call. The model runs in its own venv as a worker process speaking JSON lines,
so the cockpit's Python needs no extra packages. Every text is translated once: results
are kept on disk by the hash of the German text.

This file also runs alone as that worker (`<venv>/bin/python -I translate.py --worker MODEL`),
so it imports nothing outside the standard library at module level.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

HOME = Path.home() / '.local/share/cuntrol'
DEFAULT_MODEL = HOME / 'models/opus-mt-de-en'
DEFAULT_PYTHON = HOME / 'translate-venv/bin/python'
MAX_TEXTS = 200
MAX_TEXT = 4000
MAX_CACHE = 50000
SEGMENT = 400  # characters per model input; longer sentences are cut at commas or spaces
# Only text that looks German goes to the model; English, numbers, names and codes stay as they are.
GERMAN = re.compile(r'[äöüßÄÖÜ]|\b(?:der|die|das|dem|den|des|und|ist|sind|nicht|kein|keine|mit|für|auf|ein|eine|einen|'
                    r'zu|zum|zur|von|vom|bei|beim|noch|wird|werden|wurde|ich|du|dich|dir|sie|wir|oder|aus|nach|'
                    r'wartet|offen|bitte|jetzt|heute|gestern|morgen|seit|auch|schon|nur|alle|neue?|gesendet|'
                    r'erledigt|antwort|frage|aufgabe|braucht|prüfen|freigabe|stand|nächster?|schritt|'
                    r'dringend|egal|privat|projekte?|sekunden|minuten|stunden|tagen?|vor|mich|mir|uns|euch|ihr|ihm|ihn|sich|hat|haben|habe|hast|waren|kann|können|muss|soll|sollte|wenn|dann|aber|weil|dass|wie|hier|dort|sehr|mehr|nichts|etwas|ohne|durch|bis|zwischen|nein|gut|erste[rsn]?|zweite[rsn]?|satz|nachrichte?n?|rechnung|zahlung|termin|karte|senden|schicken|gibt|geht|fertig|fehlt|fehler|bestätigen|freigeben|antworten|ansehen|erledigen|archivieren|zugang|anmelden|geräte?|verbinden|einrichten|starten|entwurf|wieder|mal|bereits|wurden|hatte|gerade|immer|zurück|weiter|warum|welche[rsnm]?|diese[rsnm]?|unsere?|deine?[rsnm]?|meine?[rsnm]?|keine[rsnm]?)\b|\b\w{3,}(?:ungen|ung|keit|heit|schaft)\b', re.IGNORECASE)
SENTENCE = re.compile(r'(?<=[.!?:;])\s+')
# What the model must not touch (it rewrote veit@… to veit@s…): addresses, links, paths, code.
# They go in as placeholders "XA1", "XB2" …, which it keeps, and come back after.
KEEP = re.compile(r'`[^`]+`|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\b\w+://\S+|(?<![\w/])(?:~|\.{1,2})?/[\w.~@%+-]+(?:/[\w.~@%+-]*)+')


def _mask(text):
    kept = []

    def hold(match):
        kept.append(match.group(0))
        return f'X{chr(65 + (len(kept) - 1) % 26)}{len(kept)}'
    return KEEP.sub(hold, text), kept


def _unmask(text, kept):
    """The translation with the kept pieces back, or None when the model lost a placeholder."""
    for i, piece in enumerate(kept, 1):
        mark = f'X{chr(65 + (i - 1) % 26)}{i}'
        if text.count(mark) != 1:
            return None
        text = text.replace(mark, piece)
    return text


def german(text):
    return isinstance(text, str) and bool(GERMAN.search(text))


def _key(text):
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def _segments(text):
    """The text as (lead, segment, trail) pieces: lines, then sentences, each short enough for the model."""
    out = []
    for line in text.split('\n'):
        pieces = SENTENCE.split(line) if len(line) > SEGMENT else [line]
        for i, piece in enumerate(pieces):
            while len(piece) > SEGMENT:
                cut = max(piece.rfind(', ', 0, SEGMENT), piece.rfind(' ', 0, SEGMENT))
                cut = cut + 1 if cut > SEGMENT // 2 else SEGMENT
                out.append((piece[:cut], ' '))
                piece = piece[cut:].lstrip()
            out.append((piece, ' ' if i < len(pieces) - 1 else '\n'))
    if out:
        out[-1] = (out[-1][0], '')
    return out


class Translator:
    """Thread-safe front of one worker process, with a disk cache. `translate` never raises
    for a model problem: what it cannot translate comes back unchanged."""

    def __init__(self, cache_path, model=DEFAULT_MODEL, python=DEFAULT_PYTHON):
        self.cache_path = Path(cache_path)
        self.model, self.python = Path(model), Path(python)
        self.lock = threading.Lock()
        self.proc = None
        self.dirty = 0
        try:
            cache = json.loads(self.cache_path.read_text())
            self.cache = cache if isinstance(cache, dict) else {}
        except (OSError, ValueError):
            self.cache = {}

    def available(self):
        return not self.missing()

    def missing(self):
        """What is not set up yet (empty when the model can run); tools/install-translate.sh sets it up."""
        need = [self.model / name for name in ('model.bin', 'source.spm', 'target.spm')] + [self.python]
        return [str(path) for path in need if not path.is_file()]

    def translate(self, texts):
        if not isinstance(texts, list) or len(texts) > MAX_TEXTS or not all(isinstance(t, str) for t in texts):
            raise ValueError(f'Erwartet bis zu {MAX_TEXTS} Texte.')
        out = list(texts)
        todo = {}
        for i, text in enumerate(texts):
            if len(text) > MAX_TEXT or not german(text):
                continue
            hit = self.cache.get(_key(text))
            if hit is not None:
                out[i] = hit
            else:
                todo.setdefault(text, []).append(i)
        if todo and self.available():
            with self.lock:
                done = self._translate(list(todo))
                for text, english in done.items():
                    self.cache[_key(text)] = english
                    for i in todo[text]:
                        out[i] = english
                self._save(len(done))
        return out

    def _translate(self, texts):
        """{German text: English} for what the model could do; the rest is left out."""
        plan, inputs = [], []
        for text in texts:
            parts = []
            for segment, glue in _segments(text):
                core = segment.strip()
                masked, kept = _mask(core)
                if any(ch.isalpha() for ch in KEEP.sub('', core)):  # German as a whole; the model keeps English as it is
                    parts.append((segment, core, len(inputs), glue, kept))
                    inputs.append(masked)
                else:
                    parts.append((segment, None, None, glue, []))
            plan.append((text, parts))
        if not inputs:
            return {}
        try:
            english = self._ask(inputs)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f'translate: Modell nicht verfügbar ({exc})', file=sys.stderr, flush=True)
            self._stop()
            return {}
        done = {}
        for text, parts in plan:
            built = ''
            for segment, core, index, glue, kept in parts:
                back = _unmask(english[index], kept) if core is not None else None
                built += (segment.replace(core, back, 1) if back is not None else segment) + glue
            done[text] = built
        return done

    def _ask(self, inputs):
        for attempt in (1, 2):
            if not self.proc or self.proc.poll() is not None:
                self.proc = subprocess.Popen([str(self.python), '-I', str(Path(__file__).resolve()), '--worker', str(self.model)],
                                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
            try:
                self.proc.stdin.write(json.dumps({'texts': inputs}) + '\n')
                self.proc.stdin.flush()
                line = self.proc.stdout.readline()
                result = json.loads(line).get('out') if line else None
                if isinstance(result, list) and len(result) == len(inputs) and all(isinstance(r, str) for r in result):
                    return result
                raise ValueError('ungültige Antwort des Übersetzers')
            except (OSError, ValueError):
                self._stop()
                if attempt == 2:
                    raise
        raise ValueError('unerreichbar')

    def _stop(self):
        if self.proc:
            try:
                self.proc.kill()
            except OSError:
                pass
            self.proc = None

    def _save(self, added):
        self.dirty += added
        if not self.dirty:
            return
        if len(self.cache) > MAX_CACHE:
            for key in list(self.cache)[:len(self.cache) - MAX_CACHE]:
                del self.cache[key]
        tmp = self.cache_path.with_suffix('.tmp')
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w') as f:
                json.dump(self.cache, f, ensure_ascii=False)
            os.replace(tmp, self.cache_path)
            self.dirty = 0
        except OSError as exc:
            print(f'translate: Cache nicht gespeichert ({exc})', file=sys.stderr, flush=True)


def worker(model):
    """JSON lines in ({"texts": [...]}), JSON lines out ({"out": [...]}), until stdin closes."""
    import ctranslate2
    import sentencepiece
    translator = ctranslate2.Translator(model, device='cpu', compute_type='int8', intra_threads=4)
    source = sentencepiece.SentencePieceProcessor(model_file=os.path.join(model, 'source.spm'))
    target = sentencepiece.SentencePieceProcessor(model_file=os.path.join(model, 'target.spm'))
    for line in sys.stdin:
        texts = json.loads(line)['texts']
        out = []
        for start in range(0, len(texts), 32):
            batch = [source.encode(t, out_type=str) + ['</s>'] for t in texts[start:start + 32]]  # Marian needs </s>
            results = translator.translate_batch(batch, beam_size=4, max_decoding_length=512, repetition_penalty=1.1)
            out += [target.decode(r.hypotheses[0]) for r in results]
        sys.stdout.write(json.dumps({'out': out}) + '\n')
        sys.stdout.flush()


def check(model=DEFAULT_MODEL, python=DEFAULT_PYTHON):
    """`python -m cuntrol.translate --check [MODEL [PYTHON]]`: is the English view able to translate here?"""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        t = Translator(Path(tmp) / 'cache.json', model, python)
        if t.missing():
            print('Übersetzung nicht eingerichtet, es fehlt:\n  ' + '\n  '.join(t.missing()))
            print('Einrichten: tools/install-translate.sh')
            return 1
        sample = 'Die Rechnung wartet seit gestern auf deine Freigabe.'
        [out] = t.translate([sample])
        t._stop()
        print(f'{sample}\n-> {out}')
        if out == sample:
            print('Das Modell hat nichts übersetzt; Fehler oben (ctranslate2/sentencepiece im venv?).')
            return 1
        print('Übersetzung funktioniert.')
        return 0


if __name__ == '__main__' and sys.argv[1:2] == ['--worker']:
    worker(sys.argv[2])
elif __name__ == '__main__' and sys.argv[1:2] == ['--check']:
    sys.exit(check(*sys.argv[2:4]))
