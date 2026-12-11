import pytest

from licitapilot_mcp import calc


def test_un_licitador_umbral_25():
    r = calc.baja_temeraria(100_000, [70_000])
    assert r["umbral_baja_pct"] == 25
    assert r["temerarias"] == 1


def test_dos_licitadores_diferencia_20_puntos():
    r = calc.baja_temeraria(100_000, [95_000, 70_000])  # bajas 5 y 30: diferencia 25 > 20
    assert [o["temeraria"] for o in r["ofertas"]] == [False, True]
    r = calc.baja_temeraria(100_000, [95_000, 80_000])  # diferencia 15
    assert r["temerarias"] == 0


def test_tres_licitadores_excluye_la_mas_cara_y_tope_25():
    # media de importes 86.000; la más cara (100.000) la supera en más de un 10 % y se excluye
    # → media de 80.000 y 78.000 = 79.000 → umbral 0,9 · 79.000 = 71.100 (baja 28,9 %)
    r = calc.baja_temeraria(100_000, [100_000, 80_000, 78_000])
    assert r["media_importes"] == 79_000
    assert r["importe_umbral"] == 71_100
    assert r["umbral_baja_pct"] == 28.9
    assert [o["en_media"] for o in r["ofertas"]] == [False, True, True]
    assert r["temerarias"] == 0
    # 73.000 queda por debajo del 90 % de la media (75.300) y además del 75 % del presupuesto
    r = calc.baja_temeraria(100_000, [90_000, 88_000, 73_000])
    assert r["ofertas"][2]["temeraria"] is True
    assert r["importe_limite_25_unidades"] == 75_000


def test_cuatro_o_mas_media_de_importes_jcca():
    # media 83.250; 95.000 > 1,1 · 83.250 → fuera; media de 90.000, 88.000 y 60.000 = 79.333,33
    # → umbral 71.400 € (la calculadora de la web da lo mismo)
    r = calc.baja_temeraria(100_000, [95_000, 90_000, 88_000, 60_000])
    assert r["media_importes"] == pytest.approx(79_333.33, abs=0.01)
    assert r["importe_umbral"] == 71_400
    assert [o["temeraria"] for o in r["ofertas"]] == [False, False, False, True]


def test_no_usa_media_de_bajas_mas_10_puntos():
    # Con «media de bajas + 10 puntos» (método rechazado por la JCCA 47/03) el umbral sería una
    # baja del 32,25 % y 79.000 no sería temeraria; con la media de importes el umbral es 79.200 €.
    r = calc.baja_temeraria(100_000, [95_000, 90_000, 88_000, 79_000])
    assert r["importe_umbral"] == 79_200
    assert r["ofertas"][3]["temeraria"] is True


def test_umbral_exacto_no_es_temerario():
    # 4 ofertas iguales a la media: 0,9 · 80.000 = 72.000 justo en el límite no es temeraria
    r = calc.baja_temeraria(100_000, [80_000, 80_000, 80_000, 80_000, 72_000])
    assert r["importe_umbral"] == pytest.approx(70_560)
    r = calc.baja_temeraria(100_000, [80_000, 80_000, 80_000])
    assert r["importe_umbral"] == 72_000
    assert r["temerarias"] == 0


def test_errores_de_entrada():
    with pytest.raises(ValueError):
        calc.baja_temeraria(0, [1])
    with pytest.raises(ValueError):
        calc.baja_temeraria(100, [])


def test_umbral_sara():
    assert calc.umbral_sara("servicios", 252_000)["sujeto_a_regulacion_armonizada"] is True
    assert calc.umbral_sara("servicios", 200_000)["sujeto_a_regulacion_armonizada"] is False
    assert calc.umbral_sara("suministros", 150_000, "age")["sujeto_a_regulacion_armonizada"] is True
    assert calc.umbral_sara("obras", 5_404_000)["umbral_sara"] == 5_404_000
    with pytest.raises(ValueError):
        calc.umbral_sara("otro", 1)


def test_pwin_sin_datos_es_el_prior():
    r = calc.pwin()
    assert r["probabilidad_pct"] == 47  # 0.45*50 + 0.55*45 = 47.25
    assert r["confianza"] == "baja"


def test_pwin_con_evidencia():
    r = calc.pwin("repartida", 70, baja_media_pct=12)
    assert r["probabilidad_pct"] == 59
    assert r["banda"] == "media"
