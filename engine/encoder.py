"""Локальная E5. Один экземпляр модели и один активный пакет на процесс."""
import os
from pathlib import Path
from threading import Lock

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from corpus import normalize

MODEL_DIR = Path(__file__).resolve().parents[1] / "vendor" / "model"
MAX_TOKENS = 512
_instance = None
_init_lock = Lock()


class TokenLimit(ValueError):
    pass


class Encoder:
    def __init__(self):
        directory = Path(os.environ.get("MODEL_DIR", MODEL_DIR))
        model = directory / "model_int8.onnx"
        tokenizer = directory / "tokenizer.json"
        if not (model.is_file() and tokenizer.is_file()):
            raise RuntimeError("Установите локальные файлы модели в vendor/model.")
        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, int(os.environ.get("CPU_THREADS", "2")))
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
        self.tokenizer = Tokenizer.from_file(str(tokenizer))
        self.tokenizer.no_padding()
        self.tokenizer.no_truncation()
        self.pad = self.tokenizer.token_to_id("<pad>")
        self.batch_size = max(1, int(os.environ.get("EMBED_BATCH_SIZE", "4")))
        self.run_lock = Lock()

    def run(self, texts):
        encoded = self.tokenizer.encode_batch(texts)
        width = max(len(item.ids) for item in encoded)
        if width > MAX_TOKENS:
            raise TokenLimit("Текст превышает предел E5 в 512 токенов.")
        ids = np.full((len(texts), width), self.pad, dtype=np.int64)
        mask = np.zeros_like(ids)
        for i, item in enumerate(encoded):
            ids[i, :len(item.ids)] = item.ids
            mask[i, :len(item.ids)] = 1
        feeds = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
        with self.run_lock:
            hidden = self.session.run(None, {p.name: feeds[p.name] for p in self.session.get_inputs()})[0]
        # Mean pooling по непустым токенам, затем L2-нормализация.
        pooled = (hidden * mask[:, :, None].astype(np.float32)).sum(axis=1) / mask.sum(axis=1)[:, None]
        return (pooled / np.linalg.norm(pooled, axis=1, keepdims=True)).astype(np.float32)

    def passages(self, title, raw):
        """Разрезаем оригинал, если его поисковая версия превышает окно модели."""
        prefix = "passage: " + normalize(title)[:96] + "\n"
        pending = [raw.strip()]
        while pending:
            original = pending.pop()
            normalized = normalize(original)
            if not normalized:
                continue
            value = prefix + normalized
            if len(self.tokenizer.encode(value).ids) <= MAX_TOKENS:
                yield original, normalized, value
                continue
            midpoint = len(original) // 2
            before = original.rfind(" ", midpoint // 2, midpoint)
            after = original.find(" ", midpoint, midpoint + midpoint // 2)
            cut = min((n for n in (before, after) if n > 0),
                      key=lambda n: abs(n - midpoint), default=midpoint)
            if not cut:
                raise ValueError("Не удалось разбить заголовок и текст для E5.")
            pending.extend([original[cut:].strip(), original[:cut].strip()])


def encoder():
    global _instance
    with _init_lock:
        if _instance is None:
            _instance = Encoder()
        return _instance
