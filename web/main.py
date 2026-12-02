from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from zipfile import BadZipFile

from fastapi import FastAPI, File, Header, Path as PathParam, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

import engine
from corpus import normalize_for_reading
from . import gigachat, import_queue


STATIC = Path(__file__).with_name("static")
MAX_DOCX = 16 * 1024 * 1024
app = FastAPI(title="Архивная коллекция", version="1.0", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class Problem(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message


@app.exception_handler(Problem)
async def problem_response(request, exc):
    return JSONResponse({"error": exc.code, "message": exc.message}, status_code=exc.status)


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    return JSONResponse({"error": "invalid_request", "message": "Проверьте поля и формат запроса."},
                        status_code=400)


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    year_from: int | None = Field(default=None, ge=1, le=9999)
    year_to: int | None = Field(default=None, ge=1, le=9999)
    doc_type: str | None = Field(default=None, max_length=200)
    person: str | None = Field(default=None, max_length=200)
    place: str | None = Field(default=None, max_length=200)


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str
    top_k: int = Field(default=10, ge=1, le=50)
    filters: Filters = Field(default_factory=Filters)
    mode: Literal["semantic", "fulltext", "hybrid"] | None = None

    def search(self, limit=None):
        query = self.query.strip()
        if not query:
            raise Problem(400, "empty_text", "Введите поисковый запрос.")
        if len(self.query) > 1000:
            raise Problem(400, "text_too_long", "Запрос длиннее 1000 знаков.")
        filters = self.filters
        if filters.year_from and filters.year_to and filters.year_from > filters.year_to:
            raise Problem(400, "invalid_range", "Начальный год должен быть раньше конечного или совпадать с ним.")
        try:
            methods = {None: "hybrid", "semantic": "e5", "fulltext": "fts", "hybrid": "bm25_hybrid"}
            return engine.search(query, min(self.top_k, limit or self.top_k),
                                 filters.model_dump(exclude_none=True), method=methods[self.mode])
        except engine.QueryTooLong:
            raise Problem(400, "text_too_long", "Сократите запрос до 512 токенов модели.") from None
        except ValueError:
            raise Problem(400, "invalid_request", "Проверьте запрос и фильтры.") from None
        except (RuntimeError, OSError):
            raise Problem(503, "model_unavailable", "Поиск недоступен. Проверьте базу и локальные файлы модели.") from None


class Entities(BaseModel):
    persons: list[str]
    places: list[str]


class DocumentHit(BaseModel):
    id: str
    title: str
    excerpt: str
    score: float
    date: str
    entities: Entities
    image_url: str


class SearchResponse(BaseModel):
    results: list[DocumentHit]
    total_found: int


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(STATIC / "index.html")


@app.get("/facets")
def facets():
    return engine.facets()


class EntityVisibility(BaseModel):
    kind: Literal["person", "place"]
    value: str = Field(min_length=1, max_length=160)
    hidden: bool


@app.post("/facets/entities")
def entity_visibility(body: EntityVisibility):
    value = body.value.strip()
    if not value or not value.isprintable():
        raise Problem(400, "invalid_entity", "Укажите имя или место из списка.")
    engine.set_entity_hidden(body.kind, value, body.hidden)
    return engine.facets()


@app.post("/search", response_model=SearchResponse)
def search(body: SearchRequest):
    return body.search()


@app.post("/search/reading")
def reading_search(body: SearchRequest):
    result = body.search()
    rows = []
    for row in result["results"]:
        text = " ".join(normalize_for_reading(row["chunk_text"]).split())
        excerpt = text if len(text) <= 360 else text[:360].rsplit(" ", 1)[0] + "…"
        rows.append({"id": row["id"], "position": row["position"], "title": row["title"],
                     "source": row["source"], "date": row["date"], "entities": row["entities"],
                     "excerpt": excerpt})
    return {"results": rows, "total_found": result["total_found"]}


@app.get("/fragments/{document_id}/{position}")
def fragment(document_id: str, position: int = PathParam(ge=0)):
    row = engine.read_fragment(document_id, position)
    if row is None:
        raise Problem(404, "fragment_not_found", "Фрагмент больше не доступен.")
    return row


class SourceSelection(BaseModel):
    digests: list[str] = Field(min_length=1, max_length=1000)


@app.get("/sources")
def sources():
    return engine.list_sources()


@app.get("/sources/{digest}/topics")
def topics(digest: str = PathParam(pattern=r"^[a-f0-9]{64}$")):
    result = engine.source_topics(digest)
    if result is None:
        raise Problem(404, "source_not_found", "Источник больше не доступен.")
    return result


@app.delete("/sources")
def remove_sources(body: SourceSelection):
    if any(len(digest) != 64 or set(digest) - set("0123456789abcdef") for digest in body.digests):
        raise Problem(400, "invalid_source", "Проверьте выбранные источники.")
    return {"deleted": engine.delete_sources(body.digests)}


def require_gigachat_key(value):
    key = value.strip()
    if not key or len(key) > 8192 or not key.isascii() or not key.isprintable():
        raise Problem(400, "invalid_key", "Введите ключ авторизации GigaChat в настройках.")
    return key


@app.post("/gigachat/models")
def gigachat_models(x_gigachat_key: str = Header(default="")):
    key = require_gigachat_key(x_gigachat_key)
    try:
        return {"models": gigachat.list_models(key)}
    except gigachat.ProviderError as exc:
        raise Problem(502, "gigachat_unavailable", str(exc)) from None


@app.post("/ask")
def ask(body: SearchRequest, x_gigachat_key: str = Header(default=""),
        x_gigachat_model: str = Header(default="", max_length=128)):
    key = require_gigachat_key(x_gigachat_key)
    model = x_gigachat_model.strip()
    if model and (not model.isascii() or not model.isprintable()):
        raise Problem(400, "invalid_model", "Выберите модель из списка GigaChat.")
    rows = body.search(limit=4)["results"]
    try:
        return gigachat.answer(body.query.strip(), rows, key, model)
    except gigachat.ProviderError as exc:
        raise Problem(502, "gigachat_unavailable", str(exc)) from None


def save_docx(file):
    name = Path((file.filename or "").replace("\\", "/")).name
    if not name or Path(name).suffix.lower() != ".docx":
        raise Problem(400, "invalid_file", "Выберите документ с расширением .docx.")
    if file.size is not None and file.size > MAX_DOCX:
        raise Problem(413, "file_too_large", "Максимальный размер файла — 16 МиБ.")
    path = None
    try:
        with NamedTemporaryFile(suffix=".docx", delete=False) as dest:
            path = Path(dest.name)
            while part := file.file.read(256 * 1024):
                if dest.tell() + len(part) > MAX_DOCX:
                    raise Problem(413, "file_too_large", "Максимальный размер файла — 16 МиБ.")
                dest.write(part)
        return path, name
    except Exception:
        if path is not None:
            path.unlink(missing_ok=True)
        raise


def index_docx(path, name, progress=None):
    try:
        return engine.ingest(path, name, progress)
    except engine.DuplicateDocument as exc:
        raise Problem(409, "duplicate_document", str(exc)) from None
    except (BadZipFile, ValueError):
        raise Problem(400, "invalid_document", "Не удалось прочитать DOCX. Проверьте формат, объём и наличие текста.") from None
    except (RuntimeError, OSError):
        raise Problem(503, "index_unavailable", "Индексация недоступна. Проверьте базу и локальные файлы модели.") from None
    finally:
        path.unlink(missing_ok=True)


@app.post("/upload")
def upload(file: UploadFile = File(...)):
    return index_docx(*save_docx(file))


@app.post("/upload/jobs", status_code=202)
def enqueue_upload(file: UploadFile = File(...)):
    path, name = save_docx(file)
    job = import_queue.submit(lambda progress: index_docx(path, name, progress))
    if job is None:
        path.unlink(missing_ok=True)
        raise Problem(429, "queue_full", "Очередь заполнена. Повторите загрузку позже.")
    return {"job": job}


@app.get("/upload/jobs/{job_id}")
def upload_status(job_id: str):
    state = import_queue.status(job_id)
    if state is None:
        raise Problem(404, "job_not_found", "Задание недоступно. Проверьте список загруженных документов.")
    return JSONResponse(state, headers={"Cache-Control": "no-store"})


@app.middleware("http")
async def local_requests(request: Request, call_next):
    # Запись и обращения к провайдеру доступны странице локального каталога.
    if request.method in {"POST", "DELETE"}:
        origin = request.headers.get("origin")
        if origin and origin != str(request.base_url).rstrip("/"):
            return JSONResponse({"error": "origin", "message": "Откройте страницу локального каталога."}, 403)
        if request.url.path in {"/upload", "/upload/jobs"}:
            size = request.headers.get("content-length", "")
            if size.isdigit() and int(size) > MAX_DOCX + 64 * 1024:
                return JSONResponse({"error": "file_too_large", "message": "Максимальный размер файла — 16 МиБ."}, 413)
    try:
        response = await call_next(request)
    except Exception:
        # Ответы провайдера и DSN могут содержать конфиденциальную информацию.
        return JSONResponse({"error": "service_unavailable", "message": "Сервис недоступен. Проверьте подключение к базе."}, 503)
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.path in {"/ask", "/gigachat/models"}:
        response.headers["Cache-Control"] = "no-store"
    return response
