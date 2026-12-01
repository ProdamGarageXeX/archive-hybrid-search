"""Локальные признаки текста для проверки дублей и тем."""
import hashlib
import re
from collections import Counter

import numpy as np

from corpus import normalize_for_reading, remove_chunk_overlap


_WORDS = re.compile(r"[а-яёa-z0-9]+", re.I)
_STOP = set("""
это этот эта эти того том тем что чтобы для при или как так еще уже между если хотя
они она оно его ему ими их нас наш ваши мы вы тебе тебя когда потому был были быть
была было будет будут очень сам свои свое свой сей сия сие сих такой того только
над под без над до из про все всех вся всему также которого который которая которое
которых верховного тайного совета протокол журнал день дни года году год числа
января февраля марта апреля мая июня июля августа сентября октября ноября декабря
великий императорского императорское величества величество государь государя
князь князя оный оное оного оному оных чины указ указал приложение ниже вышеписанный
вашему вашего вашем вашими нашему нашего нашими ея него нему тобою между ради
чтоб тому чего кому кем чем также таким таким образом столь только совсем именно
ныне нынче вместо поскольку отчего потому будет будучи имеется имеются иметь
писано сказано сему сим сем всему всякого сие сих оным оныя всякия таковых
таковой таковых которых которое который каковым доношу изволил изволили велел
меня меня мои мною собой собою после перед пред время весь прежде преж сие оная
совет совете советники советник советников тайный тайном тайные верховный верховном
генералу секретарь действительные писали писали котором которому которое доложено
""".split())
_FORMULA = re.compile(r"^(?:всеподданнейш|императорск|величеств|всемилостив|вышеписан|вышепомянут)")
_SENTENCES = re.compile(r"(?<=[.!?…])\s+(?=[«\"(]*[А-ЯЁA-Z])")


def words(text):
    return _WORDS.findall(normalize_for_reading(text).casefold().replace("ё", "е"))


def add_shingles(target, chunks):
    tokens = words("".join(remove_chunk_overlap(chunks)))
    width = min(len(tokens), 3)
    if not width:
        return
    for position in range(len(tokens) - width + 1):
        phrase = " ".join(tokens[position:position + width]).encode()
        digest = hashlib.blake2b(phrase, digest_size=8).digest()
        target.add(int.from_bytes(digest, "big", signed=True))


def similarity(left, right):
    if not left or not right or min(len(left), len(right)) * 100 < max(len(left), len(right)) * 95:
        return 0
    common = len(left.intersection(right))
    return common / (len(left) + len(right) - common)


def keywords(text):
    return Counter(word for word in _WORDS.findall(text.casefold().replace("ё", "е"))
                   if len(word) >= 4 and word.isalpha() and word not in _STOP and not _FORMULA.match(word))


def expected_log(distribution):
    # E[log x] для распределения Дирихле. Дигамма через рекурсию и ряд при x >= 6.
    def digamma(values):
        x = values.copy()
        offset = np.zeros_like(x)
        for _ in range(6):
            small = x < 6
            offset -= small / x
            x += small
        inv = 1 / x
        return offset + np.log(x) - inv / 2 - inv ** 2 / 12 + inv ** 4 / 120

    return digamma(distribution) - digamma(distribution.sum(axis=1, keepdims=True))


def fit_lda(fragments, vocabulary, count):
    lookup = {word: i for i, word in enumerate(vocabulary)}
    entries = [(i, lookup[word], amount)
               for i, fragment in enumerate(fragments) for word, amount in fragment.items()
               if word in lookup]
    documents, words_, frequency = np.asarray(entries, dtype=np.int64).T
    rng = np.random.default_rng(42)
    doc_topics = rng.gamma(30, 1 / 30, (len(fragments), count))
    topic_words = rng.gamma(30, 1 / 30, (count, len(vocabulary)))
    for _ in range(32):
        phi = np.exp(expected_log(doc_topics))[documents] * np.exp(expected_log(topic_words)).T[words_]
        phi *= frequency[:, None] / phi.sum(axis=1, keepdims=True)
        doc_topics.fill(0.15)
        topic_words.fill(0.08)
        np.add.at(doc_topics, documents, phi)
        np.add.at(topic_words.T, words_, phi)
    return doc_topics / doc_topics.sum(axis=1, keepdims=True), topic_words / topic_words.sum(axis=1, keepdims=True)


def topics(chunks):
    """LDA на небольших фрагментах и цитаты-предложения из источника."""
    texts = list(dict.fromkeys(normalize_for_reading(chunk) for chunk in chunks))
    fragments = [keywords(text) for text in texts]
    coverage = Counter(word for fragment in fragments for word in fragment)
    result = {"topics": [], "sampled_chunks": len(chunks), "method": "extractive"}
    if not coverage:
        return result
    sentences = []
    for i, text in enumerate(texts):
        for line in text.splitlines():
            for sentence in _SENTENCES.split(line):
                if 35 <= len(sentence) <= 480 and sentence[-1] in ".!?…":
                    terms = set(keywords(sentence))
                    if terms:
                        sentences.append((i, sentence, terms))
    if not sentences:
        sentences = [(i, text if len(text) <= 320 else text[:317].rsplit(" ", 1)[0] + "…", set(fragment))
                     for i, (text, fragment) in enumerate(zip(texts, fragments)) if fragment]

    vocabulary = [word for word, n in coverage.most_common(1000)
                  if 2 <= n <= max(2, 0.6 * len(fragments))]
    if len(fragments) < 5 or len(vocabulary) < 10:
        best = max(sentences, key=lambda row: len(row[2]))
        result["topics"] = [{"words": [word for word, _ in keywords(best[1]).most_common(5)],
                             "sentence": best[1]}]
        return result

    count = min(14, max(2, round((len(fragments) / 1.3) ** 0.5)), len(vocabulary) // 3)
    doc_topics, topic_words = fit_lda(fragments, vocabulary, count)
    background = np.sqrt(np.array([coverage[word] for word in vocabulary]))
    used = set()
    for k in np.argsort(-doc_topics.sum(axis=0)):
        distinctive = np.argsort(-(topic_words[k] / background))[:18]
        weights = {vocabulary[i]: (18 - order) / 18 for order, i in enumerate(distinctive)}
        matches = [(sum(weights.get(word, 0) for word in terms) * doc_topics[i, k] ** 0.5, sentence)
                   for i, sentence, terms in sentences if sentence not in used]
        if not matches:
            break
        score, sentence = max(matches)
        if score <= 0:
            continue
        used.add(sentence)
        result["topics"].append({"words": list(weights)[:5], "sentence": sentence})
    result["method"] = "lda"
    return result
