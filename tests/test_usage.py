import asyncio
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx
from mcp import Client

from licitapilot_mcp import server, usage

API = "https://licitapilot.com/api"
SINK = "http://backend:8000/integrations/mcp/usage"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def medicion(monkeypatch):
    monkeypatch.setenv("MCP_USAGE_URL", SINK)
    monkeypatch.setenv("MCP_USAGE_TOKEN", "secreto")


async def _drain():
    while usage._pending:
        await asyncio.gather(*usage._pending)


@pytest.mark.anyio
@respx.mock
async def test_sin_configurar_no_envia_nada(monkeypatch):
    monkeypatch.delenv("MCP_USAGE_URL", raising=False)
    monkeypatch.delenv("MCP_USAGE_TOKEN", raising=False)
    sink = respx.post(SINK).mock(return_value=httpx.Response(204))
    async with Client(server.mcp) as c:
        await c.call_tool("comprobar_umbral_sara", {"tipo_contrato": "obras", "valor_estimado": 1000})
    await _drain()
    assert not sink.called


@pytest.mark.anyio
@respx.mock
async def test_registra_herramienta_error_y_solo_parametros_permitidos(medicion):
    respx.get(f"{API}/public/buscar-entidades").mock(return_value=httpx.Response(500))
    sink = respx.post(SINK).mock(return_value=httpx.Response(204))
    async with Client(server.mcp) as c:
        await c.call_tool("comprobar_umbral_sara", {"tipo_contrato": "obras", "valor_estimado": 1000})
        await c.call_tool("buscar_organismo_o_empresa", {"nombre": "Ana Pérez"})
    await _drain()
    a, b = (json.loads(x.request.content) for x in sink.calls)
    assert (a["tool"], a["error"], a["params"]) == ("comprobar_umbral_sara", False, {"tipo_contrato": "obras"})
    assert (b["tool"], b["error"], b["params"]) == ("buscar_organismo_o_empresa", True, {})
    assert sink.calls.last.request.headers["authorization"] == "Bearer secreto"


@pytest.mark.anyio
@respx.mock
async def test_si_falla_la_medicion_la_consulta_responde(medicion):
    respx.post(SINK).mock(side_effect=httpx.ConnectError("caído"))
    async with Client(server.mcp) as c:
        res = await c.call_tool("comprobar_umbral_sara", {"tipo_contrato": "obras", "valor_estimado": 1000})
    await _drain()
    assert not res.is_error


@pytest.mark.parametrize("texto", ["12345678Z", "12.345.678-Z", "X1234567L", "ana@example.com", "612 345 678", "+34612345678"])
def test_omite_datos_personales_del_texto(texto):
    assert usage.clean_params({"texto": f"obras {texto}"}) == {"texto": "obras [omitido]"}


@pytest.mark.parametrize("texto", ["limpieza colegios", "expediente 0623/2026", "CPV 90910000", "iso 27001"])
def test_no_toca_busquedas_normales(texto):
    assert usage.clean_params({"texto": texto}) == {"texto": texto}


def test_seudonimo_estable_y_sin_ip():
    a = usage.visitor_id({"x-real-ip": "2a0c:5a87:3309:6e00::1"}, "s")
    assert a == usage.visitor_id({"x-real-ip": "2a0c:5a87:3309:6e00:ffff::9"}, "s")
    assert a != usage.visitor_id({"x-real-ip": "2a0c:5a87:3309:6e01::1"}, "s")
    assert usage.visitor_id({}, "s") is None


def test_evento_no_lleva_la_clave(medicion, monkeypatch):
    enviados = []

    async def fake(event):
        enviados.append(event)

    monkeypatch.setattr(usage, "_send", fake)

    async def run():
        headers = {"authorization": "Bearer lp_live_x", "user-agent": "Claude-User", "x-real-ip": "1.2.3.4"}
        ctx = SimpleNamespace(params={"name": "mis_oportunidades", "arguments": {"limite": 5}},
                              request=SimpleNamespace(headers=headers))
        usage._record(ctx, False, 12)
        await _drain()

    asyncio.run(run())
    assert enviados[0]["has_key"] is True and enviados[0]["client"] == "Claude-User"
    assert "lp_live" not in json.dumps(enviados) and "1.2.3.4" not in json.dumps(enviados)


def _q(alerta):
    return {k: v[0] for k, v in parse_qs(urlsplit(alerta["url"]).query).items()}


def test_alerta_con_cpv_y_provincia():
    q = _q(server._alerta("limpieza", "90910000-9", "cadiz", [{"title": "x", "province": "Cádiz"}]))
    assert (q["cpv"], q["prov"], q["label"]) == ("90910000", "Cádiz", "CPV 90910000 en Cádiz")
    assert (q["origen"], q["utm_source"]) == ("conector-ia", "mcp") and "kw" not in q


def test_alerta_con_provincia_bilingue():
    q = _q(server._alerta("ascensores", None, "valencia", [{"title": "x", "province": "Valencia/València"}]))
    assert (q["prov"], q["label"]) == ("Valencia", "ascensores en Valencia")


def test_alerta_por_palabras_solo_si_la_frase_aparece():
    assert _q(server._alerta("ascensores", None, None, []))["kw"] == "ascensores"
    assert server._alerta("limpieza colegios", None, None, [{"title": "Limpieza de colegios"}]) is None
    con = [{"title": "Servicio de LIMPIEZA de colegios públicos"}]
    assert _q(server._alerta("limpieza de colegios", None, None, con))["kw"] == "limpieza de colegios"
    assert server._alerta(None, None, "Sevilla", []) is None


@pytest.mark.anyio
@respx.mock
async def test_busqueda_ofrece_alerta_solo_cuando_equivale():
    respx.get(f"{API}/public/search").mock(return_value=httpx.Response(200, json={"total": 0, "results": []}))
    assert "alerta_gratis" in await server.buscar_licitaciones(texto="ascensores")
    assert "alerta_gratis" not in await server.buscar_licitaciones(texto="ascensores", importe_min=1000)
    assert "alerta_gratis" not in await server.buscar_licitaciones(texto="ascensores", estado="adjudicada")
    assert "alerta_gratis" not in await server.buscar_licitaciones(texto="ascensores", pagina=2)
