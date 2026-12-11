"""Cálculos de contratación pública que no necesitan red.

Reproducen las calculadoras públicas de licitapilot.com para que el asistente
dé exactamente el mismo resultado que la web:

- Baja temeraria: art. 85 RGLCAP (criterio por defecto si el pliego no fija otro), con la
  interpretación de la JCCA del Estado (Informe 47/03): media de importes ± 10 %.
- Umbral SARA: umbrales de regulación armonizada 2026-2027 (Orden HAC/1517/2025).
- PWin: misma fórmula, pesos y contracción hacia el prior que el producto.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

# ── Baja temeraria (art. 85 RGLCAP, criterio JCCA 47/03) ──────────────────────────


@dataclass
class OfertaEvaluada:
    importe: float
    baja_pct: float
    temeraria: bool
    en_media: bool | None


def _centimos(x: float) -> int:
    # Igual que Math.round(x * 100) en la web: redondeo al alza en el medio céntimo.
    return math.floor(x * 100 + 0.5)


def baja_temeraria(presupuesto_base: float, ofertas: list[float]) -> dict:
    """Evalúa qué ofertas incurren en presunción de anormalidad según el art. 85 RGLCAP.

    Sigue la interpretación de la JCCA del Estado (Informe 47/03): las «unidades porcentuales»
    de los apartados 3 y 4 se aplican a la media aritmética de los IMPORTES ofertados (± 10 % de
    esa media), no a la media de las bajas + 10 puntos. El límite de 25 unidades (apartados 1 y 3)
    se mide sobre el presupuesto base. Todo se compara en céntimos enteros, como la calculadora de
    la web (frontend/src/lib/bajaTemeraria.ts), para que los casos justo en el umbral coincidan.
    """
    if presupuesto_base <= 0:
        raise ValueError("El presupuesto base debe ser mayor que cero.")
    importes = [float(o) for o in ofertas if o is not None and float(o) > 0]
    if not importes:
        raise ValueError("Indica al menos una oferta con importe mayor que cero.")

    n = len(importes)
    P = _centimos(presupuesto_base)
    c = [_centimos(o) for o in importes]
    bajas = [(presupuesto_base - o) / presupuesto_base * 100 for o in importes]
    en_media: list[bool] | None = None
    media: float | None = None
    limite_25: float | None = None

    if n == 1:
        flags = [100 * c[0] < 75 * P]
        importe_umbral: float | None = presupuesto_base * 0.75
        regla = (
            "Con un único licitador, es temeraria la oferta inferior en más de 25 unidades porcentuales "
            "al presupuesto base de licitación (art. 85.1 RGLCAP)."
        )
    elif n == 2:
        # Inferior en más de 20 unidades porcentuales a la otra oferta: oferta < 0,80 · la otra.
        flags = [100 * c[0] < 80 * c[1], 100 * c[1] < 80 * c[0]]
        # Solo la más barata puede quedar por debajo del 80 % de la otra.
        importe_umbral = max(importes) * 0.8
        regla = (
            "Con dos licitadores, es temeraria la oferta inferior en más de 20 unidades porcentuales "
            "a la otra, es decir, por debajo del 80 % de la otra oferta (art. 85.2 RGLCAP)."
        )
    else:
        S = sum(c)
        if n == 3:
            # Se excluye como mucho una: la de cuantía más elevada si supera la media en más del 10 %.
            i = c.index(max(c))
            en_media = [not (j == i and 10 * 3 * x > 11 * S) for j, x in enumerate(c)]
            limite_25 = presupuesto_base * 0.75
            regla = (
                "Con tres licitadores, es temeraria la oferta inferior en más de un 10 % a la media "
                "aritmética de los importes ofertados. Para esa media se excluye la oferta más cara si la "
                "supera en más de un 10 %. En todo caso, es desproporcionada la baja superior a 25 "
                "unidades porcentuales sobre el presupuesto base (art. 85.3 RGLCAP)."
            )
        else:
            # Se excluyen todas las que superen la media en más del 10 %...
            en_media = [10 * n * x <= 11 * S for x in c]
            # ...y si quedan menos de tres, la media se hace con las tres de menor cuantía.
            if sum(en_media) < 3:
                baratas = [j for _, j in sorted((x, j) for j, x in enumerate(c))[:3]]
                en_media = [j in baratas for j in range(n)]
            regla = (
                "Con cuatro o más licitadores, es temeraria la oferta inferior en más de un 10 % a la "
                "media aritmética de los importes ofertados. Para esa media se excluyen las ofertas que "
                "la superen en más de un 10 %; si quedan menos de tres, la media se calcula con las tres "
                "más baratas (art. 85.4 RGLCAP)."
            )
        k = sum(en_media)
        S2 = sum(x for x, dentro in zip(c, en_media) if dentro)
        # Temeraria: inferior en más del 10 % a la media de referencia (oferta < 0,90 · media).
        flags = [10 * k * x < 9 * S2 or (n == 3 and 100 * x < 75 * P) for x in c]
        media = S2 / k / 100
        importe_umbral = media * 0.9

    evaluadas = [
        OfertaEvaluada(round(o, 2), round(b, 2), f, None if en_media is None else en_media[j])
        for j, (o, b, f) in enumerate(zip(importes, bajas, flags))
    ]
    out = {
        "presupuesto_base": presupuesto_base,
        "licitadores": n,
        "metodo": "Art. 85 RGLCAP con el criterio de la JCCA del Estado (Informe 47/03): media de importes ± 10 %.",
        "media_importes": round(media, 2) if media is not None else None,
        "importe_umbral": round(importe_umbral, 2),
        "umbral_baja_pct": round((presupuesto_base - importe_umbral) / presupuesto_base * 100, 2),
        "ofertas": [asdict(e) for e in evaluadas],
        "temerarias": sum(flags),
        "regla_aplicada": regla,
        "aviso": (
            "El pliego (PCAP) puede fijar parámetros propios de anormalidad que prevalecen sobre el "
            "art. 85 RGLCAP. Una oferta anormal no se excluye automáticamente: se pide justificación "
            "al licitador (art. 149 LCSP)."
        ),
    }
    if limite_25 is not None:
        out["importe_limite_25_unidades"] = round(limite_25, 2)
    return out


# ── Umbral SARA (regulación armonizada, 2026-2027) ───────────────────────────

UMBRALES_SARA_2026 = {
    "obras": 5_404_000,
    "concesion": 5_404_000,
    "suministros_servicios_age": 140_000,
    "suministros_servicios": 216_000,
    "servicios_sociales": 750_000,
}


def umbral_sara(tipo_contrato: str, valor_estimado: float, entidad: str = "otra") -> dict:
    """Comprueba si un contrato está sujeto a regulación armonizada (SARA)."""
    tipo = tipo_contrato.strip().lower()
    if tipo in ("obras", "obra"):
        clave, etiqueta = "obras", "obras"
    elif tipo.startswith("conces"):
        clave, etiqueta = "concesion", "concesión de obras o servicios"
    elif tipo.startswith("servicios_sociales") or tipo in ("sociales", "anexo iv"):
        clave, etiqueta = "servicios_sociales", "servicios sociales y específicos (anexo IV LCSP)"
    elif tipo in ("suministros", "suministro", "servicios", "servicio"):
        age = entidad.strip().lower() in ("age", "estado", "administracion general del estado")
        clave = "suministros_servicios_age" if age else "suministros_servicios"
        etiqueta = f"{tipo} ({'Administración General del Estado' if age else 'resto de poderes adjudicadores'})"
    else:
        raise ValueError("tipo_contrato debe ser: obras, concesion, suministros, servicios o servicios_sociales.")
    umbral = UMBRALES_SARA_2026[clave]
    sujeto = valor_estimado >= umbral
    return {
        "tipo": etiqueta,
        "valor_estimado": valor_estimado,
        "umbral_sara": umbral,
        "sujeto_a_regulacion_armonizada": sujeto,
        "explicacion": (
            f"El valor estimado ({valor_estimado:,.0f} €) {'iguala o supera' if sujeto else 'no alcanza'} el umbral "
            f"de {umbral:,.0f} € aplicable en 2026-2027"
            + (": publicidad en el DOUE, plazos más largos y recurso especial." if sujeto else ".")
        ).replace(",", "."),
        "fuente": "Umbrales UE 2026-2027 (Reglamentos Delegados 2025/2150-2152; Orden HAC/1517/2025).",
    }


# ── PWin (probabilidad de ganar) ──────────────────────────────────────────────

_PRIOR = 45
_PESOS = {"competencia": 0.35, "encaje": 0.25, "historial": 0.20, "precio": 0.20}
COMPETENCIA = {
    "desconocida": (50, 0.0),
    "incumbente_fuerte": (28, 1.0),
    "moderada": (52, 1.0),
    "repartida": (70, 1.0),
    "soy_incumbente": (82, 1.0),
}


def pwin(
    competencia: str = "desconocida",
    encaje: int = 50,
    ganadas: int = 0,
    perdidas: int = 0,
    baja_media_pct: float | None = None,
) -> dict:
    """Probabilidad de ganar con la fórmula de LicitaPilot (factores 0-100 y shrinkage al 45 %)."""
    if competencia not in COMPETENCIA:
        raise ValueError(f"competencia debe ser una de: {', '.join(COMPETENCIA)}")
    comp_val, comp_ev = COMPETENCIA[competencia]
    encaje = max(0, min(100, int(encaje)))
    decididas = max(0, ganadas) + max(0, perdidas)
    hist = round(100 * ganadas / decididas) if decididas >= 2 else 50
    precio = 50 if baja_media_pct is None else round(max(20, min(80, 70 - baja_media_pct * 1.5)))

    factores = {"competencia": comp_val, "encaje": encaje, "historial": hist, "precio": precio}
    bruto = sum(v * _PESOS[k] for k, v in factores.items())
    evidencia = (comp_ev + min(decididas, 4) / 4 + (0 if baja_media_pct is None else 1)) / 3
    w = 0.45 + 0.55 * evidencia
    prob = round(max(5, min(95, w * bruto + (1 - w) * _PRIOR)))
    banda = "baja" if prob < 40 else ("media" if prob <= 70 else "alta")
    confianza = "alta" if evidencia >= 0.6 else ("media" if evidencia >= 0.3 else "baja")
    return {
        "probabilidad_pct": prob,
        "banda": banda,
        "confianza": confianza,
        "factores": {k: {"valor": v, "peso": _PESOS[k]} for k, v in factores.items()},
        "metodologia": "https://licitapilot.com/pwin-probabilidad-de-ganar#calculadora",
    }
