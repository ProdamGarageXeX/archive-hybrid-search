"""Скачать конкретную ревизию модели в каталог для автономной установки."""
import hashlib
from pathlib import Path
import tempfile
from urllib.request import urlopen
import shutil

BASE = "https://huggingface.co/Xenova/multilingual-e5-small/resolve/761b726dd34fb83930e26aab4e9ac3899aa1fa78/"
FILES = {
    "onnx/model_int8.onnx": "4d24e2bc01a447951524466ef533e52944bf48509e6552810bcee1a2711cb02c",
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
}
NER_BASE = "https://huggingface.co/protocolvoice/asr-models/resolve/5c38f63a48b67384745d7abbe02a4e539ac47868/summary/"
NER_FILES = {
    "slovnet_ner.tar": "16c3343a6572ddf0e2b2fc1923113de15a7f5ca5bde90e780dd590418665603e",
    "navec_news.tar": "f07270833d78523edc5781538d67038e95b43975e4a7ae757c693b687f9cbfca",
}
DEST = Path(__file__).resolve().parents[1] / "vendor"


def fetch(base, files, directory):
    directory.mkdir(parents=True, exist_ok=True)
    for remote, expected in files.items():
        dest = directory / Path(remote).name
        if expected and dest.is_file():
            with dest.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == expected:
                    continue
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
            partial = Path(tmp.name)
        try:
            with urlopen(base + remote, timeout=120) as source, partial.open("wb") as target:
                shutil.copyfileobj(source, target)
            if expected:
                with partial.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                        raise ValueError(f"Контрольная сумма файла {dest.name} не совпала")
            partial.replace(dest)
        finally:
            partial.unlink(missing_ok=True)
        print(dest.name, dest.stat().st_size)


if __name__ == "__main__":
    fetch(BASE, FILES, DEST / "model")
    fetch(NER_BASE, NER_FILES, DEST / "ner")
