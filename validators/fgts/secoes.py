import re
import unicodedata


SECOES_FGTS = (
    ("Relação de Trabalhadores", r"RELA(?:C)?A?O\s+DE\s+TRABALHADORES?"),
    ("Relação de Categorias", r"RELA(?:C)?A?O\s+DE\s+CAT(?:E|O)GORIAS?"),
    ("Relação de Estabelecimentos", r"RELA(?:C)?A?O\s+DE\s+ESTABELECIMENTOS?"),
    ("Relação de Tipos de Valor", r"RELA(?:C)?A?O\s+DE\s+TIPOS?\s+DE\s+VALOR"),
    ("Relação de Tomadores de Serviço", r"RELA(?:C)?A?O\s+DE\s+TOMADORES?(?:\s+DE\s+SERVI[C]?O)?"),
)


def _sem_acentos(texto):
    normalizado = unicodedata.normalize("NFKD", str(texto or ""))
    return "".join(c for c in normalizado if not unicodedata.combining(c))


def _normalizar_para_busca(texto):
    texto = _sem_acentos(texto).upper()
    texto = texto.replace("Ã‡", "C").replace("Ãƒ", "A").replace("�", "")
    return re.sub(r"\s+", " ", texto)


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


def _fallback_paginas(nome, linhas_por_pagina):
    """Fallbacks para fornecedores que omitem o título da relação."""
    paginas = []

    for pagina, linhas in linhas_por_pagina:
        linhas_norm = [_normalizar_para_busca(linha) for linha in linhas]

        if nome == "Relação de Trabalhadores":
            achou = any("NOME TRABALHADOR" in linha for linha in linhas_norm)
        elif nome == "Relação de Categorias":
            achou = any(
                "DESCRICAO DAS CATEGORIAS" in linha
                or (
                    "CATEGORIA" in linha
                    and "QTD" in linha
                    and "TRABALHADOR" in linha
                )
                for linha in linhas_norm
            )
        elif nome == "Relação de Estabelecimentos":
            # O relatório de categorias também repete o campo
            # "Estabelecimento:" em cada bloco da tabela. Sem o título da
            # relação, isso não é evidência suficiente para criar uma seção.
            achou = False
        elif nome == "Relação de Tipos de Valor":
            achou = any("TIPO DE VALOR" in linha for linha in linhas_norm)
        else:
            achou = any("TOMADOR:" in linha for linha in linhas_norm)

        if achou:
            paginas.append(pagina)

    return paginas


def detectar_secoes(texto: str, paginas=None) -> dict:
    """Mapeia cada relação pelo título e pela página física do PDF."""
    paginas_texto = _paginas_do_texto(texto, paginas)
    linhas_por_pagina = [
        (numero, _linhas_relevantes(texto_pagina))
        for numero, texto_pagina in paginas_texto
    ]
    resultado = {
        nome: {
            "encontrado": False,
            "paginas": [],
            "ocorrencias": 0,
            "evidencias": [],
        }
        for nome, _ in SECOES_FGTS
    }

    for nome, padrao in SECOES_FGTS:
        for numero_pagina, linhas in linhas_por_pagina:
            linhas_norm = [_normalizar_para_busca(linha) for linha in linhas]
            ocorrencias = [
                linha
                for linha in linhas_norm
                if re.search(padrao, linha)
            ]
            if not ocorrencias:
                continue

            item = resultado[nome]
            item["encontrado"] = True
            item["paginas"].append(numero_pagina)
            item["ocorrencias"] += len(ocorrencias)
            item["evidencias"].append(ocorrencias[0][:160])

        paginas_fallback = _fallback_paginas(nome, linhas_por_pagina)
        item = resultado[nome]
        if paginas_fallback and not item["encontrado"]:
            item["encontrado"] = True
            item["paginas"] = paginas_fallback
            item["ocorrencias"] = len(paginas_fallback)
            item["evidencias"] = [
                "Seção inferida pelos cabeçalhos e tabelas da página"
            ]
        elif nome == "Relação de Categorias" and paginas_fallback:
            novas_paginas = [
                pagina for pagina in paginas_fallback
                if pagina not in item["paginas"]
            ]
            if novas_paginas:
                item["encontrado"] = True
                item["paginas"].extend(novas_paginas)
                item["ocorrencias"] += len(novas_paginas)
                item["evidencias"].append(
                    "Seção inferida pelos cabeçalhos e tabelas da página"
                )

    return resultado


def validar_secoes(texto: str, paginas=None) -> dict:
    detalhes = detectar_secoes(texto, paginas=paginas)
    return {nome: item["encontrado"] for nome, item in detalhes.items()}
