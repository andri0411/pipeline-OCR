"""Verifica la conexión a MongoDB Atlas y al almacenamiento S3 (R2).

Hace `ping` a Mongo, crea/verifica los índices reales (`ensure_indexes`) y,
si hay backend S3 configurado, hace un round-trip put/get/size/url/delete
con una clave de prueba que se limpia al final.

Uso:
    uv run python -m tests.tools.check_cloud
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

# Permite ejecutar el script directamente: agrega la raiz del repo al path.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.config import get_settings  # noqa: E402
from app.db import ensure_indexes, get_client  # noqa: E402
from app.services.storage import LocalStorage, S3Storage, get_storage  # noqa: E402

_OK = "OK"
_FAIL = "FAIL"


def _masked_uri(uri: str) -> str:
    """Devuelve la URI sin credenciales (`scheme://host`)."""
    parts = urlsplit(uri.replace("mongodb+srv://", "https://").replace("mongodb://", "http://"))
    scheme = "mongodb+srv" if uri.startswith("mongodb+srv://") else "mongodb"
    return f"{scheme}://{parts.hostname}{':' + str(parts.port) if parts.port else ''}"


def check_mongo() -> bool:
    settings = get_settings()
    print(f"MongoDB: {_masked_uri(settings.mongodb_uri)} db={settings.mongodb_db}")
    try:
        info = get_client().admin.command("ping")
        build = get_client().admin.command("buildInfo")
        print(f"  [{_OK}] ping ok={info.get('ok')} version={build.get('version')}")
        names = ensure_indexes()
        print(f"  [{_OK}] índices verificados: {len(names)}")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  [{_FAIL}] {type(exc).__name__}: {exc}")
        return False


def check_storage() -> bool:
    storage = get_storage()
    if isinstance(storage, LocalStorage):
        print(f"Storage: local (MEDIA_ROOT={storage.root}) — S3_* vacío")
        print("  [SKIP] backend S3 no configurado")
        return True

    assert isinstance(storage, S3Storage)
    print(f"Storage: S3 bucket={storage.bucket} public={'sí' if storage.public_base_url else 'no (URLs firmadas)'}")
    key = f"_healthcheck/probe-{uuid.uuid4().hex[:8]}.txt"
    payload = f"probe {uuid.uuid4().hex}".encode()
    try:
        storage.put(key, payload, "text/plain")
        got = storage.get(key)
        size = storage.size(key)
        url = storage.url(key)
        assert got == payload, "el contenido descargado no coincide"
        assert size == len(payload), f"size={size} esperado={len(payload)}"
        assert key in url, "la URL no contiene la clave"
        print(f"  [{_OK}] put/get/size/url ({len(payload)} bytes)")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  [{_FAIL}] {type(exc).__name__}: {exc}")
        return False
    finally:
        try:
            storage.delete_prefix("_healthcheck/")
        except Exception as exc:  # noqa: BLE001
            print(f"  [WARN] no se pudo limpiar {key}: {exc}")


def main() -> int:
    ok = check_mongo() & check_storage()
    print("Resultado:", _OK if ok else _FAIL)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
