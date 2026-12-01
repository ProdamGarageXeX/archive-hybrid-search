"""Подготовка архивных документов. Зависимости — стандартная библиотека."""
import hashlib
import re
import unicodedata
from pathlib import Path
from xml.parsers import expat
from zipfile import BadZipFile, ZipFile


_LETTERS = str.maketrans("ѢѣІіѲѳѴѵ", "ЕеИиФфИи")
_END_ER = re.compile(r"(?<=[а-яё])[ъ]\b", re.I)
_OLD = {
    "понеже": "поскольку", "токмо": "только", "генваря": "января",
    "генварь": "январь", "чрез": "через", "ежели": "если",
    "сию": "эту", "оных": "этих", "сего": "этого",
}
_LEXEMES = re.compile(r"\b(?:" + "|".join(_OLD) + r")\b", re.I)


def normalize(text):
    """Поисковая копия. Авторские формы сохраняются в оригинальных чанках."""
    text = unicodedata.normalize("NFC", text).translate(_LETTERS)
    text = _END_ER.sub("", text)
    def replace(match):
        word = match[0]
        modern = _OLD[word.lower()]
        return modern.capitalize() if word[0].isupper() else modern
    return " ".join(_LEXEMES.sub(replace, text).split())


_READING_FORMS = {
    "бывшаго": "бывшего",
    "будущаго": "будущего",
    "нынешняго": "нынешнего",
    "прошлаго": "прошлого",
    "верховнаго": "верховного",
    "тайнаго": "тайного",
    "государственнаго": "государственного",
    "императорскаго": "императорского",
    "святаго": "святого",
}
_READING_LEXEMES = re.compile(r"\b(?:" + "|".join(_READING_FORMS) + r")\b", re.I)


def normalize_for_reading(text):
    """Применяет проверенные формы для показа и сохраняет строки оригинала."""
    def replace(match):
        word = match[0]
        modern = _READING_FORMS[word.lower()]
        if word.isupper():
            return modern.upper()
        return modern.capitalize() if word[0].isupper() else modern

    return "\n".join(_READING_LEXEMES.sub(replace, normalize(line)) for line in text.split("\n"))


_PLACES = {
    "Москва": r"москв(?:а|е|у|ой|ы)|московск\w*",
    "Астрахань": r"астрахан(?:ь|и|ью|ск\w*)",
    "Санкт-Петербург": r"(?:санкт[- ]|с\.-)?петербург\w*",
    "Сибирь": r"сибир(?:ь|и|ью|ск\w*)",
    "Казань": r"казан(?:ь|и|ью|ск\w*)",
    "Воронеж": r"воронеж\w*", "Архангельск": r"архангельск\w*",
    "Вологда": r"вологд(?:а|е|у|ой|ы|ск\w*)",
    "Смердово": r"смердово",
}
_PERSONS = {
    name: stem + r"(?:а|у|ым|ом|е|ы|ых|ыми)?"
    for name, stem in [
        ("Меншиков", "меншиков"), ("Остерман", "остерман"), ("Голицын", "голицын"),
        ("Апраксин", "апраксин"), ("Долгоруков", "долгоруков"), ("Головкин", "головкин"),
        ("Панкратьев", "панкратьев"), ("Шергин", "шергин"),
    ]
}
_ENTITIES = [
    [(name, re.compile(r"\b(?:" + pattern + r")\b", re.I)) for name, pattern in group.items()]
    for group in (_PERSONS, _PLACES)
]


def dictionary_entities(normalized):
    return tuple([name for name, rx in group if rx.search(normalized)] for group in _ENTITIES)


def remove_chunk_overlap(chunks):
    previous = ""
    for text in chunks:
        # A short matching suffix can be an unrelated word at a chunk boundary.
        overlap = next((size for size in range(min(65, len(text), len(previous)), 11, -1)
                        if previous.endswith(text[:size])), 0)
        yield text[overlap:] if overlap else " " + text
        previous = text


_NUM = re.compile(r"№\s*(\d{1,6})\s*\.?")
_DATE = re.compile(
    r"(?<!\d)\d{1,2}(?:[- ]?(?:го|й|я)|\s+дня)?\s+"
    r"(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)"
    r"\s+([1-2]\d{3})\b", re.I)
_TYPES = re.compile(r"\b(протокол|журнал|указ|доношение|мнение|роспись|письмо|рапорт|резолюция)\b", re.I)
_PANKRATIEV_DATE = re.compile(
    r"^(1[67]\d{2})\s+г\.\s*(?:января|февраля|марта|апреля|мая|июня|июля|"
    r"августа|сентября|октября|ноября|декабря)\b", re.I)
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main "
MAX_FILE_BYTES = 24 * 1024**2
_MAX_XML = 48 * 1024**2


