"""Один фоновый поток индексации для веб-загрузок."""
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from uuid import uuid4


_jobs = {}
_lock = Lock()
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docx-import")
_active = {"queued", "parsing", "duplicates", "indexing", "saving"}


def submit(import_file):
    with _lock:
        if sum(job["stage"] in _active for job in _jobs.values()) >= 16:
            return None
        if len(_jobs) >= 128:
            oldest = next(key for key, job in _jobs.items() if job["stage"] not in _active)
            del _jobs[oldest]
        job_id = uuid4().hex
        _jobs[job_id] = {"stage": "queued", "done": 0, "total": 0}

    def update(stage, done=0, total=0, **extra):
        with _lock:
            _jobs[job_id] = {"stage": stage, "done": done, "total": total, **extra}

    def work():
        try:
            result = import_file(update)
        except Exception as exc:
            # Only known application errors may be displayed to the user.
            message = getattr(exc, "message", "Индексация недоступна. Проверьте базу и локальные файлы модели.")
            update("error", message=message, error=getattr(exc, "code", "index_unavailable"))
        else:
            update("done", result=result)

    _worker.submit(work)
    return job_id


def status(job_id):
    with _lock:
        return _jobs.get(job_id)
