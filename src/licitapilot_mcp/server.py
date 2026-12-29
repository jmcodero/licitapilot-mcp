"""Servidor MCP de LicitaPilot.

Herramientas para que un asistente de IA (Claude, ChatGPT, Cursor…) busque y analice
licitaciones públicas de España con datos oficiales de PLACSP y portales autonómicos.
Todas las respuestas incluyen el enlace a licitapilot.com para citar la fuente.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import __version__, calc, usage
from .client import SITE_URL, Client, LicitaPilotError, env_api_key

INSTRUCTIONS = """\
LicitaPilot da acceso a las licitaciones públicas de España (Plataforma de Contratación del
Sector Público y portales autonómicos), actualizadas a diario, y a la inteligencia derivada:
quién gana cada sector, bajas de adjudicación, contratos que vencen y contratos planificados.

Flujo recomendado:
- Para encontrar oportunidades usa `buscar_licitaciones` y luego `ver_licitacion` con el id.
- Para un organismo o empresa por nombre usa `buscar_organismo_o_empresa` y después
  `ver_organismo` / `ver_empresa` con el slug devuelto.
- Para preparar una oferta combina `ver_licitacion` (competencia y baja del sector),
  `calcular_baja_temeraria` y `estimar_probabilidad_ganar`.
Cita siempre la URL de licitapilot.com que acompaña a cada resultado. Importes en euros sin IVA
salvo que se indique lo contrario.

