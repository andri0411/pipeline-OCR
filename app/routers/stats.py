"""Estadísticas de digitalización para el panel del editor (`/editor/panel`)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.config import get_settings
from app.db import books_collections, jobs_collection, pages_collections
from app.security import require_editor

router = APIRouter(tags=["estadisticas"])

_ACTIVOS = ["esperando_subida", "pendiente", "procesando"]


@router.get("/estadisticas")
def estadisticas(editor: dict = Depends(require_editor)) -> dict:
    """Indicadores globales; `por_integrante` solo se calcula para admin."""
    jobs = jobs_collection()
    trabajos = {
        doc["_id"]: doc["count"]
        for doc in jobs.aggregate(
            [{"$group": {"_id": "$estado", "count": {"$sum": 1}}}]
        )
    }
    resultado = {
        "libros_digitalizados": sum(c.count_documents({}) for c in books_collections()),
        "paginas_procesadas": sum(c.count_documents({}) for c in pages_collections()),
        "trabajos": {
            "activos": sum(trabajos.get(e, 0) for e in _ACTIVOS),
            "completados": trabajos.get("completado", 0),
            "fallidos": trabajos.get("fallido", 0),
            "por_estado": trabajos,
        },
        "meta_libros": get_settings().meta_libros_periodo or None,
        "por_integrante": [],
    }
    if editor["rol"] != "admin":
        return resultado

    por_libro: dict = {}
    for coll in books_collections():
        for doc in coll.aggregate(
            [
                {"$match": {"creado_por": {"$type": "string"}}},
                {
                    "$group": {
                        "_id": "$creado_por",
                        "libros": {"$sum": 1},
                        "paginas": {"$sum": "$conteo_paginas"},
                    }
                },
            ]
        ):
            prev = por_libro.setdefault(doc["_id"], {"libros": 0, "paginas": 0})
            prev["libros"] += doc["libros"]
            prev["paginas"] += doc["paginas"]
    por_trabajo = {
        doc["_id"]: doc
        for doc in jobs.aggregate(
            [
                {"$match": {"creado_por": {"$type": "string"}}},
                {
                    "$group": {
                        "_id": "$creado_por",
                        "trabajos": {"$sum": 1},
                        "completados": {
                            "$sum": {"$cond": [{"$eq": ["$estado", "completado"]}, 1, 0]}
                        },
                        "activos": {
                            "$sum": {"$cond": [{"$in": ["$estado", _ACTIVOS]}, 1, 0]}
                        },
                        "fallidos": {
                            "$sum": {"$cond": [{"$eq": ["$estado", "fallido"]}, 1, 0]}
                        },
                    }
                },
            ]
        )
    }
    emails = sorted(set(por_libro) | set(por_trabajo))
    resultado["por_integrante"] = [
        {
            "email": email,
            "libros": por_libro.get(email, {}).get("libros", 0),
            "paginas": por_libro.get(email, {}).get("paginas", 0),
            "trabajos": por_trabajo.get(email, {}).get("trabajos", 0),
            "completados": por_trabajo.get(email, {}).get("completados", 0),
            "activos": por_trabajo.get(email, {}).get("activos", 0),
            "fallidos": por_trabajo.get(email, {}).get("fallidos", 0),
        }
        for email in emails
    ]
    return resultado
