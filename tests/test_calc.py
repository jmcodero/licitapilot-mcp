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
    # bajas 0, 20, 22: media 14; la de 0 está >10 por debajo → media de 20 y 22 = 21 → umbral 31
    r = calc.baja_temeraria(100_000, [100_000, 80_000, 78_000])
    assert r["umbral_baja_pct"] == 31
    assert r["temerarias"] == 0
    # bajas 10, 12, 27: 27 < media+10 (26,33) es falso → temeraria; y además >25
    r = calc.baja_temeraria(100_000, [90_000, 88_000, 73_000])
    assert r["ofertas"][2]["temeraria"] is True


def test_cuatro_o_mas_recalcula_media():
    # bajas 5, 10, 12, 40 → media0 16,75; se excluye 5 → media de 10,12,40 = 20,67 → umbral 30,67
    r = calc.baja_temeraria(100_000, [95_000, 90_000, 88_000, 60_000])
    assert r["umbral_baja_pct"] == pytest.approx(30.67, abs=0.01)
    assert [o["temeraria"] for o in r["ofertas"]] == [False, False, False, True]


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
