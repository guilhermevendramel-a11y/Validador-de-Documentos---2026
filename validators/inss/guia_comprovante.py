import re
import unicodedata

from utils.ocr.ocr_inss import extrair_competencia_do_texto


_SUFIXOS_EMPRESA = (
    "LTDA",
    "EIRELI",
    "ME",
    "EPP",
    "S/A",
    "S A",
    "SA",
    "LIMITADA",
    "SOCIEDADE",
    "CONSULTORIA",
    "SERVICOS",
    "SERVICOS TECNICOS",
    "SERVICOS TECNICOS LTDA",
)


def normalizar_valor(valor):
    if valor is None or valor == "":
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    try:
        return float(str(valor).replace(".", "").replace(",", "."))
    except (TypeError, ValueError):
        return None


def _normalizar_linha(texto):
    return re.sub(r"\s+", " ", str(texto or "")).strip()


def _normalizar_busca(texto):
    texto = unicodedata.normalize("NFKD", str(texto or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = texto.replace("�", "")
    return re.sub(r"\s+", " ", texto.upper()).strip()


def _extrair_numero_documento(texto):
    texto_busca = _normalizar_busca(texto)
    padroes = (
        r"N(?:UMERO|O)\s+DO\s+DOCUMENTO\s*[:\s]*([0-9][0-9./-]+)",
        r"N(?:UMERO|O)\s*[:\s]*([0-9][0-9./-]+)",
    )
    for padrao in padroes:
        match = re.search(padrao, texto_busca)
        if match:
            return match.group(1).strip()
    return None


def _extrair_valor_rotulado(texto, rotulos):
    texto_busca = _normalizar_busca(texto)
    for rotulo in rotulos:
        match = re.search(
            rf"{rotulo}[^0-9]{{0,20}}(?:R\$\s*)?(\d{{1,3}}(?:\.\d{{3}})*,\d{{2}})",
            texto_busca,
        )
        if match:
            return match.group(1)
    return None


def _paginas_do_documento(paginas_ou_texto):
    if isinstance(paginas_ou_texto, dict):
        paginas_ou_texto = paginas_ou_texto.get("paginas") or paginas_ou_texto.get("texto")

    if isinstance(paginas_ou_texto, (list, tuple)):
        return [
            {
                "pagina": int(item.get("pagina") or indice + 1),
                "texto": item.get("texto", "") or "",
            }
            for indice, item in enumerate(paginas_ou_texto)
            if isinstance(item, dict)
        ]

    return [
        {"pagina": indice + 1, "texto": texto}
        for indice, texto in enumerate(str(paginas_ou_texto or "").split("\f"))
    ]


def _eh_pagina_guia(texto):
    texto_busca = _normalizar_busca(texto)
    return bool(
        re.search(r"VALOR\s+TOTAL\s+DO\s+DOCUMENTO", texto_busca)
        and re.search(r"DOCUMENTO\s+DE\s+ARRECADACAO|DARF", texto_busca)
    )


def _eh_pagina_comprovante(texto):
    texto_busca = _normalizar_busca(texto)
    return bool(
        re.search(r"COMPROVANTE\s+DE\s+PAGAMENTO", texto_busca)
        and re.search(r"VALOR\s+(?:TOTAL|PAGO)", texto_busca)
    )


def _parece_nome_empresa(texto):
    linha = _normalizar_linha(texto)
    if not linha or len(linha) < 5:
        return False
    if re.search(r"\d", linha):
        return False

    linha_u = linha.upper()
    if any(
        termo in linha_u
        for termo in [
            "VALOR",
            "COMPET",
            "RECIBO",
            "DCTF",
            "GUIA",
            "PAGAMENTO",
            "DATA",
            "AUTENTICA",
            "DOCUMENTO",
        ]
    ):
        return False

    return any(suf in linha_u for suf in _SUFIXOS_EMPRESA)


def _extrair_empresa_nome(texto):
    linhas = [l.strip() for l in (texto or "").splitlines() if l.strip()]
    texto_upper = texto.upper()

    rotulos = [
        r"RAZ[ÃA]O\s+SOCIAL[:\s]+(.+)",
        r"NOME\s+DO\s+CONTRIBUINTE[:\s]+(.+)",
        r"NOME\s+EMPRESARIAL[:\s]+(.+)",
        r"EMPRESA[:\s]+(.+)",
    ]

    for padrao in rotulos:
        m = re.search(padrao, texto_upper)
        if m:
            candidato = _normalizar_linha(m.group(1))
            if candidato and _parece_nome_empresa(candidato):
                return candidato

    m_cnpj = re.search(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}", texto)
    if m_cnpj:
        indice_linha = None
        for i, linha in enumerate(linhas):
            if m_cnpj.group() in linha:
                indice_linha = i
                break

        if indice_linha is not None:
            janela = linhas[max(0, indice_linha - 4) : indice_linha + 3]
            for candidato in janela:
                candidato = _normalizar_linha(candidato)
                if _parece_nome_empresa(candidato):
                    return candidato

    for linha in linhas:
        candidato = _normalizar_linha(linha)
        if _parece_nome_empresa(candidato):
            return candidato

    return None


def validar_guia_comprovante(texto: str, competencia_esperada: str):
    texto_upper = texto.upper()

    # ========================================================
    # 1. EMPRESA
    # ========================================================
    empresa_cnpj = None
    empresa_nome = _extrair_empresa_nome(texto)
    m_cnpj = re.search(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}", texto)
    if m_cnpj:
        empresa_cnpj = m_cnpj.group()

    # ========================================================
    # 2. COMPETENCIA
    # ========================================================
    competencia = extrair_competencia_do_texto(texto)

    if not competencia:
        meses_map = {
            "JANEIRO": "01",
            "FEVEREIRO": "02",
            "MARCO": "03",
            "ABRIL": "04",
            "MAIO": "05",
            "JUNHO": "06",
            "JULHO": "07",
            "AGOSTO": "08",
            "SETEMBRO": "09",
            "OUTUBRO": "10",
            "NOVEMBRO": "11",
            "DEZEMBRO": "12",
        }

        m_periodo = re.search(
            r"PER[ÃI]ODO\s+DE\s+APURA[Ã‡C][ÃƒA]O\s*\n?\s*([A-Z]+)/(\d{4})",
            texto_upper,
        )

        if m_periodo:
            mes_nome = m_periodo.group(1).strip()
            ano = m_periodo.group(2).strip()
            mes_num = meses_map.get(mes_nome)
            if mes_num:
                competencia = f"{mes_num}/{ano}"

    if not competencia:
        m_pa = re.search(r"PA:(\d{2}/\d{4})", texto_upper)
        if m_pa:
            competencia = m_pa.group(1)

    # ========================================================
    # 3. VALOR DA GUIA
    # ========================================================
    valor_guia = None

    m_total = re.search(
        r"VALOR\s+TOTAL\s+DO\s+DOCUMENTO\s*\n?\s*(\d{1,3}(?:\.\d{3})*,\d{2})",
        texto_upper,
    )

    if m_total:
        valor_guia = m_total.group(1)
    else:
        m_generico = re.search(
            r"VALOR[:\s]+(?:R\$)?\s*(\d{1,3}(?:\.\d{3})*,\d{2})",
            texto_upper,
        )
        if m_generico:
            valor_guia = m_generico.group(1)

    # ========================================================
    # 4. DATA DE PAGAMENTO
    # ========================================================
    data_pagamento = None
    m_data = re.search(
        r"(DATA\s+D[EO]\s+PAGAMENTO|PAGO\s+EM|DATA\s+DE\s+D[Ã‰E]BITO|DATA/HORA\s+DA\s+OPERA[Ã‡C][ÃƒA]O)[^\d]*(\d{2}/\d{2}/\d{4})",
        texto_upper,
    )
    if m_data:
        data_pagamento = m_data.group(2)

    # ========================================================
    # 5. VALOR PAGO (COMPROVANTE)
    # ========================================================
    valor_pago = None
    padroes_comprovante = [
        r"VALOR\s+PAGO[:\s]+(?:R\$)?\s*(\d{1,3}(?:\.\d{3})*,\d{2})",
        r"VALOR\s+DA\s+TRANSA[Ã‡C][AÃƒ]O[:\s]+(?:R\$)?\s*(\d{1,3}(?:\.\d{3})*,\d{2})",
        r"VALOR\s+FINAL[:\s]+(?:R\$)?\s*(\d{1,3}(?:\.\d{3})*,\d{2})",
        r"VALOR\s+TOTAL[:\s]+(?:R\$)?\s*(\d{1,3}(?:\.\d{3})*,\d{2})",
    ]
    for padrao in padroes_comprovante:
        m_pago = re.search(padrao, texto_upper)
        if m_pago:
            valor_pago = m_pago.group(1)
            break

    if not valor_pago:
        valor_pago = valor_guia

    pagamento_identificado = bool(valor_pago or data_pagamento)

    return {
        "empresa": empresa_nome or empresa_cnpj,
        "empresa_nome": empresa_nome,
        "cnpj": empresa_cnpj,
        "competencia": competencia,
        "valor_pago": valor_pago,
        "valor_comprovante": valor_pago,
        "valor_guia": valor_guia,
        "data_pagamento": data_pagamento,
        "pagamento_identificado": pagamento_identificado,
        "valores_coerentes": True if valor_pago == valor_guia else False,
        "valor": valor_guia or valor_pago,
        "erro": not bool(valor_guia and competencia),
    }


def validar_guias_comprovantes(paginas_ou_texto, competencia_esperada):
    """Consolida várias guias e seus comprovantes sem duplicar páginas.

    Uma guia DARF pode ocupar várias páginas, mas somente a página que contém
    ``Valor Total do Documento`` representa uma guia nova. As páginas de
    comprovante são vinculadas pelo número do documento; quando o OCR não
    capturar esse número, o valor é usado como fallback.
    """
    paginas = _paginas_do_documento(paginas_ou_texto)
    guias_brutas = []
    comprovantes_brutos = []

    for pagina in paginas:
        texto = pagina["texto"]
        numero_documento = _extrair_numero_documento(texto)

        if _eh_pagina_guia(texto):
            dados = validar_guia_comprovante(texto, competencia_esperada)
            valor_guia = normalizar_valor(dados.get("valor_guia") or dados.get("valor"))
            if valor_guia is not None:
                guias_brutas.append(
                    {
                        "pagina_guia": pagina["pagina"],
                        "numero_documento": numero_documento,
                        "valor_guia": valor_guia,
                        "empresa": dados.get("empresa_nome") or dados.get("empresa"),
                        "cnpj": dados.get("cnpj"),
                        "competencia": dados.get("competencia"),
                    }
                )

        if _eh_pagina_comprovante(texto):
            valor_comprovante = _extrair_valor_rotulado(
                texto,
                (
                    r"VALOR\s+TOTAL",
                    r"VALOR\s+PAGO",
                    r"VALOR",
                ),
            )
            valor_comprovante = normalizar_valor(valor_comprovante)
            if valor_comprovante is not None:
                dados = validar_guia_comprovante(texto, competencia_esperada)
                comprovantes_brutos.append(
                    {
                        "pagina_comprovante": pagina["pagina"],
                        "numero_documento": numero_documento,
                        "valor_comprovante": valor_comprovante,
                        "data_pagamento": dados.get("data_pagamento"),
                        "empresa": dados.get("empresa_nome") or dados.get("empresa"),
                        "cnpj": dados.get("cnpj"),
                    }
                )

    # Deduplica a página principal de cada DARF. As páginas seguintes da
    # composição não têm o rótulo do valor total e, portanto, não entram aqui.
    guias = []
    vistos_guias = set()
    for guia in guias_brutas:
        chave = guia.get("numero_documento") or (
            guia.get("valor_guia"),
            guia.get("cnpj"),
            guia.get("pagina_guia"),
        )
        if chave in vistos_guias:
            continue
        vistos_guias.add(chave)
        guias.append(guia)

    comprovantes = []
    vistos_comprovantes = set()
    for comprovante in comprovantes_brutos:
        chave = comprovante.get("numero_documento") or (
            comprovante.get("valor_comprovante"),
            comprovante.get("pagina_comprovante"),
        )
        if chave in vistos_comprovantes:
            continue
        vistos_comprovantes.add(chave)
        comprovantes.append(comprovante)

    comprovantes_por_numero = {
        item.get("numero_documento"): item
        for item in comprovantes
        if item.get("numero_documento")
    }
    comprovantes_disponiveis = list(comprovantes)
    itens = []

    for guia in guias:
        comprovante = None
        numero_documento = guia.get("numero_documento")
        if numero_documento:
            comprovante = comprovantes_por_numero.get(numero_documento)
            if comprovante in comprovantes_disponiveis:
                comprovantes_disponiveis.remove(comprovante)

        if comprovante is None:
            candidatos = [
                item
                for item in comprovantes_disponiveis
                if abs(item["valor_comprovante"] - guia["valor_guia"]) <= 0.02
            ]
            if candidatos:
                comprovante = candidatos[0]
                comprovantes_disponiveis.remove(comprovante)

        item = {
            **guia,
            "pagina_comprovante": comprovante.get("pagina_comprovante") if comprovante else None,
            "valor_comprovante": comprovante.get("valor_comprovante") if comprovante else None,
            "data_pagamento": comprovante.get("data_pagamento") if comprovante else None,
            "pagamento_identificado": bool(comprovante),
            "valor_ok": bool(
                comprovante
                and abs(comprovante["valor_comprovante"] - guia["valor_guia"]) <= 0.02
            ),
        }
        itens.append(item)

    total_guias = round(sum(item["valor_guia"] for item in guias), 2)
    total_comprovantes = round(
        sum(item["valor_comprovante"] for item in itens if item.get("valor_comprovante") is not None),
        2,
    )
    pendentes = [
        item.get("numero_documento") or f"página {item.get('pagina_guia')}"
        for item in itens
        if not item.get("pagamento_identificado")
    ]

    primeiro = guias[0] if guias else {}
    data_pagamentos = [item.get("data_pagamento") for item in itens if item.get("data_pagamento")]

    return {
        "empresa": primeiro.get("empresa"),
        "empresa_nome": primeiro.get("empresa"),
        "cnpj": primeiro.get("cnpj"),
        "competencia": primeiro.get("competencia"),
        "valor_guia": total_guias if guias else None,
        "valor": total_guias if guias else None,
        "valor_comprovante": total_comprovantes if itens else None,
        "valor_pago": total_comprovantes if itens else None,
        "data_pagamento": data_pagamentos[0] if data_pagamentos else None,
        "pagamento_identificado": bool(guias) and not pendentes,
        "valores_coerentes": bool(guias) and not pendentes and all(item["valor_ok"] for item in itens),
        "erro": not bool(guias),
        "guias": itens,
        "comprovantes": comprovantes,
        "consolidacao": {
            "qtd_guias": len(guias),
            "qtd_comprovantes": len(comprovantes),
            "qtd_guias_com_comprovante": sum(1 for item in itens if item.get("pagamento_identificado")),
            "total_guias": total_guias if guias else None,
            "total_comprovantes": total_comprovantes if itens else None,
            "guias_sem_comprovante": pendentes,
            "comprovantes_sem_guia": [
                item.get("numero_documento") or f"página {item.get('pagina_comprovante')}"
                for item in comprovantes_disponiveis
            ],
        },
    }
