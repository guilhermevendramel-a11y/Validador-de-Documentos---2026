import re
import unicodedata


SECOES_DCTFWEB = (
    (
        "Recibo de Entrega",
        re.compile(r"RECIBO\s+DE\s+ENTREGA"),
        (),
    ),
    (
        "Declaração Completa",
        re.compile(
            r"(?:RELAT(?:O)?RIO\s+DA\s+)?DECLAR(?:ACAO|AO)\s+COMPLETA"
        ),
        (re.compile(r"DADOS\s+INICIAIS"),),
    ),
    (
        "Relatório de Créditos",
        re.compile(r"RELAT(?:O)?RIO\s+(?:DE\s+)?CR(?:E)?DITOS?"),
        (
            re.compile(r"CREDITOS?\s+VINCULADOS?"),
            re.compile(r"CREDITOS?\s+DISPONIVEIS?"),
        ),
    ),
    (
        "Relatório de Débitos",
        re.compile(r"RELAT(?:O)?RIO\s+(?:DE\s+)?D(?:E)?BITOS?"),
        (re.compile(r"DEBITO\s+APURADO\s+E\s+CREDITO\s+VINCULADO"),),
    ),
)


def _sem_acentos(texto):
    texto = unicodedata.normalize("NFKD", str(texto or ""))
    return "".join(c for c in texto if not unicodedata.combining(c))


def _normalizar_para_busca(texto):
    # OCR de PDFs escaneados pode devolver o caractere de substituição no
    # lugar de O/A/E. Removê-lo permite que os padrões tolerantes abaixo
    # reconheçam "RELAT�RIO" e "DECLARA��O".
    texto = str(texto or "").replace("�", "")
    texto = _sem_acentos(texto).upper()
    texto = re.sub(r"[^A-Z0-9/,:.\-\s]", " ", texto)
    return re.sub(r"\s+", " ", texto).strip()


def _paginas_do_texto(texto, paginas=None):
    if paginas:
        return [
            (int(pagina.get("pagina") or indice + 1), pagina.get("texto", ""))
            for indice, pagina in enumerate(paginas)
            if isinstance(pagina, dict)
        ]

    return [
        (indice + 1, pagina)
        for indice, pagina in enumerate(str(texto or "").split("\f"))
    ]


def _linhas_relevantes(texto_pagina):
    return [linha.strip() for linha in str(texto_pagina or "").splitlines() if linha.strip()]


def _encontrar_evidencia(nome, texto_pagina):
    linhas = _linhas_relevantes(texto_pagina)
    linhas_norm = [_normalizar_para_busca(linha) for linha in linhas]

    for linha_original, linha_norm in zip(linhas, linhas_norm):
        regra = next(regra for secao, regra, _ in SECOES_DCTFWEB if secao == nome)
        if regra.search(linha_norm):
            return True, "titulo", linha_original[:160]

    fallbacks = next(fallbacks for secao, _, fallbacks in SECOES_DCTFWEB if secao == nome)
    for fallback in fallbacks:
        for linha_original, linha_norm in zip(linhas, linhas_norm):
            if fallback.search(linha_norm):
                return True, "inferida", linha_original[:160]

    return False, None, None


def detectar_secoes_dctfweb(texto, paginas=None):
    """Mapeia seções do DCTFWeb por página física do PDF.

    O relatório de créditos é informativo: sua ausência não altera o status
    da estrutura mínima. Débitos, por outro lado, fazem parte da estrutura
    mínima e só são inferidos quando há um cabeçalho de débito detalhado.
    """
    paginas_texto = _paginas_do_texto(texto, paginas=paginas)
    resultado = {
        nome: {
            "encontrado": False,
            "paginas": [],
            "ocorrencias": 0,
            "evidencias": [],
            "origens": [],
        }
        for nome, _, _ in SECOES_DCTFWEB
    }

    for numero_pagina, texto_pagina in paginas_texto:
        for nome, _, _ in SECOES_DCTFWEB:
            encontrado, origem, evidencia = _encontrar_evidencia(nome, texto_pagina)
            if not encontrado:
                continue

            item = resultado[nome]
            item["encontrado"] = True
            item["paginas"].append(numero_pagina)
            item["ocorrencias"] += 1
            item["evidencias"].append(evidencia)
            item["origens"].append(origem)

    return resultado


def validar_secoes_dctfweb(texto, paginas=None):
    detalhes = detectar_secoes_dctfweb(texto, paginas=paginas)
    return {nome: item["encontrado"] for nome, item in detalhes.items()}
