"""Router de libros y páginas."""

from __future__ import annotations

import re
from pathlib import Path

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.config import get_settings
from app.db import (
    alive_dbs,
    books_collections,
    db_for_libro,
    job_pages_collection,
    jobs_collection,
    pages_collections,
)
from app.models import (
    BookListResponse,
    FacetValue,
    FacetsResponse,
    PageListResponse,
    PageResponse,
    PageSummary,
)
from app.ratelimit import limit_write
from app.security import require_editor
from app.services import ocr
from app.services import storage as storage_service
from app.services.storage import LocalStorage, get_storage, media_url
from app.services.text import fold_text, make_diacritic_insensitive_pattern
from app.services.locator import locate_matches

router = APIRouter(tags=["books"])

# Un `libro_id` nunca debe poder salir del media root ni resolver a otra ruta.
_SAFE_LIBRO_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _facet_pipeline(field: str) -> list[dict]:
    """Etapas de agregación que cuentan libros por un campo de metadatos."""
    return [
        {"$match": {field: {"$exists": True, "$nin": [None, ""]}}},
        {"$group": {"_id": f"${field}", "count": {"$sum": 1}}},
        {"$sort": {"count": -1, "_id": 1}},
    ]


@router.get("/books", response_model=BookListResponse)
def list_books(
    q: str | None = Query(
        None, max_length=300,
        description="Busca en título y autor (contiene, insensible a mayúsculas/diacríticos).",
    ),
    genero: str | None = Query(None, description="Filtra por género (match exacto)."),
    autor: str | None = Query(
        None, description="Filtra por autor (contiene, insensible a mayúsculas/diacríticos)."
    ),
    tipo_libro: str | None = Query(None, description="Filtra por tipo de libro (match exacto)."),
    iglesia_origen: str | None = Query(None, description="Filtra por iglesia de origen (match exacto)."),
    tema: str | None = Query(None, description="Filtra por tema (match exacto dentro del arreglo `temas`)."),
    anio_desde: int | None = Query(None, ge=0, le=3000, description="Año de publicación mínimo."),
    anio_hasta: int | None = Query(None, ge=0, le=3000, description="Año de publicación máximo."),
    capitulo_numero: int | None = Query(None, ge=1, description="Libros con un capítulo de este número."),
    capitulo_titulo: str | None = Query(
        None, description="Contiene en el título del capítulo (insensible a mayúsculas/diacríticos)."
    ),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> BookListResponse:
    """Lista los metadatos de los libros (sin texto de páginas).

    `capitulo_numero`/`capitulo_titulo` se combinan con `$elemMatch` sobre el
    arreglo `capitulos`: ambas condiciones deben cumplirse en el MISMO capítulo.
    """
    filters: dict = {}
    if q:
        patron = {"$regex": make_diacritic_insensitive_pattern(q), "$options": "i"}
        filters["$or"] = [
            {"metadatos.titulo": patron},
            {"metadatos.autor": patron},
            {"metadatos.autor_normalizado": patron},
        ]
    if genero:
        filters["metadatos.genero"] = genero
    if tipo_libro:
        filters["metadatos.tipo_libro"] = tipo_libro
    if iglesia_origen:
        filters["metadatos.iglesia_origen"] = iglesia_origen
    if tema:
        filters["metadatos.temas"] = tema
    if anio_desde is not None or anio_hasta is not None:
        rango: dict = {}
        if anio_desde is not None:
            rango["$gte"] = anio_desde
        if anio_hasta is not None:
            rango["$lte"] = anio_hasta
        filters["metadatos.anio_publicacion"] = rango
    capitulo_match: dict = {}
    if capitulo_numero is not None:
        capitulo_match["numero"] = capitulo_numero
    if capitulo_titulo:
        capitulo_match["titulo"] = {
            "$regex": make_diacritic_insensitive_pattern(capitulo_titulo),
            "$options": "i",
        }
    if capitulo_match:
        filters["capitulos"] = {"$elemMatch": capitulo_match}
    if autor:
        # `autor_normalizado` no siempre existe (metadatos importados solo con
        # `autor`); se matchean ambos. `$and` evita pisar el `$or` de `q`.
        patron = {"$regex": make_diacritic_insensitive_pattern(autor), "$options": "i"}
        filters.setdefault("$and", []).append(
            {"$or": [{"metadatos.autor": patron}, {"metadatos.autor_normalizado": patron}]}
        )
    # El catálogo se reparte entre las BDs del pool: orden "concat" (primero
    # los libros de la BD 1, luego la 2, ...) con el `offset` repartido.
    projection = {"paginas": 0}
    colls = books_collections()
    counts = [c.count_documents(filters) for c in colls]
    total = sum(counts)
    resultados: list[dict] = []
    remaining = offset
    for coll, count in zip(colls, counts):
        if len(resultados) >= limit:
            break
        if remaining >= count:
            remaining -= count
            continue
        for doc in coll.find(filters, projection).skip(remaining).limit(limit - len(resultados)):
            doc.pop("_id", None)
            resultados.append(doc)
        remaining = 0
    # Portada = imagen de la página 1 (una query por BD para toda la página).
    ids = [d["libro_id"] for d in resultados]
    portadas: dict = {}
    for pages in pages_collections():
        for p in pages.find(
            {"libro_id": {"$in": ids}, "numero": 1},
            {"libro_id": 1, "imagen_url": 1},
        ):
            portadas[p["libro_id"]] = media_url(p.get("imagen_url"))
    for doc in resultados:
        doc["portada_url"] = portadas.get(doc["libro_id"])
    return BookListResponse(total=total, resultados=resultados)


@router.get("/facets", response_model=FacetsResponse)
def facets() -> FacetsResponse:
    """Facetas de los filtros de la UI (conteo de libros por metadato)."""
    pipeline = [
        {
            "$facet": {
                "generos": _facet_pipeline("metadatos.genero"),
                "autores": [
                    # `autor_normalizado` falta en metadatos importados: cae a `autor`.
                    {"$set": {"_autor": {"$ifNull": ["$metadatos.autor_normalizado", "$metadatos.autor"]}}},
                    *_facet_pipeline("_autor"),
                ],
                "tipos_libro": _facet_pipeline("metadatos.tipo_libro"),
                "iglesias_origen": _facet_pipeline("metadatos.iglesia_origen"),
                "temas": [
                    {"$unwind": "$metadatos.temas"},
                    *_facet_pipeline("metadatos.temas"),
                ],
                "anios": [
                    {
                        "$match": {
                            "metadatos.anio_publicacion": {"$type": "int"}
                        }
                    },
                    {
                        "$group": {
                            "_id": None,
                            "min": {"$min": "$metadatos.anio_publicacion"},
                            "max": {"$max": "$metadatos.anio_publicacion"},
                        }
                    },
                ],
            }
        }
    ]
    # Mismo pipeline por BD: se suman los conteos por valor (`anios` combina
    # min/max globales).
    block: dict = {}
    for coll in books_collections():
        part = next(iter(coll.aggregate(pipeline)), {})
        for name, docs in part.items():
            if name == "anios":
                block.setdefault("anios", []).extend(docs)
                continue
            merged = {d["_id"]: d["count"] for d in block.get(name, [])}
            for d in docs:
                merged[d["_id"]] = merged.get(d["_id"], 0) + d["count"]
            block[name] = [{"_id": k, "count": v} for k, v in merged.items()]

    def facet_values(name: str) -> list[FacetValue]:
        docs = sorted(
            block.get(name, []),
            key=lambda d: (-d["count"], d["_id"] if d["_id"] is not None else ""),
        )
        return [
            FacetValue(valor=doc["_id"], count=doc["count"])
            for doc in docs
            if doc["_id"] is not None
        ]

    anios = block.get("anios") or []
    return FacetsResponse(
        generos=facet_values("generos"),
        autores=facet_values("autores"),
        tipos_libro=facet_values("tipos_libro"),
        iglesias_origen=facet_values("iglesias_origen"),
        temas=facet_values("temas"),
        anio_min=min((a["min"] for a in anios), default=None),
        anio_max=max((a["max"] for a in anios), default=None),
    )


@router.get("/books/{libro_id}/paginas", response_model=PageListResponse)
def list_pages(
    libro_id: str,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> PageListResponse:
    """Índice de páginas del libro (sin texto), para armar el lector."""
    db = db_for_libro(libro_id)
    if db is None:
        raise HTTPException(status_code=404, detail=f"Libro no encontrado: {libro_id}")

    pages = db["pages"]
    filtro = {"libro_id": libro_id}
    total = pages.count_documents(filtro)
    projection = {
        "_id": 0,
        "numero": 1,
        "ref": 1,
        "capitulo_numero": 1,
        "conteo_palabras": 1,
        "imagen_url": 1,
    }
    cursor = pages.find(filtro, projection).sort("numero", 1).skip(offset).limit(limit)
    return PageListResponse(
        total=total,
        resultados=[PageSummary(**{**doc, "imagen_url": media_url(doc.get("imagen_url"))}) for doc in cursor],
    )


@router.get("/books/{libro_id}")
def get_book(libro_id: str) -> dict:
    """Devuelve metadatos y capítulos de un libro (sin texto de páginas)."""
    db = db_for_libro(libro_id)
    doc = db["books"].find_one({"libro_id": libro_id}, {"paginas": 0}) if db is not None else None
    if not doc:
        raise HTTPException(status_code=404, detail=f"Libro no encontrado: {libro_id}")
    doc.pop("_id", None)
    return doc


@router.get("/ref/{libro_id}/pagina/{numero}", response_model=PageResponse)
def get_page(libro_id: str, numero: int, q: str | None = Query(None, max_length=500, description="Localización literal: términos independientes o frases entre comillas dobles.")) -> PageResponse:
    """Devuelve el texto de una página y las refs anterior/siguiente."""
    ref = f"{libro_id}/pagina/{numero}"
    pages = next(
        (p for p in pages_collections() if p.find_one({"ref": ref}, {"_id": 1})),
        None,
    )
    doc = pages.find_one({"ref": ref}) if pages is not None else None
    if not doc:
        raise HTTPException(status_code=404, detail=f"Página no encontrada: {ref}")

    anterior = f"{libro_id}/pagina/{numero - 1}"
    siguiente = f"{libro_id}/pagina/{numero + 1}"
    ref_anterior = anterior if pages.find_one({"ref": anterior}, {"ref": 1}) else None
    ref_siguiente = siguiente if pages.find_one({"ref": siguiente}, {"ref": 1}) else None
    matches, truncated = locate_matches(doc, q) if isinstance(q, str) and q else ([], False)

    return PageResponse(
        libro_id=libro_id,
        ref=ref,
        numero=doc.get("numero", numero),
        capitulo_numero=doc.get("capitulo_numero"),
        texto=doc.get("texto", ""),
        conteo_palabras=doc.get("conteo_palabras", 0),
        conteo_caracteres=doc.get("conteo_caracteres", 0),
        imagen_url=media_url(doc.get("imagen_url")),
        imagen_ancho=doc.get("imagen_ancho"),
        imagen_alto=doc.get("imagen_alto"),
        bloques=doc.get("bloques") or [],
        figuras=[{**f, "imagen_url": media_url(f.get("imagen_url"))} for f in doc.get("figuras") or []],
        lectura=doc.get("lectura") or [],
        ref_anterior=ref_anterior,
        ref_siguiente=ref_siguiente,
        motor=doc.get("motor"),
        coincidencias=matches,
        coincidencias_truncadas=truncated,
        advertencia_localizacion=doc.get("advertencia_localizacion"),
    )


@router.get("/pages/{libro_id}/pagina/{numero}/imagen")
def get_page_image(libro_id: str, numero: int) -> Response:
    """Devuelve la imagen (PNG) de la página o 404 si no existe."""
    if not _SAFE_LIBRO_ID.match(libro_id):
        raise HTTPException(status_code=400, detail=f"libro_id inválido: {libro_id}")
    if numero < 1:
        raise HTTPException(status_code=400, detail=f"numero inválido: {numero}")

    ref = f"{libro_id}/pagina/{numero}"
    doc = next(
        (d for p in pages_collections() if (d := p.find_one({"ref": ref}, {"imagen_url": 1}))),
        None,
    )
    imagen_url = doc.get("imagen_url") if doc else None
    if not imagen_url:
        raise HTTPException(status_code=404, detail=f"Imagen no encontrada: {ref}")

    relative = imagen_url.removeprefix("/media/").lstrip("/")
    storage = get_storage()
    if not isinstance(storage, LocalStorage):
        return RedirectResponse(storage.url(relative))

    # Defensa en profundidad: resolver contra MEDIA_ROOT y exigir contención.
    root = Path(get_settings().media_root).resolve()
    resolved = (root / relative).resolve()
    if resolved != root and not resolved.is_relative_to(root):
        raise HTTPException(status_code=404, detail=f"Imagen no encontrada: {ref}")

    try:
        path = storage.path(relative)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=f"Imagen no encontrada: {ref}") from exc

    if not path.exists():
        raise HTTPException(status_code=404, detail=f"Imagen no encontrada en disco: {relative}")

    return FileResponse(path, media_type="image/png", filename=f"{numero}.png")


# --------------------------------------------------------------------------
# Editor management (PATCH / DELETE / reprocesar)
# --------------------------------------------------------------------------
class LibroPatch(BaseModel):
    """Editable `metadatos` fields; unknown fields are rejected.

    Every field is optional (PATCH). `titulo`, `idioma` and `temas` may be
    omitted but not set to null; `update_book` enforces that with a 422.
    """

    model_config = ConfigDict(extra="forbid")

    titulo: Optional[str] = Field(None, min_length=1, max_length=500)
    subtitulo: Optional[str] = Field(None, max_length=500)
    autor: Optional[str] = Field(None, max_length=300)
    autor_normalizado: Optional[str] = Field(None, max_length=300)
    editorial: Optional[str] = Field(None, max_length=300)
    anio_publicacion: Optional[int] = Field(None, ge=0, le=3000)
    idioma: Optional[str] = Field(None, min_length=2, max_length=10)
    genero: Optional[str] = Field(None, max_length=100)
    tipo_libro: Optional[str] = Field(None, max_length=100)
    iglesia_origen: Optional[str] = Field(None, max_length=200)
    tradicion: Optional[str] = Field(None, max_length=100)
    isbn: Optional[str] = Field(None, max_length=20)
    temas: Optional[list[str]] = Field(None, max_length=50)
    descripcion: Optional[str] = Field(None, max_length=5000)


# Fields denormalized onto every `pages` row (see `ingest.build_page_projection`).
_PAGE_FIELDS = ("titulo", "autor", "genero", "autor_normalizado", "tipo_libro", "iglesia_origen", "temas")
_ACTIVE = ("esperando_subida", "pendiente", "procesando")


def _safe_id(libro_id: str) -> str:
    if not _SAFE_LIBRO_ID.match(libro_id):
        raise HTTPException(status_code=400, detail=f"libro_id inválido: {libro_id}")
    return libro_id


@router.patch("/books/{libro_id}", dependencies=[Depends(limit_write), Depends(require_editor)])
def update_book(libro_id: str, payload: LibroPatch) -> dict:
    """Edit metadata; `titulo`/`idioma`/`temas` cannot be null."""
    changes = payload.model_dump(exclude_unset=True)
    for required in ("titulo", "idioma", "temas"):
        if required in changes and changes[required] is None:
            raise HTTPException(status_code=422, detail=f"{required} no puede ser null.")
    db = db_for_libro(libro_id)
    if db is None:
        raise HTTPException(status_code=404, detail=f"Libro no encontrado: {libro_id}")
    if changes:
        db["books"].update_one({"libro_id": libro_id}, {"$set": {
            **{f"metadatos.{k}": v for k, v in changes.items()}, "actualizado_en": datetime.now(timezone.utc)}})
        page_changes = {k: v for k, v in changes.items() if k in _PAGE_FIELDS}
        if "titulo" in page_changes:
            page_changes["titulo_busqueda"] = fold_text(page_changes["titulo"])
        if page_changes:
            db["pages"].update_many({"libro_id": libro_id}, {"$set": page_changes})
    return get_book(libro_id)


@router.delete("/books/{libro_id}", status_code=204, dependencies=[Depends(limit_write), Depends(require_editor)])
def delete_book(libro_id: str) -> Response:
    """Delete the book, its pages, its jobs + checkpoints and its media prefix. Idempotent."""
    _safe_id(libro_id)
    job_ids = [j["_id"] for j in jobs_collection().find({"libro_id": libro_id}, {"_id": 1})]
    job_pages_collection().delete_many({"trabajo_id": {"$in": job_ids}})
    jobs_collection().delete_many({"_id": {"$in": job_ids}})
    for db in alive_dbs():
        db["pages"].delete_many({"libro_id": libro_id})
        db["books"].delete_one({"libro_id": libro_id})
    storage_service.get_storage().delete_prefix(f"{libro_id}/")
    return Response(status_code=204)


class ReprocesarRequest(BaseModel):
    ocr_proveedor: str | None = None  # None => OCR_PROVIDER

    @field_validator("ocr_proveedor")
    @classmethod
    def _known_provider(cls, value: str | None) -> str | None:
        return ocr.validate_provider(value)


@router.post("/books/{libro_id}/reprocesar", status_code=202, dependencies=[Depends(limit_write), Depends(require_editor)])
def reprocess_book(libro_id: str, payload: ReprocesarRequest | None = None) -> dict:
    """Requeue the book's ingest job from its stored originals, keeping edited metadata."""
    db = db_for_libro(libro_id)
    book = db["books"].find_one({"libro_id": libro_id}, {"metadatos": 1}) if db is not None else None
    if not book:
        raise HTTPException(status_code=404, detail=f"Libro no encontrado: {libro_id}")
    job = jobs_collection().find_one({"libro_id": libro_id}, sort=[("creado_en", -1)])
    if job is None:
        # ponytail: books ingested before the job queue have no job; re-upload them instead.
        raise HTTPException(status_code=409, detail="El libro no tiene originales en la cola; vuelve a subirlo.")
    now = datetime.now(timezone.utc)
    result = jobs_collection().update_one(
        {"_id": job["_id"], "estado": {"$nin": list(_ACTIVE)}},
        {"$set": {"estado": "pendiente", "intentos": 0, "error": None, "worker_id": None,
                  "bloqueado_hasta": None, "disponible_desde": now, "actualizado_en": now,
                  "metadatos": book.get("metadatos") or {},
                  "ocr_proveedor": payload.ocr_proveedor if payload else None,
                  "progreso": {"paginas_hechas": 0, "paginas_total": None}}},
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=409, detail="Ya hay un procesamiento activo para este libro.")
    job_pages_collection().delete_many({"trabajo_id": job["_id"]})
    return {"trabajo_id": str(job["_id"]), "estado": "pendiente"}
