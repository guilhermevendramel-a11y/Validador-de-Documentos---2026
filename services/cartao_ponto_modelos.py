"""Perfis individuais dos modelos de cartão ponto usados como referência.

Cada perfil representa um formulário diferente. A identificação não depende
 do nome do arquivo enviado: usa âncoras textuais quando disponíveis e, para
 PDFs escaneados, características estruturais da primeira página.
"""

import re
import unicodedata


MODELOS_CARTAO_PONTO = (
    {
        "id": "modelo_01_morais_24_paginas",
        "referencia": "CARTAO PONTO.pdf",
        "paginas": 24,
        "orientacao": "retrato",
        "densidade": (0.14, 0.19),
        "layout_base": "manual_frente",
        "ancoras": ("MORAIS", "MANHA", "TARDE", "EXTRA"),
    },
    {
        "id": "modelo_02_dac_2_paginas",
        "referencia": "CARTÃO PONTO (1).pdf",
        "paginas": 2,
        "orientacao": "retrato",
        "densidade": (0.19, 0.27),
        "layout_base": "folha_ponto_dac",
        "ancoras": ("FOLHA DE PONTO", "EMPREGADO", "ALMOCO"),
    },
    {
        "id": "modelo_03_vertical_2_paginas",
        "referencia": "CARTÃO PONTO (11).pdf",
        "paginas": 2,
        "orientacao": "retrato",
        "densidade": (0.34, 0.45),
        "layout_base": "manual_frente_verso",
        "ancoras": ("CARTAO PONTO", "ASSINATURA"),
    },
    {
        "id": "modelo_04_manuscrito_18_paginas",
        "referencia": "CARTÃO PONTO (13).pdf",
        "paginas": 18,
        "orientacao": "retrato",
        "densidade": (0.21, 0.29),
        "layout_base": "manual_frente_verso",
        "ancoras": ("CARTAO PONTO", "ASSINATURA"),
    },
    {
        "id": "modelo_05_folha_digitada_4_paginas",
        "referencia": "CARTÃO PONTO (2).pdf",
        "paginas": 4,
        "orientacao": "retrato",
        "densidade": (0.03, 0.065),
        "layout_base": "digital_tabela_nome",
        "ancoras": ("FOLHA DE PONTO", "PERIODO"),
    },
    {
        "id": "modelo_06_kiplaca_6_paginas",
        "referencia": "CARTÃO PONTO (4).pdf",
        "paginas": 6,
        "orientacao": "retrato",
        "densidade": (0.33, 0.43),
        "layout_base": "folha_funcion",
        "ancoras": ("CLIENTE", "FUNCION", "PERIODO", "JORNADA"),
    },
    {
        "id": "modelo_07_marq_14_paginas",
        "referencia": "CARTÃO PONTO (6).pdf",
        "paginas": 14,
        "orientacao": "retrato",
        "densidade": (0.09, 0.14),
        "layout_base": "espelho_digital_colaborador",
        "ancoras": ("DADOS DO COLABORADOR", "FOLHA DE PONTO"),
    },
    {
        "id": "modelo_08_espelho_3_paginas",
        "referencia": "CARTÃO PONTO (7).pdf",
        "paginas": 3,
        "orientacao": "retrato",
        "densidade": (0.03, 0.055),
        "layout_base": "digital_tabela_nome",
        "ancoras": ("CARTAO DE PONTO", "FUNCIONARIO", "DATA"),
    },
    {
        "id": "modelo_09_individual_2_paginas",
        "referencia": "CARTÃO PONTO (8).pdf",
        "paginas": 2,
        "orientacao": "retrato",
        "densidade": (0.11, 0.17),
        "layout_base": "folha_individual_trabalho",
        "ancoras": ("FOLHA DE PONTO INDIVIDUAL", "EMPREGADO"),
    },
    {
        "id": "modelo_10_espelho_9_paginas",
        "referencia": "CARTÃO PONTO (9).pdf",
        "paginas": 9,
        "orientacao": "retrato",
        "densidade": (0.03, 0.055),
        "layout_base": "espelho_digital_colaborador",
        "ancoras": ("ESPELHO DE PONTO", "FUNCIONARIO"),
    },
    {
        "id": "modelo_11_calculado_3_paginas",
        "referencia": "CARTÃO PONTO.pdf",
        "paginas": 3,
        "orientacao": "retrato",
        "densidade": (0.045, 0.085),
        "layout_base": "cartao_ponto_calculado",
        "ancoras": ("NOME", "CARTAO DE PONTO CALCULADO"),
    },
    {
        "id": "modelo_12_vale_10_paginas",
        "referencia": "Cartão Ponto (10).pdf",
        "paginas": 10,
        "orientacao": "paisagem",
        "densidade": (0.13, 0.21),
        "layout_base": "tabela_vale_diario",
        "ancoras": ("VALE", "H-NORMAIS", "H-EXTRAS"),
    },
    {
        "id": "modelo_13_digital_paisagem_2_paginas",
        "referencia": "Cartão Ponto (12).pdf",
        "paginas": 2,
        "orientacao": "paisagem",
        "densidade": (0.25, 0.34),
        "layout_base": "espelho_digital_colaborador",
        "ancoras": ("DADOS DO COLABORADOR", "REGISTROS"),
    },
    {
        "id": "modelo_14_cartoes_12_paginas",
        "referencia": "Cartões Ponto.pdf",
        "paginas": 12,
        "orientacao": "retrato",
        "densidade": (0.05, 0.09),
        "layout_base": "manual_frente",
        "ancoras": ("FOLHA", "ENTRADA", "SAIDA"),
    },
    {
        "id": "modelo_15_pinturas_isocor_5_paginas",
        "referencia": "CARTÕES PONTO.pdf - PINTURAS ISOCOR",
        "paginas": 5,
        "orientacao": "retrato",
        "densidade": (0.14, 0.20),
        "layout_base": "manual_frente_verso",
        "ancoras": ("2 QUINZENA", "ASSINATURA", "HORAS NORMAIS"),
    },
)