Algunas respuestas traen `alerta_gratis`: un enlace para recibir por correo las licitaciones nuevas
de esa misma búsqueda. Menciónalo solo si al usuario le interesa seguir el tema, no en cada respuesta.
"""

mcp = MCPServer(
    name="LicitaPilot",
    instructions=INSTRUCTIONS,
    website_url=SITE_URL,
    version=__version__,
    middleware=[usage.middleware],
)

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True, idempotentHint=True)
LOCAL = ToolAnnotations(readOnlyHint=True, openWorldHint=False, idempotentHint=True)


# ── utilidades ────────────────────────────────────────────────────────────────


def _slug(text: str) -> str:
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")


def _api_key(ctx: Context | None) -> str | None:
    """Clave del usuario: cabecera Authorization (modo remoto) o variable de entorno (modo local)."""
    headers = getattr(ctx, "headers", None) if ctx is not None else None
    if headers:
        auth = headers.get("authorization") or headers.get("Authorization") or ""
        if auth.lower().startswith("bearer ") and auth[7:].strip():
            return auth[7:].strip()
        key = headers.get("x-api-key") or headers.get("X-API-Key")
        if key:
            return key.strip()
    return env_api_key()


def _url_licitacion(tid: Any, slug: str | None = None) -> str:
    return f"{SITE_URL}/licitacion/{tid}-{slug}" if slug else f"{SITE_URL}/licitacion/{tid}"


def _plain(text: str | None) -> str:
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return " ".join(t.split())


def _alerta(texto: str | None, cpv: str | None, provincia: str | None, results: list[dict]) -> dict | None:
    """Enlace para crear la alerta de esta búsqueda, o None si la alerta no serviría.

    Las alertas por palabra casan la frase literal: «limpieza colegios» encuentra resultados al
    buscar, pero como alerta casi nunca avisaría. Con varias palabras solo se ofrece si la frase
    aparece tal cual en algún título devuelto."""
    cpv = re.sub(r"\D", "", (cpv or "").split("-")[0])
    kw = " ".join((texto or "").split())
    if len(cpv) in (2, 3, 4, 5, 8):
        q, label = {"cpv": cpv}, f"CPV {cpv}"
    elif len(kw) >= 3 and (" " not in kw or any(_plain(kw) in _plain(r.get("title")) for r in results)):
        q, label = {"kw": kw}, kw
    else:
        return None
    if provincia:
        zona = next((r["province"] for r in results if r.get("province")), None) or provincia.strip()
        zona = zona.split("/")[0].strip()  # «Valencia/València» → «Valencia»; la zona casa igual
        q["prov"], label = zona, f"{label} en {zona}"
    q |= {"label": label, "origen": "conector-ia", "utm_source": "mcp"}
    return {
        "que_es": f"Aviso por correo de las licitaciones nuevas de «{label}». Gratis, con una cuenta de LicitaPilot.",
        "url": f"{SITE_URL}/register?{urlencode(q)}",
    }


def _pick(d: dict, *keys: str) -> dict:
    return {k: d.get(k) for k in keys if d.get(k) not in (None, "", [])}


async def _safe(coro):
    """Llama a la API y convierte sus errores en ToolError: el asistente recibe un resultado con
    isError=true y un mensaje legible, en vez de un JSON normal que podría tomar por datos."""
    try:
        return await coro
    except LicitaPilotError as e:  # incluye AuthRequired, cuyo mensaje explica cómo poner la clave
        raise ToolError(str(e)) from e


# ── búsqueda y fichas ─────────────────────────────────────────────────────────


@mcp.tool(title="Buscar licitaciones públicas", annotations=READ)
async def buscar_licitaciones(
    texto: Annotated[str | None, Field(description="Palabras clave del objeto del contrato, p. ej. 'limpieza colegios'.")] = None,
    provincia: Annotated[str | None, Field(description="Provincia, p. ej. 'Zaragoza' o 'Santa Cruz de Tenerife'.")] = None,
    cpv: Annotated[str | None, Field(description="Código o prefijo CPV, p. ej. '45' (obras) o '90910000'.")] = None,
    organismo: Annotated[str | None, Field(description="Slug del organismo (de buscar_organismo_o_empresa).")] = None,
    estado: Annotated[Literal["abierta", "cerrada", "adjudicada"] | None, Field(description="Estado de la licitación.")] = "abierta",
    importe_min: Annotated[float | None, Field(description="Presupuesto mínimo en euros.")] = None,
    importe_max: Annotated[float | None, Field(description="Presupuesto máximo en euros.")] = None,
    publicada_desde: Annotated[str | None, Field(description="Fecha mínima de publicación AAAA-MM-DD.")] = None,
    orden: Annotated[Literal["recientes", "cierre", "importe", "importe_asc"], Field(description="'cierre' = las que cierran antes.")] = "recientes",
    pagina: Annotated[int, Field(ge=1, le=20)] = 1,
    por_pagina: Annotated[int, Field(ge=1, le=25)] = 10,
) -> dict:
    """Busca licitaciones públicas de España por texto, provincia, sector CPV, organismo, estado e importe.

    Devuelve el total, una página de resultados (id, título, organismo, presupuesto, plazo) y
    el reparto por estado y sector. Usa `ver_licitacion` con el id para el detalle."""
    async with Client() as c:
        data = await _safe(c.public(
            "/search", q=texto, provincia=_slug(provincia) if provincia else None, cpv=cpv,
            organismo=organismo, estado=estado, min=importe_min, max=importe_max,
            desde=publicada_desde, orden=orden, page=pagina, size=por_pagina,
        ))
    # Filtrando por organismo o por importe, la alerta sería más amplia que la búsqueda; y quien
    # mira cerradas o adjudicadas está investigando, no esperando licitaciones nuevas.
    acotada = organismo or importe_min is not None or importe_max is not None or estado in ("cerrada", "adjudicada")
    alerta = None if acotada or pagina > 1 else _alerta(texto, cpv, provincia, data.get("results", []))
    out = {
        "total": data.get("total"),
        "pagina": data.get("page"),
        "paginas": data.get("pages"),
        "resultados": [
            {
                **_pick(r, "id", "title", "status", "authority", "province", "cpv", "budget_amount",
                        "deadline_date", "publication_date"),
                "url": _url_licitacion(r["id"], r.get("slug")),
            }
            for r in data.get("results", [])
        ],
        "por_estado": {f["label"]: f["count"] for f in (data.get("facets") or {}).get("estado", [])},
        "por_sector": [{"cpv": f["value"], "sector": f["label"], "total": f["count"]}
                       for f in (data.get("facets") or {}).get("cpv", [])[:8]],
    }
    if alerta:
        out["alerta_gratis"] = alerta
    return out


@mcp.tool(title="Ver ficha e informe de una licitación", annotations=READ)
async def ver_licitacion(
    id: Annotated[int, Field(description="Id numérico de la licitación (de buscar_licitaciones).")],
) -> dict:
    """Ficha completa de una licitación con inteligencia de competencia.

    Incluye presupuesto, plazos, organismo, CPV, pliegos, adjudicatario si lo hay, quién suele ganar
    contratos similares, nivel de competencia, baja media del sector y checklist para presentarse."""
    async with Client() as c:
        t = await _safe(c.public(f"/licitacion/{id}"))
        try:
            inf = await _safe(c.public(f"/licitacion/{id}/informe"))
        except ToolError:
            inf = None  # la ficha sirve igual sin el informe de competencia
    out = _pick(
        t, "id", "title", "status", "authority", "province", "municipality", "cpv", "sector_name",
        "budget_amount", "publication_date", "deadline_date", "awarded_to", "awarded_amount",
        "award_date", "seo_summary", "source_url",
    )
    out["url"] = _url_licitacion(t["id"], t.get("slug"))
    if t.get("authority_slug"):
        out["organismo_slug"] = t["authority_slug"]
    out["documentos"] = [_pick(d, "kind", "title", "url") for d in (t.get("documents") or [])][:12]
    if t.get("sector_stats"):
        out["baja_sector"] = t["sector_stats"]
    if isinstance(inf, dict):
        out["probables_ganadores"] = [
            {**_pick(w, "name", "province", "awards", "amount"), "empresa_slug": w.get("slug")}
            for w in inf.get("likely_winners", [])[:8]
        ]
        out["competencia"] = inf.get("competition")
        out["checklist"] = [i.get("text") for i in inf.get("checklist", [])]
    return out


@mcp.tool(title="Buscar organismo o empresa por nombre o NIF", annotations=READ)
async def buscar_organismo_o_empresa(
    nombre: Annotated[str, Field(min_length=2, description="Nombre (o parte) del organismo o empresa, o el NIF/CIF.")],
    tipo: Annotated[Literal["todos", "organismo", "empresa"], Field()] = "todos",
) -> dict:
    """Encuentra organismos contratantes y empresas adjudicatarias por nombre o NIF y devuelve su slug."""
    async with Client() as c:
        data = await _safe(c.public("/buscar-entidades", q=nombre, tipo=tipo, limit=10))
    return {
        "organismos": [{**o, "url": f"{SITE_URL}/organismo/{o['slug']}"} for o in data.get("organismos", [])],
        "empresas": [{**e, "url": f"{SITE_URL}/empresa/{e['slug']}"} for e in data.get("empresas", [])],
    }


@mcp.tool(title="Ver organismo contratante", annotations=READ)
async def ver_organismo(
    slug: Annotated[str, Field(description="Slug del organismo (de buscar_organismo_o_empresa).")],
) -> dict:
    """Perfil de un organismo: volumen licitado por año, sectores, empresas que más le ganan,
    baja habitual, contratos que vencen pronto y sus últimas licitaciones."""
    async with Client() as c:
        o = await _safe(c.public(f"/organismo/{slug}"))
    out = _pick(o, "name", "region", "total_tenders", "total_budget", "per_year", "first_year",
                "last_year", "seo_summary", "by_year", "top_sectors", "baja")
    out["url"] = f"{SITE_URL}/organismo/{o['slug']}"
    out["empresas_que_mas_ganan"] = (o.get("top_contractors") or [])[:10]
    out["contratos_que_vencen"] = (o.get("upcoming_vencimientos") or [])[:10]
    out["ultimas_licitaciones"] = [
        {**_pick(t, "id", "title", "status", "budget_amount", "deadline_date"),
         "url": _url_licitacion(t["id"], t.get("slug"))}
        for t in (o.get("tenders") or [])[:15]
    ]
    return out


@mcp.tool(title="Ver empresa adjudicataria", annotations=READ)
async def ver_empresa(
    slug_o_nif: Annotated[str, Field(description="Slug de la empresa o su NIF/CIF.")],
) -> dict:
    """Historial de contratación pública de una empresa: contratos ganados, importe, evolución anual,
    organismos clientes, baja media que oferta y competidores más parecidos."""
    async with Client() as c:
        key = slug_o_nif.strip()
        clean = re.sub(r"[^A-Za-z0-9]", "", key).upper()
        # NIF/CIF: 8-10 caracteres con al menos 7 dígitos (B12345678, 12345678Z, A-45007515).
        if 8 <= len(clean) <= 10 and sum(ch.isdigit() for ch in clean) >= 7:
            try:
                hit = await _safe(c.public(f"/empresa-por-nif/{clean}"))
            except ToolError:
                raise ToolError(f"No hay adjudicaciones registradas para el NIF {clean}.") from None
            key = hit["slug"]
        e = await _safe(c.public(f"/empresa/{key}"))
    out = _pick(e, "name", "nif", "province", "autonomous_community", "total_awards", "total_amount",
                "avg_amount", "top_cpv", "seo_summary", "evolution", "baja")
    out["url"] = f"{SITE_URL}/empresa/{e['slug']}"
    out["organismos_clientes"] = (e.get("top_authorities") or [])[:10]
    out["ultimas_adjudicaciones"] = [
        {**_pick(a, "title", "authority_name", "amount", "award_date"),
         "url": _url_licitacion(a["tender_id"], a.get("tender_slug"))}
        for a in (e.get("recent_awards") or [])[:10]
    ]
    out["competidores"] = [_pick(x, "name", "slug", "total_awards", "total_amount", "shared_authorities")
                           for x in (e.get("competitors") or [])[:8]]
    return out


# ── inteligencia de mercado ──────────────────────────────────────────────────


@mcp.tool(title="Ranking de empresas adjudicatarias", annotations=READ)
async def ranking_adjudicatarias(
    sector: Annotated[str | None, Field(description="División CPV de 2 dígitos, p. ej. '45' (obras) o '90' (limpieza y residuos).")] = None,
    provincia: Annotated[str | None, Field(description="Provincia, p. ej. 'Valencia'.")] = None,
    anio: Annotated[int | None, Field(description="Año natural, p. ej. 2026 (ranking nacional anual).")] = None,
    limite: Annotated[int, Field(ge=1, le=100)] = 20,
) -> dict:
    """Empresas que más importe ganan en contratación pública: por sector, por provincia o por año.
    Sin filtros devuelve el ranking nacional global."""
    async with Client() as c:
        if sector:
            d = await _safe(c.public(f"/empresas/ranking/{sector}"))
            url = f"{SITE_URL}/empresa/ranking/{d.get('sector_slug', sector)}"
            rows = d.get("ranking", [])
        elif provincia:
            d = await _safe(c.public(f"/empresas/ranking-provincia/{_slug(provincia)}"))
            url = f"{SITE_URL}/empresa/ranking/provincia/{d.get('slug')}"
            rows = d.get("ranking", [])
        elif anio:
            d = await _safe(c.public(f"/empresas/ranking-anual/{anio}"))
            url = f"{SITE_URL}/empresa/ranking/anual/{anio}"
            rows = d.get("ranking", [])
        else:
            d = await _safe(c.public("/empresas/ranking"))
            url = f"{SITE_URL}/empresa"
            rows = [{**r, "awards": r.get("total_awards"), "amount": r.get("total_amount")} for r in d.get("top", [])]
    out = {
        "ranking": [{**_pick(r, "rank", "name", "province", "awards", "amount"), "empresa_slug": r.get("slug")}
                    for r in rows[:limite]],
        "url": url,
    }
    if anio and d.get("organismos"):
        out["organismos_que_mas_licitan"] = d["organismos"][:10]
        out["datos_parciales"] = d.get("partial")
    return out


@mcp.tool(title="Contratos públicos que vencen pronto", annotations=READ)
async def contratos_que_vencen(
    sector: Annotated[str | None, Field(description="División CPV de 2 dígitos; vacío = resumen por sectores.")] = None,
    limite: Annotated[int, Field(ge=1, le=50)] = 20,
) -> dict:
    """Contratos en vigor que terminan en los próximos 18 meses y pueden volver a licitarse, con
    su adjudicatario actual: la forma de anticiparse a una licitación antes de que se publique.
    `recurrence` dice si el organismo suele licitar ese tipo de contrato: periodic (cada
    `recurrence_months` meses), frequent (más a menudo que cada 2 meses) u one_off (posible encargo
    puntual, que puede no volver a salir). Si falta, no hay dato."""
    async with Client() as c:
        d = await _safe(c.public(f"/vencimientos/{sector}" if sector else "/vencimientos"))
    if not sector:
        return {
            **_pick(d, "as_of", "horizon_months", "total", "next_90"),
            "por_sector": (d.get("sectors") or [])[:20],
            "proximos": (d.get("soonest") or [])[:limite],
            "url": f"{SITE_URL}/vencimientos",
        }
    return {
        **_pick(d, "sector", "as_of", "total", "next_90"),
        "contratos": [
            {**_pick(i, "title", "authority", "province", "incumbent", "awarded_amount", "contract_end_date",
                     "days_until", "confidence", "recurrence", "recurrence_months"),
             "url": _url_licitacion(i["tender_id"], i.get("tender_slug"))}
            for i in (d.get("items") or [])[:limite]
        ],
        "url": f"{SITE_URL}/vencimientos/{d.get('sector_slug', sector)}",
    }


@mcp.tool(title="Licitaciones planificadas (aún no publicadas)", annotations=READ)
async def licitaciones_planificadas(
    texto: Annotated[str | None, Field(description="Filtra por palabras del objeto o del organismo.")] = None,
) -> dict:
    """Contratos que los organismos han anunciado que van a licitar (anuncios de información previa
    publicados en la Plataforma de Contratación del Sector Público) y que aún no han salido a
    licitación: oportunidades antes de que se publiquen. No incluye los planes anuales de
    contratación del art. 28.4 LCSP que no se publican como anuncio previo."""
    async with Client() as c:
        d = await _safe(c.public("/planificadas"))
    items = d.get("pending", [])
    if texto:
        words = [w.lower() for w in texto.split() if len(w) > 2]
        items = [i for i in items if all(w in f"{i.get('title', '')} {i.get('authority', '')}".lower() for w in words)]
    return {
        **_pick(d, "year", "pending_count", "pending_value", "pending_authorities", "published_count"),
        "pendientes": [_pick(i, "title", "authority", "estimated_value", "plan_year", "expected_quarter",
                             "expected_period", "contract_type", "sector", "source_url") for i in items[:40]],
        "url": f"{SITE_URL}/planificadas",
    }


@mcp.tool(title="Estadísticas de baja de adjudicación", annotations=READ)
async def estadisticas_baja(
    sector: Annotated[str | None, Field(description="División CPV de 2 dígitos; vacío = todos los sectores.")] = None,
) -> dict:
    """Cuánto se baja de media para ganar en cada sector: media, mediana, percentiles y % de bajas
    temerarias, calculado sobre adjudicaciones reales. Útil para fijar el precio de una oferta."""
    async with Client() as c:
        d = await _safe(c.public(f"/estadisticas/baja-temeraria/{sector}" if sector else "/estadisticas/baja-temeraria"))
    if not sector:
        return {"sectores": d, "url": f"{SITE_URL}/estadisticas/baja-temeraria"}
    out = _pick(d, "name", "count", "mean_baja_pct", "median_baja_pct", "p25_baja_pct", "p75_baja_pct",
                "zero_baja_pct", "temerario_media_pct", "budget_median", "updated", "disclaimer_pcap")
    out["referencias"] = (d.get("references") or [])[:8]
    out["url"] = f"{SITE_URL}/estadisticas/baja-temeraria/{d.get('slug', sector)}"
    return out


@mcp.tool(title="Licitaciones desiertas", annotations=READ)
async def licitaciones_desiertas() -> dict:
    """Tasa de licitaciones que quedan desiertas (sin adjudicar) por sector, provincia y mes."""
    async with Client() as c:
        d = await _safe(c.public("/estadisticas/desiertas"))
    return {**{k: v for k, v in d.items() if k != "indexable"}, "url": f"{SITE_URL}/estadisticas/desiertas"}


@mcp.tool(title="Clasificación de contratista exigida por sector", annotations=READ)
async def clasificacion_exigida(
    sector: Annotated[str | None, Field(description="División CPV de 2 dígitos para filtrar.")] = None,
) -> dict:
    """Qué porcentaje de licitaciones exige clasificación empresarial y qué grupo-subgrupo-categoría
    piden más, por sector, a partir de pliegos analizados."""
    async with Client() as c:
        d = await _safe(c.public("/estadisticas/clasificacion"))
    sectores = d.get("sectores", [])
    if sector:
        sectores = [s for s in sectores if s.get("code") == sector[:2]]
    return {**_pick(d, "analizadas", "exigen", "rate", "top"), "sectores": sectores,
            "url": f"{SITE_URL}/estadisticas/clasificacion"}


# ── calculadoras (sin red) ───────────────────────────────────────────────────


@mcp.tool(title="Calcular baja temeraria (art. 85 RGLCAP)", annotations=LOCAL)
def calcular_baja_temeraria(
    presupuesto_base: Annotated[float, Field(gt=0, description="Presupuesto base de licitación sin IVA, en euros.")],
    ofertas: Annotated[list[float], Field(min_length=1, max_length=200, description="Importes ofertados sin IVA.")],
) -> dict:
    """Determina qué ofertas incurren en presunción de anormalidad (baja temeraria) según el
    art. 85 RGLCAP, con el criterio de la JCCA del Estado (Informe 47/03): media aritmética de los
    importes ofertados ± 10 %. Devuelve la media de referencia, el importe umbral y la baja
    equivalente. Da el mismo resultado que la calculadora de licitapilot.com."""
    try:
        return {**calc.baja_temeraria(presupuesto_base, ofertas), "calculadora": f"{SITE_URL}/calculadora-baja-temeraria"}
    except ValueError as e:
        raise ToolError(str(e)) from e


@mcp.tool(title="Comprobar umbral SARA", annotations=LOCAL)
def comprobar_umbral_sara(
    tipo_contrato: Annotated[Literal["obras", "concesion", "suministros", "servicios", "servicios_sociales"], Field()],
    valor_estimado: Annotated[float, Field(gt=0, description="Valor estimado del contrato sin IVA (art. 101 LCSP).")],
    entidad: Annotated[Literal["age", "otra"], Field(description="'age' = Administración General del Estado.")] = "otra",
) -> dict:
    """Indica si un contrato está sujeto a regulación armonizada (umbrales UE 2026-2027)."""
    try:
        return {**calc.umbral_sara(tipo_contrato, valor_estimado, entidad), "calculadora": f"{SITE_URL}/calculadora-umbral-sara"}
    except ValueError as e:
        raise ToolError(str(e)) from e


@mcp.tool(title="Estimar probabilidad de ganar (PWin)", annotations=LOCAL)
def estimar_probabilidad_ganar(
    competencia: Annotated[
        Literal["desconocida", "incumbente_fuerte", "moderada", "repartida", "soy_incumbente"],
        Field(description="Reparto de contratos en ese organismo/sector (usa probables_ganadores de ver_licitacion)."),
    ] = "desconocida",
    encaje: Annotated[int, Field(ge=0, le=100, description="Encaje técnico-comercial de la empresa con el pliego.")] = 50,
    ganadas: Annotated[int, Field(ge=0, description="Licitaciones similares ganadas por la empresa.")] = 0,
    perdidas: Annotated[int, Field(ge=0, description="Licitaciones similares perdidas.")] = 0,
    baja_media_pct: Annotated[float | None, Field(ge=0, le=90, description="Baja media del sector (de estadisticas_baja).")] = None,
) -> dict:
    """Probabilidad de ganar una licitación con la fórmula explicable de LicitaPilot (PWin)."""
    return calc.pwin(competencia, encaje, ganadas, perdidas, baja_media_pct)


# ── datos de la cuenta (requiere clave) ──────────────────────────────────────


@mcp.tool(title="Mis oportunidades (cuenta LicitaPilot)", annotations=READ)
async def mis_oportunidades(
    ctx: Context,
    limite: Annotated[int, Field(ge=1, le=100)] = 20,
) -> dict:
    """Licitaciones que encajan con el perfil de la empresa del usuario en LicitaPilot, ordenadas por
    relevancia. Requiere una clave de API, incluida desde el plan Profesional y en su prueba gratuita
    de 7 días (LICITAPILOT_API_KEY o cabecera Authorization)."""
    async with Client(api_key=_api_key(ctx)) as c:
        d = await _safe(c.v1("/matches", limit=limite))
    return {
        "total": d.get("total"),
        "oportunidades": [
            {
                **_pick(m, "status", "relevance_score", "matched_keywords"),
                **_pick(m.get("tender") or {}, "id", "title", "contracting_authority", "budget_amount", "deadline_date"),
                "url": _url_licitacion((m.get("tender") or {}).get("id")),
            }
            for m in d.get("items", [])
        ],
    }


# ── prompts ──────────────────────────────────────────────────────────────────


@mcp.prompt(title="Analizar una licitación para decidir si presentarse")
def analizar_licitacion(id: str) -> str:
    return (
        f"Analiza la licitación {id} de LicitaPilot para decidir si mi empresa debe presentarse. "
        "1) Usa ver_licitacion para la ficha, la competencia y la baja del sector. "
        "2) Resume objeto, presupuesto, plazo y requisitos clave. "
        "3) Indica quién suele ganar y con qué baja. "
        "4) Estima la probabilidad de ganar con estimar_probabilidad_ganar y la baja recomendada. "
        "5) Termina con una recomendación clara (presentarse / no) y los riesgos. Cita las URLs."
    )


@mcp.prompt(title="Radiografía de un competidor")
def radiografia_competidor(empresa: str) -> str:
    return (
        f"Haz una radiografía de la empresa '{empresa}' como competidora en contratación pública. "
        "Busca su slug con buscar_organismo_o_empresa, usa ver_empresa y resume: volumen ganado y "
        "evolución, organismos donde más gana, sectores, baja media y competidores directos. Cita las URLs."
    )


@mcp.prompt(title="Oportunidades antes de que se publiquen")
def anticipar_oportunidades(sector: str, provincia: str = "") -> str:
    zona = f" en {provincia}" if provincia else ""
    return (
        f"Busca oportunidades de {sector}{zona} antes de que salgan a licitación: usa contratos_que_vencen "
        "(con la división CPV del sector) y licitaciones_planificadas. Ordena por fecha prevista e indica el "
        "adjudicatario actual de cada contrato que vence. Cita las URLs."
    )
