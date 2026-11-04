"""Acceso a MongoDB.

Expone un cliente singleton perezoso, los accesos a las colecciones `books`
y `pages`, y el helper `ensure_indexes()`.
"""

from __future__ import annotations

from pymongo import ASCENDING, TEXT, MongoClient
from pymongo.collection import Collection
from pymongo.database import Database

from app.config import get_settings

_client: MongoClient | None = None


def get_client() -> MongoClient:
    """Devuelve el cliente de MongoDB (singleton perezoso)."""
    global _client
    if _client is None:
        settings = get_settings()
        _client = MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=3000)
    return _client


def get_db() -> Database:
    """Devuelve la base de datos configurada."""
    return get_client()[get_settings().mongodb_db]


def books_collection() -> Collection:
    """Colección `books`: documento de archivo/agregado."""
    return get_db()["books"]


def pages_collection() -> Collection:
    """Colección `pages`: proyección indexable para búsqueda."""
    return get_db()["pages"]


def jobs_collection() -> Collection:
    """Colección `trabajos`: cola de ingesta (ver `services/jobs.py`)."""
    return get_db()["trabajos"]


def job_pages_collection() -> Collection:
    """Colección `trabajo_paginas`: checkpoints por página de un trabajo."""
    return get_db()["trabajo_paginas"]


def editors_collection() -> Collection:
    """Colección `editores`: `{email, rol: editor|admin, creado}`."""
    return get_db()["editores"]


def ensure_indexes() -> list[str]:
    """Crea los índices requeridos y devuelve sus nombres.

    - `$text` sobre `pages.texto_busqueda` + `titulo_busqueda` (plegados; título pesa 5)
    - índice simple sobre `pages.libro_id`
    - único sobre `pages.ref`
    - único sobre `books.libro_id`

    Migra limpiamente: elimina los índices de texto legados si existen.
    """
    books = books_collection()
    pages = pages_collection()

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
    jobs = jobs_collection()
    names.append(jobs.create_index([("estado", ASCENDING), ("disponible_desde", ASCENDING)], name="ix_trabajos_pendientes"))
    names.append(jobs.create_index([("estado", ASCENDING), ("bloqueado_hasta", ASCENDING)], name="ix_trabajos_lease"))
    # Idempotencia: un trabajo por contenido (sha256 de los bytes, en orden).
    names.append(jobs.create_index("sha256", unique=True, name="uq_trabajos_sha256",
                                   partialFilterExpression={"sha256": {"$type": "string"}}))
    # Subidas abandonadas (nunca completadas) caducan a las 24 h.
    names.append(jobs.create_index("creado_en", name="ttl_trabajos_esperando_subida", expireAfterSeconds=86400,
                                   partialFilterExpression={"estado": "esperando_subida"}))
    names.append(job_pages_collection().create_index(
        [("trabajo_id", ASCENDING), ("numero", ASCENDING)], unique=True, name="uq_trabajo_paginas"))
    names.append(editors_collection().create_index("email", unique=True, name="uq_editores_email"))
    return names
