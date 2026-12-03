"""Leitura geométrica adaptativa de cartões ponto.

Este módulo não conhece um modelo de formulário específico. Ele procura blocos
com aparência de cartão/tabela, retifica cada bloco quando possível e mede as
células existentes. O OCR textual continua sendo responsabilidade do parser;
esta camada apenas informa onde há células preenchidas e quando a leitura
visual precisa ser revisada.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np


def _gray(imagem: Any) -> Optional[np.ndarray]:
    if imagem is None or getattr(imagem, "size", 0) == 0:
        return None
    arr = np.asarray(imagem)
    if arr.ndim == 2:
        return arr.copy()
    if arr.ndim == 3 and arr.shape[2] == 4:
        return cv2.cvtColor(arr, cv2.COLOR_RGBA2GRAY)
    return cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY)


def _agrupar_indices(indices: np.ndarray, tolerancia: int = 4) -> List[int]:
    if len(indices) == 0:
        return []
    grupos: List[List[int]] = [[int(indices[0])]]
    for valor in indices[1:]:
        valor = int(valor)
        if valor - grupos[-1][-1] <= tolerancia:
            grupos[-1].append(valor)
        else:
            grupos.append([valor])
    return [int(round(float(np.mean(grupo)))) for grupo in grupos]


def _linhas_grade(gray: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    binaria = cv2.threshold(gray, 205, 255, cv2.THRESH_BINARY_INV)[1]
    h, w = gray.shape[:2]
    horizontal = cv2.morphologyEx(
        binaria,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (max(18, w // 45), 1)),
    )
    vertical = cv2.morphologyEx(
        binaria,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(18, h // 45))),
    )
    return binaria, horizontal, vertical


def detectar_blocos_documento(imagem: Any) -> List[Tuple[int, int, int, int]]:
    """Encontra um ou mais cartões sem assumir tamanho ou posição."""
    gray = _gray(imagem)
    if gray is None:
        return []
    h, w = gray.shape[:2]
    mascara = cv2.threshold(gray, 245, 255, cv2.THRESH_BINARY_INV)[1]
    mascara = cv2.morphologyEx(
        mascara,
        cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_RECT, (max(9, w // 120), max(9, h // 120))),
        iterations=2,
    )
    contornos, _ = cv2.findContours(mascara, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    area_total = float(max(1, w * h))
    caixas = []
    for contorno in contornos:
        x, y, bw, bh = cv2.boundingRect(contorno)
        area = float(bw * bh)
        if area < area_total * 0.003 or bw < max(30, w // 30) or bh < max(25, h // 50):
            continue
        caixas.append([x, y, bw, bh])

    # Une componentes que pertencem ao mesmo cartão e preserva cartões
    # separados quando existe uma distância clara entre eles.
    mudou = True
    while mudou and len(caixas) > 1:
        mudou = False
        novas = []
        usado = [False] * len(caixas)
        for i, caixa in enumerate(caixas):
            if usado[i]:
                continue
            x, y, bw, bh = caixa
            x2, y2 = x + bw, y + bh
            usado[i] = True
            for j in range(i + 1, len(caixas)):
                if usado[j]:
                    continue
                ox, oy, obw, obh = caixas[j]
                ox2, oy2 = ox + obw, oy + obh
                distancia_x = max(0, max(x, ox) - min(x2, ox2))
                distancia_y = max(0, max(y, oy) - min(y2, oy2))
                sobreposicao = not (x2 < ox or ox2 < x or y2 < oy or oy2 < y)
                proximas = distancia_x <= max(20, w * 0.025) and distancia_y <= max(20, h * 0.025)
                if sobreposicao or proximas:
                    x, y = min(x, ox), min(y, oy)
                    x2, y2 = max(x2, ox2), max(y2, oy2)
                    bw, bh = x2 - x, y2 - y
                    usado[j] = True
                    mudou = True
            novas.append([x, y, bw, bh])
        caixas = novas

    caixas.sort(key=lambda item: (item[1], item[0]))
    if not caixas:
        return [(0, 0, w, h)]
    return [tuple(map(int, caixa)) for caixa in caixas[:12]]


def _candidatos_tabela(gray: np.ndarray) -> List[Tuple[int, int, int, int]]:
    _, horizontal, vertical = _linhas_grade(gray)
    grade = cv2.dilate(
        cv2.bitwise_or(horizontal, vertical),
        cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)),
        iterations=2,
    )
    contornos, _ = cv2.findContours(grade, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    h, w = gray.shape[:2]
    candidatos = []
    for contorno in contornos:
        x, y, bw, bh = cv2.boundingRect(contorno)
        if bw >= max(80, int(w * 0.18)) and bh >= max(60, int(h * 0.12)):
            candidatos.append((x, y, bw, bh))
    candidatos.sort(key=lambda item: item[2] * item[3], reverse=True)
    saida = []
    for candidato in candidatos:
        x, y, bw, bh = candidato
        if any(
            abs(x - ox) < max(12, w * 0.03)
            and abs(y - oy) < max(12, h * 0.03)
            and abs(bw - ow) < max(30, w * 0.08)
            for ox, oy, ow, oh in saida
        ):
            continue
        saida.append(candidato)
        if len(saida) >= 8:
            break
    return sorted(saida, key=lambda item: (item[1], item[0]))


def _linhas_em_tabela(gray: np.ndarray, eixo: str) -> List[int]:
    _, horizontal, vertical = _linhas_grade(gray)
    mascara = horizontal if eixo == "horizontal" else vertical
    projecao = (mascara > 0).sum(axis=1 if eixo == "horizontal" else 0)
    minimo = max(8, int((gray.shape[1] if eixo == "horizontal" else gray.shape[0]) * 0.10))
    indices = np.where(projecao >= minimo)[0]
    return _agrupar_indices(indices, tolerancia=max(3, min(gray.shape) // 250))


def _ocupacao(celula: np.ndarray) -> float:
    if celula.size == 0:
        return 0.0
    gray = celula if celula.ndim == 2 else _gray(celula)
    _, binaria = cv2.threshold(gray, 185, 255, cv2.THRESH_BINARY_INV)
    h, w = gray.shape[:2]
    margem_x, margem_y = max(2, int(w * 0.12)), max(2, int(h * 0.16))
    if w > margem_x * 2 and h > margem_y * 2:
        binaria = binaria[margem_y:h - margem_y, margem_x:w - margem_x]
    return float(np.count_nonzero(binaria)) / float(max(1, binaria.size))


def _divisoes_uniformes(linhas: List[int], limite: int) -> List[int]:
    linhas = sorted(set(int(v) for v in linhas if 0 <= int(v) <= limite))
    if len(linhas) >= 3:
        return linhas
    return []


def _analisar_tabela(gray: np.ndarray, tabela: Tuple[int, int, int, int], indice: int) -> Optional[Dict[str, Any]]:
    x, y, w, h = tabela
    recorte = gray[y:y + h, x:x + w]
    linhas_y = _divisoes_uniformes(_linhas_em_tabela(recorte, "horizontal"), h)
    linhas_x = _divisoes_uniformes(_linhas_em_tabela(recorte, "vertical"), w)
    if len(linhas_y) < 3 or len(linhas_x) < 3:
        return None

    linhas_dados = linhas_y[1:] if len(linhas_y) > 3 else linhas_y
    larguras = np.diff(linhas_x)
    mediana_largura = float(np.median(larguras)) if len(larguras) else 0.0
    # A primeira coluna estreita normalmente contém dia/data. Em modelos que
    # usam a mesma largura das colunas de horário, compara-se a ocupação: a
    # coluna de dia costuma ter somente um número curto e fica muito menos
    # preenchida que as colunas de batidas.
    primeira_e_dia = len(linhas_x) >= 4 and float(larguras[0]) < mediana_largura * 0.80
    if not primeira_e_dia and len(linhas_x) >= 4 and len(linhas_dados) >= 2:
        primeiras = []
        demais = []
        for row_idx in range(len(linhas_dados) - 1):
            y1, y2 = linhas_dados[row_idx], linhas_dados[row_idx + 1]
            primeiras.append(_ocupacao(recorte[y1:y2, linhas_x[0]:linhas_x[1]]))
            demais.extend(
                _ocupacao(recorte[y1:y2, linhas_x[col]:linhas_x[col + 1]])
                for col in range(1, len(linhas_x) - 1)
            )
        if primeiras and demais and float(np.median(primeiras)) < max(0.012, float(np.median(demais)) * 0.55):
            primeira_e_dia = True
    inicio_coluna = 1 if primeira_e_dia else 0
    quantidade_colunas = len(linhas_x) - 1 - inicio_coluna
    if quantidade_colunas < 1 or quantidade_colunas > 12:
        return None

    detalhes = []
    qtd_individuais = 0
    dias_completos = []
    dias_incompletos = []
    dias_repouso = []
    for row_idx in range(len(linhas_dados) - 1):
        y1, y2 = linhas_dados[row_idx], linhas_dados[row_idx + 1]
        if y2 - y1 < 8:
            continue
        celulas = []
        for col_idx in range(inicio_coluna, len(linhas_x) - 1):
            x1, x2 = linhas_x[col_idx], linhas_x[col_idx + 1]
            densidade = _ocupacao(recorte[y1:y2, x1:x2])
            preenchida = densidade >= (0.024 if min(x2 - x1, y2 - y1) >= 32 else 0.030)
            celulas.append({
                "indice": col_idx - inicio_coluna + 1,
                "campo": f"horario_{col_idx - inicio_coluna + 1}",
                "preenchida": bool(preenchida),
                "densidade": round(densidade, 4),
            })
        quantidade = sum(1 for celula in celulas if celula["preenchida"])
        qtd_individuais += quantidade
        dia = str(row_idx + 1).zfill(2)
        if quantidade == 0:
            status = "repouso_ou_sem_marcacao"
            dias_repouso.append(dia)
        elif quantidade == len(celulas):
            status = "completo"
            dias_completos.append(dia)
        else:
            status = "incompleto"
            dias_incompletos.append(dia)
        detalhes.append({
            "dia": dia,
            "tabela": indice,
            "celulas": celulas,
            "qtd_marcacoes": quantidade,
            "status": status,
        })

    if not detalhes or qtd_individuais == 0:
        return None
    regularidade_y = 1.0 - min(1.0, float(np.std(np.diff(linhas_dados))) / max(1.0, float(np.mean(np.diff(linhas_dados))))) if len(linhas_dados) > 2 else 0.5
    return {
        "indice": indice,
        "tabela": list(tabela),
        "dias": detalhes,
        "qtd_marcacoes": qtd_individuais,
        "qtd_dias_completos": len(dias_completos),
        "dias_completos": dias_completos,
        "dias_incompletos": dias_incompletos,
        "dias_repouso": dias_repouso,
        "quantidade_colunas_horario": quantidade_colunas,
        "confianca": round(max(0.0, min(1.0, 0.55 + regularidade_y * 0.35)), 4),
        "geometria": {"linhas": linhas_y, "colunas": linhas_x},
    }


def analisar_marcacoes_adaptativas(imagem: Any) -> Dict[str, Any]:
    """Analisa tabelas com quantidade variável de colunas e blocos."""
    gray = _gray(imagem)
    if gray is None:
        return {"disponivel": False, "motivo": "imagem vazia"}
    blocos = detectar_blocos_documento(gray)
    tabelas = _candidatos_tabela(gray)
    if not tabelas:
        tabelas = blocos
    analises = []
    for indice, tabela in enumerate(tabelas):
        analise = _analisar_tabela(gray, tabela, indice + 1)
        if analise:
            analises.append(analise)
    if not analises:
        return {"disponivel": False, "motivo": "nenhuma grade adaptativa identificada", "blocos": blocos}
    dias = [dia for analise in analises for dia in analise["dias"]]
    return {
        "disponivel": True,
        "metodo": "grade_adaptativa_perspectiva_celulas",
        "blocos": [list(item) for item in blocos],
        "tabelas": analises,
        "dias": dias,
        "qtd_marcacoes_individuais": sum(item["qtd_marcacoes"] for item in analises),
        "qtd_dias_completos": sum(item["qtd_dias_completos"] for item in analises),
        "dias_completos": [dia for item in analises for dia in item["dias_completos"]],
        "dias_incompletos": [dia for item in analises for dia in item["dias_incompletos"]],
        "dias_repouso": [dia for item in analises for dia in item["dias_repouso"]],
        "confianca": round(sum(item["confianca"] for item in analises) / len(analises), 4),
    }
