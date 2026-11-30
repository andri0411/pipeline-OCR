"""Acceso a MongoDB (pool de bases de datos).

El catálogo (`books`/`pages`) se reparte entre las BDs de `MONGODB_URIS`:
las lecturas se combinan entre todas y las escrituras van a `writable_db()`
(la primera bajo `DB_CAPACIDAD_LIBROS`, o la última). La primera URI es la
primaria: `trabajos`, `trabajo_paginas` y `editores` viven solo ahí.

Expone los clientes perezosos, los accesos a colecciones (primaria y pool)
y el helper `ensure_indexes()`, que corre en TODAS las BDs.
"""

from __future__ import annotations

import time

from pymongo import ASCENDING, TEXT, MongoClient
from pymongo.collection import Collection
from pymongo.database import Database

from app.config import get_settings

_dbs: list[Database] | None = None
# Salud por BD con TTL corto: un cluster caído cuesta un ping (timeout) cada
# _HEALTH_TTL segundos, no por petición.
_health: dict[int, tuple[bool, float]] = {}
_HEALTH_TTL = 30.0


def get_dbs() -> list[Database]:
    """Todas las BDs del pool, en orden (la primera es la primaria).

    Cada URI puede traer la BD en el path (`.../edu_cloud_prod`); si no,
    se usa `MONGODB_DB` como nombre por defecto.
    """
    global _dbs
    if _dbs is None:
        settings = get_settings()
        # Entradas con prefijo `disabled:` se conservan en MONGODB_URIS pero se
        # omiten del pool (apagar una BD sin borrar su URI).
        uris = [
            u.strip()
            for u in settings.mongodb_uris.split(",")
            if u.strip() and not u.strip().lower().startswith("disabled:")
        ] or [settings.mongodb_uri]
        _dbs = [
            MongoClient(uri, serverSelectionTimeoutMS=3000).get_default_database(
                default=settings.mongodb_db
            )
            for uri in uris
        ]
    return _dbs


def _alive(db: Database) -> bool:
    """La BD responde a `ping` ahora mismo (resultado cacheado _HEALTH_TTL s)."""
    key = id(db)
    ok, ts = _health.get(key, (False, 0.0))
    if time.monotonic() - ts < _HEALTH_TTL:
        return ok
    try:
        db.command("ping")
        ok = True
    except Exception:  # noqa: BLE001 - cualquier fallo => BD no disponible
        ok = False
    _health[key] = (ok, time.monotonic())
    return ok


def alive_dbs() -> list[Database]:
    """BDs del pool que responden; una BD caída se omite en las lecturas."""
    return [db for db in get_dbs() if _alive(db)]


def get_client() -> MongoClient:
    """Devuelve el cliente de la BD primaria (singleton perezoso)."""
    return get_dbs()[0].client


def get_db() -> Database:
    """Devuelve la BD primaria (trabajos/editores; catálogo si hay una sola)."""
    return get_dbs()[0]


def books_collection() -> Collection:
    """`books` de la BD primaria. Para listar todo el catálogo usar `books_collections()`."""
    return get_db()["books"]


def pages_collection() -> Collection:
    """`pages` de la BD primaria. Para buscar en todo usar `pages_collections()`."""
    return get_db()["pages"]


def books_collections() -> list[Collection]:
    """`books` en las BDs vivas del pool (lecturas combinadas)."""
    return [db["books"] for db in alive_dbs()]


def pages_collections() -> list[Collection]:
    """`pages` en las BDs vivas del pool (lecturas combinadas)."""
    return [db["pages"] for db in alive_dbs()]


def _db_llena(db: Database, cap_libros: int, cap_mb: int) -> bool:
    """La BD llegó a su cupo de libros o de datos (0 = sin tope en cada uno)."""
    if cap_libros > 0 and db["books"].estimated_document_count() >= cap_libros:
        return True
    if cap_mb > 0:
        try:
            if db.command("dbStats")["dataSize"] >= cap_mb * 1024 * 1024:
                return True
        except Exception:  # noqa: BLE001 - si no se puede medir, no arriesgar
            return True
    return False


def writable_db() -> Database:
    """BD destino de libros/páginas nuevos.

    Llena las BDs en orden: la primera viva bajo `db_capacidad_libros` libros
    y `db_capacidad_mb` MB de datos; si todas llegan al cupo (o no hay cupos),
    la última viva absorbe las escrituras.
    """
    dbs = alive_dbs() or get_dbs()[-1:]
    settings = get_settings()
    for db in dbs[:-1]:
        if not _db_llena(db, settings.db_capacidad_libros, settings.db_capacidad_mb):
            return db
    return dbs[-1]


