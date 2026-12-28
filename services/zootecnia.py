"""Regras zootécnicas puras: idade, arroba, peso estimado, GMD de vida.

Sem SQL e sem Streamlit — importável pela API, pelo app mobile e por jobs.
Ver ROADMAP.md R8 (regra de negócio em um só lugar) e R9.
"""

from datetime import datetime, date
from typing import Optional

from .constantes import AGE_BANDS, CARCASS_YIELD, KG_PER_ARROBA


def _months_between(d_start: date, d_end: date) -> int:
    """Diferença em meses cheios entre duas datas."""
    months = (d_end.year - d_start.year) * 12 + (d_end.month - d_start.month)
    if d_end.day < d_start.day:
        months -= 1
    return max(months, 0)


def get_age_months(birth_date_str: Optional[str]) -> Optional[int]:
    """Idade atual em meses (avança automaticamente com o tempo)."""
    if not birth_date_str:
        return None
    try:
        birth = datetime.strptime(birth_date_str, "%Y-%m-%d").date()
        return _months_between(birth, date.today())
    except (TypeError, ValueError):
        return None


def get_age_category(birth_date_str: Optional[str], sex: Optional[str] = None) -> str:
    """Categoria por faixa etária. O parâmetro sex é mantido por compatibilidade."""
    months = get_age_months(birth_date_str)
    if months is None:
        return "Sem idade"
    if months <= 12: return AGE_BANDS[0]
    if months <= 24: return AGE_BANDS[1]
    if months <= 36: return AGE_BANDS[2]
    return AGE_BANDS[3]


def get_age_display(animal: dict) -> str:
    """Texto de idade para exibição, indicando se é estimada."""
    months = get_age_months(animal.get("birth_date"))
    if months is None:
        return "—"
    est = " (est.)" if animal.get("birth_estimated") else ""
    years, rem = divmod(months, 12)
    if years and rem:
        base = f"{years}a {rem}m"
    elif years:
        base = f"{years} ano{'s' if years > 1 else ''}"
    else:
        base = f"{months} mes{'es' if months != 1 else ''}"
    return f"{base}{est}"


def kg_to_arrobas(weight_kg: float, yield_: float = CARCASS_YIELD) -> float:
    return round(weight_kg * yield_ / KG_PER_ARROBA, 2)


def estimate_weight_by_measurement(girth_cm: float, length_cm: float) -> float:
    """Estima o peso vivo (kg) a partir do perímetro torácico e do comprimento
    corporal, usando a fórmula de Schaeffer convertida para o sistema métrico:
        Peso(lb) = (PT_pol² × Comp_pol) / 300
    Convertida para cm→kg resulta no fator ~1/10838."""
    if girth_cm <= 0 or length_cm <= 0:
        return 0.0
    return round((girth_cm ** 2) * length_cm / 10838.0, 1)


METODOS_ESTIMADOS = ("estimado", "medicao")


def pesagens_reais(pesagens: list[dict]) -> list[dict]:
    """Só as de balança: estimativa (a olho ou por fita) não entra em ganho de peso."""
    return [w for w in pesagens if w.get("method") not in METODOS_ESTIMADOS]


def gmd(peso_inicial: float, peso_final: float, dias: int) -> Optional[float]:
    """Ganho médio diário. Sem intervalo é None: desconhecido, não zero."""
    return round((peso_final - peso_inicial) / dias, 3) if dias > 0 else None


def calculate_gmd_total(animal: dict, pesagens: list[dict]) -> Optional[float]:
    """GMD de vida: da entrada até a última pesagem de balança.

    Sem pesagem depois da entrada não há ganho medido. Se não há linha de pesagem na data da
    entrada (nascimento), vale o peso de entrada; se a da entrada foi estimada, a conta começa
    na primeira de balança.
    """
    try:
        entrada = animal["entry_date"]
        date.fromisoformat(entrada)
        pontos = [(w["weigh_date"], w.get("id") or 0, w["weight"])
                  for w in pesagens_reais(pesagens) if w["weigh_date"] >= entrada]
        if animal.get("entry_weight") and not any(w["weigh_date"] == entrada for w in pesagens):
            pontos.append((entrada, 0, animal["entry_weight"]))
        if len(pontos) < 2:
            return None
        pontos.sort()
        (d0, _, p0), (d1, _, p1) = pontos[0], pontos[-1]
        return gmd(p0, p1, (date.fromisoformat(d1) - date.fromisoformat(d0)).days)
    except (ValueError, KeyError, TypeError):
        return None


def calculate_gmd_total_bulk(animals: list[dict],
                             pesagens_por_animal: dict[str, list[dict]]) -> dict[str, Optional[float]]:
    """GMD de vida em massa. Retorna um dicionário {animal_id: GMD total}."""
    return {a["id"]: calculate_gmd_total(a, pesagens_por_animal.get(a["id"], []))
            for a in animals}
