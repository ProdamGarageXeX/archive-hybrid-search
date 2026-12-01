"""Локальное извлечение персон и мест из нормализованных фрагментов."""
from functools import lru_cache
import os
from pathlib import Path
import re

from . import _ENTITIES, dictionary_entities, normalize_for_reading, remove_chunk_overlap


_DASH = re.compile(r"(?<=[^\W\d_])[-‐\u00ad]\s+(?=[а-яёѣі]{3,}\b)")
_HYPHEN_SPACE = re.compile(r"(?<=[^\W\d_])[-‐]\s+(?=[^\W\d_])")
_OSTERMAN_OCR = re.compile(r"\b(остерма)и(а|у|ым|ом|е)?\b", re.I)
_NAME_PART = re.compile(r"^[^\W\d_]+(?:-[^\W\d_]+)*\.?$")
_INNER_PARTS = {"аль", "бен", "ван", "да", "де", "дель", "дер", "ди", "фон", "эль", "оглы"}
_GENERAL_WORDS = {"князь", "барон", "граф", "везирь", "господин", "январь", "февраль", "март",
                  "апрель", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"}
_OFFICE = re.compile(r"\b(?:адмиралтейств\w*|адмиралтейск\w*|коллеги[яиюе]|канцеляри[яиюе]|"
                     r"компани[яиюе]|сенат[ауе]?)\b", re.I)
_TITLE = r"(?:(?:вице-?)?канцлер|в[еи]зир|барон|граф|господин)(?:а|у|ом|е|ы|ь|я|ю|ем)?|княз(?:ь|я|ю|ем|е)"
_TITLE_BEFORE = re.compile(r"\b(?:" + _TITLE + r")\s*$", re.I)
_TITLE_START = re.compile(r"^(?:" + _TITLE + r")(?:\s+|$)", re.I)
_PLACE_ADJECTIVE = re.compile(r"\w*ск(?:ий|ая|ое|ие|ого|ому|им|ой|ою|ую|ом|их|ими)$", re.I)
_PLACE_NOUN = re.compile(r"\s+((?:уезд|губерни|провинци|остров|транш[еа]мент|залив|крепост)\w*)\b", re.I)
_COMPOUND_PERSON = re.compile(r"агу-мустаф[ауые]-казбекчи$", re.I)
_EDGE_PUNCTUATION = " \t«»„“”\"'’‘•·,.;:!?()[]"


@lru_cache(maxsize=1)
def recognizer():
    from navec import Navec
    from slovnet import NER

    directory = Path(os.environ.get("NER_MODEL_DIR", Path(__file__).resolve().parents[1] / "vendor/ner"))
    model = NER.load(str(directory / "slovnet_ner.tar"))
    model.navec(Navec.load(str(directory / "navec_news.tar")))
    return model


def prepare_text(original):
    original = original.replace("‐", "-").replace("‑", "-")
    text = _DASH.sub("", original)
    text = _HYPHEN_SPACE.sub("-", text).replace("\u00ad", "")
    text = normalize_for_reading(text)
    return _OSTERMAN_OCR.sub(lambda m: m[1] + ("Н" if m[0].isupper() else "н") + (m[2] or ""), text)


def windows(text):
    from razdel import sentenize, tokenize

    for sentence in sentenize(text):
        if len(sentence.text) <= 1000:
            yield sentence.text
            continue
        parts = list(tokenize(sentence.text))
        for start in range(0, len(parts), 85):
            batch = parts[start:start + 100]
            yield sentence.text[batch[0].start:batch[-1].stop]
            if start + 100 >= len(parts):
                break


def validated_span(text, span):
    if span.type not in ("PER", "LOC"):
        return None
    before, after = text[:span.start], text[span.stop:]
    mention = " ".join(text[span.start:span.stop].split()).strip(_EDGE_PUNCTUATION)
    mention = re.sub(r"^[АИ]\s+(?=[А-ЯЁ])", "", mention)
    titled = _TITLE_START.match(mention)
    if titled:
        mention = mention[titled.end():]
    if (not mention or len(mention) > 160 or not mention[0].isupper()
            or mention.startswith(("-", "‐", "‑")) or mention.endswith(("-", "‐", "‑"))
            or re.match(r"^[-‐‑][^\W\d_]", after) or before.endswith(("-", "‐", "‑"))
            or (before[-1:].isalpha() and text[span.start:span.start + 1].isalpha())
            or (after[:1].isalpha() and text[span.stop - 1:span.stop].isalpha())):
        return None
    if _OFFICE.search(mention) or re.match(r"^\s+(?:коллеги|компани|канцеляр)\w*", after, re.I):
        return None
    group = 0 if span.type == "PER" else 1
    if group == 1 and (titled or _TITLE_BEFORE.search(before) or _COMPOUND_PERSON.fullmatch(mention)):
        group = 0
    if group == 0 and any(rx.fullmatch(mention) for _, rx in _ENTITIES[1]):
        return None
    label = next((name for name, rx in _ENTITIES[group] if rx.fullmatch(mention)), None)
    if label:
        return group, label
    parts = mention.split()
    if not all(_NAME_PART.fullmatch(part) and (part[0].isupper() or part.casefold() in _INNER_PARTS)
               for part in parts):
        return None
    if not any(len(part.strip(".")) > 1 and part.casefold() not in _INNER_PARTS
               and not re.fullmatch(r"[IVXLCDM]+", part.strip(".")) for part in parts):
        return None
    if len(parts) == 1 and mention.casefold() in _GENERAL_WORDS:
        return None
    if (group == 0 and len(parts) == 1 and _PLACE_ADJECTIVE.fullmatch(mention)
            and (re.search(r"\bпровинци[а-яё]*\b", after[:100], re.I)
                 or re.search(r"\b(?:компани|коллеги)[а-яё]*\s+$", before, re.I))):
        return None
    if group == 1 and len(parts) == 1 and _PLACE_ADJECTIVE.fullmatch(mention):
        place = _PLACE_NOUN.match(after)
        if not place:
            return None
        mention += " " + place[1]
    return group, mention


def extract(chunks, *, original=None):
    text = prepare_text(original if original is not None else "".join(remove_chunk_overlap(chunks)))
    known = dictionary_entities(text)
    values = tuple({value.casefold(): value for value in group} for group in known)
    if not text.strip():
        return [], []
    for markup in recognizer().map(windows(text)):
        for span in markup.spans:
            identified = validated_span(markup.text, span)
            if identified is not None:
                group, label = identified
                values[group].setdefault(label.casefold(), label)
    return tuple(sorted(group.values(), key=str.casefold) for group in values)
