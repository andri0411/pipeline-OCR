"""Carga masiva de libros por lotes hacia MongoDB (Atlas o local).

Escanea un directorio raíz cuyas subcarpetas son libros en orden alfabético
natural y los ingesta secuencialmente. La persistencia usa `upsert=True`
(carga en lote vía `bulk_write`), por lo que la ejecución es idempotente:
repetirla no duplica registros en el clúster.

Antes de cargar hace `ping` obligatorio a MongoDB (fail-fast): si el
firewall perimetral o los roles IAM no dejan pasar, el script aborta sin
tocar datos.

Las credenciales se inyectan desde `.env` (`MONGODB_URI`, `MONGODB_DB`) a
través de `Settings`; la conexión reutiliza el cliente singleton de
`app.db` (un solo pool TCP por proceso).

Uso:
    uv run python scripts/bulk_ingest.py <directorio_raiz>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.db import ensure_indexes, get_client  # noqa: E402
from app.services.ingest import ingest_root  # noqa: E402


def _masked_uri(uri: str) -> str:
    """Devuelve la URI sin credenciales (`scheme://host`)."""
    parts = urlsplit(uri.replace("mongodb+srv://", "https://").replace("mongodb://", "http://"))
    scheme = "mongodb+srv" if uri.startswith("mongodb+srv://") else "mongodb"
    return f"{scheme}://{parts.hostname}{':' + str(parts.port) if parts.port else ''}"


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__.strip())
        return 2
    root = Path(sys.argv[1])

    settings = get_settings()
    print(f"MongoDB: {_masked_uri(settings.mongodb_uri)} db={settings.mongodb_db}")

    try:
        info = get_client().admin.command("ping")
    except Exception as exc:  # noqa: BLE001 - fail-fast: sin conexión no hay carga
        print(f"[FAIL] ping a MongoDB: {type(exc).__name__}: {exc}")
        return 1
    print(f"[OK] ping ok={info.get('ok')}")

    names = ensure_indexes()
    print(f"[OK] índices verificados: {len(names)}")

    summary = ingest_root(root)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"[OK] libros={summary['books']} páginas={summary['pages']} errores={len(summary['errors'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