def _normalizar(texto):
    txt = unicodedata.normalize("NFKD", str(texto or ""))
    txt = "".join(ch for ch in txt if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", txt.upper()).strip()


def identificar_modelo_cartao_ponto(texto="", imagem_info=None):
    """Retorna o perfil mais provável e as evidências usadas na decisão."""
    t = _normalizar(texto)
    info = imagem_info or {}
    paginas = int(info.get("total_paginas") or 0)
    orientacao = str(info.get("orientacao") or "").lower()
    densidade = float(info.get("densidade_tinta") or 0.0)
    candidatos = []

    # Âncoras únicas têm prioridade sobre métricas visuais, que podem variar
    # com compressão, iluminação e quantidade de escrita manual.
    if "DADOS DO COLABORADOR" in t and "REGISTROS" in t and paginas == 2 and orientacao == "paisagem":
        modelo = next(item for item in MODELOS_CARTAO_PONTO if item["id"] == "modelo_13_digital_paisagem_2_paginas")
        return {
            "modelo_id": modelo["id"],
            "modelo_nome": modelo["referencia"],
            "layout_base": modelo["layout_base"],
            "confianca": 1.0,
            "evidencias": ["texto:DADOS DO COLABORADOR", "texto:REGISTROS"],
            "reconhecido": True,
        }

    especiais = [
        ("CARTAO DE PONTO CALCULADO", "modelo_11_calculado_3_paginas"),
        ("FOLHA DE PONTO INDIVIDUAL", "modelo_09_individual_2_paginas"),
        ("H-NORMAIS", "modelo_12_vale_10_paginas"),
        ("DADOS DO COLABORADOR", "modelo_07_marq_14_paginas"),
        ("FOLHA DE PONTO", "modelo_02_dac_2_paginas"),
    ]
    for ancora, modelo_id in especiais:
        if ancora in t:
            modelo = next(item for item in MODELOS_CARTAO_PONTO if item["id"] == modelo_id)
            return {
                "modelo_id": modelo["id"],
                "modelo_nome": modelo["referencia"],
                "layout_base": modelo["layout_base"],
                "confianca": 1.0,
                "evidencias": [f"texto:{ancora}"],
                "reconhecido": True,
            }

    for modelo in MODELOS_CARTAO_PONTO:
        score = 0.0
        evidencias = []
        ancoras = [_normalizar(a) for a in modelo["ancoras"]]
        presentes = [a for a in ancoras if a and a in t]
        if presentes:
            score += min(0.80, 0.28 * len(presentes))
            evidencias.extend(f"texto:{a}" for a in presentes)
        if paginas and paginas == modelo["paginas"]:
            score += 0.24
            evidencias.append(f"paginas:{paginas}")
        if orientacao and orientacao == modelo["orientacao"]:
            score += 0.12
            evidencias.append(f"orientacao:{orientacao}")
        minimo, maximo = modelo["densidade"]
        if densidade and minimo <= densidade <= maximo:
            score += 0.18
            evidencias.append("densidade_visual")
        candidatos.append((score, modelo, evidencias))

    candidatos.sort(key=lambda item: item[0], reverse=True)
    score, modelo, evidencias = candidatos[0]
    return {
        "modelo_id": modelo["id"],
        "modelo_nome": modelo["referencia"],
        "layout_base": modelo["layout_base"],
        "confianca": round(min(1.0, score), 4),
        "evidencias": evidencias,
        "reconhecido": bool(score >= 0.30),
    }
