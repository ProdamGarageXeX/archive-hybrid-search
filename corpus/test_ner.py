import unittest
from types import SimpleNamespace

from . import ner, remove_chunk_overlap


def span(text, mention, kind):
    start = text.index(mention)
    return SimpleNamespace(start=start, stop=start + len(mention), type=kind)


class NERCleanupTests(unittest.TestCase):
    def test_repairs_observed_ocr(self):
        repaired = ner.prepare_text("Остер- манъ / Остермаиъ / Остермаиу / Аг­\nраханскій")
        # A soft hyphen before a line break is a discretionary separator.
        self.assertEqual(repaired, "Остерман / Остерман / Остерману / Аграханский")

    def test_rejects_truncated_and_junk_spans(self):
        for text, mention, kind in [
            ("А. В. С. I", "А. В. С. I", "PER"),
            ("А дачю", "А", "PER"),
            ("Остер-", "Остер-", "PER"),
            ("Агра-Ханский", "Агра", "LOC"),
            ("В Адмиралтейскую Коллегию послали письмо.", "Адмиралтейскую", "LOC"),
            ("остендской компании", "остендской", "PER"),
            ("чинить компании Остендской", "Остендской", "PER"),
            ("Остаринскую, Кергеруцкую, Ленкеранскую провинции", "Остаринскую", "PER"),
        ]:
            with self.subTest(mention=mention):
                self.assertIsNone(ner.validated_span(text, span(text, mention, kind)))

    def test_keeps_compounds_and_strips_title(self):
        for text, mention, kind, expected in [
            ("Барон Остерману передал письмо", "Барон Остерману", "PER", (0, "Остерман")),
            ("’ Апраксин принял посла", "’ Апраксин", "PER", (0, "Апраксин")),
            ("Везирь Агу-Мустафу-Казбекчи принял посла", "Агу-Мустафу-Казбекчи", "LOC",
             (0, "Агу-Мустафу-Казбекчи")),
            ("в Аграханском траншементе", "Аграханском", "LOC", (1, "Аграханском траншементе")),
            ("А. Д. Голицына", "А. Д. Голицына", "PER", (0, "А. Д. Голицына")),
            ("город Ростов-на-Дону", "Ростов-на-Дону", "LOC", (1, "Ростов-на-Дону")),
        ]:
            with self.subTest(mention=mention):
                self.assertEqual(ner.validated_span(text, span(text, mention, kind)), expected)

    def test_rejoins_overlapping_fragments(self):
        fragments = ["Вице-канцлеру барону Остер-", "барону Остер- ману вручили письмо."]
        self.assertEqual(ner.prepare_text("".join(remove_chunk_overlap(fragments))).strip(),
                         "Вице-канцлеру барону Остерману вручили письмо.")
