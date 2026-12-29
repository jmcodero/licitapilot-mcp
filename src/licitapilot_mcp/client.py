"""Cliente HTTP mínimo contra la API de LicitaPilot.

- Datos públicos: `/api/public/*` (sin clave), los mismos que muestra licitapilot.com.
- Datos de cuenta: `/api/v1/*` con la clave `lp_live_…` del propio usuario.

La clave NUNCA se guarda ni se registra: llega por la variable de entorno
`LICITAPILOT_API_KEY` (modo local) o por la cabecera `Authorization` de cada
petición (modo remoto) y solo se reenvía a la API de LicitaPilot.
"""
from __future__ import annotations

import os
from typing import Any

import httpx

from . import __version__

DEFAULT_BASE_URL = "https://licitapilot.com/api"
SITE_URL = "https://licitapilot.com"


class LicitaPilotError(Exception):
    """Error devuelto por la API, con un mensaje apto para mostrar al usuario."""


class AuthRequired(LicitaPilotError):
    pass


def base_url() -> str:
    return os.environ.get("LICITAPILOT_API_URL", DEFAULT_BASE_URL).rstrip("/")


def env_api_key() -> str | None:
    key = os.environ.get("LICITAPILOT_API_KEY", "").strip()
    return key or None


class Client:
    def __init__(self, api_key: str | None = None, timeout: float = 30.0):
        self._api_key = api_key
        self._http = httpx.AsyncClient(
            base_url=base_url(),
            timeout=timeout,
            headers={"User-Agent": f"licitapilot-mcp/{__version__}", "Accept": "application/json"},
        )

    async def __aenter__(self) -> Client:  # noqa: PYI034
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    async def public(self, path: str, **params: Any) -> Any:
        return await self._get(f"/public{path}", params)

    async def v1(self, path: str, **params: Any) -> Any:
        if not self._api_key:
            raise AuthRequired(
                "Esta herramienta lee las licitaciones que encajan con tu empresa y necesita una clave de "
                "API, incluida desde el plan Profesional. Se puede probar gratis 7 días, sin tarjeta: "
                f"crea la cuenta en {SITE_URL}/register?origen=conector-ia&utm_source=mcp, añade una alerta, "
                f"activa la prueba y crea la clave en {SITE_URL}/app/cuenta. Después configúrala como "
                "cabecera Authorization: Bearer <clave> o como LICITAPILOT_API_KEY."
            )
        return await self._get(f"/v1{path}", params, auth=True)

    async def _get(self, path: str, params: dict, auth: bool = False) -> Any:
        clean = {k: v for k, v in params.items() if v is not None and v != ""}
        headers = {"Authorization": f"Bearer {self._api_key}"} if auth else None
        try:
            r = await self._http.get(path, params=clean, headers=headers)
        except httpx.HTTPError as e:
            raise LicitaPilotError(f"No se pudo conectar con LicitaPilot: {type(e).__name__}") from None
        if r.status_code == 404:
            raise LicitaPilotError("No encontrado en LicitaPilot.")
        if r.status_code in (401, 403):
            raise AuthRequired("La clave de API no es válida o tu plan no incluye acceso a la API.")
        if r.status_code == 429:
            raise LicitaPilotError("Demasiadas peticiones; espera unos segundos y vuelve a intentarlo.")
        if r.status_code >= 400:
            raise LicitaPilotError(f"La API de LicitaPilot respondió con error {r.status_code}.")
        return r.json()
