"""Cálculos de contratación pública que no necesitan red.

Reproducen las calculadoras públicas de licitapilot.com para que el asistente
dé exactamente el mismo resultado que la web:

- Baja temeraria: art. 85 RGLCAP (criterio por defecto si el pliego no fija otro).
- Umbral SARA: umbrales de regulación armonizada 2026-2027 (Orden HAC/1517/2025).
- PWin: misma fórmula, pesos y contracción hacia el prior que el producto.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

# ── Baja temeraria (art. 85 RGLCAP) ──────────────────────────────────────────


@dataclass
class OfertaEvaluada:
    importe: float
    baja_pct: float
    temeraria: bool


def baja_temeraria(presupuesto_base: float, ofertas: list[float]) -> dict:
    """Evalúa qué ofertas incurren en presunción de anormalidad según el art. 85 RGLCAP.

    Trabaja con el % de baja de cada oferta sobre el presupuesto base de licitación (sin IVA).
    """
    if presupuesto_base <= 0:
        raise ValueError("El presupuesto base debe ser mayor que cero.")
    importes = [float(o) for o in ofertas if o is not None and float(o) > 0]
    if not importes:
        raise ValueError("Indica al menos una oferta con importe mayor que cero.")

    n = len(importes)
    bajas = [(presupuesto_base - o) / presupuesto_base * 100 for o in importes]
    umbral: float | None
    media: float | None = None

    if n == 1:
        umbral = 25.0
        flags = [b > 25 for b in bajas]
        regla = (
            "Con un único licitador es anormal la oferta con una baja superior a 25 puntos "
            "porcentuales sobre el presupuesto base (art. 85.1 RGLCAP)."
        )
    elif n == 2:
        hi, lo = max(bajas), min(bajas)
        umbral = lo + 20
        flags = [b == hi and hi - lo > 20 for b in bajas]
        regla = (
            "Con dos licitadores es anormal la oferta inferior en más de 20 puntos porcentuales "
            "a la otra (art. 85.2 RGLCAP)."
        )
    else:
        media0 = sum(bajas) / n
        if n == 3:
            # Se excluye de la media la oferta de mayor cuantía (menor baja) si supera la media
            # en más de 10 puntos.
            minima = min(bajas)
            consideradas = bajas
            if minima < media0 - 10:
                i = bajas.index(minima)
                consideradas = [b for j, b in enumerate(bajas) if j != i]
            regla = (
                "Con tres licitadores es anormal la baja que supere en más de 10 puntos la media de "
                "las bajas (excluida la oferta más cara si supera la media en más de 10 puntos). En "
                "todo caso, una baja superior a 25 puntos es anormal (art. 85.3 RGLCAP)."
            )
        else:
            kept = [b for b in bajas if b >= media0 - 10]
            consideradas = kept if len(kept) >= 3 else sorted(bajas, reverse=True)[:3]
            regla = (
                "Con cuatro o más licitadores es anormal la baja que supere en más de 10 puntos la media "
                "de las bajas, excluidas las ofertas que superen la media en más de 10 puntos; si quedan "
                "menos de tres, la media se calcula con las tres más baratas (art. 85.4 RGLCAP)."
            )
        media = sum(consideradas) / len(consideradas)
        umbral = media + 10
        flags = [b > umbral or (n == 3 and b > 25) for b in bajas]

    evaluadas = [OfertaEvaluada(round(o, 2), round(b, 2), f) for o, b, f in zip(importes, bajas, flags)]
    return {
        "presupuesto_base": presupuesto_base,
        "licitadores": n,
        "media_bajas_pct": round(media, 2) if media is not None else None,
        "umbral_baja_pct": round(umbral, 2) if umbral is not None else None,
        "importe_umbral": round(presupuesto_base * (1 - umbral / 100), 2) if umbral is not None else None,
        "ofertas": [asdict(e) for e in evaluadas],
        "temerarias": sum(flags),
        "regla_aplicada": regla,
        "aviso": (
            "El pliego (PCAP) puede fijar parámetros propios de anormalidad que prevalecen sobre el "
            "art. 85 RGLCAP. Una oferta anormal no se excluye automáticamente: se pide justificación "
            "al licitador (art. 149 LCSP)."
        ),
    }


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
