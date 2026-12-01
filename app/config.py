"""Configuración de la aplicación.

Carga las variables de entorno con pydantic-settings desde el archivo `.env`.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Ajustes tipados leídos del entorno o del archivo `.env`."""

    model_config = SettingsConfigDict(
        env_ignore_empty=True,  # "KEY=" in .env means "use the default", not an empty value
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    mongodb_uri: str = "mongodb://localhost:27017"
    mongodb_db: str = "biblioteca"
    # Pool de BDs para repartir el catálogo: URIs separadas por coma (cada una
    # puede traer la BD en el path: "...clusterX.mongodb.net/edu_cloud_prod").
    # Vacío => solo mongodb_uri + mongodb_db. La primera URI es la primaria
    # (trabajos/editores); books/pages se reparten entre todas. Prefijo
    # `disabled:` en una entrada => se conserva pero no se usa.
    mongodb_uris: str = ""
    # Cupos por BD al escribir: se llena cada BD en orden hasta el tope y se
    # salta a la siguiente (la última absorbe el excedente). 0 = sin tope.
    db_capacidad_libros: int = 0  # máx. libros por BD
    # Máx. MB de datos (dbStats.dataSize) por BD; 450 ≈ margen bajo los 512MB
    # del tier gratis de Atlas. Sin cupos => siempre la primera BD viva.
    db_capacidad_mb: int = 450
    mistral_api_key: str = ""
    mistral_ocr_model: str = "mistral-ocr-latest"
    ocr_provider: str = "tesseract"  # tesseract | mistral | glm | luna (registry in services/ocr.py)
    ocr_langs: str = "spa+lat"  # Tesseract languages
    ocr_dpi: int = 300  # PDF page render resolution sent to image-only OCR providers
    glm_api_key: str = ""
    glm_ocr_model: str = "glm-ocr"
    glm_api_base_url: str = "https://api.z.ai/api/paas/v4"
    # Luna: API OpenAI-compatible (chat/completions con visión).
    luna_api_key: str = ""
    luna_ocr_model: str = "gpt-4o-mini"
    luna_api_base_url: str = "https://api.openai.com/v1"
    opendataloader_enabled: bool = True  # Java layout helper; false => PDFium only (Render free)
    media_root: str = "./_media"
    # Almacenamiento S3-compatible (R2 / SeaweedFS); vacío => backend local MEDIA_ROOT
    s3_endpoint_url: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_bucket: str = ""
    s3_public_base_url: str = ""  # vacío => URLs GET firmadas
    s3_region: str = "auto"
    s3_presign_endpoint_url: str = ""  # solo local (Docker): host que ve el navegador; vacío => S3_ENDPOINT_URL
    max_upload_bytes: int = 104_857_600  # 100 MiB por petición / subida
    max_file_bytes: int = 52_428_800  # 50 MiB por archivo (subidas firmadas)
    mongo_fail_fast: bool = False  # true => `ping` obligatorio a Mongo al arrancar (aborta si falla)
    worker_enabled: bool = True  # worker de la cola en el mismo proceso
    text_cleanup: bool = True  # quitar cabeceras/pies repetidos y guiones de fin de línea al armar el libro
    scan_preprocess: bool = True  # imágenes: EXIF, grises, contraste, enderezado y recorte antes del OCR
    page_image_dpi: int = 150  # resolución del render PDF -> PNG
    api_key: str = ""  # si está vacía, los endpoints de escritura no exigen auth (dev)
    auth_secret: str = ""  # HS256 secret shared with the PWA (bearer tokens); empty => no bearer auth
    admin_emails: str = ""  # bootstrap admins, comma separated (no DB row needed)
    trust_proxy_headers: bool = False  # trust X-Forwarded-For for rate limiting (true on Render)
    rate_limit_search_per_min: int = 120  # per client
    rate_limit_write_per_min: int = 20  # per client (uploads, edits, ingest)
    ingest_allowed_roots: str = ""  # absolute dirs for POST /ingest, comma separated; empty => disabled
    cors_origins: str = "http://localhost:3000,http://localhost:3010"  # orígenes permitidos, separados por coma
    meta_libros_periodo: int = 1000  # meta de libros del periodo para el panel (0 = sin meta)


@lru_cache
def get_settings() -> Settings:
    """Devuelve una instancia cacheada de `Settings`."""
    return Settings()
