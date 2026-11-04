"""Configuración compartida de pytest.

Aísla los tests que usan MongoDB en una base de datos dedicada
(`biblioteca_test`) para no depender de la base de desarrollo `biblioteca`.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

# Debe fijarse ANTES de que `get_settings()` (cacheada) se instancie por
# primera vez. Las variables de entorno tienen prioridad sobre `.env`.
os.environ.setdefault("MONGODB_DB", "biblioteca_test")
os.environ.setdefault(
    "MEDIA_ROOT", str(Path(tempfile.gettempdir()) / "pipeline_ocr_test_media")
)

# Tests use the local backend unless a test builds its own S3Storage.
# `.env` may point to R2 and an empty env var is ignored (env_ignore_empty),
# so the local backend is forced on the cached settings instead.
from app.config import get_settings as _get_settings  # noqa: E402
from app.services.storage import get_storage as _get_storage  # noqa: E402

_get_settings.cache_clear()
_get_storage.cache_clear()
_get_settings().s3_endpoint_url = ""
_get_settings().s3_bucket = ""
# Generous limits so the suite is not throttled; tests/test_limits.py lowers them.
os.environ.setdefault("RATE_LIMIT_SEARCH_PER_MIN", "100000")
os.environ.setdefault("RATE_LIMIT_WRITE_PER_MIN", "100000")
# Tests drive the job queue explicitly (`jobs.run_once`); no background worker.
os.environ["WORKER_ENABLED"] = "false"
# Tests pin the layout helper on; the PDFium-only path is tested by explicit overrides.
os.environ["OPENDATALOADER_ENABLED"] = "true"

import pytest  # noqa: E402
from pymongo import MongoClient  # noqa: E402

TEST_DB = os.environ["MONGODB_DB"]


def _drop_test_database() -> None:
    """Elimina la base de datos de test (nunca la de desarrollo)."""
    from app.config import get_settings

    settings = get_settings()
    client = MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=3000)
    try:
        client.drop_database(settings.mongodb_db)
    except Exception:  # noqa: BLE001 - Mongo puede no estar accesible
        pass
    finally:
        client.close()


@pytest.fixture(scope="session", autouse=True)
def clean_test_database():
    """Limpia `biblioteca_test` al inicio y al final de la sesión."""
    _drop_test_database()
    yield
    _drop_test_database()
