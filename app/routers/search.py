"""Router de búsqueda full-text."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.ratelimit import limit_search
from app.models import SearchResponse
from app.services.search import search_pages

router = APIRouter(tags=["search"], dependencies=[Depends(limit_search)])


@router.get("/search", response_model=SearchResponse)
def search(
    q: str = Query(..., min_length=1, description="Término de búsqueda"),
    genero: str | None = None,
    autor: str | None = None,
    tipo_libro: str | None = Query(None, description="Filtra por tipo de libro (match exacto)."),
    iglesia_origen: str | None = Query(None, description="Filtra por iglesia de origen (match exacto)."),
    tema: str | None = Query(None, description="Filtra por tema (match exacto dentro del arreglo `temas`)."),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> SearchResponse:
    """Busca pasajes y devuelve hits rankeados con snippet."""
    total, resultados = search_pages(
        q,
        genero=genero,
        autor=autor,
        tipo_libro=tipo_libro,
        iglesia_origen=iglesia_origen,
        tema=tema,
        limit=limit,
        offset=offset,
    )
    return SearchResponse(total=total, resultados=resultados)