def db_for_libro(libro_id: str) -> Database | None:
    """La BD que contiene `libro_id`, o None si no está en ninguna viva."""
    for db in alive_dbs():
        if db["books"].find_one({"libro_id": libro_id}, {"_id": 1}):
            return db
    return None


def jobs_collection() -> Collection:
    """Colección `trabajos`: cola de ingesta (ver `services/jobs.py`)."""
    return get_db()["trabajos"]


def job_pages_collection() -> Collection:
    """Colección `trabajo_paginas`: checkpoints por página de un trabajo."""
    return get_db()["trabajo_paginas"]


def editors_collection() -> Collection:
    """Colección `editores`: `{email, rol: editor|admin, creado}`."""
    return get_db()["editores"]


def _ensure_indexes_db(db: Database) -> list[str]:
    """Crea los índices requeridos en UNA BD y devuelve sus nombres."""
    books = db["books"]
    pages = db["pages"]

    # Migración: índices de texto anteriores (`texto` con acentos; luego solo
    # `texto_busqueda`). Una colección admite un único índice `$text`.
    for legacy in ("tx_pages_texto", "tx_pages_texto_busqueda"):
        try:
            if legacy in pages.index_information():
                pages.drop_index(legacy)
        except Exception:  # noqa: BLE001 - si ya no existe, no hay nada que hacer
            pass

    names: list[str] = []
    names.append(books.create_index("libro_id", unique=True, name="uq_books_libro_id"))
    # Índices secundarios sobre metadatos filtrables en `GET /books`.
    names.append(books.create_index("metadatos.genero", name="ix_books_genero"))
    names.append(books.create_index("metadatos.tipo_libro", name="ix_books_tipo_libro"))
    names.append(books.create_index("metadatos.iglesia_origen", name="ix_books_iglesia_origen"))
    names.append(books.create_index("metadatos.anio_publicacion", name="ix_books_anio_publicacion"))
    names.append(books.create_index("metadatos.temas", name="ix_books_temas"))
    names.append(books.create_index("metadatos.autor_normalizado", name="ix_books_autor_normalizado"))
    names.append(pages.create_index("libro_id", name="ix_pages_libro_id"))
    names.append(pages.create_index("ref", unique=True, name="uq_pages_ref"))
    # Metadatos denormalizados en `pages` (filtros de `GET /search`).
    names.append(pages.create_index("genero", name="ix_pages_genero"))
    names.append(pages.create_index("tipo_libro", name="ix_pages_tipo_libro"))
    names.append(pages.create_index("iglesia_origen", name="ix_pages_iglesia_origen"))
    names.append(pages.create_index("temas", name="ix_pages_temas"))
    names.append(
        pages.create_index(
            [("titulo_busqueda", TEXT), ("texto_busqueda", TEXT)],
            name="tx_pages_busqueda",
            default_language="spanish",
            weights={"titulo_busqueda": 5, "texto_busqueda": 1},
        )
    )
    jobs = db["trabajos"]
    names.append(jobs.create_index([("estado", ASCENDING), ("disponible_desde", ASCENDING)], name="ix_trabajos_pendientes"))
    names.append(jobs.create_index([("estado", ASCENDING), ("bloqueado_hasta", ASCENDING)], name="ix_trabajos_lease"))
    # Idempotencia: un trabajo por contenido (sha256 de los bytes, en orden).
    names.append(jobs.create_index("sha256", unique=True, name="uq_trabajos_sha256",
                                   partialFilterExpression={"sha256": {"$type": "string"}}))
    # Subidas abandonadas (nunca completadas) caducan a las 24 h.
    names.append(jobs.create_index("creado_en", name="ttl_trabajos_esperando_subida", expireAfterSeconds=86400,
                                   partialFilterExpression={"estado": "esperando_subida"}))
    names.append(db["trabajo_paginas"].create_index(
        [("trabajo_id", ASCENDING), ("numero", ASCENDING)], unique=True, name="uq_trabajo_paginas"))
    names.append(db["editores"].create_index("email", unique=True, name="uq_editores_email"))
    return names


def ensure_indexes() -> list[str]:
    """Crea los índices requeridos en TODAS las BDs del pool.

    - `$text` sobre `pages.texto_busqueda` + `titulo_busqueda` (plegados; título pesa 5)
    - índice simple sobre `pages.libro_id`
    - único sobre `pages.ref`
    - único sobre `books.libro_id`

    Migra limpiamente: elimina los índices de texto legados si existen.
    Las BDs caídas se omiten (reciben sus índices al volver y arrancar de nuevo).
    """
    names: list[str] = []
    for db in alive_dbs():
        names.extend(_ensure_indexes_db(db))
    return names