def _paragraphs(path):
    if Path(path).stat().st_size > MAX_FILE_BYTES:
        raise ValueError("DOCX превышает 24 МиБ")
    try:
        with ZipFile(path) as book:
            parts = book.infolist()
            main = [p for p in parts if p.filename == "word/document.xml"]
            if (len(parts) > 2048 or len(main) != 1 or main[0].file_size > _MAX_XML
                    or sum(p.file_size for p in parts) > 128 * 1024**2):
                raise ValueError("Неподдерживаемая структура или размер DOCX")
            parser = expat.ParserCreate(namespace_separator=" ")
            pieces, ready = [], []
            in_text = False
            root = None

            def finish_paragraph():
                text = "".join(pieces).strip()
                pieces.clear()
                if text:
                    ready.append(text)

            def start(tag, attrs):
                nonlocal in_text, root
                if root is None:
                    root = tag
                    if root != _W + "document":
                        raise ValueError("Основная часть DOCX не содержит документ Word")
                if tag == _W + "p" and pieces:
                    # Прямоугольная врезка Word может содержать вложенный абзац.
                    finish_paragraph()
                elif tag == _W + "t":
                    in_text = True
                elif tag == _W + "tab" or tag == _W + "br":
                    pieces.append(" ")

            def end(tag):
                nonlocal in_text
                if tag == _W + "t":
                    in_text = False
                if tag == _W + "p":
                    finish_paragraph()

            def reject_doctype(*args):
                raise ValueError("DOCX содержит неподдерживаемый тип XML")

            parser.StartDoctypeDeclHandler = reject_doctype
            parser.StartElementHandler, parser.EndElementHandler = start, end
            parser.CharacterDataHandler = lambda s: pieces.append(s) if in_text else None
            with book.open(main[0]) as stream:
                while block := stream.read(65536):
                    parser.Parse(block, False)
                    yield from ready
                    ready.clear()
                parser.Parse(b"", True)
                yield from ready
    except (BadZipFile, expat.ExpatError, RuntimeError, NotImplementedError) as err:
        raise ValueError("Не удалось прочитать DOCX") from err


def _chunks(raw, limit=580, overlap=65):
    """Ограничение по знакам работает и для OCR-строки без пробелов."""
    start = 0
    while start < len(raw):
        end = min(start + limit, len(raw))
        if end < len(raw):
            floor = start + limit * 2 // 3
            for separator in ("\n", ". ", " "):
                pos = raw.rfind(separator, floor, end)
                if pos >= floor:
                    end = pos + len(separator)
                    break
        fragment = raw[start:end].strip()
        if fragment:
            yield fragment
        if end == len(raw):
            break
        next_start = end - overlap
        boundary = raw.find(" ", next_start, end - 1)
        start = boundary + 1 if boundary >= 0 else next_start


def read_documents(path, source_name):
    """Итерирует непустые уникальные дела. Повторный импорт даёт те же ID."""
    source = unicodedata.normalize("NFC", str(source_name).replace("\\", "/").split("/")[-1])
    collection = source.upper().startswith("ВТС_")
    letters = source.casefold().startswith("архив_гостей_панкратьевых")
    seen = set()
    paragraphs, number = [], None
    after_imprint = False
    volume_year = None

    def record(lines, num):
        raw = "\n".join(lines)
        normalized = normalize(raw)
        fingerprint = hashlib.sha256(normalized.casefold().encode()).digest()
        if not normalized or fingerprint in seen:
            return None
        seen.add(fingerprint)
        identity = hashlib.sha256(source.encode() + b"\0" + fingerprint).hexdigest()[:32]
        header = [normalize(line) for line in lines[:7]]
        date = next((m for line in header[:3] if (m := _DATE.match(line[:110]))), None)
        if date and volume_year and int(date[1]) != volume_year:
            date = None
        if letters and not date:
            date = _PANKRATIEV_DATE.match(header[0])
        form = _TYPES.search(header[0][:70])
        doc_type = form[1].capitalize() if form else "Документ"
        subject = next((s for s in header if re.match(r"^(?:о|об|0)\s", s, re.I)), None)
        if subject:
            subject = re.sub(r"^0\s", "О ", subject)
        elif collection and num:
            subject = f"{doc_type} № {num}" + (f" от {date[0]}" if date else "")
        else:
            subject = header[0]
        persons, places = dictionary_entities(normalized)
        return dict(id="doc_" + identity, title=subject[:160], year=int(date[1]) if date else None,
                    doc_type=doc_type, persons=persons, places=places, chunks=list(_chunks(raw)), original=raw)

    for para in _paragraphs(path):
        if collection and number is None and not after_imprint and "руниверс" in para.casefold() and "библиотека" in para.casefold():
            # Период тома в скобках: «(Январь—Іюнь 1728 г.)».
            # Год издания и упоминания других лет в тексте не используют как дату дела.
            periods = {int(m[1]) for line in paragraphs[:15] for m in
                       re.finditer(r"\([^()]*?\b(1\d{3})\s*г\.\s*\)", line)}
            if len(periods) == 1:
                volume_year = periods.pop()
            paragraphs.clear()
            after_imprint = True
            continue
        marker = _NUM.fullmatch(para)
        if not marker:
            paragraphs.append(para)
            continue
        if number is not None or (after_imprint and marker[1] == "2") or (not collection and not letters):
            if item := record(paragraphs, number or "1"):
                yield item
        paragraphs, number = [], marker[1]
    if item := record(paragraphs, number):
        yield item
