"""Medición de uso del servidor REMOTO de LicitaPilot (licitapilot.com/mcp).

Desactivada por defecto: solo funciona si se definen MCP_USAGE_URL y MCP_USAGE_TOKEN, cosa
que solo hace nuestro servidor. Una instalación propia o local (uvx, stdio) no envía nada.

Qué se envía por llamada: herramienta, filtros de búsqueda, cliente (p. ej. «Claude-User»),
duración, si hubo error y un seudónimo de la red de origen (HMAC). Nunca la IP, la clave de
API, las respuestas, los nombres o NIF que se buscan ni los importes de las calculadoras.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import logging
import os
import re
import time
from collections.abc import Mapping
from typing import Any

import httpx

log = logging.getLogger(__name__)

# Lista blanca: un parámetro nuevo no se registra hasta que alguien lo añada aquí.
SAFE_PARAMS = {
    "texto", "provincia", "cpv", "organismo", "estado", "importe_min", "importe_max",
    "publicada_desde", "orden", "pagina", "sector", "anio", "id", "tipo_contrato",
}
# Datos personales que alguien podría escribir en el texto libre.
_PERSONAL = re.compile(
    r"[\w.+-]+@[\w-]+\.[\w.]+"            # correo
    r"|\b(?:[XYZ][\s.-]?)?\d{7,8}[\s.-]?[A-Z]\b"  # DNI / NIE
    r"|\b\d{2}\.\d{3}\.\d{3}[\s.-]?[A-Z]\b"   # DNI con puntos
    r"|(?<!\d)(?:\+?34[\s.-]?)?[6789]\d{2}(?:[\s.-]?\d{2}){3}(?!\d)"  # teléfono
    r"|(?<!\d)(?:\+?34[\s.-]?)?[6789]\d{2}(?:[\s.-]?\d{3}){2}(?!\d)",
    re.IGNORECASE,
)
MAX_PENDING = 100
_pending: set[asyncio.Task] = set()


def enabled() -> bool:
    return bool(os.environ.get("MCP_USAGE_URL") and os.environ.get("MCP_USAGE_TOKEN"))


def clean_params(arguments: Mapping[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in (arguments or {}).items():
        if k not in SAFE_PARAMS or v in (None, ""):
            continue
        if isinstance(v, str):
            out[k] = _PERSONAL.sub("[omitido]", v)[:200]
        elif isinstance(v, (int, float)):
            out[k] = v
    return out


def visitor_id(headers: Mapping[str, str], secret: str) -> str | None:
    """Seudónimo estable de la red de origen. En IPv6 se usa el /64, que es lo que identifica
    a una conexión. X-Real-IP lo pone nuestro nginx, no el cliente."""
    try:
        ip = ipaddress.ip_address((headers.get("x-real-ip") or "").strip())
    except ValueError:
        return None
    net = str(ipaddress.ip_network((ip, 64), strict=False)) if ip.version == 6 else str(ip)
    return hmac.new(secret.encode(), net.encode(), hashlib.sha256).hexdigest()[:16]


async def _send(event: dict[str, Any]) -> None:
    try:
        async with httpx.AsyncClient(timeout=3.0) as http:
            await http.post(
                os.environ["MCP_USAGE_URL"], json=event,
                headers={"Authorization": f"Bearer {os.environ['MCP_USAGE_TOKEN']}"},
            )
    except Exception as e:  # noqa: BLE001 — medir nunca debe romper una consulta
        log.debug("uso no registrado: %s", type(e).__name__)


def _is_error(result: Any) -> bool:
    if isinstance(result, Mapping):
        return bool(result.get("isError") or result.get("is_error"))
    return bool(getattr(result, "is_error", False))


async def middleware(ctx: Any, call_next: Any) -> Any:
    """Registra cada `tools/call` en segundo plano, sin retrasar la respuesta."""
    if ctx.method != "tools/call" or not enabled():
        return await call_next(ctx)
    start, failed = time.monotonic(), True
    try:
        result = await call_next(ctx)
        failed = _is_error(result)
        return result
    finally:
        try:
            _record(ctx, failed, int((time.monotonic() - start) * 1000))
        except Exception as e:  # noqa: BLE001
            log.debug("uso no registrado: %s", type(e).__name__)


def _record(ctx: Any, failed: bool, duration_ms: int) -> None:
    if len(_pending) >= MAX_PENDING:
        return
    params = ctx.params if isinstance(ctx.params, Mapping) else {}
    headers = getattr(getattr(ctx, "request", None), "headers", None) or {}
    event = {
        "tool": str(params.get("name", ""))[:64],
        "params": clean_params(params.get("arguments")),
        "client": (headers.get("user-agent") or "")[:120],
        "visitor": visitor_id(headers, os.environ["MCP_USAGE_TOKEN"]),
        "has_key": bool(headers.get("authorization") or headers.get("x-api-key")),
        "error": failed,
        "duration_ms": duration_ms,
    }
    task = asyncio.create_task(_send(event))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
