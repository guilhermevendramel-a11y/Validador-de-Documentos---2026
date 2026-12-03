"""Analise geométrica de tabelas de cartão ponto escaneado.

O módulo trabalha em dois níveis: primeiro encontra a grade e a geometria das
duas quinzenas; depois mede tinta dentro das células, sem exigir que o OCR
consiga reconhecer o horário manuscrito.
"""

import math
from itertools import combinations

import cv2
import numpy as np


def _bandas(projecao, minimo, salto=3):
    indices = np.where(np.asarray(projecao) >= float(minimo))[0]
    if len(indices) == 0:
        return []
    grupos = []
    inicio = anterior = int(indices[0])
    for valor in indices[1:]:
        valor = int(valor)
        if valor > anterior + salto:
            grupos.append((inicio, anterior))
            inicio = valor
        anterior = valor
    grupos.append((inicio, anterior))
    return [((a + b) // 2, b - a + 1) for a, b in grupos]


def _linha_mask(gray):
    _, binaria = cv2.threshold(gray, 190, 255, cv2.THRESH_BINARY_INV)
    altura, largura = gray.shape[:2]
    horizontal = cv2.morphologyEx(
        binaria,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (max(25, largura // 80), 1)),
    )
    vertical = cv2.morphologyEx(
        binaria,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(25, altura // 80))),
    )
    return binaria, horizontal, vertical


def _ordenar_pontos_quadrilatero(pontos):
    pontos = np.asarray(pontos, dtype=np.float32).reshape(4, 2)
    soma = pontos.sum(axis=1)
    diferenca = np.diff(pontos, axis=1).reshape(-1)
    return np.array([
        pontos[np.argmin(soma)],
        pontos[np.argmin(diferenca)],
        pontos[np.argmax(soma)],
        pontos[np.argmax(diferenca)],
    ], dtype=np.float32)


def corrigir_perspectiva_cartao(crop):
    """Retifica o bloco da quinzena usando quadrilátero ou deskew automático.

    Cartões fotografados/escaneados nem sempre preservam um contorno fechado.
    Por isso a rotina tenta primeiro uma transformação projectiva e, quando o
    contorno está incompleto, aplica uma rotação calculada pelas linhas da
    própria grade. Em ambos os casos a geometria é recalculada após a correção.
    """
    if crop is None or getattr(crop, "size", 0) == 0:
        return crop, {"aplicada": False, "metodo": "sem_imagem", "angulo": 0.0}
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if len(crop.shape) == 3 else crop.copy()
    altura, largura = gray.shape[:2]
    _, binaria = cv2.threshold(gray, 205, 255, cv2.THRESH_BINARY_INV)
    fechamento = cv2.morphologyEx(
        binaria,
        cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_RECT, (max(7, largura // 180), max(7, altura // 220))),
    )
    contornos, _ = cv2.findContours(fechamento, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    melhor_quad = None
    melhor_area = 0.0
    area_pagina = float(largura * altura)
    for contorno in contornos:
        area = float(cv2.contourArea(contorno))
        if area < area_pagina * 0.35 or area <= melhor_area:
            continue
        perimetro = cv2.arcLength(contorno, True)
        aproximado = cv2.approxPolyDP(contorno, 0.025 * perimetro, True)
        if len(aproximado) != 4 or not cv2.isContourConvex(aproximado):
            continue
        quad = _ordenar_pontos_quadrilatero(aproximado.reshape(4, 2))
        largura_a = np.linalg.norm(quad[1] - quad[0])
        largura_b = np.linalg.norm(quad[2] - quad[3])
        altura_a = np.linalg.norm(quad[3] - quad[0])
        altura_b = np.linalg.norm(quad[2] - quad[1])
        destino_largura = max(1, int(round(max(largura_a, largura_b))))
        destino_altura = max(1, int(round(max(altura_a, altura_b))))
        if destino_largura < largura * 0.45 or destino_altura < altura * 0.45:
            continue
        melhor_quad = (quad, destino_largura, destino_altura)
        melhor_area = area

    if melhor_quad:
        quad, destino_largura, destino_altura = melhor_quad
        destino = np.array([
            [0, 0],
            [destino_largura - 1, 0],
            [destino_largura - 1, destino_altura - 1],
            [0, destino_altura - 1],
        ], dtype=np.float32)
        matriz = cv2.getPerspectiveTransform(quad, destino)
        corrigida = cv2.warpPerspective(gray, matriz, (destino_largura, destino_altura), borderValue=255)
        return corrigida, {
            "aplicada": True,
            "metodo": "perspectiva_quadrilateral",
            "angulo": 0.0,
            "tamanho": [destino_largura, destino_altura],
        }

    # Fallback para scans sem borda fechada: estima a inclinação pelas linhas
    # horizontais longas da grade e gira sem descartar o conteúdo.
    linhas = cv2.HoughLinesP(
        binaria,
        1,
        np.pi / 180.0,
        threshold=max(30, int(min(largura, altura) * 0.04)),
        minLineLength=max(40, int(largura * 0.35)),
        maxLineGap=max(20, int(largura * 0.04)),
    )
    angulos = []
    if linhas is not None:
        for linha in linhas:
            x1, y1, x2, y2 = map(int, linha[0])
            angulo = math.degrees(math.atan2(y2 - y1, x2 - x1))
            if abs(angulo) <= 8.0 or abs(abs(angulo) - 180.0) <= 8.0:
                comprimento = math.hypot(x2 - x1, y2 - y1)
                angulos.extend([angulo] * max(1, int(comprimento / max(1, largura * 0.08))))
    angulo = float(np.median(angulos)) if angulos else 0.0
    if abs(angulo) < 0.15:
        return gray, {"aplicada": False, "metodo": "sem_inclinacao", "angulo": round(angulo, 3)}
    matriz = cv2.getRotationMatrix2D((largura / 2.0, altura / 2.0), angulo, 1.0)
    cos = abs(matriz[0, 0])
    sen = abs(matriz[0, 1])
    nova_largura = int((altura * sen) + (largura * cos))
    nova_altura = int((altura * cos) + (largura * sen))
    matriz[0, 2] += (nova_largura / 2.0) - largura / 2.0
    matriz[1, 2] += (nova_altura / 2.0) - altura / 2.0
    corrigida = cv2.warpAffine(gray, matriz, (nova_largura, nova_altura), borderValue=255)
    return corrigida, {"aplicada": True, "metodo": "deskew_hough", "angulo": round(angulo, 3)}


def remover_grade_cartao(crop):
    """Remove linhas longas da grade e preserva os componentes manuscritos."""
    if crop is None or getattr(crop, "size", 0) == 0:
        return None
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if len(crop.shape) == 3 else crop.copy()
    _, horizontal, vertical = _linha_mask(gray)
    _, binaria = cv2.threshold(gray, 170, 255, cv2.THRESH_BINARY_INV)
    limpa = cv2.subtract(binaria, horizontal)
    limpa = cv2.subtract(limpa, vertical)

    num, labels, stats, _ = cv2.connectedComponentsWithStats(limpa, 8)
    resultado = np.zeros_like(limpa)
    area_min = max(8, int(crop.shape[0] * crop.shape[1] * 0.000002))
    for indice in range(1, num):
        area = int(stats[indice, cv2.CC_STAT_AREA])
        largura = int(stats[indice, cv2.CC_STAT_WIDTH])
        altura = int(stats[indice, cv2.CC_STAT_HEIGHT])
        if area >= area_min and largura >= 2 and altura >= 3:
            resultado[labels == indice] = 255
    return resultado


def _blocos_grade(gray):
    _, horizontal, vertical = _linha_mask(gray)
    grade = cv2.bitwise_or(horizontal, vertical)
    grade = cv2.dilate(grade, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)), iterations=2)
    contornos, _ = cv2.findContours(grade, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    altura, largura = gray.shape[:2]
    candidatos = []
    for contorno in contornos:
        x, y, w, h = cv2.boundingRect(contorno)
        if w < largura * 0.22 or h < altura * 0.45:
            continue
        if w * h < largura * altura * 0.08:
            continue
        candidatos.append((x, y, w, h))
    candidatos.sort(key=lambda item: item[2] * item[3], reverse=True)
    escolhidos = []
    for candidato in candidatos:
        x, y, w, h = candidato
        if any(abs(x - ox) < largura * 0.04 and abs(y - oy) < altura * 0.04 for ox, oy, _, _ in escolhidos):
            continue
        escolhidos.append(candidato)
        if len(escolhidos) == 2:
            break
    return sorted(escolhidos, key=lambda item: item[0]), horizontal, vertical


def _escolher_sequencia(bandas, quantidade, limite_inferior=0):
    centros = [int(b[0]) for b in bandas if int(b[0]) >= limite_inferior]
    if len(centros) < quantidade:
        return None
    melhor = None
    for inicio in range(0, len(centros) - quantidade + 1):
        trecho = centros[inicio:inicio + quantidade]
        gaps = np.diff(trecho)
        if len(gaps) == 0 or np.any(gaps < 8) or np.any(gaps > 260):
            continue
        mediana = float(np.median(gaps))
        if mediana <= 0:
            continue
        variacao = float(np.std(gaps) / mediana)
        # Linhas de dados têm espaçamento quase uniforme; cabeçalhos
        # irregulares recebem uma pontuação pior.
        score = variacao + (0.08 if trecho[0] < limite_inferior else 0.0)
        if melhor is None or score < melhor[0]:
            melhor = (score, trecho)
    return list(melhor[1]) if melhor else None


def _agrupar_linhas_hough(gray, orientacao, comprimento_minimo):
    """Retorna centros de linhas longas, agrupando vários segmentos da mesma linha."""
    _, binaria = cv2.threshold(gray, 205, 255, cv2.THRESH_BINARY_INV)
    altura, largura = gray.shape[:2]
    linhas = cv2.HoughLinesP(
        binaria,
        1,
        np.pi / 180.0,
        threshold=max(30, int(min(largura, altura) * 0.035)),
        minLineLength=max(30, int(comprimento_minimo)),
        maxLineGap=max(18, int(min(largura, altura) * 0.035)),
    )
    segmentos = []
    if linhas is None:
        return []
    for linha in linhas:
        x1, y1, x2, y2 = map(int, linha[0])
        angulo = abs(math.degrees(math.atan2(y2 - y1, x2 - x1)))
        comprimento = math.hypot(x2 - x1, y2 - y1)
        if orientacao == "horizontal":
            valido = angulo <= 8.0 or abs(angulo - 180.0) <= 8.0
            centro = (y1 + y2) / 2.0
        else:
            valido = abs(angulo - 90.0) <= 8.0
            centro = (x1 + x2) / 2.0
        if valido and comprimento >= comprimento_minimo:
            segmentos.append((float(centro), float(comprimento)))
    segmentos.sort(key=lambda item: item[0])
    grupos = []
    tolerancia = max(8.0, min(largura, altura) * 0.006)
    for centro, comprimento in segmentos:
        if not grupos or centro - grupos[-1][-1][0] > tolerancia:
            grupos.append([])
        grupos[-1].append((centro, comprimento))
    resultado = []
    for grupo in grupos:
        peso = sum(item[1] for item in grupo)
        centro = sum(item[0] * item[1] for item in grupo) / max(1.0, peso)
        resultado.append({
            "centro": int(round(centro)),
            "comprimento": int(round(max(item[1] for item in grupo))),
        })
    return resultado


def _escolher_grade_uniforme(candidatos, quantidade, minimo_gap, maximo_gap, preferir_inicio=True):
    centros = [int(item["centro"] if isinstance(item, dict) else item) for item in candidatos]
    if len(centros) < quantidade:
        return None
    melhor = None
    for inicio in range(0, len(centros) - quantidade + 1):
        trecho = centros[inicio:inicio + quantidade]
        gaps = np.diff(trecho)
        if len(gaps) != quantidade - 1 or np.any(gaps < minimo_gap) or np.any(gaps > maximo_gap):
            continue
        mediana = float(np.median(gaps))
        variacao = float(np.std(gaps) / max(1.0, mediana))
        # Uma sequência que começa antes e cobre a maior extensão tende a ser
        # a grade de dados; títulos e subtabelas têm espaçamento irregular.
        score = variacao - (float(trecho[-1] - trecho[0]) / 100000.0)
        if preferir_inicio:
            # A primeira linha interna da grade fica antes das demais quatro
            # linhas de horário. Sem este peso, uma subsequência perfeita que
            # começa na coluna da tarde poderia ser escolhida por engano.
            score += float(trecho[0]) / 1000.0
        if melhor is None or score < melhor[0]:
            melhor = (score, trecho)
    return list(melhor[1]) if melhor else None


def _detectar_linhas_dados(gray, quantidade):
    candidatos = _agrupar_linhas_hough(gray, "horizontal", max(40, int(gray.shape[1] * 0.52)))
    # A 1ª quinzena tem uma linha física vazia logo abaixo do cabeçalho; ela
    # é descartada para que os 15 dias sejam associados às células corretas.
    limite_relativo = 0.35 if quantidade == 16 else 0.32
    limite = int(gray.shape[0] * limite_relativo)
    candidatos = [item for item in candidatos if int(item["centro"]) >= limite]
    linhas = _escolher_grade_uniforme(candidatos, quantidade, 45, 145)
    if linhas:
        return linhas
    # Fallback para scans com linhas curtas ou muito apagadas. A projeção
    # ainda é usada, mas a sequência continua sendo validada pelo espaçamento.
    _, horizontal, _ = _linha_mask(gray)
    proj = (horizontal > 0).sum(axis=1)
    bandas = _bandas(proj, max(15, int(gray.shape[1] * 0.10)), salto=5)
    bandas = [b for b in bandas if int(b[0]) >= int(gray.shape[0] * limite_relativo)]
    return _escolher_grade_uniforme([{"centro": b[0]} for b in bandas], quantidade, 45, 145)


def _limites_colunas(gray):
    candidatos = _agrupar_linhas_hough(gray, "vertical", max(35, int(gray.shape[0] * 0.25)))
    # As quatro colunas de horários são as cinco linhas verticais internas mais
    # regulares. As colunas de extras ficam fora e não interferem na contagem.
    linhas = _escolher_grade_subsequencia(candidatos, 5, 100, 240)
    if linhas:
        return linhas
    _, _, vertical = _linha_mask(gray)
    proj = (vertical > 0).sum(axis=0)
    bandas = _bandas(proj, max(20, int(gray.shape[0] * 0.10)), salto=5)
    return _escolher_grade_subsequencia([{"centro": b[0]} for b in bandas], 5, 100, 240)


def _escolher_grade_subsequencia(candidatos, quantidade, minimo_gap, maximo_gap):
    """Escolhe linhas regulares permitindo ignorar segmentos espúrios."""
    centros = [int(item["centro"] if isinstance(item, dict) else item) for item in candidatos]
    if len(centros) < quantidade:
        return None
    melhor = None
    for indices in combinations(range(len(centros)), quantidade):
        trecho = [centros[indice] for indice in indices]
        gaps = np.diff(trecho)
        if np.any(gaps < minimo_gap) or np.any(gaps > maximo_gap):
            continue
        mediana = float(np.median(gaps))
        variacao = float(np.std(gaps) / max(1.0, mediana))
        score = variacao + float(trecho[0]) / 1000.0 - float(trecho[-1] - trecho[0]) / 100000.0
        if melhor is None or score < melhor[0]:
            melhor = (score, trecho)
    return list(melhor[1]) if melhor else None


def _ocupacao(limpa, x1, y1, x2, y2):
    if x2 <= x1 or y2 <= y1:
        return 0.0
    altura, largura = limpa.shape[:2]
    margem_x = max(2, int((x2 - x1) * 0.12))
    margem_y = max(2, int((y2 - y1) * 0.16))
    xa, xb = max(0, x1 + margem_x), min(largura, x2 - margem_x)
    ya, yb = max(0, y1 + margem_y), min(altura, y2 - margem_y)
    roi = limpa[ya:yb, xa:xb]
    if roi.size == 0:
        return 0.0
    return float(np.mean(roi > 0))


def _classificar_celula(densidade, largura, altura):
    # O limiar é relativo ao tamanho da célula; traços isolados e sujeira
    # ficam abaixo dele, enquanto horários manuscritos ocupam vários pixels.
    # A remoção de grade pode deixar pequenos resíduos (< 2%). Marcação
    # manuscrita ocupa uma área significativamente maior no interior da célula.
    limiar = 0.028 if min(largura, altura) < 35 else 0.025
    return densidade >= limiar


def _analisar_bloco(gray, bloco, dias, quinzena):
    x, y, w, h = bloco
    faixa_y = gray[y:y + h, x:x + w]
    faixa_corrigida, perspectiva = corrigir_perspectiva_cartao(faixa_y)
    linhas = _detectar_linhas_dados(faixa_corrigida, len(dias) + 1)
    if not linhas:
        return None
    colunas = _limites_colunas(faixa_corrigida)
    if not colunas:
        return None
    limpa = remover_grade_cartao(faixa_corrigida)
    if limpa is None:
        return None

    detalhes = []
    preenchidas_total = 0
    dias_completos = []
    dias_incompletos = []
    dias_repouso = []
    # As cinco linhas internas delimitam as quatro células principais do dia.
    for indice, dia in enumerate(dias):
        y1, y2 = linhas[indice], linhas[indice + 1]
        celulas = []
        for coluna in range(4):
            x1, x2 = colunas[coluna], colunas[coluna + 1]
            densidade = _ocupacao(limpa, x1, y1, x2, y2)
            preenchida = _classificar_celula(densidade, x2 - x1, y2 - y1)
            celulas.append({
                "campo": ["entrada_manha", "saida_manha", "entrada_tarde", "saida_tarde"][coluna - 1],
                "preenchida": bool(preenchida),
                "densidade": round(densidade, 4),
            })
        quantidade = sum(1 for celula in celulas if celula["preenchida"])
        preenchidas_total += quantidade
        anotacao = ""
        if quantidade == 0:
            dias_repouso.append(dia)
            anotacao = "repouso_ou_sem_marcacao"
        elif quantidade == 4:
            dias_completos.append(dia)
            anotacao = "completo"
        else:
            dias_incompletos.append(dia)
            anotacao = "incompleto"
        detalhes.append({
            "dia": dia,
            "quinzena": quinzena,
            "celulas": celulas,
            "qtd_marcacoes": quantidade,
            "status": anotacao,
        })
    return {
        "quinzena": quinzena,
        "dias": detalhes,
        "qtd_marcacoes": preenchidas_total,
        "dias_completos": dias_completos,
        "dias_incompletos": dias_incompletos,
        "dias_repouso": dias_repouso,
        "confianca": min(1.0, len(detalhes) / max(1, len(dias))) * (1.0 if len(colunas) == 5 else 0.0),
        "geometria": {
            "bloco": list(bloco),
            "linhas": linhas,
            "colunas": colunas,
            "perspectiva": perspectiva,
        },
    }


def analisar_marcacoes_por_celulas(imagem):
    """Detecta a grade e retorna uma leitura detalhada por dia/célula."""
    if imagem is None or getattr(imagem, "size", 0) == 0:
        return {"disponivel": False, "motivo": "imagem vazia"}
    gray = cv2.cvtColor(imagem, cv2.COLOR_BGR2GRAY) if len(imagem.shape) == 3 else imagem.copy()
    # A API normalmente renderiza em 200 DPI, enquanto alguns fluxos locais
    # chegam a 350 DPI. Normalizar a altura mantém os kernels e os limiares
    # geométricos estáveis sem depender do DPI escolhido pelo chamador.
    altura_original = gray.shape[0]
    if altura_original < 2300:
        escala = 2500.0 / max(1.0, float(altura_original))
        gray = cv2.resize(gray, None, fx=escala, fy=escala, interpolation=cv2.INTER_CUBIC)
    blocos, _, _ = _blocos_grade(gray)
    if len(blocos) < 2:
        return {"disponivel": False, "motivo": "duas tabelas não identificadas", "blocos": blocos}
    blocos = sorted(blocos, key=lambda item: item[0])
    # No formulário, o bloco esquerdo é a 2ª quinzena e o direito a 1ª.
    analises = []
    configuracoes = [
        (blocos[0], list(range(16, 32)), "2ª quinzena"),
        (blocos[1], list(range(1, 16)), "1ª quinzena"),
    ]
    for bloco, dias, quinzena in configuracoes:
        analise = _analisar_bloco(gray, bloco, dias, quinzena)
        if analise:
            analises.append(analise)
    if len(analises) != 2:
        return {"disponivel": False, "motivo": "linhas/colunas da grade não identificadas", "blocos": blocos}
    detalhes = [dia for analise in analises for dia in analise["dias"]]
    dias_completos = [dia for analise in analises for dia in analise["dias_completos"]]
    dias_incompletos = [dia for analise in analises for dia in analise["dias_incompletos"]]
    dias_repouso = [dia for analise in analises for dia in analise["dias_repouso"]]
    return {
        "disponivel": True,
        "metodo": "grade_auto_perspectiva_celulas",
        "quinzenas": analises,
        "dias": detalhes,
        "qtd_marcacoes_individuais": sum(a["qtd_marcacoes"] for a in analises),
        "qtd_dias_completos": len(dias_completos),
        "dias_completos": dias_completos,
        "dias_incompletos": dias_incompletos,
        "dias_repouso": dias_repouso,
        "confianca": round(sum(a["confianca"] for a in analises) / 2.0, 4),
        "blocos": blocos,
    }
