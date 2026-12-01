"""Luna provider (API OpenAI-compatible `POST {LUNA_API_BASE_URL}/chat/completions`).

Mismo patrón que el extractor de Financiera_SAS: el modelo recibe la página
como `image_url` data URI en base64 y devuelve el texto en
`choices[0].message.content`. Los modelos de chat no devuelven cajas, así que
`bloques` queda vacío (precisión de ubicación: ninguna).
"""

from __future__ import annotations

import base64

import httpx

from app.config import get_settings
from app.services.ocr import OcrPage, OcrRetryableError, raise_for_http

NAME = "luna"
_transport: httpx.BaseTransport | None = None  # tests inject httpx.MockTransport

_PROMPT = (
    "Transcribe exactamente todo el texto legible de esta página de libro, "
    "respetando el orden de lectura y los saltos de línea. "
    "Devuelve únicamente el texto transcrito, sin comentarios ni formato markdown."
)


def missing_config() -> str | None:
    return None if get_settings().luna_api_key else "LUNA_API_KEY no está configurada"


def ocr_image(data: bytes, mime: str) -> OcrPage:
    settings = get_settings()
    body = {
        "model": settings.luna_ocr_model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _PROMPT},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
                        },
                    },
                ],
            }
        ],
        "max_tokens": 4096,
    }
    try:
        with httpx.Client(transport=_transport, timeout=httpx.Timeout(120, connect=10)) as client:
            response = client.post(
                f"{settings.luna_api_base_url.rstrip('/')}/chat/completions",
                json=body,
                headers={"Authorization": f"Bearer {settings.luna_api_key}"},
            )
    except httpx.HTTPError as exc:
        raise OcrRetryableError(f"luna: {exc}") from exc
    if response.status_code != 200:
        raise_for_http(NAME, response.status_code, response.headers, response.text[:500])
    try:
        payload = response.json()
        texto = (payload["choices"][0]["message"].get("content") or "").strip()
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise OcrRetryableError("luna: malformed response payload") from exc
    return OcrPage(numero=None, texto=texto, confianza=None, motor=NAME,
                   modelo=settings.luna_ocr_model, bloques=[])
