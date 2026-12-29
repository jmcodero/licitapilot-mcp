from types import SimpleNamespace

import httpx
import pytest
import respx
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from licitapilot_mcp import server

API = "https://licitapilot.com/api"


@pytest.mark.anyio
@respx.mock
async def test_buscar_licitaciones_normaliza_provincia_y_devuelve_urls():
    route = respx.get(f"{API}/public/search").mock(
        return_value=httpx.Response(200, json={
            "total": 1, "page": 1, "size": 10, "pages": 1,
            "results": [{"id": 7, "slug": "limpieza", "title": "Limpieza", "status": "Abierta"}],
            "facets": {"estado": [{"value": "abierta", "label": "Abierta", "count": 1}], "cpv": []},
        })
    )
    out = await server.buscar_licitaciones(texto="limpieza", provincia="Cádiz")
    assert route.calls.last.request.url.params["provincia"] == "cadiz"
    assert out["resultados"][0]["url"] == "https://licitapilot.com/licitacion/7-limpieza"
    assert out["por_estado"] == {"Abierta": 1}


@pytest.mark.anyio
@respx.mock
async def test_error_404_es_legible_y_marcado_como_error():
    respx.get(f"{API}/public/organismo/nada").mock(return_value=httpx.Response(404))
    async with Client(server.mcp) as client:
        res = await client.call_tool("ver_organismo", {"slug": "nada"})
    assert res.is_error is True
    assert res.content[0].text.endswith("No encontrado en LicitaPilot.")


@pytest.mark.anyio
async def test_calculadora_con_datos_invalidos_devuelve_error():
    async with Client(server.mcp) as client:
        res = await client.call_tool("calcular_baja_temeraria", {"presupuesto_base": 100, "ofertas": [0]})
    assert res.is_error is True
    assert "al menos una oferta" in res.content[0].text


@pytest.mark.anyio
async def test_mis_oportunidades_sin_clave(monkeypatch):
    monkeypatch.delenv("LICITAPILOT_API_KEY", raising=False)

    with pytest.raises(ToolError, match="clave de API"):
        await server.mis_oportunidades(ctx=SimpleNamespace(headers={}), limite=5)


@pytest.mark.anyio
@respx.mock
async def test_clave_de_cabecera_se_reenvia_solo_a_la_api(monkeypatch):
    monkeypatch.delenv("LICITAPILOT_API_KEY", raising=False)
    route = respx.get(f"{API}/v1/matches").mock(return_value=httpx.Response(200, json={"total": 0, "items": []}))

    ctx = SimpleNamespace(headers={"authorization": "Bearer lp_live_test"})
    out = await server.mis_oportunidades(ctx=ctx, limite=5)
    assert out["total"] == 0
    assert route.calls.last.request.headers["authorization"] == "Bearer lp_live_test"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
@respx.mock
async def test_contratos_que_vencen_indica_la_recurrencia():
    respx.get(f"{API}/public/vencimientos/72").mock(
        return_value=httpx.Response(200, json={"sector": "TI", "total": 2, "items": [
            {"tender_id": 1, "title": "A", "recurrence": "periodic", "recurrence_months": 24},
            {"tender_id": 2, "title": "B", "recurrence": None, "recurrence_months": None},
        ]})
    )
    out = await server.contratos_que_vencen(sector="72")
    a, b = out["contratos"]
    assert (a["recurrence"], a["recurrence_months"]) == ("periodic", 24)
    # Sin dato, el campo no aparece: el asistente no debe interpretarlo como «puntual».
    assert "recurrence" not in b
